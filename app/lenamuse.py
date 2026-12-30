"""LenaMuse — hệ vận hành shop giày Shopee trên dữ liệu thật của app.

Module này KHÔNG có bảng số liệu riêng và KHÔNG seed số giả:
- Hồ sơ vận hành (mục tiêu, mã trọng tâm, trần ads...) lưu JSON trong
  app_meta, sửa được trong app, mặc định theo bối cảnh user đã chốt.
- KPI mục tiêu đọc Báo cáo ngày (daily_reports) trong kỳ mục tiêu.
- Từng mã khớp linh hoạt với GMV Max / Định giá / Sản phẩm theo SKU.
- Đơn hàng (nếu có) dùng đúng định nghĩa đối soát của app/orders.py:
  doanh thu dòng hàng chỉ tính đơn KPI chính (đã đối soát, không hủy),
  không lộ thông tin người mua.
Thiếu dữ liệu -> None / "chưa có", tuyệt đối không hiện 0 giả.
"""

import json
import math
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import database as db
from . import extension_import
from . import orders as orders_mod
from .calc import calc_profit
from .daily import calc_daily
from .pricing import calc_pricing

SETTINGS_KEY = "lenamuse_profile_v1"

DEFAULT_SETTINGS = {
    "shop_name": "LenaMuse",
    "platform": "Shopee",
    "focus_skus": ["HOH-71", "PS-08", "ĐH-38"],
    "clearance_skus": ["LN-20"],
    "revenue_target": 150_000_000,
    "goal_start": "2026-12-29",
    "goal_end": "2027-01-31",
    "monthly_loss_cap": 3_000_000,
    "shop_voucher": 15_000,
    "operating_cost_per_order": 5_000,
    "ads_cap_pct": 15.0,
    "profit_floor_per_order": 0,
}

_MAX_MONEY = 1_000_000_000_000
_MAX_SMALL_MONEY = 1_000_000_000
_MAX_SKUS = 20
_GROUPED_THOUSAND = re.compile(r"^-?\d{1,3}([.,]\d{3})+$")


def can_view(user: dict | None) -> bool:
    """Như Dashboard CEO: owner / Leader / Quản trị checklist."""
    if not user:
        return False
    return bool(
        user.get("is_owner")
        or user.get("can_checklist_leader")
        or user.get("can_checklist_admin")
    )


# ------------------------------ định dạng ---------------------------------


def money_vn(value) -> str:
    if value is None:
        return "chưa có"
    return f"{float(value):,.0f}".replace(",", ".") + "đ"


def pct_vn(value, digits: int = 1) -> str:
    if value is None:
        return "chưa có"
    return f"{float(value):.{digits}f}".replace(".", ",") + "%"


def date_vn(iso: str | None) -> str:
    if not iso or len(iso) < 10:
        return "chưa có"
    return f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}"


# ------------------------------ hồ sơ -------------------------------------


def normalize_sku(raw: str) -> str:
    """' hoh - 71 ' -> 'HOH-71'; giữ dấu Đ, bỏ khoảng trắng quanh dấu nối."""
    s = " ".join(str(raw or "").strip().upper().split())
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s+", "-", s)
    return s.strip("-")


def parse_sku_list(raw) -> list:
    """Nhận list hoặc chuỗi ngăn cách bằng dấu phẩy/chấm phẩy/xuống dòng.

    Chuẩn hóa từng mã, bỏ trùng (không phân biệt hoa thường) giữ thứ tự.
    """
    if raw is None:
        parts: list = []
    elif isinstance(raw, list | tuple):
        parts = [str(p) for p in raw]
    else:
        parts = re.split(r"[,;\n]+", str(raw))
    out: list = []
    seen: set = set()
    for part in parts:
        sku = normalize_sku(part)
        if not sku:
            continue
        key = sku.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(sku)
    return out


