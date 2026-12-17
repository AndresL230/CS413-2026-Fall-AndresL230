# Testing (Assign10)

Run from `assigns/10/MySolution/`:

```sh
.venv/bin/python -m pytest                 # the whole suite, including the browser run
node tests/e2e_browser.mjs                 # the browser run on its own (needs npm ci --prefix tests)
(cd Assig07 && ../.venv/bin/python -m pytest)   # the Assign07 LAMBDA3 service's own tests
```

Every test talks to the application through HTTP (the Flask test client or a
real `server.py` subprocess) and, where a requirement is about storage, also
reads the SQLite file directly. No test mocks password verification, the
database, or LAMBDA3 unless it says so (see "Test-only helpers" below).

## Observed results of the final run

Run on 2026-12-14 against commit `d48bff9` (the code is unchanged in the
later commits, which only touch documents and add the slide deck), on
CachyOS Linux:

| Run | Environment | Result |
| --- | --- | --- |
| `.venv/bin/python -m pytest` | Python 3.14.10, pytest 9.2.0, Node 26.13.1, Chromium from the Playwright cache | **998 passed, 0 failed, 0 skipped** in 82 s |
| `node tests/e2e_browser.mjs` | same | **24/24 steps passed**, exit 0 |
| `cd Assig07 && ../.venv/bin/python -m pytest` | same | **160 passed** in 5 s |
| `uv run --python 3.12 --no-project --with-requirements requirements.txt python -m pytest -q` | Python 3.12.13 (spec minimum is 3.12), via uv | **998 passed, 0 failed, 0 skipped** in 81 s (this includes the browser run and `test_09`, whose servers ran on 3.12) |

The earlier final run (2026-12-13, commit `6da36a8`, Linux on WSL2) had 889
tests. The 109 added since then are exactly the two new modules,
`test_15_rehash_direction.py` and `test_16_deployment_settings.py`.

Nothing was skipped in the final run. The integration and browser tests skip
cleanly (they do not fail) when `node`, `tests/node_modules/playwright-core`,
a Chromium binary, or `assigns/07/LAMBDA3/lambda3.py` is missing; those skip
paths were checked separately by taking each prerequisite away.

## Test files

| File | Area | Test runs |
| --- | --- | ---: |
| `test_01_health_and_transport.py` | health, content types, malformed and oversized bodies, security headers, no CORS | 33 |
| `test_02_crud.py` | program and collection CRUD | 19 |
| `test_03_cases.py` | nested case add/update/delete and order | 13 |
| `test_04_validation.py` | field validation, unknown fields (including `owner_id`) | 87 |
| `test_05_names_ids_paging.py` | per-account unique names, IDs, cursor pagination, cursor expiry on restart | 41 |
| `test_06_revisions_and_no_partial_mutation.py` | revisions, If-Match, stale 409, per-account capacity, no partial writes | 42 |
| `test_07_concurrency.py` | two signed-in browsers racing with the same If-Match | 22 |
| `test_08_deletion.py` | deletion | 6 |
| `test_09_studio_integration.py` | real `server.py` + real LAMBDA3; `studio_demo.mjs` drives the real studio adapters | 15 |
| `test_10_registration.py` | registration, username and password policy, NFC, blocklist, password change | 88 |
| `test_11_login.py` | sign-in, generic failures, malformed verifiers, rehash | 33 |
| `test_12_sessions.py` | cookie flags, rotation, expiry, logout, password-change revocation, restart, uniform 401 | 31 |
| `test_13_csrf_origin.py` | CSRF and Origin on every unsafe route, anonymous token lifecycle, `/rpc` Origin rule | 185 |
| `test_14_throttle_and_logs.py` | throttling and expiry, log capture, log redaction | 47 |
| `test_15_rehash_direction.py` | re-hash on sign-in only ever strengthens a verifier | 9 |
| `test_16_deployment_settings.py` | HTTPS deployment settings, client-IP header (CF-Connecting-IP) trusted only from loopback, waitress `server.py` | 100 |
| `test_20_route_protection.py` | every library route requires a session | 100 |
| `test_21_ownership_isolation.py` | cross-account isolation, cursors, snapshots, uniqueness, capacity | 62 |
| `test_22_restart_and_durability.py` | restart, COMMIT failure, races, no verifier in any response | 17 |
| `test_23_crash_recovery.py` (+ `crash_child.py`) | process killed mid-transaction | 17 |
| `test_24_admin_cli.py` | `python -m studio_db.admin` check, backup, restore; file modes | 25 |
| `test_30_e2e_browser.py` | wraps `e2e_browser.mjs` (headless Chromium) | 6 |
| **Total** | | **998** |

