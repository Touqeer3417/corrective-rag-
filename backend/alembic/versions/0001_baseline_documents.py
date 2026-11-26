"""Baseline: the ``documents`` table.

Databases created by earlier releases already contain this table (it was
created with ``CREATE TABLE IF NOT EXISTS``).  This migration therefore
*adopts* them: when the table exists it does nothing, so no data is touched.
Fresh databases (new SQLite files, PostgreSQL) get the table created here.

Revision ID: 0001
Revises:
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "documents" in inspector.get_table_names():
        return  # legacy database: adopt as-is

    # SQLite keeps ISO strings (legacy format); PostgreSQL gets real timestamps.
    timestamp = sa.String(40) if bind.dialect.name == "sqlite" else sa.DateTime(timezone=True)
    op.create_table(
        "documents",
        sa.Column("document_id", sa.String(36), primary_key=True),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("original_name", sa.String(512), nullable=False),
        sa.Column("file_type", sa.String(16), nullable=False),
        sa.Column("file_size", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("chunk_count", sa.Integer, server_default="0"),
        sa.Column("page_count", sa.Integer),
        sa.Column("metadata", sa.Text),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("updated_at", timestamp, nullable=False),
    )
    op.create_index("idx_documents_status", "documents", ["status"])
    op.create_index("idx_documents_created", "documents", ["created_at"])


def downgrade() -> None:
    # Dropping the documents table would destroy user data; refuse.
    raise RuntimeError("Refusing to drop the documents table (data safety).")
