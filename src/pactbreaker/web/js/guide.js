// guide.js — the first-game guide and the rules page (docs/FRONTEND.md).
// Exports: show(container, params) for #/rules, and startGuide(container, opts) for the
// first-game overlay. Plain words, small drawings, no wall of text.

import { el, pageHead, svg, clear } from "./ui.js";

const CSS_HREF = new URL("../css/guide.css", import.meta.url).href;
let cssAdded = false;

function ensureCss() {
  if (cssAdded || document.querySelector("link[href$='css/guide.css']")) return;
  cssAdded = true;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  document.head.appendChild(link);
}

// ---------------------------------------------------------------- small builders

function section(id, title, ...children) {
  const h = el("h2", { id: "gu-" + id, class: "gu-h", tabindex: "-1" }, title);
  return el("section", { class: "gu-sec", "aria-labelledby": "gu-" + id }, h, ...children);
}

function para(...kids) {
  return el("p", { class: "gu-p" }, ...kids);
}

function list(items) {
  return el("ul", { class: "gu-list" }, ...items.map((t) => el("li", {}, t)));
}

function steps(items) {
  return el("ol", { class: "gu-list" }, ...items.map((t) => el("li", {}, t)));
}

function note(text) {
  return el("p", { class: "gu-note" }, text);
}

function table(headRow, rows) {
  const thead = el("thead", {}, el("tr", {}, ...headRow.map((t) => el("th", { scope: "col" }, t))));
  const tbody = el(
    "tbody",
    {},
    ...rows.map((r) => el("tr", {}, ...r.map((c) => el("td", {}, c)))),
  );
  return el("div", { class: "gu-tablewrap" }, el("table", { class: "gu-table" }, thead, tbody));
}

// ---------------------------------------------------------------- drawings (lines only)

const S = { stroke: "currentColor", "stroke-width": "1.5", fill: "none" };
const T = { "font-size": "11", fill: "currentColor", stroke: "none" };

function txt(x, y, s, extra) {
  return svg("text", { x, y, ...T, ...(extra || {}) }, s);
}

// An attack with dice: pairs compared, defender wins ties, one army stays behind.
function diceDrawing() {
  const die = (x, y, n) =>
    svg("g", {}, svg("rect", { x, y, width: 30, height: 30, rx: 4, ...S }), txt(x + 15, y + 20, String(n), { "text-anchor": "middle" }));
  return svg(
    "svg",
    { viewBox: "0 0 300 150", class: "gu-draw", role: "img", "aria-label": "Attack with dice: attack dice 6, 5, 4 against defence dice 2, 1. The pairs (6 vs 2) and (5 vs 1) are compared, the defender wins ties, so the defender loses 2 armies and the attacker loses none. One army stays behind in the attacking land." },
    txt(8, 27, "Attack"),
    die(70, 8, 6), die(110, 8, 5), die(150, 8, 4),
    txt(8, 77, "Defence"),
    die(70, 58, 2), die(110, 58, 1),
    svg("line", { x1: 85, y1: 40, x2: 85, y2: 56, ...S, "stroke-dasharray": "3 3" }),
    svg("line", { x1: 125, y1: 40, x2: 125, y2: 56, ...S, "stroke-dasharray": "3 3" }),
    svg("line", { x1: 165, y1: 40, x2: 165, y2: 56, ...S, "stroke-dasharray": "3 3", opacity: "0.4" }),
    txt(195, 27, "pairs: 6 vs 2, 5 vs 1"),
    txt(195, 45, "defender loses 2"),
    txt(195, 63, "attacker loses 0"),
    svg("rect", { x: 20, y: 95, width: 80, height: 40, rx: 4, ...S }),
    txt(60, 112, "your land", { "text-anchor": "middle" }),
    txt(60, 127, "6 armies", { "text-anchor": "middle" }),
    svg("line", { x1: 104, y1: 115, x2: 196, y2: 115, ...S }),
    svg("line", { x1: 188, y1: 110, x2: 196, y2: 115, ...S }),
    svg("line", { x1: 188, y1: 120, x2: 196, y2: 115, ...S }),
    svg("rect", { x: 200, y: 95, width: 80, height: 40, rx: 4, ...S }),
    txt(240, 112, "enemy land", { "text-anchor": "middle" }),
    txt(240, 127, "4 armies", { "text-anchor": "middle" }),
    txt(150, 146, "one army always stays behind", { "text-anchor": "middle" }),
  );
}

