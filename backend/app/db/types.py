"""Custom SQLAlchemy column types."""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, String
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    """Timezone-aware UTC "now" (``datetime.utcnow`` is deprecated and naive)."""
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Always-UTC, always-aware datetimes on every backend.

    * PostgreSQL stores a real ``TIMESTAMP WITH TIME ZONE``.
    * SQLite stores the ISO-8601 *naive UTC* string - byte-for-byte the format
      the original ``DocumentStore`` wrote with ``datetime.utcnow().isoformat()``
      - so existing rows in an existing ``crag.db`` keep working untouched.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(40))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: Optional[datetime], dialect: Dialect):
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        if dialect.name == "sqlite":
            return value.replace(tzinfo=None).isoformat()
        return value

    def process_result_value(self, value, dialect: Dialect) -> Optional[datetime]:
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
