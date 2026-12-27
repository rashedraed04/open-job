# OpenJobJo: architecture and codebase guide

> How the code is organised: data flows, database schema, the rules that must
> not break, and hosting constraints.

---

## 1. Overview

OpenJobJo is a no-login web app. A job seeker uploads a PDF CV, gets **one**
application email written from that CV, reviews it against a deterministic
anti-slop checker, and sends it (CV attached) to curated companies from their own
Gmail. Every company gets the same email with `{company}` replaced by its name.
The AI never sees company data.

### Stack
* **Backend:** Python 3.12+, FastAPI, Pydantic v2, Uvicorn (one worker)
* **Database:** SQLAlchemy 2.0 with an **async** engine for routes and a **sync**
  engine for the worker thread and Alembic. SQLite (`aiosqlite`) locally,
  PostgreSQL (`asyncpg` + `psycopg`) in Docker and production (Supabase).
* **AI:** PyMuPDF text extraction; `google-genai` structured JSON output
  (`response_schema`), with a deterministic offline `MockGeminiClient`.
* **Delivery:** adapter pattern: `SandboxAdapter` (DB outbox), `SmtpGmailAdapter`
  (App Password, STARTTLS 587, off by default), `GmailOAuthAdapter` (Gmail REST API over HTTPS,
  Fernet-encrypted refresh tokens).
* **Frontend:** `app/static/index.html` + `app.css` + `app.js`, vanilla JS, no
  build step, self-hosted Inter. Served at `/` with a content-hash `?v=` on the
  asset URLs.
* **Quality:** pytest (174 tests), ruff, GitHub Actions CI, Docker.

---

## 2. System diagram

```mermaid
flowchart TD
    UI["Browser SPA · app/static"] -->|"JSON / multipart"| API
    JOBS -->|"SSE"| UI

    subgraph API["FastAPI · app/main.py"]
        R1["GET / · /privacy · /terms · /health · /health/db · /api/config · /api/companies"]
        R2["POST /api/cv/parse · /api/job/read · /api/ai/email · /api/email/lint"]
        R3["POST /api/campaigns/start · /cancel · GET /stream · GET /{id}"]
        R4["/api/oauth/google/login · callback · status · disconnect"]
        R5["POST /api/companies/upload"]
        R6["GET /api/sandbox/outbox?job_id= · /sample-cv"]
    end

    R2 --> AI["app/ai: parse → write → slop check → retry → fallback"]
    AI --> GEM["GeminiClient or MockGeminiClient"]
    R3 --> JOBS["JobManager · app/jobs.py (RAM)"]
    JOBS --> WORKER["run_campaign_worker · app/mailer.py (daemon thread)"]
    WORKER --> GUARD["undo window · suppression · cooldown · idempotency"]
    GUARD --> ADAPTERS["Sandbox · SMTP · Gmail API"]
    RET["Retention timer · app/retention.py"] -->|"sync sessions"| DB
    API -->|"async sessions"| DB[("SQLite / PostgreSQL")]
    WORKER -->|"sync sessions"| DB
```

---

## 3. Module map

```text
app/
  main.py             Routes, lifespan, CORS, static mount, SSE, campaign start,
                      client-IP resolution (TRUSTED_PROXY_HOPS), asset hashing
  config.py           Env configuration (python-dotenv, override=False)
  database.py         Async + sync engines; pool_pre_ping on PostgreSQL
  models.py           ORM models (6 tables, 2 enums)
  companies.py        Company queries filtered by is_active and suppression
  company_upload.py   CSV/XLSX company-list parsing (session-scoped, never stored)
  seed.py             Idempotent CSV → DB seeding
  campaign_store.py   Durable Campaign rows (async create, sync updates)
  jobs.py             CampaignJob state machine, SSE subscriber fan-out
  mailer.py           Worker: undo wait → copy to sender → per-company send
  security.py         PDF validation, sanitization, SimpleRateLimiter
  oauth_flow.py       Google consent flow, token revocation, signed Gmail session
  retention.py        Deletes expired rows and RAM entries (startup + timer)
  legal.py            Fills /privacy and /terms in from config; POLICY_VERSION
  suppress.py         `python -m app.suppress`: record a company opt-out
  templates_engine.py sanitize_*, render_for_company, cv_attachment_name
  sandbox.py          Sample CV (Cristiano Ronaldo, made-up details) builder, outbox pruning
  ai/
    extraction.py     PyMuPDF text + SHA-256; ScannedPDFError
    cache.py          Thread-safe TTL cache for parsed CVs
    schemas.py        ParsedCV, ParsedJob, DraftedEmail, Tone, Goal
    gemini.py         GeminiClient + MockGeminiClient
    pipeline.py       parse_cv_bytes, write_email, compose_email, fallback
    job.py            read_job, match_job, write_job_email for one pasted post
    terms.py          TermIndex: whole-term skill lookup with aliases
    slop.py           The anti-slop checker (lint_email, JobRules)
  adapters/           base, factory, mime (From display name), sandbox, smtp, oauth
  static/             index.html, privacy.html, terms.html, app.css, app.js, fonts/inter-latin-var.woff2
alembic/versions/     initial schema; sandbox_outbox + oauth_tokens; company_id nullable
tests/                test_ai, test_worker, test_app, test_sandbox_api, test_oauth_flow,
                      test_company_upload(_api), test_adapters, test_jobs, test_models,
                      test_compliance (legal pages, consent, retention, opt-outs)
```

