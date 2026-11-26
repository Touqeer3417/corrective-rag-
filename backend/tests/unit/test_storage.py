"""Vector store safety, object stores (local + S3), and database migrations."""
import sqlite3

import pytest
from sqlalchemy import inspect

from app.core.exceptions import ObjectNotFoundError, ObjectStoreError, VectorDimensionMismatchError, VectorStoreError
from app.schemas.document import DocumentChunk
from app.storage.object_store import LocalObjectStore, S3ObjectStore, validate_key
from app.storage.vector_store import VectorStore, point_id


def chunk(i, doc="d1", text=None):
    return DocumentChunk(chunk_id=f"{doc}_chunk_{i}", document_id=doc, document_name="n.txt", file_type="txt", page_number=1, text=text or f"text {i}")


def vec(seed, dim=8):
    v = [0.0] * dim
    v[seed % dim] = 1.0
    return v


# ------------------------------------------------------------ vector store
@pytest.fixture()
def vs(env):
    return VectorStore()


def test_upsert_is_idempotent_thanks_to_deterministic_ids(vs):
    chunks = [chunk(0), chunk(1)]
    vs.upsert_chunks(chunks, [vec(0), vec(1)])
    vs.upsert_chunks(chunks, [vec(0), vec(1)])  # retried job
    assert vs.count == 2
    assert point_id("d1_chunk_0") == point_id("d1_chunk_0") != point_id("d1_chunk_1")


def test_dimension_mismatch_raises_and_never_deletes_data(vs):
    """The old code *deleted the whole collection* here, wiping every indexed document."""
    vs.upsert_chunks([chunk(0), chunk(1)], [vec(0), vec(1)])
    with pytest.raises(VectorDimensionMismatchError):
        vs.upsert_chunks([chunk(2, doc="d2")], [vec(0, dim=16)])
    assert vs.count == 2
    assert vs.dimension == 8


def test_delete_by_document_removes_only_that_document(vs):
    vs.upsert_chunks([chunk(0), chunk(1), chunk(0, "d2")], [vec(0), vec(1), vec(2)])
    vs.delete_by_document("d1")
    assert vs.count == 1
    assert [c.document_id for c in vs.search(vec(2), top_k=5)] == ["d2"]


def test_delete_failure_raises_instead_of_pretending(vs, monkeypatch):
    vs.upsert_chunks([chunk(0)], [vec(0)])
    monkeypatch.setattr(vs.client, "delete", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("qdrant down")))
    with pytest.raises(VectorStoreError):
        vs.delete_by_document("d1")


