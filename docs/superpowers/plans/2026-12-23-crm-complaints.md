# CRM Complaint Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add complaint tickets to the CRM module: categories, fair auto-assignment, four gated
phases with a customer-feedback closure gate, attachments, history, customer view and analytics.

**Architecture:** A complaints section inside `os_crm` following the inquiry layout (model /
schema / services / routes), sharing customers, products, CFM inquiries, ACM checks, errors and
the lenient-input helpers. Routing serializes on the single settings row (`SELECT … FOR UPDATE`).

**Tech Stack:** FastAPI, SQLAlchemy 2 async, Alembic, Pydantic v2, pytest + aiosqlite, ruff.
New dependency: `python-multipart` (uploads).

**Spec:** `docs/superpowers/specs/2026-12-23-crm-complaints-design.md` (read it; this plan
argues from it). Section refs below (§n) point there.

## Global Constraints

- All tables/indexes/constraints prefixed `crm_` via the existing naming convention; new tables
  `crm_complaint*`. No FKs to other modules; user IDs are plain `Uuid` columns.
- No native PG enums: `String` + `CheckConstraint`.
- Alembic revision `0002_crm_complaints`, `down_revision = "0001_crm_initial"`, version table
  `alembic_version_crm`, full downgrade, seed frozen inside the migration (like `0001`).
- Error body/status rules as existing CRM: 403 forbidden, 404 not_found, 409 stale_version /
  conflict codes, 422 validation / `transition_incomplete` with `missing_tasks`.
- Every mutating ticket call takes `expected_version`; ticket uses `version_id_col`.
- Codes and phases go through `os_crm/normalize.py` (lenient input).
- Run from `crm/`: tests `../.venv/Scripts/python.exe -m pytest -q -p no:warnings`, lint
  `../.venv/Scripts/python.exe -m ruff check os_crm tests scripts` and `ruff format`.
- Commit after each task: `git add <files> && git commit -m "<msg>"` with the trailer
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Pushing happens only in Task 9.

## Review Focus

1. Concurrent creation: two tickets created back to back must go to different handlers when
   their open counts tie (counts re-read under the lock) — test in Task 3.
2. A sale whose inquiry is reopened and its line deleted: the ticket still loads, shows the
   snapshot, and the CREATE→PROBLEM gate fails with `sale_not_confirmed` — test in Task 4.
3. Feedback with `received_at` in the future, or recorded outside FEEDBACK phase → 422 — Task 5.
4. Attachment whose bytes are not an allowed type but named `.jpg` → 422; download of a removed
   attachment → 404; a user who cannot read the ticket → 403 — Task 6.
5. Category switched to one the current owner is not eligible for, without a new owner → ticket
   becomes unassigned and cannot move forward until assigned — Task 4.

---

### Task 1: Schema foundation — models, seed, migration, permissions, test harness

**Files:**
- Create: `os_crm/model/complaint.py`
- Modify: `os_crm/model/__init__.py`, `os_crm/seed_data.py`,
  `os_crm/integration/acm_permissions.py`, `pyproject.toml` (add `python-multipart>=0.0.9`),
  `tests/helpers.py` (seed complaint rows; add new perms to `ALL_PERMS`)
- Create: `alembic/versions/0002_crm_complaints.py`
- Test: `tests/test_complaint_foundation.py`

**Interfaces:**
- Produces (models, §6): `ComplaintCategory`, `ComplaintCategoryProduct`, `ComplaintHandler`,
  `ComplaintCategoryHandler`, `ComplaintSettings` (single row `id=1`), `Complaint`,
  `ComplaintAssignment`, `ComplaintFeedback`, `ComplaintHistory`, `ComplaintAttachment`.
  Constant classes: `ComplaintType(PRODUCT, SALES)`, `ProductScope(ALL, MAPPED)`,
  `Phase(CREATE, PROBLEM, SOLUTION, FEEDBACK)`, `TicketStatus(OPEN, CLOSED)`,
  `AssignmentMode(AUTO, MANUAL, UNASSIGNED)`, `FeedbackStatus(PENDING, RECEIVED)`.
  `Complaint` columns exactly per §6 plus snapshot columns `sale_inquiry_no`,
  `sale_line_product_id`, `sale_line_quantity`, `sale_line_unit`; `sale_line_id` FK
  `crm_inquiry_products.id ondelete="SET NULL"`; `sale_id` FK `crm_inquiries.id RESTRICT`;
  `__mapper_args__ = {"version_id_col": version}`.
