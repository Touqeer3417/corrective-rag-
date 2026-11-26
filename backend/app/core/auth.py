"""Authentication & authorisation.

Design
------
* The app had no users, so authentication is **username/password login that
  issues short-lived JWT bearer tokens**.  Tokens live in the SPA's memory /
  sessionStorage - no secret ever ships in the frontend bundle.
* Passwords are hashed with **Argon2id**.  Unknown users are verified against a
  dummy hash so response time does not reveal which usernames exist.
* Tokens carry only identity (``sub``); **role and ``is_active`` are re-read from
  the database on every request**, so demoting/deactivating a user or resetting a
  password takes effect immediately instead of when the token expires.
* Sessions have an absolute lifetime (``SESSION_MAX_HOURS``): ``/auth/refresh``
  can extend a session only up to that cap.
* ``logout`` revokes the token id (``jti``) in Redis (in-memory fallback in dev).
* RBAC: ``viewer`` < ``editor`` < ``admin`` (see ``require_role``).
"""
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import jwt
import redis
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings
from app.core.exceptions import BadRequestError, ForbiddenError, UnauthorizedError
from app.core.logging import get_logger
from app.core.metrics import AUTH_EVENTS
from app.core.redis_client import get_redis
from app.storage.user_store import UserRecord, get_user_store, normalize_username

logger = get_logger("core.auth")

ISSUER = "crag-api"
AUDIENCE = "crag-clients"
ROLE_RANK = {"viewer": 1, "editor": 2, "admin": 3}

_hasher = PasswordHasher()
_dummy_hash: Optional[str] = None
_dummy_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------
def validate_password_policy(password: str, username: str = "") -> None:
    settings = get_settings()
    if len(password) < settings.password_min_length:
        raise BadRequestError(f"Password must be at least {settings.password_min_length} characters long.")
    if len(password) > 128:
        raise BadRequestError("Password must be at most 128 characters long.")
    if username and password.lower() == username.lower():
        raise BadRequestError("Password must not be the same as the username.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> Tuple[bool, bool]:
    """Return ``(ok, needs_rehash)``."""
    try:
        _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False, False
    return True, _hasher.check_needs_rehash(password_hash)


def _get_dummy_hash() -> str:
    global _dummy_hash
    with _dummy_lock:
        if _dummy_hash is None:
            _dummy_hash = _hasher.hash(uuid.uuid4().hex)
        return _dummy_hash


def authenticate(username: str, password: str) -> Optional[UserRecord]:
    """Check credentials in (roughly) constant time. ``None`` on any failure."""
    store = get_user_store()
    user = store.get_by_username(username)
    if user is None or not user.is_active:
        verify_password(_get_dummy_hash(), password)  # equalise timing
        return None
    ok, needs_rehash = verify_password(user.password_hash, password)
    if not ok:
        return None
    store.record_login(user.id, hash_password(password) if needs_rehash else None)
    return user


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
def create_access_token(user: UserRecord, session_started_at: Optional[int] = None) -> Tuple[str, int]:
    """Return ``(token, expires_in_seconds)``."""
    settings = get_settings()
    now = int(time.time())
    ttl = settings.access_token_ttl_minutes * 60
    sat = session_started_at or now
    # never outlive the absolute session cap
    exp = min(now + ttl, sat + settings.session_max_hours * 3600)
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": user.id,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": exp,
        "sat": sat,
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm), max(exp - now, 0)


def decode_token(token: str) -> Dict[str, Any]:
    """Validate signature, expiry, issuer and audience. Raises ``UnauthorizedError``."""
    settings = get_settings()
    try:
        return jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "jti"]},
        )
    except jwt.PyJWTError as exc:
        AUTH_EVENTS.labels(event="token_invalid").inc()
        raise UnauthorizedError("Invalid or expired token") from exc


