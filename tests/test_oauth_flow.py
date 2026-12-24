"""Tests for the Gmail OAuth2 web consent flow and the browser-bound Gmail session."""

import json
import os
import tempfile
import time
import uuid
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_db_path = _tmp_db.name.replace("\\", "/")

os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{_db_path}")
os.environ.setdefault("ALLOWED_ORIGINS", "*")

from app import config  # noqa: E402
from app.adapters import factory, oauth  # noqa: E402
from app.adapters.oauth import OAuthTokenStore  # noqa: E402
from app.database import sync_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.oauth_flow import (  # noqa: E402
    GMAIL_SESSION_COOKIE,
    OAUTH_STATE_COOKIE,
    create_gmail_session,
    read_gmail_session,
)
from app.security import rate_limiter  # noqa: E402

Base.metadata.create_all(sync_engine)

VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"


def _enable_oauth(monkeypatch):
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(config, "GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr(config, "TOKEN_ENCRYPTION_KEY", key)
    monkeypatch.setattr(config, "OAUTH_REDIRECT_URI", "")
    monkeypatch.setattr(oauth, "GMAIL_OAUTH_ENABLED", True)
    monkeypatch.setattr(oauth, "GOOGLE_OAUTH_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(oauth, "GOOGLE_OAUTH_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr(oauth, "TOKEN_ENCRYPTION_KEY", key)
    monkeypatch.setattr(factory, "GMAIL_OAUTH_ENABLED", True)
    return key


def test_oauth_status_comes_from_the_session_cookie_only(monkeypatch):
    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", False)
    with TestClient(app) as client:
        res = client.get("/api/oauth/google/status")
        assert res.json() == {"enabled": False, "configured": False, "connected": False, "email": ""}

        key = _enable_oauth(monkeypatch)
        email = f"oauth-{uuid.uuid4().hex}@gmail.com"
        OAuthTokenStore(fernet_key=key).save(email, "refresh-token-1")

        # Knowing an address is not enough: ?email= is ignored, so the endpoint
        # cannot be used to probe whether someone connected their Gmail.
        probe = client.get(f"/api/oauth/google/status?email={email}").json()
        assert probe["connected"] is False and probe["email"] == ""

        client.cookies.set(GMAIL_SESSION_COOKIE, create_gmail_session(email))
        mine = client.get("/api/oauth/google/status").json()
        assert mine["connected"] is True and mine["email"] == email


def test_gmail_session_tokens_are_signed_and_expire(monkeypatch):
    _enable_oauth(monkeypatch)
    token = create_gmail_session("layla@gmail.com")
    assert read_gmail_session(token) == "layla@gmail.com"

    encoded, sig = token.rsplit(".", 1)
    forged = create_gmail_session("victim@gmail.com").rsplit(".", 1)[0] + "." + sig
    assert read_gmail_session(forged) == ""
    assert read_gmail_session(encoded + ".deadbeef") == ""
    assert read_gmail_session(create_gmail_session("layla@gmail.com", ttl_seconds=-1)) == ""
    assert read_gmail_session(None) == ""


def test_oauth_login_requires_enabled(monkeypatch):
    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", False)
    with TestClient(app) as client:
        res = client.get("/api/oauth/google/login?consent=1", follow_redirects=False)
        assert res.status_code == 400


def test_oauth_login_redirect_respects_proxy_headers(monkeypatch):
    _enable_oauth(monkeypatch)
    with TestClient(app) as client:
        res = client.get(
            "/api/oauth/google/login?email_hint=User@gmail.com&popup=1&consent=1",
            headers={
                "x-forwarded-proto": "https",
                "x-forwarded-host": "openjobjo.example.com",
            },
            follow_redirects=False,
        )
        assert res.status_code == 302
        location = res.headers["location"]
        parsed = urlparse(location)
        qs = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.google.com"
        assert qs["client_id"] == ["test-client-id"]
        assert qs["redirect_uri"] == ["https://openjobjo.example.com/api/oauth/google/callback"]
        assert qs["access_type"] == ["offline"]
        assert qs["prompt"] == ["consent"]
        assert qs["login_hint"] == ["User@gmail.com"]
        assert config.GMAIL_SEND_SCOPE in qs["scope"][0]
        assert OAUTH_STATE_COOKIE in res.cookies


def test_oauth_callback_rejects_missing_or_mismatched_state(monkeypatch):
    _enable_oauth(monkeypatch)
    with TestClient(app) as client:
        res = client.get("/api/oauth/google/callback?code=abc&state=bad-state")
        assert res.status_code == 200
        assert "openjobjo:oauth-error" in res.text
        assert "state mismatch" in res.text.lower()


def test_oauth_callback_exchanges_code_stores_encrypted_token_and_disconnects(monkeypatch):
    key = _enable_oauth(monkeypatch)
    target_email = f"Tester-{uuid.uuid4().hex}@gmail.com"

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, data=None, **kwargs):
            assert data["code"] == "auth-code-123"
            assert data["grant_type"] == "authorization_code"
            return httpx.Response(
                200,
                json={
                    "access_token": "access-xyz",
                    "refresh_token": "refresh-secret-999",
                    "scope": f"openid email {config.GMAIL_SEND_SCOPE}",
                },
            )

        async def get(self, url, headers=None, **kwargs):
            assert headers["Authorization"] == "Bearer access-xyz"
            return httpx.Response(
                200,
                json={"email": target_email, "email_verified": True},
            )

    monkeypatch.setattr("app.oauth_flow.httpx.AsyncClient", _FakeAsyncClient)

    with TestClient(app) as client:
        login_res = client.get("/api/oauth/google/login?popup=1&consent=1", follow_redirects=False)
        state = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]
        client.cookies.set(OAUTH_STATE_COOKIE, state)

        cb_res = client.get(f"/api/oauth/google/callback?code=auth-code-123&state={state}")
        assert cb_res.status_code == 200
        assert "openjobjo:oauth-success" in cb_res.text
        assert target_email.lower() in cb_res.text

        store = OAuthTokenStore(fernet_key=key)
        assert store.load(target_email.lower()) == "refresh-secret-999"
        # The callback binds this browser to the account it just connected.
        assert read_gmail_session(client.cookies.get(GMAIL_SESSION_COOKIE)) == target_email.lower()

    # Another browser cannot disconnect someone else's account.
    with TestClient(app) as stranger:
        res = stranger.post("/api/oauth/google/disconnect")
        assert res.json()["disconnected"] is False
        assert store.load(target_email.lower()) == "refresh-secret-999"

    revoked = []

    def fake_revoke(url, data, timeout):
        # Google needs the token, so our copy must still exist at this point.
        assert store.load(target_email.lower()) == "refresh-secret-999"
        revoked.append((url, data["token"]))
        return httpx.Response(200)

    monkeypatch.setattr("app.oauth_flow.httpx.post", fake_revoke)
    with TestClient(app) as client:
        client.cookies.set(GMAIL_SESSION_COOKIE, create_gmail_session(target_email.lower()))
        disc_res = client.post("/api/oauth/google/disconnect")
        assert disc_res.status_code == 200
        assert disc_res.json()["disconnected"] is True
        assert disc_res.json()["revoked"] is True
        assert store.load(target_email.lower()) is None
    assert revoked == [("https://oauth2.googleapis.com/revoke", "refresh-secret-999")]


