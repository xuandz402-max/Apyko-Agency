"""Tầng lưu trữ: SQLite local (stdlib sqlite3) hoặc Turso (libsql) trên cloud.

Chọn backend qua biến môi trường TURSO_DATABASE_URL + TURSO_AUTH_TOKEN (xem config):
- đủ cả 2  -> Turso remote qua libsql (dữ liệu không mất khi Render deploy lại)
- thiếu     -> SQLite file local như cũ (dev/test offline)

Mọi truy vấn đi qua get_conn(); code nghiệp vụ không đổi.
"""

import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

from . import config
from .calc import analyze_product
from .gmv import GMV_SEED_PRODUCTS

PRODUCT_COLUMNS = [
    "id",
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
    "is_demo",
    "notes",
    "updated_at",
]

USER_COLUMNS = [
    "id",
    "username",
    "display_name",
    "password_hash",
    "is_owner",
    "is_active",
    "must_activate",
    "activation_code",
    "can_view_products",
    "can_add_edit_products",
    "can_delete_products",
    "can_view_uni",
    "can_view_daily",
    "can_view_pricing",
    "can_view_gmv",
    "can_view_affiliate",
    "can_view_tiktok",
    "can_view_cskh",
    "can_view_seeding",
    "can_view_accounts",
    "can_view_orders",
    "can_view_order_finance",
    "can_import_orders",
    "can_export_orders",
    "can_view_buyer_pii",
    "can_checklist_leader",
    "can_checklist_admin",
    "created_at",
    "updated_at",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    sku TEXT NOT NULL DEFAULT '',
    category TEXT DEFAULT '',
    data_source TEXT DEFAULT '',
    selling_price REAL NOT NULL DEFAULT 0,
    cost_price REAL NOT NULL DEFAULT 0,
    packaging_cost REAL NOT NULL DEFAULT 0,
    shipping_seller REAL NOT NULL DEFAULT 0,
    platform_fee_rate REAL NOT NULL DEFAULT 0,
    payment_fee_rate REAL NOT NULL DEFAULT 0,
    ads_rate REAL NOT NULL DEFAULT 0,
    affiliate_rate REAL NOT NULL DEFAULT 0,
    other_cost REAL NOT NULL DEFAULT 0,
    demand_score INTEGER,
    competition_score INTEGER,
    content_score INTEGER,
    supply_score INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    is_demo INTEGER NOT NULL DEFAULT 0,
    notes TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    is_owner INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 0,
    must_activate INTEGER NOT NULL DEFAULT 0,
    activation_code TEXT DEFAULT '',
    can_view_products INTEGER NOT NULL DEFAULT 1,
    can_add_edit_products INTEGER NOT NULL DEFAULT 0,
    can_delete_products INTEGER NOT NULL DEFAULT 0,
    can_view_uni INTEGER NOT NULL DEFAULT 1,
    can_view_daily INTEGER NOT NULL DEFAULT 0,
    can_view_pricing INTEGER NOT NULL DEFAULT 0,
    can_view_gmv INTEGER NOT NULL DEFAULT 0,
    can_view_affiliate INTEGER NOT NULL DEFAULT 0,
    can_view_tiktok INTEGER NOT NULL DEFAULT 0,
    can_view_cskh INTEGER NOT NULL DEFAULT 1,
    can_view_seeding INTEGER NOT NULL DEFAULT 0,
    can_view_accounts INTEGER NOT NULL DEFAULT 0,
    can_view_orders INTEGER NOT NULL DEFAULT 0,
    can_view_order_finance INTEGER NOT NULL DEFAULT 0,
    can_import_orders INTEGER NOT NULL DEFAULT 0,
    can_export_orders INTEGER NOT NULL DEFAULT 0,
    can_view_buyer_pii INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lesson_progress (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    lesson_id TEXT NOT NULL,
    learned INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, lesson_id)
);
CREATE TABLE IF NOT EXISTS gmv_products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gmv_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES gmv_products(id) ON DELETE CASCADE,
    date TEXT NOT NULL,
    end_date TEXT,
    views INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    conversions INTEGER NOT NULL DEFAULT 0,
    revenue_vnd REAL NOT NULL DEFAULT 0,
    ad_cost REAL NOT NULL DEFAULT 0,
    action_note TEXT DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE (product_id, date, end_date)
);
CREATE TABLE IF NOT EXISTS daily_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL UNIQUE,
    rev_product REAL NOT NULL DEFAULT 0,
    rev_live REAL NOT NULL DEFAULT 0,
    rev_video REAL NOT NULL DEFAULT 0,
    rev_aff_link REAL NOT NULL DEFAULT 0,
    rev_affiliate REAL NOT NULL DEFAULT 0,
    ad_gmv REAL NOT NULL DEFAULT 0,
    ad_cost REAL NOT NULL DEFAULT 0,
    aov REAL NOT NULL DEFAULT 0,
    conv_rate REAL NOT NULL DEFAULT 0,
    note TEXT DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checklist_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0,
    due_time TEXT NOT NULL DEFAULT '09:00',
    assignee_id INTEGER,
    shop_id INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS checklist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    template_id INTEGER,
    group_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0,
    due_time TEXT NOT NULL DEFAULT '09:00',
    assignee_id INTEGER,
    shop_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    note TEXT DEFAULT '',
    completed_by TEXT DEFAULT '',
    completed_at TEXT DEFAULT '',
    due_notified_at TEXT,
    last_reminder_at TEXT,
    reminder_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (date, template_id)
);
CREATE TABLE IF NOT EXISTS checklist_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    item_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gmv_alert_log (
    dedupe_key TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pricing_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category_code TEXT DEFAULT '',
    category_fee_rate REAL NOT NULL DEFAULT 0,
    cost_price INTEGER NOT NULL DEFAULT 0,
    selling_price INTEGER NOT NULL DEFAULT 0,
    pay_rate REAL NOT NULL DEFAULT 0,
    voucher_rate REAL NOT NULL DEFAULT 0,
    voucher_cap INTEGER NOT NULL DEFAULT 0,
    affiliate_rate REAL NOT NULL DEFAULT 0,
    pi_ship INTEGER NOT NULL DEFAULT 0,
    infra_fee INTEGER NOT NULL DEFAULT 0,
    operating_cost INTEGER NOT NULL DEFAULT 0,
    ads_rate REAL NOT NULL DEFAULT 0,
    tax_rate REAL NOT NULL DEFAULT 0,
    vat_on_fees_rate REAL NOT NULL DEFAULT 0,
    created_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pricing_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cskh_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS affiliate_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'Shopee',
    affiliate_link TEXT NOT NULL DEFAULT '',
    sub_id TEXT NOT NULL DEFAULT '',
    commission_rate REAL NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    orders INTEGER NOT NULL DEFAULT 0,
    commission_estimated REAL NOT NULL DEFAULT 0,
    commission_received REAL NOT NULL DEFAULT 0,
    data_source TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tt_progress (
    code TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'Chưa bắt đầu',
    assignee TEXT NOT NULL DEFAULT '',
    due TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tt_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    old_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL DEFAULT '',
    changed_by TEXT DEFAULT '',
    changed_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sp_progress (
    code TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'Chưa bắt đầu',
    assignee TEXT NOT NULL DEFAULT '',
    due TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_by TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sp_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    old_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL DEFAULT '',
    changed_by TEXT DEFAULT '',
    changed_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS vault_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL DEFAULT 'shop',
    kind TEXT NOT NULL DEFAULT 'Ngân hàng',
    label TEXT NOT NULL DEFAULT '',
    bank_name TEXT NOT NULL DEFAULT '',
    account_number TEXT NOT NULL DEFAULT '',
    account_holder TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    password TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    assignee TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT DEFAULT '',
    updated_by TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL DEFAULT '',
    total_rows INTEGER NOT NULL DEFAULT 0,
    unique_orders INTEGER NOT NULL DEFAULT 0,
    new_orders INTEGER NOT NULL DEFAULT 0,
    dup_orders INTEGER NOT NULL DEFAULT 0,
    new_lines INTEGER NOT NULL DEFAULT 0,
    dup_lines INTEGER NOT NULL DEFAULT 0,
    flagged_orders INTEGER NOT NULL DEFAULT 0,
    quarantine_rows INTEGER NOT NULL DEFAULT 0,
    missing_columns TEXT NOT NULL DEFAULT '',
    original_path TEXT NOT NULL DEFAULT '',
    imported_by TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL DEFAULT 0,
    shop TEXT NOT NULL DEFAULT '',
    order_id TEXT NOT NULL,
    line_key TEXT NOT NULL,
    package_id TEXT NOT NULL DEFAULT '',
    order_date TEXT NOT NULL DEFAULT '',
    order_dt TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    tracking_no TEXT NOT NULL DEFAULT '',
    carrier TEXT NOT NULL DEFAULT '',
    delivery_method TEXT NOT NULL DEFAULT '',
    order_type TEXT NOT NULL DEFAULT '',
    expected_date TEXT NOT NULL DEFAULT '',
    ship_date TEXT NOT NULL DEFAULT '',
    delivery_date TEXT NOT NULL DEFAULT '',
    return_status TEXT NOT NULL DEFAULT '',
    sku TEXT NOT NULL DEFAULT '',
    product_name TEXT NOT NULL DEFAULT '',
    variation_sku TEXT NOT NULL DEFAULT '',
    variation_name TEXT NOT NULL DEFAULT '',
    price_original REAL,
    seller_subsidy REAL,
    shopee_subsidy REAL,
    seller_subsidy_total REAL,
    price_promo REAL,
    qty INTEGER,
    qty_returned INTEGER,
    amount_ac REAL,
    order_total_ad REAL,
    voucher_shop REAL,
    coin_cashback REAL,
    voucher_shopee REAL,
    combo_shopee REAL,
    combo_shop REAL,
    shopee_coin REAL,
    card_discount REAL,
    ship_est REAL,
    ship_buyer REAL,
    ship_sponsored REAL,
    ship_return_fee REAL,
    buyer_paid_at REAL,
    completed_date TEXT NOT NULL DEFAULT '',
    paid_date TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL DEFAULT '',
    fee_fixed REAL,
    fee_service REAL,
    fee_transaction REAL,
    province TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    ward TEXT NOT NULL DEFAULT '',
    cell_errors TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (shop, order_id, line_key)
);
CREATE TABLE IF NOT EXISTS order_buyers (
    shop TEXT NOT NULL,
    order_id TEXT NOT NULL,
    buyer_username TEXT NOT NULL DEFAULT '',
    recipient_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (shop, order_id)
);
CREATE TABLE IF NOT EXISTS order_quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id INTEGER NOT NULL DEFAULT 0,
    shop TEXT NOT NULL DEFAULT '',
    row_no INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    order_id_raw TEXT NOT NULL DEFAULT '',
    product_name TEXT NOT NULL DEFAULT '',
    variation_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    order_date TEXT NOT NULL DEFAULT '',
    amount_ac REAL,
    buyer_paid_at REAL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_exclusions (
    shop TEXT NOT NULL,
    order_id TEXT NOT NULL,
    excluded_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (shop, order_id)
);
CREATE TABLE IF NOT EXISTS user_sidebar_perms (
    user_id INTEGER NOT NULL,
    sidebar_id TEXT NOT NULL,
    PRIMARY KEY (user_id, sidebar_id)
);
CREATE TABLE IF NOT EXISTS kpi_job_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kpi_staff (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    job_type TEXT NOT NULL DEFAULT 'Khác',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vault_account_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS import_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    created_count INTEGER NOT NULL DEFAULT 0,
    updated_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_order_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'extension'
);
CREATE TABLE IF NOT EXISTS pending_order_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES pending_order_snapshots(id)
        ON DELETE CASCADE,
    shop TEXT NOT NULL,
    order_id TEXT NOT NULL,
    sku TEXT NOT NULL DEFAULT '',
    qty INTEGER NOT NULL DEFAULT 1,
    color TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    variation TEXT NOT NULL DEFAULT '',
    product_name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS order_fee_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payment_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL DEFAULT '',
    table_amount INTEGER,
    fees_json TEXT NOT NULL DEFAULT '{}',
    note TEXT NOT NULL DEFAULT '',
    extracted_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE (shop, order_id)
);
"""

# Migration cộng thêm cho các DB đã tồn tại trước các module sau này:
# cột quyền mới trên bảng users (ALTER TABLE chạy khi cột còn thiếu).
_USER_MIGRATION_COLUMNS = [
    ("can_checklist_leader", "INTEGER NOT NULL DEFAULT 0"),
    ("can_checklist_admin", "INTEGER NOT NULL DEFAULT 0"),
    # Quyền xem RIÊNG từng mục sidebar (tách khỏi can_view_products).
    ("can_view_daily", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_pricing", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_gmv", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_affiliate", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_tiktok", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_cskh", "INTEGER NOT NULL DEFAULT 1"),
    ("can_view_seeding", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_accounts", "INTEGER NOT NULL DEFAULT 0"),
    # Quyền module Phân tích đơn Shopee: mặc định ĐÓNG với tài khoản cũ
    # (fail-closed); chủ sở hữu được bật = 1 khi di trú (xem _OWNER_FLAGS).
    ("can_view_orders", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_order_finance", "INTEGER NOT NULL DEFAULT 0"),
    ("can_import_orders", "INTEGER NOT NULL DEFAULT 0"),
    ("can_export_orders", "INTEGER NOT NULL DEFAULT 0"),
    ("can_view_buyer_pii", "INTEGER NOT NULL DEFAULT 0"),
]

# Cờ quyền chỉ bật sẵn cho CHỦ SỞ HỮU khi cột được thêm vào DB cũ; nhân sự
# hiện hữu giữ nguyên mặc định 0 (cấp tay trong Quản lý tài khoản).
_OWNER_FLAGS = (
    "can_view_orders",
    "can_view_order_finance",
    "can_import_orders",
    "can_export_orders",
    "can_view_buyer_pii",
)

# Các quyền xem module vừa tách: khi cột lần đầu được thêm vào DB cũ, giá trị
# khởi tạo = quyền xem SẢN PHẨM hiện tại của từng user (không ai mất quyền
# đang có). Riêng can_view_cskh và can_view_pricing vốn mở cho mọi user đã
# đăng nhập -> luôn 1.
_VIEW_FLAGS_FROM_PRODUCTS = (
    "can_view_daily",
    "can_view_gmv",
    "can_view_affiliate",
    "can_view_tiktok",
    "can_view_seeding",
    "can_view_accounts",
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


log = logging.getLogger("apyko.db")


class _Row:
    """Hàng kết quả tương thích sqlite3.Row cho backend Turso/libsql.

    libsql trả về tuple thuần; wrapper này hỗ trợ row["col"], row[0],
    dict(row), len(row), keys() và iteration như sqlite3.Row.
    """

    __slots__ = ("_keys", "_map", "_values")

    def __init__(self, keys, values):
        self._keys = list(keys)
        self._values = tuple(values)
        self._map = dict(zip(self._keys, self._values, strict=True))

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return self._map[key]
            except KeyError:
                # libsql/Turso có thể chuẩn hoá HOA tên cột là từ khóa
                # (ví dụ "key" -> "KEY"); thử khớp không phân biệt hoa/thường
                # trước khi bỏ cuộc. Khớp chính xác vẫn được ưu tiên.
                lowered = key.lower()
                for k, v in self._map.items():
                    if k.lower() == lowered:
                        return v
                raise
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def keys(self):
        return list(self._keys)

    def __repr__(self):
        return f"_Row({self._map!r})"


def _is_libsql_integrity_error(exc: BaseException) -> bool:
    """libsql 0.1.x ném ValueError thuần cho lỗi constraint của SQLite core."""
    return isinstance(exc, ValueError) and "constraint failed" in str(exc).lower()


class _TursoCursor:
    """Cursor bọc libsql: fetch trả về _Row thay vì tuple thuần."""

    def __init__(self, raw_cursor):
        self._cur = raw_cursor

    @property
    def description(self):
        return self._cur.description

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    def _keys(self):
        desc = self._cur.description
        return [d[0] for d in desc] if desc else []

    def fetchone(self):
        row = self._cur.fetchone()
        return None if row is None else _Row(self._keys(), row)

    def fetchall(self):
        keys = self._keys()
        return [_Row(keys, r) for r in self._cur.fetchall()]

    def __iter__(self):
        keys = self._keys()
        for r in self._cur:
            yield _Row(keys, r)


class _TursoConnection:
    """Connection bọc libsql cho Turso remote, API giống sqlite3.Connection.

    - Lỗi constraint của libsql (ValueError "... constraint failed ...") được
      chuẩn hoá thành sqlite3.IntegrityError ngay tại biên, nên code gọi
      (VD: routes.py bắt sqlite3.IntegrityError) hoạt động y hệt cả 2 backend.
    - Khối `with` commit khi hết khối không lỗi, rollback khi có lỗi (như sqlite3).
    """

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql, params=()):
        try:
            raw_cur = self._conn.execute(sql, params)
        except ValueError as e:
            if _is_libsql_integrity_error(e):
                raise sqlite3.IntegrityError(str(e)) from e
            raise
        return _TursoCursor(raw_cur)

    def executescript(self, script):
        return self._conn.executescript(script)

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        return self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # Như sqlite3: hết khối with mà không lỗi -> commit, có lỗi -> rollback.
        if exc_type is None:
            self._conn.commit()
        else:
            self._conn.rollback()
        return False


def _turso_enabled() -> bool:
    return bool(config.TURSO_DATABASE_URL and config.TURSO_AUTH_TOKEN)


# Cache raw libsql connection theo thread. Mỗi lần libsql.connect() là một
# handshake TLS + Hrana về Tokyo (~0.5-1s), trong khi một request gọi
# get_conn() nhiều lần -> trang chậm vài giây. FastAPI chạy sync routes trên
# threadpool nên 1 raw connection / thread là an toàn (libsql thread-safe);
# _TursoConnection.__exit__ chỉ commit/rollback, không close, nên dùng chung
# raw connection không đổi ngữ nghĩa. SQLite local mở file rất rẻ -> không cache.
_turso_tls = threading.local()


def _new_turso_raw():
    """Tạo raw libsql connection mới + PRAGMA foreign_keys (chỉ lúc tạo mới)."""
    import libsql

    raw = libsql.connect(config.TURSO_DATABASE_URL, auth_token=config.TURSO_AUTH_TOKEN)
    try:
        raw.execute("PRAGMA foreign_keys = ON")
    except Exception as e:  # remote có thể không hỗ trợ PRAGMA này
        log.warning("Turso: bỏ qua PRAGMA foreign_keys (%s)", e)
    return raw


def _turso_raw():
    """Raw connection dùng chung của thread hiện tại; chết thì kết nối lại.

    Kiểm tra sức khỏe bằng SELECT 1 mỗi lần lấy: rẻ hơn handshake mới rất
    nhiều, và bắt được trường hợp server đóng connection idle lâu.
    """
    raw = getattr(_turso_tls, "raw", None)
    if raw is not None:
        try:
            raw.execute("SELECT 1")
        except Exception as e:
            log.warning("Turso: connection cũ lỗi (%s), kết nối lại", e)
            _turso_tls.raw = None
        else:
            return raw
    raw = _new_turso_raw()
    _turso_tls.raw = raw
    return raw


def get_conn() -> "sqlite3.Connection | _TursoConnection":
    """Kết nối DB: Turso (libsql) nếu đủ 2 biến môi trường, ngược lại SQLite local."""
    if _turso_enabled():
        return _TursoConnection(_turso_raw())
    parent = os.path.dirname(config.DATABASE_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate_users_columns(conn) -> None:
    """Thêm cột quyền còn thiếu vào bảng users của DB cũ (idempotent).

    Cột quyền xem module nào VỪA được thêm sẽ được backfill ngay để không
    user hiện hữu nào mất quyền đang có (xem _VIEW_FLAGS_FROM_PRODUCTS).
    """
    rows = conn.execute("PRAGMA table_info(users)").fetchall()
    existing = {r["name"] for r in rows}
    added = []
    for col, ddl in _USER_MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            added.append(col)
    for col in added:
        if col in ("can_view_cskh", "can_view_pricing"):
            conn.execute(f"UPDATE users SET {col} = 1")
        elif col in _OWNER_FLAGS:
            conn.execute(f"UPDATE users SET {col} = 1 WHERE is_owner = 1")
        elif col in _VIEW_FLAGS_FROM_PRODUCTS:
            conn.execute(
                f"UPDATE users SET {col} = "
                "CASE WHEN is_owner = 1 THEN 1 ELSE COALESCE(can_view_products, 0) END"
            )


def _migrate_order_imports_columns(conn) -> None:
    """Thêm cột còn thiếu vào order_imports của DB cũ (idempotent):
    original_path (U4 — đường dẫn file gốc lưu local của đợt nhập)."""
    rows = conn.execute("PRAGMA table_info(order_imports)").fetchall()
    existing = {r["name"] for r in rows}
    if existing and "original_path" not in existing:
        conn.execute(
            "ALTER TABLE order_imports ADD COLUMN original_path TEXT NOT NULL DEFAULT ''"
        )


def _migrate_gmv_currency_vnd(conn) -> None:
    """Chuyển GMV từ RM sang VNĐ, chạy ĐÚNG MỘT LẦN trên DB cũ (idempotent).

    DB cũ lưu revenue_rm/ad_cost theo RM: nhân cả hai cột với 5300 rồi đổi
    tên cột revenue_rm -> revenue_vnd, để số liệu giữ nguyên giá trị thật
    nhưng thể hiện bằng VNĐ. Cờ app_meta 'gmv_currency_vnd' đảm bảo không
    bao giờ chạy lần hai (chạy lại sẽ nhân đôi số liệu). DB mới (schema đã
    có revenue_vnd) chỉ ghi cờ, không đổi số liệu nào.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_meta ("
        "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
    )
    row = conn.execute(
        "SELECT value FROM app_meta WHERE key = 'gmv_currency_vnd'"
    ).fetchone()
    if row is not None:
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(gmv_entries)").fetchall()}
    if "revenue_rm" in cols:
        conn.execute(
            "UPDATE gmv_entries SET revenue_rm = revenue_rm * 5300, "
            "ad_cost = ad_cost * 5300"
        )
        conn.execute("ALTER TABLE gmv_entries RENAME COLUMN revenue_rm TO revenue_vnd")
    conn.execute(
        "INSERT OR IGNORE INTO app_meta (key, value) VALUES ('gmv_currency_vnd', '1')"
    )


def _migrate_gmv_end_date(conn) -> None:
    """Thêm cột end_date cho gmv_entries của DB cũ (idempotent).

    Dòng gộp theo kỳ (tuần/tháng) lưu ngày bắt đầu ở `date`, ngày kết thúc
    ở `end_date`; dòng 1 ngày để end_date trống (NULL). Khóa trùng đổi từ
    UNIQUE(product_id, date) sang UNIQUE(product_id, date, end_date) để
    dòng khoảng và dòng ngày đơn cùng ngày bắt đầu không đè nhau — SQLite
    không sửa được UNIQUE tại chỗ nên dựng lại bảng, chép nguyên dữ liệu cũ
    (end_date = NULL). Chạy sau _migrate_gmv_currency_vnd để cột tiền đã
    mang tên revenue_vnd.
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(gmv_entries)").fetchall()}
    if not cols or "end_date" in cols:
        return
    conn.execute(
        "CREATE TABLE gmv_entries_new ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " product_id INTEGER NOT NULL REFERENCES gmv_products(id) ON DELETE CASCADE,"
        " date TEXT NOT NULL,"
        " end_date TEXT,"
        " views INTEGER NOT NULL DEFAULT 0,"
        " clicks INTEGER NOT NULL DEFAULT 0,"
        " conversions INTEGER NOT NULL DEFAULT 0,"
        " revenue_vnd REAL NOT NULL DEFAULT 0,"
        " ad_cost REAL NOT NULL DEFAULT 0,"
        " action_note TEXT DEFAULT '',"
        " updated_by TEXT DEFAULT '',"
        " updated_at TEXT NOT NULL,"
        " UNIQUE (product_id, date, end_date))"
    )
    conn.execute(
        "INSERT INTO gmv_entries_new (id, product_id, date, end_date, views,"
        " clicks, conversions, revenue_vnd, ad_cost, action_note, updated_by,"
        " updated_at)"
        " SELECT id, product_id, date, NULL, views, clicks, conversions,"
        " revenue_vnd, ad_cost, action_note, updated_by, updated_at"
        " FROM gmv_entries"
    )
    conn.execute("DROP TABLE gmv_entries")
    conn.execute("ALTER TABLE gmv_entries_new RENAME TO gmv_entries")


def _migrate_pricing_operating_cost(conn) -> None:
    """Thêm cột operating_cost vào pricing_items của DB cũ (idempotent):
    chi phí vận hành cố định/đơn, nhập tay theo từng sản phẩm."""
    rows = conn.execute("PRAGMA table_info(pricing_items)").fetchall()
    existing = {r["name"] for r in rows}
    if existing and "operating_cost" not in existing:
        conn.execute(
            "ALTER TABLE pricing_items ADD COLUMN operating_cost INTEGER NOT NULL DEFAULT 0"
        )
    if existing and "vat_on_fees_rate" not in existing:
        conn.execute(
            "ALTER TABLE pricing_items ADD COLUMN vat_on_fees_rate REAL NOT NULL DEFAULT 0"
        )


def _migrate_sidebar_grants(conn) -> None:
    """Dịch cột cờ xem sidebar cũ thành grant rows, chạy ĐÚNG MỘT LẦN.

    Ánh xạ (giữ nguyên quyền đang có của user cũ):
    - can_view_products -> grants products + analysis (cả 2 mục từng gác
      bằng cờ này); các cờ module còn lại -> grant cùng tên.
    - checklist + notifications từng mở cho mọi user đã đăng nhập -> cấp
      cho toàn bộ user hiện hữu.
    - Chủ sở hữu nhận đủ mọi grant (dù owner vốn đã bypass).
    Cờ app_meta 'sidebar_grants_migrated' khóa chạy lặp: sau migration, các
    cột can_view_* sidebar CHỈ CÒN LƯU TRỮ, không còn là căn cứ phân quyền
    (form + cổng route đọc bảng user_sidebar_perms). Các cột nội dung
    (can_view_orders, finance, import, export, pii) và cờ vai trò
    (leader/admin, add/edit/delete) vẫn giữ nguyên vai trò cũ.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_meta ("
        "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
    )
    row = conn.execute(
        "SELECT value FROM app_meta WHERE key = 'sidebar_grants_migrated'"
    ).fetchone()
    if row is not None:
        return
    from . import sidebar as _sidebar

    flag_to_grants = {
        "can_view_products": ("products", "analysis"),
        "can_view_seeding": ("seeding",),
        "can_view_daily": ("daily",),
        "can_view_gmv": ("gmv",),
        "can_view_affiliate": ("affiliate",),
        "can_view_tiktok": ("tiktok",),
        "can_view_cskh": ("cskh",),
        "can_view_pricing": ("pricing",),
        "can_view_accounts": ("accounts",),
        "can_view_uni": ("uni",),
    }
    open_to_all = ("checklist", "notifications")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS user_sidebar_perms ("
        "user_id INTEGER NOT NULL, sidebar_id TEXT NOT NULL, "
        "PRIMARY KEY (user_id, sidebar_id))"
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    users = conn.execute("SELECT id, is_owner FROM users").fetchall()
    for u in users:
        uid = u["id"]
        if u["is_owner"]:
            grants = set(_sidebar.all_ids())
        else:
            grants = set(open_to_all)
            vals = conn.execute(
                "SELECT * FROM users WHERE id = ?", (uid,)
            ).fetchone()
            rowmap = dict(vals) if vals is not None else {}
            for flag, gids in flag_to_grants.items():
                if flag in cols and rowmap.get(flag):
                    grants.update(gids)
        for gid in grants:
            conn.execute(
                "INSERT OR IGNORE INTO user_sidebar_perms (user_id, sidebar_id) "
                "VALUES (?, ?)",
                (uid, gid),
            )
    conn.execute(
        "INSERT OR IGNORE INTO app_meta (key, value) "
        "VALUES ('sidebar_grants_migrated', '1')"
    )


def sidebar_grants(user_id: int) -> set:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT sidebar_id FROM user_sidebar_perms WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    return {r["sidebar_id"] for r in rows}


def sidebar_grants_map() -> dict:
    """{user_id: set(sidebar_id)} cho toàn bộ user (dùng ở trang quản lý)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT user_id, sidebar_id FROM user_sidebar_perms"
        ).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["user_id"], set()).add(r["sidebar_id"])
    return out


def sidebar_set_grants(user_id: int, sidebar_ids) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM user_sidebar_perms WHERE user_id = ?", (user_id,))
        for gid in sidebar_ids:
            conn.execute(
                "INSERT OR IGNORE INTO user_sidebar_perms (user_id, sidebar_id) "
                "VALUES (?, ?)",
                (user_id, gid),
            )


# ------------------------------ KPI: nhân sự + loại công việc -----------

KPI_JOB_TYPES_BUILTIN = ("Shopee", "TikTok", "Vận hành", "Kế toán", "Khác")


def kpi_job_types_custom() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM kpi_job_types ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def kpi_job_type_names() -> list:
    """Loại công việc đầy đủ: built-in (luôn có, không xóa được) + tự thêm."""
    names = list(KPI_JOB_TYPES_BUILTIN)
    for t in kpi_job_types_custom():
        if t["name"] not in names:
            names.append(t["name"])
    return names


def kpi_job_type_create(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên loại công việc không được để trống.")
    if name in KPI_JOB_TYPES_BUILTIN:
        raise ValueError(f"Loại '{name}' đã có sẵn, không cần thêm.")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO kpi_job_types (name, created_at) VALUES (?, ?)",
            (name, _utcnow()),
        )
        return cur.lastrowid


def kpi_job_type_rename(type_id: int, new_name: str) -> None:
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Tên loại công việc không được để trống.")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM kpi_job_types WHERE id = ?", (type_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy loại công việc.")
        old = row["name"]
        if new_name in KPI_JOB_TYPES_BUILTIN:
            raise ValueError(f"Loại '{new_name}' đã có sẵn.")
        conn.execute(
            "UPDATE kpi_job_types SET name = ? WHERE id = ?", (new_name, type_id)
        )
        conn.execute(
            "UPDATE kpi_staff SET job_type = ?, updated_at = ? WHERE job_type = ?",
            (new_name, _utcnow(), old),
        )


def kpi_job_type_delete(type_id: int) -> None:
    """Xóa loại tự thêm; bị chặn khi còn nhân sự đang dùng loại đó."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM kpi_job_types WHERE id = ?", (type_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy loại công việc.")
        used = conn.execute(
            "SELECT COUNT(*) AS c FROM kpi_staff WHERE job_type = ?", (row["name"],)
        ).fetchone()["c"]
        if used:
            raise ValueError(
                f"Loại '{row['name']}' đang có {used} nhân sự dùng, "
                "hãy chuyển họ sang loại khác trước khi xóa."
            )
        conn.execute("DELETE FROM kpi_job_types WHERE id = ?", (type_id,))


def kpi_staff_list() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM kpi_staff ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def kpi_staff_create(name: str, job_type: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên nhân sự không được để trống.")
    job_type = (job_type or "").strip() or "Khác"
    if job_type not in kpi_job_type_names():
        raise ValueError(f"Loại công việc '{job_type}' không tồn tại.")
    now = _utcnow()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO kpi_staff (name, job_type, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (name, job_type, now, now),
        )
        return cur.lastrowid


def kpi_staff_delete(staff_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM kpi_staff WHERE id = ?", (staff_id,))


# ------------------------------ kho: loại tài khoản tự thêm --------------

def vault_type_names_custom() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM vault_account_types ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def vault_type_create(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên loại tài khoản không được để trống.")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO vault_account_types (name, created_at) VALUES (?, ?)",
            (name, _utcnow()),
        )
        return cur.lastrowid


def vault_type_rename(type_id: int, new_name: str) -> None:
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("Tên loại tài khoản không được để trống.")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM vault_account_types WHERE id = ?", (type_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy loại tài khoản.")
        old = row["name"]
        conn.execute(
            "UPDATE vault_account_types SET name = ? WHERE id = ?",
            (new_name, type_id),
        )
        conn.execute(
            "UPDATE vault_accounts SET kind = ? "
            "WHERE kind = ? AND category = 'noi_bo'",
            (new_name, old),
        )


def vault_type_delete(type_id: int) -> None:
    """Xóa loại tự thêm; bị chặn khi còn tài khoản nội bộ đang dùng loại đó."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM vault_account_types WHERE id = ?", (type_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy loại tài khoản.")
        used = conn.execute(
            "SELECT COUNT(*) AS c FROM vault_accounts "
            "WHERE kind = ? AND category = 'noi_bo'",
            (row["name"],),
        ).fetchone()["c"]
        if used:
            raise ValueError(
                f"Loại '{row['name']}' đang có {used} tài khoản dùng, "
                "hãy chuyển các tài khoản đó sang loại khác trước khi xóa."
            )
        conn.execute("DELETE FROM vault_account_types WHERE id = ?", (type_id,))


def _migrate_gmv_source(conn) -> None:
    """Thêm cột nguồn cho gmv_entries; dòng cũ coi là nhập tay."""
    rows = conn.execute("PRAGMA table_info(gmv_entries)").fetchall()
    existing = {r["name"] for r in rows}
    if existing and "source" not in existing:
        conn.execute(
            "ALTER TABLE gmv_entries ADD COLUMN "
            "source TEXT NOT NULL DEFAULT 'manual'"
        )


def _migrate_daily_source(conn) -> None:
    """Thêm cột nguồn cho daily_reports của DB cũ (idempotent).

    Dòng cũ coi là nhập tay ('manual') để tiện ích không ghi đè lặng lẽ.
    """
    rows = conn.execute("PRAGMA table_info(daily_reports)").fetchall()
    existing = {r["name"] for r in rows}
    if existing and "source" not in existing:
        conn.execute(
            "ALTER TABLE daily_reports ADD COLUMN "
            "source TEXT NOT NULL DEFAULT 'manual'"
        )


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        _migrate_daily_source(conn)
        _migrate_users_columns(conn)
        _migrate_order_imports_columns(conn)
        _migrate_pricing_operating_cost(conn)
        _migrate_gmv_currency_vnd(conn)
        _migrate_gmv_end_date(conn)
        _migrate_gmv_source(conn)
        _migrate_sidebar_grants(conn)
    pricing_seed_settings()
    cskh_seed_defaults()
    # Import trễ để tránh vòng lặp module (checklist.py dùng database.py).
    from . import checklist

    checklist.seed_defaults()


# ------------------------------ products ----------------------------------


def _clean_product(d: dict, for_insert: bool = False) -> dict:
    data = {k: v for k, v in d.items() if k in PRODUCT_COLUMNS and k != "id"}
    if for_insert:
        data.setdefault("status", "active")
    data["updated_at"] = _utcnow()
    return data


def create_product(d: dict) -> int:
    data = _clean_product(d, for_insert=True)
    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO products ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def get_product(product_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    return dict(row) if row is not None else None


_VALID_SORTS = {"name", "selling_price", "profit", "margin", "score", "updated_at"}


def _sort_value(item: dict, sort: str):
    if sort == "name":
        return item["product"]["name"] or ""
    if sort == "selling_price":
        return item["product"]["selling_price"]
    if sort == "profit":
        return item["calc"]["profit"]
    if sort == "margin":
        return item["calc"]["margin"]
    if sort == "score":
        return item["score"]["score"]
    return item["product"]["updated_at"] or ""


def list_products(
    q: str | None = None,
    category: str | None = None,
    status: str | None = None,
    sort: str = "updated_at",
    dir: str = "desc",
) -> list:
    if sort not in _VALID_SORTS:
        sort = "updated_at"
    reverse = (dir or "desc").lower() != "asc"
    clauses: list[str] = []
    params: list = []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(name LIKE ? ESCAPE '\\' OR sku LIKE ? ESCAPE '\\')")
        params.extend([like, like])
    if category:
        clauses.append("category = ?")
        params.append(category)
    if status:
        clauses.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM products"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    items = [analyze_product(dict(r)) for r in rows]
    with_value = [it for it in items if _sort_value(it, sort) is not None]
    without_value = [it for it in items if _sort_value(it, sort) is None]
    with_value.sort(key=lambda it: _sort_value(it, sort), reverse=reverse)
    return with_value + without_value


def update_product(product_id: int, d: dict) -> dict | None:
    data = _clean_product(d)
    if not data:
        return get_product(product_id)
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE products SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            [*data.values(), product_id],
        )
        if cur.rowcount == 0:
            return None
    return get_product(product_id)


def delete_product(product_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        return cur.rowcount > 0


def clear_demo() -> int:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM products WHERE is_demo = 1")
        return cur.rowcount


def distinct_categories() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT category FROM products "
            "WHERE category IS NOT NULL AND category != '' ORDER BY category"
        ).fetchall()
    return [r["category"] for r in rows]


# ------------------------------- users ------------------------------------


def count_users() -> int:
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
    return row["c"]


def _clean_user(d: dict) -> dict:
    return {k: v for k, v in d.items() if k in USER_COLUMNS and k != "id"}


def create_user(d: dict) -> int:
    data = _clean_user(d)
    data["created_at"] = _utcnow()
    data["updated_at"] = _utcnow()
    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO users ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def get_user(user_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row is not None else None


def get_user_by_username(username: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    return dict(row) if row is not None else None


def list_users() -> list:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY is_owner DESC, id ASC").fetchall()
    return [dict(r) for r in rows]


def update_user(user_id: int, d: dict) -> dict | None:
    data = _clean_user(d)
    if not data:
        return get_user(user_id)
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE users SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            [*data.values(), user_id],
        )
        if cur.rowcount == 0:
            return None
    return get_user(user_id)


def delete_user(user_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount > 0


# ------------------------------ sessions ----------------------------------


def create_session(token: str, user_id: int, expires_at: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at, revoked)"
            " VALUES (?, ?, ?, ?, 0)",
            (token, user_id, _utcnow(), expires_at),
        )


def get_session(token: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE token = ?", (token,)).fetchone()
    return dict(row) if row is not None else None


def revoke_user_sessions(user_id: int) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (user_id,))


def delete_session(token: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


# --------------------------- lesson progress ------------------------------


def get_learned_lessons(user_id: int) -> set:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT lesson_id FROM lesson_progress WHERE user_id = ? AND learned = 1",
            (user_id,),
        ).fetchall()
    return {r["lesson_id"] for r in rows}


def set_lesson_learned(user_id: int, lesson_id: str, learned: bool) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO lesson_progress (user_id, lesson_id, learned, updated_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(user_id, lesson_id) DO UPDATE SET learned = ?, updated_at = ?",
            (user_id, lesson_id, 1 if learned else 0, _utcnow(), 1 if learned else 0, _utcnow()),
        )


# --------------------------- gmv max shopee -------------------------------


def gmv_list_products() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT p.id, p.name, p.created_at,"
            " COUNT(e.id) AS entry_count, MAX(e.updated_at) AS last_entry_at"
            " FROM gmv_products p LEFT JOIN gmv_entries e ON e.product_id = p.id"
            " GROUP BY p.id ORDER BY p.id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def gmv_get_product(product_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM gmv_products WHERE id = ?", (product_id,)).fetchone()
    return dict(row) if row is not None else None


def gmv_create_product(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên sản phẩm không được trống.")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO gmv_products (name, created_at) VALUES (?, ?)", (name, _utcnow())
        )
        product_id = cur.lastrowid
    _invalidate_ceo_caches()
    return product_id


def gmv_rename_product(product_id: int, name: str) -> dict | None:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên sản phẩm không được trống.")
    with get_conn() as conn:
        cur = conn.execute("UPDATE gmv_products SET name = ? WHERE id = ?", (name, product_id))
        if cur.rowcount == 0:
            return None
    _invalidate_ceo_caches()
    return gmv_get_product(product_id)


def gmv_delete_product(product_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM gmv_products WHERE id = ?", (product_id,))
        deleted = cur.rowcount > 0
    if deleted:
        _invalidate_ceo_caches()
    return deleted


def gmv_list_entries(product_id: int) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM gmv_entries WHERE product_id = ?"
            " ORDER BY date ASC, end_date ASC", (product_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def gmv_all_entries() -> list:
    """Toàn bộ entry GMV trong 1 query, sắp theo product rồi ngày tăng dần.

    Dùng cho trang tổng hợp (Dashboard CEO) để khỏi query theo từng sản
    phẩm: thứ tự trong mỗi sản phẩm khớp gmv_list_entries (date ASC).
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM gmv_entries ORDER BY product_id ASC, date ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def gmv_get_entry(entry_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM gmv_entries WHERE id = ?", (entry_id,)).fetchone()
    return dict(row) if row is not None else None


def gmv_last_updated(product_id: int) -> str | None:
    """Mốc thay đổi mới nhất (dùng cho polling)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT MAX(updated_at) AS m FROM ("
            " SELECT updated_at FROM gmv_entries WHERE product_id = ?"
            " UNION ALL SELECT created_at FROM gmv_products WHERE id = ?)",
            (product_id, product_id),
        ).fetchone()
    return row["m"] if row is not None else None


def _invalidate_ceo_caches() -> None:
    """Sau khi ghi dữ liệu nguồn (GMV / Báo cáo ngày): xoá cache tổng hợp
    của trang CEO để số liệu mới hiện ngay. Import trễ tránh vòng lặp
    module (ceo.py dùng database.py)."""
    from . import ceo

    ceo.invalidate_caches()


def gmv_upsert_entry(product_id: int, data: dict, updated_by: str, source: str = "manual") -> tuple:
    """Thêm dòng theo ngày/khoảng ngày; trùng sản phẩm + ngày đầu + ngày
    cuối thì cập nhật. Dòng khoảng (end_date có giá trị) và dòng ngày đơn
    (end_date trống) cùng ngày bắt đầu là hai dòng khác nhau, không đè
    nhau. Trả về (entry, created)."""
    now = _utcnow()
    end_date = data.get("end_date") or None
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM gmv_entries WHERE product_id = ? AND date = ?"
            " AND end_date IS ?",
            (product_id, data["date"], end_date),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE gmv_entries SET views = ?, clicks = ?, conversions = ?,"
                " revenue_vnd = ?, ad_cost = ?, action_note = ?, source = ?,"
                " updated_by = ?, updated_at = ? WHERE id = ?",
                (
                    data["views"],
                    data["clicks"],
                    data["conversions"],
                    data["revenue_vnd"],
                    data["ad_cost"],
                    data["action_note"],
                    source,
                    updated_by,
                    now,
                    existing["id"],
                ),
            )
            entry_id = existing["id"]
            created = False
        else:
            cur = conn.execute(
                "INSERT INTO gmv_entries (product_id, date, end_date, views, clicks,"
                " conversions, revenue_vnd, ad_cost, action_note, source, updated_by,"
                " updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    product_id,
                    data["date"],
                    end_date,
                    data["views"],
                    data["clicks"],
                    data["conversions"],
                    data["revenue_vnd"],
                    data["ad_cost"],
                    data["action_note"],
                    source,
                    updated_by,
                    now,
                ),
            )
            entry_id = cur.lastrowid
            created = True
        row = conn.execute("SELECT * FROM gmv_entries WHERE id = ?", (entry_id,)).fetchone()
    _invalidate_ceo_caches()
    return dict(row), created


def gmv_update_entry(
    entry_id: int, data: dict, updated_by: str, source: str = "manual"
) -> dict | None:
    """Sửa dòng theo id. Raise sqlite3.IntegrityError nếu đổi ngày gây trùng.

    Kiểm trùng tường minh theo (product_id, date, end_date): UNIQUE của
    SQLite coi NULL là khác nhau nên không tự chặn hai dòng ngày đơn
    (end_date trống) cùng ngày."""
    end_date = data.get("end_date") or None
    with get_conn() as conn:
        current = conn.execute(
            "SELECT product_id FROM gmv_entries WHERE id = ?", (entry_id,)
        ).fetchone()
        if current is None:
            return None
        conflict = conn.execute(
            "SELECT id FROM gmv_entries WHERE product_id = ? AND date = ?"
            " AND end_date IS ? AND id != ?",
            (current["product_id"], data["date"], end_date, entry_id),
        ).fetchone()
        if conflict is not None:
            raise sqlite3.IntegrityError(
                "UNIQUE constraint failed: gmv_entries.product_id,"
                " gmv_entries.date, gmv_entries.end_date"
            )
        cur = conn.execute(
            "UPDATE gmv_entries SET date = ?, end_date = ?, views = ?, clicks = ?,"
            " conversions = ?, revenue_vnd = ?, ad_cost = ?, action_note = ?,"
            " source = ?, updated_by = ?, updated_at = ? WHERE id = ?",
            (
                data["date"],
                data.get("end_date") or None,
                data["views"],
                data["clicks"],
                data["conversions"],
                data["revenue_vnd"],
                data["ad_cost"],
                data["action_note"],
                source,
                updated_by,
                _utcnow(),
                entry_id,
            ),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM gmv_entries WHERE id = ?", (entry_id,)).fetchone()
    result = dict(row) if row is not None else None
    if result is not None:
        _invalidate_ceo_caches()
    return result


def gmv_delete_entry(entry_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM gmv_entries WHERE id = ?", (entry_id,))
        ok = cur.rowcount > 0
    if ok:
        _invalidate_ceo_caches()
    return ok


def gmv_get_entry_by_product_date(product_id: int, date: str) -> dict | None:
    """Dòng NGÀY ĐƠN của sản phẩm tại ngày đó (end_date trống) — đường nạp
    tiện ích/Excel chỉ đụng dòng ngày đơn, không lấy nhầm dòng khoảng."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM gmv_entries WHERE product_id = ? AND date = ?"
            " AND end_date IS NULL",
            (product_id, date),
        ).fetchone()
    return dict(row) if row is not None else None


# --------------------------- app_meta dùng chung ---------------------------
# Cặp key/value nhỏ cho cấu hình module (vd hồ sơ LenaMuse dạng JSON).
# CREATE TABLE IF NOT EXISTS ở mỗi lần chạm để DB local cũ chưa có bảng
# vẫn chạy, không cần migration riêng và không đụng dữ liệu hiện hữu.


def app_meta_get(key: str) -> str | None:
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
        row = conn.execute(
            "SELECT value AS meta_value FROM app_meta WHERE key = ?", (key,)
        ).fetchone()
    return row["meta_value"] if row is not None else None


def app_meta_set(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# --------------------- kết nối tiện ích Chrome ---------------------------
# Mã kết nối duy nhất để tiện ích Chrome gửi số liệu vào app (header
# X-Apyko-Token). Lưu trong app_meta; chỉ chủ shop xem/tạo lại được ở
# tầng route. Tạo lại = ghi đè, mã cũ hết hiệu lực ngay.

_EXTENSION_TOKEN_KEY = "extension_import_token"


def extension_token_get_or_create() -> str:
    """Lấy mã kết nối hiện tại; chưa có thì tạo mới (secrets.token_urlsafe)."""
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO app_meta (key, value) VALUES (?, ?)",
            (_EXTENSION_TOKEN_KEY, secrets.token_urlsafe(32)),
        )
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key = ?", (_EXTENSION_TOKEN_KEY,)
        ).fetchone()
    return row["value"] if row is not None else ""


def extension_token_regenerate() -> str:
    """Tạo mã kết nối mới, ghi đè mã cũ (mã cũ hết hiệu lực ngay)."""
    token = secrets.token_urlsafe(32)
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_EXTENSION_TOKEN_KEY, token),
        )
    return token


def extension_token_valid(candidate: str | None) -> bool:
    """Kiểm tra mã tiện ích gửi lên. Chưa có mã nào trong DB -> False."""
    if not candidate:
        return False
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_meta ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')"
        )
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key = ?", (_EXTENSION_TOKEN_KEY,)
        ).fetchone()
    if row is None or not row["value"]:
        return False
    return hmac.compare_digest(str(candidate), str(row["value"]))


