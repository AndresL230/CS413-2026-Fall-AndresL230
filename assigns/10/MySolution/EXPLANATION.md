# LAMBDA-studio: Project Explanation (Assign10)

This report explains how LAMBDA-studio works and backs each claim with
evidence: real HTTP exchanges, database output, intermediate output from the
real LAMBDA3 interpreter, and citations of the code that does the work. The
section order follows the "Project explanation" outline in `Assign10.md`.

Related documents:

- [API.md](API.md) is the REST and authentication contract.
- [Assig07/RPC.md](Assig07/RPC.md) is the LAMBDA3 JSON-RPC contract.
- [README.md](README.md) covers setup, running, and administration.
- [TESTING.md](TESTING.md) lists the tests, how to run them, and their
  results. This report describes the test strategy but gives no pass
  counts; those numbers live only in TESTING.md.

**How the evidence was captured.** Every block marked *captured on
2026-12-13 from this code* came from this checkout:

- The HTTP exchanges come from a real `server.py` (Python 3.14.10, Flask
  3.1.3, Werkzeug 3.1.9, argon2-cffi 25.1.0), as it was on 2026-12-13.
  Two later changes are not visible in those blocks: `server.py` now serves
  with waitress instead of Werkzeug's development server, and `/api/v1`
  responses now carry `Cache-Control: no-store, no-transform` (so Cloudflare
  does not compress them and weaken the ETag). It ran on a free loopback
  port, with `STUDIO_DB_PATH` pointing at a throwaway database outside the
  repository, and `curl` kept one cookie jar per user.
- The LAMBDA3 traces come from a script that imports the instructor's
  `assigns/07/LAMBDA3/lambda3.py` the same way
  `Assig07/lambda_rpc/config.py` does.
- Session IDs, CSRF context IDs, and CSRF tokens are replaced with
  `<session-id>`, `<csrf-context-id>`, and `<csrf-token>`. `Server:` and
  `Date:` headers are shown as `...`.
- The test password was generated at random, written only to mode-600
  request files, and never printed.
- Server timestamps in the output are in UTC (`2026-12-14T04:30Z`). Local
  time was the evening of 2026-12-13.
- Repeated response headers are left out after the first full example:
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: same-origin`, `Connection: close`.

Code citations use `file:line function`, with line numbers checked against
this revision. For `lambda3.py`, line numbers refer to
`assigns/07/LAMBDA3/lambda3.py` (1,904 lines).

---

## 1. Architecture and design

### 1.1 How the pieces fit together

One Flask process serves everything from one origin
(`http://127.0.0.1:8000` by default): the studio pages, the REST API under
`/api/v1`, and the Assign07 LAMBDA3 JSON-RPC service at `POST /rpc`.

```mermaid
flowchart LR
  subgraph B["Browser: studio pages /, /signin, /register"]
    F["Sign-in and register forms<br/>signin.js, register.js, authforms.js"]
    UI["Studio UI<br/>main.js, programs.js, collections.js, testing.js"]
    AA["AuthAdapter auth.js<br/>CSRF token in JS memory only"]
    SA["StorageAdapter storage.js<br/>If-Match, cursors, 401/403 recovery"]
    LA["Lambda3Adapter lambda3.js<br/>JSON-RPC client"]
  end

  subgraph APP["One Flask process: server.py, studio_db/routes.py create_app"]
    D["RpcDispatcher WSGI<br/>POST /rpc to Assign07; Origin checked if present"]
    R["Routes: pages, /api/v1/auth/*, /api/v1/programs, /collections, /cases"]
    G1["Session check<br/>auth.authenticate: 401"]
    G2["Origin check<br/>check_origin: 403"]
    G3["CSRF check<br/>auth.check_csrf: 403"]
  end

  subgraph AUTH["studio_auth: no Flask, no SQL"]
    AS["AuthService service.py<br/>register, login, logout, me, change_password"]
    PW["Hasher passwords.py<br/>Argon2id, dummy_verify, rehash (only upward)"]
    SS["SessionStore sessions.py<br/>SHA-256 keyed sessions, anonymous CSRF contexts"]
    TH["Throttle throttle.py<br/>account+client key, client key"]
  end

  subgraph LIB["studio_db library service"]
    DS["DatabaseService service.py<br/>owner scoping, If-Match, unique, capacity"]
    SN["SnapshotRegistry snapshots.py<br/>list cursors, per owner"]
    ST["SQLiteStore, SQLiteAccountRepository<br/>sqlite_store.py"]
  end

  DB[("SQLite file, mode 0600<br/>accounts, programs, collections, cases<br/>WAL, synchronous=FULL")]

  subgraph RPC["Assig07 lambda_rpc"]
    J["transport, jsonrpc Dispatcher, methods, LambdaService"]
    WK["Killable worker process<br/>spawn, 5 s deadline"]
  end
  L3["lambda3.py<br/>assigns/07/LAMBDA3"]

  ADM["studio_db.admin CLI<br/>init, check, backup, restore"]
  BK[("backups/*.sqlite3, mode 0600")]

  F --> AA
  UI --> AA
  UI --> SA
  UI --> LA
  AA -- "/api/v1/auth/* with cookie, Origin, X-CSRF-Token" --> D
  SA -- "/api/v1 library routes with cookie, Origin, X-CSRF-Token, If-Match" --> D
  LA -- "POST /rpc JSON-RPC" --> D
  D -- "every other path" --> R
  D -- "POST /rpc" --> J
  R --> G1 --> G2 --> G3
  G1 --> AS
  G3 --> AS
  R -- "register, login, password" --> AS
  G3 -- "owner_id = session.user_id" --> DS
  AS --> PW
  AS --> SS
  AS --> TH
  AS -- "accounts" --> ST
  DS --> SN
  DS --> ST
  ST --> DB
  J -- "parse, type-check, compile in process" --> L3
  J --> WK
  WK -- "parse, type-check, evaluate" --> L3
  ADM --> DB
  ADM --> BK
```

### 1.2 Responsibilities and boundaries

| Component | Owns | Does not do |
| --- | --- | --- |
| Studio pages (`studio/static/*.js`) | UI state, unsaved edits, test runs and verdicts | Read cookies; store tokens; decide who the user is |
| `AuthAdapter` (`auth.js`) | The only module that talks to `/api/v1/auth/*`. Holds the CSRF token in memory and runs the re-sign-in dialog after a 401 (`requireSignIn`, auth.js:215) | Touch library routes; store anything in `localStorage`/`sessionStorage` |
| `StorageAdapter` (`storage.js`) | The only module that knows library routes, `If-Match`, and cursors. Retries once after `401` (sign-in dialog) and once after `403 csrf_failed` (`request`, storage.js:72) | Authentication logic |
| `Lambda3Adapter` (`lambda3.js`) | The only module that speaks JSON-RPC. Maps every outcome to one status object (`interpret`, lambda3.js:82) | Talk to the database |
| `routes.py` (`create_app`, routes.py:145) | HTTP: cookies, headers, body size, media type, JSON parsing, guard order, error envelope | Password, session, CSRF, or storage rules |
| `RpcDispatcher` (routes.py:109) | Sends `POST /rpc` to the unchanged Assign07 WSGI app; rejects a present, disallowed `Origin` | Sessions or CSRF for `/rpc` (it is public and stateless) |
| `studio_auth` | Username/password policy, Argon2id, sessions, CSRF contexts, throttling, Origin comparison | Flask or SQL. It reaches accounts only through the repository methods `create_account`, `find_by_username_key`, `get_account`, `update_verifier` |
| `DatabaseService` (`studio_db/service.py`) | Business rules for one owner: existence and ownership, `If-Match`, field validation, per-owner uniqueness and capacity, revisions, paging snapshots | Know HTTP or SQL; execute LAMBDA |
| `SQLiteStore` / `SQLiteAccountRepository` | Parameterized SQL, transactions, row mapping | Business rules |
| `lambda_rpc` (Assig07) | JSON-RPC envelope, parameter validation, error mapping, killable evaluation | Any language logic (all of it is in `lambda3.py`) |
| `lambda3.py` (instructor) | Tokenizer, parser, type checker, interpreter, Python and JS compilers | I/O, limits, isolation |
| `studio_db.admin` | Offline integrity check, online backup, validated restore | Run while restoring a live server (it refuses) |

The boundaries are enforced in code. `studio_db/service.py` and
`sqlite_store.py` never import `lambda3` or `lambda_rpc` (only `routes.py`
mounts `/rpc`, at routes.py:134 `load_rpc_app`). `studio_auth` takes the
account repository as a constructor argument (`AuthService.__init__`,
studio_auth/service.py:141), so it never sees SQL.

### 1.3 Trace: "Save program" (browser → database → browser)

The user edits program `sum` (revision 2) and clicks Save.

| # | Where | What happens |
| --- | --- | --- |
| 1 | `programs.js:124 save()` | Calls `storage.saveProgram(id, revision, fields)`; a new program goes through `createProgram` instead. |
| 2 | `storage.js:141 saveProgram` → `:72 request` → `:42 send` | Builds `PUT /api/v1/programs/{id}` with `If-Match: "2"` and `X-CSRF-Token: auth.csrfToken()`. |
| 3 | `http.js:113 exchange` | `fetch` with `credentials: "same-origin"` and `Content-Type: application/json`. The browser itself adds the HttpOnly `lambda_session` cookie and the `Origin` header; no JavaScript reads either. |
| 4 | `routes.py:123 RpcDispatcher.__call__` | The path is not `/rpc`, so the request goes to Flask. |
| 5 | `routes.py:384 update_program` → `:232 owner()` | `require_session()` → `AuthService.authenticate` (studio_auth/service.py:161) → `SessionStore.get(refresh=True)` (sessions.py:119): the cookie must look like a token, its SHA-256 must name a record, and the record must be valid (`_valid`, sessions.py:73). Otherwise `401`. |
| 6 | `routes.py:227 require_session_csrf` | `check_origin(required=True)` (origin.py:6): an exact match against `STUDIO_ALLOWED_ORIGINS`, otherwise `403 origin_rejected`. Then `check_csrf(..., allow_anonymous=False)` (studio_auth/service.py:174) compares the header to this session's token in constant time, otherwise `403 csrf_failed`. |
| 7 | `routes.py:75 _json_body` | Size ≤ 1 MiB (`413`), media type (`415`), UTF-8 JSON object (`400`). |
| 8 | `studio_db/service.py:176 update_program` | `with self._write()` opens `BEGIN IMMEDIATE` (`Database.transaction`, sqlite_store.py:115). Inside the transaction: `_require` selects `WHERE id = ? AND owner_id = ?` (`404` if absent or foreign) → `_check_revision` (`428` / `400` / `409`) → `validation.program_input` (`400`) → `_check_unique` per owner (`409 duplicate_name`) → `_bump` (revision + 1, new `updated_at`) → `store.put` (`UPDATE ... WHERE id = ? AND owner_id = ?`). |
| 9 | `sqlite_store.py:137-139` | Leaving the `with` block runs `COMMIT`. With `synchronous=FULL` the WAL is synced before COMMIT returns. Any exception before that runs `ROLLBACK`. |
| 10 | `routes.py:248 program_resp`, `:261 common_headers` | `200` with `ETag: "3"` and the record, plus `Cache-Control: no-store, no-transform`. The response is built only after the service returned, that is, after COMMIT. |
| 11 | `storage.js:63-67` then `programs.js` | The adapter checks that the ETag equals `program.revision`. The page stores revision 3 and shows "Saved as revision 3." A `409` opens the conflict view (`showConflict`); a `401` opens the sign-in dialog and retries once with the same body and `If-Match`. |

The real exchange for steps 2–10 is in §3.4.

### 1.4 Trace: "Run collection" (browser → `/rpc` → worker → browser)

| # | Where | What happens |
| --- | --- | --- |
| 1 | `collections.js:358 run()` | Re-reads the collection with `storage.getCollection(id)`, so the run uses the **saved** cases. If the revision moved, the page switches to the saved revision and says so. |
| 2 | `testing.js:87 runCases` | Freezes `{id, name, source, expected}` for every case (`freezeCase`, testing.js:76) and runs them one at a time. |
| 3 | `lambda3.js:82 interpret` → `:31 call` | `POST /rpc` with `{"jsonrpc":"2.0","id":n,"method":"lambda.interpret","params":{"source":...}}`. No CSRF token or session is needed. |
| 4 | `routes.py:123 RpcDispatcher.__call__` | If an `Origin` header is present it must be allowed (`403` JSON otherwise). The request goes to the Assign07 app. |
| 5 | `Assig07/lambda_rpc/transport.py:36 rpc` | Checks the media type (`415`); Flask enforces the 1 MiB body limit (`413`). |
| 6 | `jsonrpc.py:66 handle_bytes` → `:87 _handle_one` → `:104 _execute` | Parses the JSON (`-32700`), validates the envelope (`-32600`), looks up the method (`-32601`), requires `params` to be an object (`-32602`). |
| 7 | `methods.py:52 interpret` | `_check_keys` (unknown parameter, `-32602`), `_source` (non-empty string, at most 32,768 characters). |
| 8 | `service.py:60 LambdaService.interpret` → `:28 _parse` | `lambda3.d0exp_parse_and_typecheck` runs in the server process. A syntax error becomes `-32010`, a type error `-32011`, deep nesting `-32602`. No worker is started for these. |
| 9 | `worker.py:72 run_interpretation` | Spawns a fresh Python process (`spawn` context). The child (`_child_main`, worker.py:52) runs `_evaluate` (worker.py:34) in a thread with a 512 MiB stack and a recursion limit of 100,000: parse, type-check, `d0exp_evaluate`, `d0val_format`. The parent waits with `poll(remaining)` against a 5 s wall-clock deadline that includes start-up; at the deadline it calls `terminate()`, then `kill()`. |
| 10 | back to `lambda3.js` | `{"result":{"type":"sint","value":"3"}}` becomes `{status:"value", type, value}`. Error codes map to `syntax_error`, `type_error`, `timeout`, `runtime_error`, `rejected`, or `environment`. |
| 11 | `testing.js:44 judge` | Value cases pass only on an exact string match. Error cases pass only on the same category (`-32010` syntax, `-32011` type). The frozen result keeps `caseId`, `source`, and `expected` (§5.1). |

Captured `/rpc` exchanges for each outcome are in §4.11.

### 1.5 Rationale and tradeoffs

