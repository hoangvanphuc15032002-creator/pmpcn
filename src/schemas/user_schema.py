from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from src.core.time_utils import UTCDateTime
from src.models.user import UserRole


class UserBase(BaseModel):
    """Shared properties across user schemas."""
    username: str = Field(..., min_length=3, max_length=50, examples=["security_operator"])
    email: EmailStr = Field(..., examples=["operator@example.com"])
    role: UserRole = Field(default=UserRole.USER, examples=[UserRole.USER])
    is_active: bool = Field(default=True)


class UserCreate(UserBase):
    """Schema for registering or adding a new user."""
    password: str = Field(..., min_length=8, max_length=128, examples=["SecurePass123!"])


class UserUpdate(BaseModel):
    """Schema for updating an existing user account."""
    username: Optional[str] = Field(None, min_length=3, max_length=50)
    email: Optional[EmailStr] = None
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(None, min_length=8, max_length=128)


class UserResponse(UserBase):
    """Public user response schema without password hash."""
    id: int
    created_at: UTCDateTime
    updated_at: UTCDateTime

    model_config = ConfigDict(from_attributes=True)


class UserLogin(BaseModel):
    """Login request payload."""
    username: str = Field(..., examples=["superadmin"])
    password: str = Field(..., examples=["SuperAdmin@Secure2026!"])


class TokenResponse(BaseModel):
    """JWT Token response returned upon successful authentication."""
    access_token: str
    token_type: str = "bearer"
    expires_in_minutes: int
    user: UserResponse


class TokenPayload(BaseModel):
    """Internal JWT claims payload."""
    sub: str
    role: str
    iat: int
    exp: int
    iss: Optional[str] = None

