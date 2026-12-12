"""Campaign worker: one reviewed email, rendered per company and delivered
through a transport adapter with DB-backed suppression, cooldown and logging."""

import hashlib
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError

from app.adapters.base import DeliveryResult, EmailDeliveryAdapter
from app.adapters.oauth import OAuthNotConfigured
from app.campaign_store import update_campaign
from app.companies import Company
from app.config import (
    SEND_COOLDOWN_DAYS,
    SEND_DELAY_MAX_SECONDS,
    SEND_DELAY_MIN_SECONDS,
)
from app.database import sync_session_factory
from app.jobs import CampaignJob, JobStatus
from app.models import CampaignStatus, DeliveryLog, DeliveryStatus, SuppressedEmail
from app.templates_engine import render_for_company, sanitize_multiline, sanitize_single_line

logger = logging.getLogger(__name__)

COPY_SUBJECT_PREFIX = "[Your copy] "
_TICK = 0.2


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
    """True if a successful delivery to this (sender, recipient) pair already
    exists within the cooldown window."""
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


def _write_delivery_log(db, entry: DeliveryLog) -> None:
    """Insert a log row; on a same-day key collision keep the strongest outcome.

    The idempotency key is one row per (sender, recipient, day). If a send
    failed earlier today and succeeds now, the existing row is upgraded to
    ``sent`` so the 30-day cooldown still sees it. Dropping it (the old
    behaviour) let the same company be emailed again the next day.
    """
    db.add(entry)
    try:
        db.commit()
        return
    except IntegrityError:
        db.rollback()

    if entry.status != DeliveryStatus.sent:
        return
    existing = (
        db.query(DeliveryLog)
        .filter(DeliveryLog.idempotency_key == entry.idempotency_key)
        .first()
    )
    if existing is None or existing.status == DeliveryStatus.sent:
        return
    existing.status = DeliveryStatus.sent
    existing.campaign_id = entry.campaign_id
    existing.subject = entry.subject
    existing.body_preview = entry.body_preview
    existing.error_message = None
    db.commit()


def _wait_or_cancel(job: CampaignJob, seconds: float, sleep: Callable[[float], None]) -> bool:
    """Sleep up to *seconds*, waking early on cancel. Returns True if cancelled."""
    elapsed = 0.0
    while elapsed < seconds:
        if job.cancel_event.is_set() or job.is_terminal:
            return True
        step = min(_TICK, seconds - elapsed)
        sleep(step)
        elapsed += step
    return job.cancel_event.is_set() or job.is_terminal


def _safe_send(adapter: EmailDeliveryAdapter, **kwargs) -> DeliveryResult:
    try:
        return adapter.send(**kwargs)
    except OAuthNotConfigured as exc:
        return DeliveryResult(success=False, status="failed", message=str(exc))