- Produces (seed): `seed_data.COMPLAINT_CATEGORIES` (the seven rows of §6),
  `LOOKUPS["COMPLAINT_CHANNEL"] = ["PHONE", "EMAIL", "IN PERSON", "WHATSAPP", "VISIT", "OTHER"]`,
  `complaint_category_rows()`, `settings_row()`; `LookupGroup.COMPLAINT_CHANNEL` added to `ALL`.
- Produces (ACM): the 12 `crm.complaint.*` permissions of §9.

- [ ] **Step 1: Write failing tests** `test_tables_are_crm_prefixed` (every table/index/constraint
  name in `Base.metadata` for `crm_complaint*` starts with `crm_`), `test_seeded_categories`
  (seven codes, `OTHER.requires_sale is False`, types per §6),
  `test_settings_row_defaults_on`, `test_complaint_permissions_declared` (12 names parsed from
  `acm_permissions.py` via `os_acm.services.permissions.load_permission_config`).
- [ ] **Step 2: Run** `pytest tests/test_complaint_foundation.py -q` → FAIL (import errors).
- [ ] **Step 3: Implement** models, seed, permissions; extend `make_env` to insert
  `complaint_category_rows()` and `settings_row()`.
- [ ] **Step 4: Write migration** `0002_crm_complaints` by autogenerate against a scratch SQLite
  DB, then hand-add: frozen seed (categories, COMPLAINT_CHANNEL lookups, settings row), partial
  unique index `crm_complaint_assignments_active_key` on `complaint_id WHERE ended_at IS NULL`
  (`postgresql_where`), and downgrade (drop tables, delete the lookup rows).
- [ ] **Step 5: Verify** tests PASS; `alembic upgrade head --sql` renders PostgreSQL SQL for
  `0001`→`0002` with no error (set `CRM_DATABASE_URL=postgresql://x/y`).
- [ ] **Step 6: Commit** "Add complaint schema, seed and permissions".

### Task 2: Categories, handler profiles and settings API

**Files:**
- Create: `os_crm/schema/complaints.py` (category/handler/settings schemas now; ticket schemas
  added in Task 4), `os_crm/services/complaint_config.py`, `os_crm/routes/complaint_config.py`
- Modify: `os_crm/routes/__init__.py`, `os_crm/main.py` (include router)
- Test: `tests/test_complaint_config.py`

**Interfaces:**
- Consumes: Task 1 models; `routes.deps.perm`, `user_id_of`; `normalize.normalize_code`.
- Produces:
  - `services.complaint_config.lock_routing(db) -> ComplaintSettings` (row `FOR UPDATE`; every
    later task that changes workload calls it first).
  - `eligible_handlers(db, acm_db, category_id) -> list[UUID]` (§8 eligibility incl.
    `check_permission(acm_db, uid, "crm.complaint.handle")`).
  - `is_eligible(db, acm_db, category_id, user_id) -> bool`.
  - Routes: `GET/POST /crm/complaint-categories`, `GET/PATCH /crm/complaint-categories/{id}`
    (body may carry `product_ids: list[UUID]`, `handler_ids: list[UUID]` — replaces mappings;
    removed handler mappings set `is_active=false`), `GET/PATCH /crm/complaint-settings`
    (`{auto_assignment_enabled, expected_version}`), `GET /crm/complaint-settings/handlers`,
    `PUT /crm/complaint-settings/handlers/{user_id}` (`{display_name?, is_available,
    assignment_sequence}`; duplicate sequence → `409 duplicate_sequence`).
  - Permissions: categories write `crm.complaint.category.manage`; settings/handlers write
    `crm.complaint.settings.manage`; reads need any authenticated user (categories) /
    `crm.complaint.assign` or `settings.manage` (handlers, settings).

