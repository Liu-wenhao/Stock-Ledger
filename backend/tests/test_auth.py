from datetime import timedelta
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth, news
from app.core.auth import (
    LOGIN_CSRF_COOKIE,
    SESSION_COOKIE,
    LoginRateLimiter,
    configure_login,
    csrf_token,
    hash_password,
    token_hash,
    utc_now,
    valid_csrf,
    verify_password,
)
from app.core.auth_middleware import AuthenticationMiddleware
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.models.entities import AuthSession, AuthUser


class AuthenticationTest(unittest.TestCase):
    password = "synthetic-password-42"

    @classmethod
    def setUpClass(cls):
        cls.password_hash = hash_password(cls.password)

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        AuthUser.__table__.create(self.engine)
        AuthSession.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add(AuthUser(id=1, username="tester", password_hash=self.password_hash))
            db.commit()
        self.settings = Settings(_env_file=None, auth_cookie_secure=False, news_ingest_token="synthetic-news-token")

        def test_db():
            with self.sessions() as db:
                yield db

        self.api = FastAPI()
        self.api.add_middleware(
            AuthenticationMiddleware,
            session_factory=self.sessions,
            settings_provider=lambda: self.settings,
        )
        self.api.add_middleware(
            CORSMiddleware,
            allow_origins=self.settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        self.api.include_router(auth.router)
        self.api.include_router(news.router)
        self.api.dependency_overrides[get_db] = test_db
        self.api.dependency_overrides[get_settings] = lambda: self.settings
        self.reads = 0
        self.writes = 0

        @self.api.get("/api/portfolio/summary")
        @self.api.get("/api/trades/export")
        def private_read():
            self.reads += 1
            return {"synthetic_amount": 25000}

        @self.api.post("/api/trades")
        @self.api.put("/api/holdings/stop")
        @self.api.delete("/api/trades/1")
        def private_write():
            self.writes += 1
            return {"ok": True}

        @self.api.get("/api/health")
        def health():
            return {"status": "ok"}

        self.rate_patch = patch.object(auth, "login_limiter", LoginRateLimiter())
        self.news_patch = patch.object(news, "settings", self.settings)
        self.rate_patch.start()
        self.news_patch.start()
        self.client = TestClient(self.api)

    def tearDown(self):
        self.client.close()
        self.rate_patch.stop()
        self.news_patch.stop()
        self.engine.dispose()

    def login(self, username="tester", password=None, **kwargs):
        status = self.client.get("/api/auth/session").json()
        return self.client.post(
            "/api/auth/login",
            json={"username": username, "password": password or self.password},
            headers={"X-CSRF-Token": status["csrf_token"], **kwargs},
        )

    def test_anonymous_reads_exports_docs_and_unknown_paths_are_blocked(self):
        for path in ("/api/portfolio/summary", "/api/trades/export", "/docs", "/redoc", "/openapi.json", "/api/auth/other"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("synthetic_amount", response.text)
        self.assertEqual(self.reads, 0)

    def test_anonymous_writes_are_blocked_before_route_execution(self):
        for method, path in (("POST", "/api/trades"), ("PUT", "/api/holdings/stop"), ("DELETE", "/api/trades/1")):
            self.assertEqual(self.client.request(method, path).status_code, 401)
        self.assertEqual(self.writes, 0)

    def test_status_is_public_without_leaking_identity_or_amounts(self):
        response = self.client.get("/api/auth/session")
        payload = response.json()
        self.assertFalse(payload["authenticated"])
        self.assertTrue(payload["configured"])
        self.assertIsNone(payload["username"])
        self.assertEqual(len(payload["csrf_token"]), 64)
        self.assertNotIn("synthetic_amount", response.text)
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_missing_admin_fails_closed_and_offers_local_setup(self):
        with self.sessions() as db:
            db.query(AuthUser).delete()
            db.commit()
        self.assertFalse(self.client.get("/api/auth/session").json()["configured"])
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)
        response = self.login()
        self.assertEqual(response.status_code, 503)
        self.assertIn("setup_login.py", response.json()["detail"])

    def test_login_requires_the_cookie_bound_csrf_challenge(self):
        credentials = {"username": "tester", "password": self.password}
        self.assertEqual(self.client.post("/api/auth/login", json=credentials).status_code, 403)
        status = self.client.get("/api/auth/session").json()
        self.assertEqual(self.client.post("/api/auth/login", json=credentials).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/login", json=credentials, headers={"X-CSRF-Token": "wrong"}).status_code, 403)
        with TestClient(self.api) as other:
            response = other.post("/api/auth/login", json=credentials, headers={"X-CSRF-Token": status["csrf_token"]})
            self.assertEqual(response.status_code, 403)
        with self.sessions() as db:
            self.assertEqual(db.query(AuthSession).count(), 0)

    def test_invalid_login_errors_do_not_disclose_which_field_is_wrong(self):
        wrong_password = self.login(password="not-the-password")
        wrong_username = self.login(username="missing-user")
        self.assertEqual(wrong_password.status_code, 401)
        self.assertEqual(wrong_password.json(), wrong_username.json())
        status = self.client.get("/api/auth/session").json()
        invalid_unicode = self.client.post(
            "/api/auth/login",
            content=r'{"username":"\u4e2d\u6587","password":"synthetic-password-42"}',
            headers={"Content-Type": "application/json", "X-CSRF-Token": status["csrf_token"]},
        )
        self.assertEqual(invalid_unicode.status_code, 401)
        self.assertEqual(invalid_unicode.json(), wrong_password.json())
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)

    def test_successful_login_allows_reading_and_sets_private_cookie(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["authenticated"])
        self.assertEqual(response.json()["username"], "tester")
        session_header = next(value for value in response.headers.get_list("set-cookie") if value.startswith(SESSION_COOKIE + "="))
        self.assertIn("HttpOnly", session_header)
        self.assertIn("SameSite=lax", session_header)
        self.assertIn("Path=/", session_header)
        self.assertIn("Max-Age=172800", session_header)
        self.assertNotIn(LOGIN_CSRF_COOKIE, self.client.cookies)
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 200)
        self.assertEqual(self.client.get("/api/trades/export").status_code, 200)
        self.assertEqual(self.client.get("/openapi.json").status_code, 200)

    def test_database_stores_only_session_hash_and_expiry(self):
        self.login()
        raw_token = self.client.cookies.get(SESSION_COOKIE)
        with self.sessions() as db:
            stored = db.query(AuthSession).one()
            self.assertNotEqual(stored.token_hash, raw_token)
            self.assertEqual(stored.token_hash, token_hash(raw_token))
            self.assertEqual(stored.expires_at - stored.created_at, timedelta(hours=48))
            self.assertEqual(db.get(AuthUser, 1).password_hash, self.password_hash)

    def test_secure_cookie_can_be_required_for_https(self):
        self.settings.auth_cookie_secure = True
        response = self.client.get("/api/auth/session")
        self.assertIn("Secure", response.headers["set-cookie"])
        with TestClient(self.api, base_url="https://testserver") as secure_client:
            status = secure_client.get("/api/auth/session").json()
            login_response = secure_client.post("/api/auth/login", json={"username": "tester", "password": self.password}, headers={"X-CSRF-Token": status["csrf_token"]})
            session_header = next(value for value in login_response.headers.get_list("set-cookie") if value.startswith(SESSION_COOKIE + "="))
            self.assertIn("Secure", session_header)
            self.assertEqual(secure_client.get("/api/portfolio/summary").status_code, 200)

    def test_authenticated_writes_require_session_csrf(self):
        csrf = self.login().json()["csrf_token"]
        for method, path in (("POST", "/api/trades"), ("PUT", "/api/holdings/stop"), ("DELETE", "/api/trades/1")):
            with self.subTest(method=method):
                self.assertEqual(self.client.request(method, path).status_code, 403)
                self.assertEqual(self.client.request(method, path, headers={"X-CSRF-Token": "wrong"}).status_code, 403)
                self.assertEqual(self.client.request(method, path, headers={"X-CSRF-Token": csrf}).status_code, 200)
        self.assertEqual(self.writes, 3)

    def test_logout_is_not_a_get_and_rejects_missing_csrf(self):
        self.login()
        self.assertEqual(self.client.get("/api/auth/logout").status_code, 405)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 403)
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 200)

    def test_logout_revokes_session_even_if_old_cookie_is_replayed(self):
        csrf = self.login().json()["csrf_token"]
        raw_token = self.client.cookies.get(SESSION_COOKIE)
        response = self.client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)
        self.client.cookies.set(SESSION_COOKIE, raw_token)
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)
        with self.sessions() as db:
            self.assertEqual(db.query(AuthSession).count(), 0)

    def test_expired_session_cannot_read_or_write(self):
        csrf = self.login().json()["csrf_token"]
        with self.sessions() as db:
            db.query(AuthSession).update({AuthSession.expires_at: utc_now() - timedelta(seconds=1)})
            db.commit()
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)
        self.assertEqual(self.client.post("/api/trades", headers={"X-CSRF-Token": csrf}).status_code, 401)
        self.assertFalse(self.client.get("/api/auth/session").json()["authenticated"])
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)

    def test_authenticated_requests_extend_session_and_refresh_cookie(self):
        self.login()
        with self.sessions() as db:
            db.query(AuthSession).update({AuthSession.expires_at: utc_now() + timedelta(hours=1)})
            db.commit()
        response = self.client.get("/api/portfolio/summary")
        self.assertEqual(response.status_code, 200)
        session_headers = [v for v in response.headers.get_list("set-cookie") if v.startswith(SESSION_COOKIE + "=")]
        self.assertEqual(len(session_headers), 1)
        self.assertIn("HttpOnly", session_headers[0])
        self.assertIn("Max-Age=172800", session_headers[0])
        with self.sessions() as db:
            remaining = db.query(AuthSession).one().expires_at - utc_now()
            self.assertGreater(remaining, timedelta(hours=47, minutes=58))
        # Immediate follow-up is throttled (under 5 minutes elapsed) and skips rewriting the cookie.
        second = self.client.get("/api/portfolio/summary")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get_list("set-cookie"), [])

    def test_session_status_also_extends_active_session(self):
        self.login()
        with self.sessions() as db:
            db.query(AuthSession).update({AuthSession.expires_at: utc_now() + timedelta(hours=2)})
            db.commit()
        response = self.client.get("/api/auth/session")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["authenticated"])
        session_headers = [v for v in response.headers.get_list("set-cookie") if v.startswith(SESSION_COOKIE + "=")]
        self.assertEqual(len(session_headers), 1)
        self.assertIn("Max-Age=172800", session_headers[0])

    def test_sliding_extension_stops_at_max_session_days(self):
        self.login()
        now = utc_now()
        created = now - timedelta(days=13, hours=20)
        hard_limit = created + timedelta(days=14)
        with self.sessions() as db:
            db.query(AuthSession).update({
                AuthSession.created_at: created,
                AuthSession.expires_at: now + timedelta(hours=2),
            })
            db.commit()
        response = self.client.get("/api/portfolio/summary")
        self.assertEqual(response.status_code, 200)
        session_headers = [v for v in response.headers.get_list("set-cookie") if v.startswith(SESSION_COOKIE + "=")]
        self.assertEqual(len(session_headers), 1)
        self.assertNotIn("Max-Age=172800", session_headers[0])
        with self.sessions() as db:
            stored = db.query(AuthSession).one()
            self.assertLessEqual(abs((stored.expires_at - hard_limit).total_seconds()), 2)

        # Past the 14-day cap: no further extension, and once expired it rejects with 401.
        with self.sessions() as db:
            db.query(AuthSession).update({
                AuthSession.created_at: now - timedelta(days=14, hours=1),
                AuthSession.expires_at: now + timedelta(minutes=10),
            })
            db.commit()
        capped = self.client.get("/api/portfolio/summary")
        self.assertEqual(capped.status_code, 200)
        self.assertEqual(capped.headers.get_list("set-cookie"), [])
        with self.sessions() as db:
            db.query(AuthSession).update({AuthSession.expires_at: utc_now() - timedelta(seconds=1)})
            db.commit()
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)

    def test_password_reset_revokes_old_sessions_and_keeps_single_admin(self):
        self.login()
        with self.sessions() as db:
            configure_login(db, "new-admin", "new-synthetic-password-42")
            self.assertEqual(db.query(AuthUser).count(), 1)
            self.assertEqual(db.query(AuthSession).count(), 0)
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login(username="new-admin", password="new-synthetic-password-42").status_code, 200)

    def test_invalid_session_cookies_and_header_tokens_are_not_login(self):
        self.client.cookies.set(SESSION_COOKIE, "malformed")
        self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 401)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/portfolio/summary", headers={"Authorization": "Bearer arbitrary"}).status_code, 401)

    def test_news_ingest_retains_its_own_token_authentication(self):
        payload = {"items": [{"symbols": ["SYNTH"], "title": "Synthetic story", "source": "test", "published_at": "2026-11-20T12:00:00Z"}]}
        with patch.object(news, "ingest_news", return_value={"articles": 1, "rows": 1, "inserted": 1, "duplicates": 0}) as ingest:
            self.assertEqual(self.client.post("/api/news/ingest", json=payload).status_code, 401)
            self.assertEqual(self.client.post("/api/news/ingest", json=payload, headers={"X-News-Token": "wrong"}).status_code, 401)
            self.assertEqual(self.client.post("/api/news/ingest", json=payload, headers={"X-News-Token": self.settings.news_ingest_token}).status_code, 200)
            self.assertEqual(ingest.call_count, 1)
        self.assertEqual(self.client.get("/api/news/ingest").status_code, 401)
        self.assertEqual(self.client.post("/api/news/ingest/", json=payload, headers={"X-News-Token": self.settings.news_ingest_token}).status_code, 401)

    def test_browser_session_cannot_replace_news_token(self):
        csrf = self.login().json()["csrf_token"]
        self.assertEqual(self.client.post("/api/news/ingest", json={"items": []}, headers={"X-CSRF-Token": csrf}).status_code, 401)

    def test_vite_proxy_origin_and_lan_origin_work_with_csrf(self):
        response = self.login(Origin="http://localhost:9999")
        self.assertEqual(response.status_code, 200)
        csrf = response.json()["csrf_token"]
        self.assertEqual(self.client.post("/api/trades", headers={"X-CSRF-Token": csrf, "Origin": "http://192.168.1.20:9999"}).status_code, 200)

    def test_cors_preflight_does_not_execute_routes_or_allow_untrusted_origin(self):
        headers = {"Origin": "http://localhost:9999", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "X-CSRF-Token"}
        self.assertEqual(self.client.options("/api/trades", headers=headers).status_code, 200)
        headers["Origin"] = "https://untrusted.example"
        self.assertEqual(self.client.options("/api/auth/login", headers=headers).status_code, 400)
        self.assertEqual(self.writes, 0)

    def test_login_attempts_are_rate_limited(self):
        for unused in range(5):
            self.assertEqual(self.login(password="wrong-password").status_code, 401)
        response = self.login()
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers["retry-after"]), 0)

    def test_database_failure_never_grants_access(self):
        self.login()
        with patch.object(AuthenticationMiddleware, "_identity", side_effect=OperationalError("synthetic", {}, Exception("unavailable"))):
            self.assertEqual(self.client.get("/api/portfolio/summary").status_code, 503)
        self.assertEqual(self.reads, 0)

    def test_production_app_registers_authentication_globally(self):
        from app.main import app

        self.assertIn(AuthenticationMiddleware, [middleware.cls for middleware in app.user_middleware])
        for path in ("/api/auth/session", "/api/auth/login", "/api/auth/logout"):
            self.assertIn(path, [route.path for route in app.routes])


