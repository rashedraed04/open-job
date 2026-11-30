# ReachTech (`Email_Automation`) — Complete Project Architecture & AI Context Guide

> **Purpose of this document:** A single, exhaustive technical reference so any AI coding assistant or developer can immediately understand the entire codebase, architecture, data flows, database schema, security invariants, test suite, known gaps, and hosting requirements without re-reading every file.

---

## 1. High-Level Overview

**ReachTech** (`pyproject.toml` name: `cv-email-automation`) is a zero-login, full-stack web application that lets a job seeker upload a PDF CV, extract and review structured skills/projects via a grounded two-stage Gemini AI pipeline, draft company-specific application emails with code-enforced anti-hallucination guardrails, and send them either in a **simulated sandbox** or **live via Gmail** with real-time Server-Sent Events (SSE) progress streaming.

It is the full-stack evolution of the legacy CLI script in `legacy/send_automation.py` (which is git-ignored along with personal PDFs).

### Core Stack
* **Backend:** Python 3.11+ (tested in CI on 3.12 & 3.13), FastAPI, Pydantic v2, Uvicorn
* **Database & ORM:** SQLAlchemy 2.0 (**async** engine for HTTP routes, **sync** engine for the background worker thread and Alembic), Alembic migrations, SQLite (`aiosqlite`) locally / PostgreSQL (`asyncpg` + `psycopg2-binary`) in Docker & production
* **PDF & AI:** PyMuPDF (`pymupdf`) for text extraction and sample PDF generation; `google-genai` SDK for structured JSON output, with a deterministic offline `MockGeminiClient`
* **Email Delivery:** Adapter pattern supporting `SandboxAdapter` (DB outbox), `SmtpGmailAdapter` (`smtplib` STARTTLS on port 587), and `GmailOAuthAdapter` (`google-api-python-client` + Fernet-encrypted refresh tokens)
* **Frontend:** Single-page Vanilla HTML/CSS/JS app (`app/static/index.html`, 2,598 lines) — no JS build step
* **Quality & Infra:** `pytest` + `pytest-asyncio` (69 tests), `ruff` linter, Docker & `docker-compose.yml`, GitHub Actions CI (`.github/workflows/ci.yml`)

---

## 2. System Architecture Diagram

```mermaid
flowchart TD
    UI["Browser SPA (app/static/index.html)"] -->|"REST (JSON / multipart FormData)"| API
    JOBS -->|"SSE (text/event-stream)"| UI

    subgraph API["FastAPI Layer (app/main.py)"]
        R1["GET / & /health & /health/db"]
        R2["GET /api/companies & POST /api/preview"]
        R3["POST /api/cv/parse & POST /api/ai/draft"]
        R4["POST /api/campaigns/start & /cancel & GET /stream"]
        R5["POST /api/test-email & /api/public/opt-out"]
        R6["GET /api/sandbox/outbox & /sample-cv"]
    end

    R3 --> SEC["Security & Rate Limiter (app/security.py)"]
    R4 --> SEC
    R5 --> SEC

    SEC --> AI["Two-Stage AI Pipeline (app/ai/)"]
    AI -->|"Stage 1: PyMuPDF + SHA-256 TTLCache"| GEM["GeminiClient or MockGeminiClient"]
    AI -->|"Stage 2: Deterministic match + Code Validation"| GEM

    R4 --> JOBS["JobManager (app/jobs.py, RAM)"]
    JOBS --> WORKER["Campaign Worker (app/mailer.py, Daemon Thread)"]
    WORKER --> GUARD["Pre-Send Guards: Opt-Out + 30d Cooldown + Idempotency"]
    GUARD --> ADAPTERS["Delivery Adapters (app/adapters/)"]

    subgraph ADAPTERS["Transport Boundary (EmailDeliveryAdapter)"]
        SA["SandboxAdapter -> sandbox_outbox"]
        SM["SmtpGmailAdapter -> smtp.gmail.com:587"]
        OA["GmailOAuthAdapter -> Gmail API v1 + oauth_tokens"]
    end

    API -->|"async_session_factory"| DB[("SQLite / PostgreSQL")]
    WORKER -->|"sync_session_factory"| DB
    ADAPTERS -->|"sync_session_factory"| DB
```

