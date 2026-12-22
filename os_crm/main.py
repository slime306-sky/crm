import os
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm.exc import StaleDataError

from os_crm.core.errors import CRMError, install_error_handlers
from os_crm.routes import (
    customers_router,
    inquiries_router,
    masters_router,
    reports_router,
    transitions_router,
)


def create_app() -> FastAPI:
    """Create the CRM FastAPI application."""
    application = FastAPI(title="CRM Module")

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
        ],
        expose_headers=["X-Request-ID"],
    )

    @application.middleware("http")
    async def attach_request_id(request: Request, call_next):
        request_id = request.headers.get("x-request-id", str(uuid.uuid4()))[:100]
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        return response

    install_error_handlers(application)

    @application.exception_handler(StaleDataError)
    async def _stale(request: Request, _error: StaleDataError):
        handler = application.exception_handlers[CRMError]
        return await handler(
            request,
            CRMError(
                409, "stale_version", "The inquiry was changed concurrently; reload and retry."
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
    return application


app = create_app()
