import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    SecretStr,
    StringConstraints,
)

from app.core.security import MAX_PASSWORD_BYTES

MIN_PASSWORD_LENGTH = 10


def _normalize_email(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    return value


def _validate_new_password(value: SecretStr) -> SecretStr:
    raw = value.get_secret_value()
    if len(raw) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
        )
    if len(raw.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(
            f"Password must be at most {MAX_PASSWORD_BYTES} bytes."
        )
    if not raw.strip():
        raise ValueError("Password cannot be only whitespace.")
    return value


BusinessName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)
]

RegistrationEmail = Annotated[EmailStr, BeforeValidator(_normalize_email)]

LoginEmail = Annotated[
    str,
    BeforeValidator(_normalize_email),
    StringConstraints(min_length=3, max_length=320),
]

NewPassword = Annotated[SecretStr, AfterValidator(_validate_new_password)]

LoginPassword = Annotated[
    SecretStr, StringConstraints(min_length=1, max_length=256)
]


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_name: BusinessName
    email: RegistrationEmail
    password: NewPassword


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: LoginEmail
    password: LoginPassword


class MerchantPublic(BaseModel):
    """Only safe merchant fields may leave the API."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    business_name: str
    email: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    merchant: MerchantPublic