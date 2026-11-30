# Session Summary — Company Uploads and Production Readiness

**Project:** ReachTech / CV Email Automation  
**Session date:** 2026-11-30  
**Repository:** `C:\Users\ASUS\Desktop\Email_Automation`  
**Scope completed:** Phase 2 backend, Phase 3 frontend, PostgreSQL/Supabase deployment readiness.

---

## 1. Phase 2 — Upload API and Worker Support

### Goal

Add session-scoped Excel/CSV company uploads without modifying the shared
`companies` table, with support for AI drafting and campaign delivery.

### Implemented

- `POST /api/companies/upload` in `app/main.py`
  - Per-IP upload rate limiting via `SimpleRateLimiter`; returns HTTP 429.
  - Parses CSV/XLSX through `app/company_upload.py`.
  - Returns HTTP 400 for invalid/empty/oversized files and HTTP 422 for
    corrupted workbooks.
  - Filters extracted emails against DB `suppressed_emails`.
  - Assigns deterministic negative IDs (`-1`, `-2`, ...).
  - Returns:
    ```json
    {
      "companies": [
        {"id": -1, "name": "...", "email": "...", "tech_stack": [], "city": "...", "is_custom": true}
      ],
      "stats": {
        "total_rows": 0,
        "valid": 0,
        "invalid": 0,
        "duplicates": 0,
        "skipped_suppressed": 0
      }
    }
    ```

- `POST /api/ai/draft`
  - Accepts exactly one of DB `company_id` or inline `custom_company`.
  - Returns HTTP 400 when both/neither are supplied.
  - Returns HTTP 422 for an invalid custom email.
  - Custom companies use the same grounded drafting pipeline.

- `POST /api/campaigns/start`
  - Added optional `custom_companies` JSON form field.
  - Supports custom-only, DB-only, and merged campaigns.
  - Filters suppressed and duplicate custom emails.
  - Number of custom companies is capped at 500.
  - Negative IDs in `company_ids` are ignored; custom companies arrive through
    `custom_companies`.

- Worker and adapter integration
  - `app/companies.py`: `Company` gained `city` and `is_custom` fields.
  - `app/mailer.py`: custom companies write `company_id=None` to delivery logs
    and adapter metadata.
  - `app/adapters/sandbox.py`: defensively normalizes negative custom IDs to
    `None` in `sandbox_outbox`.
  - Existing invariants remain intact:
    - CRLF header sanitization.
    - Pre-send suppression re-check.
    - 30-day live cooldown.
    - Daily idempotency key.

- Tests
  - Added `tests/test_company_upload_api.py` with 11 integration tests:
    - CSV upload and response shape.
    - XLSX upload.
    - Suppressed-email filtering.
    - Empty/corrupted file rejection.
    - HTTP 429 upload rate limit.
    - Custom-company AI draft.
    - Custom-only sandbox campaign.
    - Merged DB + custom sandbox campaign.
    - Campaign-level suppression filtering.
    - Worker-level pre-dispatch suppression re-check.
    - Assertion that the shared `companies` table remains untouched.

### Phase 2 verification output

```text
python -m pytest -q
92 passed

python -m ruff check .
All checks passed!
```

Phase 2 progress notes were written to:

`docs/superpowers/plans/2026-11-30-company-upload-phase2-progress.md`

---

## 2. Phase 3 — Frontend Upload Experience

### Goal

Expose custom company uploads in `app/static/index.html`, integrate them with
AI drafting and campaigns, preserve Demo Mode, and verify the real UI flow.

### Implemented

- Upload panel above the Company Directory:
  - “Upload Your Companies (.xlsx / .csv)”.
  - File picker accepting `.csv,.xlsx`.
  - “Keep existing & merge” and “Replace current list” radio modes.
  - “Reset to default list” button shown only when custom companies exist.

- State:
  - `defaultCompanies`
  - `customCompanies`
  - `companyUploadMode`

- Merge/replace logic:
  - Deduplicates by lowercase email.
  - Re-keys uploaded companies to unique negative IDs across multiple uploads.
  - Merge appends new emails and auto-selects them.
  - Replace discards prior custom rows and clears negative-ID AI drafts.
  - Reset re-fetches `/api/companies`, clears custom state/drafts, and reselects
    all defaults.

- UI feedback:
  - Compact inline summary such as:
    `12 extracted · 2 duplicates skipped · 1 suppressed skipped`.
  - Clear inline errors for HTTP 400/422/429.
  - Subtle `Custom` badge on uploaded rows.
  - Escaped company names and emails in the rendered list.

- AI and campaign wiring:
  - Custom rows send `custom_company` to `/api/ai/draft`.
  - DB rows continue sending `company_id`.
  - Campaign start sends DB `company_ids` plus JSON `custom_companies`.
  - Demo Mode keeps the active list (including customs) and guarantees a
    non-empty selection.

- Bug found and fixed during E2E:
  - Campaign start replaced the button markup with a spinner, then looked up the
    removed `#btnStartCampaignText`, causing a null-reference error before the
    request.
  - Fixed by preserving `<span id="btnStartCampaignText"></span>` in the
    replacement markup.

