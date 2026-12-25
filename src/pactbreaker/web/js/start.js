// js/start.js — the start screens: the menu (#/), a new game (#/new), the AI model book
// (#/models), saved games (#/saves) and joining a friend (#/join, #/join/CODE).
//
// Every string a person reads comes from the server or from the fixed word lists below.

import { MARKS } from "./board.js";
import { admin, api, call, tokens } from "./api.js";
import { hostOnly } from "./hostkey.js";
import { cleanName, clear, confirmDialog, dialog, duration, el, field, loadCss, pageHead, savedName, saveName, store, svg, toast } from "./ui.js";
import { quickStart, seatsOf, SHORT_ROUNDS } from "./quickstart.js";
import * as turnbell from "./turnbell.js";
import { linkWarning, modelLabel } from "./words.js";

// --- fixed word lists -------------------------------------------------------
// The server keeps the real rules; these mirror only what the screens must offer
// before a round trip (the model book, the bot names, the thinking levels).

const SEATS_KEY = "pactbreaker.new-seats"; // the table of seats, so typed names stay
const testing = new Set(); // ids of the models a test is running for
let startTest = null; // the id of a model just added: its card starts the test
const TESTS_KEY = "pactbreaker.model-tests"; // {modelId: {verdict, why, seconds, legal, efforts, at}}
const SECONDS_KEY = "pactbreaker.model-seconds"; // {modelId: seconds} — what the time estimate uses
const ADMIN_KEY = "pactbreaker.admin"; // the same key api.js keeps the admin token under
const SAVES_KEY = "pactbreaker.save-times"; // {gameId: last time opened from the saves page}
const TEST_FRESH_MS = 3600 * 1000; // a test older than an hour is run again
const QUICK_TEST_MS = 25 * 1000; // Play now waits at most this long per model
const DEFAULT_LLM_SECONDS = 10; // a guess for a model that was never tested; a test replaces it

// the paid-model limit of a new game: the number is shown, never chosen for anyone
const CLOUD_LIMIT_DEFAULT = 200;
const CLOUD_LIMIT_STEP = 50;
const CLOUD_LIMIT_MAX = 1000000;
const CLOUD_QUESTION_WORDS = "One question is one ask to the model; a turn takes about 3 to 12 of them, "
  + "and when the limit is reached the game pauses and nothing is lost.";

const EFFORT_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const BOT_WAYS = {
  greedy: "Attacks a lot", opportunist: "Waits for its chance", defender: "Defends", random: "Plays by chance",
  pacifist: "Peaceful", faker: "Only pretends to attack", traitor: "Makes pacts and breaks them",
};
const BOT_NAMES = ["greedy", "opportunist", "defender", "random", "pacifist", "faker", "traitor"];
// names at the table: they must never tell which model or bot sits there
const TABLE_NAMES = ["Ada", "Ben", "Cleo", "Dan", "Eve", "Finn", "Gus", "Hana"];
// The size follows the number of players. Measured with bots: with 3 lands each somebody was out in the first
// round in 4 of 10 games, with 5 lands each in 1 of 10, with 6 in 1 of 25.
export const ENOUGH_LANDS = 5;
export function mapSizes(players) {
  const n = Math.max(2, Math.min(6, Number(players) || 4));
  return [
    { lands: Math.max(12, 5 * n), label: "Small" },
    { lands: Math.max(24, 6 * n), label: "Medium" },
    { lands: Math.min(60, Math.max(48, 12 * n)), label: "Large" },
  ];
}
const groupsFor = (lands) => Math.max(3, Math.round(lands / 5));
const PRESET_LABELS = {
  standard: "Standard", quick: "Quick", duel: "Duel", campaign: "Campaign",
  snake_pit: "Snake pit", pure_strategy: "Pure strategy",
};
const PRESET_WORDS = {
  standard: "Four players, war and pacts",
  quick: "Two players, over after 12 rounds",
  duel: "Two players, until one is left",
  campaign: "Five players, big map, long",
  snake_pit: "Secret pacts, no deposit to lose",
  pure_strategy: "No talk, no pacts, only the map",
};
const GROUP_LABELS = {
  Players: "Players", World: "The world", Armies: "Armies", Combat: "Fighting",
  Politics: "Talk and pacts", "Black Death": "The Black Death", Ending: "How the game ends",
};
const WIN_LABELS = {
  last_standing: "Last one standing",
  domination: "Domination",
  round_limit: "Round limit",
};
// in the lists: what happens, not the name of a mode
const WIN_CHOICES = {
  last_standing: "Last one standing",
  domination: "Somebody holds most of the map",
  round_limit: "After a number of rounds",
};
const WIN_HELP = {
  last_standing: "Play until one player holds every land.",
  domination: "End a round holding enough of the map.",
  round_limit: "After a fixed number of rounds the highest score wins.",
};
const SHAPE_WORDS = {
  continent: "One big land",
  islands: "Islands",
  ring: "A ring",
  two_fronts: "Two fronts",
};
const SHAPE_HELP = {
  continent: "One connected land, easy to cross.",
  islands: "Many separate islands, joined only by sea.",
  ring: "Lands around a hole in the middle.",
  two_fronts: "Two sides facing each other across a gap.",
};
const CHOICE_WORDS = { shape: SHAPE_WORDS, win_mode: WIN_CHOICES };
const CHOICE_HELP = { shape: SHAPE_HELP, win_mode: WIN_HELP };
const USUAL_ROUNDS = 12; // as in the quick game
// shown only at the top of the new-game page; how the game ends stands in both places, people look for it in both
const TOP_ONLY = new Set(["players"]);
// a 0 that means off or no limit, shown with a switch instead of a bare number
const ZERO_WORDS = {
  escalation_start: "Off",
  final_plague_round: "Off",
  max_stake: "No limit",
  messages_per_turn: "Off",
};
// words a setting used to carry, so search finds the old name as well as the new one
const OLD_LABELS = {
  players: "Players", territories: "Territories", regions: "Regions", start_armies: "Starting armies",
  start_pool: "Starting pool", late_bonus: "Late bonus", duel_handicap: "Handicap in a duel",
  min_reinforcement: "Minimum reinforcements", territory_divisor: "Territory divisor",
  escalation_start: "Escalation start", escalation_every: "Escalation every",
  escalation_amount: "Escalation amount", attack_dice: "Attack dice", defend_dice: "Defence dice",
  messages_per_turn: "Messages per turn", public_messages_per_turn: "Public messages",
  message_length: "Message length", talk_question: "Ask LLMs to talk", offers_per_pact: "Offers per pact",
  secret_pacts: "Secret pacts", stakes: "Stakes", sweeteners: "Sweeteners", max_stake: "Max stake",
  black_death: "Black Death", idle_turns: "Idle turns allowed", plague_first: "First loss",
  plague_growth: "Loss growth", effort_share: "Effort share", final_plague_round: "Final Plague round",
  domination_share: "Domination share", round_limit: "Round limit",
};
const WHO_OPTIONS = [
  { value: "me", label: "Me" },
  { value: "friend", label: "A friend" },
  { value: "llm", label: "AI" },
  { value: "bot", label: "Simple bot" },
];
const PERSONALITIES = ["None", "Random", "cautious", "bold", "loyal", "schemer", "trader", "avenger", "diplomat", "opportunist", "Own words"];
const PERSONALITY_LIST = ["cautious", "bold", "loyal", "schemer", "trader", "avenger", "diplomat", "opportunist"];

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

