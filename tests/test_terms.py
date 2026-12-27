"""Whole-term skill matching: what counts as "this skill is in the CV"."""

import pytest

from app.ai.schemas import ParsedCV
from app.ai.slop import lint_email
from app.ai.terms import TermIndex, different_languages, term_pattern


@pytest.mark.parametrize("cv_text,term", [
    ("JavaScript", "javascript"),
    ("React.js", "React"),
    ("React", "ReactJS"),
    ("NextJS", "Next.js"),
    ("next js", "Next.js"),
    ("Postgres", "PostgreSQL"),
    ("K8s", "Kubernetes"),
    ("RESTful APIs", "REST API"),
    ("Built a REST API for a library", "REST APIs"),
    ("MySQL", "SQL"),
    ("PostgreSQL", "SQL"),
    ("ASP.NET Core", ".NET"),
    ("C++", "C++"),
    ("C#", "C#"),
    ("c# developer", "C#"),
    ("CI/CD pipelines", "CI/CD"),
    ("scikit learn", "scikit-learn"),
    ("front-end", "Frontend"),
    ("Golang", "Go"),
    ("Python, Go, Rust", "Go"),
    ("microservice", "Microservices"),
])
def test_same_skill_written_differently_is_found(cv_text, term):
    assert term in TermIndex([cv_text])


@pytest.mark.parametrize("cv_text,term", [
    ("JavaScript", "Java"),
    ("Django", "Go"),
    ("Helped local shops go online", "Go"),
    ("C++", "C"),
    ("C#", "C"),
    ("MySQL", "PostgreSQL"),
    ("Docker", "Kubernetes"),
    ("Internet safety", ".NET"),
    ("Took a swift decision", "Swift"),
    ("Trained the rest of the team", "REST API"),
    ("Studied rail transport", "Rails"),
    ("", "Python"),
    ("Python", ""),
])
def test_a_different_skill_is_not_found(cv_text, term):
    assert term not in TermIndex([cv_text])


def test_entries_are_not_joined_together():
    assert "JavaScript" not in TermIndex(["Java", "Script"])
    assert "JavaScript" not in TermIndex(["Java, Script"])


def test_a_lowercase_skill_entry_still_counts():
    # "go" alone in a skills list is the language, not the verb.
    assert "Go" in TermIndex(["python", "go"])


@pytest.mark.parametrize("term,text,found", [
    ("Kubernetes", "I run Kubernetes daily", "Kubernetes"),
    ("Kubernetes", "I run k8s daily", "k8s"),
    ("Java", "I write JavaScript", None),
    ("Go", "I go to work", None),
    ("Next.js", "I use NextJS here", "NextJS"),
    ("REST API", "I built REST APIs", "REST APIs"),
    ("C", "I write C++ and C#", None),
    ("C++", "I write C++.", "C++"),
])
def test_term_pattern_finds_the_term_in_prose(term, text, found):
    match = term_pattern(term).search(text)
    assert (match.group(0) if match else None) == found


@pytest.mark.parametrize("a,b,different", [
    ("Java", "Python", True), ("Golang", "Python", True), ("Java", "JavaScript", True),
    ("TypeScript", "JS", False), ("Java", "C#", False), ("C", "C++", False),
    ("Node.js", "FastAPI", False), ("Kubernetes", "Docker", False), ("Spring Boot", "Python", False),
])
def test_only_related_languages_are_close(a, b, different):
    assert different_languages(a, b) is different


def test_checker_no_longer_accepts_java_because_of_javascript():
    cv = ParsedCV(full_name="Sam", skills=["JavaScript", "Django", "MySQL"])
    body = "Dear {company} team,\n\nI built three services in Java and Go, with SQL and JavaScript."
    flagged = [i.excerpt for i in lint_email("Role, Sam", body, cv).issues if i.code == "ungrounded_skill"]
    assert flagged == ["Java", "Go"]
