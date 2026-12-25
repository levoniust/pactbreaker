// js/sound.js — game sounds and spoken voice. Every sound is made with the Web Audio API,
// no sound files; the voice arrives as an ArrayBuffer from api.say() and is decoded here.
// Neon lines on black: soft, short, never shrill, one common limiter so many at once stay calm.
import { el, field, store } from "./ui.js";
import { api } from "./api.js";

const THROTTLE_MS = 60;                 // the same kind at most every 60 ms
const MAX_QUEUE = 5;                    // spoken lines wait at most five, older ones drop
const HIDDEN_KINDS = new Set(["yourturn", "offer"]); // a hidden page plays only these
const SETTINGS_KEY = "pactbreaker.audio";
const DEFAULTS = { sound: 0.5, voice: 0.8, autoSpeak: false, muted: false };

// -- the sounds -------------------------------------------------------------------------------

// Each kind: how long it lasts and how it is built into `out` at time `t0` with level `level`.
// Peaks stay low and the highest tone is under 700 Hz except short blips: soft, never shrill.
const KINDS = {
  click: {
    dur: 0.08,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 880, f1: 660, t0, dur: 0.06, peak: 0.2 * level });
    },
  },
  place: {
    dur: 0.15,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 300, f1: 220, t0, dur: 0.12, peak: 0.28 * level });
    },
  },
  dice: {
    dur: 0.2,
    build(ctx, out, t0, level) {
      tone(ctx, out, { type: "triangle", f0: 520, t0, dur: 0.05, peak: 0.22 * level });
      tone(ctx, out, { type: "triangle", f0: 440, t0: t0 + 0.08, dur: 0.06, peak: 0.22 * level });
    },
  },
  hit: {
    dur: 0.28,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 160, f1: 70, t0, dur: 0.2, peak: 0.4 * level });
      noise(ctx, out, { t0, dur: 0.14, peak: 0.18 * level, cutoff: 420 });
    },
  },
  conquer: {
    dur: 0.42,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 196, t0, dur: 0.12, peak: 0.26 * level });
      tone(ctx, out, { f0: 294, t0: t0 + 0.11, dur: 0.24, peak: 0.26 * level });
    },
  },
  pact: {
    dur: 0.5,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 330, t0, dur: 0.45, peak: 0.18 * level, attack: 0.06 });
      tone(ctx, out, { f0: 415, t0, dur: 0.45, peak: 0.14 * level, attack: 0.06 });
    },
  },
  betrayal: {
    dur: 0.5,
    build(ctx, out, t0, level) {
      tone(ctx, out, { type: "triangle", f0: 392, f1: 233, t0, dur: 0.45, peak: 0.26 * level });
    },
  },
  offer: {
    dur: 0.35,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 523, t0, dur: 0.1, peak: 0.18 * level });
      tone(ctx, out, { f0: 659, t0: t0 + 0.12, dur: 0.18, peak: 0.16 * level });
    },
  },
  yourturn: {
    dur: 0.45,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 392, t0, dur: 0.12, peak: 0.22 * level });
      tone(ctx, out, { f0: 523, t0: t0 + 0.13, dur: 0.26, peak: 0.22 * level });
    },
  },
  plague: {
    dur: 2.5,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 55, t0, dur: 2.45, peak: 0.34 * level, attack: 0.5 });
      tone(ctx, out, { f0: 58.3, t0, dur: 2.4, peak: 0.26 * level, attack: 0.6 });
      noise(ctx, out, { t0, dur: 2.45, peak: 0.1 * level, cutoff: 140, attack: 0.5 });
    },
  },
  knockout: {
    dur: 0.6,
    build(ctx, out, t0, level) {
      tone(ctx, out, { f0: 220, f1: 55, t0, dur: 0.5, peak: 0.36 * level });
      noise(ctx, out, { t0, dur: 0.3, peak: 0.14 * level, cutoff: 300 });
    },
  },
  victory: {
    dur: 1.4,
    build(ctx, out, t0, level) {
      const notes = [262, 330, 392, 523];
      notes.forEach((f, i) => {
        tone(ctx, out, { f0: f, t0: t0 + i * 0.28, dur: 0.32, peak: 0.2 * level, attack: 0.02 });
      });
    },
  },
};