def _parse_money(raw, label: str, errors: dict, field: str,
                 maximum: int = _MAX_SMALL_MONEY, minimum: int = 0):
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        errors[field] = f"{label} không được trống."
        return None
    if isinstance(raw, bool):
        errors[field] = f"{label} phải là số tiền hợp lệ."
        return None
    value = raw
    if isinstance(value, str):
        value = value.strip().replace(" ", "").replace("đ", "").replace("₫", "")
        if _GROUPED_THOUSAND.match(value):
            value = value.replace(".", "").replace(",", "")
    try:
        number = float(value)
    except (TypeError, ValueError):
        errors[field] = f"{label} phải là số tiền hợp lệ."
        return None
    if not math.isfinite(number) or number < minimum or number > maximum:
        errors[field] = (
            f"{label} phải từ {money_vn(minimum)} đến {money_vn(maximum)}."
        )
        return None
    return int(round(number))


def _parse_pct(raw, label: str, errors: dict, field: str):
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        errors[field] = f"{label} không được trống."
        return None
    if isinstance(raw, bool):
        errors[field] = f"{label} phải là số từ 0 đến 100."
        return None
    value = raw
    if isinstance(value, str):
        value = value.strip().replace("%", "").replace(" ", "").replace(",", ".")
    try:
        number = float(value)
    except (TypeError, ValueError):
        errors[field] = f"{label} phải là số từ 0 đến 100."
        return None
    if not math.isfinite(number) or number < 0 or number > 100:
        errors[field] = f"{label} phải là số từ 0 đến 100."
        return None
    return round(number, 2)


