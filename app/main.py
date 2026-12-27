"""FastAPI Web Application for OpenJobJo."""

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select, text
from starlette.formparsers import MultiPartParser

from app import config
from app.adapters import factory as delivery_factory
from app.adapters.base import EmailDeliveryAdapter
from app.adapters.oauth import OAuthNotConfigured, OAuthTokenStore
from app.adapters.sandbox import SandboxAdapter
from app.ai.extraction import ScannedPDFError
from app.ai.job import (
    JobTextError,
    clean_job_text,
    job_rules,
    match_job,
    normalise_job,
    read_job,
    write_job_email,
)
from app.ai.pipeline import TONES, default_goal, parse_cv_bytes, write_email
from app.ai.schemas import Goal, ParsedCV, ParsedJob, Tone
from app.ai.slop import MAX_WORDS, lint_email
from app.campaign_store import create_campaign, update_campaign
from app.companies import (
    Company,
    get_all_companies,
    get_companies_by_ids,
)
from app.company_upload import (
    CompanyUploadError,
    CorruptedFileError,
    extract_companies,
    is_valid_email,
    name_from_email,
)
from app.config import (
    ALLOWED_ORIGINS,
    SEND_DELAY_MAX_SECONDS,
    SEND_DELAY_MIN_SECONDS,
    TRUSTED_PROXY_HOPS,
    UNDO_WINDOW_SECONDS,
)
from app.database import DATABASE_IS_SQLITE, async_session_factory, engine
from app.jobs import JobStatus, job_manager
from app.legal import POLICY_VERSION, render_legal_page
from app.mailer import run_campaign_worker
from app.models import Base, CampaignStatus, SandboxOutbox, SuppressedEmail
from app.oauth_flow import (
    GMAIL_SESSION_COOKIE,
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL_SECONDS,
    OAuthFlowError,
    build_google_authorize_url,
    create_gmail_session,
    create_oauth_state,
    exchange_code_and_store_token,
    oauth_status_summary,
    read_gmail_session,
    render_oauth_callback_html,
    request_is_https,
    revoke_google_access,
    verify_oauth_state,
)
from app.retention import cleanup_loop, run_cleanup
from app.sandbox import DEMO_SENDER_EMAIL, SAMPLE_CV_FILENAME, build_sample_cv_pdf
from app.security import PDFValidationError, rate_limiter, validate_pdf_content
from app.seed import seed_companies_from_csv
from app.templates_engine import (
    cv_attachment_name,
    sanitize_multiline,
    sanitize_single_line,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("app")

# Uploads above 1 MB normally spill into a temporary file on disk. Keep every CV
# we accept in memory, as the privacy policy promises.
MultiPartParser.spool_max_size = config.MAX_CV_SIZE_BYTES + 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    # SQLite (local/dev/tests) can bootstrap its schema. PostgreSQL (Supabase)
    # must be migrated exclusively via `alembic upgrade head`.
    if DATABASE_IS_SQLITE:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    # Seed companies from CSV
    await seed_companies_from_csv()
    if not config.PRIVACY_CONTACT_EMAIL or not config.OPERATOR_NAME:
        logger.warning("Set OPERATOR_NAME and PRIVACY_CONTACT_EMAIL: /privacy must name who to contact.")
    await run_cleanup()
    stop_cleanup = asyncio.Event()
    cleanup_task = asyncio.create_task(cleanup_loop(stop_cleanup))
    logger.info("Application initialized (SQLite bootstrap=%s)", DATABASE_IS_SQLITE)
    try:
        yield
    finally:
        stop_cleanup.set()
        try:
            await asyncio.wait_for(cleanup_task, timeout=5)
        except asyncio.TimeoutError:
            logger.warning("Retention cleanup was still running at shutdown")
        await engine.dispose()


app = FastAPI(
    title="OpenJobJo",
    description="Turn a CV into one honest, checked application email and send it to curated Jordanian tech companies.",
    version="2.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Self-hosted assets (the Inter font). Read-only, no directory listing.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def get_client_ip(request: Request) -> str:
    """Client IP for rate limiting, resistant to X-Forwarded-For spoofing.

    A client can put anything at the *start* of X-Forwarded-For; each proxy
    appends the address it saw to the *end*. With ``TRUSTED_PROXY_HOPS`` trusted
    proxies in front of the app, the entry that many places from the right is
    the real client. With 0, the header is ignored.
    """
    direct = request.client.host if request.client else "127.0.0.1"
    if TRUSTED_PROXY_HOPS <= 0:
        return direct
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(hops) >= TRUSTED_PROXY_HOPS:
        return hops[-TRUSTED_PROXY_HOPS]
    return direct


def gmail_session_email(request: Request) -> str:
    """The Gmail account this browser connected through Google sign-in."""
    return read_gmail_session(request.cookies.get(GMAIL_SESSION_COOKIE))


async def _load_suppressed_emails(emails: Iterable[str]) -> set[str]:
    """Return the lower-cased subset of *emails* present in suppressed_emails."""
    normalized = {email.strip().lower() for email in emails if email and email.strip()}
    if not normalized:
        return set()
    async with async_session_factory() as session:
        result = await session.execute(
            select(SuppressedEmail.email).where(SuppressedEmail.email.in_(normalized))
        )
        return {email.lower() for email in result.scalars().all()}


def _tech_stack_from_payload(value: Any) -> tuple[str, ...]:
    """Accept a list (or a separators-delimited string) from JSON payloads."""
    if value is None:
        return ()
    if isinstance(value, str):
        raw_items: Iterable[Any] = re.split(r"[;|,]", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = value
    else:
        return ()

    items: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        item = sanitize_single_line(str(raw), 60)
        if item and item.lower() not in seen:
            seen.add(item.lower())
            items.append(item)
    return tuple(items)


def _build_custom_company(
    name: Any,
    email: Any,
    tech_stack: Any = None,
    city: Any = "",
    index: int = 1,
) -> Optional[Company]:
    """Build a read-only Company for a session upload, or None if invalid.

    Custom companies use deterministic negative ids so they can never collide
    with DB-backed ``companies.id`` values.
    """
    clean_email = str(email or "").strip().lower()
    if not is_valid_email(clean_email):
        return None

    clean_name = sanitize_single_line(str(name or ""), 255) or name_from_email(clean_email)
    return Company(
        id=-index,
        name=clean_name,
        email=clean_email,
        tech_stack=_tech_stack_from_payload(tech_stack),
        city=sanitize_single_line(str(city or ""), 100),
        is_custom=True,
    )


def _company_payload(company: Company) -> dict[str, Any]:
    return {
        "id": company.id,
        "name": company.name,
        "email": company.email,
        "tech_stack": list(company.tech_stack),
        "city": company.city,
        "is_custom": company.is_custom,
    }


# HEAD as well as GET: uptime monitors such as UptimeRobot send HEAD requests.
@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    companies = await get_all_companies()
    return {
        "status": "healthy",
        "companies_loaded": len(companies),
        "active_jobs": job_manager.get_active_count()
    }


@app.get("/health/db")
async def health_db():
    """Liveness probe for the database; used by Docker/Supabase checks."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        )
    return {"status": "ok", "db": "connected"}


def _asset_version() -> str:
    """Short content hash of our JS + CSS, so a deploy busts browser caches."""
    digest = hashlib.sha256()
    for name in ("app.js", "app.css", "lightfall.js"):
        path = STATIC_DIR / name
        if path.exists():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend interface not found.")
    html_text = index_file.read_text(encoding="utf-8")
    return html_text.replace("?v=__ASSET_VERSION__", f"?v={_asset_version()}")


@app.get("/privacy", response_class=HTMLResponse)
def serve_privacy():
    """Privacy policy; Google's OAuth consent screen links here."""
    return render_legal_page("privacy.html").replace("?v=__ASSET_VERSION__", f"?v={_asset_version()}")


@app.get("/terms", response_class=HTMLResponse)
def serve_terms():
    return render_legal_page("terms.html").replace("?v=__ASSET_VERSION__", f"?v={_asset_version()}")


@app.get("/api/companies")
async def api_get_companies():
    companies = await get_all_companies()
    return {
        "total": len(companies),
        "companies": [
            {"id": c.id, "name": c.name, "email": c.email, "city": c.city}
            for c in companies
        ],
    }


@app.get("/api/config")
async def api_config(request: Request):
    """Everything the UI needs to describe the flow truthfully."""
    companies = await get_all_companies()
    return {
        "company_count": len(companies),
        "undo_seconds": UNDO_WINDOW_SECONDS,
        "send_delay": {"min": SEND_DELAY_MIN_SECONDS, "max": SEND_DELAY_MAX_SECONDS},
        "word_limit": MAX_WORDS,
        "tones": [{"id": key, "label": str(spec["label"])} for key, spec in TONES.items()],
        "oauth": oauth_status_summary(email=gmail_session_email(request)),
        "smtp_app_password_enabled": config.SMTP_APP_PASSWORD_ENABLED,
    }


def _require_consent(given: bool, purpose: str) -> None:
    """Refuse to process personal data without the visitor's explicit consent.

    Jordan's PDPL (Law 24 of 2023) wants it before processing, for each purpose,
    and before data leaves the country. The browser asks; this enforces it.
    """
    if not given:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tick the consent box first. We can't use your data without your agreement.",
        )
    logger.info("Consent given: purpose=%s policy=%s", purpose, POLICY_VERSION)


@app.post("/api/companies/upload")
async def api_upload_companies(request: Request, file: UploadFile = File(...)):
    """Parse a session-scoped company list from an uploaded CSV/XLSX file.

    Uploaded companies are never written to the shared ``companies`` table;
    they are returned with negative ids for use in a single campaign session.
    """
    ip = get_client_ip(request)
    can_upload, reason = rate_limiter.can_upload(ip)
    if not can_upload:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)
    # Count the attempt even when parsing fails so abusive uploads stay bounded.
    rate_limiter.record_upload(ip)

    content = await file.read()
    try:
        result = await asyncio.to_thread(
            extract_companies, content, file.filename or ""
        )
    except CorruptedFileError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.message,
        )
    except CompanyUploadError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        )

    suppressed = await _load_suppressed_emails(c.email for c in result.companies)
    companies = [
        Company(
            id=-index,
            name=uploaded.name,
            email=uploaded.email,
            tech_stack=uploaded.tech_stack,
            city=uploaded.city,
            is_custom=True,
        )
        for index, uploaded in enumerate(result.companies, start=1)
        if uploaded.email not in suppressed
    ]

    stats = result.stats
    return {
        "companies": [_company_payload(company) for company in companies],
        "stats": {
            "total_rows": stats.total_rows,
            "valid": stats.valid,
            "invalid": stats.invalid,
            "duplicates": stats.duplicates,
            "skipped_suppressed": stats.valid - len(companies),
        },
    }


