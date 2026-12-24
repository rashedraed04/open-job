"""Application configuration and constants."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load the local .env file (see .env.example). Real environment variables win,
# so CI and Docker overrides keep working unchanged.
load_dotenv(BASE_DIR / ".env", override=False)

# Path to the company directory CSV. Defaults to the fictional sample dataset
# so the public repo never ships real company contacts. Point this at your own
# private CSV (name,email[,tech_stack,city]) for a real campaign.
COMPANIES_CSV_PATH = Path(
    os.getenv("COMPANIES_CSV_PATH", BASE_DIR / "companies.sample.csv")
)

# Upload constraints
MAX_CV_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB
ALLOWED_MIME_TYPES = ["application/pdf"]

# Who runs this copy of the app. Shown on /privacy and /terms, where the law
# requires a named contact for data requests and company opt-outs.
OPERATOR_NAME = os.getenv("OPERATOR_NAME", "").strip()
PRIVACY_CONTACT_EMAIL = os.getenv("PRIVACY_CONTACT_EMAIL", "").strip()

# SMTP settings
# Gmail App Passwords grant full mailbox access, so this path is off unless a
# local or development copy turns it on. Google sign-in is the live transport.
SMTP_APP_PASSWORD_ENABLED = os.getenv("SMTP_APP_PASSWORD_ENABLED", "false").lower() in ("1", "true", "yes")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "25"))

# Spacing between live sends. A random delay inside [min, max] keeps a burst of
# 60 messages from looking like a bot to Gmail's abuse heuristics.
SEND_DELAY_MIN_SECONDS = float(os.getenv("SEND_DELAY_MIN_SECONDS", "8"))
SEND_DELAY_MAX_SECONDS = max(
    SEND_DELAY_MIN_SECONDS,
    float(os.getenv("SEND_DELAY_MAX_SECONDS", "15")),
)

# Grace period between pressing "Send" and the first email leaving. The user can
# cancel at any point inside it and nothing is delivered.
UNDO_WINDOW_SECONDS = float(os.getenv("UNDO_WINDOW_SECONDS", "10"))

# How many reverse proxies sit in front of the app. With 1 (Render, Fly, a
# single Nginx), the client IP is the right-most X-Forwarded-For entry, which
# the proxy appends and the client cannot forge. Use 0 when the app is exposed
# directly, so X-Forwarded-For is ignored entirely.
TRUSTED_PROXY_HOPS = max(0, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))

# Concurrency & rate limits
MAX_CONCURRENT_JOBS = int(os.getenv("MAX_CONCURRENT_JOBS", "10"))
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "600"))  # Retain job summary in RAM for 10 min
# A job still queued/running past its deadline is treated as stuck (its worker
# never started or hung) and failed, so it cannot hold a client's slot forever.
# Deadline = base + per-company budget, generous next to the 8-15 s pacing.
JOB_STALE_BASE_SECONDS = float(os.getenv("JOB_STALE_BASE_SECONDS", "120"))
JOB_STALE_PER_COMPANY_SECONDS = float(os.getenv("JOB_STALE_PER_COMPANY_SECONDS", "60"))
MAX_CAMPAIGNS_PER_IP_PER_HOUR = int(os.getenv("MAX_CAMPAIGNS_PER_IP_PER_HOUR", "3"))
MAX_UPLOADS_PER_IP_PER_HOUR = int(os.getenv("MAX_UPLOADS_PER_IP_PER_HOUR", "15"))
# The anti-slop checker runs on every pause in typing; it is pure CPU, so the
# limit only exists to stop someone using it as a free text-analysis API.
MAX_LINTS_PER_IP_PER_HOUR = int(os.getenv("MAX_LINTS_PER_IP_PER_HOUR", "1200"))

# CORS — comma-separated origins; default restricts to localhost
def _parse_origins(raw: str) -> list[str]:
    """Split a comma-separated env value, trimming blanks and spaces."""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


ALLOWED_ORIGINS = _parse_origins(
    os.getenv("ALLOWED_ORIGINS", "http://localhost:8000")
)

# Duplicate-send cooldown window (days)
SEND_COOLDOWN_DAYS = int(os.getenv("SEND_COOLDOWN_DAYS", "30"))

# Data retention (app/retention.py). Send logs live for SEND_COOLDOWN_DAYS and
# Gmail tokens for GMAIL_SESSION_TTL_SECONDS; these cover the rest. /privacy
# prints the configured values, so changing one changes the policy text too.
DATA_RETENTION_DAYS = int(os.getenv("DATA_RETENTION_DAYS", "30"))  # campaign rows (client IP)
SANDBOX_OUTBOX_TTL_SECONDS = int(os.getenv("SANDBOX_OUTBOX_TTL_SECONDS", "86400"))
RETENTION_CLEANUP_INTERVAL_SECONDS = max(
    1.0, float(os.getenv("RETENTION_CLEANUP_INTERVAL_SECONDS", "600"))
)

# Delivery retry policy (transient failures only)
SEND_MAX_RETRIES = int(os.getenv("SEND_MAX_RETRIES", "3"))
SEND_RETRY_BASE_SECONDS = float(os.getenv("SEND_RETRY_BASE_SECONDS", "1.0"))

# Sandbox / recruiter demo
SANDBOX_DELAY_SECONDS = float(os.getenv("SANDBOX_DELAY_SECONDS", "0.5"))
SANDBOX_MAX_PER_IP_PER_HOUR = int(os.getenv("SANDBOX_MAX_PER_IP_PER_HOUR", "10"))

# Gmail OAuth2 (live transport only, gated)
GMAIL_OAUTH_ENABLED = os.getenv("GMAIL_OAUTH_ENABLED", "false").lower() in ("1", "true", "yes")
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
TOKEN_ENCRYPTION_KEY = (
    os.getenv("TOKEN_ENCRYPTION_KEY") or os.getenv("FERNET_KEY")
)
# Backwards-compatible alias for older deployments.
FERNET_KEY = TOKEN_ENCRYPTION_KEY
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", "").strip()
# Signs the browser cookie that proves which Gmail account this browser
# connected. Falls back to a key derived from TOKEN_ENCRYPTION_KEY.
SESSION_SECRET = os.getenv("SESSION_SECRET", "").strip()
GMAIL_SESSION_TTL_SECONDS = int(os.getenv("GMAIL_SESSION_TTL_SECONDS", str(30 * 24 * 3600)))

# Demo mode: deterministic AI responses, no external API calls.
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() in ("1", "true", "yes")

# AI pipeline (Gemini)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# Model id for live CV parsing and drafting. Ignored when DEMO_MODE or
# AI_MOCK_MODE is enabled.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
# minimal | low | medium | high. "low" is faster but drops project details from
# CVs. Set it empty for models without thinking levels (Gemini 2.5 and older).
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "medium").strip()
# Per-attempt timeout, and total attempts when Gemini is overloaded.
GEMINI_TIMEOUT_SECONDS = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "15"))
GEMINI_MAX_ATTEMPTS = int(os.getenv("GEMINI_MAX_ATTEMPTS", "5"))
# Google may use text sent on Gemini's unpaid tier to improve its products, and
# people may review it. Set to true only when billing is enabled for the API
# key: it switches the disclosure on /privacy.
GEMINI_BILLING_ENABLED = os.getenv("GEMINI_BILLING_ENABLED", "false").lower() in ("1", "true", "yes")
# Force deterministic mock responses for demos / offline tests.
AI_MOCK_MODE = os.getenv("AI_MOCK_MODE", "false").lower() in ("1", "true", "yes")
AI_REQUESTS_PER_HOUR = int(os.getenv("AI_REQUESTS_PER_HOUR", "40"))
AI_PARSE_CACHE_TTL_SECONDS = int(os.getenv("AI_PARSE_CACHE_TTL_SECONDS", "86400"))
AI_MAX_CV_CHARS = int(os.getenv("AI_MAX_CV_CHARS", "24000"))
