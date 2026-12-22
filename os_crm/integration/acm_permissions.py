"""CRM ACM permission declarations."""

from os_acm.integration.permissions import add_permission

add_permission("crm.customer.list", "List and search CRM customers")
add_permission("crm.customer.read", "Read a CRM customer")
add_permission("crm.customer.create", "Create CRM customers")
add_permission("crm.customer.update", "Update CRM customers")

add_permission("crm.inquiry.create", "Create CRM inquiries directly in CRM")
add_permission("crm.inquiry.list", "List own CRM inquiries")
add_permission("crm.inquiry.list.all", "List and read all CRM inquiries")
add_permission("crm.inquiry.read", "Read a CRM inquiry, its activities and history")
add_permission("crm.inquiry.update", "Update allowed master fields of own CRM inquiries")
add_permission("crm.inquiry.manage.all", "Act on CRM inquiries owned by other employees")
add_permission("crm.inquiry.transition", "Request CRM inquiry stage and outcome transitions")
add_permission(
    "crm.inquiry.review",
    "Approve or reject CRM inquiry transitions from lower-hierarchy roles",
)
add_permission("crm.inquiry.reopen", "Reopen closed CRM inquiries")

add_permission("crm.activity.create", "Log activities on CRM inquiries")
add_permission("crm.activity.void", "Void activities on CRM inquiries")

add_permission("crm.quotation.manage", "Create and send CRM quotations")

add_permission("crm.report.read", "Read CRM reports for own inquiries")
add_permission("crm.report.read.all", "Read CRM reports for all inquiries")

add_permission("crm.master.manage", "Manage CRM lookup values and products")
