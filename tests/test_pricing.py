"""Định giá sản phẩm: đối chiếu công thức với file Excel gốc của user,
tính ngược giá bán, trần voucher, phân quyền API, tham số mặc định,
đường wrapper libsql (Turso) và tìm kiếm ngành hàng.
"""

import os
import sys

import pytest
from conftest import activate, create_owner, create_staff, login, logout

XLSX_PATH = (
    "/home/hatch/workspace/goals/thi-t-k-muse-ai-mvp-30-ng-y-cho-shop-s-ch-nh"
    "/hidden_files/pricing/du-tinh-gia-ban.xlsx"
)

# Mã ngành nguyên văn trong file gốc (giữ nguyên ký tự phân cấp).
LAPTOP_CODE = "[Thường] Máy tính & Laptop › Laptop"  # noqa: RUF001
SHAMPOO_CODE = "[MALL] Sắc Đẹp › Chăm sóc › tóc Dầu gội"  # noqa: RUF001
BAD_CODE = "[Không] Có › Ngành › Này"  # noqa: RUF001

# Cột sheet "Tính hàng loạt" (1-based theo openpyxl)
COL = {
    "name": 2,
    "category": 3,
    "cat_rate": 4,
    "cost": 5,
    "price": 6,
    "pay_rate": 7,
    "voucher_rate": 8,
    "voucher_cap": 9,
    "affiliate_rate": 10,
    "fixed": 11,
    "ads_rate": 12,
    "tax_rate": 13,
    "cat_fee": 14,
    "pay_fee": 15,
    "voucher_fee": 16,
    "affiliate_fee": 17,
    "ads_cost": 18,
    "tax_fee": 19,
    "total": 20,
    "profit": 21,
    "margin": 22,
}


def _sample_rows():
    """Đọc 3 dòng mẫu (2-4) từ file gốc: (input dict dạng DB, expected dict)."""
    openpyxl = pytest.importorskip(
        "openpyxl", reason="Thiếu openpyxl trong môi trường test để đọc file gốc."
    )

    wb = openpyxl.load_workbook(XLSX_PATH, data_only=True)
    ws = wb["Tính hàng loạt"]
    out = []
    for r in (2, 3, 4):
        v = {k: ws.cell(row=r, column=c).value for k, c in COL.items()}
        assert v["fixed"] == 5700  # = Pi Ship 2.700 + Hạ tầng 3.000 (mặc định)
        inp = {
            "cost_price": int(v["cost"]),
            "selling_price": int(v["price"]),
            "category_fee_rate": float(v["cat_rate"]),
            "pay_rate": float(v["pay_rate"]),
            "voucher_rate": float(v["voucher_rate"]),
            "voucher_cap": int(v["voucher_cap"]),
            "affiliate_rate": float(v["affiliate_rate"]),
            "ads_rate": float(v["ads_rate"]),
            "tax_rate": float(v["tax_rate"]),
            "pi_ship": 2700,
            "infra_fee": 3000,
        }
        expected = {
            "cat_fee": v["cat_fee"],
            "pay_fee": v["pay_fee"],
            "voucher_fee": v["voucher_fee"],
            "affiliate_fee": v["affiliate_fee"],
            "ads_cost": v["ads_cost"],
            "tax_fee": v["tax_fee"],
            "total_cost": v["total"],
            "profit": v["profit"],
            "margin_dec": v["margin"],
        }
        out.append((v["name"], inp, expected))
    return out


needs_xlsx = pytest.mark.skipif(
    not os.path.exists(XLSX_PATH),
    reason="Thiếu file Excel gốc 'Dự tính giá bán' để đối chiếu công thức.",
)


@needs_xlsx
@pytest.mark.parametrize("idx", [0, 1, 2])
def test_calc_matches_excel_sample_rows(idx):
    from app.pricing import calc_pricing

    _name, inp, expected = _sample_rows()[idx]
    calc = calc_pricing(inp)
    for key in (
        "cat_fee",
        "pay_fee",
        "voucher_fee",
        "affiliate_fee",
        "ads_cost",
        "tax_fee",
        "total_cost",
        "profit",
    ):
        assert abs(calc[key] - expected[key]) <= 1, (key, calc[key], expected[key])
    assert abs(calc["margin_pct"] - expected["margin_dec"] * 100) <= 0.011
    assert calc["fixed_fee"] == 5700


