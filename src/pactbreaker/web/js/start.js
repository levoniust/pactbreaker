// js/start.js — the start screens: the menu (#/), a new game (#/new), the AI model book
// (#/models), saved games (#/saves) and joining a friend (#/join, #/join/CODE).
//
// Every string a person reads comes from the server or from the fixed word lists below.

import { admin, api, call, tokens } from "./api.js";
import { clear, confirmDialog, dialog, duration, el, field, loadCss, store, toast } from "./ui.js";

// --- fixed word lists -------------------------------------------------------
// The server keeps the real rules; these mirror only what the screens must offer
// before a round trip (the model book, the bot names, the thinking levels).

const NAME_KEY = "pactbreaker.name";
const TESTS_KEY = "pactbreaker.model-tests"; // {modelId: {verdict, why, seconds, legal, efforts, at}}
const SECONDS_KEY = "pactbreaker.model-seconds"; // {modelId: seconds} — what the time estimate uses
const ADMIN_KEY = "pactbreaker.admin"; // the same key api.js keeps the admin token under
const TEST_FRESH_MS = 3600 * 1000; // a test older than an hour is run again
const QUICK_TEST_MS = 25 * 1000; // Play now waits at most this long per model
const DEFAULT_LLM_SECONDS = 10; // a guess for a model that was never tested; a test replaces it

const EFFORT_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const BOT_NAMES = ["greedy", "opportunist", "defender", "random", "pacifist", "faker", "traitor"];
// names at the table: they must never tell which model or bot sits there
const TABLE_NAMES = ["Ada", "Ben", "Cleo", "Dan", "Eve", "Finn", "Gus", "Hana"];
const MAP_SIZES = [
  { lands: 12, label: "Small" },
  { lands: 24, label: "Medium" },
  { lands: 48, label: "Large" },
];
const PRESET_LABELS = {
  quick: "Quick", standard: "Standard", campaign: "Campaign",
  pure_strategy: "Pure strategy", snake_pit: "Snake pit", duel: "Duel",
};
const GROUP_LABELS = {
  Players: "Players", World: "The world", Armies: "Armies", Combat: "Fighting",
  Politics: "Talk and pacts", "Black Death": "The Black Death", Ending: "How the game ends",
};
const WIN_LABELS = {
  last_standing: "Last one standing — play until one player holds every land.",
  domination: "Domination — end a round holding enough of the map.",
  round_limit: "Round limit — after a fixed number of rounds the highest score wins.",
};
const KIND_LABELS = {
  me: "Person — me",
  friend: "Person — a friend, who comes with the room code",
  llm: "AI — a model from the book",
  bot: "Simple bot",
};

// --- small helpers ----------------------------------------------------------

function shortDur(seconds) {
  return String(duration(seconds)).replace(/^about /, "");
}

function capFirst(text) {
  const str = String(text);
  return str.charAt(0).toUpperCase() + str.slice(1);
}

function lastTest(modelId) {
  const all = store.get(TESTS_KEY, {});
  const entry = all && typeof all === "object" ? all[modelId] : null;
  return entry && typeof entry === "object" ? entry : null;
}

function saveTest(modelId, result) {
  const all = store.get(TESTS_KEY, {});
  all[modelId] = { ...result, at: Date.now() };
  store.set(TESTS_KEY, all);
  const seconds = store.get(SECONDS_KEY, {});
  if (typeof result.seconds === "number" && Number.isFinite(result.seconds)) {
    seconds[modelId] = result.seconds;
    store.set(SECONDS_KEY, seconds);
  }
}

function modelSeconds(modelId) {
  const seconds = store.get(SECONDS_KEY, {});
  const value = seconds && typeof seconds === "object" ? seconds[modelId] : null;
  return typeof value === "number" && Number.isFinite(value) ? value : DEFAULT_LLM_SECONDS;
}

function freshTest(modelId) {
  const entry = lastTest(modelId);
  if (entry && typeof entry.at === "number" && Date.now() - entry.at < TEST_FRESH_MS) return entry;
  return null;
}

async function quickTest(model) {
  const cached = freshTest(model.id);
  if (cached) return cached;
  try {
    const token = store.get(ADMIN_KEY, null); // api.js keeps the admin token under this key
    const result = await call("POST", `/api/models/${encodeURIComponent(model.id)}/test`, undefined, token, QUICK_TEST_MS);
    saveTest(model.id, result);
    return result;
  } catch {
    return null; // no answer in time: the seat falls back to a simple bot
  }
}

function botName(bot) {
  return capFirst(String(bot || "random"));
}

function tableName(seats) {
  const taken = new Set(seats.map((seat) => String(seat.name || "").trim().toLowerCase()));
  return TABLE_NAMES.find((name) => !taken.has(name.toLowerCase())) || `Player ${seats.length + 1}`;
}

function modelName(models, modelId) {
  const found = models.find((m) => m.id === modelId);
  return found ? found.name : "AI";
}

async function copyText(text) {
  const value = String(text);
  try {
    await navigator.clipboard.writeText(value);
    toast("Copied.", "good");
    return;
  } catch {
    // no clipboard permission: select a hidden field and copy the old way
  }
  try {
    const holder = el("textarea", { value, class: "visually-hidden" });
    document.body.appendChild(holder);
    holder.select();
    document.execCommand("copy");
    holder.remove();
    toast("Copied.", "good");
  } catch {
    toast("Could not copy — select the text and copy it yourself.", "error");
  }
}

async function goOn(id) {
  try {
    if (!tokens.forGame(id)) {
      const opened = await api.openGame(id);
      tokens.save(id, {
        seat: 0,
        token: opened.seat_tokens && opened.seat_tokens["0"] ? opened.seat_tokens["0"] : null,
        host: opened.host_token,
      });
    }
    location.hash = `#/game/${id}`;
  } catch (error) {
    if (error.status === 409) {
      toast("This game is open in another window and this window holds no token for it. "
        + "Open it from the window that holds the token, or wait for it to be saved.", "error");
    } else {
      toast(error.message, "error");
    }
  }
}

function adminSentence() {
  return "Play now, new games, the model book and saved games need the admin link. "
    + "Ask the person who runs this server for the link that starts with #admin=.";
}

function needsAdmin(root) {
  if (admin.has()) return false;
  clear(root);
  root.appendChild(el("main", { class: "panel stack" },
    el("h1", { tabindex: -1 }, "This screen needs the admin link"),
    el("p", {}, adminSentence()),
    el("div", { class: "row" }, el("a", { class: "btn", href: "#/" }, "Back to the start menu")),
  ));
  root.querySelector("h1")?.focus?.();
  return true;
}

// --- the menu (#/) ----------------------------------------------------------

