"""Tests for persistence models and the campaign store."""

import os
import tempfile
import uuid

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"

from app.database import (
    _derive_sync_url,
    async_session_factory,
    sync_engine,
    sync_session_factory,
)
from app.models import Base, Campaign, CampaignStatus, OAuthToken, SandboxOutbox

Base.metadata.create_all(sync_engine)


def test_derive_sync_url_translates_postgres_ssl_mode():
    url = _derive_sync_url(
        "postgresql+asyncpg://user:p%40ss@db.example:5432/postgres?ssl=require"
    )

    assert url.startswith("postgresql://")
    assert "sslmode=require" in url
    assert "ssl=require" not in url
    assert "p%40ss" in url


def test_new_tables_roundtrip():
    with sync_session_factory() as s:
        s.query(SandboxOutbox).delete()
        s.commit()
        s.query(OAuthToken).delete()
        s.commit()
        s.add(SandboxOutbox(
            job_id=f"job-{uuid.uuid4()}",
            company_name="Northstar Labs",
            sender_email="demo@reachtech.local",
            recipient_email="hello@northstarlabs.example",
            subject="Hi",
            body="Body",
            cv_filename="cv.pdf",
            cv_size_bytes=10,
            mime_valid=True,
        ))
        s.add(OAuthToken(
            email=f"oauth-check-{os.getpid()}@gmail.com",
            encrypted_refresh_token="cipher",
            scopes="gmail.send",
        ))
        s.commit()
        assert s.query(SandboxOutbox).count() == 1
        assert s.query(OAuthToken).count() == 1


async def test_campaign_store_creates_and_updates():
    from app.campaign_store import create_campaign, update_campaign

    cid = await create_campaign("127.0.0.1", "sandbox", 6)
    update_campaign(cid, CampaignStatus.completed, sent=5, failed=1)

    async with async_session_factory() as s:
        row = await s.get(Campaign, cid)
        assert row is not None
        assert row.mode == "sandbox"
        assert row.status == CampaignStatus.completed
        assert row.sent == 5
        assert row.failed == 1


# ── Connection-pool hardening (Supabase / managed Postgres) ────────────────

def test_pool_kwargs_enable_pre_ping_for_postgres():
    from app.database import _pool_kwargs

    assert _pool_kwargs(is_sqlite=False) == {"pool_pre_ping": True}


def test_pool_kwargs_are_empty_for_sqlite():
    from app.database import _pool_kwargs

    assert _pool_kwargs(is_sqlite=True) == {}
