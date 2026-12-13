# LAMBDA-studio Database API

The service exposes a versioned REST API at `/api/v1` and the integrated
Assign07 LAMBDA3 JSON-RPC API at `/rpc`. The REST API stores data in process
memory only: client reloads do not clear records, but stopping the service
does. The REST API stores source as text and does not parse or execute LAMBDA
programs. `openapi.yaml` is the machine-readable OpenAPI 3.1 REST contract;
the JSON-RPC contract is documented in [Assig07/RPC.md](Assig07/RPC.md).

## Records and limits

- A program has `id`, `name`, `source`, `description`, `created_at`,
  `updated_at`, and positive integer `revision`.
- A collection has `id`, `name`, `description`, `created_at`, `updated_at`,
  positive integer `revision`, and ordered `cases`.
- A case has an `id` unique within its collection, `name`, `source`, `expected`,
  and `description`. Case source is a snapshot and is independent of programs.
- Descriptions default to `""`. Names are trimmed before storage and must be
  nonblank. Names are unique among programs, among collections, and within an
  individual collection's cases. Comparisons are case-sensitive after trim.
- Source is 1–100,000 Unicode characters. Names are at most 200 characters;
  descriptions are at most 2,000. A collection holds at most 500 cases. The
  service holds at most 10,000 total programs, collections, and cases.
- List page size defaults to 50 and must be 1–100. IDs are opaque service-made
  strings. Timestamps are UTC ISO 8601 strings ending in `Z`.

Expected outcomes have exactly one of these forms:

```json
{"kind":"value","value":"720"}
{"kind":"error","category":"syntax"}
{"kind":"error","category":"type"}
```

The value is the exact formatted value returned by LAMBDA3. Syntax and type
expectations match only the corresponding LAMBDA3 error categories. Network,
timeout, and unexpected service failures never count as expected errors.

## Route behavior

Assign07 JSON-RPC methods are available by `POST /rpc` on this same server.
They retain the Assign07 envelopes and behavior: `service.health`,
`lambda.typecheck`, `lambda.interpret`, and `lambda.compile`. See
[Assig07/RPC.md](Assig07/RPC.md) for method parameters and error codes.

| Method | Route | Success |
|---|---|---|
| GET | `/api/v1/health` | `200`, service status and API version |
| POST | `/api/v1/programs` | `201`, new program and ETag |
| GET | `/api/v1/programs?limit=50&cursor=...` | `200`, full representations in `items` and `next_cursor` |
| GET | `/api/v1/programs/{id}` | `200`, program and ETag |
| PUT | `/api/v1/programs/{id}` | `200`, replace editable name/source/description; ETag required |
| DELETE | `/api/v1/programs/{id}` | `204`; ETag required |
| POST | `/api/v1/collections` | `201`, new empty collection and ETag |
| GET | `/api/v1/collections?limit=50&cursor=...` | `200`, full collection representations and `next_cursor` |
| GET | `/api/v1/collections/{id}` | `200`, collection with ordered cases and ETag |
| PUT | `/api/v1/collections/{id}` | `200`, replace metadata only; cases/order remain unchanged; ETag required |
| DELETE | `/api/v1/collections/{id}` | `204`; removes its cases; ETag required |
| POST | `/api/v1/collections/{id}/cases` | `201`, append case; collection ETag required |
| PUT | `/api/v1/collections/{id}/cases/{case_id}` | `200`, update case in place; parent ETag required |
| DELETE | `/api/v1/collections/{id}/cases/{case_id}` | `200`, updated collection; parent ETag required |

Create and update bodies omit server-managed IDs, timestamps, revisions, and
case order. Unknown fields are rejected. Program bodies contain required
`name` and `source`, plus optional `description`. Collection bodies contain
required `name` and optional `description`. Case bodies contain required
`name`, `source`, `expected`, and optional `description`.