function menuScreen(container) {
  loadCss("start.css");
  const isAdmin = admin.has();
  const root = el("main", { class: "s-menu stack stack--loose" });

  root.appendChild(el("header", { class: "s-hero" },
    el("h1", { class: "s-title", tabindex: -1 }, "Pactbreaker"),
    el("p", { class: "s-tagline" }, "A turn-based game of conquest: talk, make pacts, break them — with friends and AIs around the table."),
  ));

  const choices = el("div", { class: "s-choices", role: "group", "aria-label": "What do you want to do?" });
  if (isAdmin) {
    const playButton = el("button", { type: "button", class: "s-choice primary", onclick: () => playNow(playButton) }, "Play now");
    choices.appendChild(playButton);
    choices.appendChild(el("a", { class: "s-choice", href: "#/new" }, "New game"));
  }
  choices.appendChild(el("a", { class: "s-choice", href: "#/join" }, "Join a friend"));
  root.appendChild(choices);

  const links = el("nav", { class: "s-links", "aria-label": "More" });
  const link = (href, label) => el("a", { class: "s-link", href }, label);
  if (isAdmin) {
    links.appendChild(link("#/models", "AI models"));
    links.appendChild(link("#/saves", "Saved games"));
  }
  links.appendChild(link("#/scores", "Scores"));
  links.appendChild(link("#/rules", "Rules"));
  links.appendChild(el("button", { type: "button", class: "s-link", onclick: () => lookDialog() }, "Look"));
  root.appendChild(links);

  if (!isAdmin) root.appendChild(el("p", { class: "s-note" }, adminSentence()));

  const continueBox = el("section", { class: "panel stack s-continue", hidden: true, "aria-label": "Continue" });
  root.appendChild(continueBox);
  if (isAdmin) fillContinue(continueBox);

  container.appendChild(root);
  root.querySelector("h1")?.focus?.();
  return { destroy() {} };
}

async function fillContinue(box) {
  let games = [];
  try {
    games = (await api.games()).games || [];
  } catch {
    return; // the server did not answer: the menu stays without a Continue
  }
  // newest first: the store lists games in creation order, so reverse it
  const unfinished = games
    .filter((g) => g.open && g.status && g.status.state !== "over")
    .reverse();
  if (!unfinished.length) return;
  clear(box);
  box.hidden = false;
  box.appendChild(el("h2", {}, "Continue"));
  for (const game of unfinished) {
    const state = game.status && game.status.state ? String(game.status.state) : "open";
    box.appendChild(el("div", { class: "row s-continue-row" },
      el("span", { class: "mono" }, `Game ${String(game.id).slice(0, 8)}`),
      el("span", { class: "chip" }, state),
      el("button", { type: "button", class: "btn small", onclick: () => goOn(game.id) }, "Go on"),
    ));
  }
}

async function playNow(button) {
  button.disabled = true;
  const oldLabel = button.textContent;
  button.textContent = "Setting up…";
  const restore = () => {
    button.disabled = false;
    button.textContent = oldLabel;
  };
  try {
    let name = String(store.get(NAME_KEY, "") || "").trim();
    if (!name) {
      const input = el("input", { type: "text", maxlength: 40, value: "", "aria-label": "Your name" });
      const answer = await dialog({
        title: "Your name",
        body: field({ label: "Your name", help: "The table will know you by it. Remembered on this device.", input }),
        buttons: [
          { label: "Cancel", value: null },
          { label: "Remember and play", value: input, primary: true },
        ],
      });
      name = answer && answer.value ? String(answer.value).trim() : "";
      if (!name) {
        restore();
        return;
      }
      store.set(NAME_KEY, name);
    }

    // opponents: models from the book that answer, else simple bots
    const book = await api.models().catch(() => ({ models: [] }));
    const candidates = ((book && book.models) || []).slice(0, 3);
    const results = await Promise.all(candidates.map((m) => quickTest(m)));
    const opponents = [];
    candidates.forEach((model, i) => {
      const result = results[i];
      if (result && (result.verdict === "ready" || result.verdict === "slow")) {
        opponents.push({ kind: "llm", name: tableName([{ name }, ...opponents]), model_id: model.id });
      }
    });
    while (opponents.length < 3) {
      const bot = BOT_NAMES[(opponents.length + 1) % BOT_NAMES.length];
      opponents.push({ kind: "bot", bot, name: tableName([{ name }, ...opponents]) });
    }

    const seats = [{ kind: "person", name }, ...opponents];
    const created = await api.createGame({ settings: {}, seats });
    tokens.save(created.id, { seat: 0, token: created.seat_tokens["0"], host: created.host_token });
    location.hash = `#/game/${created.id}`;
  } catch (error) {
    toast(error.message, "error");
    restore();
  }
}

function lookDialog() {
  (async () => {
    let themesMod = null;
    try {
      const probe = await fetch("/js/themes.js");
      if (probe.ok) themesMod = await import("./themes.js");
    } catch {
      themesMod = null; // the looks are somebody else's part; the menu works without them
    }
    const body = el("div", { class: "stack" });
    if (!themesMod || !themesMod.THEMES) {
      body.appendChild(el("p", {}, "The looks are not ready on this server yet. The game stays playable with its plain lines."));
    } else {
      const current = typeof themesMod.current === "function" ? themesMod.current() : null;
      for (const [id, theme] of Object.entries(themesMod.THEMES)) {
        const title = (theme && theme.title) || id;
        body.appendChild(el("button", {
          type: "button",
          class: `s-look${current === id ? " s-look--on" : ""}`,
          onclick: () => {
            try {
              themesMod.applyTheme(id);
              toast(`Look: ${title}`, "good");
            } catch {
              toast("The look could not be applied.", "error");
            }
          },
        },
          el("span", {}, String(title)),
          lineArt(id),
        ));
      }
    }
    dialog({ title: "Look", body, buttons: [{ label: "Close", value: true, primary: true }] });
  })();
}

function lineArt(id) {
  // a small picture made of lines, one per look
  const art = el("span", { class: "s-look-art", "aria-hidden": "true" });
  const frame = [
    el("line", { x1: 2, y1: 2, x2: 62, y2: 2 }),
    el("line", { x1: 62, y1: 2, x2: 62, y2: 30 }),
    el("line", { x1: 62, y1: 30, x2: 2, y2: 30 }),
    el("line", { x1: 2, y1: 30, x2: 2, y2: 2 }),
  ];
  const inside = {
    grid: [el("line", { x1: 22, y1: 2, x2: 22, y2: 30 }), el("line", { x1: 42, y1: 2, x2: 42, y2: 30 }),
      el("line", { x1: 2, y1: 16, x2: 62, y2: 16 })],
    space: [el("circle", { cx: 20, cy: 14, r: 5 }), el("circle", { cx: 44, cy: 22, r: 3 })],
    medieval: [el("line", { x1: 2, y1: 30, x2: 32, y2: 6 }), el("line", { x1: 32, y1: 6, x2: 62, y2: 30 })],
    plain: [el("line", { x1: 12, y1: 16, x2: 52, y2: 16 })],
    light: [el("circle", { cx: 32, cy: 16, r: 7 }),
      el("line", { x1: 32, y1: 4, x2: 32, y2: 8 }), el("line", { x1: 32, y1: 24, x2: 32, y2: 28 })],
  };
  const lines = frame.concat(inside[id] || inside.plain);
  for (const line of lines) art.appendChild(svgLike(line));
  return art;
}

