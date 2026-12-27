"""Privacy law and production-safety rules: legal pages, consent, retention,
opt-outs and the App Password switch (Jordan's PDPL, Law 24 of 2023)."""

import asyncio
import re
import tempfile
import time
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.main as main
from app import config, legal, retention, suppress
from app.ai.cache import TTLCache
from app.database import sync_engine, sync_session_factory
from app.models import (
    Base,
    Campaign,
    DeliveryLog,
    OAuthToken,
    SandboxOutbox,
    SuppressedEmail,
    utc_now,
)
from app.sandbox import build_sample_cv_pdf
from app.security import rate_limiter

Base.metadata.create_all(sync_engine)

EMAIL = {
    "subject": "Internship application: Python, Layla Haddad",
    "body": "Dear {company} team,\n\nMost recently, I built a booking API.\n\nThanks,\nLayla Haddad",
    "sender_name": "Layla Haddad",
    "custom_companies": '[{"name": "Isolated Co", "email": "jobs@isolated.example"}]',
}


@pytest.fixture
def client():
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _fresh_limits():
    for records in (rate_limiter._ai, rate_limiter._campaigns, rate_limiter._active_jobs_per_ip):
        records.clear()


# ── Legal pages ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_legal_pages_are_bilingual_and_fully_filled_in(client, monkeypatch, path):
    monkeypatch.setattr(config, "OPERATOR_NAME", "Test <Operator>")
    monkeypatch.setattr(config, "PRIVACY_CONTACT_EMAIL", "privacy@operator.example")
    res = client.get(path)
    assert res.status_code == 200
    page = res.text
    assert 'lang="en"' in page and 'lang="ar" dir="rtl"' in page
    assert "{{" not in page and "__ASSET_VERSION__" not in page
    assert "mailto:privacy@operator.example" in page
    # Operator details are configuration, not trusted markup.
    assert "Test &lt;Operator&gt;" in page and "<Operator>" not in page
    assert "not a licensed recruitment or employment agency" in page
    assert "وليس مكتب توظيف" in page or "ليس مكتب توظيف" in page


def test_privacy_policy_makes_the_required_disclosures(client):
    page = client.get("/privacy").text
    for phrase in (
        "Gemini", "Render", "Supabase", "outside Jordan", "خارج الأردن",
        "Withdraw your consent", "Erase", "Object", "Correct", "Access",
        "15 working days", "10 working days", 'id="opt-out"', 'id="opt-out-ar"',
    ):
        assert phrase in page, phrase


def test_the_job_match_is_disclosed_in_both_languages(client):
    page = client.get("/privacy").text
    # The old promise stopped being true when the match score arrived.
    assert "score you" not in page and "ولا نقيّمك" not in page
    for phrase in (
        "shows a match score", "نسبة التطابق", "A job post you paste", "إعلان الوظيفة الذي تلصقه",
        "work experience", "الخبرة العملية", "any job post you paste", "وأي إعلان وظيفة تلصقه",
    ):
        assert phrase in page, phrase
    index = client.get("/").text
    assert "compares it with a job post if I paste one" in index and "إعلان الوظيفة إن ألصقته" in index
    assert "copy and send yourself" in client.get("/terms").text


def test_policy_periods_follow_the_configuration(client, monkeypatch):
    monkeypatch.setattr(config, "SEND_COOLDOWN_DAYS", 45)
    monkeypatch.setattr(config, "AI_PARSE_CACHE_TTL_SECONDS", 7200)
    page = client.get("/privacy").text
    assert "45 days" in page and "45 يومًا" in page
    assert "2 hours, in server memory only" in page


