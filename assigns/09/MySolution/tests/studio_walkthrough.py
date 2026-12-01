"""Manual check: drive the real studio UI in headless Chromium through the
five studio flows of the spec (LAMBDA-studio integration, flows 1-5).

This is NOT part of the pytest suite (pytest only collects test_*.py). It
needs Playwright, which is not in requirements.txt:

    .venv/bin/pip install playwright
    .venv/bin/python -m playwright install chromium

Before running it, start all three services as in the README (LAMBDA3 on
:8000, a FRESH database service on :8001, studio server on :8002), then:

    .venv/bin/python tests/studio_walkthrough.py

It prints ok/FAIL per check and exits non-zero if any check failed.
Screenshots and restart logs go to a new temporary directory (printed at
the end).

Warning: for the outage checks it stops the processes listening on :8000
and :8001 (found with `ss`, Linux only) and restarts them with this Python.
The database restart empties it, as it would in real use.

Options (environment variables):
    LAMBDA3_DIR      Assign07 folder (default ../../07/MySolution)
    CHROMIUM_PATH    a Chromium/Chrome executable instead of Playwright's own
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from playwright.sync_api import expect, sync_playwright

A09 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A07 = os.path.abspath(os.environ.get("LAMBDA3_DIR", os.path.join(A09, "..", "..", "07", "MySolution")))
PY = sys.executable
EXE = os.environ.get("CHROMIUM_PATH") or None
S = tempfile.mkdtemp(prefix="studio-walkthrough-")
STUDIO = "http://127.0.0.1:8002/"
DB = "http://127.0.0.1:8001/api/v1"

failures, notes = [], []


def check(cond, label):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        failures.append(label)


def step(title):
    print(f"\n== {title}")


def db(method, path, body=None, if_match=None):
    req = urllib.request.Request(DB + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if if_match:
        req.add_header("If-Match", if_match)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def pid_on(port):
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    for part in out.split("pid=")[1:]:
        return int(part.split(",")[0])
    return None


def stop(port):
    pid = pid_on(port)
    if pid:
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if pid_on(port) is None:
                return
            time.sleep(0.1)


def start(cwd, script, port, log):
    subprocess.Popen([PY, script], cwd=cwd, stdout=open(os.path.join(S, log), "w"),
                     stderr=subprocess.STDOUT, start_new_session=True,
                     env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    for _ in range(100):
        if pid_on(port):
            time.sleep(0.3)
            return
        time.sleep(0.1)
    raise RuntimeError(f"port {port} did not open")


FACT = ("let fact : sint -> sint =\n  fix fact(n: sint): sint =>\n"
        "    if n <= 1 then 1 else n * fact(n - 1)\nin fact({n}) end")
FIB = ("let fib : sint -> sint = fix fib(n: sint): sint => "
       "if n < 2 then n else fib(n - 1) + fib(n - 2) in fib(30) end")


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=EXE)
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        console_errors = []
        page.on("console", lambda m: m.type == "error" and console_errors.append(m.text))
        page.on("pageerror", lambda e: console_errors.append(f"pageerror: {e}"))
        dialogs = []

        def on_dialog(d):
            dialogs.append(d.message)
            d.accept()
        page.on("dialog", on_dialog)

        page.goto(STUDIO)
        expect(page.locator("#pill-db")).to_have_text("Database: connected")
        expect(page.locator("#pill-lambda")).to_have_text("LAMBDA3: connected")

        # ------------------------------------------------------------ flow 1
        step("Flow 1: list, create, open, edit, save programs")
        check("erased when that service stops" in page.inner_text("#memory-note"),
              "memory-only notice is always visible")
        page.click("#program-new")
        page.fill("#program-name", "factorial")
        page.fill("#program-source", FACT.format(n=6))
        check(page.is_visible("#program-dirty"), "typing shows '● Unsaved changes'")
        check(page.is_visible("#tab-btn-programs .dot"), "Programs tab shows the unsaved dot")
        check(page.title().startswith("●"), f"page title marks unsaved edits ({page.title()!r})")
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("Saved as revision 1")
        check(not page.is_visible("#program-dirty"), "unsaved marker gone after save")
        expect(page.locator("#program-list")).to_contain_text("factorial")
        page.click("#program-run")
        expect(page.locator("#program-output")).to_contain_text('value "720" : sint')
        print("       run output:", page.inner_text("#program-output"))

        page.fill("#program-source", FACT.format(n=5))
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("Saved as revision 2")
        check("revision 2" in page.inner_text("#program-meta"), "meta shows revision 2")

        page.click("#program-new")
        page.fill("#program-name", "answer")
        page.fill("#program-source", "20 + 22")
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("Saved as revision 1")
        page.locator("#program-list button", has_text="factorial").click()
        expect(page.locator("#program-heading")).to_have_text("factorial")
        check(page.input_value("#program-source") == FACT.format(n=5), "opening shows saved source")

        page.click("#program-new")
        page.fill("#program-name", "answer")
        page.fill("#program-source", "1")
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("already exists")
        print("       duplicate name message:", page.inner_text("#program-message"))
        page.fill("#program-name", "   ")
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("must not be blank")
        print("       blank name message:", page.inner_text("#program-message"))
        dialogs.clear()
        page.locator("#program-list button", has_text="factorial").click()
        check(any("unsaved" in d for d in dialogs), "switching away from unsaved new program asks first")
        page.screenshot(path=os.path.join(S, "shot-1-programs.png"))

        # ------------------------------------------------------------ flow 2
        step("Flow 2: stale revision conflict")
        expect(page.locator("#program-heading")).to_have_text("factorial")
        pid = [x for x in db("GET", "/programs")[1]["items"] if x["name"] == "factorial"][0]["id"]
        status, _ = db("PUT", f"/programs/{pid}", {"name": "factorial", "source": FACT.format(n=7),
                                                   "description": "edited in another tab"}, '"2"')
        check(status == 200, "another client saved revision 3 directly")
        page.fill("#program-source", FACT.format(n=10))
        page.click("#program-save")
        expect(page.locator("#program-conflict")).to_be_visible()
        expect(page.locator("#program-conflict")).to_contain_text("server now has revision 3")
        print("       conflict panel:", page.inner_text("#program-conflict").replace("\n", " | ")[:260])
        server = db("GET", f"/programs/{pid}")[1]["program"]
        check(server["revision"] == 3 and "fact(7)" in server["source"],
              "server copy was NOT overwritten (still revision 3, fact(7))")
        check("fact(10)" in page.input_value("#program-source") and page.is_visible("#program-dirty"),
              "my edits are still in the editor, marked unsaved")
        page.screenshot(path=os.path.join(S, "shot-2-conflict.png"))
        page.get_by_role("button", name="Reload server copy (discard my edits)").click()
        expect(page.locator("#program-message")).to_contain_text("revision 3")
        check("fact(7)" in page.input_value("#program-source") and not page.is_visible("#program-dirty"),
              "reloaded server copy: fact(7), no unsaved marker")
        check(page.input_value("#program-description") == "edited in another tab",
              "reloaded description from the other client")

        # stale delete
        db("PUT", f"/programs/{pid}", {"name": "factorial", "source": FACT.format(n=7)}, '"3"')
        page.click("#program-delete")
        expect(page.locator("#program-conflict")).to_contain_text("Not deleted")
        check(db("GET", f"/programs/{pid}")[0] == 200, "stale delete did not delete the program")
        page.get_by_role("button", name="Reload server copy (discard my edits)").click()
        expect(page.locator("#program-meta")).to_contain_text("revision 4")

        # ------------------------------------------------------------ flow 3
        step("Flow 3: collection with add / edit / delete cases, reload")
        page.click("#tab-btn-collections")
        page.fill("#collection-new-name", "arithmetic")
        page.click("#collection-create button")
        expect(page.locator("#collection-heading")).to_have_text("arithmetic")

        def add_case(name, source, kind, value=""):
            page.click("#case-new")
            page.fill("#case-name", name)
            page.fill("#case-source", source)
            page.select_option("#case-kind", kind)
            if kind == "value":
                page.fill("#case-value", value)
            page.click("#case-save")
            expect(page.locator("#collection-message")).to_contain_text(f'Added case "{name}"')

        add_case("answer", "20 + 22", "value", "42")
        add_case("slow fib", FIB, "value", "832040")
        # copy a program's source into a case (a snapshot)
        page.click("#case-new")
        page.select_option("#case-from-program", label="factorial")
        expect(page.locator("#case-source")).to_have_value(FACT.format(n=7))
        page.fill("#case-name", "fact 7")
        page.fill("#case-value", "5040")
        page.click("#case-save")
        expect(page.locator("#collection-message")).to_contain_text('Added case "fact 7"')
        add_case("bad add", "1 + true", "type")
        add_case("broken if", "if then", "syntax")
        add_case("wrong value", "2 + 2", "value", "5")
        add_case("divide by zero", "1 / 0", "value", "0")
        add_case("expects syntax, is type", "x + 1", "syntax")
        add_case("temp", "0", "value", "0")
        expect(page.locator("#collection-meta")).to_contain_text("revision 10")

        # edit a case in place
        row = page.locator("#case-rows tr", has_text="answer")
        row.get_by_role("button", name="Edit").click()
        page.fill("#case-name", "answer 42")
        check(page.is_visible("#case-dirty"), "case editor shows '● Unsaved case'")
        check(page.is_visible("#tab-btn-collections .dot"), "Collections tab shows the unsaved dot")
        page.click("#case-save")
        expect(page.locator("#collection-message")).to_contain_text('Saved case "answer 42"')
        names = page.locator("#case-rows tr td:nth-child(2)").all_inner_texts()
        check(names[0] == "answer 42", f"edited case kept its position ({names[0]!r} first)")

        # delete a case
        page.locator("#case-rows tr", has_text="temp").get_by_role("button", name="Delete").click()
        expect(page.locator("#collection-message")).to_contain_text('Deleted case "temp"')
        names = page.locator("#case-rows tr td:nth-child(2)").all_inner_texts()
        print("       cases now:", names)
        check("temp" not in names and len(names) == 8, "deleted case is gone, 8 remain in order")

        # change by another client, then reload from service
        cid = db("GET", "/collections")[1]["items"][0]["id"]
        rev = db("GET", f"/collections/{cid}")[1]["collection"]["revision"]
        db("POST", f"/collections/{cid}/cases", {"name": "added elsewhere", "source": "6 * 7",
                                                  "expected": {"kind": "value", "value": "42"}},
           f'"{rev}"')
        page.click("#collection-reload")
        expect(page.locator("#case-rows")).to_contain_text("added elsewhere")
        check("revision 13" in page.inner_text("#collection-meta"), "reload shows revision 13")

        # collection conflict: another client changes it, we try to add a case
        db("PUT", f"/collections/{cid}", {"name": "arithmetic", "description": "touched"}, '"13"')
        page.click("#case-new")
        page.fill("#case-name", "late")
        page.fill("#case-source", "1")
        page.fill("#case-value", "1")
        page.click("#case-save")
        expect(page.locator("#collection-conflict")).to_contain_text("changed elsewhere")
        print("       collection conflict:", page.inner_text("#collection-conflict").replace("\n", " | ")[:220])
        server = db("GET", f"/collections/{cid}")[1]["collection"]
        check(all(c["name"] != "late" for c in server["cases"]), "conflicting case add was not applied")
        page.get_by_role("button", name="Reload collection from service").click()
        expect(page.locator("#collection-meta")).to_contain_text("revision 14")

        # ------------------------------------------------------------ flow 4
        step("Flow 4: run the collection against real LAMBDA3")
        page.click("#run-start")
        expect(page.locator("#run-progress")).to_contain_text("slow fib", timeout=10000)
        # while fib runs, edit a case that has NOT run yet, and save it
        page.locator("#case-rows tr", has_text="wrong value").get_by_role("button", name="Edit").click()
        page.fill("#case-source", "2 + 3")  # would now pass if it were re-read
        page.click("#case-save")
        expect(page.locator("#collection-message")).to_contain_text('Saved case "wrong value"')
        # and a case that already ran
        page.locator("#case-rows tr", has_text="answer 42").get_by_role("button", name="Edit").click()
        page.fill("#case-source", "6 * 7")
        page.click("#case-save")
        expect(page.locator("#run-progress")).to_contain_text("finished", timeout=30000)
        print("       progress:", page.inner_text("#run-progress"))
        print("       summary: ", page.inner_text("#run-summary"))
        results = page.locator("#run-results li")
        for i in range(results.count()):
            print("       -", results.nth(i).inner_text().split("\nSource sent")[0].replace("\n", " | "))
        text = page.inner_text("#run-results")
        check(results.count() == 9, "all 9 cases produced a result")
        wrong = page.locator("#run-results li", has_text="wrong value")
        check("FAIL" in wrong.inner_text() and "edited after the run" in wrong.inner_text(),
              "'wrong value' judged on the 2 + 2 it was sent, and flagged as edited since")
        wrong.locator("summary").click()
        check("2 + 2" in wrong.locator("pre").inner_text(), "its result shows the source actually sent (2 + 2)")
        check("runtime error (division_by_zero)" in text, "runtime error is explained, not just 'fail'")
        check("timed out after 5 s on the LAMBDA3 server" in text, "timeout is explained")
        badges = page.locator("#case-rows tr", has_text="answer 42").locator(".badge").inner_text()
        check(badges == "OUTDATED", f"table marks the edited, already-run case as outdated ({badges})")
        page.screenshot(path=os.path.join(S, "shot-3-run.png"), full_page=True)

        step("Flow 4b: LAMBDA3 down -> every case still reported, with the reason")
        stop(8000)
        page.click("#run-start")
        expect(page.locator("#run-results li").first).to_contain_text("NOT RUN", timeout=30000)
        expect(page.locator("#run-progress")).to_contain_text("finished", timeout=30000)
        print("       summary:", page.inner_text("#run-summary"))
        first = page.locator("#run-results li").first.inner_text().split("\nSource")[0]
        print("       first result:", first.replace("\n", " | "))
        check(page.locator("#run-results li").count() == 9, "all 9 cases reported although LAMBDA3 is down")
        check("LAMBDA3 service is not running" in page.inner_text("#run-results"),
              "reason says LAMBDA3 is not running")
        expect(page.locator("#pill-lambda")).to_have_text("LAMBDA3: not reachable", timeout=8000)
        start(A07, "server.py", 8000, "lambda3-restart.log")

        # ------------------------------------------------------------ flow 5
        step("Flow 5: unsaved edits + database service stops")
        page.click("#tab-btn-programs")
        page.locator("#program-list button", has_text="answer").click()
        page.fill("#program-source", "40 + 2")
        stop(8001)
        expect(page.locator("#service-banner")).to_be_visible(timeout=8000)
        print("       banner:", page.inner_text("#service-banner"))
        check(page.inner_text("#pill-db") == "Database: not reachable", "database pill turns red")
        page.click("#program-save")
        expect(page.locator("#program-message")).to_contain_text("still in the editor")
        print("       save while down:", page.inner_text("#program-message"))
        check(page.input_value("#program-source") == "40 + 2" and page.is_visible("#program-dirty"),
              "edit kept and still marked unsaved while the database is down")
        page.screenshot(path=os.path.join(S, "shot-4-db-down.png"))

        start(A09, "server.py", 8001, "db-restart.log")
        expect(page.locator("#service-banner")).to_contain_text("reachable again", timeout=8000)
        print("       banner:", page.inner_text("#service-banner"))
        check(page.locator("#program-list li").count() == 0, "program list is empty after the restart")
        page.click("#program-save")
        expect(page.locator("#program-conflict")).to_contain_text("no longer exists")
        page.get_by_role("button", name="Save as a new program").click()
        expect(page.locator("#program-message")).to_contain_text("Saved as revision 1")
        check(db("GET", "/programs")[1]["items"][0]["source"] == "40 + 2",
              "unsaved edit survived the restart and was saved as a new program")

        step("Browser console")
        unexpected = [e for e in console_errors
                      if "Failed to load resource" not in e]  # expected 4xx/502 network noise
        print("       console errors (excluding expected HTTP error noise):", unexpected or "none")
        check(not unexpected, "no JavaScript errors in the console")
        browser.close()

    print(f"\nscreenshots and logs: {S}")
    print(f"{len(failures)} failed check(s)")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
