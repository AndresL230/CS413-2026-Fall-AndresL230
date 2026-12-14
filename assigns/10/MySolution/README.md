# LAMBDA-studio Database Service (Assign09)

An in-memory REST service that stores LAMBDA-studio **programs** and **test
collections** (ordered lists of test cases). The browser studio uses it to
save, reopen and edit programs and to organize test cases. To run a
collection, the studio sends each stored case to the LAMBDA3 service from
Assign07. The database service never parses or runs LAMBDA source.

> **Data lives only in memory.** Everything saved is kept in ordinary Python
> data structures inside the service process. It survives browser reloads
> while the service keeps running, and it is **permanently lost when the
> service stops or restarts**. There is no file, database, or browser-storage
> copy. The studio shows this notice on every page.

The contract is [`API.md`](API.md), and the formal schemas are in
[`openapi.yaml`](openapi.yaml) (OpenAPI 3.1). [`TESTING.md`](TESTING.md)
maps each required behavior to test names and records the observed results.
[`AI-TRANSCRIPT.md`](AI-TRANSCRIPT.md) records how AI was used and reviewed.

## Versions

| Component | Version |
| --- | --- |
| Python | 3.12 or later required (developed on 3.14.10; full suite also passes on 3.13.18 and 3.12.16) |
| Flask | 3.1.3 |
| Werkzeug | 3.1.9 |
| pytest | 9.2.0 |
| Node.js | 18 or later, only for the studio integration test (tested on 22.23.5); no npm packages |
| LAMBDA3 service | Assign07 (`../../07/MySolution`), unmodified |
| Browser | any current browser with ES modules (studio is plain HTML/JS, no build step) |

All Python dependencies are pinned in [`requirements.txt`](requirements.txt).
Assign07 has the same pinned dependencies, so one virtual environment can run all three services.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser: LAMBDA-studio (studio/static)"]
    UI["UI views<br/>programs.js · collections.js"]
    Runner["test runner<br/>testing.js (pure)"]
    Storage["storage adapter<br/>storage.js<br/>(only module that knows REST routes,<br/>ETag / If-Match, cursors, errors)"]
    L3A["LAMBDA3 adapter<br/>lambda3.js (JSON-RPC)"]
    UI --> Storage
    UI --> Runner
    Runner --> L3A
  end

  Proxy["studio server :8002<br/>studio_server.py<br/>static files + same-origin proxy"]

  subgraph DB["database service :8001 (server.py, studio_db/)"]
    Routes["routes.py<br/>HTTP, status codes, ETag"]
    Valid["validation.py<br/>bodies, params, limits"]
    Service["service.py<br/>business rules, revisions,<br/>uniqueness, capacity"]
    Snap["snapshots.py<br/>list cursors"]
    Store[("store.py<br/>InMemoryStore<br/>dicts + one lock")]
    Routes --> Valid --> Service
    Service --> Store
    Service --> Snap
  end

  L3["LAMBDA3 service :8000<br/>Assign07 /rpc"]

  Storage -- "REST /api/v1/..." --> Proxy
  L3A -- "JSON-RPC /rpc" --> Proxy
  Proxy -- "/api/v1/*" --> Routes
  Proxy -- "/rpc" --> L3
```

- The **studio server** exists because neither backend sends CORS headers.
  The browser only talks to one origin. The studio server copies requests
  and responses unchanged ([`API.md` §2.3](API.md)). It has no storage and
  no LAMBDA logic.
- The **database service** and **LAMBDA3** never talk to each other. Test
  execution happens in the studio: it reads the stored cases and sends each
  case's source snapshot to LAMBDA3.
- The storage layer is replaceable. `service.py` depends only on the small
  store interface in `store.py` (`transaction`, `get`, `put`, `delete`,
  `list`, `count`). `InMemoryStore` (dicts plus one lock) is the only
  backend.

## Layout

```
MySolution/
  server.py              database service entry point (127.0.0.1:8001)
  studio_server.py       studio: static client + proxy (127.0.0.1:8002)
  studio_db/
    config.py            host, port, every documented limit
    routes.py            Flask routes: HTTP only, no business rules
    validation.py        request bodies, query parameters, size limits
    service.py           business rules: revisions, uniqueness, capacity, cases
    store.py             InMemoryStore (dicts + threading.Lock)
    snapshots.py         list snapshots behind opaque cursors (TTL + LRU cap)
    models.py            immutable records and their JSON representations
    errors.py            API errors and the JSON error envelope
  studio/static/
    index.html, app.css  the studio page
    storage.js           storage adapter (all REST/HTTP details)
    lambda3.js           LAMBDA3 JSON-RPC adapter
    testing.js           test runner: snapshots, judging, summary (no DOM, no fetch)
    programs.js          Programs tab
    collections.js       Collections tab and test runs
    dom.js, main.js      DOM helpers, wiring, service-status checks
  tests/                 pytest suite (test_01 .. test_09), studio_demo.mjs (used by test_09),
                         studio_walkthrough.py (manual browser check of the 5 studio flows)
  API.md, openapi.yaml   contract
