// Wiring: adapters -> views, tabs, account header and dialogs, service
// health banner, unsaved-edit markers.
//
// Sign-in flow on this page:
//   load -> auth.bootstrap(); not signed in -> /signin.
//   A library request gets 401 -> StorageAdapter awaits auth.requireSignIn()
//   -> the modal dialog below -> on success the request is retried once with
//   the new CSRF token. Nothing navigates, so unsaved edits stay put. If the
//   user picks "Not now", the request fails with an "auth" StorageError that
//   the view shows; the edits are still kept, and "Sign in again" in the
//   header reopens the dialog.

import { $, h } from "./dom.js";
import { AuthAdapter } from "./auth.js";
import { StorageAdapter } from "./storage.js";
import { Lambda3Adapter } from "./lambda3.js";
import { ProgramsView } from "./programs.js";
import { CollectionsView } from "./collections.js";
import { FormFeedback, busy, passwordCounter } from "./authforms.js";
import { renderPresentation } from "./presentation.js";

const HEALTH_EVERY_MS = 5000;

const auth = new AuthAdapter();
const storage = new StorageAdapter({ auth });
const lambda3 = new Lambda3Adapter();

let dbDown = false;
let leaving = false; // the user already agreed to leave (sign out, switch account)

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
    banner("Cannot reach the studio server. Your saved programs and collections are safe in " +
      "its database. Unsaved edits are still in this page, so do not reload it.");
  }
}

