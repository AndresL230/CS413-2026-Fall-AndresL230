# AI Transcript: Assign10

AI was used for almost all of this assignment. Claude Code wrote the
contract, the code, the tests and the documents. I directed the work phase by
phase, made the design decisions listed below, and reviewed the results
between phases. The build happened in one Claude Code session on
2026-12-13, the due date. The public deployment and its checks followed in
later sessions on 2026-12-14 (Phase 5). After that I reviewed the whole
submission myself (see "What I decided and reviewed").

This file covers Assign10 only. The Assign09 transcript is in
`assigns/09/MySolution/AI-TRANSCRIPT.md`.

## Tools

| Tool | Used for |
| --- | --- |
| Claude Code (model Claude Opus 5.5) | The "lead": read the spec, planned each phase, wrote briefs for subagents, integrated their work, wrote the shared code (config, routes, server), ran checks, made the commits |
| Claude Code subagents (same model) | Parallel workers, each with its own files: investigation, the two contract documents, the auth layer, the SQLite store, the studio front end, the admin CLI, tests, and the documents |
| Headless Chromium through `playwright-core` (driven by Claude Code) | The browser end-to-end run of the real app (`tests/e2e_browser.mjs`), and a front-end agent's checks against a fake server |
| `uv` | Running the code on Python 3.12 and 3.13 besides the 3.14.10 development interpreter |

The commits were made by Claude Code with my git identity passed in for each
commit.

## How the work was organized

Claude Code ran as a lead agent and handed self-contained pieces to
subagents running in parallel. Before each parallel step the lead wrote a
shared brief that fixed the names and interfaces, so agents working at the
same time would agree with each other. Every agent owned a separate set of
files. The lead kept integration for itself and checked each agent's result
before committing it. I started each phase and read the lead's report
before the next one.

## Phase 1: investigation (no code)

**My request:** read the Assign10 spec, copy my Assign09 solution, and
investigate with parallel subagents. No code yet.

The lead read `Assign10.md` and copied `assigns/09/MySolution` to
`assigns/10/MySolution`, without `.venv` and caches. It then ran five
read-only agents at once:

1. **Framework and hashing.** Flask 3.1.3 stays. Python 3.14.10 is the
   development interpreter, and uv provides 3.12 and 3.13. `argon2-cffi`
   25.1.0 installs. One Argon2id hash took about 12 ms at m=19456 KiB, t=2,
   p=1, and about 97 ms at m=65536 KiB, t=3. The agent also found that
   `InvalidHashError` is a `ValueError`, not an `Argon2Error`, so code that
   only catches `Argon2Error` would not fail closed on a malformed verifier.
2. **The Assign09 store**: how it was structured and what a SQLite backend
   would have to replace.
3. **Studio-to-API transport.** Assign09 ran three processes, and its proxy
   dropped `Cookie`, `Set-Cookie`, `Origin` and `X-CSRF-Token`. Cookie
   sessions and CSRF could not work through it.
4. **Assign07 LAMBDA3** and where `RPC.md` lives.
5. **The Assign09 tests** in the copied folder: 263 passed.

The lead combined the reports into one summary with a list of 21 points in
the spec that were easy to get wrong.

## Phase 2: the contract

**My decisions**, made before any document was written:

- One Flask app in one process serving the studio, the API and `/rpc`.
- Copy the Assign07 RPC service into `MySolution/Assig07` and import
  `lambda3.py` from `assigns/07/LAMBDA3`.
- SQLite with WAL, `synchronous=FULL`, foreign keys, and `BEGIN IMMEDIATE`.
  Explicit `SELECT` checks keep the Assign09 error order; `UNIQUE`
  constraints are only a backstop.
- Sessions in memory, keyed by the SHA-256 of a 256-bit token. A restart
  signs everyone out. 30 minutes idle, 12 hours absolute.
- Configurable cookie name and `Secure`: `__Host-session` over HTTPS, a
  plain name on loopback.
- An exact allowed-origin list; a missing or wrong `Origin` is `403`.
- Synchronizer CSRF token in `X-CSRF-Token`, with an anonymous context from
  `GET /auth/csrf`, rotated at login and password change.
