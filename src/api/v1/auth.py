from datetime import timedelta

from fastapi import APIRouter, Depends, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_current_user, get_db
from src.core.config import settings
from src.core.exceptions import AuthenticationError
from src.core.security import create_access_token, verify_password
from src.models.user import User
from src.schemas.user_schema import TokenResponse, UserLogin, UserResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=TokenResponse, summary="User Authentication & JWT Issuance")
async def login(credentials: UserLogin, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    """Authenticate username and password to obtain a signed JWT Bearer access token."""
    stmt = select(User).where(
        or_(
            User.username == credentials.username,
            User.email == credentials.username,
        )
    )
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if not user or not verify_password(credentials.password, user.hashed_password):
        raise AuthenticationError("Invalid username or password.")

    if not user.is_active:
        raise AuthenticationError("Your account is deactivated. Contact an administrator.")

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

