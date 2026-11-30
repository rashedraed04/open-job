# Graph Report - Email_Automation  (2026-11-20)

## Corpus Check
- Corpus is ~32,663 words - fits in a single context window. You may not need a graph.

## Summary
- 671 nodes · 1423 edges · 41 communities (19 shown, 22 thin omitted)
- Extraction: 89% EXTRACTED · 11% INFERRED · 0% AMBIGUOUS · INFERRED: 156 edges (avg confidence: 0.9)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- AI Extraction and Drafting
- Web UI and API Surface
- Architecture Docs and Invariants
- Campaign Job Lifecycle
- Docker Compose Services
- GitHub CI Pipeline
- API Endpoints and Caching
- Campaign Worker and Delivery Guards
- SMTP Delivery and Tests
- FastAPI Routes and Lifecycle
- Config, Security and Sandbox Tests
- Sandbox Adapter and Outbox
- Campaign Store Persistence
- Sample CV and OAuth Tests
- Company Directory Lookups
- Rate Limiting Controls
- MIME Message Construction
- OAuth Token Storage
- App Test Suite Harness
- Delivery Adapter Contract
- Database Schema and Migrations
- Gmail OAuth Adapter
- Suppression and Cooldown Tests
- Alembic Migrations
- Adapter Factory Selection
- Database Engine Factories
- Company CSV Seeding
- Fake Gemini Test Double
- CORS Origins Parsing
- Test Client Fixture
- Opt-out Endpoint Tests
- Opt-out Visibility Test
- Opt-out Idempotency Test
- Seed Validation Test
- Opt-out Normalisation Test
- Seed Row Count Test
- Seed Idempotency Test
- DB Health Failure Test
- Project Packaging

## God Nodes (most connected - your core abstractions)
1. `run_campaign_worker()` - 29 edges
2. `ParsedCV` - 26 edges
3. `CampaignJob` - 24 edges
4. `DraftedEmail` - 22 edges
5. `SandboxOutbox` - 19 edges
6. `Company` - 18 edges
7. `JobStatus` - 18 edges
8. `SmtpGmailAdapter` - 17 edges
9. `draft_email()` - 17 edges
10. `api_start_campaign()` - 17 edges

## Surprising Connections (you probably didn't know these)
- `sandbox_outbox Table` --semantically_similar_to--> `sandbox_outbox Schema`  [INFERRED] [semantically similar]
  agent_workspace.md → docs/superpowers/specs/2026-11-19-delivery-adapters-sandbox-design.md
- `Delivery Adapters, Campaign State Machine, and Recruiter Sandbox Implementation Plan` --semantically_similar_to--> `Adapter Pattern for Email Transport`  [INFERRED] [semantically similar]
  docs/superpowers/plans/2026-11-19-delivery-adapters-sandbox.md → README.md
- `oauth_tokens Table` --semantically_similar_to--> `oauth_tokens Schema`  [INFERRED] [semantically similar]
  agent_workspace.md → docs/superpowers/specs/2026-11-19-delivery-adapters-sandbox-design.md
- `FakeAdapter` --uses--> `DeliveryResult`  [INFERRED]
  tests/test_worker.py → app/adapters/base.py
- `test_factory_selects_oauth_when_enabled_and_password_missing()` --uses--> `GmailOAuthAdapter`  [INFERRED]
  tests/test_adapters.py → app/adapters/oauth.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Campaign Start-to-Progress Send Flow** — app_static_index_get_form_data, app_static_index_start_campaign, app_static_index_open_progress_modal, app_static_index_listen_to_stream, app_static_index_update_progress_display, app_static_index_api_campaigns_start, app_static_index_api_campaigns_stream, app_static_index_progress_modal [EXTRACTED 0.95]
