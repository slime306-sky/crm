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

## Lenient input (fallbacks)

Stored codes are always upper case. Input is folded to that form instead of being rejected:

- **Codes** (`source_code`, `channel`, `unit_code`, `reason_code`, lookup `code`, ...): trimmed, inner spaces collapsed, upper-cased. `" self  generated "` → `SELF GENERATED`. `execution_status` and `currency` too.
- **Lookup groups** in `/crm/masters/{group}`: any case, `-`/space for `_`, plurals and common aliases. `source`, `sources`, `follow-up-action`, `application-type`, `close reasons` all work. An unknown group returns `404` listing the known groups.
- **Stages / outcomes** (transitions, reopen, list filters): `ufa`, `IM` → `I&M`, `Offer Sent` → `OFR`, `lost` → `LOS`, `cancelled` → `CNL`, `confirmed` → `CFM`.
- **Decision**: `approve`/`approved`/`APPROVE`, `reject`/`rejected`.
- **Evidence flags** (`contact_confirmed`, `meeting_completed`, `offer_acknowledged`): `true`, `"true"`, `"yes"`, `1`.
- **Review queue** `status`: any case.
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

Rejections raise `CRMIngestRejected(code, message, field_errors, status_code)`; nothing is
written. The same `event_id` with the same payload returns the stored receipt; with a different
payload it is rejected as `event_conflict`.
