"""Application configuration (Pydantic Settings).

Design notes
------------
* Every pre-existing environment variable keeps its name and default so existing
  ``.env`` files keep working.
* ``APP_ENV`` separates ``development`` / ``test`` / ``production``.  In
  production the settings are *validated* (see ``Settings.production_problems``)
  and the process refuses to start with an insecure or inconsistent
  configuration instead of silently running with unsafe defaults.
* Secrets can come from environment variables, from the ``.env`` file (dev only)
  or from a secrets directory (Docker / Kubernetes secrets, one file per
  secret, e.g. ``/run/secrets/openai_api_key``).  See ``SECRETS_DIR``.
"""
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, List, Literal, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# ---------------------------------------------------------------------------
# Robust path resolution
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

# Set CRAG_ENV_FILE="" (empty) to disable .env loading completely.  The test
# suite does this so a developer's real API keys can never leak into tests.
_env_file_override = os.getenv("CRAG_ENV_FILE")
_ENV_FILE_PATH: Optional[str] = (
    None if _env_file_override == "" else (_env_file_override or str(ENV_FILE))
)


def _secrets_dir() -> Optional[str]:
    """Return the secrets directory if it exists (avoids pydantic's warning)."""
    candidate = os.getenv("SECRETS_DIR", "/run/secrets")
    return candidate if candidate and Path(candidate).is_dir() else None


_RATE_RE = re.compile(r"^\d+/(second|minute|hour|day)$")

