"""Programmatic access to Alembic (used by the CLI, startup and tests)."""
from pathlib import Path
from typing import Optional

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

from app.core.logging import get_logger
from app.db.session import get_engine

logger = get_logger("db.migrate")

BACKEND_DIR = Path(__file__).resolve().parents[2]


def alembic_config(engine: Optional[Engine] = None) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head() or ""


def current_revision(engine: Optional[Engine] = None) -> Optional[str]:
    engine = engine or get_engine()
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def is_up_to_date(engine: Optional[Engine] = None) -> bool:
    return current_revision(engine) == head_revision()


def upgrade_to_head(engine: Optional[Engine] = None) -> None:
    """Apply all pending migrations (no-op when already at head)."""
    engine = engine or get_engine()
    cfg = alembic_config()
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        before = MigrationContext.configure(connection).get_current_revision()
        command.upgrade(cfg, "head")
    after = current_revision(engine)
    if before != after:
        logger.info("Database migrated", extra={"from_revision": before, "to_revision": after})