---

## 3. Repository & Module Tree

```text
Email_Automation/
├── app/
│   ├── __init__.py
│   ├── main.py               # FastAPI app, lifespan hook, CORS, all 15 HTTP/SSE routes (543 lines)
│   ├── config.py             # Env configuration loaded via python-dotenv (override=False)
│   ├── database.py           # Async engine/session (routes) + Sync engine/session (worker/Alembic)
│   ├── models.py             # SQLAlchemy 2.0 ORM models (6 tables + 2 enums)
│   ├── companies.py          # Async company DTO queries filtered by is_active and suppressed_emails
│   ├── seed.py               # Idempotent CSV -> DB seeder using per-row savepoints (begin_nested)
│   ├── campaign_store.py     # Durable Campaign row create (async) and status/counter updates (sync)
│   ├── jobs.py               # In-memory JobManager, CampaignJob state machine, SSE asyncio.Queue fan-out
│   ├── mailer.py             # send_test_email() + run_campaign_worker() daemon thread loop
│   ├── security.py           # PDF validation (magic bytes, <=5 MB, filename clean) + SimpleRateLimiter
│   ├── templates_engine.py   # 3 static templates (internship, entry_level, general) + CRLF sanitization
│   ├── sandbox.py            # Demo profile, PyMuPDF sample CV builder, prune_sandbox_outbox(500)
│   ├── ai/
│   │   ├── __init__.py
│   │   ├── extraction.py     # PyMuPDF text extraction + SHA-256 hash; raises ScannedPDFError (<25 chars)
│   │   ├── cache.py          # Thread-safe TTLCache (24h TTL, max 500 entries)
│   │   ├── schemas.py        # Pydantic v2 ParsedCV & DraftedEmail with list deduplicators
│   │   ├── gemini.py         # GeminiClient (google-genai) + deterministic MockGeminiClient
│   │   └── pipeline.py       # Stage 1 parse_cv_bytes() + Stage 2 draft_email(), validate_draft(), fallback
│   ├── adapters/
│   │   ├── __init__.py
│   │   ├── base.py           # EmailDeliveryAdapter ABC + DeliveryResult dataclass
│   │   ├── factory.py        # build_adapter(): routes sandbox / oauth / smtp
│   │   ├── mime.py           # Shared build_message() MIMEMultipart builder & validate_message() checker
│   │   ├── sandbox.py        # SandboxAdapter: MIME check, 0.5s sleep, writes sandbox_outbox, prunes rows
│   │   ├── smtp.py           # SmtpGmailAdapter: Gmail STARTTLS :587, App Password whitespace strip, 3x backoff
│   │   └── oauth.py          # OAuthTokenStore (Fernet encrypted) + GmailOAuthAdapter (Gmail REST API v1)
│   └── static/
│       └── index.html        # Self-contained Vanilla JS SPA (form, AI tag/draft editor, SSE modal, outbox)
├── alembic/
│   ├── env.py                # Wired to app.models.Base.metadata and SYNC_DATABASE_URL
│   └── versions/
│       ├── a77a0055302f_initial_schema.py                 # companies, suppressed_emails, campaigns, delivery_logs
│       └── c3d4e5f6a7b8_sandbox_outbox_and_oauth_tokens.py # sandbox_outbox, oauth_tokens
├── tests/
│   ├── test_app.py           # Integration: seeding, templates, PDF, preview, SSE, cancel, opt-out, cooldown, AI, DB health
│   ├── test_ai.py            # Unit: SHA-256 cache, scanned PDF, invented skills, retry, fallback, <150w, cliché guard
│   ├── test_adapters.py      # Unit: SMTP backoff/auth fail-fast, Sandbox outbox/prune, OAuth Fernet, factory
│   ├── test_jobs.py          # Unit: CampaignJob transitions, idempotent mark_finished, JobManager
│   ├── test_models.py        # Unit: ORM roundtrips, campaign_store, PostgreSQL pool_pre_ping
│   ├── test_sandbox_api.py   # Integration: sandbox campaign end-to-end, outbox API, sample CV, isolation
│   └── test_worker.py        # Unit: worker completion & approved ai_drafts override
├── docs/superpowers/         # Design specs, plans, and implementation ledger
├── legacy/                   # Git-ignored original CLI script (send_automation.py) & personal CV
├── companies.sample.csv      # 61 fictional tech companies on *.example domains (with tech_stack & city)
├── Dockerfile                # Python 3.13-slim container (runs uvicorn on 0.0.0.0:8000)
├── docker-compose.yml        # Postgres 16 + FastAPI app (runs alembic upgrade head then uvicorn)
├── .github/workflows/ci.yml  # Runs ruff check . and pytest -q on Python 3.12 and 3.13
├── .env.example              # Safe documented defaults (DEMO_MODE=true, AI_MOCK_MODE=true)
├── .gitignore                # Ignores .env*, *.pdf, uploads/, legacy/, *.db, caches
├── pyproject.toml            # Project metadata, pytest asyncio settings, ruff rules
├── requirements.txt          # Pinned minimum dependencies
├── README.md                 # Public project documentation
└── agent_workspace.md        # Concise project rules & invariants
```

