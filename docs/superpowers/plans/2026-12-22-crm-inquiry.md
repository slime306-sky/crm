# CRM Inquiry Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** CRM-owned customers + inquiry lifecycle (7 stages, 7-call gate, reviewer-approved outcomes) with OMS Sales DAR feeding CRM in-process.

**Architecture:** `os_crm` FastAPI module (own DB today, shared DB later) using `os_acm` in-process for permissions/role levels and `os_acm.services.access.get_current_user` (Auth token verification). OMS imports only `os_crm.integration`. All writes go through CRM services; history is append-only.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy 2 async, Alembic, Pydantic v2, pytest + aiosqlite.

**Spec:** `crm/docs/superpowers/specs/2026-12-22-crm-inquiry-design.md`

## Global Constraints

- Every CRM table, index, constraint name starts with `crm_`; no native PG enum types (String + Python validation).
- CRM alembic `version_table="alembic_version_crm"` (online and offline).
- No FKs across modules; user/employee/DAR ids are plain `Uuid` columns.
- OMS imports only `os_crm.integration` (never `os_crm.model` / `os_crm.services`).
- Integration functions take `session: AsyncSession | None = None`; with a session CRM only flushes.
- Policy version string: `"2026-12-v1"`. Stages: `UCC, UFA, I&M, FFI, OFR, UNG, FFO`. Outcomes: `NA, CFM, LOS, CNL`.
- Eligible call: channel `CALL`, status `COMPLETED`, not voided, not superseded, response set and ≠ `NA`, non-blank remark. Gate = 7.
- Reviewer: `crm.inquiry.review`, reviewer ≠ requester, `get_user_role_level(reviewer) > get_user_role_level(requester)`.
- Error body: `{code, message, field_errors?, missing_tasks?, correlation_id}`.
- Actor identity only from the token.

## Review Focus

1. Concurrent transitions on one inquiry → second loses with 409 (version check), never both applied. Test in Task 5.
2. Same DAR event replayed after OMS commit failure → same receipt, no second customer/inquiry. Test in Task 6.
3. Activities posted to a closed inquiry (DAR or CRM) → rejected, inquiry stays closed. Test in Task 4/6.
4. Inactive master code submitted → 422 validation, not silently stored. Test in Task 2.
5. Product filter on pipeline amount with multi-product inquiry → amount counted once. Test in Task 7.

---

### Task 1: Foundations — models, migration, seed, errors, permissions, test harness

**Files:**
- Create: `crm/os_crm/model/{masters,customer,inquiry,activity,quotation,transition,history,receipt}.py`, `crm/os_crm/core/errors.py`, `crm/os_crm/policy.py`, `crm/alembic/versions/0001_crm_initial.py`, `crm/os_crm/seed_data.py`, `crm/tests/helpers.py`
- Modify: `crm/os_crm/model/__init__.py`, `crm/alembic/env.py`, `crm/os_crm/integration/acm_permissions.py`, `crm/os_crm/main.py`, `crm/tests/conftest.py`
- Test: `crm/tests/test_foundations.py`

**Produces:** models per spec §6 (`LookupValue, Product, Customer, Inquiry, InquiryProduct, Activity, Quotation, QuotationLine, TransitionRequest, HistoryEvent, IngestReceipt`); `CRMError(status_code, code, message, field_errors=None, missing_tasks=None)` + handler registered in `create_app`; `seed_data.LOOKUPS: dict[str, list[str]]`, `seed_data.PRODUCTS`; `tests/helpers.make_env(perms: dict[UUID, list[str]], levels: dict[UUID,int]) -> Env` wiring sqlite CRM + ACM DBs, seeding masters and overriding `get_db`, `get_acm_db`, `get_current_user` (current user switchable via `env.as_user(uid)`).

- [ ] Test: `test_all_tables_prefixed` (every `Base.metadata` table starts with `crm_`), `test_migration_uses_crm_version_table` (run `alembic upgrade head` on temp sqlite file; tables = `alembic_version_crm` + crm_* only; `crm_lookup_values` has RESPONSE `NOT RESPONCED`), `test_permissions_declared` (all `crm.*` names from spec §9 present in `os_acm.integration.permissions._declared_permissions`).
- [ ] Run → fail. Implement. Run → pass.

