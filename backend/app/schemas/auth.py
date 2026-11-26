"""Authentication schemas."""
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class UserPublic(BaseModel):
    id: str
    username: str
    role: str
    is_active: bool = True
    created_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserPublic


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=1, max_length=256)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(..., min_length=1, max_length=256)
    role: str = Field("viewer", pattern=r"^(viewer|editor|admin)$")


class UpdateUserRequest(BaseModel):
    role: Optional[str] = Field(None, pattern=r"^(viewer|editor|admin)$")
    is_active: Optional[bool] = None
    password: Optional[str] = Field(None, min_length=1, max_length=256)


class UserListResponse(BaseModel):
    users: List[UserPublic]