def test_search_failure_degrades_and_is_flagged(vs, monkeypatch):
    from app.core.tracing import start_trace

    trace = start_trace()
    vs.upsert_chunks([chunk(0)], [vec(0)])
    monkeypatch.setattr(vs.client, "query_points", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert vs.search(vec(0)) == []
    assert "dense_retrieval" in trace.degraded


def test_production_never_falls_back_to_embedded_qdrant(env):
    env(QDRANT_URL=None, QDRANT_HOST="127.0.0.1", QDRANT_PORT="1", APP_ENV="development", QDRANT_ALLOW_LOCAL_FALLBACK="false")
    with pytest.raises(VectorStoreError):
        VectorStore()


# ------------------------------------------------------------- object stores
def test_local_store_roundtrip_and_traversal_protection(tmp_path):
    store = LocalObjectStore(tmp_path / "root")
    store.put_bytes("a/b.txt", b"hello")
    assert store.get_bytes("a/b.txt") == b"hello" and store.exists("a/b.txt")
    assert store.stat("a/b.txt").size == 5
    assert "a/b.txt" in set(store.list_keys())
    for bad in ["../evil", "a/../../evil", "/abs", "a\\b", "", "a//b", "a/./b"]:
        with pytest.raises(ObjectStoreError):
            validate_key(bad)
        with pytest.raises(ObjectStoreError):
            store.put_bytes(bad, b"x")
    with pytest.raises(ObjectNotFoundError):
        store.get_bytes("missing.txt")
    assert store.delete("a/b.txt") is True and store.delete("a/b.txt") is False


def test_local_store_writes_are_atomic(tmp_path):
    store = LocalObjectStore(tmp_path)
    store.put_bytes("k", b"v1")
    store.put_bytes("k", b"v2")
    assert store.get_bytes("k") == b"v2"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


@pytest.fixture()
def s3_store():
    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    with moto.mock_aws():
        client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
        client.create_bucket(Bucket="crag-test")
        yield S3ObjectStore(client, "crag-test", prefix="crag/uploads")


def test_s3_store_roundtrip(s3_store, tmp_path):
    s3_store.healthcheck()
    src = tmp_path / "in.bin"
    src.write_bytes(b"x" * 1000)
    s3_store.put_file("doc1/in.bin", src, content_type="application/octet-stream")
    s3_store.put_bytes("bm25/index.json.gz", b"abc")
    assert s3_store.exists("doc1/in.bin") and s3_store.stat("doc1/in.bin").size == 1000
    out = tmp_path / "out.bin"
    s3_store.download("doc1/in.bin", out)
    assert out.read_bytes() == b"x" * 1000
    assert sorted(s3_store.list_keys()) == ["bm25/index.json.gz", "doc1/in.bin"]
    assert s3_store.delete("doc1/in.bin") is True and not s3_store.exists("doc1/in.bin")
    with pytest.raises(ObjectNotFoundError):
        s3_store.get_bytes("doc1/in.bin")
    with pytest.raises(ObjectNotFoundError):
        s3_store.download("nope", tmp_path / "x")
    assert s3_store.stat("bm25/index.json.gz").version != ""


def test_s3_store_rejects_traversal_keys(s3_store):
    with pytest.raises(ObjectStoreError):
        s3_store.put_bytes("../other-prefix/x", b"1")


def test_bm25_index_works_on_s3(s3_store):
    from app.retrieval.sparse import BM25Index

    a, b = BM25Index(s3_store, refresh_interval=0), BM25Index(s3_store, refresh_interval=0)
    texts = ["alpha policy leave", "beta budget", "gamma parking", "delta laptop", "epsilon kitchen"]
    a.add_documents([chunk(0, doc=f"d{i}", text=t) for i, t in enumerate(texts)])
    assert b.search("leave")[0].document_id == "d0"  # second "replica" sees the shared index


# ----------------------------------------------------------------- migrations
LEGACY_SCHEMA = """
CREATE TABLE documents (
    document_id TEXT PRIMARY KEY, filename TEXT NOT NULL, original_name TEXT NOT NULL,
    file_type TEXT NOT NULL, file_size INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    chunk_count INTEGER DEFAULT 0, page_count INTEGER, metadata TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX idx_documents_status ON documents(status);
CREATE INDEX idx_documents_created ON documents(created_at);
"""


def test_migrations_create_a_fresh_database(env):
    from app.db.migrate import head_revision, is_up_to_date, upgrade_to_head
    from app.db.session import get_engine

    upgrade_to_head()
    assert is_up_to_date()
    tables = set(inspect(get_engine()).get_table_names())
    assert {"documents", "ingestion_jobs", "users", "alembic_version"} <= tables
    upgrade_to_head()  # idempotent
    assert head_revision() == "0003"


def test_migrations_adopt_a_legacy_database_and_preserve_every_row(env, tmp_path):
    legacy = tmp_path / "legacy.db"
    con = sqlite3.connect(legacy)
    con.executescript(LEGACY_SCHEMA)
    rows = [
        ("id-1", "abc_report.pdf", "report.pdf", "pdf", 1234, "indexed", 11, 3, '{"k":1}', "2026-01-02T03:04:05.123456", "2026-01-02T03:05:00"),
        ("id-2", "def_stuck.txt", "stuck.txt", "txt", 99, "processing", 0, None, None, "2026-02-02T00:00:00", "2026-02-02T00:00:01"),
    ]
    con.executemany("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()

    env(DATABASE_URL=f"sqlite:///{legacy.as_posix()}")
    from app.db.migrate import upgrade_to_head
    from app.storage.document_store import get_document_store

    upgrade_to_head()

    raw = sqlite3.connect(legacy)
    after = raw.execute("SELECT document_id, filename, original_name, file_type, file_size, status, chunk_count, page_count, metadata, created_at, updated_at FROM documents ORDER BY document_id").fetchall()
    raw.close()
    assert after == rows  # byte-for-byte identical legacy columns

    store = get_document_store()
    stuck = store.get_record("id-2")
    assert stuck.storage_key == "def_stuck.txt" and stuck.key == "def_stuck.txt"  # recoverable via the legacy file layout
    info = store.get_document("id-1")
    assert info.status == "indexed" and info.chunk_count == 11 and info.created_at.year == 2026


def test_documents_downgrade_is_refused():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0001_baseline_documents.py"
    spec = importlib.util.spec_from_file_location("m0001", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(RuntimeError):
        module.downgrade()
