"""Anti-slop checker: code-enforced quality rules for application emails.

Every rule here is deterministic Python, not a prompt. The same checker runs in
three places:

1. on each AI draft, where any ``error`` triggers one rewrite with the exact
   findings fed back, then a deterministic fallback;
2. live in the editor while the user types (``POST /api/email/lint``);
3. at send time, where ``block`` findings (template leftovers, an empty or
   absurdly long email) refuse the campaign.

Each finding carries the character span it refers to so the UI can highlight
the phrase in place.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Literal, Optional, Sequence, Tuple

from app.ai.schemas import ParsedCV
from app.ai.terms import CASE_SENSITIVE, TermIndex, term_pattern

Severity = Literal["block", "error", "warn"]
Field = Literal["subject", "body"]

PLACEHOLDER = "{company}"

# Whole email, greeting and signature included.
MAX_WORDS = 170
HARD_MAX_WORDS = 300
MIN_WORDS = 45
MAX_SUBJECT_CHARS = 78
MAX_SENTENCE_WORDS = 35
MAX_LINKS = 3

_SEVERITY_COST = {"block": 35, "error": 15, "warn": 5}

# ── Phrase lists ─────────────────────────────────────────────────────────────

# Openings a recruiter has read ten thousand times. Checked on the first
# sentence after the greeting.
GENERIC_OPENINGS: Tuple[str, ...] = (
    "i hope this email finds you well",
    "i hope this message finds you well",
    "i hope this finds you well",
    "i hope you are doing well",
    "i hope you're doing well",
    "i hope you are having",
    "i am writing to express",
    "i'm writing to express",
    "i am writing to apply",
    "i'm writing to apply",
    "i am writing to inquire",
    "i am reaching out to",
    "i'm reaching out to",
    "i am excited to apply",
    "i'm excited to apply",
    "my name is",
    "allow me to introduce myself",
    "i came across your",
    "as a passionate",
)

# Filler that says nothing a reader can verify. Hard errors for AI output.
FILLER_PHRASES: Tuple[str, ...] = (
    "to whom it may concern",
    "i hope this email finds you well",
    "i hope this finds you well",
    "passionate about",
    "passionate and",
    "highly motivated",
    "motivated individual",
    "drive innovation",
    "driving innovation",
    "exciting opportunity",
    "i am thrilled",
    "i'm thrilled",
    "i am excited to",
    "i'm excited to",
    "would be a great fit",
    "would be a perfect fit",
    "perfect fit",
    "great fit for your",
    "valuable asset",
    "great asset",
    "dynamic team",
    "fast-paced environment",
    "hit the ground running",
    "think outside the box",
    "team player",
    "go-getter",
    "results-driven",
    "detail-oriented",
    "hard-working",
    "hardworking",
    "self-motivated",
    "eager to learn and grow",
    "unique opportunity",
    "esteemed company",
    "esteemed organization",
    "esteemed organisation",
    "renowned company",
    "make a meaningful impact",
    "make a significant impact",
    "proven track record",
    "strong work ethic",
    "excellent communication skills",
    "wealth of experience",
    "from the first sprint",
    "contribute to your team's success",
    "contribute to the success of",
)

# Single words that mark text as machine-written. Warnings: some are
# legitimate in context (a project literally called "Journey"), so the user
# decides, but the AI is told to avoid all of them.
AI_VOCABULARY: Tuple[str, ...] = (
    "delve", "delving", "leverage", "leveraging", "utilize", "utilise",
    "utilizing", "synergy", "synergies", "tapestry", "testament", "realm",
    "embark", "journey", "seamless", "seamlessly", "cutting-edge",
    "innovative", "dynamic", "vibrant", "foster", "fostering", "spearhead",
    "spearheaded", "honed", "adept", "elevate", "unlock", "ever-evolving",
    "landscape", "pivotal", "paramount", "meticulous", "meticulously",
    "showcase", "showcasing", "thrive", "harness", "empower", "holistic",
    "plethora", "myriad", "invaluable", "truly", "incredibly", "deeply",
)

CLOSING_CLICHES: Tuple[str, ...] = (
    "thank you for your time and consideration",
    "thank you for considering my application",
    "i look forward to hearing from you",
    "please do not hesitate to contact me",
    "please don't hesitate to",
    "feel free to reach out",
    "at your earliest convenience",
)

HEDGES: Tuple[str, ...] = (
    "i believe",
    "i feel that",
    "i think that",
    "i am confident that",
    "i'm confident that",
    "i would love to",
    "i would be honored",
    "i'd be honored",
)

# Technologies the checker can recognise. Any of these in the email must also
# appear somewhere in the parsed CV, otherwise it is an invented claim.
# Entries in CASE_SENSITIVE are only matched in their exact casing.
TECH_VOCABULARY: Tuple[str, ...] = (
    "Python", "JavaScript", "TypeScript", "React", "React Native", "Angular",
    "Vue", "Next.js", "Node.js", "Express", "Django", "Flask", "FastAPI",
    "Spring Boot", "Spring", "Java", "Kotlin", "Swift", "Flutter", "Dart",
    "C++", "C#", ".NET", "Go", "Golang", "Rust", "PHP", "Laravel", "Ruby",
    "Rails", "SQL", "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis",
    "Firebase", "Supabase", "Docker", "Kubernetes", "AWS", "Azure", "GCP",
    "Terraform", "Linux", "GraphQL", "TensorFlow", "PyTorch", "scikit-learn",
    "Pandas", "NumPy", "Machine Learning", "Deep Learning", "NLP",
    "Computer Vision", "Figma", "Tailwind", "HTML", "CSS", "Android", "iOS",
    "Unity", "Power BI", "Tableau", "Jira", "CI/CD", "GitHub Actions",
    "Selenium", "Cypress", "Jest", "pytest", "Kafka", "RabbitMQ", "Elasticsearch",
)

_MONTHS = frozenset(
    "January February March April May June July August September October November December "
    "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec Present Now Summer Winter Spring Autumn Fall".split()
)

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+#.\-/]*")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_GREETING = re.compile(
    r"^\s*(dear|hello|hi|hey|good (morning|afternoon|evening)|greetings|to whom)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"(https?://\S+|www\.\S+|\b[a-z0-9-]+\.(?:com|io|dev|me|org|net)/\S*)", re.IGNORECASE)
_LEFTOVER_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"\{\{[^}]*\}\}"), "Double-brace template token"),
    (re.compile(r"\{(?!company\})[^{}\n]{1,40}\}"), "Unknown placeholder"),
    (
        re.compile(
            r"\[[^\]\n]{0,40}\b(name|company|position|role|title|date|insert|your|phone|email|link)\b[^\]\n]{0,40}\]",
            re.IGNORECASE,
        ),
        "Bracketed template slot",
    ),
    (re.compile(r"<\s*(your|company|name|insert)[^>\n]{0,40}>", re.IGNORECASE), "Angle-bracket template slot"),
    (re.compile(r"\blorem ipsum\b", re.IGNORECASE), "Placeholder text"),
    (re.compile(r"\bX{3,}\b"), "Placeholder text"),
)


@dataclass(frozen=True)
class JobRules:
    """Extra rules for an email written for one specific job.

    ``missing`` holds what the job asks for and the CV doesn't have. The email
    can't name any of it, except inside the job title or company name.
    """

    company: str = ""
    title: str = ""
    missing: Tuple[str, ...] = ()


# ── Report types ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Issue:
    code: str
    group: str
    severity: Severity
    message: str
    field: Field = "body"
    start: int = -1
    end: int = -1
    excerpt: str = ""


@dataclass
class Check:
    group: str
    label: str
    status: Literal["pass", "warn", "fail"]


@dataclass
class LintReport:
    score: int
    words: int
    word_limit: int
    issues: List[Issue] = field(default_factory=list)
    checks: List[Check] = field(default_factory=list)

    @property
    def blocking(self) -> List[Issue]:
        return [i for i in self.issues if i.severity == "block"]

    @property
    def errors(self) -> List[Issue]:
        return [i for i in self.issues if i.severity in ("block", "error")]

    @property
    def acceptable_for_ai(self) -> bool:
        """An AI draft must have no blocks and no errors to reach the user."""
        return not self.errors

    def to_dict(self) -> Dict:
        return {
            "score": self.score,
            "words": self.words,
            "word_limit": self.word_limit,
            "issues": [asdict(i) for i in self.issues],
            "checks": [asdict(c) for c in self.checks],
        }


_GROUP_LABELS = (
    ("clean", "No template leftovers"),
    ("length", "Length"),
    ("opening", "Specific first sentence"),
    ("filler", "No filler phrases"),
    ("grounded", "Every technology is in your CV"),
    ("personal", "Company name filled in"),
    ("style", "Plain, readable style"),
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def count_words(text: str) -> int:
    return len(_WORD.findall(text or ""))


def _phrase_regex(phrase: str) -> re.Pattern:
    escaped = re.escape(phrase).replace(r"\ ", r"\s+")
    # Treat straight and curly apostrophes alike.
    escaped = escaped.replace("'", "['’]")
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)


_FILLER_RE = [(p, _phrase_regex(p)) for p in FILLER_PHRASES]
_VOCAB_RE = [(p, _phrase_regex(p)) for p in AI_VOCABULARY]
_CLOSING_RE = [(p, _phrase_regex(p)) for p in CLOSING_CLICHES]
_HEDGE_RE = [(p, _phrase_regex(p)) for p in HEDGES]


def _tech_regex(term: str) -> re.Pattern:
    flags = 0 if term in CASE_SENSITIVE else re.IGNORECASE
    return re.compile(rf"(?<![A-Za-z0-9.]){re.escape(term)}(?![A-Za-z0-9+#])", flags)


_TECH_RE = [(t, _tech_regex(t)) for t in TECH_VOCABULARY]


def cv_terms(parsed: ParsedCV) -> TermIndex:
    """Everything the email is allowed to claim, searchable by whole term."""
    return TermIndex([parsed.full_name, *parsed.target_roles, *parsed.skills,
                      *parsed.projects, *parsed.experience, *parsed.education])


def unknown_tech(text: str, parsed: ParsedCV) -> List[str]:
    """Technologies named in *text* that the CV doesn't have."""
    known = cv_terms(parsed)
    return [term for term, regex in _TECH_RE if regex.search(text) and term not in known]


