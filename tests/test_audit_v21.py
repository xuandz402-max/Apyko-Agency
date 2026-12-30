"""Hồi quy rà soát toàn app bản 21: số, kỳ, import, quyền và trạng thái trống."""

import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from conftest import create_owner


def test_safe_banner_blocks_fake_success_and_link_error(client):
    from app.routes import _safe_banner

    assert _safe_banner("Đã chuyển 100 triệu", "msg") is None
    assert _safe_banner("Đã lưu hồ sơ LenaMuse.", "msg") == "Đã lưu hồ sơ LenaMuse."
    assert "http" not in _safe_banner("Lỗi https://example.invalid", "err")


def test_extension_timestamp_shop_fee_and_daily_compare_rules(client):
    from app import extension_import as ei

    # Giờ không ghi múi giờ được hiểu là giờ Việt Nam: 07:00 VN = 00:00 UTC.
    assert ei.parse_timestamp("2026-12-30T07:00:00").startswith("2026-12-30T00:00:00")
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    assert ei.parse_timestamp(future) is None
    assert ei.validate_shop("LENA-MUSE")[0] == "LenaMuse"
    totals = ei.fee_label_totals(
        [
            {"fees": {"Phí cố định": -1000}},
            {"fees": {" phí   cố định ": -2000}},
        ]
    )
    assert totals == [{"label": "Phí cố định", "amount": -3000}]
    assert "aov" not in ei.DAILY_COMPARE_FIELDS
    assert "conv_rate" not in ei.DAILY_COMPARE_FIELDS


def test_gmv_future_and_range_entry_not_double_counted(client):
    from app import gmv

    future = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    _clean, errors = gmv.validate_gmv_entry({"date": future})
    assert "date" in errors
    entries = [
        {"product_id": 1, "date": "2026-12-01", "end_date": "2026-12-07"},
        {"product_id": 1, "date": "2026-12-03", "end_date": None},
        {"product_id": 2, "date": "2026-12-01", "end_date": "2026-12-07"},
    ]
    included, excluded = gmv.select_entries_for_range(
        entries, "2026-12-01", "2026-12-07"
    )
    assert excluded == 1
    assert len(included) == 2


def test_range_notice_and_future_clamp(client):
    from app import rangeview

    bad = rangeview.resolve_range(
        {"from": "2026-12-10", "to": "2026-12-01"}, "2026-12-30"
    )
    assert bad["notice"]
    clamped = rangeview.resolve_range(
        {"from": "2026-12-01", "to": "2027-02-01"}, "2026-12-30"
    )
    assert clamped["cur_end"] == "2026-12-30"
    assert "kẹp" in clamped["notice"]


def test_affiliate_count_rate_and_cvr_guards(client):
    from app import affiliate

    clean, errors = affiliate.validate_affiliate_payload(
        {
            "product_name": "Giày",
            "affiliate_link": "javascript:alert(1)",
            "commission_rate": "101",
            "clicks": "1.5",
            "orders": "1.234",
        }
    )
    assert clean["orders"] == 1234
    assert "clicks" in errors
    assert "commission_rate" in errors
    assert "affiliate_link" in errors
    assert affiliate.calc_affiliate(
        {"clicks": 10, "orders": 11, "commission_received": 1000}
    )["cvr_over_100"] is True


def test_orders_ad_at_mismatch_and_status_conflict_flagged(client):
    from app import orders

    base = {
        "shop": "LenaMuse",
        "status": "Đã giao",
        "order_date": "2026-12-30",
        "qty": 1,
        "qty_returned": 0,
        "amount_ac": 100000,
        "voucher_shop": 0,
        "voucher_shopee": 0,
        "order_total_ad": 100000,
        "buyer_paid_at": 50000,
        "shopee_coin": 0,
        "ship_buyer": 0,
    }
    rollup = orders.rollup_order("A1", [base])
    assert rollup["ad_at_mismatch"] is True
    assert rollup["flagged"] is True
    assert orders.is_main_order(rollup) is False

    conflict = orders.rollup_order(
        "A2",
        [
            {**base, "buyer_paid_at": 100000},
            {**base, "status": "Đang giao", "buyer_paid_at": 100000},
        ],
    )
    assert conflict["status_conflict"] is True
    assert conflict["flagged"] is True


def test_main_pages_render_empty_and_inline_js_parses(client, tmp_path):
    create_owner(client)
    paths = [
        "/",
        "/ceo",
        "/lenamuse",
        "/products",
        "/products/new",
        "/analysis",
        "/analysis/don-hang",
        "/uni",
        "/seeding",
        "/accounts",
        "/gmv",
        "/bao-cao",
        "/checklist",
        "/checklist/board",
        "/checklist/admin",
        "/thong-bao",
        "/dinh-gia",
        "/sao-luu",
        "/kpi",
        "/cskh",
        "/affiliate",
        "/tiktok-onboard",
        "/shopee-onboard",
    ]
    scripts = []
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)
        assert "Trao Giá Trị - Nhận Niềm Tin" in response.text
        scripts.extend(
            re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", response.text, re.S)
        )
    assert scripts
    for index, script in enumerate(scripts):
        if not script.strip():
            continue
        js_file = tmp_path / f"inline-{index}.js"
        js_file.write_text(script, encoding="utf-8")
        result = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (index, result.stderr)


def test_edit_missing_ids_are_404_not_blank_add_form(client):
    create_owner(client)
    for path in (
        "/accounts?tab=shop&edit=999999",
        "/cskh?edit=999999",
        "/affiliate?tab=theo-doi&edit=999999",
    ):
        response = client.get(path)
        assert response.status_code == 404, (path, response.status_code)


def test_fake_banner_not_rendered(client):
    create_owner(client)
    response = client.get("/products?msg=Da+chuyen+100+trieu")
    assert response.status_code == 200
    assert "Da chuyen 100 trieu" not in response.text


def test_no_old_money_or_seed_labels_in_templates():
    root = Path(__file__).resolve().parents[1]
    templates = "\n".join(
        path.read_text(encoding="utf-8") for path in (root / "templates").glob("*.html")
    )
    assert "No Data" not in templates
    assert "ỐC NỞ CAMP MỚI" not in templates
    assert "dashboard.html" not in templates
