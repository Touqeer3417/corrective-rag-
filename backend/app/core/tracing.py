"""Per-request pipeline trace: stage timings, LLM usage, cost, cache hits.

A ``PipelineTrace`` is stored in a ``ContextVar`` for the duration of one chat
request.  The RAG nodes run in worker threads (``asyncio.to_thread``) which
inherit the context, and the trace object itself is mutated under a lock, so
timings recorded in any thread end up in the same summary.  The summary only
contains safe, aggregate values and is returned to the client as
``generation_metadata`` and logged once per request.
"""
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from app.core.context import get_request_id
from app.core.metrics import STAGE_DURATION


@dataclass
class LLMCall:
    stage: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Optional[float]
    latency_ms: int
    ok: bool = True


@dataclass
class PipelineTrace:
    mode: str = "sync"
    request_id: Optional[str] = field(default_factory=get_request_id)
    started: float = field(default_factory=time.perf_counter)
    stage_seconds: Dict[str, float] = field(default_factory=dict)
    llm_calls: List[LLMCall] = field(default_factory=list)
    cache: Dict[str, str] = field(default_factory=dict)
    degraded: List[str] = field(default_factory=list)
    injection_flagged: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ------------------------------------------------------------ recording
    def add_stage(self, name: str, seconds: float) -> None:
        with self._lock:
            self.stage_seconds[name] = self.stage_seconds.get(name, 0.0) + seconds

    def record_llm(self, call: LLMCall) -> None:
        with self._lock:
            self.llm_calls.append(call)

    def note_cache(self, layer: str, hit: bool) -> None:
        with self._lock:
            # A layer can be consulted more than once (corrective retries); keep
            # "hit" only if every lookup hit.
            previous = self.cache.get(layer)
            self.cache[layer] = "hit" if hit and previous in (None, "hit") else "miss"

    def note_degraded(self, stage: str) -> None:
        with self._lock:
            if stage not in self.degraded:
                self.degraded.append(stage)

    # -------------------------------------------------------------- summary
    @property
    def total_prompt_tokens(self) -> int:
        return sum(c.prompt_tokens for c in self.llm_calls)

    @property
    def total_completion_tokens(self) -> int:
        return sum(c.completion_tokens for c in self.llm_calls)

    @property
    def estimated_cost_usd(self) -> Optional[float]:
        costs = [c.cost_usd for c in self.llm_calls if c.cost_usd is not None]
        return round(sum(costs), 6) if costs else None

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            stages = {k: round(v * 1000, 1) for k, v in self.stage_seconds.items()}
            calls = list(self.llm_calls)
        prompt = sum(c.prompt_tokens for c in calls)
        completion = sum(c.completion_tokens for c in calls)
        return {
            "request_id": self.request_id,
            "total_ms": round((time.perf_counter() - self.started) * 1000, 1),
            "stages_ms": stages,
            "llm_calls": len(calls),
            "tokens": {"prompt": prompt, "completion": completion, "total": prompt + completion},
            "estimated_cost_usd": self.estimated_cost_usd,
            "cache": dict(self.cache),
            "degraded": list(self.degraded),
        }


_current_trace: ContextVar[Optional[PipelineTrace]] = ContextVar("pipeline_trace", default=None)


def start_trace(mode: str = "sync") -> PipelineTrace:
    trace = PipelineTrace(mode=mode)
    _current_trace.set(trace)
    return trace


def get_trace() -> PipelineTrace:
    """Return the active trace, or a throw-away one outside a request (jobs, scripts)."""
    trace = _current_trace.get()
    return trace if trace is not None else PipelineTrace()


def clear_trace() -> None:
    _current_trace.set(None)


@contextmanager
def stage_timer(stage: str) -> Iterator[None]:
    """Time a pipeline stage into the trace *and* the Prometheus histogram."""
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed = time.perf_counter() - start
        STAGE_DURATION.labels(stage=stage).observe(elapsed)
        get_trace().add_stage(stage, elapsed)