function svgLike(spec) {
  // copy the element made above into an svg namespace parent
  const tag = spec.tagName.toLowerCase();
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(spec.attributes)) {
    if (key !== "class") node.setAttribute(key, value);
  }
  return node;
}

// --- a new game (#/new) ------------------------------------------------------

function newGameScreen(container) {
  loadCss("start.css");
  if (needsAdmin(container)) return { destroy() {} };

  const timers = new Map();
  const soon = (key, fn) => {
    const old = timers.get(key);
    if (old) clearTimeout(old);
    timers.set(key, setTimeout(() => {
      timers.delete(key);
      fn();
    }, 350));
  };

  const state = {
    specs: [],
    presets: {},
    preset: "standard",
    changes: {},
    seats: [
      { kind: "me", name: String(store.get(NAME_KEY, "") || "") },
      { kind: "bot", bot: "greedy", name: "Ben" },
      { kind: "bot", bot: "opportunist", name: "Cleo" },
      { kind: "bot", bot: "defender", name: "Dan" },
    ],
    models: [],
    thinking: "xhigh",
    world: null,
    code: null,
    worldError: "",
    problems: [],
    estimate: null,
    checking: true,
    creating: false,
    mapProbe: null,
  };

  const root = el("main", { class: "s-new stack stack--loose" });
  const topBox = el("section", { class: "panel stack", "aria-label": "The basics" });
  const seatsBox = el("section", { class: "panel stack", "aria-label": "The seats" });
  const winBox = el("section", { class: "panel stack", "aria-label": "How to win" });
  const worldBox = el("section", { class: "panel stack", "aria-label": "The world" });
  const moreBox = el("details", { class: "panel s-more" });
  const moreSummary = el("summary", {}, "More settings");
  const moreBody = el("div", { class: "stack" });
  moreBox.appendChild(moreSummary);
  moreBox.appendChild(moreBody);
  const estimateBox = el("p", { class: "s-estimate", role: "status", "aria-live": "polite" }, "Working out how long this game takes…");
  const startBox = el("div", { class: "s-startbox stack stack--tight" });

  root.appendChild(topBox);
  root.appendChild(seatsBox);
  root.appendChild(winBox);
  root.appendChild(worldBox);
  root.appendChild(moreBox);
  root.appendChild(estimateBox);
  root.appendChild(startBox);
  container.appendChild(root);

  const problemSpans = {}; // setting name -> the span that shows its problems
  let worldGen = 0;

  function specOf(name) {
    return state.specs.find((s) => s.name === name) || null;
  }

  function effective(name) {
    const spec = specOf(name);
    if (!spec) return undefined;
    if (state.changes[name] !== undefined) return state.changes[name];
    const preset = state.presets[state.preset];
    if (preset && preset[name] !== undefined) return preset[name];
    return spec.default;
  }

  function effectiveSettings() {
    const out = {};
    for (const spec of state.specs) out[spec.name] = effective(spec.name);
    return out;
  }

  function setValue(name, value) {
    state.changes[name] = value;
    renderTop();
    renderWin();
    renderSeats();
    updateBadges();
    soon("checks", refreshChecks);
    soon("world", () => refreshWorld());
  }

  function sameValue(a, b) {
    if (typeof a === "number" && typeof b === "number") return Math.abs(a - b) < 1e-9;
    return a === b;
  }

  // -- the top three ---------------------------------------------------------

  function renderTop() {
    clear(topBox);
    topBox.appendChild(el("h2", {}, "The basics"));
    const grid = el("div", { class: "s-top grid grid--3" });

    // map size, with the number of lands
    const sizeRow = el("div", { class: "row s-size-row", role: "group", "aria-label": "Map size" });
    const lands = effective("territories");
    for (const size of MAP_SIZES) {
      sizeRow.appendChild(el("button", {
        type: "button",
        class: `s-size${lands === size.lands ? " s-size--on" : ""}`,
        "aria-pressed": String(lands === size.lands),
        onclick: () => setValue("territories", size.lands),
      }, `${size.label} — ${size.lands} lands`));
    }
    grid.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "Map size"), sizeRow,
      problemSpan("territories"),
    ));

    // players
    const playersSelect = el("select", {
      "aria-label": "Number of players",
      onchange: (event) => syncPlayers(Number(event.target.value)),
    });
    for (let n = 2; n <= 6; n += 1) {
      playersSelect.appendChild(el("option", { value: String(n) }, String(n)));
    }
    playersSelect.value = String(effective("players"));
    grid.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "Players"), playersSelect, problemSpan("players"),
    ));

    // AI thinking level: one control for all AI seats
    const effortSelect = el("select", {
      "aria-label": "AI thinking level",
      onchange: (event) => {
        state.thinking = event.target.value;
        for (const seat of state.seats) if (seat.kind === "llm") seat.effort = state.thinking;
        renderSeats();
      },
    });
    for (const level of EFFORT_LEVELS) effortSelect.appendChild(el("option", { value: level }, level));
    effortSelect.value = commonEffort();
    grid.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "AI thinking level"), effortSelect,
      el("p", { class: "s-help" }, "How hard every AI thinks. A seat card can change one AI on its own."),
    ));

    topBox.appendChild(grid);
  }

  function problemSpan(name) {
    // the same setting can show its problem in more than one place (top, win, more settings)
    const span = el("p", { class: "s-problem", hidden: true });
    if (!problemSpans[name]) problemSpans[name] = [];
    problemSpans[name].push(span);
    return span;
  }

  function commonEffort() {
    const llmSeats = state.seats.filter((s) => s.kind === "llm");
    if (!llmSeats.length) return state.thinking;
    const first = llmSeats[0].effort || state.thinking;
    return llmSeats.every((s) => (s.effort || state.thinking) === first) ? first : state.thinking;
  }

  function syncPlayers(count) {
    const n = Math.max(2, Math.min(6, Math.round(count) || 2));
    state.changes.players = n;
    while (state.seats.length < n) {
      const bot = BOT_NAMES[(state.seats.length + 1) % BOT_NAMES.length];
      state.seats.push({ kind: "bot", bot, name: tableName(state.seats) });
    }
    while (state.seats.length > n) state.seats.pop();
    renderTop();
    renderSeats();
    updateBadges();
    soon("checks", refreshChecks);
    soon("world", () => refreshWorld());
  }

  // -- the seats --------------------------------------------------------------

  function seatTitle(seat) {
    return String(seat.name || "").trim() || `Seat ${state.seats.indexOf(seat) + 1}`;
  }

  function renderSeats() {
    clear(seatsBox);
    seatsBox.appendChild(el("h2", {}, "The seats"));
    const grid = el("div", { class: "s-seats grid" });
    state.seats.forEach((seat, i) => grid.appendChild(seatCard(seat, i)));
    seatsBox.appendChild(grid);
    seatsBox.appendChild(el("div", { class: "row" },
      el("button", {
        type: "button",
        onclick: () => {
          if (state.seats.length >= 6) return;
          const bot = BOT_NAMES[(state.seats.length + 1) % BOT_NAMES.length];
          state.seats.push({ kind: "bot", bot, name: tableName(state.seats) });
          syncPlayers(state.seats.length);
        },
        disabled: state.seats.length >= 6,
      }, "Add a seat"),
      el("span", { class: "s-help" }, "Two to six seats. The same AI may sit more than once."),
    ));
  }

  function seatCard(seat, index) {
    const card = el("div", { class: "s-seat-card stack stack--tight", "aria-label": `Seat ${index + 1}` });
    card.appendChild(el("h3", { class: `seat-${index}` }, `Seat ${index + 1}`));

    const kindSelect = el("select", {
      "aria-label": `Seat ${index + 1}: who sits here`,
      onchange: (event) => changeKind(seat, event.target.value),
    });
    for (const [value, label] of Object.entries(KIND_LABELS)) {
      kindSelect.appendChild(el("option", { value }, label));
    }
    kindSelect.value = seat.kind === "person" && seat.open ? "friend" : seat.kind;
    card.appendChild(kindSelect);

    if (seat.kind === "person" || seat.kind === "me") {
      const friend = Boolean(seat.open);
      const nameInput = el("input", {
        type: "text",
        maxlength: 100,
        value: seat.name || "",
        placeholder: friend ? "Your friend chooses this later" : "Your name",
        "aria-label": `Seat ${index + 1}: name`,
        oninput: (event) => {
          seat.name = event.target.value;
          renderStart();
        },
      });
      card.appendChild(nameInput);
      if (friend) {
        card.appendChild(el("p", { class: "s-help" }, "This seat stays free until your friend opens the game with the room code."));
      }
    } else if (seat.kind === "llm") {
      const modelSelect = el("select", {
        "aria-label": `Seat ${index + 1}: which model`,
        onchange: (event) => {
          seat.model_id = event.target.value;
          renderStart();
          soon("checks", refreshChecks);
        },
      });
      if (!state.models.length) {
        modelSelect.appendChild(el("option", { value: "" }, "No models in the book — add one under AI models"));
      }
      for (const model of state.models) {
        modelSelect.appendChild(el("option", { value: model.id }, `${model.name} (${model.cloud ? "cloud" : "local"})`));
      }
      modelSelect.value = seat.model_id && state.models.some((m) => m.id === seat.model_id) ? seat.model_id : "";
      card.appendChild(modelSelect);

      const personality = el("input", {
        type: "text",
        maxlength: 100,
        value: seat.personality || "",
        placeholder: "Random",
        "aria-label": `Seat ${index + 1}: personality`,
        oninput: (event) => {
          seat.personality = event.target.value;
        },
      });
      card.appendChild(personality);
      card.appendChild(el("p", { class: "s-help" }, "A personality is optional — leave it empty for a random one."));

      const effortSelect = el("select", {
        "aria-label": `Seat ${index + 1}: thinking level`,
        onchange: (event) => {
          seat.effort = event.target.value;
          renderTop();
        },
      });
      for (const level of EFFORT_LEVELS) effortSelect.appendChild(el("option", { value: level }, level));
      effortSelect.value = seat.effort || state.thinking;
      card.appendChild(effortSelect);
    } else {
      const botSelect = el("select", {
        "aria-label": `Seat ${index + 1}: which bot`,
        onchange: (event) => {
          seat.bot = event.target.value;
          seat.name = botName(seat.bot);
          renderSeats();
        },
      });
      for (const bot of BOT_NAMES) botSelect.appendChild(el("option", { value: bot }, botName(bot)));
      botSelect.value = seat.bot || "greedy";
      card.appendChild(botSelect);
    }

    card.appendChild(el("button", {
      type: "button",
      class: "quiet small",
      onclick: () => {
        if (state.seats.length <= 2) return;
        state.seats.splice(index, 1);
        syncPlayers(state.seats.length);
      },
      disabled: state.seats.length <= 2,
    }, "Remove this seat"));
    return card;
  }

  function changeKind(seat, kind) {
    if (kind === "me" || kind === "friend") {
      const open = kind === "friend";
      seat.kind = "person";
      seat.open = open;
      if (!seat.name) seat.name = open ? "" : String(store.get(NAME_KEY, "") || "");
    } else if (kind === "llm") {
      seat.kind = "llm";
      delete seat.open;
      seat.model_id = seat.model_id || (state.models.length ? state.models[0].id : "");
      seat.effort = seat.effort || state.thinking;
      seat.name = modelName(state.models, seat.model_id);
    } else {
      seat.kind = "bot";
      delete seat.open;
      seat.bot = seat.bot || "greedy";
      seat.name = botName(seat.bot);
    }
    renderSeats();
    renderStart();
    soon("checks", refreshChecks);
  }

  // -- the way to win ----------------------------------------------------------

  function renderWin() {
    clear(winBox);
    winBox.appendChild(el("h2", {}, "The way to win"));
    const modeSelect = el("select", {
      "aria-label": "The way to win",
      onchange: (event) => setValue("win_mode", event.target.value),
    });
    for (const [value, label] of Object.entries(WIN_LABELS)) {
      modeSelect.appendChild(el("option", { value }, label));
    }
    modeSelect.value = effective("win_mode");
    winBox.appendChild(modeSelect);
    winBox.appendChild(problemSpan("win_mode"));

    const mode = effective("win_mode");
    if (mode === "domination") {
      const share = specOf("domination_share");
      const input = el("input", {
        type: "number",
        min: share ? share.minimum : 1,
        max: share ? share.maximum : 100,
        value: String(effective("domination_share")),
        "aria-label": "Share of the map to hold",
        onchange: (event) => setValue("domination_share", Number(event.target.value)),
      });
      winBox.appendChild(field({ label: "Hold this share of the lands at the end of a round", help: share ? share.help : null, input }));
      winBox.appendChild(problemSpan("domination_share"));
    }
    if (mode === "round_limit") {
      const limit = specOf("round_limit");
      const input = el("input", {
        type: "number",
        min: limit ? limit.minimum : 1,
        max: limit ? limit.maximum : 99,
        value: String(effective("round_limit")),
        "aria-label": "Number of rounds",
        onchange: (event) => setValue("round_limit", Number(event.target.value)),
      });
      winBox.appendChild(field({ label: "Rounds before the highest score wins", help: limit ? limit.help : null, input }));
      winBox.appendChild(problemSpan("round_limit"));
    }
    winBox.appendChild(el("p", { class: "s-help" }, WIN_LABELS[mode] || ""));
  }

  // -- the world preview --------------------------------------------------------

  function renderWorld() {
    clear(worldBox);
    worldBox.appendChild(el("h2", {}, "The world"));
    const drawBox = el("div", { class: "s-world-draw", "aria-label": "A preview of the world" });
    worldBox.appendChild(drawBox);

    const codeInput = el("input", {
      type: "text",
      class: "mono",
      value: state.code || "",
      "aria-label": "World code",
      placeholder: "Paste a world code",
      onchange: (event) => refreshWorld(String(event.target.value).trim() || undefined),
    });
    worldBox.appendChild(el("div", { class: "row s-world-code-row" },
      codeInput,
      el("button", { type: "button", onclick: () => refreshWorld(undefined) }, "Another world"),
      el("button", { type: "button", class: "quiet", onclick: () => copyText(state.code || "") }, "Copy the code"),
    ));
    worldBox.appendChild(el("p", { class: "s-help" },
      "The code is the world: the same code and the same settings always make the same world."));

    if (state.worldError) {
      drawBox.appendChild(el("p", { class: "s-problem" }, state.worldError));
      return;
    }
    if (!state.world) {
      drawBox.appendChild(el("p", { class: "s-help" }, "Drawing the world…"));
      return;
    }
    drawWorld(drawBox);
  }

  async function drawWorld(drawBox) {
    if (state.mapProbe === null) {
      try {
        const probe = await fetch("/js/map.js");
        state.mapProbe = probe.ok;
      } catch {
        state.mapProbe = false;
      }
    }
    if (!state.mapProbe) {
      drawBox.appendChild(el("p", { class: "s-help" },
        "The map drawing is not ready on this server yet. The world code below still works."));
      return;
    }
    try {
      const mod = await import("./map.js");
      if (typeof mod.createMap === "function") {
        clear(drawBox);
        mod.createMap(drawBox, state.world);
        return;
      }
    } catch {
      state.mapProbe = false;
    }
    drawBox.appendChild(el("p", { class: "s-help" },
      "The map drawing is not ready on this server yet. The world code below still works."));
  }

  async function refreshWorld(code) {
    const gen = ++worldGen;
    try {
      const data = await api.world(effectiveSettings(), code);
      if (gen !== worldGen) return;
      state.world = data.world;
      state.code = data.code;
      state.worldError = "";
    } catch (error) {
      if (gen !== worldGen) return;
      state.worldError = error.message;
    }
    renderWorld();
  }

  // -- more settings -------------------------------------------------------------

  function renderMore() {
    clear(moreBody);

    moreBody.appendChild(el("h3", {}, "Presets"));
    const presetRow = el("div", { class: "row" });
    for (const key of Object.keys(state.presets)) {
      presetRow.appendChild(el("button", {
        type: "button",
        class: `s-preset${state.preset === key ? " s-preset--on" : ""}`,
        "aria-pressed": String(state.preset === key),
        onclick: () => {
          state.preset = key;
          state.changes = {};
          renderAll();
        },
      }, PRESET_LABELS[key] || key));
    }
    moreBody.appendChild(presetRow);
    moreBody.appendChild(el("div", { class: "row" },
      el("button", {
        type: "button",
        class: "quiet",
        onclick: () => {
          state.preset = "standard";
          state.changes = {};
          renderAll();
        },
      }, "Back to normal — every setting"),
    ));

    const order = [];
    const byGroup = {};
    for (const spec of state.specs) {
      if (!byGroup[spec.group]) {
        byGroup[spec.group] = [];
        order.push(spec.group);
      }
      byGroup[spec.group].push(spec);
    }
    for (const group of order) {
      moreBody.appendChild(el("h3", {}, GROUP_LABELS[group] || group));
      for (const spec of byGroup[group]) moreBody.appendChild(settingRow(spec));
    }
    updateBadges();
  }

  function settingRow(spec) {
    const value = effective(spec.name);
    const row = el("div", { class: "s-setting", dataset: { setting: spec.name } });
    const control = controlFor(spec, value);
    row.appendChild(el("label", {}, spec.label || spec.name));
    row.appendChild(control);
    if (spec.help) row.appendChild(el("p", { class: "s-help" }, String(spec.help)));
    const badge = el("span", { class: "s-changed-badge", hidden: true }, "changed");
    row.appendChild(el("div", { class: "row s-setting-actions" },
      badge,
      el("button", {
        type: "button",
        class: "quiet small",
        onclick: () => setValue(spec.name, spec.default),
      }, "Back to normal"),
    ));
    row.appendChild(problemSpan(spec.name));
    badgeHolders.set(spec.name, badge);
    return row;
  }

  const badgeHolders = new Map();

  function controlFor(spec, value) {
    if (spec.kind === "bool") {
      return el("input", {
        type: "checkbox",
        checked: Boolean(value),
        "aria-label": spec.label || spec.name,
        onchange: (event) => setValue(spec.name, event.target.checked),
      });
    }
    if (spec.kind === "choice") {
      const select = el("select", {
        "aria-label": spec.label || spec.name,
        onchange: (event) => setValue(spec.name, event.target.value),
      });
      for (const choice of spec.choices || []) select.appendChild(el("option", { value: choice }, choice));
      select.value = String(value);
      return select;
    }
    const input = el("input", {
      type: "number",
      min: spec.minimum,
      max: spec.maximum,
      step: spec.kind === "float" ? "any" : 1,
      value: String(value),
      "aria-label": spec.label || spec.name,
      onchange: (event) => setValue(spec.name, Number(event.target.value)),
    });
    return input;
  }

  function updateBadges() {
    for (const spec of state.specs) {
      const badge = badgeHolders.get(spec.name);
      if (!badge) continue;
      const changed = !sameValue(effective(spec.name), spec.default);
      badge.hidden = !changed;
    }
  }

  // -- estimate, problems, start ----------------------------------------------------

  function seatPayload() {
    return state.seats.map((seat) => {
      const item = { name: seatTitle(seat), kind: seat.kind === "me" || seat.kind === "friend" ? "person" : seat.kind };
      if (seat.kind === "llm") item.seconds = modelSeconds(seat.model_id);
      return item;
    });
  }

  async function refreshChecks() {
    state.checking = true;
    try {
      const data = await api.checkSettings({ preset: state.preset, changes: state.changes }, seatPayload());
      state.problems = Array.isArray(data.problems) ? data.problems : [];
      state.estimate = data.estimate || null;
    } catch (error) {
      state.problems = [error.message];
      state.estimate = null;
    }
    state.checking = false;
    renderProblems();
    renderEstimate();
    renderStart();
  }

  function problemMatches(name, problem) {
    const pattern = new RegExp(`(^|[^a-z_])${name}([^a-z_]|$)`);
    return pattern.test(problem);
  }

  function renderProblems() {
    const unmatched = [];
    for (const name of Object.keys(problemSpans)) {
      problemSpans[name] = problemSpans[name].filter((span) => span.isConnected);
      const mine = state.problems.filter((p) => problemMatches(name, String(p)));
      for (const span of problemSpans[name]) {
        span.textContent = mine.join(" ");
        span.hidden = mine.length === 0;
      }
    }
    for (const problem of state.problems) {
      const text = String(problem);
      const owned = state.specs.some((spec) => problemMatches(spec.name, text));
      if (!owned) unmatched.push(text);
    }
    state.unmatched = unmatched;
  }

  function renderEstimate() {
    const estimate = state.estimate;
    if (!estimate) {
      estimateBox.textContent = "The server has no time estimate for these settings.";
      return;
    }
    estimateBox.textContent = `${capFirst(duration(estimate.expected))}, between ${shortDur(estimate.low)} and ${shortDur(estimate.high)}. Slowest: ${estimate.slowest}.`;
  }

  function missingThings() {
    const missing = [...(state.unmatched || [])];
    state.seats.forEach((seat, i) => {
      if ((seat.kind === "me" || seat.kind === "friend") && !String(seat.name || "").trim()) {
        missing.push(`Seat ${i + 1} needs a name.`);
      }
      if (seat.kind === "llm" && !state.models.some((m) => m.id === seat.model_id)) {
        missing.push(`Seat ${i + 1}: choose a model for the AI.`);
      }
    });
    return missing;
  }

  function renderStart() {
    clear(startBox);
    const missing = missingThings();
    if (missing.length) {
      startBox.appendChild(el("p", { class: "s-problems", role: "status" }, `Before starting: ${missing.join(" · ")}`));
    }
    startBox.appendChild(el("button", {
      type: "button",
      class: "primary s-start",
      onclick: () => startGame(),
      disabled: missing.length > 0 || state.checking || state.creating,
    }, state.creating ? "Starting…" : "Start"));
  }

  async function startGame() {
    if (state.creating) return;
    state.creating = true;
    renderStart();
    try {
      const openIndices = [];
      state.seats.forEach((seat, i) => {
        if (seat.kind === "person" && seat.open) openIndices.push(i);
      });
      const seatSpecs = state.seats.map((seat, i) => {
        if (seat.kind === "person" || seat.kind === "me") return { kind: "person", name: String(seat.name).trim() };
        if (seat.kind === "llm") {
          const spec = { kind: "llm", name: seat.name || tableName(state.seats), model_id: seat.model_id };
          if (seat.effort) spec.effort = seat.effort;
          if (seat.personality && seat.personality.trim()) spec.personality = seat.personality.trim();
          return spec;
        }
        return { kind: "bot", bot: seat.bot, name: seat.name || tableName(state.seats) };
      });
      const body = { settings: effectiveSettings(), seats: seatSpecs, open_minds: false };
      if (openIndices.length) body.open_seats = openIndices;
      if (state.code) body.world_code = state.code;

      const created = await api.createGame(body);
      const mySeat = state.seats.findIndex((s) => s.kind === "me" || (s.kind === "person" && !s.open));
      tokens.save(created.id, {
        seat: mySeat >= 0 ? mySeat : null,
        token: mySeat >= 0 && created.seat_tokens[String(mySeat)] ? created.seat_tokens[String(mySeat)] : null,
        host: created.host_token,
      });
      state.creating = false;
      if (openIndices.length) {
        await roomDialog(created);
      }
      location.hash = `#/game/${created.id}`;
    } catch (error) {
      state.creating = false;
      toast(error.message, "error");
      renderStart();
    }
  }

  async function roomDialog(created) {
    const code = String(created.room || "");
    const address = `${location.origin}/#/join/${code}`;
    await dialog({
      title: "Seats for your friends",
      body: el("div", { class: "stack" },
        el("p", {}, "Give them this code — it opens the game and keeps their seat free until they come."),
        el("p", { class: "s-room-code mono" }, code),
        el("div", { class: "row" },
          el("button", { type: "button", onclick: () => copyText(code) }, "Copy the code"),
          el("span", { class: "mono s-room-address" }, address),
        ),
        el("p", { class: "s-help" }, "The address opens the join screen with the code already filled in."),
      ),
      buttons: [{ label: "Go to the game", value: true, primary: true }],
    });
  }

  // -- boot ---------------------------------------------------------------------------

  // the seat cards follow the players setting without marking it as a change
  function adjustSeats() {
    const wanted = Math.max(2, Math.min(6, Number(effective("players")) || 2));
    while (state.seats.length < wanted) {
      const bot = BOT_NAMES[(state.seats.length + 1) % BOT_NAMES.length];
      state.seats.push({ kind: "bot", bot, name: tableName(state.seats) });
    }
    while (state.seats.length > wanted) state.seats.pop();
  }

  function renderAll() {
    adjustSeats();
    renderTop();
    renderSeats();
    renderWin();
    renderWorld();
    renderMore();
    renderStart();
    refreshChecks();
    refreshWorld();
  }

  async function boot() {
    try {
      const [settingsData, modelsData] = await Promise.all([
        api.settings(),
        api.models().catch(() => ({ models: [] })),
      ]);
      state.specs = settingsData.specs || [];
      state.presets = settingsData.presets || {};
      state.models = modelsData.models || [];
      if (!state.presets.standard) state.preset = Object.keys(state.presets)[0] || "standard";
      renderAll();
    } catch (error) {
      clear(root);
      root.appendChild(el("main", { class: "panel stack" },
        el("h1", { tabindex: -1 }, "The settings could not be loaded"),
        el("p", {}, error.message),
        el("div", { class: "row" }, el("a", { class: "btn", href: "#/" }, "Back to the start menu")),
      ));
    }
  }

  boot();
  return {
    destroy() {
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
    },
  };
}

