# AI assistance and review record

AI tool used: OpenAI Codex.

Assistance included reviewing the assignment contract, resolving its open
choices (case-name scope, collection metadata updates, exact revision ETags,
cursor snapshot behavior, and error statuses), and drafting the service,
browser adapter, tests, schemas, and documentation. The primary prompt was to
construct a complete, high-quality Assign09 solution in the `Solution`
directory.

Review process: compare implementation routes, payload validation, revisions,
atomicity, snapshot pagination, and UI workflows against `Assign09.md`; review
OpenAPI and user documentation against the implemented limits; run the
HTTP-level automated tests; and record any environment-dependent live
LAMBDA3 integration separately. No student credentials or secrets are used.
