# Project Rules: CV Email Automation Platform

## Tech Stack
- Backend: Python 3.11+, FastAPI, Pydantic v2
- Persistence: SQLAlchemy 2.0 async engine for routes, sync engine for the worker thread; Alembic migrations
- Database: SQLite (`aiosqlite`) for local dev/tests; PostgreSQL via `DATABASE_URL` (`asyncpg` + `psycopg2`)
- Frontend: Vanilla JS single-page app served from `app/static/index.html`
- Real-time: Server-Sent Events (SSE) for campaign progress streaming
- Email: Gmail SMTP with App Passwords (synchronous `smtplib` in a background thread), plus sandbox/ OAuth adapters

## Architecture Overview

```
Client (Vanilla JS)
    │  REST + SSE
    ▼
FastAPI (app/main.py)
    ├── app/config.py       — env-driven settings (DATABASE_URL, ALLOWED_ORIGINS, cooldown)
    ├── app/companies.py    — async company queries with suppression filter
    ├── app/campaign_store.py — durable campaign row create/update
    ├── app/mailer.py       — sync worker: suppression/cooldown/logging + SMTP send
    ├── app/jobs.py         — in-memory job manager + SSE event broadcaster
    ├── app/security.py     — PDF validation, rate limiting
    ├── app/templates_engine.py — email template rendering
    ├── app/database.py     — async + sync engine/session factories
    ├── app/models.py       — ORM models
    ├── app/seed.py         — idempotent CSV → DB seeder (dialect-agnostic)
    ├── app/sandbox.py      — sample CV / demo sender
    ├── app/ai/             — two-stage Gemini pipeline (extraction, cache, grounding)
    └── app/adapters/       — SMTP, sandbox, MIME, OAuth adapters
```

Startup creates any missing tables via `Base.metadata.create_all` and seeds the
company directory. Alembic owns production schema changes:
`alembic upgrade head`. Personal/legacy files live in `legacy/`, which is
excluded from Git and Docker builds.

## Database Models
- **companies**: id, name, email (UNIQUE), tech_stack (JSON), city, is_active
- **suppressed_emails**: id, email (UNIQUE), reason, created_at
- **campaigns**: id, client_ip, mode (sandbox|live), status (ENUM), total, sent, failed, created_at
- **delivery_logs**: id, campaign_id (FK), company_id (FK), sender_email, recipient_email, status (ENUM), subject, body_preview, error_message, idempotency_key (UNIQUE), created_at
- **sandbox_outbox**: simulated deliveries (never affect live cooldown/history)
- **oauth_tokens**: encrypted Gmail refresh token per sender

## Architectural Invariants (Never Violate)
1. **Global Suppression**: Check `suppressed_emails` before listing a company (`GET /api/companies`) AND immediately before dispatching an email in the worker.
2. **Cooldown Dedup**: Before sending, check `delivery_logs` for a successful delivery to the same `(sender_email, recipient_email)` within `SEND_COOLDOWN_DAYS` (default 30). Skip duplicates.
3. **Idempotency**: Each delivery log has a unique `idempotency_key = sha256(sender:recipient:date)` to prevent double-writes.
4. **Adapter Pattern**: Email dispatch goes through synchronous SMTP in a daemon thread; the worker uses a sync `Session` for DB writes. Routes use `AsyncSession`.
5. **Least-Privilege CORS**: Origins restricted via `ALLOWED_ORIGINS` env var (defaults to `http://localhost:8000`).
6. **AI Grounding**: Parse a CV once per SHA-256 hash. Draft only from `ParsedCV` facts, match at most 3 skills to the company stack, keep bodies under 150 words, reject generic openings, and never accept a `matched_skills` entry absent from the CV. Retry once with feedback, then fall back deterministically.
7. **AI Guardrails**: Never send raw PDFs repeatedly. Parse CVs once. Validate generated drafts.
8. **Verification**: Every new service or endpoint must include pytest tests covering happy paths and edge cases.

## AI Pipeline
- **Stage 1** `POST /api/cv/parse` (multipart PDF) validates magic bytes/size, extracts text with PyMuPDF, rejects scanned/empty PDFs with `422`, and calls Gemini once for a strict `ParsedCV`. Results are cached in memory by PDF SHA-256 for `AI_PARSE_CACHE_TTL_SECONDS`.
- **Stage 2** `POST /api/ai/draft` accepts `{parsed, company_id, note, session_id}`, deterministically matches skills to `companies.tech_stack`, and asks Gemini for `{subject, body, matched_skills}`. Code-level validation enforces the word limit, cliché-free openings, and anti-hallucination. One retry with feedback, then a grounded fallback.
- Approved drafts are sent as an `ai_drafts` JSON form field on `/api/campaigns/start`; the worker uses them per company instead of the static template.
- Without `GEMINI_API_KEY` (or with `AI_MOCK_MODE=true`), a deterministic mock client keeps Demo Mode and tests fully offline. Token usage is logged per call.

## Key Environment Variables
| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./email_automation.db` | Async DB connection string |
| `ALLOWED_ORIGINS` | `http://localhost:8000` | Comma-separated CORS origins |
| `SEND_COOLDOWN_DAYS` | `30` | Days before re-sending to same recipient is allowed |
| `COMPANIES_CSV_PATH` | `./companies.sample.csv` | Path to seed CSV (fictional sample by default) |
| `SMTP_HOST` / `SMTP_PORT` | `smtp.gmail.com` / `587` | SMTP server |
| `TOKEN_ENCRYPTION_KEY` | unset | Fernet key for OAuth token encryption (`FERNET_KEY` alias) |
| `DEMO_MODE` | `false` | Force mock AI + sandbox mode for safe demos |
| `GEMINI_API_KEY` | unset | Enables live Gemini calls; unset = deterministic mock |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Gemini model for parsing/drafting |
| `AI_MOCK_MODE` | `false` | Force deterministic mock responses |
| `AI_REQUESTS_PER_HOUR` | `40` | Per-IP/session AI rate limit |
| `AI_PARSE_CACHE_TTL_SECONDS` | `86400` | CV parse cache lifetime |

## Key API Endpoints
- `GET /api/companies` — list active, non-suppressed companies
- `POST /api/cv/parse` — extract + parse a CV (cached by PDF hash)
- `POST /api/ai/draft` — grounded per-company email draft
- `POST /api/public/opt-out` — add email to suppression list
- `POST /api/campaigns/start` — start campaign (multipart form + PDF)
- `GET /api/campaigns/{job_id}/stream` — SSE progress stream
- `POST /api/campaigns/{job_id}/cancel` — cancel running campaign
- `POST /api/test-email` — send test email to self