---

## 4. Database

### Why two engines
Routes are `async def` and use `async_session_factory`. The campaign worker runs
in a `threading.Thread` because `smtplib` and `googleapiclient` block; it uses
`sync_session_factory`. `_derive_sync_url()` maps the async URL to its sync
twin. On SQLite, `lifespan()` runs `create_all`; on PostgreSQL, run
`alembic upgrade head` first (the Dockerfile and docker-compose both do).

### Tables

| Table | Key columns | Purpose |
| :--- | :--- | :--- |
| `companies` | `email` UNIQUE, `tech_stack` JSON, `city`, `is_active` | Curated targets. Not used by the AI. |
| `suppressed_emails` | `email` UNIQUE, `reason` | Opt-outs. Checked when listing and before every send. Never purged. |
| `campaigns` | `mode`, `status`, `total`, `sent`, `failed` | Durable history of each run. |
| `delivery_logs` | `idempotency_key` UNIQUE, `status`, `company_id` (nullable for uploaded companies) | Live-mode audit log, cooldown source, daily idempotency. |
| `sandbox_outbox` | `job_id` idx, `subject`, `body`, `cv_filename`, `mime_valid` | Demo deliveries, readable only by job id. Pruned to 500 rows. |
| `oauth_tokens` | `email` UNIQUE, `encrypted_refresh_token` | Fernet-encrypted Gmail refresh tokens. |

Enums: `CampaignStatus` (pending, running, completed, cancelled, failed),
`DeliveryStatus` (sent, failed, skipped, suppressed).

---

## 5. API surface

