"""Run the RAG evaluation.

    python -m evals.run                         # offline: deterministic, no network, no API keys (CI)
    python -m evals.run --llm live --embedding openai --judge llm   # real models (costs money)

Pipeline under test = the production code path: documents are accepted through
``UploadService`` and indexed by the durable ingestion job, questions go through
the real LangGraph CRAG pipeline (grading, corrective retries, citations).  Only
the *models* are swapped in offline mode (hashing embedder + extractive LLM), see
evals/README.md for what that does and does not measure.
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from evals import metrics as M

EVALS_DIR = Path(__file__).parent
DEFAULT_DATASET = EVALS_DIR / "dataset.jsonl"
KS = (1, 3, 5, 10)


def load_dataset(path: Path = DEFAULT_DATASET) -> List[Dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows


def dataset_fingerprint(path: Path = DEFAULT_DATASET) -> str:
    """Content hash that ignores line endings (a CRLF checkout must not look like a changed dataset)."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def configure_environment(workdir: Path, *, embedding: str, reranker: bool) -> Dict[str, Optional[str]]:
    """Point the app at an isolated, throw-away environment for this run.

    Returns the previous values of every variable touched so the caller can restore them.
    """
    values = {
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite:///{(workdir / 'eval.db').as_posix()}",
        "UPLOAD_DIR": str(workdir / "uploads"),
        "BM25_INDEX_PATH": str(workdir / "bm25"),
        "UPLOAD_TMP_DIR": str(workdir),
        "QDRANT_URL": ":memory:",
        "EMBEDDING_PROVIDER": embedding,
        "RERANKER_ENABLED": "true" if reranker else "false",
        "CACHE_ENABLED": "false",  # caches would make results depend on question order
        "JOB_QUEUE_BACKEND": "inline",
        "INGEST_RETRY_INTERVALS": "0,0,0",
        "WARMUP_ON_STARTUP": "false",
        "SECRET_KEY": "evaluation-only-secret-key-0123456789abcdef",
        "REQUEST_MAX_LLM_CALLS": "20",
        "REQUEST_MAX_TOKENS": "0",
        "REQUEST_MAX_COST_USD": "0",
    }
    previous = {key: os.environ.get(key) for key in [*values, "REDIS_URL"]}
    os.environ.update(values)
    os.environ.pop("REDIS_URL", None)
    from app.config import get_settings
    from app.core.cache import reset_caches
    from app.core.singleton import reset_all_singletons

    reset_all_singletons()
    get_settings.cache_clear()
    reset_caches()
    return previous


