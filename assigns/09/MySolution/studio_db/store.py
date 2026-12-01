"""Storage layer: a small replaceable interface and the in-memory backend.

The store only keeps records. It knows nothing about HTTP, validation,
revisions, names, or limits. Those rules belong to the service layer.
"""

import threading
from abc import ABC, abstractmethod

PROGRAMS = "programs"
COLLECTIONS = "collections"
KINDS = (PROGRAMS, COLLECTIONS)


class Store(ABC):
    """Keyed record storage for each kind ("programs", "collections").

    Callers must hold transaction() around every sequence of calls that has to
    be atomic. Implementations do not lock individual calls.
    """

    @abstractmethod
    def transaction(self):
        """Context manager giving exclusive access to the store."""

    @abstractmethod
    def get(self, kind, record_id):
        """Return the record, or None."""

    @abstractmethod
    def put(self, kind, record):
        """Insert a new record or replace the one with the same id.

        Replacing keeps the record's position in the creation order.
        """

    @abstractmethod
    def delete(self, kind, record_id):
        """Remove the record. It is an error if it does not exist."""

    @abstractmethod
    def list(self, kind):
        """All records of a kind, in creation order (oldest first), as a new list."""

    @abstractmethod
    def count(self, kind):
        """Number of records of a kind."""


class InMemoryStore(Store):
    """Ordinary dicts in process memory. Contents are lost when the process stops.

    Python dicts keep insertion order. Assigning to an existing key keeps its
    position, so dict order is creation order.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._tables = {kind: {} for kind in KINDS}

    def transaction(self):
        return self._lock

    def get(self, kind, record_id):
        return self._tables[kind].get(record_id)

    def put(self, kind, record):
        self._tables[kind][record.id] = record

    def delete(self, kind, record_id):
        del self._tables[kind][record_id]

    def list(self, kind):
        return list(self._tables[kind].values())

    def count(self, kind):
        return len(self._tables[kind])
