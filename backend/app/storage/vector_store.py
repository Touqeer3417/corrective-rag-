"""Qdrant vector store (server / cloud in production, embedded only for dev).

Data-safety guarantees (these replace behaviour of the previous version):

* An embedding-dimension mismatch raises ``VectorDimensionMismatchError``.  The
  old code silently *deleted the whole collection* (every indexed document).
* Point ids are deterministic (``uuid5(chunk_id)``), so re-running an indexing
  job overwrites instead of duplicating vectors.
* ``delete_by_document`` raises on failure instead of returning 0, so a document
  is never reported deleted while its vectors remain searchable.
* In production there is no silent fallback to an embedded local store.
"""
import uuid
from pathlib import Path
from typing import List, Optional

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from app.config import get_settings
from app.core.exceptions import VectorDimensionMismatchError, VectorStoreError
from app.core.logging import get_logger
from app.core.metrics import PIPELINE_ERRORS
from app.core.singleton import singleton
from app.core.tracing import get_trace
from app.schemas.document import DocumentChunk

logger = get_logger("storage.vector")

QDRANT_BATCH_SIZE = 64
QDRANT_TIMEOUT_SECONDS = 60
_POINT_NAMESPACE = uuid.UUID("6f1f6a52-5d0e-4c43-9a5f-2c1b8f3a7e10")


def point_id(chunk_id: str) -> str:
    """Deterministic Qdrant point id for a chunk id (idempotent upserts)."""
    return str(uuid.uuid5(_POINT_NAMESPACE, chunk_id))