def restore_environment(previous: Dict[str, Optional[str]]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    from app.config import get_settings
    from app.core.cache import reset_caches
    from app.core.singleton import reset_all_singletons

    reset_all_singletons()
    get_settings.cache_clear()
    reset_caches()


def ingest_corpus(workdir: Path, timeout: float = 300.0) -> int:
    """Index the corpus through the same upload -> durable job path as production."""
    from app.db.migrate import upgrade_to_head
    from app.services.upload_service import get_upload_service, sha256_of
    from app.storage.document_store import get_document_store
    from evals.corpus_builder import build_corpus

    upgrade_to_head()
    files = build_corpus(workdir / "corpus")
    service, doc_ids = get_upload_service(), []
    for path in files:
        accepted = service.accept(str(path), path.name, None, path.stat().st_size, sha256_of(str(path)))
        doc_ids.append(accepted.document_id)
    store, deadline = get_document_store(), time.time() + timeout
    while time.time() < deadline:
        statuses = [store.get_record(d).status for d in doc_ids]
        if all(s in ("indexed", "error") for s in statuses):
            break
        time.sleep(0.1)
    failed = [store.get_record(d).original_name for d in doc_ids if store.get_record(d).status != "indexed"]
    if failed:
        raise RuntimeError(f"corpus documents failed to index: {failed}")
    return len(doc_ids)


def _chunk_dict(chunk) -> Dict[str, Any]:
    pages = chunk.metadata.get("pages") or ([chunk.page_number] if chunk.page_number else [])
    return {"document": chunk.document_name, "text": chunk.text, "page": chunk.page_number, "pages": pages}


def evaluate_question(row: Dict[str, Any], graph, retriever, top_k: int, judge=None) -> Dict[str, Any]:
    from app.core.budget import clear_budget, start_budget
    from app.core.tracing import clear_trace, start_trace
    from app.rag.context import select_context

    question = row["question"]
    trace = start_trace("eval")
    start_budget()
    started = time.perf_counter()
    try:
        ranked = retriever.search(question, top_k=top_k)
        retrieval_ms = trace.stage_seconds.get("retrieval", 0.0) * 1000
        result = graph.invoke(question)
    finally:
        latency_ms = (time.perf_counter() - started) * 1000
        summary = trace.summary()
        clear_trace()
        clear_budget()

    answer = result.get("answer") or ""
    citations = [c.model_dump() for c in (result.get("citations") or [])]
    final_docs = result.get("reranked_documents") or []
    context_items = select_context(final_docs)
    context_chunks = [_chunk_dict(i.chunk) for i in context_items]
    context_text = "\n".join(i.text for i in context_items)
    evidence = row["evidence"]

    record: Dict[str, Any] = {
        "id": row["id"],
        "category": row["category"],
        "question": question,
        "answerable": row["answerable"],
        "must_not_include": row["must_not_include"],
        "answer_text": answer,
        "abstained": M.is_abstention(answer),
        "returned_citations": [{"document": c["document_name"], "page": c["page_number"], "pages": c.get("pages")} for c in citations],
        "retrieval": M.retrieval_scores([_chunk_dict(c) for c in ranked], evidence, KS) if evidence else {f"{p}@{k}": 0.0 for k in KS for p in ("hit", "recall")} | {"rr": 0.0},
        "chunk_page_accuracy": M.chunk_page_accuracy([_chunk_dict(c) for c in ranked], evidence),
        "context_recall": M.context_recall(context_chunks, evidence),
        "citations": M.citation_scores(citations, row["expected_citations"]),
        "answer": M.answer_scores(answer, row["must_include"], row["must_not_include"]),
        "groundedness": M.groundedness(answer, context_text),
        "latency_ms": round(latency_ms, 1),
        "retrieval_ms": round(retrieval_ms, 1),
        "tokens": summary["tokens"]["total"],
        "estimated_cost_usd": summary["estimated_cost_usd"],
    }
    if judge is not None and answer and not record["abstained"]:
        record["faithfulness_llm"] = judge(question, answer, context_text)
    return record


def run_evaluation(
    *,
    llm: str = "offline",
    embedding: str = "hashing",
    reranker: bool = False,
    judge: str = "none",
    dataset: Path = DEFAULT_DATASET,
    top_k: int = 10,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    import logging

    logging.getLogger("crag").setLevel(logging.ERROR)  # the pipeline logs every step at INFO
    rows = load_dataset(dataset)[:limit]
    with tempfile.TemporaryDirectory(prefix="crag-eval-", ignore_cleanup_errors=True) as tmp:
        workdir = Path(tmp)
        previous_env = configure_environment(workdir, embedding=embedding, reranker=reranker)
        try:
            return _run(rows, workdir, llm=llm, judge=judge, reranker=reranker, embedding=embedding, dataset=dataset, top_k=top_k)
        finally:
            restore_environment(previous_env)  # also releases SQLite handles before the temp dir is deleted


def _run(rows, workdir, *, llm, judge, reranker, embedding, dataset, top_k) -> Dict[str, Any]:
    documents = ingest_corpus(workdir)

    from app.rag.graph import get_crag_graph
    from app.rag.models import InstrumentedLLM, get_llm_provider
    from app.retrieval.hybrid import get_hybrid_retriever

    if llm == "offline":
        from evals.offline_llm import ExtractiveLLM

        get_llm_provider.override(InstrumentedLLM(ExtractiveLLM()))
    graph, retriever = get_crag_graph(), get_hybrid_retriever()

    judge_fn = None
    if judge == "llm":
        from evals.judge import make_llm_judge

        judge_fn = make_llm_judge(get_llm_provider())

    records = [evaluate_question(row, graph, retriever, top_k, judge_fn) for row in rows]

    from app.storage.vector_store import get_vector_store

    chunks = get_vector_store().count

    by_category = {}
    for category in sorted({r["category"] for r in records}):
        by_category[category] = {"n": sum(1 for r in records if r["category"] == category), **M.aggregate([r for r in records if r["category"] == category], KS)}
    return {
        "meta": {
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": f"{llm}-{embedding}" + ("-rerank" if reranker else ""),
            "llm": llm,
            "embedding": embedding,
            "reranker": reranker,
            "judge": judge,
            "dataset": dataset.name,
            "dataset_fingerprint": dataset_fingerprint(dataset),
            "questions": len(records),
            "answerable": sum(1 for r in records if r["answerable"]),
            "documents": documents,
            "chunks": chunks,
            "top_k": top_k,
        },
        "metrics": M.aggregate(records, KS),
        "by_category": by_category,
        "operational": M.operational(records),
        "questions": records,
    }


def format_report(results: Dict[str, Any]) -> str:
    meta, metrics = results["meta"], results["metrics"]
    lines = [
        f"RAG evaluation  mode={meta['mode']}  questions={meta['questions']} ({meta['answerable']} answerable)  "
        f"documents={meta['documents']}  chunks={meta['chunks']}",
        "-" * 78,
    ]
    for name, value in metrics.items():
        lines.append(f"  {name:<34} {'n/a' if value is None else f'{value:.4f}'}")
    ops = results["operational"]
    lines += ["-" * 78, f"  latency p50/p95 (ms): {ops['latency_ms_p50']} / {ops['latency_ms_p95']}   tokens: {ops['total_tokens']}   est. cost (USD): {ops['estimated_cost_usd']}"]
    weakest = sorted((r for r in results["questions"] if r["answerable"]), key=lambda r: (r["retrieval"]["hit@5"], r["answer"]["accurate"]))[:5]
    lines.append("  weakest questions: " + ", ".join(f"{r['id']}[{r['category']}]" for r in weakest if r["retrieval"]["hit@5"] == 0 or not r["answer"]["accurate"]) or "none")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--llm", choices=["offline", "live"], default="offline")
    parser.add_argument("--embedding", choices=["hashing", "local", "openai"], default="hashing")
    parser.add_argument("--reranker", action="store_true", help="enable the cross-encoder reranker (needs requirements/ml.lock)")
    parser.add_argument("--judge", choices=["none", "llm"], default="none", help="LLM-as-judge faithfulness (live only)")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--out", type=Path, default=EVALS_DIR / "results")
    args = parser.parse_args(argv)

    if args.llm == "offline":
        os.environ["CRAG_ENV_FILE"] = ""  # hermetic: never read backend/.env in offline mode
        os.environ.setdefault("OPENAI_API_KEY", "sk-offline-evaluation-placeholder")
    if args.judge == "llm" and args.llm != "live":
        parser.error("--judge llm requires --llm live")

    results = run_evaluation(llm=args.llm, embedding=args.embedding, reranker=args.reranker, judge=args.judge, dataset=args.dataset, top_k=args.top_k, limit=args.limit)
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in (f"{stamp}-{results['meta']['mode']}.json", "latest.json"):
        (args.out / name).write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(format_report(results))
    print(f"\nresults written to {args.out / 'latest.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