## Spec items → tests

Test names are given without their parameters. Every test listed passed in
the final run.

### 1. Registration validation, duplicates, length, blocklist, normalization, password change

`test_10_registration.py`:
- `test_register_returns_generic_202_stores_argon2id_and_sets_no_session`, `test_registration_does_not_sign_in`
- `test_username_is_trimmed_and_display_spelling_is_kept`, `test_valid_usernames_are_accepted`, `test_invalid_usernames_rejected_with_invalid_format_and_nothing_stored`
- `test_duplicate_username_is_case_insensitive_and_keeps_the_original_row` (checks the stored row and verifier are unchanged), `test_register_response_is_identical_for_free_and_taken_usernames`, `test_register_validation_errors_do_not_depend_on_existing_usernames`
- `test_password_of_14_code_points_rejected_and_15_accepted`, `test_password_of_256_code_points_accepted_and_257_rejected_too_long`, `test_password_over_256_rejected_before_any_hashing`, `test_password_length_is_counted_in_code_points_after_nfc`
- `test_nfc_composed_registration_logs_in_with_decomposed_form`, `test_nfc_decomposed_registration_logs_in_with_composed_form`, `test_password_change_applies_nfc_to_both_fields`
- `test_spaces_unicode_and_any_composition_accepted_and_used_exactly`, `test_password_is_not_trimmed`, `test_nul_and_lone_surrogates_rejected_with_invalid_characters`
- `test_blocklisted_passwords_rejected_with_actionable_message`, `test_blocklist_does_not_reject_near_misses`, `test_blocklist_uses_the_registering_username_only`
- `test_register_rejects_owner_or_id_fields_as_unknown_field`
- `test_password_change_success_then_only_the_new_password_works`, `test_password_change_wrong_current_is_400_incorrect_and_changes_nothing`, `test_password_change_enforces_new_password_policy`

### 2. Correct password, generic failures, malformed verifier fails closed

`test_11_login.py`:
- `test_correct_password_signs_in`, `test_each_sign_in_gets_a_new_session_id_and_token`
- `test_wrong_password_and_unknown_username_give_identical_401s` (status, headers except Date, body bytes), `test_every_credential_failure_is_the_same_generic_401`
- `test_malformed_verifier_fails_closed_with_the_generic_401` (9 kinds of bad stored verifier, correct password, no 500), `test_malformed_verifier_401_is_byte_identical_to_unknown_username`
- `test_sign_in_rehashes_a_verifier_made_with_older_parameters`, `test_current_parameters_are_not_rehashed_on_sign_in`

### 3. Session creation, cookie flags, rotation, expiry, logout and password-change revocation, restart

`test_12_sessions.py`:
- `test_session_cookie_flags_on_loopback_http`, `test_anonymous_csrf_cookie_flags`, `test_https_mode_uses_host_prefixed_secure_cookies`, `test_session_id_is_never_written_to_the_database_file`
- `test_sign_in_rotates_and_revokes_the_presented_session`, `test_sign_in_with_a_planted_session_cookie_gets_a_fresh_id`, `test_sign_in_deletes_the_anonymous_csrf_context`
- `test_idle_timeout_is_1800_seconds_and_requests_refresh_it`, `test_absolute_lifetime_is_43200_seconds_even_with_activity`, `test_anonymous_csrf_context_expires_after_900_seconds`
- `test_logout_revokes_the_session_server_side`, `test_logout_only_revokes_its_own_session`
- `test_password_change_rotates_current_and_revokes_other_sessions`, `test_password_change_rotation_keeps_the_absolute_lifetime`
- `test_restart_rejects_old_cookies_but_accounts_and_data_survive`, `test_restart_invalidates_the_old_csrf_token`

