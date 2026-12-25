function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

// fog of war: null is "not known", never 0; a land stays unknown until a view or an event says its number
function knownNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function clone(value) {
  if (Array.isArray(value)) {
    return value.map(clone);
  }
  if (isPlainObject(value)) {
    const out = {};
    for (const key of Object.keys(value)) {
      out[key] = clone(value[key]);
    }
    return out;
  }
  return value;
}

export const MARKS = ["●", "◆", "▲", "■", "★", "✦"]; // the seat's sign everywhere: map, chat, lists

function markFor(seat) {
  return isInt(seat) && seat >= 0 ? MARKS[seat % MARKS.length] : "?";
}

function emptyBoard(world) {
  return {
    seats: [],
    owner: [],
    armies: [],
    reserved: [],
    round: 1,
    turn: null,
    phase: "placement",
    pacts: new Map(),
    world: clone(world === undefined ? null : world),
    winner: null,
    lastNo: 0,
  };
}

function cloneBoard(board) {
  const source = isPlainObject(board) ? board : {};
  const pacts = new Map();
  if (source.pacts instanceof Map) {
    for (const [key, value] of source.pacts.entries()) {
      pacts.set(key, clone(value));
    }
  } else if (Array.isArray(source.pacts)) {
    for (const pact of source.pacts) {
      if (isPlainObject(pact) && isInt(pact.id)) {
        pacts.set(pact.id, clone(pact));
      }
    }
  }
  return {
    seats: Array.isArray(source.seats) ? clone(source.seats) : [],
    owner: Array.isArray(source.owner) ? source.owner.slice() : [],
    armies: Array.isArray(source.armies) ? source.armies.slice() : [],
    reserved: Array.isArray(source.reserved) ? source.reserved.slice() : [],
    round: isInt(source.round) ? source.round : 1,
    turn: isInt(source.turn) ? source.turn : null,
    phase: typeof source.phase === "string" ? source.phase : "placement",
    pacts,
    world: source.world === undefined ? null : source.world,
    winner: source.winner === undefined ? null : source.winner,
    lastNo: isInt(source.lastNo) ? source.lastNo : 0,
  };
}

function seatName(board, seat, themeNames) {
  if (isInt(seat) && Array.isArray(themeNames)) {
    const named = themeNames[seat];
    if (typeof named === "string" && named) {
      return named;
    }
  }
  if (isInt(seat) && isPlainObject(themeNames)) {
    const named = themeNames[seat] ?? themeNames[String(seat)];
    if (typeof named === "string" && named) {
      return named;
    }
  }
  if (isInt(seat) && Array.isArray(board?.seats)) {
    const found = board.seats.find((entry) => isInt(entry?.seat) && entry.seat === seat);
    if (found && typeof found.name === "string" && found.name) {
      return found.name;
    }
  }
  return isInt(seat) ? `Player ${seat + 1}` : "Someone";
}

function territoryName(board, id) {
  if (isInt(id) && Array.isArray(board?.world?.territories)) {
    const found = board.world.territories.find((entry) => isPlainObject(entry) && entry.id === id);
    if (found && typeof found.name === "string" && found.name) {
      return found.name;
    }
  }
  return isInt(id) ? `Land ${id + 1}` : "a land";
}

function armiesWord(count) {
  return count === 1 ? "1 army" : `${count} armies`;
}

function territoryPairs(value) {
  if (!Array.isArray(value)) {
    return [];
  }
  const out = [];
  for (const entry of value) {
    if (Array.isArray(entry) && isInt(entry[0]) && typeof entry[1] === "number") {
      out.push([entry[0], entry[1]]);
    } else if (isPlainObject(entry) && isInt(entry.territory) && typeof entry.armies === "number") {
      out.push([entry.territory, entry.armies]);
    } else if (isPlainObject(entry) && isInt(entry.t) && typeof entry.n === "number") {
      out.push([entry.t, entry.n]);
    }
  }
  return out;
}

function changeArmies(board, id, delta) {
  if (isInt(id) && id >= 0 && id < board.armies.length && typeof delta === "number") {
    if (!knownNumber(board.armies[id])) return; // unknown stays unknown
    board.armies[id] += delta;
  }
}

function loseArmies(board, id, value) {
  if (!isInt(id) || id < 0 || id >= board.armies.length) return;
  if (knownNumber(value)) changeArmies(board, id, -value);
  else board.armies[id] = null; // a redacted number: not known
}