function tone(ctx, out, { type = "sine", f0, f1 = f0, t0, dur, peak, attack = 0.015 }) {
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(Math.max(1, f0), t0);
  if (f1 !== f0) osc.frequency.exponentialRampToValueAtTime(Math.max(1, f1), t0 + dur);
  const p = Math.max(0.0002, peak);
  gain.gain.setValueAtTime(0.0001, t0);
  gain.gain.exponentialRampToValueAtTime(p, t0 + Math.min(attack, dur * 0.5));
  gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(gain);
  gain.connect(out);
  osc.start(t0);
  osc.stop(t0 + dur + 0.02);
}

function noise(ctx, out, { t0, dur, peak, cutoff = 800, attack = 0.01 }) {
  const len = Math.max(1, Math.ceil(dur * ctx.sampleRate));
  const buf = ctx.createBuffer(1, len, ctx.sampleRate);
  const data = buf.getChannelData(0);
  for (let i = 0; i < len; i += 1) data[i] = Math.random() * 2 - 1;
  const src = ctx.createBufferSource();
  src.buffer = buf;
  const filter = ctx.createBiquadFilter();
  filter.type = "lowpass";
  filter.frequency.value = cutoff;
  const gain = ctx.createGain();
  const p = Math.max(0.0002, peak);
  gain.gain.setValueAtTime(0.0001, t0);
  gain.gain.exponentialRampToValueAtTime(p, t0 + Math.min(attack, dur * 0.5));
  gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  src.connect(filter);
  filter.connect(gain);
  gain.connect(out);
  src.start(t0);
  src.stop(t0 + dur + 0.02);
}

// The common limiter: everything, sounds and voice alike, goes through it, so many at once
// do not get loud and nothing passes full scale.
export function makeLimiter(ctx) {
  const comp = ctx.createDynamicsCompressor();
  comp.threshold.value = -14;
  comp.knee.value = 8;
  comp.ratio.value = 12;
  comp.attack.value = 0.004;
  comp.release.value = 0.14;
  const safety = ctx.createGain(); // head-room: the compressor may overshoot a little
  safety.gain.value = 0.95;
  comp.connect(safety);
  safety.connect(ctx.destination);
  return comp;
}

// Build one kind into `out` of any context (real or OfflineAudioContext); returns its length.
export function renderSound(ctx, kind, opts = {}) {
  const def = KINDS[kind];
  if (!def) return 0;
  const t0 = typeof opts.t0 === "number" ? opts.t0 : ctx.currentTime;
  const level = typeof opts.level === "number" ? Math.max(0, Math.min(1, opts.level)) : 1;
  const out = opts.out || ctx.destination;
  def.build(ctx, out, t0, level);
  return def.dur;
}

// -- the live context ------------------------------------------------------------------------

let liveCtx = null;
let liveLimiter = null;

function audio() {
  if (typeof window === "undefined") return null;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  if (!liveCtx) {
    liveCtx = new AC();
    liveLimiter = makeLimiter(liveCtx);
    // The browser allows no sound before the first click or key: nothing is thrown, the
    // context wakes up by itself at that first gesture.
    const unlock = () => {
      if (liveCtx.state === "suspended") liveCtx.resume().catch(() => {});
    };
    window.addEventListener("pointerdown", unlock);
    window.addEventListener("keydown", unlock);
    window.addEventListener("touchstart", unlock);
  }
  if (liveCtx.state === "suspended") liveCtx.resume().catch(() => {});
  return liveCtx;
}

// -- settings ---------------------------------------------------------------------------------

const rawSaved = store.get(SETTINGS_KEY, null);
const saved = rawSaved && typeof rawSaved === "object" ? rawSaved : {};

