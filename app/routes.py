"""Routes: trang HTML (Jinja2) + JSON API. Mọi route đều qua kiểm tra quyền."""

import csv
import hashlib
import io
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates

from . import (
    affiliate,
    auth,
    backup,
    ceo,
    checklist,
    config,
    extension_import,
    gmv_charts,
    importer,
    lenamuse,
    lessons,
    orders,
    periods,
    pricing,
    rangeview,
    selfupdate,
    shopee,
    sidebar,
    tiktok,
)
from . import database as db
from .auth import (
    ApiCanDeleteDaily,
    ApiCanDeleteGmv,
    ApiCanDeletePricing,
    ApiCanDeleteProducts,
    ApiCanEditDaily,
    ApiCanEditGmv,
    ApiCanEditPricing,
    ApiCanEditProducts,
    ApiCanViewDaily,
    ApiCanViewGmv,
    ApiCanViewPricing,
    ApiCanViewProducts,
    ApiCanViewUni,
    ApiOwner,
    ApiUser,
)
from .calc import analyze_product
from .daily import calc_daily, period_totals, validate_daily_report
from .gmv import calc_gmv, validate_gmv_entry
from .validation import payload_from_input, validate_product

log = logging.getLogger("apyko.routes")

_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(_PROJECT_DIR, "templates"))

router = APIRouter()

_LOGIN_FAILURES: dict[str, list[float]] = {}
_LOGIN_WINDOW_SECONDS = 600
_LOGIN_MAX_FAILURES = 8


def _audit(user: dict | None, action: str, detail: str = "") -> None:
    """Ghi nhật ký thao tác nhạy cảm; tuyệt đối không ghi mật khẩu/mã bí mật."""
    actor = ""
    if user:
        actor = (user.get("display_name") or user.get("username") or "").strip()
    safe_detail = " ".join(str(detail or "").split())[:500]
    try:
        db.import_audit_log_add(actor or "hệ thống", action, 0, 0, 0, safe_detail)
    except Exception:
        log.exception("Không ghi được nhật ký thao tác %s", action)

_EXPORT_FIELDS = [
    "name",
    "sku",
    "category",
    "data_source",
    "selling_price",
    "cost_price",
    "packaging_cost",
    "shipping_seller",
    "platform_fee_rate",
    "payment_fee_rate",
    "ads_rate",
    "affiliate_rate",
    "other_cost",
    "demand_score",
    "competition_score",
    "content_score",
    "supply_score",
    "status",
    "notes",
]

_DEMO_PRODUCTS = [
    {
        "name": "[DEMO] Hộp carton sóng E 25x18x10cm",
        "sku": "DEMO-BOX-01",
        "category": "Vật tư đóng gói",
        "data_source": "demo",
        "selling_price": 4500,
        "cost_price": 2800,
        "packaging_cost": 0,
        "shipping_seller": 0,
        "platform_fee_rate": 9,
        "payment_fee_rate": 2.5,
        "ads_rate": 0,
        "affiliate_rate": 0,
        "other_cost": 300,
        "demand_score": 4,
        "competition_score": 3,
        "content_score": 2,
        "supply_score": 5,
        "status": "active",
        "is_demo": 1,
        "notes": "Dữ liệu demo — xóa sau khi dùng thử.",
    },
    {
        "name": "[DEMO] Túi niêm phong PE 28x38cm (100 túi)",
        "sku": "DEMO-BAG-02",
        "category": "Vật tư đóng gói",
        "data_source": "demo",
        "selling_price": 32000,
        "cost_price": 21000,
        "packaging_cost": 0,
        "shipping_seller": 0,
        "platform_fee_rate": 9,
        "payment_fee_rate": 2.5,
        "ads_rate": 5,
        "affiliate_rate": 0,
        "other_cost": 500,
        "demand_score": 4,
        "competition_score": 2,
        "content_score": 3,
        "supply_score": 4,
        "status": "active",
        "is_demo": 1,
        "notes": "Dữ liệu demo — xóa sau khi dùng thử.",
    },
    {
        "name": "[DEMO] Băng keo trong 48mm x 80y",
        "sku": "DEMO-TAPE-03",
        "category": "Vật tư đóng gói",
        "data_source": "demo",
        "selling_price": 18000,
        "cost_price": 12000,
        "packaging_cost": 0,
        "shipping_seller": 0,
        "platform_fee_rate": 9,
        "payment_fee_rate": 2.5,
        "ads_rate": 0,
        "affiliate_rate": 3,
        "other_cost": 200,
        "demand_score": 3,
        "competition_score": 2,
        "content_score": 2,
        "supply_score": 5,
        "status": "testing",
        "is_demo": 1,
        "notes": "Dữ liệu demo — xóa sau khi dùng thử.",
    },
]


def _safe_next(value: str | None) -> str:
    if (
        value
        and value.startswith("/")
        and not value.startswith("//")
        and "\\" not in value
        and not any(ord(ch) < 32 for ch in value)
    ):
        return value
    return "/"


_SAFE_MSG_EXACT = {
    "Đã xác nhận loại trừ đơn này khỏi hàng chờ đối soát.",
    "Đã xoá đợt nhập.", "Đã xóa đợt nhập.",
    "Đã thêm tài khoản vào kho.", "Đã lưu thay đổi.",
    "Đã xóa tài khoản khỏi kho.", "Đã thêm loại tài khoản.",
    "Đã đổi tên loại tài khoản.", "Đã xóa loại tài khoản.",
    "Đã thêm nhân sự.", "Đã xóa nhân sự.", "Đã thêm loại công việc.",
    "Đã đổi tên loại công việc.", "Đã xóa loại công việc.",
    "Đã thêm mẫu mới.", "Đã xóa mẫu.", "Đã thêm link affiliate.",
    "Đã xóa link affiliate.", "Đã lưu hồ sơ LenaMuse.",
}
_SAFE_MSG_PREFIXES = (
    "Đã tạo bản sao lưu ", "Đã xoá bản sao lưu ", "Đã xóa bản sao lưu ",
    "Đã khôi phục dữ liệu từ bản ", "Đã cập nhật việc ",
)


def _safe_banner(value, kind: str):
    """Banner từ query chỉ hiện thông báo app tự tạo; chặn link chế thông báo giả."""
    text = " ".join(str(value or "").split())[:300]
    if not text:
        return None
    if kind == "msg":
        if text in _SAFE_MSG_EXACT or text.startswith(_SAFE_MSG_PREFIXES):
            return text
        return None
    # Lỗi validate có nhiều câu hợp lệ; chỉ chặn URL/mã điều khiển/câu quá dài.
    if "http://" in text.lower() or "https://" in text.lower() or "javascript:" in text.lower():
        return "Có lỗi xảy ra. Hãy kiểm tra lại dữ liệu rồi thử lại."
    return text


def _ctx(request: Request, user: dict, **kw) -> dict:
    base = {"request": request, "user": user, "app_name": config.APP_NAME}
    # Số bản để gắn ?v= vào file tĩnh (trình duyệt tải lại CSS/JS mới sau
    # khi tự cập nhật, không cần Ctrl+F5).
    base["app_version"] = selfupdate.local_version() or 0
    # Caller nào đã tự tính số thông báo chưa đọc (VD: trang /thong-bao) thì
    # truyền unread_notifications=... để _ctx khỏi hỏi DB thêm 1 lần nữa.
    if "unread_notifications" not in kw and user and user.get("id"):
        try:
            base["unread_notifications"] = db.notif_unread_count(user["id"])
        except Exception:
            base["unread_notifications"] = 0
    else:
        base["unread_notifications"] = 0
    # Sidebar render từ registry (app/sidebar.py) — template chỉ lặp nav_items.
    base["nav_items"] = sidebar.build_nav(user, base["unread_notifications"])
    base["sidebar_registry"] = sidebar.SIDEBAR_ITEMS
    if "msg" in kw:
        kw["msg"] = _safe_banner(kw.get("msg"), "msg")
    if "err" in kw:
        kw["err"] = _safe_banner(kw.get("err"), "err")
    base.update(kw)
    return base


# ------------------------------ public ------------------------------------


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/setup", response_class=HTMLResponse)
def page_setup(request: Request):
    if db.count_users() > 0:
        raise HTTPException(status_code=404)
    return templates.TemplateResponse("setup.html", _ctx(request, None))


@router.post("/setup")
async def page_setup_create(request: Request):
    if db.count_users() > 0:
        raise HTTPException(status_code=404)
    form = await request.form()
    username = (form.get("username") or "").strip()
    display = (form.get("display_name") or "").strip()
    pw = form.get("password") or ""
    pw2 = form.get("password2") or ""
    errors: dict[str, str] = {}
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        errors["username"] = "Tên đăng nhập: 3–32 ký tự (chữ, số, _ . -)."  # noqa: RUF001
    if len(pw) < 8:
        errors["password"] = "Mật khẩu ít nhất 8 ký tự."
    if pw != pw2:
        errors["password2"] = "Mật khẩu nhập lại không khớp."
    if errors:
        return templates.TemplateResponse(
            "setup.html",
            _ctx(request, None, errors=errors, username=username, display_name=display),
            status_code=422,
        )
    uid = db.create_user(
        {
            "username": username,
            "display_name": display or username,
            "password_hash": auth.hash_password(pw),
            "is_owner": 1,
            "is_active": 1,
            "must_activate": 0,
            "activation_code": "",
            "can_view_products": 1,
            "can_add_edit_products": 1,
            "can_delete_products": 1,
            "can_view_uni": 1,
            "can_view_daily": 1,
            "can_view_pricing": 1,
            "can_view_gmv": 1,
            "can_view_affiliate": 1,
            "can_view_tiktok": 1,
            "can_view_cskh": 1,
            "can_view_seeding": 1,
            "can_view_accounts": 1,
            "can_view_orders": 1,
            "can_view_order_finance": 1,
            "can_import_orders": 1,
            "can_export_orders": 1,
            "can_view_buyer_pii": 1,
        }
    )
    db.sidebar_set_grants(uid, sidebar.all_ids())
    resp = RedirectResponse(url="/", status_code=303)
    auth.set_session_cookie(resp, auth.create_login_session(uid))
    return resp


@router.get("/login", response_class=HTMLResponse)
def page_login(request: Request, next: str | None = None):
    if db.count_users() == 0:
        return RedirectResponse(url="/setup", status_code=303)
    if auth.get_current_user(request):
        return RedirectResponse(url=_safe_next(next), status_code=303)
    return templates.TemplateResponse("login.html", _ctx(request, None, next=next or ""))


@router.post("/login")
async def page_login_submit(request: Request):
    form = await request.form()
    username = (form.get("username") or "").strip()
    pw = form.get("password") or ""
    next_url = _safe_next(form.get("next"))
    client_host = request.client.host if request.client else "unknown"
    login_key = f"{client_host}:{username.casefold()}"
    now_ts = time.time()
    recent_failures = [
        ts for ts in _LOGIN_FAILURES.get(login_key, [])
        if now_ts - ts < _LOGIN_WINDOW_SECONDS
    ]
    _LOGIN_FAILURES[login_key] = recent_failures
    user = db.get_user_by_username(username)
    error = None
    if len(recent_failures) >= _LOGIN_MAX_FAILURES:
        error = "Đăng nhập sai quá nhiều lần. Hãy chờ 10 phút rồi thử lại."
    elif user is None or not user.get("password_hash"):
        error = "Sai tên đăng nhập hoặc mật khẩu."
    elif user.get("must_activate"):
        error = "Tài khoản chưa kích hoạt — hãy vào trang Kích hoạt để đặt mật khẩu."
    elif not user.get("is_active"):
        error = "Tài khoản đang bị khóa. Liên hệ chủ sở hữu."
    elif not auth.verify_password(pw, user["password_hash"]):
        error = "Sai tên đăng nhập hoặc mật khẩu."
    if error:
        if "quá nhiều lần" not in error:
            recent_failures.append(now_ts)
            _LOGIN_FAILURES[login_key] = recent_failures
        return templates.TemplateResponse(
            "login.html",
            _ctx(request, None, error=error, username=username, next=next_url),
            status_code=422,
        )
    _LOGIN_FAILURES.pop(login_key, None)
    resp = RedirectResponse(url=next_url, status_code=303)
    auth.set_session_cookie(resp, auth.create_login_session(user["id"]))
    return resp


@router.get("/activate", response_class=HTMLResponse)
def page_activate(request: Request):
    if db.count_users() == 0:
        return RedirectResponse(url="/setup", status_code=303)
    return templates.TemplateResponse("activate.html", _ctx(request, None))


@router.post("/activate")
async def page_activate_submit(request: Request):
    form = await request.form()
    username = (form.get("username") or "").strip()
    code = auth.normalize_code(form.get("code"))
    pw = form.get("password") or ""
    pw2 = form.get("password2") or ""
    user = db.get_user_by_username(username)
    error = None
    if user is None or not user.get("must_activate"):
        error = "Tài khoản không tồn tại hoặc không cần kích hoạt."
    elif auth.normalize_code(user.get("activation_code")) != code or not code:
        error = "Mã kích hoạt không đúng."
    elif len(pw) < 8:
        error = "Mật khẩu ít nhất 8 ký tự."
    elif pw != pw2:
        error = "Mật khẩu nhập lại không khớp."
    if error:
        return templates.TemplateResponse(
            "activate.html",
            _ctx(request, None, error=error, username=username),
            status_code=422,
        )
    db.update_user(
        user["id"],
        {
            "password_hash": auth.hash_password(pw),
            "is_active": 1,
            "must_activate": 0,
            "activation_code": "",
        },
    )
    resp = RedirectResponse(url="/", status_code=303)
    auth.set_session_cookie(resp, auth.create_login_session(user["id"]))
    return resp


@router.get("/logout")
def page_logout(request: Request):
    auth.logout_request(request)
    resp = RedirectResponse(url="/login", status_code=303)
    auth.clear_session_cookie(resp)
    return resp


# ------------------------------ dashboard ---------------------------------


@router.get("/")
def page_home(request: Request):
    """Trang chủ: không còn Dashboard riêng — chuyển thẳng tới trang đầu
    tiên trong sidebar mà user có quyền xem (registry + ngoại lệ vai trò)."""
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if _ceo_can_view(user):
        target = "/ceo"
    else:
        target = None
        for item in sidebar.build_nav(user, 0):
            if item["active"] not in ("checklist_board", "kpi", "checklist_admin",
                                      "backup"):
                target = item["route"]
                break
        if target is None:
            return templates.TemplateResponse(
                "no_access.html", _ctx(request, user), status_code=403
            )
    return RedirectResponse(url=target, status_code=303)


# ------------------------------ dashboard CEO -------------------------------


def _ceo_can_view(user: dict) -> bool:
    """Dashboard CEO: chủ sở hữu hoặc Leader/Quản trị checklist."""
    return bool(
        user.get("is_owner")
        or user.get("can_checklist_leader")
        or user.get("can_checklist_admin")
    )


