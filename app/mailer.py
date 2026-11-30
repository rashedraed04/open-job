"""Campaign worker: adapter-driven sending with DB-backed suppression/cooldown/logging."""

import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.adapters import factory as delivery_factory
from app.adapters.base import EmailDeliveryAdapter
from app.adapters.mime import build_message  # noqa: F401  (re-exported for compatibility)
from app.adapters.oauth import OAuthNotConfigured
from app.adapters.smtp import SmtpGmailAdapter
from app.campaign_store import update_campaign
from app.companies import Company
from app.config import SEND_COOLDOWN_DAYS, SEND_DELAY_SECONDS
from app.database import sync_session_factory
from app.jobs import CampaignJob, JobStatus
from app.models import CampaignStatus, DeliveryLog, DeliveryStatus, SuppressedEmail
from app.templates_engine import render_email, sanitize_single_line

logger = logging.getLogger(__name__)


class GmailAuthError(Exception):
    pass


class GmailConnectionError(Exception):
    pass


def verify_gmail_login(email: str, app_password: str) -> Tuple[bool, str]:
    """Test SMTP connection and credentials with Gmail."""
    return SmtpGmailAdapter(email, app_password).verify()


def _make_idempotency_key(sender: str, recipient: str) -> str:
    """Deterministic key for today: sha256(sender:recipient:date)."""
    today = datetime.now(timezone.utc).date().isoformat()
    raw = f"{sender}:{recipient}:{today}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _is_suppressed(session, email: str) -> bool:
    """Check if *email* is in the suppressed_emails table (sync)."""
    row = (
        session.query(SuppressedEmail)
        .filter(SuppressedEmail.email == email.lower())
        .first()
    )
    return row is not None


def _is_within_cooldown(session, sender: str, recipient: str) -> bool:
    """Return True if a successful delivery to this (sender, recipient) pair
    already exists within the cooldown window."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEND_COOLDOWN_DAYS)
    row = (
        session.query(DeliveryLog)
        .filter(
            DeliveryLog.sender_email == sender.lower(),
            DeliveryLog.recipient_email == recipient.lower(),
            DeliveryLog.status == DeliveryStatus.sent,
            DeliveryLog.created_at >= cutoff,
        )
        .first()
    )
    return row is not None


def send_test_email(
    sender_email: str,
    app_password: str,
    profile_data: Dict[str, Any],
    cv_bytes: bytes,
    cv_filename: str
) -> Tuple[bool, str]:
    """Send a single test email directly to the applicant's own inbox."""
    adapter = delivery_factory.build_adapter(
        "live",
        sender_email=sender_email,
        app_password=app_password,
    )
    try:
        auth_ok, auth_msg = adapter.verify()
        if not auth_ok:
            return False, auth_msg

        subject, body = render_email(
            template_id=profile_data.get("template_id", "internship"),
            name=profile_data.get("name", "Applicant"),
            role=profile_data.get("role", "Software Development"),
            academic_background=profile_data.get("academic_background", ""),
            company="[Preview Company / Your Inbox]",
            phone=profile_data.get("phone", ""),
            portfolio_url=profile_data.get("portfolio_url", ""),
            custom_note=profile_data.get("custom_note", ""),
        )
        subject = f"[TEST PREVIEW] {subject}"

        try:
            result = adapter.send(
                recipient_email=sender_email,
                subject=subject,
                body=body,
                cv_bytes=cv_bytes,
                cv_filename=cv_filename,
                metadata={"mode": "live", "job_id": "test", "campaign_id": None},
            )
        except OAuthNotConfigured as exc:
            return False, str(exc)

        if result.success:
            return True, f"Test email successfully sent to {sender_email}! Check your inbox and spam folder."
        return False, f"Failed to send test email: {result.message}"
    finally:
        adapter.close()


