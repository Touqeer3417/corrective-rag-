"""BM25 sparse retrieval with durable, shared, multi-instance-safe persistence.

What changed compared with the original in-process index
--------------------------------------------------------
* **No pickle.**  ``bm25.pkl`` was unpickled from disk; with shared storage that
  is a remote-code-execution vector.  The index is now plain gzip-JSON
  (documents + tokenised corpus) and ``BM25Okapi`` is rebuilt in memory.  The
  legacy ``metadata.json`` (same data) is still *read* for upgrade; the old files
  are never deleted.
* **Shared storage.**  The blob lives in an ``ObjectStore`` (local dir in dev,
  S3-compatible in production) so API replicas and indexing workers see the same
  index.
* **Multi-writer safety.**  Writers take a distributed lock, re-read the latest
  state, apply the change and write back (read-modify-write), so concurrent
  workers never overwrite each other.
* **Readers stay fresh.**  Searches compare the store's version marker (S3 ETag /
  mtime) at most every ``BM25_REFRESH_INTERVAL_SECONDS`` and reload when another
  process changed the index.
* **Thread safety.**  Searches run on an immutable snapshot and return *copies*
  of chunks - the original mutated shared chunk objects (``chunk.score = ...``),
  which raced across concurrent chat requests.
"""
import gzip
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from rank_bm25 import BM25Okapi

from app.config import get_settings
from app.core.exceptions import BM25IndexError, ObjectNotFoundError
from app.core.locks import distributed_lock
from app.core.logging import get_logger
from app.core.singleton import singleton
from app.schemas.document import DocumentChunk
from app.storage.object_store import ObjectStore, get_index_store

logger = get_logger("retrieval.sparse")

INDEX_KEY = "index.json.gz"
LEGACY_KEY = "metadata.json"  # written by earlier versions (documents + tokenized_corpus)
_TOKEN_RE = re.compile(r"\b[a-zA-Z0-9]+\b")


def tokenize(text: str) -> List[str]:
    """Normalise text for BM25 ('supervisor?' and 'supervisor' are the same token)."""
    return _TOKEN_RE.findall(text.lower())


@dataclass(frozen=True)
class _Snapshot:
    bm25: Optional[BM25Okapi]
    documents: Tuple[DocumentChunk, ...]
    tokens: Tuple[List[str], ...]
    version: Optional[str]


_EMPTY = _Snapshot(None, (), (), None)


def _build(documents: List[DocumentChunk], tokens: List[List[str]], version: Optional[str]) -> _Snapshot:
    settings = get_settings()
    bm25 = BM25Okapi(tokens, k1=settings.bm25_k1, b=settings.bm25_b) if tokens else None
    return _Snapshot(bm25, tuple(documents), tuple(tokens), version)