---

## 4. Dual-Engine Database Layer & Schema

### Why Async + Sync Engines Coexist (`app/database.py`)
1. **FastAPI routes** are `async def` and query via `async_session_factory` (`sqlite+aiosqlite://` locally, `postgresql+asyncpg://` in prod).
2. **The campaign worker** runs inside a `threading.Thread(..., daemon=True)` because `smtplib` and `googleapiclient` are synchronous blocking libraries. It uses `sync_session_factory` (`sqlite://` or `postgresql://`).
3. `_derive_sync_url()` automatically strips `+aiosqlite` and replaces `postgresql+asyncpg` with `postgresql`.
4. `_pool_kwargs(is_sqlite)` returns `{"pool_pre_ping": True}` when running on PostgreSQL so idle-dropped connections (e.g., Supabase pooler) are transparently recycled.
5. **Startup Rule:** In `app/main.py` `lifespan()`, `Base.metadata.create_all` runs **only when `DATABASE_IS_SQLITE` is `True`**. PostgreSQL deployments must run `alembic upgrade head` beforehand (enforced by `test_lifespan_skips_create_all_outside_sqlite`).

### Tables (`app/models.py` + `alembic/versions/`)

| Table | Key Columns & Constraints | Writers / Readers | Purpose |
| :--- | :--- | :--- | :--- |
| `companies` | `id` (PK), `name`, `email` (UNIQUE, idx), `tech_stack` (JSON), `city`, `is_active` | Async write in `seed.py`; async read in `companies.py` | Curated target companies. `tech_stack` is a JSON list used by AI Stage 2 skill matching. |
| `suppressed_emails` | `id` (PK), `email` (UNIQUE, idx), `reason`, `created_at` | Async write in `/api/public/opt-out`; async + sync reads | Global opt-out list. Checked when listing companies AND before every worker send. |
| `campaigns` | `id` (PK), `client_ip`, `mode` (`sandbox`\|`live`), `status` (`CampaignStatus`), `total`, `sent`, `failed`, `created_at` | Async create + sync updates via `campaign_store.py` | Durable history of every campaign job. |
| `delivery_logs` | `id` (PK), `campaign_id` (FK), `company_id` (FK), `sender_email`, `recipient_email` (idx), `status` (`DeliveryStatus`), `subject`, `body_preview` (`[:200]`), `error_message`, `idempotency_key` (UNIQUE), `created_at` | Sync write by `mailer.py` (**live mode only**) | Audit log + cooldown enforcement (`sent` within `SEND_COOLDOWN_DAYS`) + daily idempotency. |
| `sandbox_outbox` | `id` (PK), `campaign_id` (FK), `job_id` (UUID, idx), `company_id` (FK), `company_name`, `sender_email`, `recipient_email`, `subject`, `body`, `cv_filename`, `cv_size_bytes`, `mime_valid`, `error_message`, `created_at` | Sync write by `SandboxAdapter`; async read by `/api/sandbox/outbox` | Stores simulated demo emails for UI inspection. Auto-pruned to newest `500` rows (`SANDBOX_OUTBOX_MAX_ROWS`). Never affects live cooldowns. |
| `oauth_tokens` | `id` (PK), `email` (UNIQUE, idx), `encrypted_refresh_token`, `scopes`, `updated_at` | Sync read/write via `OAuthTokenStore` | Stores Fernet-encrypted Gmail OAuth2 refresh tokens. |

