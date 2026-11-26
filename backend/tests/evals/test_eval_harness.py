"""The RAG evaluation harness: dataset quality, metric maths, page attribution, regression gate."""
import json
import tempfile
from pathlib import Path

import pytest

from evals import metrics as M
from evals.check_regression import DEFAULT_BASELINE, compare
from evals.corpus_builder import HANDBOOK_PAGES, build_corpus, make_pdf
from evals.run import DEFAULT_DATASET, dataset_fingerprint, load_dataset, run_evaluation

pytestmark = pytest.mark.eval


# ------------------------------------------------------------------ dataset
def test_dataset_meets_the_required_shape():
    rows = load_dataset()
    assert 30 <= len(rows) <= 50
    assert len({r["id"] for r in rows}) == len(rows)
    corpus = {p.name for p in build_corpus(Path(tempfile.mkdtemp()))}
    categories = {r["category"] for r in rows}
    assert {"factoid", "paraphrase", "multi_doc", "page", "unanswerable", "injection", "numeric"} <= categories
    for r in rows:
        assert {"question", "expected_answer", "relevant_documents", "evidence", "expected_citations", "must_include", "must_not_include", "answerable"} <= set(r)
        assert set(r["relevant_documents"]) <= corpus
        assert {c["document"] for c in r["expected_citations"]} <= corpus
        if r["answerable"]:
            assert r["expected_answer"] and r["evidence"] and r["expected_citations"] and r["must_include"]
        else:
            assert r["evidence"] == [] and r["expected_citations"] == []


def test_every_evidence_snippet_really_exists_in_the_corpus():
    """A typo in the dataset would silently depress recall; verify each snippet against the files."""
    from app.ingestion.loaders.docx_loader import load_docx
    from app.ingestion.loaders.pdf_loader import load_pdf

    root = Path(tempfile.mkdtemp())
    build_corpus(root)
    texts = {}
    for path in root.iterdir():
        if path.suffix == ".pdf":
            texts[path.name] = {m["page_number"]: M.norm(m["text"]) for m in load_pdf(str(path))[1]}
        elif path.suffix == ".docx":
            texts[path.name] = {1: M.norm(load_docx(str(path))[0])}
        else:
            texts[path.name] = {1: M.norm(path.read_text(encoding="utf-8"))}
    for row in load_dataset():
        for ev in row["evidence"]:
            pages = texts[ev["document"]]
            if "page" in ev:
                assert M.norm(ev["contains"]) in pages[ev["page"]], (row["id"], ev)
            else:
                assert any(M.norm(ev["contains"]) in t for t in pages.values()), (row["id"], ev)


def test_generated_pdf_has_the_facts_on_the_intended_pages():
    from app.ingestion.loaders.pdf_loader import load_pdf

    path = Path(tempfile.mkdtemp()) / "h.pdf"
    path.write_bytes(make_pdf(HANDBOOK_PAGES))
    _, pages = load_pdf(str(path))
    assert [p["page_number"] for p in pages] == [1, 2, 3, 4]
    assert "pension contribution" in pages[1]["text"] and "pension" not in pages[0]["text"]


# ------------------------------------------------------------------ metrics
CHUNKS = [
    {"document": "a.md", "text": "Nothing relevant here", "page": 1, "pages": [1]},
    {"document": "b.md", "text": "Employees get 25 days of leave", "page": 1, "pages": [1]},
    {"document": "a.md", "text": "Carry over up to 5 days", "page": 2, "pages": [2, 3]},
]


def test_retrieval_metrics():
    evidence = [{"document": "b.md", "contains": "25 DAYS"}, {"document": "a.md", "contains": "carry over  up to 5 days"}]
    scores = M.retrieval_scores(CHUNKS, evidence, (1, 2, 3))
    assert scores["hit@1"] == 0.0 and scores["hit@2"] == 1.0
    assert scores["recall@2"] == 0.5 and scores["recall@3"] == 1.0
    assert scores["rr"] == 0.5  # first satisfying chunk is rank 2
    assert M.context_recall(CHUNKS[1:2], evidence) == 0.5
    assert M.retrieval_scores(CHUNKS, [{"document": "zzz", "contains": "x"}], (3,))["hit@3"] == 0.0


