"""Document management service."""
from typing import Optional

from app.core.cache import bump_corpus_version
from app.core.exceptions import ConflictError, ServiceUnavailableError, VectorStoreError
from app.core.logging import get_logger
from app.core.singleton import singleton
from app.jobs.maintenance import requeue_document
from app.retrieval.sparse import get_bm25_index
from app.schemas.document import DocumentDeleteResponse, DocumentInfo, DocumentStats
from app.storage.document_store import get_document_store
from app.storage.job_store import get_job_store
from app.storage.object_store import get_upload_store
from app.storage.vector_store import get_vector_store

logger = get_logger("services.document")


class DocumentService:
    """Handle document CRUD and lifecycle."""

    def __init__(self) -> None:
        self.doc_store = get_document_store()
        self.job_store = get_job_store()
        self.upload_store = get_upload_store()

    async def list_documents(self, limit: int = 100, offset: int = 0, status: Optional[str] = None):
        docs = self.doc_store.list_documents(limit=limit, offset=offset, status=status)
        # `total` used to be len(page); it is now the real number of matching documents.
        return {"documents": docs, "total": self.doc_store.count_documents(status=status)}

    async def get_document(self, document_id: str) -> Optional[DocumentInfo]:
        return self.doc_store.get_document(document_id)

    async def stats(self) -> DocumentStats:
        return self.doc_store.stats()

    async def reindex(self, document_id: str) -> Optional[str]:
        """Retry a failed document. Returns the new job id (``None`` if unknown)."""
        record = self.doc_store.get_record(document_id)
        if record is None:
            return None
        if record.status not in ("error", "pending"):
            raise ConflictError(f"A document in status '{record.status}' cannot be re-indexed.")
        self.doc_store.requeue(document_id)
        return requeue_document(document_id, "manual re-index")

    async def delete_document(self, document_id: str) -> DocumentDeleteResponse:
        """Delete a document and *all* derived data, failing loudly if any index
        could not be cleaned (the old code ignored failures and removed the
        metadata anyway, leaving orphaned, still-searchable vectors)."""
        record = self.doc_store.get_record(document_id)
        if record is None:
            return DocumentDeleteResponse(document_id=document_id, deleted=False, message="Document not found")

        # 1. Mark as deleting so workers will not (re)index it and the UI shows the state.
        self.doc_store.update_status(document_id, "deleting")
        self.job_store.fail_active_for_document(document_id, "document deleted")
        try:
            # 2. Derived indexes first: a failure here leaves a retryable, consistent state.
            get_vector_store().delete_by_document(document_id)
            get_bm25_index().delete_by_document(document_id)
        except VectorStoreError as exc:
            logger.error("Delete aborted: index cleanup failed", extra={"document_id": document_id})
            raise ServiceUnavailableError("The document could not be removed from the search index. Please retry.") from exc
        except Exception as exc:
            logger.exception("Delete aborted: index cleanup failed", extra={"document_id": document_id})
            raise ServiceUnavailableError("The document could not be removed from the search index. Please retry.") from exc

        # 3. Source file, then the metadata row.
        try:
            self.upload_store.delete(record.key)
        except Exception:
            logger.warning("Stored file could not be deleted", extra={"document_id": document_id}, exc_info=True)
        self.doc_store.delete_document(document_id)
        bump_corpus_version()  # never serve cached answers derived from this document
        return DocumentDeleteResponse(document_id=document_id, deleted=True, message="Document deleted successfully")


@singleton
def get_document_service() -> DocumentService:
    return DocumentService()
