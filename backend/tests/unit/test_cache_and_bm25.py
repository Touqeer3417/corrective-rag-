"""Cache (no pickle, corpus versioning) and the shared BM25 index."""
import gzip
import json
import pickle
import threading

import pytest

from app.core.cache import (
    CacheManager,
    _make_key,
    bump_corpus_version,
    get_answer_cache,
    get_corpus_version,
    get_embedding_cache,
)
from app.retrieval.sparse import BM25Index, tokenize
from app.schemas.document import DocumentChunk
from app.storage.object_store import LocalObjectStore


def chunk(i, text, doc="d1"):
    return DocumentChunk(chunk_id=f"{doc}_chunk_{i}", document_id=doc, document_name=f"{doc}.txt", file_type="txt", page_number=1, text=text)


# ------------------------------------------------------------------ cache
def test_cache_roundtrip_json_and_numpy(env):
    np = pytest.importorskip("numpy")
    cache = get_embedding_cache()
    cache.set("k", {"vec": np.array([1.0, 2.0]), "n": np.int64(3)})
    assert cache.get("k") == {"vec": [1.0, 2.0], "n": 3}


def test_legacy_pickle_entries_are_never_loaded(env, fake_redis):
    """The old cache ``pickle.loads``-ed whatever Redis returned (RCE if Redis is shared)."""
    import base64

    class Boom:
        def __reduce__(self):  # would execute on unpickle
            return (pytest.fail, ("pickle payload was executed",))

    cache = get_embedding_cache()
    from app.core.redis_client import get_redis

    get_redis().set(cache._prefixed_key("evil"), "pickle:" + base64.b64encode(pickle.dumps(Boom())).decode())
    assert cache.get("evil") is None  # treated as a miss; nothing executed


def test_cache_keys_are_deterministic_and_json_based():
    assert _make_key("a", 1, x=[1, 2]) == _make_key("a", 1, x=[1, 2])
    assert _make_key("a", 1) != _make_key("a", 2)


def test_corpus_version_invalidates_corpus_scoped_caches_only(env):
    answers, embeddings = get_answer_cache(), get_embedding_cache()
    answers.set("q", {"answer": "old"})
    embeddings.set("q", [0.1])
    before = get_corpus_version()
    bump_corpus_version()
    assert get_corpus_version() != before
    assert answers.get("q") is None  # deleted documents can no longer be answered from cache
    assert embeddings.get("q") == [0.1]  # query embeddings do not depend on the corpus


def test_cache_survives_redis_outage_with_memory_fallback(env, fake_redis, monkeypatch):
    import redis as redis_lib

    from app.core.redis_client import get_redis

    cache = CacheManager("grade", ttl_seconds=60, maxsize=10)

    def boom(*_a, **_k):
        raise redis_lib.ConnectionError("down")

    monkeypatch.setattr(get_redis(), "get", boom)
    monkeypatch.setattr(get_redis(), "setex", boom)
    assert cache.set("k", {"v": 1}) is True  # fell back to memory
    assert cache.get("k") == {"v": 1}


def test_cache_hit_and_miss_metrics(env):
    from app.core.metrics import sample_value

    cache = get_answer_cache()
    labels = lambda r: {"layer": "answer", "result": r}  # noqa: E731
    h0, m0 = sample_value("crag_cache_requests_total", labels("hit")), sample_value("crag_cache_requests_total", labels("miss"))
    cache.get("missing")
    cache.set("here", {"a": 1})
    cache.get("here")
    assert sample_value("crag_cache_requests_total", labels("miss")) == m0 + 1
    assert sample_value("crag_cache_requests_total", labels("hit")) == h0 + 1


# ------------------------------------------------------------------- bm25
FILLER = [
    "quarterly budget review meeting agenda",
    "office kitchen cleaning rota and supplies",
    "visitor parking permits and building access",
    "laptop refresh programme and hardware inventory",
]


def with_filler(index):
    """BM25Okapi gives IDF <= 0 to terms present in >= half of a 1-2 chunk corpus, so
    realistic tests need a few unrelated chunks (a known property of the algorithm)."""
    index.add_documents([chunk(i, text, doc="filler") for i, text in enumerate(FILLER)])
    return index


