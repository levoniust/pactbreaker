// highlights.js — the special moments of one game, picked from its events alone.
// Pure functions: no page, no DOM, no network. Never invents: every line comes from an event.

function isObj(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }
function isInt(value) { return typeof value === "number" && Number.isInteger(value); }
function isNum(value) { return typeof value === "number" && Number.isFinite(value); }

function stakeOf(terms, seat) {
  if (!isObj(terms) || !isObj(terms.stakes) || !isInt(seat)) return 0;
  const value = terms.stakes[seat] ?? terms.stakes[String(seat)];
  return isNum(value) && value > 0 ? value : 0;
}

function armiesWord(n) { return `${n} ${n === 1 ? "army" : "armies"}`; }

// The kinds, in the order the task lists them. One moment per kind at most.
const UNLIKELY_MIN = 0.6; // a fight only counts as unlikely from here on
const BEATEN_MIN = 2; // a beating only counts from two armies down
const DECIDING_MIN = 2; // a round only decides the game from two lands gained

/** `world` (territories with name and region, regions with name and bonus) gives the places their names. */
export function highlights(events, names, world = null) {
  if (!Array.isArray(events)) return [];
  const lands = new Map((Array.isArray(world?.territories) ? world.territories : []).filter(isObj).map((t) => [t.id, t]));
  const landName = (id) => (typeof lands.get(id)?.name === "string" && lands.get(id).name) || `land ${id}`;
  const nameOf = (seat) => {
    if (Array.isArray(names) && isInt(seat) && seat >= 0 && typeof names[seat] === "string" && names[seat]) {
      return names[seat];
    }
    return isInt(seat) && seat >= 0 ? `Player ${seat + 1}` : "Someone";
  };

  let unlikely = null; // the most unlikely win or loss of a battle
  let beaten = null; // the biggest army beaten in one fight
  let broken = null; // the pact broken with the biggest stake
  let kept = null; // a pact kept to the end although a stake was on it
  let region = null; // a whole region won and lost again
  const knockouts = []; // every player knocked out
  let plague = null; // the Black Death's worst round
  let currentAttack = null; // the attack_started of the attack now running
  const pacts = new Map(); // pact id -> {a, b, terms, round}
  const roundGains = new Map(); // round -> Map(seat -> lands gained)
  const roundEndNo = new Map(); // round -> the no of its round_ended
  const owner = new Map(); // land -> seat, as far as the events tell
  const held = new Map(); // region -> {seat, round} while one player has all of it
  const regionOf = (id) => (Array.isArray(world?.regions) ? world.regions : []).find((entry) => isObj(entry) && entry.id === id);
  const holderOf = (regionId) => {
    const members = [...lands.values()].filter((t) => t.region === regionId);
    const first = members.length ? owner.get(members[0].id) : undefined;
    return isInt(first) && members.every((t) => owner.get(t.id) === first) ? first : null;
  };
  let overEvent = null;

  for (const ev of events) {
    if (!isObj(ev) || !isInt(ev.no)) continue;
    const data = isObj(ev.data) ? ev.data : {};
    const round = isInt(ev.round) ? ev.round : null;
    switch (ev.type) {
      case "game_started":
        if (Array.isArray(data.owner)) data.owner.forEach((seat, id) => { if (isInt(seat)) owner.set(id, seat); });
        for (const id of new Set([...lands.values()].map((t) => t.region))) {
          const seat = holderOf(id);
          if (seat !== null) held.set(id, { seat, round: 1 });
        }
        break;
      case "attack_started":
        currentAttack = { defender: isInt(data.defender) ? data.defender : null };
        break;
      case "attack_ended": {
        const chance = isNum(data.chance) ? data.chance : null;
        const captured = typeof data.captured === "boolean" ? data.captured : null;
        if (chance !== null && captured !== null && chance >= 0 && chance <= 1) {
          const extreme = captured ? 1 - chance : chance;
          if (extreme >= UNLIKELY_MIN && (!unlikely || extreme > unlikely.extreme)) {
            unlikely = {
              extreme, no: ev.no, captured, chance,
              to: isInt(data.to) ? data.to : null,
              attacker: isInt(ev.seat) ? ev.seat : null,
              defender: isInt(currentAttack?.defender) ? currentAttack.defender : null,
            };
          }
        }
        const killed = isNum(data.killed) ? data.killed : 0;
        if (killed >= BEATEN_MIN && (!beaten || killed > beaten.killed)) {
          beaten = {
            killed, no: ev.no,
            attacker: isInt(ev.seat) ? ev.seat : null,
            defender: isInt(currentAttack?.defender) ? currentAttack.defender : null,
            to: isInt(data.to) ? data.to : null,
          };
        }
        currentAttack = null;
        break;
      }
      case "conquered": {
        const to = isInt(data.to) ? data.to : null;
        const previous = isInt(data.previous_owner) ? data.previous_owner : null;
        const taker = isInt(ev.seat) ? ev.seat : null;
        if (to !== null && taker !== null) {
          if (previous !== null && previous !== taker && round !== null) {
            if (!roundGains.has(round)) roundGains.set(round, new Map());
            const gains = roundGains.get(round);
            gains.set(taker, (gains.get(taker) || 0) + 1);
          }
          owner.set(to, taker);
          const id = lands.get(to)?.region;
          const before = held.get(id);
          const now = holderOf(id);
          if (before && now !== before.seat) {
            held.delete(id);
            const bonus = Number(regionOf(id)?.bonus) || 0;
            const long = round !== null ? round - before.round : 0;
            if (!region || bonus * 100 + long > region.weight) {
              region = { weight: bonus * 100 + long, no: ev.no, id, seat: before.seat, lost_to: taker, from: before.round, bonus };
            }
          }
          if (now !== null && !held.has(id)) held.set(id, { seat: now, round: round ?? 1 });
        }
        break;
      }
      case "pact_signed":
        if (isInt(data.pact_id)) {
          pacts.set(data.pact_id, {
            a: isInt(data.a) ? data.a : null, b: isInt(data.b) ? data.b : null,
            terms: isObj(data.terms) ? data.terms : {}, round,
          });
        }
        break;
      case "pact_broken": {
        const by = isInt(data.by) ? data.by : null;
        const victim = isInt(data.victim) ? data.victim : null;
        const terms = isObj(data.terms) ? data.terms : pacts.get(data.pact_id)?.terms || {};
        const stake = stakeOf(terms, by); // only the breaker loses the stake
        if (by !== null && victim !== null && (!broken || stake > broken.stake)) {
          broken = { stake, no: ev.no, by, victim };
        }
        break;
      }
      case "pact_ended": {
        if (data.reason !== "time") break; // only the agreed date counts as "to the end"
        const pact = pacts.get(data.pact_id);
        if (!pact || pact.a === null || pact.b === null) break;
        const credited = Array.isArray(data.kept) ? data.kept : [];
        if (!credited.includes(pact.a) || !credited.includes(pact.b)) break;
        const stake = Math.max(stakeOf(pact.terms, pact.a), stakeOf(pact.terms, pact.b));
        if (stake > 0 && (!kept || stake > kept.stake)) {
          kept = { stake, no: ev.no, a: pact.a, b: pact.b };
        }
        break;
      }
      case "eliminated":
        if (isInt(data.seat)) knockouts.push({ no: ev.no, seat: data.seat, by: isInt(data.by) ? data.by : null, round });
        break;
      case "black_death": {
        const loss = isNum(data.loss) ? data.loss : 0;
        const seat = isInt(data.seat) ? data.seat : (isInt(ev.seat) ? ev.seat : null);
        for (const id of Array.isArray(data.emptied) ? data.emptied : []) owner.delete(id);
        if (loss > 0 && seat !== null && (!plague || loss > plague.loss)) {
          plague = { loss, no: ev.no, seat, round };
        }
        break;
      }
      case "round_ended":
        if (round !== null) roundEndNo.set(round, ev.no);
        break;
      case "game_over":
        overEvent = ev;
        break;
      default:
        break;
    }
  }

  // the round that decided the game: the largest gain of the one who won it
  const winnerSeat = isObj(overEvent?.data) && isInt(overEvent.data.winner) ? overEvent.data.winner : null;
  let deciding = null;
  for (const [round, gains] of roundGains) {
    for (const [seat, count] of gains) {
      if (seat === winnerSeat && count >= DECIDING_MIN && (!deciding || count > deciding.count)) {
        let no = roundEndNo.get(round);
        if (no === undefined) {
          no = null;
          for (const ev of events) {
            if (isObj(ev) && isInt(ev.no) && ev.type === "conquered" && isInt(ev.round) && ev.round === round && isInt(ev.seat) && ev.seat === seat) no = ev.no;
          }
        }
        if (no !== null) deciding = { count, no, round, seat };
      }
    }
  }

  const found = [];
  const used = new Set();
  const push = (candidate, title, text) => {
    if (!candidate || used.has(candidate.no)) return;
    used.add(candidate.no);
    found.push({ no: candidate.no, title, text });
  };

  if (unlikely) {
    const pct = Math.round(unlikely.chance * 100);
    const place = unlikely.to !== null ? landName(unlikely.to) : "a land";
    if (unlikely.captured) {
      push(unlikely, "The unlikely win",
        `${nameOf(unlikely.attacker)} took ${place}${unlikely.defender !== null ? ` from ${nameOf(unlikely.defender)}` : ""} with only a ${pct} % chance.`);
    } else {
      push(unlikely, "The unlikely loss",
        `${nameOf(unlikely.attacker)} lost at ${place}${unlikely.defender !== null ? ` against ${nameOf(unlikely.defender)}` : ""} despite a ${pct} % chance.`);
    }
  }
  if (beaten) {
    push(beaten, "The biggest army beaten",
      `${nameOf(beaten.attacker)} beat ${beaten.defender !== null ? `${nameOf(beaten.defender)}'s ` : ""}${armiesWord(beaten.killed)} at ${beaten.to !== null ? landName(beaten.to) : "a land"}.`);
  }
  if (broken) {
    push(broken, `${nameOf(broken.by)} breaks ${nameOf(broken.victim)}'s pact`,
      broken.stake > 0
        ? `${nameOf(broken.by)} broke the pact with ${nameOf(broken.victim)}; ${armiesWord(broken.stake)} went to ${nameOf(broken.victim)}.`
        : `${nameOf(broken.by)} broke the pact with ${nameOf(broken.victim)}.`);
  }
  if (kept) {
    push(kept, "A promise kept to the end",
      `${nameOf(kept.a)} and ${nameOf(kept.b)} kept the pact to the end; the ${armiesWord(kept.stake)} came back.`);
  }
  if (region) {
    const name = typeof regionOf(region.id)?.name === "string" ? regionOf(region.id).name : "a region";
    push(region, "A whole region lost again",
      `${nameOf(region.seat)} held all of ${name} (+${region.bonus}) from round ${region.from} until ${nameOf(region.lost_to)} broke in.`);
  }
  if (deciding) {
    push(deciding, "The winner's biggest round",
      `${nameOf(deciding.seat)} took ${deciding.count} lands in round ${deciding.round}.`);
  }
  if (plague) {
    push(plague, "The Black Death's worst round",
      `The Black Death took ${armiesWord(plague.loss)} from ${nameOf(plague.seat)}${plague.round !== null ? ` in round ${plague.round}` : ""}.`);
  }

  for (const knockout of knockouts.reverse()) { // the last ones first, as long as there is room
    if (found.length >= 8) break;
    push(knockout, `${nameOf(knockout.seat)} is out`,
      `${knockout.by !== null ? `${nameOf(knockout.by)} knocked out ${nameOf(knockout.seat)}` : `${nameOf(knockout.seat)} lost the last land`}${knockout.round !== null ? ` in round ${knockout.round}` : ""}.`);
  }

  if (!found.length && isObj(overEvent)) {
    const data = isObj(overEvent.data) ? overEvent.data : {};
    const winner = isInt(data.winner) ? data.winner : null;
    const rounds = isInt(overEvent.round) ? overEvent.round : null;
    return [{
      no: overEvent.no,
      title: "The game ends",
      text: winner !== null
        ? `${nameOf(winner)} won the game${rounds !== null ? ` in ${rounds} rounds` : ""}.`
        : `No winner${rounds !== null ? ` after ${rounds} rounds` : ""}.`,
    }];
  }

  found.sort((a, b) => a.no - b.no);
  return found.slice(0, 8);
}