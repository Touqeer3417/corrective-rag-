"""Thread-safe lazy singletons with a global reset hook (for tests).

The original ``global _x; if _x is None: _x = X()`` getters race when the
warmup thread and the first request initialise the same heavy model at the
same time (two model loads, 2x memory).  ``@singleton`` uses double-checked
locking and registers the getter so tests can reset all of them at once.
"""
import threading
from functools import wraps
from typing import Any, Callable, List, TypeVar

T = TypeVar("T")

_registry: List["_Singleton"] = []
_registry_lock = threading.Lock()


class _Singleton:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._instance: Any = None
        self._created = False
        self._lock = threading.Lock()
        with _registry_lock:
            _registry.append(self)

    def get(self) -> Any:
        if self._created:
            return self._instance
        with self._lock:
            if not self._created:
                self._instance = self._factory()
                self._created = True
        return self._instance

    def reset(self) -> None:
        with self._lock:
            instance, self._instance, self._created = self._instance, None, False
        # Release resources held by the old instance (redis clients expose
        # close(), SQLAlchemy engines dispose()).
        for method_name in ("close", "dispose"):
            method = getattr(instance, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:  # pragma: no cover - best effort
                    pass
                break

    def override(self, instance: Any) -> None:
        """Install a ready-made instance (test doubles, e.g. fakeredis)."""
        with self._lock:
            self._instance = instance
            self._created = True

    @property
    def created(self) -> bool:
        return self._created


def singleton(factory: Callable[[], T]) -> Callable[[], T]:
    """Decorator turning a zero-arg factory into a lazily created singleton.

    The returned callable exposes ``.reset()``, ``.override(instance)`` and
    ``.is_created()``.
    """
    holder = _Singleton(factory)

    @wraps(factory)
    def getter() -> T:
        return holder.get()

    getter.reset = holder.reset  # type: ignore[attr-defined]
    getter.override = holder.override  # type: ignore[attr-defined]
    getter.is_created = lambda: holder.created  # type: ignore[attr-defined]
    return getter


def reset_all_singletons() -> None:
    """Drop every registered singleton (used by the test-suite)."""
    with _registry_lock:
        items = list(_registry)
    for item in items:
        item.reset()