- **CV Parse to Approved AI Draft Flow** — app_static_index_parse_cv_file, app_static_index_render_cv_tags, app_static_index_generate_ai_draft, app_static_index_approve_ai_draft, app_static_index_api_cv_parse, app_static_index_api_ai_draft, app_static_index_ai_panel [EXTRACTED 0.95]
- **Demo Mode Simulation Flow** — app_static_index_enter_demo_mode, app_static_index_exit_demo_mode, app_static_index_load_sample_cv, app_static_index_demo_banner, app_static_index_outbox_drawer, app_static_index_api_sandbox_sample_cv, app_static_index_api_sandbox_outbox, app_static_index_demo_mode_sandbox [EXTRACTED 0.95]
- **Email Delivery Adapter Implementations** — docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_email_delivery_adapter, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_smtp_gmail_adapter, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_sandbox_adapter, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_gmail_oauth_adapter, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_build_adapter_factory [EXTRACTED 1.00]
- **Campaign Lifecycle: Start, Transition, Persist, Finish** — docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_job_state_machine, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_mark_finished, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_run_campaign_worker, docs_superpowers_specs_2026_11_19_delivery_adapters_sandbox_design_campaign_persistence, agent_workspace_campaign_store [INFERRED 0.85]
- **Credential-Free Recruiter Demo Experience** — readme_demo_mode, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_sandbox_adapter, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_outbox_drawer, docs_superpowers_plans_2026_11_19_delivery_adapters_sandbox_employer_opt_out_dialog, docs_superpowers_specs_2026_11_19_delivery_adapters_sandbox_design_demo_showcase_scope [INFERRED 0.85]

## Communities (41 total, 22 thin omitted)

### Community 0 - "AI Extraction and Drafting"
Cohesion: 0.05
Nodes (41): extract_pdf_text(), pdf_sha256(), ScannedPDFError, _extract_prompt_field(), GeminiClient, get_ai_client(), MockGeminiClient, set_ai_client() (+33 more)

### Community 1 - "Web UI and API Surface"
Cohesion: 0.05
Nodes (55): Step 2b - AI-Assisted Draft Panel, POST /api/ai/draft, POST /api/campaigns/{job_id}/cancel, POST /api/campaigns/start, GET /api/campaigns/{job_id}/stream (SSE), GET /api/companies, POST /api/cv/parse, POST /api/preview (+47 more)

### Community 2 - "Architecture Docs and Invariants"
Cohesion: 0.05
Nodes (47): AI Pipeline (Stage 1 Parse, Stage 2 Draft), campaign_store Module, Database Models, oauth_tokens Table, Project Rules: CV Email Automation Platform, sandbox_outbox Table, Sync Worker Thread with Async Routes, build_adapter Factory (+39 more)

### Community 3 - "Campaign Job Lifecycle"
Cohesion: 0.11
Nodes (12): CampaignJob, InvalidTransition, JobManager, JobStatus, test_allowed_transitions(), test_cancelled_job_cannot_transition(), test_invalid_transition_raises(), test_job_manager_creates_live_job() (+4 more)

### Community 4 - "Docker Compose Services"
Cohesion: 0.06
Nodes (36): build, command, depends_on, environment, healthcheck, ports, condition, environment (+28 more)

### Community 5 - "GitHub CI Pipeline"
Cohesion: 0.06
Nodes (30): concurrency, cancel-in-progress, group, AI_MOCK_MODE, ALLOWED_ORIGINS, DATABASE_URL, DEMO_MODE, jobs (+22 more)

### Community 6 - "API Endpoints and Caching"
Cohesion: 0.13
Nodes (9): TTLCache, api_ai_draft(), api_cv_parse(), api_start_campaign(), api_test_email(), get_client_ip(), PDFValidationError, validate_pdf_content() (+1 more)

### Community 7 - "Campaign Worker and Delivery Guards"
Cohesion: 0.14
Nodes (12): GmailAuthError, GmailConnectionError, _is_suppressed(), _is_within_cooldown(), _make_idempotency_key(), _record_skip(), run_campaign_worker(), DeliveryLog (+4 more)

### Community 8 - "SMTP Delivery and Tests"
Cohesion: 0.11
Nodes (7): clean_app_password(), SmtpGmailAdapter, send_test_email(), verify_gmail_login(), FakeSMTP, test_smtp_auth_error_fails_fast(), test_smtp_retries_transient_errors_with_backoff()

### Community 9 - "FastAPI Routes and Lifecycle"
Cohesion: 0.12
Nodes (15): AIDraftRequest, api_campaign_stream(), api_get_campaign_status(), api_get_companies(), api_opt_out(), api_preview_email(), api_sandbox_outbox(), api_sandbox_sample_cv() (+7 more)

### Community 10 - "Config, Security and Sandbox Tests"
Cohesion: 0.16
Nodes (8): lifespan(), _reset_rate_limiter(), test_client(), test_sandbox_campaign_end_to_end(), test_sandbox_outbox_scoped_and_capped(), test_sandbox_rate_limit_and_cancel(), test_sandbox_writes_no_live_delivery_logs(), _wait_for_terminal()

