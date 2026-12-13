"use strict";

class StorageAdapter {
  constructor(base = "") { this.base = base; }
  async request(path, options = {}) {
    let response;
    try {
      response = await fetch(`${this.base}${path}`, {
        ...options,
        headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
      });
    } catch (error) {
      throw new Error(`Database service is unreachable: ${error.message}`);
    }
    if (response.status === 204) return null;
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = body.error || {};
      const error = new Error(detail.message || `Request failed (${response.status}).`);
      error.status = response.status;
      error.code = detail.code;
      error.currentRevision = detail.current_revision;
      throw error;
    }
    return { body, etag: response.headers.get("ETag") };
  }
  async list(path) {
    const items = [];
    let cursor = null;
    do {
      const query = new URLSearchParams({ limit: "100" });
      if (cursor) query.set("cursor", cursor);
      const { body } = await this.request(`${path}?${query}`);
      items.push(...body.items);
      cursor = body.next_cursor;
    } while (cursor);
    return items;
  }
  async programs() { return this.list("/api/v1/programs"); }
  async collections() { return this.list("/api/v1/collections"); }
  async getProgram(id) { return this.request(`/api/v1/programs/${encodeURIComponent(id)}`); }
  async createProgram(payload) { return this.request("/api/v1/programs", { method: "POST", body: JSON.stringify(payload) }); }
  async updateProgram(id, payload, etag) { return this.request(`/api/v1/programs/${encodeURIComponent(id)}`, { method: "PUT", headers: { "If-Match": etag }, body: JSON.stringify(payload) }); }
  async deleteProgram(id, etag) { return this.request(`/api/v1/programs/${encodeURIComponent(id)}`, { method: "DELETE", headers: { "If-Match": etag } }); }
  async getCollection(id) { return this.request(`/api/v1/collections/${encodeURIComponent(id)}`); }
  async createCollection(payload) { return this.request("/api/v1/collections", { method: "POST", body: JSON.stringify(payload) }); }
  async updateCollection(id, payload, etag) { return this.request(`/api/v1/collections/${encodeURIComponent(id)}`, { method: "PUT", headers: { "If-Match": etag }, body: JSON.stringify(payload) }); }
  async addCase(id, payload, etag) { return this.request(`/api/v1/collections/${encodeURIComponent(id)}/cases`, { method: "POST", headers: { "If-Match": etag }, body: JSON.stringify(payload) }); }
  async updateCase(id, caseId, payload, etag) { return this.request(`/api/v1/collections/${encodeURIComponent(id)}/cases/${encodeURIComponent(caseId)}`, { method: "PUT", headers: { "If-Match": etag }, body: JSON.stringify(payload) }); }
  async deleteCase(id, caseId, etag) { return this.request(`/api/v1/collections/${encodeURIComponent(id)}/cases/${encodeURIComponent(caseId)}`, { method: "DELETE", headers: { "If-Match": etag } }); }
}

class Lambda3Client {
  constructor() { this.endpoint = document.querySelector("#lambda-url").value.trim() || "/rpc"; }
  async interpret(source) {
    this.endpoint = document.querySelector("#lambda-url").value.trim() || "/rpc";
    let response;
    try {
      response = await fetch(this.endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", method: "lambda.interpret", params: { source }, id: crypto.randomUUID() }),
      });
    } catch (error) {
      throw new Error(`Could not reach LAMBDA3: ${error.message}. Check the JSON-RPC endpoint URL.`);
    }
    if (!response.ok) throw new Error(`LAMBDA3 transport returned HTTP ${response.status}.`);
    const payload = await response.json();
    if (payload.error) {
      const error = new Error(payload.error.message || "LAMBDA3 rejected this source.");
      error.rpcCode = payload.error.code;
      throw error;
    }
    if (!payload.result || typeof payload.result.value !== "string") throw new Error("LAMBDA3 returned an unexpected interpretation result.");
    return payload.result.value;
  }
}

const api = new StorageAdapter();
const lambda3 = new Lambda3Client();
const state = { program: null, collection: null, etag: null, editingCase: null, dirty: false, caseDirty: false };
const $ = (selector) => document.querySelector(selector);
const message = (text, isError = false) => {
  const box = $("#message"); box.textContent = text; box.classList.toggle("error", isError);
};
const escaped = (value) => String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
const etagOf = (row) => `"${row.revision}"`;

function markDirty() {
  state.dirty = true;
  $("#dirty-badge").classList.remove("hidden");
  $("#editor-kind").textContent = state.program ? "Saved program · edited locally" : "Unsaved draft";
}

function setClean() {
  state.dirty = false;
  $("#dirty-badge").classList.add("hidden");
}