def test_gemini_disclosure_follows_the_billing_flag(client, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_BILLING_ENABLED", False)
    assert "human reviewers may read it" in client.get("/privacy").text
    monkeypatch.setattr(config, "GEMINI_BILLING_ENABLED", True)
    assert "human reviewers may read it" not in client.get("/privacy").text


def test_terms_put_uploaded_lists_on_the_user(client):
    page = client.get("/terms").text
    assert "you alone are legally responsible for it" in page
    assert "فأنت وحدك المسؤول عنها قانونيًا" in page


@pytest.mark.parametrize("seconds, english, arabic", [
    (86400, "24 hours", "24 ساعة"),
    (30 * 86400, "30 days", "30 يومًا"),
    (2 * 86400, "2 days", "يومين"),
    (600, "10 minutes", "10 دقائق"),
    (3600, "1 hour", "ساعة واحدة"),
])
def test_periods_read_naturally_in_both_languages(seconds, english, arabic):
    assert legal.format_period(seconds) == {"EN": english, "AR": arabic}


def test_index_links_the_policies_and_leaves_consent_unticked(client):
    page = client.get("/").text
    footer = page[page.index('<footer class="footer">'):]
    for link in ('href="/privacy"', 'href="/terms"', 'href="/privacy#opt-out"'):
        assert link in footer, link
    for box in ("cvConsent", "gmailConsent"):
        tag = re.search(rf'<input[^>]*id="{box}"[^>]*>', page).group(0)
        assert "checked" not in tag, box


# ── Consent ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("form", [{}, {"consent": "false"}])
def test_cv_is_not_parsed_without_consent(client, monkeypatch, form):
    def never(*args, **kwargs):
        raise AssertionError("the CV was processed without consent")

    monkeypatch.setattr(main, "parse_cv_bytes", never)
    res = client.post(
        "/api/cv/parse", data=form,
        files={"cv_file": ("cv.pdf", build_sample_cv_pdf(), "application/pdf")},
    )
    assert res.status_code == 400
    assert "consent" in res.json()["detail"].lower()


def test_email_is_not_written_without_consent(client, monkeypatch):
    """A saved draft can reach the AI without a parse, so it is checked too."""
    def never(*args, **kwargs):
        raise AssertionError("CV details reached the AI without consent")

    monkeypatch.setattr(main, "write_email", never)
    res = client.post("/api/ai/email", json={"parsed": {"full_name": "Layla Haddad"}})
    assert res.status_code == 400


def test_gmail_sign_in_does_not_start_without_consent(client, monkeypatch):
    for name, value in {
        "GMAIL_OAUTH_ENABLED": True, "GOOGLE_OAUTH_CLIENT_ID": "id",
        "GOOGLE_OAUTH_CLIENT_SECRET": "secret", "TOKEN_ENCRYPTION_KEY": "key",
    }.items():
        monkeypatch.setattr(config, name, value)
    for query in ("", "?consent=0"):
        res = client.get(f"/api/oauth/google/login{query}", follow_redirects=False)
        assert res.status_code == 400
        assert "location" not in res.headers and not res.cookies
    res = client.get("/api/oauth/google/login?consent=1", follow_redirects=False)
    assert res.status_code == 302


def test_large_cvs_never_touch_the_disk(client, monkeypatch):
    """Starlette spills uploads above 1 MB into a temp file; the policy says no."""
    spilled = []
    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "rollover", lambda self: spilled.append(1))
    big_pdf = b"%PDF-1.4\n" + b"0" * (3 * 1024 * 1024)
    client.post(
        "/api/cv/parse", data={"consent": "true"},
        files={"cv_file": ("cv.pdf", big_pdf, "application/pdf")},
    )
    assert spilled == []


# ── Retention ───────────────────────────────────────────────────────────────