// --- the AI model book (#/models) ------------------------------------------------

function modelsScreen(container) {
  loadCss("start.css");
  if (needsAdmin(container)) return { destroy() {} };

  const root = el("main", { class: "s-models stack stack--loose" });
  container.appendChild(root);

  async function refresh() {
    let models = [];
    try {
      models = (await api.models()).models || [];
    } catch (error) {
      clear(root);
      root.appendChild(el("main", { class: "panel stack" },
        el("h1", { tabindex: -1 }, "The model book could not be loaded"),
        el("p", {}, error.message),
        el("div", { class: "row" }, el("a", { class: "btn", href: "#/" }, "Back to the start menu")),
      ));
      return;
    }
    clear(root);
    root.appendChild(el("h1", { tabindex: -1 }, "AI models"));
    root.appendChild(el("p", { class: "s-help" },
      "Every AI seat draws its mind from this book. A key is stored in the server's model book file and is never shown again."));

    const list = el("div", { class: "grid s-model-list" });
    for (const model of models) list.appendChild(modelCard(model, refresh));
    if (!models.length) {
      list.appendChild(el("p", { class: "s-help" }, "No models yet. Add one below — a local model on your own computer, or a cloud service."));
    }
    root.appendChild(list);
    root.appendChild(addModelForm(refresh));
  }

  refresh();
  return { destroy() {} };
}

