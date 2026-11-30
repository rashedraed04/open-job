"""Tests for the Gmail OAuth2 web consent flow and OAuth test-email routing."""

import os
import tempfile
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
from app.oauth_flow import OAUTH_STATE_COOKIE  # noqa: E402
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


def test_oauth_status_disabled_vs_connected(monkeypatch):
    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", False)
    with TestClient(app) as client:
        res = client.get("/api/oauth/google/status?email=someone@gmail.com")
        assert res.status_code == 200
        assert res.json() == {
            "enabled": False,
            "configured": False,
            "connected": False,
            "email": "someone@gmail.com",
        }

        key = _enable_oauth(monkeypatch)
        email = f"OAuth-{uuid.uuid4().hex}@Gmail.com"
        res2 = client.get(f"/api/oauth/google/status?email={email}")
        assert res2.status_code == 200
        assert res2.json()["enabled"] is True
        assert res2.json()["configured"] is True
        assert res2.json()["connected"] is False

        OAuthTokenStore(fernet_key=key).save(email, "refresh-token-1")
        res3 = client.get(f"/api/oauth/google/status?email={email.lower()}")
        assert res3.status_code == 200
        assert res3.json()["connected"] is True
        assert res3.json()["email"] == email.lower()


def test_oauth_login_requires_enabled(monkeypatch):
    monkeypatch.setattr(config, "GMAIL_OAUTH_ENABLED", False)
    with TestClient(app) as client:
        res = client.get("/api/oauth/google/login", follow_redirects=False)
        assert res.status_code == 400


def test_oauth_login_redirect_respects_proxy_headers(monkeypatch):
    _enable_oauth(monkeypatch)
    with TestClient(app) as client:
        res = client.get(
            "/api/oauth/google/login?email_hint=User@gmail.com&popup=1",
            headers={
                "x-forwarded-proto": "https",
                "x-forwarded-host": "reachtech.onrender.com",
            },
            follow_redirects=False,
        )
        assert res.status_code == 302
        location = res.headers["location"]
        parsed = urlparse(location)
        qs = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.google.com"
        assert qs["client_id"] == ["test-client-id"]
        assert qs["redirect_uri"] == ["https://reachtech.onrender.com/api/oauth/google/callback"]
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
        login_res = client.get("/api/oauth/google/login?popup=1", follow_redirects=False)
        state = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]
        client.cookies.set(OAUTH_STATE_COOKIE, state)

        cb_res = client.get(f"/api/oauth/google/callback?code=auth-code-123&state={state}")
        assert cb_res.status_code == 200
        assert "openjobjo:oauth-success" in cb_res.text
        assert target_email.lower() in cb_res.text

        store = OAuthTokenStore(fernet_key=key)
        assert store.load(target_email.lower()) == "refresh-secret-999"

        disc_res = client.post(
            "/api/oauth/google/disconnect",
            json={"email": target_email.upper()},
        )
        assert disc_res.status_code == 200
        assert disc_res.json()["disconnected"] is True
        assert store.load(target_email.lower()) is None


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
        login_res = client.get("/api/oauth/google/login?popup=1", follow_redirects=False)
        state = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]
        client.cookies.set(OAUTH_STATE_COOKIE, state)

        cb_res = client.get(f"/api/oauth/google/callback?code=auth-code&state={state}")
        assert cb_res.status_code == 200
        assert "openjobjo:oauth-error" in cb_res.text
        assert "gmail send permission" in cb_res.text.lower()


def test_api_test_email_uses_oauth_adapter_without_app_password(monkeypatch):
    rate_limiter._tests.clear()
    key = _enable_oauth(monkeypatch)
    sender = f"oauth-test-{uuid.uuid4().hex}@gmail.com"
    OAuthTokenStore(fernet_key=key).save(sender, "refresh-token-test")

    sent_payloads = []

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

    with TestClient(app) as client:
        res = client.post(
            "/api/test-email",
            data={
                "sender_email": sender,
                "name": "Test User",
                "role": "Backend Engineer",
                "template_id": "internship",
            },
            files={"cv_file": ("cv.pdf", VALID_PDF, "application/pdf")},
        )
        assert res.status_code == 200
        assert res.json()["success"] is True
        assert len(sent_payloads) == 1
