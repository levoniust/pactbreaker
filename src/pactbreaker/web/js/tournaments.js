// tournaments.js — tournaments between models and bots (#/tournaments list, the new
// tournament form, #/tournaments/ID one tournament). Plain words, theme colours only.
// The screen never decides a rule: it asks the server (/api/series, /api/settings/check)
// and shows the answer. The new form is as short as the start page: who plays, how many
// games, Start — everything else sits in one closed "More settings" group.

import { admin, api, tokens, ApiError } from "./api.js";
import { hostOnly } from "./hostkey.js";
import { clear, el, pageHead, svg, loadCss, toast, confirmDialog, field, store, duration } from "./ui.js";

const STATE_WORDS = { running: "Running", stopped: "Stopped", done: "Done", error: "Error" };
// The same bots the server knows (its book refuses any other name).
const BOTS = [
  ["random", "Plays without a plan"],
  ["greedy", "Attacks whenever it can"],
  ["defender", "Stays home and builds"],
  ["opportunist", "Waits for a weak spot"],
  ["pacifist", "Never attacks"],
  ["faker", "Makes promises it does not keep"],
  ["traitor", "Breaks pacts first"],
];
const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const SECONDS_KEY = "pactbreaker.model-seconds"; // the same key start.js writes: seconds per model test
// The three stops of the games slider: worlds played per pairing, in plain words.
const STOPS = [
  { worlds: 1, name: "Quick look", maps: "1 map per pairing", good: "a first glance: it shows whether the players answer at all" },
  { worlds: 3, name: "Fair", maps: "3 maps per pairing", good: "a fair first comparison between the players" },
  { worlds: 8, name: "Thorough", maps: "8 maps per pairing", good: "the surest answer; it takes the longest" },
];
// The defaults of "More settings"; the sentence next to its title names what differs.
const DEFAULTS = { territories: 24, rounds: 12, parallel: 1 };
const MAX_PLAYERS = 6;

