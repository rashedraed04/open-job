"""Automated test suite for OpenJobJo Web App.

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
from app.templates_engine import cv_attachment_name, render_for_company, sanitize_single_line

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"

CONSENT = {"consent": "true"}

# One reviewed email, as the UI submits it after step 2.
EMAIL = {
    "subject": "Junior backend application: Python, Sender Name",
    "body": (
        "Dear {company} team,\n\n"
        "Most recently, I built a booking API in Python that two faculties use.\n\n"
        "A junior backend role at {company} is what I'm looking for. "
        "The attached CV has the details.\n\nThanks,\nSender Name"
    ),
    "sender_name": "Sender Name",
}


def _reset_rate_limiter():
    rate_limiter._active_jobs_per_ip.clear()
    rate_limiter._campaigns.clear()
    rate_limiter._sandbox_campaigns.clear()
    rate_limiter._active_sandbox_jobs_per_ip.clear()
    rate_limiter._ai.clear()
    rate_limiter._lints.clear()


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


# ── 2. Placeholder rendering & header safety ────────────────────────────────

def test_render_for_company_and_header_sanitising():
    assert render_for_company("Dear {company} team, {company}!", "Tech Corp") == "Dear Tech Corp team, Tech Corp!"
    # Only {company} is a placeholder; anything else is left for the checker to block.
    assert render_for_company("{name}", "Tech Corp") == "{name}"
    assert sanitize_single_line("Hello\r\nBcc: victim@example.com") == "Hello Bcc: victim@example.com"
    assert cv_attachment_name("Layla Haddad") == "Layla_Haddad_CV.pdf"
    assert cv_attachment_name("", fallback="cv.pdf") == "cv.pdf"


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


def test_api_health_answers_head_for_uptime_monitors(test_client):
    """UptimeRobot's free monitors send HEAD; a 405 would read as downtime."""
    res = test_client.head("/health")
    assert res.status_code == 200


def test_api_companies(test_client):
    res = test_client.get("/api/companies")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 61
    assert len(data["companies"]) == 61
    assert {"id", "name", "email", "city"} <= set(data["companies"][0])


def test_api_config_describes_the_flow(test_client):
    data = test_client.get("/api/config").json()
    assert data["company_count"] == 61
    assert data["word_limit"] == 170
    assert [t["id"] for t in data["tones"]] == ["concise", "warm", "formal"]
    assert {"min", "max"} <= set(data["send_delay"])
    assert data["oauth"]["connected"] is False


# ── 7. Campaign start, cancel, SSE stream ───────────────────────────────────

@patch("smtplib.SMTP")
def test_api_campaign_start_and_cancel(mock_smtp, test_client, smtp_enabled):
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "sender@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            **EMAIL,
            "company_ids": "1,2,3,4,5"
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
def test_api_campaign_stream(mock_smtp, test_client, smtp_enabled):
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "streamer@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            **EMAIL,
            "company_ids": "1"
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


# ── 8. Suppression (block list is owner-managed; no public endpoint) ──────

def _suppress(email: str) -> None:
    from app.database import sync_session_factory
    from app.models import SuppressedEmail

    with sync_session_factory() as session:
        session.query(SuppressedEmail).filter(SuppressedEmail.email == email).delete()
        session.add(SuppressedEmail(email=email, reason="test"))
        session.commit()


def test_public_opt_out_endpoint_is_gone(test_client):
    """Anyone could block any address through it, so it was removed."""
    res = test_client.post("/api/public/opt-out", json={"email": "hello@northstarlabs.example"})
    assert res.status_code in (404, 405)


def test_suppressed_company_hidden_from_listing(test_client):
    _suppress("hello@northstarlabs.example")
    emails = [c["email"] for c in test_client.get("/api/companies").json()["companies"]]
    assert "hello@northstarlabs.example" not in emails


# ── 9. Suppressed email skipped at route level ──────────────────────────────

