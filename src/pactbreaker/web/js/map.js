import { MARKS } from "./board.js";
import { resolveTheme } from "./themes.js";
import { loadCss } from "./ui.js";
import { spreadIslands } from "./islands.js";
import { closedBorders, pointsAlong } from "./mountains.js";

export { MARKS };

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;

const SVG_NS = "http://www.w3.org/2000/svg";
const PIP_GRID = { 1: [[0, 0]], 2: [[-0.55, -0.55], [0.55, 0.55]], 3: [[-0.55, -0.55], [0, 0], [0.55, 0.55]], 4: [[-0.55, -0.55], [0.55, -0.55], [-0.55, 0.55], [0.55, 0.55]], 5: [[-0.55, -0.55], [0.55, -0.55], [0, 0], [-0.55, 0.55], [0.55, 0.55]], 6: [[-0.55, -0.55], [0.55, -0.55], [-0.55, 0], [0.55, 0], [-0.55, 0.55], [0.55, 0.55]] };
const SINGULAR = { armies: "army", soldiers: "soldier", ships: "ship", lands: "land", provinces: "province", systems: "system", pacts: "pact", treaties: "treaty", accords: "accord" };
const REGION_FALLBACK = ["#38bdf8", "#fb923c", "#f472b6", "#a3e635", "#a78bfa", "#facc15"];

function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

function isNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function normId(value) {
  return Number.isInteger(value) && value >= 0 ? value : null;
}

