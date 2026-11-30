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

# SMTP settings
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_TIMEOUT = int(os.getenv("SMTP_TIMEOUT", "25"))
SEND_DELAY_SECONDS = float(os.getenv("SEND_DELAY_SECONDS", "3.0"))

# Concurrency & rate limits
MAX_CONCURRENT_JOBS = int(os.getenv("MAX_CONCURRENT_JOBS", "10"))
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_SECONDS", "600"))  # Retain job summary in RAM for 10 min
MAX_CAMPAIGNS_PER_IP_PER_HOUR = int(os.getenv("MAX_CAMPAIGNS_PER_IP_PER_HOUR", "3"))
MAX_TESTS_PER_IP_PER_HOUR = int(os.getenv("MAX_TESTS_PER_IP_PER_HOUR", "6"))
MAX_UPLOADS_PER_IP_PER_HOUR = int(os.getenv("MAX_UPLOADS_PER_IP_PER_HOUR", "15"))

# CORS — comma-separated origins; default restricts to localhost
def _parse_origins(raw: str) -> list[str]:
    """Split a comma-separated env value, trimming blanks and spaces."""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


ALLOWED_ORIGINS = _parse_origins(
    os.getenv("ALLOWED_ORIGINS", "http://localhost:8000")
)

# Duplicate-send cooldown window (days)
SEND_COOLDOWN_DAYS = int(os.getenv("SEND_COOLDOWN_DAYS", "30"))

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

# Demo mode: deterministic AI responses, no external API calls.
DEMO_MODE = os.getenv("DEMO_MODE", "false").lower() in ("1", "true", "yes")

# AI pipeline (Gemini)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
# Model id for live CV parsing and drafting. Ignored when DEMO_MODE or
# AI_MOCK_MODE is enabled.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# Force deterministic mock responses for demos / offline tests.
AI_MOCK_MODE = os.getenv("AI_MOCK_MODE", "false").lower() in ("1", "true", "yes")
AI_REQUESTS_PER_HOUR = int(os.getenv("AI_REQUESTS_PER_HOUR", "40"))
AI_PARSE_CACHE_TTL_SECONDS = int(os.getenv("AI_PARSE_CACHE_TTL_SECONDS", "86400"))
AI_MAX_CV_CHARS = int(os.getenv("AI_MAX_CV_CHARS", "24000"))