// A shared-border pact limits the armies on a named border land.
function cutDrawing() {
  return svg(
    "svg",
    { viewBox: "0 0 300 120", class: "gu-draw", role: "img", "aria-label": "A shared-border pact allows at most 3 armies on each named border land. This land holds 5, so 2 armies are over the limit and the pact breaks at the end of the turn." },
    svg("rect", { x: 20, y: 15, width: 110, height: 65, rx: 4, ...S }),
    svg("rect", { x: 130, y: 15, width: 110, height: 65, rx: 4, ...S }),
    svg("line", { x1: 130, y1: 15, x2: 130, y2: 80, ...S, "stroke-width": "3" }),
    txt(75, 32, "your land", { "text-anchor": "middle" }),
    txt(75, 50, "5 armies", { "text-anchor": "middle" }),
    svg("line", { x1: 20, y1: 58, x2: 130, y2: 58, ...S, "stroke-dasharray": "4 3" }),
    txt(75, 74, "3 allowed", { "text-anchor": "middle" }),
    txt(185, 45, "neighbour", { "text-anchor": "middle" }),
    txt(185, 62, "2 armies", { "text-anchor": "middle" }),
    txt(150, 100, "the pact allows 3 armies here", { "text-anchor": "middle" }),
    txt(150, 114, "still 5 when your turn ends: broken", { "text-anchor": "middle" }),
  );
}

// A pact with a stake: armies leave the board as security and follow the promise.
function pactDrawing() {
  return svg(
    "svg",
    { viewBox: "0 0 340 150", class: "gu-draw", role: "img", "aria-label": "A pact with a stake: Red and Blue sign a pact and each puts 2 armies up as a stake. The stakes leave the board at the end of the signing turn. If the pact is kept the stake comes back; if it is broken the stake goes to the player who was betrayed." },
    svg("rect", { x: 10, y: 10, width: 80, height: 40, rx: 4, ...S }),
    txt(50, 34, "Red", { "text-anchor": "middle" }),
    svg("rect", { x: 250, y: 10, width: 80, height: 40, rx: 4, ...S }),
    txt(290, 34, "Blue", { "text-anchor": "middle" }),
    svg("rect", { x: 145, y: 5, width: 50, height: 50, rx: 4, ...S }),
    svg("line", { x1: 153, y1: 18, x2: 187, y2: 18, ...S }),
    svg("line", { x1: 153, y1: 28, x2: 187, y2: 28, ...S }),
    svg("line", { x1: 153, y1: 38, x2: 177, y2: 38, ...S }),
    svg("line", { x1: 90, y1: 30, x2: 145, y2: 30, ...S }),
    svg("line", { x1: 195, y1: 30, x2: 250, y2: 30, ...S }),
    txt(170, 70, "the pact", { "text-anchor": "middle" }),
    svg("rect", { x: 10, y: 85, width: 90, height: 40, rx: 4, ...S }),
    txt(55, 102, "6 armies", { "text-anchor": "middle" }),
    txt(55, 117, "stake 2", { "text-anchor": "middle" }),
    svg("line", { x1: 100, y1: 105, x2: 140, y2: 105, ...S }),
    svg("line", { x1: 133, y1: 100, x2: 140, y2: 105, ...S }),
    svg("line", { x1: 133, y1: 110, x2: 140, y2: 105, ...S }),
    svg("rect", { x: 140, y: 88, width: 60, height: 34, rx: 4, ...S, "stroke-dasharray": "4 3" }),
    txt(170, 109, "stake", { "text-anchor": "middle" }),
    txt(170, 140, "kept: back to you. broken: to the other", { "text-anchor": "middle" }),
    txt(300, 109, "same on", { "text-anchor": "middle" }),
    txt(300, 122, "both sides", { "text-anchor": "middle" }),
  );
}

