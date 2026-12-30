# -*- coding: utf-8 -*-
"""
별별딜리버리 서울용산본부 (팀브로) 콜 중계 허브 (BYEOLBYEOL DELIVERY RELAY HUB)
상점(주문채널) ↔ 배달대행사(협력사) 자동 라우팅·중계 플랫폼 · 배달플랫폼 웹훅 · PWA
Flask + SQLite + 표준 REST API + 어댑터/웹훅 레이어
"""
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, Response, g, jsonify, make_response, redirect,
                   render_template, request, send_from_directory)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import dbcompat

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))

DB_PATH = os.environ.get("RELAY_DB_PATH", os.path.join(BASE_DIR, "data", "relay.db"))
COOKIE_NAME = "relay_sid"
SESSION_HOURS = 12
LOGIN_WINDOW_SEC = 600
LOGIN_MAX_FAIL_PER_ACCOUNT = 5
LOGIN_MAX_FAIL_PER_IP = 30

APP_NAME = "별별딜리버리 서울용산본부 (팀브로)"
APP_SHORT = "별별용산 중계"
APP_NAME_EN = "BYEOLBYEOL DELIVERY RELAY HUB"
APP_VERSION = "1.1.0"

BUSINESS = {
    "name": "별별딜리버리",
    "name_en": "BYEOLBYEOL DELIVERY",
    "ceo": "전현철",
    "biz_no": "120-26-01787",
    "phone": "010-7536-5943",
    "email": "kcpp7536@gmail.com",
    "region": "서울특별시 서대문구",
    "areas": "용산구 · 마포구 · 서대문구 · 중구",
    "opened": "2024-05-09",
}

CHANNEL_LABELS = {
    "baemin": "배민",
    "coupangeats": "쿠팡이츠",
    "yogiyo": "요기요",
    "ddangyo": "땡겨요",
    "phone": "전화",
    "direct": "자체",
}
CHANNELS = tuple(CHANNEL_LABELS.keys())

PAYMENT_LABELS = {
    "prepaid": "선불",
    "cod": "착불",
    "account": "계좌이체",
}

STATUS_LABELS = {
    "RECEIVED": "접수",
    "OFFERED": "배차요청",
    "ACCEPTED": "배차완료",
    "PICKED_UP": "픽업",
    "COMPLETED": "완료",
    "CANCELED": "취소",
    "FAILED": "실패",
}
ACTIVE_STATUSES = ("RECEIVED", "OFFERED", "ACCEPTED", "PICKED_UP")
TERMINAL_STATUSES = ("COMPLETED", "CANCELED", "FAILED")

EVENT_STATUS_LABELS = {
    "RECEIVED": "접수",
    "OFFERED": "배차요청",
    "REJECTED": "거절",
    "TIMEOUT": "응답시간 초과",
    "REROUTED": "재라우팅",
    "ACCEPTED": "배차완료",
    "PICKED_UP": "픽업완료",
    "COMPLETED": "배달완료",
    "CANCELED": "취소",
    "FAILED": "실패",
}

ADAPTER_LABELS = {
    "internal": "자체 라이더(내부)",
    "gorela": "고릴라(Gorela) 규격",
    "webhook": "표준 Webhook",
}

# 배달 플랫폼(주문 채널) 연동 — 테스트/미연동 상태에서는 공식 제휴 API 키 입력 전까지 샌드박스로 동작
PLATFORMS = {
    "baemin": {"label": "배달의민족", "short": "배민", "partner": "배달의민족 사장님/배달대행 제휴 API"},
    "coupangeats": {"label": "쿠팡이츠", "short": "쿠팡이츠", "partner": "쿠팡이츠 스토어/배달 제휴 API"},
    "yogiyo": {"label": "요기요", "short": "요기요", "partner": "요기요 사장님/배달 제휴 API"},
    "ddangyo": {"label": "땡겨요", "short": "땡겨요", "partner": "땡겨요 가맹점/배달 제휴 API"},
}
PLATFORM_CODES = tuple(PLATFORMS.keys())

ROUTE_POLICY_LABELS = {
    "priority": "매핑 우선순위",
    "min_fee": "최소 배달료 우선",
    "district_first": "권역 일치 우선",
}

DEFAULT_SETTINGS = {
    "relay_fee_rate": "10",
    "fallback_timeout_seconds": "90",
    "base_fee": "10000",
    "base_distance_km": "2",
    "per_100m_fee": "100",
    "expected_pickup_minutes": "15",
    "coverage_districts": "용산구,마포구,서대문구,중구",
}

DEMO_ACCOUNTS = [
    {"role": "admin", "username": "admin", "password": "Admin!2345", "label": "관리자 센터"},
    {"role": "store", "username": "store1", "password": "Store!2345", "label": "상점 포털"},
    {"role": "agency", "username": "agency1", "password": "Agency!2345", "label": "협력사 포털"},
]

# 운영 비밀번호 회전: RELAY_*_PASSWORD 환경변수가 설정돼 있으면
# 새 DB 시드뿐 아니라 기존 DB(예: PostgreSQL) 계정 해시에도 반영합니다.
PASSWORD_ENV = (
    ("admin", "RELAY_ADMIN_PASSWORD"),
    ("store1", "RELAY_STORE_PASSWORD"),
    ("agency1", "RELAY_AGENCY_PASSWORD"),
)


def env_passwords_configured():
    return any((os.environ.get(env_name) or "").strip() for _, env_name in PASSWORD_ENV)


_DEMO_HINTS_HIDDEN_IN_DB = False


def demo_hints_shown():
    """데모 계정/비밀번호 안내 표시 여부.
    운영 비밀번호(RELAY_*_PASSWORD)가 하나라도 설정됐거나, 한 번이라도 회전된 DB면 숨김."""
    if os.environ.get("RELAY_HIDE_DEMO_HINTS", "0") == "1":
        return False
    if env_passwords_configured():
        return False
    return not _DEMO_HINTS_HIDDEN_IN_DB


def sync_env_passwords(conn):
    """RELAY_*_PASSWORD 환경변수 값으로 기존 DB의 해당 계정 비밀번호를 회전(멱등)."""
    rotated = []
    configured = False
    for username, env_name in PASSWORD_ENV:
        new_pw = (os.environ.get(env_name) or "").strip()
        if not new_pw:
            continue
        configured = True
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE username=?", (username,)
        ).fetchone()
        if row is None or check_password_hash(row["password_hash"], new_pw):
            continue
        conn.execute(
            "UPDATE users SET password_hash=? WHERE id=?",
            (generate_password_hash(new_pw, method="scrypt"), row["id"]),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
        rotated.append(username)
    if configured:
        # 한 번 운영 비밀번호로 회전된 DB라면 환경변수를 나중에 지워도 데모 안내를 다시 보여주지 않음
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('demo_hints_hidden', '1') "
            "ON CONFLICT (key) DO UPDATE SET value=excluded.value"
        )
    return rotated

# ---------------------------------------------------------------------------
# 오류 타입
# ---------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status, code, message, extra=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


def bad_request(msg, code="bad_request"):
    return ApiError(400, code, msg)


def unauthorized(msg="로그인이 필요합니다.", code="unauthorized"):
    return ApiError(401, code, msg)


def forbidden(msg="권한이 없습니다.", code="forbidden"):
    return ApiError(403, code, msg)


def not_found(msg="대상을 찾을 수 없습니다.", code="not_found"):
    return ApiError(404, code, msg)


def conflict(msg, code="conflict"):
    return ApiError(409, code, msg)


# ---------------------------------------------------------------------------
# 시간 / 공통 유틸
# ---------------------------------------------------------------------------


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or utcnow()).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def kst_today_str():
    return utcnow().astimezone(KST).strftime("%Y-%m-%d")


def kst_date_of(iso_str):
    dt = parse_iso(iso_str)
    return dt.astimezone(KST).strftime("%Y-%m-%d") if dt else ""


def sha256_hex(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _internal_secret(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='internal_secret'").fetchone()
    return row["value"] if row else "byulbyul-relay-dev-secret"


def obfuscate_value(conn, value):
    """내부 시크릿 기반 XOR + URL-safe Base64 (평문 저장 방지, 표시는 mask만)"""
    import base64
    if not value:
        return ""
    key = hashlib.sha256(_internal_secret(conn).encode("utf-8")).digest()
    raw = value.encode("utf-8")
    out = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
    return base64.urlsafe_b64encode(out).decode("ascii")


def deobfuscate_value(conn, token):
    import base64
    if not token:
        return ""
    try:
        key = hashlib.sha256(_internal_secret(conn).encode("utf-8")).digest()
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        out = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
        return out.decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def mask_secret(secret):
    if not secret:
        return ""
    if len(secret) <= 12:
        return secret[:2] + "…" + secret[-2:]
    return secret[:10] + "…" + secret[-4:]


def detect_district(text):
    if not text:
        return ""
    for d in ("용산구", "마포구", "서대문구", "중구"):
        if d in text:
            return d
    m = re.search(r"서울(?:특별시|시)?\s*([가-힣]{1,5}구)", text)
    if m:
        return m.group(1)
    m2 = re.search(r"([가-힣]{1,6}구)(?:\s|$|,)", text)
    if m2:
        return m2.group(1)
    return ""


def clean_str(value, max_len=300):
    if value is None:
        return ""
    s = str(value).strip()
    s = s.replace("\x00", "")
    return s[:max_len]


def as_int(value, default=None, minimum=None, maximum=None):
    if value is None or value == "":
        return default
    try:
        if isinstance(value, bool):
            n = int(value)
        elif isinstance(value, float):
            n = int(round(value))
        else:
            n = int(str(value).strip())
    except (TypeError, ValueError):
        raise bad_request("숫자 형식이 올바르지 않습니다.")
    if minimum is not None and n < minimum:
        raise bad_request(f"{minimum} 이상의 값이어야 합니다.")
    if maximum is not None and n > maximum:
        raise bad_request(f"{maximum} 이하의 값이어야 합니다.")
    return n


def as_float(value, default=None, minimum=None, maximum=None):
    if value is None or value == "":
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise bad_request("숫자 형식이 올바르지 않습니다.")
    if math.isnan(n) or math.isinf(n):
        raise bad_request("숫자 형식이 올바르지 않습니다.")
    if minimum is not None and n < minimum:
        raise bad_request(f"{minimum} 이상의 값이어야 합니다.")
    if maximum is not None and n > maximum:
        raise bad_request(f"{maximum} 이하의 값이어야 합니다.")
    return n


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------


def db_backend():
    """현재 DB 백엔드: 'postgres'(DATABASE_URL 설정 시) 또는 'sqlite'."""
    return "postgres" if dbcompat.is_postgres_url(dbcompat.database_url()) else "sqlite"


def connect_db(path=None):
    """명시 경로 → SQLite, DATABASE_URL 있으면 PostgreSQL, 아니면 SQLite(DB_PATH)."""
    if not path and dbcompat.is_postgres_url(dbcompat.database_url()):
        return dbcompat.connect_postgres(dbcompat.database_url())
    return dbcompat.connect_sqlite(path or DB_PATH)


def db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@contextmanager
def tx(conn):
    """쓰기 트랜잭션 (SQLite: BEGIN IMMEDIATE / PostgreSQL: BEGIN)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except dbcompat.DatabaseError:
            pass
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    business_number TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    owner_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'direct',
    route_policy TEXT NOT NULL DEFAULT 'priority',
    active INTEGER NOT NULL DEFAULT 1,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    adapter_type TEXT NOT NULL DEFAULT 'webhook',
    district TEXT NOT NULL DEFAULT '서울 전역',
    min_fee INTEGER NOT NULL DEFAULT 0,
    phone TEXT NOT NULL DEFAULT '',
    api_base_url TEXT NOT NULL DEFAULT '',
    api_key TEXT NOT NULL DEFAULT '',
    webhook_url TEXT NOT NULL DEFAULT '',
    webhook_secret TEXT NOT NULL DEFAULT '',
    connected INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    is_demo INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin','store','agency')),
    display_name TEXT NOT NULL,
    store_id INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    agency_id INTEGER REFERENCES agencies(id) ON DELETE SET NULL,
    is_demo INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS route_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    agency_id INTEGER NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    priority INTEGER NOT NULL DEFAULT 1,
    district TEXT NOT NULL DEFAULT '',
    min_fee INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE(store_id, agency_id)
);

CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL CHECK(owner_type IN ('store','agency')),
    store_id INTEGER REFERENCES stores(id) ON DELETE CASCADE,
    agency_id INTEGER REFERENCES agencies(id) ON DELETE CASCADE,
    label TEXT NOT NULL DEFAULT '기본 키',
    key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT,
    revoked_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL UNIQUE,
    order_agency_order_id TEXT,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    channel TEXT NOT NULL DEFAULT 'direct',
    pickup_address TEXT NOT NULL,
    pickup_detail TEXT NOT NULL DEFAULT '',
    pickup_contact TEXT NOT NULL DEFAULT '',
    drop_address TEXT NOT NULL,
    drop_detail TEXT NOT NULL DEFAULT '',
    drop_contact TEXT NOT NULL DEFAULT '',
    distance_km REAL NOT NULL DEFAULT 0,
    delivery_fee INTEGER NOT NULL DEFAULT 0,
    relay_fee INTEGER NOT NULL DEFAULT 0,
    items_amount INTEGER NOT NULL DEFAULT 0,
    items_summary TEXT NOT NULL DEFAULT '',
    payment_method TEXT NOT NULL DEFAULT 'prepaid',
    memo TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'RECEIVED',
    assigned_agency_id INTEGER REFERENCES agencies(id),
    offered_agency_id INTEGER REFERENCES agencies(id),
    offered_at TEXT,
    accepted_at TEXT,
    picked_up_at TEXT,
    completed_at TEXT,
    canceled_at TEXT,
    cancel_reason TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'portal',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(store_id, order_agency_order_id)
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_store ON orders(store_id);
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);

CREATE TABLE IF NOT EXISTS order_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_pk INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    agency_id INTEGER NOT NULL REFERENCES agencies(id),
    attempt_no INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'OFFERED',
    offered_at TEXT NOT NULL,
    responded_at TEXT,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_attempts_order ON order_attempts(order_pk);
CREATE INDEX IF NOT EXISTS idx_attempts_agency ON order_attempts(agency_id);

CREATE TABLE IF NOT EXISTS order_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_pk INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'system',
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_order ON order_events(order_pk);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_pk INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    agency_id INTEGER REFERENCES agencies(id) ON DELETE SET NULL,
    event TEXT NOT NULL,
    target_url TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    http_status INTEGER,
    error TEXT NOT NULL DEFAULT '',
    attempt INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_webhooks_order ON webhook_deliveries(order_pk);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS platform_integrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    merchant_ext_id TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 0,
    secret_hash TEXT NOT NULL DEFAULT '',
    secret_obf TEXT NOT NULL DEFAULT '',
    secret_mask TEXT NOT NULL DEFAULT '',
    official_api_key_obf TEXT NOT NULL DEFAULT '',
    official_api_key_mask TEXT NOT NULL DEFAULT '',
    connected INTEGER NOT NULL DEFAULT 0,
    last_order_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(platform, store_id)
);
CREATE INDEX IF NOT EXISTS idx_platform_store ON platform_integrations(platform, store_id);
"""


def get_settings(conn):
    out = dict(DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value FROM settings").fetchall():
        out[row["key"]] = row["value"]
    return out


def get_settings_typed(conn):
    s = get_settings(conn)
    return {
        "relay_fee_rate": float(s.get("relay_fee_rate", "10") or 0),
        "fallback_timeout_seconds": int(float(s.get("fallback_timeout_seconds", "90") or 90)),
        "base_fee": int(float(s.get("base_fee", "10000") or 10000)),
        "base_distance_km": float(s.get("base_distance_km", "2") or 2),
        "per_100m_fee": int(float(s.get("per_100m_fee", "100") or 100)),
        "expected_pickup_minutes": int(float(s.get("expected_pickup_minutes", "15") or 15)),
        "coverage_districts": [d.strip() for d in (s.get("coverage_districts") or "").split(",") if d.strip()],
    }


def settings_public(conn):
    s = get_settings_typed(conn)
    return {
        "relayFeeRate": s["relay_fee_rate"],
        "fallbackTimeoutSeconds": s["fallback_timeout_seconds"],
        "baseFee": s["base_fee"],
        "baseDistanceKm": s["base_distance_km"],
        "per100mFee": s["per_100m_fee"],
        "expectedPickupMinutes": s["expected_pickup_minutes"],
        "coverageDistricts": s["coverage_districts"],
    }


def estimate_fee(conn, distance_km):
    s = get_settings_typed(conn)
    base = s["base_fee"]
    base_km = s["base_distance_km"]
    if distance_km is None or distance_km <= 0:
        return base
    extra = max(0.0, distance_km - base_km)
    units = math.ceil(extra / 0.1 - 1e-9) if extra > 0 else 0
    return int(base + units * s["per_100m_fee"])


def compute_relay_fee(conn, delivery_fee):
    rate = get_settings_typed(conn)["relay_fee_rate"]
    return int(round(delivery_fee * rate / 100.0))


def init_db(path=None):
    """DB 초기화(스키마·기본값·시드·마이그레이션·비밀번호 동기화).

    - path를 주면 해당 SQLite 파일을 사용합니다(테스트용).
    - path가 없으면 DATABASE_URL 있으면 PostgreSQL, 없으면 SQLite(DB_PATH).
    - PostgreSQL은 일시적 연결 실패에 대비해 최대 3회 재시도합니다.
    """
    if path:
        _init_db_once(path)
        return
    attempts = 3
    for i in range(attempts):
        try:
            _init_db_once(None)
            return
        except dbcompat.OperationalError:
            if i + 1 >= attempts:
                raise
            time.sleep(2)


def _init_db_once(path=None):
    if path:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = dbcompat.connect_sqlite(path)
    else:
        if db_backend() == "sqlite":
            os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
        conn = connect_db()
    try:
        conn.executescript(dbcompat.schema_for_dialect(SCHEMA, conn.dialect))
        with tx(conn):
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('internal_secret', ?) ON CONFLICT (key) DO NOTHING",
                (secrets.token_hex(32),),
            )
            count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            if count == 0:
                seed_demo(conn)
            # 기존 DB 마이그레이션(컬럼 없으면 추가)
            cols = dbcompat.table_columns(conn, "orders")
            if "items_amount" not in cols:
                conn.execute("ALTER TABLE orders ADD COLUMN items_amount INTEGER NOT NULL DEFAULT 0")
            if "items_summary" not in cols:
                conn.execute("ALTER TABLE orders ADD COLUMN items_summary TEXT NOT NULL DEFAULT ''")
            # 환경변수(RELAY_*_PASSWORD)가 있으면 기존 계정에도 반영(운영 비밀번호 회전)
            sync_env_passwords(conn)
            # 이 DB가 운영 비밀번호로 회전된 이력이 있는지 기록 확인(데모 안내 숨김용)
            hint_row = conn.execute(
                "SELECT value FROM settings WHERE key='demo_hints_hidden'"
            ).fetchone()
            global _DEMO_HINTS_HIDDEN_IN_DB
            _DEMO_HINTS_HIDDEN_IN_DB = bool(hint_row and hint_row["value"] == "1")
    finally:
        conn.close()


def seed_demo(conn):
    now = iso()

    cur = conn.execute(
        """INSERT INTO stores (code, name, business_number, district, owner_name, phone, address, channel, route_policy, active, is_demo, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,1,1,?,?)""",
        ("store1", "별별분식 서대문점", "123-45-67891", "서대문구", "김상점", "02-0000-0001",
         "서울 서대문구 연세로 (데모)", "direct", "priority", now, now),
    )
    store1_id = cur.lastrowid
    cur = conn.execute(
        """INSERT INTO stores (code, name, business_number, district, owner_name, phone, address, channel, route_policy, active, is_demo, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,1,1,?,?)""",
        ("store2", "마포 골목식당", "123-45-67892", "마포구", "박마포", "02-0000-0002",
         "서울 마포구 월드컵북로 (데모)", "baemin", "priority", now, now),
    )
    store2_id = cur.lastrowid
    cur = conn.execute(
        """INSERT INTO stores (code, name, business_number, district, owner_name, phone, address, channel, route_policy, active, is_demo, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,1,1,?,?)""",
        ("store3", "용산 치킨랩", "123-45-67893", "용산구", "이용산", "02-0000-0003",
         "서울 용산구 한강대로 (데모)", "coupangeats", "district_first", now, now),
    )
    store3_id = cur.lastrowid

    agencies_seed = [
        ("bbdl", "자체라이더(별별딜리버리)", "internal", "서대문구,마포구,용산구,중구", 0,
         "010-7536-5943", 1, "별별딜리버리 직영 자체 라이더 배차 (내부 어댑터)"),
        ("barogo", "바로고", "gorela", "서울 전역", 0,
         "", 0, "고릴라(Gorela) 표준 규격 어댑터 — 제휴 API 키 입력 시 연동 전환"),
        ("saenggakdaero", "생각대로", "webhook", "서울 전역", 0,
         "", 0, "표준 Webhook 어댑터 — 제휴 API 키 입력 시 연동 전환"),
        ("burung", "부릉", "webhook", "서울 전역", 0,
         "", 0, "표준 Webhook 어댑터 — 제휴 API 키 입력 시 연동 전환"),
        ("delion", "딜리온", "webhook", "서울 전역", 0,
         "", 0, "표준 Webhook 어댑터 — 제휴 API 키 입력 시 연동 전환"),
    ]
    agency_ids = {}
    for (code, name, atype, district, min_fee, phone, connected, note) in agencies_seed:
        cur = conn.execute(
            """INSERT INTO agencies (code, name, adapter_type, district, min_fee, phone, connected, active, is_demo, note, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,1,1,?,?,?)""",
            (code, name, atype, district, min_fee, phone, connected, note, now, now),
        )
        agency_ids[code] = cur.lastrowid  # 방금 삽입한 협력사 ID

    # 라우팅 규칙: 상점별 주/예비 협력사
    rules = [
        (store1_id, agency_ids["bbdl"], 1, "서대문구", 0),
        (store1_id, agency_ids["barogo"], 2, "", 0),
        (store1_id, agency_ids["delion"], 3, "", 0),
        (store2_id, agency_ids["barogo"], 1, "", 0),
        (store2_id, agency_ids["saenggakdaero"], 2, "", 0),
        (store2_id, agency_ids["burung"], 3, "", 0),
        (store3_id, agency_ids["burung"], 1, "", 0),
        (store3_id, agency_ids["bbdl"], 2, "", 0),
        (store3_id, agency_ids["barogo"], 3, "", 0),
    ]
    for sid, aid, prio, dist, mfee in rules:
        conn.execute(
            """INSERT INTO route_rules (store_id, agency_id, priority, district, min_fee, active, created_at)
               VALUES (?,?,?,?,?,1,?)""",
            (sid, aid, prio, dist, mfee, now),
        )

    admin_pw = os.environ.get("RELAY_ADMIN_PASSWORD", "Admin!2345")
    store_pw = os.environ.get("RELAY_STORE_PASSWORD", "Store!2345")
    agency_pw = os.environ.get("RELAY_AGENCY_PASSWORD", "Agency!2345")

    conn.execute(
        """INSERT INTO users (username, password_hash, role, display_name, store_id, agency_id, is_demo, active, created_at)
           VALUES (?,?,?,?,?,?,1,1,?)""",
        ("admin", generate_password_hash(admin_pw, method="scrypt"), "admin", "별별딜리버리 관리자", None, None, now),
    )
    conn.execute(
        """INSERT INTO users (username, password_hash, role, display_name, store_id, agency_id, is_demo, active, created_at)
           VALUES (?,?,?,?,?,?,1,1,?)""",
        ("store1", generate_password_hash(store_pw, method="scrypt"), "store", "별별분식 서대문점", store1_id, None, now),
    )
    conn.execute(
        """INSERT INTO users (username, password_hash, role, display_name, store_id, agency_id, is_demo, active, created_at)
           VALUES (?,?,?,?,?,?,1,1,?)""",
        ("agency1", generate_password_hash(agency_pw, method="scrypt"), "agency", "자체라이더(별별딜리버리)", None, agency_ids["bbdl"], now),
    )

    # 배달 플랫폼(배민·쿠팡이츠·요기요·땡겨요) 연동 — 데모 상점1에 기본 매핑(테스트/미연동)
    merchant_ids = {"baemin": "BM-S101", "coupangeats": "CE-2001", "yogiyo": "YG-3001", "ddangyo": "DD-4001"}
    for plat, mid in merchant_ids.items():
        secret = "bbr_wh_" + secrets.token_hex(20)
        conn.execute(
            """INSERT INTO platform_integrations (platform, store_id, merchant_ext_id, enabled, secret_hash, secret_obf, secret_mask, connected, created_at, updated_at)
               VALUES (?,?,?,1,?,?,?,0,?,?)""",
            (plat, store1_id, mid, sha256_hex(secret), obfuscate_value(conn, secret), mask_secret(secret), now, now),
        )


# ---------------------------------------------------------------------------
# 인증 / 세션 / 보안
# ---------------------------------------------------------------------------

LOGIN_FAILS = {}  # key -> [count, first_ts]
LOGIN_LOCK = None


def _rate_keys(ip, username):
    return f"acct:{ip}:{username.lower()}", f"ip:{ip}"


def check_login_rate(ip, username):
    now = time.time()
    acct_key, ip_key = _rate_keys(ip, username)
    for key, limit in ((acct_key, LOGIN_MAX_FAIL_PER_ACCOUNT), (ip_key, LOGIN_MAX_FAIL_PER_IP)):
        entry = LOGIN_FAILS.get(key)
        if entry and now - entry[1] < LOGIN_WINDOW_SEC and entry[0] >= limit:
            raise ApiError(429, "too_many_attempts", "로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.")


def record_login_fail(ip, username):
    now = time.time()
    for key in _rate_keys(ip, username):
        entry = LOGIN_FAILS.get(key)
        if not entry or now - entry[1] >= LOGIN_WINDOW_SEC:
            LOGIN_FAILS[key] = [1, now]
        else:
            entry[0] += 1


def clear_login_fail(ip, username):
    for key in _rate_keys(ip, username):
        LOGIN_FAILS.pop(key, None)


def reset_rate_limits():
    LOGIN_FAILS.clear()


def cookie_secure():
    env = os.environ.get("RELAY_COOKIE_SECURE")
    if env is not None:
        return env == "1"
    fwd = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return request.is_secure or fwd == "https"


def create_session(conn, user):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    now = utcnow()
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()[:64]
    ua = clean_str(request.headers.get("User-Agent", ""), 200)
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, ip, user_agent) VALUES (?,?,?,?,?,?,?)",
        (sha256_hex(token), user["id"], csrf, iso(now), iso(now + timedelta(hours=SESSION_HOURS)), ip, ua),
    )
    return token, csrf