function isInt(value) { return typeof value === "number" && Number.isInteger(value); }
function isObj(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
function capFirst(text) { return text ? text.charAt(0).toUpperCase() + text.slice(1) : text; }
function truncate(text, max) {
  const value = String(text == null ? "" : text);
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}
function plural(count, word) { return `${count} ${count === 1 ? word : `${word}s`}`; }

function botLabel(bot) {
  const found = BOTS.find(([name]) => name === bot);
  return found ? capFirst(found[0]) : capFirst(String(bot == null ? "" : bot));
}

function stateWord(state) {
  return STATE_WORDS[state] || "Unknown";
}

function stateChip(state) {
  const known = Object.prototype.hasOwnProperty.call(STATE_WORDS, state);
  return el("span", { class: `chip t-state${known ? ` t-state--${state}` : ""}` }, stateWord(state));
}

function modelSeconds(modelId) {
  const seconds = store.get(SECONDS_KEY, {});
  if (typeof seconds !== "object" || seconds === null) return undefined;
  const value = seconds[modelId];
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function mapWord(territories) {
  if (territories <= 20) return "Small";
  if (territories <= 40) return "Medium";
  return "Large";
}

// --- the list -------------------------------------------------------------------------

function showList(container) {
  loadCss("tournaments.css");
  clear(container);
  let destroyed = false;

  const root = el("main", { class: "panel stack t-panel" });
  const head = pageHead("Tournaments", { titleClass: "t-title" });
  const h1 = head.querySelector("h1");
  const intro = el("p", { class: "t-intro" },
    "A tournament lets AIs and bots play the same worlds in every seating, to find out which one plays best. Every game also counts on the scores page.");
  const newButton = el("button", {
    type: "button", class: "btn primary t-new",
    onclick: () => { if (!destroyed) showNewForm(container); },
  }, "New tournament");
  const listBox = el("div", { class: "t-list", "aria-label": "Tournaments", "aria-busy": "false" });
  root.appendChild(head);
  root.appendChild(intro);
  root.appendChild(newButton);
  root.appendChild(listBox);
  container.appendChild(root);
  h1.focus?.();

  function showError(error) {
    clear(listBox);
    const message = error instanceof ApiError && error.status === 403
      ? "Tournaments need the host link. Open the address the server printed at its start (it has #admin= in it) and try again."
      : (error && error.message) || "The tournaments could not be loaded.";
    listBox.appendChild(el("p", { class: "t-problem", role: "alert" }, message));
    listBox.appendChild(el("button", { type: "button", class: "btn", onclick: () => load() }, "Try again"));
  }

  async function askDelete(item) {
    const ok = await confirmDialog("Delete tournament",
      `Delete “${item.name}” and all its results? This cannot be undone.`, "Delete", "Keep");
    if (!ok || destroyed) return;
    try {
      await api.removeSeries(item.id);
      toast("Tournament deleted.", "good");
      await load();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function renderItem(item, detail) {
    const progress = isObj(detail) && isObj(detail.progress) ? detail.progress : null;
    const done = progress && isInt(progress.done) ? progress.done : null;
    const total = progress && isInt(progress.total) ? progress.total : null;
    const pct = done !== null && total ? Math.min(100, Math.round((done / total) * 100)) : 0;
    const bar = el("div", {
      class: "t-bar", role: "progressbar",
      "aria-valuemin": 0, "aria-valuemax": total === null ? 0 : total, "aria-valuenow": done === null ? 0 : done,
      "aria-label": `Games done of all in ${item.name}`,
    }, el("div", { class: "t-bar-fill" }));
    bar.firstChild.style.width = `${pct}%`;
    const meta = el("div", { class: "t-item-meta" },
      stateChip(item.state),
      done !== null && total !== null ? el("span", { class: "t-bar-text" }, `${done} of ${total} games`) : null,
      bar,
    );
    return el("div", { class: "t-item panel--flat" },
      el("div", { class: "t-item-main" },
        el("div", { class: "t-item-name" }, item.name || "(unnamed)"),
        meta,
      ),
      el("div", { class: "t-item-actions" },
        el("a", { class: "btn", href: `#/tournaments/${encodeURIComponent(item.id)}` }, "Open"),
        el("button", { type: "button", class: "btn danger", onclick: () => askDelete(item) }, "Delete"),
      ),
    );
  }

  async function load() {
    if (destroyed) return;
    listBox.setAttribute("aria-busy", "true");
    try {
      const data = await api.series();
      if (destroyed) return;
      const items = Array.isArray(data.series) ? data.series : [];
      const details = await Promise.all(items.map(async (item) => {
        try {
          return await api.series(item.id);
        } catch {
          return null; // the progress of one tournament must not spoil the list
        }
      }));
      if (destroyed) return;
      clear(listBox);
      if (!items.length) {
        listBox.appendChild(el("p", { class: "t-empty" },
          "No tournaments yet. Make the first one with New tournament."));
        return;
      }
      for (const [index, item] of items.entries()) {
        listBox.appendChild(renderItem(item, details[index]));
      }
    } catch (error) {
      if (destroyed) return;
      showError(error);
    } finally {
      if (!destroyed) listBox.setAttribute("aria-busy", "false");
    }
  }

  load();
  return { destroy() { destroyed = true; } };
}

// --- the new tournament form ------------------------------------------------------------

function showNewForm(container) {
  loadCss("tournaments.css");
  clear(container);
  let destroyed = false;
  let checkTimer = null;

  const state = {
    name: "Tournament 1",   // filled in at once, corrected once the list is known
    filledName: "Tournament 1",
    nameEdited: false,
    checked: new Set(), // keys of the ticked players: "model:<id>" or "bot:<name>"
    stop: 1,           // the middle stop, Fair
    territories: DEFAULTS.territories,
    rounds: DEFAULTS.rounds,
    parallel: DEFAULTS.parallel,
    efforts: {},       // model key -> thinking level, "" means as the model is set
    models: [],
    modelsNote: "",
    problems: [],      // what the server says is wrong
    estimate: null,
    checking: false,
    checkingDone: false,
    creating: false,
  };

  const root = el("main", { class: "panel stack t-panel t-newpanel" });
  const head = el("div", { class: "t-head" });
  const h1 = el("h1", { tabindex: -1, class: "t-title" }, "New tournament");
  const back = el("a", { class: "btn quiet t-back", href: "#/tournaments" }, "All tournaments");
  head.appendChild(h1);
  head.appendChild(back);

  // -- who plays: one tick per model and bot the server knows ----------------------------
  const pickNote = el("p", { class: "t-players-note" },
    "The table names are for this screen only: during the games the server calls the players plain names like “Ada” and “Ben”, so no model learns who it plays against.");
  const pickBox = el("div", { class: "t-picks", role: "group", "aria-label": "Who plays" });
  const pickProblem = el("p", { class: "t-problem", role: "status" });

  // -- how many games: a slider in plain words -------------------------------------------
  const slider = el("input", {
    type: "range", min: 0, max: STOPS.length - 1, step: 1, value: state.stop,
    "aria-label": "How many games",
    oninput: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value) && value >= 0 && value < STOPS.length) setStop(value);
    },
  });
  const stopButtons = STOPS.map((stop, index) => el("button", {
    type: "button", class: "btn t-stop", "aria-pressed": String(index === state.stop),
    onclick: () => setStop(index),
  }, stop.name, el("span", { class: "t-stop-maps" }, stop.maps)));
  const gamesLine = el("p", { class: "t-games-line", role: "status", "aria-live": "polite" });

  // -- start bar: the count, the server's time estimate, Start and the reason --------------
  const estimateLine = el("p", { class: "t-estimate", role: "status", "aria-live": "polite" });
  const reasonButton = el("button", { type: "button", class: "btn t-reason", hidden: true, onclick: () => focusFirstProblem() });
  const startButton = el("button", { type: "button", class: "btn primary t-start", onclick: () => create() }, "Start tournament");
  const startBar = el("div", { class: "t-start-bar" }, estimateLine, el("div", { class: "t-start-side" }, reasonButton, startButton));

  // -- more settings: one closed group with the defaults -----------------------------------
  const moreBox = el("details", { class: "t-more panel panel--flat" });
  const moreSummaryText = el("span", { class: "t-more-diff" });
  const moreSummary = el("summary", {}, el("span", { class: "t-more-title" }, "More settings"), moreSummaryText);
  const moreBody = el("div", { class: "stack stack--tight" });
  moreBox.appendChild(moreSummary);
  moreBox.appendChild(moreBody);

  const nameInput = el("input", {
    type: "text", maxlength: 100, value: state.name, "data-focus": "name",
    oninput: (event) => { state.name = event.target.value; state.nameEdited = true; renderProblems(); renderStart(); renderMoreSummary(); },
  });
  const nameProblem = el("p", { class: "t-problem", role: "status" });
  const nameField = field({ label: "Name", help: "A short name for this tournament.", input: nameInput });
  nameField.appendChild(nameProblem);

  const territoriesInput = el("input", {
    type: "number", min: 12, max: 60, step: 1, value: DEFAULTS.territories, "data-focus": "territories",
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value)) state.territories = value;
      renderMoreSummary();
      renderProblems();
      checkSoon();
    },
  });
  const territoriesProblem = el("p", { class: "t-problem", role: "status" });
  const territoriesField = field({ label: "Map size", help: "How many lands the map has, from 12 to 60.", input: territoriesInput });
  territoriesField.appendChild(territoriesProblem);

  const roundsInput = el("input", {
    type: "number", min: 1, max: 1000, step: 1, value: DEFAULTS.rounds, "data-focus": "rounds",
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value)) state.rounds = value;
      renderMoreSummary();
      renderProblems();
      checkSoon();
    },
  });
  const roundsProblem = el("p", { class: "t-problem", role: "status" });
  const roundsField = field({ label: "Rounds", help: "The game ends after this many rounds; the highest score wins.", input: roundsInput });
  roundsField.appendChild(roundsProblem);

  const parallelSelect = el("select", {
    "data-focus": "parallel",
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value) && value >= 1 && value <= 4) state.parallel = value;
      renderMoreSummary();
      renderStart();
      checkSoon();
    },
  }, ...[1, 2, 3, 4].map((n) => el("option", { value: n }, String(n))));
  parallelSelect.value = String(DEFAULTS.parallel);
  const parallelField = field({ label: "Games at the same time", help: "From 1 to 4 games played side by side.", input: parallelSelect });

  const effortBox = el("div", { class: "t-efforts", "aria-label": "Thinking levels" });
  const problemsBox = el("div", { class: "t-form-problems" });

  root.appendChild(head);
  root.appendChild(el("section", { class: "t-section", "aria-label": "Who plays" },
    el("h2", { class: "t-section-title" }, "Who plays"), pickBox, pickNote, pickProblem));
  root.appendChild(el("section", { class: "t-section", "aria-label": "How many games" },
    el("h2", { class: "t-section-title" }, "How many games"),
    el("div", { class: "t-slider-row" }, slider),
    el("div", { class: "t-stops", role: "group", "aria-label": "Stops of the games slider" }, ...stopButtons),
    gamesLine));
  root.appendChild(startBar);
  root.appendChild(moreBox);
  container.appendChild(root);
  h1.focus?.();

  function playersCount() { return state.checked.size; }
  function gamesCount() { return STOPS[state.stop].worlds * playersCount(); }

  // The order of the ticks: models first (as the book lists them), then the bots.
  function pickList() {
    const models = state.models.filter((m) => m && !m.cloud).map((model) => ({
      key: `model:${model.id}`,
      name: model.name || model.id,
      note: "AI model",
      model,
    }));
    const bots = BOTS.map(([name, note]) => ({ key: `bot:${name}`, name: botLabel(name), note, bot: name }));
    return [...models, ...bots];
  }

  function entrantByKey(key) {
    return pickList().find((entry) => entry.key === key) || null;
  }

  function renderPicks() {
    clear(pickBox);
    if (!state.models.length && state.modelsNote) {
      pickBox.appendChild(el("p", { class: "t-empty" }, state.modelsNote));
    }
    pickList().forEach((entry, index) => {
      const box = el("input", {
        type: "checkbox",
        checked: state.checked.has(entry.key),
        onchange: (event) => {
          if (event.target.checked) state.checked.add(entry.key);
          else state.checked.delete(entry.key);
          // The tick keeps the focus; only what depends on it is redrawn.
          renderEfforts();
          renderGamesLine();
          renderProblems();
          renderStart();
          checkSoon();
        },
      });
      if (index === 0) box.setAttribute("data-focus", "entrants");
      pickBox.appendChild(el("label", { class: "t-pick" }, box,
        el("span", { class: "t-pick-text" },
          el("span", { class: "t-pick-name" }, entry.name),
          el("span", { class: "t-pick-note" }, entry.note))));
    });
  }

  function renderEfforts() {
    clear(effortBox);
    for (const key of state.checked) {
      if (!key.startsWith("model:")) continue;
      const entry = entrantByKey(key);
      if (!entry || !entry.model) continue;
      const select = el("select", {
        "data-focus": `effort:${key}`,
        onchange: (event) => {
          state.efforts[key] = event.target.value;
          renderMoreSummary();
          checkSoon();
        },
      }, el("option", { value: "" }, "As the model is set"),
        ...EFFORTS.map((level) => el("option", { value: level }, capFirst(level))));
      select.value = state.efforts[key] || "";
      effortBox.appendChild(field({
        label: `Thinking level for ${truncate(entry.name, 40)}`,
        help: "How much the AI thinks before each move.",
        input: select,
      }));
    }
  }

  function renderMoreSummary() {
    const parts = [];
    if (state.territories !== DEFAULTS.territories) {
      parts.push(mapWord(state.territories) === mapWord(DEFAULTS.territories)
        ? `${state.territories} lands` : `${mapWord(state.territories)} map`);
    }
    if (state.rounds !== DEFAULTS.rounds) parts.push(plural(state.rounds, "round"));
    if (state.parallel !== DEFAULTS.parallel) parts.push(`${state.parallel} games at once`);
    const setEfforts = Object.values(state.efforts).filter(Boolean).length;
    if (setEfforts) parts.push(plural(setEfforts, "thinking level set"));
    if (String(state.name).trim() && String(state.name).trim() !== state.filledName) parts.push("a different name");
    moreSummaryText.textContent = parts.length ? parts.join(", ") : "All at the defaults";
  }

  function renderGamesLine() {
    const stop = STOPS[state.stop];
    slider.value = String(state.stop);
    slider.setAttribute("aria-valuetext", `${stop.name}: ${stop.maps}`);
    for (const [index, button] of stopButtons.entries()) {
      button.classList.toggle("t-stop--on", index === state.stop);
      button.setAttribute("aria-pressed", String(index === state.stop));
    }
    const games = gamesCount();
    clear(gamesLine);
    if (!playersCount()) {
      gamesLine.append(`${stop.name}: ${stop.maps}.`);
      return;
    }
    gamesLine.append(`${stop.name}: ${stop.maps}, ${plural(games, "game")} in all. Good for ${stop.good}.`);
  }

  function setStop(index) {
    state.stop = index;
    renderGamesLine();
    renderStart();
  }

  function changes() {
    return {
      players: playersCount(),
      territories: state.territories,
      win_mode: "round_limit",
      round_limit: state.rounds,
    };
  }

  function seatsPayload() {
    return [...state.checked].map((key) => {
      const entry = entrantByKey(key);
      const item = { name: entry ? truncate(entry.name, 100) : key, kind: key.startsWith("model:") ? "llm" : "bot" };
      if (entry && entry.model) {
        const seconds = modelSeconds(entry.model.id);
        if (seconds !== undefined) item.seconds = seconds;
        item.model_id = entry.model.id; // the server knows its times from earlier games
      }
      return item;
    });
  }

  function clientProblems() {
    const out = [];
    if (!String(state.name).trim()) out.push({ field: "name", text: "Give the tournament a name." });
    if (playersCount() < 2) out.push({ field: "entrants", text: "Tick at least two players in the list." });
    else if (playersCount() > MAX_PLAYERS) out.push({ field: "entrants", text: `At most ${MAX_PLAYERS} players play at one table: untick one.` });
    return out;
  }

  function problemFieldFor(text) {
    const lowered = String(text).toLowerCase();
    if (lowered.includes("territories") || lowered.includes("regions")) return "territories";
    if (lowered.includes("players")) return "entrants";
    if (lowered.includes("round")) return "rounds";
    return null;
  }

  function renderProblems() {
    const client = clientProblems();
    const byField = { name: [], entrants: [], territories: [], rounds: [] };
    for (const problem of client) {
      if (byField[problem.field]) byField[problem.field].push(problem.text);
    }
    const unmatched = [];
    for (const problem of state.problems) {
      const target = problemFieldFor(problem);
      if (target && byField[target]) byField[target].push(String(problem));
      else unmatched.push(String(problem));
    }
    nameProblem.textContent = byField.name.join(" ");
    pickProblem.textContent = byField.entrants.join(" ");
    territoriesProblem.textContent = byField.territories.join(" ");
    roundsProblem.textContent = byField.rounds.join(" ");
    clear(problemsBox);
    for (const text of unmatched) problemsBox.appendChild(el("p", { class: "t-problem", role: "status" }, text));
  }

  function allProblems() {
    return [...clientProblems().map((problem) => problem), ...state.problems.map((text) => ({ field: problemFieldFor(text) || "", text: String(text) }))];
  }

  function focusFirstProblem() {
    const problems = allProblems();
    if (!problems.length) return;
    const field = problems[0].field;
    if (field && field !== "entrants") moreBox.open = true;
    const target = document.querySelector(`[data-focus="${CSS.escape(field || "")}"]`)
      || (field === "entrants" ? pickBox.querySelector("input") : moreBox.querySelector("input, select"));
    if (target) {
      target.focus();
      target.scrollIntoView({ block: "nearest" });
    }
  }

  function renderStart() {
    const problems = allProblems();
    startButton.disabled = problems.length > 0 || state.creating;
    startButton.textContent = state.creating ? "Starting…" : "Start tournament";
    if (problems.length) {
      reasonButton.hidden = false;
      reasonButton.textContent = truncate(problems[0].text, 90);
      reasonButton.setAttribute("aria-label", `Why Start is locked: ${problems[0].text}`);
    } else {
      reasonButton.hidden = true;
      reasonButton.textContent = "";
    }
    renderEstimate();
  }

  function renderEstimate() {
    clear(estimateLine);
    const games = gamesCount();
    if (playersCount() < 2) {
      estimateLine.textContent = "";
      return;
    }
    estimateLine.append(`That makes ${plural(games, "game")}.`);
    if (state.checking) {
      estimateLine.append(" Working out how long this takes…");
      return;
    }
    const estimate = state.estimate;
    if (isObj(estimate) && typeof estimate.expected === "number" && estimate.expected > 0) {
      const parallel = Math.max(1, state.parallel);
      const total = (estimate.expected * games) / parallel;
      const low = typeof estimate.low === "number" ? (estimate.low * games) / parallel : null;
      const high = typeof estimate.high === "number" ? (estimate.high * games) / parallel : null;
      estimateLine.append(` ${capFirst(duration(total))} in total`);
      if (low !== null && high !== null) estimateLine.append(` (between ${duration(low)} and ${duration(high)})`);
      estimateLine.append(`, about ${duration(estimate.expected)} per game.`);
    } else if (state.checkingDone && ![...state.checked].some((key) => key.startsWith("model:"))) {
      estimateLine.append(" Bots play without thinking time, so this goes fast.");
    } else if (state.checkingDone) {
      // The server gave no usable time: say so, and point to the models page. Never invent a number.
      estimateLine.append(" ");
      estimateLine.append(document.createTextNode("No time estimate yet: "));
      estimateLine.appendChild(el("a", { href: "#/models" }, "test the model first"));
      estimateLine.append(".");
    } else {
      estimateLine.append(" Working out how long this takes…");
    }
  }

  function checkSoon() {
    if (checkTimer !== null) clearTimeout(checkTimer);
    checkTimer = setTimeout(() => { checkTimer = null; refreshChecks(); }, 250);
  }

  let newestCheck = 0; // an older answer that comes late no longer counts
  async function refreshChecks() {
    if (destroyed) return;
    newestCheck += 1;
    const mine = newestCheck;
    if (playersCount() < 2 || playersCount() > MAX_PLAYERS) {
      // The server cannot say anything useful here; the client problems stand.
      state.checking = false;
      state.checkingDone = false;
      state.problems = [];
      state.estimate = null;
      renderProblems();
      renderStart();
      return;
    }
    state.checking = true;
    renderEstimate();
    try {
      const data = await api.checkSettings({ preset: "standard", changes: changes() }, seatsPayload());
      if (destroyed || mine !== newestCheck) return;
      state.problems = Array.isArray(data.problems) ? data.problems : [];
      state.estimate = isObj(data.estimate) ? data.estimate : null;
    } catch (error) {
      if (destroyed || mine !== newestCheck) return;
      state.problems = [error.message];
      state.estimate = null;
    }
    state.checking = false;
    state.checkingDone = true;
    renderProblems();
    renderStart();
  }

  async function create() {
    if (state.creating || destroyed) return;
    const problems = allProblems();
    if (problems.length) {
      toast(problems[0].text, "error");
      return;
    }
    state.creating = true;
    renderStart();
    try {
      const body = {
        name: String(state.name).trim(),
        settings: changes(),
        entrants: [...state.checked].map((key) => {
          const entry = entrantByKey(key);
          const item = { name: entry ? truncate(entry.name, 100) : key };
          if (key.startsWith("model:")) {
            item.model_id = key.slice("model:".length);
            const effort = state.efforts[key];
            if (effort) item.effort = effort;
          } else {
            item.bot = key.slice("bot:".length);
          }
          return item;
        }),
        worlds: STOPS[state.stop].worlds,
        parallel: state.parallel,
      };
      const data = await api.createSeries(body);
      if (destroyed) return;
      toast("Tournament started.", "good");
      location.hash = `#/tournaments/${encodeURIComponent(data.id)}`;
    } catch (error) {
      if (destroyed) return;
      toast(error.message, "error");
      state.creating = false;
      renderStart();
    }
  }

  // The name is filled in: the number after the tournaments that already are.
  function fillName(count) {
    if (state.nameEdited) return; // what is typed stands
    state.filledName = `Tournament ${count + 1}`;
    state.name = state.filledName;
    nameInput.value = state.name;
    renderMoreSummary();
  }

  api.series().then((data) => {
    if (destroyed) return;
    fillName(Array.isArray(data.series) ? data.series.length : 0);
  }).catch(() => {
    if (destroyed) return;
    fillName(0);
  });

  api.models().then((data) => {
    if (destroyed) return;
    state.models = Array.isArray(data.models) ? data.models : [];
    state.modelsNote = "No models in the book — bots still work";
    const hasLocal = state.models.some((m) => m && !m.cloud);
    if (!hasLocal) state.modelsNote = "No local models in the book — add one on the models page, or use bots";
    renderPicks();
  }).catch(() => {
    if (destroyed) return;
    state.models = [];
    state.modelsNote = "The model book could not be read — bots still work";
    renderPicks();
  });

  moreBody.appendChild(nameField);
  moreBody.appendChild(el("div", { class: "grid grid--2" }, territoriesField, roundsField));
  moreBody.appendChild(parallelField);
  moreBody.appendChild(effortBox);
  moreBody.appendChild(problemsBox);

  renderPicks();
  renderEfforts();
  renderGamesLine();
  renderMoreSummary();
  renderProblems();
  renderStart();

  return {
    destroy() {
      destroyed = true;
      if (checkTimer !== null) clearTimeout(checkTimer);
    },
  };
}

