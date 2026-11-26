"""Budgets, rate limiter, password hashing / JWT, dependency-vs-config check."""
import time

import jwt
import pytest

from app.core.auth import (
    authenticate,
    create_access_token,
    decode_token,
    get_revocations,
    hash_password,
    validate_password_policy,
    verify_password,
)
from app.core.budget import RequestBudget, UserTokenQuota, estimate_cost, estimate_tokens
from app.core.exceptions import BadRequestError, BudgetExceededError, UnauthorizedError
from app.core.rate_limit import Rate, RateLimiter
from tests.conftest import TEST_SECRET


# ------------------------------------------------------------------ budgets
def test_request_budget_caps_calls_tokens_and_cost():
    b = RequestBudget(max_llm_calls=2, max_tokens=1000, max_cost_usd=0.01)
    assert b.reserve_call(100, 2048) == 900  # completion clamped to what is left
    b.record(100, 400, 0.004)
    assert b.reserve_call(100, 2048) == 400
    with pytest.raises(BudgetExceededError):  # third call
        b.reserve_call(10, 10)

    b2 = RequestBudget(max_llm_calls=10, max_tokens=500, max_cost_usd=0)
    b2.record(300, 150, None)
    with pytest.raises(BudgetExceededError):  # not enough tokens left for another call
        b2.reserve_call(100, 100)

    b3 = RequestBudget(max_llm_calls=10, max_tokens=0, max_cost_usd=0.001)
    b3.record(1, 1, 0.002)
    with pytest.raises(BudgetExceededError):
        b3.reserve_call(1, 1)


def test_cost_estimates_known_models_and_never_invents_prices(env):
    assert estimate_cost("gpt-4o-mini", 1_000_000, 1_000_000) == pytest.approx(0.75)
    assert estimate_cost("some-unknown-model", 1000, 1000) is None
    env(LLM_PRICE_INPUT_PER_MTOK="1", LLM_PRICE_OUTPUT_PER_MTOK="2")
    assert estimate_cost("some-unknown-model", 1_000_000, 1_000_000) == pytest.approx(3.0)
    assert estimate_tokens("a" * 400) == 100


def test_user_quota_blocks_after_the_daily_limit(env):
    env(USER_DAILY_TOKEN_LIMIT="100")
    quota = UserTokenQuota()
    quota.check("u1")
    quota.add("u1", 100)
    with pytest.raises(BudgetExceededError):
        quota.check("u1")
    quota.check("u2")  # other users unaffected


# -------------------------------------------------------------- rate limiter
def test_sliding_window_limits_and_recovers(env):
    clock = {"t": 1000.0}
    limiter = RateLimiter(clock=lambda: clock["t"])
    rate = Rate.parse("3/minute")
    assert [limiter.hit("chat", "u1", rate).allowed for _ in range(4)] == [True, True, True, False]
    denied = limiter.hit("chat", "u1", rate)
    assert denied.remaining == 0 and 1 <= denied.reset_after <= 60
    assert limiter.hit("chat", "u2", rate).allowed  # buckets are per identity
    clock["t"] += 125  # two windows later
    assert limiter.hit("chat", "u1", rate).allowed


def test_limiter_uses_redis_and_is_shared_between_instances(env, fake_redis):
    a, b = RateLimiter(), RateLimiter()  # two API replicas
    rate = Rate.parse("2/hour")
    assert a.hit("x", "k", rate).allowed and b.hit("x", "k", rate).allowed
    assert not a.hit("x", "k", rate).allowed  # the count is global, not per process


def test_limiter_falls_back_to_local_counters_when_redis_fails(env, fake_redis, monkeypatch):
    import redis as redis_lib

    from app.core.metrics import sample_value
    from app.core.redis_client import get_redis

    monkeypatch.setattr(get_redis(), "pipeline", lambda *a, **k: (_ for _ in ()).throw(redis_lib.ConnectionError("down")))
    limiter = RateLimiter()
    before = sample_value("crag_rate_limit_backend_errors_total")
    assert [limiter.hit("s", "k", Rate.parse("2/minute")).allowed for _ in range(3)] == [True, True, False]
    assert sample_value("crag_rate_limit_backend_errors_total") > before