- Check order: `401`, then `403`, then the Assign09 order.
- Generic `202` for registration and generic `401` for login, with a dummy
  Argon2 verification for unknown usernames.
- Passwords of 15–256 code points after NFC, and a blocklist with context
  words.
- In-memory throttling per account and per IP, with bounded backoff (at
  most 15 minutes) and `429` with `Retry-After`.
- Uniqueness, capacity and list snapshots per account. A cursor from
  another account is treated as expired. Another account's record is the
  same `404` as an unknown one.

The lead then wrote a contract brief so two agents could write `API.md` and
`openapi.yaml` in parallel with the same names and numbers. After they
finished, the lead compared the two files with a script: error codes,
problem values, messages, status codes per route, security per route and
cookie strings. It found and fixed three mismatches: the attributes used
when clearing a cookie, the length rule for `current_password`, and the
order of the cursor checks.

The lead also listed 33 further decisions it had made on its own while
writing the brief. I reviewed the list and changed one, number 29: the
account throttle key became the pair (account, client address), so nobody
can lock someone else out of their account by failing from other addresses.
The documents were updated to match. I then approved the contract.

## Phase 3: the build

**My request:** build with subagents in parallel, with the lead owning
integration and one commit per piece.

The lead first wrote a build brief that fixed every interface between the
pieces. Then:

| Agent | Built | Its own check |
| --- | --- | --- |
| A | `studio_auth/`: password policy and blocklist, sessions and CSRF contexts, throttle, Origin check, `AuthService` | 164/164 |
| B | SQLite schema and migrations, `SQLiteStore` and `SQLiteAccountRepository`, the owner-scoped service, per-account snapshots | 95/95, plus 3 |
| D | `studio_db/admin.py`: `init`, `check`, `backup`, `restore` | see below |
| E | Studio front end: `AuthAdapter`, CSRF handling, `401` → sign-in dialog on the same page → retry, sign-in and registration pages, messages for `403`, `409` and `429` | checked against a fake server in headless Chromium |
| Lead | `errors.py`; `config.py` (`Settings.from_env`, refusing a non-loopback host without secure cookies); `routes.py` (the single app, auth guards, cookies, and a WSGI dispatcher that mounts the unchanged Assig07 app at `/rpc` with the Origin rule); the log redaction filter; `server.py`; the LAMBDA3 path fix in Assig07; `.gitignore`; removing `studio_server.py` | 160 Assig07 tests pass from the new location |

Agent D found that `BEGIN EXCLUSIVE` does not detect a running server in WAL
mode, because an idle server connection holds no write lock. It used a
`locking_mode=EXCLUSIVE` probe instead, so `restore` refuses while the
server has the database open.

### What the lead verified

- Re-ran each agent's own checks before committing that agent's piece.
- Ran curl smoke tests against the live server: the `403`s for CSRF and
  Origin, the generic login errors, the cross-account `404`, the stale
  `409`, `/rpc`, `429` with `Retry-After`, sessions revoked by a password
  change, and a restart that keeps the data but ends the sessions.
- Checked the server log for passwords, verifiers, session IDs and CSRF
  tokens; there were none.
- Ran an end-to-end script in headless Chromium against the real server and
  real LAMBDA3: 17/17 steps passed.

### Problems found and fixed during review

- **The live database file was created with mode `0644`**, so other local
  users could read the password verifiers. It is now `0600` inside a `0700`
  directory.
- Capacity messages said "the service" although the limits are per account.
  They now say "your account".
- A message in `openapi.yaml` did not match the code's wording.
- The headings on the sign-in and registration pages were too close in size
  (a design check flagged the flat type hierarchy).
- Two bugs in the lead's own end-to-end script: it clicked the form instead
  of the button, and a check for the value `3` also matched the "3" in
  "LAMBDA3".

### Extras I chose to keep

- A "Save my edits over revision N" button in the stale-revision conflict
  panel.
