# CRM Complaint Management — Design

Date: 2026-12-23 · Status: draft for review · Source brief: "CRM Complaint Management Technical
Specification v1.1" (the brief's tables are guidance; this document is what gets built).

## 1. Intent

After a sale, customers raise complaints about products or about the sale itself (delivery,
billing, wrong item). Today nothing tracks them. CRM gains complaint tickets so that:

- every complaint gets an accountable owner quickly, picked fairly by workload and experience;
- no complaint is closed without the customer's actual word that it is resolved;
- each customer's complaint history, and recurring product problems, are visible.

## 2. Goals, non-goals, anti-goals

**Goals**

- Tickets with a readable number, linked to a CRM customer and, where applicable, to the sale
  (a confirmed CFM inquiry) and the purchased product line.
- Configurable complaint categories, each with its product scope and its eligible handlers.
- Automatic assignment: fewest open complaints → most resolved in this category → lowest
  configured sequence. Manual assignment always possible. A global auto-assignment switch.
- Four phases (Create, Problem, Solution, Feedback) with evidence gates; closure only on
  genuine customer feedback confirming resolution; unresolved feedback returns to Problem.
- Append-only history, every feedback cycle kept, authorized reopen with reason.
- Attachments (photos, invoices, proof) with content-checked types and access control.
- Customer complaint history and complaint analytics.

**Non-goals (this round)**

- No UI (backend + API only, as with inquiries).
- No intake from OMS / DAR. Complaints are logged only through CRM.
- No notifications or outbox delivery. Assignment and every change go to ticket history; handlers
  see their tickets in their queue.
- No service-level targets / SLA timers.
- No contact list: CRM customers carry one contact on the record, so the brief's `contact_id` is
  dropped.

**Anti-goals (would be a failure even if it "works")**

- A ticket closed without recorded customer feedback with resolution confirmed.
- A sale or product link that does not belong to the ticket's customer.
- Two tickets created at the same moment both routed to the same "least busy" person because
  they read the same counts.
- Earlier feedback or resolution overwritten when a ticket loops back to Problem.
- Anything that breaks when CRM, OMS, ACM and Auth are merged into one app and one database (see
  §5).

## 3. Approaches considered

| Approach | Trade-off | Verdict |
|---|---|---|
| **A. Complaints as a section of the existing CRM module** (`crm_complaint_*` tables, `/crm/complaints…` routes), reusing customers, products, CFM inquiries, ACM checks, error format | Smallest seam: customer/sale/product checks are local queries in one database | **Chosen** |
| B. Separate complaints module | Every ticket would read CRM customers, inquiries and products across a module boundary; more glue, more to break at the merge | Rejected |
| C. Reuse the inquiry engine (ticket = a kind of inquiry) | Couples two different lifecycles (stages + 7-call gate + approvals vs phases + feedback gate + routing) | Rejected |

## 4. Decisions made with the user

1. **Sale = a confirmed inquiry.** `sale_id` is an inquiry with outcome `CFM`; `sale_line_id` is
   one of that inquiry's product lines (`crm_inquiry_products.id`). CRM verifies the sale belongs
   to the ticket's customer and the line belongs to the sale. Sales recorded outside CRM cannot
   be linked.
2. **Intake only in CRM.** No OMS integration this round.
3. Approach A (above).

### Builder calls (made by the designer, correctable)

- **Who can be a handler:** a user with a CRM handler profile (availability + unique sequence),
  mapped to the category, **and** holding ACM permission `crm.complaint.handle`. ACM decides who
  is active; CRM never reads OMS employee records (that would create a CRM↔OMS import cycle).
- **Feedback auto-closes.** Recording feedback with `resolution_accepted = true` closes the ticket
  in the same transaction. `resolution_accepted = false` stores the feedback and returns the
  ticket to Problem (new cycle). No separate "close" call — matching the user's earlier preference
  that only real decisions need a human step.
- **Rating** 1–5, optional. Negative rating with accepted = true still closes (per brief).
- **Reopen** `CLOSED → PROBLEM`, needs `crm.complaint.reopen` and a reason; prior closure and
  feedback kept; the ticket loses its experience credit until it is closed again.
- **Attachments included**: images (jpeg/png/webp/heic/gif) and PDF, type decided from file
  contents (same approach as OMS `utils/uploads.py`), 10 MB per file, stored under
  `CRM_UPLOAD_DIR` (default `/app/uploads`, a Docker volume).
