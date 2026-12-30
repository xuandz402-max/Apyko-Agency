"""LenaMuse: hồ sơ, KPI mục tiêu, khớp SKU, hành động, quyền, render."""

from datetime import date, timedelta

from conftest import activate, create_owner, create_staff, logout


def _lm():
    from app import lenamuse

    return lenamuse


def _db():
    from app import database as db

    return db


def _settings(**overrides):
    lm = _lm()
    data = {**lm.DEFAULT_SETTINGS, **overrides}
    clean, errors = lm.validate_settings(data)
    assert errors == {}
    return clean


def _report(day, revenue, ad_gmv=0, ad_cost=0):
    return {
        "date": day,
        "rev_product": revenue,
        "rev_live": 0,
        "rev_video": 0,
        "rev_aff_link": 0,
        "rev_affiliate": 0,
        "ad_gmv": ad_gmv,
        "ad_cost": ad_cost,
    }


def _form(**overrides):
    data = {
        "shop_name": "LenaMuse",
        "platform": "Shopee",
        "focus_skus": "HOH-71, PS-08, ĐH-38",
        "clearance_skus": "LN-20",
        "revenue_target": "150.000.000",
        "goal_start": "01/01/2027",
        "goal_end": "31/01/2027",
        "monthly_loss_cap": "3.000.000",
        "shop_voucher": "15.000",
        "operating_cost_per_order": "5.000",
        "ads_cap_pct": "15",
        "profit_floor_per_order": "0",
    }
    data.update(overrides)
    return data


# ------------------------------ hồ sơ --------------------------------------


def test_default_settings_match_confirmed_context(client):
    create_owner(client)
    settings = _lm().load_settings()
    assert settings["shop_name"] == "LenaMuse"
    assert settings["focus_skus"] == ["HOH-71", "PS-08", "ĐH-38"]
    assert settings["clearance_skus"] == ["LN-20"]
    assert settings["revenue_target"] == 150_000_000
    assert settings["goal_end"] == "2027-01-31"
    assert settings["monthly_loss_cap"] == 3_000_000
    assert settings["shop_voucher"] == 15_000
    assert settings["operating_cost_per_order"] == 5_000


def test_save_and_load_settings_persists_in_app_meta(client):
    create_owner(client)
    lm, db = _lm(), _db()
    saved = lm.save_settings(_form(
        focus_skus=" hoh - 71, PS-08, hoh-71 ",
        clearance_skus="ln-20",
        ads_cap_pct="12,5",
    ))
    assert saved["focus_skus"] == ["HOH-71", "PS-08"]  # chuẩn hóa + bỏ trùng
    assert saved["clearance_skus"] == ["LN-20"]
    assert saved["ads_cap_pct"] == 12.5
    assert db.app_meta_get(lm.SETTINGS_KEY)
    assert lm.load_settings() == saved


def test_validate_settings_rejects_bad_dates_money_pct_and_overlap(client):
    create_owner(client)
    lm = _lm()
    _, errors = lm.validate_settings(_form(
        goal_start="31/01/2027",
        goal_end="01/01/2027",
        revenue_target="-1",
        ads_cap_pct="101",
        clearance_skus="HOH-71",
    ))
    assert "goal_end" in errors
    assert "revenue_target" in errors
    assert "ads_cap_pct" in errors
    assert "clearance_skus" in errors

    _, errors = lm.validate_settings(_form(goal_start="31/02/2027"))
    assert "goal_start" in errors


def test_corrupt_stored_profile_falls_back_without_crash(client):
    create_owner(client)
    lm, db = _lm(), _db()
    db.app_meta_set(lm.SETTINGS_KEY, "{hong-json")
    assert lm.load_settings()["shop_name"] == "LenaMuse"
    db.app_meta_set(lm.SETTINGS_KEY, '{"shop_name": "Shop Mới", "ads_cap_pct": 999}')
    settings = lm.load_settings()
    assert settings["shop_name"] == "Shop Mới"
    assert settings["ads_cap_pct"] == 15.0  # trường hỏng về mặc định


def test_post_invalid_settings_does_not_save(client):
    create_owner(client)
    lm = _lm()
    r = client.post("/lenamuse", data=_form(goal_end="01/01/2026"))
    assert r.status_code == 422
    assert "Chưa lưu được hồ sơ" in r.text
    assert lm.load_settings()["goal_end"] == "2027-01-31"