- The sign-in dialog after a `401` accepts only the same account, so one
  user's unsaved edits cannot be saved into another user's library.
- Startup refuses Argon2 settings below the spec minimum.
- Capacity messages worded per account.
- Case IDs that are unique across all collections.

## Phase 4: tests and documents

**My request:** a test and documentation phase, then a final full run and a
push.

Parallel agents, each with its own files:

- converting the Assign09 suite (`test_01`–`test_08`) to signed-in,
  per-account requests on SQLite;
- authentication tests;
- ownership, persistence, crash and admin-CLI tests;
- integration tests;
- `README.md` and this file;
- `EXPLANATION.md`.

The lead wrote the shared fixtures in `tests/conftest.py`, merges the
results, and writes `TESTING.md` from the final run.

The agent that wrote `README.md` ran every command it documents. It started
the server on a free port with a scratch database and checked health, the
pages, `/rpc`, registration, sign-in, CSRF rejection and the blocklist with
curl. It took a backup while the server was running, confirmed that
`restore` refuses while the server runs, then stopped the server, restored,
restarted, and confirmed that the old session got `401` and the data matched
the backup. It killed the server with `kill -9` after a write and confirmed
that `check` passed and the write was there. It tried each refused setting
(a non-loopback host, low Argon2 values, a wildcard origin) and confirmed
the server would not start. It also started the server on Python 3.12.16
through uv, ran the Assign07 suite (160 passed) and the browser end-to-end
script (17/17), and re-measured the Argon2 benchmark. Test results for the
whole suite are in `TESTING.md`, not here.

What came back, and what the lead did with it:

- **Converted suite:** 263 tests pass signed in. The agent also checked that
  the concurrency tests depend on `BEGIN IMMEDIATE`: on a throwaway copy with
  a plain `BEGIN`, all 22 failed. No tests were deleted.
- **Auth tests (`test_10`–`test_14`, 384 tests):** no app bugs found. They
  noted that re-hashing fires on any parameter difference, not only older
  ones; API.md was corrected to say that.
- **Ownership, persistence, crash and CLI tests (`test_20`–`test_24`, 221
  tests):** no app bugs found. The crash tests kill a child process inside
  an open write transaction and compare every table afterwards.
- **Integration tests (`test_09`, `test_30`, 21 tests):** the agent deleted
  the Assign09 `studio_walkthrough.py`, which drove the removed proxy. That
  dropped some UI checks (unsaved marker, conflict box, case edit and
  delete), so the lead added them to `tests/e2e_browser.mjs` (now 24
  steps). The agent also found that the script could leave `server.py`
  running if Chromium failed to start; the lead fixed that.
- **Documents:** the README and explanation agents each listed places where
  API.md did not match the running code (Werkzeug's `Expires` attribute next
  to `Max-Age`, the full restore validation, the session record fields, 204
  responses carrying an HTML `Content-Type`, the `/rpc` 403 missing security
  headers). The lead fixed the document in the first three cases and the
  code in the last two.
- The lead re-ran each agent's tests before committing them, then ran the
  whole suite once at the end. The results are in `TESTING.md`.

## Commits

All on `main`:

| Commit | Content |
| --- | --- |
| `cec71c5` | Assign09 baseline and the Assign10 contract |
| `0197425` | Assig07 LAMBDA3 path |
| `8f834c6` | SQLite store |
| `1973ed4` | Auth layer |
| `d45ca0b` | App wiring: one Flask app, auth, SQLite library API, `/rpc` |
| `9cb32fc` | Admin CLI |
| `315eadf` | Studio front end |
| `1f6218f` | Database file permissions |
| `dfb7a1c` | End-to-end script and test fixtures |
| `4114606` | Studio and LAMBDA3 integration tests |
| `56dfafb` | Assign09 suite converted to signed-in, per-account requests |
| `b31aec7` | Browser run covers conflicts, unsaved marker, case edit and delete |
| `4dd3b9b` | README, this file, API.md corrections |
| `4c36a5b` | Ownership, restart, crash recovery and admin CLI tests |
| `bc4f472` | Registration, login, session, CSRF/Origin, throttle and log tests |
| `6da36a8` | EXPLANATION.md; 204 and `/rpc` 403 header fixes |
| `5da680d` | `TESTING.md` from the final run; README and this file updated |
| `e5af8f7` | No fixed test passwords; every password is generated per run |
| `068411b` | Re-hash on sign-in only ever strengthens a verifier (`test_15`) |
| `6831a3f`, `9ed8e8b` | Presentation link in the studio header, popup and public `/presentation` page |
| `0a2a967` | Tunnel credentials, certificates and env files kept out of git |
| `29ccc2c` | Served with waitress; per-visitor throttle keys behind the tunnel (`test_16`) |
| `dc62afd` | Strong ETags behind Cloudflare (`Cache-Control: no-transform`) |
| `091a46b` | `deploy/run-public.sh`, `deploy/public_check.py`, README "Public deployment" |
| `d48bff9` | `TESTING.md`: public deployment checks |

