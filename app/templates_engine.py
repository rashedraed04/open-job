"""Template engine for safe, structured email generation."""

import re
from typing import Dict, Tuple

TEMPLATES: Dict[str, Dict[str, str]] = {
    "internship": {
        "id": "internship",
        "title": "Internship Opportunity Inquiry",
        "description": "Ideal for current university students seeking an internship or practical training.",
        "subject": "Internship Opportunity Inquiry – {{name}} ({{role}})",
        "body": """Dear Hiring Team at {{company}},

I hope this email finds you well. My name is {{name}}, {{academic_background}}. I am reaching out to inquire about the availability of an internship opportunity — whether on-site or remote — at {{company}}.

I am particularly interested in {{role}}. I am eager to apply my technical foundation in a real-world environment, and I believe {{company}} would provide an excellent learning and growth experience. Please find my CV attached to this email for your reference.
{{custom_note_block}}
Thank you for your time and consideration. I look forward to hearing from you.

Best regards,
{{name}}
{{academic_background}}
{{contact_block}}"""
    },
    "entry_level": {
        "id": "entry_level",
        "title": "Entry-Level / Fresh Graduate Inquiry",
        "description": "Ideal for recent graduates seeking full-time junior positions.",
        "subject": "Application / Entry-Level Inquiry – {{name}} ({{role}})",
        "body": """Dear Hiring Team at {{company}},

I hope this email finds you well. My name is {{name}}, {{academic_background}}. I am writing to express my strong interest in entry-level or junior opportunities in {{role}} at {{company}}.

I am eager to contribute to your team with my technical foundation, problem-solving skills, and dedication to continuous learning. Please find my CV attached to this email for your review.
{{custom_note_block}}
Thank you for your time and consideration. I would welcome the opportunity to discuss how my profile aligns with your team's goals.

Best regards,
{{name}}
{{academic_background}}
{{contact_block}}"""
    },
    "general": {
        "id": "general",
        "title": "General Opportunity Inquiry",
        "description": "Versatile inquiry for students, freelancers, or career transitions.",
        "subject": "Opportunity Inquiry – {{name}} ({{role}})",
        "body": """Dear Hiring Team at {{company}},

I hope you are having a productive week. My name is {{name}}, {{academic_background}}. I am reaching out to introduce myself and inquire about potential opportunities in {{role}} at {{company}}.

I have been following your work and would love to contribute my skills to your projects and team. Please find my CV attached with details on my background, skills, and projects.
{{custom_note_block}}
Thank you for your time and review. I look forward to connecting with your team.

Best regards,
{{name}}
{{contact_block}}"""
    }
}


def sanitize_single_line(value: str, max_length: int = 120) -> str:
    """Sanitize single-line header fields to prevent CRLF injection."""
    if not value:
        return ""
    # Strip carriage returns and newlines
    cleaned = re.sub(r"[\r\n]+", " ", str(value)).strip()
    return cleaned[:max_length]


def sanitize_multiline(value: str, max_length: int = 350) -> str:
    """Sanitize custom notes while keeping simple paragraph breaks."""
    if not value:
        return ""
    cleaned = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    # Limit consecutive newlines
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned[:max_length]


def list_templates() -> list[dict]:
    """Return list of available templates metadata."""
    return [
        {
            "id": t["id"],
            "title": t["title"],
            "description": t["description"]
        }
        for t in TEMPLATES.values()
    ]


def render_email(
    template_id: str,
    name: str,
    role: str,
    academic_background: str,
    company: str,
    phone: str = "",
    portfolio_url: str = "",
    custom_note: str = ""
) -> Tuple[str, str]:
    """
    Render subject and body using safe token replacement.
    Returns (subject, body).
    """
    tmpl = TEMPLATES.get(template_id) or TEMPLATES["internship"]

    clean_name = sanitize_single_line(name, 80) or "Applicant"
    clean_role = sanitize_single_line(role, 80) or "Software Development"
    clean_academic = sanitize_single_line(academic_background, 150) or "Computer Science student"
    clean_company = sanitize_single_line(company, 100) or "the company"
    clean_phone = sanitize_single_line(phone, 30)
    clean_url = sanitize_single_line(portfolio_url, 120)
    clean_note = sanitize_multiline(custom_note, 300)

    # Build contact block
    contact_lines = []
    if clean_phone:
        contact_lines.append(f"Phone: {clean_phone}")
    if clean_url:
        contact_lines.append(f"Portfolio / LinkedIn: {clean_url}")
    contact_block = "\n".join(contact_lines)

    # Build custom note block
    custom_note_block = f"\n{clean_note}\n" if clean_note else ""

    tokens = {
        "{{name}}": clean_name,
        "{{role}}": clean_role,
        "{{academic_background}}": clean_academic,
        "{{company}}": clean_company,
        "{{contact_block}}": contact_block,
        "{{custom_note_block}}": custom_note_block
    }

    subject = tmpl["subject"]
    for k, v in tokens.items():
        subject = subject.replace(k, v)
    subject = sanitize_single_line(subject, 150)

    body = tmpl["body"]
    for k, v in tokens.items():
        body = body.replace(k, v)

    # Clean up excess trailing whitespace/blank lines
    body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"

    return subject, body
