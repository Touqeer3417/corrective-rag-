"""Caching layer: Redis primary with an in-memory TTL fallback.

Changes versus the original
---------------------------
* **No pickle.**  Values are JSON only.  The previous code ``pickle.loads``-ed
  data read from Redis (code execution if Redis is shared or compromised).
  Anything that still carries the legacy ``pickle:`` prefix is treated as a miss.
* **Corpus versioning.**  Retrieval/grade/answer entries are keyed by a corpus
  version that is bumped on every ingest/delete, so a deleted document can never
  be served from a stale cache entry (previously for up to 1 h).
* **Hit/miss metrics + request trace**, thread-safe in-memory TTL cache, and a
  short circuit breaker so an unreachable Redis degrades to memory without being
  hammered (and recovers automatically - the old code switched permanently).
"""
import hashlib
import json
import threading
import time
from functools import wraps
from typing import Any, Callable, Dict, Optional

import redis

from app.config import get_settings
from app.core.logging import get_logger
from app.core.metrics import CACHE_REQUESTS
from app.core.redis_client import get_redis
from app.core.tracing import get_trace

logger = get_logger("core.cache")

try:
    from cachetools import TTLCache
except ImportError:  # pragma: no cover
    TTLCache = None

_REDIS_BACKOFF_SECONDS = 10.0
_CORPUS_KEY = "crag:corpus_version"
_local_corpus_version = 0
_local_version_lock = threading.Lock()


class _NumpyEncoder(json.JSONEncoder):
    """Handle numpy types in JSON serialisation."""

    def default(self, obj):
        try:
            import numpy as np

            if isinstance(obj, np.ndarray):
                return obj.tolist()
            if isinstance(obj, (np.integer, np.floating)):
                return obj.item()
        except ImportError:  # pragma: no cover
            pass
        return super().default(obj)


