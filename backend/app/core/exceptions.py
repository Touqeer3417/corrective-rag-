"""Custom exception hierarchy for the application.

Two families:

* ``AppError`` subclasses are *safe to show to API clients*.  Their
  ``public_message`` is deliberately written for end users and is returned as-is
  by the global exception handler together with a stable machine readable
  ``code``.
* Everything else (``IngestionError`` ... plus arbitrary exceptions) is treated
  as an internal failure: the details are logged server-side with the request id
  and the client only receives a generic message.
"""
from typing import Any, Dict, Optional


class CRAGException(Exception):
    """Base exception for the CRAG application."""


class AppError(CRAGException):
    """An error whose message is safe to return to API clients."""

    status_code: int = 500
    code: str = "internal_error"
    default_message: str = "Internal server error"

    def __init__(
        self,
        message: Optional[str] = None,
        *,
        headers: Optional[Dict[str, str]] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.public_message = message or self.default_message
        self.headers = headers or {}
        self.details = details or {}
        super().__init__(self.public_message)


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"
    default_message = "Bad request"


class DocumentValidationError(AppError):
    """Raised when document validation fails (type, size, content, ...)."""

    status_code = 400
    code = "invalid_document"
    default_message = "The uploaded document is not valid"


class UnsupportedMediaTypeError(DocumentValidationError):
    status_code = 415
    code = "unsupported_media_type"
    default_message = "Unsupported file type"


class PayloadTooLargeError(DocumentValidationError):
    status_code = 413
    code = "payload_too_large"
    default_message = "The request is too large"


class UnauthorizedError(AppError):
    status_code = 401
    code = "unauthorized"
    default_message = "Authentication required"

    def __init__(self, message: Optional[str] = None, **kwargs: Any) -> None:
        headers = kwargs.pop("headers", None) or {}
        headers.setdefault("WWW-Authenticate", "Bearer")
        super().__init__(message, headers=headers, **kwargs)


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"
    default_message = "You do not have permission to perform this action"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    default_message = "Resource not found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    default_message = "The request conflicts with the current state of the resource"


class RateLimitedError(AppError):
    status_code = 429
    code = "rate_limited"
    default_message = "Too many requests. Please slow down and try again shortly."

    def __init__(self, message: Optional[str] = None, *, retry_after: int = 1, **kwargs: Any) -> None:
        headers = kwargs.pop("headers", None) or {}
        headers["Retry-After"] = str(max(1, int(retry_after)))
        super().__init__(message, headers=headers, **kwargs)
        self.retry_after = max(1, int(retry_after))


class BudgetExceededError(AppError):
    """Per-request or per-user token / cost budget exhausted."""

    status_code = 429
    code = "budget_exceeded"
    default_message = "The usage budget for this request or account has been exhausted."


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
    default_message = "The service is temporarily unavailable. Please try again shortly."


class UpstreamTimeoutError(AppError):
    status_code = 504
    code = "timeout"
    default_message = "The request took too long to complete. Please try again."


class UpstreamError(AppError):
    status_code = 502
    code = "upstream_error"
    default_message = "An upstream service failed. Please try again shortly."


# ---------------------------------------------------------------------------
# Internal (never shown verbatim to clients)
# ---------------------------------------------------------------------------
class IngestionError(CRAGException):
    """Raised when document ingestion fails permanently (bad file, no text, ...)."""


class TransientIngestionError(CRAGException):
    """Raised for failures worth retrying (network, upstream outage, ...)."""


class RetrievalError(CRAGException):
    """Raised when document retrieval fails."""


class GenerationError(CRAGException):
    """Raised when answer generation fails."""


class VectorStoreError(CRAGException):
    """Raised when vector store operations fail."""


class VectorDimensionMismatchError(VectorStoreError):
    """The embedding dimension differs from the existing collection.

    Never auto-repaired: recreating the collection would destroy every
    indexed document.  An operator must run a deliberate re-index.
    """


class BM25IndexError(CRAGException):
    """Raised when BM25 index operations fail."""


class ObjectStoreError(CRAGException):
    """Raised when the object/file store fails."""


class ObjectNotFoundError(ObjectStoreError):
    """Raised when an object key does not exist."""


class ConfigurationError(CRAGException):
    """Raised when the runtime configuration is inconsistent."""
