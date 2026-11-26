"""Accepting uploads (API side): validate -> store durably -> record -> enqueue.

Everything that can be rejected is rejected *here*, synchronously, so the client
gets an immediate 4xx for a bad file (the previous implementation returned 202
first and silently failed inside the background task).  Only after the file is
safely in the object store and the document + job rows are committed does the
request return 202; heavy work (parse/embed/index) happens in the worker.
"""
import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config import get_settings
from app.core.logging import get_logger
from app.core.security import generate_secure_filename, validate_magic_bytes, validate_upload
from app.core.singleton import singleton
from app.jobs.queue import enqueue_ingestion
from app.storage.document_store import get_document_store
from app.storage.job_store import get_job_store
from app.storage.object_store import get_upload_store

logger = get_logger("services.upload")

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain",
    "md": "text/markdown",
}


@dataclass(frozen=True)
class AcceptedUpload:
    document_id: str
    job_id: Optional[str]
    filename: str
    file_size: int
    status: str
    duplicate: bool = False


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class UploadService:
    def __init__(self) -> None:
        self.docs = get_document_store()
        self.jobs = get_job_store()
        self.store = get_upload_store()

    def accept(
        self,
        tmp_path: str,
        original_filename: str,
        content_type: Optional[str],
        file_size: int,
        content_sha256: str,
        uploaded_by: Optional[str] = None,
    ) -> AcceptedUpload:
        """Validate and durably accept one file already spooled to ``tmp_path``."""
        ext = validate_upload(original_filename, file_size, content_type)
        validate_magic_bytes(tmp_path, ext)

        # Idempotent re-upload: same bytes under the same name -> reuse the document.
        duplicate = self.docs.find_duplicate(content_sha256, original_filename)
        if duplicate:
            active = self.jobs.get_active(duplicate.document_id)
            logger.info("Duplicate upload ignored", extra={"document_id": duplicate.document_id})
            return AcceptedUpload(
                duplicate.document_id, active.job_id if active else None, original_filename, file_size, duplicate.status, True
            )

        secure_name = generate_secure_filename(original_filename)
        document_id = str(uuid.uuid4())
        key = f"{document_id}/{secure_name}"
        self.store.put_file(key, Path(tmp_path), content_type=CONTENT_TYPES.get(ext))
        try:
            self.docs.create_document(
                filename=secure_name,
                original_name=original_filename,
                file_type=ext,
                file_size=file_size,
                document_id=document_id,
                storage_key=key,
                content_sha256=content_sha256,
                uploaded_by=uploaded_by,
                status="pending",
            )
            job_id = self.jobs.create_job(document_id, get_settings().ingest_max_attempts)
        except Exception:
            self.store.delete(key)  # do not leave an orphaned blob behind
            raise

        # The rows are committed: from here on the upload is durable even if the
        # queue is unreachable (the recovery sweep will enqueue it).
        enqueue_ingestion(job_id, document_id)
        return AcceptedUpload(document_id, job_id, original_filename, file_size, "pending")


@singleton
def get_upload_service() -> UploadService:
    return UploadService()
