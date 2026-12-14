// Studio-level integration demo (spec Task 4, test item 11), driven by
// tests/test_09_studio_integration.py.
//
//   node tests/studio_demo.mjs http://127.0.0.1:<port>
//
// It runs against the REAL single-origin app (server.py): real Argon2id
// password verification, real session and CSRF checks, the SQLite library,
// and the real Assign07 LAMBDA3 service mounted at /rpc. Nothing in the app
// is mocked. It uses the studio's own browser modules, unchanged:
//
//   auth.js     AuthAdapter     (session status, CSRF token, 401 recovery)
//   storage.js  StorageAdapter  (REST API, If-Match, retry after sign-in)
//   lambda3.js  Lambda3Adapter  (JSON-RPC to /rpc)
//   testing.js  runCases/summarize/freshness (collection runs)
//
// Steps:
//   1. register a test account, sign in, create + save a program
//   2. a later browser session (empty cookie jar) signs in and reloads it
//   3. create a collection: one expected-value case, one expected type error
//   4. run it through the real /rpc; while it runs, the second case is edited
//      in storage, and the results stay tied to case ID + source snapshot
//   5. 401 path: hold a pending edit, revoke the session from another "tab",
//      save -> 401 -> the requireSignIn hook (sign-in dialog stand-in) is
//      first cancelled (nothing saved, edit kept), then signs in again ->
//      the adapter retries and the pending edit is what gets saved
//
// Prints a progress log on stderr and ONE JSON report as the last stdout
// line. Exit code 0 when the script ran to the end (the Python test judges
// the report); 1 on an unexpected exception.
//
// TEST_ONLY_HELPERS (test harness, not mocks of the app):
//   - makeBrowser(): an injected fetch with a cookie jar. Node has no browser,
//     so this does what the browser does for the studio page: resolve relative
//     URLs against the page origin, store Set-Cookie, send Cookie, and add
//     `Origin: <base>` to unsafe requests. The adapters never read the jar.
//   - the signInHandler functions below stand in for the studio's modal
//     sign-in dialog (a human typing the password, or pressing Cancel).
//   - DEMO_PASSWORD is a throwaway password for an account created in the
//     test's temporary database. It is generated per run: the Python test
//     passes it in the DEMO_PASSWORD environment variable (so it can check the
//     server log for it); run by hand, the demo makes its own random one.

import { randomBytes } from "node:crypto";

import { AuthAdapter } from "../studio/static/auth.js";
import { StorageAdapter, StorageError } from "../studio/static/storage.js";
import { Lambda3Adapter } from "../studio/static/lambda3.js";
import { freshness, runCases, summarize } from "../studio/static/testing.js";

const base = process.argv[2];
if (!base) {
  console.error("usage: node studio_demo.mjs <app base url>");
  process.exit(2);
}
const ORIGIN = new URL(base).origin;

// TEST-ONLY HELPER: throwaway credentials for the temporary test database.
const DEMO_USER = `t4demo_${process.pid}`;
const DEMO_PASSWORD = process.env.DEMO_PASSWORD || `demo ${randomBytes(18).toString("base64url")}`;

const log = (...a) => console.error("[demo]", ...a);

// ------------------------------------------------------------------ harness

// TEST-ONLY HELPER: a minimal browser for one profile (one cookie jar shared
// by all of its "tabs"). Records every exchange as { method, path, status }.
function makeBrowser(name) {
  const jar = new Map();           // cookie name -> { value, attrs }
  const requests = [];
  const setCookies = [];           // raw attribute lists (values redacted)

  function store(response) {
    for (const line of response.headers.getSetCookie()) {
      const [pair, ...attrs] = line.split(";").map((s) => s.trim());
      const eq = pair.indexOf("=");
      const cname = pair.slice(0, eq);
      const value = pair.slice(eq + 1);
      const attrMap = {};
      for (const a of attrs) {
        const [k, v = true] = a.split("=");
        attrMap[k.toLowerCase()] = v;
      }
      setCookies.push({ name: cname, cleared: value === "" || attrMap["max-age"] === "0",
                        attrs: attrs.filter((a) => !/^max-age=/i.test(a)) });
      if (value === "" || attrMap["max-age"] === "0") jar.delete(cname);
      else jar.set(cname, { value, attrs: attrMap });
    }
  }

  async function browserFetch(input, options = {}) {
    const url = new URL(String(input), base);
    const method = (options.method || "GET").toUpperCase();
    const headers = new Headers(options.headers || {});
    if (url.origin === ORIGIN) {
      // credentials: "same-origin" -> the browser attaches its cookies
      if (jar.size) headers.set("Cookie", [...jar].map(([k, c]) => `${k}=${c.value}`).join("; "));
      // browsers add Origin to same-origin requests other than GET/HEAD
      if (!["GET", "HEAD"].includes(method)) headers.set("Origin", ORIGIN);
    }
    const { credentials, ...rest } = options; // Node's fetch ignores it anyway
    const response = await fetch(url, { ...rest, method, headers, redirect: "manual" });
    store(response);
    requests.push({ method, path: url.pathname, status: response.status });
    return response;
  }

  return {
    name, fetch: browserFetch, requests, setCookies,
    cookieNames: () => [...jar.keys()].sort(),
    clearCookies: () => jar.clear(),
  };
}