class BM25Index:
    """Shared BM25 index backed by an ``ObjectStore``."""

    def __init__(self, store: ObjectStore, refresh_interval: Optional[float] = None) -> None:
        self.store = store
        self.refresh_interval = (
            get_settings().bm25_refresh_interval_seconds if refresh_interval is None else refresh_interval
        )
        self._snapshot: _Snapshot = _EMPTY
        self._last_check = 0.0
        self._loaded = False
        self._reload_lock = threading.Lock()
        try:
            self._reload(force=True)
        except Exception as exc:
            logger.error("Initial BM25 load failed: %s", type(exc).__name__)

    # ------------------------------------------------------------- persistence
    def _remote_version(self) -> Optional[str]:
        stat = self.store.stat(INDEX_KEY)
        if stat:
            return f"v2:{stat.version}"
        legacy = self.store.stat(LEGACY_KEY)
        return f"legacy:{legacy.version}" if legacy else None

    def _read_remote(self) -> Tuple[List[DocumentChunk], List[List[str]], Optional[str]]:
        """Load the latest persisted state.  Raises on read/parse errors (callers
        must not overwrite the index after a failed read)."""
        version = self._remote_version()
        if version is None:
            return [], [], None
        key = INDEX_KEY if version.startswith("v2:") else LEGACY_KEY
        try:
            raw = self.store.get_bytes(key)
        except ObjectNotFoundError:
            return [], [], None
        if key == INDEX_KEY:
            raw = gzip.decompress(raw)
        data = json.loads(raw.decode("utf-8"))  # JSON only - never unpickle
        documents = [DocumentChunk(**d) for d in data.get("documents", [])]
        tokens = data.get("tokenized_corpus", [])
        if len(tokens) != len(documents):
            raise BM25IndexError("BM25 index is inconsistent (documents/tokens length differ)")
        return documents, tokens, version

    def _reload(self, force: bool = False) -> None:
        with self._reload_lock:
            now = time.monotonic()
            if not force and now - self._last_check < self.refresh_interval:
                return
            self._last_check = now
            version = self._remote_version()
            if self._loaded and version == self._snapshot.version:
                return
            documents, tokens, version = self._read_remote()
            self._snapshot = _build(documents, tokens, version)
            self._loaded = True
            logger.info("BM25 index loaded", extra={"chunks": len(documents), "version": version})

    def _current(self) -> _Snapshot:
        if not self._loaded or time.monotonic() - self._last_check >= self.refresh_interval:
            try:
                self._reload(force=not self._loaded)
            except Exception as exc:
                # Keep serving the previous snapshot rather than failing searches.
                logger.error("BM25 refresh failed, serving previous snapshot: %s", type(exc).__name__)
        return self._snapshot

    def _mutate(self, change: Callable[[List[DocumentChunk], List[List[str]]], bool]) -> None:
        """Read-modify-write under the distributed lock."""
        with distributed_lock("bm25"):
            documents, tokens, _ = self._read_remote()  # raises -> never overwrite blindly
            if not change(documents, tokens):
                return
            payload = {"format": 2, "documents": [d.model_dump() for d in documents], "tokenized_corpus": tokens}
            blob = gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"), compresslevel=5)
            self.store.put_bytes(INDEX_KEY, blob, content_type="application/gzip")
            with self._reload_lock:
                self._snapshot = _build(documents, tokens, self._remote_version())
                self._loaded = True
                self._last_check = time.monotonic()

    # ------------------------------------------------------------------ writes
    def add_documents(self, chunks: List[DocumentChunk]) -> None:
        """Add chunks.  Existing chunks of the same document(s) are replaced, so
        re-running an indexing job is idempotent."""
        if not chunks:
            return
        new_tokens = [tokenize(c.text) for c in chunks]
        replaced_ids = {c.document_id for c in chunks}

        def change(documents: List[DocumentChunk], tokens: List[List[str]]) -> bool:
            keep = [i for i, d in enumerate(documents) if d.document_id not in replaced_ids]
            kept_docs = [documents[i] for i in keep]
            kept_tokens = [tokens[i] for i in keep]
            documents[:] = kept_docs + list(chunks)
            tokens[:] = kept_tokens + new_tokens
            return True

        self._mutate(change)
        logger.info("Added chunks to BM25 index", extra={"count": len(chunks)})

    def delete_by_document(self, document_id: str) -> int:
        deleted = 0

        def change(documents: List[DocumentChunk], tokens: List[List[str]]) -> bool:
            nonlocal deleted
            keep = [i for i, d in enumerate(documents) if d.document_id != document_id]
            deleted = len(documents) - len(keep)
            if deleted == 0:
                return False
            documents[:] = [documents[i] for i in keep]
            tokens[:] = [tokens[i] for i in keep]
            return True

        self._mutate(change)
        if deleted:
            logger.info("Deleted chunks from BM25 index", extra={"count": deleted, "document_id": document_id})
        return deleted

    # ------------------------------------------------------------------ search
    def search(self, query: str, top_k: int = 50) -> List[DocumentChunk]:
        snap = self._current()
        if snap.bm25 is None or not snap.documents:
            return []
        scores = snap.bm25.get_scores(tokenize(query))
        results: List[DocumentChunk] = []
        for idx in np.argsort(scores)[::-1][:top_k]:
            if scores[idx] > 0:
                # copy: never mutate shared chunk objects across requests
                results.append(snap.documents[idx].model_copy(update={"score": float(scores[idx])}))
        return results

    # -------------------------------------------------------------- properties
    @property
    def chunk_count(self) -> int:
        return len(self._current().documents)

    def document_ids(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for d in self._current().documents:
            counts[d.document_id] = counts.get(d.document_id, 0) + 1
        return counts

    def healthcheck(self) -> None:
        self.store.healthcheck()


@singleton
def get_bm25_index() -> BM25Index:
    return BM25Index(get_index_store())