def _reverse_base():
    return {
        "cost_price": 100000,
        "category_fee_rate": 0.10,
        "pay_rate": 0.06,
        "voucher_rate": 0.055,
        "voucher_cap": 50000,
        "affiliate_rate": 0.05,
        "ads_rate": 0.10,
        "tax_rate": 0.015,
        "pi_ship": 2700,
        "infra_fee": 3000,
    }


def test_price_for_margin_roundtrip():
    from app.pricing import calc_pricing, price_for_margin

    d = _reverse_base()
    price = price_for_margin(d, 20)
    assert price is not None and price > 0
    margin = calc_pricing({**d, "selling_price": price})["margin_pct"]
    assert margin >= 20
    assert margin - 20 <= 0.2  # giá nguyên đồng tối thiểu -> sát target
    # giá thấp hơn 1 đồng thì chưa đạt (đúng nghĩa "nhỏ nhất")
    prev = calc_pricing({**d, "selling_price": price - 1})["margin_pct"]
    assert prev < 20


def test_price_for_margin_hits_voucher_cap_region():
    from app.pricing import calc_pricing, price_for_margin

    # Giá vốn lớn -> giá bán cần đặt vượt 909.090đ, nơi MIN(5.5% x P, 50.000) chạm trần.
    d = {**_reverse_base(), "cost_price": 1_000_000}
    price = price_for_margin(d, 30)
    assert price is not None and price > 909090
    calc = calc_pricing({**d, "selling_price": price})
    assert calc["voucher_fee"] == 50000  # đã chạm trần
    assert calc["margin_pct"] >= 30
    assert calc["margin_pct"] - 30 <= 0.2


def test_price_for_margin_impossible_cases():
    from app.pricing import price_for_margin

    d = _reverse_base()
    assert price_for_margin(d, 100) is None
    assert price_for_margin(d, 150) is None
    # tổng % phí > 100% giá bán thì biên dương không bao giờ đạt
    greedy = {**d, "pay_rate": 0.6, "ads_rate": 0.6}
    assert price_for_margin(greedy, 10) is None


def test_price_for_margin_negative_target():
    from app.pricing import calc_pricing, price_for_margin

    d = _reverse_base()
    price = price_for_margin(d, -10)
    assert price is not None and price > 0
    assert calc_pricing({**d, "selling_price": price})["margin_pct"] >= -10


def test_voucher_fee_capped():
    from app.pricing import calc_pricing

    d = {**_reverse_base(), "selling_price": 10_000_000}
    assert calc_pricing(d)["voucher_fee"] == 50000


def test_zero_selling_price_margin_none():
    from app.pricing import calc_pricing

    calc = calc_pricing({**_reverse_base(), "selling_price": 0})
    assert calc["margin_pct"] is None
    assert calc["total_cost"] == 100000 + 5700
    assert calc["profit"] == -(100000 + 5700)


def test_validate_converts_pct_to_decimal():
    from app.pricing import validate_pricing_payload

    clean, errors = validate_pricing_payload(
        {"name": "SP test", "cost_price": 100000, "selling_price": 200000,
         "pay_rate_pct": 6, "tax_rate_pct": 1.5}
    )
    assert errors == {}
    assert clean["pay_rate"] == 0.06
    assert clean["tax_rate"] == 0.015
    assert clean["category_fee_rate"] == 0.0


def test_validate_rejects_bad_input():
    from app.pricing import validate_pricing_payload

    _clean, errors = validate_pricing_payload({"name": "  "})
    assert "name" in errors
    _clean, errors = validate_pricing_payload(
        {"name": "X", "pay_rate_pct": 101, "cost_price": -5}
    )
    assert "pay_rate_pct" in errors
    assert "cost_price" in errors
    _clean, errors = validate_pricing_payload({"name": "X", "category_code": BAD_CODE})
    assert "category_code" in errors


