"""Pure-ASGI middleware (no ``BaseHTTPMiddleware``: it buffers/breaks SSE streams).

* ``RequestContextMiddleware`` - request id, security headers, rate-limit headers,
  Prometheus HTTP metrics and one structured access-log line per request.
* ``BodyLimitMiddleware``      - hard caps on request body size **before** the
  body is parsed.  FastAPI parses multipart forms *before* running dependencies,
  so without this an anonymous client could make the server spool gigabytes to
  disk before ever receiving a 401.  Upload routes additionally require a
  syntactically valid, unexpired bearer token before a single body byte is read.
"""
import json
import time
from typing import Dict, Optional

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.core.auth import decode_token
from app.core.context import reset_request_context, sanitize_request_id, set_request_context
from app.core.exceptions import UnauthorizedError
from app.core.logging import get_logger
from app.core.metrics import HTTP_DURATION, HTTP_REQUESTS

logger = get_logger("http")

_QUIET_PATHS = ("/health", "/ready", "/metrics")
_JSON_BODY_LIMIT = 1 * 1024 * 1024


async def _send_json(send: Send, status: int, payload: dict, headers: Optional[Dict[str, str]] = None) -> None:
    body = json.dumps(payload).encode()
    raw = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    raw += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": raw})
    await send({"type": "http.response.body", "body": body})


def route_template(scope: Scope) -> str:
    """Low-cardinality route label, e.g. ``/api/v1/documents/{document_id}``.

    FastAPI >= 0.16x wraps included routers, so ``scope["route"].path`` is only the
    path *relative to the include prefix*.  Rebuild the full template from the real
    path by masking the matched path parameters.  Requests that never reached a
    route (404s, rejections by earlier middleware) share one ``unmatched`` label so a
    scanner cannot create unbounded metric series.
    """
    if scope.get("route") is None:
        return "unmatched"
    path = scope["path"]
    for name, value in (scope.get("path_params") or {}).items():
        text = str(value)
        index = path.rfind(text)
        if text and index >= 0:
            path = f"{path[:index]}{{{name}}}{path[index + len(text):]}"
    return path


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        request_id = sanitize_request_id(Headers(scope=scope).get("x-request-id"))
        tokens = set_request_context(request_id)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500
        response_started = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Cache-Control", "no-store")
                headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
                if settings.is_production:
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
                limit = state.get("rate_limit")
                if limit is not None and limit.limit:
                    for key, value in limit.headers().items():
                        headers.setdefault(key, value)
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception as exc:
                if response_started:
                    raise
                # Answered *inside* the stack (not by Starlette's outermost ServerErrorMiddleware) so
                # the response still carries X-Request-ID, security headers and CORS headers.
                logger.error(
                    "Unhandled exception",
                    extra={"path": scope["path"], "method": scope["method"], "error": type(exc).__name__},
                    exc_info=exc,
                )
                await _send_json(
                    send_wrapper, 500, {"detail": "Internal server error", "code": "internal_error", "request_id": request_id}
                )
        finally:
            elapsed = time.perf_counter() - started
            template = route_template(scope)
            HTTP_REQUESTS.labels(method=scope["method"], route=template, status=str(status_code)).inc()
            HTTP_DURATION.labels(method=scope["method"], route=template).observe(elapsed)
            level = logger.debug if scope["path"].endswith(_QUIET_PATHS) and status_code < 400 else logger.info
            level(
                "request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "route": template,
                    "status": status_code,
                    "duration_ms": round(elapsed * 1000, 1),
                    "client": (scope.get("client") or ("-",))[0],
                    "user_id": state.get("user_id", "-"),
                },
            )
            reset_request_context(tokens)


class _BodyTooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Reject oversized bodies early; gate upload routes behind a valid token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _limit_for(path: str) -> int:
        s = get_settings()
        if path.endswith("/documents/upload-batch"):
            return s.max_batch_size_bytes + _JSON_BODY_LIMIT
        if path.endswith("/documents/upload"):
            return s.max_file_size_bytes + _JSON_BODY_LIMIT
        return _JSON_BODY_LIMIT

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        request_id = scope.get("state", {}).get("request_id")
        path = scope["path"]
        headers = Headers(scope=scope)
        settings = get_settings()
        is_upload = "/documents/upload" in path

        if is_upload and settings.auth_enabled:
            auth = headers.get("authorization", "")
            try:
                scheme, _, token = auth.partition(" ")
                if scheme.lower() != "bearer" or not token:
                    raise UnauthorizedError()
                decode_token(token)  # signature + expiry only; full checks run in the dependency
            except UnauthorizedError as exc:
                await _send_json(
                    send, 401, {"detail": exc.public_message, "code": exc.code, "request_id": request_id}, exc.headers
                )
                return

        limit = self._limit_for(path)
        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            await _send_json(
                send,
                413,
                {"detail": "The request body is too large.", "code": "payload_too_large", "request_id": request_id},
            )
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        response_started = False

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
            await _send_json(
                send,
                413,
                {"detail": "The request body is too large.", "code": "payload_too_large", "request_id": request_id},
            )

