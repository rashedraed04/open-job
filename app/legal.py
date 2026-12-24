"""/privacy and /terms: fills the static pages in from configuration.

Retention periods and operator details come from ``app.config``, so the text a
visitor consents to always matches what this copy of the app really does.
"""

import html
from pathlib import Path

from app import config

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Bump together with the page text. Logged with every consent.
POLICY_VERSION = "2026-12-25"
_UPDATED = {"EN": "December 25, 2026", "AR": "25 كانون الأول 2026"}

_UNITS = (
    # seconds, English, Arabic: one, two, 3 to 10, 11 to 99
    (86400, "day", ("يوم واحد", "يومين", "أيام", "يومًا")),
    (3600, "hour", ("ساعة واحدة", "ساعتين", "ساعات", "ساعة")),
    (60, "minute", ("دقيقة واحدة", "دقيقتين", "دقائق", "دقيقة")),
    (1, "second", ("ثانية واحدة", "ثانيتين", "ثوانٍ", "ثانية")),
)

_GEMINI_USE = {
    False: {
        "EN": (
            "This site may use Gemini's unpaid tier. Under Google's terms for that tier, Google can use "
            "the text it receives to improve its products, and human reviewers may read it. Leave out of "
            "your CV anything you would not want them to see."
        ),
        "AR": (
            "قد يستخدم هذا الموقع الفئة غير المدفوعة من Gemini. ووفق شروط Google لهذه الفئة، يجوز لـ Google "
            "استخدام النص الذي يصلها لتحسين منتجاتها، وقد يقرؤه مراجعون بشريون. لا تترك في سيرتك الذاتية ما "
            "لا ترغب في أن يطّلعوا عليه."
        ),
    },
    True: {
        "EN": (
            "We use Gemini's paid tier. Under Google's terms for that tier, Google does not use the text we "
            "send to improve its products, and keeps it for a limited time only to detect abuse."
        ),
        "AR": (
            "نستخدم الفئة المدفوعة من Gemini. ووفق شروط Google لهذه الفئة، لا تستخدم Google النص الذي نرسله "
            "لتحسين منتجاتها، وتحتفظ به لمدة محدودة لكشف إساءة الاستخدام فقط."
        ),
    },
}


def format_period(seconds: float) -> dict[str, str]:
    """*seconds* in words, in both languages: ``24 hours`` / ``24 ساعة``."""
    total = max(1, int(seconds))
    for size, english, (one, two, few, many) in _UNITS:
        # A single day reads better as 24 hours.
        if total % size == 0 and not (size == 86400 and total == size):
            break
    n = total // size
    if n <= 2:
        arabic = one if n == 1 else two
    elif 3 <= n % 100 <= 10:
        arabic = f"{n} {few}"
    else:
        arabic = f"{n} {many}"
    return {"EN": f"{n} {english}{'' if n == 1 else 's'}", "AR": arabic}


def _contact() -> dict[str, str]:
    email = html.escape(config.PRIVACY_CONTACT_EMAIL)
    if not email:
        return {
            "EN": "<strong>[contact address not set by the operator]</strong>",
            "AR": "<strong>[لم يحدد المشغّل عنوان التواصل]</strong>",
        }
    link = f'<a href="mailto:{email}" dir="ltr">{email}</a>'
    return {"EN": link, "AR": link}


def _operator() -> dict[str, str]:
    name = html.escape(config.OPERATOR_NAME)
    if not name:
        return {"EN": "the operator of this site", "AR": "مشغّل هذا الموقع"}
    return {"EN": name, "AR": f"<bdi>{name}</bdi>"}


def render_legal_page(filename: str) -> str:
    """Return ``app/static/<filename>`` with its ``{{NAME_EN}}`` tokens filled in."""
    day = 86400
    values = {
        "UPDATED": _UPDATED,
        "OPERATOR": _operator(),
        "CONTACT": _contact(),
        "GEMINI_USE": _GEMINI_USE[bool(config.GEMINI_BILLING_ENABLED)],
        "CACHE_PERIOD": format_period(config.AI_PARSE_CACHE_TTL_SECONDS),
        "JOB_PERIOD": format_period(config.JOB_TTL_SECONDS),
        "TOKEN_PERIOD": format_period(config.GMAIL_SESSION_TTL_SECONDS),
        "LOG_PERIOD": format_period(max(1, config.SEND_COOLDOWN_DAYS) * day),
        "CAMPAIGN_PERIOD": format_period(max(1, config.DATA_RETENTION_DAYS) * day),
        "OUTBOX_PERIOD": format_period(config.SANDBOX_OUTBOX_TTL_SECONDS),
        "CLEANUP_PERIOD": format_period(config.RETENTION_CLEANUP_INTERVAL_SECONDS),
    }
    page = (STATIC_DIR / filename).read_text(encoding="utf-8")
    for name, texts in values.items():
        for lang, text in texts.items():
            page = page.replace("{{" + f"{name}_{lang}" + "}}", text)
    return page
