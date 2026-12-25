// js/turnbell.js — the bell for slow games: it watches every game this browser holds a
// token for and says, in plain words, when one of them waits for me: the count in the tab
// title, one small notice per turn, and — only when I asked and the browser may — a
// browser notification. It never decides a rule; it only reads the views the server sends.
//
// One poller serves the whole page: at most one request per game per 20 s, never two
// rounds at once, and it stops with the page. The open game screen keeps its own title
// (game.js); this count is for the OTHER games.

import { api, tokens } from "./api.js";
import { el, store, toast } from "./ui.js";

const ON_KEY = "pactbreaker.turnbell"; // {on: bool} — remembered on this device, off at first
const POLL_MS = 20000; // at most one request per game per 20 s
const OPEN_RE = /^#\/(game|watch)\//; // the open game screen decides the title itself
const MAX_VISIBLE = 6; // cards on the start page before "Show all" (start.js reads this)

let started = false;
let timer = null;
let busy = false; // one round at a time: a slow server never piles requests up
const infos = new Map(); // game id -> what the server last said
const episodes = new Map(); // game id -> the turn the bell last rang for
const noticed = new Map(); // game id -> the episode that had its notice on the page
const listeners = new Set();
let noticeBox = null; // {node, id, episode} the one small notice on the page
let bellBtn = null;

// --- what the server said, in plain fields ----------------------------------

function intOr(value) {
  return Number.isInteger(value) ? value : null;
}

function infoFromView(id, view) {
  const safe = view && typeof view === "object" ? view : {};
  const you = safe.you && typeof safe.you === "object" ? safe.you : {};
  const status = safe.status && typeof safe.status === "object" ? safe.status : {};
  const turn = safe.turn && typeof safe.turn === "object" ? safe.turn : {};
  const players = Array.isArray(safe.players) ? safe.players : [];
  const role = typeof you.role === "string" ? you.role : "none";
  const seat = intOr(you.seat);
  const state = typeof status.state === "string" ? status.state : "";
  const round = intOr(safe.round);
  const turnSeat = intOr(turn.seat);
  const turnNo = intOr(turn.turn_no);
  const over = safe.phase === "over" || state === "over";
  const allowed = Array.isArray(you.allowed) ? you.allowed : [];
  const waiting = Array.isArray(you.waiting)
    ? you.waiting.filter((entry) => entry && typeof entry === "object"
      && entry.seat === seat && (entry.kind === "reply" || entry.kind === "answer")).length
    : 0;
  const active = !over && !["paused", "stopped", "error", "offline"].includes(state);
  const onMyTurn = role === "seat" && active && turnSeat === seat && allowed.length > 0;
  const answerWaits = role === "seat" && active && waiting > 0;
  const turnPlayer = turnSeat !== null ? players.find((p) => p && p.seat === turnSeat) : null;
  const winner = intOr(safe.winner);
  const winnerPlayer = winner !== null ? players.find((p) => p && p.seat === winner) : null;
  // the server's own words for how long the game has been in this state: used when given, never guessed
  const ago = typeof status.seconds === "number" && Number.isFinite(status.seconds) && status.seconds >= 0
    ? status.seconds : null;
  return {
    id,
    role,
    seat,
    state,
    round,
    players: players.length,
    others: players.filter((p) => p && p.seat !== seat && typeof p.name === "string").map((p) => p.name),
    turnSeat,
    turnNo,
    turnName: turnPlayer && typeof turnPlayer.name === "string" ? turnPlayer.name : null,
    over,
    paused: state === "paused",
    winnerName: winnerPlayer && typeof winnerPlayer.name === "string" ? winnerPlayer.name : null,
    ago,
    answerWaits,
    mine: onMyTurn || answerWaits,
    watchOnly: role === "watch",
    error: false,
  };
}

function episodeOf(info) {
  return `${info.round === null ? "?" : info.round}:${info.turnNo === null ? "?" : info.turnNo}`;
}

// --- the one poller ----------------------------------------------------------

