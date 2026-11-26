"""Persistence for indexing jobs (the source of truth for job status).

The queue (RQ/inline) only *executes*; whether a job is queued, running,
succeeded or failed - and how many attempts it consumed - is recorded here, so
status survives Redis flushes, worker crashes and restarts.
"""
import uuid
from typing import List, Optional

from sqlalchemy import select, update

from app.core.singleton import singleton
from app.db.models import IngestionJob
from app.db.session import session_scope
from app.db.types import utcnow
from app.schemas.document import JobInfo


def _info(job: IngestionJob) -> JobInfo:
    return JobInfo(
        job_id=job.id,
        status=job.status,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        last_error=job.last_error,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


class JobStore:
    def create_job(self, document_id: str, max_attempts: int) -> str:
        job_id = str(uuid.uuid4())
        with session_scope() as session:
            session.add(
                IngestionJob(id=job_id, document_id=document_id, status="queued", attempts=0, max_attempts=max_attempts)
            )
        return job_id

    def get(self, job_id: str) -> Optional[JobInfo]:
        with session_scope() as session:
            job = session.get(IngestionJob, job_id)
            return _info(job) if job else None

    def get_active(self, document_id: str) -> Optional[JobInfo]:
        """The queued/running job of a document, if any (at most one is kept)."""
        with session_scope() as session:
            job = session.scalars(
                select(IngestionJob)
                .where(IngestionJob.document_id == document_id, IngestionJob.status.in_(("queued", "running")))
                .order_by(IngestionJob.created_at.desc())
                .limit(1)
            ).first()
            return _info(job) if job else None

    def mark_running(self, job_id: str, worker_id: str) -> int:
        """Record a new attempt; returns the attempt number (1-based)."""
        now = utcnow()
        with session_scope() as session:
            job = session.get(IngestionJob, job_id)
            if job is None:
                return 1
            job.status = "running"
            job.attempts = (job.attempts or 0) + 1
            job.worker_id = worker_id
            job.started_at = job.started_at or now
            job.heartbeat_at = now
            return job.attempts

    def heartbeat(self, job_id: str) -> None:
        with session_scope() as session:
            session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(heartbeat_at=utcnow()))

    def mark_succeeded(self, job_id: str) -> None:
        with session_scope() as session:
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.id == job_id)
                .values(status="succeeded", finished_at=utcnow(), last_error=None)
            )

    def mark_retrying(self, job_id: str, error: str) -> None:
        """Attempt failed but retries remain: back to ``queued``."""
        with session_scope() as session:
            session.execute(
                update(IngestionJob).where(IngestionJob.id == job_id).values(status="queued", last_error=error[:2000])
            )

    def mark_failed(self, job_id: str, error: str) -> None:
        with session_scope() as session:
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.id == job_id)
                .values(status="failed", finished_at=utcnow(), last_error=error[:2000])
            )

    def fail_active_for_document(self, document_id: str, error: str) -> None:
        with session_scope() as session:
            session.execute(
                update(IngestionJob)
                .where(IngestionJob.document_id == document_id, IngestionJob.status.in_(("queued", "running")))
                .values(status="failed", finished_at=utcnow(), last_error=error[:2000])
            )

    def list_by_status(self, status: str, limit: int = 100) -> List[JobInfo]:
        with session_scope() as session:
            rows = session.scalars(select(IngestionJob).where(IngestionJob.status == status).limit(limit))
            return [_info(r) for r in rows]


@singleton
def get_job_store() -> JobStore:
    return JobStore()
