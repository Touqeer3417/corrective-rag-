"""Safe error responses, security headers, CORS, docs in production, readiness, metrics."""
import re

from fastapi.testclient import TestClient


P = "/api/v1"
SECRET_MARKER = "SUPER-SECRET-INTERNAL-DETAIL /srv/app/db.py password=hunter2"


def test_unhandled_errors_return_a_safe_body_with_request_id(client, admin_headers, monkeypatch, caplog):
    from app.services.document_service import DocumentService

    async def boom(self, *a, **k):
        raise RuntimeError(SECRET_MARKER)

    monkeypatch.setattr(DocumentService, "list_documents", boom)
    with caplog.at_level("ERROR"):
        response = client.get(f"{P}/documents", headers=admin_headers)
    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Internal server error" and body["code"] == "internal_error"
    assert SECRET_MARKER not in response.text and "hunter2" not in response.text and "RuntimeError" not in response.text
    assert re.fullmatch(r"[0-9a-f]{16}", body["request_id"]) and response.headers["x-request-id"] == body["request_id"]
    # ... but the full detail is in the server log, correlated by the same id
    logged = [r for r in caplog.records if "Unhandled exception" in r.getMessage()]
    assert logged and logged[0].exc_info and SECRET_MARKER in str(logged[0].exc_info[1])
    assert logged[0].request_id == body["request_id"]


def test_chat_pipeline_failures_do_not_leak_details(client, admin_headers, monkeypatch):
    from app.rag.graph import CRAGGraph

    monkeypatch.setattr(CRAGGraph, "invoke", lambda self, q, max_retries=2: (_ for _ in ()).throw(RuntimeError(SECRET_MARKER)))
    response = client.post(f"{P}/chat", json={"question": "hello"}, headers=admin_headers)
    assert response.status_code == 200  # original contract: apology answer, not a crash
    assert "encountered an error" in response.json()["answer"]
    assert SECRET_MARKER not in response.text and "RuntimeError" not in response.text
    assert response.json()["generation_metadata"]["error"] == "internal_error"


def test_streaming_errors_are_sanitised(client, admin_headers, monkeypatch):
    from app.rag.graph import CRAGGraph

    monkeypatch.setattr(CRAGGraph, "prepare", lambda self, q, max_retries=2: (_ for _ in ()).throw(RuntimeError(SECRET_MARKER)))
    response = client.post(f"{P}/chat/stream", json={"question": "hello"}, headers=admin_headers)
    assert response.status_code == 200
    assert SECRET_MARKER not in response.text and "hunter2" not in response.text
    assert '"type": "error"' in response.text and '"code": "upstream_error"' in response.text and '"type": "done"' in response.text


def test_validation_errors_do_not_echo_input(client, admin_headers):
    response = client.post(f"{P}/chat", json={"question": "", "extra": "x"}, headers=admin_headers)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error" and isinstance(body["detail"], list)
    assert all(set(e) == {"loc", "msg", "type"} for e in body["detail"])  # no `input`, `ctx`, `url`
    secret_pw = "my-secret-password-value"
    leak = client.post(f"{P}/auth/login", json={"username": 123456, "password": secret_pw, "extra": [1]})
    assert secret_pw not in leak.text


def test_blank_question_is_rejected(client, admin_headers):
    assert client.post(f"{P}/chat", json={"question": "   "}, headers=admin_headers).status_code == 422
    assert client.post(f"{P}/chat", json={"question": "x" * 2001}, headers=admin_headers).status_code == 422


def test_unknown_routes_and_methods_use_the_error_shape(client):
    r = client.get(f"{P}/nope")
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert client.put(f"{P}/health").status_code == 405


def test_request_id_is_echoed_or_replaced(client):
    ok = client.get(f"{P}/health", headers={"X-Request-ID": "client-supplied-id-123"})
    assert ok.headers["x-request-id"] == "client-supplied-id-123"
    evil = client.get(f"{P}/health", headers={"X-Request-ID": "bad id\r\nInjected: 1"})
    assert re.fullmatch(r"[0-9a-f]{16}", evil.headers["x-request-id"])


def test_security_headers_are_present(client):
    h = client.get(f"{P}/health").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "no-referrer" and h["cache-control"] == "no-store"


