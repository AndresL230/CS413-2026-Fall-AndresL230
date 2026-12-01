// Studio-level integration demo (spec Task 4, item 9), driven by test_09.
//
// It uses the studio's own browser modules, unchanged: the storage adapter
// (storage.js), the LAMBDA3 adapter (lambda3.js) and the test runner
// (testing.js). It talks to them through the studio server, exactly like the
// browser page does. The only difference from the browser is that fetch is
// given the studio's absolute base URL, because Node has no page origin.
//
//   node tests/studio_demo.mjs http://127.0.0.1:<studio port>
//
// Prints one JSON report on stdout; test_09 checks it.

import { StorageAdapter } from "../studio/static/storage.js";
import { Lambda3Adapter } from "../studio/static/lambda3.js";
import { runCases, summarize } from "../studio/static/testing.js";

const base = process.argv[2];
if (!base) throw new Error("usage: node studio_demo.mjs <studio base url>");
const fetchAt = (url, options) => fetch(new URL(url, base), options);

// Each "session" is a fresh adapter, like a new browser tab or a reload.
const newSession = () => ({
  storage: new StorageAdapter({ fetch: fetchAt }),
  lambda3: new Lambda3Adapter({ fetch: fetchAt }),
});

const FACT = "let fact : sint -> sint =\n" +
  "  fix fact(n: sint): sint =>\n" +
  "    if n <= 1 then 1 else n * fact(n - 1)\n" +
  "in fact(6) end";
const TYPE_ERROR_SOURCE = "1 + true";

const report = {};

// --- 1. save a program, then reload it in a later session -----------------
{
  const { storage } = newSession();
  const created = await storage.createProgram({
    name: "factorial", source: FACT.replace("fact(6)", "fact(5)"), description: "item 9 demo",
  });
  // Edit and save, as the editor does (If-Match = the revision it loaded).
  const saved = await storage.saveProgram(created.id, created.revision, {
    name: "factorial", source: FACT, description: "item 9 demo",
  });
  report.saved = { id: saved.id, revision: saved.revision, createdRevision: created.revision };
}
{
  const { storage } = newSession(); // a later browser session
  const listed = await storage.listPrograms();
  const entry = listed.find((p) => p.name === "factorial");
  const reloaded = await storage.getProgram(entry.id);
  report.reloaded = {
    id: reloaded.id, revision: reloaded.revision,
    sourceMatches: reloaded.source === FACT, description: reloaded.description,
  };
}

// --- 2. create a collection with an expected value and an expected type error
let collectionId;
{
  const { storage } = newSession();
  const program = await storage.getProgram(report.reloaded.id);
  let c = await storage.createCollection({ name: "item 9 demo", description: "one value, one type error" });
  // The value case is a snapshot of the saved program's source.
  c = await storage.addCase(c.id, c.revision, {
    name: "factorial of 6", source: program.source, expected: { kind: "value", value: "720" },
  });
  c = await storage.addCase(c.id, c.revision, {
    name: "bool plus int", source: TYPE_ERROR_SOURCE, expected: { kind: "error", category: "type" },
  });
  collectionId = c.id;
}

// --- 3. reload the collection and run it through the real LAMBDA3 service --
{
  const { storage, lambda3 } = newSession();
  const collection = await storage.getCollection(collectionId);
  report.collection = {
    id: collection.id, revision: collection.revision,
    cases: collection.cases.map((c) => ({ id: c.id, name: c.name, expected: c.expected })),
  };
  const results = await runCases(collection.cases, (source, opts) => lambda3.interpret(source, opts));
  report.results = results.map((r) => ({
    caseId: r.caseId, caseName: r.caseName, verdict: r.verdict, reason: r.reason,
    outcome: r.outcome, source: r.source,
  }));
  report.summary = summarize(results);
}

console.log(JSON.stringify(report));
