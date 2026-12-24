# CRM API Contract

All routes need `Authorization: Bearer <access token>` (Auth) unless noted. Permissions are ACM
permissions. Behind Caddy the prefix is `/backend/lets/crm`.

## Errors

```json
{"code": "transition_incomplete", "message": "...", "field_errors": {}, "missing_tasks": [], "correlation_id": "<X-Request-ID>"}
```

`400` malformed · `401` unauthenticated · `403` forbidden (`forbidden`, `self_approval`,
`insufficient_level`, `not_inquiry_owner`) · `404` `not_found` · `409` `stale_version`,
`stale_request`, `pending_exists`, `inquiry_closed`, `not_pending`, `not_closed`, `duplicate`,
`activity_not_active`, `quotation_not_draft` · `422` `validation`, `edge_not_allowed`,
`transition_incomplete` (with `missing_tasks`).

## Routes

| Method | Path | Permission | Notes |
|---|---|---|---|
| GET | `/crm/health` | none | |
| GET | `/crm/customers?search&include_inactive&limit&offset` | `crm.customer.list` | Shared master: all customers. Paged `{items,total,limit,offset}` |
| POST | `/crm/customers` | `crm.customer.create` | |
| GET | `/crm/customers/{id}` | `crm.customer.read` | |
| PATCH | `/crm/customers/{id}` | `crm.customer.update` | `is_active: false` deactivates |
| POST | `/crm/inquiries` | `crm.inquiry.create` | Exactly one of `customer_id` / `customer` (new customer also needs `crm.customer.create`). `owner_id` for someone else needs `crm.inquiry.manage.all` |
| GET | `/crm/inquiries` | `crm.inquiry.list` (own) / `.list.all` | Filters: `stage, outcome, owner_id, customer_id, site_city, site_state, application_type_code, source_code, product_id, amount_min, amount_max, created_from, created_to, search` |
| GET | `/crm/inquiries/{id}` | read¹ | |
| PATCH | `/crm/inquiries/{id}` | `crm.inquiry.update` + act² | Body needs `expected_version`. Editable: `source_code, application_type_code, site_*, requirement, estimated_amount, currency, products`, `owner_id` (needs `manage.all`). Unknown keys such as `stage`/`outcome` → `422` |
| GET | `/crm/inquiries/{id}/activities` | read¹ | |
| POST | `/crm/inquiries/{id}/activities` | `crm.activity.create` + act² | `channel, execution_status, *_code, remark, occurred_at, followup_due_at`. Never changes the stage |
| POST | `/crm/inquiries/{id}/activities/{aid}/void` | `crm.activity.void` + act² | `{reason}` |
| GET | `/crm/inquiries/{id}/quotations` | read¹ | |
| POST | `/crm/inquiries/{id}/quotations` | `crm.quotation.manage` + act² | `{lines:[{product_id, quantity, unit_code, unit_price}], currency}` → DRAFT, next version |
| POST | `/crm/inquiries/{id}/quotations/{qid}/send` | `crm.quotation.manage` + act² | `{sent_evidence}`; earlier SENT versions become SUPERSEDED |
| GET | `/crm/inquiries/{id}/requirements` | read¹ | Allowed targets, task checklist, `call_progress` |
| POST | `/crm/inquiries/{id}/transitions` | `crm.inquiry.transition` + act² | `{target_stage \| target_outcome, expected_version, evidence, reason}` → `200` applied, `202` pending approval |
| POST | `/crm/inquiries/{id}/reopen` | `crm.inquiry.reopen` | `{target_stage, reason, expected_version}`; outcome back to `NA` |
| GET | `/crm/inquiries/{id}/history?event_type&date_from&date_to` | read¹ | Append-only, chronological |
| GET | `/crm/transitions?status=PENDING&inquiry_id` | `crm.inquiry.review` | Review queue |
| POST | `/crm/transitions/{id}/decision` | `crm.inquiry.review` | `{decision: approve\|reject, reason}`. Not own request; reviewer role level must be higher than the requester's. Re-checks state, version and evidence |
| GET | `/crm/reports/inquiries?group_by=stage\|owner\|source\|city\|state\|application_type\|product` | `crm.report.read` (own) / `.read.all` | Pipeline groups, confirmed value, conversion, aging, activity performance |
| GET | `/crm/masters` | authenticated | Every group and every product at once: `{groups: {SOURCE: [...], ...}, products: [...]}` |
| GET | `/crm/masters/{group}` · `/crm/masters/products` | authenticated | Active values (`include_inactive=true` for all) |
| POST / PATCH | `/crm/masters/{group}[/{code}]` · `/crm/masters/products[/{id}]` | `crm.master.manage` | Deactivate, never delete |