function pickToken(entry) {
  if (!entry || typeof entry !== "object") return undefined;
  return entry.token || entry.watch || entry.host || undefined;
}

async function poll() {
  if (busy) return; // a round is still going: never start another
  busy = true;
  let changed = false;
  try {
    const all = tokens.all();
    for (const id of [...infos.keys()]) {
      if (!(id in all)) {
        infos.delete(id);
        episodes.delete(id);
        changed = true;
      }
    }
    const ids = Object.keys(all);
    let cursor = 0;
    const worker = async () => {
      while (cursor < ids.length) {
        const id = ids[cursor];
        cursor += 1;
        if (infos.get(id)?.over) continue; // nothing changes in a finished game
        try {
          const view = await api.view(id, pickToken(all[id]));
          infos.set(id, infoFromView(id, view));
          changed = true;
        } catch (error) {
          if (error && (error.status === 404 || error.status === 403)) {
            // the server does not know this game now: off the list. The key stays: it is the only way back
            // to the seat, and the server may only be looking at another folder for the moment.
            infos.delete(id);
            episodes.delete(id);
            changed = true;
          } else {
            const old = infos.get(id);
            if (old) {
              old.error = true;
              changed = true;
            } else {
              infos.set(id, { id, role: "none", seat: null, state: "", round: null, players: 0,
                turnSeat: null, turnNo: null, turnName: null, over: false, paused: false,
                winnerName: null, ago: null, answerWaits: false, mine: false, watchOnly: false,
                error: true });
              changed = true;
            }
          }
        }
      }
    };
    await Promise.all([worker(), worker(), worker(), worker()]); // four at a time, never more
    if (changed) emit();
  } finally {
    busy = false;
  }
  ringBell();
  updateTitle();
}

export function start() {
  if (started) return;
  started = true;
  timer = setInterval(() => { poll(); }, POLL_MS);
  document.addEventListener("visibilitychange", () => { poll(); });
  window.addEventListener("hashchange", () => {
    if (noticeBox && saysItAlready(noticeBox.id)) hideNotice();
    setTimeout(() => {
      updateTitle();
      if ([...infos.values()].some((info) => info.mine)) poll(); // a fresh look: that turn may be over by now
    }, 0);
  });
  window.addEventListener("pagehide", () => { // the page is left: no timer goes on
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  });
  poll(); // the first look, right away
}

// --- the cards' feed ----------------------------------------------------------