def test_post_valid_settings_redirects_and_shows_saved(client):
    create_owner(client)
    r = client.post(
        "/lenamuse",
        data=_form(revenue_target="160.000.000"),
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/lenamuse?msg=saved"
    page = client.get(r.headers["location"])
    assert "Đã lưu hồ sơ LenaMuse" in page.text
    assert "160.000.000đ" in page.text


# ------------------------------ KPI mục tiêu -------------------------------


def test_goal_kpi_empty_active_has_no_fake_zero_percent(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(goal_start="2027-01-01", goal_end="2027-01-31")
    kpi = lm.goal_kpi(settings, [], "2027-01-10")
    assert kpi["state"] == "active"
    assert kpi["revenue"] is None
    assert kpi["progress_pct"] is None
    assert kpi["ads_cost"] is None
    assert kpi["remaining_money"] == 150_000_000
    assert kpi["remaining_days"] == 22
    assert kpi["needed_per_day"] == 6_818_182


def test_goal_kpi_active_uses_only_real_reports_in_period(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(goal_start="2027-01-01", goal_end="2027-01-31")
    reports = [
        _report("2026-12-31", 99_000_000),
        _report("2027-01-01", 3_000_000, ad_gmv=2_000_000, ad_cost=300_000),
        _report("2027-01-10", 2_000_000, ad_gmv=1_000_000, ad_cost=200_000),
        _report("2027-01-11", 99_000_000),  # tương lai, chưa tính
    ]
    kpi = lm.goal_kpi(settings, reports, "2027-01-10")
    assert kpi["revenue"] == 5_000_000
    assert kpi["days_with_data"] == 2
    assert kpi["progress_pct"] == 3.3
    assert kpi["ads_cost"] == 500_000
    assert kpi["ads_pct"] == 10.0
    assert kpi["roas"] == 6.0
    assert kpi["pace_per_elapsed_day"] == 500_000
    assert kpi["pace_per_reported_day"] == 2_500_000
    assert kpi["needed_per_day"] == 6_590_910


def test_goal_kpi_not_started_and_ended(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(
        revenue_target=10_000_000,
        goal_start="2027-01-01",
        goal_end="2027-01-10",
    )
    before = lm.goal_kpi(settings, [], "2026-12-30")
    assert before["state"] == "not_started"
    assert before["elapsed_days"] == 0
    assert before["remaining_days"] == 10
    assert before["needed_per_day"] == 1_000_000

    ended = lm.goal_kpi(
        settings, [_report("2027-01-05", 4_000_000)], "2027-01-20"
    )
    assert ended["state"] == "ended"
    assert ended["remaining_days"] == 0
    assert ended["needed_per_day"] is None
    assert ended["reached"] is False


# ------------------------------ SKU ----------------------------------------


def test_sku_matching_variants_and_no_longer_code(client):
    create_owner(client)
    lm = _lm()
    assert lm.sku_matches("HOH-71", "HOH - 71")
    assert lm.sku_matches("HOH-71", "Giày Mary Jane HOH-71 màu nâu")
    assert lm.sku_matches("HOH-71", "[HOH-71]")
    assert lm.sku_matches("ĐH-38", "DH-38")
    assert not lm.sku_matches("HOH-71", "HOH-710")
    assert not lm.sku_matches("HOH-71", "PS-08")


def _gmv_entry(product_id, day, revenue, cost, clicks=100, conversions=5,
               end_date=None):
    return {
        "product_id": product_id,
        "date": day,
        "end_date": end_date,
        "views": 1000,
        "clicks": clicks,
        "conversions": conversions,
        "revenue_vnd": revenue,
        "ad_cost": cost,
    }


def _pricing(name, selling, cost):
    return {
        "name": name,
        "category_code": "",
        "category_fee_rate": 0,
        "cost_price": cost,
        "selling_price": selling,
        "pay_rate": 0,
        "voucher_rate": 0,
        "voucher_cap": 0,
        "affiliate_rate": 0,
        "pi_ship": 0,
        "infra_fee": 0,
        "operating_cost": 0,
        "ads_rate": 0,
        "tax_rate": 0,
        "updated_at": "2027-01-10",
    }


def test_sku_rows_statuses_and_range_entry_not_summed(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(ads_cap_pct=15, profit_floor_per_order=1_000)
    products = [
        {"id": 1, "name": "Camp HOH - 71"},
        {"id": 2, "name": "PS-08 giày"},
        {"id": 3, "name": "DH-38"},
    ]
    entries = [
        _gmv_entry(1, "2027-01-10", 1_000_000, 100_000),   # ROAS 10, đạt
        _gmv_entry(1, "2027-01-04", 9_000_000, 1,
                   end_date="2027-01-10"),                  # gộp kỳ, bỏ tổng
        _gmv_entry(2, "2027-01-05", 500_000, 200_000),     # cũ >3 ngày, ROAS thấp
        # ĐH-38 không có GMV
    ]
    pricing = [
        _pricing("HOH-71", 175_000, 100_000),  # lãi 75k
        _pricing("PS-08", 100_000, 120_000),   # biên âm
        _pricing("ĐH-38", 100_000, 99_500),    # lãi 500 < sàn 1.000
    ]
    rows = lm.sku_rows(settings, products, entries, pricing, [], "2027-01-10")
    by_sku = {r["sku"]: r for r in rows}

    assert by_sku["HOH-71"]["gmv_revenue_7d"] == 1_000_000
    assert by_sku["HOH-71"]["has_range_entry"] is True
    assert by_sku["HOH-71"]["status_codes"] == ["ok"]
    assert "stale_gmv" in by_sku["PS-08"]["status_codes"]
    assert "low_roas" in by_sku["PS-08"]["status_codes"]
    assert "negative_margin" in by_sku["PS-08"]["status_codes"]
    assert "no_gmv" in by_sku["ĐH-38"]["status_codes"]
    assert "below_floor" in by_sku["ĐH-38"]["status_codes"]
    assert by_sku["LN-20"]["gmv_revenue_7d"] is None
    assert "no_margin" in by_sku["LN-20"]["status_codes"]


def test_sku_margin_falls_back_to_products(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(focus_skus=["HOH-71"], clearance_skus=[])
    products = [{
        "name": "Giày HOH-71",
        "sku": "HOH - 71",
        "selling_price": 200_000,
        "cost_price": 100_000,
        "packaging_cost": 0,
        "shipping_seller": 0,
        "platform_fee_rate": 10,
        "payment_fee_rate": 0,
        "ads_rate": 0,
        "affiliate_rate": 0,
        "other_cost": 0,
    }]
    rows = lm.sku_rows(settings, [], [], [], products, "2027-01-10")
    assert rows[0]["margin"]["source"] == "Sản phẩm"
    assert rows[0]["margin"]["profit"] == 80_000


# ------------------------------ hành động + đơn ----------------------------


def test_actions_are_numbered_capped_and_linked(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(goal_start="2027-01-01", goal_end="2027-01-31")
    kpi = lm.goal_kpi(
        settings,
        [_report("2027-01-01", 1_000_000, ad_gmv=500_000, ad_cost=300_000)],
        "2027-01-10",
    )
    rows = lm.sku_rows(settings, [], [], [], [], "2027-01-10")
    actions = lm.build_actions(settings, kpi, rows, None, "2027-01-10")
    assert 1 <= len(actions) <= 5
    assert actions[0]["link"] == "/bao-cao"
    assert all(a["reason"] and a["link"].startswith("/") for a in actions)
    assert any(a["link"] == "/gmv" for a in actions)


def test_orders_summary_case_insensitive_and_no_pii(client):
    create_owner(client)
    lm = _lm()
    settings = _settings(goal_start="2027-01-01", goal_end="2027-01-31")

    def line(order_id, status, amount, qty_returned=0, return_status=""):
        return {
            "shop": "lenamuse",
            "order_id": order_id,
            "order_date": "2027-01-05",
            "status": status,
            "qty": 1,
            "qty_returned": qty_returned,
            "amount_ac": amount,
            "voucher_shop": 0,
            "voucher_shopee": 0,
            "order_total_ad": amount,
            "buyer_paid_at": amount,
            "shopee_coin": 0,
            "ship_buyer": 0,
            "return_status": return_status,
            "buyer_username": "khong-duoc-lo",
            "phone": "0900000000",
        }

    summary = lm.orders_summary(settings, [
        line("A1", "Đã giao", 200_000),
        line("A2", "Đã hủy", 200_000),
        line("A3", "Trả hàng/Hoàn tiền", 100_000,
             qty_returned=1, return_status="Đã chấp thuận"),
        {**line("B1", "Đã giao", 999_000), "shop": "Shop Khác"},
    ], "2027-01-10")
    assert summary["orders"] == 3
    assert summary["line_revenue"] == 300_000
    assert summary["cancel_pct"] == 33.3
    assert summary["return_orders"] == 1
    assert "khong-duoc-lo" not in str(summary)
    assert "0900000000" not in str(summary)
    assert lm.orders_summary(settings, [], "2027-01-10") is None


# ------------------------------ quyền + render -----------------------------


def test_owner_sees_lenamuse_empty_state_and_ceo_strip(client):
    create_owner(client)
    page = client.get("/lenamuse")
    assert page.status_code == 200
    assert 'href="/lenamuse"' in page.text
    assert "HOH-71" in page.text
    assert "chưa có" in page.text
    assert "150.000.000đ" in page.text
    assert "Hồ sơ vận hành LenaMuse" in page.text

    ceo = client.get("/ceo")
    assert ceo.status_code == 200
    assert "lm-ceo-strip" in ceo.text
    assert 'href="/lenamuse"' in ceo.text
    # Thẻ nguyên tắc/mindmap vẫn ở đầu, dải LenaMuse sau thẻ số chính
    assert ceo.text.index("principle-card") < ceo.text.index("lm-ceo-strip")
    assert ceo.text.index("Doanh thu trong khoảng") < ceo.text.index("lm-ceo-strip")


def test_staff_blocked_leader_and_admin_allowed(client):
    create_owner(client)
    code = create_staff(client, "nv_lena", perms=("sidebar_products",))
    logout(client)
    activate(client, "nv_lena", code)
    assert client.get("/lenamuse").status_code == 403
    assert client.post("/lenamuse", data=_form()).status_code == 403
    assert 'href="/lenamuse"' not in client.get("/products").text

    logout(client)
    from conftest import login

    login(client, "chushop", "matkhau123")
    code2 = create_staff(
        client, "leader_lena", perms=("can_checklist_leader",)
    )
    logout(client)
    activate(client, "leader_lena", code2)
    assert client.get("/lenamuse").status_code == 200
    assert 'href="/lenamuse"' in client.get("/lenamuse").text

    logout(client)
    login(client, "chushop", "matkhau123")
    code3 = create_staff(client, "admin_lena", perms=("can_checklist_admin",))
    logout(client)
    activate(client, "admin_lena", code3)
    assert client.get("/lenamuse").status_code == 200


def test_render_with_real_data_in_test_db(client):
    create_owner(client)
    lm, db = _lm(), _db()
    from app import checklist

    today = date.fromisoformat(checklist.today_str())
    start = (today - timedelta(days=9)).isoformat()
    end = (today + timedelta(days=20)).isoformat()
    lm.save_settings(_form(
        goal_start=start,
        goal_end=end,
        revenue_target="10.000.000",
    ))
    db.daily_upsert({
        **_report(today.isoformat(), 3_000_000, 2_000_000, 300_000),
        "aov": 0, "conv_rate": 0, "note": "",
    }, "test")
    pid = db.gmv_create_product("Camp HOH - 71")
    db.gmv_upsert_entry(pid, {
        "date": today.isoformat(),
        "views": 1000, "clicks": 100, "conversions": 10,
        "revenue_vnd": 1_000_000, "ad_cost": 100_000, "action_note": "",
    }, "test")
    db.pricing_item_create(_pricing("HOH-71", 175_000, 100_000), "test")
    line = {column: "" for column in db.ORDER_LINE_COLUMNS}
    line.update({
        "shop": "LENAMUSE",
        "order_id": "TEST-LENA-1",
        "line_key": "line-1",
        "order_date": today.isoformat(),
        "status": "Đã giao",
        "sku": "HOH-71",
        "product_name": "Giày HOH-71",
        "qty": 1,
        "qty_returned": 0,
        "amount_ac": 200_000,
        "order_total_ad": 200_000,
        "voucher_shop": 0,
        "voucher_shopee": 0,
        "buyer_paid_at": 200_000,
        "shopee_coin": 0,
        "ship_buyer": 0,
    })
    assert db.orders_insert_line(line) is True

    page = client.get("/lenamuse")
    assert page.status_code == 200
    assert "3.000.000đ" in page.text
    assert "30,0%" in page.text
    assert "1.000.000đ" in page.text
    assert "75.000đ" in page.text
    assert "Đơn LenaMuse trong kỳ" in page.text
    assert "200.000đ" in page.text
    assert "TEST-LENA-1" not in page.text


def test_old_db_without_app_meta_still_loads_and_saves(client):
    create_owner(client)
    lm, db = _lm(), _db()
    with db.get_conn() as conn:
        conn.execute("DROP TABLE IF EXISTS app_meta")
    assert lm.load_settings()["shop_name"] == "LenaMuse"
    lm.save_settings(_form(shop_name="LenaMuse Mới"))
    assert lm.load_settings()["shop_name"] == "LenaMuse Mới"


def test_lenamuse_is_not_a_grantable_sidebar_item(client):
    create_owner(client)
    from app import sidebar as sb

    assert "lenamuse" not in sb.all_ids()
    accounts = client.get("/accounts")
    assert 'name="sidebar_lenamuse"' not in accounts.text


def test_inline_scripts_pass_node_check_empty_state(client, tmp_path):
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        import pytest

        pytest.skip("không có node trên máy chạy test")
    create_owner(client)
    for index, path in enumerate(("/lenamuse", "/ceo")):
        html = client.get(path).text
        scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
        assert scripts
        for script_index, script in enumerate(scripts):
            file_path = tmp_path / f"inline-{index}-{script_index}.js"
            file_path.write_text(script, encoding="utf-8")
            result = subprocess.run(
                [node, "--check", str(file_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 0, result.stderr
