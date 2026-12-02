"""Configuration validation: production must refuse insecure / inconsistent settings."""
import pytest

from app.config import Settings

GOOD_PROD = dict(
    APP_ENV="production",
    SECRET_KEY="x" * 48,
    AUTH_ENABLED="true",
    CORS_ORIGINS="https://app.example.com",
    ALLOWED_HOSTS="app.example.com",
    DATABASE_URL="postgresql://u:p@db:5432/crag",
    REDIS_URL="redis://redis:6379/0",
    JOB_QUEUE_BACKEND="rq",
    QDRANT_URL="https://qdrant.example.com:6333",
    QDRANT_API_KEY="qdrant-key",
    STORAGE_BACKEND="s3",
    S3_BUCKET="crag",
    OPENAI_API_KEY="sk-test",
    EMBEDDING_PROVIDER="openai",
    LLM_PROVIDER="openai",
)


def make(monkeypatch, **overrides) -> Settings:
    for key in list(GOOD_PROD):
        monkeypatch.delenv(key, raising=False)
    for key, value in {**GOOD_PROD, **overrides}.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    return Settings(_env_file=None)


def test_valid_production_config_loads(monkeypatch, env):
    s = make(monkeypatch)
    assert s.is_production and not s.docs_enabled
    assert s.production_problems() == []


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"SECRET_KEY": "change-me"}, "SECRET_KEY"),
        ({"SECRET_KEY": "short"}, "SECRET_KEY"),
        ({"DEBUG": "true"}, "DEBUG"),
        ({"AUTH_ENABLED": "false"}, "AUTH_ENABLED"),
        ({"CORS_ORIGINS": "*"}, "wildcards"),
        ({"CORS_ORIGINS": "http://app.example.com"}, "https://"),
        ({"ALLOWED_HOSTS": "*"}, "ALLOWED_HOSTS"),
        ({"DATABASE_URL": "sqlite:///./x.db"}, "PostgreSQL"),
        ({"REDIS_URL": None}, "REDIS_URL"),
        ({"JOB_QUEUE_BACKEND": "inline"}, "rq"),
        ({"QDRANT_URL": None}, "QDRANT_URL"),
        ({"QDRANT_URL": ":memory:"}, "test mode"),
        ({"QDRANT_API_KEY": None}, "QDRANT_API_KEY"),
        ({"STORAGE_BACKEND": "local"}, "STORAGE_BACKEND"),
        ({"EMBEDDING_PROVIDER": "hashing"}, "hashing"),
        ({"OPENAI_API_KEY": None}, "OPENAI_API_KEY"),
        ({"LOCAL_LLM_TRUST_REMOTE_CODE": "true"}, "TRUST_REMOTE_CODE"),
        ({"WARMUP_ON_STARTUP": "false"}, "WARMUP_ON_STARTUP"),
    ],
)
def test_production_rejects_unsafe_settings(monkeypatch, env, overrides, fragment):
    with pytest.raises(ValueError) as exc:
        make(monkeypatch, **overrides)
    assert fragment in str(exc.value)


def test_local_storage_needs_explicit_opt_in(monkeypatch, env):
    s = make(monkeypatch, STORAGE_BACKEND="local", ALLOW_LOCAL_STORAGE_IN_PRODUCTION="true")
    assert s.storage_backend == "local"


def test_login_free_production_needs_explicit_opt_in(monkeypatch, env):
    s = make(monkeypatch, AUTH_ENABLED="false", ALLOW_ANONYMOUS_IN_PRODUCTION="true")
    assert s.is_production and not s.auth_enabled
    assert s.production_problems() == []


def test_metrics_stay_closed_on_a_login_free_production_instance(monkeypatch, env):
    from app.api.v1 import health
    from app.core.exceptions import UnauthorizedError

    s = make(monkeypatch, AUTH_ENABLED="false", ALLOW_ANONYMOUS_IN_PRODUCTION="true")
    monkeypatch.setattr(health, "get_settings", lambda: s)
    with pytest.raises(UnauthorizedError):
        health._metrics_access(None)


def test_docs_enabled_outside_production(monkeypatch, env):
    monkeypatch.setenv("APP_ENV", "development")
    assert Settings(_env_file=None).docs_enabled is True
    monkeypatch.setenv("ENABLE_API_DOCS", "false")
    assert Settings(_env_file=None).docs_enabled is False


def test_rate_limit_specs_are_validated(monkeypatch, env):
    monkeypatch.setenv("RATE_LIMIT_CHAT", "lots")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_csv_lists_and_trailing_slash(monkeypatch, env):
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example.com/, https://b.example.com")
    assert Settings(_env_file=None).cors_origins == ["https://a.example.com", "https://b.example.com"]


def test_secrets_dir_is_read(monkeypatch, tmp_path, env):
    """Docker/Kubernetes style secrets: one file per secret, never in the environment."""
    from pydantic_settings import SettingsConfigDict

    (tmp_path / "openai_api_key").write_text("sk-from-secret-file" + chr(10))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    class FromSecrets(Settings):
        model_config = SettingsConfigDict(env_file=None, secrets_dir=str(tmp_path), extra="ignore", populate_by_name=True)

    assert FromSecrets().openai_api_key == "sk-from-secret-file"
