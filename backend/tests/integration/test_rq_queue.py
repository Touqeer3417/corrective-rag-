"""The production queue (RQ on Redis), exercised against fakeredis with a real RQ worker."""
import time

import pytest

from tests.conftest import SAMPLE_TEXT, login

rq = pytest.importorskip("rq")
P = "/api/v1"


@pytest.fixture()
def rq_client(env, fake_redis, llm):
    """App configured with JOB_QUEUE_BACKEND=rq: the API only enqueues, nothing runs until a worker does."""
    from fastapi.testclient import TestClient

    env(JOB_QUEUE_BACKEND="rq", REDIS_URL="redis://fake:6379/0", MAINTENANCE_INTERVAL_SECONDS="3600")
    from app.main import create_app

    with TestClient(create_app(), base_url="https://testserver") as client:
        deadline = time.time() + 20
        from app.core.lifecycle import READINESS

        while not READINESS.models_ready and time.time() < deadline:
            time.sleep(0.05)
        yield client


def run_worker(burst_jobs=10):
    """Execute queued jobs in-process (SimpleWorker: no fork, so it also works on Windows)."""
    from rq import Queue, SimpleWorker
    from rq.timeouts import TimerDeathPenalty

    from app.config import get_settings
    from app.core.redis_client import get_rq_redis

    from app.jobs.queue import RQ_SERIALIZER

    connection = get_rq_redis()
    queue = Queue(get_settings().queue_name, connection=connection, serializer=RQ_SERIALIZER)
    worker = SimpleWorker([queue], connection=connection, serializer=RQ_SERIALIZER)
    worker.death_penalty_class = TimerDeathPenalty  # SIGALRM does not exist on Windows
    worker.work(burst=True, max_jobs=burst_jobs, with_scheduler=True)


def upload(client, headers, data=SAMPLE_TEXT, name="handbook.txt"):
    r = client.post(f"{P}/documents/upload", files={"file": (name, data, "text/plain")}, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()["data"]


def test_upload_is_durable_in_redis_until_a_worker_picks_it_up(rq_client):
    headers = login(rq_client)
    data = upload(rq_client, headers)
    doc = rq_client.get(f"{P}/documents/{data['document_id']}", headers=headers).json()
    assert doc["status"] == "pending" and doc["job"]["status"] == "queued"  # nothing processed in the API process

    from app.jobs.queue import get_job_queue

    queue = get_job_queue()
    assert queue.depth() == 1 and queue.is_alive(data["job_id"]) is True

    run_worker()  # a separate worker process would do exactly this
    done = rq_client.get(f"{P}/documents/{data['document_id']}", headers=headers).json()
    assert done["status"] == "indexed" and done["job"]["status"] == "succeeded"
    assert get_job_queue().depth() == 0


def test_enqueueing_the_same_job_twice_is_a_noop(rq_client):
    from app.jobs.queue import get_job_queue

    headers = login(rq_client)
    data = upload(rq_client, headers)
    queue = get_job_queue()
    queue.enqueue(data["job_id"], data["document_id"])  # duplicate (e.g. recovery sweep racing the API)
    queue.enqueue(data["job_id"], data["document_id"])
    assert queue.depth() == 1


def test_worker_retries_a_transient_failure_through_rq(rq_client, monkeypatch):
    from app.retrieval.embeddings import EmbeddingModel

    real, calls = EmbeddingModel.encode, {"n": 0}

    def flaky(self, texts, batch_size=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("temporary")
        return real(self, texts, batch_size)

    monkeypatch.setattr(EmbeddingModel, "encode", flaky)
    headers = login(rq_client)
    data = upload(rq_client, headers)
    run_worker()  # attempt 1 fails -> RQ schedules the retry (interval 0)
    doc = rq_client.get(f"{P}/documents/{data['document_id']}", headers=headers).json()
    if doc["status"] != "indexed":  # the delayed retry needs another scheduler pass
        time.sleep(0.5)
        run_worker()
        doc = rq_client.get(f"{P}/documents/{data['document_id']}", headers=headers).json()
    assert doc["status"] == "indexed" and doc["job"]["attempts"] == 2


def test_lost_redis_job_is_detected_and_requeued_by_the_sweep(rq_client, fake_redis, env):
    """Redis was flushed (or the job expired) while the DB still says pending."""
    from sqlalchemy import update

    from app.db.models import Document
    from app.db.session import session_scope
    from app.db.types import utcnow
    from datetime import timedelta
    from app.core.redis_client import get_rq_redis
    from app.jobs.maintenance import recover_documents
    from app.jobs.queue import get_job_queue

    env(INGEST_PENDING_REQUEUE_AFTER_SECONDS="5")
    headers = login(rq_client)
    data = upload(rq_client, headers)
    get_rq_redis().flushall()
    assert get_job_queue().is_alive(data["job_id"]) is False
    with session_scope() as session:
        session.execute(update(Document).where(Document.document_id == data["document_id"]).values(updated_at=utcnow() - timedelta(seconds=60)))
    assert recover_documents()["requeued"] == 1
    run_worker()
    assert rq_client.get(f"{P}/documents/{data['document_id']}", headers=headers).json()["status"] == "indexed"


def test_system_status_reports_queue_depth_and_workers(rq_client):
    headers = login(rq_client)
    upload(rq_client, headers)
    status = rq_client.get(f"{P}/system/status", headers=headers).json()
    assert status["queue"]["depth"] == 1 and status["queue"]["workers"] == 0 and status["ready"] is True


def test_jobs_are_stored_as_json_never_pickle(rq_client):
    """RQ's default pickle serializer would let anyone with write access to Redis execute code in a worker."""
    from app.core.redis_client import get_rq_redis

    headers = login(rq_client)
    data = upload(rq_client, headers)
    raw = get_rq_redis().hget(f"rq:job:{data['job_id']}", "data")
    assert raw is not None
    import json
    import zlib

    payload = zlib.decompress(raw)  # RQ zlib-compresses the serialized call data
    assert payload[:1] != bytes([0x80])  # a pickle stream starts with the PROTO opcode 0x80
    call = json.loads(payload)  # ... whereas this is plain JSON: [func, instance, args, kwargs]
    assert call[0] == "app.jobs.tasks.run_ingestion_job" and call[2] == [data["document_id"], data["job_id"]]
