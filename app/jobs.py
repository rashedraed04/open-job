"""In-memory campaign job manager and SSE event broadcaster."""

import asyncio
import threading
import time
import uuid
from enum import Enum
from typing import Any, Dict, List, Optional

from app.config import (
    JOB_STALE_BASE_SECONDS,
    JOB_STALE_PER_COMPANY_SECONDS,
    JOB_TTL_SECONDS,
    MAX_CONCURRENT_JOBS,
)
from app.security import rate_limiter


class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    cancelled = "cancelled"
    failed = "failed"


TERMINAL_JOB_STATUSES = frozenset(
    {JobStatus.completed, JobStatus.cancelled, JobStatus.failed}
)

ALLOWED_TRANSITIONS = {
    JobStatus.queued: frozenset(
        {JobStatus.running, JobStatus.cancelled, JobStatus.failed}
    ),
    JobStatus.running: frozenset(
        {JobStatus.completed, JobStatus.cancelled, JobStatus.failed}
    ),
    JobStatus.completed: frozenset(),
    JobStatus.cancelled: frozenset(),
    JobStatus.failed: frozenset(),
}


class InvalidTransition(Exception):
    pass


class CampaignJob:
    def __init__(
        self,
        job_id: str,
        client_ip: str,
        total: int,
        mode: str = "live",
        campaign_id: Optional[int] = None,
    ):
        self.job_id = job_id
        self.client_ip = client_ip
        self.total = total
        self.mode = mode
        self.campaign_id = campaign_id
        self.sent = 0
        self.failed = 0
        self.skipped = 0
        self._status = JobStatus.queued
        self.current_company: str = ""
        self.error_message: Optional[str] = None
        self.logs: List[Dict[str, Any]] = []
        self.cancel_event: threading.Event = threading.Event()
        self.created_at: float = time.time()
        self.finished_at: Optional[float] = None
        # Undo window: nothing is delivered before ``starts_at``.
        self.starts_at: float = self.created_at
        # Past this time an unfinished job is considered stuck and is reaped.
        self.deadline: float = (
            self.created_at + JOB_STALE_BASE_SECONDS + total * JOB_STALE_PER_COMPANY_SECONDS
        )
        self.copy_status: Optional[str] = None  # None | "sent" | "failed"
        self._subscribers: List[asyncio.Queue] = []
        self._lock = threading.Lock()

    @property
    def status(self) -> JobStatus:
        return self._status

    @property
    def is_terminal(self) -> bool:
        return self._status in TERMINAL_JOB_STATUSES

    def add_subscriber(self, queue: asyncio.Queue):
        with self._lock:
            self._subscribers.append(queue)

    def remove_subscriber(self, queue: asyncio.Queue):
        with self._lock:
            if queue in self._subscribers:
                self._subscribers.remove(queue)

    def push_event(self, event_type: str, payload: Dict[str, Any]):
        message = {"event": event_type, "data": payload}
        with self._lock:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(message)
                except Exception:
                    pass

    def _transition_to(self, new: JobStatus) -> None:
        current = self._status
        if new not in ALLOWED_TRANSITIONS.get(current, frozenset()):
            raise InvalidTransition(f"{current.value} -> {new.value} is not a valid transition.")
        self._status = new

    def transition_to(self, new: JobStatus) -> None:
        with self._lock:
            self._transition_to(new)

    def mark_finished(self, status: JobStatus, error_message: Optional[str] = None) -> bool:
        with self._lock:
            if self._status in TERMINAL_JOB_STATUSES:
                return False
            self._transition_to(status)
            self.error_message = error_message
            self.finished_at = time.time()
            if self.mode == "sandbox":
                rate_limiter.mark_sandbox_finished(self.client_ip)
            else:
                rate_limiter.mark_campaign_finished(self.client_ip)
            message = {"event": "finished", "data": {
                "status": self.status.value,
                "sent": self.sent,
                "failed": self.failed,
                "skipped": self.skipped,
                "total": self.total,
                "copy_status": self.copy_status,
                "error": self.error_message,
            }}
            for q in list(self._subscribers):
                try:
                    q.put_nowait(message)
                except Exception:
                    pass
            return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status.value,
            "total": self.total,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
            "current_company": self.current_company,
            "error_message": self.error_message,
            "logs": self.logs[-20:],
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "mode": self.mode,
            "campaign_id": self.campaign_id,
            "starts_at": self.starts_at,
            "copy_status": self.copy_status,
        }


class JobManager:
    def __init__(self):
        self._jobs: Dict[str, CampaignJob] = {}
        self._lock = threading.Lock()

    def get_active_count(self) -> int:
        self.cleanup_expired()
        with self._lock:
            return sum(
                1
                for j in self._jobs.values()
                if j.status in (JobStatus.queued, JobStatus.running)
            )

    def create_job(self, client_ip: str, total: int, mode: str = "live", campaign_id: Optional[int] = None) -> CampaignJob:
        self.cleanup_expired()
        if self.get_active_count() >= MAX_CONCURRENT_JOBS:
            raise RuntimeError(f"Server is busy with {MAX_CONCURRENT_JOBS} active campaigns. Please retry in a few moments.")

        job_id = str(uuid.uuid4())
        job = CampaignJob(
            job_id=job_id,
            client_ip=client_ip,
            total=total,
            mode=mode,
            campaign_id=campaign_id,
        )
        with self._lock:
            self._jobs[job_id] = job
        if mode == "sandbox":
            rate_limiter.mark_sandbox_started(client_ip)
        else:
            rate_limiter.mark_campaign_started(client_ip)
        return job

    def get_job(self, job_id: str) -> Optional[CampaignJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel_job(self, job_id: str) -> bool:
        job = self.get_job(job_id)
        if not job or job.status not in (JobStatus.queued, JobStatus.running):
            return False
        before_first_send = job.status == JobStatus.queued
        job.cancel_event.set()
        job.mark_finished(
            JobStatus.cancelled,
            "Cancelled before any email was sent." if before_first_send
            else "Sending stopped by user.",
        )
        return True

    def cleanup_expired(self):
        """Fail stuck jobs (releasing their client's slot), then drop old ones."""
        now = time.time()
        with self._lock:
            stuck = [j for j in self._jobs.values() if not j.is_terminal and now > j.deadline]
        for job in stuck:
            # Stop a worker that wakes up late before it can send anything.
            job.cancel_event.set()
            job.mark_finished(JobStatus.failed, "This run stopped responding and was ended.")
        with self._lock:
            expired_ids = [
                jid
                for jid, j in self._jobs.items()
                if j.finished_at and (now - j.finished_at > JOB_TTL_SECONDS)
            ]
            for jid in expired_ids:
                self._jobs.pop(jid, None)


job_manager = JobManager()
