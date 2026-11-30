"""Two-stage, grounded CV → email drafting pipeline.

Stage 1 extracts text with PyMuPDF and asks Gemini for a strict ``ParsedCV``.
Results are cached by the SHA-256 of the PDF bytes, so re-uploading the same
file (or drafting for many companies) never re-parses it.

Stage 2 deterministically matches CV skills to the company's tech stack, then
asks Gemini for a short email. Every response is validated in code before it can
reach the user; one retry is allowed, after which a deterministic fallback is
returned instead of a hallucinated draft.
"""

import logging
import re
from typing import List, Optional, Sequence, Tuple

from app.ai.cache import TTLCache
from app.ai.extraction import extract_pdf_text, pdf_sha256
from app.ai.gemini import get_ai_client
from app.ai.schemas import DraftedEmail, ParsedCV
from app.companies import Company
from app.config import AI_MAX_CV_CHARS, AI_PARSE_CACHE_TTL_SECONDS
from app.templates_engine import sanitize_single_line

logger = logging.getLogger(__name__)

PARSE_CACHE = TTLCache(ttl_seconds=AI_PARSE_CACHE_TTL_SECONDS, max_entries=500)

MAX_BODY_WORDS = 150
MAX_SUBJECT_CHARS = 150

PARSE_SYSTEM = (
    "You extract structured data from CVs. Return only JSON that matches the "
    "schema. Never invent skills, projects, education, or links that are not "
    "present in the CV text."
)

DRAFT_SYSTEM = (
    "You write concise, specific job-application emails. Return only JSON with "
    "'subject', 'body' and 'matched_skills'. The body must be under 150 words, "
    "must not open with a generic cliché, and may only use facts supplied. "
    "'matched_skills' must be copied verbatim from the candidate's skills list."
)

_PARSE_PROMPT = """Extract the candidate's details from the CV below.

CV TEXT:
{text}
"""

# Phrases that make an opening sound templated. Checked against the first
# sentence only, case-insensitively.
GENERIC_OPENINGS = (
    "i hope this email finds you well",
    "i hope this finds you well",
    "i hope you are doing well",
    "i hope you're doing well",
    "i am writing to express my interest",
    "i'm writing to express my interest",
    "i am writing to express my strong interest",
    "i am writing to apply",
    "i'm writing to apply",
    "i am reaching out to express",
    "i am excited to apply",
    "i'm excited to apply",
    "as a passionate",
    "i came across your",
)

_WORD_SPLIT = re.compile(r"[^a-z0-9+#.]+")


# ── Stage 1 ──────────────────────────────────────────────────────────────────

def _normalise_parsed(parsed: ParsedCV) -> ParsedCV:
    return ParsedCV(
        full_name=parsed.full_name.strip()[:120],
        target_roles=[r.strip()[:120] for r in parsed.target_roles if r.strip()][:6],
        skills=[s.strip()[:80] for s in parsed.skills if s.strip()][:30],
        projects=[p.strip()[:300] for p in parsed.projects if p.strip()][:10],
        education=[e.strip()[:200] for e in parsed.education if e.strip()][:10],
        links=[u.strip()[:200] for u in parsed.links if u.strip()][:10],
    )


def parse_cv_bytes(
    content: bytes,
    client=None,
) -> Tuple[ParsedCV, str, bool]:
    """Parse a PDF into ``ParsedCV``, cached by SHA-256 of its bytes.

    Returns ``(parsed, cv_hash, was_cached)``.
    """
    digest = pdf_sha256(content)
    cached = PARSE_CACHE.get(digest)
    if cached is not None:
        logger.info("AI cv_parse cache=hit hash=%s", digest[:12])
        return cached, digest, True

    text = extract_pdf_text(content)
    client = client or get_ai_client()
    prompt = _PARSE_PROMPT.format(text=text[:AI_MAX_CV_CHARS])
    parsed, tokens = client.generate(prompt, ParsedCV, PARSE_SYSTEM)
    parsed = _normalise_parsed(parsed)

    logger.info(
        "AI cv_parse cache=miss hash=%s chars=%d tokens=%d",
        digest[:12],
        len(text),
        tokens,
    )
    PARSE_CACHE.set(digest, parsed)
    return parsed, digest, False


# ── Stage 2: deterministic grounding ─────────────────────────────────────────

def _tokens(value: str) -> set[str]:
    return {
        token for token in _WORD_SPLIT.split(value.lower()) if len(token) > 1
    }


def match_skills(
    parsed: ParsedCV, tech_stack: Optional[Sequence[str]]
) -> List[str]:
    """Return up to three CV skills that overlap the company's stack.

    Matching is case-insensitive and deterministic. With no stack (or no
    overlap) it falls back to the first three CV skills.
    """
    if not tech_stack:
        return parsed.skills[:3]

    stack = {str(item).strip().lower() for item in tech_stack if str(item).strip()}
    matched = [
        skill for skill in parsed.skills if skill.strip().lower() in stack
    ]

    if not matched:
        # Token-level fallback: "React.js" still matches "React".
        stack_tokens: set[str] = set()
        for item in stack:
            stack_tokens |= _tokens(item)
        for skill in parsed.skills:
            if _tokens(skill) & stack_tokens:
                matched.append(skill)

    return matched[:3] or parsed.skills[:3]


def select_project(parsed: ParsedCV, matched_skills: Sequence[str]) -> str:
    """Pick one project that mentions a matched skill, else the first project."""
    for project in parsed.projects:
        lowered = project.lower()
        if any(skill.lower() in lowered for skill in matched_skills):
            return project
    return parsed.projects[0] if parsed.projects else ""


