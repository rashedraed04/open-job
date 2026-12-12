"""Shared MIME construction and structural validation."""

from email import message_from_bytes
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Tuple


def build_message(
    sender_email: str,
    recipient_email: str,
    subject: str,
    body: str,
    cv_bytes: bytes,
    cv_filename: str,
    sender_name: str = "",
) -> MIMEMultipart:
    """Build the MIME email used by every transport.

    ``sender_name`` gives the inbox a human From line ("Layla Haddad
    <layla@gmail.com>") instead of a bare address.
    """
    msg = MIMEMultipart()
    name = " ".join((sender_name or "").split())[:80]
    msg["From"] = formataddr((name, sender_email)) if name else sender_email
    msg["To"] = recipient_email
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    attachment = MIMEApplication(cv_bytes, Name=cv_filename)
    attachment.set_type("application/pdf")
    attachment["Content-Disposition"] = f'attachment; filename="{cv_filename}"'
    msg.attach(attachment)
    return msg


def validate_message(msg: MIMEMultipart, expected_cv_size: int) -> Tuple[bool, str]:
    """Validate the serialized MIME structure and PDF attachment size."""
    parsed = message_from_bytes(msg.as_bytes())
    if not parsed.is_multipart():
        return False, "Message is not multipart."

    has_text = False
    pdf_parts = []
    for part in parsed.walk():
        content_type = part.get_content_type()
        if content_type == "text/plain":
            payload = part.get_payload(decode=True)
            if payload:
                has_text = True
        elif content_type == "application/pdf":
            pdf_parts.append(part)

    if not has_text:
        return False, "Message has no text/plain body."
    if len(pdf_parts) != 1:
        return False, f"Expected 1 PDF attachment, found {len(pdf_parts)}."

    payload = pdf_parts[0].get_payload(decode=True)
    if payload is None or len(payload) != expected_cv_size:
        actual = len(payload) if payload is not None else 0
        return False, f"PDF attachment size mismatch: expected {expected_cv_size}, got {actual}."
    if not payload.startswith(b"%PDF-"):
        return False, "PDF attachment is missing the %PDF- header."

    return True, ""