function anyDirty() {
  return programs.isDirty() || collections.isDirty();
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

// ------------------------------------------------------------ account header

function renderAccount() {
  const user = auth.currentUser();
  const status = $("account-status");
  $("account-signin").hidden = Boolean(user);
  $("account-password").hidden = !user;
  $("account-signout").hidden = !user;
  if (user) {
    status.replaceChildren("Signed in as ", h("strong", {}, user.username));
  } else if (auth.pageUser) {
    status.replaceChildren("Signed out. This page's work belongs to ",
                           h("strong", {}, auth.pageUser.username), ".");
  } else {
    status.textContent = "Signed out.";
  }
}
auth.onChange(renderAccount);

$("account-signin").addEventListener("click", async () => {
  try {
    await auth.requireSignIn();
  } catch {
    return; // "Not now" again: stay signed out, edits kept
  }
  await Promise.all([programs.refresh(), collections.refresh()]);
});

$("account-signout").addEventListener("click", async () => {
  if (anyDirty() && !window.confirm("You have unsaved changes in this page. Signing out " +
      "discards them. Sign out anyway?")) return;
  try {
    await auth.logout();
  } catch (err) {
    banner(`Sign-out failed: ${err.message}`);
    return;
  }
  leaving = true;
  location.replace("/signin");
});

// ------------------------------------------------ sign-in dialog (on 401)
//
// Policy for a different account: the dialog only signs back in as the
// account this page belongs to. Its username is fixed (read-only), and
// AuthAdapter.reauthenticate() also checks the returned user ID. Otherwise
// edits made as one user could be saved into another user's library by the
// retried request. To use another account the user picks "Switch account",
// which leaves the page (after a warning if anything is unsaved).

function signInDialog({ username, reauthenticate }) {
  const dialog = $("reauth-dialog");
  const form = $("reauth-form");
  const password = $("reauth-password");
  const submit = $("reauth-submit");
  const feedback = new FormFeedback({ general: $("reauth-message"), fields: { password }, submit });
  $("reauth-username").value = username;
  password.value = "";
  feedback.clear();

  return new Promise((resolve) => {
    let pending = false;
    let done = false;

    const finish = (ok) => {
      if (done) return;
      done = true;
      form.removeEventListener("submit", onSubmit);
      dialog.removeEventListener("cancel", onCancel);
      dialog.removeEventListener("close", onClose);
      $("reauth-cancel").removeEventListener("click", onCancel);
      $("reauth-switch").removeEventListener("click", onSwitch);
      password.value = "";
      if (dialog.open) dialog.close();
      resolve(ok);
    };

    async function onSubmit(event) {
      event.preventDefault();
      if (pending || feedback.waiting) return;
      feedback.clear();
      pending = true;
      try {
        await busy(submit, () => reauthenticate(password.value));
        finish(true);
      } catch (err) {
        if (err.kind === "credentials") {
          password.value = "";
          password.focus();
        }
        feedback.show(err);
      } finally {
        pending = false;
      }
    }

    function onCancel(event) {
      event.preventDefault(); // Escape: close through finish(), not on its own
      if (!pending) finish(false);
    }

    // Some browsers close a modal dialog on a second Escape even when the
    // cancel event is prevented. Treat that as "Not now".
    function onClose() {
      finish(false);
    }

    function onSwitch() {
      if (anyDirty() && !window.confirm("Switching account opens the sign-in page, and the " +
          "unsaved changes in this page will be lost. Continue?")) return;
      leaving = true;
      location.assign("/signin");
    }

    form.addEventListener("submit", onSubmit);
    dialog.addEventListener("cancel", onCancel);
    dialog.addEventListener("close", onClose);
    $("reauth-cancel").addEventListener("click", onCancel);
    $("reauth-switch").addEventListener("click", onSwitch);
    dialog.showModal();
    password.focus();
  });
}

// ---------------------------------------------------- change-password dialog

{
  const dialog = $("password-dialog");
  const form = $("password-form");
  const current = $("password-current");
  const next = $("password-new");
  const confirm = $("password-confirm");
  const submit = $("password-submit");
  const feedback = new FormFeedback({
    general: $("password-message"),
    fields: { current_password: current, new_password: next, confirm },
    submit,
  });
  const updateCount = passwordCounter(next, $("password-new-hint"),
    "15–256 characters; spaces and any characters allowed; no composition rules. " +
    "Common passwords and ones built from your username or this app's name are rejected.");

  const clearFields = () => {
    for (const el of [current, next, confirm]) el.value = "";
    updateCount();
    feedback.clear();
  };

  $("account-password").addEventListener("click", () => {
    clearFields();
    $("password-username").value = auth.currentUser()?.username ?? "";
    dialog.showModal();
    current.focus();
  });
  $("password-cancel").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", clearFields);

  confirm.addEventListener("input", () => {
    feedback.fieldError(confirm, !confirm.value || confirm.value === next.value
      ? "" : "The two new passwords do not match.");
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (feedback.waiting) return;
    feedback.clear();
    if (confirm.value !== next.value) {
      feedback.fieldError(confirm, "The two new passwords do not match.");
      confirm.focus();
      return;
    }
    try {
      // On success the adapter already holds the rotated session's new token.
      await busy(submit, () => auth.changePassword(current.value, next.value));
      dialog.close();
      banner("Password changed. Every other browser or device signed in to this account " +
        "was signed out.", "info");
    } catch (err) {
      feedback.show(err);
    }
  });
}

// ------------------------------------------------------------------ health

async function checkHealth() {
  try {
    await storage.health();
    setPill("pill-db", "Database", true);
    if (dbDown) {
      dbDown = false;
      banner("The studio server is reachable again. Saved data was kept. If the server " +
        "restarted, you will be asked to sign in again; your unsaved edits stay in this page.",
        "info");
      await Promise.all([programs.refresh(), collections.refresh()]);
    }
  } catch (err) {
    if (err.unreachable) databaseUnreachable();
  }
  setPill("pill-lambda", "LAMBDA3", await lambda3.health());
}

// -------------------------------------------------------------------- tabs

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
  if (!leaving && anyDirty()) {
    event.preventDefault();
    event.returnValue = ""; // browsers show their own "unsaved changes" text
  }
});

// ------------------------------------------------------------------- start

async function start() {
  let user;
  try {
    user = await auth.bootstrap();
  } catch (err) {
    renderAccount();
    banner(`Cannot check whether you are signed in: ${err.message} Reload the page to try again.`);
    return;
  }
  if (!user) {
    location.replace("/signin");
    return;
  }
  auth.setSignInHandler(signInDialog);
  renderAccount();
  programs.render();
  collections.render();
  await Promise.all([programs.refresh(), collections.refresh(), checkHealth()]);
  setInterval(checkHealth, HEALTH_EVERY_MS);
}

start();

// ---------------------------------------------------------- presentation
// The header link opens the video in a popup on this page, so nothing
// navigates away from unsaved edits. Closing the popup removes the player,
// which stops playback.
$("presentation-link").addEventListener("click", (event) => {
  const dialog = $("presentation-dialog");
  if (typeof dialog.showModal !== "function") return; // fall back to /presentation
  event.preventDefault();
  renderPresentation($("presentation-body"));
  dialog.showModal();
});
$("presentation-close").addEventListener("click", () => $("presentation-dialog").close());
$("presentation-dialog").addEventListener("close", () => $("presentation-body").replaceChildren());