def _build_draft_prompt(
    parsed: ParsedCV,
    company: Company,
    matched_skills: Sequence[str],
    project: str,
    note: str,
) -> str:
    return (
        f"Candidate: {parsed.full_name or 'Applicant'}\n"
        f"Target roles: {', '.join(parsed.target_roles) or 'Software Engineer'}\n"
        f"Matched skills: {', '.join(matched_skills) or 'none'}\n"
        f"Relevant project: {project or 'none'}\n"
        f"Company: {company.name}\n"
        f"Recipient email: {company.email}\n"
        f"User note: {note.strip() or 'none'}\n\n"
        "Write a specific application email to this company. Use only the "
        "candidate facts above, mention at most three matched skills and the "
        "one relevant project, stay under 150 words, and sign with the "
        "candidate's name."
    )


# ── Stage 2: validation ──────────────────────────────────────────────────────

def _first_sentence(body: str) -> str:
    stripped = body.strip()
    if not stripped:
        return ""
    sentence = re.split(r"(?<=[.!?])\s+", stripped, maxsplit=1)[0]
    return re.sub(r"\s+", " ", sentence).lower()


def validate_draft(draft: DraftedEmail, parsed: ParsedCV) -> List[str]:
    """Return code-level validation errors; empty list means the draft is safe."""
    errors: List[str] = []

    subject = (draft.subject or "").strip()
    body = (draft.body or "").strip()

    if not subject:
        errors.append("Subject must not be empty.")
    elif len(subject) > MAX_SUBJECT_CHARS:
        errors.append(f"Subject is longer than {MAX_SUBJECT_CHARS} characters.")

    if not body:
        errors.append("Body must not be empty.")
    else:
        word_count = len(body.split())
        if word_count >= MAX_BODY_WORDS:
            errors.append(
                f"Body is {word_count} words; it must be under {MAX_BODY_WORDS}."
            )
        opening = _first_sentence(body)
        if any(phrase in opening for phrase in GENERIC_OPENINGS):
            errors.append(
                "Opening is a generic cliché; start with a concrete, "
                "candidate-specific sentence."
            )

    if parsed.skills and not draft.matched_skills:
        errors.append("At least one matched skill is required.")

    allowed = {skill.strip().lower() for skill in parsed.skills}
    for skill in draft.matched_skills:
        if skill.strip().lower() not in allowed:
            errors.append(
                f"Invented skill {skill!r}: it does not exist in the parsed CV."
            )

    return errors


def _sanitize_draft(draft: DraftedEmail) -> DraftedEmail:
    body = (draft.body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    return DraftedEmail(
        subject=sanitize_single_line(draft.subject, MAX_SUBJECT_CHARS),
        body=body,
        matched_skills=[s.strip() for s in draft.matched_skills if s.strip()][:3],
    )


# ── Stage 2: fallback + orchestration ────────────────────────────────────────

def build_fallback_draft(
    parsed: ParsedCV,
    company: Company,
    matched_skills: Sequence[str],
    project: str,
) -> DraftedEmail:
    """Deterministic, grounded draft used when the model keeps hallucinating."""
    skills = list(matched_skills[:3]) or parsed.skills[:3]
    name = parsed.full_name or "Applicant"
    role = parsed.target_roles[0] if parsed.target_roles else "software engineering"
    skill_text = ", ".join(skills) if skills else "software development"
    project_text = (
        f" I recently built {project}, which uses that same foundation."
        if project
        else ""
    )

    body = (
        f"Dear Hiring Team at {company.name},\n\n"
        f"I am applying for {role} at {company.name}. My hands-on work with "
        f"{skill_text} would let me contribute to your team from the first "
        f"sprint.{project_text}\n\n"
        f"My CV is attached with the full details.\n\n"
        f"Best regards,\n{name}"
    )
    subject = f"{role} — {name}"
    return _sanitize_draft(
        DraftedEmail(subject=subject, body=body, matched_skills=skills)
    )


def draft_email(
    parsed: ParsedCV,
    company: Company,
    note: str = "",
    client=None,
) -> DraftedEmail:
    """Draft one company-specific email, validating and retrying once."""
    matched = match_skills(parsed, company.tech_stack)
    project = select_project(parsed, matched)
    prompt = _build_draft_prompt(parsed, company, matched, project, note)
    client = client or get_ai_client()

    draft, tokens = client.generate(prompt, DraftedEmail, DRAFT_SYSTEM)
    draft = _sanitize_draft(draft)
    logger.info(
        "AI draft company=%s attempt=1 tokens=%d", company.id, tokens
    )

    errors = validate_draft(draft, parsed)
    if errors:
        feedback = "\n".join(f"- {error}" for error in errors)
        retry_prompt = (
            f"{prompt}\n\nYour previous response was rejected:\n{feedback}\n"
            "Return corrected JSON. Copy matched_skills verbatim from the "
            "candidate's skills, keep the body under 150 words, and replace any "
            "generic opening with a concrete detail."
        )
        retry, retry_tokens = client.generate(
            retry_prompt, DraftedEmail, DRAFT_SYSTEM
        )
        retry = _sanitize_draft(retry)
        logger.info(
            "AI draft company=%s attempt=2 tokens=%d errors=%d",
            company.id,
            retry_tokens,
            len(errors),
        )
        retry_errors = validate_draft(retry, parsed)
        if not retry_errors:
            return retry
        logger.warning(
            "AI draft company=%s fell back after validation errors: %s",
            company.id,
            retry_errors,
        )

    if not errors:
        return draft

    return build_fallback_draft(parsed, company, matched, project)