### Community 11 - "Sandbox Adapter and Outbox"
Cohesion: 0.22
Nodes (7): SandboxAdapter, SandboxOutbox, prune_sandbox_outbox(), test_prune_sandbox_outbox_keeps_newest_rows(), test_sandbox_adapter_enforces_outbox_cap(), test_sandbox_invalid_mime_recorded(), test_sandbox_writes_outbox_and_never_uses_smtp()

### Community 12 - "Campaign Store Persistence"
Cohesion: 0.22
Nodes (9): create_campaign(), update_campaign(), _pool_kwargs(), api_cancel_campaign(), Campaign, CampaignStatus, test_campaign_store_creates_and_updates(), test_pool_kwargs_are_empty_for_sqlite() (+1 more)

### Community 13 - "Sample CV and OAuth Tests"
Cohesion: 0.15
Nodes (8): build_sample_cv_pdf(), _fake_gmail_service(), _store_oauth_token(), test_oauth_adapter_retries_5xx_errors_with_backoff(), test_oauth_adapter_uses_gmail_v1_with_decrypted_token(), fake_build(), test_sample_cv_is_valid_pdf(), test_cv_parse_uses_deterministic_mock_without_api_key()

### Community 14 - "Company Directory Lookups"
Cohesion: 0.29
Nodes (8): Company, get_all_companies(), get_companies_by_ids(), get_company_by_id(), _to_company(), CompanyModel, SuppressedEmail, test_worker_uses_approved_ai_draft_override()

### Community 17 - "OAuth Token Storage"
Cohesion: 0.23
Nodes (6): OAuthNotConfigured, OAuthTokenStore, OAuthToken, test_fernet_key_required(), test_oauth_token_roundtrip(), test_new_tables_roundtrip()

### Community 22 - "Suppression and Cooldown Tests"
Cohesion: 0.33
Nodes (6): _reset_rate_limiter(), test_api_campaign_start_and_cancel(), test_api_campaign_stream(), test_api_test_email(), test_duplicate_send_blocked_within_cooldown(), test_suppressed_email_filtered_from_campaign()

### Community 24 - "Adapter Factory Selection"
Cohesion: 0.25
Nodes (3): build_adapter(), test_factory_refuses_oauth_when_disabled(), test_factory_selects_oauth_when_enabled_and_password_missing()

### Community 27 - "Fake Gemini Test Double"
Cohesion: 0.33
Nodes (3): _ai_pdf(), _FakeAI, test_cv_parse_endpoint_extracts_and_caches()

## Knowledge Gaps
- **19 isolated node(s):** `cv-email-automation`, `Step 01 - Your Details`, `GET /api/companies`, `POST /api/cv/parse`, `POST /api/ai/draft` (+14 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 245 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **22 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `ParsedCV` connect `AI Extraction and Drafting` to `FastAPI Routes and Lifecycle`, `App Test Suite Harness`, `Fake Gemini Test Double`?**
  _High betweenness centrality (0.030) - this node is a cross-community bridge._
- **Are the 13 inferred relationships involving `run_campaign_worker()` (e.g. with `EmailDeliveryAdapter` and `.close()`) actually correct?**
  _`run_campaign_worker()` has 13 INFERRED edges - model-reasoned connections that need verification._
- **What connects `cv-email-automation`, `Step 01 - Your Details`, `GET /api/companies` to the rest of the system?**
  _19 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `AI Extraction and Drafting` be split into smaller, more focused modules?**
  _Cohesion score 0.0533515731874145 - nodes in this community are weakly interconnected._
- **Why does `SimpleRateLimiter` connect `Rate Limiting Controls` to `Config, Security and Sandbox Tests`?**
  _High betweenness centrality (0.029) - this node is a cross-community bridge._
- **Are the 10 inferred relationships involving `ParsedCV` (e.g. with `MockGeminiClient` and `_build_draft_prompt()`) actually correct?**
  _`ParsedCV` has 10 INFERRED edges - model-reasoned connections that need verification._
- **Should `Web UI and API Surface` be split into smaller, more focused modules?**
  _Cohesion score 0.0505175983436853 - nodes in this community are weakly interconnected._