### Task 2: Masters + customers API

**Files:** `crm/os_crm/services/{access,masters,customers,numbering}.py`, `crm/os_crm/schema/{common,masters,customers}.py`, `crm/os_crm/routes/{masters,customers}.py`; Test `crm/tests/test_customers_masters.py`

**Produces:** `access.require(user_id, perm, acm_db) -> None` (403), `access.has(...) -> bool`; `masters.validate_codes(db, {group: code}) -> None` raising `CRMError(422,"validation",field_errors)` for unknown/inactive; `customers.create_customer(db, data, actor_id, origin) -> Customer`; `numbering.next_number(db, model, prefix, fmt)`.

- [ ] Tests: create/list(search)/read/patch customer with permissions; 403 without; `GET /crm/masters/RESPONSE` lists codes; master deactivate via `PATCH /crm/masters/{group}/{code}` then validating that code → 422 (Review Focus 4).

### Task 3: Inquiries + activities API

**Files:** `crm/os_crm/services/{inquiries,activities,history}.py`, `crm/os_crm/schema/{inquiries,activities}.py`, `crm/os_crm/routes/inquiries.py`; Test `crm/tests/test_inquiries.py`

**Produces:** `inquiries.create_inquiry(db, data, actor_id, origin, source_dar_entry_id=None) -> Inquiry` (UCC/NA, history `created`); `activities.add_activity(db, inquiry, data, reporter_id, origin, dar_entry_id=None, event_id=None) -> Activity` (rejects closed with 409 `inquiry_closed`); `activities.void_activity(...)`, `activities.correct_activity(db, old, data, ...) -> Activity`; `activities.count_eligible_calls(db, inquiry_id) -> int`; `history.record(db, inquiry_id, event_type, actor_id, changes=None, reason=None, ref_id=None)`.

- [ ] Tests: create inquiry via `POST /crm/inquiries` (needs `crm.inquiry.create`); list scoped (own vs `list.all`), filters stage/city/amount range; PATCH rejects `stage`/`outcome` keys (422) and stale `expected_version` (409); add/void activity; eligible-call counting excludes planned, voided, superseded, NA response, blank remark; history endpoint returns every change in order.

### Task 4: Policy engine, quotations, transitions, approvals, reopen

**Files:** `crm/os_crm/policy.py` (fill), `crm/os_crm/services/{quotations,transitions}.py`, `crm/os_crm/schema/transitions.py`, `crm/os_crm/routes/transitions.py`; Test `crm/tests/test_transitions.py`

**Produces:** `policy.EDGES: dict[tuple[str,str], EdgeRule]`, `policy.evaluate(db, inquiry, target, evidence) -> list[str]` (missing task ids); `transitions.request_transition(db, acm_db, inquiry_id, req, actor_id) -> (TransitionRequest, applied: bool)`; `transitions.decide(db, acm_db, request_id, approve, reason, actor_id)`; `transitions.reopen(...)`; `GET /crm/inquiries/{id}/requirements`.

Missing task ids: `eligible_calls_7`, `followup_activity`, `appointment_at`, `contact_confirmed`, `meeting_completed`, `requirement`, `next_action`, `product_lines`, `sent_quotation`, `negotiation_reason`, `discussion`, `offer_acknowledged`, `final_quotation_id`, `agreed_terms`, `order_reference`, `confirmed_amount`, `approval_evidence`, `reason_code`, `closure_remark`.

- [ ] Tests: 6 calls → 422 with `eligible_calls_7`; 7 calls + email follow-up → 200 UFA; disallowed edge (UCC→OFR) → 422 `edge_not_allowed`; full path to FFO with quotation; CFM → 202 pending, self-approve 403, equal level 403, higher level approve → outcome CFM, closed_at set; stale approval after other change → 409 STALE; LOS from UCC needs 7 calls + reason + remark; second pending → 409; closed inquiry transition → 409; reopen needs permission, resets outcome NA; NOT INTERESTED response doesn't close.

### Task 5: Concurrency + version safety

