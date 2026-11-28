import hmac
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.core.auth import (
    LOGIN_CSRF_COOKIE,
    SESSION_COOKIE,
    LoginRateLimiter,
    create_session,
    csrf_token,
    read_session,
    token_hash,
    touch_session,
    valid_csrf,
    verify_password,
)
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.models.entities import AuthSession, AuthUser
from app.schemas.auth import LoginRequest, SessionStatus

router = APIRouter(prefix="/api/auth", tags=["auth"])
login_limiter = LoginRateLimiter()


def _secure(request: Request, settings: Settings) -> bool:
    return settings.auth_cookie_secure or request.url.scheme == "https"


@router.get("/session", response_model=SessionStatus)
def session_status(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    configured = db.get(AuthUser, 1) is not None
    token = request.cookies.get(SESSION_COOKIE)
    identity = read_session(db, token)
    if identity:
        max_age = touch_session(db, token, settings.auth_session_hours, settings.auth_session_max_days)
        if max_age is not None:
            response.set_cookie(
                SESSION_COOKIE, token, max_age=max_age, path="/",
                httponly=True, secure=_secure(request, settings), samesite="lax",
            )
        return SessionStatus(
            authenticated=True, configured=configured, username=identity.username, csrf_token=identity.csrf_token,
        )
    challenge = secrets.token_urlsafe(32)
    response.set_cookie(
        LOGIN_CSRF_COOKIE, challenge, max_age=900, path="/api/auth",
        httponly=True, secure=_secure(request, settings), samesite="lax",
    )
    if request.cookies.get(SESSION_COOKIE):
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=_secure(request, settings), samesite="lax")
    return SessionStatus(authenticated=False, configured=configured, csrf_token=csrf_token(challenge, "login"))


@router.post("/login", response_model=SessionStatus)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if not valid_csrf(request.cookies.get(LOGIN_CSRF_COOKIE), request.headers.get("X-CSRF-Token"), "login"):
        raise HTTPException(403, "安全校验失败，请刷新页面后重试")
    retry_after = login_limiter.retry_after(request.client.host if request.client else "unknown")
    if retry_after:
        raise HTTPException(429, "登录尝试过于频繁，请稍后重试", headers={"Retry-After": str(retry_after)})
    user = db.get(AuthUser, 1)
    if user is None:
        raise HTTPException(503, "尚未设置登录账号，请在本机运行 python scripts/setup_login.py")
    password_matches = verify_password(payload.password, user.password_hash)
    username = payload.username.strip()
    username_matches = username.isascii() and user.username.isascii() and hmac.compare_digest(username, user.username)
    if not password_matches or not username_matches:
        raise HTTPException(401, "用户名或密码错误")
    token = create_session(db, settings.auth_session_hours, settings.auth_session_max_days)
    max_age = min(settings.auth_session_hours * 3600, settings.auth_session_max_days * 86400)
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path="/",
        httponly=True, secure=_secure(request, settings), samesite="lax",
    )
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/api/auth", httponly=True, secure=_secure(request, settings), samesite="lax")
    return SessionStatus(authenticated=True, configured=True, username=user.username, csrf_token=csrf_token(token))


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    token = request.cookies.get(SESSION_COOKIE, "")
    db.query(AuthSession).filter(AuthSession.token_hash == token_hash(token)).delete(synchronize_session=False)
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=_secure(request, settings), samesite="lax")
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/api/auth", httponly=True, secure=_secure(request, settings), samesite="lax")
    return {"ok": True}