Also `test_22_restart_and_durability.py::test_after_restart_old_sessions_csrf_tokens_and_cursors_are_dead` and the browser run (step "server restart -> save gets 401").

### 4. Missing, malformed, expired, revoked sessions; no secret disclosure in responses or logs

- `test_12_sessions.py::test_rejected_sessions_all_get_the_identical_401` (10 kinds of bad session × 8 routes), `test_csrf_bootstrap_with_an_invalid_session_cookie_clears_it`, `test_me_returns_exactly_id_and_username`, `test_no_auth_response_discloses_passwords_verifiers_session_ids_or_context_ids`
- `test_20_route_protection.py::test_all_session_failures_give_the_identical_401_body`
- `test_22_restart_and_durability.py::test_no_response_in_a_full_workflow_contains_a_password_verifier`
- Logs: `test_14_throttle_and_logs.py::test_logs_never_contain_passwords_verifiers_session_ids_or_csrf_tokens` (captures every logger at DEBUG through register, sign-in, failures, CSRF and Origin rejections, 429s, a malformed verifier, a rehash and an unexpected exception whose message contains secrets), plus the `logsafety` unit tests `test_redact_removes_credentials`, `test_redacting_filter_cleans_message_and_args`, `test_redacting_filter_drops_exception_text_but_keeps_its_type`, `test_install_attaches_one_filter_to_every_handler`
- `test_09_studio_integration.py::test_server_log_has_no_demo_password_or_cookie_values` and the browser run's last step check a real server's log.

### 5. CSRF and Origin on every state-changing request; safe reads do not mutate

`test_13_csrf_origin.py`:
- `test_unsafe_route_rejects_bad_csrf_or_origin_and_changes_nothing`: 13 routes (register, sign-in, sign-out, password change, and POST/PUT/DELETE on programs, collections and cases) × 12 failure modes (missing, wrong, malformed or other-session token; missing, foreign, `null`, other-port, https or trailing-slash Origin). Each is 403, sets no cookie, and leaves all four tables unchanged; the same request with a good token and Origin then succeeds.
- `test_old_anonymous_token_is_rejected_after_sign_in`, `test_anonymous_token_never_accepted_on_authenticated_routes`, `test_anonymous_token_expires_with_its_context`, `test_csrf_bootstrap_rejects_a_foreign_origin`
- `test_safe_reads_do_not_mutate_anything`, `test_get_never_performs_a_state_change`
- `test_rpc_rejects_foreign_origin_and_allows_missing_origin`, `test_real_rpc_app_origin_rule`

### 6. Every database route, including nested cases, requires authentication

`test_20_route_protection.py`:
- `test_route_without_valid_session_is_401_and_changes_nothing`: 16 routes (all program, collection and case routes, plus logout, me and password change) × 5 cookie states (none, malformed, unknown, revoked, expired); each is 401 with a clearing cookie and no change to any table.
- `test_positive_control_every_route_passes_the_session_check`, `test_401_for_existing_and_unknown_ids_is_identical`, `test_query_and_body_cannot_supply_an_identity`, `test_unknown_route_is_404_before_the_session_check`

### 7. No cross-account access or inference; isolated cursors and snapshots