# ── AI: CV parsing + grounded drafting ──────────────────────────────────────

class WriteEmailRequest(BaseModel):
    parsed: ParsedCV
    tone: Tone = "concise"
    goal: Optional[Goal] = None
    note: str = ""
    # Set for an email about one job; ``goal`` is ignored then.
    job: Optional[ParsedJob] = None
    consent: bool = False


class ReadJobRequest(BaseModel):
    parsed: ParsedCV
    job_text: str = ""
    consent: bool = False


class LintRequest(BaseModel):
    subject: str = ""
    body: str = ""
    parsed: Optional[ParsedCV] = None
    job: Optional[ParsedJob] = None


@app.post("/api/cv/parse")
async def api_cv_parse(
    request: Request,
    cv_file: UploadFile = File(...),
    consent: bool = Form(False),
):
    """Stage 1: extract text and parse the CV into structured data (cached)."""
    _require_consent(consent, "cv")
    ip = get_client_ip(request)
    can_use, reason = rate_limiter.can_use_ai(ip)
    if not can_use:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    content = await cv_file.read()
    try:
        validate_pdf_content(content, cv_file.filename or "CV.pdf")
    except PDFValidationError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    try:
        parsed, cv_hash, cached = await asyncio.to_thread(parse_cv_bytes, content)
    except ScannedPDFError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    except Exception:
        logger.exception("CV parsing failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI parser is temporarily unavailable. Please try again.",
        )

    rate_limiter.record_ai(ip)
    return {
        "cv_hash": cv_hash,
        "cached": cached,
        "parsed": parsed.model_dump(),
        "goal": default_goal(parsed),
    }