function modelCard(model, refresh) {
  const card = el("div", { class: "panel stack stack--tight s-model-card" });
  const titleRow = el("div", { class: "row row--between" },
    el("h2", { class: "s-model-name" }, String(model.name || model.id)),
    stateChip(model),
  );
  card.appendChild(titleRow);
  card.appendChild(el("p", { class: "mono s-help" }, String(model.url || "")));
  card.appendChild(el("p", { class: "s-help" }, `Model: ${String(model.model || "")}`));
  const facts = [];
  if (model.cloud) facts.push("cloud service");
  if (model.has_key) facts.push("has a key");
  if (facts.length) card.appendChild(el("p", {}, el("span", { class: "chip" }, facts.join(", "))));

  const tested = el("p", { class: "s-help s-model-tested" }, testWords(model.id));
  card.appendChild(tested);

  const testButton = el("button", {
    type: "button",
    onclick: async () => {
      testButton.disabled = true;
      testButton.textContent = "Testing…";
      try {
        const result = await api.testModel(model.id);
        saveTest(model.id, result);
        toast(`Test done: ${result.verdict}.`, result.verdict === "ready" ? "good" : "error");
      } catch (error) {
        toast(error.message, "error");
      }
      refresh();
    },
  }, "Test");
  card.appendChild(el("div", { class: "row" },
    testButton,
    el("button", { type: "button", class: "quiet", onclick: () => changeModel(model, refresh) }, "Change"),
    el("button", {
      type: "button",
      class: "danger quiet",
      onclick: async () => {
        const sure = await confirmDialog(
          `Remove ${model.name}?`,
          "Games that use this model will not be able to go on. The key stays in the server's file until it is overwritten.",
          "Remove", "Keep",
        );
        if (!sure) return;
        try {
          await api.removeModel(model.id);
          toast(`Removed ${model.name}.`, "good");
        } catch (error) {
          toast(error.message, "error");
        }
        refresh();
      },
    }, "Remove"),
  ));
  return card;
}

