"""Built-in sample CV and demo profile for the recruiter sandbox mode."""

SAMPLE_CV_FILENAME = "OpenJobJo_Sample_CV.pdf"
DEMO_SENDER_EMAIL = "demo@openjobjo.local"
DEMO_COMPANY_COUNT = 6

DEMO_PROFILE = {
    "template_id": "internship",
    "name": "Layla Haddad",
    "role": "Junior IT / Frontend Developer",
    "academic_background": "BSc Computer Science, University of Jordan",
    "phone": "",
    "portfolio_url": "",
    "custom_note": "",
}

_SAMPLE_LINES = [
    ("Layla Haddad", 18, 720),
    ("Junior Software Engineer", 12, 688),
    ("Frontend / Full-Stack Developer", 12, 668),
    ("BSc Computer Science, University of Jordan", 10, 642),
    ("Amman, Jordan", 10, 624),
    ("Skills: Python, React, SQL, Git", 10, 600),
    ("Projects: Built a Flask booking API and a responsive portfolio site.", 10, 582),
]

_SAMPLE_PDF_CACHE = None

# The sandbox outbox is a demo convenience, not an audit store. Cap it so a
# long-running public deployment cannot grow the table without bound.
SANDBOX_OUTBOX_MAX_ROWS = 500


def prune_sandbox_outbox(session, max_rows: int | None = None) -> int:
    """Delete everything but the newest ``max_rows`` outbox entries.

    Returns the number of deleted rows. Safe to call after each insert; ties on
    ``created_at`` are broken by descending ``id`` so the newest row always wins.
    """
    from app.models import SandboxOutbox

    limit = SANDBOX_OUTBOX_MAX_ROWS if max_rows is None else max_rows
    if limit <= 0:
        return 0

    keep_ids = [
        row[0]
        for row in session.query(SandboxOutbox.id)
        .order_by(SandboxOutbox.created_at.desc(), SandboxOutbox.id.desc())
        .limit(limit)
        .all()
    ]
    if not keep_ids:
        return 0

    deleted = (
        session.query(SandboxOutbox)
        .filter(SandboxOutbox.id.notin_(keep_ids))
        .delete(synchronize_session=False)
    )
    session.commit()
    return deleted



def build_sample_cv_pdf() -> bytes:
    """One-page, text-based sample CV with stable bytes (cache-friendly)."""
    global _SAMPLE_PDF_CACHE
    if _SAMPLE_PDF_CACHE is not None:
        return _SAMPLE_PDF_CACHE

    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for text, size, y in _SAMPLE_LINES:
        page.insert_text((72, y), text, fontsize=size)
    _SAMPLE_PDF_CACHE = doc.tobytes()
    doc.close()
    return _SAMPLE_PDF_CACHE
