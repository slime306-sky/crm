# CRM Frontend Changes Guide

This document lists every UI screen, component, API integration, permission guard, and error handler that needs to be added or updated in the frontend to support the new CRM backend capabilities (Gaps 1, 2, 3, 4, 8, and 9).

> **Note:** All endpoints below are mounted under `/crm/...` (and behind the reverse proxy at `/backend/lets/crm/crm/...`). Always send `Authorization: Bearer <token>` and, in multi-org deployments, `X-Org-ID: <org_uuid>`.

---

## 1. Global / Cross-Cutting Frontend Changes

### A. New ACM Permissions to Register in Permission Guards
Update your frontend RBAC/permission helper and role-management UI to recognize these **18 new permissions**:

| Permission | Used For |
|---|---|
| `crm.customer.list.all` | Listing all organization customers |
| `crm.customer.pii.read` | Viewing unmasked customer contact/tax/address PII |
| `crm.customer.document.manage` | Uploading & deleting general customer documents |
| `crm.workflow.manage` | Configuring lead routing, stage access rules, and triggering follow-up automation |
| `crm.history.read` | Accessing the global unified history search page (`/crm/history`) |
| `crm.inquiry.stage.ucc.edit` / `.transition` | Editing / transitioning inquiries in stage `UCC` |
| `crm.inquiry.stage.ufa.edit` / `.transition` | Editing / transitioning inquiries in stage `UFA` |
| `crm.inquiry.stage.im.edit` / `.transition` | Editing / transitioning inquiries in stage `I&M` |
| `crm.inquiry.stage.ffi.edit` / `.transition` | Editing / transitioning inquiries in stage `FFI` |
| `crm.inquiry.stage.ofr.edit` / `.transition` | Editing / transitioning inquiries in stage `OFR` |
| `crm.inquiry.stage.ung.edit` / `.transition` | Editing / transitioning inquiries in stage `UNG` |
| `crm.inquiry.stage.ffo.edit` / `.transition` | Editing / transitioning inquiries in stage `FFO` |

### B. New Backend Error Codes to Handle Globally
Ensure API error interceptors / form handlers handle these codes cleanly:
- `403 stage_access_denied` — User lacks required stage permission or minimum role level. Show an explanatory banner/toast.
- `422 field_locked_in_stage` — One or more submitted inquiry fields are locked in the current stage (`field_errors` maps each locked field name to a message). Highlight those fields inline.
- `403 cross_org_denied` — Resource belongs to another organization. Redirect or display access denied state.
- `409 stale_version` — Optimistic lock conflict on lead routing settings (`PATCH /crm/workflows/lead-routing/settings`). Prompt reload.
- `422 file_type_not_allowed` / `413 file_too_large` — Customer document upload validation errors (max 15 MB; PDF, images, DOCX, XLSX, CSV, TXT).
- `500 checksum_mismatch` — Stored customer document failed SHA-256 integrity check on download.

### C. Customer PII Masking Awareness
When `CRM_ENFORCE_CUSTOMER_PII_MASKING=true` and the logged-in user lacks both `crm.customer.pii.read` and `crm.customer.update`, `GET /crm/customers` and `GET /crm/customers/{id}` return masked values:
- `phone` / `whatsapp_number`: e.g. `********3210`
- `email`: e.g. `c***@example.com`
- `tax_id`: e.g. `***********F1Z5`
- `site_address` / `billing_address`: `"***"`

**Frontend action:**
- Disable click-to-call (`tel:`), `mailto:`, and WhatsApp quick-action links when values contain `*` or the user lacks `crm.customer.pii.read`.
- Never submit masked placeholder values back in a `PATCH /crm/customers/{id}` request (only users with `crm.customer.update` can edit, and they receive unmasked data).

---

## 2. Customer 360° Detail Page (New Tabs)

Upgrade the existing Customer Detail page (`/customers/:customerId`) into a **Customer 360° view** with **5 new tabs** alongside the existing Profile and Complaints tabs:

### Tab 1: Interaction Timeline
- **Endpoint:** `GET /crm/customers/{customer_id}/interactions`
- **Permission:** `crm.customer.read`
- **Query Params:**
  - `kind`: optional (`customer` | `activity` | `inquiry` | `complaint` | `delivery`)
  - `date_from`, `date_to`: optional ISO-8601 timestamps
  - `order`: `desc` (default) | `asc`
  - `limit` (1–200, default 50), `offset`
