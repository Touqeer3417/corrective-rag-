"""Structured logging configuration (JSON lines in production).

* Every record carries ``request_id`` / ``user_id`` from the request context.
* ``logger.info("msg", extra={"k": "v"})`` extras are emitted as top-level JSON
  fields (the previous formatter looked for a non-existent ``record.extra``
  attribute and silently dropped them).
* Secrets that slip into messages or tracebacks (API keys, bearer tokens, JWTs,
  passwords in connection strings) are redacted before they are written.
"""
import json
import logging
import re
import sys
from typing import Any, Dict

from app.config import get_settings
from app.core.context import request_id_var, user_id_var

_RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "request_id",
    "user_id",
    "taskName",
}

_REDACTIONS = [
    (re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}"), "Bearer [REDACTED]"),
    (
        re.compile(r"(?i)(api[_-]?key|secret[_-]?key|secret|password|passwd|token)(\"?\s*[:=]\s*\"?)[^\s\"',}&]+"),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(://[^:/@\s]+):[^@/\s]+@"), r"\1:[REDACTED]@"),
]


def redact(text: str) -> str:
    """Mask credentials in free text."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class ContextFilter(logging.Filter):
    """Attach request-scoped values to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get() or "-"
        record.user_id = user_id_var.get() or "-"
        return True


class JSONFormatter(logging.Formatter):
    """JSON formatter for structured logging."""

    def format(self, record: logging.LogRecord) -> str:
        log_data: Dict[str, Any] = {
            "timestamp": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
            "request_id": getattr(record, "request_id", None) or request_id_var.get() or "-",
        }
        user_id = getattr(record, "user_id", None) or user_id_var.get()
        if user_id:
            log_data["user_id"] = user_id
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            log_data[key] = redact(value) if isinstance(value, str) else value
        if record.exc_info:
            log_data["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(log_data, default=str)


class RedactingTextFormatter(logging.Formatter):
    """Human readable formatter used in development."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging() -> logging.Logger:
    """Configure application logging (idempotent)."""
    settings = get_settings()
    logger = logging.getLogger("crag")
    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))

    use_json = settings.is_production or not settings.debug
    if use_json:
        formatter: logging.Formatter = JSONFormatter()
    else:
        formatter = RedactingTextFormatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | [%(request_id)s] %(message)s"
        )

    if not any(getattr(h, "_crag_handler", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler._crag_handler = True  # type: ignore[attr-defined]
        handler.addFilter(ContextFilter())
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.propagate = False

        # Route third-party server loggers through the same handler so *all*
        # output is structured; access logging is done by our own middleware.
        for name in ("uvicorn.error", "rq.worker"):
            lib_logger = logging.getLogger(name)
            lib_logger.handlers = [handler]
            lib_logger.propagate = False
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("botocore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Get a named logger."""
    return logging.getLogger(f"crag.{name}")
