"""Engine / session management for SQLite (dev, tests) and PostgreSQL (prod)."""
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.core.logging import get_logger
from app.core.singleton import singleton

logger = get_logger("db.session")


def normalize_database_url(url: str) -> str:
    """Map generic URLs onto the installed drivers.

    ``postgres://`` / ``postgresql://`` -> ``postgresql+psycopg://`` (psycopg 3).
    """
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def build_engine(url: str) -> Engine:
    settings = get_settings()
    url = normalize_database_url(url)
    parsed = make_url(url)

    if parsed.get_backend_name() == "sqlite":
        in_memory = parsed.database in (None, "", ":memory:")
        if not in_memory:
            Path(parsed.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
        kwargs = {"connect_args": {"check_same_thread": False, "timeout": 30}}
        if in_memory:
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, future=True, **kwargs)

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            if not in_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

        return engine

    return create_engine(
        url,
        future=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        pool_recycle=1800,
    )


@singleton
def get_engine() -> Engine:
    engine = build_engine(get_settings().database_url)
    logger.info("Database engine ready (%s)", engine.dialect.name)
    return engine


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commit on success, roll back on any error."""
    session = Session(get_engine(), expire_on_commit=False, autoflush=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engine() -> None:
    """Release all pooled connections (shutdown, tests)."""
    if get_engine.is_created():  # type: ignore[attr-defined]
        get_engine().dispose()
    get_engine.reset()  # type: ignore[attr-defined]