function knowsSeconds(modelId) {
  const seconds = store.get(SECONDS_KEY, {});
  return Boolean(seconds) && typeof seconds === "object" && Number.isFinite(seconds[modelId]);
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
  const times = store.get(SAVES_KEY, {});
  if (times && typeof times === "object") {
    times[String(id)] = Date.now();
    store.set(SAVES_KEY, times);
  }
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

const HOST_THINGS = "New games, the model book and saved games need";

// --- the menu (#/) ----------------------------------------------------------

function menuScreen(container) {
  loadCss("start.css");
  const isAdmin = admin.has();
  const root = el("main", { class: `s-menu stack stack--loose${isAdmin ? " s-menu--host" : ""}` });

  const hero = el("header", { class: "s-hero" });
  const heroWorld = el("div", { class: "s-hero-world", "aria-hidden": "true" });
  const heroMapBox = el("div");
  heroWorld.appendChild(heroMapBox); // the map sets its own position on its box
  root.appendChild(heroWorld);
  hero.appendChild(el("h1", { class: "s-title", tabindex: -1 }, "Pactbreaker"));
  hero.appendChild(el("p", { class: "s-tagline" },
    "Conquer the map. Make pacts. Break them."));
  root.appendChild(hero);

  const choices = el("div", { class: "s-choices", role: "group", "aria-label": "What do you want to do?" });
  const goOnBox = el("div", { class: "s-go-on", "aria-label": "Your games" });
  root.appendChild(goOnBox);
  const bellRow = el("div", { class: "s-bell-row", hidden: true });
  root.appendChild(bellRow);
  if (isAdmin) root.appendChild(quickStart({ onPlay: playNow, onAll: (plan, changed) => { handedOver = changed ? plan : null; } }));
  if (!isAdmin) {
    choices.appendChild(el("a", { class: "s-card s-card--main", href: "#/new" },
      el("span", { class: "s-card-title" }, "Start a game"),
      el("span", { class: "s-card-sub" }, "Against AIs, bots or friends"),
    ));
  }
  choices.appendChild(el("a", { class: "s-card", href: "#/join" },
    el("span", { class: "s-card-title" }, "Join a friend"),
    el("span", { class: "s-card-sub" }, "With a room code"),
  ));
  root.appendChild(choices);

  const links = el("nav", { class: "s-links", "aria-label": "More" });
  const link = (href, label) => el("a", { class: "s-link", href }, label);
  if (isAdmin) links.appendChild(link("#/saves", "Saved games"));
  if (isAdmin) links.appendChild(link("#/tournaments", "Tournaments"));
  if (isAdmin) links.appendChild(link("#/editor", "Map editor"));
  links.appendChild(link("#/scores", "Scores"));
  if (isAdmin) links.appendChild(link("#/models", "AI models"));
  links.appendChild(link("#/rules", "Rules"));
  links.appendChild(el("button", { type: "button", class: "s-link", onclick: () => lookDialog() }, "Look"));
  root.appendChild(links);

  container.appendChild(root);
  root.querySelector("h1")?.focus?.();

  let heroMap = null;
  if (isAdmin) {
    api.world({}).then((data) => {
      if (!data || !data.world) return;
      import("./map.js").then((mod) => {
        heroMap = mod.createMap(heroMapBox, data.world);
      }).catch(() => { /* the menu works without the drawing */ });
    }).catch(() => { /* no world, no background: fine */ });
  }

  const stopCards = fillCards(goOnBox, bellRow);

  return {
    destroy() {
      stopCards();
      if (heroMap && typeof heroMap.destroy === "function") heroMap.destroy();
    },
  };
}

// --- the cards of the games this browser holds a seat in or watches -----------

function agoText(seconds) {
  // only ever from a time the server gave; never guessed
  const value = Math.max(0, Math.floor(seconds));
  if (value < 60) return "just now";
  if (value < 3600) {
    const minutes = Math.floor(value / 60);
    return `${minutes} ${minutes === 1 ? "minute" : "minutes"} ago`;
  }
  if (value < 86400) {
    const hours = Math.floor(value / 3600);
    return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
  }
  const days = Math.floor(value / 86400);
  return `${days} ${days === 1 ? "day" : "days"} ago`;
}

function cardTitle(info) {
  if (info.mine) return "Your turn";
  if (info.paused) return "Paused";
  if (info.over) return info.winnerName ? `Over: ${info.winnerName} won` : "Over";
  if (info.turnName) return `${info.turnName} is on turn`;
  return "Running";
}

function cardSub(info) {
  const parts = [];
  const others = info.others || [];
  const names = others.length > 1 ? `${others.slice(0, -1).join(", ")} and ${others[others.length - 1]}` : others[0];
  if (info.round !== null && names) parts.push(`Round ${info.round} with ${names}`);
  else if (info.round !== null) parts.push(`Round ${info.round}`);
  else if (info.players > 0) parts.push(`${info.players} players`);
  if (info.ago !== null) parts.push(agoText(info.ago));
  return parts.join(" · ");
}

function gameCard(info) {
  const title = cardTitle(info);
  const sub = cardSub(info);
  return el("button", {
    type: "button",
    class: `s-card s-card--run${info.mine ? " s-card--mine" : ""}`,
    "aria-label": `Go on: ${title}${sub ? `, ${sub}` : ""}`,
    onclick: () => goOn(info.id),
  },
    el("span", { class: "s-card-title" }, title),
    sub ? el("span", { class: "s-card-sub" }, sub) : null,
  );
}

function fillCards(box, bellRow) {
  let showAll = false;

  function render(list) {
    const games = list || turnbell.games();
    clear(box);
    const visible = showAll ? games : games.slice(0, turnbell.MAX_VISIBLE);
    for (const info of visible) box.appendChild(gameCard(info));
    if (games.length > turnbell.MAX_VISIBLE) {
      box.appendChild(el("button", {
        type: "button",
        class: "quiet s-cards-more",
        onclick: () => {
          showAll = !showAll;
          render();
        },
      }, showAll ? "Show fewer" : `Show all (${games.length})`));
    }
    if (bellRow) bellRow.hidden = games.length === 0;
  }

  if (bellRow) bellRow.appendChild(turnbell.bellButton());
  const stop = turnbell.subscribe(render);
  render();
  return () => {
    stop();
    showAll = false;
  };
}

let handedOver = null; // the choices of the start page, for the page with every setting
let draft = null; // {preset, changes} of the page with every setting, until a game starts: going back and forth loses nothing

/** The table of last time, without anything the page cannot show. */
function savedSeats() {
  const saved = store.get(SEATS_KEY, null);
  if (!Array.isArray(saved)) return null;
  const good = saved.filter((seat) => seat && typeof seat === "object" && ["me", "friend", "person", "bot", "llm"].includes(seat.kind)
    && (seat.name === undefined || seat.name === null || typeof seat.name === "string"));
  for (const seat of good) {
    if (seat.kind === "bot" && !Object.hasOwn(BOT_WAYS, seat.bot ?? "")) seat.bot = "greedy";
    if (typeof seat.personName !== "string") delete seat.personName;
    if (seat.kind === "llm" && typeof seat.model_id !== "string") seat.model_id = "";
  }
  return good.length >= 2 ? good.slice(0, 6) : null;
}

/** The settings a plan of the start page stands for. */
function planSettings(plan) {
  const { me, friends, computers } = seatsOf(plan);
  const players = (me ? 1 : 0) + friends + computers;
  const size = { short: 0, normal: 1, long: 2 }[plan.length];
  const lands = mapSizes(players)[size].lands;
  const settings = { players, territories: lands, regions: groupsFor(lands) };
  if (plan.length === "short") Object.assign(settings, { win_mode: "round_limit", round_limit: SHORT_ROUNDS });
  return settings;
}

/** The seats of a plan, in the words of the new-game page; bots until somebody better answers. */
function planSeats(plan) {
  const { me, friends, computers } = seatsOf(plan);
  const seats = me ? [{ kind: "me", name: plan.name || TABLE_NAMES[0] }] : [];
  for (let i = 0; i < friends; i += 1) seats.push({ kind: "person", open: true, name: friends > 1 ? `Friend ${i + 1}` : "Friend" });
  for (let i = 0; i < computers; i += 1) {
    seats.push({ kind: "bot", bot: BOT_NAMES[seats.length % BOT_NAMES.length], name: tableName(seats) });
  }
  return seats;
}

async function playNow(plan, say, here) {
  try {
    const seats = planSeats(plan);
    const free = seats.filter((seat) => seat.kind === "bot");
    // models from the book that answer now sit down first; a paid one only when somebody chose it for a seat
    const book = await api.models().catch(() => ({ models: [] }));
    const candidates = ((book && book.models) || []).filter((model) => !model.cloud).slice(0, free.length);
    if (candidates.length) say("Asking the AIs if they are awake. This can take half a minute.");
    const results = await Promise.all(candidates.map((m) => quickTest(m)));
    const awake = candidates.filter((model, i) => ["ready", "slow"].includes(results[i]?.verdict));
    awake.forEach((model, i) => Object.assign(free[i], { kind: "llm", model_id: model.id }));
    say("Drawing the map…");
    const created = await api.createGame({
      settings: planSettings(plan),
      seats: seats.map((seat) => (seat.kind === "llm" ? { kind: "llm", name: seat.name, model_id: seat.model_id }
        : seat.kind === "bot" ? { kind: "bot", name: seat.name, bot: seat.bot } : { kind: "person", name: seat.name })),
      open_seats: seats.flatMap((seat, i) => (seat.open ? [i] : [])),
    });
    const mine = seats[0].kind === "me";
    tokens.save(created.id, { seat: mine ? 0 : null, token: mine ? created.seat_tokens["0"] : null, host: created.host_token });
    if (seats.some((seat) => seat.open) && here()) await roomDialog(created);
    await enterGame(created.id, seats, here);
  } catch (error) {
    toast(error.message, "error");
  }
}

/** Who has gone to another page meanwhile stays there; the new game waits on the start menu. */
function goneFrom(here) {
  if (here()) return false;
  toast("Your new game is ready. It waits on the start menu.", "good");
  return true;
}

/** Off to the game; one that only simple bots play is over at once and shown move by move. */
async function enterGame(id, seats, here) {
  const over = seats.every((seat) => seat.kind === "bot") && await playedOut(id);
  if (goneFrom(here)) return;
  if (over) {
    store.set("pactbreaker.replay.play", id);
    location.hash = `#/replay/${id}`;
    return;
  }
  location.hash = `#/game/${id}`;
}

/** True once a game is over, false when it takes longer than anybody waits for. */
async function playedOut(id) {
  for (let i = 0; i < 30; i += 1) {
    const view = await api.view(id).catch(() => null);
    if (view?.phase === "over") return true;
    await new Promise((resolve) => { setTimeout(resolve, 200); });
  }
  return false;
}

async function copyWatchLink(id) {
  try {
    const result = await api.watchLink(id, {});
    await copyText(`${location.origin}/#/watch/${encodeURIComponent(id)}/${result.watch_token}`);
    if (linkWarning()) toast(linkWarning(), "info");
  } catch (error) {
    toast(error instanceof Error ? error.message : "The server could not do that.", "error");
  }
}

async function endWatchLink(id) {
  try {
    await api.watchLink(id, { off: true });
    toast("The watch link is ended.", "good");
  } catch (error) {
    toast(error instanceof Error ? error.message : "The server could not do that.", "error");
  }
}

async function roomDialog(created) {
  const code = String(created.room || "");
  const address = `${location.origin}/#/join/${code}`;
  await dialog({
    title: "Seats for your friends",
    body: el("div", { class: "stack" },
      el("p", {}, "Send them this link, or tell them the code. Their seats stay free until they come."),
      el("p", { class: "s-room-code mono" }, code),
      el("p", { class: "mono s-room-address" }, address),
      linkWarning() ? el("p", { class: "s-problem", role: "note" }, linkWarning()) : null,
      el("div", { class: "row" },
        el("button", { type: "button", onclick: () => copyText(address) }, "Copy the link"),
        el("button", { type: "button", onclick: () => copyText(code) }, "Copy the code"),
      ),
      el("details", {}, el("summary", {}, "Somebody only wants to watch"),
        el("div", { class: "stack stack--tight" },
          el("p", { class: "s-help" },
            "Watchers see only the public board, public talk and public pacts — no private talk, secret pacts, thoughts, model names or army numbers while fog of war is on — until the game is over, when they see what everyone at the table sees."),
          el("div", { class: "row" },
            el("button", { type: "button", onclick: () => { void copyWatchLink(created.id); } }, "Copy a link for watching"),
            el("button", { type: "button", onclick: () => { void endWatchLink(created.id); } }, "End the watch link"),
          ))),
    ),
    buttons: [{ label: "Go to the game", value: true, primary: true }],
  });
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
          "aria-pressed": String(current === id),
          onclick: (event) => {
            try {
              themesMod.applyTheme(id);
              for (const other of body.children) {
                other.classList.toggle("s-look--on", other === event.currentTarget);
                other.setAttribute("aria-pressed", String(other === event.currentTarget));
              }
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
  const line = (x1, y1, x2, y2) => svg("line", { x1, y1, x2, y2 });
  const ring = (cx, cy, r) => svg("circle", { cx, cy, r });
  const inside = {
    grid: [line(22, 2, 22, 30), line(42, 2, 42, 30), line(2, 16, 62, 16)],
    space: [ring(20, 14, 5), ring(44, 22, 3)],
    medieval: [line(2, 30, 32, 6), line(32, 6, 62, 30)],
    plain: [line(12, 16, 52, 16)],
    light: [ring(32, 16, 7), line(32, 4, 32, 8), line(32, 24, 32, 28)],
  };
  return el("span", { class: "s-look-art", "aria-hidden": "true" },
    svg("svg", { viewBox: "0 0 64 32" }, line(2, 2, 62, 2), line(62, 2, 62, 30), line(62, 30, 2, 30), line(2, 30, 2, 2),
      ...(inside[id] || inside.plain)));
}

// --- a new game (#/new) ------------------------------------------------------

/** The heading of one step of the new-game page. */
function stepHead(n, title) {
  return el("h2", { class: "s-step-head" }, el("span", { class: "q-number", "aria-hidden": "true" }, String(n)), title);
}

function newGameScreen(container) {
  loadCss("start.css");
  if (hostOnly(container, admin.has(), HOST_THINGS, "#/")) return { destroy() {} }; // then the three steps, not every setting

  const timers = new Map();
  const soon = (key, fn) => {
    clearTimeout(timers.get(key)?.timer);
    timers.set(key, { fn, timer: setTimeout(() => {
      timers.delete(key);
      fn();
    }, 350) });
  };
  /** Everything that a change has set going is done: the check and the world belong to what is on the screen. */
  const settled = async () => {
    for (let check, world; timers.size || check !== state.check || world !== state.worldLoad;) {
      for (const [key, { fn, timer }] of [...timers]) {
        clearTimeout(timer);
        timers.delete(key);
        fn();
      }
      check = state.check;
      world = state.worldLoad;
      await Promise.all([check, world]);
    }
  };

  const plan = handedOver; // somebody comes from the start page with choices made there
  handedOver = null;
  const saved = plan ? planSeats(plan) : savedSeats();
  const earlier = plan ? null : draft;
  let left = false; // a game was started from here: the next one begins with the usual settings again
  const state = {
    specs: [],
    presets: {},
    preset: earlier?.preset || "standard",
    changes: plan ? planSettings(plan) : { ...earlier?.changes },
    seats: saved || [
      { kind: "me", name: savedName() || TABLE_NAMES[0] },
      { kind: "bot", bot: "greedy", name: "Ben" },
      { kind: "bot", bot: "opportunist", name: "Cleo" },
      { kind: "bot", bot: "defender", name: "Dan" },
    ],
    models: [],
    thinking: "xhigh",
    maps: [], // the saved maps of the editor, from the server
    ownMap: null, // the chosen saved map, or null for a random world
    pendingMapId: null, // a map the editor handed over, read once
    world: null,
    code: null,
    worldError: "",
    problems: [],
    estimate: null,
    checked: false, // true once the server has looked at the settings
    check: undefined, // the newest check, still running or done
    worldLoad: undefined, // the newest world, still on its way or there
    creating: false,
    mapProbe: null,
    search: "",
    cloudLimit: CLOUD_LIMIT_DEFAULT, // the paid-model limit of this game, shown in its box
  };

  const root = el("main", { class: "s-new stack stack--tight" });
  root.appendChild(el("h1", { class: "visually-hidden" }, "New game"));

  // one row on top: size, players, way to win
  const kindsBox = el("section", { class: "s-kinds", "aria-label": "What kind of game" });
  const topBox = el("section", { class: "s-top row", "aria-label": "The basics" });
  // left: the seats, right: the world
  const seatsBox = el("section", { class: "s-seats-col stack stack--tight", "aria-label": "The seats" });
  const worldBox = el("section", { class: "s-world-col stack stack--tight", "aria-label": "The world" });
  const mainGrid = el("div", { class: "s-new-main" });
  mainGrid.appendChild(seatsBox);
  mainGrid.appendChild(worldBox);
  // more settings, closed at first
  const moreBox = el("details", { class: "s-more panel" });
  const moreSummary = el("summary", {}, "More settings");
  const moreBody = el("div", { class: "stack stack--tight" });
  moreBox.appendChild(moreSummary);
  moreBox.appendChild(moreBody);
  // the fixed bar at the bottom: the estimate and Start, and above it the paid-model box
  const bar = el("div", { class: "s-bar" });
  const estimateBox = el("p", { class: "s-estimate", role: "status", "aria-live": "polite" },
    "Working out how long this game takes…");
  const summaryBox = el("p", { class: "s-now", "aria-label": "Your game" });
  const missingBox = el("p", { class: "s-problems", role: "status" });
  const startButton = el("button", { type: "button", class: "primary s-start", disabled: true, onclick: () => startGame() }, "Start");
  const showProblem = el("button", { type: "button", class: "quiet s-show-problem", hidden: true, onclick: () => goToProblem() }, "Show it");
  bar.appendChild(el("div", { class: "s-bar-text" }, summaryBox, estimateBox, el("div", { class: "s-missing" }, missingBox, showProblem)));
  bar.appendChild(startButton);
  const cloudStepper = makeStepper(null, CLOUD_LIMIT_DEFAULT, (value) => {
    state.cloudLimit = Math.max(1, Math.min(CLOUD_LIMIT_MAX, Math.round(value)));
    cloudStepper.syncValue(state.cloudLimit);
  }, {
    step: CLOUD_LIMIT_STEP, whole: true, minimum: 1, maximum: CLOUD_LIMIT_MAX,
    label: "questions in this game", id: "cloud-limit",
  });
  const cloudEstimate = el("p", { class: "s-cloud-estimate", hidden: true });
  const cloudBox = el("div", { class: "s-cloud-box", hidden: true, role: "group", "aria-label": "Paid model" },
    el("p", { class: "s-cloud-title" }, el("span", {}, "Paid model: at most"), cloudStepper,
      el("span", {}, "questions in this game")),
    el("p", { class: "s-cloud-help" }, CLOUD_QUESTION_WORDS),
    cloudEstimate);
  const bottom = el("div", { class: "s-bottom" }, cloudBox, bar);

  root.appendChild(pageHead("New game"));
  root.appendChild(el("p", { class: "s-lead" }, "Everything is filled in already. Change what you like, then press Start."));
  root.appendChild(kindsBox);
  root.appendChild(topBox);
  root.appendChild(mainGrid);
  root.appendChild(moreBox);
  container.appendChild(root);
  document.body.appendChild(bottom); // fixed, so it lives outside #app

  const problemSpans = {}; // setting name -> the spans that show its problems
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

  // A setting with no effect for the present choices is hidden. What the person once chose there no longer
  // counts: it is sent as the preset has it, and never as more than the setting it hangs on.
  function hiddenValue(spec, raw) {
    const value = state.presets[state.preset]?.[spec.name] ?? spec.default;
    return spec.name === "public_messages_per_turn" ? Math.min(value, Number(raw.messages_per_turn)) : value;
  }

  function isVisible(spec, eff) {
    const values = eff || effectiveSettings();
    const v = (name) => values[name];
    if (spec.name === "domination_share") return v("win_mode") === "domination";
    if (spec.name === "round_limit") return v("win_mode") === "round_limit";
    if (spec.name === "escalation_every" || spec.name === "escalation_amount") return Number(v("escalation_start")) > 0;
    if (spec.name === "duel_handicap") return Number(v("players")) === 2;
    if (["secret_pacts", "stakes", "sweeteners", "offers_per_pact"].includes(spec.name)) return v("pacts") === true;
    if (spec.name === "max_stake") return v("pacts") === true && v("stakes") === true;
    if (["public_messages_per_turn", "message_length", "talk_question"].includes(spec.name)) return Number(v("messages_per_turn")) > 0;
    if (spec.name === "idle_turns" || spec.name === "effort_share") return v("black_death") === true;
    if (spec.name === "plague_first" || spec.name === "plague_growth") {
      return v("black_death") === true || Number(v("final_plague_round")) > 0;
    }
    return true;
  }

  function sentSettings() {
    const raw = effectiveSettings();
    const out = {};
    for (const spec of state.specs) out[spec.name] = isVisible(spec, raw) ? raw[spec.name] : hiddenValue(spec, raw);
    return out;
  }

  function checkChanges() {
    const raw = effectiveSettings();
    const changes = { ...state.changes };
    for (const spec of state.specs) {
      if (!isVisible(spec, raw)) changes[spec.name] = hiddenValue(spec, raw);
    }
    return changes;
  }

  function humanize(value) {
    const text = String(value || "").replace(/_/g, " ");
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : text;
  }

  function plainChoice(spec, value) {
    const words = CHOICE_WORDS[spec.name];
    return words && words[value] ? words[value] : humanize(value);
  }

  function choiceHelp(spec, value) {
    const helps = CHOICE_HELP[spec.name];
    return helps && helps[value] ? helps[value] : (spec.help || "");
  }

  function formatValue(spec, value) {
    if (spec.kind === "bool") return value ? "On" : "Off";
    if (spec.kind === "choice") return plainChoice(spec, value);
    if (spec.kind === "float") return `${Math.round(Number(value) * 100)}%`;
    if (ZERO_WORDS[spec.name] && value === 0) return ZERO_WORDS[spec.name];
    return String(value);
  }

  function persistSeats() {
    store.set(SEATS_KEY, state.seats.map((seat) => ({
      kind: seat.kind,
      open: seat.open,
      name: seat.name,
      bot: seat.bot,
      model_id: seat.model_id,
      effort: seat.effort,
      personality: seat.personality,
      personalityText: seat.personalityText,
      personName: seat.personName,
      more: seat.more,
    })));
  }

  const topSyncs = new Map();
  const controlSyncs = new Map();

  function setValue(name, value) {
    state.changes[name] = value;
    if (name === "win_mode") { // the way to win brings a number that works, instead of an error to repair
      if (value === "round_limit" && !(effective("round_limit") >= 1)) state.changes.round_limit = USUAL_ROUNDS;
      else if (value !== "round_limit" && state.changes.round_limit === USUAL_ROUNDS) delete state.changes.round_limit;
      controlSyncs.get("round_limit")?.(effective("round_limit"));
    }
    if (name === "players") {
      adjustSeats();
      renderTop();
      renderSeats();
    } else if (topSyncs.has(name)) {
      topSyncs.get(name)(value);
    } else {
      renderTop();
    }
    if (controlSyncs.has(name)) controlSyncs.get(name)(value);
    refreshSettingUI();
    soon("checks", refreshChecks);
    soon("world", () => refreshWorld());
  }

  function sameValue(a, b) {
    if (typeof a === "number" && typeof b === "number") return Math.abs(a - b) < 1e-9;
    return a === b;
  }

  // a saved map decides the world size: everybody needs at least 3 lands
  function playerCap() {
    if (!state.ownMap) return 6;
    return Math.max(2, Math.floor((state.ownMap.lands || []).length / 3));
  }

  // A number control with minus and plus buttons at least 44px tall.
  // Holding a button keeps counting; typing and Enter commit the typed value.
  function makeStepper(spec, value, onChange, opts) {
    const options = opts || {};
    const label = options.label || (spec && spec.label) || humanize(spec && spec.name);
    const percent = Boolean(options.percent);
    const step = options.step > 0 ? options.step : 1;
    const whole = Boolean(options.whole); // counts only, like the paid-model limit
    const min = percent ? 0 : (options.minimum !== undefined ? options.minimum
      : (spec && spec.minimum !== null && spec.minimum !== undefined ? spec.minimum : 0));
    const max = percent ? 100 : (options.maximum !== undefined ? options.maximum
      : (spec && spec.maximum !== null && spec.maximum !== undefined ? spec.maximum : 1000));
    const toShown = (v) => percent ? Math.round(Number(v) * 100) : Math.round(Number(v));
    const toValue = (shown) => {
      const n = percent ? Math.round(Number(shown)) / 100 : Number(shown);
      return whole ? Math.round(n) : n;
    };
    const input = el("input", {
      type: "number", inputmode: "numeric",
      min: String(min), max: String(max), step: String(step),
      value: String(toShown(value)), "aria-label": label,
    });
    if (options.id) input.id = options.id;
    let shownValue = toShown(value);
    const stepBy = (delta) => {
      const next = Number(input.value) + delta * step;
      onChange(toValue(Math.max(min, Math.min(max, next))));
    };
    const button = (delta, word) => {
      const btn = el("button", {
        type: "button", class: "s-step-btn", "aria-label": `${word} ${label}`,
      }, delta < 0 ? "−" : "+");
      let timer = null;
      let holding = false;
      const stop = () => { holding = false; if (timer) { clearTimeout(timer); clearInterval(timer); timer = null; } };
      btn.addEventListener("pointerdown", () => {
        timer = setTimeout(() => {
          holding = true;
          timer = setInterval(() => stepBy(delta), 70);
        }, 380);
      });
      btn.addEventListener("pointerup", stop);
      btn.addEventListener("pointerleave", stop);
      btn.addEventListener("pointercancel", stop);
      btn.addEventListener("click", () => { if (!holding) stepBy(delta); holding = false; });
      return btn;
    };
    input.addEventListener("change", () => {
      clearTimeout(typed);
      const raw = String(input.value).trim();
      const shown = Number(raw);
      if (raw === "" || !Number.isFinite(shown)) { input.value = String(shownValue); return; }
      onChange(toValue(shown));
    });
    let typed = null; // a number counts while it is typed, not only when the field is left
    input.addEventListener("input", () => {
      clearTimeout(typed);
      typed = setTimeout(() => {
        const shown = Number(input.value);
        if (input.isConnected && input.value.trim() !== "" && Number.isFinite(shown) && shown >= min && shown <= max && shown !== shownValue) onChange(toValue(shown));
      }, 500);
    });
    // the arrows move by one step, the way the buttons do, and not onto the browser's step grid
    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        stepBy(event.key === "ArrowUp" ? 1 : -1);
      }
    });
    const wrap = el("div", { class: "s-stepper" }, button(-1, "Decrease"), input, button(1, "Increase"));
    if (percent) wrap.appendChild(el("span", { class: "s-stepper-unit", "aria-hidden": "true" }, "%"));
    if (options.zeroWord) {
      const zeroBox = el("label", { class: "s-zero" },
        el("input", {
          type: "checkbox", class: "s-switch s-zero-switch",
          checked: toShown(value) === 0, "aria-label": `${label}: ${options.zeroWord}`,
          onchange: (event) => onChange(event.target.checked ? 0 : toValue(Math.max(min, 1))),
        }),
        options.zeroWord);
      wrap.appendChild(zeroBox);
    }
    const sync = (v) => {
      const shown = toShown(v);
      shownValue = shown;
      if (document.activeElement !== input || input.value !== String(shown)) input.value = String(shown);
      input.disabled = Boolean(options.zeroWord) && shown === 0;
      const minus = wrap.querySelector(".s-step-btn");
      if (minus) minus.disabled = shown <= min || input.disabled;
      const plus = wrap.querySelectorAll(".s-step-btn")[1];
      if (plus) plus.disabled = shown >= max || input.disabled;
      const zeroSwitch = wrap.querySelector(".s-zero-switch");
      if (zeroSwitch) zeroSwitch.checked = shown === 0;
    };
    sync(value);
    wrap.syncValue = sync;
    return wrap;
  }

  // -- the top row ---------------------------------------------------------

  function renderTop() {
    topSyncs.clear();
    clear(topBox);
    topBox.appendChild(stepHead(2, "How big, and how does it end?"));
    if (state.ownMap) {
      // a saved map has its own size: the size choice becomes its number of lands
      topBox.appendChild(el("div", { class: "stack stack--tight" },
        el("label", {}, "Map size"),
        el("p", { class: "s-help" }, `${(state.ownMap.lands || []).length} lands, from the map editor`)));
    } else {
      const sizeRow = el("div", { class: "row s-size-row", role: "group", "aria-label": "Map size" });
      const lands = effective("territories");
      const players = effective("players");
      for (const size of mapSizes(players)) {
        sizeRow.appendChild(el("button", {
          type: "button",
          class: `s-size${lands === size.lands ? " s-size--on" : ""}`,
          "aria-pressed": String(lands === size.lands),
          "aria-label": `${size.label}, ${size.lands} lands`,
          onclick: () => setLands(size.lands),
        }, size.label));
      }
      topBox.appendChild(el("div", { class: "stack stack--tight" },
        el("label", {}, "Map size"), sizeRow,
        el("p", { class: "s-help" }, `${lands} lands, about ${Math.floor(lands / players)} for each player.`
          + (lands / players < ENOUGH_LANDS ? " That is tight: somebody may be out in the first round." : "")),
        problemSpan("territories")));
    }

    const playersSelect = el("select", {
      "aria-label": "Number of players",
      onchange: (event) => syncPlayers(Number(event.target.value)),
    });
    for (let n = 2; n <= playerCap(); n += 1) playersSelect.appendChild(el("option", { value: String(n) }, String(n)));
    playersSelect.value = String(Math.min(effective("players"), playerCap()));
    topBox.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "Players"), playersSelect, problemSpan("players"),
      state.ownMap ? el("p", { class: "s-help" }, `This map has ${(state.ownMap.lands || []).length} lands, so at most ${Math.min(6, playerCap())} players.`) : null));

    const winSelect = el("select", {
      "aria-label": "How the game ends",
      onchange: (event) => setValue("win_mode", event.target.value),
    });
    for (const [value, label] of Object.entries(WIN_CHOICES)) winSelect.appendChild(el("option", { value }, label));
    winSelect.value = effective("win_mode");
    topBox.appendChild(el("div", { class: "stack stack--tight" },
      el("label", {}, "How the game ends"), winSelect, problemSpan("win_mode"),
      el("p", { class: "s-help" }, WIN_HELP[effective("win_mode")] || "")));

    if (effective("win_mode") === "domination") {
      const share = specOf("domination_share") || { name: "domination_share", label: "Share of the map to win by holding it" };
      const stepper = makeStepper(share, effective("domination_share"), (v) => setValue("domination_share", v),
        { percent: true, label: share.label || "Share of the map to win by holding it" });
      topSyncs.set("domination_share", stepper.syncValue);
      topBox.appendChild(el("div", { class: "stack stack--tight" },
        el("label", {}, share.label || "Share of the map to win by holding it"), stepper, problemSpan("domination_share"),
        el("p", { class: "s-help" }, "The share of the map to hold at the end of a round to win. Higher: harder to win this way.")));
    }
    if (effective("win_mode") === "round_limit") {
      const limit = specOf("round_limit") || { name: "round_limit", label: "Rounds before the best score wins", minimum: 0, maximum: 1000 };
      const stepper = makeStepper(limit, effective("round_limit"), (v) => setValue("round_limit", v));
      topSyncs.set("round_limit", stepper.syncValue);
      topBox.appendChild(el("div", { class: "stack stack--tight" },
        el("label", {}, limit.label || "Rounds before the best score wins"), stepper, problemSpan("round_limit"),
        el("p", { class: "s-help" }, "How many rounds the game lasts before the highest score wins. Higher: the game lasts longer.")));
    }
  }

  function problemSpan(name) {
    const span = el("p", { class: "s-problem", hidden: true });
    if (!problemSpans[name]) problemSpans[name] = [];
    problemSpans[name].push(span);
    return span;
  }

  /** What a seat's model is set to in the model book, unless this seat has a level of its own. */
  function modelEffort(seat) {
    return state.models.find((m) => m.id === seat.model_id)?.effort || state.thinking;
  }
  /** Lands and groups together: about five lands in a group, unless somebody chose the groups. */
  function followLands(lands) {
    const untouched = state.changes.regions === undefined || state.changes.regions === state.ownGroups;
    state.changes.territories = lands;
    if (untouched) {
      state.ownGroups = groupsFor(lands);
      state.changes.regions = state.ownGroups;
    }
    for (const name of ["territories", "regions"]) controlSyncs.get(name)?.(effective(name)); // their boxes under More settings
  }

  function setLands(lands) {
    followLands(lands);
    renderAll();
  }

  const sentAway = []; // seats a smaller number took away: they come back with a larger one

  function fillSeats(n) {
    while (state.seats.length > n) sentAway.push(state.seats.pop());
    while (state.seats.length < n) {
      const back = sentAway.pop();
      if (back && back.name && state.seats.some((seat) => seat.name === back.name)) back.name = tableName(state.seats);
      state.seats.push(back || { kind: "bot", bot: BOT_NAMES[(state.seats.length + 1) % BOT_NAMES.length], name: tableName(state.seats) });
    }
  }

  function syncPlayers(count) {
    const n = Math.max(2, Math.min(playerCap(), Math.round(count) || 2));
    const before = mapSizes(effective("players")).findIndex((size) => size.lands === effective("territories"));
    state.changes.players = n;
    if (!state.ownMap && before >= 0 && mapSizes(n)[before].lands !== effective("territories")) followLands(mapSizes(n)[before].lands);
    fillSeats(n);
    persistSeats();
    renderTop();
    renderSeats();
    refreshSettingUI();
    soon("checks", refreshChecks);
    soon("world", () => refreshWorld());
  }

  // -- the seats --------------------------------------------------------------

  function seatTitle(seat) {
    return String(seat.name || "").trim() || `Seat ${state.seats.indexOf(seat) + 1}`;
  }

  function renderSeats() {
    clear(seatsBox);
    seatsBox.appendChild(stepHead(3, "Who plays?"));
    const list = el("div", { class: "s-seats stack stack--tight" });
    state.seats.forEach((seat, i) => list.appendChild(seatRow(seat, i)));
    seatsBox.appendChild(list);
    seatsBox.appendChild(el("div", { class: "row" },
      el("button", {
        type: "button",
        class: "quiet small",
        onclick: () => {
          if (state.seats.length < playerCap()) syncPlayers(state.seats.length + 1); // a seat taken away before comes back
        },
        disabled: state.seats.length >= playerCap(),
      }, "Add a seat"),
      el("span", { class: "s-help" }, "Two to six seats."),
    ));
    renderCloud();
  }

  function seatRow(seat, index) {
    const row = el("div", { class: "s-seat-row", "aria-label": `Seat ${index + 1}` });
    row.appendChild(el("span", { class: `s-seat-mark seat-${index}`, "aria-hidden": "true" },
      MARKS[index % MARKS.length]));

    const who = el("select", {
      "aria-label": `Seat ${index + 1}: who sits here`,
      onchange: (event) => changeKind(seat, event.target.value),
    });
    for (const option of WHO_OPTIONS) who.appendChild(el("option", { value: option.value }, option.label));
    who.value = seat.kind === "person" && seat.open ? "friend" : seat.kind;
    row.appendChild(who);

    const nameInput = el("input", {
      type: "text",
      maxlength: 100,
      value: seat.name || "",
      placeholder: seat.open ? "Your friend chooses this later" : "Name at the table",
      "aria-label": `Seat ${index + 1}: name at the table`,
      onfocus: (event) => { const field = event.target; requestAnimationFrame(() => { if (document.activeElement === field) field.select(); }); }, // typing replaces the name
      oninput: (event) => {
        seat.name = event.target.value;
        persistSeats();
        renderStart();
      },
    });
    row.appendChild(nameInput);

    if (seat.kind === "llm") {
      if (state.models.length) {
        const modelSelect = el("select", {
          "aria-label": `Seat ${index + 1}: which model`,
          onchange: (event) => {
            seat.model_id = event.target.value;
            if (seat.model_id) delete seat.gone;
            persistSeats();
            renderStart();
            renderCloud();
            soon("checks", refreshChecks);
          },
        });
        for (const model of state.models) {
          modelSelect.appendChild(el("option", { value: model.id }, `${modelLabel(model, state.models)} (${seat.effort || model.effort || state.thinking})`));
        }
        if (seat.gone || (seat.model_id && !state.models.some((m) => m.id === seat.model_id))) { // it was removed meanwhile: the person chooses again, not the page
          modelSelect.prepend(el("option", { value: "" }, "Choose a model"));
          modelSelect.value = "";
          seat.model_id = "";
          seat.gone = true;
        } else {
          modelSelect.value = seat.model_id || state.models[0].id;
          seat.model_id = modelSelect.value;
        }
        row.appendChild(modelSelect);
      } else {
        row.appendChild(el("button", {
          type: "button",
          class: "quiet small",
          onclick: () => addModelDialog(() => {
            api.models().then((book) => {
              state.models = (book && book.models) || [];
              renderSeats();
              renderStart();
            }).catch(() => toast("The model book could not be read.", "error"));
          }),
        }, "Add a model"));
      }
      row.appendChild(el("button", {
        type: "button",
        class: "quiet small s-seat-more",
        "aria-expanded": String(Boolean(seat.more)),
        onclick: () => {
          seat.more = !seat.more;
          persistSeats();
          renderSeats();
        },
      }, seat.more ? "Less" : "More"));
    }

    if (seat.kind === "bot") {
      const botSelect = el("select", {
        "aria-label": `Seat ${index + 1}: how this bot plays`,
        onchange: (event) => {
          seat.bot = event.target.value;
          persistSeats();
        },
      });
      for (const [bot, how] of Object.entries(BOT_WAYS)) botSelect.appendChild(el("option", { value: bot }, how));
      botSelect.value = seat.bot;
      botSelect.classList.add("s-seat-second");
      row.appendChild(botSelect);
    }

    if (state.seats.length > 2) {
      row.appendChild(el("button", {
        type: "button",
        class: "quiet small s-seat-remove",
        title: "Remove this seat",
        "aria-label": `Seat ${index + 1}: remove`,
        onclick: () => {
          state.seats.splice(index, 1);
          syncPlayers(state.seats.length);
        },
      }, "×"));
    }

    if (seat.kind === "llm" && seat.more) {
      const extra = el("div", { class: "s-seat-extra stack stack--tight" });
      const effort = el("select", {
        "aria-label": `Seat ${index + 1}: thinking level`,
        onchange: (event) => {
          seat.effort = event.target.value;
          persistSeats();
          renderSeats();
        },
      });
      effort.appendChild(el("option", { value: "" }, `As the model is set (${modelEffort(seat)})`));
      for (const level of EFFORT_LEVELS) effort.appendChild(el("option", { value: level }, level));
      effort.value = seat.effort || "";
      extra.appendChild(el("label", { class: "s-seat-extra-label" }, "Thinking level"));
      extra.appendChild(effort);

      const personality = el("select", {
        "aria-label": `Seat ${index + 1}: personality`,
        onchange: (event) => {
          seat.personality = event.target.value;
          persistSeats();
          renderSeats();
        },
      });
      for (const choice of PERSONALITIES) personality.appendChild(el("option", { value: choice }, choice));
      personality.value = seat.personality || "None";
      extra.appendChild(el("label", { class: "s-seat-extra-label" }, "Personality"));
      extra.appendChild(personality);
      extra.appendChild(el("p", { class: "s-help" },
        "None lets the AI play as itself. Random picks one of the list when the game is created."));
      if (personality.value === "Own words") {
        const words = el("input", {
          type: "text",
          maxlength: 100,
          value: seat.personalityText || "",
          placeholder: "Describe the character in a few words",
          "aria-label": `Seat ${index + 1}: personality in your own words`,
          oninput: (event) => {
            seat.personalityText = event.target.value;
            persistSeats();
          },
        });
        extra.appendChild(words);
      }
      row.appendChild(extra);
    }
    return row;
  }

  function changeKind(seat, kind) {
    const own = seat.kind === "me" || seat.kind === "person"; // a person takes the name along
    if (own && kind !== "me" && kind !== "friend") seat.personName = seat.name; // and finds it again when coming back
    if (kind === "me" || kind === "friend") {
      const open = kind === "friend";
      seat.kind = "person";
      seat.open = open;
      if (!own && seat.personName) seat.name = seat.personName;
      if (!seat.name) seat.name = open ? "" : savedName();
    } else if (kind === "llm") {
      seat.kind = "llm";
      delete seat.open;
      seat.model_id = seat.model_id || (state.models.length ? state.models[0].id : "");
      seat.name = own ? tableName(state.seats) : seat.name || tableName(state.seats);
    } else {
      seat.kind = "bot";
      delete seat.open;
      seat.bot = seat.bot || "greedy";
      seat.name = own ? tableName(state.seats) : seat.name || tableName(state.seats);
    }
    persistSeats();
    renderSeats();
    soon("checks", refreshChecks);
  }

  // -- the world ---------------------------------------------------------------

  function renderWorld() {
    clear(worldBox);
    worldBox.appendChild(el("div", { class: "row s-world-head" }, stepHead(4, "Which world?"),
      state.ownMap ? null : el("button", { type: "button", class: "small", onclick: () => refreshWorld(undefined) }, "Another world")));

    const choice = el("select", {
      "aria-label": "Which world",
      onchange: (event) => {
        state.ownMap = state.maps.find((m) => m.id === event.target.value) || null;
        adjustSeats();
        renderTop();
        renderWorld();
        soon("checks", refreshChecks);
        soon("world", () => refreshWorld());
      },
    });
    choice.appendChild(el("option", { value: "" }, "Random world"));
    for (const m of state.maps) {
      choice.appendChild(el("option", { value: m.id }, `${m.name}, ${(m.lands || []).length} lands`));
    }
    choice.value = state.ownMap ? state.ownMap.id : "";
    if (state.maps.length) worldBox.appendChild(choice); // a list with one entry is no choice

    const drawBox = el("div", { class: "s-world-draw", "aria-label": "A preview of the world" });
    worldBox.appendChild(drawBox);

    if (!state.ownMap) {
      const codeInput = el("input", {
        type: "text",
        class: "mono s-world-code",
        value: state.badCode || state.code || "",
        "aria-label": "World code",
        placeholder: "Paste a world code",
        onchange: (event) => refreshWorld(String(event.target.value).trim() || undefined),
      });
      worldBox.appendChild(el("div", { class: "row s-world-code-row" },
        el("label", { class: "s-world-code-label" }, "Code"),
        codeInput,
      ));
    }

    if (state.worldError) {
      drawBox.appendChild(el("p", { class: "s-problem" }, state.worldError));
      return;
    }
    if (!state.world) {
      drawBox.appendChild(el("p", { class: "s-help" }, "Drawing the world…"));
      return;
    }
    drawWorld(drawBox, state.world);
  }

  async function drawWorld(drawBox, world) {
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
        mod.createMap(drawBox, world);
        return;
      }
    } catch {
      state.mapProbe = false;
    }
    drawBox.appendChild(el("p", { class: "s-help" },
      "The map drawing is not ready on this server yet. The world code below still works."));
  }

  function refreshWorld(code) {
    state.worldLoad = loadWorld(code);
    return state.worldLoad;
  }

  async function loadWorld(code) {
    const gen = ++worldGen;
    try {
      const data = state.ownMap
        ? await api.previewMap(sentSettings(), {
          name: state.ownMap.name,
          lands: state.ownMap.lands,
          regions: state.ownMap.regions,
          sea: state.ownMap.sea,
        })
        : await api.world(sentSettings(), code);
      if (gen !== worldGen) return;
      state.world = data.world;
      state.code = data.code;
      state.worldError = "";
      state.badCode = "";
    } catch (error) {
      if (gen !== worldGen) return;
      state.worldError = plainProblem(error.message);
      state.badCode = !state.ownMap && code && code !== state.code ? code : "";
    }
    renderWorld();
    renderStart();
  }

  // -- more settings -------------------------------------------------------------

  const rowHolders = new Map(); // name -> {row, badge, reset, control}
  const groupHolders = []; // {details, line, badge, specs}

  /** What kind of game: the first question, everything below follows it and can be changed. */
  function renderKinds() {
    clear(kindsBox);
    kindsBox.appendChild(stepHead(1, "What kind of game?"));
    for (const key of Object.keys(PRESET_LABELS).filter((name) => state.presets[name])) {
      kindsBox.appendChild(el("button", {
        type: "button",
        class: `s-preset${state.preset === key ? " s-preset--on" : ""}`,
        "aria-label": PRESET_LABELS[key],
        "aria-pressed": String(state.preset === key),
        onclick: () => {
          state.preset = key;
          state.changes = {};
          renderAll();
        },
      }, el("span", { class: "s-preset-name" }, PRESET_LABELS[key]), el("span", { class: "s-preset-words" }, PRESET_WORDS[key])));
    }
  }

  function renderMore() {
    clear(moreBody);
    rowHolders.clear();
    groupHolders.length = 0;
    controlSyncs.clear();

    const presetRow = el("div", { class: "row" });
    presetRow.appendChild(el("button", {
      type: "button", class: "quiet",
      onclick: () => {
        state.preset = "standard";
        state.changes = {};
        renderAll();
      },
    }, "Reset everything"));
    moreBody.appendChild(presetRow);

    const search = el("input", {
      type: "search",
      value: state.search,
      placeholder: "Search settings",
      "aria-label": "Search settings",
      oninput: (event) => {
        state.search = event.target.value;
        if (state.search.trim()) {
          for (const group of groupHolders) group.details.open = true;
        }
        applySearch();
      },
    });
    moreBody.appendChild(search);

    const order = [];
    const byGroup = {};
    for (const spec of state.specs) {
      if (TOP_ONLY.has(spec.name)) continue;
      if (!byGroup[spec.group]) {
        byGroup[spec.group] = [];
        order.push(spec.group);
      }
      byGroup[spec.group].push(spec);
    }
    for (const group of order) {
      const details = el("details", { class: "s-group s-setting-group", dataset: { group } });
      const line = el("span", { class: "s-group-line" }, "");
      const badge = el("span", { class: "s-group-changes", hidden: true }, "");
      const summary = el("summary", {}, el("span", { class: "s-group-title" }, GROUP_LABELS[group] || group), line, badge);
      details.appendChild(summary);
      const body = el("div", { class: "stack stack--tight s-group-body" });
      for (const spec of byGroup[group]) body.appendChild(settingRow(spec));
      details.appendChild(body);
      details.addEventListener("toggle", () => {
        if (details.open && !state.search.trim()) {
          for (const other of groupHolders) {
            if (other.details !== details && other.details.open) other.details.open = false;
          }
        }
      });
      moreBody.appendChild(details);
      groupHolders.push({ details, line, badge, specs: byGroup[group] });
    }
    refreshSettingUI();
  }

  function searchText(spec) {
    const parts = [spec.name, spec.label || "", spec.help || "", spec.group, OLD_LABELS[spec.name] || ""];
    if (Array.isArray(spec.choices)) {
      for (const choice of spec.choices) parts.push(choice, plainChoice(spec, choice));
    }
    return parts.join(" ").toLowerCase();
  }

  function applySearch() {
    const query = state.search.trim().toLowerCase();
    for (const group of groupHolders) {
      let shown = 0;
      for (const spec of group.specs) {
        const holder = rowHolders.get(spec.name);
        if (!holder) continue;
        const hit = !query || holder.row.dataset.search.includes(query);
        const visible = hit && holder.row.dataset.depHidden !== "true";
        holder.row.hidden = !visible;
        if (visible) shown += 1;
      }
      group.details.hidden = shown === 0;
    }
  }

  function groupSummary(group, visibleSpecs) {
    const v = (name) => effective(name);
    if (group === "Black Death") {
      const parts = [];
      if (v("black_death")) parts.push(`On, after ${v("idle_turns")} idle turns`);
      else parts.push("Off");
      parts.push(Number(v("final_plague_round")) > 0 ? `Final Plague in round ${v("final_plague_round")}` : "no Final Plague");
      return parts.join(", ");
    }
    if (group === "Ending") {
      return { last_standing: "Last one standing wins", round_limit: `Ends after ${v("round_limit")} rounds`,
        domination: `${Math.round(v("domination_share") * 100)}% of the map wins` }[v("win_mode")] + `, interviews ${v("interviews") ? "on" : "off"}`;
    }
    if (group === "World") {
      return `${v("territories")} lands, ${v("regions")} groups, ${plainChoice(specOf("shape") || { name: "shape" }, v("shape"))}, fog ${v("fog") ? "on" : "off"}`;
    }
    if (group === "Armies") {
      return `${v("start_armies")} armies on each land, ${v("start_pool")} to place, at least ${v("min_reinforcement")} new armies each round`;
    }
    if (group === "Combat") {
      return `${v("attack_dice")} dice for the attacker, ${v("defend_dice")} for the defender`;
    }
    if (group === "Politics") {
      return v("pacts")
        ? `Pacts on, ${v("messages_per_turn")} messages in a turn`
        : `Pacts off, ${v("messages_per_turn")} messages in a turn`;
    }
    const shown = visibleSpecs.filter((spec) => spec.name !== "players");
    return shown.slice(0, 3).map((spec) => `${spec.label || humanize(spec.name)}: ${formatValue(spec, effective(spec.name))}`).join(", ");
  }

  function refreshSettingUI() {
    summaryBox.textContent = gameInWords();
    if (!groupHolders.length) return;
    const raw = effectiveSettings();
    for (const group of groupHolders) {
      const visibleSpecs = group.specs.filter((spec) => isVisible(spec, raw));
      for (const spec of group.specs) {
        const holder = rowHolders.get(spec.name);
        if (!holder) continue;
        const visible = isVisible(spec, raw);
        holder.row.dataset.depHidden = String(!visible);
        const changed = visible && !sameValue(effective(spec.name), spec.default);
        holder.badge.hidden = !changed;
        holder.reset.hidden = !changed;
      }
      const changedCount = visibleSpecs.filter((spec) => !sameValue(effective(spec.name), spec.default)).length;
      group.line.textContent = visibleSpecs.length ? groupSummary(group.name || group.details.dataset.group, visibleSpecs) : "";
      group.badge.hidden = changedCount === 0;
      group.badge.textContent = changedCount === 1 ? "1 changed" : `${changedCount} changed`;
      group.badge.setAttribute("aria-label", `${changedCount} setting${changedCount === 1 ? "" : "s"} changed from the default`);
    }
    applySearch();
  }

  function updateBadges() {
    refreshSettingUI();
  }

  function settingRow(spec) {
    const value = effective(spec.name);
    const id = `s-set-${spec.name}`;
    const row = el("div", { class: "s-setting", dataset: { setting: spec.name, search: searchText(spec) } });
    const control = controlFor(spec, value, id);
    const label = el("label", { for: id, class: "s-setting-label" }, spec.label || humanize(spec.name));
    row.appendChild(label);
    row.appendChild(control);
    if (spec.help) row.appendChild(el("p", { class: "s-help", id: `${id}-help` }, String(spec.help)));
    if (spec.kind === "choice") row.appendChild(el("p", { class: "s-help s-choice-help" }, choiceHelp(spec, value)));
    const badge = el("span", { class: "s-changed-badge", hidden: true }, "Changed");
    const reset = el("button", {
      type: "button", class: "quiet small", hidden: true,
      onclick: () => setValue(spec.name, spec.default),
    }, "Back to default");
    row.appendChild(el("div", { class: "row s-setting-actions" }, badge, reset));
    row.appendChild(problemSpan(spec.name));
    rowHolders.set(spec.name, { row, badge, reset, control });
    if (control.syncValue) controlSyncs.set(spec.name, control.syncValue);
    return row;
  }

  function controlFor(spec, value, id) {
    const label = spec.label || humanize(spec.name);
    if (spec.kind === "bool") {
      const stateText = el("span", { class: "s-switch-text" }, value ? "On" : "Off");
      const input = el("input", {
        type: "checkbox", class: "s-switch", id, checked: Boolean(value),
        "aria-label": label, "aria-describedby": `${id}-help`,
        onchange: (event) => setValue(spec.name, event.target.checked),
      });
      const wrap = el("div", { class: "s-switch-row" }, input, stateText);
      wrap.syncValue = (v) => { input.checked = Boolean(v); stateText.textContent = v ? "On" : "Off"; };
      return wrap;
    }
    if (spec.kind === "choice") {
      const select = el("select", {
        id, "aria-label": label, "aria-describedby": `${id}-help`,
        onchange: (event) => setValue(spec.name, event.target.value),
      });
      for (const choice of spec.choices || []) {
        select.appendChild(el("option", { value: choice }, plainChoice(spec, choice)));
      }
      select.value = String(value);
      const sync = (v) => {
        select.value = String(v);
        const help = rowHolders.get(spec.name)?.row?.querySelector(".s-choice-help");
        if (help) help.textContent = choiceHelp(spec, v);
      };
      sync(value);
      select.syncValue = sync;
      return select;
    }
    if (spec.kind === "float") {
      return makeStepper(spec, value, (v) => setValue(spec.name, v), { percent: true, id });
    }
    const stepper = makeStepper(spec, value, (v) => setValue(spec.name, v),
      ZERO_WORDS[spec.name] ? { zeroWord: ZERO_WORDS[spec.name], id } : { id });
    return stepper;
  }

  // -- estimate, problems, start ----------------------------------------------------

  function seatPayload() {
    return state.seats.map((seat) => {
      const item = { name: seatTitle(seat), kind: seat.kind === "me" || seat.kind === "friend" ? "person" : seat.kind };
      if (seat.kind === "llm") {
        item.seconds = modelSeconds(seat.model_id); // the server prefers what it measured in games
        if (seat.model_id) item.model_id = seat.model_id;
        if (seat.effort) item.effort = seat.effort;
      }
      return item;
    });
  }

  function refreshChecks() {
    const mine = askServer(() => state.check === mine);
    state.check = mine;
    return mine;
  }

  async function askServer(isNewest) {
    let problems = [];
    let estimate = null;
    try {
      const data = await api.checkSettings({ preset: state.preset, changes: checkChanges() }, seatPayload());
      problems = Array.isArray(data.problems) ? data.problems : [];
      estimate = data.estimate || null;
    } catch (error) {
      problems = [error.message];
    }
    if (!isNewest()) return; // the settings have changed since
    state.problems = problems;
    state.estimate = estimate;
    state.checked = true;
    renderProblems();
    renderCloud();
    renderEstimate();
    renderStart();
  }

  function problemMatches(name, problem) {
    const pattern = new RegExp(`(^|[^a-z_])${name}([^a-z_]|$)`);
    return pattern.test(problem);
  }

  /** The server's words for somebody who never saw a setting's inner name; several problems, several sentences. */
  function plainProblem(text) {
    return String(text).replace(/^(invalid settings \([^)]*\)|the settings have problems):\s*/i, "")
      .split("; ").map(plainSentence).join(" ");
  }

  function plainSentence(text) {
    let out = text
      .replace(/^too many players for the map: (\d+) players need at least 3 territories each \((\d+)\), but the map has (\d+)/,
        "$1 players need at least $2 lands, 3 each, but the map has $3")
      .replace(/^(a map\b.*?)\bterritories, got\b/, "$1lands, not")
      .replace(/, got (\S+)$/, ", not $1");
    const names = state.specs.map((spec) => spec.name).sort((a, b) => b.length - a.length);
    for (const name of names) {
      const spec = specOf(name);
      if (spec && spec.label) out = out.replaceAll(name, spec.label);
    }
    for (const [value, label] of Object.entries(WIN_LABELS)) out = out.replaceAll(value, label);
    for (const [value, label] of Object.entries(SHAPE_WORDS)) out = out.replaceAll(value, label);
    return capFirst(out).replace(/([^.!?])$/, "$1.");
  }

  function renderProblems() {
    const unmatched = [];
    for (const name of Object.keys(problemSpans)) {
      problemSpans[name] = problemSpans[name].filter((span) => span.isConnected);
      const mine = state.problems.filter((p) => problemMatches(name, String(p)));
      for (const span of problemSpans[name]) {
        span.textContent = mine.map(plainProblem).join(" ");
        span.hidden = mine.length === 0;
      }
    }
    for (const problem of state.problems) {
      const text = String(problem);
      const owned = state.specs.some((spec) => problemMatches(spec.name, text));
      if (!owned) unmatched.push(plainProblem(text));
    }
    state.unmatched = unmatched;
  }

  // the seats of this game that are paid models, with their place at the table
  function isCloudModel(modelId) {
    const model = state.models.find((entry) => entry.id === modelId);
    return Boolean(model && model.cloud);
  }

  function cloudSeats() {
    return state.seats
      .map((seat, index) => ({ seat, index }))
      .filter((entry) => entry.seat.kind === "llm" && isCloudModel(entry.seat.model_id));
  }

  // the line next to Start: which seats are paid models, so the limit is not a surprise
  function cloudSummary() {
    const paid = cloudSeats();
    if (!paid.length) return "";
    const names = paid.map(({ seat, index }) => {
      const model = state.models.find((entry) => entry.id === seat.model_id);
      return `${(model && model.name) || "a paid model"} (seat ${index + 1})`;
    });
    return ` Paid models: ${names.join(", ")}.`;
  }

  // the settings only give a round count when the way to win is a round limit
  function cloudEstimateText() {
    if (effective("win_mode") !== "round_limit") return "";
    const rounds = Number(effective("round_limit"));
    if (!Number.isInteger(rounds) || rounds < 1) return "";
    const paid = cloudSeats().length;
    if (!paid) return "";
    return `About ${rounds * paid * 3} to ${rounds * paid * 12} questions for this game: `
      + `${rounds} ${rounds === 1 ? "round" : "rounds"}, ${paid} paid ${paid === 1 ? "seat" : "seats"}, `
      + "about 3 to 12 questions per turn.";
  }

  // the box appears only while a seat is a paid model; nothing is sent without it
  function renderCloud() {
    const paid = cloudSeats().length;
    cloudBox.hidden = paid === 0;
    document.body.classList.toggle("has-cloud-box", paid > 0);
    const text = paid ? cloudEstimateText() : "";
    cloudEstimate.textContent = text;
    cloudEstimate.hidden = !text;
  }

  /** The game as it is set now, in one line that is always in sight. */
  function gameInWords() {
    if (effective("win_mode") === undefined) return ""; // the settings are still on their way
    const lands = state.ownMap ? (state.ownMap.lands || []).length : effective("territories");
    const ending = { last_standing: "last one standing wins", round_limit: `ends after ${effective("round_limit")} rounds`,
      domination: `${Math.round(effective("domination_share") * 100)}% of the map wins` }[effective("win_mode")];
    return [`${state.seats.length} players`, `${lands} lands`, ending, `Black Death ${effective("black_death") ? "on" : "off"}`,
      `pacts ${effective("pacts") ? "on" : "off"}`].filter(Boolean).join(" · ");
  }

  function renderEstimate() {
    const hasAi = state.seats.some((seat) => seat.kind === "llm");
    if (!hasAi) {
      estimateBox.textContent = "As fast as you play." + cloudSummary();
      return;
    }
    const estimate = state.estimate;
    if (!estimate) {
      estimateBox.textContent = "The server has no time estimate for these settings." + cloudSummary();
      return;
    }
    const slowest = estimate.slowest ? ` Slowest: ${estimate.slowest}.` : "";
    // say what the number rests on: earlier games, a test, or nothing yet
    const measured = Array.isArray(estimate.measured) ? estimate.measured : [];
    const ai = state.seats.map((seat, index) => ({ seat, index })).filter(({ seat }) => seat.kind === "llm");
    const unknown = ai.filter(({ seat, index }) => !measured.includes(index) && !knowsSeconds(seat.model_id));
    const basis = unknown.length > 0 ? " Only a guess: not every AI has answered here before."
      : ai.every(({ index }) => measured.includes(index)) ? " Measured in earlier games." : "";
    estimateBox.textContent = `${capFirst(duration(estimate.expected))}.${slowest}${basis}${cloudSummary()}`;
  }

  function missingThings() {
    const missing = [...(state.unmatched || [])];
    const marked = state.problems.length - missing.length; // shown at their settings: the server would refuse them
    if (marked > 0) missing.push(marked === 1 ? "One setting does not fit yet; it is marked." : `${marked} settings do not fit yet; they are marked.`);
    if (state.badCode) missing.push("This world code does not work: correct it, or press Another world.");
    state.seats.forEach((seat, i) => {
      if ((seat.kind === "me" || seat.kind === "friend" || (seat.kind === "person" && !seat.open)) && !cleanName(seat.name)) {
        missing.push(`Seat ${i + 1} needs a name.`);
      }
      if (seat.kind === "llm" && !state.models.some((m) => m.id === seat.model_id)) {
        missing.push(`Seat ${i + 1}: choose a model for the AI.`);
      }
    });
    return missing;
  }

  /** The marks at settings that do not fit now; the same setting can stand on the page twice. */
  function problemMarks() {
    return Object.values(problemSpans).flat().filter((span) => span.isConnected && !span.hidden);
  }

  /** Open whatever is folded around the first marked setting and put the cursor into it. */
  function goToProblem() {
    if (state.search.trim()) {
      const search = moreBody.querySelector("input[type=search]");
      if (search) {
        search.value = "";
        search.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
    const marks = problemMarks();
    const mark = marks.find((span) => span.closest(".s-setting")) || marks[0]; // there it can be changed
    if (!mark) return;
    for (let box = mark.closest("details"); box; box = box.parentElement?.closest("details")) box.open = true;
    const row = mark.closest(".s-setting") || mark.parentElement;
    row.scrollIntoView({ block: "center" });
    (row.querySelector("input, select, textarea") || row.querySelector("button:not(:disabled)"))?.focus({ preventScroll: true });
  }

  function renderStart() {
    summaryBox.textContent = gameInWords();
    const missing = missingThings();
    clear(missingBox);
    showProblem.hidden = problemMarks().length === 0;
    if (missing.length) {
      missingBox.textContent = `Before starting: ${missing.join(" ")}`;
    }
    startButton.disabled = missing.length > 0 || !state.checked || state.creating; // not while checking: the click would get lost
    startButton.textContent = state.creating ? "Starting…" : "Start";
  }

  function personalityFor(seat) {
    const value = seat.personality || "None";
    if (value === "None") return null;
    if (value === "Random") return PERSONALITY_LIST[Math.floor(Math.random() * PERSONALITY_LIST.length)];
    if (value === "Own words") return String(seat.personalityText || "").trim() || null;
    return value;
  }

  /** The models as they are now: one may have been removed in another window since this page was opened. */
  async function lookAtModels() {
    if (!state.seats.some((seat) => seat.kind === "llm")) return;
    const book = await api.models().catch(() => null);
    if (!book || !Array.isArray(book.models)) return; // the server will say what is wrong
    state.models = book.models;
    let lost = false;
    for (const seat of state.seats) {
      if (seat.kind !== "llm" || !seat.model_id || state.models.some((m) => m.id === seat.model_id)) continue;
      seat.gone = true;
      seat.model_id = "";
      lost = true;
    }
    if (lost) renderSeats();
  }

  async function startGame() {
    if (state.creating) return;
    const here = () => root.isConnected; // the same page, not only the same address
    state.creating = true;
    renderStart();
    await lookAtModels();
    await settled(); // something changed just before the click: the server looks at it first
    if (missingThings().length) {
      state.creating = false;
      renderStart();
      goToProblem();
      return;
    }
    try {
      const seats = state.seats.map((seat) => ({ ...seat })); // the table as it is now: it can still be changed while the server works
      const openIndices = [];
      seats.forEach((seat, i) => {
        if (seat.kind === "person" && seat.open) openIndices.push(i);
      });
      const seatSpecs = seats.map((seat) => {
        if (seat.kind === "person" || seat.kind === "me") return { kind: "person", name: String(seat.name).trim() };
        if (seat.kind === "llm") {
          const spec = { kind: "llm", name: seat.name || tableName(seats), model_id: seat.model_id };
          if (seat.effort) spec.effort = seat.effort;
          const personality = personalityFor(seat);
          if (personality) spec.personality = personality;
          return spec;
        }
        return { kind: "bot", bot: seat.bot, name: seat.name || tableName(seats) };
      });
      const body = { settings: sentSettings(), seats: seatSpecs, open_minds: false };
      if (openIndices.length) body.open_seats = openIndices;
      if (cloudSeats().length) body.cloud_requests = state.cloudLimit;
      if (state.ownMap) {
        // the drawn map itself decides the world; no world code goes with it
        body.map = {
          name: state.ownMap.name,
          lands: state.ownMap.lands,
          regions: state.ownMap.regions,
          sea: state.ownMap.sea,
        };
      } else if (state.code) {
        body.world_code = state.code;
      }

      const created = await api.createGame(body);
      const mySeat = seats.findIndex((s) => s.kind === "me" || (s.kind === "person" && !s.open));
      tokens.save(created.id, {
        seat: mySeat >= 0 ? mySeat : null,
        token: mySeat >= 0 && created.seat_tokens[String(mySeat)] ? created.seat_tokens[String(mySeat)] : null,
        host: created.host_token,
      });
      state.creating = false;
      draft = null;
      left = true;
      if (openIndices.length && here()) await roomDialog(created);
      await enterGame(created.id, seats, here);
    } catch (error) {
      state.creating = false;
      toast(error.message, "error");
      renderStart();
    }
  }

  // -- boot ---------------------------------------------------------------------------

  function adjustSeats() {
    const wanted = Math.max(2, Math.min(playerCap(), Number(effective("players")) || 2));
    fillSeats(wanted);
    state.changes.players = state.seats.length; // the seats and the setting must agree
  }

  function renderAll() {
    renderKinds();
    adjustSeats();
    renderTop();
    renderSeats();
    renderWorld();
    renderMore();
    renderStart();
    refreshChecks();
    refreshWorld();
  }

  async function boot() {
    try {
      // the editor hands over a drawn map by id; read it once and use it
      const pendingId = store.get("pactbreaker.map", null);
      if (pendingId) {
        state.pendingMapId = pendingId;
        // the handoff is cleared shortly after, so a reload does not pick it up again
        setTimeout(() => store.set("pactbreaker.map", null), 900);
      }
      const [settingsData, modelsData, mapsData] = await Promise.all([
        api.settings(),
        api.models().catch(() => ({ models: [] })),
        api.maps().catch(() => ({ maps: [] })),
      ]);
      state.specs = settingsData.specs || [];
      state.presets = settingsData.presets || {};
      state.models = modelsData.models || [];
      state.maps = mapsData.maps || [];
      state.ownMap = state.maps.find((m) => m.id === pendingId) || null;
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
      store.set("pactbreaker.map", null);
      if (!left) {
        draft = state.ownMap ? null : { preset: state.preset, changes: { ...state.changes } };
        persistSeats();
      }
      for (const { timer } of timers.values()) clearTimeout(timer);
      timers.clear();
      bar.remove();
    },
  };
}

// --- the AI model book (#/models) ------------------------------------------------

function modelsScreen(container) {
  loadCss("start.css");
  if (hostOnly(container, admin.has(), HOST_THINGS)) return { destroy() {} };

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
    root.appendChild(pageHead("AI models"));
    root.appendChild(el("p", { class: "s-help" },
      "AI models are the minds your AI players play with."));
    root.appendChild(el("p", { class: "row" },
      el("a", { class: "btn", href: "#/speech" }, "Spoken messages")));

    const list = el("div", { class: "grid s-model-list" });
    for (const model of models) list.appendChild(modelCard(model, refresh));
    if (!models.length) {
      list.appendChild(el("p", { class: "s-help" }, "No models yet. Add one below. A local model on your own computer, or a cloud service."));
    }
    root.appendChild(list);
    root.appendChild(addModelForm(refresh));
  }

  refresh();
  return { destroy() {} };
}

