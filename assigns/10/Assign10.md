# Assignment #10 — Password-Authenticated, Crash-Resilient LAMBDA-studio

## Final project

**Due: Sunday, December 13, 2026.**

## Objective

Extend the Assign09 LAMBDA-studio library into a multi-user application with
application-managed password authentication and durable storage. The backend
must verify a user's password at sign-in, create and validate a server-managed
session on every protected request, and use the verified account ID to scope
data. A login screen alone is not access control: every program, collection,
and case operation must enforce authentication and record ownership on the
server.

This integration project combines Assign09's versioned REST API and LAMBDA3
studio integration with account registration, password verification, session
security, per-user authorization, and storage that recovers library data after
an application crash or restart. Start from your Assign09 work (or the
provided reference solution), preserving its API behavior except where this
specification extends it.

## Starting point and scope

Use Python 3.12 or later and an instructor-approved HTTP framework. This
assignment deliberately replaces the Clerk identity provider with a small
application-managed account system. Do not connect Clerk or add a second
external identity provider. The application owns account identifiers,
password verifiers, login sessions, and account-level authorization.

The studio provides registration and sign-in pages served by the application.
A user submits a username and password to the authentication API over the same
origin. On successful sign-in, the server creates a cryptographically random,
opaque session identifier and sets it in an HttpOnly cookie. Browser JavaScript
must never read or persist the session identifier. The server resolves the
cookie to a session and verified account ID; clients never submit an owner ID.

Unlike Assign09, Assign10 must use a regular persistent database; an in-memory
store, process-local dictionaries, or file-only persistence does not meet the
requirement. Use SQLite as the default, or another instructor-approved local
transactional database, for accounts and library records. Do not store plaintext passwords, reversible
passwords, or raw session identifiers. Do not execute LAMBDA source in the
library service. Test cases remain source snapshots and are run by
LAMBDA-studio through the real Assign07 LAMBDA3 service.

The required deployment target is a local, single-process application. Public
deployment remains an optional bonus. If the studio and API use different
origins, allow only explicitly configured studio origins and explain the
cookie, credentials, and CSRF implications. Prefer serving the studio and API
from one origin.

Everything submitted for this assignment must be inside `MySolution/`.

## Account and password requirements

Implement account creation, sign-in, sign-out, current-user lookup, and
password change. Password reset by email, email verification, social login,
MFA, and account recovery through an external provider are outside scope; state
this clearly in the documentation. Do not claim that a local classroom account
system provides identity proofing or production-grade account recovery.

Use a unique username as the account handle. Normalize usernames by trimming
surrounding whitespace and comparing case-insensitively; accept 3–32 ASCII
letters, digits, underscores, and hyphens, with a letter or digit first.
Assign each account an immutable, opaque user ID. The username is not the
owner key and may not be used as a substitute for the user ID in ownership
checks. Registration must not reveal whether a rejected username is already
in use; explain the generic response behavior in the UI and API contract.

Passwords are single-factor credentials. Require at least 15 Unicode code
points and accept spaces, printable characters, and Unicode. Support at least
64 characters without truncation; set the maximum to 256 Unicode code points
and reject larger inputs before hashing. Apply Unicode NFC normalization
before hashing and verification. Do not impose composition rules such as
mandatory uppercase, digits, or symbols. Reject a documented blocklist of common and
context-specific passwords with an actionable message. Allow password manager
autofill and paste.

Use a maintained password-hashing library and a password-specific, salted,
adaptive hashing algorithm. Argon2id is preferred; use at least 19 MiB memory,
two iterations, and one lane, or a more expensive configuration that remains
usable on the target machine. Benchmark and document the chosen work factor.
Use a documented instructor-approved alternative only if Argon2id is
unavailable. Store the algorithm and work parameters with each password
verifier so that hashes can
be upgraded after a successful login. Never use plaintext, reversible
encryption, fast general-purpose hashes such as SHA-256 alone, or a custom
password-hashing algorithm. Compare verifiers using the library's verification
function and fail closed on malformed or unsupported verifier data.

Rate-limit registration, sign-in, and password-change attempts. Throttle
repeated failures using both an account-oriented key and a client/network key;
use bounded temporary delays or lockouts that cannot be triggered forever by
an attacker against a victim account. Return generic sign-in failures that do
not reveal whether a username exists, is disabled, or has a wrong password.
Do not log passwords, session identifiers, password verifiers, or CSRF tokens.

