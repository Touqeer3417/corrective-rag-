"""Job queue abstraction: durable Redis/RQ in production, in-process runner for dev/tests.

* ``RQQueue``     - jobs are stored in Redis and executed by separate worker
  processes (``python -m app.jobs.worker``).  They survive API restarts, can be
  consumed by any number of workers, and are retried with backoff.
* ``InlineQueue`` - a thread pool inside the API process.  **Development and
  tests only**: a crash loses the in-flight job from memory, but because the job
  and document state is in the database the recovery sweep re-queues it on the
  next start.  Production validation rejects this backend.
"""
import threading
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Set

from app.config import get_settings
from app.core.exceptions import TransientIngestionError
from app.core.logging import get_logger
from app.core.redis_client import get_rq_redis
from app.core.singleton import singleton

logger = get_logger("jobs.queue")

TASK_PATH = "app.jobs.tasks.run_ingestion_job"

try:  # rq is an optional import for the inline backend
    from rq.serializers import JSONSerializer as RQ_SERIALIZER
except ImportError:  # pragma: no cover
    RQ_SERIALIZER = None  # type: ignore[assignment]


class JobQueue(ABC):
    @abstractmethod
    def enqueue(self, job_id: str, document_id: str) -> None:
        """Queue an indexing job. Raises on failure (caller decides how to react)."""

    @abstractmethod
    def is_alive(self, job_id: str) -> bool:
        """True if the queue still holds / is running this job."""

    @abstractmethod
    def depth(self) -> int: ...

    @abstractmethod
    def worker_count(self) -> int: ...

    @abstractmethod
    def healthcheck(self) -> None: ...


class InlineQueue(JobQueue):
    def __init__(self) -> None:
        settings = get_settings()
        self._pool = ThreadPoolExecutor(max_workers=settings.inline_workers, thread_name_prefix="inline-ingest")
        self._inflight: Set[str] = set()
        self._lock = threading.Lock()

    def enqueue(self, job_id: str, document_id: str) -> None:
        with self._lock:
            self._inflight.add(job_id)
        self._pool.submit(self._run, job_id, document_id)

    def _run(self, job_id: str, document_id: str) -> None:
        from app.jobs.tasks import run_ingestion_job  # local import: avoids import cycle

        settings = get_settings()
        intervals = list(settings.ingest_retry_intervals) or [0]
        try:
            for attempt in range(settings.ingest_max_attempts):
                try:
                    run_ingestion_job(document_id, job_id)
                    return
                except TransientIngestionError:
                    delay = intervals[min(attempt, len(intervals) - 1)]
                    logger.info("Inline retry scheduled", extra={"document_id": document_id, "delay": delay})
                    time.sleep(delay)
        except Exception:  # pragma: no cover - defensive; run_ingestion_job records failures itself
            logger.exception("Inline job crashed", extra={"document_id": document_id})
        finally:
            with self._lock:
                self._inflight.discard(job_id)

    def is_alive(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._inflight

    def depth(self) -> int:
        with self._lock:
            return len(self._inflight)

    def worker_count(self) -> int:
        return get_settings().inline_workers

    def healthcheck(self) -> None:
        return None

    def shutdown(self, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait, cancel_futures=not wait)

    def close(self) -> None:  # used by singleton.reset()
        self.shutdown(wait=True)


class RQQueue(JobQueue):
    """RQ on Redis.

    RQ's default serializer is **pickle**: anyone able to write to Redis could plant a payload that a worker
    would unpickle (remote code execution).  Jobs here only carry two strings, so the queue, the workers and
    every ``Job.fetch`` use RQ's JSON serializer instead (see ``RQ_SERIALIZER``).
    """

    def __init__(self) -> None:
        from rq import Queue

        connection = get_rq_redis()
        if connection is None:
            raise RuntimeError("JOB_QUEUE_BACKEND=rq requires REDIS_URL")
        self.settings = get_settings()
        self.connection = connection
        self.queue = Queue(self.settings.queue_name, connection=connection, serializer=RQ_SERIALIZER)

    def enqueue(self, job_id: str, document_id: str) -> None:
        from rq import Retry
        from rq.exceptions import DuplicateJobError

        s = self.settings
        retries = max(s.ingest_max_attempts - 1, 0)
        intervals = list(s.ingest_retry_intervals) or [0]
        try:
            self.queue.enqueue(
                TASK_PATH,
                document_id,
                job_id,
                job_id=job_id,  # the DB job id doubles as the RQ id ...
                unique=True,  # ... and enqueueing the same job twice is a no-op
                job_timeout=s.ingest_job_timeout_seconds,
                retry=Retry(max=retries, interval=intervals[:retries] or [0]) if retries else None,
                result_ttl=3600,
                failure_ttl=7 * 86400,
                description=f"index document {document_id}",
            )
        except DuplicateJobError:
            logger.info("Job already queued", extra={"job_id": job_id})

    def is_alive(self, job_id: str) -> bool:
        from rq.exceptions import NoSuchJobError
        from rq.job import Job, JobStatus

        try:
            job = Job.fetch(job_id, connection=self.connection, serializer=RQ_SERIALIZER)
        except NoSuchJobError:
            return False
        return job.get_status() in (JobStatus.QUEUED, JobStatus.STARTED, JobStatus.SCHEDULED, JobStatus.DEFERRED)

    def depth(self) -> int:
        return int(self.queue.count)

    def worker_count(self) -> int:
        from rq import Worker

        return int(Worker.count(connection=self.connection, queue=self.queue))

    def healthcheck(self) -> None:
        self.connection.ping()


@singleton
def get_job_queue() -> JobQueue:
    backend = get_settings().job_queue_backend
    queue: JobQueue = RQQueue() if backend == "rq" else InlineQueue()
    logger.info("Job queue ready", extra={"backend": backend})
    return queue


def enqueue_ingestion(job_id: str, document_id: str) -> bool:
    """Queue a job, never raising: the job row is already durable in the database,
    so if the queue is unreachable the recovery sweep re-enqueues it."""
    try:
        get_job_queue().enqueue(job_id, document_id)
        return True
    except Exception as exc:
        logger.error(
            "Could not enqueue indexing job (it stays pending and will be retried by the recovery sweep): %s",
            type(exc).__name__,
            extra={"job_id": job_id, "document_id": document_id},
        )
        return False


def current_backend_name() -> Optional[str]:
    return get_settings().job_queue_backend
