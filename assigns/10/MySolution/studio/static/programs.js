// Programs tab: list, create, open, edit, save, delete, run.
// Talks to the database only through the storage adapter.

import { $, h, showMessage, formatTime, lockWhile } from "./dom.js";
import { describeOutcome } from "./testing.js";

const EMPTY = { name: "", source: "", description: "" };

export class ProgramsView {
  constructor({ storage, lambda3, onChange, onUnreachable, confirm = (q) => window.confirm(q) }) {
    this.storage = storage;
    this.lambda3 = lambda3;
    this.onChange = onChange;           // dirty state or list changed
    this.onUnreachable = onUnreachable; // database cannot be reached
    this.confirm = confirm;
    this.programs = [];
    this.open = null; // { id: string|null, revision, updated_at, base: {name, source, description} }

    this.f = {
      name: $("program-name"),
      description: $("program-description"),
      source: $("program-source"),
    };
    for (const el of Object.values(this.f)) el.addEventListener("input", () => this.renderDirty());

    $("program-new").addEventListener("click", () => this.newProgram());
    $("program-refresh").addEventListener("click", () => this.refresh());
    $("program-save").addEventListener("click", () => this.save());
    $("program-reload").addEventListener("click", () => this.reloadServerCopy());
    $("program-delete").addEventListener("click", () => this.remove());
    $("program-run").addEventListener("click", () => this.run());
  }

  // ------------------------------------------------------------ state

  fields() {
    return {
      name: this.f.name.value,
      source: this.f.source.value,
      description: this.f.description.value,
    };
  }

  isDirty() {
    if (!this.open) return false;
    const now = this.fields();
    const base = this.open.base;
    return now.name !== base.name || now.source !== base.source ||
      now.description !== base.description;
  }

  // The response of these requests replaces the editor fields (see lockWhile).
  locked(work) {
    return lockWhile(Object.values(this.f), work);
  }

  confirmDiscard() {
    return !this.isDirty() || this.confirm("This program has unsaved changes. Discard them?");
  }

  load(program) {
    this.open = program
      ? { id: program.id, revision: program.revision, updated_at: program.updated_at,
          base: { name: program.name, source: program.source, description: program.description } }
      : { id: null, revision: null, updated_at: null, base: { ...EMPTY } };
    const base = this.open.base;
    this.f.name.value = base.name;
    this.f.description.value = base.description;
    this.f.source.value = base.source;
    this.hideConflict();
    $("program-output").hidden = true;
    this.render();
  }

  handleError(err, action) {
    if (err.unreachable) {
      this.onUnreachable(err);
      showMessage($("program-message"),
        `${action} failed: ${err.message} Your edits are still in the editor.`, "error");
      return;
    }
    showMessage($("program-message"), `${action} failed: ${err.message}`, "error");
  }

  // ---------------------------------------------------------- actions

  async refresh() {
    try {
      this.programs = await this.storage.listPrograms();
      $("program-list-message").textContent =
        this.programs.length ? "" : "No saved programs yet.";
    } catch (err) {
      if (err.unreachable) this.onUnreachable(err);
      $("program-list-message").textContent = `Could not load programs: ${err.message}`;
    }
    this.renderList();
    this.onChange();
  }

  newProgram() {
    if (!this.confirmDiscard()) return;
    this.load(null);
    showMessage($("program-message"), "New program. It is not saved until you press Save.", "info");
    this.f.name.focus();
  }

  async openProgram(id) {
    if (this.open?.id === id) return;
    if (!this.confirmDiscard()) return;
    try {
      this.load(await this.locked(() => this.storage.getProgram(id)));
      showMessage($("program-message"), "");
    } catch (err) {
      if (err.kind === "not_found") {
        await this.refresh();
        $("program-list-message").textContent =
          "That program no longer exists (it was deleted in another tab or browser).";
        return;
      }
      this.handleError(err, "Opening");
    }
  }

  async save() {
    if (!this.open) return;
    const fields = this.fields();
    try {
      const saved = await this.locked(() => this.open.id === null
        ? this.storage.createProgram(fields)
        : this.storage.saveProgram(this.open.id, this.open.revision, fields));
      this.load(saved);
      showMessage($("program-message"), `Saved as revision ${saved.revision}.`);
      await this.refresh();
    } catch (err) {
      if (err.kind === "conflict") return this.showConflict(err, "save");
      if (err.kind === "not_found") return this.showGone();
      this.handleError(err, "Saving");
    }
  }

