import { store } from "./ui.js";

const ADMIN_KEY = "pactbreaker.admin";
const TOKENS_KEY = "pactbreaker.tokens";
const REQUEST_TIMEOUT_MS = 20000;
const SLOW_TIMEOUT_MS = 180000; // a model or a speech server that wakes up first
const SILENCE_MS = 20000; // the server sends a sign of life every 5 s

export class ApiError extends Error {
  constructor(message, { code = "error", status = 0 } = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
  }
}

function genericMessage(status) {
  if (status === 404) return "Not found.";
  if (status === 403) return "You do not have access to that.";
  if (status === 409) return "That cannot be done now. Please try again.";
  if (status >= 500) return "The server met a problem. Please try again.";
  if (status) return "The server could not do that. Please try again.";
  return "The server did not answer. Check the connection and try again.";
}

async function readJson(response) {
  const text = await response.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch {
    if (response.ok) { // "all is well" with words nobody can read: say so instead of going on as if nothing happened
      throw new ApiError("The server's answer could not be read. Please try again.", { code: "unreadable", status: response.status });
    }
    return {};
  }
}

function errorFromResponse(response, data) {
  const error = data && typeof data === "object" ? data.error : null;
  if (error && typeof error === "object") {
    const message = typeof error.message === "string" && error.message
      ? error.message : genericMessage(response.status);
    const code = typeof error.code === "string" && error.code ? error.code : "error";
    return new ApiError(message, { code, status: response.status });
  }
  return new ApiError(genericMessage(response.status), { code: "error", status: response.status });
}

export const admin = {
  has() {
    return typeof store.get(ADMIN_KEY, null) === "string" && store.get(ADMIN_KEY, null) !== "";
  },
  take(token) {
    const value = typeof token === "string" ? token.trim() : "";
    if (!value) return false;
    store.set(ADMIN_KEY, value);
    return true;
  },
  forget() {
    store.remove(ADMIN_KEY);
  },
};

function readAllTokens() {
  const all = store.get(TOKENS_KEY, {});
  return all && typeof all === "object" && !Array.isArray(all) ? all : {};
}

export const tokens = {
  forGame(id) {
    const entry = readAllTokens()[String(id)];
    if (!entry || typeof entry !== "object") return null;
    const out = { seat: null, token: null, host: null, watch: null };
    if (Number.isInteger(entry.seat)) out.seat = entry.seat;
    if (typeof entry.token === "string" && entry.token) out.token = entry.token;
    if (typeof entry.host === "string" && entry.host) out.host = entry.host;
    if (typeof entry.watch === "string" && entry.watch) out.watch = entry.watch;
    if (out.token === null && out.host === null && out.watch === null) return null;
    return out;
  },
  save(id, entry = {}) {
    if (!entry || typeof entry !== "object") return;
    if (typeof entry.token !== "string" && typeof entry.host !== "string"
      && typeof entry.watch !== "string") return;
    const all = readAllTokens();
    const previous = all[String(id)] && typeof all[String(id)] === "object" ? all[String(id)] : {};
    const pick = (key, isGood) => {
      if (!(key in entry)) return isGood(previous[key]) ? previous[key] : null;
      return isGood(entry[key]) ? entry[key] : null;
    };
    all[String(id)] = {
      seat: pick("seat", (value) => Number.isInteger(value)),
      token: pick("token", (value) => typeof value === "string" && value),
      host: pick("host", (value) => typeof value === "string" && value),
      watch: pick("watch", (value) => typeof value === "string" && value),
    };
    store.set(TOKENS_KEY, all);
  },
  all() {
    const out = {};
    for (const [id, entry] of Object.entries(readAllTokens())) {
      const parsed = tokens.forGame(id);
      if (parsed) out[id] = parsed;
    }
    return out;
  },
  remove(id) {
    const all = readAllTokens();
    delete all[String(id)];
    store.set(TOKENS_KEY, all);
  },
};

function adminToken() {
  return admin.has() ? store.get(ADMIN_KEY, null) : undefined;
}

/** Who joins with a code chooses a name; the board and the start event still have the name the host wrote there. */
function withChosenNames(view) {
  if (!Array.isArray(view?.seats)) return view;
  const chosen = new Map(view.seats.filter((seat) => typeof seat?.name === "string" && seat.name).map((seat) => [seat.seat, seat.name]));
  for (const player of Array.isArray(view.players) ? view.players : []) {
    if (chosen.has(player?.seat)) player.name = chosen.get(player.seat);
  }
  const started = Array.isArray(view.events) ? view.events.find((event) => event?.type === "game_started") : null;
  if (Array.isArray(started?.data?.names)) started.data.names = started.data.names.map((name, seat) => chosen.get(seat) ?? name);
  return view;
}

