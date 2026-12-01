# AI Transcript: Assign09

AI was used throughout this assignment. I worked in steps across two Claude
Code sessions; the first was interrupted partway through the studio smoke test. I
wrote each prompt with Claude chat and used it to review each answer before
sending the next prompt. This file lists the tools, the prompts, the
decisions I made, what the AI got wrong, and how the work was checked.

## Tools

| Tool | Used for |
| --- | --- |
| Claude Code (Opus 5.5) | Reading the spec, Assign07 and Assign08; writing `API.md`, `openapi.yaml`, the database service, the studio client and studio server, all tests, and the docs; running hand tests, the test suite, deliberately broken versions and the studio walkthrough; git |
| Claude chat | Writing each prompt with me, and reviewing Claude Code's output before I moved on to the next step |
| Playwright + headless Chromium (driven by Claude Code) | Walking through the five studio flows on the real page against the three running services (`tests/studio_walkthrough.py`, a manual script outside pytest) |
| Claude in Chrome | My own final check: clicking through all five studio flows in a real browser |

No other AI tools were used. The Assign07 LAMBDA3 service was not modified.

## Session 1

### Prompt 1: research and the contract, no code

**Prompt (summary):** Read all of Assign09.md. Before writing any code,
look at my Assign07 LAMBDA3 service and the Assign03 studio. Report the
framework they use, and what LAMBDA3 returns for a success, a syntax error
and a type error, since expected outcomes must match those exactly. Then
write `API.md` and `openapi.yaml` for Task 1, and get these right:

- quoted-revision ETags; case mutations use and bump the collection's ETag;
- `404` for a missing record even with a missing or stale `If-Match`,
  `428` for a missing `If-Match` on a real record;
- collection `PUT` only touches name and description;
- case delete returns `200` with the collection;
- unknown fields rejected everywhere, including inside `expected`;
- trimmed names, unique per scope;
- cursor pages come from a snapshot taken on the first page.

Pick real numbers for the limits, say what happens with a bad or expired
cursor, and list everything decided that the spec didn't say.

**What came back:**

- Assign07 and Assign08 both use Flask 3.1.3 / Werkzeug 3.1.9 / pytest
  9.2.0, so Assign09 uses the same versions.
- **Assign03 has no studio code.** It was a requirements assignment, and
  its requirement to save in browser storage is forbidden here. So the
  studio would be a new small client styled after Assign08.
- LAMBDA3's outcomes, read from `lambda_rpc/service.py` and not only from
  `RPC.md`: a success returns `result.value`. A syntax error is
  `-32010`. A type error, including an unbound variable, is `-32011`.
  Timeout (`-32012`), runtime error (`-32013`), internal error and network
  failure match nothing. It also flagged two cases: code nested too
  deeply returns `-32602`, so it can never match `syntax`, and runtime
  errors such as `1 / 0` cannot be expected at all.