async function refreshLists() {
  try {
    const [programs, collections] = await Promise.all([api.programs(), api.collections()]);
    $("#program-list").innerHTML = programs.length ? programs.map((row) => `
      <div class="record ${state.program?.id === row.id ? "active" : ""}" data-program="${escaped(row.id)}">
        <div><div class="record-name">${escaped(row.name)}</div><div class="record-meta">revision ${row.revision}</div></div>
        <button class="record-delete" data-delete-program="${escaped(row.id)}" title="Delete program" aria-label="Delete ${escaped(row.name)}">×</button>
      </div>`).join("") : '<p class="muted">No programs saved yet.</p>';
    $("#collection-list").innerHTML = collections.length ? collections.map((row) => `
      <div class="record ${state.collection?.id === row.id ? "active" : ""}" data-collection="${escaped(row.id)}">
        <div><div class="record-name">${escaped(row.name)}</div><div class="record-meta">${row.cases.length} cases · rev ${row.revision}</div></div>
      </div>`).join("") : '<p class="muted">No collections saved yet.</p>';
  } catch (error) { message(error.message, true); }
}

function showProgram(row, etag = etagOf(row)) {
  state.program = row; state.etag = etag; setClean();
  $("#editor-kind").textContent = "Saved program";
  $("#editor-heading").textContent = row.name;
  $("#program-name").value = row.name;
  $("#program-description").value = row.description;
  $("#program-source").value = row.source;
  $("#revision-label").textContent = `Revision ${row.revision} · updated ${new Date(row.updated_at).toLocaleString()}`;
  $("#save-program").textContent = "Save changes";
}

function newProgram(skipConfirm = false) {
  if (!skipConfirm && state.dirty && !window.confirm("Discard the unsaved program edits?")) return;
  state.program = null; state.etag = null;
  $("#editor-kind").textContent = "Unsaved draft";
  $("#editor-heading").textContent = "Create a program";
  $("#program-name").value = ""; $("#program-description").value = ""; $("#program-source").value = "";
  $("#revision-label").textContent = "New program"; $("#save-program").textContent = "Save program";
  setClean(); refreshLists();
}

async function loadProgram(id) {
  if (state.dirty && !window.confirm("Discard the unsaved program edits and open another program?")) return;
  try { const result = await api.getProgram(id); showProgram(result.body.program, result.etag); message("Program loaded from the service."); }
  catch (error) { message(error.message, true); }
  await refreshLists();
}

function currentProgramPayload() {
  return { name: $("#program-name").value, description: $("#program-description").value, source: $("#program-source").value };
}

async function saveProgram() {
  try {
    const result = state.program
      ? await api.updateProgram(state.program.id, currentProgramPayload(), state.etag)
      : await api.createProgram(currentProgramPayload());
    showProgram(result.body.program, result.etag);
    message("Program saved."); await refreshLists();
  } catch (error) {
    if (error.code === "revision_conflict") {
      message("This program changed on the server. Your edits are still here; reload the saved copy to continue.", true);
      const reload = document.createElement("button"); reload.className = "secondary"; reload.textContent = "Reload server copy";
      reload.addEventListener("click", () => loadProgram(state.program.id)); $("#message").append(" ", reload);
    } else message(error.message, true);
  }
}

async function removeProgram(id) {
  const row = await api.getProgram(id);
  const discardsEdits = state.program?.id === id && state.dirty;
  const prompt = discardsEdits
    ? `Delete “${row.body.program.name}” and discard its unsaved edits?`
    : `Delete “${row.body.program.name}”?`;
  if (!window.confirm(prompt)) return;
  await api.deleteProgram(id, row.etag);
  if (state.program?.id === id) newProgram(true);
  message("Program deleted."); await refreshLists();
}

function showCollection(row, etag) {
  state.collection = row; state.etag = etag || etagOf(row); state.editingCase = null;
  $("#collection-name").value = row.name;
  $("#collection-dirty").classList.add("hidden");
  $("#collection-heading").textContent = row.name;
  resetCaseForm(); renderCases(); $("#run-results").replaceChildren();
}

function resetCaseForm() {
  state.editingCase = null;
  state.caseDirty = false; $("#case-unsaved").classList.add("hidden");
  $("#case-name").value = ""; $("#case-source").value = "";
  $("#expected-kind").value = "value"; $("#expected-value").value = "";
  $("#add-case").textContent = "Add case"; $("#expected-value-wrap").classList.remove("hidden");
}

function captureCaseDraft() {
  return {
    dirty: state.caseDirty,
    editingCase: state.editingCase,
    name: $("#case-name").value,
    source: $("#case-source").value,
    kind: $("#expected-kind").value,
    value: $("#expected-value").value,
  };
}