`test_21_ownership_isolation.py`:
- `test_foreign_record_gives_byte_identical_404_to_unknown_id` (GET/PUT/DELETE program and collection, POST/PUT/DELETE case, with several If-Match values; status, body bytes and headers equal those for an unknown ID), `test_foreign_case_id_under_own_collection_is_identical_to_unknown_case`, `test_owner_still_sees_and_controls_their_records_after_probing`, `test_lists_show_only_own_records`
- `test_cursor_replayed_by_another_account_is_expired_like_an_unknown_cursor`, `test_each_account_pages_through_its_own_snapshot`, `test_snapshot_cap_is_per_account`
- `test_client_cannot_set_the_owner`, `test_owner_in_query_string_is_rejected_and_ignored`, `test_username_is_not_the_owner_key`

### 8. Assign09 behavior per account

- The converted Assign09 suite, `test_01` to `test_08` (263 tests), now runs signed in, with Origin and CSRF on every unsafe request: validation, duplicate names, revisions, stale conflicts, pagination, atomicity and case snapshots.
- Per-account additions: `test_05_names_ids_paging.py` (a second user may reuse a name), `test_06_revisions_and_no_partial_mutation.py::test_capacity_is_counted_per_account`, `test_21_ownership_isolation.py::test_names_are_unique_per_account_only`, `test_capacity_is_per_account`, `test_revisions_and_stale_conflicts_are_independent_per_account`, `test_pagination_snapshots_are_stable_per_account`, `test_collection_snapshot_keeps_cases_as_captured_per_account`
- `test_07_concurrency.py` relies on SQLite `BEGIN IMMEDIATE`: with a plain deferred `BEGIN` all 22 of its tests fail (the losing request gets 500 instead of 409). This was checked once on a throwaway copy, not in the repo.

### 9. Throttling slows guessing and cannot lock an account forever

`test_14_throttle_and_logs.py`:
- `test_login_blocks_after_five_failures_per_account_and_address`, `test_correct_password_while_blocked_still_gets_429`, `test_unknown_usernames_are_throttled_identically`
- `test_block_expires_when_retry_after_has_passed`, `test_block_doubles_per_failure_and_is_capped_at_900_seconds`, `test_rejected_429_requests_are_not_counted_and_do_not_extend_the_block`
- `test_failures_from_one_address_never_block_the_account_from_another`, `test_successful_sign_in_clears_only_the_account_key`, `test_client_address_key_blocks_after_20_failures_and_success_does_not_reset_it`
- `test_register_account_key_blocks_after_five_attempts`, `test_register_address_key_blocks_after_ten_attempts`, `test_password_change_blocks_after_five_wrong_current_passwords`, `test_password_change_account_key_is_per_client_address`
- `test_unauthenticated_attack_never_locks_the_account_permanently` (3 simulated hours of guessing; the owner signs in from another address every 30 minutes and no Retry-After exceeds 900 s)

### 10. Restart, interrupted mutations, atomic case changes, backup/restore, no verifier exposure

- Restart: `test_22_restart_and_durability.py::test_library_survives_restart_exactly`, `test_password_change_survives_restart`, `test_wrong_password_still_fails_after_restart`; `test_05_names_ids_paging.py::test_cursor_expires_on_restart_but_the_listed_records_survive`
- Interruption: `test_23_crash_recovery.py::test_crash_leaves_exactly_prior_or_exactly_new_state` (a child process calls `os._exit` after some case rows are written, just before COMMIT, or just after COMMIT, for case add/update/delete and collection update/delete; after reopening, `integrity_check` is ok, `foreign_key_check` is empty, and every table equals exactly the old state or exactly the new one), `test_sigkill_during_committed_mutation_loop_never_corrupts`, `test_recovered_database_after_crash_serves_identical_records_over_http`
- Storage errors are not success: `test_22_restart_and_durability.py::test_commit_failure_is_500_and_leaves_the_old_state`, `test_register_commit_failure_is_500_and_creates_no_account`
- Atomic case mutations and races: `test_06_revisions_and_no_partial_mutation.py`, `test_22_restart_and_durability.py::test_same_if_match_from_two_browsers_exactly_one_wins`
- Backup, restore, integrity: `test_24_admin_cli.py` (`test_check_fails_nonzero_on_a_damaged_copy`, `test_backup_while_the_app_is_running`, `test_restore_refuses_a_damaged_backup_and_leaves_live_data_untouched`, `test_restore_refuses_a_backup_with_the_wrong_schema_version`, `test_restore_refuses_while_the_server_has_the_database_open`, `test_restore_brings_back_deleted_data`, `test_server_creates_the_live_database_0600_in_a_0700_directory`, and others)
- Verifiers never returned: `test_22_restart_and_durability.py::test_no_response_in_a_full_workflow_contains_a_password_verifier`

