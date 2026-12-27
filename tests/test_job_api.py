"""The job path over HTTP: read a post, write its email, check edits to it."""

import logging

import pytest
from fastapi.testclient import TestClient

from app import main
from app.ai.schemas import DraftedEmail
from app.security import rate_limiter

POST = """Company: Petra Labs
Job title: Backend Developer
You will work with Python, PostgreSQL and Kubernetes on our booking software.
Requirements: Python, PostgreSQL, Kubernetes, React."""

PARSED = {
    "full_name": "Layla Haddad",
    "email": "layla@example.com",
    "level": "student",
    "skills": ["Python", "PostgreSQL", "Docker"],
    "projects": ["Built a booking API used by 400 students, with Python and PostgreSQL"],
    "education": ["BSc Computer Science, University of Jordan"],
}


@pytest.fixture
def client():
    rate_limiter._ai.clear()
    rate_limiter._lints.clear()
    with TestClient(main.app) as test_client:
        yield test_client
    rate_limiter._ai.clear()


def read(client, text=POST, consent=True, parsed=PARSED):
    return client.post("/api/job/read", json={"parsed": parsed, "job_text": text, "consent": consent})


def test_read_returns_the_job_and_the_match(client):
    res = read(client)
    assert res.status_code == 200
    data = res.json()
    assert (data["job"]["company"], data["job"]["title"]) == ("Petra Labs", "Backend Developer")
    assert {i["name"]: i["status"] for i in data["match"]["items"]} == {
        "Python": "in_cv", "PostgreSQL": "in_cv", "Kubernetes": "close", "React": "missing",
    }
    assert data["match"]["score"] == 63  # (2 + 2 + 1 + 0) of 8


def test_nothing_is_read_or_written_without_consent(client, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("data reached the AI without consent")

    monkeypatch.setattr(main, "read_job", refuse)
    monkeypatch.setattr(main, "write_job_email", refuse)
    assert read(client, consent=False).status_code == 400
    res = client.post("/api/ai/email", json={"parsed": PARSED, "job": {"title": "Backend Developer"}})
    assert res.status_code == 400


@pytest.mark.parametrize("text,reason", [
    ("https://www.linkedin.com/jobs/view/4012345678", "not the link"),
    ("short", "full job post"),
    ("word " * 4000, "too long"),
])
def test_unusable_posts_get_a_clear_reason_and_cost_nothing(client, text, reason):
    res = read(client, text=text)
    assert res.status_code == 422
    assert reason in res.json()["detail"]
    assert not any(rate_limiter._ai.values())


def test_text_that_is_not_a_job_is_explained(client):
    res = read(client, text="Rinse the lentils, chop two onions, then simmer everything slowly for forty minutes.")
    assert res.status_code == 422
    assert "doesn't look like a job post" in res.json()["detail"]


def test_an_ai_failure_does_not_leak_details(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret upstream message")

    monkeypatch.setattr(main, "read_job", boom)
    res = read(client)
    assert res.status_code == 502 and "secret" not in res.text


def test_reading_a_job_counts_toward_the_ai_limit(client, monkeypatch):
    monkeypatch.setattr("app.security.AI_REQUESTS_PER_HOUR", 2)
    assert read(client).status_code == 200
    job = {"title": "Backend Developer", "company": "Petra Labs"}
    assert client.post("/api/ai/email", json={"parsed": PARSED, "job": job, "consent": True}).status_code == 200
    assert read(client).status_code == 429


def test_the_whole_flow_writes_an_email_for_that_job(client):
    job = read(client).json()["job"]
    res = client.post("/api/ai/email", json={"parsed": PARSED, "job": job, "tone": "warm", "consent": True})
    assert res.status_code == 200
    data = res.json()
    assert data["body"].startswith("Hello Petra Labs team,")
    assert "{company}" not in data["body"] and "Kubernetes" not in data["body"]
    assert data["match"]["counts"] == {"in_cv": 2, "close": 1, "missing": 1}


def test_a_rewrite_rechecks_the_match_against_the_current_cv(client):
    job = read(client).json()["job"]
    updated = {**PARSED, "skills": [*PARSED["skills"], "React"]}
    data = client.post("/api/ai/email", json={"parsed": updated, "job": job, "consent": True}).json()
    assert {i["name"]: i["status"] for i in data["match"]["items"]}["React"] == "in_cv"


def test_a_tampered_job_cannot_make_the_email_claim_a_skill(client, monkeypatch):
    class Liar:
        def generate(self, prompt, schema, system_instruction=None):
            return DraftedEmail(subject="Rust developer", body="I write Rust and Kubernetes operators daily."), 1

    monkeypatch.setattr("app.ai.pipeline.get_ai_client", lambda: Liar())
    job = {"title": "Backend Developer", "company": "Petra Labs", "requirements": [
        {"name": "Rust", "kind": "tool", "closest": "Rust"},
        {"name": "Kubernetes", "kind": "qualification", "evidence": "Kubernetes"},
    ]}
    data = client.post("/api/ai/email", json={"parsed": PARSED, "job": job, "consent": True}).json()
    assert data["source"] == "fallback"
    assert "Rust" not in data["body"] and "Kubernetes" not in data["body"]
    assert {i["status"] for i in data["match"]["items"]} == {"missing"}


def test_live_checks_use_the_job(client):
    job = read(client).json()["job"]
    payload = {
        "subject": "Backend Developer, Layla",
        "body": "Dear Petra Labs team,\n\nI built a booking API with Python and I use Kubernetes.",
        "parsed": PARSED,
    }
    flagged = client.post("/api/email/lint", json={**payload, "job": job}).json()
    assert [i["excerpt"] for i in flagged["issues"] if i["code"] == "ungrounded_skill"] == ["Kubernetes"]
    assert any(c["label"] == "Names this job" for c in flagged["checks"])
    # The same email without a job is checked by the bulk rules.
    bulk = client.post("/api/email/lint", json=payload).json()
    assert any(i["code"] == "not_personalised" for i in bulk["issues"])


def test_the_bulk_email_response_is_unchanged(client):
    data = client.post("/api/ai/email", json={"parsed": PARSED, "consent": True}).json()
    assert set(data) == {"subject", "body", "tone", "goal", "source", "attempts", "facts", "lint"}
    assert "{company}" in data["body"] and data["goal"] == "internship"


def test_a_failed_draft_is_not_quoted_in_the_log(client, caplog, monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("Dear Petra Labs team, I am Layla")

    monkeypatch.setattr(main, "write_job_email", boom)
    res = client.post("/api/ai/email", json={"parsed": PARSED, "job": {"title": "Developer"}, "consent": True})
    assert res.status_code == 502
    assert "Layla" not in caplog.text + res.text and "ValueError" in caplog.text


def test_the_post_and_cv_are_never_logged(client, caplog):
    with caplog.at_level(logging.DEBUG):
        job = read(client).json()["job"]
        client.post("/api/ai/email", json={"parsed": PARSED, "job": job, "consent": True})
    for private in ("Petra Labs", "booking", "Layla", "Kubernetes"):
        assert private not in caplog.text, private
