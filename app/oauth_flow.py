"""Google OAuth2 web consent flow for Gmail sending."""

import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from fastapi import Request

from app import config
from app.adapters.oauth import OAuthNotConfigured, OAuthTokenStore

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
OAUTH_STATE_COOKIE = "oauth_state"
OAUTH_STATE_TTL_SECONDS = 600

# Proves which Gmail account *this browser* connected. Sending through a stored
# OAuth token requires this cookie: knowing someone's address is not enough.
GMAIL_SESSION_COOKIE = "ojj_gmail"

logger = logging.getLogger(__name__)


class OAuthFlowError(Exception):
    """Raised when the Google OAuth web flow fails validation or exchange."""


def oauth_status_summary(email: str = "") -> dict[str, Any]:
    """Return OAuth readiness and whether *email* has a stored refresh token.

    *email* must come from the signed session cookie, never from a query
    parameter, so the endpoint cannot be used to probe other people's
    addresses.
    """
    enabled = bool(config.GMAIL_OAUTH_ENABLED)
    configured = bool(
        enabled
        and config.GOOGLE_OAUTH_CLIENT_ID
        and config.GOOGLE_OAUTH_CLIENT_SECRET
        and config.TOKEN_ENCRYPTION_KEY
    )
    normalized = (email or "").strip().lower()
    connected = False
    if configured and normalized:
        connected = OAuthTokenStore(fernet_key=config.TOKEN_ENCRYPTION_KEY).load(normalized) is not None
    return {
        "enabled": enabled,
        "configured": configured,
        "connected": connected,
        "email": normalized,
    }


def _require_oauth_configured() -> None:
    if not config.GMAIL_OAUTH_ENABLED:
        raise OAuthNotConfigured("Gmail OAuth is disabled on this server.")
    if (
        not config.GOOGLE_OAUTH_CLIENT_ID
        or not config.GOOGLE_OAUTH_CLIENT_SECRET
        or not config.TOKEN_ENCRYPTION_KEY
    ):
        raise OAuthNotConfigured(
            "GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, and TOKEN_ENCRYPTION_KEY must be set."
        )


