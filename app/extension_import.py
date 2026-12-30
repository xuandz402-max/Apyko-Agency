"""Validate payload tiện ích Chrome gửi về Apyko (hàm thuần, không I/O).

Ba nguồn: snapshot đơn chờ gửi, phí từng đơn đã thanh toán, Báo cáo ngày.
Nguyên tắc: validate chặt từng dòng, dòng lỗi báo đích danh, không lưu
PII người mua, không suy đoán trường Shopee chưa kiểm chứng.
"""

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MAX_ROWS = 5000
MAX_QTY = 999
MAX_MONEY = 10**12
_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$")


def _clean(value, limit=200) -> str:
    return " ".join(str(value or "").split())[:limit]


def parse_timestamp(value) -> str | None:
    """ISO timestamp -> ISO UTC; sai/thiếu -> None."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # Timestamp không ghi múi giờ từ máy người dùng Việt Nam: hiểu là
        # giờ Việt Nam, không lặng lẽ coi là UTC (lệch 7 giờ).
        parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    parsed_utc = parsed.astimezone(timezone.utc)
    if parsed_utc > datetime.now(timezone.utc) + timedelta(minutes=5):
        return None
    return parsed_utc.isoformat()


def validate_shop(value) -> tuple:
    shop = _clean(value, 80)
    if not shop:
        return "", "Thiếu tên shop (shop)."
    # Chuẩn hóa biến thể tên shop đang vận hành để không tách hai kho số.
    compact = re.sub(r"[^a-z0-9]", "", shop.casefold())
    if compact == "lenamuse":
        shop = "LenaMuse"
    return shop, ""


def split_variation(variation: str, color: str = "", size: str = "") -> tuple:
    """Tách 'Be - 37' -> ('Be', '37'); giữ nguyên nếu đã có màu/size riêng."""
    color = _clean(color, 80)
    size = _clean(size, 40)
    variation = _clean(variation, 160)
    if color and size:
        return color, size
    if variation:
        parts = re.split(r"\s+-\s+", variation)
        if len(parts) >= 2:
            return color or _clean(" - ".join(parts[:-1]), 80), size or _clean(parts[-1], 40)
        if not color and not size:
            return variation, ""
    return color, size


def validate_pending_rows(rows) -> tuple:
    """-> (lines, errors, warnings, duplicates).

    Dòng thiếu SKU/màu-size vẫn được lưu trong snapshot (để tổng đôi khớp
    trang Shopee) nhưng vào warnings báo đích danh; dòng sai cấu trúc
    (thiếu mã đơn, SL không hợp lệ) bị loại và vào errors.
    Trùng hoàn toàn trong một lần gửi chỉ giữ một dòng.
    """
    lines: list = []
    errors: list = []
    warnings: list = []
    seen: set = set()
    duplicates = 0
    for i, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            errors.append({"row": i, "errors": ["Dòng phải là một object JSON."]})
            continue
        order_id = _clean(row.get("order_id") or row.get("order_sn"), 64)
        sku = _clean(row.get("sku"), 80).upper()
        product_name = _clean(row.get("product_name") or row.get("name"), 300)
        variation = _clean(row.get("variation"), 160)
        color, size = split_variation(
            variation, row.get("color") or "", row.get("size") or ""
        )
        qty_raw = row.get("qty", row.get("quantity"))
        row_errors = []
        if not order_id or not _ORDER_ID_RE.match(order_id):
            row_errors.append("Thiếu mã đơn hợp lệ (order_id).")
        qty = None
        if isinstance(qty_raw, bool) or qty_raw is None:
            row_errors.append("Số lượng (qty) phải là số nguyên 1-999.")
        else:
            try:
                qty = int(qty_raw)
            except (TypeError, ValueError):
                qty = None
            if qty is None or str(qty_raw).strip() not in (str(qty), f"{qty}.0"):
                row_errors.append("Số lượng (qty) phải là số nguyên 1-999.")
                qty = None
            elif qty < 1 or qty > MAX_QTY:
                row_errors.append("Số lượng (qty) phải là số nguyên 1-999.")
                qty = None
        if row_errors:
            errors.append({"row": i, "order_id": order_id, "errors": row_errors})
            continue
        key = (order_id, sku, color.casefold(), size.casefold(), qty)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        line = {
            "order_id": order_id,
            "sku": sku,
            "qty": qty,
            "color": color,
            "size": size,
            "variation": variation,
            "product_name": product_name,
        }
        lines.append(line)
        missing = []
        if not sku:
            missing.append("thiếu SKU")
        if not color:
            missing.append("thiếu màu")
        if not size:
            missing.append("thiếu size")
        if missing:
            warnings.append({
                "row": i,
                "order_id": order_id,
                "product_name": product_name,
                "errors": [
                    ", ".join(missing)
                    + (f' — "{product_name}"' if product_name else "")
                ],
            })
    return lines, errors, warnings, duplicates


def _money_int(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace(" ", "").replace("đ", "").replace("₫", "")
        if re.match(r"^-?\d{1,3}([.,]\d{3})+$", text):
            text = text.replace(".", "").replace(",", "")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or abs(number) > MAX_MONEY:  # NaN / quá lớn
        return None
    return int(round(number))


def validate_fee_rows(rows) -> tuple:
    """-> (records, errors, duplicates). Trùng mã đơn trong lô: dòng cuối thắng.

    Chỉ lưu đúng trường bộ đọc phí đã kiểm chứng: mã đơn, ngày/trạng thái/
    phương thức thanh toán trên bảng, số tiền bảng, dict nhãn phí -> tiền,
    ghi chú. Không lưu detailText nguyên văn hay PII.
    """
    by_order: dict = {}
    errors: list = []
    duplicates = 0
    for i, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            errors.append({"row": i, "errors": ["Dòng phải là một object JSON."]})
            continue
        order_id = _clean(row.get("order_id") or row.get("orderId"), 64)
        row_errors = []
        if not order_id or not _ORDER_ID_RE.match(order_id):
            row_errors.append("Thiếu mã đơn hợp lệ (order_id).")
        fees_raw = row.get("fees") or {}
        fees: dict = {}
        if not isinstance(fees_raw, dict):
            row_errors.append("fees phải là object nhãn phí -> số tiền.")
        elif len(fees_raw) > 100:
            row_errors.append("Một đơn tối đa 100 khoản phí.")
        else:
            for label, amount in fees_raw.items():
                clean_label = _clean(label, 120)
                value = _money_int(amount)
                if not clean_label:
                    row_errors.append("Có khoản phí thiếu nhãn.")
                elif value is None:
                    row_errors.append(f'Khoản "{clean_label}" không phải số tiền hợp lệ.')
                else:
                    fees[clean_label] = value
        table_amount = row.get("table_amount")
        if table_amount is not None:
            table_amount = _money_int(table_amount)
            if table_amount is None:
                row_errors.append("Số tiền thanh toán trên bảng không hợp lệ.")
        if row_errors:
            errors.append({"row": i, "order_id": order_id, "errors": row_errors})
            continue
        if order_id in by_order:
            duplicates += 1
        by_order[order_id] = {
            "order_id": order_id,
            "payment_date": _clean(row.get("payment_date"), 40),
            "status": _clean(row.get("status"), 120),
            "payment_method": _clean(row.get("payment_method"), 120),
            "table_amount": table_amount,
            "fees": fees,
            "note": _clean(row.get("note"), 300),
        }
    return list(by_order.values()), errors, duplicates


# Nhãn được tính vào "tổng khoản phí đọc được": chỉ khoản phí/thuế/giảm trừ,
# không cộng doanh thu/tổng/thanh toán/giá để tránh cộng trùng.
_FEE_LABEL_RE = re.compile(
    r"phí|thuế|voucher|chiết khấu|điều chỉnh|hoa hồng|affiliate", re.IGNORECASE
)
_FEE_EXCLUDE_RE = re.compile(
    r"doanh thu|tổng|thanh toán|giá|thực nhận|hoàn tiền", re.IGNORECASE
)


def fee_label_totals(records: list) -> list:
    totals: dict = {}
    for record in records or []:
        fees = record.get("fees") or {}
        if isinstance(fees, str):
            import json

            try:
                fees = json.loads(fees)
            except ValueError:
                fees = {}
        for label, amount in fees.items():
            if _FEE_LABEL_RE.search(label) and not _FEE_EXCLUDE_RE.search(label):
                display = " ".join(str(label).split())
                key = display.casefold()
                if key not in totals:
                    totals[key] = {"label": display, "amount": 0}
                totals[key]["amount"] += int(amount)
    return sorted(totals.values(), key=lambda item: -abs(item["amount"]))


DAILY_COMPARE_FIELDS = [
    "rev_product", "rev_live", "rev_video", "rev_aff_link", "rev_affiliate",
    "ad_gmv", "ad_cost",
]


def daily_conflict(existing: dict | None, clean: dict) -> bool:
    """Quy tắc nguồn Báo cáo ngày.

    Tiện ích chỉ tạo mới hoặc cập nhật dòng do chính tiện ích ghi trước đó.
    Dòng nhập tay/nạp file có số khác -> xung đột, không ghi đè lặng lẽ;
    số giống hệt -> không xung đột (gửi lại idempotent).
    """
    if existing is None:
        return False
    if (existing.get("source") or "manual") == "extension":
        return False
    for field in DAILY_COMPARE_FIELDS:
        old = float(existing.get(field) or 0)
        new = float(clean.get(field) or 0)
        if abs(old - new) > 0.005:
            return True
    return False