_PROPER_NOUN = re.compile(r"\b[A-Z][A-Za-z0-9]{2,}\b")


def _entry_names(entry: str, elsewhere: str) -> List[str]:
    """Names that identify one CV entry: "CampusRide", or the employer.

    The first word is skipped (it is a verb or a job title), as is anything
    another entry also says, and any technology.
    """
    first = re.match(r"\W*\w+", entry)
    names = _PROPER_NOUN.findall(entry, first.end() if first else 0)
    return [n for n in dict.fromkeys(names)
            if not re.search(rf"\b{re.escape(n)}\b", elsewhere)
            and not any(regex.fullmatch(n) for _, regex in _TECH_RE)
            and n not in _MONTHS]


def _misplaced_tech(body: str, parsed: ParsedCV) -> Iterable[Tuple[re.Match, int, str]]:
    """Technologies credited to a project or employer whose CV line lacks them.

    Only looks at a clause that names exactly one entry, so listing other skills
    in the next sentence is fine. Yields (match, offset, entry name).
    """
    entries = [*parsed.projects, *parsed.experience]
    named = []
    for i, entry in enumerate(entries):
        others = "\n".join([*entries[:i], *entries[i + 1:], *parsed.education, parsed.full_name])
        named.append((_entry_names(entry, others), TermIndex([entry])))
    for sentence, offset in _sentences(body):
        hits = [(names, index) for names, index in named
                if any(re.search(rf"\b{re.escape(n)}\b", sentence) for n in names)]
        if len(hits) != 1:
            continue
        names, index = hits[0]
        name = next(n for n in names if re.search(rf"\b{re.escape(n)}\b", sentence))
        for term, regex in _TECH_RE:
            if term not in index:
                for m in regex.finditer(sentence):
                    yield m, offset, name