- **Response (`Page`):** `items[]` with `{ kind, entity_type, entity_id, event_type, occurred_at, actor_id, summary, metadata }`, `total`.
- **UI Requirements:**
  - Vertical chronological feed with category filter pills (`All`, `Activities`, `Inquiries`, `Complaints`, `Deliveries`, `Profile Changes`), date-range picker, and sort toggle.
  - Deep-link each item (`entity_type` + `entity_id`) to the corresponding Inquiry, Complaint, or Document detail view.

### Tab 2: Financial Overview & Ledger
- **Endpoint:** `GET /crm/customers/{customer_id}/financials`
- **Permission:** `crm.customer.read`
- **Response:**
  - `counts`: `{ total_inquiries, open_inquiries, confirmed_orders, lost_inquiries, cancelled_inquiries, quotations, invoices, voided_invoices }`
  - `totals_by_currency[]`: `{ currency, open_pipeline_value, confirmed_order_value, quoted_value, accepted_quotation_value, invoiced_value, invoiced_tax_total, invoiced_discount_total, voided_invoice_value }`
  - `deals[]`, `quotations[]`, `invoices[]`
- **UI Requirements:**
  - Top KPI cards per currency: Open Pipeline, Confirmed Orders, Quoted Value, Invoiced Value (plus Tax/Discount breakdown).
  - Sub-tables for **Deals / Orders**, **Quotations**, and **Invoices** with status badges and links to open each record.

### Tab 3: Customer Analytics (Churn, Conversion & Ratings)
- **Endpoint:** `GET /crm/customers/{customer_id}/analytics?churn_days=90`
- **Permission:** `crm.customer.read`
- **Response:**
  - `conversion`: `{ total_inquiries, open, cfm, los, cnl, denominator, rate, repeat_order_customer }`
  - `churn`: `{ status ("ACTIVE" | "AT_RISK" | "CHURNED" | "NEW"), churn_days_threshold, inactivity_days, last_interaction_at, last_order_at }`
  - `service_ratings`: `{ total_complaints, open_complaints, closed_complaints, feedback_count, rating_count, avg_rating, resolution_acceptance_rate }`
  - `lifetime_value[]`: `{ currency, confirmed_order_value, invoiced_value }`
- **UI Requirements:**
  - Health / Churn status badge (`ACTIVE` green, `AT_RISK` amber, `CHURNED` red, `NEW` blue) with configurable `churn_days` selector (e.g., 30 / 60 / 90 / 180 days).
  - Conversion rate gauge, Repeat Customer badge, Star rating summary (`avg_rating` / 5), and lifetime confirmed vs invoiced value cards.

### Tab 4: Customer Documents (General Repository)
- **Endpoints:**
  - **List:** `GET /crm/customers/{customer_id}/documents` (`category`, `inquiry_id`, `order_id`, `limit`, `offset`) — `crm.customer.read`
  - **Upload:** `POST /crm/customers/{customer_id}/documents` (`multipart/form-data`) — any of `crm.customer.document.manage`, `crm.customer.update`, `crm.customer.create`
    - Fields: `file` (required), `category` (`CONTRACT` | `KYC` | `PO` | `TAX` | `DRAWING` | `REPORT` | `OTHER`), `title?`, `description?`, `inquiry_id?`, `order_id?`
  - **Download:** `GET /crm/customers/{customer_id}/documents/{document_id}/download` — `crm.customer.read`
  - **Delete (soft):** `DELETE /crm/customers/{customer_id}/documents/{document_id}` — uploader or `crm.customer.update` / `crm.customer.document.manage`
- **UI Requirements:**
  - Drag-and-drop upload modal with category dropdown, optional title/description, optional inquiry/order link, and client-side 15 MB size check.
  - Filterable document table (by category / inquiry / order) with file size, uploader, timestamp, download button (authenticated blob download), and delete confirmation modal.

### Tab 5: Customer Audit History
- **Endpoint:** `GET /crm/customers/{customer_id}/history`
- **Permission:** `crm.customer.read`
- **Query Params:** `event_type` (`created`, `updated`, `document_added`, `document_removed`), `date_from`, `date_to`, `limit`, `offset`
- **UI Requirements:**
  - Audit log table showing field-level `before` → `after` diffs from `changes`, `actor_id`, `occurred_at`, and `correlation_id`.

---

## 3. Inquiry Detail & Pipeline Changes