- [ ] **Step 1: Failing tests** `test_category_crud_and_mappings` (create `code="noise issue"` →
  stored `NOISE ISSUE`; MAPPED scope with product_ids; deactivate; duplicate code 409),
  `test_settings_toggle_is_versioned` (stale version 409; history-less but `updated_by` set),
  `test_handler_profiles_unique_sequence`, `test_eligibility_rules` (unavailable / inactive
  mapping / no `crm.complaint.handle` → excluded), `test_config_permissions` (sales gets 403 on
  writes).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Test env users gain complaint perms: add fixtures users
  `h1`, `h2`, `h3` (handlers, level 5, `crm.complaint.handle` + read/list), `intake`
  (`crm.complaint.create`, read, list), `cmanager` (level 10, all complaint perms) in
  `tests/conftest.py`.
- [ ] **Step 4: Run** → PASS. **Step 5: Commit** "Add complaint categories, handlers and settings".

### Task 3: Routing engine

**Files:**
- Create: `os_crm/services/complaint_routing.py`
- Test: `tests/test_complaint_routing.py`

**Interfaces:**
- Consumes: `lock_routing`, `eligible_handlers`.
- Produces:
  - `@dataclass Candidate(user_id, open_count, resolved_count, sequence)`.
  - `rank(db, acm_db, category_id) -> list[Candidate]` sorted
    `(open_count, -resolved_count, sequence)`; counts per §8 (open = `status=OPEN` assigned to
    user, any category; resolved = `status=CLOSED`, same category, `credited_employee_id=user`).
  - `assign(db, complaint, *, employee_id, mode, actor_id, reason, ranking=None) -> None`
    (ends active assignment row, writes new row with snapshot, sets ticket fields, appends
    history `assigned`/`reassigned`); `unassign(db, complaint, actor_id, reason)`.
  - `auto_route(db, acm_db, complaint, actor_id) -> list[Candidate]` (caller holds the lock;
    assigns top or unassigns; returns snapshot).
- [ ] **Step 1: Failing tests** (build tickets directly with the models):
  `test_fewest_open_wins` (4/2/6 → h2), `test_tie_breaks_on_resolved_in_category` (4/2/2 with
  h2 85-style higher credited closures → h2; resolutions in another category do not count),
  `test_tie_breaks_on_sequence`, `test_ineligible_excluded_even_with_zero_open`,
  `test_transfer_earns_no_credit`, `test_back_to_back_routing_rebalances` (two routes in a row
  with all at 0 → two different handlers), `test_no_candidates_leaves_unassigned`.
- [ ] **Step 2–4:** run FAIL → implement → PASS. **Step 5: Commit** "Add complaint routing".

### Task 4: Tickets — create, read, list, edit, assign

**Files:**
- Modify: `os_crm/schema/complaints.py`, `os_crm/services/numbering.py`
  (`next_complaint_no(db) -> "CMP-000001"`), `os_crm/services/access.py` (complaint helpers)
- Create: `os_crm/services/complaints.py`, `os_crm/services/complaint_history.py`,
  `os_crm/routes/complaints.py`