def test_search_categories_laptop():
    from app.pricing import find_category, search_categories

    results = search_categories("Laptop")
    assert results, "phải có kết quả cho 'Laptop'"
    codes = [c["code"] for c in results]
    assert LAPTOP_CODE in codes
    hit = find_category(LAPTOP_CODE)
    assert hit is not None
    assert hit["fee_rate"] == pytest.approx(0.02)
    for c in results:
        haystack = f"{c['code']} {c['big']} {c['small']}".lower()
        assert "laptop" in haystack


def test_categories_count():
    from app.pricing import list_categories

    assert len(list_categories()) == 2904


# ------------------------------ API / quyền --------------------------------

ITEM_PAYLOAD = {
    "name": "Dầu gội test",
    "category_code": SHAMPOO_CODE,
    "cost_price": "100000",
    "selling_price": "260000",
    "ads_rate_pct": 5,
}


@pytest.fixture()
def staff_no_edit(client):
    """Nhân sự chỉ xem (không thêm/sửa/xóa sản phẩm), đã kích hoạt + đăng nhập."""
    create_owner(client)
    code = create_staff(
        client, "nv_xem", perms=("sidebar_products", "sidebar_uni", "sidebar_pricing")
    )
    logout(client)
    activate(client, "nv_xem", code)
    return client


def test_staff_without_edit_perm_cannot_create_or_delete(staff_no_edit):
    r = staff_no_edit.post("/api/pricing/items", json=ITEM_PAYLOAD)
    assert r.status_code == 403
    r = staff_no_edit.delete("/api/pricing/items/1")
    assert r.status_code == 403
    # nhưng xem được trang + danh sách + tính ngược
    assert staff_no_edit.get("/dinh-gia").status_code == 200
    assert staff_no_edit.get("/api/pricing/items").status_code == 200
    r = staff_no_edit.post(
        "/api/pricing/reverse",
        json={"cost_price": 100000, "target_margin_pct": 20,
              "category_code": LAPTOP_CODE},
    )
    assert r.status_code == 200


def test_staff_edit_perm_but_no_delete(staff_no_edit):
    # Cấp thêm quyền sửa (không cấp quyền xóa) rồi thử lại
    logout(staff_no_edit)
    login(staff_no_edit, "chushop", "matkhau123")
    from app import database as db

    target = db.get_user_by_username("nv_xem")
    staff_no_edit.post(
        f"/accounts/{target['id']}/perms",
        data={
            "sidebar_products": "on",
            "sidebar_uni": "on",
            "sidebar_pricing": "on",
            "can_add_edit_products": "on",
        },
    )
    logout(staff_no_edit)
    login(staff_no_edit, "nv_xem", "matkhau123")
    r = staff_no_edit.post("/api/pricing/items", json=ITEM_PAYLOAD)
    assert r.status_code == 201
    item_id = r.json()["id"]
    r = staff_no_edit.delete(f"/api/pricing/items/{item_id}")
    assert r.status_code == 403


def test_owner_crud_and_calc(client):
    create_owner(client)
    r = client.post("/api/pricing/items", json=ITEM_PAYLOAD)
    assert r.status_code == 201
    item = r.json()
    # ngành MALL dầu gội: phí ngành 20.8% x 260.000 = 54.080
    assert item["category_fee_rate"] == pytest.approx(0.208)
    assert item["calc"]["cat_fee"] == 54080
    assert item["calc"]["pay_fee"] == 15600  # 6% mặc định
    assert item["calc"]["tax_fee"] == 3900  # 1.5% mặc định
    assert item["calc"]["fixed_fee"] == 5700
    item_id = item["id"]

    r = client.put(
        f"/api/pricing/items/{item_id}",
        json={**ITEM_PAYLOAD, "selling_price": "300000"},
    )
    assert r.status_code == 200
    assert r.json()["calc"]["cat_fee"] == 62400

    r = client.get("/api/pricing/items")
    assert r.json()["total"] == 1
    r = client.get("/api/pricing/export")
    assert r.status_code == 200
    assert "Dầu gội test" in r.text

    r = client.delete(f"/api/pricing/items/{item_id}")
    assert r.status_code == 204
    assert client.get("/api/pricing/items").json()["total"] == 0


def test_settings_put_forbidden_for_staff(staff_no_edit):
    r = staff_no_edit.put("/api/pricing/settings", json={"pay_rate_pct": 5})
    assert r.status_code == 403


