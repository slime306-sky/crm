# os-crm (Customer Relationship Management)

CRM module of the OS FastAPI modular monolith. CRM owns **customers**, the **inquiry
lifecycle** and **complaint tickets**. Inquiries come in from OMS Sales DARs (or are created in
CRM), move through seven stages with verified evidence, and close with a reviewer-approved order
outcome. Complaints are logged in CRM against a customer and, where applicable, a confirmed sale
(CFM inquiry) and its product line; they are auto-routed to the least busy eligible handler and
close only on customer feedback that confirms the resolution.

- Inquiry design: [docs/superpowers/specs/2026-12-22-crm-inquiry-design.md](docs/superpowers/specs/2026-12-22-crm-inquiry-design.md)
- Complaint design: [docs/superpowers/specs/2026-12-23-crm-complaints-design.md](docs/superpowers/specs/2026-12-23-crm-complaints-design.md)
- API: [api_contract.md](api_contract.md)

## How it connects

| Module | How |
|---|---|
| Auth | Bearer tokens are verified with `os_acm.services.access.get_current_user` (Auth identity must be active and verified). |
| ACM | Permissions (`crm.*`, declared in `os_crm/integration/acm_permissions.py`) and role levels are checked in-process with `os_acm`. |
| OMS | OMS imports **only** `os_crm.integration` (`ingest_dar_sales`, `ingest_dar_correction`, `void_dar_activity`, `search_customers`, `get_customer`, `get_inquiry`, `get_masters`). No HTTP between modules. |

## Ready for one database

When all modules are hosted as one app on one Postgres database, CRM does not clash:

- every table, index and constraint name starts with `crm_`; no native Postgres enum types;
- migrations are tracked in `alembic_version_crm`, not the shared `alembic_version`;
- no foreign keys to other modules' tables (user, employee and DAR ids are plain UUIDs);
- integration functions accept the caller's `session`; CRM then writes inside a SAVEPOINT and
  never commits, so the DAR and CRM rows commit together.

## Lifecycle

Stages: `UCC → UFA → I&M → FFI → OFR → (UNG ⇄ FFO)`. Outcomes: `CFM` (from FFO), `LOS`/`CNL`
(from any stage). Leaving UCC — forward or closing — needs **7 eligible calls** (completed
`CALL` activities with a response other than `NA` and a non-blank remark). Outcomes need approval
by a user with `crm.inquiry.review` and a **higher ACM role level** than the requester. The policy
is code (`os_crm/policy.py`, version `2026-12-v1`).

## Complaints

Phases `CREATE → PROBLEM → SOLUTION → FEEDBACK`, then `CLOSED` (a status). Each move checks the
ticket's own fields; feedback with `resolution_accepted = true` closes the ticket, `false` sends it
back to `PROBLEM` in a new cycle (earlier cycles are kept). Routing ranks eligible handlers
(available profile + category mapping + `crm.complaint.handle`) by fewest open tickets, then most
resolved in the category, then lowest sequence, under a lock on the settings row. Attachments are
stored under `CRM_UPLOAD_DIR` (default `/app/uploads`; mount a volume there).

## Local setup & tests

```bash
pip install -e ".[server,test]"
alembic upgrade head
uvicorn os_crm.main:app --reload
pytest
```

Environment: `APP_ENV`, `CRM_DATABASE_URL`, plus `AUTH_DATABASE_URL`, `ACM_DATABASE_URL`
(see `.env.example`).