def test_disconnect_deletes_the_token_even_when_google_is_unreachable(monkeypatch):
    key = _enable_oauth(monkeypatch)
    email = f"offline-{uuid.uuid4().hex}@gmail.com"
    store = OAuthTokenStore(fernet_key=key)
    store.save(email, "refresh-token")

    def unreachable(*args, **kwargs):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr("app.oauth_flow.httpx.post", unreachable)
    with TestClient(app) as client:
        client.cookies.set(GMAIL_SESSION_COOKIE, create_gmail_session(email))
        res = client.post("/api/oauth/google/disconnect")
    assert res.status_code == 200
    assert res.json()["disconnected"] is True and res.json()["revoked"] is False
    assert store.load(email) is None


def test_oauth_callback_rejects_missing_gmail_send_scope(monkeypatch):
    _enable_oauth(monkeypatch)

    class _MissingScopeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, data=None, **kwargs):
            return httpx.Response(
                200,
                json={
                    "access_token": "access-xyz",
                    "refresh_token": "refresh-secret",
                    "scope": "openid email",
                },
            )

    monkeypatch.setattr("app.oauth_flow.httpx.AsyncClient", _MissingScopeClient)

    with TestClient(app) as client:
        login_res = client.get("/api/oauth/google/login?popup=1&consent=1", follow_redirects=False)
        state = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]
        client.cookies.set(OAUTH_STATE_COOKIE, state)

        cb_res = client.get(f"/api/oauth/google/callback?code=auth-code&state={state}")
        assert cb_res.status_code == 200
        assert "openjobjo:oauth-error" in cb_res.text
        assert "gmail send permission" in cb_res.text.lower()


