# -*- coding: utf-8 -*-
"""
DB 호환 레이어 — SQLite(기본) 와 PostgreSQL(DATABASE_URL) 을 같은 인터페이스로 사용합니다.

- DATABASE_URL 이 비어 있으면 기존과 동일하게 SQLite(RELAY_DB_PATH, 기본 data/relay.db)로 동작합니다.
- DATABASE_URL 이 postgres:// 또는 postgresql:// 로 시작하면 psycopg(3)로 PostgreSQL에 연결합니다.
  * '?' 플레이스홀더 → '%s' 자동 변환
  * INSERT ... INTO <id 있는 테이블> → RETURNING id 를 붙여 cursor.lastrowid 제공
  * BEGIN IMMEDIATE → BEGIN (자동커밋 모드에서 명시적 트랜잭션)
  * sqlite3 예외 → DatabaseError/IntegrityError/OperationalError 로 통일
"""
import os
import re
import sqlite3
import urllib.parse

# ---------------------------------------------------------------------------
# 공통 예외 (SQLite / PostgreSQL 동일하게 사용)
# ---------------------------------------------------------------------------


class DatabaseError(Exception):
    pass


class IntegrityError(DatabaseError):
    pass


class OperationalError(DatabaseError):
    pass


# 시리얼 id 컬럼을 가진 테이블 (INSERT 후 cursor.lastrowid 사용 대상)
ID_TABLES = {
    "stores",
    "agencies",
    "users",
    "route_rules",
    "api_keys",
    "orders",
    "order_attempts",
    "order_events",
    "webhook_deliveries",
    "platform_integrations",
}


def database_url():
    """현재 환경의 DATABASE_URL (없으면 빈 문자열). 요청 시점에 읽습니다."""
    return (os.environ.get("DATABASE_URL") or "").strip()


def is_postgres_url(url):
    return bool(url) and url.lower().startswith(("postgres://", "postgresql://"))


def normalize_dsn(url):
    """Render 등에서 주는 postgres:// URL을 psycopg/libpq가 이해하는 형식으로 정규화."""
    dsn = url.strip()
    if dsn.lower().startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]
    try:
        parsed = urllib.parse.urlsplit(dsn)
        query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        q = {k.lower(): v for k, v in query}
        changed = False
        if q.get("ssl", "").lower() in ("true", "1", "require"):
            query = [(k, v) for k, v in query if k.lower() != "ssl"]
            if "sslmode" not in q:
                query.append(("sslmode", "require"))
            changed = True
        host = (parsed.hostname or "").lower()
        # Render 외부 접속 도메인(*.render.com)은 SSL 필수
        if "sslmode" not in q and host.endswith(".render.com"):
            query.append(("sslmode", "require"))
            changed = True
        if changed:
            dsn = urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, parsed.path,
                 urllib.parse.urlencode(query), parsed.fragment)
            )
    except Exception:  # noqa: BLE001
        pass
    return dsn


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------


class SqliteConnection:
    dialect = "sqlite"

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql, params=()):
        try:
            return self._raw.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise IntegrityError(str(exc)) from exc
        except sqlite3.OperationalError as exc:
            raise OperationalError(str(exc)) from exc
        except sqlite3.Error as exc:
            raise DatabaseError(str(exc)) from exc

    def executescript(self, script):
        try:
            return self._raw.executescript(script)
        except sqlite3.Error as exc:
            raise DatabaseError(str(exc)) from exc

    def close(self):
        try:
            self._raw.close()
        except sqlite3.Error:
            pass


def connect_sqlite(path):
    conn = sqlite3.connect(path, timeout=20, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    return SqliteConnection(conn)


# ---------------------------------------------------------------------------
# PostgreSQL (psycopg 3)
# ---------------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(r"\?")
_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)


def pg_translate_sql(sql):
    """SQLite 방언 SQL → PostgreSQL SQL (플레이스홀더·BEGIN IMMEDIATE·INSERT OR IGNORE)."""
    out = sql.strip()
    if out.upper() == "BEGIN IMMEDIATE":
        return "BEGIN"
    m = re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+(.*)$", out, re.I | re.S)
    if m:
        rest = m.group(1)
        if "ON CONFLICT" not in rest.upper():
            out = "INSERT INTO " + rest.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        else:
            out = "INSERT INTO " + rest
    if "?" in out:
        out = _PLACEHOLDER_RE.sub("%s", out)
    return out


class PgCursor:
    def __init__(self, cur, lastrowid=None, rowcount=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = cur.rowcount if rowcount is None else rowcount

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur)


class PgConnection:
    dialect = "postgres"

    def __init__(self, raw, psycopg_mod):
        self._raw = raw
        self._psycopg = psycopg_mod

    def execute(self, sql, params=()):
        pg = self._psycopg
        translated = pg_translate_sql(sql)
        add_returning = False
        m = _INSERT_RE.match(translated)
        if m and m.group(1).lower() in ID_TABLES and "RETURNING" not in translated.upper():
            translated = translated.rstrip().rstrip(";") + " RETURNING id"
            add_returning = True
        try:
            cur = self._raw.cursor()
            if params:
                cur.execute(translated, params)
            else:
                cur.execute(translated)
        except pg.IntegrityError as exc:
            raise IntegrityError(str(exc)) from exc
        except pg.OperationalError as exc:
            raise OperationalError(str(exc)) from exc
        except pg.Error as exc:
            raise DatabaseError(str(exc)) from exc
        lastrowid = None
        rowcount = cur.rowcount
        if add_returning:
            row = cur.fetchone()
            if row:
                lastrowid = row["id"] if isinstance(row, dict) else row[0]
        return PgCursor(cur, lastrowid=lastrowid, rowcount=rowcount)

    def executescript(self, script):
        pg = self._psycopg
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if not stmt:
                continue
            try:
                cur = self._raw.cursor()
                cur.execute(stmt)
            except pg.IntegrityError as exc:
                raise IntegrityError(str(exc)) from exc
            except pg.OperationalError as exc:
                raise OperationalError(str(exc)) from exc
            except pg.Error as exc:
                raise DatabaseError(str(exc)) from exc

    def close(self):
        try:
            self._raw.close()
        except Exception:  # noqa: BLE001
            pass


def connect_postgres(url):
    """psycopg(3) 연결. 미설치 시 안내 메시지와 함께 RuntimeError."""
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - 배포 환경에서 requirements 설치
        raise RuntimeError(
            "DATABASE_URL(PostgreSQL)이 설정되었지만 psycopg 패키지가 없습니다. "
            "`pip install -r requirements.txt` 로 psycopg[binary]를 설치하세요."
        ) from exc
    dsn = normalize_dsn(url)
    raw = psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=15)
    return PgConnection(raw, psycopg)


# ---------------------------------------------------------------------------
# 스키마 방언 변환 · 컬럼 조회
# ---------------------------------------------------------------------------


def schema_for_dialect(schema_sql, dialect):
    """SQLite 기준 스키마 문자열을 PostgreSQL용 DDL로 변환."""
    if dialect != "postgres":
        return schema_sql
    out = schema_sql
    out = re.sub(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", out, flags=re.I)
    out = re.sub(r"\bREAL\b", "DOUBLE PRECISION", out)
    return out


def table_columns(conn, table):
    if conn.dialect == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name=?",
            (table,),
        ).fetchall()
        return {r["column_name"] for r in rows}
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r["name"] for r in rows}