def test_settings_owner_update_applies_to_new_items(client):
    create_owner(client)
    r = client.put("/api/pricing/settings", json={"pay_rate_pct": 5})
    assert r.status_code == 200
    assert r.json()["settings"]["pay_rate_pct"] == 5

    r = client.post(
        "/api/pricing/items",
        json={"name": "SP mặc định mới", "cost_price": 50000, "selling_price": 100000},
    )
    assert r.status_code == 201
    item = r.json()
    assert item["pay_rate"] == pytest.approx(0.05)  # dùng mặc định mới
    assert item["calc"]["pay_fee"] == 5000


def test_categories_api(client):
    create_owner(client)
    r = client.get("/api/pricing/categories", params={"q": "Laptop"})
    assert r.status_code == 200
    cats = r.json()["categories"]
    assert any(c["code"] == LAPTOP_CODE for c in cats)
    hit = next(c for c in cats if c["code"] == LAPTOP_CODE)
    assert hit["fee_rate"] == pytest.approx(0.02)


def test_pricing_page_sidebar_visible_without_product_perm(client):
    """Nhân sự không có quyền sản phẩm vẫn thấy + mở được Định giá
    (Định giá có quyền xem riêng can_view_pricing, không mượn quyền SP)."""
    create_owner(client)
    code = create_staff(client, "nv_uni", perms=("sidebar_uni", "sidebar_pricing"))
    logout(client)
    activate(client, "nv_uni", code)
    r = client.get("/dinh-gia")
    assert r.status_code == 200
    assert "Định giá sản phẩm" in r.text


# ------------------------------ wrapper libsql -----------------------------


@pytest.fixture()
def turso_pricing(tmp_path, monkeypatch):
    monkeypatch.setenv("TURSO_DATABASE_URL", f"file:{tmp_path / 'turso.db'}")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "x")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "fallback.db"))
    monkeypatch.setenv("SECRET_KEY", "pytest-secret-key-khong-dung-that")
    monkeypatch.setenv("DISABLE_BACKGROUND", "1")
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        sys.modules.pop(name)
    import app.database as db

    assert db._turso_enabled()
    db.init_db()
    return db


def test_pricing_settings_via_turso_wrapper(turso_pricing):
    db = turso_pricing
    all_settings = db.pricing_setting_get_all()
    assert all_settings["pay_rate"] == "0.06"
    assert all_settings["tax_rate"] == "0.015"
    assert all_settings["pi_ship"] == "2700"
    assert all_settings["infra_fee"] == "3000"
    assert all_settings["voucher_cap"] == "50000"
    db.pricing_setting_set("pay_rate", "0.05")
    assert db.pricing_setting_get_all()["pay_rate"] == "0.05"


def test_pricing_item_crud_via_turso_wrapper(turso_pricing):
    db = turso_pricing
    item_id = db.pricing_item_create(
        {
            "name": "SP wrapper",
            "category_code": "",
            "category_fee_rate": 0.0,
            "cost_price": 10000,
            "selling_price": 20000,
            "pay_rate": 0.06,
            "voucher_rate": 0.0,
            "voucher_cap": 50000,
            "affiliate_rate": 0.0,
            "pi_ship": 2700,
            "infra_fee": 3000,
            "ads_rate": 0.0,
            "tax_rate": 0.015,
        },
        created_by="tester",
    )
    got = db.pricing_item_get(item_id)
    assert got["name"] == "SP wrapper"
    assert got["created_by"] == "tester"
    assert db.pricing_item_delete(item_id) is True
    assert db.pricing_item_get(item_id) is None


def test_fee_table_headers_align_right_with_values():
    """Tiêu đề các cột số trong 2 bảng phí phải có class 'num' (căn phải),
    khớp với các ô số liệu td.num — tránh nhìn như lệch cột."""
    from pathlib import Path

    html = Path("templates/pricing.html").read_text(encoding="utf-8")
    for label in [
        "Phí ngành", "Phí thanh toán", "Voucher Xtra", "Affiliate",
        "Quảng cáo", "Thuế", "Phí cố định", "Tổng chi phí",
    ]:
        assert f'<th class="num">{label}</th>' in html, label
    for label in ["% phí ngành", "Giá vốn", "Giá bán", "Lãi/Lỗ", "% biên lãi"]:
        assert f'<th class="num">{label}</th>' in html, label
    css = Path("static/style.css").read_text(encoding="utf-8")
    assert ".table-compact th.num" in css


