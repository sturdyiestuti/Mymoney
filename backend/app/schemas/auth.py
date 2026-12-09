"""Pydantic schemas for authentication and registration."""

import re
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator

USERNAME_REGEX = re.compile(r"^[a-zA-Z0-9_-]+$")
EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")


class RegisterRequest(BaseModel):
    """Payload for registering a new user account."""
    model_config = ConfigDict(str_strip_whitespace=True)

    username: str = Field(..., min_length=3, max_length=40, description="Unique username")
    email: str = Field(..., max_length=255, description="User email address")
    password: str = Field(..., min_length=8, max_length=128, description="User password")

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        if not USERNAME_REGEX.match(value):
            raise ValueError(
                "Username must contain only letters, numbers, underscores, and hyphens."
            )
        if value.isdigit():
            raise ValueError("Username cannot consist solely of numbers.")
        return value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        lowered = value.lower()
        if not EMAIL_REGEX.match(lowered) or ".." in lowered:
            raise ValueError("Please provide a valid email address.")
        return lowered

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return validate_password_strength(value)


class RegisterResponse(BaseModel):
    """Response returned upon successful account creation."""
    model_config = ConfigDict(from_attributes=True)

    message: str = "Registration successful. Please check your email for a verification code."
    user_id: uuid.UUID
    username: str
    email: str
    is_verified: bool = False


class VerifyEmailRequest(BaseModel):
    """Payload for verifying an account's email address."""
    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(..., max_length=255, description="User email address")
    code: str = Field(..., pattern=r"^\d{6}$", description="Six-digit verification code")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        lowered = value.lower()
        if not EMAIL_REGEX.match(lowered) or ".." in lowered:
            raise ValueError("Please provide a valid email address.")
        return lowered


class VerifyEmailResponse(BaseModel):
    """Response returned after successful email verification."""

    message: str = "Email verified successfully."


class LoginRequest(BaseModel):
    """Payload for username-or-email login."""

    username_or_email: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Username or email address",
    )
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("username_or_email")
    @classmethod
    def normalize_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("A username or email address is required.")
        return normalized


class UserSafeDetails(BaseModel):
    """Public account details safe for authenticated responses."""

    user_id: uuid.UUID
    username: str
    email: str
    is_verified: bool
    is_demo: bool = False


class LoginResponse(BaseModel):
    user: UserSafeDetails
    csrf_token: str


class CsrfTokenResponse(BaseModel):
    csrf_token: str


class ResendVerificationRequest(BaseModel):
    """Payload for requesting a new email verification code."""
    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(..., max_length=255, description="Email address to resend code to")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        lowered = value.lower()
        if not EMAIL_REGEX.match(lowered) or ".." in lowered:
            raise ValueError("Please provide a valid email address.")
        return lowered


class ResendVerificationResponse(BaseModel):
    """Response returned upon code resend request."""
    message: str = (
        "If an unverified account exists, a verification email may be sent. "
        "This response does not confirm delivery."
    )


class ForgotPasswordRequest(BaseModel):
    """Payload for requesting a password reset email."""
    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(..., max_length=255, description="Account email address")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        lowered = value.lower()
        if not EMAIL_REGEX.match(lowered) or ".." in lowered:
            raise ValueError("Please provide a valid email address.")
        return lowered


class ForgotPasswordResponse(BaseModel):
    """Generic response that does not confirm account existence or delivery."""

    message: str = (
        "If an account exists for that email, password reset instructions may be sent. "
        "This response does not confirm delivery."
    )


class ResetPasswordRequest(BaseModel):
    """Payload for consuming a reset token and setting a new password."""

    email: str = Field(..., max_length=255, description="Account email address")
    reset_code: str = Field(..., min_length=32, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        lowered = value.strip().lower()
        if not EMAIL_REGEX.match(lowered) or ".." in lowered:
            raise ValueError("Please provide a valid email address.")
        return lowered

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_password_strength(value)


class ResetPasswordResponse(BaseModel):
    """Response returned after a password reset."""

    message: str = "Password reset successfully. Please sign in again."


def validate_password_strength(value: str) -> str:
    """Apply the same password policy to registration and password resets."""
    if len(value) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(value) > 128:
        raise ValueError("Password must be at most 128 characters long.")
    if not any(c.isdigit() or not c.isalnum() for c in value):
        raise ValueError("Password must contain at least one number or special character.")
    if value.strip() != value or len(value.strip()) < 8:
        raise ValueError("Password cannot start or end with whitespace.")
    return value