def set_session_cookie(resp, token):
    resp.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_HOURS * 3600, httponly=True,
        samesite="Lax", secure=cookie_secure(), path="/",
    )
    return resp


def clear_session_cookie(resp):
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


def current_session():
    if "session" in g:
        return g.session
    g.session = None
    g.user = None
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    conn = db()
    row = conn.execute(
        """SELECT s.token_hash AS sess_hash, s.csrf_token, s.expires_at, u.*
           FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ?""",
        (sha256_hex(token),),
    ).fetchone()
    if row is None:
        return None
    if parse_iso(row["expires_at"]) <= utcnow() or not row["active"]:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (sha256_hex(token),))
        return None
    g.session = row
    g.user = row
    return row


def require_login(roles=None):
    user = current_session()
    if user is None:
        raise unauthorized()
    if roles and user["role"] not in roles:
        raise forbidden("이 페이지에 접근할 권한이 없습니다.")
    return user


def csrf_ok():
    """세션 인증 상태에서 상태 변경 요청의 CSRF 토큰 검증"""
    user = current_session()
    if user is None:
        return True  # 로그인 전(로그인 요청 등)은 별도 Origin 검사
    if request.headers.get("X-API-Key") or request.headers.get("X-Relay-Signature") or request.headers.get("X-Platform-Signature"):
        return True
    provided = request.headers.get("X-CSRF-Token") or request.form.get("_csrf") or ""
    return hmac.compare_digest(provided, user["csrf_token"])


def origin_ok():
    origin = request.headers.get("Origin")
    if not origin or origin == "null":
        return True
    try:
        parsed = urllib.parse.urlparse(origin)
        origin_host = parsed.netloc.lower()
    except Exception:
        return False
    return origin_host == request.host.lower()


def user_public(user):
    data = {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "displayName": user["display_name"],
        "isDemo": bool(user["is_demo"]),
        "storeId": user["store_id"],
        "agencyId": user["agency_id"],
    }
    if user["role"] == "store" and user["store_id"]:
        s = db().execute("SELECT code, name, district, channel FROM stores WHERE id=?", (user["store_id"],)).fetchone()
        if s:
            data["store"] = {"id": user["store_id"], "code": s["code"], "name": s["name"],
                             "district": s["district"], "channel": s["channel"]}
    if user["role"] == "agency" and user["agency_id"]:
        a = db().execute("SELECT code, name, adapter_type, connected FROM agencies WHERE id=?", (user["agency_id"],)).fetchone()
        if a:
            data["agency"] = {"id": user["agency_id"], "code": a["code"], "name": a["name"],
                              "adapterType": a["adapter_type"],
                              "adapterLabel": ADAPTER_LABELS.get(a["adapter_type"], a["adapter_type"]),
                              "connected": bool(a["connected"])}
    return data


# ---------------------------------------------------------------------------
# API 키
# ---------------------------------------------------------------------------

KEY_PREFIX = {"store": "bbr_sk_", "agency": "bbr_ak_"}


def generate_api_key(conn, owner_type, store_id=None, agency_id=None, label="기본 키", rotated_by=""):
    prefix = KEY_PREFIX[owner_type]
    raw = prefix + secrets.token_hex(4) + "_" + secrets.token_urlsafe(24)
    display_prefix = raw[: len(prefix) + 6] + "…"
    now = iso()
    # 기존 활성 키 회전(비활성화)
    if owner_type == "store":
        conn.execute(
            "UPDATE api_keys SET active=0, revoked_at=?, revoked_by=? WHERE owner_type='store' AND store_id=? AND active=1",
            (now, rotated_by or "rotation", store_id),
        )
    else:
        conn.execute(
            "UPDATE api_keys SET active=0, revoked_at=?, revoked_by=? WHERE owner_type='agency' AND agency_id=? AND active=1",
            (now, rotated_by or "rotation", agency_id),
        )
    cur = conn.execute(
        """INSERT INTO api_keys (owner_type, store_id, agency_id, label, key_prefix, key_hash, active, created_at)
           VALUES (?,?,?,?,?,?,1,?)""",
        (owner_type, store_id, agency_id, clean_str(label, 60) or "기본 키", display_prefix, sha256_hex(raw), now),
    )
    row = conn.execute("SELECT * FROM api_keys WHERE id=?", (cur.lastrowid,)).fetchone()
    return raw, row


def serialize_api_key(row):
    return {
        "id": row["id"],
        "ownerType": row["owner_type"],
        "label": row["label"],
        "keyPrefix": row["key_prefix"],
        "active": bool(row["active"]),
        "createdAt": row["created_at"],
        "lastUsedAt": row["last_used_at"],
        "revokedAt": row["revoked_at"],
        "revokedBy": row["revoked_by"],
    }


def extract_api_key():
    key = request.headers.get("X-API-Key") or ""
    if not key:
        auth = request.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            key = auth[7:].strip()
    return key.strip()


def authenticate_api_key(conn):
    """API 키 인증. 키 없음 -> None, 무효 -> ApiError(401), 유효 -> row"""
    key = extract_api_key()
    if not key:
        return None
    if len(key) < 12 or len(key) > 200:
        raise unauthorized("API 키가 올바르지 않습니다.", "invalid_api_key")
    row = conn.execute(
        "SELECT * FROM api_keys WHERE key_hash=? AND active=1", (sha256_hex(key),)
    ).fetchone()
    if row is None:
        raise unauthorized("API 키가 올바르지 않거나 폐기되었습니다.", "invalid_api_key")
    # 만료 등은 없음. last_used_at 갱신
    try:
        conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (iso(), row["id"]))
    except dbcompat.DatabaseError:
        pass
    return row


def require_store_key(conn):
    key = authenticate_api_key(conn)
    if key is None:
        raise unauthorized("X-API-Key 헤더에 상점 API 키가 필요합니다.", "api_key_required")
    if key["owner_type"] != "store":
        raise forbidden("상점 API 키가 아닙니다.", "forbidden_api_key_scope")
    return key


def require_agency_key(conn):
    key = authenticate_api_key(conn)
    if key is None:
        raise unauthorized("X-API-Key 헤더에 협력사 API 키가 필요합니다.", "api_key_required")
    if key["owner_type"] != "agency":
        raise forbidden("협력사 API 키가 아닙니다.", "forbidden_api_key_scope")
    return key


def require_admin_key_or_session(conn):
    """시뮬레이터 등: 관리자 세션 또는 (해당 협력사) API 키"""
    key = authenticate_api_key(conn)
    if key is not None:
        return {"kind": "key", "key": key}
    user = current_session()
    if user and user["role"] == "admin":
        return {"kind": "session", "user": user}
    if key is None and extract_api_key():
        raise unauthorized("API 키가 올바르지 않습니다.", "invalid_api_key")
    raise unauthorized("관리자 로그인 또는 API 키가 필요합니다.", "api_key_required")


# ---------------------------------------------------------------------------
# 직렬화
# ---------------------------------------------------------------------------


def get_store(conn, store_id):
    return conn.execute("SELECT * FROM stores WHERE id=?", (store_id,)).fetchone()


def get_agency(conn, agency_id):
    if not agency_id:
        return None
    return conn.execute("SELECT * FROM agencies WHERE id=?", (agency_id,)).fetchone()


def brief_store(s):
    if not s:
        return None
    return {"id": s["id"], "code": s["code"], "name": s["name"], "district": s["district"],
            "businessNumber": s["business_number"], "active": bool(s["active"])}


def brief_agency(a):
    if not a:
        return None
    return {
        "id": a["id"], "code": a["code"], "name": a["name"],
        "adapterType": a["adapter_type"],
        "adapterLabel": ADAPTER_LABELS.get(a["adapter_type"], a["adapter_type"]),
        "connected": bool(a["connected"]), "active": bool(a["active"]),
        "district": a["district"],
    }


def expected_pickup_at(row, settings):
    if row["status"] not in ACTIVE_STATUSES:
        return None
    base = row["accepted_at"] or row["offered_at"] or row["created_at"]
    mins = settings["expected_pickup_minutes"]
    if not row["accepted_at"]:
        mins += 10
    return iso(parse_iso(base) + timedelta(minutes=mins))


def serialize_order(conn, row, detail=False):
    store = get_store(conn, row["store_id"])
    assigned = get_agency(conn, row["assigned_agency_id"])
    offered = get_agency(conn, row["offered_agency_id"])
    settings = get_settings_typed(conn)
    data = {
        "id": row["id"],
        "orderId": row["order_id"],
        "orderAgencyOrderId": row["order_agency_order_id"],
        "store": brief_store(store),
        "channel": row["channel"],
        "channelLabel": CHANNEL_LABELS.get(row["channel"], row["channel"]),
        "pickup": {"address": row["pickup_address"], "detail": row["pickup_detail"], "contact": row["pickup_contact"]},
        "drop": {"address": row["drop_address"], "detail": row["drop_detail"], "contact": row["drop_contact"]},
        "distanceKm": row["distance_km"],
        "deliveryFee": row["delivery_fee"],
        "relayFee": row["relay_fee"],
        "itemsAmount": row["items_amount"],
        "itemsSummary": row["items_summary"],
        "paymentMethod": row["payment_method"],
        "paymentLabel": PAYMENT_LABELS.get(row["payment_method"], row["payment_method"]),
        "memo": row["memo"],
        "district": row["district"],
        "status": row["status"],
        "statusLabel": STATUS_LABELS.get(row["status"], row["status"]),
        "agency": brief_agency(assigned),
        "offeredAgency": brief_agency(offered),
        "attemptCount": row["attempt_count"],
        "expectedPickupAt": expected_pickup_at(row, settings),
        "source": row["source"],
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "offeredAt": row["offered_at"],
        "acceptedAt": row["accepted_at"],
        "pickedUpAt": row["picked_up_at"],
        "completedAt": row["completed_at"],
        "canceledAt": row["canceled_at"],
        "cancelReason": row["cancel_reason"],
    }
    if detail:
        events = conn.execute(
            """SELECT e.*, e.status AS event_status FROM order_events e WHERE e.order_pk=? ORDER BY e.id ASC""",
            (row["id"],),
        ).fetchall()
        data["timeline"] = [
            {"id": e["id"], "status": e["status"],
             "statusLabel": EVENT_STATUS_LABELS.get(e["status"], e["status"]),
             "source": e["source"], "message": e["message"], "createdAt": e["created_at"]}
            for e in events
        ]
        attempts = conn.execute(
            """SELECT at.*, ag.name AS agency_name, ag.code AS agency_code
               FROM order_attempts at JOIN agencies ag ON ag.id = at.agency_id
               WHERE at.order_pk=? ORDER BY at.attempt_no ASC""",
            (row["id"],),
        ).fetchall()
        data["attempts"] = [
            {"id": a["id"], "attemptNo": a["attempt_no"], "agencyId": a["agency_id"],
             "agencyCode": a["agency_code"], "agencyName": a["agency_name"],
             "status": a["status"], "offeredAt": a["offered_at"],
             "respondedAt": a["responded_at"], "note": a["note"]}
            for a in attempts
        ]
        hooks = conn.execute(
            "SELECT * FROM webhook_deliveries WHERE order_pk=? ORDER BY id DESC LIMIT 30", (row["id"],)
        ).fetchall()
        data["webhooks"] = [serialize_webhook(h) for h in hooks]
    return data


