// Presentation video: rendered into the studio's popup and the /presentation
// page from the single URL in site-config.js.

import { h } from "./dom.js";
import { PRESENTATION_URL } from "./site-config.js";

// Turn a share URL into something a page can embed. Returns
// { kind: "iframe" | "video" | "link" | "none", src }.
export function embedFor(raw) {
  const value = (raw || "").trim();
  if (!value) return { kind: "none", src: "" };
  let url;
  try {
    url = new URL(value);
  } catch {
    return { kind: "none", src: "" };
  }
  if (url.protocol === "http:") return { kind: "link", src: url.href }; // never embed plain HTTP
  if (url.protocol !== "https:") return { kind: "none", src: "" };        // javascript:, data:, ...
  const host = url.hostname.replace(/^www\./, "");
  const id = (s) => (/^[A-Za-z0-9_-]+$/.test(s || "") ? s : null);
  if (host === "youtube.com" || host === "m.youtube.com") {
    const v = id(url.searchParams.get("v")) || id(url.pathname.match(/^\/(?:embed|shorts|live)\/([^/]+)/)?.[1]);
    if (v) return { kind: "iframe", src: `https://www.youtube-nocookie.com/embed/${v}` };
  }
  if (host === "youtu.be") {
    const v = id(url.pathname.slice(1));
    if (v) return { kind: "iframe", src: `https://www.youtube-nocookie.com/embed/${v}` };
  }
  if (host === "vimeo.com") {
    const v = url.pathname.match(/^\/(\d+)/)?.[1];
    if (v) return { kind: "iframe", src: `https://player.vimeo.com/video/${v}` };
  }
  if (host === "drive.google.com") {
    const v = id(url.pathname.match(/^\/file\/d\/([^/]+)/)?.[1]);
    if (v) return { kind: "iframe", src: `https://drive.google.com/file/d/${v}/preview` };
  }
  if (/\.(mp4|webm)$/i.test(url.pathname)) return { kind: "video", src: url.href };
  return { kind: "link", src: url.href };
}

// Fill `container` with the player (or a notice) and an "open in a new tab" link.
export function renderPresentation(container, rawUrl = PRESENTATION_URL) {
  const { kind, src } = embedFor(rawUrl);
  const parts = [];
  if (kind === "none") {
    parts.push(h("p", { class: "muted", id: "presentation-empty" },
      "The presentation video is not posted yet."));
  } else {
    if (kind === "iframe") {
      parts.push(h("div", { class: "video-frame" },
        h("iframe", {
          src, title: "LAMBDA-studio presentation video", loading: "lazy",
          allow: "fullscreen; picture-in-picture; encrypted-media",
          allowfullscreen: true, referrerpolicy: "strict-origin-when-cross-origin",
        })));
    } else if (kind === "video") {
      parts.push(h("div", { class: "video-frame" },
        h("video", { src, controls: true, preload: "metadata" })));
    }
    parts.push(h("p", {},
      h("a", { href: src, target: "_blank", rel: "noopener noreferrer", id: "presentation-open" },
        "Open the video in a new tab")));
  }
  container.replaceChildren(...parts);
}