| Decision | Why | Cost / tradeoff |
| --- | --- | --- |
| **SQLite** (one file, `STRICT` tables, WAL, `synchronous=FULL`, `foreign_keys=ON`, `busy_timeout=5000`; `schema.py:22 PRAGMAS`) | Embedded, so there is no database server to run. Full ACID transactions: `BEGIN IMMEDIATE` makes check-then-write atomic. WAL lets readers run during a write. The online backup API makes a consistent copy while the server runs. Constraints (foreign keys, `UNIQUE`, `CHECK`) back up the service rules. | One writer at a time: writes are serialized, and a lock held longer than 5 s gives `500`. One host only. Access control is just file permissions, so the file is created 0600 in a 0700 directory (`_prepare_private_file`, sqlite_store.py:39). |
| **In-memory sessions** keyed by SHA-256 (`SessionStore`, sessions.py:59) | Revocation is immediate: a dict `pop`. Session material never reaches the database, so no backup can leak or revive a session, and restore needs no session cleanup. Simple to reason about under one lock. | A restart signs everyone out (shown in §3.8). Only one process can serve, so no horizontal scaling. Memory is bounded only by purging every 60 s. |
| **Argon2id m=19456 KiB, t=2, p=1** (`AuthConfig`, studio_auth/service.py:54; floors enforced in `config.py:144-145` with `minimum=2` / `minimum=19456`) | The minimum the assignment allows, and the OWASP baseline for Argon2id. About 12 ms per hash on the development machine (README benchmark). The captured login round trips take about 15 ms in total (§2.7). Memory-hard, so guessing on GPUs or ASICs is expensive if the verifier file leaks. | Higher settings cost more CPU per login and give a bigger denial-of-service target. They can be raised through `STUDIO_ARGON2_*`; weaker existing verifiers are re-hashed on the next sign-in, never downward (`Hasher.rehash`, passwords.py:127). |
| **Rate limits**: login T=5 per (username, client) and T=20 per client; register 5 / 10; password change 5 / 20. Backoff `30 s·2^(n−T)`, capped at 900 s (throttle.py:42 `_block_end`) | Stops online guessing without letting an attacker lock out a victim: the account key includes the client address (§2.7). Failures only are counted for login, so a legitimate user is unaffected. Blocks are short and decay after 900 s. | Guessing one account from many addresses is limited only per address. Behind a proxy every client shares one address. State is lost on restart (shown in §3.8). |
| **Single origin, loopback by default** (`config.py:153 Settings.validate`) | One origin means the browser never makes a cross-origin request and no CORS headers are ever sent. `SameSite=Strict` cookies always flow, and the Origin check can be an exact string match. On loopback, plain-HTTP cookies without `Secure` never leave the machine. | No HTTPS locally. The server **refuses to start** on a non-loopback host unless `STUDIO_SECURE_COOKIES=1`, which switches to `__Host-` cookie names and `Secure`. A TLS tunnel in front of a loopback bind cannot be detected, so the operator must set that flag. |

---

## 2. Authentication, sessions, and authorization

### 2.1 Registration

Route `routes.py:322 auth_register`, logic in
`studio_auth/service.py:217 AuthService.register`.

1. `pre_auth_guard` (routes.py:314): the Origin is required and must match
   exactly. Then `check_csrf(allow_anonymous=True)` accepts either the
   token of the presented anonymous context (the `lambda_csrf` cookie) or
   the token of a valid presented session.
2. `auth_body()` (routes.py:242): at most 8 KiB, `application/json`, a JSON
   object.
3. Body shape (`_reject_unknown`, `_string_field`, `_password_field` at
   studio_auth/service.py:111–133): unknown fields, then `username`, then
   `password`. The password is NFC-normalized first, then checked for
   `too_long` (> 256 code points) **before** anything is hashed
   (`check_too_long`, passwords.py:41).
4. Throttle, `check_and_count` (throttle.py:71): **every** attempt that gets
   this far counts, because outcomes are hidden. Keys are
   `("reg-acct", trimmed-lowercased-name[:64], client_ip)` (T=5) and
   `("reg-ip", client_ip)` (T=10).
5. `parse_username` (passwords.py:73) trims and checks
   `[A-Za-z0-9][A-Za-z0-9_-]{2,31}`. It returns the display spelling and the
   lowercase key. Then `check_policy` (passwords.py:51).
6. The password is hashed **in every case**, even if the name is taken, so a
   taken name costs the same time as a free one. Then
   `create_account` (sqlite_store.py:398) runs one `INSERT`. The
   `UNIQUE(username_key)` constraint decides atomically; a duplicate makes
   it return `False`, which `register` ignores.
7. The route always answers the same `202`.

Captured on 2026-12-13 from this code: CSRF bootstrap, registration, and a
second registration of the same name in different case.

```http
GET /api/v1/auth/csrf

HTTP/1.1 200 OK
Content-Type: application/json
Set-Cookie: lambda_csrf=<csrf-context-id>; Expires=Mon, 14 Dec 2026 04:45:05 GMT; Max-Age=900; HttpOnly; Path=/; SameSite=Strict
X-Content-Type-Options: nosniff
X-Frame-Options: DENY
Referrer-Policy: same-origin
Cache-Control: no-store

{"csrf_token": "<csrf-token>", "scope": "anonymous", "expires_in": 900}
```

```http
POST /api/v1/auth/register        (Origin, X-CSRF-Token, lambda_csrf cookie; body {"username":"Alice","password":<generated>})

HTTP/1.1 202 ACCEPTED
Content-Type: application/json
Cache-Control: no-store

{"status": "accepted", "message": "If this username is available, the account was created. Sign in to continue."}
```

```http
POST /api/v1/auth/register        (body {"username":"alice", ...}: the same key, already taken)

HTTP/1.1 202 ACCEPTED
Content-Type: application/json
Cache-Control: no-store

{"status": "accepted", "message": "If this username is available, the account was created. Sign in to continue."}
```

### 2.2 Sign-in

Route `routes.py:332 auth_login`, logic in
`studio_auth/service.py:257 AuthService.login`.

1. The same `pre_auth_guard`, `auth_body`, and body shape as registration.
2. `Throttle.check` (throttle.py:64) on `("login-acct", name, ip)` (T=5) and
   `("login-ip", ip)` (T=20). Nothing is counted yet.
3. If the username is well formed, `find_by_username_key(lowercase)` looks
   it up. If there is no account (or the name is malformed),
   `Hasher.dummy_verify` (passwords.py:119) runs one full Argon2id verify
   against a verifier precomputed at startup with the same parameters
   (passwords.py:99). Otherwise `Hasher.verify` (passwords.py:104) runs, and
   it **fails closed**: any `VerificationError`, `InvalidHashError`, or
   unexpected exception returns `False` and is logged with the account ID
   only.
4. Failure: `record_failure` on both keys, then the same
   `401 invalid_credentials`.
5. Success: if `Hasher.rehash` finds the stored verifier weaker than the
   configuration, the stronger verifier it returns is saved before the session is created (a storage error here
   becomes `500`). `SessionStore.create(revoke_session_id=presented)`
   (sessions.py:131) first drops any session presented with the request
   (session-fixation defense), then stores the new record under
   `sha256(raw)`. The anonymous context is deleted, and the account+client
   throttle key is cleared.
6. The route sets `lambda_session` and clears `lambda_csrf`
   (routes.py:338–339). The body carries the new session-bound CSRF token.

Captured on 2026-12-13 from this code:

```http
POST /api/v1/auth/login           (Origin, X-CSRF-Token: anonymous token, lambda_csrf cookie; body {"username":"alice", ...})

HTTP/1.1 200 OK
Content-Type: application/json
Set-Cookie: lambda_session=<session-id>; HttpOnly; Path=/; SameSite=Strict
Set-Cookie: lambda_csrf=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; HttpOnly; Path=/; SameSite=Strict
Cache-Control: no-store

{"user": {"id": "usr_123ac851ae90c4c2", "username": "Alice"}, "csrf_token": "<csrf-token>"}
```

The login used `alice`, yet the response shows the display spelling
`Alice`: both map to the key `alice`. The old anonymous token is dead
straight away:

```http
POST /api/v1/auth/register        (session cookie + the pre-login anonymous token)

HTTP/1.1 403 FORBIDDEN
{"error": {"code": "csrf_failed", "message": "Security token is missing or out of date. Reload the page and try again."}}
```

### 2.3 Current user and sign-out

- **Me**, `routes.py:352 auth_me` → `require_session()` (refreshes
  `last_activity`) → `AuthService.me` (studio_auth/service.py:299). If the
  account row has disappeared (for example after an operator restore of an
  older backup), the session is revoked and the answer is `401`.
- **Sign-out**, `routes.py:343 auth_logout`: session, then Origin, then
  CSRF (session-bound only). `AuthService.logout` → `SessionStore.revoke`
  (sessions.py:164) pops the record, which also kills its CSRF token. The
  response is `204` with a clearing `Set-Cookie`. In the browser,
  `AuthAdapter.logout` (auth.js:263) also drops its token and the page's
  user.

Captured on 2026-12-13 from this code:

```http
GET /api/v1/auth/me               (alice's cookie)
HTTP/1.1 200 OK
{"user": {"id": "usr_123ac851ae90c4c2", "username": "Alice"}}

POST /api/v1/auth/logout          (Origin, session-bound X-CSRF-Token)
HTTP/1.1 204 NO CONTENT
Set-Cookie: lambda_session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; HttpOnly; Path=/; SameSite=Strict
Cache-Control: no-store

GET /api/v1/auth/me               (same cookie jar, after sign-out)
HTTP/1.1 401 UNAUTHORIZED
{"error": {"code": "authentication_required", "message": "Sign in to continue."}}
```

### 2.4 Password change

Route `routes.py:357 auth_password`, logic in
`studio_auth/service.py:306 change_password`. The order is session → Origin
→ CSRF → body (8 KiB) → shape → throttle (`("pw-acct", user_id, ip)` T=5,
`("pw-ip", ip)` T=20) → new-password policy, with this account's username
as a blocklist word → verify `current_password` → `update_verifier` (its
own committed write transaction, sqlite_store.py:425) → **only then**
`rotate_and_revoke_others` (sessions.py:148). That call deletes every
session of the user, including the current one, and adds a new record that
keeps the old `created_at`, so the absolute lifetime does not restart. A
wrong current password is a `400` (field `current_password`, problem
`incorrect`), not a `401`, and it counts toward the throttle.

Captured on 2026-12-13 from this code. Alice is signed in from two cookie
jars, "session 1" and "session 2":

```http
PUT /api/v1/auth/password  (session 1; new_password contains the username)
HTTP/1.1 400 BAD REQUEST
{"error": {"code": "invalid_request", "message": "too common or too easy to guess from your username or this app; use a longer passphrase that does not contain your username", "details": {"location": "body", "field": "new_password", "problem": "blocklisted"}}}

PUT /api/v1/auth/password  (session 1; wrong current_password)
HTTP/1.1 400 BAD REQUEST
{"error": {"code": "invalid_request", "message": "current password is incorrect", "details": {"location": "body", "field": "current_password", "problem": "incorrect"}}}

PUT /api/v1/auth/password  (session 1; correct)
HTTP/1.1 200 OK
Set-Cookie: lambda_session=<session-id>; HttpOnly; Path=/; SameSite=Strict
{"user": {"id": "usr_6c88ba4b1028c6b9", "username": "Alice"}, "csrf_token": "<csrf-token>"}

GET /api/v1/auth/me        (session 2, the other browser)
HTTP/1.1 401 UNAUTHORIZED
Set-Cookie: lambda_session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; HttpOnly; Path=/; SameSite=Strict
{"error": {"code": "authentication_required", "message": "Sign in to continue."}}

GET /api/v1/auth/me        (session 1's cookie from BEFORE the change)
HTTP/1.1 401 UNAUTHORIZED   (same body, clearing Set-Cookie)

POST /api/v1/programs      (session 1's new cookie + the OLD CSRF token)
HTTP/1.1 403 FORBIDDEN
{"error": {"code": "csrf_failed", ...}}

POST /api/v1/programs      (session 1's new cookie + the NEW CSRF token)
HTTP/1.1 201 CREATED
```

After the change, the stored verifier still starts with
`$argon2id$v=19$m=19456,t=2,p=1$`, which is the algorithm, version, and
parameters in PHC format.

### 2.5 Usernames: normalization, uniqueness, generic responses

- **Normalization** (`parse_username`, passwords.py:73): surrounding
  whitespace is trimmed. The trimmed value must match
  `USERNAME_RE` (passwords.py:25): 3–32 ASCII letters, digits, `_` and `-`,
  starting with a letter or digit. The display `username` keeps the
  spelling given at registration; `username_key` is `.lower()`. ASCII-only
  names avoid Unicode confusables and case-folding surprises in the key.
- **Uniqueness** is case-insensitive and enforced by the database:
  `accounts.username_key TEXT NOT NULL UNIQUE`. There is no SELECT-then-INSERT
  race, because the single `INSERT` either succeeds or raises
  `IntegrityError` (`create_account`, sqlite_store.py:398).
- **Generic responses.** Registration answers the same `202` body whether
  the name was free or taken (shown above), so it cannot be used to list
  accounts. Sign-in answers one `401 invalid_credentials` for an unknown
  name, a malformed name, a wrong password, or a damaged verifier. The
  dummy verify keeps the timing the same. Captured on 2026-12-13 (curl
  `time_total`, five attempts each):

  ```text
  ghost attempt 1: HTTP 401 in 0.016326s      alice wrong attempt 1: HTTP 401 in 0.015316s
  ghost attempt 2: HTTP 401 in 0.015158s      alice wrong attempt 2: HTTP 401 in 0.016538s
  ghost attempt 3: HTTP 401 in 0.015095s      alice wrong attempt 3: HTTP 401 in 0.015882s
  ghost attempt 4: HTTP 401 in 0.014993s      alice wrong attempt 4: HTTP 401 in 0.015510s
  ghost attempt 5: HTTP 401 in 0.014987s
  ```

  `ghost` does not exist; `alice` does. Both take about 15 ms, which is one
  Argon2id verification plus overhead.

  The username-dependent steps are mostly timing-neutral too. Registration
  hashes whether or not the name is taken. One known difference remains: a
  *malformed* username on registration returns `400 invalid_format` before
  hashing. That reveals only that the string is not a valid username, not
  whether an account exists.

