# CRM Inquiry Management — Design

Date: 2026-12-22 · Status: approved approach, design for review
Source brief: "CRM Inquiry Management — technical implementation specification v1.0 draft" (user-supplied).

## 1. Intent

Sales employees log Sales DARs in OMS. Every sales lead must become a CRM-owned **inquiry**
that moves through a verified seven-stage lifecycle until a reviewer-approved order outcome
(confirm / lose / cancel). CRM becomes the single owner of **customers**, inquiries, activities,
quotations, outcomes and history. OMS keeps the DAR as the employee's daily report but holds no
customer data.

The modules are separate services today, but the end goal is **one hosted FastAPI app on one
Postgres database**. Hard requirement from the user: *when the modules are combined, CRM must not
cause problems.* Every design choice below is checked against that.

## 2. Goals, non-goals, anti-goals

Goals (this round):
- CRM backend: customers, inquiries, activities, quotations, transitions + approvals, outcomes,
  reopen, masters, history, list/filter/report APIs, ACM permissions, tests, migrations.
- OMS rework: Sales DAR gets its customers from CRM and pushes every sales DAR into CRM
  in-process; OMS customers table/routes removed; expenses stop reading customer data.
- Wiring: Auth (token verification) and ACM (permissions + role levels) exactly as OMS does it;
  docker-compose service + database.

Non-goals (this round): any UI; notification/outbox delivery and reminder scheduler; admin
editing of the transition policy at runtime (policy is versioned code); geographic hierarchy
masters; currency conversion; reports beyond those in §9.

Anti-goals (failure even if it "works"):
- Anything that collides when all modules share one database (table names, enum type names,
  alembic version table, global metadata).
- OMS (or any caller) able to change inquiry stage/outcome/master fields directly.
- Silent loss or duplication of DAR events; history that can be edited or deleted.
- A `NOT INTERESTED` response or a reviewer approval bypassing the seven-call gate.

## 3. Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| A. HTTP integration API + service token + OMS outbox/retry (brief's design) | Correct for distributed services; all of it becomes dead weight in a monolith | Rejected — conflicts with monolith goal |
| B. OMS imports `os_crm` and calls a public Python interface in-process | Matches how OMS already uses `os_auth`/`os_acm`; becomes a single DB transaction after merge | **Chosen** |
| C. Pure async queue from OMS to CRM | Simpler OMS, but rejections surface late and customer data sits in OMS | Rejected |

## 4. Decisions made with the user

1. Scope: CRM backend + OMS hook. No UI.
2. OMS ↔ CRM: in-process Python calls (approach B). No HTTP, no service token between modules.
3. **CRM owns customers.** OMS has no customer table; OMS DAR picks/creates customers via CRM.
4. Existing OMS customer data: **start fresh** (no migration of rows).
5. Expenses are employee-only and unrelated to CRM: remove customer-derived auto-fill
   (`call_name`, `area`, `city`) from expenses.
6. DAR → inquiry mapping: **new lead = new customer + new inquiry; old lead = the customer's
   latest open inquiry** (reject if none).
7. Reviewer rule: `crm.inquiry.review` **and** ACM role level strictly above the requester's,
   no self-approval (same rule as OMS expense approval).
8. Early closure LOS/CNL allowed from **any active stage**, always reviewer-approved; from UCC
   the seven-call gate still applies.
9. Reopen: built, gated by `crm.inquiry.reopen`.
10. Direct CRM inquiry creation: built, gated by `crm.inquiry.create`.
11. Environment is dev-only (not hosted): existing sales DAR rows are deleted in the OMS
    migration; linked expenses losing their DAR link is accepted.
12. Customers are visible to everyone with `crm.customer.list` (shared master). An old-lead DAR is
    accepted only if the reporter owns the customer's latest open inquiry, or has
    `crm.inquiry.manage.all`; otherwise `CRMIngestRejected("not_inquiry_owner")`.