**Enums:**
* `CampaignStatus`: `pending`, `running`, `completed`, `cancelled`, `failed`
* `DeliveryStatus`: `sent`, `failed`, `skipped`, `suppressed`

---

## 5. Complete API Surface (`app/main.py`)

| Method & Path | Handler | Purpose & Behavior |
| :--- | :--- | :--- |
| `GET /` | `serve_index` | Serves `app/static/index.html`. |
| `GET /health` | `health_check` | Returns `status`, `companies_loaded`, and `active_jobs` count. Used by Docker healthcheck. |
| `GET /health/db` | `health_db` | Runs `SELECT 1`; returns `200` or `503` if DB is unreachable. |
| `GET /api/companies` | `api_get_companies` | Returns active companies excluding `suppressed_emails`, plus the 3 template definitions (`internship`, `entry_level`, `general`). |
| `POST /api/preview` | `api_preview_email` | Renders a live template preview using `render_email()` (no DB or SMTP calls). |
| `POST /api/public/opt-out` | `api_opt_out` | Normalizes email to lowercase and inserts into `suppressed_emails` (idempotent on `IntegrityError`). |
| `POST /api/cv/parse` | `api_cv_parse` | Rate-limited (`AI_REQUESTS_PER_HOUR`). Validates PDF, runs `parse_cv_bytes()` in threadpool, returns `{cv_hash, cached, parsed}`. Returns `422` for scanned/empty PDFs. |
| `POST /api/ai/draft` | `api_ai_draft` | Rate-limited by `{ip}:{session_id}`. Loads company, runs `draft_email()` in threadpool, returns validated `{subject, body, matched_skills}`. |
| `POST /api/test-email` | `api_test_email` | Rate-limited (`MAX_TESTS_PER_IP_PER_HOUR=6`). Sends a `[TEST PREVIEW]` email to `sender_email` via `SmtpGmailAdapter`. |
| `POST /api/campaigns/start` | `api_start_campaign` | Rate-limited (`3/hr` live, `10/hr` sandbox, max `1` active per IP). Validates companies, `ai_drafts`, PDF (or builds sample CV in sandbox), verifies live adapter credentials, creates `CampaignJob` + `Campaign` row, spawns daemon worker thread, returns `{job_id, total, status, mode, campaign_id}`. |
| `GET /api/campaigns/{job_id}/stream` | `api_campaign_stream` | SSE stream emitting `init`, `progress`, `finished`, and `: keepalive` (every 15s). |
| `POST /api/campaigns/{job_id}/cancel` | `api_cancel_campaign` | Sets `cancel_event` on `CampaignJob`, marks job + DB `Campaign` row `cancelled`. |
| `GET /api/campaigns/{job_id}` | `api_get_campaign_status` | Polling fallback returning `job.to_dict()` (includes last 20 log lines). |
| `GET /api/sandbox/outbox` | `api_sandbox_outbox` | Returns up to 200 simulated deliveries (optionally filtered by `?job_id=...`). |
| `GET /api/sandbox/sample-cv` | `api_sandbox_sample_cv` | Returns the generated `ReachTech_Sample_CV.pdf` bytes. |

---

## 6. Detailed Data Flows

### Flow 1: Boot & Idempotent Seeding
1. Process starts → `app/config.py` calls `load_dotenv(".env", override=False)` so Docker/CI/platform env vars always take precedence.
2. `app/database.py` creates `engine` (async) and `sync_engine` (sync).
3. FastAPI `lifespan()` runs:
   * If `DATABASE_IS_SQLITE` is `True`, runs `Base.metadata.create_all`.
   * Calls `seed_companies_from_csv()` (`app/seed.py`): parses `COMPANIES_CSV_PATH`, splits `tech_stack` on `;` or `|`, skips rows with missing name or invalid/duplicate email, and inserts new rows inside `session.begin_nested()` savepoints.

### Flow 2: CV Upload → Two-Stage Grounded AI Pipeline → Approval
1. **Upload (`POST /api/cv/parse`):**
   * `rate_limiter.can_use_ai(ip)` checks hourly limit (`40`).
   * `validate_pdf_content()` verifies non-empty bytes, `<= 5 MB`, `%PDF-` header within first `1024` bytes, and strips unsafe filename characters.