function gameToken(id, prefer = "seat") {
  const entry = tokens.forGame(id);
  if (!entry) return undefined;
  if (prefer === "watch") return entry.watch || undefined; // a watcher uses only its watch token
  if (prefer === "host" && entry.host) return entry.host;
  if (prefer === "seat" && entry.token) return entry.token;
  return entry.token || entry.host;
}

export async function call(method, path, body, token, limit = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), limit);
  let response;
  try {
    const headers = { Accept: "application/json" };
    const init = { method, headers, signal: controller.signal };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    if (token) headers.Authorization = `Bearer ${token}`;
    response = await fetch(path, init);
  } catch (error) {
    if (error && error.name === "AbortError") {
      throw new ApiError("The server took too long to answer. Please try again.",
      { code: "timeout", status: 0 });
    }
    throw new ApiError("The server did not answer. Check the connection and try again.",
      { code: "network", status: 0 });
  } finally {
    clearTimeout(timer);
  }
  const data = await readJson(response);
  if (!response.ok) throw errorFromResponse(response, data);
  return data;
}

async function fetchWithTimeout(path, init, limit = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), limit);
  try {
    return await fetch(path, { ...init, signal: controller.signal });
  } catch (error) {
    if (error && error.name === "AbortError") {
      throw new ApiError("The server took too long to answer. Please try again.",
      { code: "timeout", status: 0 });
    }
    throw new ApiError("The server did not answer. Check the connection and try again.",
      { code: "network", status: 0 });
  } finally {
    clearTimeout(timer);
  }
}

const enc = encodeURIComponent;