export function games() {
  // mine first, then the most recent activity first (the server's own elapsed time), then by id
  return [...infos.values()].sort((a, b) => {
    if (a.mine !== b.mine) return a.mine ? -1 : 1;
    const at = a.ago === null ? Number.POSITIVE_INFINITY : a.ago;
    const bt = b.ago === null ? Number.POSITIVE_INFINITY : b.ago;
    if (at !== bt) return at - bt;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function emit() {
  const list = games();
  for (const fn of [...listeners]) {
    try {
      fn(list);
    } catch {
      /* one bad listener must not stop the others */
    }
  }
}

export { MAX_VISIBLE };

// --- the bell: title, notice, browser notification ----------------------------

function ringBell() {
  for (const info of [...infos.values()]) {
    if (!info.mine) {
      if (episodes.has(info.id)) {
        episodes.delete(info.id);
        noticed.delete(info.id);
        if (noticeBox && noticeBox.id === info.id) hideNotice();
      }
      continue;
    }
    const episode = episodeOf(info);
    if (noticed.get(info.id) !== episode && !saysItAlready(info.id)) { // also later, on the first page that does not say it itself
      noticed.set(info.id, episode);
      showNotice(info);
    }
    if (episodes.get(info.id) === episode) continue; // already rang for this turn
    episodes.set(info.id, episode);
    if (isOn() && canNotify() && document.hidden) {
      try {
        const body = info.answerWaits && !turnSeatHasMe(info)
          ? `Someone wants your answer in round ${info.round === null ? "?" : info.round}`
          : `Your turn in round ${info.round === null ? "?" : info.round}`;
        new Notification("Pactbreaker", { body }); // never a secret: the round, nothing else
      } catch {
        /* a browser that refuses the notice keeps the in-page notice only */
      }
    }
  }
  updateTitle();
}

function turnSeatHasMe(info) {
  return info.seat !== null && info.turnSeat === info.seat;
}

function isOpen(id) {
  return location.hash.startsWith(`#/game/${encodeURIComponent(id)}`) || location.hash.startsWith(`#/watch/${encodeURIComponent(id)}`);
}

/** The open game shows it itself, and so do the cards of the start page. */
function saysItAlready(id) {
  return isOpen(id) || ["", "#", "#/"].includes(location.hash);
}

function updateTitle() {
  if (OPEN_RE.test(location.hash)) return; // game.js wins while its game is open
  const count = [...infos.values()].filter((info) => info.mine).length;
  if (count > 0) {
    document.title = `(${count}) Your turn - Pactbreaker`;
  } else if (document.title.startsWith("(")) {
    document.title = "Pactbreaker"; // only a title this module wrote is taken back
  }
}

function noticeText(info) {
  const round = info.round === null ? "" : ` in round ${info.round}`;
  if (info.answerWaits && !turnSeatHasMe(info)) return `Someone wants your answer${round}.`;
  return `It is your turn${round}.`;
}

function showNotice(info) {
  if (noticeBox && noticeBox.id === info.id && noticeBox.episode === episodeOf(info)) return;
  hideNotice();
  const go = el("button", {
    type: "button",
    class: "btn small",
    onclick: () => {
      const id = noticeBox ? noticeBox.id : info.id;
      hideNotice();
      location.hash = info.watchOnly ? `#/watch/${encodeURIComponent(id)}` : `#/game/${encodeURIComponent(id)}`;
    },
  }, "Go there");
  const node = el("div", { class: "tb-notice", role: "status" },
    el("span", { class: "tb-notice-text" }, noticeText(info)), go);
  document.body.appendChild(node);
  noticeBox = { node, id: info.id, episode: episodeOf(info) };
}

function hideNotice() {
  if (noticeBox && noticeBox.node && noticeBox.node.parentNode) {
    noticeBox.node.parentNode.removeChild(noticeBox.node);
  }
  noticeBox = null;
}

// --- the small button that asks for the browser notification ------------------

function isOn() {
  const saved = store.get(ON_KEY, null);
  return Boolean(saved && typeof saved === "object" && saved.on === true);
}

function setOn(value) {
  store.set(ON_KEY, { on: Boolean(value) });
  if (bellBtn) syncBell();
}

function canNotify() {
  // https (or localhost) and a browser with the Notification API
  return typeof Notification !== "undefined" && window.isSecureContext !== false;
}

function syncBell() {
  if (!bellBtn) return;
  const on = isOn();
  bellBtn.setAttribute("aria-pressed", String(on));
  bellBtn.textContent = on ? "Tell me when it is my turn: on" : "Tell me when it is my turn";
}

async function onBellClick() {
  if (isOn()) {
    setOn(false);
    toast("The bell is off.", "info");
    return;
  }
  if (!canNotify()) {
    toast("This page cannot ask the browser for notices: it needs a safe (https) page and a browser that has them.", "error");
    return;
  }
  if (Notification.permission === "denied") {
    toast("The browser was told no to notices for this page; notices cannot come back until that is changed in the browser.", "error");
    return;
  }
  let granted = Notification.permission === "granted";
  if (!granted) {
    try {
      granted = (await Notification.requestPermission()) === "granted"; // asked only at this click
    } catch {
      granted = false;
    }
  }
  if (granted) {
    setOn(true);
    toast("The bell is on: you will hear when it is your turn, even with this tab in the background.", "good");
  } else {
    toast("The browser said no to notices, so the bell stays off.", "error");
  }
}

export function bellButton() {
  if (bellBtn) return bellBtn;
  bellBtn = el("button", {
    type: "button",
    class: "quiet small",
    "aria-pressed": "false",
    onclick: () => { onBellClick(); },
  }, "Tell me when it is my turn");
  syncBell();
  return bellBtn;
}