@app.post("/api/job/read")
async def api_job_read(req: ReadJobRequest, request: Request):
    """Read a pasted job post and compare it with the CV. Nothing is stored:
    the browser keeps the result and sends it back to write the email."""
    _require_consent(req.consent, "job")
    ip = get_client_ip(request)
    can_use, reason = rate_limiter.can_use_ai(ip)
    if not can_use:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    try:
        text = clean_job_text(req.job_text)
    except JobTextError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))

    try:
        job = await asyncio.to_thread(read_job, req.parsed, text)
    except JobTextError as exc:
        rate_limiter.record_ai(ip)  # the model was asked before we could tell
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
    except Exception as exc:
        # The error can quote the post, so only its type is logged.
        logger.error("Job reading failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI couldn't read the job just now. Please try again.",
        )

    rate_limiter.record_ai(ip)
    return {"job": job.model_dump(), "match": match_job(req.parsed, job).to_dict()}


@app.post("/api/ai/email")
async def api_ai_email(req: WriteEmailRequest, request: Request):
    """Stage 2: write ONE email from the CV, checked by the anti-slop checker.

    With ``job`` it is written for that job, and the match comes back with it.
    """
    # A saved draft reaches this without a parse, and it goes to Gemini too.
    _require_consent(req.consent, "email")
    ip = get_client_ip(request)
    can_use, reason = rate_limiter.can_use_ai(ip)
    if not can_use:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    note = sanitize_multiline(req.note, 300)
    match = None
    try:
        if req.job is not None:
            result, match = await asyncio.to_thread(write_job_email, req.parsed, req.job, req.tone, note)
        else:
            result = await asyncio.to_thread(write_email, req.parsed, req.tone, req.goal, note)
    except Exception as exc:
        # A validation error quotes the draft, so only its type is logged.
        logger.error("AI email writing failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI writer is temporarily unavailable. Please try again.",
        )

    rate_limiter.record_ai(ip)
    if match is None:
        return result.to_dict()
    return {**result.to_dict(), "match": match.to_dict()}