def _parse_date(raw, label: str, errors: dict, field: str):
    """Nhận ISO (YYYY-MM-DD, date-vn.js đổi khi gửi) hoặc DD/MM/YYYY."""
    text = str(raw or "").strip()
    parsed = None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            from datetime import datetime

            parsed = datetime.strptime(text, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None or not (2000 <= parsed.year <= 2100):
        errors[field] = f"{label} phải là ngày hợp lệ dạng DD/MM/YYYY."
        return None
    return parsed


def validate_settings(data) -> tuple:
    """Kiểm tra hồ sơ LenaMuse -> (clean, errors). Không lưu nửa vời:
    caller chỉ ghi khi errors rỗng."""
    if not isinstance(data, dict):
        return {}, {"body": "Dữ liệu hồ sơ không hợp lệ."}
    errors: dict = {}
    clean: dict = {}

    shop_name = " ".join(str(data.get("shop_name") or "").split())
    if not shop_name or len(shop_name) > 80:
        errors["shop_name"] = "Tên shop phải có 1-80 ký tự."
    else:
        clean["shop_name"] = shop_name

    platform = " ".join(str(data.get("platform") or "").split())
    if not platform or len(platform) > 40:
        errors["platform"] = "Sàn bán phải có 1-40 ký tự."
    else:
        clean["platform"] = platform

    focus = parse_sku_list(data.get("focus_skus"))
    if not focus:
        errors["focus_skus"] = "Cần ít nhất 1 mã trọng tâm."
    elif len(focus) > _MAX_SKUS:
        errors["focus_skus"] = f"Tối đa {_MAX_SKUS} mã trọng tâm."
    else:
        clean["focus_skus"] = focus

    clearance = parse_sku_list(data.get("clearance_skus"))
    if len(clearance) > _MAX_SKUS:
        errors["clearance_skus"] = f"Tối đa {_MAX_SKUS} mã bán hết tồn."
    else:
        clean["clearance_skus"] = clearance

    if focus and clearance:
        overlap = {s.casefold() for s in focus} & {s.casefold() for s in clearance}
        if overlap:
            errors["clearance_skus"] = (
                "Mã bán hết tồn không được trùng mã trọng tâm: "
                + ", ".join(sorted(overlap)).upper()
                + "."
            )

    target = _parse_money(
        data.get("revenue_target"), "Doanh thu mục tiêu", errors,
        "revenue_target", maximum=_MAX_MONEY, minimum=1,
    )
    if target is not None:
        clean["revenue_target"] = target

    start = _parse_date(data.get("goal_start"), "Ngày bắt đầu mục tiêu",
                        errors, "goal_start")
    end = _parse_date(data.get("goal_end"), "Ngày kết thúc mục tiêu",
                      errors, "goal_end")
    if start is not None:
        clean["goal_start"] = start.isoformat()
    if end is not None:
        clean["goal_end"] = end.isoformat()
    if start is not None and end is not None:
        if start > end:
            errors["goal_end"] = "Ngày kết thúc phải từ ngày bắt đầu trở đi."
        elif (end - start).days + 1 > 730:
            errors["goal_end"] = "Kỳ mục tiêu tối đa 730 ngày."

    for field, label in (
        ("monthly_loss_cap", "Trần lỗ/tháng"),
        ("shop_voucher", "Voucher shop"),
        ("operating_cost_per_order", "Chi phí vận hành/đơn"),
        ("profit_floor_per_order", "Sàn lãi/đơn"),
    ):
        value = _parse_money(data.get(field), label, errors, field)
        if value is not None:
            clean[field] = value

    ads_cap = _parse_pct(data.get("ads_cap_pct"), "Trần ads (% doanh thu)",
                         errors, "ads_cap_pct")
    if ads_cap is not None:
        clean["ads_cap_pct"] = ads_cap

    return clean, errors


def _sanitize_stored(stored: dict) -> dict:
    """Hồ sơ đã lưu có trường hỏng -> trường đó về mặc định, phần còn lại
    giữ nguyên; không bao giờ crash trang vì JSON cũ/hỏng."""
    settings = dict(DEFAULT_SETTINGS)
    settings["focus_skus"] = list(DEFAULT_SETTINGS["focus_skus"])
    settings["clearance_skus"] = list(DEFAULT_SETTINGS["clearance_skus"])
    for key in DEFAULT_SETTINGS:
        if key not in stored:
            continue
        candidate = {**settings, key: stored[key]}
        clean, errors = validate_settings(candidate)
        if not errors:
            settings = clean
    return settings


def load_settings() -> dict:
    raw = db.app_meta_get(SETTINGS_KEY)
    if not raw:
        return _sanitize_stored({})
    try:
        stored = json.loads(raw)
    except (TypeError, ValueError):
        return _sanitize_stored({})
    if not isinstance(stored, dict):
        return _sanitize_stored({})
    return _sanitize_stored(stored)


def save_settings(data) -> dict:
    clean, errors = validate_settings(data)
    if errors:
        raise ValueError("Hồ sơ LenaMuse chưa hợp lệ: " + "; ".join(errors.values()))
    db.app_meta_set(SETTINGS_KEY, json.dumps(clean, ensure_ascii=False))
    return clean


# ------------------------------ KPI mục tiêu -------------------------------


def _to_date(iso: str) -> date:
    return date.fromisoformat(iso)


def goal_kpi(settings: dict, reports: list, today: str) -> dict:
    """KPI kỳ mục tiêu từ Báo cáo ngày thật. Ngày chưa nhập bị bỏ qua
    (không tính 0); báo cáo ghi cho ngày tương lai chưa tính vào tiến độ."""
    start = _to_date(settings["goal_start"])
    end = _to_date(settings["goal_end"])
    today_d = _to_date(today)
    total_days = (end - start).days + 1
    if today_d < start:
        state = "not_started"
        elapsed_days = 0
        remaining_days = total_days
    elif today_d > end:
        state = "ended"
        elapsed_days = total_days
        remaining_days = 0
    else:
        state = "active"
        elapsed_days = (today_d - start).days + 1
        remaining_days = (end - today_d).days + 1

    cutoff = min(today_d, end)
    scoped = []
    for report in reports:
        raw_date = str(report.get("date") or "")
        try:
            report_date = _to_date(raw_date)
        except ValueError:
            continue
        if start <= report_date <= cutoff:
            scoped.append(report)
    scoped.sort(key=lambda r: r["date"])

    target = int(settings["revenue_target"])
    if scoped:
        revenue = sum(calc_daily(r)["total_rev"] for r in scoped)
        ads_cost = round(sum(float(r.get("ad_cost") or 0) for r in scoped))
        ad_gmv = sum(float(r.get("ad_gmv") or 0) for r in scoped)
        latest_report_date = scoped[-1]["date"]
    else:
        revenue = None
        ads_cost = None
        ad_gmv = None
        latest_report_date = None

    progress_pct = (
        round(revenue * 100 / target, 1) if revenue is not None and target else None
    )
    remaining_money = max(target - revenue, 0) if revenue is not None else target
    if remaining_money == 0:
        needed_per_day = 0
    elif remaining_days > 0:
        needed_per_day = math.ceil(remaining_money / remaining_days)
    else:
        needed_per_day = None

    pace_elapsed = (
        round(revenue / elapsed_days) if revenue is not None and elapsed_days else None
    )
    pace_reported = (
        round(revenue / len(scoped)) if revenue is not None and scoped else None
    )
    ads_pct = (
        round(ads_cost * 100 / revenue, 2)
        if ads_cost is not None and revenue
        else None
    )
    roas = (
        round(ad_gmv / ads_cost, 2)
        if ad_gmv is not None and ads_cost
        else None
    )
    return {
        "state": state,
        "state_label": {
            "not_started": "Chưa bắt đầu",
            "active": "Đang chạy",
            "ended": "Đã kết thúc",
        }[state],
        "total_days": total_days,
        "elapsed_days": elapsed_days,
        "remaining_days": remaining_days,
        "days_with_data": len(scoped),
        "latest_report_date": latest_report_date,
        "revenue": revenue,
        "target": target,
        "progress_pct": progress_pct,
        "progress_bar_pct": min(progress_pct, 100) if progress_pct is not None else 0,
        "remaining_money": remaining_money,
        "needed_per_day": needed_per_day,
        "pace_per_elapsed_day": pace_elapsed,
        "pace_per_reported_day": pace_reported,
        "ads_cost": ads_cost,
        "ads_pct": ads_pct,
        "roas": roas,
        "reached": revenue is not None and revenue >= target,
    }


# ------------------------------ khớp SKU -----------------------------------


def _match_text(text: str) -> str:
    """Thường hóa để khớp mã: bỏ dấu, Đ->D, viết hoa."""
    s = str(text or "").replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return s.upper()


def sku_matches(sku: str, candidate: str) -> bool:
    """Khớp HOH-71 với 'HOH - 71', '[HOH-71]', tên chứa mã; không khớp
    HOH-710 (mã khác dài hơn)."""
    parts = [p for p in re.split(r"[^A-Z0-9]+", _match_text(sku)) if p]
    if not parts or not candidate:
        return False
    pattern = (
        r"(?<![A-Z0-9])"
        + r"[^A-Z0-9]*".join(re.escape(p) for p in parts)
        + r"(?![0-9])"
    )
    return re.search(pattern, _match_text(candidate)) is not None


def _pricing_margin(sku: str, pricing_items: list) -> dict | None:
    for item in pricing_items:  # đã sắp mới nhất trước ở tầng DB
        if sku_matches(sku, item.get("name") or ""):
            calc = calc_pricing(item)
            return {
                "source": "Định giá",
                "source_name": item.get("name") or "",
                "selling_price": int(item.get("selling_price") or 0),
                "cost_price": int(item.get("cost_price") or 0),
                "profit": calc["profit"] if item.get("selling_price") else None,
                "margin_pct": calc["margin_pct"],
            }
    return None


def _product_margin(sku: str, products: list) -> dict | None:
    for entry in products:
        product = entry.get("product", entry) if isinstance(entry, dict) else {}
        if sku_matches(sku, product.get("sku") or "") or sku_matches(
            sku, product.get("name") or ""
        ):
            calc = entry.get("calc") if isinstance(entry, dict) else None
            if not calc:
                calc = calc_profit(product)
            selling = float(product.get("selling_price") or 0)
            return {
                "source": "Sản phẩm",
                "source_name": product.get("name") or "",
                "selling_price": round(selling),
                "cost_price": round(float(product.get("cost_price") or 0)),
                "profit": calc["profit"] if selling else None,
                "margin_pct": calc["margin"],
            }
    return None


def sku_rows(settings: dict, gmv_products: list, gmv_entries: list,
             pricing_items: list, products: list, today: str) -> list:
    """Bảng từng mã: GMV 7 ngày gần nhất + biên lãi + trạng thái.

    Dòng GMV gộp kỳ (end_date khác date) không cộng vào tổng 7 ngày để
    không thổi số; nó chỉ được ghi nhận là 'có dòng gộp kỳ'."""
    today_d = _to_date(today)
    window_start = today_d - timedelta(days=6)
    ads_cap = float(settings["ads_cap_pct"])
    roas_floor = round(100 / ads_cap, 2) if ads_cap > 0 else None
    profit_floor = int(settings["profit_floor_per_order"])

    entries_by_product: dict = {}
    for entry in gmv_entries:
        entries_by_product.setdefault(entry.get("product_id"), []).append(entry)

    rows = []
    groups = (
        [(sku, "focus", "Trọng tâm") for sku in settings["focus_skus"]]
        + [(sku, "clearance", "Bán hết tồn") for sku in settings["clearance_skus"]]
    )
    for sku, group, group_label in groups:
        matched_products = [
            p for p in gmv_products if sku_matches(sku, p.get("name") or "")
        ]
        matched_entries = []
        for product in matched_products:
            matched_entries.extend(entries_by_product.get(product["id"], []))

        latest_date = None
        window_entries = []
        has_range_entry = False
        for entry in matched_entries:
            try:
                entry_date = _to_date(str(entry.get("date") or ""))
            except ValueError:
                continue
            end_raw = entry.get("end_date")
            try:
                entry_end = _to_date(str(end_raw)) if end_raw else entry_date
            except ValueError:
                entry_end = entry_date
            if entry_end <= today_d and (
                latest_date is None or entry_end > latest_date
            ):
                latest_date = entry_end
            if entry_end != entry_date:
                if entry_date <= today_d and entry_end >= window_start:
                    has_range_entry = True
                continue
            if window_start <= entry_date <= today_d:
                window_entries.append(entry)

        if window_entries:
            gmv_revenue = round(
                sum(float(e.get("revenue_vnd") or 0) for e in window_entries)
            )
            gmv_cost = round(sum(float(e.get("ad_cost") or 0) for e in window_entries))
            clicks = sum(int(e.get("clicks") or 0) for e in window_entries)
            conversions = sum(int(e.get("conversions") or 0) for e in window_entries)
            roas = round(gmv_revenue / gmv_cost, 2) if gmv_cost else None
            click_to_order = (
                round(conversions * 100 / clicks, 2) if clicks else None
            )
        else:
            gmv_revenue = gmv_cost = clicks = conversions = None
            roas = click_to_order = None

        margin = _pricing_margin(sku, pricing_items) or _product_margin(sku, products)

        statuses = []
        if not window_entries:
            statuses.append({
                "code": "no_gmv",
                "label": "Chưa có số GMV 7 ngày",
                "level": "amber",
            })
        elif latest_date is None or (today_d - latest_date).days > 3:
            statuses.append({
                "code": "stale_gmv",
                "label": "Số GMV đã cũ >3 ngày",
                "level": "amber",
            })
        if roas is not None and roas_floor is not None and roas < roas_floor:
            statuses.append({
                "code": "low_roas",
                "label": f"ROAS dưới ngưỡng {str(roas_floor).replace('.', ',')}",
                "level": "red",
            })
        elif ads_cap == 0 and gmv_cost:
            statuses.append({
                "code": "low_roas",
                "label": "Có chi ads khi trần ads = 0%",
                "level": "red",
            })
        if margin is None or margin["profit"] is None:
            statuses.append({
                "code": "no_margin",
                "label": "Chưa có biên lãi",
                "level": "amber",
            })
        elif margin["profit"] < 0:
            statuses.append({
                "code": "negative_margin",
                "label": "Biên âm",
                "level": "red",
            })
        elif margin["profit"] < profit_floor:
            statuses.append({
                "code": "below_floor",
                "label": "Lãi dưới sàn",
                "level": "amber",
            })
        if not statuses:
            statuses.append({"code": "ok", "label": "Đạt", "level": "green"})

        rows.append({
            "sku": sku,
            "group": group,
            "group_label": group_label,
            "gmv_product_names": [p.get("name") or "" for p in matched_products],
            "gmv_revenue_7d": gmv_revenue,
            "gmv_cost_7d": gmv_cost,
            "roas_7d": roas,
            "roas_floor": roas_floor,
            "clicks_7d": clicks,
            "conversions_7d": conversions,
            "click_to_order_pct": click_to_order,
            "latest_gmv_date": latest_date.isoformat() if latest_date else None,
            "has_range_entry": has_range_entry,
            "margin": margin,
            "statuses": statuses,
            "status_codes": [s["code"] for s in statuses],
        })
    return rows


# ------------------------------ đơn hàng -----------------------------------


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _match_text(text).lower())


