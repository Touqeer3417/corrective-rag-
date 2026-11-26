"""FastAPI application factory."""
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.errors import register_exception_handlers
from app.api.middleware import BodyLimitMiddleware, RequestContextMiddleware
from app.config import get_settings
from app.core.auth import ensure_bootstrap_admin
from app.core.dependency_check import check_runtime_dependencies
from app.core.lifecycle import READINESS, warmup_until_ready
from app.core.logging import get_logger, setup_logging

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    settings = get_settings()

    # 1. Refuse to start when installed packages and configuration disagree.
    check_runtime_dependencies(settings)

    # 2. Database schema.  Dev/test migrate automatically; in production run the
    #    explicit migration job (`python -m app.cli db upgrade`) before rolling out.
    from app.db.migrate import is_up_to_date, upgrade_to_head

    if settings.should_auto_migrate:
        await asyncio.to_thread(upgrade_to_head)
    elif not await asyncio.to_thread(is_up_to_date):
        logger.error("Database migrations are pending: /ready stays 503 until `python -m app.cli db upgrade` has run")

    # 3. Initial administrator + recovery sweep for documents interrupted by a restart.
    if await asyncio.to_thread(is_up_to_date):
        await asyncio.to_thread(ensure_bootstrap_admin)

    from app.jobs.maintenance import MaintenanceRunner

    runner = MaintenanceRunner()
    app.state.maintenance = runner
    runner.start()

    # 4. Heavy models load in the background; /ready is 503 until they are up.
    READINESS.reset()
    warmup_task = None
    if settings.warmup_on_startup:
        logger.info("Warming up models in the background (/ready stays 503 until done)...")
        warmup_task = asyncio.create_task(warmup_until_ready())

    try:
        yield
    finally:
        logger.info("Shutting down CRAG API")
        if warmup_task:
            warmup_task.cancel()
        await asyncio.to_thread(runner.stop)
        from app.core.singleton import reset_all_singletons

        await asyncio.to_thread(reset_all_singletons)  # drains the inline queue, closes pools


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Production-Ready Corrective RAG (CRAG) for Company Document Search",
        # Swagger / ReDoc / the OpenAPI schema are never exposed in production.
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )

    register_exception_handlers(app)

    # Middleware: the LAST one added is the OUTERMOST.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)
    if settings.allowed_hosts and "*" not in settings.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,  # explicit trusted origins only
        allow_credentials=False,  # bearer tokens in headers; no cookies => no CSRF surface
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"],
        max_age=600,
    )

    prefix = settings.api_prefix
    from app.api.v1 import auth, chat, documents, health

    app.include_router(health.router, prefix=prefix, tags=["Health"])
    app.include_router(auth.router, prefix=f"{prefix}/auth", tags=["Auth"])
    app.include_router(documents.router, prefix=f"{prefix}/documents", tags=["Documents"])
    app.include_router(chat.router, prefix=f"{prefix}/chat", tags=["Chat"])
    app.include_router(health.metrics_router)

    return app


app = create_app()