@app.post("/api/email/lint")
def api_email_lint(req: LintRequest, request: Request):
    """Live anti-slop check while the user edits. Pure Python, no AI call."""
    if not rate_limiter.allow_lint(get_client_ip(request)):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many checks. Wait a minute and keep typing.",
        )
    if len(req.subject) > 500 or len(req.body) > 8000:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="That email is far too long to check.",
        )
    rules = None
    if req.job is not None:
        job = normalise_job(req.job)
        rules = job_rules(job, match_job(req.parsed or ParsedCV(), job))
    return lint_email(req.subject, req.body, req.parsed, job=rules).to_dict()


# ── Gmail OAuth2 consent flow ────────────────────────────────────────────────

@app.get("/api/oauth/google/status")
def api_google_oauth_status(request: Request):
    return oauth_status_summary(email=gmail_session_email(request))


@app.get("/api/oauth/google/login")
def api_google_oauth_login(
    request: Request,
    email_hint: str = "",
    popup: bool = True,
    consent: bool = False,
):
    _require_consent(consent, "gmail")
    state = create_oauth_state(popup=popup)
    try:
        authorize_url = build_google_authorize_url(
            request,
            state=state,
            email_hint=email_hint,
        )
    except OAuthNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    response = RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        max_age=OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request_is_https(request),
    )
    return response


@app.get("/api/oauth/google/callback", response_class=HTMLResponse)
async def api_google_oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
):
    popup = True
    connected_email = ""
    try:
        payload = verify_oauth_state(state, request.cookies.get(OAUTH_STATE_COOKIE))
        popup = bool(payload.get("p", 1))
        if error:
            raise OAuthFlowError(f"Google authorization failed ({error}).")
        if not code:
            raise OAuthFlowError("Missing authorization code from Google.")
        email = await exchange_code_and_store_token(request, code=code)
        connected_email = email
        html_body = render_oauth_callback_html(
            success=True,
            email=email,
            popup=popup,
        )
    except (OAuthFlowError, OAuthNotConfigured) as exc:
        html_body = render_oauth_callback_html(
            success=False,
            error_message=str(exc),
            popup=popup,
        )
    except Exception:
        logger.exception("Unexpected error during Google OAuth callback")
        html_body = render_oauth_callback_html(
            success=False,
            error_message="Unexpected error while connecting Gmail.",
            popup=popup,
        )

    response = HTMLResponse(content=html_body, status_code=status.HTTP_200_OK)
    response.delete_cookie(key=OAUTH_STATE_COOKIE)
    if connected_email:
        response.set_cookie(
            key=GMAIL_SESSION_COOKIE,
            value=create_gmail_session(connected_email),
            max_age=config.GMAIL_SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=request_is_https(request),
        )
    return response


@app.post("/api/oauth/google/disconnect")
def api_google_oauth_disconnect(request: Request):
    """Revoke this browser's Gmail access at Google and delete its stored token."""
    email = gmail_session_email(request)
    removed = revoked = False
    if email:
        revoked = revoke_google_access(email)  # needs the token, so before the delete
        removed = OAuthTokenStore(fernet_key=config.TOKEN_ENCRYPTION_KEY).delete(email)
    response = JSONResponse({"success": True, "disconnected": removed, "revoked": revoked, "email": email})
    response.delete_cookie(key=GMAIL_SESSION_COOKIE)
    return response


