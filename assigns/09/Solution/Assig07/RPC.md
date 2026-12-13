# LAMBDA3 JSON-RPC contract

## Transport and envelopes

Send UTF-8 JSON with `Content-Type: application/json` to `POST /rpc`. The
service is intended for local development. Well-formed JSON-RPC requests get
HTTP 200 even when their RPC outcome is an error. Malformed JSON also gets a
JSON-RPC Parse error with HTTP 200. Transport errors use HTTP status codes;
for example, an unsupported media type gets HTTP 415.

Every request has `jsonrpc: "2.0"`, a string `method`, object `params`, and an
`id` that is a string, number, or null. Omitting `id` makes a notification,
which receives no response and uses HTTP 204. A response has the same ID and
exactly one of `result` or `error`. IDs in batch responses can be reordered;
clients must match them by ID. A nonempty batch returns an array including
errors for invalid members, while valid notifications are omitted. An
all-notification batch returns an empty body with HTTP 204. An empty batch
returns one Invalid Request object, not an array.

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `service.health` | `{}` | `{"status":"ok","version":"1.0"}` |
| `lambda.typecheck` | `{"source":"..."}` | `{"type":"sint"}` |
| `lambda.interpret` | `{"source":"..."}` | `{"type":"sint","value":"42"}` |
| `lambda.compile` | `{"source":"...","target":"python"}` (or `javascript`) | `{"target":"python","code":"..."}` |

Source must be nonblank text no larger than 65,536 UTF-8 bytes. Interpretation
has a hard 2 second worker-process deadline. Expiry is reported as a timeout;
it does not prove that the program would never terminate. Generated code is
returned as text and is never executed by the service. Interpreted values use
LAMBDA3's formatter, including `<lam>` and `<fix>` for functions.

## Errors

| Condition | Code | `data` |
| --- | ---: | --- |
| Invalid JSON | -32700 | omitted |
| Invalid JSON-RPC envelope or batch member | -32600 | omitted |
| Unknown method | -32601 | omitted |
| Missing/wrong params, invalid target, blank/oversized source | -32602 | structured parameter and reason when applicable |
| Unexpected internal failure | -32603 | omitted; details are logged server-side |
| LAMBDA syntax error | -32010 | Diagnostic string |
| LAMBDA type-check error | -32011 | diagnostic string |
| Interpretation deadline | -32012 | `{"timeout_seconds":2.0}` |

Examples (IDs are illustrative):

Health:

```json
{"jsonrpc":"2.0","method":"service.health","params":{},"id":"h1"}
```
```json
{"jsonrpc":"2.0","result":{"status":"ok","version":"1.0"},"id":"h1"}
```

Type-check:

```json
{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"1 + 2"},"id":1}
```
```json
{"jsonrpc":"2.0","result":{"type":"sint"},"id":1}
```

Interpretation:

```json
{"jsonrpc":"2.0","method":"lambda.interpret","params":{"source":"6 * 7"},"id":2}
```
```json
{"jsonrpc":"2.0","result":{"type":"sint","value":"42"},"id":2}
```

Compilation:

```json
{"jsonrpc":"2.0","method":"lambda.compile","params":{"source":"1 + 2","target":"python"},"id":3}
```
```json
{"jsonrpc":"2.0","result":{"target":"python","code":"...generated Python..."},"id":3}
```

Syntax and type failures:

```json
{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"if then"},"id":"s"}
```
```json
{"jsonrpc":"2.0","id":"s","error":{"code":-32010,"message":"LAMBDA syntax error","data":"...diagnostic..."}}
```
```json
{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"1 + true"},"id":"t"}
```
```json
{"jsonrpc":"2.0","id":"t","error":{"code":-32011,"message":"LAMBDA type-check error","data":"...diagnostic..."}}
```

Batch with a call and a notification (the notification has no `id`):

```json
[{"jsonrpc":"2.0","method":"service.health","params":{},"id":"b"},{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"1 + 2"}}]
```
```json
[{"jsonrpc":"2.0","result":{"status":"ok","version":"1.0"},"id":"b"}]
```

Notification-only batch (HTTP 204 and an empty body):

```json
[{"jsonrpc":"2.0","method":"service.health","params":{}},{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"1 + 2"}}]
```

## JSON Schema

The following schema describes one request and one response envelope; the
HTTP endpoint accepts a request, an array of requests, or an invalid JSON-RPC
value that receives an Invalid Request error.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$defs": {
    "id": {"type": ["string", "number", "null"]},
    "request": {
      "type": "object", "required": ["jsonrpc", "method", "params"],
      "properties": {"jsonrpc": {"const": "2.0"}, "method": {"type": "string"}, "params": {"type": "object"}, "id": {"$ref": "#/$defs/id"}},
      "additionalProperties": true
    },
    "response": {
      "type": "object", "required": ["jsonrpc", "id"],
      "properties": {"jsonrpc": {"const": "2.0"}, "id": {"$ref": "#/$defs/id"}, "result": {}, "error": {"type": "object", "required": ["code", "message"], "properties": {"code": {"type": "integer"}, "message": {"type": "string"}, "data": {}}}},
      "oneOf": [{"required": ["result"], "not": {"required": ["error"]}}, {"required": ["error"], "not": {"required": ["result"]}}]
    }
  }
}
```
