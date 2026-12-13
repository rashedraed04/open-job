"""Pydantic v2 schemas for the AI CV pipeline."""

from typing import List, Literal

from pydantic import BaseModel, Field, field_validator

Tone = Literal["concise", "warm", "formal"]
Goal = Literal["internship", "junior"]


def _clean_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    cleaned = []
    seen = set()
    for item in value:
        text = str(item).strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
    return cleaned


class ParsedCV(BaseModel):
    """Structured representation of a candidate CV.

    Every field is something the user can see and correct in the UI before an
    email is written, so the model's extraction is never trusted blindly.
    """

    full_name: str = ""
    email: str = ""
    phone: str = ""
    # Plain string in the schema: Gemini rejects an empty string inside an enum,
    # so the allowed values are enforced by the validator below instead.
    level: str = Field(default="", description='One of "student", "graduate", "experienced", or "" if unclear.')
    target_roles: List[str] = Field(default_factory=list)
    skills: List[str] = Field(default_factory=list)
    projects: List[str] = Field(default_factory=list)
    education: List[str] = Field(default_factory=list)
    links: List[str] = Field(default_factory=list)

    @field_validator(
        "target_roles", "skills", "projects", "education", "links", mode="before"
    )
    @classmethod
    def _normalise_lists(cls, value):
        return _clean_list(value)

    @field_validator("full_name", "email", "phone", mode="before")
    @classmethod
    def _normalise_text(cls, value):
        return str(value or "").strip()

    @field_validator("level", mode="before")
    @classmethod
    def _normalise_level(cls, value):
        value = str(value or "").strip().lower()
        return value if value in ("student", "graduate", "experienced") else ""


class DraftedEmail(BaseModel):
    """Strict JSON shape returned by the drafting model.

    ``body`` is only the middle of the email. The greeting, sign-off and
    signature are composed in code so they can never drift into filler or
    contain invented contact details.
    """

    subject: str = ""
    body: str = ""
    skills_mentioned: List[str] = Field(default_factory=list)
    project_mentioned: str = ""

    @field_validator("skills_mentioned", mode="before")
    @classmethod
    def _normalise_skills(cls, value):
        return _clean_list(value)

    @field_validator("subject", "body", "project_mentioned", mode="before")
    @classmethod
    def _normalise_text(cls, value):
        return str(value or "")
