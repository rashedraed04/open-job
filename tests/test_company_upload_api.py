"""Integration tests for uploaded/custom company support.

Covers the upload endpoint, custom-company AI drafting, and sandbox campaigns
that mix DB-backed and session-uploaded companies.
"""

import io
import json
import os
import tempfile
import time
from contextlib import asynccontextmanager
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"
os.environ["ALLOWED_ORIGINS"] = "*"

from app.adapters.base import DeliveryResult
from app.companies import Company
from app.database import engine, sync_engine, sync_session_factory
from app.jobs import CampaignJob, JobStatus
from app.mailer import run_campaign_worker
from app.main import app
from app.models import (
    Base,
    CompanyModel,
    DeliveryLog,
    SuppressedEmail,
)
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
        yield client


def _reset_rate_limiter() -> None:
    rate_limiter._uploads.clear()
    rate_limiter._active_jobs_per_ip.clear()
    rate_limiter._campaigns.clear()
    rate_limiter._tests.clear()
    rate_limiter._sandbox_campaigns.clear()
    rate_limiter._active_sandbox_jobs_per_ip.clear()
    rate_limiter._ai.clear()


def _wait_for_terminal(test_client: TestClient, job_id: str, timeout: float = 20.0) -> Dict[str, Any]:
    deadline = time.time() + timeout
    status: Dict[str, Any] = {}
    while time.time() < deadline:
        status = test_client.get(f"/api/campaigns/{job_id}").json()
        if status["status"] in ("completed", "failed", "cancelled"):
            return status
        time.sleep(0.1)
    return status


def _suppress(email: str) -> None:
    with sync_session_factory() as session:
        session.query(SuppressedEmail).filter(SuppressedEmail.email == email).delete()
        session.add(SuppressedEmail(email=email, reason="test"))
        session.commit()


def _build_xlsx(rows):
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def _upload(test_client: TestClient, filename: str, content: bytes, mime: str):
    return test_client.post(
        "/api/companies/upload",
        files={"file": (filename, content, mime)},
    )


def _company_count() -> int:
    with sync_session_factory() as session:
        return session.query(CompanyModel).count()


# ── Upload endpoint ──────────────────────────────────────────────────────────


def test_upload_csv_returns_negative_id_custom_companies(test_client: TestClient):
    _reset_rate_limiter()
    content = (
        "name,email,tech_stack,city\n"
        "Acme Custom,hello@acmecustom.example,Python;Django,Amman\n"
        "Beta Custom,hr@betacustom.example,Go|Rust,Irbid\n"
    ).encode("utf-8")

    before = _company_count()
    response = _upload(test_client, "companies.csv", content, "text/csv")

    assert response.status_code == 200, response.text
    data = response.json()
    assert [c["id"] for c in data["companies"]] == [-1, -2]
    assert all(c["is_custom"] is True for c in data["companies"])
    assert data["companies"][0] == {
        "id": -1,
        "name": "Acme Custom",
        "email": "hello@acmecustom.example",
        "tech_stack": ["Python", "Django"],
        "city": "Amman",
        "is_custom": True,
    }
    assert data["stats"] == {
        "total_rows": 2,
        "valid": 2,
        "invalid": 0,
        "duplicates": 0,
        "skipped_suppressed": 0,
    }
    assert _company_count() == before, "Uploads must not touch the shared companies table"


