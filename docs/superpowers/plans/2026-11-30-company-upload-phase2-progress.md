# Company Upload — Phase 2 (API routes + worker) progress

Plan source: user request, 2026-11-30.

## Tasks

- [x] `POST /api/companies/upload` — per-IP limit (429), parse CSV/XLSX (400/422),
      suppressed-email filtering, negative custom ids, stats with
      `skipped_suppressed`.
- [x] `POST /api/ai/draft` — accepts `company_id` or inline `custom_company`.
- [x] `POST /api/campaigns/start` — optional `custom_companies` JSON; supports
      custom-only, DB-only, and merged campaigns; filters suppressed/duplicates.
- [x] `app/mailer.py` — custom companies log `company_id=None` in delivery logs;
      existing CRLF, suppression re-check, cooldown, and daily idempotency kept.
- [x] `app/adapters/sandbox.py` — negative custom ids normalized to `None`.
- [x] `tests/test_company_upload_api.py` — 11 integration tests.

## Notes

- Upload route counts the attempt before parsing so malformed uploads still
  consume the per-IP budget.
- `stats.valid` counts extractor-valid rows; `skipped_suppressed` is the subset
  removed by the DB suppression check (returned companies = valid - skipped).
- Custom companies are never inserted into `companies`; the E2E test asserts
  the table's id set and row count are unchanged.

## Verification (2026-11-30)

- `python -m pytest -q` → 92 passed
- `python -m ruff check .` → All checks passed