13. Clean API break: sales DAR takes codes only; `/oms/dar/customers*` removed; no backward
    compatibility layer. TestSprite TC007 and `oms/tests/test_dar.py` are updated.

### Builder calls (made by the designer, correctable)
- **DAR edit scope:** after creation, `lead_type`, `customer_id` and new-lead customer details
  are locked (PATCH returns 422 if they're sent). Only activity fields (codes, channel,
  execution_status, remark, occurred/followup times) are correctable; each correction goes to
  CRM as a superseding activity. Requirement/customer edits are done in CRM.
- **Required DAR fields:** `channel`, `execution_status`, `activity_code`, `response_code`
  required; `type_code`, `location_code`, `category_code`, `followup_action_code` optional
  (default `NA`); new lead also requires `source_code`, `application_type_code` and customer
  `name`. `remark` optional, but an activity without it never counts toward the call gate.
- **Idempotency key:** `POST /oms/dar/sales` accepts optional `Idempotency-Key` header; the CRM
  `event_id` is that key if given, else the DAR id. A retry with the same key returns the
  existing DAR/receipt instead of duplicating.
- **State aging:** for open inquiries, `now - stage_entered_at` in days, grouped by stage with
  buckets 0–7, 8–30, 31–90, 90+ days.
- **Activity performance:** per reporter and period: completed calls, eligible calls, follow-ups
  due and overdue (`followup_due_at < now` with no later completed activity), counts by
  `response_code`, and stage changes applied.
- **Product units:** every seeded product allows all four units until the business restricts it.

## 5. Monolith-safety rules (binding)

- All CRM tables are prefixed `crm_`. All named DB enums/constraints/indexes are prefixed `crm_`.
  Prefer `String` columns + Python validation over native PG enum types (avoids global type names).
- CRM alembic uses its own version table: `version_table="alembic_version_crm"` in both online and
  offline `context.configure(...)`.
- CRM keeps its own `Base`/`MetaData`; no imports of OMS models. Cross-module references
  (employee/user IDs, DAR IDs) are plain UUID columns, **no foreign keys across modules**.
- Public interface for other modules lives only in `os_crm/integration/` (see §8). OMS must not
  import `os_crm.model` or `os_crm.services` directly.
- Every integration function takes an optional `session: AsyncSession | None`. If given, CRM
  flushes into the caller's transaction and does not commit; if not, CRM opens its own session
  from `SessionFactory` and commits. Today OMS calls without a session; after the merge OMS
  passes its session and the DAR + CRM writes become atomic.
