# Testing

Run from `assigns/09/MySolution/`:

```sh
.venv/bin/python -m pytest -v
```

**Observed results** (2026-11-30):

| Environment | Result |
| --- | --- |
| Python 3.14.10, pytest 9.2.0, Node 22.23.5 | **263 passed in 2.41 s** |
| Python 3.13.18, pytest 9.2.0, Node 22.23.5 | **263 passed in 1.82 s** |
| Python 3.12.16 (spec minimum), pytest 9.2.0, Node 22.23.5 | **263 passed in 3.00 s** |

The 3.12 run used uv, with no project venv:

```sh
uv run --python 3.12 --no-project --with-requirements requirements.txt python -m pytest -q
```

`test_09` starts its three services with the same interpreter, so on that
run LAMBDA3 and the studio server also ran on 3.12.

| File | Spec item (Task 4) | Test functions | Test runs (with parameters) |
| --- | --- | ---: | ---: |
| `test_01_health_and_transport.py` | 1. health, content types, malformed/invalid requests | 16 | 31 |
| `test_02_crud.py` | 2. CRUD for programs and collections | 19 | 19 |
| `test_03_cases.py` | 3. add/update/delete cases, ordered retrieval | 13 | 13 |
| `test_04_validation.py` | 4. missing, wrongly typed, blank, oversized, unknown fields | 27 | 84 |
| `test_05_names_ids_paging.py` | 5. duplicate names, unknown IDs, page/cursor boundaries | 31 | 41 |
| `test_06_revisions_and_no_partial_mutation.py` | 6. revisions, stale conflicts, no partial mutation | 26 | 41 |
| `test_07_concurrency.py` | 7. concurrent updates with the same revision | 3 | 22 |
| `test_08_deletion.py` | 8. collection and program deletion | 6 | 6 |
| `test_09_studio_integration.py` | 9. studio-level demo with the real LAMBDA3 | 6 | 6 |
| **Total** | | **147** | **263** |

## How the tests reach the service

- **Items 1–8** use the Flask HTTP test client (`tests/conftest.py`). Every
  test request goes through routing, header handling, JSON parsing and
  serialization. All data is created through the public API. No test reads
  or writes the store directly.
- **Determinism.** Only two clocks are swapped, through the
  `DatabaseService` constructor. One is a timestamp clock that moves 1 ms per
  call, so "`updated_at` changed" checks cannot flake. The other is a fake
  monotonic clock, so the 10-minute cursor expiry can be tested without
  waiting. One test uses the real clock to check the timestamp format.
- **Capacity tests** start an app with small limits (for example, 2
  programs) instead of creating 500 records.
- **Item 9** starts three real processes on free ports: LAMBDA3 (Assign07,
  not a mock), the database service, and the studio server. It then runs
  `tests/studio_demo.mjs` with Node. That script imports the studio's own
  `storage.js`, `lambda3.js` and `testing.js` unchanged and calls them through
  the studio server, like the browser does. It prints a JSON report, which the
  pytest functions check.

## Requirement → tests

All test files are under `tests/`. Parameter counts are in brackets.

### 1. Health, content types, malformed and invalid requests (`test_01`)

| Behavior | Tests |
| --- | --- |
| `GET /health` → `200 {"status":"ok","version":"1.0"}` | `test_health_returns_ok_and_version` |
| JSON `Content-Type` on success and errors; charset parameter accepted | `test_success_responses_have_json_content_type`, `test_json_content_type_with_charset_is_accepted` |
| Missing or wrong `Content-Type` → `415` | `test_post_without_content_type_returns_415`, `test_post_with_wrong_content_type_returns_415` [4], `test_put_with_wrong_content_type_returns_415` |
| Malformed JSON / non-object body → `400 invalid_request` | `test_malformed_json_returns_400_malformed` [6], `test_non_object_json_body_returns_400` [5] |
| Body over 1 MiB → `413` | `test_body_over_1_mib_returns_413`, `test_oversized_body_is_413_even_with_wrong_content_type` |
| Unknown route → `404 record_not_found` JSON | `test_unknown_route_returns_404_json` [4] |
| Known route, wrong method → `405` + `Allow` | `test_health_rejects_post_with_405_and_allow_header`, `test_unsupported_method_on_record_route_returns_405` |
| Unexpected failure → `500 internal_error` with no internal details | `test_unexpected_failure_returns_500_without_internal_details` |
| UTC ISO 8601 timestamps | `test_timestamps_from_real_clock_are_utc_iso8601_with_ms` |
| GET/DELETE body ignored | `test_get_and_delete_ignore_a_request_body` |