2. **Stage 1 (`parse_cv_bytes` in `app/ai/pipeline.py`):**
   * Computes `digest = sha256(content)` (`extraction.py`).
   * Checks `PARSE_CACHE` (`TTLCache`, 24h TTL, max 500 entries). On hit, returns immediately with `cached=True`.
   * On miss, PyMuPDF (`extract_pdf_text`) extracts text across all pages. If `< 25` chars (`MIN_TEXT_CHARS`), raises `ScannedPDFError` → HTTP `422`.
   * Calls `get_ai_client().generate()` (`GeminiClient` or `MockGeminiClient`) with up to `AI_MAX_CV_CHARS = 24000` chars and `response_schema=ParsedCV`.
   * `_normalise_parsed()` trims and caps field sizes (`target_roles[:6]`, `skills[:30]`, `projects[:10]`, `education[:10]`, `links[:10]`), stores in `PARSE_CACHE`, and returns to browser.
3. **Human-in-the-Loop Tag Editing (`app/static/index.html`):**
   * UI reveals `#aiPanel`, renders editable/removable skill and project chips, and auto-fills empty `inputName`, `inputRole`, and `inputPortfolio` fields.
4. **Stage 2 (`POST /api/ai/draft` → `draft_email`):**
   * Deterministic grounding in Python (before any LLM call):
     * `match_skills(parsed, company.tech_stack)` selects up to 3 overlapping skills (exact case-insensitive match first, then `_WORD_SPLIT` token overlap such as `React.js` ↔ `React`; falls back to `parsed.skills[:3]`).
     * `select_project(parsed, matched)` picks the first CV project mentioning a matched skill (or `parsed.projects[0]`).
   * LLM generates `DraftedEmail(subject, body, matched_skills)`.
   * `_sanitize_draft()` normalizes newlines and single-line sanitizes the subject.
   * `validate_draft()` checks in code:
     * Non-empty subject `<= 150` chars.
     * Non-empty body strictly `< 150` words (`len(body.split()) < 150`).
     * First sentence (`_first_sentence`) does not match any phrase in `GENERIC_OPENINGS`.
     * `matched_skills` is non-empty when `parsed.skills` is non-empty, and **every** entry exists case-insensitively in `parsed.skills`.
   * If validation fails, `draft_email()` retries **once** with the exact error list injected into the prompt. If attempt #2 also fails, `build_fallback_draft()` returns a safe, deterministic grounded email.
5. **Approval in UI:**
   * User reviews/edits subject & body and clicks **Approve draft for this company** (client also blocks `>= 150` words). Approved drafts are stored in JS `aiDrafts[companyId]` and sent on campaign start as the `ai_drafts` form field.

### Flow 3: Campaign Execution, Worker Guardrails & Live SSE
1. **Start (`POST /api/campaigns/start`):**
   * Checks `mode in ("live", "sandbox")` and per-IP rate limits (`3/hr` live, `10/hr` sandbox, max 1 active job per IP).
   * Queries `get_companies_by_ids(parsed_ids)` (automatically excludes inactive or suppressed rows; returns `400` if empty).
   * Parses & sanitizes `ai_drafts` JSON for allowed selected company IDs (`subject <= 150` single line, `body[:6000]`).
   * Validates uploaded PDF (or uses `build_sample_cv_pdf()` in `sandbox` mode).
   * Builds adapter via `delivery_factory.build_adapter()`:
     * `sandbox` → `SandboxAdapter()`
     * `live` + `GMAIL_OAUTH_ENABLED=true` + blank `app_password` → `GmailOAuthAdapter(sender_email)`
     * `live` otherwise → `SmtpGmailAdapter(sender_email, app_password)`
   * In `live` mode, calls `adapter.verify()` in `asyncio.to_thread()` before creating a job (fails fast with `400` on invalid credentials or missing OAuth token).
   * Calls `job_manager.create_job()` (enforces `MAX_CONCURRENT_JOBS = 10`, acquires per-IP active lock in `rate_limiter`) and `create_campaign()` (inserts DB row).
   * Spawns `threading.Thread(target=run_campaign_worker, ..., daemon=True)` and returns `job_id`.
