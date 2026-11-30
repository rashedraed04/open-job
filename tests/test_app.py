"""Automated test suite for CV Email Automation Web App.

Uses a temporary file-based SQLite database so tests are isolated
and do not pollute the production DB.
"""

import os
import tempfile
import time
from unittest.mock import MagicMock, patch

import pytest

# ── Override DATABASE_URL BEFORE any app module import ───────────────────────
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"
os.environ["ALLOWED_ORIGINS"] = "*"  # relax for tests

from fastapi.testclient import TestClient

from app.main import app
from app.security import PDFValidationError, rate_limiter, validate_pdf_content
from app.seed import seed_companies_from_csv
from app.templates_engine import render_email

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"


def _reset_rate_limiter():
    rate_limiter._active_jobs_per_ip.clear()
    rate_limiter._campaigns.clear()
    rate_limiter._tests.clear()
    rate_limiter._sandbox_campaigns.clear()
    rate_limiter._active_sandbox_jobs_per_ip.clear()
    rate_limiter._ai.clear()


# ── Use a session-scoped fixture so the lifespan runs once ───────────────────

@pytest.fixture(scope="session")
def test_client():
    """Create a TestClient with lifespan (creates tables + seeds)."""
    with TestClient(app) as c:
        yield c


# ── 1. Seeding ───────────────────────────────────────────────────────────────

def test_seed_companies_loaded(test_client):
    """After startup the companies table should contain 61 valid rows."""
    res = test_client.get("/api/companies")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 61
    assert len(data["companies"]) == 61


def test_seed_idempotent(test_client):
    """Running the seeder again must not create duplicate rows."""
    import asyncio
    before = test_client.get("/api/companies").json()["total"]
    loop = asyncio.new_event_loop()
    loop.run_until_complete(seed_companies_from_csv())
    loop.close()
    after = test_client.get("/api/companies").json()["total"]
    assert after == before


# ── 2. Template rendering & safety ──────────────────────────────────────────

def test_template_rendering_and_safety():
    subject, body = render_email(
        template_id="internship",
        name="John Doe {test}",
        role="Frontend & Flutter",
        academic_background="4th Year CS Student\r\nNewline injection attempt",
        company="Tech Corp",
        phone="0791234567",
        portfolio_url="https://github.com/johndoe",
        custom_note="I built an open source library."
    )
    assert "Internship Opportunity Inquiry" in subject
    assert "John Doe {test}" in subject
    assert "\r" not in subject
    assert "\n" not in subject
    assert "Dear Hiring Team at Tech Corp," in body
    assert "Frontend & Flutter" in body
    assert "0791234567" in body
    assert "https://github.com/johndoe" in body
    assert "I built an open source library." in body


# ── 3. PDF validation ───────────────────────────────────────────────────────

def test_pdf_validation():
    filename = validate_pdf_content(VALID_PDF, "My Resume (2026).pdf")
    assert filename.endswith(".pdf")
    assert "(" not in filename

    with pytest.raises(PDFValidationError, match="empty"):
        validate_pdf_content(b"", "resume.pdf")

    with pytest.raises(PDFValidationError, match="not a valid PDF"):
        validate_pdf_content(b"NOT_A_PDF_FILE_HEADER", "fake.pdf")

    huge_pdf = b"%PDF-1.4 " + (b"0" * (6 * 1024 * 1024))
    with pytest.raises(PDFValidationError, match="too large"):
        validate_pdf_content(huge_pdf, "huge.pdf")


# ── 4. Health + companies API ────────────────────────────────────────────────

def test_api_health(test_client):
    res = test_client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"
    assert data["companies_loaded"] == 61


def test_api_companies(test_client):
    res = test_client.get("/api/companies")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 61
    assert len(data["companies"]) == 61
    assert len(data["templates"]) == 3


# ── 5. Preview ───────────────────────────────────────────────────────────────

def test_api_preview(test_client):
    res = test_client.post("/api/preview", json={
        "template_id": "internship",
        "name": "Sarah",
        "role": "Data Analyst",
        "academic_background": "CS Senior",
        "company_name": "Northstar Labs"
    })
    assert res.status_code == 200
    data = res.json()
    assert "Sarah" in data["subject"]
    assert "Northstar Labs" in data["body"]


# ── 6. Test email ────────────────────────────────────────────────────────────

