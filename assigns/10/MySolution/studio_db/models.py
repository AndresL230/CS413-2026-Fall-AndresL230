"""Immutable records and their JSON representations.

Records are never modified in place. An update builds a new object with
dataclasses.replace() and writes it to the store. List snapshots can
therefore hold plain references and still show the captured state.

Records carry no owner field: ownership is a storage concern (the store's
owner-scoped operations), and representations stay as in Assign09.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Account:
    id: str  # "usr_" + 16 lowercase hex
    username: str  # trimmed, as entered (display form)
    username_key: str  # lowercase of username (unique)
    verifier: str = field(repr=False)  # full Argon2 PHC string; never printed
    created_at: str  # UTC ISO with ms + Z


@dataclass(frozen=True)
class Expected:
    kind: str  # "value" or "error"
    value: str | None = None  # when kind == "value"
    category: str | None = None  # "syntax" or "type" when kind == "error"

    def to_json(self):
        if self.kind == "value":
            return {"kind": "value", "value": self.value}
        return {"kind": "error", "category": self.category}


@dataclass(frozen=True)
class Program:
    id: str
    name: str
    source: str
    description: str
    created_at: str
    updated_at: str
    revision: int

    def to_json(self):
        return {
            "id": self.id,
            "name": self.name,
            "source": self.source,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class TestCase:
    __test__ = False  # not a pytest test class

    id: str
    name: str
    source: str
    expected: Expected
    description: str

    def to_json(self):
        return {
            "id": self.id,
            "name": self.name,
            "source": self.source,
            "expected": self.expected.to_json(),
            "description": self.description,
        }


@dataclass(frozen=True)
class Collection:
    id: str
    name: str
    description: str
    created_at: str
    updated_at: str
    revision: int
    cases: tuple[TestCase, ...] = ()

    def to_json(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "revision": self.revision,
            "cases": [c.to_json() for c in self.cases],
        }