### 2. Create, list, get, update, delete for programs and collections (`test_02`)

| Behavior | Tests |
| --- | --- |
| Create → `201`, full record, `ETag: "1"`, `Location` | `test_create_program_returns_201_full_record_etag_and_location`, `test_create_collection_returns_201_empty_cases_etag_and_location`, `test_created_program_location_can_be_fetched` |
| Description optional, name trimmed, source verbatim | `test_create_program_without_description_defaults_to_empty`, `test_create_program_trims_name_but_stores_source_verbatim` |
| List returns full records in stable order | `test_list_programs_when_empty`, `test_list_programs_returns_full_records_in_creation_order`, `test_list_collections_includes_cases_in_creation_order` |
| Get → record + `ETag` | `test_get_program_returns_record_and_etag`, `test_get_collection_returns_record_and_etag` |
| Update replaces fields, revision +1 | `test_update_program_replaces_fields_and_increments_revision`, `test_update_program_with_identical_values_still_increments_revision`, `test_update_program_omitting_description_resets_it_to_empty` |
| Collection update changes metadata only | `test_update_collection_changes_metadata_only_and_keeps_cases`, `test_update_collection_rejects_cases_field` |
| Delete → `204`, then `404`; name reusable | `test_delete_program_returns_204_then_404`, `test_delete_collection_returns_204_then_404`, `test_deleted_program_name_can_be_reused` |
| Opaque IDs per kind | `test_program_and_collection_ids_are_distinct_per_kind` |

### 3. Test cases (`test_03`)

| Behavior | Tests |
| --- | --- |
| Add → `201` collection, revision +1, appended at the end | `test_add_case_returns_201_collection_and_bumps_revision`, `test_add_case_appends_at_end_in_order` |
| All three `expected` shapes accepted | `test_add_case_accepts_all_three_expected_shapes`, `test_add_case_accepts_empty_expected_value_string` |
| Update in place keeps ID and position | `test_update_case_in_place_keeps_id_and_position`, `test_update_case_keeping_its_own_name_is_allowed` |
| Delete → `200` collection, remaining order kept | `test_delete_case_returns_200_collection_and_keeps_order`, `test_deleted_case_cannot_be_updated_or_deleted_again` |
| Ordered retrieval; case IDs unique within a collection | `test_get_collection_returns_cases_in_stored_order`, `test_case_ids_are_unique_within_collection` |
| Missing collection / case of another collection → `404`; GET on cases route → `405` | `test_case_routes_on_missing_collection_return_404`, `test_case_of_another_collection_is_not_found`, `test_get_on_case_collection_route_is_405` |

### 4. Field validation (`test_04`)