// ---------------------------------------------------------------- the rules page

const TOC = [
  ["idea", "The idea"],
  ["setup", "Setup"],
  ["turn", "Your turn"],
  ["armies", "New armies"],
  ["fight", "Fighting"],
  ["talk", "Talking"],
  ["pacts", "Pacts"],
  ["death", "The Black Death"],
  ["plague", "The Final Plague"],
  ["win", "Winning"],
];

function rulesBody() {
  return [
    section("idea", "The idea",
      para("Pactbreaker is a conquest game for people and AIs in any mix. Everyone fights for the map."),
      para("Only one player can win. Allies cannot share a victory, so every alliance has to end."),
      para("The fun is in the politics: deals made, bluffs, betrayals — and watching the game record every break."),
    ),
    section("setup", "Setup",
      list([
        "2 to 6 players, 4 by default. Each seat is a person, an AI, or a simple bot.",
        "The map is a random set of lands grouped into regions. Default: 24 lands in 5 regions.",
        "Lands are dealt out evenly. Leftovers stay empty and belong to nobody.",
        "Every owned land starts with 2 armies. Each player also places 1 army per land they own, in turn order — so the last player sees what everyone did.",
        "With two players, whoever goes first places 2 armies fewer, because going first is an advantage.",
      ]),
    ),
    section("turn", "Your turn",
      para("Players take turns in a fixed order, drawn at random at the start. Only the player whose turn it is can act; everyone else can only answer."),
      steps([
        "Place the new armies you are due, anywhere on your own land.",
        "Attack as often as you like — or not at all.",
        "Move armies once between connected lands you own, or end your turn.",
      ]),
      para("A round is one turn for every living player."),
      para("You can talk at any moment of your own turn: before an attack, as a threat, or afterwards to calm things down."),
    ),
    section("armies", "New armies",
      para("At the start of your turn you receive:"),
      list([
        "lands owned divided by 3, rounded down, minimum 3;",
        "a bonus for each region you hold completely: half the region's size, rounded up (a region of 4 gives 2);",
        "from round 10, 1 extra army; from round 12, 2; and so on — games end instead of stalling;",
        "armies waiting in your reserve (from pacts), at your next reinforcement.",
      ]),
      note("Example: 7 lands gives 2, the minimum lifts it to 3. Hold a complete region of 4 and that is +2. You are due 5 armies."),
    ),
    section("fight", "Fighting",
      para("Click one of your lands, then a neighbour that is not yours. The attacker rolls up to 3 dice, the defender up to 2. The highest dice are compared in pairs, and the defender wins ties."),
      diceDrawing(),
      list([
        "Mountains (a row of peaks) close a border: no attack and no move goes through. A dashed line over water joins two lands.",
        "One army always stays behind in the attacking land. Never attack with all of your armies.",
        "Empty land (no owner) is taken without dice, with at least 1 army.",
        "After a conquest, at least as many armies as the last roll move in; by default all free armies move in.",
        "You can stop an attack early: the game asks how many armies must stay.",
      ]),
      para("The dice are fair: a new secret number for every game, every roll independent. At the end of the game everybody can check them."),
    ),
    section("talk", "Talking",
      list([
        "You can message one player (private) or everyone (public).",
        "Per turn: 6 messages, at most 1 public, one reply per addressed player.",
        "The game waits for replies before you act again, so a threat always arrives before the attack.",
        "A player who is addressed may answer, accept, refuse or make a counter-offer. While that is open they cannot attack or move.",
        "Everyone sees that two players talked privately — but not what they said.",
      ]),
      note("Promises made only in chat are not tracked. Read the wording carefully."),
    ),
    section("pacts", "Pacts",
      para("A pact is an official deal the game records. It is always between two players; three allies need three pacts."),
      list([
        "Ceasefire: no attacks on each other for a number of rounds.",
        "Shared border: both keep at most a set number of armies on each named border land.",
        "Joint target: both promise to attack the same third player within a number of rounds.",
      ]),
      pactDrawing(),
      cutDrawing(),
      para("Both sides agree whether the pact is public or secret. With a secret pact, others may notice staked armies leaving the board, but are not told why."),
      para("What backs the promise, negotiated every time — amounts do not have to match:"),
      list([
        "Handshake: nothing but public reputation.",
        "Stake: armies put up as security. Kept: they come back. Broken: they go to the player you betrayed.",
        "Sweetener: a gift when the pact starts. Never returned.",
      ]),
      list([
        "Staked armies leave the board at the end of the turn in which the pact is signed.",
        "One pact of each kind per pair: a new ceasefire replaces the old one, stakes return.",
        "The game never blocks a break — it only records it. Every break is announced, also for secret pacts.",
        "Leaving on your own is a break. When only two players are left, all pacts end by themselves.",
      ]),
    ),
    section("death", "The Black Death",
      para("A punishment for players who sit still. A turn is idle when you neither take a land nor really try."),
      list([
        "A real try: your combined chance of taking at least one land reached at least half of the best single attack you could have had. Empty land next to you counts as 100 %.",
        "At the end of the second idle turn in a row you lose 2 armies, picked at random.",
        "Each further idle turn doubles the loss: 4, 8, 16, 32 — no upper limit.",
        "It never takes the last army of a land while you have a land with more than one army.",
        "One real try stops it at once — but the level is remembered. After two new idle turns it continues where it left off.",
      ]),
      table(["Turn", "What the player does", "Armies lost"], [
        ["1", "Nothing", "0"],
        ["2", "Nothing", "2"],
        ["3", "Nothing", "4"],
        ["4", "Really tries (won or lost)", "0 — it stops"],
        ["5", "Nothing", "0"],
        ["6", "Nothing", "8"],
      ]),
      para("Everyone sees each player's idle count and next loss. Staking armies does not lower the loss."),
    ),
    section("plague", "The Final Plague",
      para("Two friendly players can still take turns giving each other weakly held land. So from a round chosen before the game, the Black Death hits every player at the end of each round, all at the same moment and whatever they do: 2, 4, 8, 16 — without limit."),
      para("This guarantees an end. The round is announced from the start."),
    ),
    section("win", "Winning",
      para("One winner only. The way to win is picked before the game:"),
      list([
        "Last one standing (default): play until one player is left.",
        "Domination: hold a chosen share of the map (60 % suggested) at the end of a round.",
        "Round limit: after a chosen number of rounds, the highest score wins — lands plus region bonuses. A tie is broken by most armies, then by up to ten extra rounds; after that the tied player who moves last wins.",
      ]),
      para("Knocking out a player gives you only the land you took, no extra reward. The order of elimination gives the final ranking."),
    ),
  ];
}