@patch("smtplib.SMTP")
def test_suppressed_email_filtered_from_campaign(mock_smtp, test_client, smtp_enabled):
    """If a company is suppressed, it's filtered out of company selection."""
    _reset_rate_limiter()
    mock_server = MagicMock()
    mock_smtp.return_value = mock_server

    # Suppress company id=2 (Cedar Byte)
    _suppress("careers@cedarbyte.example")

    # Try campaign with only suppressed company
    response = test_client.post(
        "/api/campaigns/start",
        data={
            "sender_email": "supptest@gmail.com",
            "app_password": "abcd efgh ijkl mnop",
            **EMAIL,
            "company_ids": "2"
        },
        files={
            "cv_file": ("cv.pdf", VALID_PDF, "application/pdf")
        }
    )
    # Company id=2 should be filtered out → no companies selected
    assert response.status_code == 400


# ── 10. Cooldown / dedup blocking ───────────────────────────────────────────

@patch("smtplib.SMTP")
def test_duplicate_send_blocked_within_cooldown(mock_smtp, test_client, smtp_enabled):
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
            **EMAIL,
            "company_ids": "10"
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
            **EMAIL,
            "company_ids": "10"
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
    # Second campaign: nothing sent, the recipient is skipped (not failed).
    assert status_2["sent"] == 0, f"Second campaign: expected sent=0, got {status_2}"
    assert status_2["skipped"] == 1, f"Second campaign: expected skipped=1, got {status_2}"
    assert status_2["failed"] == 0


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
        "/api/cv/parse", data=CONSENT, files={"cv_file": ("rana.pdf", pdf, "application/pdf")}
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["parsed"]["full_name"] == "Rana Demo"
    assert first_data["cached"] is False

    second = test_client.post(
        "/api/cv/parse", data=CONSENT, files={"cv_file": ("rana.pdf", pdf, "application/pdf")}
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
        data=CONSENT,
        files={"cv_file": ("scan.pdf", blank_pdf, "application/pdf")},
    )
    assert res.status_code == 422
    assert "scanned" in res.json()["detail"].lower()