- **Source channel** is a lookup group `COMPLAINT_CHANNEL` (PHONE, EMAIL, IN PERSON, WHATSAPP,
  VISIT, OTHER) in the existing masters, so it is configurable and gets the lenient-code
  fallbacks.
- **Seed categories**: the brief's seven examples. No handlers are seeded by the migration (user
  IDs differ per environment); the demo seed script maps the test accounts.
- **Auto-assignment default ON.** With no handlers configured, tickets simply stay unassigned.
- **When a sale stops being a sale** (a CFM inquiry is reopened and its product lines edited —
  today that deletes the old line rows): the ticket keeps working. When linked, the ticket
  snapshots the line (`sale_inquiry_no`, `sale_line_product_id`, `sale_line_quantity`,
  `sale_line_unit`); `sale_line_id` is a nullable FK with `ON DELETE SET NULL`; `sale_id` stays
  (inquiries are never deleted). The CREATE → PROBLEM gate re-checks that the sale is still CFM.
  Inquiry behaviour is not changed. History, customer view and reports show the snapshot.
- **Creator rights in CREATE.** The creator may edit intake fields (customer, sale, line, product,
  category, subject, description, serial/batch, channel, missing-sale reason) while the ticket is
  in CREATE, so a ticket saved with a missing-sale reason can be completed without a manager.
  Naming an owner at creation needs `crm.complaint.assign`; without it the request is routed
  normally.
- **Customer complaint history** (`/customers/{id}/complaints`) needs `crm.complaint.read` and
  shows the tickets the caller may see (created, assigned, or all with `list.all`) — the same rule
  the user chose for inquiries ("all customers visible, own records only").
- **Deployment is part of the job**, as for inquiries: push to `slime306-sky/crm` `main`, move the
  ACM service pin to the new commit and synchronize, add the upload volume to the server compose,
  rebuild `lets-crm` (runs `0002`), grant test roles, run the seed checks on the server.
- Builder's own calls also adopted: a handler losing eligibility keeps their open tickets;
  attachments allowed only on OPEN tickets; idempotency replay with a different payload →
  `409 idempotency_conflict`.

## 5. Monolith-safety rules (binding, same as inquiries)

- Every table, index and constraint name starts with `crm_` (existing naming convention in
  `os_crm/model/base.py`). New tables are prefixed `crm_complaint`.
- No foreign keys to other modules' tables. User / employee references are plain UUID columns
  (Auth user IDs), as `owner_id` is for inquiries.
- Foreign keys **inside** CRM are fine (customer, inquiry, inquiry product, product, category).
- No native PostgreSQL enums: `String` + check constraints.
- One new Alembic revision `0002_crm_complaints` in CRM's own version table
  (`alembic_version_crm`), with a full downgrade.
- Routes stay under `/crm/…`. The standalone-only path fallback (§10 of the inquiry API) is
  extended with `complaints`, `complaint-categories`, `complaint-settings`.

## 6. Data model

All tables have `id UUID PK` unless noted, `created_at` / `updated_at`.

**`crm_complaint_categories`** — `code` (unique, upper-case), `name`, `description`,
`complaint_type` (`PRODUCT` | `SALES`), `product_scope` (`ALL` | `MAPPED`), `requires_sale`
(bool; default true for SALES, true for PRODUCT), `is_active`, `updated_by`.

**`crm_complaint_category_products`** — `category_id`, `product_id` (CRM product); unique pair.
Only meaningful when `product_scope = MAPPED`.

**`crm_complaint_handlers`** — routing profile per user: `user_id` (unique), `display_name`
(optional, for screens), `is_available`, `assignment_sequence` (unique, positive), `updated_by`.

**`crm_complaint_category_handlers`** — `category_id`, `user_id`, `is_active`; unique pair.

**`crm_complaint_settings`** — single row (`id = 1`): `auto_assignment_enabled`, `version`,
`updated_by`, `updated_at`. This row is also the **routing lock** (§8).

**`crm_complaints`** (ticket):