export const api = {
  settings() {
    return call("GET", "/api/settings");
  },
  checkSettings(s, seats) {
    let body;
    if (s && typeof s === "object" && ("preset" in s || "changes" in s)) {
      body = { ...s };
    } else {
      body = { changes: s || {} };
    }
    if (seats !== undefined) body.seats = seats;
    return call("POST", "/api/settings/check", body, adminToken()); // the owner also gets measured times
  },
  models() {
    return call("GET", "/api/models", undefined, adminToken());
  },
  addModel(m) {
    return call("POST", "/api/models", m, adminToken());
  },
  findModels(url, key) {
    const body = { url };
    if (key) body.key = key;
    return call("POST", "/api/models/find", body, adminToken(), 12000);
  },
  removeModel(id) {
    return call("DELETE", `/api/models/${enc(id)}`, undefined, adminToken());
  },
  testModel(id) {
    return call("POST", `/api/models/${enc(id)}/test`, undefined, adminToken(), SLOW_TIMEOUT_MS);
  },
  games() {
    return call("GET", "/api/games", undefined, adminToken());
  },
  createGame(body) {
    return call("POST", "/api/games", body, adminToken());
  },
  openGame(id) {
    return call("POST", `/api/games/${enc(id)}/open`, undefined, adminToken());
  },
  async view(id, token) {
    return withChosenNames(await call("GET", `/api/games/${enc(id)}`, undefined,
      token !== undefined ? token : gameToken(id, "seat")));
  },
  watchLink(id, body = {}) {
    return call("POST", `/api/games/${enc(id)}/watch`, body, gameToken(id, "host"));
  },
  act(id, action, number) {
    return call("POST", `/api/games/${enc(id)}/act`, { action, number }, gameToken(id, "seat"));
  },
  pause(id) {
    return call("POST", `/api/games/${enc(id)}/pause`, undefined, gameToken(id, "host"));
  },
  resume(id, body) { // a cloud game after a restart needs {cloud_requests} in the body
    return call("POST", `/api/games/${enc(id)}/resume`, body, gameToken(id, "host"));
  },
  stop(id) {
    return call("POST", `/api/games/${enc(id)}/stop`, undefined, gameToken(id, "host"));
  },
  fork(id, no) {
    const body = no && typeof no === "object" ? no : { event_no: no };
    return call("POST", `/api/games/${enc(id)}/fork`, body, gameToken(id, "host"));
  },
  replace(id, seat, spec) {
    return call("POST", `/api/games/${enc(id)}/replace`, { seat, spec }, gameToken(id, "host"));
  },
  cheat(id) {
    return call("POST", `/api/games/${enc(id)}/cheat`, undefined, gameToken(id, "seat"));
  },
  free(id, seat) {
    return call("POST", `/api/games/${enc(id)}/free`, { seat }, gameToken(id, "host"));
  },
  thoughts(id, after, token) {
    const query = after !== undefined && after !== null ? `?after=${enc(after)}` : "";
    return call("GET", `/api/games/${enc(id)}/thoughts${query}`, undefined,
      token !== undefined ? token : gameToken(id, "seat"));
  },
  odds(attackers, defenders, maxLoss) {
    const body = { attackers, defenders };
    if (maxLoss !== undefined) body.max_loss = maxLoss;
    return call("POST", "/api/odds", body);
  },
  world(settings, code) {
    const body = { settings };
    if (code !== undefined) body.world_code = code;
    return call("POST", "/api/world", body, adminToken());
  },
  room(code) {
    return call("GET", `/api/rooms/${enc(code)}`);
  },
  join(code, seat, name) {
    return call("POST", `/api/rooms/${enc(code)}/join`, { seat, name });
  },
  scoreboard() {
    return call("GET", "/api/scoreboard");
  },
  goOn(id, body) { // after a stop or an error; resume() is for a pause; a cloud game may need {cloud_requests}
    return call("POST", `/api/games/${enc(id)}/continue`, body, gameToken(id, "host"));
  },
  speech() { // admin callers also get url, model, voices and has_key
    return call("GET", "/api/speech", undefined, adminToken());
  },
  setSpeech(s) {
    return call("POST", "/api/speech", s, adminToken());
  },
  findSpeech(url, key) {
    const body = { url };
    if (key) body.key = key;
    return call("POST", "/api/speech/find", body, adminToken(), 12000);
  },
  async trySpeech(body) { // -> ArrayBuffer for decodeAudioData; saves nothing
    const payload = {};
    for (const [name, value] of Object.entries(body || {})) {
      if (value !== undefined && value !== null) payload[name] = value;
    }
    const response = await fetchWithTimeout("/api/speech/try", {
      method: "POST",
      headers: { "Content-Type": "application/json",
        ...(adminToken() ? { Authorization: `Bearer ${adminToken()}` } : {}) },
      body: JSON.stringify(payload),
    }, SLOW_TIMEOUT_MS);
    if (!response.ok) throw errorFromResponse(response, await readJson(response));
    return response.arrayBuffer();
  },
  async say(id, no) { // -> ArrayBuffer for AudioContext.decodeAudioData (the page rules allow no blob: sound)
    const token = gameToken(id, "seat");
    const response = await fetchWithTimeout(`/api/games/${enc(id)}/speech`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ no }),
    }, SLOW_TIMEOUT_MS);
    if (!response.ok) throw errorFromResponse(response, await readJson(response));
    return response.arrayBuffer();
  },
  maps() {
    return call("GET", "/api/maps", undefined, adminToken());
  },
  saveMap(map) {
    return call("POST", "/api/maps", map, adminToken());
  },
  removeMap(id) {
    return call("DELETE", `/api/maps/${enc(id)}`, undefined, adminToken());
  },
  previewMap(settings, map) {
    return call("POST", "/api/world", { settings, map }, adminToken());
  },
  series(id) { // all, or one
    return call("GET", id === undefined ? "/api/series" : `/api/series/${enc(id)}`, undefined, adminToken());
  },
  createSeries(body) {
    return call("POST", "/api/series", body, adminToken());
  },
  stopSeries(id) {
    return call("POST", `/api/series/${enc(id)}/stop`, undefined, adminToken());
  },
  continueSeries(id) {
    return call("POST", `/api/series/${enc(id)}/continue`, undefined, adminToken());
  },
  removeSeries(id) {
    return call("DELETE", `/api/series/${enc(id)}`, undefined, adminToken());
  },
  async exportGame(id) {
    const token = adminToken() || gameToken(id, "seat"); // a running game goes only to the owner
    const response = await fetchWithTimeout(`/api/games/${enc(id)}/export`, {
      method: "GET",
      headers: { Accept: "application/octet-stream",
        ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
    if (!response.ok) {
      const data = await readJson(response);
      throw errorFromResponse(response, data);
    }
    return response.blob();
  },
  async importGame(file) {
    const response = await fetchWithTimeout("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream",
        ...(adminToken() ? { Authorization: `Bearer ${adminToken()}` } : {}) },
      body: file,
    });
    const data = await readJson(response);
    if (!response.ok) throw errorFromResponse(response, data);
    return data;
  },
};

