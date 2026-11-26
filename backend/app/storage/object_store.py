"""Durable shared object storage: local filesystem (dev) or S3-compatible (prod).

Used for two things, via two namespaces:

* ``uploads``  - the original uploaded documents (so a worker on another host,
  or a restarted container, can still re-index them);
* ``bm25``     - the persisted, shared BM25 index.

Keys are always ``/``-separated relative paths.  Both backends validate keys so
a malicious or corrupt key can never escape the storage root / prefix.
"""
import os
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from app.config import get_settings
from app.core.exceptions import ObjectNotFoundError, ObjectStoreError
from app.core.logging import get_logger
from app.core.singleton import singleton

logger = get_logger("storage.object")


@dataclass(frozen=True)
class ObjectStat:
    size: int
    #: Opaque change marker (S3 ETag / local mtime+size). Equal => same content.
    version: str


def validate_key(key: str) -> str:
    """Reject keys that could escape the store root or confuse a backend."""
    if not key or key != key.strip():
        raise ObjectStoreError("Invalid storage key")
    if "\x00" in key or "\\" in key or key.startswith("/"):
        raise ObjectStoreError("Invalid storage key")
    parts = key.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ObjectStoreError("Invalid storage key")
    return key


class ObjectStore(ABC):
    """Minimal blob-store interface."""

    @abstractmethod
    def put_file(self, key: str, path: "str | Path", content_type: Optional[str] = None) -> None: ...

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> None: ...

    @abstractmethod
    def get_bytes(self, key: str) -> bytes: ...

    @abstractmethod
    def download(self, key: str, dest: "str | Path") -> None: ...

    @abstractmethod
    def delete(self, key: str) -> bool: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def stat(self, key: str) -> Optional[ObjectStat]: ...

    @abstractmethod
    def list_keys(self, prefix: str = "") -> Iterator[str]: ...

    @abstractmethod
    def healthcheck(self) -> None:
        """Raise if the store is not usable."""


