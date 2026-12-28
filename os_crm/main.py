import asyncio
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm.exc import StaleDataError

from os_crm.core.config import settings
from os_crm.core.errors import CRMError, install_error_handlers
from os_crm.routes import (
    approval_policies_router,
    approval_steps_router,
    complaint_categories_router,
    complaint_reroute_router,
    complaint_settings_router,
    complaints_router,
    customers_router,
    deliveries_router,
    document_outbox_router,
    document_templates_router,
    documents_router,
    history_router,
    inquiries_router,
    masters_router,
    quotations_router,
    reports_router,
    revisions_router,
    transitions_router,
    webhooks_router,
    workflows_router,
)
from os_crm.services.history import request_id_var
from os_crm.services.workers import worker_loop

_UNPREFIXED = (
    "masters",
    "customers",
    "inquiries",
    "transitions",
    "reports",
    "health",
    "complaints",
    "complaint-categories",
    "complaint-settings",
    "documents",
    "quotations",
    "revisions",
    "approval-steps",
    "deliveries",
    "webhooks",
    "document-templates",
    "approval-policies",
    "outbox-events",
    "workflows",
    "history",
)


class CrmPrefixFallback:
    """Route ``/masters/...`` to ``/crm/masters/...`` when a client leaves out the ``/crm`` part.

    Behind the proxy the public URL is ``/backend/lets/crm/crm/...``; the doubled ``crm`` is easy
    to drop. Only the standalone app gets this: in the monolith, un-prefixed paths belong to
    other modules.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            root = scope.get("root_path", "")
            path = scope["path"]
            has_root = bool(root) and path.startswith(root)
            route_path = path[len(root) :] if has_root else path
            first = route_path.lstrip("/").split("/", 1)[0]
            if first in _UNPREFIXED:
                new_path = f"{root if has_root else ''}/crm{route_path}"
                scope = dict(scope, path=new_path, raw_path=new_path.encode())
        await self.app(scope, receive, send)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    task: asyncio.Task | None = None
    if settings.enable_background_workers:
        task = asyncio.create_task(worker_loop())
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


def create_app() -> FastAPI:
    """Create the CRM FastAPI application."""
    application = FastAPI(title="CRM Module", lifespan=_lifespan)

    allowed_origins = [
        origin.strip() for origin in os.getenv("ALLOWED_ORIGINS", "").split(",") if origin.strip()
    ]
    if not allowed_origins and os.getenv("APP_ENV") != "production":
        allowed_origins = ["http://localhost:3000", "http://localhost:5173"]

    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "Idempotency-Key",
            "If-Match",
            "X-Org-ID",
        ],
        expose_headers=["X-Request-ID"],
    )

    @application.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = request.headers.get("x-request-id", str(uuid.uuid4()))[:100]
        request.state.request_id = request_id
        request_id_var.set(request_id)

        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        return response

    install_error_handlers(application)
    application.add_middleware(CrmPrefixFallback)

    @application.exception_handler(StaleDataError)
    async def _stale(request: Request, _error: StaleDataError):
        handler = application.exception_handlers[CRMError]
        return await handler(
            request,
            CRMError(
                409, "stale_version", "The record was changed concurrently; reload and retry."
            ),
        )

    @application.get("/crm/health", tags=["crm"])
    async def health() -> dict[str, str]:
        """Return service health status."""
        return {"status": "ok", "module": "crm"}

    application.include_router(customers_router)
    application.include_router(inquiries_router)
    application.include_router(transitions_router)
    application.include_router(masters_router)
    application.include_router(reports_router)
    application.include_router(complaint_categories_router)
    application.include_router(complaint_settings_router)
    application.include_router(complaint_reroute_router)
    application.include_router(complaints_router)
    application.include_router(documents_router)
    application.include_router(quotations_router)
    application.include_router(revisions_router)
    application.include_router(approval_steps_router)
    application.include_router(deliveries_router)
    application.include_router(webhooks_router)
    application.include_router(document_templates_router)
    application.include_router(approval_policies_router)
    application.include_router(document_outbox_router)
    application.include_router(workflows_router)
    application.include_router(history_router)
    return application


app = create_app()