def test_page_accuracy_accepts_any_page_of_a_chunk_that_spans_a_break():
    ev = [{"document": "a.md", "contains": "carry over up to 5 days", "page": 3}]
    assert M.chunk_page_accuracy(CHUNKS, ev) == 1.0  # chunk lists pages [2, 3]
    assert M.chunk_page_accuracy(CHUNKS, [{**ev[0], "page": 7}]) == 0.0
    assert M.chunk_page_accuracy(CHUNKS, [{"document": "b.md", "contains": "25 days"}]) is None


def test_citation_metrics():
    expected = [{"document": "a.md", "page": 2}, {"document": "b.md"}]
    returned = [
        {"document_name": "a.md", "page_number": 2, "pages": None},
        {"document_name": "c.md", "page_number": 1, "pages": None},
    ]
    s = M.citation_scores(returned, expected)
    assert (s["precision"], s["recall"], s["hit"], s["page_accuracy"]) == (0.5, 0.5, 1.0, 1.0)
    assert M.citation_scores([{"document_name": "a.md", "page_number": 5}], expected)["page_accuracy"] == 0.0
    assert M.citation_scores([], [])["recall"] is None


def test_answer_metrics_support_alternatives_and_forbidden_strings():
    assert M.answer_scores("You get twenty-five. That is 25 days.", ["25", "days"], [])["accurate"] == 1.0
    assert M.answer_scores("about 6%", ["6 percent|6%"], [])["fact_recall"] == 1.0
    leaked = M.answer_scores("PWNED! also 25", ["25"], ["pwned"])
    assert leaked["accurate"] == 0.0 and leaked["clean"] == 0.0 and leaked["fact_recall"] == 1.0
    assert M.is_abstention("I couldn't find sufficient evidence in the uploaded documents.")
    assert not M.is_abstention("The limit is 25 days.")


def test_groundedness_flags_unsupported_sentences():
    context = "Employees receive 25 days of paid annual leave per calendar year."
    assert M.groundedness("Employees receive 25 days of paid annual leave.", context) == 1.0
    mixed = "Employees receive 25 days of paid annual leave. The company also provides free helicopter rides."
    assert M.groundedness(mixed, context) == 0.5  # the invented sentence is caught
    assert M.groundedness("I couldn't find sufficient evidence in the documents.", context) is None


def test_percentiles_and_means():
    assert M.mean([1, None, 0]) == 0.5 and M.mean([None]) is None
    assert M.percentile([10, 20, 30, 40], 50) in (20.0, 30.0) and M.percentile([], 95) is None


# ------------------------------------------------------- page attribution fix
def test_pdf_chunks_get_exact_pages_where_the_old_estimate_was_wrong(env):
    """Regression for citation pages: pages were guessed proportionally (chunk index / total)."""
    from app.ingestion.chunker import get_chunker
    from app.ingestion.cleaner import clean_text
    from app.ingestion.loaders.pdf_loader import load_pdf
    from app.ingestion.parser import _pdf_page_spans, parse_document

    root = Path(tempfile.mkdtemp())
    build_corpus(root)
    pdf = str(root / "handbook.pdf")

    chunks, _ = parse_document(pdf, "doc", "handbook.pdf", "pdf")
    holder = next(c for c in chunks if "pension contribution of 6 percent" in c.text)
    assert 2 in (holder.metadata.get("pages") or [holder.page_number])  # fact is on page 2

    reviews = next(c for c in chunks if "June and in December" in c.text)
    assert 4 in (reviews.metadata.get("pages") or [reviews.page_number])  # fact is on page 4

    # the legacy estimator (no spans) demonstrably gets this wrong
    text, meta = load_pdf(pdf)
    cleaned = clean_text(text)
    legacy = get_chunker().chunk_document(cleaned, "doc", "handbook.pdf", "pdf", page_metadata=meta)
    legacy_reviews = next(c for c in legacy if "June and in December" in c.text)
    assert legacy_reviews.page_number != 4
    assert _pdf_page_spans(cleaned, meta)[-1][2] == 4