# ---------- % quảng cáo + chi phí vận hành tự điền từ Tham số mặc định ----------


def test_calc_includes_ads_and_operating_cost():
    """Tổng = giá vốn + mọi khoản phí + vận hành; số tính tay từ ảnh của user
    (giá vốn 90.000, giá bán 169.364, ngành 15,5%, thanh toán 6%, voucher 5,5%,
    affiliate 10%, quảng cáo 10%, thuế 1,5%, Pi Ship 2.700 + hạ tầng 3.000,
    vận hành 5.000)."""
    from app.pricing import calc_pricing

    d = {
        "cost_price": 90000,
        "selling_price": 169364,
        "category_fee_rate": 0.155,
        "pay_rate": 0.06,
        "voucher_rate": 0.055,
        "voucher_cap": 50000,
        "affiliate_rate": 0.10,
        "ads_rate": 0.10,
        "tax_rate": 0.015,
        "pi_ship": 2700,
        "infra_fee": 3000,
        "operating_cost": 5000,
    }
    calc = calc_pricing(d)
    assert calc["cat_fee"] == 26251
    assert calc["pay_fee"] == 10162
    assert calc["voucher_fee"] == 9315
    assert calc["affiliate_fee"] == 16936
    assert calc["ads_cost"] == 16936
    assert calc["tax_fee"] == 2540
    assert calc["fixed_fee"] == 5700  # chỉ Pi Ship + Hạ tầng, không gộp vận hành
    assert calc["operating_fee"] == 5000
    assert calc["total_cost"] == 182840
    assert calc["profit"] == -13476


def test_calc_without_new_fields_unchanged():
    """Không có vận hành (khóa vắng = 0) thì tổng giữ nguyên công thức cũ."""
    from app.pricing import calc_pricing

    d = {**_reverse_base(), "selling_price": 200000}
    calc = calc_pricing(d)
    assert calc["operating_fee"] == 0
    # 100.000 vốn + 20.000 ngành + 12.000 thanh toán + 11.000 voucher
    # + 10.000 affiliate + 20.000 quảng cáo + 3.000 thuế + 5.700 cố định.
    assert calc["total_cost"] == 181700
    assert calc["profit"] == 18300
    assert calc["margin_pct"] == 9.15


def test_settings_round_trip_ads_and_operating_cost(client):
    """Lưu % quảng cáo + vận hành vào Tham số mặc định -> đọc lại thấy đủ cả hai,
    và sản phẩm mới tạo tự dùng đúng số đó (không cần nhập tay)."""
    create_owner(client)
    r = client.put(
        "/api/pricing/settings",
        json={"ads_rate_pct": 8, "operating_cost": 4000},
    )
    assert r.status_code == 200
    settings = r.json()["settings"]
    assert settings["ads_rate_pct"] == 8
    assert settings["operating_cost"] == 4000

    r = client.post(
        "/api/pricing/items",
        json={"name": "SP tự điền", "cost_price": 50000, "selling_price": 100000},
    )
    assert r.status_code == 201
    item = r.json()
    assert item["ads_rate"] == pytest.approx(0.08)
    assert item["operating_cost"] == 4000
    assert item["calc"]["ads_cost"] == 8000
    assert item["calc"]["operating_fee"] == 4000


def test_item_create_and_update_operating_cost(client):
    """Vận hành lưu theo từng sản phẩm, sửa được, tổng tính lại theo số mới."""
    create_owner(client)
    r = client.post(
        "/api/pricing/items",
        json={
            "name": "SP vận hành",
            "cost_price": 50000,
            "selling_price": 100000,
            "operating_cost": 5000,
        },
    )
    assert r.status_code == 201
    item = r.json()
    assert item["operating_cost"] == 5000
    assert item["calc"]["operating_fee"] == 5000

    r = client.put(
        f"/api/pricing/items/{item['id']}",
        json={**{k: item[k] for k in (
            "name", "cost_price", "selling_price", "operating_cost")},
            "operating_cost": 2000},
    )
    assert r.status_code == 200
    assert r.json()["operating_cost"] == 2000
    assert r.json()["calc"]["operating_fee"] == 2000


