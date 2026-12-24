// The map editor: draw lands on a fine grid, turn the drawing into polygons
// for the server, and keep the map usable by checking it in the same words
// the server would use.

import { api, admin } from "./api.js";
import { createMap } from "./map.js";
import { current as currentTheme } from "./themes.js";
import { clear, confirmDialog, dialog, el, store, toast } from "./ui.js";

const GRID = 100;            // cells per side
const CELL = 10;             // world units per cell (the map is 0..1000)
const SIZE = GRID * GRID;
const MAX_LANDS = 60;
const MIN_LANDS = 6;
const MAX_POINTS = 200;
const MAX_NAME = 30;
const MAX_REGIONS = 6;       // the theme has six region colours
const DRAFT_KEY = "pactbreaker.editor.draft";
const HISTORY_LIMIT = 40;

// -- tiny geometry ----------------------------------------------------------------------------

function pointInPoly(px, py, poly) {
  let inside = false;
  const n = poly.length;
  for (let i = 0, j = n - 1; i < n; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function signedArea(poly) {
  let total = 0;
  const n = poly.length;
  for (let i = 0; i < n; i++) {
    const a = poly[i], b = poly[(i + 1) % n];
    total += a[0] * b[1] - b[0] * a[1];
  }
  return total / 2;
}

function centroidOf(poly) {
  let cx = 0, cy = 0, area = 0;
  const n = poly.length;
  for (let i = 0; i < n; i++) {
    const a = poly[i], b = poly[(i + 1) % n];
    const cross = a[0] * b[1] - b[0] * a[1];
    area += cross;
    cx += (a[0] + b[0]) * cross;
    cy += (a[1] + b[1]) * cross;
  }
  if (Math.abs(area) < 1e-9) {
    let sx = 0, sy = 0;
    for (const p of poly) { sx += p[0]; sy += p[1]; }
    return [sx / n, sy / n];
  }
  area *= 0.5;
  return [cx / (6 * area), cy / (6 * area)];
}

function polyPath(poly) {
  return poly.map((p, i) => `${i === 0 ? "M" : "L"}${p[0]} ${p[1]}`).join("") + "Z";
}

// -- names ------------------------------------------------------------------------------------

const NAME_STARTS = ["al", "ba", "cor", "du", "el", "fa", "go", "hu", "ir", "ja",
  "ku", "lo", "mi", "na", "or", "pa", "re", "su", "ta", "vo", "za", "bro", "gan", "mir", "tor", "wen"];
const NAME_ENDS = ["an", "el", "or", "ar", "in", "on", "ia", "ul", "eth", "and",
  "ima", "osa", "ure", "aya", "-en", "-ia", "ock", "ey", "mere", "lund"];

function inventName(taken) {
  for (let attempt = 0; attempt < 200; attempt++) {
    const syllables = 1 + Math.floor(Math.random() * 2);
    let word = NAME_STARTS[Math.floor(Math.random() * NAME_STARTS.length)];
    for (let s = 1; s < syllables; s++) word += NAME_ENDS[Math.floor(Math.random() * NAME_ENDS.length)];
    word = word[0].toUpperCase() + word.slice(1);
    if (word.length <= MAX_NAME && !taken.has(word)) {
      taken.add(word);
      return word;
    }
  }
  return "Land " + (taken.size + 1);
}

// -- the drawing ------------------------------------------------------------------------------

function emptySession() {
  return {
    cells: new Int16Array(SIZE),   // land index + 1, 0 is sea
    lands: [],                     // {name, region}
    regions: [],                   // {name}
    sea: [],                       // [landIndex, landIndex], sorted, min < max
    mapName: "My map",
    tool: "paint",
    regionChoice: 0,
    pending: null,                 // first tap of join / sea route
    cursor: [50, 50],
  };
}

function landAt(st, r, c) {
  if (r < 0 || r >= GRID || c < 0 || c >= GRID) return -1;
  return st.cells[r * GRID + c] - 1;
}

function paintCell(st, r, c, value) {
  if (r < 0 || r >= GRID || c < 0 || c >= GRID) return;
  st.cells[r * GRID + c] = value;
}

function brushCells(r, c, out) {
  for (let dr = -1; dr <= 1; dr++) {
    for (let dc = -1; dc <= 1; dc++) out.push([r + dr, c + dc]);
  }
  return out;
}

function newLand(st) {
  if (st.lands.length >= MAX_LANDS) return -1;
  const region = Math.min(st.regionChoice, MAX_REGIONS - 1);
  ensureRegion(st, region);
  const taken = new Set();
  for (const land of st.lands) taken.add(land.name);
  for (const regionName of st.regions) taken.add(regionName.name);
  st.lands.push({ name: inventName(taken), region });
  return st.lands.length - 1;
}

function ensureRegion(st, index) {
  while (st.regions.length <= index) {
    const taken = new Set();
    for (const land of st.lands) taken.add(land.name);
    for (const region of st.regions) taken.add(region.name);
    st.regions.push({ name: inventName(taken) });
  }
}

function dropEmptyLands(st) {
  const used = new Array(st.lands.length).fill(false);
  for (let i = 0; i < SIZE; i++) if (st.cells[i] > 0) used[st.cells[i] - 1] = true;
  const remap = new Int16Array(st.lands.length);
  const lands = [];
  for (let i = 0; i < st.lands.length; i++) {
    if (!used[i]) { remap[i] = -1; continue; }
    remap[i] = lands.length;
    lands.push(st.lands[i]);
  }
  if (lands.length === st.lands.length) return false;
  st.lands = lands;
  for (let i = 0; i < SIZE; i++) {
    st.cells[i] = st.cells[i] > 0 ? remap[st.cells[i] - 1] + 1 : 0;
  }
  st.sea = st.sea
    .map(([a, b]) => [remap[a], remap[b]])
    .filter(([a, b]) => a >= 0 && b >= 0 && a !== b)
    .map(([a, b]) => (a < b ? [a, b] : [b, a]))
    .filter((pair, i, all) => all.findIndex((q) => q[0] === pair[0] && q[1] === pair[1]) === i);
  st.pending = null;
  return true;
}

function snapshot(st) {
  return {
    cells: st.cells.slice(),
    lands: st.lands.map((land) => ({ ...land })),
    regions: st.regions.map((region) => ({ ...region })),
    sea: st.sea.map((pair) => [pair[0], pair[1]]),
  };
}

function restore(st, snap) {
  st.cells = snap.cells.slice();
  st.lands = snap.lands.map((land) => ({ ...land }));
  st.regions = snap.regions.map((region) => ({ ...region }));
  st.sea = snap.sea.map((pair) => [pair[0], pair[1]]);
  st.pending = null;
}

// -- from cells to polygons ------------------------------------------------------------------

// Keeps the largest 4-connected piece of every land, fills every hole, then
// traces one outline per land along the cell corners. Shared borders are
// traced from the same edges, so neighbours end up with the very same points.
function cellPolygons(st) {
  const work = Int16Array.from(st.cells);

  const notes = [];
  // 1. every land keeps its largest 4-connected piece: a land that was
  //    painted in two places only keeps the bigger place
  const pieceIds = new Int16Array(SIZE).fill(-1);
  let nextPiece = 0;
  const pieceSizes = [];
  for (let start = 0; start < SIZE; start++) {
    const value = work[start];
    if (value === 0 || pieceIds[start] >= 0) continue;
    const id = nextPiece++;
    let size = 0;
    const stack = [start];
    pieceIds[start] = id;
    while (stack.length) {
      const idx = stack.pop();
      size++;
      const r = Math.floor(idx / GRID), c = idx % GRID;
      const around = [[r - 1, c], [r + 1, c], [r, c - 1], [r, c + 1]];
      for (const [rr, cc] of around) {
        if (rr < 0 || rr >= GRID || cc < 0 || cc >= GRID) continue;
        const n = rr * GRID + cc;
        if (pieceIds[n] < 0 && work[n] === value) { pieceIds[n] = id; stack.push(n); }
      }
    }
    pieceSizes.push({ id, value, size });
  }
  const keepPiece = new Map(); // land value -> piece id
  for (const { id, value, size } of pieceSizes) {
    const current = keepPiece.get(value);
    if (current === undefined || size > pieceSizes.find((p) => p.id === current).size) keepPiece.set(value, id);
  }
  const dropped = new Map(); // land value -> count
  for (const { id, value } of pieceSizes) {
    if (keepPiece.get(value) !== id) {
      dropped.set(value, (dropped.get(value) || 0) + 1);
      for (let i = 0; i < SIZE; i++) if (pieceIds[i] === id) work[i] = 0;
    }
  }
  for (const [value, count] of dropped) {
    notes.push(`${landLabel(st, value)} kept its biggest piece; ${count} smaller piece${count === 1 ? "" : "s"} left out.`);
  }

  // 2. fill holes: sea cells you cannot reach from the edge of the map
  const reached = new Uint8Array(SIZE);
  const queue = [];
  for (let i = 0; i < GRID; i++) {
    for (const idx of [i, (GRID - 1) * GRID + i, i * GRID, i * GRID + GRID - 1]) {
      if (work[idx] === 0 && !reached[idx]) { reached[idx] = 1; queue.push(idx); }
    }
  }
  while (queue.length) {
    const idx = queue.pop();
    const r = Math.floor(idx / GRID), c = idx % GRID;
    const around = [[r - 1, c], [r + 1, c], [r, c - 1], [r, c + 1]];
    for (const [rr, cc] of around) {
      if (rr < 0 || rr >= GRID || cc < 0 || cc >= GRID) continue;
      const n = rr * GRID + cc;
      if (work[n] === 0 && !reached[n]) { reached[n] = 1; queue.push(n); }
    }
  }
  const holeSeen = new Uint8Array(SIZE);
  for (let start = 0; start < SIZE; start++) {
    if (work[start] !== 0 || reached[start] || holeSeen[start]) continue;
    const pocket = [start];
    holeSeen[start] = 1;
    const touches = new Map();
    for (let head = 0; head < pocket.length; head++) {
      const idx = pocket[head];
      const r = Math.floor(idx / GRID), c = idx % GRID;
      const around = [[r - 1, c], [r + 1, c], [r, c - 1], [r, c + 1]];
      for (const [rr, cc] of around) {
        if (rr < 0 || rr >= GRID || cc < 0 || cc >= GRID) continue;
        const n = rr * GRID + cc;
        if (work[n] === 0) {
          if (!holeSeen[n]) { holeSeen[n] = 1; pocket.push(n); }
        } else {
          const value = work[n];
          touches.set(value, (touches.get(value) || 0) + 1);
        }
      }
    }
    let best = -1, bestCount = -1;
    for (const [value, count] of touches) {
      if (count > bestCount || (count === bestCount && value < best)) { best = value; bestCount = count; }
    }
    if (best >= 0) {
      for (const idx of pocket) work[idx] = best;
      notes.push(`A hole inside ${landLabel(st, best)} was filled.`);
    }
  }

  // 3. trace the outlines
  const polys = [];
  for (let value = 1; value <= st.lands.length; value++) {
    const segments = []; // {a: [x,y], b: [x,y], owner: cellIndex}
    for (let idx = 0; idx < SIZE; idx++) {
      if (work[idx] !== value) continue;
      const r = Math.floor(idx / GRID), c = idx % GRID;
      const x0 = c * CELL, y0 = r * CELL, x1 = x0 + CELL, y1 = y0 + CELL;
      const up = r > 0 ? work[idx - GRID] : 0;
      const down = r < GRID - 1 ? work[idx + GRID] : 0;
      const left = c > 0 ? work[idx - 1] : 0;
      const right = c < GRID - 1 ? work[idx + 1] : 0;
      if (up !== value) segments.push({ a: [x0, y0], b: [x1, y0], owner: idx });
      if (right !== value) segments.push({ a: [x1, y0], b: [x1, y1], owner: idx });
      if (down !== value) segments.push({ a: [x1, y1], b: [x0, y1], owner: idx });
      if (left !== value) segments.push({ a: [x0, y1], b: [x0, y0], owner: idx });
    }
    if (!segments.length) { polys.push(null); continue; }
    const at = new Map(); // "x,y" -> segment list
    const keyOf = (p) => `${p[0]},${p[1]}`;
    segments.forEach((seg, i) => {
      for (const p of [seg.a, seg.b]) {
        const key = keyOf(p);
        if (!at.has(key)) at.set(key, []);
        at.get(key).push(i);
      }
    });
    const usedSeg = new Uint8Array(segments.length);
    const loops = [];
    for (let s0 = 0; s0 < segments.length; s0++) {
      if (usedSeg[s0]) continue;
      const loop = [];
      let current = s0;
      let from = segments[s0].a;
      let to = segments[s0].b;
      usedSeg[s0] = 1;
      loop.push(from);
      let guard = segments.length + 2;
      while (guard-- > 0) {
        loop.push(to);
        if (to[0] === loop[0][0] && to[1] === loop[0][1] && loop.length > 1) break;
        const options = (at.get(keyOf(to)) || []).filter((i) => !usedSeg[i]);
        if (!options.length) break;
        let next = options[0];
        if (options.length > 1) {
          const sameOwner = options.find((i) => segments[i].owner === segments[current].owner);
          if (sameOwner !== undefined) next = sameOwner;
        }
        usedSeg[next] = 1;
        current = next;
        const seg = segments[next];
        if (seg.a[0] === to[0] && seg.a[1] === to[1]) { from = seg.a; to = seg.b; } else { from = seg.b; to = seg.a; }
        void from;
      }
      loops.push(loop);
    }
    // a land may trace more than one loop when it touches itself at a corner:
    // keep the biggest one
    let best = null, bestArea = 0;
    for (const loop of loops) {
      const area = Math.abs(signedArea(loop));
      if (area > bestArea) { bestArea = area; best = loop; }
    }
    if (loops.length > 1) {
      notes.push(`${landLabel(st, value)} touched itself at a corner; the smaller part was left out.`);
    }
    polys.push(best ? simplifyLoop(best) : null);
  }
  return { polys, notes };
}

function landLabel(st, value) {
  const land = st.lands[value - 1];
  return land ? `Land '${land.name}'` : `Land ${value}`;
}

// Removes corners that are straight lines (the same corners on both sides of
// a shared border, so neighbours keep the same points), then, only when a
// land has too many points, smooths it a little.
function simplifyLoop(loop) {
  let points = loop.slice();
  // the loop repeats its first point at the end
  if (points.length > 1 && points[0][0] === points[points.length - 1][0] && points[0][1] === points[points.length - 1][1]) {
    points.pop();
  }
  let changed = true;
  while (changed && points.length > 3) {
    changed = false;
    const out = [];
    for (let i = 0; i < points.length; i++) {
      const a = points[(i - 1 + points.length) % points.length];
      const b = points[i];
      const c = points[(i + 1) % points.length];
      const cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
      if (cross === 0) { changed = true; continue; }
      out.push(b);
    }
    points = out;
  }
  if (points.length <= MAX_POINTS) return points;
  let epsilon = 1;
  let simplified = points;
  while (simplified.length > MAX_POINTS && epsilon < 64) {
    simplified = douglasPeucker(points, epsilon);
    epsilon *= 1.6;
  }
  return simplified.length >= 3 ? simplified : points;
}

function douglasPeucker(points, epsilon) {
  const keep = new Uint8Array(points.length);
  keep[0] = 1;
  keep[points.length - 1] = 1;
  const stack = [[0, points.length - 1]];
  while (stack.length) {
    const [first, last] = stack.pop();
    if (last <= first + 1) continue;
    let farthest = -1, distance = -1;
    const a = points[first], b = points[last];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const length = Math.hypot(dx, dy) || 1;
    for (let i = first + 1; i < last; i++) {
      const p = points[i];
      const d = Math.abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length;
      if (d > distance) { distance = d; farthest = i; }
    }
    if (distance > epsilon) {
      keep[farthest] = 1;
      stack.push([first, farthest], [farthest, last]);
    }
  }
  const out = [];
  for (let i = 0; i < points.length; i++) if (keep[i]) out.push(points[i]);
  return out;
}

// Builds the map data the server understands, plus the notes about what the
// drawing could not keep.
function buildMapData(st) {
  const { polys, notes } = cellPolygons(st);
  const usedRegions = new Map(); // old region slot -> new index
  const regions = [];
  for (const land of st.lands) {
    if (!usedRegions.has(land.region)) {
      usedRegions.set(land.region, regions.length);
      regions.push({ name: st.regions[land.region] ? st.regions[land.region].name : `Region ${regions.length + 1}` });
    }
  }
  const lands = [];
  for (let i = 0; i < st.lands.length; i++) {
    const poly = polys[i];
    if (!poly || poly.length < 3) continue;
    const [cx, cy] = centroidOf(poly);
    lands.push({
      name: st.lands[i].name,
      region: usedRegions.get(st.lands[i].region),
      x: Math.round(cx * 100) / 100,
      y: Math.round(cy * 100) / 100,
      polygon: poly.map((p) => [p[0], p[1]]),
    });
  }
  // sea routes: only between lands that are still in the map
  const kept = new Map(); // old index -> new index
  let next = 0;
  for (let i = 0; i < st.lands.length; i++) {
    if (polys[i] && polys[i].length >= 3) kept.set(i, next++);
  }
  const sea = [];
  for (const [a, b] of st.sea) {
    const ka = kept.get(a), kb = kept.get(b);
    if (ka === undefined || kb === undefined || ka === kb) continue;
    const pair = ka < kb ? [ka, kb] : [kb, ka];
    if (!sea.some((q) => q[0] === pair[0] && q[1] === pair[1])) sea.push(pair);
  }
  sea.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return { data: { name: st.mapName, lands, regions, sea }, notes };
}

// -- the same checks the server makes, in the browser ----------------------------------------

const TOL = 0.5;
const MIN_BORDER = 2;
const MIN_AREA = 2;

function dedupePoints(points) {
  const out = [];
  for (const p of points) {
    if (!out.length || Math.hypot(p[0] - out[out.length - 1][0], p[1] - out[out.length - 1][1]) > 1e-9) out.push(p);
  }
  while (out.length > 1 && Math.hypot(out[0][0] - out[out.length - 1][0], out[0][1] - out[out.length - 1][1]) <= 1e-9) out.pop();
  return out;
}

function segmentsCross(a, b, c, d) {
  const cross = (o, p, q) => (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0]);
  return (cross(c, d, a) > 0) !== (cross(c, d, b) > 0) && (cross(a, b, c) > 0) !== (cross(a, b, d) > 0);
}

function isSimple(poly) {
  const n = poly.length;
  for (let i = 0; i < n; i++) {
    const a = poly[i], b = poly[(i + 1) % n];
    for (let j = i + 1; j < n; j++) {
      const shared = new Set([i, (i + 1) % n, j, (j + 1) % n]);
      if (shared.size < 4) continue;
      const c = poly[j], d = poly[(j + 1) % n];
      if (segmentsCross(a, b, c, d)) return false;
    }
  }
  return true;
}

function onBorder(p, poly) {
  const n = poly.length;
  for (let i = 0; i < n; i++) {
    const a = poly[i], b = poly[(i + 1) % n];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const length = Math.hypot(dx, dy);
    if (length < 1e-12) {
      if (Math.hypot(p[0] - a[0], p[1] - a[1]) <= 1e-9) return true;
      continue;
    }
    const t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (length * length);
    if (t < 0 || t > 1) continue;
    if (Math.abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length <= 1e-9) return true;
  }
  return false;
}

function sharedLength(a, b, c, d) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const length = Math.hypot(dx, dy);
  if (length < 1e-9) return 0;
  const ux = dx / length, uy = dy / length;
  const ex = d[0] - c[0], ey = d[1] - c[1];
  if (Math.abs(ex * uy - ey * ux) > TOL) return 0;
  for (const p of [c, d]) {
    if (Math.abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux) > TOL) return 0;
  }
  const tc = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy;
  const td = (d[0] - a[0]) * ux + (d[1] - a[1]) * uy;
  const lo = Math.min(tc, td), hi = Math.max(tc, td);
  return Math.max(0, Math.min(length, hi) - Math.max(0, lo));
}

