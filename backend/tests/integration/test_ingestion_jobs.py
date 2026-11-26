"""Durable indexing: retries, idempotency, concurrency safety, recovery of stuck documents."""
import time
from datetime import timedelta

import pytest
from sqlalchemy import update

from app.db.models import Document
from app.db.session import session_scope
from app.db.types import utcnow
from tests.conftest import SAMPLE_TEXT

P = "/api/v1"


def up(client, headers, name="handbook.txt", data=SAMPLE_TEXT):
    r = client.post(f"{P}/documents/upload", files={"file": (name, data, "text/plain")}, headers=headers)
    assert r.status_code in (200, 202), r.text
    return r.json()["data"]["document_id"]


def wait_for(client, headers, doc_id, statuses=("indexed", "error"), timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        doc = client.get(f"{P}/documents/{doc_id}", headers=headers).json()
        if doc["status"] in statuses:
            return doc
        time.sleep(0.05)
    raise AssertionError(f"document did not reach {statuses}: {doc}")


def age(document_id, seconds, status=None):
    """Pretend the document's last heartbeat was ``seconds`` ago."""
    values = {"updated_at": utcnow() - timedelta(seconds=seconds)}
    if status:
        values["status"] = status
    with session_scope() as session:
        session.execute(update(Document).where(Document.document_id == document_id).values(**values))


def counts():
    from app.retrieval.sparse import get_bm25_index
    from app.storage.vector_store import get_vector_store

    return get_vector_store().count, get_bm25_index().chunk_count


# ---------------------------------------------------------------- retries
def test_transient_failures_are_retried_until_success(client, admin_headers, monkeypatch):
    from app.core.metrics import sample_value
    from app.retrieval.embeddings import EmbeddingModel

    real, calls = EmbeddingModel.encode, {"n": 0}

    def flaky(self, texts, batch_size=None):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ConnectionError("embedding API unreachable")
        return real(self, texts, batch_size)

    monkeypatch.setattr(EmbeddingModel, "encode", flaky)
    retries_before = sample_value("crag_ingestion_jobs_total", {"outcome": "retry"})
    doc = wait_for(client, admin_headers, up(client, admin_headers))
    assert doc["status"] == "indexed"
    assert doc["job"]["status"] == "succeeded" and doc["job"]["attempts"] == 3
    assert sample_value("crag_ingestion_jobs_total", {"outcome": "retry"}) == retries_before + 2
    assert counts()[0] == doc["chunk_count"]  # exactly one copy of every chunk


def test_retries_are_bounded_and_the_failure_is_recorded_safely(client, admin_headers, monkeypatch):
    from app.retrieval.embeddings import EmbeddingModel

    monkeypatch.setattr(EmbeddingModel, "encode", lambda self, texts, batch_size=None: (_ for _ in ()).throw(ConnectionError("secret-host.internal:6333 refused")))
    doc = wait_for(client, admin_headers, up(client, admin_headers))
    assert doc["status"] == "error" and doc["job"]["status"] == "failed" and doc["job"]["attempts"] == 3
    assert "gave up after 3 attempts" in doc["error_message"]
    assert "secret-host" not in doc["error_message"] and "ConnectionError" not in doc["error_message"]
    assert counts() == (0, 0)  # nothing half-indexed


def test_permanent_errors_are_not_retried(client, admin_headers, monkeypatch):
    from app.core.exceptions import VectorDimensionMismatchError
    from app.storage.vector_store import VectorStore

    monkeypatch.setattr(VectorStore, "upsert_chunks", lambda self, c, e: (_ for _ in ()).throw(VectorDimensionMismatchError("8 vs 16")))
    doc = wait_for(client, admin_headers, up(client, admin_headers))
    assert doc["status"] == "error" and doc["job"]["attempts"] == 1
    assert "administrator must re-index" in doc["error_message"]


# ------------------------------------------------------------ idempotency
def test_redelivered_job_is_a_noop(client, admin_headers):
    doc_id = up(client, admin_headers)
    doc = wait_for(client, admin_headers, doc_id)
    before = counts()
    from app.services.ingestion_service import get_ingestion_service

    assert get_ingestion_service().run(doc_id, doc["job"]["job_id"]) == "skipped"
    assert counts() == before and before[0] == doc["chunk_count"]


def test_crash_after_partial_indexing_does_not_duplicate_on_rerun(client, admin_headers):
    """Simulate: worker wrote vectors + BM25, then died before marking the document indexed."""
    from app.ingestion.parser import parse_document
    from app.retrieval.embeddings import get_embedding_model
    from app.retrieval.sparse import get_bm25_index
    from app.services.ingestion_service import get_ingestion_service
    from app.storage.vector_store import get_vector_store

    doc_id = up(client, admin_headers)
    doc = wait_for(client, admin_headers, doc_id)
    expected = doc["chunk_count"]

    record = get_ingestion_service().doc_store.get_record(doc_id)
    with session_scope() as session:  # roll the status back as if the final UPDATE never happened
        session.execute(update(Document).where(Document.document_id == doc_id).values(status="pending", chunk_count=0))
    path = client.app.state  # noqa: F841 (keeps the app alive)
    import tempfile, pathlib

    from app.storage.object_store import get_upload_store

    tmp = pathlib.Path(tempfile.mkdtemp()) / "x.txt"
    get_upload_store().download(record.key, tmp)
    chunks, _ = parse_document(str(tmp), doc_id, record.original_name, "txt")
    get_vector_store().upsert_chunks(chunks[:1], get_embedding_model().encode([chunks[0].text]))  # partial leftovers
    get_bm25_index().add_documents(chunks[:1])

    assert get_ingestion_service().run(doc_id, None) == "indexed"
    assert counts() == (expected, expected)


def test_concurrent_deliveries_never_index_the_same_document_twice(client, admin_headers, monkeypatch):
    import threading

    from app.services.ingestion_service import IngestionService, get_ingestion_service
    from app.storage.document_store import get_document_store

    doc_id = up(client, admin_headers)
    wait_for(client, admin_headers, doc_id)
    with session_scope() as session:
        session.execute(update(Document).where(Document.document_id == doc_id).values(status="pending"))

    started, release, runs = threading.Event(), threading.Event(), []
    real_index = IngestionService._index

    def slow_index(self, record, workdir, job_id):
        runs.append(record.document_id)
        started.set()
        release.wait(5)
        return real_index(self, record, workdir, job_id)

    monkeypatch.setattr(IngestionService, "_index", slow_index)
    first = threading.Thread(target=lambda: get_ingestion_service().run(doc_id, None))
    first.start()
    assert started.wait(5)
    # a second worker receives the same job while the first still owns it (heartbeat is fresh)
    assert get_ingestion_service().run(doc_id, None) == "skipped"
    release.set()
    first.join(10)
    assert runs == [doc_id] and get_document_store().get_record(doc_id).status == "indexed"


def test_delete_during_indexing_is_compensated(client, admin_headers, monkeypatch):
    from app.retrieval.sparse import BM25Index
    from app.storage.document_store import get_document_store

    real_add = BM25Index.add_documents

    def add_then_get_deleted(self, chunks):
        real_add(self, chunks)
        get_document_store().update_status(chunks[0].document_id, "deleting")  # admin deletes mid-flight

    monkeypatch.setattr(BM25Index, "add_documents", add_then_get_deleted)
    doc_id = up(client, admin_headers)
    # Wait for the indexing job itself to finish (counts start at (0, 0), so polling them proves nothing).
    deadline, job = time.time() + 20, None
    while time.time() < deadline:
        job = get_document_store().get_document(doc_id).job
        if job and job.status in ("failed", "succeeded"):
            break
        time.sleep(0.05)
    assert job and job.status == "failed" and "deleted during indexing" in (job.last_error or "")
    assert counts() == (0, 0)  # the vectors / BM25 chunks written after the delete started were removed again
    assert get_document_store().get_record(doc_id).status == "deleting"  # not resurrected as "indexed"


# --------------------------------------------------------------- recovery
@pytest.fixture()
def stopped_queue(env, client, monkeypatch):
    """Make enqueueing a no-op so documents stay pending/processing like after a crash."""
    from app.jobs import maintenance, queue

    calls = []
    monkeypatch.setattr(queue, "enqueue_ingestion", lambda job_id, doc_id: calls.append((job_id, doc_id)) or True)
    monkeypatch.setattr(maintenance, "enqueue_ingestion", queue.enqueue_ingestion)
    from app.services import upload_service

    monkeypatch.setattr(upload_service, "enqueue_ingestion", queue.enqueue_ingestion)
    return calls


def test_stuck_processing_document_is_recovered_and_indexed(client, env, admin_headers, stopped_queue):
    from app.jobs.maintenance import recover_documents
    from app.services.ingestion_service import get_ingestion_service
    from app.storage.document_store import get_document_store
    from app.storage.job_store import get_job_store

    doc_id = up(client, admin_headers)
    assert len(stopped_queue) == 1 and get_document_store().get_record(doc_id).status == "pending"

    # a worker claimed it and then died: processing, no heartbeat for over an hour
    get_document_store().claim_for_processing(doc_id)
    age(doc_id, 3600)

    assert recover_documents() == {"requeued": 1, "failed": 0}
    assert len(stopped_queue) == 2 and get_document_store().get_record(doc_id).status == "pending"
    new_job_id = stopped_queue[-1][0]
    assert get_job_store().get_active(doc_id).job_id == new_job_id  # exactly one active job

    # the recovery job is picked up by a worker and completes the document
    assert get_ingestion_service().run(doc_id, new_job_id) == "indexed"
    assert get_document_store().get_record(doc_id).status == "indexed"
    assert get_job_store().get(new_job_id).status == "succeeded"


def test_recovery_leaves_documents_with_a_live_owner_alone(client, env, admin_headers, stopped_queue):
    from app.jobs.maintenance import recover_documents
    from app.jobs.queue import get_job_queue
    from app.storage.document_store import get_document_store
    from app.storage.job_store import get_job_store

    doc_id = up(client, admin_headers)
    get_document_store().claim_for_processing(doc_id)
    age(doc_id, 3600)
    job = get_job_store().get_active(doc_id)
    get_job_queue()._inflight.add(job.job_id)  # the queue says this job is still running
    assert recover_documents() == {"requeued": 0, "failed": 0}
    assert get_document_store().get_record(doc_id).status == "processing"


def test_documents_interrupted_too_often_are_failed_not_looped_forever(client, env, admin_headers, stopped_queue):
    from app.jobs.maintenance import recover_documents
    from app.storage.document_store import get_document_store

    doc_id = up(client, admin_headers)
    with session_scope() as session:
        session.execute(update(Document).where(Document.document_id == doc_id).values(status="processing", attempts=3))
    age(doc_id, 3600)
    assert recover_documents() == {"requeued": 0, "failed": 1}
    record = get_document_store().get_record(doc_id)
    assert record.status == "error" and "interrupted repeatedly" in record.error_message


def test_pending_document_whose_enqueue_was_lost_is_requeued(client, env, admin_headers, stopped_queue, monkeypatch):
    from app.jobs.maintenance import recover_documents

    env(INGEST_PENDING_REQUEUE_AFTER_SECONDS="5")
    doc_id = up(client, admin_headers)  # accepted + durable, but the queue never got it
    assert recover_documents() == {"requeued": 0, "failed": 0}  # too fresh: give the queue a chance
    age(doc_id, 60)
    assert recover_documents() == {"requeued": 1, "failed": 0}
    assert len(stopped_queue) == 2  # original enqueue + the recovery enqueue
    from app.storage.job_store import get_job_store

    assert get_job_store().get_active(doc_id).job_id == stopped_queue[-1][0]  # exactly one active job


def test_legacy_document_stuck_in_processing_is_recovered_from_the_old_file_layout(client, env, admin_headers, tmp_path):
    """Rows written by the previous version point at <uploads>/<filename> (no folder)."""
    from app.jobs.maintenance import recover_documents
    from app.storage.document_store import get_document_store
    from app.storage.object_store import get_upload_store

    get_upload_store().put_bytes("3448f7c8_policy.txt", SAMPLE_TEXT)
    get_document_store().create_document(
        filename="3448f7c8_policy.txt", original_name="policy.txt", file_type="txt", file_size=len(SAMPLE_TEXT),
        document_id="11111111-2222-3333-4444-555555555555", storage_key=None, status="processing",
    )
    age("11111111-2222-3333-4444-555555555555", 7200)
    assert recover_documents()["requeued"] == 1
    assert wait_for(client, admin_headers, "11111111-2222-3333-4444-555555555555")["status"] == "indexed"


def test_inline_restart_recovers_everything_that_was_in_flight(env, llm, monkeypatch):
    """In inline mode a fresh process owns no jobs: startup recovery picks everything up at once."""
    from fastapi.testclient import TestClient

    from app.jobs import queue as queue_mod
    from app.main import create_app
    from app.storage.document_store import get_document_store
    from app.storage.object_store import get_upload_store

    # --- "previous process": a document accepted and then the process died
    with TestClient(create_app(), base_url="https://testserver") as first:
        monkeypatch.setattr(queue_mod, "enqueue_ingestion", lambda *a: True)
        from app.services import upload_service

        monkeypatch.setattr(upload_service, "enqueue_ingestion", lambda *a: True)
        from tests.conftest import login

        headers = login(first)
        doc_id = up(first, headers)
    monkeypatch.undo()
    assert get_document_store().get_record(doc_id).status == "pending"

    # --- restart: the lifespan runs the recovery sweep
    from app.core.singleton import reset_all_singletons

    reset_all_singletons()
    from app.rag.models import InstrumentedLLM, get_llm_provider
    from evals.offline_llm import ExtractiveLLM

    get_llm_provider.override(InstrumentedLLM(ExtractiveLLM()))
    with TestClient(create_app(), base_url="https://testserver") as second:
        headers = login(second)
        assert wait_for(second, headers, doc_id)["status"] == "indexed"
    assert get_upload_store().exists(get_document_store().get_record(doc_id).key)