def test_reverse_api_includes_ads_and_operating(client):
    """Tính ngược dùng đúng quảng cáo % + vận hành đ/đơn trong tổng chi phí."""
    create_owner(client)
    r = client.post(
        "/api/pricing/reverse",
        json={
            "cost_price": 90000,
            "category_code": LAPTOP_CODE,
            "target_margin_pct": 5,
            "pay_rate_pct": 6,
            "voucher_rate_pct": 5.5,
            "voucher_cap": 50000,
            "affiliate_rate_pct": 10,
            "ads_rate_pct": 10,
            "tax_rate_pct": 1.5,
            "pi_ship": 2700,
            "infra_fee": 3000,
            "operating_cost": 5000,
        },
    )
    assert r.status_code == 200
    calc = r.json()["calc"]
    price = r.json()["selling_price"]
    assert r.json()["category_fee_pct"] == pytest.approx(2.0)  # Laptop 2%
    assert calc["cat_fee"] == round(price * 0.02)
    assert calc["operating_fee"] == 5000
    assert calc["ads_cost"] == round(price * 0.10)
    assert calc["margin_pct"] >= 5
    from app.pricing import calc_pricing

    # Giá thấp hơn 1 đồng (cùng đúng bộ phí đã gửi qua API) thì chưa đạt.
    prev = calc_pricing(
        {
            "cost_price": 90000,
            "selling_price": price - 1,
            "category_fee_rate": 0.02,
            "pay_rate": 0.06,
            "voucher_rate": 0.055,
            "voucher_cap": 50000,
            "affiliate_rate": 0.10,
            "ads_rate": 0.10,
            "tax_rate": 0.015,
            "pi_ship": 2700,
            "infra_fee": 3000,
            "operating_cost": 5000,
        }
    )
    assert prev["margin_pct"] < 5


def test_template_autofills_ads_and_operating_from_defaults():
    """Cả 2 ô mới đều có trong Tham số mặc định và được applyDefaultsToForm()
    đổ vào form sản phẩm; cột Vận hành có ở cả 2 bảng phí, trước Phí cố định."""
    from pathlib import Path

    html = Path("templates/pricing.html").read_text(encoding="utf-8")
    assert 'id="sAdsRate"' in html
    assert 'id="sOpCost"' in html
    assert 'id="fOpCost"' in html
    assert '$("fAdsRate").value = DEFAULTS.ads_rate_pct;' in html
    assert '$("fOpCost").value = fmtThousand(DEFAULTS.operating_cost);' in html
    assert '$("fAdsRate").value = "0";' not in html  # không còn reset cứng về 0
    assert html.count('<th class="num">Vận hành</th>') == 2
    assert '<th class="num">Vận hành</th><th class="num">Phí cố định</th>' in html
    assert "Chi phí vận hành" in html


def test_category_suggest_not_clipped():
    """Danh sách gợi ý ngành không bị cắt bởi overflow:hidden của card-flat:
    2 form có ô tìm ngành phải mang class cat-form (overflow: visible)
    và .cat-suggest phải có z-index cao hơn nội dung phía dưới."""
    from pathlib import Path

    html = Path("templates/pricing.html").read_text(encoding="utf-8")
    assert 'id="itemForm" class="form form-inline card-flat cat-form"' in html
    assert 'id="revForm" class="form form-inline card-flat cat-form"' in html
    css = Path("static/style.css").read_text(encoding="utf-8")
    assert ".form.cat-form { overflow: visible; }" in css
    assert ".cat-suggest { position: fixed; z-index: 1000;" in css


def test_category_search_no_diacritics_and_sandal_alias():
    """Gõ không dấu vẫn ra ngành; "sandal" khớp ngành "Xăng-đan"."""
    from app.pricing import search_categories

    plain = search_categories("giay dep nu")
    assert plain and any("Giày Dép Nữ" in c["code"] for c in plain)
    sandal = search_categories("sandal")
    assert sandal and any("Xăng-đan" in c["code"] for c in sandal)
    assert search_categories("giày dép nữ")


