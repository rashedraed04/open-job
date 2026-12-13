"""Tests for delivery adapters (SMTP, sandbox, OAuth, factory)."""

import os
import tempfile

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_db_path}"

import smtplib

import pytest

from app.database import sync_engine, sync_session_factory
from app.models import Base, SandboxOutbox

Base.metadata.create_all(sync_engine)


class FakeSMTP:
    def __init__(self, *args, **kwargs):
        self.sent = 0

    def ehlo(self):
        pass

    def starttls(self):
        pass

    def login(self, *args):
        pass

    def send_message(self, msg):
        self.sent += 1
        if self.sent <= 3:
            raise smtplib.SMTPServerDisconnected("dropped")

    def quit(self):
        pass


def test_smtp_retries_transient_errors_with_backoff():
    from app.adapters.smtp import SmtpGmailAdapter

    server = FakeSMTP()
    sleeps = []
    adapter = SmtpGmailAdapter(
        "a@gmail.com",
        "abcd efgh ijkl mnop",
        smtp_factory=lambda *a, **k: server,
        sleep=sleeps.append,
    )

    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")

    assert result.success is True
    assert result.attempts == 4
    assert sleeps == [1.0, 2.0, 4.0]


def test_smtp_auth_error_fails_fast():
    class BadAuth(FakeSMTP):
        def login(self, *args):
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    from app.adapters.smtp import SmtpGmailAdapter

    sleeps = []
    adapter = SmtpGmailAdapter(
        "a@gmail.com",
        "abcd efgh ijkl mnop",
        smtp_factory=lambda *a, **k: BadAuth(),
        sleep=sleeps.append,
    )

    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")

    assert result.success is False
    assert result.attempts == 1
    assert result.retryable is False
    assert sleeps == []


def _unreachable(*args, **kwargs):
    raise OSError("Network is unreachable")


def test_smtp_blocked_port_says_password_was_not_checked(monkeypatch):
    from app import config
    from app.adapters.smtp import SmtpGmailAdapter

    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", False)
    adapter = SmtpGmailAdapter("a@gmail.com", "abcd efgh ijkl mnop", smtp_factory=_unreachable)

    ok, message = adapter.verify()

    assert ok is False
    assert "App Password was not checked" in message
    assert "blocks outgoing email" in message
    assert "Connect Gmail" not in message


def test_smtp_blocked_port_points_to_connect_gmail_when_available(monkeypatch):
    from app import config
    from app.adapters.smtp import SmtpGmailAdapter

    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_ID", "id")
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", "key")
    adapter = SmtpGmailAdapter("a@gmail.com", "abcd efgh ijkl mnop", smtp_factory=_unreachable)

    ok, message = adapter.verify()

    assert ok is False
    assert "Use Connect Gmail instead" in message


def test_sandbox_writes_outbox_and_never_uses_smtp(tmp_path, monkeypatch):
    import smtplib

    from app.adapters.sandbox import SandboxAdapter
    from app.sandbox import build_sample_cv_pdf

    def boom(*args, **kwargs):
        raise AssertionError("sandbox must not use SMTP")

    monkeypatch.setattr(smtplib, "SMTP", boom)

    pdf = build_sample_cv_pdf()
    sleeps = []
    adapter = SandboxAdapter(latency_seconds=0.5, sleep=sleeps.append)
    result = adapter.send(
        "hello@northstarlabs.example",
        "Subject",
        "Body",
        pdf,
        "cv.pdf",
        {
            "job_id": "j1",
            "company_id": 1,
            "company_name": "Northstar Labs",
            "sender_email": "demo@openjobjo.local",
            "campaign_id": None,
        },
    )

    assert result.success is True
    assert result.status == "sent"
    assert sleeps == [0.5]

    with sync_session_factory() as s:
        row = s.query(SandboxOutbox).filter_by(job_id="j1").one()
        assert row.mime_valid is True
        assert row.cv_filename == "cv.pdf"
        assert row.cv_size_bytes == len(pdf)


def test_sandbox_invalid_mime_recorded():
    from app.adapters.sandbox import SandboxAdapter

    adapter = SandboxAdapter(latency_seconds=0, sleep=lambda _: None)
    result = adapter.send("x@y.com", "S", "B", b"not a pdf", "cv.pdf", {"job_id": "bad"})

    assert result.success is False

    with sync_session_factory() as s:
        row = s.query(SandboxOutbox).filter_by(job_id="bad").one()
        assert row.mime_valid is False
        assert row.error_message


def test_sample_cv_is_valid_pdf():
    from app.sandbox import build_sample_cv_pdf
    from app.security import validate_pdf_content

    data = build_sample_cv_pdf()
    assert data.startswith(b"%PDF-")
    cleaned = validate_pdf_content(data, "sample.pdf")
    assert cleaned.endswith(".pdf")


def test_oauth_token_roundtrip():
    from cryptography.fernet import Fernet

    from app.adapters.oauth import OAuthTokenStore

    store = OAuthTokenStore(fernet_key=Fernet.generate_key())
    store.save("s@gmail.com", "refresh-123")
    assert store.load("s@gmail.com") == "refresh-123"
    assert store.load("missing@gmail.com") is None


def test_fernet_key_required():
    from app.adapters.oauth import OAuthNotConfigured, OAuthTokenStore

    with pytest.raises(OAuthNotConfigured):
        OAuthTokenStore(fernet_key=None).save("s@gmail.com", "x")


def test_factory_refuses_oauth_when_disabled(monkeypatch):
    from app.adapters import factory
    from app.adapters.smtp import SmtpGmailAdapter

    monkeypatch.setattr(factory, "GMAIL_OAUTH_ENABLED", False)
    adapter = factory.build_adapter("live", sender_email="a@gmail.com", app_password="abcd efgh ijkl mnop")
    assert isinstance(adapter, SmtpGmailAdapter)


