// Shared HTTP plumbing for the two adapters that talk to /api/v1: the auth
// adapter (auth.js) and the storage adapter (storage.js). It knows the error
// envelope (API.md §16) and turns every failure into a StorageError with a
// short, non-internal message. UI code gets StorageError objects from the
// adapters and reads `kind` and `message`; it never calls exchange() itself.

export const API_BASE = "/api/v1";

export class StorageError extends Error {
  // kind: "network" | "unavailable" | "conflict" | "not_found" | "duplicate_name" |
  //       "invalid" | "capacity" | "precondition" | "too_large" | "server" | "protocol" |
  //       "auth" (signed out / session ended) | "credentials" (wrong username or password) |
  //       "forbidden" (Origin or CSRF check failed) | "rate_limited" (429)
  constructor(kind, message, { status = null, code = null, details = null,
                               currentRevision = null, retryAfter = null,
                               serverMessage = null } = {}) {
    super(message);
    this.name = "StorageError";
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.details = details;
    this.currentRevision = currentRevision;
    this.retryAfter = retryAfter;       // seconds, for kind "rate_limited"
    this.serverMessage = serverMessage; // error.message as sent by the server
  }

  // True when the server cannot be reached at all (stopped, network down).
  get unreachable() {
    return this.kind === "network" || this.kind === "unavailable";
  }
}

export const KIND_BY_CODE = {
  revision_conflict: "conflict",
  record_not_found: "not_found",
  duplicate_name: "duplicate_name",
  invalid_request: "invalid",
  capacity_limit: "capacity",
  precondition_required: "precondition",
  payload_too_large: "too_large",
  upstream_unavailable: "unavailable",
  internal_error: "server",
  authentication_required: "auth",
  invalid_credentials: "credentials",
  origin_rejected: "forbidden",
  csrf_failed: "forbidden",
  rate_limited: "rate_limited",
};

// "30 seconds", "1 second", "240 seconds (about 4 minutes)".
export function describeWait(seconds) {
  const n = Math.max(1, Math.ceil(seconds));
  const base = `${n} second${n === 1 ? "" : "s"}`;
  return n >= 120 ? `${base} (about ${Math.round(n / 60)} minutes)` : base;
}

export function friendlyMessage(code, error, { retryAfter = null } = {}) {
  const d = error.details || {};
  switch (code) {
    case "invalid_request":
      return d.field ? `${d.field}: ${error.message}` : error.message;
    case "duplicate_name":
      return error.message.replace(/^a /, "A ") + ". Choose another name.";
    case "capacity_limit":
      return `Your library is full: ${error.message}.`;
    case "revision_conflict":
      return "Someone saved a newer version of this record (another tab or browser signed " +
        `in to your account)${error.current_revision ? `: it is now at revision ${error.current_revision}` : ""}. ` +
        "Nothing was overwritten.";
    case "upstream_unavailable":
      return "The studio server is not running or cannot be reached.";
    case "internal_error":
      return "The server had an internal error. Nothing was changed.";
    case "authentication_required":
      return "You are signed out (your session expired or was ended). Sign in again to " +
        "continue. Unsaved edits are still in this page.";
    case "invalid_credentials":
      return "Username or password is incorrect.";
    case "origin_rejected":
      return "The server refused this request because this page was not opened from the " +
        "studio's own address. Open the studio from its usual address and try again.";
    case "csrf_failed":
      return "This page's security token is out of date and could not be renewed. Copy " +
        "any unsaved work, then reload the page and try again.";
    case "rate_limited":
      return retryAfter
        ? `Too many attempts. Try again in ${describeWait(retryAfter)}.`
        : "Too many attempts. Wait a little and try again.";
    default:
      return error.message;
  }
}

export function isUnsafe(method) {
  return !["GET", "HEAD", "OPTIONS"].includes(method.toUpperCase());
}

function parseRetryAfter(response, details) {
  const header = response.headers.get("Retry-After");
  if (header && /^\d+$/.test(header.trim())) return Number(header.trim());
  const fromBody = details && details.retry_after;
  return Number.isInteger(fromBody) && fromBody >= 0 ? fromBody : null;
}

// One HTTP exchange with the same-origin API. Every request carries
// `credentials: "same-origin"`, so the browser sends the HttpOnly session and
// CSRF-context cookies itself; no JavaScript ever reads them. The browser
// also adds the Origin header on its own.
//
// Returns { status, data, headers } for a 2xx response (data is null for 204
// or a non-JSON body) and throws StorageError for everything else.
export async function exchange(fetchFn, method, url, { headers = {}, body, timeoutMs = 10000 } = {}) {
  const sendHeaders = { ...headers };
  if (body !== undefined) sendHeaders["Content-Type"] = "application/json";

  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  let response;
  try {
    response = await fetchFn(url, {
      method,
      headers: sendHeaders,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      signal: abort.signal,
    });
  } catch {
    throw new StorageError("network", abort.signal.aborted
      ? `The server did not answer within ${timeoutMs / 1000} s.`
      : "Cannot reach the studio server.");
  } finally {
    clearTimeout(timer);
  }

  if (response.status === 204) return { status: 204, data: null, headers: response.headers };
  let data = null;
  const isJson = (response.headers.get("Content-Type") || "").includes("application/json");
  if (isJson) {
    try {
      data = await response.json();
    } catch {
      throw new StorageError("protocol", "The server sent invalid JSON.",
                             { status: response.status });
    }
  }

  if (response.ok) return { status: response.status, data, headers: response.headers };

  const error = data && data.error;
  if (!error || typeof error.code !== "string") {
    const kind = [502, 503, 504].includes(response.status) ? "unavailable" : "protocol";
    throw new StorageError(kind, `The studio server answered HTTP ${response.status}.`,
                           { status: response.status });
  }
  const retryAfter = error.code === "rate_limited" ? parseRetryAfter(response, error.details) : null;
  throw new StorageError(KIND_BY_CODE[error.code] || "server",
                         friendlyMessage(error.code, error, { retryAfter }), {
    status: response.status,
    code: error.code,
    details: error.details || null,
    currentRevision: error.current_revision ?? null,
    retryAfter,
    serverMessage: typeof error.message === "string" ? error.message : null,
  });
}