¹ read: owner, or `crm.inquiry.list.all` / `crm.inquiry.manage.all` (plus one of `crm.inquiry.read`/`list`/`list.all`).
² act: owner, or `crm.inquiry.manage.all`.

## Complaints

### Permissions

| Permission | Allows |
|---|---|
| `crm.complaint.create` | log tickets; read and (while in CREATE) edit and attach to tickets they created |
| `crm.complaint.list` / `.list.all` | list own (created or assigned) / all tickets |
| `crm.complaint.read` | read tickets they may see: history, feedback, assignments, attachments; customer complaint history |
| `crm.complaint.handle` | be assignable; work tickets assigned to them |
| `crm.complaint.manage.all` | work any ticket |
| `crm.complaint.assign` | choose owners, reassign, auto-route one ticket or the unassigned backlog |
| `crm.complaint.reopen` | reopen closed tickets |
| `crm.complaint.category.manage` | categories and their product / handler mappings |
| `crm.complaint.settings.manage` | auto-assignment switch, handler profiles |
| `crm.complaint.report` / `.report.all` | complaint analytics, own / all |

### Routes

| Method | Path | Permission | Notes |
|---|---|---|---|
| POST | `/crm/complaints` | `create` | `{customer_id, category_id, subject, description, sale_id?, sale_line_id?, product_id?, missing_sale_reason?, serial_no?, batch_no?, reported_at?, source_channel?, assigned_employee_id?}`. Optional `Idempotency-Key` header: replay → `200` with the same ticket, different body → `409 idempotency_conflict`. Response adds `routing {mode, assigned_employee_id, candidates[]}`. `sale_line_id` is the `id` of a line in the sale inquiry's `products[]` |
| GET | `/crm/complaints` | `list` / `.list.all` | Filters `status, phase, category_id, complaint_type, customer_id, sale_id, product_id, assigned_employee_id, unassigned, created_from, created_to, search`. Paged |
| GET | `/crm/complaints/{id}` | `read` | |
| PATCH | `/crm/complaints/{id}` | creator in CREATE, or worker | `expected_version` required. CREATE: intake fields. Any open phase: `category_id, serial_no, batch_no, source_channel`. PROBLEM: `problem_notes, root_cause, cause_unknown`. SOLUTION: `solution_details, resolution_communicated_at`. Other fields → `422 field_not_editable`. A category change revalidates the owner (pass `assigned_employee_id` to pick a new one, else the ticket becomes unassigned) |
| POST | `/crm/complaints/{id}/assign` | `assign` | `{assigned_employee_id, reason}` (reason required when reassigning) or `{mode: "AUTO"}` (switch must be ON) |
| GET | `/crm/complaints/{id}/assignments` | `read` | With ranking snapshots |
| POST | `/crm/complaints/{id}/transitions` | worker | `{target_phase, reason?, solution_by?, expected_version}` |
| POST | `/crm/complaints/{id}/feedback` | worker | `{response, rating 1–5?, resolution_accepted, received_at, expected_version}`. Only in FEEDBACK |
| GET | `/crm/complaints/{id}/feedback` | `read` | All cycles |
| POST | `/crm/complaints/{id}/reopen` | `reopen` | `{reason, expected_version}` → PROBLEM, new cycle, credit removed |
| GET | `/crm/complaints/{id}/history` | `read` | Append-only |
| POST / GET | `/crm/complaints/{id}/attachments` | creator in CREATE or worker / `read` | multipart `file`; images and PDF only (decided from content), 10 MB; OPEN tickets only |
| GET / DELETE | `/crm/complaints/{id}/attachments/{aid}` | `read` / uploader or `manage.all` | download as attachment / hide (record and file kept) |
| GET | `/crm/customers/{id}/complaints` | `read` | Tickets the caller may see, closed included |
| GET / POST / PATCH | `/crm/complaint-categories[/{id}]` | read: any user; write: `category.manage` | `product_ids`, `handler_ids` replace the mappings; deactivate, never delete |
| GET / PATCH | `/crm/complaint-settings` | `assign` or `settings.manage` / `settings.manage` | `{auto_assignment_enabled, expected_version}` |
| GET / PUT | `/crm/complaint-settings/handlers[/{user_id}]` | `assign` or `settings.manage` / `settings.manage` | `{display_name?, is_available, assignment_sequence}` (unique, ≥1). GET adds `open_count`, `resolved_by_category` |
| POST | `/crm/complaint-settings/reroute-unassigned` | `assign` | Auto-routes the unassigned backlog → `{routed, still_unassigned}` |
| GET | `/crm/reports/complaints?group_by=category\|product\|customer\|channel\|assignee\|month` | `report` / `.report.all` | Per group: created, open, closed, avg/median resolution and closure hours, reopened, feedback count, average rating, acceptance rate. Plus `workload`, `unassigned_open`, `recurring` |

