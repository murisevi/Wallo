import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.validation import STORABLE, reject_null


class UserCreate(BaseModel):
    email: EmailStr
    name: Annotated[str, Field(min_length=1, max_length=100), STORABLE]
    password: str = Field(min_length=1, max_length=256)


class UserLogin(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str
    currency: str
    created_at: datetime


_FullName = Annotated[str, Field(min_length=2, max_length=100), STORABLE]


class UserProfileUpdate(BaseModel):
    full_name: _FullName | None = None
    email: EmailStr | None = None
    currency: Literal["EUR", "USD", "GBP"] | None = None

    _no_null = field_validator("full_name", "email", "currency")(reject_null)


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    email: str
    full_name: str = Field(validation_alias="name")
    currency: str
    timezone: str = "Europe/Madrid"
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    # Saves the client a request for the profile right after logging in.
    user: UserResponse


class RegisterResponse(UserResponse):
    """The new user, already logged in."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105


class AuthStatusResponse(BaseModel):
    registration_open: bool


class BootstrapOwnerRequest(UserCreate):
    token: str = Field(min_length=16, max_length=256)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class EmailChangeStartRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_email: EmailStr


class EmailChangeStartResponse(BaseModel):
    status: Literal["pending_verification"] = "pending_verification"
    message: str


class EmailChangeConfirmRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class SessionResponse(BaseModel):
    id: uuid.UUID
    label: str | None = None
    created_at: datetime
    expires_at: datetime
    is_current: bool


class RevokeAllSessionsResponse(BaseModel):
    revoked_count: int
