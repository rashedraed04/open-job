"""Text sanitisation shared by the API, the AI pipeline and the mailer.

The old fixed email templates ("I hope this email finds you well…") were
removed: every email is now written from the user's CV and checked by the
anti-slop checker in ``app.ai.slop``.
"""

import re

PLACEHOLDER = "{company}"


def sanitize_single_line(value: str, max_length: int = 120) -> str:
    """Sanitize single-line header fields to prevent CRLF injection."""
    if not value:
        return ""
    cleaned = re.sub(r"[\r\n]+", " ", str(value)).strip()
    return cleaned[:max_length]


def sanitize_multiline(value: str, max_length: int = 6000) -> str:
    """Normalise line endings and collapse runs of blank lines."""
    if not value:
        return ""
    cleaned = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned[:max_length]


def render_for_company(text: str, company_name: str) -> str:
    """Fill the only supported placeholder, ``{company}``."""
    return (text or "").replace(PLACEHOLDER, company_name)


def cv_attachment_name(full_name: str, fallback: str = "CV.pdf") -> str:
    """``Layla Haddad`` → ``Layla_Haddad_CV.pdf``; recruiters save attachments by name."""
    parts = re.findall(r"[A-Za-z0-9]+", full_name or "")
    if not parts:
        return fallback
    return "_".join(parts[:4])[:48] + "_CV.pdf"