function bboxOf(poly) {
  let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
  for (const p of poly) {
    minx = Math.min(minx, p[0]); miny = Math.min(miny, p[1]);
    maxx = Math.max(maxx, p[0]); maxy = Math.max(maxy, p[1]);
  }
  return [minx, miny, maxx, maxy];
}

function boxesTouch(p, q) {
  return !(p[2] <= q[0] || q[2] <= p[0] || p[3] <= q[1] || q[3] <= p[1]);
}

function boxesNear(p, q) {
  // boxes that touch at a border count as near: neighbours share a border
  return !(p[2] < q[0] || q[2] < p[0] || p[3] < q[1] || q[3] < p[1]);
}

function polygonsOverlap(p, q) {
  const boxP = bboxOf(p), boxQ = bboxOf(q);
  if (!boxesTouch(boxP, boxQ)) return false;
  const oriented = (poly) => (signedArea(poly) > 0 ? poly : poly.slice().reverse());
  const one = oriented(p), other = oriented(q);
  for (const [setA, setB] of [[one, other], [other, one]]) {
    for (const vertex of setA) {
      if (pointInPoly(vertex[0], vertex[1], setB) && !onBorder(vertex, setB)) return true;
    }
  }
  const x1 = Math.max(boxP[0], boxQ[0]), y1 = Math.max(boxP[1], boxQ[1]);
  const x2 = Math.min(boxP[2], boxQ[2]), y2 = Math.min(boxP[3], boxQ[3]);
  const near = (poly) => {
    const out = [];
    for (let i = 0; i < poly.length; i++) {
      const a = poly[i], b = poly[(i + 1) % poly.length];
      if (Math.max(a[0], b[0]) >= x1 && Math.min(a[0], b[0]) <= x2 &&
        Math.max(a[1], b[1]) >= y1 && Math.min(a[1], b[1]) <= y2) out.push([a, b]);
    }
    return out;
  };
  const edgesQ = near(q);
  for (const [a, b] of near(p)) {
    for (const [c, d] of edgesQ) if (segmentsCross(a, b, c, d)) return true;
  }
  return false;
}