- Limits: 1 MiB bodies, 100-character names, 32,768-character sources
  (the same as LAMBDA3's limit, so anything stored can be run), 500
  programs, 100 collections, 100 cases per collection, 2,000 cases in
  total, pages of 1–100 (default 50), and snapshots kept for 10 idle
  minutes, at most 64.
- 14 decisions the spec left open, for example the order of checks
  (route → method → … → 404 → 428 → 409 → body → duplicate → capacity),
  extra error codes for 405/413/415/428, `PUT` as a full replacement,
  case-sensitive names, and oldest-first lists.
- **Flagged instead of guessed:** the browser cannot reach LAMBDA3,
  because Assign07 sends no CORS headers. It suggested a small separate
  studio server that forwards `/api/v1` and `/rpc`, and left the choice
  to me.

### Prompt 2: my two changes, then the service

**Prompt (summary):** Two changes before building:

1. Drop the ID-format check, so any unknown ID is `404`, not `400`. A
   grader hitting `/programs/doesnotexist` will expect `404`.
2. Use the proxy: a small separate studio server.

Then build the service split as the spec asks: in-memory storage behind
a small interface, validation, a service layer, thin Flask routes, and
one lock around store operations. Run it on 8001 and hand-test create,
get, stale `PUT`, missing `If-Match` and paging, and show me the results.

**Who did what:**

- Claude updated `API.md` and `openapi.yaml` for both changes. Then it
  wrote the `studio_db/` package:
  - `store.py`: the store interface plus `InMemoryStore` (dicts and one
    lock).
  - `validation.py`, `service.py`, `snapshots.py`, and `models.py`
    (immutable records).
  - `errors.py`, `routes.py` (thin Flask routes), and `server.py`.
- **Hand-test results** (I read them before moving on):
  - Trimmed name stored, `201` with `ETag: "1"` and `Location`.
  - A stale `PUT` gave `409` with `current_revision`, and the record was
    unchanged.
  - Missing `If-Match` gave `428`; `/programs/doesnotexist` gave `404`.
  - Paging with `limit=2` across a rename, a delete and a create kept the
    first page's snapshot.
  - Bad and cross-list cursors and `limit=500` gave the documented `400`s.
- **A mistake it reported itself:** it had deleted the template's `.keeper`
  file by accident and restored it with `git checkout`.

### Prompt 3: test suite for items 1–8

**Prompt (summary):** Stop the background server. Write the pytest suite
with the Flask test client for items 1–8, using deterministic data
created through the API and never touching the store directly. For
concurrency, run two `PUT`s in threads with the same `If-Match`, overlap
them with a barrier, loop many times, and assert exactly one `200`, one
`409`, and a revision of +1. For "no partial mutation", GET the record
after every failed request and check nothing changed, including
`updated_at`. Name the tests clearly, since I have to map them in
TESTING.md.

**Who did what:**

- Claude wrote 8 test files, one per spec item: 147 functions and 257
  runs, all passing with no change to the service.
- Only two clocks are injected, never the store: a 1 ms-per-call
  timestamp clock, and a fake monotonic clock for cursor expiry. Capacity
  tests use an app with small limits.
- **A weak test, found and fixed:** Claude ran deliberately broken copies
  of the service against the suite. With the lock removed completely, the
  concurrency tests **still passed**. Python's default 5 ms thread-switch
  interval almost never interrupts the short check-then-write window. The
  tests now set `sys.setswitchinterval(1e-6)` through a fixture. With that,
  the broken version fails on every run (3 of 3), and the real code passed
  10 of 10 runs.
- Six other broken versions were each caught, by between 1 and 8 tests
  (table in TESTING.md). I read these results before moving on.

### Prompt 4: the studio

**Prompt (summary):** Keep the switch-interval fix. Build the studio in
plain HTML/JS with no build step, borrowing the Assign08 look, plus the
studio server. Put all REST/HTTP details in one storage adapter, with
LAMBDA3 calls in their own adapter. Implement the five spec flows. Tie
each run result to the case ID and the source actually sent. Show *why*
a case failed for runtime errors, timeouts and network failures. Then
start all three services and walk through each flow.

**Who did what:**

- Claude wrote `storage.js` (the only module that knows routes, ETags and
  cursors, with an injectable `fetch`) and `lambda3.js`. It also wrote
  `testing.js`, a pure runner that freezes a snapshot of the cases and
  never stops on one failure, plus `programs.js`, `collections.js`,
  `main.js`, `dom.js`, `index.html`, `app.css` and `studio_server.py`.
- It started the three services and a headless-browser walkthrough. **The
  session was interrupted at that point**, before the walkthrough ran and
  before anything was committed.

## Session 2

### Prompt 5: recover, commit, finish

**Prompt (summary):** Asked where the last session stopped, and whether the
transcript had been written. It had not. Then:

1. Add a `.gitignore`, commit and push what exists.
2. Redo the smoke test of all five flows and fix anything broken.
3. Write `test_09` for the item 9 demo.
4. Write README.md.
5. Write TESTING.md with real pass counts.
6. Write this file from the session log.

Commit and push after each step.

**Who did what:**

- Claude rebuilt the state from the files and from session 1's log
  instead of guessing. It ran the existing suite (257 passed), then
  committed and pushed.
- **Walkthrough:** the first run had 3 failed checks. Claude looked into
  each one before changing code:
  - Two were timing mistakes in the walkthrough script itself, which read
    stale text on the page. The script was fixed.
  - One was a **real bug**: typing into a program while it was still
    opening was silently overwritten by the server's response, and was
    not marked unsaved. Save and reload had the same problem, and so did
    the collection forms.

  The fix (`lockWhile` in `dom.js`) makes the fields read-only and shown
  as busy while a request that will refill them is in flight. The rerun
  had 0 failed checks, and a separate probe confirmed the fix.
- **`test_09`:** starts LAMBDA3 (Assign07, not a mock), the database
  service and the studio server on free ports. It then runs
  `tests/studio_demo.mjs`, which uses the studio's own `storage.js`,
  `lambda3.js` and `testing.js` through the studio server. To check that
  the test can fail, the expected value was changed to `"721"`: three
  tests failed, with "expected value "721", got value "720"".
- **Docs:** README.md and TESTING.md were written from commands that were
  actually run. The curl examples are real responses, and the pass counts
  are from real runs. Two README details written from memory (the store
  interface and a button label) were checked against the code and
  corrected.

### Prompt 6: final pass from a fresh clone

**Prompt (summary):** One last pass before the deadline. Clone fresh into
`/tmp` and follow the README exactly, from setup through tests and starting
all three services, and fix anything that doesn't match. Make sure the README
says test_09 needs Node (and which version) and the Assign07 service, and
that test_09 skips with a clear reason instead of failing when either is
missing. Check the memory-only banner and the unsaved-edits marker in the
studio.

**Who did what:**

- **Fresh clone:** setup and tests worked as written (263 passed). All three
  services started and answered through the studio. **One README mismatch:**
  the LAMBDA3 start command reached the venv through a `../..` path, which
  printed two `RuntimeWarning: Unexpected value in sys.prefix` lines. It
  still ran, but looked broken. The README now starts LAMBDA3 from the
  repository root, which was re-checked and gives no warnings.
- **Node skip fix:** Claude tested the skip cases instead of assuming them.
  - Missing Assign07 and missing `node` already skipped with a reason
    (257 passed, 6 skipped).
  - A Node older than 18, faked as v16, would have **failed**, because it
    has no built-in `fetch`. test_09 now also skips on Node < 18 with
    "Node.js 18 or later is needed (built-in fetch)".
  - The README's Tests section now lists both requirements and the skip
    behavior.
- **Studio check:** in a headless browser, the memory-only notice was always
  visible. "● Unsaved changes", the tab dot and the `●` page title appeared
  after an edit and cleared on save. Stopping the database showed the red
  banner explaining that saved data is gone.

### Prompt 7: walkthrough script and Python 3.12

**Prompt (summary):** Commit the headless walkthrough script into `tests/`
as a manual script outside pytest, and mention it in TESTING.md and the
README. Run the suite once on Python 3.12 with uv, since that is the spec
minimum, and record the result. Then give me the commands to start
everything myself.

**Who did what:**

- The session-2 script had hard-coded paths: the scratchpad, its venv and a
  cached Chromium. Claude made it portable as `tests/studio_walkthrough.py`:
  - paths relative to the script, with `LAMBDA3_DIR` and `CHROMIUM_PATH`
    overrides;
  - the Python that runs it is also used to restart services;
  - screenshots go to a new temporary directory.

  The docstring explains that it needs Playwright, and that it stops and
  restarts LAMBDA3 and the database. The committed version was run from
  scratch against freshly started services: **0 failed checks**.
- **Python 3.12:**
  `uv run --python 3.12 --no-project --with-requirements requirements.txt python -m pytest -q`
  gave **263 passed on 3.12.16**. test_09 starts its services with the same
  interpreter, so LAMBDA3 and the studio server also ran on 3.12. The result
  was added to TESTING.md and the README.
- Claude then started the three services for me, from the project venv, so I
  could check the studio myself.

### My final check in Chrome

As a last check, I had Claude in Chrome click through all five studio flows
on the running studio at `http://127.0.0.1:8002/`. **All five passed**:

1. creating, opening, editing and saving programs;
2. the stale-save conflict: saving an older revision was refused, nothing was
   overwritten, and the server copy could be reloaded;
3. creating a collection and adding, editing, deleting and reloading cases;
4. running the collection against LAMBDA3, where a case edited after the
   run was shown with its result marked as outdated;
5. the unsaved-edits marker and the memory-only notice.

## How the work was reviewed

- **Every prompt was reviewed first.** I wrote each prompt with Claude chat
  and reviewed Claude Code's output with it before sending the next one.
  No step started until I had read the previous result.
- **My decisions:**
  - I changed malformed IDs from `400` to `404`, so any ID not in the
    store is "not found". A grader requesting `/programs/doesnotexist`
    expects `404`.
  - I picked the separate studio proxy server to solve the CORS problem.
    The database service and LAMBDA3 stay untouched and never talk to
    each other.
  - I kept the switch-interval fix after Claude showed that the original
    concurrency test could not catch a missing lock.
- **I read the hand-test results** for the running service, and the
  results of the deliberately broken versions, before moving on to the
  next step.
- **The tests use the real interfaces.** Items 1–8 only use the HTTP test
  client. Item 9 uses the real LAMBDA3 service and the studio's own
  JavaScript modules.

Final results: pytest **263 passed** (257 API tests and 6 studio
integration tests) on Python 3.14.10, 3.13.18 and 3.12.16. A fresh clone
followed the README as written. The headless walkthrough
(`tests/studio_walkthrough.py`) had 0 failed checks after the
editor-overwrite fix. My own click-through in Chrome passed all five
studio flows.
