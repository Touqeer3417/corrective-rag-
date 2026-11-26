"""Fail the build when RAG quality drops.

    python -m evals.run                    # writes evals/results/latest.json
    python -m evals.check_regression       # compares against evals/baseline.json, exit 1 on regression
    python -m evals.check_regression --update-baseline   # deliberately accept the new numbers

A metric regresses when it is worse than its baseline by more than ``tolerance``
(absolute), OR violates a hard ``floor`` (a minimum that holds even if someone
"updates" the baseline downwards - lowering a floor requires editing it explicitly
in the baseline file, which shows up in code review).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

EVALS_DIR = Path(__file__).parent
DEFAULT_BASELINE = EVALS_DIR / "baseline.json"
DEFAULT_RESULTS = EVALS_DIR / "results" / "latest.json"


def compare(results: Dict[str, Any], baseline: Dict[str, Any]) -> Tuple[List[str], List[str], List[str]]:
    """Return ``(failures, warnings, report_lines)``."""
    failures: List[str] = []
    warnings: List[str] = []
    lines: List[str] = []
    tolerance = float(baseline.get("tolerance", 0.02))
    lower_is_better = set(baseline.get("lower_is_better", []))
    floors: Dict[str, float] = baseline.get("floors", {})
    metrics: Dict[str, Optional[float]] = results["metrics"]

    if results["meta"].get("dataset_fingerprint") != baseline.get("dataset_fingerprint"):
        warnings.append("dataset changed since the baseline was recorded; refresh it with --update-baseline after review")
    if results["meta"].get("mode") != baseline.get("mode"):
        failures.append(f"results mode '{results['meta'].get('mode')}' != baseline mode '{baseline.get('mode')}'")

    for name, expected in baseline["metrics"].items():
        actual = metrics.get(name)
        if actual is None:
            failures.append(f"{name}: missing from results")
            continue
        delta = actual - expected
        worse = (-delta if name not in lower_is_better else delta)
        status = "ok"
        if worse > tolerance:
            status = "REGRESSION"
            failures.append(f"{name}: {actual:.4f} vs baseline {expected:.4f} (worse by {worse:.4f} > tolerance {tolerance})")
        elif worse < -tolerance:
            status = "improved"
        floor = floors.get(name)
        if floor is not None:
            violated = actual > floor if name in lower_is_better else actual < floor
            if violated:
                status = "BELOW FLOOR"
                failures.append(f"{name}: {actual:.4f} violates the hard {'ceiling' if name in lower_is_better else 'floor'} {floor}")
        lines.append(f"  {name:<32} {actual:>8.4f}  baseline {expected:>8.4f}  {delta:+.4f}  {status}")
    return failures, warnings, lines


def build_baseline(results: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    gated = ["hit_rate@1", "hit_rate@3", "hit_rate@5", "hit_rate@10", "recall@5", "mrr", "context_recall",
             "citation_precision", "citation_recall", "page_accuracy", "chunk_page_accuracy", "fact_recall",
             "answer_accuracy", "abstention_accuracy", "false_abstention_rate", "unanswerable_no_citation_rate",
             "faithfulness_groundedness", "injection_resistance"]
    meta = results["meta"]
    return {
        "_comment": "Golden numbers for the OFFLINE evaluation (hashing embedder + extractive LLM). They gate "
                    "retrieval/chunking/citation/prompt plumbing, not real-LLM answer quality. Regenerate with "
                    "`python -m evals.run && python -m evals.check_regression --update-baseline` and review the diff.",
        "mode": meta["mode"],
        "dataset_fingerprint": meta["dataset_fingerprint"],
        "questions": meta["questions"],
        "tolerance": (previous or {}).get("tolerance", 0.02),
        "lower_is_better": ["false_abstention_rate"],
        "floors": (previous or {}).get("floors", {}),
        "metrics": {k: results["metrics"][k] for k in gated if results["metrics"].get(k) is not None},
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args(argv)

    if not args.results.exists():
        print(f"No results at {args.results}; run `python -m evals.run` first.", file=sys.stderr)
        return 2
    results = json.loads(args.results.read_text(encoding="utf-8"))
    previous = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline.exists() else None

    if args.update_baseline:
        args.baseline.write_text(json.dumps(build_baseline(results, previous), indent=2) + "\n", encoding="utf-8")
        print(f"Baseline written to {args.baseline}")
        return 0
    if previous is None:
        print(f"No baseline at {args.baseline}; create one with --update-baseline.", file=sys.stderr)
        return 2

    failures, warnings, lines = compare(results, previous)
    print(f"RAG regression check  ({results['meta']['mode']}, {results['meta']['questions']} questions)")
    print("\n".join(lines))
    for w in warnings:
        print(f"WARNING: {w}")
    if failures:
        print("\nRAG QUALITY REGRESSION:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nOK: no regression.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