def orders_summary(settings: dict, lines: list, today: str) -> dict | None:
    """Tóm tắt đơn LenaMuse trong kỳ mục tiêu; không có dòng khớp -> None
    (bỏ khối). Dùng rollup/overview/cancel của orders.py, không lộ PII."""
    shop_key = _compact(settings["shop_name"])
    start = settings["goal_start"]
    cutoff = min(today, settings["goal_end"])
    scoped = [
        ln for ln in lines
        if _compact(ln.get("shop") or "") == shop_key
        and start <= str(ln.get("order_date") or "") <= cutoff
    ]
    if not scoped:
        return None
    rollups = orders_mod.rollup_orders(scoped)
    overview = orders_mod.overview_stats(rollups)
    cancel = orders_mod.cancel_stats(rollups, scoped)
    non_cancelled = overview["orders"] - overview["cancelled"]
    return_pct = (
        round(cancel["return_orders"] * 100 / non_cancelled, 1)
        if non_cancelled
        else None
    )
    return {
        "orders": overview["orders"],
        "main_orders": overview["main_orders"],
        "pending_orders": overview["held_out"]["orders"],
        "line_revenue": round(overview["line_value"]),
        "cancelled": overview["cancelled"],
        "cancel_pct": cancel["cancel_pct"],
        "return_orders": cancel["return_orders"],
        "return_pct": return_pct,
        "qty_returned": cancel["qty_returned"],
    }


