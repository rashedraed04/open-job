"""Tests for the user-uploaded company spreadsheet extractor."""

import io

import pytest
from openpyxl import Workbook

from app import security
from app.company_upload import (
    MAX_EXTRACTED_ROWS,
    MAX_UPLOAD_SIZE_BYTES,
    CompanyUploadError,
    CorruptedFileError,
    EmptyFileError,
    FileTooLargeError,
    TooManyRowsError,
    UnsupportedFileTypeError,
    extract_companies,
)


def _build_xlsx(rows):
    """Build an in-memory .xlsx workbook from a list of rows."""
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


# ── CSV ──────────────────────────────────────────────────────────────────────


def test_csv_with_headers_normalizes_and_deduplicates():
    content = (
        "email,company,tech_stack,city\n"
        'HELLO@Example.COM,Example Inc,"React;Node.js,GraphQL",Amman\n'
        "hello@example.com,Example Duplicate,,\n"
        "bad-email,No Email,,\n"
        "hr@other.example,,Python | SQL,\n"
        'hello@evil.example,"Evil\r\nCorp",,\n'
    ).encode("utf-8")

    result = extract_companies(content, "companies.CSV")

    assert result.stats.total_rows == 5
    assert result.stats.valid == 3
    assert result.stats.invalid == 1
    assert result.stats.duplicates == 1
    assert [c.email for c in result.companies] == [
        "hello@example.com",
        "hr@other.example",
        "hello@evil.example",
    ]

    first = result.companies[0]
    assert first.name == "Example Inc"
    assert first.tech_stack == ("React", "Node.js", "GraphQL")
    assert first.city == "Amman"

    # Header missing a company name: derive one from the domain.
    assert result.companies[1].name == "Other"

    # CRLF in a quoted field must not survive sanitization.
    assert result.companies[2].name == "Evil Corp"


def test_csv_header_detection_is_case_and_separator_insensitive():
    content = (
        "Company Email;Company Name;Technologies;Location\n"
        "Jobs@Acme.Example;Acme;Python;Amman\n"
    ).encode("utf-8")

    result = extract_companies(content, "acme.csv")

    assert result.stats.valid == 1
    company = result.companies[0]
    assert company.email == "jobs@acme.example"
    assert company.name == "Acme"
    assert company.tech_stack == ("Python",)
    assert company.city == "Amman"


# ── XLSX ─────────────────────────────────────────────────────────────────────


def test_xlsx_extraction_and_stats():
    content = _build_xlsx(
        [
            ["Company Name", "HR Email", "Tech Stack", "City"],
            ["Acme Corp", "HR@Acme.example", "Python|Django,PostgreSQL", "Amman"],
            ["Beta LLC", "jobs@beta.example", None, None],
            [None, None, None, None],
            ["Duplicate", "hr@acme.example", "Go", "Irbid"],
            ["Bad Row", "not-an-email", "", ""],
        ]
    )

    result = extract_companies(content, "companies.xlsx")

    assert result.stats.total_rows == 4  # blank row ignored
    assert result.stats.valid == 2
    assert result.stats.invalid == 1
    assert result.stats.duplicates == 1

    acme = result.companies[0]
    assert acme.email == "hr@acme.example"
    assert acme.name == "Acme Corp"
    assert acme.tech_stack == ("Python", "Django", "PostgreSQL")
    assert acme.city == "Amman"

    beta = result.companies[1]
    assert beta.name == "Beta LLC"
    assert beta.tech_stack == ()
    assert beta.city == ""


# ── Headerless auto-extraction ───────────────────────────────────────────────


def test_headerless_csv_scans_cells_for_emails():
    content = (
        "contact@alpha.example\n"
        "ops@beta.example\n"
        "not an email at all\n"
    ).encode("utf-8")

    result = extract_companies(content, "emails.csv")

    assert result.stats.total_rows == 3
    assert result.stats.valid == 2
    assert result.stats.invalid == 1
    assert [c.email for c in result.companies] == [
        "contact@alpha.example",
        "ops@beta.example",
    ]
    assert result.companies[0].name == "Alpha"
    assert result.companies[1].name == "Beta"


def test_name_derived_from_email_domain_skips_generic_subdomain():
    content = b"mail@team.northstarlabs.example\n"

    result = extract_companies(content, "one.csv")

    assert result.stats.valid == 1
    assert result.companies[0].name == "Northstarlabs"


# ── Rejections ───────────────────────────────────────────────────────────────


def test_empty_and_header_only_files_are_rejected():
    with pytest.raises(EmptyFileError):
        extract_companies(b"", "empty.csv")

    with pytest.raises(EmptyFileError):
        extract_companies(b"   \n", "blank.csv")

    with pytest.raises(EmptyFileError):
        extract_companies(b"email,company\n", "headers_only.csv")


def test_oversized_file_is_rejected():
    content = b"email\n" + b"a" * MAX_UPLOAD_SIZE_BYTES

    with pytest.raises(FileTooLargeError):
        extract_companies(content, "big.csv")


def test_corrupted_and_binary_files_are_rejected():
    with pytest.raises(CorruptedFileError):
        extract_companies(b"this is definitely not a workbook", "broken.xlsx")

    with pytest.raises(CorruptedFileError):
        extract_companies(b"email\x00,company\n", "binary.csv")


def test_unsupported_extension_is_rejected():
    with pytest.raises(UnsupportedFileTypeError):
        extract_companies(b"email\nuser@example.com\n", "companies.txt")


def test_row_limit_is_enforced():
    content = ("email\n" + "\n".join(
        f"user{i}@example.com" for i in range(MAX_EXTRACTED_ROWS + 1)
    )).encode("utf-8")

    with pytest.raises(TooManyRowsError):
        extract_companies(content, "too_many.csv")


def test_all_errors_share_a_typed_base():
    for error in (
        UnsupportedFileTypeError,
        FileTooLargeError,
        EmptyFileError,
        CorruptedFileError,
        TooManyRowsError,
    ):
        assert issubclass(error, CompanyUploadError)


# ── Upload rate limiting ─────────────────────────────────────────────────────


def test_upload_rate_limit_per_ip(monkeypatch):
    monkeypatch.setattr(security, "MAX_UPLOADS_PER_IP_PER_HOUR", 2)
    limiter = security.SimpleRateLimiter()

    ip = "203.0.113.10"
    assert limiter.can_upload(ip) == (True, "")
    limiter.record_upload(ip)
    limiter.record_upload(ip)

    allowed, message = limiter.can_upload(ip)
    assert allowed is False
    assert "2 uploads per hour" in message

    # A different IP has its own bucket.
    assert limiter.can_upload("203.0.113.11") == (True, "")
