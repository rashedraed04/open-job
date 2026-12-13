"""Sandbox API integration tests."""

import os
import tempfile
import time
from contextlib import asynccontextmanager
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"
os.environ["ALLOWED_ORIGINS"] = "*"

from app.database import engine, sync_engine, sync_session_factory
from app.main import app
from app.models import Base, DeliveryLog, SandboxOutbox, SuppressedEmail
from app.security import rate_limiter
from app.seed import seed_companies_from_csv

Base.metadata.create_all(sync_engine)


VALID_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"

EMAIL = {
    "subject": "Internship application: Python, Layla Haddad",
    "body": "Dear {company} team,\n\nMost recently, I built a booking API.\n\nThanks,\nLayla Haddad",
    "sender_name": "Layla Haddad",
}


@asynccontextmanager
async def lifespan(app: Any):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await seed_companies_from_csv()
    yield
    await engine.dispose()


app.router.lifespan_context = lifespan


@pytest.fixture(scope="module")
def test_client() -> TestClient:
    with TestClient(app) as client:
        with sync_session_factory() as _s:
            _s.query(SuppressedEmail).delete()
            _s.commit()
        yield client


def _reset_rate_limiter() -> None:
    rate_limiter._active_jobs_per_ip.clear()
    rate_limiter._campaigns.clear()
    rate_limiter._sandbox_campaigns.clear()
    rate_limiter._active_sandbox_jobs_per_ip.clear()


def _wait_for_terminal(test_client: TestClient, job_id: str, timeout: float = 20.0) -> Dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = test_client.get(f"/api/campaigns/{job_id}").json()
        if status["status"] in ("completed", "failed", "cancelled"):
            return status
        time.sleep(0.1)
    return status  # type: ignore[return-value]


def test_sandbox_campaign_end_to_end(test_client: TestClient):
    _reset_rate_limiter()

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            **EMAIL,
            "company_ids": "1,2",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["mode"] == "sandbox"
    assert data["total"] == 2
    job_id = data["job_id"]

    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "completed"

    outbox = test_client.get(f"/api/sandbox/outbox?job_id={job_id}").json()
    items = outbox.get("items") or []
    assert len(items) == 2
    # Attachments are renamed after the applicant, not the upload's filename.
    assert items[0]["cv_filename"] == "Layla_Haddad_CV.pdf"
    assert items[0]["cv_size_bytes"] > 0
    assert items[0]["mime_valid"] is True
    assert items[0]["body"].startswith("Dear Northstar Labs team,")
    assert items[1]["body"].startswith("Dear Cedar Byte team,")


def test_sandbox_writes_no_live_delivery_logs(test_client: TestClient):
    _reset_rate_limiter()

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            **EMAIL,
            "company_ids": "1",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "completed"

    from sqlalchemy import select  # noqa: F401

    with sync_session_factory() as session:
        logs = (
            session.query(DeliveryLog)
            .filter(DeliveryLog.sender_email == "demo@openjobjo.local")
            .all()
        )
    assert logs == []


def test_sandbox_outbox_scoped_and_capped(test_client: TestClient):
    _reset_rate_limiter()

    missing = test_client.get("/api/sandbox/outbox?job_id=missing-job-id").json()
    assert missing["items"] == []
    # Without a job id the endpoint used to list every visitor's demo emails.
    assert test_client.get("/api/sandbox/outbox").status_code == 400

    with sync_session_factory() as session:
        from datetime import datetime, timezone

        base = datetime.now(timezone.utc)
        for i in range(205):
            session.add(
                SandboxOutbox(
                    job_id="cap-job",
                    company_name=f"Company {i}",
                    sender_email="demo@openjobjo.local",
                    recipient_email=f"info{i}@company.com",
                    subject=f"Subject {i}",
                    body=f"Body {i}",
                    cv_filename="cv.pdf",
                    cv_size_bytes=100,
                    mime_valid=True,
                    created_at=base,
                )
            )
        session.commit()

    scoped = test_client.get("/api/sandbox/outbox?job_id=cap-job").json()["items"]
    assert len(scoped) == 205
    assert {item["job_id"] for item in scoped} == {"cap-job"}


def test_sandbox_rate_limit_and_undo(test_client: TestClient, monkeypatch):
    """A run sits in its undo window; a second run is refused; Undo cancels it
    before anything reaches the outbox."""
    import app.main as main

    monkeypatch.setattr(main, "UNDO_WINDOW_SECONDS", 5.0)
    _reset_rate_limiter()

    first = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            **EMAIL,
            "company_ids": "1",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert first.status_code == 200, first.text
    job_id = first.json()["job_id"]

    second = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            **EMAIL,
            "company_ids": "1",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert second.status_code == 429, second.text

    assert first.json()["undo_seconds"] == 5.0
    cancel = test_client.post(f"/api/campaigns/{job_id}/cancel")
    assert cancel.status_code == 200

    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "cancelled"
    assert status["error_message"] == "Cancelled before any email was sent."
    assert status["sent"] == 0
    assert test_client.get(f"/api/sandbox/outbox?job_id={job_id}").json()["items"] == []
    monkeypatch.setattr(main, "UNDO_WINDOW_SECONDS", 0.0)

    third = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            **EMAIL,
            "company_ids": "1",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert third.status_code == 200, third.text


def test_failed_start_does_not_lock_the_client_out(test_client: TestClient, monkeypatch):
    """A DB error after the job is created must release the client's slot."""
    import app.main as main_module

    _reset_rate_limiter()

    async def boom(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(main_module, "create_campaign", boom)
    failing = TestClient(app, raise_server_exceptions=False)
    response = failing.post(
        "/api/campaigns/start",
        data={"mode": "sandbox", **EMAIL, "company_ids": "1"},
        files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
    )
    assert response.status_code >= 500

    monkeypatch.undo()
    retry = test_client.post(
        "/api/campaigns/start",
        data={"mode": "sandbox", **EMAIL, "company_ids": "1"},
        files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
    )
    assert retry.status_code == 200, retry.text
    assert _wait_for_terminal(test_client, retry.json()["job_id"])["status"] == "completed"
