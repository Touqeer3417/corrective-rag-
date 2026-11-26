"""Indexing worker process:  ``python -m app.jobs.worker``

Consumes the Redis/RQ queue.  Run as many replicas as you need; they coordinate
through Redis and the database.  Also runs the recovery sweep and (optionally)
exposes Prometheus metrics on ``WORKER_METRICS_PORT``.

RQ forks one "work horse" per job and therefore needs a POSIX system: use the
provided Docker image / Linux / WSL.  On Windows use ``JOB_QUEUE_BACKEND=inline``.
"""
import sys

from app.config import get_settings
from app.core.dependency_check import check_runtime_dependencies
from app.core.logging import get_logger, setup_logging


def main() -> int:
    setup_logging()
    logger = get_logger("jobs.worker")
    settings = get_settings()

    if settings.job_queue_backend != "rq":
        logger.error("JOB_QUEUE_BACKEND must be 'rq' to run a worker (got '%s').", settings.job_queue_backend)
        return 2
    if sys.platform == "win32":
        logger.error("RQ workers need a POSIX OS. Use the Docker image / WSL, or JOB_QUEUE_BACKEND=inline for local dev.")
        return 2
    check_runtime_dependencies(settings)

    from rq import Queue, Worker

    from app.core.redis_client import get_rq_redis
    from app.jobs.maintenance import MaintenanceRunner
    from app.jobs.tasks import worker_identity

    connection = get_rq_redis()
    if connection is None:
        logger.error("REDIS_URL is required for the worker")
        return 2

    from app.db.migrate import is_up_to_date

    if not is_up_to_date():
        logger.error("Database migrations are pending; run `python -m app.cli db upgrade` first")
        return 2

    if settings.worker_metrics_port:
        from prometheus_client import start_http_server

        start_http_server(settings.worker_metrics_port)
        logger.info("Worker metrics on :%d", settings.worker_metrics_port)

    # Pre-load models so the first job does not pay the start-up cost.
    from app.core.lifecycle import warm_models

    warm_models()

    runner = MaintenanceRunner()
    runner.start()

    from app.jobs.queue import RQ_SERIALIZER

    queue = Queue(settings.queue_name, connection=connection, serializer=RQ_SERIALIZER)
    worker = Worker([queue], connection=connection, name=worker_identity(), serializer=RQ_SERIALIZER)
    logger.info("Worker started", extra={"queue": settings.queue_name})
    try:
        # with_scheduler=True is required for the delayed retries (backoff intervals).
        worker.work(with_scheduler=True)
    finally:
        runner.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