// --- one tournament ---------------------------------------------------------------------

function leaderSentence(summary) {
  if (!isObj(summary) || !isObj(summary.entrants)) return "No results yet.";
  const done = isInt(summary.done) ? summary.done : 0;
  if (!done) return "No games are finished yet.";
  const rows = Object.entries(summary.entrants)
    .filter(([, stats]) => isObj(stats))
    .sort((a, b) => (b[1].wins || 0) - (a[1].wins || 0));
  if (!rows.length) return "No games are finished yet.";
  const differences = isObj(summary.differences) && Array.isArray(summary.differences.entrants)
    ? summary.differences.entrants : [];
  // Certainty comes from the server's own report only: with no differences at all,
  // no lead is ever called sure.
  const enough = differences.some((d) => isObj(d) && d.insufficient === false);
  const topWins = rows[0][1].wins || 0;
  const word = done === 1 ? "game" : "games";
  const level = rows.filter(([, stats]) => (stats.wins || 0) === topWins);
  const namesOf = (list) => list.length === 1 ? list[0][0]
    : `${list.slice(0, -1).map(([name]) => name).join(", ")} and ${list[list.length - 1][0]}`;
  if (level.length > 1) {
    return `${namesOf(level)} are level with ${topWins} ${word} each.`
      + (enough ? "" : " Too few games to be sure who is best.");
  }
  const first = rows[0][0];
  const second = rows[1]?.[0];
  const sure = !second || differences.some((d) => isObj(d) && d.winner === first && [d.a, d.b].includes(second));
  const verb = done >= (summary.total || Infinity) ? "won" : "leads with";
  return `${first} ${verb} ${topWins} of ${done} ${word}` + (sure ? "." : "; too few games to be sure.");
}