### A. Manual Lead Auto-Route Action
- **Endpoint:** `POST /crm/inquiries/{inquiry_id}/auto-route`
- **Permission:** `crm.workflow.manage` or `crm.inquiry.manage.all`
- **Response:** `{ inquiry_id, routed, rule_id, rule_name, previous_owner_id, owner_id, candidates[] }`
- **UI Requirements:**
  - Add an **"Auto-Route Lead"** button on open inquiries.
  - Show feedback toast indicating which rule matched and the new owner (or "No matching active rule found" if `routed === false`).
  - Render `"lead_routed"` events cleanly in the inquiry history timeline.

### B. Stage-Level Access & Locked Fields UI
- **Endpoint (to preload rules):** `GET /crm/workflows/stage-access` (or gracefully enforce via API error responses if caller lacks workflow read permission).
- **UI Requirements:**
  - On the Inquiry Edit form, visually mark/disable any field listed in `locked_fields` for the inquiry's current `stage` with a lock tooltip (`"Locked in stage <STAGE>"`).
  - Disable/hide Edit or Transition buttons if the user does not meet the current stage's `required_edit_permission` / `required_transition_permission` or `min_role_level` (unless they hold `crm.inquiry.manage.all`).
  - Display `422 field_locked_in_stage` inline on affected fields and `403 stage_access_denied` as an alert.

---

## 4. New Workflow Administration Screens (`/crm/workflows/...`)

Add a **"Workflows"** navigation section (visible to users with `crm.workflow.manage` or `crm.inquiry.manage.all`) with **3 screens**:

### Screen 1: Lead Auto-Routing Configuration
- **Endpoints:**
  - `GET /crm/workflows/lead-routing/settings` → `{ auto_routing_enabled, version, updated_by, updated_at }`
  - `PATCH /crm/workflows/lead-routing/settings` (`crm.workflow.manage`) → Body: `{ auto_routing_enabled, expected_version }`
  - `GET /crm/workflows/lead-routing/rules?include_inactive=false`
  - `POST /crm/workflows/lead-routing/rules` (`crm.workflow.manage`)
  - `PATCH /crm/workflows/lead-routing/rules/{rule_id}` (`crm.workflow.manage`)
  - `DELETE /crm/workflows/lead-routing/rules/{rule_id}` (`crm.workflow.manage`)
- **Rule Form Fields:**
  - `name` (required), `priority` (number 1–10000; lower runs first), `is_active` toggle
  - Optional match criteria: `site_city`, `site_state`, `source_code` (from masters), `application_type_code` (from masters), `product_id` (from products)
  - Assignment target (at least one required): single `assignee_id` **or** multi-select `pool_user_ids[]` (load-balanced by fewest open inquiries)
- **UI Requirements:**
  - Top toggle switch for `auto_routing_enabled` (passes `expected_version` and refreshes on `409 stale_version`).
  - Priority-sorted rule table with Add / Edit / Toggle Active / Delete controls.

### Screen 2: Follow-up Automation & Reminders Queue
- **Endpoints:**
  - `GET /crm/workflows/followups/due?due_within_hours=24&escalation_hours=48` (`crm.inquiry.list` | `crm.inquiry.list.all` | `crm.workflow.manage`)
  - `POST /crm/workflows/followups/run` (`crm.workflow.manage`) → Body: `{ due_within_hours?, escalation_hours? }`
  - `GET /crm/workflows/followups/reminders?status=&reminder_type=&inquiry_id=&limit=50&offset=0`
  - `POST /crm/workflows/followups/reminders/{reminder_id}/ack`
- **UI Requirements:**
  - **My Due & Overdue Follow-ups widget** (also embeddable on the Sales Dashboard): grouped/badged by `state` (`DUE_SOON` blue, `OVERDUE` amber, `ESCALATED` red), showing `inquiry_no`, `stage`, `followup_action_code`, `followup_due_at`, `overdue_hours`, and quick link to log a follow-up activity on the inquiry.
  - **Reminders Inbox:** filterable by `status` (`TRIGGERED` / `ACKNOWLEDGED`) and `reminder_type` (`DUE_SOON` / `OVERDUE` / `ESCALATED`), with a one-click **"Acknowledge"** button per reminder.
  - **Admin Action:** **"Run Follow-up Scan Now"** button (visible only to `crm.workflow.manage`) showing a toast with `{ scanned, triggered_due_soon, triggered_overdue, triggered_escalated, skipped_existing }`.

