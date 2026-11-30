# Company Upload — Phase 1 (backend foundation) progress

Plan source: user request, 2026-11-30.

## Tasks

- [x] 1a. `openpyxl>=3.1.0` in `requirements.txt`
- [x] 1b. `MAX_UPLOADS_PER_IP_PER_HOUR` in `app/config.py`
- [x] 1c. `can_upload` / `record_upload` in `SimpleRateLimiter`
- [x] 2. Nullable `company_id` migration (models already nullable)
- [x] 3. `app/company_upload.py` extraction service
- [x] 4a. `tests/test_company_upload.py`
- [x] 4b. pytest / ruff / alembic upgrade head + check on fresh SQLite

## Verification (2026-11-30)

- `python -m pytest -q` → 81 passed
- `python -m ruff check .` → All checks passed
- `python -m alembic upgrade head` on fresh SQLite → 3 migrations applied
- `python -m alembic check` → No new upgrade operations detected
- Fresh DB `PRAGMA table_info`: `company_id` nullable on both tables;
  `recipient_email` NOT NULL and indexes preserved after batch rebuild.

## Plan review notes

- `company_id` on `delivery_logs` and `sandbox_outbox` is already `nullable=True`
  in `app/models.py` and both prior migrations. A new idempotent migration will
  enforce nullability explicitly for any deployment that predates it; no model
  change is required.
