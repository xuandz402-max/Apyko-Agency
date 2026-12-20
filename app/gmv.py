"""Chỉ số quảng cáo Shopee GMV Max (pure functions, không I/O).

Toàn bộ tiền tệ tính bằng VNĐ:
- CTR%  = click / lượt_xem
- CIR%  = chi_phí_qc / doanh_thu
- CPC   = chi_phí_qc / click (VNĐ)
- CR%   = chuyển_đổi / click
- AOV   = doanh_thu / chuyển_đổi (VNĐ, dùng conversions làm số đơn)
- ROAS  = doanh_thu / chi_phí_qc
Chia cho 0 → None (UI hiển thị "—"), giống IFERROR trong sheet.
"""

import math
import re
from datetime import datetime

# Tên sản phẩm lấy từ Google Sheet thật của user. Chỉ seed khi bảng đang
# trống hoàn toàn (không seed lại khi đã có dữ liệu).
GMV_SEED_PRODUCTS = [
    "ỐC NỞ CAMP MỚI",
    "LIỀM",
    "XÀ BÔNG NGHỆ",
    "ĐEN TÓC",
    "MẶT NẠ ĐỊNH HÌNH",
]

_INT_FIELDS = {
    "views": "Lượt xem",
    "clicks": "Lượt click",
    "conversions": "Lượt chuyển đổi",
}
_MONEY_FIELDS = {
    "revenue_vnd": "Doanh thu (VNĐ)",
    "ad_cost": "Chi phí quảng cáo (VNĐ)",
}
# Trần một dòng/ngày của một sản phẩm: đủ rộng cho số liệu thật nhưng chặn
# giá trị cực đoan trước khi ghi SQLite (tránh tràn INTEGER/lỗi giữa lô).
_MAX_COUNT = 1_000_000_000
_MAX_MONEY_VND = 1_000_000_000_000


def _num(value) -> float:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return 0.0
    if isinstance(value, bool):
        raise TypeError("not a number")
    return float(value)


_GROUPED_THOUSAND = re.compile(r"^-?\d{1,3}([.,]\d{3})+$")


def _strip_thousand_seps(value):
    """Chuỗi tiền có dấu chấm/phẩy ngăn cách nghìn ("8.513.000") -> bỏ dấu ngăn.

    Chỉ áp cho ô tiền: số thập phân thường ("1.5") giữ nguyên ý nghĩa.
    """
    if isinstance(value, str):
        s = value.strip().replace(" ", "")
        if _GROUPED_THOUSAND.match(s):
            return s.replace(".", "").replace(",", "")
    return value


def calc_gmv(entry: dict) -> dict:
    """Tính các chỉ số dẫn xuất. Server luôn tự tính lại, không tin client."""
    views = _num(entry.get("views"))
    clicks = _num(entry.get("clicks"))
    conv = _num(entry.get("conversions"))
    revenue = _num(entry.get("revenue_vnd"))
    cost = _num(entry.get("ad_cost"))

    def pct(n: float, d: float):
        if d == 0:
            return None
        return round(n / d * 100, 2)

    def money(n: float, d: float):
        if d == 0:
            return None
        return round(n / d, 2)

    return {
        "ctr": pct(clicks, views),
        "cir": pct(cost, revenue),
        "cpc": money(cost, clicks),
        "cr": pct(conv, clicks),
        "aov": money(revenue, conv),
        "roas": money(revenue, cost),
    }


def validate_gmv_entry(data: dict) -> tuple:
    """Kiểm tra dòng nhập liệu. Trả về (clean, errors); clean chỉ có field hợp lệ."""
    if not isinstance(data, dict):
        return {}, {"body": "Body phải là một object JSON."}
    errors: dict = {}
    clean: dict = {}

    raw_date = data.get("date")
    raw_date = raw_date.strip() if isinstance(raw_date, str) else ""
    try:
        datetime.strptime(raw_date, "%Y-%m-%d")
        clean["date"] = raw_date
    except ValueError:
        errors["date"] = "Ngày phải đúng định dạng YYYY-MM-DD và là ngày hợp lệ."

    # Ngày kết thúc cho dòng gộp theo kỳ (tuần/tháng): trống = dòng 1 ngày.
    # Đường nạp tiện ích/Excel không gửi end_date nên hành vi cũ giữ nguyên.
    raw_end = data.get("end_date")
    raw_end = raw_end.strip() if isinstance(raw_end, str) else raw_end
    if raw_end in (None, ""):
        clean["end_date"] = None
    elif not isinstance(raw_end, str):
        errors["end_date"] = "Ngày kết thúc phải đúng định dạng YYYY-MM-DD và là ngày hợp lệ."
    else:
        try:
            datetime.strptime(raw_end, "%Y-%m-%d")
        except ValueError:
            errors["end_date"] = (
                "Ngày kết thúc phải đúng định dạng YYYY-MM-DD và là ngày hợp lệ."
            )
        else:
            if "date" in clean and raw_end < clean["date"]:
                errors["end_date"] = "Ngày kết thúc phải từ ngày bắt đầu trở đi."
            elif "date" in clean and raw_end == clean["date"]:
                clean["end_date"] = None  # khoảng 1 ngày = dòng ngày đơn
            else:
                clean["end_date"] = raw_end

    for field, label in _INT_FIELDS.items():
        try:
            val = _num(data.get(field))
        except OverflowError:
            errors[field] = (
                f"{label} phải là số nguyên hữu hạn từ 0 đến "
                f"{_MAX_COUNT:,}.".replace(",", ".")
            )
            continue
        except (TypeError, ValueError):
            errors[field] = f"{label} phải là số nguyên >= 0."
            continue
        if not math.isfinite(val) or val < 0 or val > _MAX_COUNT or not val.is_integer():
            errors[field] = (
                f"{label} phải là số nguyên hữu hạn từ 0 đến "
                f"{_MAX_COUNT:,}.".replace(",", ".")
            )
        else:
            clean[field] = int(val)

    for field, label in _MONEY_FIELDS.items():
        try:
            val = _num(_strip_thousand_seps(data.get(field)))
        except OverflowError:
            errors[field] = (
                f"{label} phải là số hữu hạn từ 0 đến "
                f"{_MAX_MONEY_VND:,}.".replace(",", ".")
            )
            continue
        except (TypeError, ValueError):
            errors[field] = f"{label} phải là số >= 0."
            continue
        if not math.isfinite(val) or val < 0 or val > _MAX_MONEY_VND:
            errors[field] = (
                f"{label} phải là số hữu hạn từ 0 đến "
                f"{_MAX_MONEY_VND:,}.".replace(",", ".")
            )
        else:
            clean[field] = round(val, 2)

    note = data.get("action_note")
    clean["action_note"] = note.strip() if isinstance(note, str) else ""
    return clean, errors