# ---------------------------------------------------------------------------
# Local filesystem
# ---------------------------------------------------------------------------
class LocalObjectStore(ObjectStore):
    def __init__(self, root: "str | Path") -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        validate_key(key)
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root):  # defence in depth
            raise ObjectStoreError("Invalid storage key")
        return target

    @staticmethod
    def _tmp_for(target: Path) -> Path:
        return target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")

    def put_file(self, key: str, path: "str | Path", content_type: Optional[str] = None) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._tmp_for(target)
        try:
            with open(path, "rb") as src, open(tmp, "wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._tmp_for(target)
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def get_bytes(self, key: str) -> bytes:
        target = self._path(key)
        try:
            return target.read_bytes()
        except FileNotFoundError as exc:
            raise ObjectNotFoundError(key) from exc

    def download(self, key: str, dest: "str | Path") -> None:
        source = self._path(key)
        if not source.is_file():
            raise ObjectNotFoundError(key)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(source, "rb") as src, open(dest, "wb") as dst:
            while chunk := src.read(1024 * 1024):
                dst.write(chunk)

    def delete(self, key: str) -> bool:
        target = self._path(key)
        if target.is_file():
            target.unlink()
            return True
        return False

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def stat(self, key: str) -> Optional[ObjectStat]:
        target = self._path(key)
        try:
            info = target.stat()
        except FileNotFoundError:
            return None
        return ObjectStat(size=info.st_size, version=f"{info.st_mtime_ns}-{info.st_size}")

    def list_keys(self, prefix: str = "") -> Iterator[str]:
        for path in self.root.rglob("*"):
            if path.is_file() and not path.name.endswith(".tmp"):
                key = path.relative_to(self.root).as_posix()
                if key.startswith(prefix):
                    yield key

    def healthcheck(self) -> None:
        probe = self.root / f".health-{uuid.uuid4().hex[:8]}"
        try:
            probe.write_bytes(b"ok")
        except OSError as exc:
            raise ObjectStoreError(f"storage root not writable: {type(exc).__name__}") from exc
        finally:
            probe.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# S3 compatible (AWS S3, MinIO, Cloudflare R2, ...)
# ---------------------------------------------------------------------------
class S3ObjectStore(ObjectStore):
    def __init__(self, client: Any, bucket: str, prefix: str = "", sse: Optional[str] = None) -> None:
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.sse = sse

    # -- helpers ------------------------------------------------------------
    def _k(self, key: str) -> str:
        validate_key(key)
        return f"{self.prefix}/{key}" if self.prefix else key

    @staticmethod
    def _is_missing(exc: Exception) -> bool:
        response = getattr(exc, "response", None) or {}
        code = str(response.get("Error", {}).get("Code", ""))
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in {"404", "NoSuchKey", "NotFound"} or status == 404

    def _extra(self, content_type: Optional[str]) -> dict:
        extra: dict = {}
        if content_type:
            extra["ContentType"] = content_type
        if self.sse:
            extra["ServerSideEncryption"] = self.sse
        return extra

    # -- interface ----------------------------------------------------------
    def put_file(self, key: str, path: "str | Path", content_type: Optional[str] = None) -> None:
        try:
            self.client.upload_file(str(path), self.bucket, self._k(key), ExtraArgs=self._extra(content_type))
        except Exception as exc:
            raise ObjectStoreError(f"S3 upload failed: {type(exc).__name__}") from exc

    def put_bytes(self, key: str, data: bytes, content_type: Optional[str] = None) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._k(key), Body=data, **self._extra(content_type))
        except Exception as exc:
            raise ObjectStoreError(f"S3 put failed: {type(exc).__name__}") from exc

    def get_bytes(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()
        except Exception as exc:
            if self._is_missing(exc):
                raise ObjectNotFoundError(key) from exc
            raise ObjectStoreError(f"S3 get failed: {type(exc).__name__}") from exc

    def download(self, key: str, dest: "str | Path") -> None:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.client.download_file(self.bucket, self._k(key), str(dest))
        except Exception as exc:
            dest.unlink(missing_ok=True)
            if self._is_missing(exc):
                raise ObjectNotFoundError(key) from exc
            raise ObjectStoreError(f"S3 download failed: {type(exc).__name__}") from exc

    def delete(self, key: str) -> bool:
        existed = self.exists(key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._k(key))
        except Exception as exc:
            raise ObjectStoreError(f"S3 delete failed: {type(exc).__name__}") from exc
        return existed

    def exists(self, key: str) -> bool:
        return self.stat(key) is not None

    def stat(self, key: str) -> Optional[ObjectStat]:
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=self._k(key))
        except Exception as exc:
            if self._is_missing(exc):
                return None
            raise ObjectStoreError(f"S3 head failed: {type(exc).__name__}") from exc
        version = str(head.get("ETag", "")).strip('"') or str(head.get("LastModified", ""))
        return ObjectStat(size=int(head.get("ContentLength", 0)), version=version)

    def list_keys(self, prefix: str = "") -> Iterator[str]:
        full_prefix = f"{self.prefix}/{prefix}" if self.prefix else prefix
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                yield key[len(self.prefix) + 1:] if self.prefix else key

    def healthcheck(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except Exception as exc:
            raise ObjectStoreError(f"S3 bucket unreachable: {type(exc).__name__}") from exc


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------
def build_s3_client() -> Any:
    import boto3
    from botocore.config import Config

    settings = get_settings()
    kwargs: dict = {}
    if settings.s3_endpoint_url:
        kwargs["endpoint_url"] = settings.s3_endpoint_url
    if settings.s3_region:
        kwargs["region_name"] = settings.s3_region
    if settings.s3_access_key_id and settings.s3_secret_access_key:
        kwargs["aws_access_key_id"] = settings.s3_access_key_id
        kwargs["aws_secret_access_key"] = settings.s3_secret_access_key
    return boto3.client(
        "s3",
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 5, "mode": "standard"},
            connect_timeout=5,
            read_timeout=60,
            s3={"addressing_style": settings.s3_addressing_style},
        ),
        **kwargs,
    )


def _make_store(namespace: str) -> ObjectStore:
    settings = get_settings()
    if settings.storage_backend == "s3":
        if not settings.s3_bucket:
            raise ObjectStoreError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        prefix = f"{settings.s3_prefix.strip('/')}/{namespace}".strip("/")
        return S3ObjectStore(
            build_s3_client(), settings.s3_bucket, prefix=prefix, sse=settings.s3_server_side_encryption
        )
    root = settings.upload_dir if namespace == "uploads" else settings.bm25_index_path
    return LocalObjectStore(root)


@singleton
def get_upload_store() -> ObjectStore:
    return _make_store("uploads")


@singleton
def get_index_store() -> ObjectStore:
    return _make_store("bm25")