def test_ai_email_endpoint_returns_checked_email(test_client, monkeypatch):
    from app.ai.schemas import DraftedEmail, ParsedCV

    _reset_rate_limiter()
    parsed = ParsedCV(
        full_name="Rana Demo",
        email="rana@example.com",
        target_roles=["Backend Engineer"],
        skills=["Python", "PostgreSQL"],
        projects=["Built a booking API used by two faculties"],
    )
    draft = DraftedEmail(
        subject="Junior backend application: Python, Rana Demo",
        body=(
            "Most recently, I built a booking API used by two faculties, in Python and PostgreSQL.\n\n"
            "A junior backend role at {company} is what I'm looking for. The attached CV has the details."
        ),
        skills_mentioned=["Python", "PostgreSQL"],
    )
    fake = _FakeAI([draft])
    monkeypatch.setattr("app.ai.pipeline.get_ai_client", lambda: fake)

    res = test_client.post(
        "/api/ai/email",
        json={"parsed": parsed.model_dump(), "tone": "warm", "goal": "junior", "consent": True},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["source"] == "ai"
    assert data["body"].startswith("Hello {company} team,")
    assert data["body"].rstrip().endswith("rana@example.com")
    assert not [i for i in data["lint"]["issues"] if i["severity"] != "warn"]
    assert {f["text"] for f in data["facts"]} >= {"Python", "PostgreSQL"}
    assert "Tone: Warm" in fake.calls[0]


def test_lint_endpoint_highlights_slop(test_client):
    _reset_rate_limiter()
    body = "Dear {company} team,\n\nI hope this email finds you well. I am passionate about Kubernetes."
    res = test_client.post(
        "/api/email/lint",
        json={"subject": "Application", "body": body,
              "parsed": {"full_name": "Rana", "skills": ["Python"]}},
    )
    assert res.status_code == 200
    report = res.json()
    codes = {i["code"] for i in report["issues"]}
    assert {"generic_opening", "ungrounded_skill"} <= codes
    k = next(i for i in report["issues"] if i["code"] == "ungrounded_skill")
    assert body[k["start"]:k["end"]] == "Kubernetes"
    assert report["score"] < 70


def test_lint_endpoint_rejects_huge_payloads(test_client):
    _reset_rate_limiter()
    res = test_client.post("/api/email/lint", json={"subject": "s", "body": "x" * 9000})
    assert res.status_code == 413


def test_campaign_refuses_template_leftovers(test_client):
    _reset_rate_limiter()
    res = test_client.post(
        "/api/campaigns/start",
        data={"subject": "Application", "body": "Dear [Company Name],\n\nRegards,\n[Your Name]",
              "mode": "sandbox", "company_ids": "3"},
    )
    assert res.status_code == 400
    assert "[Company Name]" in res.json()["detail"]


def test_removed_endpoints_are_gone(test_client):
    assert test_client.post("/api/preview", json={}).status_code in (404, 405)
    assert test_client.post("/api/test-email").status_code in (404, 405)
    assert test_client.post("/api/ai/draft", json={}).status_code in (404, 405)


def test_client_ip_ignores_spoofed_forwarded_for():
    """Only the right-most X-Forwarded-For hop (added by our proxy) counts, so
    a client cannot dodge rate limits by inventing addresses."""
    from starlette.requests import Request

    from app.main import get_client_ip

    def make(xff):
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        return Request({"type": "http", "headers": headers, "client": ("10.0.0.9", 1234)})

    assert get_client_ip(make("6.6.6.6, 203.0.113.7")) == "203.0.113.7"
    assert get_client_ip(make("203.0.113.7")) == "203.0.113.7"
    assert get_client_ip(make("")) == "10.0.0.9"


# ── 15. UI ──────────────────────────────────────────────────────────────────

def test_privacy_page_covers_what_google_review_checks(test_client):
    resp = test_client.get("/privacy")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    page = resp.text
    assert "__ASSET_VERSION__" not in page
    for phrase in ("gmail.send", "Limited Use", "Disconnect", "myaccount.google.com/permissions"):
        assert phrase in page, phrase


def test_index_wires_the_three_step_flow(test_client):
    html = test_client.get("/").text
    for hook in ('data-step="1"', 'data-step="2"', 'data-step="3"', "/static/app.js", "/static/app.css"):
        assert hook in html, hook

    script = test_client.get("/static/app.js")
    assert script.status_code == 200
    for endpoint in ("/api/cv/parse", "/api/ai/email", "/api/email/lint",
                     "/api/campaigns/start", "/api/oauth/google/status", "/api/sandbox/outbox"):
        assert endpoint in script.text, endpoint
    # Untrusted text (CV content, company names) never goes through innerHTML.
    assert "innerHTML = data" not in script.text

    assert test_client.get("/static/fonts/inter-latin-var.woff2").status_code == 200
    assert 'href="/privacy"' in html
    for page in (html, script.text):
        assert "I hope this email finds you well" not in page


def test_dark_is_the_default_theme_and_a_saved_choice_wins(test_client):
    for path in ("/", "/privacy", "/terms"):
        page = test_client.get(path).text
        assert '<html lang="en" data-theme="dark">' in page, path
        assert 'localStorage.getItem("ojj-theme")' in page, path
        assert 'if (t !== "light") t = "dark";' in page, path
        # The system setting must not decide the theme.
        assert "prefers-color-scheme" not in page, path
    assert "prefers-color-scheme" not in test_client.get("/static/app.js").text


def test_background_is_wired_on_every_page(test_client):
    for path in ("/", "/privacy", "/terms"):
        page = test_client.get(path).text
        assert 'id="lightfall"' in page, path
        assert "/static/lightfall.js?v=" in page, path
    script = test_client.get("/static/lightfall.js")
    assert script.status_code == 200
    # Visitors who ask for less motion get a still frame, not an animation.
    assert "(prefers-reduced-motion: reduce)" in script.text


def test_cv_parse_uses_deterministic_mock_without_api_key(test_client, monkeypatch):
    import app.ai.gemini as gemini
    from app.ai.pipeline import PARSE_CACHE
    from app.sandbox import build_sample_cv_pdf

    monkeypatch.setattr(gemini, "AI_MOCK_MODE", True)
    monkeypatch.setattr(gemini, "_client", None)
    PARSE_CACHE.clear()

    res = test_client.post(
        "/api/cv/parse",
        data=CONSENT,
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
