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
    rate_limiter._tests.clear()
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
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "1,2",
            "template_id": "internship",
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
    assert items[0]["cv_filename"] == "cv.pdf"
    assert items[0]["cv_size_bytes"] > 0
    assert items[0]["mime_valid"] is True
    assert "Layla" in items[0]["body"]


def test_sandbox_writes_no_live_delivery_logs(test_client: TestClient):
    _reset_rate_limiter()

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "1",
            "template_id": "internship",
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

    capped = test_client.get("/api/sandbox/outbox?job_id=cap-job").json()["items"]
    assert len(capped) == 200
    assert capped[0]["subject"] == "Subject 204"


def test_sandbox_rate_limit_and_cancel(test_client: TestClient):
    _reset_rate_limiter()

    first = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "1",
            "template_id": "internship",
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
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "1",
            "template_id": "internship",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert second.status_code == 429, second.text

    cancel = test_client.post(f"/api/campaigns/{job_id}/cancel")
    assert cancel.status_code == 200

    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "cancelled"

    third = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "1",
            "template_id": "internship",
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf"),
        },
    )
    assert third.status_code == 200, third.text
