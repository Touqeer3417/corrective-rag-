"""Shared Redis connection factories.

* ``get_redis()``     - text client (``decode_responses=True``) for cache, rate
  limiting, token revocation, locks and quotas.
* ``get_rq_redis()``  - *binary* client required by RQ (it pickles/serialises
  job data and must not decode responses).

Both return ``None`` when ``REDIS_URL`` is not configured so development and
tests can run without Redis; production validation makes Redis mandatory.
Connections are created lazily and carry explicit socket timeouts so an
unreachable Redis can never hang a request.
"""
from typing import Optional

import redis

from app.config import get_settings
from app.core.singleton import singleton


def _build(decode: bool) -> Optional[redis.Redis]:
    settings = get_settings()
    if not settings.redis_url:
        return None
    return redis.Redis.from_url(
        settings.redis_url,
        decode_responses=decode,
        socket_connect_timeout=settings.redis_socket_timeout_seconds,
        socket_timeout=settings.redis_socket_timeout_seconds,
        health_check_interval=30,
        retry_on_timeout=True,
    )


@singleton
def get_redis() -> Optional[redis.Redis]:
    return _build(decode=True)


@singleton
def get_rq_redis() -> Optional[redis.Redis]:
    return _build(decode=False)


def redis_ping() -> bool:
    """True if Redis is configured and answering."""
    client = get_redis()
    if client is None:
        return False
    try:
        return bool(client.ping())
    except redis.RedisError:
        return False