def _name_spans(text: str, names: Iterable[str]) -> List[Tuple[int, int]]:
    """Where *text* repeats one of *names* exactly, ignoring case."""
    return [m.span() for name in names if name
            for m in re.finditer(re.escape(name), text, re.IGNORECASE)]


def _overlaps(start: int, end: int, spans: Iterable[Tuple[int, int]]) -> bool:
    return any(s < end and start < e for s, e in spans)


def _body_start(body: str) -> int:
    """Offset of the first line after the greeting, if there is one."""
    first_line_end = body.find("\n")
    first_line = body if first_line_end == -1 else body[:first_line_end]
    if _GREETING.match(first_line):
        return len(body) if first_line_end == -1 else first_line_end + 1
    return 0


def _sentences(text: str, offset: int = 0) -> Iterable[Tuple[str, int]]:
    pos = 0
    for part in _SENTENCE_SPLIT.split(text):
        idx = text.find(part, pos)
        if part.strip():
            yield part, offset + idx
        pos = idx + len(part)


def _add_matches(
    issues: List[Issue],
    patterns: Sequence[Tuple[str, re.Pattern]],
    text: str,
    field_name: Field,
    code: str,
    group: str,
    severity: Severity,
    message_for,
    seen: set,
) -> None:
    for phrase, regex in patterns:
        for m in regex.finditer(text):
            key = (field_name, m.start(), m.end())
            if any(s[0] == field_name and s[1] < m.end() and m.start() < s[2] for s in seen):
                continue
            seen.add(key)
            issues.append(Issue(
                code=code, group=group, severity=severity,
                message=message_for(m.group(0)), field=field_name,
                start=m.start(), end=m.end(), excerpt=m.group(0),
            ))


