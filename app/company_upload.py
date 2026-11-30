"""Extract company contacts from user-uploaded CSV/XLSX spreadsheets.

The service is deliberately dependency-light and side-effect free: it turns raw
file bytes into validated :class:`UploadedCompany` records for a single campaign
session.  Nothing is written to the shared ``companies`` table, so uploaded
lists cannot leak between sessions or mutate the seeded directory.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from openpyxl import load_workbook

from app.templates_engine import sanitize_single_line

# ── Safety limits ────────────────────────────────────────────────────────────

MAX_UPLOAD_SIZE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_EXTRACTED_ROWS = 500
MAX_NAME_LENGTH = 255
MAX_EMAIL_LENGTH = 255
MAX_CITY_LENGTH = 100
MAX_TECH_ITEM_LENGTH = 60

SUPPORTED_EXTENSIONS = (".csv", ".xlsx")

# ── Column auto-detection ────────────────────────────────────────────────────

EMAIL_HEADERS = frozenset(
    {
        "email",
        "e_mail",
        "email_address",
        "company_email",
        "hr_email",
        "contact_email",
        "mail",
    }
)
NAME_HEADERS = frozenset(
    {
        "name",
        "company",
        "company_name",
        "organization",
        "organisation",
        "org",
    }
)
TECH_HEADERS = frozenset(
    {
        "tech_stack",
        "tech",
        "technologies",
        "technology",
        "stack",
        "skills",
    }
)
CITY_HEADERS = frozenset({"city", "location", "town"})

_KNOWN_HEADERS = EMAIL_HEADERS | NAME_HEADERS | TECH_HEADERS | CITY_HEADERS

_EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
_EMAIL_SCAN_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_TECH_SPLIT_RE = re.compile(r"[;|,\n]+")
_HEADER_NORMALIZE_RE = re.compile(r"[^a-z0-9]+")

# ── Typed errors ─────────────────────────────────────────────────────────────


class CompanyUploadError(Exception):
    """Base error for a rejected company spreadsheet."""

    code = "invalid_upload"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class UnsupportedFileTypeError(CompanyUploadError):
    code = "unsupported_file_type"


class FileTooLargeError(CompanyUploadError):
    code = "file_too_large"


class EmptyFileError(CompanyUploadError):
    code = "empty_file"


class CorruptedFileError(CompanyUploadError):
    code = "corrupted_file"


class TooManyRowsError(CompanyUploadError):
    code = "too_many_rows"


# ── Result types ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class UploadedCompany:
    """A validated company row from an uploaded spreadsheet."""

    name: str
    email: str
    tech_stack: Tuple[str, ...] = ()
    city: str = ""


@dataclass
class UploadStats:
    total_rows: int = 0
    valid: int = 0
    invalid: int = 0
    duplicates: int = 0


@dataclass
class UploadResult:
    companies: List[UploadedCompany]
    stats: UploadStats


# ── Row readers ──────────────────────────────────────────────────────────────


def _cell_text(value: object) -> str:
    """Convert an Excel/CSV cell value to a trimmed string."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _is_blank_row(row: Sequence[object]) -> bool:
    return all(not _cell_text(cell) for cell in row)


def _decode_csv(content: bytes) -> str:
    if b"\x00" in content:
        raise CorruptedFileError(
            "The uploaded CSV contains binary data and cannot be read. "
            "Please upload a plain-text .csv file."
        )
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CorruptedFileError("The uploaded CSV could not be decoded as text.")


def _detect_dialect(sample: str) -> type[csv.Dialect]:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        return csv.excel


def _read_csv_rows(content: bytes) -> List[List[str]]:
    text = _decode_csv(content)
    if not text.strip():
        raise EmptyFileError("The uploaded file is empty.")

    dialect = _detect_dialect(text[:4096])
    rows: List[List[str]] = []
    try:
        for raw_row in csv.reader(io.StringIO(text), dialect):
            row = [_cell_text(cell) for cell in raw_row]
            if _is_blank_row(row):
                continue
            rows.append(row)
            if len(rows) > MAX_EXTRACTED_ROWS + 1:
                raise TooManyRowsError(
                    f"The file contains more than {MAX_EXTRACTED_ROWS} rows. "
                    "Please split it into smaller files."
                )
    except csv.Error as exc:
        raise CorruptedFileError(
            "The uploaded CSV is malformed and could not be parsed."
        ) from exc
    return rows


def _read_xlsx_rows(content: bytes) -> List[List[str]]:
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several unrelated exception types
        raise CorruptedFileError(
            "The uploaded .xlsx file is corrupted or is not a valid Excel workbook."
        ) from exc

    try:
        sheets = workbook.worksheets
        if not sheets:
            raise EmptyFileError("The uploaded workbook does not contain any sheets.")
        worksheet = sheets[0]

        rows: List[List[str]] = []
        try:
            for raw_row in worksheet.iter_rows(values_only=True):
                row = [_cell_text(cell) for cell in raw_row]
                if _is_blank_row(row):
                    continue
                rows.append(row)
                if len(rows) > MAX_EXTRACTED_ROWS + 1:
                    raise TooManyRowsError(
                        f"The file contains more than {MAX_EXTRACTED_ROWS} rows. "
                        "Please split it into smaller files."
                    )
        except TooManyRowsError:
            raise
        except Exception as exc:
            raise CorruptedFileError(
                "The uploaded .xlsx file is corrupted or could not be read."
            ) from exc
        return rows
    finally:
        try:
            workbook.close()
        except Exception:  # pragma: no cover - close is best-effort
            pass


