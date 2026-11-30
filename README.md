# ReachTech

A CV-to-email outreach service for sending a personalized application to a curated
list of tech companies — built around **safety guardrails**, **deterministic AI
grounding**, and **auditable delivery**.

FastAPI · PostgreSQL/SQLite · SQLAlchemy 2.0 + Alembic · server-sent events ·
PyMuPDF · Gemini structured output · Docker

---

## Why this exists

Sending 60 near-identical cold emails is easy to script and easy to get wrong:
duplicate sends, hallucinated claims, leaked personal data, and no record of what
actually left the machine. This project treats those as first-class engineering
problems rather than UI details.

The public repository ships **fictional** sample companies (`*.example` domains)
and no personal CVs. Real recipient lists and credentials are supplied via
environment variables and `.env`, both of which are git-ignored.

---

## Architecture

```mermaid
flowchart TD
    UI["Browser UI<br/>app/static/index.html"] -->|"multipart PDF + form"| API

    subgraph API["FastAPI · app/main.py"]
        API1["POST /api/cv/parse"]
        API2["POST /api/ai/draft"]
        API3["POST /api/campaigns/start"]
        API4["GET /api/campaigns/{id}/stream"]
        API5["POST /api/public/opt-out"]
    end

    API1 --> SEC["security.py<br/>magic-byte + 5 MB checks<br/>per-IP rate limits"]
    SEC --> AIPIPE["Two-Stage Grounded AI Pipeline · app/ai"]

    subgraph AIPIPE2["Two-Stage Grounded AI Pipeline"]
        direction TB
        S1["Stage 1 · Parse<br/>PyMuPDF text extraction<br/>SHA-256 cache<br/>strict ParsedCV schema"]
        S2["Stage 2 · Draft<br/>deterministic skill matching<br/>strict DraftedEmail schema<br/>code-level validation + 1 retry"]
        S1 -->|"ParsedCV (cached)"| S2
    end

    AIPIPE --> GEMINI["Gemini API<br/>response_schema JSON<br/>(MockGeminiClient when no key)"]
    API2 --> AIPIPE2

    API3 --> WORKER["Campaign worker<br/>app/mailer.py · daemon thread"]
    WORKER --> GUARD["Guardrails<br/>suppression list · cooldown · idempotency"]
    GUARD --> ADAPTERS

    subgraph ADAPTERS["Adapter Pattern · app/adapters"]
        direction LR
        SA["SandboxAdapter<br/>in-memory outbox"]
        SM["SmtpGmailAdapter<br/>app password"]
        OA["GmailOAuthAdapter<br/>encrypted refresh token"]
    end

    ADAPTERS --> DB[("SQLAlchemy 2.0<br/>async routes · sync worker")]
    DB --> PG[("PostgreSQL<br/>or SQLite")]
    DB -.->|"Alembic migrations"| DB

    WORKER -->|"progress events"| STORE["Campaign store<br/>in-memory job state"]
    STORE -->|"SSE"| API4
    API4 -->|"text/event-stream"| UI
```

**Request flow**

1. The UI uploads a CV to `POST /api/cv/parse`. Bytes are validated (PDF magic
   bytes, size limit), text is extracted with PyMuPDF, and Gemini returns a
   strict `ParsedCV` — cached by the PDF's SHA-256 so re-uploads and per-company
   drafting never re-parse the same file.
2. `POST /api/ai/draft` matches the candidate's real skills against the selected
   company's `tech_stack`, then asks Gemini for a short email. Every response is
   validated in code before it reaches the browser.
3. The user edits and explicitly approves each draft. `POST /api/campaigns/start`
   receives the approved drafts as `ai_drafts` JSON.
4. A background worker renders (or uses the approved draft), applies suppression,
   cooldown, and idempotency checks, then dispatches through the transport adapter.
5. The browser follows `GET /api/campaigns/{id}/stream` over SSE for live progress.

---

## Engineering highlights

