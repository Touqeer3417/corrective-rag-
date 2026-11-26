"""LLM provider abstraction - OpenAI, Groq and Local support.

``get_llm_provider()`` returns the provider wrapped in ``InstrumentedLLM``, which
enforces the per-request token/cost budget and records latency, token usage,
estimated cost and errors (Prometheus + request trace) for *every* call without
the providers or the RAG nodes having to know about it.
"""
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Generator, Optional

from app.config import get_settings
from app.core.budget import estimate_cost, estimate_tokens, get_budget
from app.core.logging import get_logger
from app.core.metrics import LLM_COST, LLM_LATENCY, LLM_REQUESTS, LLM_TOKENS
from app.core.singleton import singleton
from app.core.tracing import LLMCall, get_trace

logger = get_logger("rag.models")


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------
class BaseLLMProvider(ABC):
    """Abstract LLM provider with generate + stream support."""

    provider_name: str = "unknown"
    model: str = "unknown"

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
        stage: str = "generation",
    ) -> Dict[str, Any]:
        """Return ``{"text", "model", "tokens_used", "prompt_tokens", "completion_tokens", "latency_ms"}``."""

    @abstractmethod
    def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        stage: str = "generation",
        usage_out: Optional[dict] = None,
    ) -> Generator[str, None, None]:
        """Yield tokens as they are generated; may fill ``usage_out`` with token counts."""


# ---------------------------------------------------------------------------
# OpenAI-compatible chat clients (OpenAI and Groq share the same API shape)
# ---------------------------------------------------------------------------
class _ChatCompletionsProvider(BaseLLMProvider):
    supports_stream_usage = False

    def __init__(self, client: Any, model: str) -> None:
        self.client = client
        self.model = model

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
        stage: str = "generation",
    ) -> Dict[str, Any]:
        start = time.time()
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        response = self.client.chat.completions.create(**kwargs)
        usage = response.usage
        return {
            "text": response.choices[0].message.content or "",
            "model": self.model,
            "tokens_used": usage.total_tokens if usage else 0,
            "prompt_tokens": getattr(usage, "prompt_tokens", 0) if usage else 0,
            "completion_tokens": getattr(usage, "completion_tokens", 0) if usage else 0,
            "latency_ms": int((time.time() - start) * 1000),
        }

    def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        stage: str = "generation",
        usage_out: Optional[dict] = None,
    ) -> Generator[str, None, None]:
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if self.supports_stream_usage:
            kwargs["stream_options"] = {"include_usage": True}
        stream = self.client.chat.completions.create(**kwargs)
        try:
            for chunk in stream:
                usage = getattr(chunk, "usage", None)
                if usage is not None and usage_out is not None:
                    usage_out["prompt_tokens"] = getattr(usage, "prompt_tokens", 0)
                    usage_out["completion_tokens"] = getattr(usage, "completion_tokens", 0)
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        finally:
            close = getattr(stream, "close", None)
            if callable(close):  # stop paying for tokens when the consumer goes away
                close()


class OpenAILLMProvider(_ChatCompletionsProvider):
    provider_name = "openai"
    supports_stream_usage = True

    def __init__(self) -> None:
        from openai import OpenAI

        settings = get_settings()
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai.")
        client = OpenAI(
            api_key=settings.openai_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
        super().__init__(client, settings.openai_llm_model)
        logger.info("OpenAI LLM client ready", extra={"model": self.model})


class GroqLLMProvider(_ChatCompletionsProvider):
    provider_name = "groq"

    def __init__(self) -> None:
        from groq import Groq

        settings = get_settings()
        if not settings.groq_api_key:
            raise ValueError("GROQ_API_KEY is required when LLM_PROVIDER=groq.")
        client = Groq(
            api_key=settings.groq_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
        super().__init__(client, settings.groq_model)
        logger.info("Groq LLM client ready", extra={"model": self.model})


# ---------------------------------------------------------------------------
# Local provider (HuggingFace Transformers)
# ---------------------------------------------------------------------------
class LocalLLMProvider(BaseLLMProvider):
    """Local HuggingFace model provider (CPU/GPU)."""

    provider_name = "local"

    def __init__(self) -> None:
        try:
            from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline
        except ImportError as exc:
            raise ImportError(
                "transformers is required for LLM_PROVIDER=local. Install requirements/ml.lock."
            ) from exc

        settings = get_settings()
        model_name = settings.local_llm_model
        trust = settings.local_llm_trust_remote_code  # executes repo code if true: opt-in only
        logger.info("Loading local LLM", extra={"model": model_name, "trust_remote_code": trust})
        self.tokenizer = AutoTokenizer.from_pretrained(model_name, trust_remote_code=trust)
        self._model = AutoModelForCausalLM.from_pretrained(
            model_name, trust_remote_code=trust, torch_dtype="auto", device_map="auto"
        )
        self.model = model_name
        self.pipeline = pipeline("text-generation", model=self._model, tokenizer=self.tokenizer)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
        stage: str = "generation",
    ) -> Dict[str, Any]:
        start = time.time()
        prompt = f"<|system|>\n{system_prompt}\n<|user|>\n{user_prompt}\n<|assistant|>\n"
        outputs = self.pipeline(
            prompt,
            max_new_tokens=max_tokens,
            temperature=temperature,
            do_sample=temperature > 0,
            return_full_text=False,
        )
        text = outputs[0]["generated_text"].strip()
        prompt_tokens = len(self.tokenizer.encode(prompt))
        completion_tokens = len(self.tokenizer.encode(text))
        return {
            "text": text,
            "model": self.model,
            "tokens_used": prompt_tokens + completion_tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": int((time.time() - start) * 1000),
        }

    def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        stage: str = "generation",
        usage_out: Optional[dict] = None,
    ) -> Generator[str, None, None]:
        # transformers pipelines do not stream; generate then yield word by word.
        result = self.generate(system_prompt, user_prompt, temperature, max_tokens)
        if usage_out is not None:
            usage_out["prompt_tokens"] = result["prompt_tokens"]
            usage_out["completion_tokens"] = result["completion_tokens"]
        for word in result["text"].split(" "):
            yield word + " "


