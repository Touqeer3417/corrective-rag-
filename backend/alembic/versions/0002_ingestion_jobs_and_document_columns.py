"""Durable indexing: job table + additive document columns.

* Adds ``error_message``, ``storage_key``, ``content_sha256``, ``uploaded_by``
  and ``attempts`` to ``documents`` (only when missing - idempotent).
* Creates ``ingestion_jobs``.
* Back-fills ``storage_key = filename`` so *existing* documents resolve to their
  already-stored file (legacy layout: file name directly under the upload root).
  Legacy rows stuck in ``processing`` are therefore recoverable by the
  maintenance sweep instead of being orphaned.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _timestamp(bind) -> sa.types.TypeEngine:
    return sa.String(40) if bind.dialect.name == "sqlite" else sa.DateTime(timezone=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    existing = {c["name"] for c in inspector.get_columns("documents")}
    additions = [
        sa.Column("error_message", sa.Text()),
        sa.Column("storage_key", sa.String(1024)),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("uploaded_by", sa.String(36)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    ]
    for column in additions:
        if column.name not in existing:
            op.add_column("documents", column)

    indexes = {i["name"] for i in inspector.get_indexes("documents")}
    if "idx_documents_sha256" not in indexes:
        op.create_index("idx_documents_sha256", "documents", ["content_sha256"])

    # Existing documents: their file lives at <upload_root>/<filename>.
    op.execute(sa.text("UPDATE documents SET storage_key = filename WHERE storage_key IS NULL"))

    if "ingestion_jobs" not in inspector.get_table_names():
        ts = _timestamp(bind)
        op.create_table(
            "ingestion_jobs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column(
                "document_id",
                sa.String(36),
                sa.ForeignKey("documents.document_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("last_error", sa.Text()),
            sa.Column("worker_id", sa.String(128)),
            sa.Column("created_at", ts, nullable=False),
            sa.Column("started_at", ts),
            sa.Column("heartbeat_at", ts),
            sa.Column("finished_at", ts),
        )
        op.create_index("idx_ingestion_jobs_document", "ingestion_jobs", ["document_id"])
        op.create_index("idx_ingestion_jobs_status", "ingestion_jobs", ["status"])


def downgrade() -> None:
    # Additive columns hold user-visible state; keep them. Only the job table
    # (operational data) is dropped.
    op.drop_table("ingestion_jobs")
