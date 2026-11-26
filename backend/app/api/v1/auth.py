"""Authentication & user administration endpoints."""
import time

from fastapi import APIRouter, Depends, Request, Response

from app.config import get_settings
from app.core.auth import (
    Principal,
    authenticate,
    create_access_token,
    get_current_principal,
    get_revocations,
    hash_password,
    require_role,
    validate_password_policy,
    verify_password,
)
from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.logging import get_logger
from app.core.metrics import AUTH_EVENTS
from app.core.rate_limit import client_ip, enforce
from app.schemas.auth import (
    ChangePasswordRequest,
    CreateUserRequest,
    LoginRequest,
    TokenResponse,
    UpdateUserRequest,
    UserListResponse,
    UserPublic,
)
from app.storage.user_store import UserRecord, get_user_store, normalize_username

logger = get_logger("api.auth")
router = APIRouter()


def _public(user: UserRecord) -> UserPublic:
    return UserPublic(
        id=user.id,
        username=user.username,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, response: Response) -> TokenResponse:
    """Exchange credentials for a short-lived bearer token."""
    settings = get_settings()
    # Throttle brute force per client address AND per target username.
    enforce("login_ip", client_ip(request), settings.rate_limit_login_ip, request)
    enforce("login_user", normalize_username(body.username), settings.rate_limit_login_user, request)

    user = authenticate(body.username, body.password)
    if user is None:
        AUTH_EVENTS.labels(event="login_failure").inc()
        logger.warning("Login failed", extra={"username": normalize_username(body.username)[:64]})
        raise UnauthorizedError("Invalid username or password")  # same message for unknown user / wrong password
    AUTH_EVENTS.labels(event="login_success").inc()
    token, expires_in = create_access_token(user)
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=token, expires_in=expires_in, user=_public(user))


@router.post("/refresh", response_model=TokenResponse)
def refresh(principal: Principal = Depends(get_current_principal)) -> TokenResponse:
    """Issue a new token for the same session (never beyond ``SESSION_MAX_HOURS``)."""
    settings = get_settings()
    user = get_user_store().get_by_id(principal.user_id)
    if user is None or principal.anonymous:
        raise UnauthorizedError()
    sat = principal.session_started_at or int(time.time())
    if time.time() - sat >= settings.session_max_hours * 3600:
        raise UnauthorizedError("Session expired, please sign in again")
    token, expires_in = create_access_token(user, session_started_at=sat)
    if principal.token_id and principal.token_exp:
        get_revocations().revoke(principal.token_id, principal.token_exp)  # the old token is retired
    return TokenResponse(access_token=token, expires_in=expires_in, user=_public(user))


@router.post("/logout", status_code=204)
def logout(principal: Principal = Depends(get_current_principal)) -> Response:
    if principal.token_id and principal.token_exp:
        get_revocations().revoke(principal.token_id, principal.token_exp)
    AUTH_EVENTS.labels(event="logout").inc()
    return Response(status_code=204)


@router.get("/me", response_model=UserPublic)
def me(principal: Principal = Depends(get_current_principal)) -> UserPublic:
    if principal.anonymous:  # AUTH_ENABLED=false (development)
        return UserPublic(id=principal.user_id, username=principal.username, role=principal.role)
    user = get_user_store().get_by_id(principal.user_id)
    if user is None:
        raise UnauthorizedError()
    return _public(user)


@router.post("/change-password", status_code=204)
def change_password(body: ChangePasswordRequest, principal: Principal = Depends(get_current_principal)) -> Response:
    if principal.anonymous:
        raise BadRequestError("Authentication is disabled.")
    store = get_user_store()
    user = store.get_by_id(principal.user_id)
    if user is None or not verify_password(user.password_hash, body.current_password)[0]:
        raise BadRequestError("The current password is incorrect.")
    validate_password_policy(body.new_password, user.username)
    store.update(user.id, password_hash=hash_password(body.new_password))  # invalidates all earlier tokens
    return Response(status_code=204)


# --------------------------------------------------------------------------
# Administration
# --------------------------------------------------------------------------
@router.get("/users", response_model=UserListResponse)
def list_users(_: Principal = Depends(require_role("admin"))) -> UserListResponse:
    return UserListResponse(users=[_public(u) for u in get_user_store().list()])


@router.post("/users", response_model=UserPublic, status_code=201)
def create_user(body: CreateUserRequest, _: Principal = Depends(require_role("admin"))) -> UserPublic:
    store = get_user_store()
    if store.get_by_username(body.username):
        raise ConflictError("A user with this name already exists.")
    validate_password_policy(body.password, body.username)
    return _public(store.create(body.username, hash_password(body.password), role=body.role))


@router.patch("/users/{user_id}", response_model=UserPublic)
def update_user(
    user_id: str, body: UpdateUserRequest, admin: Principal = Depends(require_role("admin"))
) -> UserPublic:
    store = get_user_store()
    target = store.get_by_id(user_id)
    if target is None:
        raise NotFoundError("User not found")
    demoting = (body.role is not None and body.role != "admin") or body.is_active is False
    if demoting and target.role == "admin" and target.is_active and store.count_active_admins() <= 1:
        raise ForbiddenError("The last active administrator cannot be demoted or deactivated.")
    if body.password is not None:
        validate_password_policy(body.password, target.username)
    updated = store.update(
        user_id,
        role=body.role,
        is_active=body.is_active,
        password_hash=hash_password(body.password) if body.password is not None else None,
    )
    assert updated is not None
    return _public(updated)
