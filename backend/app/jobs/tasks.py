"""Task entry points executed by queue workers.

Must stay importable by dotted path (``app.jobs.tasks.run_ingestion_job``): RQ
stores that string in Redis, which is what lets *any* worker (even one started
later, on another host) execute the job.
"""
import os
import socket

from app.core.logging import get_logger

logger = get_logger("jobs.tasks")


def worker_identity() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def run_ingestion_job(document_id: str, job_id: str) -> str:
    """Index one document.

    Returns the outcome (``indexed`` / ``skipped`` / ``failed``).  Raises
    ``TransientIngestionError`` for retryable failures so the queue re-runs it.
    """
    from app.services.ingestion_service import get_ingestion_service

    return get_ingestion_service().run(document_id, job_id, worker_id=worker_identity())
