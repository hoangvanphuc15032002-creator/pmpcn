from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import require_super_admin
from src.core.database import get_db
from src.core.exceptions import ConflictError, EntityNotFoundError, ForbiddenError
from src.core.security import get_password_hash
from src.models.user import User, UserRole
from src.schemas.user_schema import UserCreate, UserResponse, UserUpdate

router = APIRouter(
    prefix="/users",
    tags=["User Management (Super Admin Only)"],
    dependencies=[Depends(require_super_admin)],
)


@router.get("", response_model=List[UserResponse], summary="List All System Users")
async def list_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    role: Optional[UserRole] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> List[UserResponse]:
    """Retrieve all user accounts with optional role filtering (Super Admin only)."""
    stmt = select(User)
    if role:
        stmt = stmt.where(User.role == role)
    stmt = stmt.offset(skip).limit(limit).order_by(User.id.asc())

    result = await db.execute(stmt)
    users = result.scalars().all()
    return [UserResponse.model_validate(u) for u in users]


@router.get("/paged", summary="List Paginated System Users")
async def list_users_paged(
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
    role: Optional[UserRole] = Query(None),
    search: Optional[str] = Query(None, description="Search by username or email"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Retrieve paginated user accounts with optional role and search filtering (Super Admin only)."""
    filters = []
    if role:
        filters.append(User.role == role)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        filters.append(or_(User.username.ilike(pattern), User.email.ilike(pattern)))

    count_stmt = select(func.count(User.id))
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = (await db.execute(count_stmt)).scalar() or 0

    total_pages = max(1, (total + page_size - 1) // page_size)
    current_page = min(max(1, page), total_pages)
    offset = (current_page - 1) * page_size

    stmt = select(User).order_by(User.id.asc()).offset(offset).limit(page_size)
    if filters:
        stmt = stmt.where(*filters)
    users = (await db.execute(stmt)).scalars().all()

    return {
        "total": total,
        "page": current_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": [UserResponse.model_validate(u) for u in users],
    }


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED, summary="Create New User")
async def create_user(
    user_in: UserCreate,
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Create a new user account with specified RBAC role (Super Admin only)."""
    # Check for duplicate username or email
    stmt = select(User).where(
        or_(User.username == user_in.username, User.email == user_in.email)
    )
    result = await db.execute(stmt)
    existing_user = result.scalar_one_or_none()
    if existing_user:
        if existing_user.username == user_in.username:
            raise ConflictError(f"Username '{user_in.username}' is already registered.")
        else:
            raise ConflictError(f"Email '{user_in.email}' is already registered.")

    hashed_pw = get_password_hash(user_in.password)
    user = User(
        username=user_in.username,
        email=user_in.email,
        hashed_password=hashed_pw,
        role=user_in.role,
        is_active=user_in.is_active,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)

    return UserResponse.model_validate(user)


@router.get("/{user_id}", response_model=UserResponse, summary="Get User By ID")
async def get_user(user_id: int, db: AsyncSession = Depends(get_db)) -> UserResponse:
    """Get single user account by identifier."""
    stmt = select(User).where(User.id == user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise EntityNotFoundError("User", user_id)
    return UserResponse.model_validate(user)


@router.put("/{user_id}", response_model=UserResponse, summary="Update User Account")
async def update_user(
    user_id: int,
    user_in: UserUpdate,
    current_admin: User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Update user properties (username, email, role, password, active state)."""
    if current_admin.id == user_id:
        if user_in.is_active is False:
            raise ForbiddenError("You cannot deactivate your own Super Admin account.")
        if user_in.role is not None and user_in.role != UserRole.SUPER_ADMIN:
            raise ForbiddenError("You cannot demote your own Super Admin role.")

    stmt = select(User).where(User.id == user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise EntityNotFoundError("User", user_id)

    if user_in.username is not None and user_in.username != user.username:
        dup_stmt = select(User).where(User.username == user_in.username)
        dup_res = await db.execute(dup_stmt)
        if dup_res.scalar_one_or_none():
            raise ConflictError(f"Username '{user_in.username}' is already taken.")
        user.username = user_in.username

    if user_in.email is not None and user_in.email != user.email:
        dup_stmt = select(User).where(User.email == user_in.email)
        dup_res = await db.execute(dup_stmt)
        if dup_res.scalar_one_or_none():
            raise ConflictError(f"Email '{user_in.email}' is already in use.")
        user.email = user_in.email

    if user_in.role is not None:
        user.role = user_in.role

    if user_in.is_active is not None:
        user.is_active = user_in.is_active

    if user_in.password:
        user.hashed_password = get_password_hash(user_in.password)

    await db.flush()
    await db.refresh(user)
    return UserResponse.model_validate(user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete User Account")
async def delete_user(
    user_id: int,
    current_admin: User = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete user account (Super Admin cannot delete own account)."""
    if current_admin.id == user_id:
        raise ForbiddenError("You cannot delete your own Super Admin account.")

    stmt = select(User).where(User.id == user_id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise EntityNotFoundError("User", user_id)

    await db.delete(user)

