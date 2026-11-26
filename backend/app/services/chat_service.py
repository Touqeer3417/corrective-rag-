"""Chat / RAG orchestration: caching, budgets, tracing, safe errors, streaming."""
import asyncio
import json
import threading
import time
from typing import Any, AsyncGenerator, Dict, List, Optional

from app.config import get_settings
from app.core.budget import clear_budget, get_user_quota, start_budget
from app.core.cache import _make_key, get_answer_cache
from app.core.context import get_request_id
from app.core.exceptions import (
    AppError,
    BudgetExceededError,
    UpstreamError,
    UpstreamTimeoutError,
)
from app.core.logging import get_logger
from app.core.metrics import CHAT_DURATION, CHAT_REQUESTS, STAGE_DURATION
from app.core.singleton import singleton
from app.core.tracing import PipelineTrace, clear_trace, start_trace
from app.rag.context import build_answer_prompt, is_abstention
from app.rag.graph import get_crag_graph
from app.rag.models import get_llm_provider
from app.rag.prompts import INSUFFICIENT_EVIDENCE_MESSAGE, PROMPT_VERSION
from app.schemas.chat import ChatResponse, Citation

logger = get_logger("services.chat")

APOLOGY_PREFIX = "I apologize"
SAFE_STREAM_ERROR = "Something went wrong while generating the answer. Please try again."


def _sse(data: dict) -> str:
    """Build an SSE event line from a dict."""
    return f"data: {json.dumps(data)}\n\n"