### 11. Studio integration with real LAMBDA3

- `test_09_studio_integration.py` starts the real single-process `server.py` with the real Assign07 LAMBDA3 and runs `tests/studio_demo.mjs`, which uses the real `AuthAdapter`, `StorageAdapter`, `Lambda3Adapter` and `testing.js`: `test_demo_registers_and_signs_in_with_a_server_managed_cookie`, `test_demo_saves_a_program_and_reloads_it_in_a_later_session`, `test_demo_collection_has_one_value_case_and_one_lambda3_error_case`, `test_demo_run_through_real_lambda3_reports_per_case_outcomes`, `test_demo_results_keep_the_source_snapshot_when_a_case_is_edited_mid_run`, `test_demo_unsaved_edit_survives_a_401_and_is_saved_after_signing_in_again`, `test_rpc_runs_the_real_lambda3_on_the_same_origin`
- `test_30_e2e_browser.py` runs `tests/e2e_browser.mjs` in headless Chromium. The 24 observed steps of the final run:

  1. GET / while signed out redirects to /signin
  2. register shows the generic 202 message
  3. sign in lands on the studio with the username in the header
  4. session cookie is HttpOnly/SameSite=Strict/Path=/ (secure false on loopback HTTP)
  5. document.cookie, localStorage and sessionStorage are empty
  6. program saved (revision 1)
  7. program run through real /rpc: `value "3" : sint`
  8. after a page reload the saved program reloads with its source
  9. editing marks the program as having unsaved changes
  10. server restart -> save gets 401 -> sign-in dialog opens, edit still in the editor
  11. after signing in again the pending save was retried and committed (revision 2)
  12. after the save the unsaved-changes marker is cleared
  13. another tab saved revision 3 (HTTP 200)
  14. stale save -> 409 conflict box names revision 3, nothing overwritten, my edit kept
  15. choosing "Reload server copy" loads the newer server revision
  16. collection created with a value case and an expected-syntax-error case
  17. collection run summary: "2 passed · 0 failed"
  18. editing a case after the run flags its result as being for the old source snapshot
  19. deleting a case removes it and keeps the other case
  20. collection is still listed after reload
  21. sign out returns to /signin
  22. after sign-out GET /api/v1/programs -> 401
  23. no unexpected page errors (the expected 401s, the deliberate 409 and the missing favicon are filtered out)
  24. server log has no password, verifier, session cookie or CSRF token

## Test-only helpers

These are used only by tests, never by the running application. Modules
`test_09` and later list the tests that use them in a module-level
`TEST_ONLY_HELPERS` list; every module, including the converted `test_01`–
`test_08`, marks each use with a `TEST-ONLY HELPER` comment or a note in its
docstring.