def test_upload_xlsx_returns_custom_companies(test_client: TestClient):
    _reset_rate_limiter()
    content = _build_xlsx(
        [
            ["Company Name", "HR Email", "Tech Stack", "City"],
            ["Xlsx Custom", "jobs@xlsxcustom.example", "Python,Docker", "Zarqa"],
        ]
    )

    response = _upload(
        test_client,
        "companies.xlsx",
        content,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["stats"]["valid"] == 1
    company = data["companies"][0]
    assert company["id"] == -1
    assert company["name"] == "Xlsx Custom"
    assert company["email"] == "jobs@xlsxcustom.example"
    assert company["tech_stack"] == ["Python", "Docker"]
    assert company["city"] == "Zarqa"


def test_upload_filters_suppressed_emails(test_client: TestClient):
    _reset_rate_limiter()
    _suppress("blocked@upload.example")
    content = (
        "name,email\n"
        "Blocked Co,blocked@upload.example\n"
        "Allowed Co,allowed@upload.example\n"
        "Also Allowed,also@upload.example\n"
    ).encode("utf-8")

    response = _upload(test_client, "companies.csv", content, "text/csv")

    assert response.status_code == 200, response.text
    data = response.json()
    emails = [c["email"] for c in data["companies"]]
    assert emails == ["allowed@upload.example", "also@upload.example"]
    assert data["stats"]["valid"] == 3
    assert data["stats"]["skipped_suppressed"] == 1


def test_upload_rejects_empty_and_corrupted_files(test_client: TestClient):
    _reset_rate_limiter()

    empty = _upload(test_client, "empty.csv", b"", "text/csv")
    assert empty.status_code == 400, empty.text

    corrupted = _upload(
        test_client, "broken.xlsx", b"definitely not a workbook", "application/octet-stream"
    )
    assert corrupted.status_code == 422, corrupted.text


def test_upload_rate_limit_returns_429(test_client: TestClient, monkeypatch):
    _reset_rate_limiter()
    monkeypatch.setattr("app.security.MAX_UPLOADS_PER_IP_PER_HOUR", 2)
    content = b"name,email\nOne,one@ratelimit.example\n"

    first = _upload(test_client, "a.csv", content, "text/csv")
    second = _upload(test_client, "b.csv", content, "text/csv")
    third = _upload(test_client, "c.csv", content, "text/csv")

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert third.status_code == 429, third.text
    assert "uploads per hour" in third.json()["detail"]


# ── AI drafting with a custom company ───────────────────────────────────────


class _FakeAI:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate(self, prompt, schema, system_instruction=None):
        self.calls.append(prompt)
        item = self.responses.pop(0)
        return item, 11


def test_ai_draft_accepts_custom_company(test_client: TestClient, monkeypatch):
    from app.ai.schemas import DraftedEmail, ParsedCV

    parsed = ParsedCV(
        full_name="Rana Demo",
        target_roles=["Backend Engineer"],
        skills=["Python", "PostgreSQL"],
        projects=["Built a booking API"],
    )
    draft = DraftedEmail(
        subject="Python engineer for Acme Custom",
        body="My Python work fits your backend needs.",
        matched_skills=["Python"],
    )
    fake = _FakeAI([draft])
    monkeypatch.setattr("app.ai.pipeline.get_ai_client", lambda: fake)

    _reset_rate_limiter()
    response = test_client.post(
        "/api/ai/draft",
        json={
            "parsed": parsed.model_dump(),
            "custom_company": {
                "name": "Acme Custom",
                "email": "hello@acmecustom.example",
                "tech_stack": ["Python", "Django"],
                "city": "Amman",
            },
            "note": "I admire your work",
            "session_id": "custom-company-session",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["subject"] == draft.subject
    assert "Acme Custom" in fake.calls[0]
    assert "hello@acmecustom.example" in fake.calls[0]


def test_ai_draft_rejects_missing_company_source(test_client: TestClient):
    from app.ai.schemas import ParsedCV

    _reset_rate_limiter()
    response = test_client.post(
        "/api/ai/draft",
        json={
            "parsed": ParsedCV(full_name="Rana Demo").model_dump(),
            "session_id": "missing-company-session",
        },
    )
    assert response.status_code == 400, response.text


# ── Campaigns with custom companies ─────────────────────────────────────────


def _custom_payload(name: str, email: str) -> Dict[str, Any]:
    return {
        "name": name,
        "email": email,
        "tech_stack": ["Python"],
        "city": "Amman",
    }


def test_sandbox_campaign_with_custom_companies(test_client: TestClient):
    _reset_rate_limiter()
    with sync_session_factory() as session:
        before_ids = {row[0] for row in session.query(CompanyModel.id).all()}
        before_logs = session.query(DeliveryLog).count()

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "custom_companies": json.dumps(
                [
                    _custom_payload("Session One", "hr@sessionone.example"),
                    _custom_payload("Session Two", "hr@sessiontwo.example"),
                ]
            ),
            "template_id": "internship",
        },
        files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 2
    job_id = data["job_id"]

    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "completed"

    items = test_client.get(f"/api/sandbox/outbox?job_id={job_id}").json()["items"]
    assert len(items) == 2
    assert {item["recipient_email"] for item in items} == {
        "hr@sessionone.example",
        "hr@sessiontwo.example",
    }
    assert all(item["company_id"] is None for item in items)
    assert {item["company_name"] for item in items} == {"Session One", "Session Two"}

    with sync_session_factory() as session:
        after_ids = {row[0] for row in session.query(CompanyModel.id).all()}
        after_logs = session.query(DeliveryLog).count()

    assert after_ids == before_ids, "Custom uploads must never insert into companies"
    assert after_logs == before_logs, "Sandbox sends must not write live delivery logs"


def test_sandbox_campaign_merges_db_and_custom_companies(test_client: TestClient):
    _reset_rate_limiter()
    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "company_ids": "10",
            "custom_companies": json.dumps(
                [_custom_payload("Merged Custom", "hr@mergedcustom.example")]
            ),
            "template_id": "internship",
        },
        files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 2
    job_id = data["job_id"]

    status = _wait_for_terminal(test_client, job_id)
    assert status["status"] == "completed"

    items = test_client.get(f"/api/sandbox/outbox?job_id={job_id}").json()["items"]
    assert len(items) == 2
    by_email = {item["recipient_email"]: item for item in items}
    assert by_email["hr@mergedcustom.example"]["company_id"] is None
    assert by_email["team@quartzpeak.example"]["company_id"] == 10


def test_campaign_filters_suppressed_custom_companies(test_client: TestClient):
    _reset_rate_limiter()
    _suppress("blocked@campaign.example")

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "mode": "sandbox",
            "name": "Layla Haddad",
            "role": "Junior IT",
            "custom_companies": json.dumps(
                [_custom_payload("Blocked Campaign", "blocked@campaign.example")]
            ),
            "template_id": "internship",
        },
        files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
    )

    assert response.status_code == 400, response.text


# ── Worker invariants for custom companies ──────────────────────────────────


class _FakeAdapter:
    name = "fake"

    def __init__(self):
        self.calls = []

    def send(self, recipient_email, subject, body, cv_bytes, cv_filename, metadata=None):
        self.calls.append((recipient_email, metadata))
        return DeliveryResult(success=True, status="sent", attempts=1, metadata=metadata)

    def close(self):
        return None


def test_worker_rechecks_suppression_for_custom_company():
    _suppress("late-suppressed@custom.example")
    adapter = _FakeAdapter()
    job = CampaignJob("custom-worker", "127.0.0.1", 1, mode="sandbox")

    run_campaign_worker(
        job,
        "demo@reachtech.local",
        adapter,
        {
            "template_id": "internship",
            "name": "Layla",
            "role": "IT",
            "academic_background": "",
            "phone": "",
            "portfolio_url": "",
            "custom_note": "",
        },
        [
            Company(
                -1,
                "Late Suppressed",
                "late-suppressed@custom.example",
                is_custom=True,
            )
        ],
        b"%PDF-1.4 x",
        "cv.pdf",
    )

    assert adapter.calls == [], "A custom recipient suppressed before dispatch must be skipped"
    assert job.status == JobStatus.completed
    assert job.failed == 1