Treat these controls as security requirements, not as optional polish. The
student must document remaining limits, including lack of email verification,
password reset, multi-factor authentication, and production operations.

## Session, browser, and request security

Use an opaque session identifier generated from a cryptographically secure
random source with at least 128 bits of entropy (256 bits is recommended). The
server stores only a verifier/hash of the session identifier, together with
its account ID, creation time, last-activity time, expiry, and revocation
state. Rotate the session identifier after successful sign-in and password
change. Invalidate the server-side session on sign-out. Changing a password
must revoke the user's other active sessions; the current session may be
rotated and retained.

Set the session cookie with `HttpOnly`, `SameSite=Lax` or stricter, `Path=/`,
and `Secure` whenever served over HTTPS. Do not set a broad `Domain`
attribute. Use a `__Host-` cookie name when the deployment conditions permit
it. For loopback-only local HTTP development, document the narrowly scoped
configuration needed for local testing; never disable `Secure` for a
non-loopback or public deployment. Do not put session identifiers in URLs,
HTML, JavaScript-readable storage, or logs.

Choose and document idle and absolute session lifetimes, enforce expiry on the
server, and explain whether sessions survive service restart. A suitable
project default is a 30-minute idle timeout and a 12-hour absolute lifetime.
A session is not made valid merely because its cookie remains in the browser.
The `GET /api/v1/auth/me` endpoint may return public account information, but
must never return session identifiers, password verifiers, or CSRF secrets.

Cookie-based authentication is ambient: browsers attach cookies automatically.
Therefore every state-changing request, including registration, sign-in,
sign-out, password change, and library mutations, must have CSRF protection.
Use a supported synchronizer-token or signed double-submit-token mechanism,
validate the token on unsafe methods, and validate the `Origin` header against
the configured application origin. `SameSite` is defense in depth, not the
only CSRF control. State-changing operations must not use `GET`. Protect
against session fixation by rotating the session after authentication.

Serve the studio and API from the same origin where possible. If cross-origin
requests are needed, allow only exact configured origins; never combine
wildcard origins with credentials. Configure credentialed CORS and preflight
behavior explicitly. Do not treat CORS as authentication or CSRF protection.
Use HTTPS outside loopback development. Never redirect API requests to an
HTML sign-in page: return JSON `401` for missing, invalid, expired, or revoked
sessions.

Use generic authentication errors, consistent response behavior, bounded
inputs, parameterized database operations, and safe logging. Do not expose
stack traces, database paths, password-hash details, or internal session
records in client responses.

## Authorization and data ownership contract

Programs and collections belong to exactly one immutable user ID. A user may
list, read, update, and delete only their own records. Case records are owned
through their parent collection. Every library route, including nested case
routes, must derive the owner from the server-validated session. Never accept
an owner ID or authenticated identity from a request body, query parameter,
URL parameter, or browser state.

A valid user requesting another user's record must receive the same `404`
behavior as for an unknown ID; do not reveal whether another user's ID exists.
All list queries, cursor snapshots, uniqueness checks, revisions, and capacity
checks must be scoped consistently. Bind every cursor snapshot to its account
ID; another account must not replay it. State whether capacity limits are per
account or global and enforce that choice consistently.

Authentication and authorization are different checks: a valid session
establishes the account identity, and each operation must still verify
ownership of its target record. Hiding controls in the studio is never
authorization.

## API behavior retained from Assign09

Keep the Assign09 resource-oriented REST API, validation rules, ETags,
`If-Match`, revisions, stale-write conflicts, uniqueness, pagination
snapshots, ordered case behavior, and atomic mutations, except for the
necessary addition of authentication and ownership scoping. Preserve the
Assign07 LAMBDA3 execution boundary: the database service stores source and
expectations but never executes LAMBDA source.

Public routes include the studio and authentication pages/assets (`/`,
`/signin`, `/register`, and `/studio/...`), the health check, CSRF bootstrap,
account-creation/sign-in routes that must be callable before authentication,
and the separate Assign07 `POST /rpc` LAMBDA3 endpoint. Document the RPC
endpoint's input and execution limits. It has no access to account or library
data; it is not a database route. Sign-out, current-user, password change, all
program routes, all collection routes, and all case routes require a valid
session. Specify precisely which CSRF bootstrap and authentication routes are
public and what protections they require.

The versioned API includes these authentication routes in addition to the
Assign09 library routes:

| Method and route | Access | Behavior |
|---|---|---|
| `GET /api/v1/health` | Public | Health status and API version; no mutation. |
| `GET /api/v1/auth/csrf` | Public bootstrap | Establish or refresh an Origin-checked CSRF context and return a short-lived token. |
| `POST /api/v1/auth/register` | Pre-auth; CSRF required | Create an account; return a generic acknowledgement; never accept an owner ID. |
| `POST /api/v1/auth/login` | Pre-auth; CSRF required | Verify credentials, rotate/set the session cookie, and return a session-bound CSRF token. |
| `POST /api/v1/auth/logout` | Authenticated; CSRF required | Revoke the current session and clear its cookie. |
| `GET /api/v1/auth/me` | Authenticated | Return public account ID and username only. |
| `PUT /api/v1/auth/password` | Authenticated; CSRF required | Verify current password, update verifier, revoke sessions, and rotate the current session and token. |

The unversioned `POST /rpc` route is a separate public Assign07 service, not an
authentication or library API route. Its JSON-RPC methods, schemas, limits,
and examples are specified in `Assig07/RPC.md`, linked from `API.md` and
`openapi.yaml`.

The CSRF bootstrap must provide an anonymous, server-validated CSRF context
for registration and login. After login or password change, bind a fresh CSRF
token to the new session and reject tokens from the previous context. The API
contract must define where the browser reads the CSRF token and the exact
`X-CSRF-Token` header format. Session cookies remain HttpOnly; CSRF tokens
must not be confused with session identifiers.

The retained Assign09 library routes are `POST/GET /api/v1/programs`,
`GET/PUT/DELETE /api/v1/programs/{id}`, `POST/GET /api/v1/collections`,
`GET/PUT/DELETE /api/v1/collections/{id}`, and
`POST /api/v1/collections/{id}/cases` plus
`PUT/DELETE /api/v1/collections/{id}/cases/{case_id}`. All library routes
require an authenticated session; list and item representations retain the
Assign09 schemas and conditional revision behavior. Include the full
versioned REST route table, request/response schemas, limits, and examples in
`API.md` and `openapi.yaml`. Document the separate `/rpc` contract with its
schemas, limits, and examples in `Assig07/RPC.md`, linked from `API.md` and
the OpenAPI entry.

Return a JSON error envelope for API errors, for example:

```json
{"error":{"code":"authentication_required","message":"Sign in to continue."}}
```

Return `401` for missing, invalid, expired, or revoked sessions; `403` for a
valid session whose request fails CSRF or origin checks; `404` for a missing
record or a record owned by another account; and the existing Assign09
statuses for validation, conflicts, preconditions, media types, and internal
errors. Do not redirect API calls to HTML.

The existing Assign09 revision semantics remain in force per account: ETags,
`If-Match`, stale-write conflicts, uniqueness, validation, pagination
snapshots, and atomic mutations. List and get responses must be scoped to the
verified user. Cursor tokens must be bound to that user and cannot be replayed
to read another user's snapshot. State whether capacity limits are per user or
global and enforce the choice consistently.

## Durability and crash recovery

Persist accounts, password verifiers, programs, collections, ordered cases,
revisions, timestamps, and owner IDs in a transactional durable store. A
successful mutation response means the transaction has committed. Use
transactions so interrupted mutations leave either the complete prior state
or the complete new state; never a partially written collection or case
update. Configure and document database durability settings, schema
migrations, backup procedure, and recovery steps.

Session state may be process-local and expire on application restart, or it
may be stored durably; choose one and document the exact behavior. If sessions
are durable, store only a verifier of the opaque session ID and ensure backup
and restore treatment cannot unexpectedly revive sessions or disclose usable
credentials. Password verifiers and account records are sensitive and require
restricted backup access. Backups must not include secrets such as deployment
keys, environment files, or raw session IDs.

At minimum, demonstrate that:

1. Accounts and saved records survive a clean service restart; session
   behavior after restart matches the documented choice.
2. Fault injection or controlled process termination around transaction
   commit does not corrupt the database or expose a partial mutation. On
   restart, integrity checks pass and the store presents either the prior
   committed state or the complete new state.
3. A backup can be created and restored with documented commands, and a
   restore is validated before replacing live data.
4. The backup is stored outside the live database file and contains no
   secrets or raw session IDs.
5. Password verifiers are never returned by any HTTP endpoint and are not
   written to application logs.