| Helper | Where | Why |
| --- | --- | --- |
| `FakeMonotonic` (injectable clock) | `conftest.py`; used by `test_05`, `test_12`, `test_13`, `test_14`, `test_20` | Advance time for session idle/absolute expiry, CSRF context expiry, throttle blocks, and cursor expiry without waiting |
| `TickClock` | `conftest.py`, installed by every `TestApp` | Deterministic, increasing `created_at`/`updated_at` timestamps |
| Direct SQL `UPDATE` of a verifier | `test_11`, `test_14` | Plant malformed verifiers to prove sign-in fails closed |
| `monkeypatch` | `test_10`, `test_14`, `test_22`, `test_23` | A spy on `Hasher.hash`; a service method that raises; a COMMIT that raises |
| `_ExplodingService` stub | `test_01` | A library service that raises, to check the opaque 500 body |
| `crash_child.py` | `test_23` | A child process that wraps the SQLite connection and calls `os._exit(1)` at a chosen point, or loops until SIGKILLed |
| Small `limits=` | `test_06`, `test_21` | Reach capacity and snapshot caps quickly |
| `FakeRpc` WSGI app | `test_13` | Check the `/rpc` Origin rule without starting LAMBDA3 (the real app is also tested) |
| Cookie-jar `fetch` | `studio_demo.mjs` | Stands in for the browser's cookie handling in Node; the app itself is not mocked |
| `sys.setswitchinterval`, `os.umask(0)` | `test_22`, `test_24` | Make thread races likely; show file modes don't depend on the umask |

## Public deployment checks

<https://lambda.andresl.dev> is served from a **Daytona sandbox**
(`lambda-studio`: Debian 13, Python 3.14.10, 1 vCPU, 1 GiB, region `us`;
auto-stop and auto-pause off, auto-delete off, no TTL) through the named
Cloudflare tunnel `lambda-studio`, with `cloudflared` 2026.11.2 using HTTP/2
(the sandbox blocks UDP, so QUIC cannot connect). The app is commit
`18752af`, supervised by `deploy/keep-running.sh`. It moved from the
student's PC on 2026-12-14; README "Public deployment" has the details.

No credentials appear below: `deploy/public_check.py` creates throwaway
`chk_<hex>` accounts with random passwords and prints only cookie names and
flags, never values.

### Move from the PC to the sandbox (2026-12-14, UTC)

| Time | Step | Result |
| --- | --- | --- |
| just before 07:15:45 | `run-public.sh` on the PC stopped with SIGTERM | app, tunnel and backup loop all exited; no `cloudflared` left on the PC |
| 07:15:45 | `admin backup` on the PC | `studio-20261214T071545Z.sqlite3`: accounts=4, programs=1, collections=0, cases=0; `result: OK` |
| 07:15:45–07:15:59 | Backup copied into the sandbox | SHA-256 identical on both sides |
| 07:15:59 | `admin init`, then `admin restore --yes` in the sandbox | backup validated before the swap; counts 4 / 1 / 0 / 0; `result: OK` |
| 07:16:00 | `admin check` in the sandbox | schema version 1, `result: OK` |
| 07:16:07 | `keep-running.sh` started `run-public.sh` | app up on `127.0.0.1:8000`; tunnel registered 4 connections, `protocol=http2` |
| about 07:19:40 | `admin check` with the app running | journal mode `wal`, `result: OK` |

**One connector only.** `cloudflared tunnel info lambda-studio`, run on the
PC after the move, listed exactly one connector, with origin IP
206.223.225.10 (the sandbox's public address, as `api.ipify.org` reports
from inside it), and `pgrep cloudflared` on the PC found nothing. After
the crash test below it again listed exactly one connector (a new connector
ID, the same origin IP).

### Where each check ran from

The checks below ran on the student's PC. The app now runs in the Daytona
sandbox, so these requests come **from a different network than the host**:
PC → public DNS → Cloudflare edge over HTTPS (certificate verified) →
tunnel → sandbox.

### 1. Full run with cleanup: `python3 deploy/public_check.py https://lambda.andresl.dev --cleanup`

Started 2026-12-14T07:20:00Z. **32 PASS, 0 FAIL, 1 SKIP** (8 is skipped by
design in a plain full run).

