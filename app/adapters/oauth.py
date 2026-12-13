"""Gmail OAuth2 adapter and encrypted token storage."""

import time
from datetime import datetime, timezone
from typing import Any, Optional

from app.adapters.base import DeliveryResult, EmailDeliveryAdapter
from app.config import (
    GMAIL_OAUTH_ENABLED,
    GMAIL_SEND_SCOPE,
    GOOGLE_OAUTH_CLIENT_ID,
    GOOGLE_OAUTH_CLIENT_SECRET,
    TOKEN_ENCRYPTION_KEY,
)


class OAuthNotConfigured(Exception):
    pass


class OAuthTokenStore:
    def __init__(self, session_factory: Any = None, fernet_key: Optional[Any] = None):
        self.session_factory = session_factory
        self.fernet_key = fernet_key

    def _fernet(self):
        from cryptography.fernet import Fernet

        key = self.fernet_key
        if not key:
            raise OAuthNotConfigured("TOKEN_ENCRYPTION_KEY is required for Gmail OAuth token storage.")
        if isinstance(key, str):
            key = key.encode("utf-8")
        return Fernet(key)

    def save(self, email: str, refresh_token: str, scopes: Optional[str] = None) -> None:
        from app.database import sync_session_factory
        from app.models import OAuthToken

        normalized_email = (email or "").strip().lower()
        factory = self.session_factory or sync_session_factory
        fernet = self._fernet()

        with factory() as s:
            row = s.query(OAuthToken).filter(OAuthToken.email == normalized_email).first()
            encrypted = fernet.encrypt(refresh_token.encode("utf-8")).decode("utf-8")
            updated_at = datetime.now(timezone.utc)
            if row is None:
                s.add(
                    OAuthToken(
                        email=normalized_email,
                        encrypted_refresh_token=encrypted,
                        scopes=scopes or GMAIL_SEND_SCOPE,
                        updated_at=updated_at,
                    )
                )
            else:
                row.encrypted_refresh_token = encrypted
                row.scopes = scopes or GMAIL_SEND_SCOPE
                row.updated_at = updated_at
            s.commit()

    def load(self, email: str) -> Optional[str]:
        from app.database import sync_session_factory
        from app.models import OAuthToken

        normalized_email = (email or "").strip().lower()
        if not normalized_email:
            return None
        factory = self.session_factory or sync_session_factory
        with factory() as s:
            row = s.query(OAuthToken).filter(OAuthToken.email == normalized_email).first()
            if row is None:
                return None
            fernet = self._fernet()
            plaintext = fernet.decrypt(row.encrypted_refresh_token.encode("utf-8")).decode("utf-8")
            return plaintext

    def delete(self, email: str) -> bool:
        from app.database import sync_session_factory
        from app.models import OAuthToken

        normalized_email = (email or "").strip().lower()
        if not normalized_email:
            return False
        factory = self.session_factory or sync_session_factory
        with factory() as s:
            row = s.query(OAuthToken).filter(OAuthToken.email == normalized_email).first()
            if row is None:
                return False
            s.delete(row)
            s.commit()
            return True


class GmailOAuthAdapter(EmailDeliveryAdapter):
    name = "oauth"

    def __init__(
        self,
        sender_email: str,
        *,
        session_factory: Any = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        enabled: Optional[bool] = None,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
        sleep: Any = None,
    ):
        self.sender_email = (sender_email or "").strip()
        self.session_factory = session_factory
        self.client_id = client_id or GOOGLE_OAUTH_CLIENT_ID
        self.client_secret = client_secret or GOOGLE_OAUTH_CLIENT_SECRET
        self.enabled = GMAIL_OAUTH_ENABLED if enabled is None else enabled
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self._sleep = sleep or time.sleep

    def _token_store(self):
        from app.adapters.oauth import OAuthTokenStore

        return OAuthTokenStore(session_factory=self.session_factory, fernet_key=TOKEN_ENCRYPTION_KEY)

    def _service(self):
        if not self.enabled:
            raise OAuthNotConfigured("GMAIL_OAUTH_ENABLED is disabled.")
        if not self.client_id or not self.client_secret:
            raise OAuthNotConfigured(
                "GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET must be set for Gmail OAuth."
            )
        refresh_token = self._token_store().load(self.sender_email)
        if not refresh_token:
            raise OAuthNotConfigured(f"No stored OAuth token for {self.sender_email}. Complete OAuth consent first.")

        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            client_id=self.client_id,
            client_secret=self.client_secret,
            token_uri="https://oauth2.googleapis.com/token",
            scopes=[GMAIL_SEND_SCOPE],
        )
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def verify(self):
        token = self._token_store().load(self.sender_email)
        if not token:
            return False, f"No OAuth token stored for {self.sender_email}. Complete OAuth consent first."
        return True, "OAuth token available."

    def send(self, recipient_email: str, subject: str, body: str, cv_bytes: bytes, cv_filename: str, metadata=None) -> DeliveryResult:
        from app.adapters.mime import build_message

        metadata = metadata or {}
        service = self._service()
        message = build_message(
            sender_email=self.sender_email,
            recipient_email=recipient_email,
            subject=subject,
            body=body,
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
            sender_name=str((metadata or {}).get("sender_name") or ""),
        )
        import base64

        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8").rstrip("=")
        attempt = 0
        while True:
            attempt += 1
            try:
                service.users().messages().send(userId="me", body={"raw": raw}).execute()
                return DeliveryResult(success=True, status="sent", attempts=attempt, metadata=metadata)
            except Exception as exc:
                status_code = getattr(getattr(exc, "resp", None), "status", None)
                retryable = status_code is None or status_code >= 500
                if not retryable or attempt > self.max_retries:
                    return DeliveryResult(
                        success=False,
                        status="failed",
                        message=str(exc),
                        attempts=attempt,
                        retryable=retryable,
                    )
                self._sleep(self.retry_base_seconds * (2 ** (attempt - 1)))

    def close(self) -> None:
        return None