| Behavior | Tests |
| --- | --- |
| Missing required fields | `test_program_missing_required_field_returns_400_required` [3], `test_collection_missing_name_returns_400_required`, `test_case_missing_required_field_returns_400_required` [3], `test_expected_missing_inner_field_returns_400_required` [3] |
| Wrongly typed fields | `test_program_wrongly_typed_field_returns_400_type` [10], `test_case_wrongly_typed_expected_returns_400_type` [7], `test_case_invalid_expected_value_returns_400_invalid_value` [4] |
| Blank name / source | `test_blank_name_returns_400_blank` [4], `test_blank_source_returns_400_blank` [3] |
| Oversized fields (at limit accepted, one over rejected) | `test_name_of_100_chars_is_accepted_and_101_rejected`, `test_name_length_is_measured_after_trimming`, `test_source_at_limit_accepted_and_over_limit_rejected`, `test_case_source_over_limit_rejected`, `test_description_at_limit_accepted_and_over_limit_rejected`, `test_expected_value_over_limit_rejected`, `test_lengths_count_code_points_not_bytes` |
| Unknown fields, including server-managed ones and fields inside `expected` | `test_program_unknown_or_server_managed_field_returns_400` [5], `test_collection_unknown_field_returns_400` [4], `test_case_unknown_field_returns_400` [3], `test_unknown_field_inside_expected_returns_400` [4], `test_unknown_field_is_reported_before_other_problems` |
| Invalid query parameters and headers | `test_invalid_limit_returns_400` [8], `test_unknown_query_parameter_returns_400`, `test_repeated_query_parameter_returns_400`, `test_empty_cursor_returns_400_malformed`, `test_malformed_if_match_on_existing_record_returns_400` [10] |
| Update validated like create | `test_update_validates_body_like_create` |

### 5. Duplicate names, unknown IDs, pages and cursors (`test_05`)

| Behavior | Tests |
| --- | --- |
| Duplicate names → `409 duplicate_name`, after trimming, per scope | `test_duplicate_program_name_returns_409`, `test_duplicate_program_name_detected_after_trimming`, `test_duplicate_collection_name_returns_409`, `test_duplicate_case_name_within_collection_returns_409`, `test_rename_program_onto_another_name_returns_409`, `test_rename_collection_onto_another_name_returns_409`, `test_rename_case_onto_sibling_name_returns_409` |
| Equal names allowed in different scopes; case-sensitive | `test_program_and_collection_may_share_a_name`, `test_same_case_name_allowed_in_different_collections`, `test_names_are_case_sensitive` |
| Unknown IDs → `404` for every method | `test_unknown_program_id_returns_404_for_every_method` [6], `test_unknown_collection_id_returns_404_for_every_method` [6], `test_unknown_case_id_in_existing_collection_returns_404` |
| Page boundaries | `test_default_page_size_is_50`, `test_limit_100_is_maximum_page`, `test_exactly_limit_items_gives_single_page_with_null_cursor`, `test_limit_plus_one_items_gives_second_page_of_one`, `test_limit_1_walks_every_item_in_order_without_gaps_or_repeats`, `test_limit_may_change_between_pages` |
| Snapshot semantics | `test_snapshot_excludes_records_created_after_first_page`, `test_snapshot_keeps_captured_version_of_updated_and_deleted_records`, `test_collection_snapshot_keeps_captured_cases`, `test_reusing_a_cursor_returns_the_same_page` |
| Bad and expired cursors | `test_garbage_cursor_returns_400_malformed`, `test_cursor_with_offset_beyond_snapshot_returns_400_malformed`, `test_programs_cursor_on_collections_list_returns_400_wrong_list`, `test_well_formed_unknown_cursor_returns_400_expired`, `test_cursor_expires_after_10_idle_minutes`, `test_using_a_cursor_resets_its_idle_timer`, `test_least_recently_used_snapshot_is_evicted_at_capacity`, `test_cursor_is_not_valid_in_another_service_process` |

### 6. Revisions, conflicts, no partial mutation (`test_06`)

Each "leaves … unchanged" test GETs the record before and after the failed
request. It compares status, `ETag` and the whole JSON body, including
`revision` and `updated_at`.