@router.get("/ceo", response_class=HTMLResponse)
def page_ceo(
    request: Request,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _ceo_can_view(user):
        raise HTTPException(
            status_code=403, detail="Chỉ chủ sở hữu / Leader / Quản trị được xem."
        )
    # ----- khoảng xem kiểu Shopee Ads (?from&to, mặc định 7 ngày qua):
    # 4 thẻ chính + thẻ checklist là TỔNG của cả khoảng, so với khoảng
    # liền trước dài bằng nhau (rangeview + ceo.range_headline). Các khối
    # theo ngày (cảnh báo, nhân viên, doanh thu 7 ngày) neo tại ngày CUỐI
    # khoảng, kẹp không vượt quá hôm nay thật -----
    real_today = checklist.today_str()
    rng = rangeview.resolve_range(
        {"from": date_from, "to": date_to}, real_today
    )
    view_date = min(rng["cur_end"], real_today)
    is_today = view_date == real_today
    range_cards = ceo.cached_range_headline(rng["cur_start"], rng["cur_end"])

    now = checklist.now_vn()
    weekday_names = [
        "Thứ Hai",
        "Thứ Ba",
        "Thứ Tư",
        "Thứ Năm",
        "Thứ Sáu",
        "Thứ Bảy",
        "Chủ Nhật",
    ]
    now_text = (
        f"{weekday_names[now.weekday()]}, {now.day:02d}/{now.month:02d}/{now.year}"
        f" · {now.hour:02d}:{now.minute:02d}"
    )
    return templates.TemplateResponse(
        "ceo.html",
        _ctx(
            request,
            user,
            ov=ceo.cached_overview(view_date),
            today=view_date,
            view_date=view_date,
            is_today=is_today,
            rng=rng,
            range_cards=range_cards,
            now_text=now_text,
            lenamuse_summary=lenamuse.summary(real_today),
            grants={it["id"]: sidebar.has_grant(user, it["id"]) for it in sidebar.SIDEBAR_ITEMS},
        ),
    )


# ------------------------------ LenaMuse -----------------------------------
# Hệ vận hành shop LenaMuse: mục tiêu/biên lãi nhạy cảm nên quyền xem+sửa
# như Dashboard CEO (owner/Leader/Quản trị), không qua grant sidebar.


def _lenamuse_form_values(settings: dict) -> dict:
    ads_cap = settings["ads_cap_pct"]
    return {
        "shop_name": settings["shop_name"],
        "platform": settings["platform"],
        "focus_skus": ", ".join(settings["focus_skus"]),
        "clearance_skus": ", ".join(settings["clearance_skus"]),
        "revenue_target": settings["revenue_target"],
        "goal_start": lenamuse.date_vn(settings["goal_start"]),
        "goal_end": lenamuse.date_vn(settings["goal_end"]),
        "monthly_loss_cap": settings["monthly_loss_cap"],
        "shop_voucher": settings["shop_voucher"],
        "operating_cost_per_order": settings["operating_cost_per_order"],
        "ads_cap_pct": (
            str(int(ads_cap)) if float(ads_cap).is_integer()
            else str(ads_cap).replace(".", ",")
        ),
        "profit_floor_per_order": settings["profit_floor_per_order"],
    }


def _lenamuse_render(request, user, errors=None, form_values=None,
                     msg=None, status_code=200):
    data = lenamuse.overview(checklist.today_str())
    if form_values is None:
        form_values = _lenamuse_form_values(data["settings"])
    return templates.TemplateResponse(
        "lenamuse.html",
        _ctx(
            request,
            user,
            lm=data,
            form_values=form_values,
            errors=errors or {},
            msg=msg,
            grants={it["id"]: sidebar.has_grant(user, it["id"]) for it in sidebar.SIDEBAR_ITEMS},
        ),
        status_code=status_code,
    )


@router.get("/lenamuse", response_class=HTMLResponse)
def page_lenamuse(request: Request, msg: str | None = None):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not lenamuse.can_view(user):
        raise HTTPException(
            status_code=403, detail="Chỉ chủ sở hữu / Leader / Quản trị được xem."
        )
    message = "Đã lưu hồ sơ LenaMuse." if msg == "saved" else None
    return _lenamuse_render(request, user, msg=message)


@router.post("/lenamuse", response_class=HTMLResponse)
async def page_lenamuse_save(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not lenamuse.can_view(user):
        raise HTTPException(
            status_code=403, detail="Chỉ chủ sở hữu / Leader / Quản trị được sửa."
        )
    form = await request.form()
    submitted = {key: form.get(key, "") for key in _lenamuse_form_values(
        lenamuse.DEFAULT_SETTINGS
    )}
    clean, errors = lenamuse.validate_settings(submitted)
    if errors:
        # date-vn.js đổi ngày thành ISO trước khi gửi; hiện lại DD/MM/YYYY
        # để ô ngày không bị mặt nạ gõ tay làm hỏng khi sửa lỗi.
        for field in ("goal_start", "goal_end"):
            if clean.get(field):
                submitted[field] = lenamuse.date_vn(clean[field])
        return _lenamuse_render(
            request, user, errors=errors, form_values=submitted, status_code=422
        )
    lenamuse.save_settings(clean)
    _audit(user, "lenamuse_settings_update", clean.get("shop_name", ""))
    return RedirectResponse(url="/lenamuse?msg=saved", status_code=303)


# ------------------------------ products ----------------------------------


@router.get("/products", response_class=HTMLResponse)
def page_products(
    request: Request,
    q: str | None = None,
    category: str | None = None,
    status: str | None = None,
    sort: str = "updated_at",
    dir: str = "desc",
    msg: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "products")
    if redir:
        return redir
    products = db.list_products(
        q=q or None,
        category=category or None,
        status=status or None,
        sort=sort,
        dir=dir,
    )
    return templates.TemplateResponse(
        "products.html",
        _ctx(
            request,
            user,
            products=products,
            categories=db.distinct_categories(),
            q=q or "",
            category=category or "",
            status=status or "",
            sort=sort,
            dir=dir,
            msg=msg or "",
        ),
    )


@router.get("/products/new", response_class=HTMLResponse)
def page_product_new(request: Request):
    user, redir = auth.page_guard_module(request, "products", "edit")
    if redir:
        return redir
    return templates.TemplateResponse(
        "product_form.html",
        _ctx(request, user, product=None, errors={}, action="/products"),
    )


@router.post("/products")
async def page_product_create(request: Request):
    user, redir = auth.page_guard_module(request, "products", "edit")
    if redir:
        return redir
    form = await request.form()
    data = {k: v for k, v in form.items() if isinstance(v, str)}
    errors = validate_product(data)
    if errors:
        return templates.TemplateResponse(
            "product_form.html",
            _ctx(request, user, product=data, errors=errors, action="/products"),
            status_code=422,
        )
    db.create_product(payload_from_input(data))
    return RedirectResponse(url="/products?msg=created", status_code=303)


@router.get("/products/{product_id}", response_class=HTMLResponse)
def page_product_detail(product_id: int, request: Request):
    user, redir = auth.page_guard_sidebar(request, "products")
    if redir:
        return redir
    p = db.get_product(product_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy")
    analyzed = analyze_product(p)
    return templates.TemplateResponse(
        "product_detail.html",
        _ctx(
            request,
            user,
            product=analyzed["product"],
            calc={**analyzed["calc"], **analyzed["score"], "assumptions": analyzed["assumptions"]},
        ),
    )


@router.get("/products/{product_id}/edit", response_class=HTMLResponse)
def page_product_edit(product_id: int, request: Request):
    user, redir = auth.page_guard_module(request, "products", "edit")
    if redir:
        return redir
    p = db.get_product(product_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy")
    return templates.TemplateResponse(
        "product_form.html",
        _ctx(request, user, product=p, errors={}, action=f"/products/{product_id}/edit"),
    )


@router.post("/products/{product_id}/edit")
async def page_product_update(product_id: int, request: Request):
    user, redir = auth.page_guard_module(request, "products", "edit")
    if redir:
        return redir
    if db.get_product(product_id) is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy")
    form = await request.form()
    data = {k: v for k, v in form.items() if isinstance(v, str)}
    errors = validate_product(data)
    if errors:
        data = dict(data)
        data["id"] = product_id
        return templates.TemplateResponse(
            "product_form.html",
            _ctx(request, user, product=data, errors=errors, action=f"/products/{product_id}/edit"),
            status_code=422,
        )
    db.update_product(product_id, payload_from_input(data))
    return RedirectResponse(url=f"/products/{product_id}?msg=updated", status_code=303)


@router.post("/products/{product_id}/delete")
async def page_product_delete(product_id: int, request: Request):
    user, redir = auth.page_guard_module(request, "products", "delete")
    if redir:
        return redir
    db.delete_product(product_id)
    return RedirectResponse(url="/products?msg=deleted", status_code=303)


_PLATFORMS = [
    ("shopee", "Shopee"),
    ("tiktok", "TikTok"),
    ("facebook", "Facebook"),
    ("zalo", "Zalo"),
]


@router.get("/analysis", response_class=HTMLResponse)
def page_analysis(request: Request):
    """Khung Phân tích theo NỀN TẢNG (Shopee / TikTok / Facebook /
    Zalo). Sheet Shopee = module Đơn hàng Shopee: có quyền thì chuyển
    thẳng vào /analysis/don-hang, chưa có quyền thì hiện khung kèm
    ghi chú. Các nền tảng còn lại chưa có nguồn dữ liệu — hiện trạng
    thái trống trung thực, không số liệu giả."""
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return redir
    platform = (request.query_params.get("platform") or "shopee").strip().lower()
    if platform not in dict(_PLATFORMS):
        platform = "shopee"
    if platform == "shopee":
        if user.get("can_view_orders"):
            return RedirectResponse(url=_ORDERS_BASE, status_code=303)
        return templates.TemplateResponse(
            "analysis.html",
            _ctx(
                request,
                user,
                platform="shopee",
                platform_label="Shopee",
                platforms=_PLATFORMS,
                no_orders_right=True,
            ),
        )
    return templates.TemplateResponse(
        "analysis.html",
        _ctx(
            request,
            user,
            platform=platform,
            platform_label=dict(_PLATFORMS)[platform],
            platforms=_PLATFORMS,
            no_orders_right=False,
        ),
    )


# ------------------- phân tích đơn hàng Shopee -----------------------------
# Mục con của trang Phân tích (/analysis): sidebar giữ nguyên cổng
# can_view_products; PHẦN đơn hàng gác thêm can_view_orders ở server.
# Quyền con (kiểm tra ở server, không chỉ ẩn giao diện):
# - can_view_order_finance: số tiền chi tiết (AC/AT/voucher/phí) — thiếu
#   quyền thì số tiền bị loại khỏi dữ liệu trả về, không chỉ ẩn bằng CSS.
# - can_import_orders / can_export_orders: nhập file / xuất CSV.
# - can_view_buyer_pii: mở thông tin người mua (mỗi lần mở ghi audit).
# Mọi thao tác nhạy cảm (nhập, xuất, mở PII, xoá đợt nhập) đều ghi
# order_audit_log.

_ORDERS_BASE = "/analysis/don-hang"
_ORDER_TABS = [
    ("tong-quan", "Tổng quan"),
    ("san-pham", "Sản phẩm & biến thể"),
    ("gia", "Giá, voucher, trợ giá & phí"),
    ("van-hanh", "Vận hành & giao hàng"),
    ("huy-tra", "Hủy, trả hàng & hoàn tiền"),
    ("don-hang", "Đơn hàng"),
    ("chat-luong", "Chất lượng dữ liệu"),
    ("nhap", "Nhập dữ liệu"),
]


def _orders_guard(request: Request):
    """Cổng chung của phần đơn hàng: (user, None) hoặc (None, redirect)."""
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return None, redir
    if not user.get("can_view_orders"):
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền xem Phân tích đơn Shopee."
        )
    return user, None


def _orders_filters(request: Request) -> dict:
    """Bộ lọc chung các tab: shop + khoảng ngày (rangeview) + trạng thái."""
    qp = request.query_params
    today = checklist.today_str()
    rng = rangeview.resolve_range(qp, today, default="last30")
    return {
        "shop": (qp.get("shop") or "").strip(),
        "status": (qp.get("status") or "").strip(),
        "rng": rng,
        "today": today,
    }


def _orders_extra(flt: dict, tab: str) -> str:
    """Chuỗi query giữ shop/trạng thái/tab khi chuyển khoảng ngày."""
    parts = [f"&tab={tab}"]
    if flt["shop"]:
        parts.append(f"&shop={quote(flt['shop'])}")
    if flt["status"]:
        parts.append(f"&status={quote(flt['status'])}")
    return "".join(parts)


def _orders_lines(flt: dict) -> list:
    return db.orders_list_lines(
        shop=flt["shop"] or None,
        date_from=flt["rng"]["cur_start"],
        date_to=flt["rng"]["cur_end"],
        status=flt["status"] or None,
    )


def _actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


@router.get(_ORDERS_BASE, response_class=HTMLResponse)
def page_analysis_orders(request: Request, tab: str = "tong-quan"):
    user, redir = _orders_guard(request)
    if redir:
        return redir
    if tab not in dict(_ORDER_TABS):
        tab = "tong-quan"
    has_finance = bool(user.get("can_view_order_finance"))
    if tab == "gia" and not has_finance:
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền xem dữ liệu tài chính đơn hàng."
        )
    flt = _orders_filters(request)
    lines = _orders_lines(flt)
    rollups = orders.rollup_orders(lines)
    _annotate_exclusions("", rollups)
    ctx: dict = {
        "tab": tab,
        "tabs": _ORDER_TABS,
        "flt": flt,
        "rng": flt["rng"],
        "extra": _orders_extra(flt, tab),
        "shops": db.orders_distinct_shops(),
        "statuses": db.orders_distinct_statuses(),
        "has_finance": has_finance,
        "can_import": bool(user.get("can_import_orders")),
        "can_export": bool(user.get("can_export_orders")),
        "can_pii": bool(user.get("can_view_buyer_pii")),
        "ac_label": orders.AC_LABEL,
        "at_label": orders.AT_LABEL,
        "msg": request.query_params.get("msg") or "",
    }
    if tab == "tong-quan":
        ov = orders.overview_stats(rollups)
        if not has_finance:
            ov = {**ov, "line_value": None, "at_total": None, "trend": [
                {**t, "at": None} for t in ov["trend"]
            ], "held_out": {**ov["held_out"], "at": None, "line_value": None},
                "excluded": {**ov["excluded"], "at": None, "line_value": None}}
        ctx["ov"] = ov
    elif tab == "san-pham":
        stats = orders.product_stats(lines, rollups)
        if not has_finance:
            stats = [{**s, "line_value": None} for s in stats]
        ctx["products"] = stats
    elif tab == "gia":
        ctx["fin"] = orders.finance_stats(lines, rollups)
    elif tab == "van-hanh":
        ctx["ops"] = orders.ops_stats(rollups)
    elif tab == "huy-tra":
        ctx["cancel"] = orders.cancel_stats(rollups, lines)
    elif tab == "don-hang":
        q = (request.query_params.get("q") or "").strip().lower()
        carrier = (request.query_params.get("carrier") or "").strip()
        shown = rollups
        if carrier:
            shown = [r for r in shown if r["carrier"] == carrier]
        if q:
            shown = [
                r
                for r in shown
                if q in r["order_id"].lower()
                or any(q in (ln.get("product_name") or "").lower() for ln in r["lines"])
            ]
        ctx["carriers"] = db.orders_distinct_carriers()
        ctx["q"] = request.query_params.get("q") or ""
        ctx["carrier"] = carrier
        ctx["orders_total"] = len(shown)
        ctx["order_rows"] = [
            {
                **r,
                "line_value": r["line_value"] if has_finance else None,
                "at": r["at"] if has_finance else None,
            }
            for r in shown[:200]
        ]
    elif tab == "chat-luong":
        ctx["dq"] = orders.data_quality(lines, rollups)
        ctx["quarantine"] = db.orders_list_quarantine(100)
        ctx["imports"] = db.orders_list_imports(20)
    elif tab == "nhap":
        vault_shops = []
        for it in db.vault_list(category="shop"):
            label = (it.get("label") or "").strip()
            if label and label not in vault_shops:
                vault_shops.append(label)
        known = sorted(set(vault_shops) | set(db.orders_distinct_shops()))
        ctx["shop_choices"] = known
        ctx["imports"] = db.orders_list_imports(50)
        ctx["audit"] = db.orders_list_audit(30)
    return templates.TemplateResponse("orders.html", _ctx(request, user, **ctx))


def _strip_order_money(rollup: dict, lines: list) -> tuple:
    """Loại số tiền khỏi dữ liệu trả về khi user thiếu quyền tài chính
    (loại ở server — giá trị không hề xuất hiện trong HTML)."""
    rollup = {**rollup, "line_value": None, "at": None, "ad": None}
    lines = [
        {
            **ln,
            "amount_ac": None,
            "voucher_shop": None,
            "voucher_shopee": None,
            "buyer_paid_at": None,
            "order_total_ad": None,
            "line_value": None,
        }
        for ln in lines
    ]
    return rollup, lines


@router.get(_ORDERS_BASE + "/don/{order_id}", response_class=HTMLResponse)
def page_order_detail(request: Request, order_id: str):
    user, redir = _orders_guard(request)
    if redir:
        return redir
    shop = (request.query_params.get("shop") or "").strip()
    lines = db.orders_get_lines(shop, order_id) if shop else []
    if not lines:
        # Không truyền shop: tìm theo mã đơn trên mọi shop.
        for ln in db.orders_list_lines():
            if ln["order_id"] == order_id:
                shop = ln["shop"]
                lines = db.orders_get_lines(shop, order_id)
                break
    if not lines:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    rollup = orders.rollup_order(order_id, lines)
    _annotate_exclusions("", [rollup])
    has_finance = bool(user.get("can_view_order_finance"))
    lines = [{**ln, "line_value": orders.line_value(ln)} for ln in lines]
    if not has_finance:
        rollup, lines = _strip_order_money(rollup, lines)
    buyer = db.orders_get_buyer(shop, order_id)
    return templates.TemplateResponse(
        "orders_detail.html",
        _ctx(
            request,
            user,
            rollup=rollup,
            lines=lines,
            shop=shop,
            buyer=buyer,
            buyer_revealed=False,
            has_finance=has_finance,
            can_pii=bool(user.get("can_view_buyer_pii")),
            can_import=bool(user.get("can_import_orders")),
            msg=request.query_params.get("msg") or "",
            ac_label=orders.AC_LABEL,
            at_label=orders.AT_LABEL,
        ),
    )


@router.post(_ORDERS_BASE + "/don/{order_id}/reveal", response_class=HTMLResponse)
def page_order_reveal_pii(request: Request, order_id: str):
    user, redir = _orders_guard(request)
    if redir:
        return redir
    if not user.get("can_view_buyer_pii"):
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền xem thông tin người mua."
        )
    shop = (request.query_params.get("shop") or "").strip()
    lines = db.orders_get_lines(shop, order_id) if shop else []
    if not lines:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    db.orders_audit(
        user["id"], user["username"], "reveal_pii", f"Đơn {order_id} (shop: {shop})"
    )
    rollup = orders.rollup_order(order_id, lines)
    _annotate_exclusions("", [rollup])
    has_finance = bool(user.get("can_view_order_finance"))
    lines = [{**ln, "line_value": orders.line_value(ln)} for ln in lines]
    if not has_finance:
        rollup, lines = _strip_order_money(rollup, lines)
    buyer = db.orders_get_buyer(shop, order_id)
    return templates.TemplateResponse(
        "orders_detail.html",
        _ctx(
            request,
            user,
            rollup=rollup,
            lines=lines,
            shop=shop,
            buyer=buyer,
            buyer_revealed=True,
            has_finance=has_finance,
            can_pii=True,
            can_import=bool(user.get("can_import_orders")),
            msg="",
            ac_label=orders.AC_LABEL,
            at_label=orders.AT_LABEL,
        ),
    )


@router.post(_ORDERS_BASE + "/don/{order_id}/exclude")
def page_order_exclude_confirm(request: Request, order_id: str):
    """Xác nhận loại trừ 1 đơn khỏi hàng chờ đối soát (U2): đơn vẫn
    nằm ngoài KPI chính nhưng không còn bị tính là "chờ kiểm tra".
    Yêu cầu quyền nhập file; ghi order_exclusions + audit."""
    user, redir = _orders_guard(request)
    if redir:
        return redir
    if not user.get("can_import_orders"):
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền xác nhận loại trừ đơn."
        )
    shop = (request.query_params.get("shop") or "").strip()
    lines = db.orders_get_lines(shop, order_id) if shop else []
    if not lines:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    db.orders_add_exclusion(shop, order_id, _actor(user))
    db.orders_audit(
        user["id"],
        user["username"],
        "exclude_confirm",
        f"Đơn {order_id} (shop: {shop}): xác nhận loại trừ khỏi hàng chờ đối soát.",
    )
    return RedirectResponse(
        url=f"{_ORDERS_BASE}/don/{order_id}?shop={quote(shop)}"
        "&msg=" + quote("Đã xác nhận loại trừ đơn này khỏi hàng chờ đối soát."),
        status_code=303,
    )


def _annotate_exclusions(shop: str, rollups: list) -> None:
    """Gắn cờ 'excluded' (đã xác nhận loại trừ) lên các rollup của 1 shop."""
    excl = db.orders_list_exclusions()
    for r in rollups:
        r["excluded"] = (shop or r["shop"], r["order_id"]) in excl


_RECON_CONCLUSIONS = {
    1: "Khớp công thức gốc",
    2: "Khớp khi tính thêm AK, AQ",
    3: "Chưa khớp — cần kiểm tra",
}


def _orders_preview_analysis(shop: str, items: list) -> dict:
    """Phân tích xem trước: dòng mới/trùng, đơn đã có, đơn cần kiểm tra
    tiền (đối soát trên dữ liệu GỘP file mới + dòng đã có trong hệ thống)
    + bảng chênh lệch đối soát theo đơn (U3) — chạy trên dữ liệu tạm,
    CHƯA ghi gì vào DB."""
    ok_items = [it for it in items if it["status"] == "ok"]
    new_lines = dup_lines = updated_lines = 0
    for it in ok_items:
        existing_line = db.orders_get_line(
            shop, it["data"]["order_id"], it["data"]["line_key"]
        )
        it["exists"] = existing_line is not None
        it["will_update"] = False
        if existing_line is not None:
            compare_cols = [
                c for c in db.ORDER_LINE_COLUMNS
                if c not in ("import_id", "shop", "order_id", "line_key")
            ]
            it["will_update"] = any(
                str(existing_line.get(c) or "") != str(it["data"].get(c) or "")
                for c in compare_cols
            )
            if it["will_update"]:
                updated_lines += 1
            else:
                dup_lines += 1
        else:
            new_lines += 1
    file_order_ids = {it["data"]["order_id"] for it in ok_items}
    existing_ids = db.orders_existing_order_ids(shop)
    # Gộp theo line_key: dòng trong file thắng (trùng khóa = cùng dữ liệu).
    merged: dict[str, dict] = {}
    for oid in file_order_ids & existing_ids:
        for ln in db.orders_get_lines(shop, oid):
            merged[ln["line_key"]] = ln
    for it in ok_items:
        d = {**it["data"], "shop": shop}
        merged[d["line_key"]] = d
    by_order: dict[str, list] = {}
    for ln in merged.values():
        by_order.setdefault(ln["order_id"], []).append(ln)
    flagged = []
    recon_rows = []
    tier_counts: Counter = Counter()
    for oid in sorted(file_order_ids):
        r = orders.rollup_order(oid, by_order.get(oid, []))
        if r["flagged"]:
            flagged.append(r)
        if r["cancelled"]:
            conclusion = "Đơn đã hủy — không đối soát"
        elif r["at_inconsistent"]:
            conclusion = "AT không nhất quán giữa các dòng"
            tier_counts[3] += 1
        elif r["tier"] in _RECON_CONCLUSIONS:
            conclusion = _RECON_CONCLUSIONS[r["tier"]]
            tier_counts[r["tier"]] += 1
        else:
            conclusion = "Không đủ dữ liệu đối soát"
        recon_rows.append(
            {
                "order_id": oid,
                "n_lines": r["n_lines"],
                "ac_total": r["sum_ac"],
                "ae_total": r["ae_total"],
                "ae_level": r["ae_level"],
                "ag_total": r["ag_total"],
                "ag_level": r["ag_level"],
                "formula_value": r["line_value"],
                "ad": r["ad"],
                "at": r["at"],
                "diff_at": r["recon_diff"],
                "tier": r["tier"],
                "conclusion": conclusion,
                "quarantined": False,
            }
        )
    for it in items:
        if it["status"] != "quarantine":
            continue
        raw = it.get("raw") or {}
        recon_rows.append(
            {
                "order_id": raw.get("order_id_raw") or "(trống)",
                "n_lines": 0,
                "ac_total": raw.get("amount_ac"),
                "ae_total": None,
                "ae_level": "line",
                "ag_total": None,
                "ag_level": "line",
                "formula_value": None,
                "ad": None,
                "at": raw.get("buyer_paid_at"),
                "diff_at": None,
                "tier": None,
                "conclusion": "Dòng lỗi bị cách ly",
                "quarantined": True,
            }
        )
        tier_counts["quarantine"] += 1
    # Hàng có vấn đề lên đầu: tầng 3 / cách ly -> tầng 2 -> tầng 1 -> hủy.
    _rank = {3: 0, None: 1, 2: 2, 1: 3}
    recon_rows.sort(
        key=lambda r: (
            0 if r["quarantined"] else _rank.get(r["tier"], 4),
            r["order_id"],
        )
    )
    recon_total = len(recon_rows)
    return {
        "total_rows": len(items),
        "ok_rows": len(ok_items),
        "quarantine_rows": len(items) - len(ok_items),
        "unique_orders": len(file_order_ids),
        "new_lines": new_lines,
        "dup_lines": dup_lines,
        "updated_lines": updated_lines,
        "existing_orders": len(file_order_ids & existing_ids),
        "new_orders": len(file_order_ids - existing_ids),
        "flagged": flagged,
        "recon_rows": recon_rows[:200],
        "recon_total": recon_total,
        "recon_rest": max(0, recon_total - 200),
        "tier_counts": tier_counts,
    }


