// Auth adapter: the ONLY studio module that talks to /api/v1/auth/*. It owns
// the authentication status (who is signed in) and the CSRF token.
//
// - The session cookie is HttpOnly. This module never sees, builds, or stores
//   it; the browser sends it because every request uses
//   `credentials: "same-origin"` (see http.js exchange()).
// - The CSRF token is read only from the JSON bodies of GET /auth/csrf,
//   POST /auth/login, and PUT /auth/password (API.md §7.2) and kept only in
//   this object's memory: never in localStorage, sessionStorage, a cookie,
//   the URL, or the DOM. A reload empties it and bootstrap() fetches it again.
// - requireSignIn() is how the storage adapter recovers from a 401: the page
//   registers a handler (the studio's modal sign-in dialog) with
//   setSignInHandler(). See requireSignIn() below.
//
// `fetch` is injectable so the adapter can be tested without a browser.

import { API_BASE, StorageError, exchange, isUnsafe } from "./http.js";

export { StorageError };

const SIGNED_OUT_MESSAGE = "You are signed out, so this was not saved or loaded. Your unsaved " +
  "edits are still in this page. Use “Sign in again” at the top to continue.";

function checkUser(user) {
  if (!user || typeof user.id !== "string" || typeof user.username !== "string") {
    throw new StorageError("protocol", "Unexpected response: no user.");
  }
  return { id: user.id, username: user.username };
}

function checkToken(data) {
  if (!data || typeof data.csrf_token !== "string" || !data.csrf_token) {
    throw new StorageError("protocol", "Unexpected response: no security token.");
  }
  return data.csrf_token;
}

export class AuthAdapter {
  constructor({ fetch = globalThis.fetch?.bind(globalThis), timeoutMs = 10000 } = {}) {
    this.fetch = fetch;
    this.timeoutMs = timeoutMs;

    this.user = null;      // { id, username } while signed in, else null
    this.pageUser = null;  // the account this page's work belongs to; kept when a session ends
    this.token = null;     // CSRF token (memory only)
    this.scope = null;     // "anonymous" | "session" | null: what the token belongs to
    // Bumped on every new session (sign-in, password change). The storage
    // adapter compares it to tell "my request was sent before you signed in
    // again" from "the new session is gone too".
    this.generation = 0;

    this.listeners = new Set();
    this.signInHandler = null;
    this.pendingSignIn = null;
    this.pendingCsrf = null;
  }

  // ------------------------------------------------------------ state

  currentUser() { return this.user; }
  csrfToken() { return this.token; }