### 2.6 Password policy, Unicode, hashing

| Step | Code | Rule |
| --- | --- | --- |
| NFC | `normalize`, passwords.py:36 | `unicodedata.normalize("NFC", ...)`, never trimmed. Applied to every password field (login and current password too), so a composed `é` and a decomposed `é` are the same password. |
| Too long | `check_too_long`, passwords.py:41 | > 256 code points after NFC → `400 too_long`. Runs at the body-shape step, before throttling and hashing, so a megabyte password cannot burn Argon2 time. |
| Too short | `check_policy`, passwords.py:51 | < 15 code points → `too_short`. No composition rules. |
| Characters | `_BAD_CHARS_RE`, passwords.py:33 | NUL and lone surrogates → `invalid_characters`. |
| Blocklist | `is_blocklisted`, blocklist.py:69 | (1) the NFC-casefolded password is in `common_passwords.txt`; (2) after case folding and stripping digits, whitespace, punctuation, and symbols, the rest is made only of the words `username`, `lambda`, `lambda3`, `studio`, `lambdastudio`, `cs413`, `password` (`_composed_of`, a word-break DP, blocklist.py:53); (3) one repeated character. |
| Hash | `Hasher.hash`, passwords.py:101 | argon2-cffi `PasswordHasher(type=Type.ID)`; the stored verifier is the PHC string (algorithm, version, m, t, p, salt, hash). |
| Verify | `Hasher.verify`, passwords.py:104 | Library verify; all errors return `False` (fail closed). |
| Dummy verify | `Hasher.dummy_verify`, passwords.py:119 | Verifies against a verifier made at startup with the same parameters. Always `False`. |
| Rehash | `Hasher.rehash`, passwords.py:127; used at studio_auth/service.py:284 | Only upward. After a successful sign-in, a verifier that is weaker than the configuration in some respect (not Argon2id, older version, lower t or m, shorter salt or hash) is replaced in the same request, using the larger of the stored and configured value for each cost. A verifier equal or stronger in every respect is kept, even if its parameters differ; parallelism alone never triggers a re-hash. A verifier that verified but cannot be parsed is kept. |

Captured on 2026-12-13 from this code: registering `carol` with
`password12345678` gives `400`, problem `blocklisted` (rule 2:
`password` + digits).

### 2.7 Throttling

`Throttle` (throttle.py:21) keeps, for each key, `[n, last]`: the number
of counted attempts since the key's last success, and the time of the
latest one. A key is forgotten 900 s after `last` (`FORGET_SECONDS`). Once
`n ≥ T`, the key is blocked until
`last + min(30 · 2^(n − T), 900)` (`_block_end`, throttle.py:42). A `429`
never counts (`_raise_if_blocked` raises before `_count`), so retrying
during a block does not extend it. `Retry-After` is the latest block end
among the request's keys, rounded up.

**Why the (account, client) pair.** If the account key were just the
username, anyone could send 5 wrong passwords for `alice` and lock the real
Alice out from everywhere. Pairing the username with the client address
means an attacker's failures block only the attacker's own address for that
account. Through the client key (T=20), they also block that address for
every account. The victim, signing in from another address, is unaffected.
The cost is that guessing from many addresses is limited only per address;
the 15-character minimum and the blocklist make that guessing impractical.
For the same reason the account part uses the lowercase name as sent
(capped at 64 characters), whether or not the account exists. Unknown and
known names are therefore throttled identically, and the throttle reveals
nothing.

Captured on 2026-12-13 from this code. One client sends five wrong
passwords for the unknown name `ghost` and five for `alice`:

```http
POST /api/v1/auth/login   (6th attempt for "ghost" from this client)

HTTP/1.1 429 TOO MANY REQUESTS
Content-Type: application/json
Retry-After: 30
Cache-Control: no-store

{"error": {"code": "rate_limited", "message": "Too many attempts. Try again later.", "details": {"retry_after": 30}}}
```

```http
POST /api/v1/auth/login   ("alice" with the CORRECT password, same client, after 5 failures)

HTTP/1.1 429 TOO MANY REQUESTS
Retry-After: 30
{"error": {"code": "rate_limited", "message": "Too many attempts. Try again later.", "details": {"retry_after": 30}}}
```

While its key is blocked, even the correct password gets `429`, because
the throttle check runs before verification. Only the two
(account, client) keys that reached T=5 are blocked. The shared client key
`("login-ip", "127.0.0.1")` stood at 10 failures, below its T=20, so by the
rule above another account could still sign in from this address. That
last point follows from the code; it was not captured separately.

### 2.8 Sessions

| Property | Implementation |
| --- | --- |
| Generation | `secrets.token_urlsafe(32)`: 256 bits, 43 base64url characters (`_default_token`, studio_auth/service.py:49). `_new_token` (sessions.py:111) refuses anything that does not match `TOKEN_RE`. |
| Storage | `self._sessions[digest(raw)]` with `digest = sha256(...).hexdigest()` (sessions.py:25). The raw ID exists only in the `Set-Cookie` header and in the browser's cookie jar. A memory dump or a debug print of the store shows hashes, and `Session`/`LoginResult` hide secrets from `repr` (`field(repr=False)`). |
| Record | `_SessionRecord(user_id, created_at, last_activity, csrf_token, revoked)` (sessions.py:45). Times come from `time.monotonic`, so wall-clock changes cannot extend a session. |
| Validation | `_lookup` (sessions.py:92): the token format is checked first, then the hash lookup, then `_valid` (sessions.py:73): not revoked, `now − last_activity < 1800`, `now − created_at < 43200`. An invalid record is deleted on sight. Missing, malformed, unknown, expired, and revoked sessions all give the identical `401`. |
| Idle refresh | `authenticate` uses `get(refresh=True)`, so every authenticated request, including GETs, moves `last_activity`. `peek_session` (used by `/auth/csrf` and the pre-auth guard) does not. The absolute lifetime never moves. |
| Rotation | New ID at sign-in (old presented session revoked) and at password change (all of the user's sessions revoked; `created_at` kept). |
| Revocation | `revoke` pops the record. Expired records are also purged every 60 s (`_maybe_purge`, sessions.py:83). |
| Cookie | `lambda_session` (`__Host-session` with `STUDIO_SECURE_COOKIES=1`): `HttpOnly; Path=/; SameSite=Strict`, no `Domain`, no `Max-Age` (a browser-session cookie), and `Secure` in HTTPS mode (`set_session_cookie`, routes.py:199). |
| Invalid cookie | `on_api_error` (routes.py:444) adds a clearing `Set-Cookie` to any `401` when a session cookie was presented. |
| Restart | Every session is gone; an old cookie gets `401` with a clearing cookie (captured in §3.8). |

### 2.9 CSRF bootstrap and Origin validation

There are two kinds of CSRF context, both synchronizer tokens stored on the
server.

- **Anonymous** (before sign-in): `GET /api/v1/auth/csrf` without a valid
  session calls `SessionStore.new_context` (sessions.py:180). It creates a
  random context ID (sent as the HttpOnly `lambda_csrf` cookie,
  `Max-Age=900`) and a token (sent in the JSON body). The store keeps
  `sha256(context_id) → token`. A presented old context is deleted, so
  only the newest token works. Anonymous tokens are accepted only by
  register and login, and only together with their context cookie.
- **Session-bound**: created with the session and stored in its record.
  `GET /auth/csrf` with a valid session returns the **current** token
  without rotating it and without setting a cookie, so several tabs can
  share it:

  ```http
  GET /api/v1/auth/csrf     (valid session cookie)  — captured on 2026-12-13
  HTTP/1.1 200 OK
  {"csrf_token": "<csrf-token>", "scope": "session"}
  ```

`check_csrf` (studio_auth/service.py:174) first requires the header to have
the exact token format. It then compares with `hmac.compare_digest`
(`tokens_equal`, sessions.py:29) against the current token of the
**presented** session, and, only on register and login, against the
presented anonymous context. A token is useless without the cookie it
belongs to. Alice's valid token sent with Bob's cookie is rejected:

```http
POST /api/v1/programs   (Bob's cookie, Alice's session token) — captured on 2026-12-13
HTTP/1.1 403 FORBIDDEN
{"error": {"code": "csrf_failed", "message": "Security token is missing or out of date. Reload the page and try again."}}
```

**Origin** (`check_origin`, origin.py:6) is an exact string comparison
against `STUDIO_ALLOWED_ORIGINS`. The default is
`http://127.0.0.1:<port>` and `http://localhost:<port>`; wildcards and
trailing slashes are rejected at startup (`_parse_origins`, config.py:86).
It is **required** on every unsafe `/api/v1` request. On
`GET /api/v1/auth/csrf` and `POST /rpc` it is optional, but a present
header must match. `null` is never allowed. The Origin check always runs
before the token check.

```http
POST /api/v1/programs   (valid cookie and token, no X-CSRF-Token header) — captured on 2026-12-13
HTTP/1.1 403 FORBIDDEN
{"error": {"code": "csrf_failed", ...}}

POST /api/v1/programs   (valid cookie and token, Origin: http://evil.example)
HTTP/1.1 403 FORBIDDEN
Content-Type: application/json
Content-Length: 83
Cache-Control: no-store

{"error": {"code": "origin_rejected", "message": "Request origin is not allowed."}}
```

In the browser, `AuthAdapter` (auth.js) reads the token only from the JSON
bodies of `/auth/csrf`, `/auth/login`, and `/auth/password`
(`acceptSession`, auth.js:88; `refreshCsrf`, auth.js:131), and keeps it in
`this.token`. `unsafeCall` (auth.js:115) and `StorageAdapter.request`
(storage.js:72) renew it once after `403 csrf_failed`. That is safe because
CSRF rejection happens before any data is touched.

### 2.10 Sensitive values

| Value | Where it exists | Never |
| --- | --- | --- |
| Password | Request body → NFC string in memory for one request | Stored, logged, or returned |
| Password verifier (Argon2id PHC) | `accounts.verifier` | Returned by any endpoint; logged; printed by `admin` (which shows counts only) |
| Raw session ID | `Set-Cookie` header; the browser's HttpOnly cookie | Stored on the server (only its SHA-256); in a URL, HTML, JSON body, log, or `localStorage` |
| CSRF token | Server memory; the JSON body; a JS variable in `AuthAdapter` | In a cookie, `localStorage`/`sessionStorage`, the DOM, or a URL |
| CSRF context ID | HttpOnly `lambda_csrf` cookie; SHA-256 in server memory | Readable by JS; logged |

Logging defenses:

- Routes log only the method, the path, and the exception type
  (`on_unexpected`, routes.py:473).
- `logsafety.install()` (called in `server.py`) puts a `RedactingFilter`
  (studio_db/logsafety.py:37) on every root handler. It redacts cookie
  pairs, `Cookie`/`Set-Cookie`/`X-CSRF-Token` header lines, JSON members
  named `password`, `csrf_token`, `verifier`, and similar, and Argon2 PHC
  strings. It also drops exception message text.
- After the whole capture session, `grep -cE '[A-Za-z0-9_-]{43}'` over
  the server log printed `0`: no 43-character token appears in it.

### 2.11 How the owner ID scopes everything

The owner is derived in exactly one place, `owner()` (routes.py:232):

```python
def owner():
    """Session check for library routes; returns the verified account ID."""
    session = require_session()
    if request.method in UNSAFE_METHODS:
        require_session_csrf(session)
    return session.user_id
```

Every library route passes that value as the first argument of a
`DatabaseService` method. Nothing in the request can supply an identity:
the body validators reject unknown fields, so a body `owner_id` is just an
unknown field (captured below), and query parameters other than `limit`
and `cursor` are rejected.

| Concern | How it is scoped to the owner |
| --- | --- |
| Programs, collections | Every read and write SQL has `WHERE id = ? AND owner_id = ?` (`get`, `put`, `delete` in sqlite_store.py:233/345/374). A foreign ID behaves exactly like an unknown one (`_require`, studio_db/service.py:85). |
| Cases | Reached only through a collection already found with the owner filter (`_require_case`, studio_db/service.py:92). |
| Lists and cursors | `list(kind, owner_id)` filters by owner. The snapshot records `owner_id`; `resolve` treats another owner's token exactly like an unknown one (`expired`, snapshots.py:118). Each owner has its own LRU budget of 64 snapshots. |
| Revisions | Per record, and checked only **after** the owner filter found the record, so a foreign record's revision is never compared or revealed (no `409` or `428` leak). |
| Uniqueness | `name_taken` filters by `owner_id` (sqlite_store.py:289), backed by `UNIQUE (owner_id, name)`. Two accounts can both have a program named `sum` (captured below). Case names are unique within their collection. |
| Capacity | `count(kind, owner_id)`; total cases use `count_cases`, a JOIN through `collections.owner_id` (sqlite_store.py:282). |
| IDs | Generated by the server with a global (unscoped) existence check (`_new_id`, studio_db/service.py:78), so an ID never collides across accounts. |

### 2.12 Cross-account access, demonstrated

Alice owns `prg_80b8a1774ad54626` (revision 2) and collection
`col_e1b09f1cd705ac81`. Bob signs in with his own cookie jar. Captured on
2026-12-13 from this code:

```http
GET /api/v1/programs/prg_80b8a1774ad54626        (Bob)
HTTP/1.1 404 NOT FOUND
Content-Type: application/json
Content-Length: 71
Cache-Control: no-store

{"error": {"code": "record_not_found", "message": "program not found"}}

GET /api/v1/programs/prg_0123456789abcdef        (Bob; this ID does not exist)
HTTP/1.1 404 NOT FOUND
Content-Type: application/json
Content-Length: 71
Cache-Control: no-store

{"error": {"code": "record_not_found", "message": "program not found"}}

PUT /api/v1/programs/prg_80b8a1774ad54626        (Bob, valid CSRF, If-Match: "2" = Alice's real revision)
HTTP/1.1 404 NOT FOUND
{"error": {"code": "record_not_found", "message": "program not found"}}

DELETE /api/v1/collections/col_e1b09f1cd705ac81  (Bob)
HTTP/1.1 404 NOT FOUND
{"error": {"code": "record_not_found", "message": "collection not found"}}

GET /api/v1/programs?cursor=c1.boA4EMyTBAovyUiKOSeiew.programs.1   (Bob replays Alice's cursor)
HTTP/1.1 400 BAD REQUEST
{"error": {"code": "invalid_request", "message": "cursor has expired; request the first page again", "details": {"location": "query", "field": "cursor", "problem": "expired"}}}

GET /api/v1/programs                             (Bob)
HTTP/1.1 200 OK
{"items": [], "next_cursor": null}

POST /api/v1/programs  {"name":"sum", ...}       (Bob: the same name as Alice's program)
HTTP/1.1 201 CREATED
ETag: "1"
Location: /api/v1/programs/prg_2914cdc9acd64fd9

POST /api/v1/programs  {"name":"sum", ..., "owner_id":"usr_0000000000000000"}   (Alice)
HTTP/1.1 400 BAD REQUEST
{"error": {"code": "invalid_request", "message": "unknown field owner_id", "details": {"location": "body", "field": "owner_id", "problem": "unknown_field"}}}
```

The first two responses are identical in status, headers (apart from
`Date`), length, and body, so Bob cannot tell "exists but not yours" from "does not exist". The
`PUT` with Alice's real revision gets `404`, not `409` or `428`, because
the ownership check (step 10) comes before every `If-Match` check.

---

## 3. REST API and durable storage

### 3.1 Routes

| Route | Guard | Service call |
| --- | --- | --- |
| `GET /api/v1/health` | none | — |
| `GET /api/v1/auth/csrf` | Origin if present | `csrf_bootstrap` |
| `POST /api/v1/auth/register`, `/login` | Origin + CSRF (anonymous or session) | `register`, `login` |
| `POST /api/v1/auth/logout` | session + Origin + CSRF | `logout` |
| `GET /api/v1/auth/me` | session | `me` |
| `PUT /api/v1/auth/password` | session + Origin + CSRF | `change_password` |
| `GET/POST /api/v1/programs` | session (+ Origin + CSRF on POST) | `list_programs`, `create_program` |
| `GET/PUT/DELETE /api/v1/programs/{id}` | session (+ Origin + CSRF on PUT/DELETE) | `get_program`, `update_program`, `delete_program` |
| `GET/POST /api/v1/collections`, `GET/PUT/DELETE /api/v1/collections/{id}` | same | collection methods |
| `POST /api/v1/collections/{id}/cases`, `PUT/DELETE .../cases/{case_id}` | session + Origin + CSRF | `add_case`, `update_case`, `delete_case` |
| `POST /rpc` | Origin if present (RpcDispatcher) | Assign07 JSON-RPC |
| `/`, `/signin`, `/register`, `/studio/<file>` | none | static files |

Unknown paths give `404 record_not_found`, and known paths with the wrong
method give `405` with `Allow`, both before the session check
(`on_http_error`, routes.py:451).

### 3.2 Validation and processing order

For authenticated library routes the order (API.md §2.1.1) is: route →
method → session (401) → Origin (403) → CSRF (403) → query → size (413) →
media type (415) → JSON (400) → exists and owned (404) → `If-Match`
present (428) → `If-Match` well-formed (400) → `If-Match` current (409) →
body fields (400) → per-owner unique name (409) → per-owner capacity (409)
→ apply and commit.

The code follows this order because of how the calls are written.
`owner()` runs first, `body()` is evaluated as an argument before the
service call, and the service methods call `_require` →
`_check_revision` → `validation.*_input` → `_check_unique` →
`_check_capacity` inside one write transaction
(studio_db/service.py:176–185, 232–250). The validators in
`studio_db/validation.py` are pure functions. They reject unknown fields
first, then check each field's presence, type, blank-after-trim (names),
and length in code points. `If-Match` must be exactly one strong tag
`"<positive integer without leading zeros>"` (`_IF_MATCH_RE`,
validation.py:13).

### 3.3 Response and error format

Successes are JSON (`{"program": ...}`, `{"collection": ...}`,
`{"items": [...], "next_cursor": ...}`) or `204`. Every error uses one
envelope (`ApiError.to_body`, studio_db/errors.py):

```json
{"error": {"code": "<code>", "message": "<text>", "current_revision": 2, "details": {...}}}
```

`current_revision` appears only on `409 revision_conflict`; `details` only
where it helps (field, location, problem, max, `retry_after`). Codes and
statuses: `invalid_request` 400, `authentication_required` 401,
`invalid_credentials` 401, `origin_rejected` 403, `csrf_failed` 403,
`record_not_found` 404, `method_not_allowed` 405, `revision_conflict` /
`duplicate_name` / `capacity_limit` 409, `payload_too_large` 413,
`unsupported_media_type` 415, `precondition_required` 428, `rate_limited`
429, `internal_error` 500. Unexpected exceptions become a generic `500`;
only the exception type and the frames are logged, never request data
(routes.py:473).

### 3.4 ETags, `If-Match`, revisions

Every program and collection starts at revision 1. Each successful
mutation does `revision + 1` (`_bump`, studio_db/service.py:122). Case
mutations bump the parent collection, and its ETag is the precondition for
case routes. Captured on 2026-12-13 from this code (the "Save program"
trace of §1.3):

```http
POST /api/v1/programs  {"name":"sum","source":"1 + 2","description":"first program"}
HTTP/1.1 201 CREATED
Content-Type: application/json
ETag: "1"
Location: /api/v1/programs/prg_80b8a1774ad54626
Cache-Control: no-store

{"program": {"id": "prg_80b8a1774ad54626", "name": "sum", "source": "1 + 2", "description": "first program", "created_at": "2026-12-14T04:30:05.224Z", "updated_at": "2026-12-14T04:30:05.224Z", "revision": 1}}

PUT /api/v1/programs/prg_80b8a1774ad54626   If-Match: "1"   {"source":"1 + 2 + 3", ...}
HTTP/1.1 200 OK
ETag: "2"
{"program": {..., "source": "1 + 2 + 3", ..., "updated_at": "2026-12-14T04:30:05.262Z", "revision": 2}}

PUT /api/v1/programs/prg_80b8a1774ad54626   If-Match: "1"   (stale: another tab already saved)
HTTP/1.1 409 CONFLICT
ETag: "2"
{"error": {"code": "revision_conflict", "message": "If-Match revision 1 does not match current revision 2", "current_revision": 2}}

PUT /api/v1/programs/prg_80b8a1774ad54626   (no If-Match)
HTTP/1.1 428 PRECONDITION REQUIRED
{"error": {"code": "precondition_required", "message": "If-Match header is required"}}

POST /api/v1/collections/col_e1b09f1cd705ac81/cases   If-Match: "1"
     {"name":"one plus two","source":"1 + 2","expected":{"kind":"value","value":"3"},"description":""}
HTTP/1.1 201 CREATED
ETag: "2"
{"collection": {..., "revision": 2, "cases": [{"id": "case_26b843659af5eca0", "name": "one plus two", "source": "1 + 2", "expected": {"kind": "value", "value": "3"}, "description": ""}]}}
```

Because the revision check and the write happen in the same
`BEGIN IMMEDIATE` transaction, two concurrent saves with the same
`If-Match` are serialized. Exactly one wins and the other gets `409`.
`tests/test_07_concurrency.py` exercises this.

### 3.5 Pagination snapshots, cursor lifetime and ownership

`DatabaseService._list` (studio_db/service.py:135):

- **First page** (no cursor): one read transaction (`BEGIN`) reads the
  owner's whole ordered list (`ORDER BY seq`, the AUTOINCREMENT creation
  sequence). If more items remain than `limit`, the immutable tuple is
  stored in `SnapshotRegistry.create` (snapshots.py:86) under a 128-bit
  random token, and the cursor `c1.<token>.<kind>.<offset>` is returned.
  If nothing remains, no snapshot is kept.
