"""Whole-term matching of skills, tolerant of spelling but not of lookalikes.

"Next.js", "NextJS" and "next js" are one skill. "Java" and "JavaScript" are
two, and so are "Go" and the end of "Django". The checker and the job matcher
both ask the same question here: is this skill really in the CV?
"""

import re
from typing import Dict, FrozenSet, Iterable, List, Set, Tuple

# Only matched in their exact casing: the lowercase form is an ordinary English
# word ("go", "swift", "express", "the rest of").
CASE_SENSITIVE: FrozenSet[str] = frozenset(
    {"Go", "Swift", "Express", "Spring", "Unity", "Rust", "Rails", "Dart", "REST"}
)

# Different names for the same thing.
_ALIAS_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("JavaScript", "JS"),
    ("TypeScript", "TS"),
    ("PostgreSQL", "Postgres"),
    ("MongoDB", "Mongo"),
    ("Kubernetes", "K8s"),
    ("Go", "Golang"),
    ("React", "React.js"),
    ("Vue", "Vue.js"),
    ("Angular", "Angular.js"),
    ("Express", "Express.js"),
    ("Node.js", "Node"),
    ("Tailwind", "Tailwind CSS"),
    ("REST API", "RESTful API", "REST"),
    (".NET", "dotnet", ".NET Core"),
    ("C#", "C Sharp"),
    ("AWS", "Amazon Web Services"),
    ("GCP", "Google Cloud", "Google Cloud Platform"),
    ("Azure", "Microsoft Azure"),
    ("scikit-learn", "sklearn"),
    ("HTML", "HTML5"),
    ("CSS", "CSS3"),
    ("Machine Learning", "ML"),
    ("Artificial Intelligence", "AI"),
    ("Natural Language Processing", "NLP"),
    ("Object-Oriented Programming", "OOP"),
)

# Skills that prove a more general one. One direction only.
_IMPLIED_BY: Dict[str, Tuple[str, ...]] = {
    "sql": ("MySQL", "PostgreSQL", "Postgres", "SQLite", "T-SQL", "PL/SQL", "MSSQL"),
}

# Knowing one language is only "close" to another in the same family.
_LANGUAGE_FAMILIES: Tuple[Tuple[str, ...], ...] = (
    ("JavaScript", "TypeScript"),
    ("Java", "Kotlin", "Scala", "C#"),
    ("C", "C++"),
    ("Python",), ("Go",), ("Rust",), ("PHP",), ("Ruby",), ("Swift",), ("Dart",), ("Perl",),
)

_TOKEN = re.compile(r"\.?[A-Za-z0-9][A-Za-z0-9+#]*")
_ENTRY_SPLIT = re.compile(r"[\n,;|•]+")
_MAX_WINDOW = 5


def _compact(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9+#]", "", value)


def _key(value: str) -> str:
    """Spelling-independent form, keeping the dot that makes .NET not "net"."""
    value = value.strip()
    return ("." if value.startswith(".") else "") + _compact(value).lower()


def _plural_forms(term: str) -> List[str]:
    if len(_compact(term)) < 3 or term in CASE_SENSITIVE:
        return [term]
    if re.search(r"[^s]s$", term) and len(term) > 4:
        return [term, term[:-1]]
    return [term, term + "s"]


_ALIASES: Dict[str, Tuple[str, ...]] = {
    _key(name): group for group in _ALIAS_GROUPS for name in group
}


def _variants(term: str) -> Tuple[str, ...]:
    """*term* plus its other names, each in singular and plural."""
    term = term.strip()
    names = [term]
    for base in _plural_forms(term):
        names.extend(_ALIASES.get(_key(base), ()))
    seen: Set[str] = set()
    out: List[str] = []
    for name in names:
        for form in _plural_forms(name):
            if form and form not in seen:
                seen.add(form)
                out.append(form)
    return tuple(out)


def _needs_exact_case(name: str) -> bool:
    compact = _compact(name)
    return name in CASE_SENSITIVE or (len(compact) <= 2 and compact.isalnum())


class TermIndex:
    """Every whole term in a CV, for ``"Docker" in index`` lookups."""

    def __init__(self, parts: Iterable[str]):
        self._lower: Set[str] = set()
        self._exact: Set[str] = set()
        self._entries: Set[str] = set()
        for part in parts:
            for entry in _ENTRY_SPLIT.split(part or ""):
                self._add_entry(entry)

    def _add_entry(self, entry: str) -> None:
        tokens = _TOKEN.findall(entry)
        if not tokens:
            return
        self._entries.add(_key(entry))
        for start in range(len(tokens)):
            joined = ""
            for token in tokens[start:start + _MAX_WINDOW]:
                joined += token.lstrip(".")
                self._exact.add(joined)
                self._lower.add(joined.lower())
                if tokens[start].startswith("."):
                    self._lower.add("." + joined.lower())

    def _has(self, name: str) -> bool:
        key = _key(name)
        if not key.strip("."):
            return False
        if key in self._entries:
            return True
        if _needs_exact_case(name):
            return _compact(name) in self._exact
        return key in self._lower

    def __contains__(self, term: str) -> bool:
        if not term or not term.strip():
            return False
        names = _variants(term) + _IMPLIED_BY.get(_key(term), ())
        return any(self._has(name) for name in names)


def _family(term: str) -> int:
    keys = {_key(name) for name in _variants(term)}
    return next((i for i, family in enumerate(_LANGUAGE_FAMILIES)
                 if any(_key(name) in keys for name in family)), -1)


def different_languages(a: str, b: str) -> bool:
    """True for two programming languages that don't resemble each other."""
    first, second = _family(a), _family(b)
    return -1 not in (first, second) and first != second


def term_pattern(term: str) -> re.Pattern:
    """Regex that finds *term*, or another name for it, in ordinary prose."""
    options = []
    for name in sorted(_variants(term), key=len, reverse=True):
        chunks = re.findall(r"[A-Za-z0-9+#]+", name)
        if not chunks:
            continue
        body = r"[\s\-_./]*".join(re.escape(chunk) for chunk in chunks)
        if name.startswith("."):
            body = r"\." + body
        options.append(body if _needs_exact_case(name) else f"(?i:{body})")
    if not options:
        return re.compile(r"(?!)")
    return re.compile(rf"(?<![A-Za-z0-9.])(?:{'|'.join(options)})(?![A-Za-z0-9+#])")
