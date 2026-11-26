"""Rate limiting on expensive endpoints (chat, upload, login)."""
from tests.conftest import ADMIN_PASSWORD, login

P = "/api/v1"


def test_chat_is_rate_limited_per_user_with_retry_after(client, env, admin_headers, make_user):
    env(RATE_LIMIT_CHAT="3/minute")
    # settings were reset: recreate the client's app state by logging in again
    headers = login(client)
    codes = [client.post(f"{P}/chat", json={"question": f"q{i}"}, headers=headers) for i in range(5)]
    assert [r.status_code for r in codes] == [200, 200, 200, 429, 429]
    limited = codes[3]
    assert limited.json()["code"] == "rate_limited"
    assert 1 <= int(limited.headers["retry-after"]) <= 60
    assert limited.headers["x-ratelimit-limit"] == "3" and limited.headers["x-ratelimit-remaining"] == "0"
    assert codes[0].headers["x-ratelimit-remaining"] == "2"

    other = make_user("other", "viewer")
    assert client.post(f"{P}/chat", json={"question": "mine"}, headers=other).status_code == 200  # separate bucket


def test_streaming_chat_shares_the_chat_limit(client, env):
    env(RATE_LIMIT_CHAT="1/minute")
    headers = login(client)
    assert client.post(f"{P}/chat/stream", json={"question": "one"}, headers=headers).status_code == 200
    second = client.post(f"{P}/chat/stream", json={"question": "two"}, headers=headers)
    assert second.status_code == 429 and "retry-after" in second.headers


def test_uploads_are_rate_limited(client, env):
    env(RATE_LIMIT_UPLOAD="2/minute")
    headers = login(client)
    statuses = []
    for i in range(3):
        r = client.post(f"{P}/documents/upload", files={"file": (f"f{i}.txt", f"unique policy body number {i} with words".encode(), "text/plain")}, headers=headers)
        statuses.append(r.status_code)
    assert statuses == [202, 202, 429]


def test_login_brute_force_is_throttled_per_username(client, env):
    env(RATE_LIMIT_LOGIN_USER="3/minute")
    results = [client.post(f"{P}/auth/login", json={"username": "admin", "password": f"guess-{i}"}).status_code for i in range(5)]
    assert results[:3] == [401, 401, 401] and results[3:] == [429, 429]
    # while locked, even the right password is refused (the attacker cannot test it)
    assert client.post(f"{P}/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 429


def test_login_is_throttled_per_ip_across_usernames(client, env):
    env(RATE_LIMIT_LOGIN_IP="2/minute")
    codes = [client.post(f"{P}/auth/login", json={"username": f"user{i}", "password": "x"}).status_code for i in range(4)]
    assert codes == [401, 401, 429, 429]


def test_rate_limit_is_shared_through_redis(client, env, fake_redis):
    """Counters live in Redis, so a second API replica sees the same budget."""
    env(RATE_LIMIT_CHAT="2/minute")
    from app.core.rate_limit import RateLimiter, Rate

    headers = login(client)
    assert client.post(f"{P}/chat", json={"question": "a"}, headers=headers).status_code == 200
    assert client.post(f"{P}/chat", json={"question": "b"}, headers=headers).status_code == 200
    other_replica = RateLimiter()  # fresh process-local state, same Redis
    user_id = client.get(f"{P}/auth/me", headers=headers).json()["id"]
    assert other_replica.hit("chat", user_id, Rate.parse("2/minute")).allowed is False


def test_rate_limiting_can_be_disabled(client, env):
    env(RATE_LIMIT_ENABLED="false", RATE_LIMIT_CHAT="1/minute")
    headers = login(client)
    assert all(client.post(f"{P}/chat", json={"question": f"q{i}"}, headers=headers).status_code == 200 for i in range(3))
