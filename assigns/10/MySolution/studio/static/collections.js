// Test collections tab: create collections, add/edit/delete cases, reload,
// and run every case against LAMBDA3. Database access only through the
// storage adapter, LAMBDA3 only through the LAMBDA3 adapter.

import { $, h, showMessage, formatTime, lockWhile } from "./dom.js";
import { describeExpected, freshness, runCases, summarize } from "./testing.js";

const EMPTY_CASE = { name: "", source: "", kind: "value", value: "", description: "" };

function caseToForm(c) {
  return {
    name: c.name,
    source: c.source,
    kind: c.expected.kind === "value" ? "value" : c.expected.category,
    value: c.expected.kind === "value" ? c.expected.value : "",
    description: c.description,
  };
}

const VERDICT_TEXT = {
  pass: "PASS", fail: "FAIL", error: "ERROR", timeout: "TIMEOUT",
  environment: "NOT RUN", cancelled: "STOPPED", running: "RUNNING", outdated: "OUTDATED",
};

export class CollectionsView {
  constructor({ storage, lambda3, getPrograms, onChange, onUnreachable,
                confirm = (q) => window.confirm(q) }) {
    this.storage = storage;
    this.lambda3 = lambda3;
    this.getPrograms = getPrograms;
    this.onChange = onChange;
    this.onUnreachable = onUnreachable;
    this.confirm = confirm;

    this.collections = [];
    this.current = null;    // last representation received from the service
    this.caseEditor = null; // { caseId: string|null, base: form fields }
    this.runs = new Map();  // collection id -> run state (results stay tied to case ids)

    this.meta = { name: $("collection-name"), description: $("collection-description") };
    this.cf = {
      name: $("case-name"), source: $("case-source"), kind: $("case-kind"),
      value: $("case-value"), description: $("case-description"),
    };
    for (const el of [...Object.values(this.meta), ...Object.values(this.cf)]) {
      el.addEventListener("input", () => this.renderDirty());
    }
    this.cf.kind.addEventListener("change", () => this.renderCaseKind());

    $("collection-create").addEventListener("submit", (e) => { e.preventDefault(); this.create(); });
    $("collection-refresh").addEventListener("click", () => this.refresh());
    $("collection-save").addEventListener("click", () => this.saveDetails());
    $("collection-reload").addEventListener("click", () => this.reload());
    $("collection-delete").addEventListener("click", () => this.remove());
    $("case-new").addEventListener("click", () => this.editCase(null));
    $("case-save").addEventListener("click", () => this.saveCase());
    $("case-cancel").addEventListener("click", () => this.closeCaseEditor());
    $("case-from-program").addEventListener("change", (e) => this.copyFromProgram(e.target.value));
    $("run-start").addEventListener("click", () => this.run());
    $("run-stop").addEventListener("click", () => this.stopRun());
  }

  // ------------------------------------------------------------ dirty state

  metaDirty() {
    return Boolean(this.current) && (this.meta.name.value !== this.current.name ||
      this.meta.description.value !== this.current.description);
  }

  caseForm() {
    return {
      name: this.cf.name.value, source: this.cf.source.value, kind: this.cf.kind.value,
      value: this.cf.value.value, description: this.cf.description.value,
    };
  }

  caseDirty() {
    if (!this.caseEditor) return false;
    const now = this.caseForm();
    const base = this.caseEditor.base;
    return Object.keys(base).some((k) => {
      if (k === "value" && now.kind !== "value" && base.kind !== "value") return false;
      return now[k] !== base[k];
    });
  }

  isDirty() { return this.metaDirty() || this.caseDirty(); }

  confirmDiscard(what = "This collection") {
    return !this.isDirty() || this.confirm(`${what} has unsaved changes. Discard them?`);
  }

  expectedFromForm(form) {
    return form.kind === "value"
      ? { kind: "value", value: form.value }
      : { kind: "error", category: form.kind };
  }

  // --------------------------------------------------------------- loading