const cardUpdates = new Map(); // model id -> how to refresh its card now on the page

function modelCard(model, refresh) {
  const card = el("div", { class: "panel stack stack--tight s-model-card" });
  const titleRow = el("div", { class: "row row--between" },
    el("h2", { class: "s-model-name" }, String(model.name || model.id)),
    stateChip(model),
  );
  card.appendChild(titleRow);
  card.appendChild(el("p", { class: "s-help" },
    `${model.cloud ? "Cloud service" : "On your own computer or network"}. Thinking level: ${model.effort || "xhigh"}.`));
  card.appendChild(el("p", { class: "mono s-help" }, String(model.url || "")));
  card.appendChild(el("p", { class: "s-help" }, `Model: ${String(model.model || "")}`));

  const tested = el("p", { class: "s-help s-model-tested" }, testWords(model.id));
  card.appendChild(tested);

  // A finished test refreshes this card only: rebuilding the whole book would
  // wipe an Add-a-model form the person is half way through filling in.
  function updateCard() {
    clear(titleRow);
    titleRow.appendChild(el("h2", { class: "s-model-name" }, String(model.name || model.id)));
    titleRow.appendChild(stateChip(model));
    tested.textContent = testWords(model.id);
    testButton.disabled = false;
    testButton.textContent = "Test";
  }
  cardUpdates.set(model.id, updateCard);

  const testButton = el("button", {
    type: "button",
    onclick: async () => {
      testing.add(model.id);
      showTesting();
      try {
        const result = await api.testModel(model.id);
        saveTest(model.id, result);
        toast(`Test done: ${result.verdict}.`, result.verdict === "ready" ? "good" : "error");
      } catch (error) {
        toast(error.message, "error");
      }
      testing.delete(model.id);
      cardUpdates.get(model.id)?.(); // the card on the page now: the list may have been drawn anew meanwhile
    },
  }, "Test");
  const showTesting = () => { testButton.disabled = true; testButton.textContent = "Testing…"; };
  if (testing.has(model.id)) showTesting();
  if (startTest === model.id) { startTest = null; testButton.click(); }
  card.appendChild(el("div", { class: "row" },
    testButton,
    el("button", { type: "button", class: "quiet", onclick: () => changeModel(model, refresh) }, "Change"),
    el("button", {
      type: "button",
      class: "danger quiet",
      onclick: async () => {
        const sure = await confirmDialog(
          `Remove ${model.name}?`,
          "Games that use this model will not be able to go on. Its key, if it has one, is deleted too.",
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

function modelFormBody(existing) {
  const name = el("input", { type: "text", maxlength: 200, value: existing ? existing.name : "", "aria-label": "Name" });
  const url = el("input", { type: "text", value: existing ? existing.url : "", placeholder: "127.0.0.1:1234/v1", "aria-label": "Address" });
  const model = el("input", { type: "text", maxlength: 500, value: existing ? existing.model : "", placeholder: "the model name the service uses", "aria-label": "Model name" });
  const effort = el("select", { "aria-label": "Thinking level" });
  for (const level of EFFORT_LEVELS) effort.appendChild(el("option", { value: level }, level));
  effort.value = existing && existing.effort ? existing.effort : "xhigh";
  const fields = [
    field({ label: "Address", help: "Where the model lives. Add http:// if it is missing.", input: url }),
    field({ label: "Model name", help: "The model the service answers with.", input: model }),
    field({ label: "Name", help: "What the seat and the cards call it.", input: name }),
    field({ label: "Thinking level", help: "How hard it thinks by default.", input: effort }),
  ];
  return { fields, name, url, model, effort };
}

const FIND_DEBOUNCE_MS = 500;

function normalizeAddress(raw) {
  const value = String(raw || "").trim();
  if (!value) return "";
  if (/^https?:\/\//i.test(value)) return value;
  if (/^https?:/i.test(value)) return value.replace(/^(https?):\/*/, "$1://");
  return `http://${value}`;
}

function friendlyName(modelName) {
  const last = String(modelName || "").split("/").pop().trim();
  const words = last.replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "";
}

function attachModelFinder({ name, url, model, modelField, keyInput = null, status }) {
  const modelId = model.id;
  let timer = null;
  let sequence = 0;
  let cancelled = false;
  let select = null;
  let manualButton = null;
  let asked = { address: null, key: null }; // what the last search was for

  function suggestName(modelName) {
    if (name.value.trim() === "") name.value = friendlyName(modelName);
  }

  function showInput() {
    if (select) select.remove();
    if (manualButton) manualButton.remove();
    select = null;
    manualButton = null;
    model.id = modelId;
    model.hidden = false;
  }

  function showSelect(models) {
    const previous = model.value.trim();
    if (select) select.remove();
    if (manualButton) manualButton.remove();
    select = el("select", { id: modelId, "aria-label": "Found models" });
    select.appendChild(el("option", { value: "" }, "Choose a model"));
    for (const item of models) select.appendChild(el("option", { value: item }, item));
    if (models.length === 1 || models.includes(previous)) {
      select.value = models.length === 1 ? models[0] : previous;
      model.value = select.value;
      if (models.length === 1) suggestName(models[0]);
    } else {
      model.value = previous;  // keep a name typed by hand, even if it is not in the list
    }
    const pick = () => {
      model.value = select.value;
      if (select.value) suggestName(select.value);
    };
    select.addEventListener("change", pick);
    select.addEventListener("input", pick);
    modelField.appendChild(select);
    model.hidden = true;
    manualButton = el("button", {
      type: "button", class: "quiet s-find-manual",
      onclick: () => {
        if (select) model.value = select.value;
        showInput();
        model.focus();
      },
    }, "Type a name myself");
    modelField.appendChild(manualButton);
  }

  function currentKey() {
    return keyInput ? keyInput.value.trim() : "";
  }

  async function run() {
    if (cancelled) return;
    const address = normalizeAddress(url.value);
    if (address) url.value = address;
    const key = currentKey();
    if (!address || (keyInput && !key)) {
      asked = { address: null, key: null };
      showInput();
      status.textContent = "";
      return;
    }
    if (address === asked.address && key === asked.key) return; // one search for one address: leaving the field is no reason
    asked = { address, key };
    const mySequence = ++sequence;
    const stale = () => cancelled || mySequence !== sequence
      || url.value !== address || currentKey() !== key;
    status.textContent = "Looking...";
    status.setAttribute("aria-busy", "true");
    try {
      const result = await api.findModels(address, key || undefined);
      if (stale()) return;
      const models = Array.isArray(result && result.models) ? result.models : [];
      if (!models.length) {
        showInput();
        status.textContent = "No models found at this address.";
        return;
      }
      showSelect(models);
      status.textContent = `Found: ${models.join(", ")}`;
    } catch (error) {
      if (stale()) return;
      asked = { address: null, key: null }; // a failed search may be tried again
      showInput();
      status.textContent = error && error.message ? error.message : "Nothing answers at this address.";
    } finally {
      if (!cancelled && mySequence === sequence) status.removeAttribute("aria-busy");
    }
  }

  function schedule() {
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(() => { timer = null; run(); }, FIND_DEBOUNCE_MS);
  }

  url.addEventListener("input", schedule);
  url.addEventListener("blur", () => { if (timer !== null) { clearTimeout(timer); timer = null; } run(); });
  if (keyInput) {
    keyInput.addEventListener("input", schedule);
    keyInput.addEventListener("blur", () => { if (timer !== null) { clearTimeout(timer); timer = null; } run(); });
  }
  return function cancel() {
    cancelled = true;
    sequence += 1;
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
}

function changeModel(model, refresh) {
  const form = modelFormBody(model);
  const keyed = Boolean(model.cloud || model.has_key);
  const keyInput = el("input", { type: "password", value: "", autocomplete: "off", "aria-label": "Key" });
  if (keyed) form.fields.splice(1, 0, field({ label: "Key", help: "The old key is never shown: type it again.", input: keyInput }));
  const ask = () => dialog({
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
  });
  (async () => {
    let body = null;
    while (!body) {
      if (!await ask()) return;
      body = readModelForm(form, Boolean(model.cloud), keyed ? keyInput.value.trim() : ""); // on a mistake the form comes back as it was
    }
    const sure = await confirmDialog(
      "Change this model?",
      "The old card is removed and a new one takes its place. Games that use the old card will stop.",
      "Change it", "Keep it",
    );
    if (!sure) return;
    try {
      await api.addModel(body); // first the new one: when it is refused the old card is still there
      await api.removeModel(model.id);
      toast("The card was changed.", "good");
    } catch (error) {
      toast(error.message, "error");
    }
    refresh();
  })();
}

/** What the form holds, ready to be sent; null, and a word about it, when something is missing. */
function readModelForm(form, cloud, key) {
  const body = {
    name: form.name.value.trim(),
    url: normalizeAddress(form.url.value),
    model: form.model.value.trim(),
    effort: form.effort.value,
    cloud,
  };
  if (!body.name || !body.url || !body.model) {
    toast("Fill in the name, the address and the model name.", "error");
    return null;
  }
  if (cloud && !key) {
    toast("A cloud service needs a key. A model without one belongs under \"On my own computer or network\".", "error");
    return null;
  }
  if (key) body.key = key;
  return body;
}

function addModelForm(refresh) {
  const panel = el("section", { class: "panel stack", "aria-label": "Add a model" });
  panel.appendChild(el("h2", {}, "Add a model"));
  panel.appendChild(el("p", {}, "Where does the model live?"));
  const whereRow = el("div", { class: "row" });
  const formBox = el("div", { class: "stack stack--tight", hidden: true });
  whereRow.appendChild(el("button", {
    type: "button",
    "aria-pressed": "false",
    onclick: () => showForm(false),
  }, "On my own computer or network"));
  whereRow.appendChild(el("button", {
    type: "button",
    "aria-pressed": "false",
    onclick: () => showForm(true),
  }, "A cloud service"));
  panel.appendChild(whereRow);
  panel.appendChild(formBox);

  let cancelFinder = null;

  function showForm(cloud) {
    [...whereRow.children].forEach((button, i) => button.setAttribute("aria-pressed", String((i === 1) === cloud)));
    if (cancelFinder) { cancelFinder(); cancelFinder = null; }
    clear(formBox);
    formBox.hidden = false;
    const form = modelFormBody(null);
    const status = el("p", { class: "s-find-status", role: "status", "aria-live": "polite" });
    form.fields.splice(2, 0, status);
    const keyInput = cloud
      ? el("input", { type: "password", value: "", "aria-label": "Key" })
      : null;
    if (keyInput) {
      form.fields.splice(1, 0, field({ label: "Key", input: keyInput }));
      form.fields.push(el("p", { class: "s-help" },
        "The key is stored in the server's model book file and is never shown again. "
        + "A cloud service charges per use. Keep a limit on the key so one game cannot spend it all."));
    }
    cancelFinder = attachModelFinder({
      name: form.name, url: form.url, model: form.model,
      modelField: form.model.parentElement, keyInput, status,
    });
    const addButton = el("button", {
      type: "button",
      class: "primary",
      onclick: async () => {
        const body = readModelForm(form, cloud, keyInput ? keyInput.value.trim() : "");
        if (!body) return;
        try {
          addButton.disabled = true;
          const added = await api.addModel(body);
          if (!cloud) startTest = added?.id ?? null; // a cloud service costs money: there the person presses Test
          toast(`Added ${body.name}.`, "good");
          if (cancelFinder) { cancelFinder(); cancelFinder = null; }
          refresh();
        } catch (error) {
          addButton.disabled = false;
          toast(error.message, "error");
        }
      },
    }, "Add the model");
    formBox.appendChild(el("div", { class: "stack" }, ...form.fields));
    formBox.appendChild(addButton);
  }

  return panel;
}

// a small dialog to add a model from the new game seat, and come back with the table as it was
function addModelDialog(done) {
  const form = modelFormBody(null);
  const cloudSelect = el("select", { "aria-label": "Where does it live" });
  cloudSelect.appendChild(el("option", { value: "local" }, "On my own computer or network"));
  cloudSelect.appendChild(el("option", { value: "cloud" }, "A cloud service"));
  const keyInput = el("input", { type: "password", value: "", autocomplete: "off", "aria-label": "Key" });
  const keyField = field({ label: "Key", help: "It is stored in the server's model book file and never shown again. A cloud service charges per use.", input: keyInput });
  const showKey = () => { keyField.hidden = cloudSelect.value !== "cloud"; };
  cloudSelect.addEventListener("change", showKey);
  showKey();
  const ask = () => dialog({
    title: "Add a model",
    body: el("div", { class: "stack stack--tight" },
      field({ label: "Where does it live", input: cloudSelect }),
      keyField,
      ...form.fields,
    ),
    buttons: [
      { label: "Cancel", value: null },
      {
        label: "Add the model",
        value: "go",
        primary: true,
      },
    ],
  });
  (async () => {
    let body = null;
    while (!body) {
      if (!await ask()) return;
      const cloud = cloudSelect.value === "cloud";
      body = readModelForm(form, cloud, cloud ? keyInput.value.trim() : "");
    }
    try {
      await api.addModel(body);
      toast(`Added ${body.name}.`, "good");
      done();
    } catch (error) {
      toast(error.message, "error");
    }
  })();
}

// --- saved games (#/saves) -------------------------------------------------------

function savesScreen(container) {
  loadCss("start.css");
  if (hostOnly(container, admin.has(), HOST_THINGS)) return { destroy() {} };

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
    root.appendChild(pageHead("Saved games"));
    root.appendChild(el("p", { class: "s-help" },
      "Go on with a game, watch it again, or see how it went."));

    const list = el("div", { class: "grid s-save-list" });
    const cards = [];
    // newest first: the store lists games in creation order
    for (const game of [...games].reverse()) {
      const card = saveCard(game, refresh);
      list.appendChild(card.card);
      cards.push(card);
    }
    if (!games.length) {
      list.appendChild(el("p", { class: "s-help" },
        "No saved games yet. Start a game and it will appear here."));
      list.appendChild(el("a", { class: "btn", href: "#/new" }, "Start a new game"));
    }
    root.appendChild(list);
    root.appendChild(importRow(refresh));
    enrichSaveCards(cards);
  }

  refresh();
  return { destroy() {} };
}

const SAVE_STATE_WORDS = {
  running: "Playing now", waiting: "Waiting for a turn", pausing: "Pausing…",
  paused: "Paused", stopped: "Stopped", offline: "Not running", error: "Needs attention", over: "Finished",
};

function saveStateWord(game, view) {
  const state = view && view.status && view.status.state
    ? String(view.status.state)
    : game.status && game.status.state ? String(game.status.state) : "";
  if (state) return SAVE_STATE_WORDS[state] || "Saved";
  return game.open ? "Playing now" : "Saved";
}

function saveLineText(game, view) {
  const parts = [];
  if (view && Array.isArray(view.players) && view.players.length) {
    const names = view.players.map((p) => String(p.name || "")).filter(Boolean);
    if (names.length) {
      parts.push(names.length > 3 ? `${names.slice(0, 3).join(", ")} and ${names.length - 3} more` : names.join(", "));
    }
    if (Number.isInteger(view.round)) parts.push(`Round ${view.round}`);
    if (Number.isInteger(view.winner) && view.players[view.winner]) {
      parts.push(`Winner: ${view.players[view.winner].name || "a player"}`);
    }
    if (view.status && typeof view.status.seconds === "number" && saveStateWord(game, view) !== "Finished") {
      const when = duration(view.status.seconds);
      if (when) parts.push(`${saveStateWord(game, view)} for ${when}`);
    } else {
      parts.push(saveStateWord(game, view));
    }
  } else if (game.open) {
    parts.push(saveStateWord(game));
    parts.push("Players and round need a token for this game on this device.");
  } else {
    parts.push("Saved. The server does not send the players or round for saved games.");
  }
  const times = store.get(SAVES_KEY, {});
  const opened = times && typeof times === "object" ? Number(times[String(game.id)]) : null;
  if (Number.isFinite(opened) && opened > 0) {
    parts.push(`Last opened by you on ${new Date(opened).toLocaleDateString()}`);
  }
  return parts.join(" · ");
}

function saveCard(game, onDelete) {
  const card = el("div", { class: "panel stack stack--tight s-save-card" });
  card.appendChild(el("div", { class: "row" },
    el("span", { class: "chip" }, `Game ${String(game.id).slice(0, 8)}`)));
  const line = el("p", { class: "s-save-line" }, saveLineText(game, null));
  card.appendChild(line);
  const entry = { card, line, primary: null, game, finished: saveStateWord(game, null) === "Finished" };
  const primary = el("button", {
    type: "button", class: "primary small",
    onclick: () => {
      if (entry.finished) location.hash = `#/replay/${game.id}`;
      else goOn(game.id);
    },
  }, entry.finished ? "See how it went" : "Go on");
  entry.primary = primary;
  card.appendChild(el("div", { class: "row s-save-actions" },
    primary,
    el("a", { class: "btn small", href: `#/replay/${game.id}` }, "Watch"),
    el("button", { type: "button", class: "quiet small", onclick: () => exportGame(game.id) }, "Export"),
    el("button", { type: "button", class: "danger quiet small", onclick: () => deleteSave(game.id, onDelete) }, "Delete"),
  ));
  return entry;
}

async function enrichSaveCards(cards) {
  const owned = cards.filter((entry) => tokens.forGame(entry.game.id));
  await Promise.allSettled(owned.map(async (entry) => {
    let view = null;
    try {
      view = await api.view(entry.game.id);
    } catch {
      return;
    }
    if (!view || !entry.line.isConnected) return;
    entry.line.textContent = saveLineText(entry.game, view);
    const finished = saveStateWord(entry.game, view) === "Finished"
      || (view.winner !== null && view.winner !== undefined);
    if (finished && entry.primary.isConnected) {
      entry.finished = true;
      entry.primary.textContent = "See how it went";
    }
  }));
}

async function deleteSave(id, onDelete) {
  const sure = await confirmDialog(
    "Delete this saved game?",
    "The game will be gone for everyone. This cannot be undone.",
    "Delete", "Keep",
  );
  if (!sure) return;
  try {
    await call("DELETE", `/api/games/${encodeURIComponent(id)}`, undefined, store.get(ADMIN_KEY, null));
    toast("Deleted.", "good");
    if (typeof onDelete === "function") onDelete();
  } catch {
    toast("Deleting saved games is not available on this server yet — the game stays saved.", "error");
  }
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
  root.appendChild(pageHead(presetCode ? "You are invited" : "Join a friend"));
  const codeHelp = el("p", { class: "s-help" },
    "The person who made the game gives you the code. Spaces and small letters do not matter.");
  root.appendChild(codeHelp);

  const codeInput = el("input", {
    type: "text",
    class: "mono s-join-big",
    maxlength: 32,
    value: normalizeCode(presetCode),
    placeholder: "ROOMCODE",
    "aria-label": "Room code",
    oninput: (event) => {
      event.target.value = normalizeCode(event.target.value);
    },
    onkeydown: (event) => { if (event.key === "Enter") lookup(); },
  });
  const lookButton = el("button", { type: "button", class: "primary", onclick: () => lookup() }, "Look it up");
  const codeRow = el("div", { class: "row s-join-code-row" }, codeInput, lookButton);
  root.appendChild(codeRow);
  /** Who comes by the link has nothing to do with the code; it shows only when it does not work. */
  const showCode = (shown) => { codeHelp.hidden = !shown; codeRow.hidden = !shown; };
  showCode(!presetCode);
  const resultBox = el("div", { class: "stack" });
  root.appendChild(resultBox);

  function normalizeCode(value) {
    return String(value || "").toUpperCase().replace(/[^A-Z]/g, "").slice(0, 8);
  }

  let looks = 0; // only the newest look counts, and none after the page is left
  async function lookup() {
    const look = ++looks;
    const code = normalizeCode(codeInput.value);
    if (code.length < 8) {
      showCode(true);
      toast("A room code is eight letters.", "error");
      return;
    }
    clear(resultBox);
    resultBox.appendChild(el("p", { class: "s-help" }, "Looking…"));
    let room;
    try {
      room = await api.room(code);
    } catch (error) {
      if (look !== looks) return;
      showCode(true);
      clear(resultBox);
      resultBox.appendChild(el("p", { class: "s-problem" }, error.status === 404 ? "No game with that code." : error.message));
      return;
    }
    if (look !== looks) return;
    const mine = await mineAlready(room);
    if (look !== looks) return;
    if (mine) {
      location.hash = `#/game/${room.game}`;
      return;
    }
    renderRoom(code, room);
  }

  /** The link opened a second time on the same device: this person sits at the table already. */
  async function mineAlready(room) {
    const held = tokens.forGame(room.game);
    if (!held?.token || (room.free || []).some((seat) => seat.seat === held.seat)) return false;
    try {
      const view = await api.view(room.game);
      if (view?.you?.seat !== held.seat) return false;
    } catch {
      return false; // the seat was given to somebody else
    }
    return true;
  }

  function renderRoom(code, room) {
    clear(resultBox);
    resultBox.appendChild(el("h2", {}, String(room.title || "A game")));
    resultBox.appendChild(el("p", { class: "s-tagline s-join-words" }, "Conquer the map. Make pacts. Break them."));
    const free = Array.isArray(room.free) ? room.free : [];
    if (!free.length) {
      resultBox.append(el("p", { class: "s-problem" }, "Every seat is taken. Ask your friend to free one."),
        el("button", { type: "button", onclick: () => lookup() }, "Look again"));
      return;
    }
    const seatSelect = el("select", { "aria-label": "Your seat" });
    for (const seat of free) {
      seatSelect.appendChild(el("option", { value: String(seat.seat) },
        `Seat ${Number(seat.seat) + 1}${seat.name ? `, ${seat.name}` : ""}`));
    }
    if (free.length > 1) { // one free seat is no choice
      resultBox.appendChild(el("div", { class: "stack stack--tight" },
        el("label", {}, "The seats still free"), seatSelect));
    }
    const nameInput = el("input", {
      type: "text",
      maxlength: 40,
      value: savedName(),
      "aria-label": "Your name",
      oninput: (event) => {
        saveName(event.target.value);
        nameProblem.hidden = true;
      },
      onkeydown: (event) => { if (event.key === "Enter") joinButton.click(); },
    });
    const nameProblem = el("p", { class: "s-problem", role: "alert", hidden: true }, "Type the name the others will see.");
    resultBox.append(field({ label: "Your name", help: "The others will see it.", input: nameInput }), nameProblem);
    const joinButton = el("button", {
      type: "button",
      class: "primary q-play",
      onclick: async () => {
        const seat = Number(seatSelect.value);
        const name = cleanName(nameInput.value);
        if (!name) {
          nameProblem.hidden = false;
          nameInput.focus();
          return;
        }
        joinButton.disabled = true; // a second click would ask for a seat that is taken now
        try {
          const joined = await api.join(code, seat, name);
          tokens.save(joined.game, { seat: joined.seat, token: joined.token });
          location.hash = `#/game/${joined.game}`;
        } catch (error) {
          joinButton.disabled = false;
          toast(error.message, "error");
          if ([403, 404, 409].includes(error.status)) lookup(); // somebody was faster: show what is free now
        }
      },
    }, "Join the game");
    resultBox.appendChild(joinButton);
    if (!nameInput.value) nameInput.focus({ preventScroll: true });
  }

  if (presetCode) lookup();
  return { destroy() { looks += 1; } };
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