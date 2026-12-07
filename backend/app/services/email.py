"""Email service abstraction supporting Resend and mock testing."""

import asyncio
import json
import os
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Any


class EmailDeliveryError(RuntimeError):
    """Raised when email delivery fails."""


class EmailConfigurationError(EmailDeliveryError):
    """Raised when email credentials or settings are not configured."""


class BaseEmailService(ABC):
    """Abstract interface for application email dispatch."""

    @abstractmethod
    async def send_verification_email(self, to_email: str, username: str, code: str) -> None:
        """Send a 6-digit verification code to the user's email."""

    @abstractmethod
    async def send_password_reset_email(
        self,
        to_email: str,
        username: str,
        reset_code: str,
    ) -> None:
        """Send a short-lived password-reset token to the user's email."""


class ResendEmailService(BaseEmailService):
    """Production email service utilizing Resend's REST API."""

    RESEND_API_URL = "https://api.resend.com/emails"

    def __init__(
        self,
        api_key: str | None = None,
        from_email: str | None = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("RESEND_API_KEY")
        self._from_email = from_email or os.environ.get("RESEND_FROM_EMAIL", "MyMoney <noreply@mymoney.app>")

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._api_key.strip())

    async def send_verification_email(self, to_email: str, username: str, code: str) -> None:
        if not self.is_configured:
            raise EmailConfigurationError(
                "Email delivery service is not configured (missing RESEND_API_KEY)."
            )

        subject = "Verify your MyMoney account"
        text_body = (
            f"Hello {username},\n\n"
            f"Your verification code is: {code}\n\n"
            "This code will expire in 15 minutes. If you did not create a MyMoney account, please ignore this email.\n"
        )
        html_body = (
            f"<div style='font-family: sans-serif; max-width: 500px; margin: auto; padding: 20px;'>"
            f"<h2>Welcome to MyMoney, {username}!</h2>"
            f"<p>Please verify your email address by entering the following six-digit code:</p>"
            f"<div style='font-size: 28px; font-weight: bold; letter-spacing: 4px; padding: 12px; "
            f"background-color: #f3f4f6; border-radius: 6px; text-align: center; margin: 20px 0;'>"
            f"{code}"
            f"</div>"
            f"<p style='color: #6b7280; font-size: 14px;'>This code expires in 15 minutes. "
            f"If you did not request this account, please disregard this email.</p>"
            f"</div>"
        )

        payload = {
            "from": self._from_email,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
            "html": html_body,
        }

        await asyncio.to_thread(self._post_to_resend, payload)

    async def send_password_reset_email(
        self,
        to_email: str,
        username: str,
        reset_code: str,
    ) -> None:
        if not self.is_configured:
            raise EmailConfigurationError(
                "Email delivery service is not configured (missing RESEND_API_KEY)."
            )

        subject = "Reset your MyMoney password"
        text_body = (
            f"Hello {username},\n\n"
            f"Your password reset code is: {reset_code}\n\n"
            "This code expires in 15 minutes. If you did not request a password reset, "
            "please ignore this email.\n"
        )
        html_body = (
            "<div style='font-family: sans-serif; max-width: 500px; margin: auto; padding: 20px;'>"
            "<h2>Password reset</h2>"
            "<p>Use the following code to reset your MyMoney password:</p>"
            f"<div style='font-size: 20px; font-weight: bold; word-break: break-all;'>{reset_code}</div>"
            "<p>This code expires in 15 minutes. If you did not request a reset, disregard this email.</p>"
            "</div>"
        )
        payload = {
            "from": self._from_email,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
            "html": html_body,
        }
        await asyncio.to_thread(self._post_to_resend, payload)

    def _post_to_resend(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.RESEND_API_URL,
            data=data,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "MyMoney-Backend/1.0",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                if resp.status not in (200, 201):
                    raise EmailDeliveryError(
                        f"Resend service returned unexpected HTTP status: {resp.status}"
                    )
        except urllib.error.HTTPError as exc:
            # Never include request body or credentials in error description
            raise EmailDeliveryError(
                f"Resend HTTP delivery failure (status {exc.code})."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EmailDeliveryError(
                "Unable to connect to Resend email service."
            ) from exc


class MockEmailService(BaseEmailService):
    """In-memory mock email service for unit and integration testing."""

    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []

    async def send_verification_email(self, to_email: str, username: str, code: str) -> None:
        self.sent_messages.append({
            "to": to_email,
            "username": username,
            "code": code,
        })

    async def send_password_reset_email(
        self,
        to_email: str,
        username: str,
        reset_code: str,
    ) -> None:
        self.sent_messages.append({
            "to": to_email,
            "username": username,
            "reset_code": reset_code,
        })

    def clear(self) -> None:
        self.sent_messages.clear()


# Default singleton provider for dependency injection
_email_service_instance: BaseEmailService | None = None


def get_email_service() -> BaseEmailService:
    """Dependency provider returning the configured email service."""
    global _email_service_instance
    if _email_service_instance is None:
        _email_service_instance = ResendEmailService()
    return _email_service_instance


def set_email_service(service: BaseEmailService | None) -> None:
    """Override email service instance (useful for testing)."""
    global _email_service_instance
    _email_service_instance = service