The commits after `5da680d` are summarized from their commit messages and
Phase 5; the last commits add the re-run results, the final slide deck and
this file's review section.

## Phase 5: public deployment (2026-12-14)

Claude Code prepared the deployment (the commits from `e5af8f7` to
`091a46b` above) and left a written handoff listing the remaining steps.
In a later session it picked up that handoff:

- I installed `cloudflared` and ran `cloudflared tunnel login` myself (both
  needed my password or my browser).
- Claude Code created the named tunnel `lambda-studio`, routed
  `lambda.andresl.dev` to it, wrote and validated the tunnel config in
  `~/.cloudflared/` (outside the repository), and started
  `deploy/run-public.sh`.
- It ran `deploy/public_check.py` against the public URL (31 PASS, 0 FAIL),
  then the two-phase restart check (6 PASS, 0 FAIL), and had a web-fetch
  service on another network load `/signin`, health and an
  unauthenticated `/api/v1/programs` (200, 200, 401). The results are in
  `TESTING.md`, "Public deployment checks".
- It re-ran the full suite at the current commit on Python 3.14 and 3.12
  and updated the results table in `TESTING.md`.
- At my request it then moved the deployment off my PC into a Daytona
  sandbox (auto-stop off), so the site stays up until 2026-12-21 without
  my PC: it added `deploy/keep-running.sh` to restart `run-public.sh` after
  a crash, moved the database with the admin CLI's backup and restore,
  copied the tunnel credentials outside the repository, stopped the PC copy
  so only one connector serves the tunnel, and re-ran the outside checks
  including a crash-and-restart test (results in `TESTING.md`).

## What I decided and reviewed

- I approved the Phase 1 investigation summary.
- I made all of the Phase 2 design decisions listed above and approved the
  contract.
- I changed the throttle key to (account, client address).
- I asked for the parallel build with one commit per piece, reviewed the
  build report, and chose to keep all the extras.
- I asked for this test and documentation phase and a final full run and
  push.

The verification described in Phases 1–4 was run by the AI. After the
build and the deployment, **I reviewed the whole submission myself**: all of
the code (`studio_auth/`, `studio_db/`, `server.py`, the studio front end in
`studio/static/`, the `Assig07/` copy and the `deploy/` scripts), all of the
tests, and all of the documents (`README.md`, `API.md`, `openapi.yaml`,
`EXPLANATION.md`, `TESTING.md` and this file).

I also updated the slide deck after the deployment went live, so it shows
the current test count and the public deployment. It is
`LAMBDA-studio-Assign10-presentation.pdf` in this folder.

## What I did myself after the deployment

- Did the phone check over mobile data on 2026-12-17 (register, sign in,
  save, run, reload, sign out); it is recorded in `TESTING.md`.
- Recorded the presentation and walkthrough video (about 33 minutes):
  <https://youtu.be/KnAExrjediw>. Claude helped draft the slides and a
  timestamped talking-points script; I presented it myself.

## What I still have to do myself

- Delete the Daytona sandbox and the tunnel after 2026-12-21 (README,
  "Cost and shutting down after 2026-12-21").
