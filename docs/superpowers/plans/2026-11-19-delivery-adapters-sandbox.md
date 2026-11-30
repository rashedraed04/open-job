# Delivery Adapters, Campaign State Machine, and Recruiter Sandbox — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put all email transport behind explicit adapters, enforce a real campaign/delivery state machine with persisted campaign rows, and ship a credential-free recruiter demo with a simulated outbox and employer opt-out.

**Architecture:** Adapters own transport and retry; the worker owns orchestration and live persistence; sandbox writes only to `sandbox_outbox`. Campaign rows are created on start and updated on every state transition. The existing in-memory job manager and SSE stream drive both live and sandbox runs.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2.0 (async routes, sync worker), SQLite, Alembic, pytest, vanilla JS.

**Spec:** `docs/superpowers/specs/2026-11-19-delivery-adapters-sandbox-design.md`

## Global Constraints

- Python 3.13, FastAPI, SQLAlchemy 2.0, SQLite locally with Alembic; no new framework.
- Adapter contract is synchronous: `send(...) -> DeliveryResult`; routes call it only inside the worker thread or `asyncio.to_thread`.
- Sandbox makes **no external network call** and writes **no** `delivery_logs` rows.
- Live behaviour must remain compatible: suppression, 30-day cooldown, idempotency, `/api/preview`, `/api/test-email`, existing campaign endpoints.
- Retry semantics: total attempts = `1 + SEND_MAX_RETRIES` (default 3), delays `base * 2**n` (1s, 2s, 4s); auth/permanent errors get exactly one attempt.
- Sandbox pacing uses only `SANDBOX_DELAY_SECONDS`; `SEND_DELAY_SECONDS` never applies to sandbox.
- Demo pre-selects the first 6 active companies; users may select up to all active companies.
- Sandbox limiter is separate: 1 active sandbox per IP, `SANDBOX_MAX_PER_IP_PER_HOUR=10`; it still counts toward `MAX_CONCURRENT_JOBS`.
- `GMAIL_OAUTH_ENABLED` selects OAuth only in the live branch when no App Password is supplied; otherwise SMTP.
- Outbox listing is capped at 200 rows, newest first.
- No git repository: each task ends with a test checkpoint, not a commit. Do not run `git init` unless the human asks.
- The existing 16 tests in `tests/test_app.py` must stay green.
- New test modules set `DATABASE_URL` to a temporary SQLite file before importing app modules, following the preamble in `tests/test_app.py`.

## Review Focus

These are the failure modes the spec implies but no existing test covers. Each gets a test in the owning task.

1. Sandbox must never touch the network: patch `smtplib.SMTP` to raise and prove a sandbox send still succeeds. (Task 3)
2. Cancelling a demo mid-run must leave it `cancelled`, emit exactly one `finished`, and release both the sandbox slot and the global slot. (Tasks 5 and 7)
3. An OAuth-enabled live start with no stored token must return a clear 400 before creating a job or thread, never a fabricated success. (Tasks 4 and 7)
4. Outbox reads must be scoped to the requested job, return `[]` for missing ids, and cap at 200 rows. (Task 7)
5. Suppression must still filter sandbox recipients even though sandbox never writes live delivery logs. (Task 7)

---

### Task 1: Config, new tables, migration, campaign store

**Files:**
- Modify: `app/config.py`
- Modify: `app/models.py`
- Modify: `requirements.txt`
- Create: `app/campaign_store.py`
- Create: `alembic/versions/<new>_sandbox_outbox_and_oauth_tokens.py`
- Test: `tests/test_models.py`

**Interfaces:**
- Produces: config constants `SEND_MAX_RETRIES`, `SEND_RETRY_BASE_SECONDS`, `SANDBOX_DELAY_SECONDS`, `SANDBOX_MAX_PER_IP_PER_HOUR`, `GMAIL_OAUTH_ENABLED`, `FERNET_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GMAIL_SEND_SCOPE`.
- Produces: `SandboxOutbox` and `OAuthToken` ORM models.
- Produces: `create_campaign(client_ip: str, mode: str, total: int) -> int` (async) and `update_campaign(campaign_id: int, status: CampaignStatus, sent: int | None = None, failed: int | None = None) -> None` (sync) in `app/campaign_store.py`.

- [ ] **Step 1: Write the failing test**

In `tests/test_models.py`, use the env preamble, then:

```python
def test_new_tables_roundtrip():
    from app.database import sync_session_factory
    from app.models import SandboxOutbox, OAuthToken
    with sync_session_factory() as s:
        s.add(SandboxOutbox(
            job_id="job-1", company_name="Northstar Labs", sender_email="demo@reachtech.local",
            recipient_email="info@Northstar Labs.com", subject="Hi", body="Body",
            cv_filename="cv.pdf", cv_size_bytes=10, mime_valid=True,
        ))
        s.add(OAuthToken(email="s@gmail.com", encrypted_refresh_token="cipher", scopes="gmail.send"))
        s.commit()
        assert s.query(SandboxOutbox).count() == 1
        assert s.query(OAuthToken).count() == 1

async def test_campaign_store_creates_and_updates():
    from app.campaign_store import create_campaign, update_campaign
    from app.models import Campaign, CampaignStatus
    from app.database import async_session_factory
    cid = await create_campaign("127.0.0.1", "sandbox", 6)
    update_campaign(cid, CampaignStatus.completed, sent=5, failed=1)
    async with async_session_factory() as s:
        row = await s.get(Campaign, cid)
        assert row.status == CampaignStatus.completed
        assert row.sent == 5 and row.failed == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_models.py -q`
Expected: FAIL — `SandboxOutbox` / `campaign_store` missing.

- [ ] **Step 3: Implement config, models, store, migration**

- Add config values with the defaults from the spec, parsing booleans as `os.getenv(...).lower() in ("1", "true", "yes")`.
- `SandboxOutbox`: columns exactly as the spec table; `created_at` defaults to `datetime.now(timezone.utc)`.
- `OAuthToken`: `email` unique/indexed, `encrypted_refresh_token` Text, `scopes` Text, `updated_at`.
- `create_campaign` inserts `Campaign(client_ip=..., mode=..., status=CampaignStatus.pending, total=total)` and returns `id`.
- `update_campaign` loads the row, sets `status`, and sets `sent`/`failed` only when not `None`, then commits.
- Add `cryptography>=42.0.0` to `requirements.txt`.
- Alembic revision creates both tables with the same columns; use `sa.ForeignKey("campaigns.id")` and `sa.ForeignKey("companies.id")`, and `down_revision = "a77a0055302f"`.

- [ ] **Step 4: Install and verify**

Run: `python -m pip install -r requirements.txt`
Run: `python -m pytest tests/test_models.py -q`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_app.py -q`
Expected: 16 passed.

---

### Task 2: Adapter contract, MIME builder, SMTP adapter with bounded backoff

**Files:**
- Create: `app/adapters/__init__.py`
- Create: `app/adapters/base.py`
- Create: `app/adapters/mime.py`
- Create: `app/adapters/smtp.py`
- Modify: `app/mailer.py` (re-export helpers only in this task)
- Test: `tests/test_adapters.py`

**Interfaces:**
- Produces: `DeliveryResult(success: bool, status: str, message: str = "", attempts: int = 1, retryable: bool = False, metadata: dict[str, Any] = field(default_factory=dict))`.
- Produces: `EmailDeliveryAdapter` with abstract `send(recipient_email, subject, body, cv_bytes, cv_filename, metadata=None) -> DeliveryResult`, plus default `verify() -> tuple[bool, str]` and `close() -> None`.
- Produces: `build_message(sender_email, recipient_email, subject, body, cv_bytes, cv_filename) -> MIMEMultipart` and `validate_message(msg, expected_cv_size) -> tuple[bool, str]`.
- Produces: `SmtpGmailAdapter(sender_email, app_password, *, host=SMTP_HOST, port=SMTP_PORT, timeout=SMTP_TIMEOUT, max_retries=SEND_MAX_RETRIES, retry_base_seconds=SEND_RETRY_BASE_SECONDS, sleep=time.sleep, smtp_factory=smtplib.SMTP)`.

- [ ] **Step 1: Write the failing retry test**

In `tests/test_adapters.py`:

```python
class FakeSMTP:
    def __init__(self, *a, **k): self.sent = 0
    def ehlo(self): pass
    def starttls(self): pass
    def login(self, *a): pass
    def send_message(self, msg):
        self.sent += 1
        if self.sent <= 3:
            raise smtplib.SMTPServerDisconnected("dropped")
    def quit(self): pass

def test_smtp_retries_transient_errors_with_backoff():
    from app.adapters.smtp import SmtpGmailAdapter
    sleeps = []
    adapter = SmtpGmailAdapter(
        "a@gmail.com", "abcd efgh ijkl mnop",
        smtp_factory=FakeSMTP, sleep=sleeps.append,
    )
    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")
    assert result.success is True
    assert result.attempts == 4
    assert sleeps == [1.0, 2.0, 4.0]
