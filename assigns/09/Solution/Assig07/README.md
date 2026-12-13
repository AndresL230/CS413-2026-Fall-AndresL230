# Assign07 LAMBDA3 JSON-RPC service

Python 3.12+ and Flask 3.x. The service wraps the provided `../LAMBDA3/lambda3.py` implementation.

From the assignment directory:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r Solution/requirements.txt
python Solution/server.py
```

The endpoint is `http://127.0.0.1:8000/rpc`. Run the HTTP-level suite from the
solution directory with `python -m unittest -v`, or the provided black-box
contract tests from the assignment directory using `python3 -m unittest
discover -s TEST -v` while the server is running.

Health:

```sh
curl -sS -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","method":"service.health","params":{},"id":1}' http://127.0.0.1:8000/rpc
```

Successful factorial interpretation:

```sh
curl -sS -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","method":"lambda.interpret","params":{"source":"let fact : sint -> sint = fix fact(n: sint): sint => if n <= 1 then 1 else n * fact(n - 1) in fact(6) end"},"id":"fact"}' http://127.0.0.1:8000/rpc
```

Unbound-variable type error:

```sh
curl -sS -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","method":"lambda.typecheck","params":{"source":"unbound"},"id":"bad"}' http://127.0.0.1:8000/rpc
```

Compile to JavaScript:

```sh
curl -sS -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","method":"lambda.compile","params":{"source":"1 + 2","target":"javascript"},"id":3}' http://127.0.0.1:8000/rpc
```

Compilation only returns generated source text. The service never runs that
source. See [RPC.md](RPC.md) for complete envelopes, error codes, limits, and
batch behavior.
