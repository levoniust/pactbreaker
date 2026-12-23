import { resolveTheme } from "./themes.js";

export const MARKS = ["●", "◆", "▲", "■", "★", "✦"];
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
    const centre = centroidOf(polygon, { x: isNum(entry.x) ? entry.x : 0, y: isNum(entry.y) ? entry.y : 0 });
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

export function createMap(container, worldInput, themeInput) {
  if (!container || typeof container.setAttribute !== "function") {
    throw new TypeError("createMap needs a container element");
  }
  const world = normalizeWorld(worldInput);
  let theme = resolveTheme(themeInput ?? undefined);
  let destroyed = false;
  let prevBoard = null;
  let selection = { from: null, to: null, choices: new Set(), hint: null };
  let view = { k: 1, tx: 0, ty: 0 };
  const pickHandlers = [];
  const timers = new Set();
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

  let xs = world.territories.map((t) => t.polygon.flatMap((p) => [p[0], p[1]]));
  const allPoints = xs.flat();
  if (!allPoints.length) {
    xs = [];
  }
  let minX = Math.min(...allPoints, 0);
  let minY = Math.min(...allPoints, 0);
  let maxX = Math.max(...allPoints, 1000);
  let maxY = Math.max(...allPoints, 1000);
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
  const regionLabelLayer = svgEl("g", { class: "pb-region-labels" });
  const effectsLayer = svgEl("g", { class: "pb-effects" });
  const diceLayer = svgEl("g", { class: "pb-dice" });
  svg.append(gridLayer, seaLayer, landsLayer, regionLabelLayer, effectsLayer, diceLayer);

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
    const shape = svgEl("polygon", { class: "pb-land-shape", points: pointsString(territory.polygon) });
    const inner = svgEl("polygon", { class: "pb-land-inner", points: pointsString(insetPoints(territory.polygon, centre, 0.86)) });
    const nameText = svgEl("text", { class: "pb-land-name", x: centre.x, y: centre.y - 22 }, territory.name);
    const armyText = svgEl("text", { class: "pb-land-army", x: centre.x, y: centre.y + 8 }, "0");
    const ownerText = svgEl("text", { class: "pb-land-owner", x: centre.x, y: centre.y + 30 }, "");
    const reservedText = svgEl("text", { class: "pb-land-reserved", x: centre.x, y: centre.y + 48 }, "");
    group.append(hit, glow, shape, inner, nameText, armyText, ownerText, reservedText);
    group.addEventListener("keydown", (event) => onLandKey(event, territory.id));
    landsLayer.appendChild(group);
    landById.set(territory.id, { group, hit, glow, shape, inner, nameText, armyText, ownerText, reservedText, territory });
  }

  const regionLabelById = new Map();
  for (const region of world.regions) {
    const members = world.territories.filter((t) => t.region === region.id);
    if (!members.length) continue;
    const cx = members.reduce((sum, t) => sum + t.x, 0) / members.length;
    const cy = members.reduce((sum, t) => sum + t.y, 0) / members.length;
    const label = svgEl("text", { class: "pb-region-label", x: cx, y: cy - 34, "data-region": region.id }, region.name);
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
    if (seat === null || seat === undefined) return theme.css["--muted"] || "#7fb6cc";
    const colours = theme.seatColours && theme.seatColours.length ? theme.seatColours : ["#9fb3c8"];
    return colours[seat % colours.length];
  }

  function seatName(seat) {
    if (seat === null || seat === undefined) return "Unclaimed";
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

  function later(ms, fn) {
    const id = setTimeout(() => {
      timers.delete(id);
      fn();
    }, ms);
    timers.add(id);
    return id;
  }

  function cancelTimers() {
    for (const id of timers) clearTimeout(id);
    timers.clear();
  }

  function clearEffects() {
    while (effectsLayer.firstChild) effectsLayer.removeChild(effectsLayer.firstChild);
    while (diceLayer.firstChild) diceLayer.removeChild(diceLayer.firstChild);
  }

  function cancelAttack() {
    attackToken += 1;
    cancelTimers();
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
      entry.shape.setAttribute("stroke-width", String(theme.line.width || 2));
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
      entry.armyText.textContent = owner === null ? String(armies) : seatMark(board, owner) + " " + armies;
      entry.armyText.setAttribute("fill", owner === null ? theme.css["--fg"] || "#e8f6ff" : colour);
      entry.ownerText.textContent = seatName(owner);
      entry.ownerText.setAttribute("fill", owner === null ? theme.css["--muted"] || "#7fb6cc" : colour);
      entry.reservedText.textContent = reserved > 0 ? reserved + " kept" : "";
      entry.reservedText.style.display = reserved > 0 ? "" : "none";
      const parts = [territory.name, seatName(owner).toLowerCase(), armies + " " + armyWord(armies)];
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
    resetView();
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
    if (shouldAnimate) animateChange(prevBoard, next);
    prevBoard = next;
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
        });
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