2. **SSE Stream (`GET /api/campaigns/{job_id}/stream`):**
   * Registers an `asyncio.Queue` on `job._subscribers`, emits `event: init`, then forwards `progress` / `finished` dicts (with `: keepalive` every 15s). Headers disable proxy buffering (`X-Accel-Buffering: no`, `Cache-Control: no-cache`).
3. **Worker Loop (`run_campaign_worker` in `app/mailer.py`):**
   * Transitions `job` (`JobStatus.running`) and DB `Campaign` row (`CampaignStatus.running`).
   * Iterates `companies`:
     1. Checks `job.cancel_event.is_set()` or `job.is_terminal`.
     2. Opens sync DB session and checks `_is_suppressed(db, recipient)` — skips with `status="suppressed"` if opted out mid-campaign.
     3. If `job.mode == "live"`, checks `_is_within_cooldown(db, sender, recipient)` against `DeliveryLog` (`status == sent`, `created_at >= now - 30 days`) — skips with `status="skipped"`.
     4. Selects approved `ai_drafts[str(company.id)]` or falls back to `render_email()`.
     5. Calls `adapter.send(...)`:
        * `build_message()` (`app/adapters/mime.py`) builds `MIMEMultipart` with `text/plain` UTF-8 + `application/pdf`.
        * `SmtpGmailAdapter` reuses one STARTTLS connection on port 587 across the campaign, retries `_TRANSIENT_ERRORS` with exponential backoff (`1s, 2s, 4s` up to `SEND_MAX_RETRIES=3`), and aborts immediately on `SMTPAuthenticationError` / `SMTPRecipientsRefused`.
        * `SandboxAdapter` validates serialized MIME via `validate_message()`, sleeps `SANDBOX_DELAY_SECONDS` (`0.5s`), inserts into `sandbox_outbox`, and prunes rows past 500.
     6. If `job.mode == "live"`, commits `DeliveryLog` with `idempotency_key = sha256(f"{sender}:{recipient}:{YYYY-MM-DD}")` (swallowing unique collision if retried same day).
     7. Increments `job.sent` or `job.failed`, appends to `job.logs`, pushes SSE `progress` event.
     8. If `job.mode == "live"` and more companies remain, sleeps `SEND_DELAY_SECONDS` (`3.0s`) in `0.2s` chunks checking `cancel_event`.
   * On completion or error: calls `job.mark_finished()` (idempotent transition, releases per-IP lock, pushes `finished` event), updates DB `Campaign` row, and in `finally` calls `adapter.close()` and `del cv_bytes`.

### Flow 4: Demo Mode (`app/static/index.html` + `app/sandbox.py`)
* Clicking **Try demo mode — No Gmail needed** fills `DEMO_PROFILE` ("Layla Haddad"), selects the first 6 companies, disables Gmail credential inputs, fetches `/api/sandbox/sample-cv` (`build_sample_cv_pdf()`), and triggers `parseCvFile()` automatically.
* Starting the run sends `mode=sandbox`, uses `SandboxAdapter`, and reveals **View simulated outbox** (`GET /api/sandbox/outbox?job_id=...`) once finished.

---

## 7. Security Controls & Architectural Invariants

Never violate these invariants when modifying the codebase:
1. **Double Suppression Check:** `suppressed_emails` is enforced in `app/companies.py` (`GET /api/companies`, `get_companies_by_ids`) **and** inside `run_campaign_worker` right before `adapter.send()`.
2. **Cooldown & Idempotency:** Live sends check `DeliveryLog` for `sent` within `SEND_COOLDOWN_DAYS` (30) and write `idempotency_key = sha256(sender:recipient:date)`. Sandbox runs never write to `delivery_logs`.
3. **PDF & Header Sanitization:** `validate_pdf_content` requires `%PDF-` in first 1024 bytes and `<= 5 MB`. `sanitize_single_line` strips `\r\n` from subjects/headers to prevent CRLF injection.
4. **No Stored App Passwords:** Gmail App Passwords live only in request/worker memory and are never persisted to DB or disk.
5. **Encrypted OAuth Tokens:** `OAuthTokenStore` (`app/adapters/oauth.py`) requires `TOKEN_ENCRYPTION_KEY` (Fernet) — refresh tokens are never stored in plaintext.
6. **Code-Enforced AI Grounding:** `PARSE_CACHE` deduplicates Stage 1 by PDF SHA-256; Stage 2 checks `< 150` words, cliché-free opening, and verbatim CV skill membership in Python (`validate_draft`) with 1 retry and deterministic fallback.
7. **Least-Privilege CORS:** `ALLOWED_ORIGINS` env var (default `http://localhost:8000`).
8. **Single-Worker Assumption:** `JobManager`, `SimpleRateLimiter`, and `PARSE_CACHE` live in process RAM. Always run **1 worker** (`uvicorn --workers 1`) unless moved to Redis.

