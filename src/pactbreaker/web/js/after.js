// after.js — replay (#/replay/ID) and scores (#/scores). Plain words, theme colours only.

import { api, admin, tokens, ApiError } from "./api.js";
import { apply, boardAt, describe, important, MARKS } from "./board.js";
import { createMap } from "./map.js";
import { current as currentTheme } from "./themes.js";
import { clear, el, svg, toast } from "./ui.js";

const CSS_HREF = new URL("../css/after.css", import.meta.url).href;
let cssAdded = false;

function ensureCss() {
  if (cssAdded) return;
  cssAdded = true;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  document.head.appendChild(link);
}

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

function reasonWord(reason) {
  const map = { time: "time ran out", agreed: "the players agreed to end it", replaced: "it was replaced",
    last_two: "only two players were left", eliminated: "a player was knocked out" };
  return map[reason] || (typeof reason === "string" && reason ? reason : "it ended");
}

function stakeAmount(terms, seat) {
  if (!isObj(terms) || !isObj(terms.stakes) || !isInt(seat)) return 0;
  const value = terms.stakes[seat] ?? terms.stakes[String(seat)];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function pactDetail(terms, seats) {
  if (!isObj(terms)) return "";
  if (terms.kind === "joint_target" && isInt(terms.target)) return ` against ${seatName(seats, terms.target)}`;
  if (terms.kind === "shared_border" && isInt(terms.max_armies)) return `, at most ${terms.max_armies} armies on the border`;
  return "";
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
  ensureCss();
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
  try {
    return await api.view(id);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 404 || !admin.has()) throw error;
    let opened;
    try {
      opened = await api.openGame(id);
    } catch (openError) {
      if (openError instanceof ApiError && openError.status === 409) return api.view(id);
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
  let board = checkpoints[0].board;
  for (let i = 0; i < events.length; i += 1) {
    board = apply(board, events[i]);
    if (board.seats.length && Array.isArray(board.owner)) {
      const counts = board.seats.map((s) => board.owner.filter((o) => o === s.seat).length);
      const round = isInt(events[i]?.round) ? events[i].round : board.round;
      if (isInt(round)) byRound.set(round, counts);
    }
    if ((i + 1) % 100 === 0) checkpoints.push({ count: i + 1, board });
  }
  return { checkpoints, finalBoard: board, byRound };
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
  let events = [];
  let view = null;
  let thoughts = [];
  let thoughtsRefused = false;
  let checkpoints = [];
  let finalBoard = null;
  let byRound = new Map();
  let currentBoard = null;
  let markerButtons = [];

  clear(container);
  const loading = el("main", { class: "panel stack a-panel" }, el("h1", { tabindex: -1 }, "Replay"), el("p", {}, "Loading the replay…"));
  container.appendChild(loading);

  function stopPlaying() {
    playing = false;
    if (timer !== null) { clearInterval(timer); timer = null; }
    if (playButton) { playButton.textContent = "Play"; playButton.setAttribute("aria-pressed", "false"); }
  }

  function goTo(nextIndex, manual = true) {
    if (!events.length) return;
    const target = Math.max(0, Math.min(events.length - 1, nextIndex));
    if (manual) stopPlaying();
    index = target;
    currentBoard = boardAtIndex(checkpoints, events, index);
    if (map && !destroyed) map.update(currentBoard, { animate: false });
    positionText.textContent = `Event ${index + 1} of ${events.length} · Round ${currentBoard.round} · ${isInt(currentBoard.turn) ? `${seatName(currentBoard.seats, currentBoard.turn)}'s turn` : "No turn yet"}`;
    range.value = String(index);
    for (const entry of markerButtons) entry.button.classList.toggle("a-now", entry.index === index);
    prevButton.disabled = index === 0;
    nextButton.disabled = index >= events.length - 1;
    const nextImportant = events.findIndex((ev, i) => i > index && important(ev));
    const nextBetrayal = events.findIndex((ev, i) => i > index && ev?.type === "pact_broken");
    importantButton.disabled = nextImportant === -1;
    betrayalButton.disabled = nextBetrayal === -1;
    importantButton.dataset.target = String(nextImportant);
    betrayalButton.dataset.target = String(nextBetrayal);
    renderNarration();
    renderThoughts();
    updateChartNow();
  }

  function renderNarration() {
    clear(narrationList);
    if (!currentBoard) return;
    const from = Math.max(0, index - 4);
    const to = Math.min(events.length - 1, index + 4);
    let shown = 0;
    for (let j = from; j <= to; j += 1) {
      const ev = events[j];
      if (!isObj(ev)) continue;
      const data = isObj(ev.data) ? ev.data : {};
      const isSpeech = (ev.type === "message" || ev.type === "reply") && typeof data.text === "string" && data.text;
      const line = el("li", { class: j === index ? "a-now" : "" });
      if (j === index) line.appendChild(el("span", { class: "a-now-chip" }, "Now"));
      if (isSpeech) {
        line.appendChild(el("span", { class: "a-say" }, `${markFor(data.from)} ${seatName(currentBoard.seats, data.from)} says: `));
        line.appendChild(el("q", {}, data.text));
        shown += 1;
      } else {
        const sentence = describe(ev, currentBoard);
        if (sentence) { line.appendChild(document.createTextNode(sentence)); shown += 1; }
      }
      if (line.childNodes.length) narrationList.appendChild(line);
    }
    if (!shown) narrationList.appendChild(el("li", { class: "a-dim" }, "Nothing to read at this moment."));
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
        el("span", { class: "a-thought-kind" }, thought.kind === "diary" ? "Diary: " : "Thinking: "),
        thought.text));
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

  function buildChart() {
    clear(chartBox);
    const { rounds, series } = chartPoints();
    if (!rounds.length || !series.size) {
      chartBox.appendChild(el("p", {}, "Not enough game yet for a chart."));
      return;
    }
    const width = 620; const height = 230; const padL = 36; const padR = 12; const padT = 14; const padB = 30;
    const maxY = Math.max(1, ...[...series.values()].flatMap((pts) => pts.map((p) => p[1])));
    const xFor = (round) => rounds.length === 1 ? padL + (width - padL - padR) / 2
      : padL + ((round - rounds[0]) / (rounds[rounds.length - 1] - rounds[0])) * (width - padL - padR);
    const yFor = (value) => padT + (1 - value / maxY) * (height - padT - padB);
    const root = svg("svg", { class: "a-chart", viewBox: `0 0 ${width} ${height}`, tabindex: "0", role: "img",
      "aria-label": "Lands held by each player, round by round. Activate to jump to a round." });
    for (const value of [0, maxY]) {
      root.appendChild(svg("line", { x1: padL, y1: yFor(value), x2: width - padR, y2: yFor(value), class: "a-chart-grid" }));
      const label = svg("text", { x: padL - 6, y: yFor(value) + 4, class: "a-chart-axis", "text-anchor": "end" }, String(value));
      root.appendChild(label);
    }
    for (const round of rounds) {
      const label = svg("text", { x: xFor(round), y: height - 8, class: "a-chart-axis", "text-anchor": "middle" }, `R${round}`);
      root.appendChild(label);
    }
    chartNowLine = svg("line", { x1: padL, y1: padT, x2: padL, y2: height - padB, class: "a-chart-now" });
    root.appendChild(chartNowLine);
    for (const [seat, points] of series) {
      if (points.length < 2) continue;
      root.appendChild(svg("polyline", { points: points.map(([r, v]) => `${xFor(r)},${yFor(v)}`).join(" "), class: "a-chart-line", "data-seat": String(seat) }));
    }
    root.addEventListener("click", (event) => {
      const rect = root.getBoundingClientRect();
      if (!rect.width) return;
      const round = Math.round(rounds[0] + ((event.clientX - rect.left) / rect.width * width - padL) / (width - padL - padR) * (rounds[rounds.length - 1] - rounds[0]));
      const targetRound = rounds.reduce((best, r) => Math.abs(r - round) < Math.abs(best - round) ? r : best, rounds[0]);
      let target = events.findIndex((ev) => ev?.round === targetRound);
      if (target === -1) target = 0;
      // go to the last event of that round, so the chart point matches the map
      for (let i = events.length - 1; i >= 0; i -= 1) { if (events[i]?.round === targetRound) { target = i; break; } }
      goTo(target);
    });
    chartBox.appendChild(root);
    const legend = el("ul", { class: "a-legend" });
    for (const seat of finalBoard?.seats || []) {
      legend.appendChild(el("li", {}, el("span", { class: "a-swatch", "data-seat": String(seat.seat) }, markFor(seat.seat)),
        ` ${seatName(finalBoard.seats, seat.seat)}`));
    }
    chartBox.appendChild(legend);
  }

  let chartNowLine = null;
  function updateChartNow() {
    if (!chartNowLine || !currentBoard) return;
    const { rounds } = chartPoints();
    if (!rounds.length || !rounds.includes(currentBoard.round)) { chartNowLine.style.display = "none"; return; }
    const width = 620; const padL = 36; const padR = 12;
    const x = rounds.length === 1 ? padL + (width - padL - padR) / 2
      : padL + ((currentBoard.round - rounds[0]) / (rounds[rounds.length - 1] - rounds[0])) * (width - padL - padR);
    chartNowLine.setAttribute("x1", String(x)); chartNowLine.setAttribute("x2", String(x));
    chartNowLine.style.display = "";
  }

  function buildPacts() {
    clear(pactsList);
    const pacts = new Map();
    const order = [];
    events.forEach((ev, i) => {
      if (!isObj(ev) || !isObj(ev.data)) return;
      if (ev.type === "pact_signed" && isInt(ev.data.pact_id)) {
        const entry = { id: ev.data.pact_id, a: ev.data.a, b: ev.data.b, terms: isObj(ev.data.terms) ? ev.data.terms : {},
          signed_round: isInt(ev.round) ? ev.round : null, index: i, status: "active", broken_by: null, reason: null, kept: null };
        if (!pacts.has(entry.id)) order.push(entry.id);
        pacts.set(entry.id, entry);
      } else if (ev.type === "pact_broken" && pacts.has(ev.data.pact_id)) {
        const entry = pacts.get(ev.data.pact_id);
        entry.status = "broken"; entry.broken_by = ev.data.by ?? null; entry.broken_index = i;
        if (!isObj(entry.terms) || !entry.terms.kind) entry.terms = isObj(ev.data.terms) ? ev.data.terms : entry.terms;
      } else if (ev.type === "pact_ended" && pacts.has(ev.data.pact_id)) {
        const entry = pacts.get(ev.data.pact_id);
        if (entry.status !== "broken") entry.status = "ended";
        entry.reason = typeof ev.data.reason === "string" ? ev.data.reason : null;
        entry.kept = Array.isArray(ev.data.kept) ? ev.data.kept : null;
      }
    });
    if (!order.length) {
      pactsList.appendChild(el("li", { class: "a-dim" }, "No pacts were signed in this game."));
      return;
    }
    const seats = finalBoard?.seats || [];
    for (const id of order) {
      const pact = pacts.get(id);
      const lastRound = isInt(pact.signed_round) && isInt(pact.terms.rounds) ? pact.signed_round + pact.terms.rounds : null;
      const details = [`Until the end of round ${lastRound}.`];
      if (pact.terms.secret) details.push("Secret.");
      if (lastRound === null) details.push("No end round given.");
      const detail = pactDetail(pact.terms, seats);
      if (detail) details.push(detail.trim());
      const stakeText = [pact.a, pact.b].map((seat) => stakeAmount(pact.terms, seat)).filter((n) => n > 0);
      let statusLine;
      if (pact.status === "broken") {
        const lost = stakeAmount(pact.terms, pact.broken_by);
        statusLine = `Broken by ${seatName(seats, pact.broken_by)}. ${lost > 0 ? `Deposit lost: ${lost} armies.` : "No deposit was lost."}`;
      } else if (pact.status === "ended") {
        statusLine = pact.kept && pact.kept.length ? `Kept by ${pact.kept.map((s) => seatName(seats, s)).join(" and ")}.`
          : `Ended: ${reasonWord(pact.reason)}.`;
      } else {
        statusLine = "Still in force when the replay ends.";
        if (stakeText.length) statusLine += ` Deposit held: ${stakeText.join(", ")} armies.`;
      }
      const button = el("button", { type: "button", class: "a-pact", onclick: () => goTo(pact.index) },
        el("span", { class: "a-pact-who" }, `${markFor(pact.a)} ${seatName(seats, pact.a)} and ${markFor(pact.b)} ${seatName(seats, pact.b)}`),
        el("span", { class: "a-pact-kind" }, `a ${kindWord(pact.terms)} pact`),
        el("span", { class: "a-pact-meta" }, details.join(" ")),
        el("span", { class: `a-pact-status a-${pact.status}` }, statusLine),
      );
      pactsList.appendChild(el("li", {}, button));
    }
  }

  function buildResult() {
    const overEvent = [...events].reverse().find((ev) => ev?.type === "game_over");
    clear(resultPanel);
    resultPanel.appendChild(el("h2", {}, "Result"));
    if (!overEvent) {
      resultPanel.appendChild(el("p", {}, "This game is still playing. The replay shows it up to now."));
      if (finalBoard?.seats?.length) {
        const standing = finalBoard.seats.map((s) => ({ seat: s.seat, lands: finalBoard.owner.filter((o) => o === s.seat).length }))
          .sort((a, b) => b.lands - a.lands);
        resultPanel.appendChild(el("p", { class: "a-dim" }, "Lands right now: " + standing.map((s) => `${markFor(s.seat)} ${seatName(finalBoard.seats, s.seat)} ${s.lands}`).join(", ")));
      }
      return;
    }
    const data = isObj(overEvent.data) ? overEvent.data : {};
    const seats = finalBoard?.seats || [];
    if (isInt(data.winner)) resultPanel.appendChild(el("p", { class: "a-winner" }, `${markFor(data.winner)} ${seatName(seats, data.winner)} wins the game.`));
    else resultPanel.appendChild(el("p", {}, "The game ends with no winner."));
    if (Array.isArray(data.ranking) && data.ranking.length) {
      const list = el("ol", { class: "a-ranking" });
      data.ranking.forEach((seat, i) => list.appendChild(el("li", {}, `${markFor(seat)} ${seatName(seats, seat)}`)));
      resultPanel.appendChild(list);
    }
  }

  // DOM first, data second: every control exists while loading.
  const root = el("div", { class: "a" });
  const header = el("header", { class: "a-header row" },
    el("h1", { tabindex: -1 }, "Replay"),
    el("a", { class: "btn", href: "#/" }, "Start menu"),
    el("a", { class: "btn", href: "#/scores" }, "Scores"),
  );
  const resultPanel = el("section", { class: "panel a-result", "aria-label": "Result" });
  const mapBox = el("div", { class: "a-map", "aria-label": "Map" });
  const positionText = el("p", { class: "a-position", "aria-live": "polite" }, "Loading…");
  const markerTrack = el("div", { class: "a-timeline-track", "aria-hidden": "false" });
  const range = el("input", { type: "range", class: "a-range", min: "0", max: "0", step: "1", value: "0",
    "aria-label": "Replay position: drag or use the arrow keys" });
  range.addEventListener("input", () => goTo(Number(range.value)));
  const prevButton = el("button", { type: "button", class: "btn", onclick: () => goTo(index - 1) }, "Previous event");
  const nextButton = el("button", { type: "button", class: "btn", onclick: () => goTo(index + 1) }, "Next event");
  const playButton = el("button", { type: "button", class: "btn primary", "aria-pressed": "false", onclick: () => {
    if (playing) { stopPlaying(); return; }
    playing = true; playButton.textContent = "Pause"; playButton.setAttribute("aria-pressed", "true");
    if (index >= events.length - 1) index = 0;
    timer = setInterval(() => { if (index >= events.length - 1) stopPlaying(); else goTo(index + 1, false); }, speedMs);
    goTo(index, false);
  } }, "Play");
  const importantButton = el("button", { type: "button", class: "btn", onclick: () => { const t = Number(importantButton.dataset.target); if (t >= 0) goTo(t); } }, "Next important moment");
  const betrayalButton = el("button", { type: "button", class: "btn", onclick: () => { const t = Number(betrayalButton.dataset.target); if (t >= 0) goTo(t); } }, "Next betrayal");
  const speedSelect = el("select", { class: "a-speed", "aria-label": "Play speed" },
    el("option", { value: "800" }, "Slow: one event a second"),
    el("option", { value: "400" }, "Normal: two a second"),
    el("option", { value: "150" }, "Fast: six a second"),
  );
  speedSelect.addEventListener("change", () => {
    speedMs = Number(speedSelect.value) || 800;
    if (playing) { clearInterval(timer); timer = setInterval(() => { if (index >= events.length - 1) stopPlaying(); else goTo(index + 1, false); }, speedMs); }
  });
  const legend = el("p", { class: "a-legend-text" }, "Signs on the timeline: ◆ land taken · ● pact signed · ✕ pact broken · ☠ plague · ■ knocked out");
  const controls = el("section", { class: "panel a-controls", "aria-label": "Replay controls" },
    positionText, markerTrack, range,
    el("div", { class: "row" }, prevButton, playButton, nextButton, importantButton, betrayalButton, speedSelect),
    legend,
  );
  const narrationList = el("ul", { class: "a-narration" });
  const narrationPanel = el("section", { class: "panel a-side", "aria-label": "What happened" },
    el("h2", {}, "What happened"), el("p", { class: "a-dim" }, "The events around this moment."), narrationList);
  const thoughtsBody = el("div", {});
  const thoughtsPanel = el("section", { class: "panel a-side", "aria-label": "Thoughts" }, el("h2", {}, "Thoughts"), thoughtsBody);
  const chartBox = el("div", {});
  const chartPanel = el("section", { class: "panel a-side", "aria-label": "Lands over time" }, el("h2", {}, "Lands over time"), chartBox);
  const pactsList = el("ul", { class: "a-pacts" });
  const pactsPanel = el("section", { class: "panel a-side", "aria-label": "Who can be trusted" },
    el("h2", {}, "Who can be trusted?"), el("p", { class: "a-dim" }, "Every pact. Choose one to go to the moment it was signed."), pactsList);
  const mainCol = el("div", { class: "a-main" }, mapBox, controls);
  const sideCol = el("div", { class: "a-side-col" }, narrationPanel, thoughtsPanel, chartPanel, pactsPanel);
  root.appendChild(el("div", { class: "a-layout" }, mainCol, sideCol));
  root.prepend(header, resultPanel);
  clear(container);
  container.appendChild(root);

  root.addEventListener("keydown", (event) => {
    if (event.target.closest("input, select, textarea")) return;
    if (event.key === "ArrowLeft") { event.preventDefault(); goTo(index - 1); }
    else if (event.key === "ArrowRight") { event.preventDefault(); goTo(index + 1); }
  });

  (async () => {
    let loaded;
    try {
      loaded = await loadView(id);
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
    view = isObj(loaded) ? loaded : {};
    events = Array.isArray(view.events) ? view.events.filter(isObj) : [];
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
    checkpoints = built.checkpoints; finalBoard = built.finalBoard; byRound = built.byRound;
    try {
      map = createMap(mapBox, view.world, currentTheme());
    } catch {
      mapBox.appendChild(el("p", {}, "The map could not be drawn."));
    }
    range.max = String(events.length - 1);
    const kinds = { conquered: "◆", pact_signed: "●", pact_broken: "✕", black_death: "☠", final_plague: "☠", eliminated: "■" };
    const labels = { conquered: "Land taken", pact_signed: "Pact signed", pact_broken: "Pact broken", black_death: "Plague", final_plague: "Plague", eliminated: "Knocked out" };
    clear(markerTrack);
    markerButtons = [];
    events.forEach((ev, i) => {
      if (!kinds[ev.type]) return;
      const button = el("button", { type: "button", class: `a-marker a-${ev.type}${i % 2 ? " a-top" : ""}`, "aria-label": `${labels[ev.type]} at event ${i + 1}`, onclick: () => goTo(i) }, kinds[ev.type]);
      button.style.left = events.length > 1 ? `${(i / (events.length - 1)) * 100}%` : "50%";
      markerTrack.appendChild(button);
      markerButtons.push({ button, index: i });
    });
    buildResult();
    buildChart();
    buildPacts();
    goTo(0, false);
    // start at the first event, and show the latest state of a game that is still playing? No: start at 0.
  })();

  return {
    destroy() {
      destroyed = true;
      stopPlaying();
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

function parseSetup(setup) {
  if (typeof setup !== "string" || !setup) return "Player";
  const parts = [];
  let current = ""; let escaped = false;
  for (const ch of setup) {
    if (escaped) { current += ch; escaped = false; }
    else if (ch === "\\") escaped = true;
    else if (ch === "|") { parts.push(current); current = ""; }
    else current += ch;
  }
  parts.push(current);
  const [model = "", thinking = "", personality = ""] = parts;
  let name = model.startsWith("bot:") ? `Bot ${model.slice(4)}` : model || "Player";
  if (thinking && thinking !== "person") name += ` · ${thinking}`;
  if (personality) name += ` · ${personality}`;
  return name;
}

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
    root.appendChild(el("header", { class: "a-header row" },
      el("h1", { tabindex: -1 }, "Scores"),
      el("a", { class: "btn", href: "#/" }, "Start menu"),
      el("a", { class: "btn", href: "#/scores" }, "Scores"),
    ));
    root.appendChild(el("p", {}, "Ratings with fewer than 10 games mean little. Play more games before trusting the order."));
    if (!rows.length) {
      root.appendChild(el("main", { class: "panel stack a-panel" },
        el("h2", {}, "No scores yet"),
        el("p", {}, "No games have been counted yet. Play a game and its result will show up here."),
        el("div", { class: "row" }, el("a", { class: "btn primary", href: "#/" }, "Go to the start menu"))));
      clear(container); container.appendChild(root);
      return;
    }
    const helpText = el("p", { class: "a-help-text", "aria-live": "polite" }, "Choose a (?) next to a column name for what it means.");
    const helpList = el("ul", { class: "a-score-helps" },
      ...Object.entries(SCORE_HELP).map(([key, text]) => el("li", {}, el("strong", {}, `${{ rank: "Rank", player: "Player", rating: "Elo", games: "Games", wins: "Wins", losses: "Losses", ties: "Ties" }[key] || key}: `), text)));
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
    function cellValue(row, key) {
      if (key === "player") return parseSetup(row.setup);
      if (key === "rating") return typeof row.rating === "number" ? row.rating : 0;
      if (key === "games" || key === "wins" || key === "losses" || key === "ties") return typeof row[key] === "number" ? row[key] : 0;
      return 0;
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
          [String(i + 1), "Rank"], [parseSetup(row.setup), "Player"],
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
        const heading = el("button", { type: "button", class: "a-sort", "aria-label": `Sort by ${col.label}`,
          onclick: () => { if (sortKey === col.key) sortDir *= -1; else { sortKey = col.key; sortDir = col.numeric ? -1 : 1; } renderTable(); } },
          col.label + (sortKey === col.key ? (sortDir < 0 ? " ▼" : " ▲") : ""));
        const helpButton = el("button", { type: "button", class: "a-help", "aria-label": `Help: ${col.label}`, "aria-expanded": "false",
          onclick: () => { helpText.textContent = SCORE_HELP[col.key]; } }, "(?)");
        const th = el("th", { scope: "col", "aria-sort": sortKey === col.key ? (sortDir < 0 ? "descending" : "ascending") : "none" }, heading, " ", helpButton);
        return th;
      })));
    }
    renderTable();
    root.append(helpText, helpList, el("div", { class: "a-table-wrap" }, table));
    clear(container); container.appendChild(root);
  }

  load();
  return { destroy() { destroyed = true; } };
}
