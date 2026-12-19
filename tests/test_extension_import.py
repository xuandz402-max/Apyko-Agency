"""Đầu nhận số GMV từ tiện ích Chrome: mã kết nối + POST /api/import/gmv + CORS hẹp."""

import json
import math
import re

from conftest import activate, create_owner, create_staff, login, logout

ROW = {
    "date": "2026-12-17",
    "product_name": "Lenamuse_05/12",
    "views": 91600,
    "clicks": 2900,
    "conversions": 48,
    "revenue_vnd": 8513000,
    "ad_cost": 977000,
}


def _owner_token(client) -> str:
    """Đọc mã kết nối từ thẻ trên trang GMV (chủ shop đang đăng nhập)."""
    html = client.get("/gmv").text
    m = re.search(r'id="extensionToken"[^>]*value="([^"]+)"', html)
    assert m, "Thẻ Kết nối tiện ích Chrome phải hiện mã cho chủ shop"
    return m.group(1)


def _post_import(client, rows, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Apyko-Token"] = token
    # allow_nan để gửi đúng các literal NaN/Infinity mà client JSON lỏng có thể gửi.
    body = json.dumps({"rows": rows}, allow_nan=True)
    return client.post("/api/import/gmv", content=body, headers=headers)


def test_import_requires_valid_token(client):
    create_owner(client)
    token = _owner_token(client)
    logout(client)  # tiện ích gọi không cần session, chỉ cần mã
    assert _post_import(client, [ROW]).status_code == 401
    assert _post_import(client, [ROW], token="ma-sai").status_code == 401
    r = _post_import(client, [ROW], token=token)
    assert r.status_code == 200, r.text


def test_import_creates_product_and_entry(client):
    create_owner(client)
    token = _owner_token(client)
    r = _post_import(client, [ROW], token=token)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["created"] == 1 and data["updated"] == 0 and data["skipped"] == 0
    assert data["errors"] == []
    assert data["created_products"] == ["Lenamuse_05/12"]

    products = client.get("/api/gmv/products").json()["products"]
    product = next(p for p in products if p["name"] == "Lenamuse_05/12")
    entries = client.get(f"/api/gmv/products/{product['id']}/entries").json()["entries"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["date"] == "2026-12-17"
    assert entry["views"] == 91600 and entry["clicks"] == 2900
    assert entry["conversions"] == 48
    assert entry["revenue_vnd"] == 8513000 and entry["ad_cost"] == 977000
    assert entry["updated_by"] == "Tiện ích Chrome"


def test_import_reimport_updates_not_duplicates(client):
    create_owner(client)
    token = _owner_token(client)
    assert _post_import(client, [ROW], token=token).json()["created"] == 1

    changed = {**ROW, "views": 100000, "revenue_vnd": 9000000, "ad_cost": 1000000}
    data = _post_import(client, [changed], token=token).json()
    assert data["created"] == 0 and data["updated"] == 1 and data["skipped"] == 0
    assert data["created_products"] == []

    products = client.get("/api/gmv/products").json()["products"]
    product = next(p for p in products if p["name"] == "Lenamuse_05/12")
    entries = client.get(f"/api/gmv/products/{product['id']}/entries").json()["entries"]
    assert len(entries) == 1  # cập nhật dòng cũ, không nhân đôi
    assert entries[0]["views"] == 100000
    assert entries[0]["revenue_vnd"] == 9000000


def test_import_bad_row_skipped_good_row_saved(client):
    create_owner(client)
    token = _owner_token(client)
    bad = {**ROW, "date": "17/12/2026", "product_name": "SP LỖI"}
    no_name = {**ROW, "product_name": "  "}
    data = _post_import(client, [bad, ROW, no_name], token=token).json()
    assert data["created"] == 1
    assert data["skipped"] == 2
    assert [e["row"] for e in data["errors"]] == [1, 3]

    products = client.get("/api/gmv/products").json()["products"]
    assert any(p["name"] == "Lenamuse_05/12" for p in products)
    assert not any(p["name"] == "SP LỖI" for p in products)


def test_import_non_finite_and_huge_numbers_skipped_good_row_saved(client):
    create_owner(client)
    token = _owner_token(client)
    invalid_rows = [
        {**ROW, "product_name": "SP NAN XEM", "views": math.nan},
        {**ROW, "product_name": "SP INF CLICK", "clicks": math.inf},
        {**ROW, "product_name": "SP HUGE DON", "conversions": 10**30},
        {**ROW, "product_name": "SP NAN DOANH THU", "revenue_vnd": math.nan},
        {**ROW, "product_name": "SP INF CHI PHI", "ad_cost": math.inf},
        {**ROW, "product_name": "SP HUGE DOANH THU", "revenue_vnd": 10**30},
        {**ROW, "product_name": "SP HUGE CHI PHI", "ad_cost": 10**30},
    ]

    r = _post_import(client, [*invalid_rows, ROW], token=token)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["created"] == 1
    assert data["skipped"] == len(invalid_rows)
    assert [e["row"] for e in data["errors"]] == list(range(1, len(invalid_rows) + 1))
    reasons = " ".join(
        reason for error in data["errors"] for reason in error["errors"]
    )
    for field in ("views", "clicks", "conversions", "revenue_vnd", "ad_cost"):
        assert f"{field}:" in reasons
    assert "hữu hạn" in reasons

    products = client.get("/api/gmv/products").json()["products"]
    assert any(p["name"] == "Lenamuse_05/12" for p in products)
    assert not any(p["name"].startswith("SP ") for p in products)


def test_import_duplicate_in_same_batch_last_wins(client):
    """Khớp nạp file: trùng sản phẩm + ngày trong cùng lô -> dòng cuối thắng."""
    create_owner(client)
    token = _owner_token(client)
    first = {**ROW, "views": 1}
    last = {**ROW, "views": 222}
    data = _post_import(client, [first, last], token=token).json()
    assert data["created"] == 1 and data["skipped"] == 1

    products = client.get("/api/gmv/products").json()["products"]
    product = next(p for p in products if p["name"] == "Lenamuse_05/12")
    entries = client.get(f"/api/gmv/products/{product['id']}/entries").json()["entries"]
    assert len(entries) == 1 and entries[0]["views"] == 222


def test_regenerate_token_kills_old_token(client):
    create_owner(client)
    old_token = _owner_token(client)
    r = client.post("/api/gmv/extension-token/regenerate")
    assert r.status_code == 200, r.text
    new_token = r.json()["token"]
    assert new_token and new_token != old_token
    assert _owner_token(client) == new_token

    logout(client)
    assert _post_import(client, [ROW], token=old_token).status_code == 401
    assert _post_import(client, [ROW], token=new_token).status_code == 200


def test_token_masked_by_default_but_copy_uses_real_token(client):
    create_owner(client)
    html = client.get("/gmv").text
    token = _owner_token(client)

    input_tag = re.search(r'<input[^>]*id="extensionToken"[^>]*>', html)
    assert input_tag, "Không thấy ô mã kết nối"
    assert 'type="password"' in input_tag.group(0)
    assert f'value="{token}"' in input_tag.group(0)
    assert 'id="btnToggleToken"' in html
    assert "Hiện mã" in html
    assert "navigator.clipboard.writeText(input.value)" in html


def test_token_card_and_regenerate_owner_only(client):
    create_owner(client)
    token = _owner_token(client)
    code = create_staff(client, "nv_gmv", perms=("sidebar_gmv",))
    logout(client)
    activate(client, "nv_gmv", code)
    login(client, "nv_gmv", "matkhau123")

    html = client.get("/gmv").text
    assert "Kết nối tiện ích Chrome" not in html
    assert token not in html
    assert client.post("/api/gmv/extension-token/regenerate").status_code == 403


def test_import_audit_log_written(client):
    create_owner(client)
    token = _owner_token(client)
    _post_import(client, [ROW, {**ROW, "date": "hỏng"}], token=token)

    from app import database as db

    logs = db.import_audit_log_list(5)
    assert logs, "Phải có nhật ký nạp"
    latest = logs[0]
    assert latest["source"] == "tiện ích Chrome"
    assert latest["kind"] == "gmv"
    assert latest["created_count"] == 1
    assert latest["updated_count"] == 0
    assert latest["skipped_count"] == 1


def test_import_audit_detail_limits_created_product_names(client):
    create_owner(client)
    token = _owner_token(client)
    rows = [
        {**ROW, "product_name": f"SP-AUDIT-{i:03d}"}
        for i in range(1, 56)
    ]
    data = _post_import(client, rows, token=token).json()
    assert data["created"] == 55
    assert len(data["created_products"]) == 55

    from app import database as db

    detail = db.import_audit_log_list(1)[0]["detail"]
    assert "tạo mới 55 sản phẩm" in detail
    assert "SP-AUDIT-001" in detail
    assert "SP-AUDIT-050" in detail
    assert "SP-AUDIT-051" not in detail
    assert "và 5 sản phẩm nữa" in detail


def test_cors_only_for_extension_import_path(client):
    create_owner(client)
    token = _owner_token(client)
    origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"

    preflight = client.options(
        "/api/import/gmv",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, x-apyko-token",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == origin
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "X-Apyko-Token" in preflight.headers["access-control-allow-headers"]

    r = client.post(
        "/api/import/gmv",
        json={"rows": [ROW]},
        headers={"X-Apyko-Token": token, "Origin": origin},
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin

    # Đường khác trong app không mở CORS.
    other = client.get("/health", headers={"Origin": origin})
    assert "access-control-allow-origin" not in other.headers
    # Origin web thường không được cấp CORS kể cả ở đường import.
    web = client.options(
        "/api/import/gmv",
        headers={"Origin": "https://example.com",
                 "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in web.headers
