// Storage adapter: the ONLY studio module that knows the library REST API
// (routes, HTTP methods, ETag/If-Match, cursors). UI code calls these methods
// and gets plain records or a StorageError back. The error envelope and the
// friendly messages live in http.js, which it shares with the auth adapter.
//
// Authentication: when constructed with `auth` (an AuthAdapter), every unsafe
// request carries `X-CSRF-Token: auth.csrfToken()`, and two failures are
// handled here, each retried at most once, with the same body and If-Match:
//   401 authentication_required -> await auth.requireSignIn(), then retry.
//       The studio implements requireSignIn() as a modal sign-in dialog, so
//       nothing navigates and unsaved editor state stays in the page.
//   403 csrf_failed -> await auth.refreshCsrf(), then retry.
// Both rejections happen before the server touches any data (API.md §2.1),
// so retrying a POST cannot create a record twice.
// Without `auth` (e.g. a bare Node script) no CSRF header is sent and a 401
// is just thrown.
//
// `fetch` is injectable so the adapter can be tested without a browser.

import { API_BASE, StorageError, exchange, isUnsafe } from "./http.js";

export { StorageError };

const PAGE = 100; // the service's maximum page size

function checkRecord(data, key) {
  const rec = data && data[key];
  if (!rec || typeof rec.id !== "string" || !Number.isInteger(rec.revision)) {
    throw new StorageError("protocol", `Unexpected response: no ${key} record`);
  }
  return rec;
}

export class StorageAdapter {
  constructor({ fetch = globalThis.fetch?.bind(globalThis), timeoutMs = 10000, auth = null } = {}) {
    this.fetch = fetch;
    this.timeoutMs = timeoutMs;
    this.auth = auth;
  }

  // One attempt. Returns { status, data } or throws StorageError.
  async send(method, path, { body, revision, query } = {}) {
    const headers = {};
    if (revision !== undefined) headers["If-Match"] = `"${revision}"`;
    if (this.auth && isUnsafe(method)) {
      const token = this.auth.csrfToken();
      if (token) headers["X-CSRF-Token"] = token;
    }
    let url = API_BASE + path;
    if (query) {
      const qs = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null));
      if ([...qs].length) url += `?${qs}`;
    }

    const response = await exchange(this.fetch, method, url,
                                    { headers, body, timeoutMs: this.timeoutMs });
    if (response.status === 204) return { status: 204, data: null };
    const { data } = response;
    if (data === null) {
      throw new StorageError("protocol", "The server sent a non-JSON response.",
                             { status: response.status });
    }
    // A proxy that compresses the body may weaken the ETag to W/"<revision>"
    // (the server asks it not to with Cache-Control: no-transform); the
    // revision inside is still the record's, so accept both forms.
    const etag = response.headers.get("ETag")?.replace(/^W\//, "") ?? null;
    const rec = data.program || data.collection;
    if (rec && etag !== null && etag !== `"${rec.revision}"`) {
      throw new StorageError("protocol", "ETag does not match the record revision.");
    }
    return { status: response.status, data };
  }

  // One logical request: send(), plus the sign-in and CSRF recoveries above.
  async request(method, path, options = {}) {
    let signInRetried = false;
    let csrfRetried = false;
    for (;;) {
      const generation = this.auth?.generation;
      const tokenSent = this.auth?.csrfToken();
      try {
        return await this.send(method, path, options);
      } catch (err) {
        if (!this.auth || !(err instanceof StorageError)) throw err;
        if (err.code === "authentication_required" && !signInRetried) {
          signInRetried = true;
          // Throws an "auth" StorageError if the user cancels the dialog.
          await this.auth.requireSignIn({ since: generation });
          continue;
        }
        if (err.code === "csrf_failed" && !csrfRetried) {
          csrfRetried = true;
          await this.auth.refreshCsrf({ ifStill: tokenSent });
          continue;
        }
        throw err;
      }
    }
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
