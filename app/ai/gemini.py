"""Gemini client wrapper with a deterministic offline/demo implementation."""

import logging
import re
from typing import Optional, Tuple, Type

from pydantic import BaseModel

from app.ai.schemas import DraftedEmail, ParsedCV
from app.config import AI_MOCK_MODE, DEMO_MODE, GEMINI_API_KEY, GEMINI_MODEL

logger = logging.getLogger(__name__)


def _extract_prompt_field(prompt: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}:\s*(.*)$", prompt, re.MULTILINE)
    return match.group(1).strip() if match else ""


# Skills commonly seen in the curated company directory. The mock only reports
# ones that actually appear in the CV text, so it stays grounded.
_KNOWN_SKILLS = [
    "Python", "JavaScript", "TypeScript", "React", "Node.js", "Express",
    "SQL", "PostgreSQL", "MySQL", "MongoDB", "Docker", "Kubernetes", "AWS",
    "Git", "Java", "Spring Boot", "Flutter", "Dart", "Django", "FastAPI",
    "Flask", "Machine Learning", "TensorFlow", "PyTorch", "C++", "C#", "Go",
    "PHP", "Laravel", "Figma", "HTML", "CSS", "Tailwind", "Redis",
]


class MockGeminiClient:
    """Deterministic stand-in used when no API key is configured."""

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
        if schema is DraftedEmail:
            return self._draft_email(prompt), tokens
        raise ValueError(f"Unsupported schema for mock client: {schema!r}")

    @staticmethod
    def _parse_cv(prompt: str) -> ParsedCV:
        text = prompt.split("CV TEXT:", 1)[-1].strip()
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        lowered = text.lower()

        name = lines[0][:80] if lines else "Demo Candidate"
        skills = [skill for skill in _KNOWN_SKILLS if skill.lower() in lowered]
        if not skills:
            skills = ["Communication", "Problem Solving", "Teamwork"]

        roles = [
            line
            for line in lines
            if any(
                word in line.lower()
                for word in ("engineer", "developer", "analyst", "designer")
            )
        ][:3] or ["Software Engineer"]

        projects = [
            line
            for line in lines
            if "project" in line.lower() or "built" in line.lower()
        ][:3] or ["Portfolio project (see attached CV)"]

        education = [
            line
            for line in lines
            if any(
                word in line.lower()
                for word in ("university", "bsc", "b.sc", "degree", "college")
            )
        ][:3]

        links = re.findall(r"https?://\S+", text)[:5]

        return ParsedCV(
            full_name=name,
            target_roles=roles,
            skills=skills[:8],
            projects=projects,
            education=education,
            links=links,
        )

    @staticmethod
    def _draft_email(prompt: str) -> DraftedEmail:
        name = _extract_prompt_field(prompt, "Candidate") or "Applicant"
        company = _extract_prompt_field(prompt, "Company") or "your company"
        role = _extract_prompt_field(prompt, "Target roles").split(",")[0].strip()
        role = role or "software engineering"
        skills = [
            s.strip()
            for s in _extract_prompt_field(prompt, "Matched skills").split(",")
            if s.strip()
        ]
        project = _extract_prompt_field(prompt, "Relevant project")

        skill_text = ", ".join(skills) if skills else "software development"
        project_text = f" I recently built {project}." if project else ""

        return DraftedEmail(
            subject=f"{role} — {name}",
            body=(
                f"Dear Hiring Team at {company},\n\n"
                f"I am applying for {role} at {company}. My work with "
                f"{skill_text} and hands-on delivery experience would let me "
                f"contribute from the first sprint.{project_text}\n\n"
                f"My CV is attached with the full details.\n\n"
                f"Best regards,\n{name}"
            ),
            matched_skills=skills[:3],
        )


class GeminiClient:
    """Thin wrapper around the synchronous ``google-genai`` SDK."""

    is_mock = False

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        from google import genai

        key = api_key or GEMINI_API_KEY
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        self._client = genai.Client(api_key=key)
        self.model = model or GEMINI_MODEL

    def generate(
        self,
        prompt: str,
        schema: Type[BaseModel],
        system_instruction: Optional[str] = None,
    ) -> Tuple[BaseModel, int]:
        from google.genai import types

        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                system_instruction=system_instruction,
                temperature=0.2,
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
