// LAMBDA3 adapter: the only studio module that speaks JSON-RPC to the
// Assign07 service (through the studio server's /rpc proxy).
//
// interpret() never throws. It always resolves to one outcome object:
//   { status: "value", type, value }
//   { status: "syntax_error", message, line, column }
//   { status: "type_error", message }
//   { status: "runtime_error", kind, message }
//   { status: "timeout", where: "server" | "client", seconds }
//   { status: "rejected", message }      LAMBDA3 refused the request (e.g. nesting too deep)
//   { status: "environment", message }   network, proxy, HTTP, protocol, or internal error
//   { status: "cancelled" }              the caller aborted
// The codes come from Assign07 RPC.md §5.

const SYNTAX = -32010;
const TYPE = -32011;
const TIMEOUT = -32012;
const RUNTIME = -32013;
const INVALID_PARAMS = -32602;
const INTERNAL = -32603;

export class Lambda3Adapter {
  constructor({ fetch = globalThis.fetch?.bind(globalThis), url = "/rpc",
                timeoutMs = 15000 } = {}) {
    this.fetch = fetch;
    this.url = url;
    this.timeoutMs = timeoutMs; // LAMBDA3's own deadline is 5 s; this covers start-up too
    this.nextId = 0;
  }

  async call(method, params, signal) {
    const id = ++this.nextId;
    const local = new AbortController();
    const timer = setTimeout(() => local.abort("timeout"), this.timeoutMs);
    const onAbort = () => local.abort("cancelled");
    signal?.addEventListener("abort", onAbort);
    try {
      let response;
      try {
        response = await this.fetch(this.url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
          signal: local.signal,
        });
      } catch {
        if (local.signal.aborted && local.signal.reason === "cancelled") {
          return { failure: { status: "cancelled" } };
        }
        if (local.signal.aborted) {
          return { failure: { status: "timeout", where: "client", seconds: this.timeoutMs / 1000 } };
        }
        return { failure: { status: "environment", message: "Cannot reach the studio server." } };
      }
      let body = null;
      try {
        body = await response.json();
      } catch {
        // handled below
      }
      if (!response.ok) {
        const message = response.status === 502
          ? "The LAMBDA3 service is not running or cannot be reached."
          : `LAMBDA3 answered HTTP ${response.status}.`;
        return { failure: { status: "environment", message } };
      }
      if (!body || body.jsonrpc !== "2.0" || body.id !== id || (!("result" in body) && !body.error)) {
        return { failure: { status: "environment", message: "LAMBDA3 sent a malformed response." } };
      }
      return body.error ? { error: body.error } : { result: body.result };
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    }
  }

  async health() {
    const r = await this.call("service.health", {});
    return Boolean(r.result && r.result.status === "ok");
  }

  async interpret(source, { signal } = {}) {
    const r = await this.call("lambda.interpret", { source }, signal);
    if (r.failure) return r.failure;
    if (r.result) {
      const { type, value } = r.result;
      if (typeof value !== "string") {
        return { status: "environment", message: "LAMBDA3 result has no value." };
      }
      return { status: "value", type: String(type), value };
    }
    const { code, message = "", data = {} } = r.error;
    switch (code) {
      case SYNTAX:
        return { status: "syntax_error", message: message.replace(/^LAMBDA syntax error: /, ""),
                 line: data?.line ?? null, column: data?.column ?? null };
      case TYPE:
        return { status: "type_error", message: data?.detail ?? message };
      case TIMEOUT:
        return { status: "timeout", where: "server", seconds: data?.seconds ?? 5 };
      case RUNTIME:
        return { status: "runtime_error", kind: data?.kind ?? "unknown",
                 message: data?.detail ?? message };
      case INVALID_PARAMS:
        return { status: "rejected", message: data?.reason ?? message };
      case INTERNAL:
        return { status: "environment", message: "LAMBDA3 internal error." };
      default:
        return { status: "environment", message: `LAMBDA3 error ${code}: ${message}` };
    }
  }
}