def run_campaign_worker(
    job: CampaignJob,
    sender_email: str,
    adapter: EmailDeliveryAdapter,
    subject: str,
    body: str,
    companies: List[Company],
    cv_bytes: bytes,
    cv_filename: str,
    sender_name: str = "",
    send_copy: bool = False,
    undo_seconds: float = 0.0,
    delay_range: Optional[Tuple[float, float]] = None,
    sleep: Callable[[float], None] = time.sleep,
):
    """Send one reviewed email to each company, one by one.

    Order of events: undo window → optional copy to the sender → per-company
    suppression / cooldown checks → render ``{company}`` → deliver → log.
    Memory holding the CV is released in ``finally``.
    """
    sender = (sender_email or "").strip().lower()
    low, high = delay_range or (SEND_DELAY_MIN_SECONDS, SEND_DELAY_MAX_SECONDS)
    subject = sanitize_single_line(subject, 150)
    body = sanitize_multiline(body)

    def base_metadata(company_name: str, company_id: Optional[int]) -> dict:
        return {
            "campaign_id": job.campaign_id,
            "job_id": job.job_id,
            "company_id": company_id,
            "company_name": company_name,
            "sender_email": sender,
            "sender_name": sender_name,
            "mode": job.mode,
        }

    try:
        # ── Undo window: nothing has left yet, cancelling costs nothing ──
        if undo_seconds > 0 and _wait_or_cancel(job, undo_seconds, sleep):
            if job.mark_finished(JobStatus.cancelled, "Cancelled before any email was sent."):
                if job.campaign_id is not None:
                    update_campaign(job.campaign_id, CampaignStatus.cancelled)
            return
        if job.is_terminal:
            return

        job.transition_to(JobStatus.running)
        if job.campaign_id is not None:
            update_campaign(job.campaign_id, CampaignStatus.running)

        # ── Copy to the sender, rendered for the first company ──
        if send_copy and companies and sender:
            example = companies[0]
            result = _safe_send(
                adapter,
                recipient_email=sender,
                subject=sanitize_single_line(
                    COPY_SUBJECT_PREFIX + render_for_company(subject, example.name), 150
                ),
                body=render_for_company(body, example.name),
                cv_bytes=cv_bytes,
                cv_filename=cv_filename,
                metadata=base_metadata("Your copy", None),
            )
            job.copy_status = "sent" if result.success else "failed"
            job.push_event("copy", {
                "status": job.copy_status,
                "recipient": sender,
                "example_company": example.name,
                "error": result.message if not result.success else "",
            })

        for idx, company in enumerate(companies):
            if job.cancel_event.is_set() or job.is_terminal:
                if not job.is_terminal:
                    job.mark_finished(JobStatus.cancelled, "Sending stopped by user.")
                return

            job.current_company = company.name
            recipient = company.email.lower()

            with sync_session_factory() as db:
                if _is_suppressed(db, recipient):
                    _record_skip(db, job, idx, company, sender, "suppressed",
                                 "This company has opted out of emails.")
                    continue
                if job.mode == "live" and _is_within_cooldown(db, sender, recipient):
                    _record_skip(db, job, idx, company, sender, "skipped",
                                 f"You already emailed them in the last {SEND_COOLDOWN_DAYS} days.")
                    continue

            company_subject = sanitize_single_line(render_for_company(subject, company.name), 150)
            company_body = render_for_company(body, company.name)

            result = _safe_send(
                adapter,
                recipient_email=recipient,
                subject=company_subject,
                body=company_body,
                cv_bytes=cv_bytes,
                cv_filename=cv_filename,
                metadata=base_metadata(company.name, None if company.is_custom else company.id),
            )
            send_success = bool(result and result.success and result.status == "sent")
            send_error = (result.message if result else "") or ""

            if job.mode == "live":
                with sync_session_factory() as db:
                    _write_delivery_log(db, DeliveryLog(
                        campaign_id=job.campaign_id,
                        company_id=None if company.is_custom else company.id,
                        sender_email=sender,
                        recipient_email=recipient,
                        status=DeliveryStatus.sent if send_success else DeliveryStatus.failed,
                        subject=company_subject,
                        body_preview=company_body[:200],
                        error_message=send_error or None,
                        idempotency_key=_make_idempotency_key(sender, recipient),
                    ))

            if send_success:
                job.sent += 1
            else:
                job.failed += 1

            remaining = len(companies) - idx - 1
            next_in = round(random.uniform(low, high), 1) if job.mode == "live" and remaining else 0.0
            _push_progress(job, idx, company, "sent" if send_success else "failed",
                           send_error, next_in)

            if next_in and _wait_or_cancel(job, next_in, sleep):
                if not job.is_terminal:
                    job.mark_finished(JobStatus.cancelled, "Sending stopped by user.")
                return

        if job.mark_finished(JobStatus.completed) and job.campaign_id is not None:
            update_campaign(job.campaign_id, CampaignStatus.completed, sent=job.sent, failed=job.failed)

    except Exception as e:
        logger.exception("Job %s fatal error", job.job_id)
        if job.mark_finished(JobStatus.failed, str(e)) and job.campaign_id is not None:
            update_campaign(job.campaign_id, CampaignStatus.failed, sent=job.sent, failed=job.failed)

    finally:
        adapter.close()
        del cv_bytes


def _push_progress(
    job: CampaignJob,
    idx: int,
    company: Company,
    status_label: str,
    error: str = "",
    next_in: float = 0.0,
) -> None:
    timestamp = time.strftime("%H:%M:%S")
    entry = {
        "index": idx + 1,
        "company": company.name,
        "email": company.email,
        "status": status_label,
        "time": timestamp,
    }
    if error:
        entry["error"] = error
    job.logs.append(entry)
    job.push_event("progress", {
        "current": idx + 1,
        "total": job.total,
        "sent": job.sent,
        "failed": job.failed,
        "skipped": job.skipped,
        "company": company.name,
        "email": company.email,
        "status": status_label,
        "error": error,
        "time": timestamp,
        "next_in": next_in,
    })


def _record_skip(
    db,
    job: CampaignJob,
    idx: int,
    company: Company,
    sender: str,
    status_label: str,
    reason: str,
):
    """Log a skipped/suppressed delivery and push an SSE event."""
    job.skipped += 1

    if job.mode == "live":
        _write_delivery_log(db, DeliveryLog(
            campaign_id=job.campaign_id,
            company_id=None if company.is_custom else company.id,
            sender_email=sender,
            recipient_email=company.email.lower(),
            status=DeliveryStatus.suppressed if status_label == "suppressed" else DeliveryStatus.skipped,
            error_message=reason,
            idempotency_key=_make_idempotency_key(sender, company.email.lower()),
        ))

    _push_progress(job, idx, company, status_label, reason)