function stateChip(model) {
  const entry = lastTest(model.id);
  if (!entry) return el("span", { class: "chip" }, "not tested");
  if (entry.verdict === "ready") return el("span", { class: "chip chip--good" }, "ready");
  if (entry.verdict === "slow") return el("span", { class: "chip chip--warn" }, "slow");
  return el("span", { class: "chip chip--warn" }, "unsuitable");
}

function testWords(modelId) {
  const entry = lastTest(modelId);
  if (!entry) return "No test yet. Test it to see if it answers.";
  const seconds = typeof entry.seconds === "number" ? `answers in ${Math.round(entry.seconds)} seconds` : "";
  const legal = entry.legal ? `follows the rules (${entry.legal})` : "";
  const efforts = Array.isArray(entry.efforts) && entry.efforts.length ? `can think at: ${entry.efforts.join(", ")}` : "";
  const parts = [entry.verdict, seconds, legal, efforts].filter(Boolean);
  return `Last test: ${parts.join("; ")}.${entry.why ? ` ${entry.why}` : ""}`;
}

function modelFormBody(existing, withKeyNote) {
  const name = el("input", { type: "text", maxlength: 200, value: existing ? existing.name : "", "aria-label": "Name" });
  const url = el("input", { type: "text", value: existing ? existing.url : "", placeholder: "http://127.0.0.1:1234/v1", "aria-label": "Address" });
  const model = el("input", { type: "text", maxlength: 500, value: existing ? existing.model : "", placeholder: "the model name the service uses", "aria-label": "Model name" });
  const effort = el("select", { "aria-label": "Thinking level" });
  for (const level of EFFORT_LEVELS) effort.appendChild(el("option", { value: level }, level));
  effort.value = existing && existing.effort ? existing.effort : "xhigh";
  const fields = [
    field({ label: "Name", help: "What the seat and the cards call it.", input: name }),
    field({ label: "Address", help: "Where the model lives. It must start with http:// or https://", input: url }),
    field({ label: "Model name", help: "The model the service answers with.", input: model }),
    field({ label: "Thinking level", help: "How hard it thinks by default.", input: effort }),
  ];
  if (withKeyNote) {
    fields.push(el("p", { class: "s-help" },
      "Cloud services charge per use. The key is stored in the server's model book file and is never shown again."));
  }
  return { fields, name, url, model, effort };
}

