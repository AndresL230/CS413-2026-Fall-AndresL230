#!/usr/bin/env python3
"""Back up or restore LAMBDA-studio records through the public REST API."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def request_json(base: str, path: str, *, method: str = "GET", body=None, headers=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(f"{base.rstrip('/')}{path}", data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=20) as response:
            payload = response.read()
            return response.status, json.loads(payload) if payload else None, response.headers.get("ETag")
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {error.code} for {path}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach {base}: {error}") from error


def list_all(base: str, resource: str):
    rows = []
    cursor = None
    while True:
        query = {"limit": "100"}
        if cursor:
            query["cursor"] = cursor
        _, payload, _ = request_json(base, f"/api/v1/{resource}?{urlencode(query)}")
        rows.extend(payload["items"])
        cursor = payload["next_cursor"]
        if cursor is None:
            return rows


def backup(base: str, destination: Path, force: bool):
    if destination.exists() and not force:
        raise RuntimeError(f"{destination} already exists; use --force to replace it")
    document = {
        "format": "lambda-studio-backup",
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "programs": list_all(base, "programs"),
        "collections": list_all(base, "collections"),
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent, delete=False) as file:
            temp_name = file.name
            json.dump(document, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        if destination.exists() and not force:
            raise RuntimeError(f"{destination} already exists; use --force to replace it")
        os.replace(temp_name, destination)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
    print(f"Backed up {len(document['programs'])} programs and {len(document['collections'])} collections to {destination}")


def read_backup(source: Path):
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read backup file {source}: {error}") from error
    if (not isinstance(document, dict) or document.get("format") != "lambda-studio-backup"
            or document.get("version") != 1 or not isinstance(document.get("programs"), list)
            or not isinstance(document.get("collections"), list)):
        raise RuntimeError("Unsupported or malformed backup file")
    return document


def restore(base: str, source: Path):
    document = read_backup(source)
    program_count = 0
    case_count = 0
    collection_count = 0
    for row in document["programs"]:
        body = {key: row[key] for key in ("name", "source", "description")}
        request_json(base, "/api/v1/programs", method="POST", body=body)
        program_count += 1
    for row in document["collections"]:
        body = {key: row[key] for key in ("name", "description")}
        _, created, etag = request_json(base, "/api/v1/collections", method="POST", body=body)
        collection = created["collection"]
        collection_count += 1
        for case in row["cases"]:
            case_body = {key: case[key] for key in ("name", "source", "expected", "description")}
            _, updated, etag = request_json(
                base,
                f"/api/v1/collections/{collection['id']}/cases",
                method="POST",
                body=case_body,
                headers={"If-Match": etag},
            )
            collection = updated["collection"]
            case_count += 1
    print(f"Restored {program_count} programs, {collection_count} collections, and {case_count} cases from {source}")
    print("Restored records have new IDs, timestamps, and revision numbers.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5000", help="LAMBDA-studio service base URL")
    commands = parser.add_subparsers(dest="command", required=True)
    backup_parser = commands.add_parser("backup", help="write all programs and collections to a JSON file")
    backup_parser.add_argument("file", type=Path)
    backup_parser.add_argument("--force", action="store_true", help="replace an existing backup file")
    restore_parser = commands.add_parser("restore", help="create records from a JSON backup")
    restore_parser.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "backup":
            backup(args.url, args.file, args.force)
        else:
            restore(args.url, args.file)
    except RuntimeError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
