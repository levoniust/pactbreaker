// The battle view: big dice in the panel under the map, one roll after the other. The map only shows
// a roll's losses when its dice have fallen, so nobody knows the end before it is there.
import { el, clear } from "./ui.js";

const PIPS = { 1: [4], 2: [0, 8], 3: [0, 4, 8], 4: [0, 2, 6, 8], 5: [0, 2, 4, 6, 8], 6: [0, 2, 3, 5, 6, 8] };
const TUMBLE_MS = 60;

export const isDie = (value) => Number.isInteger(value) && value >= 1 && value <= 6;

/** How long one roll may take: a long fight goes faster, it does not get longer. */
export function rollMs(count, pace = "show") {
  if (pace === "fast") return 130;
  return Math.max(150, Math.min(900, Math.round(3600 / Math.max(1, count))));
}

const still = () => globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches === true;

function face(die, value) {
  die.dataset.value = String(value);
  [...die.children].forEach((pip, index) => { pip.classList.toggle("is-on", PIPS[value].includes(index)); });
}

function newDie() {
  return el("span", { class: "b-die", "aria-hidden": "true" }, ...Array.from({ length: 9 }, () => el("i", { class: "b-pip" })));
}

/**
 * openBattle(host, {attacker, defender}) shows the fight in `host` until close().
 * attacker / defender: {land, name, mark, seat, armies} (armies null when nobody told us).
 * roll({attack, defend, attack_loss, defend_loss}, ms) resolves when the dice lie still long enough to be read.
 */
export function openBattle(host, { attacker, defender, onSkip = null }) {
  let skipped = false;
  let closed = false;
  let wake = null;
  const lost = [0, 0];
  const armies = [attacker.armies, defender.armies].map((value) => (Number.isInteger(value) ? value : null));
  const side = (who, index) => {
    const count = el("span", { class: "b-count" }, armies[index] === null ? "?" : String(armies[index]));
    const losses = el("span", { class: "b-lost" }, "");
    const node = el("div", { class: `b-side b-side--${index === 0 ? "attack" : "defend"}`, dataset: { seat: String(who.seat ?? "") } },
      el("span", { class: "b-land" }, who.land),
      el("span", { class: "b-who" }, `${who.mark ? `${who.mark} ` : ""}${who.name}`),
      el("span", { class: "b-armies" }, count, losses));
    return { node, count, losses };
  };
  const sides = [side(attacker, 0), side(defender, 1)];
  const trays = ["attack", "defend"].map((name) => el("div", {
    class: `b-dice b-dice--${name}`, dataset: { seat: String((name === "attack" ? attacker : defender).seat ?? "") },
  }));
  const line = el("p", { class: "b-line b-line--running", role: "status" }, "The dice roll by themselves. Nothing to press.");
  const skipButton = onSkip ? el("button", { type: "button", class: "btn small b-skip", onclick: () => skip() }, "Skip the dice") : null;
  const box = el("div", { class: "b-fight", role: "group", "aria-label": `${attacker.land} attacks ${defender.land}` },
    el("div", { class: "b-row" }, sides[0].node, trays[0], el("span", { class: "b-against", "aria-hidden": "true" }, "against"), trays[1], sides[1].node),
    el("div", { class: "b-foot" }, line, skipButton));
  const opened = performance.now();
  if (onSkip) { // a click anywhere on the dice, but not the second one of a double click on Attack
    box.classList.add("b-fight--skips");
    box.addEventListener("click", () => { if (performance.now() - opened > 400) skip(); });
  }
  clear(host);
  host.append(box);

  function skip() {
    if (skipped) return;
    skipped = true;
    onSkip?.();
    wake?.();
  }

  function pause(ms) {
    if (skipped || closed || ms <= 0) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(() => { wake = null; resolve(); }, ms);
      wake = () => { clearTimeout(timer); wake = null; resolve(); };
    });
  }

  async function roll(data, ms) {
    const values = [data.attack, data.defend].map((list) => (Array.isArray(list) ? list.filter(isDie).sort((a, b) => b - a) : []));
    const dice = values.map((list, index) => {
      while (trays[index].children.length > list.length) trays[index].lastChild.remove();
      while (trays[index].children.length < list.length) trays[index].append(newDie());
      return [...trays[index].children];
    });
    const all = dice.flat();
    for (const die of all) die.classList.remove("is-lost", "is-won");
    if (!still() && !skipped && ms >= 300) {
      box.classList.add("is-rolling");
      for (let spent = 0; spent < ms * 0.45 && !skipped && !closed; spent += TUMBLE_MS) {
        for (const die of all) face(die, 1 + Math.floor(Math.random() * 6)); // for the eye only; the server has rolled
        await pause(TUMBLE_MS);
      }
      box.classList.remove("is-rolling");
    }
    if (closed) return;
    dice.forEach((list, index) => list.forEach((die, place) => face(die, values[index][place])));
    for (let pair = 0; pair < Math.min(values[0].length, values[1].length); pair += 1) {
      const attackWins = values[0][pair] > values[1][pair]; // a tie goes to the defender
      dice[attackWins ? 0 : 1][pair].classList.add("is-won");
      dice[attackWins ? 1 : 0][pair].classList.add("is-lost");
    }
    [data.attack_loss, data.defend_loss].forEach((loss, index) => {
      if (!Number.isInteger(loss)) return;
      lost[index] += loss;
      if (armies[index] !== null) armies[index] = Math.max(0, armies[index] - loss);
      sides[index].count.textContent = armies[index] === null ? "?" : String(armies[index]);
      sides[index].losses.textContent = lost[index] ? `−${lost[index]}` : "";
      if (loss) {
        sides[index].node.classList.remove("is-hit");
        void sides[index].node.offsetWidth; // start the flash again
        sides[index].node.classList.add("is-hit");
      }
    });
    await pause(ms * 0.55);
  }

  async function finish(text, won, ms) {
    if (closed) return;
    line.textContent = text;
    line.classList.remove("b-line--running");
    box.classList.add(won ? "is-taken" : "is-held");
    if (skipped) skipButton?.remove(); else if (skipButton) skipButton.textContent = "Go on"; // it goes on by itself; who is in a hurry may press
    await pause(ms);
  }

  return {
    roll,
    finish,
    skip,
    lost: () => [...lost],
    get skipped() { return skipped; },
    close() { closed = true; wake?.(); box.remove(); },
  };
}