function borderNeighbourPairs(polys) {
  // the same rule as the server: segments on one line, overlapping by at
  // least MIN_BORDER in total, points may be off by TOL
  const found = new Set();
  const totals = new Map();
  const n = polys.length;
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (!boxesNear(bboxOf(polys[i]), bboxOf(polys[j]))) continue;
      let total = 0;
      const pi = polys[i], pj = polys[j];
      for (let a = 0; a < pi.length && total < MIN_BORDER; a++) {
        const s1 = pi[a], e1 = pi[(a + 1) % pi.length];
        if (Math.hypot(e1[0] - s1[0], e1[1] - s1[1]) < 1e-9) continue;
        for (let b = 0; b < pj.length; b++) {
          const s2 = pj[b], e2 = pj[(b + 1) % pj.length];
          total += sharedLength(s1, e1, s2, e2);
        }
      }
      if (total >= MIN_BORDER) found.add(`${i}|${j}`);
    }
  }
  return found;
}

function checkMapClient(data) {
  // Mirrors check_map in maps.py, in plain words a child can read.
  const problems = []; // {text, lands: [indices]}
  const say = (text, lands = []) => problems.push({ text, lands });
  const lands = Array.isArray(data.lands) ? data.lands : [];
  const regions = Array.isArray(data.regions) ? data.regions : [];
  const sea = Array.isArray(data.sea) ? data.sea : [];
  const nameOk = (name) => typeof name === "string" && name.trim().length > 0 && name.length <= MAX_NAME;
  if (!nameOk(data.name)) say("The map needs a name of up to 30 characters.");
  if (lands.length < MIN_LANDS) say(`Draw at least ${MIN_LANDS} lands: you have ${lands.length}.`);
  if (lands.length > MAX_LANDS) say(`At most ${MAX_LANDS} lands: you have ${lands.length}.`);
  if (regions.length < 1) say("The map needs at least one region: paint a land first.");

  const polys = [];
  const nameSeen = new Map();
  lands.forEach((land, i) => {
    const label = `Land '${typeof land.name === "string" ? land.name : i + 1}'`;
    if (!nameOk(land.name)) say(`${label} needs a name of up to ${MAX_NAME} characters.`, [i]);
    else if (nameSeen.has(land.name)) say(`${label} has the same name as another land.`, [i, nameSeen.get(land.name)]);
    else nameSeen.set(land.name, i);
    if (!Number.isInteger(land.region) || land.region < 0 || land.region >= regions.length) {
      say(`${label} is in no region.`, [i]);
    }
    const poly = Array.isArray(land.polygon) ? land.polygon : [];
    if (poly.length < 3) say(`${label} needs at least 3 points.`, [i]);
    else if (poly.length > MAX_POINTS) say(`${label} has more than ${MAX_POINTS} points.`, [i]);
    else {
      const points = dedupePoints(poly);
      if (points.length < 3) say(`${label} is too small.`, [i]);
      else if (Math.abs(signedArea(points)) < MIN_AREA) say(`${label} is too small.`, [i]);
      else if (!isSimple(points)) say(`${label} crosses itself: paint it more openly.`, [i]);
    }
    polys.push(poly);
  });

  const members = new Map();
  lands.forEach((land, i) => {
    if (Number.isInteger(land.region) && land.region >= 0 && land.region < regions.length) {
      members.set(land.region, (members.get(land.region) || 0) + 1);
      void i;
    }
  });
  regions.forEach((region, j) => {
    const label = `Region '${typeof region.name === "string" ? region.name : j + 1}'`;
    if (!nameOk(region.name)) say(`${label} needs a name of up to ${MAX_NAME} characters.`);
    if (!members.has(j)) say(`${label} has no lands: it will be left out.`, []);
  });

  sea.forEach((route, k) => {
    if (!Array.isArray(route) || route.length !== 2 || !route.every((v) => Number.isInteger(v))) {
      say(`Sea route ${k + 1} is not a pair of lands.`);
      return;
    }
    if (route[0] < 0 || route[0] >= lands.length || route[1] < 0 || route[1] >= lands.length) {
      say(`Sea route ${k + 1} points at a land that is gone.`);
    } else if (route[0] === route[1]) {
      say(`Sea route ${k + 1} is a land next to itself.`);
    }
  });

  if (polys.length && polys.every((p) => p.length >= 3)) {
    for (let i = 0; i < polys.length; i++) {
      for (let j = i + 1; j < polys.length; j++) {
        if (polygonsOverlap(polys[i], polys[j])) {
          say(`Lands '${lands[i].name}' and '${lands[j].name}' overlap.`, [i, j]);
        }
      }
    }
    const neighbours = borderNeighbourPairs(polys);
    const adjacency = new Map(lands.map((_, i) => [i, new Set()]));
    const link = (a, b) => {
      if (adjacency.has(a) && adjacency.has(b)) { adjacency.get(a).add(b); adjacency.get(b).add(a); }
    };
    for (const key of neighbours) {
      const [a, b] = key.split("|").map(Number);
      link(a, b);
    }
    for (const route of sea) {
      if (!Array.isArray(route) || route.length !== 2) continue;
      const [a, b] = route;
      if (Number.isInteger(a) && Number.isInteger(b)) link(a, b);
    }
    const isolated = [];
    for (let i = 0; i < lands.length; i++) {
      if (adjacency.get(i).size === 0) isolated.push(i);
    }
    for (const i of isolated) {
      say(`Land '${lands[i].name}' has no neighbour: paint it next to another land or add a sea route.`, [i]);
    }
    if (lands.length) {
      const seen = new Set([0]);
      const stack = [0];
      while (stack.length) {
        for (const other of adjacency.get(stack.pop())) {
          if (!seen.has(other)) { seen.add(other); stack.push(other); }
        }
      }
      if (seen.size < lands.length) {
        const apart = [];
        for (let i = 0; i < lands.length; i++) if (!seen.has(i)) apart.push(i);
        say(`Some lands are not connected to the rest: paint them together or add a sea route.`, apart);
      }
    }
  }
  return problems;
}