// One studio page ("tab") in a browser profile: the three adapters wired the
// way main.js wires them.
function openTab(browser) {
  const auth = new AuthAdapter({ fetch: browser.fetch });
  const storage = new StorageAdapter({ fetch: browser.fetch, auth });
  const lambda3 = new Lambda3Adapter({ fetch: browser.fetch });
  return { auth, storage, lambda3 };
}

const errInfo = (err) => (err instanceof StorageError
  ? { kind: err.kind, status: err.status, code: err.code, message: err.message }
  : { kind: "exception", message: String(err?.message ?? err) });

const FACT = "let fact : sint -> sint =\n" +
  "  fix fact(n: sint): sint =>\n" +
  "    if n <= 1 then 1 else n * fact(n - 1)\n" +
  "in fact(6) end";
const TYPE_ERROR_SOURCE = "1 + true";
const EDITED_DURING_RUN = "true + 1";

const report = { base: ORIGIN, user: DEMO_USER };

// --------------------------------------------- 1. register, sign in, save
const browserA = makeBrowser("A");
let programId;
{
  const { auth, storage } = openTab(browserA);
  const before = await auth.bootstrap();
  const message = await auth.register(DEMO_USER, DEMO_PASSWORD);
  const user = await auth.login(DEMO_USER, DEMO_PASSWORD);
  const sessionSet = browserA.setCookies.filter((c) => c.name === "lambda_session" && !c.cleared);
  report.signin = {
    bootstrapUser: before,
    registerMessage: message,
    username: user.username,
    userIdShape: /^usr_[0-9a-f]{16}$/.test(user.id),
    cookieNames: browserA.cookieNames(),
    sessionCookieAttrs: sessionSet.at(-1)?.attrs ?? null,
    csrfTokenShape: /^[A-Za-z0-9_-]{43}$/.test(auth.csrfToken() || ""),
  };
  log("signed in as", user.username);

  const created = await storage.createProgram({
    name: "factorial", source: FACT.replace("fact(6)", "fact(5)"), description: "item 11 demo",
  });
  const saved = await storage.saveProgram(created.id, created.revision, {
    name: "factorial", source: FACT, description: "item 11 demo",
  });
  programId = saved.id;
  report.saved = { id: saved.id, createdRevision: created.revision, revision: saved.revision };
  log("program saved at revision", saved.revision);
}

// -------------------------------- 2. a later browser session reloads it
let USER_ID;
{
  const browserB = makeBrowser("B"); // fresh profile: no cookies at all
  const { auth, storage } = openTab(browserB);
  const before = await auth.bootstrap();
  let unauthenticated;
  try {
    await storage.listPrograms(); // no session, no sign-in handler -> 401 thrown
  } catch (err) {
    unauthenticated = errInfo(err);
  }
  const user = await auth.login(DEMO_USER, DEMO_PASSWORD);
  USER_ID = user.id;
  const listed = await storage.listPrograms();
  const entry = listed.find((p) => p.name === "factorial");
  const reloaded = await storage.getProgram(entry.id);
  report.reloaded = {
    bootstrapUser: before,
    beforeSignIn: unauthenticated,
    listedNames: listed.map((p) => p.name),
    id: reloaded.id,
    revision: reloaded.revision,
    sourceMatches: reloaded.source === FACT,
    description: reloaded.description,
  };
  log("reloaded program in a new session, revision", reloaded.revision);
}

