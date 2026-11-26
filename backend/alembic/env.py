"""Alembic environment.

* The URL comes from the application settings (``DATABASE_URL``), never from
  ``alembic.ini``.
* ``config.attributes["connection"]`` lets callers (tests, ``app.db.migrate``)
  run migrations on an existing connection/engine, e.g. an in-memory SQLite DB.
* ``logging.config.fileConfig`` is intentionally NOT called: it would reset the
  application's structured logging when migrations run in-process.
"""
from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import get_settings
from app.db.models import Base
from app.db.session import normalize_database_url

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    return normalize_database_url(
        config.get_main_option("sqlalchemy.url") or get_settings().database_url
    )


def run_migrations_offline() -> None:
    """Emit SQL to stdout (``alembic upgrade head --sql``) without a DB connection."""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    provided = config.attributes.get("connection")
    if provided is not None:
        _run(provided)
        return
    connectable = engine_from_config(
        {"sqlalchemy.url": _url()}, prefix="", poolclass=pool.NullPool
    )
    with connectable.connect() as connection:
        _run(connection)
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
