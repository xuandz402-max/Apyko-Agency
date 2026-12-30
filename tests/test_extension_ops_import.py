"""Đầu nhận tiện ích: đơn chờ gửi, phí từng đơn, Báo cáo ngày."""

import re
from datetime import datetime, timedelta, timezone

from conftest import create_owner, logout


def _token(client) -> str:
    html = client.get("/gmv").text
    m = re.search(r'id="extensionToken"[^>]*value="([^"]+)"', html)
    assert m
    return m.group(1)


def _post(client, path, body, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Apyko-Token"] = token
    return client.post(path, json=body, headers=headers)


def _now_iso(hours_ago=0):
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


PENDING = {
    "shop": "LenaMuse",
    "rows": [
        {"order_id": "261230ABC123", "sku": "HOH-71", "qty": 1,
         "variation": "Nâu - 37", "product_name": "Giày HOH - 71"},
        {"order_id": "261230ABC124", "sku": "HOH-71", "qty": 2,
         "color": "Nâu", "size": "37", "product_name": "Giày HOH - 71"},
        {"order_id": "261230ABC124", "sku": "HOH-71", "qty": 2,
         "color": "Nâu", "size": "37", "product_name": "Giày HOH - 71"},
        {"order_id": "261230ABC125", "sku": "", "qty": 1,
         "variation": "", "product_name": "Giày chưa có mã"},
        {"order_id": "", "sku": "PS-08", "qty": 1, "variation": "Be - 38"},
    ],
}


def test_pending_requires_token_and_snapshot_replaces(client):
    create_owner(client)
    token = _token(client)
    logout(client)
    body = {**PENDING, "captured_at": _now_iso()}
    assert _post(client, "/api/import/pending-orders", body).status_code == 401
    assert _post(client, "/api/import/pending-orders", body, "sai").status_code == 401

    r = _post(client, "/api/import/pending-orders", body, token)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["orders"] == 3 and data["pairs"] == 4 and data["lines"] == 3
    assert data["duplicates"] == 1 and len(data["errors"]) == 1
    assert len(data["warnings"]) == 1
    assert "Giày chưa có mã" in data["warnings"][0]["errors"][0]

    # Gửi lại snapshot mới: thay ảnh cũ, không cộng dồn đơn đã gửi đi.
    body2 = {
        "shop": "LenaMuse",
        "captured_at": _now_iso(),
        "rows": [{"order_id": "261230XYZ999", "sku": "PS-08", "qty": 1,
                  "variation": "Trắng kem - 38"}],
    }
    r2 = _post(client, "/api/import/pending-orders", body2, token)
    assert r2.json()["orders"] == 1 and r2.json()["pairs"] == 1

    from app import database as db

    snap = db.pending_snapshot_latest("LenaMuse")
    assert [line["order_id"] for line in snap["lines"]] == ["261230XYZ999"]
    audits = [a for a in db.import_audit_log_list() if a["kind"] == "pending_orders"]
    assert len(audits) == 2


def test_pending_empty_snapshot_and_lenamuse_page(client):
    create_owner(client)
    token = _token(client)
    html = client.get("/lenamuse").text
    assert "Chưa có ảnh chụp đơn chờ gửi" in html
    assert "Chưa có phí từng đơn" in html

    body = {**PENDING, "captured_at": _now_iso(hours_ago=30)}
    assert _post(client, "/api/import/pending-orders", body, token).status_code == 200
    html = client.get("/lenamuse").text
    assert "Đơn chờ gửi từ tiện ích Chrome" in html
    assert "HOH-71" in html and "Nâu" in html
    assert "cũ hơn 24 giờ" in html


FEES = {
    "shop": "LenaMuse",
    "rows": [
        {"order_id": "261220FEE001", "payment_date": "20/12/2026",
         "status": "Đã thanh toán", "payment_method": "Ví ShopeePay",
         "table_amount": 150000,
         "fees": {"Doanh thu sản phẩm": 175000, "Phí cố định": -28875,
                  "Phí thanh toán": -10500, "Tổng thanh toán": 135625},
         "note": ""},
        {"order_id": "261220FEE002", "payment_date": "21/12/2026",
         "status": "Đã thanh toán", "payment_method": "COD",
         "table_amount": 120000,
         "fees": {"Phí cố định": -20000, "Thuế GTGT": -1000}},
        {"order_id": "261220FEE001", "payment_date": "20/12/2026",
         "status": "Đã thanh toán", "payment_method": "Ví ShopeePay",
         "table_amount": 151000,
         "fees": {"Phí cố định": -29000}},
        {"order_id": "", "fees": {}},
    ],
}


def test_order_fees_idempotent_and_summary(client):
    create_owner(client)
    token = _token(client)
    body = {**FEES, "extracted_at": _now_iso()}
    assert _post(client, "/api/import/order-fees", body).status_code == 401
    r = _post(client, "/api/import/order-fees", body, token)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["created"] == 2 and data["updated"] == 0
    assert data["duplicates"] == 1 and len(data["errors"]) == 1

    r2 = _post(client, "/api/import/order-fees", body, token)
    assert r2.json()["created"] == 0 and r2.json()["updated"] == 2

    from app import database as db
    from app import lenamuse

    records = db.order_fees_list("LenaMuse")
    assert len(records) == 2
    summary = lenamuse.fees_summary(lenamuse.load_settings())
    assert summary["orders"] == 2 and summary["orders_with_fees"] == 2
    # Chỉ nhãn phí/thuế: -29000 + -20000 + -1000, không cộng doanh thu/tổng.
    assert summary["fee_total"] == -50000
    html = client.get("/lenamuse").text
    assert "Phí từng đơn đã lấy từ tiện ích" in html
    assert "chưa phải lãi" in html
    audits = [a for a in db.import_audit_log_list() if a["kind"] == "order_fees"]
    assert len(audits) == 2


def _daily_row(date="2026-12-29", revenue=1000000):
    return {
        "date": date, "rev_product": revenue, "rev_live": 0, "rev_video": 0,
        "rev_aff_link": 0, "rev_affiliate": 0, "ad_gmv": 500000,
        "ad_cost": 50000, "aov": 170000, "conv_rate": 3.5,
    }


def test_daily_extension_create_update_and_manual_conflict(client):
    create_owner(client)
    token = _token(client)
    body = {"rows": [_daily_row()]}
    assert _post(client, "/api/import/daily", body).status_code == 401
    r = _post(client, "/api/import/daily", body, token)
    assert r.json()["created"] == 1

    # Gửi lại cùng số / số mới từ tiện ích: cập nhật, không nhân đôi.
    r = _post(client, "/api/import/daily",
              {"rows": [_daily_row(revenue=1100000)]}, token)
    assert r.json()["updated"] == 1

    from app import database as db

    assert db.daily_get("2026-12-29")["source"] == "extension"
    assert db.daily_get("2026-12-29")["rev_product"] == 1100000

    # Người dùng sửa tay -> nguồn manual; tiện ích gửi số khác bị xung đột.
    db.daily_upsert({**_daily_row(revenue=1200000), "note": ""}, "Chủ Shop")
    r = _post(client, "/api/import/daily",
              {"rows": [_daily_row(revenue=1300000)]}, token)
    data = r.json()
    assert data["created"] == 0 and data["updated"] == 0
    assert len(data["conflicts"]) == 1
    assert db.daily_get("2026-12-29")["rev_product"] == 1200000

    # Gửi đúng số nhập tay: idempotent, giữ nguyên nguồn manual.
    r = _post(client, "/api/import/daily",
              {"rows": [_daily_row(revenue=1200000)]}, token)
    assert r.json()["skipped"] == 1 and r.json()["conflicts"] == []
    assert db.daily_get("2026-12-29")["source"] == "manual"
    audits = [a for a in db.import_audit_log_list() if a["kind"] == "daily"]
    assert len(audits) == 4


def test_daily_extension_validation_and_duplicate_in_batch(client):
    create_owner(client)
    token = _token(client)
    body = {"rows": [
        _daily_row(revenue=1000000),
        _daily_row(revenue=2000000),
        {"date": "29/12/2026", "rev_product": -5},
        "khong-phai-object",
    ]}
    r = _post(client, "/api/import/daily", body, token)
    data = r.json()
    assert data["created"] == 1 and data["skipped"] == 3
    from app import database as db

    assert db.daily_get("2026-12-29")["rev_product"] == 2000000
