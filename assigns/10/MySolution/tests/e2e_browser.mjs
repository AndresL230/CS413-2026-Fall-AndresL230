// End-to-end run of the REAL app (server.py) in headless Chromium, with the
// real LAMBDA3 service behind /rpc and real Argon2id password verification.
// Nothing is mocked. The script starts and stops server.py itself so it can
// restart it mid-edit: sessions live in server memory, so a restart is a real
// session loss -> 401 -> same-page sign-in dialog -> retried save.
//
// Usage:  node tests/e2e_browser.mjs
// Env:    E2E_PORT (default 8790), CHROMIUM_PATH (default: Playwright's cache),
//         E2E_ARTIFACTS (directory for screenshots; default: a temp dir).
// Exit code 0 = every step passed; 1 = a step failed; 77 = prerequisites
// missing (no playwright-core or no Chromium), so callers can skip cleanly.
// Prints one line per step plus a final JSON summary line starting "E2E_RESULT ".
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir, homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const PORT = Number(process.env.E2E_PORT || 8790);
const BASE = `http://127.0.0.1:${PORT}`;
const SCR = process.env.E2E_ARTIFACTS || mkdtempSync(join(tmpdir(), "lambda-e2e-"));
const DB = join(SCR, "e2e.sqlite3");
// Test-only account created in a throwaway database for this run; both the
// username and the password are generated per run (none is fixed in the repo).
const PW = `e2e ${randomBytes(18).toString("base64url")}`;
const USER = `e2e_${randomBytes(6).toString("hex")}`;
const PYTHON = existsSync(join(ROOT, ".venv/bin/python")) ? join(ROOT, ".venv/bin/python") : "python3";

let chromium;
try {
  ({ chromium } = await import("playwright-core"));
} catch {
  console.log("SKIP playwright-core is not installed (run: npm ci --prefix tests)");
  process.exit(77);
}
function findChromium() {
  if (process.env.CHROMIUM_PATH) return process.env.CHROMIUM_PATH;
  const cache = join(homedir(), ".cache/ms-playwright");
  if (!existsSync(cache)) return null;
  for (const d of readdirSync(cache).filter((n) => n.startsWith("chromium-")).sort().reverse()) {
    const exe = join(cache, d, "chrome-linux64/chrome");
    if (existsSync(exe)) return exe;
  }
  return null;
}
const exe = findChromium();
if (!exe || !existsSync(exe)) {
  console.log("SKIP no Chromium found (set CHROMIUM_PATH or run: npx --prefix tests playwright-core install chromium)");
  process.exit(77);
}
for (const s of ["", "-wal", "-shm"]) rmSync(DB + s, { force: true });