function svgEl(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value !== undefined && value !== null && value !== false) node.setAttribute(key, String(value));
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === "string" || typeof child === "number") {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

function centroidOf(polygon, fallback) {
  if (Array.isArray(polygon) && polygon.length) {
    let x = 0;
    let y = 0;
    for (const point of polygon) {
      x += point[0];
      y += point[1];
    }
    return { x: x / polygon.length, y: y / polygon.length };
  }
  return fallback || { x: 0, y: 0 };
}

// The point of the land farthest from its border: there is room for the numbers, also in a crooked land.
function roomiestPoint(polygon) {
  const xs = polygon.map((p) => p[0]);
  const ys = polygon.map((p) => p[1]);
  let [x1, x2, y1, y2] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  let best = null;
  for (let pass = 0; pass < 3; pass += 1) {
    for (let i = 1; i < 12; i += 1) {
      for (let j = 1; j < 12; j += 1) {
        const x = x1 + ((x2 - x1) * i) / 12;
        const y = y1 + ((y2 - y1) * j) / 12;
        if (!pointInPolygon(x, y, polygon)) continue;
        let room = Infinity;
        for (let k = 0, m = polygon.length - 1; k < polygon.length; m = k, k += 1) {
          const [ax, ay] = polygon[m];
          const dx = polygon[k][0] - ax;
          const dy = polygon[k][1] - ay;
          const t = clamp(((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
          // a number is wider than high: room to the sides counts less
          room = Math.min(room, Math.hypot((ax + t * dx - x) / 1.4, ay + t * dy - y));
        }
        if (!best || room > best.room) best = { x, y, room };
      }
    }
    if (!best) return null;
    const w = (x2 - x1) / 6;
    const h = (y2 - y1) / 6;
    [x1, x2, y1, y2] = [best.x - w, best.x + w, best.y - h, best.y + h];
  }
  return best;
}

function fallbackPolygon(cx, cy, radius = 42) {
  const points = [];
  for (let i = 0; i < 6; i += 1) {
    const angle = (Math.PI / 3) * i + Math.PI / 6;
    points.push([cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)]);
  }
  return points;
}

function pointsString(points) {
  return points.map((point) => point[0] + "," + point[1]).join(" ");
}

function insetPoints(points, centre, factor) {
  return points.map((point) => [
    centre.x + (point[0] - centre.x) * factor,
    centre.y + (point[1] - centre.y) * factor,
  ]);
}

function pointInPolygon(x, y, polygon) {
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
    const xi = polygon[i][0];
    const yi = polygon[i][1];
    const xj = polygon[j][0];
    const yj = polygon[j][1];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function convexHull(points) {
  const pts = [...new Map(points.map((p) => [p[0] + "," + p[1], p])).values()].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (pts.length < 3) return pts;
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [];
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop();
    lower.push(p);
  }
  const upper = [];
  for (let i = pts.length - 1; i >= 0; i -= 1) {
    const p = pts[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop();
    upper.push(p);
  }
  lower.pop();
  upper.pop();
  return lower.concat(upper);
}

export function pipPositions(value) {
  const key = Number.isInteger(value) && value >= 1 && value <= 6 ? value : 1;
  return PIP_GRID[key].map((pair) => [pair[0], pair[1]]);
}

function normalizeWorld(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const territories = [];
  const rawTerritories = Array.isArray(source.territories) ? source.territories : [];
  rawTerritories.forEach((rawTerritory, index) => {
    const entry = rawTerritory && typeof rawTerritory === "object" ? rawTerritory : {};
    const id = normId(entry.id) ?? index;
    const polygon = Array.isArray(entry.polygon)
      ? entry.polygon
          .filter((point) => Array.isArray(point) && point.length >= 2 && isNum(point[0]) && isNum(point[1]))
          .map((point) => [point[0], point[1]])
      : [];
    const centre = (polygon.length >= 3 && roomiestPoint(polygon))
      || centroidOf(polygon, { x: isNum(entry.x) ? entry.x : 0, y: isNum(entry.y) ? entry.y : 0 });
    territories.push({
      id,
      name: typeof entry.name === "string" && entry.name.trim() ? entry.name : "Land " + (id + 1),
      region: normId(entry.region) ?? 0,
      x: centre.x,
      y: centre.y,
      polygon: polygon.length >= 3 ? polygon : fallbackPolygon(centre.x, centre.y),
    });
  });
  territories.sort((a, b) => a.id - b.id);
  const regions = (Array.isArray(source.regions) ? source.regions : []).map((rawRegion, index) => {
    const entry = rawRegion && typeof rawRegion === "object" ? rawRegion : {};
    const id = normId(entry.id) ?? index;
    return { id, name: typeof entry.name === "string" && entry.name.trim() ? entry.name : "Region " + (id + 1), bonus: isNum(entry.bonus) ? entry.bonus : 0 };
  });
  regions.sort((a, b) => a.id - b.id);
  const known = new Set(territories.map((territory) => territory.id));
  const normalizeEdges = (list) => {
    const seen = new Set();
    const out = [];
    for (const edge of Array.isArray(list) ? list : []) {
      if (!Array.isArray(edge) || edge.length < 2) continue;
      const a = normId(edge[0]);
      const b = normId(edge[1]);
      if (a === null || b === null || a === b || !known.has(a) || !known.has(b)) continue;
      const key = Math.min(a, b) + "|" + Math.max(a, b);
      if (!seen.has(key)) {
        seen.add(key);
        out.push([Math.min(a, b), Math.max(a, b)]);
      }
    }
    return out.sort((x, y) => x[0] - y[0] || x[1] - y[1]);
  };
  const edges = normalizeEdges(source.edges);
  const edgeKeys = new Set(edges.map((edge) => edge[0] + "|" + edge[1]));
  const seaEdges = normalizeEdges(source.sea_edges || source.seaEdges).filter((edge) => edgeKeys.has(edge[0] + "|" + edge[1]));
  return {
    name: typeof source.name === "string" ? source.name : "",
    territories,
    regions,
    edges,
    seaEdges,
    code: typeof source.code === "string" ? source.code : "",
  };
}

function normalizeBoard(board, world) {
  const source = board && typeof board === "object" ? board : {};
  const seatsById = new Map();
  const rawSeats = Array.isArray(source.seats) ? source.seats : Array.isArray(source.players) ? source.players : [];
  rawSeats.forEach((rawSeat, index) => {
    const entry = rawSeat && typeof rawSeat === "object" ? rawSeat : {};
    const seat = normId(entry.seat) ?? index;
    seatsById.set(seat, {
      seat,
      name: typeof entry.name === "string" && entry.name.trim() ? entry.name : "",
      mark: typeof entry.mark === "string" && entry.mark.trim() ? entry.mark : "",
      alive: entry.alive !== false,
    });
  });
  const byTerritory = new Map();
  if (Array.isArray(source.territories)) {
    for (const entry of source.territories) {
      if (entry && typeof entry === "object" && normId(entry.id) !== null) byTerritory.set(normId(entry.id), entry);
    }
  }
  const pickArray = (key) => (Array.isArray(source[key]) ? source[key] : null);
  const owner = pickArray("owner");
  const armies = pickArray("armies");
  const reserved = pickArray("reserved");
  const outOwner = [];
  const outArmies = [];
  const outReserved = [];
  for (const territory of world.territories) {
    const fromList = byTerritory.get(territory.id);
    let ownerValue = owner ? owner[territory.id] : fromList?.owner ?? null;
    ownerValue = normId(ownerValue);
    let armyValue = armies ? armies[territory.id] : fromList?.armies;
    armyValue = armyValue === null ? null : isNum(armyValue) && armyValue > 0 ? Math.floor(armyValue) : 0; // null: not known
    let reservedValue = reserved ? reserved[territory.id] : fromList?.reserved;
    reservedValue = isNum(reservedValue) && reservedValue > 0 ? Math.floor(reservedValue) : 0;
    outOwner.push(ownerValue);
    outArmies.push(armyValue);
    outReserved.push(reservedValue);
  }
  return { seatsById, owner: outOwner, armies: outArmies, reserved: outReserved };
}

function normalizeAttack(rollsInput) {
  if (!rollsInput || typeof rollsInput !== "object") return [];
  if (Array.isArray(rollsInput)) {
    return rollsInput.flatMap((entry) => normalizeAttack(entry));
  }
  if (rollsInput.data && typeof rollsInput.data === "object") {
    return normalizeAttack(rollsInput.data);
  }
  if (Array.isArray(rollsInput.rolls) && rollsInput.rolls.length && typeof rollsInput.rolls[0] === "object") {
    return rollsInput.rolls.flatMap((entry) => normalizeAttack(entry));
  }
  const diceList = (value) => (Array.isArray(value) ? value.filter((v) => Number.isInteger(v) && v >= 1 && v <= 6) : []);
  const entry = {
    from: normId(rollsInput.from ?? rollsInput.attacker ?? rollsInput.source),
    to: normId(rollsInput.to ?? rollsInput.target ?? rollsInput.defenderId),
    attack: diceList(rollsInput.attack ?? rollsInput.attackers ?? rollsInput.attackDice ?? rollsInput.rolls?.attack ?? rollsInput.rolls?.attackers),
    defend: diceList(rollsInput.defend ?? rollsInput.defenders ?? rollsInput.defendDice ?? rollsInput.rolls?.defend ?? rollsInput.rolls?.defenders),
    attackLoss: isNum(rollsInput.attack_loss ?? rollsInput.attackLoss) ? rollsInput.attack_loss ?? rollsInput.attackLoss : 0,
    defendLoss: isNum(rollsInput.defend_loss ?? rollsInput.defendLoss) ? rollsInput.defend_loss ?? rollsInput.defendLoss : 0,
  };
  return entry.from === null || entry.to === null ? [] : [entry];
}

let mapCounter = 0;

const GOOD_CHANCE = 70;
const POOR_CHANCE = 40;
const TAGS = new Set(["lost", "pact"]); // words on a land; every other badge is a chance

export function createMap(container, worldInput, themeInput) {
  if (!container || typeof container.setAttribute !== "function") {
    throw new TypeError("createMap needs a container element");
  }
  loadCss("map.css");
  const world = normalizeWorld(worldInput);
  if (worldInput?.code) { // a drawn map stays as it was drawn; only made-up worlds fill the space
    const box = container.getBoundingClientRect();
    world.territories = spreadIslands(world.territories, box.width > 50 && box.height > 50 ? box.width / box.height : 1.4);
  }
  let theme = resolveTheme(themeInput ?? undefined);
  let destroyed = false;
  let me = null; // the seat of whoever looks at this map
  let prevBoard = null;
  let selection = { from: null, to: null, choices: new Set(), hint: null, badges: new Map() };
  let pendingPreview = new Map();
  let lastPointerType = "mouse";
  let view = { k: 1, tx: 0, ty: 0 };
  const pickHandlers = [];
  const rejectHandlers = [];
  const timers = new Set();
  const attackTimers = new Set();
  let attackToken = 0;
  let pendingAttackResolve = null;
  let resizeObserver = null;
  let hoveredId = null;
  let focusedId = null;
  let hoverClearTimer = null;
  let lastTap = null;
  const lastState = new Map();
  const regionMode = new Map();
  const landMeta = new Map();

  container.classList.add("pb-map");
  container.classList.add("pb-theme-" + theme.id);
  container.dataset.theme = theme.id;

  const status = document.createElement("div");
  status.className = "pb-map-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.hidden = true;
  container.appendChild(status);

  const wholeMapButton = document.createElement("button");
  wholeMapButton.type = "button";
  wholeMapButton.className = "pb-whole-map";
  wholeMapButton.textContent = "Whole map";
  wholeMapButton.style.display = "none";
  container.appendChild(wholeMapButton);

  const pointsX = world.territories.flatMap((t) => t.polygon.map((p) => p[0]));
  const pointsY = world.territories.flatMap((t) => t.polygon.map((p) => p[1]));
  const minX = pointsX.length ? Math.min(...pointsX) : 0;
  const minY = pointsY.length ? Math.min(...pointsY) : 0;
  const maxX = pointsX.length ? Math.max(...pointsX) : 1000;
  const maxY = pointsY.length ? Math.max(...pointsY) : 1000;
  const pad = Math.max(24, Math.max(maxX - minX, maxY - minY) * 0.04);
  const vb = { x: minX - pad, y: minY - pad, width: maxX - minX + pad * 2, height: maxY - minY + pad * 2 };

  const svg = svgEl("svg", {
    class: "pb-map-svg",
    viewBox: vb.x + " " + vb.y + " " + vb.width + " " + vb.height,
    preserveAspectRatio: "xMidYMid meet",
    tabindex: "0",
    role: "application",
    "aria-label": "Game map. Use arrow keys to move between lands, Enter to choose a land.",
  });
  container.appendChild(svg);

  const gridLayer = svgEl("g", { class: "pb-gridlines" });
  const seaLayer = svgEl("g", { class: "pb-sea" });
  const landsLayer = svgEl("g", { class: "pb-lands" });
  const regionBorderLayer = svgEl("g", { class: "pb-region-borders" });
  const mountainLayer = svgEl("g", { class: "pb-mountains" });
  const regionLabelLayer = svgEl("g", { class: "pb-region-labels" });
  const defs = svgEl("defs");
  const clipBase = "pb-clip-" + (mapCounter += 1) + "-";
  const hatchId = "pb-hatch-" + mapCounter;
  const hatchPattern = svgEl("pattern", { id: hatchId, width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  defs.appendChild(hatchPattern);
  const arrowLayer = svgEl("g", { class: "pb-arrows" });
  const badgeLayer = svgEl("g", { class: "pb-badges" }); // the chances lie above the arrow
  const effectsLayer = svgEl("g", { class: "pb-effects" });
  const diceLayer = svgEl("g", { class: "pb-dice" });
  svg.append(defs, gridLayer, seaLayer, landsLayer, regionBorderLayer, mountainLayer, regionLabelLayer, arrowLayer, badgeLayer, effectsLayer, diceLayer);

  const territoryById = new Map(world.territories.map((t) => [t.id, t]));
  const landById = new Map();

  for (let x = Math.floor(vb.x / 100) * 100; x <= vb.x + vb.width; x += 100) {
    gridLayer.appendChild(svgEl("line", { x1: x, y1: vb.y, x2: x, y2: vb.y + vb.height }));
  }
  for (let y = Math.floor(vb.y / 100) * 100; y <= vb.y + vb.height; y += 100) {
    gridLayer.appendChild(svgEl("line", { x1: vb.x, y1: y, x2: vb.x + vb.width, y2: y }));
  }

  for (const [a, b] of world.seaEdges) {
    const from = territoryById.get(a);
    const to = territoryById.get(b);
    if (!from || !to) continue;
    const mx = (from.x + to.x) / 2;
    const my = (from.y + to.y) / 2;
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const length = Math.hypot(dx, dy) || 1;
    const offset = 14;
    const cx = mx + (-dy / length) * offset;
    const cy = my + (dx / length) * offset;
    seaLayer.appendChild(
      svgEl("path", {
        class: "pb-sea-route",
        d: "M " + from.x + " " + from.y + " Q " + cx + " " + cy + " " + to.x + " " + to.y,
        "data-from": a,
        "data-to": b,
      }),
    );
  }

  for (const territory of world.territories) {
    const centre = { x: territory.x, y: territory.y };
    const group = svgEl("g", {
      class: "pb-land",
      "data-id": territory.id,
      "data-territory": territory.id,
      tabindex: "0",
      role: "button",
    });
    const hit = svgEl("circle", { class: "pb-hit", cx: centre.x, cy: centre.y, r: 18 });
    const glow = svgEl("polygon", { class: "pb-land-glow", points: pointsString(territory.polygon) });
    // the line is drawn inside the own land only, so two neighbours show both colours side by side
    defs.appendChild(svgEl("clipPath", { id: clipBase + territory.id }, svgEl("polygon", { points: pointsString(territory.polygon) })));
    const shape = svgEl("polygon", { class: "pb-land-shape", points: pointsString(territory.polygon), "clip-path": "url(#" + clipBase + territory.id + ")" });
    const inner = svgEl("polygon", { class: "pb-land-inner", points: pointsString(insetPoints(territory.polygon, centre, 0.86)) });
    const hatch = svgEl("polygon", { class: "pb-land-hatch", points: pointsString(territory.polygon), fill: "none" });
    const nameText = svgEl("text", { class: "pb-land-name", x: centre.x, y: centre.y - 22 }, territory.name);
    const armyText = svgEl("text", { class: "pb-land-army", x: centre.x, y: centre.y + 8 }, "");
    const ownerText = svgEl("text", { class: "pb-land-owner", x: centre.x, y: centre.y + 30 }, "");
    const reservedText = svgEl("text", { class: "pb-land-reserved", x: centre.x, y: centre.y + 48 }, "");
    const pickEdge = svgEl("polygon", { class: "pb-land-pick", points: pointsString(territory.polygon) });
    const chosenEdge = svgEl("polygon", { class: "pb-land-chosen", points: pointsString(territory.polygon) });
    const chosenInner = svgEl("polygon", { class: "pb-land-chosen-inner", points: pointsString(insetPoints(territory.polygon, centre, 0.86)) });
    const badge = svgEl("g", { class: "pb-badge", "data-land": territory.id },
      svgEl("rect", { class: "pb-badge-bg" }),
      svgEl("text", { class: "pb-badge-text", x: centre.x, y: centre.y - 30 }, ""));
    badge.style.display = "none";
    group.append(hit, glow, shape, inner, hatch, pickEdge, chosenEdge, chosenInner, nameText, armyText, ownerText, reservedText);
    badgeLayer.appendChild(badge);
    group.addEventListener("keydown", (event) => onLandKey(event, territory.id));
    group.addEventListener("pointerenter", () => setHover(territory.id));
    group.addEventListener("pointerleave", () => { if (hoveredId === territory.id) setHover(null); });
    group.addEventListener("focus", () => setFocus(territory.id));
    group.addEventListener("blur", () => { if (focusedId === territory.id) setFocus(null); });
    const xs = territory.polygon.map((p) => p[0]);
    const ys = territory.polygon.map((p) => p[1]);
    const nearest = world.territories.filter((o) => o.id !== territory.id)
      .reduce((best, o) => Math.min(best, Math.hypot(o.x - territory.x, o.y - territory.y)), Infinity);
    landMeta.set(territory.id, { width: Math.max(1, Math.max(...xs) - Math.min(...xs)), height: Math.max(1, Math.max(...ys) - Math.min(...ys)), nearest: Number.isFinite(nearest) ? nearest : 1000 });
    landsLayer.appendChild(group);
    landById.set(territory.id, { group, hit, glow, shape, inner, hatch, nameText, armyText, ownerText, reservedText, pickEdge, chosenEdge, chosenInner, badge, badgeBg: badge.querySelector(".pb-badge-bg"), badgeText: badge.querySelector(".pb-badge-text"), territory });
  }

  // the border between two regions: a bright line, because a whole region gives a bonus
  const sides = new Map();
  const spotKey = (p) => Math.round(p[0] * 10) + "," + Math.round(p[1] * 10);
  for (const territory of world.territories) {
    territory.polygon.forEach((point, i) => {
      const next = territory.polygon[(i + 1) % territory.polygon.length];
      const key = [spotKey(point), spotKey(next)].sort().join("|");
      const other = sides.get(key);
      if (other === undefined) sides.set(key, territory.region);
      else if (other !== territory.region) {
        regionBorderLayer.appendChild(svgEl("line", { class: "pb-region-border", x1: point[0], y1: point[1], x2: next[0], y2: next[1] }));
      }
    });
  }

  // lands that touch without being joined: mountains, so nobody plans a way that does not exist
  const closed = closedBorders(world);
  for (const border of closed) {
    const group = svgEl("g", { class: "pb-mountain", "data-from": border.a, "data-to": border.b });
    for (const run of border.runs) {
      group.appendChild(svgEl("polyline", { class: "pb-ridge", points: pointsString(run) }));
      const d = pointsAlong(run, 19).map(([x, y]) => `M ${x - 10} ${y + 7} L ${x} ${y - 10} L ${x + 10} ${y + 7} Z`).join(" ");
      group.appendChild(svgEl("path", { class: "pb-peaks", d }));
    }
    mountainLayer.appendChild(group);
  }
  if (closed.length || world.seaEdges.length) {
    const legend = document.createElement("div");
    legend.className = "pb-map-legend";
    const line = (sign, text) => {
      const row = document.createElement("span");
      const mark = document.createElement("span");
      mark.setAttribute("aria-hidden", "true");
      mark.className = "pb-legend-mark";
      mark.textContent = sign;
      row.append(mark, " " + text);
      legend.appendChild(row);
    };
    if (closed.length) line("▲▲", "Mountains: no way through");
    if (world.seaEdges.length) line("- - -", "Sea route: joined over water");
    container.appendChild(legend);
  }

  const regionLabelById = new Map();
  for (const region of world.regions) {
    const members = world.territories.filter((t) => t.region === region.id);
    if (!members.length) continue;
    const cx = members.reduce((sum, t) => sum + t.x, 0) / members.length;
    const cy = members.reduce((sum, t) => sum + t.y, 0) / members.length;
    const label = svgEl("text", { class: "pb-region-label", x: cx, y: cy, "data-region": region.id },
      region.name + (region.bonus ? " +" + region.bonus : ""));
    label.style.display = "none";
    regionLabelLayer.appendChild(label);
    regionLabelById.set(region.id, label);
  }

  const neighbours = new Map();
  for (const territory of world.territories) neighbours.set(territory.id, []);
  for (const [a, b] of world.edges) {
    if (neighbours.has(a)) neighbours.get(a).push(b);
    if (neighbours.has(b)) neighbours.get(b).push(a);
  }

  function reducedMotion() {
    try {
      return Boolean(globalThis.matchMedia && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch {
      return false;
    }
  }

  function seatColour(seat) {
    if (seat === null || seat === undefined) return theme.css["--dim"] || "#7fb6cc";
    const colours = theme.seatColours && theme.seatColours.length ? theme.seatColours : ["#9fb3c8"];
    return colours[seat % colours.length];
  }

  function seatName(seat) {
    if (seat === null || seat === undefined) return "Unclaimed";
    const player = prevBoard && prevBoard.seatsById.get(seat);
    if (player && player.name) return player.name;
    const names = theme.seatNames && theme.seatNames.length ? theme.seatNames : [];
    return names[seat % names.length] || "Seat " + (seat + 1);
  }

  function seatMark(board, seat) {
    const info = board ? board.seatsById.get(seat) : null;
    if (info && info.mark) return info.mark;
    if (seat === null || seat === undefined) return "";
    return MARKS[seat % MARKS.length];
  }

  function regionColour(regionId) {
    const fromCss = theme.css && theme.css["--region-" + regionId];
    if (fromCss) return fromCss;
    return REGION_FALLBACK[regionId % REGION_FALLBACK.length];
  }

  function armyWord(count) {
    if (count === 1) return SINGULAR[theme.armiesWord] || theme.armiesWord.replace(/s$/, "");
    return theme.armiesWord || "armies";
  }

  function later(ms, fn, set = timers) {
    const id = setTimeout(() => {
      set.delete(id);
      fn();
    }, ms);
    set.add(id);
    return id;
  }

  function cancelTimers(set) {
    for (const id of set) clearTimeout(id);
    set.clear();
  }

  function clearEffects() {
    for (const node of [...effectsLayer.querySelectorAll(".pb-beam")]) node.remove();
    while (diceLayer.firstChild) diceLayer.removeChild(diceLayer.firstChild);
  }

  function cancelAttack() {
    attackToken += 1;
    cancelTimers(attackTimers); // only those of the dice: a land that flashes ends its flash itself
    clearEffects();
    if (pendingAttackResolve) {
      const resolve = pendingAttackResolve;
      pendingAttackResolve = null;
      resolve();
    }
  }

  function applyThemeToDom() {
    container.classList.remove("pb-theme-" + (applyThemeToDom.previous || ""));
    container.classList.add("pb-theme-" + theme.id);
    container.dataset.theme = theme.id;
    container.style.setProperty("--pb-line-width", String(theme.line.width || 2));
    container.style.setProperty("--pb-line-glow", String(theme.line.glow || 0));
    container.style.setProperty("--pb-dash", theme.line.dash || "6 4");
    container.style.setProperty("--pb-corner", theme.line.corner || "round");
    for (const [key, value] of Object.entries(theme.css || {})) {
      container.style.setProperty(key, value);
    }
    while (hatchPattern.firstChild) hatchPattern.removeChild(hatchPattern.firstChild);
    hatchPattern.appendChild(svgEl("line", { x1: 0, y1: 0, x2: 0, y2: 7, stroke: theme.css["--dim"] || "#7fb6cc", "stroke-width": 1.3 }));
    applyThemeToDom.previous = theme.id;
  }
  applyThemeToDom.previous = theme.id;
  applyThemeToDom();

  function screenScale() {
    const rect = svg.getBoundingClientRect();
    if (!rect.width || !rect.height) return 1;
    return Math.min(rect.width / vb.width, rect.height / vb.height);
  }

  function screenToViewBox(clientX, clientY) {
    const rect = svg.getBoundingClientRect();
    const scale = screenScale();
    const offsetX = rect.left + (rect.width - vb.width * scale) / 2;
    const offsetY = rect.top + (rect.height - vb.height * scale) / 2;
    return { x: vb.x + (clientX - offsetX) / scale, y: vb.y + (clientY - offsetY) / scale };
  }

  function viewBoxToWorld(point) {
    return { x: (point.x - view.tx) / view.k, y: (point.y - view.ty) / view.k };
  }

  function fontSizes() {
    const eff = Math.max(0.05, (screenScale() || 1) * view.k);
    return {
      army: clamp(17 / eff, 24, 64), // the number is what counts: easy to read at a glance
      name: clamp(11 / eff, 13, 48),
      owner: clamp(10 / eff, 12, 48),
      reserved: clamp(10 / eff, 11, 40),
      region: clamp(10 / eff, 16, 48),
      badge: clamp(12.5 / eff, 14, 44),
    };
  }

  function updateLabelLayout() {
    const sizes = fontSizes();
    svg.style.setProperty("--pb-army-size", sizes.army + "px");
    for (const entry of landById.values()) {
      const cy = entry.territory.y;
      const armyY = cy + sizes.army * 0.35;
      const nameY = armyY - sizes.army * 0.9 - sizes.name * 0.35 - Math.max(2, sizes.army * 0.12);
      const ownerY = armyY + sizes.army * 0.25 + sizes.owner * 0.75 + Math.max(2, sizes.army * 0.12);
      const reservedY = ownerY + sizes.owner * 0.25 + sizes.reserved * 0.75 + Math.max(2, sizes.reserved * 0.12);
      const set = (node, size, y) => {
        node.style.fontSize = size + "px";
        node.style.strokeWidth = String(Math.max(3, size * 0.15));
        node.setAttribute("x", String(entry.territory.x));
        node.setAttribute("y", String(y));
      };
      set(entry.nameText, sizes.name, nameY);
      entry.nameText.setAttribute("x", String(nameX(entry.territory, nameY, sizes.name) ?? entry.territory.x));
      set(entry.armyText, sizes.army, armyY);
      set(entry.ownerText, sizes.owner, ownerY);
      set(entry.reservedText, sizes.reserved, reservedY);
      if (entry.badgeText) {
        const badgeY = armyY + sizes.badge * 1.75; // under the number: in small lands the name keeps its place
        entry.badgeText.style.fontSize = sizes.badge + "px";
        entry.badgeText.style.strokeWidth = String(Math.max(3, sizes.badge * 0.15));
        entry.badgeText.setAttribute("x", String(entry.territory.x));
        entry.badgeText.setAttribute("y", String(badgeY));
        const w = Math.max(30, (entry.badgeText.textContent || "").length * sizes.badge * 0.62 + 12);
        const h = sizes.badge * 1.55;
        if (entry.badgeBg) {
          entry.badgeBg.setAttribute("x", String(entry.territory.x - w / 2));
          entry.badgeBg.setAttribute("y", String(badgeY - h + 4));
          entry.badgeBg.setAttribute("width", String(w));
          entry.badgeBg.setAttribute("height", String(h));
        }
      }
    }
    for (const label of regionLabelById.values()) {
      label.style.fontSize = sizes.region + "px";
      label.style.strokeWidth = String(Math.max(3, sizes.region * 0.16));
    }
    return sizes;
  }

  function chosenIds() {
    return [selection.from, selection.to].filter((id) => Number.isInteger(id));
  }

  function isNameFitting(entry) {
    const meta = landMeta.get(entry.territory.id);
    if (!meta) return false;
    const sizes = fontSizes();
    const width = entry.territory.name.length * 0.68 * sizes.name;
    if (width <= meta.nearest * 0.92 && sizes.name <= meta.width * 0.38 && sizes.name <= meta.height * 0.55) return true;
    // a close neighbour says nothing about a long land: measure the land itself where the name stands
    return nameX(entry.territory, parseFloat(entry.nameText.getAttribute("y")) || 0, sizes.name) !== null;
  }

  /** Where the middle of the name goes so that all of it is inside the land: over the number, or a little aside; null: no room. */
  function nameX(territory, baseline, size) {
    let left = -Infinity;
    let right = Infinity;
    const points = territory.polygon;
    for (const y of [baseline - size * 0.75, baseline]) {
      for (let i = 0; i < points.length; i += 1) {
        const [x1, y1] = points[i];
        const [x2, y2] = points[(i + 1) % points.length];
        if ((y1 > y) === (y2 > y)) continue;
        const x = x1 + ((y - y1) / (y2 - y1)) * (x2 - x1);
        if (x <= territory.x) left = Math.max(left, x);
        else right = Math.min(right, x);
      }
    }
    const half = (territory.name.length * 0.62 * size) / 2 + 3;
    if (!Number.isFinite(left) || !Number.isFinite(right) || right - left < half * 2) return null;
    return clamp(territory.x, left + half, right - half);
  }

  function isNameVisible(entry) {
    const id = entry.territory.id;
    if (hoveredId === id || focusedId === id || chosenIds().includes(id)) return true;
    for (const chosen of chosenIds()) {
      if ((neighbours.get(chosen) || []).includes(id)) return true;
    }
    return isNameFitting(entry);
  }

  function isOwnerVisible(entry) {
    if (hasChances()) return false; // the chance stands there now
    const id = entry.territory.id;
    return hoveredId === id || focusedId === id || chosenIds().includes(id);
  }

  function refreshLandLabels() {
    for (const entry of landById.values()) {
      entry.nameText.style.display = isNameVisible(entry) ? "block" : "none";
      entry.ownerText.style.display = isOwnerVisible(entry) ? "block" : "none";
      entry.armyText.style.display = "";
      entry.reservedText.style.display = (entry.reservedText.textContent || "").trim() ? "block" : "none";
    }
  }

  function textBox(x, baseline, fontSize, length) {
    const halfW = (length * 0.68 * fontSize) / 2 + fontSize * 0.25 + 3;
    return { x1: x - halfW, x2: x + halfW, y1: baseline - fontSize * 0.98, y2: baseline + fontSize * 0.45 };
  }

  function boxesOverlap(a, b) {
    return a.x1 < b.x2 && a.x2 > b.x1 && a.y1 < b.y2 && a.y2 > b.y1;
  }

  function landLabelBoxes(sizes) {
    const boxes = [];
    for (const entry of landById.values()) {
      const x = entry.territory.x;
      const yOf = (node) => parseFloat(node.getAttribute("y")) || 0;
      if ((entry.armyText.textContent || "").trim()) boxes.push(textBox(x, yOf(entry.armyText), sizes.army, entry.armyText.textContent.length - (Number(entry.group.dataset.preview) > 0 ? 0.8 : 0)));
      if (entry.nameText.style.display !== "none" && isNameVisible(entry)) boxes.push(textBox(parseFloat(entry.nameText.getAttribute("x")) || x, yOf(entry.nameText), sizes.name, entry.territory.name.length));
      if (isOwnerVisible(entry)) {
        const state = lastState.get(entry.territory.id);
        boxes.push(textBox(x, yOf(entry.ownerText), sizes.owner, seatName(state ? state.owner : null).length));
      }
      if ((entry.reservedText.textContent || "").trim()) boxes.push(textBox(x, yOf(entry.reservedText), sizes.reserved, entry.reservedText.textContent.length));
    }
    return boxes;
  }

  function regionCandidates(members, cx, cy, sizes) {
    const seen = new Set();
    const out = [];
    const add = (x, y) => {
      const key = Math.round(x) + "," + Math.round(y);
      if (seen.has(key) || !Number.isFinite(x) || !Number.isFinite(y)) return;
      seen.add(key);
      out.push({ x, y });
    };
    const stepX = Math.max(18, sizes.region * 0.9);
    const stepY = Math.max(16, sizes.region * 0.85);
    for (let i = -1; i <= 1; i += 1) for (let j = -1.5; j <= 1.51; j += 0.5) add(cx + i * stepX, cy + j * stepY);
    const d1 = Math.max(24, sizes.army * 1.1);
    const d2 = Math.max(44, sizes.army * 1.8 + sizes.name * 0.8);
    const d3 = Math.max(64, (sizes.army + sizes.name + sizes.owner) * 1.2);
    for (const t of members) {
      for (const d of [d1, d2, d3]) {
        add(t.x, t.y - d); add(t.x, t.y + d); add(t.x - d, t.y); add(t.x + d, t.y);
        add(t.x - d1, t.y - d1); add(t.x + d1, t.y - d1); add(t.x - d1, t.y + d1); add(t.x + d1, t.y + d1);
      }
      add((t.x + cx) / 2, (t.y + cy) / 2 - sizes.region * 0.8);
      add((t.x + cx) / 2, (t.y + cy) / 2 + sizes.region * 0.8);
    }
    const pairs = [];
    if (members.length <= 10) {
      for (let i = 0; i < members.length; i += 1) for (let j = i + 1; j < members.length; j += 1) pairs.push([members[i], members[j]]);
    } else {
      for (const t of members) {
        const near = [...members].filter((o) => o !== t).sort((a, b) => Math.hypot(a.x - t.x, a.y - t.y) - Math.hypot(b.x - t.x, b.y - t.y)).slice(0, 2);
        for (const o of near) pairs.push([t, o]);
      }
    }
    for (const [a, b] of pairs) {
      const mx = (a.x + b.x) / 2;
      const my = (a.y + b.y) / 2;
      add(mx, my);
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const len = Math.hypot(dx, dy) || 1;
      for (const off of [-stepY, stepY]) add(mx + (-dy / len) * off, my + (dx / len) * off);
    }
    return out;
  }

  function edgeCandidates(members, cx, cy, sizes) {
    const points = members.flatMap((t) => t.polygon);
    const hull = convexHull(points);
    if (hull.length < 2) return [];
    const seen = new Set();
    const out = [];
    const add = (x, y) => {
      const key = Math.round(x) + "," + Math.round(y);
      if (seen.has(key)) return;
      seen.add(key);
      out.push({ x, y });
    };
    for (let i = 0; i < hull.length; i += 1) {
      const a = hull[i];
      const b = hull[(i + 1) % hull.length];
      const mx = (a[0] + b[0]) / 2;
      const my = (a[1] + b[1]) / 2;
      let nx = -(b[1] - a[1]);
      let ny = b[0] - a[0];
      const len = Math.hypot(nx, ny) || 1;
      nx /= len; ny /= len;
      if (nx * (mx - cx) + ny * (my - cy) < 0) { nx = -nx; ny = -ny; }
      add(mx, my);
      for (const d of [sizes.region * 0.55, -sizes.region * 0.55, sizes.region * 1.1, -sizes.region * 1.1]) add(mx + nx * d, my + ny * d);
      for (const [vx, vy] of [a, b]) add(vx + nx * sizes.region * 0.6, vy + ny * sizes.region * 0.6);
    }
    return out;
  }

  function refreshRegionVisibility() {
    const chosen = territoryById.get(selection?.to ?? selection?.from)?.region; // the panel speaks of this one
    for (const [regionId, label] of regionLabelById) {
      label.classList.toggle("is-asked", regionId === chosen);
      if (regionMode.get(regionId) !== "hover") {
        label.style.display = "";
        continue;
      }
      const hoverRegion = hoveredId !== null ? territoryById.get(hoveredId)?.region : undefined;
      const focusRegion = focusedId !== null ? territoryById.get(focusedId)?.region : undefined;
      label.style.display = hoverRegion === regionId || focusRegion === regionId || chosen === regionId ? "" : "none";
    }
  }

  function placeRegionLabels() {
    if (!regionLabelById.size) return;
    const sizes = updateLabelLayout();
    const obstacles = landLabelBoxes(sizes);
    const placed = [];
    for (const region of world.regions) {
      const label = regionLabelById.get(region.id);
      if (!label) continue;
      const members = world.territories.filter((t) => t.region === region.id);
      if (!members.length) continue;
      const cx = members.reduce((sum, t) => sum + t.x, 0) / members.length;
      const cy = members.reduce((sum, t) => sum + t.y, 0) / members.length;
      const length = label.textContent.length;
      const boxFor = (point) => textBox(point.x, point.y, sizes.region, length);
      const inView = (box) => box.x1 >= vb.x - 2 && box.x2 <= vb.x + vb.width + 2 && box.y1 >= vb.y - 2 && box.y2 <= vb.y + vb.height + 2;
      const freeOf = (box, extra) => [...obstacles, ...placed, ...(extra || [])].every((o) => !boxesOverlap(box, o));
      const insideMember = (point) => members.some((t) => pointInPolygon(point.x, point.y, t.polygon));
      let chosen = null;
      let mode = "always";
      for (const point of regionCandidates(members, cx, cy, sizes)) {
        const box = boxFor(point);
        if (!inView(box) || !freeOf(box)) continue;
        const score = Math.hypot(point.x - cx, point.y - cy) + (insideMember(point) ? 0 : 18);
        if (!chosen || score < chosen.score) chosen = { point, score };
      }
      if (!chosen) {
        for (const point of edgeCandidates(members, cx, cy, sizes)) {
          const box = boxFor(point);
          if (!inView(box) || !freeOf(box)) continue;
          const score = Math.hypot(point.x - cx, point.y - cy);
          if (!chosen || score < chosen.score) chosen = { point, score };
        }
      }
      if (chosen) {
        label.setAttribute("x", String(chosen.point.x));
        label.setAttribute("y", String(chosen.point.y));
        regionMode.set(region.id, "always");
        placed.push(boxFor(chosen.point));
      } else {
        let best = { x: cx, y: cy, score: Infinity };
        for (const point of regionCandidates(members, cx, cy, sizes)) {
          const box = boxFor(point);
          let bad = 0;
          for (const o of obstacles) if (boxesOverlap(box, o)) bad += 1;
          const score = bad * 1000 + Math.hypot(point.x - cx, point.y - cy) * 0.1 + (insideMember(point) ? 0 : 8);
          if (score < best.score) best = { x: point.x, y: point.y, score };
        }
        label.setAttribute("x", String(best.x));
        label.setAttribute("y", String(best.y));
        regionMode.set(region.id, "hover");
      }
    }
    refreshRegionVisibility();
  }

  function setHover(id) {
    if (hoveredId === id) return;
    if (hoverClearTimer) { clearTimeout(hoverClearTimer); hoverClearTimer = null; }
    hoveredId = id;
    refreshLandLabels();
    placeRegionLabels();
  }

  function setFocus(id) {
    if (focusedId === id) return;
    focusedId = id;
    refreshLandLabels();
    placeRegionLabels();
  }

  function territoryAt(worldPoint) {
    for (const territory of world.territories) {
      if (pointInPolygon(worldPoint.x, worldPoint.y, territory.polygon)) return territory.id;
    }
    return null;
  }

  function applyTransform() {
    svg.setAttribute("transform", "");
    const transform = "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")";
    for (const layer of [gridLayer, seaLayer, landsLayer, regionBorderLayer, mountainLayer, regionLabelLayer, arrowLayer, badgeLayer, effectsLayer, diceLayer]) {
      layer.setAttribute("transform", transform); // every layer, or its things stay behind when the map is zoomed
    }
    container.dataset.zoom = String(view.k);
    container.classList.toggle("pb-zoomed", view.k >= 1.2);
    container.classList.toggle("pb-zoomed-names", view.k >= 1.5);
    const touchAction = view.k > 1.001 ? "none" : "pan-y";
    container.style.touchAction = touchAction;
    svg.style.touchAction = touchAction;
    wholeMapButton.style.display = view.k > 1.001 ? "" : "none";
    const scale = screenScale() || 1;
    const hitRadius = Math.max(6, 14 / (scale * view.k));
    for (const entry of landById.values()) entry.hit.setAttribute("r", String(hitRadius));
    updateLabelLayout();
    refreshLandLabels();
    placeRegionLabels();
  }

  function zoomAt(clientX, clientY, factor) {
    const newK = clamp(view.k * factor, MIN_ZOOM, MAX_ZOOM);
    if (newK === view.k) return;
    const anchor = screenToViewBox(clientX, clientY);
    const worldPoint = viewBoxToWorld(anchor);
    view.k = newK;
    view.tx = anchor.x - newK * worldPoint.x;
    view.ty = anchor.y - newK * worldPoint.y;
    applyTransform();
  }

  function zoomBy(factor) {
    const rect = svg.getBoundingClientRect();
    zoomAt(rect.left + rect.width / 2, rect.top + rect.height / 2, factor);
  }

  function resetView() {
    view = { k: 1, tx: 0, ty: 0 };
    applyTransform();
  }
  wholeMapButton.addEventListener("click", () => resetView());

  /** Chances take the place of names; the few words do not. */
  function hasChances() {
    return [...selection.badges.values()].some((text) => !TAGS.has(text));
  }

  function refreshBadges() {
    svg.classList.toggle("pb-has-badges", hasChances());
    for (const entry of landById.values()) {
      const id = entry.territory.id;
      const state = lastState.get(id);
      const unknown = state ? !isNum(prevBoard ? prevBoard.armies[id] : undefined) : false;
      const word = selection.badges.get(id);
      const show = TAGS.has(word) || (selection.badges.has(id) && !unknown
        && (selection.choices.has(id) || selection.to === id));
      entry.badge.style.display = show ? "" : "none";
      for (const tag of TAGS) entry.badge.classList.toggle(`is-${tag}`, word === tag);
      const percent = show && !TAGS.has(word) ? Number(String(word).replace(/[^0-9.]/g, "") || NaN) : NaN;
      entry.badge.classList.toggle("is-good", percent >= GOOD_CHANCE); // seen without reading every number
      entry.badge.classList.toggle("is-poor", percent < POOR_CHANCE);
      if (show && entry.badgeText) entry.badgeText.textContent = selection.badges.get(id);
    }
  }
  function drawArrow() {
    while (arrowLayer.firstChild) arrowLayer.removeChild(arrowLayer.firstChild);
    if (!Number.isInteger(selection.from) || !Number.isInteger(selection.to) || selection.from === selection.to) return;
    const from = territoryById.get(selection.from);
    const to = territoryById.get(selection.to);
    if (!from || !to) return;
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const length = Math.hypot(dx, dy) || 1;
    // a short arrow over the border only: names and army numbers stay readable
    const at = (part) => [from.x + dx * part, from.y + dy * part];
    const reach = Math.min(26, length * 0.22) / length;
    const [x1, y1] = at(0.5 - reach);
    const [x2, y2] = at(0.5 + reach);
    arrowLayer.appendChild(svgEl("line", { class: "pb-attack-arrow", x1, y1, x2, y2 }));
    const angle = Math.atan2(dy, dx);
    const head = [[-4, -10], [12, 0], [-4, 10]];
    arrowLayer.appendChild(svgEl("polygon", {
      class: "pb-attack-arrow-head",
      points: head.map(([x, y]) => (x2 + x * Math.cos(angle) - y * Math.sin(angle)) + "," + (y2 + x * Math.sin(angle) + y * Math.cos(angle))).join(" "),
    }));
  }
  function applySelection() {
    refreshRegionVisibility();
    const hasChoices = selection.choices.size > 0;
    for (const entry of landById.values()) {
      const isChoice = selection.choices.has(entry.territory.id);
      const isChosen = entry.territory.id === selection.from || entry.territory.id === selection.to;
      entry.group.classList.toggle("pb-from", entry.territory.id === selection.from);
      entry.group.classList.toggle("pb-to", entry.territory.id === selection.to);
      entry.group.classList.toggle("pb-pickable", isChoice);
      entry.group.classList.toggle("pb-dimmed", hasChoices && !isChoice && !isChosen);
      entry.group.classList.toggle("pb-hint", Number.isInteger(selection.hint) && entry.territory.id === selection.hint);
      entry.pickEdge.style.display = isChoice ? "" : "none";
      entry.chosenEdge.style.display = isChosen ? "" : "none";
      entry.chosenInner.style.display = isChosen ? "" : "none";
    }
    refreshBadges();
    drawArrow();
    refreshLandLabels();
    placeRegionLabels();
  }

  function render(board) {
    for (const entry of landById.values()) {
      const territory = entry.territory;
      const owner = board.owner[territory.id] ?? null;
      const rawArmies = board.armies[territory.id];
      const known = isNum(rawArmies); // fog of war: null is "not known", never 0
      const armies = known ? rawArmies : 0;
      const reserved = board.reserved[territory.id] ?? 0;
      const colour = seatColour(owner);
      const tint = regionColour(territory.region);
      entry.shape.setAttribute("stroke", colour);
      entry.shape.setAttribute("stroke-width", String((theme.line.width || 2) * 2)); // half of it is clipped away
      entry.shape.setAttribute("stroke-linejoin", theme.line.corner || "round");
      entry.shape.setAttribute("fill", owner === null ? tint : colour);
      entry.shape.setAttribute("fill-opacity", owner === null ? "0.07" : me === null ? "0.12" : owner === me ? "0.34" : "0.09"); // your own lands stand out
      entry.shape.style.color = colour;
      entry.glow.style.color = colour;
      entry.glow.setAttribute("stroke", colour);
      entry.glow.setAttribute("stroke-width", String((theme.line.width || 2) + 3.2));
      entry.glow.setAttribute("stroke-linejoin", theme.line.corner || "round");
      entry.glow.style.opacity = theme.line.glow ? "0.35" : "0.08";
      entry.inner.setAttribute("stroke", tint);
      entry.inner.setAttribute("stroke-width", "1");
      entry.inner.setAttribute("fill", "none");
      const pending = pendingPreview.get(territory.id) || 0;
      if (owner === null) entry.armyText.textContent = armies ? String(armies) : "";
      else entry.armyText.replaceChildren(svgEl("tspan", { class: "pb-land-mark" }, seatMark(board, owner) + " "), document.createTextNode(known ? String(armies) : "?"));
      if (known && owner !== null && pending > 0) entry.armyText.append(svgEl("tspan", { class: "pb-land-plus", dy: "-0.45em" }, "+" + pending)); // small and raised: the land next door keeps its room
      entry.armyText.setAttribute("fill", owner === null ? theme.css["--text"] || "#e8f6ff" : colour);
      entry.ownerText.textContent = seatName(owner);
      entry.ownerText.setAttribute("fill", owner === null ? theme.css["--dim"] || "#7fb6cc" : colour);
      entry.reservedText.textContent = reserved > 0 ? reserved + " kept" : "";
      entry.reservedText.style.display = reserved > 0 ? "block" : "none";
      lastState.set(territory.id, { owner, armies, reserved });
      const hidden = !known && owner !== null;
      entry.group.classList.toggle("pb-unknown", hidden);
      entry.hatch.setAttribute("fill", hidden ? "url(#" + hatchId + ")" : "none");
      if (entry.lastKnown !== undefined && entry.lastKnown !== known && !reducedMotion()) {
        entry.armyText.classList.remove("pb-fade");
        void entry.armyText.getBoundingClientRect();
        entry.armyText.classList.add("pb-fade");
      }
      entry.lastKnown = known;
      const parts = [territory.name, seatName(owner), owner === null ? armies + " " + armyWord(armies) : hidden ? "armies not known" : armies + " " + armyWord(armies)];
      if (pending > 0) parts.push("plus " + pending + " to place");
      if (reserved > 0) parts.push(reserved + " reserved");
      entry.group.setAttribute("aria-label", parts.join(", "));
      entry.group.dataset.owner = owner === null ? "" : String(owner);
      entry.group.dataset.armies = known ? String(armies + pending) : "unknown";
      if (pending > 0) entry.group.dataset.preview = String(pending); else delete entry.group.dataset.preview;
    }
    applySelection();
  }

  function animateChange(prev, next) {
    if (reducedMotion()) return;
    for (const territory of world.territories) {
      const oldOwner = prev.owner[territory.id] ?? null;
      const newOwner = next.owner[territory.id] ?? null;
      const oldArmies = prev.armies[territory.id];
      const newArmies = next.armies[territory.id];
      const entry = landById.get(territory.id);
      if (!entry) continue;
      if (oldOwner !== newOwner && newOwner !== null) {
        const sweep = svgEl("polygon", { class: "pb-sweep", points: pointsString(territory.polygon) });
        sweep.setAttribute("fill", seatColour(newOwner));
        sweep.setAttribute("stroke", seatColour(newOwner));
        effectsLayer.appendChild(sweep);
        entry.group.classList.add("pb-conquest");
        later(620, () => {
          entry.group.classList.remove("pb-conquest");
          if (sweep.parentNode) sweep.parentNode.removeChild(sweep);
        });
      } else if (oldOwner === newOwner && newOwner !== null && isNum(newArmies) && isNum(oldArmies) && newArmies > oldArmies) {
        entry.group.classList.add("pb-pulse");
        later(560, () => entry.group.classList.remove("pb-pulse"));
      } else if ((oldOwner === newOwner && isNum(newArmies) && isNum(oldArmies) && newArmies < oldArmies - 1) || (oldOwner !== null && newOwner === null)) {
        entry.group.classList.add("pb-plague");
        later(600, () => entry.group.classList.remove("pb-plague"));
      }
    }
  }

  function distanceToPolygon(worldPoint, polygon) {
    let best = Infinity;
    for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
      const [ax, ay] = polygon[j];
      const [bx, by] = polygon[i];
      const dx = bx - ax;
      const dy = by - ay;
      const t = clamp(((worldPoint.x - ax) * dx + (worldPoint.y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
      best = Math.min(best, Math.hypot(ax + t * dx - worldPoint.x, ay + t * dy - worldPoint.y));
    }
    return best;
  }
  function hitTest(worldPoint) {
    const scale = screenScale() || 1;
    for (const territory of world.territories) {
      if (pointInPolygon(worldPoint.x, worldPoint.y, territory.polygon)) {
        if (!selection.choices.size || selection.choices.has(territory.id)) return territory.id;
      }
    }
    const candidates = selection.choices.size ? [...selection.choices] : world.territories.map((t) => t.id);
    const threshold = selection.choices.size ? 48 : 32;
    let best = null;
    let bestDistance = Infinity;
    for (const id of candidates) {
      const territory = territoryById.get(id);
      if (!territory) continue;
      const distance = Math.hypot(territory.x - worldPoint.x, territory.y - worldPoint.y) * scale;
      if (distance < bestDistance) {
        bestDistance = distance;
        best = id;
      }
    }
    return bestDistance <= threshold ? best : null;
  }
  // The land whose chance is written here. In a small land the label hangs over
  // the border, and whoever presses it means the land it belongs to.
  function badgeAt(point) {
    let best = null;
    let bestDistance = Infinity;
    for (const [id, entry] of landById) {
      if (!selection.choices.has(id) || !entry.badge || !entry.badgeBg || entry.badge.style.display === "none") continue;
      const [x, y, w, h] = ["x", "y", "width", "height"].map((name) => Number(entry.badgeBg.getAttribute(name)));
      if (!(point.x >= x && point.x <= x + w && point.y >= y && point.y <= y + h)) continue;
      const distance = Math.hypot(point.x - (x + w / 2), point.y - (y + h / 2));
      if (distance < bestDistance) { bestDistance = distance; best = id; }
    }
    return best;
  }

  // A real click: inside a polygon, or within 14 px (24 px on touch) of its
  // edge. Pickable lands go to onPick; a land that cannot be chosen now goes
  // to onReject so the panel can say why. Anything farther away is nothing.
  function pickAt(worldPoint) {
    const labelled = badgeAt(worldPoint);
    if (labelled !== null) { pick(labelled); return; }
    const scale = screenScale() || 1;
    const threshold = lastPointerType === "touch" ? 24 : 14;
    let inside = null;
    for (const territory of world.territories) {
      if (pointInPolygon(worldPoint.x, worldPoint.y, territory.polygon)) { inside = territory.id; break; }
    }
    let target = inside;
    if (target === null) {
      let bestDistance = Infinity;
      for (const territory of world.territories) {
        const distance = distanceToPolygon(worldPoint, territory.polygon) * scale * view.k;
        if (distance < bestDistance) { bestDistance = distance; target = territory.id; }
      }
      if (bestDistance > threshold) return;
    }
    if (selection.choices.size && !selection.choices.has(target)) {
      for (const handler of [...rejectHandlers]) {
        try { handler(target); } catch { continue; }
      }
      return;
    }
    pick(target);
  }

  function pick(id) {
    if (destroyed || id === null || id === undefined) return;
    for (const handler of [...pickHandlers]) {
      try {
        handler(id);
      } catch {
        continue;
      }
    }
  }

  function onLandKey(event, id) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      pick(id);
      return;
    }
    const directions = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] };
    const direction = directions[event.key];
    if (direction) {
      event.preventDefault();
      const current = territoryById.get(id);
      const pool = neighbours.get(id) && neighbours.get(id).length ? neighbours.get(id) : world.territories.map((t) => t.id).filter((candidate) => candidate !== id);
      let best = null;
      let bestScore = -Infinity;
      for (const candidateId of pool) {
        const candidate = territoryById.get(candidateId);
        if (!candidate) continue;
        const dx = candidate.x - current.x;
        const dy = candidate.y - current.y;
        const length = Math.hypot(dx, dy) || 1;
        const dot = (dx / length) * direction[0] + (dy / length) * direction[1];
        if (dot < 0.45) continue;
        const score = dot - length / 20000;
        if (score > bestScore) {
          bestScore = score;
          best = candidateId;
        }
      }
      if (best !== null) landById.get(best)?.group.focus();
      return;
    }
    if (event.key === "Home" && world.territories.length) landById.get(world.territories[0].id)?.group.focus();
    if (event.key === "End" && world.territories.length) landById.get(world.territories[world.territories.length - 1].id)?.group.focus();
  }

  const pointers = new Map();
  let drag = null;
  let pinch = null;

  svg.addEventListener("pointerdown", (event) => {
    if (destroyed) return;
    lastPointerType = event.pointerType || "mouse";
    try {
      svg.setPointerCapture?.(event.pointerId);
    } catch {}
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 1) {
      drag = { x: event.clientX, y: event.clientY, tx: view.tx, ty: view.ty, moved: false, pan: event.pointerType !== "touch" || view.k > 1.001 };
      if (event.pointerType === "touch") {
        const id = territoryAt(viewBoxToWorld(screenToViewBox(event.clientX, event.clientY)));
        if (id !== null) setHover(id);
      }
    } else if (pointers.size === 2) {
      const points = [...pointers.values()];
      const mid = { x: (points[0].x + points[1].x) / 2, y: (points[0].y + points[1].y) / 2 };
      pinch = { distance: Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y) || 1, k: view.k, midWorld: viewBoxToWorld(screenToViewBox(mid.x, mid.y)) };
      drag = null;
    }
  });

  svg.addEventListener("pointermove", (event) => {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    const scale = screenScale() || 1;
    if (pinch && pointers.size === 2) {
      const points = [...pointers.values()];
      const distance = Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y) || 1;
      const mid = { x: (points[0].x + points[1].x) / 2, y: (points[0].y + points[1].y) / 2 };
      const anchor = screenToViewBox(mid.x, mid.y);
      view.k = clamp(pinch.k * (distance / pinch.distance), MIN_ZOOM, MAX_ZOOM);
      view.tx = anchor.x - view.k * pinch.midWorld.x;
      view.ty = anchor.y - view.k * pinch.midWorld.y;
      applyTransform();
      return;
    }
    if (drag) {
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (Math.hypot(dx, dy) > 5) drag.moved = true;
      if (drag.moved && drag.pan) {
        view.tx = drag.tx + dx / scale;
        view.ty = drag.ty + dy / scale;
        applyTransform();
      }
    }
  });

  function endPointer(event) {
    const wasDragging = drag && drag.moved;
    const wasTouch = event.pointerType === "touch";
    pointers.delete(event.pointerId);
    if (pointers.size < 2) pinch = null;
    if (drag && !wasDragging && pointers.size === 0 && event.type === "pointerup") {
      if (view.k > 1.001 && lastTap && Date.now() - lastTap.time < 350 && Math.hypot(event.clientX - lastTap.x, event.clientY - lastTap.y) < 40) {
        lastTap = null;
        resetView();
      } else {
        lastTap = { time: Date.now(), x: event.clientX, y: event.clientY };
        lastPointerType = event.pointerType || lastPointerType;
        const worldPoint = viewBoxToWorld(screenToViewBox(event.clientX, event.clientY));
        pickAt(worldPoint);
      }
    }
    if (wasTouch && pointers.size === 0) {
      if (hoverClearTimer) clearTimeout(hoverClearTimer);
      hoverClearTimer = setTimeout(() => { hoverClearTimer = null; setHover(null); }, 2500);
    }
    if (pointers.size === 0) drag = null;
  }
  svg.addEventListener("pointerup", endPointer);
  svg.addEventListener("pointercancel", endPointer);

  svg.addEventListener("wheel", (event) => {
    if (destroyed) return;
    event.preventDefault();
    zoomAt(event.clientX, event.clientY, Math.exp(-event.deltaY * 0.0015));
  }, { passive: false });

  svg.addEventListener("dblclick", (event) => {
    event.preventDefault();
    // at 1x a double click on a land is two quick picks; zoomed in, it comes back to the whole map
    if (view.k > 1.001 || hitTest(viewBoxToWorld(screenToViewBox(event.clientX, event.clientY))) === null) resetView();
  });
  svg.addEventListener("pointerleave", () => { if (hoveredId !== null && pointers.size === 0) setHover(null); });

  svg.addEventListener("keydown", (event) => {
    if (event.target !== svg) return;
    if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoomBy(1.25);
    } else if (event.key === "-") {
      event.preventDefault();
      zoomBy(0.8);
    } else if (event.key === "0") {
      event.preventDefault();
      resetView();
    } else if (event.key.startsWith("Arrow")) {
      event.preventDefault();
      const step = 80 / view.k;
      if (event.key === "ArrowLeft") view.tx += step;
      if (event.key === "ArrowRight") view.tx -= step;
      if (event.key === "ArrowUp") view.ty += step;
      if (event.key === "ArrowDown") view.ty -= step;
      applyTransform();
    }
  });

  if (typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver(() => applyTransform());
    resizeObserver.observe(container);
  }

  function drawDie(parent, cx, cy, value, colour) {
    const s = 20;
    const front = svgEl("rect", { class: "pb-die", x: cx - s, y: cy - s, width: s * 2, height: s * 2 });
    front.setAttribute("stroke", colour);
    const back = svgEl("rect", { class: "pb-die-back", x: cx - s + s * 0.45, y: cy - s - s * 0.45, width: s * 2, height: s * 2 });
    back.setAttribute("stroke", colour);
    parent.append(back, front);
    for (const [sx, sy] of [[-s, -s], [s, -s], [-s, s], [s, s]]) {
      parent.appendChild(svgEl("line", { class: "pb-die-edge", x1: cx + sx, y1: cy + sy, x2: cx + sx + s * 0.45, y2: cy + sy - s * 0.45 }));
      parent.children[parent.children.length - 1].setAttribute("stroke", colour);
    }
    for (const [dx, dy] of pipPositions(value)) {
      const pip = svgEl("circle", { class: "pb-pip", cx: cx + dx * s, cy: cy + dy * s, r: s * 0.13 });
      pip.setAttribute("fill", colour);
      parent.appendChild(pip);
    }
  }

  function drawAttackStep(entry, dice) {
    const from = territoryById.get(entry.from);
    const to = territoryById.get(entry.to);
    if (!from || !to) return;
    const attackerColour = seatColour(prevBoard && prevBoard.owner[entry.from]);
    const defenderColour = seatColour(prevBoard && prevBoard.owner[entry.to]);
    const beam = svgEl("path", { class: "pb-beam" });
    const mx = (from.x + to.x) / 2;
    const my = (from.y + to.y) / 2;
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const length = Math.hypot(dx, dy) || 1;
    beam.setAttribute("d", "M " + from.x + " " + from.y + " Q " + (mx + (-dy / length) * 22) + " " + (my + (dx / length) * 22) + " " + to.x + " " + to.y);
    beam.setAttribute("stroke", attackerColour);
    effectsLayer.appendChild(beam);
    if (!dice) return () => beam.remove();
    // readable on a small screen too, and never over the edge of what is seen
    const eff = Math.max(0.05, (screenScale() || 1) * view.k);
    const size = clamp(0.62 / eff, 0.4, 2.4);
    const seen = { left: (vb.x - view.tx) / view.k, right: (vb.x + vb.width - view.tx) / view.k, top: (vb.y - view.ty) / view.k };
    const half = 155 * size;
    const trayX = seen.right - seen.left > 2 * half ? clamp(mx, seen.left + half, seen.right - half) : mx;
    const above = my - 60 - 55 * size;
    const trayY = above - 30 * size < seen.top ? my + 60 + 40 * size : above;
    const tray = svgEl("g", { class: "pb-dice-tray", transform: "translate(" + trayX + " " + trayY + ") scale(" + size + ")" });
    tray.setAttribute("aria-label", "Attack rolls: " + (entry.attack.join(", ") || "none") + " against " + (entry.defend.join(", ") || "none"));
    entry.attack.forEach((value, index) => drawDie(tray, -76 + (index - (entry.attack.length - 1) / 2) * 48, 0, value, attackerColour));
    entry.defend.forEach((value, index) => drawDie(tray, 60 + (index - (entry.defend.length - 1) / 2) * 48, 0, value, defenderColour));
    diceLayer.appendChild(tray);
    return () => {
      if (beam.parentNode) beam.parentNode.removeChild(beam);
      if (tray.parentNode) tray.parentNode.removeChild(tray);
    };
  }

  function normalizePreview(value) {
    const out = new Map();
    if (value instanceof Map) {
      for (const [k, v] of value) if (normId(k) !== null && Number.isInteger(v) && v > 0) out.set(normId(k), v);
    } else if (Array.isArray(value)) {
      for (const entry of value) {
        if (entry && typeof entry === "object" && normId(entry.territory ?? entry.id) !== null && Number.isInteger(entry.armies ?? entry.count) && (entry.armies ?? entry.count) > 0) {
          out.set(normId(entry.territory ?? entry.id), entry.armies ?? entry.count);
        }
      }
    } else if (value && typeof value === "object") {
      for (const [k, v] of Object.entries(value)) if (normId(Number(k)) !== null && Number.isInteger(v) && v > 0) out.set(normId(Number(k)), v);
    }
    return out;
  }
  function update(boardInput, options = {}) {
    if (destroyed) return;
    pendingPreview = normalizePreview(options && options.preview);
    const next = normalizeBoard(boardInput, world);
    const shouldAnimate = Boolean(options && options.animate) && Boolean(prevBoard) && !reducedMotion();
    const before = prevBoard;
    prevBoard = next;
    if (shouldAnimate) animateChange(before, next);
    render(next);
  }

  function select(input = {}) {
    if (destroyed) return;
    const source = input && typeof input === "object" ? input : {};
    const choicesInput = source.choices;
    let choices = new Set();
    if (choicesInput instanceof Set) choices = new Set([...choicesInput].map(normId).filter((v) => v !== null));
    else if (Array.isArray(choicesInput)) choices = new Set(choicesInput.map(normId).filter((v) => v !== null));
    const badges = new Map();
    const badgeText = (value) => {
      if (typeof value === "string" && value) return value;
      if (typeof value === "number" && Number.isFinite(value)) return value <= 1 ? Math.round(value * 100) + "%" : Math.round(value) + "%";
      if (value && typeof value === "object") return badgeText(value.text ?? value.chance ?? value.percent);
      return null;
    };
    if (source.badges instanceof Map) {
      for (const [k, v] of source.badges) { const t = badgeText(v); if (normId(k) !== null && t) badges.set(normId(k), t); }
    } else if (Array.isArray(source.badges)) {
      for (const entry of source.badges) {
        if (!entry || typeof entry !== "object") continue;
        const t = badgeText(entry.text ?? entry.chance ?? entry.percent);
        const id = normId(entry.territory ?? entry.id ?? entry.to);
        if (id !== null && t) badges.set(id, t);
      }
    } else if (source.badges && typeof source.badges === "object") {
      for (const [k, v] of Object.entries(source.badges)) { const t = badgeText(v); if (normId(Number(k)) !== null && t) badges.set(normId(Number(k)), t); }
    }
    selection = {
      from: normId(source.from),
      to: normId(source.to),
      choices,
      badges,
      hint: typeof source.hint === "string" ? source.hint : normId(source.hint),
    };
    if (typeof selection.hint === "string" && selection.hint) {
      status.textContent = selection.hint;
      status.hidden = false;
    } else {
      status.textContent = "";
      status.hidden = true;
    }
    applySelection();
  }

  function onPick(fn) {
    if (typeof fn !== "function") return () => {};
    pickHandlers.push(fn);
    return () => {
      const index = pickHandlers.indexOf(fn);
      if (index >= 0) pickHandlers.splice(index, 1);
    };
  }
  function onReject(fn) {
    if (typeof fn !== "function") return () => {};
    rejectHandlers.push(fn);
    return () => {
      const index = rejectHandlers.indexOf(fn);
      if (index >= 0) rejectHandlers.splice(index, 1);
    };
  }

  /** `dice: false` draws only the line between the lands: the dice are shown somewhere else. */
  function showAttack(rollsInput, { dice = true } = {}) {
    if (destroyed || reducedMotion()) return Promise.resolve();
    const entries = normalizeAttack(rollsInput).slice(0, 4);
    if (!entries.length) return Promise.resolve();
    cancelAttack();
    const token = attackToken;
    return new Promise((resolve) => {
      pendingAttackResolve = resolve;
      let index = 0;
      const step = () => {
        if (token !== attackToken || destroyed) {
          if (pendingAttackResolve === resolve) pendingAttackResolve = null;
          resolve();
          return;
        }
        if (index >= entries.length) {
          if (pendingAttackResolve === resolve) pendingAttackResolve = null;
          resolve();
          return;
        }
        const cleanup = drawAttackStep(entries[index], dice);
        index += 1;
        later(560, () => {
          cleanup?.();
          step();
        }, attackTimers);
      };
      step();
    });
  }

  function zoomTo(ids) {
    if (destroyed) return;
    const list = Array.isArray(ids) ? ids : [ids];
    const valid = list.map(normId).filter((id) => id !== null && territoryById.has(id));
    if (!valid.length) return;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const id of valid) {
      const territory = territoryById.get(id);
      for (const [x, y] of territory.polygon) {
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x);
        maxY = Math.max(maxY, y);
      }
    }
    const width = Math.max(1, maxX - minX);
    const height = Math.max(1, maxY - minY);
    const k = clamp(Math.min((vb.width - 48) / width, (vb.height - 48) / height), MIN_ZOOM, MAX_ZOOM);
    view.k = k;
    view.tx = vb.x + vb.width / 2 - k * ((minX + maxX) / 2);
    view.ty = vb.y + vb.height / 2 - k * ((minY + maxY) / 2);
    applyTransform();
  }

  function showPlague(ids) {
    if (destroyed || reducedMotion()) return;
    const list = (Array.isArray(ids) ? ids : [ids]).map(normId).filter((id) => id !== null && landById.has(id));
    for (const id of list) {
      const entry = landById.get(id);
      entry.group.classList.add("pb-plague");
      later(600, () => entry.group.classList.remove("pb-plague"));
    }
  }

  function animatePlace(ids) {
    if (destroyed || reducedMotion()) return;
    const list = (Array.isArray(ids) ? ids : [ids]).map(normId).filter((id) => id !== null && landById.has(id));
    for (const id of list) {
      const entry = landById.get(id);
      entry.group.classList.add("pb-pulse");
      later(560, () => entry.group.classList.remove("pb-pulse"));
    }
  }

  function setTheme(newTheme) {
    if (destroyed) return theme.id;
    theme = resolveTheme(newTheme);
    applyThemeToDom();
    if (prevBoard) render(prevBoard);
    applyTransform();
    return theme.id;
  }

  function cancelAnimations() {
    cancelAttack();
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    cancelAttack();
    cancelTimers(timers);
    if (hoverClearTimer) { clearTimeout(hoverClearTimer); hoverClearTimer = null; }
    resizeObserver?.disconnect();
    pickHandlers.length = 0;
    rejectHandlers.length = 0;
    if (status.parentNode) status.parentNode.removeChild(status);
    if (wholeMapButton.parentNode) wholeMapButton.parentNode.removeChild(wholeMapButton);
    if (svg.parentNode) svg.parentNode.removeChild(svg);
  }

  applyTransform();
  render(normalizeBoard(undefined, world));
  prevBoard = null;

  return {
    update,
    select,
    onPick,
    setMe(seat) { me = Number.isInteger(seat) ? seat : null; },
    onReject,
    showAttack,
    zoomTo,
    destroy,
    setTheme,
    showPlague,
    animatePlace,
    cancelAnimations,
  };
}
