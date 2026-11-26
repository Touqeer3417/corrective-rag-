"""Prometheus metrics for the whole application (API, RAG pipeline, jobs).

Everything is defined once at import time on the default registry.  The label
sets are intentionally small and bounded (route *templates*, provider/model
names, fixed stage names) to avoid cardinality explosions.
"""
import time
from contextlib import contextmanager
from typing import Dict, Iterator, Optional

from prometheus_client import REGISTRY, Counter, Gauge, Histogram

_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120)
_FAST_BUCKETS = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

# --------------------------------------------------------------------- HTTP
HTTP_REQUESTS = Counter(
    "crag_http_requests_total", "HTTP requests", ["method", "route", "status"]
)
HTTP_DURATION = Histogram(
    "crag_http_request_duration_seconds",
    "HTTP request latency (time to response headers for streams)",
    ["method", "route"],
    buckets=_LATENCY_BUCKETS,
)

# --------------------------------------------------------------------- Chat
CHAT_REQUESTS = Counter(
    "crag_chat_requests_total",
    "Chat requests by outcome",
    ["mode", "outcome"],  # outcome: ok|cached|insufficient_evidence|error|timeout|budget_exceeded
)
CHAT_DURATION = Histogram(
    "crag_chat_duration_seconds", "End-to-end chat latency", ["mode"], buckets=_LATENCY_BUCKETS
)
STAGE_DURATION = Histogram(
    "crag_pipeline_stage_duration_seconds",
    "Latency of each RAG pipeline stage",
    ["stage"],  # dense|sparse|retrieval|grading|query_transform|rerank|generation|generation_ttft
    buckets=_LATENCY_BUCKETS,
)
PIPELINE_ERRORS = Counter(
    "crag_pipeline_errors_total", "Errors in pipeline stages", ["stage", "error"]
)
CORRECTIVE_RETRIES = Counter(
    "crag_corrective_retries_total", "Corrective query transformations executed"
)

# ---------------------------------------------------------------------- LLM
LLM_REQUESTS = Counter(
    "crag_llm_requests_total", "LLM calls", ["provider", "model", "stage", "outcome"]
)
LLM_TOKENS = Counter(
    "crag_llm_tokens_total",
    "LLM tokens consumed",
    ["provider", "model", "stage", "kind"],  # kind: prompt|completion
)
LLM_COST = Counter(
    "crag_llm_cost_usd_total",
    "ESTIMATED LLM spend in USD (from the configured price table)",
    ["provider", "model", "stage"],
)
LLM_LATENCY = Histogram(
    "crag_llm_call_duration_seconds",
    "LLM call latency",
    ["provider", "model", "stage"],
    buckets=_LATENCY_BUCKETS,
)
EMBEDDING_REQUESTS = Counter(
    "crag_embedding_requests_total", "Embedding calls", ["provider", "outcome"]
)

# -------------------------------------------------------------------- Cache
CACHE_REQUESTS = Counter(
    "crag_cache_requests_total", "Cache lookups", ["layer", "result"]  # result: hit|miss
)

# ----------------------------------------------------------------- Security
RATE_LIMIT_REJECTIONS = Counter(
    "crag_rate_limit_rejections_total", "Requests rejected by the rate limiter", ["scope"]
)
RATE_LIMIT_BACKEND_ERRORS = Counter(
    "crag_rate_limit_backend_errors_total", "Redis failures inside the rate limiter (local fallback used)"
)
AUTH_EVENTS = Counter(
    "crag_auth_events_total",
    "Authentication events",
    ["event"],  # login_success|login_failure|token_invalid|token_revoked|forbidden|logout
)
PROMPT_INJECTION_FLAGS = Counter(
    "crag_prompt_injection_flags_total",
    "Retrieved chunks that matched prompt-injection heuristics",
    ["action"],  # flagged|dropped
)

# ---------------------------------------------------------------- Ingestion
INGESTION_JOBS = Counter(
    "crag_ingestion_jobs_total",
    "Indexing job outcomes",
    ["outcome"],  # succeeded|failed|retry|recovered|skipped
)
INGESTION_DURATION = Histogram(
    "crag_ingestion_duration_seconds",
    "Wall time of one indexing attempt",
    buckets=(1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1800),
)
DOCUMENTS_BY_STATUS = Gauge(
    "crag_documents", "Documents by status (refreshed on scrape)", ["status"]
)
QUEUE_DEPTH = Gauge("crag_ingestion_queue_depth", "Jobs waiting in the indexing queue")
QUEUE_WORKERS = Gauge("crag_ingestion_workers", "Live indexing workers")


@contextmanager
def observe(histogram: Histogram, **labels: str) -> Iterator[None]:
    """Time a block into a histogram."""
    start = time.perf_counter()
    try:
        yield
    finally:
        (histogram.labels(**labels) if labels else histogram).observe(time.perf_counter() - start)


def sample_value(name: str, labels: Optional[Dict[str, str]] = None) -> float:
    """Read a current sample (used by the JSON stats endpoint and tests)."""
    value = REGISTRY.get_sample_value(name, labels or {})
    return float(value) if value is not None else 0.0


def cache_hit_rates() -> Dict[str, Optional[float]]:
    """Hit rate per cache layer since process start (None when no traffic)."""
    rates: Dict[str, Optional[float]] = {}
    for layer in ("embedding", "retrieval", "grade", "answer"):
        hits = sample_value("crag_cache_requests_total", {"layer": layer, "result": "hit"})
        misses = sample_value("crag_cache_requests_total", {"layer": layer, "result": "miss"})
        total = hits + misses
        rates[layer] = round(hits / total, 4) if total else None
    return rates