function restoreCaseDraft(draft) {
  if (!draft.dirty) return;
  state.editingCase = draft.editingCase;
  state.caseDirty = true;
  $("#case-name").value = draft.name; $("#case-source").value = draft.source;
  $("#expected-kind").value = draft.kind; $("#expected-value").value = draft.value;
  $("#expected-value-wrap").classList.toggle("hidden", draft.kind !== "value");
  $("#case-unsaved").classList.remove("hidden");
  $("#add-case").textContent = draft.editingCase ? "Update case" : "Add case";
}

function renderCases() {
  const row = state.collection;
  if (!row) { $("#case-list").innerHTML = '<p class="muted">Choose a collection or create one to manage cases.</p>'; return; }
  $("#case-list").innerHTML = row.cases.length ? row.cases.map((item) => `
    <div class="case-row"><div><div class="case-title">${escaped(item.name)}</div><div class="case-snippet">${escaped(item.source)} · expects ${escaped(item.expected.kind === "value" ? item.expected.value : `${item.expected.category} error`)}</div></div>
      <span class="record-meta">${escaped(item.id.slice(0, 8))}</span>
      <div class="case-actions"><button data-edit-case="${escaped(item.id)}">Edit</button><button class="delete" data-delete-case="${escaped(item.id)}">Delete</button></div></div>`).join("") : '<p class="muted">This collection has no cases yet.</p>';
}

async function loadCollection(id) {
  const collectionDirty = state.collection ? $("#collection-name").value !== state.collection.name : Boolean($("#collection-name").value);
  if ((collectionDirty || state.caseDirty) && !window.confirm("Discard unsaved collection or case edits?")) return;
  try { const result = await api.getCollection(id); showCollection(result.body.collection, result.etag); message("Collection reloaded from the service."); }
  catch (error) { message(error.message, true); }
  await refreshLists();
}

async function saveCollection() {
  const payload = { name: $("#collection-name").value, description: "" };
  try {
    const caseDraft = captureCaseDraft();
    const result = state.collection
      ? await api.updateCollection(state.collection.id, payload, state.etag)
      : await api.createCollection(payload);
    showCollection(result.body.collection, result.etag);
    restoreCaseDraft(caseDraft);
    message("Collection saved."); await refreshLists();
  } catch (error) {
    if (error.code === "revision_conflict") {
      message("The collection changed on the server. Reload it before editing more cases.", true);
      const reload = document.createElement("button"); reload.className = "secondary"; reload.textContent = "Reload collection";
      reload.addEventListener("click", () => loadCollection(state.collection.id)); $("#message").append(" ", reload);
    } else message(error.message, true);
  }
}

async function addOrUpdateCase() {
  try {
    if (!state.collection) { await saveCollection(); if (!state.collection) return; }
    const wasEditing = Boolean(state.editingCase);
    const kind = $("#expected-kind").value;
    const expected = kind === "value" ? { kind, value: $("#expected-value").value } : { kind: "error", category: kind };
    const payload = { name: $("#case-name").value, source: $("#case-source").value, expected, description: "" };
    const result = state.editingCase
      ? await api.updateCase(state.collection.id, state.editingCase, payload, state.etag)
      : await api.addCase(state.collection.id, payload, state.etag);
    showCollection(result.body.collection, result.etag); message(wasEditing ? "Case updated." : "Case added."); await refreshLists();
  } catch (error) { await showCollectionConflict(error); }
}

async function showCollectionConflict(error) {
  if (error.code === "revision_conflict" && state.collection) {
    message("Collection revision is stale. Reload its server copy before changing cases.", true);
    const button = document.createElement("button"); button.className = "secondary"; button.textContent = "Reload collection";
    button.addEventListener("click", () => loadCollection(state.collection.id)); $("#message").append(" ", button);
  } else message(error.message, true);
}

function editCase(caseId) {
  const row = state.collection?.cases.find((item) => item.id === caseId); if (!row) return;
  state.editingCase = caseId; $("#case-name").value = row.name; $("#case-source").value = row.source;
  $("#expected-kind").value = row.expected.kind === "value" ? "value" : row.expected.category;
  $("#expected-value").value = row.expected.value || ""; $("#expected-value-wrap").classList.toggle("hidden", row.expected.kind !== "value");
  state.caseDirty = false; $("#case-unsaved").classList.add("hidden");
  $("#add-case").textContent = "Update case"; window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
}

async function deleteCase(caseId) {
  try {
    const result = await api.deleteCase(state.collection.id, caseId, state.etag);
    showCollection(result.body.collection, result.etag); message("Case deleted."); await refreshLists();
  } catch (error) { await showCollectionConflict(error); }
}