| Concern | Implementation |
| --- | --- |
| **Anti-hallucination** | `app/ai/pipeline.py` rejects any `matched_skills` entry absent (case-insensitively) from the parsed CV, retries once with explicit feedback, then falls back to a deterministic grounded template. |
| **PDF security** | `app/security.py` verifies `%PDF-` magic bytes and a 5 MB ceiling before parsing; scanned/empty PDFs return `422` instead of silently producing an empty profile. |
| **CRLF / header sanitization** | Subjects and filenames are collapsed to a single line to block header injection; draft bodies are normalized to `\n` with repeated blank lines removed. |
| **Suppression list** | `suppressed_emails` is applied both when listing companies and immediately before dispatch, so opt-outs take effect mid-campaign. |
| **Idempotent delivery** | `delivery_logs.idempotency_key = sha256(sender:recipient:date)` is unique at the database level; a duplicate write cannot create a second send record. |
| **Send cooldown** | A successful delivery to the same `(sender, recipient)` inside `SEND_COOLDOWN_DAYS` is skipped, preventing accidental re-runs from spamming contacts. |
| **Bounded AI cost** | Parsing is cached per PDF hash, drafting sends only ~3 matched skills and one project, per-IP/session rate limits apply, and token usage is logged per call. |
| **Demo reliability** | `DEMO_MODE` / `AI_MOCK_MODE` (or a missing `GEMINI_API_KEY`) switches to a deterministic mock client, so demos and CI never hit the network. |
| **Auditability** | Campaigns, delivery attempts, sandbox outbox entries, and OAuth tokens are persisted through SQLAlchemy with Alembic-managed schema. |

### AI validation rules (enforced in code, not prompts)

- Body must be **under 150 words**.
- The opening sentence must not be a generic cliché
  ("I hope this email finds you well", "I am writing to express my interest", …).
- At most **three** matched skills, all copied verbatim from the CV.
- Exactly **one retry** with validation errors fed back; otherwise a deterministic
  fallback is returned. A hallucinated skill can never reach the send path.

---

## Quickstart

### 1. Docker (FastAPI + PostgreSQL)

```bash
docker compose up --build
```

Open <http://localhost:8000>. Migrations run automatically on boot and
`DEMO_MODE=true` means no Gmail or Gemini credentials are required.

### Supabase keep-alive

Free-tier Supabase projects pause after seven days without activity. Add an
`APP_HEALTH_URL` repository secret containing your full database health URL,
for example `https://your-app.example/health/db`. The
`.github/workflows/keep-alive.yml` workflow pings it daily at 09:00 UTC (and can
also be run manually) so the database stays active.

### 2. Local sandbox demo (no Docker)

```bash
pip install -r requirements.txt && DEMO_MODE=true AI_MOCK_MODE=true uvicorn app.main:app --reload
```

Open <http://localhost:8000>, click **Use the demo CV**, and run a sandbox
campaign — messages land in the in-memory outbox instead of real inboxes.

> Windows PowerShell: set variables with
> `$env:DEMO_MODE="true"; $env:AI_MOCK_MODE="true"` before the `uvicorn` command.

---

## Configuration

Copy `.env.example` to `.env` and adjust. Every value has a safe default; the
ones that matter most:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///...` locally, `postgresql+asyncpg://...` in Docker |
| `GEMINI_API_KEY` | Enables live Gemini calls; empty = deterministic mock |
| `GEMINI_MODEL` | Gemini model id for live parsing/drafting; ignored in demo/mock mode |
| `ALLOWED_ORIGINS` | Comma-separated CORS allowlist |
| `MAX_UPLOADS_PER_IP_PER_HOUR` | CSV/XLSX company-list upload limit per IP (default `15`) |
| `TOKEN_ENCRYPTION_KEY` | Fernet key encrypting stored OAuth refresh tokens |
| `DEMO_MODE` | Forces mock AI + sandbox transport for safe demos |
| `COMPANIES_CSV_PATH` | Company directory CSV; defaults to the fictional sample |

Generate a token key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

---

## Project layout

```
app/
  main.py             FastAPI routes, SSE stream, campaign orchestration
  security.py         PDF validation, sanitization, rate limiting
  mailer.py           Campaign worker: suppression, cooldown, dispatch
  models.py           SQLAlchemy models (campaigns, logs, outbox, tokens)
  database.py         Async route engines + sync worker engine
  seed.py             Idempotent CSV company seeding
  ai/                 Two-stage grounded pipeline (extraction, cache, schemas, client)
  adapters/           Sandbox / SMTP / Gmail OAuth transports
  static/index.html   Single-page UI with human-in-the-loop AI drafts
alembic/              Schema migrations
tests/                Pytest suite (unit + API integration)
```

---

## Development

```bash
pip install -r requirements.txt
python -m ruff check .
python -m pytest -q
```

CI runs both on every push and pull request across Python 3.12 and 3.13
(`.github/workflows/ci.yml`).

---

## Data & privacy notes

- `companies.sample.csv` contains only fictional companies on reserved
  `.example` domains; it exists so the demo has realistic tech stacks.
- `*.pdf`, `uploads/`, `legacy/`, `*.db`, and `.env*` are ignored by Git and
  Docker. Do not commit real CVs, API keys, or recipient lists.
- `TOKEN_ENCRYPTION_KEY` is required before enabling `GMAIL_OAUTH_ENABLED`;
  OAuth refresh tokens are never stored in plaintext.

## License

Released for portfolio and educational use.