New records start at revision 1. Every successful update, including a case
mutation, increments the containing record's revision exactly once and updates
its `updated_at`. Delete checks the revision but does not increment it.
Individual-record GETs and successful create/update responses return a strong
ETag with the quoted decimal revision, such as
`ETag: "3"`; send that exact string as `If-Match: "3"`. A missing record takes
precedence over a missing precondition and returns 404. Existing records with
no `If-Match` return 428. A stale value returns 409 and includes
`current_revision`; it makes no change.

List ordering is ascending opaque ID. The first page creates a complete
in-memory snapshot. Each opaque random cursor maps to a snapshot and next-page
offset held server-side; the token exposes neither IDs nor offsets. Later pages
return the captured representations despite concurrent creation, update, or
deletion. Cursor snapshots live until the process stops. Invalid cursors return
400.

Reads and mutations are protected by a repository transaction lock. Domain
invariants, capacity and precondition checks, and each commit occur within one
critical section. Request-shape validation runs before the service layer. A
collection deletion removes all embedded cases. Program deletion does not
affect case snapshots.

## Errors

Errors use `application/json` and this envelope:

```json
{"error":{"code":"revision_conflict","message":"The record changed since it was read.","current_revision":3}}
```

| HTTP | Codes | Meaning |
|---:|---|---|
| 400 | `invalid_request` | Invalid JSON, fields, IDs, cursor, or query parameters |
| 404 | `record_not_found` | Missing route or record |
| 405 | `method_not_allowed` | Known route, unsupported method |
| 409 | `duplicate_name`, `revision_conflict`, `capacity_limit` | Uniqueness, stale revision, or capacity issue |
| 413 | `invalid_request` | Source or HTTP body exceeds its limit |
| 415 | `unsupported_media_type` | Body media type is not `application/json` |
| 428 | `precondition_required` | Existing record mutation lacks `If-Match` |
| 500 | `internal_error` | Unexpected failure; details are logged server-side only |

## Examples

Create a program:

```http
POST /api/v1/programs
Content-Type: application/json

{"name":"sum","source":"20 + 22"}
```

```http
HTTP/1.1 201 Created
Content-Type: application/json
ETag: "1"

{"program":{"id":"opaque-id","name":"sum","source":"20 + 22","description":"","created_at":"2026-11-11T15:00:00.000Z","updated_at":"2026-11-11T15:00:00.000Z","revision":1}}
```

List and get use `GET /api/v1/programs?limit=50` and
`GET /api/v1/programs/{id}`. List returns
`{"items":[...],"next_cursor":null}`; get wraps the complete record in
`{"program":...}` and returns its ETag.

Update and delete are conditional:

```http
PUT /api/v1/programs/opaque-id
If-Match: "1"
Content-Type: application/json

{"name":"sum","source":"21 + 21"}
```

The update returns `200`, revision 2, and `ETag: "2"`. Deleting the current
version uses `DELETE /api/v1/programs/opaque-id` with `If-Match: "2"` and
returns `204` with an empty body.

List response example:

```json
{"items":[{"id":"opaque-id","name":"sum","source":"20 + 22","description":"","created_at":"2026-11-11T15:00:00.000Z","updated_at":"2026-11-11T15:00:00.000Z","revision":1}],"next_cursor":null}
```

Get response example (the response also has `ETag: "1"`):

```json
{"program":{"id":"opaque-id","name":"sum","source":"20 + 22","description":"","created_at":"2026-11-11T15:00:00.000Z","updated_at":"2026-11-11T15:00:00.000Z","revision":1}}
```

Update response example (with `ETag: "2"`):

```json
{"program":{"id":"opaque-id","name":"sum","source":"21 + 21","description":"","created_at":"2026-11-11T15:00:00.000Z","updated_at":"2026-11-11T15:00:00.000Z","revision":2}}
```

Delete response example:

```http
HTTP/1.1 204 No Content
```

Stale revision conflict:

```json
{"error":{"code":"revision_conflict","message":"The record changed since it was read.","current_revision":3}}
```

Invalid parameter example (`limit=0`):

```json
{"error":{"code":"invalid_request","message":"'limit' must be between 1 and 100."}}
```