- Test: `tests/test_complaints.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `complaint_history.record(db, complaint_id, event_type, actor_id, *, changes=None,
    reason=None)` and `list_history(...)` (mirror `services/history.py`).
  - `access.can_read_complaint(acm_db, uid, c)`, `require_read_complaint`,
    `require_work_complaint` (assignee with `handle`, or `manage.all`),
    `can_edit_intake` (creator while `phase=CREATE`, or `manage.all`).
  - `services.complaints.validate_links(db, *, customer_id, category, sale_id, sale_line_id,
    product_id) -> dict` returning snapshot fields; raises 422 with `field_errors` for:
    inactive/unknown customer, sale not CFM (`sale_not_confirmed`), sale of other customer,
    line not in sale, product ≠ line product, product outside MAPPED scope, PRODUCT category
    without product, sale required but neither `sale_id` nor `missing_sale_reason`.
  - `create_complaint(db, acm_db, payload, actor_id, idempotency_key) -> (Complaint, routing)`;
    `update_complaint(...)` (phase-scoped fields per §7; category change revalidates owner);
    `load_complaint(db, id)`.
  - Routes: `POST/GET /crm/complaints`, `GET/PATCH /crm/complaints/{id}`,
    `POST /crm/complaints/{id}/assign`, `GET /crm/complaints/{id}/assignments`,
    `POST /crm/complaint-settings/reroute-unassigned`. Create response =
    `ComplaintResponse` + `routing: {mode, assigned_employee_id, candidates}`.
- [ ] **Step 1: Failing tests:** `test_create_auto_assigns_and_numbers` (CMP-000001, mode AUTO,
  history `created`+`assigned`), `test_switch_off_leaves_unassigned`,
  `test_manual_owner_needs_assign_permission_and_eligibility` (works ON and OFF; ineligible →
  422 `invalid_assignee`; intake without `assign` naming an owner → routed normally),
  `test_idempotent_create` (same key → same ticket; different payload → 409
  `idempotency_conflict`), `test_link_validation` (each 422 case listed above),
  `test_sale_snapshot_survives_line_deletion` (reopen the CFM inquiry via API, replace its
  products; ticket GET still shows snapshot, `sale_line_id` null),
  `test_creator_edits_intake_in_create_only`, `test_category_change_revalidates_owner`,
  `test_reassign_needs_reason_and_updates_workload`, `test_list_scopes_and_filters`
  (own vs `list.all`; `unassigned=true`; `phase=create` lenient),
  `test_reroute_backlog_requires_switch_on`, `test_stale_version_409`.
  Helper `make_cfm_sale(env) -> (customer_id, inquiry_id, line_id, product_id)` goes in
  `tests/helpers.py` (walk an inquiry to CFM with the existing helpers).
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** "Add complaint tickets and assignment".

### Task 5: Lifecycle — transitions, feedback, reopen, history

**Files:**
- Create: `os_crm/services/complaint_lifecycle.py`
- Modify: `os_crm/routes/complaints.py`, `os_crm/schema/complaints.py`, `os_crm/normalize.py`
  (`normalize_phase`: `problem`→`PROBLEM`, `create`, `solution`, `feedback`)
- Test: `tests/test_complaint_lifecycle.py`

**Interfaces:**
- Produces: `transition(db, acm_db, c, target_phase, actor_id, reason, expected_version,
  solution_by=None)`, `record_feedback(db, c, payload, actor_id)`, `reopen(db, c, actor_id,
  reason, expected_version)`; each takes the routing lock when workload/credit changes (close,
  reopen). Gates exactly per §7 table; missing items → `422 transition_incomplete` with task ids
  `owner`, `sale`, `sale_line`, `product`, `problem_notes`, `root_cause`, `solution_details`,
  `resolution_communicated_at`, `reason`.
  Routes: `POST /crm/complaints/{id}/transitions` (`{target_phase, reason?, solution_by?,
  expected_version}`), `POST /feedback`, `POST /reopen`, `GET /history`, `GET /feedback`.
- [ ] **Step 1: Failing tests:** `test_happy_path_to_closed` (credited to `solution_by`, history
  events in order), `test_cannot_enter_problem_without_owner_or_sale`,
  `test_gates_list_missing_tasks`, `test_unaccepted_feedback_returns_to_problem` (cycle 2,
  cycle-1 feedback and solution retained in feedback list/history),
  `test_negative_rating_but_accepted_closes`, `test_feedback_only_in_feedback_phase`,
  `test_future_received_at_rejected`, `test_back_to_problem_needs_reason`,
  `test_reopen_permission_and_credit_removed_until_reclosed`, `test_closed_ticket_rejects_edits`,
  `test_close_and_reopen_change_workload_immediately`.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** "Add complaint lifecycle and feedback".

### Task 6: Attachments

**Files:**
- Create: `os_crm/services/complaint_files.py` (port of the content-type detection and storage
  parts of `oms/os_oms/utils/uploads.py`, images + PDF only, 10 MB)
- Modify: `os_crm/core/config.py` (`upload_dir: Path = Field("/app/uploads",
  validation_alias="CRM_UPLOAD_DIR")`), `os_crm/routes/complaints.py`
- Test: `tests/test_complaint_attachments.py` (uses `tmp_path` + monkeypatched `settings.upload_dir`)

**Interfaces:**
- Produces: `POST /crm/complaints/{id}/attachments` (multipart `file`, OPEN tickets only, worker
  rights), `GET …/attachments`, `GET …/attachments/{aid}` (download, read rights),
  `DELETE …/attachments/{aid}` (uploader or `manage.all`; sets `removed_at/by`, file kept).
- [ ] **Step 1: Failing tests:** `test_upload_list_download_png`, `test_spoofed_type_rejected`,
  `test_too_large_rejected`, `test_closed_ticket_rejects_upload`, `test_removed_is_hidden_and_404`,
  `test_attachment_access_control`.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** "Add complaint attachments".

### Task 7: Customer complaint history and analytics

**Files:**
- Create: `os_crm/services/complaint_reports.py`
- Modify: `os_crm/routes/customers.py` (`GET /crm/customers/{id}/complaints`),
  `os_crm/routes/reports.py` (`GET /crm/reports/complaints`)
- Test: `tests/test_complaint_reports.py`

**Interfaces:**
- Produces: `build_complaint_report(db, *, group_by, filters, scope_user_id|None)` returning
  `{groups:[{key,label,created,open,closed,avg_resolution_hours,median_resolution_hours,
  avg_closure_hours,median_closure_hours,feedback_count,avg_rating,rating_count,
  acceptance_rate}], workload:[{employee_id,open}], unassigned_open, recurring:[{product_id,
  category_id,count}]}` per §11; medians computed in Python over the filtered rows.
- [ ] **Step 1: Failing tests:** `test_customer_history_scoped` (intake sees own tickets;
  `list.all` sees all; includes closed; snapshot refs), `test_report_counts_distinct_tickets`
  (reopened ticket counted once, latest closure used), `test_report_groupings_and_scope`
  (`report` vs `report.all`), `test_workload_and_unassigned`.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** "Add complaint history view and reports".

### Task 8: Fallbacks, docs and demo seed

**Files:**
- Modify: `os_crm/main.py` (`_UNPREFIXED` += `complaints`, `complaint-categories`,
  `complaint-settings`), `api_contract.md`, `README.md`, `scripts/seed_demo.py`,
  `tests/test_fallbacks.py`
- [ ] **Step 1: Failing test** `test_complaint_paths_without_crm_segment`.
- [ ] **Step 2:** implement; docs: complaint routes, permissions, lifecycle and routing rules.
- [ ] **Step 3: Seed script** gains `ROLE_PERMISSIONS` complaint grants (sales/ops: create, read,
  list, handle; field: create, read, list; hr: read, list.all, report.all; manager: all complaint
  perms) and a `complaints()` scenario block: configure handlers (sales, ops, manager with
  sequences 1–3) and category mappings; create tickets for CFM sales from the bulk data
  (auto-routed, manual, switch OFF unassigned then reroute), run every phase, an unaccepted loop,
  a reopen, attachments (small generated PNG), every category, report calls, and the permission
  and validation negatives. Each call is a check, as today.
- [ ] **Step 4:** full suite + ruff PASS. **Step 5: Commit** "Document complaints and extend demo seed".

### Task 9: Deploy and verify on the server

Outward-facing; the user has asked for push + deploy as part of the job (spec §13). Ask before
any step the harness blocks.

- [ ] **Step 1:** `git push origin main` (repo `slime306-sky/crm`).
- [ ] **Step 2:** ACM: `PATCH /access-control/services/{crm id}` `permission_config_path` → raw
  GitHub URL of `os_crm/integration/acm_permissions.py` at the new commit, then
  `POST /services/{id}/synchronize`; expect the 12 `crm.complaint.*` names listed.
- [ ] **Step 3:** server: copy the code to `/home/office/lets-backend/crm` (back up first), add
  `CRM_UPLOAD_DIR=/app/uploads` and a named volume `crm_uploads:/app/uploads` to `lets-crm` in the
  server compose (and the workspace `docker-compose.yml`), `docker compose build lets-crm && up -d`;
  logs show `0002` applied and startup complete.
- [ ] **Step 4:** run `scripts/seed_demo.py --grant-roles` against the server with the test
  accounts; expect 0 failed. Report counts (tickets by phase/status, unassigned, closed).
