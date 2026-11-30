# Delivery Adapters, Campaign State Machine, and Recruiter Sandbox — Design

Date: 2026-11-19
Status: awaiting approval
Branch: current working tree (no git repo)

## Intent

Open the email transport layer behind explicit adapters so the platform can send
real mail, simulate it safely for recruiters, or move to Gmail OAuth2 without
touching the campaign worker. At the same time, make campaign and per-email
states explicit and durable, and give employers a visible opt-out path.

The primary new user is a recruiter or hiring manager who lands on the site and
wants to see the product work without handing over a Gmail App Password. The
secondary user is the maintainer, who needs a transport layer they can extend
and a campaign history they can trust after a restart.

## Goals

1. One `EmailDeliveryAdapter` contract. The worker depends on it, never on
   `smtplib` or a provider SDK directly.
2. `SmtpGmailAdapter` preserves current Gmail App Password behaviour, adds
   bounded exponential backoff for transient failures, and fails immediately on
   authentication failures.
3. `SandboxAdapter` runs the real background pipeline with 0.5s simulated
   latency, validates MIME structure, and persists every generated email plus
   PDF metadata to a dedicated `sandbox_outbox` table.
4. `GmailOAuthAdapter` exists as a clean, flag-gated replacement path using the
   `gmail.send` scope and Fernet-encrypted refresh-token storage.
5. Campaign jobs have an explicit state machine: `queued -> running ->
   completed | cancelled | failed`. Invalid transitions raise.
6. Campaign rows are persisted and updated on every transition; `delivery_logs`
   records every live email's final state and survives restarts.
7. A recruiter can click "Try demo mode", get a filled sample profile with a
   built-in junior IT CV, run a sandbox campaign, watch live SSE progress, and
   inspect a simulated outbox of every message.
8. The footer exposes an employer opt-out flow wired to the existing
   `POST /api/public/opt-out`.

## Non-goals

- Resumable campaigns after a process restart. Jobs remain in memory; the
  durable record is the `campaigns` row and its delivery logs.
- An OAuth onboarding UI. The adapter, token storage, and env gate ship; token
  provisioning is an operator action.
- Editing the generated email per company.
- Storing PDF bytes in the database. Only filename and size are persisted for
  the sandbox outbox.
- Sending sandbox mail to real addresses under any circumstances.

## Anti-goals

- A demo run must never make an external network call, consume a Gmail
  credential, or create a successful `delivery_logs` row that later triggers the
  real-send cooldown.
- A transient SMTP failure must never be retried with no bound, and an auth
  failure must never be retried.
- The demo must not be a fake progress animation; it must run the same worker,
  job manager, and SSE stream as a live campaign.

## Constraints

- Python 3.13, FastAPI, SQLAlchemy 2.0, SQLite locally with Alembic.
- The background worker is a synchronous daemon thread; routes are async. The
  adapter layer is synchronous to match the worker, and the OAuth adapter uses
  the synchronous Google client inside that thread.
- Existing tests use a session-scoped `TestClient` and a temporary file DB.
- Existing public API shapes must remain compatible: `/api/companies`,
  `/api/preview`, `/api/test-email`, `/api/campaigns/start`,
  `/api/campaigns/{id}`, `/api/campaigns/{id}/stream`, `/api/campaigns/{id}/cancel`.
- Existing UI is the hand-built "quiet console" page; new UI must reuse its
  tokens and component vocabulary.

## Approaches Considered

- **A. Adapter-first with a dedicated sandbox outbox (chosen).** Adapters own
  transport and retry; the worker owns orchestration and persistence; sandbox
  writes only to `sandbox_outbox`.
- **B. Minimal adapter swap.** Would leave status strings, campaign rows unused,
  and demo state only in memory. Rejected: does not meet the state-machine,
  persistence, or "inspect after the run" requirements.
- **C. Fully persistent, resumable campaigns.** Would move jobs into the DB and
  resume sends after restart. Rejected: large migration and duplicate-send risk
  with no user-visible gain for this release.

Decision recorded with the human: sandbox history is **separate** from live
delivery history. Suppression still applies to sandbox selection, but sandbox
never affects cooldown, dedup, or live logs.

### Resolved scope decisions

- **Demo is a showcase, not a batch.** Entering demo mode pre-selects 6
  representative companies (first 6 by id, shuffled display order fixed in the
  UI code). Sandbox pacing is the adapter's `SANDBOX_DELAY_SECONDS` only;
  `SEND_DELAY_SECONDS` does not apply to sandbox. The default demo finishes in
  roughly 3 seconds. The user may select more, up to all active companies
  (currently 61, about 30 seconds).