# -------------------- đơn chờ gửi + phí từ tiện ích -----------------------


def pending_summary(settings: dict, now: datetime | None = None) -> dict:
    """Snapshot đơn chờ gửi mới nhất của shop; chưa có -> has_data False.

    Đây là đầu vào giữ chỗ tồn, KHÔNG tự trừ tồn vật lý.
    """
    data = db.pending_snapshot_latest(settings["shop_name"])
    if data is None:
        return {"has_data": False, "orders": 0, "pairs": 0, "groups": [],
                "captured_at": None, "captured_display": None,
                "age_hours": None, "is_stale": False, "missing_lines": 0}
    snap = data["snapshot"]
    lines = data["lines"]
    groups: dict = {}
    for line in lines:
        key = (line["sku"] or "(thiếu SKU)", line["color"] or "—",
               line["size"] or "—")
        groups[key] = groups.get(key, 0) + int(line["qty"])
    captured = None
    try:
        captured = datetime.fromisoformat(
            str(snap["captured_at"]).replace("Z", "+00:00")
        )
    except ValueError:
        captured = None
    age_hours = None
    captured_display = None
    if captured is not None:
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        age_hours = round((current - captured).total_seconds() / 3600, 1)
        local = captured.astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
        captured_display = local.strftime("%H:%M %d/%m/%Y")
    return {
        "has_data": True,
        "orders": len({line["order_id"] for line in lines}),
        "pairs": sum(int(line["qty"]) for line in lines),
        "lines": len(lines),
        "groups": [
            {"sku": sku, "color": color, "size": size, "qty": qty}
            for (sku, color, size), qty in sorted(groups.items())
        ],
        "captured_at": snap["captured_at"],
        "captured_display": captured_display,
        "age_hours": age_hours,
        "is_stale": age_hours is not None and age_hours > 24,
        "missing_lines": sum(
            1 for line in lines
            if not line["sku"] or not line["color"] or not line["size"]
        ),
    }


