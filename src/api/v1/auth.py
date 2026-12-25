from datetime import timedelta
import threading
import time
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_current_user, get_db, oauth2_scheme
from src.core.config import settings
from src.core.exceptions import AuthenticationError
from src.core.security import (
    compute_password_fingerprint,
    create_access_token,
    decode_access_token,
    revoke_token_jti,
    verify_password,
)
from src.models.user import User
from src.schemas.user_schema import TokenResponse, UserLogin, UserResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])

LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300
MAX_TRACKED_LOGIN_IPS = 2000

REFRESH_MAX_ATTEMPTS = 20
REFRESH_WINDOW_SECONDS = 300
MAX_TRACKED_REFRESH_KEYS = 2000

_login_attempts: Dict[str, List[float]] = {}
_login_lock = threading.Lock()
_refresh_attempts: Dict[str, List[float]] = {}
_refresh_lock = threading.Lock()


def _get_client_ip(request: Request) -> str:
    """Resolve client IP respecting TRUST_PROXY to prevent X-Forwarded-For spoofing."""
    if settings.TRUST_PROXY:
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _prune_login_attempts_locked(now: float) -> None:
    cutoff = now - LOGIN_WINDOW_SECONDS
    stale_keys = []
    for ip, timestamps in _login_attempts.items():
        fresh = [ts for ts in timestamps if ts > cutoff]
        if fresh:
            _login_attempts[ip] = fresh
        else:
            stale_keys.append(ip)
    for ip in stale_keys:
        _login_attempts.pop(ip, None)

    if len(_login_attempts) > MAX_TRACKED_LOGIN_IPS:
        # Drop oldest tracked IP buckets to keep memory bounded
        by_latest = sorted(_login_attempts.items(), key=lambda kv: max(kv[1]))
        excess = len(_login_attempts) - MAX_TRACKED_LOGIN_IPS
        for ip, _ in by_latest[:excess]:
            _login_attempts.pop(ip, None)


def _check_login_rate_limit(client_ip: str) -> None:
    now = time.monotonic()
    with _login_lock:
        _prune_login_attempts_locked(now)
        attempts = _login_attempts.get(client_ip, [])
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Quá nhiều lần đăng nhập thất bại. Vui lòng thử lại sau 5 phút.",
            )


def _record_failed_login(client_ip: str) -> None:
    now = time.monotonic()
    with _login_lock:
        _prune_login_attempts_locked(now)
        _login_attempts.setdefault(client_ip, []).append(now)


def _clear_login_attempts(client_ip: str) -> None:
    with _login_lock:
        _login_attempts.pop(client_ip, None)


def _check_and_record_refresh_rate_limit(rate_key: str) -> None:
    """Rate-limit sliding session refreshes to prevent abuse while supporting multi-tab wallboards."""
    now = time.monotonic()
    cutoff = now - REFRESH_WINDOW_SECONDS
    with _refresh_lock:
        stale_keys = []
        for k, timestamps in _refresh_attempts.items():
            fresh = [ts for ts in timestamps if ts > cutoff]
            if fresh:
                _refresh_attempts[k] = fresh
            else:
                stale_keys.append(k)
        for k in stale_keys:
            _refresh_attempts.pop(k, None)

        if len(_refresh_attempts) > MAX_TRACKED_REFRESH_KEYS:
            by_latest = sorted(_refresh_attempts.items(), key=lambda kv: max(kv[1]))
            excess = len(_refresh_attempts) - MAX_TRACKED_REFRESH_KEYS
            for k, _ in by_latest[:excess]:
                _refresh_attempts.pop(k, None)

        attempts = _refresh_attempts.get(rate_key, [])
        if len(attempts) >= REFRESH_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Quá nhiều yêu cầu gia hạn phiên. Vui lòng thử lại sau ít phút.",
            )
        attempts.append(now)
        _refresh_attempts[rate_key] = attempts


def _issue_user_token(user: User) -> TokenResponse:
    """Mint a signed JWT bound to the user's current role and password fingerprint."""
    expires_delta = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        subject=user.username,
        role=user.role.value,
        expires_delta=expires_delta,
        extra_claims={
            "user_id": user.id,
            "email": user.email,
            "pfp": compute_password_fingerprint(user.hashed_password),
        },
    )
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in_minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES,
        user=UserResponse.model_validate(user),
    )


@router.post("/login", response_model=TokenResponse, summary="User Authentication & JWT Issuance")
async def login(
    credentials: UserLogin,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Authenticate username and password to obtain a signed JWT Bearer access token."""
    client_ip = _get_client_ip(request)
    _check_login_rate_limit(client_ip)

    stmt = select(User).where(
        or_(
            User.username == credentials.username,
            User.email == credentials.username,
        )
    )
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if not user or not verify_password(credentials.password, user.hashed_password):
        _record_failed_login(client_ip)
        raise AuthenticationError("Invalid username or password.")

    if not user.is_active:
        _record_failed_login(client_ip)
        raise AuthenticationError("Your account is deactivated. Contact an administrator.")

    _clear_login_attempts(client_ip)
    return _issue_user_token(user)


@router.post("/refresh", response_model=TokenResponse, summary="Silent Sliding Session Token Refresh")
async def refresh_session(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> TokenResponse:
    """Issue a fresh short-lived JWT for an actively open, valid session (Wallboard 24/7 keep-alive).

    Security guarantees:
    - Requires a currently valid, unexpired, non-revoked JWT belonging to an active DB user.
    - Immediately fails if the account was deactivated, deleted, logged out, or password changed.
    - Refreshes RBAC role claims directly from the latest database record.
    """
    client_ip = _get_client_ip(request)
    _check_and_record_refresh_rate_limit(f"{current_user.id}:{client_ip}")
    return _issue_user_token(current_user)


@router.post("/logout", summary="Revoke Current Session Token")
async def logout_session(
    token: str = Depends(oauth2_scheme),
    current_user: User = Depends(get_current_user),
) -> Dict[str, str]:
    """Revoke the caller's current JWT immediately on the server."""
    payload = decode_access_token(token)
    revoke_token_jti(payload.get("jti"), payload.get("exp"))
    return {"status": "ok", "message": "Đã đăng xuất và thu hồi phiên làm việc."}


@router.get("/me", response_model=UserResponse, summary="Get Current Authenticated User")
async def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Retrieve details and permissions for the currently authenticated user session."""
    return UserResponse.model_validate(current_user)

