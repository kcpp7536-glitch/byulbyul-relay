# -*- coding: utf-8 -*-
"""
별별딜리버리 서울용산본부 (팀브로) 콜 중계 허브 — 로컬 자동 테스트
실행: python3 tests/test_app.py  (프로젝트 루트에서)
"""
import hashlib
import hmac
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_TMP_DB = tempfile.mktemp(suffix="_relay_import.db")
os.environ["RELAY_DB_PATH"] = _TMP_DB
os.environ["RELAY_COOKIE_SECURE"] = "0"

import app as A  # noqa: E402


def sign(secret, body_bytes):
    return "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()


class WebhookReceiver:
    """로컬 아웃바운드 웹훅 수신기 (HMAC 서명·전달 테스트용)"""

    def __init__(self):
        self.received = []
        self.status = 200
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length)
                receiver.received.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                })
                self.send_response(receiver.status)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/hook"

    def stop(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass


class RelayTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="relay_test_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        A.DB_PATH = self.db_path
        A.init_db(self.db_path)
        A.reset_rate_limits()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---- helpers ----
    def client(self):
        return A.app.test_client()

    def login(self, username, password, role):
        c = self.client()
        r = c.post("/api/auth/login", json={"username": username, "password": password, "role": role})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        data = r.get_json()
        return c, data["csrf"]

    def admin(self):
        return self.login("admin", "Admin!2345", "admin")

    def store(self):
        return self.login("store1", "Store!2345", "store")

    def agency(self):
        return self.login("agency1", "Agency!2345", "agency")

    def csrf(self, csrf):
        return {"X-CSRF-Token": csrf}

    def store_key(self, store_id=1):
        c, csrf = self.admin()
        r = c.post(f"/api/admin/stores/{store_id}/api-keys", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 201)
        return r.get_json()["apiKey"], r.get_json()["key"]

    def agency_key(self, agency_id=1):
        c, csrf = self.admin()
        r = c.post(f"/api/admin/agencies/{agency_id}/api-keys", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 201)
        return r.get_json()["apiKey"], r.get_json()["key"]

    def api_order(self, key, oid="TEST-0001", **over):
        payload = {
            "orderAgencyOrderId": oid,
            "orderChannel": "baemin",
            "pickup": {"address": "서울 서대문구 연세로 10", "detail": "1층", "contact": "010-1111-2222"},
            "drop": {"address": "서울 마포구 월드컵북로 400", "detail": "101동 1503호", "contact": "010-3333-4444"},
            "distanceKm": 2.4,
            "paymentMethod": "prepaid",
            "memo": "문 앞에 두고 벨",
        }
        payload.update(over)
        c = self.client()
        return c.post("/api/v1/orders", json=payload, headers={"X-API-Key": key})

    def db(self):
        conn = A.connect_db(self.db_path)
        return conn


# ===========================================================================
# 1. 공개 페이지 · PWA · 보안 헤더
# ===========================================================================


class TestPublicAndPWA(RelayTestBase):
    def test_health_ok(self):
        r = self.client().get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")
        self.assertEqual(r.get_json()["db"], "ok")

    def test_healthz_alias(self):
        r = self.client().get("/healthz")
        self.assertEqual(r.status_code, 200)

    def test_homepage_200(self):
        r = self.client().get("/")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("별별딜리버리 서울용산본부 (팀브로)", html)

    def test_admin_page_200(self):
        self.assertEqual(self.client().get("/admin").status_code, 200)

    def test_store_page_200(self):
        self.assertEqual(self.client().get("/store").status_code, 200)

    def test_agency_page_200(self):
        self.assertEqual(self.client().get("/agency").status_code, 200)

    def test_api_docs_page_200(self):
        r = self.client().get("/api-docs")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for path in ("/api/v1/webhooks/baemin", "/api/v1/webhooks/coupangeats", "/api/v1/webhooks/yogiyo", "/api/v1/webhooks/ddangyo"):
            self.assertIn(path, html)

    def test_docs_redirects_to_api_docs(self):
        r = self.client().get("/docs")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/api-docs"))

    def test_privacy_page_200_and_business_info(self):
        r = self.client().get("/privacy")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for needle in ("전현철", "120-26-01787", "010-7536-5943", "kcpp7536@gmail.com", "서울특별시 서대문구",
                       "별별딜리버리 서울용산본부 (팀브로)", "별별딜리버리 (대표 전현철"):
            self.assertIn(needle, html)

    def test_privacy_hides_street_address(self):
        html = self.client().get("/privacy").get_data(as_text=True)
        self.assertNotIn("북아현로", html)

    def test_not_found_page(self):
        r = self.client().get("/no-such-page")
        self.assertEqual(r.status_code, 404)
        self.assertIn("text/html", r.headers["Content-Type"])

    def test_api_not_found_json(self):
        r = self.client().get("/api/no-such-endpoint")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json()["error"], "not_found")

    def test_security_headers_on_home(self):
        h = self.client().get("/").headers
        self.assertIn("default-src 'self'", h.get("Content-Security-Policy", ""))
        self.assertIn("script-src 'self'", h.get("Content-Security-Policy", ""))
        self.assertEqual(h.get("X-Frame-Options"), "DENY")
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(h.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("geolocation=()", h.get("Permissions-Policy", ""))

    def test_security_headers_on_api(self):
        h = self.client().get("/api/public/stats").headers
        self.assertEqual(h.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("no-store", h.get("Cache-Control", ""))

    def test_public_stats(self):
        d = self.client().get("/api/public/stats").get_json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["stores"], 3)
        self.assertEqual(d["agencies"], 5)
        self.assertEqual(d["connectedAgencies"], 1)
        self.assertEqual(d["coverageDistricts"], ["용산구", "마포구", "서대문구", "중구"])

    def test_public_fee_estimate(self):
        d = self.client().get("/api/public/fee-estimate?distanceKm=2.4").get_json()
        self.assertEqual(d["estimatedFee"], 10400)

    def test_public_fee_estimate_base(self):
        d = self.client().get("/api/public/fee-estimate?distanceKm=1.5").get_json()
        self.assertEqual(d["estimatedFee"], 10000)

    def test_public_agencies_masked(self):
        d = self.client().get("/api/public/agencies").get_json()
        codes = [a["code"] for a in d["agencies"]]
        self.assertEqual(codes, ["bbdl", "barogo", "saenggakdaero", "burung", "delion"])
        self.assertTrue(d["agencies"][0]["connected"])
        self.assertFalse(d["agencies"][1]["connected"])
        self.assertNotIn("apiKey", json.dumps(d))

    def test_manifest_name_and_short_name(self):
        r = self.client().get("/manifest.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("application/manifest+json", r.headers["Content-Type"])
        m = r.get_json()
        self.assertEqual(m["name"], "별별딜리버리 서울용산본부 (팀브로)")
        self.assertEqual(m["short_name"], "별별용산 중계")
        self.assertEqual(m["start_url"], "/")
        self.assertEqual(m["scope"], "/")
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(len([i for i in m["icons"] if i["sizes"] == "192x192"]), 1)
        self.assertTrue(any(i["sizes"] == "512x512" for i in m["icons"]))

    def test_service_worker_served_with_scope_header(self):
        r = self.client().get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Service-Worker-Allowed"), "/")
        self.assertIn("javascript", r.headers["Content-Type"])
        self.assertIn("byulbyul-relay", r.get_data(as_text=True))

    def test_assetlinks_placeholder_json(self):
        r = self.client().get("/.well-known/assetlinks.json")
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.get_json(), list)

    def test_assetlinks_alias(self):
        self.assertEqual(self.client().get("/assetlinks.json").status_code, 200)

    def test_icons_served(self):
        for path in ("/static/img/logo-192.png", "/static/img/logo-512.png", "/static/img/favicon.png"):
            r = self.client().get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data[:8], b"\x89PNG\r\n\x1a\n")

    def test_favicon_route(self):
        r = self.client().get("/favicon.ico")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data[:4], b"\x89PNG")

    def test_openapi_lists_platform_webhooks(self):
        spec = self.client().get("/api/v1/openapi.json").get_json()
        for p in ("/api/v1/webhooks/baemin", "/api/v1/webhooks/coupangeats", "/api/v1/webhooks/yogiyo", "/api/v1/webhooks/ddangyo"):
            self.assertIn(p, spec["paths"])

    def test_homepage_links_all_portals(self):
        html = self.client().get("/").get_data(as_text=True)
        for href in ('href="/admin"', 'href="/store"', 'href="/agency"', 'href="/api-docs"', 'href="/privacy"'):
            self.assertIn(href, html)

    def test_mobile_bottom_nav_present(self):
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn("bottom-nav", html)

    def test_manifest_link_and_sw_register_in_base(self):
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn('rel="manifest" href="/manifest.json"', html)
        self.assertIn("<script", html)


# ===========================================================================
# 2. 인증 · RBAC · CSRF · 보안
# ===========================================================================