def serialize_store(conn, s):
    keys = conn.execute(
        "SELECT * FROM api_keys WHERE owner_type='store' AND store_id=? ORDER BY id DESC LIMIT 5", (s["id"],)
    ).fetchall()
    rules = conn.execute("SELECT COUNT(*) AS c FROM route_rules WHERE store_id=? AND active=1", (s["id"],)).fetchone()["c"]
    orders_count = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE store_id=?", (s["id"],)).fetchone()["c"]
    return {
        "id": s["id"], "code": s["code"], "name": s["name"],
        "businessNumber": s["business_number"], "district": s["district"],
        "ownerName": s["owner_name"], "phone": s["phone"], "address": s["address"],
        "channel": s["channel"], "channelLabel": CHANNEL_LABELS.get(s["channel"], s["channel"]),
        "routePolicy": s["route_policy"],
        "routePolicyLabel": ROUTE_POLICY_LABELS.get(s["route_policy"], s["route_policy"]),
        "active": bool(s["active"]), "isDemo": bool(s["is_demo"]),
        "routeRuleCount": rules, "orderCount": orders_count,
        "apiKeys": [serialize_api_key(k) for k in keys],
        "hasActiveApiKey": any(bool(k["active"]) for k in keys),
        "createdAt": s["created_at"], "updatedAt": s["updated_at"],
    }


def serialize_agency(conn, a):
    keys = conn.execute(
        "SELECT * FROM api_keys WHERE owner_type='agency' AND agency_id=? ORDER BY id DESC LIMIT 5", (a["id"],)
    ).fetchall()
    rules = conn.execute("SELECT COUNT(*) AS c FROM route_rules WHERE agency_id=? AND active=1", (a["id"],)).fetchone()["c"]
    return {
        "id": a["id"], "code": a["code"], "name": a["name"],
        "adapterType": a["adapter_type"],
        "adapterLabel": ADAPTER_LABELS.get(a["adapter_type"], a["adapter_type"]),
        "district": a["district"], "minFee": a["min_fee"], "phone": a["phone"],
        "apiBaseUrl": a["api_base_url"],
        "hasApiKey": bool(a["api_key"]),
        "webhookUrl": a["webhook_url"],
        "hasWebhookSecret": bool(a["webhook_secret"]),
        "connected": bool(a["connected"]),
        "connectionLabel": "연동됨" if a["connected"] else "테스트/미연동",
        "active": bool(a["active"]), "isDemo": bool(a["is_demo"]), "note": a["note"],
        "routeRuleCount": rules,
        "apiKeys": [serialize_api_key(k) for k in keys],
        "hasActiveApiKey": any(bool(k["active"]) for k in keys),
        "createdAt": a["created_at"], "updatedAt": a["updated_at"],
    }


def serialize_webhook(h):
    return {
        "id": h["id"], "orderPk": h["order_pk"], "agencyId": h["agency_id"],
        "event": h["event"], "targetUrl": h["target_url"],
        "status": h["status"], "httpStatus": h["http_status"], "error": h["error"],
        "attempt": h["attempt"], "hasSignature": bool(h["signature"]),
        "createdAt": h["created_at"], "deliveredAt": h["delivered_at"],
        "payload": h["payload"],
    }


# ---------------------------------------------------------------------------
# 라우팅 엔진
# ---------------------------------------------------------------------------


def agency_covers(agency_row, district):
    if not district:
        return True
    d = (agency_row["district"] or "").strip()
    if not d:
        return True
    if any(k in d for k in ("서울", "전역", "수도권", "전국")):
        return True
    return district in d


def get_route_candidates(conn, order_row):
    """주문에 대한 협력사 후보 목록(우선순위 순).
    1) 상점의 활성 라우팅 규칙(권역/최소 배달료 조건 충족)
    2) 규칙이 없거나 모두 조건 미충족이면 상점 정책(priority/min_fee/district_first) 기반 자동 후보
    """
    store = get_store(conn, order_row["store_id"])
    district = order_row["district"] or ""
    fee = order_row["delivery_fee"] or 0
    rules = conn.execute(
        """SELECT rr.id AS rule_id, rr.priority, rr.district AS rule_district, rr.min_fee AS rule_min_fee, a.*
           FROM route_rules rr JOIN agencies a ON a.id = rr.agency_id
           WHERE rr.store_id=? AND rr.active=1 AND a.active=1
           ORDER BY rr.priority ASC, rr.id ASC""",
        (order_row["store_id"],),
    ).fetchall()
    cands = []
    seen = set()
    for r in rules:
        if r["id"] in seen:
            continue
        if r["rule_district"] and district and district not in r["rule_district"]:
            continue
        if r["rule_min_fee"] and fee < r["rule_min_fee"]:
            continue
        if not agency_covers(r, district):
            continue
        if r["min_fee"] and fee < r["min_fee"]:
            continue
        seen.add(r["id"])
        cands.append(r)
    if cands:
        return cands, "rule"
    all_ag = conn.execute("SELECT * FROM agencies WHERE active=1 ORDER BY id ASC").fetchall()
    auto = [a for a in all_ag if agency_covers(a, district) and fee >= (a["min_fee"] or 0)]
    policy = store["route_policy"] if store else "priority"
    if policy == "min_fee":
        auto.sort(key=lambda a: (a["min_fee"] or 0, a["id"]))
    elif policy == "district_first":
        auto.sort(key=lambda a: (0 if district and district in (a["district"] or "") else 1, a["id"]))
    return auto, "auto"


def add_event(conn, order_pk, status, source, message=""):
    conn.execute(
        "INSERT INTO order_events (order_pk, status, source, message, created_at) VALUES (?,?,?,?,?)",
        (order_pk, status, source, clean_str(message, 400), iso()),
    )


def offer_next(conn, order_pk, source="system", explicit_agency_id=None, reason=""):
    """다음 협력사에 배차 요청. explicit_agency_id가 있으면 해당 협력사로 수동 재라우팅."""
    order = conn.execute("SELECT * FROM orders WHERE id=?", (order_pk,)).fetchone()
    if order is None:
        return None
    if order["status"] in TERMINAL_STATUSES:
        return order
    tried = {
        r["agency_id"]
        for r in conn.execute(
            "SELECT agency_id FROM order_attempts WHERE order_pk=?",
            (order_pk,),
        ).fetchall()
    }
    target = None
    if explicit_agency_id:
        target = conn.execute("SELECT * FROM agencies WHERE id=?", (explicit_agency_id,)).fetchone()
        if target is None:
            raise bad_request("지정한 협력사를 찾을 수 없습니다.")
        if not target["active"]:
            raise bad_request("일시정지된 협력사로는 라우팅할 수 없습니다.")
    else:
        candidates, _mode = get_route_candidates(conn, order)
        for c in candidates:
            if c["id"] not in tried and c["active"]:
                target = c
                break
    now = iso()
    # 진행 중이던 배차요청 시도 정리
    conn.execute(
        "UPDATE order_attempts SET status='REROUTED', responded_at=? WHERE order_pk=? AND status='OFFERED'",
        (now, order_pk),
    )
    if target is None:
        conn.execute(
            "UPDATE orders SET status='FAILED', offered_agency_id=NULL, offered_at=NULL, assigned_agency_id=NULL, accepted_at=NULL, updated_at=? WHERE id=?",
            (now, order_pk),
        )
        msg = "배정 가능한 협력사 없음 — 자동 전환 실패"
        if reason:
            msg += f" ({reason})"
        add_event(conn, order_pk, "FAILED", source, msg)
        return conn.execute("SELECT * FROM orders WHERE id=?", (order_pk,)).fetchone()

    attempt_no = (order["attempt_count"] or 0) + 1
    conn.execute(
        "INSERT INTO order_attempts (order_pk, agency_id, attempt_no, status, offered_at, note) VALUES (?,?,?,'OFFERED',?,?)",
        (order_pk, target["id"], attempt_no, now, clean_str(reason, 120)),
    )
    conn.execute(
        """UPDATE orders SET status='OFFERED', offered_agency_id=?, offered_at=?, attempt_count=?,
           assigned_agency_id=NULL, accepted_at=NULL, updated_at=? WHERE id=?""",
        (target["id"], now, attempt_no, now, order_pk),
    )
    msg = f"배차요청 → {target['name']} (시도 {attempt_no})"
    if reason:
        msg = f"{reason} · {msg}"
    add_event(conn, order_pk, "OFFERED", source, msg)
    fresh = conn.execute("SELECT * FROM orders WHERE id=?", (order_pk,)).fetchone()
    send_webhook(conn, fresh, target, "order.offered", extra={"reason": reason, "attemptNo": attempt_no})
    return fresh


def _agency_of_conflict(order, agency_id):
    return order["offered_agency_id"] == agency_id or order["assigned_agency_id"] == agency_id


def agency_accept(conn, order, agency, source="agency"):
    now = iso()
    if order["status"] == "ACCEPTED" and order["assigned_agency_id"] == agency["id"]:
        return order, True
    if order["status"] != "OFFERED" or order["offered_agency_id"] != agency["id"]:
        raise conflict("현재 이 협력사에 배차 요청된 주문이 아닙니다.", "invalid_transition")
    conn.execute(
        "UPDATE order_attempts SET status='ACCEPTED', responded_at=? WHERE order_pk=? AND status='OFFERED' AND agency_id=?",
        (now, order["id"], agency["id"]),
    )
    conn.execute(
        "UPDATE orders SET status='ACCEPTED', assigned_agency_id=?, accepted_at=?, updated_at=? WHERE id=?",
        (agency["id"], now, now, order["id"]),
    )
    add_event(conn, order["id"], "ACCEPTED", source, f"{agency['name']} 배차완료 (수락)")
    return conn.execute("SELECT * FROM orders WHERE id=?", (order["id"],)).fetchone(), False


def agency_reject(conn, order, agency, source="agency", note=""):
    if order["status"] != "OFFERED" or order["offered_agency_id"] != agency["id"]:
        # 이미 거절한 시도가 있으면 멱등 처리
        done = conn.execute(
            "SELECT 1 FROM order_attempts WHERE order_pk=? AND agency_id=? AND status IN ('REJECTED','TIMEOUT')",
            (order["id"], agency["id"]),
        ).fetchone()
        if done:
            return order, True
        raise conflict("현재 이 협력사에 배차 요청된 주문이 아닙니다.", "invalid_transition")
    now = iso()
    conn.execute(
        "UPDATE order_attempts SET status='REJECTED', responded_at=?, note=? WHERE order_pk=? AND status='OFFERED' AND agency_id=?",
        (now, clean_str(note, 120), order["id"], agency["id"]),
    )
    conn.execute(
        "UPDATE orders SET updated_at=? WHERE id=?",
        (now, order["id"]),
    )
    msg = f"{agency['name']} 거절 → 다음 협력사 자동 전환"
    if note:
        msg += f" ({clean_str(note, 120)})"
    add_event(conn, order["id"], "REJECTED", source, msg)
    fresh = offer_next(conn, order["id"], source="system", reason=f"{agency['name']} 거절")
    return fresh, False


def agency_pickup(conn, order, agency, source="agency"):
    if order["status"] == "PICKED_UP" and order["assigned_agency_id"] == agency["id"]:
        return order, True
    if order["status"] != "ACCEPTED" or order["assigned_agency_id"] != agency["id"]:
        raise conflict("배차완료 상태의 담당 협력사만 픽업 처리할 수 있습니다.", "invalid_transition")
    now = iso()
    conn.execute(
        "UPDATE orders SET status='PICKED_UP', picked_up_at=?, updated_at=? WHERE id=?",
        (now, now, order["id"]),
    )
    add_event(conn, order["id"], "PICKED_UP", source, f"{agency['name']} 픽업완료")
    return conn.execute("SELECT * FROM orders WHERE id=?", (order["id"],)).fetchone(), False


def agency_complete(conn, order, agency, source="agency"):
    if order["status"] == "COMPLETED" and order["assigned_agency_id"] == agency["id"]:
        return order, True
    if order["status"] != "PICKED_UP" or order["assigned_agency_id"] != agency["id"]:
        raise conflict("픽업완료 상태의 담당 협력사만 배달완료 처리할 수 있습니다.", "invalid_transition")
    now = iso()
    conn.execute(
        "UPDATE orders SET status='COMPLETED', completed_at=?, updated_at=? WHERE id=?",
        (now, now, order["id"]),
    )
    add_event(conn, order["id"], "COMPLETED", source, f"{agency['name']} 배달완료")
    return conn.execute("SELECT * FROM orders WHERE id=?", (order["id"],)).fetchone(), False


def cancel_order(conn, order, by_label, source="store", reason="", allow_after_pickup=False):
    if order["status"] == "CANCELED":
        return order, True
    if order["status"] in TERMINAL_STATUSES:
        raise conflict("이미 종료된 주문은 취소할 수 없습니다.", "invalid_transition")
    if order["status"] == "PICKED_UP" and not allow_after_pickup:
        raise conflict("픽업 이후에는 담당자(관리자)만 취소할 수 있습니다.", "invalid_transition")
    now = iso()
    notify_agency = get_agency(conn, order["offered_agency_id"] or order["assigned_agency_id"])
    conn.execute(
        "UPDATE order_attempts SET status='CANCELED', responded_at=? WHERE order_pk=? AND status IN ('OFFERED','ACCEPTED')",
        (now, order["id"]),
    )
    conn.execute(
        """UPDATE orders SET status='CANCELED', canceled_at=?, cancel_reason=?, offered_agency_id=NULL,
           offered_at=NULL, updated_at=? WHERE id=?""",
        (now, clean_str(reason, 200), now, order["id"]),
    )
    msg = f"{by_label} 취소"
    if reason:
        msg += f" — {clean_str(reason, 200)}"
    add_event(conn, order["id"], "CANCELED", source, msg)
    fresh = conn.execute("SELECT * FROM orders WHERE id=?", (order["id"],)).fetchone()
    if notify_agency:
        send_webhook(conn, fresh, notify_agency, "order.canceled", extra={"reason": reason})
    return fresh, False


def apply_agency_event(conn, order, agency, event_name, source="api", note=""):
    ev = (event_name or "").strip().upper()
    mapping = {
        "DISPATCHED": "ACCEPTED",
        "ACCEPTED": "ACCEPTED",
        "PICKED_UP": "PICKED_UP",
        "COMPLETED": "COMPLETED",
        "CANCELED": "CANCELED",
        "CANCELLED": "CANCELED",
        "REJECTED": "REJECTED",
    }
    if ev not in mapping:
        raise bad_request("지원하지 않는 이벤트입니다. (DISPATCHED, PICKED_UP, COMPLETED, CANCELED, REJECTED)", "invalid_event")
    action = mapping[ev]
    if agency is None:
        raise forbidden("이 주문에 배정/요청된 협력사만 상태를 갱신할 수 있습니다.")
    if action == "ACCEPTED":
        return agency_accept(conn, order, agency, source)
    if action == "REJECTED":
        return agency_reject(conn, order, agency, source, note)
    if action == "PICKED_UP":
        return agency_pickup(conn, order, agency, source)
    if action == "COMPLETED":
        return agency_complete(conn, order, agency, source)
    if action == "CANCELED":
        if _agency_of_conflict(order, agency["id"]):
            fresh, unchanged = cancel_order(conn, order, f"{agency['name']} 협력사", source=source,
                                            reason=note or "협력사 취소", allow_after_pickup=True)
            return fresh, unchanged
        if order["status"] == "CANCELED":
            return order, True
        raise conflict("이 협력사에 배정된 주문이 아닙니다.", "invalid_transition")
    raise bad_request("지원하지 않는 이벤트입니다.", "invalid_event")


def sweep_timeouts(conn=None):
    """응답 시간이 초과된 배차요청을 다음 협력사로 자동 전환."""
    own = conn is None
    if own:
        conn = connect_db()
    changed = 0
    try:
        timeout = get_settings_typed(conn)["fallback_timeout_seconds"]
        if timeout <= 0:
            return 0
        now = utcnow()
        rows = conn.execute("SELECT id, offered_at FROM orders WHERE status='OFFERED' AND offered_at IS NOT NULL").fetchall()
        for r in rows:
            offered_at = parse_iso(r["offered_at"])
            if offered_at and (now - offered_at).total_seconds() >= timeout:
                with tx(conn):
                    cur = conn.execute("SELECT * FROM orders WHERE id=? AND status='OFFERED'", (r["id"],)).fetchone()
                    if cur is None:
                        continue
                    conn.execute(
                        "UPDATE order_attempts SET status='TIMEOUT', responded_at=?, note='응답 시간 초과' WHERE order_pk=? AND status='OFFERED'",
                        (iso(), cur["id"]),
                    )
                    add_event(conn, cur["id"], "TIMEOUT", "system",
                              f"응답 시간 초과({timeout}초) → 다음 협력사 자동 전환")
                    offer_next(conn, cur["id"], source="system", reason="응답 시간 초과")
                changed += 1
    except dbcompat.OperationalError:
        # 동시 요청으로 인한 잠금 충돌은 다음 요청에서 재시도
        pass
    finally:
        if own:
            conn.close()
    return changed


# ---------------------------------------------------------------------------
# 아웃바운드 웹훅 (HMAC-SHA256 서명)
# ---------------------------------------------------------------------------


def sign_payload(secret, body_bytes):
    return "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


def verify_signature(secret, body_bytes, header_value):
    if not secret or not header_value:
        return False
    expected = sign_payload(secret, body_bytes)
    provided = header_value.strip()
    if not provided.startswith("sha256="):
        provided = "sha256=" + provided
    return hmac.compare_digest(expected, provided)


def build_webhook_payload(conn, order, agency, event, extra=None):
    store = get_store(conn, order["store_id"])
    payload = {
        "event": event,
        "sentAt": iso(),
        "orderId": order["order_id"],
        "orderAgencyOrderId": order["order_agency_order_id"],
        "status": order["status"],
        "statusLabel": STATUS_LABELS.get(order["status"], order["status"]),
        "agency": {"code": agency["code"], "name": agency["name"]},
        "store": {"code": store["code"], "name": store["name"], "district": store["district"]},
        "channel": order["channel"],
        "pickup": {"address": order["pickup_address"], "detail": order["pickup_detail"], "contact": order["pickup_contact"]},
        "drop": {"address": order["drop_address"], "detail": order["drop_detail"], "contact": order["drop_contact"]},
        "deliveryFee": order["delivery_fee"],
        "relayFee": order["relay_fee"],
        "paymentMethod": order["payment_method"],
        "distanceKm": order["distance_km"],
        "memo": order["memo"],
        "attemptCount": order["attempt_count"],
    }
    if extra:
        payload.update(extra)
    return payload


