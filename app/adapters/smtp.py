"""Gmail SMTP delivery adapter with bounded exponential backoff."""

import logging
import smtplib
import time
from typing import Any, Callable, Dict, Optional, Tuple

from app.adapters.base import DeliveryResult, EmailDeliveryAdapter
from app.adapters.mime import build_message
from app.config import (
    SEND_MAX_RETRIES,
    SEND_RETRY_BASE_SECONDS,
    SMTP_HOST,
    SMTP_PORT,
    SMTP_TIMEOUT,
)

logger = logging.getLogger(__name__)

_TRANSIENT_ERRORS = (
    smtplib.SMTPServerDisconnected,
    smtplib.SMTPConnectError,
    smtplib.SMTPSenderRefused,
    TimeoutError,
    OSError,
)

_AUTH_HELP = (
    "Gmail authentication failed. Please verify:\n"
    "1. 2-Step Verification is enabled on your Google Account.\n"
    "2. You are using a 16-character 'App Password' (not your personal Gmail password).\n"
    "3. Generate a new App Password at: https://myaccount.google.com/apppasswords"
)


def _connect_help(host: str, port: int) -> str:
    """Explain a failed SMTP connection without blaming the user's password."""
    from app import config

    message = (
        f"This server could not reach Gmail's mail server ({host}:{port}), "
        "so your App Password was not checked. The host this app runs on "
        "blocks outgoing email connections."
    )
    oauth_ready = (
        config.GMAIL_OAUTH_ENABLED
        and config.GOOGLE_OAUTH_CLIENT_ID
        and config.GOOGLE_OAUTH_CLIENT_SECRET
        and config.TOKEN_ENCRYPTION_KEY
    )
    if oauth_ready:
        return message + " Use Connect Gmail instead: it sends without this connection."
    return message + " Sending with an App Password will not work here."


def clean_app_password(password: str) -> str:
    """Gmail app passwords may contain spaces; strip all whitespace."""
    return "".join((password or "").split())


class SmtpGmailAdapter(EmailDeliveryAdapter):
    name = "smtp"

    def __init__(
        self,
        sender_email: str,
        app_password: str,
        *,
        host: str = SMTP_HOST,
        port: int = SMTP_PORT,
        timeout: int = SMTP_TIMEOUT,
        max_retries: int = SEND_MAX_RETRIES,
        retry_base_seconds: float = SEND_RETRY_BASE_SECONDS,
        sleep: Callable[[float], Any] = time.sleep,
        smtp_factory: Optional[Callable[..., Any]] = None,
    ):
        self.sender_email = (sender_email or "").strip()
        self.app_password = clean_app_password(app_password)
        self.host = host
        self.port = port
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.retry_base_seconds = retry_base_seconds
        self._sleep = sleep
        self._smtp_factory = smtp_factory or smtplib.SMTP
        self._server: Optional[Any] = None

    def _connect(self) -> Any:
        server = self._smtp_factory(self.host, self.port, timeout=self.timeout)
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(self.sender_email, self.app_password)
        self._server = server
        return server

    def _ensure_connected(self) -> Any:
        if self._server is None:
            return self._connect()
        return self._server

    def send(
        self,
        recipient_email: str,
        subject: str,
        body: str,
        cv_bytes: bytes,
        cv_filename: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DeliveryResult:
        message = build_message(
            sender_email=self.sender_email,
            recipient_email=recipient_email,
            subject=subject,
            body=body,
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
            sender_name=str((metadata or {}).get("sender_name") or ""),
        )

        attempt = 0
        while True:
            attempt += 1
            try:
                server = self._ensure_connected()
                server.send_message(message)
                return DeliveryResult(success=True, status="sent", attempts=attempt)
            except smtplib.SMTPAuthenticationError as exc:
                logger.warning("SMTP auth failed for %s: %s", self.sender_email, exc)
                self.close()
                return DeliveryResult(
                    success=False,
                    status="failed",
                    message=_AUTH_HELP,
                    attempts=attempt,
                    retryable=False,
                )
            except _TRANSIENT_ERRORS as exc:
                logger.warning(
                    "Transient SMTP failure on attempt %s for %s: %s",
                    attempt,
                    recipient_email,
                    exc,
                )
                self.close()
                if attempt > self.max_retries:
                    return DeliveryResult(
                        success=False,
                        status="failed",
                        message=str(exc),
                        attempts=attempt,
                        retryable=True,
                    )
                self._sleep(self.retry_base_seconds * (2 ** (attempt - 1)))
            except (smtplib.SMTPRecipientsRefused, Exception) as exc:
                logger.error("Permanent SMTP failure for %s: %s", recipient_email, exc)
                self.close()
                return DeliveryResult(
                    success=False,
                    status="failed",
                    message=str(exc),
                    attempts=attempt,
                    retryable=False,
                )

    def verify(self) -> Tuple[bool, str]:
        sender = self.sender_email
        if not sender or "@" not in sender:
            return False, "Please enter a valid Gmail address."
        if not self.app_password or len(self.app_password) < 16:
            return False, (
                "Gmail App Passwords must be 16 characters long. "
                "Generate one at myaccount.google.com/apppasswords."
            )

        try:
            server = self._smtp_factory(self.host, self.port, timeout=self.timeout)
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(sender, self.app_password)
            server.quit()
            return True, "Login successful."
        except smtplib.SMTPAuthenticationError as exc:
            logger.warning("SMTP auth failed for %s: %s", sender, exc)
            return False, _AUTH_HELP
        except (smtplib.SMTPConnectError, TimeoutError, OSError) as exc:
            logger.error("SMTP connection error: %s", exc)
            return False, _connect_help(self.host, self.port)
        except Exception as exc:
            logger.error("Unexpected SMTP error: %s", exc)
            return False, f"Email verification failed: {exc}"

    def close(self) -> None:
        if self._server is not None:
            try:
                self._server.quit()
            except Exception:
                pass
            self._server = None