  // fn({ user, reason }) with reason one of "bootstrap", "signed_in",
  // "expired", "signed_out", "password_changed". Returns an unsubscribe function.
  onChange(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  emit(reason) {
    for (const fn of [...this.listeners]) {
      try {
        fn({ user: this.user, reason });
      } catch (err) {
        console.error("auth listener failed", err);
      }
    }
  }

  // handler({ username, reauthenticate }) -> Promise<boolean>.
  // It must resolve true only after `await reauthenticate(password)` has
  // succeeded, and false if the user gives up.
  setSignInHandler(handler) {
    this.signInHandler = handler;
  }

  // A login or password-change response: new session, new token.
  acceptSession(data, reason) {
    const user = checkUser(data && data.user);
    this.token = checkToken(data);
    this.scope = "session";
    this.user = user;
    this.pageUser = user;
    this.generation += 1;
    this.emit(reason);
    return user;
  }

  markSignedOut(reason) {
    const wasSignedIn = this.user !== null;
    this.user = null;
    if (wasSignedIn) this.emit(reason);
  }

  // ------------------------------------------------------------ HTTP

  call(method, path, body) {
    const headers = {};
    if (isUnsafe(method) && this.token) headers["X-CSRF-Token"] = this.token;
    return exchange(this.fetch, method, API_BASE + path, { headers, body, timeoutMs: this.timeoutMs });
  }

  // POST/PUT under CSRF protection. An anonymous token expires after 15
  // minutes, so a page left open gets one 403 csrf_failed: renew and retry once.
  async unsafeCall(method, path, body) {
    if (!this.token) await this.refreshCsrf();
    try {
      return await this.call(method, path, body);
    } catch (err) {
      if (err.code !== "csrf_failed") throw err;
      await this.refreshCsrf();
      return this.call(method, path, body);
    }
  }

  // GET /auth/csrf: with a valid session, the session's current token;
  // otherwise a fresh anonymous token (and the server sets the HttpOnly
  // context cookie). Concurrent callers share one request. `ifStill` is the
  // token a failed request carried: if the token has changed since, someone
  // already renewed it and the caller can simply retry.
  async refreshCsrf({ ifStill } = {}) {
    if (ifStill !== undefined && this.token && this.token !== ifStill) return this.scope;
    if (!this.pendingCsrf) {
      this.pendingCsrf = (async () => {
        const { data } = await this.call("GET", "/auth/csrf");
        this.token = checkToken(data);
        this.scope = data.scope === "session" ? "session" : "anonymous";
        if (this.scope === "anonymous") this.markSignedOut("expired");
        return this.scope;
      })().finally(() => { this.pendingCsrf = null; });
    }
    return this.pendingCsrf;
  }

  async fetchMe() {
    const { data } = await this.call("GET", "/auth/me");
    return checkUser(data && data.user);
  }

  // ------------------------------------------------------------ flows

  // Page load: get a token, and the user if the session cookie is still valid.
  // Resolves to the user or null. Throws only if the server cannot be reached.
  async bootstrap() {
    await this.refreshCsrf();
    let user = null;
    if (this.scope === "session") {
      try {
        user = await this.fetchMe();
      } catch (err) {
        if (err.code !== "authentication_required") throw err;
        await this.refreshCsrf(); // the session ended in between: get an anonymous token
      }
    }
    this.user = user;
    this.pageUser = user;
    this.emit("bootstrap");
    return user;
  }

  // Resolves to the server's generic message on 202. The response is the same
  // whether or not the username was free (API.md §8.2).
  async register(username, password) {
    const { data } = await this.unsafeCall("POST", "/auth/register", { username, password });
    return (data && typeof data.message === "string") ? data.message
      : "If this username is available, the account was created. Sign in to continue.";
  }

  async login(username, password) {
    const { data } = await this.unsafeCall("POST", "/auth/login", { username, password });
    return this.acceptSession(data, "signed_in");
  }

  // Sign in again as the account this page belongs to, after its session
  // ended. Used by the studio's sign-in dialog. Refuses any other account, so
  // one user's unsaved edits are never saved into another user's library.
  async reauthenticate(password) {
    const expected = this.pageUser;
    if (!expected) throw new StorageError("auth", "There is no account to sign back in to.");
    // The old session-bound token is dead. Ask the server what this browser's
    // cookies are worth now: an anonymous token, or (another tab signed in
    // again) a session token.
    if (await this.adoptExistingSession()) return this.user;
    const { data } = await this.unsafeCall("POST", "/auth/login",
                                           { username: expected.username, password });
    const user = checkUser(data && data.user);
    if (user.id !== expected.id) {
      // Cannot happen with the fixed username, but never let it through.
      this.token = checkToken(data);
      this.scope = "session";
      try { await this.call("POST", "/auth/logout"); } catch { /* signed out below anyway */ }
      this.token = null;
      this.scope = null;
      throw new StorageError("auth", `That signed in a different account. This page belongs ` +
        `to “${expected.username}”; sign in as that user to keep your edits with their owner.`);
    }
    return this.acceptSession(data, "signed_in");
  }

  // Called by the storage adapter after a 401 authentication_required.
  // Resolves once the page is signed in again; throws an "auth" StorageError
  // if the user cancels. Concurrent 401s share one prompt. `since` is the
  // generation at which the failed request was sent: if a sign-in happened
  // after that, the request only needs a retry, not another prompt.
  async requireSignIn({ since } = {}) {
    if (since !== undefined && since !== this.generation && this.user) return;
    if (!this.pendingSignIn) {
      this.pendingSignIn = this.runSignIn().finally(() => { this.pendingSignIn = null; });
    }
    return this.pendingSignIn;
  }

  // The browser's cookie jar is shared by all tabs. If another tab has
  // already signed this browser back in as the same account, use that
  // session (and its current token) instead of asking for the password.
  // Returns true if it did. Otherwise leaves an anonymous token in place for
  // the login request.
  async adoptExistingSession() {
    const expected = this.pageUser;
    if ((await this.refreshCsrf()) !== "session") return false;
    try {
      const me = await this.fetchMe();
      if (expected && me.id === expected.id) {
        this.user = me;
        this.generation += 1;
        this.emit("signed_in");
        return true;
      }
    } catch (err) {
      if (err.code !== "authentication_required") throw err;
      await this.refreshCsrf();
    }
    return false; // a different account is signed in elsewhere: signing in here replaces it
  }

  async runSignIn() {
    try {
      if (await this.adoptExistingSession()) return;
    } catch {
      // server unreachable: the dialog will show the error when the user tries
    }
    this.markSignedOut("expired");
    const signedOut = () => new StorageError("auth", SIGNED_OUT_MESSAGE,
                                             { status: 401, code: "authentication_required" });
    if (!this.signInHandler || !this.pageUser) throw signedOut();
    const ok = await this.signInHandler({
      username: this.pageUser.username,
      reauthenticate: (password) => this.reauthenticate(password),
    });
    if (!ok || !this.user) throw signedOut();
  }

  async logout() {
    try {
      await this.unsafeCall("POST", "/auth/logout");
    } catch (err) {
      if (err.code !== "authentication_required") throw err; // already signed out: fine
    }
    this.token = null;
    this.scope = null;
    this.pageUser = null;
    this.markSignedOut("signed_out");
  }

  // On success the session is rotated and the adapter already holds the new
  // token. A wrong current password is a 400 (field current_password), not a
  // lost session. A 401 means the session had ended: sign in again, retry once.
  async changePassword(currentPassword, newPassword) {
    const body = { current_password: currentPassword, new_password: newPassword };
    let signInRetried = false;
    for (;;) {
      const generation = this.generation;
      try {
        const { data } = await this.unsafeCall("PUT", "/auth/password", body);
        return this.acceptSession(data, "password_changed");
      } catch (err) {
        if (err.code !== "authentication_required" || signInRetried) throw err;
        signInRetried = true;
        await this.requireSignIn({ since: generation });
      }
    }
  }
}