  setCurrent(collection, { keepCaseEditor = false } = {}) {
    this.current = collection;
    if (collection) {
      this.meta.name.value = collection.name;
      this.meta.description.value = collection.description;
    }
    if (!keepCaseEditor) this.caseEditor = null;
    this.hideConflict();
    this.render();
  }

  handleError(err, action) {
    if (err.unreachable) this.onUnreachable(err);
    showMessage($("collection-message"), `${action} failed: ${err.message}` +
      (err.unreachable ? " Unsaved edits are still in the page." : ""), "error");
  }

  async refresh() {
    try {
      this.collections = await this.storage.listCollections();
      $("collection-list-message").textContent =
        this.collections.length ? "" : "No collections yet.";
    } catch (err) {
      if (err.unreachable) this.onUnreachable(err);
      $("collection-list-message").textContent = `Could not load collections: ${err.message}`;
    }
    this.renderList();
    this.onChange();
  }

  async create() {
    const name = $("collection-new-name").value;
    if (!this.confirmDiscard()) return;
    try {
      const created = await this.storage.createCollection({ name });
      $("collection-new-name").value = "";
      this.setCurrent(created);
      showMessage($("collection-message"), `Created collection "${created.name}".`);
      await this.refresh();
    } catch (err) {
      if (err.unreachable) this.onUnreachable(err);
      $("collection-list-message").textContent = `Could not create the collection: ${err.message}`;
    }
  }

  async open(id) {
    if (this.current?.id === id) return;
    if (!this.confirmDiscard()) return;
    try {
      this.setCurrent(await this.locked(() => this.storage.getCollection(id)));
      showMessage($("collection-message"), "");
    } catch (err) {
      if (err.kind === "not_found") {
        await this.refresh();
        $("collection-list-message").textContent =
          "That collection no longer exists (it was deleted in another tab or browser).";
        return;
      }
      this.handleError(err, "Opening");
    }
  }

  async reload({ force = false } = {}) {
    if (!this.current) return;
    if (!force && !this.confirmDiscard()) return;
    try {
      this.setCurrent(await this.locked(() => this.storage.getCollection(this.current.id)));
      showMessage($("collection-message"),
        `Reloaded from the service (revision ${this.current.revision}).`, "info");
      await this.refresh();
    } catch (err) {
      if (err.kind === "not_found") return this.showGone();
      this.handleError(err, "Reloading");
    }
  }

  // ------------------------------------------------------------- mutations

  // The response of these requests replaces the form fields (see lockWhile).
  locked(work) {
    return lockWhile([...Object.values(this.meta), ...Object.values(this.cf)], work);
  }

  // Runs one collection mutation and handles the shared error cases.
  // For a case operation, a 404 can mean the case or the whole collection is
  // gone; ask the service which one instead of reading the error message.
  async mutate(action, fn, { onSuccess, caseOp = false } = {}) {
    try {
      const updated = await this.locked(() => fn(this.current.id, this.current.revision));
      onSuccess?.(updated);
      return true;
    } catch (err) {
      if (err.kind === "conflict") this.showConflict(err, action);
      else if (err.kind === "not_found" && caseOp) await this.whichIsGone(action);
      else if (err.kind === "not_found") this.showGone();
      else this.handleError(err, action);
      return false;
    }
  }

  async whichIsGone(action) {
    try {
      await this.storage.getCollection(this.current.id);
      this.showCaseGone(action);
    } catch (err) {
      if (err.kind === "not_found") this.showGone();
      else this.handleError(err, action);
    }
  }

  async saveDetails() {
    if (!this.current) return;
    const fields = { name: this.meta.name.value, description: this.meta.description.value };
    await this.mutate("Saving details",
      (id, rev) => this.storage.saveCollection(id, rev, fields), {
        onSuccess: (updated) => {
          this.setCurrent(updated, { keepCaseEditor: true });
          showMessage($("collection-message"), `Saved details (revision ${updated.revision}).`);
          this.refresh();
        },
      });
  }

