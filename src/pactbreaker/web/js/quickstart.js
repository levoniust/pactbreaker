// js/quickstart.js — the three steps on the start page: who plays, how long, your name. Everything is chosen
// already, so Play now works at once. start.js starts the game from the plan this gives it.
import { MARKS } from "./board.js";
import { cleanName, clear, el, saveName, savedName, store } from "./ui.js";

const PLAN_KEY = "pactbreaker.quick-plan";
export const SHORT_ROUNDS = 10;

const WHO = [
  { id: "computer", title: "Computers", sub: "You against AIs or simple bots" },
  { id: "friends", title: "Friends", sub: "You get a link to send them" },
  { id: "watch", title: "I only watch", sub: "Computers play, you sit back" },
];
const LENGTHS = [
  { id: "short", title: "Short", sub: `Small map, over after ${SHORT_ROUNDS} rounds` },
  { id: "normal", title: "Normal", sub: "Medium map, the last one standing wins" },
  { id: "long", title: "Long", sub: "Large map, the last one standing wins" },
];
const START = { who: "computer", length: "normal", computers: 3, friends: 1, extra: 2, watched: 4 };

const between = (value, low, high, usual) => (Number.isInteger(value) ? Math.max(low, Math.min(high, value)) : usual);

/** What this browser chose last time; anything strange in the storage becomes the usual choice. */
function remembered() {
  const old = store.get(PLAN_KEY, null);
  const from = old && typeof old === "object" ? old : {};
  const friends = between(from.friends, 1, 5, START.friends);
  return {
    who: WHO.some((w) => w.id === from.who) ? from.who : START.who,
    length: LENGTHS.some((l) => l.id === from.length) ? from.length : START.length,
    computers: between(from.computers, 1, 5, START.computers),
    friends,
    extra: between(from.extra, 0, 5 - friends, Math.min(START.extra, 5 - friends)),
    watched: between(from.watched, 2, 6, START.watched),
  };
}

/** The people and computers of a plan: {me, friends, computers}. */
export function seatsOf(plan) {
  if (plan.who === "watch") return { me: false, friends: 0, computers: plan.watched };
  if (plan.who === "friends") return { me: true, friends: plan.friends, computers: plan.extra };
  return { me: true, friends: 0, computers: plan.computers };
}

function choice(title, sub, on, onclick) {
  return el("button", { type: "button", class: `q-choice${on ? " q-choice--on" : ""}`, "aria-pressed": String(on), onclick },
    el("span", { class: "q-choice-title" }, title), el("span", { class: "q-choice-sub" }, sub));
}

/**
 * The box with the three steps. `onPlay(plan, say)` starts the game: `say(text)` shows what is going on; when it
 * returns the box can be used again. `onAll(plan, changed)` opens the page with every setting.
 */