For SQLite, use transactions and an appropriate journal/synchronous mode,
enable foreign keys on every connection, and define how backups are taken
safely while the service is running (for example, SQLite's backup API). Include
a migration mechanism or a clearly documented initial schema strategy.
Account deletion and data-retention policy must be documented; if account
deletion is implemented, remove or explicitly handle all owned records and
sessions atomically.

## LAMBDA-studio workflows

The studio must provide registration and sign-in through the application's
own forms and session API. After sign-in it must:

1. Submit credentials only over the application origin and receive the
   server-managed session cookie. The browser must not construct, read, or
   persist the session identifier.
2. Support Assign09 program workflows: create/list/open/edit/save/delete
   programs; show unsaved changes; and handle stale revisions without
   silently overwriting newer data.
3. Support collection workflows: create/reload collections; add/edit/delete
   cases; run tests against the real LAMBDA3 service; and show per-case
   outcomes tied to the case ID and captured source snapshot.
4. Preserve unsaved edits when the session expires or a request receives
   `401`; show a sign-in prompt and allow the user to authenticate again
   without silently discarding work.
5. Show validation, network, permission/CSRF, rate-limit, authentication, and
   stale-revision errors clearly without exposing internal details.
6. Explain that this application manages passwords and sessions, while
   saved library records survive application restarts and can be recovered
   from the documented backup.

The authentication adapter owns authentication status and CSRF-token
handling; the storage adapter owns REST requests and database API details.
UI code must use these adapters rather than construct database requests ad
hoc. Results from a collection run remain associated with the case ID and
source snapshot that produced them, even if a saved case is edited while
execution is underway.

## Required tasks

### 1. Extend Assign09's API contract

Write `API.md` and `openapi.yaml` for the Assign09 routes with authentication
and CSRF requirements and durable storage behavior. Specify schemas, session
cookie behavior, CSRF token header, public routes, error/status codes,
ownership rules, limits, and cursor scope/lifetime. Include examples for:

- Registration and sign-in, with passwords shown only as placeholders.
- An authenticated database operation with its session cookie and CSRF
  header.
- Missing/expired session and failed CSRF check.
- Cross-account record lookup returning not found.
- Stale revision conflict.

Document password and session configuration without including secrets.

### 2. Implement password authentication and session security

Keep password verification, session handling, and CSRF validation in a
server-side authentication layer separate from HTTP route and database logic.
Use a maintained password-hashing library; do not implement a password hash
or session generator yourself. Fail closed on verification and storage
errors. Ensure every database route is protected, including nested case
routes, and use the server-validated account ID as the owner key. Avoid
leaking passwords, session IDs, CSRF tokens, verifiers, or internal details in
logs and errors.

Implement generic login errors and documented throttling. Protect all
cookie-authenticated state changes with CSRF and origin checks. The browser
must use the session cookie automatically and must not place credentials or
session IDs in URLs or application-owned storage. Do not implement bearer
session tokens as a substitute for the required cookie session.

### 3. Implement durable storage

Adapt the Assign09 storage interface to a transactional durable backend.
Preserve all API invariants, including atomic case mutations, uniqueness
scope, revision increments, stable pagination snapshots, and per-account
record isolation. Use parameterized database operations. Provide schema setup
or migrations, backup, restore, and integrity-check commands. A storage error
must not be reported as a successful mutation.

### 4. Integrate and test the studio

Extend the existing studio adapter and UI to support registration, sign-in,
sign-out, session expiry, CSRF, and all Assign09 workflows. The end-to-end
demonstration must register or use a documented test account, sign in, save
and reload a program, create and execute a collection with one expected value
and one expected LAMBDA3 error, and show the results. Do not mock password
verification or LAMBDA3 in the successful integration demonstration. For
automated tests, use isolated test accounts and test-only dependencies or
fixtures; make clear which tests use test-only helpers.

Automated tests must exercise the HTTP and persistence boundaries and cover:

1. Registration validation, duplicate usernames, password length and
   blocklist behavior, password normalization, and password change.
2. Correct password success; wrong password and unknown username produce
   generic equivalent errors; malformed verifier data fails closed.
3. Session creation and cookie flags, session rotation at sign-in, expiry,
   logout revocation, password-change revocation, and documented restart
   behavior.
4. Missing, malformed, expired, and revoked session rejection; no password,
   verifier, session ID, or CSRF token disclosure in responses or logs.
5. CSRF and origin validation for registration, sign-in, sign-out, password
   change, and every state-changing library request; safe reads do not mutate.
6. All database routes, including nested case routes, require authentication.
7. A user cannot list, get, update, delete, or infer another user's records;
   users' cursors and snapshots are isolated.
8. Assign09 validation, duplicate names, revisions, stale conflicts,
   pagination, atomicity, and case snapshots remain correct per account.
9. Login throttling is enforced and does not permanently lock out an account
   through repeated unauthenticated requests.
10. Data survives restart; transaction interruption leaves consistent data;
    backup, restore, and integrity checks work as documented.
11. The studio demonstration completes the password-authenticated and
    LAMBDA3-backed flow described above, including preservation of unsaved
    edits across an authentication failure.

Write `README.md` with setup, account and password policy, environment
variables, start/test commands, endpoint URLs, database location,
backup/restore and recovery instructions, and account/session limitations.
Write `TESTING.md` mapping requirements to test names and observed results.
Include an architecture diagram showing the browser, authentication forms,
password verifier, session and CSRF checks, REST API, storage adapter,
durable per-user store, and LAMBDA3. Write `AI-TRANSCRIPT.md` describing AI
assistance and review, or state explicitly that no AI was used.

## Submission

Submit under `MySolution/`:

- Password-authenticated LAMBDA-studio application and extended Assign09
  REST API.
- Account registration, password verification, session, and CSRF layers.
- Durable store, schema/migration, backup and restore tooling.
- `API.md` and `openapi.yaml`.
- Automated HTTP, authentication, persistence, and integration tests, plus
  `TESTING.md`.
- `README.md` with reproducible configuration, startup, usage, and recovery.
- `AI-TRANSCRIPT.md`.
- A project explanation report, either as `EXPLANATION.md` or a clearly
  labeled section in `README.md`, and a live walkthrough or presentation.
  Students must prepare slides for the presentation.

Do not submit virtual environments, caches, installed dependencies, database
files, test credentials, or secrets. Do not claim security or recovery
properties that are not implemented and tested.

## Project explanation

The explanation is a major part of this final project. Students must explain
the design and behavior of their implementation and support claims with
concrete evidence, such as API requests, database transactions, test cases,
or short code walkthroughs. The report and walkthrough should address these
topics:

### Architecture and design

- Show how the browser studio, REST API, authentication layer, persistent
  database, and LAMBDA3 JSON-RPC service fit together.
- Describe the responsibilities and boundaries of the main components.
- Trace a user action from the browser through the relevant server components
  and database or LAMBDA3 service.
- Explain the rationale and tradeoffs behind the database, session model,
  password-hashing parameters, rate limits, and deployment assumptions.

### Authentication, sessions, and authorization

- Walk through registration, sign-in, sign-out, current-user lookup, and
  password change.
- Explain username normalization and uniqueness, including generic
  registration and sign-in responses.
- Describe password policy, Unicode normalization, password hashing, and
  rate-limiting behavior.
- Explain session generation, storage, validation, expiry, rotation,
  revocation, cookie attributes, and behavior after restart.
- Walk through CSRF-token bootstrap and Origin validation. Identify sensitive
  values that must not be logged or stored in the browser.
- Show how the server derives the account ID from the validated session and
  scopes programs, collections, cases, cursors, revisions, uniqueness, and
  capacity checks to that account.
- Demonstrate how attempts to access another account's records are handled.

### REST API and durable storage

- Describe routes, validation, response/error formats, ETags, `If-Match`,
  revisions, pagination snapshots, and cursor lifetime and ownership.
- Present the schema and explain how accounts, password verifiers, sessions,
  programs, collections, cases, revisions, and owners are represented.
- Describe transaction boundaries, durability settings, and how interrupted
  operations avoid partial updates.
- Demonstrate restart behavior, backup validation, restore, and session
  treatment during recovery.

### LAMBDA3 implementation walkthrough

- Explain how source is tokenized or otherwise scanned, then parsed into the
  implementation's expression representation.
- Describe the type checker, how it assigns and checks types, and how syntax
  and type errors are reported.
- Explain evaluation, including the evaluation strategy, values, functions,
  environments, and variable lookup.
- If compilation is supported, show how expressions are translated into each
  supported target language.
- Explain how the JSON-RPC service connects the studio to parsing, type
  checking, interpretation, and compilation, including request validation,
  errors, and timeouts.
- Trace at least one small program from source through parsing, type checking,
  and evaluation. Show important intermediate representations and the result.
- Discuss tests for representative programs, errors, and edge cases.

### Integration, evidence, and limitations

- Explain how saved source and expected results reach the real LAMBDA3 service
  and how results remain associated with their case and source snapshot.
- Clarify why the database service stores source and expected results but
  does not execute LAMBDA source during CRUD operations.
- Thoroughly cover testing in the presentation: explain the test strategy and
  layers, show representative authentication, authorization, API, persistence,
  recovery, and LAMBDA3 tests, and present the evidence and observed results.
  State which checks were run, which were only written or remain unrun, and
  explain failures or gaps honestly.
- Discuss meaningful limitations and out-of-scope features, such as password
  reset, account recovery, MFA, and production operations.
- Identify one improvement you would make next and explain why.

The presentation must cover testing thoroughly, not just list test names.
Students should explain what each representative test demonstrates and how
the results support the project's claims. The walkthrough should include a
complete flow through the application and a small LAMBDA3 example. Students
should be prepared to explain what could go wrong if a key security,
ownership, persistence, or language implementation control were missing.

## Evaluation

Seventy percent of the project grade is for explaining the project; thirty
percent is for the implementation. The explanation grade reflects accuracy, clarity,
technical depth, and evidence. The implementation grade reflects the working
system, code quality, tests, and reproducibility.

| Evaluation area | Weight |
| --- | ---: |
| **Project explanation** | **70%** |
| Architecture, component boundaries, and design choices | 8.5% |
| Authentication, session security, CSRF, and ownership walkthrough | 12.5% |
| REST API behavior, database design, durability, and recovery | 10.5% |
| LAMBDA3 implementation walkthrough and source-to-result trace | 23% |
| Integration, test evidence, tradeoffs, and limitations | 15.5% |
| **Implementation** | **30%** |
| Password verification, secure sessions, and CSRF defense | 6% |
| Per-user authorization and data isolation | 6% |
| Durable storage, transaction safety, backup, and recovery | 7.5% |
| Assign09 API behavior and real LAMBDA3 integration | 6% |
| Automated tests, documentation, and reproducibility | 4.5% |

An implementation that stores plaintext passwords, trusts browser-supplied
identity, accepts unvalidated sessions, omits CSRF defenses for cookie
sessions, exposes another user's data, reports uncommitted changes as saved,
or cannot recover its durable store does not meet the core requirements.

## Optional extensions

Consider MFA, account data export/deletion, account recovery, audit events,
multiple database backends, or stronger backup rotation. Document retention
and recovery behavior for any extension. Do not add an external identity
provider in place of the required application-managed password flow.

### Bonus: Public deployment (+20 points)

Deploy the completed LAMBDA-studio website and backend so they are reachable
from outside the developer's computer and campus/local network. A Cloudflare
Tunnel or instructor-approved hosting approach is acceptable. A locally
running site, localhost URL, or screen recording alone does not qualify.

The public deployment must:

- Serve the studio and API over HTTPS. Set the session cookie's `Secure`
  attribute and configure the exact allowed origin.
- Use the same application-managed password verification, server-side session
  checks, CSRF defenses, rate limits, and per-user ownership in production.
- Keep the durable database on persistent storage that survives redeploys and
  restarts. Document its location, backup schedule, restore procedure, and
  availability limits.
- Keep password verifiers, session material, CSRF secrets, and other
  credentials out of source control, client bundles, URLs, logs, and public
  backups. Do not expose debug interfaces or an unauthenticated development
  server directly to the public internet.
- Provide the public URL and deployment notes in `README.md`, including safe
  account-creation instructions and any limits on who may register.

In `TESTING.md`, record checks performed from a device or network outside the
host's local environment: page loads over HTTPS, registration and sign-in
work, an authenticated library operation succeeds, an unauthenticated API
request is rejected, a cross-account lookup returns not found, a CSRF-invalid
mutation is rejected, and saved data remains after a deployment restart. Do
not include credentials in the submission. Keep the service available for the
instructor's review window.

## Security references

Use maintained libraries and review current guidance rather than inventing
cryptographic controls. The assignment's password and browser-session
requirements are informed by the [OWASP Password Storage Cheat Sheet],
[OWASP Authentication Cheat Sheet], [OWASP Session Management Cheat Sheet],
[OWASP CSRF Prevention Cheat Sheet], and [NIST SP 800-63B]. These references
do not replace implementation review or testing.

[OWASP Password Storage Cheat Sheet]: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
[OWASP Authentication Cheat Sheet]: https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
[OWASP Session Management Cheat Sheet]: https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
[OWASP CSRF Prevention Cheat Sheet]: https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html
[NIST SP 800-63B]: https://pages.nist.gov/800-63-4/sp800-63b.html