@router.post(_ORDERS_BASE + "/import", response_class=HTMLResponse)
async def page_orders_import(
    request: Request,
    file: Annotated[UploadFile | None, File()] = None,
    shop_select: Annotated[str, Form()] = "",
    shop_new: Annotated[str, Form()] = "",
):
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return redir
    if not user.get("can_import_orders"):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền nhập file đơn hàng.")
    shop = (shop_new or "").strip() or (shop_select or "").strip()
    back = _ORDERS_BASE + "?tab=nhap"
    if not shop:
        return _import_error_page(request, user, "Chưa chọn shop cho file đơn này.", back)
    if file is None or not file.filename:
        return _import_error_page(request, user, "Chưa chọn file để nạp.", back)
    raw = await file.read()
    try:
        headers, rows = importer.read_order_table(raw, file.filename)
        items, _mapping, col_warnings = orders.parse_order_rows(headers, rows, shop)
    except ValueError as e:
        return _import_error_page(request, user, str(e), back)
    file_hash = hashlib.sha256(raw).hexdigest()
    prev_import = db.orders_import_by_hash(file_hash)
    analysis = _orders_preview_analysis(shop, items)
    token = _stash_put(
        user["id"],
        {
            "kind": "orders",
            "filename": file.filename,
            "raw": raw,
            "shop": shop,
            "file_hash": file_hash,
            "items": items,
            "col_warnings": col_warnings,
        },
    )
    return templates.TemplateResponse(
        "orders_preview.html",
        _ctx(
            request,
            user,
            filename=file.filename,
            shop=shop,
            items=items,
            analysis=analysis,
            col_warnings=col_warnings,
            prev_import=prev_import,
            has_finance=bool(user.get("can_view_order_finance")),
            token=token,
            back_url=back,
            confirm_url=_ORDERS_BASE + "/import/confirm",
            cancel_url=_ORDERS_BASE + "/import/cancel",
        ),
    )


