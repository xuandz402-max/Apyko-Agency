"""GMV Max Shopee: công thức, CRUD, UNIQUE(product_id, date), phân quyền, seed."""

from app.gmv import GMV_SEED_PRODUCTS, calc_gmv, validate_gmv_entry
from conftest import activate, create_owner, create_staff, login, logout


def test_calc_formulas():
    c = calc_gmv(
        {"views": 1000, "clicks": 50, "conversions": 10,
         "revenue_vnd": 530000, "ad_cost": 159000}
    )
    assert c["ctr"] == 5.0
    assert c["cir"] == 30.0
    assert c["roas"] == 3.33
    assert c["cpc"] == 3180
    assert c["cr"] == 20.0
    assert c["aov"] == 53000


def test_calc_divide_by_zero_is_none():
    c = calc_gmv({"views": 0, "clicks": 0, "conversions": 0, "revenue_vnd": 0, "ad_cost": 0})
    assert c["ctr"] is None
    assert c["cir"] is None
    assert c["cpc"] is None
    assert c["cr"] is None
    assert c["aov"] is None
    assert c["roas"] is None


def test_validate_entry():
    clean, errors = validate_gmv_entry(
        {
            "date": "2026-10-19",
            "views": "10",
            "clicks": 5,
            "conversions": 2,
            "revenue_vnd": "530000",
            "ad_cost": 30,
            "action_note": "  tăng ngân sách ",
        }
    )
    assert errors == {}
    assert clean["views"] == 10
    assert clean["revenue_vnd"] == 530000
    assert clean["action_note"] == "tăng ngân sách"

    _, errors = validate_gmv_entry({"date": "19/10/2026", "views": -1, "clicks": "abc"})
    assert "date" in errors
    assert "views" in errors
    assert "clicks" in errors


def test_validate_bad_date_rejected():
    _, errors = validate_gmv_entry({"date": "2026-02-30"})
    assert "date" in errors


def _entry(date="2026-10-19", **kw):
    d = {
        "date": date,
        "views": 1000,
        "clicks": 50,
        "conversions": 10,
        "revenue_vnd": 530000,
        "ad_cost": 159000,
        "action_note": "ghi chú",
    }
    d.update(kw)
    return d


def _make_product(client, name="ỐC NỞ"):
    r = client.post("/api/gmv/products", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def test_product_crud(client):
    create_owner(client)
    p = _make_product(client, "LIỀM")
    r = client.get("/api/gmv/products")
    assert r.status_code == 200
    assert any(x["name"] == "LIỀM" for x in r.json()["products"])

    r = client.post("/api/gmv/products", json={"name": "LIỀM"})
    assert r.status_code == 409  # trùng tên

    r = client.patch(f"/api/gmv/products/{p['id']}", json={"name": "LIỀM MỚI"})
    assert r.status_code == 200
    assert r.json()["name"] == "LIỀM MỚI"

    r = client.delete(f"/api/gmv/products/{p['id']}")
    assert r.status_code == 204
    r = client.get(f"/api/gmv/products/{p['id']}/entries")
    assert r.status_code == 404


def test_gmv_page_empty_state_add_first_product(client):
    """0 sản phẩm: nút thêm phải có handler sống (script không lỗi cú pháp).

    Hồi quy 28/12: chuỗi dự phòng '""' trong template bị Jinja autoescape
    thành &#34;&#34; làm chết toàn bộ script, bấm "+ Thêm sản phẩm"
    không có tác dụng khi danh sách trống.
    """
    create_owner(client)
    html = client.get("/gmv").text
    assert "Chưa có sản phẩm nào" in html
    assert 'id="btnAddProduct"' in html
    assert 'var currentProductName = "";' in html
    assert "&#34;" not in html.split("currentProductName")[1].split(";")[0]

    p = _make_product(client, "SP ĐẦU TIÊN")
    html = client.get(f"/gmv?product_id={p['id']}").text
    assert "SP ĐẦU TIÊN" in html
    assert 'id="entryForm"' in html


def test_entry_upsert_same_date_updates(client):
    create_owner(client)
    p = _make_product(client)
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry())
    assert r.status_code == 201
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry(views=2000))
    assert r.status_code == 200  # ngày trùng → cập nhật, không tạo dòng mới
    data = client.get(f"/api/gmv/products/{p['id']}/entries").json()
    assert len(data["entries"]) == 1
    assert data["entries"][0]["views"] == 2000
    assert data["entries"][0]["calc"]["ctr"] == 2.5
    assert data["entries"][0]["updated_by"] == "Chủ Shop"
    assert data["last_updated"]


