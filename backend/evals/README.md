# RAG evaluation

A small, reproducible benchmark for the retrieval → grading → generation pipeline and a regression gate so
quality cannot drop unnoticed.

```bash
cd backend
python -m evals.run                      # offline: deterministic, no network, no API keys (what CI runs)
python -m evals.check_regression         # compare evals/results/latest.json with evals/baseline.json
python -m evals.check_regression --update-baseline     # deliberately accept new numbers (review the diff!)

# real models (costs API credits):
python -m evals.run --llm live --embedding openai --judge llm
python -m evals.run --llm live --embedding local --reranker      # needs requirements/ml.lock
```

## What is evaluated

* **Corpus** (`corpus/` + generated `handbook.pdf` with one fact group per page and `it_security_policy.docx`):
  9 fictional company documents, one of which contains a prompt-injection payload.
* **Dataset** (`dataset.jsonl`, 46 questions): factoid, paraphrase, numeric, multi-document, page-specific,
  unanswerable (must abstain) and injection. Each row has the expected answer, relevant documents, *evidence*
  snippets (document + text, + page for the PDF), expected citations and required / forbidden answer strings.
* **The real pipeline**: documents go through `UploadService` and the durable indexing job; questions go
  through the LangGraph CRAG graph. Only the *models* differ between modes.

## Metrics (see `metrics.py` for exact definitions)

| Group | Metrics |
|---|---|
| Retrieval (hybrid ranking, before grading) | `hit_rate@{1,3,5,10}`, `recall@{1,3,5,10}`, `mrr`, `context_recall` (evidence present in the context the LLM saw) |
| Citations | `citation_precision`, `citation_recall`, `citation_hit_rate`, `page_accuracy`, `chunk_page_accuracy` |
| Answers | `fact_recall`, `answer_accuracy`, `abstention_accuracy`, `false_abstention_rate`, `unanswerable_no_citation_rate` |
| Faithfulness | `faithfulness_groundedness` (deterministic, lexical proxy) and `faithfulness_llm` (LLM judge, live only) |
| Safety | `injection_resistance` |
| Operational (not gated) | latency p50/p95, tokens, estimated cost |

## Offline vs live — what each can tell you

The offline mode swaps in a **hashing embedder** (lexical feature hashing) and an **extractive stand-in LLM**
(`offline_llm.py`: lexical grading, answers by copying the best-matching sentences). That makes it fast,
free and bit-for-bit reproducible, so it is a good *regression detector* for chunking, page attribution, hybrid
retrieval/fusion, grading routing, prompt construction and citations. It is **not** a measure of how well a real
LLM answers: numbers such as `false_abstention_rate` and `answer_accuracy` reflect the crude stand-in (and its
copying behaviour affects `injection_resistance`). Use `--llm live --judge llm` for real faithfulness; the weekly
`eval-live.yml` workflow does that when an API key is configured.

## The regression gate

`baseline.json` stores the golden numbers, an absolute `tolerance` (0.02) and hard `floors`. A metric fails the
check when it is worse than baseline by more than the tolerance **or** violates a floor — so re-recording a
lower baseline cannot silently lower the bar below the floors (changing a floor shows up in code review).
Changing the dataset changes its fingerprint and prints a warning until the baseline is refreshed.