function changeModel(model, refresh) {
  const form = modelFormBody(model, false);
  dialog({
    title: `Change ${model.name}`,
    body: el("div", { class: "stack" },
      ...form.fields,
      el("p", { class: "s-help" },
        "The server keeps no way to edit a card: changing one makes a new card with a new id. "
        + "Saved games that use the old card will not follow, and a key must be typed again."),
    ),
    buttons: [
      { label: "Cancel", value: null },
      { label: "Make the new card", value: "go", primary: true },
    ],
  }).then(async (answer) => {
    if (!answer) return;
    const sure = await confirmDialog(
      "Change this model?",
      "The old card is removed and a new one takes its place. Games that use the old card will stop.",
      "Change it", "Keep it",
    );
    if (!sure) return;
    try {
      await api.removeModel(model.id);
      const body = {
        name: form.name.value.trim(),
        url: form.url.value.trim(),
        model: form.model.value.trim(),
        effort: form.effort.value,
        cloud: Boolean(model.cloud),
      };
      if (model.has_key) body.key = null; // the key is never shown; the service will need it typed again
      await api.addModel(body);
      toast("The card was changed.", "good");
    } catch (error) {
      toast(error.message, "error");
    }
    refresh();
  });
}

function addModelForm(refresh) {
  const panel = el("section", { class: "panel stack", "aria-label": "Add a model" });
  panel.appendChild(el("h2", {}, "Add a model"));
  panel.appendChild(el("p", {}, "Where does the model live?"));
  const whereRow = el("div", { class: "row" });
  const formBox = el("div", { class: "stack stack--tight", hidden: true });
  whereRow.appendChild(el("button", {
    type: "button",
    onclick: () => showForm(false),
  }, "On my own computer or network"));
  whereRow.appendChild(el("button", {
    type: "button",
    onclick: () => showForm(true),
  }, "A cloud service"));
  panel.appendChild(whereRow);
  panel.appendChild(formBox);

  function showForm(cloud) {
    clear(formBox);
    formBox.hidden = false;
    const form = modelFormBody(null, cloud);
    const keyInput = cloud
      ? el("input", { type: "password", value: "", "aria-label": "Key" })
      : null;
    if (keyInput) {
      form.fields.splice(3, 0, field({ label: "Key", help: "Stored in the server's model book file, never shown again.", input: keyInput }));
      form.fields.push(el("p", { class: "s-help" },
        "A cloud service charges per use. Keep a limit on the key so one game cannot spend it all."));
    }
    const addButton = el("button", {
      type: "button",
      class: "primary",
      onclick: async () => {
        const body = {
          name: form.name.value.trim(),
          url: form.url.value.trim(),
          model: form.model.value.trim(),
          effort: form.effort.value,
          cloud,
        };
        if (!body.name || !body.url || !body.model) {
          toast("Fill in the name, the address and the model name.", "error");
          return;
        }
        if (cloud && keyInput && keyInput.value.trim()) body.key = keyInput.value.trim();
        try {
          await api.addModel(body);
          toast(`Added ${body.name}.`, "good");
          refresh();
        } catch (error) {
          toast(error.message, "error");
        }
      },
    }, "Add the model");
    formBox.appendChild(el("div", { class: "stack" }, ...form.fields));
    formBox.appendChild(addButton);
  }

  return panel;
}

// --- saved games (#/saves) -------------------------------------------------------