| Method and path | Behavior |
| :--- | :--- |
| `GET /` | Serves `index.html` with `?v=__ASSET_VERSION__` replaced by a hash of `app.js` + `app.css`. |
| `GET /privacy`, `GET /terms` | Bilingual pages (`?lang=ar` opens Arabic). Operator, contact and retention periods come from config. |
| `GET /static/*` | `app/static` (CSS, JS, font). |
| `GET /health`, `GET /health/db` | Liveness; DB `SELECT 1` (503 when unreachable). |
| `GET /api/config` | `company_count`, `undo_seconds`, `send_delay {min,max}`, `word_limit`, `tones`, `oauth` status for this browser, `smtp_app_password_enabled`. |
| `GET /api/companies` | Active, non-suppressed companies: `id, name, email, city`. |
| `POST /api/companies/upload` | CSV/XLSX → session companies with negative ids; stats for invalid, duplicate, opted-out rows. Rate-limited. |
| `POST /api/cv/parse` | Form: `cv_file, consent`. 400 without consent. Validates the PDF, returns `{cv_hash, cached, parsed, goal}`. 422 for scanned PDFs. AI rate limit. |
| `POST /api/job/read` | `{parsed, job_text, consent}` (400 without consent, 422 with a reason if the text can't be used) → `{job, match: {score, counts, items[]}}`. Counts toward the AI rate limit. Nothing is stored: the browser keeps `job`. |
| `POST /api/ai/email` | `{parsed, tone, goal, note, job?, consent}` (400 without consent) → `{subject, body, tone, goal, source: "ai"|"fallback", attempts, facts[], lint}`. AI rate limit. |
| `POST /api/email/lint` | `{subject, body, parsed?}` → `{score, words, word_limit, issues[], checks[]}`. No AI call. 413 above 500/8000 chars; own rate limit. |
| `POST /api/campaigns/start` | Form: `subject, body, sender_name, sender_email, app_password, mode, company_ids, custom_companies, send_copy, cv_file`. Refuses `block` lint findings (400). Live + OAuth requires the Gmail session cookie (401 otherwise). App Passwords get a 400 unless `SMTP_APP_PASSWORD_ENABLED`. Returns `{job_id, total, status: "queued", undo_seconds, starts_at, attachment, sender}`. |
| `GET /api/campaigns/{id}/stream` | SSE: `init` (job dict), `copy`, `progress` (`company, email, status, error, sent, failed, skipped, next_in`), `finished`; keepalive every 15 s. |
| `POST /api/campaigns/{id}/cancel` | Cancels; during the undo window nothing has been sent. |
| `GET /api/campaigns/{id}` | Polling fallback (`job.to_dict()`, last 20 log lines). |
| `GET /api/sandbox/outbox?job_id=` | Demo deliveries for one run; `job_id` is required (400 without). |
| `GET /api/sandbox/sample-cv` | The fictional sample CV PDF. |
| `GET /api/oauth/google/login` | Starts Google sign-in (popup or redirect). 400 without `consent=1`. |
| `GET /api/oauth/google/callback` | Stores the encrypted token, sets the signed `ojj_gmail` session cookie, notifies the opener with `postMessage`. |
| `GET /api/oauth/google/status` | Status for the account in **this browser's** cookie only. |
| `POST /api/oauth/google/disconnect` | Revokes the token at Google (best effort, 5 s), then deletes it and the cookie. |

---

## 6. Data flows

### CV → one email
1. `parse_cv_bytes` extracts text (PyMuPDF), caches by SHA-256, and asks Gemini
   for `ParsedCV`. The prompt wraps the CV in delimiters and marks it as
   untrusted data. `_normalise_parsed` drops malformed emails and trims fields.
2. The UI shows every parsed field for correction. `default_goal` picks
   internship vs junior from `level`.
3. `write_email(parsed, tone, goal, note)`:
   * builds a prompt with the strongest project, up to a few skills, and the
     banned-phrase list;
   * the model returns only the middle paragraphs (`DraftedEmail.body`);
   * `compose_email` adds the code-built greeting (`Dear {company} team,` per
     tone), sign-off and signature (name, education, phone · email, best link);
   * `lint_email` checks the result. Any `error` → one retry with
     `feedback_for_model(report)`. Still failing → `build_fallback_email`, a
     deterministic, slop-free email assembled from the CV;
   * `collect_facts` pairs each claim with where the CV says it.
4. While the user edits, the UI calls `/api/email/lint` (debounced) and draws
   each issue's `start`/`end` span as a highlight behind the textarea.

### Send
1. `/api/campaigns/start` sanitizes, re-lints (refusing `block`), resolves
   companies (DB ids + uploaded JSON, deduplicated, suppression applied),
   validates the PDF (sandbox falls back to the sample CV), names the
   attachment `First_Last_CV.pdf`, picks the adapter, verifies live credentials,
   creates the job with `starts_at = now + UNDO_WINDOW_SECONDS`, and starts the
   worker thread.
2. `run_campaign_worker`:
   * waits out the undo window in short ticks, returning at once if cancelled;
   * sends the copy to the sender first (`[Your copy] ` prefix, first company's
     name filled in) and emits `copy`;
   * for each company: suppression check, cooldown check (skips are logged and
     counted), `render_for_company`, send with retries, write `delivery_logs`
     (an existing same-day `failed` row is upgraded to `sent`), emit `progress`
     with `next_in`;
   * in live mode sleeps a random `SEND_DELAY_MIN..MAX` between sends, checking
     the cancel flag.
3. The UI pre-lists every recipient and resolves rows top-down from SSE events;
   after a demo run it loads `/api/sandbox/outbox?job_id=`.

### Consent
Jordan's PDPL (Law 24 of 2023) wants explicit consent before processing, per
purpose, and before data leaves the country. There are two unticked boxes: one
before the CV is read, one before Gmail is connected. The server enforces both
(`_require_consent`) and logs the purpose and `POLICY_VERSION`, with no personal
data. The browser keeps the CV answer in `sessionStorage`, for that tab only.

### Retention
`app/retention.py` runs at startup and every `RETENTION_CLEANUP_INTERVAL_SECONDS`
in one asyncio task, which `lifespan` stops before disposing the engine.

| Data | Deleted after |
| :--- | :--- |
| `oauth_tokens` | `GMAIL_SESSION_TTL_SECONDS` from `updated_at` (set on connect, like the cookie), or on disconnect |
| `delivery_logs` | `SEND_COOLDOWN_DAYS` (whole rows: past the cooldown nothing reads them) |
| `campaigns` | `DATA_RETENTION_DAYS`; surviving child rows get `campaign_id = NULL` first |
| `sandbox_outbox` | `SANDBOX_OUTBOX_TTL_SECONDS`, or beyond the newest 500 rows |
| Parsed CVs, finished jobs, rate-limit IPs (RAM) | `AI_PARSE_CACHE_TTL_SECONDS`, `JOB_TTL_SECONDS`, 1 hour |

Uploads stay in RAM: `main.py` raises Starlette's 1 MB spool limit above the CV
limit, because larger files would otherwise be written to a temp file.

### Company opt-outs
Companies write to `PRIVACY_CONTACT_EMAIL` (the footer and `/privacy#opt-out`
say how). Check the request comes from the company, then run
`python -m app.suppress hr@company.com --reason "Asked by email"`. It writes to
the database in `DATABASE_URL` and prints which host that is. Without a shell,
use the Supabase SQL editor:

```sql
INSERT INTO suppressed_emails (email, reason, created_at)
VALUES (lower('hr@company.com'), 'Asked by email', now() AT TIME ZONE 'utc')
ON CONFLICT (email) DO NOTHING;
```

There is no public opt-out endpoint on purpose: anyone could block any company.

---

## 7. Invariants

Do not break these when changing the code:

1. **The AI writes from the CV only.** No company data reaches any prompt.
   Greeting, sign-off and signature are composed in code.
2. **The checker is code.** `slop.py` is the single source of truth for
   generation retries, live linting and send-time refusal. Add rules there and
   cover them in `tests/test_ai.py`.
3. **Only `{company}` is a placeholder.** Any other template slot is a `block`.
4. **Gmail ownership.** OAuth sends use the email in the signed `ojj_gmail`
   cookie, never a request parameter. Status and disconnect read the cookie too.
5. **Suppression twice.** On listing/selection and right before each send.
6. **Cooldown + idempotency.** `sha256(sender:recipient:date)` is unique; live
   sends within `SEND_COOLDOWN_DAYS` are skipped. Sandbox runs never touch
   `delivery_logs`.
7. **Sanitization.** `%PDF-` magic bytes and 5 MB limit; single-line subjects and
   headers (no CRLF injection); untrusted text reaches the DOM via
   `textContent` only.
8. **No stored secrets in plaintext.** App Passwords live in request/worker
   memory only; refresh tokens are Fernet-encrypted.
9. **Client IP.** Use `get_client_ip`, which trusts only `TRUSTED_PROXY_HOPS`
   entries from the right of `X-Forwarded-For`.
10. **One worker.** `JobManager`, the rate limiter and the parse cache live in
    RAM: run `uvicorn --workers 1` unless they move to Redis.
11. **Consent first.** Nothing that carries CV data or starts Google sign-in runs
    without `_require_consent`.
12. **The policy matches the code.** New stored data needs a retention rule in
    `retention.py`, a row in both languages of `privacy.html`, and a new
    `POLICY_VERSION`.

---

## 8. Configuration (`app/config.py`, `.env.example`)

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./openjobjo.db` | Async DB URL. |
| `COMPANIES_CSV_PATH` | `./companies.sample.csv` | Seed CSV. |
| `ALLOWED_ORIGINS` | `http://localhost:8000` | CORS allowlist. |
| `DEMO_MODE` / `AI_MOCK_MODE` | `false` | Force the mock AI client. |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | `""` / `gemini-3.5-flash-lite` | Live AI. Empty key = mock. |
| `GEMINI_THINKING_LEVEL` | `medium` | Empty = omit (Gemini 2.5 and older). |
| `GEMINI_TIMEOUT_SECONDS` / `GEMINI_MAX_ATTEMPTS` | `15` / `5` | Per-attempt timeout; total tries on overload. |
| `GEMINI_BILLING_ENABLED` | `false` | Which Gemini data-use disclosure `/privacy` shows. `true` only with billing on. |
| `OPERATOR_NAME` / `PRIVACY_CONTACT_EMAIL` | unset | Named on `/privacy` and `/terms`. Required in production; startup warns without them. |
| `DATA_RETENTION_DAYS` | `30` | Life of `campaigns` rows. |
| `SANDBOX_OUTBOX_TTL_SECONDS` / `RETENTION_CLEANUP_INTERVAL_SECONDS` | `86400` / `600` | Life of demo emails; cleanup timer. |
| `AI_REQUESTS_PER_HOUR` | `40` | Parse + write limit per IP. |
| `AI_PARSE_CACHE_TTL_SECONDS` / `AI_MAX_CV_CHARS` | `86400` / `24000` | Parse cache and input cap. |
| `UNDO_WINDOW_SECONDS` | `10` | Nothing is sent before this elapses. |
| `SEND_DELAY_MIN_SECONDS` / `SEND_DELAY_MAX_SECONDS` | `8` / `15` | Random spacing of live sends. |
| `SEND_COOLDOWN_DAYS` | `30` | Per sender/recipient cooldown, and life of `delivery_logs`. |
| `SEND_MAX_RETRIES` / `SEND_RETRY_BASE_SECONDS` | `3` / `1.0` | Transient-error backoff. |
| `SMTP_APP_PASSWORD_ENABLED` | `false` | Allows Gmail App Passwords (local/dev). Off: the API refuses them and the UI hides them. |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_TIMEOUT` | `smtp.gmail.com` / `587` / `25` | App Password path. |
| `GMAIL_OAUTH_ENABLED`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `OAUTH_REDIRECT_URI` | off | Google sign-in. |
| `TOKEN_ENCRYPTION_KEY` | unset | Fernet key for refresh tokens (required for OAuth). |
| `SESSION_SECRET` / `GMAIL_SESSION_TTL_SECONDS` | token key / 30 days | Signs and expires the Gmail session cookie. |
| `TRUSTED_PROXY_HOPS` | `1` | Proxies appending to `X-Forwarded-For` (`0` when exposed directly). |
| `MAX_CONCURRENT_JOBS` / `JOB_TTL_SECONDS` | `10` / `600` | Job cap and retention. |
| `MAX_CAMPAIGNS_PER_IP_PER_HOUR` | `3` | Live campaigns per IP. |
| `MAX_UPLOADS_PER_IP_PER_HOUR` | `15` | Company-list uploads per IP. |
| `MAX_LINTS_PER_IP_PER_HOUR` | `1200` | Live checks per IP. |
| `SANDBOX_DELAY_SECONDS` / `SANDBOX_MAX_PER_IP_PER_HOUR` | `0.5` / `10` | Demo pacing and limit. |

---

## 9. Status and next steps

* `python -m pytest -q`: 174 passed. `python -m ruff check .`: clean.
* Verified against live Gemini: CV parsing and email writing return clean,
  checker-passing output. (The `level` field is a plain string in the schema
  because Gemini rejects an empty string inside an enum.)

Worth doing next:
1. **Google OAuth verification.** `gmail.send` is a sensitive scope. Unverified
   apps are limited to 100 test users and 7-day refresh tokens.
2. **Move RAM state to Redis** if you need more than one worker.
3. **429 integration tests** for `/api/cv/parse`, `/api/ai/email` and
   `/api/email/lint`.
4. **Reply tracking** (Gmail API `threads.list` on the sent message ids) would
   close the loop for users.

---

## 10. Hosting

The app keeps state in RAM, runs a daemon thread, and holds SSE connections
open, so serverless hosts (Vercel, Lambda, Workers) do not fit. Run one worker.

1. **Render + Supabase** (current deployment): free-tier friendly. Render blocks
   outbound SMTP, so live sending must use Gmail OAuth (HTTPS). Set
   `TRUSTED_PROXY_HOPS=1`.
2. **Railway**: Dockerfile + managed Postgres; SMTP allowed on paid plans.
3. **Fly.io + Supabase**: one persistent machine; `pool_pre_ping` handles the
   Supabase pooler.
4. **VPS + docker compose** behind Caddy/Nginx: set `TRUSTED_PROXY_HOPS=1`
   behind the proxy, `0` if exposed directly.
