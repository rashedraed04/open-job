"""Delivery adapter factory."""

from app import config
from app.adapters import oauth, sandbox, smtp
from app.config import GMAIL_OAUTH_ENABLED


def build_adapter(mode: str, *, sender_email: str, app_password: str = "") -> object:
    """Return the transport adapter for a campaign mode."""
    if mode == "sandbox":
        return sandbox.SandboxAdapter()
    if mode == "live":
        if GMAIL_OAUTH_ENABLED and not app_password.strip():
            return oauth.GmailOAuthAdapter(sender_email)
        if not config.SMTP_APP_PASSWORD_ENABLED:
            raise ValueError("App Password sending is off (SMTP_APP_PASSWORD_ENABLED=false).")
        return smtp.SmtpGmailAdapter(sender_email, app_password)
    raise ValueError(f"Unknown delivery mode: {mode}")