- **Sandbox has its own rate-limit budget.** Sandbox starts do not consume the
  live campaign quota (1 active / 3 per hour per IP). They use a separate
  limiter bucket: 1 active sandbox per IP and
  `SANDBOX_MAX_PER_IP_PER_HOUR=10` per hour, while still counting toward the
  global `MAX_CONCURRENT_JOBS` thread cap.
- **OAuth is a live transport option, not a third mode.** `POST
  /api/campaigns/start` continues to accept only `live|sandbox`. In the live
  branch, if `GMAIL_OAUTH_ENABLED=true` and no `app_password` is supplied, the
  factory selects `GmailOAuthAdapter` and start verifies that a stored token
  exists instead of calling `verify_gmail_login`. If an App Password is
  supplied, SMTP is used as today. No OAuth onboarding UI ships.
- **Outbox reads are bounded.** `GET /api/sandbox/outbox` returns at most 200
  rows, newest first.

## Architecture

```
app/adapters/
  base.py        DeliveryResult + EmailDeliveryAdapter ABC
  mime.py        build_message() + MIME validation helper
  smtp.py        SmtpGmailAdapter (backoff, auth fail-fast, verify)
  sandbox.py     SandboxAdapter (0.5s latency, MIME check, outbox insert)
  oauth.py       GmailOAuthAdapter + OAuthTokenStore (Fernet)
  factory.py     build_adapter(mode, ...) + auth requirement rules

app/mailer.py    campaign worker + test-email helper (no raw SMTP policy)
app/jobs.py      JobStatus enum, transition table, CampaignJob, JobManager
app/models.py    + SandboxOutbox, OAuthToken
app/main.py      mode-aware campaign start, sandbox endpoints
app/sandbox.py   sample CV PDF generator + demo profile constants
```

### Adapter contract

```python
@dataclass(frozen=True)
class DeliveryResult:
    success: bool
    status: str                      # "sent" | "failed"
    message: str = ""
    attempts: int = 1
    retryable: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

class EmailDeliveryAdapter(ABC):
    name: str
    def send(self, recipient_email: str, subject: str, body: str,
             cv_bytes: bytes, cv_filename: str,
             metadata: dict[str, Any] | None = None) -> DeliveryResult: ...
    def close(self) -> None: ...
```

`metadata` carries `company_id`, `company_name`, `campaign_id`, `job_id`,
`sender_email`, and `mode`. Adapters may ignore keys they do not need.

### SmtpGmailAdapter

- Constructor takes sender, app password, host/port/timeout, and injectable
  `sleep` + `max_retries` (default 3), so tests do not wait.
- Lazy connect: `ehlo -> starttls -> ehlo -> login`; reuses one connection
  across sends; reconnects after a disconnect.
- Retries transient errors only:
  `SMTPServerDisconnected`, `SMTPConnectError`, `SMTPServerDisconnected`,
  `SMTPSenderRefused`, `TimeoutError`, `OSError`.
  Backoff is `base * 2**n` seconds (default base 1s): 1s, 2s, 4s.
  Total attempts = 1 + 3 retries.
- Permanent failures: `SMTPAuthenticationError`, `SMTPRecipientsRefused`,
  malformed input. No retry. Auth errors return a human-readable message
  pointing at App Passwords.
- `verify()` performs connect/login/quit and returns `(bool, message)`; this
  backs `/api/test-email` and live campaign start.
- `close()` quits and clears credentials.

### SandboxAdapter

- Constructor takes a sync session factory, `latency_seconds=0.5`, and
  injectable `sleep`.
- `send`:
  1. Build the MIME message with the same `mime.build_message` used by live mail.
  2. Validate it by parsing the serialized bytes: multipart message, a
     `text/plain` body, one `application/pdf` attachment whose payload size
     equals `len(cv_bytes)`.
  3. Sleep `latency_seconds`, injected in tests.
  4. Insert a `SandboxOutbox` row in a transaction.
  5. Return `DeliveryResult(success=True, status="sent", ...)`.
- No suppression or cooldown logic here; the worker owns selection-time
  suppression. The adapter performs no I/O beyond the local DB.
- A MIME validation failure returns `success=False`; the row is still written
  with `mime_valid=False` and the error message so the failure is visible.

### GmailOAuthAdapter

- Enabled only when `GMAIL_OAUTH_ENABLED=true`; otherwise construction raises
  `OAuthNotConfigured`. The factory selects it only in the live branch when the
  flag is true and the request carries no App Password. Live start then checks
  for a stored token for the sender and fails with a clear configuration error
  if none exists.
- Scope: exactly `https://www.googleapis.com/auth/gmail.send`.
- Refresh token stored in `oauth_tokens` (one row per sender), encrypted with
  Fernet. Key from `FERNET_KEY` (URL-safe base64, 32 bytes). Missing key or
  token yields a clear configuration error, never a fabricated send.