def import_audit_log_add(
    source: str, kind: str, created: int, updated: int, skipped: int, detail: str = ""
) -> None:
    """Nhật ký nạp số liệu từ nguồn ngoài (tiện ích Chrome...)."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO import_audit_log"
            " (source, kind, created_count, updated_count, skipped_count, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (source, kind, created, updated, skipped, detail, _utcnow()),
        )


def import_audit_log_list(limit: int = 30) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM import_audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ----------------- snapshot đơn chờ gửi + phí từng đơn -------------------
# Dữ liệu tiện ích Chrome gửi về. Snapshot đơn chờ: mỗi shop chỉ giữ ảnh
# chụp MỚI NHẤT (gửi lại thay ảnh cũ, đơn đã gửi đi tự biến mất khỏi
# snapshot). Phí từng đơn: cập nhật theo (shop, mã đơn), không nhân đôi.
# Không lưu PII người mua ở hai bảng này.


def _ensure_extension_tables(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pending_order_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            received_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'extension'
        );
        CREATE TABLE IF NOT EXISTS pending_order_lines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_id INTEGER NOT NULL
                REFERENCES pending_order_snapshots(id) ON DELETE CASCADE,
            shop TEXT NOT NULL,
            order_id TEXT NOT NULL,
            sku TEXT NOT NULL DEFAULT '',
            qty INTEGER NOT NULL DEFAULT 1,
            color TEXT NOT NULL DEFAULT '',
            size TEXT NOT NULL DEFAULT '',
            variation TEXT NOT NULL DEFAULT '',
            product_name TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS order_fee_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shop TEXT NOT NULL,
            order_id TEXT NOT NULL,
            payment_date TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '',
            payment_method TEXT NOT NULL DEFAULT '',
            table_amount INTEGER,
            fees_json TEXT NOT NULL DEFAULT '{}',
            note TEXT NOT NULL DEFAULT '',
            extracted_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            UNIQUE (shop, order_id)
        );
        """
    )


