"""Gemini client wrapper with a deterministic offline/demo implementation."""

import logging
import re
from typing import Optional, Tuple, Type

from pydantic import BaseModel

from app.ai.schemas import DraftedEmail, JobRequirement, ParsedCV, ParsedJob
from app.ai.slop import _TECH_RE
from app.config import (
    AI_MOCK_MODE,
    DEMO_MODE,
    GEMINI_API_KEY,
    GEMINI_MAX_ATTEMPTS,
    GEMINI_MODEL,
    GEMINI_THINKING_LEVEL,
    GEMINI_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)


def _extract_prompt_field(prompt: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}:\s*(.*)$", prompt, re.MULTILINE)
    return match.group(1).strip() if match else ""


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<![\w@])(\+?\d[\d\s()-]{7,}\d)(?![\w@])")
_LINK_RE = re.compile(
    r"(https?://\S+|(?:www\.)?(?:github\.com|linkedin\.com/in|gitlab\.com)/[\w./-]+)",
    re.IGNORECASE,
)
_VERB_START = re.compile(
    r"(?i)^(built|developed|designed|created|wrote|led|shipped|implemented|made)\b"
)


def _lower_first(text: str) -> str:
    if len(text) > 1 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


# Interchangeable tools, so the offline client can suggest a closest skill.
_SIMILAR_TOOLS = (
    ("Docker", "Kubernetes", "Terraform"),
    ("React", "Angular", "Vue", "Next.js"),
    ("PostgreSQL", "MySQL", "SQLite", "MongoDB"),
    ("FastAPI", "Django", "Flask", "Express", "Laravel", "Spring Boot"),
    ("Python", "Java", "C#", "Go", "PHP", "Ruby"),
    ("AWS", "Azure", "GCP"),
)


