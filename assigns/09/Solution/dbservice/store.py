"""Replaceable process-local storage backend."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, ContextManager, Iterator, Protocol


class Store(Protocol):
    """Minimal repository state/transaction interface for service replacement."""

    programs: dict[str, dict[str, Any]]
    collections: dict[str, dict[str, Any]]
    snapshots: dict[str, tuple[dict[str, Any], ...]]
    cursors: dict[str, tuple[str, int]]

    def transaction(self) -> ContextManager[None]: ...


class InMemoryStore:
    """Raw state and transaction lock; domain policy lives in DatabaseService."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.programs: dict[str, dict[str, Any]] = {}
        self.collections: dict[str, dict[str, Any]] = {}
        self.snapshots: dict[str, tuple[dict[str, Any], ...]] = {}
        self.cursors: dict[str, tuple[str, int]] = {}

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Hold the state lock while one complete repository operation runs."""
        with self._lock:
            yield
