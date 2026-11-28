import hmac

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.auth import SESSION_COOKIE, read_session, touch_session
from app.core.config import get_settings
from app.core.database import SessionLocal

PUBLIC_ENDPOINTS = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/news/ingest"),
}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _session_cookie_header(token: str, max_age: int, secure: bool) -> str:
    parts = [
        f"{SESSION_COOKIE}={token}",
        "HttpOnly",
        f"Max-Age={max_age}",
        "Path=/",
        "SameSite=lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


class AuthenticationMiddleware:
    def __init__(self, app, session_factory=SessionLocal, settings_provider=get_settings):
        self.app = app
        self.session_factory = session_factory
        self.settings_provider = settings_provider

    def _identity(self, token):
        with self.session_factory() as db:
            return read_session(db, token)

    def _touch(self, token, hours: int, max_days: int):
        with self.session_factory() as db:
            return touch_session(db, token, hours, max_days)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        refreshed_cookie: str | None = None

        async def no_cache_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                if refreshed_cookie:
                    headers.append("set-cookie", refreshed_cookie)
            await send(message)

        endpoint = (scope["method"], scope["path"])
        if endpoint in PUBLIC_ENDPOINTS or scope["method"] == "OPTIONS":
            await self.app(scope, receive, no_cache_send)
            return

        request = Request(scope)
        token = request.cookies.get(SESSION_COOKIE)
        try:
            identity = await run_in_threadpool(self._identity, token)
        except SQLAlchemyError:
            await JSONResponse({"detail": "登录服务暂不可用"}, status_code=503)(scope, receive, no_cache_send)
            return
        if identity is None:
            await JSONResponse({"detail": "请先登录"}, status_code=401)(scope, receive, no_cache_send)
            return
        if scope["method"] not in SAFE_METHODS:
            supplied = request.headers.get("X-CSRF-Token", "")
            if not supplied.isascii() or not hmac.compare_digest(identity.csrf_token, supplied):
                await JSONResponse({"detail": "安全校验失败，请刷新页面后重试"}, status_code=403)(scope, receive, no_cache_send)
                return
        if endpoint != ("POST", "/api/auth/logout"):
            settings = self.settings_provider()
            try:
                max_age = await run_in_threadpool(
                    self._touch, token, settings.auth_session_hours, settings.auth_session_max_days,
                )
            except SQLAlchemyError:
                max_age = None
            if max_age is not None:
                secure = settings.auth_cookie_secure or scope.get("scheme") == "https"
                refreshed_cookie = _session_cookie_header(token, max_age, secure)
        scope.setdefault("state", {})["auth"] = identity
        await self.app(scope, receive, no_cache_send)
