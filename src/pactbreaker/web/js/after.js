// after.js — replay (#/replay/ID) and scores (#/scores). Plain words, theme colours only.

import { api, admin, tokens, ApiError } from "./api.js";
import { apply, boardAt, describe, important, MARKS } from "./board.js";
import { createMap } from "./map.js";
import { current as currentTheme } from "./themes.js";
import { store, clear, el, pageHead, loadCss, svg, toast, confirmDialog, dialog } from "./ui.js";
import { play, forEvent, voice, audioSettings, audioPanel } from "./sound.js";
import { highlights } from "./highlights.js";
import { linkWarning, withNames } from "./words.js";
import { withNewLimit } from "./game.js";
import { habitsSection, parseSetup } from "./habits.js";
import { mountInterviews } from "./interview.js";

function isInt(value) { return typeof value === "number" && Number.isInteger(value); }
function isObj(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }

function markFor(seat) { return isInt(seat) && seat >= 0 ? MARKS[seat % MARKS.length] : "?"; }

function seatName(seats, seat) {
  if (isInt(seat)) {
    const found = Array.isArray(seats) ? seats.find((s) => isInt(s?.seat) && s.seat === seat) : null;
    if (found && typeof found.name === "string" && found.name) return found.name;
    return `Player ${seat + 1}`;
  }
  return "Someone";
}

function kindWord(terms) {
  const kind = isObj(terms) ? terms.kind : null;
  if (kind === "shared_border") return "shared border";
  if (kind === "joint_target") return "joint target";
  if (kind === "end_pact") return "end pact";
  if (typeof kind === "string" && kind) return kind.replaceAll("_", " ");
  return "pact";
}

