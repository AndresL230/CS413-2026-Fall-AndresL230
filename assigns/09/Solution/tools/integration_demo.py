#!/usr/bin/env python3
"""Live studio workflow: save/reload through REST and execute through Assign07."""

from __future__ import annotations

import argparse
import json
import secrets
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def call_json(url: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=15) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None, response.headers.get("ETag")
    except HTTPError as error:
        raw = error.read()
        detail = raw.decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {error.code} from {url}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach {url}: {error}") from error


def rpc(lambda_url: str, source: str, request_id: str):
    status, body, _ = call_json(
        lambda_url,
        method="POST",
        body={"jsonrpc": "2.0", "method": "lambda.interpret", "params": {"source": source}, "id": request_id},
    )
    if status != 200:
        raise RuntimeError(f"LAMBDA3 returned HTTP {status}.")
    return body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="http://127.0.0.1:5000", help="Assign09 REST service base URL")
    parser.add_argument("--lambda3", default="http://127.0.0.1:5000/rpc", help="Assign07 JSON-RPC URL (integrated by default)")
    args = parser.parse_args()
    db = args.database.rstrip("/")
    suffix = secrets.token_hex(4)
    program_id = None
    collection_id = None
    passed = True
    try:
        status, created, program_etag = call_json(
            f"{db}/api/v1/programs", method="POST",
            body={"name": f"integration-{suffix}", "source": "20 + 22", "description": "Live integration demo"},
        )
        assert status == 201
        program = created["program"]
        program_id = program["id"]
        _, reloaded, read_etag = call_json(f"{db}/api/v1/programs/{program_id}")
        assert reloaded["program"] == program and read_etag == program_etag
        print(f"Saved and reloaded program {program['name']} at revision {program['revision']}.")

        _, made, collection_etag = call_json(
            f"{db}/api/v1/collections", method="POST", body={"name": f"integration-checks-{suffix}"}
        )
        collection = made["collection"]
        collection_id = collection["id"]
        cases = [
            {"name": "arithmetic value", "source": "20 + 22", "expected": {"kind": "value", "value": "42"}},
            {"name": "syntax category", "source": "if then", "expected": {"kind": "error", "category": "syntax"}},
        ]
        for case in cases:
            _, added, collection_etag = call_json(
                f"{db}/api/v1/collections/{collection_id}/cases",
                method="POST", body=case, headers={"If-Match": collection_etag},
            )
            collection = added["collection"]
        _, loaded, _ = call_json(f"{db}/api/v1/collections/{collection_id}")
        outcomes = []
        for case in loaded["collection"]["cases"]:
            result = rpc(args.lambda3, case["source"], case["id"])
            if case["expected"]["kind"] == "value":
                ok = "result" in result and result["result"].get("value") == case["expected"]["value"]
                detail = result.get("result", {}).get("value", result.get("error", {}).get("message", "RPC failure"))
            else:
                target = -32010 if case["expected"]["category"] == "syntax" else -32011
                ok = result.get("error", {}).get("code") == target
                detail = result.get("error", {}).get("message", "Unexpected successful result")
            outcomes.append(ok)
            print(f"{'PASS' if ok else 'FAIL'} {case['name']} · case {case['id']} · {detail}")
        passed = all(outcomes)
    except (AssertionError, RuntimeError, KeyError) as error:
        print(f"Integration demo failed: {error}")
        passed = False
    finally:
        if collection_id:
            try:
                _, current, etag = call_json(f"{db}/api/v1/collections/{collection_id}")
                call_json(f"{db}/api/v1/collections/{collection_id}", method="DELETE", headers={"If-Match": etag})
            except Exception as error:
                print(f"Cleanup note for collection: {error}")
        if program_id:
            try:
                _, _, etag = call_json(f"{db}/api/v1/programs/{program_id}")
                call_json(f"{db}/api/v1/programs/{program_id}", method="DELETE", headers={"If-Match": etag})
            except Exception as error:
                print(f"Cleanup note for program: {error}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
