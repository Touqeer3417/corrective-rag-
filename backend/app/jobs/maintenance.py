"""Recovery of documents that would otherwise be stuck forever.

The database, not the queue, is the source of truth.  The sweep repairs every
way a job can be lost:

* ``processing`` with no heartbeat for ``INGEST_STALE_AFTER_SECONDS`` and no live
  queue job  -> worker/host died mid-job  -> re-queued (or marked ``error`` once
  its attempt budget is spent);
* ``pending`` with no live queue job for ``INGEST_PENDING_REQUEUE_AFTER_SECONDS``
  -> enqueue failed after the DB commit, Redis was flushed, or the inline
  process restarted -> re-queued.

Several API/worker instances may run the sweep; a Redis lock makes only one do
it at a time, and re-queueing is idempotent anyway.
"""
import threading
from typing import Dict, Optional

from app.config import get_settings
from app.core.locks import LockTimeoutError, distributed_lock
from app.core.logging import get_logger
from app.core.metrics import DOCUMENTS_BY_STATUS, INGESTION_JOBS, QUEUE_DEPTH, QUEUE_WORKERS
from app.jobs.queue import enqueue_ingestion, get_job_queue
from app.storage.document_store import get_document_store
from app.storage.job_store import get_job_store

logger = get_logger("jobs.maintenance")

_KNOWN_STATUSES = ("pending", "processing", "indexed", "error", "deleting")


def requeue_document(document_id: str, reason: str) -> Optional[str]:
    """Supersede any active job and queue a fresh one. Returns the new job id."""
    jobs = get_job_store()
    jobs.fail_active_for_document(document_id, f"superseded: {reason}")
    job_id = jobs.create_job(document_id, get_settings().ingest_max_attempts)
    get_document_store().touch(document_id)
    enqueue_ingestion(job_id, document_id)
    logger.info("Document re-queued", extra={"document_id": document_id, "job_id": job_id, "reason": reason})
    return job_id


def recover_documents(startup: bool = False) -> Dict[str, int]:
    settings = get_settings()
    docs, jobs, queue = get_document_store(), get_job_store(), get_job_queue()
    # In inline mode a fresh process owns no jobs at all, so everything that was
    # mid-flight when the previous process died is recoverable immediately.
    immediate = startup and settings.job_queue_backend == "inline"
    stale_processing = 0 if immediate else settings.ingest_stale_after_seconds
    stale_pending = 0 if immediate else settings.ingest_pending_requeue_after_seconds
    result = {"requeued": 0, "failed": 0}

    for rec in docs.find_stale("processing", stale_processing):
        active = jobs.get_active(rec.document_id)
        if active and queue.is_alive(active.job_id):
            continue  # a worker still owns it
        if rec.attempts >= settings.ingest_max_attempts:
            docs.update_status(
                rec.document_id, "error", message="Indexing was interrupted repeatedly and was abandoned."
            )
            jobs.fail_active_for_document(rec.document_id, "abandoned after repeated interruptions")
            INGESTION_JOBS.labels(outcome="failed").inc()
            result["failed"] += 1
            continue
        if docs.reset_to_pending(rec.document_id):
            requeue_document(rec.document_id, "stuck in processing")
            INGESTION_JOBS.labels(outcome="recovered").inc()
            result["requeued"] += 1

    for rec in docs.find_stale("pending", stale_pending):
        active = jobs.get_active(rec.document_id)
        if active and queue.is_alive(active.job_id):
            continue  # queued (or waiting for a scheduled retry)
        requeue_document(rec.document_id, "pending without a live queue job")
        INGESTION_JOBS.labels(outcome="recovered").inc()
        result["requeued"] += 1

    if result["requeued"] or result["failed"]:
        logger.warning("Recovery sweep acted", extra=result)
    return result


def refresh_gauges() -> None:
    """Update scrape-time gauges (document counts, queue depth, workers)."""
    stats = get_document_store().stats()
    for status in _KNOWN_STATUSES:
        DOCUMENTS_BY_STATUS.labels(status=status).set(stats.by_status.get(status, 0))
    queue = get_job_queue()
    QUEUE_DEPTH.set(queue.depth())
    QUEUE_WORKERS.set(queue.worker_count())


class MaintenanceRunner:
    """Background thread running ``recover_documents`` periodically."""

    def __init__(self, interval: Optional[int] = None) -> None:
        self.interval = interval or get_settings().maintenance_interval_seconds
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="crag-maintenance", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def run_once(self, startup: bool = False) -> None:
        try:
            with distributed_lock("maintenance", timeout=self.interval * 3, blocking_timeout=1):
                recover_documents(startup=startup)
        except LockTimeoutError:
            logger.debug("Another instance is running the recovery sweep")
        except Exception as exc:
            logger.error("Recovery sweep failed: %s", type(exc).__name__, exc_info=True)

    def _loop(self) -> None:
        self.run_once(startup=True)
        while not self._stop.wait(self.interval):
            self.run_once()
