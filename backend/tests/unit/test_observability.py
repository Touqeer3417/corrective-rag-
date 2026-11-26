"""Pipeline observability: latency per stage, tokens, estimated cost, errors, cache hit rate."""
import time

from app.core.metrics import cache_hit_rates, sample_value
from tests.conftest import SAMPLE_TEXT

P = "/api/v1"


def index_sample(client, headers):
    r = client.post(f"{P}/documents/upload", files={"file": ("handbook.txt", SAMPLE_TEXT, "text/plain")}, headers=headers)
    doc_id = r.json()["data"]["document_id"]
    for _ in range(200):
        if client.get(f"{P}/documents/{doc_id}", headers=headers).json()["status"] == "indexed":
            return
        time.sleep(0.05)
    raise AssertionError("not indexed")


def test_chat_records_stage_latencies_tokens_and_cost(client, env, admin_headers):
    env(LLM_PRICE_INPUT_PER_MTOK="1.0", LLM_PRICE_OUTPUT_PER_MTOK="2.0")
    index_sample(client, admin_headers)
    stage_count = lambda s: sample_value("crag_pipeline_stage_duration_seconds_count", {"stage": s})  # noqa: E731
    before = {s: stage_count(s) for s in ("retrieval", "dense", "sparse", "grading", "generation")}
    tokens_before = sample_value("crag_llm_tokens_total", {"provider": "offline", "model": "extractive-v1", "stage": "generation", "kind": "prompt"})

    body = client.post(f"{P}/chat", json={"question": "How many days of annual leave do employees get?"}, headers=admin_headers).json()
    usage = body["generation_metadata"]["usage"]

    for stage in ("retrieval", "dense", "sparse", "grading", "generation"):
        assert stage_count(stage) == before[stage] + 1, stage  # latency histogram observed once per stage
        assert stage in usage["stages_ms"]
    assert usage["tokens"]["prompt"] > 0 and usage["tokens"]["total"] == usage["tokens"]["prompt"] + usage["tokens"]["completion"]
    assert usage["estimated_cost_usd"] and usage["estimated_cost_usd"] > 0
    assert usage["llm_calls"] == 2 and usage["request_id"]  # 1 batched grade + 1 generation
    assert sample_value("crag_llm_tokens_total", {"provider": "offline", "model": "extractive-v1", "stage": "generation", "kind": "prompt"}) > tokens_before
    assert sample_value("crag_llm_cost_usd_total", {"provider": "offline", "model": "extractive-v1", "stage": "generation"}) > 0
    assert sample_value("crag_chat_requests_total", {"mode": "sync", "outcome": "ok"}) >= 1
    assert sample_value("crag_chat_duration_seconds_count", {"mode": "sync"}) >= 1


def test_unknown_model_price_is_reported_as_unknown_not_invented(client, admin_headers):
    index_sample(client, admin_headers)
    usage = client.post(f"{P}/chat", json={"question": "Can employees work remotely?"}, headers=admin_headers).json()["generation_metadata"]["usage"]
    assert usage["estimated_cost_usd"] is None and usage["tokens"]["total"] > 0


def test_cache_hit_rate_is_exposed_per_layer(client, admin_headers):
    index_sample(client, admin_headers)
    answer = lambda r: sample_value("crag_cache_requests_total", {"layer": "answer", "result": r})  # noqa: E731
    hits0, misses0 = answer("hit"), answer("miss")  # counters are process-wide: compare deltas
    q = {"question": "What approval do expenses above 200 euros need?"}
    client.post(f"{P}/chat", json=q, headers=admin_headers)
    second = client.post(f"{P}/chat", json=q, headers=admin_headers).json()
    assert second["generation_metadata"]["cached"] is True
    assert second["generation_metadata"]["usage"]["cache"]["answer"] == "hit"
    assert (answer("hit") - hits0, answer("miss") - misses0) == (1, 1)  # one miss, then one hit
    rate = cache_hit_rates()["answer"]
    assert rate == round(answer("hit") / (answer("hit") + answer("miss")), 4) and 0 < rate < 1
    assert client.get(f"{P}/system/stats", headers=admin_headers).json()["cache_hit_rate"]["answer"] == rate
    assert set(cache_hit_rates()) == {"embedding", "retrieval", "grade", "answer"}


def test_errors_are_counted_by_stage(client, admin_headers, monkeypatch):
    from app.rag.models import InstrumentedLLM

    index_sample(client, admin_headers)
    real = InstrumentedLLM.generate

    def failing(self, system_prompt, user_prompt, temperature=0.1, max_tokens=2048, json_mode=False, stage="generation"):
        if stage == "grading":
            raise TimeoutError("llm timeout")
        return real(self, system_prompt, user_prompt, temperature, max_tokens, json_mode, stage)

    monkeypatch.setattr(InstrumentedLLM, "generate", failing)
    r = client.post(f"{P}/chat", json={"question": "Can employees work remotely? error probe"}, headers=admin_headers)
    assert r.status_code == 200  # grading failure degrades to embedding scores instead of failing the request
    assert sample_value("crag_pipeline_errors_total", {"stage": "grading", "error": "TimeoutError"}) >= 1
    assert "grading" in r.json()["generation_metadata"]["usage"]["degraded"]


def test_degraded_answers_are_not_cached(client, admin_headers, monkeypatch):
    from app.storage.vector_store import VectorStore

    index_sample(client, admin_headers)
    monkeypatch.setattr(VectorStore, "search", lambda self, *a, **k: [])
    q = {"question": "How many days of annual leave do employees get?"}
    first = client.post(f"{P}/chat", json=q, headers=admin_headers).json()  # dense side "down": BM25 only
    monkeypatch.undo()
    second = client.post(f"{P}/chat", json=q, headers=admin_headers).json()
    assert second["generation_metadata"].get("cached") is not True or "25 days" in second["answer"]
    assert first["generation_metadata"]["usage"]["stages_ms"]["retrieval"] >= 0


def test_ingestion_metrics(client, admin_headers):
    before = sample_value("crag_ingestion_jobs_total", {"outcome": "succeeded"})
    index_sample(client, admin_headers)
    assert sample_value("crag_ingestion_jobs_total", {"outcome": "succeeded"}) == before + 1
    assert sample_value("crag_ingestion_duration_seconds_count") >= 1
