"""User persistence for authentication."""
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from sqlalchemy import func, select

from app.core.singleton import singleton
from app.db.models import USER_ROLES, User
from app.db.session import session_scope
from app.db.types import utcnow


@dataclass(frozen=True)
class UserRecord:
    id: str
    username: str
    password_hash: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: Optional[datetime]
    password_changed_at: Optional[datetime]


def _rec(u: User) -> UserRecord:
    return UserRecord(
        id=u.id,
        username=u.username,
        password_hash=u.password_hash,
        role=u.role,
        is_active=u.is_active,
        created_at=u.created_at,
        last_login_at=u.last_login_at,
        password_changed_at=u.password_changed_at,
    )


def normalize_username(username: str) -> str:
    return username.strip().lower()


class UserStore:
    def create(self, username: str, password_hash: str, role: str = "viewer") -> UserRecord:
        if role not in USER_ROLES:
            raise ValueError(f"role must be one of {USER_ROLES}")
        now = utcnow()
        user = User(
            id=str(uuid.uuid4()),
            username=normalize_username(username),
            password_hash=password_hash,
            role=role,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        with session_scope() as session:
            session.add(user)
        return _rec(user)

    def get_by_username(self, username: str) -> Optional[UserRecord]:
        with session_scope() as session:
            user = session.scalars(select(User).where(User.username == normalize_username(username))).first()
            return _rec(user) if user else None

    def get_by_id(self, user_id: str) -> Optional[UserRecord]:
        with session_scope() as session:
            user = session.get(User, user_id)
            return _rec(user) if user else None

    def list(self) -> List[UserRecord]:
        with session_scope() as session:
            return [_rec(u) for u in session.scalars(select(User).order_by(User.created_at))]

    def count(self) -> int:
        with session_scope() as session:
            return int(session.scalar(select(func.count()).select_from(User)) or 0)

    def count_active_admins(self) -> int:
        with session_scope() as session:
            return int(
                session.scalar(
                    select(func.count()).select_from(User).where(User.role == "admin", User.is_active.is_(True))
                )
                or 0
            )

    def record_login(self, user_id: str, new_hash: Optional[str] = None) -> None:
        with session_scope() as session:
            user = session.get(User, user_id)
            if user:
                user.last_login_at = utcnow()
                if new_hash:  # transparent rehash after parameter upgrades
                    user.password_hash = new_hash

    def update(
        self,
        user_id: str,
        *,
        role: Optional[str] = None,
        is_active: Optional[bool] = None,
        password_hash: Optional[str] = None,
    ) -> Optional[UserRecord]:
        with session_scope() as session:
            user = session.get(User, user_id)
            if user is None:
                return None
            now = utcnow()
            if role is not None:
                if role not in USER_ROLES:
                    raise ValueError(f"role must be one of {USER_ROLES}")
                user.role = role
            if is_active is not None:
                user.is_active = is_active
            if password_hash is not None:
                user.password_hash = password_hash
                user.password_changed_at = now
            user.updated_at = now
            return _rec(user)


@singleton
def get_user_store() -> UserStore:
    return UserStore()
