// What somebody without the host link sees on a screen that needs it: where the link is, and a place to paste it.
import { admin, call } from "./api.js";
import { clear, el } from "./ui.js";

// The whole link or only the key in it.
export function keyIn(text) {
  const value = String(text || "").trim();
  const at = value.indexOf("#admin=");
  return (at < 0 ? value : value.slice(at + "#admin=".length)).trim();
}

function hostForm(done) {
  const input = el("input", { type: "password", class: "mono", autocomplete: "off", spellcheck: "false", "aria-label": "Host link" });
  const problem = el("p", { class: "s-problem", role: "alert", hidden: true });
  const button = el("button", { type: "submit", class: "primary" }, "Use this link");
  const say = (text) => { problem.textContent = text; problem.hidden = !text; };
  return el("form", {
    class: "stack",
    onsubmit: async (event) => {
      event.preventDefault();
      const key = keyIn(input.value);
      if (!/^[\x21-\x7e]+$/.test(key)) return say("Paste the host link first. It has #admin= in it.");
      say("");
      button.disabled = true;
      try {
        await call("GET", "/api/models", undefined, key); // only the right key may read the model book
      } catch (error) {
        button.disabled = false;
        return say(error.status === 403 ? "This link does not fit this server. Copy the whole link and try again." : error.message);
      }
      admin.take(key);
      done();
    },
  }, input, problem, el("div", { class: "row" }, button, el("a", { class: "btn", href: "#/" }, "Back to the start menu")));
}

export function hostOnly(root, isHost, what, then = "") {
  if (isHost) return false;
  clear(root);
  root.appendChild(el("main", { class: "panel stack" },
    el("h1", { tabindex: -1 }, "Are you the host?"),
    el("p", {}, `${what} the host link once in this browser. It is the address with #admin= in it that the server prints when it starts.`),
    hostForm(() => {
      if (then) history.replaceState(null, "", then);
      location.reload();
    }),
    el("p", { class: "dim" }, "Not the host? Ask the person who runs this server to start a game and give you the room code."),
  ));
  root.querySelector("h1")?.focus?.();
  return true;
}
