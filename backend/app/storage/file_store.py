"""Deprecated shim: uploads now live in the pluggable object store.

``get_file_store()`` is kept so older imports keep working; new code should use
``app.storage.object_store.get_upload_store``.
"""
from app.storage.object_store import ObjectStore, get_upload_store


def get_file_store() -> ObjectStore:
    return get_upload_store()


__all__ = ["get_file_store"]
