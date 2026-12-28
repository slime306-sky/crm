"""CRM ACM permission declarations."""

from os_acm.integration.permissions import add_permission

add_permission("crm.customer.list", "List and search CRM customers")
add_permission("crm.customer.list.all", "List and read all organization CRM customers")
add_permission("crm.customer.read", "Read a CRM customer")
add_permission(
    "crm.customer.pii.read", "Read unmasked personal contact and tax details of CRM customers"
)
add_permission("crm.customer.create", "Create CRM customers")
add_permission("crm.customer.update", "Update CRM customers")
add_permission("crm.customer.document.manage", "Upload and manage general CRM customer documents")

add_permission("crm.inquiry.create", "Create CRM inquiries directly in CRM")
add_permission("crm.inquiry.list", "List own CRM inquiries")
add_permission("crm.inquiry.list.all", "List and read all CRM inquiries")
add_permission("crm.inquiry.read", "Read a CRM inquiry, its activities and history")
add_permission("crm.inquiry.update", "Update allowed master fields of own CRM inquiries")
add_permission("crm.inquiry.manage.all", "Act on CRM inquiries owned by other employees")
add_permission("crm.inquiry.transition", "Request CRM inquiry stage and outcome transitions")
add_permission("crm.inquiry.stage.ucc.edit", "Edit CRM inquiries in stage UCC")
add_permission("crm.inquiry.stage.ucc.transition", "Transition CRM inquiries out of stage UCC")
add_permission("crm.inquiry.stage.ufa.edit", "Edit CRM inquiries in stage UFA")
add_permission("crm.inquiry.stage.ufa.transition", "Transition CRM inquiries out of stage UFA")
add_permission("crm.inquiry.stage.im.edit", "Edit CRM inquiries in stage I&M")
add_permission("crm.inquiry.stage.im.transition", "Transition CRM inquiries out of stage I&M")
add_permission("crm.inquiry.stage.ffi.edit", "Edit CRM inquiries in stage FFI")
add_permission("crm.inquiry.stage.ffi.transition", "Transition CRM inquiries out of stage FFI")
add_permission("crm.inquiry.stage.ofr.edit", "Edit CRM inquiries in stage OFR")
add_permission("crm.inquiry.stage.ofr.transition", "Transition CRM inquiries out of stage OFR")
add_permission("crm.inquiry.stage.ung.edit", "Edit CRM inquiries in stage UNG")
add_permission("crm.inquiry.stage.ung.transition", "Transition CRM inquiries out of stage UNG")
add_permission("crm.inquiry.stage.ffo.edit", "Edit CRM inquiries in stage FFO")
add_permission("crm.inquiry.stage.ffo.transition", "Transition CRM inquiries out of stage FFO")
add_permission(
    "crm.inquiry.review",
    "Approve or reject CRM inquiry transitions from lower-hierarchy roles",
)
add_permission("crm.inquiry.reopen", "Reopen closed CRM inquiries")

add_permission("crm.activity.create", "Log activities on CRM inquiries")
add_permission("crm.activity.void", "Void activities on CRM inquiries")

add_permission("crm.quotation.manage", "Create and send CRM quotations")
add_permission("crm.quotation.read", "Read CRM quotations, previews, downloads and history")
add_permission("crm.quotation.approve", "Approve or reject CRM quotations within assigned scope")
add_permission("crm.quotation.approve.l1", "Level 1 (Sales Manager) quotation discount approval")
add_permission("crm.quotation.approve.l2", "Level 2 (Department Head) quotation discount approval")
add_permission("crm.quotation.approve.finance", "Level 3 (Finance) quotation discount approval")
add_permission(
    "crm.quotation.approve.executive", "Level 4 (Executive Authority) quotation discount approval"
)
add_permission("crm.quotation.customer_decision", "Record customer quotation acceptance or decline")

add_permission("crm.invoice.create", "Create CRM invoice drafts from accepted quotations")
add_permission("crm.invoice.read", "Read CRM invoices, previews, downloads and history")
add_permission("crm.invoice.approve", "Approve, reject or void CRM invoices (Finance)")
add_permission("crm.invoice.send", "Deliver finalized CRM invoices via email and WhatsApp")

add_permission("crm.document.read.all", "Read all organization quotations and invoices")
add_permission(
    "crm.document.manage.all", "Manage and recover any organization quotation or invoice"
)
add_permission("crm.document.template.manage", "Manage versioned quotation and invoice templates")
add_permission("crm.document.policy.manage", "Manage discount and invoice approval policies")
add_permission("crm.document.outbox.manage", "Inspect and dispatch CRM document outbox events")

add_permission("crm.report.read", "Read CRM reports for own inquiries")
add_permission("crm.report.read.all", "Read CRM reports for all inquiries")
add_permission(
    "crm.history.read",
    "Search unified CRM history across customers, inquiries, complaints and documents",
)

add_permission("crm.master.manage", "Manage CRM lookup values and products")
add_permission("crm.workflow.manage", "Configure and trigger CRM workflow automations")

add_permission(
    "crm.complaint.create", "Log complaint tickets and edit their intake while in CREATE"
)
add_permission("crm.complaint.list", "List complaint tickets they created or are assigned")
add_permission("crm.complaint.list.all", "List and read all complaint tickets")
add_permission("crm.complaint.read", "Read complaint tickets they may see, with history and files")
add_permission("crm.complaint.handle", "Be assignable and work complaint tickets assigned to them")
add_permission("crm.complaint.manage.all", "Work any complaint ticket")
add_permission("crm.complaint.assign", "Assign, reassign and auto-route complaint tickets")
add_permission("crm.complaint.reopen", "Reopen closed complaint tickets")
add_permission("crm.complaint.category.manage", "Manage complaint categories and mappings")
add_permission("crm.complaint.settings.manage", "Manage auto-assignment and handler profiles")
add_permission("crm.complaint.report", "Complaint analytics for own tickets")
add_permission("crm.complaint.report.all", "Complaint analytics for all tickets")