function stakeAmount(terms, seat) {
  if (!isObj(terms) || !isObj(terms.stakes) || !isInt(seat)) return 0;
  const value = terms.stakes[seat] ?? terms.stakes[String(seat)];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function messagePanel(title, text, withRetry, retryLabel, onRetry) {
  return el("main", { class: "panel stack a-panel" },
    el("h1", { tabindex: -1 }, title),
    el("p", {}, text),
    el("div", { class: "row" },
      withRetry ? el("button", { type: "button", class: "btn primary", onclick: () => onRetry?.() }, retryLabel || "Try again") : null,
      el("a", { class: "btn", href: "#/" }, "Go to the start menu"),
    ),
  );
}

export function show(container, params) {
  loadCss("after.css");
  const parts = Array.isArray(params) ? params : [];
  if (!container) return { destroy() {} };
  if (parts[0] === "scores") return showScores(container);
  if (parts[0] === "replay" && typeof parts[1] === "string" && parts[1]) return showReplay(container, parts[1]);
  clear(container);
  container.appendChild(messagePanel("No game to replay", "Open a game from the start menu, or look at the scores instead.",
    false, null, null));
  const extra = container.querySelector("main")?.querySelector(".row");
  if (extra) extra.appendChild(el("a", { class: "btn", href: "#/scores" }, "See the scores"));
  return { destroy() {} };
}

// ---------------------------------------------------------------- replay

async function loadView(id) {
  // A watcher holds only a watch token: api.view's default would ask without one.
  const stored = tokens.forGame(id);
  const token = stored && !stored.token && !stored.host && stored.watch ? stored.watch : undefined;
  try {
    return await api.view(id, token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 404 || !admin.has()) throw error;
    let opened;
    try {
      opened = await api.openGame(id);
    } catch (openError) {
      if (openError instanceof ApiError && openError.status === 409) return api.view(id, token);
      throw openError;
    }
    if (isObj(opened)) {
      const seatEntries = isObj(opened.seat_tokens) ? Object.entries(opened.seat_tokens) : [];
      const first = seatEntries.find(([, token]) => typeof token === "string" && token);
      if (typeof opened.host_token === "string" || first) {
        tokens.save(id, {
          host: typeof opened.host_token === "string" && opened.host_token ? opened.host_token : null,
          token: first ? first[1] : null,
          seat: first && isInt(Number(first[0])) ? Number(first[0]) : null,
        });
      }
    }
    return api.view(id);
  }
}

function buildCheckpoints(world, events) {
  const checkpoints = [{ count: 0, board: boardAt(world, [], 0) }];
  const byRound = new Map();
  const lastIndexByRound = new Map();
  let board = checkpoints[0].board;
  for (let i = 0; i < events.length; i += 1) {
    board = apply(board, events[i]);
    if (board.seats.length && Array.isArray(board.owner)) {
      const counts = board.seats.map((s) => board.owner.filter((o) => o === s.seat).length);
      const round = isInt(events[i]?.round) ? events[i].round : board.round;
      if (isInt(round)) { byRound.set(round, counts); lastIndexByRound.set(round, i); }
    }
    if ((i + 1) % 100 === 0) checkpoints.push({ count: i + 1, board });
  }
  return { checkpoints, finalBoard: board, byRound, lastIndexByRound };
}

function boardAtIndex(checkpoints, events, index) {
  let start = checkpoints[0];
  for (const cp of checkpoints) {
    if (cp.count <= index + 1) start = cp; else break;
  }
  let board = start.board;
  for (let i = start.count; i <= index; i += 1) board = apply(board, events[i]);
  return board;
}

function showReplay(container, id) {
  let destroyed = false;
  let map = null;
  let timer = null;
  let playing = false;
  let speedMs = 800;
  let index = 0;
  let endHidden = false; // a game just started for watching: its end is not told yet
  let events = [];
  let thoughts = [];
  let thoughtsRefused = false;
  let checkpoints = [];
  let finalBoard = null;
  let byRound = new Map();
  let lastIndexByRound = new Map();
  let currentBoard = null;
  let clusterButtons = [];
  let overEvent = null;
  let endIndex = -1;
  let loaded = false;
  let lastTimelineWidth = 0;
  let resizeObserver = null;
  let gameNames = null;
  let hlEntries = [];
  let hlTimer = null;
  let hlRunning = false;
  let forkBusy = false;
  let interviewHandle = null;

  // -- sound -----------------------------------------------------------------------------------
  const IMPORTANT_SOUNDS = new Set(["conquer", "betrayal", "pact", "plague", "knockout", "victory"]);
  const SPOKEN_KINDS = new Set(["message", "reply", "offer", "answer"]);
  let viewerSeat = null;
  let gameWorld = null;
  let gameSettings = null;
  let seatsShown = [];
  let speechReady = false;
  let soundPanelEl = null;
  let soundPanelOutside = null;

  function soundPlay(kind, opts) {
    if (audioSettings.muted || audioSettings.sound <= 0) return false;
    const hook = typeof window !== "undefined" ? window.__sounds : null;
    if (typeof hook === "function") {
      try { hook(kind, opts || {}); } catch { /* a test hook never breaks the game */ }
      return true;
    }
    return play(kind, opts);
  }

  // The same sounds as the play screen; at the fast speed only the important ones, and the
  // spoken messages only at 1x. Nothing here runs for a jump or a drag: goTo says so.
  function replaySound(ev) {
    if (!ev || destroyed) return;
    const kind = forEvent(ev, viewerSeat);
    if (kind) {
      if (speedMs < 400 && !IMPORTANT_SOUNDS.has(kind)) return; // fast: only the important ones sound
      soundPlay(kind);
    }
    if (speedMs === 800) replaySpeak(ev); // the spoken messages only at 1x
  }

  function replaySpeak(ev) {
    if (!SPOKEN_KINDS.has(ev?.type) || !isInt(ev?.no) || !speechReady) return;
    const text = ev.data?.text;
    if (typeof text !== "string" || !text) return;
    const promise = voice.speak(id, ev.no, {});
    if (promise && typeof promise.finally === "function") {
      promise.finally(() => { if (destroyed) voice.stop(); });
    }
  }

  function soundIcon() {
    return svg("svg", { viewBox: "0 0 24 24", width: "24", height: "24", "aria-hidden": "true", focusable: "false" },
      svg("path", { d: "M4 9.5h3.5L12 5v14L7.5 14.5H4z" }),
      svg("g", { class: "a-sound-waves" },
        svg("path", { d: "M15.5 8.5a5 5 0 0 1 0 7" }),
        svg("path", { d: "M18 6a8.5 8.5 0 0 1 0 12" })),
      svg("line", { class: "a-sound-slash", x1: "4", y1: "20", x2: "20", y2: "4" }));
  }

  const soundButton = el("button", { type: "button", class: "a-sound", "aria-label": "Sound",
    onclick: () => { if (soundPanelEl) closeSoundPanel(); else openSoundPanel(); } }, soundIcon());
  updateSoundButton();

  function updateSoundButton() {
    soundButton.classList.toggle("a-sound--muted", Boolean(audioSettings.muted));
  }

  function toggleMute() {
    audioSettings.muted = !audioSettings.muted;
    updateSoundButton();
    toast(audioSettings.muted ? "Sound off" : "Sound on");
  }

  function openSoundPanel() {
    if (soundPanelEl || destroyed) return;
    const panel = audioPanel();
    const boxes = panel.querySelectorAll('input[type="checkbox"]');
    boxes[boxes.length - 1]?.addEventListener("change", updateSoundButton);
    soundPanelEl = el("div", { class: "a-soundpanel", role: "dialog", "aria-label": "Sound", tabindex: "-1" }, panel);
    document.body.appendChild(soundPanelEl);
    const rect = soundButton.getBoundingClientRect();
    const width = 280;
    soundPanelEl.style.left = `${Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8))}px`;
    soundPanelEl.style.top = `${Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - 160))}px`;
    soundPanelOutside = (event) => {
      if (!soundPanelEl) return;
      if (soundPanelEl.contains(event.target) || soundButton.contains(event.target)) return;
      closeSoundPanel();
    };
    document.addEventListener("pointerdown", soundPanelOutside, true);
    soundPanelEl.focus();
    updateSoundButton();
  }

  function closeSoundPanel() {
    if (!soundPanelEl) return;
    document.removeEventListener("pointerdown", soundPanelOutside, true);
    soundPanelOutside = null;
    soundPanelEl.remove();
    soundPanelEl = null;
    try { soundButton.focus(); } catch { /* the button may be gone */ }
    updateSoundButton();
  }

  clear(container);
  const loading = el("main", { class: "panel stack a-panel" }, el("h1", { tabindex: -1 }, "Replay"), el("p", {}, "Loading the replay…"));
  container.appendChild(loading);

  function fracOf(i) {
    return events.length > 1 ? i / (events.length - 1) : 0;
  }

  const sentences = new Map(); // event -> its sentence, told from the board as it was then
  function sentenceFor(j, board = null) {
    if (!isObj(events[j]) || !currentBoard) return "";
    if (!sentences.has(j)) {
      let text = "";
      try { text = describe(events[j], board || (j === index ? currentBoard : boardAtIndex(checkpoints, events, j))) || ""; } catch { /* no sentence */ }
      sentences.set(j, text);
    }
    return sentences.get(j);
  }

  function currentSentence() {
    const now = events[index];
    if (now?.type === "attack_started" || now?.type === "roll") { // the dice are on the map: say whose they are
      const start = events.slice(Math.max(0, index - 200), index + 1).reverse().find((entry) => entry?.type === "attack_started");
      const nameOf = (id) => gameWorld?.territories?.find((land) => land.id === id)?.name;
      const who = currentBoard?.seats?.[now.seat]?.name;
      const from = nameOf(start?.data?.from);
      const to = nameOf(start?.data?.to);
      if (who && from && to) return `${who} attacks ${to} from ${from}.`;
    }
    for (let j = index; j >= Math.max(0, index - 12); j -= 1) {
      const s = sentenceFor(j);
      if (s) return s;
    }
    return "The game begins.";
  }

  function stopPlaying() {
    playing = false;
    if (timer !== null) { clearInterval(timer); timer = null; }
    playButton.textContent = "Play";
    playButton.setAttribute("aria-pressed", "false");
    stopHighlights();
  }

  // -- play on from here (host only) and the highlights ------------------------------------------

  function stopHighlights() {
    hlRunning = false;
    if (hlTimer !== null) { clearTimeout(hlTimer); hlTimer = null; }
    hlPlayButton.textContent = "Play the highlights";
    hlPlayButton.setAttribute("aria-pressed", "false");
  }

  function indexOfNo(no) {
    return events.findIndex((ev) => isObj(ev) && ev.no === no);
  }

  // each moment for about six seconds: the map starts ten events before it and moves to it
  function toggleHighlights() {
    if (hlRunning) { stopHighlights(); return; }
    if (!loaded || !hlEntries.length) return;
    stopPlaying();
    hlRunning = true;
    hlPlayButton.textContent = "Stop the highlights";
    hlPlayButton.setAttribute("aria-pressed", "true");
    let k = 0;
    const showOne = () => {
      if (!hlRunning || destroyed) return;
      const target = indexOfNo(hlEntries[k].no);
      const start = Math.max(0, target - 10);
      goTo(start, false, true);
      let i = start;
      const advance = () => {
        if (!hlRunning || destroyed) return;
        if (i < target) {
          i += 1;
          goTo(i, false, true);
          hlTimer = setTimeout(advance, 550);
        } else {
          hlTimer = setTimeout(() => {
            k += 1;
            if (k >= hlEntries.length) { stopHighlights(); return; }
            showOne();
          }, 800);
        }
      };
      hlTimer = setTimeout(advance, 550);
    };
    showOne();
  }

  function buildHighlights() {
    clear(hlList);
    const list = highlights(events, gameNames, gameWorld, gameSettings);
    hlEntries = Array.isArray(list) ? list : [];
    if (!hlEntries.length) {
      hlList.appendChild(el("li", { class: "a-dim" }, "Nothing special happened in this game."));
      hlPlayButton.hidden = true;
      return;
    }
    hlPlayButton.hidden = false;
    for (const h of hlEntries) {
      const target = indexOfNo(h.no);
      const button = el("button", { type: "button", class: "a-hl-item",
        onclick: () => { if (target >= 0) goTo(target); } },
        el("span", { class: "a-hl-title" }, h.title), h.text);
      hlList.appendChild(el("li", {}, button));
    }
  }

  async function playOnFromHere() {
    if (forkBusy || destroyed) return;
    const ev = events[index];
    const no = isObj(ev) && isInt(ev.no) ? ev.no : null;
    if (no === null) { toast("This moment has no number yet.", "error"); return; }
    forkBusy = true;
    forkButton.disabled = true;
    try {
      const ok = await confirmDialog("Play on from here",
        "A new game starts from this moment, with new dice. The old game stays as it is, and the new one does not count for the scores.",
        "Play on", "Cancel");
      if (!ok) return;
      // Snapshots are not at every event, so this moment may not be forkable; a refused
      // fork stores nothing, so try the next events until one with a snapshot is found.
      const lastNo = isObj(events[events.length - 1]) && isInt(events[events.length - 1].no)
        ? events[events.length - 1].no : no;
      let created = null;
      for (let candidate = no; candidate <= lastNo; candidate += 1) {
        try {
          created = await withNewLimit((body) => api.fork(id, { event_no: candidate, ...(tokens.forGame(id)?.token ? { seat_token: tokens.forGame(id).token } : {}), ...(isObj(body) ? body : {}) }));
          break;
        } catch (error) {
          if (error instanceof ApiError && error.code === "bad_save" && candidate < lastNo) continue;
          throw error;
        }
      }
      if (!created) throw new Error("The new game could not be started from here. Step on to a later moment and try again.");
      if (!isObj(created) || typeof created.id !== "string" || !created.id) {
        throw new Error("The server did not answer with a new game.");
      }
      // The server gives the key of my own seat only; the others join with the room code, shown below.
      const chosen = isObj(created.seat_tokens) ? Object.entries(created.seat_tokens).find(([, token]) => typeof token === "string" && token) : null;
      const chosenSeat = chosen ? Number(chosen[0]) : null;
      tokens.save(created.id, { seat: chosenSeat,
        token: chosen ? chosen[1] : null,
        host: typeof created.host_token === "string" && created.host_token ? created.host_token : null });
      const personSeats = Array.isArray(seatsShown) && seatsShown.length
        ? seatsShown.filter((seat) => isObj(seat) && isInt(seat.seat) && seat.kind === "person").map((seat) => seat.seat)
        : [];
      const otherSeats = personSeats.filter((seat) => seat !== chosenSeat);
      if (otherSeats.length && typeof created.room === "string" && created.room && !destroyed) {
        await dialog({
          title: "Seats for your friends",
          body: el("div", { class: "stack" },
            el("p", {}, "Give them this code. It opens the game and keeps their seat free until they come."),
            el("p", { class: "mono" }, created.room),
            el("p", {}, `${location.origin}/#/join/${created.room}`),
            linkWarning() ? el("p", { class: "s-problem", role: "note" }, linkWarning()) : null),
          buttons: [{ label: "Go to the game", value: true, primary: true }],
        });
      }
      if (!destroyed) location.hash = `#/game/${created.id}`;
    } catch (error) {
      toast(error?.message || "The new game could not be started.", "error");
    } finally {
      forkBusy = false;
      forkButton.disabled = false;
    }
  }

  function startPlaying() {
    if (playing || !loaded) return;
    stopHighlights();
    playing = true;
    playButton.textContent = "Pause";
    playButton.setAttribute("aria-pressed", "true");
    if (index >= events.length - 1) goTo(0, false, true);
    timer = setInterval(() => { if (index >= events.length - 1) stopPlaying(); else goTo(index + 1, false); }, speedMs);
    goTo(index, false, true);
  }

  function togglePlay() {
    if (playing) stopPlaying(); else startPlaying();
  }

  /** Where the film stands. "Event 11 of 573" alone told nobody how long it still goes on. */
  function showPosition() {
    const last = Math.max(currentBoard?.round ?? 1, overEvent && isInt(overEvent.round) ? overEvent.round : (finalBoard?.round ?? 1));
    const left = Math.round(((events.length - 1 - index) * speedMs) / 1000);
    const time = left <= 0 ? "" : left < 60 ? " · under 1 min left" : ` · ${Math.round(left / 60)} min left`;
    positionText.replaceChildren(el("span", { class: "a-event-no" }, `Event ${index + 1} of ${events.length} · `), // not on a phone: no room
      `Round ${currentBoard?.round ?? 1} of ${last}${time}`);
  }

  function goTo(nextIndex, manual = true, silent = false) {
    if (!events.length || !loaded) return;
    const target = Math.max(0, Math.min(events.length - 1, nextIndex));
    if (manual) stopPlaying();
    index = target;
    const wasPlaying = playing;
    currentBoard = boardAtIndex(checkpoints, events, index);
    if (map && !destroyed) map.update(currentBoard, { animate: false });
    if (wasPlaying && events[index]?.type === "roll" && speedMs >= 800 && map && !destroyed) {
      try { map.showAttack([events[index]]); } catch { /* attack art is decoration */ }
    }
    if (!manual && !silent) replaySound(events[index]);
    showPosition();
    sentenceEl.textContent = currentSentence();
    prevButton.disabled = index === 0;
    nextButton.disabled = index >= events.length - 1;
    const nextImportant = events.findIndex((ev, i) => i > index && important(ev));
    const nextBetrayal = events.findIndex((ev, i) => i > index && ev?.type === "pact_broken");
    importantButton.disabled = nextImportant === -1;
    betrayalButton.disabled = nextBetrayal === -1;
    betrayalButton.hidden = endHidden; // grey, it would tell that nobody breaks a pact any more
    importantButton.dataset.target = String(nextImportant);
    betrayalButton.dataset.target = String(nextBetrayal);
    for (const entry of clusterButtons) entry.button.classList.toggle("a-now", entry.indices.includes(index));
    if (bigPlayButton) bigPlayButton.hidden = playing || index !== 0;
    if (endHidden && endIndex >= 0 && index >= endIndex) hideTheEnd(false);
    if (endOverlay) endOverlay.hidden = !(overEvent && endIndex >= 0 && index >= endIndex);
    renderNarration();
    renderThoughts();
    updateNowLine();
  }

  function renderNarration() {
    clear(narrationList);
    if (!currentBoard) return;
    const before = [];
    const past = endHidden ? 9 : 5; // whoever watches a new game reads what was, never what comes
    for (let j = index; j >= 0 && before.length < past; j -= 1) {
      const s = sentenceFor(j);
      if (s) before.push({ j, s });
    }
    before.reverse();
    const after = [];
    let board = currentBoard;
    for (let j = index + 1; !endHidden && j < events.length && after.length < 4; j += 1) {
      if (isObj(events[j])) board = apply(board, events[j]);
      const s = sentenceFor(j, board);
      if (s) after.push({ j, s });
    }
    const all = [...before, ...after];
    if (!all.length) {
      narrationList.appendChild(el("li", { class: "a-dim" }, "Nothing to read at this moment."));
      return;
    }
    const highlight = before.length ? before[before.length - 1].j : all[0].j;
    let currentEl = null;
    for (const entry of all) {
      const li = el("li", { class: entry.j === highlight ? "a-now" : "" }, entry.s);
      if (entry.j === highlight) currentEl = li;
      narrationList.appendChild(li);
    }
    if (currentEl && narrationPanel) {
      narrationPanel.scrollTop = Math.max(0, currentEl.offsetTop - narrationPanel.clientHeight / 2 + currentEl.clientHeight / 2);
    }
  }

  function renderThoughts() {
    clear(thoughtsBody);
    if (thoughtsRefused) {
      thoughtsBody.appendChild(el("p", {}, "Thoughts open when the game is over."));
      return;
    }
    const turn = currentBoard?.turn;
    const list = Array.isArray(thoughts) ? thoughts.filter((t) => isObj(t) && (t.kind === "thinking" || t.kind === "diary")
      && isInt(turn) && t.seat === turn && typeof t.text === "string" && t.text
      && (typeof t.no !== "number" || t.no <= index + 1)) : [];
    if (!list.length) {
      thoughtsBody.appendChild(el("p", {}, "No thoughts from this player at this moment."));
      return;
    }
    for (const thought of list) {
      thoughtsBody.appendChild(el("p", { class: "a-thought" },
        el("span", { class: "a-thought-kind" }, thought.kind === "diary" ? "Note: " : "Thinking: "),
        thought.kind === "diary" ? withNames(thought.text, gameWorld?.territories, gameNames.map((name, seat) => ({ seat, name }))) : thought.text));
    }
  }

  function chartPoints() {
    const rounds = [...byRound.keys()].sort((a, b) => a - b);
    const series = new Map();
    if (finalBoard) for (const seat of finalBoard.seats) series.set(seat.seat, []);
    for (const round of rounds) {
      const counts = byRound.get(round) || [];
      for (const seat of finalBoard?.seats || []) {
        const at = finalBoard.seats.findIndex((s) => s.seat === seat.seat);
        if (!series.has(seat.seat)) series.set(seat.seat, []);
        series.get(seat.seat).push([round, at >= 0 && typeof counts[at] === "number" ? counts[at] : 0]);
      }
    }
    return { rounds, series };
  }

  const CHART_W = 600; const CHART_H = 90; const CHART_PL = 28; const CHART_PR = 8; const CHART_PT = 8; const CHART_PB = 16;

  function buildChart() {
    clear(chartBox);
    const { rounds, series } = chartPoints();
    if (!rounds.length || !series.size) {
      chartBox.appendChild(el("p", {}, "Not enough game yet for a chart."));
      return;
    }
    const maxY = Math.max(1, ...[...series.values()].flatMap((pts) => pts.map((p) => p[1])));
    const xForRound = (round) => {
      const li = lastIndexByRound.get(round) ?? 0;
      return CHART_PL + fracOf(li) * (CHART_W - CHART_PL - CHART_PR);
    };
    const yFor = (value) => CHART_PT + (1 - value / maxY) * (CHART_H - CHART_PT - CHART_PB);
    const root = svg("svg", { class: "a-chart", viewBox: `0 0 ${CHART_W} ${CHART_H}`, tabindex: "0", role: "img",
      "aria-label": "Lands held by each player, round by round. Activate to jump along the game." });
    for (const value of [0, maxY]) {
      root.appendChild(svg("line", { x1: CHART_PL, y1: yFor(value), x2: CHART_W - CHART_PR, y2: yFor(value), class: "a-chart-grid" }));
      root.appendChild(svg("text", { x: CHART_PL - 6, y: yFor(value) + 4, class: "a-chart-axis", "text-anchor": "end" }, String(value)));
    }
    const step = rounds.length > 16 ? Math.ceil(rounds.length / 12) : 1;
    rounds.forEach((round, i) => {
      if (i % step !== 0 && i !== rounds.length - 1) return;
      root.appendChild(svg("text", { x: xForRound(round), y: CHART_H - 4, class: "a-chart-axis", "text-anchor": "middle" }, `R${round}`));
    });
    for (const [seat, points] of series) {
      if (points.length < 2) continue;
      root.appendChild(svg("polyline", { points: points.map(([r, v]) => `${xForRound(r)},${yFor(v)}`).join(" "), class: "a-chart-line", "data-seat": String(seat) }));
    }
    const clickTo = (clientX) => {
      const rect = root.getBoundingClientRect();
      if (!rect.width) return;
      const fracView = (clientX - rect.left) / rect.width;
      const fracData = (fracView * CHART_W - CHART_PL) / (CHART_W - CHART_PL - CHART_PR);
      goTo(Math.round(Math.max(0, Math.min(1, fracData)) * (events.length - 1)));
    };
    root.addEventListener("click", (e) => clickTo(e.clientX));
    root.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); clickTo(root.getBoundingClientRect().left + root.getBoundingClientRect().width / 2); }
    });
    chartBox.appendChild(root);
    const legend = el("p", { class: "a-legend-line" },
      ...(finalBoard?.seats || []).map((seat) => el("span", { class: `seat-${seat.seat}` }, `${markFor(seat.seat)} ${seatName(finalBoard.seats, seat.seat)} `)));
    chartBox.appendChild(legend);
  }

  function updateNowLine() {
    if (!nowLine || !timelineEl) return;
    const track = timelineEl.querySelector(".a-tl-track");
    if (!track) return;
    const tlRect = timelineEl.getBoundingClientRect();
    const trRect = track.getBoundingClientRect();
    if (!tlRect.width || !trRect.width) return;
    const leftPct = (CHART_PL / CHART_W) + fracOf(index) * ((CHART_W - CHART_PL - CHART_PR) / CHART_W);
    nowLine.style.left = `${trRect.left - tlRect.left + leftPct * trRect.width}px`;
  }

  function itemWord(ev, i) {
    const data = isObj(ev.data) ? ev.data : {};
    const seats = finalBoard?.seats || [];
    const round = isInt(ev.round) ? `, round ${ev.round}` : "";
    if (ev.type === "pact_signed") return `Pact signed: ${seatName(seats, data.a)} and ${seatName(seats, data.b)}${round}`;
    if (ev.type === "pact_broken") return `Pact broken by ${seatName(seats, data.by)} (with ${seatName(seats, data.victim)})${round}`;
    if (ev.type === "eliminated") return `${seatName(seats, data.seat)} was knocked out${isInt(data.by) ? ` by ${seatName(seats, data.by)}` : ""}${round}`;
    if (ev.type === "black_death") return `Black Death struck ${seatName(seats, isInt(data.seat) ? data.seat : ev.seat)}${round}`;
    if (ev.type === "final_plague") return `Final Plague${round}`;
    return `${ev.type} at event ${i + 1}`;
  }

  function showTip(button, text) {
    if (!tipEl) return;
    const tlRect = timelineEl.getBoundingClientRect();
    const r = button.getBoundingClientRect();
    tipEl.textContent = text;
    tipEl.hidden = false;
    tipEl.style.left = `${Math.max(8, Math.min(tlRect.width - 8, r.left - tlRect.left + r.width / 2))}px`;
    tipEl.style.top = `${Math.max(0, r.top - tlRect.top - tipEl.offsetHeight - 6)}px`;
  }

  function buildTimelineRow(track, items) {
    clear(track);
    clusterButtons = clusterButtons.filter((entry) => entry.track !== track);
    if (!items.length) {
      track.appendChild(el("span", { class: "a-tl-empty" }, "None"));
      return;
    }
    const width = track.clientWidth || timelineEl.clientWidth || 600;
    const pxOf = (i) => (CHART_PL / CHART_W + fracOf(i) * ((CHART_W - CHART_PL - CHART_PR) / CHART_W)) * width;
    const clusters = [];
    for (const item of items) {
      const x = pxOf(item.index);
      const last = clusters[clusters.length - 1];
      if (last && x - last.lastX < 14) { last.items.push(item); last.lastX = x; }
      else clusters.push({ lastX: x, items: [item] });
    }
    for (const cluster of clusters) {
      const first = cluster.items[0];
      const types = new Set(cluster.items.map((it) => it.type));
      const broken = cluster.items.some((it) => it.type === "pact_broken");
      const plague = cluster.items.some((it) => it.type === "black_death" || it.type === "final_plague");
      let label; let cls;
      if (cluster.items.length === 1) {
        label = first.symbol; cls = first.cls;
      } else if (track.dataset.row === "pacts") {
        label = `${broken ? "✕" : "✓"}${cluster.items.length}`; cls = broken ? "a-mark-broken" : "a-mark-signed";
      } else {
        label = `${plague ? "☠" : "■"}${cluster.items.length}`; cls = plague ? "a-mark-plague" : "a-mark-out";
      }
      const words = cluster.items.map((it) => itemWord(events[it.index], it.index));
      const text = cluster.items.length === 1 ? words[0] : `${cluster.items.length} events: ${words.join("; ")}`;
      const button = el("button", { type: "button", class: `a-mark ${cls}${cluster.items.length > 1 ? " a-cluster" : ""}`,
        "aria-label": text, title: text,
        onclick: () => {
          const pos = cluster.items.findIndex((it) => it.index === index);
          goTo(pos === -1 ? cluster.items[0].index : cluster.items[(pos + 1) % cluster.items.length].index);
        } }, label);
      button.style.left = `${pxOf(first.index) / Math.max(1, width) * 100}%`;
      button.dataset.count = String(cluster.items.length);
      button.dataset.indices = cluster.items.map((it) => it.index).join(",");
      button.addEventListener("mouseenter", () => showTip(button, text));
      button.addEventListener("mouseleave", () => { if (tipEl) tipEl.hidden = true; });
      button.addEventListener("focus", () => showTip(button, text));
      button.addEventListener("blur", () => { if (tipEl) tipEl.hidden = true; });
      track.appendChild(button);
      clusterButtons.push({ button, indices: cluster.items.map((it) => it.index), track });
    }
    lastTimelineWidth = width;
  }

  function buildTimeline() {
    const pactItems = [];
    const outItems = [];
    events.forEach((ev, i) => {
      if (!isObj(ev)) return;
      if (ev.type === "pact_signed") pactItems.push({ index: i, type: ev.type, symbol: "✓", cls: "a-mark-signed" });
      else if (ev.type === "pact_broken") pactItems.push({ index: i, type: ev.type, symbol: "✕", cls: "a-mark-broken" });
      else if (ev.type === "eliminated") outItems.push({ index: i, type: ev.type, symbol: "■", cls: "a-mark-out" });
      else if (ev.type === "black_death" || ev.type === "final_plague") outItems.push({ index: i, type: ev.type, symbol: "☠", cls: "a-mark-plague" });
    });
    buildTimelineRow(pactsTrack, pactItems);
    buildTimelineRow(outTrack, outItems);
    updateNowLine();
  }

  function reasonShort(reason) {
    const map = { time: "time ran out", agreed: "ended by agreement", replaced: "replaced", last_two: "only two players left", eliminated: "a player was knocked out" };
    return map[reason] || (typeof reason === "string" && reason ? reason : "it ended");
  }

  function buildPacts() {
    clear(pactsScores); clear(pactsGroups);
    const pacts = new Map();
    const order = [];
    events.forEach((ev, i) => {
      if (!isObj(ev) || !isObj(ev.data)) return;
      if (ev.type === "pact_signed" && isInt(ev.data.pact_id)) {
        const entry = { id: ev.data.pact_id, a: ev.data.a, b: ev.data.b, terms: isObj(ev.data.terms) ? ev.data.terms : {},
          signed_round: isInt(ev.round) ? ev.round : null, index: i, status: "active", breakers: [], reason: null, kept: null };
        if (!pacts.has(entry.id)) order.push(entry.id);
        pacts.set(entry.id, entry);
      } else if (ev.type === "pact_broken" && isInt(ev.data.pact_id)) {
        if (!pacts.has(ev.data.pact_id)) { // a secret pact of two others: only its break is told to everybody
          order.push(ev.data.pact_id);
          pacts.set(ev.data.pact_id, { id: ev.data.pact_id, a: ev.data.by, b: ev.data.victim, terms: isObj(ev.data.terms) ? ev.data.terms : {},
            signed_round: null, broken_round: isInt(ev.round) ? ev.round : null, index: i, status: "broken", breakers: [], reason: null, kept: null });
        }
        const entry = pacts.get(ev.data.pact_id);
        entry.status = "broken"; entry.broken_index = i;
        if (isInt(ev.data.by)) entry.breakers.push(ev.data.by); // both can break the same pact
        if (!isObj(entry.terms) || !entry.terms.kind) entry.terms = isObj(ev.data.terms) ? ev.data.terms : entry.terms;
      } else if (ev.type === "pact_ended" && pacts.has(ev.data.pact_id)) {
        const entry = pacts.get(ev.data.pact_id);
        if (entry.status !== "broken") entry.status = "ended";
        entry.reason = typeof ev.data.reason === "string" ? ev.data.reason : null;
        entry.kept = Array.isArray(ev.data.kept) ? ev.data.kept : null;
      }
    });
    if (!order.length) {
      pactsGroups.appendChild(el("p", { class: "a-dim" }, "No pacts were signed in this game."));
      return;
    }
    const seats = finalBoard?.seats || [];
    const keptCount = new Map(); const brokenCount = new Map();
    for (const entry of pacts.values()) {
      if (Array.isArray(entry.kept)) for (const s of entry.kept) keptCount.set(s, (keptCount.get(s) || 0) + 1);
      for (const s of entry.breakers) brokenCount.set(s, (brokenCount.get(s) || 0) + 1);
    }
    const scores = el("ul", { class: "a-pact-scores" });
    for (const seat of seats) {
      scores.appendChild(el("li", { class: `seat-${seat.seat}` }, `${markFor(seat.seat)} ${seatName(seats, seat.seat)}: kept ${keptCount.get(seat.seat) || 0}, broken ${brokenCount.get(seat.seat) || 0}`));
    }
    clear(pactsScores); pactsScores.appendChild(scores);
    const groups = new Map();
    for (const id of order) {
      const pact = pacts.get(id);
      const key = [pact.a, pact.b].filter(isInt).sort((x, y) => x - y).join(":");
      if (!key) continue;
      if (!groups.has(key)) groups.set(key, { a: Math.min(pact.a, pact.b), b: Math.max(pact.a, pact.b), entries: [] });
      groups.get(key).entries.push(pact);
    }
    let groupNo = 0;
    for (const group of groups.values()) {
      groupNo += 1;
      const brokenEntries = group.entries.filter((p) => p.status === "broken");
      const byBreaker = new Map();
      for (const p of brokenEntries) for (const s of p.breakers) byBreaker.set(s, (byBreaker.get(s) || 0) + 1);
      let headerText = `${seatName(seats, group.a)} and ${seatName(seats, group.b)}: ${group.entries.length} pact${group.entries.length === 1 ? "" : "s"}, ${brokenEntries.length} broken`;
      if (byBreaker.size === 1) headerText += ` by ${seatName(seats, [...byBreaker.keys()][0])}`;
      else if (byBreaker.size > 1) headerText += ` (${[...byBreaker.entries()].map(([s, n]) => `${seatName(seats, s)} ${n}`).join(", ")})`;
      const listId = `a-pact-group-${groupNo}`;
      const list = el("ul", { class: "a-pact-group-list", id: listId });
      list.hidden = true;
      for (const pact of group.entries) {
        const lastRound = isInt(pact.signed_round) && isInt(pact.terms.rounds) ? pact.signed_round + pact.terms.rounds : null;
        let line = isInt(pact.broken_round) ? `Round ${pact.broken_round}: secret ${kindWord(pact.terms)}`
          : `Round ${isInt(pact.signed_round) ? pact.signed_round : "?"}: ${kindWord(pact.terms)}${lastRound !== null ? ` until ${lastRound}` : " pact"}`;
        if (pact.status === "broken") {
          line += `, broken by ${pact.breakers.map((s) => seatName(seats, s)).join(" and ")}`;
          const lost = pact.breakers.reduce((sum, s) => sum + stakeAmount(pact.terms, s), 0);
          if (lost > 0) line += `, deposit ${lost} lost`;
        } else if (pact.status === "ended") {
          line += pact.kept && pact.kept.length ? `, kept by ${pact.kept.map((s) => seatName(seats, s)).join(" and ")}` : `, ${reasonShort(pact.reason)}`;
        } else {
          line += ", still in force";
        }
        list.appendChild(el("li", {}, el("button", { type: "button", class: "a-pact-line", onclick: () => goTo(pact.index) }, line)));
      }
      const groupButton = el("button", { type: "button", class: "a-pact-group", "aria-expanded": "false", "aria-controls": listId,
        onclick: () => { const open = list.hidden; list.hidden = !open; groupButton.setAttribute("aria-expanded", String(open)); } }, headerText);
      pactsGroups.appendChild(el("div", { class: "a-pact-group-wrap" }, groupButton, list));
    }
  }

  /** Somebody watches a new game that simple bots have already played out: nothing on the page tells the end before it comes. */
  function hideTheEnd(hidden) {
    endHidden = hidden;
    root.classList.toggle("a-fresh", hidden);
    showEndButton.hidden = !hidden;
    if (hidden) activateTab(tabs[0]);
    buildHeader();
    betrayalButton.hidden = hidden;
    renderNarration();
    if (!hidden) { buildChart(); buildTimeline(); updateNowLine(); } // they had no width while hidden
  }

  function buildHeader() {
    const seats = finalBoard?.seats || [];
    if (endHidden) {
      resultLine.textContent = "Who will win?";
      clear(rankingList);
      seats.forEach((s) => rankingList.appendChild(el("li", { class: `seat-${s.seat}` }, `${markFor(s.seat)} ${seatName(seats, s.seat)}`, playedBy(s.seat))));
      return;
    }
    const rounds = overEvent && isInt(overEvent.round) ? overEvent.round : (finalBoard?.round ?? 1);
    if (overEvent) {
      const data = isObj(overEvent.data) ? overEvent.data : {};
      resultLine.textContent = isInt(data.winner) ? `${markFor(data.winner)} ${seatName(seats, data.winner)} won · ${rounds} ${rounds === 1 ? "round" : "rounds"}`
        : `No winner · ${rounds} ${rounds === 1 ? "round" : "rounds"}`;
      const ranking = Array.isArray(data.ranking) ? data.ranking : [];
      clear(rankingList);
      if (ranking.length) ranking.forEach((seat, i) => rankingList.appendChild(el("li", { class: `seat-${seat}` }, `${i + 1}. ${markFor(seat)} ${seatName(seats, seat)}`, playedBy(seat))));
    } else {
      resultLine.textContent = `Still playing · Round ${rounds}`;
      clear(rankingList);
      const standing = seats.map((s) => ({ seat: s.seat, lands: finalBoard.owner.filter((o) => o === s.seat).length }))
        .sort((a, b) => b.lands - a.lands || a.seat - b.seat);
      standing.forEach((s, i) => rankingList.appendChild(el("li", { class: `seat-${s.seat}` }, `${i + 1}. ${markFor(s.seat)} ${seatName(seats, s.seat)}`)));
    }
    if (endWinnerText && overEvent && isInt(overEvent.data?.winner)) {
      endWinnerText.textContent = `${markFor(overEvent.data.winner)} ${seatName(seats, overEvent.data.winner)} wins`;
    }
  }

  function activateTab(tab) {
    for (const entry of tabs) {
      const active = entry === tab;
      entry.button.setAttribute("aria-selected", String(active));
      entry.panel.hidden = !active;
    }
  }

  // DOM first, data second: every control exists while loading.
  const root = el("div", { class: "a" });
  const resultLine = el("h1", { class: "a-result-line", tabindex: -1 }, "Replay");
  /** Who sat there: the server tells it only when the game is over (or the thoughts are open). */
  function playedBy(seat) {
    const entry = seatsShown.find((item) => item?.seat === seat);
    if (!entry || entry.kind === "person") return null;
    const who = entry.kind === "llm" ? entry.model : entry.bot ? `bot ${entry.bot}` : null;
    return who ? el("span", { class: "a-by" }, ` (${who})`) : null;
  }
  const rankingList = el("ol", { class: "a-ranking", "aria-label": "Final ranking" });
  const showEndButton = el("button", { type: "button", class: "btn small", hidden: true, onclick: () => hideTheEnd(false) }, "Show the result");
  const header = el("header", { class: "a-header" }, resultLine, rankingList, soundButton,
    el("nav", { class: "a-nav" }, showEndButton,
      el("a", { class: "btn small", href: "#/" }, "Start menu"),
      el("a", { class: "btn small", href: "#/scores" }, "Scores")));
  const mapBox = el("div", { class: "a-map", "aria-label": "Map" });
  const bigPlayButton = el("button", { type: "button", class: "a-big-play primary", onclick: () => startPlaying() }, "▶ Play");
  mapBox.appendChild(bigPlayButton);
  const endWinnerText = el("p", { class: "a-end-winner" }, "Winner");
  const endOverlay = el("div", { class: "a-end", hidden: true }, endWinnerText,
    el("div", { class: "row" },
      el("button", { type: "button", class: "btn primary small", onclick: () => { stopPlaying(); goTo(0, false, true); startPlaying(); } }, "Play again"),
      el("a", { class: "btn small", href: "#/" }, "Start menu")));
  mapBox.appendChild(endOverlay);
  const sentenceEl = el("p", { class: "a-sentence", "aria-live": "polite" }, "Loading…");
  const positionText = el("p", { class: "a-position" }, "Loading…");
  const forkButton = el("button", { type: "button", class: "btn small a-fork", hidden: true,
    "aria-label": "Play on from here", onclick: () => playOnFromHere() }, "Play on from here");
  const sentenceRow = el("div", { class: "a-sentence-row" }, sentenceEl, positionText, forkButton);
  const chartBox = el("div", { class: "a-chart-box" });
  const pactsTrack = el("div", { class: "a-tl-track", "data-row": "pacts" });
  const outTrack = el("div", { class: "a-tl-track", "data-row": "out" });
  const nowLine = el("div", { class: "a-nowline", "aria-hidden": "true" });
  const tipEl = el("div", { class: "a-tip", hidden: true, "aria-hidden": "true" });
  const timelineEl = el("div", { class: "a-timeline", "aria-label": "Timeline" },
    el("div", { class: "a-tl-row" }, el("span", { class: "a-tl-label" }, "Lands"), chartBox),
    el("div", { class: "a-tl-row" }, el("span", { class: "a-tl-label" }, "Pacts"), pactsTrack),
    el("div", { class: "a-tl-row" }, el("span", { class: "a-tl-label" }, "Knocked out and plague"), outTrack),
    nowLine, tipEl);
  const prevButton = el("button", { type: "button", class: "btn small", "aria-label": "Previous event", onclick: () => goTo(index - 1) }, "◀ Step back");
  const nextButton = el("button", { type: "button", class: "btn small", "aria-label": "Next event", onclick: () => goTo(index + 1) }, "Step on ▶");
  const playButton = el("button", { type: "button", class: "btn small primary", "aria-pressed": "false", disabled: true, onclick: () => togglePlay() }, "Play");
  const importantButton = el("button", { type: "button", class: "btn small", "aria-label": "Next important moment", onclick: () => { const t = Number(importantButton.dataset.target); if (t >= 0) goTo(t); } }, "Next important");
  const betrayalButton = el("button", { type: "button", class: "btn small", onclick: () => { const t = Number(betrayalButton.dataset.target); if (t >= 0) goTo(t); } }, "Next betrayal");
  const speedGroup = el("div", { class: "a-speed", role: "group", "aria-label": "Play speed" });
  const speedButtons = [];
  for (const [label, ms] of [["Slow", 800], ["Normal", 400], ["Fast", 200]]) {
    const b = el("button", { type: "button", class: "btn small", "aria-pressed": String(ms === speedMs),
      onclick: () => {
        speedMs = ms;
        if (events.length && loaded) showPosition();
        for (const other of speedButtons) other.setAttribute("aria-pressed", String(other === b));
        if (playing) { clearInterval(timer); timer = setInterval(() => { if (index >= events.length - 1) stopPlaying(); else goTo(index + 1, false); }, speedMs); }
      } }, label);
    speedButtons.push(b); speedGroup.appendChild(b);
  }
  const controls = el("div", { class: "a-controls", "aria-label": "Replay controls" },
    prevButton, playButton, nextButton, speedGroup, importantButton, betrayalButton);
  const narrationList = el("ul", { class: "a-narration" });
  const narrationPanel = el("section", { class: "a-tabpanel", role: "tabpanel", "aria-label": "What happened" }, narrationList);
  const thoughtsBody = el("div", {});
  const thoughtsPanel = el("section", { class: "a-tabpanel", role: "tabpanel", "aria-label": "Thoughts" }, thoughtsBody);
  const pactsScores = el("div", {});
  const pactsGroups = el("div", {});
  const pactsPanel = el("section", { class: "a-tabpanel", role: "tabpanel", "aria-label": "Pacts" }, pactsScores, pactsGroups);
  const interviewsPanel = el("section", { class: "a-tabpanel", role: "tabpanel", "aria-label": "Interviews" });
  const tabs = [
    { label: "What happened", panel: narrationPanel },
    { label: "Thoughts", panel: thoughtsPanel },
    { label: "Pacts", panel: pactsPanel },
    { label: "Interviews", panel: interviewsPanel },
  ];
  const tablist = el("div", { class: "a-tabs", role: "tablist", "aria-label": "Replay details" });
  for (const tab of tabs) {
    tab.button = el("button", { type: "button", class: "a-tab", role: "tab", "aria-selected": "false",
      onclick: () => activateTab(tab) }, tab.label);
    tab.panel.setAttribute("aria-labelledby", "");
    tablist.appendChild(tab.button);
  }
  activateTab(tabs[0]);
  const hlPlayButton = el("button", { type: "button", class: "btn small a-hl-play", "aria-pressed": "false",
    onclick: () => toggleHighlights() }, "Play the highlights");
  const hlList = el("ul", { class: "a-hl-list" });
  const hlFold = el("details", { class: "a-highlights", open: true }, el("summary", {}, "Highlights"), hlPlayButton, hlList);
  if (typeof window.matchMedia === "function" && window.matchMedia("(max-width: 640px)").matches) hlFold.open = false;
  const sideCol = el("aside", { class: "panel a-side", "aria-label": "Replay details" }, hlFold, tablist, narrationPanel, thoughtsPanel, pactsPanel, interviewsPanel);
  const mainCol = el("div", { class: "a-main" }, mapBox, sentenceRow, timelineEl, controls);
  root.append(header, el("div", { class: "a-layout" }, mainCol, sideCol));
  clear(container);
  container.appendChild(root);

  function onKey(event) {
    const target = event.target;
    if (soundPanelEl && event.key === "Escape") { closeSoundPanel(); return; }
    if (soundPanelEl && target && typeof target.closest === "function" && soundPanelEl.contains(target)) return;
    if (!target || typeof target.closest !== "function") return;
    if (!container.contains(target) && target !== document.body) return;
    if (target.closest("input, select, textarea")) return;
    if (String(event.key || "").toLowerCase() === "m") { toggleMute(); return; }
    if (target.closest(".a-tab")) {
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        const i = tabs.findIndex((t) => t.button === target);
        const next = tabs[(i + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
        activateTab(next); next.button.focus();
      }
      return;
    }
    if (target.closest(".pb-map")) return;
    if (event.key === "ArrowLeft") { event.preventDefault(); goTo(index - 1); }
    else if (event.key === "ArrowRight") { event.preventDefault(); goTo(index + 1); }
    else if (event.key === " " && !target.closest("button, a, [role='button']")) { event.preventDefault(); togglePlay(); }
  }
  document.addEventListener("keydown", onKey);

  (async () => {
    let loadedView;
    try {
      loadedView = await loadView(id);
    } catch (error) {
      if (destroyed) return;
      stopPlaying();
      toast(error?.message || "The replay could not be loaded.", "error");
      clear(container);
      container.appendChild(messagePanel("This replay could not be loaded", error?.message || "The server did not answer. Your games are safe on the server.",
        true, "Try again", () => { location.reload(); }));
      return;
    }
    if (destroyed) return;
    const view = isObj(loadedView) ? loadedView : {};
    gameWorld = view.world || null;
    gameSettings = view.settings || null;
    seatsShown = Array.isArray(view.seats) ? view.seats : [];
    events = Array.isArray(view.events) ? view.events.filter(isObj) : [];
    viewerSeat = isInt(view.you?.seat) ? view.you.seat : null;
    // Holding the host token grants the fork, whatever view the page is showing (a seat view
    // is preferred when both are stored, but the host token still works for api.fork).
    if ((isObj(view.you) && view.you.role === "host") || Boolean(tokens.forGame(id)?.host)) {
      forkButton.hidden = false;
      if (view.phase !== "over" && !view.you?.minds_open) { // a copy would show the secrets of the others
        forkButton.disabled = true;
        forkButton.title = "Possible when the game is over: people are playing it.";
      }
    }
    const startedEvent = events.find((ev) => ev?.type === "game_started");
    gameNames = startedEvent && Array.isArray(startedEvent.data?.names) ? startedEvent.data.names : null;
    void voice.available().then((ok) => { if (!destroyed) speechReady = Boolean(ok); }).catch(() => {});
    if (!view.world || !events.length) {
      toast("This game has no replay yet.", "error");
      clear(container);
      container.appendChild(messagePanel("No replay yet", "This game has no events to show yet. Come back once it has started.",
        false, null, null));
      return;
    }
    try {
      const thoughtData = await api.thoughts(id);
      thoughts = Array.isArray(thoughtData?.thoughts) ? thoughtData.thoughts : [];
    } catch {
      thoughtsRefused = true; thoughts = [];
    }
    if (destroyed) return;
    const built = buildCheckpoints(view.world, events);
    checkpoints = built.checkpoints; finalBoard = built.finalBoard; byRound = built.byRound; lastIndexByRound = built.lastIndexByRound;
    overEvent = [...events].reverse().find((ev) => ev?.type === "game_over") || null;
    endIndex = overEvent ? events.indexOf(overEvent) : -1;
    try {
      map = createMap(mapBox, view.world, currentTheme());
    } catch {
      mapBox.appendChild(el("p", {}, "The map could not be drawn."));
    }
    buildHeader();
    buildChart();
    buildTimeline();
    buildPacts();
    buildHighlights();
    try { interviewHandle?.destroy(); } catch { /* already gone */ }
    interviewHandle = mountInterviews(interviewsPanel, id, seatsShown,
      { emptyText: "No AI played this game, so there are no interviews." });
    loaded = true;
    playButton.disabled = false;
    goTo(0, false, true);
    if (store.get("pactbreaker.replay.play", null) === id) { // just started on the new game page
      store.set("pactbreaker.replay.play", null);
      if (overEvent) hideTheEnd(true);
      startPlaying();
    }
    if ("ResizeObserver" in window && timelineEl) {
      resizeObserver = new ResizeObserver(() => {
        if (!loaded || destroyed) return;
        const w = pactsTrack.clientWidth || 0;
        if (w && Math.abs(w - lastTimelineWidth) > 3) buildTimeline();
        updateNowLine();
      });
      resizeObserver.observe(timelineEl);
    }
  })();

  return {
    destroy() {
      destroyed = true;
      stopPlaying();
      stopHighlights();
      voice.stop(); // leaving the page stops everything
      closeSoundPanel();
      document.removeEventListener("keydown", onKey);
      try { resizeObserver?.disconnect(); } catch { /* already gone */ }
      try { interviewHandle?.destroy(); } catch { /* already gone */ }
      try { map?.destroy(); } catch { /* already gone */ }
    },
  };
}


