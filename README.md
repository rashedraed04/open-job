# OpenJobJo

Upload your CV, get one short application email written from it, and send that
email (with your CV attached) to Jordanian tech companies from your own Gmail.

**[Try it live](https://open-job.onrender.com)**: the sample CV and the demo run
need no sign-up and send nothing. Built by
[Rashed AL-Awamleh](https://rashed-raed.me).

Built for students and fresh graduates sending their first cold applications.
The engineering problem it solves is the one that makes most AI cover letters
useless: **generic, invented, obviously machine-written text.** OpenJobJo
treats that as something to enforce in code, not something to ask a model
nicely about.

FastAPI · SQLAlchemy 2.0 + Alembic · PostgreSQL/SQLite · Gemini structured
output · PyMuPDF · server-sent events · vanilla JS (no build step) · Docker

![The live checker flagging filler and an invented skill in the editor](docs/screenshots/checker.png)

---

## The flow

1. **Upload your CV.** The PDF is validated, its text extracted, and Gemini
   returns a strict `ParsedCV` (name, contact, skills, projects, work
   experience, education). You can correct any field; the email can only use
   what is there.
2. **Review one email.** The AI writes the middle paragraphs only. The greeting
   (`Dear {company} team,`), sign-off and signature are composed in code from
   your CV, so they can't drift into filler or invent a phone number. A live
   checker highlights problems in place while you type. Switch the tone
   (concise, warm, formal) or the goal (internship, junior role) and it
   rewrites, keeping the previous version one click away.
3. **Choose companies and send.** Pick from the curated list or upload your own
   CSV/XLSX, connect Gmail with Google sign-in, and send. You get a copy first,
   a 10-second undo window, sends spaced 8 to 15 seconds apart, and a live
   delivery log. Demo mode runs the whole thing without sending anything.

![Sending: each row resolves as the email is delivered](docs/screenshots/sending.png)

### Or write for one specific job

The start screen offers a second path. Paste a job post (English or Arabic) and
OpenJobJo writes one email for it, which you copy and send yourself.

- **Read.** Gemini lists what the post asks for and suggests the closest CV skill
  for each item. The post is untrusted input, like the CV.
- **Match, in code.** Every suggestion is checked against the CV and thrown away
  if the CV doesn't contain it. Must-haves count double in the match score.
- **Write.** The writer sees the confirmed matches and isn't told what is missing.
  If the job wants Kubernetes and the CV has Docker, the email leads with Docker.
  The checker rejects a draft that names a missing skill, or credits a tool to a
  project whose CV line doesn't mention it.

---

## Killing AI slop

`app/ai/slop.py` is a deterministic checker, about 500 lines of Python with no
model calls. The same code runs in three places:

| Where | What it does |
| --- | --- |
| On every AI draft | Any `error` finding triggers one rewrite with the exact findings fed back to the model. If the second draft still fails, a deterministic email assembled from the CV is used instead. Slop never reaches the user from the AI. |
| Live in the editor | `POST /api/email/lint` returns findings with character spans; the UI highlights each phrase in the textarea and explains it when the caret lands on it. |
| At send time | `block` findings (template leftovers like `[Your Name]`, an empty or absurdly long email) make `/api/campaigns/start` refuse the campaign. |

What it checks:

- **Specific first sentence.** "I hope this email finds you well", "I am
  writing to express…", "My name is…" and similar openings are errors.
- **Filler.** "passionate about", "highly motivated", "team player", "fast-paced
  environment", "proven track record" and about 40 more.
- **AI vocabulary.** "delve", "leverage", "seamless", "cutting-edge",
  "tapestry"… are warnings, since some are legitimate in context.
- **Grounding.** Every technology the email mentions (74 recognised,
  case-aware so "Go" the language isn't "go" the verb) must appear in the CV.
  An invented skill is an error.
- **Template leftovers.** `{{name}}`, `[Company Name]`, `<insert role>`, lorem
  ipsum. Only `{company}` is allowed, and it's filled per recipient.
- **Shape.** 45 to 170 words, short sentences, few links, a subject under 78
  characters, and not every sentence starting with "I".

The result is scored (100 minus 35 per block, 15 per error, 5 per warning) and
every claim in the draft is listed with where your CV says it.

---

## Architecture

```mermaid
flowchart TD
    UI["Browser UI · app/static<br/>index.html + app.js + app.css"]

    subgraph API["FastAPI · app/main.py"]
        P["POST /api/cv/parse"]
        W["POST /api/ai/email"]
        L["POST /api/email/lint"]
        S["POST /api/campaigns/start"]
        E["GET /api/campaigns/{id}/stream (SSE)"]
        O["/api/oauth/google/*"]
    end

    UI --> P & W & L & S & O
    E -->|"text/event-stream"| UI

    P --> SEC["security.py<br/>PDF magic bytes · 5 MB · rate limits"]
    SEC --> PARSE["Stage 1 · parse<br/>PyMuPDF → Gemini → ParsedCV<br/>SHA-256 cache"]
    W --> DRAFT["Stage 2 · write<br/>middle paragraphs only<br/>greeting + signature in code"]
    DRAFT --> SLOP["slop.py checker<br/>retry once with findings<br/>else deterministic fallback"]
    L --> SLOP
    PARSE & DRAFT --> GEM["Gemini structured output<br/>(MockGeminiClient without a key)"]

    S --> WORKER["Campaign worker · app/mailer.py<br/>undo window → copy to sender →<br/>per-company send, jittered delay"]
    WORKER --> GUARD["suppression · cooldown · idempotency key"]
    GUARD --> AD["Adapters<br/>Sandbox · SMTP App Password · Gmail API (OAuth)"]
    WORKER --> JOB["Job state + subscribers"] --> E
    AD --> DB[("SQLAlchemy 2.0 · Alembic<br/>PostgreSQL or SQLite")]
```

---

## Engineering highlights

| Concern | Implementation |
| --- | --- |
| **Grounded AI** | The model writes only the body. Facts are checked against the parsed CV in code; prompts mark the CV as untrusted data, so instructions hidden inside a CV are ignored. |
| **Gmail ownership** | After Google sign-in, a signed, expiring `HttpOnly` cookie binds the connected account to the browser that connected it. Nobody can send from, check, or disconnect someone else's Gmail by typing their address. |
| **Undo window** | Nothing leaves during the first 10 seconds. Cancelling then costs nothing; the worker checks the cancel flag between every step. |
| **Copy to self** | The sender gets the exact email the first company gets, marked `[Your copy]`, before anyone else does. |
| **Human pacing** | Live sends are spaced by a random 8 to 15 seconds; the UI counts down to the next one. |
| **Idempotent delivery** | `delivery_logs.idempotency_key = sha256(sender:recipient:date)` is unique in the database. A failed attempt can be retried and upgraded to `sent`; a duplicate send can't be recorded. |
| **Cooldown + block list** | Recipients emailed by the same sender within `SEND_COOLDOWN_DAYS` are skipped. Addresses in the `suppressed_emails` table are never emailed, even mid-campaign. The table is owner-managed (no public endpoint, so nobody can block other companies' addresses). |
| **Client IP trust** | `X-Forwarded-For` is read from the right, trusting only `TRUSTED_PROXY_HOPS` proxies, so rate limits can't be bypassed with a spoofed header. |
| **Private demo outbox** | The sandbox outbox is readable only with the unguessable job id of your own run. |
| **No innerHTML for untrusted text** | CV text and company names reach the DOM through `textContent` only. |
| **Professional attachment** | The CV is attached as `First_Last_CV.pdf` and the From line carries your name. |
| **Overloaded AI** | Gemini 500, 502, 503 and 504 responses are retried with backoff, up to 5 attempts. A 429 is not retried: a used-up quota won't recover in seconds. |
| **No stuck campaigns** | Every run has a deadline (2 minutes plus 1 per company). A run that fails to start or hangs is marked failed and frees the visitor's slot, and a late worker can't send. |
| **Theme and motion** | Opens in dark, remembers your choice, and sets the theme before first paint so nothing flashes. The animated background becomes a still frame under reduced motion or without GPU acceleration. |
| **Demo reliability** | Without a Gemini key, a deterministic mock client parses and writes. Demos and CI never touch the network. |

---

## Quickstart

### Docker (FastAPI + PostgreSQL)

```bash
docker compose up --build
```

Open <http://localhost:8000>. Migrations run on boot and demo mode is on, so no
Gmail or Gemini credentials are needed.

### Local (no Docker)

```bash
pip install -r requirements.txt
DEMO_MODE=true AI_MOCK_MODE=true uvicorn app.main:app --reload
```

Open <http://localhost:8000> and click **Use a sample CV instead**. Choose
**Demo run** in step 3: every email lands in the demo outbox, where you can read
exactly what each company would get.

> Windows PowerShell: `$env:DEMO_MODE="true"; $env:AI_MOCK_MODE="true"` before
> the `uvicorn` command.

### Sending from Render

Render's free instances block outbound SMTP, so the Gmail App Password option
can't connect there. Use **Connect Gmail** (Google sign-in), which sends over
HTTPS. App Passwords are off by default; set `SMTP_APP_PASSWORD_ENABLED=true` to
use them locally or on a host that allows port 587.

### Render keep-awake

Render's free web services go to sleep after 15 minutes without traffic, and the
first visit after that waits through a cold start. To keep the app awake, set up
an uptime monitor such as UptimeRobot to ping `https://your-app.example/health`
every 10 minutes. `/health` answers both GET and HEAD (UptimeRobot's free
monitors send HEAD) and reads the company table, so each ping also counts as
database activity. One service running all month fits inside Render's 750 free
instance hours.

### Supabase keep-alive

Free-tier Supabase projects pause after seven days without activity. Add an
`APP_HEALTH_URL` repository secret with your database health URL (for example
`https://your-app.example/health/db`); `.github/workflows/keep-alive.yml` pings
it daily.

---

## Configuration

Copy `.env.example` to `.env`. Every value has a safe default; the ones that
matter most:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///...` locally, `postgresql+asyncpg://...` in Docker |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | Live Gemini parsing and writing; empty key = deterministic mock |
| `GEMINI_THINKING_LEVEL` | Default `medium`; leave it empty for Gemini 2.5 and older |
| `GEMINI_TIMEOUT_SECONDS` / `GEMINI_MAX_ATTEMPTS` | Time limit per attempt and total attempts when Gemini is overloaded (default `15` / `5`) |
| `GMAIL_OAUTH_ENABLED`, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | Google sign-in for sending through the Gmail API |
| `TOKEN_ENCRYPTION_KEY` | Fernet key encrypting stored refresh tokens (required for OAuth) |
| `SESSION_SECRET` | Signs the Gmail session cookie (falls back to the token key) |
| `UNDO_WINDOW_SECONDS` | Seconds before anything is sent (default `10`) |
| `SEND_DELAY_MIN_SECONDS` / `SEND_DELAY_MAX_SECONDS` | Random spacing between live sends (default `8` to `15`) |
| `TRUSTED_PROXY_HOPS` | Proxies in front of the app (`1` on Render, `0` when exposed directly) |
| `ALLOWED_ORIGINS` | Comma-separated CORS allowlist |
| `OPERATOR_NAME` / `PRIVACY_CONTACT_EMAIL` | Who runs this copy; shown on `/privacy` and `/terms` (set both in production) |
| `GEMINI_BILLING_ENABLED` | Set to `true` only with Gemini billing on; it changes the disclosure on `/privacy` |
| `DATA_RETENTION_DAYS` | Days before campaign records are deleted (default `30`) |
| `COMPANIES_CSV_PATH` | Company directory CSV; defaults to the fictional sample |

Generate a token key:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

**Gmail API note.** Google treats `gmail.send` as a sensitive scope, so what
users see depends on the OAuth app's status in Google Cloud:

- **Testing:** only the test users you list (up to 100) can connect, and refresh
  tokens expire after 7 days.
- **In production, not verified:** anyone can connect, up to 100 users in total,
  after clicking through Google's "unverified app" warning.
- **Verified:** no warning and no user cap.

Publishing needs a privacy policy URL. The app serves one at `/privacy` and terms
at `/terms`, in English and Arabic. If you run your own copy, set `OPERATOR_NAME`
and `PRIVACY_CONTACT_EMAIL`, and edit both pages if you host it elsewhere.

---

## Project layout

```
app/
  main.py             Routes, SSE stream, campaign start, asset cache-busting
  mailer.py           Worker: undo window, copy to self, guardrails, pacing
  jobs.py             Campaign state, deadlines, live-progress subscribers
  company_upload.py   CSV/XLSX company lists
  security.py         PDF validation, sanitization, rate limits
  oauth_flow.py       Google consent flow + signed Gmail session cookie
  retention.py        Deletes expired records on a timer
  legal.py            Fills in /privacy and /terms from configuration
  suppress.py         Command that blocks a company's address
  templates_engine.py {company} rendering, attachment naming
  ai/
    pipeline.py       Parse → write → check → retry → fallback
    job.py            Read a job post → match → score → write for it
    terms.py          Whole-term skill matching (Java is not JavaScript)
    slop.py           The anti-slop checker
    gemini.py         Gemini client + deterministic mock
    schemas.py        ParsedCV / ParsedJob / DraftedEmail
  adapters/           Sandbox / SMTP / Gmail API transports
  static/             index.html, privacy.html, terms.html, app.css, app.js,
                      lightfall.js (animated background), self-hosted Inter
alembic/              Schema migrations
tests/                174 tests: checker, pipeline, worker, API, OAuth
```

---

## Development

```bash
pip install -r requirements.txt
python -m ruff check .
python -m pytest -q
```

CI runs both on every push and pull request (`.github/workflows/ci.yml`).

---

## Data and privacy

- The CV file is never stored. It's parsed in memory and attached only to the
  emails you send. The details read from it stay in server memory for up to 24
  hours.
- Each live send is logged: sender, recipient, subject, the first 200 characters
  of the body, and the result. This is what enforces the cooldown.
- Nothing is read until the visitor ticks a consent box, and Gmail has its own.
  The server enforces both.
- Expired records are deleted automatically: send logs and campaign records after
  30 days, demo emails after 24 hours, Gmail tokens after 30 days or on
  **Disconnect**, which also cancels the access at Google.
- A company that opts out is blocked with `python -m app.suppress <email>`.
- The full policy is at [`/privacy`](https://open-job.onrender.com/privacy) and
  the terms are at [`/terms`](https://open-job.onrender.com/terms).
- `companies.sample.csv` contains fictional companies on reserved `.example`
  domains. Real recipient lists, CVs, keys and `.env` files are git-ignored.
- OAuth refresh tokens are encrypted at rest with Fernet.

## License

Released for portfolio and educational use.

The animated background is ported from
[React Bits Lightfall](https://reactbits.dev/c/backgrounds/lightfall)
(© 2026 David Haz, MIT + Commons Clause).