### Screen 3: Per-Stage Inquiry Access Control Matrix
- **Endpoints:**
  - `GET /crm/workflows/stage-access`
  - `PUT /crm/workflows/stage-access/{stage}` (`crm.workflow.manage`) — `stage` in `UCC`, `UFA`, `IM` (for `I&M`), `FFI`, `OFR`, `UNG`, `FFO`
  - Body: `{ required_edit_permission?, required_transition_permission?, min_role_level, locked_fields[], is_active }`
- **UI Requirements:**
  - 7-row configuration matrix (one row per inquiry stage `UCC` → `FFO`).
  - Columns: Active toggle, Edit Permission selector (suggesting `crm.inquiry.stage.<slug>.edit`), Transition Permission selector (suggesting `crm.inquiry.stage.<slug>.transition`), Min Role Level input, Locked Fields multi-select (`source_code`, `application_type_code`, `site_area`, `site_city`, `site_state`, `site_country`, `requirement`, `estimated_amount`, `currency`, `owner_id`, `products`), and Save button.

---

## 5. New & Updated Analytics / Reports Screens

### A. Updated Inquiry Report (`GET /crm/reports/inquiries`)
- Add **`Customer`** (`group_by=customer`) to the existing "Group By" dropdown.
- Add an optional **Customer selector** (`customer_id`) to the filter bar.

### B. New Customer Analytics Report (`GET /crm/reports/customers`)
- **Permission:** `crm.report.read` or `crm.report.read.all`
- **Query Params:** `churn_days` (default `90`), `date_from`, `date_to`, `is_active`
- **UI Requirements:**
  - Summary KPI strip: Total Customers, Active / At-Risk / Churned / New breakdown, **Churn Rate %**, Repeat Customers, Overall Conversion Rate %, Overall Avg Rating.
  - Multi-currency Confirmed vs Invoiced totals chart.
  - Searchable/sortable customer analytics table (`customer_no`, `name`, `churn_status` badge, `inactivity_days`, `inquiries_total`, `conversion_rate`, `complaints_total`, `avg_rating`, confirmed & invoiced totals) linking each row to the Customer 360° page.

### C. New Quotation & Invoice Analytics Report (`GET /crm/reports/documents`)
- **Permission:** `crm.report.read` | `crm.report.read.all` | `crm.document.read.all`
- **Query Params:** `type` (`QUOTATION` | `INVOICE`), `customer_id`, `date_from`, `date_to`
- **UI Requirements:**
  - Summary KPIs: Total Quotations, Total Invoices, Quote Acceptance Rate %, Quote-to-Invoice Conversion %, Avg & Max Discount %, Auto-Approval Rate %.
  - Charts & Tables:
    - Value & count breakdown by **Document Type & Status** (`by_type_and_status[]`).
    - Discount band distribution (`discounts.by_rule[]`: auto-approved vs L1–L4 escalations).
    - **Approval SLA table** by role scope (`approvals.by_role_scope[]`: `SALES_MANAGER`, `DEPARTMENT_HEAD`, `FINANCE`, `EXECUTIVE` with decided/approved/rejected counts and avg/median turnaround hours).
    - **Delivery Performance** (`deliveries.by_channel[]`: Email vs WhatsApp sent/delivered/read/failed counts and success rate %).

---

## 6. New Global History Explorer (`/history`)

- **Endpoint:** `GET /crm/history`
- **Permission:** any of `crm.history.read`, `crm.report.read`, `crm.report.read.all`, `crm.inquiry.list.all`
- **Query Params:**
  - `entity_type`: `customer` | `inquiry` | `complaint` | `document`
  - `customer_id`, `inquiry_id`, `complaint_id`, `document_id`, `actor_id`
  - `event_type`, `date_from`, `date_to`, `order` (`desc` | `asc`), `limit`, `offset`
- **UI Requirements:**
  - Filterable, paginated global audit log viewer with expandable JSON diff (`changes`), entity badge + deep link, actor display, timestamp, and `reason`.

---

## 7. Deferred Backend Features (No Frontend Work Yet)

These three items were intentionally set aside for a later phase—do not build UI for them until their backend endpoints are added:
1. **Order-to-Accounting Handoff** (Workflow #6)
2. **Analytics Feed Pipeline** (Workflow #8)
3. **WhatsApp PDF Attachment Preview & Document Backup/Archive Management** (Gap 7)
