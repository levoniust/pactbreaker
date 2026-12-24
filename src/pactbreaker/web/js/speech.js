// js/speech.js — spoken messages (#/speech): turn a speech program on, or off.
//
// The server keeps the address, model, voices and key; GET /api/speech only says
// whether speech is on, so the fields start empty and a saved key is never shown
// again. Saving does not test the speech program: POST /api/speech only checks
// the shape of the settings. There is no server call that plays a test sentence
// from here, so after a save the page says so instead of pretending to listen.
// The sound of a real message is played in a game (js/sound.js, voice).
import { admin, api, ApiError } from "./api.js";
import { clear, el, field, loadCss, toast } from "./ui.js";

const TEST_NOTE = "Saved. There is no listening test on this page yet: the server has no way to play a test sentence here, so you will hear it first when a message is spoken in a game.";

function parseVoices(text) {
  const seen = new Set();
  const voices = [];
  for (const part of String(text || "").split(/[,\n]/)) {
    const name = part.trim();
    if (name && !seen.has(name)) {
      seen.add(name);
      voices.push(name);
    }
  }
  return voices;
}

function plainError(error, fallback) {
  if (error instanceof ApiError) {
    if (error.status === 403) return "Only the person with the admin link can change this.";
    if (error.status === 0) return "The server did not answer. Check the connection and try again.";
    const message = String(error.message || "");
    if (/^url\b/i.test(message) || /address/i.test(message)) {
      return "Please give the address of the speech program, starting with http:// or https://.";
    }
    if (/^model\b/i.test(message)) return "Please give the model name.";
    if (/voices/i.test(message)) return "Please give at least one voice name.";
    if (/key/i.test(message)) return "Please check the key: it must be left empty, or given as one word.";
    if (message) return message;
  }
  return fallback;
}

export function show(container, params) {
  loadCss("speech.css");
  if (!container) return { destroy() {} };
  clear(container);

  const isAdmin = admin.has();
  const root = el("main", { class: "sp-page panel stack stack--loose", "aria-labelledby": "sp-title" });
  container.appendChild(root);

  const heading = el("h1", { id: "sp-title", tabindex: -1 }, "Spoken messages");
  root.appendChild(heading);
  root.appendChild(el("p", { class: "sp-lead" },
    "The AIs' messages are read aloud, every player with a voice of their own."));

  const status = el("p", { class: "sp-status", "aria-live": "polite" }, "Checking whether speech is on…");
  root.appendChild(status);

  const note = el("p", { class: "sp-note", "aria-live": "polite" });
  note.hidden = true;
  root.appendChild(note);

  function showNote(text) {
    note.textContent = text;
    note.hidden = !text;
  }

  if (!isAdmin) {
    root.appendChild(el("p", { class: "sp-admin-note" },
      "Only the person with the admin link can change this. Ask the person who runs this server for the link that starts with #admin=."));
  }

  const urlInput = el("input", {
    type: "url", name: "speech-url", autocomplete: "off", spellcheck: "false",
    disabled: !isAdmin,
  });
  const modelInput = el("input", {
    type: "text", name: "speech-model", autocomplete: "off", spellcheck: "false",
    disabled: !isAdmin,
  });
  const voicesInput = el("textarea", {
    name: "speech-voices", autocomplete: "off", spellcheck: "false", rows: "4",
    disabled: !isAdmin,
  });
  const keyInput = el("input", {
    type: "password", name: "speech-key", autocomplete: "off",
    disabled: !isAdmin,
  });

  const saveButton = el("button", {
    type: "submit", class: "btn primary", disabled: !isAdmin,
  }, "Save and listen");
  const form = el("form", { class: "sp-form", novalidate: "" },
    field({ label: "Address", help: "The address of the speech program. Start it with http:// or https://, and do not add the sound path at the end.", input: urlInput }),
    field({ label: "Model name", help: "The name of the speech model at that address.", input: modelInput }),
    field({ label: "Voices", help: "One voice name per line, or separate the names with commas. The first voice is for the first player, the next for the second player, and so on.", input: voicesInput }),
    field({ label: "Key (optional)", help: "Leave it empty if the speech program needs no key. The key is saved on the server and is never shown again. Leaving it empty here removes any key saved before.", input: keyInput }),
    el("div", { class: "row" }, saveButton),
  );
  root.appendChild(form);

  const offInput = el("input", {
    type: "checkbox", class: "sp-switch", id: "sp-off", disabled: !isAdmin,
    "aria-label": "Off",
  });
  const offText = el("span", { class: "sp-switch-text" }, "Off");
  const offHelp = el("p", { class: "help", id: "sp-off-help" },
    "Turn speech off. To turn it back on, fill in the address above and choose Save and listen.");
  const offRow = el("div", { class: "sp-switch-row" }, offInput, offText, offHelp);
  offInput.setAttribute("aria-describedby", "sp-off-help");
  root.appendChild(el("div", {}, offRow));

  const back = el("p", { class: "row" }, el("a", { class: "btn", href: "#/models" }, "Back to AI models"));
  root.appendChild(back);

  heading.focus?.();

  let saving = false;

  function refreshStatus(on) {
    status.textContent = on ? "Speech is on." : "Speech is off.";
    offInput.checked = !on;
  }

  async function loadStatus() {
    try {
      const answer = await api.speech();
      refreshStatus(Boolean(answer && answer.on));
    } catch (error) {
      status.textContent = "Could not check whether speech is on. " + plainError(error, "The server did not answer.");
    }
  }

  offInput.addEventListener("change", async () => {
    if (!offInput.checked) {
      offInput.checked = true;
      showNote("Speech is off. Fill in the address above and choose Save and listen to turn it back on.");
      return;
    }
    offInput.disabled = true;
    try {
      const answer = await api.setSpeech({ off: true });
      refreshStatus(Boolean(answer && answer.on));
      showNote("");
      toast("Speech is off.", "good");
    } catch (error) {
      offInput.checked = false;
      toast(plainError(error, "Speech could not be turned off."), "error");
    } finally {
      offInput.disabled = !isAdmin;
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving || !isAdmin) return;
    const url = urlInput.value.trim();
    const model = modelInput.value.trim();
    const voices = parseVoices(voicesInput.value);
    const key = keyInput.value;
    const fail = (text, input) => {
      showNote(text);
      toast(text, "error");
      if (input) input.focus?.();
    };
    if (!url) return fail("Please give the address of the speech program.", urlInput);
    if (!/^https?:\/\//i.test(url)) return fail("Please give the address of the speech program, starting with http:// or https://.", urlInput);
    if (/\s/.test(url) || url.includes("?") || url.includes("#") || url.includes("\\")) {
      return fail("Please give a plain address, without spaces, a ? or a #.", urlInput);
    }
    if (!model) return fail("Please give the model name.", modelInput);
    if (!voices.length) return fail("Please give at least one voice name.", voicesInput);
    if (voices.some((voice) => voice.length > 200)) return fail("Please keep each voice name to 200 letters or fewer.", voicesInput);

    saving = true;
    saveButton.disabled = true;
    const body = { url, model, voices };
    if (key) body.key = key;
    try {
      const answer = await api.setSpeech(body);
      keyInput.value = "";
      refreshStatus(Boolean(answer && answer.on));
      showNote(TEST_NOTE);
      toast("Saved. Speech is on.", "good");
    } catch (error) {
      const text = plainError(error, "The speech settings could not be saved.");
      showNote(text);
      toast(text, "error");
    } finally {
      saving = false;
      saveButton.disabled = !isAdmin;
    }
  });

  loadStatus();
  return { destroy() {} };
}