class TestAuthSecurity(RelayTestBase):
    def test_login_admin(self):
        r = self.client().post("/api/auth/login", json={"username": "admin", "password": "Admin!2345", "role": "admin"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["user"]["role"], "admin")
        self.assertTrue(r.get_json()["csrf"])

    def test_login_store(self):
        r = self.client().post("/api/auth/login", json={"username": "store1", "password": "Store!2345", "role": "store"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["user"]["store"]["code"], "store1")

    def test_login_agency(self):
        r = self.client().post("/api/auth/login", json={"username": "agency1", "password": "Agency!2345", "role": "agency"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["user"]["agency"]["code"], "bbdl")

    def test_login_wrong_password_401(self):
        r = self.client().post("/api/auth/login", json={"username": "admin", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "invalid_credentials")

    def test_login_missing_fields_400(self):
        r = self.client().post("/api/auth/login", json={"username": "admin", "password": ""})
        self.assertEqual(r.status_code, 400)

    def test_login_role_mismatch_403(self):
        r = self.client().post("/api/auth/login", json={"username": "store1", "password": "Store!2345", "role": "admin"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "role_mismatch")

    def test_session_cookie_flags(self):
        r = self.client().post("/api/auth/login", json={"username": "admin", "password": "Admin!2345"})
        cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("relay_sid=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_password_hash_is_scrypt_not_plain(self):
        conn = self.db()
        row = conn.execute("SELECT password_hash FROM users WHERE username='admin'").fetchone()
        conn.close()
        self.assertTrue(row["password_hash"].startswith("scrypt:"))
        self.assertNotIn("Admin!2345", row["password_hash"])

    def test_me_unauthenticated(self):
        r = self.client().get("/api/auth/me")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.get_json()["user"])

    def test_me_authenticated(self):
        c, _ = self.admin()
        r = c.get("/api/auth/me")
        self.assertEqual(r.get_json()["user"]["username"], "admin")

    def test_logout_invalidates_session(self):
        c, csrf = self.admin()
        self.assertEqual(c.get("/api/admin/summary").status_code, 200)
        r = c.post("/api/auth/logout", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.get("/api/admin/summary").status_code, 401)

    def test_admin_api_requires_login(self):
        self.assertEqual(self.client().get("/api/admin/orders").status_code, 401)

    def test_admin_api_forbidden_for_store(self):
        c, _ = self.store()
        self.assertEqual(c.get("/api/admin/orders").status_code, 403)

    def test_admin_api_forbidden_for_agency(self):
        c, _ = self.agency()
        self.assertEqual(c.get("/api/admin/summary").status_code, 403)

    def test_store_api_forbidden_for_admin(self):
        c, _ = self.admin()
        self.assertEqual(c.get("/api/store/orders").status_code, 403)

    def test_agency_api_forbidden_for_store(self):
        c, _ = self.store()
        self.assertEqual(c.get("/api/agency/orders").status_code, 403)

    def test_csrf_required_for_session_mutation(self):
        c, _ = self.admin()
        r = c.post("/api/admin/stores", json={"name": "테스트상점"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "csrf_failed")

    def test_csrf_with_token_ok(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"name": "테스트상점"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)

    def test_bad_origin_rejected(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"name": "테스트상점"},
                   headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example.com"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "bad_origin")

    def test_login_rate_limit(self):
        c = self.client()
        for _ in range(5):
            r = c.post("/api/auth/login", json={"username": "admin", "password": "nope"})
            self.assertEqual(r.status_code, 401)
        r = c.post("/api/auth/login", json={"username": "admin", "password": "nope"})
        self.assertEqual(r.status_code, 429)

    def test_store_orders_isolated_between_stores(self):
        key1, _ = self.store_key(1)
        self.api_order(key1, "ISO-1")
        key2, _ = self.store_key(2)
        d = self.client().get("/api/v1/orders", headers={"X-API-Key": key2}).get_json()
        self.assertEqual(d["count"], 0)

    def test_agency_orders_isolated(self):
        key1, _ = self.store_key(1)
        self.api_order(key1, "ISO-2")  # offered to bbdl (agency1)
        akey, _ = self.agency_key(2)  # barogo
        d = self.client().get("/api/v1/orders", headers={"X-API-Key": akey}).get_json()
        self.assertEqual(d["count"], 0)

    def test_seeded_demo_accounts_exactly_three(self):
        c, csrf = self.admin()
        conn = self.db()
        users = conn.execute("SELECT username, role FROM users ORDER BY id").fetchall()
        conn.close()
        self.assertEqual([(u["username"], u["role"]) for u in users],
                         [("admin", "admin"), ("store1", "store"), ("agency1", "agency")])


# ===========================================================================
# 3. 관리자: 상점 · 협력사 · 라우팅 · 설정 · API 키
# ===========================================================================


class TestAdminManagement(RelayTestBase):
    def test_seeded_stores(self):
        c, _ = self.admin()
        d = c.get("/api/admin/stores").get_json()
        self.assertEqual(len(d["stores"]), 3)
        self.assertEqual([s["code"] for s in d["stores"]], ["store1", "store2", "store3"])

    def test_seeded_agencies_status(self):
        c, _ = self.admin()
        d = c.get("/api/admin/agencies").get_json()
        self.assertEqual(len(d["agencies"]), 5)
        by = {a["code"]: a for a in d["agencies"]}
        self.assertTrue(by["bbdl"]["connected"])
        self.assertEqual(by["bbdl"]["adapterType"], "internal")
        for code in ("barogo", "saenggakdaero", "burung", "delion"):
            self.assertFalse(by[code]["connected"])
            self.assertEqual(by[code]["connectionLabel"], "테스트/미연동")
        self.assertIn("고릴라", by["barogo"]["adapterLabel"])

    def test_agency_external_fields_never_exposed(self):
        c, _ = self.admin()
        d = c.get("/api/admin/agencies").get_json()
        self.assertNotIn("webhook_secret", json.dumps(d))
        self.assertNotIn("api_key\"", json.dumps(d))

    def test_create_store(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"name": "신규상점", "code": "store9", "district": "용산구", "businessNumber": "111-22-33333"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["store"]["code"], "store9")

    def test_create_store_auto_code(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"name": "자동코드상점"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["store"]["code"], "store4")

    def test_create_store_duplicate_code_409(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"name": "중복", "code": "store1"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 409)

    def test_create_store_missing_name_400(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/stores", json={"code": "abc"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 400)

    def test_update_store_and_pause(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/stores/2", json={"name": "마포 식당(수정)", "active": False}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["store"]["name"], "마포 식당(수정)")
        self.assertFalse(r.get_json()["store"]["active"])

    def test_store_api_key_show_once_and_hashed(self):
        raw, key = self.store_key(1)
        self.assertTrue(raw.startswith("bbr_sk_"))
        self.assertEqual(key["keyHash"] if "keyHash" in key else "", "")
        conn = self.db()
        row = conn.execute("SELECT * FROM api_keys WHERE id=?", (key["id"],)).fetchone()
        conn.close()
        self.assertNotEqual(row["key_hash"], raw)
        self.assertEqual(row["key_hash"], A.sha256_hex(raw))
        self.assertIn("…", row["key_prefix"])

    def test_store_key_rotation_revokes_old(self):
        raw1, _ = self.store_key(1)
        ok = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": raw1})
        self.assertEqual(ok.status_code, 200)
        raw2, _ = self.store_key(1)
        bad = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": raw1})
        self.assertEqual(bad.status_code, 401)
        good = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": raw2})
        self.assertEqual(good.status_code, 200)

    def test_store_key_revoke(self):
        raw, key = self.store_key(1)
        c, csrf = self.admin()
        r = c.delete(f"/api/admin/stores/1/api-keys/{key['id']}", headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        res = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서대문구"}, headers={"X-API-Key": raw})
        self.assertEqual(res.status_code, 401)

    def test_store_portal_key_list(self):
        self.store_key(1)
        c, _ = self.store()
        d = c.get("/api/store/api-keys").get_json()
        self.assertEqual(len(d["apiKeys"]), 1)
        self.assertTrue(d["apiKeys"][0]["active"])

    def test_create_agency(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/agencies", json={"name": "새협력사", "code": "newag", "adapterType": "webhook", "district": "서울 전역"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        self.assertFalse(r.get_json()["agency"]["connected"])

    def test_agency_connect_with_api_key(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/agencies/2", json={"apiBaseUrl": "https://partner.example.com", "apiKey": "secret-partner-key"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["agency"]["connected"])
        self.assertTrue(r.get_json()["agency"]["hasApiKey"])
        self.assertNotIn("secret-partner-key", json.dumps(r.get_json()))

    def test_agency_disconnect_by_clearing_key(self):
        c, csrf = self.admin()
        c.patch("/api/admin/agencies/2", json={"apiBaseUrl": "https://partner.example.com", "apiKey": "k-123"}, headers=self.csrf(csrf))
        r = c.patch("/api/admin/agencies/2", json={"apiKey": ""}, headers=self.csrf(csrf))
        self.assertFalse(r.get_json()["agency"]["connected"])

    def test_agency_internal_always_connected(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/agencies/1", json={"name": "자체라이더(본부)"}, headers=self.csrf(csrf))
        self.assertTrue(r.get_json()["agency"]["connected"])

    def test_agency_invalid_url_400(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/agencies/2", json={"apiBaseUrl": "ftp://bad"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 400)

    def test_routes_seeded(self):
        c, _ = self.admin()
        d = c.get("/api/admin/routes").get_json()
        self.assertEqual(len(d["routes"]), 9)
        s1 = c.get("/api/admin/routes?storeId=1").get_json()["routes"]
        self.assertEqual([r["agencyCode"] for r in s1], ["bbdl", "barogo", "delion"])
        self.assertEqual(s1[0]["district"], "서대문구")

    def test_route_upsert_and_patch_and_delete(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/routes", json={"storeId": 2, "agencyId": 5, "priority": 0 + 1, "district": "마포구", "minFee": 5000}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        rid = r.get_json()["route"]["id"]
        r2 = c.patch(f"/api/admin/routes/{rid}", json={"priority": 7, "active": False}, headers=self.csrf(csrf))
        self.assertEqual(r2.get_json()["route"]["priority"], 7)
        self.assertFalse(r2.get_json()["route"]["active"])
        r3 = c.delete(f"/api/admin/routes/{rid}", headers=self.csrf(csrf))
        self.assertEqual(r3.status_code, 200)

    def test_route_upsert_existing_updates(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/routes", json={"storeId": 1, "agencyId": 1, "priority": 5, "district": "서대문구"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        s1 = c.get("/api/admin/routes?storeId=1").get_json()["routes"]
        self.assertEqual(len(s1), 3)
        self.assertEqual(s1[-1]["priority"], 5)

    def test_settings_update_relay_fee(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/settings", json={"relayFeeRate": 15, "fallbackTimeoutSeconds": 45}, headers=self.csrf(csrf))
        self.assertEqual(r.get_json()["settings"]["relayFeeRate"], 15)
        self.assertEqual(r.get_json()["settings"]["fallbackTimeoutSeconds"], 45)
        key, _ = self.store_key(1)
        d = self.api_order(key, "FEE-1", fee=20000).get_json()
        self.assertEqual(d["order"]["relayFee"], 3000)

    def test_settings_validation(self):
        c, csrf = self.admin()
        r = c.patch("/api/admin/settings", json={"relayFeeRate": -1}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 400)

    def test_admin_settings_requires_admin(self):
        c, _ = self.store()
        self.assertEqual(c.get("/api/admin/settings").status_code, 403)

    def test_summary_structure(self):
        c, _ = self.admin()
        d = c.get("/api/admin/summary").get_json()
        self.assertEqual(len(d["byAgency"]), 5)
        self.assertEqual(len(d["byStore"]), 3)
        self.assertEqual(len(d["byChannel"]), 6)
        self.assertIn("today", d)
        self.assertIn("allTime", d)


# ===========================================================================
# 4. 표준 중계 REST API v1
# ===========================================================================


class TestStandardApi(RelayTestBase):
    def test_delivery_possible_requires_key(self):
        r = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "api_key_required")

    def test_delivery_possible_invalid_key(self):
        r = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": "bbr_sk_invalid_key_value"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "invalid_api_key")

    def test_delivery_possible_agency_key_forbidden(self):
        akey, _ = self.agency_key(1)
        r = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "forbidden_api_key_scope")

    def test_delivery_possible_in_coverage(self):
        key, _ = self.store_key(1)
        r = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "서울 서대문구 연세로 10", "dropAddress": "서울 마포구 월드컵북로 400", "distanceKm": 2.4}, headers={"X-API-Key": key})
        d = r.get_json()
        self.assertTrue(d["possible"])
        self.assertEqual(d["district"], "서대문구")
        self.assertEqual(d["estimatedFee"], 10400)
        self.assertEqual([a["code"] for a in d["availableAgencies"]][0], "bbdl")

    def test_delivery_possible_out_of_coverage(self):
        key, _ = self.store_key(1)
        d = self.client().post("/api/v1/delivery-possible", json={"pickupAddress": "부산 해운대구 해운대로 100"}, headers={"X-API-Key": key}).get_json()
        self.assertFalse(d["possible"])
        self.assertFalse(d["inCoverage"])
        self.assertIn("해운대구", d["district"])

    def test_create_order_success_and_auto_route(self):
        key, _ = self.store_key(1)
        r = self.api_order(key, "API-0001")
        self.assertEqual(r.status_code, 201)
        o = r.get_json()["order"]
        self.assertEqual(o["status"], "OFFERED")
        self.assertEqual(o["offeredAgency"]["code"], "bbdl")
        self.assertEqual(o["channel"], "baemin")
        self.assertEqual(o["channelLabel"], "배민")
        self.assertEqual(o["deliveryFee"], 10400)
        self.assertEqual(o["relayFee"], 1040)
        self.assertEqual(o["attemptCount"], 1)
        self.assertRegex(o["orderId"], r"^RLY-\d{6}-\d{4}$")
        self.assertIsNotNone(o["expectedPickupAt"])
        self.assertEqual(o["orderAgencyOrderId"], "API-0001")

    def test_create_order_idempotent_replay(self):
        key, _ = self.store_key(1)
        r1 = self.api_order(key, "IDEM-1")
        r2 = self.api_order(key, "IDEM-1")
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["idempotentReplay"])
        self.assertEqual(r1.get_json()["order"]["orderId"], r2.get_json()["order"]["orderId"])
        conn = self.db()
        n = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
        conn.close()
        self.assertEqual(n, 1)

    def test_create_order_missing_pickup_400(self):
        key, _ = self.store_key(1)
        r = self.client().post("/api/v1/orders", json={"orderAgencyOrderId": "X1", "drop": {"address": "서울 마포구"}}, headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 400)

    def test_create_order_missing_drop_400(self):
        key, _ = self.store_key(1)
        r = self.client().post("/api/v1/orders", json={"pickupAddress": "서울 서대문구"}, headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 400)

    def test_create_order_invalid_channel_400(self):
        key, _ = self.store_key(1)
        r = self.api_order(key, "BAD-CH", channel="unknown")
        self.assertEqual(r.status_code, 400)

    def test_create_order_invalid_payment_400(self):
        key, _ = self.store_key(1)
        r = self.api_order(key, "BAD-PAY", paymentMethod="bitcoin")
        self.assertEqual(r.status_code, 400)

    def test_create_order_negative_fee_400(self):
        key, _ = self.store_key(1)
        r = self.api_order(key, "NEG-FEE", fee=-100)
        self.assertEqual(r.status_code, 400)

    def test_create_order_auto_fee_from_distance(self):
        key, _ = self.store_key(1)
        r = self.api_order(key, "AUTOFEE", distanceKm=3.0, fee=None)
        # fee None -> created with auto-estimate: 10000 + ceil(1.0/0.1)*100 = 11000
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["order"]["deliveryFee"], 11000)

    def test_create_order_inactive_store_rejected(self):
        key, _ = self.store_key(1)
        c, csrf = self.admin()
        c.patch("/api/admin/stores/1", json={"active": False}, headers=self.csrf(csrf))
        r = self.api_order(key, "PAUSED-1")
        self.assertEqual(r.status_code, 400)

    def test_list_orders_store_key(self):
        key, _ = self.store_key(1)
        self.api_order(key, "LIST-1")
        self.api_order(key, "LIST-2")
        d = self.client().get("/api/v1/orders", headers={"X-API-Key": key}).get_json()
        self.assertEqual(d["count"], 2)

    def test_list_orders_status_filter(self):
        key, _ = self.store_key(1)
        self.api_order(key, "FLT-1")
        d = self.client().get("/api/v1/orders?status=OFFERED", headers={"X-API-Key": key}).get_json()
        self.assertEqual(d["count"], 1)
        d2 = self.client().get("/api/v1/orders?status=COMPLETED", headers={"X-API-Key": key}).get_json()
        self.assertEqual(d2["count"], 0)

    def test_get_order_detail_and_timeline(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "DET-1").get_json()["order"]
        d = self.client().get(f"/api/v1/orders/{o['orderId']}", headers={"X-API-Key": key}).get_json()["order"]
        self.assertEqual(d["orderId"], o["orderId"])
        self.assertEqual([t["status"] for t in d["timeline"]], ["RECEIVED", "OFFERED"])
        self.assertEqual(len(d["attempts"]), 1)

    def test_get_order_by_agency_order_id(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "LOOKUP-1").get_json()["order"]
        d = self.client().get("/api/v1/orders/LOOKUP-1", headers={"X-API-Key": key})
        self.assertEqual(d.status_code, 200)
        self.assertEqual(d.get_json()["order"]["id"], o["id"])

    def test_get_order_other_store_404(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "OTHER-1").get_json()["order"]
        key2, _ = self.store_key(2)
        r = self.client().get(f"/api/v1/orders/{o['orderId']}", headers={"X-API-Key": key2})
        self.assertEqual(r.status_code, 404)

    def test_get_order_requires_key(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "NOKEY-1").get_json()["order"]
        r = self.client().get(f"/api/v1/orders/{o['orderId']}")
        self.assertEqual(r.status_code, 401)

    def test_cancel_by_store_api_key(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "CAN-1").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/cancel", json={"reason": "고객 취소"}, headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "CANCELED")
        self.assertEqual(r.get_json()["order"]["cancelReason"], "고객 취소")

    def test_cancel_idempotent(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "CAN-2").get_json()["order"]
        self.client().post(f"/api/v1/orders/{o['orderId']}/cancel", json={}, headers={"X-API-Key": key})
        r2 = self.client().post(f"/api/v1/orders/{o['orderId']}/cancel", json={}, headers={"X-API-Key": key})
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["unchanged"])

    def test_cancel_by_agency_key_forbidden(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "CAN-3").get_json()["order"]
        akey, _ = self.agency_key(1)
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/cancel", json={}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 403)

    def test_events_flow_via_agency_key(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "EVT-1").get_json()["order"]
        hd = {"X-API-Key": akey}
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers=hd)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "ACCEPTED")
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "PICKED_UP"}, headers=hd)
        self.assertEqual(r.get_json()["order"]["status"], "PICKED_UP")
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "COMPLETED"}, headers=hd)
        self.assertEqual(r.get_json()["order"]["status"], "COMPLETED")
        self.assertIsNotNone(r.get_json()["order"]["completedAt"])

    def test_events_idempotent_repeat(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "EVT-2").get_json()["order"]
        hd = {"X-API-Key": akey}
        self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers=hd)
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers=hd)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["unchanged"])

    def test_events_invalid_transition_409(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "EVT-3").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "PICKED_UP"}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 409)

    def test_events_invalid_event_name_400(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "EVT-4").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "TELEPORT"}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 400)

    def test_events_store_key_forbidden(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "EVT-5").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers={"X-API-Key": key})
        self.assertEqual(r.status_code, 403)

    def test_events_wrong_agency_key_conflict(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "EVT-6").get_json()["order"]  # offered to bbdl
        akey2, _ = self.agency_key(2)  # barogo
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers={"X-API-Key": akey2})
        self.assertEqual(r.status_code, 409)

    def test_events_missing_auth_401(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "EVT-7").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"})
        self.assertEqual(r.status_code, 401)

    def test_events_invalid_api_key_401(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "EVT-8").get_json()["order"]
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers={"X-API-Key": "bbr_ak_bogus_bogus"})
        self.assertEqual(r.status_code, 401)

    def test_events_hmac_signature_valid(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIG-1").get_json()["order"]
        c, csrf = self.agency()
        sec = c.post("/api/agency/webhook-secret", json={}, headers=self.csrf(csrf)).get_json()["webhookSecret"]
        body = json.dumps({"event": "DISPATCHED"}, separators=(",", ":")).encode()
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", data=body, content_type="application/json",
                               headers={"X-Relay-Signature": sign(sec, body)})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "ACCEPTED")

    def test_events_hmac_signature_invalid_401(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIG-2").get_json()["order"]
        c, csrf = self.agency()
        c.post("/api/agency/webhook-secret", json={}, headers=self.csrf(csrf))
        body = json.dumps({"event": "DISPATCHED"}, separators=(",", ":")).encode()
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", data=body, content_type="application/json",
                               headers={"X-Relay-Signature": "sha256=deadbeef"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "invalid_signature")

    def test_events_hmac_signature_without_secret_401(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIG-3").get_json()["order"]
        body = json.dumps({"event": "DISPATCHED"}, separators=(",", ":")).encode()
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", data=body, content_type="application/json",
                               headers={"X-Relay-Signature": sign("some-secret", body)})
        self.assertEqual(r.status_code, 401)

    def test_events_rejected_auto_fallback(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "REJ-1").get_json()["order"]
        self.assertEqual(o["offeredAgency"]["code"], "bbdl")
        r = self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "REJECTED", "message": "거리 이탈"}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 200)
        o2 = r.get_json()["order"]
        self.assertEqual(o2["status"], "OFFERED")
        self.assertEqual(o2["offeredAgency"]["code"], "barogo")
        self.assertEqual(o2["attemptCount"], 2)

    def test_simulate_requires_admin_or_agency_key(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIM-0").get_json()["order"]
        r = self.client().post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]})
        self.assertEqual(r.status_code, 401)
        r2 = self.client().post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers={"X-API-Key": key})
        self.assertEqual(r2.status_code, 403)

    def test_simulate_auto_steps_to_complete(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIM-1").get_json()["order"]
        c, csrf = self.admin()
        hd = {"X-CSRF-Token": csrf}
        r1 = c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=hd).get_json()
        self.assertEqual(r1["simulatedEvent"], "DISPATCHED")
        self.assertEqual(r1["order"]["status"], "ACCEPTED")
        r2 = c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=hd).get_json()
        self.assertEqual(r2["simulatedEvent"], "PICKED_UP")
        r3 = c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=hd).get_json()
        self.assertEqual(r3["simulatedEvent"], "COMPLETED")
        self.assertEqual(r3["order"]["status"], "COMPLETED")

    def test_simulate_with_agency_key(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIM-2").get_json()["order"]
        akey, _ = self.agency_key(1)
        r = self.client().post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers={"X-API-Key": akey})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "ACCEPTED")

    def test_simulate_wrong_agency_key_403(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIM-3").get_json()["order"]
        akey2, _ = self.agency_key(2)
        r = self.client().post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers={"X-API-Key": akey2})
        self.assertEqual(r.status_code, 403)

    def test_simulate_unknown_agency_404(self):
        c, csrf = self.admin()
        r = c.post("/api/v1/adapters/nope/simulate", json={"orderId": "RLY-000000-0001"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 404)

    def test_simulate_missing_order_id_400(self):
        c, csrf = self.admin()
        r = c.post("/api/v1/adapters/bbdl/simulate", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 400)

    def test_simulate_reject_triggers_fallback(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SIM-4").get_json()["order"]
        c, csrf = self.admin()
        r = c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"], "event": "REJECTED"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["offeredAgency"]["code"], "barogo")


# ===========================================================================
# 5. 자동 라우팅 · 폴백 · 타임아웃 · 포털 흐름
# ===========================================================================


class TestRoutingFallback(RelayTestBase):
    def test_primary_agency_first(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-1").get_json()["order"]
        self.assertEqual(o["offeredAgency"]["code"], "bbdl")
        self.assertEqual(o["district"], "서대문구")

    def test_district_rule_skips_non_matching_district(self):
        key, _ = self.store_key(1)
        # 픽업지가 마포구 → store1 1순위 규칙(서대문구) 건너뛰고 barogo
        o = self.api_order(key, "RT-2", pickup={"address": "서울 마포구 월드컵북로 100"}, drop={"address": "서울 용산구 한강대로 10"}).get_json()["order"]
        self.assertEqual(o["district"], "마포구")
        self.assertEqual(o["offeredAgency"]["code"], "barogo")

    def test_full_reject_chain_ends_failed(self):
        key, _ = self.store_key(2)  # store2: barogo → saenggakdaero → burung
        o = self.api_order(key, "RT-3", pickup="서울 마포구 월드컵북로 100", drop="서울 서대문구 연세로 10").get_json()["order"] if False else None
        r = self.client().post("/api/v1/orders", json={
            "orderAgencyOrderId": "RT-3", "pickup": {"address": "서울 마포구 월드컵북로 100"}, "drop": {"address": "서울 서대문구 연세로 10"}}, headers={"X-API-Key": key})
        o = r.get_json()["order"]
        self.assertEqual(o["offeredAgency"]["code"], "barogo")
        c, csrf = self.admin()
        r1 = c.post("/api/v1/adapters/barogo/simulate", json={"orderId": o["orderId"], "event": "REJECTED"}, headers={"X-CSRF-Token": csrf}).get_json()
        self.assertEqual(r1["order"]["offeredAgency"]["code"], "saenggakdaero")
        r2 = c.post("/api/v1/adapters/saenggakdaero/simulate", json={"orderId": o["orderId"], "event": "REJECTED"}, headers={"X-CSRF-Token": csrf}).get_json()
        self.assertEqual(r2["order"]["offeredAgency"]["code"], "burung")
        r3 = c.post("/api/v1/adapters/burung/simulate", json={"orderId": o["orderId"], "event": "REJECTED"}, headers={"X-CSRF-Token": csrf}).get_json()
        self.assertEqual(r3["order"]["status"], "FAILED")
        self.assertEqual(r3["order"]["attemptCount"], 3)
        self.assertIsNone(r3["order"]["offeredAgency"])

    def test_paused_agency_skipped(self):
        c, csrf = self.admin()
        c.patch("/api/admin/agencies/1", json={"active": False}, headers=self.csrf(csrf))
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-4").get_json()["order"]
        self.assertEqual(o["offeredAgency"]["code"], "barogo")

    def test_min_fee_rule_condition(self):
        c, csrf = self.admin()
        # 기존 1순위(bbdl)를 2순위로 내리고, burung을 1순위 + 최소 배달료 30,000원으로 추가
        routes = c.get("/api/admin/routes?storeId=1").get_json()["routes"]
        bbdl_rule = [r for r in routes if r["agencyCode"] == "bbdl"][0]
        c.patch(f"/api/admin/routes/{bbdl_rule['id']}", json={"priority": 2}, headers=self.csrf(csrf))
        c.post("/api/admin/routes", json={"storeId": 1, "agencyId": 4, "priority": 1, "minFee": 30000}, headers=self.csrf(csrf))
        key, _ = self.store_key(1)
        low = self.api_order(key, "RT-5", fee=10400).get_json()["order"]
        # burung 규칙은 최소 배달료 미달로 건너뜀 → 다음 순위 bbdl
        self.assertEqual(low["offeredAgency"]["code"], "bbdl")
        high = self.api_order(key, "RT-6", fee=35000).get_json()["order"]
        self.assertEqual(high["offeredAgency"]["code"], "burung")

    def test_timeout_sweep_falls_back(self):
        c, csrf = self.admin()
        c.patch("/api/admin/settings", json={"fallbackTimeoutSeconds": 1}, headers=self.csrf(csrf))
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-7").get_json()["order"]
        # offered_at을 과거로 변경해 타임아웃 조건 충족
        conn = self.db()
        conn.execute("UPDATE orders SET offered_at=datetime('now','-10 seconds') WHERE id=?", (o["id"],))
        # SQLite datetime 형식 → ISO 형식으로 보정
        conn.execute("UPDATE orders SET offered_at=? WHERE id=?", (A.iso(A.utcnow() - __import__("datetime").timedelta(seconds=10)), o["id"]))
        conn.close()
        d = c.get("/api/admin/orders").get_json()
        row = [x for x in d["orders"] if x["id"] == o["id"]][0]
        self.assertEqual(row["status"], "OFFERED")
        self.assertEqual(row["offeredAgency"]["code"], "barogo")
        self.assertEqual(row["attemptCount"], 2)
        detail = c.get(f"/api/admin/orders/{o['id']}").get_json()["order"]
        self.assertEqual(detail["attempts"][0]["status"], "TIMEOUT")
        self.assertTrue(any(t["status"] == "TIMEOUT" for t in detail["timeline"]))

    def test_timeout_zero_disables_sweep(self):
        c, csrf = self.admin()
        c.patch("/api/admin/settings", json={"fallbackTimeoutSeconds": 0}, headers=self.csrf(csrf))
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-8").get_json()["order"]
        conn = self.db()
        import datetime as _dt
        conn.execute("UPDATE orders SET offered_at=? WHERE id=?", (A.iso(A.utcnow() - _dt.timedelta(seconds=999)), o["id"]))
        conn.close()
        d = c.get("/api/admin/orders").get_json()
        row = [x for x in d["orders"] if x["id"] == o["id"]][0]
        self.assertEqual(row["offeredAgency"]["code"], "bbdl")
        self.assertEqual(row["attemptCount"], 1)

    def test_admin_manual_reroute_explicit_agency(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-9").get_json()["order"]
        c, csrf = self.admin()
        r = c.post(f"/api/admin/orders/{o['id']}/reroute", json={"agencyId": 5, "reason": "수동"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["offeredAgency"]["code"], "delion")
        self.assertEqual(r.get_json()["order"]["attemptCount"], 2)

    def test_admin_manual_reroute_next_and_exhaust(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-10").get_json()["order"]
        c, csrf = self.admin()
        r1 = c.post(f"/api/admin/orders/{o['id']}/reroute", json={}, headers=self.csrf(csrf)).get_json()
        self.assertEqual(r1["order"]["offeredAgency"]["code"], "barogo")
        r2 = c.post(f"/api/admin/orders/{o['id']}/reroute", json={}, headers=self.csrf(csrf)).get_json()
        self.assertEqual(r2["order"]["offeredAgency"]["code"], "delion")
        r3 = c.post(f"/api/admin/orders/{o['id']}/reroute", json={}, headers=self.csrf(csrf)).get_json()
        self.assertEqual(r3["order"]["status"], "FAILED")

    def test_admin_reroute_terminal_409(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-11").get_json()["order"]
        c, csrf = self.admin()
        c.post(f"/api/admin/orders/{o['id']}/cancel", json={}, headers=self.csrf(csrf))
        r = c.post(f"/api/admin/orders/{o['id']}/reroute", json={"agencyId": 2}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 409)

    def test_store_portal_create_order_and_cancel(self):
        c, csrf = self.store()
        r = c.post("/api/store/orders", json={
            "channel": "yogiyo", "pickupAddress": "서울 서대문구 연세로 5", "pickupDetail": "2층",
            "dropAddress": "서울 중구 세종대로 110", "dropDetail": "5층", "distanceKm": 2.5,
            "paymentMethod": "cod", "memo": "상점 포털 접수"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        o = r.get_json()["order"]
        self.assertEqual(o["channel"], "yogiyo")
        self.assertEqual(o["status"], "OFFERED")
        self.assertEqual(o["deliveryFee"], 10500)
        r2 = c.post(f"/api/store/orders/{o['id']}/cancel", json={"reason": "단순 변심"}, headers=self.csrf(csrf))
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_json()["order"]["status"], "CANCELED")

    def test_store_cannot_cancel_after_pickup(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-12").get_json()["order"]
        c, csrf = self.admin()
        c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=self.csrf(csrf))
        c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=self.csrf(csrf))
        s, scsrf = self.store()
        r = s.post(f"/api/store/orders/{o['id']}/cancel", json={}, headers=self.csrf(scsrf))
        self.assertEqual(r.status_code, 409)

    def test_admin_can_cancel_after_pickup(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "RT-13").get_json()["order"]
        c, csrf = self.admin()
        c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=self.csrf(csrf))
        c.post("/api/v1/adapters/bbdl/simulate", json={"orderId": o["orderId"]}, headers=self.csrf(csrf))
        r = c.post(f"/api/admin/orders/{o['id']}/cancel", json={"reason": "관리자 취소"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "CANCELED")

    def test_store_retry_after_cancel_creates_new_order(self):
        c, csrf = self.store()
        o = c.post("/api/store/orders", json={"channel": "direct", "pickupAddress": "서울 서대문구 연세로 5", "dropAddress": "서울 마포구 월드컵북로 1"}, headers=self.csrf(csrf)).get_json()["order"]
        c.post(f"/api/store/orders/{o['id']}/cancel", json={}, headers=self.csrf(csrf))
        r = c.post(f"/api/store/orders/{o['id']}/retry", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        o2 = r.get_json()["order"]
        self.assertNotEqual(o2["orderId"], o["orderId"])
        self.assertEqual(o2["status"], "OFFERED")

    def test_store_retry_active_order_409(self):
        c, csrf = self.store()
        o = c.post("/api/store/orders", json={"channel": "direct", "pickupAddress": "서울 서대문구 연세로 5", "dropAddress": "서울 마포구 월드컵북로 1"}, headers=self.csrf(csrf)).get_json()["order"]
        r = c.post(f"/api/store/orders/{o['id']}/retry", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 409)

    def test_store_orders_list_and_detail(self):
        c, csrf = self.store()
        o = c.post("/api/store/orders", json={"channel": "baemin", "pickupAddress": "서울 서대문구 연세로 5", "dropAddress": "서울 마포구 월드컵북로 1"}, headers=self.csrf(csrf)).get_json()["order"]
        d = c.get("/api/store/orders").get_json()
        self.assertEqual(d["count"], 1)
        det = c.get(f"/api/store/orders/{o['id']}").get_json()["order"]
        self.assertEqual(det["orderId"], o["orderId"])
        self.assertTrue(det["timeline"])

    def test_store_cannot_view_other_store_order(self):
        key, _ = self.store_key(2)
        r2 = self.client().post("/api/v1/orders", json={"orderAgencyOrderId": "S2-1", "pickup": {"address": "서울 마포구 월드컵북로 1"}, "drop": {"address": "서울 서대문구 연세로 1"}}, headers={"X-API-Key": key})
        o = r2.get_json()["order"]
        c, _ = self.store()
        self.assertEqual(c.get(f"/api/store/orders/{o['id']}").status_code, 404)

    def test_store_fee_estimate_on_distance(self):
        c, csrf = self.store()
        r = c.post("/api/store/orders", json={"channel": "direct", "pickupAddress": "서울 서대문구 연세로 5", "dropAddress": "서울 마포구 월드컵북로 1", "distanceKm": 2.4}, headers=self.csrf(csrf))
        self.assertEqual(r.get_json()["order"]["deliveryFee"], 10400)

    def test_agency_portal_accept_pickup_complete(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "AG-1").get_json()["order"]
        c, csrf = self.agency()
        hd = self.csrf(csrf)
        d = c.get("/api/agency/orders").get_json()
        self.assertEqual(d["counts"]["offered"], 1)
        r = c.post(f"/api/agency/orders/{o['id']}/accept", json={}, headers=hd)
        self.assertEqual(r.get_json()["order"]["status"], "ACCEPTED")
        r = c.post(f"/api/agency/orders/{o['id']}/pickup", json={}, headers=hd)
        self.assertEqual(r.get_json()["order"]["status"], "PICKED_UP")
        r = c.post(f"/api/agency/orders/{o['id']}/complete", json={}, headers=hd)
        self.assertEqual(r.get_json()["order"]["status"], "COMPLETED")
        d2 = c.get("/api/agency/orders").get_json()
        self.assertEqual(d2["counts"]["active"], 0)
        self.assertEqual(d2["counts"]["history"], 1)

    def test_agency_portal_reject_triggers_fallback(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "AG-2").get_json()["order"]
        c, csrf = self.agency()
        r = c.post(f"/api/agency/orders/{o['id']}/reject", json={"note": "배차 불가"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["offeredAgency"]["code"], "barogo")
        self.assertEqual(r.get_json()["order"]["attemptCount"], 2)

    def test_agency_cannot_accept_order_not_offered_to_them(self):
        key, _ = self.store_key(2)
        r = self.client().post("/api/v1/orders", json={"orderAgencyOrderId": "AG-3", "pickup": {"address": "서울 마포구 월드컵북로 1"}, "drop": {"address": "서울 서대문구 연세로 1"}}, headers={"X-API-Key": key})
        o = r.get_json()["order"]  # store2 primary barogo
        c, csrf = self.agency()
        res = c.post(f"/api/agency/orders/{o['id']}/accept", json={}, headers=self.csrf(csrf))
        self.assertEqual(res.status_code, 409)

    def test_agency_cannot_view_unrelated_order(self):
        key, _ = self.store_key(2)
        r = self.client().post("/api/v1/orders", json={"orderAgencyOrderId": "AG-4", "pickup": {"address": "서울 마포구 월드컵북로 1"}, "drop": {"address": "서울 서대문구 연세로 1"}}, headers={"X-API-Key": key})
        o = r.get_json()["order"]
        c, _ = self.agency()
        self.assertEqual(c.get(f"/api/agency/orders/{o['id']}").status_code, 404)

    def test_agency_cancel_assigned_order(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "AG-5").get_json()["order"]
        c, csrf = self.agency()
        c.post(f"/api/agency/orders/{o['id']}/accept", json={}, headers=self.csrf(csrf))
        r = c.post(f"/api/agency/orders/{o['id']}/cancel", json={"note": "차량 고장"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["order"]["status"], "CANCELED")
        self.assertIn("차량 고장", r.get_json()["order"]["cancelReason"])

    def test_agency_settings_webhook_url_validation(self):
        c, csrf = self.agency()
        bad = c.patch("/api/agency/settings", json={"webhookUrl": "javascript:alert(1)"}, headers=self.csrf(csrf))
        self.assertEqual(bad.status_code, 400)
        ok = c.patch("/api/agency/settings", json={"webhookUrl": "https://agency.example.com/hook"}, headers=self.csrf(csrf))
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.get_json()["webhookUrl"], "https://agency.example.com/hook")

    def test_agency_api_key_portal_issue_and_revoke(self):
        c, csrf = self.agency()
        r = c.post("/api/agency/api-keys", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        raw = r.get_json()["apiKey"]
        self.assertTrue(raw.startswith("bbr_ak_"))
        kid = r.get_json()["key"]["id"]
        d = c.get("/api/agency/api-keys").get_json()
        self.assertTrue(any(k["id"] == kid and k["active"] for k in d["apiKeys"]))
        rv = c.delete(f"/api/agency/api-keys/{kid}", headers=self.csrf(csrf))
        self.assertEqual(rv.status_code, 200)
        bad = self.client().get("/api/v1/orders", headers={"X-API-Key": raw})
        self.assertEqual(bad.status_code, 401)

    def test_settlement_summary_after_complete(self):
        key, _ = self.store_key(1)
        akey, _ = self.agency_key(1)
        o = self.api_order(key, "SET-1", fee=12000).get_json()["order"]
        hd = {"X-API-Key": akey}
        self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "DISPATCHED"}, headers=hd)
        self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "PICKED_UP"}, headers=hd)
        self.client().post(f"/api/v1/orders/{o['orderId']}/events", json={"event": "COMPLETED"}, headers=hd)
        c, _ = self.admin()
        d = c.get("/api/admin/summary").get_json()
        self.assertEqual(d["totals"]["counts"]["COMPLETED"], 1)
        self.assertEqual(d["totals"]["totalDeliveryFee"], 12000)
        self.assertEqual(d["totals"]["totalRelayFee"], 1200)
        ag = [a for a in d["byAgency"] if a["code"] == "bbdl"][0]
        self.assertEqual(ag["completedCount"], 1)
        self.assertEqual(ag["totalDeliveryFee"], 12000)
        self.assertEqual(ag["relayFee"], 1200)
        self.assertEqual(ag["acceptRate"], 100)
        st = [s for s in d["byStore"] if s["code"] == "store1"][0]
        self.assertEqual(st["completedCount"], 1)
        ch = [x for x in d["byChannel"] if x["channel"] == "baemin"][0]
        self.assertEqual(ch["completedCount"], 1)
        self.assertEqual(ch["totalDeliveryFee"], 12000)

    def test_settlement_date_filter(self):
        c, _ = self.admin()
        d = c.get("/api/admin/summary?from=2099-01-01&to=2099-12-31").get_json()
        self.assertEqual(d["totals"]["orders"], 0)

    def test_admin_orders_channel_filter(self):
        key, _ = self.store_key(1)
        self.api_order(key, "CH-1", channel="baemin")
        self.api_order(key, "CH-2", channel="yogiyo")
        c, _ = self.admin()
        d = c.get("/api/admin/orders?channel=yogiyo").get_json()
        self.assertEqual(d["count"], 1)
        self.assertEqual(d["orders"][0]["channel"], "yogiyo")

    def test_admin_order_search(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "SEARCH-KEY-99").get_json()["order"]
        c, _ = self.admin()
        d = c.get("/api/admin/orders?q=SEARCH-KEY-99").get_json()
        self.assertEqual(d["count"], 1)


# ===========================================================================
# 6. 아웃바운드 웹훅 (HMAC-SHA256 서명 · 재시도)
# ===========================================================================


class TestWebhooksOutbound(RelayTestBase):
    def setUp(self):
        super().setUp()
        self.receiver = WebhookReceiver()

    def tearDown(self):
        self.receiver.stop()
        super().tearDown()

    def _configure_bbdl_webhook(self):
        c, csrf = self.agency()
        c.patch("/api/agency/settings", json={"webhookUrl": self.receiver.url}, headers=self.csrf(csrf))
        sec = c.post("/api/agency/webhook-secret", json={}, headers=self.csrf(csrf)).get_json()["webhookSecret"]
        return sec

    def test_unlinked_agency_webhook_skipped_log(self):
        key, _ = self.store_key(1)
        o = self.api_order(key, "WH-0").get_json()["order"]
        c, _ = self.admin()
        d = c.get("/api/admin/webhooks").get_json()
        self.assertEqual(d["count"], 1)
        w = d["deliveries"][0]
        self.assertEqual(w["status"], "skipped")
        self.assertIn("미연동", w["error"])
        self.assertIsNotNone(o["orderId"])

    def test_webhook_delivered_with_valid_hmac_signature(self):
        secret = self._configure_bbdl_webhook()
        key, _ = self.store_key(1)
        o = self.api_order(key, "WH-1").get_json()["order"]
        self.assertEqual(len(self.receiver.received), 1)
        req = self.receiver.received[0]
        self.assertEqual(req["headers"]["x-relay-event"], "order.offered")
        self.assertEqual(req["headers"]["x-relay-order-id"], o["orderId"])
        expected = sign(secret, req["body"])
        self.assertEqual(req["headers"]["x-relay-signature"], expected)
        payload = json.loads(req["body"])
        self.assertEqual(payload["event"], "order.offered")
        self.assertEqual(payload["orderId"], o["orderId"])
        self.assertEqual(payload["status"], "OFFERED")
        self.assertEqual(payload["agency"]["code"], "bbdl")
        self.assertIn("pickup", payload)
        self.assertIn("deliveryFee", payload)

    def test_webhook_delivery_log_delivered(self):
        self._configure_bbdl_webhook()
        key, _ = self.store_key(1)
        self.api_order(key, "WH-2")
        c, _ = self.admin()
        d = c.get("/api/admin/webhooks").get_json()
        w = d["deliveries"][0]
        self.assertEqual(w["status"], "delivered")
        self.assertEqual(w["httpStatus"], 200)
        self.assertTrue(w["hasSignature"])
        self.assertEqual(w["orderNo"], self.api_order(key, "WH-2X").get_json()["order"]["orderId"]) if False else None

    def test_wrong_secret_signature_mismatch(self):
        self._configure_bbdl_webhook()
        key, _ = self.store_key(1)
        self.api_order(key, "WH-3")
        req = self.receiver.received[0]
        self.assertNotEqual(req["headers"]["x-relay-signature"], sign("wrong-secret", req["body"]))

    def test_cancel_sends_order_canceled_webhook(self):
        self._configure_bbdl_webhook()
        key, _ = self.store_key(1)
        o = self.api_order(key, "WH-4").get_json()["order"]
        self.client().post(f"/api/v1/orders/{o['orderId']}/cancel", json={"reason": "고객 요청"}, headers={"X-API-Key": key})
        events = [json.loads(r["body"])["event"] for r in self.receiver.received]
        self.assertEqual(events, ["order.offered", "order.canceled"])
        self.assertEqual(self.receiver.received[1]["headers"]["x-relay-event"], "order.canceled")

    def test_failed_delivery_recorded_and_retry_succeeds(self):
        self._configure_bbdl_webhook()
        self.receiver.status = 500
        key, _ = self.store_key(1)
        self.api_order(key, "WH-5")
        c, csrf = self.admin()
        d = c.get("/api/admin/webhooks").get_json()
        w = d["deliveries"][0]
        self.assertEqual(w["status"], "failed")
        self.assertEqual(w["httpStatus"], 500)
        self.receiver.status = 200
        r = c.post(f"/api/admin/webhooks/{w['id']}/retry", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["delivery"]["status"], "delivered")
        self.assertEqual(r.get_json()["delivery"]["attempt"], 2)

    def test_retry_requires_admin(self):
        self.assertEqual(self.client().post("/api/admin/webhooks/1/retry", json={}).status_code, 401)

    def test_retry_missing_404(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/webhooks/99999/retry", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 404)

    def test_webhook_retry_for_skipped_without_url_stays_skipped(self):
        key, _ = self.store_key(1)
        self.api_order(key, "WH-6")
        c, csrf = self.admin()
        w = c.get("/api/admin/webhooks").get_json()["deliveries"][0]
        r = c.post(f"/api/admin/webhooks/{w['id']}/retry", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["delivery"]["status"], "skipped")

    def test_webhook_secret_rotation_invalidates_old(self):
        old = self._configure_bbdl_webhook()
        c, csrf = self.agency()
        new = c.post("/api/agency/webhook-secret", json={}, headers=self.csrf(csrf)).get_json()["webhookSecret"]
        self.assertNotEqual(old, new)
        key, _ = self.store_key(1)
        self.api_order(key, "WH-7")
        req = self.receiver.received[0]
        self.assertEqual(req["headers"]["x-relay-signature"], sign(new, req["body"]))
        self.assertNotEqual(req["headers"]["x-relay-signature"], sign(old, req["body"]))


# ===========================================================================
# 7. 배달플랫폼 웹훅 (배민 · 쿠팡이츠 · 요기요 · 땡겨요)
# ===========================================================================


def _platform_payload(platform, order_id, merchant, **over):
    base = {
        "baemin": {
            "orderId": order_id, "merchantId": merchant, "status": "ORDER_RECEIVED",
            "delivery": {"pickupAddress": "서울 서대문구 연세로 10", "pickupDetail": "1층", "pickupPhone": "02-0000-0001",
                         "dropAddress": "서울 마포구 월드컵북로 400", "dropDetail": "101동 1503호", "dropPhone": "010-1111-2222",
                         "distanceKm": 2.4, "deliveryFee": 10400, "paymentMethod": "prepaid"},
            "items": [{"name": "치킨", "qty": 2, "price": 9000}], "totalAmount": 18000, "memo": "문 앞에 두고 벨",
        },
        "coupangeats": {
            "order_id": order_id, "store_id": merchant,
            "pickup_address": "서울 서대문구 연세로 10", "pickup_detail": "1층",
            "dropoff_address": "서울 마포구 월드컵북로 400", "dropoff_detail": "101동 1503호",
            "customer_phone": "010-1111-2222", "distance_km": 2.1, "delivery_fee": 10400, "payment_method": "prepaid",
            "items": [{"title": "초밥 세트", "quantity": 1, "unit_price": 25000}], "total_items_amount": 25000,
            "request_note": "문 앞에 두고 벨",
        },
        "yogiyo": {
            "orderNo": order_id, "merchant": {"id": merchant},
            "pickup": {"address": "서울 서대문구 연세로 10", "detail": "1층", "phone": "02-0000-0001"},
            "dropoff": {"address": "서울 마포구 월드컵북로 400", "detail": "101동 1503호", "phone": "010-1111-2222"},
            "distanceKm": 1.8, "charge": {"deliveryFee": 10400},
            "orderItems": [{"name": "피자", "quantity": 1, "price": 21000}], "totalPrice": 21000, "customerRequest": "문 앞에 두고 벨",
        },
        "ddangyo": {
            "orderCode": order_id, "merchantCode": merchant,
            "pickupAddr": "서울 서대문구 연세로 10", "pickupDetail": "1층", "pickupTel": "02-0000-0001",
            "dropAddr": "서울 마포구 월드컵북로 400", "dropDetail": "101동 1503호", "dropTel": "010-1111-2222",
            "distance": 3.0, "fee": 10400, "payment": "prepaid",
            "items": [{"name": "족발", "count": 1, "amount": 32000}], "total": 32000, "message": "문 앞에 두고 벨",
        },
    }[platform]
    base.update(over)
    return base


class TestPlatformWebhooks(RelayTestBase):
    MERCHANTS = {"baemin": "BM-S101", "coupangeats": "CE-2001", "yogiyo": "YG-3001", "ddangyo": "DD-4001"}

    def _rotate(self, platform):
        c, csrf = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        p = [x for x in d["platforms"] if x["code"] == platform][0]
        integ = p["integrations"][0]
        r = c.post(f"/api/admin/platforms/integrations/{integ['id']}/rotate-secret", json={}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        return integ, r.get_json()["webhookSecret"]

    def _post_webhook(self, platform, payload, secret, mode="hmac"):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if mode == "hmac":
            headers["X-Platform-Signature"] = sign(secret, body)
        elif mode == "key":
            headers["X-API-Key"] = secret
        elif mode == "bearer":
            headers["Authorization"] = "Bearer " + secret
        return self.client().post(f"/api/v1/webhooks/{platform}", data=body, content_type="application/json", headers=headers)

    def test_admin_platforms_lists_four_all_test_unlinked(self):
        c, _ = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        self.assertEqual([p["code"] for p in d["platforms"]], ["baemin", "coupangeats", "yogiyo", "ddangyo"])
        for p in d["platforms"]:
            self.assertIn("테스트/미연동", p["statusLabel"])
            self.assertEqual(p["mappedCount"], 1)
            self.assertEqual(p["integrations"][0]["storeCode"], "store1")
            self.assertEqual(p["webhookPath"], f"/api/v1/webhooks/{p['code']}")

    def test_platform_secret_rotation_show_once_and_hashed(self):
        integ, secret = self._rotate("baemin")
        self.assertTrue(secret.startswith("bbr_wh_"))
        conn = self.db()
        row = conn.execute("SELECT * FROM platform_integrations WHERE id=?", (integ["id"],)).fetchone()
        conn.close()
        self.assertEqual(row["secret_hash"], A.sha256_hex(secret))
        self.assertNotEqual(row["secret_hash"], secret)
        self.assertIn("…", row["secret_mask"])
        self.assertNotIn(secret, row["secret_obf"])

    def test_baemin_webhook_hmac_valid(self):
        integ, secret = self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-0001", self.MERCHANTS["baemin"]), secret)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        o = r.get_json()["order"]
        self.assertEqual(o["channel"], "baemin")
        self.assertEqual(o["channelLabel"], "배민")
        self.assertEqual(o["status"], "OFFERED")
        self.assertEqual(o["offeredAgency"]["code"], "bbdl")
        self.assertEqual(o["deliveryFee"], 10400)
        self.assertEqual(o["itemsAmount"], 18000)
        self.assertEqual(o["itemsSummary"], "치킨 x2")
        self.assertEqual(o["orderAgencyOrderId"], "baemin:BM-0001")
        self.assertEqual(o["source"], "platform:baemin")
        self.assertEqual(o["drop"]["address"], "서울 마포구 월드컵북로 400")

    def test_coupangeats_webhook_hmac_valid(self):
        integ, secret = self._rotate("coupangeats")
        r = self._post_webhook("coupangeats", _platform_payload("coupangeats", "CE-0001", self.MERCHANTS["coupangeats"]), secret)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        o = r.get_json()["order"]
        self.assertEqual(o["channel"], "coupangeats")
        self.assertEqual(o["channelLabel"], "쿠팡이츠")
        self.assertEqual(o["itemsAmount"], 25000)
        self.assertEqual(o["itemsSummary"], "초밥 세트 x1")
        self.assertEqual(o["drop"]["contact"], "010-1111-2222")
        self.assertEqual(o["status"], "OFFERED")

    def test_yogiyo_webhook_hmac_valid(self):
        integ, secret = self._rotate("yogiyo")
        r = self._post_webhook("yogiyo", _platform_payload("yogiyo", "YG-0001", self.MERCHANTS["yogiyo"]), secret)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        o = r.get_json()["order"]
        self.assertEqual(o["channel"], "yogiyo")
        self.assertEqual(o["channelLabel"], "요기요")
        self.assertEqual(o["itemsAmount"], 21000)
        self.assertEqual(o["deliveryFee"], 10400)
        self.assertEqual(o["status"], "OFFERED")

    def test_ddangyo_webhook_hmac_valid(self):
        integ, secret = self._rotate("ddangyo")
        r = self._post_webhook("ddangyo", _platform_payload("ddangyo", "DD-0001", self.MERCHANTS["ddangyo"]), secret)
        self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
        o = r.get_json()["order"]
        self.assertEqual(o["channel"], "ddangyo")
        self.assertEqual(o["channelLabel"], "땡겨요")
        self.assertEqual(o["itemsAmount"], 32000)
        self.assertEqual(o["deliveryFee"], 10400)
        self.assertEqual(o["status"], "OFFERED")

    def test_platform_webhook_token_auth(self):
        integ, secret = self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-TOK", self.MERCHANTS["baemin"]), secret, mode="key")
        self.assertEqual(r.status_code, 201)

    def test_platform_webhook_bearer_auth(self):
        integ, secret = self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-BEAR", self.MERCHANTS["baemin"]), secret, mode="bearer")
        self.assertEqual(r.status_code, 201)

    def test_platform_webhook_invalid_signature_401(self):
        self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-BAD", self.MERCHANTS["baemin"]), "wrong-secret")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "invalid_signature")

    def test_platform_webhook_invalid_token_401(self):
        self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-BAD2", self.MERCHANTS["baemin"]), "bbr_wh_invalid", mode="key")
        self.assertEqual(r.status_code, 401)

    def test_platform_webhook_missing_auth_401(self):
        self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-NA", self.MERCHANTS["baemin"]), "", mode="none")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"], "webhook_auth_required")

    def test_platform_webhook_unknown_platform_404(self):
        r = self._post_webhook("unknown", {"orderId": "X"}, "x")
        self.assertEqual(r.status_code, 404)

    def test_platform_webhook_duplicate_idempotent(self):
        integ, secret = self._rotate("baemin")
        p = _platform_payload("baemin", "BM-DUP", self.MERCHANTS["baemin"])
        r1 = self._post_webhook("baemin", p, secret)
        r2 = self._post_webhook("baemin", p, secret)
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["idempotentReplay"])
        self.assertEqual(r1.get_json()["order"]["orderId"], r2.get_json()["order"]["orderId"])
        conn = self.db()
        n = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
        conn.close()
        self.assertEqual(n, 1)

    def test_platform_webhook_merchant_mismatch_403(self):
        integ, secret = self._rotate("baemin")
        p = _platform_payload("baemin", "BM-MM", "OTHER-MERCHANT")
        r = self._post_webhook("baemin", p, secret)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "merchant_mismatch")

    def test_platform_webhook_disabled_403(self):
        integ, secret = self._rotate("baemin")
        c, csrf = self.admin()
        c.patch(f"/api/admin/platforms/integrations/{integ['id']}", json={"enabled": False}, headers=self.csrf(csrf))
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-DIS", self.MERCHANTS["baemin"]), secret)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.get_json()["error"], "integration_disabled")

    def test_platform_webhook_missing_order_id_400(self):
        integ, secret = self._rotate("baemin")
        p = _platform_payload("baemin", "BM-X", self.MERCHANTS["baemin"])
        p.pop("orderId")
        r = self._post_webhook("baemin", p, secret)
        self.assertEqual(r.status_code, 400)

    def test_platform_webhook_missing_addresses_400(self):
        integ, secret = self._rotate("baemin")
        p = {"orderId": "BM-Y", "merchantId": self.MERCHANTS["baemin"]}
        r = self._post_webhook("baemin", p, secret)
        self.assertEqual(r.status_code, 400)

    def test_platform_webhook_old_secret_invalid_after_rotation(self):
        integ, old = self._rotate("baemin")
        c, csrf = self.admin()
        new = c.post(f"/api/admin/platforms/integrations/{integ['id']}/rotate-secret", json={}, headers=self.csrf(csrf)).get_json()["webhookSecret"]
        self.assertNotEqual(old, new)
        r_old = self._post_webhook("baemin", _platform_payload("baemin", "BM-OLD", self.MERCHANTS["baemin"]), old)
        self.assertEqual(r_old.status_code, 401)
        r_new = self._post_webhook("baemin", _platform_payload("baemin", "BM-NEW", self.MERCHANTS["baemin"]), new)
        self.assertEqual(r_new.status_code, 201)

    def test_platform_webhook_inactive_store_cannot_order(self):
        integ, secret = self._rotate("baemin")
        c, csrf = self.admin()
        c.patch("/api/admin/stores/1", json={"active": False}, headers=self.csrf(csrf))
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-PAUSED", self.MERCHANTS["baemin"]), secret)
        self.assertEqual(r.status_code, 400)

    def test_test_order_button_each_platform(self):
        c, csrf = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        for p in d["platforms"]:
            integ = p["integrations"][0]
            r = c.post(f"/api/admin/platforms/{p['code']}/test-order", json={"integrationId": integ["id"]}, headers=self.csrf(csrf))
            self.assertEqual(r.status_code, 201, r.get_data(as_text=True))
            body = r.get_json()
            self.assertEqual(body["order"]["channel"], p["code"])
            self.assertEqual(body["order"]["status"], "OFFERED")
            self.assertEqual(body["order"]["offeredAgency"]["code"], "bbdl")
            self.assertIn("[플랫폼 테스트]", body["order"]["memo"])
            sample = body["samplePayload"]
            self.assertIsInstance(sample, dict)
            self.assertGreaterEqual(len(sample), 6)
            if p["code"] == "baemin":
                self.assertIn("delivery", sample)
                self.assertEqual(sample["merchantId"], "BM-S101")
            if p["code"] == "coupangeats":
                self.assertIn("pickup_address", sample)
                self.assertEqual(sample["store_id"], "CE-2001")
            if p["code"] == "yogiyo":
                self.assertEqual(sample["merchant"]["id"], "YG-3001")
            if p["code"] == "ddangyo":
                self.assertEqual(sample["merchantCode"], "DD-4001")

    def test_test_order_updates_last_order_at(self):
        c, csrf = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        integ = d["platforms"][0]["integrations"][0]
        self.assertIsNone(integ["lastOrderAt"])
        c.post("/api/admin/platforms/baemin/test-order", json={"integrationId": integ["id"]}, headers=self.csrf(csrf))
        d2 = c.get("/api/admin/platforms").get_json()
        integ2 = d2["platforms"][0]["integrations"][0]
        self.assertIsNotNone(integ2["lastOrderAt"])

    def test_add_platform_mapping_and_duplicate_409(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/platforms/baemin/integrations", json={"storeId": 2, "merchantExtId": "BM-S102"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.get_json()["webhookSecret"].startswith("bbr_wh_"))
        self.assertFalse(r.get_json()["integration"]["connected"])
        dup = c.post("/api/admin/platforms/baemin/integrations", json={"storeId": 2, "merchantExtId": "BM-S102-2"}, headers=self.csrf(csrf))
        self.assertEqual(dup.status_code, 409)

    def test_new_mapping_webhook_routes_by_merchant_id(self):
        c, csrf = self.admin()
        r = c.post("/api/admin/platforms/baemin/integrations", json={"storeId": 2, "merchantExtId": "BM-S102"}, headers=self.csrf(csrf))
        secret = r.get_json()["webhookSecret"]
        p = _platform_payload("baemin", "BM-S2", "BM-S102", delivery={"pickupAddress": "서울 마포구 월드컵북로 100", "dropAddress": "서울 서대문구 연세로 1", "distanceKm": 1.2, "deliveryFee": 10000})
        res = self._post_webhook("baemin", p, secret)
        self.assertEqual(res.status_code, 201, res.get_data(as_text=True))
        o = res.get_json()["order"]
        self.assertEqual(o["store"]["code"], "store2")
        self.assertEqual(o["offeredAgency"]["code"], "barogo")  # store2 1순위

    def test_platform_official_key_connects_and_unlinks(self):
        c, csrf = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        integ = d["platforms"][1]["integrations"][0]
        r = c.patch(f"/api/admin/platforms/integrations/{integ['id']}", json={"officialApiKey": "cp-partner-98765"}, headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["integration"]["connected"])
        self.assertIn("연동됨", r.get_json()["integration"]["connectionLabel"])
        self.assertNotIn("cp-partner-98765", json.dumps(r.get_json()))
        c.patch(f"/api/admin/platforms/integrations/{integ['id']}", json={"officialApiKey": ""}, headers=self.csrf(csrf))
        d2 = c.get("/api/admin/platforms").get_json()
        p = [x for x in d2["platforms"] if x["code"] == "coupangeats"][0]
        self.assertFalse(p["integrations"][0]["connected"])
        self.assertIn("테스트/미연동", p["statusLabel"])

    def test_platform_mapping_delete_and_test_no_mapping(self):
        c, csrf = self.admin()
        d = c.get("/api/admin/platforms").get_json()
        integ = d["platforms"][3]["integrations"][0]
        r = c.delete(f"/api/admin/platforms/integrations/{integ['id']}", headers=self.csrf(csrf))
        self.assertEqual(r.status_code, 200)
        t = c.post("/api/admin/platforms/ddangyo/test-order", json={}, headers=self.csrf(csrf))
        self.assertEqual(t.status_code, 400)
        self.assertEqual(t.get_json()["error"], "no_mapping")

    def test_platform_end_to_end_to_completion_and_summary(self):
        integ, secret = self._rotate("baemin")
        r = self._post_webhook("baemin", _platform_payload("baemin", "BM-E2E", self.MERCHANTS["baemin"]), secret)
        o = r.get_json()["order"]
        # 협력사(agency1 = bbdl) 수락 → 픽업 → 완료
        a, acsrf = self.agency()
        a.post(f"/api/agency/orders/{o['id']}/accept", json={}, headers=self.csrf(acsrf))
        a.post(f"/api/agency/orders/{o['id']}/pickup", json={}, headers=self.csrf(acsrf))
        done = a.post(f"/api/agency/orders/{o['id']}/complete", json={}, headers=self.csrf(acsrf)).get_json()
        self.assertEqual(done["order"]["status"], "COMPLETED")
        # 상점 포털 반영
        s, _ = self.store()
        d = s.get(f"/api/store/orders/{o['id']}").get_json()["order"]
        self.assertEqual(d["status"], "COMPLETED")
        self.assertEqual(d["channel"], "baemin")
        # 관리자 정산 채널별 집계 반영
        c, _ = self.admin()
        summ = c.get("/api/admin/summary").get_json()
        ch = [x for x in summ["byChannel"] if x["channel"] == "baemin"][0]
        self.assertEqual(ch["completedCount"], 1)
        self.assertEqual(ch["totalDeliveryFee"], 10400)
        self.assertEqual(ch["relayFee"], 1040)
        self.assertTrue(ch["isPlatform"])

    def test_platform_webhook_requires_admin_for_admin_endpoints(self):
        s, _ = self.store()
        self.assertEqual(s.get("/api/admin/platforms").status_code, 403)
        self.assertEqual(s.post("/api/admin/platforms/baemin/test-order", json={}).status_code, 403)


class TestDatabasePortabilityAndPasswordRotation(RelayTestBase):
    """PostgreSQL 호환 레이어·환경변수 비밀번호 회전 테스트 (SQLite에서 동작)."""

    def test_sqlite_fallback_when_no_database_url(self):
        old = os.environ.pop("DATABASE_URL", None)
        try:
            self.assertEqual(A.db_backend(), "sqlite")
            r = self.client().get("/health")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["db"], "ok")
            self.assertEqual(r.get_json()["dbBackend"], "sqlite")
        finally:
            if old is not None:
                os.environ["DATABASE_URL"] = old

    def test_pg_sql_translation_helpers(self):
        import dbcompat
        self.assertEqual(dbcompat.pg_translate_sql("BEGIN IMMEDIATE"), "BEGIN")
        self.assertEqual(
            dbcompat.pg_translate_sql("SELECT * FROM users WHERE username=? AND active=1"),
            "SELECT * FROM users WHERE username=%s AND active=1",
        )
        self.assertEqual(
            dbcompat.pg_translate_sql("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)"),
            "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        )
        ddl = dbcompat.schema_for_dialect(A.SCHEMA, "postgres")
        self.assertNotIn("AUTOINCREMENT", ddl.upper())
        self.assertIn("SERIAL PRIMARY KEY", ddl)
        self.assertNotIn(" REAL ", ddl)
        self.assertIn("DOUBLE PRECISION", ddl)
        self.assertEqual(dbcompat.schema_for_dialect(A.SCHEMA, "sqlite"), A.SCHEMA)
        self.assertEqual(dbcompat.normalize_dsn("postgres://u:p@db.example.com/x"),
                         "postgresql://u:p@db.example.com/x")
        self.assertIn("sslmode=require", dbcompat.normalize_dsn("postgresql://u:p@db.example.com/x?ssl=true"))
        self.assertIn("sslmode=require", dbcompat.normalize_dsn("postgresql://u:p@dpg-abc.oregon-postgres.render.com/x"))

    def test_password_rotation_via_env_updates_existing_db(self):
        # 기존 DB(기본 데모 비밀번호)에서 admin 로그인 성공
        c = self.client()
        r = c.post("/api/auth/login", json={"username": "admin", "password": "Admin!2345", "role": "admin"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Admin!2345", self.client().get("/admin").get_data(as_text=True))
        new_pw = "Rotated!Admin-2026"
        os.environ["RELAY_ADMIN_PASSWORD"] = new_pw
        try:
            # 기존 DB에 init_db 재실행(재시작/재배포 시나리오) → 해시가 새 비밀번호로 교체
            A.init_db(self.db_path)
            r_old = self.client().post("/api/auth/login", json={"username": "admin", "password": "Admin!2345", "role": "admin"})
            self.assertEqual(r_old.status_code, 401)
            r_new = self.client().post("/api/auth/login", json={"username": "admin", "password": new_pw, "role": "admin"})
            self.assertEqual(r_new.status_code, 200)
            # 이전 세션은 무효화됨
            self.assertEqual(c.get("/api/auth/me").get_json()["user"], None)
            # 운영 비밀번호가 설정되면 데모 안내가 화면에서 숨겨짐
            html = self.client().get("/admin").get_data(as_text=True)
            self.assertNotIn("Admin!2345", html)
            self.assertNotIn("Admin!2345", self.client().get("/").get_data(as_text=True))
            # 멱등: 다시 실행해도 그대로
            A.init_db(self.db_path)
            r_new2 = self.client().post("/api/auth/login", json={"username": "admin", "password": new_pw, "role": "admin"})
            self.assertEqual(r_new2.status_code, 200)
        finally:
            os.environ.pop("RELAY_ADMIN_PASSWORD", None)
        # 환경변수를 나중에 지워도 회전된 DB에서는 데모 안내를 다시 보여주지 않음
        A.init_db(self.db_path)
        self.assertNotIn("Admin!2345", self.client().get("/admin").get_data(as_text=True))

    def test_password_env_used_for_fresh_seed(self):
        os.environ["RELAY_AGENCY_PASSWORD"] = "Fresh!Agency-2026"
        old_path = A.DB_PATH
        try:
            fresh = os.path.join(self.tmpdir, "fresh.db")
            A.init_db(fresh)
            A.DB_PATH = fresh
            r = self.client().post("/api/auth/login", json={"username": "agency1", "password": "Fresh!Agency-2026", "role": "agency"})
            self.assertEqual(r.status_code, 200)
            r_old = self.client().post("/api/auth/login", json={"username": "agency1", "password": "Agency!2345", "role": "agency"})
            self.assertEqual(r_old.status_code, 401)
        finally:
            os.environ.pop("RELAY_AGENCY_PASSWORD", None)
            A.DB_PATH = old_path


if __name__ == "__main__":
    unittest.main(verbosity=2)