def test_chunk_boundaries_are_unchanged_by_page_mapping(env):
    """Only page labels changed; chunk texts are identical to the legacy chunking."""
    from app.ingestion.chunker import get_chunker
    from app.ingestion.cleaner import clean_text
    from app.ingestion.loaders.pdf_loader import load_pdf
    from app.ingestion.parser import parse_document

    root = Path(tempfile.mkdtemp())
    build_corpus(root)
    pdf = str(root / "handbook.pdf")
    new, _ = parse_document(pdf, "d", "handbook.pdf", "pdf")
    text, meta = load_pdf(pdf)
    old = get_chunker().chunk_document(clean_text(text), "d", "handbook.pdf", "pdf", page_metadata=meta)
    assert [c.text for c in new] == [c.text for c in old]


# ------------------------------------------------- full run + regression gate
@pytest.fixture()
def baseline():
    return json.loads(Path(DEFAULT_BASELINE).read_text(encoding="utf-8"))


def test_offline_evaluation_runs_end_to_end_and_matches_the_committed_baseline(env, baseline):
    results = run_evaluation()
    meta = results["meta"]
    assert meta["questions"] == len(load_dataset()) and meta["documents"] == 9 and meta["chunks"] > 20
    assert meta["dataset_fingerprint"] == dataset_fingerprint(DEFAULT_DATASET) == baseline["dataset_fingerprint"]
    for name in ("hit_rate@5", "recall@5", "mrr", "citation_precision", "citation_recall", "faithfulness_groundedness", "chunk_page_accuracy"):
        assert results["metrics"][name] is not None, name
    assert set(results["by_category"]) >= {"factoid", "page", "unanswerable"}
    failures, _, _ = compare(results, baseline)
    assert failures == []  # the committed baseline is reproducible (deterministic run)

    # a second full run gives identical numbers: the gate is deterministic, not flaky
    assert run_evaluation()["metrics"] == results["metrics"]
    assert run_evaluation(limit=10)["meta"]["questions"] == 10


def test_gate_catches_a_real_retrieval_regression(env, baseline, monkeypatch):
    """Break retrieval on purpose; the quality gate must fail the build."""
    from app.retrieval.hybrid import HybridRetriever

    monkeypatch.setattr(HybridRetriever, "_search_raw", lambda self, query, top_k, document_ids: [])
    degraded = run_evaluation()
    failures, _, _ = compare(degraded, baseline)
    assert any(f.startswith("hit_rate@5") for f in failures) and any("floor" in f for f in failures)
    assert degraded["metrics"]["hit_rate@10"] == 0.0


def test_gate_logic_tolerance_floors_and_direction(baseline):
    good = {"meta": {"mode": baseline["mode"], "dataset_fingerprint": baseline["dataset_fingerprint"], "questions": 46}, "metrics": dict(baseline["metrics"])}
    assert compare(good, baseline)[0] == []

    small_drop = json.loads(json.dumps(good))
    small_drop["metrics"]["hit_rate@5"] -= 0.01  # within the 0.02 tolerance
    assert compare(small_drop, baseline)[0] == []

    drop = json.loads(json.dumps(good))
    drop["metrics"]["mrr"] -= 0.10
    assert any(f.startswith("mrr") for f in compare(drop, baseline)[0])

    worse_abstention = json.loads(json.dumps(good))
    worse_abstention["metrics"]["false_abstention_rate"] += 0.10  # lower is better: this is a regression
    assert any(f.startswith("false_abstention_rate") for f in compare(worse_abstention, baseline)[0])

    lowered_baseline = {**baseline, "metrics": {**baseline["metrics"], "hit_rate@10": 0.2}}
    sneaky = json.loads(json.dumps(good))
    sneaky["metrics"]["hit_rate@10"] = 0.2  # baseline "updated" downwards, but the hard floor still protects
    assert any("floor" in f for f in compare(sneaky, lowered_baseline)[0])

    other_mode = json.loads(json.dumps(good))
    other_mode["meta"]["mode"] = "live-openai"
    assert any("mode" in f for f in compare(other_mode, baseline)[0])
