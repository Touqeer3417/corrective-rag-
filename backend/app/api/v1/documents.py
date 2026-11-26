"""Document upload and management endpoints.

Permissions: list/get/stats = viewer, upload/re-index = editor, delete = admin.
Uploads are validated *synchronously* (type, size, magic bytes, structure) and
then handed to the durable job queue; the response carries ``document_id`` and
``job_id`` so clients can poll ``GET /documents/{id}`` for status.
"""
import hashlib
import os
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Path as PathParam, Query, Response, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.auth import Principal, require_role
from app.core.exceptions import (
    AppError,
    BadRequestError,
    DocumentValidationError,
    NotFoundError,
    PayloadTooLargeError,
)
from app.core.logging import get_logger
from app.core.rate_limit import rate_limited
from app.dependencies import get_doc_service, get_upload_svc
from app.schemas.common import APIResponse
from app.schemas.document import DocumentDeleteResponse, DocumentInfo, DocumentListResponse, DocumentStats
from app.services.document_service import DocumentService
from app.services.upload_service import AcceptedUpload, UploadService

logger = get_logger("api.documents")
router = APIRouter()

DocumentId = PathParam(..., pattern=r"^[A-Za-z0-9\-]{1,64}$", description="Document id")
_STATUSES = "^(pending|processing|indexed|error|deleting)$"


# ==========================================================================
# Upload helpers
# ==========================================================================
async def _spool_upload(file: UploadFile, remaining_budget: Optional[int] = None) -> Tuple[str, int, str]:
    """Stream the upload to a private temp file in 1 MiB chunks.

    Returns ``(path, size, sha256)``.  Enforces the per-file limit (and an
    optional remaining batch budget) *while reading*, so an oversized upload is
    aborted early instead of being fully buffered.
    """
    settings = get_settings()
    limit = settings.max_file_size_bytes
    if remaining_budget is not None:
        limit = min(limit, remaining_budget)
    digest = hashlib.sha256()
    total = 0
    fd, tmp_path = tempfile.mkstemp(prefix="crag-upload-", suffix=".part", dir=settings.upload_tmp_dir or None)
    try:
        with os.fdopen(fd, "wb") as tmp:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise PayloadTooLargeError(
                        f"File exceeds the maximum size of {settings.max_file_size_mb} MB"
                        if limit == settings.max_file_size_bytes
                        else "The batch exceeds the maximum total size"
                    )
                digest.update(chunk)
                tmp.write(chunk)
        return tmp_path, total, digest.hexdigest()
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise


def _accepted_payload(result: AcceptedUpload) -> dict:
    return {
        "document_id": result.document_id,
        "job_id": result.job_id,
        "filename": result.filename,
        "file_size": result.file_size,
        "status": result.status,
        "duplicate": result.duplicate,
    }


async def _accept_one(file: UploadFile, service: UploadService, principal: Principal, budget: Optional[int] = None) -> AcceptedUpload:
    filename = file.filename or "unnamed"
    tmp_path, size, sha = await _spool_upload(file, budget)
    try:
        return await run_in_threadpool(
            service.accept,
            tmp_path,
            filename,
            file.content_type,
            size,
            sha,
            None if principal.anonymous else principal.user_id,
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# ==========================================================================
# Upload
# ==========================================================================
@router.post(
    "/upload",
    response_model=APIResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited("upload", "rate_limit_upload"))],
)
async def upload_document(
    response: Response,
    file: UploadFile = File(...),
    principal: Principal = Depends(require_role("editor")),
    service: UploadService = Depends(get_upload_svc),
):
    """Validate and durably accept one file; indexing continues in the background."""
    result = await _accept_one(file, service, principal)
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
        message = "This file was already uploaded; returning the existing document."
    else:
        message = "File uploaded successfully. Document indexing is queued and runs in the background."
    return APIResponse(success=True, message=message, data=_accepted_payload(result))


@router.post(
    "/upload-batch",
    response_model=APIResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited("upload", "rate_limit_upload"))],
)
async def upload_batch(
    files: List[UploadFile] = File(...),
    principal: Principal = Depends(require_role("editor")),
    service: UploadService = Depends(get_upload_svc),
):
    """Accept several files. Each file is validated independently."""
    settings = get_settings()
    if len(files) > settings.max_batch_files:
        raise BadRequestError(f"At most {settings.max_batch_files} files can be uploaded at once.")

    queued, errors = [], []
    budget = settings.max_batch_size_bytes
    for file in files:
        try:
            result = await _accept_one(file, service, principal, budget)
            budget -= result.file_size
            queued.append(_accepted_payload(result))
        except AppError as exc:
            errors.append({"filename": file.filename, "error": exc.public_message, "code": exc.code})
        except Exception:
            logger.exception("Failed to queue %s", file.filename)
            errors.append({"filename": file.filename, "error": "The file could not be processed.", "code": "internal_error"})

    return APIResponse(
        success=len(errors) == 0,
        message=f"{len(queued)} document(s) queued for indexing. {len(errors)} failed.",
        data={"queued": queued, "errors": errors},
    )


# ==========================================================================
# Read
# ==========================================================================
@router.get("", response_model=DocumentListResponse)
async def list_documents(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    status_filter: Optional[str] = Query(None, alias="status", pattern=_STATUSES),
    _: Principal = Depends(require_role("viewer")),
    doc_service: DocumentService = Depends(get_doc_service),
):
    """List documents (newest first)."""
    return await doc_service.list_documents(limit=limit, offset=offset, status=status_filter)


@router.get("/stats", response_model=DocumentStats)
async def document_stats(
    _: Principal = Depends(require_role("viewer")),
    doc_service: DocumentService = Depends(get_doc_service),
):
    """Real aggregate counts for the dashboard (declared before ``/{document_id}``)."""
    return await doc_service.stats()


@router.get("/{document_id}", response_model=DocumentInfo)
async def get_document(
    document_id: str = DocumentId,
    _: Principal = Depends(require_role("viewer")),
    doc_service: DocumentService = Depends(get_doc_service),
):
    """One document, including its latest indexing job."""
    document = await doc_service.get_document(document_id)
    if not document:
        raise NotFoundError("Document not found")
    return document


# ==========================================================================
# Mutations
# ==========================================================================
@router.post(
    "/{document_id}/reindex",
    response_model=APIResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limited("upload", "rate_limit_upload"))],
)
async def reindex_document(
    document_id: str = DocumentId,
    _: Principal = Depends(require_role("editor")),
    doc_service: DocumentService = Depends(get_doc_service),
):
    """Retry indexing of a failed document."""
    job_id = await doc_service.reindex(document_id)
    if job_id is None:
        raise NotFoundError("Document not found")
    return APIResponse(success=True, message="Re-indexing queued.", data={"document_id": document_id, "job_id": job_id})


@router.delete(
    "/{document_id}",
    response_model=DocumentDeleteResponse,
    dependencies=[Depends(rate_limited("delete", "rate_limit_delete"))],
)
async def delete_document(
    document_id: str = DocumentId,
    _: Principal = Depends(require_role("admin")),
    doc_service: DocumentService = Depends(get_doc_service),
):
    """Delete a document and every derived index entry (admin only)."""
    return await doc_service.delete_document(document_id)


__all__ = ["router", "DocumentValidationError"]