```

Also add:

```python
def test_smtp_auth_error_fails_fast():
    class BadAuth(FakeSMTP):
        def login(self, *a): raise smtplib.SMTPAuthenticationError(535, b"bad")
    from app.adapters.smtp import SmtpGmailAdapter
    sleeps = []
    adapter = SmtpGmailAdapter(
        "a@gmail.com", "abcd efgh ijkl mnop",
        smtp_factory=BadAuth, sleep=sleeps.append,
    )
    result = adapter.send("b@x.com", "S", "B", b"%PDF-1.4", "cv.pdf")
    assert result.success is False
    assert result.attempts == 1
    assert result.retryable is False
    assert sleeps == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: FAIL — `app.adapters.smtp` missing.

- [ ] **Step 3: Implement the contract, MIME helpers, and SMTP adapter**

- `mime.py` moves the existing `build_message` body unchanged and adds `validate_message`: serialize with `msg.as_bytes()`, reparse with `email.message_from_bytes`, require multipart, a `text/plain` part, and one `application/pdf` part whose decoded payload length equals `len(cv_bytes)`. Return `(True, "")` or `(False, reason)`.
- `smtp.py` keeps `clean_app_password`, lazy `_connect()` (`ehlo -> starttls -> ehlo -> login`), and reconnects after a transient failure.
- Transient errors: `smtplib.SMTPServerDisconnected`, `SMTPConnectError`, `SMTPSenderRefused`, `TimeoutError`, `OSError`. Permanent: `SMTPAuthenticationError`, `SMTPRecipientsRefused`, anything else.
- `send` loops up to `1 + max_retries`; on transient error closes the connection, sleeps `retry_base_seconds * 2**retry_index`, then reconnects. On auth failure returns immediately with the existing App Password guidance text.
- `verify()` uses the same connect sequence and returns the existing human-readable messages from `verify_gmail_login`.
- In `app/mailer.py`, replace the local `build_message` with `from app.adapters.mime import build_message`, and make `verify_gmail_login` delegate to `SmtpGmailAdapter(...).verify()` so imports keep working.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_app.py -q`
Expected: 16 passed.

---

### Task 3: Sandbox adapter, sample CV generator, separate outbox

**Files:**
- Create: `app/adapters/sandbox.py`
- Create: `app/sandbox.py`
- Test: `tests/test_adapters.py` (append)

**Interfaces:**
- Produces: `SandboxAdapter(session_factory=sync_session_factory, latency_seconds=SANDBOX_DELAY_SECONDS, sleep=time.sleep)`.
- Produces: `SAMPLE_CV_FILENAME = "ReachTech_Sample_CV.pdf"`, `DEMO_PROFILE: dict[str, str]`, `DEMO_COMPANY_COUNT = 6`, `build_sample_cv_pdf() -> bytes`.
- `DEMO_PROFILE` keys: `template_id`, `name`, `role`, `academic_background`, `phone`, `portfolio_url`, `custom_note`.

- [ ] **Step 1: Write the failing tests**

```python
def test_sandbox_writes_outbox_and_never_uses_smtp(tmp_path, monkeypatch):
    import smtplib
    from app.adapters.sandbox import SandboxAdapter
    from app.models import SandboxOutbox
    from app.sandbox import build_sample_cv_pdf
    def boom(*a, **k): raise AssertionError("sandbox must not use SMTP")
    monkeypatch.setattr(smtplib, "SMTP", boom)
    pdf = build_sample_cv_pdf()
    sleeps = []
    adapter = SandboxAdapter(latency_seconds=0.5, sleep=sleeps.append)
    result = adapter.send(
        "info@Northstar Labs.com", "Subject", "Body", pdf, "cv.pdf",
        {"job_id": "j1", "company_id": 1, "company_name": "Northstar Labs",
         "sender_email": "demo@reachtech.local", "campaign_id": None},
    )
    assert result.success is True and result.status == "sent"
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
        assert row.mime_valid is False and row.error_message

def test_sample_cv_is_valid_pdf():
    from app.sandbox import build_sample_cv_pdf
    from app.security import validate_pdf_content
    data = build_sample_cv_pdf()
    assert data.startswith(b"%PDF-")
    assert validate_pdf_content(data, "sample.pdf").endswith(".pdf")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: FAIL — `app.adapters.sandbox` missing.

- [ ] **Step 3: Implement sandbox adapter and sample CV**