def send_webhook(conn, order, agency, event, extra=None, retry_of=None):
    payload = build_webhook_payload(conn, order, agency, event, extra)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    url = (agency["webhook_url"] or "").strip()
    secret = agency["webhook_secret"] or ""
    signature = sign_payload(secret, body) if secret else ""
    now = iso()
    attempt = 1
    if retry_of is not None:
        attempt = (retry_of["attempt"] or 1) + 1

    if not url:
        cur = conn.execute(
            """INSERT INTO webhook_deliveries (order_pk, agency_id, event, target_url, payload, signature, status, error, attempt, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (order["id"], agency["id"], event, "", body.decode("utf-8"), signature, "skipped",
             "미연동(테스트) — 웹훅 URL 미설정", attempt, now),
        )
        return conn.execute("SELECT * FROM webhook_deliveries WHERE id=?", (cur.lastrowid,)).fetchone()

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "ByeolByeolRelayHub/1.0 webhook-relay",
        "X-Relay-Event": event,
        "X-Relay-Order-Id": order["order_id"],
    }
    if signature:
        headers["X-Relay-Signature"] = signature
        headers["X-Relay-Timestamp"] = now

    status, http_status, error = "failed", None, ""
    try:
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=3) as resp:
            http_status = resp.status
            resp.read(2048)
            status = "delivered" if 200 <= http_status < 300 else "failed"
    except urllib.error.HTTPError as e:
        http_status = e.code
        error = f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        error = clean_str(f"{type(e).__name__}: {e}", 200)

    cur = conn.execute(
        """INSERT INTO webhook_deliveries (order_pk, agency_id, event, target_url, payload, signature, status, http_status, error, attempt, created_at, delivered_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (order["id"], agency["id"], event, url, body.decode("utf-8"), signature, status,
         http_status, error, attempt, now, iso() if status == "delivered" else None),
    )
    return conn.execute("SELECT * FROM webhook_deliveries WHERE id=?", (cur.lastrowid,)).fetchone()


# ---------------------------------------------------------------------------
# Flask 앱
# ---------------------------------------------------------------------------

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
app.config["JSON_AS_ASCII"] = False
app.json.ensure_ascii = False
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)


@app.after_request
def add_security_headers(resp):
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
    resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    fwd = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if request.is_secure or fwd == "https":
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.path.startswith("/api/") or (resp.mimetype or "").startswith("text/html"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.before_request
def before_request_hooks():
    if request.path.startswith("/static/"):
        return None
    # 세션 로드
    current_session()
    # 상태 변경 요청 보호
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.path.startswith("/api/"):
            if not origin_ok():
                return jsonify({"ok": False, "error": "bad_origin", "message": "허용되지 않은 Origin 입니다."}), 403
            if not csrf_ok():
                return jsonify({"ok": False, "error": "csrf_failed", "message": "CSRF 토큰이 유효하지 않습니다."}), 403
    # 응답 지연 자동 전환
    if request.path.startswith("/api/") and request.path not in ("/api/auth/login",):
        try:
            sweep_timeouts()
        except Exception:  # noqa: BLE001
            pass
    return None


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        try:
            conn.close()
        except dbcompat.DatabaseError:
            pass


@app.errorhandler(ApiError)
def handle_api_error(e):
    body = {"ok": False, "error": e.code, "message": e.message}
    body.update(e.extra)
    return jsonify(body), e.status


@app.errorhandler(404)
def handle_404(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "not_found", "message": "요청한 API 경로를 찾을 수 없습니다."}), 404
    return render_template("not_found.html", active=""), 404


@app.errorhandler(405)
def handle_405(e):
    return jsonify({"ok": False, "error": "method_not_allowed", "message": "허용되지 않은 HTTP 메서드입니다."}), 405


@app.errorhandler(500)
def handle_500(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "server_error", "message": "서버 오류가 발생했습니다."}), 500
    return render_template("not_found.html", active=""), 500


@app.context_processor
def inject_globals():
    return {
        "APP_NAME": APP_NAME,
        "APP_SHORT": APP_SHORT,
        "APP_NAME_EN": APP_NAME_EN,
        "APP_VERSION": APP_VERSION,
        "BUSINESS": BUSINESS,
        "DEMO_ACCOUNTS": DEMO_ACCOUNTS,
        "DEMO_HINTS_SHOWN": demo_hints_shown(),
    }


# ---------------------------------------------------------------------------
# 페이지 라우트
# ---------------------------------------------------------------------------


def page(template, active=""):
    resp = make_response(render_template(template, active=active))
    return resp


@app.get("/")
def page_portal():
    return page("portal.html", "portal")


@app.get("/admin")
def page_admin():
    return page("admin.html", "admin")


@app.get("/store")
def page_store():
    return page("store.html", "store")


@app.get("/agency")
def page_agency():
    return page("agency.html", "agency")


@app.get("/api-docs")
def page_api_docs():
    return page("api_docs.html", "api-docs")


@app.get("/docs")
def page_docs_redirect():
    return redirect("/api-docs", code=302)


@app.get("/privacy")
def page_privacy():
    return page("privacy.html", "privacy")


