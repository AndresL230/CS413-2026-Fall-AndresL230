"""Assign07 JSON-RPC adapter mounted alongside the Assign09 REST API."""
from __future__ import annotations

import logging
import multiprocessing as mp
import sys
from pathlib import Path
from typing import Any

from flask import Blueprint, Flask, Response, jsonify, request

# Assign07's LAMBDA3 interpreter is a sibling assignment directory.
lambda3_dir = Path(__file__).resolve().parents[3] / "07" / "LAMBDA3"
if not lambda3_dir.is_dir():
    raise ImportError(f"LAMBDA3 implementation not found at {lambda3_dir}")
sys.path.insert(0, str(lambda3_dir))
import lambda3  # noqa: E402

MAX_SOURCE_BYTES = 64 * 1024
INTERPRET_TIMEOUT_SECONDS = 2.0
LOG = logging.getLogger("lambda_rpc")


class RpcFault(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def _run_evaluation(source: str, conn) -> None:
    try:
        expr, typ = lambda3.d0exp_parse_and_typecheck(source)
        val = lambda3.d0exp_evaluate(expr)
        conn.send(("ok", lambda3.format_type(typ), lambda3.d0val_format(val)))
    except lambda3.LambdaSyntaxError as exc:
        conn.send(("syntax", str(exc)))
    except lambda3.TypeCheckError as exc:
        conn.send(("type", str(exc)))
    except BaseException as exc:
        LOG.exception("Unexpected failure while evaluating LAMBDA source")
        conn.send(("internal", type(exc).__name__))
    finally:
        conn.close()


class LambdaService:
    """Adapter around LAMBDA3, with a replaceable backend for callers/tests."""
    def __init__(self, backend=lambda3):
        self.backend = backend

    def _parse(self, source: str):
        try:
            return self.backend.d0exp_parse_and_typecheck(source)
        except self.backend.LambdaSyntaxError as exc:
            raise RpcFault(-32010, "LAMBDA syntax error", str(exc)) from None
        except self.backend.TypeCheckError as exc:
            raise RpcFault(-32011, "LAMBDA type-check error", str(exc)) from None

    def call(self, method: str, params: dict):
        if method == "service.health":
            return {"status": "ok", "version": "1.0"}
        if method not in {"lambda.typecheck", "lambda.interpret", "lambda.compile"}:
            raise RpcFault(-32601, "Method not found")
        source = params.get("source")
        if not isinstance(source, str) or not source.strip():
            raise RpcFault(-32602, "Invalid params", {"parameter": "source", "reason": "must be a nonempty string"})
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise RpcFault(-32602, "Invalid params", {"parameter": "source", "reason": f"maximum size is {MAX_SOURCE_BYTES} UTF-8 bytes"})
        target = None
        if method == "lambda.compile":
            target = params.get("target")
            if target not in ("python", "javascript"):
                raise RpcFault(-32602, "Invalid params", {"parameter": "target", "reason": "must be 'python' or 'javascript'"})
        if method == "lambda.interpret":
            return self.interpret_source(source)
        expr, typ = self._parse(source)
        if method == "lambda.typecheck":
            return {"type": self.backend.format_type(typ)}
        compiler = self.backend.d0exp_compile if target == "python" else self.backend.d0exp_compile_js
        return {"target": target, "code": compiler(expr)}

    def interpret_source(self, source: str):
        parent, child = mp.Pipe(duplex=False)
        proc = mp.Process(target=_run_evaluation, args=(source, child), daemon=True)
        proc.start()
        child.close()
        try:
            if not parent.poll(INTERPRET_TIMEOUT_SECONDS):
                proc.terminate()
                proc.join(timeout=0.5)
                raise RpcFault(-32012, "Execution timed out", {"timeout_seconds": INTERPRET_TIMEOUT_SECONDS})
            result = parent.recv()
        finally:
            parent.close()
            if proc.is_alive():
                proc.join(timeout=0.1)
                if proc.is_alive():
                    proc.terminate()
                    proc.join()
        if result[0] == "syntax":
            raise RpcFault(-32010, "LAMBDA syntax error", result[1])
        if result[0] == "type":
            raise RpcFault(-32011, "LAMBDA type-check error", result[1])
        if result[0] == "internal":
            raise RpcFault(-32603, "Internal error")
        return {"type": result[1], "value": result[2]}


def _is_id(value):
    return value is None or isinstance(value, (str, int, float)) and not isinstance(value, bool)


def _error(request_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def register_rpc_routes(app: Flask, service=None) -> None:
    """Mount the Assign07 `/rpc` endpoint on an existing Flask application."""
    adapter = service or LambdaService()

    def handle(item):
        if not isinstance(item, dict):
            return _error(None, -32600, "Invalid Request")
        raw_id = item.get("id", "__missing")
        has_id = raw_id != "__missing"
        rid = raw_id if has_id and _is_id(raw_id) else None
        if item.get("jsonrpc") != "2.0" or not isinstance(item.get("method"), str) or (has_id and not _is_id(raw_id)):
            return _error(None, -32600, "Invalid Request")
        params = item.get("params", "__missing")
        if not isinstance(params, dict):
            response = _error(rid, -32602, "Invalid params")
        else:
            try:
                response = {"jsonrpc": "2.0", "id": rid, "result": adapter.call(item["method"], params)}
            except RpcFault as fault:
                response = _error(rid, fault.code, fault.message, fault.data)
            except Exception:
                LOG.exception("Unexpected RPC failure")
                response = _error(rid, -32603, "Internal error")
        return None if not has_id else response

    @app.post("/rpc")
    def rpc():
        if request.mimetype != "application/json":
            return jsonify({"error": "Content-Type must be application/json"}), 415
        try:
            payload = request.get_json(force=False, silent=False)
        except Exception:
            return jsonify(_error(None, -32700, "Parse error")), 200
        if isinstance(payload, list):
            if not payload:
                return jsonify(_error(None, -32600, "Invalid Request")), 200
            responses = [response for item in payload if (response := handle(item)) is not None]
            return (jsonify(responses), 200) if responses else (Response(status=204))
        response = handle(payload)
        return (jsonify(response), 200) if response is not None else (Response(status=204))


def create_app(service=None):
    app = Flask(__name__)
    register_rpc_routes(app, service)
    return app