| Field | Rule |
|---|---|
| `complaint_no` | `CMP-000001`, system, unique, immutable (existing `crm_counters`) |
| `customer_id` | required, existing active customer |
| `sale_id` | inquiry id; must be outcome `CFM` and same customer. Required to leave Create when the category `requires_sale` |
| `missing_sale_reason` | required when `sale_id` is empty and the category requires a sale (lets the ticket be saved in Create) |
| `sale_line_id` | inquiry product line; must belong to `sale_id`. Required to leave Create for PRODUCT categories when a sale is linked |
| `product_id` | required for PRODUCT categories; must equal the sale line's product when a line is given; must be in the category's mapped products when scope is MAPPED |
| `serial_no`, `batch_no` | optional |
| `complaint_type` | `PRODUCT` / `SALES`; always copied from the category (not client input) |
| `category_id` | required, active at creation |
| `subject` (≤255), `description` (text) | required |
| `reported_at` | required, defaults to now, not in the future |
| `source_channel` | optional `COMPLAINT_CHANNEL` code |
| `created_by` | system |
| `assigned_employee_id`, `assignment_mode` (`AUTO`/`MANUAL`/`UNASSIGNED`), `assigned_at` | system; must agree with the active assignment row |
| `phase` | `CREATE`/`PROBLEM`/`SOLUTION`/`FEEDBACK` |
| `status` | `OPEN`/`CLOSED` |
| `cycle_no` | starts at 1; +1 each time the ticket returns to Problem from Feedback or is reopened |
| `problem_notes`, `root_cause`, `cause_unknown` (bool) | investigation |
| `solution_details`, `solution_by`, `solution_at`, `resolution_communicated_at` | resolution of the current cycle |
| `feedback_status` | `PENDING`/`RECEIVED` for the current cycle |
| `closed_at`, `closed_by` | set atomically on closure; cleared on reopen (history keeps them) |
| `credited_employee_id` | the `solution_by` of the latest accepted closure; null while open — drives experience ranking |
| `idempotency_key` | optional, unique per `created_by` |
| `version` | optimistic lock (`version_id_col`, like inquiries) |

Indexes: `(status, assigned_employee_id)`, `customer_id`, `sale_id`, `category_id`, `created_at`,
`closed_at`, `(category_id, credited_employee_id)` where closed.

**`crm_complaint_assignments`** — `complaint_id`, `employee_id`, `mode`, `assigned_by`,
`assigned_at`, `ended_at`, `reason`, `ranking` (JSON snapshot of candidates and their counts). At
most one active row (`ended_at IS NULL`) per ticket (partial unique index on PostgreSQL; enforced
in code for SQLite tests).

**`crm_complaint_feedback`** — append-only: `complaint_id`, `cycle_no`, `response` (text,
required), `rating` (1–5, optional), `resolution_accepted` (bool, required), `received_at`
(required, not in the future), `recorded_by`.

**`crm_complaint_history`** — append-only: `complaint_id`, `event_type`, `actor_id`,
`occurred_at`, `changes` (JSON before/after), `reason`, `correlation_id`. Event types: `created`,
`assigned`, `reassigned`, `unassigned`, `category_changed`, `updated`, `phase_changed`,
`feedback_recorded`, `closed`, `reopened`, `attachment_added`, `attachment_removed`.

**`crm_complaint_attachments`** — `complaint_id`, `stored_name`, `filename`, `content_type`,
`size_bytes`, `sha256`, `uploaded_by`, `uploaded_at`, `removed_at`, `removed_by`. Files are never
overwritten; removal hides the file from listings and stops downloads, and the record stays.

Seed (migration, frozen like `0001`): seven categories —

| code | name | type | scope |
|---|---|---|---|
| FUNCTIONAL_DEFECT | Functional defect | PRODUCT | ALL |
| INSTALLATION_ISSUE | Installation issue | PRODUCT | ALL |
| MISSING_DAMAGED | Missing or damaged item | PRODUCT | ALL |
| WRONG_PRODUCT | Wrong product delivered | SALES | ALL |
| DELIVERY_DELAY | Delivery delay | SALES | ALL |
| BILLING | Billing discrepancy | SALES | ALL |
| OTHER | Other | SALES | ALL, `requires_sale = false` |

…plus lookup group `COMPLAINT_CHANNEL` and the settings row (`auto_assignment_enabled = true`).

## 7. Lifecycle

```
CREATE ──► PROBLEM ──► SOLUTION ──► FEEDBACK ──(feedback, accepted)──► CLOSED
   ▲          ▲  ▲          │            │
   │          │  └──────────┘            │ (feedback, not accepted)
   │          └──────────────────────────┘          CLOSED ──reopen──► PROBLEM
 (unassigned tickets wait here)
```

`status` is `OPEN` until closure; Closed is a status, not a fifth phase.