// ------------------------ 3 + 4. collection, then a run through real /rpc
{
  const { auth, storage, lambda3 } = openTab(browserA); // a new tab: bootstrap from the jar
  const me = await auth.bootstrap();
  report.secondTabUser = me && me.username;

  const program = await storage.getProgram(programId);
  let c = await storage.createCollection({ name: "item 11 demo",
                                           description: "one value, one LAMBDA3 type error" });
  c = await storage.addCase(c.id, c.revision, {
    name: "factorial of 6", source: program.source, expected: { kind: "value", value: "720" },
  });
  c = await storage.addCase(c.id, c.revision, {
    name: "bool plus int", source: TYPE_ERROR_SOURCE, expected: { kind: "error", category: "type" },
  });

  const loaded = await storage.getCollection(c.id); // what the run starts from
  report.collection = {
    id: loaded.id, revision: loaded.revision,
    cases: loaded.cases.map((k) => ({ id: k.id, name: k.name, source: k.source, expected: k.expected })),
  };

  // While the run is underway (after it started, before case 2 is sent to
  // LAMBDA3), case 2 is edited and saved in storage, as another tab could.
  // The run works on the snapshot taken at its start, so case 2's result must
  // still carry the old source and the same case ID.
  let editedDuringRun = null;
  const sent = [];
  const interpret = async (src, opts) => {
    if (sent.length === 1 && !editedDuringRun) {
      const second = loaded.cases[1];
      const after = await storage.updateCase(loaded.id, loaded.revision, second.id, {
        name: second.name, source: EDITED_DURING_RUN, expected: second.expected,
      });
      editedDuringRun = { caseId: second.id, newSource: EDITED_DURING_RUN,
                          revision: after.revision, beforeCaseIndex: sent.length };
    }
    sent.push(src);
    return lambda3.interpret(src, opts);
  };
  const results = await runCases(loaded.cases, interpret);
  const current = await storage.getCollection(loaded.id);
  report.run = {
    results: results.map((r) => ({
      caseId: r.caseId, caseName: r.caseName, source: r.source, expected: r.expected,
      outcome: r.outcome, verdict: r.verdict, reason: r.reason,
      freshness: freshness(r, current.cases),
    })),
    summary: summarize(results),
    sentToLambda3: sent,
    editedDuringRun,
    collectionAfter: {
      revision: current.revision,
      cases: current.cases.map((k) => ({ id: k.id, source: k.source })),
    },
  };
  log("run summary", JSON.stringify(report.run.summary));
}

// ------------------------- 5. 401 while an edit is pending -> sign in -> retry
{
  const tab = openTab(browserA);
  await tab.auth.bootstrap();
  const loaded = await tab.storage.getProgram(programId);
  // The editor's unsaved state: what the user typed but has not saved yet.
  const pendingEdit = Object.freeze({
    name: loaded.name,
    source: loaded.source.replace("fact(6)", "fact(7)"),
    description: "edited while signed out",
  });

  // Another tab of the same browser signs out: the server revokes the
  // session and the browser drops the session cookie.
  const otherTab = openTab(browserA);
  await otherTab.auth.bootstrap();
  await otherTab.auth.logout();
  const afterRevoke = { cookieNames: browserA.cookieNames(),
                        tabStillThinksSignedIn: tab.auth.currentUser() !== null };

  const prompts = [];
  const mark = browserA.requests.length;

  // (a) TEST-ONLY HELPER: the dialog is shown and the user presses Cancel.
  tab.auth.setSignInHandler(async ({ username }) => {
    prompts.push({ answer: "cancel", username, pendingSource: pendingEdit.source });
    return false;
  });
  let cancelled = null;
  try {
    await tab.storage.saveProgram(loaded.id, loaded.revision, pendingEdit);
  } catch (err) {
    cancelled = errInfo(err);
  }

  // (b) TEST-ONLY HELPER: the dialog is shown and the user types the password.
  tab.auth.setSignInHandler(async ({ username, reauthenticate }) => {
    prompts.push({ answer: "password", username, pendingSource: pendingEdit.source });
    await reauthenticate(DEMO_PASSWORD);
    return true;
  });
  let saved = null;
  let saveError = null;
  try {
    saved = await tab.storage.saveProgram(loaded.id, loaded.revision, pendingEdit);
  } catch (err) {
    saveError = errInfo(err);
  }

  // Check what the server stored, from a separate fresh browser session.
  const check = openTab(makeBrowser("C"));
  await check.auth.bootstrap();
  await check.auth.login(DEMO_USER, DEMO_PASSWORD);
  const stored = await check.storage.getProgram(loaded.id);

  report.reauth = {
    loadedRevision: loaded.revision,
    afterRevoke,
    prompts,
    cancelled,
    saved: saved && { id: saved.id, revision: saved.revision,
                      sourceIsPendingEdit: saved.source === pendingEdit.source },
    saveError,
    stored: { revision: stored.revision, sourceIsPendingEdit: stored.source === pendingEdit.source,
              description: stored.description },
    userAfter: tab.auth.currentUser()?.username ?? null,
    sameAccount: tab.auth.currentUser()?.id === USER_ID,
    requests: browserA.requests.slice(mark),
  };
  log("reauth: saved revision", saved?.revision, "prompts", prompts.length);

  // Leave the run signed out.
  await tab.auth.logout();
}

console.log(JSON.stringify(report));