EMAIL = {
    "subject": "Internship application: Python, Layla Haddad",
    "body": "Dear {company} team,\n\nMost recently, I built a booking API.\n\nThanks,\nLayla Haddad",
    "sender_name": "Layla Haddad",
}


def _fake_gmail(monkeypatch, sent_payloads):
    def fake_build(service_name, version, **kwargs):
        class _Req:
            def __init__(self, body):
                self._body = body

            def execute(self):
                sent_payloads.append(self._body)
                return {"id": "msg-test-1"}

        class _Messages:
            def send(self, userId, body):
                assert userId == "me"
                return _Req(body)

        class _Users:
            def messages(self):
                return _Messages()

        svc = MagicMock()
        svc.users.return_value = _Users()
        return svc

    monkeypatch.setattr("googleapiclient.discovery.build", fake_build)


def _one_company():
    return json.dumps([{"name": "Isolated Co", "email": f"jobs-{uuid.uuid4().hex[:8]}@isolated.example"}])


def _reset_limits():
    rate_limiter._active_jobs_per_ip.clear()
    rate_limiter._campaigns.clear()


def test_cannot_send_from_someone_elses_connected_gmail(monkeypatch):
    """Regression for the critical hole: once a victim connected Gmail, anyone
    could start a live campaign with ``sender_email=victim`` and no password,
    and the server would send arbitrary text from the victim's account."""
    key = _enable_oauth(monkeypatch)
    victim = f"victim-{uuid.uuid4().hex}@gmail.com"
    OAuthTokenStore(fernet_key=key).save(victim, "victim-refresh-token")
    sent = []
    _fake_gmail(monkeypatch, sent)
    _reset_limits()

    with TestClient(app) as attacker:
        res = attacker.post(
            "/api/campaigns/start",
            data={**EMAIL, "mode": "live", "sender_email": victim,
                  "custom_companies": _one_company()},
            files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
        )
        assert res.status_code == 401
        assert sent == []


def test_live_campaign_sends_from_the_session_account_via_gmail_api(monkeypatch):
    import base64
    from email import message_from_bytes

    key = _enable_oauth(monkeypatch)
    owner = f"owner-{uuid.uuid4().hex}@gmail.com"
    OAuthTokenStore(fernet_key=key).save(owner, "owner-refresh-token")
    sent = []
    _fake_gmail(monkeypatch, sent)
    _reset_limits()

    with TestClient(app) as client:
        client.cookies.set(GMAIL_SESSION_COOKIE, create_gmail_session(owner))
        res = client.post(
            "/api/campaigns/start",
            # A forged sender_email is ignored: the session decides who sends.
            data={**EMAIL, "mode": "live", "sender_email": "someone-else@gmail.com",
                  "custom_companies": _one_company(), "send_copy": "true"},
            files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
        )
        assert res.status_code == 200, res.text
        assert res.json()["sender"] == owner
        job_id = res.json()["job_id"]
        for _ in range(100):
            if client.get(f"/api/campaigns/{job_id}").json()["status"] == "completed":
                break
            time.sleep(0.05)

    assert len(sent) == 2  # the copy to the sender, then the company
    copy, real = (message_from_bytes(base64.urlsafe_b64decode(p["raw"] + "==")) for p in sent)
    assert copy["To"] == owner and copy["Subject"].startswith("[Your copy] ")
    assert real["From"] == f"Layla Haddad <{owner}>"
    attachment = [part for part in real.walk() if part.get_content_type() == "application/pdf"][0]
    assert attachment.get_filename() == "Layla_Haddad_CV.pdf"
