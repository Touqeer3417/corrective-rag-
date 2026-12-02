"""Health, readiness, system status and metrics endpoints."""
import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.auth import Principal, principal_from_token, require_role
from app.core.exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from app.core.lifecycle import run_readiness_checks
from app.core.logging import get_logger
from app.core.metrics import cache_hit_rates

logger = get_logger("api.health")
router = APIRouter()
metrics_router = APIRouter()
_bearer = HTTPBearer(auto_error=False)


@router.get("/health", status_code=status.HTTP_200_OK)
async def health_check():
    """Liveness: the process is up and serving."""
    return {"status": "healthy", "service": "crag-backend"}


@router.get("/ready")
async def readiness_check():
    """Readiness: 200 only when models are loaded and every dependency answers; otherwise 503."""
    checks = await run_in_threadpool(run_readiness_checks)
    ready = all(value == "ok" for value in checks.values())
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "checks": checks},
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/system/status")
async def system_status(_: Principal = Depends(require_role("viewer"))):
    """Authenticated status for the dashboard: readiness plus indexing-queue health."""
    from app.jobs.queue import get_job_queue

    checks = await run_in_threadpool(run_readiness_checks)

    def queue_info():
        try:
            queue = get_job_queue()
            return {"depth": queue.depth(), "workers": queue.worker_count()}
        except Exception:
            return {"depth": None, "workers": None}

    return {
        "ready": all(v == "ok" for v in checks.values()),
        "checks": checks,
        "queue": await run_in_threadpool(queue_info),
        "version": get_settings().app_version,
    }


@router.get("/system/stats")
async def system_stats(_: Principal = Depends(require_role("admin"))):
    """Operational summary (cache hit rates since process start)."""
    return {"cache_hit_rate": cache_hit_rates()}


# --------------------------------------------------------------------------
# Prometheus scrape endpoint (not under the API prefix)
# --------------------------------------------------------------------------
def _metrics_access(credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> None:
    settings = get_settings()
    if not settings.metrics_enabled:
        raise NotFoundError("Not found")
    presented = credentials.credentials if credentials else ""
    if settings.metrics_token and presented and hmac.compare_digest(presented, settings.metrics_token):
        return
    if not settings.auth_enabled and not settings.metrics_token and not settings.is_production:
        return  # development convenience only; a public login-free production instance keeps /metrics closed
    if presented:
        principal = principal_from_token(presented)
        if not principal.has_role("admin"):
            raise ForbiddenError()
        return
    raise UnauthorizedError("Authentication required")


@metrics_router.get("/metrics", include_in_schema=False, dependencies=[Depends(_metrics_access)])
async def metrics() -> Response:
    from app.jobs.maintenance import refresh_gauges

    try:
        await run_in_threadpool(refresh_gauges)
    except Exception as exc:  # metrics must keep working when a dependency is down
        logger.warning("Gauge refresh failed: %s", type(exc).__name__)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
