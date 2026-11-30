"""FastAPI Web Application for OpenJobJo."""

import asyncio
import json
import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app import config
from app.adapters import factory as delivery_factory
from app.adapters.base import EmailDeliveryAdapter
from app.adapters.oauth import OAuthNotConfigured, OAuthTokenStore
from app.adapters.sandbox import SandboxAdapter
from app.ai.extraction import ScannedPDFError
from app.ai.pipeline import draft_email, parse_cv_bytes
from app.ai.schemas import ParsedCV
from app.campaign_store import create_campaign, update_campaign
from app.companies import (
    Company,
    get_all_companies,
    get_companies_by_ids,
    get_company_by_id,
)
from app.company_upload import (
    CompanyUploadError,
    CorruptedFileError,
    extract_companies,
    is_valid_email,
    name_from_email,
)
from app.config import ALLOWED_ORIGINS
from app.database import DATABASE_IS_SQLITE, async_session_factory, engine
from app.jobs import job_manager
from app.mailer import run_campaign_worker, send_test_email
from app.models import Base, CampaignStatus, SandboxOutbox, SuppressedEmail
from app.oauth_flow import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL_SECONDS,
    OAuthFlowError,
    build_google_authorize_url,
    create_oauth_state,
    exchange_code_and_store_token,
    oauth_status_summary,
    render_oauth_callback_html,
    request_is_https,
    verify_oauth_state,
)
from app.sandbox import DEMO_SENDER_EMAIL, SAMPLE_CV_FILENAME, build_sample_cv_pdf
from app.security import PDFValidationError, rate_limiter, validate_pdf_content
from app.seed import seed_companies_from_csv
from app.templates_engine import (
    list_templates,
    render_email,
    sanitize_single_line,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # SQLite (local/dev/tests) can bootstrap its schema. PostgreSQL (Supabase)
    # must be migrated exclusively via `alembic upgrade head`.
    if DATABASE_IS_SQLITE:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    # Seed companies from CSV
    await seed_companies_from_csv()
    logger.info("Application initialized (SQLite bootstrap=%s)", DATABASE_IS_SQLITE)
    yield
    await engine.dispose()


app = FastAPI(
    title="OpenJobJo",
    description="A simple, public, zero-login tool for job seekers to reach curated tech companies.",
    version="1.0.0",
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


def get_client_ip(request: Request) -> str:
    """Extract real client IP considering reverse proxy headers."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "127.0.0.1"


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


@app.get("/health")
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


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend interface not found.")
    return index_file.read_text(encoding="utf-8")


@app.get("/api/companies")
async def api_get_companies():
    companies = await get_all_companies()
    return {
        "total": len(companies),
        "companies": [{"id": c.id, "name": c.name, "email": c.email} for c in companies],
        "templates": list_templates()
    }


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


class PreviewRequest(BaseModel):
    template_id: str = "internship"
    name: str = ""
    role: str = ""
    academic_background: str = ""
    company_name: Optional[str] = "Sample Tech Company"
    phone: Optional[str] = ""
    portfolio_url: Optional[str] = ""
    custom_note: Optional[str] = ""


@app.post("/api/preview")
def api_preview_email(req: PreviewRequest):
    subject, body = render_email(
        template_id=req.template_id,
        name=req.name,
        role=req.role,
        academic_background=req.academic_background,
        company=req.company_name or "Sample Tech Company",
        phone=req.phone or "",
        portfolio_url=req.portfolio_url or "",
        custom_note=req.custom_note or ""
    )
    return {
        "subject": subject,
        "body": body
    }


# ── Opt-out / Suppression ───────────────────────────────────────────────────

class OptOutRequest(BaseModel):
    email: str
    reason: Optional[str] = None


@app.post("/api/public/opt-out")
async def api_opt_out(req: OptOutRequest):
    email = (req.email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide a valid email address."
        )

    async with async_session_factory() as session:
        session.add(SuppressedEmail(email=email, reason=req.reason))
        try:
            await session.commit()
        except IntegrityError:
            # Already suppressed — opt-out is intentionally idempotent.
            await session.rollback()

    return {"success": True, "message": f"{email} has been unsubscribed."}


# ── AI: CV parsing + grounded drafting ──────────────────────────────────────

class CustomCompanyInput(BaseModel):
    name: str = ""
    email: str = ""
    tech_stack: Any = None
    city: str = ""


class AIDraftRequest(BaseModel):
    parsed: ParsedCV
    company_id: Optional[int] = None
    custom_company: Optional[CustomCompanyInput] = None
    note: str = ""
    session_id: Optional[str] = None


@app.post("/api/cv/parse")
async def api_cv_parse(request: Request, cv_file: UploadFile = File(...)):
    """Stage 1: extract text and parse the CV into structured data (cached)."""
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
    return {"cv_hash": cv_hash, "cached": cached, "parsed": parsed.model_dump()}


@app.post("/api/ai/draft")
async def api_ai_draft(req: AIDraftRequest, request: Request):
    """Stage 2: draft a grounded, per-company email."""
    ip = get_client_ip(request)
    rate_key = f"{ip}:{req.session_id or 'anon'}"
    can_use, reason = rate_limiter.can_use_ai(rate_key)
    if not can_use:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    if req.company_id is None and req.custom_company is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either company_id or custom_company.",
        )
    if req.company_id is not None and req.custom_company is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide only one of company_id or custom_company.",
        )

    if req.custom_company is not None:
        payload = req.custom_company
        company = _build_custom_company(
            payload.name, payload.email, payload.tech_stack, payload.city
        )
        if company is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="custom_company.email must be a valid email address.",
            )
    else:
        company = await get_company_by_id(req.company_id)
        if company is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Company not found or unavailable.",
            )

    try:
        draft = await asyncio.to_thread(
            draft_email, req.parsed, company, req.note
        )
    except Exception:
        logger.exception("AI drafting failed for company %s", company.email)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI writer is temporarily unavailable. Please try again.",
        )

    rate_limiter.record_ai(rate_key)
    return draft.model_dump()


# ── Gmail OAuth2 consent flow ────────────────────────────────────────────────

class OAuthDisconnectRequest(BaseModel):
    email: str


@app.get("/api/oauth/google/status")
def api_google_oauth_status(email: str = ""):
    return oauth_status_summary(email=email)


@app.get("/api/oauth/google/login")
def api_google_oauth_login(
    request: Request,
    email_hint: str = "",
    popup: bool = True,
):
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
    try:
        payload = verify_oauth_state(state, request.cookies.get(OAUTH_STATE_COOKIE))
        popup = bool(payload.get("p", 1))
        if error:
            raise OAuthFlowError(f"Google authorization failed ({error}).")
        if not code:
            raise OAuthFlowError("Missing authorization code from Google.")
        email = await exchange_code_and_store_token(request, code=code)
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
    return response


@app.post("/api/oauth/google/disconnect")
def api_google_oauth_disconnect(req: OAuthDisconnectRequest):
    email = (req.email or "").strip().lower()
    if not email or "@" not in email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide a valid email address.",
        )
    removed = OAuthTokenStore(fernet_key=config.TOKEN_ENCRYPTION_KEY).delete(email)
    return {"success": True, "disconnected": removed, "email": email}


# ── Test email ───────────────────────────────────────────────────────────────

@app.post("/api/test-email")
async def api_test_email(
    request: Request,
    sender_email: str = Form(...),
    app_password: str = Form(""),
    name: str = Form(...),
    role: str = Form(...),
    academic_background: str = Form(""),
    phone: str = Form(""),
    portfolio_url: str = Form(""),
    template_id: str = Form("internship"),
    custom_note: str = Form(""),
    cv_file: UploadFile = File(...)
):
    ip = get_client_ip(request)
    can_test, reason = rate_limiter.can_send_test(ip)
    if not can_test:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

    # Validate CV file
    try:
        content = await cv_file.read()
        clean_filename = validate_pdf_content(content, cv_file.filename or "CV.pdf")
    except PDFValidationError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    profile_data = {
        "template_id": template_id,
        "name": name,
        "role": role,
        "academic_background": academic_background,
        "phone": phone,
        "portfolio_url": portfolio_url,
        "custom_note": custom_note
    }

    # Execute test send in threadpool
    success, msg = await asyncio.to_thread(
        send_test_email,
        sender_email=sender_email,
        app_password=app_password,
        profile_data=profile_data,
        cv_bytes=content,
        cv_filename=clean_filename
    )

    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)

    rate_limiter.record_test(ip)
    return {"success": True, "message": msg}


# ── Campaign lifecycle ───────────────────────────────────────────────────────

@app.post("/api/campaigns/start")
async def api_start_campaign(
    request: Request,
    sender_email: str = Form(""),
    app_password: str = Form(""),
    name: str = Form(...),
    role: str = Form(...),
    academic_background: str = Form(""),
    phone: str = Form(""),
    portfolio_url: str = Form(""),
    template_id: str = Form("internship"),
    custom_note: str = Form(""),
    mode: str = Form("live"),
    company_ids: str = Form(""),  # Comma separated DB IDs: "1,2,3"
    custom_companies: str = Form(""),  # Optional JSON list of uploaded companies
    ai_drafts: str = Form(""),  # Optional JSON map: {company_id: {subject, body}}
    cv_file: Optional[UploadFile] = File(None)
):
    ip = get_client_ip(request)
    if mode not in ("live", "sandbox"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mode must be 'live' or 'sandbox'.")

    if mode == "sandbox":
        can_start, reason = rate_limiter.can_start_sandbox(ip)
    else:
        can_start, reason = rate_limiter.can_start_campaign(ip)
    if not can_start:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)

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

    # Optional per-company AI drafts the user explicitly approved in the UI.
    approved_drafts: dict[str, dict[str, str]] = {}
    if ai_drafts.strip():
        try:
            raw_drafts = json.loads(ai_drafts)
            if not isinstance(raw_drafts, dict):
                raise ValueError("ai_drafts must be a JSON object")
            allowed_ids = {c.id for c in selected_companies}
            for raw_id, item in raw_drafts.items():
                cid = int(raw_id)
                if cid not in allowed_ids or not isinstance(item, dict):
                    continue
                subject = sanitize_single_line(str(item.get("subject", "")), 150)
                body = str(item.get("body", "")).strip()
                if subject and body:
                    approved_drafts[str(cid)] = {
                        "subject": subject,
                        "body": body[:6000],
                    }
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid AI draft payload.",
            )

    # Validate / default the CV (sandbox uses the built-in sample CV)
    content = None
    clean_filename = None
    if cv_file is not None:
        content = await cv_file.read()
        clean_filename = validate_pdf_content(content, cv_file.filename or "CV.pdf")
    elif mode == "sandbox":
        content = build_sample_cv_pdf()
        clean_filename = SAMPLE_CV_FILENAME
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please attach a CV PDF.")

    adapter: EmailDeliveryAdapter
    sender_value = (sender_email or "").strip()

    if mode == "sandbox":
        adapter = SandboxAdapter()
        sender_value = sender_value or DEMO_SENDER_EMAIL
    else:
        adapter = delivery_factory.build_adapter("live", sender_email=sender_email, app_password=app_password)
        auth_ok, auth_msg = await asyncio.to_thread(adapter.verify)
        if not auth_ok:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=auth_msg)

    # Create job
    try:
        job = job_manager.create_job(client_ip=ip, total=len(selected_companies), mode=mode)
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e))

    campaign_id = await create_campaign(ip, mode, len(selected_companies))
    job.campaign_id = campaign_id

    profile_data = {
        "template_id": template_id,
        "name": name,
        "role": role,
        "academic_background": academic_background,
        "phone": phone,
        "portfolio_url": portfolio_url,
        "custom_note": custom_note,
        "ai_drafts": approved_drafts,
    }

    # Launch background worker thread
    worker_thread = threading.Thread(
        target=run_campaign_worker,
        kwargs=dict(
            job=job,
            sender_email=sender_value,
            adapter=adapter,
            profile_data=profile_data,
            companies=selected_companies,
            cv_bytes=content,
            cv_filename=clean_filename
        ),
        daemon=True
    )
    worker_thread.start()

    return {
        "job_id": job.job_id,
        "total": len(selected_companies),
        "status": "started",
        "mode": mode,
        "campaign_id": campaign_id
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
    query = (
        select(SandboxOutbox)
        .order_by(SandboxOutbox.created_at.desc(), SandboxOutbox.id.desc())
        .limit(200)
    )
    if job_id:
        query = query.where(SandboxOutbox.job_id == job_id)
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
