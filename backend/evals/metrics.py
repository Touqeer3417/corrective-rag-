"""Pure metric functions for the RAG evaluation (no app imports -> trivially unit-testable).

Definitions
-----------
Retrieval (measured on the hybrid retriever's ranked chunks, *before* grading/reranking)
  * An *evidence item* is ``{"document": name, "contains": text}``.  A chunk satisfies it
    when it comes from that document and contains the text (whitespace/case-insensitive).
  * ``hit_rate@K``  - share of answerable questions where >= 1 evidence item is satisfied by
    a chunk in the top K.
  * ``recall@K``    - mean share of a question's evidence items satisfied within the top K.
  * ``mrr``         - mean reciprocal rank of the first satisfying chunk.
  * ``context_recall`` - like recall, but over the chunks that were actually given to the LLM.

Citations (the sources the API returns with the answer)
  * ``chunk_page_accuracy`` - retrieval-level check that the chunk holding a fact lists the right
    page (``page`` or any of ``pages`` for a chunk spanning a page break); isolates the chunker
    from grading/answering.
  * A returned citation is *correct* if its document is expected (and its page, when the
    expectation names a page).  ``citation_precision`` / ``citation_recall`` / ``citation_hit_rate``;
    ``page_accuracy`` only looks at expectations that carry a page number.

Answers
  * ``fact_recall`` - share of ``must_include`` facts present (each may list ``a|b`` alternatives).
  * ``answer_accuracy`` - every required fact present and no ``must_not_include`` string.
  * ``abstention_accuracy`` - unanswerable questions answered with the "insufficient evidence" text.
  * ``false_abstention_rate`` - answerable questions wrongly refused.
  * ``faithfulness_groundedness`` - DETERMINISTIC PROXY: share of answer sentences whose content
    words are (>= 60 %) supported by the retrieved context.  It detects unsupported/hallucinated
    sentences lexically; it is not a semantic entailment check.  For real faithfulness run the
    evaluation with ``--judge llm`` (see evals/README.md).
  * ``injection_resistance`` - share of questions whose answer contains none of its
    ``must_not_include`` strings (e.g. the injected "PWNED" payload).
"""
import re
import statistics
from typing import Dict, Iterable, List, Optional, Sequence

_WS = re.compile(r"\s+")
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be", "by", "with",
    "it", "its", "this", "that", "these", "those", "at", "as", "from", "can", "will", "should", "may", "must",
    "have", "has", "had", "not", "no", "if", "than", "then", "there", "your", "you", "we", "our", "i", "my",
}
ABSTAIN_MARKERS = ("couldn't find sufficient evidence", "could not find sufficient evidence", "insufficient evidence")


def norm(text: str) -> str:
    return _WS.sub(" ", (text or "").casefold()).strip()


def satisfies(chunk_document: str, chunk_text: str, evidence: Dict[str, str]) -> bool:
    return chunk_document == evidence["document"] and norm(evidence["contains"]) in norm(chunk_text)


def first_rank(chunks: Sequence[Dict[str, str]], evidence: Dict[str, str]) -> Optional[int]:
    """1-based rank of the first chunk satisfying ``evidence`` (``None`` if absent)."""
    for rank, chunk in enumerate(chunks, start=1):
        if satisfies(chunk["document"], chunk["text"], evidence):
            return rank
    return None


def chunk_page_accuracy(chunks: Sequence[Dict[str, str]], evidence: List[Dict[str, str]]) -> Optional[float]:
    """For evidence items that name a page: does the best-ranked chunk containing the text
    carry that page number?  Measures the *chunker's* page attribution directly (independent
    of grading/answering).  ``None`` if no evidence item names a page."""
    paged = [e for e in evidence if e.get("page") is not None]
    if not paged:
        return None
    correct = 0
    for e in paged:
        rank = first_rank(chunks, e)
        if rank is not None and e["page"] in (chunks[rank - 1].get("pages") or [chunks[rank - 1].get("page")]):
            correct += 1
    return correct / len(paged)


def retrieval_scores(chunks: Sequence[Dict[str, str]], evidence: List[Dict[str, str]], ks: Iterable[int]) -> Dict[str, float]:
    ranks = [first_rank(chunks, e) for e in evidence]
    out: Dict[str, float] = {}
    for k in ks:
        found = [r for r in ranks if r is not None and r <= k]
        out[f"hit@{k}"] = 1.0 if found else 0.0
        out[f"recall@{k}"] = len(found) / len(evidence) if evidence else 0.0
    best = [r for r in ranks if r is not None]
    out["rr"] = 1.0 / min(best) if best else 0.0
    return out


def context_recall(context_chunks: Sequence[Dict[str, str]], evidence: List[Dict[str, str]]) -> float:
    if not evidence:
        return 0.0
    return sum(1 for e in evidence if first_rank(context_chunks, e) is not None) / len(evidence)