function ratingChanges(summary) {
  const out = {};
  const differences = isObj(summary) && isObj(summary.differences) && Array.isArray(summary.differences.entrants)
    ? summary.differences.entrants : [];
  for (const entry of differences) {
    if (!isObj(entry) || typeof entry.mean_diff !== "number" || !Number.isFinite(entry.mean_diff)) continue;
    if (typeof entry.a !== "string" || typeof entry.b !== "string") continue;
    // mean_diff is places[a] minus places[b]: a smaller place is better, so flip the sign
    out[entry.a] = (out[entry.a] || 0) - entry.mean_diff;
    out[entry.b] = (out[entry.b] || 0) + entry.mean_diff;
  }
  return out;
}

function ratingWord(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const rounded = Math.round(value * 100) / 100;
  if (rounded > 0) return `+${rounded.toFixed(2)}`;
  return rounded.toFixed(2);
}

function rankingRows(summary) {
  if (!isObj(summary) || !isObj(summary.entrants)) return [];
  return Object.entries(summary.entrants)
    .filter(([, stats]) => isObj(stats))
    .map(([name, stats]) => ({ name, stats }))
    .sort((a, b) => {
      const wins = (b.stats.wins || 0) - (a.stats.wins || 0);
      if (wins !== 0) return wins;
      const placeA = typeof a.stats.mean_place === "number" ? a.stats.mean_place : Infinity;
      const placeB = typeof b.stats.mean_place === "number" ? b.stats.mean_place : Infinity;
      if (placeA !== placeB) return placeA - placeB;
      return a.name.localeCompare(b.name);
    });
}