Worker = the assigned handler holding `crm.complaint.handle`, or `crm.complaint.manage.all`.

### Phase gates (missing items → `422 transition_incomplete` with `missing_tasks`)

| Move | Needs |
|---|---|
| CREATE → PROBLEM | `owner`; `sale` when the category requires one; `sale_confirmed` (the linked inquiry is still CFM); PRODUCT: `product`, and `sale_line` when a sale is linked |
| PROBLEM → SOLUTION | `problem_notes`, `root_cause` (with `cause_unknown = true` it holds the reason) |
| SOLUTION → FEEDBACK | `solution_details`, `resolution_communicated_at`; records `solution_by` |
| SOLUTION / FEEDBACK → PROBLEM | `reason` (from FEEDBACK starts a new cycle) |
| feedback accepted | ticket closes; `credited_employee_id = solution_by` |
| feedback not accepted | back to PROBLEM, new cycle |

## Lenient input (fallbacks)

Stored codes are always upper case. Input is folded to that form instead of being rejected:

- **Codes** (`source_code`, `channel`, `unit_code`, `reason_code`, lookup `code`, ...): trimmed, inner spaces collapsed, upper-cased. `" self  generated "` → `SELF GENERATED`. `execution_status` and `currency` too.
- **Lookup groups** in `/crm/masters/{group}`: any case, `-`/space for `_`, plurals and common aliases. `source`, `sources`, `follow-up-action`, `application-type`, `close reasons` all work. An unknown group returns `404` listing the known groups.
- **Stages / outcomes** (transitions, reopen, list filters): `ufa`, `IM` → `I&M`, `Offer Sent` → `OFR`, `lost` → `LOS`, `cancelled` → `CNL`, `confirmed` → `CFM`.
- **Decision**: `approve`/`approved`/`APPROVE`, `reject`/`rejected`.
- **Evidence flags** (`contact_confirmed`, `meeting_completed`, `offer_acknowledged`): `true`, `"true"`, `"yes"`, `1`.
- **Review queue** `status`: any case.
- **Phases**: `problem`, `investigation` → `PROBLEM` etc.
- **Path**: the standalone service also answers without the `/crm` segment, so `/backend/lets/crm/masters/source` works like `/backend/lets/crm/crm/masters/source`. Not applied in the monolith, where un-prefixed paths belong to other modules.

## Demo data

`scripts/seed_demo.py` seeds a running CRM through this API (customers, an inquiry at every stage, every outcome, approvals, rejections, reopen, every channel and lookup code) and checks each response. See the script's docstring.

