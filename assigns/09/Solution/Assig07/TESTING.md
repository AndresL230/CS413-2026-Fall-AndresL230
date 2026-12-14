# Test record

Run from this directory: `python -m unittest -v`.

| Required behavior | Test |
| --- | --- |
| Health result and ID | `test_health_and_ids` |
| LAMBDA type-check and unbound-variable rejection | `test_typecheck_and_unbound_variable` |
| Arithmetic, factorial, tuple, list interpretation | `test_interpret_values` |
| Function formatting and Python/JavaScript compilers | `test_function_format_and_compilers` |
| Syntax/type distinction, malformed JSON, params, source limit, transport media type | `test_rpc_errors_validation_and_media_type` |
| Batch IDs, invalid members, notifications, empty batch | `test_batches_and_notifications` |
| Unexpected backend failure is private and preserves ID | `test_unexpected_failure_is_sanitized` |

Architecture:

```text
HTTP POST /rpc (Flask)
        |
JSON-RPC envelope validation, dispatch, and serialization
        |
LambdaService (parameter validation and LAMBDA3 adapter)
        |
LAMBDA3/lambda3.py (parse/typecheck, evaluate, format, compile)
```

Observed result: `python3 -m unittest -v` could not import the test module
because Flask is not installed in the current environment
(`ModuleNotFoundError: No module named 'flask'`). Install the declared
dependency with `python3 -m pip install -r requirements.txt`, then rerun the
command above. The assignment-level black-box suite also needs a running
service.