def fees_summary(settings: dict) -> dict:
    """Tổng phí đã lấy từ tiện ích; không suy ra lãi từ riêng số này."""
    records = db.order_fees_list(settings["shop_name"])
    if not records:
        return {"has_data": False, "orders": 0, "orders_with_fees": 0,
                "label_totals": [], "fee_total": None,
                "date_from": None, "date_to": None, "latest_extracted": None}
    label_totals = extension_import.fee_label_totals(records)
    dates = sorted(r["payment_date"] for r in records if r["payment_date"])
    latest = max((r["extracted_at"] for r in records if r["extracted_at"]),
                 default=None)
    latest_display = None
    if latest:
        try:
            parsed = datetime.fromisoformat(str(latest).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            latest_display = parsed.astimezone(
                ZoneInfo("Asia/Ho_Chi_Minh")
            ).strftime("%H:%M %d/%m/%Y")
        except ValueError:
            latest_display = None
    return {
        "has_data": True,
        "orders": len(records),
        "orders_with_fees": sum(1 for r in records if r["fees"]),
        "label_totals": label_totals[:8],
        "fee_total": sum(item["amount"] for item in label_totals),
        "date_from": dates[0] if dates else None,
        "date_to": dates[-1] if dates else None,
        "latest_extracted": latest_display,
    }


# ------------------------------ hành động ----------------------------------


def build_actions(settings: dict, kpi: dict, rows: list,
                  orders: dict | None, today: str) -> list:
    """Tối đa 5 việc ưu tiên suy từ số thật, mỗi việc có lý do bằng số.
    Chỉ đề xuất + link module; không tự đổi giá/ads/listing."""
    actions = []

    def add(priority, title, reason, link, link_label):
        actions.append({
            "priority": priority,
            "title": title,
            "reason": reason,
            "link": link,
            "link_label": link_label,
        })

    today_d = _to_date(today)
    if kpi["state"] == "active":
        latest = kpi["latest_report_date"]
        expected = min(today_d, _to_date(settings["goal_end"]))
        if latest is None:
            add(10, "Nhập Báo cáo ngày cho kỳ mục tiêu",
                "Kỳ mục tiêu chưa có ngày nào có doanh thu thật nên chưa "
                "tính được tiến độ.",
                "/bao-cao", "Báo cáo ngày")
        elif (expected - _to_date(latest)).days >= 2:
            add(10, "Bổ sung Báo cáo ngày còn thiếu",
                f"Số mới nhất đang dừng ở {date_vn(latest)}, cách hôm nay "
                f"{(expected - _to_date(latest)).days} ngày.",
                "/bao-cao", "Báo cáo ngày")

    negative = [r for r in rows if "negative_margin" in r["status_codes"]]
    if negative:
        detail = ", ".join(
            f"{r['sku']} {money_vn(r['margin']['profit'])}/đơn" for r in negative
        )
        add(20, "Rà biên âm trước khi đẩy thêm đơn",
            f"{detail}. Chỉ rà số và quyết định tay, app không tự đổi giá.",
            "/dinh-gia", "Định giá")

    if kpi["ads_pct"] is not None and kpi["ads_pct"] > float(settings["ads_cap_pct"]):
        add(30, "Ads đang vượt trần đã chốt",
            f"Ads/doanh thu kỳ mục tiêu {pct_vn(kpi['ads_pct'], 2)}, trần "
            f"{pct_vn(settings['ads_cap_pct'])}; chi ads {money_vn(kpi['ads_cost'])}.",
            "/gmv", "GMV Max")

    low_roas = [r for r in rows if "low_roas" in r["status_codes"]]
    if low_roas:
        detail = ", ".join(
            f"{r['sku']} ROAS {str(r['roas_7d']).replace('.', ',')}"
            if r["roas_7d"] is not None else r["sku"]
            for r in low_roas
        )
        add(35, "Kiểm tra camp ROAS thấp 7 ngày",
            f"{detail}; ngưỡng suy từ trần ads "
            f"{pct_vn(settings['ads_cap_pct'])} doanh thu.",
            "/gmv", "GMV Max")

    if (
        kpi["state"] == "active"
        and kpi["pace_per_elapsed_day"] is not None
        and kpi["needed_per_day"]
        and kpi["pace_per_elapsed_day"] < kpi["needed_per_day"]
    ):
        add(40, "Nhịp doanh thu đang dưới mức cần đạt",
            f"Nhịp hiện tại {money_vn(kpi['pace_per_elapsed_day'])}/ngày, "
            f"cần {money_vn(kpi['needed_per_day'])}/ngày trong "
            f"{kpi['remaining_days']} ngày còn lại.",
            "/checklist", "Daily Checklist")

    missing_gmv = [
        r for r in rows
        if r["group"] == "focus"
        and ("no_gmv" in r["status_codes"] or "stale_gmv" in r["status_codes"])
    ]
    if missing_gmv:
        detail = ", ".join(
            f"{r['sku']} (mới nhất {date_vn(r['latest_gmv_date'])})"
            if r["latest_gmv_date"] else f"{r['sku']} (chưa có)"
            for r in missing_gmv
        )
        add(50, "Cập nhật số GMV mã trọng tâm",
            f"Thiếu hoặc cũ số 7 ngày: {detail}.",
            "/gmv", "GMV Max")

    below = [r for r in rows if "below_floor" in r["status_codes"]]
    if below:
        detail = ", ".join(
            f"{r['sku']} {money_vn(r['margin']['profit'])}/đơn" for r in below
        )
        add(60, "Mã lãi dưới sàn đã chốt",
            f"{detail}; sàn {money_vn(settings['profit_floor_per_order'])}/đơn.",
            "/dinh-gia", "Định giá")

    no_margin = [r for r in rows if "no_margin" in r["status_codes"]]
    if no_margin:
        add(70, "Bổ sung giá vốn/giá bán để thấy biên thật",
            "Chưa có biên lãi cho: "
            + ", ".join(r["sku"] for r in no_margin) + ".",
            "/dinh-gia", "Định giá")

    if orders and orders["pending_orders"]:
        add(80, "Đối soát đơn chưa vào KPI chính",
            f"{orders['pending_orders']} đơn LenaMuse trong kỳ chưa đối soát "
            "nên chưa tính vào doanh thu dòng hàng.",
            "/analysis/don-hang", "Phân tích đơn hàng")

    if not actions:
        if kpi["reached"]:
            add(90, "Giữ nhịp và chốt số cuối kỳ",
                f"Doanh thu kỳ đã đạt {money_vn(kpi['revenue'])} / mục tiêu "
                f"{money_vn(kpi['target'])}.",
                "/bao-cao", "Báo cáo ngày")
        elif kpi["state"] == "not_started":
            add(90, "Chuẩn bị số trước ngày bắt đầu",
                f"Kỳ mục tiêu bắt đầu {date_vn(settings['goal_start'])}; "
                "kiểm tra mã trọng tâm đã có số GMV và biên lãi chưa.",
                "/checklist", "Daily Checklist")
        else:
            add(90, "Duy trì nhịp nhập số mỗi ngày",
                "Chưa thấy cảnh báo từ dữ liệu hiện có; giữ Báo cáo ngày "
                "và GMV cập nhật để số không cũ.",
                "/checklist", "Daily Checklist")

    actions.sort(key=lambda a: a["priority"])
    return actions[:5]


# ------------------------------ tổng hợp -----------------------------------


def overview(today: str, include_orders: bool = True) -> dict:
    settings = load_settings()
    kpi = goal_kpi(settings, db.daily_list(), today)
    rows = sku_rows(
        settings,
        db.gmv_list_products(),
        db.gmv_all_entries(),
        db.pricing_item_list(),
        db.list_products(),
        today,
    )
    orders = None
    if include_orders:
        cutoff = min(today, settings["goal_end"])
        lines = db.orders_list_lines(
            date_from=settings["goal_start"], date_to=cutoff
        )
        orders = orders_summary(settings, lines, today)
    actions = build_actions(settings, kpi, rows, orders, today)
    pending = pending_summary(settings)
    if pending["is_stale"]:
        actions.insert(0, {
            "priority": 5,
            "title": "Lấy lại đơn chờ gửi, số đang cũ hơn 24 giờ",
            "reason": f"Snapshot gần nhất ghi lúc {pending['captured_display']} "
                      f"({pending['orders']} đơn, {pending['pairs']} đôi). "
                      "Mở tab Chờ lấy hàng rồi bấm gửi trong tiện ích APYKO.",
            "link": "/lenamuse",
            "link_label": "Đơn chờ gửi",
        })
        actions = actions[:5]
    return {
        "settings": settings,
        "kpi": kpi,
        "sku_rows": rows,
        "orders": orders,
        "pending": pending,
        "fees": fees_summary(settings),
        "actions": actions,
        "today": today,
    }


def summary(today: str) -> dict:
    """Dải tóm tắt cho Dashboard CEO (không nạp khối đơn hàng)."""
    data = overview(today, include_orders=False)
    rows = data["sku_rows"]
    return {
        "settings": data["settings"],
        "kpi": data["kpi"],
        "top_action": data["actions"][0] if data["actions"] else None,
        "focus_ok": sum(
            1 for r in rows
            if r["group"] == "focus" and r["status_codes"] == ["ok"]
        ),
        "focus_total": sum(1 for r in rows if r["group"] == "focus"),
        "alert_skus": [
            r["sku"] for r in rows if r["status_codes"] != ["ok"]
        ],
    }