  async remove() {
    if (!this.current) return;
    const n = this.current.cases.length;
    if (!this.confirm(`Delete collection "${this.current.name}" and its ${n} case(s)?`)) return;
    try {
      await this.storage.deleteCollection(this.current.id, this.current.revision);
      this.setCurrent(null);
      await this.refresh();
    } catch (err) {
      if (err.kind === "conflict") return this.showConflict(err, "Deleting");
      if (err.kind === "not_found") return this.showGone();
      this.handleError(err, "Deleting");
    }
  }

  editCase(caseId) {
    if (this.caseDirty() && !this.confirm("The open case has unsaved changes. Discard them?")) return;
    const c = caseId ? this.current.cases.find((x) => x.id === caseId) : null;
    this.caseEditor = { caseId, base: c ? caseToForm(c) : { ...EMPTY_CASE } };
    for (const [k, v] of Object.entries(this.caseEditor.base)) this.cf[k].value = v;
    this.render();
    this.cf.name.focus();
  }

  closeCaseEditor() {
    if (this.caseDirty() && !this.confirm("The open case has unsaved changes. Discard them?")) return;
    this.caseEditor = null;
    this.render();
  }

  async saveCase() {
    if (!this.caseEditor) return;
    const form = this.caseForm();
    const fields = {
      name: form.name,
      source: form.source,
      expected: this.expectedFromForm(form),
      description: form.description,
    };
    const caseId = this.caseEditor.caseId;
    await this.mutate(caseId ? "Saving the case" : "Adding the case",
      (id, rev) => caseId
        ? this.storage.updateCase(id, rev, caseId, fields)
        : this.storage.addCase(id, rev, fields), {
        caseOp: true,
        onSuccess: (updated) => {
          this.caseEditor = null;
          this.setCurrent(updated);
          showMessage($("collection-message"),
            `${caseId ? "Saved" : "Added"} case "${fields.name.trim()}" (collection revision ${updated.revision}).`);
          this.refresh();
        },
      });
  }

  async deleteCase(caseId) {
    const c = this.current.cases.find((x) => x.id === caseId);
    if (!c || !this.confirm(`Delete case "${c.name}"?`)) return;
    await this.mutate("Deleting the case",
      (id, rev) => this.storage.deleteCase(id, rev, caseId), {
        caseOp: true,
        onSuccess: (updated) => {
          const keep = this.caseEditor && this.caseEditor.caseId !== caseId;
          this.setCurrent(updated, { keepCaseEditor: keep });
          showMessage($("collection-message"), `Deleted case "${c.name}".`);
          this.refresh();
        },
      });
  }

  async copyFromProgram(programId) {
    if (!programId) return;
    try {
      const program = await this.storage.getProgram(programId);
      this.cf.source.value = program.source; // a snapshot: later program edits do not change it
      if (!this.cf.name.value.trim()) this.cf.name.value = program.name;
      showMessage($("collection-message"),
        `Copied the source of "${program.name}" (revision ${program.revision}) into the case.`, "info");
    } catch (err) {
      this.handleError(err, "Copying the program");
    }
    $("case-from-program").value = "";
    this.renderDirty();
  }

  // ---------------------------------------------------- conflicts and gone

  showConflict(err, action) {
    showMessage($("collection-message"), "");
    const box = $("collection-conflict");
    box.hidden = false;
    box.replaceChildren(
      h("strong", {}, `${action}: not applied. This collection was changed in another tab or browser signed in to your account.`),
      h("p", {}, `You have revision ${this.current.revision}; the service now has revision ` +
        `${err.currentRevision}. Nothing was overwritten. Reload to see the current cases` +
        (this.isDirty() ? " (this discards your unsaved edits here)." : ".")),
      h("div", { class: "row" },
        h("button", { type: "button", class: "primary", onclick: () => this.reload({ force: true }) },
          "Reload collection from service"),
        h("button", { type: "button", onclick: () => this.hideConflict() }, "Keep my edits for now")),
    );
  }