def test_entry_update_date_conflict_409(client):
    create_owner(client)
    p = _make_product(client)
    client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry("2026-10-19"))
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry("2026-10-20"))
    eid = r.json()["id"]
    r = client.put(f"/api/gmv/entries/{eid}", json=_entry("2026-10-19"))
    assert r.status_code == 409


def test_entry_crud_and_cascade(client):
    create_owner(client)
    p = _make_product(client)
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry())
    eid = r.json()["id"]
    r = client.put(f"/api/gmv/entries/{eid}", json=_entry(ad_cost=318000))
    assert r.status_code == 200
    assert r.json()["calc"]["roas"] == 1.67
    r = client.delete(f"/api/gmv/entries/{eid}")
    assert r.status_code == 204
    assert client.get(f"/api/gmv/products/{p['id']}/entries").json()["entries"] == []
    # xóa sản phẩm → cascade xóa dòng
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry())
    assert r.status_code == 201
    client.delete(f"/api/gmv/products/{p['id']}")
    from app import database as db

    assert db.gmv_list_entries(p["id"]) == []


def test_entry_validation_errors(client):
    create_owner(client)
    p = _make_product(client)
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry(views=-5))
    assert r.status_code == 422
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=_entry(date="not-a-date"))
    assert r.status_code == 422
    r = client.post("/api/gmv/products/999999/entries", json=_entry())
    assert r.status_code == 404


def test_server_recomputes_ignores_client_values(client):
    create_owner(client)
    p = _make_product(client)
    payload = _entry()
    payload.update({"ctr": 999, "roas": 123, "cir": -50})
    r = client.post(f"/api/gmv/products/{p['id']}/entries", json=payload)
    assert r.status_code == 201
    calc = r.json()["calc"]
    assert calc["ctr"] == 5.0
    assert calc["roas"] == 3.33
    assert calc["cpc"] == 3180
    assert calc["aov"] == 53000


def test_fail_closed_no_login(client):
    create_owner(client)
    logout(client)
    r = client.get("/gmv", follow_redirects=False)
    assert r.status_code in (302, 303)
    assert "/login" in r.headers["location"]
    assert client.get("/api/gmv/products").status_code == 401
    assert client.post("/api/gmv/products", json={"name": "X"}).status_code == 401


def test_view_only_cannot_write(client):
    create_owner(client)
    prod = _make_product(client, "XÀ BÔNG NGHỆ")
    code = create_staff(client, "nv_gmv", perms=("sidebar_gmv",))
    logout(client)
    activate(client, "nv_gmv", code)

    assert client.get("/gmv").status_code == 200
    assert client.get("/api/gmv/products").status_code == 200
    assert client.get(f"/api/gmv/products/{prod['id']}/entries").status_code == 200
    assert client.post("/api/gmv/products", json={"name": "Y"}).status_code == 403
    assert client.post(f"/api/gmv/products/{prod['id']}/entries", json=_entry()).status_code == 403
    assert client.delete(f"/api/gmv/products/{prod['id']}").status_code == 403


