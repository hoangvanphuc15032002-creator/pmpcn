from datetime import timedelta
import threading
import time
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_current_user, get_db
from src.core.config import settings
from src.core.exceptions import AuthenticationError
from src.core.security import create_access_token, verify_password
from src.models.user import User
from src.schemas.user_schema import TokenResponse, UserLogin, UserResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])

LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300
MAX_TRACKED_LOGIN_IPS = 2000

_login_attempts: Dict[str, List[float]] = {}
_login_lock = threading.Lock()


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

    expires_delta = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(
        subject=user.username,
        role=user.role.value,
        expires_delta=expires_delta,
        extra_claims={"user_id": user.id, "email": user.email},
    )

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in_minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES,
        user=UserResponse.model_validate(user),
    )


@router.get("/me", response_model=UserResponse, summary="Get Current Authenticated User")
async def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Retrieve details and permissions for the currently authenticated user session."""
    return UserResponse.model_validate(current_user)

