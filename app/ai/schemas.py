"""Pydantic v2 schemas for the AI CV pipeline."""

from typing import List

from pydantic import BaseModel, Field, field_validator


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
    """Structured representation of a candidate CV."""

    full_name: str = ""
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

    @field_validator("full_name", mode="before")
    @classmethod
    def _normalise_name(cls, value):
        return str(value or "").strip()


class DraftedEmail(BaseModel):
    """Strict JSON shape returned by the drafting model."""

    subject: str = ""
    body: str = ""
    matched_skills: List[str] = Field(default_factory=list)

    @field_validator("matched_skills", mode="before")
    @classmethod
    def _normalise_skills(cls, value):
        return _clean_list(value)