```
PASS   1a   TLS handshake, certificate verified                        -               TLSv1.3; cert valid for lambda.andresl.dev; issuer Let's Encrypt; expires Mar 13 16:52:59 2027 GMT
PASS   1b   GET / (redirects followed): HTML                           200             text/html; final URL https://lambda.andresl.dev/ (signed out: the page's script sends the browser to /signin)
PASS   1c   GET /signin: HTML                                          200             text/html; final URL https://lambda.andresl.dev/signin
PASS   1d   GET /presentation (public): HTML                           200             text/html; final URL https://lambda.andresl.dev/presentation
PASS   2    GET /api/v1/health                                         200             body status='ok' version='1.1'
PASS   3a1  A: GET /auth/csrf (anonymous token)                        200             scope='anonymous'
PASS   3a2  Anonymous CSRF cookie attributes                           200             __Host-csrf: Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=900; Expires
PASS   3a3  A: POST /auth/register chk_562132001803                    202             accepted
PASS   3a4  A: POST /auth/login                                        200             user id usr_374eefc614533e81; new session-bound CSRF token received
PASS   3a5  A: session cookie attributes                               200             __Host-session: Secure; HttpOnly; SameSite=Strict; Path=/
PASS   3a6  A: GET /auth/me with the session                           200             signed in as chk_562132001803
PASS   3b1  B: GET /auth/csrf (anonymous token)                        200             scope='anonymous'
PASS   3b3  B: POST /auth/register chk_307a8e22134b                    202             accepted
PASS   3b4  B: POST /auth/login                                        200             user id usr_3310f2a0824a168a; new session-bound CSRF token received
PASS   3b5  B: session cookie attributes                               200             __Host-session: Secure; HttpOnly; SameSite=Strict; Path=/
PASS   3b6  B: GET /auth/me with the session                           200             signed in as chk_307a8e22134b
PASS   4a   A: POST /api/v1/programs (create)                          201             id prg_ab3b332798e40f06 revision 1
PASS   4b   A: GET /api/v1/programs/{id} (read back)                   200             same source and revision 1
PASS   4c   A: ETag is strong and equals the revision                  200             ETag "1"
PASS   4d   A: GET /api/v1/programs (list)                             200             1 program(s), includes prg_ab3b332798e40f06
PASS   5    No cookie: GET /programs and /programs/{id}                401/401         error=authentication_required/authentication_required
PASS   6a   B: GET A's program vs a made-up ID                         404/404         error=record_not_found; bodies byte-identical: True
PASS   6b   B: list does not show A's program                          200             B has 0 program(s)
PASS   6c   B: DELETE A's program -> 404; A still reads it             404/200         error=record_not_found
PASS   7a   A: POST /programs with a wrong CSRF token                  403             error=csrf_failed (expected csrf_failed)
PASS   7b   A: POST /programs with no CSRF token                       403             error=csrf_failed (expected csrf_failed)
PASS   7c   A: POST /programs with a foreign Origin                    403             error=origin_rejected (expected origin_rejected)
PASS   7d   A: POST /programs with no Origin                           403             error=origin_rejected (expected origin_rejected)
PASS   7e   A: list afterwards shows nothing was created               200             1 program(s), unchanged: True
SKIP   8    Persistence across a restart                               -               run with --save-state, restart, then --after-restart
PASS   9    --cleanup: DELETE the test program                         204/404         deleted prg_ab3b332798e40f06
PASS   10a  A: POST /auth/logout, then the old cookie                  204/401         error=authentication_required
PASS   10b  B: POST /auth/logout, then the old cookie                  204/401         error=authentication_required
```

### 2. Persistence across a crash and automatic restart

Phase 1, `--save-state`, started 2026-12-14T07:20:10Z: the same full run
with two new accounts, **30 PASS, 0 FAIL, 1 SKIP** (the SKIP is check 8
recording "phase 1 done"). Account A kept a program and stayed signed in;
the state file (mode 600) was written on the PC, outside the repository.

Crash: at 07:20:19 the app process (`server.py`) in the sandbox was killed
with **SIGKILL**. Observed, from `supervisor.log`, `run-public.log` and
polling `/api/v1/health` over the public URL:

| Time (UTC) | Event |
| --- | --- |
| 07:20:19 | app killed with `kill -KILL` |
| 07:20:21 | `run-public.sh` saw the app exit, stopped the tunnel and backup loop, exited 1; the supervisor logged it |
| 07:20:23–07:20:28 | public URL answered Cloudflare's `530` (no origin) |
| 07:20:26 | supervisor started `run-public.sh` again (5 s backoff) |
| 07:20:27 | app up, tunnel started (a new backup was taken at start) |
| 07:20:30 | public `/api/v1/health` answered `200` again: about **11 s** of downtime |

Phase 2, `--after-restart`, started 2026-12-14T07:20:36Z: **6 PASS, 0 FAIL,
0 SKIP**.

```
PASS   8a   GET /api/v1/health                                         200             body status='ok' version='1.1'
PASS   8b   A's OLD session cookie after the restart                   401             error=authentication_required (sessions end on restart)
PASS   8c   A: sign in again as chk_f58f5ea1524f                       200             new session
PASS   8d   A: program survived the restart                            200             prg_98457a739764fc28 revision 1 (saved 1); same name and source: True
PASS   8e   A: DELETE the test program                                 204/404         deleted prg_98457a739764fc28
PASS   8f   A: POST /auth/logout, then the old cookie                  204/401         error=authentication_required
```

Saved data survived the crash (it is in the SQLite file), and the old
session cookie got `401` because sessions live only in the app's memory, as
documented.

### 3. Backup copied out of the sandbox

The newest automatic backup in the sandbox,
`studio-20261214T072027Z.sqlite3`, was copied to the PC with the command in
README "Backups" (base64 through `daytona-v0 exec`). Its SHA-256 matched on
both sides, and `admin check` on the copy gave `result: OK` (accounts=8,
programs=2: the 4 migrated accounts plus the check script's throwaway
accounts).

### Earlier: the same checks with the app on the PC

Before the move, on 2026-12-14 from 05:55Z, the app ran on the PC
(commit `091a46b`) behind the same tunnel and hostname. The same script
gave: full run **31 PASS, 0 FAIL, 2 SKIP**; `--save-state` **30 PASS, 0
FAIL, 1 SKIP**; a clean stop and start of `run-public.sh`; `--after-restart`
**6 PASS, 0 FAIL**. Those runs started on the host's own network. A
web-fetch service on another network also loaded `/signin` (`200`, the
sign-in form), `/api/v1/health` (`200`, `{"status": "ok", "version":
"1.1"}`) and `/api/v1/programs` without a cookie (`401`).

### Phone check by hand (student)

From a phone on **mobile data** (Wi-Fi off):

1. Open <https://lambda.andresl.dev>; it should show the sign-in page with
   the padlock (valid certificate).
2. Register a new account, sign in, create a program, save it, and reload
   the page: the program is still listed.
3. Sign out.

Result, 2026-12-17, by the student on a phone over mobile data (Wi-Fi off);
the phone model and browser were not noted:

| Step | Result |
| --- | --- |
| 1. https://lambda.andresl.dev shows the sign-in page with a valid certificate | PASS |
| 2. Register, sign in, create and save a program, reload: still listed | PASS |
| 2a. Also ran the closure/fix program from EXPLANATION.md: `16 : sint` | PASS |
| 3. Sign out | PASS |

The account's password is not recorded here.

## What is not covered

- The Assig07 suite was run on 3.14 only (the 3.12 run above exercises
  LAMBDA3 through `/rpc` in `test_09` and the browser run).
- No automated pytest test runs over real HTTPS. `__Host-` cookie names and
  `Secure` are checked on the Flask test client in HTTPS mode. They were
  also checked once over real HTTPS against the public deployment
  ("Public deployment checks" above), but that is a manual script run, not
  part of the suite.
- No load or soak testing, and no test of a real power loss (the crash tests
  kill the process; `synchronous=FULL` is what covers the OS-crash case, and
  that is not tested).
- The throttle's per-visitor keys behind a reverse proxy
  (`STUDIO_CLIENT_IP_HEADER`, trusted only from a loopback peer) are tested
  in `test_16` with the Flask test client. They were not tested with real
  visitors arriving through Cloudflare from different addresses.
