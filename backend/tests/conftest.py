"""Shared fixtures.

Hermetic by construction:
* ``CRAG_ENV_FILE=""`` stops Settings from reading ``backend/.env`` - a
  developer's real API keys can never be used (or billed) by the test-suite.
* every test gets its own temp SQLite DB / upload dir / BM25 dir, an in-memory
  Qdrant, ``fakeredis`` and the deterministic hashing embedder + offline LLM.
"""
import os

# Must happen before any `app` module reads settings.
os.environ["CRAG_ENV_FILE"] = ""
os.environ.setdefault("SECRETS_DIR", os.path.join(os.path.dirname(__file__), "_no_secrets"))
for _key in ("REDIS_URL", "DATABASE_URL", "GROQ_API_KEY", "QDRANT_API_KEY", "S3_BUCKET"):
    os.environ.pop(_key, None)

import fakeredis  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_SECRET = "test-secret-key-for-unit-tests-0123456789abcdef"


def _data_snapshot() -> set:
    """Every path under the developer's real ./data directory (uploads, SQLite, vector + BM25 indexes)."""
    root = os.path.join(BACKEND_DIR, "data")
    found = set()
    for folder, _dirs, files in os.walk(root):
        found.add(folder)
        found.update(os.path.join(folder, name) for name in files)
    return found


@pytest.fixture(scope="session", autouse=True)
def _real_data_dir_guard():
    """Fail loudly if the test-suite creates anything inside the developer's real ./data directory.

    (A test that forgot to isolate its paths once left an empty lock file there.)  Files that already
    existed - or that a *running dev server* writes while the tests run - cannot be attributed to the
    tests, so only NEW paths in the lock/index folders that tests control are treated as leaks.
    """
    before = _data_snapshot()
    yield
    leaked = {
        path for path in _data_snapshot() - before
        if os.sep + "bm25" in path or os.sep + ".locks" in path or os.sep + "qdrant_local" in path
    }
    assert not leaked, f"tests wrote into the real data directory: {sorted(leaked)}"


@pytest.fixture(autouse=True)
def _isolated_data_dirs(tmp_path, monkeypatch):
    """Safety net for EVERY test (also those that do not request `env`): all data paths point at a temp dir,
    so a missing fixture can never read or write the developer's real ./data."""
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("BM25_INDEX_PATH", str(tmp_path / "bm25"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'crag.db').as_posix()}")
    monkeypatch.setenv("QDRANT_URL", ":memory:")
    monkeypatch.setenv("UPLOAD_TMP_DIR", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
ADMIN_PASSWORD = "correct horse battery staple"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """Isolated configuration for one test. Returns a helper to tweak settings."""
    values = {
        "APP_ENV": "test",
        "SECRET_KEY": TEST_SECRET,
        "AUTH_ENABLED": "true",
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'crag.db').as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "BM25_INDEX_PATH": str(tmp_path / "bm25"),
        "UPLOAD_TMP_DIR": str(tmp_path),
        "QDRANT_URL": ":memory:",
        "EMBEDDING_PROVIDER": "hashing",
        "RERANKER_ENABLED": "false",
        "LLM_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test-not-a-real-key",
        "CACHE_ENABLED": "true",
        "JOB_QUEUE_BACKEND": "inline",
        "INGEST_RETRY_INTERVALS": "0,0,0",
        "MAINTENANCE_INTERVAL_SECONDS": "3600",
        "WARMUP_ON_STARTUP": "true",
        "BOOTSTRAP_ADMIN_USERNAME": "admin",
        "BOOTSTRAP_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "RATE_LIMIT_CHAT": "1000/minute",
        "RATE_LIMIT_UPLOAD": "1000/minute",
        "RATE_LIMIT_DELETE": "1000/minute",
        "RATE_LIMIT_LOGIN_IP": "1000/minute",
        "RATE_LIMIT_LOGIN_USER": "1000/minute",
        "RATE_LIMIT_DEFAULT": "1000/minute",
        "CORS_ORIGINS": "https://app.example.com",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    def set_env(**overrides):
        """Change settings mid-test.  Only the cached Settings object is refreshed (most
        settings are read per call); singletons - DB engine, vector store, the LLM test
        double - are kept.  Use ``set_env.reset()`` for a full reset."""
        from app.config import get_settings

        for key, value in overrides.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, str(value))
        get_settings.cache_clear()

    set_env.reset = reset_runtime  # type: ignore[attr-defined]
    reset_runtime()
    yield set_env
    reset_runtime()


def reset_runtime(redis_server=None) -> None:
    """Drop every cached setting / singleton / cache so the next access re-reads the environment."""
    from app.config import get_settings
    from app.core.cache import reset_caches
    from app.core.lifecycle import READINESS
    from app.core.rate_limit import get_rate_limiter
    from app.core.singleton import reset_all_singletons

    reset_all_singletons()
    get_settings.cache_clear()
    reset_caches()
    get_rate_limiter().reset_local()
    READINESS.reset()


@pytest.fixture()
def fake_redis(env):
    """Install an in-process Redis double for cache / rate limit / locks / revocation."""
    from app.core.redis_client import get_redis, get_rq_redis

    server = fakeredis.FakeServer()
    get_redis.override(fakeredis.FakeRedis(server=server, decode_responses=True))
    get_rq_redis.override(fakeredis.FakeRedis(server=server, decode_responses=False))
    yield server


@pytest.fixture()
def llm(env):
    """Offline deterministic LLM wrapped in the real instrumentation (budget, metrics)."""
    from app.rag.models import InstrumentedLLM, get_llm_provider
    from evals.offline_llm import ExtractiveLLM

    inner = ExtractiveLLM()
    get_llm_provider.override(InstrumentedLLM(inner))
    return inner


@pytest.fixture()
def app(env, llm):
    from app.main import create_app

    return create_app()


@pytest.fixture()
def client(app):
    """HTTP client with the app lifespan running (migrations, bootstrap admin, warm-up)."""
    with TestClient(app, raise_server_exceptions=False, base_url="https://testserver") as test_client:
        # wait for the background warm-up so /ready is deterministic
        import time

        from app.core.lifecycle import READINESS

        deadline = time.time() + 20
        while not READINESS.models_ready and time.time() < deadline:
            time.sleep(0.05)
        yield test_client


def login(client: TestClient, username: str = "admin", password: str = ADMIN_PASSWORD) -> dict:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture()
def admin_headers(client):
    return login(client)


@pytest.fixture()
def make_user(client, admin_headers):
    """Create a user through the admin API and return auth headers for them."""

    def _make(username: str, role: str, password: str = "another long passphrase 1"):
        response = client.post(
            "/api/v1/auth/users",
            json={"username": username, "password": password, "role": role},
            headers=admin_headers,
        )
        assert response.status_code == 201, response.text
        return login(client, username, password)

    return _make


SAMPLE_TEXT = (
    "Annual leave policy. Every full-time employee receives 25 days of paid annual leave per calendar year. "
    "Unused leave of up to 5 days may be carried over into the next year.\n\n"
    "Remote work. Employees may work remotely up to 3 days per week with manager approval.\n\n"
    "Expense claims. Expenses above 200 euros require written approval from a department head before purchase.\n"
).encode()


@pytest.fixture()
def sample_txt() -> bytes:
    return SAMPLE_TEXT
