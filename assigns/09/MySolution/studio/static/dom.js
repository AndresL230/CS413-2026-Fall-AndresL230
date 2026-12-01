// Small DOM helpers. User data is only ever inserted as text, never as HTML.

export const $ = (id) => document.getElementById(id);

export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

export function showMessage(el, text, tone = "ok") {
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.textContent = text;
  el.dataset.tone = tone;
  el.hidden = false;
}

// Make form fields read-only while `work` runs. Use it around any request
// whose response is written back into those fields. Otherwise, text typed
// while the request is in flight would be silently replaced by the response.
export async function lockWhile(elements, work) {
  const saved = elements.map((el) => [el, el.readOnly, el.disabled]);
  for (const el of elements) {
    if (el.tagName === "SELECT") el.disabled = true; // selects ignore readOnly
    else el.readOnly = true;
    el.setAttribute("aria-busy", "true");
  }
  try {
    return await work();
  } finally {
    for (const [el, readOnly, disabled] of saved) {
      el.readOnly = readOnly;
      el.disabled = disabled;
      el.removeAttribute("aria-busy");
    }
  }
}

export function formatTime(iso) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}