  showCaseGone(action) {
    const box = $("collection-conflict");
    box.hidden = false;
    box.replaceChildren(
      h("strong", {}, `${action}: that test case no longer exists.`),
      h("p", {}, "It was deleted in another tab or browser. Reload the collection to see its current cases."),
      h("div", { class: "row" },
        h("button", { type: "button", class: "primary", onclick: () => this.reload({ force: true }) },
          "Reload collection from service")),
    );
  }

  showGone() {
    const box = $("collection-conflict");
    box.hidden = false;
    box.replaceChildren(
      h("strong", {}, "This collection no longer exists on the service."),
      h("p", {}, "It was deleted in another tab or browser signed in to your account."),
      h("div", { class: "row" },
        h("button", { type: "button", onclick: () => { this.setCurrent(null); } }, "Close it")),
    );
    this.refresh();
  }

  hideConflict() {
    $("collection-conflict").hidden = true;
    $("collection-conflict").replaceChildren();
  }

  // -------------------------------------------------------------- running

  async run() {
    if (!this.current) return;
    const existing = this.runs.get(this.current.id);
    if (existing?.running) return;

    // Run what is SAVED: fetch the current stored cases first.
    let collection;
    try {
      collection = await this.storage.getCollection(this.current.id);
    } catch (err) {
      if (err.kind === "not_found") return this.showGone();
      return this.handleError(err, "Loading the cases to run");
    }
    if (collection.revision !== this.current.revision) {
      this.setCurrent(collection, { keepCaseEditor: this.caseDirty() });
      showMessage($("collection-message"),
        `The collection had changed on the service; running the saved revision ${collection.revision}.`,
        "info");
    } else if (this.caseDirty()) {
      showMessage($("collection-message"), "Running the saved cases. Your unsaved case edits are not included.", "info");
    }
    if (!collection.cases.length) {
      showMessage($("collection-message"), "This collection has no cases to run.", "info");
      return;
    }

    const state = {
      collectionId: collection.id,
      revision: collection.revision,
      total: collection.cases.length,
      results: [],
      runningCase: null,
      running: true,
      controller: new AbortController(),
    };
    this.runs.set(collection.id, state);
    this.renderRun();

    await runCases(collection.cases,
      (source, opts) => this.lambda3.interpret(source, opts), {
        signal: state.controller.signal,
        onStart: (c) => { state.runningCase = c; this.renderRun(); },
        onResult: (r) => { state.results.push(r); state.runningCase = null; this.renderRun(); },
      });
    state.running = false;
    this.renderRun();
  }

  stopRun() {
    const state = this.current && this.runs.get(this.current.id);
    state?.controller.abort();
  }

  // --------------------------------------------------------------- render

  render() {
    const col = this.current;
    $("collection-empty").hidden = Boolean(col);
    $("collection-view").hidden = !col;
    if (col) {
      $("collection-heading").textContent = col.name;
      $("collection-meta").textContent =
        `revision ${col.revision} · ${col.cases.length} case(s) · saved ${formatTime(col.updated_at)}`;
      this.renderCases();
      this.renderCaseEditor();
      this.renderRun();
    }
    this.renderList();
    this.renderDirty();
  }

  renderDirty() {
    $("collection-dirty").hidden = !this.metaDirty();
    $("case-dirty").hidden = !this.caseDirty();
    this.onChange();
  }

  renderList() {
    $("collection-list").replaceChildren(...this.collections.map((c) => h("li", {},
      h("button", {
        type: "button",
        "aria-current": this.current?.id === c.id ? "true" : null,
        onclick: () => this.open(c.id),
      },
      h("span", {}, c.name),
      h("span", { class: "sub" }, `${c.cases.length} case(s) · rev ${c.revision}`)))));
  }

  lastResultFor(caseRecord) {
    const state = this.runs.get(this.current.id);
    if (!state) return null;
    if (state.runningCase?.id === caseRecord.id) return { verdict: "running", reason: "" };
    const r = state.results.find((x) => x.caseId === caseRecord.id);
    if (!r) return null;
    return freshness(r, [caseRecord]) === "current"
      ? r
      : { verdict: "outdated", reason: "edited after this run" };
  }