@pytest.fixture()
def store(tmp_path):
    return LocalObjectStore(tmp_path / "bm25")


def test_bm25_search_add_and_delete(env, store):
    index = with_filler(BM25Index(store, refresh_interval=0))
    index.add_documents([chunk(0, "annual leave policy twenty five days"), chunk(1, "expense approval for purchases")])
    results = index.search("annual leave")
    assert results[0].chunk_id == "d1_chunk_0" and results[0].score > 0
    assert index.delete_by_document("d1") == 2
    assert index.search("annual leave") == []
    assert index.chunk_count == len(FILLER)


def test_bm25_reindexing_replaces_instead_of_duplicating(env, store):
    index = with_filler(BM25Index(store, refresh_interval=0))
    index.add_documents([chunk(0, "alpha beta gamma")])
    index.add_documents([chunk(0, "alpha beta gamma")])  # same job delivered twice
    assert index.chunk_count == len(FILLER) + 1


def test_bm25_returns_copies_so_requests_cannot_clobber_scores(env, store):
    index = with_filler(BM25Index(store, refresh_interval=0))
    index.add_documents([chunk(0, "shared words here")])
    first = index.search("shared")[0]
    first.score = -1.0  # mutate the returned object, as the fusion/grading code does
    assert index.search("shared")[0].score > 0


def test_bm25_writes_gzip_json_never_pickle(env, store, tmp_path):
    index = BM25Index(store, refresh_interval=0)
    index.add_documents([chunk(0, "hello world")])
    raw = (tmp_path / "bm25" / "index.json.gz").read_bytes()
    payload = json.loads(gzip.decompress(raw))
    assert payload["documents"][0]["text"] == "hello world"
    assert not list((tmp_path / "bm25").glob("*.pkl"))


def test_bm25_loads_legacy_metadata_json_without_touching_pickle(env, tmp_path):
    root = tmp_path / "bm25"
    root.mkdir()
    docs = [chunk(0, "legacy corpus about retention schedules")] + [chunk(i + 1, t, doc="filler") for i, t in enumerate(FILLER)]
    (root / "metadata.json").write_text(json.dumps({"documents": [d.model_dump() for d in docs], "tokenized_corpus": [tokenize(d.text) for d in docs]}))

    class Boom:
        def __reduce__(self):
            return (pytest.fail, ("legacy bm25.pkl was unpickled",))

    (root / "bm25.pkl").write_bytes(pickle.dumps(Boom()))
    index = BM25Index(LocalObjectStore(root), refresh_interval=0)
    assert index.search("retention")[0].chunk_id == "d1_chunk_0"
    assert (root / "bm25.pkl").exists() and (root / "metadata.json").exists()  # legacy files are never deleted


def test_bm25_does_not_overwrite_the_index_after_a_failed_read(env, store, tmp_path):
    """The old code started "fresh" on a load error and then overwrote the index."""
    index = with_filler(BM25Index(store, refresh_interval=0))
    (tmp_path / "bm25" / "index.json.gz").write_bytes(b"corrupt")
    with pytest.raises(Exception):
        index.add_documents([chunk(0, "new", doc="d2")])
    assert (tmp_path / "bm25" / "index.json.gz").read_bytes() == b"corrupt"  # untouched, still recoverable


def test_two_instances_share_one_index(env, store):
    """API replica + worker: a write by one is visible to the other without restart."""
    worker, api = BM25Index(store, refresh_interval=0), BM25Index(store, refresh_interval=0)
    with_filler(worker)
    assert api.search("fresh") == []
    worker.add_documents([chunk(0, "fresh content arrives")])
    assert api.search("fresh")[0].chunk_id == "d1_chunk_0"
    worker.delete_by_document("d1")
    assert api.search("fresh") == []


def test_concurrent_writers_do_not_lose_updates(env, store):
    indexes = [BM25Index(store, refresh_interval=0) for _ in range(4)]
    errors = []

    def write(i):
        try:
            for n in range(3):
                indexes[i].add_documents([chunk(0, f"unique token{i}x{n} words", doc=f"doc{i}_{n}")])  # distinct documents
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert BM25Index(store, refresh_interval=0).chunk_count == 12
