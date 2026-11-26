"""Document metadata store (SQLAlchemy: SQLite for dev/tests, PostgreSQL for prod).

Public method names/signatures of the original SQLite implementation are kept
(``create_document``, ``update_status``, ``get_document``, ``list_documents``,
``delete_document``); the durable-indexing work adds atomic claiming, stale
detection, de-duplication and aggregate statistics.
"""
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, delete, func, or_, select, update

from app.core.logging import get_logger
from app.core.singleton import singleton
from app.db.models import Document, IngestionJob
from app.db.session import session_scope
from app.db.types import utcnow
from app.schemas.document import DocumentInfo, DocumentStats, DocumentUpload, JobInfo

logger = get_logger("storage.document")

ACTIVE_STATUSES = ("pending", "processing", "indexed")  # statuses a duplicate upload may reuse


@dataclass(frozen=True)
class DocumentRecord:
    """Full internal view of a document row (includes storage details)."""
    document_id: str
    filename: str
    original_name: str
    file_type: str
    file_size: int
    status: str
    chunk_count: int
    page_count: Optional[int]
    storage_key: Optional[str]
    content_sha256: Optional[str]
    uploaded_by: Optional[str]
    attempts: int
    error_message: Optional[str]
    created_at: datetime
    updated_at: datetime

    @property
    def key(self) -> str:
        """Object-store key (legacy rows fall back to their stored file name)."""
        return self.storage_key or self.filename