class TokenRevocations:
    """Revoked token ids (Redis with in-process fallback)."""

    def __init__(self) -> None:
        self._local: Dict[str, float] = {}
        self._lock = threading.Lock()

    def revoke(self, jti: str, exp: int) -> None:
        ttl = max(int(exp - time.time()), 1)
        client = get_redis()
        if client is not None:
            try:
                client.setex(f"crag:auth:revoked:{jti}", ttl, "1")
                return
            except redis.RedisError as exc:
                logger.warning("Token revocation fell back to local memory: %s", type(exc).__name__)
        with self._lock:
            now = time.time()
            self._local = {k: v for k, v in self._local.items() if v > now}
            self._local[jti] = exp

    def is_revoked(self, jti: str) -> bool:
        client = get_redis()
        if client is not None:
            try:
                if client.exists(f"crag:auth:revoked:{jti}"):
                    return True
            except redis.RedisError as exc:
                logger.warning("Revocation lookup failed: %s", type(exc).__name__)
        with self._lock:
            return self._local.get(jti, 0) > time.time()


_revocations = TokenRevocations()


def get_revocations() -> TokenRevocations:
    return _revocations


# ---------------------------------------------------------------------------
# Principal + FastAPI dependencies
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Principal:
    user_id: str
    username: str
    role: str
    token_id: Optional[str] = None
    token_exp: Optional[int] = None
    session_started_at: Optional[int] = None
    anonymous: bool = False

    def has_role(self, minimum: str) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK[minimum]


# Returned when AUTH_ENABLED=false (development/test only; rejected in production).
ANONYMOUS_ADMIN = Principal(user_id="anonymous", username="anonymous", role="admin", anonymous=True)

_bearer = HTTPBearer(auto_error=False)


def principal_from_token(token: str) -> Principal:
    """Full validation: signature, revocation, user still active, password not changed since issue."""
    claims = decode_token(token)
    if get_revocations().is_revoked(claims["jti"]):
        AUTH_EVENTS.labels(event="token_revoked").inc()
        raise UnauthorizedError("Session has been signed out")
    user = get_user_store().get_by_id(claims["sub"])
    if user is None or not user.is_active:
        AUTH_EVENTS.labels(event="token_invalid").inc()
        raise UnauthorizedError("Invalid or expired token")
    if user.password_changed_at and claims["iat"] < int(user.password_changed_at.timestamp()):
        AUTH_EVENTS.labels(event="token_invalid").inc()
        raise UnauthorizedError("Session expired, please sign in again")
    return Principal(
        user_id=user.id,
        username=user.username,
        role=user.role,  # from the DB, not the token
        token_id=claims["jti"],
        token_exp=int(claims["exp"]),
        session_started_at=int(claims.get("sat", claims["iat"])),
    )


def get_current_principal(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Principal:
    if not get_settings().auth_enabled:
        request.state.user_id = ANONYMOUS_ADMIN.user_id
        return ANONYMOUS_ADMIN
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        AUTH_EVENTS.labels(event="token_invalid").inc()
        raise UnauthorizedError("Authentication required")
    principal = principal_from_token(credentials.credentials)
    request.state.user_id = principal.user_id
    return principal


def require_role(minimum: str):
    """Dependency factory: ``Depends(require_role("editor"))``."""
    if minimum not in ROLE_RANK:
        raise ValueError(f"unknown role {minimum}")

    def dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        if not principal.has_role(minimum):
            AUTH_EVENTS.labels(event="forbidden").inc()
            raise ForbiddenError(f"This action requires the '{minimum}' role.")
        return principal

    dependency.__name__ = f"require_{minimum}"
    return dependency


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------
def ensure_bootstrap_admin() -> bool:
    """Create the initial admin from ``BOOTSTRAP_ADMIN_*`` when it does not exist.

    Never overwrites an existing account's password.  Returns True if created.
    """
    settings = get_settings()
    store = get_user_store()
    username, password = settings.bootstrap_admin_username, settings.bootstrap_admin_password
    if username and password and store.get_by_username(username) is None:
        validate_password_policy(password, username)
        store.create(username, hash_password(password), role="admin")
        logger.info("Bootstrap admin created", extra={"username": normalize_username(username)})
        return True
    if settings.auth_enabled and store.count() == 0:
        logger.warning(
            "Authentication is enabled but no users exist. Create one with "
            "`python -m app.cli users create --username <name> --role admin` "
            "or set BOOTSTRAP_ADMIN_USERNAME / BOOTSTRAP_ADMIN_PASSWORD."
        )
    return False