```

## Setup

From the repository root:

```bash
python3 -m venv assigns/09/MySolution/.venv
assigns/09/MySolution/.venv/bin/pip install -r assigns/09/MySolution/requirements.txt
```

The `.venv` directory is in `.gitignore`.

## Tests

```bash
cd assigns/09/MySolution
.venv/bin/python -m pytest -v
```

Expected: **263 passed**. `test_01` to `test_08` (257 tests) call the
database service through the Flask HTTP test client and need only the
Python packages.

`test_09` (6 tests, the studio integration demo) has two extra
requirements:

- **Node.js 18 or later** on `PATH` (tested on 22.23.5). Node 18 is the
  first version with a built-in `fetch`, which the studio's adapters use.
  No npm packages are needed.
- **The Assign07 LAMBDA3 service** at `../../07/MySolution`, relative to
  this folder. Set `LAMBDA3_DIR` to use another location.

`test_09` starts LAMBDA3, the database service and the studio server as
real processes on free ports, so it does not conflict with services you
already have running. It then runs `tests/studio_demo.mjs` with Node, which
uses the studio's own adapter and runner modules. If Node is missing or too
old, or Assign07 is not found, those 6 tests are **skipped** and the reason
is shown with `pytest -rs`. The rest of the suite still runs
(`257 passed, 6 skipped`).

### Manual browser walkthrough (optional)

`tests/studio_walkthrough.py` checks the five studio flows (programs,
stale-revision conflict, collections, running against LAMBDA3, unsaved
edits and a stopped service) by driving the real page in headless
Chromium. It is not part of pytest. It needs Playwright, which is not in
`requirements.txt`, and the three services running (next section). It
stops and restarts LAMBDA3 and the database during the outage checks, so
start with a fresh database:

```bash
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python tests/studio_walkthrough.py
```

Details and the last observed result are in [`TESTING.md`](TESTING.md).

## Starting the services

Use three terminals, all from the repository root:

```bash
# 1. LAMBDA3 service (Assign07)         -> http://127.0.0.1:8000/rpc
assigns/09/MySolution/.venv/bin/python assigns/07/MySolution/server.py

# 2. database service (this assignment) -> http://127.0.0.1:8001/api/v1
cd assigns/09/MySolution && .venv/bin/python server.py

# 3. studio server                      -> http://127.0.0.1:8002/
cd assigns/09/MySolution && .venv/bin/python studio_server.py
```

Then open **<http://127.0.0.1:8002/>**. Start LAMBDA3 from the repository
root as shown. Running the venv's Python through a `../..` path from inside
`assigns/07` still works, but prints harmless `sys.prefix` warnings.

| URL | What |
| --- | --- |
| `http://127.0.0.1:8002/` | the studio (open this in the browser) |
| `http://127.0.0.1:8001/api/v1` | database REST API (direct; used by tests and curl) |
| `http://127.0.0.1:8002/api/v1` | the same API through the studio's proxy |
| `http://127.0.0.1:8000/rpc` | LAMBDA3 JSON-RPC (Assign07) |

The studio server reads `STUDIO_PORT`, `STUDIO_DB_URL` and
`STUDIO_LAMBDA_URL` if they are set. If a backend is down, it answers
`502` with code `upstream_unavailable`, and the studio shows which service
is unreachable.

## Using the studio

- **Programs tab.** The list shows saved programs. Use **New program**, type
  a name and source, and **Save**. Click a program to open it, edit it, and
  **Save** again. **Run** sends the editor's source to LAMBDA3. Unsaved edits
  show **● Unsaved changes**, a dot on the tab, and a `●` in the page title.
  Switching away or reloading the page asks for confirmation first.
- **Stale revisions.** If the program was saved elsewhere since you opened
  it, **Save** is refused (`409`) and nothing is overwritten. A panel shows
  the server copy next to your edits, which stay in the editor. **Reload
  server copy** replaces your edits with the newer version.
- **Collections tab.** Create a named collection, then add, edit or delete
  cases. A case has a name, source (typed in, or copied from a saved program
  as a snapshot), and an expected outcome: a value, a syntax error, or a
  type error. **Reload from service** fetches the collection from the service again.