- Routes stay under `/crm/...`; router tags `crm-*`.
- Config only reads `CRM_*`-prefixed settings (plus shared `APP_ENV`).
- Out of scope but noted for the merge (pre-existing, not CRM's): ACM, OMS and TMS all use the
  default `alembic_version` table, and some generic table names (`services`, `permissions`,
  `audit_logs`, `tasks`) may clash. These need fixing before combining.

## 6. Data model (CRM database, PostgreSQL; SQLite in tests)

Conventions: UUID PKs, `created_at/updated_at` UTC (existing `TimestampMixin`), `Numeric(14,2)`
for money, `currency` `String(3)` default `INR`, explicit nullability.

**Masters**
- `crm_lookup_values` — `group` (TYPE, LOCATION, CATEGORY, ACTIVITY, FOLLOWUP_ACTION, RESPONSE,
  SOURCE, APPLICATION_TYPE, UNIT, CLOSE_REASON, CHANNEL), `code`, `label`, `sort_order`,
  `is_active`. Unique (`group`, `code`). Seeded by migration with the brief's values verbatim
  (source spellings kept as codes; labels can be corrected later). `NA` is seeded but is never a
  valid value where the field is required.
  Seed values (code = source value verbatim):
  - TYPE: NA, NEW, RUNNING
  - LOCATION: NA, LOCAL, OUTSIDE
  - CATEGORY: NA, MARKETING, SALES, SERVICE, TRAINING, ACCOUNT, OTHER
  - ACTIVITY: NA, IDEAL, DEMO, FIELD VISIT, SITE INSPECTION, INSTALLATION, EXEBITION, COMPAINT,
    WORK AT OFFICE, PAYMENT COLLECTION, OTHER
  - FOLLOWUP_ACTION: NA, CALL, WHATSAPP / MSG, EMAIL, FORMAL VISIT, SCHEDUAL MEETING
  - RESPONSE: NA, COLD, WARM, HOT, NOT INTERESTED, NOT RESPONCED
  - SOURCE: NA, SELF GENERATED, AFILIATED, REFERENCED-SELF, REFERENCED-AFF, OFFICE DATA,
    COLLEAGUE'S CALL
  - APPLICATION_TYPE: NA, RECIDENTIAL, COMMERCIAL, AGRICULTURE, INDUSTRIAL, GOVERNMENT
  - CLOSE_REASON (shared by LOS and CNL): COST, SERVICE, DELIVERY TIMMING, FINANCE,
    NOT INTERESTED, GOES TO OTHER PRODUCT, SATISFACTION
  - UNIT: NOS, SET, INCH, INCHES
  - CHANNEL: CALL, WHATSAPP_MSG, EMAIL, VISIT, MEETING
- `crm_products` — `name`, `duty` (LOW/MEDIUM/HEAVY DUTY), `is_active`; allowed units stored as
  a JSON list of UNIT codes. Seed AAA/BBB/CCC.
- CHANNEL (new, proposed by brief): CALL, WHATSAPP_MSG, EMAIL, VISIT, MEETING.
- Units: NOS, SET, INCH, INCHES (both kept as source aliases).

**Core**
- `crm_customers` — `customer_no` (unique, `CUS-000001`), `name`, `contact_person`, `phone`,
  `email`, `area`, `city`, `state`, `country`, `site_address`, `customer_type`, `remark`,
  `is_active`, `created_by` (user UUID), `origin` (DAR|CRM). No dedup in this round.
- `crm_inquiries` — `inquiry_no` (unique, `INQ-YYYY-00001`), `customer_id` FK, `owner_id`
  (user UUID), `origin` (DAR|CRM), `source_code`, `application_type_code`, site `area/city/state/
  country`, `requirement`, `estimated_amount`, `currency`, `stage` (UCC…UNG), `stage_entered_at`,
  `outcome` (NA|CFM|LOS|CNL), `closed_at`, `closed_by`, `close_reason_code`, `closure_remark`,
  `order_reference`, `confirmed_amount`, `policy_version`, `version` (int, optimistic lock),
  `source_dar_entry_id` (nullable UUID). Indexes: stage, outcome, owner_id, customer_id,
  created_at, city/state, estimated_amount.
- `crm_inquiry_products` — `inquiry_id`, `product_id`, `quantity`, `unit_code`.
- `crm_inquiry_activities` — `inquiry_id`, `origin` (DAR|CRM), `dar_entry_id` (nullable),
  `event_id` (nullable), `reporter_id`, `channel`, `execution_status` (PLANNED|COMPLETED),
  `type_code`, `location_code`, `category_code`, `activity_code`, `followup_action_code`,
  `response_code`, `remark`, `occurred_at`, `followup_due_at`, `is_voided`, `voided_reason`,
  `supersedes_id` (self FK, for corrections), `superseded_by_id`. Index (`inquiry_id`,
  `occurred_at`).
- `crm_quotations` — `inquiry_id`, `version` (int, unique per inquiry), `amount`, `currency`,
  `status` (DRAFT|SENT|SUPERSEDED|ACCEPTED), `sent_at`, `sent_evidence` (text/ref), `created_by`.
- `crm_quotation_lines` — `quotation_id`, `product_id`, `quantity`, `unit_code`, `unit_price`,
  `line_total`.
- `crm_transition_requests` — `inquiry_id`, `from_stage`, `target_stage` or `target_outcome`,
  `kind` (STAGE|OUTCOME|REOPEN), `evidence` (JSON), `reason`, `requested_by`,
  `requested_at`, `expected_version`, `policy_version`, `status`
  (APPLIED|PENDING|APPROVED|REJECTED|STALE), `decided_by`, `decided_at`, `decision_reason`,
  `missing_tasks` (JSON).
- `crm_inquiry_history` — append-only: `inquiry_id`, `event_type`, `actor_id`, `occurred_at`,
  `ingested_at`, `reason`, `changes` (JSON before/after), `ref_id`. No update/delete code paths.
- `crm_ingest_receipts` — `event_id` (unique), `payload_hash`, `kind` (INTAKE|ACTIVITY|
  CORRECTION|VOID), `result` (JSON: inquiry_id, customer_id, activity_id, stage, outcome),
  `created_at`. Gives idempotency for DAR events.

## 7. Lifecycle, gates and approvals

Stages (codes verbatim): UCC, UFA, I&M, FFI, OFR, UNG, FFO. Outcomes: NA, CFM, LOS, CNL.
New inquiry → stage UCC, outcome NA. Policy is a versioned Python structure
(`POLICY_VERSION = "2026-12-v1"`), stored on each inquiry and request.

Allowed edges and evidence (validated server-side; missing items returned as task IDs):

| From → To | Required evidence | Approval |
|---|---|---|
| UCC → UFA | ≥7 eligible calls; ≥1 EMAIL/WHATSAPP_MSG/MEETING follow-up activity (planned or completed) | no |
| UFA → I&M | `appointment_at` + `contact_confirmed=true` | no |
| I&M → FFI | `meeting_completed=true`, requirement text, `next_action` | no |
| FFI → OFR | ≥1 inquiry product line; a quotation with status SENT, amount and `sent_at` | no |
| OFR → UNG | `negotiation_reason`, `discussion`, `next_action` | no |
| OFR → FFO | `offer_acknowledged=true`, `next_action` | no |
| UNG → FFO | `final_quotation_id` (SENT/ACCEPTED), `agreed_terms` | no |
| FFO → UNG | `negotiation_reason`, `next_action` | no |
| FFO → outcome CFM | `order_reference`, `confirmed_amount`, `approval_evidence` | **yes** |
| any active → LOS/CNL | `reason_code` (CLOSE_REASON), non-blank `closure_remark`; from UCC also ≥7 eligible calls | **yes** |
| closed → reopen | `reason`, `target_stage` (any stage), needs `crm.inquiry.reopen` | no (permission) |

Eligible call = activity with `channel=CALL`, `execution_status=COMPLETED`, not voided, not
superseded, `response_code` set and not `NA` (NOT RESPONCED counts), non-blank `remark`.
Count distinct activity rows. No exception path for the seven-call gate.

Transition request flow (`POST /crm/inquiries/{id}/transitions`):
1. Authorize (`crm.inquiry.transition`; owner, or `crm.inquiry.manage.all`).
2. Load inquiry `FOR UPDATE`; require `expected_version == version` else 409.
3. Reject if closed (except reopen), or edge not in policy → 422.
4. Evaluate evidence → 422 with `missing_tasks` if incomplete (request still recorded REJECTED).
5. No approval needed → apply: set stage, `stage_entered_at`, `version += 1`, history row; 200.
6. Approval needed → store PENDING request (no state change); 202.
7. `POST /crm/transitions/{id}/decision` (approve|reject + reason): reviewer must have
   `crm.inquiry.review`, not be the requester, and `get_user_role_level(reviewer) >
   get_user_role_level(requester)`. On approve: lock inquiry, re-check version ==
   `expected_version`, edge, policy and evidence; stale → mark STALE, 409. Valid → apply outcome
   (closed_at/by, reason, remark, order ref, amounts), `version += 1`, history.
- Only one PENDING request per inquiry at a time (409 otherwise).
- After closure, ordinary transitions are blocked; DAR activities on closed inquiries are
  rejected (no implicit reopen).

## 8. OMS integration (in-process)

Public interface `os_crm.integration` (only module OMS imports):

```python
async def search_customers(query: str | None, limit: int = 50, *, session=None) -> list[CustomerRef]
async def get_customer(customer_id: UUID, *, session=None) -> CustomerRef | None
async def get_masters(*, session=None) -> dict[str, list[LookupRef]]
async def ingest_dar_sales(event: DarSalesEvent, *, session=None) -> IngestResult
async def ingest_dar_correction(event: DarCorrectionEvent, *, session=None) -> IngestResult
async def void_dar_activity(event: DarVoidEvent, *, session=None) -> IngestResult
class CRMIngestRejected(Exception): code, message, field_errors
```
`DarSalesEvent`: `event_id` (= OMS DAR entry id), `dar_entry_id`, `reporter_id`, `lead_type`
(new|old), `customer` (details, new lead) or `customer_id` (old lead), activity fields as codes
(`type_code`, `location_code`, `category_code`, `activity_code`, `followup_action_code`,
`response_code`, `source_code`, `application_type_code` (new lead), `channel`,
`execution_status`, `remark`, `requirement`, `occurred_at`, `followup_due_at`).

Behavior:
- Same `event_id` + same payload hash → return stored receipt; same id + different hash →
  `CRMIngestRejected("event_conflict")`.
- New lead: create customer + inquiry (UCC/NA, owner = reporter, origin DAR) + first activity.
- Old lead: customer must exist; attach activity to the customer's most recently created inquiry
  with outcome NA; none → `CRMIngestRejected("no_open_inquiry")`; reporter not owner and lacks
  `crm.inquiry.manage.all` → `CRMIngestRejected("not_inquiry_owner")` (CRM checks ACM itself).
- Invalid/inactive codes → `CRMIngestRejected("validation", field_errors=...)`.
- Never changes stage/outcome.

OMS changes (repo `oms/`, on its own branch):
- Remove `Customer` model, schemas, `/oms/dar/customers*` routes and `oms.customer.*`
  permissions. The frontend reads customers from `GET /crm/customers`.
- `DarSalesEntry`: `customer_id` becomes plain UUID (no FK); add `crm_inquiry_id`,
  `crm_activity_id`, and code fields `type_code`, `location_code`, `channel`,
  `execution_status`, `followup_due_at`, `application_type_code`; existing `category`,
  `sales_type`→type, `activity`, `followup_action`, `response`, `source` hold codes.
- `create_sales_dar`: build event, `await ingest_dar_sales(event)` **before** committing the DAR;
  `CRMIngestRejected` → HTTP 422 with CRM's code/field errors, nothing saved. Store returned IDs.
- DAR PATCH of sales fields → `ingest_dar_correction` (new activity superseding the old one).
  DAR delete → `void_dar_activity`; deleting the DAR that created an inquiry is refused (409).
- Expenses: drop customer-derived auto-fill; keep DAR-derived `call_id`, date, location, activity.
- OMS migration `0016`: drop FK `dar_sales_entries.customer_id`, add new columns, drop
  `customers` table. Existing sales DAR rows are deleted (dev data, decision 11).
- Cross-DB ordering today: CRM commits first, then OMS commits. If OMS commit fails after CRM
  succeeded, retrying the same DAR id returns the stored receipt (no duplicates). After the merge,
  OMS passes its session and both writes share one transaction.

## 9. CRM HTTP API (`/crm`, Bearer token via `os_acm.services.access.get_current_user`)

| Method / path | Permission |
|---|---|
| `GET /crm/customers`, `GET /crm/customers/{id}` | `crm.customer.list` / `crm.customer.read` |
| `POST /crm/customers`, `PATCH /crm/customers/{id}` | `crm.customer.create` / `.update` |
| `POST /crm/inquiries` (origin CRM) | `crm.inquiry.create` |
| `GET /crm/inquiries` (filters: stage, outcome, owner, customer, city/state, product, amount range, dates; paginated) | `crm.inquiry.list` (own) / `crm.inquiry.list.all` |
| `GET /crm/inquiries/{id}` (detail + products, quotations, activity count, transition requirements) | same scope |
| `PATCH /crm/inquiries/{id}` (master fields only; `expected_version`; never stage/outcome) | `crm.inquiry.update` (+ `manage.all` for others') |
| `POST /crm/inquiries/{id}/activities`, `POST .../activities/{aid}/void` | `crm.activity.create` / `crm.activity.void` |
| `GET /crm/inquiries/{id}/requirements` (allowed targets + task checklist, call progress 0–7+) | read scope |
| `POST /crm/inquiries/{id}/quotations`, `POST /crm/quotations/{id}/send` | `crm.quotation.manage` |
| `POST /crm/inquiries/{id}/transitions` | `crm.inquiry.transition` |
| `GET /crm/transitions?status=PENDING` (review queue) | `crm.inquiry.review` |
| `POST /crm/transitions/{id}/decision` | `crm.inquiry.review` + level rule |
| `POST /crm/inquiries/{id}/reopen` | `crm.inquiry.reopen` |
| `GET /crm/inquiries/{id}/history` (paginated, filter event type/date) | read scope |
| `GET /crm/reports/inquiries` (pipeline count/amount by stage/owner/source/city/application/product without double counting; confirmed value; conversion CFM/(CFM+LOS+CNL) with denominator; state aging; activity performance) | `crm.report.read` (own) / `crm.report.read.all` |
| `GET /crm/masters/{group}`; `POST/PATCH /crm/masters/...` (deactivate, never delete) | any authenticated / `crm.master.manage` |

Errors: 400, 401, 403, 404, 409 (stale version / duplicate / pending exists), 422 (validation or
`missing_tasks`). Body: `{code, message, field_errors?, missing_tasks?, correlation_id}` with
`correlation_id` = request id. Actor identity always from the token, never from the body.

## 10. Wiring and deployment

- CRM app: include routers; import `os_crm.integration.acm_permissions` declarations; same
  middleware pattern as OMS (request id, CORS, body size limit).
- `db_init/01-init.sql`: add `CREATE DATABASE crm;`. docker-compose: `lets-crm` service
  (build `./crm`, `./env/crm.env`, networks `nextcloud_edge` + `lets_net`), root path
  `/backend/lets/crm`. OMS env gets `CRM_DATABASE_URL` (it now imports `os_crm`). OMS
  `pyproject.toml` adds `os-crm` dependency (git URL like the others, or local path in dev).
- Caddy route and log-viewer/db-viewer entries are listed as follow-ups (server config not in
  this workspace).

## 11. Testing (acceptance)

pytest + aiosqlite in-memory with ACM/Auth overridden as in OMS tests. Must cover the brief's
acceptance list: duplicate DAR event → one inquiry/activity; reused id with different payload
fails; OMS path cannot change stage/outcome; six calls block UCC, seven complete ones pass;
missing feedback/planned/voided/superseded calls don't count; every disallowed edge rejected;
stale version and stale approval rejected; two concurrent requests can't both win (version
check); CFM needs order evidence; LOS/CNL need reason + remark; closed blocks progression; reopen
permission-gated; self-approval and equal/lower-level approval refused; history row for every
change; product filter doesn't double count amounts; list scoped to owner without `list.all`.
Plus a migration test: `alembic upgrade head` uses `alembic_version_crm` and only `crm_` tables.

## 12. Left to the builder

File/module layout inside `os_crm`, pagination shape (follow OMS), exact inquiry/customer number
generation, Pydantic schema shapes, how evidence JSON is typed per edge, report query
implementation, test fixture design.
