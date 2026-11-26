"""Global exception handlers: safe client responses + structured server-side logs.

Every error body keeps FastAPI's ``detail`` key (existing clients read it) and
adds a stable ``code`` and the ``request_id`` so a user can quote it to support
while the full exception (with traceback) is only written to the server log.
"""
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import get_request_id
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger("api.errors")

_STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
}


def _body(detail, code: str, request: Request | None = None) -> dict:
    request_id = get_request_id()
    if request_id is None and request is not None:  # context already torn down (outermost handler)
        request_id = request.scope.get("state", {}).get("request_id")
    return {"detail": detail, "code": code, "request_id": request_id}


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    if exc.status_code >= 500:
        logger.error("Application error", extra={"code": exc.code, "path": request.url.path}, exc_info=exc)
    return JSONResponse(_body(exc.public_message, exc.code), status_code=exc.status_code, headers=exc.headers)


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _STATUS_CODES.get(exc.status_code, "http_error")
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
    return JSONResponse(_body(detail, code), status_code=exc.status_code, headers=getattr(exc, "headers", None))


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Keep only location/message/type: FastAPI's default also echoes the submitted
    # input (which may be a document body or a credential) back to the client.
    errors = [
        {"loc": list(err.get("loc", ())), "msg": str(err.get("msg", "Invalid value")), "type": err.get("type", "value_error")}
        for err in exc.errors()
    ]
    return JSONResponse(_body(errors, "validation_error"), status_code=422)


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "Unhandled exception",
        extra={"path": request.url.path, "method": request.method, "error": type(exc).__name__},
        exc_info=exc,
    )
    request_id = request.scope.get("state", {}).get("request_id")
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(_body("Internal server error", "internal_error", request), status_code=500, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
