// Storage adapter: the ONLY studio module that knows the database REST API
// (routes, HTTP methods, ETag/If-Match, cursors, error envelope). UI code
// calls these methods and gets plain records or a StorageError back.
// `fetch` is injectable so the adapter can be tested without a browser.

const BASE = "/api/v1";
const PAGE = 100; // the service's maximum page size

export class StorageError extends Error {
  // kind: "network" | "unavailable" | "conflict" | "not_found" | "duplicate_name" |
  //       "invalid" | "capacity" | "precondition" | "too_large" | "server" | "protocol"
  constructor(kind, message, { status = null, code = null, details = null,
                               currentRevision = null } = {}) {
    super(message);
    this.name = "StorageError";
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.details = details;
    this.currentRevision = currentRevision;
  }

  // True when the database cannot be reached at all (stopped, proxy down).
  get unreachable() {
    return this.kind === "network" || this.kind === "unavailable";
  }
}

const KIND_BY_CODE = {
  revision_conflict: "conflict",
  record_not_found: "not_found",
  duplicate_name: "duplicate_name",
  invalid_request: "invalid",
  capacity_limit: "capacity",
  precondition_required: "precondition",
  payload_too_large: "too_large",
  upstream_unavailable: "unavailable", // added by the studio server's proxy
  internal_error: "server",
};

function friendlyMessage(code, error) {
  const d = error.details || {};
  switch (code) {
    case "invalid_request":
      return d.field ? `${d.field}: ${error.message}` : error.message;
    case "duplicate_name":
      return error.message.replace(/^a /, "A ") + ". Choose another name.";
    case "capacity_limit":
      return `The database is full: ${error.message}.`;
    case "upstream_unavailable":
      return "The database service is not running or cannot be reached.";
    case "internal_error":
      return "The database service had an internal error. Nothing was changed.";
    default:
      return error.message;
  }
}

function checkRecord(data, key) {
  const rec = data && data[key];
  if (!rec || typeof rec.id !== "string" || !Number.isInteger(rec.revision)) {
    throw new StorageError("protocol", `Unexpected response: no ${key} record`);
  }
  return rec;
}

export class StorageAdapter {
  constructor({ fetch = globalThis.fetch?.bind(globalThis), timeoutMs = 10000 } = {}) {
    this.fetch = fetch;
    this.timeoutMs = timeoutMs;
  }

  // One HTTP exchange. Returns { status, data } or throws StorageError.
  async request(method, path, { body, revision, query } = {}) {
    const headers = {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (revision !== undefined) headers["If-Match"] = `"${revision}"`;
    let url = BASE + path;
    if (query) {
      const qs = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null));
      if ([...qs].length) url += `?${qs}`;
    }

    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), this.timeoutMs);
    let response;
    try {
      response = await this.fetch(url, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: abort.signal,
      });
    } catch {
      throw new StorageError("network", abort.signal.aborted
        ? `The database did not answer within ${this.timeoutMs / 1000} s.`
        : "Cannot reach the studio server.");
    } finally {
      clearTimeout(timer);
    }

    if (response.status === 204) return { status: 204, data: null };
    let data = null;
    const isJson = (response.headers.get("Content-Type") || "").includes("application/json");
    if (isJson) {
      try {
        data = await response.json();
      } catch {
        throw new StorageError("protocol", "The database sent invalid JSON.",
                               { status: response.status });
      }
    }

    if (response.ok) {
      if (data === null) {
        throw new StorageError("protocol", "The database sent a non-JSON response.",
                               { status: response.status });
      }
      const etag = response.headers.get("ETag");
      const rec = data.program || data.collection;
      if (rec && etag !== null && etag !== `"${rec.revision}"`) {
        throw new StorageError("protocol", "ETag does not match the record revision.");
      }
      return { status: response.status, data };
    }

    const error = data && data.error;
    if (!error || typeof error.code !== "string") {
      const kind = [502, 503, 504].includes(response.status) ? "unavailable" : "protocol";
      throw new StorageError(kind, `The studio server answered HTTP ${response.status}.`,
                             { status: response.status });
    }
    throw new StorageError(KIND_BY_CODE[error.code] || "server",
                           friendlyMessage(error.code, error), {
      status: response.status,
      code: error.code,
      details: error.details || null,
      currentRevision: error.current_revision ?? null,
    });
  }

  async health() {
    const { data } = await this.request("GET", "/health");
    return data;
  }

  // Follows next_cursor to the end. If a cursor expires part-way (service
  // restarted, or 10 idle minutes), starts again from the first page.
  async listAll(kind) {
    for (let attempt = 0; attempt < 3; attempt++) {
      const items = [];
      let cursor = null;
      try {
        do {
          const { data } = await this.request("GET", `/${kind}`, { query: { limit: PAGE, cursor } });
          if (!Array.isArray(data.items)) throw new StorageError("protocol", "list has no items");
          items.push(...data.items);
          cursor = data.next_cursor;
        } while (cursor);
        return items;
      } catch (err) {
        const expired = err instanceof StorageError && err.kind === "invalid" &&
          err.details?.field === "cursor";
        if (!expired) throw err;
      }
    }
    throw new StorageError("protocol", "The list kept changing; try again.");
  }

  // ---- programs

  listPrograms() { return this.listAll("programs"); }

  async getProgram(id) {
    const { data } = await this.request("GET", `/programs/${encodeURIComponent(id)}`);
    return checkRecord(data, "program");
  }

  async createProgram({ name, source, description = "" }) {
    const { data } = await this.request("POST", "/programs",
                                        { body: { name, source, description } });
    return checkRecord(data, "program");
  }

  async saveProgram(id, revision, { name, source, description = "" }) {
    const { data } = await this.request("PUT", `/programs/${encodeURIComponent(id)}`,
                                        { body: { name, source, description }, revision });
    return checkRecord(data, "program");
  }

  async deleteProgram(id, revision) {
    await this.request("DELETE", `/programs/${encodeURIComponent(id)}`, { revision });
  }

  // ---- collections and their cases

  listCollections() { return this.listAll("collections"); }

  async getCollection(id) {
    const { data } = await this.request("GET", `/collections/${encodeURIComponent(id)}`);
    return checkRecord(data, "collection");
  }

  async createCollection({ name, description = "" }) {
    const { data } = await this.request("POST", "/collections", { body: { name, description } });
    return checkRecord(data, "collection");
  }

  async saveCollection(id, revision, { name, description = "" }) {
    const { data } = await this.request("PUT", `/collections/${encodeURIComponent(id)}`,
                                        { body: { name, description }, revision });
    return checkRecord(data, "collection");
  }

  async deleteCollection(id, revision) {
    await this.request("DELETE", `/collections/${encodeURIComponent(id)}`, { revision });
  }

  async addCase(collectionId, revision, { name, source, expected, description = "" }) {
    const { data } = await this.request(
      "POST", `/collections/${encodeURIComponent(collectionId)}/cases`,
      { body: { name, source, expected, description }, revision });
    return checkRecord(data, "collection");
  }

  async updateCase(collectionId, revision, caseId, { name, source, expected, description = "" }) {
    const { data } = await this.request(
      "PUT",
      `/collections/${encodeURIComponent(collectionId)}/cases/${encodeURIComponent(caseId)}`,
      { body: { name, source, expected, description }, revision });
    return checkRecord(data, "collection");
  }

  async deleteCase(collectionId, revision, caseId) {
    const { data } = await this.request(
      "DELETE",
      `/collections/${encodeURIComponent(collectionId)}/cases/${encodeURIComponent(caseId)}`,
      { revision });
    return checkRecord(data, "collection");
  }
}
