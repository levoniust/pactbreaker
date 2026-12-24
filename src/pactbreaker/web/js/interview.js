// interview.js — after-game interviews: one card per AI seat, on the end
// screen and in the replay. All model text goes in with textContent (via
// el()), never as HTML. Polls every 4 seconds, only while running and
// only while the page is visible.

import { call, tokens, ApiError } from "./api.js";
import { MARKS } from "./board.js";
import { clear, el, loadCss } from "./ui.js";

const POLL_MS = 4000;

function isInt(value) { return typeof value === "number" && Number.isInteger(value); }

function seatName(seats, seat) {
  const found = Array.isArray(seats) ? seats.find((item) => isInt(item?.seat) && item.seat === seat) : null;
  if (found && typeof found.name === "string" && found.name) return found.name;
  return `Player ${seat + 1}`;
}

function gameToken(id) {
  const entry = tokens.forGame(id);
  if (!entry) return undefined;
  return entry.token || entry.host || entry.watch || undefined;
}

async function fetchInterviews(id) {
  return call("GET", `/api/games/${encodeURIComponent(id)}/interviews`, undefined, gameToken(id));
}

/**
 * Fill `panel` with the "Afterwards" box for a finished game. `seats` is
 * the view's seats list; only LLM seats are shown. Returns {destroy()}.
 * When there is no AI seat, nothing is added. While the interviews are
 * still running each unanswered seat shows "Name is thinking about the
 * game…"; a finished seat shows its words, or why there are none.
 */
export function mountInterviews(panel, id, seats, options = {}) {
  loadCss("interview.css");
  if (!panel || typeof id !== "string" || !id) return { destroy() {} };
  const aiSeats = (Array.isArray(seats) ? seats : [])
    .filter((item) => isInt(item?.seat) && item.kind === "llm")
    .sort((a, b) => a.seat - b.seat);
  if (!aiSeats.length) {
    if (typeof options.emptyText === "string" && options.emptyText) {
      panel.appendChild(el("p", { class: "i-empty" }, options.emptyText));
    }
    return { destroy() {} };
  }

  let destroyed = false;
  let running = false;
  let timer = null;
  let inFlight = false;

  const box = el("section", { class: "i-box", "aria-label": "Afterwards" },
    el("h2", { class: "i-title" }, "Afterwards"));
  const body = el("div", { class: "i-cards" });
  box.appendChild(body);
  panel.appendChild(box);

  function render(state, items) {
    const bySeat = new Map();
    for (const item of Array.isArray(items) ? items : []) {
      if (isInt(item?.seat)) bySeat.set(item.seat, item);
    }
    clear(body);
    if (state !== "running" && !bySeat.size) { // switched off, or a game from before there were interviews
      if (options.emptyText) body.appendChild(el("p", { class: "i-reason" }, "Nobody was interviewed after this game."));
      else box.hidden = true;
      return;
    }
    for (const seatEntry of aiSeats) {
      const seat = seatEntry.seat;
      const name = seatName(seats, seat);
      const item = bySeat.get(seat);
      const card = el("article", { class: "i-card", "data-seat": String(seat) },
        el("h3", { class: "i-card-head" },
          el("span", { class: `i-mark seat-${seat}`, "aria-hidden": "true" }, MARKS[seat % MARKS.length]),
          el("span", { class: `i-name seat-${seat}` }, name)));
      if (item && typeof item.text === "string" && item.text) {
        card.appendChild(el("p", { class: "i-text" }, item.text));
      } else if (item && typeof item.reason === "string" && item.reason) {
        card.appendChild(el("p", { class: "i-reason" }, `No interview: ${item.reason}`));
      } else if (state === "running") {
        card.appendChild(el("p", { class: "i-thinking" }, `${name} is thinking about the game…`));
      } else {
        card.appendChild(el("p", { class: "i-reason" }, "No interview."));
      }
      body.appendChild(card);
    }
  }

  async function load() {
    if (destroyed || inFlight || !running && load.done) return;
    inFlight = true;
    try {
      const data = await fetchInterviews(id);
      if (destroyed) return;
      running = data?.state === "running";
      render(data?.state, data?.items);
      if (!running) {
        load.done = true;
        stopTimer();
      }
    } catch (error) {
      if (destroyed) return;
      if (error instanceof ApiError && error.status === 409) {
        // not over yet: nothing to show, and no point asking again
        clear(body);
        stopTimer();
        box.hidden = true;
        return;
      }
      // a slow or failing server keeps the last cards; ask again next round
    } finally {
      inFlight = false;
    }
  }

  function tick() {
    if (destroyed || !running) return;
    if (typeof document !== "undefined" && document.visibilityState && document.visibilityState !== "visible") return;
    void load();
  }

  function stopTimer() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function onVisible() {
    if (!destroyed && running && document.visibilityState === "visible") void load();
  }

  load.done = false;
  running = true; // until the first answer says otherwise
  void load();
  timer = setInterval(tick, POLL_MS);
  if (typeof document !== "undefined") document.addEventListener("visibilitychange", onVisible);

  return {
    destroy() {
      destroyed = true;
      stopTimer();
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", onVisible);
    },
  };
}
