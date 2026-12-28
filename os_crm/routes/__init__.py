from os_crm.routes.complaint_config import categories_router as complaint_categories_router
from os_crm.routes.complaint_config import settings_router as complaint_settings_router
from os_crm.routes.complaints import reroute_router as complaint_reroute_router
from os_crm.routes.complaints import router as complaints_router
from os_crm.routes.customers import router as customers_router
from os_crm.routes.document_admin import outbox_router as document_outbox_router
from os_crm.routes.document_admin import policies_router as approval_policies_router
from os_crm.routes.document_admin import templates_router as document_templates_router
from os_crm.routes.documents import (
    approval_steps_router,
    deliveries_router,
    documents_router,
    quotations_router,
    revisions_router,
    webhooks_router,
)
from os_crm.routes.history import router as history_router
from os_crm.routes.inquiries import router as inquiries_router
from os_crm.routes.masters import router as masters_router
from os_crm.routes.reports import router as reports_router
from os_crm.routes.transitions import router as transitions_router
from os_crm.routes.workflows import router as workflows_router

__all__ = [
    "approval_policies_router",
    "approval_steps_router",
    "complaint_reroute_router",
    "complaints_router",
    "complaint_categories_router",
    "complaint_settings_router",
    "customers_router",
    "deliveries_router",
    "document_outbox_router",
    "document_templates_router",
    "documents_router",
    "history_router",
    "inquiries_router",
    "masters_router",
    "quotations_router",
    "reports_router",
    "revisions_router",
    "transitions_router",
    "webhooks_router",
    "workflows_router",
]
