"""Atomic behavior under concurrent update attempts on SQLite.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"atomicity ... remain correct per account" (API.md §18).

Each round starts two threads. Each thread uses its own test client (its own
browser), signed in as the same account (alice) with its own session and
CSRF token, and its own per-thread SQLite connection. Both wait on a barrier
and then send a mutation with the same If-Match. Exactly one must succeed
(200/201), the other must get 409 revision_conflict, and the revision must go
up by exactly one. The serialization comes from `BEGIN IMMEDIATE` (API.md
§18), not from a Python lock.

The critical section is short, so with Python's default 5 ms thread switch
interval two threads almost never interleave inside it. The autouse fixture
below makes the interpreter switch threads about every microsecond during
these tests. This was checked: with write transactions opened as plain
deferred `BEGIN` instead of `BEGIN IMMEDIATE`, these tests fail on every run.
"""

import sys
import threading

import pytest

from conftest import VALUE_42, etag

ROUNDS = 200


@pytest.fixture(autouse=True)
def frequent_thread_switches():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(old)


@pytest.fixture
def browsers(test_app, api):
    """Two more browsers signed in as alice (the `api` fixture's account)."""
    pair = []
    for _ in range(2):
        b = test_app.client()
        assert b.login("alice").status_code == 200
        pair.append(b)
    return pair


def _race(browsers, send):
    """Run send(api, index) in two threads released together; return both responses."""
    barrier = threading.Barrier(2)
    results = [None, None]
    errors = []

    def worker(i):
        api = browsers[i]
        try:
            barrier.wait(timeout=5)
            results[i] = send(api, i)
        except Exception as exc:  # surface thread failures in the main thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors, errors
    assert all(r is not None for r in results)
    return results


def test_concurrent_program_puts_with_same_revision_exactly_one_succeeds(browsers, api):
    p = api.create_program(name="race", source="0")
    path = f"/programs/{p['id']}"
    for round_no in range(ROUNDS):
        rev = round_no + 1

        def send(client_api, i, rev=rev):
            return client_api.put(path, {"name": "race", "source": f"round {rev} writer {i}"},
                                  if_match=etag(rev))

        responses = _race(browsers, send)
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [200, 409], (round_no, statuses)
        winner = next(r for r in responses if r.status_code == 200)
        loser = next(r for r in responses if r.status_code == 409)
        assert winner.get_json()["program"]["revision"] == rev + 1
        assert loser.get_json()["error"]["code"] == "revision_conflict"
        assert loser.get_json()["error"]["current_revision"] == rev + 1

        stored = api.get(path)
        assert stored.headers["ETag"] == etag(rev + 1)
        assert stored.get_json()["program"] == winner.get_json()["program"]


def test_concurrent_case_adds_with_same_revision_exactly_one_succeeds(browsers, api):
    c = api.create_collection(name="race")
    path = f"/collections/{c['id']}"
    for round_no in range(ROUNDS // 4):  # stays under the 100-cases-per-collection cap
        rev = round_no + 1

        def send(client_api, i, rev=rev):
            return client_api.post(f"{path}/cases",
                                   {"name": f"r{rev}w{i}", "source": "1",
                                    "expected": VALUE_42},
                                   if_match=etag(rev))

        responses = _race(browsers, send)
        assert sorted(r.status_code for r in responses) == [201, 409], round_no
        stored = api.get(path).get_json()["collection"]
        assert stored["revision"] == rev + 1
        assert len(stored["cases"]) == round_no + 1  # exactly one case added


@pytest.mark.parametrize("round_no", range(20))
def test_concurrent_delete_and_put_with_same_revision_exactly_one_succeeds(browsers, api,
                                                                           round_no):
    p = api.create_program(name=f"victim{round_no}")
    path = f"/programs/{p['id']}"

    def send(client_api, i):
        if i == 0:
            return client_api.delete(path, if_match='"1"')
        return client_api.put(path, {"name": "renamed", "source": "1"}, if_match='"1"')

    deleted, updated = _race(browsers, send)
    outcomes = {deleted.status_code, updated.status_code}
    # Delete first: the put finds no record (404). Put first: the delete is stale (409).
    assert outcomes in ({204, 404}, {200, 409}), outcomes
    final = api.get(path)
    if deleted.status_code == 204:
        assert final.status_code == 404
    else:
        assert final.get_json()["program"]["revision"] == 2