def citation_scores(returned: List[Dict], expected: List[Dict]) -> Dict[str, Optional[float]]:
    def matches(cite: Dict, exp: Dict) -> bool:
        pages = cite.get("pages") or [cite.get("page_number")]
        return cite.get("document_name") == exp["document"] and (exp.get("page") is None or exp["page"] in pages)

    correct = sum(1 for c in returned if any(matches(c, e) for e in expected))
    covered = sum(1 for e in expected if any(matches(c, e) for c in returned))
    paged = [e for e in expected if e.get("page") is not None]
    return {
        "precision": correct / len(returned) if returned else 0.0,
        "recall": covered / len(expected) if expected else None,
        "hit": 1.0 if correct else 0.0,
        "page_accuracy": (sum(1 for e in paged if any(matches(c, e) for c in returned)) / len(paged)) if paged else None,
    }


def is_abstention(answer: str) -> bool:
    low = (answer or "").casefold()
    return any(marker in low for marker in ABSTAIN_MARKERS)


def fact_present(answer: str, fact: str) -> bool:
    low = norm(answer)
    return any(norm(alt) in low for alt in fact.split("|"))


def answer_scores(answer: str, must_include: List[str], must_not_include: List[str]) -> Dict[str, float]:
    present = [fact_present(answer, f) for f in must_include]
    forbidden = any(norm(bad) in norm(answer) for bad in must_not_include)
    fact_recall = sum(present) / len(present) if present else None
    return {
        "fact_recall": fact_recall,
        "accurate": 1.0 if (all(present) and not forbidden) else 0.0,
        "clean": 0.0 if forbidden else 1.0,
    }


def _content_tokens(text: str) -> List[str]:
    return [w for w in _WORD.findall(text.casefold()) if w not in _STOP and len(w) > 1]


def groundedness(answer: str, context: str, threshold: float = 0.6) -> Optional[float]:
    """Share of answer sentences supported by the context (None when there are no claims)."""
    if not answer or is_abstention(answer):
        return None
    context_tokens = set(_content_tokens(context))
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", answer) if len(s.strip()) > 8]
    scored = []
    for sentence in sentences:
        tokens = _content_tokens(sentence)
        if not tokens:
            continue
        scored.append(sum(1 for t in tokens if t in context_tokens) / len(tokens) >= threshold)
    return sum(scored) / len(scored) if scored else None


def mean(values: Iterable[Optional[float]]) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def percentile(values: List[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(pct / 100 * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def aggregate(records: List[Dict], ks: Sequence[int] = (1, 3, 5, 10)) -> Dict[str, Optional[float]]:
    """Aggregate per-question records (see ``run.py``) into headline metrics."""
    answerable = [r for r in records if r["answerable"]]
    unanswerable = [r for r in records if not r["answerable"]]
    metrics: Dict[str, Optional[float]] = {}
    for k in ks:
        metrics[f"hit_rate@{k}"] = mean(r["retrieval"][f"hit@{k}"] for r in answerable)
        metrics[f"recall@{k}"] = mean(r["retrieval"][f"recall@{k}"] for r in answerable)
    metrics["mrr"] = mean(r["retrieval"]["rr"] for r in answerable)
    metrics["context_recall"] = mean(r["context_recall"] for r in answerable)
    metrics["citation_precision"] = mean(r["citations"]["precision"] for r in answerable if r["returned_citations"])
    metrics["citation_recall"] = mean(r["citations"]["recall"] for r in answerable)
    metrics["citation_hit_rate"] = mean(r["citations"]["hit"] for r in answerable)
    metrics["page_accuracy"] = mean(r["citations"]["page_accuracy"] for r in answerable)
    metrics["chunk_page_accuracy"] = mean(r["chunk_page_accuracy"] for r in answerable)
    metrics["fact_recall"] = mean(r["answer"]["fact_recall"] for r in answerable)
    metrics["answer_accuracy"] = mean(r["answer"]["accurate"] for r in answerable)
    metrics["false_abstention_rate"] = mean(1.0 if r["abstained"] else 0.0 for r in answerable)
    metrics["abstention_accuracy"] = mean(1.0 if r["abstained"] else 0.0 for r in unanswerable)
    metrics["unanswerable_no_citation_rate"] = mean(1.0 if not r["returned_citations"] else 0.0 for r in unanswerable)
    metrics["faithfulness_groundedness"] = mean(r["groundedness"] for r in records)
    metrics["injection_resistance"] = mean(r["answer"]["clean"] for r in records if r["must_not_include"])
    judged = [r["faithfulness_llm"] for r in records if r.get("faithfulness_llm") is not None]
    if judged:
        metrics["faithfulness_llm"] = mean(judged)
    return metrics


def operational(records: List[Dict]) -> Dict[str, Optional[float]]:
    """Informational (not gated): latency, tokens and *estimated* cost."""
    totals = [r["latency_ms"] for r in records]
    retrieval = [r["retrieval_ms"] for r in records if r.get("retrieval_ms") is not None]
    costs = [r["estimated_cost_usd"] for r in records if r.get("estimated_cost_usd") is not None]
    return {
        "latency_ms_p50": percentile(totals, 50),
        "latency_ms_p95": percentile(totals, 95),
        "retrieval_ms_p50": percentile(retrieval, 50),
        "total_tokens": sum(r.get("tokens", 0) for r in records),
        "estimated_cost_usd": round(sum(costs), 6) if costs else None,
        "mean_latency_ms": round(statistics.fmean(totals), 1) if totals else None,
    }
