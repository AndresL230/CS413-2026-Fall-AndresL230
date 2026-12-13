# Assign09 · LAMBDA-studio In-Memory Library

This submission integrates the Assign07 LAMBDA3 JSON-RPC service with the
Assign09 Flask REST service and browser studio. The library stores named
programs and ordered test collections in process memory. Saved data survives
browser reloads and is cleared when the service process stops. The Assign07
`/rpc` API provides type checking, interpretation, and compilation.

## Requirements and setup

- Python 3.12 or newer
- Flask 3.x (declared in `requirements.txt`)
- pytest 7.x or newer to run the tests
- The Assign07 `LAMBDA3` implementation in the sibling `07/LAMBDA3` directory

From this directory:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt pytest
```

The running backend keeps data in memory; use the backup and restore commands
below to save it to or load it from a local JSON file. It has no database
dependency. All configured limits are in `dbservice/validation.py`: 100,000
source characters, 2,000
description characters, 200 name characters, page size 1–100 (default 50),
500 cases per collection, and 10,000 total programs, collections, and cases.
JSON request bodies are limited to 1,000,000 bytes.

## Start and use

Start the integrated service from this directory:

```sh
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). Both the Assign09 API
(`/api/v1`) and Assign07 JSON-RPC API (`/rpc`) are served by this process. The studio supports
program create/list/open/edit/save/delete, stale-revision reload, collection
create/reload, case add/edit/delete, and per-case test execution. Configure the
LAMBDA3 JSON-RPC endpoint in the studio (default
`/rpc`). Successful test execution uses Assign07's real `lambda.interpret`
endpoint from the same origin.

Example create/list/get/update/delete flow:

```sh
curl -i -H 'Content-Type: application/json' \
  -d '{"name":"sum","source":"20 + 22"}' \
  http://127.0.0.1:5000/api/v1/programs
curl 'http://127.0.0.1:5000/api/v1/programs?limit=50'
curl -i http://127.0.0.1:5000/api/v1/programs/PROGRAM_ID
curl -i -X PUT -H 'Content-Type: application/json' -H 'If-Match: "1"' \
  -d '{"name":"sum","source":"21 + 21"}' \
  http://127.0.0.1:5000/api/v1/programs/PROGRAM_ID
curl -i -X DELETE -H 'If-Match: "2"' \
  http://127.0.0.1:5000/api/v1/programs/PROGRAM_ID
```

Run a live end-to-end demonstration against the integrated service:

```sh
python tools/integration_demo.py \
  --database http://127.0.0.1:5000 \
  --lambda3 http://127.0.0.1:5000/rpc
```

It saves and reloads a program, creates a collection containing an expected
value and syntax-error case, runs both against LAMBDA3, reports case IDs and
snapshot sources, and removes its temporary records.

## Back up and restore

With the service running, export all programs and collections (including
ordered test cases) to a JSON file before stopping it:

```sh
python tools/backup_restore.py backup /path/to/lambda-studio-backup.json
```

Restore that file into a running service:

```sh
python tools/backup_restore.py restore /path/to/lambda-studio-backup.json
```

The default service URL is `http://127.0.0.1:5000`; pass `--url` before the
command to use another server. Restore creates records and does not replace or
delete existing data, so restore into an empty service to avoid duplicate-name
conflicts. Restored records receive new IDs, timestamps, and revisions. Use
`--force` after `backup` to replace an existing backup file.

## API and tests

See [API.md](API.md) and [openapi.yaml](openapi.yaml) for the full contract.
The default service URL is `http://127.0.0.1:5000`. Run the HTTP-level suite:

```sh
python -m pytest -q
```

The tests use Flask's in-process HTTP test client and deterministic records
created through public endpoints. Test-to-requirement mapping and results are
in [TESTING.md](TESTING.md).

## Architecture

```text
Browser studio
   ├── StorageAdapter ──HTTP/JSON──> Flask REST routes
   │                                  │
   │                                  v
   │                         request validation
   │                                  │
   │                                  v
   │                       DatabaseService rules
   │                                  │
   │                                  v
   │                         Store interface
   │                                  │
   │                                  v
   │                       InMemoryStore (RLock)
   │
   └── Lambda3Client ──JSON-RPC──> Assign07 `/rpc` routes ──> LAMBDA3
```

The store is replaceable behind repository operations. Snapshot cursors retain
record representations for the cursor chain until service shutdown. The REST
storage routes never execute source. The browser studio uses the integrated
Assign07 JSON-RPC endpoint through `Lambda3Client` when a user runs a collection.