def _make_key(*args, **kwargs) -> str:
    """Deterministic hash key from arguments (canonical JSON, no pickle)."""
    raw = json.dumps({"a": args, "k": kwargs}, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _serialize(value: Any) -> str:
    return json.dumps(value, cls=_NumpyEncoder)


def _deserialize(data: "str | bytes") -> Any:
    if isinstance(data, bytes):
        data = data.decode()
    if data.startswith("pickle:"):
        raise ValueError("legacy pickle cache entry ignored")
    return json.loads(data)


# ---------------------------------------------------------------------------
# Corpus version (cache invalidation on ingest / delete)
# ---------------------------------------------------------------------------
def get_corpus_version() -> str:
    client = get_redis()
    if client is not None:
        try:
            return str(client.get(_CORPUS_KEY) or 0)
        except redis.RedisError:
            pass
    return f"l{_local_corpus_version}"


def bump_corpus_version() -> None:
    """Invalidate every corpus-dependent cache (retrieval, grade, answer)."""
    global _local_corpus_version
    with _local_version_lock:
        _local_corpus_version += 1
    client = get_redis()
    if client is not None:
        try:
            client.incr(_CORPUS_KEY)
        except redis.RedisError as exc:
            logger.warning("Could not bump corpus version in Redis: %s", type(exc).__name__)


class CacheManager:
    """Unified cache with Redis primary and in-memory fallback."""

    _memory_caches: Dict[str, Any] = {}
    _memory_locks: Dict[str, threading.RLock] = {}
    _class_lock = threading.Lock()

    def __init__(self, name: str, ttl_seconds: int = 3600, maxsize: int = 10000, corpus_scoped: bool = False):
        self.name = name
        self.ttl = ttl_seconds
        self.maxsize = maxsize
        self.corpus_scoped = corpus_scoped
        self._redis_down_until = 0.0
        self._memory: Optional[Any] = None
        self._memory_lock = threading.RLock()
        if TTLCache:
            cache_id = f"{name}:{ttl_seconds}:{maxsize}"
            with CacheManager._class_lock:
                if cache_id not in CacheManager._memory_caches:
                    CacheManager._memory_caches[cache_id] = TTLCache(maxsize=maxsize, ttl=ttl_seconds)
                    CacheManager._memory_locks[cache_id] = threading.RLock()
                self._memory = CacheManager._memory_caches[cache_id]
                self._memory_lock = CacheManager._memory_locks[cache_id]
        else:  # pragma: no cover
            logger.warning("cachetools missing: only Redis caching is available")

    # ------------------------------------------------------------- internals
    def _prefixed_key(self, key: str) -> str:
        scope = f"{get_corpus_version()}:" if self.corpus_scoped else ""
        return f"crag:{self.name}:{scope}{key}"

    def _redis(self) -> Optional[redis.Redis]:
        if time.monotonic() < self._redis_down_until:
            return None
        return get_redis()

    def _redis_failed(self, op: str, exc: Exception) -> None:
        self._redis_down_until = time.monotonic() + _REDIS_BACKOFF_SECONDS
        logger.warning("Redis cache %s failed for '%s' (memory fallback): %s", op, self.name, type(exc).__name__)

    def _record(self, hit: bool) -> None:
        CACHE_REQUESTS.labels(layer=self.name, result="hit" if hit else "miss").inc()
        get_trace().note_cache(self.name, hit)

    # ------------------------------------------------------------------- API
    def get(self, key: str) -> Optional[Any]:
        full_key = self._prefixed_key(key)
        value: Optional[Any] = None
        try:
            client = self._redis()
            raw = None
            if client is not None:
                try:
                    raw = client.get(full_key)
                except redis.RedisError as exc:
                    self._redis_failed("get", exc)
                    client = None
            if client is None and self._memory is not None:
                with self._memory_lock:
                    raw = self._memory.get(full_key)
            if raw is not None:
                value = _deserialize(raw)
        except Exception as exc:  # corrupt / legacy entry => miss
            logger.warning("Cache get error for '%s': %s", self.name, type(exc).__name__)
            value = None
        self._record(value is not None)
        return value

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> bool:
        full_key = self._prefixed_key(key)
        try:
            serialized = _serialize(value)
            client = self._redis()
            if client is not None:
                try:
                    client.setex(full_key, ttl or self.ttl, serialized)
                    return True
                except redis.RedisError as exc:
                    self._redis_failed("set", exc)
            if self._memory is not None:
                with self._memory_lock:
                    self._memory[full_key] = serialized
                return True
            return False
        except Exception as exc:
            logger.warning("Cache set error for '%s': %s", self.name, type(exc).__name__)
            return False

    def delete(self, key: str) -> bool:
        full_key = self._prefixed_key(key)
        try:
            client = self._redis()
            if client is not None:
                client.delete(full_key)
                return True
            if self._memory is not None:
                with self._memory_lock:
                    self._memory.pop(full_key, None)
                return True
            return False
        except Exception as exc:
            logger.warning("Cache delete error for '%s': %s", self.name, type(exc).__name__)
            return False

    def clear(self) -> bool:
        """Clear this cache namespace."""
        try:
            client = self._redis()
            if client is not None:
                for key in client.scan_iter(match=f"crag:{self.name}:*"):
                    client.delete(key)
            if self._memory is not None:
                with self._memory_lock:
                    self._memory.clear()
            return True
        except Exception as exc:
            logger.warning("Cache clear error for '%s': %s", self.name, type(exc).__name__)
            return False


# ---------------------------------------------------------------------------
# Singleton cache instances per layer
# ---------------------------------------------------------------------------
_instances: Dict[str, CacheManager] = {}
_instances_lock = threading.Lock()


def _get(name: str, ttl_attr: str, default_ttl: int, maxsize: int, corpus_scoped: bool) -> CacheManager:
    with _instances_lock:
        if name not in _instances:
            _instances[name] = CacheManager(
                name=name,
                ttl_seconds=getattr(get_settings(), ttl_attr, default_ttl),
                maxsize=maxsize,
                corpus_scoped=corpus_scoped,
            )
        return _instances[name]


def get_embedding_cache() -> CacheManager:
    return _get("embedding", "cache_embedding_ttl", 86400, 50000, corpus_scoped=False)


def get_retrieval_cache() -> CacheManager:
    return _get("retrieval", "cache_retrieval_ttl", 3600, 10000, corpus_scoped=True)


def get_grade_cache() -> CacheManager:
    return _get("grade", "cache_grade_ttl", 3600, 5000, corpus_scoped=True)


def get_answer_cache() -> CacheManager:
    return _get("answer", "cache_answer_ttl", 1800, 5000, corpus_scoped=True)


def reset_caches() -> None:
    """Forget cache instances and in-memory contents (tests)."""
    with _instances_lock:
        _instances.clear()
    with CacheManager._class_lock:
        CacheManager._memory_caches.clear()
        CacheManager._memory_locks.clear()


def cached(cache_manager_fn: Callable[[], CacheManager], key_fn: Optional[Callable] = None):
    """Decorator to cache function results."""

    def decorator(func: Callable):
        @wraps(func)
        def wrapper(*args, **kwargs):
            cache = cache_manager_fn()
            cache_key = key_fn(*args, **kwargs) if key_fn else _make_key(func.__name__, *args, **kwargs)
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value
            result = func(*args, **kwargs)
            cache.set(cache_key, result)
            return result

        wrapper.cache_clear = lambda: cache_manager_fn().clear()
        return wrapper

    return decorator