// -- the screen -------------------------------------------------------------------------------

let session = null; // the editor being shown now, for the test hooks below

function ensureCss() {
  if (document.querySelector('link[data-editor-css], link[href$="css/editor.css"]')) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.dataset.editorCss = "1";
  link.href = new URL("css/editor.css", document.baseURI).href;
  document.head.appendChild(link);
}

const TOOL_INFO = {
  paint: { label: "Paint land", help: "Drag to paint land. A stroke that starts on the sea makes a new land; a stroke that starts on a land makes it bigger." },
  erase: { label: "Erase", help: "Drag to wipe land away into the sea." },
  join: { label: "Join two lands", help: "Tap two lands to make them one." },
  route: { label: "Sea route", help: "Tap two lands to connect them across the sea. Tap the same pair again to remove the route." },
  name: { label: "Name", help: "Tap a land to give it a name." },
  region: { label: "Region", help: "Pick a region colour, then tap lands to put them in that region." },
};

const ICONS = {
  paint: "M4 20 L8 16 M7 17 L15 9 L19 5 M13 7 L17 11",
  erase: "M5 19 L11 13 L17 19 M4 20 H20 M9 9 L15 15",
  join: "M3 5 H10 V19 H3 Z M14 5 H21 V19 H14 Z M10 12 H14",
  route: "M4 18 C9 6, 15 6, 20 18",
  name: "M6 19 L12 5 L18 19 M8.5 14 H15.5",
  region: "M12 3 A9 9 0 1 0 12 21 A4.5 4.5 0 0 1 12 12 A4.5 4.5 0 0 0 12 3",
  undo: "M8 7 L4 11 L8 15 M4 11 H15 A5 5 0 0 1 15 21 H11",
  redo: "M16 7 L20 11 L16 15 M20 11 H9 A5 5 0 0 0 9 21 H13",
};

function iconButton(tool, label, onclick, pressed) {
  const button = el("button", {
    type: "button",
    class: "ed-tool btn" + (pressed ? " ed-tool--on" : ""),
    onclick,
    "aria-pressed": pressed ? "true" : "false",
    title: TOOL_INFO[tool] ? TOOL_INFO[tool].help : label,
  });
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "ed-tool-icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[tool]);
  path.setAttribute("fill", "none");
  path.setAttribute("stroke", "currentColor");
  path.setAttribute("stroke-width", "2");
  path.setAttribute("stroke-linecap", "round");
  svg.appendChild(path);
  button.append(svg, el("span", { class: "ed-tool-word" }, label));
  return button;
}