def test_delete_needs_delete_perm(client):
    create_owner(client)
    code = create_staff(client, "nv_sua", perms=("sidebar_gmv", "can_add_edit_products"))
    logout(client)
    activate(client, "nv_sua", code)
    logout(client)
    login(client, "chushop", "matkhau123")
    prod = _make_product(client, "ĐEN TÓC")
    r = client.post(f"/api/gmv/products/{prod['id']}/entries", json=_entry())
    eid = r.json()["id"]
    logout(client)
    login(client, "nv_sua", "matkhau123")

    assert client.delete(f"/api/gmv/entries/{eid}").status_code == 403
    assert client.delete(f"/api/gmv/products/{prod['id']}").status_code == 403
    # nhưng được thêm/sửa
    assert client.post(f"/api/gmv/products/{prod['id']}/entries", json=_entry()).status_code in (
        200,
        201,
    )


def test_seed_only_when_empty(client):
    create_owner(client)
    from app import database as db

    assert db.gmv_seed_defaults() == 5
    names = [p["name"] for p in db.gmv_list_products()]
    assert names == GMV_SEED_PRODUCTS
    # không seed lại khi đã có dữ liệu
    assert db.gmv_seed_defaults() == 0
    assert len(db.gmv_list_products()) == 5
    # sheet trống, chưa có dòng dữ liệu
    assert db.gmv_list_entries(db.gmv_list_products()[0]["id"]) == []
    # thêm sản phẩm rồi seed → vẫn không seed
    db.gmv_create_product("SẢN PHẨM MỚI")
    assert db.gmv_seed_defaults() == 0
    assert len(db.gmv_list_products()) == 6


def test_gmv_page_tabs_switch_in_place(client):
    """Tab sản phẩm đổi tại chỗ bằng JS (không tải lại trang -> không nhảy
    lên đầu trang): tab có data-product-id, script có switchProduct +
    pushState giữ ?product_id= trên URL, tab đang xem được đánh dấu active."""
    create_owner(client)
    p1 = _make_product(client, "SP MOT")
    p2 = _make_product(client, "SP HAI")
    r = client.get(f"/gmv?product_id={p2['id']}")
    assert r.status_code == 200
    html = r.text
    assert 'id="productTabs"' in html
    assert f'data-product-id="{p1["id"]}"' in html
    assert f'data-product-id="{p2["id"]}"' in html
    assert f'class="tab active" data-product-id="{p2["id"]}"' in html
    assert 'id="activeProductName">SP HAI<' in html
    # cơ chế chuyển tab tại chỗ + cập nhật URL không tải lại trang
    assert "function switchProduct" in html
    assert "history.pushState" in html
    assert "popstate" in html
    # href gốc giữ làm dự phòng khi tắt JS / mở tab mới
    assert f'href="/gmv?product_id={p1["id"]}"' in html
    # ô ngày gõ tay thuần túy: không mặt nạ date-vn, không nút lùi/tiến
    # ngày; kiểm chứng lúc lưu, lưu xong giữ nguyên ngày vừa nhập
    assert 'id="fDate"' in html
    assert 'id="fDate"\n             class="input date-vn"' not in html
    assert 'id="btnDatePrev"' not in html
    assert 'id="btnDateNext"' not in html
    assert "function parseManualDate" in html
    assert "end_date: parsed.endDate" in html
    assert "e.end_date" in html  # bảng hiện khoảng + sửa dòng khoảng
    assert "resetForm(rawDate)" in html
    assert "resetForm(true)" in html


def test_validate_range_entry():
    """Dòng gộp theo kỳ: end_date hợp lệ giữ nguyên; khoảng ngược/ngày
    không có thật bị chặn; không gửi end_date -> dòng ngày đơn (None)."""
    clean, errors = validate_gmv_entry(
        _entry("2026-12-19", end_date="2026-12-26")
    )
    assert errors == {}
    assert clean["date"] == "2026-12-19"
    assert clean["end_date"] == "2026-12-26"

    clean, errors = validate_gmv_entry(_entry("2026-12-19"))
    assert errors == {}
    assert clean["end_date"] is None

    _, errors = validate_gmv_entry(_entry("2026-12-26", end_date="2026-12-19"))
    assert "end_date" in errors
    _, errors = validate_gmv_entry(_entry("2026-12-19", end_date="2026-13-32"))
    assert "end_date" in errors