- **Running a collection.** Each case is sent to LAMBDA3 in order. Every case
  gets a result (PASS, FAIL, ERROR, TIMEOUT, NOT RUN), and one failure never
  stops the others. A summary line counts each kind. Each result keeps the
  case ID and the exact source that was sent. If a case is edited during or
  after the run, its result is marked as being about the older source.
- **Service down.** A banner appears when the database cannot be reached. It
  explains that saved data is gone if the service stopped. Unsaved edits
  stay in the page.

## Limits

| Limit | Value | When exceeded |
| --- | --- | --- |
| HTTP request body | 1 MiB | `413` |
| `name` (trimmed) | 1–100 characters | `400 invalid_request` |
| `source` | 1–32,768 characters, not blank (same as LAMBDA3's limit) | `400` |
| `description` | 0–2,000 characters | `400` |
| `expected.value` | 0–32,768 characters | `400` |
| page size `limit` | 1–100, default 50 | `400` |
| programs | 500 | `409 capacity_limit` |
| collections | 100 | `409 capacity_limit` |
| cases per collection | 100 | `409 capacity_limit` |
| cases across all collections | 2,000 | `409 capacity_limit` |
| live list snapshots | 64, idle expiry after 10 minutes | oldest evicted; its cursors return `400`, problem `expired` |

All limits are defined in `studio_db/config.py` and documented in
[`API.md` §9](API.md).

## Examples (curl)

These are real responses from the running service. IDs and times will differ.

```bash
B=http://127.0.0.1:8001/api/v1

curl -s $B/health
# {"status": "ok", "version": "1.0"}

curl -si -X POST $B/programs -H 'Content-Type: application/json' \
     -d '{"name": "answer", "source": "20 + 22"}'
# HTTP/1.1 201 CREATED
# ETag: "1"
# Location: /api/v1/programs/prg_e8ca7c62be77d7b5
# {"program": {"id": "prg_e8ca7c62be77d7b5", "name": "answer", "source": "20 + 22",
#   "description": "", "created_at": "2026-12-01T04:26:00.980Z",
#   "updated_at": "2026-12-01T04:26:00.980Z", "revision": 1}}

curl -si -X PUT $B/programs/prg_e8ca7c62be77d7b5 -H 'Content-Type: application/json' \
     -H 'If-Match: "1"' -d '{"name": "answer", "source": "6 * 7"}'
# HTTP/1.1 200 OK
# ETag: "2"
# {"program": {..., "source": "6 * 7", ..., "revision": 2}}

# the same update again, still sending the old revision:
curl -si -X PUT $B/programs/prg_e8ca7c62be77d7b5 -H 'Content-Type: application/json' \
     -H 'If-Match: "1"' -d '{"name": "answer", "source": "40 + 2"}'
# HTTP/1.1 409 CONFLICT
# ETag: "2"
# {"error": {"code": "revision_conflict",
#   "message": "If-Match revision 1 does not match current revision 2", "current_revision": 2}}

curl -si "$B/programs?limit=0"
# HTTP/1.1 400 BAD REQUEST
# {"error": {"code": "invalid_request", "message": "limit must be an integer from 1 to 100",
#   "details": {"location": "query", "field": "limit", "problem": "out_of_range", "max": 100, "actual": 0}}}

curl -si -X POST $B/collections -H 'Content-Type: application/json' -d '{"name": "arithmetic"}'
# HTTP/1.1 201 CREATED
# ETag: "1"
# {"collection": {"id": "col_a16bbf264d731cdc", "name": "arithmetic", ..., "revision": 1, "cases": []}}

curl -si -X POST $B/collections/col_a16bbf264d731cdc/cases -H 'Content-Type: application/json' \
     -H 'If-Match: "1"' \
     -d '{"name": "bad add", "source": "1 + true", "expected": {"kind": "error", "category": "type"}}'
# HTTP/1.1 201 CREATED
# ETag: "2"
# {"collection": {..., "revision": 2, "cases": [{"id": "...", "name": "bad add", ...}]}}

curl -si -X DELETE $B/programs/prg_e8ca7c62be77d7b5 -H 'If-Match: "2"'
# HTTP/1.1 204 NO CONTENT
```

[`API.md` §13](API.md) has a full example for every route, error code and
status.

## Limitations

- Single user, local only (binds `127.0.0.1`), with no authentication.
- No persistence. A restart empties the database, and old IDs and cursors
  stop working (`404` / `400 expired`). There is no export/import.
- The studio runs cases one at a time. LAMBDA3 stops each case after
  5 seconds, so a slow case is reported as TIMEOUT, not as a failure.