class PasswordAndRateLimitTest(unittest.TestCase):
    def test_eight_character_password_is_accepted(self):
        password = "test1234"
        self.assertTrue(verify_password(password, hash_password(password)))

    def test_password_hash_uses_random_salts_and_handles_unicode(self):
        password = "合成密码-包含中文字符-2026"
        first = hash_password(password)
        second = hash_password(password)
        self.assertNotEqual(first, second)
        self.assertNotIn(password, first)
        self.assertTrue(verify_password(password, first))
        self.assertFalse(verify_password("wrong-password", first))

    def test_bad_password_hashes_and_password_lengths_are_rejected(self):
        for encoded in ("", "broken", "pbkdf2_sha256$999999999$00$00", "other$600000$00$00"):
            self.assertFalse(verify_password("synthetic-password", encoded))
        for password in ("short", "x" * 7, "x" * 1025):
            with self.assertRaises(ValueError):
                hash_password(password)
        self.assertFalse(verify_password("\ud800", hash_password("synthetic-password-42")))

    def test_csrf_is_bound_to_the_token_and_purpose(self):
        token = "a" * 43
        challenge = csrf_token(token, "login")
        self.assertTrue(valid_csrf(token, challenge, "login"))
        self.assertFalse(valid_csrf(token, challenge))
        self.assertFalse(valid_csrf("b" * 43, challenge, "login"))
        self.assertFalse(valid_csrf(token, "中文", "login"))

    def test_limiter_expires_attempts_and_bounds_memory(self):
        limiter = LoginRateLimiter(attempts=2, window_seconds=60, capacity=3)
        with patch("app.core.auth.time.monotonic", return_value=100):
            self.assertEqual(limiter.retry_after("peer"), 0)
            self.assertEqual(limiter.retry_after("peer"), 0)
            self.assertEqual(limiter.retry_after("peer"), 60)
        with patch("app.core.auth.time.monotonic", return_value=161):
            self.assertEqual(limiter.retry_after("peer"), 0)
            for peer in ("one", "two", "three", "four"):
                limiter.retry_after(peer)
            self.assertEqual(len(limiter._entries), 3)


if __name__ == "__main__":
    unittest.main()