function classifyTurnStarted(board, data, round) {
  if (typeof data.best_chance === "number" && data.best_chance > 0) {
    return "reinforce";
  }
  if (board.phase !== "placement") {
    return "reinforce";
  }
  if (round > 1) {
    return "reinforce";
  }
  return "placement";
}

export function boardFromView(view) {
  if (!isPlainObject(view)) {
    return emptyBoard(null);
  }
  const board = emptyBoard(view.world ?? null);

  const players = Array.isArray(view.players) ? view.players : Array.isArray(view.seats) ? view.seats : [];
  board.seats = players
    .filter((entry) => isPlainObject(entry) && isInt(entry.seat))
    .map((entry) => ({
      seat: entry.seat,
      name: typeof entry.name === "string" && entry.name ? entry.name : `Player ${entry.seat + 1}`,
      alive: entry.alive === undefined ? true : Boolean(entry.alive),
      mark: markFor(entry.seat),
    }))
    .sort((a, b) => a.seat - b.seat);

  if (Array.isArray(view.territories)) {
    const territories = view.territories
      .filter((entry) => isPlainObject(entry) && isInt(entry.id))
      .sort((a, b) => a.id - b.id);
    board.owner = territories.map((entry) => (entry.owner === undefined ? null : entry.owner));
    board.armies = territories.map((entry) => (knownNumber(entry.armies) ? entry.armies : null));
    board.reserved = territories.map((entry) => (typeof entry.reserved === "number" ? entry.reserved : 0));
  } else if (Array.isArray(view.owner)) {
    board.owner = view.owner.slice();
    board.armies = Array.isArray(view.armies) ? view.armies.slice() : view.owner.map(() => 0);
    board.reserved = Array.isArray(view.reserved) ? view.reserved.slice() : view.owner.map(() => 0);
  }

  if (isInt(view.round)) {
    board.round = view.round;
  } else if (isInt(view.turn?.round)) {
    board.round = view.turn.round;
  }
  if (isInt(view.turn?.seat)) {
    board.turn = view.turn.seat;
  } else if (isInt(view.turn)) {
    board.turn = view.turn;
  }
  if (typeof view.phase === "string" && view.phase) {
    board.phase = view.phase;
  } else if (typeof view.turn?.phase === "string" && view.turn.phase) {
    board.phase = view.turn.phase;
  }
  board.winner = view.winner === undefined ? null : view.winner;
  if (Array.isArray(view.events) && view.events.length) {
    const last = view.events[view.events.length - 1];
    if (isInt(last?.no)) {
      board.lastNo = last.no;
    }
  }
  if (!isInt(board.lastNo) || board.lastNo === 0) {
    if (isInt(view.lastNo)) {
      board.lastNo = view.lastNo;
    } else if (isInt(view.number)) {
      board.lastNo = view.number;
    }
  }
  if (Array.isArray(view.pacts)) {
    for (const pact of view.pacts) {
      if (!isPlainObject(pact)) {
        continue;
      }
      const id = isInt(pact.id) ? pact.id : isInt(pact.pact_id) ? pact.pact_id : null;
      if (id !== null) {
        board.pacts.set(id, clone(pact));
      }
    }
  }
  return board;
}