**Files:** Modify `crm/os_crm/services/transitions.py`; Test `crm/tests/test_transitions.py`

- [ ] Test `test_two_requests_same_version_one_wins`: two transition requests with same `expected_version` → first 200, second 409 `stale_version`. Uses `SELECT ... FOR UPDATE` (no-op on sqlite) + version compare-and-set `UPDATE ... WHERE version = :v`.

### Task 6: Integration interface (OMS-facing)

**Files:** `crm/os_crm/integration/{__init__,events}.py`, `crm/os_crm/services/ingest.py`; Test `crm/tests/test_integration.py`

**Produces (exact, spec §8):** `search_customers`, `get_customer`, `get_masters`, `ingest_dar_sales(event: DarSalesEvent, *, session=None, acm_session=None) -> IngestResult`, `ingest_dar_correction(event: DarCorrectionEvent, ...)`, `void_dar_activity(event: DarVoidEvent, ...)`, `CRMIngestRejected(code, message, field_errors=None)`. `IngestResult(inquiry_id, customer_id, activity_id, stage, outcome, replayed: bool)`. Payload hash = sha256 of canonical JSON of event minus `event_id`.

- [ ] Tests: new lead creates customer+inquiry+activity; replay same event → `replayed=True`, still 1 inquiry; same id different payload → `event_conflict`; old lead attaches to latest open inquiry; none → `no_open_inquiry`; non-owner → `not_inquiry_owner`, owner-with-manage.all OK; closed → `inquiry_closed`; bad code → `validation`; with `session=` given nothing is committed (rollback leaves zero rows); ingest never changes stage.

### Task 7: Reports

**Files:** `crm/os_crm/services/reports.py`, `crm/os_crm/routes/reports.py`; Test `crm/tests/test_reports.py`

- [ ] `GET /crm/reports/inquiries?group_by=stage|owner|source|city|application_type|product&date_from&date_to&product_id` returns `{groups:[{key,count,estimated_amount}], confirmed_value, conversion:{cfm,los,cnl,denominator,rate}, aging:[{stage,bucket,count}], activity:[{reporter_id,completed_calls,eligible_calls,followups_due,followups_overdue,responses:{code:n},stage_changes}]}`. Scoped to own unless `crm.report.read.all`.
- [ ] Tests: counts by stage; multi-product inquiry under product filter counted once in amount (Review Focus 5); conversion denominator; aging buckets; scope.

### Task 8: OMS rework

**Files:** Modify `oms/os_oms/model/{dar,__init__}.py`, delete `oms/os_oms/model/customer.py`, modify `oms/os_oms/schema/dar.py`, `oms/os_oms/services/{dar,expenses}.py`, `oms/os_oms/routes/dar.py`, `oms/os_oms/integration/acm_permissions.py`, `oms/pyproject.toml`; Create `oms/alembic/versions/0016_oms_crm_customers.py`; Tests `oms/tests/test_dar.py`, `oms/tests/test_expenses.py`, `testsprite_tests/TC007_*.py`.

- [ ] OMS tests override CRM: point `os_crm.core.database.SessionFactory` at sqlite in tests (monkeypatch) and seed masters.
- [ ] Tests: new-lead DAR → CRM customer+inquiry, DAR stores `crm_inquiry_id`, `customer_id`; CRM rejection → 422 and no DAR row; `Idempotency-Key` replay returns same DAR; PATCH with `lead_type`/`customer_id` → 422; PATCH activity field → CRM correction; delete intake DAR → 409, delete follow-up DAR → CRM activity voided; `/oms/dar/customers` gone (404/405); expense from DAR no longer fills area/city.
- [ ] Migration 0016: delete sales DAR rows (+ detail rows), drop FK and `customers`, add columns.

### Task 9: Deployment wiring + docs

**Files:** `db_init/01-init.sql`, `docker-compose.yml`, `crm/.env.example`, `crm/README.md`, `crm/api_contract.md`, `oms/.env.example` (if present).

- [ ] Add `CREATE DATABASE crm;`, `lets-crm` service, OMS `CRM_DATABASE_URL`; README + API contract; full test suites green for crm and oms.
