"""Test-wide settings, applied before any app module is imported.

Delays that make the product humane (the 10-second undo window, spacing
between live sends, simulated sandbox latency) would only make the suite slow,
so they are zeroed here. Tests that exercise them pass explicit values to the
worker instead.

It also keeps the suite away from real data. A developer's .env can point
DATABASE_URL at the production database, and these tests write and delete rows.
"""

import os
import tempfile

import pytest

if not os.environ.get("DATABASE_URL", "").startswith("sqlite"):
    _db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _db.name.replace("\\", "/")

for key, value in {
    "UNDO_WINDOW_SECONDS": "0",
    "SANDBOX_DELAY_SECONDS": "0",
    "SEND_DELAY_MIN_SECONDS": "0",
    "SEND_DELAY_MAX_SECONDS": "0",
    "AI_MOCK_MODE": "true",
    "GEMINI_API_KEY": "",
    "TRUSTED_PROXY_HOPS": "1",
    "SMTP_APP_PASSWORD_ENABLED": "false",
}.items():
    os.environ.setdefault(key, value)


@pytest.fixture
def smtp_enabled(monkeypatch):
    """Opt in to Gmail App Passwords, which are off by default."""
    from app import config

    monkeypatch.setattr(config, "SMTP_APP_PASSWORD_ENABLED", True)
