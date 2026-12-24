// Advice for newcomers, from what this seat may know only.
// Pure: no DOM, no server. A board is the shape boardFromView makes:
// {owner: [], armies: [] (null = not known), reserved: [],
//  world: {territories: [{id, name, region}], regions: [{id, name}], edges: [[a, b], ...]}}
// Both functions return an object with a one-sentence `reason`, or null
// when there is no suggestion worth having.
function isInt(value) {
  return Number.isInteger(value);
}
function isNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}
function territoryName(board, id) {
  const found = Array.isArray(board?.world?.territories)
    ? board.world.territories.find((entry) => entry && entry.id === id)
    : null;
  return found && typeof found.name === "string" && found.name ? found.name : "Land " + (id + 1);
}
function regionName(board, regionId) {
  const found = Array.isArray(board?.world?.regions)
    ? board.world.regions.find((entry) => entry && entry.id === regionId)
    : null;
  return found && typeof found.name === "string" && found.name ? found.name : "Region " + (regionId + 1);
}
function neighboursOf(board, id) {
  const out = [];
  for (const edge of Array.isArray(board?.world?.edges) ? board.world.edges : []) {
    if (!Array.isArray(edge) || edge.length < 2) continue;
    if (edge[0] === id) out.push(edge[1]);
    else if (edge[1] === id) out.push(edge[0]);
  }
  return [...new Set(out)];
}
function regionMissing(board, seat, regionId) {
  const members = (Array.isArray(board?.world?.territories) ? board.world.territories : [])
    .filter((entry) => entry && entry.region === regionId);
  if (!members.length) return null;
  return members.filter((entry) => board.owner?.[entry.id] !== seat).length;
}
function regionOf(board, id) {
  const found = Array.isArray(board?.world?.territories)
    ? board.world.territories.find((entry) => entry && entry.id === id)
    : null;
  return found && isInt(found.region) ? found.region : null;
}
function freeArmies(board, id) {
  const armies = board?.armies?.[id];
  if (!isNum(armies)) return null;
  const reserved = isNum(board?.reserved?.[id]) ? board.reserved[id] : 0;
  return Math.max(0, Math.floor(armies) - Math.max(1, Math.floor(reserved) + 1));
}
function chanceOf(entry) {
  if (isNum(entry)) return entry;
  if (entry && typeof entry === "object") {
    for (const key of ["chance", "odds", "probability", "win_chance"]) {
      if (isNum(entry[key])) return entry[key];
    }
  }
  return null;
}
function oddsEntries(odds) {
  if (odds instanceof Map) {
    const out = [];
    for (const [key, value] of odds) {
      const parts = String(key).split(/[|,:]/);
      if (parts.length >= 2 && isInt(Number(parts[0])) && isInt(Number(parts[1]))) {
        out.push({ from: Number(parts[0]), to: Number(parts[1]), chance: chanceOf(value) });
      }
    }
    return out;
  }
  if (Array.isArray(odds)) {
    return odds.filter((entry) => entry && typeof entry === "object")
      .map((entry) => ({
        from: isInt(entry.from) ? entry.from : isInt(entry.attacker) ? entry.attacker : null,
        to: isInt(entry.to) ? entry.to : isInt(entry.target) ? entry.target : null,
        chance: chanceOf(entry),
      }));
  }
  if (odds && typeof odds === "object") {
    const out = [];
    for (const [key, value] of Object.entries(odds)) {
      const parts = key.split(/[|,:]/);
      if (parts.length >= 2 && isInt(Number(parts[0])) && isInt(Number(parts[1]))) {
        out.push({ from: Number(parts[0]), to: Number(parts[1]), chance: chanceOf(value) });
      }
    }
    return out;
  }
  return [];
}
/** 0.998 is not certain: only a sure thing reads 100%. */
export function percentOf(chance) {
  const rounded = Math.round(chance * 100);
  if (rounded === 100 && chance < 1) return ">99%";
  if (rounded === 0 && chance > 0) return "<1%";
  return `${rounded}%`;
}
export function placeAdvice(board, seat, count) {
  if (!board || typeof board !== "object" || !isInt(seat) || !isInt(count) || count <= 0) return null;
  if (!Array.isArray(board.owner) || !Array.isArray(board.armies)) return null;
  const candidates = [];
  for (let id = 0; id < board.owner.length; id += 1) {
    if (board.owner[id] !== seat || !isNum(board.armies[id])) continue;
    const enemies = neighboursOf(board, id).filter((next) => isInt(board.owner?.[next]) && board.owner[next] !== seat);
    if (!enemies.length) continue;
    let gap = 0;
    for (const next of enemies) {
      if (isNum(board.armies[next])) gap += Math.max(0, board.armies[next] - board.armies[id]);
    }
    const region = regionOf(board, id);
    const missing = region === null ? null : regionMissing(board, seat, region);
    candidates.push({ territory: id, armies: Math.floor(board.armies[id]), enemies: enemies.length, gap,
      nearComplete: missing === 1, missing });
  }
  if (!candidates.length) return null;
  candidates.sort((a, b) => {
    if (a.nearComplete !== b.nearComplete) return a.nearComplete ? -1 : 1;
    if (a.enemies !== b.enemies) return b.enemies - a.enemies;
    if (a.gap !== b.gap) return b.gap - a.gap;
    if (a.armies !== b.armies) return a.armies - b.armies;
    return a.territory - b.territory;
  });
  const best = candidates[0];
  const enemyWord = best.enemies === 1 ? "enemy" : "enemies";
  const armyWord = best.armies === 1 ? "army" : "armies";
  const regionPart = best.nearComplete && regionOf(board, best.territory) !== null
    ? `, and its region, ${regionName(board, regionOf(board, best.territory))}, is one land from complete` : "";
  return {
    territory: best.territory,
    armies: best.armies,
    enemies: best.enemies,
    reason: `${territoryName(board, best.territory)}: ${best.enemies} ${enemyWord} next to it, and only ${best.armies} ${armyWord}${regionPart}.`,
  };
}
export function attackAdvice(board, seat, odds) {
  if (!board || typeof board !== "object" || !isInt(seat) || !Array.isArray(board.owner) || !Array.isArray(board.armies)) return null;
  const candidates = [];
  for (const entry of oddsEntries(odds)) {
    if (entry.from === null || entry.to === null || entry.chance === null) continue;
    if (entry.chance < 0.6 - 1e-9) continue;
    if (board.owner[entry.from] !== seat || !isInt(board.owner[entry.to]) && board.owner[entry.to] !== null) continue;
    if (board.owner[entry.to] === seat) continue;
    if (!neighboursOf(board, entry.from).includes(entry.to)) continue;
    const free = freeArmies(board, entry.from);
    if (free === null || free < (board.owner[entry.to] === null ? 1 : 2)) continue; // empty land needs no dice
    const region = regionOf(board, entry.to);
    const completesRegion = region !== null && regionMissing(board, seat, region) === 1;
    candidates.push({ from: entry.from, to: entry.to, chance: entry.chance, completesRegion,
      defenders: isNum(board.armies[entry.to]) ? board.armies[entry.to] : Infinity });
  }
  if (!candidates.length) return null;
  candidates.sort((a, b) => {
    if (a.completesRegion !== b.completesRegion) return a.completesRegion ? -1 : 1;
    if (a.chance !== b.chance) return b.chance - a.chance;
    if (a.defenders !== b.defenders) return a.defenders - b.defenders;
    if (a.from !== b.from) return a.from - b.from;
    return a.to - b.to;
  });
  const best = candidates[0];
  const percent = percentOf(best.chance);
  const regionPart = best.completesRegion && regionOf(board, best.to) !== null
    ? `, and it completes the ${regionName(board, regionOf(board, best.to))} region` : "";
  return {
    from: best.from,
    to: best.to,
    chance: best.chance,
    completesRegion: best.completesRegion,
    reason: `${territoryName(board, best.from)} to ${territoryName(board, best.to)}: ${percent} chance to take it${regionPart}.`,
  };
}