- `SandboxAdapter.send` builds the message via `mime.build_message`, validates via `mime.validate_message`, sleeps `latency_seconds`, then inserts one `SandboxOutbox` row in a sync transaction using metadata keys with `.get`.
- Persist the row even when MIME validation fails; set `mime_valid=False` and `error_message`.
- Return `DeliveryResult(success=..., status="sent"|"failed", attempts=1, metadata={"job_id": ...})`.
- `build_sample_cv_pdf` emits a deterministic one-page PDF with correct xref offsets: build the object strings, compute byte offsets, write `xref`, trailer, `startxref`, `%%EOF`. Content uses the `DEMO_PROFILE` identity (Layla Haddad, junior IT/frontend, University of Jordan, Amman) and short skills/education lines.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_adapters.py tests/test_app.py -q`
Expected: all pass.

---

### Task 4: OAuth adapter, Fernet token store, adapter factory

**Files:**
- Create: `app/adapters/oauth.py`
- Create: `app/adapters/factory.py`
- Test: `tests/test_adapters.py` (append)

**Interfaces:**
- Produces: `OAuthNotConfigured(Exception)`.
- Produces: `OAuthTokenStore(session_factory=sync_session_factory, fernet_key=None)` with `save(email, refresh_token, scopes=GMAIL_SEND_SCOPE)` and `load(email) -> str | None`.
- Produces: `GmailOAuthAdapter(sender_email, *, session_factory=sync_session_factory, client_id=None, client_secret=None, enabled=None, max_retries=SEND_MAX_RETRIES, retry_base_seconds=SEND_RETRY_BASE_SECONDS, sleep=time.sleep)` with `verify()` and `send(...)`.
- Produces: `build_adapter(mode: str, *, sender_email: str, app_password: str = "", sandbox_adapter=None) -> EmailDeliveryAdapter`. Raises `ValueError` for unknown modes.

- [ ] **Step 1: Write the failing tests**

```python
def test_oauth_token_roundtrip():
    from cryptography.fernet import Fernet
    from app.adapters.oauth import OAuthTokenStore
    key = Fernet.generate_key().decode()
    store = OAuthTokenStore(fernet_key=key)
    store.save("s@gmail.com", "refresh-123")
    assert store.load("s@gmail.com") == "refresh-123"
    assert store.load("missing@gmail.com") is None

def test_fernet_key_required():
    from app.adapters.oauth import OAuthTokenStore, OAuthNotConfigured
    with pytest.raises(OAuthNotConfigured):
        OAuthTokenStore(fernet_key=None).save("s@gmail.com", "x")

def test_factory_refuses_oauth_when_disabled(monkeypatch):
    from app.adapters import factory
    monkeypatch.setattr(factory, "GMAIL_OAUTH_ENABLED", False)
    adapter = factory.build_adapter("live", sender_email="a@gmail.com", app_password="abcd efgh ijkl mnop")
    assert adapter.name == "smtp"

def test_factory_selects_oauth_when_enabled_and_password_missing(monkeypatch):
    from app.adapters import factory
    monkeypatch.setattr(factory, "GMAIL_OAUTH_ENABLED", True)
    adapter = factory.build_adapter("live", sender_email="a@gmail.com", app_password="")
    assert adapter.name == "oauth"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: FAIL — modules missing.

- [ ] **Step 3: Implement OAuth and factory**

- `OAuthTokenStore` imports `Fernet` lazily inside methods; missing/blank key raises `OAuthNotConfigured("FERNET_KEY is required for OAuth token storage.")`. `save` upserts by email; `load` decrypts and returns the token or `None`.
- `GmailOAuthAdapter` imports `google.oauth2.credentials` and `googleapiclient.discovery` lazily in `_service()`. Missing libraries or config raise `OAuthNotConfigured` with an actionable message. `verify()` returns `(False, "No OAuth token stored for ...")` when `load` is empty, otherwise `(True, "OAuth token available.")`.
- `send` builds MIME via `mime.build_message`, base64url-encodes `as_bytes()`, and calls `users().messages().send(userId="me", body={"raw": raw}).execute()`. Retry transport/5xx up to `max_retries`; 401/403 fail immediately. `close()` is a no-op.
- `factory.build_adapter`: `sandbox` returns the provided adapter or `SandboxAdapter()`; `live` returns `GmailOAuthAdapter` only when `GMAIL_OAUTH_ENABLED` is true and `clean_app_password(app_password)` is empty, otherwise `SmtpGmailAdapter`.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_adapters.py -q`
Expected: PASS.

---

### Task 5: Job state machine, sandbox rate limit, campaign row transitions

**Files:**
- Modify: `app/jobs.py`
- Modify: `app/security.py`
- Test: `tests/test_jobs.py`

**Interfaces:**
- Produces: `JobStatus` enum (`queued`, `running`, `completed`, `cancelled`, `failed`), `ALLOWED_TRANSITIONS`, `InvalidTransition`.
- Produces: `CampaignJob.status` read-only property, `transition_to(new: JobStatus) -> None`, `mark_finished(status: JobStatus, error_message: str | None = None) -> bool`.
- Produces: `JobManager.create_job(client_ip: str, total: int, mode: str = "live", campaign_id: int | None = None) -> CampaignJob`.
- Produces: `SimpleRateLimiter.can_start_sandbox(ip) -> tuple[bool, str]`, `mark_sandbox_started(ip)`, `mark_sandbox_finished(ip)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_allowed_transitions():
    from app.jobs import CampaignJob, JobStatus
    j = CampaignJob("id", "127.0.0.1", 1)
    j.transition_to(JobStatus.running)
    j.transition_to(JobStatus.completed)
    assert j.status == JobStatus.completed

