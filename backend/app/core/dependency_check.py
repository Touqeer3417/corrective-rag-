"""Fail fast when the installed packages do not match the runtime configuration.

Previously ``RERANKER_ENABLED`` defaulted to true while the "production"
requirements did not contain ``sentence-transformers``: the app started fine and
then *every chat request failed* with an ImportError.  The check below runs at
startup (API and worker) and turns that into one clear, actionable error.
It uses ``importlib.util.find_spec`` so it does not import heavy packages.
"""
import importlib.util
from typing import List

from app.config import Settings
from app.core.exceptions import ConfigurationError

ML_HINT = "Install the ML layer (`pip install -r requirements/ml.lock`) or change the configuration."


def _missing(module: str) -> bool:
    return importlib.util.find_spec(module) is None


def dependency_problems(settings: Settings) -> List[str]:
    problems: List[str] = []

    def need(module: str, reason: str, hint: str = ML_HINT) -> None:
        if _missing(module):
            problems.append(f"{reason} requires the Python package '{module}', which is not installed. {hint}")

    if settings.embedding_provider in ("local", "huggingface"):
        need("sentence_transformers", f"EMBEDDING_PROVIDER={settings.embedding_provider}")
    if settings.reranker_enabled:
        need(
            "sentence_transformers",
            "RERANKER_ENABLED=true",
            f"{ML_HINT} (or set RERANKER_ENABLED=false for a lean deployment)",
        )
    if settings.llm_provider == "local":
        for module in ("transformers", "torch", "accelerate"):
            need(module, "LLM_PROVIDER=local")
    if settings.llm_provider == "openai" or settings.embedding_provider == "openai":
        need("openai", "the OpenAI provider", "Install requirements/base.lock.")
    if settings.llm_provider == "groq":
        need("groq", "LLM_PROVIDER=groq", "Install requirements/base.lock.")
    if settings.storage_backend == "s3":
        need("boto3", "STORAGE_BACKEND=s3", "Install requirements/base.lock.")
    if settings.job_queue_backend == "rq":
        need("rq", "JOB_QUEUE_BACKEND=rq", "Install requirements/base.lock.")
    if not settings.database_is_sqlite:
        need("psycopg", "a PostgreSQL DATABASE_URL", "Install requirements/base.lock.")
    return problems


def check_runtime_dependencies(settings: Settings) -> None:
    problems = dependency_problems(settings)
    if problems:
        raise ConfigurationError(
            "Runtime configuration does not match the installed dependencies:\n  - " + "\n  - ".join(problems)
        )