def test_factory_selects_oauth_when_enabled_and_password_missing(monkeypatch):
    from app.adapters import factory
    from app.adapters.oauth import GmailOAuthAdapter

    monkeypatch.setattr(factory, "GMAIL_OAUTH_ENABLED", True)
    adapter = factory.build_adapter("live", sender_email="a@gmail.com", app_password="")
    assert isinstance(adapter, GmailOAuthAdapter)


# ── Gmail OAuth transport (googleapiclient mocked) ──────────────────────────

def _fake_gmail_service(executor):
    """Minimal googleapiclient chain: users().messages().send().execute()."""

    class _Request:
        def execute(self):
            return executor()

    class _Messages:
        def send(self, userId, body):
            assert userId == "me"
            assert body["raw"]
            return _Request()

    class _Users:
        def messages(self):
            return _Messages()

    class _Service:
        def users(self):
            return _Users()

    return _Service()


def _store_oauth_token(monkeypatch, email, refresh_token):
    from cryptography.fernet import Fernet

    from app.adapters import oauth
    from app.adapters.oauth import OAuthTokenStore

    key = Fernet.generate_key()
    monkeypatch.setattr(oauth, "TOKEN_ENCRYPTION_KEY", key)
    OAuthTokenStore(fernet_key=key).save(email, refresh_token)
    return key


def test_oauth_adapter_uses_gmail_v1_with_decrypted_token(monkeypatch):
    import uuid

    import googleapiclient.discovery

    from app.adapters.oauth import GmailOAuthAdapter

    sender = f"oauth-{uuid.uuid4().hex}@gmail.com"
    _store_oauth_token(monkeypatch, sender, "refresh-token-abc")

    captured = {}

    def fake_build(service_name, version, **kwargs):
        captured["service"] = service_name
        captured["version"] = version
        captured["credentials"] = kwargs.get("credentials")
        return _fake_gmail_service(lambda: {"id": "msg-1"})

    monkeypatch.setattr(googleapiclient.discovery, "build", fake_build)

    adapter = GmailOAuthAdapter(
        sender, client_id="client-id", client_secret="client-secret", enabled=True
    )
    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")

    assert result.success is True
    assert captured["service"] == "gmail"
    assert captured["version"] == "v1"
    # The Fernet-encrypted row must be decrypted before building credentials.
    assert captured["credentials"].refresh_token == "refresh-token-abc"


def test_oauth_adapter_retries_5xx_errors_with_backoff(monkeypatch):
    import uuid

    import googleapiclient.discovery

    from app.adapters.oauth import GmailOAuthAdapter

    sender = f"oauth-{uuid.uuid4().hex}@gmail.com"
    _store_oauth_token(monkeypatch, sender, "refresh-token-retry")

    calls = {"n": 0}
    sleeps = []

    def flaky_execute():
        calls["n"] += 1
        if calls["n"] <= 2:
            exc = RuntimeError("backend unavailable")
            exc.resp = type("Resp", (), {"status": 503})()
            raise exc
        return {"id": "msg-ok"}

    monkeypatch.setattr(
        googleapiclient.discovery,
        "build",
        lambda *a, **k: _fake_gmail_service(flaky_execute),
    )

    adapter = GmailOAuthAdapter(
        sender,
        client_id="client-id",
        client_secret="client-secret",
        enabled=True,
        max_retries=3,
        retry_base_seconds=1.0,
        sleep=sleeps.append,
    )
    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")

    assert result.success is True
    assert result.attempts == 3
    assert sleeps == [1.0, 2.0]


# ── Sandbox outbox retention ────────────────────────────────────────────────

def test_prune_sandbox_outbox_keeps_newest_rows():
    from app.sandbox import prune_sandbox_outbox

    with sync_session_factory() as s:
        s.query(SandboxOutbox).delete()
        s.commit()
        for i in range(7):
            s.add(
                SandboxOutbox(
                    job_id="retention-test",
                    company_name=f"Company {i}",
                    sender_email="demo@openjobjo.local",
                    recipient_email="hello@example.test",
                    subject=f"S{i}",
                    body="B",
                    cv_filename="cv.pdf",
                    cv_size_bytes=8,
                    mime_valid=True,
                )
            )
        s.commit()

        deleted = prune_sandbox_outbox(s, max_rows=5)
        remaining = (
            s.query(SandboxOutbox)
            .filter_by(job_id="retention-test")
            .order_by(SandboxOutbox.id)
            .all()
        )

    assert deleted == 2
    assert len(remaining) == 5
    assert remaining[0].subject == "S2"


def test_sandbox_adapter_enforces_outbox_cap(monkeypatch):
    from app import sandbox as sandbox_module
    from app.adapters.sandbox import SandboxAdapter

    monkeypatch.setattr(sandbox_module, "SANDBOX_OUTBOX_MAX_ROWS", 2)

    with sync_session_factory() as s:
        s.query(SandboxOutbox).delete()
        s.commit()

    adapter = SandboxAdapter(latency_seconds=0, sleep=lambda _: None)
    for i in range(3):
        adapter.send(
            "hello@example.test",
            f"S{i}",
            "B",
            b"%PDF-1.4\nx",
            "cv.pdf",
            {"job_id": f"cap-{i}", "company_name": "Example Co"},
        )

    with sync_session_factory() as s:
        rows = s.query(SandboxOutbox).order_by(SandboxOutbox.id).all()

    assert len(rows) == 2
    assert [row.job_id for row in rows] == ["cap-1", "cap-2"]