def pending_snapshot_replace(shop: str, captured_at: str, lines: list) -> dict:
    """Thay snapshot đơn chờ bằng ảnh chụp mới hơn; bản cũ hơn bị bỏ qua."""
    now = _utcnow()
    with get_conn() as conn:
        _ensure_extension_tables(conn)
        latest = conn.execute(
            "SELECT * FROM pending_order_snapshots WHERE shop = ?"
            " ORDER BY captured_at DESC, id DESC LIMIT 1",
            (shop,),
        ).fetchone()
        if latest is not None and str(latest["captured_at"]) > captured_at:
            count = conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(qty), 0) AS pairs"
                " FROM pending_order_lines WHERE snapshot_id = ?",
                (latest["id"],),
            ).fetchone()
            return {
                "snapshot_id": latest["id"],
                "shop": shop,
                "captured_at": latest["captured_at"],
                "received_at": latest["received_at"],
                "orders": 0,
                "lines": int(count["c"] or 0),
                "pairs": int(count["pairs"] or 0),
                "stale_skipped": True,
            }
        old = conn.execute(
            "SELECT id FROM pending_order_snapshots WHERE shop = ?", (shop,)
        ).fetchall()
        for row in old:
            conn.execute(
                "DELETE FROM pending_order_lines WHERE snapshot_id = ?",
                (row["id"],),
            )
        conn.execute(
            "DELETE FROM pending_order_snapshots WHERE shop = ?", (shop,)
        )
        cur = conn.execute(
            "INSERT INTO pending_order_snapshots"
            " (shop, captured_at, received_at, source) VALUES (?, ?, ?, 'extension')",
            (shop, captured_at, now),
        )
        snapshot_id = cur.lastrowid
        for line in lines:
            conn.execute(
                "INSERT INTO pending_order_lines"
                " (snapshot_id, shop, order_id, sku, qty, color, size,"
                "  variation, product_name)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot_id, shop, line["order_id"], line["sku"],
                    line["qty"], line["color"], line["size"],
                    line["variation"], line["product_name"],
                ),
            )
    return {
        "snapshot_id": snapshot_id,
        "shop": shop,
        "captured_at": captured_at,
        "received_at": now,
        "orders": len({line["order_id"] for line in lines}),
        "lines": len(lines),
        "pairs": sum(line["qty"] for line in lines),
        "stale_skipped": False,
    }


