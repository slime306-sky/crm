# CRM Software — Requirements Compliance Status & Deferred Gaps

**Project:** `os-crm` (`crm/`)
**Last Updated:** 2026-12-28

---

## Executive Summary

| # | Requirement Area | Status | Notes |
|---|---|---|---|
| 1 | **Inquiry Management** | ✅ Met | 7 stages, 7-call gate, DAR/OMS intake, dimensional filtering, append-only history |
| 2 | **Customer Management** | ✅ Met | CRUD, OMS intake, audit history (`crm_customer_history`), unified interaction timeline, financial view/reports, churn/conversion/rating analytics, general customer document storage |
| 3 | **Workflows (8 Fixed)** | ⚠️ 6 of 8 Met | Lead routing (#1), Follow-up automation (#2), Stage progression (#3), Quotation gen/send (#4), Quotation approval (#5), Complaint tickets (#7) implemented. **Deferred:** Order-to-accounting handoff (#6) and Analytics feed pipeline (#8) |
| 4 | **Complaint Management** | ✅ Met | 4 phases, sale ID & line tracing, category auto-routing, mandatory feedback closure, history, analytics |
| 5 | **Quotation & Invoices** | ⚠️ Mostly Met | Auto-generation, discount-threshold multilevel approval, invoice from accepted quote, PDF downloads & history met. **Deferred:** WhatsApp PDF attachment delivery & document backup/archive system |
| 6 | **Access Control** | ✅ Met | 60+ granular ACM permissions, per-stage inquiry access rules & field locks (`crm_stage_access_rules`), customer `org_id` isolation & configurable PII masking |
| 7 | **History & Document Mgmt** | ✅ Met | Centralized storage for quotations/invoices, complaint attachments, and general customer/sale documents + unified parameterized history (`GET /crm/history`) |
| 8 | **Analytics** | ✅ Met | Inquiry reports (including `group_by=customer`), Customer reports (churn/conversion/ratings/LTV), Complaint reports, and Quotation/Invoice Document reports (`GET /crm/reports/documents`) |

---

## Completed Gaps (Implemented & Verified)

- **Gap 1 — Customer Audit History, Interaction Timeline & General Customer Documents** (`0004_crm_customer_history_docs`)
  - `GET /crm/customers/{customer_id}/history`
  - `GET /crm/customers/{customer_id}/interactions`
  - `POST/GET/DELETE /crm/customers/{customer_id}/documents`, `GET .../download`
- **Gap 2 — Customer Financials & Customer Analytics**
  - `GET /crm/customers/{customer_id}/financials`
  - `GET /crm/customers/{customer_id}/analytics`
  - `GET /crm/reports/customers`
  - `GET /crm/reports/inquiries` extended with `customer_id` filter and `group_by=customer`
- **Gap 3 — Lead Auto-Routing Workflow (Workflow #1)** (`0005_crm_lead_routing`)
  - `GET/PATCH /crm/workflows/lead-routing/settings`
  - `GET/POST/PATCH/DELETE /crm/workflows/lead-routing/rules`
  - `POST /crm/inquiries/{inquiry_id}/auto-route` + auto-routing hooks on CRM & OMS DAR intake
- **Gap 4 — Follow-up Automation & Background Worker Loop (Workflow #2)** (`0006_crm_followup_automation`)
  - `GET /crm/workflows/followups/due`, `POST /crm/workflows/followups/run`
  - `GET /crm/workflows/followups/reminders`, `POST /crm/workflows/followups/reminders/{id}/ack`
  - Optional FastAPI lifespan worker loop (`CRM_ENABLE_BACKGROUND_WORKERS`)
- **Gap 8 — Per-Stage Inquiry Access Control & Customer Org/PII Scoping** (`0007_crm_stage_access`)
  - 14 per-stage inquiry ACM permissions + `crm.customer.list.all` + `crm.customer.pii.read`
  - `GET /crm/workflows/stage-access`, `PUT /crm/workflows/stage-access/{stage}`
  - Enforced `org_id` isolation across customer endpoints + configurable `CRM_ENFORCE_CUSTOMER_PII_MASKING`
- **Gap 9 — Unified Parameterized History & Quotation/Invoice Analytics**
  - `GET /crm/history` (cross-entity parameterized search with org & permission scoping)
  - `GET /crm/reports/documents` (values, discount distribution, approval turnaround, delivery performance)

---

## Remaining Gaps (Deferred for Later)

### 1. Order-to-Accounting Handoff (Workflow #6 — Deferred)
- Emit `order.confirmed` event into `crm_outbox_jobs` when an inquiry closes as `CFM` (`os_crm/services/transitions.py`).
- Add dedicated accounting handoff endpoints (`GET /crm/workflows/accounting-handoff`, dispatch/ack) and webhook/in-process accounting consumer wiring.

### 2. Analytics Feed Pipeline (Workflow #8 — Deferred)
- Add `crm_analytics_snapshots` table and scheduled/on-demand `analytics_pipeline` service publishing normalized cross-domain KPIs and `analytics.snapshot_published` outbox events.

### 3. WhatsApp PDF Attachment Delivery & Document Backups (Deferred)
- Upgrade `MetaCloudWhatsAppProvider.send()` (`os_crm/services/doc_delivery.py`) to upload `pdf_bytes` via the WhatsApp Cloud Media API and send `"type": "document"` instead of text-only notifications.
- Add verified ZIP/cloud backup archiving (`crm_document_backups`, backup endpoints, and optional secondary storage sync).