function renderRanking(box, summary) {
  clear(box);
  box.appendChild(el("h2", {}, "Ranking"));
  const rows = rankingRows(summary);
  if (!rows.length) {
    box.appendChild(el("p", { class: "t-empty" }, "No results yet."));
    return;
  }
  const changes = ratingChanges(summary);
  const head = el("tr", {},
    el("th", { scope: "col" }, "Place"),
    el("th", { scope: "col" }, "Player"),
    el("th", { scope: "col", title: "Games this player won." }, "Wins"),
    el("th", { scope: "col", title: "The average finishing place over the games played; 1 is the best place." }, "Average rank"),
    el("th", { scope: "col", title: "How many places better (+) or worse (−) this player finished than the other players, on average, in the games they played together." }, "Rating change"),
    el("th", { scope: "col", title: "Pacts kept: deals this player kept to the end. Pacts broken: deals this player broke." }, "Pacts kept / broken"),
    el("th", { scope: "col", title: "Answers that did not work: times a safe fallback move was played instead. Retries before that are included." }, "Answers that did not work"),
  );
  const body = rows.map(({ name, stats }, index) => {
    const meanPlace = typeof stats.mean_place === "number" && Number.isFinite(stats.mean_place)
      ? (Math.round(stats.mean_place * 10) / 10).toFixed(1) : "—";
    const pacts = `${stats.pacts_kept || 0} / ${stats.pacts_broken || 0}`;
    return el("tr", {},
      el("td", {}, String(index + 1)),
      el("td", { class: "t-name" }, name),
      el("td", { title: "Games this player won." }, String(stats.wins || 0)),
      el("td", { title: "The average finishing place over the games played; 1 is the best place." }, meanPlace),
      el("td", { title: "How many places better (+) or worse (−) this player finished than the other players, on average, in the games they played together." }, ratingWord(changes[name])),
      el("td", { title: "Pacts kept: deals this player kept to the end. Pacts broken: deals this player broke." }, pacts),
      el("td", { title: "Answers that did not work: times a safe fallback move was played instead. Retries before that are included." }, String(stats.fallbacks || 0)),
    );
  });
  box.appendChild(el("div", { class: "t-scroll" },
    el("table", { class: "t-table" }, el("thead", {}, head), el("tbody", {}, ...body))));
}