class VectorStore:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.collection_name = self.settings.qdrant_collection
        self._dimension: Optional[int] = None
        self._embedded = False
        self.client = self._connect()
        self._init_collection()

    # ------------------------------------------------------------ connection
    def _connect(self) -> QdrantClient:
        s = self.settings
        if s.qdrant_url == ":memory:":
            logger.info("Qdrant in-memory mode (tests / evaluation)")
            self._embedded = True
            return QdrantClient(":memory:")
        try:
            if s.qdrant_url:
                client = QdrantClient(url=s.qdrant_url, api_key=s.qdrant_api_key or None, timeout=QDRANT_TIMEOUT_SECONDS)
                target = s.qdrant_url
            else:
                client = QdrantClient(
                    host=s.qdrant_host, port=s.qdrant_port, api_key=s.qdrant_api_key or None, timeout=QDRANT_TIMEOUT_SECONDS
                )
                target = f"{s.qdrant_host}:{s.qdrant_port}"
            client.get_collections()  # connectivity test
            logger.info("Qdrant connected", extra={"target": target})
            return client
        except Exception as exc:
            if s.qdrant_url or not s.vector_local_fallback_allowed:
                # A configured cloud URL, or any production deployment, must never
                # degrade to an ephemeral/embedded store.
                logger.error("Qdrant connection failed: %s", type(exc).__name__)
                raise VectorStoreError(f"Could not connect to Qdrant: {type(exc).__name__}") from exc
            logger.warning("Qdrant server unavailable, using embedded local store (development only): %s", type(exc).__name__)
            local_path = Path(s.bm25_index_path).parent / "qdrant_local"
            local_path.mkdir(parents=True, exist_ok=True)
            self._embedded = True
            return QdrantClient(path=str(local_path))

    def healthcheck(self) -> None:
        self.client.get_collections()

    # ------------------------------------------------------------ collection
    def _collection_exists(self) -> bool:
        return bool(self.client.collection_exists(self.collection_name))

    def _read_dimension(self) -> Optional[int]:
        info = self.client.get_collection(self.collection_name)
        vectors = info.config.params.vectors
        return vectors.size if hasattr(vectors, "size") else None

    def _init_collection(self) -> None:
        try:
            if not self._collection_exists():
                logger.info("Collection will be created on first upload", extra={"collection": self.collection_name})
                return
            self._dimension = self._read_dimension()
            self._ensure_payload_index()
        except Exception as exc:
            logger.warning("Collection initialisation check failed: %s", type(exc).__name__)

    def _ensure_payload_index(self) -> None:
        """Index ``document_id`` so per-document filters/deletes do not scan."""
        if self._embedded:  # payload indexes only exist on a Qdrant server
            return
        try:
            self.client.create_payload_index(
                self.collection_name, field_name="document_id", field_schema=PayloadSchemaType.KEYWORD
            )
        except Exception as exc:  # already exists / unsupported in local mode
            logger.debug("payload index not created: %s", type(exc).__name__)

    def _create_collection(self, dimension: int) -> None:
        self.client.create_collection(
            collection_name=self.collection_name,
            vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
        )
        self._dimension = dimension
        self._ensure_payload_index()
        logger.info("Collection created", extra={"collection": self.collection_name, "dimension": dimension})

    # ---------------------------------------------------------------- upsert
    def upsert_chunks(self, chunks: List[DocumentChunk], embeddings: List[List[float]]) -> None:
        if not chunks or not embeddings:
            logger.warning("upsert_chunks called with nothing to index")
            return
        if len(chunks) != len(embeddings):
            raise ValueError(f"Chunk/embedding count mismatch: chunks={len(chunks)}, embeddings={len(embeddings)}")
        dimension = len(embeddings[0])
        if dimension <= 0:
            raise ValueError("Embedding dimension cannot be zero")

        if not self._collection_exists():
            self._create_collection(dimension)
        elif self._dimension is None:
            self._dimension = self._read_dimension()

        if self._dimension is not None and dimension != self._dimension:
            raise VectorDimensionMismatchError(
                f"Embedding dimension {dimension} does not match collection "
                f"'{self.collection_name}' ({self._dimension}). Refusing to modify the collection; "
                "re-index into a new collection (QDRANT_COLLECTION) after changing the embedding model."
            )

        total = len(chunks)
        for start in range(0, total, QDRANT_BATCH_SIZE):
            batch = list(zip(chunks[start:start + QDRANT_BATCH_SIZE], embeddings[start:start + QDRANT_BATCH_SIZE]))
            points: List[PointStruct] = []
            for chunk, embedding in batch:
                if len(embedding) != dimension:
                    raise ValueError(f"Wrong embedding dimension for chunk {chunk.chunk_id}")
                points.append(
                    PointStruct(
                        id=point_id(chunk.chunk_id),
                        vector=embedding,
                        payload={
                            "chunk_id": chunk.chunk_id,
                            "document_id": chunk.document_id,
                            "document_name": chunk.document_name,
                            "file_type": chunk.file_type,
                            "page_number": chunk.page_number,
                            "section": chunk.section,
                            "text": chunk.text,
                            "metadata": chunk.metadata,
                        },
                    )
                )
            self.client.upsert(collection_name=self.collection_name, points=points, wait=True)
        logger.info("Upserted vectors", extra={"count": total})

    # ---------------------------------------------------------------- search
    def search(
        self,
        query_embedding: List[float],
        top_k: int = 50,
        document_ids: Optional[List[str]] = None,
    ) -> List[DocumentChunk]:
        """Dense search.  Failures degrade to "no dense results" (hybrid search
        then relies on BM25) but are counted and flagged in the request trace."""
        try:
            if not self._collection_exists():
                return []
            query_filter = None
            if document_ids:
                query_filter = Filter(
                    should=[FieldCondition(key="document_id", match=MatchValue(value=d)) for d in document_ids]
                )
            response = self.client.query_points(
                collection_name=self.collection_name,
                query=query_embedding,
                limit=top_k,
                query_filter=query_filter,
                with_payload=True,
            )
            chunks: List[DocumentChunk] = []
            for point in response.points:
                payload = point.payload or {}
                chunks.append(
                    DocumentChunk(
                        chunk_id=payload.get("chunk_id", str(point.id)),
                        document_id=payload.get("document_id", ""),
                        document_name=payload.get("document_name", ""),
                        file_type=payload.get("file_type", ""),
                        page_number=payload.get("page_number"),
                        section=payload.get("section"),
                        text=payload.get("text", ""),
                        metadata=payload.get("metadata", {}) or {},
                        score=float(point.score) if point.score is not None else 0.0,
                    )
                )
            return chunks
        except Exception as exc:
            logger.error("Qdrant search failed: %s", type(exc).__name__, exc_info=True)
            PIPELINE_ERRORS.labels(stage="dense_retrieval", error=type(exc).__name__).inc()
            get_trace().note_degraded("dense_retrieval")
            return []

    # ---------------------------------------------------------------- delete
    def delete_by_document(self, document_id: str) -> int:
        """Delete every vector of one document.  Raises ``VectorStoreError`` on failure."""
        try:
            if not self._collection_exists():
                return 0
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=FilterSelector(
                    filter=Filter(must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))])
                ),
                wait=True,
            )
            return 1
        except Exception as exc:
            logger.error("Qdrant document deletion failed: %s", type(exc).__name__, exc_info=True)
            raise VectorStoreError(f"Failed to delete vectors: {type(exc).__name__}") from exc

    def clear(self) -> None:
        """Delete the complete collection (maintenance/tests only; not exposed via the API)."""
        if self._collection_exists():
            self.client.delete_collection(collection_name=self.collection_name)
        self._dimension = None

    # ------------------------------------------------------------ properties
    @property
    def dimension(self) -> Optional[int]:
        return self._dimension

    @property
    def count(self) -> int:
        try:
            if not self._collection_exists():
                return 0
            return self.client.count(collection_name=self.collection_name, exact=True).count
        except Exception as exc:
            logger.warning("Qdrant count failed: %s", type(exc).__name__)
            return 0

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:  # pragma: no cover
            pass


@singleton
def get_vector_store() -> VectorStore:
    return VectorStore()
