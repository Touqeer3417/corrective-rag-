"""Startup warm-up and readiness.

* ``/health`` is a pure *liveness* probe (process is up).
* ``/ready`` is *readiness*: it stays **503 until the models are initialised and
  every required dependency answers** (database + migrations, Redis, queue,
  object store, vector store).  Orchestrators / load balancers must route
  traffic on this endpoint, so a replica never receives chat requests while it is
  still loading models (the previous /ready returned HTTP 200 even when "not_ready").
"""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Callable, Dict, Optional

from app.config import get_settings
from app.core.logging import get_logger
from app.core.redis_client import get_redis

logger = get_logger("core.lifecycle")

CHECK_TIMEOUT_SECONDS = 3.0
_check_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="readiness")


class ReadinessState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.models_ready = False
        self.warmup_error: Optional[str] = None
        self.started_at = time.time()

    def mark_ready(self) -> None:
        with self._lock:
            self.models_ready, self.warmup_error = True, None

    def mark_failed(self, error: str) -> None:
        with self._lock:
            self.models_ready, self.warmup_error = False, error

    def reset(self) -> None:
        with self._lock:
            self.models_ready, self.warmup_error, self.started_at = False, None, time.time()


READINESS = ReadinessState()


def warm_models() -> None:
    """Instantiate every heavy singleton once (also validates their configuration)."""
    from app.rag.graph import get_crag_graph
    from app.rag.models import get_llm_provider
    from app.retrieval.embeddings import get_embedding_model
    from app.retrieval.hybrid import get_hybrid_retriever
    from app.retrieval.reranker import get_reranker
    from app.retrieval.sparse import get_bm25_index
    from app.storage.document_store import get_document_store
    from app.storage.vector_store import get_vector_store

    get_document_store()
    get_embedding_model()
    get_vector_store()
    get_bm25_index()
    get_hybrid_retriever()
    get_reranker()
    get_llm_provider()
    get_crag_graph()


async def warmup_until_ready(max_backoff: float = 30.0) -> None:
    """Keep trying (with backoff) until warm-up succeeds, e.g. while Qdrant is still booting."""
    delay = 2.0
    while True:
        try:
            started = time.perf_counter()
            await asyncio.to_thread(warm_models)
            READINESS.mark_ready()
            logger.info("Warm-up complete", extra={"seconds": round(time.perf_counter() - started, 2)})
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            READINESS.mark_failed(type(exc).__name__)
            logger.error("Warm-up failed, retrying in %.0fs: %s", delay, type(exc).__name__, exc_info=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_backoff)


# ---------------------------------------------------------------------------
# Dependency checks
# ---------------------------------------------------------------------------
def _check_database() -> None:
    from sqlalchemy import text

    from app.db.migrate import is_up_to_date
    from app.db.session import get_engine

    with get_engine().connect() as connection:
        connection.execute(text("SELECT 1"))
    if not is_up_to_date():
        raise RuntimeError("database migrations are pending")


def _check_redis() -> None:
    client = get_redis()
    if client is None:
        if get_settings().is_production:
            raise RuntimeError("REDIS_URL is not configured")
        return
    client.ping()


def _check_object_store() -> None:
    from app.storage.object_store import get_index_store, get_upload_store

    get_upload_store().healthcheck()
    get_index_store().healthcheck()


def _check_vector_store() -> None:
    from app.storage.vector_store import get_vector_store

    get_vector_store().healthcheck()


def _check_queue() -> None:
    from app.jobs.queue import get_job_queue

    get_job_queue().healthcheck()


def _check_models() -> None:
    settings = get_settings()
    if not settings.warmup_on_startup:
        return
    if not READINESS.models_ready:
        raise RuntimeError("models are still initialising" if not READINESS.warmup_error else "warm-up failed")


CHECKS: Dict[str, Callable[[], None]] = {
    "database": _check_database,
    "redis": _check_redis,
    "queue": _check_queue,
    "object_store": _check_object_store,
    "vector_store": _check_vector_store,
    "models": _check_models,
}


def run_readiness_checks() -> Dict[str, str]:
    """Run all checks in parallel with a per-check timeout. Values: ok | failed | timeout | pending."""
    futures = {name: _check_pool.submit(fn) for name, fn in CHECKS.items()}
    results: Dict[str, str] = {}
    for name, future in futures.items():
        try:
            future.result(timeout=CHECK_TIMEOUT_SECONDS)
            results[name] = "ok"
        except FutureTimeout:
            results[name] = "timeout"
        except Exception as exc:
            # Details stay in the log; the (unauthenticated) probe only reports the check name.
            logger.warning("Readiness check '%s' failed: %s", name, type(exc).__name__)
            results[name] = "pending" if name == "models" and not READINESS.warmup_error else "failed"
    return results
