"""Document indexing pipeline (runs inside the worker / inline runner).

Idempotent by construction
--------------------------
* ``claim_for_processing`` is an atomic state transition, so a job delivered
  twice (RQ retry, recovery sweep, duplicate enqueue) can never run concurrently
  or re-index an already indexed document.
* Before writing, partial state of an earlier attempt is removed
  (``delete_by_document`` on Qdrant and BM25), vector ids are deterministic and
  the BM25 write replaces by document id.  Re-running yields exactly one copy.
* Failures are classified: *permanent* problems (corrupt file, missing source,
  dimension mismatch) mark the document ``error`` immediately; *transient*
  problems (network, upstream outage) raise ``TransientIngestionError`` so the
  queue retries with backoff, until the attempt budget is spent.
"""
import shutil
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from app.config import get_settings
from app.core.cache import bump_corpus_version
from app.core.exceptions import (
    DocumentValidationError,
    IngestionError,
    ObjectNotFoundError,
    TransientIngestionError,
    VectorDimensionMismatchError,
)
from app.core.logging import get_logger
from app.core.metrics import INGESTION_DURATION, INGESTION_JOBS
from app.core.security import sanitize_filename, validate_magic_bytes
from app.core.singleton import singleton
from app.ingestion.parser import parse_document
from app.retrieval.embeddings import get_embedding_model
from app.retrieval.sparse import get_bm25_index
from app.storage.document_store import DocumentRecord, get_document_store
from app.storage.job_store import get_job_store
from app.storage.object_store import get_upload_store
from app.storage.vector_store import get_vector_store

logger = get_logger("services.ingestion")

EMBED_BATCH = 256
_PERMANENT = (IngestionError, DocumentValidationError, ObjectNotFoundError, VectorDimensionMismatchError)


def public_error_message(exc: BaseException) -> str:
    """User-visible failure reason (never contains paths, stack traces or secrets)."""
    if isinstance(exc, DocumentValidationError):
        return exc.public_message
    if isinstance(exc, IngestionError):
        return str(exc)[:200]
    if isinstance(exc, ObjectNotFoundError):
        return "The stored source file could not be found."
    if isinstance(exc, VectorDimensionMismatchError):
        return "The embedding model configuration changed; an administrator must re-index the collection."
    return "Indexing failed because of a temporary or internal error."


class _DocumentRemoved(Exception):
    """The document was deleted while it was being indexed (compensated, not an error)."""