@app.get("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(BASE_DIR, "static", "img"), "favicon.png", mimetype="image/png")


@app.get("/manifest.json")
def pwa_manifest():
    data = {
        "name": APP_NAME,
        "short_name": APP_SHORT,
        "description": "상점(주문채널)과 배달대행사(협력사)를 잇는 별별딜리버리 서울용산본부 (팀브로) 콜 중계 허브",
        "lang": "ko",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#0b0e17",
        "theme_color": "#4f46e5",
        "icons": [
            {"src": "/static/img/logo-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/img/logo-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/img/logo-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "관리자 센터", "url": "/admin", "icons": [{"src": "/static/img/logo-192.png", "sizes": "192x192"}]},
            {"name": "상점 포털", "url": "/store", "icons": [{"src": "/static/img/logo-192.png", "sizes": "192x192"}]},
            {"name": "협력사 포털", "url": "/agency", "icons": [{"src": "/static/img/logo-192.png", "sizes": "192x192"}]},
        ],
    }
    resp = make_response(jsonify(data))
    resp.headers["Content-Type"] = "application/manifest+json; charset=utf-8"
    return resp


@app.get("/sw.js")
def service_worker():
    resp = make_response(send_from_directory(os.path.join(BASE_DIR, "static"), "sw.js", mimetype="application/javascript"))
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@app.get("/.well-known/assetlinks.json")
@app.get("/assetlinks.json")
def assetlinks():
    path = os.path.join(BASE_DIR, "assetlinks.json")
    if os.path.exists(path):
        resp = make_response(send_from_directory(BASE_DIR, "assetlinks.json", mimetype="application/json"))
    else:
        # assetlinks.json 파일이 없을 때의 빈 배열 플레이스홀더
        resp = make_response(jsonify([]))
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/health")
@app.get("/healthz")
def health():
    try:
        conn = db()
        conn.execute("SELECT 1").fetchone()
        return jsonify({"status": "ok", "service": "byulbyul-relay", "version": APP_VERSION,
                        "db": "ok", "dbBackend": db_backend(), "time": iso()}), 200
    except Exception:  # noqa: BLE001
        return jsonify({"status": "error", "service": "byulbyul-relay", "db": "error",
                        "dbBackend": db_backend(), "time": iso()}), 503


# ---------------------------------------------------------------------------
# 공개 API
# ---------------------------------------------------------------------------


@app.get("/api/public/stats")
def api_public_stats():
    conn = db()
    s = get_settings_typed(conn)
    today = kst_today_str()
    stores = conn.execute("SELECT COUNT(*) c FROM stores WHERE active=1").fetchone()["c"]
    agencies = conn.execute("SELECT COUNT(*) c FROM agencies WHERE active=1").fetchone()["c"]
    connected = conn.execute("SELECT COUNT(*) c FROM agencies WHERE active=1 AND connected=1").fetchone()["c"]
    all_orders = conn.execute("SELECT status, created_at, completed_at FROM orders").fetchall()
    today_orders = [o for o in all_orders if kst_date_of(o["created_at"]) == today]
    today_completed = [o for o in today_orders if o["status"] == "COMPLETED"]
    terminal = [o for o in all_orders if o["status"] in TERMINAL_STATUSES]
    completed = [o for o in all_orders if o["status"] == "COMPLETED"]
    return jsonify({
        "ok": True,
        "stores": stores,
        "agencies": agencies,
        "connectedAgencies": connected,
        "todayOrders": len(today_orders),
        "todayCompleted": len(today_completed),
        "totalOrders": len(all_orders),
        "completionRate": round(len(completed) / len(terminal) * 100) if terminal else 0,
        "coverageDistricts": s["coverage_districts"],
        "relayFeeRate": s["relay_fee_rate"],
        "fallbackTimeoutSeconds": s["fallback_timeout_seconds"],
        "baseFee": s["base_fee"],
        "baseDistanceKm": s["base_distance_km"],
        "per100mFee": s["per_100m_fee"],
    })


@app.get("/api/public/fee-estimate")
def api_public_fee_estimate():
    conn = db()
    distance = as_float(request.args.get("distanceKm"), default=2.0, minimum=0, maximum=100)
    fee = estimate_fee(conn, distance)
    return jsonify({"ok": True, "distanceKm": distance, "estimatedFee": fee})


@app.get("/api/public/agencies")
def api_public_agencies():
    conn = db()
    rows = conn.execute("SELECT * FROM agencies WHERE active=1 ORDER BY id").fetchall()
    return jsonify({"ok": True, "agencies": [
        {"code": a["code"], "name": a["name"], "adapterType": a["adapter_type"],
         "adapterLabel": ADAPTER_LABELS.get(a["adapter_type"], a["adapter_type"]),
         "district": a["district"], "connected": bool(a["connected"])}
        for a in rows
    ]})


# ---------------------------------------------------------------------------
# 인증 API
# ---------------------------------------------------------------------------


@app.post("/api/auth/login")
def api_login():
    data = request.get_json(silent=True) or {}
    username = clean_str(data.get("username"), 60).lower()
    password = data.get("password") or ""
    role = clean_str(data.get("role"), 20).lower()
    if not username or not password:
        raise bad_request("아이디와 비밀번호를 입력해 주세요.")
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    check_login_rate(ip, username)
    conn = db()
    user = conn.execute(
        "SELECT * FROM users WHERE lower(username)=? AND active=1", (username,)
    ).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        record_login_fail(ip, username)
        raise ApiError(401, "invalid_credentials", "아이디 또는 비밀번호가 올바르지 않습니다.")
    if role and user["role"] != role:
        raise forbidden(f"이 계정은 {user['role']} 권한 계정입니다.", "role_mismatch")
    clear_login_fail(ip, username)
    with tx(conn):
        token, csrf = create_session(conn, user)
    resp = jsonify({"ok": True, "user": user_public(user), "csrf": csrf})
    set_session_cookie(resp, token)
    return resp


@app.post("/api/auth/logout")
def api_logout():
    user = current_session()
    conn = db()
    if user is not None:
        with tx(conn):
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (user["sess_hash"],))
    resp = jsonify({"ok": True})
    clear_session_cookie(resp)
    return resp


@app.get("/api/auth/me")
def api_me():
    user = current_session()
    if user is None:
        return jsonify({"ok": True, "user": None, "csrf": None})
    return jsonify({"ok": True, "user": user_public(user), "csrf": user["csrf_token"]})


# ---------------------------------------------------------------------------
# 주문 생성 공통
# ---------------------------------------------------------------------------


def next_order_id(conn):
    today = utcnow().astimezone(KST).strftime("%y%m%d")
    prefix = f"RLY-{today}-"
    row = conn.execute(
        "SELECT order_id FROM orders WHERE order_id LIKE ? ORDER BY order_id DESC LIMIT 1", (prefix + "%",)
    ).fetchone()
    seq = 1
    if row:
        try:
            seq = int(row["order_id"].split("-")[-1]) + 1
        except ValueError:
            seq = 1
    while True:
        candidate = f"{prefix}{seq:04d}"
        if conn.execute("SELECT 1 FROM orders WHERE order_id=?", (candidate,)).fetchone() is None:
            return candidate
        seq += 1


def find_order(conn, oid):
    if oid is None:
        return None
    oid = str(oid).strip()
    if not oid:
        return None
    row = conn.execute("SELECT * FROM orders WHERE order_id=?", (oid,)).fetchone()
    if row:
        return row
    if oid.isdigit():
        return conn.execute("SELECT * FROM orders WHERE id=?", (int(oid),)).fetchone()
    return None


@app.post("/api/store/orders")
def api_store_create_order():
    user = require_login(("store",))
    payload = request.get_json(silent=True) or {}
    conn = db()
    with tx(conn):
        order, replay = create_order(conn, user["store_id"], payload, source="portal", created_by=user["username"])
    return jsonify({"ok": True, "order": serialize_order(conn, order, detail=True), "idempotentReplay": replay}), 201


def create_order(conn, store_id, payload, source="portal", created_by="", order_agency_order_id=None):
    store = get_store(conn, store_id)
    if store is None or not store["active"]:
        raise bad_request("상점이 없거나 일시정지 상태입니다.", "store_inactive")
    agency_oid = payload.get("orderAgencyOrderId")
    if agency_oid is None:
        agency_oid = payload.get("order_agency_order_id")
    if order_agency_order_id is not None:
        agency_oid = order_agency_order_id
    agency_oid = clean_str(agency_oid, 120) or None
    if agency_oid:
        existing = conn.execute(
            "SELECT * FROM orders WHERE store_id=? AND order_agency_order_id=?", (store_id, agency_oid)
        ).fetchone()
        if existing:
            return existing, True

    pickup_addr = clean_str(payload.get("pickupAddress") or payload.get("pickup_address")
                            or (payload.get("pickup") or {}).get("address"), 200)
    pickup_detail = clean_str(payload.get("pickupDetail") or payload.get("pickup_detail")
                              or (payload.get("pickup") or {}).get("detail"), 120)
    pickup_contact = clean_str(payload.get("pickupContact") or payload.get("pickup_contact")
                               or (payload.get("pickup") or {}).get("contact"), 40)
    drop_addr = clean_str(payload.get("dropAddress") or payload.get("drop_address")
                          or (payload.get("drop") or {}).get("address"), 200)
    drop_detail = clean_str(payload.get("dropDetail") or payload.get("drop_detail")
                            or (payload.get("drop") or {}).get("detail"), 120)
    drop_contact = clean_str(payload.get("dropContact") or payload.get("drop_contact")
                             or (payload.get("drop") or {}).get("contact"), 40)
    if not pickup_addr:
        raise bad_request("픽업 주소(pickupAddress)를 입력해 주세요.")
    if not drop_addr:
        raise bad_request("도착지 주소(dropAddress)를 입력해 주세요.")

    channel = clean_str(payload.get("channel") or payload.get("orderChannel") or payload.get("order_channel") or "direct", 20).lower()
    if channel not in CHANNEL_LABELS:
        raise bad_request("지원하지 않는 주문 채널입니다.")
    payment = clean_str(payload.get("paymentMethod") or payload.get("payment_method") or "prepaid", 20).lower()
    if payment not in PAYMENT_LABELS:
        raise bad_request("지원하지 않는 결제 방식입니다.")

    distance = as_float(payload.get("distanceKm") if payload.get("distanceKm") is not None else payload.get("distance_km"),
                        default=0, minimum=0, maximum=100)
    fee_in = payload.get("fee") if payload.get("fee") is not None else payload.get("deliveryFee")
    if fee_in is None or fee_in == "":
        fee = estimate_fee(conn, distance)
    else:
        fee = as_int(fee_in, minimum=0, maximum=1000000)
    memo = clean_str(payload.get("memo") or payload.get("requestNote") or payload.get("request_note"), 300)
    items_amount = as_int(payload.get("itemsAmount") if payload.get("itemsAmount") is not None else payload.get("items_amount"),
                          default=0, minimum=0, maximum=100000000)
    items_summary = clean_str(payload.get("itemsSummary") or payload.get("items_summary"), 300)

    district = clean_str(payload.get("district") or payload.get("pickupDistrict"), 30)
    if not district:
        district = detect_district(pickup_addr) or detect_district(drop_addr) or store["district"] or ""

    relay_fee = compute_relay_fee(conn, fee)
    now = iso()
    order_id = next_order_id(conn)
    cur = conn.execute(
        """INSERT INTO orders (order_id, order_agency_order_id, store_id, channel, pickup_address, pickup_detail, pickup_contact,
               drop_address, drop_detail, drop_contact, distance_km, delivery_fee, relay_fee, items_amount, items_summary,
               payment_method, memo, district, status, source, created_by, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'RECEIVED',?,?,?,?)""",
        (order_id, agency_oid, store_id, channel, pickup_addr, pickup_detail, pickup_contact,
         drop_addr, drop_detail, drop_contact, distance, fee, relay_fee, items_amount, items_summary,
         payment, memo, district, source, clean_str(created_by, 60), now, now),
    )
    pk = cur.lastrowid
    add_event(conn, pk, "RECEIVED", source, f"주문 접수 ({CHANNEL_LABELS.get(channel, channel)}) · 배달료 {fee:,}원")
    offer_next(conn, pk, source="system", reason="신규 접수")
    fresh = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
    return fresh, False


# ---------------------------------------------------------------------------
# 표준 중계 REST API v1
# ---------------------------------------------------------------------------


def _order_for_api(conn, order_id_arg, key_row=None, user=None):
    order = find_order(conn, order_id_arg)
    if order is None and key_row is not None and key_row["owner_type"] == "store":
        order = conn.execute(
            "SELECT * FROM orders WHERE store_id=? AND order_agency_order_id=?",
            (key_row["store_id"], str(order_id_arg)),
        ).fetchone()
    if order is None:
        raise not_found("주문을 찾을 수 없습니다.")
    if key_row is not None:
        if key_row["owner_type"] == "store" and order["store_id"] != key_row["store_id"]:
            raise not_found("주문을 찾을 수 없습니다.")
        if key_row["owner_type"] == "agency" and order["agency_id"] != key_row["agency_id"]:
            # 협력사가 배차 요청받은 이력이 있는 주문만 조회 가능
            got = conn.execute(
                "SELECT 1 FROM order_attempts WHERE order_pk=? AND agency_id=?",
                (order["id"], key_row["agency_id"]),
            ).fetchone()
            if not got and not _agency_of_conflict(order, key_row["agency_id"]):
                raise not_found("주문을 찾을 수 없습니다.")
    return order


def _api_key_identity(conn, key_row):
    if key_row["owner_type"] == "store":
        store = get_store(conn, key_row["store_id"])
        return {"kind": "store", "store": store, "key": key_row}
    agency = get_agency(conn, key_row["agency_id"])
    return {"kind": "agency", "agency": agency, "key": key_row}


@app.post("/api/v1/delivery-possible")
def api_v1_delivery_possible():
    conn = db()
    key = require_store_key(conn)
    store = get_store(conn, key["store_id"])
    data = request.get_json(silent=True) or {}
    pickup = clean_str(data.get("pickupAddress") or data.get("pickup_address")
                       or (data.get("pickup") or {}).get("address"), 200)
    drop = clean_str(data.get("dropAddress") or data.get("drop_address")
                     or (data.get("drop") or {}).get("address"), 200)
    district = clean_str(data.get("district") or data.get("pickupDistrict"), 30)
    if not district:
        district = detect_district(pickup) or detect_district(drop) or store["district"] or ""
    distance = as_float(data.get("distanceKm") if data.get("distanceKm") is not None else data.get("distance_km"),
                        default=0, minimum=0, maximum=100)
    fee_in = data.get("fee") if data.get("fee") is not None else data.get("deliveryFee")
    settings = get_settings_typed(conn)
    est_fee = as_int(fee_in, minimum=0, maximum=1000000) if fee_in not in (None, "") else estimate_fee(conn, distance if distance > 0 else settings["base_distance_km"])
    coverage = settings["coverage_districts"]
    in_coverage = (not district) or (district in coverage)
    pseudo = {"store_id": store["id"], "district": district, "delivery_fee": est_fee}
    candidates, mode = get_route_candidates(conn, pseudo) if in_coverage else ([], "none")
    possible = bool(in_coverage and candidates)
    reason = ""
    if not in_coverage:
        reason = f"서비스 권역({', '.join(coverage)}) 밖의 지역입니다."
    elif not candidates:
        reason = "배정 가능한 협력사가 없습니다."
    return jsonify({
        "ok": True,
        "possible": possible,
        "reason": reason,
        "district": district,
        "inCoverage": in_coverage,
        "coverageDistricts": coverage,
        "estimatedFee": est_fee,
        "distanceKm": distance,
        "routeMode": mode,
        "estimatedPickupMinutes": settings["expected_pickup_minutes"] + 10,
        "availableAgencies": [
            {"code": c["code"], "name": c["name"], "adapterType": c["adapter_type"],
             "adapterLabel": ADAPTER_LABELS.get(c["adapter_type"], c["adapter_type"]),
             "connected": bool(c["connected"]), "district": c["district"]}
            for c in candidates
        ],
    })


@app.post("/api/v1/orders")
def api_v1_create_order():
    conn = db()
    key = require_store_key(conn)
    data = request.get_json(silent=True) or {}
    try:
        with tx(conn):
            order, replay = create_order(conn, key["store_id"], data, source="api",
                                         created_by=f"api:{key['key_prefix']}")
    except dbcompat.IntegrityError:
        # 동시 중복 요청: 기존 주문 반환
        agency_oid = clean_str(data.get("orderAgencyOrderId") or data.get("order_agency_order_id"), 120)
        existing = conn.execute(
            "SELECT * FROM orders WHERE store_id=? AND order_agency_order_id=?", (key["store_id"], agency_oid)
        ).fetchone()
        if existing is None:
            raise conflict("중복 주문입니다.", "duplicate_order")
        order, replay = existing, True
    return jsonify({
        "ok": True,
        "idempotentReplay": replay,
        "order": serialize_order(conn, order, detail=True),
    }), (200 if replay else 201)


@app.get("/api/v1/orders")
def api_v1_list_orders():
    conn = db()
    key = authenticate_api_key(conn)
    user = current_session()
    if key is None:
        if user and user["role"] == "admin":
            rows = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 200").fetchall()
            return jsonify({"ok": True, "orders": [serialize_order(conn, r) for r in rows], "count": len(rows)})
        raise unauthorized("X-API-Key 헤더가 필요합니다.", "api_key_required")
    if key["owner_type"] == "store":
        rows = conn.execute("SELECT * FROM orders WHERE store_id=? ORDER BY id DESC LIMIT 200", (key["store_id"],)).fetchall()
    else:
        rows = conn.execute(
            """SELECT DISTINCT o.* FROM orders o LEFT JOIN order_attempts at ON at.order_pk = o.id
               WHERE at.agency_id=? OR o.offered_agency_id=? OR o.assigned_agency_id=?
               ORDER BY o.id DESC LIMIT 200""",
            (key["agency_id"], key["agency_id"], key["agency_id"]),
        ).fetchall()
    status = clean_str(request.args.get("status"), 20).upper()
    if status:
        rows = [r for r in rows if r["status"] == status]
    return jsonify({"ok": True, "orders": [serialize_order(conn, r) for r in rows], "count": len(rows)})


@app.get("/api/v1/orders/<order_id>")
def api_v1_get_order(order_id):
    conn = db()
    key = authenticate_api_key(conn)
    user = current_session()
    if key is None and not (user and user["role"] == "admin"):
        raise unauthorized("X-API-Key 헤더가 필요합니다.", "api_key_required")
    order = _order_for_api(conn, order_id, key_row=key)
    return jsonify({"ok": True, "order": serialize_order(conn, order, detail=True)})


@app.post("/api/v1/orders/<order_id>/cancel")
def api_v1_cancel_order(order_id):
    conn = db()
    key = authenticate_api_key(conn)
    user = current_session()
    if key is None and not (user and user["role"] in ("admin", "store")):
        raise unauthorized("X-API-Key 헤더 또는 로그인이 필요합니다.", "api_key_required")
    if key is not None and key["owner_type"] == "agency":
        raise forbidden("취소는 상점 API 키 또는 관리자만 가능합니다.", "forbidden_api_key_scope")
    data = request.get_json(silent=True) or {}
    reason = clean_str(data.get("reason") or data.get("message"), 200)
    with tx(conn):
        order = _order_for_api(conn, order_id, key_row=key)
        if user and user["role"] == "store" and order["store_id"] != user["store_id"]:
            raise forbidden("자사 주문만 취소할 수 있습니다.")
        by = "상점" if (key or (user and user["role"] == "store")) else "관리자"
        fresh, unchanged = cancel_order(conn, order, by, source="api" if key else "admin", reason=reason)
    return jsonify({"ok": True, "unchanged": unchanged, "order": serialize_order(conn, fresh, detail=True)})


def _resolve_agency_for_event(conn, order):
    """이벤트 요청의 협력사 인증: API 키 → 서명(agencyCode 또는 주문의 협력사) → 관리자 세션"""
    key = authenticate_api_key(conn)
    if key is not None:
        if key["owner_type"] != "agency":
            raise forbidden("협력사 API 키가 필요합니다.", "forbidden_api_key_scope")
        return get_agency(conn, key["agency_id"]), "api"
    sig = request.headers.get("X-Relay-Signature")
    raw = request.get_data(cache=True) or b""
    data = request.get_json(silent=True) or {}
    if sig:
        agency = None
        code = clean_str(data.get("agencyCode") or data.get("agency_code"), 40)
        if code:
            agency = conn.execute("SELECT * FROM agencies WHERE code=?", (code,)).fetchone()
        if agency is None:
            agency = get_agency(conn, order["offered_agency_id"]) or get_agency(conn, order["assigned_agency_id"])
        if agency is None or not verify_signature(agency["webhook_secret"], raw, sig):
            raise unauthorized("웹훅 서명(X-Relay-Signature) 검증에 실패했습니다.", "invalid_signature")
        return agency, "webhook"
    user = current_session()
    if user and user["role"] == "admin":
        agency = get_agency(conn, order["offered_agency_id"]) or get_agency(conn, order["assigned_agency_id"])
        if agency is None:
            raise conflict("현재 배정/요청된 협력사가 없습니다.", "no_agency")
        return agency, "admin"
    if extract_api_key():
        raise unauthorized("API 키가 올바르지 않습니다.", "invalid_api_key")
    raise unauthorized("협력사 API 키 또는 X-Relay-Signature 서명이 필요합니다.", "api_key_required")


@app.post("/api/v1/orders/<order_id>/events")
def api_v1_order_events(order_id):
    conn = db()
    data = request.get_json(silent=True) or {}
    event_name = data.get("event") or data.get("status") or ""
    note = clean_str(data.get("message") or data.get("note"), 200)
    with tx(conn):
        order = find_order(conn, order_id)
        if order is None:
            raise not_found("주문을 찾을 수 없습니다.")
        agency, source = _resolve_agency_for_event(conn, order)
        fresh, unchanged = apply_agency_event(conn, order, agency, event_name, source=source, note=note)
    return jsonify({"ok": True, "unchanged": unchanged, "order": serialize_order(conn, fresh, detail=True)})


@app.post("/api/v1/adapters/<agency_code>/simulate")
def api_v1_adapter_simulate(agency_code):
    conn = db()
    auth = require_admin_key_or_session(conn)
    agency = conn.execute("SELECT * FROM agencies WHERE code=?", (agency_code,)).fetchone()
    if agency is None:
        raise not_found("협력사 어댑터를 찾을 수 없습니다.")
    if auth["kind"] == "key":
        key = auth["key"]
        if key["owner_type"] != "agency" or key["agency_id"] != agency["id"]:
            raise forbidden("해당 협력사 어댑터를 시뮬레이션할 권한이 없습니다.", "forbidden_api_key_scope")
    data = request.get_json(silent=True) or {}
    order_arg = data.get("orderId") or data.get("order_id")
    if not order_arg:
        raise bad_request("orderId가 필요합니다.")
    with tx(conn):
        order = find_order(conn, order_arg)
        if order is None:
            raise not_found("주문을 찾을 수 없습니다.")
        event = clean_str(data.get("event"), 30).upper()
        if not event:
            # 현재 상태에서 자연스러운 다음 단계 자동 선택
            if order["status"] == "OFFERED" and order["offered_agency_id"] == agency["id"]:
                event = "DISPATCHED"
            elif order["status"] == "ACCEPTED" and order["assigned_agency_id"] == agency["id"]:
                event = "PICKED_UP"
            elif order["status"] == "PICKED_UP" and order["assigned_agency_id"] == agency["id"]:
                event = "COMPLETED"
            else:
                raise conflict("현재 주문 상태에서 자동 진행할 이벤트가 없습니다. event를 지정해 주세요.", "invalid_transition")
        # 시뮬레이터는 '그 협력사에 요청/배정된 상태'에서만 동작
        if not _agency_of_conflict(order, agency["id"]) and not (
            event in ("REJECTED", "CANCELED") and order["status"] == "CANCELED"
        ):
            done = conn.execute(
                "SELECT 1 FROM order_attempts WHERE order_pk=? AND agency_id=? AND status IN ('REJECTED','TIMEOUT')",
                (order["id"], agency["id"]),
            ).fetchone()
            if not (event == "REJECTED" and done):
                raise conflict("이 협력사에 배차 요청/배정된 주문이 아닙니다.", "invalid_transition")
        fresh, unchanged = apply_agency_event(conn, order, agency, event, source="adapter", note=clean_str(data.get("message"), 120))
    return jsonify({
        "ok": True, "unchanged": unchanged, "simulatedEvent": event, "agencyCode": agency["code"],
        "order": serialize_order(conn, fresh, detail=True),
    })


# ---------------------------------------------------------------------------
# 배달 플랫폼(배민 · 쿠팡이츠 · 요기요 · 땡겨요) 인바운드 주문 웹훅
# ---------------------------------------------------------------------------


def _deep_get(d, *paths):
    for path in paths:
        cur = d
        ok = True
        for part in str(path).split("."):
            if isinstance(cur, dict) and part in cur and cur[part] not in (None, ""):
                cur = cur[part]
            else:
                ok = False
                break
        if ok:
            return cur
    return None


def _norm_payment(value):
    if not value:
        return "prepaid"
    v = str(value).strip().lower()
    aliases = {
        "prepaid": "prepaid", "선불": "prepaid", "paid": "prepaid", "card": "prepaid", "online": "prepaid",
        "cod": "cod", "collect": "cod", "착불": "cod", "cash": "cod", "postpaid": "cod",
        "account": "account", "계좌이체": "account", "transfer": "account", "bank": "account",
    }
    return aliases.get(v, "prepaid")


def _items_summary(items):
    """플랫폼별 상품 목록 → 금액 합계와 간단 요약 문자열"""
    total = 0
    parts = []
    if isinstance(items, list):
        for it in items:
            if not isinstance(it, dict):
                continue
            name = clean_str(_deep_get(it, "name", "title", "menuName", "itemName"), 40)
            qty = as_int(_deep_get(it, "qty", "quantity", "count", "ea"), default=1, minimum=0, maximum=9999)
            unit = as_int(_deep_get(it, "price", "unit_price", "unitPrice", "amount", "pricePerUnit"), default=0, minimum=0, maximum=100000000)
            line = _deep_get(it, "lineAmount", "totalPrice", "line_amount", "amount_total")
            line_amt = as_int(line, default=unit * qty, minimum=0, maximum=100000000)
            total += line_amt
            if name:
                parts.append(f"{name} x{qty}")
    summary = ", ".join(parts[:4]) + (f" 외 {len(parts) - 4}건" if len(parts) > 4 else "")
    return total, clean_str(summary, 300)


def normalize_platform_payload(platform, data):
    """플랫폼별 상이한 주문 페이로드를 통합 중계 주문 스키마로 정규화."""
    if not isinstance(data, dict):
        raise bad_request("JSON 본문이 필요합니다.", "invalid_payload")
    order_ext = _deep_get(data, "orderId", "order_id", "orderNo", "orderCode", "order_no", "order.code", "order.id")
    if order_ext is None or str(order_ext).strip() == "":
        # 일부 플랫폼은 event 없이 order 객체 전체를 보내기도 함
        raise bad_request("주문번호(orderId/order_id/orderNo/orderCode)가 필요합니다.", "invalid_payload")

    pickup_address = _deep_get(
        data, "pickup.address", "pickupAddress", "pickup_address", "pickupAddr", "pickup.addr",
        "delivery.pickupAddress", "delivery.pickup_address", "store_address", "storeAddress",
    )
    drop_address = _deep_get(
        data, "drop.address", "dropAddress", "drop_address", "dropoff.address", "dropoffAddress", "dropoff_address",
        "dropAddr", "dropoff.addr", "delivery.dropAddress", "delivery.dropoffAddress", "delivery.drop_address",
        "destination.address", "destinationAddress",
    )
    if not pickup_address or not drop_address:
        raise bad_request("픽업 주소와 도착지 주소가 필요합니다.", "invalid_payload")

    pickup_detail = _deep_get(data, "pickup.detail", "pickupDetail", "pickup_detail", "pickup.addrDetail", "delivery.pickupDetail", "delivery.pickup_detail")
    pickup_contact = _deep_get(data, "pickup.contact", "pickup.phone", "pickupContact", "pickupPhone", "pickup_phone", "pickupTel", "delivery.pickupPhone", "delivery.pickup_phone", "store_phone")
    drop_detail = _deep_get(data, "drop.detail", "dropDetail", "drop_detail", "dropoff.detail", "dropoffDetail", "dropoff_detail", "delivery.dropDetail", "delivery.dropoff_detail", "destination.detail")
    drop_contact = _deep_get(data, "drop.contact", "drop.phone", "dropContact", "dropPhone", "drop_phone", "dropTel", "dropoff.phone", "dropoff.contact", "customer_phone", "customerPhone", "delivery.dropPhone", "delivery.drop_phone")

    distance = _deep_get(data, "distanceKm", "distance_km", "distance", "delivery.distanceKm", "delivery.distance_km")
    fee_raw = _deep_get(data, "fee", "deliveryFee", "delivery_fee", "charge.deliveryFee", "charge.delivery_fee", "delivery.deliveryFee", "delivery.delivery_fee")
    payment = _norm_payment(_deep_get(data, "paymentMethod", "payment_method", "payment", "delivery.paymentMethod", "delivery.payment_method", "delivery.payment"))
    memo = clean_str(_deep_get(data, "memo", "request_note", "requestNote", "customerRequest", "customer_request", "message", "delivery.memo", "delivery.request_note"), 300)

    items = _deep_get(data, "items", "orderItems", "order_items", "menus", "products", "goods")
    items_total, items_summary = _items_summary(items)
    total_raw = _deep_get(data, "totalAmount", "total_amount", "total_items_amount", "totalPrice", "total_price", "total", "orderAmount", "order_amount", "itemsAmount", "items_amount")
    if total_raw is not None:
        items_total = as_int(total_raw, default=items_total, minimum=0, maximum=100000000)

    district = _deep_get(data, "pickup.district", "district", "pickupDistrict") or detect_district(str(pickup_address))

    return {
        "orderAgencyOrderId": clean_str(f"{platform}:{order_ext}", 120),
        "orderChannel": platform,
        "channel": platform,
        "pickupAddress": clean_str(pickup_address, 200),
        "pickupDetail": clean_str(pickup_detail, 120),
        "pickupContact": clean_str(pickup_contact, 40),
        "dropAddress": clean_str(drop_address, 200),
        "dropDetail": clean_str(drop_detail, 120),
        "dropContact": clean_str(drop_contact, 40),
        "distanceKm": as_float(distance, default=0, minimum=0, maximum=100),
        "fee": as_int(fee_raw, default=None, minimum=0, maximum=1000000),
        "paymentMethod": payment,
        "memo": memo,
        "itemsAmount": items_total,
        "itemsSummary": items_summary,
        "district": clean_str(district, 30),
        "orderStatus": clean_str(_deep_get(data, "status", "event", "orderStatus"), 40),
    }


def build_platform_sample_payload(platform, conn, store, integration):
    """관리자 '테스트 주문 수신' 버튼용 플랫폼별 네이티브 샘플 페이로드"""
    settings = get_settings_typed(conn)
    others = [d for d in settings["coverage_districts"] if d != store["district"]]
    dest_district = others[0] if others else "마포구"
    fee = int(settings["base_fee"] + 4 * settings["per_100m_fee"])
    seq = utcnow().astimezone(KST).strftime("%y%m%d") + "-" + secrets.token_hex(2).upper()
    merchant = integration["merchant_ext_id"] or store["code"]
    pickup_addr = store["address"] or ("서울 " + (store["district"] or "서대문구") + " 중심로 10")
    drop_addr = f"서울 {dest_district} 월드컵북로 400"
    items = [{"name": "대표메뉴", "qty": 1, "price": 18000}, {"name": "사이드", "qty": 1, "price": 4000}]
    if platform == "baemin":
        return {
            "orderId": f"BM-{seq}", "merchantId": merchant, "status": "ORDER_RECEIVED",
            "delivery": {
                "pickupAddress": pickup_addr, "pickupDetail": "가게 1층", "pickupPhone": "02-0000-0001",
                "dropAddress": drop_addr, "dropDetail": "101동 1503호", "dropPhone": "010-1111-2222",
                "distanceKm": 2.4, "deliveryFee": fee, "paymentMethod": "prepaid",
            },
            "items": [{"name": "대표메뉴", "qty": 1, "price": 18000}, {"name": "사이드", "qty": 1, "price": 4000}],
            "totalAmount": 22000, "memo": "[배민 테스트] 문 앞에 두고 벨 눌러주세요",
        }
    if platform == "coupangeats":
        return {
            "order_id": f"CE-{seq}", "store_id": merchant,
            "pickup_address": pickup_addr, "pickup_detail": "가게 1층",
            "dropoff_address": drop_addr, "dropoff_detail": "101동 1503호",
            "customer_phone": "010-1111-2222", "distance_km": 2.1, "delivery_fee": fee,
            "payment_method": "prepaid",
            "items": [{"title": "대표메뉴", "quantity": 1, "unit_price": 18000}, {"title": "사이드", "quantity": 1, "unit_price": 4000}],
            "total_items_amount": 22000, "request_note": "[쿠팡이츠 테스트] 문 앞에 두고 벨 눌러주세요",
        }
    if platform == "yogiyo":
        return {
            "orderNo": f"YG-{seq}", "merchant": {"id": merchant},
            "pickup": {"address": pickup_addr, "detail": "가게 1층", "phone": "02-0000-0001"},
            "dropoff": {"address": drop_addr, "detail": "101동 1503호", "phone": "010-1111-2222"},
            "distanceKm": 1.8, "charge": {"deliveryFee": fee},
            "orderItems": [{"name": "대표메뉴", "quantity": 1, "price": 18000}, {"name": "사이드", "quantity": 1, "price": 4000}],
            "totalPrice": 22000, "customerRequest": "[요기요 테스트] 문 앞에 두고 벨 눌러주세요",
        }
    if platform == "ddangyo":
        return {
            "orderCode": f"DD-{seq}", "merchantCode": merchant,
            "pickupAddr": pickup_addr, "pickupDetail": "가게 1층", "pickupTel": "02-0000-0001",
            "dropAddr": drop_addr, "dropDetail": "101동 1503호", "dropTel": "010-1111-2222",
            "distance": 3.0, "fee": fee, "payment": "prepaid",
            "items": [{"name": "대표메뉴", "count": 1, "amount": 18000}, {"name": "사이드", "count": 1, "amount": 4000}],
            "total": 22000, "message": "[땡겨요 테스트] 문 앞에 두고 벨 눌러주세요",
        }
    raise bad_request("지원하지 않는 플랫폼입니다.")


@app.post("/api/v1/webhooks/<platform>")
def api_v1_platform_webhook(platform):
    """배달 플랫폼(배민·쿠팡이츠·요기요·땡겨요) 인바운드 주문 웹훅.
    인증: X-Platform-Signature: sha256=HMAC-SHA256(본문, 시크릿) 또는 X-API-Key / Bearer 시크릿.
    """
    platform = (platform or "").lower()
    if platform not in PLATFORMS:
        raise not_found("지원하지 않는 플랫폼입니다. (baemin, coupangeats, yogiyo, ddangyo)")
    conn = db()
    raw = request.get_data(cache=True) or b""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise bad_request("JSON 본문이 필요합니다.", "invalid_payload")
    sig = (request.headers.get("X-Platform-Signature") or request.headers.get("X-Relay-Signature") or "").strip()
    token = (request.headers.get("X-API-Key") or "").strip()
    auth_hdr = (request.headers.get("Authorization") or "").strip()
    if not token and auth_hdr.lower().startswith("bearer "):
        token = auth_hdr[7:].strip()
    if not sig and not token:
        raise unauthorized("플랫폼 서명(X-Platform-Signature) 또는 API 키(X-API-Key)가 필요합니다.", "webhook_auth_required")

    integrations = conn.execute("SELECT * FROM platform_integrations WHERE platform=? ORDER BY id", (platform,)).fetchall()
    matched = None
    if sig:
        for row in integrations:
            secret = deobfuscate_value(conn, row["secret_obf"])
            if secret and verify_signature(secret, raw, sig):
                matched = row
                break
    elif token:
        th = sha256_hex(token)
        for row in integrations:
            if row["secret_hash"] and hmac.compare_digest(row["secret_hash"], th):
                matched = row
                break
    if matched is None:
        raise unauthorized("서명 또는 API 키 검증에 실패했습니다.", "invalid_signature")
    if not matched["enabled"]:
        raise forbidden("비활성화된 플랫폼 연동입니다.", "integration_disabled")

    merchant_hint = _deep_get(data, "merchantId", "merchant_id", "store_id", "storeId", "merchantCode", "merchantCode", "merchant.id", "merchant.code", "storeCode", "store_code")
    if merchant_hint is not None:
        store = get_store(conn, matched["store_id"])
        allowed = {matched["merchant_ext_id"], store["code"] if store else ""}
        allowed.discard("")
        if allowed and str(merchant_hint).strip() not in allowed:
            raise forbidden("상점 매핑(merchantId)이 이 연동과 일치하지 않습니다.", "merchant_mismatch")

    norm = normalize_platform_payload(platform, data)
    with tx(conn):
        order, replay = create_order(conn, matched["store_id"], norm, source=f"platform:{platform}",
                                     created_by=f"webhook:{platform}")
        if not replay:
            conn.execute("UPDATE platform_integrations SET last_order_at=?, updated_at=? WHERE id=?", (iso(), iso(), matched["id"]))
    return jsonify({
        "ok": True, "platform": platform, "platformLabel": PLATFORMS[platform]["label"],
        "idempotentReplay": replay,
        "order": serialize_order(conn, order, detail=True),
    }), (200 if replay else 201)


@app.get("/api/v1/openapi.json")
def api_v1_openapi():
    spec = {
        "openapi": "3.0.3",
        "info": {"title": APP_NAME + " 표준 중계 API", "version": APP_VERSION,
                 "description": "상점(주문채널)과 배달대행사(협력사)를 잇는 표준 중계 REST API (Gorela/Foodtech 규격 참고)"},
        "servers": [{"url": "/"}],
        "components": {
            "securitySchemes": {
                "storeApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key", "description": "상점 API 키 (bbr_sk_...)"},
                "agencyApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key", "description": "협력사 API 키 (bbr_ak_...)"},
                "relaySignature": {"type": "apiKey", "in": "header", "name": "X-Relay-Signature",
                                    "description": "sha256=HMAC-SHA256(원문 본문, 협력사 웹훅 시크릿)"},
            }
        },
        "paths": {
            "/api/v1/delivery-possible": {"post": {"summary": "배달 가능 여부·예상 배달료 조회", "security": [{"storeApiKey": []}]}},
            "/api/v1/orders": {
                "post": {"summary": "중계 주문 접수 (orderAgencyOrderId 멱등성)", "security": [{"storeApiKey": []}]},
                "get": {"summary": "주문 목록 조회", "security": [{"storeApiKey": []}, {"agencyApiKey": []}]},
            },
            "/api/v1/orders/{order_id}": {"get": {"summary": "주문 단건 조회", "security": [{"storeApiKey": []}, {"agencyApiKey": []}]}},
            "/api/v1/orders/{order_id}/cancel": {"post": {"summary": "주문 취소", "security": [{"storeApiKey": []}]}},
            "/api/v1/orders/{order_id}/events": {
                "post": {"summary": "협력사 상태 콜백 (DISPATCHED/PICKED_UP/COMPLETED/CANCELED/REJECTED)",
                         "security": [{"agencyApiKey": []}, {"relaySignature": []}]}
            },
            "/api/v1/adapters/{agency_code}/simulate": {"post": {"summary": "샌드박스 어댑터 시뮬레이터"}},
            "/api/v1/webhooks/baemin": {"post": {"summary": "배달의민족 인바운드 주문 웹훅 (X-Platform-Signature 또는 X-API-Key)"}},
            "/api/v1/webhooks/coupangeats": {"post": {"summary": "쿠팡이츠 인바운드 주문 웹훅"}},
            "/api/v1/webhooks/yogiyo": {"post": {"summary": "요기요 인바운드 주문 웹훅"}},
            "/api/v1/webhooks/ddangyo": {"post": {"summary": "땡겨요 인바운드 주문 웹훅"}},
        },
        "statuses": {"order": list(STATUS_LABELS.keys()), "events": ["DISPATCHED", "PICKED_UP", "COMPLETED", "CANCELED", "REJECTED"]},
    }
    return jsonify(spec)


