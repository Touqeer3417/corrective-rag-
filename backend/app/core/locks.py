"""Mutual exclusion across threads, processes and instances.

``distributed_lock(name)`` combines:

1. an in-process re-entrant lock (threads inside one process);
2. a Redis lock when ``REDIS_URL`` is set - required for multi-instance
   deployments (API replicas + indexing workers writing the shared BM25 index);
3. otherwise an OS file lock (``portalocker``) which is sufficient for
   development where several local processes share one data directory.
"""
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator

import portalocker

from app.config import get_settings
from app.core.logging import get_logger
from app.core.redis_client import get_redis

logger = get_logger("core.locks")

_thread_locks: Dict[str, threading.RLock] = {}
_thread_locks_guard = threading.Lock()


class LockTimeoutError(RuntimeError):
    """The lock could not be acquired in time."""


def _thread_lock(name: str) -> threading.RLock:
    with _thread_locks_guard:
        return _thread_locks.setdefault(name, threading.RLock())


def _lock_dir() -> Path:
    settings = get_settings()
    base = Path(settings.bm25_index_path)
    try:
        directory = base / ".locks"
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    except OSError:
        return Path(tempfile.gettempdir())


@contextmanager
def distributed_lock(name: str, timeout: float = 300.0, blocking_timeout: float = 60.0) -> Iterator[None]:
    """Hold the named lock for the duration of the ``with`` block.

    ``timeout`` is the Redis lease (auto-release if the holder dies);
    ``blocking_timeout`` is how long to wait for the lock.
    """
    local = _thread_lock(name)
    if not local.acquire(timeout=blocking_timeout):
        raise LockTimeoutError(f"timed out waiting for lock '{name}' (thread)")
    try:
        client = get_redis()
        if client is not None:
            lock = client.lock(f"crag:lock:{name}", timeout=timeout, blocking_timeout=blocking_timeout)
            if not lock.acquire():
                raise LockTimeoutError(f"timed out waiting for lock '{name}' (redis)")
            try:
                yield
            finally:
                try:
                    lock.release()
                except Exception as exc:  # lease expired / redis blip: not fatal
                    logger.warning("Could not release lock '%s': %s", name, type(exc).__name__)
        else:
            path = _lock_dir() / f"{name}.lock"
            try:
                with portalocker.Lock(str(path), timeout=blocking_timeout):
                    yield
            except portalocker.exceptions.LockException as exc:
                raise LockTimeoutError(f"timed out waiting for lock '{name}' (file)") from exc
    finally:
        local.release()