export function show(container, params) {
  if (!container || typeof container.appendChild !== "function") return;
  ensureCss();
  if (openOverlay) openOverlay.close(); // the rules page and the guide never overlap
  clear(container);
  const p = params && typeof params === "object" ? params : {};
  const root = el("div", { class: "gu" });
  root.appendChild(pageHead("How to play Pactbreaker", { titleClass: "gu-title" }));
  root.appendChild(para("A conquest game for people and AIs. Short sentences, small drawings — pick a line below to jump to it."));
  const toc = el(
    "nav",
    { class: "gu-toc", "aria-label": "Contents" },
    el(
      "ul",
      {},
      ...TOC.map(([id, label]) =>
        el(
          "li",
          {},
          el(
            "a",
            {
              class: "gu-toc-link",
              href: "#/rules",
              onclick: (e) => {
                e.preventDefault();
                const h = document.getElementById("gu-" + id);
                if (!h) return;
                const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
                h.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
                h.focus({ preventScroll: true });
              },
            },
            label,
          ),
        ),
      ),
    ),
  );
  root.appendChild(toc);
  for (const s of rulesBody()) root.appendChild(s);
  root.appendChild(el("p", { class: "gu-foot" }, "Now go and play — the game explains each step as it comes."));
  container.appendChild(root);
  if (typeof p.section === "string") {
    const h = document.getElementById("gu-" + p.section);
    if (h) h.focus({ preventScroll: true });
  }
}

// ---------------------------------------------------------------- the first-game guide