function clamp01(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return 0;
  return Math.max(0, Math.min(1, v));
}

const settingsState = {
  sound: clamp01(saved.sound ?? DEFAULTS.sound),
  voice: clamp01(saved.voice ?? DEFAULTS.voice),
  autoSpeak: Boolean(saved.autoSpeak ?? DEFAULTS.autoSpeak),
  muted: Boolean(saved.muted ?? DEFAULTS.muted),
};

function saveSettings() {
  store.set(SETTINGS_KEY, { ...settingsState });
}

export const audioSettings = {
  get sound() { return settingsState.sound; },
  set sound(v) { settingsState.sound = clamp01(v); saveSettings(); },
  get voice() { return settingsState.voice; },
  set voice(v) { settingsState.voice = clamp01(v); saveSettings(); },
  get autoSpeak() { return settingsState.autoSpeak; },
  set autoSpeak(v) { settingsState.autoSpeak = Boolean(v); saveSettings(); },
  get muted() { return settingsState.muted; },
  set muted(v) { settingsState.muted = Boolean(v); saveSettings(); if (settingsState.muted) voice.stop(); },
};

// -- play -------------------------------------------------------------------------------------

const lastAt = new Map();

export function play(kind, opts = {}) {
  if (!Object.prototype.hasOwnProperty.call(KINDS, kind)) return false;
  if (typeof document !== "undefined" && document.hidden && !HIDDEN_KINDS.has(kind)) return false;
  if (audioSettings.muted || audioSettings.sound <= 0) return false;
  const now = typeof performance !== "undefined" ? performance.now() : Date.now();
  if (now - (lastAt.get(kind) ?? -Infinity) < THROTTLE_MS) return false;
  lastAt.set(kind, now);
  const ctx = audio();
  if (!ctx) return false;
  const t0 = ctx.currentTime + 0.01;
  const level = typeof opts.level === "number" ? clamp01(opts.level) : audioSettings.sound;
  renderSound(ctx, kind, { t0, level, out: liveLimiter });
  return true;
}

// Which kind fits a game event (CONTRACTS.md, events), or null for none.
export function forEvent(event, mySeat) {
  if (!event || typeof event !== "object") return null;
  const data = event.data && typeof event.data === "object" ? event.data : {};
  switch (event.type) {
    case "turn_started":
      return event.seat === mySeat ? "yourturn" : null;
    case "placed":
      return "place";
    case "roll":
      return "dice";
    case "conquered":
      return "conquer";
    case "attack_ended":
      return typeof data.killed === "number" && data.killed > 0 ? "hit" : null;
    case "pact_signed":
      return "pact";
    case "pact_broken":
      return "betrayal";
    case "offer":
      return "offer";
    case "message":
      return data.to === mySeat ? "click" : null;
    case "black_death":
    case "final_plague":
      return "plague";
    case "eliminated":
      return "knockout";
    case "game_over":
      return data.winner === mySeat ? "victory" : null;
    default:
      return null;
  }
}

// -- the spoken voice -------------------------------------------------------------------------

const voiceQueue = [];
let voiceBusy = false;
let voiceSource = null;
let voiceIsPlaying = false;
const voiceListeners = new Set();

function notifyVoice() {
  for (const cb of [...voiceListeners]) {
    try { cb(); } catch { /* a listener's problem is never the voice's */ }
  }
}

function setVoicePlaying(v) {
  if (voiceIsPlaying !== v) {
    voiceIsPlaying = v;
    notifyVoice();
  }
}

function pumpVoice() {
  if (voiceBusy) return;
  const next = voiceQueue.shift();
  if (!next) {
    setVoicePlaying(false);
    return;
  }
  const ctx = audio();
  if (!ctx) {
    voiceQueue.length = 0;
    setVoicePlaying(false);
    return;
  }
  voiceBusy = true;
  setVoicePlaying(true);
  const src = ctx.createBufferSource();
  src.buffer = next;
  const gain = ctx.createGain();
  gain.gain.value = audioSettings.voice;
  src.connect(gain);
  gain.connect(liveLimiter);
  voiceSource = src;
  src.onended = () => {
    voiceBusy = false;
    voiceSource = null;
    pumpVoice();
  };
  try {
    src.start();
  } catch {
    voiceBusy = false;
    voiceSource = null;
    pumpVoice();
  }
}

