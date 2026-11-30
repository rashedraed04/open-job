"""Unit tests for the two-stage AI CV → email pipeline.

These tests mock the Gemini client entirely: no network calls and no API key
required. They cover the three guarantees requested in the spec:
(a) hash caching prevents duplicate LLM calls,
(b) invented skills are rejected, and
(c) the 150-word body limit is enforced.
"""

import pytest

from app.ai.gemini import MockGeminiClient
from app.ai.pipeline import (
    PARSE_CACHE,
    draft_email,
    match_skills,
    parse_cv_bytes,
    validate_draft,
)
from app.ai.schemas import DraftedEmail, ParsedCV
from app.companies import Company

# ── Helpers ─────────────────────────────────────────────────────────────────

class FakeGeminiClient:
    """Deterministic stand-in for the real Gemini SDK client."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def generate(self, prompt, schema, system_instruction=None):
        self.calls.append(
            {"prompt": prompt, "schema": schema, "system": system_instruction}
        )
        if not self.responses:
            raise AssertionError("Gemini was called more times than expected")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            return item
        return item, 17


def make_pdf(*lines: str) -> bytes:
    """Build a small text-based PDF with PyMuPDF."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 18
    data = doc.tobytes()
    doc.close()
    return data


def sample_cv() -> ParsedCV:
    return ParsedCV(
        full_name="Sam Applicant",
        target_roles=["Backend Engineer"],
        skills=["Python", "React", "PostgreSQL"],
        projects=["Built a Flask API for a campus library"],
        education=["BSc Computer Science"],
        links=["https://github.com/sam"],
    )


def sample_company() -> Company:
    return Company(
        id=1,
        name="Northstar Labs",
        email="hello@northstarlabs.example",
        tech_stack=("React", "Python"),
    )


@pytest.fixture(autouse=True)
def _clear_cache():
    PARSE_CACHE.clear()
    yield
    PARSE_CACHE.clear()


# ── (a) Hash caching ────────────────────────────────────────────────────────

def test_parse_cache_prevents_duplicate_gemini_calls():
    parsed = sample_cv()
    fake = FakeGeminiClient([(parsed, 17)])
    pdf = make_pdf(
        "Sam Applicant",
        "Backend Engineer with Python, React and PostgreSQL experience.",
        "Built a Flask API for a campus library.",
    )

    first_parsed, first_hash, first_cached = parse_cv_bytes(pdf, client=fake)
    second_parsed, second_hash, second_cached = parse_cv_bytes(pdf, client=fake)

    assert first_hash == second_hash
    assert first_cached is False
    assert second_cached is True
    assert first_parsed == second_parsed == parsed
    assert len(fake.calls) == 1, "PDF hash cache must prevent a second LLM call"


def test_parse_cache_is_keyed_by_pdf_bytes():
    fake = FakeGeminiClient([(sample_cv(), 17), (sample_cv(), 17)])
    pdf_a = make_pdf("Candidate A", "Python developer with API experience.")
    pdf_b = make_pdf("Candidate B", "React developer with UI experience.")

    parse_cv_bytes(pdf_a, client=fake)
    parse_cv_bytes(pdf_b, client=fake)

    assert len(fake.calls) == 2


def test_scanned_empty_pdf_is_rejected():
    import pymupdf

    from app.ai.extraction import ScannedPDFError, extract_pdf_text

    doc = pymupdf.open()
    doc.new_page()  # no text at all
    data = doc.tobytes()
    doc.close()

    with pytest.raises(ScannedPDFError):
        extract_pdf_text(data)


# ── (b) Anti-hallucination validation ───────────────────────────────────────

def test_validator_catches_invented_skills():
    parsed = sample_cv()
    draft = DraftedEmail(
        subject="Backend engineer interested in Northstar Labs",
        body="I build APIs with Python and PostgreSQL.",
        matched_skills=["Python", "Kubernetes"],
    )

    errors = validate_draft(draft, parsed)

    assert any("Kubernetes" in error for error in errors)


def test_validator_accepts_skills_case_insensitively():
    parsed = sample_cv()
    draft = DraftedEmail(
        subject="Backend engineer interested in Northstar Labs",
        body="I build APIs with Python and PostgreSQL.",
        matched_skills=["python", "postgresql"],
    )

    assert validate_draft(draft, parsed) == []


def test_retry_with_feedback_recovers_from_hallucination():
    parsed = sample_cv()
    invented = DraftedEmail(
        subject="Hello",
        body="I can bring Kubernetes and Rust experience to your team.",
        matched_skills=["Kubernetes"],
    )
    corrected = DraftedEmail(
        subject="Python engineer for Northstar Labs",
        body="My Python work on a Flask API maps directly to your backend stack.",
        matched_skills=["Python"],
    )
    fake = FakeGeminiClient([(invented, 10), (corrected, 10)])

    result = draft_email(parsed, sample_company(), "", client=fake)

    assert len(fake.calls) == 2
    assert "rejected" in fake.calls[1]["prompt"].lower()
    assert result == corrected


def test_persistent_hallucination_falls_back_cleanly():
    parsed = sample_cv()
    bad_one = DraftedEmail(
        subject="Hello", body="I know Kubernetes.", matched_skills=["Kubernetes"]
    )
    bad_two = DraftedEmail(
        subject="Hello", body="I know Rust.", matched_skills=["Rust"]
    )
    fake = FakeGeminiClient([(bad_one, 10), (bad_two, 10)])

    result = draft_email(parsed, sample_company(), "", client=fake)

    assert len(fake.calls) == 2
    assert validate_draft(result, parsed) == []
    assert set(result.matched_skills).issubset(set(parsed.skills))
    assert len(result.body.split()) < 150


# ── (c) Word limit and generic openings ─────────────────────────────────────

def test_word_limit_rejects_150_words_or_more():
    parsed = sample_cv()
    body = "Dear team, " + " ".join(["word"] * 160)
    errors = validate_draft(
        DraftedEmail(subject="Backend role", body=body, matched_skills=["Python"]),
        parsed,
    )
    assert any("150" in error for error in errors)


def test_word_limit_accepts_short_body():
    parsed = sample_cv()
    body = " ".join(["word"] * 149)
    errors = validate_draft(
        DraftedEmail(subject="Backend role", body=body, matched_skills=["Python"]),
        parsed,
    )
    assert not any("150" in error for error in errors)


def test_generic_cliche_opening_is_rejected():
    parsed = sample_cv()
    errors = validate_draft(
        DraftedEmail(
            subject="Backend role",
            body="I hope this email finds you well. I am applying for the role.",
            matched_skills=["Python"],
        ),
        parsed,
    )
    assert any("opening" in error.lower() for error in errors)


# ── Skill matching / demo mode ──────────────────────────────────────────────

def test_match_skills_is_deterministic_and_capped():
    parsed = ParsedCV(
        skills=["Python", "React", "Go", "Docker"], target_roles=["Engineer"]
    )
    assert match_skills(parsed, ["react", "python", "docker"]) == [
        "Python",
        "React",
        "Docker",
    ]


def test_match_skills_falls_back_to_candidate_skills_without_tech_stack():
    parsed = sample_cv()
    assert match_skills(parsed, None) == parsed.skills[:3]


def test_mock_client_is_deterministic_without_api_key():
    client = MockGeminiClient()
    prompt = (
        "Candidate CV text:\nSam Applicant\nBackend Engineer\n"
        "Skills: Python, React, PostgreSQL\n"
    )
    first, _ = client.generate(prompt, ParsedCV)
    second, _ = client.generate(prompt, ParsedCV)
    assert first == second
    assert "Python" in first.skills
