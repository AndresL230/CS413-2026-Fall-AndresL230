// Registration page (/register). All requests go through the AuthAdapter.
//
// The server answers every valid registration with the same 202, whether or
// not the username was free (API.md §8.2), so this page never says "created"
// or "taken"; it explains why and sends the user to sign in.

import { AuthAdapter } from "./auth.js";
import { $, FormFeedback, busy, passwordCounter } from "./authforms.js";

const auth = new AuthAdapter();
const form = $("register-form");
const username = $("register-username");
const password = $("register-password");
const confirm = $("register-confirm");
const submit = $("register-submit");
const feedback = new FormFeedback({
  general: $("register-message"),
  fields: { username, password, confirm },
  submit,
});

const updateCount = passwordCounter(password, $("register-password-count"), "");

// The confirmation is checked here only; the server never sees it.
function confirmMatches() {
  const ok = confirm.value === password.value;
  feedback.fieldError(confirm, ok || !confirm.value ? "" : "The two passwords do not match.");
  return ok;
}
confirm.addEventListener("input", confirmMatches);
password.addEventListener("input", () => { if (confirm.value) confirmMatches(); });

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (feedback.waiting) return;
  feedback.clear();
  if (!confirmMatches()) {
    confirm.focus();
    return;
  }
  try {
    const message = await busy(submit, () => auth.register(username.value, password.value));
    password.value = "";
    confirm.value = "";
    updateCount();
    $("register-done-message").textContent = message;
    form.hidden = true;
    $("register-done").hidden = false;
  } catch (err) {
    feedback.show(err);
  }
});

$("register-again").addEventListener("click", () => {
  $("register-done").hidden = true;
  form.hidden = false;
  username.select();
  username.focus();
});

try {
  const user = await auth.bootstrap();
  if (user) {
    const note = $("register-signed-in");
    note.hidden = false;
    note.replaceChildren(
      `You are signed in as “${user.username}”. Creating another account does not sign you out. `,
      Object.assign(document.createElement("a"), { href: "/", textContent: "Back to the studio" }),
      ".");
  }
  username.focus();
} catch (err) {
  feedback.general(err.message);
}
