"""Hybrid retrieval: dense + sparse fusion using Reciprocal Rank Fusion (RRF) + caching + parallel search."""
import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

from app.config import get_settings
from app.core.cache import _make_key, get_retrieval_cache
from app.core.logging import get_logger
from app.core.metrics import PIPELINE_ERRORS
from app.core.singleton import singleton
from app.core.tracing import get_trace, stage_timer
from app.retrieval.dense import get_dense_retriever
from app.retrieval.sparse import get_bm25_index
from app.schemas.document import DocumentChunk

logger = get_logger("retrieval.hybrid")

# One shared pool (the original created a new ThreadPoolExecutor per search).
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="hybrid-search")


def reciprocal_rank_fusion(
    dense_results: List[DocumentChunk],
    sparse_results: List[DocumentChunk],
    k: int = 60,
    top_k: int = 50,
) -> List[DocumentChunk]:
    """Fuse dense and sparse results using Reciprocal Rank Fusion."""
    dense_scores: Dict[str, float] = {}
    sparse_scores: Dict[str, float] = {}
    all_chunks: Dict[str, DocumentChunk] = {}

    for rank, chunk in enumerate(dense_results, start=1):
        dense_scores[chunk.chunk_id] = 1.0 / (k + rank)
        all_chunks[chunk.chunk_id] = chunk

    for rank, chunk in enumerate(sparse_results, start=1):
        sparse_scores[chunk.chunk_id] = 1.0 / (k + rank)
        all_chunks.setdefault(chunk.chunk_id, chunk)

    fused_scores = {cid: dense_scores.get(cid, 0.0) + sparse_scores.get(cid, 0.0) for cid in all_chunks}
    sorted_ids = sorted(fused_scores, key=lambda x: fused_scores[x], reverse=True)

    results = []
    for cid in sorted_ids[:top_k]:
        chunk = all_chunks[cid]
        chunk.score = fused_scores[cid]
        results.append(chunk)
    return results


def _in_context(fn, *args, **kwargs):
    """Submit-able callable that runs ``fn`` inside a copy of the current context
    (so request id / pipeline trace are visible in pool threads)."""
    ctx = contextvars.copy_context()
    return lambda: ctx.run(fn, *args, **kwargs)


class HybridRetriever:
    """Hybrid retriever combining dense and sparse search with caching and parallel search."""

    def __init__(self) -> None:
        self.dense = get_dense_retriever()
        self.sparse = get_bm25_index()
        self._cache = get_retrieval_cache()

    def search(
        self,
        query: str,
        top_k: int = 50,
        document_ids: Optional[List[str]] = None,
    ) -> List[DocumentChunk]:
        """Perform hybrid search with RRF fusion and caching."""
        settings = get_settings()
        with stage_timer("retrieval"):
            if not settings.cache_enabled:
                return self._search_raw(query, top_k, document_ids)

            cache_key = _make_key(
                "hybrid_search",
                query.strip().lower(),
                top_k,
                tuple(sorted(document_ids)) if document_ids else None,
            )
            cached = self._cache.get(cache_key)
            if cached is not None:
                return [DocumentChunk(**doc) for doc in cached]

            results = self._search_raw(query, top_k, document_ids)
            # Do not cache an empty/degraded result: it may only reflect a transient outage.
            if results and not get_trace().degraded:
                self._cache.set(cache_key, [doc.model_dump() for doc in results])
            return results

    def _sparse_search(self, query: str, top_k: int) -> List[DocumentChunk]:
        with stage_timer("sparse"):
            try:
                return self.sparse.search(query, top_k=top_k)
            except Exception as exc:
                logger.error("BM25 search failed: %s", type(exc).__name__, exc_info=True)
                PIPELINE_ERRORS.labels(stage="sparse_retrieval", error=type(exc).__name__).inc()
                get_trace().note_degraded("sparse_retrieval")
                return []

    def _search_raw(self, query: str, top_k: int, document_ids: Optional[List[str]]) -> List[DocumentChunk]:
        """Raw search without cache - dense and sparse in parallel."""
        settings = get_settings()
        if settings.hybrid_parallel:
            dense_future = _POOL.submit(_in_context(self.dense.search, query, top_k=top_k, document_ids=document_ids))
            sparse_future = _POOL.submit(_in_context(self._sparse_search, query, top_k))
            dense_results = dense_future.result()
            sparse_results = sparse_future.result()
        else:
            dense_results = self.dense.search(query, top_k=top_k, document_ids=document_ids)
            sparse_results = self._sparse_search(query, top_k)

        if document_ids:
            sparse_results = [r for r in sparse_results if r.document_id in document_ids]

        fused = reciprocal_rank_fusion(
            dense_results=dense_results,
            sparse_results=sparse_results,
            k=settings.rrf_k,
            top_k=top_k,
        )
        logger.info("Hybrid fusion returned %d results", len(fused))
        return fused


@singleton
def get_hybrid_retriever() -> HybridRetriever:
    return HybridRetriever()