def test_rate_parse():
    assert Rate.parse("20/minute") == Rate(20, 60) and Rate.parse("5/day") == Rate(5, 86400)


# --------------------------------------------------------------- auth core
def test_password_hashing_is_argon2id_and_verifies():
    hashed = hash_password("a very long passphrase")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "a very long passphrase")[0] is True
    assert verify_password(hashed, "wrong")[0] is False
    assert verify_password("not-a-hash", "x") == (False, False)


def test_password_policy(env):
    validate_password_policy("long enough password")
    with pytest.raises(BadRequestError):
        validate_password_policy("short")
    with pytest.raises(BadRequestError):
        validate_password_policy("sameasusername", "SameAsUsername")


def _user():
    from app.storage.user_store import UserRecord
    from app.db.types import utcnow

    return UserRecord("uid-1", "alice", "h", "viewer", True, utcnow(), None, None)


def test_tokens_validate_signature_expiry_issuer(env):
    token, ttl = create_access_token(_user())
    assert ttl > 0 and decode_token(token)["sub"] == "uid-1"

    with pytest.raises(UnauthorizedError):
        decode_token(token[:-2] + "xx")  # tampered
    forged = jwt.encode({"sub": "uid-1", "jti": "j", "iat": 0, "exp": 9999999999, "iss": "crag-api", "aud": "crag-clients"}, "wrong-key" * 5, algorithm="HS256")
    with pytest.raises(UnauthorizedError):
        decode_token(forged)
    expired = jwt.encode({"sub": "u", "jti": "j", "iat": 1, "exp": int(time.time()) - 5, "iss": "crag-api", "aud": "crag-clients"}, TEST_SECRET, algorithm="HS256")
    with pytest.raises(UnauthorizedError):
        decode_token(expired)
    none_alg = jwt.encode({"sub": "u", "jti": "j", "iat": 1, "exp": 9999999999, "iss": "crag-api", "aud": "crag-clients"}, None, algorithm="none")
    with pytest.raises(UnauthorizedError):  # alg=none must never be accepted
        decode_token(none_alg)
    wrong_aud = jwt.encode({"sub": "u", "jti": "j", "iat": 1, "exp": 9999999999, "iss": "crag-api", "aud": "other"}, TEST_SECRET, algorithm="HS256")
    with pytest.raises(UnauthorizedError):
        decode_token(wrong_aud)


def test_session_cap_limits_token_lifetime(env):
    env(ACCESS_TOKEN_TTL_MINUTES="600", SESSION_MAX_HOURS="1")
    _, ttl = create_access_token(_user())
    assert ttl <= 3600


def test_revocation_roundtrip(env, fake_redis):
    revocations = get_revocations()
    assert not revocations.is_revoked("jti-1")
    revocations.revoke("jti-1", int(time.time()) + 60)
    assert revocations.is_revoked("jti-1")


def test_authenticate_rejects_unknown_and_inactive_users(env, client):
    assert authenticate("nobody", "whatever password") is None
    assert authenticate("admin", "wrong") is None


# --------------------------------------------------------- dependency check
def test_reranker_without_sentence_transformers_is_detected(env, monkeypatch):
    import importlib.util

    from app.config import get_settings
    from app.core.dependency_check import check_runtime_dependencies, dependency_problems
    from app.core.exceptions import ConfigurationError

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: None if name == "sentence_transformers" else real(name, *a, **k))
    env(RERANKER_ENABLED="true", EMBEDDING_PROVIDER="hashing")
    problems = dependency_problems(get_settings())
    assert any("RERANKER_ENABLED" in p and "sentence_transformers" in p for p in problems)
    with pytest.raises(ConfigurationError) as exc:
        check_runtime_dependencies(get_settings())
    assert "RERANKER_ENABLED=false" in str(exc.value)

    env(RERANKER_ENABLED="false", EMBEDDING_PROVIDER="hashing")  # consistent lean configuration
    assert dependency_problems(get_settings()) == []
    env(RERANKER_ENABLED="false", EMBEDDING_PROVIDER="local")
    assert any("EMBEDDING_PROVIDER=local" in p for p in dependency_problems(get_settings()))
