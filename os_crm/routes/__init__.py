from os_crm.routes.customers import router as customers_router
from os_crm.routes.inquiries import router as inquiries_router
from os_crm.routes.masters import router as masters_router
from os_crm.routes.reports import router as reports_router
from os_crm.routes.transitions import router as transitions_router

__all__ = [
    "customers_router",
    "inquiries_router",
    "masters_router",
    "reports_router",
    "transitions_router",
]