## Transition evidence (policy `2026-12-v1`)

| Edge | Evidence keys / checks | Approval |
|---|---|---|
| UCC → UFA | 7 eligible calls; a follow-up activity (EMAIL / WHATSAPP_MSG / MEETING channel or EMAIL / WHATSAPP / MSG / SCHEDUAL MEETING follow-up) | no |
| UFA → I&M | `appointment_at`, `contact_confirmed: true` | no |
| I&M → FFI | `meeting_completed: true`, `requirement` (or inquiry requirement), `next_action` | no |
| FFI → OFR | inquiry product lines; a SENT quotation | no |
| OFR → UNG | `negotiation_reason`, `discussion`, `next_action` | no |
| OFR → FFO | `offer_acknowledged: true`, `next_action` | no |
| UNG → FFO | `final_quotation_id` (SENT/ACCEPTED), `agreed_terms` | no |
| FFO → UNG | `negotiation_reason`, `next_action` | no |
| FFO → CFM | `order_reference`, `confirmed_amount` > 0, `approval_evidence` (optional `final_quotation_id` is marked ACCEPTED) | yes |
| any → LOS / CNL | `reason_code` (CLOSE_REASON), `closure_remark`; from UCC also 7 eligible calls | yes |

## In-process interface (`os_crm.integration`)

| Function | Result |
|---|---|
| `ingest_dar_sales(DarSalesEvent, *, session=None, acm_session=None)` | `IngestResult(inquiry_id, inquiry_no, customer_id, activity_id, stage, outcome, replayed)` |
| `ingest_dar_correction(DarCorrectionEvent, ...)` | new superseding activity |
| `void_dar_activity(DarVoidEvent, ...)` | voids the DAR's activity; refused for the DAR that created the inquiry |
| `search_customers(query, limit)`, `get_customer(id)`, `get_inquiry(id)`, `get_masters()` | read-only refs |
| `get_document(id)`, `list_inquiry_documents(inquiry_id)`, `list_order_documents(order_id)` | read-only quotation/invoice document refs for OMS & TMS |
| `attach_order_to_document(document_id, order_id, *, actor_id=None, org_id=None, session=None)` | attach confirmed OMS order reference to a CRM document (SAVEPOINT-safe in monolith) |
| `fetch_pending_outbox_events(event_types, ...)`, `ack_outbox_event(event_id)`, `fail_outbox_event(event_id, error)` | transactional outbox consumption (`quote.finalized`, `quote.sent`, `quote.accepted`, `invoice.finalized`, `invoice.sent`, `*.approval_requested`) |

Rejections raise `CRMIngestRejected(code, message, field_errors, status_code)`; nothing is
written. The same `event_id` with the same payload returns the stored receipt; with a different
payload it is rejected as `event_conflict`.

## Quotations & Invoices (Document Management)

All document endpoints enforce organization isolation (`X-Org-ID` header or Auth `org_id` claim;
defaults to the default organization when omitted) and optimistic concurrency (`expected_version`
body field or `If-Match` header).

### Permissions

| Permission | Allows |
|---|---|
| `crm.quotation.manage` / `crm.quotation.read` | create/edit/submit/send/withdraw quotation drafts; read previews, downloads, history |
| `crm.quotation.approve`, `.approve.l1`, `.approve.l2`, `.approve.finance`, `.approve.executive` | multilevel discount approval steps (sequential, no self-approval, distinct approver per level) |
| `crm.quotation.customer_decision` | record customer `ACCEPTED` / `DECLINED` evidence on active unexpired `SENT` quotations |
| `crm.invoice.create` / `crm.invoice.read` / `crm.invoice.approve` / `crm.invoice.send` | create draft invoices from accepted quotations, approve/void (Finance), send finalized invoices |
| `crm.document.read.all` / `crm.document.manage.all` | organization-wide document read / management & finalization recovery |
| `crm.document.template.manage` / `crm.document.policy.manage` / `crm.document.outbox.manage` | versioned templates, discount/invoice approval policy bands, outbox administration |