  async remove() {
    if (!this.open) return;
    if (this.open.id === null) {
      if (this.confirmDiscard()) { this.open = null; this.render(); }
      return;
    }
    if (!this.confirm(`Delete program "${this.open.base.name}"? Test cases copied from it are not affected.`)) return;
    try {
      await this.storage.deleteProgram(this.open.id, this.open.revision);
      this.open = null;
      showMessage($("program-message"), "");
      this.render();
      await this.refresh();
    } catch (err) {
      if (err.kind === "conflict") return this.showConflict(err, "delete");
      if (err.kind === "not_found") return this.showGone();
      this.handleError(err, "Deleting");
    }
  }

  async reloadServerCopy({ force = false } = {}) {
    if (!this.open || this.open.id === null) return;
    if (!force && !this.confirmDiscard()) return;
    try {
      this.load(await this.locked(() => this.storage.getProgram(this.open.id)));
      showMessage($("program-message"), `Loaded the server copy (revision ${this.open.revision}).`, "info");
      await this.refresh();
    } catch (err) {
      if (err.kind === "not_found") return this.showGone();
      this.handleError(err, "Reloading");
    }
  }

  async run() {
    const out = $("program-output");
    out.hidden = false;
    out.textContent = "Running on LAMBDA3…";
    const source = this.fields().source;
    const outcome = await this.lambda3.interpret(source);
    out.textContent = describeOutcome(outcome);
  }

  // ------------------------------------------------ conflict and gone

  async showConflict(err, action) {
    showMessage($("program-message"), "");
    const box = $("program-conflict");
    box.replaceChildren(h("strong", {}, "Not saved: a newer version was saved elsewhere."));
    box.hidden = false;
    let server = null;
    try {
      server = await this.storage.getProgram(this.open.id);
    } catch (e) {
      if (e.kind === "not_found") return this.showGone();
    }
    const newer = server?.revision ?? err.currentRevision;
    box.replaceChildren(
      h("strong", {}, `Not ${action === "save" ? "saved" : "deleted"}: this program was changed in another tab or browser signed in to your account.`),
      h("p", {}, `You were editing revision ${this.open.revision}; the server now has revision ${newer}. ` +
        "Nothing was overwritten. Your edits are still in the editor."),
      server ? h("details", { open: true },
        h("summary", {}, `Server copy (revision ${server.revision}): ${server.name}`),
        h("pre", {}, server.source)) : null,
      h("div", { class: "row" },
        h("button", { type: "button", class: "primary",
                      onclick: () => this.reloadServerCopy({ force: true }) },
          "Reload server copy (discard my edits)"),
        server && action === "save" ? h("button", { type: "button", class: "danger",
                      onclick: () => this.overwrite(server.revision) },
          `Save my edits over revision ${server.revision}`) : null,
        h("button", { type: "button", onclick: () => this.hideConflict() }, "Keep my edits for now")),
    );
  }

  // Explicit choice after seeing the server copy: save the editor's content
  // as the next revision after `revision`. If the program changed yet again
  // in the meantime, this is another 409 and another prompt, never a blind write.
  async overwrite(revision) {
    if (!this.open || this.open.id === null) return;
    this.open = { ...this.open, revision };
    this.hideConflict();
    await this.save();
  }

  showGone() {
    const box = $("program-conflict");
    box.hidden = false;
    box.replaceChildren(
      h("strong", {}, "This program no longer exists on the server."),
      h("p", {}, "It was deleted in another tab or browser signed in to your account. " +
        "Your edits are still in the editor."),
      h("div", { class: "row" },
        h("button", { type: "button", class: "primary", onclick: () => this.saveAsNew() },
          "Save as a new program"),
        h("button", { type: "button", onclick: () => this.hideConflict() }, "Dismiss")),
    );
    this.refresh();
  }

  async saveAsNew() {
    this.open = { ...this.open, id: null, revision: null, updated_at: null };
    this.hideConflict();
    await this.save();
  }

  hideConflict() {
    $("program-conflict").hidden = true;
    $("program-conflict").replaceChildren();
  }

  // ----------------------------------------------------------- render

  render() {
    const open = this.open;
    $("program-empty").hidden = Boolean(open);
    $("program-editor").hidden = !open;
    if (open) {
      $("program-heading").textContent = open.id === null ? "New program" : open.base.name;
      $("program-meta").textContent = open.id === null
        ? "not saved yet"
        : `revision ${open.revision} · saved ${formatTime(open.updated_at)}`;
      $("program-reload").disabled = open.id === null;
    }
    this.renderDirty();
    this.renderList();
  }

  renderDirty() {
    $("program-dirty").hidden = !this.isDirty();
    this.onChange();
  }

  renderList() {
    const list = $("program-list");
    list.replaceChildren(...this.programs.map((p) => h("li", {},
      h("button", {
        type: "button",
        "aria-current": this.open?.id === p.id ? "true" : null,
        onclick: () => this.openProgram(p.id),
      },
      h("span", {}, p.name),
      h("span", { class: "sub" }, `rev ${p.revision} · ${formatTime(p.updated_at)}`)))));
  }
}