_WEAK_SECRETS = {
    "",
    "change-me",
    "changeme",
    "secret",
    "password",
    "dev",
    "development",
}

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE_PATH,
        env_file_encoding="utf-8",
        secrets_dir=_secrets_dir(),
        extra="ignore",
        populate_by_name=True,
    )

    # ------------------------------------------------------------------ App
    app_env: Literal["development", "test", "production"] = Field(
        default="development", alias="APP_ENV"
    )
    app_name: str = Field(default="CRAG-Company-Search", alias="APP_NAME")
    app_version: str = Field(default="1.0.0", alias="APP_VERSION")
    debug: bool = Field(default=False, alias="DEBUG")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    api_prefix: str = Field(default="/api/v1", alias="API_PREFIX")
    secret_key: str = Field(default="change-me", alias="SECRET_KEY")
    enable_api_docs: bool = Field(default=True, alias="ENABLE_API_DOCS")
    auto_migrate: Optional[bool] = Field(default=None, alias="AUTO_MIGRATE")

    # ----------------------------------------------------------------- CORS
    # NoDecode: accept comma-separated strings ("a,b") instead of requiring JSON.
    cors_origins: Annotated[list, NoDecode] = Field(
        default=["http://localhost:5173"], alias="CORS_ORIGINS"
    )
    allowed_hosts: Annotated[list, NoDecode] = Field(
        default=["*"], alias="ALLOWED_HOSTS"
    )

    @field_validator("cors_origins", "allowed_hosts", mode="before")
    @classmethod
    def _parse_csv_list(cls, v):
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    @field_validator("cors_origins")
    @classmethod
    def _normalise_origins(cls, v: list) -> list:
        # Origins never carry a trailing slash; browsers send them without one.
        return [str(o).rstrip("/") for o in v]

    # ------------------------------------------------- Auth / sessions (JWT)
    auth_enabled: bool = Field(default=True, alias="AUTH_ENABLED")
    # Production refuses AUTH_ENABLED=false unless this is also set: a deliberate choice to run a public,
    # login-free instance where every visitor acts as an admin (upload, delete, chat).
    allow_anonymous_in_production: bool = Field(default=False, alias="ALLOW_ANONYMOUS_IN_PRODUCTION")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_ttl_minutes: int = Field(default=60, alias="ACCESS_TOKEN_TTL_MINUTES", ge=1)
    session_max_hours: int = Field(default=12, alias="SESSION_MAX_HOURS", ge=1)
    password_min_length: int = Field(default=12, alias="PASSWORD_MIN_LENGTH", ge=8)
    bootstrap_admin_username: Optional[str] = Field(default=None, alias="BOOTSTRAP_ADMIN_USERNAME")
    bootstrap_admin_password: Optional[str] = Field(default=None, alias="BOOTSTRAP_ADMIN_PASSWORD")
    metrics_enabled: bool = Field(default=True, alias="METRICS_ENABLED")
    metrics_token: Optional[str] = Field(default=None, alias="METRICS_TOKEN")

    # --------------------------------------------------------- Rate limiting
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")
    rate_limit_chat: str = Field(default="20/minute", alias="RATE_LIMIT_CHAT")
    rate_limit_upload: str = Field(default="10/minute", alias="RATE_LIMIT_UPLOAD")
    rate_limit_delete: str = Field(default="30/minute", alias="RATE_LIMIT_DELETE")
    rate_limit_login_ip: str = Field(default="20/minute", alias="RATE_LIMIT_LOGIN_IP")
    rate_limit_login_user: str = Field(default="5/minute", alias="RATE_LIMIT_LOGIN_USER")
    rate_limit_default: str = Field(default="120/minute", alias="RATE_LIMIT_DEFAULT")

    @field_validator(
        "rate_limit_chat",
        "rate_limit_upload",
        "rate_limit_delete",
        "rate_limit_login_ip",
        "rate_limit_login_user",
        "rate_limit_default",
    )
    @classmethod
    def _validate_rate(cls, v: str) -> str:
        v = v.strip().lower()
        if not _RATE_RE.match(v):
            raise ValueError(
                f"rate limit must look like '20/minute' (second|minute|hour|day), got '{v}'"
            )
        return v

    # ------------------------------------------------ LLM Provider (openai / groq / local)
    llm_provider: str = Field(default="openai", alias="LLM_PROVIDER")
    llm_model: str = Field(default="gpt-4o-mini", alias="LLM_MODEL")
    llm_temperature: float = Field(default=0.5, alias="LLM_TEMPERATURE")
    llm_max_tokens: int = Field(default=2048, alias="LLM_MAX_TOKENS")
    llm_timeout_seconds: float = Field(default=60.0, alias="LLM_TIMEOUT_SECONDS", gt=0)
    llm_max_retries: int = Field(default=2, alias="LLM_MAX_RETRIES", ge=0)
    # Local HF models may execute code shipped inside the model repository.
    # Off by default; only enable for a repository you fully trust.
    local_llm_trust_remote_code: bool = Field(default=False, alias="LOCAL_LLM_TRUST_REMOTE_CODE")

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, v: str) -> str:
        allowed = {"openai", "groq", "local"}
        if v.lower() not in allowed:
            raise ValueError(f"llm_provider must be one of {allowed}, got '{v}'")
        return v.lower()

    # OpenAI (shared key for embeddings + LLM)
    openai_api_key: Optional[str] = Field(default=None, alias="OPENAI_API_KEY")
    openai_llm_model: str = Field(default="gpt-4o-mini", alias="OPENAI_LLM_MODEL")

    # Groq
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    groq_model: str = Field(default="llama-3.1-70b-versatile", alias="GROQ_MODEL")

    # Local LLM (fallback)
    local_llm_model: str = Field(
        default="microsoft/Phi-3-mini-4k-instruct", alias="LOCAL_LLM_MODEL"
    )

    # Optional price overrides (USD per 1M tokens) for cost *estimates*.
    llm_price_input_per_mtok: Optional[float] = Field(default=None, alias="LLM_PRICE_INPUT_PER_MTOK", ge=0)
    llm_price_output_per_mtok: Optional[float] = Field(default=None, alias="LLM_PRICE_OUTPUT_PER_MTOK", ge=0)

    # ----------------------------------------- Per-request token / cost limits
    chat_timeout_seconds: float = Field(default=90.0, alias="CHAT_TIMEOUT_SECONDS", gt=0)
    request_max_llm_calls: int = Field(default=6, alias="REQUEST_MAX_LLM_CALLS", ge=1)
    request_max_tokens: int = Field(default=12000, alias="REQUEST_MAX_TOKENS", ge=0)  # 0 = unlimited
    request_max_cost_usd: float = Field(default=0.05, alias="REQUEST_MAX_COST_USD", ge=0)  # 0 = unlimited
    user_daily_token_limit: int = Field(default=0, alias="USER_DAILY_TOKEN_LIMIT", ge=0)  # 0 = unlimited
    context_max_docs: int = Field(default=8, alias="CONTEXT_MAX_DOCS", ge=1)
    context_chars_per_doc: int = Field(default=800, alias="CONTEXT_CHARS_PER_DOC", ge=100)
    context_max_chars_total: int = Field(default=8000, alias="CONTEXT_MAX_CHARS_TOTAL", ge=500)
    max_citations: int = Field(default=3, alias="MAX_CITATIONS", ge=0)

    # --------------------------------------------------------- Prompt safety
    prompt_injection_action: Literal["flag", "drop", "off"] = Field(
        default="flag", alias="PROMPT_INJECTION_ACTION"
    )

    # ------------------------------------------------------------ Embeddings
    embedding_provider: str = Field(default="openai", alias="EMBEDDING_PROVIDER")
    openai_embedding_model: str = Field(
        default="text-embedding-3-small", alias="OPENAI_EMBEDDING_MODEL"
    )
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5", alias="EMBEDDING_MODEL")
    embedding_device: str = Field(default="cpu", alias="EMBEDDING_DEVICE")
    embedding_batch_size: int = Field(default=32, alias="EMBEDDING_BATCH_SIZE")
    embedding_timeout_seconds: float = Field(default=30.0, alias="EMBEDDING_TIMEOUT_SECONDS", gt=0)
    hashing_embedding_dimensions: int = Field(default=384, alias="HASHING_EMBEDDING_DIMENSIONS", ge=16)

    @field_validator("embedding_provider")
    @classmethod
    def validate_embedding_provider(cls, v: str) -> str:
        # "hashing" is a deterministic, dependency-free embedder used by tests
        # and the offline RAG evaluation. It is rejected in production.
        allowed = {"openai", "local", "huggingface", "hashing"}
        if v.lower() not in allowed:
            raise ValueError(f"embedding_provider must be one of {allowed}, got '{v}'")
        return v.lower()

    # -------------------------------------------------------------- Reranker
    reranker_enabled: bool = Field(default=True, alias="RERANKER_ENABLED")
    reranker_model: str = Field(default="BAAI/bge-reranker-base", alias="RERANKER_MODEL")
    reranker_device: str = Field(default="cpu", alias="RERANKER_DEVICE")
    reranker_batch_size: int = Field(default=16, alias="RERANKER_BATCH_SIZE")
    reranker_skip_threshold: float = Field(default=0.75, alias="RERANKER_SKIP_THRESHOLD")

    # ---------------------------------------------------------------- Qdrant
    qdrant_url: Optional[str] = Field(default=None, alias="QDRANT_URL")
    qdrant_host: str = Field(default="localhost", alias="QDRANT_HOST")
    qdrant_port: int = Field(default=6333, alias="QDRANT_PORT")
    qdrant_collection: str = Field(default="company_documents", alias="QDRANT_COLLECTION")
    qdrant_api_key: Optional[str] = Field(default=None, alias="QDRANT_API_KEY")
    # Embedded (file-based) Qdrant is a single-process dev convenience only.
    qdrant_allow_local_fallback: Optional[bool] = Field(default=None, alias="QDRANT_ALLOW_LOCAL_FALLBACK")

    # ------------------------------------------------------------------ BM25
    bm25_index_path: str = Field(default="./data/bm25", alias="BM25_INDEX_PATH")
    bm25_k1: float = Field(default=1.5, alias="BM25_K1")
    bm25_b: float = Field(default=0.75, alias="BM25_B")
    bm25_refresh_interval_seconds: float = Field(default=2.0, alias="BM25_REFRESH_INTERVAL_SECONDS", ge=0)

    # ---------------------------------------------------- Storage (files/DB)
    upload_dir: str = Field(default="./data/uploads", alias="UPLOAD_DIR")
    database_url: str = Field(default="sqlite:///./data/sqlite/crag.db", alias="DATABASE_URL")
    db_pool_size: int = Field(default=10, alias="DB_POOL_SIZE", ge=1)
    db_max_overflow: int = Field(default=10, alias="DB_MAX_OVERFLOW", ge=0)
    max_file_size_mb: int = Field(default=50, alias="MAX_FILE_SIZE_MB", ge=1)
    max_batch_size_mb: int = Field(default=200, alias="MAX_BATCH_SIZE_MB", ge=1)
    max_batch_files: int = Field(default=20, alias="MAX_BATCH_FILES", ge=1)
    max_pdf_pages: int = Field(default=1000, alias="MAX_PDF_PAGES", ge=1)
    max_docx_uncompressed_mb: int = Field(default=200, alias="MAX_DOCX_UNCOMPRESSED_MB", ge=1)
    upload_tmp_dir: Optional[str] = Field(default=None, alias="UPLOAD_TMP_DIR")

    storage_backend: Literal["local", "s3"] = Field(default="local", alias="STORAGE_BACKEND")
    allow_local_storage_in_production: bool = Field(default=False, alias="ALLOW_LOCAL_STORAGE_IN_PRODUCTION")
    s3_bucket: Optional[str] = Field(default=None, alias="S3_BUCKET")
    s3_endpoint_url: Optional[str] = Field(default=None, alias="S3_ENDPOINT_URL")
    s3_region: Optional[str] = Field(default=None, alias="S3_REGION")
    s3_access_key_id: Optional[str] = Field(default=None, alias="S3_ACCESS_KEY_ID")
    s3_secret_access_key: Optional[str] = Field(default=None, alias="S3_SECRET_ACCESS_KEY")
    s3_prefix: str = Field(default="crag", alias="S3_PREFIX")
    s3_addressing_style: Literal["auto", "path", "virtual"] = Field(default="auto", alias="S3_ADDRESSING_STYLE")
    s3_server_side_encryption: Optional[str] = Field(default=None, alias="S3_SERVER_SIDE_ENCRYPTION")

    # ------------------------------------------------------------------- RAG
    max_retries: int = Field(default=1, alias="MAX_RETRIES")
    top_k_hybrid: int = Field(default=50, alias="TOP_K_HYBRID")
    top_k_rerank: int = Field(default=10, alias="TOP_K_RERANK")
    rrf_k: int = Field(default=60, alias="RRF_K")
    relevance_threshold_high: float = Field(default=0.7, alias="RELEVANCE_THRESHOLD_HIGH")
    relevance_threshold_low: float = Field(default=0.45, alias="RELEVANCE_THRESHOLD_LOW")
    chunk_size: int = Field(default=350, alias="CHUNK_SIZE")
    chunk_overlap: int = Field(default=100, alias="CHUNK_OVERLAP")

    # ----------------------------------------------------- Speed optimisation
    hybrid_parallel: bool = Field(default=True, alias="HYBRID_PARALLEL")
    grade_max_docs_per_batch: int = Field(default=8, alias="GRADE_MAX_DOCS_PER_BATCH")
    grade_max_chars_per_doc: int = Field(default=400, alias="GRADE_MAX_CHARS_PER_DOC")
    grade_embedding_pre_filter: bool = Field(default=True, alias="GRADE_EMBEDDING_PRE_FILTER")
    grade_embedding_threshold: float = Field(default=0.20, alias="GRADE_EMBEDDING_THRESHOLD")
    grade_fast_path_enabled: bool = Field(default=True, alias="GRADE_FAST_PATH_ENABLED")
    grade_fast_path_threshold: float = Field(default=0.90, alias="GRADE_FAST_PATH_THRESHOLD")
    grade_max_tokens: int = Field(default=1024, alias="GRADE_MAX_TOKENS")
    transform_heuristic_first: bool = Field(default=True, alias="TRANSFORM_HEURISTIC_FIRST")
    warmup_on_startup: bool = Field(default=True, alias="WARMUP_ON_STARTUP")

    # -------------------------------------------------------------- Security
    allowed_extensions: Annotated[list, NoDecode] = Field(
        default=["pdf", "docx", "txt", "md"], alias="ALLOWED_EXTENSIONS"
    )

    @field_validator("allowed_extensions", mode="before")
    @classmethod
    def parse_extensions(cls, v):
        if isinstance(v, str):
            return [ext.strip().lower().lstrip(".") for ext in v.split(",") if ext.strip()]
        return v

    # ---------------------------------------------- Caching (Redis + in-memory)
    redis_url: Optional[str] = Field(default=None, alias="REDIS_URL")
    redis_socket_timeout_seconds: float = Field(default=2.0, alias="REDIS_SOCKET_TIMEOUT_SECONDS", gt=0)
    cache_enabled: bool = Field(default=True, alias="CACHE_ENABLED")
    cache_embedding_ttl: int = Field(default=86400, alias="CACHE_EMBEDDING_TTL")  # 24h
    cache_retrieval_ttl: int = Field(default=3600, alias="CACHE_RETRIEVAL_TTL")  # 1h
    cache_grade_ttl: int = Field(default=3600, alias="CACHE_GRADE_TTL")  # 1h
    cache_answer_ttl: int = Field(default=1800, alias="CACHE_ANSWER_TTL")  # 30m

    # ------------------------------------------------ Durable indexing queue
    # "inline" runs jobs on a thread pool inside the API process (development
    # and tests ONLY - jobs do not survive a crash of that process, although the
    # DB-backed recovery sweep re-queues them on the next start).
    # "rq" uses a Redis-backed RQ queue consumed by separate worker processes.
    job_queue_backend: Literal["inline", "rq"] = Field(default="inline", alias="JOB_QUEUE_BACKEND")
    queue_name: str = Field(default="crag-ingestion", alias="QUEUE_NAME")
    ingest_job_timeout_seconds: int = Field(default=1800, alias="INGEST_JOB_TIMEOUT_SECONDS", ge=30)
    ingest_max_attempts: int = Field(default=3, alias="INGEST_MAX_ATTEMPTS", ge=1)
    ingest_retry_intervals: Annotated[list, NoDecode] = Field(
        default=[30, 120, 600], alias="INGEST_RETRY_INTERVALS"
    )
    ingest_stale_after_seconds: int = Field(default=2100, alias="INGEST_STALE_AFTER_SECONDS", ge=10)
    ingest_pending_requeue_after_seconds: int = Field(
        default=120, alias="INGEST_PENDING_REQUEUE_AFTER_SECONDS", ge=5
    )
    maintenance_interval_seconds: int = Field(default=60, alias="MAINTENANCE_INTERVAL_SECONDS", ge=1)
    inline_workers: int = Field(default=1, alias="INLINE_WORKERS", ge=1)
    worker_metrics_port: int = Field(default=0, alias="WORKER_METRICS_PORT", ge=0)  # 0 = disabled

    @field_validator("ingest_retry_intervals", mode="before")
    @classmethod
    def _parse_intervals(cls, v):
        if isinstance(v, str):
            return [int(x.strip()) for x in v.split(",") if x.strip()]
        return v

    # -----------------------------------------------------------------------
    # Derived helpers
    # -----------------------------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_test(self) -> bool:
        return self.app_env == "test"

    @property
    def docs_enabled(self) -> bool:
        """Swagger / ReDoc are never exposed in production."""
        return self.enable_api_docs and not self.is_production

    @property
    def should_auto_migrate(self) -> bool:
        if self.auto_migrate is not None:
            return self.auto_migrate
        return not self.is_production

    @property
    def vector_local_fallback_allowed(self) -> bool:
        if self.qdrant_allow_local_fallback is not None:
            return self.qdrant_allow_local_fallback and not self.is_production
        return not self.is_production

    @property
    def database_is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @property
    def max_batch_size_bytes(self) -> int:
        return self.max_batch_size_mb * 1024 * 1024

    @property
    def embedding_dimensions(self) -> int:
        """Return expected vector dimensions based on the active embedding provider."""
        dims_map = {
            "text-embedding-3-small": 1536,
            "text-embedding-3-large": 3072,
            "text-embedding-ada-002": 1536,
        }
        if self.embedding_provider == "openai":
            return dims_map.get(self.openai_embedding_model, 1536)
        if self.embedding_provider == "hashing":
            return self.hashing_embedding_dimensions
        if "small" in self.embedding_model:
            return 384
        if "base" in self.embedding_model:
            return 768
        if "large" in self.embedding_model:
            return 1024
        return 384

    @property
    def active_llm_model(self) -> str:
        """Return the active LLM model name based on provider."""
        if self.llm_provider == "openai":
            return self.openai_llm_model
        if self.llm_provider == "groq":
            return self.groq_model
        return self.local_llm_model

    # -----------------------------------------------------------------------
    # Production validation
    # -----------------------------------------------------------------------
    def production_problems(self) -> List[str]:
        """Return a list of human readable problems that make this configuration
        unsafe or inconsistent for production.  Empty list == OK."""
        problems: List[str] = []

        if self.secret_key.strip().lower() in _WEAK_SECRETS or len(self.secret_key) < 32:
            problems.append(
                "SECRET_KEY must be set to a random value of at least 32 characters "
                "(e.g. `python -c \"import secrets; print(secrets.token_urlsafe(48))\"`)."
            )
        if self.debug:
            problems.append("DEBUG must be false.")
        if not self.auth_enabled and not self.allow_anonymous_in_production:
            problems.append(
                "AUTH_ENABLED must be true (or also set ALLOW_ANONYMOUS_IN_PRODUCTION=true to deliberately "
                "run a public instance without login, where every visitor can upload, delete and chat)."
            )
        if self.bootstrap_admin_password and len(self.bootstrap_admin_password) < self.password_min_length:
            problems.append(
                f"BOOTSTRAP_ADMIN_PASSWORD must be at least {self.password_min_length} characters."
            )

        origins = self.cors_origins
        if not origins:
            problems.append("CORS_ORIGINS must list the trusted frontend origin(s).")
        for origin in origins:
            if origin == "*" or "*" in origin:
                problems.append("CORS_ORIGINS must not contain wildcards.")
            elif not origin.startswith("https://"):
                problems.append(f"CORS_ORIGINS entry '{origin}' must use https:// in production.")
        if not self.allowed_hosts or "*" in self.allowed_hosts:
            problems.append("ALLOWED_HOSTS must list the public host name(s) (no wildcard).")

        if self.database_is_sqlite:
            problems.append("DATABASE_URL must point to PostgreSQL (SQLite is development-only).")
        if not self.redis_url:
            problems.append("REDIS_URL is required (rate limiting, job queue, cache, locks).")
        if self.job_queue_backend != "rq":
            problems.append("JOB_QUEUE_BACKEND must be 'rq' (the 'inline' queue is not durable).")
        if not self.warmup_on_startup:
            problems.append("WARMUP_ON_STARTUP must be true so /ready reflects model initialisation.")

        if self.qdrant_url == ":memory:":
            problems.append("QDRANT_URL=':memory:' is a test mode and not allowed in production.")
        elif not self.qdrant_url and self.qdrant_host in {"", "localhost", "127.0.0.1"}:
            problems.append("QDRANT_URL (or QDRANT_HOST of a Qdrant server) must be configured.")
        if not self.qdrant_api_key:
            problems.append("QDRANT_API_KEY must be set for the production Qdrant server.")

        if self.storage_backend != "s3" and not self.allow_local_storage_in_production:
            problems.append(
                "STORAGE_BACKEND must be 's3' (shared, durable storage). Set "
                "ALLOW_LOCAL_STORAGE_IN_PRODUCTION=true only for a single node with a persistent volume."
            )
        if self.storage_backend == "s3" and not self.s3_bucket:
            problems.append("S3_BUCKET is required when STORAGE_BACKEND=s3.")

        if self.embedding_provider == "hashing":
            problems.append("EMBEDDING_PROVIDER=hashing is a test/eval embedder and not allowed in production.")
        if self.llm_provider == "openai" and not self.openai_api_key:
            problems.append("OPENAI_API_KEY is required when LLM_PROVIDER=openai.")
        if self.llm_provider == "groq" and not self.groq_api_key:
            problems.append("GROQ_API_KEY is required when LLM_PROVIDER=groq.")
        if self.embedding_provider == "openai" and not self.openai_api_key:
            problems.append("OPENAI_API_KEY is required when EMBEDDING_PROVIDER=openai.")
        if self.local_llm_trust_remote_code:
            problems.append("LOCAL_LLM_TRUST_REMOTE_CODE must be false in production.")
        if not self.rate_limit_enabled:
            problems.append("RATE_LIMIT_ENABLED must be true.")
        return problems

    @model_validator(mode="after")
    def _enforce_production(self) -> "Settings":
        if self.is_production:
            problems = self.production_problems()
            if problems:
                joined = "\n  - ".join(problems)
                raise ValueError(f"Invalid PRODUCTION configuration:\n  - {joined}")
        return self


@lru_cache()
def get_settings() -> Settings:
    return Settings()