@pytest.fixture
def db(tmp_path):
    """An empty database that enforces foreign keys, as PostgreSQL does."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'retention.db').as_posix()}")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    yield sessionmaker(engine)
    engine.dispose()


def _log(campaign_id, age_days):
    return DeliveryLog(
        campaign_id=campaign_id, sender_email="layla@gmail.com", recipient_email="hr@co.example",
        subject="s", body_preview="b", idempotency_key=uuid.uuid4().hex,
        created_at=utc_now() - timedelta(days=age_days),
    )


def _outbox(campaign_id, age_hours):
    return SandboxOutbox(
        campaign_id=campaign_id, job_id="j", company_name="Co", sender_email="layla@gmail.com",
        recipient_email="hr@co.example", subject="s", body="b", cv_filename="cv.pdf",
        cv_size_bytes=1, created_at=utc_now() - timedelta(hours=age_hours),
    )


def test_purge_deletes_only_expired_rows(db):
    ttl = timedelta(seconds=config.GMAIL_SESSION_TTL_SECONDS)
    with db() as s:
        old = Campaign(client_ip="203.0.113.7", created_at=utc_now() - timedelta(days=config.DATA_RETENTION_DAYS + 1))
        new = Campaign(client_ip="203.0.113.8")
        s.add_all([old, new])
        s.flush()
        s.add_all([
            _log(old.id, config.SEND_COOLDOWN_DAYS + 1), _log(new.id, config.SEND_COOLDOWN_DAYS - 1),
            _outbox(old.id, 25), _outbox(new.id, 1),
            OAuthToken(email="old@gmail.com", encrypted_refresh_token="x", updated_at=utc_now() - ttl - timedelta(hours=1)),
            OAuthToken(email="new@gmail.com", encrypted_refresh_token="x", updated_at=utc_now() - ttl + timedelta(hours=1)),
            SuppressedEmail(email="hr@optout.example", created_at=utc_now() - timedelta(days=900)),
        ])
        s.commit()
        new_id = new.id

    assert retention.purge_database(session_factory=db) == {
        "oauth_tokens": 1, "delivery_logs": 1, "sandbox_outbox": 1, "campaigns": 1,
    }
    with db() as s:
        assert [c.id for c in s.query(Campaign)] == [new_id]
        assert [t.email for t in s.query(OAuthToken)] == ["new@gmail.com"]
        assert s.query(DeliveryLog).one().campaign_id == new_id
        assert s.query(SandboxOutbox).one().campaign_id == new_id
        assert s.query(SuppressedEmail).count() == 1  # opt-outs are permanent


def test_purge_keeps_the_cooldown_when_campaigns_expire_first(db, monkeypatch):
    """A long cooldown must survive a short campaign retention: the log row stays
    and only lets go of the campaign (which holds the IP address)."""
    monkeypatch.setattr(config, "DATA_RETENTION_DAYS", 7)
    monkeypatch.setattr(config, "SEND_COOLDOWN_DAYS", 30)
    with db() as s:
        campaign = Campaign(client_ip="203.0.113.7", created_at=utc_now() - timedelta(days=8))
        s.add(campaign)
        s.flush()
        s.add(_log(campaign.id, 8))
        s.commit()

    deleted = retention.purge_database(session_factory=db)
    assert deleted["campaigns"] == 1 and deleted["delivery_logs"] == 0
    with db() as s:
        assert s.query(Campaign).count() == 0
        assert s.query(DeliveryLog).one().campaign_id is None


def test_parse_cache_drops_expired_cvs_nobody_asks_for_again():
    cache = TTLCache(ttl_seconds=60)
    cache.set("old", "parsed cv")
    cache._items["old"] = (time.time() - 61, "parsed cv")
    cache.set("other", "another cv")
    assert "old" not in cache._items  # any new entry sweeps the expired ones

    cache._items["other"] = (time.time() - 61, "another cv")
    assert cache.purge_expired() == 1  # and so does the timer, with no traffic
    assert cache._items == {}


def test_cleanup_repeats_and_survives_a_database_failure(monkeypatch):
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is down")
        return {"campaigns": 0}

    monkeypatch.setattr(retention, "purge_database", flaky)
    monkeypatch.setattr(config, "RETENTION_CLEANUP_INTERVAL_SECONDS", 0.01)

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(retention.cleanup_loop(stop))
        while len(calls) < 3:
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_startup_runs_the_cleanup_and_shutdown_ends_it(monkeypatch):
    # Other test modules replace the global lifespan; use the production one.
    monkeypatch.setattr(main.app.router, "lifespan_context", main.lifespan)
    with sync_session_factory() as s:
        s.add(_log(None, config.SEND_COOLDOWN_DAYS + 5))
        s.commit()
    started = time.time()
    with TestClient(main.app) as test_client:
        assert test_client.get("/health").status_code == 200
        cutoff = utc_now() - timedelta(days=config.SEND_COOLDOWN_DAYS)
        with sync_session_factory() as s:
            assert s.query(DeliveryLog).filter(DeliveryLog.created_at < cutoff).count() == 0
    assert time.time() - started < 5


# ── Opt-outs ────────────────────────────────────────────────────────────────

def test_suppress_command_blocks_an_address_once(capsys):
    email = f"HR-{uuid.uuid4().hex[:8]}@Company.example"
    assert suppress.main([email, "--reason", "Asked by email"]) == 0
    assert suppress.main([email]) == 0
    assert "Already blocked" in capsys.readouterr().out
    with sync_session_factory() as s:
        row = s.query(SuppressedEmail).filter_by(email=email.lower()).one()
        assert row.reason == "Asked by email"


def test_suppress_command_rejects_a_bad_address():
    assert suppress.main(["not-an-email"]) == 2


# ── App Passwords ───────────────────────────────────────────────────────────

def test_app_password_sending_is_refused_by_default(client, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("SMTP must not be used")

    monkeypatch.setattr("smtplib.SMTP", never)
    assert config.SMTP_APP_PASSWORD_ENABLED is False
    assert client.get("/api/config").json()["smtp_app_password_enabled"] is False

    pdf = {"cv_file": ("cv.pdf", build_sample_cv_pdf(), "application/pdf")}
    for oauth_on in (True, False):
        monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", oauth_on)
        res = client.post(
            "/api/campaigns/start", files=pdf,
            data={**EMAIL, "mode": "live", "sender_email": "a@gmail.com", "app_password": "abcd efgh ijkl mnop"},
        )
        assert res.status_code == 400
        assert "App Passwords are turned off" in res.json()["detail"]

    # No OAuth and no App Passwords: live mode has no transport at all.
    res = client.post("/api/campaigns/start", files=pdf, data={**EMAIL, "mode": "live"})
    assert res.status_code == 400
    assert "isn't set up" in res.json()["detail"]


def test_app_password_flag_reaches_the_ui(client, smtp_enabled):
    assert client.get("/api/config").json()["smtp_app_password_enabled"] is True
    assert re.search(r'<details[^>]*id="appPwBox"[^>]*\bhidden\b', client.get("/").text)
