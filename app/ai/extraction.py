"""PDF text extraction via PyMuPDF, plus deterministic content hashing."""

import hashlib

try:  # PyMuPDF >= 1.24 exposes the modern import name
    import pymupdf as fitz
except ImportError:  # pragma: no cover - legacy installs only expose ``fitz``
    import fitz  # type: ignore[no-redef]

# A CV page normally has hundreds of characters. Anything below this is either
# a scanned image-only PDF or a broken export.
MIN_TEXT_CHARS = 25


class ScannedPDFError(ValueError):
    """Raised when a PDF contains no extractable text layer."""


def pdf_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def extract_pdf_text(content: bytes) -> str:
    """Extract the text layer from *content* or raise ``ScannedPDFError``."""
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise ScannedPDFError(
            "This PDF could not be read. Please upload a valid, text-based PDF."
        ) from exc

    try:
        if doc.page_count == 0:
            raise ScannedPDFError("This PDF has no pages.")
        text = "\n".join(page.get_text("text") for page in doc).strip()
    finally:
        doc.close()

    if len(text) < MIN_TEXT_CHARS:
        raise ScannedPDFError(
            "No selectable text was found in this PDF. It looks like a scanned "
            "image — please upload a text-based PDF or run OCR first."
        )
    return text