- **Later pages** are served from the snapshot, never from the database.
  Records created, renamed, or deleted after the first page do not change
  the chain, and repeating a cursor returns the same page.
- **Checks** (`resolve`, snapshots.py:103): decode (`malformed`) → token
  exists **for this owner** (`expired`) → list kind matches (`wrong_list`)
  → offset in range (`malformed`).
- **Lifetime**: 600 s after last use, sliding (`_touch`), and at most 64
  snapshots per account, with LRU eviction inside that account only.
  Snapshots live only in process memory, so a restart expires every
  cursor. `StorageAdapter.listAll` (storage.js:105) restarts from page 1
  when a cursor expires.

Captured on 2026-12-13 from this code (Alice has three programs):

```http
GET /api/v1/programs?limit=1
HTTP/1.1 200 OK
{"items": [{"id": "prg_80b8a1774ad54626", "name": "sum", ..., "revision": 2}], "next_cursor": "c1.boA4EMyTBAovyUiKOSeiew.programs.1"}
```

The same cursor sent by Bob gives `400 expired` (§2.12).

### 3.6 Schema

This is the real schema of a live database, read from `sqlite_schema`.
Captured on 2026-12-13 from this code; `user_version = 1`,
`journal_mode = wal`. The source is `studio_db/schema.py:29 _V1`.

```sql
CREATE TABLE accounts (
    id           TEXT NOT NULL PRIMARY KEY,
    username     TEXT NOT NULL,
    username_key TEXT NOT NULL UNIQUE,
    verifier     TEXT NOT NULL,
    created_at   TEXT NOT NULL
) STRICT;
CREATE TABLE programs (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    id          TEXT NOT NULL UNIQUE,
    owner_id    TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    source      TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    revision    INTEGER NOT NULL CHECK (revision >= 1),
    UNIQUE (owner_id, name)
) STRICT;
CREATE TABLE sqlite_sequence(name,seq);
CREATE INDEX programs_owner_seq ON programs(owner_id, seq);
CREATE TABLE collections (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    id          TEXT NOT NULL UNIQUE,
    owner_id    TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    revision    INTEGER NOT NULL CHECK (revision >= 1),
    UNIQUE (owner_id, name)
) STRICT;
CREATE INDEX collections_owner_seq ON collections(owner_id, seq);
CREATE TABLE cases (
    collection_id     TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    id                TEXT NOT NULL,
    position          INTEGER NOT NULL CHECK (position >= 0),
    name              TEXT NOT NULL,
    source            TEXT NOT NULL,
    expected_kind     TEXT NOT NULL CHECK (expected_kind IN ('value', 'error')),
    expected_value    TEXT,
    expected_category TEXT,
    description       TEXT NOT NULL,
    PRIMARY KEY (collection_id, id),
    UNIQUE (collection_id, name),
    UNIQUE (collection_id, position),
    CHECK (
        (expected_kind = 'value' AND expected_value IS NOT NULL
            AND expected_category IS NULL)
        OR
        (expected_kind = 'error' AND expected_value IS NULL
            AND expected_category IN ('syntax', 'type'))
    )
) STRICT;
CREATE INDEX cases_id ON cases(id);
```

How each concept is represented:

| Concept | Representation |
| --- | --- |
| Account | `accounts` row: `id` (`usr_` + 16 hex), display `username`, lowercase `username_key` (UNIQUE gives case-insensitive uniqueness), `created_at`. |
| Password verifier | `accounts.verifier`: the Argon2id PHC string. In the captured DB both rows start `$argon2id$v=19$m=19456,t=2,p=1...`. No plaintext column exists. |
| Session | **Not in the schema.** Sessions, CSRF contexts, throttle counters, and cursor snapshots are process memory (§1.5). |
| Program | `programs` row. `seq` gives creation order for listing; `id` is the public ID; `revision` is the ETag. |
| Collection | `collections` row with the same columns minus `source`. |
| Case | `cases` row keyed by `(collection_id, id)`. `position` keeps order (UNIQUE per collection). The expected outcome is three columns, and the `CHECK` admits only a well-formed value case or error case. Cases have no `owner_id`: they inherit ownership from their collection. |
| Revision | `revision INTEGER CHECK (revision >= 1)` on programs and collections. A case change bumps its collection's revision. |
| Owner | `owner_id REFERENCES accounts(id) ON DELETE CASCADE`; with `foreign_keys=ON` an owner cannot be dangling. |

`STRICT` tables reject values of the wrong type. The `UNIQUE (owner_id,
name)` constraints are a backstop behind the service's SELECT checks: if
one ever fires, `_name_backstop` (studio_db/service.py:49) maps it to the
same `409 duplicate_name`. Migrations are numbered by `PRAGMA
user_version`, and each step runs in its own `BEGIN IMMEDIATE` together
with the version bump (`migrate`, schema.py:126). A database newer than
the code is refused.

### 3.7 Transactions, durability, interrupted operations

- **Boundaries.** `Database.transaction(write)` (sqlite_store.py:115)
  issues `BEGIN IMMEDIATE` for writes and `BEGIN` for reads on the
  thread's own connection (one connection per thread, `threading.local`).
  A nested call on the same thread joins the outer transaction. Every
  exception, including `KeyboardInterrupt`, rolls back. A failed `COMMIT`
  also rolls back and re-raises, so it becomes `500` and is never reported
  as success.
- **Check-then-write is one transaction.** `BEGIN IMMEDIATE` takes the
  write lock **before** the first SELECT. The existence, ownership,
  `If-Match`, uniqueness, and capacity reads therefore see the same state
  that the write changes, and no other writer can slip in between.
- **Whole-record writes.** A case mutation is: `UPDATE collections`
  (revision, `updated_at`) + `DELETE FROM cases WHERE collection_id = ?` +
  re-`INSERT` of all cases with fresh positions (`put` → `_write_cases`,
  sqlite_store.py:300). All of it happens inside the same transaction, so
  the collection and its cases change together or not at all.
- **Durability settings** (schema.py:22): `journal_mode=WAL` (checked; the
  connection is refused if WAL cannot be enabled), `synchronous=FULL` (the
  WAL is fsynced at every commit, so a committed change survives power
  loss), `foreign_keys=ON` (cascades and referential integrity), and
  `busy_timeout=5000`. The HTTP response is built only after the service
  method returns, which happens after `COMMIT`.

**Interruption, demonstrated.** A scratch script ran the real `Database`,
`SQLiteStore`, and `DatabaseService.add_case` in a child process, against a
copy of the evidence database. It wrapped `_insert_cases` so that, after
the collection UPDATE, the case DELETE, and the case INSERTs had executed
inside the open transaction, the process called `os._exit(1)`: no COMMIT,
no ROLLBACK, no cleanup. Captured on 2026-12-13 from this code:

```text
before: {"collection": "col_e1b09f1cd705ac81", "revision": 2, "updated_at": "2026-12-14T04:30:05.379Z", "cases": [[0, "one plus two"]]}
{"inside_open_transaction": {"case_rows": 2, "revision": 3, "in_transaction": true}}
child exit code: 1
after reopen: {"collection": "col_e1b09f1cd705ac81", "revision": 2, "updated_at": "2026-12-14T04:30:05.379Z", "cases": [[0, "one plus two"]]}
unchanged: True

$ python -m studio_db.admin check --db .../crash.sqlite3
database: .../crash.sqlite3
schema version: 1 (expected 1)
journal mode: wal
counts: accounts=2, programs=4, collections=1, cases=1
result: OK
```

Inside the transaction the process saw 2 case rows and revision 3. After
the crash, a fresh connection sees the complete prior state (1 case,
revision 2), and the integrity check passes. Uncommitted changes are never
visible to other connections and are discarded on recovery. The repository
test helper `tests/crash_child.py` does the same at several crash points
(mid-insert, before commit, after commit) for the automated suite; its
results are reported in TESTING.md.

### 3.8 Restart, backup validation, restore, and sessions during recovery

**Validation** (`check_database`, studio_db/admin.py:196, shared by
`check`, `backup`, and both sides of `restore`):

1. Open the file read-only (`mode=ro`, never created).
2. `PRAGMA integrity_check` returns `ok`.
3. `PRAGMA foreign_key_check` returns no rows.
4. `user_version` equals `SCHEMA_VERSION`.
5. Exactly the expected tables exist.
6. A warning is shown if the file mode is looser than 0600.

The output contains counts only, never row contents.

**Backup** (`backup_database`, admin.py:326) uses SQLite's online backup
API from a read-only connection into a temporary file in the target
directory. It validates the copy, fsyncs it, and renames it into place
with mode 0600. It works while the server runs.

**Restore** (`restore_database`, admin.py:433):

1. Validate the backup first.
2. Take an exclusive file lock on the live DB (`_lock_live`, admin.py:382,
   uses `locking_mode=EXCLUSIVE`). This fails while the server has the file
   open, so a restore cannot happen under a running server.
3. Checkpoint the WAL.
4. Ask for confirmation (`--yes` skips this).
5. Make a 0600 safety copy `<db>.pre-restore-<UTC>`.
6. Copy the backup next to the live file and validate the copy.
7. `os.replace` it onto the live path, and remove stale `-wal`/`-shm`
   files.
8. Check the result.

Captured on 2026-12-13 from this code. Alice had one more change after the
backup: she deleted program `sum`.

```text
$ python -m studio_db.admin check --db <scratch>/db/studio.sqlite3        (server running)
database: <scratch>/db/studio.sqlite3
schema version: 1 (expected 1)
journal mode: wal
counts: accounts=2, programs=4, collections=1, cases=1
result: OK
exit 0

$ python -m studio_db.admin backup --db <scratch>/db/studio.sqlite3 --dir <scratch>/backups   (server running)
backup written: <scratch>/backups/studio-20261214T043011Z.sqlite3 (mode 600)
counts: accounts=2, programs=4, collections=1, cases=1
contains only tables: accounts, programs, collections, cases (+ sqlite internal); no sessions or secrets
result: OK
exit 0

$ python -m studio_db.admin restore <backup> --db <scratch>/db/studio.sqlite3 --yes   (server STILL running)
error: the live database is in use (is the server running?): stop the server first
exit 2

DELETE /api/v1/programs/prg_80b8a1774ad54626   If-Match: "2"   (Alice, after the backup)
HTTP/1.1 204 NO CONTENT

(server stopped)
$ python -m studio_db.admin restore <backup> --db <scratch>/db/studio.sqlite3 --yes
safety copy of the previous database: <scratch>/db/studio.sqlite3.pre-restore-20261214T043011Z
restored <scratch>/backups/studio-20261214T043011Z.sqlite3 -> <scratch>/db/studio.sqlite3
database: <scratch>/db/studio.sqlite3
schema version: 1 (expected 1)
journal mode: delete
counts: accounts=2, programs=4, collections=1, cases=1
result: OK
Sessions are not restored: they live only in server memory, and the required server stop already signed everyone out.
exit 0
```

The restored file reports `journal mode: delete` because a copy made with
the backup API is a fresh file. On the next start, `schema.connect`
switches it back to WAL; the schema dump above, taken after the restart,
shows `journal_mode = wal`.

A damaged backup is refused before anything is touched (captured on
2026-12-13; the file is a truncated, partly overwritten copy):

```text
$ python -m studio_db.admin restore <scratch>/truncated.sqlite3 --db <scratch>/crash.sqlite3 --yes
error: backup failed validation; the live database was not touched
database: <scratch>/truncated.sqlite3
warning: file mode is 644; password verifiers are sensitive, use 600 (chmod 600)
problem: integrity_check could not run: database disk image is malformed
result: FAILED
exit 1
```

**After the restart** (same database path, new process), captured on
2026-12-13 from this code:

```http
GET /api/v1/auth/me      (Alice's pre-restart cookie)
HTTP/1.1 401 UNAUTHORIZED
Set-Cookie: lambda_session=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; HttpOnly; Path=/; SameSite=Strict
{"error": {"code": "authentication_required", "message": "Sign in to continue."}}

POST /api/v1/auth/login  (pre-restart CSRF token)
HTTP/1.1 403 FORBIDDEN
{"error": {"code": "csrf_failed", ...}}

(new /auth/csrf, then login with the same password: 200)

GET /api/v1/programs/prg_80b8a1774ad54626   (deleted after the backup, restored with the backup)
HTTP/1.1 200 OK
ETag: "2"
{"program": {"id": "prg_80b8a1774ad54626", "name": "sum", "source": "1 + 2 + 3", "description": "first program", "created_at": "2026-12-14T04:30:05.224Z", "updated_at": "2026-12-14T04:30:05.262Z", "revision": 2}}

POST /api/v1/auth/login  ("ghost", wrong password: was 429 before the restart)
HTTP/1.1 401 UNAUTHORIZED
{"error": {"code": "invalid_credentials", "message": "Username or password is incorrect."}}
```

Summary of state across a restart or restore:

- Accounts, verifiers, records, IDs, revisions, and ETags survive.
- Sessions, CSRF contexts, throttle counters, and cursor snapshots do not.

Restore cannot revive a session, because none was ever stored. Restoring
an older backup can bring back records deleted later, as shown. The
operator chooses which backup to restore, and the safety copy keeps the
state that was replaced. File modes after the run: directory `700`;
database, safety copy, and backup `600`.

---

## 4. LAMBDA3 implementation walkthrough

The language implementation is the instructor's
`assigns/07/LAMBDA3/lambda3.py`; the project uses it unchanged.
`Assig07/lambda_rpc/config.py:20` points `LAMBDA3_DIR` at
`MySolution/../../07/LAMBDA3`, and `ensure_lambda3_on_path` (config.py:33)
inserts it into `sys.path` and imports `lambda3`.

### 4.1 Map of `lambda3.py`

| Part | Lines | Contents |
| --- | --- | --- |
| Types | 14–75 | `Type` and its frozen dataclasses `TSint`, `TBool`, `TVoid`, `TTuple`, `TFun`, `TList`, `TOption`, `TA1sz`, `TLazy`, `TStcn`, `TMeta` (unification variable), `TPoly` (named type variable from an annotation); `_Scheme(quantified, typ)` at 70 |
| AST | 83–206 | `D0E000` base (89); `D0Eint` 103, `D0Ebtf` 108, `D0Eop0`–`D0Eop3` 113–137, `D0Evar` 139, `D0Eanno` 144, `D0Elam` 154, `D0Efix` 161, `D0Eapp` 171, `D0Eif0` 177, `D0Elet` 184, `D0Elets` 191, `D0Etupl` 197, `D0Eproj` 202; declarations `D0Cval` 95 |
| Values and environments | 208–285 | `ENVnil` 220, `ENVcns(name, value, rest)` 224; `D0Vint` 231, `D0Vbtf` 236, `D0Voptn`, `D0Vlist`, `D0Va1sz`, `D0Vlazy`, `D0Vstcn`, `D0Vtupl` 270, `D0Vlam(env, lam)` 275, `D0Vfix(env, fix)` 281 |
| Formatting / free vars | 288, 328 | `d0val_format`, `d0exp_fvset` |
| Evaluation | 378–660 | `d0env_search` 378, `_d0val_apply` 390, `d0exp_evaluate` 403 |
| Scanner / parser | 671–963 | `LambdaSyntaxError` 671, `_Token` 677, `_TOKEN_PATTERN` 683, `_KEYWORDS` 688, `_syntax_error` 697, `_tokens` 704, `_Parser` 720, `d0exp_parse` 946 |
| Type checker | 966–1316 | `TypeCheckError` 966, `_TypeSolver` 970 (`fresh` 975, `apply` 980, `_occurs` 998, `unify` 1010), `format_type` 1048, `d0exp_typecheck` 1078 (`check` 1120), `d0exp_parse_and_typecheck` 1306 |
| Compilers | 1331–1904 | instruction forms `_PyAssign`/`_PyDef`/`_PyIf` 1337–1358, `_PyCompiler` 1366 (`compile` 1387), `_JSCompiler` 1568, emitters 1575–1635, `_PYTHON_RUNTIME` 1638, `_JAVASCRIPT_RUNTIME` 1757, `d0exp_compile` 1865, `d0exp_compile_js` 1885 |

### 4.2 Scanner

`_TOKEN_PATTERN` (line 683) is one regular expression with named
alternatives, tried in order at the current offset:

```python
_TOKEN_PATTERN = re.compile(
    r'(?P<space>\s+)|(?P<comment>\#[^\n]*)|'
    r'(?P<int>[0-9]+)|(?P<name>[A-Za-z_][A-Za-z_0-9]*)|'
    r'(?P<symbol>=>|->|<=|>=|==|!=|[()+*/%<>=,.;:-]|\[|\])'
)
```

`_tokens` (line 704) is a **generator**:

- It matches at `offset`. If nothing matches, it raises
  `_syntax_error(source, offset, "Unexpected character '$'")`.
- It skips `space` and `comment` (`# ...` to end of line).
- It turns symbols and words in `_KEYWORDS` into tokens whose *kind is the
  text itself* (`'let'`, `'=>'`, `'+'`). Names and integers keep the kinds
  `name` and `int`.
- It ends with an `EOF` token.

Two-character operators come first in the alternation, so `<=` is never
read as `<` then `=`. Primitive names (`list_cons`, `print`, `a1sz_getat`,
…) are keywords, so they cannot be shadowed by variables. Because the
token stream is lazy, the parser pulls tokens on demand: a bad character
after an earlier syntax error is never reached, and the first problem in
reading order is the one reported. Offsets are converted to a one-based
line and column only when an error is built (`_syntax_error`, line 697).

### 4.3 Parser

`_Parser` (line 720) is a recursive-descent parser with one token of
lookahead (`self.token`). It uses two helpers: `take(kind)` consumes the
expected token or raises `Expected 'x', found 'y'`, and `accept(kind)` is
the optional version. The grammar, by method:

```text
expression      := 'lam' '(' name [':' type] ')' '=>' expression           (804)
                 | 'fix' name '(' name [':' type] ')' [':' type] '=>' expression
                 | 'if' expression 'then' expression 'else' expression
                 | 'let' declarations 'in' expression 'end'
                 | comparison
comparison      := additive [ ('<'|'>'|'<='|'>='|'=='|'!=') additive ]    (836, non-associative)
additive        := multiplicative { ('+'|'-') multiplicative }              (846, left-assoc)
multiplicative  := unary { ('*'|'/'|'%') unary }                           (853, left-assoc)
unary           := '-' unary | '+' unary | postfix                          (860; -e is D0Eop2('-', 0, e))
postfix         := atom { '(' parenthesized ')' | '.' int }                 (867; application, projection)
parenthesized   := '(' ')' | '(' e ':' type ')' | '(' e ')' | '(' e ',' ... ')'   (876)
atom            := primitive '(' args ')' | int | 'true' | 'false' | name | parenthesized   (896)
declarations    := { name ['[' name {',' name} ']'] [':' type] '=' expression [';'] }   (744)
type            := type_atom ['->' type]                                     (762, right-assoc)
```

Points that matter for programs:

- **Precedence** is encoded by the call chain. Binders (`lam`, `fix`,
  `if`, `let`) have the lowest precedence, and their bodies extend as far
  right as possible, so `lam (x) => x + 1` has body `x + 1`. Comparisons
  are non-associative: `1 < 2 < 3` raises "Chained comparisons require
  parentheses".
- **Application** is written `f(x)` and is left-associative in `postfix`,
  so `f(a)(b)` is `D0Eapp(D0Eapp(f, a), b)`. `f(a, b)` passes **one**
  argument, the tuple `(a, b)`, which is how the library writes
  multi-argument functions (`list_append(xs, ys)` in `mylib/list.lam`).
- **Binders**: `lam` binds one parameter; `fix f(x)` binds both the
  function name and the parameter in its body. A `let` holds a sequence of
  declarations, each seeing the earlier ones. The parser always builds
  `D0Elets` (line 833), even for one binding; `D0Elet` is never produced
  by the parser but is still supported by the checker, evaluator, and
  compilers.
- **Annotations**: a parameter (`lam (x: sint)`), a `fix` parameter and
  result, a declaration (`f : sint -> sint = ...`), or an expression
  (`(e : T)` becomes `D0Eanno`). Declarations may list type parameters
  `name[T, U]`, which is how polymorphism is requested (§4.5).

### 4.4 Expression representation (AST)

Each node is a dataclass with positional fields `arg1`, `arg2`, …, plus
`name` for operators and `ann` for annotations. Operators are not separate
classes: `D0Eop2('+', l, r)`, `D0Eop1('list_head', e)`,
`D0Eop0('list_nil')`, `D0Eop3('a1sz_setat', a, i, x)`. Lists of
declarations use the course's `fnlist_cons`/`fnlist_nil` from
`basics0.py`. The trace in §4.8 shows a real tree.

### 4.5 Type checker

`d0exp_typecheck` (line 1078) runs **before** any evaluation or
compilation. It creates one `_TypeSolver` (line 970) and calls
`check(expr, env, expected)` (line 1120). `env` maps each name to a
`_Scheme(quantified_meta_ids, type)`.

- **Meta variables.** `fresh()` (line 975) makes `TMeta(n)`. Unannotated
  `lam` and `fix` parameters, the result of each application, and the
  element type of `list_nil()` start as fresh metas. They print as `?tN`.