---

## 8. Configuration Reference (`app/config.py` / `.env.example`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./email_automation.db` | Async SQLAlchemy DB URL (`postgresql+asyncpg://...` in Docker/prod). |
| `COMPANIES_CSV_PATH` | `./companies.sample.csv` | Seed CSV path (`name,email[,tech_stack,city]`). |
| `ALLOWED_ORIGINS` | `http://localhost:8000` | Comma-separated CORS allowlist. |
| `DEMO_MODE` | `false` (`.env.example`/`docker-compose`: `true`) | Forces `MockGeminiClient` (note: sandbox mode in UI is driven by `mode=sandbox`). |
| `AI_MOCK_MODE` | `false` | Forces `MockGeminiClient` without external API calls. |
| `GEMINI_API_KEY` | `""` | Enables live `GeminiClient`; empty = `MockGeminiClient`. |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Model passed to `google-genai` (verify availability before enabling live AI). |
| `AI_REQUESTS_PER_HOUR` | `40` | Per-IP / per-session AI limit. |
| `AI_PARSE_CACHE_TTL_SECONDS` | `86400` | Stage 1 SHA-256 cache lifetime (24h). |
| `AI_MAX_CV_CHARS` | `24000` | Max extracted CV characters sent to Stage 1 parser. |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_TIMEOUT` | `smtp.gmail.com` / `587` / `25` | Gmail SMTP connection settings. |
| `SEND_DELAY_SECONDS` | `3.0` | Delay between live campaign emails. |
| `SEND_COOLDOWN_DAYS` | `30` | Cooldown days per `(sender, recipient)`. |
| `SEND_MAX_RETRIES` / `SEND_RETRY_BASE_SECONDS` | `3` / `1.0` | Exponential backoff on transient SMTP/OAuth errors. |
| `GMAIL_OAUTH_ENABLED` | `false` | Enables `GmailOAuthAdapter` when `app_password` is omitted. |
| `GOOGLE_OAUTH_CLIENT_ID` / `_SECRET` | `""` | Google OAuth2 client credentials. |
| `TOKEN_ENCRYPTION_KEY` (alias `FERNET_KEY`) | unset | Required Fernet key for `oauth_tokens`. |
| `MAX_CONCURRENT_JOBS` / `JOB_TTL_SECONDS` | `10` / `600` | Global concurrent job cap and RAM retention after finish. |
| `MAX_CAMPAIGNS_PER_IP_PER_HOUR` / `MAX_TESTS_PER_IP_PER_HOUR` | `3` / `6` | Per-IP hourly rate limits for live campaigns and test emails. |
| `SANDBOX_DELAY_SECONDS` / `SANDBOX_MAX_PER_IP_PER_HOUR` | `0.5` / `10` | Simulated latency and hourly sandbox limit. |

---

## 9. Verified Status, Known Gaps & Recommended Next Steps

### Verified Local Baseline (checked Nov 30, 2026)
* `python -m pytest -q`: **69 passed**
* `python -m ruff check .`: **All checks passed**
* Git status: **Not yet initialized as a Git repository** (`.github/workflows/ci.yml` and `.gitignore` exist, waiting for `git init` and GitHub push).

### Concrete Codebase Gaps to Address Next
1. **`Dockerfile` lacks Alembic migration step:**
   * `docker-compose.yml` runs `alembic upgrade head && uvicorn ...`, whereas `Dockerfile` only has `CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]`. Since `lifespan()` skips `create_all` on PostgreSQL, deploying `Dockerfile` directly to a PaaS requires running `alembic upgrade head` in a release/start command.
2. **Gmail OAuth2 web consent routes are not wired yet:**
   * `OAuthTokenStore` and `GmailOAuthAdapter` (`app/adapters/oauth.py`) and `build_adapter()` (`app/adapters/factory.py`) are implemented and tested, **but** `app/main.py` has no `/auth/google/login` or `/auth/google/callback` routes yet to let browser users grant OAuth consent. Adding these routes also avoids cloud hosts that block outbound SMTP port `587`, because the Gmail REST API uses HTTPS port `443`.
3. **Verify `GEMINI_MODEL` before turning off mock mode:**
   * `app/config.py` defaults `GEMINI_MODEL` to `gemini-3.8-flash`. Confirm the exact active model ID supported by your `GEMINI_API_KEY` before setting `DEMO_MODE=false` / `AI_MOCK_MODE=false`.
4. **`MockGeminiClient` extraction gaps (`app/ai/gemini.py`):**
   * `_KNOWN_SKILLS` does not include `Firebase`, `Android`, `iOS`, `REST` (which appear in `companies.sample.csv`) or `Supabase`, `Pydantic`, `Jinja2`, `pytest`, `Hive`, `Render`, `GitHub Actions`.
   * `_parse_cv()` truncates `skills[:8]`, which drops skills appearing later in `_KNOWN_SKILLS` (e.g., `Dart`, `FastAPI`, `C++`, `HTML`, `CSS`, `Figma`) on rich CVs.
   * `links` regex `https?://\S+` misses bare `github.com/...` or `linkedin.com/in/...` strings, and `projects` matching (`"project"` / `"built"`) can capture section headers or metadata lines.
