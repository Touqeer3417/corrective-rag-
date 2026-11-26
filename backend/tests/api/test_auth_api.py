"""Authentication & authorisation on every sensitive endpoint."""
import time

import pytest

from tests.conftest import ADMIN_PASSWORD

P = "/api/v1"


def upload(client, headers, name="a.txt", data=b"Some searchable policy text about leave."):
    return client.post(f"{P}/documents/upload", files={"file": (name, data, "text/plain")}, headers=headers)


# every protected route -> (method, path, json/files)
PROTECTED = [
    ("post", f"{P}/chat", {"json": {"question": "hi"}}),
    ("post", f"{P}/chat/stream", {"json": {"question": "hi"}}),
    ("post", f"{P}/documents/upload", {"files": {"file": ("a.txt", b"x", "text/plain")}}),
    ("post", f"{P}/documents/upload-batch", {"files": [("files", ("a.txt", b"x", "text/plain"))]}),
    ("get", f"{P}/documents", {}),
    ("get", f"{P}/documents/stats", {}),
    ("get", f"{P}/documents/some-id", {}),
    ("delete", f"{P}/documents/some-id", {}),
    ("post", f"{P}/documents/some-id/reindex", {}),
    ("get", f"{P}/system/status", {}),
    ("get", f"{P}/auth/me", {}),
    ("get", f"{P}/auth/users", {}),
]


@pytest.mark.parametrize("method, path, kwargs", PROTECTED)
def test_endpoints_reject_anonymous_requests(client, method, path, kwargs):
    response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 401, (path, response.text)
    assert response.headers["www-authenticate"] == "Bearer"
    body = response.json()
    assert body["code"] == "unauthorized" and body["request_id"]


@pytest.mark.parametrize("header", ["Bearer not-a-jwt", "Basic dXNlcjpwYXNz", "Bearer "])
def test_malformed_credentials_are_rejected(client, header):
    assert client.get(f"{P}/documents", headers={"Authorization": header}).status_code == 401