def test_invalid_transition_raises():
    from app.jobs import CampaignJob, JobStatus, InvalidTransition
    j = CampaignJob("id", "127.0.0.1", 1)
    with pytest.raises(InvalidTransition):
        j.transition_to(JobStatus.completed)

def test_mark_finished_is_idempotent():
    from app.jobs import CampaignJob, JobStatus
    j = CampaignJob("id", "127.0.0.1", 1)
    j.transition_to(JobStatus.running)
    assert j.mark_finished(JobStatus.cancelled, "stop") is True
    assert j.mark_finished(JobStatus.completed) is False
    assert j.status == JobStatus.cancelled

def test_sandbox_limits_are_separate():
    from app.security import SimpleRateLimiter
    r = SimpleRateLimiter()
    assert r.can_start_sandbox("1.1.1.1")[0] is True
    r.mark_sandbox_started("1.1.1.1")
    assert r.can_start_sandbox("1.1.1.1")[0] is False
    assert r.can_start_campaign("1.1.1.1")[0] is True
    r.mark_sandbox_finished("1.1.1.1")
    assert r.can_start_sandbox("1.1.1.1")[0] is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_jobs.py -q`
Expected: FAIL — `JobStatus`/`InvalidTransition` missing.

- [ ] **Step 3: Implement**

- `CampaignJob.__init__` takes `mode="live"`, `campaign_id=None`, sets `_status = JobStatus.queued`.
- `transition_to` raises `InvalidTransition(f"{old.value} -> {new.value} is not allowed")` unless `new in ALLOWED_TRANSITIONS[old]`. Guard with `self._lock`.
- `mark_finished`: under lock, return `False` if status is terminal; otherwise `transition_to(status)`, set error/finished_at, release the limiter bucket by mode, then push exactly one `finished` event and return `True`.
- `to_dict()` serializes `status.value`, adds `mode` and `campaign_id`.
- `JobManager.get_active_count` compares against `JobStatus.queued/running` values.
- `create_job` checks the global cap, creates the job, and calls `mark_sandbox_started` or `mark_campaign_started` by mode.
- `cancel_job` sets `cancel_event`, calls `mark_finished(JobStatus.cancelled, ...)`, returns `True` only if that emitted.
- `security.py` adds separate dicts `_sandbox_campaigns` and `_active_sandbox_jobs` with the same sliding-window logic and `SANDBOX_MAX_PER_IP_PER_HOUR`.
- Update `tests/test_app.py::_reset_rate_limiter` to clear the two new dicts.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_jobs.py tests/test_app.py -q`
Expected: all pass.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_jobs.py -q`
Expected: PASS.

---

### Task 6: Worker refactor to adapters and campaign persistence

**Files:**
- Modify: `app/mailer.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: `CampaignJob`, `JobStatus`, `create_campaign`/`update_campaign`, `EmailDeliveryAdapter`.
- Produces: `run_campaign_worker(job: CampaignJob, sender_email: str, adapter: EmailDeliveryAdapter, profile_data: dict, companies: list[Company], cv_bytes: bytes, cv_filename: str) -> None`.
- Produces: `send_test_email(...)` unchanged signature, implemented with `SmtpGmailAdapter`.

- [ ] **Step 1: Write the failing test**

```python
def test_worker_completes_and_updates_campaign():
    from app.jobs import CampaignJob, JobStatus
    from app.mailer import run_campaign_worker
    from app.adapters.base import DeliveryResult
    from app.companies import Company
    class FakeAdapter:
        name = "fake"
        def send(self, *a, **k): return DeliveryResult(True, "sent")
        def close(self): pass
    job = CampaignJob("j", "127.0.0.1", 1, mode="sandbox", campaign_id=None)
    run_campaign_worker(job, "demo@reachtech.local", FakeAdapter(), {
        "template_id": "internship", "name": "Layla", "role": "IT",
        "academic_background": "", "phone": "", "portfolio_url": "", "custom_note": "",
    }, [Company(1, "Northstar Labs", "info@Northstar Labs.com")], b"%PDF-1.4 x", "cv.pdf")
    assert job.status == JobStatus.completed
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_worker.py -q`
Expected: FAIL — worker signature still takes `app_password`.