# ---------------------------------------------------------------------------
# 상점 포털 API
# ---------------------------------------------------------------------------


def _serialize_my_store(conn, store):
    s = get_settings_typed(conn)
    return {
        "store": brief_store(store),
        "routePolicy": store["route_policy"],
        "routePolicyLabel": ROUTE_POLICY_LABELS.get(store["route_policy"], store["route_policy"]),
        "pricing": {
            "baseFee": s["base_fee"], "baseDistanceKm": s["base_distance_km"],
            "per100mFee": s["per_100m_fee"], "relayFeeRate": s["relay_fee_rate"],
            "expectedPickupMinutes": s["expected_pickup_minutes"],
            "fallbackTimeoutSeconds": s["fallback_timeout_seconds"],
            "coverageDistricts": s["coverage_districts"],
        },
        "channels": [{"code": k, "label": v} for k, v in CHANNEL_LABELS.items()],
        "payments": [{"code": k, "label": v} for k, v in PAYMENT_LABELS.items()],
    }


@app.get("/api/store/me")
def api_store_me():
    user = require_login(("store",))
    conn = db()
    store = get_store(conn, user["store_id"])
    if store is None:
        raise not_found("연결된 상점이 없습니다.")
    data = _serialize_my_store(conn, store)
    data["ok"] = True
    return jsonify(data)


@app.get("/api/store/orders")
def api_store_orders():
    user = require_login(("store",))
    conn = db()
    status = clean_str(request.args.get("status"), 20).upper()
    rows = conn.execute("SELECT * FROM orders WHERE store_id=? ORDER BY id DESC LIMIT 200", (user["store_id"],)).fetchall()
    if status:
        rows = [r for r in rows if r["status"] == status]
    return jsonify({"ok": True, "orders": [serialize_order(conn, r) for r in rows], "count": len(rows)})


@app.get("/api/store/orders/<int:pk>")
def api_store_order_detail(pk):
    user = require_login(("store",))
    conn = db()
    row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
    if row is None or row["store_id"] != user["store_id"]:
        raise not_found("주문을 찾을 수 없습니다.")
    return jsonify({"ok": True, "order": serialize_order(conn, row, detail=True)})


