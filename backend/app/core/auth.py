from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import math
import re
import secrets
from threading import Lock
import time

from sqlalchemy.orm import Session

from app.models.entities import AuthSession, AuthUser

SESSION_COOKIE = "ledger_session"
LOGIN_CSRF_COOKIE = "ledger_login_csrf"
PASSWORD_ITERATIONS = 600_000
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_.@-]{3,64}")


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def hash_password(password: str) -> str:
    if not 8 <= len(password) <= 1024:
        raise ValueError("密码长度须为 8 至 1024 个字符")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    if not 1 <= len(password) <= 1024:
        return False
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$")
        rounds = int(iterations)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= rounds <= 2_000_000:
            return False
        if len(salt) != 16 or len(expected) != 32:
            return False
    except (TypeError, ValueError, AttributeError):
        return False
    try:
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    supplied = hashlib.pbkdf2_hmac("sha256", password_bytes, salt, rounds)
    return hmac.compare_digest(supplied, expected)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def csrf_token(token: str, purpose: str = "session") -> str:
    return hmac.new(token.encode("utf-8"), f"ledger-{purpose}-csrf".encode(), hashlib.sha256).hexdigest()


def valid_csrf(token: str | None, supplied: str | None, purpose: str = "session") -> bool:
    if not token or not TOKEN_PATTERN.fullmatch(token) or not supplied or not supplied.isascii():
        return False
    return hmac.compare_digest(csrf_token(token, purpose), supplied)


@dataclass(frozen=True)
class SessionIdentity:
    username: str
    csrf_token: str


def read_session(db: Session, token: str | None, now: datetime | None = None) -> SessionIdentity | None:
    if not token or not TOKEN_PATTERN.fullmatch(token):
        return None
    row = (
        db.query(AuthUser.username)
        .join(AuthSession, AuthSession.user_id == AuthUser.id)
        .filter(
            AuthUser.id == 1,
            AuthSession.token_hash == token_hash(token),
            AuthSession.expires_at > (now or utc_now()),
        )
        .first()
    )
    if row is None:
        return None
    return SessionIdentity(username=row.username, csrf_token=csrf_token(token))


def create_session(db: Session, hours: int) -> str:
    now = utc_now()
    db.query(AuthSession).filter(AuthSession.expires_at <= now).delete(synchronize_session=False)
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(
        token_hash=token_hash(token), user_id=1, created_at=now, expires_at=now + timedelta(hours=hours),
    ))
    db.commit()
    return token


def configure_login(db: Session, username: str, password: str) -> None:
    username = username.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("账号须为 3 至 64 个字母、数字或 . _ @ -")
    encoded = hash_password(password)
    user = db.query(AuthUser).filter(AuthUser.id == 1).with_for_update().first()
    if user is None:
        db.add(AuthUser(id=1, username=username, password_hash=encoded))
    else:
        user.username = username
        user.password_hash = encoded
    db.query(AuthSession).filter(AuthSession.user_id == 1).delete(synchronize_session=False)
    db.commit()


class LoginRateLimiter:
    def __init__(self, attempts: int = 5, window_seconds: int = 60, capacity: int = 1024):
        self.attempts = attempts
        self.window_seconds = window_seconds
        self.capacity = capacity
        self._entries: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = Lock()

    def retry_after(self, peer: str) -> int:
        now = time.monotonic()
        with self._lock:
            attempts = self._entries.pop(peer, deque())
            while attempts and attempts[0] <= now - self.window_seconds:
                attempts.popleft()
            self._entries[peer] = attempts
            while len(self._entries) > self.capacity:
                self._entries.popitem(last=False)
            if len(attempts) >= self.attempts:
                return max(1, math.ceil(attempts[0] + self.window_seconds - now))
            attempts.append(now)
            return 0