### Routes

| Method | Path | Permission | Notes |
|---|---|---|---|
| POST | `/crm/inquiries/{id}/quotations` | `crm.quotation.manage` | Create quotation master + Revision 1 (`DRAFT`) + watermarked draft preview PDF |
| GET | `/crm/inquiries/{id}/quotations` | read | List quotation documents for an inquiry |
| POST | `/crm/quotations/{id}/revisions` | `crm.quotation.manage` | Create next `DRAFT` revision; keeps prior revisions & PDFs immutable |
| POST | `/crm/quotations/{id}/invoices` | `crm.invoice.create` / `.approve` | Create `DRAFT` invoice from exact accepted quotation snapshot & confirmed order |
| GET | `/crm/documents?type=&inquiry_id=&customer_id=&order_id=&status=&search=` | document read | Paginated list scoped to caller & organization |
| GET | `/crm/documents/{id}` | document read | Full document with revisions, files, approvals, deliveries, `available_actions` |
| PATCH | `/crm/documents/{id}` | manage | Update `user_document_name` only (audited metadata; never alters PDF or system filename) |
| POST | `/crm/documents/{id}/order` | manage | Attach confirmed `order_id` reference |
| GET | `/crm/revisions/{id}` | document read | Revision detail with state, totals, files, and `available_actions` |
| PATCH | `/crm/revisions/{id}` | manage | Edit permitted `DRAFT` fields (`expected_version` / `If-Match`) and re-render preview |
| POST | `/crm/revisions/{id}/submit` | manage | Freeze draft, evaluate discount/invoice policy (`200` auto-approved & finalized; `202` pending approval or finalization retry) |
| POST | `/crm/revisions/{id}/withdraw` | manage | Withdraw `PENDING_APPROVAL` revision with reason |
| POST | `/crm/revisions/{id}/cancel` | manage (`crm.invoice.approve` for invoice void) | Cancel quotation or void invoice with mandatory reason |
| POST | `/crm/revisions/{id}/finalize-retry` | manage / approver | Recover `APPROVED` revision after renderer/storage failure; reuses reserved document number |
| POST | `/crm/revisions/{id}/send` | send | Queue & dispatch `EMAIL` / `WHATSAPP` independently (`Idempotency-Key` supported; `202`) |
| POST | `/crm/deliveries/{id}/retry` | send | Independently retry a failed channel delivery |
| POST | `/crm/revisions/{id}/customer-decision` | `crm.quotation.customer_decision` / manage | Record verified `ACCEPTED` / `DECLINED` evidence on unexpired `SENT` quotation |
| GET | `/crm/revisions/{id}/preview` | document read | Permission-checked `DRAFT`-watermarked PDF preview |
| GET | `/crm/revisions/{id}/download` | document read | Permission-checked permanent finalized PDF download (SHA-256 verified; blocked until `FINALIZED`) |
| GET | `/crm/revisions/{id}/history` | document read | Append-only event audit log, approval timeline, deliveries, and acceptances |
| GET | `/crm/approval-steps` | approver | Actionable approval inbox |
| POST | `/crm/approval-steps/{id}/decision` | approver | Approve or reject active sequential step (`expected_version` / `If-Match`; reason required on reject) |
| POST | `/crm/webhooks/{provider}` | signed (`X-Webhook-Signature`) | Deduplicated delivery callback handler (`QUEUED`/`PROCESSING`/`SENT`/`DELIVERED`/`READ`/`FAILED`) |
| GET / POST | `/crm/document-templates`, `.../{id}/versions`, `.../{id}/activate/{vid}` | `crm.document.template.manage` | Versioned HTML/CSS template registry |
| GET / POST | `/crm/approval-policies` | `crm.document.policy.manage` | Configurable discount bands (overlap & gap validated) and invoice routing |
| GET / POST | `/crm/outbox-events`, `.../dispatch`, `.../{event_id}/ack` | `crm.document.outbox.manage` | Inspect, dispatch to external OMS/TMS webhooks, or acknowledge outbox events |