- `send` builds the same MIME, refreshes credentials, and calls Gmail
  `users.messages.send` with base64url-encoded raw bytes.
- Google client imports are lazy so the app and the SMTP/sandbox paths run
  without the Google packages installed. `cryptography` is a normal dependency
  because token storage must fail loudly.
- Retry policy matches SMTP for 5xx/transport errors; 401/403 token errors fail
  immediately and do not loop.

### State machine (`app/jobs.py`)

```python
class JobStatus(str, Enum):
    queued, running, completed, cancelled, failed

ALLOWED = {
  queued:    {running, cancelled, failed},
  running:   {completed, cancelled, failed},
  completed: set(),
  cancelled: set(),
  failed:    set(),
}
```

- `CampaignJob.status` is read-only; `transition_to(new)` validates and raises
  `InvalidTransition`.
- `mark_finished(status, error)` is idempotent: it transitions only if the job
  is not already terminal, and pushes exactly one `finished` SSE event.
- Cancel: set `cancel_event`; transition `queued|running -> cancelled`
  immediately so the UI responds, push `finished`, and let the worker observe
  the terminal state at its next checkpoint and exit without a second event.
- Worker: `queued -> running` before the first send; `-> completed` after the
  last company; `-> failed` on an unrecoverable worker error.
- The SSE generator reads only the enum values; `to_dict()` serialises
  `.value`.

### Persistence

New tables:

`sandbox_outbox`
| column | type | notes |
|---|---|---|
| id | int PK | |
| campaign_id | int FK campaigns.id, nullable | |
| job_id | varchar(36), indexed | maps to the SSE job |
| company_id | int FK companies.id, nullable | |
| company_name | varchar(255) | snapshot |
| sender_email | varchar(255) | demo sender |
| recipient_email | varchar(255) | |
| subject | text | |
| body | text | full rendered body |
| cv_filename | varchar(255) | |
| cv_size_bytes | int | |
| mime_valid | bool | |
| error_message | text, nullable | |
| created_at | datetime | UTC |

`oauth_tokens`
| column | type | notes |
|---|---|---|
| id | int PK | |
| email | varchar(255), unique, indexed | |
| encrypted_refresh_token | text | Fernet ciphertext |
| scopes | text | `gmail.send` |
| updated_at | datetime | UTC |

`campaigns` is now actually used: a row is created when a campaign starts
(`status=pending`, `mode`, `total`, `client_ip`), moved to `running` by the
worker, and finalised with `sent`/`failed` counts. `delivery_logs.campaign_id`
is populated for every row.

Sandbox runs create a `Campaign` row with `mode="sandbox"` but **no**
`delivery_logs` rows. Live runs keep the existing suppression/cooldown/dedup
behaviour and log every final state (`sent`, `failed`, `skipped`, `suppressed`).

An Alembic revision adds the two tables for existing databases. Fresh databases
and tests continue to use `Base.metadata.create_all`.

## API

- `POST /api/campaigns/start` gains `mode: str = Form("live")`
  (`live|sandbox`).
  - Live: unchanged validation by default. `app_password` supplied means SMTP
    and `verify_gmail_login` before the job is created. With
    `GMAIL_OAUTH_ENABLED=true` and no `app_password`, the live branch selects
    `GmailOAuthAdapter` and verifies a stored encrypted token for
    `sender_email` instead.
  - Sandbox: `sender_email` defaults to `demo@openjobjo.local`,
    `app_password` is ignored, and `cv_file` is optional. If absent, the
    built-in sample CV is used. No credential verification. Enforced against the
    sandbox limiter (1 active, `SANDBOX_MAX_PER_IP_PER_HOUR` per hour) and the
    global concurrency cap, not the live campaign quota.
  - Response adds `"mode"`.
- `GET /api/sandbox/outbox?job_id=<uuid>` → `{items: [...]}` newest first,
  capped at 200 rows, including subject, body, recipient, company, CV
  filename/size, MIME validity, timestamp. Unknown/empty job id returns an empty
  list.
- `GET /api/sandbox/sample-cv` → `application/pdf`, the generated sample CV with
  `Content-Disposition: attachment; filename="OpenJobJo_Sample_CV.pdf"`.
- `GET /api/campaigns/{id}` adds `mode` and includes the campaign DB id.
- `POST /api/public/opt-out` is unchanged and gets its first UI consumer.

New environment variables (all with safe defaults):

| Variable | Default |
|---|---|
| `SEND_MAX_RETRIES` | `3` |
| `SEND_RETRY_BASE_SECONDS` | `1.0` |
| `SANDBOX_DELAY_SECONDS` | `0.5` |
| `SANDBOX_MAX_PER_IP_PER_HOUR` | `10` |
| `GMAIL_OAUTH_ENABLED` | `false` |
| `FERNET_KEY` | unset |
| `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` | unset |