### Browser E2E coverage

Executed with Node Playwright against an isolated Uvicorn server and fresh
SQLite DB:

1. Default load: 61 companies, reset hidden.
2. Merge upload: 63 companies, 2 custom badges, auto-selection.
3. Re-upload same CSV: deduplicated, no new rows.
4. Replace upload via XLSX: 1 custom company.
5. Reset: 61 defaults restored, badges gone, reset hidden.
6. Replace with 2 custom companies.
7. Custom AI draft:
   - Request contained `custom_company`.
   - No `company_id` was sent.
8. Demo sandbox campaign:
   - Campaign sent `custom_companies` with both custom emails.
   - `company_ids` was empty.
   - 2 outbox items created.
   - Both outbox rows had `company_id: null`.
   - Shared `/api/companies` still returned 61.

### Phase 3 verification output

```text
python -m pytest -q
92 passed

python -m ruff check .
All checks passed!

node --check <extracted inline script>
JS syntax OK

Playwright E2E
E2E PASS
```

The isolated test server was stopped after verification.

---

## 3. Production Deployment Readiness

### Dockerfile — migration gap fixed

`Dockerfile` now applies migrations before serving:

```dockerfile
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"]
```

- PostgreSQL/Supabase deployments apply Alembic migrations automatically.
- `--workers 1` preserves in-memory SSE, job, and rate-limiter safety.
- `exec` ensures proper signal handling.

`docker-compose.yml` was updated to match:

```yaml
command: >
  sh -c "alembic upgrade head &&
         exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"
```

### Supabase free-tier keep-alive

Added `.github/workflows/keep-alive.yml`:

- Daily schedule: `0 9 * * *`.
- Manual trigger: `workflow_dispatch`.
- Curls `${{ secrets.APP_HEALTH_URL }}`.
- Uses `--fail`, retries, and a 30-second timeout.
- Fails clearly if the secret is missing.
- Required secret value should be the full URL, for example:
  `https://your-app.example/health/db`.

### Config and documentation sync

- `.env.example`
  - Documented that `GEMINI_MODEL` is used for live CV parsing/drafting and is
    ignored in demo/mock mode.
  - Added:
    ```env
    MAX_UPLOADS_PER_IP_PER_HOUR=15
    ```
    with the HTTP 429 note.

- `app/config.py`
  - Added explanatory comment for `GEMINI_MODEL`.
  - Confirmed `GEMINI_MODEL` is consumed by `app/ai/gemini.py`.
  - Confirmed `MAX_UPLOADS_PER_IP_PER_HOUR` is consumed by
    `app/security.py`.

- `README.md`
  - Added Supabase keep-alive secret setup.
  - Added config table entries for `GEMINI_MODEL` and
    `MAX_UPLOADS_PER_IP_PER_HOUR`.

### Final verification output

```text
python -m pytest -q
92 passed in 6.19s

python -m ruff check .
All checks passed!

python -m alembic upgrade head   (fresh SQLite DB)
Ran upgrade -> a77a0055302f (initial_schema)
Ran upgrade a77a0055302f -> c3d4e5f6a7b8 (sandbox_outbox_and_oauth_tokens)
Ran upgrade c3d4e5f6a7b8 -> f1a2b3c4d5e6 (company_id nullable)

python -m alembic check
No new upgrade operations detected.
```

**Result:** 92 tests passing, lint clean, fresh migration succeeds, and no
Alembic schema drift. Zero regressions.

---

## 4. Files Changed / Added

### Backend and tests

- `app/main.py`
- `app/company_upload.py`
- `app/companies.py`
- `app/mailer.py`
- `app/adapters/sandbox.py`
- `tests/test_company_upload_api.py`
- `docs/superpowers/plans/2026-11-30-company-upload-phase2-progress.md`

### Frontend

- `app/static/index.html`

### Deployment and documentation

- `Dockerfile`
- `docker-compose.yml`
- `.github/workflows/keep-alive.yml`
- `.env.example`
- `app/config.py`
- `README.md`

### Session artifacts outside the repo

- `C:\Users\ASUS\AppData\Local\Temp\opencode\ui_e2e.js`
- `C:\Users\ASUS\AppData\Local\Temp\opencode\merge.csv`
- `C:\Users\ASUS\AppData\Local\Temp\opencode\custom.csv`
- `C:\Users\ASUS\AppData\Local\Temp\opencode\replace.xlsx`
- `C:\Users\ASUS\AppData\Local\Temp\opencode\alembic_check.db`

---

## 5. Key Decisions and Constraints

- Uploaded companies are session-scoped and never inserted into the shared
  `companies` table.
- Custom companies use negative IDs to avoid colliding with DB IDs.
- The frontend re-keys custom IDs across uploads because server IDs restart at
  `-1` per upload.
- Custom campaign targets persist with `company_id=None` in delivery logs and
  sandbox outbox rows.
- Deployment must remain single-worker because jobs, SSE streams, and rate
  limiting are process-local.
- Supabase keep-alive depends on the GitHub `APP_HEALTH_URL` secret being set
  to the full `/health/db` URL.