class ChatService:
    """Handle chat queries and streaming responses."""

    def __init__(self) -> None:
        self.crag = get_crag_graph()
        self.llm = get_llm_provider()
        self._answer_cache = get_answer_cache()

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _cache_key(question: str) -> str:
        s = get_settings()
        # Corpus version is added by the (corpus-scoped) cache; model/prompt/retrieval
        # parameters are part of the key so config changes never serve stale answers.
        return _make_key("chat_answer", question.strip().lower(), s.llm_provider, s.active_llm_model, PROMPT_VERSION, s.top_k_rerank)

    @staticmethod
    def _begin(mode: str, user_id: Optional[str]) -> PipelineTrace:
        trace = start_trace(mode)
        start_budget()
        if user_id:
            get_user_quota().check(user_id)  # raises BudgetExceededError when the daily allowance is spent
        return trace

    @staticmethod
    def _finish(trace: PipelineTrace, mode: str, outcome: str, started: float, user_id: Optional[str]) -> Dict[str, Any]:
        summary = trace.summary()
        CHAT_REQUESTS.labels(mode=mode, outcome=outcome).inc()
        CHAT_DURATION.labels(mode=mode).observe(time.perf_counter() - started)
        if user_id:
            get_user_quota().add(user_id, summary["tokens"]["total"])
        logger.info("chat_completed", extra={"mode": mode, "outcome": outcome, **{k: v for k, v in summary.items() if k != "request_id"}})
        clear_trace()
        clear_budget()
        return summary

    @staticmethod
    def _citations_from_cache(raw: List[dict]) -> List[Citation]:
        return [Citation(**c) for c in raw or []]

    # -------------------------------------------------------------------- sync
    async def chat(self, question: str, user_id: Optional[str] = None) -> ChatResponse:
        """Full CRAG pipeline in a worker thread (with caching)."""
        settings = get_settings()
        use_cache = settings.cache_enabled
        started = time.perf_counter()
        trace = self._begin("sync", user_id)
        outcome = "ok"
        try:
            key = self._cache_key(question)
            if use_cache:
                cached = self._answer_cache.get(key)
                if cached is not None:
                    outcome = "cached"
                    return ChatResponse(
                        answer=cached["answer"],
                        citations=self._citations_from_cache(cached.get("citations")),
                        confidence=cached.get("confidence", 0.0),
                        retry_count=cached.get("retry_count", 0),
                        transformed_query=cached.get("transformed_query"),
                        generation_metadata={**cached.get("generation_metadata", {}), "cached": True, "usage": trace.summary()},
                    )

            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(self.crag.invoke, question), timeout=settings.chat_timeout_seconds
                )
            except asyncio.TimeoutError as exc:
                outcome = "timeout"
                raise UpstreamTimeoutError() from exc
            except BudgetExceededError:
                outcome = "budget_exceeded"
                raise

            metadata = dict(result.get("generation_metadata", {}))
            response = ChatResponse(
                answer=result.get("answer") or "No answer generated.",
                citations=list(result.get("citations") or []),
                confidence=result.get("retrieval_score") or 0.0,
                retry_count=result.get("retry_count", 0),
                transformed_query=result.get("transformed_query"),
                generation_metadata=metadata,
            )
            if metadata.get("insufficient_evidence") or is_abstention(response.answer):
                outcome = "insufficient_evidence"
            elif result.get("error"):
                outcome = "error"

            cacheable = (
                use_cache
                and outcome == "ok"
                and not response.answer.startswith(APOLOGY_PREFIX)
                and not trace.degraded
            )
            if cacheable:
                self._answer_cache.set(
                    key,
                    {
                        "answer": response.answer,
                        "citations": [c.model_dump() for c in response.citations],
                        "confidence": response.confidence,
                        "retry_count": response.retry_count,
                        "transformed_query": response.transformed_query,
                        "generation_metadata": {k: v for k, v in metadata.items() if k in ("model",)},
                    },
                )
            response.generation_metadata = {**metadata, "usage": trace.summary()}
            return response

        except (AppError, asyncio.CancelledError):
            raise
        except Exception:
            outcome = "error"
            logger.exception("Chat invocation failed")
            # Preserve the original contract (HTTP 200 + apology) but never leak details.
            return ChatResponse(
                answer=f"{APOLOGY_PREFIX}, but I encountered an error processing your request. Please try again.",
                citations=[],
                confidence=0.0,
                retry_count=0,
                transformed_query=None,
                generation_metadata={"error": "internal_error", "request_id": get_request_id()},
            )
        finally:
            self._finish(trace, "sync", outcome, started, user_id)

    # ------------------------------------------------------------------ stream
    async def chat_stream(self, question: str, user_id: Optional[str] = None) -> AsyncGenerator[str, None]:
        """SSE stream.  Event types: status, token, citation, metadata, error, done."""
        settings = get_settings()
        use_cache = settings.cache_enabled
        started = time.perf_counter()
        outcome = "ok"
        cancel = threading.Event()
        producer: Optional[asyncio.Task] = None
        try:
            trace = self._begin("stream", user_id)
        except BudgetExceededError as exc:
            CHAT_REQUESTS.labels(mode="stream", outcome="budget_exceeded").inc()
            clear_trace()
            clear_budget()
            yield _sse({"type": "error", "code": exc.code, "content": exc.public_message, "request_id": get_request_id()})
            yield _sse({"type": "done"})
            return

        try:
            key = self._cache_key(question)
            if use_cache:
                cached = self._answer_cache.get(key)
                if cached is not None:
                    outcome = "cached"
                    for word in cached["answer"].split(" "):
                        yield _sse({"type": "token", "content": word + " "})
                        await asyncio.sleep(0.01)
                    for citation in cached.get("citations") or []:
                        yield _sse({"type": "citation", "data": citation})
                    yield _sse(
                        {
                            "type": "metadata",
                            "data": {
                                "retry_count": cached.get("retry_count", 0),
                                "transformed_query": cached.get("transformed_query"),
                                "retrieval_score": round(cached.get("confidence", 0), 3),
                                "cached": True,
                                "usage": trace.summary(),
                            },
                        }
                    )
                    yield _sse({"type": "done"})
                    return

            deadline = time.monotonic() + settings.chat_timeout_seconds
            # Emit a "status" event immediately so the UI is not frozen during retrieval/grading.
            yield _sse({"type": "status", "content": "Searching documents..."})

            result = await asyncio.wait_for(asyncio.to_thread(self.crag.prepare, question), timeout=settings.chat_timeout_seconds)
            docs = result.get("reranked_documents", [])
            retry_count = result.get("retry_count", 0)
            max_retries = result.get("max_retries", 2)
            retrieval_score = result.get("retrieval_score", 0) or 0.0
            transformed_query = result.get("transformed_query")

            if not docs or (retrieval_score < 0.2 and retry_count >= max_retries):
                outcome = "insufficient_evidence"
                yield _sse({"type": "token", "content": INSUFFICIENT_EVIDENCE_MESSAGE})
                yield _sse({"type": "metadata", "data": {"retry_count": retry_count, "transformed_query": transformed_query, "retrieval_score": round(retrieval_score, 3), "cached": False, "usage": trace.summary()}})
                yield _sse({"type": "done"})
                return

            built = build_answer_prompt(question, docs)
            yield _sse({"type": "status", "content": "Generating answer..."})

            # --- stream the LLM from a worker thread; stop it if the client goes away
            loop = asyncio.get_running_loop()
            tokens: asyncio.Queue = asyncio.Queue()
            parts: List[str] = []

            def produce() -> None:
                stream = self.llm.generate_stream(
                    system_prompt=built.system,
                    user_prompt=built.user,
                    temperature=0.6,
                    max_tokens=settings.llm_max_tokens,
                    stage="generation",
                )
                try:
                    for token in stream:
                        if cancel.is_set():
                            break
                        loop.call_soon_threadsafe(tokens.put_nowait, token)
                    loop.call_soon_threadsafe(tokens.put_nowait, None)
                except BaseException as exc:  # forwarded to the consumer
                    loop.call_soon_threadsafe(tokens.put_nowait, exc)
                finally:
                    stream.close()

            producer = asyncio.create_task(asyncio.to_thread(produce))
            gen_started = time.perf_counter()
            first = True
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError()
                token = await asyncio.wait_for(tokens.get(), timeout=remaining)
                if token is None:
                    break
                if isinstance(token, BaseException):
                    raise token
                if first:
                    first = False
                    ttft = time.perf_counter() - gen_started
                    STAGE_DURATION.labels(stage="generation_ttft").observe(ttft)
                    trace.add_stage("generation_ttft", ttft)
                parts.append(token)
                yield _sse({"type": "token", "content": token})
            trace.add_stage("generation", time.perf_counter() - gen_started)

            answer_text = "".join(parts)
            abstained = is_abstention(answer_text)
            if abstained:
                outcome = "insufficient_evidence"
            citations = [] if abstained else built.citations
            for citation in citations:
                yield _sse({"type": "citation", "data": citation.model_dump()})

            if use_cache and not trace.degraded and not abstained:
                self._answer_cache.set(
                    key,
                    {
                        "answer": answer_text,
                        "citations": [c.model_dump() for c in citations],
                        "confidence": retrieval_score,
                        "retry_count": retry_count,
                        "transformed_query": transformed_query,
                        "generation_metadata": {"model": getattr(self.llm, "model", "unknown")},
                    },
                )

            yield _sse(
                {
                    "type": "metadata",
                    "data": {
                        "retry_count": retry_count,
                        "transformed_query": transformed_query,
                        "retrieval_score": round(retrieval_score, 3),
                        "cached": False,
                        "usage": trace.summary(),
                    },
                }
            )
            yield _sse({"type": "done"})

        except asyncio.TimeoutError:
            outcome = "timeout"
            logger.warning("Chat stream timed out")
            yield _sse({"type": "error", "code": "timeout", "content": UpstreamTimeoutError.default_message, "request_id": get_request_id()})
            yield _sse({"type": "done"})
        except BudgetExceededError as exc:
            outcome = "budget_exceeded"
            yield _sse({"type": "error", "code": exc.code, "content": exc.public_message, "request_id": get_request_id()})
            yield _sse({"type": "done"})
        except GeneratorExit:
            outcome = "cancelled"
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "error"
            logger.exception("Stream error")  # full detail stays server-side
            yield _sse({"type": "error", "code": UpstreamError.code, "content": SAFE_STREAM_ERROR, "request_id": get_request_id()})
            yield _sse({"type": "done"})
        finally:
            cancel.set()
            if producer is not None and not producer.done():
                producer.cancel()
            self._finish(trace, "stream", outcome, started, user_id)


@singleton
def get_chat_service() -> ChatService:
    return ChatService()