class IngestionService:
    """Parse -> chunk -> embed -> index one stored document."""

    def __init__(self) -> None:
        self.doc_store = get_document_store()
        self.job_store = get_job_store()
        self.upload_store = get_upload_store()

    # heavy collaborators are resolved lazily so the API process (which only
    # enqueues) never has to load models
    @property
    def embedder(self):
        return get_embedding_model()

    @property
    def vector_store(self):
        return get_vector_store()

    @property
    def bm25(self):
        return get_bm25_index()

    # ------------------------------------------------------------------ entry
    def run(self, document_id: str, job_id: Optional[str] = None, worker_id: str = "local") -> str:
        """Process one document.  Returns ``indexed`` | ``skipped`` | ``failed``.

        Raises ``TransientIngestionError`` when the queue should retry.
        """
        record = self.doc_store.claim_for_processing(document_id, lease_seconds=get_settings().ingest_stale_after_seconds)
        if record is None:
            current = self.doc_store.get_record(document_id)
            logger.info("Indexing skipped", extra={"document_id": document_id, "status": current.status if current else "missing"})
            INGESTION_JOBS.labels(outcome="skipped").inc()
            if job_id and not (current and current.status == "processing"):
                # (a "processing" document is owned by a live worker: leave its job alone)
                if current and current.status == "indexed":
                    self.job_store.mark_succeeded(job_id)
                else:
                    self.job_store.mark_failed(job_id, "Document no longer needs indexing")
            return "skipped"

        attempt, max_attempts = 1, get_settings().ingest_max_attempts
        if job_id:
            attempt = self.job_store.mark_running(job_id, worker_id)
            info = self.job_store.get(job_id)
            max_attempts = info.max_attempts if info else max_attempts

        started = time.perf_counter()
        workdir = Path(tempfile.mkdtemp(prefix="crag-ingest-", dir=get_settings().upload_tmp_dir or None))
        try:
            chunk_count = self._index(record, workdir, job_id)
        except _DocumentRemoved:
            logger.info("Document removed during indexing; vectors cleaned up", extra={"document_id": document_id})
            if job_id:
                self.job_store.mark_failed(job_id, "document deleted during indexing")
            INGESTION_JOBS.labels(outcome="skipped").inc()
            return "skipped"
        except _PERMANENT as exc:
            return self._fail(record, job_id, exc, permanent=True)
        except Exception as exc:
            logger.warning(
                "Indexing attempt failed",
                extra={"document_id": document_id, "attempt": attempt, "max_attempts": max_attempts, "error": type(exc).__name__},
                exc_info=True,
            )
            if attempt >= max_attempts:
                return self._fail(record, job_id, exc, permanent=False, attempts=attempt)
            INGESTION_JOBS.labels(outcome="retry").inc()
            if job_id:
                self.job_store.mark_retrying(job_id, type(exc).__name__)
            self.doc_store.update_status(document_id, "pending")  # waiting for the retry
            raise TransientIngestionError(f"attempt {attempt}/{max_attempts} failed: {type(exc).__name__}") from exc
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            INGESTION_DURATION.observe(time.perf_counter() - started)

        INGESTION_JOBS.labels(outcome="succeeded").inc()
        logger.info("Indexing complete", extra={"document_id": document_id, "chunks": chunk_count})
        return "indexed"

    # ---------------------------------------------------------------- helpers
    def _beat(self, document_id: str, job_id: Optional[str]) -> None:
        self.doc_store.touch(document_id)
        if job_id:
            self.job_store.heartbeat(job_id)

    def _index(self, record: DocumentRecord, workdir: Path, job_id: Optional[str]) -> int:
        doc_id = record.document_id
        local = workdir / sanitize_filename(record.filename)
        self.upload_store.download(record.key, local)  # ObjectNotFoundError => permanent
        validate_magic_bytes(str(local), record.file_type)
        self._beat(doc_id, job_id)

        chunks, page_count = parse_document(str(local), doc_id, record.original_name, record.file_type)
        if not chunks:
            raise IngestionError("No text chunks could be extracted from the document.")
        self._beat(doc_id, job_id)

        # Remove anything a previous (crashed / partial) attempt left behind.
        self.vector_store.delete_by_document(doc_id)
        self.bm25.delete_by_document(doc_id)

        texts = [c.text for c in chunks]
        embeddings: List[List[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            embeddings.extend(self.embedder.encode(texts[start:start + EMBED_BATCH]))
            self._beat(doc_id, job_id)

        self.vector_store.upsert_chunks(chunks, embeddings)
        self.bm25.add_documents(chunks)

        # A delete may have raced with us: if the document is no longer ours, undo our writes.
        current = self.doc_store.get_record(doc_id)
        if current is None or current.status != "processing":
            self.vector_store.delete_by_document(doc_id)
            self.bm25.delete_by_document(doc_id)
            bump_corpus_version()
            raise _DocumentRemoved()
        bump_corpus_version()  # invalidate retrieval/grade/answer caches

        self.doc_store.update_status(doc_id, "indexed", chunk_count=len(chunks), page_count=page_count)
        if job_id:
            self.job_store.mark_succeeded(job_id)
        return len(chunks)

    def _fail(
        self, record: DocumentRecord, job_id: Optional[str], exc: BaseException, *, permanent: bool, attempts: int = 1
    ) -> str:
        reason = public_error_message(exc)
        if not permanent:
            reason = f"{reason} (gave up after {attempts} attempts)"
        logger.error(
            "Indexing failed",
            extra={"document_id": record.document_id, "permanent": permanent, "error": type(exc).__name__},
            exc_info=not permanent,
        )
        self.doc_store.update_status(record.document_id, "error", message=reason)
        if job_id:
            self.job_store.mark_failed(job_id, f"{type(exc).__name__}: {reason}")
        INGESTION_JOBS.labels(outcome="failed").inc()
        return "failed"


@singleton
def get_ingestion_service() -> IngestionService:
    return IngestionService()


__all__ = ["IngestionService", "get_ingestion_service", "public_error_message"]
