# Test and verification record

Run `python -m pytest -q` from this directory. The suite exercises the REST
contract through Flask's HTTP test client; all records are created through the
public API and no external service is needed for this database-only suite.

| Assignment behavior | Test name(s) | Result |
|---|---|---|
| Health, JSON content type, malformed JSON, unsupported media type | `test_health_and_content_types` | PASS |
| Browser page and storage adapter assets served by the app | `test_studio_assets_are_served` | PASS |
| Program create, get, update, delete, ETags | `test_program_crud_and_etag` | PASS |
| Collection create, ordered cases, case update/delete, collection delete | `test_collection_crud_and_case_order` | PASS |
| Missing, wrongly typed, blank, unknown, and oversized inputs | `test_invalid_program_payloads`, `test_size_limits_and_unknown_case_fields` | PASS |
| Duplicate names, unknown IDs/routes, unsupported method | `test_unique_names_unknown_ids_and_methods` | PASS |
| Missing/stale preconditions, revision values, no partial writes | `test_missing_precondition_and_stale_revision_do_not_mutate`, `test_failed_duplicate_update_has_no_partial_effect` | PASS |
| Stable cursor snapshot across concurrent add/update/delete | `test_list_snapshot_pagination_stable_under_add_update_delete`, `test_invalid_cursor_and_page_parameters` | PASS |
| Missing nested case takes precedence over missing precondition | `test_unknown_case_and_missing_header_order` | PASS |
| Atomic concurrent updates, one winner for one revision | `test_concurrent_same_revision_has_exactly_one_winner` | PASS |
| Program snapshots remain after program deletion; collection deletion removes cases | `test_delete_collection_removes_cases_and_program_delete_keeps_snapshot` | PASS |
| JSON error envelope on unknown path | `test_error_responses_are_json_and_do_not_disclose_internal_details` | PASS |
| Collection and total record capacity limits, failed mutation leaves state intact | `test_collection_and_total_record_capacity_limits` | PASS |
| Live studio save/reload and expected value + syntax case through LAMBDA3 | `python tools/integration_demo.py` (requires both services) | Not run in this environment |

The HTTP suite result on Python 3.12.3, Flask 3.1.3, and pytest 7.4.4:
**21 passed**. Python compile checks, `node --check studio/app.js`, OpenAPI YAML
parsing, and validation of all 71 local OpenAPI references also completed successfully.
The integration demo uses the real Assign07 `lambda.interpret` endpoint and
checks its documented syntax error code `-32010`; it does not replace LAMBDA3
with a fake interpreter. Run it as documented in `README.md` after starting
both services.