def _state_signing_key() -> bytes:
    secret = str(config.TOKEN_ENCRYPTION_KEY or config.GOOGLE_OAUTH_CLIENT_SECRET or "")
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _sign_payload(encoded: str) -> str:
    return hmac.new(_state_signing_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()


def create_oauth_state(popup: bool = True) -> str:
    """Create a timestamped HMAC-signed OAuth state token."""
    payload = {
        "n": secrets.token_urlsafe(18),
        "exp": int(time.time()) + OAUTH_STATE_TTL_SECONDS,
        "p": 1 if popup else 0,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{encoded}.{_sign_payload(encoded)}"


def verify_oauth_state(state: str, cookie_state: Optional[str]) -> dict[str, Any]:
    """Validate OAuth CSRF cookie + HMAC signature + expiration."""
    if not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
        raise OAuthFlowError("OAuth state mismatch. Please retry connecting Gmail.")
    if "." not in state:
        raise OAuthFlowError("Malformed OAuth state.")
    encoded, sig = state.rsplit(".", 1)
    expected = _sign_payload(encoded)
    if not hmac.compare_digest(sig, expected):
        raise OAuthFlowError("Invalid OAuth state signature.")
    padded = encoded + "=" * (-len(encoded) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise OAuthFlowError("Invalid OAuth state payload.") from exc
    if int(payload.get("exp", 0)) < int(time.time()):
        raise OAuthFlowError("OAuth login expired. Please try again.")
    return payload


def _session_key() -> bytes:
    secret = str(
        config.SESSION_SECRET
        or config.TOKEN_ENCRYPTION_KEY
        or config.GOOGLE_OAUTH_CLIENT_SECRET
        or ""
    )
    if not secret:
        raise OAuthNotConfigured("SESSION_SECRET or TOKEN_ENCRYPTION_KEY must be set.")
    # Domain-separated from the OAuth state key so one token can never be
    # replayed as the other.
    return hmac.new(secret.encode("utf-8"), b"openjobjo:gmail-session:v1", hashlib.sha256).digest()


def create_gmail_session(email: str, ttl_seconds: Optional[int] = None) -> str:
    """Signed, expiring token naming the Gmail account this browser connected."""
    ttl = config.GMAIL_SESSION_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    payload = {"e": (email or "").strip().lower(), "exp": int(time.time()) + int(ttl)}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_session_key(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def read_gmail_session(token: Optional[str]) -> str:
    """Return the email inside a valid session token, or ``""``."""
    if not token or "." not in token:
        return ""
    try:
        key = _session_key()
    except OAuthNotConfigured:
        return ""
    encoded, sig = token.rsplit(".", 1)
    expected = hmac.new(key, encoded.encode("ascii", "ignore"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return ""
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return ""
    if int(payload.get("exp", 0)) < int(time.time()):
        return ""
    email = str(payload.get("e") or "")
    return email if "@" in email else ""


def request_is_https(request: Request) -> bool:
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    scheme = (forwarded_proto.split(",")[0].strip() or request.url.scheme).lower()
    return scheme == "https"


def build_redirect_uri(request: Request) -> str:
    """Compute the callback URI, respecting reverse proxy headers (e.g. Render)."""
    if config.OAUTH_REDIRECT_URI:
        return config.OAUTH_REDIRECT_URI
    proto = (
        request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        or request.url.scheme
    )
    host = (
        request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        or request.headers.get("host", "").split(",")[0].strip()
        or request.url.netloc
    )
    return f"{proto}://{host}/api/oauth/google/callback"


def build_google_authorize_url(
    request: Request,
    *,
    state: str,
    email_hint: str = "",
) -> str:
    """Build the Google OAuth2 authorization consent URL."""
    _require_oauth_configured()
    params = {
        "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": build_redirect_uri(request),
        "response_type": "code",
        "scope": f"openid email {config.GMAIL_SEND_SCOPE}",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    hint = (email_hint or "").strip()
    if hint and "@" in hint:
        params["login_hint"] = hint
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


async def exchange_code_and_store_token(request: Request, *, code: str) -> str:
    """Exchange Google auth *code* for tokens, verify email, and store refresh token."""
    _require_oauth_configured()
    redirect_uri = build_redirect_uri(request)
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if token_resp.status_code != 200:
            raise OAuthFlowError("Google rejected the authorization code. Please try again.")
        token_data = token_resp.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise OAuthFlowError("Google did not return an access token.")

        granted_scopes = str(token_data.get("scope") or "")
        if granted_scopes and config.GMAIL_SEND_SCOPE not in granted_scopes.split():
            raise OAuthFlowError(
                "Permission to send Gmail messages was not granted. Please allow the Gmail send permission."
            )

        userinfo_resp = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if userinfo_resp.status_code != 200:
            raise OAuthFlowError("Could not read your Google account email address.")
        userinfo = userinfo_resp.json()

    email = str(userinfo.get("email") or "").strip().lower()
    if not email or "@" not in email:
        raise OAuthFlowError("Google did not return a valid email address.")
    if userinfo.get("email_verified") is False:
        raise OAuthFlowError("Your Google email address is not verified.")

    store = OAuthTokenStore(fernet_key=config.TOKEN_ENCRYPTION_KEY)
    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        # Google may omit refresh_token on repeat consent in rare cases; keep any existing one.
        existing = store.load(email)
        if not existing:
            raise OAuthFlowError(
                "Google did not issue a refresh token. Revoke app access in your Google Account and try again."
            )
        refresh_token = existing

    store.save(email, refresh_token, scopes=granted_scopes or config.GMAIL_SEND_SCOPE)
    return email


def revoke_google_access(email: str) -> bool:
    """Ask Google to cancel the access *email* granted. Best effort.

    Returns whether Google confirmed it. Never raises: a network failure or an
    unreadable token must not stop the caller from deleting our copy.
    """
    try:
        token = OAuthTokenStore(fernet_key=config.TOKEN_ENCRYPTION_KEY).load(email)
        if not token:
            return False
        response = httpx.post(GOOGLE_REVOKE_URL, data={"token": token}, timeout=5.0)
        if response.status_code == 200:
            return True
        logger.warning("Google refused a token revocation (HTTP %s)", response.status_code)
    except Exception as exc:
        logger.warning("Google token revocation failed (%s)", type(exc).__name__)
    return False


def render_oauth_callback_html(
    *,
    success: bool,
    email: str = "",
    error_message: str = "",
    popup: bool = True,
) -> str:
    """Render a minimal, CSP/XSS-safe HTML page that notifies the opener window."""
    payload = (
        {"type": "openjobjo:oauth-success", "email": email}
        if success
        else {"type": "openjobjo:oauth-error", "message": error_message}
    )
    title = "Gmail connected" if success else "Gmail connection failed"
    heading = (
        f"Connected {html.escape(email)}"
        if success
        else "Could not connect Gmail"
    )
    detail = (
        "You can close this window and return to the app."
        if success
        else html.escape(error_message or "Authentication did not complete.")
    )
    fallback_url = (
        f"/?{urlencode({'oauth_email': email})}"
        if success
        else f"/?{urlencode({'oauth_error': error_message})}"
    )
    payload_json = json.dumps(payload).replace("<", "\\u003c")
    fallback_json = json.dumps(fallback_url).replace("<", "\\u003c")
    auto_close = "true" if popup else "false"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <style>
    @font-face {{ font-family: "Inter"; font-weight: 400 700; font-display: swap; src: url("/static/fonts/inter-latin-var.woff2") format("woff2"); }}
    body {{ font-family: Inter, ui-sans-serif, "Segoe UI", Roboto, Arial, sans-serif; margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f6f7f9; color: #0d1117; -webkit-font-smoothing: antialiased; }}
    .box {{ max-width: 400px; margin: 16px; padding: 28px; background: #fff; border: 1px solid #e3e6ea; border-radius: 12px; text-align: center; }}
    h1 {{ font-size: 18px; font-weight: 650; letter-spacing: -0.01em; margin: 0 0 8px; }}
    p {{ font-size: 14px; color: #3a414c; margin: 0 0 20px; line-height: 1.55; }}
    a {{ display: inline-block; padding: 10px 16px; border-radius: 8px; background: #1e55d9; color: #fff; text-decoration: none; font-size: 14px; font-weight: 500; }}
    a:hover {{ background: #1946b6; }}
    a:focus-visible {{ outline: 2px solid #1e55d9; outline-offset: 2px; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>{heading}</h1>
    <p>{detail}</p>
    <a id="returnLink" href="{html.escape(fallback_url)}">Return to app</a>
  </div>
  <script>
    (function () {{
      var payload = {payload_json};
      var fallbackUrl = {fallback_json};
      var isPopup = {auto_close};
      if (window.opener && !window.opener.closed) {{
        try {{
          window.opener.postMessage(payload, window.location.origin);
        }} catch (e) {{}}
        if (isPopup) {{
          window.close();
          return;
        }}
      }}
      setTimeout(function () {{ window.location.replace(fallbackUrl); }}, 1200);
    }})();
  </script>
</body>
</html>"""
