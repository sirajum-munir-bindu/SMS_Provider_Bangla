"""Authentication, password hashing (bcrypt), signed session cookies,
CSRF protection, and lightweight login rate limiting."""

from __future__ import annotations

from collections import defaultdict, deque
import hmac
import secrets
import time
from typing import Any

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Admin


# ---------------------------------------------------------------------------
# Password hashing (bcrypt directly — compatible with bcrypt 4.x & 5.x)
# ---------------------------------------------------------------------------

def hash_password(plain_password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    if not plain_password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            password_hash.encode("utf-8"),
        )
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Signed Session Cookies
# ---------------------------------------------------------------------------

def _get_serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    return URLSafeTimedSerializer(settings.SECRET_KEY, salt="bsms-admin-session-v1")


def create_session_token(admin_id: int, email: str, csrf_token: str | None = None) -> tuple[str, str]:
    csrf = csrf_token or secrets.token_urlsafe(32)
    payload = {"uid": admin_id, "email": email, "csrf": csrf}
    token = _get_serializer().dumps(payload)
    return token, csrf


def decode_session_token(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    settings = get_settings()
    try:
        data = _get_serializer().loads(token, max_age=settings.SESSION_MAX_AGE_SECONDS)
        if not isinstance(data, dict) or "uid" not in data:
            return None
        return data
    except (BadSignature, SignatureExpired):
        return None


def set_session_cookie(response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.IS_PRODUCTION,
        path="/",
    )


def clear_session_cookie(response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=settings.SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.IS_PRODUCTION,
    )


# ---------------------------------------------------------------------------
# Login Rate Limiter (per-IP sliding window; resets per serverless container)
# ---------------------------------------------------------------------------

_LOGIN_ATTEMPTS: dict[str, deque[float]] = defaultdict(deque)
_MAX_ATTEMPTS = 10
_WINDOW_SECONDS = 300


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def check_login_rate_limit(ip: str) -> bool:
    now = time.monotonic()
    bucket = _LOGIN_ATTEMPTS[ip]
    while bucket and now - bucket[0] > _WINDOW_SECONDS:
        bucket.popleft()
    return len(bucket) < _MAX_ATTEMPTS


def record_login_failure(ip: str) -> None:
    _LOGIN_ATTEMPTS[ip].append(time.monotonic())


def clear_login_failures(ip: str) -> None:
    _LOGIN_ATTEMPTS.pop(ip, None)


# ---------------------------------------------------------------------------
# Initial Admin Bootstrapping (Environment-driven, never hardcoded)
# ---------------------------------------------------------------------------

def ensure_initial_admin(db: Session) -> bool:
    """Create the initial admin account from ADMIN_EMAIL/ADMIN_PASSWORD if missing.
    Returns True if a new admin was created."""
    settings = get_settings()
    if not settings.ADMIN_EMAIL or not settings.ADMIN_PASSWORD:
        return False

    existing = db.query(Admin).filter(Admin.email == settings.ADMIN_EMAIL).first()
    if existing:
        return False

    admin = Admin(
        email=settings.ADMIN_EMAIL,
        full_name=settings.ADMIN_FULL_NAME,
        password_hash=hash_password(settings.ADMIN_PASSWORD),
    )
    db.add(admin)
    db.commit()
    return True


# ---------------------------------------------------------------------------
# FastAPI Dependencies
# ---------------------------------------------------------------------------

def get_session_data(request: Request) -> dict[str, Any] | None:
    settings = get_settings()
    token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    return decode_session_token(token)


def get_current_admin_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> Admin | None:
    data = get_session_data(request)
    if not data:
        return None
    admin = db.query(Admin).filter(Admin.id == int(data["uid"])).first()
    if not admin:
        return None
    request.state.csrf_token = data.get("csrf", "")
    request.state.admin = admin
    return admin


def require_admin_api(
    request: Request,
    db: Session = Depends(get_db),
) -> Admin:
    admin = get_current_admin_optional(request, db)
    if not admin:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in.",
        )
    return admin


def verify_csrf(request: Request, provided_token: str | None = None) -> None:
    """Verify CSRF token for authenticated state-changing requests."""
    session = get_session_data(request)
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    expected = session.get("csrf", "")
    candidate = provided_token or request.headers.get("x-csrf-token", "")
    if not expected or not candidate or not hmac.compare_digest(expected, candidate):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token. Refresh the page and try again.",
        )


def require_admin_with_csrf(
    request: Request,
    admin: Admin = Depends(require_admin_api),
) -> Admin:
    verify_csrf(request)
    return admin


def verify_cron_secret(request: Request) -> None:
    """Authenticate Vercel Cron or external scheduler via CRON_SECRET."""
    settings = get_settings()
    if not settings.CRON_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="CRON_SECRET is not configured on the server.",
        )
    auth_header = request.headers.get("authorization", "")
    bearer_token = ""
    if auth_header.lower().startswith("bearer "):
        bearer_token = auth_header[7:].strip()
    header_token = request.headers.get("x-cron-secret", "").strip()
    candidate = bearer_token or header_token
    if not candidate or not hmac.compare_digest(settings.CRON_SECRET, candidate):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized cron invocation.",
        )