let voiceStops = 0; // a line that is still on its way when the voice is stopped is not spoken
const voiceOff = () => audioSettings.muted || audioSettings.voice <= 0;

let speechCache = null;
let speechAt = 0;

export const voice = {
  // One line at a time; at most five wait, the older ones are dropped. False when there is
  // no speech service or no such message: it never throws, it just stays quiet.
  async speak(gameId, no, opts = {}) {
    if (voiceOff()) return false;
    const stops = voiceStops;
    let buffer;
    try {
      const raw = await api.say(gameId, no);
      const ctx = audio();
      if (!ctx) return false;
      buffer = await ctx.decodeAudioData(raw);
    } catch {
      return false; // 404 speech off, 409, 503, no such message, a down server: quietly false
    }
    if (stops !== voiceStops || voiceOff()) return false;
    voiceQueue.push(buffer);
    while (voiceQueue.length > MAX_QUEUE) voiceQueue.shift();
    pumpVoice();
    return true;
  },
  skip() {
    if (voiceSource) {
      try { voiceSource.stop(); } catch { /* already finished */ }
    }
  },
  stop() {
    voiceStops += 1;
    voiceQueue.length = 0;
    if (voiceSource) {
      try { voiceSource.stop(); } catch { /* already finished */ }
    }
    voiceBusy = false;
    voiceSource = null;
    setVoicePlaying(false);
  },
  get playing() { return voiceIsPlaying; },
  onChange(cb) {
    if (typeof cb !== "function") return () => {};
    voiceListeners.add(cb);
    return () => voiceListeners.delete(cb);
  },
  // Is a speech service on? Asked once, remembered for a minute.
  async available() {
    const now = Date.now();
    if (speechCache !== null && now - speechAt < 60000) return speechCache;
    try {
      const answer = await api.speech();
      speechCache = Boolean(answer && answer.on);
    } catch {
      speechCache = false;
    }
    speechAt = now;
    return speechCache;
  },
};

// -- the panel --------------------------------------------------------------------------------

export function audioPanel() {
  const wrap = el("div", { class: "stack" });

  const soundSlider = el("input", {
    type: "range", min: "0", max: "1", step: "0.05",
    value: String(settingsState.sound),
    oninput: (event) => { audioSettings.sound = Number(event.target.value); },
  });
  wrap.appendChild(field({ label: "Sound", help: "How loud the game sounds are.", input: soundSlider }));

  const voiceSlider = el("input", {
    type: "range", min: "0", max: "1", step: "0.05",
    value: String(settingsState.voice),
    oninput: (event) => { audioSettings.voice = Number(event.target.value); },
  });
  wrap.appendChild(field({ label: "Spoken voice", help: "How loud the spoken messages are.", input: voiceSlider }));

  const autoSpeakBox = el("input", {
    type: "checkbox",
    checked: settingsState.autoSpeak,
    onchange: (event) => { audioSettings.autoSpeak = event.target.checked; },
  });
  wrap.appendChild(field({ label: "Speak messages aloud", help: "Read messages and offers with the voice.", input: autoSpeakBox }));

  const muteBox = el("input", {
    type: "checkbox",
    checked: settingsState.muted,
    onchange: (event) => { audioSettings.muted = event.target.checked; },
  });
  wrap.appendChild(field({ label: "Mute all sound", input: muteBox }));

  const tryButton = el("button", {
    class: "btn",
    type: "button",
    onclick: () => { play("yourturn"); },
  }, "Try it");
  wrap.appendChild(el("div", { class: "row" }, tryButton));

  return wrap;
}