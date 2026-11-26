"""Token / cost budgets and LLM price estimation.

Three layers of protection against runaway LLM spend:

1. ``RequestBudget``  - hard caps on LLM calls, tokens and estimated cost for a
   *single* chat request (the corrective loop makes several LLM calls).
2. ``UserTokenQuota`` - optional per-user daily token allowance (Redis backed,
   in-process fallback).
3. Input caps live elsewhere (question length, context size).

Prices are *estimates*: a small built-in table (USD per 1M tokens) that can be
overridden with ``LLM_PRICE_INPUT_PER_MTOK`` / ``LLM_PRICE_OUTPUT_PER_MTOK``.
Unknown models produce ``None`` instead of an invented number.
"""
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

import redis

from app.config import get_settings
from app.core.exceptions import BudgetExceededError
from app.core.logging import get_logger
from app.core.redis_client import get_redis

logger = get_logger("core.budget")

# (input USD / 1M tokens, output USD / 1M tokens).  Matched by longest prefix.
# Verify against your provider's price list; override via env for accuracy.
_PRICE_TABLE: Dict[str, Tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "llama-3.1-70b-versatile": (0.59, 0.79),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "mixtral-8x7b": (0.24, 0.24),
}

_unknown_models_logged: set = set()


def estimate_tokens(text: str) -> int:
    """Cheap token estimate (~4 chars/token) used when a provider reports no usage."""
    return max(1, (len(text) + 3) // 4)


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> Optional[float]:
    """Estimated USD cost, or ``None`` when the model's price is unknown."""
    settings = get_settings()
    if settings.llm_price_input_per_mtok is not None and settings.llm_price_output_per_mtok is not None:
        in_price, out_price = settings.llm_price_input_per_mtok, settings.llm_price_output_per_mtok
    else:
        match = None
        for prefix in sorted(_PRICE_TABLE, key=len, reverse=True):
            if model.startswith(prefix):
                match = _PRICE_TABLE[prefix]
                break
        if match is None:
            if model not in _unknown_models_logged:
                _unknown_models_logged.add(model)
                logger.warning(
                    "No price known for model '%s'; cost estimates are omitted. "
                    "Set LLM_PRICE_INPUT_PER_MTOK / LLM_PRICE_OUTPUT_PER_MTOK to enable them.",
                    model,
                )
            return None
        in_price, out_price = match
    return (prompt_tokens * in_price + completion_tokens * out_price) / 1_000_000


# ---------------------------------------------------------------------------
# Per-request budget
# ---------------------------------------------------------------------------
@dataclass
class RequestBudget:
    max_llm_calls: int
    max_tokens: int  # 0 = unlimited
    max_cost_usd: float  # 0 = unlimited
    calls: int = 0
    tokens_used: int = 0
    cost_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_settings(cls) -> "RequestBudget":
        s = get_settings()
        return cls(
            max_llm_calls=s.request_max_llm_calls,
            max_tokens=s.request_max_tokens,
            max_cost_usd=s.request_max_cost_usd,
        )

    def reserve_call(self, est_prompt_tokens: int, requested_completion: int) -> int:
        """Reserve one LLM call; returns the (possibly reduced) completion cap.

        Raises ``BudgetExceededError`` when the request may not call the LLM again.
        """
        with self._lock:
            if self.calls >= self.max_llm_calls:
                raise BudgetExceededError("This request needed too many model calls and was stopped.")
            if self.max_cost_usd and self.cost_usd >= self.max_cost_usd:
                raise BudgetExceededError("This request reached its cost limit and was stopped.")
            allowed = requested_completion
            if self.max_tokens:
                remaining = self.max_tokens - self.tokens_used - est_prompt_tokens
                if remaining < 32:
                    raise BudgetExceededError("This request reached its token limit and was stopped.")
                allowed = min(requested_completion, remaining)
            self.calls += 1
            return allowed

    def record(self, prompt_tokens: int, completion_tokens: int, cost: Optional[float]) -> None:
        with self._lock:
            self.tokens_used += prompt_tokens + completion_tokens
            if cost:
                self.cost_usd += cost


_current_budget: ContextVar[Optional[RequestBudget]] = ContextVar("request_budget", default=None)


def start_budget() -> RequestBudget:
    budget = RequestBudget.from_settings()
    _current_budget.set(budget)
    return budget


def get_budget() -> Optional[RequestBudget]:
    return _current_budget.get()


def clear_budget() -> None:
    _current_budget.set(None)


# ---------------------------------------------------------------------------
# Per-user daily quota
# ---------------------------------------------------------------------------
class UserTokenQuota:
    """Daily token allowance per user (``USER_DAILY_TOKEN_LIMIT``; 0 disables)."""

    def __init__(self) -> None:
        self._local: Dict[str, Tuple[str, int]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _day() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m%d")

    def _key(self, user_id: str) -> str:
        return f"crag:quota:tokens:{user_id}:{self._day()}"

    def used(self, user_id: str) -> int:
        client = get_redis()
        if client is not None:
            try:
                return int(client.get(self._key(user_id)) or 0)
            except redis.RedisError as exc:
                logger.warning("Quota read failed, using local counter: %s", type(exc).__name__)
        with self._lock:
            day, used = self._local.get(user_id, (self._day(), 0))
            return used if day == self._day() else 0

    def check(self, user_id: str) -> None:
        limit = get_settings().user_daily_token_limit
        if limit and self.used(user_id) >= limit:
            raise BudgetExceededError("Your daily usage allowance has been reached. Please try again tomorrow.")

    def add(self, user_id: str, tokens: int) -> None:
        if tokens <= 0 or not get_settings().user_daily_token_limit:
            return
        client = get_redis()
        if client is not None:
            try:
                pipe = client.pipeline()
                pipe.incrby(self._key(user_id), tokens)
                pipe.expire(self._key(user_id), 2 * 86400)
                pipe.execute()
                return
            except redis.RedisError as exc:
                logger.warning("Quota write failed, using local counter: %s", type(exc).__name__)
        with self._lock:
            day, used = self._local.get(user_id, (self._day(), 0))
            if day != self._day():
                used = 0
            self._local[user_id] = (self._day(), used + tokens)


_quota = UserTokenQuota()


def get_user_quota() -> UserTokenQuota:
    return _quota


__all__ = [
    "RequestBudget",
    "UserTokenQuota",
    "clear_budget",
    "estimate_cost",
    "estimate_tokens",
    "get_budget",
    "get_user_quota",
    "start_budget",
]