def test_cors_allows_only_configured_origins(client):
    allowed = client.options(f"{P}/chat", headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization,content-type"})
    assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == "https://app.example.com"
    assert "access-control-allow-credentials" not in allowed.headers
    denied = client.options(f"{P}/chat", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in denied.headers
    simple = client.get(f"{P}/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in simple.headers
    # errors produced inside the stack still carry CORS headers for the allowed origin
    err = client.get(f"{P}/documents", headers={"Origin": "https://app.example.com"})
    assert err.status_code == 401 and err.headers["access-control-allow-origin"] == "https://app.example.com"


def test_swagger_and_redoc_are_enabled_in_dev_but_disabled_in_production(env):
    from app.main import create_app

    assert TestClient(create_app()).get("/docs").status_code == 200

    env(
        APP_ENV="production", SECRET_KEY="p" * 48, CORS_ORIGINS="https://app.example.com", ALLOWED_HOSTS="testserver",
        DATABASE_URL="postgresql://u:p@db/crag", REDIS_URL="redis://r:6379/0", JOB_QUEUE_BACKEND="rq",
        QDRANT_URL="https://q.example.com", QDRANT_API_KEY="k", STORAGE_BACKEND="s3", S3_BUCKET="b",
        EMBEDDING_PROVIDER="openai", BOOTSTRAP_ADMIN_PASSWORD=None,
    )
    prod = TestClient(create_app(), base_url="https://testserver")  # no lifespan: no real backends needed
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert prod.get(path).status_code == 404, path
    assert prod.get(f"{P}/health").status_code == 200
    assert "strict-transport-security" in prod.get(f"{P}/health").headers


def test_trusted_host_middleware_in_production(env):
    env(
        APP_ENV="production", SECRET_KEY="p" * 48, CORS_ORIGINS="https://app.example.com", ALLOWED_HOSTS="api.example.com",
        DATABASE_URL="postgresql://u:p@db/crag", REDIS_URL="redis://r:6379/0", JOB_QUEUE_BACKEND="rq",
        QDRANT_URL="https://q.example.com", QDRANT_API_KEY="k", STORAGE_BACKEND="s3", S3_BUCKET="b",
        EMBEDDING_PROVIDER="openai", BOOTSTRAP_ADMIN_PASSWORD=None,
    )
    from app.main import create_app

    app = create_app()
    assert TestClient(app, base_url="https://api.example.com").get(f"{P}/health").status_code == 200
    assert TestClient(app, base_url="https://evil.example.com").get(f"{P}/health").status_code == 400


def test_oversized_json_bodies_are_rejected_early(client, admin_headers):
    huge = "x" * (2 * 1024 * 1024)
    r = client.post(f"{P}/chat", content=huge, headers={**admin_headers, "Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"


# ------------------------------------------------------------------ readiness
def test_liveness_is_independent_of_readiness(env, llm):
    from app.main import create_app

    app = create_app()
    env(WARMUP_ON_STARTUP="true")
    with TestClient(app, base_url="https://testserver") as c:
        assert c.get(f"{P}/health").status_code == 200


def test_ready_is_503_until_models_are_initialised(env, llm, monkeypatch):
    """The old /ready returned HTTP 200 even for {"status": "not_ready"}."""
    import threading

    from app.core import lifecycle
    from app.main import create_app

    gate = threading.Event()
    real = lifecycle.warm_models

    def slow_warmup():
        gate.wait(10)
        real()

    monkeypatch.setattr(lifecycle, "warm_models", slow_warmup)
    with TestClient(create_app(), base_url="https://testserver") as c:
        not_ready = c.get(f"{P}/ready")
        assert not_ready.status_code == 503
        body = not_ready.json()
        assert body["status"] == "not_ready" and body["checks"]["models"] == "pending"
        assert "error" not in body  # no internal details on an unauthenticated probe
        gate.set()
        import time

        deadline = time.time() + 15
        while c.get(f"{P}/ready").status_code != 200 and time.time() < deadline:
            time.sleep(0.1)
        ready = c.get(f"{P}/ready")
        assert ready.status_code == 200 and set(ready.json()["checks"].values()) == {"ok"}


def test_ready_is_503_when_a_dependency_is_down(client, monkeypatch):
    from app.core import lifecycle

    monkeypatch.setitem(lifecycle.CHECKS, "vector_store", lambda: (_ for _ in ()).throw(RuntimeError("qdrant unreachable at 10.0.0.5")))
    response = client.get(f"{P}/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["vector_store"] == "failed" and "10.0.0.5" not in response.text


def test_ready_fails_when_migrations_are_pending(client, monkeypatch):
    from app.db import migrate

    monkeypatch.setattr(migrate, "is_up_to_date", lambda engine=None: False)
    assert client.get(f"{P}/ready").json()["checks"]["database"] == "failed"


# -------------------------------------------------------------------- metrics
def test_metrics_endpoint_requires_credentials_and_exposes_pipeline_series(client, env, admin_headers):
    assert client.get("/metrics").status_code == 401
    client.post(f"{P}/chat", json={"question": "anything about leave"}, headers=admin_headers)
    viewer = client.get("/metrics", headers=admin_headers)
    assert viewer.status_code == 200
    for series in ("crag_http_requests_total", "crag_chat_requests_total", "crag_pipeline_stage_duration_seconds", "crag_cache_requests_total", "crag_llm_requests_total"):
        assert series in viewer.text
    env(METRICS_TOKEN="scrape-token-1234567890")
    assert client.get("/metrics", headers={"Authorization": "Bearer scrape-token-1234567890"}).status_code == 200
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_metrics_use_route_templates_not_raw_paths(client, admin_headers):
    client.get(f"{P}/documents/abc-123", headers=admin_headers)
    text = client.get("/metrics", headers=admin_headers).text
    assert 'route="/api/v1/documents/{document_id}"' in text and "abc-123" not in text