- [ ] **Step 3: Implement the worker**

- Remove direct `smtplib`, `build_message`, and `verify_gmail_login` policy from the worker; `verify_gmail_login` delegates to `SmtpGmailAdapter`.
- `job.transition_to(JobStatus.running)`; if `job.campaign_id`, `update_campaign(..., CampaignStatus.running)`.
- For each company: check `job.cancel_event` or terminal status and return; set `current_company`; for **live only**, check suppression and `_is_within_cooldown` and record skips with `campaign_id`.
- Render, then call `adapter.send(recipient, subject, body, cv_bytes, cv_filename, metadata={...})` using `job.job_id`, `job.campaign_id`, `job.mode`, company id/name, sender.
- Live: always write a `DeliveryLog` with `campaign_id` and final status (`sent`, `failed`, `skipped`, `suppressed`).
- Sandbox: never write `DeliveryLog`; the adapter already wrote the outbox row.
- Counters and SSE payloads stay identical (`sent`, `failed`, `current`, `total`, `company`, `status`, `time`).
- Delay only when `job.mode == "live"` and not the last company; use the existing cancellable 0.2s chunks.
- Final: if terminal, return; else `mark_finished(JobStatus.completed)`; update campaign row with counts. On exception, `mark_finished(JobStatus.failed, str(e))` and update campaign `failed`.
- `finally`: `adapter.close()`, `del cv_bytes`, clear the password local.
- `send_test_email` builds `SmtpGmailAdapter(sender, password)` and sends to the sender with the `[TEST PREVIEW]` subject; return the same success/error strings.

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_worker.py tests/test_app.py -q`
Expected: all pass.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest tests/test_worker.py -q`
Expected: PASS.

---

### Task 7: API — mode-aware start, sandbox endpoints, cancel persistence

**Files:**
- Modify: `app/main.py`
- Test: `tests/test_sandbox_api.py`

**Interfaces:**
- Consumes: `build_adapter`, `SandboxAdapter`, `DEMO_PROFILE`, `SAMPLE_CV_FILENAME`, `build_sample_cv_pdf`, `job_manager`, `create_campaign`, `update_campaign`.
- Produces: `POST /api/campaigns/start` with `mode: str = Form("live")`; response includes `mode` and `campaign_id`.
- Produces: `GET /api/sandbox/outbox?job_id=` → `{"items": [...]}`, cap 200.
- Produces: `GET /api/sandbox/sample-cv` → PDF attachment.

- [ ] **Step 1: Write the failing integration tests**

```python
def test_sandbox_campaign_end_to_end(test_client):
    _reset_rate_limiter()
    res = test_client.post("/api/campaigns/start", data={
        "mode": "sandbox", "name": "Layla Haddad", "role": "Junior IT",
        "company_ids": "1,2", "template_id": "internship",
    })
    assert res.status_code == 200
    job_id = res.json()["job_id"]
    for _ in range(40):
        status = test_client.get(f"/api/campaigns/{job_id}").json()["status"]
        if status in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.1)
    assert status == "completed"
    outbox = test_client.get(f"/api/sandbox/outbox?job_id={job_id}").json()["items"]
    assert len(outbox) == 2
    assert outbox[0]["cv_filename"] and outbox[0]["cv_size_bytes"] > 0
    assert outbox[0]["mime_valid"] is True

def test_sandbox_writes_no_live_delivery_logs(test_client):
    # run one sandbox campaign, then assert DeliveryLog has no rows for that job's recipients
    ...

def test_sandbox_outbox_is_scoped_and_capped(test_client):
    assert test_client.get("/api/sandbox/outbox?job_id=missing").json()["items"] == []
    # insert 205 rows for one job, assert len(items) == 200 and newest first
    ...

def test_sandbox_respects_opt_out(test_client):
    test_client.post("/api/public/opt-out", json={"email": "info@Northstar Labs.com"})
    res = test_client.post("/api/campaigns/start", data={
        "mode": "sandbox", "name": "Layla", "role": "IT",
        "company_ids": "1,2", "template_id": "internship",
    })
    assert res.status_code == 200
    assert res.json()["total"] == 1
```