# ── Public API ───────────────────────────────────────────────────────────────

def lint_email(
    subject: str,
    body: str,
    parsed: Optional[ParsedCV] = None,
    skills_mentioned: Sequence[str] = (),
    job: Optional[JobRules] = None,
) -> LintReport:
    """Check one email. *job* turns on the rules for a job-specific email."""
    subject = subject or ""
    body = body or ""
    issues: List[Issue] = []
    seen: set = set()
    words = count_words(body)

    # ── Blocking: things that must never reach an inbox ──
    if not subject.strip():
        issues.append(Issue("subject_empty", "clean", "block", "Add a subject line.", "subject"))
    if not body.strip():
        issues.append(Issue("body_empty", "clean", "block", "The email is empty."))
    for field_name, text in (("subject", subject), ("body", body)):
        for regex, label in _LEFTOVER_PATTERNS:
            for m in regex.finditer(text):
                issues.append(Issue(
                    "template_leftover", "clean", "block",
                    f"{label} “{m.group(0)}” would be sent as-is. Replace it with real text"
                    + ("." if job else f" (only {PLACEHOLDER} is filled in automatically)."),
                    field_name, m.start(), m.end(), m.group(0),
                ))
        for m in re.finditer(re.escape(PLACEHOLDER), text) if job else ():
            issues.append(Issue(
                "template_leftover", "clean", "block",
                f"{PLACEHOLDER} isn’t filled in for a single job. Write the company’s name.",
                field_name, m.start(), m.end(), m.group(0),
            ))

    # ── Length ──
    if words > HARD_MAX_WORDS:
        issues.append(Issue("too_long", "length", "block",
                            f"{words} words is far too long for a cold email. Keep it under {MAX_WORDS}."))
    elif words > MAX_WORDS:
        issues.append(Issue("too_long", "length", "error",
                            f"{words} words. Recruiters skim; cut to under {MAX_WORDS}."))
    elif body.strip() and words < MIN_WORDS:
        issues.append(Issue("too_short", "length", "warn",
                            f"Only {words} words. Add one concrete project or result from your CV."))

    # ── Opening ──
    start = _body_start(body)
    first = next(iter(_sentences(body[start:], start)), None)
    if first is not None:
        sentence, offset = first
        lowered = re.sub(r"\s+", " ", sentence.lower().replace("’", "'"))
        for phrase in GENERIC_OPENINGS:
            idx = lowered.find(phrase)
            if idx != -1:
                end = offset + len(sentence.rstrip())
                seen.add(("body", offset, end))
                issues.append(Issue(
                    "generic_opening", "opening", "error",
                    "This opening is the most common line in cold emails. Start with what you have built or studied.",
                    "body", offset, end, sentence.strip(),
                ))
                break

    # ── Filler, AI vocabulary, clichés ──
    for field_name, text in (("subject", subject), ("body", body)):
        _add_matches(issues, _FILLER_RE, text, field_name, "filler", "filler", "error",
                     lambda s: f"“{s}” is filler a recruiter can’t check. Replace it with something you did.",
                     seen)
        _add_matches(issues, _VOCAB_RE, text, field_name, "ai_vocabulary", "filler", "warn",
                     lambda s: f"“{s}” is a word people associate with AI-written text. Use a plainer word.",
                     seen)
    _add_matches(issues, _CLOSING_RE, body, "body", "closing_cliche", "filler", "warn",
                 lambda s: f"“{s}” is a stock closing. Your CV is attached; a short thanks is enough.",
                 seen)
    _add_matches(issues, _HEDGE_RE, body, "body", "hedge", "style", "warn",
                 lambda s: f"“{s}” weakens the sentence. State the fact directly.",
                 seen)

    # ── Grounding: every technology must exist in the CV ──
    # In a job email, neither may anything the job wants and the CV lacks.
    if parsed is not None:
        known = cv_terms(parsed)
        ungrounded = [regex for term, regex in _TECH_RE if term not in known]
        ungrounded += [term_pattern(term) for term in (job.missing if job else ())]
        for field_name, text in (("subject", subject), ("body", body)):
            # Naming the job itself is not a claim to have the skill in its title.
            skip = _name_spans(text, (job.title, job.company)) if job else []
            for regex in ungrounded:
                for m in regex.finditer(text):
                    if _overlaps(m.start(), m.end(), skip):
                        continue
                    skip.append(m.span())
                    issues.append(Issue(
                        "ungrounded_skill", "grounded", "error",
                        f"{m.group(0)} isn’t in your CV. Only mention technologies you listed.",
                        field_name, m.start(), m.end(), m.group(0),
                    ))
            if job is not None and field_name == "body":
                for m, offset, name in _misplaced_tech(text, parsed):
                    start_at, end_at = offset + m.start(), offset + m.end()
                    if _overlaps(start_at, end_at, skip):
                        continue
                    skip.append((start_at, end_at))
                    issues.append(Issue(
                        "misplaced_skill", "grounded", "error",
                        f"Your CV doesn’t say you used {m.group(0)} for {name}. "
                        "Move it to its own sentence, or add it to that entry.",
                        field_name, start_at, end_at, m.group(0),
                    ))
        allowed = {s.strip().lower() for s in parsed.skills}
        for skill in skills_mentioned:
            if skill.strip().lower() not in allowed and skill not in known:
                issues.append(Issue(
                    "invented_skill", "grounded", "error",
                    f"Invented skill {skill!r}: it does not exist in the parsed CV.",
                ))

    # ── Personalisation ──
    if job is not None:
        names = [n for n in (job.company, job.title) if n]
        if body.strip() and names and not _name_spans(f"{subject}\n{body}", names):
            issues.append(Issue(
                "not_personalised", "personal", "warn",
                f"Mention {' or '.join(names)} so it’s clear which job this is for.",
            ))
    elif body.strip() and PLACEHOLDER not in body and PLACEHOLDER not in subject:
        issues.append(Issue(
            "not_personalised", "personal", "warn",
            f"Add {PLACEHOLDER} somewhere so each company sees its own name.",
        ))

    # ── Style ──
    for m in re.finditer(r"!", body):
        issues.append(Issue("exclamation", "style", "warn",
                            "Exclamation marks read as over-eager in a first email.",
                            "body", m.start(), m.end(), "!"))
        break
    dashes = [m for m in re.finditer("—", body)]
    if len(dashes) > 1:
        issues.append(Issue("em_dash", "style", "warn",
                            f"{len(dashes)} em dashes. Heavy em-dash use is a common tell of AI writing; use commas or full stops.",
                            "body", dashes[1].start(), dashes[1].end(), "—"))
    body_sentences = list(_sentences(body[start:], start))
    prose = [(s, o) for s, o in body_sentences if count_words(s) >= 4]
    if len(prose) >= 5:
        i_starts = [s for s, _ in prose if re.match(r"\s*(i|i'm|i’m|i've|my)\b", s, re.IGNORECASE)]
        if len(i_starts) / len(prose) > 0.6:
            issues.append(Issue("i_heavy", "style", "warn",
                                f"{len(i_starts)} of {len(prose)} sentences start with “I” or “My”. Lead some with the work instead."))
    for sentence, offset in body_sentences:
        n = count_words(sentence)
        if n > MAX_SENTENCE_WORDS:
            issues.append(Issue("long_sentence", "style", "warn",
                                f"A {n}-word sentence. Split it in two.",
                                "body", offset, offset + len(sentence.rstrip()), sentence.strip()[:60] + "…"))
    links = _URL.findall(body)
    if len(links) > MAX_LINKS:
        issues.append(Issue("too_many_links", "style", "warn",
                            f"{len(links)} links. More than {MAX_LINKS} can trip spam filters."))
    if len(subject) > MAX_SUBJECT_CHARS:
        issues.append(Issue("subject_long", "style", "warn",
                            f"Subject is {len(subject)} characters; inboxes cut it off around {MAX_SUBJECT_CHARS}.",
                            "subject"))
    letters = re.sub(r"[^A-Za-z]", "", subject)
    if len(letters) >= 8 and letters.isupper():
        issues.append(Issue("subject_shouting", "style", "warn", "The subject is in capitals.", "subject"))

    issues.sort(key=lambda i: (("block", "error", "warn").index(i.severity), i.field != "subject", i.start))

    score = 100 - sum(_SEVERITY_COST[i.severity] for i in issues)
    checks = []
    for group, label in _GROUP_LABELS:
        group_issues = [i for i in issues if i.group == group]
        if any(i.severity in ("block", "error") for i in group_issues):
            status = "fail"
        elif group_issues:
            status = "warn"
        else:
            status = "pass"
        if group == "length":
            label = f"{words} / {MAX_WORDS} words"
        elif group == "personal" and job is not None:
            label = "Names this job"
        checks.append(Check(group, label, status))

    return LintReport(
        score=max(0, min(100, score)),
        words=words,
        word_limit=MAX_WORDS,
        issues=issues,
        checks=checks,
    )


def feedback_for_model(report: LintReport) -> str:
    """Turn a report into a bullet list the model can act on in a retry."""
    lines = []
    for issue in report.issues:
        if issue.severity == "warn" and issue.code not in ("ai_vocabulary", "closing_cliche", "em_dash", "exclamation"):
            continue
        lines.append(f"- {issue.message}")
    return "\n".join(lines)