class MockGeminiClient:
    """Deterministic stand-in used when no API key is configured.

    It is deliberately simple but honest: it only reports skills, contact
    details and projects that literally appear in the CV text, and its drafts
    are written to pass the anti-slop checker.
    """

    is_mock = True

    def generate(
        self,
        prompt: str,
        schema: Type[BaseModel],
        system_instruction: Optional[str] = None,
    ) -> Tuple[BaseModel, int]:
        tokens = max(1, len(prompt) // 4)
        if schema is ParsedCV:
            return self._parse_cv(prompt), tokens
        if schema is ParsedJob:
            return self._read_job(prompt), tokens
        if schema is DraftedEmail:
            if _extract_prompt_field(prompt, "The job"):
                return self._draft_job_email(prompt), tokens
            return self._draft_email(prompt), tokens
        raise ValueError(f"Unsupported schema for mock client: {schema!r}")

    @staticmethod
    def _parse_cv(prompt: str) -> ParsedCV:
        text = prompt.split("<<<CV TEXT", 1)[-1].split("CV TEXT>>>", 1)[0].strip()
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        lowered = text.lower()

        name = lines[0][:80] if lines else "Demo Candidate"
        skills = [term for term, regex in _TECH_RE if regex.search(text)]
        if not skills:
            skills = ["Communication", "Problem Solving", "Teamwork"]

        roles = [
            line
            for line in lines[1:]
            if len(line.split()) <= 6
            and any(w in line.lower() for w in ("engineer", "developer", "analyst", "designer"))
        ][:3] or ["Software Engineer"]

        projects = []
        for line in lines:
            cleaned = re.sub(r"(?i)^projects?\s*:\s*", "", line).strip(" -•")
            if len(cleaned.split()) < 4:
                continue
            if "project" in line.lower() or _VERB_START.match(cleaned):
                projects.append(cleaned)
        projects = projects[:4]

        education = [
            line
            for line in lines
            if any(w in line.lower() for w in ("university", "bsc", "b.sc", "degree", "college"))
            and len(line.split()) >= 3
        ][:3]

        email_match = _EMAIL_RE.search(text)
        phone_match = _PHONE_RE.search(text)
        links = [m.group(0).rstrip(".,;") for m in _LINK_RE.finditer(text)][:5]

        if "student" in lowered or "expected" in lowered or "graduating" in lowered:
            level = "student"
        elif any(w in lowered for w in ("graduate", "graduated", "bsc", "b.sc")):
            level = "graduate"
        else:
            level = ""

        return ParsedCV(
            full_name=name,
            email=email_match.group(0) if email_match else "",
            phone=phone_match.group(1).strip() if phone_match else "",
            level=level,
            target_roles=roles,
            skills=skills[:15],
            projects=projects,
            education=education,
            links=links,
        )

    @staticmethod
    def _read_job(prompt: str) -> ParsedJob:
        """Only what the post spells out: labelled fields and known tools."""
        text = prompt.split("<<<JOB POST", 1)[-1].split("JOB POST>>>", 1)[0].strip()
        skills = [s.strip() for s in _extract_prompt_field(prompt, "Candidate's skills").split(",")]
        first = next((line.strip() for line in text.splitlines() if line.strip()), "")

        def labelled(*labels):
            for label in labels:
                match = re.search(rf"(?im)^\s*{label}\s*:\s*(.+)$", text)
                if match:
                    return match.group(1).strip()
            return ""

        def closest(tool):
            group = next((g for g in _SIMILAR_TOOLS if tool in g), ())
            return next((s for s in skills if s in group and s != tool), "")

        return ParsedJob(
            company=labelled("company", "employer"),
            title=labelled("job title", "title", "position", "role") or (first if len(first.split()) <= 6 else ""),
            requirements=[
                JobRequirement(name=term, closest=closest(term))
                for term, regex in _TECH_RE if regex.search(text)
            ],
        )

    @staticmethod
    def _draft_job_email(prompt: str) -> DraftedEmail:
        name = _extract_prompt_field(prompt, "Candidate") or "Applicant"
        role = _extract_prompt_field(prompt, "The job")
        company = _extract_prompt_field(prompt, "The company")
        where = "" if company.startswith("the company (") else f" at {company}"
        lead = [
            s.strip() for s in _extract_prompt_field(prompt, "Skills to lead with").split(",")
            if s.strip() and s.strip() != "none in particular"
        ][:3]
        project = _extract_prompt_field(prompt, "Work to open with").rstrip(". ")
        if project in ("", "none listed"):
            opening = f"Most of my recent work has been in {', '.join(lead) or 'software development'}."
        elif _VERB_START.match(project):
            opening = f"I {_lower_first(project)}."
        else:
            opening = f"My strongest project is {_lower_first(project)}."
        formal = _extract_prompt_field(prompt, "Tone").lower().startswith("formal")
        applying = "I am applying" if formal else "I'm applying"
        using = f" and would bring {', '.join(lead)}" if lead else ""
        title = re.sub(r"^the (.*) role$", r"\1", role) if role != "this role" else "Job"
        return DraftedEmail(
            subject=f"{title} application{': ' + lead[0] if lead else ''}, {name}",
            body=f"{opening}\n\n{applying} for {role}{where}{using}. My CV is attached.",
            skills_mentioned=lead,
            project_mentioned=project,
        )

    @staticmethod
    def _draft_email(prompt: str) -> DraftedEmail:
        name = _extract_prompt_field(prompt, "Candidate") or "Applicant"
        looking = _extract_prompt_field(prompt, "Looking for") or "a junior role"
        all_skills = [
            s.strip()
            for s in _extract_prompt_field(prompt, "Skills").split(",")
            if s.strip() and s.strip() != "none listed"
        ]
        project = _extract_prompt_field(prompt, "Strongest project").rstrip(". ")
        if project == "none listed":
            project = ""
        # Prefer the skills the project itself names, so the email never claims
        # a stack the project did not use.
        in_project = [s for s in all_skills if s.lower() in project.lower()]
        skills = (in_project + [s for s in all_skills if s not in in_project])[:3]
        tone_line = _extract_prompt_field(prompt, "Tone").lower()
        tone = next((t for t in ("concise", "warm", "formal") if tone_line.startswith(t)), "concise")

        def join(items):
            if not items:
                return "software development"
            return ", ".join(items[:-1]) + f" and {items[-1]}" if len(items) > 1 else items[0]

        skill_text = join(skills)
        # Skills the project did not name, so the second sentence adds
        # information instead of repeating the first.
        extra = [s for s in all_skills if s not in in_project][:2]
        if not project:
            opening = f"Most of my recent work has been in {skill_text}."
        elif _VERB_START.match(project):
            opening = f"I {_lower_first(project)}."
        else:
            opening = f"My strongest project is {_lower_first(project)}."
        short_goal = looking.split(" (")[0]

        if tone == "warm":
            second = ""
            if project and in_project and extra:
                second = f" Outside that project I mostly work in {join(extra)}."
            elif project and not in_project and skills:
                second = f" Day to day I work in {skill_text}."
            body = (
                f"{opening}{second}\n\n"
                f"I'd like to bring that experience to {{company}} in {short_goal}. "
                "My CV is attached, and I'm happy to walk you through the code."
            )
        elif tone == "formal":
            second = ""
            if project and in_project and extra:
                second = f" My other core skills are {join(extra)}."
            elif project and not in_project and skills:
                second = f" My core skills are {skill_text}."
            body = (
                f"{opening}{second}\n\n"
                f"I am applying for {short_goal} at {{company}}. "
                "My CV is attached for your review."
            )
        else:
            body = (
                f"{opening}\n\nI'm looking for {short_goal} at {{company}}, "
                f"working with {skill_text}. My CV is attached."
            )

        kind = "Internship" if "internship" in looking.lower() else "Junior developer"
        lead = skills[0] if skills else "software"
        return DraftedEmail(
            subject=f"{kind} application: {lead}, {name}",
            body=body,
            skills_mentioned=skills,
            project_mentioned=project,
        )


class GeminiClient:
    """Thin wrapper around the synchronous ``google-genai`` SDK."""

    is_mock = False

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        from google import genai
        from google.genai import types

        key = api_key or GEMINI_API_KEY
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        # Retry overload errors, but not 429: a used-up quota will not recover
        # within a few seconds and retrying only burns more of it.
        self._client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                timeout=GEMINI_TIMEOUT_SECONDS * 1000,
                retry_options=types.HttpRetryOptions(
                    attempts=GEMINI_MAX_ATTEMPTS,
                    initial_delay=1.0,
                    max_delay=6.0,
                    http_status_codes=[500, 502, 503, 504],
                ),
            ),
        )
        self.model = model or GEMINI_MODEL

    def generate(
        self,
        prompt: str,
        schema: Type[BaseModel],
        system_instruction: Optional[str] = None,
    ) -> Tuple[BaseModel, int]:
        from google.genai import types

        thinking = (
            types.ThinkingConfig(thinking_level=GEMINI_THINKING_LEVEL.upper())
            if GEMINI_THINKING_LEVEL
            else None
        )
        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                system_instruction=system_instruction,
                temperature=0.2,
                thinking_config=thinking,
            ),
        )

        parsed = getattr(response, "parsed", None)
        if parsed is None:
            parsed = schema.model_validate_json(response.text or "{}")
        elif not isinstance(parsed, schema):
            parsed = schema.model_validate(parsed)

        total_tokens = 0
        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            total_tokens = int(getattr(usage, "total_token_count", 0) or 0)

        logger.info(
            "Gemini usage: model=%s schema=%s tokens=%d",
            self.model,
            schema.__name__,
            total_tokens,
        )
        return parsed, total_tokens


_client: Optional[object] = None


def get_ai_client():
    """Return the configured client, falling back to deterministic mocks."""
    global _client
    if _client is None:
        if DEMO_MODE or AI_MOCK_MODE or not GEMINI_API_KEY:
            logger.info(
                "AI mock mode enabled (DEMO_MODE, AI_MOCK_MODE, or missing GEMINI_API_KEY)"
            )
            _client = MockGeminiClient()
        else:
            _client = GeminiClient()
    return _client


def set_ai_client(client) -> None:
    """Override the client (tests and demos)."""
    global _client
    _client = client
