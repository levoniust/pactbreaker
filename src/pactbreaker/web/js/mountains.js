// mountains.js — lands that touch on the map but are not joined: the world generator closes some borders
// to make choke points. Whoever looks at the map has to see that there is no way through. Pure.

const spot = (p) => Math.round(p[0] * 10) + "," + Math.round(p[1] * 10);
const pairKey = (a, b) => Math.min(a, b) + "|" + Math.max(a, b);

/** world: {territories: [{id, polygon}], edges: [[a, b]]} -> [{a, b, runs: [[[x, y], ...], ...]}], a < b */
export function closedBorders(world) {
  const lands = (Array.isArray(world?.territories) ? world.territories : [])
    .filter((land) => Number.isInteger(land?.id) && Array.isArray(land.polygon) && land.polygon.length >= 3);
  const edges = Array.isArray(world?.edges) ? world.edges : [];
  if (!edges.length) return []; // a world without any connection is unfinished, not all mountains
  const joined = new Set(edges.filter(Array.isArray).map((edge) => pairKey(edge[0], edge[1])));
  const sides = new Map(); // one piece of outline -> the lands that have it
  const sideKey = (p, q) => [spot(p), spot(q)].sort().join("|");
  const eachSide = (land, fn) => land.polygon.forEach((p, i) => {
    const q = land.polygon[(i + 1) % land.polygon.length];
    if (spot(p) !== spot(q)) fn(p, q);
  });
  for (const land of lands) {
    eachSide(land, (p, q) => {
      const key = sideKey(p, q);
      if (!sides.has(key)) sides.set(key, []);
      sides.get(key).push(land.id);
    });
  }
  const found = new Map();
  for (const land of lands) {
    eachSide(land, (p, q) => {
      const other = sides.get(sideKey(p, q)).find((id) => id > land.id); // every border once, from the smaller id
      if (other === undefined || joined.has(pairKey(land.id, other))) return;
      const key = pairKey(land.id, other);
      if (!found.has(key)) found.set(key, { a: land.id, b: other, runs: [] });
      const runs = found.get(key).runs;
      const last = runs[runs.length - 1];
      if (last && spot(last[last.length - 1]) === spot(p)) last.push(q);
      else runs.push([p, q]);
    });
  }
  for (const border of found.values()) { // the outline may have started in the middle of a border
    const { runs } = border;
    if (runs.length > 1 && spot(runs[runs.length - 1].at(-1)) === spot(runs[0][0])) runs[0] = [...runs.pop(), ...runs[0].slice(1)];
  }
  // two lands that meet in hardly more than a corner: nobody would look for a way there
  const long = (run) => run.slice(1).reduce((sum, q, i) => sum + Math.hypot(q[0] - run[i][0], q[1] - run[i][1]), 0);
  return [...found.values()].filter((border) => border.runs.reduce((sum, run) => sum + long(run), 0) > 0.1);
}

/** Points along a line of points, `step` apart and centred; at least one. */
export function pointsAlong(run, step) {
  const lengths = run.slice(1).map((q, i) => Math.hypot(q[0] - run[i][0], q[1] - run[i][1]));
  const total = lengths.reduce((sum, length) => sum + length, 0);
  const count = Math.max(1, Math.floor(total / step));
  const out = [];
  for (let n = 0; n < count; n += 1) {
    let rest = (total - (count - 1) * step) / 2 + n * step;
    let i = 0;
    while (i < lengths.length - 1 && rest > lengths[i]) { rest -= lengths[i]; i += 1; }
    const share = lengths[i] ? Math.min(1, rest / lengths[i]) : 0;
    out.push([run[i][0] + (run[i + 1][0] - run[i][0]) * share, run[i][1] + (run[i + 1][1] - run[i][1]) * share]);
  }
  return out;
}