def run_campaign_worker(
    job: CampaignJob,
    sender_email: str,
    adapter: EmailDeliveryAdapter,
    profile_data: Dict[str, Any],
    companies: List[Company],
    cv_bytes: bytes,
    cv_filename: str
):
    """
    Background worker that sends emails to selected companies one by one.
    Memory cleanup is guaranteed in the finally block.
    """
    sender = (sender_email or "").strip().lower()
    job.transition_to(JobStatus.running)
    if job.campaign_id is not None:
        update_campaign(job.campaign_id, CampaignStatus.running)

    try:
        template_id = profile_data.get("template_id", "internship")
        name = profile_data.get("name", "")
        role = profile_data.get("role", "")
        academic_background = profile_data.get("academic_background", "")
        phone = profile_data.get("phone", "")
        portfolio_url = profile_data.get("portfolio_url", "")
        custom_note = profile_data.get("custom_note", "")

        for idx, company in enumerate(companies):
            if job.cancel_event.is_set() or job.is_terminal:
                if not job.is_terminal:
                    job.mark_finished(JobStatus.cancelled, "Sending stopped by user.")
                return

            job.current_company = company.name
            recipient = company.email.lower()

            with sync_session_factory() as db:
                if _is_suppressed(db, recipient):
                    _record_skip(
                        db, job, idx, company, sender, "suppressed",
                        "Recipient opted out", job.campaign_id
                    )
                    continue

                if job.mode == "live" and _is_within_cooldown(db, sender, recipient):
                    _record_skip(
                        db, job, idx, company, sender, "skipped",
                        f"Already sent within {SEND_COOLDOWN_DAYS}-day cooldown", job.campaign_id
                    )
                    continue

            approved_draft = (profile_data.get("ai_drafts") or {}).get(str(company.id))
            if approved_draft:
                subject = sanitize_single_line(approved_draft.get("subject", ""), 150)
                body = str(approved_draft.get("body", "")).replace("\r\n", "\n").strip()
            else:
                subject, body = render_email(
                    template_id=template_id,
                    name=name,
                    role=role,
                    academic_background=academic_background,
                    company=company.name,
                    phone=phone,
                    portfolio_url=portfolio_url,
                    custom_note=custom_note
                )

            result = adapter.send(
                recipient_email=recipient,
                subject=subject,
                body=body,
                cv_bytes=cv_bytes,
                cv_filename=cv_filename,
                metadata={
                    "campaign_id": job.campaign_id,
                    "job_id": job.job_id,
                    # Session-uploaded companies have no persistent DB row.
                    "company_id": None if company.is_custom else company.id,
                    "company_name": company.name,
                    "sender_email": sender,
                    "mode": job.mode,
                }
            )

            send_success = bool(result and result.success and result.status == "sent")
            send_error = (result.message if result else "") or ""

            timestamp = time.strftime("%H:%M:%S")

            if job.mode == "live":
                with sync_session_factory() as db:
                    idem_key = _make_idempotency_key(sender, recipient)
                    log_status = DeliveryStatus.sent if send_success else DeliveryStatus.failed
                    log_entry = DeliveryLog(
                        campaign_id=job.campaign_id,
                        company_id=None if company.is_custom else company.id,
                        sender_email=sender,
                        recipient_email=recipient,
                        status=log_status,
                        subject=subject,
                        body_preview=body[:200],
                        error_message=send_error or None,
                        idempotency_key=idem_key,
                    )
                    db.add(log_entry)
                    try:
                        db.commit()
                    except Exception:
                        db.rollback()  # idempotency_key collision — harmless

            if send_success:
                job.sent += 1
            else:
                job.failed += 1

            status_label = "sent" if send_success else "failed"
            status_entry = {
                "index": idx + 1,
                "company": company.name,
                "email": company.email,
                "status": status_label,
                "time": timestamp
            }
            if send_error:
                status_entry["error"] = send_error

            job.logs.append(status_entry)
            job.push_event("progress", {
                "current": idx + 1,
                "total": job.total,
                "sent": job.sent,
                "failed": job.failed,
                "company": company.name,
                "status": status_label,
                "time": timestamp
            })

            if idx < len(companies) - 1 and job.mode == "live":
                sleep_chunks = int(SEND_DELAY_SECONDS / 0.2)
                for _ in range(sleep_chunks):
                    if job.cancel_event.is_set():
                        break
                    time.sleep(0.2)

        if not job.is_terminal:
            job.mark_finished(JobStatus.completed)
            if job.campaign_id is not None:
                update_campaign(job.campaign_id, CampaignStatus.completed, sent=job.sent, failed=job.failed)

    except Exception as e:
        logger.error("Job %s fatal error: %s", job.job_id, e)
        job.mark_finished(JobStatus.failed, str(e))
        if job.campaign_id is not None:
            update_campaign(job.campaign_id, CampaignStatus.failed, sent=job.sent, failed=job.failed)

    finally:
        adapter.close()
        del cv_bytes


def _record_skip(
    db,
    job: CampaignJob,
    idx: int,
    company: Company,
    sender: str,
    status_label: str,
    reason: str,
    campaign_id: Optional[int] = None,
):
    """Log a skipped/suppressed delivery and push SSE event."""
    timestamp = time.strftime("%H:%M:%S")
    job.failed += 1

    if job.mode == "live":
        idem_key = _make_idempotency_key(sender, company.email.lower())
        log_entry = DeliveryLog(
            campaign_id=campaign_id,
            company_id=None if company.is_custom else company.id,
            sender_email=sender,
            recipient_email=company.email.lower(),
            status=DeliveryStatus.suppressed if status_label == "suppressed" else DeliveryStatus.skipped,
            error_message=reason,
            idempotency_key=idem_key,
        )
        db.add(log_entry)
        try:
            db.commit()
        except Exception:
            db.rollback()

    status_entry = {
        "index": idx + 1,
        "company": company.name,
        "email": company.email,
        "status": status_label,
        "error": reason,
        "time": timestamp
    }
    job.logs.append(status_entry)
    job.push_event("progress", {
        "current": idx + 1,
        "total": job.total,
        "sent": job.sent,
        "failed": job.failed,
        "company": company.name,
        "status": status_label,
        "time": timestamp
    })