function renderChart(box, summary) {
  clear(box);
  box.appendChild(el("h2", {}, "Wins per player"));
  const rows = rankingRows(summary);
  if (!rows.length) {
    box.appendChild(el("p", { class: "t-empty" }, "No results yet."));
    return;
  }
  const max = Math.max(...rows.map(({ stats }) => stats.wins || 0), 0);
  const rowHeight = 30;
  const narrow = window.innerWidth < 640;
  const labelWidth = narrow ? 110 : 150;
  const barMax = narrow ? 130 : 420;
  const height = rows.length * rowHeight + 8;
  const chart = svg("svg", {
    viewBox: `0 0 ${labelWidth + barMax + 56} ${height}`,
    class: "t-chart-svg", role: "img",
    "aria-label": `Bar chart of wins: ${rows.map(({ name, stats }) => `${name} ${stats.wins || 0}`).join(", ")}`,
  });
  rows.forEach(({ name, stats }, index) => {
    const wins = stats.wins || 0;
    const y = index * rowHeight + 4;
    const width = max > 0 ? Math.round((wins / max) * barMax) : 0;
    chart.appendChild(svg("text", { x: 0, y: y + 15, class: "t-chart-label" }, truncate(name, narrow ? 14 : 22)));
    if (width > 0) {
      chart.appendChild(svg("rect", { x: labelWidth, y, width, height: rowHeight - 10, rx: 2, class: "t-chart-bar" }));
    }
    chart.appendChild(svg("text", { x: labelWidth + width + 8, y: y + 15, class: "t-chart-num" }, String(wins)));
  });
  box.appendChild(chart);
}

