from typing import List, Sequence, Union

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.exceptions import AuthenticationError, ForbiddenError
from src.core.security import (
    decode_access_token,
    is_token_jti_revoked,
    verify_password_fingerprint,
)
from src.models.user import User, UserRole

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/auth/login"
)


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Validate Bearer JWT token and retrieve the authenticated user from the database."""
    payload = decode_access_token(token)
    if is_token_jti_revoked(payload.get("jti")):
        raise AuthenticationError("Authentication token has been revoked.")

    username: str = payload.get("sub")
    if not username:
        raise AuthenticationError("Could not validate credentials: sub claim missing.")

    stmt = select(User).where(User.username == username)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()

    if user is None:
        raise AuthenticationError("User associated with this token does not exist.")

    if not user.is_active:
        raise ForbiddenError("User account is inactive. Please contact your administrator.")

    if not verify_password_fingerprint(payload.get("pfp"), user.hashed_password):
        raise AuthenticationError("Session invalidated after password change. Please sign in again.")

    return user


class RoleChecker:
    """Dependency for Role-Based Access Control (RBAC).

    Allows specification of authorized roles either as string names or UserRole enum instances.
    Example:
        @router.get("/protected", dependencies=[Depends(RoleChecker(["SUPER_ADMIN", "ADMIN"]))])
    """

    def __init__(self, allowed_roles: Sequence[Union[str, UserRole]]) -> None:
        self.allowed_roles = [
            role.value if isinstance(role, UserRole) else str(role)
            for role in allowed_roles
        ]

    async def __call__(self, current_user: User = Depends(get_current_user)) -> User:
        user_role_str = (
            current_user.role.value
            if isinstance(current_user.role, UserRole)
            else str(current_user.role)
        )
        if user_role_str not in self.allowed_roles:
            raise ForbiddenError(
                f"Access denied. User role '{user_role_str}' lacks sufficient permissions. "
                f"Required one of: {self.allowed_roles}"
            )
        return current_user


# Pre-configured role dependencies for convenience
require_super_admin = RoleChecker([UserRole.SUPER_ADMIN])
require_admin_or_super = RoleChecker([UserRole.SUPER_ADMIN, UserRole.ADMIN])
require_manager_or_above = RoleChecker([UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.MANAGER])
require_authenticated_user = RoleChecker([
    UserRole.SUPER_ADMIN,
    UserRole.ADMIN,
    UserRole.MANAGER,
    UserRole.USER,
])