def pending_snapshot_latest(shop: str) -> dict | None:
    with get_conn() as conn:
        _ensure_extension_tables(conn)
        snap = conn.execute(
            "SELECT * FROM pending_order_snapshots WHERE shop = ?"
            " ORDER BY id DESC LIMIT 1",
            (shop,),
        ).fetchone()
        if snap is None:
            return None
        rows = conn.execute(
            "SELECT * FROM pending_order_lines WHERE snapshot_id = ?"
            " ORDER BY sku, color, size, order_id",
            (snap["id"],),
        ).fetchall()
    return {"snapshot": dict(snap), "lines": [dict(r) for r in rows]}


def order_fees_upsert_many(shop: str, records: list, extracted_at: str) -> tuple:
    """Lưu/cập nhật phí theo (shop, mã đơn).

    Bản lấy phí cũ hơn bản đã lưu cho cùng đơn bị bỏ qua.
    Trả về (created, updated, stale_skipped).
    """
    now = _utcnow()
    created = updated = stale_skipped = 0
    with get_conn() as conn:
        _ensure_extension_tables(conn)
        for record in records:
            existing = conn.execute(
                "SELECT id, extracted_at FROM order_fee_records"
                " WHERE shop = ? AND order_id = ?",
                (shop, record["order_id"]),
            ).fetchone()
            if existing is not None and str(existing["extracted_at"] or "") > extracted_at:
                stale_skipped += 1
                continue
            values = (
                record["payment_date"], record["status"],
                record["payment_method"], record["table_amount"],
                json.dumps(record["fees"], ensure_ascii=False),
                record["note"], extracted_at, now,
            )
            if existing is not None:
                conn.execute(
                    "UPDATE order_fee_records SET payment_date = ?, status = ?,"
                    " payment_method = ?, table_amount = ?, fees_json = ?,"
                    " note = ?, extracted_at = ?, updated_at = ? WHERE id = ?",
                    (*values, existing["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO order_fee_records"
                    " (shop, order_id, payment_date, status, payment_method,"
                    "  table_amount, fees_json, note, extracted_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (shop, record["order_id"], *values),
                )
                created += 1
    return created, updated, stale_skipped


def order_fees_list(shop: str) -> list:
    with get_conn() as conn:
        _ensure_extension_tables(conn)
        rows = conn.execute(
            "SELECT * FROM order_fee_records WHERE shop = ?"
            " ORDER BY payment_date DESC, order_id",
            (shop,),
        ).fetchall()
    out = []
    for row in rows:
        record = dict(row)
        try:
            record["fees"] = json.loads(record.pop("fees_json") or "{}")
        except ValueError:
            record["fees"] = {}
        out.append(record)
    return out


# --------------------------- báo cáo ngày -------------------------------


DAILY_COLUMNS = [
    "rev_product",
    "rev_live",
    "rev_video",
    "rev_aff_link",
    "rev_affiliate",
    "ad_gmv",
    "ad_cost",
    "aov",
    "conv_rate",
    "note",
]


def daily_list() -> list:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM daily_reports ORDER BY date DESC").fetchall()
    return [dict(r) for r in rows]


def daily_get(report_date: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM daily_reports WHERE date = ?", (report_date,)).fetchone()
    return dict(row) if row is not None else None


def daily_upsert(data: dict, updated_by: str, source: str = "manual") -> tuple:
    """Nhập báo cáo theo ngày; ngày đã tồn tại thì cập nhật. Trả về (entry, created).

    source: 'manual' (nhập tay), 'file' (nạp Excel/CSV), 'extension'
    (tiện ích Chrome). Quy tắc xung đột nguồn nằm ở tầng route import.
    """
    now = _utcnow()
    values = [data.get(c, 0 if c != "note" else "") for c in DAILY_COLUMNS]
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM daily_reports WHERE date = ?", (data["date"],)
        ).fetchone()
        if existing is not None:
            conn.execute(
                f"UPDATE daily_reports SET {', '.join(f'{c} = ?' for c in DAILY_COLUMNS)},"
                " source = ?, updated_by = ?, updated_at = ? WHERE id = ?",
                (*values, source, updated_by, now, existing["id"]),
            )
            entry_id = existing["id"]
            created = False
        else:
            cols = ", ".join(
                ["date", *DAILY_COLUMNS, "source", "updated_by", "updated_at"]
            )
            placeholders = ", ".join("?" for _ in range(len(DAILY_COLUMNS) + 4))
            cur = conn.execute(
                f"INSERT INTO daily_reports ({cols}) VALUES ({placeholders})",
                (data["date"], *values, source, updated_by, now),
            )
            entry_id = cur.lastrowid
            created = True
        row = conn.execute("SELECT * FROM daily_reports WHERE id = ?", (entry_id,)).fetchone()
    _invalidate_ceo_caches()
    return dict(row), created


def daily_delete(report_date: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM daily_reports WHERE date = ?", (report_date,))
        ok = cur.rowcount > 0
    if ok:
        _invalidate_ceo_caches()
    return ok


def gmv_seed_defaults() -> int:
    """Tạo sẵn 5 sản phẩm rỗng khi bảng đang trống hoàn toàn.

    Không seed lại khi đã có dữ liệu (tránh trùng). Trả về số sản phẩm đã tạo.
    """
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM gmv_products").fetchone()
        if row["c"] > 0:
            return 0
        now = _utcnow()
        for name in GMV_SEED_PRODUCTS:
            conn.execute(
                "INSERT OR IGNORE INTO gmv_products (name, created_at) VALUES (?, ?)",
                (name, now),
            )
    return len(GMV_SEED_PRODUCTS)


# --------------------------- daily checklist ------------------------------
# CRUD thuần cho module Daily Checklist. Logic nghiệp vụ (tạo việc theo
# ngày, trạng thái hiển thị, nhắc hạn, thống kê) nằm ở app/checklist.py.


def shop_list() -> list:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM shops ORDER BY id ASC").fetchall()
    return [dict(r) for r in rows]


def shop_get(shop_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM shops WHERE id = ?", (shop_id,)).fetchone()
    return dict(row) if row is not None else None


def shop_create(name: str) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên shop không được trống.")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO shops (name, created_at) VALUES (?, ?)", (name, _utcnow())
        )
        return cur.lastrowid


def shop_rename(shop_id: int, name: str) -> dict | None:
    name = (name or "").strip()
    if not name:
        raise ValueError("Tên shop không được trống.")
    with get_conn() as conn:
        cur = conn.execute("UPDATE shops SET name = ? WHERE id = ?", (name, shop_id))
        if cur.rowcount == 0:
            return None
    return shop_get(shop_id)


def shop_ref_count(shop_id: int) -> int:
    """Số template/item đang tham chiếu shop (để chặn xóa shop đang dùng)."""
    with get_conn() as conn:
        a = conn.execute(
            "SELECT COUNT(*) AS c FROM checklist_templates WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        b = conn.execute(
            "SELECT COUNT(*) AS c FROM checklist_items WHERE shop_id = ?", (shop_id,)
        ).fetchone()
    return (a["c"] or 0) + (b["c"] or 0)


def shop_delete(shop_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM shops WHERE id = ?", (shop_id,))
        return cur.rowcount > 0


CL_TEMPLATE_COLUMNS = [
    "group_name",
    "title",
    "sort",
    "due_time",
    "assignee_id",
    "shop_id",
    "is_active",
]


def cl_template_list() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM checklist_templates ORDER BY sort ASC, id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def cl_template_get(template_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM checklist_templates WHERE id = ?", (template_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def cl_template_create(d: dict) -> int:
    data = {k: v for k, v in d.items() if k in CL_TEMPLATE_COLUMNS}
    data["created_at"] = _utcnow()
    data["updated_at"] = _utcnow()
    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO checklist_templates ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def cl_template_update(template_id: int, d: dict) -> dict | None:
    data = {k: v for k, v in d.items() if k in CL_TEMPLATE_COLUMNS}
    if not data:
        return cl_template_get(template_id)
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE checklist_templates SET {', '.join(f'{k} = ?' for k in data)}"
            " WHERE id = ?",
            [*data.values(), template_id],
        )
        if cur.rowcount == 0:
            return None
    return cl_template_get(template_id)


def cl_template_delete(template_id: int) -> bool:
    """Xóa mẫu việc; các item đã tạo từ mẫu này được giữ nguyên."""
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM checklist_templates WHERE id = ?", (template_id,))
        return cur.rowcount > 0


def cl_item_list(
    date_str: str,
    assignee_id: int | None = None,
    shop_id: int | None = None,
    status: str | None = None,
) -> list:
    clauses = ["date = ?"]
    params: list = [date_str]
    if assignee_id is not None:
        clauses.append("assignee_id = ?")
        params.append(assignee_id)
    if shop_id is not None:
        clauses.append("shop_id = ?")
        params.append(shop_id)
    if status:
        clauses.append("status = ?")
        params.append(status)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM checklist_items WHERE "
            + " AND ".join(clauses)
            + " ORDER BY sort ASC, id ASC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def cl_item_get(item_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM checklist_items WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row is not None else None


def cl_item_count(date_str: str) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM checklist_items WHERE date = ?", (date_str,)
        ).fetchone()
    return row["c"]


CL_ITEM_UPDATE_COLUMNS = [
    "status",
    "note",
    "completed_by",
    "completed_at",
    "assignee_id",
    "shop_id",
    "due_notified_at",
    "last_reminder_at",
    "reminder_count",
]


def cl_item_update(item_id: int, d: dict) -> dict | None:
    data = {k: v for k, v in d.items() if k in CL_ITEM_UPDATE_COLUMNS}
    if not data:
        return cl_item_get(item_id)
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE checklist_items SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            [*data.values(), item_id],
        )
        if cur.rowcount == 0:
            return None
    _invalidate_ceo_caches()
    return cl_item_get(item_id)


def cl_setting_get_all() -> dict:
    with get_conn() as conn:
        # Alias bắt buộc: libsql/Turso trả tên cột "key" thành "KEY" (từ khóa)
        # nên đọc r["key"] sẽ KeyError trên Turso dù SQLite local chạy đúng.
        rows = conn.execute(
            "SELECT key AS setting_key, value AS setting_value"
            " FROM checklist_settings"
        ).fetchall()
    return {r["setting_key"]: r["setting_value"] for r in rows}


def cl_setting_set(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO checklist_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, value, value),
        )


def notif_create(user_id: int, item_id, title: str, body: str, link: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO notifications (user_id, item_id, title, body, link, is_read,"
            " created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
            (user_id, item_id, title, body, link, _utcnow()),
        )
        return cur.lastrowid


def notif_list(user_id: int, limit: int = 100) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def notif_get(notif_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM notifications WHERE id = ?", (notif_id,)).fetchone()
    return dict(row) if row is not None else None


def notif_unread_count(user_id: int) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM notifications WHERE user_id = ? AND is_read = 0",
            (user_id,),
        ).fetchone()
    return row["c"]


def notif_mark_read(notif_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        return cur.rowcount > 0


def notif_mark_all_read(user_id: int) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
            (user_id,),
        )
        return cur.rowcount


# ------------------------------ định giá sản phẩm ---------------------------
# Các % trong pricing_items / pricing_settings lưu dạng THẬP PHÂN như file
# Excel gốc (0.06 = 6%); chuyển đổi % người dùng <-> thập phân nằm trọn ở
# app/pricing.py (validate_pricing_payload / settings_to_user_view).

PRICING_ITEM_COLUMNS = [
    "id",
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
    "operating_cost",
    "ads_rate",
    "tax_rate",
    "vat_on_fees_rate",
    "created_by",
    "created_at",
    "updated_at",
]

# Tham số mặc định từ sheet "Tham số mặc định" của file "Dự tính giá bán":
# phí thanh toán 6%, Voucher Xtra 0% (trần 50.000đ), Affiliate 0%,
# Pi Ship 2.700đ/đơn, hạ tầng 3.000đ/đơn, thuế khấu trừ 1,5%.
PRICING_SETTING_DEFAULTS = {
    "pay_rate": "0.06",
    "voucher_rate": "0.0",
    "voucher_cap": "50000",
    "affiliate_rate": "0.0",
    "ads_rate": "0.0",
    "pi_ship": "2700",
    "infra_fee": "3000",
    "operating_cost": "0",
    "tax_rate": "0.015",
    "vat_on_fees_rate": "0.0",
}


def pricing_seed_settings() -> None:
    """Gieo 9 tham số mặc định nếu bảng pricing_settings còn thiếu (idempotent)."""
    with get_conn() as conn:
        for key, value in PRICING_SETTING_DEFAULTS.items():
            conn.execute(
                "INSERT OR IGNORE INTO pricing_settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def pricing_setting_get_all() -> dict:
    with get_conn() as conn:
        # Alias bắt buộc như cl_setting_get_all: libsql/Turso trả tên cột
        # "key" thành "KEY" nên đọc r["key"] sẽ KeyError trên Turso.
        rows = conn.execute(
            "SELECT key AS setting_key, value AS setting_value FROM pricing_settings"
        ).fetchall()
    return {r["setting_key"]: r["setting_value"] for r in rows}


def pricing_setting_set(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO pricing_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, value, value),
        )


def _clean_pricing_item(d: dict, for_insert: bool = False) -> dict:
    data = {k: v for k, v in d.items() if k in PRICING_ITEM_COLUMNS and k != "id"}
    if not for_insert:
        # Người tạo + thời điểm tạo không đổi khi sửa.
        data.pop("created_by", None)
        data.pop("created_at", None)
    data["updated_at"] = _utcnow()
    return data


def pricing_item_create(d: dict, created_by: str = "") -> int:
    data = _clean_pricing_item(d, for_insert=True)
    data["created_by"] = created_by
    data["created_at"] = _utcnow()
    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO pricing_items ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def pricing_item_get(item_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM pricing_items WHERE id = ?", (item_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def pricing_item_list() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM pricing_items ORDER BY updated_at DESC, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def pricing_item_update(item_id: int, d: dict) -> dict | None:
    data = _clean_pricing_item(d)
    if not data:
        return pricing_item_get(item_id)
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE pricing_items SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?",
            [*data.values(), item_id],
        )
        if cur.rowcount == 0:
            return None
    return pricing_item_get(item_id)


def pricing_item_delete(item_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM pricing_items WHERE id = ?", (item_id,))
        return cur.rowcount > 0


# ------------------------------ mẫu trả lời CSKH ------------------------------
# Thư viện mẫu chăm sóc khách hàng: nhân viên sao chép nhanh khi chat với
# khách. Biến giữ chỗ trong nội dung: {ten_khach}, {ma_don}, {san_pham}
# (người dùng tự thay khi dán sang kênh chat — app không tự điền).

CSKH_COLUMNS = ["id", "title", "category", "content", "updated_by", "updated_at"]

# 6 mẫu khởi đầu TRUNG TÍNH — chỉ gieo khi bảng trống, chủ shop sửa/xóa tùy ý.
CSKH_SEED_TEMPLATES = [
    {
        "title": "Chào khách, hỏi nhu cầu",
        "category": "Chào hỏi",
        "content": (
            "Chào {ten_khach}, shop cảm ơn bạn đã quan tâm đến {san_pham}. "
            "Bạn cần shop tư vấn thêm điều gì ạ?"
        ),
    },
    {
        "title": "Xin mã đơn để kiểm tra",
        "category": "Tra cứu đơn",
        "content": (
            "Dạ {ten_khach} cho shop xin mã đơn hàng để shop kiểm tra "
            "tình trạng đơn cho bạn nhé."
        ),
    },
    {
        "title": "Hẹn giao lại",
        "category": "Vận chuyển",
        "content": (
            "Dạ đơn {ma_don} của {ten_khach} chưa giao thành công, shop đã "
            "hẹn đơn vị vận chuyển giao lại cho bạn. Bạn để ý điện thoại "
            "giúp shop nhé."
        ),
    },
    {
        "title": "Hướng dẫn đổi / trả hàng",
        "category": "Đổi trả / bảo hành",
        "content": (
            "Dạ shop hỗ trợ đổi/trả cho đơn {ma_don} ạ. {ten_khach} gửi giúp "
            "shop hình ảnh hoặc video sản phẩm lúc nhận hàng để shop xử lý "
            "nhanh nhất cho bạn nhé."
        ),
    },
    {
        "title": "Cảm ơn sau khi mua",
        "category": "Sau mua",
        "content": (
            "Shop cảm ơn {ten_khach} đã ủng hộ {san_pham}. Chúc bạn dùng "
            "sản phẩm thật hài lòng ạ!"
        ),
    },
    {
        "title": "Xin đánh giá 5 sao",
        "category": "Đánh giá",
        "content": (
            "Dạ nếu {ten_khach} hài lòng với {san_pham}, bạn cho shop xin "
            "đánh giá 5 sao để shop có thêm động lực nhé. Shop cảm ơn bạn "
            "nhiều ạ!"
        ),
    },
]


def cskh_seed_defaults() -> int:
    """Gieo 6 mẫu CSKH khởi đầu CHỈ khi bảng đang trống. Trả số mẫu đã gieo."""
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM cskh_templates").fetchone()
        if row["c"]:
            return 0
        now = _utcnow()
        for tpl in CSKH_SEED_TEMPLATES:
            conn.execute(
                "INSERT INTO cskh_templates (title, category, content, updated_by,"
                " updated_at) VALUES (?, ?, ?, '', ?)",
                (tpl["title"], tpl["category"], tpl["content"], now),
            )
        return len(CSKH_SEED_TEMPLATES)


def cskh_list(q: str | None = None) -> list:
    """Danh sách mẫu CSKH; `q` lọc theo tiêu đề/danh mục/nội dung (LIKE)."""
    sql = "SELECT * FROM cskh_templates"
    params: list = []
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += (
            " WHERE (title LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\'"
            " OR content LIKE ? ESCAPE '\\')"
        )
        params.extend([like, like, like])
    sql += " ORDER BY category ASC, title ASC, id ASC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def cskh_get(template_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM cskh_templates WHERE id = ?", (template_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def cskh_upsert(d: dict, updated_by: str = "") -> int:
    """Thêm mới hoặc cập nhật mẫu CSKH (theo "id" nếu có). Trả về id của mẫu."""
    data = {k: v for k, v in d.items() if k in CSKH_COLUMNS and k != "id"}
    data["updated_by"] = updated_by
    data["updated_at"] = _utcnow()
    template_id = d.get("id")
    with get_conn() as conn:
        if template_id:
            cur = conn.execute(
                f"UPDATE cskh_templates SET {', '.join(f'{k} = ?' for k in data)}"
                " WHERE id = ?",
                [*data.values(), template_id],
            )
            if cur.rowcount:
                return int(template_id)
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        cur = conn.execute(
            f"INSERT INTO cskh_templates ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def cskh_delete(template_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM cskh_templates WHERE id = ?", (template_id,))
        return cur.rowcount > 0


# ------------------------------ affiliate tracker ------------------------------
# Bảng theo dõi link tiếp thị liên kết (thiết kế §6 của chủ shop): số liệu
# TÍCH LŨY theo từng link, nhập tay từ báo cáo của nền tảng (Shopee
# Affiliate, TikTok Shop...). commission_received là con số sự thật cuối
# cùng; CVR/EPC do server tính ở app/affiliate.py, không lưu xuống DB.

AFFILIATE_COLUMNS = [
    "id",
    "product_name",
    "platform",
    "affiliate_link",
    "sub_id",
    "commission_rate",
    "clicks",
    "orders",
    "commission_estimated",
    "commission_received",
    "data_source",
    "note",
    "updated_by",
    "updated_at",
]


def affiliate_list(q: str | None = None, platform: str | None = None) -> list:
    """Danh sách link affiliate; `q` lọc theo tên sản phẩm hoặc Sub ID."""
    clauses: list[str] = []
    params: list = []
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(product_name LIKE ? ESCAPE '\\' OR sub_id LIKE ? ESCAPE '\\')")
        params.extend([like, like])
    if platform:
        clauses.append("platform = ?")
        params.append(platform)
    sql = "SELECT * FROM affiliate_links"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC, id DESC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def affiliate_get(item_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM affiliate_links WHERE id = ?", (item_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def affiliate_upsert(d: dict, updated_by: str = "") -> int:
    """Thêm mới hoặc cập nhật link affiliate (theo "id" nếu có). Trả về id."""
    data = {k: v for k, v in d.items() if k in AFFILIATE_COLUMNS and k != "id"}
    data["updated_by"] = updated_by
    data["updated_at"] = _utcnow()
    item_id = d.get("id")
    with get_conn() as conn:
        if item_id:
            cur = conn.execute(
                f"UPDATE affiliate_links SET {', '.join(f'{k} = ?' for k in data)}"
                " WHERE id = ?",
                [*data.values(), item_id],
            )
            if cur.rowcount:
                return int(item_id)
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        cur = conn.execute(
            f"INSERT INTO affiliate_links ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def affiliate_delete(item_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM affiliate_links WHERE id = ?", (item_id,))
        return cur.rowcount > 0


# ------------------------------ tiktok onboard ------------------------------
# Tiến độ 46 đầu việc onboarding TikTok Shop: danh mục tĩnh nằm ở
# app/data/tiktok_onboard.json (app/tiktok.py), DB chỉ lưu TRẠNG THÁI của
# từng mã việc (tt_progress) + nhật ký đổi trạng thái (tt_history). Việc
# chưa từng cập nhật = không có dòng, hiểu là "Chưa bắt đầu".

TT_PROGRESS_COLUMNS = [
    "code",
    "status",
    "assignee",
    "due",
    "evidence",
    "note",
    "updated_by",
    "updated_at",
]


def tt_progress_map() -> dict:
    """Toàn bộ tiến độ đã lưu, tra theo mã việc (TT-001...)."""
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM tt_progress").fetchall()
    return {r["code"]: dict(r) for r in rows}


def tt_get_progress(code: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM tt_progress WHERE code = ?", (code,)
        ).fetchone()
    return dict(row) if row is not None else None


def tt_upsert_progress(code: str, d: dict, updated_by: str = "") -> dict:
    """Ghi tiến độ của 1 mã việc (chèn mới hoặc cập nhật). Trả về dòng đã lưu."""
    data = {k: v for k, v in d.items() if k in TT_PROGRESS_COLUMNS and k != "code"}
    data["updated_by"] = updated_by
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT code FROM tt_progress WHERE code = ?", (code,)
        ).fetchone()
        if existing is not None:
            conn.execute(
                f"UPDATE tt_progress SET {', '.join(f'{k} = ?' for k in data)}"
                " WHERE code = ?",
                [*data.values(), code],
            )
        else:
            cols = ["code", *data.keys()]
            placeholders = ", ".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO tt_progress ({', '.join(cols)}) VALUES ({placeholders})",
                [code, *data.values()],
            )
        row = conn.execute(
            "SELECT * FROM tt_progress WHERE code = ?", (code,)
        ).fetchone()
    return dict(row)


def tt_add_history(
    code: str, old_status: str, new_status: str, changed_by: str = "", note: str = ""
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO tt_history (code, old_status, new_status, changed_by,"
            " changed_at, note) VALUES (?, ?, ?, ?, ?, ?)",
            (code, old_status, new_status, changed_by, _utcnow(), note),
        )
        return cur.lastrowid


def tt_history_list(limit: int = 100) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tt_history ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ------------------------------ shopee onboard ------------------------------
# Tiến độ 43 đầu việc onboarding Shopee: danh mục tĩnh nằm ở
# app/data/shopee_onboard.json (app/shopee.py), DB chỉ lưu TRẠNG THÁI của
# từng mã việc (sp_progress) + nhật ký đổi trạng thái (sp_history). Mirror
# đúng mẫu tt_progress / tt_history của TikTok Onboard. Việc chưa từng
# cập nhật = không có dòng, hiểu là "Chưa bắt đầu".

SP_PROGRESS_COLUMNS = [
    "code",
    "status",
    "assignee",
    "due",
    "evidence",
    "note",
    "updated_by",
    "updated_at",
]


def sp_progress_map() -> dict:
    """Toàn bộ tiến độ đã lưu, tra theo mã việc (SP-001...)."""
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM sp_progress").fetchall()
    return {r["code"]: dict(r) for r in rows}


def sp_get_progress(code: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM sp_progress WHERE code = ?", (code,)
        ).fetchone()
    return dict(row) if row is not None else None


def sp_upsert_progress(code: str, d: dict, updated_by: str = "") -> dict:
    """Ghi tiến độ của 1 mã việc (chèn mới hoặc cập nhật). Trả về dòng đã lưu."""
    data = {k: v for k, v in d.items() if k in SP_PROGRESS_COLUMNS and k != "code"}
    data["updated_by"] = updated_by
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT code FROM sp_progress WHERE code = ?", (code,)
        ).fetchone()
        if existing is not None:
            conn.execute(
                f"UPDATE sp_progress SET {', '.join(f'{k} = ?' for k in data)}"
                " WHERE code = ?",
                [*data.values(), code],
            )
        else:
            cols = ["code", *data.keys()]
            placeholders = ", ".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO sp_progress ({', '.join(cols)}) VALUES ({placeholders})",
                [code, *data.values()],
            )
        row = conn.execute(
            "SELECT * FROM sp_progress WHERE code = ?", (code,)
        ).fetchone()
    return dict(row)


def sp_add_history(
    code: str, old_status: str, new_status: str, changed_by: str = "", note: str = ""
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO sp_history (code, old_status, new_status, changed_by,"
            " changed_at, note) VALUES (?, ?, ?, ?, ?, ?)",
            (code, old_status, new_status, changed_by, _utcnow(), note),
        )
        return cur.lastrowid


def sp_history_list(limit: int = 100) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM sp_history ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


# ------------------------------ kho tài khoản (vault) ------------------------------
# Trang Quản lý tài khoản: tài khoản vận hành sàn của shop (category='shop':
# Shopee/TikTok Shop..., đăng nhập + mật khẩu + người phụ trách) + tài khoản
# NỘI BỘ công ty (category='noi_bo': ngân hàng + đăng nhập các nền tảng).
# Cột password là bí mật: routes chỉ render giá trị cho chủ sở hữu / người
# có quyền sửa (xem app/routes.py).

VAULT_COLUMNS = [
    "id",
    "category",
    "kind",
    "label",
    "bank_name",
    "account_number",
    "account_holder",
    "username",
    "password",
    "url",
    "assignee",
    "note",
    "created_by",
    "updated_by",
    "created_at",
    "updated_at",
]

_VAULT_SEARCH_FIELDS = ("label", "account_holder", "account_number", "username", "assignee")


def vault_list(
    category: str | None = None,
    q: str | None = None,
    assignee: str | None = None,
) -> list:
    """Danh sách tài khoản kho; lọc theo nhóm, người phụ trách và từ khóa.

    `q` khớp trên nhãn / chủ tài khoản / số tài khoản / tên đăng nhập /
    người phụ trách (LIKE, không phân biệt qua ESCAPE ký tự đặc biệt).
    """
    clauses: list[str] = []
    params: list = []
    if category:
        clauses.append("category = ?")
        params.append(category)
    if assignee is not None:
        clauses.append("assignee = ?")
        params.append(assignee)
    if q and q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append(
            "("
            + " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in _VAULT_SEARCH_FIELDS)
            + ")"
        )
        params.extend([like] * len(_VAULT_SEARCH_FIELDS))
    sql = "SELECT * FROM vault_accounts"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY label ASC, id ASC"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def vault_get(item_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM vault_accounts WHERE id = ?", (item_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def vault_create(d: dict, created_by: str = "") -> int:
    """Thêm 1 tài khoản vào kho. Trả về id mới."""
    data = {k: v for k, v in d.items() if k in VAULT_COLUMNS and k != "id"}
    now = _utcnow()
    data.setdefault("category", "shop")
    data.setdefault("kind", "Ngân hàng")
    data["created_by"] = created_by
    data["updated_by"] = created_by
    data["created_at"] = now
    data["updated_at"] = now
    cols = list(data.keys())
    placeholders = ", ".join("?" for _ in cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO vault_accounts ({', '.join(cols)}) VALUES ({placeholders})",
            [data[c] for c in cols],
        )
        return cur.lastrowid


def vault_update(item_id: int, d: dict, updated_by: str = "") -> bool:
    """Cập nhật 1 tài khoản trong kho. Trả True nếu có dòng được sửa."""
    data = {
        k: v
        for k, v in d.items()
        if k in VAULT_COLUMNS and k not in ("id", "created_at", "created_by")
    }
    data["updated_by"] = updated_by
    data["updated_at"] = _utcnow()
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE vault_accounts SET {', '.join(f'{k} = ?' for k in data)}"
            " WHERE id = ?",
            [*data.values(), item_id],
        )
        return cur.rowcount > 0


def vault_delete(item_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM vault_accounts WHERE id = ?", (item_id,))
        return cur.rowcount > 0


def vault_assignees() -> list:
    """Tên người phụ trách khác nhau (không rỗng) trên cả 2 nhóm tài khoản."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT assignee FROM vault_accounts"
            " WHERE assignee <> '' ORDER BY assignee ASC"
        ).fetchall()
    return [r["assignee"] for r in rows]


# --------------------- phân tích đơn hàng Shopee ---------------------------
# Dữ liệu nạp từ file xuất Seller Centre (xem app/orders.py để biết cách
# ánh xạ cột + đối soát). Ở đây chỉ là tầng lưu trữ: dòng sản phẩm
# (order_lines, chống trùng bằng UNIQUE(shop, order_id, line_key)),
# thông tin người mua TÁCH RIÊNG (order_buyers), dòng cách ly
# (order_quarantine), đợt nhập (order_imports) và nhật ký thao tác nhạy
# cảm (order_audit_log).

ORDER_LINE_COLUMNS = [
    "import_id", "shop", "order_id", "line_key", "package_id",
    "order_date", "order_dt", "status", "cancel_reason", "tracking_no",
    "carrier", "delivery_method", "order_type", "expected_date",
    "ship_date", "delivery_date", "return_status", "sku", "product_name",
    "variation_sku", "variation_name", "price_original", "seller_subsidy",
    "shopee_subsidy", "seller_subsidy_total", "price_promo", "qty",
    "qty_returned", "amount_ac", "order_total_ad", "voucher_shop",
    "coin_cashback", "voucher_shopee", "combo_shopee", "combo_shop",
    "shopee_coin", "card_discount", "ship_est", "ship_buyer",
    "ship_sponsored", "ship_return_fee", "buyer_paid_at", "completed_date",
    "paid_date", "payment_method", "fee_fixed", "fee_service",
    "fee_transaction", "province", "district", "ward", "cell_errors",
]


_IMPORT_TEXT_COLS = (
    "shop", "filename", "file_hash", "missing_columns", "imported_by",
    "original_path",
)


def orders_create_import(d: dict) -> int:
    cols = [
        "shop", "filename", "file_hash", "total_rows", "unique_orders",
        "new_orders", "dup_orders", "new_lines", "dup_lines",
        "flagged_orders", "quarantine_rows", "missing_columns",
        "original_path", "imported_by",
    ]
    data = {
        c: d.get(c, "" if c in _IMPORT_TEXT_COLS else 0) for c in cols
    }
    data["imported_at"] = _utcnow()
    all_cols = [*cols, "imported_at"]
    placeholders = ", ".join("?" for _ in all_cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO order_imports ({', '.join(all_cols)}) VALUES ({placeholders})",
            [data[c] for c in all_cols],
        )
        return cur.lastrowid


def orders_update_import_new_lines(batch_id: int, n: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE order_imports SET new_lines = ? WHERE id = ?", (n, batch_id)
        )


def orders_get_import(batch_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM order_imports WHERE id = ?", (batch_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def orders_update_import_original(batch_id: int, stored_path: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE order_imports SET original_path = ? WHERE id = ?",
            (stored_path, batch_id),
        )


def orders_add_exclusion(shop: str, order_id: str, excluded_by: str, note: str = "") -> None:
    """Ghi xác nhận loại trừ 1 đơn khỏi hàng chờ đối soát (U2). Nạp lại
    dữ liệu KHÔNG xoá bản ghi này."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO order_exclusions (shop, order_id, excluded_by, note, created_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(shop, order_id) DO UPDATE SET"
            " excluded_by = excluded.excluded_by, note = excluded.note,"
            " created_at = excluded.created_at",
            (shop, order_id, excluded_by, note, _utcnow()),
        )


def orders_list_exclusions() -> set:
    """Tập (shop, order_id) đã được xác nhận loại trừ."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT shop, order_id FROM order_exclusions"
        ).fetchall()
    return {(r["shop"], r["order_id"]) for r in rows}


def orders_insert_line(d: dict) -> bool:
    """Ghi/cập nhật 1 dòng sản phẩm.

    Trùng khóa (shop, mã đơn, line_key) nhưng trạng thái/tiền/phí/hoàn đã
    đổi thì cập nhật dòng cũ (giữ import_id lần đầu để xóa đợt nhập vẫn
    đúng ngữ nghĩa). Trả True nếu ghi mới hoặc có cập nhật.
    """
    return orders_upsert_line(d) in ("inserted", "updated")


def orders_upsert_line(d: dict) -> str:
    data = {c: d.get(c) for c in ORDER_LINE_COLUMNS}
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM order_lines WHERE shop = ? AND order_id = ? AND line_key = ?",
            (data["shop"], data["order_id"], data["line_key"]),
        ).fetchone()
        if existing is None:
            data["created_at"] = _utcnow()
            cols = [*ORDER_LINE_COLUMNS, "created_at"]
            placeholders = ", ".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO order_lines ({', '.join(cols)}) VALUES ({placeholders})",
                [data[c] for c in cols],
            )
            return "inserted"
        update_cols = [
            c for c in ORDER_LINE_COLUMNS
            if c not in ("import_id", "shop", "order_id", "line_key")
        ]
        changed = any(
            (dict(existing).get(c) or None) != (data.get(c) or None)
            and str(dict(existing).get(c) or "") != str(data.get(c) or "")
            for c in update_cols
        )
        if not changed:
            return "unchanged"
        conn.execute(
            f"UPDATE order_lines SET {', '.join(f'{c} = ?' for c in update_cols)}"
            " WHERE id = ?",
            [data[c] for c in update_cols] + [existing["id"]],
        )
        return "updated"


def orders_get_line(shop: str, order_id: str, line_key: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM order_lines WHERE shop = ? AND order_id = ? AND line_key = ?",
            (shop, order_id, line_key),
        ).fetchone()
    return dict(row) if row is not None else None


def orders_upsert_buyer(shop: str, order_id: str, d: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO order_buyers (shop, order_id, buyer_username,"
            " recipient_name, phone, address, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(shop, order_id) DO UPDATE SET"
            " buyer_username = excluded.buyer_username,"
            " recipient_name = excluded.recipient_name,"
            " phone = excluded.phone, address = excluded.address,"
            " updated_at = excluded.updated_at",
            (
                shop,
                order_id,
                d.get("buyer_username") or "",
                d.get("recipient_name") or "",
                d.get("phone") or "",
                d.get("address") or "",
                _utcnow(),
            ),
        )


def orders_insert_quarantine(d: dict) -> int:
    cols = [
        "import_id", "shop", "row_no", "reason", "order_id_raw",
        "product_name", "variation_name", "status", "order_date",
        "amount_ac", "buyer_paid_at",
    ]
    data = {c: d.get(c) for c in cols}
    data["created_at"] = _utcnow()
    all_cols = [*cols, "created_at"]
    placeholders = ", ".join("?" for _ in all_cols)
    with get_conn() as conn:
        cur = conn.execute(
            f"INSERT INTO order_quarantine ({', '.join(all_cols)}) VALUES ({placeholders})",
            [data[c] for c in all_cols],
        )
        return cur.lastrowid


def orders_line_exists(shop: str, order_id: str, line_key: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM order_lines WHERE shop = ? AND order_id = ? AND line_key = ?",
            (shop, order_id, line_key),
        ).fetchone()
    return row is not None


def orders_existing_order_ids(shop: str) -> set:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT order_id FROM order_lines WHERE shop = ?", (shop,)
        ).fetchall()
    return {r["order_id"] for r in rows}


def orders_list_lines(
    shop: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    status: str | None = None,
) -> list:
    clauses: list[str] = []
    params: list = []
    if shop:
        clauses.append("shop = ?")
        params.append(shop)
    if date_from:
        clauses.append("order_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("order_date <= ?")
        params.append(date_to)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM order_lines{where} ORDER BY order_date, order_id, id",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def orders_get_lines(shop: str, order_id: str) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_lines WHERE shop = ? AND order_id = ? ORDER BY id",
            (shop, order_id),
        ).fetchall()
    return [dict(r) for r in rows]


def orders_get_buyer(shop: str, order_id: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM order_buyers WHERE shop = ? AND order_id = ?",
            (shop, order_id),
        ).fetchone()
    return dict(row) if row is not None else None


def orders_list_imports(limit: int = 50) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_imports ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def orders_import_by_hash(file_hash: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM order_imports WHERE file_hash = ? ORDER BY id DESC LIMIT 1",
            (file_hash,),
        ).fetchone()
    return dict(row) if row is not None else None


def orders_list_quarantine(limit: int = 200) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_quarantine ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def orders_delete_import(batch_id: int) -> dict:
    """Xoá 1 đợt nhập: chỉ xoá các dòng do CHÍNH đợt đó ghi lần đầu
    (import_id = batch), dòng cách ly của đợt, và thông tin người mua của
    những đơn không còn dòng nào. Trả số lượng đã xoá."""
    with get_conn() as conn:
        touched = conn.execute(
            "SELECT DISTINCT shop, order_id FROM order_lines WHERE import_id = ?",
            (batch_id,),
        ).fetchall()
        cur = conn.execute("DELETE FROM order_lines WHERE import_id = ?", (batch_id,))
        n_lines = cur.rowcount
        cur = conn.execute(
            "DELETE FROM order_quarantine WHERE import_id = ?", (batch_id,)
        )
        n_quar = cur.rowcount
        n_buyers = 0
        for t in touched:
            left = conn.execute(
                "SELECT 1 FROM order_lines WHERE shop = ? AND order_id = ?",
                (t["shop"], t["order_id"]),
            ).fetchone()
            if left is None:
                cur = conn.execute(
                    "DELETE FROM order_buyers WHERE shop = ? AND order_id = ?",
                    (t["shop"], t["order_id"]),
                )
                n_buyers += cur.rowcount
        cur = conn.execute("DELETE FROM order_imports WHERE id = ?", (batch_id,))
        n_batch = cur.rowcount
    return {"lines": n_lines, "quarantine": n_quar, "buyers": n_buyers, "batch": n_batch}


def orders_audit(user_id: int, username: str, action: str, detail: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO order_audit_log (user_id, username, action, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, username, action, detail, _utcnow()),
        )


def orders_list_audit(limit: int = 30) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def orders_distinct_shops() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT shop FROM order_lines WHERE shop <> '' ORDER BY shop"
        ).fetchall()
    return [r["shop"] for r in rows]


def orders_distinct_statuses() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT status FROM order_lines WHERE status <> '' ORDER BY status"
        ).fetchall()
    return [r["status"] for r in rows]


def orders_distinct_carriers() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT carrier FROM order_lines WHERE carrier <> '' ORDER BY carrier"
        ).fetchall()
    return [r["carrier"] for r in rows]
