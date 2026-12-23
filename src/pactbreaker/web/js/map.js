import { MARKS } from "./board.js";
import { resolveTheme } from "./themes.js";
import { loadCss } from "./ui.js";

export { MARKS };

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 8;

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
    armyValue = isNum(armyValue) && armyValue > 0 ? Math.floor(armyValue) : 0;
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

export function createMap(container, worldInput, themeInput) {
  if (!container || typeof container.setAttribute !== "function") {
    throw new TypeError("createMap needs a container element");
  }
  loadCss("map.css");
  const world = normalizeWorld(worldInput);
  let theme = resolveTheme(themeInput ?? undefined);
  let destroyed = false;
  let prevBoard = null;
  let selection = { from: null, to: null, choices: new Set(), hint: null };
  let view = { k: 1, tx: 0, ty: 0 };
  const pickHandlers = [];
  const timers = new Set();
  const attackTimers = new Set();
  let attackToken = 0;
  let pendingAttackResolve = null;
  let resizeObserver = null;

  container.classList.add("pb-map");
  container.classList.add("pb-theme-" + theme.id);
  container.dataset.theme = theme.id;

  const status = document.createElement("div");
  status.className = "pb-map-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.hidden = true;
  container.appendChild(status);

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
  const regionLabelLayer = svgEl("g", { class: "pb-region-labels" });
  const defs = svgEl("defs");
  const clipBase = "pb-clip-" + (mapCounter += 1) + "-";
  const effectsLayer = svgEl("g", { class: "pb-effects" });
  const diceLayer = svgEl("g", { class: "pb-dice" });
  svg.append(defs, gridLayer, seaLayer, landsLayer, regionBorderLayer, regionLabelLayer, effectsLayer, diceLayer);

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
    const nameText = svgEl("text", { class: "pb-land-name", x: centre.x, y: centre.y - 22 }, territory.name);
    const armyText = svgEl("text", { class: "pb-land-army", x: centre.x, y: centre.y + 8 }, "");
    const ownerText = svgEl("text", { class: "pb-land-owner", x: centre.x, y: centre.y + 30 }, "");
    const reservedText = svgEl("text", { class: "pb-land-reserved", x: centre.x, y: centre.y + 48 }, "");
    group.append(hit, glow, shape, inner, nameText, armyText, ownerText, reservedText);
    group.addEventListener("keydown", (event) => onLandKey(event, territory.id));
    landsLayer.appendChild(group);
    landById.set(territory.id, { group, hit, glow, shape, inner, nameText, armyText, ownerText, reservedText, territory });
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

  const regionLabelById = new Map();
  for (const region of world.regions) {
    const members = world.territories.filter((t) => t.region === region.id);
    if (!members.length) continue;
    const cx = members.reduce((sum, t) => sum + t.x, 0) / members.length;
    const cy = members.reduce((sum, t) => sum + t.y, 0) / members.length;
    // where the name is farthest from every number, near the middle of its region
    let spot = { x: cx, y: cy - 34, free: -Infinity };
    for (const t of members) {
      for (const [dx, dy] of [[0, -34], [0, 34], [0, -46], [0, 46], [(cx - t.x) / 2, (cy - t.y) / 2 - 20], [(cx - t.x) / 2, (cy - t.y) / 2 + 20]]) {
        const [x, y] = [t.x + dx, t.y + dy];
        const nearest = Math.min(...world.territories.map((o) => Math.hypot((o.x - x) / 2.4, o.y - y)));
        const free = Math.min(nearest, 26) - Math.hypot(x - cx, y - cy) / 12;
        if (free > spot.free) spot = { x, y, free };
      }
    }
    const label = svgEl("text", { class: "pb-region-label", x: spot.x, y: spot.y, "data-region": region.id },
      region.name + (region.bonus ? " +" + region.bonus : ""));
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

  function applyTransform() {
    svg.setAttribute("transform", "");
    landsLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    seaLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    gridLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    regionBorderLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    regionLabelLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    effectsLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    diceLayer.setAttribute("transform", "translate(" + view.tx + " " + view.ty + ") scale(" + view.k + ")");
    container.dataset.zoom = String(view.k);
    container.classList.toggle("pb-zoomed", view.k >= 1.2);
    container.classList.toggle("pb-zoomed-names", view.k >= 1.5);
    const showRegions = view.k >= 1.15 || world.territories.length <= 24;
    for (const label of regionLabelById.values()) label.style.display = showRegions ? "" : "none";
    const scale = screenScale() || 1;
    const hitRadius = Math.max(6, 14 / (scale * view.k));
    for (const entry of landById.values()) entry.hit.setAttribute("r", String(hitRadius));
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

  function applySelection() {
    for (const entry of landById.values()) {
      entry.group.classList.toggle("pb-from", entry.territory.id === selection.from);
      entry.group.classList.toggle("pb-to", entry.territory.id === selection.to);
      entry.group.classList.toggle("pb-pickable", selection.choices.has(entry.territory.id));
      entry.group.classList.toggle("pb-hint", Number.isInteger(selection.hint) && entry.territory.id === selection.hint);
    }
  }

  function render(board) {
    for (const entry of landById.values()) {
      const territory = entry.territory;
      const owner = board.owner[territory.id] ?? null;
      const armies = board.armies[territory.id] ?? 0;
      const reserved = board.reserved[territory.id] ?? 0;
      const colour = seatColour(owner);
      const tint = regionColour(territory.region);
      entry.shape.setAttribute("stroke", colour);
      entry.shape.setAttribute("stroke-width", String((theme.line.width || 2) * 2)); // half of it is clipped away
      entry.shape.setAttribute("stroke-linejoin", theme.line.corner || "round");
      entry.shape.setAttribute("fill", owner === null ? tint : colour);
      entry.shape.setAttribute("fill-opacity", owner === null ? "0.07" : "0.12");
      entry.shape.style.color = colour;
      entry.glow.style.color = colour;
      entry.glow.setAttribute("stroke", colour);
      entry.glow.setAttribute("stroke-width", String((theme.line.width || 2) + 3.2));
      entry.glow.setAttribute("stroke-linejoin", theme.line.corner || "round");
      entry.glow.style.opacity = theme.line.glow ? "0.35" : "0.08";
      entry.inner.setAttribute("stroke", tint);
      entry.inner.setAttribute("stroke-width", "1");
      entry.inner.setAttribute("fill", "none");
      entry.armyText.textContent = owner === null ? (armies ? String(armies) : "") : seatMark(board, owner) + " " + armies;
      entry.armyText.setAttribute("fill", owner === null ? theme.css["--text"] || "#e8f6ff" : colour);
      entry.ownerText.textContent = seatName(owner);
      entry.ownerText.setAttribute("fill", owner === null ? theme.css["--dim"] || "#7fb6cc" : colour);
      entry.reservedText.textContent = reserved > 0 ? reserved + " kept" : "";
      entry.reservedText.style.display = reserved > 0 ? "" : "none";
      const parts = [territory.name, seatName(owner), armies + " " + armyWord(armies)];
      if (reserved > 0) parts.push(reserved + " reserved");
      entry.group.setAttribute("aria-label", parts.join(", "));
      entry.group.dataset.owner = owner === null ? "" : String(owner);
      entry.group.dataset.armies = String(armies);
    }
    applySelection();
  }

  function animateChange(prev, next) {
    if (reducedMotion()) return;
    for (const territory of world.territories) {
      const oldOwner = prev.owner[territory.id] ?? null;
      const newOwner = next.owner[territory.id] ?? null;
      const oldArmies = prev.armies[territory.id] ?? 0;
      const newArmies = next.armies[territory.id] ?? 0;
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
      } else if (oldOwner === newOwner && newOwner !== null && newArmies > oldArmies) {
        entry.group.classList.add("pb-pulse");
        later(560, () => entry.group.classList.remove("pb-pulse"));
      } else if ((oldOwner === newOwner && newArmies < oldArmies - 1) || (oldOwner !== null && newOwner === null)) {
        entry.group.classList.add("pb-plague");
        later(600, () => entry.group.classList.remove("pb-plague"));
      }
    }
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
    try {
      svg.setPointerCapture?.(event.pointerId);
    } catch {}
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 1) {
      drag = { x: event.clientX, y: event.clientY, tx: view.tx, ty: view.ty, moved: false };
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
      if (drag.moved) {
        view.tx = drag.tx + dx / scale;
        view.ty = drag.ty + dy / scale;
        applyTransform();
      }
    }
  });

  function endPointer(event) {
    const wasDragging = drag && drag.moved;
    pointers.delete(event.pointerId);
    if (pointers.size < 2) pinch = null;
    if (drag && !wasDragging && pointers.size === 0 && event.type === "pointerup") {
      const worldPoint = viewBoxToWorld(screenToViewBox(event.clientX, event.clientY));
      pick(hitTest(worldPoint));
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
    // on a land it is two quick picks, for example two armies: the view must not jump then
    if (hitTest(viewBoxToWorld(screenToViewBox(event.clientX, event.clientY))) === null) resetView();
  });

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

  function drawAttackStep(entry) {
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
    const trayY = my - 115 < vb.y + 56 ? my + 100 : my - 115;
    const tray = svgEl("g", { class: "pb-dice-tray", transform: "translate(" + mx + " " + trayY + ")" });
    tray.setAttribute("aria-label", "Attack rolls: " + (entry.attack.join(", ") || "none") + " against " + (entry.defend.join(", ") || "none"));
    const attackLabel = svgEl("text", { class: "pb-dice-label", x: -62, y: -34 }, "Attack");
    const defendLabel = svgEl("text", { class: "pb-dice-label", x: 62, y: -34 }, "Defend");
    tray.append(attackLabel, defendLabel);
    entry.attack.forEach((value, index) => drawDie(tray, -62 + (index - (entry.attack.length - 1) / 2) * 48, 0, value, attackerColour));
    entry.defend.forEach((value, index) => drawDie(tray, 62 + (index - (entry.defend.length - 1) / 2) * 48, 0, value, defenderColour));
    diceLayer.appendChild(tray);
    return () => {
      if (beam.parentNode) beam.parentNode.removeChild(beam);
      if (tray.parentNode) tray.parentNode.removeChild(tray);
    };
  }

  function update(boardInput, options = {}) {
    if (destroyed) return;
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
    selection = {
      from: normId(source.from),
      to: normId(source.to),
      choices,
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

  function showAttack(rollsInput) {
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
        const cleanup = drawAttackStep(entries[index]);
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
    const k = clamp(Math.min((vb.width - 48) / width, (vb.height - 48) / height), MIN_ZOOM, 6);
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
    resizeObserver?.disconnect();
    pickHandlers.length = 0;
    if (status.parentNode) status.parentNode.removeChild(status);
    if (svg.parentNode) svg.parentNode.removeChild(svg);
  }

  applyTransform();
  render(normalizeBoard(undefined, world));
  prevBoard = null;

  return {
    update,
    select,
    onPick,
    showAttack,
    zoomTo,
    destroy,
    setTheme,
    showPlague,
    animatePlace,
    cancelAnimations,
  };
}
