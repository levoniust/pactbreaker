let fieldCounter = 0;

const SVG_NS = "http://www.w3.org/2000/svg";

function appendChildren(node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) {
      appendChildren(node, child);
      continue;
    }
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
      continue;
    }
    if (child instanceof Node) node.appendChild(child);
  }
}

function setProps(node, props) {
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || key === "value") continue;
    if (key === "class") {
      node.setAttribute("class", String(value));
    } else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "dataset" && typeof value === "object") {
      for (const [name, item] of Object.entries(value)) {
        node.dataset[name] = String(item);
      }
    } else if (key === "text") {
      node.textContent = String(value);
    } else if (key in node && typeof node[key] !== "function") {
      try {
        node[key] = value;
      } catch {
        node.setAttribute(key, String(value));
      }
    } else {
      node.setAttribute(key, String(value));
    }
  }
}

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  setProps(node, props);
  appendChildren(node, children);
  // last: a <select> needs its options first, a slider its min and max
  if (props && props.value !== null && props.value !== undefined) node.value = props.value;
  return node;
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined) continue;
    if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else {
      node.setAttribute(key, String(value));
    }
  }
  appendChildren(node, children);
  return node;
}

const loadedCss = new Set();

// The style of one part, added once: loadCss("map.css").
/** The same head on every page: the way back on the left, then what this page is. */
export function pageHead(title, { back = "#/", label = "Back", titleClass = null } = {}) {
  return el("div", { class: "page-head" }, el("a", { class: "btn small", href: back }, label),
    el("h1", { tabindex: -1, ...(titleClass ? { class: titleClass } : {}) }, title));
}

/** The page a guest sees where only the host may go. True when it is shown; `what` says who needs the link. */
export function loadCss(name) {
  if (loadedCss.has(name) || document.querySelector(`link[href$="css/${name}"]`)) return;
  loadedCss.add(name);
  document.head.appendChild(el("link", { rel: "stylesheet", href: `/css/${name}` }));
}

export function clear(node) {
  if (!node) return;
  while (node.firstChild) node.removeChild(node.firstChild);
}

export function toast(text, kind = "info") {
  let container = document.getElementById("toasts");
  if (!container) {
    container = el("div", { id: "toasts", "aria-live": "polite", "aria-atomic": "false" });
    document.body.appendChild(container);
  }
  const kinds = ["info", "good", "error"];
  const node = el("div", { class: `toast ${kinds.includes(kind) ? kind : "info"}`, role: "status" }, String(text));
  container.appendChild(node);
  setTimeout(() => node.remove(), kind === "error" ? 8000 : 5000);
  return node;
}

export function dialog({ title, body, buttons } = {}) {
  return new Promise((resolve) => {
    const box = document.createElement("dialog");
    const heading = el("h2", { class: "dialog-title", tabindex: -1 }, title == null ? "" : String(title));
    const bodyNode = el("div", { class: "dialog-body" });
    if (typeof body === "string" || typeof body === "number") {
      bodyNode.textContent = String(body);
    } else {
      appendChildren(bodyNode, [body]);
    }
    const actions = el("div", { class: "dialog-actions" });
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      if (box.open) box.close();
      resolve(value);
    };
    for (const button of buttons || [{ label: "Close", value: null }]) {
      const cls = ["btn"];
      if (button.primary) cls.push("primary");
      if (button.danger) cls.push("danger");
      actions.appendChild(el("button", {
        type: "button",
        class: cls.join(" "),
        onclick: () => finish(button.value),
      }, button.label));
    }
    box.appendChild(heading);
    box.appendChild(bodyNode);
    box.appendChild(actions);
    box.addEventListener("cancel", () => finish(null));
    box.addEventListener("close", () => {
      if (!settled) finish(null);
    });
    box.addEventListener("click", (event) => {
      const rect = box.getBoundingClientRect();
      if (event.target === box &&
        (event.clientX < rect.left || event.clientX > rect.right ||
         event.clientY < rect.top || event.clientY > rect.bottom)) {
        finish(null);
      }
    });
    document.body.appendChild(box);
    try {
      box.showModal();
    } catch {
      box.setAttribute("open", "");
    }
    const primary = actions.querySelector(".primary") || actions.querySelector("button");
    (primary || heading).focus?.();
  });
}

export function confirmDialog(title, text, yes = "Yes", no = "Cancel") {
  return dialog({
    title,
    body: text,
    buttons: [
      { label: no, value: false },
      { label: yes, value: true, primary: true },
    ],
  }).then((value) => value === true);
}

/** A name as the server keeps it: signs nobody can see are no name. */
export function cleanName(value) {
  return String(value || "").replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, "").replace(/\s+/g, " ").trim();
}

/** The name typed last time on this device; anything strange in the storage is no name. */
export function savedName() {
  const name = store.get("pactbreaker.name", "");
  return typeof name === "string" ? cleanName(name).slice(0, 40) : "";
}

export function saveName(value) {
  const name = cleanName(value);
  if (name) store.set("pactbreaker.name", name);
  else store.remove("pactbreaker.name"); // cleared means forgotten
}

export const store = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem(String(key));
      if (raw === null) return fallback;
      try {
        return JSON.parse(raw);
      } catch {
        return raw;
      }
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(String(key), JSON.stringify(value));
    } catch {
      /* storage is best effort */
    }
  },
  remove(key) {
    try {
      localStorage.removeItem(String(key));
    } catch {
      /* storage is best effort */
    }
  },
};

export function field({ label, help, input } = {}) {
  fieldCounter += 1;
  const wrap = el("div", { class: "field" });
  const id = input?.id || `field-${fieldCounter}`;
  if (input) input.id = id;
  const describedBy = [];
  const labelNode = el("label", { for: id }, label == null ? "" : String(label));
  wrap.appendChild(labelNode);
  if (help) {
    const helpId = `${id}-help`;
    describedBy.push(helpId);
    wrap.appendChild(el("p", { class: "help", id: helpId }, String(help)));
  }
  if (input) {
    if (describedBy.length) input.setAttribute("aria-describedby", describedBy.join(" "));
    wrap.appendChild(input);
  }
  return wrap;
}

export function duration(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
  if (seconds < 60) {
    const value = Math.round(seconds);
    return `${value} ${value === 1 ? "second" : "seconds"}`;
  }
  if (seconds < 3600) {
    const value = Math.round(seconds / 60);
    return `about ${value} ${value === 1 ? "minute" : "minutes"}`;
  }
  if (seconds < 86400) {
    const value = Math.round(seconds / 3600);
    return `about ${value} ${value === 1 ? "hour" : "hours"}`;
  }
  const value = Math.round(seconds / 86400);
  return `about ${value} ${value === 1 ? "day" : "days"}`;
}
