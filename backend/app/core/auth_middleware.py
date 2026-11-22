import hmac

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.auth import SESSION_COOKIE, read_session
from app.core.database import SessionLocal

PUBLIC_ENDPOINTS = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/session"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/news/ingest"),
}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class AuthenticationMiddleware:
    def __init__(self, app, session_factory=SessionLocal):
        self.app = app
        self.session_factory = session_factory

    def _identity(self, token):
        with self.session_factory() as db:
            return read_session(db, token)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def no_cache_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        endpoint = (scope["method"], scope["path"])
        if endpoint in PUBLIC_ENDPOINTS or scope["method"] == "OPTIONS":
            await self.app(scope, receive, no_cache_send)
            return

        request = Request(scope)
        try:
            identity = await run_in_threadpool(self._identity, request.cookies.get(SESSION_COOKIE))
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
        scope.setdefault("state", {})["auth"] = identity
        await self.app(scope, receive, no_cache_send)