@router.post(_ORDERS_BASE + "/import/confirm", response_class=HTMLResponse)
async def page_orders_import_confirm(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return redir
    if not user.get("can_import_orders"):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền nhập file đơn hàng.")
    stash = _stash_get(token, user["id"], "orders")
    back = _ORDERS_BASE + "?tab=nhap"
    if stash is None:
        return _import_error_page(
            request,
            user,
            "Phiên xem trước đã hết hạn hoặc không hợp lệ — chưa ghi gì cả. Hãy nạp lại file.",
            back,
            status=400,
        )
    _stash_pop(token)
    shop = stash["shop"]
    items = stash["items"]
    analysis = _orders_preview_analysis(shop, items)
    batch_id = db.orders_create_import(
        {
            "shop": shop,
            "filename": stash["filename"],
            "file_hash": stash["file_hash"],
            "total_rows": analysis["total_rows"],
            "unique_orders": analysis["unique_orders"],
            "new_orders": analysis["new_orders"],
            "dup_orders": analysis["existing_orders"],
            "new_lines": 0,  # cập nhật sau khi ghi thật bên dưới
            "dup_lines": analysis["dup_lines"],
            "flagged_orders": len(analysis["flagged"]),
            "quarantine_rows": analysis["quarantine_rows"],
            "missing_columns": ", ".join(stash["col_warnings"]),
            "imported_by": _actor(user),
        }
    )
    n_inserted = 0
    n_updated = 0
    touched_orders: set[str] = set()
    for it in items:
        if it["status"] == "quarantine":
            db.orders_insert_quarantine(
                {
                    "import_id": batch_id,
                    "shop": shop,
                    "row_no": it["row"],
                    "reason": it["reason"],
                    **it["raw"],
                }
            )
            continue
        d = {**it["data"], "shop": shop, "import_id": batch_id}
        result = db.orders_upsert_line(d)
        if result == "inserted":
            n_inserted += 1
        elif result == "updated":
            n_updated += 1
        if result in ("inserted", "updated"):
            touched_orders.add(d["order_id"])
            if it.get("buyer"):
                db.orders_upsert_buyer(shop, d["order_id"], it["buyer"])
    # Ghi đè số dòng mới bằng số ghi thật (chống trùng khóa ở tầng DB).
    db.orders_update_import_new_lines(batch_id, n_inserted)
    # U4: lưu bản sao FILE GỐC cạnh DB (local-only) để đối chiếu sau này.
    raw = stash.get("raw")
    if raw:
        stored_path = orders.save_original_file(batch_id, stash["filename"], raw)
        db.orders_update_import_original(batch_id, stored_path)
    db.orders_audit(
        user["id"],
        user["username"],
        "import",
        f"File {stash['filename']} (shop: {shop}): {n_inserted} dòng mới, "
        f"{n_updated} dòng cập nhật, {analysis['dup_lines']} dòng không đổi, "
        f"{analysis['quarantine_rows']} dòng cách ly.",
    )
    return templates.TemplateResponse(
        "orders_result.html",
        _ctx(
            request,
            user,
            filename=stash["filename"],
            shop=shop,
            n_inserted=n_inserted,
            n_updated=n_updated,
            n_dup=analysis["dup_lines"],
            n_quarantine=analysis["quarantine_rows"],
            n_flagged=len(analysis["flagged"]),
            back_url=_ORDERS_BASE + "?tab=tong-quan",
        ),
    )


@router.post(_ORDERS_BASE + "/import/cancel")
async def page_orders_import_cancel(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return redir
    _stash_pop(token)
    return RedirectResponse(url=_ORDERS_BASE + "?tab=nhap", status_code=303)


@router.post(_ORDERS_BASE + "/import/{batch_id}/delete")
async def page_orders_import_delete(request: Request, batch_id: int):
    user, redir = auth.page_guard_sidebar(request, "analysis")
    if redir:
        return redir
    if not user.get("can_import_orders"):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền nhập file đơn hàng.")
    batch = next((b for b in db.orders_list_imports(500) if b["id"] == batch_id), None)
    if batch is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đợt nhập.")
    res = db.orders_delete_import(batch_id)
    if batch.get("original_path"):
        orders.delete_original_file(batch["original_path"])
    db.orders_audit(
        user["id"],
        user["username"],
        "delete_batch",
        f"Xoá đợt nhập #{batch_id} (file {batch['filename']}, shop {batch['shop']}): "
        f"{res['lines']} dòng, {res['quarantine']} dòng cách ly, {res['buyers']} người mua.",
    )
    return RedirectResponse(
        url=_ORDERS_BASE + "?tab=nhap&msg=" + quote("Đã xoá đợt nhập."), status_code=303
    )


@router.get(_ORDERS_BASE + "/import/{batch_id}/file")
def page_orders_import_file(request: Request, batch_id: int):
    """Tải FILE GỐC của 1 đợt nhập (U4): chỉ chủ sở hữu hoặc người có
    quyền nhập; kiểm tra SHA-256 khớp với hash đã lưu trước khi cho
    tải; mỗi lần tải ghi audit download_original."""
    user, redir = _orders_guard(request)
    if redir:
        return redir
    if not (user.get("is_owner") or user.get("can_import_orders")):
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền tải file gốc đợt nhập."
        )
    batch = db.orders_get_import(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đợt nhập.")
    if not batch.get("original_path"):
        raise HTTPException(
            status_code=404, detail="Đợt nhập này chưa lưu file gốc."
        )
    raw = orders.read_original_file(batch["original_path"])
    if raw is None:
        raise HTTPException(
            status_code=404, detail="Không tìm thấy file gốc trên máy."
        )
    if hashlib.sha256(raw).hexdigest() != batch["file_hash"]:
        raise HTTPException(
            status_code=409,
            detail="File gốc trên máy KHÔNG khớp hash đã lưu — từ chối tải.",
        )
    db.orders_audit(
        user["id"],
        user["username"],
        "download_original",
        f"Tải file gốc đợt nhập #{batch_id} ({batch['filename']}, shop: {batch['shop']}).",
    )
    safe_name = orders._sanitize_filename(batch["filename"])
    return Response(
        content=raw,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


@router.get(_ORDERS_BASE + "/export")
def page_orders_export(request: Request):
    user, redir = _orders_guard(request)
    if redir:
        return redir
    if not user.get("can_export_orders"):
        raise HTTPException(
            status_code=403, detail="Tài khoản không có quyền xuất dữ liệu đơn hàng."
        )
    has_finance = bool(user.get("can_view_order_finance"))
    can_pii = bool(user.get("can_view_buyer_pii"))
    flt = _orders_filters(request)
    lines = _orders_lines(flt)
    rollups = orders.rollup_orders(lines)
    out = io.StringIO()
    w = csv.writer(out)
    header = [
        "Shop", "Mã đơn hàng", "Ngày đặt", "Trạng thái", "Số dòng", "Số lượng",
        "Đơn vị vận chuyển", "Phương thức thanh toán", "Tỉnh/Thành phố",
    ]
    if has_finance:
        header += ["Giá trị sau voucher (VNĐ)", orders.AT_LABEL + " (VNĐ)"]
    if can_pii:
        header += ["Người mua", "Tên người nhận", "Số điện thoại", "Địa chỉ nhận hàng"]
    w.writerow(header)
    for r in rollups:
        row = [
            r["shop"], r["order_id"], r["order_date"], r["status"], r["n_lines"],
            r["qty"], r["carrier"], r["payment_method"], r["province"],
        ]
        if has_finance:
            row += [
                "" if r["line_value"] is None else int(round(r["line_value"])),
                "" if r["at"] is None else int(round(r["at"])),
            ]
        if can_pii:
            b = db.orders_get_buyer(r["shop"], r["order_id"]) or {}
            row += [
                b.get("buyer_username") or "",
                b.get("recipient_name") or "",
                b.get("phone") or "",
                b.get("address") or "",
            ]
        w.writerow(row)
    db.orders_audit(
        user["id"],
        user["username"],
        "export",
        f"Xuất {len(rollups)} đơn (shop: {flt['shop'] or 'tất cả'}, "
        f"{flt['rng']['cur_start']}..{flt['rng']['cur_end']}).",
    )
    content = "﻿" + out.getvalue()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="shopee-orders.csv"'
        },
    )


# ------------------------------ apyko uni ---------------------------------


@router.get("/uni", response_class=HTMLResponse)
def page_uni_list(request: Request):
    user, redir = auth.page_guard_sidebar(request, "uni")
    if redir:
        return redir
    all_lessons = lessons.list_lessons()
    learned = db.get_learned_lessons(user["id"])
    done = sum(1 for les in all_lessons if les["id"] in learned)
    total = len(all_lessons)
    pct = round(done / total * 100) if total else 0
    return templates.TemplateResponse(
        "uni_list.html",
        _ctx(request, user, lessons=all_lessons, learned=learned, done=done, total=total, pct=pct),
    )


@router.get("/uni/{lesson_id}", response_class=HTMLResponse)
def page_uni_detail(lesson_id: str, request: Request):
    user, redir = auth.page_guard_sidebar(request, "uni")
    if redir:
        return redir
    lesson = lessons.get_lesson(lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài học")
    learned = db.get_learned_lessons(user["id"])
    return templates.TemplateResponse(
        "uni_detail.html",
        _ctx(
            request,
            user,
            lesson=lesson,
            body_html=lessons.render_markdown(lesson["body_md"]),
            is_learned=lesson_id in learned,
        ),
    )


@router.post("/uni/{lesson_id}/learn")
async def page_uni_learn(lesson_id: str, request: Request):
    user, redir = auth.page_guard_sidebar(request, "uni")
    if redir:
        return redir
    if lessons.get_lesson(lesson_id) is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài học")
    form = await request.form()
    learned = (form.get("learned") or "") == "1"
    db.set_lesson_learned(user["id"], lesson_id, learned)
    return RedirectResponse(url=f"/uni/{lesson_id}", status_code=303)


# ------------------------------ seeding (SOP chỉ đọc) ----------------------
# Trang SOP "Seeding": nội dung nguyên văn từ file user gửi, kèm ảnh
# minh họa trong static/seeding/ (file gốc, không chỉnh sửa). Không có tính
# năng tương tác. Quyền xem: grant sidebar "seeding" (registry app/sidebar.py).


@router.get("/seeding", response_class=HTMLResponse)
def page_seeding(request: Request, sheet: str | None = None):
    user, redir = auth.page_guard_sidebar(request, "seeding")
    if redir:
        return redir
    sheet = sheet if sheet in ("shopee", "tiktok") else "shopee"
    return templates.TemplateResponse(
        "seeding.html", _ctx(request, user, sheet=sheet)
    )


# ------------------------------ accounts (owner) ---------------------------


# Quyền KHÔNG thuộc sidebar (form phân quyền render thêm sau nhóm sidebar
# lấy từ registry app/sidebar.py): nội dung đơn hàng, sửa/xóa, vai trò CL.
_PERM_FIELDS = [
    ("can_view_orders", "Xem Phân tích đơn Shopee"),
    ("can_view_order_finance", "Xem dữ liệu tài chính đơn hàng"),
    ("can_import_orders", "Nhập file đơn hàng Shopee"),
    ("can_export_orders", "Xuất dữ liệu đơn hàng"),
    ("can_view_buyer_pii", "Xem thông tin người mua (đơn hàng)"),
    ("can_add_edit_products", "Thêm / sửa dữ liệu (chỉ module được cấp Xem)"),
    ("can_delete_products", "Xóa dữ liệu (chỉ module được cấp Xem)"),
    ("can_checklist_leader", "Leader checklist"),
    ("can_checklist_admin", "Quản trị checklist"),
]


def _valid_username(username: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username or ""))


# --- Kho tài khoản (vault): tab shop / noi-bo / ban-giao của /accounts ---
# /accounts KHÔNG có ?tab= giữ nguyên hành vi cũ (đăng nhập & phân quyền,
# chỉ chủ sở hữu) — các tab kho phải gọi đích danh. Mật khẩu (tài khoản
# shop lẫn nội bộ) chỉ render cho chủ sở hữu / người có quyền sửa; người
# xem thường không thấy giá trị mật khẩu ở bất cứ đâu trong HTML.

_VAULT_KINDS = ["Ngân hàng", "Shopee", "TikTok Shop", "Facebook", "Email", "Zalo", "Khác"]
_VAULT_TABS = ("shop", "noi-bo", "ban-giao", "dang-nhap")
_SHOP_PLATFORMS = ["Shopee", "TikTok Shop", "Lazada", "Khác"]
_SHOP_ROLES = ["Tài khoản chính", "Tài khoản phụ"]


def _vault_actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


def _vault_tab_of(category: str) -> str:
    return "shop" if category == "shop" else "noi-bo"


def _vault_shop_copy_text(it: dict) -> str:
    """Text chép nhanh của 1 tài khoản shop (chỉ tạo cho người có quyền xem mật khẩu)."""
    lines = [f"Shop: {it.get('label') or ''} ({it.get('kind') or ''})"]
    if (it.get("username") or "").strip():
        lines.append(f"Tài khoản: {it['username']}")
    if (it.get("password") or "").strip():
        lines.append(f"Mật khẩu: {it['password']}")
    return "\n".join(lines)


def _vault_noibo_copy_text(it: dict) -> str:
    """Text chép nhanh đăng nhập + mật khẩu (chỉ tạo cho người có quyền xem)."""
    return (
        f"Tài khoản: {it.get('username') or ''}\n"
        f"Mật khẩu: {it.get('password') or ''}"
    )


def _vn_today_str() -> str:
    """Ngày hôm nay theo giờ Việt Nam, dạng DD/MM/YYYY."""
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%d/%m/%Y")


def _build_handover_text(
    assignee: str, internal: list, shops: list, can_see_pw: bool
) -> str:
    """Bản bàn giao tài khoản cho 1 nhân sự — text thuần để chép 1 lần.

    Dòng nào không có dữ liệu thì bỏ qua; mục nào trống thì bỏ cả mục.
    Người không có quyền xem mật khẩu nhận dòng thay thế cố định.
    """
    lines = [
        "THÔNG TIN BÀN GIAO TÀI KHOẢN",
        f"Nhân sự: {assignee}",
        f"Ngày: {_vn_today_str()}",
    ]
    if internal:
        lines += ["", "A. TÀI KHOẢN NỘI BỘ"]
        for i, it in enumerate(internal, 1):
            lines.append(f"{i}. [{it.get('kind') or 'Khác'}] {it.get('label') or ''}")
            if (it.get("username") or "").strip():
                lines.append(f"   Đăng nhập: {it['username']}")
            if (it.get("password") or "").strip():
                pw = it["password"] if can_see_pw else "(liên hệ quản lý để nhận)"
                lines.append(f"   Mật khẩu: {pw}")
            if (it.get("url") or "").strip():
                lines.append(f"   Link: {it['url']}")
            if (it.get("note") or "").strip():
                lines.append(f"   Ghi chú: {it['note']}")
    if shops:
        lines += ["", "B. TÀI KHOẢN SHOP PHỤ TRÁCH"]
        for i, it in enumerate(shops, 1):
            lines.append(f"{i}. [{it.get('kind') or 'Khác'}] {it.get('label') or ''}")
            if (it.get("account_holder") or "").strip():
                lines.append(f"   Loại tài khoản: {it['account_holder']}")
            if (it.get("username") or "").strip():
                lines.append(f"   Đăng nhập: {it['username']}")
            if (it.get("password") or "").strip():
                pw = it["password"] if can_see_pw else "(liên hệ quản lý để nhận)"
                lines.append(f"   Mật khẩu: {pw}")
            if (it.get("url") or "").strip():
                lines.append(f"   Link: {it['url']}")
            if (it.get("note") or "").strip():
                lines.append(f"   Ghi chú: {it['note']}")
    return "\n".join(lines)


_FLASH_COOKIE = "apyko_flash_code"
_FLASH_CODES: dict[str, tuple[str, str, float]] = {}
_FLASH_LOCK = threading.Lock()


def _redirect_with_activation_code(username: str, code: str):
    """Mã kích hoạt chỉ hiện một lần qua flash cookie, không nằm trên URL."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _FLASH_LOCK:
        expired = [k for k, v in _FLASH_CODES.items() if v[2] <= now]
        for key in expired:
            _FLASH_CODES.pop(key, None)
        _FLASH_CODES[token] = (username, code, now + 600)
    resp = RedirectResponse(url="/accounts?tab=dang-nhap", status_code=303)
    resp.set_cookie(
        _FLASH_COOKIE,
        token,
        max_age=600,
        httponly=True,
        samesite="lax",
        path="/accounts",
    )
    return resp


def _accounts_base_ctx(user: dict, tab: str) -> dict:
    """Context mặc định của trang /accounts cho mọi tab (đủ biến cho template)."""
    is_owner = bool(user.get("is_owner"))
    can_edit = bool(user.get("can_add_edit_products"))
    # Loại tài khoản nội bộ: built-in (luôn có) + loại user tự thêm.
    kinds = list(_VAULT_KINDS)
    custom_types = db.vault_type_names_custom()
    for t in custom_types:
        if t["name"] not in kinds:
            kinds.append(t["name"])
    return {
        "tab": tab,
        "q": "",
        "err": None,
        "msg": None,
        "error": None,
        "users": [],
        "perm_fields": _PERM_FIELDS,
        "new_code": "",
        "new_user": "",
        "items": [],
        "edit_item": None,
        "kinds": kinds,
        "vault_types": custom_types,
        "user_grants": {},
        "platforms": _SHOP_PLATFORMS,
        "roles": _SHOP_ROLES,
        "assignees": [],
        "assignee": "",
        "internal_items": [],
        "shop_items": [],
        "handover_text": "",
        "can_edit": can_edit,
        "can_delete": bool(user.get("can_delete_products")),
        "can_see_pw": is_owner or can_edit,
    }


@router.get("/accounts", response_class=HTMLResponse)
def page_accounts(
    request: Request,
    tab: str | None = None,
    q: str | None = None,
    assignee: str | None = None,
    edit: int | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if tab not in _VAULT_TABS:
        tab = "dang-nhap"
    ctx = _accounts_base_ctx(user, tab)
    ctx.update(q=q or "", err=err, msg=msg, new_code="", new_user="")
    is_owner = bool(user.get("is_owner"))
    if tab == "dang-nhap":
        if not is_owner:
            raise HTTPException(status_code=403, detail="Chỉ chủ sở hữu được thực hiện.")
        users_list = db.list_users()
        grants_map = db.sidebar_grants_map()
        for u in users_list:
            u["sidebar_labels"] = ", ".join(
                it["label"]
                for it in sidebar.SIDEBAR_ITEMS
                if it["id"] in grants_map.get(u["id"], set())
            )
        ctx["users"] = users_list
        ctx["user_grants"] = grants_map
        flash = _FLASH_CODES.pop(request.cookies.get(_FLASH_COOKIE) or "", None)
        if flash and flash[2] > time.time():
            ctx["new_user"], ctx["new_code"] = flash[0], flash[1]
        resp = templates.TemplateResponse("accounts.html", _ctx(request, user, **ctx))
        resp.delete_cookie(_FLASH_COOKIE)
        return resp
    if not (is_owner or sidebar.has_grant(user, "accounts")):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền này.")
    if tab in ("shop", "noi-bo"):
        category = "shop" if tab == "shop" else "noi_bo"
        items = db.vault_list(category, q)
        for it in items:
            it["has_password"] = bool((it.get("password") or "").strip())
            acct = str(it.get("account_number") or "")
            it["account_number_masked"] = ("••••" + acct[-4:]) if len(acct) > 4 else "••••"
            if ctx["can_see_pw"]:
                it["copy_text"] = (
                    _vault_shop_copy_text(it)
                    if category == "shop"
                    else _vault_noibo_copy_text(it)
                )
            else:
                # Người xem thường: mật khẩu không được xuất hiện trong HTML,
                # template chỉ biết tài khoản CÓ mật khẩu hay không để hiện •••.
                it["password"] = ""
                it["copy_text"] = ""
        ctx["items"] = items
        if edit:
            item = db.vault_get(edit)
            if item is None or item["category"] != category:
                raise HTTPException(
                    status_code=404,
                    detail="Không tìm thấy tài khoản cần sửa. Hãy quay lại danh sách và chọn lại.",
                )
            ctx["edit_item"] = item
    else:  # ban-giao
        names = db.vault_assignees()
        ctx["assignees"] = names
        chosen = (assignee or "").strip()
        if chosen and chosen in names:
            internal = db.vault_list("noi_bo", assignee=chosen)
            shops = db.vault_list("shop", assignee=chosen)
            ctx["assignee"] = chosen
            ctx["internal_items"] = internal
            ctx["shop_items"] = shops
            ctx["handover_text"] = _build_handover_text(
                chosen, internal, shops, ctx["can_see_pw"]
            )
    return templates.TemplateResponse("accounts.html", _ctx(request, user, **ctx))


@router.post("/accounts/create")
async def page_accounts_create(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not user.get("is_owner"):
        raise HTTPException(status_code=403)
    form = await request.form()
    username = (form.get("username") or "").strip()
    display = (form.get("display_name") or "").strip() or username
    error = None
    if not _valid_username(username):
        error = "Tên đăng nhập: 3–32 ký tự (chữ, số, _ . -)."  # noqa: RUF001
    elif db.get_user_by_username(username):
        error = "Tên đăng nhập đã tồn tại."
    if error:
        ctx = _accounts_base_ctx(user, "dang-nhap")
        users_list = db.list_users()
        grants_map = db.sidebar_grants_map()
        for u in users_list:
            u["sidebar_labels"] = ", ".join(
                it["label"]
                for it in sidebar.SIDEBAR_ITEMS
                if it["id"] in grants_map.get(u["id"], set())
            )
        ctx.update(
            users=users_list,
            user_grants=grants_map,
            error=error,
            form_username=username,
            form_display_name=display,
            form_sidebar_ids={
                it["id"]
                for it in sidebar.SIDEBAR_ITEMS
                if form.get("sidebar_" + it["id"])
            },
            form_perm_fields={
                field for field, _label in _PERM_FIELDS if form.get(field)
            },
        )
        return templates.TemplateResponse(
            "accounts.html",
            _ctx(request, user, **ctx),
            status_code=422,
        )
    code = auth.new_activation_code()
    uid = db.create_user(
        {
            "username": username,
            "display_name": display,
            "password_hash": "",
            "is_owner": 0,
            "is_active": 0,
            "must_activate": 1,
            "activation_code": code,
            **{field: 1 if form.get(field) else 0 for field, _label in _PERM_FIELDS},
        }
    )
    # Grant sidebar = đúng các ô sidebar_* được tick (registry app/sidebar.py).
    db.sidebar_set_grants(
        uid,
        [it["id"] for it in sidebar.SIDEBAR_ITEMS if form.get("sidebar_" + it["id"])],
    )
    _audit(user, "user_create", username)
    return _redirect_with_activation_code(username, code)


@router.post("/accounts/{user_id}/reset-code")
async def page_accounts_reset_code(user_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not user.get("is_owner"):
        raise HTTPException(status_code=403)
    target = db.get_user(user_id)
    if target is None or target.get("is_owner"):
        raise HTTPException(status_code=404)
    code = auth.new_activation_code()
    db.update_user(
        user_id,
        {
            "activation_code": code,
            "must_activate": 1,
            "is_active": 0,
        },
    )
    db.revoke_user_sessions(user_id)
    _audit(user, "user_reset_code", target["username"])
    return _redirect_with_activation_code(target["username"], code)


@router.post("/accounts/{user_id}/toggle-lock")
async def page_accounts_toggle_lock(user_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not user.get("is_owner"):
        raise HTTPException(status_code=403)
    target = db.get_user(user_id)
    if target is None or target.get("is_owner"):
        raise HTTPException(status_code=404)
    new_active = 0 if target.get("is_active") else 1
    db.update_user(user_id, {"is_active": new_active})
    if not new_active:
        db.revoke_user_sessions(user_id)
    return RedirectResponse(url="/accounts", status_code=303)


@router.post("/accounts/{user_id}/perms")
async def page_accounts_perms(user_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not user.get("is_owner"):
        raise HTTPException(status_code=403)
    target = db.get_user(user_id)
    if target is None or target.get("is_owner"):
        raise HTTPException(status_code=404)
    form = await request.form()
    db.update_user(
        user_id,
        {field: 1 if form.get(field) else 0 for field, _label in _PERM_FIELDS},
    )
    db.sidebar_set_grants(
        user_id,
        [it["id"] for it in sidebar.SIDEBAR_ITEMS if form.get("sidebar_" + it["id"])],
    )
    return RedirectResponse(url="/accounts", status_code=303)


@router.post("/accounts/{user_id}/delete")
async def page_accounts_delete(user_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not user.get("is_owner"):
        raise HTTPException(status_code=403)
    target = db.get_user(user_id)
    if target is None or target.get("is_owner") or target["id"] == user["id"]:
        raise HTTPException(status_code=404)
    db.delete_user(user_id)
    return RedirectResponse(url="/accounts", status_code=303)


# ------------------------------ kho tài khoản: thao tác ------------------------------


def _vault_payload(form, category: str) -> dict:
    """Đọc form thêm/sửa tài khoản kho.

    `shop` = tài khoản vận hành sàn của shop: cột account_holder lưu
    LOẠI tài khoản (chính/phụ), kind lưu nền tảng (Shopee/TikTok Shop...).
    """

    def _f(name: str) -> str:
        return (form.get(name) or "").strip()

    data = {
        "category": category,
        "kind": "",
        "label": _f("label"),
        "bank_name": _f("bank_name"),
        "account_number": _f("account_number"),
        "account_holder": _f("account_holder"),
        "username": _f("username"),
        "password": _f("password"),
        "url": _f("url"),
        "assignee": _f("assignee"),
        "note": _f("note"),
    }
    if category == "shop":
        kind = _f("kind")
        data["kind"] = kind if kind in _SHOP_PLATFORMS else "Shopee"
        role = _f("account_holder")
        data["account_holder"] = role if role in _SHOP_ROLES else "Tài khoản chính"
        data["bank_name"] = ""
        data["account_number"] = ""
    else:
        kind = _f("kind")
        allowed = list(_VAULT_KINDS) + [
            t["name"] for t in db.vault_type_names_custom()
        ]
        data["kind"] = kind if kind in allowed else "Khác"
    return data


@router.post("/accounts/vault/create")
async def page_vault_create(request: Request):
    user, redir = auth.page_guard_module(request, "accounts", "edit")
    if redir:
        return redir
    form = await request.form()
    category = form.get("category")
    if category not in ("shop", "noi_bo"):
        category = "shop"
    tab = _vault_tab_of(category)
    data = _vault_payload(form, category)
    if data["url"] and not data["url"].lower().startswith(("http://", "https://")):
        return RedirectResponse(
            url=f"/accounts?tab={tab}&err=" + quote("Link phải bắt đầu bằng http:// hoặc https://."),
            status_code=303,
        )
    if not data["label"]:
        return RedirectResponse(
            url=f"/accounts?tab={tab}&err=" + quote("Thiếu tên / nhãn tài khoản."),
            status_code=303,
        )
    db.vault_create(data, _vault_actor(user))
    _audit(user, "vault_create", f"{category}: {data['label']}")
    return RedirectResponse(
        url=f"/accounts?tab={tab}&msg=" + quote("Đã thêm tài khoản vào kho."),
        status_code=303,
    )


@router.post("/accounts/vault/{item_id}/update")
async def page_vault_update(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "accounts", "edit")
    if redir:
        return redir
    item = db.vault_get(item_id)
    if item is None:
        raise HTTPException(status_code=404)
    form = await request.form()
    data = _vault_payload(form, item["category"])
    tab = _vault_tab_of(item["category"])
    if data["url"] and not data["url"].lower().startswith(("http://", "https://")):
        return RedirectResponse(
            url=f"/accounts?tab={tab}&edit={item_id}&err="
            + quote("Link phải bắt đầu bằng http:// hoặc https://."),
            status_code=303,
        )
    if not data["label"]:
        return RedirectResponse(
            url=f"/accounts?tab={tab}&edit={item_id}&err="
            + quote("Thiếu tên / nhãn tài khoản."),
            status_code=303,
        )
    db.vault_update(item_id, data, _vault_actor(user))
    _audit(user, "vault_update", f"{item['category']}: {data['label']}")
    return RedirectResponse(
        url=f"/accounts?tab={tab}&msg=" + quote("Đã lưu thay đổi."), status_code=303
    )


@router.post("/accounts/vault/{item_id}/delete")
def page_vault_delete(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "accounts", "delete")
    if redir:
        return redir
    item = db.vault_get(item_id)
    if item is None:
        raise HTTPException(status_code=404)
    tab = _vault_tab_of(item["category"])
    db.vault_delete(item_id)
    _audit(user, "vault_delete", f"{item['category']}: {item.get('label', '')}")
    return RedirectResponse(
        url=f"/accounts?tab={tab}&msg=" + quote("Đã xóa tài khoản khỏi kho."),
        status_code=303,
    )


def _vault_type_redirect(err=None, msg=None):
    url = "/accounts?tab=noi-bo"
    if err:
        url += "&err=" + quote(err)
    if msg:
        url += "&msg=" + quote(msg)
    return RedirectResponse(url=url, status_code=303)


@router.post("/accounts/loai-tai-khoan/them")
async def page_vault_type_create(request: Request):
    user, redir = auth.page_guard_module(request, "accounts", "edit")
    if redir:
        return redir
    form = await request.form()
    try:
        db.vault_type_create(form.get("name") or "")
    except (ValueError, sqlite3.IntegrityError):
        return _vault_type_redirect(err="Tên loại tài khoản đã tồn tại hoặc không hợp lệ.")
    return _vault_type_redirect(msg="Đã thêm loại tài khoản.")


@router.post("/accounts/loai-tai-khoan/{type_id}/doi-ten")
async def page_vault_type_rename(type_id: int, request: Request):
    user, redir = auth.page_guard_module(request, "accounts", "edit")
    if redir:
        return redir
    form = await request.form()
    try:
        db.vault_type_rename(type_id, form.get("name") or "")
    except (ValueError, sqlite3.IntegrityError):
        return _vault_type_redirect(err="Tên loại tài khoản đã tồn tại hoặc không hợp lệ.")
    return _vault_type_redirect(msg="Đã đổi tên loại tài khoản.")


@router.post("/accounts/loai-tai-khoan/{type_id}/xoa")
def page_vault_type_delete(type_id: int, request: Request):
    user, redir = auth.page_guard_module(request, "accounts", "edit")
    if redir:
        return redir
    try:
        db.vault_type_delete(type_id)
    except ValueError as e:
        return _vault_type_redirect(err=str(e))
    return _vault_type_redirect(msg="Đã xóa loại tài khoản.")


# ------------------------------ JSON API ----------------------------------


@router.get("/api/products")
def api_list_products(
    user: dict = ApiCanViewProducts,
    q: str | None = None,
    category: str | None = None,
    status: str | None = None,
    sort: str = "updated_at",
    dir: str = "desc",
):
    items = db.list_products(
        q=q or None,
        category=category or None,
        status=status or None,
        sort=sort,
        dir=dir,
    )
    return {"items": items, "total": len(items)}


@router.post("/api/products", status_code=201)
async def api_create_product(request: Request, user: dict = ApiCanEditProducts):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"errors": {"body": "Body phải là JSON hợp lệ."}}, status_code=422)
    if not isinstance(body, dict):
        return JSONResponse({"errors": {"body": "Body phải là một object JSON."}}, status_code=422)
    errors = validate_product(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    pid = db.create_product(payload_from_input(body))
    return analyze_product(db.get_product(pid))


@router.get("/api/products/export")
def api_export_products(user: dict = ApiCanViewProducts):
    items = db.list_products(sort="updated_at", dir="desc")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_EXPORT_FIELDS)
    writer.writeheader()
    for a in items:
        p = a["product"]
        writer.writerow({f: ("" if p.get(f) is None else p.get(f)) for f in _EXPORT_FIELDS})
    payload = buf.getvalue().encode("utf-8-sig")
    filename = "products_export_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/products/{product_id}")
def api_get_product(product_id: int, user: dict = ApiCanViewProducts):
    p = db.get_product(product_id)
    if p is None:
        return JSONResponse({"detail": "Không tìm thấy"}, status_code=404)
    return analyze_product(p)


@router.put("/api/products/{product_id}")
async def api_update_product(product_id: int, request: Request, user: dict = ApiCanEditProducts):
    existing = db.get_product(product_id)
    if existing is None:
        return JSONResponse({"detail": "Không tìm thấy"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"errors": {"body": "Body phải là JSON hợp lệ."}}, status_code=422)
    if not isinstance(body, dict):
        return JSONResponse({"errors": {"body": "Body phải là một object JSON."}}, status_code=422)
    merged = dict(existing)
    for key, value in body.items():
        if key != "id":
            merged[key] = value
    errors = validate_product(merged)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    updated = db.update_product(product_id, payload_from_input(merged))
    return analyze_product(updated)


@router.delete("/api/products/{product_id}", status_code=204)
def api_delete_product(product_id: int, user: dict = ApiCanDeleteProducts):
    if not db.delete_product(product_id):
        return JSONResponse({"detail": "Không tìm thấy"}, status_code=404)
    return Response(status_code=204)


@router.post("/api/products/import")
async def api_import_products(
    user: dict = ApiCanEditProducts,
    file: Annotated[UploadFile | None, File()] = None,
):
    if file is None:
        return JSONResponse({"errors": {"file": "Thiếu file CSV (field 'file')."}}, status_code=422)
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return JSONResponse(
            {"errors": {"file": "Không đọc được file (cần encoding UTF-8)."}},
            status_code=422,
        )
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "name" not in reader.fieldnames:
        return JSONResponse(
            {"errors": {"file": "File trống hoặc sai header (thiếu cột 'name')."}},
            status_code=422,
        )
    imported = 0
    row_errors = []
    for i, row in enumerate(reader, start=2):
        data = {k: v for k, v in row.items() if k}
        errors = validate_product(data)
        if errors:
            msg = "; ".join(f"{k}: {v}" for k, v in errors.items())
            row_errors.append({"row": i, "error": msg})
            continue
        db.create_product(payload_from_input(data))
        imported += 1
    return {"imported": imported, "errors": row_errors}


@router.get("/api/analysis")
def api_analysis(user: dict = ApiCanViewProducts):
    items = db.list_products()
    by_label: dict[str, int] = {}
    for a in items:
        label = a["score"]["label"]
        by_label[label] = by_label.get(label, 0) + 1
    return {
        "total": len(items),
        "profitable": sum(1 for a in items if a["calc"]["profit"] > 0),
        "total_profit": round(sum(a["calc"]["profit"] for a in items)),
        "by_label": by_label,
    }


@router.post("/api/demo/seed")
def api_seed_demo(user: dict = ApiOwner):
    existing = {p.get("sku") for p in db.list_products() if p.get("is_demo")}
    created = 0
    for demo in _DEMO_PRODUCTS:
        if demo["sku"] in existing:
            continue
        db.create_product(demo)
        created += 1
    _audit(user, "demo_seed", f"created={created}")
    return {"created": created, "existing": len(existing)}


@router.delete("/api/demo")
def api_clear_demo(user: dict = ApiOwner):
    deleted = db.clear_demo()
    _audit(user, "demo_clear", f"deleted={deleted}")
    return {"deleted": deleted}


@router.get("/api/uni")
def api_uni_list(user: dict = ApiCanViewUni):
    all_lessons = lessons.list_lessons()
    learned = db.get_learned_lessons(user["id"])
    return {
        "lessons": [
            {"id": les["id"], "title": les["title"], "learned": les["id"] in learned}
            for les in all_lessons
        ],
        "total": len(all_lessons),
        "done": sum(1 for les in all_lessons if les["id"] in learned),
    }


@router.get("/api/uni/{lesson_id}")
def api_uni_detail(lesson_id: str, user: dict = ApiCanViewUni):
    lesson = lessons.get_lesson(lesson_id)
    if lesson is None:
        return JSONResponse({"detail": "Không tìm thấy bài học"}, status_code=404)
    learned = db.get_learned_lessons(user["id"])
    return {
        "id": lesson["id"],
        "title": lesson["title"],
        "body_html": lessons.render_markdown(lesson["body_md"]),
        "learned": lesson_id in learned,
    }


@router.post("/api/uni/{lesson_id}/learn")
async def api_uni_learn(lesson_id: str, request: Request, user: dict = ApiCanViewUni):
    if lessons.get_lesson(lesson_id) is None:
        return JSONResponse({"detail": "Không tìm thấy bài học"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    db.set_lesson_learned(user["id"], lesson_id, bool((body or {}).get("learned")))
    return {"ok": True}


@router.get("/api/accounts")
def api_accounts_list(user: dict = ApiOwner):
    def _safe(u: dict) -> dict:
        u = dict(u)
        u.pop("password_hash", None)
        u.pop("activation_code", None)
        return u

    return {"users": [_safe(u) for u in db.list_users()]}


# ------------------------------ gmv max shopee ----------------------------


def _gmv_actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


def _gmv_enrich(entry: dict) -> dict:
    enriched = dict(entry)
    enriched["calc"] = calc_gmv(enriched)
    return enriched


async def _gmv_json_body(request: Request):
    try:
        body = await request.json()
    except Exception:
        return None, JSONResponse(
            {"errors": {"body": "Body phải là JSON hợp lệ."}}, status_code=422
        )
    if not isinstance(body, dict):
        return None, JSONResponse(
            {"errors": {"body": "Body phải là một object JSON."}}, status_code=422
        )
    return body, None


def _fmt_money_vn(amount) -> str:
    """1234567 -> '1.234.567' (kiểu Việt Nam), khớp định dạng phía client."""
    return f"{int(round(amount)):,}".replace(",", ".")


@router.get("/gmv", response_class=HTMLResponse)
def page_gmv(
    request: Request,
    product_id: int | None = None,
    product: str | None = None,
    days: int | None = None,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
):
    user, redir = auth.page_guard_sidebar(request, "gmv")
    if redir:
        return redir
    _cl_safety_net(checklist.today_str())
    products = db.gmv_list_products()
    active = None
    if products:
        active = next((p for p in products if p["id"] == product_id), products[0])

    # --- biểu đồ + cảnh báo: validate chặt query, sai -> mặc định an toàn ---
    chart_days = days if days in (7, 14, 30) else 14
    chart_product_id = None
    if product and product != "all":
        try:
            candidate = int(product)
        except (TypeError, ValueError):
            candidate = None
        if candidate is not None and any(p["id"] == candidate for p in products):
            chart_product_id = candidate
    today = checklist.today_str()
    series = gmv_charts.build_series(chart_product_id, chart_days, today)
    chart_rows = [
        {
            "date": label,
            "gmv": series["gmv_vnd"][i],
            "cost": series["cost_vnd"][i],
            "roas": series["roas"][i],
            "gmv_fmt": (
                _fmt_money_vn(series["gmv_vnd"][i])
                if series["gmv_vnd"][i] is not None
                else "—"
            ),
            "cost_fmt": (
                _fmt_money_vn(series["cost_vnd"][i])
                if series["cost_vnd"][i] is not None
                else "—"
            ),
        }
        for i, label in enumerate(series["labels"])
    ]
    totals = gmv_charts.product_totals(chart_days, today)
    totals_max = max((t["gmv_vnd"] for t in totals), default=0)
    totals_view = [
        {
            **t,
            "gmv_fmt": _fmt_money_vn(t["gmv_vnd"]),
            "cost_fmt": _fmt_money_vn(t["cost_vnd"]),
            "bar_pct": round(t["gmv_vnd"] * 100 / totals_max, 1) if totals_max else 0,
        }
        for t in totals
    ]

    # --- dải so sánh theo khoảng (bộ chọn kiểu Shopee Ads: ?from&to,
    # mặc định 7 ngày qua; độc lập với ?days/?product của biểu đồ cũ) ---
    rng = rangeview.resolve_range(
        {"from": date_from, "to": date_to}, today
    )
    gmv_cur = gmv_charts.range_totals(rng["cur_start"], rng["cur_end"])
    gmv_prev = gmv_charts.range_totals(rng["prev_start"], rng["prev_end"])
    gmv_cmp = {
        "gmv_vnd": _per_metric(gmv_cur["gmv_vnd"], gmv_prev["gmv_vnd"]),
        "cost_vnd": _per_metric(gmv_cur["cost_vnd"], gmv_prev["cost_vnd"]),
        "roas": _per_metric(gmv_cur["roas"], gmv_prev["roas"]),
        "entries": gmv_cur["entries"],
        "has_data": gmv_cur["entries"] > 0,
    }
    # Sản phẩm đang xem (tab) phải giữ nguyên khi người dùng đổi khoảng.
    per_extra = f"&product_id={active['id']}" if active is not None else ""
    # Mã kết nối tiện ích Chrome: chỉ chủ shop thấy (tạo lần đầu khi cần).
    is_owner = bool(user.get("is_owner"))
    extension_token = db.extension_token_get_or_create() if is_owner else None

    return templates.TemplateResponse(
        "gmv.html",
        _ctx(
            request,
            user,
            products=products,
            active=active,
            is_owner=is_owner,
            extension_token=extension_token,
            can_edit=bool(user.get("can_add_edit_products")),
            can_delete=bool(user.get("can_delete_products")),
            chart_series=series,
            chart_rows=chart_rows,
            chart_has_data=any(v is not None for v in series["gmv_vnd"]),
            chart_days=chart_days,
            chart_product=chart_product_id,
            chart_totals=totals_view,
            gmv_alerts=gmv_charts.gmv_alerts(today),
            roas_warn=gmv_charts.ROAS_WARN,
            rng=rng,
            per_extra=per_extra,
            gmv_cmp=gmv_cmp,
        ),
    )


@router.get("/api/gmv/products")
def api_gmv_list_products(user: dict = ApiCanViewGmv):
    return {"products": db.gmv_list_products()}


@router.post("/api/gmv/products", status_code=201)
async def api_gmv_create_product(request: Request, user: dict = ApiCanEditGmv):
    body, err = await _gmv_json_body(request)
    if err:
        return err
    name = (body.get("name") or "").strip() if isinstance(body.get("name"), str) else ""
    if not name:
        return JSONResponse({"errors": {"name": "Tên sản phẩm không được trống."}}, status_code=422)
    try:
        pid = db.gmv_create_product(name)
    except sqlite3.IntegrityError:
        return JSONResponse({"detail": "Tên sản phẩm đã tồn tại."}, status_code=409)
    return db.gmv_get_product(pid)


@router.patch("/api/gmv/products/{product_id}")
async def api_gmv_rename_product(
    product_id: int, request: Request, user: dict = ApiCanEditGmv
):
    body, err = await _gmv_json_body(request)
    if err:
        return err
    name = (body.get("name") or "").strip() if isinstance(body.get("name"), str) else ""
    if not name:
        return JSONResponse({"errors": {"name": "Tên sản phẩm không được trống."}}, status_code=422)
    try:
        renamed = db.gmv_rename_product(product_id, name)
    except sqlite3.IntegrityError:
        return JSONResponse({"detail": "Tên sản phẩm đã tồn tại."}, status_code=409)
    if renamed is None:
        return JSONResponse({"detail": "Không tìm thấy sản phẩm"}, status_code=404)
    return renamed


@router.delete("/api/gmv/products/{product_id}", status_code=204)
def api_gmv_delete_product(product_id: int, user: dict = ApiCanDeleteGmv):
    if not db.gmv_delete_product(product_id):
        return JSONResponse({"detail": "Không tìm thấy sản phẩm"}, status_code=404)
    return Response(status_code=204)


@router.get("/api/gmv/products/{product_id}/entries")
def api_gmv_list_entries(product_id: int, user: dict = ApiCanViewGmv):
    product = db.gmv_get_product(product_id)
    if product is None:
        return JSONResponse({"detail": "Không tìm thấy sản phẩm"}, status_code=404)
    return {
        "product": product,
        "entries": [_gmv_enrich(e) for e in db.gmv_list_entries(product_id)],
        "last_updated": db.gmv_last_updated(product_id),
    }


@router.post("/api/gmv/products/{product_id}/entries")
async def api_gmv_upsert_entry(product_id: int, request: Request, user: dict = ApiCanEditGmv):
    if db.gmv_get_product(product_id) is None:
        return JSONResponse({"detail": "Không tìm thấy sản phẩm"}, status_code=404)
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = validate_gmv_entry(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    entry, created = db.gmv_upsert_entry(product_id, clean, _gmv_actor(user))
    return JSONResponse(_gmv_enrich(entry), status_code=201 if created else 200)


@router.put("/api/gmv/entries/{entry_id}")
async def api_gmv_update_entry(entry_id: int, request: Request, user: dict = ApiCanEditGmv):
    if db.gmv_get_entry(entry_id) is None:
        return JSONResponse({"detail": "Không tìm thấy dòng dữ liệu"}, status_code=404)
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = validate_gmv_entry(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    try:
        updated = db.gmv_update_entry(entry_id, clean, _gmv_actor(user))
    except sqlite3.IntegrityError:
        return JSONResponse({"detail": "Ngày này đã có dòng dữ liệu."}, status_code=409)
    return _gmv_enrich(updated)


@router.delete("/api/gmv/entries/{entry_id}", status_code=204)
def api_gmv_delete_entry(entry_id: int, user: dict = ApiCanDeleteGmv):
    if not db.gmv_delete_entry(entry_id):
        return JSONResponse({"detail": "Không tìm thấy dòng dữ liệu"}, status_code=404)
    return Response(status_code=204)


@router.post("/api/gmv/extension-token/regenerate")
def api_gmv_extension_token_regenerate(user: dict = ApiOwner):
    """Chủ shop tạo mã kết nối tiện ích mới — mã cũ hết hiệu lực ngay."""
    token = db.extension_token_regenerate()
    _audit(user, "extension_token_regenerate", "Mã cũ đã hết hiệu lực")
    return {"token": token}


# Đầu nhận số từ tiện ích Chrome (Shopee Ads GMV Max -> trang GMV Max).
# Xác thực bằng mã kết nối (header X-Apyko-Token), không dùng session.
# Trùng xử lý như nạp file: sản phẩm khớp theo tên đã chuẩn hóa (gộp
# khoảng trắng, không phân biệt hoa/thường); trùng sản phẩm + ngày đã có
# trong DB thì cập nhật dòng cũ; trùng trong cùng một lô gửi thì dòng
# CUỐI thắng, dòng trước bị bỏ qua (khớp _mark_duplicates của nạp file).
_EXTENSION_IMPORT_MAX_ROWS = 5000
_EXTENSION_AUDIT_MAX_PRODUCT_NAMES = 50


@router.post("/api/import/gmv")
async def api_import_gmv(request: Request):
    if not db.extension_token_valid(request.headers.get("x-apyko-token")):
        return JSONResponse(
            {"detail": "Mã kết nối không đúng hoặc chưa có mã. "
                       "Lấy mã ở thẻ 'Kết nối tiện ích Chrome' trên trang GMV Max."},
            status_code=401,
        )
    body, err = await _gmv_json_body(request)
    if err:
        return err
    rows = body.get("rows")
    if not isinstance(rows, list):
        return JSONResponse(
            {"detail": "Body phải có 'rows' là một danh sách dòng số liệu."},
            status_code=422,
        )
    if len(rows) > _EXTENSION_IMPORT_MAX_ROWS:
        return JSONResponse(
            {"detail": f"Một lần gửi tối đa {_EXTENSION_IMPORT_MAX_ROWS} dòng."},
            status_code=422,
        )

    errors: list = []
    n_skipped = 0
    # Kiểm chứng từng dòng; dòng lỗi bỏ qua, không làm hỏng cả lô.
    valid: dict = {}  # (tên chuẩn hóa, ngày) -> (số thứ tự, tên, clean, có action_note)
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            n_skipped += 1
            errors.append({"row": i, "errors": ["Dòng phải là một object JSON."]})
            continue
        name = row.get("product_name")
        name = " ".join(name.split()) if isinstance(name, str) else ""
        row_errors: list = []
        if not name:
            row_errors.append("Thiếu tên sản phẩm (product_name).")
        elif len(name) > 200:
            row_errors.append("Tên sản phẩm quá dài (tối đa 200 ký tự).")
        clean, verr = validate_gmv_entry(row)
        row_errors.extend(f"{k}: {v}" for k, v in verr.items())
        if row_errors:
            n_skipped += 1
            errors.append({"row": i, "product_name": name, "errors": row_errors})
            continue
        key = (_norm_product_name(name), clean["date"], clean.get("end_date"))
        if key in valid:
            prev_row = valid[key][0]
            n_skipped += 1
            errors.append({
                "row": prev_row,
                "product_name": name,
                "errors": [f"Trùng sản phẩm + ngày với dòng {i} trong cùng lô "
                           "— chỉ dòng cuối được ghi."],
            })
        valid[key] = (i, name, clean, "action_note" in row)

    products = {_norm_product_name(p["name"]): p for p in db.gmv_list_products()}
    created_products: list[str] = []
    n_created = n_updated = 0
    for _i, name, clean, has_note in sorted(valid.values(), key=lambda v: v[0]):
        key = _norm_product_name(name)
        product = products.get(key)
        if product is None:
            try:
                pid = db.gmv_create_product(name)
                product = db.gmv_get_product(pid)
                created_products.append(product["name"])
            except sqlite3.IntegrityError:
                product = next(
                    (p for p in db.gmv_list_products()
                     if _norm_product_name(p["name"]) == key),
                    None,
                )
                if product is None:
                    n_skipped += 1
                    errors.append({"row": _i, "product_name": name,
                                   "errors": ["Không tạo được sản phẩm."]})
                    continue
            products[key] = product
        existing = None
        if not clean.get("end_date"):
            existing = db.gmv_get_entry_by_product_date(product["id"], clean["date"])
        if existing is not None and (existing.get("source") or "manual") != "extension":
            same_numbers = all(
                abs(float(existing.get(field) or 0) - float(clean.get(field) or 0)) <= 0.005
                for field in ("views", "clicks", "conversions", "revenue_vnd", "ad_cost")
            )
            if same_numbers:
                n_skipped += 1
                continue
            n_skipped += 1
            errors.append({
                "row": _i,
                "product_name": name,
                "errors": [
                    "Ngày này đã có số nhập tay/nạp file khác số tiện ích gửi lên "
                    "— không ghi đè. Hãy đối chiếu trong GMV Max."
                ],
            })
            continue
        if not has_note and existing is not None:
            # Tiện ích không gửi ghi chú thì giữ nguyên ghi chú đã có.
            clean = {**clean, "action_note": existing.get("action_note") or ""}
        _entry, created = db.gmv_upsert_entry(
            product["id"], clean, "Tiện ích Chrome", source="extension"
        )
        if created:
            n_created += 1
        else:
            n_updated += 1

    errors.sort(key=lambda e: e["row"])
    detail = f"{len(rows)} dòng gửi lên"
    if created_products:
        shown_products = created_products[:_EXTENSION_AUDIT_MAX_PRODUCT_NAMES]
        detail += (
            f"; tạo mới {len(created_products)} sản phẩm: "
            + ", ".join(shown_products)
        )
        remaining_products = len(created_products) - len(shown_products)
        if remaining_products:
            detail += f", và {remaining_products} sản phẩm nữa"
    db.import_audit_log_add(
        "tiện ích Chrome", "gmv", n_created, n_updated, n_skipped, detail
    )
    return {
        "created": n_created,
        "updated": n_updated,
        "skipped": n_skipped,
        "errors": errors,
        "created_products": created_products,
    }


# Đầu nhận thêm từ tiện ích Chrome: đơn chờ gửi, phí từng đơn, Báo cáo
# ngày. Cùng mã kết nối X-Apyko-Token như GMV, chỉ ghi DB local, audit log
# từng lần gửi, gửi lại idempotent theo quy tắc từng nguồn.


def _extension_auth_error(request: Request):
    if db.extension_token_valid(request.headers.get("x-apyko-token")):
        return None
    return JSONResponse(
        {"detail": "Mã kết nối không đúng hoặc chưa có mã. "
                   "Lấy mã ở thẻ 'Kết nối tiện ích Chrome' trên trang GMV Max."},
        status_code=401,
    )


async def _extension_rows_body(request: Request):
    body, err = await _gmv_json_body(request)
    if err:
        return None, err
    rows = body.get("rows")
    if not isinstance(rows, list):
        return None, JSONResponse(
            {"detail": "Body phải có 'rows' là một danh sách dòng số liệu."},
            status_code=422,
        )
    if len(rows) > extension_import.MAX_ROWS:
        return None, JSONResponse(
            {"detail": f"Một lần gửi tối đa {extension_import.MAX_ROWS} dòng."},
            status_code=422,
        )
    return body, None


@router.post("/api/import/pending-orders")
async def api_import_pending_orders(request: Request):
    """Snapshot đơn chờ gửi mới nhất theo shop; gửi lại thay ảnh chụp cũ."""
    err = _extension_auth_error(request)
    if err:
        return err
    body, err = await _extension_rows_body(request)
    if err:
        return err
    shop, shop_error = extension_import.validate_shop(body.get("shop"))
    captured_at = extension_import.parse_timestamp(body.get("captured_at"))
    if shop_error or captured_at is None:
        return JSONResponse(
            {"detail": shop_error or "Thiếu thời điểm ghi số (captured_at) hợp lệ."},
            status_code=422,
        )
    lines, errors, warnings, duplicates = extension_import.validate_pending_rows(
        body["rows"]
    )
    existing_pending = db.pending_snapshot_latest(shop)
    if (
        not lines
        and existing_pending
        and existing_pending.get("lines")
        and body.get("confirm_empty") is not True
    ):
        return JSONResponse(
            {
                "detail": "Ảnh chụp mới đang trống nhưng app đang có đơn chờ gửi. "
                          "Hãy mở lại tab Chờ lấy hàng, chờ danh sách hiện rồi gửi lại; "
                          "chỉ xác nhận trống khi shop thật sự không còn đơn chờ."
            },
            status_code=409,
        )
    summary = db.pending_snapshot_replace(shop, captured_at, lines)
    if summary.get("stale_skipped"):
        return JSONResponse(
            {
                **summary,
                "detail": "Số đơn chờ gửi lên cũ hơn số app đang có nên không ghi đè. "
                          "Hãy lấy lại số mới trên Shopee rồi gửi lại.",
                "skipped": len(errors) + duplicates,
                "duplicates": duplicates,
                "errors": errors,
                "warnings": warnings,
            },
            status_code=409,
        )
    db.import_audit_log_add(
        "tiện ích Chrome", "pending_orders", summary["lines"], 0,
        len(errors) + duplicates,
        f"shop {shop}; {summary['orders']} đơn, {summary['pairs']} đôi; "
        f"{len(warnings)} dòng thiếu SKU/màu/size",
    )
    return {
        **summary,
        "skipped": len(errors) + duplicates,
        "duplicates": duplicates,
        "errors": errors,
        "warnings": warnings,
    }


@router.post("/api/import/order-fees")
async def api_import_order_fees(request: Request):
    """Phí từng đơn đã thanh toán; cập nhật theo (shop, mã đơn)."""
    err = _extension_auth_error(request)
    if err:
        return err
    body, err = await _extension_rows_body(request)
    if err:
        return err
    shop, shop_error = extension_import.validate_shop(body.get("shop"))
    extracted_at = extension_import.parse_timestamp(body.get("extracted_at"))
    if shop_error or extracted_at is None:
        return JSONResponse(
            {"detail": shop_error or "Thiếu thời điểm lấy phí (extracted_at) hợp lệ."},
            status_code=422,
        )
    records, errors, duplicates = extension_import.validate_fee_rows(body["rows"])
    created, updated, stale_skipped = db.order_fees_upsert_many(
        shop, records, extracted_at
    )
    db.import_audit_log_add(
        "tiện ích Chrome", "order_fees", created, updated,
        len(errors) + duplicates,
        f"shop {shop}; {len(records)} đơn có bản ghi phí",
    )
    return {
        "shop": shop,
        "created": created,
        "updated": updated,
        "skipped": len(errors) + duplicates + stale_skipped,
        "duplicates": duplicates,
        "stale_skipped": stale_skipped,
        "errors": errors,
    }


@router.post("/api/import/daily")
async def api_import_daily(request: Request):
    """Báo cáo ngày từ tiện ích.

    Quy tắc nguồn: tiện ích tạo mới hoặc cập nhật dòng do chính tiện ích
    ghi; dòng nhập tay/nạp file có số khác -> xung đột, bỏ qua và báo rõ,
    không ghi đè lặng lẽ. Gửi lại số giống hệt -> không đổi, tính skipped.
    """
    err = _extension_auth_error(request)
    if err:
        return err
    body, err = await _extension_rows_body(request)
    if err:
        return err
    created = updated = skipped = 0
    errors: list = []
    conflicts: list = []
    seen_dates: dict = {}
    for i, row in enumerate(body["rows"], start=1):
        if not isinstance(row, dict):
            skipped += 1
            errors.append({"row": i, "errors": ["Dòng phải là một object JSON."]})
            continue
        clean, verr = validate_daily_report(row)
        if verr:
            skipped += 1
            errors.append({
                "row": i,
                "date": str(row.get("date") or ""),
                "errors": [f"{k}: {v}" for k, v in verr.items()],
            })
            continue
        if clean["date"] in seen_dates:
            skipped += 1
            errors.append({
                "row": seen_dates[clean["date"]][0],
                "date": clean["date"],
                "errors": [f"Trùng ngày với dòng {i} trong cùng lô — chỉ dòng cuối được xét."],
            })
        # Dòng trùng trong lô: chỉ xét dòng cuối, xử lý sau vòng lặp này.
        seen_dates[clean["date"]] = (i, clean)
    for i, clean in sorted(seen_dates.values(), key=lambda v: v[0]):
        existing = db.daily_get(clean["date"])
        if extension_import.daily_conflict(existing, clean):
            skipped += 1
            conflicts.append({
                "row": i,
                "date": clean["date"],
                "source": (existing or {}).get("source") or "manual",
                "errors": [
                    "Ngày này đã có số nhập tay/nạp file khác số tiện ích "
                    "gửi lên — không ghi đè. Hãy đối chiếu trong Báo cáo ngày."
                ],
            })
            continue
        if existing is not None and not extension_import.daily_conflict(existing, clean) \
                and (existing.get("source") or "manual") != "extension":
            # Số giống hệt số nhập tay: giữ nguyên nguồn, không đổi gì.
            skipped += 1
            continue
        _entry, was_created = db.daily_upsert(
            clean, "Tiện ích Chrome", source="extension"
        )
        if was_created:
            created += 1
        else:
            updated += 1
    db.import_audit_log_add(
        "tiện ích Chrome", "daily", created, updated, skipped,
        f"{len(body['rows'])} dòng gửi lên; {len(conflicts)} xung đột nguồn",
    )
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "conflicts": conflicts,
    }


# ------------------------------ báo cáo ngày ------------------------------


def _per_metric(cur, prev) -> dict:
    """Chỉ số kèm delta % so với kỳ trước (delta qua app.periods)."""
    return {"cur": cur, "prev": prev, "delta_pct": periods.delta_pct(cur, prev)}


def _daily_actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


def _daily_enrich(entry: dict) -> dict:
    enriched = dict(entry)
    enriched["calc"] = calc_daily(enriched)
    return enriched


@router.get("/bao-cao", response_class=HTMLResponse)
def page_daily(
    request: Request,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
):
    user, redir = auth.page_guard_sidebar(request, "daily")
    if redir:
        return redir
    # Bộ chọn khoảng kiểu Shopee Ads: mặc định 30 ngày qua cho trang này.
    rng = rangeview.resolve_range(
        {"from": date_from, "to": date_to},
        checklist.today_str(),
        default="last30",
    )
    all_reports = db.daily_list()
    scoped = [
        r
        for r in all_reports
        if rng["cur_start"] <= r["date"] <= rng["cur_end"]
    ]
    cur_tot = period_totals(all_reports, rng["cur_start"], rng["cur_end"])
    prev_tot = period_totals(all_reports, rng["prev_start"], rng["prev_end"])
    daily_cmp = {
        "revenue": _per_metric(cur_tot["revenue"], prev_tot["revenue"]),
        "ads_cost": _per_metric(cur_tot["ads_cost"], prev_tot["ads_cost"]),
        "roas": _per_metric(cur_tot["roas"], prev_tot["roas"]),
        "count": cur_tot["count"],
        "has_data": cur_tot["count"] > 0,
    }
    return templates.TemplateResponse(
        "daily.html",
        _ctx(
            request,
            user,
            reports=[_daily_enrich(r) for r in scoped],
            can_edit=bool(user.get("can_add_edit_products")),
            can_delete=bool(user.get("can_delete_products")),
            rng=rng,
            daily_cmp=daily_cmp,
        ),
    )


@router.get("/api/daily")
def api_daily_list(user: dict = ApiCanViewDaily):
    return {"reports": [_daily_enrich(r) for r in db.daily_list()]}


@router.get("/api/daily/{report_date}")
def api_daily_get(report_date: str, user: dict = ApiCanViewDaily):
    entry = db.daily_get(report_date)
    if entry is None:
        return JSONResponse({"detail": "Không tìm thấy báo cáo ngày này"}, status_code=404)
    return _daily_enrich(entry)


@router.post("/api/daily")
async def api_daily_upsert(request: Request, user: dict = ApiCanEditDaily):
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = validate_daily_report(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    entry, created = db.daily_upsert(clean, _daily_actor(user))
    return JSONResponse(_daily_enrich(entry), status_code=201 if created else 200)


@router.put("/api/daily/{report_date}")
async def api_daily_update(report_date: str, request: Request, user: dict = ApiCanEditDaily):
    if db.daily_get(report_date) is None:
        return JSONResponse({"detail": "Không tìm thấy báo cáo ngày này"}, status_code=404)
    body, err = await _gmv_json_body(request)
    if err:
        return err
    body = dict(body)
    if isinstance(body.get("date"), str) and body["date"].strip() != report_date:
        return JSONResponse(
            {"errors": {"date": "Ngày trong body phải trùng với ngày trên URL."}},
            status_code=422,
        )
    body["date"] = report_date
    clean, errors = validate_daily_report(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    entry, _ = db.daily_upsert(clean, _daily_actor(user))
    return _daily_enrich(entry)


@router.delete("/api/daily/{report_date}", status_code=204)
def api_daily_delete(report_date: str, user: dict = ApiCanDeleteDaily):
    if not db.daily_delete(report_date):
        return JSONResponse({"detail": "Không tìm thấy báo cáo ngày này"}, status_code=404)
    return Response(status_code=204)


# --------------------- nạp dữ liệu từ Excel/CSV ---------------------------
# Kỷ luật: tải lên -> XEM TRƯỚC (chưa ghi gì) -> user bấm xác nhận mới ghi.
# Kết quả xem trước giữ trong RAM (stash) theo token ngẫu nhiên + user id,
# hết hạn 15 phút, dùng 1 lần — cùng pattern cache in-process của app/ceo.py.

_IMPORT_STASH_TTL = 15 * 60
_import_stash: dict = {}
_import_stash_lock = threading.Lock()


def _stash_put(user_id: int, payload: dict) -> str:
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _import_stash_lock:
        for key in [k for k, v in _import_stash.items() if v["expires"] <= now]:
            del _import_stash[key]
        _import_stash[token] = {
            **payload,
            "user_id": user_id,
            "expires": now + _IMPORT_STASH_TTL,
        }
    return token


def _stash_get(token: str, user_id: int, kind: str) -> dict | None:
    now = time.monotonic()
    with _import_stash_lock:
        item = _import_stash.get(token or "")
        if (
            item is None
            or item["expires"] <= now
            or item["user_id"] != user_id
            or item["kind"] != kind
        ):
            return None
        return item


def _stash_pop(token: str) -> None:
    with _import_stash_lock:
        _import_stash.pop(token or "", None)


def _norm_product_name(name: str) -> str:
    return " ".join((name or "").split()).lower()


def _import_error_page(request, user, message: str, back_url: str, status: int = 422):
    return templates.TemplateResponse(
        "import_preview.html",
        _ctx(request, user, kind="", fatal_error=message, back_url=back_url),
        status_code=status,
    )


def _import_summary(mapped: list) -> dict:
    return {
        "total": len(mapped),
        "ok": sum(1 for m in mapped if m["status"] == "ok"),
        "error": sum(1 for m in mapped if m["status"] == "error"),
        "dup": sum(1 for m in mapped if m["status"] == "dup"),
    }


@router.post("/gmv/import", response_class=HTMLResponse)
async def page_gmv_import(
    request: Request,
    file: Annotated[UploadFile | None, File()] = None,
    create_products: Annotated[str | None, Form()] = None,
):
    user, redir = auth.page_guard_module(request, "gmv", "edit")
    if redir:
        return redir
    if file is None or not file.filename:
        return _import_error_page(request, user, "Chưa chọn file để nạp.", "/gmv")
    raw = await file.read()
    try:
        headers, rows = importer.read_table(raw, file.filename)
        mapped = importer.map_gmv_rows(headers, rows)
    except ValueError as e:
        return _import_error_page(request, user, str(e), "/gmv")
    want_create = create_products is not None
    existing = {_norm_product_name(p["name"]) for p in db.gmv_list_products()}
    new_products: list[str] = []
    for item in mapped:
        if item["status"] != "ok":
            continue
        key = _norm_product_name(item["product_name"])
        if key in existing:
            item["match"] = "existing"
        elif want_create:
            item["match"] = "new"
            if item["product_name"] not in new_products:
                new_products.append(item["product_name"])
        else:
            item["match"] = "missing"
            item["warnings"].append(
                "Sản phẩm chưa có trong hệ thống và chưa bật tạo mới — dòng này sẽ bị bỏ qua."
            )
    token = _stash_put(
        user["id"],
        {
            "kind": "gmv",
            "filename": file.filename,
            "create_products": want_create,
            "rows": mapped,
        },
    )
    return templates.TemplateResponse(
        "import_preview.html",
        _ctx(
            request,
            user,
            kind="gmv",
            filename=file.filename,
            rows=mapped,
            summary=_import_summary(mapped),
            new_products=new_products,
            unknown_columns=importer.unmatched_headers(headers, "gmv"),
            token=token,
            back_url="/gmv",
            confirm_url="/gmv/import/confirm",
            cancel_url="/gmv/import/cancel",
        ),
    )


@router.post("/gmv/import/confirm", response_class=HTMLResponse)
async def page_gmv_import_confirm(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_module(request, "gmv", "edit")
    if redir:
        return redir
    stash = _stash_get(token, user["id"], "gmv")
    if stash is None:
        return _import_error_page(
            request,
            user,
            "Phiên xem trước đã hết hạn hoặc không hợp lệ — chưa ghi gì cả. Hãy nạp lại file.",
            "/gmv",
            status=400,
        )
    _stash_pop(token)
    products = {_norm_product_name(p["name"]): p for p in db.gmv_list_products()}
    actor = _gmv_actor(user)
    created_products: list[str] = []
    n_created = n_updated = n_skipped = 0
    for item in stash["rows"]:
        if item["status"] != "ok":
            n_skipped += 1
            continue
        key = _norm_product_name(item["product_name"])
        product = products.get(key)
        if product is None:
            if not stash["create_products"]:
                n_skipped += 1
                continue
            try:
                pid = db.gmv_create_product(item["product_name"])
                product = db.gmv_get_product(pid)
                created_products.append(product["name"])
            except sqlite3.IntegrityError:
                product = next(
                    (
                        p
                        for p in db.gmv_list_products()
                        if _norm_product_name(p["name"]) == key
                    ),
                    None,
                )
                if product is None:
                    n_skipped += 1
                    continue
            products[key] = product
        _entry, created = db.gmv_upsert_entry(product["id"], item["data"], actor, source="file")
        if created:
            n_created += 1
        else:
            n_updated += 1
    return templates.TemplateResponse(
        "import_result.html",
        _ctx(
            request,
            user,
            kind="gmv",
            filename=stash["filename"],
            n_created=n_created,
            n_updated=n_updated,
            n_skipped=n_skipped,
            created_products=created_products,
            back_url="/gmv",
            back_label="🚀 Về GMV Max",
        ),
    )


@router.post("/gmv/import/cancel")
async def page_gmv_import_cancel(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_module(request, "gmv", "edit")
    if redir:
        return redir
    _stash_pop(token)
    return RedirectResponse(url="/gmv", status_code=303)


@router.post("/bao-cao/import", response_class=HTMLResponse)
async def page_daily_import(
    request: Request, file: Annotated[UploadFile | None, File()] = None
):
    user, redir = auth.page_guard_module(request, "daily", "edit")
    if redir:
        return redir
    if file is None or not file.filename:
        return _import_error_page(request, user, "Chưa chọn file để nạp.", "/bao-cao")
    raw = await file.read()
    try:
        headers, rows = importer.read_table(raw, file.filename)
        mapped = importer.map_daily_rows(headers, rows)
    except ValueError as e:
        return _import_error_page(request, user, str(e), "/bao-cao")
    for item in mapped:
        if item["status"] in ("ok", "dup"):
            item["total_rev"] = calc_daily(item["data"])["total_rev"]
    token = _stash_put(
        user["id"],
        {"kind": "daily", "filename": file.filename, "rows": mapped},
    )
    return templates.TemplateResponse(
        "import_preview.html",
        _ctx(
            request,
            user,
            kind="daily",
            filename=file.filename,
            rows=mapped,
            summary=_import_summary(mapped),
            new_products=[],
            unknown_columns=importer.unmatched_headers(headers, "daily"),
            token=token,
            back_url="/bao-cao",
            confirm_url="/bao-cao/import/confirm",
            cancel_url="/bao-cao/import/cancel",
        ),
    )


@router.post("/bao-cao/import/confirm", response_class=HTMLResponse)
async def page_daily_import_confirm(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_module(request, "daily", "edit")
    if redir:
        return redir
    stash = _stash_get(token, user["id"], "daily")
    if stash is None:
        return _import_error_page(
            request,
            user,
            "Phiên xem trước đã hết hạn hoặc không hợp lệ — chưa ghi gì cả. Hãy nạp lại file.",
            "/bao-cao",
            status=400,
        )
    _stash_pop(token)
    actor = _daily_actor(user)
    n_created = n_updated = n_skipped = 0
    for item in stash["rows"]:
        if item["status"] != "ok":
            n_skipped += 1
            continue
        _entry, created = db.daily_upsert(item["data"], actor, source="file")
        if created:
            n_created += 1
        else:
            n_updated += 1
    return templates.TemplateResponse(
        "import_result.html",
        _ctx(
            request,
            user,
            kind="daily",
            filename=stash["filename"],
            n_created=n_created,
            n_updated=n_updated,
            n_skipped=n_skipped,
            created_products=[],
            back_url="/bao-cao",
            back_label="📊 Về Báo cáo ngày",
        ),
    )


@router.post("/bao-cao/import/cancel")
async def page_daily_import_cancel(
    request: Request, token: Annotated[str, Form()] = ""
):
    user, redir = auth.page_guard_module(request, "daily", "edit")
    if redir:
        return redir
    _stash_pop(token)
    return RedirectResponse(url="/bao-cao", status_code=303)


_DAILY_SAMPLE_HEADERS = [
    "Ngày",
    "Doanh thu sản phẩm",
    "Live",
    "Video",
    "Aff link",
    "Affiliate",
    "GMV quảng cáo",
    "Chi phí ads",
    "AOV",
    "Tỷ lệ chuyển đổi",
    "Ghi chú",
]


@router.get("/bao-cao/file-mau.csv")
def page_daily_sample_csv(request: Request):
    """File mẫu CSV cho nạp Báo cáo ngày (header + 1 dòng ví dụ)."""
    user, redir = auth.page_guard_module(request, "daily", "edit")
    if redir:
        return redir
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_DAILY_SAMPLE_HEADERS)
    writer.writerow(
        [
            "2026-10-19",
            5000000,
            1200000,
            800000,
            0,
            300000,
            2000000,
            500000,
            150000,
            "2.5",
            "DÒNG VÍ DỤ — xóa dòng này trước khi nạp file thật",
        ]
    )
    content = "\ufeff" + buf.getvalue()
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="apyko-bao-cao-mau.csv"'
        },
    )


# ------------------------------ daily checklist ---------------------------


def _cl_is_admin(user: dict) -> bool:
    return bool(user.get("is_owner") or user.get("can_checklist_admin"))


def _cl_is_leader(user: dict) -> bool:
    return bool(_cl_is_admin(user) or user.get("can_checklist_leader"))


def _cl_can_touch(user: dict, item: dict) -> bool:
    """Được sửa việc: leader/admin/owner hoặc chính nhân viên được giao."""
    if _cl_is_leader(user):
        return True
    return sidebar.has_grant(user, "checklist") and item.get("assignee_id") == user.get("id")


def _cl_valid_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


# Lưới an toàn là DỰ PHÒNG (scheduler nền đã tick mỗi 60s làm cùng việc,
# idempotent) nên throttle theo tiến trình: tối đa 1 lần / 60 giây cho mọi
# trang, tránh trả hàng chục câu query mỗi lần người dùng mở trang.
_SAFETY_NET_INTERVAL = 60  # giây
_safety_net_last_run = 0.0
_safety_net_lock = threading.Lock()


def _cl_safety_net(date_str: str) -> None:
    """Lưới an toàn khi mở trang: tạo việc + gửi nhắc (idempotent).

    Bị throttle 60 giây/toàn tiến trình — nhắc hạn chậm tối đa ~60 giây so
    với không throttle, đổi lại mở trang checklist/thông báo nhẹ đi rõ rệt.
    """
    global _safety_net_last_run
    now = time.monotonic()
    with _safety_net_lock:
        if now - _safety_net_last_run < _SAFETY_NET_INTERVAL:
            return
        _safety_net_last_run = now
    try:
        checklist.seed_defaults()
        checklist.generate_for_date(date_str)
        checklist.process_reminders(checklist.now_vn())
    except Exception:
        log.exception("Lỗi lưới an toàn Daily Checklist")
    # Cảnh báo GMV luôn tính theo ngày thật hôm nay (không theo ngày đang
    # xem ở trang checklist); dedupe theo ngày nên mở trang nào cũng an toàn.
    try:
        gmv_charts.sync_gmv_alert_notifications(checklist.today_str())
    except Exception:
        log.exception("Lỗi lưới an toàn cảnh báo GMV")


def _cl_enrich(item: dict, now, settings, users_map: dict, shops_map: dict) -> dict:
    enriched = dict(item)
    enriched["state"] = checklist.display_state(item, now, settings["due_soon_min"])
    assignee = users_map.get(item.get("assignee_id"))
    enriched["assignee_name"] = (
        (assignee.get("display_name") or assignee.get("username")) if assignee else ""
    )
    shop = shops_map.get(item.get("shop_id"))
    enriched["shop_name"] = shop["name"] if shop else ""
    return enriched


async def _cl_json_body(request: Request, required: bool = True):
    """Body JSON: required=True như module khác; False cho phép body trống."""
    try:
        body = await request.json()
    except Exception:
        if not required:
            return {}, None
        return None, JSONResponse(
            {"errors": {"body": "Body phải là JSON hợp lệ."}}, status_code=422
        )
    if not isinstance(body, dict):
        if not required:
            return {}, None
        return None, JSONResponse(
            {"errors": {"body": "Body phải là một object JSON."}}, status_code=422
        )
    return body, None


@router.get("/checklist", response_class=HTMLResponse)
def page_checklist(
    request: Request,
    date: str | None = None,
    assignee: int | None = None,
    shop: int | None = None,
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not sidebar.has_grant(user, "checklist"):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền này.")
    today = checklist.today_str()
    date_str = _cl_valid_date(date) or today
    _cl_safety_net(date_str)
    leader = _cl_is_leader(user)
    eff_assignee = assignee if leader else user["id"]
    items = db.cl_item_list(date_str, assignee_id=eff_assignee, shop_id=shop)
    settings = checklist.get_settings()
    now = checklist.now_vn()
    # Query 1 lần rồi dùng chung cho map hiển thị + dropdown trong template.
    users_list = db.list_users()
    shops_list = db.shop_list()
    users_map = {u["id"]: u for u in users_list}
    shops_map = {s["id"]: s for s in shops_list}
    enriched = [_cl_enrich(it, now, settings, users_map, shops_map) for it in items]
    groups = []
    for it in enriched:
        if groups and groups[-1]["name"] == it["group_name"]:
            groups[-1]["items"].append(it)
        else:
            groups.append({"name": it["group_name"] or "Khác", "items": [it]})
    return templates.TemplateResponse(
        "checklist.html",
        _ctx(
            request,
            user,
            date=date_str,
            today=today,
            groups=groups,
            is_leader=leader,
            is_admin=_cl_is_admin(user),
            users=users_list if leader else [],
            shops=shops_list,
            f_assignee=assignee,
            f_shop=shop,
        ),
    )


@router.get("/checklist/board", response_class=HTMLResponse)
def page_checklist_board(
    request: Request,
    date: str | None = None,
    assignee: int | None = None,
    shop: int | None = None,
    period: str | None = None,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    date_str = _cl_valid_date(date) or checklist.today_str()
    _cl_safety_net(date_str)
    # Kỳ tính quanh "ngày neo" (param date như cũ); mặc định day = đúng
    # ngày đang chọn như trước. Kỳ dài bị chặn 31 ngày (periods.cap_period)
    # vì tổng hợp phải cộng dồn board_stats từng ngày.
    per_info = periods.resolve_period(
        {"period": period, "from": date_from, "to": date_to}, date_str
    )
    per_info = periods.cap_period(per_info, max_days=31)
    users_list = db.list_users()  # 1 lần: board stats dùng lại + dropdown lọc
    now = checklist.now_vn()
    stats = checklist.board_range_stats(
        per_info["cur_start"],
        per_info["cur_end"],
        assignee_id=assignee,
        shop_id=shop,
        now=now,
        users=users_list,
    )
    prev_stats = checklist.board_range_stats(
        per_info["prev_start"],
        per_info["prev_end"],
        assignee_id=assignee,
        shop_id=shop,
        now=now,
        users=users_list,
    )
    # Delta % hoàn thành tính bằng ĐIỂM % (hiệu 2 tỷ lệ), chỉ khi cả 2 kỳ
    # đều có việc thực tế (total - cancelled > 0).
    pct_delta = None
    cur_tasks = stats["total"] - stats["cancelled"]
    prev_tasks = prev_stats["total"] - prev_stats["cancelled"]
    if cur_tasks > 0 and prev_tasks > 0:
        pct_delta = round(stats["pct"] - prev_stats["pct"], 1)
    # Giữ bộ lọc ngày neo / nhân viên / shop khi chuyển kỳ.
    per_extra = f"&date={date_str}"
    per_hidden = [("date", date_str)]
    if assignee is not None:
        per_extra += f"&assignee={assignee}"
        per_hidden.append(("assignee", str(assignee)))
    if shop is not None:
        per_extra += f"&shop={shop}"
        per_hidden.append(("shop", str(shop)))
    return templates.TemplateResponse(
        "checklist_board.html",
        _ctx(
            request,
            user,
            stats=stats,
            date=date_str,
            users=users_list,
            shops=db.shop_list(),
            f_assignee=assignee,
            f_shop=shop,
            per_info=per_info,
            per_extra=per_extra,
            per_hidden=per_hidden,
            pct_delta=pct_delta,
            prev_pct=prev_stats["pct"],
        ),
    )


@router.get("/checklist/admin", response_class=HTMLResponse)
def page_checklist_admin(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_admin(user):
        raise HTTPException(status_code=403, detail="Chỉ Quản trị checklist được xem.")
    raw = dict(checklist.DEFAULT_SETTINGS)
    raw.update(db.cl_setting_get_all())
    return templates.TemplateResponse(
        "checklist_admin.html",
        _ctx(
            request,
            user,
            templates=db.cl_template_list(),
            shops=db.shop_list(),
            users=db.list_users(),
            settings=raw,
        ),
    )


@router.get("/thong-bao", response_class=HTMLResponse)
def page_notifications(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not sidebar.has_grant(user, "notifications"):
        raise HTTPException(status_code=403, detail="Tài khoản không có quyền này.")
    _cl_safety_net(checklist.today_str())
    notifs = db.notif_list(user["id"])
    unread = db.notif_unread_count(user["id"])
    return templates.TemplateResponse(
        "notifications.html",
        # unread_notifications=unread: _ctx khỏi COUNT thêm 1 lần nữa.
        _ctx(request, user, notifications=notifs, unread=unread, unread_notifications=unread),
    )


@router.post("/api/checklist/generate")
async def api_checklist_generate(request: Request, user: dict = ApiUser):
    if not _cl_is_leader(user):
        return JSONResponse({"detail": "Chỉ Leader/Quản trị được tạo checklist."}, status_code=403)
    body, err = await _cl_json_body(request)
    if err:
        return err
    date_str = _cl_valid_date(body.get("date")) or checklist.today_str()
    created = checklist.generate_for_date(date_str)
    return {"date": date_str, "created": created}


@router.post("/api/checklist/items/{item_id}/complete")
async def api_checklist_complete(item_id: int, request: Request, user: dict = ApiUser):
    item = db.cl_item_get(item_id)
    if item is None:
        return JSONResponse({"detail": "Không tìm thấy công việc."}, status_code=404)
    if not _cl_can_touch(user, item):
        return JSONResponse({"detail": "Bạn không được xử lý công việc này."}, status_code=403)
    body, err = await _cl_json_body(request, required=False)
    if err:
        return err
    actor = (user.get("display_name") or user.get("username") or "").strip()
    update = {
        "status": "done",
        "completed_by": actor,
        "completed_at": checklist.now_vn().isoformat(),
    }
    if "note" in body:
        note = body["note"]
        update["note"] = note.strip() if isinstance(note, str) else ""
    updated = db.cl_item_update(item_id, update)
    return _cl_enrich(
        updated,
        checklist.now_vn(),
        checklist.get_settings(),
        {u["id"]: u for u in db.list_users()},
        {s["id"]: s for s in db.shop_list()},
    )


@router.post("/api/checklist/items/{item_id}/reopen")
async def api_checklist_reopen(item_id: int, user: dict = ApiUser):
    item = db.cl_item_get(item_id)
    if item is None:
        return JSONResponse({"detail": "Không tìm thấy công việc."}, status_code=404)
    if not _cl_can_touch(user, item):
        return JSONResponse({"detail": "Bạn không được xử lý công việc này."}, status_code=403)
    updated = db.cl_item_update(
        item_id, {"status": "pending", "completed_by": "", "completed_at": ""}
    )
    return _cl_enrich(
        updated,
        checklist.now_vn(),
        checklist.get_settings(),
        {u["id"]: u for u in db.list_users()},
        {s["id"]: s for s in db.shop_list()},
    )


@router.post("/api/checklist/items/{item_id}/cancel")
async def api_checklist_cancel(item_id: int, user: dict = ApiUser):
    item = db.cl_item_get(item_id)
    if item is None:
        return JSONResponse({"detail": "Không tìm thấy công việc."}, status_code=404)
    if not _cl_can_touch(user, item):
        return JSONResponse({"detail": "Bạn không được xử lý công việc này."}, status_code=403)
    updated = db.cl_item_update(
        item_id, {"status": "cancelled", "completed_by": "", "completed_at": ""}
    )
    return _cl_enrich(
        updated,
        checklist.now_vn(),
        checklist.get_settings(),
        {u["id"]: u for u in db.list_users()},
        {s["id"]: s for s in db.shop_list()},
    )


@router.post("/api/checklist/items/{item_id}/note")
async def api_checklist_note(item_id: int, request: Request, user: dict = ApiUser):
    item = db.cl_item_get(item_id)
    if item is None:
        return JSONResponse({"detail": "Không tìm thấy công việc."}, status_code=404)
    if not _cl_can_touch(user, item):
        return JSONResponse({"detail": "Bạn không được xử lý công việc này."}, status_code=403)
    body, err = await _cl_json_body(request)
    if err:
        return err
    note = body.get("note")
    if not isinstance(note, str):
        return JSONResponse({"errors": {"note": "Ghi chú phải là chuỗi."}}, status_code=422)
    updated = db.cl_item_update(item_id, {"note": note.strip()})
    return _cl_enrich(
        updated,
        checklist.now_vn(),
        checklist.get_settings(),
        {u["id"]: u for u in db.list_users()},
        {s["id"]: s for s in db.shop_list()},
    )


@router.post("/api/checklist/items/{item_id}/assign")
async def api_checklist_assign(item_id: int, request: Request, user: dict = ApiUser):
    if not _cl_is_leader(user):
        return JSONResponse({"detail": "Chỉ Leader/Quản trị được phân công."}, status_code=403)
    item = db.cl_item_get(item_id)
    if item is None:
        return JSONResponse({"detail": "Không tìm thấy công việc."}, status_code=404)
    body, err = await _cl_json_body(request)
    if err:
        return err
    update: dict = {}
    for field, getter, label in (
        ("assignee_id", db.get_user, "Nhân viên"),
        ("shop_id", db.shop_get, "Shop"),
    ):
        if field in body:
            raw = body[field]
            if raw is None or raw == "":
                update[field] = None
            else:
                try:
                    ref_id = int(raw)
                except (TypeError, ValueError):
                    return JSONResponse(
                        {"errors": {field: f"{label} không hợp lệ."}}, status_code=422
                    )
                if getter(ref_id) is None:
                    return JSONResponse(
                        {"errors": {field: f"{label} không tồn tại."}}, status_code=422
                    )
                update[field] = ref_id
    updated = db.cl_item_update(item_id, update)
    return _cl_enrich(
        updated,
        checklist.now_vn(),
        checklist.get_settings(),
        {u["id"]: u for u in db.list_users()},
        {s["id"]: s for s in db.shop_list()},
    )


@router.post("/api/checklist/templates", status_code=201)
async def api_checklist_template_create(request: Request, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    body, err = await _cl_json_body(request)
    if err:
        return err
    clean, errors = checklist.validate_template_payload(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    tid = db.cl_template_create(clean)
    return JSONResponse(db.cl_template_get(tid), status_code=201)


@router.put("/api/checklist/templates/{template_id}")
async def api_checklist_template_update(
    template_id: int, request: Request, user: dict = ApiUser
):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    if db.cl_template_get(template_id) is None:
        return JSONResponse({"detail": "Không tìm thấy mẫu việc."}, status_code=404)
    body, err = await _cl_json_body(request)
    if err:
        return err
    clean, errors = checklist.validate_template_payload(body, partial=True)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    return db.cl_template_update(template_id, clean)


@router.post("/api/checklist/templates/{template_id}/toggle")
async def api_checklist_template_toggle(template_id: int, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    tpl = db.cl_template_get(template_id)
    if tpl is None:
        return JSONResponse({"detail": "Không tìm thấy mẫu việc."}, status_code=404)
    return db.cl_template_update(template_id, {"is_active": 0 if tpl.get("is_active") else 1})


@router.delete("/api/checklist/templates/{template_id}", status_code=204)
async def api_checklist_template_delete(template_id: int, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    if not db.cl_template_delete(template_id):
        return JSONResponse({"detail": "Không tìm thấy mẫu việc."}, status_code=404)
    return Response(status_code=204)


@router.post("/api/checklist/shops", status_code=201)
async def api_checklist_shop_create(request: Request, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    body, err = await _cl_json_body(request)
    if err:
        return err
    name = body.get("name")
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        return JSONResponse({"errors": {"name": "Tên shop không được trống."}}, status_code=422)
    try:
        sid = db.shop_create(name)
    except sqlite3.IntegrityError:
        return JSONResponse({"detail": "Tên shop đã tồn tại."}, status_code=409)
    return JSONResponse(db.shop_get(sid), status_code=201)


@router.put("/api/checklist/shops/{shop_id}")
async def api_checklist_shop_update(shop_id: int, request: Request, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    if db.shop_get(shop_id) is None:
        return JSONResponse({"detail": "Không tìm thấy shop."}, status_code=404)
    body, err = await _cl_json_body(request)
    if err:
        return err
    name = body.get("name")
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        return JSONResponse({"errors": {"name": "Tên shop không được trống."}}, status_code=422)
    try:
        return db.shop_rename(shop_id, name)
    except sqlite3.IntegrityError:
        return JSONResponse({"detail": "Tên shop đã tồn tại."}, status_code=409)


@router.delete("/api/checklist/shops/{shop_id}", status_code=204)
async def api_checklist_shop_delete(shop_id: int, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    if db.shop_get(shop_id) is None:
        return JSONResponse({"detail": "Không tìm thấy shop."}, status_code=404)
    refs = db.shop_ref_count(shop_id)
    if refs > 0:
        return JSONResponse(
            {"detail": f"Không thể xóa: shop còn {refs} tham chiếu (mẫu việc / việc ngày)."},
            status_code=409,
        )
    db.shop_delete(shop_id)
    return Response(status_code=204)


@router.put("/api/checklist/settings")
async def api_checklist_settings_update(request: Request, user: dict = ApiUser):
    if not _cl_is_admin(user):
        return JSONResponse({"detail": "Chỉ Quản trị checklist được."}, status_code=403)
    body, err = await _cl_json_body(request)
    if err:
        return err
    clean, errors = checklist.validate_settings_payload(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    for key, value in clean.items():
        db.cl_setting_set(key, value)
    raw = dict(checklist.DEFAULT_SETTINGS)
    raw.update(db.cl_setting_get_all())
    return {"settings": raw}


@router.get("/api/notifications")
def api_notifications_list(user: dict = ApiUser):
    if not sidebar.has_grant(user, "notifications"):
        return JSONResponse({"detail": "Tài khoản không có quyền này."}, status_code=403)
    return {
        "notifications": db.notif_list(user["id"]),
        "unread": db.notif_unread_count(user["id"]),
    }


@router.post("/api/notifications/read-all")
def api_notifications_read_all(user: dict = ApiUser):
    if not sidebar.has_grant(user, "notifications"):
        return JSONResponse({"detail": "Tài khoản không có quyền này."}, status_code=403)
    return {"updated": db.notif_mark_all_read(user["id"])}


@router.post("/api/notifications/{notif_id}/read")
def api_notification_read(notif_id: int, user: dict = ApiUser):
    if not sidebar.has_grant(user, "notifications"):
        return JSONResponse({"detail": "Tài khoản không có quyền này."}, status_code=403)
    notif = db.notif_get(notif_id)
    if notif is None:
        return JSONResponse({"detail": "Không tìm thấy thông báo."}, status_code=404)
    if notif.get("user_id") != user.get("id"):
        return JSONResponse({"detail": "Không phải thông báo của bạn."}, status_code=403)
    db.notif_mark_read(notif_id)
    return {"ok": True}


# ------------------------------ định giá sản phẩm ---------------------------
# Nguồn công thức + danh mục ngành + tham số mặc định: file Excel
# "Dự tính giá bán" của user (xem app/pricing.py). Mọi % qua API ở dạng
# người dùng (6 = 6%); DB lưu thập phân (0.06) — chuyển đổi ở pricing.py.


def _pricing_actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


def _pricing_enrich(item: dict) -> dict:
    enriched = dict(item)
    enriched["calc"] = pricing.calc_pricing(enriched)
    cat = pricing.find_category(enriched.get("category_code"))
    enriched["category_small"] = cat["small"] if cat else ""
    return enriched


def _pricing_defaults() -> dict:
    """Tham số mặc định dạng DB (thập phân) dùng đổ vào validate."""
    return pricing.settings_to_defaults(db.pricing_setting_get_all())


@router.get("/dinh-gia", response_class=HTMLResponse)
def page_pricing(request: Request):
    # Xem: grant sidebar "pricing" (registry app/sidebar.py).
    user, redir = auth.page_guard_sidebar(request, "pricing")
    if redir:
        return redir
    pricing_op = int(_pricing_defaults().get("operating_cost") or 0)
    profile_op = int(lenamuse.load_settings().get("operating_cost_per_order") or 0)
    return templates.TemplateResponse(
        "pricing.html",
        _ctx(
            request,
            user,
            can_edit=bool(user.get("can_add_edit_products")),
            can_delete=bool(user.get("can_delete_products")),
            can_settings=bool(user.get("is_owner") or user.get("can_checklist_admin")),
            pricing_operating_cost=pricing_op,
            profile_operating_cost=profile_op,
            operating_cost_mismatch=bool(
                lenamuse.can_view(user) and pricing_op != profile_op
            ),
        ),
    )


@router.get("/api/pricing/categories")
def api_pricing_categories(q: str = "", user: dict = ApiCanViewPricing):
    results = pricing.search_categories(q, limit=20)
    return {
        "categories": [
            {
                "code": c["code"],
                "fee_rate": c["fee_rate"],
                "fee_pct": round(c["fee_rate"] * 100, 4),
                "big": c["big"],
                "small": c["small"],
                "shop_type": c["shop_type"],
            }
            for c in results
        ]
    }


@router.get("/api/pricing/items")
def api_pricing_list_items(user: dict = ApiCanViewPricing):
    items = [_pricing_enrich(it) for it in db.pricing_item_list()]
    return {"items": items, "total": len(items)}


@router.post("/api/pricing/items", status_code=201)
async def api_pricing_create_item(request: Request, user: dict = ApiCanEditPricing):
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = pricing.validate_pricing_payload(body, _pricing_defaults())
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    item_id = db.pricing_item_create(clean, _pricing_actor(user))
    return JSONResponse(_pricing_enrich(db.pricing_item_get(item_id)), status_code=201)


@router.put("/api/pricing/items/{item_id}")
async def api_pricing_update_item(
    item_id: int, request: Request, user: dict = ApiCanEditPricing
):
    if db.pricing_item_get(item_id) is None:
        return JSONResponse({"detail": "Không tìm thấy sản phẩm."}, status_code=404)
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = pricing.validate_pricing_payload(body, _pricing_defaults())
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    updated = db.pricing_item_update(item_id, clean)
    return _pricing_enrich(updated)


@router.delete("/api/pricing/items/{item_id}", status_code=204)
def api_pricing_delete_item(item_id: int, user: dict = ApiCanDeletePricing):
    if not db.pricing_item_delete(item_id):
        return JSONResponse({"detail": "Không tìm thấy sản phẩm."}, status_code=404)
    return Response(status_code=204)


@router.post("/api/pricing/reverse")
async def api_pricing_reverse(request: Request, user: dict = ApiCanViewPricing):
    """Tính NGƯỢC: giá vốn + % biên lãi mong muốn -> giá bán cần đặt."""
    body, err = await _gmv_json_body(request)
    if err:
        return err
    raw_target = body.get("target_margin_pct")
    try:
        target = float(raw_target)
    except (TypeError, ValueError):
        return JSONResponse(
            {"errors": {"target_margin_pct": "% biên lãi mong muốn phải là số."}},
            status_code=422,
        )
    if target >= 100:
        return JSONResponse(
            {"errors": {"target_margin_pct": "Biên lãi từ 100% trở lên không thể đạt được."}},
            status_code=422,
        )
    clean, errors = pricing.validate_pricing_payload(
        body, _pricing_defaults(), require_name=False, require_category=True
    )
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    price = pricing.price_for_margin(clean, target)
    if price is None:
        return JSONResponse(
            {
                "errors": {
                    "target_margin_pct": (
                        "Không khả thi với bộ phí hiện tại"
                        " (tổng các % phí quá cao so với biên lãi mong muốn)."
                    )
                }
            },
            status_code=422,
        )
    calc_in = dict(clean)
    calc_in["selling_price"] = price
    return {
        "selling_price": price,
        "target_margin_pct": target,
        "category_code": clean["category_code"],
        "category_fee_rate": clean["category_fee_rate"],
        "category_fee_pct": round(clean["category_fee_rate"] * 100, 4),
        "calc": pricing.calc_pricing(calc_in),
    }


@router.get("/api/pricing/settings")
def api_pricing_get_settings(user: dict = ApiCanViewPricing):
    return {"settings": pricing.settings_to_user_view(db.pricing_setting_get_all())}


@router.put("/api/pricing/settings")
async def api_pricing_update_settings(request: Request, user: dict = ApiUser):
    # Chủ sở hữu hoặc Quản trị checklist mới sửa được tham số mặc định.
    if not _cl_is_admin(user):
        return JSONResponse(
            {"detail": "Chỉ chủ sở hữu / Quản trị checklist được sửa tham số mặc định."},
            status_code=403,
        )
    body, err = await _gmv_json_body(request)
    if err:
        return err
    clean, errors = pricing.validate_settings_payload(body)
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)
    for key, value in clean.items():
        db.pricing_setting_set(key, value)
    _audit(user, "pricing_settings_update", ",".join(sorted(clean)))
    return {"settings": pricing.settings_to_user_view(db.pricing_setting_get_all())}


_PRICING_EXPORT_FIELDS = [
    "name",
    "category_code",
    "category_fee_rate",
    "cost_price",
    "selling_price",
    "pay_rate",
    "voucher_rate",
    "voucher_cap",
    "affiliate_rate",
    "pi_ship",
    "infra_fee",
    "ads_rate",
    "tax_rate",
    "operating_cost",
    "operating_fee",
    "cat_fee",
    "pay_fee",
    "voucher_fee",
    "affiliate_fee",
    "ads_cost",
    "tax_fee",
    "vat_fee",
    "fixed_fee",
    "total_cost",
    "profit",
    "margin_pct",
    "created_by",
    "updated_at",
]


@router.get("/api/pricing/export")
def api_pricing_export(user: dict = ApiCanViewPricing):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_PRICING_EXPORT_FIELDS)
    writer.writeheader()
    for item in db.pricing_item_list():
        enriched = _pricing_enrich(item)
        row = {f: enriched.get(f, "") for f in _PRICING_EXPORT_FIELDS}
        row.update(enriched["calc"])
        writer.writerow(
            {f: ("" if row.get(f) is None else row.get(f)) for f in _PRICING_EXPORT_FIELDS}
        )
    payload = buf.getvalue().encode("utf-8-sig")
    filename = "dinh_gia_export_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------ sao lưu & khôi phục ---------------------------


def _require_owner(user: dict) -> None:
    if not user.get("is_owner"):
        raise HTTPException(status_code=403, detail="Chỉ chủ sở hữu được thực hiện.")


@router.get("/sao-luu", response_class=HTMLResponse)
def page_backup(
    request: Request,
    restored: int | None = None,
    msg: str | None = None,
    err: str | None = None,
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    _require_owner(user)
    audit_logs = []
    for row in db.import_audit_log_list(30):
        item = dict(row)
        try:
            dt = datetime.fromisoformat(str(item.get("created_at") or ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            item["created_at"] = dt.astimezone(
                timezone(timedelta(hours=7))
            ).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            pass
        audit_logs.append(item)
    items = []
    if backup.is_local():
        for b in backup.list_backups():
            items.append(
                {
                    **b,
                    "mtime_text": b["mtime"].strftime("%d/%m/%Y %H:%M:%S"),
                    "size_kb": round(b["size"] / 1024, 1),
                }
            )
    return templates.TemplateResponse(
        "backup.html",
        _ctx(
            request,
            user,
            is_local=backup.is_local(),
            backups=items,
            restored=restored,
            msg=msg,
            err=err,
            audit_logs=audit_logs,
        ),
    )


@router.post("/sao-luu/tao")
def page_backup_create(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    _require_owner(user)
    name = backup.create_backup("manual")
    if name is not None:
        _audit(user, "backup_create", name)
    if name is None:
        err = quote("Đang dùng database online (Turso) — sao lưu do cloud đảm nhiệm.")
        return RedirectResponse(url="/sao-luu?err=" + err, status_code=303)
    return RedirectResponse(
        url="/sao-luu?msg=" + quote(f"Đã tạo bản sao lưu {name}."),
        status_code=303,
    )


@router.get("/sao-luu/tai/{name}")
def page_backup_download(request: Request, name: str):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    _require_owner(user)
    try:
        path = backup.backup_path(name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    _audit(user, "backup_download", name)
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/sao-luu/xoa/{name}")
def page_backup_delete(request: Request, name: str):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    _require_owner(user)
    try:
        message = backup.delete_backup(name)
        _audit(user, "backup_delete", name)
    except ValueError as e:
        return RedirectResponse(
            url="/sao-luu?err=" + quote(str(e)), status_code=303
        )
    return RedirectResponse(
        url="/sao-luu?msg=" + quote(message), status_code=303
    )


@router.post("/sao-luu/khoi-phuc/{name}")
def page_backup_restore(request: Request, name: str):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    _require_owner(user)
    try:
        message = backup.restore_backup(name)
        _audit(user, "backup_restore", name)
    except ValueError as e:
        return RedirectResponse(
            url="/sao-luu?err=" + quote(str(e)), status_code=303
        )
    return RedirectResponse(
        url="/sao-luu?restored=1&msg=" + quote(message), status_code=303
    )


# ------------------------------ KPI nhân viên ---------------------------------


def _kpi_compute(date_from, date_to):
    """Số liệu KPI cho khoảng đang chọn + khoảng liền trước (dùng chung
    trang + CSV).

    Khoảng lấy từ bộ chọn kiểu Shopee Ads (?from&to, mặc định 7 ngày
    qua — app.rangeview). Trả (rng, rows, team). rows đã xếp hạng:
    % hoàn thành giảm dần, hòa thì ít quá hạn hơn đứng trên. Delta là
    ĐIỂM % (hiệu 2 tỷ lệ) như Bảng Leader; chỉ tính khi cả 2 khoảng đều
    có việc thực tế của nhân viên đó.
    """
    rng = rangeview.resolve_range(
        {"from": date_from, "to": date_to}, checklist.today_str()
    )
    users_list = db.list_users()
    now = checklist.now_vn()
    cur = checklist.board_range_stats(
        rng["cur_start"], rng["cur_end"], now=now, users=users_list
    )
    prev = checklist.board_range_stats(
        rng["prev_start"], rng["prev_end"], now=now, users=users_list
    )
    prev_by_id = {b["user_id"]: b for b in prev["per_user"]}
    rows = []
    for b in cur["per_user"]:
        pb = prev_by_id.get(b["user_id"])
        delta = None
        if b["total"] > 0 and pb is not None and pb["total"] > 0:
            delta = round(b["pct"] - pb["pct"], 1)
        rows.append(
            {
                "user_id": b["user_id"],
                "name": b["name"],
                "total": b["total"],
                "done": b["done"],
                "overdue": b["overdue"],
                "pct": b["pct"],
                "prev_pct": pb["pct"] if pb is not None else None,
                "delta": delta,
            }
        )
    rows.sort(key=lambda r: (-r["pct"], r["overdue"], r["name"]))
    cur_tasks = cur["total"] - cur["cancelled"]
    prev_tasks = prev["total"] - prev["cancelled"]
    team_delta = None
    if cur_tasks > 0 and prev_tasks > 0:
        team_delta = round(cur["pct"] - prev["pct"], 1)
    team = {
        "total": cur_tasks,
        "done": cur["done"],
        "overdue": cur["overdue"],
        "pct": cur["pct"],
        "prev_pct": prev["pct"],
        "delta": team_delta,
    }
    return rng, rows, team


@router.get("/kpi", response_class=HTMLResponse)
def page_kpi(
    request: Request,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    sheet: str | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    rng, rows, team = _kpi_compute(date_from, date_to)
    sheet = sheet if sheet in ("bang", "nhan-su") else "bang"
    return templates.TemplateResponse(
        "kpi.html",
        _ctx(
            request,
            user,
            rng=rng,
            rows=rows,
            team=team,
            sheet=sheet,
            err=err,
            msg=msg,
            staff=db.kpi_staff_list(),
            job_types=db.kpi_job_type_names(),
            job_types_custom=db.kpi_job_types_custom(),
        ),
    )


def _kpi_staff_redirect(err=None, msg=None):
    url = "/kpi?sheet=nhan-su"
    if err:
        url += "&err=" + quote(err)
    if msg:
        url += "&msg=" + quote(msg)
    return RedirectResponse(url=url, status_code=303)


@router.post("/kpi/nhan-su/them")
async def page_kpi_staff_create(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    form = await request.form()
    try:
        db.kpi_staff_create(form.get("name") or "", form.get("job_type") or "")
    except ValueError as e:
        return _kpi_staff_redirect(err=str(e))
    return _kpi_staff_redirect(msg="Đã thêm nhân sự.")


@router.post("/kpi/nhan-su/{staff_id}/xoa")
def page_kpi_staff_delete(staff_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    db.kpi_staff_delete(staff_id)
    return _kpi_staff_redirect(msg="Đã xóa nhân sự.")


@router.post("/kpi/loai-cong-viec/them")
async def page_kpi_job_type_create(request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    form = await request.form()
    try:
        db.kpi_job_type_create(form.get("name") or "")
    except ValueError as e:
        return _kpi_staff_redirect(err=str(e))
    return _kpi_staff_redirect(msg="Đã thêm loại công việc.")


@router.post("/kpi/loai-cong-viec/{type_id}/doi-ten")
async def page_kpi_job_type_rename(type_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    form = await request.form()
    try:
        db.kpi_job_type_rename(type_id, form.get("name") or "")
    except ValueError as e:
        return _kpi_staff_redirect(err=str(e))
    return _kpi_staff_redirect(msg="Đã đổi tên loại công việc.")


@router.post("/kpi/loai-cong-viec/{type_id}/xoa")
def page_kpi_job_type_delete(type_id: int, request: Request):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    try:
        db.kpi_job_type_delete(type_id)
    except ValueError as e:
        return _kpi_staff_redirect(err=str(e))
    return _kpi_staff_redirect(msg="Đã xóa loại công việc.")


@router.get("/kpi/export")
def page_kpi_export(
    request: Request,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
):
    user, redir = auth.page_guard(request)
    if redir:
        return redir
    if not _cl_is_leader(user):
        raise HTTPException(status_code=403, detail="Chỉ Leader/Quản trị được xem.")
    rng, rows, team = _kpi_compute(date_from, date_to)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Nhân viên",
            "Tổng việc",
            "Đã xong",
            "% hoàn thành",
            "Quá hạn",
            "Thay đổi điểm % so với kỳ trước",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["name"],
                r["total"],
                r["done"],
                r["pct"],
                r["overdue"],
                "" if r["delta"] is None else f"{r['delta']:+.1f}",
            ]
        )
    writer.writerow(
        [
            "TOÀN TEAM",
            team["total"],
            team["done"],
            team["pct"],
            team["overdue"],
            "" if team["delta"] is None else f"{team['delta']:+.1f}",
        ]
    )
    payload = buf.getvalue().encode("utf-8-sig")
    filename = (
        f"kpi_{rng['cur_start']}_{rng['cur_end']}_"
        + datetime.now().strftime("%Y%m%d_%H%M%S")
        + ".csv"
    )
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------ mẫu trả lời CSKH ------------------------------


def _cskh_actor(user: dict) -> str:
    return (user.get("display_name") or user.get("username") or "").strip()


@router.get("/cskh", response_class=HTMLResponse)
def page_cskh(
    request: Request,
    q: str | None = None,
    edit: int | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "cskh")
    if redir:
        return redir
    items = db.cskh_list(q)
    groups: list[dict] = []
    for it in items:
        cat = it["category"] or "Khác"
        if groups and groups[-1]["name"] == cat:
            groups[-1]["items"].append(it)
        else:
            groups.append({"name": cat, "items": [it]})
    edit_item = db.cskh_get(edit) if edit else None
    if edit and edit_item is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy mẫu cần sửa. Hãy quay lại danh sách và chọn lại.",
        )
    return templates.TemplateResponse(
        "cskh.html",
        _ctx(
            request,
            user,
            groups=groups,
            total=len(items),
            q=q or "",
            edit_item=edit_item,
            can_edit=bool(user.get("can_add_edit_products")),
            can_delete=bool(user.get("can_delete_products")),
            err=err,
            msg=msg,
        ),
    )


async def _cskh_form_payload(request: Request):
    form = await request.form()
    title = (form.get("title") or "").strip()
    category = (form.get("category") or "").strip()
    content = (form.get("content") or "").strip()
    return title, category, content


@router.post("/cskh")
async def page_cskh_create(request: Request):
    user, redir = auth.page_guard_module(request, "cskh", "edit")
    if redir:
        return redir
    title, category, content = await _cskh_form_payload(request)
    if not title or not content:
        return RedirectResponse(
            url="/cskh?err=" + quote("Thiếu tiêu đề hoặc nội dung mẫu."),
            status_code=303,
        )
    db.cskh_upsert(
        {"title": title, "category": category, "content": content},
        _cskh_actor(user),
    )
    return RedirectResponse(
        url="/cskh?msg=" + quote("Đã thêm mẫu mới."), status_code=303
    )


@router.post("/cskh/{item_id}/edit")
async def page_cskh_edit(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "cskh", "edit")
    if redir:
        return redir
    if db.cskh_get(item_id) is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu.")
    title, category, content = await _cskh_form_payload(request)
    if not title or not content:
        return RedirectResponse(
            url=f"/cskh?edit={item_id}&err=" + quote("Thiếu tiêu đề hoặc nội dung mẫu."),
            status_code=303,
        )
    db.cskh_upsert(
        {"id": item_id, "title": title, "category": category, "content": content},
        _cskh_actor(user),
    )
    return RedirectResponse(
        url="/cskh?msg=" + quote("Đã lưu thay đổi."), status_code=303
    )


@router.post("/cskh/{item_id}/delete")
def page_cskh_delete(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "cskh", "delete")
    if redir:
        return redir
    if not db.cskh_delete(item_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy mẫu.")
    return RedirectResponse(
        url="/cskh?msg=" + quote("Đã xóa mẫu."), status_code=303
    )


# ------------------------------ affiliate ----------------------------------
# Trang /affiliate gồm 2 tab: "theo-doi" (bảng tracker số tích lũy theo
# link) và "noi-dung" (bài "Shopee tiếp thị liên kết" nguyên văn từ file
# app/data/affiliate_deck.json). Tracker KHÔNG dùng thanh chọn kỳ: số liệu
# là tích lũy theo link (không phải theo ngày) nên lọc kỳ theo updated_at
# là vô nghĩa — thay bằng tìm kiếm tên sản phẩm/Sub ID + lọc nền tảng.


def _affiliate_rows(q: str | None, platform: str | None) -> list:
    rows = db.affiliate_list(q, platform)
    for row in rows:
        row["calc"] = affiliate.calc_affiliate(row)
    return rows


@router.get("/affiliate", response_class=HTMLResponse)
def page_affiliate(
    request: Request,
    tab: str | None = None,
    q: str | None = None,
    platform: str | None = None,
    edit: int | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "affiliate")
    if redir:
        return redir
    tab = tab if tab in ("theo-doi", "noi-dung") else "theo-doi"
    platform = platform if platform in affiliate.PLATFORMS else None
    rows = _affiliate_rows(q, platform)
    edit_item = db.affiliate_get(edit) if edit and tab == "theo-doi" else None
    if edit and tab == "theo-doi" and edit_item is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy link affiliate cần sửa. Hãy quay lại danh sách và chọn lại.",
        )
    return templates.TemplateResponse(
        "affiliate.html",
        _ctx(
            request,
            user,
            tab=tab,
            rows=rows,
            totals=affiliate.affiliate_totals(rows),
            platforms=affiliate.PLATFORMS,
            q=q or "",
            platform=platform or "",
            edit_item=edit_item,
            deck=affiliate.load_deck() if tab == "noi-dung" else None,
            can_edit=bool(user.get("can_add_edit_products")),
            can_delete=bool(user.get("can_delete_products")),
            err=err,
            msg=msg,
        ),
    )


_AFFILIATE_CSV_FIELDS = [
    ("product_name", "Sản phẩm"),
    ("platform", "Nền tảng"),
    ("affiliate_link", "Link affiliate"),
    ("sub_id", "Sub ID"),
    ("commission_rate", "% hoa hồng"),
    ("clicks", "Click"),
    ("orders", "Đơn"),
    ("cvr", "CVR (%)"),
    ("commission_estimated", "Hoa hồng dự kiến (VNĐ)"),
    ("commission_received", "Hoa hồng thực nhận (VNĐ)"),
    ("epc", "EPC (VNĐ/click)"),
    ("data_source", "Nguồn dữ liệu"),
    ("note", "Ghi chú"),
    ("updated_by", "Cập nhật bởi"),
    ("updated_at", "Cập nhật lúc"),
]


@router.get("/affiliate/export")
def page_affiliate_export(
    request: Request,
    q: str | None = None,
    platform: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "affiliate")
    if redir:
        return redir
    platform = platform if platform in affiliate.PLATFORMS else None
    rows = _affiliate_rows(q, platform)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([label for _, label in _AFFILIATE_CSV_FIELDS])
    for row in rows:
        values = []
        for field, _label in _AFFILIATE_CSV_FIELDS:
            if field in ("cvr", "epc"):
                v = row["calc"][field]
                values.append("" if v is None else v)
            else:
                values.append(row.get(field, ""))
        writer.writerow(values)
    payload = buf.getvalue().encode("utf-8-sig")
    filename = "affiliate_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def _affiliate_form_payload(request: Request) -> tuple:
    form = await request.form()
    return affiliate.validate_affiliate_payload(dict(form))


def _affiliate_err_redirect(errors: dict, edit_id: int | None = None):
    message = "; ".join(errors.values()) or "Dữ liệu chưa hợp lệ."
    url = "/affiliate?err=" + quote(message)
    if edit_id:
        url += f"&edit={edit_id}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/affiliate")
async def page_affiliate_create(request: Request):
    user, redir = auth.page_guard_module(request, "affiliate", "edit")
    if redir:
        return redir
    clean, errors = await _affiliate_form_payload(request)
    if errors:
        return _affiliate_err_redirect(errors)
    db.affiliate_upsert(clean, _cskh_actor(user))
    return RedirectResponse(
        url="/affiliate?msg=" + quote("Đã thêm link affiliate."), status_code=303
    )


@router.post("/affiliate/{item_id}/edit")
async def page_affiliate_edit(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "affiliate", "edit")
    if redir:
        return redir
    if db.affiliate_get(item_id) is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy link affiliate.")
    clean, errors = await _affiliate_form_payload(request)
    if errors:
        return _affiliate_err_redirect(errors, edit_id=item_id)
    clean["id"] = item_id
    db.affiliate_upsert(clean, _cskh_actor(user))
    return RedirectResponse(
        url="/affiliate?msg=" + quote("Đã lưu thay đổi."), status_code=303
    )


@router.post("/affiliate/{item_id}/delete")
def page_affiliate_delete(request: Request, item_id: int):
    user, redir = auth.page_guard_module(request, "affiliate", "delete")
    if redir:
        return redir
    if not db.affiliate_delete(item_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy link affiliate.")
    return RedirectResponse(
        url="/affiliate?msg=" + quote("Đã xóa link affiliate."), status_code=303
    )


# ------------------------------ tiktok onboard ------------------------------
# Lộ trình onboarding TikTok Shop: danh mục tĩnh 5 giai đoạn / 46 việc lấy
# nguyên văn từ file Excel của chủ shop (app/data/tiktok_onboard.json);
# DB chỉ lưu tiến độ từng việc + nhật ký đổi trạng thái. Validate theo
# sheet "Thiết kế web app" của file nguồn (xem app/tiktok.py).


def _tt_fmt_history_time(iso_utc: str) -> str:
    """Mốc UTC trong tt_history -> giờ Việt Nam 'DD/MM/YYYY HH:MM'."""
    from zoneinfo import ZoneInfo

    try:
        dt = datetime.fromisoformat(iso_utc)
    except (TypeError, ValueError):
        return iso_utc or ""
    if dt.tzinfo is None:
        from datetime import timezone

        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%d/%m/%Y %H:%M")


@router.get("/tiktok-onboard", response_class=HTMLResponse)
def page_tiktok_onboard(
    request: Request,
    tab: str | None = None,
    phase: str | None = None,
    status: str | None = None,
    q: str | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "tiktok")
    if redir:
        return redir
    tab = tab if tab in ("danh-sach", "lich-su") else "danh-sach"
    all_tasks = tiktok.merge_progress(tiktok.list_tasks(), db.tt_progress_map())
    phase = phase if phase in tiktok.phase_names() else None
    status = status if status in tiktok.STATUSES else None
    filtered = tiktok.filter_tasks(all_tasks, phase=phase, status=status, q=q)
    history = []
    if tab == "lich-su":
        titles = {t["code"]: t["title"] for t in tiktok.list_tasks()}
        for h in db.tt_history_list(100):
            row = dict(h)
            row["title"] = titles.get(row["code"], "")
            row["changed_vn"] = _tt_fmt_history_time(row.get("changed_at") or "")
            row["old_class"] = tiktok.STATUS_CLASSES.get(row["old_status"], "")
            row["new_class"] = tiktok.STATUS_CLASSES.get(row["new_status"], "")
            history.append(row)
    return templates.TemplateResponse(
        "tiktok_onboard.html",
        _ctx(
            request,
            user,
            tab=tab,
            groups=tiktok.group_by_phase(filtered),
            summary=tiktok.summarize(all_tasks),
            phase_cards=tiktok.phase_summaries(all_tasks),
            phases=tiktok.list_phases(),
            statuses=tiktok.STATUSES,
            status_classes=tiktok.STATUS_CLASSES,
            phase=phase or "",
            status=status or "",
            q=q or "",
            shown=len(filtered),
            history=history,
            can_edit=bool(user.get("can_add_edit_products")),
            err=err,
            msg=msg,
        ),
    )


@router.post("/tiktok-onboard/update")
async def page_tiktok_update(request: Request):
    user, redir = auth.page_guard_module(request, "tiktok", "edit")
    if redir:
        return redir
    form = await request.form()
    data = dict(form)
    task = tiktok.get_task(str(data.get("code") or "").strip())
    if task is None:
        return RedirectResponse(
            url="/tiktok-onboard?err=" + quote("Mã công việc không tồn tại."),
            status_code=303,
        )
    _clean, errors = tiktok.update_progress(data, _cskh_actor(user), db)
    back = "/tiktok-onboard?phase=" + quote(task["phase"])
    if errors:
        message = "; ".join(errors.values()) or "Dữ liệu chưa hợp lệ."
        return RedirectResponse(url=back + "&err=" + quote(message), status_code=303)
    return RedirectResponse(
        url=back + "&msg=" + quote(f"Đã cập nhật việc {task['code']}."), status_code=303
    )


# ------------------------------ shopee onboard ------------------------------
# Lộ trình onboarding Shopee: danh mục tĩnh 7 giai đoạn / 43 việc lấy
# nguyên văn từ file Excel của chủ shop (app/data/shopee_onboard.json);
# DB chỉ lưu tiến độ từng việc + nhật ký đổi trạng thái (sp_progress /
# sp_history). Mirror đúng mẫu TikTok Onboard (app/shopee.py). Các tab
# tham khảo (Lộ trình, Kế hoạch tuần, Shop công ty & khách, Đánh giá)
# chỉ đọc — riêng tab Đánh giá là khung để Team Lead/Quản lý điền theo
# từng người/tháng nên không có điểm số chung toàn cục để cập nhật.


@router.get("/shopee-onboard", response_class=HTMLResponse)
def page_shopee_onboard(
    request: Request,
    tab: str | None = None,
    phase: str | None = None,
    status: str | None = None,
    q: str | None = None,
    err: str | None = None,
    msg: str | None = None,
):
    user, redir = auth.page_guard_sidebar(request, "shopee_onboard")
    if redir:
        return redir
    tab = tab if tab in (
        "danh-sach",
        "lo-trinh",
        "ke-hoach-tuan",
        "shop",
        "danh-gia",
        "lich-su",
    ) else "danh-sach"
    all_tasks = shopee.merge_progress(shopee.list_tasks(), db.sp_progress_map())
    phase = phase if phase in shopee.phase_names() else None
    status = status if status in shopee.STATUSES else None
    filtered = shopee.filter_tasks(all_tasks, phase=phase, status=status, q=q)
    history = []
    if tab == "lich-su":
        titles = {t["code"]: t["title"] for t in shopee.list_tasks()}
        for h in db.sp_history_list(100):
            row = dict(h)
            row["title"] = titles.get(row["code"], "")
            row["changed_vn"] = _tt_fmt_history_time(row.get("changed_at") or "")
            row["old_class"] = shopee.STATUS_CLASSES.get(row["old_status"], "")
            row["new_class"] = shopee.STATUS_CLASSES.get(row["new_status"], "")
            history.append(row)
    return templates.TemplateResponse(
        "shopee_onboard.html",
        _ctx(
            request,
            user,
            tab=tab,
            groups=shopee.group_by_phase(filtered),
            summary=shopee.summarize(all_tasks),
            phase_cards=shopee.phase_summaries(all_tasks),
            phases=shopee.list_phases(),
            statuses=shopee.STATUSES,
            status_classes=shopee.STATUS_CLASSES,
            phase=phase or "",
            status=status or "",
            q=q or "",
            shown=len(filtered),
            history=history,
            roadmap=shopee.roadmap(),
            weekly=shopee.weekly(),
            compare=shopee.compare(),
            eval_sheet=shopee.eval_sheet(),
            can_edit=bool(user.get("can_add_edit_products")),
            err=err,
            msg=msg,
        ),
    )


@router.post("/shopee-onboard/update")
async def page_shopee_update(request: Request):
    user, redir = auth.page_guard_module(request, "shopee_onboard", "edit")
    if redir:
        return redir
    form = await request.form()
    data = dict(form)
    task = shopee.get_task(str(data.get("code") or "").strip())
    if task is None:
        return RedirectResponse(
            url="/shopee-onboard?err=" + quote("Mã công việc không tồn tại."),
            status_code=303,
        )
    _clean, errors = shopee.update_progress(data, _cskh_actor(user), db)
    back = "/shopee-onboard?phase=" + quote(task["phase"])
    if errors:
        message = "; ".join(errors.values()) or "Dữ liệu chưa hợp lệ."
        return RedirectResponse(url=back + "&err=" + quote(message), status_code=303)
    return RedirectResponse(
        url=back + "&msg=" + quote(f"Đã cập nhật việc {task['code']}."),
        status_code=303,
    )