// ---------------------------------------------------------------- scores

const SCORE_HELP = {
  rank: "Rank: the place in this list, best rating first. It changes when the sort changes.",
  player: "Player: who is rated. A model at a different thinking level or with a different personality is a separate entry.",
  rating: "Elo: a score that rises when you beat stronger players and falls when you lose. It means little with fewer than 10 games.",
  games: "Games: how many counted games this entry has played. Fewer than 10 games means little.",
  wins: "Wins: games against other setups where this entry finished ahead, counted one per duel.",
  losses: "Losses: counted games where another setup finished ahead, one per duel.",
  ties: "Ties: counted games where this entry finished level with another setup.",
};

function showScores(container) {
  let destroyed = false;
  clear(container);
  const loading = el("main", { class: "panel stack a-panel" }, el("h1", { tabindex: -1 }, "Scores"), el("p", {}, "Loading the scores…"));
  container.appendChild(loading);

  async function load() {
    let data;
    try {
      data = await api.scoreboard();
    } catch (error) {
      if (destroyed) return;
      toast(error?.message || "The scores could not be loaded.", "error");
      clear(container);
      container.appendChild(messagePanel("Scores could not be loaded", error?.message || "The server did not answer. Please try again.",
        true, "Try again", () => load()));
      return;
    }
    if (destroyed) return;
    const rows = Array.isArray(data?.rows) ? data.rows.filter(isObj) : [];
    const root = el("div", { class: "a" });
    root.appendChild(pageHead("Scores"));
    root.appendChild(el("p", {}, "Ratings with fewer than 10 games mean little. Play more games before trusting the order."));
    if (!rows.length) {
      root.appendChild(el("main", { class: "panel stack a-panel" },
        el("h2", {}, "No scores yet"),
        el("p", {}, "No games have been counted yet. Play a game and its result will show up here."),
        el("div", { class: "row" }, el("a", { class: "btn primary", href: "#/" }, "Go to the start menu"))));
      root.appendChild(habitsSection());
      clear(container); container.appendChild(root);
      return;
    }
    const helpText = el("p", { class: "a-help-text", "aria-live": "polite" }, "Choose a (?) next to a column name for what it means.");
    const helpList = el("ul", { class: "a-score-helps" },
      ...Object.entries(SCORE_HELP).map(([key, text]) => el("li", {}, el("strong", {}, `${{ rank: "Rank", player: "Player", rating: "Elo", games: "Games", wins: "Wins", losses: "Losses", ties: "Ties" }[key] || key}: `), text.slice(text.indexOf(": ") + 2))));
    const columns = [
      { key: "rank", label: "Rank", numeric: false },
      { key: "player", label: "Player", numeric: false },
      { key: "rating", label: "Elo", numeric: true },
      { key: "games", label: "Games", numeric: true },
      { key: "wins", label: "Wins", numeric: true },
      { key: "losses", label: "Losses", numeric: true },
      { key: "ties", label: "Ties", numeric: true },
    ];
    let sortKey = "rating"; let sortDir = -1; // descending Elo
    const tbody = el("tbody", {});
    const table = el("table", { class: "a-table" }, el("thead", {}), tbody);
    // At phone width the header row with its sort buttons is hidden: this bar takes its place there.
    const sortBar = el("div", { class: "a-sortbar", role: "group", "aria-label": "Sort by" });
    function cellValue(row, key) {
      if (key === "player") return parseSetup(row.setup);
      if (key === "rank") return -(typeof row.rating === "number" ? row.rating : 0); // the best rating is the first place
      if (key === "rating") return typeof row.rating === "number" ? row.rating : 0;
      if (key === "games" || key === "wins" || key === "losses" || key === "ties") return typeof row[key] === "number" ? row[key] : 0;
      return 0;
    }
    function sortBy(col) {
      if (sortKey === col.key) sortDir *= -1;
      else { sortKey = col.key; sortDir = col.numeric ? -1 : 1; }
      renderTable();
    }
    function renderSortBar() {
      clear(sortBar);
      sortBar.appendChild(el("span", { class: "a-sortbar-label" }, "Sort by:"));
      for (const col of columns.filter((entry) => entry.key !== "rank")) {
        sortBar.appendChild(el("button", {
          type: "button", class: "btn small a-sort-btn",
          "aria-label": `Sort by ${col.label}`, "aria-pressed": sortKey === col.key ? "true" : "false",
          onclick: () => sortBy(col),
        }, col.label + (sortKey === col.key ? (sortDir < 0 ? " ▼" : " ▲") : "")));
      }
    }
    function renderTable() {
      const sorted = rows.slice().sort((a, b) => {
        const av = cellValue(a, sortKey); const bv = cellValue(b, sortKey);
        const cmp = typeof av === "string" ? av.localeCompare(bv) : av - bv;
        if (cmp !== 0) return cmp * sortDir;
        const ra = typeof a.rating === "number" ? a.rating : 0; const rb = typeof b.rating === "number" ? b.rating : 0;
        return rb - ra || String(a.setup || "").localeCompare(String(b.setup || ""));
      });
      clear(tbody);
      sorted.forEach((row, i) => {
        const cells = [
          [String(sortKey === "rank" && sortDir < 0 ? sorted.length - i : i + 1), "Rank"], [parseSetup(row.setup), "Player"],
          [String(typeof row.rating === "number" ? Math.round(row.rating) : "—"), "Elo"],
          [String(typeof row.games === "number" ? row.games : 0), "Games"],
          [String(typeof row.wins === "number" ? row.wins : 0), "Wins"],
          [String(typeof row.losses === "number" ? row.losses : 0), "Losses"],
          [String(typeof row.ties === "number" ? row.ties : 0), "Ties"],
        ];
        tbody.appendChild(el("tr", { class: "a-score-row" }, ...cells.map(([text, label]) =>
          el("td", { "data-label": label }, text))));
      });
      const thead = table.querySelector("thead");
      clear(thead);
      thead.appendChild(el("tr", {}, ...columns.map((col) => {
        const helpButton = el("button", { type: "button", class: "a-help", "aria-label": `Help: ${col.label}`, "aria-expanded": "false",
          onclick: () => { helpText.textContent = SCORE_HELP[col.key]; } }, "(?)");
        const th = el("th", { scope: "col", "aria-sort": sortKey === col.key ? (sortDir < 0 ? "descending" : "ascending") : "none" },
          el("button", { type: "button", class: "a-sort", "aria-label": `Sort by ${col.label}`, onclick: () => sortBy(col) },
            col.label + (sortKey === col.key ? (sortDir < 0 ? " ▼" : " ▲") : "")), " ", helpButton);
        return th;
      })));
      renderSortBar();
    }
    renderTable();
    root.append(helpText, sortBar, el("div", { class: "a-table-wrap" }, table), helpList, habitsSection());
    clear(container); container.appendChild(root);
  }

  load();
  return { destroy() { destroyed = true; } };
}