function renderHeadToHead(box, summary) {
  const differences = isObj(summary) && isObj(summary.differences) && Array.isArray(summary.differences.entrants)
    ? summary.differences.entrants : [];
  if (!differences.length) return false;
  const keys = [...new Set(differences.flatMap((d) => [d.a, d.b]).filter((k) => typeof k === "string"))].sort();
  if (keys.length < 2) return false;
  clear(box);
  box.appendChild(el("h2", {}, "Who is surely better?"),
    el("p", { class: "t-empty" }, "A name stands only where the difference is too large to be luck."));
  const pairFor = (a, b) => differences.find((d) => (d.a === a && d.b === b) || (d.a === b && d.b === a));
  const head = el("tr", {}, el("th", { scope: "col" }, ""),
    ...keys.map((key) => el("th", { scope: "col", title: key }, truncate(key, 14))));
  const body = keys.map((rowKey) => el("tr", {},
    el("th", { scope: "row", title: rowKey }, truncate(rowKey, 14)),
    ...keys.map((colKey) => {
      if (rowKey === colKey) return el("td", { class: "t-h2h-cell" }, "—");
      const pair = pairFor(rowKey, colKey);
      if (!pair) return el("td", { class: "t-h2h-cell", title: `No games played between ${rowKey} and ${colKey} yet.` }, "—");
      const games = isInt(pair.games) ? pair.games : 0;
      const text = typeof pair.winner === "string" && pair.winner ? truncate(pair.winner, 14) : "not sure";
      const title = pair.winner
        ? `${games} ${games === 1 ? "game" : "games"} between ${rowKey} and ${colKey}: ${pair.winner} finished better on average.`
        : `${games} ${games === 1 ? "game" : "games"} between ${rowKey} and ${colKey}: ${pair.note || "no clear winner"}.`;
      return el("td", { class: "t-h2h-cell", title }, text);
    }),
  ));
  box.appendChild(el("div", { class: "t-scroll" },
    el("table", { class: "t-table t-h2h" }, el("thead", {}, head), el("tbody", {}, ...body))));
  return true;
}