Add `test_sandbox_rate_limit_and_cancel` that starts one sandbox, asserts a second start returns 429, cancels the first, waits, then asserts the slot is free.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_sandbox_api.py -q`
Expected: FAIL — `mode`/sandbox routes missing.

- [ ] **Step 3: Implement the API**

- Change start signature: `sender_email: str = Form("")`, `app_password: str = Form("")`, `mode: str = Form("live")`, `cv_file: UploadFile | None = File(None)`.
- Reject modes outside `{"live", "sandbox"}` with 400.
- Rate limit before work: sandbox → `can_start_sandbox`, live → `can_start_campaign`.
- CV: read and validate the upload when present; sandbox with no upload uses `build_sample_cv_pdf()` and `SAMPLE_CV_FILENAME`; live with no upload returns 400.
- Sender: sandbox defaults to `demo@reachtech.local` and ignores the password; live requires a valid sender and a working adapter `verify()` (SMTP App Password or stored OAuth token) before creating anything.
- Build adapter via `build_adapter(mode, sender_email=..., app_password=...)`.
- Create job with `mode`; create campaign row via `await create_campaign(ip, mode, len(selected))`; set `job.campaign_id`; on failure mark the job failed and return 503/400.
- Start the thread with `adapter=adapter`, no password.
- Cancel route: after a successful cancel, `await asyncio.to_thread(update_campaign, job.campaign_id, CampaignStatus.cancelled)`.
- `/api/sandbox/outbox`: query `SandboxOutbox` by `job_id`, `order_by(created_at.desc(), id.desc())`, `limit(200)`, return JSON-safe fields (`created_at.isoformat()`).
- `/api/sandbox/sample-cv`: `Response(content=build_sample_cv_pdf(), media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="ReachTech_Sample_CV.pdf"'})`.
- `GET /api/campaigns/{id}` already returns `to_dict()`, now including `mode` and `campaign_id`.

- [ ] **Step 4: Run the integration tests**

Run: `python -m pytest tests/test_sandbox_api.py -q`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest -q`
Expected: all tests pass (existing 16 + new).

---

### Task 8: Frontend — demo mode, simulated outbox, employer opt-out

**Files:**
- Modify: `app/static/index.html`
- Test: manual browser verification (no JS test harness in repo)

**Interfaces:**
- Consumes: `POST /api/campaigns/start` with `mode=sandbox`, `GET /api/sandbox/outbox?job_id=`, `GET /api/sandbox/sample-cv`, `POST /api/public/opt-out`.
- Produces: new DOM ids `btnDemoMode`, `demoBanner`, `btnExitDemo`, `btnViewOutbox`, `outboxDrawer`, `outboxList`, `outboxEmpty`, `btnCloseOutbox`, `btnOptOut`, `optOutDialog`, `optOutEmail`, `optOutReason`, `optOutError`, `btnOptOutSubmit`.

- [ ] **Step 1: Add markup and styles**

- Demo control near the intro facts: `btnDemoMode` labelled “Try demo mode (No Gmail needed)”.
- `demoBanner` above `.workspace` with “Demo mode Â· nothing is sent” and `btnExitDemo`.
- `btnViewOutbox` in the progress modal footer (hidden by default, shown only for sandbox runs).
- `<dialog id="outboxDrawer">` with a `<header>`, `outboxList`, `outboxEmpty`, and `btnCloseOutbox`. Use the existing card/border/token language; full-height right sheet, scrollable body.
- `<dialog id="optOutDialog">` with a form (`optOutEmail`, `optOutReason`), inline `optOutError`, `btnOptOutSubmit`.
- Footer adds a `btnOptOut` link labelled “Employer opt-out”.
- Styles reuse existing CSS variables; add reduced-motion-safe transitions only.

- [ ] **Step 2: Add demo state and behaviour**

- Add `let demoMode = false; let demoSampleFile = null;`
- `enterDemoMode()`: set `demoMode=true`; fill `inputName`, `inputRole`, `inputAcademic`, `inputPhone`, `inputPortfolio`, `inputCustomNote` with the demo profile; select the first 6 companies; render the list; fetch `/api/sandbox/sample-cv`, convert the blob to a `File` named `ReachTech_Sample_CV.pdf`, call `handleFileSelect(file)`; disable `inputSenderEmail`/`inputAppPassword` and mark the sender section “Not required in demo mode”; hide `btnSendTest`; show banner; `updateSelectedCount(); updateLivePreview();`.
- `exitDemoMode()`: clear demo-filled fields, remove the sample file if still attached, select all companies, re-enable sender inputs, restore `btnSendTest`, hide banner, reset labels and estimate.
- Demo profile values are constants in the script (Layla Haddad, Junior IT / frontend, University of Jordan, etc.).
- `getFormData()` takes `{ demo }`: in demo, skip sender/password validation, append `mode=sandbox`, omit password; in live, append `mode=live` and keep current validation.
- `updateSelectedCount()`: in demo, primary label is “Run demo campaign” / “Run demo for N companies” and the estimate is `~${Math.max(1, Math.round(count * 0.5))}s`; live keeps the 3.5s/minute copy.
- Start click: confirm copy is mode-aware (“Run the demo for N companies? Nothing leaves this machine.”); spinner says “Starting demo…” in demo; pass `openProgressModal(total, demoMode)`.
- `openProgressModal(total, isDemo)`: demo subtitle says simulated delivery; sandbox-only.
- On `finished`: if demo, show `btnViewOutbox` and store `currentJobId`; clicking it opens the drawer and fetches the outbox.
- `openOutbox(jobId)`: show drawer, render a loading line, fetch `/api/sandbox/outbox?job_id=`, render each item with DOM APIs (`textContent` only) as `<details>` rows: company, recipient, subject, full body, CV filename + size, MIME badge, timestamp. Show `outboxEmpty` when the list is empty. On error show an inline message.
- `btnCloseOutbox` closes the dialog; Escape closes natively.

- [ ] **Step 3: Add opt-out behaviour**

- `btnOptOut` opens `optOutDialog`.
- Submit validates a non-empty email containing `@`; posts JSON `{email, reason}` to `/api/public/opt-out`.
- On success: show the returned message in the dialog, clear the form, and toast success.
- On failure: display `data.detail` inline in `optOutError`; never close on error.
- Disable the submit button while the request is in flight.

- [ ] **Step 4: Verify in the browser**

Run: `python -m uvicorn app.main:app --reload --port 8000`
Manually verify at 1440px and 390px:
- Demo mode fills the sample profile and CV, selects 6 companies, hides password fields, and shows the banner.
- Running the demo completes in a few seconds with live SSE progress.
- “View simulated outbox” lists every email with subject, body, PDF filename/size, and MIME badge.
- “Exit demo” restores normal live mode.
- Footer opt-out opens, validates, posts, and shows success.
- Keyboard: Tab reaches every new control; Escape closes drawers/dialogs.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest -q`
Expected: all pass.

---

### Task 9: Full verification, migration check, docs

**Files:**
- Modify: `agent_workspace.md`
- Modify: `docs/superpowers/specs/2026-11-19-delivery-adapters-sandbox-design.md` (status only)
- Test: full suite + manual smoke

- [ ] **Step 1: Run the full suite**

Run: `python -m pytest -q`
Expected: all tests pass, no warnings that indicate broken behavior.

- [ ] **Step 2: Verify the Alembic revision applies to a copy**

Run against a throwaway DB:
```powershell
$env:DATABASE_URL="sqlite+aiosqlite:///./tmp_migration_check.db"
python -m alembic upgrade head
python -c "import sqlite3; c=sqlite3.connect('tmp_migration_check.db'); print(sorted(r[0] for r in c.execute(\"select name from sqlite_master where type='table'\")))"
Remove-Item tmp_migration_check.db
```
Expected: `sandbox_outbox` and `oauth_tokens` present.

- [ ] **Step 3: Smoke the running app**

Run: `python -m uvicorn app.main:app --reload --port 8000`
Check `/health`, `/api/companies`, `/api/sandbox/sample-cv`, then run one demo campaign and confirm outbox rows and no live delivery logs.

- [ ] **Step 4: Update project docs**

- `agent_workspace.md`: add adapters, sandbox outbox, state machine, new env vars, and the demo flow.
- Design doc: change `Status: awaiting approval` to `Status: implemented`.

- [ ] **Step 5: Final checkpoint**

Run: `python -m pytest -q`
Expected: all pass.

---

## Self-Review Notes

- **Spec coverage:** adapters (Tasks 2—4), sandbox outbox + sample CV (Task 3), state machine + persisted campaigns (Tasks 1, 5, 6), mode-aware API + rate limits (Task 7), demo UI/outbox/opt-out (Task 8), tests (each task), migration (Tasks 1, 9).
- **Type consistency:** `DeliveryResult`, `send(...)`, `build_adapter`, `JobStatus`, `CampaignJob.campaign_id`, `SandboxOutbox` fields, and outbox response keys are used with the same names throughout.
- **Review Focus tests:** network isolation (Task 3), cancel/slot release (Tasks 5, 7), OAuth-without-token (Tasks 4, 7), outbox scope/cap (Task 7), suppression in sandbox (Task 7).
- **No commit steps:** the working directory is not a git repository; checkpoints are test runs as stated in Global Constraints.
