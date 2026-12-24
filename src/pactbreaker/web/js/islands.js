// islands.js — a world of islands has much water between small lands. For the picture only, the islands move
// apart to fill the space there is and grow until they nearly touch. The world itself stays as it is. Pure.

const spot = (p) => Math.round(p[0] * 10) + "," + Math.round(p[1] * 10);

/** Lands that share a corner lie on the same island: [[index, ...], ...] */
export function islandsOf(territories) {
  const parent = territories.map((_, i) => i);
  const root = (i) => { while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; };
  const seen = new Map();
  territories.forEach((land, i) => land.polygon.forEach((p) => {
    const key = spot(p);
    if (seen.has(key)) parent[root(i)] = root(seen.get(key)); else seen.set(key, i);
  }));
  const groups = new Map();
  territories.forEach((_, i) => { const r = root(i); if (!groups.has(r)) groups.set(r, []); groups.get(r).push(i); });
  return [...groups.values()];
}

/** Push circles apart inside a box until none overlap; null when they do not fit. */
function settle(start, radii, width, height) {
  const at = start.map((p) => [...p]);
  for (let round = 0; round < 160; round += 1) {
    let moved = 0;
    for (let i = 0; i < at.length; i += 1) {
      for (let j = i + 1; j < at.length; j += 1) {
        const dx = at[j][0] - at[i][0];
        const dy = at[j][1] - at[i][1];
        const far = Math.hypot(dx, dy) || 1e-6;
        const short = radii[i] + radii[j] - far;
        if (short <= 0) continue;
        moved = Math.max(moved, short);
        const [ux, uy] = far > 1e-5 ? [dx / far, dy / far] : [1, 0];
        at[i][0] -= ux * short / 2; at[i][1] -= uy * short / 2;
        at[j][0] += ux * short / 2; at[j][1] += uy * short / 2;
      }
    }
    at.forEach((p, i) => {
      const x = Math.min(width - radii[i], Math.max(radii[i], p[0]));
      const y = Math.min(height - radii[i], Math.max(radii[i], p[1]));
      moved = Math.max(moved, Math.abs(x - p[0]), Math.abs(y - p[1]));
      p[0] = x; p[1] = y;
    });
    if (moved < Math.min(width, height) * 0.002) return at;
  }
  return null;
}

/** territories: [{x, y, polygon}] -> the same lands for a picture that is `aspect` times as wide as high. */
export function spreadIslands(territories, aspect) {
  const groups = islandsOf(territories);
  if (groups.length < 3) return territories;
  const parts = groups.map((ids) => {
    const points = ids.flatMap((i) => territories[i].polygon);
    const xs = points.map((p) => p[0]);
    const ys = points.map((p) => p[1]);
    const x = (Math.min(...xs) + Math.max(...xs)) / 2;
    const y = (Math.min(...ys) + Math.max(...ys)) / 2;
    return { ids, x, y, r: Math.max(...points.map((p) => Math.hypot(p[0] - x, p[1] - y))) };
  });
  const left = Math.min(...parts.map((p) => p.x - p.r));
  const right = Math.max(...parts.map((p) => p.x + p.r));
  const top = Math.min(...parts.map((p) => p.y - p.r));
  const bottom = Math.max(...parts.map((p) => p.y + p.r));
  const height = bottom - top;
  const width = height * Math.min(2.2, Math.max(0.6, aspect || 1));
  let at = parts.map((p) => [(p.x - left) / (right - left) * width, (p.y - top) / height * height]);
  let scale = 0;
  let best = null;
  for (let size = Math.min(1, width / (right - left)); size < 4; size *= 1.04) {
    const next = settle(at, parts.map((p) => p.r * size * 1.07), width, height); // 7 % water around each island
    if (!next) break;
    at = next; best = next; scale = size;
  }
  if (!best) return territories;
  const out = [...territories];
  parts.forEach((part, n) => {
    const move = ([x, y]) => [best[n][0] + (x - part.x) * scale, best[n][1] + (y - part.y) * scale];
    for (const i of part.ids) {
      const land = territories[i];
      const [x, y] = move([land.x, land.y]);
      out[i] = { ...land, x, y, polygon: land.polygon.map(move) };
    }
  });
  return out;
}