def test_range_entry_coexists_with_single_day(client):
    """Dòng khoảng và dòng ngày đơn cùng ngày bắt đầu không đè nhau;
    gửi lại cùng khoảng thì cập nhật dòng khoảng, dòng đơn giữ nguyên."""
    create_owner(client)
    p = _make_product(client, "SP KY")
    url = f"/api/gmv/products/{p['id']}/entries"

    r = client.post(url, json=_entry("2026-12-19", views=100))
    assert r.status_code == 201, r.text
    assert r.json()["end_date"] is None

    r = client.post(url, json=_entry("2026-12-19", end_date="2026-12-26",
                                     views=7000))
    assert r.status_code == 201, r.text
    assert r.json()["date"] == "2026-12-19"
    assert r.json()["end_date"] == "2026-12-26"
    range_id = r.json()["id"]

    # gửi lại cùng khoảng -> cập nhật, không tạo dòng mới
    r = client.post(url, json=_entry("2026-12-19", end_date="2026-12-26",
                                     views=8000))
    assert r.status_code == 200, r.text
    assert r.json()["id"] == range_id
    assert r.json()["views"] == 8000

    entries = client.get(url).json()["entries"]
    assert len(entries) == 2
    by_end = {e["end_date"]: e for e in entries}
    assert by_end[None]["views"] == 100  # dòng ngày đơn không bị đè
    assert by_end["2026-12-26"]["views"] == 8000

    # sửa dòng khoảng qua PUT giữ đúng khoảng; khoảng sai bị chặn 422
    r = client.put(f"/api/gmv/entries/{range_id}",
                   json=_entry("2026-12-19", end_date="2026-12-27", views=9000))
    assert r.status_code == 200, r.text
    assert r.json()["end_date"] == "2026-12-27"
    r = client.post(url, json=_entry("2026-12-26", end_date="2026-12-19"))
    assert r.status_code == 422
    assert "end_date" in r.json()["errors"]


def test_migrate_gmv_end_date_old_db(tmp_path):
    """DB cũ (chưa có end_date, UNIQUE product+date): migration dựng lại
    bảng, giữ nguyên dữ liệu, sau đó dòng khoảng + ngày đơn cùng tồn tại."""
    import sqlite3

    from app.database import _migrate_gmv_end_date

    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE gmv_products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
        CREATE TABLE gmv_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES gmv_products(id)
                ON DELETE CASCADE,
            date TEXT NOT NULL,
            views INTEGER NOT NULL DEFAULT 0,
            clicks INTEGER NOT NULL DEFAULT 0,
            conversions INTEGER NOT NULL DEFAULT 0,
            revenue_vnd REAL NOT NULL DEFAULT 0,
            ad_cost REAL NOT NULL DEFAULT 0,
            action_note TEXT DEFAULT '',
            updated_by TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE (product_id, date));
        INSERT INTO gmv_products VALUES (1, 'SP CU', '2026-01-01');
        INSERT INTO gmv_entries (product_id, date, views, updated_at)
            VALUES (1, '2026-12-19', 100, '2026-12-19');
        """
    )
    _migrate_gmv_end_date(conn)
    _migrate_gmv_end_date(conn)  # idempotent: chạy lại không sao
    rows = conn.execute("SELECT * FROM gmv_entries").fetchall()
    assert len(rows) == 1
    assert rows[0]["views"] == 100
    assert rows[0]["end_date"] is None
    # dòng khoảng cùng ngày bắt đầu chèn được, không đụng khóa trùng
    conn.execute(
        "INSERT INTO gmv_entries (product_id, date, end_date, views, updated_at)"
        " VALUES (1, '2026-12-19', '2026-12-26', 7000, '2026-12-26')"
    )
    assert conn.execute("SELECT COUNT(*) FROM gmv_entries").fetchone()[0] == 2
    conn.close()