| Move | Gate (missing items → `422 transition_incomplete` with `missing_tasks`) |
|---|---|
| CREATE → PROBLEM | owner assigned; customer, category, subject, description present; if category `requires_sale`: `sale_id` linked (a `missing_sale_reason` is not enough); if PRODUCT: `product_id`, and `sale_line_id` when a sale is linked |
| PROBLEM → SOLUTION | `problem_notes`; `root_cause`, or `cause_unknown = true` with `root_cause` holding the reason |
| SOLUTION → FEEDBACK | `solution_details`, `resolution_communicated_at`; sets `solution_by` (actor, or a given eligible handler), `solution_at`, `feedback_status = PENDING` |
| SOLUTION → PROBLEM, FEEDBACK → PROBLEM | reason required (solution failed / customer still unhappy) |
| Feedback recorded, accepted | closes: `status = CLOSED`, `closed_at/by`, `credited_employee_id = solution_by` |
| Feedback recorded, not accepted | stored; ticket returns to PROBLEM, `cycle_no + 1`, solution fields cleared on the ticket (kept in history) |
| CLOSED → PROBLEM (reopen) | `crm.complaint.reopen`, reason; `cycle_no + 1`, `credited_employee_id = null` |

Rules:

- Feedback can be recorded only in phase FEEDBACK. "No response" is not feedback; a ticket waits
  in FEEDBACK as long as needed.
- Investigation and solution fields are editable only in their own phase (PATCH with
  `expected_version`); closed tickets reject edits (`409 complaint_closed`).
- Every transition and edit needs `expected_version`; mismatch → `409 stale_version`.

## 8. Assignment and routing

**Eligible handler** for a category = has a handler profile with `is_available = true`, an active
mapping to the category, and ACM permission `crm.complaint.handle`.

**Ranking** (one query plus the ACM check, all candidates included with zero counts):

1. `open_count` ASC — tickets with `status = OPEN` assigned to the handler, all categories.
2. `resolved_count` DESC — distinct tickets with `status = CLOSED`, this category,
   `credited_employee_id = handler`. Assignment or transfer alone earns nothing; reopened tickets
   count again only once re-closed; each ticket counts once.
3. `assignment_sequence` ASC.

**When routing runs**

- On creation with no manual owner: if the switch is ON → auto-assign the top candidate, or leave
  unassigned (manager queue) when there is none. If OFF → unassigned.
- Manual owner on creation or via `POST /assign`: allowed with the switch ON or OFF; must be an
  eligible handler for the category, else `422 invalid_assignee`. Reassignment needs a reason.
- `POST /assign {mode: "AUTO"}` on one ticket: requires the switch ON (`409 auto_assignment_off`).
- `POST /crm/complaint-settings/reroute-unassigned`: auto-assigns the current unassigned backlog
  (switch must be ON). Turning the switch ON alone does not touch the backlog; turning it OFF
  keeps existing owners.
- Category change: if the current owner is not eligible for the new category, the request must
  carry a new eligible `assigned_employee_id`, otherwise the ticket becomes unassigned (in any
  phase; it cannot move forward until someone is assigned).

**Concurrency**: every routing decision runs in one transaction that first locks the settings row
(`SELECT … FOR UPDATE`), re-reads the switch and the counts, writes the assignment row (with the
ranking snapshot), updates the ticket and appends history, then commits. Closures, reopens,
reassignments and handler-profile changes take the same lock, so counts are never read
mid-change. A ticket's `version` still guards concurrent edits.

## 9. Permissions (new ACM declarations in `os_crm/integration/acm_permissions.py`)

| Permission | Allows |
|---|---|
| `crm.complaint.create` | log tickets; read tickets they created; edit intake fields of their own tickets while in CREATE |
| `crm.complaint.list` / `crm.complaint.list.all` | list own (created or assigned) / all tickets |
| `crm.complaint.read` | read a ticket they may see (creator, assignee, or `list.all`) incl. history, feedback, attachments |
| `crm.complaint.handle` | be assignable; work tickets assigned to them (edit, transitions, feedback, attachments) |
| `crm.complaint.manage.all` | do the above on any ticket |
| `crm.complaint.assign` | manual assign/reassign, auto-reroute one ticket or the backlog, unassigned queue |
| `crm.complaint.reopen` | reopen closed tickets |
| `crm.complaint.category.manage` | categories, product and handler mappings |
| `crm.complaint.settings.manage` | auto-assignment switch, handler profiles (availability, sequence) |
| `crm.complaint.report` / `crm.complaint.report.all` | complaint analytics, own / all |

Unauthorized → `403`, stale → `409`, validation or gate failure → `422`, same error body as the
rest of CRM.

## 10. HTTP API (all under `/crm`)