export function apply(board, event) {
  if (!isPlainObject(board)) {
    return emptyBoard(null);
  }
  const next = cloneBoard(board);
  if (!isPlainObject(event) || typeof event.type !== "string") {
    if (isPlainObject(event) && isInt(event.no)) {
      next.lastNo = event.no;
    }
    return next;
  }
  if (isInt(event.no)) {
    next.lastNo = event.no;
  }
  if (isInt(event.round)) {
    next.round = event.round;
  }
  if (isInt(event.seat)) {
    next.turn = event.seat;
  }
  const data = isPlainObject(event.data) ? event.data : {};

  switch (event.type) {
    case "game_started": {
      next.seats = Array.isArray(data.names)
        ? data.names.map((name, seat) => ({
            seat,
            name: typeof name === "string" && name ? name : `Player ${seat + 1}`,
            alive: true,
            mark: markFor(seat),
          }))
        : next.seats;
      if (Array.isArray(data.owner)) {
        next.owner = data.owner.slice();
      }
      if (Array.isArray(data.armies)) {
        next.armies = data.armies.map((count) => (knownNumber(count) ? count : null));
      }
      next.reserved = next.owner.map(() => 0);
      next.pacts = new Map();
      next.winner = null;
      next.phase = "placement";
      if (isInt(event.seat)) {
        next.turn = event.seat;
      } else if (isInt(data.order?.[0])) {
        next.turn = data.order[0];
      }
      break;
    }
    case "turn_started": {
      next.phase = classifyTurnStarted(next, data, next.round);
      break;
    }
    case "placed": {
      for (const entry of Array.isArray(data.placements) ? data.placements : []) {
        if (isPlainObject(entry) && isInt(entry.territory)) {
          if (entry.armies === null) next.armies[entry.territory] = null; // a redacted number: not known
          else changeArmies(next, entry.territory, entry.armies);
        }
      }
      if (next.phase === "reinforce") {
        next.phase = "attack";
      }
      break;
    }
    case "attack_started":
    case "roll":
    case "attack_ended": {
      next.phase = "attack";
      if (event.type === "roll") {
        loseArmies(next, data.from, data.attack_loss);
        loseArmies(next, data.to, data.defend_loss);
      }
      if (event.type === "attack_ended" && (data.lost === null || data.killed === null)) { // a fight in the fog: nobody told how many are left
        for (const land of [data.from, data.to]) if (isInt(land) && land < next.armies.length) next.armies[land] = null;
      }
      break;
    }
    case "conquered": {
      if (knownNumber(data.armies)) {
        changeArmies(next, data.from, -data.armies);
      } else {
        loseArmies(next, data.from, data.armies);
      }
      if (isInt(data.to)) {
        next.armies[data.to] = knownNumber(data.armies) ? data.armies : null;
      }
      if (isInt(data.to) && data.to >= 0 && data.to < next.owner.length) {
        next.owner[data.to] = isInt(event.seat) ? event.seat : isInt(data.attacker) ? data.attacker : next.owner[data.to];
      }
      next.phase = "attack";
      break;
    }
    case "moved": {
      if (knownNumber(data.armies)) {
        changeArmies(next, data.from, -data.armies);
        changeArmies(next, data.to, data.armies);
      } else {
        loseArmies(next, data.from, data.armies);
        loseArmies(next, data.to, data.armies);
      }
      next.phase = "move";
      break;
    }
    case "armies_left": {
      for (const [id, count] of territoryPairs(data.territories)) {
        changeArmies(next, id, -count);
      }
      break;
    }
    case "black_death":
    case "final_plague": {
      for (const [id, count] of territoryPairs(data.territories)) {
        changeArmies(next, id, -count);
      }
      if (Array.isArray(data.emptied)) {
        for (const id of data.emptied) {
          if (isInt(id) && id >= 0 && id < next.owner.length) {
            next.owner[id] = null;
            next.armies[id] = 0;
          }
        }
      }
      break;
    }
    case "eliminated": {
      const seat = isInt(data.seat) ? data.seat : isInt(event.seat) ? event.seat : null;
      const entry = seat === null ? undefined : next.seats.find((candidate) => candidate.seat === seat);
      if (entry) {
        entry.alive = false;
      }
      break;
    }
    case "pact_signed": {
      const id = isInt(data.pact_id) ? data.pact_id : isInt(data.id) ? data.id : null;
      if (id !== null) {
        const terms = isPlainObject(data.terms) ? clone(data.terms) : {};
        next.pacts.set(id, {
          id,
          a: data.a ?? null,
          b: data.b ?? null,
          terms,
          signed_round: isInt(event.round) ? event.round : next.round,
          last_round: isInt(terms.rounds) && isInt(event.round) ? event.round + terms.rounds : null,
          status: "active",
          broken_by: null,
        });
      }
      break;
    }
    case "pact_ended": {
      const pact = next.pacts.get(data.pact_id);
      if (pact) {
        if (pact.status !== "broken") {
          const deadParty = data.reason === "eliminated" && [pact.a, pact.b].some((seat) => {
            const entry = next.seats.find((candidate) => candidate.seat === seat);
            return Boolean(entry) && !entry.alive;
          });
          pact.status = deadParty ? "void" : "ended";
        }
        if (typeof data.reason === "string") {
          pact.reason = data.reason;
        }
        if (Array.isArray(data.kept)) {
          pact.kept = clone(data.kept);
        }
      }
      break;
    }
    case "pact_broken": {
      const pact = next.pacts.get(data.pact_id);
      if (pact) {
        if (pact.status !== "broken") {
          pact.broken_by = data.by ?? null;
        }
        pact.status = "broken";
        if (isPlainObject(data.terms) && !isPlainObject(pact.terms)) {
          pact.terms = clone(data.terms);
        }
      }
      break;
    }
    case "game_over": {
      next.winner = data.winner === undefined ? null : data.winner;
      next.phase = "over";
      break;
    }
    default:
      break;
  }
  return next;
}

