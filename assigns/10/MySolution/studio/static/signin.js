// Sign-in page (/signin). All requests go through the AuthAdapter.

import { AuthAdapter } from "./auth.js";
import { $, FormFeedback, busy } from "./authforms.js";

const auth = new AuthAdapter();
const form = $("signin-form");
const username = $("signin-username");
const password = $("signin-password");
const submit = $("signin-submit");
const feedback = new FormFeedback({
  general: $("signin-message"),
  fields: { username, password },
  submit,
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (feedback.waiting) return;
  feedback.clear();
  try {
    await busy(submit, () => auth.login(username.value, password.value));
    location.replace("/");
  } catch (err) {
    feedback.show(err);
    if (err.kind === "credentials") {
      password.value = "";
      password.focus();
    }
  }
});

try {
  // Gets an anonymous CSRF token, or finds a still-valid session.
  if (await auth.bootstrap()) location.replace("/");
  else username.focus();
} catch (err) {
  feedback.general(err.message);
}