export function quickStart({ onPlay, onAll }) {
  const plan = remembered();
  let changed = false;
  let busy = false;

  const stepBox = (n, title, ...body) => el("div", { class: "q-step" },
    el("h2", { class: "q-step-title" }, el("span", { class: "q-number", "aria-hidden": "true" }, String(n)), title), ...body);
  const whoRow = el("div", { class: "q-choices", role: "group", "aria-label": "Who plays?" });
  const countBox = el("div", { class: "q-counts" });
  const table = el("p", { class: "q-table", "aria-label": "At the table" });
  const lengthRow = el("div", { class: "q-choices", role: "group", "aria-label": "How long?" });
  const nameInput = el("input", {
    type: "text", maxlength: 40, autocomplete: "nickname", "aria-label": "Your name", placeholder: "Your name",
    value: savedName(),
    oninput: () => { changed = true; saveName(nameInput.value); tellName(""); drawTable(); },
    onkeydown: (event) => { if (event.key === "Enter") play(); },
  });
  const nameProblem = el("p", { class: "s-problem", role: "alert", hidden: true });
  const nameStep = stepBox(3, "Your name?", nameInput, nameProblem);
  const hint = el("p", { class: "q-hint" }, "New here? The game explains itself on your first turn.");
  const status = el("p", { class: "q-status", role: "status" });
  const playButton = el("button", { type: "button", class: "primary q-play", onclick: () => play() }, "Play now");

  function tellName(text) {
    nameProblem.textContent = text;
    nameProblem.hidden = !text;
  }

  function change(values) {
    if (busy) return;
    Object.assign(plan, values);
    plan.extra = Math.min(plan.extra, 5 - plan.friends);
    changed = true;
    store.set(PLAN_KEY, plan);
    draw();
  }

  function numbers(label, unit, low, high, value, set) {
    const row = el("div", { class: "q-numbers", role: "group", "aria-label": label }, el("span", { class: "q-numbers-label" }, label));
    for (let n = low; n <= high; n += 1) {
      row.appendChild(el("button", {
        type: "button", class: `q-n${n === value ? " q-n--on" : ""}`, "aria-pressed": String(n === value),
        "aria-label": `${n} ${unit}${n === 1 ? "" : "s"}`, onclick: () => set(n),
      }, String(n)));
    }
    return row;
  }

  function drawTable() {
    clear(table);
    const { me, friends, computers } = seatsOf(plan);
    const people = [...(me ? [nameInput.value.trim() || "You"] : []),
      ...Array(friends).fill("Friend"), ...Array(computers).fill("Computer")];
    people.forEach((who, seat) => table.appendChild(el("span", { class: `q-seat g-seat-${seat}` },
      el("span", { class: `s-seat-mark seat-${seat}`, "aria-hidden": "true" }, MARKS[seat]), who)));
  }

  function draw() {
    const inside = document.activeElement?.closest?.(".q-choices, .q-numbers"); // a redrawn button keeps the cursor
    const group = inside?.getAttribute("aria-label");
    clear(whoRow);
    for (const w of WHO) whoRow.appendChild(choice(w.title, w.sub, plan.who === w.id, () => change({ who: w.id })));
    clear(countBox);
    if (plan.who === "computer") {
      countBox.appendChild(numbers("How many opponents?", "opponent", 1, 5, plan.computers, (n) => change({ computers: n, watched: Math.max(2, n) })));
    } else if (plan.who === "friends") {
      countBox.appendChild(numbers("How many friends?", "friend", 1, 5, plan.friends, (n) => change({ friends: n })));
      if (plan.friends < 5) countBox.appendChild(numbers("And computers?", "computer", 0, 5 - plan.friends, plan.extra, (n) => change({ extra: n })));
    } else {
      countBox.appendChild(numbers("How many players?", "player", 2, 6, plan.watched, (n) => change({ watched: n })));
    }
    clear(lengthRow);
    for (const l of LENGTHS) lengthRow.appendChild(choice(l.title, l.sub, plan.length === l.id, () => change({ length: l.id })));
    nameStep.hidden = plan.who === "watch";
    hint.hidden = plan.who === "watch";
    playButton.textContent = busy ? "Setting up…" : plan.who === "watch" ? "Watch now" : "Play now";
    playButton.disabled = busy;
    drawTable();
    for (const button of box.querySelectorAll(".q-choice, .q-n")) button.disabled = busy; // this game is on its way already
    if (group) box.querySelector(`[role=group][aria-label="${group}"] [aria-pressed=true]`)?.focus({ preventScroll: true });
  }

  async function play() {
    if (busy) return;
    const name = cleanName(nameInput.value);
    if (plan.who !== "watch") {
      if (!name) {
        tellName("Type the name the others will see, then press Play now.");
        nameInput.focus();
        return;
      }
      saveName(name);
    }
    busy = true;
    nameInput.disabled = true;
    draw();
    try {
      await onPlay({ ...plan, name }, (text) => { status.textContent = text; });
    } finally {
      busy = false;
      nameInput.disabled = false;
      status.textContent = "";
      draw();
      if (box.isConnected) playButton.focus({ preventScroll: true }); // it did not work: ready for another try
    }
  }

  const box = el("section", { class: "q-start", "aria-label": "Start a game" },
    stepBox(1, "Who do you want to play with?", whoRow, countBox, table),
    stepBox(2, "How long a game?", lengthRow),
    el("div", { class: "q-last" }, nameStep, playButton),
    status,
    hint,
    el("a", { class: "s-link q-all", href: "#/new", onclick: () => onAll({ ...plan, name: nameInput.value.trim() }, changed) },
      "New game with every setting"));
  draw();
  return box;
}