function extractBlocks(buffer) {
  const blocks = [];
  let rest = buffer;
  for (;;) {
    const doubleLf = rest.indexOf("\n\n");
    const doubleCrlf = rest.indexOf("\r\n\r\n");
    let index = -1;
    let length = 0;
    if (doubleLf !== -1 && (doubleCrlf === -1 || doubleLf < doubleCrlf)) {
      index = doubleLf;
      length = 2;
    } else if (doubleCrlf !== -1) {
      index = doubleCrlf;
      length = 4;
    }
    if (index === -1) break;
    blocks.push(rest.slice(0, index));
    rest = rest.slice(index + length);
  }
  return [blocks, rest];
}

function parseBlock(block) {
  const dataLines = [];
  for (const line of block.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).replace(/^ /, ""));
    }
  }
  if (!dataLines.length) return null;
  try {
    return JSON.parse(dataLines.join("\n"));
  } catch {
    return null;
  }
}

export function live(id, options = {}) {
  const {
    after,
    onEvent,
    onText,
    onThinking,
    onDiary,
    onStatus,
    onState,
    fetchImpl = fetch,
    token,
  } = options;
  let closed = false;
  let timer = null;
  let controller = null;
  let delay = 1000;
  let lastNo = Number.isInteger(after) ? after : null;

  const callSafe = (fn, data) => {
    if (typeof fn !== "function") return;
    try {
      fn(data);
    } catch {
      /* one bad callback must not stop the stream */
    }
  };

  const handleRecord = (record) => {
    if (!record || typeof record !== "object") return;
    const { kind, data } = record;
    if (kind === "event" && data && typeof data === "object") {
      if (Number.isInteger(data.no)) {
        if (lastNo !== null && data.no <= lastNo) return;
        lastNo = data.no;
      }
      callSafe(onEvent, data);
    } else if (kind === "text") {
      if (data && typeof data === "object" && Number.isInteger(data.no) && lastNo !== null && data.no <= lastNo) return;
      callSafe(onText, data);
    } else if (kind === "thinking") {
      callSafe(onThinking, data);
    } else if (kind === "diary") {
      callSafe(onDiary, data);
    } else if (kind === "status") {
      callSafe(onStatus, data);
    }
  };

  const handleStream = async (response) => {
    if (!response.body || typeof response.body.getReader !== "function") {
      throw new Error("stream has no body");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    for (;;) {
      const quiet = setTimeout(() => controller?.abort(), SILENCE_MS); // a dead line never says so
      let part;
      try {
        part = await reader.read();
      } finally {
        clearTimeout(quiet);
      }
      const { done, value } = part;
      if (done) {
        buffer += decoder.decode();
        if (buffer.trim()) {
          const record = parseBlock(buffer);
          if (record) handleRecord(record);
        }
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      const [blocks, rest] = extractBlocks(buffer);
      buffer = rest;
      for (const block of blocks) {
        if (closed) return; // the rest of this piece came for somebody who has left
        const record = parseBlock(block);
        if (record) handleRecord(record);
      }
    }
  };

  const loop = async () => {
    while (!closed) {
      controller = new AbortController();
      try {
        const query = lastNo !== null ? `?after=${enc(lastNo)}` : "";
        const bearer = token !== undefined ? token : gameToken(id, "seat");
        const response = await fetchImpl(`/api/games/${enc(id)}/live${query}`, {
          headers: { Accept: "text/event-stream",
            ...(bearer ? { Authorization: `Bearer ${bearer}` } : {}) },
          signal: controller.signal,
        });
        if ([401, 403, 404].includes(response.status)) { // asking again cannot help: seat given away, game closed
          closed = true;
          callSafe(onState, "refused");
          return;
        }
        if (!response.ok) throw new Error(`live stream answered ${response.status}`);
        delay = 1000;
        callSafe(onState, "connected");
        await handleStream(response);
      } catch {
        if (closed) return;
      }
      if (closed) return;
      callSafe(onState, "reconnecting");
      const wait = delay;
      delay = Math.min(delay * 2, 15000);
      await new Promise((resolve) => {
        timer = setTimeout(() => {
          timer = null;
          resolve();
        }, wait);
      });
    }
  };

  loop();

  return {
    close() {
      if (closed) return;
      closed = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      if (controller) controller.abort();
    },
  };
}