export function boardAt(world, events, no) {
  let target = 0;
  if (isInt(no)) {
    target = no;
  } else if (Array.isArray(events) && events.length) {
    const last = events[events.length - 1];
    if (isInt(last?.no)) {
      target = last.no;
    }
  }
  let board = emptyBoard(world);
  if (!Array.isArray(events)) {
    return board;
  }
  for (const event of events) {
    if (isPlainObject(event) && isInt(event.no) && event.no > target) {
      continue;
    }
    board = apply(board, event);
  }
  return board;
}

function kindWord(terms) {
  const kind = isPlainObject(terms) ? terms.kind : undefined;
  if (kind === "shared_border") {
    return "shared border";
  }
  if (kind === "joint_target") {
    return "joint target";
  }
  if (kind === "end_pact") {
    return "end pact";
  }
  if (typeof kind === "string" && kind) {
    return kind;
  }
  return "pact";
}

function reasonWord(reason) {
  if (reason === "time") {
    return "time ran out";
  }
  if (reason === "agreed") {
    return "the players agreed to end it";
  }
  if (reason === "replaced") {
    return "it was replaced";
  }
  if (reason === "last_two") {
    return "only two players were left";
  }
  if (reason === "eliminated") {
    return "a player was knocked out";
  }
  return typeof reason === "string" && reason ? reason : "it ended";
}