async function runCollection() {
  if (state.caseDirty || (state.collection && $("#collection-name").value !== state.collection.name)) {
    message("Save or clear the unsaved collection/case edits before running.", true); return;
  }
  if (!state.collection || !state.collection.cases.length) { message("Save or select a collection with at least one test case.", true); return; }
  const snapshots = state.collection.cases.map((item) => structuredClone(item));
  const output = $("#run-results"); output.replaceChildren();
  message(`Running ${snapshots.length} source snapshots through LAMBDA3…`);
  for (const snapshot of snapshots) {
    let actual = null, passed = false, detail = "";
    try {
      actual = await lambda3.interpret(snapshot.source);
      passed = snapshot.expected.kind === "value" && actual === snapshot.expected.value;
      detail = passed ? `Returned ${actual}` : `Expected ${expectedLabel(snapshot.expected)}, got ${actual}`;
    } catch (error) {
      if (snapshot.expected.kind === "error" && error.rpcCode === -32010 && snapshot.expected.category === "syntax") {
        passed = true; detail = "Received expected syntax error";
      } else if (snapshot.expected.kind === "error" && error.rpcCode === -32011 && snapshot.expected.category === "type") {
        passed = true; detail = "Received expected type error";
      } else detail = error.message;
    }
    const item = document.createElement("div"); item.className = `result ${passed ? "pass" : "fail"}`;
    item.innerHTML = `<strong>${passed ? "PASS" : "FAIL"}</strong>${escaped(snapshot.name)} <span class="record-meta">case ${escaped(snapshot.id)}</span><div>${escaped(detail)}</div><div class="case-snippet">Snapshot source: ${escaped(snapshot.source)}</div>`;
    output.append(item);
  }
  const passedCount = output.querySelectorAll(".pass").length;
  message(`Finished: ${passedCount}/${snapshots.length} passed. Results are linked to the case IDs and source snapshots captured before execution.`);
}

function expectedLabel(expected) { return expected.kind === "value" ? `value ${expected.value}` : `${expected.category} error`; }

$("#new-program").addEventListener("click", newProgram);
$("#save-program").addEventListener("click", saveProgram);
$("#new-collection").addEventListener("click", () => {
  const collectionDirty = state.collection ? $("#collection-name").value !== state.collection.name : Boolean($("#collection-name").value);
  if ((collectionDirty || state.caseDirty) && !window.confirm("Discard unsaved collection or case edits?")) return;
  state.collection = null; state.etag = null; $("#collection-name").value = ""; $("#collection-heading").textContent = "New collection";
  $("#collection-dirty").classList.add("hidden"); $("#case-list").innerHTML = '<p class="muted">Save the collection before adding cases.</p>'; resetCaseForm(); $("#run-results").replaceChildren();
});
$("#save-collection").addEventListener("click", saveCollection);
$("#add-case").addEventListener("click", addOrUpdateCase);
$("#run-collection").addEventListener("click", runCollection);
["#program-name", "#program-description", "#program-source"].forEach((selector) => $(selector).addEventListener("input", markDirty));
$("#expected-kind").addEventListener("change", () => $("#expected-value-wrap").classList.toggle("hidden", $("#expected-kind").value !== "value"));
$("#collection-name").addEventListener("input", () => {
  const dirty = state.collection ? $("#collection-name").value !== state.collection.name : Boolean($("#collection-name").value);
  $("#collection-dirty").classList.toggle("hidden", !dirty);
});
["#case-name", "#case-source", "#expected-kind", "#expected-value"].forEach((selector) => ["input", "change"].forEach((eventName) => $(selector).addEventListener(eventName, () => {
  state.caseDirty = true; $("#case-unsaved").classList.remove("hidden");
})));
$("#program-list").addEventListener("click", async (event) => {
  const remove = event.target.closest("[data-delete-program]");
  if (remove) { event.stopPropagation(); try { await removeProgram(remove.dataset.deleteProgram); } catch (error) { message(error.message, true); } return; }
  const row = event.target.closest("[data-program]"); if (row) await loadProgram(row.dataset.program);
});
$("#collection-list").addEventListener("click", (event) => {
  const row = event.target.closest("[data-collection]");
  if (row && (state.dirty ? window.confirm("Your program edits are unsaved. Open this collection anyway?") : true)) loadCollection(row.dataset.collection);
});
$("#case-list").addEventListener("click", (event) => {
  const edit = event.target.closest("[data-edit-case]"); if (edit) editCase(edit.dataset.editCase);
  const remove = event.target.closest("[data-delete-case]"); if (remove) deleteCase(remove.dataset.deleteCase);
});

(async function initialize() {
  try { const response = await fetch("/api/v1/health"); if (!response.ok) throw new Error(); $("#service-status").textContent = "Database service online"; }
  catch { $("#service-status").textContent = "Database service unavailable"; }
  await refreshLists();
})();