# ── Campaign lifecycle ───────────────────────────────────────────────────────

@app.post("/api/campaigns/start")
async def api_start_campaign(
    request: Request,
    subject: str = Form(...),
    body: str = Form(...),
    sender_name: str = Form(""),
    sender_email: str = Form(""),
    app_password: str = Form(""),
    mode: str = Form("live"),
    company_ids: str = Form(""),  # Comma separated DB IDs: "1,2,3"
    custom_companies: str = Form(""),  # Optional JSON list of uploaded companies
    send_copy: bool = Form(False),
    cv_file: Optional[UploadFile] = File(None),
):
    """Queue one reviewed email for every selected company.

    The email is the same for everyone except ``{company}``. Nothing leaves
    during the undo window; the user can cancel it at no cost.
    """
    ip = get_client_ip(request)
    if mode not in ("live", "sandbox"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mode must be 'live' or 'sandbox'.")
    if mode == "live" and not config.SMTP_APP_PASSWORD_ENABLED:
        if app_password.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="App Passwords are turned off here. Connect Gmail with Google to send.",
            )
        if not config.GMAIL_OAUTH_ENABLED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Live sending isn't set up on this server. You can still use the demo run.",
            )

    job_manager.cleanup_expired()  # free slots held by stuck jobs first
    if mode == "sandbox":
        can_start, reason = rate_limiter.can_start_sandbox(ip)
    else:
        can_start, reason = rate_limiter.can_start_campaign(ip)
    if not can_start:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    # The email itself: refuse anything that would embarrass the sender.
    clean_subject = sanitize_single_line(subject, 150)
    clean_body = sanitize_multiline(body, 6000)
    report = lint_email(clean_subject, clean_body)
    if report.blocking:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Fix this before sending: " + " ".join(i.message for i in report.blocking[:3]),
        )

    # Parse and validate DB company IDs against the allowlist. Negative ids are
    # session-uploaded companies and are supplied via custom_companies instead.
    parsed_ids: list[int] = []
    for token in company_ids.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            cid = int(token)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid company selection.",
            )
        if cid > 0:
            parsed_ids.append(cid)

    selected_companies = await get_companies_by_ids(parsed_ids)

    # Optional session-scoped companies uploaded as a CSV/XLSX. They are never
    # inserted into the shared companies table.
    raw_custom: list[dict[str, Any]] = []
    if custom_companies.strip():
        try:
            parsed_custom = json.loads(custom_companies)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid custom companies payload.",
            )
        if not isinstance(parsed_custom, list) or len(parsed_custom) > 500:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="custom_companies must be a JSON list of at most 500 companies.",
            )
        for item in parsed_custom:
            if not isinstance(item, dict):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid custom companies payload.",
                )
            raw_custom.append(item)

    custom_suppressed = await _load_suppressed_emails(
        str(item.get("email") or "") for item in raw_custom
    )
    seen_emails = {company.email.lower() for company in selected_companies}
    for index, item in enumerate(raw_custom, start=1):
        company = _build_custom_company(
            item.get("name"),
            item.get("email"),
            item.get("tech_stack"),
            item.get("city"),
            index=index,
        )
        if company is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid custom company email: {item.get('email')!r}",
            )
        if company.email in custom_suppressed or company.email in seen_emails:
            continue
        seen_emails.add(company.email)
        selected_companies.append(company)

    if not selected_companies:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please select at least one company from the list.",
        )

    # Validate / default the CV (sandbox uses the built-in sample CV)
    if cv_file is not None:
        content = await cv_file.read()
        try:
            clean_filename = validate_pdf_content(content, cv_file.filename or "CV.pdf")
        except PDFValidationError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    elif mode == "sandbox":
        content = build_sample_cv_pdf()
        clean_filename = SAMPLE_CV_FILENAME
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please attach a CV PDF.")
    display_name = sanitize_single_line(sender_name, 80)
    attachment_name = cv_attachment_name(display_name, fallback=clean_filename)

    adapter: EmailDeliveryAdapter
    if mode == "sandbox":
        adapter = SandboxAdapter()
        sender_value = (sender_email or "").strip() or DEMO_SENDER_EMAIL
    elif app_password.strip() or not config.GMAIL_OAUTH_ENABLED:
        # Gmail App Password (advanced path): the password proves ownership.
        sender_value = (sender_email or "").strip()
        adapter = delivery_factory.build_adapter("live", sender_email=sender_value, app_password=app_password)
    else:
        # Google sign-in: only the account THIS browser connected may send.
        sender_value = gmail_session_email(request)
        if not sender_value:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Connect your Gmail account with Google before sending.",
            )
        adapter = delivery_factory.build_adapter("live", sender_email=sender_value, app_password="")

    if mode == "live":
        auth_ok, auth_msg = await asyncio.to_thread(adapter.verify)
        if not auth_ok:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=auth_msg)

    try:
        job = job_manager.create_job(client_ip=ip, total=len(selected_companies), mode=mode)
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))

    # The job now holds this client's slot. If anything fails before the
    # worker is running, fail the job so the slot is released; otherwise the
    # client would be locked out until the server restarts.
    try:
        campaign_id = await create_campaign(ip, mode, len(selected_companies))
        job.campaign_id = campaign_id
        job.starts_at = time.time() + UNDO_WINDOW_SECONDS

        worker_thread = threading.Thread(
            target=run_campaign_worker,
            kwargs=dict(
                job=job,
                sender_email=sender_value,
                sender_name=display_name,
                adapter=adapter,
                subject=clean_subject,
                body=clean_body,
                companies=selected_companies,
                cv_bytes=content,
                cv_filename=attachment_name,
                send_copy=send_copy,
                undo_seconds=UNDO_WINDOW_SECONDS,
            ),
            daemon=True,
        )
        worker_thread.start()
    except BaseException:
        job.cancel_event.set()
        job.mark_finished(JobStatus.failed, "The campaign could not be started.")
        raise

    return {
        "job_id": job.job_id,
        "total": len(selected_companies),
        "status": "queued",
        "mode": mode,
        "campaign_id": campaign_id,
        "sender": sender_value,
        "undo_seconds": UNDO_WINDOW_SECONDS,
        "starts_at": job.starts_at,
        "attachment": attachment_name,
    }


