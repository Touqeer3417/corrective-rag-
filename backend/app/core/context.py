"""Request-scoped context shared by logging, metrics, rate limiting and tracing.

``asyncio.to_thread`` copies the current ``contextvars`` context into the worker
thread, so values set in the async request handler are visible inside the
(synchronous) RAG pipeline that runs in a thread.
"""
import re
import secrets
from contextvars import ContextVar, Token
from typing import Optional

request_id_var: ContextVar[Optional[str]] = ContextVar("request_id", default=None)
user_id_var: ContextVar[Optional[str]] = ContextVar("user_id", default=None)

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")


def new_request_id() -> str:
    return secrets.token_hex(8)


def sanitize_request_id(candidate: Optional[str]) -> str:
    """Accept a client supplied ``X-Request-ID`` only if it is a short, boring
    token (prevents log injection); otherwise mint a fresh one."""
    if candidate and _SAFE_REQUEST_ID.match(candidate):
        return candidate
    return new_request_id()


def get_request_id() -> Optional[str]:
    return request_id_var.get()


def set_request_context(request_id: str, user_id: Optional[str] = None) -> tuple[Token, Token]:
    return request_id_var.set(request_id), user_id_var.set(user_id)


def reset_request_context(tokens: tuple[Token, Token]) -> None:
    request_id_var.reset(tokens[0])
    user_id_var.reset(tokens[1])
