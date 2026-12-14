import unittest

from server import MAX_SOURCE_BYTES, create_app


class RpcHttpTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()

    def post(self, data):
        return self.client.post("/rpc", data=data, content_type="application/json")

    def call(self, method, params, rid=1):
        return self.client.post("/rpc", json={"jsonrpc": "2.0", "method": method, "params": params, "id": rid})

    def test_health_and_ids(self):
        response = self.call("service.health", {}, "health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["id"], "health")
        self.assertEqual(response.json["result"], {"status": "ok", "version": "1.0"})

    def test_typecheck_and_unbound_variable(self):
        self.assertEqual(self.call("lambda.typecheck", {"source": "1 + 2"}).json["result"], {"type": "sint"})
        error = self.call("lambda.typecheck", {"source": "missing"}).json["error"]
        self.assertEqual(error["code"], -32011)
        self.assertNotIn("Traceback", str(error))

    def test_interpret_values(self):
        cases = [
            ("20 + 22", {"type": "sint", "value": "42"}),
            ("let fact : sint -> sint = fix fact(n: sint): sint => if n <= 1 then 1 else n * fact(n - 1) in fact(6) end", {"type": "sint", "value": "720"}),
            ("(1, true)", {"type": "(sint, bool)", "value": "(1, true)"}),
            ("list_cons(1, list_cons(2, list_nil()))", {"type": "List[sint]", "value": "[1, 2]"}),
        ]
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(self.call("lambda.interpret", {"source": source}).json["result"], expected)

    def test_function_format_and_compilers(self):
        value = self.call("lambda.interpret", {"source": "let f : sint -> sint = lam (x: sint) => x in f end"}).json["result"]
        self.assertEqual(value["value"], "<lam>")
        self.assertNotIn("environment", value["value"].lower())
        for target in ("python", "javascript"):
            result = self.call("lambda.compile", {"source": "1 + 2", "target": target}).json["result"]
            self.assertEqual(result["target"], target)
            self.assertTrue(result["code"].strip())

    def test_rpc_errors_validation_and_media_type(self):
        self.assertEqual(self.post(b'{"jsonrpc":').json["error"]["code"], -32700)
        self.assertEqual(self.client.post("/rpc", data="{}", content_type="text/plain").status_code, 415)
        self.assertEqual(self.call("unknown", {}).json["error"]["code"], -32601)
        self.assertEqual(self.call("service.health", []).json["error"]["code"], -32602)
        self.assertEqual(self.call("lambda.interpret", {}).json["error"]["code"], -32602)
        self.assertEqual(self.call("lambda.interpret", {"source": "  "}).json["error"]["code"], -32602)
        self.assertEqual(self.call("lambda.interpret", {"source": "if then"}).json["error"]["code"], -32010)
        self.assertEqual(self.call("lambda.typecheck", {"source": "1 + true"}).json["error"]["code"], -32011)
        self.assertEqual(self.call("lambda.typecheck", {"source": "x" * (MAX_SOURCE_BYTES + 1)}).json["error"]["code"], -32602)

    def test_batches_and_notifications(self):
        batch = [
            {"jsonrpc": "2.0", "method": "service.health", "params": {}, "id": "a"},
            {"jsonrpc": "2.0", "method": "service.health", "params": {}},
            "bad",
        ]
        response = self.client.post("/rpc", json=batch)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json), 2)
        self.assertEqual({r["id"] for r in response.json}, {"a", None})
        self.assertEqual(self.client.post("/rpc", json=[]).json["error"]["code"], -32600)
        only_notify = self.client.post("/rpc", json=[{"jsonrpc": "2.0", "method": "service.health", "params": {}}])
        self.assertEqual((only_notify.status_code, only_notify.data), (204, b""))
        notify = self.client.post("/rpc", json={"jsonrpc": "2.0", "method": "service.health", "params": {}})
        self.assertEqual((notify.status_code, notify.data), (204, b""))

    def test_unexpected_failure_is_sanitized(self):
        class Broken:
            def call(self, method, params):
                raise RuntimeError("secret path /private/server.py")
        response = create_app(Broken()).test_client().post("/rpc", json={"jsonrpc": "2.0", "method": "service.health", "params": {}, "id": 9})
        self.assertEqual(response.json["error"]["code"], -32603)
        self.assertEqual(response.json["id"], 9)
        self.assertNotIn("private", response.get_data(as_text=True))
        self.assertNotIn("Traceback", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