- **Unification** (`unify`, line 1010): first apply the substitution to
  both sides (`apply`, line 980, with path compression). If they are
  equal, stop. If either side is a meta, bind it, after the **occurs
  check** (`_occurs`, line 998), which raises
  `infinite type ?t0 = ?t0 -> ?t1`. Otherwise both sides must have the
  same constructor, and the arguments are unified recursively. Any
  mismatch raises `TypeCheckError(f'{where}: expected {left}, got
  {right}')`, where `where` names the construct (`'+'`,
  `'if condition'`, `'function application'`, …).
- **Rules** (selected):
  - `D0Evar` instantiates the scheme, or raises `unbound variable 'y'`.
  - `D0Eapp` (line 1218) checks the function, then the argument, makes a
    fresh result `r`, and unifies `function_type ~ argument_type -> r`.
  - `D0Elam` (line 1134) uses the annotation or the expected argument type
    (if a declaration annotation supplied one) or a fresh meta; it checks
    the body with the parameter bound monomorphically.
  - `D0Efix` (line 1149) binds the function name to `param -> result`
    *before* checking the body, which is what makes recursion type-check,
    then unifies the result with the body type.
  - `D0Eif0` requires `bool` and equal branch types. Arithmetic requires
    `sint` on both sides; comparisons return `bool`.
- **Let-polymorphism, explicit only.** In `D0Elets` (line 1169), an
  ordinary declaration is stored with `quantified = frozenset()`: it is
  **monomorphic**. Only a declaration with type parameters, such as
  `id[T] : T -> T = lam (x) => x`, is generalized. Each type parameter is
  mapped to a fresh meta while the declaration is checked, and those metas
  are then quantified (line 1195). Every later use instantiates new copies
  (`instantiate`, line 1106). Such a declaration must be annotated and
  must define a `lam` or `fix`. This is checked behavior, not
  Hindley-Milner's implicit generalization (captured in §4.9).
- **Result.** The final type is `solver.apply(result)`. Metas that nothing
  constrained stay visible: `lam (x) => x` has type `?t0 -> ?t0`.
- **Errors** are `TypeCheckError` (a `TypeError` subclass, line 966). One
  message quirk: for arithmetic the checker calls
  `unify(operand_type, TSint())`, so `1 + true` reports
  `+: expected bool, got sint`. "Expected" is the operand's actual type
  there. The studio compares error **codes**, not text, so verdicts are
  unaffected.

### 4.6 Evaluation

`d0exp_evaluate(dexp, denv=ENVnil())` (line 403) is an environment-based,
**call-by-value**, left-to-right interpreter:

- **Strategy.** In `f0_D0Eapp` (line 625) the function is evaluated, then
  the argument, then `_d0val_apply` runs. Binary operators evaluate both
  operands first (`f0_D0Eop2`, line 508). Tuples evaluate their components
  left to right (line 651: "Call-by-value: evaluate all components from
  left to right"). `f0_D0Eif0` (line 409) evaluates only the chosen
  branch. Laziness exists only through explicit `lazy_make`/`lazy_eval`
  (a memoized thunk, `D0Vlazy`).
- **Values.** `D0Vint` (Python `int`, so unbounded), `D0Vbtf`, `D0Vtupl`
  (`()` is unit), `D0Vlist`, `D0Voptn`, `D0Va1sz` (a mutable Python list),
  `D0Vlazy`, `D0Vstcn`, and two function values:
  - `D0Vlam(env, lam)` (line 275): a **closure**. Evaluating `D0Elam` just
    pairs the expression with the *current* environment (line 636). No
    copying is needed, because environments are immutable.
  - `D0Vfix(env, fix)` (line 281): also a closure, but the environment
    does **not** contain the function itself. `_d0val_apply` (line 390)
    adds it at each call: `env1 = ENVcns(fix.name, dfun, dfun.env)`, then
    binds the parameter in front. Recursion therefore works without a
    cyclic or mutable environment.
- **Environments.** `ENVnil()` / `ENVcns(name, value, rest)` (lines
  220–228) form a persistent linked list of frozen dataclasses. Extending
  is O(1) and never disturbs a captured closure. A new binding is consed
  in front, which is how shadowing works.
- **Variable lookup.** `d0env_search` (line 378) walks from the newest
  binding and returns the first match. A missing name returns the sentinel
  `D0V000()` ("HX: this indicates an error"). That cannot happen for
  checked programs, because unbound names are type errors.
- **`let`.** `f0_D0Elets` (line 424) evaluates each initializer in the
  environment built so far, then conses the binding, then evaluates the
  body. An initializer cannot see its own name; recursion uses `fix`.
- **Runtime checks.** Every primitive re-checks its value tags (`TypeError`
  on mismatch) even though checked programs never trip them. Genuine
  runtime errors are `ZeroDivisionError` (`/`, `%`), `ValueError`
  (`list_head(list_nil())`, `optn_get` of none), `IndexError` (array
  index), and `RecursionError` (deep recursion on the Python stack).
  `/` is floor division (`//`).
- **Formatting.** `d0val_format` (line 288) prints values without
  exposing closures: `<lam>`, `<fix>`, `(1, true)`, `[1, 2]`, `()`.

### 4.7 Compilers (Python and JavaScript)

`_PyCompiler.compile(exp, env)` (line 1387) lowers an expression to a
`_PyComp(result, instructions)`: a list of statements, plus the name of
the local that will hold the value after they run. This is a register-style
linearization similar to A-normal form. `env` maps **source names to
target locals**, so a variable compiles to no instruction at all; it is
just the name of an existing local.

| Source form | Lowering (line) | Python | JavaScript |
| --- | --- | --- | --- |
| `1`, `true` | 1391 | `_v1 = 1`, `True` | `let _v1 = 1;`, `true` |
| variable `x` | 1397 | (no code; `env[x]`) | same |
| `a + b` etc. | 1469 | `_v3 = (_v1 + _v2)`; `/` → `//` | `let _v3 = (_v1 + _v2);`; `/` → `Math.floor(a / b)`; `%` → floor-mod formula; `==` → `===` |
| `lam (x) => e` | 1414 | nested `def _vN(_aK): ... return r` | `function _vN(_aK) { ... return r; }` |
| `fix f(x) => e` | 1425 | `def _vN(_aK)`; inside the body `f` maps to `_vN` itself | same |
| `f(a)` | 1437 | function code, then argument code, then `_vM = f(a)`: left-to-right call-by-value | same |
| `if c then t else e` | 1503 | `_PyIf`: each branch's code stays **inside** its branch, so only one runs; both assign one join local | `let _vN; if (c) {...} else {...}` |
| `let x = e1 in e2` | 1523 | no assignment of its own; `x` is mapped to `e1`'s result local | same |
| tuple, `.i` | 1542, 1555 | Python tuple, `t[i]` | `_lambda_tuple([...])`, `_lambda_tuple_get(t, i)` |
| primitives | 1447, 1469 | runtime helpers `_lambda_list_cons`, `_lambda_optn_get`, … | same names in `_JAVASCRIPT_RUNTIME` |

The same instruction tree is printed by `_pyins_emit` (line 1575) or
`_jsins_emit` (line 1605). `d0exp_compile` (line 1865) and
`d0exp_compile_js` (line 1885) prepend the runtime helpers, wrap the code
in `_lambda_main()`, and end with `_lambda_result = _lambda_main()`.
Closures in the generated code are the target language's own closures: the
nested `def` / `function` captures the enclosing locals. `_JSCompiler`
(line 1568) is `_PyCompiler(javascript=True)`; the same class handles both
targets.

The two targets do not always agree with the interpreter. Generated
JavaScript was run with Node v22.23.5; captured on 2026-12-13:

| Source | Interpreter | Generated JS |
| --- | --- | --- |
| `7 / 0` | `ZeroDivisionError` (RPC `-32013`) | prints `Infinity` |
| `-7 / 2` | `-4` | `-4` |
| `-7 % 2` | `1` | `1` |
| `9007199254740993 + 0` | `9007199254740993` | `9007199254740992` (Number precision) |

The service never runs generated code. `lambda.compile` returns it as
text, and studio results come only from the interpreter, so these
differences do not affect verdicts. They are properties of the instructor's
compiler.

### 4.8 Trace 1: `1 + 2` from source to result

Captured on 2026-12-13 from this code. The script calls
`lambda3._tokens`, `d0exp_parse`, `d0exp_typecheck` (with
`_TypeSolver.unify` wrapped to log each call), `d0exp_evaluate`,
`d0val_format`, `d0exp_compile`, and `d0exp_compile_js`.

```text
SOURCE:            1 + 2

TOKENS:            int:'1'@0  '+'@2  int:'2'@4  EOF:''@5

AST:               D0Eop2(name='+', arg1=D0Eint(arg1=1), arg2=D0Eint(arg1=2))

TYPE CHECK:        fresh metas allocated: (none)
                   unify[+]: sint ~ sint        (left operand)
                   unify[+]: sint ~ sint        (right operand)
                   final type repr: TSint()     format_type: sint

EVALUATION:        eval D0Eop2  1 + 2  env=[]   => D0Vint(3)
RESULT:            D0Vint(arg1=3)               d0val_format: 3
```

Generated code (program body only; the runtime helpers come before it):

```python
def _lambda_main():
    _v1 = 1
    _v2 = 2
    _v3 = (_v1 + _v2)
    return _v3

_lambda_result = _lambda_main()
```

```javascript
function _lambda_main() {
  let _v1 = 1;
  let _v2 = 2;
  let _v3 = (_v1 + _v2);
  return _v3;
}
const _lambda_result = _lambda_main();
```

Through the service the same program gives (captured on 2026-12-13):

```text
POST /rpc {"jsonrpc":"2.0","id":1,"method":"lambda.interpret","params":{"source":"1 + 2"}}
{"jsonrpc": "2.0", "id": 1, "result": {"type": "sint", "value": "3"}}        [HTTP 200, 0.079 s]
```

About 0.08 s of that time is spawning the worker process. A
`lambda.typecheck` call, which needs no worker, takes about 0.002 s.

The uninstrumented part of this trace can be reproduced from `MySolution/`
with `.venv/bin/python -B` (`-B` keeps `__pycache__` out of the
instructor's directory):

```python
import sys; sys.path.insert(0, "../../07/LAMBDA3")   # as Assig07/lambda_rpc/config.py does
import lambda3 as l3
src = "1 + 2"
print([(t.kind, t.text) for t in l3._tokens(src)])  # [('int', '1'), ('+', '+'), ('int', '2'), ('EOF', '')]
e, t = l3.d0exp_parse_and_typecheck(src)
print(e)                                             # D0Eop2(name='+', arg1=D0Eint(arg1=1), arg2=D0Eint(arg1=2))
print(l3.format_type(t), l3.d0val_format(l3.d0exp_evaluate(e)))   # sint 3
print(l3.d0exp_compile(e)); print(l3.d0exp_compile_js(e))
```

The unification log and the evaluation call tree in §4.9 come from the same
calls, with `lambda3._TypeSolver.unify`, `lambda3.d0exp_evaluate`, and
`lambda3._d0val_apply` wrapped by logging functions. The inner helpers of
`d0exp_evaluate` call it by its global name, so wrapping the module
attribute sees every recursive call.

### 4.9 Trace 2: closures, environments, and `fix` recursion

```text
let
  k = 10;
  add_k = lam (x) => x + k;
  fact = fix fact(n) => if n <= 1 then 1 else n * fact(n - 1)
in
  add_k(fact(3))
end
```

The program has no type annotations, so every type below is inferred.
Captured on 2026-12-13 from this code.

**Tokens** (excerpt; 49 tokens including `EOF`):

```text
'let'@0 name:'k'@6 '='@8 int:'10'@10 ';'@12 name:'add_k'@16 '='@22 'lam'@24 '('@28 name:'x'@29 ')'@30
'=>'@32 name:'x'@35 '+'@37 name:'k'@39 ';'@40 name:'fact'@44 '='@49 'fix'@51 name:'fact'@55 '('@59
name:'n'@60 ')'@61 '=>'@63 'if'@66 name:'n'@69 '<='@71 int:'1'@74 'then'@76 int:'1'@81 'else'@83 ...
'in'@104 name:'add_k'@109 '('@114 name:'fact'@115 '('@119 int:'3'@120 ')'@121 ')'@122 'end'@124 EOF:''@127
```

**AST** (pretty-printed from the real objects):

```text
D0Elets(
  [ D0Cval('k', ann=None,
      D0Eint(10)),
    D0Cval('add_k', ann=None,
      D0Elam('x', ann=None,
        D0Eop2('+', D0Evar('x'), D0Evar('k')))),
    D0Cval('fact', ann=None,
      D0Efix('fact', 'n', ann=None, parameter_type=None,
        D0Eif0(
          D0Eop2('<=', D0Evar('n'), D0Eint(1)),
          D0Eint(1),
          D0Eop2('*',
            D0Evar('n'),
            D0Eapp(D0Evar('fact'), D0Eop2('-', D0Evar('n'), D0Eint(1)))))))
  ],
  D0Eapp(
    D0Evar('add_k'),
    D0Eapp(D0Evar('fact'), D0Eint(3))))
```

**Type check.** Each unification is shown with the substitution it added:

```text
fresh metas allocated: ?t0, ?t1, ?t2, ?t3, ?t4, ?t5
unify[+]: ?t0 ~ sint                                   bind ?t0 := sint      x in add_k is sint
unify[+]: sint ~ sint                                                        k is sint
unify[<=]: ?t1 ~ sint                                  bind ?t1 := sint      fix parameter n
unify[<=]: sint ~ sint
unify[if condition]: bool ~ bool
unify[-]: sint ~ sint
unify[-]: sint ~ sint
unify[function application]: sint -> ?t2 ~ sint -> ?t3   bind ?t2 := ?t3    fact(n-1): fix result ?t2, app result ?t3
unify[*]: sint ~ sint
unify[*]: ?t3 ~ sint                                   bind ?t3 := sint      so ?t2 = sint too
unify[if branches]: sint ~ sint
unify[body of recursive function 'fact']: sint ~ sint
unify[function application]: sint -> sint ~ sint -> ?t4   bind ?t4 := sint   fact(3)
unify[function application]: sint -> sint ~ sint -> ?t5   bind ?t5 := sint   add_k(...)
final type repr: TSint()        format_type: sint
```

The metas are `?t0` (`add_k`'s parameter), `?t1`/`?t2` (`fact`'s
parameter and result, from `check` on `D0Efix` at line 1149), and
`?t3`–`?t5` (one result per application, line 1221). Inside the body,
`fact` already has type `?t1 -> ?t2`, so the recursive call unifies
against it. Unification then solves `?t2` through `?t3`. The function
values on their own (captured with the same instrumentation):

```text
TYPE OF 'lam (x) => x + 1': sint -> sint
TYPE OF 'fix fact(n) => if n <= 1 then 1 else n * fact(n - 1)': sint -> sint
TYPE OF 'lam (x) => x': ?t0 -> ?t0                      (nothing constrains ?t0)
TYPE OF 'let id[T] : T -> T = lam (x) => x in (id(1), id(true)) end': (sint, bool)
    unify[function application]: ?t1 -> ?t1 ~ sint -> ?t2    bind ?t1 := sint, ?t2 := sint
    unify[function application]: ?t3 -> ?t3 ~ bool -> ?t4    bind ?t3 := bool, ?t4 := bool
```

The last line shows explicit let-polymorphism. `id`'s scheme quantifies
`?t0`, and each use instantiates a fresh copy (`?t1`, then `?t3`). Without
`[T]`, the same program is a type error (§4.10).

**Evaluation.** This is the real call trace from wrapping
`lambda3.d0exp_evaluate` and `_d0val_apply`. Variable lookups are omitted.
Closures print as the names in the environment they captured; the first
binding listed is the newest.

```text
eval D0Elets  let ... in add_k(fact(3)) end       env=[]
  eval D0Elam  lam (x) => x + k                    env=[k=10]
    => D0Vlam(env=[k=10], lam (x) => ...)                                   closure captures k
  eval D0Efix  fix fact(n) => ...                  env=[add_k=<lam captured [k]>, k=10]
    => D0Vfix(env=[add_k=<lam captured [k]>, k=10], fix fact(n) => ...)     no self-binding yet
  eval D0Eapp  add_k(fact(3))                      env=[fact=<fix captured [add_k, k]>, add_k=..., k=10]
    eval D0Eapp  fact(3)                           (function first, then argument: call-by-value)
      apply D0Vfix to D0Vint(3)
      eval D0Eif0  if n <= 1 then 1 else n * fact(n - 1)
                                                   env=[n=3, fact=<fix captured [add_k, k]>, add_k=..., k=10]
        eval D0Eop2  n <= 1      => D0Vbtf(False)
        eval D0Eop2  n * fact(n - 1)
          eval D0Eapp  fact(n - 1)
            eval D0Eop2  n - 1   => D0Vint(2)
            apply D0Vfix to D0Vint(2)
            eval D0Eif0 ...                        env=[n=2, fact=..., add_k=..., k=10]
              ...
                  apply D0Vfix to D0Vint(1)
                  eval D0Eif0 ...                  env=[n=1, fact=..., add_k=..., k=10]
                    eval D0Eop2  n <= 1  => D0Vbtf(True)
                    => D0Vint(1)                   only the then-branch ran
                  => D0Vint(2)
          => D0Vint(6)
      => D0Vint(6)
    apply D0Vlam to D0Vint(6)
    eval D0Eop2  x + k                             env=[x=6, k=10]      add_k's captured env
      => D0Vint(16)
=> D0Vint(16)

RESULT VALUE: D0Vint(arg1=16)      d0val_format: 16
```

What the trace shows, step by step, with the code responsible:

1. `f0_D0Elets` (line 424) extends the environment one declaration at a
   time. `k=10` is bound, and `lam` is evaluated in `[k=10]`.
2. Evaluating `D0Elam` (line 636) builds `D0Vlam(denv, dexp)`: the closure
   records `[k=10]` and nothing else. Later bindings (`fact`) are not in
   it.
3. Evaluating `D0Efix` (line 638) builds `D0Vfix` capturing
   `[add_k, k]`. The closure does not contain `fact`.
4. `apply D0Vfix to D0Vint(3)` is `_d0val_apply` (line 390). It builds
   `ENVcns('fact', <the D0Vfix itself>, captured)`, then
   `ENVcns('n', 3, ...)`. That is why the body's environment is
   `[n=3, fact=..., add_k=..., k=10]`, and why the recursive call
   `fact(n - 1)` finds the function through `d0env_search` (line 378).
5. Each recursive call conses a fresh `n` in front. The old `n=3` frame is
   untouched and is used again for `3 * 2` after the call returns.
6. `apply D0Vlam to D0Vint(6)` evaluates `x + k` in
   `ENVcns('x', 6, [k=10])`, the closure's **captured** environment, not
   the caller's. That is lexical scoping.

**Compiled output** (body only). The generated Python was executed in the
capture script and printed `16`, the same as the interpreter.

```python
def _lambda_main():
    _v1 = 10                      # k
    def _v2(_a1):                 # add_k: closes over _v1
        _v3 = (_a1 + _v1)
        return _v3
    def _v4(_a2):                 # fact: the body refers to _v4 itself
        _v5 = 1
        _v6 = (_a2 <= _v5)
        if _v6:
            _v7 = 1
            _v12 = _v7
        else:
            _v8 = 1
            _v9 = (_a2 - _v8)
            _v10 = _v4(_v9)
            _v11 = (_a2 * _v10)
            _v12 = _v11
        return _v12
    _v13 = 3
    _v14 = _v4(_v13)
    _v15 = _v2(_v14)
    return _v15

_lambda_result = _lambda_main()
```

```javascript
function _lambda_main() {
  let _v1 = 10;
  function _v2(_a1) {
    let _v3 = (_a1 + _v1);
    return _v3;
  }
  function _v4(_a2) {
    let _v5 = 1;
    let _v6 = (_a2 <= _v5);
    let _v12;
    if (_v6) {
      let _v7 = 1;
      _v12 = _v7;
    } else {
      let _v8 = 1;
      let _v9 = (_a2 - _v8);
      let _v10 = _v4(_v9);
      let _v11 = (_a2 * _v10);
      _v12 = _v11;
    }
    return _v12;
  }
  let _v13 = 3;
  let _v14 = _v4(_v13);
  let _v15 = _v2(_v14);
  return _v15;
}
const _lambda_result = _lambda_main();
```

The comments in the Python block are added here for reading; the compiler
emits none. Note that `k`, `add_k`, and `fact` produce no assignments of
their own: the `let` maps each source name to its initializer's register
(`_v1`, `_v2`, `_v4`). `fix` compiles to a `def` whose body refers to its
own name, and the `if` keeps each branch's code inside the branch.

Through the service (captured on 2026-12-13):
`{"jsonrpc": "2.0", "id": 3, "result": {"type": "sint", "value": "16"}}`.

### 4.10 Syntax and type errors: exact messages and origin

Captured on 2026-12-13 from this code by calling
`d0exp_parse_and_typecheck` directly:

```text
'let x = 1 in x + end'
  LambdaSyntaxError: msg='Expected an expression' lineno=1 offset=18 text='let x = 1 in x + end'
'1 + $'
  LambdaSyntaxError: msg="Unexpected character '$'" lineno=1 offset=5 text='1 + $'
'1 < 2 < 3'
  LambdaSyntaxError: msg='Chained comparisons require parentheses' lineno=1 offset=7
'1 + true'
  TypeCheckError: +: expected bool, got sint
'let id = lam (x) => x in (id(1), id(true)) end'
  TypeCheckError: function application: expected sint, got bool
'lam (x) => x(x)'
  TypeCheckError: function application: infinite type ?t0 = ?t0 -> ?t1
'y + 1'
  TypeCheckError: unbound variable 'y'
```

- **Syntax errors** come from `_Parser.error` / `take` / `atom` (`raise
  self.error('Expected an expression')`, line 943) and from `_tokens` for
  bad characters. `_syntax_error` (line 697) converts the token's offset
  into a one-based line and column and passes the line text. It builds a
  `LambdaSyntaxError`, a subclass of Python's `SyntaxError`, so
  `lineno`, `offset`, and `text` are standard attributes. `x + end` fails
  at column 18, where `end` stands in place of an operand.
- **Type errors** come from `_TypeSolver.unify` (mismatch and occurs
  check) and from `check` (unbound variable, non-function where a function
  is expected, tuple index out of range, polymorphic declaration rules).
  The fifth example shows that unannotated `let` bindings are monomorphic:
  `id` is fixed to `sint -> sint` by `id(1)`, so `id(true)` fails.

`LambdaService._parse` (Assig07/lambda_rpc/service.py:28) maps them to
JSON-RPC errors (captured on 2026-12-13 over HTTP):

```json
{"jsonrpc": "2.0", "id": 4, "error": {"code": -32010, "message": "LAMBDA syntax error: Expected an expression", "data": {"line": 1, "column": 18, "snippet": "let x = 1 in x + end"}}}
{"jsonrpc": "2.0", "id": 5, "error": {"code": -32011, "message": "LAMBDA type error: +: expected bool, got sint", "data": {"detail": "+: expected bool, got sint"}}}
```

### 4.11 How the JSON-RPC service connects the studio to LAMBDA3

| Method | Validation (methods.py) | LAMBDA3 calls (service.py) |
| --- | --- | --- |
| `service.health` | no parameters | — |
| `lambda.typecheck` | `source` only | `_parse` → `format_type` |
| `lambda.interpret` | `source` only | `_parse` → `format_type` → worker: parse, type-check, `d0exp_evaluate`, `d0val_format` |
| `lambda.compile` | `source`, `target` ∈ {`python`, `javascript`} | `_parse` → `d0exp_compile` / `d0exp_compile_js` (text only, never run) |

Request validation happens in two layers:

- **Envelope** (`_validate_envelope`, jsonrpc.py:36): `jsonrpc == "2.0"`,
  string `method`, an `id` that is a string, number, or null (not a
  boolean), `params` an object (an array is rejected per method), and no
  extra members. Failures are `-32600`.
- **Parameters** (methods.py): unknown keys, then a missing, non-string,
  or blank `source`, or one over 32,768 characters. Failures are `-32602`
  with `data.param`/`data.reason`.

Error mapping:

| Condition | Where | Code, `data` |
| --- | --- | --- |
| `LambdaSyntaxError` | service.py:32 | `-32010`, `{line, column, snippet ≤ 200 chars}` |
| `TypeCheckError` (including unbound variables) | service.py:43 | `-32011`, `{detail}` |
| Deadline passed | worker.py:89–98 | `-32012`, `{seconds: 5}` |
| `ZeroDivisionError` / `ValueError` / `IndexError` / `RecursionError` while evaluating | worker.py:22–26, 43–48 | `-32013`, `{kind: division_by_zero / invalid_operation / index_out_of_range / recursion_depth_exceeded, detail}` |
| `RecursionError` while parsing, checking, or compiling (deep nesting) | service.py:50, 78 | `-32602`, `{param: source, reason: "source nesting too deep"}` |
| Worker died, or any other exception | worker.py:110–128, jsonrpc.py:99–101 | `-32603` with no data; the traceback goes only to the server log |

**Timeout** (`run_interpretation`, worker.py:72):

- The worker is a fresh process from the `spawn` context, never `fork`,
  so it does not inherit the threaded server's locks.
- The deadline clock starts before `proc.start()`, so start-up counts.
- `parent_conn.poll(remaining)` waits. On timeout the parent raises
  `-32012`, and in `finally` it calls `terminate()`, `join(1)`, then
  `kill()` if needed.
- The server thread is never blocked longer than about 6 s, and a runaway
  program cannot keep a CPU after its deadline.
- Inside the child, evaluation runs in a thread with a 512 MiB stack and
  `sys.setrecursionlimit(100_000)`. Deep but finite recursion therefore
  works, and unbounded recursion ends in a `RecursionError` (`-32013`)
  instead of crashing the process.

Captured on 2026-12-13 from this code (through the studio's `/rpc`):

```text
lambda.typecheck "lam (x) => x + 1"
  {"jsonrpc": "2.0", "id": 2, "result": {"type": "sint -> sint"}}                         [HTTP 200, 0.002 s]
lambda.interpret "1 / 0"
  {"jsonrpc": "2.0", "id": 6, "error": {"code": -32013, "message": "LAMBDA runtime error: division by zero", "data": {"kind": "division_by_zero", "detail": "division by zero"}}}   [HTTP 200, 0.075 s]
lambda.interpret "let fib : sint -> sint = fix fib(n: sint): sint => if n < 2 then n else fib(n - 1) + fib(n - 2) in fib(30) end"
  {"jsonrpc": "2.0", "id": 7, "error": {"code": -32012, "message": "Interpretation timed out", "data": {"seconds": 5}}}   [HTTP 200, 5.012 s]
lambda.interpret {"source":"1","owner":"x"}
  {"jsonrpc": "2.0", "id": 8, "error": {"code": -32602, "message": "Invalid params", "data": {"param": "owner", "reason": "unknown parameter"}}}
lambda.compile "1 + 2" target "javascript"
  {"jsonrpc": "2.0", "id": 9, "result": {"target": "javascript", "code": "const _lambda_some_tag = Symbol(\"some\");\n ... function _lambda_main() {\n  let _v1 = 1;\n  let _v2 = 2;\n  let _v3 = (_v1 + _v2);\n  return _v3;\n}\nconst _lambda_result = _lambda_main();\n"}}

POST /rpc with Origin: http://evil.example
  HTTP/1.1 403 FORBIDDEN
  Content-Type: application/json
  {"error": {"code": "origin_rejected", "message": "Request origin is not allowed."}}
```

`fib(30)` returned after 5.01 s: the deadline, not the program, ended the
call.

### 4.12 Tests for representative programs, errors, and edge cases

The Assign07 suite (`Assig07/tests/`) drives the real `lambda3.py` through
the HTTP transport (Flask test client). `pytest --collect-only` collects
**160** tests there (collection only; run results are in
[TESTING.md](TESTING.md)). What the files demonstrate:

| File | What it proves |
| --- | --- |
| `test_interpret.py` | Representative programs: `20 + 22` → `sint`/`"42"`, factorial 6 → `"720"`, a tuple, a list, `print` returning unit; `fact(2000)` (a result of more than 4,300 digits) formats exactly, and a 5,000-digit literal parses (Python's int-to-string limit is lifted) |
| `test_typecheck.py` | `format_type` output for arithmetic, a `fix` function (`sint -> sint`), tuples, lists; source of exactly the maximum size is accepted |
| `test_lambda_errors.py` | Syntax errors carry line, column, and a ≤ 200-character snippet, including the right line in multi-line source; type errors carry `detail`; unbound variables are type errors for typecheck, interpret (without running), and compile |
| `test_function_values.py` | `<lam>`/`<fix>` formatting leaks no closure or environment internals |
| `test_compile.py` | Compiled code is byte-identical to calling `d0exp_compile` / `d0exp_compile_js` directly, for both targets; type errors stop compilation |
| `test_mylib.py` | Whole `mylib` libraries (`list.lam`, `optn.lam`, `strm.lam`, `a1sz.lam`) wrapped in `let ... in <demo> end` type-check, interpret, and compile; e.g. a quicksort on `A1sz` gives `[1, 2, 3, 4, 5]` |
| `test_runtime_and_limits.py` | Edge cases: division by zero, `list_head` of an empty list, unbounded recursion (a runtime error, not a timeout), `fib(30)` timing out with the configured seconds, the server staying usable after a timeout, oversized source, 1,000 nested parentheses and a 3,000-operator chain giving `-32602` instead of a crash |
| `test_worker_failures.py`, `test_injected_failures.py` | A worker that dies or fails during setup, and injected exceptions, become `-32603` without leaking tracebacks, and are logged on the server; one failing batch member does not break the others |
| `test_protocol.py`, `test_batch.py`, `test_params.py`, `test_transport.py`, `test_dispatch_boundary.py`, `test_health.py` | JSON-RPC envelope, batch, notification, parameter, and HTTP transport rules from RPC.md |

`conftest.py` (`assert_no_leak`) checks every error envelope for
tracebacks, file paths, and object reprs.

---

## 5. Integration, evidence, and limitations

### 5.1 How saved source reaches LAMBDA3, and how results stay attached

1. The source and expected outcome are **saved** through the REST API
   (`addCase` / `updateCase`, storage.js:175/182). A case copied from a
   program is a snapshot of that program's source at copy time
   (`copyFromProgram`, collections.js:294). Later program edits do not
   change it, and deleting the program does not touch the case.
2. **Run** (`run`, collections.js:358) first re-fetches the collection, so
   what runs is the committed state, not unsaved editor text. If the
   stored revision differs from the one on screen, the page switches to it
   and says so.
3. `runCases` (testing.js:87) freezes each case (`freezeCase`: `id`,
   `name`, `source`, `expected`) before the first call. Each case's
   `source` is sent verbatim as `lambda.interpret`'s `source`.
4. Every result is a frozen object carrying `caseId`, `caseName`, the exact
   `source` sent, the `expected` it was judged against, the raw `outcome`,
   and the `verdict`/`reason` from `judge` (testing.js:44). Results are
   stored per collection ID (`this.runs`, collections.js:38), so switching
   collections does not mix them.
5. When a case is edited or deleted after a run, `freshness`
   (testing.js:120) compares the result's `source` and `expected` with the
   case as it is now. `lastResultFor` (collections.js:446) then shows
   "outdated: edited after this run" instead of a stale pass or fail, and
   the run panel labels deleted cases.

Matching rules (`judge`):

- A value expectation passes only when `result.value === expected.value`,
  byte for byte (the type is not compared).
- An error expectation passes only when the error **code** has the same
  category: `-32010` syntax, `-32011` type.
- Runtime errors, `-32602` rejections, timeouts, and environment failures
  never pass.

### 5.2 Why the database service never executes LAMBDA

- **Different trust and resource profiles.** CRUD is short, transactional
  work done for an authenticated owner. Evaluation runs arbitrary
  user-written programs that can loop, recurse deeply, or allocate without
  bound. It needs a killable process and a deadline (§4.11), which a
  storage request has no reason to carry.
- **Transactions must stay short.** Writes hold `BEGIN IMMEDIATE`, the
  single SQLite write lock. Evaluating inside a write would block every
  other writer for up to 5 s and could push them past the 5 s busy
  timeout.
- **Expected results are claims, not computations.** A case records what
  the author *expects*; the point of a test is that the interpreter may
  disagree. Storing a computed value would make every case pass by
  construction.
- **Decoupling.** The stored data does not depend on a LAMBDA3 version; a
  new interpreter changes verdicts without migrating the database.
- **In code:** nothing in `studio_db/service.py`, `sqlite_store.py`, or
  `validation.py` imports `lambda3` or `lambda_rpc`. Source is validated
  only as a string (length ≤ 32,768 code points). `/rpc` reads no cookies
  and touches no account or library data (`RpcDispatcher` passes the raw
  WSGI request straight to the Assign07 app).

### 5.3 Test strategy and layers

Tests run against the real components: the real Flask app and routes, a
real SQLite file per test, real Argon2id (at the configured parameters),
and the real `lambda3.py`. Test doubles appear only where a failure has to
be injected (a crashing worker, a crashing writer). The layers, with the
files that implement them:

| Layer | Files | What it establishes |
| --- | --- | --- |
| LAMBDA3 JSON-RPC | `Assig07/tests/*` | §4.12: language outcomes, error mapping, limits, isolation |
| Library API contract | `tests/test_01`–`test_08` | Assign09 behavior, now behind authentication: transport, CRUD, cases, validation order, names/IDs/paging, revisions and no partial mutation (failed requests leave records unchanged; capacity is per account), concurrency (exactly one of two same-revision writers wins), deletion |
| Authentication | `test_10_registration.py`, `test_11_login.py`, `test_12_sessions.py`, `test_13_csrf_origin.py`, `test_14_throttle_and_logs.py` | Registration validation, duplicates, the blocklist, and NFC; generic sign-in failures, fail-closed malformed verifiers, and re-hashing; cookie flags, rotation, idle and absolute expiry (fake monotonic clock), and revocation; every unsafe route against every CSRF and Origin failure, with nothing changed; throttle keys and backoff per client address; no secret in any log record |
| Authorization and isolation | `test_20_route_protection.py`, `test_21_ownership_isolation.py` | Every route without a valid session is `401` and changes nothing; all session failures give the identical body; identity cannot come from the query or body; another account's records, cursors, names, capacity, and revisions are invisible or independent |
| Persistence and recovery | `test_22_restart_and_durability.py`, `test_23_crash_recovery.py` (with `crash_child.py`), `test_24_admin_cli.py` | Data survives restart while sessions and cursors do not; storage errors are never reported as success; a crash mid-insert, before COMMIT, or after COMMIT leaves the complete prior or new state; backup, validated restore, integrity check, and private file modes |
| Studio integration | `tests/test_09_studio_integration.py` (runs `tests/studio_demo.mjs`) | Starts the real `server.py` and drives the studio's own modules (`auth.js`, `storage.js`, `lambda3.js`, `testing.js`) in Node: register and sign in, save and reload a program, run a collection with one expected value and one expected type error through `/rpc`, and recover from a `401` with an unsaved edit held in memory |
| Browser end-to-end | `tests/test_30_e2e_browser.py` driving `tests/e2e_browser.mjs` | Headless Chromium on the real pages; the script restarts `server.py` mid-edit, so the session is really lost, and checks the 401 → same-page sign-in dialog → retried save path. It skips cleanly if Node, Playwright, or Chromium is missing, so whether it ran is recorded in TESTING.md |

The descriptions above come from each module's docstring and test names.
The test files are being finalized alongside this report. Which tests
exist, which were run, their observed results, and anything written but
not run are recorded in **[TESTING.md](TESTING.md)**, not here. The
captures in this report are separate, manual evidence: they show the
behavior on a live server and do not replace the automated runs.

### 5.4 What could go wrong if a key control were missing

| Control | Where | Without it |
| --- | --- | --- |
| **CSRF token** | `check_csrf`, studio_auth/service.py:174 | The exact-Origin check would be the only barrier. If the allow-list were ever widened by mistake (an extra origin served by another app on the machine, or a public origin added for a tunnel), a page there could make the browser send cookie-authenticated writes: deleting programs, or a login CSRF that signs the victim into the attacker's account so their work lands in the attacker's library. The token is the independent second layer. A request must carry a value that only a page able to read this API's JSON can have (no CORS, so a cross-origin page cannot read it), and the token must belong to the presented session (§2.9). If **both** the token and the Origin check were missing, `SameSite=Strict` would be the only defense, and it does not cover same-site contexts (sibling subdomains) or older browsers. |
| **Origin check** | `check_origin`, origin.py:6 | The token would be the only barrier for every unsafe route, so a token obtained any other way (pasted into a bug report, read by a malicious browser extension) would be enough for a cross-site write. The Origin check rejects every foreign page whether or not it holds a token, and it rejects a missing or `null` Origin. On `/rpc`, which has no token, it is the only request-level check besides the `application/json` media-type rule. |
| **Ownership scoping** | `owner()` + `WHERE ... AND owner_id = ?` | Any signed-in user could read, overwrite, or delete another user's programs by ID (IDOR). Different `404`/`409` answers would confirm which IDs exist; cross-account cursors would page through someone else's snapshot; uniqueness and capacity would leak across accounts. |
| **One transaction per mutation** | `Database.transaction(write=True)` | Check-then-write races: two saves with the same `If-Match` could both pass the revision check and silently lose one update. Two creates could both pass the capacity or uniqueness check. A crash between the collection UPDATE and the case INSERTs would leave a collection whose revision moved but whose cases are half-written (§3.7 shows the opposite outcome). |
| **Argon2id + dummy verify** | `Hasher`, passwords.py:90 | Plain or fast hashes (SHA-256) let a leaked database or backup be cracked at billions of guesses per second. Without the dummy verify, an unknown username would answer in about 0 ms instead of about 15 ms, turning the login form into a username oracle despite the generic message. |
| **Cursor binding to owner and list** | `SnapshotRegistry.resolve`, snapshots.py:103 | A cursor that leaked (logs, a shared URL) would page through another account's programs from a snapshot. Without the kind check, a programs cursor sent to collections could return mismatched records. |
| **Evaluator timeout and killable worker** | `run_interpretation`, worker.py:72 | One `fix f(x) => f(x)`-style or exponential program would occupy a server thread and a CPU indefinitely. A few such requests would exhaust the threaded server (denial of service), and a thread cannot be killed in Python. Deep recursion would crash the server process itself instead of a disposable worker. |
| **Throttle** | `Throttle`, throttle.py | Unlimited online guessing at about 15 ms per attempt (roughly 65 attempts per second per connection). With an account-only key, an attacker could lock any user out. |
| **Session hashing** | `digest`, sessions.py:25 | A memory dump or debug print of the store would expose live session IDs that can be replayed directly. |

### 5.5 Limitations and out-of-scope items

- **No password reset, account recovery, email verification, or MFA.** A
  forgotten password cannot be recovered through the API. A username and
  password are the only credential, and accounts prove nothing about a
  person's identity.
- **No account deletion or data export** through the API. An operator can
  delete an account row, and cascades remove its records.
- **Single process.** Sessions, CSRF contexts, throttle state, and
  snapshots are in-memory. A restart signs everyone out (shown in §3.8),
  and the app cannot run as several workers.
- **Throttling is per client address.** Guessing from many addresses is
  bounded only per address. Behind a proxy or tunnel every client has the
  proxy's address, so they would share one client key. `/rpc` and library
  routes are not rate limited; `/rpc` work is bounded only per request
  (5 s, 1 MiB).
- **No HTTPS locally.** A public deployment needs TLS,
  `STUDIO_SECURE_COOKIES=1`, and the public origin. The public-deployment
  bonus was not attempted.
- **Production operations are out of scope:** monitoring, log retention,
  scheduled and off-machine backups, backup encryption, and secret or
  certificate management. Backups contain password verifiers and must be
  protected like the database (they are written 0600).
- **No version history.** Only the current revision of a record is kept.
- **LAMBDA3 caveats** (instructor's code, used as is): unannotated `let`
  bindings are monomorphic; the arithmetic type-error wording reads
  backwards; generated JavaScript differs from the interpreter on division
  by zero and on integers above 2^53 (§4.7); `print` output goes to the
  worker's standard output, not to the studio.
- **Minor response details:** `204` responses carry Flask's default
  `Content-Type: text/html; charset=utf-8` header (with no body), and the
  `403` written by `RpcDispatcher` for `/rpc` bypasses the Flask
  after-request hook, so it lacks `X-Content-Type-Options` and the other
  hardening headers.

### 5.6 The next improvement: correct client identity plus a per-account global slowdown

**What.** Two changes that belong together:

1. A trusted-proxy setting (`STUDIO_TRUSTED_PROXY=<address>`). Only when
   the direct peer is that address, take the client address from the last
   hop of `X-Forwarded-For` (or `CF-Connecting-IP` behind a Cloudflare
   tunnel). Otherwise keep `remote_addr`.
2. A third login key, the account alone, that applies a **slowdown**
   instead of a block. For example, after 20 failures in 15 minutes from
   any mix of addresses, that account's verifications are limited to one
   every few seconds, or each attempt is delayed a little. A correct
   password is never refused outright.

**Why this one first.**

- It fixes the two real weaknesses this report documents (§2.7, §5.5).
  Today distributed guessing is limited only per address.
- Worse, as soon as the app sits behind any proxy, which is the only
  realistic way to deploy it, every user shares one client address. One
  person's 20 typos would then block sign-in for *everyone* for up to 15
  minutes, and the "nobody can lock out another user" property of the
  (account, client) key would collapse into a per-account lockout.
- A slowdown, rather than a lockout, keeps the anti-lockout property: the
  victim can still sign in, just more slowly. It also caps the attacker's
  total guess rate per account regardless of how many addresses they
  control.
- It also limits Argon2 CPU spent on one target account, which is the
  main denial-of-service lever against a memory-hard hash.

**Why not the alternatives first.** Durable hashed sessions would remove
the sign-out on restart, but that is an inconvenience, not an exposure.
They would also put session hashes into the database and its backups, and
restore would then need to revoke sessions. MFA is a larger change (TOTP
secrets to store and back up, recovery codes, new UI) and is listed as
out of scope; it also relies on a throttle that works, which this
improvement provides.

**How to test it.** Use the existing injectable clock (`auth_clock`) and
`client_ip`. Assert that a burst of failures from 25 addresses slows
attempt 21 for that account. Assert that the same burst does not change
another account's latency. Assert that, with a trusted proxy configured,
two different `X-Forwarded-For` values get independent client keys, while
a spoofed header from a non-proxy peer is ignored.