# ---------------------------------------------------------------------------
# Instrumentation wrapper
# ---------------------------------------------------------------------------
class InstrumentedLLM(BaseLLMProvider):
    """Budget enforcement + metrics around any provider."""

    def __init__(self, inner: BaseLLMProvider) -> None:
        self.inner = inner
        self.provider_name = inner.provider_name
        self.model = inner.model

    def _record(self, stage: str, prompt_tokens: int, completion_tokens: int, latency_s: float, ok: bool) -> None:
        cost = estimate_cost(self.model, prompt_tokens, completion_tokens)
        labels = {"provider": self.provider_name, "model": self.model, "stage": stage}
        LLM_REQUESTS.labels(**labels, outcome="ok" if ok else "error").inc()
        LLM_LATENCY.labels(**labels).observe(latency_s)
        LLM_TOKENS.labels(**labels, kind="prompt").inc(prompt_tokens)
        LLM_TOKENS.labels(**labels, kind="completion").inc(completion_tokens)
        if cost:
            LLM_COST.labels(**labels).inc(cost)
        get_trace().record_llm(
            LLMCall(stage, self.provider_name, self.model, prompt_tokens, completion_tokens, cost, int(latency_s * 1000), ok)
        )
        budget = get_budget()
        if budget:
            budget.record(prompt_tokens, completion_tokens, cost)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        json_mode: bool = False,
        stage: str = "generation",
    ) -> Dict[str, Any]:
        est_prompt = estimate_tokens(system_prompt + user_prompt)
        budget = get_budget()
        if budget:
            max_tokens = budget.reserve_call(est_prompt, max_tokens)
        start = time.perf_counter()
        try:
            result = self.inner.generate(
                system_prompt, user_prompt, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode, stage=stage
            )
        except Exception:
            self._record(stage, est_prompt, 0, time.perf_counter() - start, ok=False)
            raise
        prompt_tokens = result.get("prompt_tokens") or est_prompt
        completion_tokens = result.get("completion_tokens") or estimate_tokens(result.get("text", ""))
        self._record(stage, prompt_tokens, completion_tokens, time.perf_counter() - start, ok=True)
        result["prompt_tokens"], result["completion_tokens"] = prompt_tokens, completion_tokens
        return result

    def generate_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        stage: str = "generation",
        usage_out: Optional[dict] = None,
    ) -> Generator[str, None, None]:
        est_prompt = estimate_tokens(system_prompt + user_prompt)
        budget = get_budget()
        if budget:
            max_tokens = budget.reserve_call(est_prompt, max_tokens)
        usage: dict = {}
        produced: list = []
        start = time.perf_counter()
        ok = True
        try:
            for token in self.inner.generate_stream(
                system_prompt, user_prompt, temperature=temperature, max_tokens=max_tokens, stage=stage, usage_out=usage
            ):
                produced.append(token)
                yield token
        except GeneratorExit:  # consumer stopped early (user pressed Stop)
            raise
        except Exception:
            ok = False
            raise
        finally:
            prompt_tokens = usage.get("prompt_tokens") or est_prompt
            completion_tokens = usage.get("completion_tokens") or estimate_tokens("".join(produced))
            self._record(stage, prompt_tokens, completion_tokens, time.perf_counter() - start, ok)
            if usage_out is not None:
                usage_out.update(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
@singleton
def get_llm_provider() -> BaseLLMProvider:
    provider = get_settings().llm_provider
    if provider == "openai":
        inner: BaseLLMProvider = OpenAILLMProvider()
    elif provider == "groq":
        inner = GroqLLMProvider()
    elif provider == "local":
        inner = LocalLLMProvider()
    else:  # pragma: no cover - validated by settings
        raise ValueError(f"Unknown LLM provider: {provider}")
    return InstrumentedLLM(inner)
