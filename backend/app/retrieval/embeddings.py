"""Embedding model: OpenAI, local sentence-transformers, or a deterministic hashing embedder.

* ``openai``        - OpenAI embeddings API (explicit timeout + bounded retries).
* ``local`` / ``huggingface`` - ``sentence-transformers`` (needs ``requirements/ml.lock``).
* ``hashing``       - dependency-free, deterministic feature-hashing embedder.  It
  is used by the test-suite and by the offline RAG evaluation so those can run in
  CI without network access or model downloads.  It is rejected in production.
"""
import hashlib
import math
import re
from typing import List, Optional

from app.config import get_settings
from app.core.cache import _make_key, get_embedding_cache
from app.core.logging import get_logger
from app.core.metrics import EMBEDDING_REQUESTS
from app.core.singleton import singleton

logger = get_logger("retrieval.embeddings")

_TOKEN_RE = re.compile(r"\b[a-zA-Z0-9]+\b")
OPENAI_BATCH_SIZE = 64


class HashingEmbedder:
    """Signed feature hashing of unigrams + bigrams, sub-linear tf, L2-normalised."""

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> List[float]:
        tokens = _TOKEN_RE.findall(text.lower())
        features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
        counts: dict = {}
        for feature in features:
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            index = value % self.dimensions
            sign = 1.0 if (value >> 63) & 1 else -1.0
            counts[(index, sign)] = counts.get((index, sign), 0) + 1
        vector = [0.0] * self.dimensions
        for (index, sign), count in counts.items():
            vector[index] += sign * (1.0 + math.log(count))
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

    def encode(self, texts: List[str]) -> List[List[float]]:
        return [self._vector(t) for t in texts]


class EmbeddingModel:
    """Wrapper for embeddings with caching of query vectors."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.provider = self.settings.embedding_provider
        self._client = None
        self._local_model = None
        self._hashing: Optional[HashingEmbedder] = None
        self._cache = get_embedding_cache()
        self.batch_size = self.settings.embedding_batch_size

        if self.provider == "openai":
            self._init_openai()
        elif self.provider == "hashing":
            self._init_hashing()
        else:
            self._init_local()

    # ----------------------------------------------------------- initialisers
    def _init_openai(self) -> None:
        from openai import OpenAI

        if not self.settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when EMBEDDING_PROVIDER=openai.")
        self._client = OpenAI(
            api_key=self.settings.openai_api_key,
            timeout=self.settings.embedding_timeout_seconds,
            max_retries=self.settings.llm_max_retries,
        )
        self.model_name = self.settings.openai_embedding_model
        self._dimensions = self.settings.embedding_dimensions
        logger.info("OpenAI embedding client ready", extra={"model": self.model_name, "dimensions": self._dimensions})

    def _init_hashing(self) -> None:
        self._hashing = HashingEmbedder(self.settings.hashing_embedding_dimensions)
        self.model_name = f"hashing-{self._hashing.dimensions}"
        self._dimensions = self._hashing.dimensions

    def _init_local(self) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ImportError(
                "sentence-transformers is required for EMBEDDING_PROVIDER=local. "
                "Install requirements/ml.lock or switch to EMBEDDING_PROVIDER=openai."
            ) from exc
        logger.info("Loading local embedding model", extra={"model": self.settings.embedding_model})
        self._local_model = SentenceTransformer(self.settings.embedding_model, device=self.settings.embedding_device)
        self.model_name = self.settings.embedding_model
        self._dimensions = self._local_model.get_sentence_embedding_dimension()
        logger.info("Local embedding model loaded", extra={"dimensions": self._dimensions})

    @property
    def dimensions(self) -> int:
        return self._dimensions

    # ----------------------------------------------------------------- encode
    def encode(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        """Encode texts.  The output is index-aligned with the input: blank texts
        get a zero vector (the old code silently *dropped* them, shifting every
        following embedding onto the wrong chunk)."""
        if not texts:
            return []
        indexed = [(i, t.strip()) for i, t in enumerate(texts) if t and t.strip()]
        result: List[List[float]] = [[0.0] * self._dimensions for _ in texts]
        if not indexed:
            return result
        payload = [t for _, t in indexed]
        if self.provider == "openai":
            vectors = self._encode_openai(payload)
        elif self.provider == "hashing":
            vectors = self._hashing.encode(payload)  # type: ignore[union-attr]
        else:
            vectors = self._encode_local(payload, batch_size)
        for (i, _), vec in zip(indexed, vectors):
            result[i] = vec
        return result

    def _encode_openai(self, texts: List[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for start in range(0, len(texts), OPENAI_BATCH_SIZE):
            batch = texts[start:start + OPENAI_BATCH_SIZE]
            try:
                response = self._client.embeddings.create(model=self.model_name, input=batch, encoding_format="float")
            except Exception as exc:
                EMBEDDING_REQUESTS.labels(provider="openai", outcome="error").inc()
                logger.error("OpenAI embedding error (chunks %d-%d): %s", start + 1, start + len(batch), type(exc).__name__)
                raise
            EMBEDDING_REQUESTS.labels(provider="openai", outcome="ok").inc()
            out.extend(item.embedding for item in response.data)
        return out

    def _encode_local(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        embeddings = self._local_model.encode(
            texts,
            batch_size=batch_size or self.batch_size,
            show_progress_bar=False,
            convert_to_numpy=True,
            normalize_embeddings=True,
        )
        EMBEDDING_REQUESTS.labels(provider=self.provider, outcome="ok").inc()
        return embeddings.tolist()

    # ------------------------------------------------------------ query encode
    def encode_query(self, text: str) -> List[float]:
        """Encode one query (cached)."""
        if not self.settings.cache_enabled:
            return self._encode_query_raw(text)
        key = _make_key("encode_query", text.strip().lower(), self.provider, self.model_name)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        result = self._encode_query_raw(text)
        self._cache.set(key, result)
        return result

    def _encode_query_raw(self, text: str) -> List[float]:
        if self.provider in ("openai", "hashing"):
            return self.encode([text])[0]
        # BGE-style local models benefit from an instruction prefix for queries.
        return self.encode([f"Represent this sentence for searching relevant passages: {text}"])[0]


@singleton
def get_embedding_model() -> EmbeddingModel:
    return EmbeddingModel()