| Behavior | Tests |
| --- | --- |
| Revision +1 per update; every case mutation +1 on the collection | `test_program_revision_increments_by_one_per_update`, `test_every_case_mutation_increments_collection_revision_once`, `test_updated_at_changes_and_created_at_does_not` |
| Stale `If-Match` → `409` with `current_revision` + `ETag` | `test_stale_program_put_returns_409_with_current_revision_and_etag`, `test_stale_program_delete_returns_409_and_keeps_record`, `test_stale_collection_put_and_delete_return_409`, `test_stale_case_add_update_delete_return_409`, `test_future_revision_in_if_match_is_also_a_conflict`, `test_stale_if_match_with_invalid_body_reports_conflict_first` |
| Missing `If-Match` → `428`; missing record → `404` regardless | `test_existing_program_without_if_match_returns_428` [2], `test_existing_collection_and_case_routes_without_if_match_return_428`, `test_missing_record_is_404_even_without_if_match`, `test_missing_record_is_404_even_with_malformed_if_match`, `test_missing_case_is_404_even_without_if_match`, `test_if_match_on_create_is_ignored` |
| No partial mutation after failure | `test_failed_program_put_leaves_record_unchanged` [8], `test_failed_program_delete_leaves_record_unchanged`, `test_failed_collection_put_leaves_collection_unchanged` [4], `test_failed_case_add_leaves_collection_unchanged` [5], `test_failed_case_update_and_delete_leave_collection_unchanged` |
| Capacity → `409 capacity_limit`, nothing created | `test_program_capacity_returns_409_and_creates_nothing`, `test_program_capacity_frees_up_after_delete`, `test_collection_capacity_returns_409`, `test_cases_per_collection_capacity_leaves_collection_unchanged`, `test_total_cases_capacity_leaves_collection_unchanged`, `test_duplicate_name_is_reported_before_capacity` |

### 7. Atomicity under concurrency (`test_07`)

Two threads, each with its own client, wait on a `threading.Barrier`, then
send their requests with the same `If-Match`. Each round checks for exactly
one success and one conflict, and that the final state has revision + 1
with the winner's content.

| Behavior | Tests |
| --- | --- |
| Two program PUTs with the same revision → exactly one `200`, one `409` (200 rounds) | `test_concurrent_program_puts_with_same_revision_exactly_one_succeeds` |
| Two case adds with the same collection revision → exactly one succeeds (50 rounds) | `test_concurrent_case_adds_with_same_revision_exactly_one_succeeds` |
| DELETE racing PUT → either `204` + `404`, or `200` + `409` | `test_concurrent_delete_and_put_with_same_revision_exactly_one_succeeds` [20] |

These tests set `sys.setswitchinterval(1e-6)` through a fixture and restore
it afterwards. See "Checking that the tests can fail" below for why.

### 8. Deletion (`test_08`)

| Behavior | Tests |
| --- | --- |
| Deleting a collection removes it and its cases | `test_deleting_collection_removes_it_and_its_cases`, `test_deleted_collection_name_can_be_reused_and_starts_empty`, `test_deleted_collection_cases_no_longer_count_toward_total_capacity`, `test_deleting_collection_does_not_touch_other_collections` |
| Updating/deleting a program leaves case snapshots unchanged | `test_updating_and_deleting_program_leaves_case_snapshots_unchanged`, `test_deleting_program_with_same_name_as_case_does_not_affect_case` |

### 9. Studio-level integration with LAMBDA3 (`test_09`)

| Behavior | Tests |
| --- | --- |
| Studio page served; `/api/v1` and `/rpc` reach the database and LAMBDA3 through the studio server | `test_studio_page_and_both_backends_are_reachable_through_the_studio_server` |
| Program saved (revision 1 → 2), then reloaded in a new adapter session with the same ID, revision and source; confirmed directly on the database | `test_program_is_saved_and_reloaded_in_a_later_session` |
| Collection created with a value case (snapshot of the program, expects `"720"`) and a type-error case (`1 + true`); stored in order at revision 3 | `test_collection_is_stored_with_both_cases_in_order` |
| Expected success: LAMBDA3 returns `720`, verdict PASS | `test_expected_value_case_passes_through_lambda3` |
| Expected error: LAMBDA3 returns a type error, verdict PASS | `test_expected_type_error_case_passes_through_lambda3` |
| Summary: 2 total, 2 passed, nothing else | `test_run_summary_reports_both_cases_passing` |

## Studio workflows (manual walkthrough)

The five studio flows (spec "LAMBDA-studio integration") are checked by
`tests/studio_walkthrough.py`. It drives the real page at
`http://127.0.0.1:8002/` in headless Chromium (Playwright 1.65), with all
three services running. It is a **manual script, not part of pytest**,
because it needs Playwright and a browser, and it stops and restarts
LAMBDA3 and the database for the outage checks. Run it like this:

```sh
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
# start LAMBDA3, a fresh database service and the studio server (README), then:
.venv/bin/python tests/studio_walkthrough.py     # prints ok/FAIL per check; exit 1 on any failure
```

On 2026-11-30 the final run had **0 failed checks**:

| Flow | What was checked | Observed |
| --- | --- | --- |
| 1. List, create, open, edit, save | create "factorial", Run → `value "720" : sint`; edit → revision 2; open from list shows saved source; duplicate name and blank name show the service's message | as expected |
| 2. Stale revision | another client saves revision 3; studio Save shows "the server now has revision 3. Nothing was overwritten", server still has the other client's text, my edits remain marked unsaved; **Reload server copy** loads revision 3; stale Delete also refused | as expected |
| 3. Collections | create, add 9 cases (one copied from a program), edit a case in place (position kept), delete one (order kept), reload after another client added a case; a conflicting add is refused and not applied | as expected |
| 4. Run against LAMBDA3 | 9 cases → 5 passed, 2 failed, 1 runtime error (`1 / 0`), 1 timed out (`fib(30)`). A case edited during the run is judged on the source that was sent and flagged "edited after the run". With LAMBDA3 stopped, all 9 cases are still reported as NOT RUN with the reason | as expected |
| 5. Unsaved edits, service stops | memory-only notice always visible; unsaved marker, tab dot, `●` in the title; with the database stopped the banner explains data loss and a failed Save keeps the edit; after restart the list is empty and the edit can be saved as a new program | as expected **after a fix** (below) |

**Bug found and fixed.** The first run failed flow 5. Typing into a program
while it was still opening was silently replaced when the server's response
arrived, and the edit was not marked unsaved. Save and reload had the same
problem, and so did the collection forms. Fields are now read-only, and shown
as busy, while a request whose response refills them is in flight
(`lockWhile` in `studio/static/dom.js`). A probe that types right after
opening a program now keeps the text and shows it as unsaved.

## Checking that the tests can fail

To check that the tests detect real bugs, scratch copies of the service were
deliberately broken. Each broken version was run against the suite (the copies are not
submitted):

| Bug introduced | Tests that failed |
| --- | ---: |
| Lock removed from the store (concurrency) | all 3 concurrency tests, on 3 of 3 runs, **after** the fix below |
| Body validated before the revision check | 1 |
| Later pages read live data instead of the snapshot | 3 |
| `updated_at` not changed on update | 4 |
| Names not trimmed before the duplicate check | 8 |
| `428` returned before `404` | 2 |
| Case PUT moves the case to the end | 1 |
| (item 9) expected value changed to `"721"` in the demo | 3 of 6 in `test_09` (LAMBDA3 still returned `720`) |

**Switch-interval fix.** With the lock removed completely, the first
version of the concurrency tests **still passed**. The check-then-write
window is so short that, with Python's default 5 ms thread-switch interval,
two threads almost never interleave inside it. The concurrency tests now
force a thread switch about every microsecond (`sys.setswitchinterval(1e-6)`).
With that, the broken version fails on every run. With the real lock, the
tests passed 10 of 10 repeated runs.

## Hand tests of the running service

Before the test suite was written, the service was run on port 8001 and
checked with curl. Results:

- create with a name padded by spaces → stored trimmed, `201`, `ETag: "1"`
- PUT `If-Match: "1"` → `200`, `ETag: "2"`
- the same PUT again → `409 revision_conflict`, `current_revision: 2`, record unchanged
- missing `If-Match` → `428`
- `GET /programs/doesnotexist` → `404`
- unknown ID with a stale `If-Match` → `404`
- paging with `limit=2` across a rename, a delete and a create kept the first page's snapshot
- garbage cursor → `400 malformed`
- cross-list cursor → `400 wrong_list`
- `limit=500` → `400 out_of_range`
- `text/plain` → `415`
- `PATCH` → `405` with `Allow`