def _record(row: Document) -> DocumentRecord:
    return DocumentRecord(
        document_id=row.document_id,
        filename=row.filename,
        original_name=row.original_name,
        file_type=row.file_type,
        file_size=row.file_size,
        status=row.status,
        chunk_count=row.chunk_count or 0,
        page_count=row.page_count,
        storage_key=row.storage_key,
        content_sha256=row.content_sha256,
        uploaded_by=row.uploaded_by,
        attempts=row.attempts or 0,
        error_message=row.error_message,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _info(row: Document, job: Optional[IngestionJob] = None) -> DocumentInfo:
    return DocumentInfo(
        document_id=row.document_id,
        filename=row.filename,
        original_name=row.original_name,
        file_type=row.file_type,
        file_size=row.file_size,
        status=row.status,
        chunk_count=row.chunk_count or 0,
        page_count=row.page_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
        error_message=row.error_message,
        job=JobInfo(
            job_id=job.id,
            status=job.status,
            attempts=job.attempts,
            max_attempts=job.max_attempts,
            last_error=job.last_error,
            created_at=job.created_at,
            finished_at=job.finished_at,
        )
        if job
        else None,
    )


class DocumentStore:
    """Document metadata store."""

    # ------------------------------------------------------------------ create
    def create_document(
        self,
        filename: str,
        original_name: str,
        file_type: str,
        file_size: int,
        page_count: Optional[int] = None,
        metadata: Optional[dict] = None,
        *,
        document_id: Optional[str] = None,
        storage_key: Optional[str] = None,
        content_sha256: Optional[str] = None,
        uploaded_by: Optional[str] = None,
        status: str = "pending",
    ) -> DocumentUpload:
        doc_id = document_id or str(uuid.uuid4())
        now = utcnow()
        with session_scope() as session:
            session.add(
                Document(
                    document_id=doc_id,
                    filename=filename,
                    original_name=original_name,
                    file_type=file_type,
                    file_size=file_size,
                    status=status,
                    chunk_count=0,
                    page_count=page_count,
                    meta=json.dumps(metadata or {}),
                    created_at=now,
                    updated_at=now,
                    storage_key=storage_key,
                    content_sha256=content_sha256,
                    uploaded_by=uploaded_by,
                    attempts=0,
                )
            )
        logger.info("Created document record", extra={"document_id": doc_id})
        return DocumentUpload(
            document_id=doc_id,
            filename=original_name,
            file_type=file_type,
            status=status,
            created_at=now,
        )

    # ------------------------------------------------------------------ update
    def update_status(
        self,
        document_id: str,
        status: str,
        chunk_count: Optional[int] = None,
        message: Optional[str] = None,
        page_count: Optional[int] = None,
    ) -> None:
        """Set the status.  ``message`` is persisted as ``error_message`` for
        failures (the original implementation silently dropped it) and cleared
        otherwise."""
        values: dict = {"status": status, "updated_at": utcnow()}
        if chunk_count is not None:
            values["chunk_count"] = chunk_count
        if page_count is not None:
            values["page_count"] = page_count
        values["error_message"] = message if status == "error" else None
        with session_scope() as session:
            session.execute(update(Document).where(Document.document_id == document_id).values(**values))
        logger.info("Document status updated", extra={"document_id": document_id, "status": status})

    def touch(self, document_id: str) -> None:
        """Heartbeat: proves an indexing attempt is still alive."""
        with session_scope() as session:
            session.execute(
                update(Document).where(Document.document_id == document_id).values(updated_at=utcnow())
            )

    # -------------------------------------------------------------------- read
    def get_document(self, document_id: str) -> Optional[DocumentInfo]:
        with session_scope() as session:
            row = session.get(Document, document_id)
            if row is None:
                return None
            job = session.scalars(
                select(IngestionJob)
                .where(IngestionJob.document_id == document_id)
                .order_by(IngestionJob.created_at.desc())
                .limit(1)
            ).first()
            return _info(row, job)

    def get_record(self, document_id: str) -> Optional[DocumentRecord]:
        with session_scope() as session:
            row = session.get(Document, document_id)
            return _record(row) if row else None

    def list_documents(
        self, limit: int = 100, offset: int = 0, status: Optional[str] = None
    ) -> List[DocumentInfo]:
        stmt = select(Document).order_by(Document.created_at.desc()).limit(limit).offset(offset)
        if status:
            stmt = stmt.where(Document.status == status)
        with session_scope() as session:
            return [_info(row) for row in session.scalars(stmt)]

    def count_documents(self, status: Optional[str] = None) -> int:
        stmt = select(func.count()).select_from(Document)
        if status:
            stmt = stmt.where(Document.status == status)
        with session_scope() as session:
            return int(session.scalar(stmt) or 0)

    def stats(self) -> DocumentStats:
        with session_scope() as session:
            by_status: Dict[str, int] = {
                status: int(count)
                for status, count in session.execute(
                    select(Document.status, func.count()).group_by(Document.status)
                )
            }
            chunks, size = session.execute(
                select(func.coalesce(func.sum(Document.chunk_count), 0), func.coalesce(func.sum(Document.file_size), 0))
            ).one()
            last = session.scalar(
                select(func.max(Document.updated_at)).where(Document.status == "indexed")
            )
        return DocumentStats(
            total=sum(by_status.values()),
            by_status=by_status,
            total_chunks=int(chunks),
            total_bytes=int(size),
            last_indexed_at=last,
        )

    def find_duplicate(self, content_sha256: str, original_name: str) -> Optional[DocumentRecord]:
        """An existing, non-failed upload of the same bytes under the same name."""
        with session_scope() as session:
            row = session.scalars(
                select(Document)
                .where(
                    Document.content_sha256 == content_sha256,
                    Document.original_name == original_name,
                    Document.status.in_(ACTIVE_STATUSES),
                )
                .order_by(Document.created_at.desc())
                .limit(1)
            ).first()
            return _record(row) if row else None

    # ------------------------------------------------------------ job claiming
    def claim_for_processing(self, document_id: str, lease_seconds: int = 0) -> Optional[DocumentRecord]:
        """Atomically take ownership: ``pending`` -> ``processing`` (``attempts`` + 1).

        A ``processing`` row is claimable only when its heartbeat lease expired
        (``updated_at`` older than ``lease_seconds``) - i.e. the previous owner died.
        A duplicate delivery while a live worker is still indexing therefore gets
        ``None`` instead of running concurrently.  ``None`` is also returned when the
        document is gone, already indexed, failed or being deleted, which makes a
        re-delivered job a harmless no-op (idempotency).
        """
        cutoff = utcnow() - timedelta(seconds=lease_seconds)
        claimable = or_(
            Document.status == "pending",
            and_(Document.status == "processing", Document.updated_at < cutoff),
        )
        with session_scope() as session:
            result = session.execute(
                update(Document)
                .where(Document.document_id == document_id, claimable)
                .values(status="processing", attempts=Document.attempts + 1, updated_at=utcnow(), error_message=None)
            )
            if result.rowcount == 0:
                return None
            row = session.get(Document, document_id)
            return _record(row) if row else None

    def requeue(self, document_id: str) -> bool:
        """Reset a failed/stuck document so it can be indexed again."""
        with session_scope() as session:
            result = session.execute(
                update(Document)
                .where(Document.document_id == document_id, Document.status.in_(("error", "processing", "pending")))
                .values(status="pending", attempts=0, updated_at=utcnow(), error_message=None)
            )
            return result.rowcount > 0

    def reset_to_pending(self, document_id: str) -> bool:
        """Recovery: make a stuck ``processing`` document claimable again (keeps ``attempts``)."""
        with session_scope() as session:
            result = session.execute(
                update(Document)
                .where(Document.document_id == document_id, Document.status == "processing")
                .values(status="pending", updated_at=utcnow())
            )
            return result.rowcount > 0

    def find_stale(self, status: str, older_than_seconds: int) -> List[DocumentRecord]:
        cutoff = utcnow() - timedelta(seconds=older_than_seconds)
        with session_scope() as session:
            rows = session.scalars(
                select(Document).where(Document.status == status, Document.updated_at < cutoff)
            )
            return [_record(row) for row in rows]

    # ------------------------------------------------------------------ delete
    def delete_document(self, document_id: str) -> bool:
        with session_scope() as session:
            session.execute(delete(IngestionJob).where(IngestionJob.document_id == document_id))
            result = session.execute(delete(Document).where(Document.document_id == document_id))
            deleted = result.rowcount > 0
        if deleted:
            logger.info("Deleted document", extra={"document_id": document_id})
        return deleted


@singleton
def get_document_store() -> DocumentStore:
    return DocumentStore()
