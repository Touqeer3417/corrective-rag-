"""Redis-backed rate limiting (sliding-window counter).

Algorithm: two adjacent fixed windows are weighted by how far we are into the
current one (``prev * (1 - elapsed) + current``).  It approximates a true sliding
window with O(1) memory per key and smooths the burst-at-the-boundary problem of
plain fixed windows.  All counters live in Redis, so the limit is shared by every
API replica.  If Redis errors, the limiter transparently falls back to a
per-process counter (stricter protection than failing open) and counts the event
in ``crag_rate_limit_backend_errors_total``.
"""
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

import redis
from fastapi import Depends, Request

from app.config import get_settings
from app.core.auth import Principal, get_current_principal
from app.core.exceptions import RateLimitedError
from app.core.logging import get_logger
from app.core.metrics import RATE_LIMIT_BACKEND_ERRORS, RATE_LIMIT_REJECTIONS
from app.core.redis_client import get_redis

logger = get_logger("core.rate_limit")

_PERIODS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


@dataclass(frozen=True)
class Rate:
    limit: int
    window: int  # seconds

    @classmethod
    def parse(cls, spec: str) -> "Rate":
        count, period = spec.strip().lower().split("/")
        return cls(int(count), _PERIODS[period])


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_after: int  # seconds until the current window rolls over

    def headers(self) -> Dict[str, str]:
        return {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_after),
        }


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._local: Dict[str, Tuple[int, int, int]] = {}  # key -> (window_idx, count, prev_count)
        self._lock = threading.Lock()
        self._last_backend_warning = 0.0

    # -- computation shared by both backends -------------------------------
    @staticmethod
    def _decide(rate: Rate, current: int, previous: int, now: float) -> RateLimitResult:
        elapsed = (now % rate.window) / rate.window
        estimated = previous * (1.0 - elapsed) + current
        allowed = estimated <= rate.limit
        remaining = max(0, int(math.floor(rate.limit - estimated)))
        reset_after = max(1, int(math.ceil(rate.window - (now % rate.window))))
        return RateLimitResult(allowed, rate.limit, remaining if allowed else 0, reset_after)

    # -- backends -----------------------------------------------------------
    def _hit_redis(self, client: redis.Redis, key: str, rate: Rate, now: float) -> RateLimitResult:
        window = int(now // rate.window)
        cur_key, prev_key = f"crag:rl:{key}:{window}", f"crag:rl:{key}:{window - 1}"
        pipe = client.pipeline(transaction=False)
        pipe.incr(cur_key)
        pipe.expire(cur_key, rate.window * 2)
        pipe.get(prev_key)
        current, _, previous = pipe.execute()
        return self._decide(rate, int(current), int(previous or 0), now)

    def _hit_local(self, key: str, rate: Rate, now: float) -> RateLimitResult:
        window = int(now // rate.window)
        with self._lock:
            w, count, prev = self._local.get(key, (window, 0, 0))
            if w == window - 1:
                w, count, prev = window, 0, count
            elif w < window - 1:
                w, count, prev = window, 0, 0
            count += 1
            self._local[key] = (w, count, prev)
            if len(self._local) > 50_000:  # bound memory
                self._local = {k: v for k, v in self._local.items() if v[0] >= window - 1}
        return self._decide(rate, count, prev, now)

    def hit(self, scope: str, identity: str, rate: Rate) -> RateLimitResult:
        key = f"{scope}:{identity}"
        now = self._clock()
        client = get_redis()
        if client is not None:
            try:
                return self._hit_redis(client, key, rate, now)
            except redis.RedisError as exc:
                RATE_LIMIT_BACKEND_ERRORS.inc()
                if now - self._last_backend_warning > 30:
                    self._last_backend_warning = now
                    logger.warning("Rate limiter Redis error, using local counters: %s", type(exc).__name__)
        return self._hit_local(key, rate, now)

    def reset_local(self) -> None:
        with self._lock:
            self._local.clear()


_limiter = RateLimiter()


def get_rate_limiter() -> RateLimiter:
    return _limiter


def client_ip(request: Request) -> str:
    """Client address as seen by the app.

    Behind a reverse proxy run uvicorn with ``--proxy-headers`` and
    ``--forwarded-allow-ips=<proxy ip/cidr>``: it then rewrites ``request.client``
    from ``X-Forwarded-For`` *only for trusted proxies*, so a client cannot spoof
    its address by sending that header itself.
    """
    return request.client.host if request.client else "unknown"


def enforce(scope: str, identity: str, spec: str, request: Optional[Request] = None) -> RateLimitResult:
    """Apply a limit; raise ``RateLimitedError`` (HTTP 429 + Retry-After) when exceeded."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return RateLimitResult(True, 0, 0, 0)
    result = get_rate_limiter().hit(scope, identity, Rate.parse(spec))
    if request is not None:
        request.state.rate_limit = result  # middleware turns this into X-RateLimit-* headers
    if not result.allowed:
        RATE_LIMIT_REJECTIONS.labels(scope=scope).inc()
        logger.warning("Rate limit exceeded", extra={"scope": scope, "identity": identity})
        raise RateLimitedError(retry_after=result.reset_after, headers=result.headers())
    return result


def rate_limited(scope: str, setting_name: str):
    """Dependency factory limiting an authenticated endpoint per user.

    ``setting_name`` is the ``Settings`` attribute holding the ``N/period`` spec,
    e.g. ``rate_limited("chat", "rate_limit_chat")``.
    """

    def dependency(request: Request, principal: Principal = Depends(get_current_principal)) -> None:
        identity = principal.user_id if not principal.anonymous else client_ip(request)
        enforce(scope, identity, getattr(get_settings(), setting_name), request)

    dependency.__name__ = f"rate_limit_{scope}"
    return dependency


def default_rate_limit(request: Request) -> None:
    """Coarse per-IP limit for unauthenticated/cheap endpoints."""
    enforce("default", client_ip(request), get_settings().rate_limit_default, request)