let server = null;
// If anything throws (server or Chromium fails to start, a step crashes) the
// child server must not outlive this script.
process.on("exit", () => { if (server && server.exitCode === null) server.kill("SIGKILL"); });
async function startServer() {
  server = spawn(PYTHON, ["server.py"], {
    cwd: ROOT,
    env: { ...process.env, STUDIO_DB_PATH: DB, STUDIO_PORT: String(PORT), STUDIO_ALLOWED_ORIGINS: "" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  server.logs = "";
  server.stdout.on("data", (d) => (server.logs += d));
  server.stderr.on("data", (d) => (server.logs += d));
  for (let i = 0; i < 60; i++) {
    try { if ((await fetch(BASE + "/api/v1/health")).ok) return; } catch {}
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error("server did not start:\n" + server.logs);
}
async function stopServer() {
  if (!server || server.exitCode !== null) return;
  const done = new Promise((r) => server.once("exit", r));
  server.kill("SIGTERM");
  await done;
}

const results = [];
const step = (ok, msg) => { results.push([ok, msg]); console.log(`${ok ? "PASS" : "FAIL"}  ${msg}`); };

let browser = null;
let ctx = null;
let page = null;
const pageErrors = [];
const text = (sel) => page.locator(sel).innerText();
const shot = (name) => page.screenshot({ path: join(SCR, `e2e-${name}.png`), fullPage: true });

try {
  await startServer();
  browser = await chromium.launch({ executablePath: exe });
  ctx = await browser.newContext();
  page = await ctx.newPage();
  page.on("pageerror", (e) => pageErrors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") pageErrors.push(m.text() + " @ " + (m.location()?.url || "")); });
  page.on("dialog", (d) => d.accept()); // window.confirm prompts

  // 1. signed out -> /signin
  await page.goto(BASE + "/");
  await page.waitForURL(BASE + "/signin", { timeout: 5000 });
  step(true, "GET / while signed out redirects to /signin");

  // 2. register
  await page.goto(BASE + "/register");
  await page.fill("#register-username", USER);
  await page.fill("#register-password", PW);
  await page.fill("#register-confirm", PW);
  await page.click("#register-submit");
  await page.waitForSelector("#register-done:not([hidden])", { timeout: 5000 });
  step(/If this username is available/.test(await text("#register-done")), "register shows the generic 202 message");
  await shot("01-registered");

  // 3. sign in
  await page.goto(BASE + "/signin");
  await page.fill("#signin-username", USER);
  await page.fill("#signin-password", PW);
  await page.click("#signin-submit");
  await page.waitForURL(BASE + "/", { timeout: 5000 });
  await page.waitForFunction((user) => (document.querySelector("#account-status")?.textContent || "").includes(user), USER);
  step(true, "sign in lands on the studio with the username in the header");
  const cookies = await ctx.cookies();
  const sess = cookies.find((c) => c.name === "lambda_session");
  step(Boolean(sess) && sess.httpOnly && sess.sameSite === "Strict" && sess.path === "/",
    `session cookie is HttpOnly/SameSite=Strict/Path=/ (got ${sess && JSON.stringify({ httpOnly: sess.httpOnly, sameSite: sess.sameSite, path: sess.path, secure: sess.secure })})`);
  step(await page.evaluate(() => document.cookie === "" && localStorage.length === 0 && sessionStorage.length === 0),
    "document.cookie, localStorage and sessionStorage are empty");

  // 4. save a program and run it
  await page.click("#program-new");
  await page.fill("#program-name", "adder");
  await page.fill("#program-source", "1 + 2");
  await page.click("#program-save");
  await page.waitForFunction((n) => new RegExp("revision " + n, "i").test((document.querySelector("#program-message")?.textContent || "") + (document.querySelector("#program-meta")?.textContent || "")), "1", { timeout: 5000 });
  step(true, "program saved (revision 1)");
  await page.click("#program-run");
  await page.waitForFunction(() => { const t = document.querySelector("#program-output")?.textContent || ""; return t && !/Running/.test(t); }, null, { timeout: 10000 });
  step(true, `program run through real /rpc: ${(await text("#program-output")).replace(/\s+/g, " ").slice(0, 80)}`);

  // 5. reload the page: program still there
  await page.reload();
  await page.waitForSelector("#program-list li", { timeout: 5000 });
  await page.locator("#program-list li", { hasText: "adder" }).first().click();
  await page.waitForFunction(() => document.querySelector("#program-source")?.value === "1 + 2");
  step(true, "after a page reload the saved program reloads with its source");

  // 6. unsaved edit survives a real session loss (server restart)
  await page.fill("#program-source", "1 + 2 + 39");
  step(await page.locator("#program-dirty").isVisible(), "editing marks the program as having unsaved changes");
  await stopServer();
  await startServer();
  await page.click("#program-save");
  await page.waitForSelector("#reauth-dialog[open]", { timeout: 5000 });
  step((await page.inputValue("#program-source")) === "1 + 2 + 39", "server restart -> save gets 401 -> sign-in dialog opens, edit still in the editor");
  await shot("02-reauth-dialog");
  await page.fill("#reauth-password", PW);
  await page.click("#reauth-submit");
  await page.waitForFunction((n) => new RegExp("revision " + n, "i").test((document.querySelector("#program-message")?.textContent || "") + (document.querySelector("#program-meta")?.textContent || "")), "2", { timeout: 8000 });
  step(true, "after signing in again the pending save was retried and committed (revision 2)");
  step(!(await page.locator("#program-dirty").isVisible()), "after the save the unsaved-changes marker is cleared");

  // 6b. stale revision: another tab (same account) saves revision 3 first
  const other = await page.evaluate(async () => {
    const token = (await (await fetch("/api/v1/auth/csrf")).json()).csrf_token;
    const list = await (await fetch("/api/v1/programs")).json();
    const prog = list.items.find((p) => p.name === "adder");
    const r = await fetch(`/api/v1/programs/${prog.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token, "If-Match": `"${prog.revision}"` },
      body: JSON.stringify({ name: "adder", source: "40 + 2", description: "" }),
    });
    return { status: r.status, revision: (await r.json()).program?.revision };
  });
  step(other.status === 200 && other.revision === 3, `another tab saved revision ${other.revision} (HTTP ${other.status})`);
  await page.fill("#program-source", "100 + 1");
  await page.click("#program-save");
  await page.waitForSelector("#program-conflict:not([hidden])", { timeout: 5000 });
  const conflict = await text("#program-conflict");
  step(/revision 3/.test(conflict) && /Nothing was overwritten/.test(conflict) &&
       (await page.inputValue("#program-source")) === "100 + 1",
    "stale save -> 409 conflict box names revision 3, nothing overwritten, my edit kept");
  await shot("02b-conflict");
  await page.locator("#program-conflict button", { hasText: "Reload server copy" }).click();
  await page.waitForFunction(() => document.querySelector("#program-source")?.value === "40 + 2", null, { timeout: 5000 });
  step(true, "choosing 'Reload server copy' loads the newer server revision");

  // 7. collection with one value case and one LAMBDA3-error case
  await page.click("#tab-btn-collections");
  await page.fill("#collection-new-name", "smoke");
  await page.press("#collection-new-name", "Enter");
  await page.waitForSelector("#collection-view:not([hidden])", { timeout: 5000 });
  async function addCase(name, source, kind, value) {
    await page.click("#case-new");
    await page.waitForSelector("#case-editor:not([hidden])");
    await page.fill("#case-name", name);
    await page.fill("#case-source", source);
    await page.selectOption("#case-kind", kind);
    if (kind === "value") await page.fill("#case-value", value);
    await page.click("#case-save");
    await page.waitForFunction((n) => [...document.querySelectorAll("#case-rows tr")].some((tr) => tr.textContent.includes(n)), name, { timeout: 5000 });
  }
  await addCase("adds", "1 + 2", "value", "3");
  await addCase("broken syntax", "(1 +", "syntax");
  step(true, "collection created with a value case and an expected-syntax-error case");
  await page.click("#run-start");
  await page.waitForFunction(() => /finished/.test(document.querySelector("#run-progress")?.textContent || ""), null, { timeout: 20000 });
  const summary = await text("#run-summary");
  const rows = await page.locator("#run-results li").allInnerTexts();
  step(/2 passed/.test(summary), `collection run summary: "${summary}"`);
  for (const r of rows) console.log("      result: " + r.split("\n").slice(0, 3).join(" | "));
  await shot("03-collection-run");

  // 7b. edit a case after the run: its result stays tied to the old snapshot
  const caseRow = (name) => page.locator("#case-rows tr", { hasText: name });
  await caseRow("adds").locator("button", { hasText: "Edit" }).click();
  await page.waitForSelector("#case-editor:not([hidden])");
  await page.fill("#case-source", "2 + 1");
  await page.click("#case-save");
  await page.waitForFunction(() => /edited after the run/.test(document.querySelector("#run-results")?.textContent || ""), null, { timeout: 5000 });
  step(true, "editing a case after the run flags its result as being for the old source snapshot");
  await caseRow("broken syntax").locator("button", { hasText: "Delete" }).click();
  await page.waitForFunction(() => ![...document.querySelectorAll("#case-rows tr")].some((tr) => tr.textContent.includes("broken syntax")), null, { timeout: 5000 });
  step((await page.locator("#case-rows tr", { hasText: "adds" }).count()) === 1, "deleting a case removes it and keeps the other case");

  // 8. reload, collection persists; then sign out
  await page.reload();
  await page.click("#tab-btn-collections");
  await page.waitForSelector("#collection-list li", { timeout: 5000 });
  step((await page.locator("#collection-list li", { hasText: "smoke" }).count()) === 1, "collection is still listed after reload");
  await page.click("#account-signout");
  await page.waitForURL(BASE + "/signin", { timeout: 5000 });
  step(true, "sign out returns to /signin");
  const r = await page.evaluate(async () => (await fetch("/api/v1/programs")).status);
  step(r === 401, `after sign-out GET /api/v1/programs -> ${r}`);
} catch (e) {
  step(false, "exception: " + e.message.split("\n")[0]);
  await shot("99-failure").catch(() => {});
} finally {
  if (browser) await browser.close().catch(() => {});
  await stopServer();
}
// Expected network-level console noise: the 401s from the deliberate session
// loss, the 409 from the deliberate stale save, and the missing favicon.
const realErrors = pageErrors.filter((e) => !/status of 40[19] .*\/api\/v1\/(programs|auth\/me)/.test(e) && !/favicon/.test(e));
console.log("      console errors seen: " + JSON.stringify(pageErrors));
step(realErrors.length === 0, `no unexpected page errors (${realErrors.length}) ${realErrors.slice(0, 3).join(" ; ")}`);
const logs = server ? server.logs : "";
step(!logs.includes(PW) && !/argon2|lambda_session=|csrf_token/i.test(logs), "server log has no password, verifier, session cookie or CSRF token");
const failed = results.filter(([ok]) => !ok).length;
console.log(`\n${results.length - failed}/${results.length} passed`);
console.log("E2E_RESULT " + JSON.stringify({ passed: results.length - failed, total: results.length, steps: results.map(([ok, msg]) => ({ ok, msg })), artifacts: SCR }));
process.exit(failed ? 1 : 0);