@app.post("/api/store/orders/<int:pk>/cancel")
def api_store_order_cancel(pk):
    user = require_login(("store",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
        if row is None or row["store_id"] != user["store_id"]:
            raise not_found("주문을 찾을 수 없습니다.")
        fresh, unchanged = cancel_order(conn, row, "상점", source="store", reason=clean_str(data.get("reason"), 200))
    return jsonify({"ok": True, "unchanged": unchanged, "order": serialize_order(conn, fresh, detail=True)})


@app.post("/api/store/orders/<int:pk>/retry")
def api_store_order_retry(pk):
    """취소/실패된 주문을 같은 내용으로 다시 접수"""
    user = require_login(("store",))
    conn = db()
    with tx(conn):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
        if row is None or row["store_id"] != user["store_id"]:
            raise not_found("주문을 찾을 수 없습니다.")
        if row["status"] not in ("CANCELED", "FAILED"):
            raise conflict("취소 또는 실패된 주문만 다시 접수할 수 있습니다.", "invalid_transition")
        payload = {
            "channel": row["channel"], "pickupAddress": row["pickup_address"],
            "pickupDetail": row["pickup_detail"], "pickupContact": row["pickup_contact"],
            "dropAddress": row["drop_address"], "dropDetail": row["drop_detail"],
            "dropContact": row["drop_contact"], "distanceKm": row["distance_km"],
            "fee": row["delivery_fee"], "paymentMethod": row["payment_method"], "memo": row["memo"],
        }
        fresh, _ = create_order(conn, user["store_id"], payload, source="portal", created_by=user["username"])
    return jsonify({"ok": True, "order": serialize_order(conn, fresh, detail=True)}), 201


@app.get("/api/store/api-keys")
def api_store_keys():
    user = require_login(("store",))
    conn = db()
    rows = conn.execute(
        "SELECT * FROM api_keys WHERE owner_type='store' AND store_id=? ORDER BY id DESC LIMIT 10", (user["store_id"],)
    ).fetchall()
    return jsonify({"ok": True, "apiKeys": [serialize_api_key(k) for k in rows]})


# ---------------------------------------------------------------------------
# 협력사(대행사) 포털 API
# ---------------------------------------------------------------------------


def _agency_visible(conn, agency_id):
    return conn.execute(
        """SELECT DISTINCT o.* FROM orders o LEFT JOIN order_attempts at ON at.order_pk = o.id
           WHERE at.agency_id=? OR o.offered_agency_id=? OR o.assigned_agency_id=?
           ORDER BY o.id DESC LIMIT 300""",
        (agency_id, agency_id, agency_id),
    ).fetchall()


def _serialize_my_agency(conn, agency):
    settings = get_settings_typed(conn)
    return {
        "agency": brief_agency(agency) | {"phone": agency["phone"], "note": agency["note"]},
        "webhookUrl": agency["webhook_url"],
        "hasWebhookSecret": bool(agency["webhook_secret"]),
        "hasApiKey": bool(agency["api_key"]),
        "apiBaseUrl": agency["api_base_url"],
        "fallbackTimeoutSeconds": settings["fallback_timeout_seconds"],
        "paymentLabels": PAYMENT_LABELS,
        "channelLabels": CHANNEL_LABELS,
        "events": ["DISPATCHED", "PICKED_UP", "COMPLETED", "CANCELED", "REJECTED"],
    }


@app.get("/api/agency/me")
def api_agency_me():
    user = require_login(("agency",))
    conn = db()
    agency = get_agency(conn, user["agency_id"])
    if agency is None:
        raise not_found("연결된 협력사가 없습니다.")
    data = _serialize_my_agency(conn, agency)
    data["ok"] = True
    return jsonify(data)


@app.get("/api/agency/orders")
def api_agency_orders():
    user = require_login(("agency",))
    conn = db()
    agency_id = user["agency_id"]
    rows = _agency_visible(conn, agency_id)
    out = {"offered": [], "active": [], "history": []}
    for r in rows:
        item = serialize_order(conn, r)
        if r["status"] == "OFFERED" and r["offered_agency_id"] == agency_id:
            out["offered"].append(item)
        elif r["status"] in ("ACCEPTED", "PICKED_UP") and r["assigned_agency_id"] == agency_id:
            out["active"].append(item)
        elif r["status"] in TERMINAL_STATUSES:
            out["history"].append(item)
    # 내가 거절/시간초과 했지만 다른 협력사가 진행 중인 주문도 이력에 표시
    busy_ids = {x["id"] for x in out["offered"] + out["active"]}
    for r in rows:
        if r["status"] in ACTIVE_STATUSES and r["id"] not in busy_ids:
            out["history"].append(serialize_order(conn, r))
    return jsonify({"ok": True, **out,
                    "counts": {k: len(v) for k, v in out.items()}})


@app.get("/api/agency/orders/<int:pk>")
def api_agency_order_detail(pk):
    user = require_login(("agency",))
    conn = db()
    row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
    if row is None:
        raise not_found("주문을 찾을 수 없습니다.")
    got = conn.execute("SELECT 1 FROM order_attempts WHERE order_pk=? AND agency_id=?", (pk, user["agency_id"])).fetchone()
    if not got and not _agency_of_conflict(row, user["agency_id"]):
        raise not_found("주문을 찾을 수 없습니다.")
    return jsonify({"ok": True, "order": serialize_order(conn, row, detail=True)})


def _agency_action(pk, action, note_key="note"):
    user = require_login(("agency",))
    conn = db()
    data = request.get_json(silent=True) or {}
    note = clean_str(data.get(note_key), 200)
    with tx(conn):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("주문을 찾을 수 없습니다.")
        agency = get_agency(conn, user["agency_id"])
        if action == "accept":
            fresh, unchanged = agency_accept(conn, row, agency, source="agency")
        elif action == "reject":
            fresh, unchanged = agency_reject(conn, row, agency, source="agency", note=note)
        elif action == "pickup":
            fresh, unchanged = agency_pickup(conn, row, agency, source="agency")
        elif action == "complete":
            fresh, unchanged = agency_complete(conn, row, agency, source="agency")
        elif action == "cancel":
            if not _agency_of_conflict(row, agency["id"]):
                raise conflict("이 협력사에 배정/요청된 주문이 아닙니다.", "invalid_transition")
            fresh, unchanged = cancel_order(conn, row, f"{agency['name']} 협력사", source="agency",
                                            reason=note or "협력사 취소", allow_after_pickup=True)
        else:
            raise bad_request("지원하지 않는 동작입니다.")
    return jsonify({"ok": True, "unchanged": unchanged, "order": serialize_order(conn, fresh, detail=True)})


@app.post("/api/agency/orders/<int:pk>/accept")
def api_agency_accept(pk):
    return _agency_action(pk, "accept")


@app.post("/api/agency/orders/<int:pk>/reject")
def api_agency_reject(pk):
    return _agency_action(pk, "reject")


@app.post("/api/agency/orders/<int:pk>/pickup")
def api_agency_pickup(pk):
    return _agency_action(pk, "pickup")


@app.post("/api/agency/orders/<int:pk>/complete")
def api_agency_complete(pk):
    return _agency_action(pk, "complete")


@app.post("/api/agency/orders/<int:pk>/cancel")
def api_agency_cancel(pk):
    return _agency_action(pk, "cancel")


@app.get("/api/agency/settings")
def api_agency_settings():
    user = require_login(("agency",))
    conn = db()
    agency = get_agency(conn, user["agency_id"])
    return jsonify({"ok": True, **_serialize_my_agency(conn, agency)})


@app.patch("/api/agency/settings")
def api_agency_settings_update():
    user = require_login(("agency",))
    conn = db()
    data = request.get_json(silent=True) or {}
    url = clean_str(data.get("webhookUrl"), 500)
    if url:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise bad_request("웹훅 URL은 http:// 또는 https:// 로 시작하는 올바른 주소여야 합니다.")
    with tx(conn):
        conn.execute("UPDATE agencies SET webhook_url=?, updated_at=? WHERE id=?",
                     (url, iso(), user["agency_id"]))
    agency = get_agency(conn, user["agency_id"])
    return jsonify({"ok": True, **_serialize_my_agency(conn, agency)})


@app.post("/api/agency/webhook-secret")
def api_agency_webhook_secret():
    user = require_login(("agency",))
    conn = db()
    secret = "whsec_" + secrets.token_hex(24)
    with tx(conn):
        conn.execute("UPDATE agencies SET webhook_secret=?, updated_at=? WHERE id=?",
                     (secret, iso(), user["agency_id"]))
    return jsonify({"ok": True, "webhookSecret": secret,
                    "message": "이 시크릿은 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요."})


@app.get("/api/agency/api-keys")
def api_agency_keys():
    user = require_login(("agency",))
    conn = db()
    rows = conn.execute(
        "SELECT * FROM api_keys WHERE owner_type='agency' AND agency_id=? ORDER BY id DESC LIMIT 10", (user["agency_id"],)
    ).fetchall()
    return jsonify({"ok": True, "apiKeys": [serialize_api_key(k) for k in rows]})


@app.post("/api/agency/api-keys")
def api_agency_keys_create():
    user = require_login(("agency",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        raw, row = generate_api_key(conn, "agency", agency_id=user["agency_id"],
                                    label=clean_str(data.get("label"), 60) or "협력사 포털 발급",
                                    rotated_by=f"agency:{user['username']}")
    return jsonify({"ok": True, "apiKey": raw, "key": serialize_api_key(row),
                    "message": "이 API 키는 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요."}), 201


@app.delete("/api/agency/api-keys/<int:key_id>")
def api_agency_keys_revoke(key_id):
    user = require_login(("agency",))
    conn = db()
    row = conn.execute("SELECT * FROM api_keys WHERE id=? AND owner_type='agency' AND agency_id=?",
                       (key_id, user["agency_id"])).fetchone()
    if row is None:
        raise not_found("API 키를 찾을 수 없습니다.")
    with tx(conn):
        conn.execute("UPDATE api_keys SET active=0, revoked_at=?, revoked_by=? WHERE id=?",
                     (iso(), f"agency:{user['username']}", key_id))
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# 관리자 API
# ---------------------------------------------------------------------------


@app.get("/api/admin/summary")
def api_admin_summary():
    require_login(("admin",))
    conn = db()
    frm = clean_str(request.args.get("from"), 10)
    to = clean_str(request.args.get("to"), 10)

    def in_range(d):
        if not d:
            return False
        if frm and d < frm:
            return False
        if to and d > to:
            return False
        return True

    all_orders = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    agencies = conn.execute("SELECT * FROM agencies ORDER BY id").fetchall()
    stores = conn.execute("SELECT * FROM stores ORDER BY id").fetchall()
    attempts = conn.execute(
        """SELECT at.*, o.created_at AS order_created_at FROM order_attempts at JOIN orders o ON o.id = at.order_pk"""
    ).fetchall()

    filtered = [o for o in all_orders if in_range(kst_date_of(o["created_at"]))]
    if not frm and not to:
        filtered = list(all_orders)

    def summarize(orders):
        counts = {s: 0 for s in STATUS_LABELS}
        totals = {"orders": len(orders), "counts": counts, "totalDeliveryFee": 0, "totalRelayFee": 0,
                  "inProgress": 0}
        accept_secs = []
        for o in orders:
            counts[o["status"]] = counts.get(o["status"], 0) + 1
            if o["status"] == "COMPLETED":
                totals["totalDeliveryFee"] += o["delivery_fee"] or 0
                totals["totalRelayFee"] += o["relay_fee"] or 0
                if o["accepted_at"] and o["created_at"]:
                    accept_secs.append((parse_iso(o["accepted_at"]) - parse_iso(o["created_at"])).total_seconds())
            if o["status"] in ACTIVE_STATUSES:
                totals["inProgress"] += 1
        totals["avgAcceptSeconds"] = int(sum(accept_secs) / len(accept_secs)) if accept_secs else 0
        terminal = counts["COMPLETED"] + counts["CANCELED"] + counts["FAILED"]
        totals["completionRate"] = round(counts["COMPLETED"] / terminal * 100) if terminal else 0
        return totals

    today = kst_today_str()
    by_agency = []
    orders_by_id = {o["id"]: o for o in filtered}
    for a in agencies:
        ag_orders = [o for o in filtered if o["assigned_agency_id"] == a["id"] or o["offered_agency_id"] == a["id"]
                     or o["id"] in {o2["id"] for o2 in filtered if o2["assigned_agency_id"] == a["id"]}]
        # 한 번이라도 제안된 주문 집합
        ag_attempts = [at for at in attempts if at["agency_id"] == a["id"] and at["order_pk"] in orders_by_id]
        order_ids = {at["order_pk"] for at in ag_attempts}
        ag_orders = [orders_by_id[pk] for pk in order_ids if pk in orders_by_id]
        completed = [o for o in ag_orders if o["status"] == "COMPLETED" and o["assigned_agency_id"] == a["id"]]
        canceled = [o for o in ag_orders if o["status"] == "CANCELED" and o["assigned_agency_id"] == a["id"]]
        offered_count = len(ag_attempts)
        accepted_count = sum(1 for at in ag_attempts if at["status"] == "ACCEPTED")
        rejected_count = sum(1 for at in ag_attempts if at["status"] == "REJECTED")
        timeout_count = sum(1 for at in ag_attempts if at["status"] == "TIMEOUT")
        by_agency.append({
            "agencyId": a["id"], "code": a["code"], "name": a["name"],
            "adapterType": a["adapter_type"],
            "adapterLabel": ADAPTER_LABELS.get(a["adapter_type"], a["adapter_type"]),
            "connected": bool(a["connected"]), "active": bool(a["active"]),
            "offeredCount": offered_count, "acceptedCount": accepted_count,
            "rejectedCount": rejected_count, "timeoutCount": timeout_count,
            "completedCount": len(completed), "canceledCount": len(canceled),
            "totalDeliveryFee": sum(o["delivery_fee"] for o in completed),
            "relayFee": sum(o["relay_fee"] for o in completed),
            "acceptRate": round(accepted_count / offered_count * 100) if offered_count else 0,
        })
    by_store = []
    for s in stores:
        st_orders = [o for o in filtered if o["store_id"] == s["id"]]
        st_completed = [o for o in st_orders if o["status"] == "COMPLETED"]
        by_store.append({
            "storeId": s["id"], "code": s["code"], "name": s["name"], "district": s["district"],
            "orders": len(st_orders),
            "completedCount": len(st_completed),
            "canceledCount": sum(1 for o in st_orders if o["status"] == "CANCELED"),
            "failedCount": sum(1 for o in st_orders if o["status"] == "FAILED"),
            "inProgress": sum(1 for o in st_orders if o["status"] in ACTIVE_STATUSES),
            "totalDeliveryFee": sum(o["delivery_fee"] for o in st_completed),
            "relayFee": sum(o["relay_fee"] for o in st_completed),
        })
    settings = get_settings_typed(conn)
    by_channel = []
    for ch in CHANNELS:
        ch_orders = [o for o in filtered if o["channel"] == ch]
        ch_completed = [o for o in ch_orders if o["status"] == "COMPLETED"]
        by_channel.append({
            "channel": ch, "label": CHANNEL_LABELS.get(ch, ch),
            "orders": len(ch_orders),
            "completedCount": len(ch_completed),
            "canceledCount": sum(1 for o in ch_orders if o["status"] == "CANCELED"),
            "failedCount": sum(1 for o in ch_orders if o["status"] == "FAILED"),
            "inProgress": sum(1 for o in ch_orders if o["status"] in ACTIVE_STATUSES),
            "totalDeliveryFee": sum(o["delivery_fee"] for o in ch_completed),
            "relayFee": sum(o["relay_fee"] for o in ch_completed),
            "isPlatform": ch in PLATFORM_CODES,
        })
    return jsonify({
        "ok": True,
        "range": {"from": frm or None, "to": to or None},
        "totals": summarize(filtered),
        "today": summarize([o for o in all_orders if kst_date_of(o["created_at"]) == today]),
        "allTime": summarize(all_orders),
        "byAgency": by_agency,
        "byStore": by_store,
        "byChannel": by_channel,
        "relayFeeRate": settings["relay_fee_rate"],
        "todayDate": today,
    })


def _serialize_route(conn, r):
    return {
        "id": r["id"], "storeId": r["store_id"], "storeName": r["store_name"], "storeCode": r["store_code"],
        "agencyId": r["agency_id"], "agencyName": r["agency_name"], "agencyCode": r["agency_code"],
        "adapterType": r["adapter_type"], "connected": bool(r["connected"]),
        "priority": r["priority"], "district": r["district"], "minFee": r["min_fee"],
        "active": bool(r["active"]), "createdAt": r["created_at"],
    }


@app.get("/api/admin/orders")
def api_admin_orders():
    require_login(("admin",))
    conn = db()
    status = clean_str(request.args.get("status"), 20).upper()
    store_id = as_int(request.args.get("storeId"), default=None)
    agency_id = as_int(request.args.get("agencyId"), default=None)
    channel = clean_str(request.args.get("channel"), 20).lower()
    q = clean_str(request.args.get("q"), 80).lower()
    rows = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 300").fetchall()
    out = []
    for r in rows:
        if status and r["status"] != status:
            continue
        if channel and r["channel"] != channel:
            continue
        if store_id and r["store_id"] != store_id:
            continue
        if agency_id and r["offered_agency_id"] != agency_id and r["assigned_agency_id"] != agency_id:
            continue
        if q:
            hay = " ".join([r["order_id"] or "", r["order_agency_order_id"] or "", r["pickup_address"] or "",
                            r["drop_address"] or "", r["store_id"] and str(r["store_id"]) or ""]).lower()
            if q not in hay:
                # 상점명으로도 검색
                st = get_store(conn, r["store_id"])
                if not st or q not in (st["name"] or "").lower():
                    continue
        out.append(serialize_order(conn, r))
    return jsonify({"ok": True, "orders": out, "count": len(out)})


@app.get("/api/admin/orders/<int:pk>")
def api_admin_order_detail(pk):
    require_login(("admin",))
    conn = db()
    row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
    if row is None:
        raise not_found("주문을 찾을 수 없습니다.")
    return jsonify({"ok": True, "order": serialize_order(conn, row, detail=True)})


@app.post("/api/admin/orders/<int:pk>/reroute")
def api_admin_order_reroute(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    agency_id = as_int(data.get("agencyId"), default=None)
    reason = clean_str(data.get("reason"), 120) or "관리자 수동 재라우팅"
    with tx(conn):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("주문을 찾을 수 없습니다.")
        if row["status"] in TERMINAL_STATUSES:
            raise conflict("이미 종료된 주문은 재라우팅할 수 없습니다.", "invalid_transition")
        if agency_id:
            ag = get_agency(conn, agency_id)
            if ag is None:
                raise bad_request("협력사를 찾을 수 없습니다.")
            add_event(conn, pk, "REROUTED", "admin",
                      f"관리자 수동 재라우팅 → {ag['name']}" + (f" — {reason}" if reason and reason != "관리자 수동 재라우팅" else ""))
            fresh = offer_next(conn, pk, source="admin", explicit_agency_id=agency_id, reason=reason)
        else:
            add_event(conn, pk, "REROUTED", "admin", "관리자 수동 재라우팅 → 다음 협력사 탐색")
            fresh = offer_next(conn, pk, source="admin", reason=reason)
    return jsonify({"ok": True, "order": serialize_order(conn, fresh, detail=True)})


@app.post("/api/admin/orders/<int:pk>/cancel")
def api_admin_order_cancel(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        row = conn.execute("SELECT * FROM orders WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("주문을 찾을 수 없습니다.")
        fresh, unchanged = cancel_order(conn, row, "관리자", source="admin",
                                        reason=clean_str(data.get("reason"), 200), allow_after_pickup=True)
    return jsonify({"ok": True, "unchanged": unchanged, "order": serialize_order(conn, fresh, detail=True)})


@app.get("/api/admin/stores")
def api_admin_stores():
    require_login(("admin",))
    conn = db()
    rows = conn.execute("SELECT * FROM stores ORDER BY id").fetchall()
    return jsonify({"ok": True, "stores": [serialize_store(conn, s) for s in rows]})


def _store_fields(data, partial=False):
    out = {}
    if not partial or "name" in data:
        name = clean_str(data.get("name"), 80)
        if not name:
            raise bad_request("상점명을 입력해 주세요.")
        out["name"] = name
    if "code" in data:
        code = clean_str(data.get("code"), 30).lower()
        if code and not re.match(r"^[a-z0-9][a-z0-9_-]{1,29}$", code):
            raise bad_request("상점 코드는 영문 소문자/숫자/-/_ 2~30자여야 합니다.")
        out["code"] = code
    for key, col, max_len in (
        ("businessNumber", "business_number", 30), ("district", "district", 30),
        ("ownerName", "owner_name", 40), ("phone", "phone", 40), ("address", "address", 200),
    ):
        if key in data:
            out[col] = clean_str(data.get(key), max_len)
    if "channel" in data:
        ch = clean_str(data.get("channel"), 20).lower()
        if ch not in CHANNEL_LABELS:
            raise bad_request("지원하지 않는 기본 채널입니다.")
        out["channel"] = ch
    if "routePolicy" in data:
        rp = clean_str(data.get("routePolicy"), 20).lower()
        if rp not in ROUTE_POLICY_LABELS:
            raise bad_request("지원하지 않는 라우팅 정책입니다.")
        out["route_policy"] = rp
    if "active" in data:
        out["active"] = 1 if data.get("active") else 0
    return out


@app.post("/api/admin/stores")
def api_admin_store_create():
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    fields = _store_fields(data, partial=False)
    now = iso()
    with tx(conn):
        if not fields.get("code"):
            n = 1
            while conn.execute("SELECT 1 FROM stores WHERE code=?", (f"store{n}",)).fetchone():
                n += 1
            fields["code"] = f"store{n}"
        if conn.execute("SELECT 1 FROM stores WHERE code=?", (fields["code"],)).fetchone():
            raise conflict("이미 사용 중인 상점 코드입니다.", "duplicate_code")
        cols = list(fields.keys()) + ["created_at", "updated_at"]
        vals = list(fields.values()) + [now, now]
        cur = conn.execute(
            f"INSERT INTO stores ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", vals
        )
        store = get_store(conn, cur.lastrowid)
    return jsonify({"ok": True, "store": serialize_store(conn, store)}), 201


@app.patch("/api/admin/stores/<int:pk>")
def api_admin_store_update(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    fields = _store_fields(data, partial=True)
    with tx(conn):
        store = get_store(conn, pk)
        if store is None:
            raise not_found("상점을 찾을 수 없습니다.")
        if "code" in fields and fields["code"] and fields["code"] != store["code"]:
            if conn.execute("SELECT 1 FROM stores WHERE code=? AND id<>?", (fields["code"], pk)).fetchone():
                raise conflict("이미 사용 중인 상점 코드입니다.", "duplicate_code")
        if not fields:
            return jsonify({"ok": True, "store": serialize_store(conn, store)})
        fields["updated_at"] = iso()
        sets = ",".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE stores SET {sets} WHERE id=?", list(fields.values()) + [pk])
        store = get_store(conn, pk)
    return jsonify({"ok": True, "store": serialize_store(conn, store)})


@app.get("/api/admin/stores/<int:pk>/api-keys")
def api_admin_store_keys(pk):
    require_login(("admin",))
    conn = db()
    if get_store(conn, pk) is None:
        raise not_found("상점을 찾을 수 없습니다.")
    rows = conn.execute("SELECT * FROM api_keys WHERE owner_type='store' AND store_id=? ORDER BY id DESC LIMIT 10", (pk,)).fetchall()
    return jsonify({"ok": True, "apiKeys": [serialize_api_key(k) for k in rows]})


@app.post("/api/admin/stores/<int:pk>/api-keys")
def api_admin_store_keys_create(pk):
    user = require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        if get_store(conn, pk) is None:
            raise not_found("상점을 찾을 수 없습니다.")
        raw, row = generate_api_key(conn, "store", store_id=pk,
                                    label=clean_str(data.get("label"), 60) or "상점 API 키",
                                    rotated_by=f"admin:{user['username']}")
    return jsonify({"ok": True, "apiKey": raw, "key": serialize_api_key(row),
                    "message": "이 API 키는 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요."}), 201


@app.delete("/api/admin/stores/<int:pk>/api-keys/<int:key_id>")
def api_admin_store_key_revoke(pk, key_id):
    user = require_login(("admin",))
    conn = db()
    row = conn.execute("SELECT * FROM api_keys WHERE id=? AND owner_type='store' AND store_id=?", (key_id, pk)).fetchone()
    if row is None:
        raise not_found("API 키를 찾을 수 없습니다.")
    with tx(conn):
        conn.execute("UPDATE api_keys SET active=0, revoked_at=?, revoked_by=? WHERE id=?",
                     (iso(), f"admin:{user['username']}", key_id))
    return jsonify({"ok": True})


@app.get("/api/admin/agencies")
def api_admin_agencies():
    require_login(("admin",))
    conn = db()
    rows = conn.execute("SELECT * FROM agencies ORDER BY id").fetchall()
    return jsonify({"ok": True, "agencies": [serialize_agency(conn, a) for a in rows],
                    "adapterTypes": [{"code": k, "label": v} for k, v in ADAPTER_LABELS.items()]})


def _agency_fields(data, partial=False):
    out = {}
    if not partial or "name" in data:
        name = clean_str(data.get("name"), 80)
        if not name:
            raise bad_request("협력사명을 입력해 주세요.")
        out["name"] = name
    if "code" in data:
        code = clean_str(data.get("code"), 30).lower()
        if code and not re.match(r"^[a-z0-9][a-z0-9_-]{1,29}$", code):
            raise bad_request("협력사 코드는 영문 소문자/숫자/-/_ 2~30자여야 합니다.")
        out["code"] = code
    if "adapterType" in data:
        at = clean_str(data.get("adapterType"), 20).lower()
        if at not in ADAPTER_LABELS:
            raise bad_request("지원하지 않는 어댑터 유형입니다.")
        out["adapter_type"] = at
    if "district" in data:
        out["district"] = clean_str(data.get("district"), 120) or "서울 전역"
    if "minFee" in data:
        out["min_fee"] = as_int(data.get("minFee"), default=0, minimum=0, maximum=1000000)
    if "phone" in data:
        out["phone"] = clean_str(data.get("phone"), 40)
    if "apiBaseUrl" in data:
        url = clean_str(data.get("apiBaseUrl"), 400)
        if url:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise bad_request("API Base URL은 http:// 또는 https:// 주소여야 합니다.")
        out["api_base_url"] = url
    if "apiKey" in data:
        out["api_key"] = clean_str(data.get("apiKey"), 300)
    if "webhookUrl" in data:
        url = clean_str(data.get("webhookUrl"), 500)
        if url:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise bad_request("웹훅 URL은 http:// 또는 https:// 주소여야 합니다.")
        out["webhook_url"] = url
    if "note" in data:
        out["note"] = clean_str(data.get("note"), 300)
    if "active" in data:
        out["active"] = 1 if data.get("active") else 0
    return out


def _recompute_connected(conn, agency_id):
    a = conn.execute("SELECT * FROM agencies WHERE id=?", (agency_id,)).fetchone()
    if not a:
        return
    if a["adapter_type"] == "internal":
        connected = 1
    else:
        connected = 1 if (a["api_base_url"] and a["api_key"]) else 0
    conn.execute("UPDATE agencies SET connected=? WHERE id=?", (connected, agency_id))


@app.post("/api/admin/agencies")
def api_admin_agency_create():
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    fields = _agency_fields(data, partial=False)
    now = iso()
    with tx(conn):
        if not fields.get("code"):
            code = re.sub(r"[^a-z0-9]+", "-", fields["name"].lower())[:24].strip("-") or "agency"
            base, n = code, 1
            while conn.execute("SELECT 1 FROM agencies WHERE code=?", (code,)).fetchone():
                n += 1
                code = f"{base}-{n}"
            fields["code"] = code
        if conn.execute("SELECT 1 FROM agencies WHERE code=?", (fields["code"],)).fetchone():
            raise conflict("이미 사용 중인 협력사 코드입니다.", "duplicate_code")
        cols = list(fields.keys()) + ["created_at", "updated_at"]
        vals = list(fields.values()) + [now, now]
        cur = conn.execute(f"INSERT INTO agencies ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", vals)
        _recompute_connected(conn, cur.lastrowid)
        agency = get_agency(conn, cur.lastrowid)
    return jsonify({"ok": True, "agency": serialize_agency(conn, agency)}), 201


@app.patch("/api/admin/agencies/<int:pk>")
def api_admin_agency_update(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    fields = _agency_fields(data, partial=True)
    with tx(conn):
        agency = get_agency(conn, pk)
        if agency is None:
            raise not_found("협력사를 찾을 수 없습니다.")
        if "code" in fields and fields["code"] and fields["code"] != agency["code"]:
            if conn.execute("SELECT 1 FROM agencies WHERE code=? AND id<>?", (fields["code"], pk)).fetchone():
                raise conflict("이미 사용 중인 협력사 코드입니다.", "duplicate_code")
        if fields:
            fields["updated_at"] = iso()
            sets = ",".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE agencies SET {sets} WHERE id=?", list(fields.values()) + [pk])
            _recompute_connected(conn, pk)
        agency = get_agency(conn, pk)
    return jsonify({"ok": True, "agency": serialize_agency(conn, agency)})


@app.get("/api/admin/agencies/<int:pk>/api-keys")
def api_admin_agency_keys(pk):
    require_login(("admin",))
    conn = db()
    if get_agency(conn, pk) is None:
        raise not_found("협력사를 찾을 수 없습니다.")
    rows = conn.execute("SELECT * FROM api_keys WHERE owner_type='agency' AND agency_id=? ORDER BY id DESC LIMIT 10", (pk,)).fetchall()
    return jsonify({"ok": True, "apiKeys": [serialize_api_key(k) for k in rows]})


@app.post("/api/admin/agencies/<int:pk>/api-keys")
def api_admin_agency_keys_create(pk):
    user = require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        if get_agency(conn, pk) is None:
            raise not_found("협력사를 찾을 수 없습니다.")
        raw, row = generate_api_key(conn, "agency", agency_id=pk,
                                    label=clean_str(data.get("label"), 60) or "협력사 API 키",
                                    rotated_by=f"admin:{user['username']}")
    return jsonify({"ok": True, "apiKey": raw, "key": serialize_api_key(row),
                    "message": "이 API 키는 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요."}), 201


@app.delete("/api/admin/agencies/<int:pk>/api-keys/<int:key_id>")
def api_admin_agency_key_revoke(pk, key_id):
    user = require_login(("admin",))
    conn = db()
    row = conn.execute("SELECT * FROM api_keys WHERE id=? AND owner_type='agency' AND agency_id=?", (key_id, pk)).fetchone()
    if row is None:
        raise not_found("API 키를 찾을 수 없습니다.")
    with tx(conn):
        conn.execute("UPDATE api_keys SET active=0, revoked_at=?, revoked_by=? WHERE id=?",
                     (iso(), f"admin:{user['username']}", key_id))
    return jsonify({"ok": True})


@app.get("/api/admin/routes")
def api_admin_routes():
    require_login(("admin",))
    conn = db()
    store_id = as_int(request.args.get("storeId"), default=None)
    sql = """SELECT rr.*, s.name AS store_name, s.code AS store_code,
                    a.name AS agency_name, a.code AS agency_code, a.adapter_type, a.connected
             FROM route_rules rr JOIN stores s ON s.id = rr.store_id JOIN agencies a ON a.id = rr.agency_id"""
    params = []
    if store_id:
        sql += " WHERE rr.store_id=?"
        params.append(store_id)
    sql += " ORDER BY rr.store_id ASC, rr.priority ASC, rr.id ASC"
    rows = conn.execute(sql, params).fetchall()
    return jsonify({"ok": True, "routes": [_serialize_route(conn, r) for r in rows]})


@app.post("/api/admin/routes")
def api_admin_route_upsert():
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    store_id = as_int(data.get("storeId"), minimum=1)
    agency_id = as_int(data.get("agencyId"), minimum=1)
    priority = as_int(data.get("priority"), default=1, minimum=1, maximum=99)
    district = clean_str(data.get("district"), 60)
    min_fee = as_int(data.get("minFee"), default=0, minimum=0, maximum=1000000)
    active = 1 if data.get("active", True) else 0
    with tx(conn):
        if get_store(conn, store_id) is None:
            raise not_found("상점을 찾을 수 없습니다.")
        if get_agency(conn, agency_id) is None:
            raise not_found("협력사를 찾을 수 없습니다.")
        existing = conn.execute("SELECT * FROM route_rules WHERE store_id=? AND agency_id=?", (store_id, agency_id)).fetchone()
        if existing:
            conn.execute(
                "UPDATE route_rules SET priority=?, district=?, min_fee=?, active=? WHERE id=?",
                (priority, district, min_fee, active, existing["id"]),
            )
            rule_id = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO route_rules (store_id, agency_id, priority, district, min_fee, active, created_at) VALUES (?,?,?,?,?,?,?)",
                (store_id, agency_id, priority, district, min_fee, active, iso()),
            )
            rule_id = cur.lastrowid
    r = conn.execute(
        """SELECT rr.*, s.name AS store_name, s.code AS store_code, a.name AS agency_name,
                  a.code AS agency_code, a.adapter_type, a.connected
           FROM route_rules rr JOIN stores s ON s.id=rr.store_id JOIN agencies a ON a.id=rr.agency_id WHERE rr.id=?""",
        (rule_id,),
    ).fetchone()
    return jsonify({"ok": True, "route": _serialize_route(conn, r)}), 201


@app.patch("/api/admin/routes/<int:pk>")
def api_admin_route_update(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        row = conn.execute("SELECT * FROM route_rules WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("라우팅 규칙을 찾을 수 없습니다.")
        fields = {}
        if "priority" in data:
            fields["priority"] = as_int(data.get("priority"), minimum=1, maximum=99)
        if "district" in data:
            fields["district"] = clean_str(data.get("district"), 60)
        if "minFee" in data:
            fields["min_fee"] = as_int(data.get("minFee"), default=0, minimum=0, maximum=1000000)
        if "active" in data:
            fields["active"] = 1 if data.get("active") else 0
        if fields:
            sets = ",".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE route_rules SET {sets} WHERE id=?", list(fields.values()) + [pk])
    r = conn.execute(
        """SELECT rr.*, s.name AS store_name, s.code AS store_code, a.name AS agency_name,
                  a.code AS agency_code, a.adapter_type, a.connected
           FROM route_rules rr JOIN stores s ON s.id=rr.store_id JOIN agencies a ON a.id=rr.agency_id WHERE rr.id=?""",
        (pk,),
    ).fetchone()
    return jsonify({"ok": True, "route": _serialize_route(conn, r)})


@app.delete("/api/admin/routes/<int:pk>")
def api_admin_route_delete(pk):
    require_login(("admin",))
    conn = db()
    with tx(conn):
        cur = conn.execute("DELETE FROM route_rules WHERE id=?", (pk,))
        if cur.rowcount == 0:
            raise not_found("라우팅 규칙을 찾을 수 없습니다.")
    return jsonify({"ok": True})


@app.get("/api/admin/settings")
def api_admin_settings():
    require_login(("admin",))
    conn = db()
    s = settings_public(conn)
    return jsonify({"ok": True, "settings": s, "routePolicies": [{"code": k, "label": v} for k, v in ROUTE_POLICY_LABELS.items()]})


@app.patch("/api/admin/settings")
def api_admin_settings_update():
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    updates = {}
    if "relayFeeRate" in data:
        v = as_float(data.get("relayFeeRate"), minimum=0, maximum=50)
        updates["relay_fee_rate"] = str(v)
    if "fallbackTimeoutSeconds" in data:
        v = as_int(data.get("fallbackTimeoutSeconds"), minimum=0, maximum=3600)
        updates["fallback_timeout_seconds"] = str(v)
    if "baseFee" in data:
        updates["base_fee"] = str(as_int(data.get("baseFee"), minimum=0, maximum=100000))
    if "baseDistanceKm" in data:
        updates["base_distance_km"] = str(as_float(data.get("baseDistanceKm"), minimum=0.1, maximum=50))
    if "per100mFee" in data:
        updates["per_100m_fee"] = str(as_int(data.get("per100mFee"), minimum=0, maximum=10000))
    if "expectedPickupMinutes" in data:
        updates["expected_pickup_minutes"] = str(as_int(data.get("expectedPickupMinutes"), minimum=1, maximum=180))
    if "coverageDistricts" in data:
        raw = data.get("coverageDistricts")
        if isinstance(raw, list):
            raw = ",".join(str(x).strip() for x in raw if str(x).strip())
        updates["coverage_districts"] = clean_str(raw, 200)
    if updates:
        with tx(conn):
            for k, v in updates.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, v),
                )
    return jsonify({"ok": True, "settings": settings_public(conn)})


@app.get("/api/admin/webhooks")
def api_admin_webhooks():
    require_login(("admin",))
    conn = db()
    limit = as_int(request.args.get("limit"), default=100, minimum=1, maximum=300)
    rows = conn.execute(
        """SELECT w.*, o.order_id AS order_no, a.name AS agency_name, a.code AS agency_code
           FROM webhook_deliveries w LEFT JOIN orders o ON o.id = w.order_pk
           LEFT JOIN agencies a ON a.id = w.agency_id ORDER BY w.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    out = []
    for h in rows:
        item = serialize_webhook(h)
        item["orderNo"] = h["order_no"]
        item["agencyName"] = h["agency_name"]
        item["agencyCode"] = h["agency_code"]
        item["payload"] = None  # 목록에서는 생략
        out.append(item)
    return jsonify({"ok": True, "deliveries": out, "count": len(out)})


@app.post("/api/admin/webhooks/<int:pk>/retry")
def api_admin_webhook_retry(pk):
    require_login(("admin",))
    conn = db()
    with tx(conn):
        row = conn.execute("SELECT * FROM webhook_deliveries WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("웹훅 전달 기록을 찾을 수 없습니다.")
        if row["order_pk"] is None:
            raise conflict("원본 주문이 삭제되어 재시도할 수 없습니다.")
        order = conn.execute("SELECT * FROM orders WHERE id=?", (row["order_pk"],)).fetchone()
        agency = get_agency(conn, row["agency_id"])
        if order is None or agency is None:
            raise not_found("주문 또는 협력사를 찾을 수 없습니다.")
        if not agency["webhook_url"]:
            new_row = send_webhook(conn, order, agency, row["event"], retry_of=row)
        else:
            # 저장된 payload 대신 현재 기준으로 재전송(주문 상태 최신 반영)
            try:
                extra = json.loads(row["payload"]).get("reason")
            except Exception:  # noqa: BLE001
                extra = None
            new_row = send_webhook(conn, order, agency, row["event"],
                                   extra={"reason": extra} if extra else None, retry_of=row)
    return jsonify({"ok": True, "delivery": serialize_webhook(new_row)})


# ---------------------------------------------------------------------------
# 관리자: 배달 플랫폼 연동 관리 (배민 · 쿠팡이츠 · 요기요 · 땡겨요)
# ---------------------------------------------------------------------------


def serialize_platform_integration(conn, row):
    store = get_store(conn, row["store_id"])
    meta = PLATFORMS.get(row["platform"], {"label": row["platform"], "short": row["platform"], "partner": ""})
    return {
        "id": row["id"], "platform": row["platform"], "platformLabel": meta["label"],
        "storeId": row["store_id"], "storeName": store["name"] if store else "", "storeCode": store["code"] if store else "",
        "merchantExtId": row["merchant_ext_id"], "enabled": bool(row["enabled"]),
        "connected": bool(row["connected"]),
        "connectionLabel": "연동됨" if row["connected"] else "테스트/미연동 (공식 제휴 API 키 필요)",
        "webhookPath": f"/api/v1/webhooks/{row['platform']}",
        "secretConfigured": bool(row["secret_hash"]), "secretMask": row["secret_mask"],
        "hasOfficialKey": bool(row["official_api_key_mask"]), "officialKeyMask": row["official_api_key_mask"],
        "lastOrderAt": row["last_order_at"],
        "createdAt": row["created_at"], "updatedAt": row["updated_at"],
    }


def _new_platform_secret():
    return "bbr_wh_" + secrets.token_hex(20)


@app.get("/api/admin/platforms")
def api_admin_platforms():
    require_login(("admin",))
    conn = db()
    rows = conn.execute("SELECT * FROM platform_integrations ORDER BY platform, id").fetchall()
    by = {code: [] for code in PLATFORM_CODES}
    for r in rows:
        if r["platform"] in by:
            by[r["platform"]].append(serialize_platform_integration(conn, r))
    out = []
    for code, meta in PLATFORMS.items():
        items = by.get(code, [])
        out.append({
            "code": code, "label": meta["label"], "short": meta["short"], "partner": meta["partner"],
            "webhookPath": f"/api/v1/webhooks/{code}",
            "connectedCount": sum(1 for i in items if i["connected"]),
            "mappedCount": len(items),
            "statusLabel": "연동됨" if any(i["connected"] for i in items) else "테스트/미연동 (공식 제휴 API 키 필요)",
            "integrations": items,
        })
    stores = conn.execute("SELECT * FROM stores ORDER BY id").fetchall()
    return jsonify({"ok": True, "platforms": out,
                    "stores": [{"id": s["id"], "code": s["code"], "name": s["name"], "district": s["district"]} for s in stores]})


@app.post("/api/admin/platforms/<platform>/integrations")
def api_admin_platform_integration_create(platform):
    user = require_login(("admin",))
    platform = (platform or "").lower()
    if platform not in PLATFORMS:
        raise not_found("지원하지 않는 플랫폼입니다.")
    conn = db()
    data = request.get_json(silent=True) or {}
    store_id = as_int(data.get("storeId"), minimum=1)
    merchant_ext_id = clean_str(data.get("merchantExtId"), 120)
    if not merchant_ext_id:
        raise bad_request("플랫폼 매장 ID(merchantExtId)를 입력해 주세요.")
    secret = _new_platform_secret()
    now = iso()
    with tx(conn):
        if get_store(conn, store_id) is None:
            raise not_found("상점을 찾을 수 없습니다.")
        if conn.execute("SELECT 1 FROM platform_integrations WHERE platform=? AND store_id=?", (platform, store_id)).fetchone():
            raise conflict("이 플랫폼에 이미 매핑된 상점입니다.", "duplicate_mapping")
        cur = conn.execute(
            """INSERT INTO platform_integrations (platform, store_id, merchant_ext_id, enabled, secret_hash, secret_obf, secret_mask, connected, created_at, updated_at)
               VALUES (?,?,?,1,?,?,?,0,?,?)""",
            (platform, store_id, merchant_ext_id, sha256_hex(secret), obfuscate_value(conn, secret), mask_secret(secret), now, now),
        )
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "integration": serialize_platform_integration(conn, row), "webhookSecret": secret,
                    "message": "이 웹훅 시크릿은 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요."}), 201


@app.patch("/api/admin/platforms/integrations/<int:pk>")
def api_admin_platform_integration_update(pk):
    require_login(("admin",))
    conn = db()
    data = request.get_json(silent=True) or {}
    with tx(conn):
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("플랫폼 연동을 찾을 수 없습니다.")
        fields = {"updated_at": iso()}
        if "merchantExtId" in data:
            mid = clean_str(data.get("merchantExtId"), 120)
            if not mid:
                raise bad_request("플랫폼 매장 ID를 입력해 주세요.")
            fields["merchant_ext_id"] = mid
        if "enabled" in data:
            fields["enabled"] = 1 if data.get("enabled") else 0
        if "officialApiKey" in data:
            key_val = clean_str(data.get("officialApiKey"), 300)
            if key_val:
                fields["official_api_key_obf"] = obfuscate_value(conn, key_val)
                fields["official_api_key_mask"] = mask_secret(key_val)
                fields["connected"] = 1
            else:
                fields["official_api_key_obf"] = ""
                fields["official_api_key_mask"] = ""
                fields["connected"] = 0
        sets = ",".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE platform_integrations SET {sets} WHERE id=?", list(fields.values()) + [pk])
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (pk,)).fetchone()
    return jsonify({"ok": True, "integration": serialize_platform_integration(conn, row)})


@app.delete("/api/admin/platforms/integrations/<int:pk>")
def api_admin_platform_integration_delete(pk):
    require_login(("admin",))
    conn = db()
    with tx(conn):
        cur = conn.execute("DELETE FROM platform_integrations WHERE id=?", (pk,))
        if cur.rowcount == 0:
            raise not_found("플랫폼 연동을 찾을 수 없습니다.")
    return jsonify({"ok": True})


@app.post("/api/admin/platforms/integrations/<int:pk>/rotate-secret")
def api_admin_platform_integration_rotate(pk):
    require_login(("admin",))
    conn = db()
    secret = _new_platform_secret()
    with tx(conn):
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (pk,)).fetchone()
        if row is None:
            raise not_found("플랫폼 연동을 찾을 수 없습니다.")
        conn.execute(
            "UPDATE platform_integrations SET secret_hash=?, secret_obf=?, secret_mask=?, updated_at=? WHERE id=?",
            (sha256_hex(secret), obfuscate_value(conn, secret), mask_secret(secret), iso(), pk),
        )
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (pk,)).fetchone()
    return jsonify({"ok": True, "integration": serialize_platform_integration(conn, row), "webhookSecret": secret,
                    "message": "이 웹훅 시크릿은 지금 한 번만 표시됩니다. 기존 시크릿은 무효화되었습니다."})


@app.post("/api/admin/platforms/<platform>/test-order")
def api_admin_platform_test_order(platform):
    """플랫폼별 샘플 주문을 정규화·접수하여 중계 허브 → 배달대행사 배차까지 종단간 테스트"""
    require_login(("admin",))
    platform = (platform or "").lower()
    if platform not in PLATFORMS:
        raise not_found("지원하지 않는 플랫폼입니다.")
    conn = db()
    data = request.get_json(silent=True) or {}
    integration_id = as_int(data.get("integrationId"), default=None)
    with tx(conn):
        if integration_id:
            integ = conn.execute("SELECT * FROM platform_integrations WHERE id=? AND platform=?", (integration_id, platform)).fetchone()
        else:
            integ = conn.execute("SELECT * FROM platform_integrations WHERE platform=? AND enabled=1 ORDER BY id LIMIT 1", (platform,)).fetchone()
        if integ is None:
            raise bad_request("이 플랫폼에 매핑된 상점이 없습니다. 상점 매핑을 먼저 추가해 주세요.", "no_mapping")
        store = get_store(conn, integ["store_id"])
        sample = build_platform_sample_payload(platform, conn, store, integ)
        norm = normalize_platform_payload(platform, sample)
        norm["orderAgencyOrderId"] = f"{platform}:TEST:{secrets.token_hex(4)}"
        norm["memo"] = "[플랫폼 테스트] " + (norm.get("memo") or "")
        norm["channel"] = platform
        order, _ = create_order(conn, store["id"], norm, source=f"platform_test:{platform}", created_by="admin")
        conn.execute("UPDATE platform_integrations SET last_order_at=?, updated_at=? WHERE id=?", (iso(), iso(), integ["id"]))
    return jsonify({
        "ok": True, "platform": platform, "platformLabel": PLATFORMS[platform]["label"],
        "samplePayload": sample,
        "order": serialize_order(conn, order, detail=True),
    }), 201


# ---------------------------------------------------------------------------
# 앱 초기화
# ---------------------------------------------------------------------------

init_db()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