function showOne(container, id) {
  loadCss("tournaments.css");
  clear(container);
  let destroyed = false;
  let timer = null;
  let lastJson = "";
  let lastState = "";

  const root = el("main", { class: "panel stack t-panel" });
  const head = el("div", { class: "t-head" });
  const h1 = el("h1", { tabindex: -1, class: "t-title" }, "Tournament");
  const chipBox = el("span");
  const back = el("a", { class: "btn quiet t-back", href: "#/tournaments" }, "All tournaments");
  head.appendChild(h1);
  head.appendChild(chipBox);
  head.appendChild(back);
  // One sentence with the result so far, then the table, then the games.
  const sentence = el("p", { class: "t-sentence", role: "status", "aria-live": "polite" });
  const rankBox = el("section", { class: "t-rank-section", "aria-label": "Ranking" });
  const gamesBox = el("section", { class: "t-games-section", "aria-label": "The games" });
  const progressBox = el("div", { class: "t-progress" });
  const controls = el("div", { class: "row t-controls" });
  const liveBox = el("div", { class: "t-live", "aria-label": "Games running now" });
  const failedBox = el("div");
  const chartBox = el("section", { class: "t-chart-section", "aria-label": "Wins per player" });
  const h2hBox = el("section", { class: "t-h2h-section", "aria-label": "Who is surely better?" });
  root.appendChild(head);
  root.appendChild(sentence);
  root.appendChild(rankBox);
  gamesBox.appendChild(progressBox);
  gamesBox.appendChild(controls);
  gamesBox.appendChild(liveBox);
  gamesBox.appendChild(failedBox);
  root.appendChild(gamesBox);
  root.appendChild(chartBox);
  root.appendChild(h2hBox);
  container.appendChild(root);
  h1.focus?.();

  function watch(gameId, hostToken) {
    if (typeof hostToken === "string" && hostToken) tokens.save(gameId, { host: hostToken });
    location.hash = `#/game/${encodeURIComponent(gameId)}`;
  }

  function renderLive(data) {
    clear(liveBox);
    const live = Array.isArray(data.live) ? data.live : [];
    if (!live.length) {
      if (data.state === "running") {
        liveBox.appendChild(el("h2", {}, "Games running now"));
        liveBox.appendChild(el("p", { class: "t-empty" }, "No game is being played at this moment."));
      }
      return;
    }
    liveBox.appendChild(el("h2", {}, "Games running now"));
    for (const entry of live) {
      if (!isObj(entry) || typeof entry.game !== "string") continue;
      liveBox.appendChild(el("div", { class: "t-live-row" },
        el("span", { class: "t-live-id", title: entry.game }, `Game ${truncate(entry.game, 24)}`),
        el("button", {
          type: "button", class: "btn",
          onclick: () => watch(entry.game, entry.host_token),
        }, "Watch"),
      ));
    }
  }

  // The button's word and use only change with the state. A refresh that only
  // moves the numbers must not rebuild it, or a press held over the refresh is lost.
  let controlsKey = null;

  function renderControls(data) {
    const key = data.state === "running" ? "pause" : data.state === "done" ? null : "goon";
    if (key === controlsKey) return;
    controlsKey = key;
    clear(controls);
    if (data.state === "running") {
      controls.appendChild(el("button", {
        type: "button", class: "btn danger",
        onclick: async () => {
          try {
            await api.stopSeries(id);
            toast("Tournament paused.", "good");
            await refresh(true);
          } catch (error) {
            toast(error.message, "error");
          }
        },
      }, "Pause"));
    } else if (data.state !== "done") {
      controls.appendChild(el("button", {
        type: "button", class: "btn primary",
        onclick: async () => {
          try {
            await api.continueSeries(id);
            toast("Tournament is going on.", "good");
            await refresh(true);
          } catch (error) {
            toast(error.message, "error");
          }
        },
      }, "Go on"));
    }
  }

  function renderProgress(data) {
    clear(progressBox);
    const progress = isObj(data.progress) ? data.progress : null;
    const done = progress && isInt(progress.done) ? progress.done : 0;
    const total = progress && isInt(progress.total) ? progress.total : 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    const bar = el("div", {
      class: "t-bar", role: "progressbar",
      "aria-valuemin": 0, "aria-valuemax": total, "aria-valuenow": done,
      "aria-label": `Games done of all in ${data.name || "this tournament"}`,
    }, el("div", { class: "t-bar-fill" }));
    bar.firstChild.style.width = `${pct}%`;
    progressBox.appendChild(el("h2", {}, "The games"));
    progressBox.appendChild(bar);
    progressBox.appendChild(el("span", { class: "t-bar-text" }, `${done} of ${total} ${total === 1 ? "game" : "games"} done`));

    clear(failedBox);
    const failed = progress && Array.isArray(progress.failed) ? progress.failed : [];
    if (failed.length) {
      const shown = failed.slice(0, 3).map((entry) => {
        const why = isObj(entry) && typeof entry.why === "string" && entry.why ? entry.why : "it could not be played";
        const gameId = isObj(entry) && typeof entry.id === "string" ? entry.id : "";
        return el("span", { title: gameId }, why);
      });
      failedBox.appendChild(el("p", { class: "t-failed", role: "status" },
        `${failed.length} ${failed.length === 1 ? "game" : "games"} could not be played: `, ...shown,
        failed.length > 3 ? ` and ${failed.length - 3} more.` : ".",
      ));
    }
  }

  function render(data) {
    h1.textContent = data.name || "Tournament";
    clear(chipBox);
    chipBox.appendChild(stateChip(data.state));
    sentence.textContent = leaderSentence(data.summary);
    renderRanking(rankBox, data.summary);
    renderProgress(data);
    renderControls(data);
    renderLive(data);
    renderChart(chartBox, data.summary);
    if (!renderHeadToHead(h2hBox, data.summary)) clear(h2hBox);
  }

  function stopLoop() {
    destroyed = true;
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
    document.removeEventListener("visibilitychange", onVisible);
  }

  function showError(error) {
    const message = error instanceof ApiError && error.status === 404
      ? "This tournament is not on the server any more."
      : (error && error.message) || "This tournament could not be loaded.";
    stopLoop();
    clear(container);
    container.appendChild(el("main", { class: "panel stack" },
      el("h1", { tabindex: -1 }, "Tournament"),
      el("p", { role: "alert" }, message),
      el("div", { class: "row" },
        el("button", { type: "button", class: "btn", onclick: () => showOne(container, id) }, "Try again"),
        el("a", { class: "btn", href: "#/tournaments" }, "All tournaments"),
      ),
    ));
    container.querySelector("h1")?.focus?.();
    // "Try again" builds a fresh screen; this one is done.
  }

  async function refresh(force) {
    if (destroyed) return;
    try {
      const data = await api.series(id);
      if (destroyed) return;
      const json = JSON.stringify(data);
      if (!force && json === lastJson) return; // nothing changed: keep the page as it is
      lastJson = json;
      lastState = data.state;
      render(data);
    } catch (error) {
      if (destroyed) return;
      if (!lastJson) showError(error);
      else toast(error.message, "error");
    }
  }

  // Refresh every 5 s, only while something runs and the page is visible.
  timer = setInterval(() => {
    if (destroyed) return;
    if (document.visibilityState !== "visible") return;
    if (lastState !== "running") return;
    refresh();
  }, 5000);
  const onVisible = () => {
    if (destroyed) return;
    if (document.visibilityState === "visible" && lastState === "running") refresh();
  };
  document.addEventListener("visibilitychange", onVisible);

  refresh(true);
  return {
    destroy() {
      destroyed = true;
      if (timer !== null) clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    },
  };
}

export function show(container, params) {
  const parts = Array.isArray(params) ? params : [];
  if (!container) return { destroy() {} };
  if (hostOnly(container, admin.has(), "Tournaments need")) return { destroy() {} };
  if (parts.length >= 2 && typeof parts[1] === "string" && parts[1]) {
    return showOne(container, parts[1]);
  }
  return showList(container);
}