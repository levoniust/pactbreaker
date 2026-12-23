// tournaments.js — tournaments between models and bots (#/tournaments list, the new
// tournament form, #/tournaments/ID one tournament). Plain words, theme colours only.
// The screen never decides a rule: it asks the server (/api/series) and shows the answer.

import { api, tokens, ApiError } from "./api.js";
import { clear, el, svg, loadCss, toast, confirmDialog, field, store, duration } from "./ui.js";

const STATE_WORDS = { running: "Running", stopped: "Stopped", done: "Done", error: "Error" };
const BOTS = [
  ["random", "Random — plays without a plan"],
  ["greedy", "Greedy — attacks whenever it can"],
  ["defender", "Defender — stays home and builds"],
  ["opportunist", "Opportunist — waits for a weak spot"],
  ["pacifist", "Pacifist — never attacks"],
  ["faker", "Faker — makes promises it does not keep"],
  ["traitor", "Traitor — breaks pacts first"],
];
const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const SECONDS_KEY = "pactbreaker.model-seconds"; // the same key start.js writes: seconds per model test

function isInt(value) { return typeof value === "number" && Number.isInteger(value); }
function isObj(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
function capFirst(text) { return text ? text.charAt(0).toUpperCase() + text.slice(1) : text; }
function truncate(text, max) {
  const value = String(text == null ? "" : text);
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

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

// --- the list -------------------------------------------------------------------------

function showList(container) {
  loadCss("tournaments.css");
  clear(container);
  let destroyed = false;

  const root = el("main", { class: "panel stack t-panel" });
  const h1 = el("h1", { tabindex: -1, class: "t-title" }, "Tournaments");
  const intro = el("p", { class: "t-intro" },
    "A tournament lets AIs and bots play the same worlds in every seating, to find out which one plays best.");
  const newButton = el("button", {
    type: "button", class: "btn primary t-new",
    onclick: () => { if (!destroyed) showNewForm(container); },
  }, "New tournament");
  const listBox = el("div", { class: "t-list", "aria-label": "Tournaments", "aria-busy": "false" });
  root.appendChild(h1);
  root.appendChild(intro);
  root.appendChild(newButton);
  root.appendChild(listBox);
  container.appendChild(root);
  h1.focus?.();

  function showError(error) {
    clear(listBox);
    const message = error instanceof ApiError && error.status === 403
      ? "Tournaments need the admin token. Open the address the server printed at its start — it begins with #admin= — and try again."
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

function newEntrant(index) {
  return { name: `Player ${index + 1}`, kind: "bot", bot: "greedy", model_id: "", effort: "" };
}

function showNewForm(container) {
  loadCss("tournaments.css");
  clear(container);
  let destroyed = false;
  let checkTimer = null;

  const state = {
    name: "",
    players: 2,
    entrants: [newEntrant(0), newEntrant(1)],
    territories: 24,
    rounds: 12,
    worlds: 4,
    parallel: 1,
    models: [],
    modelsNote: "",
    problems: [],
    estimate: null,
    checking: false,
    checkingDone: false,
    creating: false,
  };

  const root = el("main", { class: "panel stack t-panel" });
  const h1 = el("h1", { tabindex: -1, class: "t-title" }, "New tournament");
  const intro = el("p", { class: "t-intro" },
    "The same players meet on the same maps in every seating, so neither the map nor the turn order decides.");
  const form = el("div", { class: "t-form" });
  root.appendChild(h1);
  root.appendChild(intro);
  root.appendChild(form);
  container.appendChild(root);
  h1.focus?.();

  // -- the pieces that change on their own ------------------------------------------

  const nameInput = el("input", {
    type: "text", maxlength: 100, placeholder: "For example: autumn duel",
    oninput: (event) => { state.name = event.target.value; renderProblems(); renderActions(); },
  });
  const nameProblem = el("p", { class: "t-problem", role: "status" });
  const nameField = field({ label: "Name", help: "A short name for this tournament.", input: nameInput });
  nameField.appendChild(nameProblem);

  const playersSelect = el("select", {
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (!Number.isFinite(value) || value < 2 || value > 6) return;
      state.players = value;
      while (state.entrants.length < value) state.entrants.push(newEntrant(state.entrants.length));
      state.entrants.length = value;
      renderEntrants();
      renderProblems();
      renderCount();
      checkSoon();
    },
  }, ...[2, 3, 4, 5, 6].map((n) => el("option", { value: n }, String(n))));
  playersSelect.value = 2;
  const playersField = field({ label: "Players", help: "From 2 to 6. Each one is an AI model or a simple bot.", input: playersSelect });
  const playersNote = el("p", { class: "t-players-note" },
    "The table names are for this screen only: during the games the server calls the players plain names like “Ada” and “Ben”, so no model learns who it plays against.");
  const playersProblem = el("p", { class: "t-problem", role: "status" });

  const territoriesInput = el("input", {
    type: "number", min: 12, max: 60, step: 1, value: 24,
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      state.territories = Number.isFinite(value) ? value : state.territories;
      renderProblems();
      checkSoon();
    },
  });
  const territoriesField = field({ label: "Map size", help: "How many territories the map has, from 12 to 60.", input: territoriesInput });
  const territoriesProblem = el("p", { class: "t-problem", role: "status" });

  const roundsInput = el("input", {
    type: "number", min: 1, max: 1000, step: 1, value: 12,
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      state.rounds = Number.isFinite(value) ? value : state.rounds;
      renderProblems();
      checkSoon();
    },
  });
  const roundsField = field({ label: "Rounds", help: "The game ends after this many rounds; the highest score wins.", input: roundsInput });
  const roundsProblem = el("p", { class: "t-problem", role: "status" });

  const worldsInput = el("input", {
    type: "number", min: 1, max: 50, step: 1, value: 4,
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value)) state.worlds = value;
      renderCount();
    },
  });
  const worldsField = field({ label: "Worlds", help: "How many different maps, from 1 to 50. Every world is played in every seating.", input: worldsInput });

  const parallelSelect = el("select", {
    onchange: (event) => {
      const value = parseInt(event.target.value, 10);
      if (Number.isFinite(value) && value >= 1 && value <= 4) state.parallel = value;
      renderCount();
    },
  }, ...[1, 2, 3, 4].map((n) => el("option", { value: n }, String(n))));
  parallelSelect.value = 1;
  const parallelField = field({ label: "Games at the same time", help: "From 1 to 4 games played side by side.", input: parallelSelect });

  const entrantsBox = el("div", { class: "t-entrants", "aria-label": "Who plays" });
  const countLine = el("p", { class: "t-count-line", role: "status", "aria-live": "polite" });
  const problemsBox = el("div", { class: "t-form-problems" });
  const actions = el("div", { class: "t-form-actions" });

  function changes() {
    return {
      players: state.players,
      territories: state.territories,
      win_mode: "round_limit",
      round_limit: state.rounds,
    };
  }

  function seatsPayload() {
    return state.entrants.map((entrant) => {
      const item = { name: entrant.name, kind: entrant.kind === "model" ? "llm" : "bot" };
      if (entrant.kind === "model") {
        const seconds = modelSeconds(entrant.model_id);
        if (seconds !== undefined) item.seconds = seconds;
      }
      return item;
    });
  }

  function clientProblems() {
    const out = [];
    if (!String(state.name).trim()) out.push({ field: "name", text: "Give the tournament a name." });
    const seen = new Set();
    state.entrants.forEach((entrant, index) => {
      const name = String(entrant.name || "").trim();
      if (!name) out.push({ field: `entrant-${index}`, text: `Player ${index + 1}: give the table a name.` });
      else if (seen.has(name.toLowerCase())) out.push({ field: `entrant-${index}`, text: `Two players have the table name “${name}”.` });
      else seen.add(name.toLowerCase());
      if (entrant.kind === "model" && !entrant.model_id) {
        out.push({ field: `entrant-${index}`, text: `Player ${index + 1}: choose a model, or make the player a bot.` });
      }
    });
    return out;
  }

  function problemFieldFor(text) {
    const lowered = String(text).toLowerCase();
    if (lowered.includes("territories") || lowered.includes("regions")) return "territories";
    if (lowered.includes("players")) return "players";
    if (lowered.includes("round")) return "rounds";
    return null;
  }

  function renderProblems() {
    const client = clientProblems();
    const byField = { name: [], players: [], territories: [], rounds: [] };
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
    playersProblem.textContent = byField.players.join(" ");
    territoriesProblem.textContent = byField.territories.join(" ");
    roundsProblem.textContent = byField.rounds.join(" ");
    renderEntrantProblems(client);
    clear(problemsBox);
    for (const text of unmatched) problemsBox.appendChild(el("p", { class: "t-problem", role: "status" }, text));
  }

  function renderCount() {
    const games = state.worlds * state.players;
    const estimate = state.estimate;
    clear(countLine);
    countLine.appendChild(el("strong", {}, `That makes ${games} ${games === 1 ? "game" : "games"}.`));
    if (state.checking) {
      countLine.append(" Working out how long this takes…");
    } else if (estimate && isObj(estimate) && typeof estimate.expected === "number" && estimate.expected > 0) {
      const parallel = Math.max(1, state.parallel);
      const total = (estimate.expected * games) / parallel;
      const low = typeof estimate.low === "number" ? (estimate.low * games) / parallel : null;
      const high = typeof estimate.high === "number" ? (estimate.high * games) / parallel : null;
      countLine.append(` ${capFirst(duration(total))} in total`);
      if (low !== null && high !== null) countLine.append(` (between ${duration(low)} and ${duration(high)})`);
      countLine.append(`, about ${duration(estimate.expected)} per game.`);
    } else if (state.checkingDone) {
      countLine.append(" The server has no time estimate for these settings.");
    }
  }

  function renderActions() {
    clear(actions);
    const problems = [...clientProblems(), ...state.problems.map(String)];
    const createButton = el("button", {
      type: "button", class: "btn primary",
      disabled: problems.length > 0 || state.creating,
      onclick: () => create(),
    }, state.creating ? "Starting…" : "Start tournament");
    actions.appendChild(createButton);
    actions.appendChild(el("button", {
      type: "button", class: "btn",
      onclick: () => { if (!destroyed) showList(container); },
    }, "Back to tournaments"));
  }

  function renderEntrantProblems(client) {
    const boxes = form.querySelectorAll("[data-entrant-problem]");
    for (const box of boxes) {
      const index = Number(box.dataset.entrantProblem);
      box.textContent = client.find((p) => p.field === `entrant-${index}`)?.text || "";
    }
  }

  function renderEntrants() {
    clear(entrantsBox);
    state.entrants.forEach((entrant, index) => {
      entrantsBox.appendChild(renderEntrantCard(entrant, index));
    });
  }

  function renderEntrantCard(entrant, index) {
    const card = el("div", { class: "t-entrant" });
    card.appendChild(el("div", { class: "t-entrant-head" }, `Player ${index + 1}`));

    const nameInput2 = el("input", {
      type: "text", maxlength: 100, value: entrant.name,
      oninput: (event) => { entrant.name = event.target.value; renderProblems(); renderActions(); },
    });
    card.appendChild(field({ label: "Table name", input: nameInput2 }));

    const kindSelect = el("select", {
      onchange: (event) => {
        entrant.kind = event.target.value === "model" ? "model" : "bot";
        renderEntrants();
        renderProblems();
        renderActions();
        checkSoon();
      },
    },
      el("option", { value: "bot" }, "Bot"),
      el("option", { value: "model" }, "AI model"),
    );
    kindSelect.value = entrant.kind;
    card.appendChild(field({ label: "What plays here", input: kindSelect }));

    if (entrant.kind === "model") {
      const options = state.models.filter((m) => m && !m.cloud);
      const modelSelect = el("select", {
        onchange: (event) => { entrant.model_id = event.target.value; renderProblems(); renderActions(); checkSoon(); },
      });
      if (!options.length) {
        modelSelect.appendChild(el("option", { value: "" }, state.modelsNote || "No models in the book"));
        modelSelect.disabled = true;
      } else {
        modelSelect.appendChild(el("option", { value: "" }, "Choose a model"));
        for (const model of options) {
          modelSelect.appendChild(el("option", { value: model.id }, model.name || model.id));
        }
      }
      modelSelect.value = options.some((m) => m.id === entrant.model_id) ? entrant.model_id : "";
      card.appendChild(field({ label: "Model", input: modelSelect }));

      const effortSelect = el("select", {
        onchange: (event) => { entrant.effort = event.target.value; checkSoon(); },
      }, ...EFFORTS.map((level) => el("option", { value: level }, capFirst(level))));
      effortSelect.prepend(el("option", { value: "" }, "As the model is set"));
      effortSelect.value = EFFORTS.includes(entrant.effort) ? entrant.effort : "";
      card.appendChild(field({ label: "Thinking level", help: "How much the AI thinks before each move.", input: effortSelect }));
    } else {
      const botSelect = el("select", {
        onchange: (event) => { entrant.bot = event.target.value; renderActions(); },
      }, ...BOTS.map(([name, label]) => el("option", { value: name }, capFirst(name))));
      botSelect.value = BOTS.some(([name]) => name === entrant.bot) ? entrant.bot : "greedy";
      card.appendChild(field({ label: "Bot", help: "A simple program that plays without thinking.", input: botSelect }));
    }

    card.appendChild(el("p", { class: "t-problem", role: "status", "data-entrant-problem": String(index) }));
    return card;
  }

  function checkSoon() {
    if (checkTimer !== null) clearTimeout(checkTimer);
    checkTimer = setTimeout(() => { checkTimer = null; refreshChecks(); }, 250);
  }

  async function refreshChecks() {
    if (destroyed) return;
    state.checking = true;
    renderCount();
    try {
      const data = await api.checkSettings({ preset: "standard", changes: changes() }, seatsPayload());
      if (destroyed) return;
      state.problems = Array.isArray(data.problems) ? data.problems : [];
      state.estimate = isObj(data.estimate) ? data.estimate : null;
    } catch (error) {
      if (destroyed) return;
      state.problems = [error.message];
      state.estimate = null;
    }
    state.checking = false;
    state.checkingDone = true;
    renderProblems();
    renderCount();
    renderActions();
  }

  async function create() {
    if (state.creating || destroyed) return;
    const problems = [...clientProblems(), ...state.problems.map(String)];
    if (problems.length) {
      toast(problems[0], "error");
      return;
    }
    state.creating = true;
    renderActions();
    try {
      const body = {
        name: String(state.name).trim(),
        settings: changes(),
        entrants: state.entrants.map((entrant) => {
          const item = { name: String(entrant.name).trim() };
          if (entrant.kind === "model") {
            item.model_id = entrant.model_id;
            if (entrant.effort) item.effort = entrant.effort;
          } else {
            item.bot = entrant.bot;
          }
          return item;
        }),
        worlds: state.worlds,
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
      renderActions();
    }
  }

  function render() {
    clear(form);
    form.appendChild(nameField);
    form.appendChild(playersField);
    form.appendChild(playersNote);
    form.appendChild(playersProblem);
    renderEntrants();
    form.appendChild(entrantsBox);
    const worldRow = el("div", { class: "grid grid--2" }, territoriesField, roundsField);
    form.appendChild(worldRow);
    form.appendChild(territoriesProblem);
    form.appendChild(roundsProblem);
    const countRow = el("div", { class: "grid grid--2" }, worldsField, parallelField);
    form.appendChild(countRow);
    form.appendChild(countLine);
    form.appendChild(problemsBox);
    form.appendChild(actions);
    renderProblems();
    renderCount();
    renderActions();
  }

  render();
  refreshChecks();
  api.models().then((data) => {
    if (destroyed) return;
    state.models = Array.isArray(data.models) ? data.models : [];
    state.modelsNote = "No models in the book";
    const hasLocal = state.models.some((m) => m && !m.cloud);
    if (!hasLocal) state.modelsNote = "No local models in the book — add one on the models page, or use bots";
    // re-render the entrant cards so a model select gets its options
    renderEntrants();
    renderProblems();
    renderActions();
  }).catch(() => {
    if (destroyed) return;
    state.models = [];
    state.modelsNote = "The model book could not be read — bots still work";
    renderEntrants();
  });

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
  const enough = differences.some((d) => isObj(d) && d.insufficient === false);
  if (!enough) return "Too few games to be sure.";
  const topWins = rows[0][1].wins || 0;
  const level = rows.filter(([, stats]) => (stats.wins || 0) === topWins);
  const namesOf = (list) => list.length === 1 ? list[0][0]
    : `${list.slice(0, -1).map(([name]) => name).join(", ")} and ${list[list.length - 1][0]}`;
  if (level.length > 1) return `${namesOf(level)} are level with ${topWins} ${topWins === 1 ? "win" : "wins"} each.`;
  const [first, second] = [rows[0][0], rows[1]?.[0]];
  const sure = !second || differences.some((d) => isObj(d) && d.winner === first && [d.a, d.b].includes(second));
  const verb = done >= (summary.total || Infinity) ? "won" : "leads with";
  return `${first} ${verb} ${topWins} of ${done} ${done === 1 ? "game" : "games"}.`
    + (sure ? "" : ` That may still be luck: the lead over ${second} is too small to be sure.`);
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
  const labelWidth = 150;
  const barMax = 420;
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
    chart.appendChild(svg("text", { x: 0, y: y + 15, class: "t-chart-label" }, truncate(name, 22)));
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
  const sentence = el("p", { class: "t-sentence", role: "status", "aria-live": "polite" });
  const progressBox = el("div", { class: "t-progress" });
  const failedBox = el("div");
  const controls = el("div", { class: "row t-controls" });
  const liveBox = el("section", { class: "t-live", "aria-label": "Games running now" });
  const rankBox = el("section", { class: "t-rank-section", "aria-label": "Ranking" });
  const chartBox = el("section", { class: "t-chart-section", "aria-label": "Wins per player" });
  const h2hBox = el("section", { class: "t-h2h-section", "aria-label": "Who is surely better?" });
  root.appendChild(head);
  root.appendChild(sentence);
  root.appendChild(progressBox);
  root.appendChild(failedBox);
  root.appendChild(controls);
  root.appendChild(liveBox);
  root.appendChild(rankBox);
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

  function renderControls(data) {
    clear(controls);
    if (data.state === "running") {
      controls.appendChild(el("button", {
        type: "button", class: "btn danger",
        onclick: async () => {
          try {
            await api.stopSeries(id);
            toast("Tournament stopped.", "good");
            await refresh(true);
          } catch (error) {
            toast(error.message, "error");
          }
        },
      }, "Stop"));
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
    renderProgress(data);
    renderControls(data);
    renderLive(data);
    renderRanking(rankBox, data.summary);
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
  if (parts.length >= 2 && typeof parts[1] === "string" && parts[1]) {
    return showOne(container, parts[1]);
  }
  return showList(container);
}