const STEPS = [
  {
    title: "Welcome",
    body: () => [
      para("Pactbreaker: everyone fights for the map, and only one player wins."),
      para("You can talk and make pacts — the game records every deal and every break."),
    ],
  },
  {
    title: "Your turn",
    body: () => [
      list([
        "Place the new armies you are due.",
        "Attack as often as you like — or not at all.",
        "Move armies once, or end your turn.",
      ]),
      para("Talking is allowed at any moment of your own turn."),
    ],
  },
  {
    title: "Fighting",
    body: () => [
      diceDrawing(),
      list([
        "Attacker rolls up to 3 dice, defender up to 2. Pairs are compared, the defender wins ties.",
        "One army always stays behind in the attacking land.",
        "Empty land is taken without dice.",
      ]),
    ],
  },
  {
    title: "Pacts",
    body: () => [
      pactDrawing(),
      list([
        "Ceasefire, shared border, joint target — public or secret.",
        "Stake armies as security: kept, they come back; broken, they go to the player you betrayed.",
        "The game never blocks a break. It only records it — for everyone.",
      ]),
    ],
  },
  {
    title: "Sitting still costs",
    body: () => [
      para("Two idle turns in a row: the Black Death takes 2 armies. Each further idle turn doubles it: 4, 8, 16…"),
      para("One real try stops it. The game shows your idle count and next loss."),
    ],
  },
  {
    title: "Winning",
    body: () => [
      list([
        "Last one standing (default), domination, or a round limit.",
        "One winner only — allies cannot share a victory.",
      ]),
      para("Good luck. Betray responsibly."),
    ],
  },
];

let openOverlay = null;

export function startGuide(container, opts) {
  if (!container || typeof container.appendChild !== "function") return { close() {} };
  ensureCss();
  if (openOverlay) openOverlay.close(); // never stack two guides
  const o = opts && typeof opts === "object" ? opts : {};
  const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let step = 0;
  let closed = false;

  const counter = el("p", { class: "gu-step-count" });
  const title = el("h2", { class: "gu-step-title", id: "gu-guide-title" });
  const body = el("div", { class: "gu-step-body" });
  const back = el("button", { type: "button", class: "gu-btn" }, "Back");
  const next = el("button", { type: "button", class: "gu-btn gu-primary" }, "Next");
  const skip = el("button", { type: "button", class: "gu-btn gu-skip" }, "Skip");
  const overlay = el(
    "div",
    { class: "gu-overlay", role: "dialog", "aria-modal": "true", "aria-labelledby": "gu-guide-title" },
    el(
      "div",
      { class: "gu-dialog" },
      counter,
      title,
      body,
      el("div", { class: "gu-step-buttons" }, skip, back, next),
    ),
  );

  function render() {
    const s = STEPS[step];
    counter.textContent = "Step " + (step + 1) + " of " + STEPS.length;
    clear(title);
    title.textContent = s.title;
    clear(body);
    for (const n of s.body()) body.appendChild(n);
    back.disabled = step === 0;
    skip.hidden = step === STEPS.length - 1; // the last step ends by itself
    clear(next);
    next.textContent = step === STEPS.length - 1 ? "Play" : "Next";
    next.focus();
  }

  function close() {
    if (closed) return;
    closed = true;
    if (openOverlay === handle) openOverlay = null;
    document.removeEventListener("keydown", onKey, true);
    overlay.remove();
    if (typeof o.onClose === "function") o.onClose();
  }

  function onKey(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    } else if (e.key === "Tab") {
      // keep focus inside the dialog
      const focusables = overlay.querySelectorAll("button:not([disabled]):not([hidden])");
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }

  skip.addEventListener("click", close);
  back.addEventListener("click", () => {
    if (step > 0) {
      step -= 1;
      render();
    }
  });
  next.addEventListener("click", () => {
    if (step < STEPS.length - 1) {
      step += 1;
      render();
    } else {
      close();
    }
  });
  document.addEventListener("keydown", onKey, true);
  container.appendChild(overlay);
  render();
  const handle = { close };
  openOverlay = handle;
  return handle;
}