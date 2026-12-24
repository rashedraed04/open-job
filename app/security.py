"""Security, PDF validation, sanitization, and rate limiting."""

import re
import time
from typing import Dict, List, Tuple

from app.config import (
    AI_REQUESTS_PER_HOUR,
    MAX_CAMPAIGNS_PER_IP_PER_HOUR,
    MAX_CV_SIZE_BYTES,
    MAX_LINTS_PER_IP_PER_HOUR,
    MAX_UPLOADS_PER_IP_PER_HOUR,
    SANDBOX_MAX_PER_IP_PER_HOUR,
)


class PDFValidationError(Exception):
    pass


def validate_pdf_content(content: bytes, original_filename: str) -> str:
    """
    Validate that content is a valid PDF within size bounds.
    Returns a sanitized clean filename.
    """
    if not content:
        raise PDFValidationError("The uploaded CV file is empty.")

    if len(content) > MAX_CV_SIZE_BYTES:
        mb = MAX_CV_SIZE_BYTES / (1024 * 1024)
        raise PDFValidationError(f"CV file is too large ({len(content)/(1024*1024):.1f} MB). Maximum allowed size is {mb:.0f} MB.")

    # PDF specification requires %PDF- at the start of the file (within the first 1024 bytes)
    header = content[:1024]
    if b"%PDF-" not in header:
        raise PDFValidationError("Invalid file format. The uploaded file is not a valid PDF document.")

    # Sanitize filename
    clean_base = re.sub(r"[^a-zA-Z0-9_\-\.]", "_", original_filename).strip("._")
    if not clean_base.lower().endswith(".pdf"):
        clean_base = f"{clean_base}.pdf"
    if len(clean_base) > 64:
        clean_base = clean_base[-64:]

    return clean_base or "CV.pdf"


class SimpleRateLimiter:
    """Thread-safe in-memory sliding window rate limiter per client IP."""

    def __init__(self):
        self._campaigns: Dict[str, List[float]] = {}
        self._active_jobs_per_ip: Dict[str, int] = {}
        self._sandbox_campaigns: Dict[str, List[float]] = {}
        self._active_sandbox_jobs_per_ip: Dict[str, int] = {}
        self._ai: Dict[str, List[float]] = {}
        self._uploads: Dict[str, List[float]] = {}
        self._lints: Dict[str, List[float]] = {}

    def _cleanup(self, records: Dict[str, List[float]], window_seconds: float = 3600.0):
        now = time.time()
        cutoff = now - window_seconds
        for ip in list(records.keys()):
            valid = [t for t in records[ip] if t > cutoff]
            if valid:
                records[ip] = valid
            else:
                records.pop(ip, None)

    def purge_expired(self) -> None:
        """Forget client IPs whose last request is outside the rate-limit window."""
        for records in (self._campaigns, self._sandbox_campaigns, self._ai, self._uploads, self._lints):
            self._cleanup(records)

    def can_start_campaign(self, ip: str) -> Tuple[bool, str]:
        self._cleanup(self._campaigns)

        # Check active campaign limit (1 active at a time per IP)
        active = self._active_jobs_per_ip.get(ip, 0)
        if active >= 1:
            return False, "You already have a campaign running. Please wait for it to complete or stop it."

        # Check hourly limit
        history = self._campaigns.get(ip, [])
        if len(history) >= MAX_CAMPAIGNS_PER_IP_PER_HOUR:
            return False, f"Rate limit reached: Maximum {MAX_CAMPAIGNS_PER_IP_PER_HOUR} campaigns per hour."

        return True, ""

    def mark_campaign_started(self, ip: str):
        now = time.time()
        self._campaigns.setdefault(ip, []).append(now)
        self._active_jobs_per_ip[ip] = self._active_jobs_per_ip.get(ip, 0) + 1

    def mark_campaign_finished(self, ip: str):
        current = self._active_jobs_per_ip.get(ip, 0)
        if current > 1:
            self._active_jobs_per_ip[ip] = current - 1
        else:
            self._active_jobs_per_ip.pop(ip, None)

    def can_start_sandbox(self, ip: str) -> Tuple[bool, str]:
        self._cleanup(self._sandbox_campaigns)

        active = self._active_sandbox_jobs_per_ip.get(ip, 0)
        if active >= 1:
            return False, "You already have a demo campaign running. Please wait for it to complete or stop it."

        history = self._sandbox_campaigns.get(ip, [])
        if len(history) >= SANDBOX_MAX_PER_IP_PER_HOUR:
            return False, f"Demo rate limit reached: Maximum {SANDBOX_MAX_PER_IP_PER_HOUR} demo campaigns per hour."

        return True, ""

    def mark_sandbox_started(self, ip: str):
        now = time.time()
        self._sandbox_campaigns.setdefault(ip, []).append(now)
        self._active_sandbox_jobs_per_ip[ip] = self._active_sandbox_jobs_per_ip.get(ip, 0) + 1

    def mark_sandbox_finished(self, ip: str):
        current = self._active_sandbox_jobs_per_ip.get(ip, 0)
        if current > 1:
            self._active_sandbox_jobs_per_ip[ip] = current - 1
        else:
            self._active_sandbox_jobs_per_ip.pop(ip, None)

    def can_use_ai(self, key: str) -> Tuple[bool, str]:
        """Per-IP (or per-session) AI request limit."""
        self._cleanup(self._ai)
        if len(self._ai.get(key, [])) >= AI_REQUESTS_PER_HOUR:
            return (
                False,
                f"AI rate limit reached: maximum {AI_REQUESTS_PER_HOUR} AI requests per hour.",
            )
        return True, ""

    def record_ai(self, key: str):
        self._ai.setdefault(key, []).append(time.time())

    def can_upload(self, ip: str) -> Tuple[bool, str]:
        """Per-IP limit for uploaded company spreadsheets."""
        self._cleanup(self._uploads)
        history = self._uploads.get(ip, [])
        if len(history) >= MAX_UPLOADS_PER_IP_PER_HOUR:
            return (
                False,
                f"Upload rate limit reached: Maximum {MAX_UPLOADS_PER_IP_PER_HOUR} uploads per hour.",
            )
        return True, ""

    def record_upload(self, ip: str):
        self._uploads.setdefault(ip, []).append(time.time())

    def allow_lint(self, ip: str) -> bool:
        """Check and record one anti-slop checker call."""
        self._cleanup(self._lints)
        history = self._lints.setdefault(ip, [])
        if len(history) >= MAX_LINTS_PER_IP_PER_HOUR:
            return False
        history.append(time.time())
        return True


rate_limiter = SimpleRateLimiter()
