// js/speech.js — the speech page (#/speech): find the models and voices a
// speech program offers, listen to a voice, then save or switch off.
//
// The server keeps the settings (and the key, never shown again); this page
// only asks it to look and to try one short sentence. Every text from the
// server goes in with textContent through el().

import { admin, api } from "./api.js";
import { clear, confirmDialog, el, field, loadCss, toast } from "./ui.js";

const FIRST_SIX = 6; // voices ticked by themselves when a program lists them

function normalizeAddress(raw) {
  const value = String(raw || "").trim();
  if (!value) return "";
  if (/^https?:\/\//i.test(value)) return value;
  if (/^https?:/i.test(value)) return value.replace(/^(https?):\/*/, "$1://");
  return `http://${value}`;
}

function parseManualVoices(text) {
  const seen = new Set();
  const out = [];
  for (const part of String(text || "").split(/[,\n]+/)) {
    const name = part.trim();
    if (name && !seen.has(name)) {
      seen.add(name);
      out.push(name);
    }
  }
  return out;
}

function needsAdmin(root) {
  if (admin.has()) return false;
  clear(root);
  root.appendChild(el("main", { class: "panel stack" },
    el("h1", { tabindex: -1 }, "This screen needs the admin link"),
    el("p", {}, "Speech needs the admin link. Ask the person who runs this server "
      + "for the link that starts with #admin=."),
    el("div", { class: "row" }, el("a", { class: "btn", href: "#/" }, "Back to the start menu")),
  ));
  root.querySelector("h1")?.focus?.();
  return true;
}

export function show(container, params) {
  loadCss("speech.css");
  if (needsAdmin(container)) return { destroy() {} };

  let destroyed = false;
  let listening = false;
  let audioCtx = null;
  let audioSource = null;

  const root = el("main", { class: "sp-page panel stack" });
  root.appendChild(el("div", { class: "sp-page-head" },
    el("a", { class: "btn small", href: "#/" }, "Back"),
    el("h1", { tabindex: -1 }, "Spoken messages")));
  root.appendChild(el("p", {},
    "The players' messages are read aloud, every player with a voice of their own. "
    + "This needs a speech program on your network; give its address and press Look."));
  container.appendChild(root);

  const status = el("p", { class: "sp-status", role: "status", "aria-live": "polite" });
  const setStatus = (text, busy = false) => {
    if (busy) status.setAttribute("aria-busy", "true");
    else status.removeAttribute("aria-busy");
    status.textContent = text;
  };

  const urlInput = el("input", { type: "text", id: "speech-url", placeholder: "127.0.0.1:1234", "aria-label": "Address of the speech program" });
  // A load that started before the person typed must not replace what they typed.
  let addressTyped = false;
  urlInput.addEventListener("input", () => { addressTyped = true; });
  const lookButton = el("button", { type: "button", class: "primary", onclick: () => void doLook() }, "Look");
  const addressRow = el("div", { class: "sp-address-row" },
    field({ label: "Address of the speech program",
            help: "The computer and the number after the colon are enough, for example 127.0.0.1:8100.",
            input: urlInput }),
    lookButton);
  root.appendChild(addressRow);
  root.appendChild(status);

  // The model: a text field until a look finds models, then a list (one model
  // is chosen by itself), with a way back to typing a name by hand.
  const modelInput = el("input", { type: "text", id: "speech-model", maxlength: 500,
                                    placeholder: "the model name the program uses", "aria-label": "Model" });
  const modelField = field({ label: "Model",
                             help: "The model the program answers with. Press Look and it is found for you.",
                             input: modelInput });
  // nothing to choose yet: the model, the voices and Save come after the first look
  const rest = el("div", { class: "stack", hidden: true });
  root.appendChild(rest);
  rest.appendChild(modelField);
  let modelSelect = null;
  let manualButton = null;

  const showModelInput = () => {
    if (modelSelect) { modelSelect.remove(); modelSelect = null; }
    if (manualButton) { manualButton.remove(); manualButton = null; }
    modelInput.id = "speech-model";
    modelInput.setAttribute("aria-label", "Model");
    modelInput.hidden = false;
  };
  const showModelSelect = (models) => {
    const previous = modelValue().trim();
    if (modelSelect) modelSelect.remove();
    if (manualButton) manualButton.remove();
    modelSelect = el("select", { id: "speech-model", "aria-label": "Model" });
    for (const item of models) modelSelect.appendChild(el("option", { value: item }, item));
    if (models.length === 1 || models.includes(previous)) {
      modelSelect.value = models.length === 1 ? models[0] : previous;
    } else {
      modelSelect.value = models[0];
    }
    modelSelect.addEventListener("change", () => { modelInput.value = modelSelect.value; });
    modelSelect.addEventListener("input", () => { modelInput.value = modelSelect.value; });
    modelField.appendChild(modelSelect);
    // the hidden input must not stay a second labelled "Model"
    modelInput.removeAttribute("id");
    modelInput.removeAttribute("aria-label");
    modelInput.hidden = true;
    manualButton = el("button", {
      type: "button", class: "quiet sp-manual",
      onclick: () => {
        if (modelSelect) modelInput.value = modelSelect.value;
        showModelInput();
        modelInput.focus();
      },
    }, "Type a name myself");
    modelField.appendChild(manualButton);
  };
  const modelValue = () => (modelSelect && !modelSelect.hidden ? modelSelect.value : modelInput.value);

  // The voices: tick boxes with a listen button each, or one text field when
  // the program lists no voices.
  const voicesBox = el("div", { class: "sp-voices", role: "group", "aria-label": "Voice list" });
  const manualInput = el("input", { type: "text", id: "speech-voices", placeholder: "alloy, echo",
                                    "aria-label": "Voices", value: "" });
  const manualField = field({ label: "Voices",
                              help: "The program gave no list of voices. Type the names it uses, separated by commas.",
                              input: manualInput });
  manualField.hidden = true;
  rest.appendChild(el("h2", { class: "sp-voices-title" }, "Voices"));
  rest.appendChild(voicesBox);
  rest.appendChild(manualField);

  const playerLine = el("p", { class: "sp-player-line", role: "status", "aria-live": "polite" });
  rest.appendChild(playerLine);

  function checkedVoices() {
    return [...voicesBox.querySelectorAll('input[type="checkbox"]')]
      .filter((box) => box.checked)
      .map((box) => box.value);
  }
  function updatePlayerLine() {
    const names = manualField.hidden ? checkedVoices() : parseManualVoices(manualInput.value);
    if (names.length >= 2) {
      playerLine.textContent = `Player 1 speaks with ${names[0]}, player 2 with ${names[1]}.`;
    } else if (names.length === 1) {
      playerLine.textContent = `Player 1 speaks with ${names[0]}.`;
    } else {
      playerLine.textContent = "Tick a voice so player 1 can speak.";
    }
  }
  const showVoiceCheckboxes = (names, ticked) => {
    manualField.hidden = true;
    manualInput.value = "";
    clear(voicesBox);
    names.forEach((name, index) => {
      const box = el("input", { type: "checkbox", value: name, checked: index < ticked, "aria-label": name });
      const listen = el("button", {
        type: "button", class: "small sp-listen", "aria-label": `Listen to ${name}`,
        onclick: () => void doListen(name, listen),
      }, "Listen");
      box.addEventListener("change", updatePlayerLine);
      const row = el("div", { class: "sp-voice-row" },
        box,
        el("label", { for: "" }, name),
        listen);
      // the label must point at its box: give the box a stable id for this row
      const id = `speech-voice-${index}`;
      box.id = id;
      row.querySelector("label").setAttribute("for", id);
      voicesBox.appendChild(row);
    });
    updatePlayerLine();
  };
  const showManualVoices = () => {
    clear(voicesBox);
    manualField.hidden = false;
    updatePlayerLine();
  };
  manualInput.addEventListener("input", updatePlayerLine);

  const moreBox = el("details", { class: "sp-more" });
  moreBox.appendChild(el("summary", {}, "More"));
  const keyInput = el("input", { type: "password", id: "speech-key", "aria-label": "Key" });
  const hasKeyNote = el("p", { class: "help" });
  moreBox.appendChild(el("div", { class: "stack stack--tight" },
    field({ label: "Key", help: "Only needed if the program asks for one. "
            + "It is stored on the server and never shown again. "
            + "Leave it empty to keep the saved key for the same address.",
            input: keyInput }),
    hasKeyNote));
  root.appendChild(moreBox);

  const saveButton = el("button", { type: "button", class: "primary", onclick: () => void doSave() }, "Save");
  const offButton = el("button", { type: "button", class: "danger", onclick: () => void doOff() }, "Switch off");
  saveButton.hidden = true;
  offButton.hidden = true;
  root.appendChild(el("div", { class: "row" }, saveButton, offButton));
  const showRest = () => { rest.hidden = false; saveButton.hidden = false; };
  root.querySelector("h1")?.focus?.();

  function stopAudio() {
    if (audioSource) {
      try { audioSource.stop(); } catch { /* already finished */ }
      audioSource = null;
    }
  }

  async function playSound(raw) {
    const AudioCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtor) return;
    try {
      if (!audioCtx) audioCtx = new AudioCtor();
      if (audioCtx.state === "suspended") await audioCtx.resume();
      const buffer = await audioCtx.decodeAudioData(raw);
      stopAudio();
      const source = audioCtx.createBufferSource();
      source.buffer = buffer;
      source.connect(audioCtx.destination);
      audioSource = source;
      source.onended = () => { if (audioSource === source) audioSource = null; };
      source.start();
    } catch {
      // a sound that cannot be decoded is not worth an error: the try itself answered
    }
  }

  async function doListen(voice, button) {
    if (listening) return;
    const address = normalizeAddress(urlInput.value);
    const model = modelValue().trim();
    if (!address || !model) {
      toast("Give the address and the model first, then listen.", "error");
      return;
    }
    listening = true;
    button.disabled = true;
    setStatus("The voice is waking up...", true);
    try {
      const body = { url: address, model, voice };
      const key = keyInput.value.trim();
      if (key) body.key = key;
      const raw = await api.trySpeech(body);
      if (destroyed) return;
      setStatus(`Playing ${voice}.`);
      void playSound(raw);
    } catch (error) {
      if (!destroyed) {
        setStatus(error && error.message ? error.message : "The speech server did not answer.");
        toast(error && error.message ? error.message : "The speech server did not answer.", "error");
      }
    } finally {
      listening = false;
      if (!destroyed) button.disabled = false;
    }
  }

  let looked = false; // a search has begun: what was saved before may load late, but not replace its result

  async function doLook() {
    const address = normalizeAddress(urlInput.value);
    if (!address) {
      setStatus("Give the address of the speech program first.");
      return;
    }
    urlInput.value = address;
    looked = true;
    lookButton.disabled = true;
    setStatus("Looking...", true);
    try {
      const body = { url: address };
      const key = keyInput.value.trim();
      if (key) body.key = key;
      const result = await api.findSpeech(address, key || undefined);
      if (destroyed) return;
      const models = Array.isArray(result && result.models) ? result.models : [];
      const voices = Array.isArray(result && result.voices) ? result.voices : [];
      if (typeof result.url === "string" && result.url) urlInput.value = result.url;
      showRest();
      if (models.length) {
        showModelSelect(models);
      } else {
        showModelInput();
      }
      if (voices.length) {
        showVoiceCheckboxes(voices, Math.min(FIRST_SIX, voices.length));
      } else {
        showManualVoices();
      }
      setStatus(models.length
        ? `Found: ${models.join(", ")}${voices.length ? `, and ${voices.length} voices.` : ", but no list of voices."}`
        : "No models found at this address.");
    } catch (error) {
      if (!destroyed) {
        setStatus(error && error.message ? error.message : "Nothing answers at this address.");
        toast(error && error.message ? error.message : "Nothing answers at this address.", "error");
      }
    } finally {
      if (!destroyed) lookButton.disabled = false;
    }
  }

  async function doSave() {
    const address = normalizeAddress(urlInput.value);
    const model = modelValue().trim();
    const voices = manualField.hidden ? checkedVoices() : parseManualVoices(manualInput.value);
    if (!address) { toast("Give the address of the speech program.", "error"); return; }
    if (!model) { toast("Give the model name.", "error"); return; }
    if (!voices.length) { toast("Tick at least one voice, or type a voice name.", "error"); return; }
    const body = { url: address, model, voices };
    const key = keyInput.value.trim();
    if (key) body.key = key;
    saveButton.disabled = true;
    try {
      await api.setSpeech(body);
      if (destroyed) return;
      offButton.hidden = false;
      toast("Speech is turned on.", "good");
      keyInput.value = "";
      looked = false;
      await loadSaved();
    } catch (error) {
      if (!destroyed) toast(error && error.message ? error.message : "Speech could not be saved.", "error");
    } finally {
      if (!destroyed) saveButton.disabled = false;
    }
  }

  async function doOff() {
    const sure = await confirmDialog("Switch off speech?",
      "Spoken messages will stop until you turn speech on again.", "Switch off", "Keep it");
    if (!sure || destroyed) return;
    offButton.disabled = true;
    try {
      await api.setSpeech({ off: true });
      if (destroyed) return;
      toast("Speech is turned off.", "good");
      keyInput.value = "";
      hasKeyNote.textContent = "";
      looked = false;
      await loadSaved();
    } catch (error) {
      if (!destroyed) toast(error && error.message ? error.message : "Speech could not be switched off.", "error");
    } finally {
      if (!destroyed) offButton.disabled = false;
    }
  }

  async function loadSaved() {
    try {
      const data = await api.speech();
      if (destroyed) return;
      if (data && data.on && typeof data.url === "string" && data.url) {
        if (!addressTyped) urlInput.value = data.url;
        offButton.hidden = false;
        if (looked) return;
        showRest();
        showModelInput();
        if (typeof data.model === "string") modelInput.value = data.model;
        if (Array.isArray(data.voices) && data.voices.length) {
          showVoiceCheckboxes(data.voices, data.voices.length);
        }
        hasKeyNote.textContent = data.has_key
          ? "A key is saved for this address. Leave the key empty to keep it."
          : "";
        setStatus("Speech is turned on.");
      } else {
        offButton.hidden = true;
        if (looked) return;
        setStatus("Speech is turned off.");
        updatePlayerLine();
      }
    } catch (error) {
      if (!destroyed) toast(error && error.message ? error.message : "Speech could not be loaded.", "error");
    }
  }

  void loadSaved();
  return {
    destroy() {
      destroyed = true;
      stopAudio();
    },
  };
}
