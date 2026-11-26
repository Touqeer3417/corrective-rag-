"""Operations CLI:  ``python -m app.cli <group> <command>``

    db upgrade | current | copy-from-sqlite --source sqlite:///./data/sqlite/crag.db
    users create|list|set-password|deactivate
    jobs recover | requeue --document-id ID
    storage push-local        # copy local uploads / legacy BM25 data into the configured S3 store

Every command is non-destructive: nothing is ever deleted or overwritten.
"""
import argparse
import getpass
import sys
from pathlib import Path
from typing import List, Optional

from app.config import get_settings
from app.core.logging import setup_logging


# --------------------------------------------------------------------------- db
def cmd_db_upgrade(_: argparse.Namespace) -> int:
    from app.db.migrate import current_revision, upgrade_to_head

    upgrade_to_head()
    print(f"Database is at revision {current_revision()}")
    return 0


def cmd_db_current(_: argparse.Namespace) -> int:
    from app.db.migrate import current_revision, head_revision

    print(f"current={current_revision()} head={head_revision()}")
    return 0


def cmd_db_copy_from_sqlite(args: argparse.Namespace) -> int:
    """Copy existing document rows from a legacy SQLite file into the configured database.

    Rows whose id already exists in the target are skipped (safe to re-run).
    """
    import sqlite3

    from app.db.migrate import upgrade_to_head
    from app.db.models import Document
    from app.db.session import session_scope

    source = args.source.replace("sqlite:///", "")
    if not Path(source).is_file():
        print(f"Source database not found: {source}", file=sys.stderr)
        return 1
    upgrade_to_head()
    con = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    columns = {r["name"] for r in con.execute("PRAGMA table_info(documents)")}
    copied = skipped = 0
    with session_scope() as session:
        for row in con.execute("SELECT * FROM documents"):
            data = dict(row)
            if session.get(Document, data["document_id"]) is not None:
                skipped += 1
                continue
            session.add(
                Document(
                    document_id=data["document_id"],
                    filename=data["filename"],
                    original_name=data["original_name"],
                    file_type=data["file_type"],
                    file_size=data["file_size"],
                    status=data["status"],
                    chunk_count=data.get("chunk_count") or 0,
                    page_count=data.get("page_count"),
                    meta=data.get("metadata"),
                    created_at=data["created_at"],
                    updated_at=data["updated_at"],
                    error_message=data.get("error_message") if "error_message" in columns else None,
                    storage_key=(data.get("storage_key") if "storage_key" in columns else None) or data["filename"],
                    content_sha256=data.get("content_sha256") if "content_sha256" in columns else None,
                    uploaded_by=None,
                    attempts=0,
                )
            )
            copied += 1
    con.close()
    print(f"Copied {copied} document(s), skipped {skipped} already present.")
    return 0


# ------------------------------------------------------------------------ users
def _password(args: argparse.Namespace) -> str:
    if getattr(args, "password", None):
        return args.password
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match")
    return first


def cmd_users_create(args: argparse.Namespace) -> int:
    from app.core.auth import hash_password, validate_password_policy
    from app.db.migrate import upgrade_to_head
    from app.storage.user_store import get_user_store

    upgrade_to_head()
    store = get_user_store()
    if store.get_by_username(args.username):
        print("A user with this name already exists.", file=sys.stderr)
        return 1
    password = _password(args)
    validate_password_policy(password, args.username)
    user = store.create(args.username, hash_password(password), role=args.role)
    print(f"Created {user.role} '{user.username}' ({user.id})")
    return 0


def cmd_users_list(_: argparse.Namespace) -> int:
    from app.storage.user_store import get_user_store

    for u in get_user_store().list():
        print(f"{u.username:<24} {u.role:<8} {'active' if u.is_active else 'DISABLED'}  {u.id}")
    return 0


def cmd_users_set_password(args: argparse.Namespace) -> int:
    from app.core.auth import hash_password, validate_password_policy
    from app.storage.user_store import get_user_store

    store = get_user_store()
    user = store.get_by_username(args.username)
    if user is None:
        print("No such user.", file=sys.stderr)
        return 1
    password = _password(args)
    validate_password_policy(password, user.username)
    store.update(user.id, password_hash=hash_password(password))
    print("Password updated; existing sessions are invalidated.")
    return 0


