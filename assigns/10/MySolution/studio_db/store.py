"""Storage interface. The backend is SQLite (sqlite_store.SQLiteStore).

The store only keeps records. It knows nothing about HTTP, validation,
revisions, or limits. Those rules belong to the service layer.

Every record operation is scoped to an owner (an account ID): a record owned
by someone else is invisible, exactly as if it did not exist. The only
unscoped operation is `id_exists`, used when generating new IDs, because
program, collection, and case IDs are unique across all accounts.

Callers must wrap every sequence of calls that has to be atomic, and every
read that has to see one consistent state, in `transaction(write=...)`.
"""

from abc import ABC, abstractmethod

PROGRAMS = "programs"
COLLECTIONS = "collections"
CASES = "cases"
KINDS = (PROGRAMS, COLLECTIONS)


class NameTaken(Exception):
    """A write hit a name UNIQUE constraint (the backstop behind the service's
    own checks). `kind` is PROGRAMS, COLLECTIONS, or CASES."""

    def __init__(self, kind):
        super().__init__(f"name already taken in {kind}")
        self.kind = kind


class Store(ABC):
    @abstractmethod
    def transaction(self, write):
        """Context manager for one transaction.

        write=True: exclusive writer transaction (BEGIN IMMEDIATE); committed on
        normal exit, rolled back on any exception. write=False: read
        transaction, one consistent snapshot. Nested calls on the same thread
        join the outer transaction; a write nested inside a read is an error.
        """

    @abstractmethod
    def id_exists(self, kind, record_id):
        """True if any account has a record of `kind` (PROGRAMS, COLLECTIONS,
        or CASES) with this ID. Not owner-scoped."""

    @abstractmethod
    def get(self, kind, owner_id, record_id):
        """The owner's record (a collection includes its ordered cases), or None."""

    @abstractmethod
    def list(self, kind, owner_id):
        """The owner's records of a kind, in creation order (oldest first)."""

    @abstractmethod
    def count(self, kind, owner_id):
        """Number of the owner's records of a kind."""

    @abstractmethod
    def count_cases(self, owner_id):
        """Number of cases across all of the owner's collections."""

    @abstractmethod
    def name_taken(self, kind, owner_id, name, exclude_id=None):
        """True if another of the owner's records of `kind` has exactly this name."""

    @abstractmethod
    def insert(self, kind, owner_id, record):
        """Add a new record (and, for a collection, its cases) at the end of
        the creation order. Raises NameTaken on a name collision."""

    @abstractmethod
    def put(self, kind, owner_id, record):
        """Replace the owner's existing record with the same ID, keeping its
        creation position. For a collection, the stored cases are replaced by
        record.cases in that order. Raises LookupError if the owner has no such
        record, NameTaken on a name collision."""

    @abstractmethod
    def delete(self, kind, owner_id, record_id):
        """Remove the owner's record (a collection's cases go with it).
        Raises LookupError if the owner has no such record."""