@app.get("/api/campaigns/{job_id}/stream")
async def api_campaign_stream(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campaign job not found.")

    async def event_generator():
        queue: asyncio.Queue = asyncio.Queue()
        job.add_subscriber(queue)
        try:
            # Send initial state
            yield f"event: init\ndata: {json.dumps(job.to_dict())}\n\n"

            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    evt = msg.get("event", "message")
                    data = json.dumps(msg.get("data", {}))
                    yield f"event: {evt}\ndata: {data}\n\n"
                    if evt == "finished":
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"

                if job.status in ("completed", "cancelled", "failed") and queue.empty():
                    break
        finally:
            job.remove_subscriber(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


@app.post("/api/campaigns/{job_id}/cancel")
def api_cancel_campaign(job_id: str):
    success = job_manager.cancel_job(job_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unable to cancel campaign (may already be finished).")
    job = job_manager.get_job(job_id)
    if job is not None and job.campaign_id is not None:
        update_campaign(job.campaign_id, CampaignStatus.cancelled)
    return {"success": True, "message": "Campaign cancellation requested."}


@app.get("/api/sandbox/outbox")
async def api_sandbox_outbox(job_id: str = ""):
    """Simulated deliveries for ONE demo run.

    ``job_id`` is required: an unguessable UUID only the browser that started
    the run knows. Without it this endpoint used to list every visitor's demo
    emails, including names and text taken from real CVs.
    """
    job_id = job_id.strip()
    if not job_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="job_id is required.",
        )
    query = (
        select(SandboxOutbox)
        .where(SandboxOutbox.job_id == job_id)
        .order_by(SandboxOutbox.created_at.asc(), SandboxOutbox.id.asc())
        .limit(600)
    )
    async with async_session_factory() as session:
        result = await session.execute(query)
        rows = list(result.scalars().all())
    items = [
        {
            "campaign_id": r.campaign_id,
            "job_id": r.job_id,
            "company_id": r.company_id,
            "company_name": r.company_name,
            "sender_email": r.sender_email,
            "recipient_email": r.recipient_email,
            "subject": r.subject,
            "body": r.body,
            "cv_filename": r.cv_filename,
            "cv_size_bytes": r.cv_size_bytes,
            "mime_valid": r.mime_valid,
            "error_message": r.error_message,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return {"items": items}


@app.get("/api/sandbox/sample-cv")
def api_sandbox_sample_cv():
    return Response(
        content=build_sample_cv_pdf(),
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="OpenJobJo_Sample_CV.pdf"'},
    )


@app.get("/api/campaigns/{job_id}")
def api_get_campaign_status(job_id: str):
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campaign job not found.")
    return job.to_dict()