export function show(container, params) {
  ensureCss();
  clear(container);
  const mapId = params && params.length > 1 ? params[1] : null;
  const st = emptySession();
  const hist = { past: [], future: [] };
  let notes = [];
  let problems = [];
  let mapData = null;
  let highlight = null; // {lands: [indices], until: time}
  let stroke = null;
  let destroyed = false;

  // -- dom nodes we update in place
  const canvas = el("div", { class: "ed-canvas" });
  const statusLine = el("p", { class: "ed-status", role: "status", "aria-live": "polite" });
  const toolsRow = el("div", { class: "ed-tools row", role: "toolbar", "aria-label": "Drawing tools" });
  const regionRow = el("div", { class: "ed-regions row", "aria-label": "Region colours" });
  const panelList = el("div", { class: "ed-checks stack stack--tight" });
  const panelBox = el("section", { class: "ed-panel panel", "aria-label": "What the map is missing" });
  const savedBox = el("section", { class: "ed-saved panel", "aria-label": "Saved maps" });
  const startBox = el("section", { class: "ed-start panel", "aria-label": "Start a new drawing" });
  const nameInput = el("input", {
    type: "text", value: st.mapName, maxlength: MAX_NAME, class: "ed-mapname",
  });

  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${GRID * CELL} ${GRID * CELL}`);
  svg.setAttribute("class", "ed-svg");
  svg.setAttribute("tabindex", "0");
  svg.setAttribute("role", "application");
  svg.setAttribute("aria-label", "Your drawing. Arrow keys move the square, Enter draws with the chosen tool.");
  const seaRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  seaRect.setAttribute("x", "0"); seaRect.setAttribute("y", "0");
  seaRect.setAttribute("width", String(GRID * CELL)); seaRect.setAttribute("height", String(GRID * CELL));
  seaRect.setAttribute("class", "ed-sea");
  const landsLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
  const seaLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
  const marksLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
  const labelsLayer = document.createElementNS("http://www.w3.org/2000/svg", "g");
  const cursorRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  cursorRect.setAttribute("class", "ed-cursor");
  cursorRect.setAttribute("width", String(CELL)); cursorRect.setAttribute("height", String(CELL));
  cursorRect.setAttribute("fill", "none");
  svg.append(seaRect, seaLayer, landsLayer, marksLayer, labelsLayer, cursorRect);
  canvas.appendChild(svg);

  const root = el("main", { class: "ed-root" },
    el("header", { class: "ed-head" },
      el("a", { class: "btn small", href: "#/" }, "Back"),
      el("h1", { class: "ed-title" }, mapId ? "Change your map" : "Draw your map"),
      el("div", { class: "ed-headrow" },
        el("label", { class: "ed-namelabel", for: "ed-mapname-input" }, "Map name"),
        nameInput,
      ),
      el("div", { class: "ed-actions" },
        el("button", { type: "button", class: "btn", onclick: () => tryIt() }, "Try it"),
        el("button", { type: "button", class: "btn", onclick: () => saveMap() }, "Save"),
        el("button", { type: "button", class: "btn primary", onclick: () => playOnThisMap() }, "Play on this map"),
      ),
    ),
    el("div", { class: "ed-body" },
      el("div", { class: "ed-mapwrap panel" },
        toolsRow,
        regionRow,
        canvas,
        statusLine,
      ),
      el("div", { class: "ed-side" },
        panelBox,
        startBox,
        savedBox,
      ),
    ),
  );
  nameInput.id = "ed-mapname-input";
  container.appendChild(root);

  nameInput.addEventListener("input", () => {
    st.mapName = nameInput.value;
    rebuild();
    scheduleDraft(); // the name is part of the draft, like the lands
  });

  // -- tools ----------------------------------------------------------------------------------

  function setTool(tool) {
    st.tool = tool;
    st.pending = null;
    renderTools();
    setStatus();
  }

  function renderTools() {
    clear(toolsRow);
    for (const tool of ["paint", "erase", "join", "route", "name", "region"]) {
      toolsRow.appendChild(iconButton(tool, TOOL_INFO[tool].label, () => setTool(tool), st.tool === tool));
    }
    toolsRow.appendChild(el("button", {
      type: "button", class: "btn ed-tool", onclick: () => undo(),
      disabled: hist.past.length === 0 ? "true" : null,
      title: "Go back one step",
    }, "Undo"));
    toolsRow.appendChild(el("button", {
      type: "button", class: "btn ed-tool", onclick: () => redo(),
      disabled: hist.future.length === 0 ? "true" : null,
      title: "Go forward one step",
    }, "Redo"));
    renderRegions();
  }

  function renderRegions() {
    clear(regionRow);
    regionRow.hidden = st.tool !== "region" && st.tool !== "paint";
    // the regions there are, and one more to begin: a row of six empty ones says nothing to a newcomer
    const shown = Math.min(MAX_REGIONS, Math.max(st.regions.length + 1, st.regionChoice + 1));
    for (let i = 0; i < shown; i++) {
      const exists = i < st.regions.length;
      const chip = el("button", {
        type: "button",
        class: "ed-chip" + (st.regionChoice === i ? " ed-chip--on" : "") + (exists ? "" : " ed-chip--off"),
        "aria-pressed": st.regionChoice === i ? "true" : "false",
        "aria-label": exists ? `Region ${st.regions[i].name}` : `New region ${i + 1}`,
        onclick: () => { st.regionChoice = i; renderTools(); },
      });
      const dot = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      dot.setAttribute("viewBox", "0 0 16 16");
      dot.setAttribute("class", "ed-chip-dot");
      dot.setAttribute("aria-hidden", "true");
      const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", "8"); circle.setAttribute("cy", "8"); circle.setAttribute("r", "6");
      circle.style.fill = `var(--region-${i % 6})`;
      dot.appendChild(circle);
      chip.append(dot, el("span", {}, exists ? st.regions[i].name : "New region"));
      regionRow.appendChild(chip);
    }
  }

  function setStatus(text) {
    statusLine.textContent = text !== undefined ? text : TOOL_INFO[st.tool].help;
  }

  function commit() {
    dropEmptyLands(st);
    draw();
    renderTools();
    scheduleDraft();
  }

  function rebuild() {
    draw();
  }

  function pushHistory() {
    hist.past.push(snapshot(st));
    if (hist.past.length > HISTORY_LIMIT) hist.past.shift();
    hist.future.length = 0;
  }

  function undo() {
    if (!hist.past.length) return;
    hist.future.push(snapshot(st));
    restore(st, hist.past.pop());
    renderTools();
    commit();
    setStatus("One step back.");
  }

  function redo() {
    if (!hist.future.length) return;
    hist.past.push(snapshot(st));
    restore(st, hist.future.pop());
    renderTools();
    commit();
    setStatus("One step forward.");
  }

  // -- drawing actions ------------------------------------------------------------------------

  function paintAt(r, c) {
    const value = st.tool === "erase" ? 0 : landAt(st, r, c) + 1;
    let target = value;
    if (st.tool === "paint" && value === 0) {
      const created = newLand(st);
      if (created < 0) {
        setStatus(`At most ${MAX_LANDS} lands. Erase one first.`);
        return false;
      }
      target = created + 1;
      stroke.land = created;
    }
    const spots = brushCells(r, c, []);
    for (const [rr, cc] of spots) paintCell(st, rr, cc, target);
    return true;
  }

  function cellFromEvent(event) {
    const point = svgPoint(event);
    const c = Math.floor(point.x / CELL);
    const r = Math.floor(point.y / CELL);
    return [Math.max(0, Math.min(GRID - 1, r)), Math.max(0, Math.min(GRID - 1, c))];
  }

  function svgPoint(event) {
    const rect = svg.getBoundingClientRect();
    const side = Math.min(rect.width, rect.height);
    const ox = rect.left + (rect.width - side) / 2;
    const oy = rect.top + (rect.height - side) / 2;
    return { x: ((event.clientX - ox) / side) * GRID * CELL, y: ((event.clientY - oy) / side) * GRID * CELL };
  }

  function tapLand(r, c) {
    const land = landAt(st, r, c);
    if (land < 0) {
      toast("Tap a land, not the sea.", "error");
      return -1;
    }
    return land;
  }

  function joinLands(from, to) {
    // the land 'from' goes into 'to'; lands above it move one place down
    for (let i = 0; i < SIZE; i++) {
      const v = st.cells[i];
      if (v <= 0) continue;
      const idx = v - 1;
      if (idx === from) st.cells[i] = to + 1;
      else if (idx > from) st.cells[i] = idx; // old idx becomes idx-1, value idx
    }
    st.lands.splice(from, 1);
    st.sea = st.sea
      .map(([a, b]) => [a > from ? a - 1 : a, b > from ? b - 1 : b])
      .filter(([a, b]) => a !== b)
      .map(([a, b]) => (a < b ? [a, b] : [b, a]))
      .filter((pair, i, all) => all.findIndex((q) => q[0] === pair[0] && q[1] === pair[1]) === i);
    st.pending = null;
  }

  svg.addEventListener("pointerdown", (event) => {
    if (event.button !== undefined && event.button !== 0) return;
    event.preventDefault();
    svg.setPointerCapture(event.pointerId);
    svg.focus({ preventScroll: true });
    const [r, c] = cellFromEvent(event);
    st.cursor = [r, c];
    if (st.tool === "paint" || st.tool === "erase") {
      pushHistory();
      stroke = { last: [r, c], land: -1, changed: false };
      // when the paint refuses (the 61st land), its word stays in the status
      if (paintAt(r, c)) { stroke.changed = true; setStatus(); }
      return;
    }
    const land = tapLand(r, c);
    if (land < 0) return;
    if (st.tool === "name") {
      renameLand(land);
      return;
    }
    if (st.tool === "region") {
      pushHistory();
      ensureRegion(st, st.regionChoice);
      st.lands[land].region = st.regionChoice;
      commit();
      setStatus(`${landLabel(st, land)} is now in ${st.regions[st.regionChoice].name}.`);
      return;
    }
    // join and sea route: two taps
    if (st.pending === null) {
      st.pending = land;
      setStatus(st.tool === "join"
        ? `You chose ${landLabel(st, land)}. Now tap the land to join it with.`
        : `You chose ${landLabel(st, land)}. Now tap the other land for a sea route.`);
      return;
    }
    const first = st.pending;
    st.pending = null;
    if (first === land) {
      if (st.tool === "join") {
        setStatus("That is the same land twice. Tap two different lands.");
      } else {
        pushHistory();
        const pair = first < land ? [first, land] : [land, first];
        const at = st.sea.findIndex((q) => q[0] === pair[0] && q[1] === pair[1]);
        if (at >= 0) {
          st.sea.splice(at, 1);
          setStatus(`The sea route between ${landLabel(st, first)} and ${landLabel(st, land)} is gone.`);
        } else {
          st.sea.push(pair);
          st.sea.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
          setStatus(`Sea route between ${landLabel(st, first)} and ${landLabel(st, land)} added.`);
        }
        commit();
      }
      return;
    }
    if (st.tool === "join") {
      pushHistory();
      joinLands(Math.max(first, land), Math.min(first, land));
      commit();
      setStatus(`${landLabel(st, Math.min(first, land))} and the land you tapped are now one land.`);
    } else {
      pushHistory();
      const pair = first < land ? [first, land] : [land, first];
      st.sea.push(pair);
      st.sea.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      commit();
      setStatus(`Sea route between ${landLabel(st, first)} and ${landLabel(st, land)} added.`);
    }
  });

  svg.addEventListener("pointermove", (event) => {
    if (!stroke) return;
    event.preventDefault();
    const [r, c] = cellFromEvent(event);
    st.cursor = [r, c];
    const [lr, lc] = stroke.last;
    const steps = Math.max(Math.abs(r - lr), Math.abs(c - lc), 1);
    for (let s = 1; s <= steps; s++) {
      const rr = Math.round(lr + ((r - lr) * s) / steps);
      const cc = Math.round(lc + ((c - lc) * s) / steps);
      if (paintAt(rr, cc)) stroke.changed = true;
    }
    stroke.last = [r, c];
    queueDraw();
  });

  function endStroke() {
    if (!stroke) return;
    const changed = stroke.changed;
    stroke = null;
    if (changed) commit();
    else hist.past.pop();
  }
  svg.addEventListener("pointerup", endStroke);
  svg.addEventListener("pointercancel", endStroke);

  svg.addEventListener("keydown", (event) => {
    const [r, c] = st.cursor;
    let moved = true;
    if (event.key === "ArrowUp") st.cursor = [Math.max(0, r - 1), c];
    else if (event.key === "ArrowDown") st.cursor = [Math.min(GRID - 1, r + 1), c];
    else if (event.key === "ArrowLeft") st.cursor = [r, Math.max(0, c - 1)];
    else if (event.key === "ArrowRight") st.cursor = [r, Math.min(GRID - 1, c + 1)];
    else moved = false;
    if (moved) {
      event.preventDefault();
      drawCursor();
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (st.tool === "paint" || st.tool === "erase") {
        pushHistory();
        stroke = { last: [r, c], land: -1, changed: false };
        if (paintAt(r, c)) stroke.changed = true;
        endStroke();
      } else {
        tapAtCursor();
      }
    }
    if (event.key === "Escape") {
      st.pending = null;
      setStatus();
    }
  });

  function tapAtCursor() {
    const [r, c] = st.cursor;
    const land = tapLand(r, c);
    if (land < 0) return;
    if (st.tool === "name") { renameLand(land); return; }
    if (st.tool === "region") {
      pushHistory();
      ensureRegion(st, st.regionChoice);
      st.lands[land].region = st.regionChoice;
      commit();
      setStatus(`${landLabel(st, land)} is now in ${st.regions[st.regionChoice].name}.`);
      return;
    }
    if (st.pending === null) {
      st.pending = land;
      setStatus(`You chose ${landLabel(st, land)}. Now choose the second land.`);
      return;
    }
    const first = st.pending;
    st.pending = null;
    if (first === land) { setStatus("Tap two different lands."); return; }
    if (st.tool === "join") {
      pushHistory();
      joinLands(Math.max(first, land), Math.min(first, land));
      commit();
      setStatus(`${landLabel(st, Math.min(first, land))} and the other land are now one land.`);
    } else {
      pushHistory();
      const pair = first < land ? [first, land] : [land, first];
      st.sea.push(pair);
      st.sea.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      commit();
      setStatus(`Sea route between ${landLabel(st, first)} and ${landLabel(st, land)} added.`);
    }
  }

  document.addEventListener("keydown", (event) => {
    if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !event.shiftKey) {
      event.preventDefault();
      undo();
    } else if ((event.ctrlKey || event.metaKey) && (event.key.toLowerCase() === "y" || (event.key.toLowerCase() === "z" && event.shiftKey))) {
      event.preventDefault();
      redo();
    }
  });

  function renameLand(land) {
    const input = el("input", { type: "text", value: st.lands[land].name, maxlength: MAX_NAME });
    input.classList.add("ed-rename");
    dialog({
      title: `Name of ${landLabel(st, land)}`,
      body: el("div", { class: "field" }, el("label", {}, "Name (up to 30 characters)"), input),
      buttons: [
        { label: "Cancel", value: null },
        { label: "Name it", value: "ok", primary: true },
      ],
    }).then((value) => {
      if (value !== "ok") return;
      const name = input.value.trim();
      if (!name) { toast("A land needs a name.", "error"); return; }
      if (name.length > MAX_NAME) { toast(`A name may be at most ${MAX_NAME} characters.`, "error"); return; }
      const taken = st.lands.some((other, i) => i !== land && other.name === name)
        || st.regions.some((region) => region.name === name);
      if (taken) { toast("Another land or region already has that name.", "error"); return; }
      pushHistory();
      st.lands[land].name = name;
      commit();
      setStatus(`${landLabel(st, land)} is now called '${name}'.`);
    });
    setTimeout(() => input.focus(), 0);
  }

  // -- drawing --------------------------------------------------------------------------------

  let drawQueued = false;
  function queueDraw() {
    if (drawQueued) return;
    drawQueued = true;
    requestAnimationFrame(() => {
      drawQueued = false;
      draw();
    });
  }

  function draw() {
    if (destroyed) return;
    clear(landsLayer);
    clear(seaLayer);
    clear(marksLayer);
    clear(labelsLayer);
    const built = buildMapData(st);
    mapData = built.data;
    notes = built.notes;
    const data = built.data;
    data.lands.forEach((land, i) => {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", polyPath(land.polygon));
      path.setAttribute("class", "ed-land");
      path.style.fill = `var(--region-${land.region % 6})`;
      landsLayer.appendChild(path);
      const [cx, cy] = [land.x, land.y];
      const box = bboxOf(land.polygon);
      const span = Math.max(box[2] - box[0], box[3] - box[1]);
      if (span >= 70) {
        const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
        text.setAttribute("x", String(cx));
        text.setAttribute("y", String(cy));
        text.setAttribute("class", "ed-label");
        text.setAttribute("text-anchor", "middle");
        text.textContent = land.name;
        labelsLayer.appendChild(text);
      }
      void i;
    });
    for (const [a, b] of data.sea) {
      const from = data.lands[a], to = data.lands[b];
      if (!from || !to) continue;
      const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("x1", String(from.x)); line.setAttribute("y1", String(from.y));
      line.setAttribute("x2", String(to.x)); line.setAttribute("y2", String(to.y));
      line.setAttribute("class", "ed-searoute");
      seaLayer.appendChild(line);
    }
    // pending tap and highlight
    const marked = new Set();
    if (st.pending !== null) marked.add(st.pending);
    if (highlight && performance.now() < highlight.until) for (const i of highlight.lands) marked.add(i);
    for (const i of marked) {
      const land = data.lands[i];
      if (!land) continue;
      const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", String(land.x));
      circle.setAttribute("cy", String(land.y));
      circle.setAttribute("r", "26");
      circle.setAttribute("class", "ed-mark");
      marksLayer.appendChild(circle);
    }
    problems = checkMapClient(data);
    renderPanel();
    drawCursor();
  }

  function drawCursor() {
    const [r, c] = st.cursor;
    cursorRect.setAttribute("x", String(c * CELL));
    cursorRect.setAttribute("y", String(r * CELL));
    cursorRect.setAttribute("class", "ed-cursor" + (svg.matches(":focus") ? " ed-cursor--on" : ""));
  }
  svg.addEventListener("focus", drawCursor);
  svg.addEventListener("blur", drawCursor);

  function renderPanel() {
    clear(panelBox);
    panelBox.appendChild(el("h2", {}, "Before you can use this map"));
    panelBox.dataset.problems = String(problems.length);
    if (!problems.length && !notes.length) {
      panelBox.appendChild(el("p", { class: "ed-ok" }, "Your map is ready. Try it, save it, or play on it."));
    }
    for (const problem of problems) {
      const sentence = el("button", {
        type: "button",
        class: "ed-check ed-check--bad",
        onclick: () => {
          setStatus(problem.text);
          if (problem.lands.length) {
            highlight = { lands: problem.lands, until: performance.now() + 2500 };
            draw();
          }
        },
      }, problem.text);
      panelBox.appendChild(sentence);
    }
    for (const note of notes) {
      panelBox.appendChild(el("p", { class: "ed-check ed-check--note" }, note));
    }
  }

  function dataLandCenter(i) {
    return mapData && mapData.lands[i] ? [mapData.lands[i].x, mapData.lands[i].y] : null;
  }

  // -- start from something ------------------------------------------------------------------

  function rasterize(polysWithMeta) {
    st.cells = new Int16Array(SIZE);
    st.lands = [];
    st.regions = [];
    st.sea = [];
    st.pending = null;
    for (const entry of polysWithMeta) {
      if (st.lands.length >= MAX_LANDS) break;
      st.lands.push({ name: entry.name, region: entry.region });
    }
    for (let r = 0; r < GRID; r++) {
      for (let c = 0; c < GRID; c++) {
        const x = c * CELL + CELL / 2, y = r * CELL + CELL / 2;
        for (let i = 0; i < st.lands.length; i++) {
          if (pointInPoly(x, y, polysWithMeta[i].polygon)) {
            st.cells[r * GRID + c] = i + 1;
            break;
          }
        }
      }
    }
    hist.past.length = 0;
    hist.future.length = 0;
  }

  function loadMapData(data) {
    const polysWithMeta = data.lands.map((land, i) => ({
      name: typeof land.name === "string" && land.name.length ? land.name.slice(0, MAX_NAME) : `Land ${i + 1}`,
      region: Number.isInteger(land.region) ? Math.min(Math.max(land.region, 0), MAX_REGIONS - 1) : 0,
      polygon: Array.isArray(land.polygon) ? land.polygon.filter((p) => Array.isArray(p) && p.length === 2) : [],
    }));
    rasterize(polysWithMeta);
    st.regions = (Array.isArray(data.regions) ? data.regions : []).slice(0, MAX_REGIONS)
      .map((region) => ({ name: typeof region.name === "string" && region.name.length ? region.name.slice(0, MAX_NAME) : "Region" }));
    if (!st.regions.length) st.regions = [{ name: "Region 1" }];
    st.sea = (Array.isArray(data.sea) ? data.sea : [])
      .filter((pair) => Array.isArray(pair) && pair.length === 2 && pair.every((v) => Number.isInteger(v))
        && pair[0] !== pair[1] && pair[0] >= 0 && pair[0] < st.lands.length && pair[1] >= 0 && pair[1] < st.lands.length)
      .map((pair) => (pair[0] < pair[1] ? [pair[0], pair[1]] : [pair[1], pair[0]]));
    st.mapName = typeof data.name === "string" && data.name.trim() ? data.name.slice(0, MAX_NAME) : "My map";
    nameInput.value = st.mapName;
    hist.past.length = 0;
    hist.future.length = 0;
  }

  function startEmpty() {
    const fresh = emptySession();
    st.cells = fresh.cells;
    st.lands = fresh.lands;
    st.regions = fresh.regions;
    st.sea = fresh.sea;
    st.pending = null;
    st.mapName = fresh.mapName;
    nameInput.value = st.mapName;
    hist.past.length = 0;
    hist.future.length = 0;
    renderTools();
    commit();
    setStatus("An empty sea. Drag to paint your first land.");
  }

  async function startRandomWorld(size) {
    setStatus("Making a random world...");
    try {
      const settings = await api.settings();
      const preset = settings && settings.presets && settings.presets.quick ? settings.presets.quick : {};
      const result = await api.world({ ...preset, ...size });
      const world = result && result.world;
      if (!world || !Array.isArray(world.territories) || !world.territories.length) {
        toast("The server sent no world. Try again.", "error");
        setStatus();
        return;
      }
      const regions = Array.isArray(world.regions) ? world.regions : [];
      const polys = world.territories.slice(0, MAX_LANDS).map((territory, i) => {
        const regionId = Number.isInteger(territory.region) ? territory.region : 0;
        const regionName = regions[regionId] && typeof regions[regionId].name === "string" ? regions[regionId].name : "";
        return {
          name: typeof territory.name === "string" && territory.name.trim() ? territory.name.slice(0, MAX_NAME) : `Land ${i + 1}`,
          region: Math.min(regionId, MAX_REGIONS - 1),
          polygon: Array.isArray(territory.polygon) ? territory.polygon.map((p) => [p[0], p[1]]) : [],
          regionName,
        };
      });
      rasterize(polys);
      st.regions = [];
      for (const entry of polys) {
        const slot = Math.min(entry.region, MAX_REGIONS - 1);
        if (!st.regions[slot]) st.regions[slot] = { name: entry.regionName || `Region ${slot + 1}` };
      }
      for (let i = 0; i < st.regions.length; i++) if (!st.regions[i]) st.regions[i] = { name: `Region ${i + 1}` };
      st.mapName = "My map";
      nameInput.value = st.mapName;
      renderTools();
      commit();
      toast("A random world is ready. Change it however you like.", "good");
      setStatus("Drag to change the world, or start over.");
    } catch (error) {
      toast(error && error.message ? error.message : "The random world did not arrive.", "error");
      setStatus();
    }
  }

  function renderStartBox() {
    clear(startBox);
    startBox.appendChild(el("h2", {}, "Start from"));
    startBox.appendChild(el("div", { class: "row" },
      el("button", { type: "button", class: "btn", onclick: () => startEmpty() }, "Empty sea"),
    ));
    startBox.appendChild(el("p", { class: "ed-startlabel" }, "Random world"));
    startBox.appendChild(el("div", { class: "row", role: "group", "aria-label": "Random world" },
      ...[["Small", { players: 3, territories: 12, regions: 3 }], ["Medium", { players: 4, territories: 24, regions: 5 }],
        ["Large", { players: 6, territories: 40, regions: 6 }]].map(([label, size]) => el("button",
        { type: "button", class: "btn small", "aria-label": `${label} random world, ${size.territories} lands`, onclick: () => startRandomWorld(size) }, label)),
    ));
    startBox.appendChild(el("p", { class: "ed-dim" }, "A random world is a starting point: paint over it, erase it, keep it."));
  }

  // -- saving ---------------------------------------------------------------------------------

  function draftPayload() {
    return {
      v: 1,
      mapName: st.mapName,
      lands: st.lands,
      regions: st.regions,
      sea: st.sea,
      grid: Array.from(st.cells),
    };
  }

  // The last change wins. A tab without a change of its own never writes, so
  // closing an old one does not put its old state over the work of another.
  let unsaved = false;
  function saveDraft() {
    if (!unsaved) return;
    unsaved = false;
    store.set(DRAFT_KEY, draftPayload());
  }

  function scheduleDraft() {
    unsaved = true;
    clearTimeout(scheduleDraft.timer);
    scheduleDraft.timer = setTimeout(saveDraft, 250);
  }

  function flushDraft() {
    clearTimeout(scheduleDraft.timer);
    saveDraft();
  }

  const onPageHide = () => flushDraft();
  window.addEventListener("pagehide", onPageHide);

  async function saveMap() {
    if (!mapData) draw();
    try {
      const result = await api.saveMap(mapData);
      toast("Map saved.", "good");
      loadSaved();
      return result && result.id ? result.id : null;
    } catch (error) {
      toast(error && error.message ? error.message : "The map was not saved.", "error");
      return null;
    }
  }

  async function playOnThisMap() {
    const id = await saveMap();
    if (!id) return;
    store.set("pactbreaker.map", id);
    location.hash = "#/new";
  }

  async function tryIt() {
    if (!mapData) draw();
    const problemsNow = checkMapClient(mapData);
    if (problemsNow.length) {
      toast("The map is not ready yet: " + problemsNow[0].text, "error");
      return;
    }
    const neighbours = borderNeighbourPairs(mapData.lands.map((land) => land.polygon));
    const edges = new Set(neighbours);
    for (const [a, b] of mapData.sea) edges.add(`${a}|${b}`);
    const edgeList = [...edges].map((key) => key.split("|").map(Number)).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const members = new Map();
    for (const land of mapData.lands) members.set(land.region, (members.get(land.region) || 0) + 1);
    const world = {
      name: mapData.name,
      territories: mapData.lands.map((land, i) => ({
        id: i, name: land.name, region: land.region, x: land.x, y: land.y, polygon: land.polygon,
      })),
      regions: mapData.regions.map((region, j) => ({ id: j, name: region.name, bonus: Math.ceil((members.get(j) || 0) / 2) })),
      edges: edgeList,
      sea_edges: mapData.sea,
    };
    const body = el("div", { class: "ed-try" });
    let preview = null;
    try {
      preview = createMap(body, world, undefined);
    } catch {
      toast("The preview could not be drawn.", "error");
      return;
    }
    await dialog({ title: "Your map, as a game map", body, buttons: [{ label: "Close", value: null, primary: true }] });
    if (preview) preview.destroy();
  }

  // -- saved maps -----------------------------------------------------------------------------

  async function loadSaved() {
    clear(savedBox);
    savedBox.appendChild(el("h2", {}, "Saved maps"));
    if (!admin.has()) {
      savedBox.appendChild(el("p", { class: "ed-dim" }, "The server keeps maps with its admin key. Open the page with the key the server printed to save or load maps."));
      return;
    }
    try {
      const result = await api.maps();
      const maps = result && Array.isArray(result.maps) ? result.maps : [];
      if (!maps.length) {
        savedBox.appendChild(el("p", { class: "ed-dim" }, "No maps saved yet. Draw one and press Save."));
        return;
      }
      const list = el("div", { class: "ed-savedlist stack stack--tight" });
      for (const entry of maps) {
        list.appendChild(savedRow(entry));
      }
      savedBox.appendChild(list);
    } catch (error) {
      savedBox.appendChild(el("p", { class: "ed-dim" }, error && error.message ? error.message : "The saved maps did not arrive."));
    }
  }

  function savedRow(entry) {
    const row = el("div", { class: "ed-savedrow row" });
    const thumb = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    thumb.setAttribute("viewBox", "0 0 1000 1000");
    thumb.setAttribute("class", "ed-thumb");
    thumb.setAttribute("aria-hidden", "true");
    for (const land of entry.lands || []) {
      if (!Array.isArray(land.polygon)) continue;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", polyPath(land.polygon));
      path.style.fill = `var(--region-${(land.region || 0) % 6})`;
      thumb.appendChild(path);
    }
    row.appendChild(thumb);
    row.appendChild(el("span", { class: "ed-savedname" }, entry.name || "My map"));
    const actions = el("span", { class: "row ed-savedactions" },
      el("button", { type: "button", class: "btn small", onclick: () => { location.hash = `#/editor/${entry.id}`; } }, "Change"),
      el("button", { type: "button", class: "btn small", onclick: () => copyMap(entry) }, "Copy"),
      el("button", { type: "button", class: "btn small danger", onclick: () => deleteMap(entry) }, "Delete"),
    );
    row.appendChild(actions);
    return row;
  }

  async function copyMap(entry) {
    try {
      const taken = new Set((await api.maps()).maps.map((m) => m.name));
      let name = `${entry.name || "My map"} copy`;
      let n = 2;
      while (taken.has(name) && n < 50) { name = `${entry.name || "My map"} copy ${n}`; n++; }
      await api.saveMap({ ...entry, name: name.slice(0, MAX_NAME), id: undefined });
      toast("Map copied.", "good");
      loadSaved();
    } catch (error) {
      toast(error && error.message ? error.message : "The copy was not saved.", "error");
    }
  }

  async function deleteMap(entry) {
    const yes = await confirmDialog("Delete this map?", `'${entry.name || "My map"}' will be gone for good.`, "Delete", "Keep it");
    if (!yes) return;
    try {
      await api.removeMap(entry.id);
      toast("Map deleted.", "good");
      loadSaved();
    } catch (error) {
      toast(error && error.message ? error.message : "The map was not deleted.", "error");
    }
  }

  // -- first load -----------------------------------------------------------------------------

  function loadDraft() {
    const draft = store.get(DRAFT_KEY, null);
    if (!draft || draft.v !== 1 || !Array.isArray(draft.grid) || draft.grid.length !== SIZE) return false;
    st.cells = Int16Array.from(draft.grid.map((v) => (Number.isInteger(v) && v >= 0 ? v : 0)));
    st.lands = Array.isArray(draft.lands) ? draft.lands.filter((l) => l && typeof l.name === "string") : [];
    st.regions = Array.isArray(draft.regions) ? draft.regions : [];
    st.sea = Array.isArray(draft.sea) ? draft.sea : [];
    st.mapName = typeof draft.mapName === "string" ? draft.mapName : "My map";
    nameInput.value = st.mapName;
    return true;
  }

  async function boot() {
    renderTools();
    renderStartBox();
    let loaded = false;
    if (mapId) {
      if (admin.has()) {
        try {
          const result = await api.maps();
          const entry = (result.maps || []).find((m) => m.id === mapId);
          if (entry) {
            loadMapData(entry);
            loaded = true;
            setStatus(`'${entry.name}' is loaded. Change it, then save.`);
          }
        } catch { /* fall through to the draft */ }
      }
      if (!loaded) {
        toast("That map was not found. Showing your last drawing.", "error");
      }
    }
    if (!loaded) loaded = loadDraft();
    if (!loaded) {
      st.regions = [{ name: "Region 1" }];
      setStatus("Drag on the sea to paint your first land. Six lands make a map.");
    }
    renderTools();
    draw();
    loadSaved();
  }

  session = {
    state: st,
    mapData: () => mapData,
    problems: () => problems,
    notes: () => notes,
  };

  boot();

  return {
    destroy() {
      destroyed = true;
      // leaving by a link fires no pagehide: the last stroke must reach the draft here
      window.removeEventListener("pagehide", onPageHide);
      flushDraft();
      if (session && session.state === st) session = null;
    },
  };
}

// -- test hooks (module scope, not window globals) -------------------------------------------

export function currentMapData() {
  return session ? session.mapData() : null;
}

export function currentProblems() {
  return session ? session.problems().map((p) => p.text) : [];
}

export function currentNotes() {
  return session ? session.notes() : [];
}