  renderCases() {
    const rows = this.current.cases.map((c, i) => {
      const last = this.lastResultFor(c);
      return h("tr", { class: this.caseEditor?.caseId === c.id ? "editing" : null },
        h("td", {}, String(i + 1)),
        h("td", {}, c.name),
        h("td", {}, describeExpected(c.expected)),
        h("td", {}, last ? h("span", { class: "badge", "data-verdict": last.verdict,
                                       title: last.reason }, VERDICT_TEXT[last.verdict]) : "—"),
        h("td", { class: "actions" },
          h("button", { type: "button", class: "small", onclick: () => this.editCase(c.id) }, "Edit"),
          " ",
          h("button", { type: "button", class: "small danger", onclick: () => this.deleteCase(c.id) },
            "Delete")));
    });
    if (!rows.length) {
      rows.push(h("tr", {}, h("td", { colspan: "5", class: "muted" }, "No cases yet.")));
    }
    $("case-rows").replaceChildren(...rows);
  }

  renderCaseKind() {
    $("case-value-label").hidden = this.cf.kind.value !== "value";
    this.renderDirty();
  }

  renderCaseEditor() {
    const ed = this.caseEditor;
    $("case-editor").hidden = !ed;
    $("case-new").disabled = Boolean(ed && ed.caseId === null);
    if (!ed) return;
    const editing = ed.caseId && this.current.cases.find((c) => c.id === ed.caseId);
    $("case-editor-title").textContent = editing ? `Edit case "${editing.name}"` : "New case";
    $("case-save").textContent = editing ? "Save case" : "Add case";
    const select = $("case-from-program");
    select.replaceChildren(h("option", { value: "" }, "—"),
      ...this.getPrograms().map((p) => h("option", { value: p.id }, p.name)));
    this.renderCaseKind();
  }

  renderRun() {
    if (!this.current) return;
    const state = this.runs.get(this.current.id);
    $("run-start").disabled = Boolean(state?.running);
    $("run-stop").disabled = !state?.running;
    const progress = $("run-progress");
    const summary = $("run-summary");
    const list = $("run-results");
    this.renderCases();
    if (!state) {
      progress.textContent = "";
      summary.hidden = true;
      list.replaceChildren();
      return;
    }

    const done = state.results.length;
    progress.textContent = state.running
      ? `Running ${Math.min(done + 1, state.total)} of ${state.total}` +
        (state.runningCase ? `: ${state.runningCase.name}` : "") + "…"
      : `Run of revision ${state.revision} finished: ${done} of ${state.total} case(s).`;

    const s = summarize(state.results);
    summary.hidden = done === 0;
    summary.textContent = [
      `${s.pass} passed`, `${s.fail} failed`,
      s.error && `${s.error} runtime/rejected`, s.timeout && `${s.timeout} timed out`,
      s.environment && `${s.environment} could not run`, s.cancelled && `${s.cancelled} stopped`,
    ].filter(Boolean).join(" · ");

    list.replaceChildren(...state.results.map((r) => {
      const fresh = freshness(r, this.current.cases);
      return h("li", {},
        h("div", { class: "head-line" },
          h("span", { class: "badge", "data-verdict": r.verdict }, VERDICT_TEXT[r.verdict]),
          h("strong", {}, r.caseName),
          h("span", { class: "muted small" }, `expected ${describeExpected(r.expected)}`)),
        h("span", {}, r.reason),
        fresh === "edited" ? h("span", { class: "stale" },
          "This case was edited after the run. This result is for the source shown below, not the current one.") : null,
        fresh === "deleted" ? h("span", { class: "stale" },
          "This case has been deleted since the run.") : null,
        h("details", {}, h("summary", {}, "Source sent to LAMBDA3"), h("pre", {}, r.source)));
    }));
  }
}
