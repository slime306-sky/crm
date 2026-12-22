"""CRM error contract: ``{code, message, field_errors?, missing_tasks?, correlation_id}``."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class CRMError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        field_errors: dict[str, str] | None = None,
        missing_tasks: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.field_errors = field_errors
        self.missing_tasks = missing_tasks


def not_found(what: str) -> CRMError:
    return CRMError(404, "not_found", f"{what} not found.")


def forbidden() -> CRMError:
    return CRMError(403, "forbidden", "Forbidden")


def _body(request: Request, code: str, message: str, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "message": message}
    body.update({key: value for key, value in extra.items() if value is not None})
    body["correlation_id"] = getattr(request.state, "request_id", None)
    return body


def install_error_handlers(application: FastAPI) -> None:
    @application.exception_handler(CRMError)
    async def _crm_error(request: Request, error: CRMError) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content=_body(
                request,
                error.code,
                error.message,
                field_errors=error.field_errors,
                missing_tasks=error.missing_tasks,
            ),
        )

    @application.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        field_errors = {
            ".".join(str(part) for part in item["loc"] if part != "body"): item["msg"]
            for item in error.errors()
        }
        return JSONResponse(
            status_code=422,
            content=_body(request, "validation", "Invalid request.", field_errors=field_errors),
        )

    @application.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content=_body(request, f"http_{error.status_code}", str(error.detail)),
            headers=getattr(error, "headers", None),
        )