| Method | Path | Notes |
|---|---|---|
| POST | `/complaints` | create; optional `assigned_employee_id`; `Idempotency-Key` header returns the existing ticket on replay; response includes `routing` (mode, chosen, candidate snapshot) |
| GET | `/complaints` | paged; filters `status, phase, category_id, complaint_type, customer_id, sale_id, product_id, assigned_employee_id, unassigned=true, created_from/to, search` |
| GET / PATCH | `/complaints/{id}` | detail with customer, category, sale/product refs, owner, current cycle; PATCH intake/investigation/solution fields per phase, `expected_version` |
| POST | `/complaints/{id}/assign` | `{assigned_employee_id \| mode:"AUTO", reason, expected_version}` |
| POST | `/complaints/{id}/transitions` | `{target_phase, reason?, expected_version}`; evidence is the ticket's own fields |
| POST | `/complaints/{id}/feedback` | `{response, rating?, resolution_accepted, received_at, expected_version}` |
| POST | `/complaints/{id}/reopen` | `{reason, expected_version}` |
| GET | `/complaints/{id}/history` · `/feedback` · `/assignments` | chronological |
| POST / GET | `/complaints/{id}/attachments` | multipart upload / list |
| GET / DELETE | `/complaints/{id}/attachments/{aid}` | download / remove |
| GET | `/customers/{id}/complaints` | `crm.complaint.read`; tickets the caller may see, incl. closed, with sale and product refs (snapshot) |
| GET / POST / PATCH | `/complaint-categories[/{id}]` | incl. `product_ids`, `handler_ids` mappings; deactivate, never delete |
| GET / PATCH | `/complaint-settings` | switch, versioned |
| GET / PUT / PATCH | `/complaint-settings/handlers[/{user_id}]` | profiles + live workload (open count, resolved per category) |
| POST | `/complaint-settings/reroute-unassigned` | backlog reroute |
| GET | `/reports/complaints` | §11 |

Lenient-input fallbacks apply (codes, phases like `problem`, statuses).

## 11. Analytics (`GET /crm/reports/complaints`)

`group_by = category | product | customer | channel | assignee | month`, filters `date_from/to`,
`category_id`, `product_id`, `complaint_type`. Each group returns, counting distinct ticket IDs:
volume created, open, closed; average and median resolution hours (creation → `solution_at`) and
closure hours (creation → latest `closed_at`, reopened tickets labelled); feedback count, average
rating, rating count, acceptance rate. Plus `workload` (open per handler, unassigned separately)
and `recurring` (product × category counts for PRODUCT tickets). `report` scope = tickets the user
created or is assigned; `report.all` = everything.

## 12. Testing (acceptance, from the brief)

- Open counts 4 / 2 / 6 → handler 2. 4 / 2 / 2 → the tied handler with more same-category
  resolutions; equal resolutions → lower sequence.
- Switch OFF and no manual owner → unassigned. Manual assignment works ON and OFF; an ineligible
  owner is rejected.
- Inactive mapping, unavailable profile or missing `crm.complaint.handle` excludes a handler even
  with zero open tickets.
- Transfers earn no credit; reopen removes credit until re-closed.
- Two creations in a row re-rank after each commit (second goes to the next handler).
- Cannot enter Problem without an owner or with an unlinked required sale; cannot close without
  feedback accepted; not-accepted feedback returns to Problem and keeps the earlier cycle.
- Customer/sale/line/product mismatches rejected; non-CFM inquiry as sale rejected.
- Reassign, reopen and close change workload immediately; history intact.
- Idempotent create; stale versions → 409; attachment type spoofing rejected; access control on
  attachments and customer history.

The demo seed script gains complaint scenarios run against the live server with the test
accounts (handlers mapped, every phase, loops, reopen, unassigned queue, reports).

## 13. Wiring and deployment

- Migration `0002_crm_complaints`; ACM permission sync for the new `crm.complaint.*` (the ACM
  service entry points at a pinned GitHub commit of `acm_permissions.py` and must be moved to the
  new commit, then synchronized).
- `CRM_UPLOAD_DIR` and a named volume for `lets-crm` (local and server compose).
- Path fallback extended; API contract and README updated.

## 14. Left to the builder

- Exact module/file split inside `os_crm` (follow the inquiry layout: model / schema / services /
  routes).
- Pagination defaults, search fields, response shapes beyond what §10 names.
- Median computation approach (SQL percentile on PostgreSQL vs in-Python for SQLite tests).
- Attachment file naming on disk and download headers.