def test_category_suggest_portal_and_version_badge():
    """Gợi ý ngành gắn vào body + fixed (không bị che); sidebar hiện số phiên bản."""
    from pathlib import Path

    html = Path("templates/pricing.html").read_text(encoding="utf-8")
    assert "document.body.appendChild(box)" in html
    assert "getBoundingClientRect" in html
    base = Path("templates/base.html").read_text(encoding="utf-8")
    assert "v{{ app_version }}" in base


# ---------- chưa chọn ngành: không tính lặng lẽ với phí ngành 0% ----------


def test_validate_require_category_blocks_unpicked():
    """require_category (máy tính giá ngược): không mã ngành -> lỗi rõ ràng,
    không lặng lẽ dùng phí ngành 0%. Có mã hợp lệ -> % lấy từ danh mục."""
    from app.pricing import validate_pricing_payload

    _clean, errors = validate_pricing_payload(
        {"cost_price": 85000}, require_name=False, require_category=True
    )
    assert "category_code" in errors
    assert "Chưa chọn ngành hàng" in errors["category_code"]

    clean, errors = validate_pricing_payload(
        {"cost_price": 85000, "category_code": SHAMPOO_CODE},
        require_name=False,
        require_category=True,
    )
    assert errors == {}
    assert clean["category_fee_rate"] == pytest.approx(0.208)

    # Không require_category (form thêm sản phẩm phía API) vẫn như cũ:
    # để trống ngành không lỗi, phí 0 và bảng hiện "—".
    clean, errors = validate_pricing_payload({"name": "SP không ngành"})
    assert errors == {}
    assert clean["category_fee_rate"] == 0.0


def test_reverse_api_without_category_blocked(client):
    """Tính ngược chưa chọn ngành (vd gõ 'HOH -71' không bấm gợi ý -> mã trống)
    phải bị chặn 422, không trả giá bán tính với phí ngành 0đ."""
    create_owner(client)
    r = client.post(
        "/api/pricing/reverse",
        json={"cost_price": 85000, "target_margin_pct": 10, "category_code": ""},
    )
    assert r.status_code == 422
    assert "Chưa chọn ngành hàng" in r.json()["errors"]["category_code"]
    assert "selling_price" not in r.json()


def test_reverse_api_with_category_fee_matches_catalog(client):
    """Chọn ngành đúng: phí ngành > 0 và khớp % danh mục, % hiện trong response."""
    create_owner(client)
    r = client.post(
        "/api/pricing/reverse",
        json={
            "cost_price": 85000,
            "category_code": SHAMPOO_CODE,
            "target_margin_pct": 10,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["category_code"] == SHAMPOO_CODE
    assert data["category_fee_pct"] == pytest.approx(20.8)
    assert data["calc"]["cat_fee"] == round(data["selling_price"] * 0.208)
    assert data["calc"]["cat_fee"] > 0


def test_template_blocks_unpicked_category_and_shows_rate():
    """Cả 2 form: gõ ngành mà chưa chọn gợi ý thì chặn + cảnh báo; sửa chữ
    sau khi chọn thì xóa mã cũ; máy tính ngược hiện % phí ngành cạnh ô nhập
    và trong kết quả; lưu Tham số mặc định xong đổ ngay vào form phía trên
    (máy tính ngược lấy bộ phí từ form đó, gồm Vận hành)."""
    from pathlib import Path

    html = Path("templates/pricing.html").read_text(encoding="utf-8")
    assert 'id="revCatRateLabel"' in html
    assert 'id="revCatRateText"' in html
    assert "Chưa chọn ngành hàng" in html
    assert 'watchCategoryTyping("fCatSearch", "fCatCode", "fCatRateLabel")' in html
    assert 'watchCategoryTyping("revCatSearch", "revCatCode", "revCatRateLabel")' in html
    # chặn tính ngược khi chưa có mã ngành
    assert 'if (!$("revCatCode").value)' in html
    # chặn lưu sản phẩm khi đã gõ ngành mà chưa chọn
    assert 'if ($("fCatSearch").value.trim() && !$("fCatCode").value)' in html
    # lưu tham số mặc định xong cập nhật form phía trên (khi không sửa dở)
    assert 'if (!$("fEditId").value) applyDefaultsToForm();' in html