5. **Default UI template for fresh graduates:**
   * `app/static/index.html` defaults `selectTemplate` to `"internship"` and `app/templates_engine.py` falls back to `"Computer Science student"` when `academic_background` is blank. Fresh graduates should choose `"entry_level"` (or adjust the default) and supply their degree details.
6. **Additional tests worth adding:**
   * Dedicated **CV prompt-injection tests** in `tests/test_ai.py` (verifying injected instructions inside a CV cannot add unlisted skills or bypass `validate_draft`).
   * HTTP `429` **rate-limit integration tests** for `/api/cv/parse`, `/api/ai/draft`, and `/api/campaigns/start`.

---

## 10. Hosting & Deployment Guidance

Because the app keeps `JobManager`, `SimpleRateLimiter`, and `PARSE_CACHE` in **RAM**, spawns a **daemon thread**, streams progress over **long-lived SSE**, and optionally dials **outbound SMTP port 587**:

* **Do NOT use serverless hosts** (Vercel, AWS Lambda, Cloudflare Workers): timeouts kill SSE and worker threads, and stateless cold starts lose `JobManager` state.
* **Always run 1 worker** (`uvicorn app.main:app --workers 1`) unless `JobManager`, `SimpleRateLimiter`, and `PARSE_CACHE` are moved to Redis.

### Recommended Hosting Targets
1. **Railway** *(Best for all-in-one Docker + Postgres + live SMTP)* — Native `Dockerfile` + managed PostgreSQL, handles long-lived SSE and outbound port `587` cleanly (paid/hobby plans; trial tiers may restrict SMTP).
2. **Fly.io + Supabase** *(Best low-cost single-container setup)* — Persistent Docker machine (`--workers 1`) + managed PostgreSQL (`app/database.py` already configures `pool_pre_ping=True` for Supabase's pooler).
3. **Render + Supabase/Postgres** *(Best for a free/cheap `DEMO_MODE=true` portfolio showcase)* — Easy GitHub auto-deploys via `Dockerfile` or `render.yaml`. Note: Render's free tier spins down when idle and blocks outbound SMTP ports (`25`/`465`/`587`), so use it for `DEMO_MODE=true` or pair it with Gmail OAuth2 (HTTPS port `443`).
4. **VPS (Hetzner / DigitalOcean) + `docker compose`** — Runs `docker-compose.yml` directly behind Caddy/Nginx with full control over SMTP port `587` (once account SMTP limits are verified/unblocked).
