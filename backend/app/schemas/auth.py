import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.security import normalize_email


class UserRegisterRequest(BaseModel):
    """Payload for registering a new control-plane user account."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_user_email(cls, value: object) -> object:
        if isinstance(value, str):
            return normalize_email(value)
        return value


class UserLoginRequest(BaseModel):
    """Payload for authenticating an existing control-plane user."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_user_email(cls, value: object) -> object:
        if isinstance(value, str):
            return normalize_email(value)
        return value


class UserResponse(BaseModel):
    """Public representation of an authenticated control-plane user."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AuthSessionResponse(BaseModel):
    """Authenticated control-plane session payload (never includes raw session token)."""

    user: UserResponse
    csrf_token: str
    session_expires_at: datetime


class LogoutResponse(BaseModel):
    """Confirmation payload returned after revoking the active session."""

    detail: str