# ── Field helpers ────────────────────────────────────────────────────────────


def _normalize_header(value: str) -> str:
    return _HEADER_NORMALIZE_RE.sub("_", str(value).strip().lower()).strip("_")


def _find_column(headers: Sequence[str], candidates: frozenset[str]) -> Optional[int]:
    for index, header in enumerate(headers):
        if header in candidates:
            return index
    return None


def _normalize_email(value: str) -> str:
    cleaned = sanitize_single_line(value, MAX_EMAIL_LENGTH).strip().strip("<>").strip()
    return cleaned.lower()


def is_valid_email(email: str) -> bool:
    if not email or len(email) > MAX_EMAIL_LENGTH or email.count("@") != 1:
        return False
    local, domain = email.split("@")
    if not local or not domain:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if ".." in domain or domain.startswith(".") or domain.endswith("."):
        return False
    return _EMAIL_RE.fullmatch(email) is not None


def name_from_email(email: str) -> str:
    """Derive a clean display name from the email domain."""
    domain = email.rsplit("@", 1)[-1].lower()
    labels = [label for label in domain.split(".") if label]
    generic = {
        "mail",
        "email",
        "smtp",
        "info",
        "contact",
        "no-reply",
        "noreply",
        "hello",
        "work",
        "team",
        "careers",
        "jobs",
        "hr",
    }
    while len(labels) > 1 and labels[0] in generic:
        labels.pop(0)
    base = labels[0] if labels else domain
    base = re.sub(r"[^a-z0-9]+", " ", base).strip()
    return base.title() or "Unknown Company"


def _split_tech_stack(value: str) -> Tuple[str, ...]:
    items: List[str] = []
    seen: set[str] = set()
    for piece in _TECH_SPLIT_RE.split(value or ""):
        item = sanitize_single_line(piece, MAX_TECH_ITEM_LENGTH)
        if item and item.lower() not in seen:
            seen.add(item.lower())
            items.append(item)
    return tuple(items)


# ── Extraction ───────────────────────────────────────────────────────────────


def _looks_like_header(row: Sequence[str]) -> bool:
    normalized = [_normalize_header(cell) for cell in row]
    matched = [header for header in normalized if header in _KNOWN_HEADERS]
    if not matched:
        return False
    return any(header in EMAIL_HEADERS for header in matched) or len(matched) >= 2


def _process_rows(rows: List[List[str]]) -> UploadResult:
    if not rows:
        raise EmptyFileError("The uploaded file is empty.")

    has_header = _looks_like_header(rows[0])
    if has_header:
        headers = [_normalize_header(cell) for cell in rows[0]]
        data_rows = rows[1:]
        email_idx = _find_column(headers, EMAIL_HEADERS)
        name_idx = _find_column(headers, NAME_HEADERS)
        tech_idx = _find_column(headers, TECH_HEADERS)
        city_idx = _find_column(headers, CITY_HEADERS)
    else:
        data_rows = rows
        email_idx = name_idx = tech_idx = city_idx = None

    if not data_rows:
        raise EmptyFileError(
            "The uploaded file does not contain any company rows."
        )

    stats = UploadStats()
    companies: List[UploadedCompany] = []
    seen_emails: set[str] = set()

    for row in data_rows:
        stats.total_rows += 1

        email = ""
        if email_idx is not None and email_idx < len(row):
            email = _normalize_email(row[email_idx])
        else:
            for cell in row:
                match = _EMAIL_SCAN_RE.search(cell)
                if match:
                    email = _normalize_email(match.group(0))
                    break

        if not is_valid_email(email):
            stats.invalid += 1
            continue

        if email in seen_emails:
            stats.duplicates += 1
            continue
        seen_emails.add(email)

        name = ""
        if name_idx is not None and name_idx < len(row):
            name = sanitize_single_line(row[name_idx], MAX_NAME_LENGTH)
        if not name:
            name = name_from_email(email)

        tech_stack: Tuple[str, ...] = ()
        if tech_idx is not None and tech_idx < len(row):
            tech_stack = _split_tech_stack(row[tech_idx])

        city = ""
        if city_idx is not None and city_idx < len(row):
            city = sanitize_single_line(row[city_idx], MAX_CITY_LENGTH)

        companies.append(
            UploadedCompany(
                name=name,
                email=email,
                tech_stack=tech_stack,
                city=city,
            )
        )
        stats.valid += 1

    return UploadResult(companies=companies, stats=stats)


def extract_companies(content: bytes, filename: str) -> UploadResult:
    """Parse and validate an uploaded ``.csv`` or ``.xlsx`` company list.

    Raises a :class:`CompanyUploadError` subclass for empty, oversized,
    unsupported, corrupted, or over-long files.
    """
    if not content:
        raise EmptyFileError("The uploaded file is empty.")

    if len(content) > MAX_UPLOAD_SIZE_BYTES:
        raise FileTooLargeError(
            f"The uploaded file is too large ({len(content) / (1024 * 1024):.1f} MB). "
            f"Maximum allowed size is {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB."
        )

    suffix = Path(filename or "").suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFileTypeError(
            "Unsupported file type. Please upload a .csv or .xlsx file."
        )

    if suffix == ".csv":
        rows = _read_csv_rows(content)
    else:
        rows = _read_xlsx_rows(content)

    return _process_rows(rows)