export function describe(event, board, themeNames) {
  if (!isPlainObject(event) || typeof event.type !== "string") {
    return "";
  }
  const safeBoard = isPlainObject(board) ? board : null;
  const data = isPlainObject(event.data) ? event.data : {};
  const name = (seat) => seatName(safeBoard, seat, themeNames);
  const land = (id) => territoryName(safeBoard, id);

  switch (event.type) {
    case "game_started": {
      const count = Array.isArray(data.names) ? data.names.length : 0;
      return count ? `The game begins with ${count} players.` : "The game begins.";
    }
    case "turn_started":
      return `${name(event.seat)} is on turn (round ${isInt(event.round) ? event.round : 1}).`;
    case "placed": {
      const placements = Array.isArray(data.placements) ? data.placements : [];
      const total = placements.reduce(
        (sum, entry) => sum + (isPlainObject(entry) && knownNumber(entry.armies) ? entry.armies : 0),
        0,
      );
      if (!placements.length) {
        return `${name(event.seat)} places no armies.`;
      }
      if (placements.some((entry) => !isPlainObject(entry) || entry.armies === null)) {
        return placements.length === 1 && isPlainObject(placements[0]) && isInt(placements[0].territory)
          ? `${name(event.seat)} places armies on ${land(placements[0].territory)}.`
          : `${name(event.seat)} places armies on ${placements.length} lands.`;
      }
      if (placements.length === 1 && isPlainObject(placements[0]) && isInt(placements[0].territory)) {
        return `${name(event.seat)} places ${armiesWord(total)} on ${land(placements[0].territory)}.`;
      }
      return `${name(event.seat)} places ${armiesWord(total)} on ${placements.length} lands.`;
    }
    case "attack_started": // the end of the attack tells it all
      return "";
    case "roll":
      return "";
    case "conquered": {
      const from = data.previous_owner === null || data.previous_owner === undefined ? "empty land" : name(data.previous_owner);
      return from === "empty land" ? `${name(event.seat)} walked into empty ${land(data.to)}.` : `${name(event.seat)} took ${land(data.to)} from ${from}.`;
    }
    case "attack_ended": {
      const lost = data.lost === null ? null : (isInt(data.lost) ? data.lost : 0);
      const killed = data.killed === null ? null : (isInt(data.killed) ? data.killed : 0);
      if (data.captured) return ""; // "conquered" has said it
      if (lost === null || killed === null) {
        const defender = Array.isArray(safeBoard?.owner) ? safeBoard.owner[data.to] : null;
        return `${name(event.seat)} fought ${name(defender)} for ${land(data.to)}.`;
      }
      return `${name(event.seat)} attacked ${land(data.to)} and did not take it (lost ${lost}, beat ${killed}).`;
    }
    case "moved": {
      const count = data.armies === null ? null : (isInt(data.armies) ? data.armies : 0);
      return `${name(event.seat)} moves ${count === null ? "armies" : armiesWord(count)} from ${land(data.from)} to ${land(data.to)}.`;
    }
    case "talked":
      return `${name(data.from)} talked privately with ${name(data.to)}.`;
    case "message": {
      const to = data.to === "all" ? "everyone" : name(data.to);
      if (typeof data.text === "string" && data.text) {
        return `${name(data.from)} messaged ${to}: "${data.text}".`;
      }
      return `${name(data.from)} messaged ${to}.`;
    }
    case "reply": {
      if (typeof data.text === "string" && data.text) {
        return `${name(data.from)} replied to ${name(data.to)}: "${data.text}".`;
      }
      return `${name(data.from)} stayed silent towards ${name(data.to)}.`;
    }
    case "offer":
      return `${name(data.from)} offered ${name(data.to)} a ${kindWord(data.terms)} pact.`;
    case "answer": {
      if (data.answer === "accept") {
        return `${name(data.from)} accepted ${name(data.to)}'s offer.`;
      }
      if (data.answer === "refuse") {
        return `${name(data.from)} refused ${name(data.to)}'s offer.`;
      }
      if (data.answer === "counter") {
        return `${name(data.from)} made a counter-offer to ${name(data.to)}.`;
      }
      return `${name(data.from)} answered ${name(data.to)}.`;
    }
    case "pact_signed": {
      const secret = isPlainObject(data.terms) && data.terms.secret ? "secret " : "";
      return `${name(data.a)} and ${name(data.b)} signed a ${secret}${kindWord(data.terms)} pact.`;
    }
    case "pact_conflict":
      return `${name(event.seat)} now has two pacts that contradict each other.`;
    case "armies_left": {
      const pairs = territoryPairs(data.territories);
      const total = pairs.reduce((sum, pair) => sum + pair[1], 0);
      return pairs.length
        ? `${name(isInt(data.seat) ? data.seat : event.seat)} took ${armiesWord(total)} off the map.`
        : `${name(isInt(data.seat) ? data.seat : event.seat)} took armies off the map.`;
    }
    case "pact_broken": {
      const why = data.why === "attack" ? " by attacking" : data.why === "shared_border" ? " over a shared border" : data.why === "joint_target" ? " without trying against the target" : "";
      return `${name(data.by)} broke a ${kindWord(data.terms)} pact with ${name(data.victim)}${why}.`;
    }
    case "pact_ended": {
      const pact = safeBoard?.pacts instanceof Map ? safeBoard.pacts.get(data.pact_id) : undefined;
      if (pact && isInt(pact.a) && isInt(pact.b)) {
        return `${name(pact.a)} and ${name(pact.b)}'s ${kindWord(pact.terms)} pact ended: ${reasonWord(data.reason)}.`;
      }
      return `A pact ended: ${reasonWord(data.reason)}.`;
    }
    case "black_death": {
      const who = name(isInt(data.seat) ? data.seat : event.seat);
      const loss = data.loss === null ? null : (isInt(data.loss) ? data.loss : territoryPairs(data.territories).reduce((sum, pair) => sum + pair[1], 0));
      return loss === null ? `${who} loses armies to the Black Death.` : `${who} loses ${armiesWord(loss)} to the Black Death.`;
    }
    case "final_plague": {
      const values = isPlainObject(data.losses) ? Object.values(data.losses) : [];
      const total = values.reduce((sum, value) => sum + (knownNumber(value) ? value : 0), 0);
      const round = isInt(data.round) ? data.round : isInt(event.round) ? event.round : 1;
      return values.some((value) => value === null)
        ? `The Final Plague takes armies in round ${round}.`
        : `The Final Plague takes ${armiesWord(total)} in round ${round}.`;
    }
    case "eliminated": {
      if (isInt(data.by)) {
        return `${name(data.seat)} was knocked out by ${name(data.by)}.`;
      }
      return `${name(data.seat)} is out of the game.`;
    }
    case "fallback":
      return `${name(isInt(data.seat) ? data.seat : event.seat)} gave no usable answer, so the game played a safe move.`;
    case "turn_ended":
      return "";
    case "round_ended":
      return `Round ${isInt(data.round) ? data.round : isInt(event.round) ? event.round : 1} ends.`;
    case "game_over":
      return isInt(data.winner) ? `${name(data.winner)} wins the game.` : "The game ends with no winner.";
    case "dice_revealed":
      return "";
    case "dice_changed":
      return "The dice change in this copy.";
    default:
      return "";
  }
}

const IMPORTANT = new Set([
  "conquered",
  "pact_signed",
  "pact_broken",
  "eliminated",
  "black_death",
  "final_plague",
  "game_over",
  "message",
  "reply",
  "offer",
  "answer",
  "talked",
]);

export function important(event) {
  return isPlainObject(event) && typeof event.type === "string" && IMPORTANT.has(event.type);
}
