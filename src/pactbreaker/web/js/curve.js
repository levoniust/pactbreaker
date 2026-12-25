// curve.js — how a game went, as one glowing line per player: the lands they held after every turn.
import { el, svg } from "./ui.js";

const isInt = (value) => Number.isInteger(value);

/** From the events of a game: {turns, counts: Map(seat -> lands after each turn), rounds: [[turn, round]], most}. */
export function landsOverTime(events, seats) {
  let owner = [];
  let turns = 0;
  let round = null;
  const counts = new Map(seats.map((seat) => [seat, []]));
  const rounds = [];
  let noted = "";
  const note = () => { noted = String(owner); for (const [seat, line] of counts) line.push(owner.filter((who) => who === seat).length); };
  for (const event of Array.isArray(events) ? events : []) {
    const data = event?.data || {};
    if (event?.type === "game_started" && Array.isArray(data.owner)) { owner = [...data.owner]; note(); }
    if (!owner.length) continue;
    if (event.type === "turn_started" && isInt(event.round) && event.round !== round) {
      round = event.round;
      if (round > 0) rounds.push([turns, round]);
    }
    if (event.type === "conquered" && isInt(data.to)) owner[data.to] = event.seat;
    if (event.type === "black_death" || event.type === "final_plague") for (const land of data.emptied || []) owner[land] = null;
    if (event.type === "turn_ended" || (event.type === "game_over" && String(owner) !== noted)) { turns += 1; note(); } // the end counts when it came in the middle of a turn
  }
  return { turns, counts, rounds, most: Math.max(1, ...[...counts.values()].flat()) };
}

const W = 520, H = 140, LEFT = 26, RIGHT = 22, TOP = 12, BOTTOM = 20;

/** The picture, or null while there is nothing to tell. `info(seat)` gives {name, mark}. */
export function landsCurve(events, seats, info) {
  const { turns, counts, rounds, most } = landsOverTime(events, seats);
  if (turns < 2) return null;
  const x = (turn) => LEFT + (turn / turns) * (W - LEFT - RIGHT);
  const y = (lands) => TOP + (1 - lands / most) * (H - TOP - BOTTOM);
  const told = seats.map((seat) => `${info(seat).name} from ${counts.get(seat)[0]} to ${counts.get(seat).at(-1)}`).join(", ");
  const root = svg("svg", { class: "g-curve", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Lands of each player over the game: ${told}.` });
  for (const value of [0, most]) {
    root.append(svg("line", { class: "g-curve-grid", x1: LEFT, x2: W - RIGHT, y1: y(value), y2: y(value) }),
      svg("text", { class: "g-curve-word", x: LEFT - 6, y: y(value) + 4, "text-anchor": "end" }, String(value)));
  }
  const step = Math.max(1, Math.ceil(rounds.length / 10));
  rounds.forEach(([turn, round], index) => {
    if (index % step === 0) root.append(svg("text", { class: "g-curve-word", x: x(turn), y: H - 4, "text-anchor": "middle" }, String(round)));
  });
  const ends = []; // two marks at the same height stand side by side
  for (const seat of seats) {
    const line = counts.get(seat);
    const out = line.indexOf(0); // knocked out: the line ends there
    const shown = out > 0 ? line.slice(0, out + 1) : line;
    const points = shown.map((lands, turn) => `${x(turn).toFixed(1)},${y(lands).toFixed(1)}`).join(" ");
    root.append(svg("polyline", { class: `g-curve-line g-seat-${seat}`, points, pathLength: "1" }));
    ends.push([seat, x(shown.length - 1), y(shown.at(-1))]);
  }
  for (const [seat, left, top] of ends) {
    const before = ends.filter(([other, l, t]) => other < seat && Math.abs(l - left) < 12 && Math.abs(t - top) < 12).length;
    root.append(svg("text", { class: `g-curve-mark g-seat-${seat}`, x: left + 5 - before * 14, y: top + 5 }, info(seat).mark));
  }
  return el("figure", { class: "g-curve-box" }, el("figcaption", {}, "Lands, round by round"), root);
}