function savesScreen(container) {
  loadCss("start.css");
  if (needsAdmin(container)) return { destroy() {} };

  const root = el("main", { class: "s-saves stack stack--loose" });
  container.appendChild(root);

  async function refresh() {
    let games = [];
    try {
      games = (await api.games()).games || [];
    } catch (error) {
      clear(root);
      root.appendChild(el("main", { class: "panel stack" },
        el("h1", { tabindex: -1 }, "Saved games could not be loaded"),
        el("p", {}, error.message),
        el("div", { class: "row" }, el("a", { class: "btn", href: "#/" }, "Back to the start menu")),
      ));
      return;
    }
    clear(root);
    root.appendChild(el("h1", { tabindex: -1 }, "Saved games"));
    root.appendChild(el("p", { class: "s-help" },
      "The server lists what it saved: which games are open now and how far they got. "
      + "Titles and winners live inside each save; open one to see them."));

    const list = el("div", { class: "grid s-save-list" });
    // newest first: the store lists games in creation order
    for (const game of [...games].reverse()) list.appendChild(saveCard(game));
    if (!games.length) list.appendChild(el("p", { class: "s-help" }, "Nothing saved yet. Finish a game or stop one and it lands here."));
    root.appendChild(list);
    root.appendChild(importRow(refresh));
  }

  refresh();
  return { destroy() {} };
}

function saveCard(game) {
  const card = el("div", { class: "panel stack stack--tight s-save-card" });
  const chips = el("div", { class: "row" });
  chips.appendChild(el("span", { class: "chip" }, `Game ${String(game.id).slice(0, 8)}`));
  if (game.open) {
    const state = game.status && game.status.state ? String(game.status.state) : "open";
    chips.appendChild(el("span", { class: "chip chip--accent" }, `open — ${state}`));
  } else {
    chips.appendChild(el("span", { class: "chip" }, "saved"));
  }
  if (game.counted) chips.appendChild(el("span", { class: "chip chip--good" }, "counts for the scores"));
  if (game.recorded) chips.appendChild(el("span", { class: "chip" }, "recorded"));
  card.appendChild(chips);
  card.appendChild(el("div", { class: "row" },
    el("button", { type: "button", class: "primary small", onclick: () => goOn(game.id) }, "Go on"),
    el("a", { class: "btn small", href: `#/replay/${game.id}` }, "Watch again"),
    el("button", { type: "button", class: "quiet small", onclick: () => exportGame(game.id) }, "Export"),
  ));
  return card;
}

function exportGame(id) {
  api.exportGame(id).then((blob) => {
    const url = URL.createObjectURL(blob);
    const anchor = el("a", { href: url, download: `pactbreaker-${id}.export` });
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }).catch((error) => toast(error.message, "error"));
}

function importRow(refresh) {
  const panel = el("section", { class: "panel stack", "aria-label": "Import a saved game" });
  panel.appendChild(el("h2", {}, "Import a saved game"));
  const fileInput = el("input", { type: "file", accept: ".export,application/json,application/octet-stream", "aria-label": "A saved game file" });
  panel.appendChild(fileInput);
  panel.appendChild(el("button", {
    type: "button",
    onclick: async () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) {
        toast("Choose a saved game file first.", "error");
        return;
      }
      try {
        const data = await api.importGame(file);
        toast(data && data.id ? `Imported game ${String(data.id).slice(0, 8)}.` : "Imported.", "good");
        refresh();
      } catch (error) {
        toast(error.message, "error");
      }
    },
  }, "Import"));
  return panel;
}

// --- join a friend (#/join, #/join/CODE) ------------------------------------------

function joinScreen(container, presetCode) {
  loadCss("start.css");
  const root = el("main", { class: "s-join stack stack--loose" });
  container.appendChild(root);
  root.appendChild(el("h1", { tabindex: -1 }, "Join a friend"));
  root.appendChild(el("p", { class: "s-help" },
    "A room code is eight letters. Spaces and small letters do not matter."));

  const codeInput = el("input", {
    type: "text",
    class: "mono",
    maxlength: 32,
    value: normalizeCode(presetCode),
    placeholder: "ROOMCODE",
    "aria-label": "Room code",
    oninput: (event) => {
      event.target.value = normalizeCode(event.target.value);
    },
  });
  const lookButton = el("button", { type: "button", class: "primary", onclick: () => lookup() }, "Look it up");
  root.appendChild(el("div", { class: "row s-join-code-row" }, codeInput, lookButton));
  const resultBox = el("div", { class: "stack" });
  root.appendChild(resultBox);

  function normalizeCode(value) {
    return String(value || "").toUpperCase().replace(/[^A-Z]/g, "").slice(0, 8);
  }

  async function lookup() {
    const code = normalizeCode(codeInput.value);
    if (code.length < 8) {
      toast("A room code is eight letters.", "error");
      return;
    }
    clear(resultBox);
    resultBox.appendChild(el("p", { class: "s-help" }, "Looking…"));
    let room;
    try {
      room = await api.room(code);
    } catch (error) {
      clear(resultBox);
      resultBox.appendChild(el("p", { class: "s-problem" }, error.status === 404 ? "No game with that code." : error.message));
      return;
    }
    renderRoom(code, room);
  }

  function renderRoom(code, room) {
    clear(resultBox);
    resultBox.appendChild(el("h2", {}, String(room.title || "A game")));
    const free = Array.isArray(room.free) ? room.free : [];
    if (!free.length) {
      resultBox.appendChild(el("p", { class: "s-problem" }, "Every seat is taken. Ask your friend to free one."));
      return;
    }
    const seatSelect = el("select", { "aria-label": "Your seat" });
    for (const seat of free) {
      seatSelect.appendChild(el("option", { value: String(seat.seat) },
        `Seat ${Number(seat.seat) + 1}${seat.name ? ` — ${seat.name}` : ""}`));
    }
    resultBox.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "The seats still free"), seatSelect));
    const nameInput = el("input", {
      type: "text",
      maxlength: 40,
      value: String(store.get(NAME_KEY, "") || ""),
      "aria-label": "Your name",
      oninput: (event) => {
        const value = event.target.value.trim();
        if (value) store.set(NAME_KEY, value);
      },
    });
    resultBox.appendChild(field({ label: "Your name", help: "Up to 40 letters. Remembered on this device.", input: nameInput }));
    resultBox.appendChild(el("button", {
      type: "button",
      class: "primary",
      onclick: async () => {
        const seat = Number(seatSelect.value);
        const name = nameInput.value.trim();
        if (!name) {
          toast("Please give a name.", "error");
          return;
        }
        try {
          const joined = await api.join(code, seat, name);
          tokens.save(joined.game, { seat: joined.seat, token: joined.token });
          location.hash = `#/game/${joined.game}`;
        } catch (error) {
          toast(error.message, "error");
        }
      },
    }, "Join the game"));
  }

  if (presetCode) lookup();
  return { destroy() {} };
}

// --- the router ---------------------------------------------------------------------

export function show(container, params) {
  const route = params && params[0] ? params[0] : "";
  if (route === "new") return newGameScreen(container);
  if (route === "models") return modelsScreen(container);
  if (route === "saves") return savesScreen(container);
  if (route === "join") return joinScreen(container, params[1] || "");
  return menuScreen(container);
}