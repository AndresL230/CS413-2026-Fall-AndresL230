// Form helpers shared by the sign-in page, the registration page, and the
// studio's sign-in and change-password dialogs. DOM only: no requests. The
// requests go through the AuthAdapter (auth.js).
//
// Markup convention: an input with id X may have a hint element `X-hint` and
// an error element `X-error`; its aria-describedby names both.

import { describeWait } from "./http.js";

export const $ = (id) => document.getElementById(id);

// Password length as the server counts it: code points after NFC (API.md §5.2).
export function codePoints(text) {
  return [...text.normalize("NFC")].length;
}

export const USERNAME_RULE = /^[A-Za-z0-9][A-Za-z0-9_-]{2,31}$/;
export const PASSWORD_MIN = 15;
export const PASSWORD_MAX = 256;

// Text for a 400 invalid_request that names a field (API.md §16.1 problems).
export function problemText(err) {
  const d = err.details || {};
  switch (d.problem) {
    case "required":
      return "This field is required.";
    case "type":
      return "Enter text in this field.";
    case "invalid_format":
      return "Use 3–32 letters, digits, underscores, or hyphens, starting with a letter or digit.";
    case "too_short":
      return `Use at least ${d.min ?? PASSWORD_MIN} characters` +
        (Number.isInteger(d.actual) ? ` (this one has ${d.actual}).` : ".");
    case "too_long":
      return `Use at most ${d.max ?? PASSWORD_MAX} characters` +
        (Number.isInteger(d.actual) ? ` (this one has ${d.actual}).` : ".");
    case "invalid_characters":
      return "This password contains a character that cannot be used (a NUL character or a " +
        "broken Unicode character). Remove it and try again.";
    case "blocklisted":
      return (err.serverMessage ? capitalize(err.serverMessage) : "This password is too common " +
        "or too easy to guess from your username or this app") +
        (err.serverMessage && /[.!]$/.test(err.serverMessage) ? "" : ".");
    case "incorrect":
      return "The current password is incorrect.";
    default:
      return err.serverMessage ? capitalize(err.serverMessage) : err.message;
  }
}

function capitalize(text) {
  return text ? text[0].toUpperCase() + text.slice(1) : text;
}

// Shows errors for one form: per-field messages next to the inputs, and a
// general message area for everything else (including 429 with a countdown).
export class FormFeedback {
  // fields: { <server field name>: <input element> }
  constructor({ general, fields = {}, submit = null }) {
    this.generalEl = general;
    this.fields = fields;
    this.submit = submit;
    this.countdown = null;
  }

  clear() {
    for (const input of Object.values(this.fields)) this.fieldError(input, "");
    if (!this.countdown) this.general("");
  }

  fieldError(input, text) {
    const el = document.getElementById(`${input.id}-error`);
    if (text) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
    if (!el) return;
    el.textContent = text || "";
    el.hidden = !text;
  }

  general(text, tone = "error") {
    const el = this.generalEl;
    el.textContent = text || "";
    el.dataset.tone = tone;
    el.hidden = !text;
  }

  // Returns true if the error was shown next to a field.
  show(err) {
    const field = err.kind === "invalid" ? err.details?.field : null;
    const input = field ? this.fields[field] : null;
    if (input) {
      this.fieldError(input, problemText(err));
      input.focus();
      return true;
    }
    if (err.kind === "rate_limited") {
      this.rateLimited(err.retryAfter, err.message);
      return false;
    }
    this.general(err.message);
    return false;
  }

  // 429: say how long to wait, count down, and keep the submit button off
  // until then. The server would refuse earlier attempts anyway.
  rateLimited(seconds, fallback) {
    clearInterval(this.countdown);
    this.countdown = null;
    if (!seconds) {
      this.general(fallback);
      return;
    }
    const until = Date.now() + seconds * 1000;
    const tick = () => {
      const left = Math.ceil((until - Date.now()) / 1000);
      if (left <= 0) {
        clearInterval(this.countdown);
        this.countdown = null;
        if (this.submit) this.submit.disabled = false;
        this.general("You can try again now.", "info");
        return;
      }
      if (this.submit) this.submit.disabled = true;
      this.general(`Too many attempts. Try again in ${describeWait(left)}.`);
    };
    tick();
    this.countdown = setInterval(tick, 1000);
  }

  get waiting() {
    return this.countdown !== null;
  }
}

// Disable a submit button while `work` runs.
export async function busy(button, work) {
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  try {
    return await work();
  } finally {
    button.removeAttribute("aria-busy");
    button.disabled = false;
  }
}

// Live "N characters" hint under a new-password field.
export function passwordCounter(input, hintEl, base) {
  const update = () => {
    const n = codePoints(input.value);
    let state = "";
    if (n > 0 && n < PASSWORD_MIN) state = ` Now ${n} — ${PASSWORD_MIN - n} more to go.`;
    else if (n > PASSWORD_MAX) state = ` Now ${n} — too long.`;
    else if (n > 0) state = ` Now ${n}.`;
    hintEl.textContent = (base + state).trim();
  };
  input.addEventListener("input", update);
  update();
  return update;
}
