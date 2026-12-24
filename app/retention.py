"""Automatic data retention: delete what the privacy policy says we delete.

Runs once at startup and then on a timer inside the single worker process.
Every period comes from ``app.config``; ``app/legal.py`` prints the same values
on /privacy, so the policy and the code can't disagree.
"""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import delete, select, update

from app import config
from app.ai.pipeline import PARSE_CACHE
from app.database import sync_session_factory
from app.jobs import job_manager
from app.models import Campaign, DeliveryLog, OAuthToken, SandboxOutbox, utc_now
from app.security import rate_limiter

logger = logging.getLogger(__name__)


def purge_memory() -> None:
    """Drop expired parsed CVs, finished runs and rate-limit records from RAM."""
    PARSE_CACHE.purge_expired()
    job_manager.cleanup_expired()
    rate_limiter.purge_expired()


def purge_database(now: Optional[datetime] = None, session_factory: Any = None) -> dict[str, int]:
    """Delete expired rows and return how many went from each table.

    ``suppressed_emails`` is never touched: an opt-out is permanent.
    """
    now = now or utc_now()
    # At least a day, so today's idempotency keys always survive.
    logs_before = now - timedelta(days=max(1, config.SEND_COOLDOWN_DAYS))
    campaigns_before = now - timedelta(days=max(1, config.DATA_RETENTION_DAYS))
    outbox_before = now - timedelta(seconds=config.SANDBOX_OUTBOX_TTL_SECONDS)
    # updated_at is set when Gmail is connected, the same moment the session
    # cookie starts counting down, so both expire together.
    tokens_before = now - timedelta(seconds=config.GMAIL_SESSION_TTL_SECONDS)

    with (session_factory or sync_session_factory)() as session:
        def run(statement) -> int:
            return session.execute(
                statement, execution_options={"synchronize_session": False}
            ).rowcount

        deleted = {
            "oauth_tokens": run(delete(OAuthToken).where(OAuthToken.updated_at < tokens_before)),
            "delivery_logs": run(delete(DeliveryLog).where(DeliveryLog.created_at < logs_before)),
            "sandbox_outbox": run(delete(SandboxOutbox).where(SandboxOutbox.created_at < outbox_before)),
        }
        # Rows that outlive their campaign (when the cooldown is longer than
        # DATA_RETENTION_DAYS) must let go of it first: PostgreSQL enforces the
        # foreign key.
        expired = select(Campaign.id).where(Campaign.created_at < campaigns_before)
        for table in (DeliveryLog, SandboxOutbox):
            run(update(table).where(table.campaign_id.in_(expired)).values(campaign_id=None))
        deleted["campaigns"] = run(delete(Campaign).where(Campaign.created_at < campaigns_before))
        session.commit()
    return deleted


async def run_cleanup() -> None:
    """One full pass. A failure is logged and retried on the next pass."""
    try:
        purge_memory()
        deleted = await asyncio.to_thread(purge_database)
    except Exception:
        logger.exception("Retention cleanup failed; it will run again")
        return
    if any(deleted.values()):
        logger.info("Retention cleanup deleted %s", deleted)


async def cleanup_loop(stop: asyncio.Event) -> None:
    """Repeat ``run_cleanup`` until *stop* is set (at shutdown)."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=config.RETENTION_CLEANUP_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            await run_cleanup()