def test_login_success_and_generic_failure_message(client):
    ok = client.post(f"{P}/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert ok.status_code == 200
    body = ok.json()
    assert body["token_type"] == "bearer" and body["expires_in"] > 0 and body["user"]["role"] == "admin"
    assert "password" not in ok.text and ok.headers["cache-control"] == "no-store"

    wrong_pw = client.post(f"{P}/auth/login", json={"username": "admin", "password": "nope"})
    unknown = client.post(f"{P}/auth/login", json={"username": "ghost", "password": "nope"})
    assert wrong_pw.status_code == unknown.status_code == 401
    assert wrong_pw.json()["detail"] == unknown.json()["detail"] == "Invalid username or password"  # no user enumeration


def test_role_based_access(client, admin_headers, make_user):
    viewer, editor = make_user("vera", "viewer"), make_user("eddie", "editor")

    # viewer: read + chat only
    assert client.get(f"{P}/documents", headers=viewer).status_code == 200
    assert client.post(f"{P}/chat", json={"question": "anything"}, headers=viewer).status_code == 200
    assert upload(client, viewer).status_code == 403
    assert client.delete(f"{P}/documents/x", headers=viewer).status_code == 403
    assert client.get(f"{P}/auth/users", headers=viewer).status_code == 403

    # editor: may upload, may not delete / administer
    response = upload(client, editor)
    assert response.status_code == 202
    doc_id = response.json()["data"]["document_id"]
    assert client.delete(f"{P}/documents/{doc_id}", headers=editor).status_code == 403
    assert client.post(f"{P}/auth/users", json={"username": "x" * 5, "password": "y" * 20}, headers=editor).status_code == 403

    # admin: everything
    assert client.delete(f"{P}/documents/{doc_id}", headers=admin_headers).status_code == 200


def test_logout_revokes_the_token(client, admin_headers):
    assert client.get(f"{P}/auth/me", headers=admin_headers).status_code == 200
    assert client.post(f"{P}/auth/logout", headers=admin_headers).status_code == 204
    assert client.get(f"{P}/auth/me", headers=admin_headers).status_code == 401


def test_deactivated_user_loses_access_immediately(client, admin_headers, make_user):
    headers = make_user("temp", "editor")
    assert client.get(f"{P}/documents", headers=headers).status_code == 200
    users = client.get(f"{P}/auth/users", headers=admin_headers).json()["users"]
    uid = next(u["id"] for u in users if u["username"] == "temp")
    assert client.patch(f"{P}/auth/users/{uid}", json={"is_active": False}, headers=admin_headers).status_code == 200
    assert client.get(f"{P}/documents", headers=headers).status_code == 401  # token still unexpired, access gone


def test_demotion_takes_effect_without_a_new_token(client, admin_headers, make_user):
    headers = make_user("promo", "editor")
    assert upload(client, headers).status_code == 202
    uid = next(u["id"] for u in client.get(f"{P}/auth/users", headers=admin_headers).json()["users"] if u["username"] == "promo")
    client.patch(f"{P}/auth/users/{uid}", json={"role": "viewer"}, headers=admin_headers)
    assert upload(client, headers, name="b.txt", data=b"another policy document body").status_code == 403


def test_password_change_invalidates_existing_tokens(client, make_user):
    headers = make_user("pwuser", "viewer", password="first long passphrase 1")
    time.sleep(1.1)  # token iat has 1s resolution
    response = client.post(f"{P}/auth/change-password", json={"current_password": "first long passphrase 1", "new_password": "second long passphrase 2"}, headers=headers)
    assert response.status_code == 204
    assert client.get(f"{P}/auth/me", headers=headers).status_code == 401
    assert client.post(f"{P}/auth/login", json={"username": "pwuser", "password": "first long passphrase 1"}).status_code == 401
    assert client.post(f"{P}/auth/login", json={"username": "pwuser", "password": "second long passphrase 2"}).status_code == 200


def test_change_password_requires_the_current_password(client, make_user):
    headers = make_user("pw2", "viewer")
    response = client.post(f"{P}/auth/change-password", json={"current_password": "wrong", "new_password": "a brand new long passphrase"}, headers=headers)
    assert response.status_code == 400


def test_weak_passwords_are_refused(client, admin_headers):
    response = client.post(f"{P}/auth/users", json={"username": "weakling", "password": "short", "role": "viewer"}, headers=admin_headers)
    assert response.status_code == 400


def test_last_admin_cannot_be_demoted_or_disabled(client, admin_headers):
    me = client.get(f"{P}/auth/me", headers=admin_headers).json()
    assert client.patch(f"{P}/auth/users/{me['id']}", json={"role": "viewer"}, headers=admin_headers).status_code == 403
    assert client.patch(f"{P}/auth/users/{me['id']}", json={"is_active": False}, headers=admin_headers).status_code == 403


def test_refresh_rotates_the_token_and_respects_the_session_cap(client, env, admin_headers):
    refreshed = client.post(f"{P}/auth/refresh", headers=admin_headers)
    assert refreshed.status_code == 200
    new_headers = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    assert client.get(f"{P}/auth/me", headers=new_headers).status_code == 200
    assert client.get(f"{P}/auth/me", headers=admin_headers).status_code == 401  # old token retired


def test_session_cannot_be_refreshed_past_the_absolute_cap(client, env):
    env(SESSION_MAX_HOURS="1")
    import jwt

    from app.config import get_settings
    from app.storage.user_store import get_user_store

    user = get_user_store().get_by_username("admin")
    now = int(time.time())
    old = jwt.encode(
        {"iss": "crag-api", "aud": "crag-clients", "sub": user.id, "jti": "old-jti", "iat": now - 10, "exp": now + 600, "sat": now - 3700},
        get_settings().secret_key,
        algorithm="HS256",
    )
    assert client.post(f"{P}/auth/refresh", headers={"Authorization": f"Bearer {old}"}).status_code == 401


def test_anonymous_upload_is_rejected_before_the_body_is_read(client):
    """FastAPI parses multipart bodies before dependencies run; the middleware must gate first."""
    big = b"x" * (3 * 1024 * 1024)
    response = client.post(f"{P}/documents/upload", files={"file": ("big.txt", big, "text/plain")})
    assert response.status_code == 401


def test_auth_can_be_disabled_only_outside_production(client, env):
    env(AUTH_ENABLED="false")
    from app.main import create_app
    from fastapi.testclient import TestClient

    with TestClient(create_app(), base_url="https://testserver") as open_client:
        assert open_client.get(f"{P}/documents").status_code == 200
