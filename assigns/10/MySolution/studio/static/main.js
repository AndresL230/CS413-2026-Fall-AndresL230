// Wiring: adapters -> views, tabs, service health banner, unsaved-edit markers.

import { $ } from "./dom.js";
import { StorageAdapter } from "./storage.js";
import { Lambda3Adapter } from "./lambda3.js";
import { ProgramsView } from "./programs.js";
import { CollectionsView } from "./collections.js";

const HEALTH_EVERY_MS = 5000;

const storage = new StorageAdapter();
const lambda3 = new Lambda3Adapter();

let dbDown = false;

function banner(text, tone = "error") {
  const el = $("service-banner");
  el.hidden = !text;
  el.textContent = text || "";
  el.dataset.tone = tone;
}

function setPill(id, label, up) {
  const el = $(id);
  el.dataset.state = up ? "up" : "down";
  el.textContent = `${label}: ${up ? "connected" : "not reachable"}`;
}

function databaseUnreachable() {
  setPill("pill-db", "Database", false);
  if (!dbDown) {
    dbDown = true;
    banner("Cannot reach the database service. If it has stopped, every saved program and " +
      "test collection is gone: it keeps data only in memory. Unsaved edits are still in " +
      "this page, so do not reload it.");
  }
}

function onChange() {
  const programsDirty = programs.isDirty();
  const collectionsDirty = collections.isDirty();
  $("tab-btn-programs").querySelector(".dot").hidden = !programsDirty;
  $("tab-btn-collections").querySelector(".dot").hidden = !collectionsDirty;
  document.title = (programsDirty || collectionsDirty ? "● " : "") + "LAMBDA Studio";
}

const programs = new ProgramsView({
  storage, lambda3, onChange: () => onChange(), onUnreachable: databaseUnreachable,
});
const collections = new CollectionsView({
  storage, lambda3, getPrograms: () => programs.programs,
  onChange: () => onChange(), onUnreachable: databaseUnreachable,
});

async function checkHealth() {
  try {
    await storage.health();
    setPill("pill-db", "Database", true);
    if (dbDown) {
      dbDown = false;
      banner("The database service is reachable again. If it was restarted, it started " +
        "empty and everything saved before is gone. The lists below were refreshed.", "info");
      await Promise.all([programs.refresh(), collections.refresh()]);
    }
  } catch (err) {
    if (err.unreachable) databaseUnreachable();
  }
  setPill("pill-lambda", "LAMBDA3", await lambda3.health());
}

function selectTab(name) {
  for (const tab of ["programs", "collections"]) {
    const on = tab === name;
    $(`tab-btn-${tab}`).setAttribute("aria-selected", String(on));
    $(`tab-${tab}`).hidden = !on;
  }
  if (name === "collections") collections.render(); // refresh the "copy from program" list
}

$("tab-btn-programs").addEventListener("click", () => selectTab("programs"));
$("tab-btn-collections").addEventListener("click", () => selectTab("collections"));

window.addEventListener("beforeunload", (event) => {
  if (programs.isDirty() || collections.isDirty()) {
    event.preventDefault();
    event.returnValue = ""; // browsers show their own "unsaved changes" text
  }
});

programs.render();
collections.render();
await Promise.all([programs.refresh(), collections.refresh(), checkHealth()]);
setInterval(checkHealth, HEALTH_EVERY_MS);
