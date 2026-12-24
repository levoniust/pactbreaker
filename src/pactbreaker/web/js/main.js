import { admin } from "./api.js";
import { applyTheme, current as currentTheme } from "./themes.js";
import { start as startTurnbell } from "./turnbell.js";
import { clear, el } from "./ui.js";

applyTheme(currentTheme());
startTurnbell(); // the bell for slow games watches every game of this browser, on every screen

function routeFor(params) {
  if (params.length === 0) return "start";
  if (params[0] === "game" || params[0] === "watch") return "game";
  if (params[0] === "replay" || params[0] === "scores") return "after";
  if (params[0] === "rules") return "guide";
  if (params[0] === "editor") return "editor";
  if (params[0] === "speech") return "speech";
  if (params[0] === "tournaments") return "tournaments";
  if (params[0] === "new" || params[0] === "models" || params[0] === "saves" || params[0] === "join") return "start";
  return null;
}

function takeAdminHash() {
  const hash = location.hash;
  if (!hash.startsWith("#admin=")) return;
  admin.take(hash.slice("#admin=".length));
  history.replaceState(null, "", "#/");
}

function showNotBuilt(container, params) {
  clear(container);
  const panel = el("main", { class: "panel stack" },
    el("h1", { tabindex: -1, class: "not-built-title" }, "Not built yet"),
    el("p", {}, "This part of Pactbreaker is not built yet."),
    el("p", {}, params.length ? `You asked for “${params.join(" / ")}”.` : "Please come back later."),
    el("div", { class: "row" },
      el("a", { class: "btn primary", href: "#/" }, "Go to the start menu"),
    ),
  );
  container.appendChild(panel);
  panel.querySelector(".not-built-title")?.focus?.();
  return { destroy() {} };
}

function showBroken(container, error) {
  console.error(error);
  clear(container);
  container.appendChild(el("main", { class: "panel stack" },
    el("h1", { tabindex: -1 }, "Something went wrong here"),
    el("p", {}, "This screen could not be shown. Your games are safe on the server."),
    el("div", { class: "row" },
      el("button", { type: "button", class: "btn primary", onclick: () => location.reload() }, "Try again"),
      el("a", { class: "btn", href: "#/" }, "Go to the start menu"),
    ),
  ));
  return { destroy() {} };
}

let current = null;
let navigation = 0;

async function navigate(fromHash = false) {
  takeAdminHash();
  const raw = location.hash.replace(/^#\/?/, "");
  const params = raw ? raw.split("/").filter(Boolean).map((part) => {
    try {
      return decodeURIComponent(part);
    } catch {
      return part;
    }
  }) : [];
  if (fromHash && params[0] === "game" && params[1]) {
    try { sessionStorage.removeItem(`pactbreaker.watch-session.${params[1]}`); } catch { /* no session storage: game.js falls back to the stored tokens */ }
  }
  const id = ++navigation;
  if (current && typeof current.destroy === "function") {
    try {
      current.destroy();
    } catch {
      /* a broken screen must not stop navigation */
    }
    current = null;
  }
  const container = document.getElementById("app");
  if (!container) return;
  clear(container);
  window.scrollTo(0, 0);
  const moduleName = routeFor(params);
  if (!moduleName) {
    current = showNotBuilt(container, params);
    return;
  }
  try {
    // Probe first: a missing module must show the friendly page, not a
    // browser console error from a failed dynamic import.
    let probe;
    try {
      probe = await fetch(`/js/${moduleName}.js`);
    } catch { // the network blinked, or this page is being reloaded right now: once more after a moment
      await new Promise((resolve) => setTimeout(resolve, 600));
      if (id !== navigation) return;
      probe = await fetch(`/js/${moduleName}.js`);
    }
    if (id !== navigation) return;
    if (probe.status === 404) {
      current = showNotBuilt(container, params);
      return;
    }
    const loaded = await import(`./${moduleName}.js`);
    if (id !== navigation) return;
    if (!loaded || typeof loaded.show !== "function") throw new Error("no show");
    const result = loaded.show(container, params);
    if (id !== navigation) {
      if (result && typeof result.destroy === "function") {
        try { result.destroy(); } catch { /* ignore */ }
      }
      return;
    }
    current = result && typeof result.destroy === "function" ? result : { destroy() {} };
  } catch (error) {
    if (id !== navigation) return;
    current = showBroken(container, error);
  }
}

window.addEventListener("hashchange", () => navigate(true));

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => navigate(), { once: true });
} else {
  navigate();
}
