import { el, clear, toast, dialog, confirmDialog, loadCss, store } from "./ui.js";
import { api, live, tokens, ApiError } from "./api.js";
import { boardFromView, apply as boardApply, describe as boardDescribe, important as boardImportant } from "./board.js";
import { createMap, MARKS } from "./map.js";
import { THEMES, applyTheme, current as currentTheme } from "./themes.js";

const MAX_BEHIND_MS = 6000; // the screen never lags further behind the game than this
const PACE_MS = { slow: 900, normal: 450, fast: 120, instant: 0 };
const QUIET = new Set(["turn_ended", "round_ended", "attack_started", "attack_ended", "armies_left", "pact_conflict", "dice_revealed"]);
const PACE_LABELS = { slow: "Slow", normal: "Normal", fast: "Fast", instant: "At once" };

function isInt(value) {
  return Number.isInteger(value);
}

function safe(fn, fallback) {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

function phaseLabel(phase) {
  return { placement: "placing armies", reinforce: "placing armies", attack: "attacking", move: "moving", over: "finished" }[phase] || "playing";
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function show(container, params) {
  if (!container || typeof container.appendChild !== "function") return { destroy() {} };
  loadCss("game.css");
  const id = params && params[1] ? String(params[1]) : "";
  const root = el("div", { class: "g-root" });
  container.appendChild(root);

  if (!id) {
    root.appendChild(el("main", { class: "panel stack" },
      el("h1", { tabindex: -1 }, "No game given"),
      el("p", {}, "The address needs a game number after #/game/."),
      el("div", { class: "row" }, el("a", { class: "btn primary", href: "#/" }, "Go to the start menu"))));
    return { destroy() {} };
  }

  let destroyed = false;
  let view = null;
  let board = null;
  let map = null;
  let chat = null;
  let liveHandle = null;
  let status = null;
  let seconds = 0;
  let timer = null;
  let busy = false;
  let draining = false;
  let queue = [];
  let chatNo = 0;
  let shownTurn = "";
  let drainTimer = null;
  let mindsWasOpen = false;
  let mindsRestarted = false;
  let overHandled = false;
  let eliminatedShown = false;
  let cheatArmedAt = 0;
  let unread = 0;
  let lastLine = "";
  let placing = new Map();
  let placeHistory = [];
  let placeSelected = null;
  let attackFrom = null;
  let attackTo = null;
  let stopWhen = 1;
  let oddsCache = new Map();
  let oddsShown = null;
  let moveFrom = null;
  let moveTo = null;
  let moveArmies = 1;

  const pace = store.get("pactbreaker.game.pace", "normal");
  const dicePref = store.get("pactbreaker.game.dice", "show");
  let paceValue = PACE_MS[pace] !== undefined ? pace : "normal";
  let diceValue = ["show", "fast", "off"].includes(dicePref) ? dicePref : "show";

  const headerEl = el("header", { class: "g-header" });
  const playersEl = el("section", { class: "g-players", "aria-label": "Players" });
  const tabsEl = el("nav", { class: "g-tabs", "aria-label": "Panels" });
  const mapWrap = el("div", { class: "g-mapwrap" });
  const mapEl = el("div", { class: "g-map" });
  const latestEl = el("p", { class: "g-latest", "aria-live": "polite" });
  const turnEl = el("section", { class: "g-turn panel", "aria-label": "Your turn" });
  const leftEl = el("div", { class: "g-left" }, mapWrap, latestEl, turnEl);
  mapWrap.appendChild(mapEl);
  const chatWrap = el("section", { class: "g-chatwrap", "aria-label": "Talk" });
  const chatEl = el("div", { class: "g-chat" });
  chatWrap.appendChild(chatEl);
  const mainEl = el("div", { class: "g-main" }, leftEl, chatWrap);
  root.append(headerEl, playersEl, tabsEl, mainEl);

  const statusLine = el("p", { class: "g-status", "aria-live": "polite" }, "Loading the game...");
  const controlsEl = el("div", { class: "g-controls" });
  const pauseWrap = el("div", { class: "g-pausewrap" });
  headerEl.append(
    el("div", { class: "g-titlewrap" }, el("h1", { class: "g-title" }, "Pactbreaker"), statusLine),
    pauseWrap,
    controlsEl,
  );

  const themeSelect = el("select", { "aria-label": "Look" },
    ...Object.values(THEMES).map((theme) => el("option", { value: theme.id }, theme.title)));
  themeSelect.value = currentTheme();
  themeSelect.addEventListener("change", () => {
    applyTheme(themeSelect.value);
    try { map?.setTheme(themeSelect.value); } catch { /* map may not be ready */ }
  });
  const paceSelect = el("select", { "aria-label": "Speed of other turns" },
    ...Object.entries(PACE_LABELS).map(([value, label]) => el("option", { value }, label)));
  paceSelect.value = paceValue;
  paceSelect.addEventListener("change", () => {
    paceValue = paceSelect.value;
    store.set("pactbreaker.game.pace", paceValue);
    if (paceValue === "instant") flushQueue();
  });
  const diceSelect = el("select", { "aria-label": "Dice display" },
    el("option", { value: "show" }, "Dice: show"),
    el("option", { value: "fast" }, "Dice: fast"),
    el("option", { value: "off" }, "Dice: off"));
  diceSelect.value = diceValue;
  diceSelect.addEventListener("change", () => {
    diceValue = diceSelect.value;
    store.set("pactbreaker.game.dice", diceValue);
  });
  controlsEl.append(themeSelect, paceSelect, diceSelect,
    el("a", { class: "btn small", href: "#/rules" }, "Help"),
    el("button", { type: "button", class: "btn small", onclick: () => { location.hash = "#/"; } }, "Leave"));

  const playersTab = el("button", { type: "button", class: "g-tab", "aria-selected": "true" }, "Players");
  const chatTab = el("button", { type: "button", class: "g-tab", "aria-selected": "false" }, "Chat");
  const chatBadge = el("span", { class: "g-badge", hidden: true }, "");
  chatTab.appendChild(chatBadge);
  function setPhoneTab(which) {
    root.dataset.phoneTab = which;
    playersTab.setAttribute("aria-selected", String(which === "players"));
    chatTab.setAttribute("aria-selected", String(which === "chat"));
    if (which === "chat") {
      unread = 0;
      updateBadge();
    }
  }
  playersTab.addEventListener("click", () => setPhoneTab("players"));
  chatTab.addEventListener("click", () => setPhoneTab("chat"));
  tabsEl.append(playersTab, chatTab);
  root.dataset.phoneTab = "players";

  function updateBadge() {
    if (unread > 0) {
      chatBadge.hidden = false;
      chatBadge.textContent = unread > 9 ? "9+" : String(unread);
    } else {
      chatBadge.hidden = true;
      chatBadge.textContent = "";
    }
  }

  function mySeat() {
    return view && isInt(view.you?.seat) ? view.you.seat : null;
  }

  function isHost() {
    return view?.you?.role === "host";
  }

  function currentNumber() {
    if (view && isInt(view.number)) return view.number;
    if (board && isInt(board.lastNo)) return board.lastNo;
    const events = view?.events;
    if (Array.isArray(events) && events.length && isInt(events[events.length - 1]?.no)) {
      return events[events.length - 1].no;
    }
    return 0;
  }

  function seatInfo(seat) {
    const fromView = (view?.seats || []).find((entry) => entry.seat === seat);
    const player = (view?.players || []).find((entry) => entry.seat === seat);
    const theme = THEMES[currentTheme()] || THEMES.grid;
    return {
      seat,
      name: fromView?.name || player?.name || theme.seatNames?.[seat % (theme.seatNames?.length || 1)] || `Player ${seat + 1}`,
      kind: fromView?.kind || null,
      alive: (board?.seats?.find((entry) => entry.seat === seat) ?? player)?.alive !== false,
      rank: player?.rank ?? null,
      idle: player?.idle_streak ?? 0,
      nextLoss: player?.next_loss ?? null,
      kept: player?.pacts_kept ?? 0,
      broken: player?.pacts_broken ?? 0,
      mark: board?.seats?.find((entry) => entry.seat === seat)?.mark || MARKS[seat % MARKS.length],
    };
  }

  // The board is what the screen shows at this moment; the view may be older (or newer, while turns are still being shown).
  function territories() {
    const known = Array.isArray(view?.territories) ? view.territories : [];
    if (!board || !Array.isArray(board.owner) || !board.owner.length) return known;
    return board.owner.map((owner, index) => ({ id: index, owner, armies: board.armies[index], reserved: known[index]?.reserved ?? 0 }));
  }

  function turnSeatNow() {
    return isInt(board?.turn) ? board.turn : view?.turn?.seat;
  }

  function phaseNow() {
    return board?.phase || view?.phase;
  }

  function world() {
    return view?.world || { territories: [], edges: [] };
  }

  function landName(territoryId) {
    const found = (world().territories || []).find((entry) => entry.id === territoryId);
    return found?.name || `Land ${territoryId + 1}`;
  }

  function neighboursOf(territoryId) {
    const out = [];
    for (const edge of world().edges || []) {
      if (edge[0] === territoryId) out.push(edge[1]);
      if (edge[1] === territoryId) out.push(edge[0]);
    }
    return out;
  }

  function ownerOf(territoryId) {
    const entry = territories()[territoryId];
    return entry ? (entry.owner ?? null) : null;
  }

  function armiesOf(territoryId) {
    const entry = territories()[territoryId];
    return entry && isInt(entry.armies) ? entry.armies : 0;
  }

  function reservedOf(territoryId) {
    const entry = territories()[territoryId];
    return entry && isInt(entry.reserved) ? entry.reserved : 0;
  }

  function freeOf(territoryId) {
    return Math.max(0, armiesOf(territoryId) - Math.max(1, reservedOf(territoryId) + 1));
  }

  function ownedLands(seat) {
    return territories().filter((entry) => entry.owner === seat).map((entry) => entry.id);
  }

  function due() {
    const seat = mySeat();
    if (seat !== null && view?.you?.facts && isInt(view.you.facts.armies_due)) return view.you.facts.armies_due;
    if (view?.turn?.seat === seat && isInt(view?.turn?.armies_due)) return view.turn.armies_due;
    return 0;
  }

  function allowed() {
    return Array.isArray(view?.you?.allowed) ? view.you.allowed : [];
  }

  function waitingForMe() {
    return Array.isArray(view?.you?.waiting) ? view.you.waiting : [];
  }

  function isMyTurn() {
    const seat = mySeat();
    return seat !== null && view?.turn?.seat === seat && allowed().length > 0;
  }

  function onlyWaiting() {
    const list = allowed();
    return list.length > 0 && list.every((entry) => entry === "reply" || entry === "answer");
  }

  function renderHeader() {
    const round = isInt(board?.round ?? view?.round) ? `Round ${board?.round ?? view.round} ·` : "";
    const turnSeat = turnSeatNow();
    let who = "";
    if (phaseNow() === "over") {
      who = "The game is over.";
    } else if (turnSeat === mySeat() && isInt(turnSeat)) {
      who = "Your turn.";
    } else if (isInt(turnSeat)) {
      who = `${seatInfo(turnSeat).name} is ${phaseLabel(phaseNow())}`;
    }
    let thinking = "";
    if (phaseNow() !== "over" && status?.state === "running" && isInt(turnSeat) && turnSeat !== mySeat()) {
      thinking = seconds >= 3 ? `(thinking for ${seconds} seconds)` : "...";
    }
    const pausedNote = status?.state === "pausing"
      ? ` Pausing: ${isInt(turnSeat) ? seatInfo(turnSeat).name + " finishes this turn first." : "the current turn finishes first."}`
      : status?.state === "paused"
        ? " Paused."
        : status?.state === "stopped"
          ? " Stopped. The host can go on."
          : status?.state === "error"
            ? " The game stopped with a problem. The host can go on."
            : "";
    statusLine.textContent = [round, who, thinking, pausedNote].filter(Boolean).join(" ") || "Loading the game...";
    renderPause();
  }

  function renderPause() {
    clear(pauseWrap);
    if (!isHost()) return;
    const state = status?.state;
    if (state === "pausing") {
      pauseWrap.append(el("button", { type: "button", class: "btn small", disabled: true }, "Pausing..."));
    } else if (state === "paused") {
      pauseWrap.append(el("button", { type: "button", class: "btn small primary",
        onclick: async () => { await hostCall(() => api.resume(id)); } }, "Paused, go on"));
    } else if (state === "stopped" || state === "error") {
      pauseWrap.append(el("button", { type: "button", class: "btn small primary",
        onclick: async () => { await hostCall(() => api.goOn(id)); } }, "Go on"));
    } else {
      pauseWrap.append(
        el("button", { type: "button", class: "btn small",
          onclick: async () => { await hostCall(() => api.pause(id)); } }, "Pause"),
        el("button", { type: "button", class: "btn small danger",
          onclick: async () => {
            if (await confirmDialog("Stop the game?", "The game stops and nobody works on it. You can go on later from the same screen.", "Stop", "Keep playing")) {
              await hostCall(() => api.stop(id));
            }
          } }, "Stop"),
        el("button", { type: "button", class: "btn small",
          onclick: () => replaceSeat() }, "Replace a player"),
      );
    }
  }

  async function hostCall(fn) {
    if (busy) return;
    busy = true;
    try {
      await fn();
      await reloadView();
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    } finally {
      busy = false;
    }
  }

  async function replaceSeat() {
    if (!view) return;
    const seatSelect = el("select", { "aria-label": "Seat to replace" },
      ...view.players.map((player) => el("option", { value: String(player.seat) },
        `${seatInfo(player.seat).name} (seat ${player.seat + 1})`)));
    const botSelect = el("select", { "aria-label": "Bot that takes over" },
      ...["greedy", "defender", "random", "opportunist", "pacifist", "faker", "traitor"]
        .map((bot) => el("option", { value: bot }, bot)));
    const body = el("div", { class: "stack" },
      el("p", {}, "A bot takes over the seat. The game stops counting for ratings."),
      el("label", {}, "Seat", seatSelect),
      el("label", {}, "Bot", botSelect));
    const value = await dialog({
      title: "Replace a player",
      body,
      buttons: [{ label: "Cancel", value: null }, { label: "Replace", value: true, primary: true }],
    });
    if (!value) return;
    const seat = Number(seatSelect.value);
    const bot = botSelect.value;
    await hostCall(() => api.replace(id, seat, {
      kind: "bot", bot, name: seatInfo(seat).name,
    }));
  }

  function renderPlayers() {
    clear(playersEl);
    const list = el("ul", { class: "g-strip" });
    for (const player of view?.players || []) {
      const info = seatInfo(player.seat);
      const lands = ownedLands(player.seat).length;
      const armies = ownedLands(player.seat).reduce((sum, territoryId) => sum + armiesOf(territoryId), 0);
      const bits = [];
      bits.push(`${info.mark} ${info.name}`);
      if (player.seat === mySeat()) bits.push("(you)");
      bits.push(`${lands} ${lands === 1 ? "land" : "lands"}, ${armies} ${armies === 1 ? "army" : "armies"}`);
      if (info.kept || info.broken) bits.push(`pacts: ${info.kept} kept, ${info.broken} broken`);
      if (info.alive && info.idle > 0) {
        bits.push(`idle for ${info.idle} ${info.idle === 1 ? "turn" : "turns"}`
          + (isInt(info.nextLoss) ? `: the Black Death takes ${info.nextLoss} next` : ""));
      }
      if (!info.alive) bits.push(`knocked out${isInt(info.rank) ? `, rank ${info.rank}` : ""}`);
      else if (status?.state === "running" && turnSeatNow() === player.seat && player.seat !== mySeat()) bits.push("thinking...");
      const row = el("li", { class: `g-player g-seat-${player.seat}${info.alive ? "" : " g-out"}`, "aria-label": bits.join(", ") },
        ...bits.map((bit, index) => index === 0
          ? el("span", { class: "g-player-id" }, bit)
          : el("span", { class: "g-player-fact" }, bit)));
      list.appendChild(row);
    }
    playersEl.appendChild(list);
    playersEl.setAttribute("aria-label", "Players");
  }

  function setLatest(text) {
    lastLine = text || "";
    latestEl.textContent = lastLine;
  }

  function turnSignature() {
    return JSON.stringify([view?.phase, view?.turn, view?.winner, turnSeatNow(), phaseNow(), allowed(), waitingForMe(), due(),
      board?.owner, board?.armies, view?.pacts?.length, isHost(), view?.players?.map((player) => player.alive),
      [...placing], placeSelected, placeHistory.length, attackFrom, attackTo, stopWhen, moveFrom, moveTo, moveArmies]);
  }

  function renderTurn() {
    // a button must not vanish under the pointer when nothing has changed
    const signature = turnSignature();
    if (signature === shownTurn && turnEl.firstChild) return;
    shownTurn = signature;
    clear(turnEl);
    if (!view) {
      turnEl.append(el("p", {}, "Loading the game..."));
      return;
    }
    if (view.phase === "over") {
      renderEnd(turnEl);
      return;
    }
    const seat = mySeat();
    if (seat !== null && !view.players?.find((player) => player.seat === seat)?.alive) {
      turnEl.append(
        el("h2", { class: "g-turn-title" }, "You were knocked out"),
        el("p", {}, "You can keep watching, speed up to the result, or leave."),
        el("div", { class: "row" },
          el("button", { type: "button", class: "btn primary",
            onclick: () => { paceValue = "instant"; store.set("pactbreaker.game.pace", "instant"); paceSelect.value = "instant"; flushQueue(); } }, "Fast-forward"),
          el("button", { type: "button", class: "btn", onclick: () => { location.hash = "#/"; } }, "Leave")),
      );
      return;
    }
    if (onlyWaiting()) {
      const waiting = waitingForMe();
      const answers = waiting.some((entry) => entry.kind === "answer");
      const from = [...new Set(waiting.map((entry) => (view.events || []).find((known) => known.data?.id === entry.id
        && ["message", "offer"].includes(known.type))?.data?.from).filter(isInt))].map((other) => seatInfo(other).name);
      const who = from.length ? from.join(" and ") : "Someone";
      turnEl.append(
        el("h2", { class: "g-turn-title" }, answers ? `${who} made you an offer` : `${who} wrote to you`),
        el("p", {}, `The game waits for your ${answers ? "answer" : "reply"}.`),
        el("div", { class: "row" },
          el("button", { type: "button", class: "btn primary", onclick: focusChat }, answers ? "Look at the offer" : "Read and reply")),
      );
      chatWrap.classList.add("g-chat-attention");
      try { map?.select({ choices: new Set(), hint: null }); } catch { /* map may not be ready */ }
      return;
    }
    chatWrap.classList.remove("g-chat-attention");
    if (!isMyTurn()) {
      const turnSeat = turnSeatNow();
      const heading = turnSeat !== undefined && turnSeat !== null
        ? `${seatInfo(turnSeat).name} is ${phaseLabel(phaseNow())}.`
        : "Waiting...";
      turnEl.append(
        el("h2", { class: "g-turn-title" }, "Not your turn"),
        el("p", {}, heading),
        el("p", {}, isHost() ? "You are watching. Use Pause above to catch up." : "Watch the map. Talking opens on your own turn."),
      );
      try { map?.select({ choices: new Set(), hint: null }); } catch { /* map may not be ready */ }
      return;
    }
    const list = allowed();
    if (list.includes("place") && (view.phase === "placement" || view.phase === "reinforce")) {
      renderPlacement(turnEl);
    } else if (list.includes("attack") || view.phase === "attack") {
      renderAttack(turnEl);
    } else if (list.includes("move") || view.phase === "move") {
      renderMove(turnEl);
    } else {
      turnEl.append(el("h2", { class: "g-turn-title" }, "Your turn"),
        el("p", {}, "Watch the map and the talk window."));
    }
  }

  function focusChat() {
    setPhoneTab("chat");
    const target = chatEl.querySelector(".c-waiting-card textarea, .c-waiting-card button") || chatEl.querySelector("textarea, button");
    target?.scrollIntoView({ block: "nearest" });
    if (target) target.focus();
  }

  function renderPlacement(panel) {
    const total = due();
    const placed = [...placing.values()].reduce((sum, value) => sum + value, 0);
    const remaining = Math.max(0, total - placed);
    panel.append(
      el("h2", { class: "g-turn-title" }, `Place ${total} ${total === 1 ? "army" : "armies"}`),
      el("p", {}, remaining > 0
        ? `Place ${remaining} more ${remaining === 1 ? "army" : "armies"}: click your lands.`
        : "All placed. Press Place armies."),
    );
    if (placeSelected !== null && isInt(placeSelected)) {
      const count = placing.get(placeSelected) || 0;
      panel.append(el("p", {}, `${landName(placeSelected)}: ${count} ${count === 1 ? "army" : "armies"} placed.`));
      panel.append(el("div", { class: "row" },
        el("button", { type: "button", class: "btn small", disabled: count === 0,
          onclick: () => { placeSelected = null; renderTurn(); } }, "Choose another land"),
        el("button", { type: "button", class: "btn small", onclick: () => adjustPlacement(placeSelected, -1) }, "−"),
        el("button", { type: "button", class: "btn small", onclick: () => adjustPlacement(placeSelected, 1) }, "+"),
        el("button", { type: "button", class: "btn small", disabled: remaining === 0,
          onclick: () => { placing.set(placeSelected, (placing.get(placeSelected) || 0) + remaining); placeHistory.push(placeSelected); renderTurn(); } }, "Place them all here"),
        el("button", { type: "button", class: "btn small", disabled: placeHistory.length === 0, onclick: undoPlacement }, "Undo"),
      ));
    } else {
      panel.append(el("div", { class: "row" },
        el("button", { type: "button", class: "btn small", disabled: placeHistory.length === 0, onclick: undoPlacement }, "Undo"),
        el("p", { class: "g-hint" }, "Click one of your lands to add an army there."),
      ));
    }
    panel.append(el("div", { class: "row" },
      el("button", { type: "button", class: "btn primary", disabled: remaining > 0,
        onclick: () => sendAction({ type: "place", placements: [...placing.entries()].map(([territory, armies]) => ({ territory, armies })) }) },
        "Place armies")));
    try {
      map?.select({ choices: new Set(ownedLands(mySeat())), hint: `Place ${remaining} more ${remaining === 1 ? "army" : "armies"}: click your lands.` });
    } catch { /* map may not be ready */ }
  }

  function adjustPlacement(territoryId, delta) {
    if (delta < 0) {
      const count = placing.get(territoryId) || 0;
      if (count <= 0) return;
      placing.set(territoryId, count - 1);
      placeHistory = placeHistory.filter((entry) => entry !== territoryId || (count - 1) > 0 || true);
      const index = placeHistory.lastIndexOf(territoryId);
      if (index >= 0) placeHistory.splice(index, 1);
    } else {
      if (due() - [...placing.values()].reduce((sum, value) => sum + value, 0) <= 0) return;
      placing.set(territoryId, (placing.get(territoryId) || 0) + 1);
      placeHistory.push(territoryId);
    }
    renderTurn();
  }

  function undoPlacement() {
    const territoryId = placeHistory.pop();
    if (territoryId === undefined) return;
    const count = placing.get(territoryId) || 0;
    if (count <= 1) placing.delete(territoryId);
    else placing.set(territoryId, count - 1);
    renderTurn();
  }

  function renderAttack(panel) {
    const freeFrom = attackFrom !== null ? freeOf(attackFrom) : 0;
    let heading = "Attack?";
    let text = "Click one of your lands, then a neighbour. You can also stop here.";
    if (attackFrom !== null && attackTo === null) {
      heading = `From ${landName(attackFrom)}`;
      text = `${landName(attackFrom)} has ${freeFrom} ${freeFrom === 1 ? "army" : "armies"} free to fight. Click a neighbour.`;
    }
    if (attackFrom !== null && attackTo !== null) {
      heading = `${landName(attackFrom)} attacks ${landName(attackTo)}`;
      text = `${armiesOf(attackTo)} ${armiesOf(attackTo) === 1 ? "army" : "armies"} defend ${landName(attackTo)}.`;
    }
    panel.append(el("h2", { class: "g-turn-title" }, heading), el("p", {}, text));
    if (attackFrom !== null && attackTo !== null) {
      const stopBox = el("div", { class: "row" },
        el("button", { type: "button", class: "btn small", disabled: stopWhen <= 1,
          onclick: () => { stopWhen -= 1; renderTurn(); } }, "−"),
        el("span", {}, `Stop when ${stopWhen} ${stopWhen === 1 ? "army" : "armies"} are left`),
        el("button", { type: "button", class: "btn small", disabled: stopWhen >= Math.max(1, armiesOf(attackFrom) - 1),
          onclick: () => { stopWhen += 1; renderTurn(); } }, "+"));
      panel.append(el("p", { class: "g-hint" }, "How many armies must stay behind?"), stopBox);
      const oddsLine = el("p", { class: "g-odds", "aria-live": "polite" }, oddsShown || "Chance: working out...");
      panel.append(oddsLine);
      void refreshOdds(attackFrom, attackTo, stopWhen, oddsLine);
      panel.append(el("div", { class: "row" },
        el("button", { type: "button", class: "btn primary", onclick: doAttack }, "Attack"),
        el("button", { type: "button", class: "btn", onclick: () => { attackFrom = null; attackTo = null; renderTurn(); } }, "Cancel"),
      ));
    }
    panel.append(el("div", { class: "row" },
      el("button", { type: "button", class: "btn", onclick: () => sendAction({ type: "end_attacks" }) }, "No more attacks"),
      el("button", { type: "button", class: "btn", onclick: () => sendAction({ type: "end_turn" }) }, "End turn"),
    ));
    try {
      if (attackFrom === null) {
        map?.select({ choices: new Set(ownedLands(mySeat()).filter((entry) => freeOf(entry) >= 1)),
          hint: "Attack? Click one of your lands, then a neighbour." });
      } else if (attackTo === null) {
        map?.select({ from: attackFrom, choices: new Set(neighboursOf(attackFrom).filter((entry) => ownerOf(entry) !== mySeat())),
          hint: `From ${landName(attackFrom)}: click a neighbour to attack.` });
      } else {
        map?.select({ from: attackFrom, to: attackTo, choices: new Set(),
          hint: `${landName(attackFrom)} attacks ${landName(attackTo)}.` });
      }
    } catch { /* map may not be ready */ }
  }

  async function refreshOdds(from, to, stop, line) {
    const key = `${from}|${to}|${stop}`;
    const free = freeOf(from);
    const defenders = armiesOf(to);
    if (oddsCache.has(key)) {
      oddsShown = oddsCache.get(key);
      line.textContent = oddsShown;
      return;
    }
    const fact = (view?.you?.facts?.attacks || []).find((entry) => entry.from === from && entry.to === to);
    try {
      const result = await api.odds(free, defenders, Math.min(free, Math.max(0, armiesOf(from) - stop)));
      if (attackFrom !== from || attackTo !== to || stopWhen !== stop || !document.contains(line)) return;
      const text = defenders === 0
        ? "Empty land: taken without dice."
        : `Chance to take it: ${Math.round(result.chance * 100)}%. About ${result.lose_attackers.toFixed(1)} of your armies and ${result.lose_defenders.toFixed(1)} of theirs are expected to be lost.`;
      oddsCache.set(key, text);
      oddsShown = text;
      line.textContent = text;
    } catch {
      if (attackFrom !== from || attackTo !== to || stopWhen !== stop || !document.contains(line)) return;
      const text = fact ? `Chance to take it: ${Math.round(fact.chance * 100)}%.` : "Chance: unknown right now.";
      oddsCache.set(key, text);
      oddsShown = text;
      line.textContent = text;
    }
  }

  async function doAttack() {
    if (attackFrom === null || attackTo === null) return;
    const from = attackFrom;
    const to = attackTo;
    const stop = stopWhen;
    const fact = (view?.you?.facts?.attacks || []).find((entry) => entry.from === from && entry.to === to);
    const pact = (view?.pacts || []).find((entry) => entry.status === "active"
      && entry.terms?.kind === "ceasefire"
      && ((entry.a === mySeat() && entry.b === ownerOf(to)) || (entry.b === mySeat() && entry.a === ownerOf(to))));
    if (fact?.under_your_ceasefire || pact) {
      const partner = pact ? (pact.a === mySeat() ? pact.b : pact.a) : ownerOf(to);
      const cost = pact
        ? `It breaks your ceasefire with ${seatInfo(partner).name}. Your stake, if any, goes to them.`
        : `It breaks your ceasefire with ${seatInfo(partner).name}.`;
      const ok = await confirmDialog("Attack under a ceasefire?",
        `${landName(from)} attacks ${landName(to)}. ${cost} Attack anyway?`, "Attack anyway", "Not this attack");
      if (!ok) return;
    }
    attackFrom = null;
    attackTo = null;
    await sendAction({ type: "attack", from, to, stop_when_armies_left: stop });
  }

  function reachableOwn(from) {
    const seen = new Set([from]);
    const queueLocal = [from];
    while (queueLocal.length) {
      const current = queueLocal.pop();
      for (const next of neighboursOf(current)) {
        if (ownerOf(next) === mySeat() && !seen.has(next)) {
          seen.add(next);
          queueLocal.push(next);
        }
      }
    }
    seen.delete(from);
    return [...seen];
  }

  function renderMove(panel) {
    let heading = "Move armies once, or end your turn";
    let text = "Click one of your lands, then another of your lands joined by your own lands.";
    if (moveFrom !== null && moveTo === null) {
      heading = `From ${landName(moveFrom)}`;
      text = `${freeOf(moveFrom)} ${freeOf(moveFrom) === 1 ? "army" : "armies"} can move. Click another of your lands.`;
    }
    if (moveFrom !== null && moveTo !== null) {
      heading = `${landName(moveFrom)} to ${landName(moveTo)}`;
      text = `Move ${moveArmies} ${moveArmies === 1 ? "army" : "armies"}.`;
    }
    panel.append(el("h2", { class: "g-turn-title" }, heading), el("p", {}, text));
    if (moveFrom !== null && moveTo !== null) {
      panel.append(el("div", { class: "row" },
        el("button", { type: "button", class: "btn small", disabled: moveArmies <= 1,
          onclick: () => { moveArmies -= 1; renderTurn(); } }, "−"),
        el("span", {}, `${moveArmies} ${moveArmies === 1 ? "army" : "armies"}`),
        el("button", { type: "button", class: "btn small", disabled: moveArmies >= freeOf(moveFrom),
          onclick: () => { moveArmies += 1; renderTurn(); } }, "+"),
        el("button", { type: "button", class: "btn primary", onclick: () => sendAction({ type: "move", from: moveFrom, to: moveTo, armies: moveArmies }) }, "Move armies"),
        el("button", { type: "button", class: "btn", onclick: () => { moveFrom = null; moveTo = null; renderTurn(); } }, "Cancel"),
      ));
    }
    panel.append(el("div", { class: "row" },
      el("button", { type: "button", class: "btn", onclick: () => sendAction({ type: "end_turn" }) }, "End turn")));
    try {
      if (moveFrom === null) {
        map?.select({ choices: new Set(ownedLands(mySeat()).filter((entry) => freeOf(entry) >= 1)),
          hint: "Move armies once, or end your turn." });
      } else if (moveTo === null) {
        map?.select({ from: moveFrom, choices: new Set(reachableOwn(moveFrom)),
          hint: `From ${landName(moveFrom)}: click another of your lands.` });
      } else {
        map?.select({ from: moveFrom, to: moveTo, choices: new Set(),
          hint: `${landName(moveFrom)} to ${landName(moveTo)}.` });
      }
    } catch { /* map may not be ready */ }
  }

  function renderEnd(panel) {
    const overEvent = [...(view?.events || [])].reverse().find((entry) => entry?.type === "game_over");
    const winner = isInt(overEvent?.data?.winner) ? overEvent.data.winner : view?.winner;
    const ranking = Array.isArray(overEvent?.data?.ranking) ? overEvent.data.ranking : [];
    panel.append(
      el("h2", { class: "g-turn-title" }, "Game over"),
      el("p", {}, isInt(winner) ? `${seatInfo(winner).name} wins.` : "The game is over."),
    );
    if (ranking.length) {
      panel.append(el("ol", { class: "g-ranking" },
        ...ranking.map((seat) => el("li", { class: `g-seat-${seat}` }, `${seatInfo(seat).mark} ${seatInfo(seat).name}`))));
    }
    panel.append(el("div", { class: "row" },
      el("a", { class: "btn primary", href: `#/replay/${id}` }, "Watch again"),
      el("a", { class: "btn", href: "#/scores" }, "Scores"),
      el("a", { class: "btn", href: "#/new" }, "Play again")));
  }

  async function sendAction(action) {
    if (busy || !view) return;
    busy = true;
    turnEl.inert = true; // no second click while the server works on the first
    try {
      const result = await api.act(id, action, currentNumber());
      const returned = Array.isArray(result?.events) ? result.events : [];
      const rolls = returned.filter((entry) => entry?.type === "roll");
      for (const entry of returned) applyEvent(entry, true);
      if (rolls.length && diceValue === "show") {
        try { await map?.showAttack(rolls.slice(0, 4)); } catch { /* dice are decoration */ }
      }
      if (action.type === "place") {
        placing.clear();
        placeHistory = [];
        placeSelected = null;
      }
      if (action.type === "attack") {
        attackFrom = null;
        attackTo = null;
      }
      if (action.type === "move") {
        moveFrom = null;
        moveTo = null;
      }
      await reloadView({ keepDraft: action.type !== "place" });
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.code === "stale") {
        await reloadView({ keepDraft: true, silent: true });
      } else {
        toast(error instanceof Error ? error.message : "The server could not do that.", "error");
      }
    } finally {
      busy = false;
      turnEl.inert = false;
    }
  }

  async function reloadView(options = {}) {
    if (destroyed) return null;
    let fresh;
    try {
      fresh = await api.view(id);
    } catch (error) {
      if (!options.silent) toast(error instanceof Error ? error.message : "Could not load the game.", "error");
      return null;
    }
    if (destroyed) return null;
    if (options.keepDraft) {
      const seat = fresh?.you?.seat;
      if (!isInt(seat) || !(fresh?.phase === "placement" || fresh?.phase === "reinforce")) {
        placing.clear();
        placeHistory = [];
        placeSelected = null;
      } else {
        const total = isInt(fresh?.you?.facts?.armies_due) ? fresh.you.facts.armies_due
          : (fresh?.turn?.seat === seat && isInt(fresh?.turn?.armies_due) ? fresh.turn.armies_due : 0);
        const kept = new Map();
        for (const [territoryId, count] of placing) {
          if (fresh?.territories?.[territoryId]?.owner === seat) kept.set(territoryId, count);
        }
        placing = kept;
        placeHistory = placeHistory.filter((entry) => kept.has(entry));
        if (placeSelected !== null && !kept.has(placeSelected) && fresh?.territories?.[placeSelected]?.owner !== seat) {
          placeSelected = null;
        }
      }
      if (attackFrom !== null && !(fresh?.phase === "attack" && fresh?.territories?.[attackFrom]?.owner === mySeat())) {
        attackFrom = null;
        attackTo = null;
      }
      if (moveFrom !== null && !(fresh?.phase === "move" && fresh?.territories?.[moveFrom]?.owner === mySeat())) {
        moveFrom = null;
        moveTo = null;
      }
    } else {
      placing.clear();
      placeHistory = [];
      placeSelected = null;
      attackFrom = null;
      attackTo = null;
      moveFrom = null;
      moveTo = null;
    }
    view = fresh;
    status = fresh.status || status;
    board = boardFromView(fresh);
    try { map?.update(board, { animate: false }); } catch { /* map may not be ready */ }
    feedChat(fresh);
    renderHeader();
    renderPlayers();
    renderTurn();
    maybeGuide();
    maybeEliminated();
    maybeOver();
    return fresh;
  }

  function maybeOver() {
    if (view?.phase === "over" && !overHandled) {
      overHandled = true;
      restartLive();
    }
  }

  async function maybeEliminated() {
    const seat = mySeat();
    if (seat === null || eliminatedShown || view?.phase === "over") return;
    const player = view?.players?.find((entry) => entry.seat === seat);
    if (!player || player.alive) return;
    eliminatedShown = true;
    const value = await dialog({
      title: "You were knocked out",
      body: `You finished${isInt(player.rank) ? ` in place ${player.rank}` : ""}. Keep watching, fast-forward to the result, or leave?`,
      buttons: [
        { label: "Keep watching", value: "watch" },
        { label: "Fast-forward", value: "fast", primary: true },
        { label: "Leave", value: "leave" },
      ],
    });
    if (destroyed) return;
    if (value === "fast") {
      paceValue = "instant";
      diceValue = "off";
      store.set("pactbreaker.game.pace", "instant");
      store.set("pactbreaker.game.dice", "off");
      paceSelect.value = "instant";
      diceSelect.value = "off";
      flushQueue();
      renderTurn();
    } else if (value === "leave") {
      location.hash = "#/";
    }
  }

  async function maybeGuide() {
    if (store.get("pactbreaker.guide.seen", false)) return;
    if (!isMyTurn()) return;
    store.set("pactbreaker.guide.seen", true);
    try {
      const guide = await import("./guide.js");
      if (!destroyed && typeof guide.startGuide === "function") {
        guide.startGuide(root, { onClose: () => { store.set("pactbreaker.guide.seen", true); } });
      }
    } catch { /* guide is optional */ }
  }

  // Everything the chat has not seen yet; it ignores what it knows already.
  function feedChat(fresh) {
    if (!chat) return;
    try {
      chat.setOpen(Boolean(fresh.you?.minds_open));
      for (const entry of fresh.events || []) if (entry.no > chatNo) tellChat(entry);
      chat.setBoard(board);
      chat.compose(fresh.you?.waiting || []);
    } catch (error) { console.error(error); }
  }

  function tellChat(entry) {
    chatNo = Math.max(chatNo, entry.no || 0);
    chat?.event(entry);
    const forMe = ["message", "offer", "reply", "answer"].includes(entry.type)
      && entry.data?.from !== mySeat() && (entry.data?.text || entry.data?.terms || entry.data?.answer);
    if (forMe && root.dataset.phoneTab !== "chat") {
      unread += 1;
      updateBadge();
    }
  }

  // After the shown events caught up: ask the server what is true now, and whose turn it is.
  function refreshSoon() {
    clearTimeout(drainTimer);
    drainTimer = setTimeout(() => {
      if (destroyed) return;
      if (queue.length || draining || busy) refreshSoon();
      else void reloadView({ keepDraft: true, silent: true });
    }, 120);
  }

  function applyEvent(entry, immediate = false) {
    if (!entry || typeof entry !== "object" || !board) return;
    if (isInt(entry.no) && isInt(board.lastNo) && entry.no <= board.lastNo) return;
    try {
      board = boardApply(board, entry);
    } catch {
      return;
    }
    if (entry.type === "roll" && diceValue === "show" && !immediate) {
      try { map?.showAttack([entry]); } catch { /* dice are decoration */ }
    }
    if (entry.type === "black_death" || entry.type === "final_plague") {
      const ids = (entry.data?.territories || []).map((pair) => pair?.[0]).filter((value) => isInt(value));
      try { map?.showPlague(ids); } catch { /* decoration */ }
    }
    try { map?.update(board, { animate: ["conquered", "placed", "black_death", "final_plague"].includes(entry.type) }); } catch { /* map may not be ready */ }
    if (boardImportant(entry)) {
      const line = safe(() => boardDescribe(entry, board), "");
      if (line) setLatest(line);
    }
    try { tellChat(entry); chat?.setBoard(board); } catch (error) { console.error(error); }
    renderHeader();
    renderPlayers();
    refreshSoon();
    if (entry.type === "game_over") {
      overHandled = false;
      void reloadView({ keepDraft: false }).then(() => {
        if (!destroyed && view?.phase === "over") restartLive();
      });
    }
    if (entry.type === "placed" && entry.seat === mySeat()) {
      placing.clear();
      placeHistory = [];
      placeSelected = null;
    }
  }

  function flushQueue() {
    if (!queue.length) return;
    const pending = queue;
    queue = [];
    for (const entry of pending) applyEvent(entry);
  }

  async function processQueue() {
    if (draining) return;
    draining = true;
    try {
      while (queue.length && !destroyed) {
        if (paceValue === "instant") {
          flushQueue();
          break;
        }
        const entry = queue.shift();
        applyEvent(entry);
        // only what can be seen takes time; a long queue goes faster instead of being skipped
        const share = QUIET.has(entry.type) ? 0 : entry.type === "roll" ? 0.6 : 1;
        const visible = queue.filter((other) => !QUIET.has(other.type)).length + 1;
        await wait(Math.min(PACE_MS[paceValue] * share, MAX_BEHIND_MS / visible));
      }
    } finally {
      draining = false;
    }
  }

  function enqueue(entry) {
    if (destroyed || !entry) return;
    if (isInt(entry.no) && isInt(board?.lastNo) && entry.no <= board.lastNo) return;
    if (!queue.length && !draining && (paceValue === "instant" || (isMyTurn() && entry.seat === mySeat()))) {
      applyEvent(entry);
      return;
    }
    queue.push(entry);
    void processQueue();
  }

  function startLive(after) {
    if (destroyed) return;
    try { liveHandle?.close(); } catch { /* already closed */ }
    liveHandle = live(id, {
      after,
      onEvent: (entry) => enqueue(entry),
      onText: (piece) => { try { chat?.text(piece); } catch { /* chat may not be ready */ } },
      onThinking: (piece) => { try { chat?.thinking(piece); } catch { /* chat may not be ready */ } },
      onDiary: (piece) => { try { chat?.diary(piece); } catch { /* chat may not be ready */ } },
      onStatus: (next) => {
        if (!next || typeof next !== "object") return;
        const previousOpen = mindsWasOpen;
        status = next;
        seconds = 0;
        renderHeader();
        if (typeof next.message === "string" && next.message.startsWith("cheat used") && !mindsRestarted) {
          mindsRestarted = true;
          void reloadView({ keepDraft: true }).then((fresh) => {
            if (!destroyed && fresh) {
              mindsWasOpen = Boolean(fresh.you?.minds_open);
              restartLive();
            }
          });
        } else {
          refreshSoon();
        }
        void previousOpen;
      },
      onState: (state) => {
        if (state === "refused") {
          toast("You no longer have access to this game.", "error");
        }
      },
    });
  }

  // minds are open now: other event numbers, and everything said and thought becomes visible
  function restartLive() {
    if (destroyed || !view) return;
    if (view.you?.minds_open) {
      try { chat?.destroy(); } catch { /* already destroyed */ }
      chat = null;
      chatNo = 0;
      clear(chatEl);
      void loadChat();
    }
    startLive(currentNumber());
  }

  function onPick(territoryId) {
    if (!isMyTurn() || busy) return;
    const seat = mySeat();
    if (onlyWaiting()) return;
    if (view.phase === "placement" || view.phase === "reinforce") {
      if (ownerOf(territoryId) !== seat) return;
      if (due() - [...placing.values()].reduce((sum, value) => sum + value, 0) <= 0) return;
      placing.set(territoryId, (placing.get(territoryId) || 0) + 1);
      placeHistory.push(territoryId);
      placeSelected = territoryId;
      renderTurn();
      return;
    }
    if (view.phase === "attack") {
      if (attackFrom === null) {
        if (ownerOf(territoryId) === seat && freeOf(territoryId) >= 1) {
          attackFrom = territoryId;
          attackTo = null;
          stopWhen = 1;
          oddsShown = null;
          renderTurn();
        }
        return;
      }
      if (attackTo === null) {
        if (neighboursOf(attackFrom).includes(territoryId) && ownerOf(territoryId) !== seat) {
          attackTo = territoryId;
          stopWhen = 1;
          oddsShown = null;
          renderTurn();
        }
        return;
      }
      return;
    }
    if (view.phase === "move") {
      if (moveFrom === null) {
        if (ownerOf(territoryId) === seat && freeOf(territoryId) >= 1) {
          moveFrom = territoryId;
          moveTo = null;
          moveArmies = freeOf(territoryId);
          renderTurn();
        }
        return;
      }
      if (moveTo === null && ownerOf(territoryId) === seat && reachableOwn(moveFrom).includes(territoryId)) {
        moveTo = territoryId;
        moveArmies = freeOf(moveFrom);
        renderTurn();
      }
      return;
    }
  }

  const heldKeys = new Set();
  let keySequence = [];
  async function triggerCheat() {
    if (Date.now() - cheatArmedAt < 5000) return;
    cheatArmedAt = Date.now();
    const ok = await dialog({
      title: "Open all thoughts?",
      body: "This opens every player's thoughts and secret talk for everyone in the game. The game stops counting for ratings.",
      buttons: [{ label: "Cancel", value: false }, { label: "Open thoughts", value: true, primary: true }],
    });
    if (!ok || destroyed) return;
    try {
      await api.cheat(id);
      toast("Thoughts are open for everyone now.", "good");
      mindsRestarted = false;
      await reloadView({ keepDraft: true });
      restartLive();
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    }
  }

  function onKeyDown(event) {
    if (destroyed) return;
    const target = event.target;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) return;
    const key = String(event.key || "").toLowerCase();
    if (!["i", "l", "m"].includes(key)) return;
    heldKeys.add(key);
    if (heldKeys.has("i") && heldKeys.has("l") && heldKeys.has("m")) {
      void triggerCheat();
      return;
    }
    const now = Date.now();
    keySequence = [...keySequence.filter((entry) => now - entry.at < 900), { key, at: now }];
    if (keySequence.map((entry) => entry.key).join("") === "ilm") {
      keySequence = [];
      void triggerCheat();
    }
  }

  function onKeyUp(event) {
    heldKeys.delete(String(event.key || "").toLowerCase());
  }

  async function loadChat() {
    try {
      const module = await import("./chat.js");
      if (destroyed || typeof module.createChat !== "function") return;
      chat = module.createChat(chatEl, {
        game: { ...view, id },
        api,
        onSend: (action) => sendAction(action),
      });
      if (view) {
        chatNo = Math.max(chatNo, view.events?.at(-1)?.no || 0); // it has read these from the view itself
        chat.setBoard(board);
        chat.setOpen(Boolean(view.you?.minds_open));
        chat.compose(view.you?.waiting || []);
        if (view.you?.minds_open) {
          const { thoughts } = await api.thoughts(id);
          for (const thought of thoughts || []) {
            if (thought.kind === "diary") chat?.diary(thought);
            else if (thought.kind === "thinking") chat?.thinking(thought);
          }
        }
      }
    } catch (error) {
      console.error(error);
      if (chat) return;
      clear(chatEl);
      chatEl.append(el("p", { class: "g-chat-fallback" }, "Talk is not available on this screen. You can still play the map."));
    }
  }

  async function init() {
    try {
      view = await api.view(id);
    } catch (error) {
      clear(root);
      root.append(el("main", { class: "panel stack" },
        el("h1", { tabindex: -1 }, "Could not open the game"),
        el("p", {}, error instanceof Error ? error.message : "The server did not answer."),
        el("div", { class: "row" },
          el("button", { type: "button", class: "btn primary", onclick: () => location.reload() }, "Try again"),
          el("a", { class: "btn", href: "#/" }, "Go to the start menu"))));
      return;
    }
    if (destroyed) return;
    status = view.status || status;
    mindsWasOpen = Boolean(view.you?.minds_open);
    board = boardFromView(view);
    try {
      map = createMap(mapEl, view.world, currentTheme());
      map.onPick(onPick);
      map.update(board, { animate: false });
    } catch (error) {
      toast("The map could not be drawn.", "error");
    }
    renderHeader();
    renderPlayers();
    renderTurn();
    void loadChat();
    void maybeGuide();
    startLive(currentNumber());
    timer = setInterval(() => {
      if (status && ["running", "pausing", "waiting"].includes(status.state)) seconds += 1;
      if (status?.state === "running") renderHeader();
    }, 1000);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("keyup", onKeyUp);
  }

  void init();

  return {
    destroy() {
      destroyed = true;
      if (timer) clearInterval(timer);
      if (drainTimer) clearTimeout(drainTimer);
      try { liveHandle?.close(); } catch { /* already closed */ }
      try { chat?.destroy(); } catch { /* already destroyed */ }
      try { map?.destroy(); } catch { /* already destroyed */ }
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("keyup", onKeyUp);
      queue = [];
    },
  };
}