@patch("smtplib.SMTP")
def test_api_test_email(mock_smtp, test_client):
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    response = test_client.post(
        "/api/test-email",
        data={
            "sender_email": "testapplicant@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            "name": "Test Applicant",
            "role": "QA Engineer",
            "academic_background": "CS Grad",
            "phone": "0790000000",
            "portfolio_url": "",
            "template_id": "internship",
            "custom_note": ""
        },
        files={
            "cv_file": ("test_cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert "testapplicant@gmail.com" in data["message"]


# ── 7. Campaign start, cancel, SSE stream ───────────────────────────────────

@patch("smtplib.SMTP")
def test_api_campaign_start_and_cancel(mock_smtp, test_client):
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "sender@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            "name": "Sender Name",
            "role": "Backend Engineer",
            "academic_background": "SWE Senior",
            "company_ids": "1,2,3,4,5",
            "template_id": "internship"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    assert response.status_code == 200
    data = response.json()
    assert "job_id" in data
    assert data["total"] == 5
    job_id = data["job_id"]

    cancel_res = test_client.post(f"/api/campaigns/{job_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["success"] is True

    status_res = test_client.get(f"/api/campaigns/{job_id}")
    assert status_res.status_code == 200
    assert status_res.json()["status"] == "cancelled"


@patch("smtplib.SMTP")
def test_api_campaign_stream(mock_smtp, test_client):
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "streamer@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            "name": "Streamer",
            "role": "Fullstack",
            "company_ids": "1",
            "template_id": "internship"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    job_id = response.json()["job_id"]

    with test_client.stream("GET", f"/api/campaigns/{job_id}/stream") as stream:
        lines = []
        for line in stream.iter_lines():
            if line:
                lines.append(line)
            if "finished" in line:
                break
        assert any("init" in line for line in lines)


# ── 8. Opt-out suppression ──────────────────────────────────────────────────

def test_opt_out_basic(test_client):
    """POST opt-out → 200, email recorded."""
    res = test_client.post("/api/public/opt-out", json={
        "email": "hello@northstarlabs.example",
        "reason": "No longer interested"
    })
    assert res.status_code == 200
    assert res.json()["success"] is True


def test_opt_out_hides_company(test_client):
    """After opting out, the company disappears from /api/companies."""
    # Ensure Northstar Labs is opted out (may already be from previous test)
    test_client.post("/api/public/opt-out", json={"email": "hello@northstarlabs.example"})

    companies = test_client.get("/api/companies").json()
    emails = [c["email"] for c in companies["companies"]]
    assert "hello@northstarlabs.example" not in emails
    # Total should be less than 61 (at least Northstar is suppressed,
    # and Cedar Byte may also be suppressed from other tests if order varies)
    assert companies["total"] < 61


def test_opt_out_duplicate_is_safe(test_client):
    """Opting out the same email twice is idempotent (no error)."""
    res = test_client.post("/api/public/opt-out", json={"email": "hello@northstarlabs.example"})
    assert res.status_code == 200


def test_opt_out_invalid_email(test_client):
    res = test_client.post("/api/public/opt-out", json={"email": "not-an-email"})
    assert res.status_code == 400


# ── 9. Suppressed email skipped at route level ──────────────────────────────

@patch("smtplib.SMTP")
def test_suppressed_email_filtered_from_campaign(mock_smtp, test_client):
    """If a company is suppressed, it's filtered out of company selection."""
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    # Suppress company id=2 (Cedar Byte)
    test_client.post("/api/public/opt-out", json={"email": "careers@cedarbyte.example"})

    # Try campaign with only suppressed company
    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "supptest@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            "name": "Supp Test",
            "role": "Dev",
            "company_ids": "2",
            "template_id": "internship"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    # Company id=2 should be filtered out → no companies selected
    assert response.status_code == 400


# ── 10. Cooldown / dedup blocking ───────────────────────────────────────────

@patch("smtplib.SMTP")
def test_duplicate_send_blocked_within_cooldown(mock_smtp, test_client):
    """
    After successfully sending to a recipient, a second campaign to the
    same recipient from the same sender within the cooldown window should
    skip that recipient.
    """
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    # Use company id=10 (Quartz Peak), which should not be suppressed
    sender = "cooldown@gmail.com"

    # First campaign — should send successfully
    res1 = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": sender,
            "app_password": "abcd efgh ijkl mnop",
            "name": "CD Tester",
            "role": "Dev",
            "company_ids": "10",
            "template_id": "internship"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    assert res1.status_code == 200
    job_id_1 = res1.json()["job_id"]

    # Wait for the worker to finish
    for _ in range(50):
        st = test_client.get(f"/api/campaigns/{job_id_1}").json()
        if st["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)

    status_1 = test_client.get(f"/api/campaigns/{job_id_1}").json()
    assert status_1["sent"] == 1, f"First campaign: expected sent=1, got {status_1}"

    # Second campaign — same sender, same recipient
    _reset_rate_limiter()
    res2 = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": sender,
            "app_password": "abcd efgh ijkl mnop",
            "name": "CD Tester",
            "role": "Dev",
            "company_ids": "10",
            "template_id": "internship"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    assert res2.status_code == 200
    job_id_2 = res2.json()["job_id"]

    # Wait for second worker
    for _ in range(50):
        st = test_client.get(f"/api/campaigns/{job_id_2}").json()
        if st["status"] in ("completed", "failed"):
            break
        time.sleep(0.2)

    status_2 = test_client.get(f"/api/campaigns/{job_id_2}").json()
    # Second campaign should have 0 sent, 1 failed (skipped due to cooldown)
    assert status_2["sent"] == 0, f"Second campaign: expected sent=0, got {status_2}"
    assert status_2["failed"] == 1, f"Second campaign: expected failed=1, got {status_2}"


# ── 11. Seeder validation ───────────────────────────────────────────────────

def test_seed_skips_invalid_and_duplicate_rows(tmp_path, monkeypatch, test_client):
    """Invalid emails, blank names, and duplicate emails must be ignored."""
    csv_path = tmp_path / "companies.csv"
    csv_path.write_text(
        "name,email\n"
        "Duplicate Co,hello@northstarlabs.example\n"   # already seeded
        "Duplicate Again,HELLO@NORTHSTARLABS.EXAMPLE\n"  # same email, different case
        "Bad Email,not-an-email\n"          # no @
        "No Email,\n"                        # missing email
        ",\n",                               # empty row
        encoding="utf-8",
    )
    monkeypatch.setattr("app.seed.COMPANIES_CSV_PATH", csv_path)

    before = test_client.get("/api/companies").json()["total"]

    import asyncio
    loop = asyncio.new_event_loop()
    try:
        attempted = loop.run_until_complete(seed_companies_from_csv())
    finally:
        loop.close()

    # Only the structurally valid duplicate is attempted; the rest are skipped.
    assert attempted == 1
    after = test_client.get("/api/companies").json()["total"]
    assert after == before, "Seeding must not duplicate existing companies"


# ── 12. Opt-out normalisation ───────────────────────────────────────────────

def test_opt_out_normalizes_and_suppresses(test_client):
    """Mixed-case / padded emails are normalised and excluded from listings."""
    res = test_client.post(
        "/api/public/opt-out",
        json={"email": "  HELLO@LUMENGRID.EXAMPLE ", "reason": "bounce"},
    )
    assert res.status_code == 200

    emails = [c["email"] for c in test_client.get("/api/companies").json()["companies"]]
    assert "hello@lumengrid.example" not in emails


# ── 13. CORS origin parsing ─────────────────────────────────────────────────

def test_allowed_origins_parser_trims_and_drops_blanks():
    from app.config import _parse_origins

    assert _parse_origins(" http://a.test , ,http://b.test ") == [
        "http://a.test",
        "http://b.test",
    ]
    assert _parse_origins("") == []


# ── 14. AI pipeline endpoints ───────────────────────────────────────────────

def _ai_pdf(*lines: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 18
    data = doc.tobytes()
    doc.close()
    return data


class _FakeAI:
    """Minimal Gemini stand-in; responses are Pydantic models."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate(self, prompt, schema, system_instruction=None):
        self.calls.append(prompt)
        item = self.responses.pop(0)
        return item, 11


def test_cv_parse_endpoint_extracts_and_caches(test_client, monkeypatch):
    from app.ai.pipeline import PARSE_CACHE
    from app.ai.schemas import ParsedCV

    PARSE_CACHE.clear()
    parsed = ParsedCV(
        full_name="Rana Demo",
        target_roles=["Backend Engineer"],
        skills=["Python", "PostgreSQL"],
        projects=["Built a booking API"],
        education=["BSc Computer Science"],
        links=["https://github.com/rana"],
    )
    fake = _FakeAI([parsed])
    monkeypatch.setattr("app.ai.pipeline.get_ai_client", lambda: fake)

    pdf = _ai_pdf(
        "Rana Demo",
        "Backend Engineer with Python and PostgreSQL experience.",
        "Built a booking API for a local startup.",
    )

    first = test_client.post(
        "/api/cv/parse", files={"cv_file": ("rana.pdf", pdf, "application/pdf")}
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["parsed"]["full_name"] == "Rana Demo"
    assert first_data["cached"] is False

    second = test_client.post(
        "/api/cv/parse", files={"cv_file": ("rana.pdf", pdf, "application/pdf")}
    )
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert second.json()["cv_hash"] == first_data["cv_hash"]
    assert len(fake.calls) == 1


def test_cv_parse_rejects_scanned_pdf(test_client):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    blank_pdf = doc.tobytes()
    doc.close()

    res = test_client.post(
        "/api/cv/parse",
        files={"cv_file": ("scan.pdf", blank_pdf, "application/pdf")},
    )
    assert res.status_code == 422
    assert "scanned" in res.json()["detail"].lower()


def test_ai_draft_endpoint_returns_validated_shape(test_client, monkeypatch):
    from app.ai.schemas import DraftedEmail, ParsedCV

    parsed = ParsedCV(
        full_name="Rana Demo",
        target_roles=["Backend Engineer"],
        skills=["Python", "PostgreSQL"],
        projects=["Built a booking API"],
    )
    draft = DraftedEmail(
        subject="Python engineer for Northstar Labs",
        body="My Python and PostgreSQL work on a booking API fits your backend needs.",
        matched_skills=["Python", "PostgreSQL"],
    )
    fake = _FakeAI([draft])
    monkeypatch.setattr("app.ai.pipeline.get_ai_client", lambda: fake)

    res = test_client.post(
        "/api/ai/draft",
        json={
            "parsed": parsed.model_dump(),
            "company_id": 1,
            "note": "I like your open-source work",
            "session_id": "test-session",
        },
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["subject"] == draft.subject
    assert data["body"] == draft.body
    assert data["matched_skills"] == ["Python", "PostgreSQL"]


# ── 15. AI human-in-the-loop UI ─────────────────────────────────────────────

def test_index_exposes_ai_draft_workflow(test_client):
    html = test_client.get("/").text
    assert 'id="aiPanel"' in html
    assert "Generate AI Draft" in html
    assert "ai_drafts" in html


def test_cv_parse_uses_deterministic_mock_without_api_key(test_client, monkeypatch):
    import app.ai.gemini as gemini
    from app.ai.pipeline import PARSE_CACHE
    from app.sandbox import build_sample_cv_pdf

    monkeypatch.setattr(gemini, "AI_MOCK_MODE", True)
    monkeypatch.setattr(gemini, "_client", None)
    PARSE_CACHE.clear()

    res = test_client.post(
        "/api/cv/parse",
        files={
            "cv_file": ("demo.pdf", build_sample_cv_pdf(), "application/pdf")
        },
    )
    assert res.status_code == 200, res.text
    parsed = res.json()["parsed"]
    assert parsed["full_name"]
    assert any(skill.lower() == "python" for skill in parsed["skills"])


# ── 16. Database health probe ───────────────────────────────────────────────

def test_health_db_reports_connected(test_client):
    res = test_client.get("/health/db")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "db": "connected"}


def test_health_db_returns_503_when_database_is_down(test_client, monkeypatch):
    import app.main as main

    class BrokenEngine:
        def connect(self):
            raise RuntimeError("database is unreachable")

    monkeypatch.setattr(main, "engine", BrokenEngine())

    res = test_client.get("/health/db")
    assert res.status_code == 503
    assert res.json()["detail"]


# ── 17. Startup schema creation is SQLite-only ──────────────────────────────

def test_lifespan_skips_create_all_outside_sqlite(monkeypatch):
    import app.main as main

    calls = []
    monkeypatch.setattr(main, "DATABASE_IS_SQLITE", False, raising=False)
    # Other test modules replace the global lifespan context; assert against
    # the production lifespan explicitly.
    monkeypatch.setattr(main.app.router, "lifespan_context", main.lifespan)
    monkeypatch.setattr(
        main.Base.metadata, "create_all", lambda *a, **k: calls.append(1)
    )

    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200

    assert calls == [], "PostgreSQL deployments must rely on Alembic, not create_all"