def cmd_users_deactivate(args: argparse.Namespace) -> int:
    from app.storage.user_store import get_user_store

    store = get_user_store()
    user = store.get_by_username(args.username)
    if user is None:
        print("No such user.", file=sys.stderr)
        return 1
    if user.role == "admin" and store.count_active_admins() <= 1:
        print("Refusing to deactivate the last active administrator.", file=sys.stderr)
        return 1
    store.update(user.id, is_active=False)
    print(f"Deactivated '{user.username}'")
    return 0


# ------------------------------------------------------------------------- jobs
def cmd_jobs_recover(_: argparse.Namespace) -> int:
    from app.jobs.maintenance import recover_documents

    print(recover_documents())
    return 0


def cmd_jobs_requeue(args: argparse.Namespace) -> int:
    from app.jobs.maintenance import requeue_document
    from app.storage.document_store import get_document_store

    store = get_document_store()
    if store.get_record(args.document_id) is None:
        print("No such document.", file=sys.stderr)
        return 1
    store.requeue(args.document_id)
    print(f"Queued job {requeue_document(args.document_id, 'cli re-queue')}")
    return 0


# ---------------------------------------------------------------------- storage
def cmd_storage_push_local(_: argparse.Namespace) -> int:
    """Copy local uploads + legacy BM25 JSON into the configured (S3) object store."""
    from app.storage.object_store import LocalObjectStore, get_index_store, get_upload_store

    settings = get_settings()
    if settings.storage_backend != "s3":
        print("Set STORAGE_BACKEND=s3 (and the S3_* variables) first.", file=sys.stderr)
        return 1
    copied = skipped = 0
    for source, dest, only in (
        (LocalObjectStore(settings.upload_dir), get_upload_store(), None),
        (LocalObjectStore(settings.bm25_index_path), get_index_store(), {"index.json.gz", "metadata.json"}),
    ):
        for key in list(source.list_keys()):
            if (only and key not in only) or key.startswith(".locks/") or key.endswith(".pkl"):
                continue  # never move pickles
            if dest.exists(key):
                skipped += 1
                continue
            dest.put_bytes(key, source.get_bytes(key))
            copied += 1
    print(f"Copied {copied} object(s), skipped {skipped} already present.")
    return 0


# ------------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    groups = parser.add_subparsers(dest="group", required=True)

    db = groups.add_parser("db").add_subparsers(dest="command", required=True)
    db.add_parser("upgrade").set_defaults(func=cmd_db_upgrade)
    db.add_parser("current").set_defaults(func=cmd_db_current)
    p = db.add_parser("copy-from-sqlite")
    p.add_argument("--source", required=True)
    p.set_defaults(func=cmd_db_copy_from_sqlite)

    users = groups.add_parser("users").add_subparsers(dest="command", required=True)
    p = users.add_parser("create")
    p.add_argument("--username", required=True)
    p.add_argument("--role", choices=["viewer", "editor", "admin"], default="viewer")
    p.add_argument("--password", help="omit to be prompted (recommended; avoids shell history)")
    p.set_defaults(func=cmd_users_create)
    users.add_parser("list").set_defaults(func=cmd_users_list)
    p = users.add_parser("set-password")
    p.add_argument("--username", required=True)
    p.add_argument("--password")
    p.set_defaults(func=cmd_users_set_password)
    p = users.add_parser("deactivate")
    p.add_argument("--username", required=True)
    p.set_defaults(func=cmd_users_deactivate)

    jobs = groups.add_parser("jobs").add_subparsers(dest="command", required=True)
    jobs.add_parser("recover").set_defaults(func=cmd_jobs_recover)
    p = jobs.add_parser("requeue")
    p.add_argument("--document-id", required=True)
    p.set_defaults(func=cmd_jobs_requeue)

    storage = groups.add_parser("storage").add_subparsers(dest="command", required=True)
    storage.add_parser("push-local").set_defaults(func=cmd_storage_push_local)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    setup_logging()
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
