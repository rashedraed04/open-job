"""Sandbox delivery adapter: simulated latency plus local outbox persistence."""

import logging
import time
from typing import Any, Dict, Optional

from app.adapters.base import DeliveryResult, EmailDeliveryAdapter
from app.adapters.mime import build_message, validate_message
from app.config import SANDBOX_DELAY_SECONDS
from app.database import sync_session_factory
from app.models import SandboxOutbox
from app.sandbox import prune_sandbox_outbox

logger = logging.getLogger(__name__)


class SandboxAdapter(EmailDeliveryAdapter):
    name = "sandbox"

    def __init__(
        self,
        session_factory: Any = sync_session_factory,
        latency_seconds: float = SANDBOX_DELAY_SECONDS,
        sleep: Any = time.sleep,
    ):
        self.session_factory = session_factory
        self.latency_seconds = latency_seconds
        self.sleep = sleep

    def send(
        self,
        recipient_email: str,
        subject: str,
        body: str,
        cv_bytes: bytes,
        cv_filename: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DeliveryResult:
        metadata = metadata or {}
        job_id = str(metadata.get("job_id") or "")
        campaign_id = metadata.get("campaign_id")
        company_id = metadata.get("company_id")
        # Custom/session companies use negative sentinel ids and must never be
        # persisted as a DB company reference.
        if isinstance(company_id, int) and company_id < 0:
            company_id = None
        company_name = str(metadata.get("company_name") or "")
        sender_email = str(metadata.get("sender_email") or "demo@openjobjo.local")

        message = build_message(
            sender_email=sender_email,
            recipient_email=recipient_email,
            subject=subject,
            body=body,
            cv_bytes=cv_bytes,
            cv_filename=cv_filename,
            sender_name=str((metadata or {}).get("sender_name") or ""),
        )
        valid, error = validate_message(message, len(cv_bytes))

        if not valid:
            logger.warning("Sandbox MIME validation failed for job %s: %s", job_id, error)
            with self.session_factory() as db:
                db.add(
                    SandboxOutbox(
                        campaign_id=campaign_id,
                        job_id=job_id,
                        company_id=company_id,
                        company_name=company_name,
                        sender_email=sender_email,
                        recipient_email=recipient_email,
                        subject=subject,
                        body=body,
                        cv_filename=cv_filename,
                        cv_size_bytes=len(cv_bytes),
                        mime_valid=valid,
                        error_message=error if not valid else None,
                    )
                )
                db.commit()
                prune_sandbox_outbox(db)

            return DeliveryResult(
                success=False,
                status="failed",
                message=error or "MIME validation failed.",
                attempts=1,
                retryable=False,
                metadata=dict(metadata, mime_valid=False),
            )

        self.sleep(self.latency_seconds)

        with self.session_factory() as db:
            db.add(
                SandboxOutbox(
                    campaign_id=campaign_id,
                    job_id=job_id,
                    company_id=company_id,
                    company_name=company_name,
                    sender_email=sender_email,
                    recipient_email=recipient_email,
                    subject=subject,
                    body=body,
                    cv_filename=cv_filename,
                    cv_size_bytes=len(cv_bytes),
                    mime_valid=valid,
                    error_message=None,
                )
            )
            db.commit()
            prune_sandbox_outbox(db)

        return DeliveryResult(
            success=True,
            status="sent",
            attempts=1,
            metadata=dict(metadata, mime_valid=True),
        )