## Sample CV

`app/sandbox.py` builds a deterministic one-page PDF at runtime with a generic
demo identity (`Layla Haddad`, junior IT / frontend, University of Jordan,
Amman) and a short skills/education block. The PDF is generated with correct
xref offsets and validated by the existing PDF header check. No binary asset is
committed (the repo ignores `*.pdf`).

## Frontend (existing quiet-console design)

- **Demo entry:** a bordered "Try demo mode" control in the page header area
  (near the intro facts), explicitly labelled "No Gmail needed". Activating it:
  - shows a persistent demo banner above the form with an "Exit demo" action;
  - fills name, role, academic background, and personal note with the demo
    profile;
  - selects 6 representative companies instead of all of them;
  - fetches `/api/sandbox/sample-cv`, attaches it to the existing dropzone and
    preview;
  - marks the sending-account section as "Not required in demo mode" and
    disables those inputs;
  - relabels the primary action "Run demo campaign", hides "Send a test", and
    makes the duration estimate mode-aware (0.5s per company, so ~3s for the
    default six).
- **Campaign:** posts the same multipart form with `mode=sandbox`, no password.
  The existing progress modal and SSE stream run unchanged. On completion the
  modal adds "View simulated outbox".
- **Outbox drawer:** right-side sheet, same card/border language, listing each
  simulated delivery with company, recipient, subject, expandable full body,
  PDF filename/size, MIME-valid badge, and time. Empty and loading states are
  real.
- **Opt-out:** footer link "Employer opt-out" opens a small dialog with email
  and optional reason, posts to `/api/public/opt-out`, and reports success or a
  specific validation error inline.
- All new controls are keyboard reachable; the drawer traps focus, closes on
  Escape, and returns focus to its trigger.

## Tests

- `tests/test_adapters.py`
  - Sandbox creates an outbox row with correct metadata; no `smtplib` use; MIME
    marked valid; latency injected.
  - Sandbox invalid MIME records `mime_valid=False`.
  - SMTP retries exactly 3 times on transient disconnects with delays 1, 2, 4
    (sleep mocked), then succeeds.
  - SMTP auth error fails once, immediately, with a non-retryable result.
  - OAuth token encrypt/decrypt round-trips; missing `FERNET_KEY` errors;
    factory refuses OAuth when disabled.
  - Factory selects OAuth only in the live branch with the flag on and no App
    Password.
  - Sandbox does not consume the live campaign quota and enforces its own
    1-active / hourly limit.
- `tests/test_jobs.py`
  - Every allowed transition passes; a sample of invalid transitions raises.
  - `mark_finished` is idempotent and emits one event.
- `tests/test_sandbox_api.py`
  - `POST /api/campaigns/start` with `mode=sandbox` (no credentials, sample CV)
    reaches `completed`; SSE emits `init`, `progress`, `finished`.
  - `/api/sandbox/outbox?job_id=...` returns one item per company with full body
    and PDF filename/size; more than 200 rows returns 200.
  - Sandbox creates no successful `delivery_logs` rows for those recipients.
  - Sandbox limiter enforces 1 active sandbox and the hourly cap without
    consuming live quota.
  - Opt-out still filters companies for subsequent sandbox starts.
- Existing 16 tests must continue to pass.

## File map / estimated effort

- `app/adapters/*` (new, ~450 lines)
- `app/jobs.py` (state machine + campaign link, ~80 lines changed)
- `app/mailer.py` (worker rewired, ~150 lines changed)
- `app/models.py`, `app/config.py`, `app/main.py` (~200 lines)
- `app/sandbox.py` (~90 lines)
- `alembic/versions/<new>.py` (~55 lines)
- `app/static/index.html` (demo banner, outbox drawer, opt-out dialog, ~250 lines)
- tests (~300 lines)

Two working sessions: backend + tests first, then UI against the verified API.

## Risks

- **Thread + SQLite:** sandbox inserts happen on the worker thread using the sync
  session factory, consistent with existing live logging. Tests use a file DB.
- **Cancel race:** immediate `running -> cancelled` plus an idempotent terminal
  guard prevents duplicate `finished` events; the worker exits at its next
  checkpoint.
- **Existing DB drift:** new tables are created by `create_all` at startup; the
  Alembic revision covers deployments that manage schema explicitly.
- **OAuth without credentials:** the path is unit-tested for storage and gating;
  live verification requires operator-supplied tokens and is documented, not
  faked.

## Left to the builder

Exact PDF content, drawer micro-layout, test names, and the Alembic revision id.
