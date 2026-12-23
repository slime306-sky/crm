from os_crm.routes.complaint_config import categories_router as complaint_categories_router
from os_crm.routes.complaint_config import settings_router as complaint_settings_router
from os_crm.routes.complaints import reroute_router as complaint_reroute_router
from os_crm.routes.complaints import router as complaints_router
from os_crm.routes.customers import router as customers_router
from os_crm.routes.inquiries import router as inquiries_router
from os_crm.routes.masters import router as masters_router
from os_crm.routes.reports import router as reports_router
from os_crm.routes.transitions import router as transitions_router

__all__ = [
    "complaint_reroute_router",
    "complaints_router",
    "complaint_categories_router",
    "complaint_settings_router",
    "customers_router",
    "inquiries_router",
    "masters_router",
    "reports_router",
    "transitions_router",
]
