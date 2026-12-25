import { openBattle, rollMs } from "./battle.js";
import { el, svg, clear, toast, dialog, confirmDialog, loadCss, store } from "./ui.js";
import { admin, api, live, tokens, ApiError } from "./api.js";
import { play, forEvent, voice, audioSettings, audioPanel } from "./sound.js";
import { boardFromView, apply as boardApply, describe as boardDescribe, important as boardImportant } from "./board.js";
import { createMap, MARKS } from "./map.js";
import { THEMES, applyTheme, current as currentTheme } from "./themes.js";
import { placeAdvice, attackAdvice, percentOf } from "./advice.js";
import { mountInterviews } from "./interview.js";
import { landsCurve } from "./curve.js";
import { highlights } from "./highlights.js";
import { closedBorders } from "./mountains.js";
import { linkWarning, modelLabel } from "./words.js";

const TELL_AT_MOST = 600; // events; after a longer absence the page shows the board as it is now
const MAX_BEHIND_MS = 6000; // the screen never lags further behind the game than this
const PACE_MS = { slow: 900, normal: 450, fast: 120, instant: 0 };
const QUIET = new Set(["turn_ended", "round_ended", "attack_started", "attack_ended", "armies_left", "pact_conflict", "dice_revealed"]);
const PACE_LABELS = { slow: "Slow", normal: "Normal", fast: "Fast", instant: "At once" };

// the paid-model limit: the same number and words the new-game page shows
const CLOUD_LIMIT_DEFAULT = 200;
const CLOUD_LIMIT_STEP = 50;
const CLOUD_QUESTION_WORDS = "One question is one ask to the model; a turn takes about 3 to 12 of them, "
  + "and when the limit is reached the game pauses and nothing is lost.";

function isInt(value) {
  return Number.isInteger(value);
}

function isNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function safe(fn, fallback) {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

// a phone, upright or on its side: map and talk take turns, see the same two sizes in game.css
const PHONE = "(max-width: 640px), (orientation: landscape) and (min-width: 641px) and (max-width: 1023px) and (max-height: 500px)";
const TOUCH = typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;
const CLICK = TOUCH ? "Tap" : "Click";

function phaseLabel(phase) {
  return { placement: "placing armies", reinforce: "placing armies", attack: "attacking", move: "moving", over: "finished" }[phase] || "playing";
}

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// the server's way of saying a cloud game needs a new limit: after a restart, or when it is used up
function needsCloudLimit(error) {
  return error instanceof ApiError && /cloud_requests/.test(String(error.message || ""));
}

// the small dialog that asks for a new limit, in the same words as the new-game box
export async function cloudLimitDialog() {
  let value = CLOUD_LIMIT_DEFAULT;
  const input = el("input", {
    type: "number", inputmode: "numeric", min: "1", step: String(CLOUD_LIMIT_STEP),
    value: String(value), "aria-label": "questions in this game",
  });
  input.style.width = "6rem";
  input.style.textAlign = "center";
  const stepBy = (delta) => {
    value = Math.max(1, value + delta);
    input.value = String(value);
  };
  input.addEventListener("change", () => {
    const typed = Math.round(Number(input.value));
    value = Number.isFinite(typed) && typed >= 1 ? typed : value;
    input.value = String(value);
  });
  const answer = await dialog({
    title: "Paid model limit",
    body: el("div", { class: "stack stack--tight" },
      el("p", { class: "row" },
        el("span", {}, "Paid model: at most"),
        el("button", { type: "button", class: "btn small", "aria-label": "50 fewer questions", onclick: () => stepBy(-CLOUD_LIMIT_STEP) }, "− 50"),
        input,
        el("button", { type: "button", class: "btn small", "aria-label": "50 more questions", onclick: () => stepBy(CLOUD_LIMIT_STEP) }, "+ 50"),
        el("span", {}, "questions in this game")),
      el("p", {}, CLOUD_QUESTION_WORDS)),
    buttons: [{ label: "Cancel", value: null }, { label: "Give the limit", value: true, primary: true }],
  });
  if (answer !== true) return null;
  const typed = Math.round(Number(input.value));
  return Number.isFinite(typed) && typed >= 1 ? typed : CLOUD_LIMIT_DEFAULT;
}

// run the call; when the game wants a new limit, ask for it and run again
export async function withNewLimit(run) {
  try {
    return await run(undefined);
  } catch (error) {
    if (!needsCloudLimit(error)) throw error;
    const limit = await cloudLimitDialog();
    if (limit === null) return; // the host let it go: the game stays as it is
    return await run({ cloud_requests: limit });
  }
}

export function show(container, params) {
  if (!container || typeof container.appendChild !== "function") return { destroy() {} };
  loadCss("game.css");
  const id = params && params[1] ? String(params[1]) : "";
  const root = el("div", { class: "g-root" });
  container.appendChild(root);

  // #/watch/ID/TOKEN: keep only the watch token, and take it out of the address bar.
  // Remember in this tab that the page was opened as a watcher, so a reload of the
  // (token-free) #/game address still watches; main.js clears it when the address
  // is chosen by hash navigation, so opening #/game then keeps the seat.
  const watchSessionKey = `pactbreaker.watch-session.${id}`;
  const watchSession = {
    get() { try { return sessionStorage.getItem(watchSessionKey); } catch { return null; } },
    set() { try { sessionStorage.setItem(watchSessionKey, "1"); } catch { /* private mode: the stored watch token still decides */ } },
  };
  const watchFromLink = params && params[0] === "watch" && params[2] ? String(params[2]) : null;
  let isWatcher = false;
  if (watchFromLink) {
    tokens.save(id, { watch: watchFromLink });
    watchSession.set();
    try { history.replaceState(null, "", `#/game/${encodeURIComponent(id)}`); } catch { /* the bar keeps the token then */ }
    isWatcher = true;
  } else {
    const storedEntry = tokens.forGame(id);
    isWatcher = Boolean(storedEntry?.watch && (Boolean(watchSession.get()) || (!storedEntry.token && !storedEntry.host)));
  }
  function watchCred() {
    return isWatcher ? (watchFromLink || tokens.forGame(id)?.watch || undefined) : undefined;
  }
  function isWatcherNow() {
    if (!isWatcher && view?.you?.role === "watch") isWatcher = true;
    return isWatcher;
  }

  if (!id) {
    root.appendChild(el("main", { class: "panel stack" },
      el("h1", { tabindex: -1 }, "No game given"),
      el("p", {}, "The address needs a game number after #/game/."),
      el("div", { class: "row" }, el("a", { class: "btn primary", href: "#/" }, "Go to the start menu"))));
    return { destroy() {} };
  }

  let destroyed = false;
  let view = null;
  let board = null;
  let map = null;
  let chat = null;
  let liveHandle = null;
  let status = null;
  let viewAsked = 0;
  let viewShown = 0;
  let seconds = 0;
  let timer = null;
  let busy = false;
  let draining = false;
  let fight = null; // the battle view, while it has the panel under the map
  let holdLive = false; // the live line must not tell the end of a fight before its dice have fallen
  let queue = [];
  let chatNo = 0;
  let shownTurn = "";
  let drainTimer = null;
  let mindsWasOpen = false;
  let mindsRestarted = false;
  let overHandled = false;
  let interviewHandle = null;
  let eliminatedShown = false;
  let cheatArmedAt = 0;
  let unread = 0;
  let lastLine = "";
  let placing = new Map();
  let placeHistory = [];
  let placeSelected = null;
  let pointerDownInfo = null;
  let longPressTimer = null;
  let longPressPending = false;
  let endTurnAskedFor = null;
  let prevTurnNo = null;
  let recentLines = [];
  let optionsOpen = false;
  let attackFrom = null;
  let fromIsMyPick = false; // the player clicked this land; after a win the page goes on from the new one by itself
  let attackTo = null;
  let stopWhen = 1;
  let tapGuard = 0; // timer: after a fight that ended by itself the new buttons wait a moment
  let fightPressed = false; // the last fight was ended by a click, so no tap is under way
  let offered = false; // I have sent an offer of my own in this game
  let moveIn = null; // how many go into a land that was taken: "all" or "few"; stays as chosen; null: moveInNow() decides
  let targetPickedAt = 0;
  let oddsCache = new Map();
  let oddsShown = null;
  let moveFrom = null;
  let moveTo = null;
  let quietNumber = null; // the last thing that happened, and when this page saw it: for "has been deciding for"
  let quietSince = Date.now();
  let moveArmies = 1;
  let adviceText = null;
  let adviceStage = null;
  let adviceBusy = false;
  let pickReason = null;
  const badgeOddsCache = new Map();
  const oddsInflight = new Map();

  // -- sound -----------------------------------------------------------------------------------
  const IMPORTANT_SOUNDS = new Set(["conquer", "betrayal", "pact", "plague", "knockout", "victory"]);
  let quietCatchUp = false; // what arrives after a lost connection stays silent
  let reconnectQuietTimer = null;
  let connectionLost = false; // the server is away: show it, and come back by itself
  let accessEnded = false; // the token was refused for good (e.g. a watch link ended): say so and stop asking
  let wasConnectionLost = false;
  let soundPanelEl = null;
  let soundPanelOutside = null;
  let speechCheck = null;

  function soundPlay(kind, opts) {
    if (audioSettings.muted || audioSettings.sound <= 0) return false;
    const hook = typeof window !== "undefined" ? window.__sounds : null;
    if (typeof hook === "function") {
      try { hook(kind, opts || {}); } catch { /* a test hook never breaks the game */ }
      return true;
    }
    return play(kind, opts);
  }

  function eventSound(entry, burst) {
    if (quietCatchUp || destroyed) return;
    if (entry?.type === "placed" && entry?.seat === mySeat()) return; // the clicks already sounded
    const kind = forEvent(entry, mySeat());
    if (!kind) return;
    if (burst && !IMPORTANT_SOUNDS.has(kind)) return; // fast bots: only the important ones
    soundPlay(kind);
  }

  function speechAvailable() {
    if (!speechCheck) speechCheck = voice.available().catch(() => false);
    return speechCheck;
  }

  // Read one message aloud; if the screen is gone while the line is fetched, stop it again.
  function speakLine(no, seat) {
    if (destroyed || !isInt(no)) return;
    const who = isInt(seat) ? seat : null;
    const promise = voice.speak(id, no, { seat: who, name: seatInfo(who).name });
    if (promise && typeof promise.finally === "function") {
      promise.finally(() => { if (destroyed) voice.stop(); });
    }
  }

  function autoSpeak(entry) {
    if (!audioSettings.autoSpeak || quietCatchUp) return;
    const to = entry?.data?.to;
    if (to !== "all" && to !== mySeat()) return; // public words, and private words to this player
    void speechAvailable().then((ok) => {
      if (ok && !destroyed && !audioSettings.muted && isInt(entry?.no)) speakLine(entry.no, entry.data?.from);
    });
  }

  function soundIcon() {
    return svg("svg", { viewBox: "0 0 24 24", width: "24", height: "24", "aria-hidden": "true", focusable: "false" },
      svg("path", { d: "M4 9.5h3.5L12 5v14L7.5 14.5H4z" }),
      svg("g", { class: "g-sound-waves" },
        svg("path", { d: "M15.5 8.5a5 5 0 0 1 0 7" }),
        svg("path", { d: "M18 6a8.5 8.5 0 0 1 0 12" })),
      svg("line", { class: "g-sound-slash", x1: "4", y1: "20", x2: "20", y2: "4" }));
  }

  const soundButton = el("button", { type: "button", class: "g-sound", "aria-label": "Sound",
    onclick: () => { if (soundPanelEl) closeSoundPanel(); else openSoundPanel(); } }, soundIcon());

  function updateSoundButton() {
    soundButton.classList.toggle("g-sound--muted", Boolean(audioSettings.muted));
  }

  function toggleMute() {
    audioSettings.muted = !audioSettings.muted;
    updateSoundButton();
    toast(audioSettings.muted ? "Sound off" : "Sound on");
  }

  function openSoundPanel() {
    if (soundPanelEl || destroyed) return;
    const panel = audioPanel();
    const boxes = panel.querySelectorAll('input[type="checkbox"]');
    boxes[boxes.length - 1]?.addEventListener("change", updateSoundButton); // the mute box keeps the button in step
    soundPanelEl = el("div", { class: "g-soundpanel", role: "dialog", "aria-label": "Sound", tabindex: "-1" }, panel);
    document.body.appendChild(soundPanelEl);
    const rect = soundButton.getBoundingClientRect();
    const width = 280;
    soundPanelEl.style.left = `${Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8))}px`;
    soundPanelEl.style.top = `${Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - 160))}px`;
    soundPanelOutside = (event) => {
      if (!soundPanelEl) return;
      if (soundPanelEl.contains(event.target) || soundButton.contains(event.target)) return;
      closeSoundPanel();
    };
    document.addEventListener("pointerdown", soundPanelOutside, true);
    soundPanelEl.focus();
    updateSoundButton();
  }

  function closeSoundPanel() {
    if (!soundPanelEl) return;
    document.removeEventListener("pointerdown", soundPanelOutside, true);
    soundPanelOutside = null;
    soundPanelEl.remove();
    soundPanelEl = null;
    try { soundButton.focus(); } catch { /* the button may be gone */ }
    updateSoundButton();
  }

  function onPageHide() {
    voice.stop();
  }

  const pace = store.get("pactbreaker.game.pace", "normal");
  const dicePref = store.get("pactbreaker.game.dice", "show");
  let paceValue = PACE_MS[pace] !== undefined ? pace : "normal";
  let diceValue = ["show", "fast", "off"].includes(dicePref) ? dicePref : "show";

  const headerEl = el("header", { class: "g-header" });
  const playersEl = el("section", { class: "g-players", "aria-label": "Players" });
  const tabsEl = el("nav", { class: "g-tabs", "aria-label": "Panels" });
  const mapWrap = el("div", { class: "g-mapwrap" });
  const mapEl = el("div", { class: "g-map" });
  const turnEl = el("section", { class: "g-turn panel", "aria-label": "Your turn" });
  const leftEl = el("div", { class: "g-left" }, mapWrap, turnEl);
  mapWrap.appendChild(mapEl);
  const chatWrap = el("section", { class: "g-chatwrap", "aria-label": "Talk" });
  const chatEl = el("div", { class: "g-chat" });
  chatWrap.appendChild(chatEl);
  const mainEl = el("div", { class: "g-main" }, leftEl, chatWrap);

  const statusLine = el("p", { class: "g-status", "aria-live": "polite" }, "Loading the game...");
  const controlsEl = el("div", { class: "g-controls" });
  const pauseWrap = el("div", { class: "g-pausewrap" });
  const optionsEl = el("div", { class: "g-options", id: "g-options", hidden: true });
  const optionsHostEl = el("div", { class: "g-options-host" });
  const optionsButton = el("button", { type: "button", class: "btn small", "aria-expanded": "false", "aria-controls": "g-options",
    onclick: () => setOptionsOpen(!optionsOpen) }, "Options");
  function setOptionsOpen(open) {
    optionsOpen = Boolean(open);
    optionsEl.hidden = !optionsOpen;
    optionsButton.setAttribute("aria-expanded", String(optionsOpen));
  }
  headerEl.append(
    el("h1", { class: "g-title" }, "Pactbreaker"),
    statusLine,
    pauseWrap,
    optionsButton,
    soundButton,
  );
  updateSoundButton();
  optionsEl.append(
    controlsEl,
    optionsHostEl,
    el("button", { type: "button", class: "btn small", onclick: () => setOptionsOpen(false) }, "Close"),
  );
  root.append(headerEl, optionsEl, playersEl, tabsEl, mainEl);

  const themeSelect = el("select", { "aria-label": "Look" },
    ...Object.values(THEMES).map((theme) => el("option", { value: theme.id }, theme.title)));
  themeSelect.value = currentTheme();
  themeSelect.addEventListener("change", () => {
    applyTheme(themeSelect.value);
    try { map?.setTheme(themeSelect.value); } catch { /* map may not be ready */ }
  });
  const paceSelect = el("select", { "aria-label": "Speed of other turns" },
    ...Object.entries(PACE_LABELS).map(([value, label]) => el("option", { value }, label)));
  paceSelect.value = paceValue;
  paceSelect.addEventListener("change", () => {
    paceValue = paceSelect.value;
    store.set("pactbreaker.game.pace", paceValue);
    if (paceValue === "instant") flushQueue();
  });
  const diceSelect = el("select", { "aria-label": "Dice display" },
    el("option", { value: "show" }, "Dice: show"),
    el("option", { value: "fast" }, "Dice: fast"),
    el("option", { value: "off" }, "Dice: off"));
  diceSelect.value = diceValue;
  diceSelect.addEventListener("change", () => {
    diceValue = diceSelect.value;
    store.set("pactbreaker.game.dice", diceValue);
  });
  controlsEl.append(themeSelect, paceSelect, diceSelect,
    el("a", { class: "btn small", href: "#/rules" }, "Help"),
    el("button", { type: "button", class: "btn small", onclick: () => { location.hash = "#/"; } }, "Leave"));

  const playersTab = el("button", { type: "button", class: "g-tab", "aria-selected": "true" }, "Map");
  const chatTab = el("button", { type: "button", class: "g-tab", "aria-selected": "false" }, "Chat");
  const chatBadge = el("span", { class: "g-badge", hidden: true }, "");
  chatTab.appendChild(chatBadge);
  function setPhoneTab(which) {
    root.dataset.phoneTab = which;
    renderMapTab();
    if (matchMedia(PHONE).matches) scrollTo(0, 0); // each side starts at its top
    playersTab.setAttribute("aria-selected", String(which === "players"));
    chatTab.setAttribute("aria-selected", String(which === "chat"));
    if (which === "chat") {
      unread = 0;
      updateBadge();
    }
  }
  /** While I write, the other side says when the game waits for me there. */
  function renderMapTab() {
    const word = root.dataset.phoneTab === "chat" && view && isMyTurn() && !onlyWaiting() ? "Map: your turn" : "Map";
    if (playersTab.textContent !== word) playersTab.textContent = word;
  }
  playersTab.addEventListener("click", () => setPhoneTab("players"));
  chatTab.addEventListener("click", () => setPhoneTab("chat"));
  tabsEl.append(playersTab, chatTab);
  root.dataset.phoneTab = "players";

  function updateBadge() {
    if (unread > 0) {
      chatBadge.hidden = false;
      chatBadge.textContent = unread > 9 ? "9+" : String(unread);
    } else {
      chatBadge.hidden = true;
      chatBadge.textContent = "";
    }
  }

  function mySeat() {
    return view && isInt(view.you?.seat) ? view.you.seat : null;
  }

  function isHost() {
    return view?.you?.role === "host";
  }

  /** Whoever started the game may pause it and more, also while playing in it. */
  function runsGame() {
    return isHost() || (!isWatcher && Boolean(tokens.forGame(id)?.host));
  }

  function currentNumber() {
    if (view && isInt(view.number)) return view.number;
    if (board && isInt(board.lastNo)) return board.lastNo;
    const events = view?.events;
    if (Array.isArray(events) && events.length && isInt(events[events.length - 1]?.no)) {
      return events[events.length - 1].no;
    }
    return 0;
  }

  function seatInfo(seat) {
    const fromView = (view?.seats || []).find((entry) => entry.seat === seat);
    const player = (view?.players || []).find((entry) => entry.seat === seat);
    const theme = THEMES[currentTheme()] || THEMES.grid;
    return {
      seat,
      name: fromView?.name || player?.name || theme.seatNames?.[seat % (theme.seatNames?.length || 1)] || `Player ${seat + 1}`,
      kind: fromView?.kind || null,
      alive: (board?.seats?.find((entry) => entry.seat === seat) ?? player)?.alive !== false,
      rank: player?.rank ?? null,
      idle: player?.idle_streak ?? 0,
      nextLoss: player?.next_loss ?? null,
      kept: player?.pacts_kept ?? 0,
      broken: player?.pacts_broken ?? 0,
      mark: board?.seats?.find((entry) => entry.seat === seat)?.mark || MARKS[seat % MARKS.length],
    };
  }

  // The board is what the screen shows at this moment; the view may be older (or newer, while turns are still being shown).
  function territories() {
    const known = Array.isArray(view?.territories) ? view.territories : [];
    if (!board || !Array.isArray(board.owner) || !board.owner.length) return known;
    return board.owner.map((owner, index) => ({ id: index, owner, armies: board.armies[index], reserved: known[index]?.reserved ?? 0 }));
  }

  function turnSeatNow() {
    return isInt(board?.turn) ? board.turn : view?.turn?.seat;
  }

  function phaseNow() {
    return board?.phase || view?.phase;
  }

  function world() {
    return view?.world || { territories: [], edges: [] };
  }

  function landName(territoryId) {
    const found = (world().territories || []).find((entry) => entry.id === territoryId);
    return found?.name || `Land ${territoryId + 1}`;
  }

  function neighboursOf(territoryId) {
    const out = [];
    for (const edge of world().edges || []) {
      if (edge[0] === territoryId) out.push(edge[1]);
      if (edge[1] === territoryId) out.push(edge[0]);
    }
    return out;
  }

  /** Lands that touch this one on the map, but with mountains between them. */
  function behindMountains(territoryId) {
    return closedBorders(world()).filter((border) => border.a === territoryId || border.b === territoryId)
      .map((border) => (border.a === territoryId ? border.b : border.a));
  }

  function ownerOf(territoryId) {
    const entry = territories()[territoryId];
    return entry ? (entry.owner ?? null) : null;
  }

  function armiesOf(territoryId) {
    const entry = territories()[territoryId];
    return entry && isInt(entry.armies) ? entry.armies : 0;
  }

  function reservedOf(territoryId) {
    const entry = territories()[territoryId];
    return entry && isInt(entry.reserved) ? entry.reserved : 0;
  }

  function freeOf(territoryId) {
    return Math.max(0, armiesOf(territoryId) - Math.max(1, reservedOf(territoryId) + 1));
  }

  function armiesKnown(territoryId) {
    const entry = territories()[territoryId];
    return Boolean(entry) && isInt(entry.armies);
  }

  function attackTargets(from) {
    const seat = mySeat();
    return neighboursOf(from).filter((next) => ownerOf(next) !== seat);
  }

  /** Empty land counts too: it is taken without dice. */
  function hasTarget(territoryId) {
    return attackTargets(territoryId).length > 0;
  }

  /** Nobody loses 0.4 of an army. */
  function wholeArmies(average) {
    return average > 0 && average < 0.5 ? "almost none" : `about ${Math.round(average)}`;
  }

  /** "Oak", "Oak or Elm", "Oak, Elm or Ash": the lands this one can attack. */
  function targetNames(from) {
    return oneOf(attackTargets(from)) || "nobody";
  }

  function oneOf(lands) {
    const names = lands.map(landName);
    return names.length > 1 ? `${names.slice(0, -1).join(", ")} or ${names.at(-1)}` : names[0] || "";
  }

  /** Where the armies of a land can go, for the sentence of the move: a small screen has no room for most names. */
  function moveNames(from) {
    const lands = reachableOwn(from);
    return lands.length > 4 ? "any other land that is bright now" : oneOf(lands);
  }

  /** One sentence for whoever places armies: what stands next to this land. */
  function nextDoor(territoryId) {
    const others = attackTargets(territoryId);
    if (!others.length) return "Only your own lands are next to it, so it is safe here.";
    const enemies = others.filter((next) => isInt(ownerOf(next)));
    const seen = enemies.filter(armiesKnown).sort((a, b) => armiesOf(b) - armiesOf(a));
    if (!enemies.length) return others.every(armiesKnown) ? "No enemy is next to it, only empty land." : "Nobody can be seen next to it.";
    if (!seen.length) return "An enemy is next to it.";
    const top = seen[0];
    return `${enemies.length > 1 ? "Strongest enemy next to it" : "The enemy next to it"}: ${seatInfo(ownerOf(top)).name} on ${landName(top)} with ${armiesOf(top)}.`;
  }

  /** The region a land is in: {name, bonus, members} or null when it gives nothing. */
  function regionOf(territoryId) {
    const lands = view?.world?.territories || [];
    const number = lands[territoryId]?.region;
    const region = (view?.world?.regions || []).find((entry) => entry.id === number);
    if (!region?.bonus) return null;
    return { name: region.name, bonus: region.bonus, members: lands.map((land, index) => index).filter((index) => lands[index].region === number) };
  }

  const aTurn = (bonus) => `+${bonus} ${bonus === 1 ? "army" : "armies"} every turn`;

  /** How far I am with the region of my land, in one sentence. */
  function regionProgress(territoryId) {
    const region = regionOf(territoryId);
    if (!region) return "";
    const missing = region.members.filter((entry) => ownerOf(entry) !== mySeat());
    if (!missing.length) return `All of ${region.name} is yours: ${aTurn(region.bonus)}.`;
    if (missing.length === 1) return `Only ${landName(missing[0])} is missing for all of ${region.name}: ${aTurn(region.bonus)}.`;
    return `You hold ${region.members.length - missing.length} of ${region.members.length} lands of ${region.name} (all of them: ${aTurn(region.bonus)}).`;
  }

  /** What taking this land does to its region: mine complete, or somebody's bonus gone. */
  function regionPrize(territoryId) {
    const region = regionOf(territoryId);
    if (!region) return "";
    const others = region.members.filter((entry) => entry !== territoryId);
    if (others.every((entry) => ownerOf(entry) === mySeat())) return `With it all of ${region.name} is yours: ${aTurn(region.bonus)}.`;
    const owner = ownerOf(territoryId);
    if (isInt(owner) && others.every((entry) => ownerOf(entry) === owner)) return `It takes ${region.name} from ${seatInfo(owner).name}, who gets ${aTurn(region.bonus)} for it.`;
    return "";
  }

  /** What is lit while nothing is chosen: my lands that can attack, and every enemy land they reach without breaking a ceasefire. */
  function attackChoices() {
    const mine = attackSources();
    return new Set([...mine, ...mine.flatMap(attackTargets).filter((land) => !underTruce(land))]);
  }

  function attackSources() {
    const seat = mySeat();
    return ownedLands(seat).filter((entry) => freeOf(entry) >= 1 && hasTarget(entry));
  }

  /** After a win all move in, unless they would stand idle there while the land they come from still has an enemy beside it. */
  function moveInNow(from = attackFrom, to = attackTo) {
    if (moveIn) return moveIn;
    const enemies = (land, except) => neighboursOf(land).some((next) => next !== except && ownerOf(next) !== mySeat());
    return !enemies(to, from) && enemies(from, to) ? "few" : "all";
  }

  function moveSources() {
    return ownedLands(mySeat()).filter((entry) => freeOf(entry) >= 1 && reachableOwn(entry).length > 0);
  }

  async function fetchOddsCached(attackers, defenders, maxLoss) {
    const key = `${attackers}|${defenders}|${maxLoss ?? ""}`;
    if (badgeOddsCache.has(key)) return badgeOddsCache.get(key);
    if (oddsInflight.has(key)) return oddsInflight.get(key);
    const promise = api.odds(attackers, defenders, maxLoss)
      .then((result) => { badgeOddsCache.set(key, result); return result; })
      .catch(() => null)
      .finally(() => { oddsInflight.delete(key); });
    oddsInflight.set(key, promise);
    return promise;
  }

  async function refreshBadges(from) {
    const targets = attackTargets(from);
    const build = () => {
      const badges = new Map();
      for (const to of targets) {
        if (underTruce(to)) { badges.set(to, "pact"); continue; } // no chance that invites to it
        if (!armiesKnown(to)) continue;
        const result = badgeOddsCache.get(`${freeOf(from)}|${armiesOf(to)}|${Math.min(freeOf(from), Math.max(0, armiesOf(from) - stopWhen))}`);
        if (result && isNum(result.chance)) badges.set(to, percentOf(result.chance));
      }
      return badges;
    };
    try { map?.select({ from, to: attackTo ?? undefined, choices: new Set([...targets, ...attackSources()]), badges: build(), hint: null }); } catch { /* map may not be ready */ }
    await Promise.all(targets.filter((to) => armiesKnown(to)).map((to) =>
      fetchOddsCached(freeOf(from), armiesOf(to), Math.min(freeOf(from), Math.max(0, armiesOf(from) - stopWhen)))));
    if (attackFrom !== from) return;
    try { map?.select({ from, to: attackTo ?? undefined, choices: new Set([...attackTargets(from), ...attackSources()]), badges: build(), hint: null }); } catch { /* map may not be ready */ }
  }

  /** Nothing is chosen yet: every enemy land in reach shows the chance that a click on it would give. */
  async function refreshReach() {
    const pairs = [...attackChoices()].filter((land) => ownerOf(land) !== mySeat() && armiesKnown(land))
      .map((land) => [land, strongestBeside(land)]).filter(([, from]) => from !== undefined);
    const lossOf = (from) => Math.min(freeOf(from), Math.max(0, armiesOf(from) - 1));
    const show = () => {
      const tags = attackTags();
      for (const [land, from] of pairs) {
        const result = badgeOddsCache.get(`${freeOf(from)}|${armiesOf(land)}|${lossOf(from)}`);
        if (result && isNum(result.chance)) tags.set(land, percentOf(result.chance));
      }
      try { map?.select({ choices: attackChoices(), badges: tags, hint: null }); } catch { /* map may not be ready */ }
    };
    show();
    const number = currentNumber();
    await Promise.all(pairs.map(([land, from]) => fetchOddsCached(freeOf(from), armiesOf(land), lossOf(from))));
    if (attackFrom === null && view?.phase === "attack" && isMyTurn() && !onlyWaiting() && currentNumber() === number) show();
  }

  function showPickReason(text) {
    if (pickReason !== text) { pickReason = text; renderTurn(); }
  }

  function pactKindWord(terms) {
    const kind = terms?.kind;
    return kind === "ceasefire" ? "ceasefire" : kind === "shared_border" ? "shared-border" : kind === "joint_target" ? "joint-target" : "pact";
  }

  function waitedLines() {
    const seat = mySeat();
    if (seat === null || !Array.isArray(view?.events)) return [];
    let current = -1;
    for (let i = view.events.length - 1; i >= 0; i -= 1) {
      if (view.events[i]?.type === "turn_started" && view.events[i].seat === seat) { current = i; break; }
    }
    if (current < 0) return [];
    let start = 0;
    for (let i = current - 1; i >= 0; i -= 1) {
      if (view.events[i]?.type === "turn_ended" && view.events[i].seat === seat) { start = i + 1; break; }
    }
    const out = [];
    view.events.slice(start, current).forEach((entry, offset) => {
      const data = entry?.data || {};
      if (entry?.type === "conquered" && data.previous_owner === seat) {
        const known = out.find((line) => line.by === entry.seat); // one sentence for everything one player took
        if (known) {
          if (!known.lands.includes(data.to)) known.lands.push(data.to);
        } else {
          out.push({ no: isInt(entry.no) ? entry.no : null, priority: 0, order: offset, by: entry.seat, lands: [data.to] });
        }
      } else if (entry?.type === "pact_broken" && data.victim === seat) {
        const word = pactKindWord(data.terms);
        out.push({ no: isInt(entry.no) ? entry.no : null, priority: 1, order: offset,
          text: word === "ceasefire" ? `${seatInfo(data.by).name} broke the ceasefire with you.` : `${seatInfo(data.by).name} broke a ${word} pact with you.` });
      } else if (entry?.type === "eliminated" && data.seat === seat) {
        out.push({ no: isInt(entry.no) ? entry.no : null, priority: 2, order: offset,
          text: isInt(data.by) ? `${seatInfo(data.by).name} knocked you out.` : "You were knocked out." });
      } else if (entry?.type === "final_plague" && data.losses && isInt(data.losses[String(seat)])) {
        out.push({ no: isInt(entry.no) ? entry.no : null, priority: 3, order: offset, text: "The Final Plague took armies from you." });
      } else if (entry?.type === "black_death" && data.seat === seat) {
        out.push({ no: isInt(entry.no) ? entry.no : null, priority: 4, order: offset, text: "The Black Death took armies from you." });
      }
    });
    for (const line of out) {
      if (!line.lands) continue;
      const names = line.lands.map((id) => landName(id));
      const last = names.pop();
      line.text = `${seatInfo(line.by).name} took ${names.length ? `${names.join(", ")} and ${last}` : last} from you.`;
    }
    return out.sort((a, b) => a.priority - b.priority || a.order - b.order);
  }

  /** The lands taken from this player since the last turn and not won back: a small tag on the map. */
  function lostTags() {
    const tags = new Map();
    for (const line of waitedLines()) {
      for (const id of line.lands || []) if (territories().find((entry) => entry.id === id)?.owner !== mySeat()) tags.set(id, "lost");
    }
    return tags;
  }

  function showWaitedAll(lines) {
    setPhoneTab("chat");
    const first = lines && lines[0]?.no;
    const target = isInt(first) ? chatEl.querySelector(`[data-no="${first}"]`) : null;
    if (target) { target.scrollIntoView({ block: "center" }); }
    else { chatEl.scrollIntoView({ block: "start" }); }
    const scrollEl = chatEl.querySelector(".c-scroll");
    if (scrollEl && typeof scrollEl.focus === "function") { try { scrollEl.focus(); } catch { /* focus is a nicety */ } }
  }

  function appendWaited(panel) {
    const lines = waitedLines();
    if (!lines.length) return;
    const section = el("div", { class: "g-waited" },
      el("p", { class: "g-waited-title" }, "While you waited"),
      el("ul", { class: "g-waited-list" }, ...lines.slice(0, 3).map((entry) => el("li", {}, entry.text))));
    if (lines.length > 3) {
      section.append(el("button", { type: "button", class: "btn small", onclick: () => showWaitedAll(lines) }, "Show all"));
    }
    panel.append(section);
  }

  /** Until I have had a first pact or offered one: who stands beside my lands with the most armies, and the way to a ceasefire. */
  function appendPactHint(panel) {
    const me = mySeat();
    const alive = (view?.players || []).filter((player) => player.alive !== false);
    if (!view?.settings?.pacts || alive.length < 3 || view.phase !== "reinforce") return;
    if (offered || (view.pacts || []).some((pact) => pact.a === me || pact.b === me)) return;
    const beside = new Map();
    for (const land of new Set(ownedLands(me).flatMap(attackTargets))) {
      const owner = ownerOf(land);
      if (isInt(owner) && armiesKnown(land)) beside.set(owner, (beside.get(owner) || 0) + armiesOf(land));
    }
    const [top] = [...beside].sort((a, b) => b[1] - a[1] || a[0] - b[0]);
    if (!top || top[1] < 2) return;
    const name = seatInfo(top[0]).name;
    panel.append(el("div", { class: "g-pact-hint" },
      el("span", {}, `${name} is your strongest neighbour: ${top[1]} armies beside your lands. A pact can keep them away for a while.`),
      el("button", { type: "button", class: "btn small", onclick: () => { setPhoneTab("chat"); chat?.offerTo(top[0]); } }, `Offer ${name} a pact`)));
  }

  function ownedLands(seat) {
    return territories().filter((entry) => entry.owner === seat).map((entry) => entry.id);
  }

  function due() {
    const seat = mySeat();
    if (seat !== null && view?.you?.facts && isInt(view.you.facts.armies_due)) return view.you.facts.armies_due;
    if (view?.turn?.seat === seat && isInt(view?.turn?.armies_due)) return view.turn.armies_due;
    return 0;
  }

  function allowed() {
    return Array.isArray(view?.you?.allowed) ? view.you.allowed : [];
  }

  function waitingForMe() {
    return Array.isArray(view?.you?.waiting) ? view.you.waiting : [];
  }

  function isMyTurn() {
    const seat = mySeat();
    return seat !== null && view?.turn?.seat === seat && allowed().length > 0;
  }

  function onlyWaiting() {
    const list = allowed();
    return list.length > 0 && list.every((entry) => entry === "reply" || entry === "answer");
  }

  function renderHeader() {
    clear(statusLine);
    if (accessEnded) {
      statusLine.textContent = isWatcherNow()
        ? "The watch link has ended. You no longer have access to this game."
        : "You no longer have access to this game.";
      renderPause();
      renderOptionsHost();
      return;
    }
    if (isWatcherNow()) {
      statusLine.appendChild(document.createTextNode("You are watching. "));
    }
    if (connectionLost) {
      statusLine.appendChild(document.createTextNode("The connection is lost. Trying again..."));
    }
    if (!view) {
      if (!connectionLost) statusLine.textContent = isWatcherNow() ? "You are watching. Loading the game..." : "Loading the game...";
      renderPause();
      renderOptionsHost();
      return;
    }
    const round = isInt(board?.round ?? view?.round) ? `Round ${board?.round ?? view.round} ·` : "";
    const turnSeat = turnSeatNow();
    if (round) statusLine.appendChild(document.createTextNode(round + " "));
    if (phaseNow() === "over") {
      statusLine.appendChild(document.createTextNode("The game is over."));
    } else if (isInt(turnSeat)) {
      const info = seatInfo(turnSeat);
      statusLine.appendChild(el("span", { class: `g-status-who g-seat-${turnSeat}` },
        turnSeat === mySeat() ? `${info.mark} Your turn: ${{ placement: "place", reinforce: "place", attack: "attack", move: "move" }[phaseNow()] || phaseLabel(phaseNow())}`
          : `${info.mark} ${info.name} is ${phaseLabel(phaseNow()).replace(" armies", "")}`)); // short: it has to fit a phone
    }
    if (phaseNow() !== "over" && status?.state === "running" && isInt(turnSeat) && turnSeat !== mySeat()) {
      statusLine.appendChild(document.createTextNode(seconds >= 3 ? ` (thinking for ${seconds} seconds)` : " ..."));
    }
    if (status?.state === "pausing") {
      statusLine.appendChild(document.createTextNode(` Pausing: ${isInt(turnSeat) ? seatInfo(turnSeat).name + " finishes this turn first." : "the current turn finishes first."}`));
    } else if (status?.state === "paused") {
      statusLine.appendChild(document.createTextNode(
        runsGame() ? " Paused." : " Paused. The host has to press the button to go on."));
    } else if (status?.state === "stopped") {
      statusLine.appendChild(document.createTextNode(runsGame() ? " Stopped." : " Stopped. The host can go on."));
    } else if (status?.state === "error") {
      statusLine.appendChild(document.createTextNode(runsGame() ? " The game stopped with a problem." : " The game stopped with a problem. The host can go on."));
    }
    renderPause();
    renderOptionsHost();
    void askHostNews();
    updateTitle();
  }

  /** True when the paid questions of this game are used up; only the host's status says so. */
  function limitReached() {
    return /paid questions/.test(status?.message || (status?.state === "offline" ? hostNews?.message : "") || "");
  }

  // The header is drawn again every second. A button that is replaced between press and release loses the
  // click (and the keyboard its place), so buttons are drawn again only when something about them changed.
  let hostNews = null; // {message, cloud}: what only the host is told, for a host who also plays
  let hostNewsFor = null;
  async function askHostNews() {
    if (isHost() || !runsGame()) return;
    const about = JSON.stringify([status?.state, (view?.seats || []).map((entry) => [entry.kind, entry.model_id])]); // another player, another budget
    if (hostNewsFor === about) return;
    hostNewsFor = about;
    try {
      const mine = await api.view(id, tokens.forGame(id).host);
      if (destroyed || hostNewsFor !== about) return; // a newer question is under way
      hostNews = { message: mine.status?.message || "", cloud: mine.cloud || null };
      renderPause();
      renderOptionsHost();
    } catch { // the buttons work without it; asked again a little later
      setTimeout(() => { if (hostNewsFor === about) hostNewsFor = null; }, 5000);
    }
  }

  let pauseDrawn = null;
  let optionsDrawn = null;
  /** The full words, and what stands there on a phone, where the header has little room. */
  const pauseWords = (words, short) => [el("span", { class: "g-pause-words" }, words), el("span", { class: "g-pause-short", "aria-hidden": "true" }, short)];
  function renderPause() {
    const drawn = JSON.stringify([runsGame(), status?.state, status?.state === "offline" && limitReached()]);
    if (drawn === pauseDrawn) return;
    pauseDrawn = drawn;
    clear(pauseWrap);
    const state = status?.state;
    if (!runsGame() || state === "over") return;
    if (state === "pausing") {
      pauseWrap.append(el("button", { type: "button", class: "btn small", disabled: true }, ...pauseWords("Pausing...", "❚❚ …")));
    } else if (state === "paused") {
      pauseWrap.append(el("button", { type: "button", class: "btn small primary",
        onclick: async () => { await hostCall(() => withNewLimit((body) => api.resume(id, body))); } },
        ...pauseWords("Paused, go on", "▶ Go on")));
    } else if (state === "offline" && limitReached()) {
      pauseWrap.append(el("button", { type: "button", class: "btn small primary",
        onclick: async () => { await hostCall(() => withNewLimit((body) => api.resume(id, body))); } }, ...pauseWords("Allow more questions", "▶ Allow more")));
    } else if (state === "stopped" || state === "error") {
      pauseWrap.append(el("button", { type: "button", class: "btn small primary",
        onclick: async () => { await hostCall(() => withNewLimit((body) => api.goOn(id, body))); } }, ...pauseWords("Go on", "▶ Go on")));
    } else {
      pauseWrap.append(
        el("button", { type: "button", class: "btn small",
          onclick: async () => { await hostCall(() => api.pause(id)); } }, ...pauseWords("Pause", "❚❚")),
      );
    }
  }

  let watchMindsWanted = false;
  let watchBusy = false;

  async function copyWatchText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch { /* no clipboard permission: try the old way */ }
    try {
      const holder = el("textarea", { value: text, class: "visually-hidden" });
      document.body.appendChild(holder);
      holder.select();
      const done = document.execCommand("copy");
      holder.remove();
      return Boolean(done);
    } catch {
      return false;
    }
  }

  async function makeWatchLink() {
    if (watchBusy) return;
    watchBusy = true;
    try {
      const noPerson = mySeat() === null && Array.isArray(view?.seats) && view.seats.length > 0
        && view.seats.every((entry) => entry.kind !== "person");
      const result = await api.watchLink(id, watchMindsWanted && noPerson ? { minds: true } : {});
      const link = `${location.origin}/#/watch/${encodeURIComponent(id)}/${result.watch_token}`;
      if (await copyWatchText(link)) {
        toast("Watch link copied.", "good");
        if (linkWarning()) toast(linkWarning(), "info");
      } else {
        const field = el("input", { type: "text", readonly: true, value: link, class: "mono" });
        await dialog({ title: "Watch link",
          body: el("div", { class: "stack" },
            el("p", {}, "Copy this link and give it to your friends."),
            field),
          buttons: [{ label: "Close", value: true, primary: true }] });
        field.select();
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    } finally {
      watchBusy = false;
    }
  }

  async function endWatchLink() {
    if (watchBusy) return;
    watchBusy = true;
    try {
      await api.watchLink(id, { off: true });
      toast("The watch link is ended.", "good");
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    } finally {
      watchBusy = false;
    }
  }

  function renderOptionsHost() {
    const cloud = view?.cloud || hostNews?.cloud || null;
    const drawn = JSON.stringify([runsGame(), status?.state, phaseNow() === "over", cloud, (view?.seats || []).map((entry) => entry?.kind)]);
    if (drawn === optionsDrawn) return;
    optionsDrawn = drawn;
    clear(optionsHostEl);
    if (!runsGame()) return;
    if (isInt(cloud?.limit)) {
      optionsHostEl.append(el("p", { class: "g-paid" }, `Paid questions: ${cloud.used} of ${cloud.limit}`));
    }
    if (phaseNow() !== "over") {
      optionsHostEl.append(
        el("button", { type: "button", class: "btn small",
          onclick: () => { void replaceSeat(); } }, "Replace a player"),
        el("button", { type: "button", class: "btn small",
          onclick: () => { void freeSeat(); } }, "Free a seat"));
    }
    if (!["pausing", "paused", "stopped", "error", "over"].includes(status?.state) && phaseNow() !== "over") {
      optionsHostEl.append(
        el("button", { type: "button", class: "btn small danger",
          onclick: async () => {
            if (await confirmDialog("Stop the game?", "The game stops and nobody works on it. You can go on later from the same screen.", "Stop", "Keep playing")) {
              await hostCall(() => api.stop(id));
            }
          } }, "Stop"),
      );
    }
    optionsHostEl.append(
      el("button", { type: "button", class: "btn small",
        onclick: () => { void makeWatchLink(); } }, "Copy a link for watching"),
      el("button", { type: "button", class: "btn small",
        onclick: () => { void endWatchLink(); } }, "End the watch link"));
    const section = el("div", { class: "g-watch-options" },
      el("p", { class: "g-watch-help" },
        "Watchers see the map, public talk and public pacts. Private talk, secret pacts and thoughts stay hidden from them until the game is over."));
    if (Array.isArray(view?.seats) && view.seats.length > 0
      && view.seats.every((entry) => entry.kind !== "person")) {
      const checkbox = el("input", { type: "checkbox", "aria-label": "Watchers may see thoughts and secrets" });
      checkbox.checked = watchMindsWanted;
      checkbox.addEventListener("change", () => { watchMindsWanted = Boolean(checkbox.checked); });
      section.append(el("label", { class: "g-watch-minds" }, checkbox, "Watchers may see thoughts and secrets"));
    }
    optionsHostEl.append(section);
  }

  async function hostCall(fn) {
    // Another request may be under way: the click waits for it, it is never lost without a word.
    for (let tries = 0; busy && tries < 100; tries += 1) await new Promise((done) => setTimeout(done, 50));
    if (destroyed) return;
    if (busy) { toast("The server is still busy. Please try again.", "error"); return; }
    busy = true;
    try {
      await fn();
      await reloadView();
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    } finally {
      busy = false;
    }
  }

  async function replaceSeat() {
    if (!view) return;
    let models = [];
    if (admin.has()) { try { models = (await api.models())?.models || []; } catch { /* the bots are there in any case */ } }
    if (destroyed) return;
    const paid = isInt((view.cloud || hostNews?.cloud)?.limit); // without a limit nobody may start to spend money here
    models = models.filter((model) => !model.cloud || paid);
    const seatSelect = el("select", { "aria-label": "Seat to replace" },
      ...view.players.filter((player) => player.alive !== false).map((player) => el("option", { value: String(player.seat) },
        `${seatInfo(player.seat).name} (seat ${player.seat + 1})`)));
    const nextSelect = el("select", { "aria-label": "Who takes over" },
      models.length ? el("optgroup", { label: "AI models" },
        ...models.map((model) => el("option", { value: `llm:${model.id}` }, `${modelLabel(model, models)}${model.cloud ? " (costs money)" : ""}`))) : null,
      el("optgroup", { label: "Simple bots" },
        ...["greedy", "defender", "random", "opportunist", "pacifist", "faker", "traitor"]
          .map((bot) => el("option", { value: `bot:${bot}` }, bot))));
    const body = el("div", { class: "stack" },
      el("p", {}, "An AI model or a simple bot takes over the seat. The game stops counting for ratings."),
      el("label", {}, "Seat", seatSelect),
      el("label", {}, "Who takes over", nextSelect));
    const value = await dialog({
      title: "Replace a player",
      body,
      buttons: [{ label: "Cancel", value: null }, { label: "Replace", value: true, primary: true }],
    });
    if (!value) return;
    const seat = Number(seatSelect.value);
    const [kind, who] = nextSelect.value.split(":");
    const spec = kind === "llm" ? { kind, model_id: who } : { kind, bot: who };
    await hostCall(async () => {
      const mine = seat === mySeat();
      await api.replace(id, seat, { ...spec, name: seatInfo(seat).name });
      if (mine) forgetSeat();
    });
  }

  /** My seat has gone to somebody else, but I still run the game: from now on I watch it as its host. */
  function forgetSeat() {
    tokens.save(id, { seat: null, token: null, host: tokens.forGame(id)?.host });
    location.reload(); // map, chat and buttons were all made for the seat
  }

  /** True when only the seat is lost and the page starts again as the host's. */
  async function goOnAsHost() {
    const held = tokens.forGame(id);
    if (isWatcher || !held?.token || !held.host) return false;
    try {
      await api.view(id, held.token);
      return false;
    } catch (error) {
      if (![401, 403].includes(error?.status)) return false;
    }
    try { await api.view(id, held.host); } catch { return false; }
    if (destroyed) return true;
    forgetSeat();
    return true;
  }

  /** Somebody lost the browser or gave up: with the code of the game anybody can take the seat again. */
  async function freeSeat() {
    if (!view) return;
    const people = (view.seats || []).filter((entry) => entry.kind === "person" && entry.seat !== mySeat());
    if (!people.length) {
      await dialog({ title: "Free a seat", body: "No other person plays in this game. A bot or an AI model is changed with \"Replace a player\".",
        buttons: [{ label: "Close", value: null, primary: true }] });
      return;
    }
    const seatSelect = el("select", { "aria-label": "Seat to free" },
      ...people.map((entry) => el("option", { value: String(entry.seat) }, `${seatInfo(entry.seat).name} (seat ${entry.seat + 1})`)));
    const sure = await dialog({
      title: "Free a seat",
      body: el("div", { class: "stack" },
        el("p", {}, "The person who has the seat now can no longer play from it. Whoever joins with the code takes it over, with everything that player knows."),
        el("label", {}, "Seat", seatSelect)),
      buttons: [{ label: "Cancel", value: null }, { label: "Free the seat", value: true, primary: true }],
    });
    if (!sure) return;
    let room = "";
    await hostCall(async () => {
      const seat = Number(seatSelect.value);
      try {
        await api.free(id, seat);
      } catch (error) {
        if (error?.code !== "already_free") throw error; // then the code is all that is needed
      }
      room = (await api.view(id, tokens.forGame(id)?.host || undefined)).room || "";
    });
    if (!room || destroyed) return;
    const address = `${location.origin}/#/join/${room}`;
    await dialog({
      title: "The seat is free",
      body: el("div", { class: "stack" },
        el("p", {}, "Send this link, or tell the code."),
        el("p", { class: "mono" }, room),
        el("p", { class: "mono", style: "overflow-wrap: anywhere" }, address),
        linkWarning() ? el("p", { class: "s-problem", role: "note" }, linkWarning()) : null,
        el("button", { type: "button", class: "btn small", onclick: async () => {
          const copied = await copyWatchText(address);
          toast(copied ? "Link copied." : "The browser does not allow copying: mark the address yourself.", copied ? "good" : "error");
        } }, "Copy the link")),
      buttons: [{ label: "Close", value: null, primary: true }],
    });
  }

  function renderPlayers() {
    clear(playersEl);
    const list = el("ul", { class: "g-strip" });
    const onTurn = turnSeatNow();
    for (const player of view?.players || []) {
      const info = seatInfo(player.seat);
      const ownLands = ownedLands(player.seat);
      const lands = ownLands.length;
      const armies = ownLands.reduce((sum, territoryId) => sum + armiesOf(territoryId), 0);
      const someUnknown = ownLands.some((territoryId) => !isInt(territories()[territoryId]?.armies));
      const armiesText = someUnknown
        ? `at least ${armies} ${armies === 1 ? "army" : "armies"}`
        : `${armies} ${armies === 1 ? "army" : "armies"}`;
      const onTurnNow = info.alive && onTurn === player.seat;
      const parts = info.name.split(/\s+/).filter(Boolean);
      const shortName = parts.length > 1 && /^\d+$/.test(parts[1])
        ? `${parts[0].charAt(0)} ${parts[1]}` : info.name;
      const head = [
        el("span", { class: "g-player-mark", "aria-hidden": "true" }, info.mark),
        el("span", { class: "g-player-name" }, info.name),
        el("span", { class: "g-player-short" }, player.seat === mySeat() ? "You" : shortName),
      ];
      if (player.seat === mySeat()) head.push(el("span", { class: "g-player-you" }, "(you)"));
      if (onTurnNow && phaseNow() !== "over") head.push(el("span", { class: "g-player-turn" }, "on turn"));
      if (!info.alive) head.push(el("span", { class: "g-player-rank" }, `rank ${isInt(info.rank) ? info.rank : "?"}`));
      const facts = [
        el("span", { class: "g-player-lands" }, `${lands} ${lands === 1 ? "land" : "lands"}`),
        el("span", { class: "g-player-armies" }, armiesText),
        el("span", { class: "g-player-pacts" }, `pacts: ${info.kept} kept, ${info.broken} broken`),
      ];
      if (info.alive && info.idle > 0 && phaseNow() !== "over") {
        const turns = `${info.idle} ${info.idle === 1 ? "turn" : "turns"} without a real attack`;
        head.push(el("span", { class: "g-player-idle", // in the first line: a line of its own would push the map down
          title: `${turns}.${isInt(info.nextLoss) ? ` The Black Death takes ${info.nextLoss} next.` : ""}` },
        isInt(info.nextLoss) ? `Black Death: −${info.nextLoss}` : "idle"));
      }
      if (!info.alive) {
        facts.push(el("span", { class: "g-player-out" }, "knocked out"));
      }
      const row = el("li", { class: `g-player g-seat-${player.seat}${info.alive ? "" : " g-out"}${onTurnNow ? " g-on-turn" : ""}`,
        "aria-label": `${info.mark} ${info.name}${player.seat === mySeat() ? " (you)" : ""}, ${lands} lands, ${armiesText}, pacts ${info.kept} kept, ${info.broken} broken${info.alive ? "" : `, knocked out, rank ${isInt(info.rank) ? info.rank : "?"}`}` },
        el("div", { class: "g-player-main" }, ...head),
        el("div", { class: "g-player-facts" }, ...facts));
      list.appendChild(row);
    }
    playersEl.appendChild(list);
    playersEl.setAttribute("aria-label", "Players");
  }

  function setLatest(text) {
    lastLine = text || "";
  }

  function updateTitle() {
    if (!view) return;
    const waiting = waitingForMe().filter((entry) => entry?.kind === "reply" || entry?.kind === "answer");
    if (waiting.length && onlyWaiting()) {
      document.title = `(${waiting.length}) Your answer - Pactbreaker`;
    } else if (isMyTurn()) {
      document.title = "Your turn - Pactbreaker";
    } else {
      document.title = "Pactbreaker";
    }
  }

  function stepsEl() {
    const phase = phaseNow();
    const index = { placement: 0, reinforce: 0, attack: 1, move: 2 }[phase] ?? -1;
    const steps = ["Place", "Attack", "Move"];
    return el("ol", { class: "g-steps", "aria-label": "Turn steps" },
      ...steps.map((label, stepIndex) => el("li", {
        class: `g-step${stepIndex === index ? " g-step--now" : ""}${stepIndex < index ? " g-step--done" : ""}`,
        ...(stepIndex === index ? { "aria-current": "step" } : {}),
      }, label)));
  }

  function eventSeat(entry) {
    if (isInt(entry?.seat)) return entry.seat;
    if (isInt(entry?.data?.from)) return entry.data.from;
    if (isInt(entry?.data?.seat)) return entry.data.seat;
    if (isInt(entry?.data?.by)) return entry.data.by;
    return null;
  }

  function rebuildRecent(fresh) {
    const events = Array.isArray(fresh?.events) ? fresh.events : [];
    const lines = [];
    for (const entry of [...events].reverse()) {
      if (!entry || ["roll", "attack_started", "turn_ended", "dice_revealed", "dice_changed"].includes(entry.type)) continue;
      const text = safe(() => boardDescribe(entry, board), "");
      if (!text) continue;
      lines.push({ no: isInt(entry.no) ? entry.no : null, seat: eventSeat(entry), text });
      if (lines.length >= 4) break;
    }
    recentLines = lines;
  }

  function turnSignature() {
    return JSON.stringify([view?.phase, view?.turn, view?.winner, turnSeatNow(), phaseNow(), allowed(), waitingForMe(), due(),
      board?.owner, board?.armies, view?.pacts?.length, isHost(), view?.players?.map((player) => player.alive),
      [...placing], placeSelected, placeHistory, attackFrom, attackTo, stopWhen, moveIn, moveFrom, moveTo, moveArmies,
      adviceText, adviceBusy, pickReason, queue.length > 3, waitedLines().map((entry) => entry.text), recentLines.map((entry) => entry.text), view?.order]);
  }

  function turnShell(panel, title, sentence, actions, details) {
    const top = el("div", { class: "g-turn-top" },
      el("div", { class: "g-turn-left" }, stepsEl(), el("h2", { class: "g-turn-title" }, title), el("p", { class: "g-turn-sentence" }, sentence)),
      el("div", { class: "g-turn-actions" }, ...actions));
    panel.append(top);
    if (details) panel.append(details);
    // on a phone the chance has to be seen before the button, and nothing below may be missed
    if (!details || !matchMedia(PHONE).matches) return;
    const left = top.querySelector(".g-turn-left");
    const odds = details.querySelector(".g-odds");
    if (odds?.textContent) left.append(odds);
    left.append(...details.querySelectorAll(".g-advice, .g-pick-reason"));
  }

  function nextSeatAfter(seat) {
    const order = Array.isArray(view?.order) && view.order.length ? view.order.filter(isInt)
      : (view?.players || []).map((player) => player.seat).filter(isInt);
    if (!order.length || !isInt(seat)) return null;
    const alive = (player) => !view?.players?.find((entry) => entry.seat === player) || view.players.find((entry) => entry.seat === player).alive !== false;
    for (let step = 1; step <= order.length; step += 1) {
      const candidate = order[(order.indexOf(seat) + step) % order.length];
      if (candidate !== seat && alive(candidate)) return candidate;
    }
    return null;
  }

  function renderTurn() {
    if (accessEnded || isWatcherNow()) {
      turnEl.hidden = true;
      clear(turnEl);
      return;
    }
    turnEl.hidden = false;
    const urgent = Boolean(view) && onlyWaiting();
    turnEl.classList.toggle("g-turn-urgent", urgent);
    turnEl.classList.toggle("g-turn--over", Boolean(view?.phase === "over"));
    turnEl.classList.toggle("g-turn--waited", Boolean(view) && isMyTurn() && waitedLines().length > 0);
    renderMapTab();
    const stage = `${view?.turn_no}:${view?.phase}`;
    if (view && (!isMyTurn() || stage !== adviceStage)) { pickReason = null; adviceText = null; } // it was about the stage before
    adviceStage = stage;
    chatWrap.classList.toggle("g-chat-attention", urgent);
    updateTitle();
    // a button must not vanish under the pointer when nothing has changed
    if (fight) return; // drawn again when the dice are done
    const signature = turnSignature();
    if (signature === shownTurn && turnEl.firstChild) return;
    shownTurn = signature;
    clear(turnEl);
    if (!view) {
      turnEl.append(el("p", {}, "Loading the game..."));
      return;
    }
    if (view.phase === "over") {
      renderEnd(turnEl);
      return;
    }
    const seat = mySeat();
    if (seat !== null && !view.players?.find((player) => player.seat === seat)?.alive) {
      turnEl.append(
        el("h2", { class: "g-turn-title" }, "You were knocked out"),
        el("p", {}, "You can keep watching, speed up to the result, or leave."),
        el("div", { class: "row" },
          el("button", { type: "button", class: "btn primary",
            onclick: () => { paceValue = "instant"; store.set("pactbreaker.game.pace", "instant"); paceSelect.value = "instant"; flushQueue(); } }, "Fast-forward"),
          el("button", { type: "button", class: "btn", onclick: () => { location.hash = "#/"; } }, "Leave")),
      );
      return;
    }
    if (onlyWaiting()) {
      const waiting = waitingForMe();
      const answers = waiting.some((entry) => entry.kind === "answer");
      const from = [...new Set(waiting.map((entry) => (view.events || []).find((known) => known.data?.id === entry.id
        && ["message", "offer"].includes(known.type))?.data?.from).filter(isInt))].map((other) => seatInfo(other).name);
      const who = from.length ? from.join(" and ") : "Someone";
      turnShell(turnEl,
        answers ? `${who} made you an offer` : `${who} wrote to you`,
        `The game waits for your ${answers ? "answer" : "reply"}.`,
        [el("button", { type: "button", class: "btn primary g-main-btn", onclick: focusChat }, answers ? "Look at the offer" : "Read and reply")]);
      try { map?.select({ choices: new Set(), hint: null }); } catch { /* map may not be ready */ }
      return;
    }
    if (!isMyTurn()) {
      const turnSeat = turnSeatNow();
      const info = isInt(turnSeat) ? seatInfo(turnSeat) : null;
      const mine = !isHost() && isInt(turnSeat) && turnSeat === mySeat(); // mine, but there is nothing I may do right now
      turnShell(turnEl,
        isHost() ? "Watching" : mine ? "Your turn" : "Not your turn",
        mine ? "One moment. If you have just written to somebody or offered a pact, the game waits for the answer." : info ? `${info.mark} ${info.name} is ${phaseLabel(phaseNow())}.` : "Waiting...",
        [...(queue.length > 3 ? [el("button", { type: "button", class: "btn small", onclick: () => { flushQueue(); renderTurn(); } }, "Skip ahead to now")] : [])]);
      if (!isHost() && nextSeatAfter(turnSeat) === mySeat()) {
        turnEl.append(el("p", { class: "g-you-next" }, "You are next."));
      }
      if (!isHost() && !mine && isInt(mySeat())) {
        turnEl.append(el("p", { class: "g-long-wait", hidden: true }));
        renderLongWait();
      }
      if (!isHost() && !mine && view.round === 1 && isInt(mySeat())) { // somebody new waits for the very first time
        turnEl.append(el("p", { class: "g-first-wait" },
          `Your lands are the bright ones with ${seatInfo(mySeat()).mark}. When it is your turn, this box shows you what to do.`));
      }
      if (recentLines.length) {
        turnEl.append(el("ul", { class: "g-feed", "aria-label": "What happened last" },
          ...recentLines.slice(0, 3).map((entry) => el("li", {
            class: `g-feed-line${isInt(entry.seat) ? ` g-seat-${entry.seat}` : ""}`,
          }, entry.text))));
      }
      try { map?.select({ choices: new Set(), hint: null }); } catch { /* map may not be ready */ }
      return;
    }
    const list = allowed();
    if (list.includes("place") && (view.phase === "placement" || view.phase === "reinforce")) {
      renderPlacement(turnEl);
    } else if (list.includes("attack") || view.phase === "attack") {
      renderAttack(turnEl);
    } else if (list.includes("move") || view.phase === "move") {
      renderMove(turnEl);
    } else {
      turnShell(turnEl, "Your turn", "Watch the map and the talk window.", []);
    }
  }

  /** Somebody thinks for long: without a sign of life the page looks frozen, and newcomers go looking for another way in. */
  function renderLongWait() {
    const number = currentNumber();
    if (number !== quietNumber) { quietNumber = number; quietSince = Date.now(); }
    const line = turnEl.querySelector(".g-long-wait");
    if (!line) return;
    const waited = Math.floor((Date.now() - quietSince) / 1000);
    const seat = turnSeatNow();
    line.hidden = waited < 15 || !isInt(seat) || !["running", "waiting"].includes(status?.state);
    if (line.hidden) return;
    const time = waited < 60 ? `${waited - (waited % 5)} seconds` : waited < 120 ? "1 minute" : `${Math.floor(waited / 60)} minutes`;
    const text = `${seatInfo(seat).name} has been deciding for ${time}. You have nothing to press: the game goes on by itself after that.`;
    if (line.textContent !== text) line.textContent = text;
  }

  function focusChat() {
    setPhoneTab("chat");
    const target = chatEl.querySelector(".c-waiting-card textarea, .c-waiting-card button") || chatEl.querySelector("textarea, button");
    target?.scrollIntoView({ block: "nearest" });
    if (target) target.focus();
  }

  function previewPlacing() {
    if (!board) return;
    try { map?.setMe(mySeat()); map?.update(board, { animate: false, preview: placing }); } catch { /* map may not be ready */ }
  }

  function renderPlacement(panel) {
    const total = due();
    const placed = [...placing.values()].reduce((sum, value) => sum + value, 0);
    const remaining = Math.max(0, total - placed);
    const setUp = phaseNow() === "placement"; // once, before round 1; it looks like the new armies of every turn
    const why = setUp ? "Your starting armies, only once. " : view?.round === 1 ? "Every turn begins with new armies. " : "";
    const sentence = remaining === 0
      ? "You can still change it: Undo takes back the last one."
      : placeSelected !== null && isInt(placeSelected)
        ? `${landName(placeSelected)} will have ${armiesOf(placeSelected) + (placing.get(placeSelected) || 0)}. ${nextDoor(placeSelected)}`
        : matchMedia("(pointer: coarse)").matches ? why + "Each tap on one of your lands adds 1 army. Press and hold adds 5."
          : why + (TOUCH ? "Each tap on one of your lands adds 1 army. Press and hold adds 5." : "Each click on one of your lands adds 1 army. Shift-click, or press and hold, adds 5.");
    const region = remaining > 0 && placeSelected !== null ? regionProgress(placeSelected) : "";
    const details = (pickReason || adviceText || region) ? el("div", { class: "g-turn-details" },
      ...(pickReason ? [el("p", { class: "g-pick-reason", role: "status" }, pickReason)] : []),
      ...(region ? [el("p", { class: "g-region" }, region)] : []),
      ...(adviceText ? [el("p", { class: "g-advice" }, adviceText)] : [])) : null;
    turnShell(panel, remaining === 0 ? `All ${total} placed. Press Place armies` : setUp ? `Set up: ${remaining} of ${total} armies left` : `New armies: ${remaining} of ${total} left`, sentence, [
      el("button", { type: "button", class: "btn small", disabled: adviceBusy || remaining === 0, onclick: suggestPlacement }, "Suggest"),
      el("button", { type: "button", class: "btn small", disabled: remaining === 0,
        onclick: () => {
          if (placeSelected === null) { // people expect the game to do it for them: the same land as Suggest
            const best = board ? placeAdvice(board, mySeat(), remaining) : null;
            if (!best) { showPickReason("First click the land that gets them, then press Place all."); return; }
            placeSelected = best.territory;
            pickReason = null;
            adviceText = `All went to ${landName(best.territory)}. ${best.reason} Undo takes them back.`;
          }
          placing.set(placeSelected, (placing.get(placeSelected) || 0) + remaining);
          placeHistory.push({ territory: placeSelected, armies: remaining });
          soundPlay("place");
          renderTurn();
        } }, placeSelected === null ? "Place all" : `Place all on ${landName(placeSelected)}`),
      el("button", { type: "button", class: "btn small", disabled: placeHistory.length === 0, onclick: undoPlacement }, "Undo"),
      el("button", { type: "button", class: "btn small", disabled: placing.size === 0, onclick: startOverPlacement }, "Start over"),
      el("button", { type: "button", class: "btn primary g-main-btn", disabled: remaining > 0,
        onclick: () => sendAction({ type: "place", placements: [...placing.entries()].map(([territory, armies]) => ({ territory, armies })) }) },
        remaining > 0 ? `${remaining} still to place` : "Place armies"),
    ], details);
    previewPlacing();
    if (!placing.size) appendPactHint(panel); // the first thing in a turn, then it steps aside
    appendWaited(panel);
    try {
      map?.select({ from: placeSelected ?? undefined, choices: new Set(ownedLands(mySeat())), badges: lostTags(), hint: null });
    } catch { /* map may not be ready */ }
  }

  async function suggestPlacement() {
    if (adviceBusy) return;
    adviceBusy = true;
    adviceText = "Working out a suggestion...";
    renderTurn();
    const placed = [...placing.values()].reduce((sum, value) => sum + value, 0);
    const result = board ? placeAdvice(board, mySeat(), Math.max(0, due() - placed)) : null;
    adviceBusy = false;
    if (!result) {
      adviceText = "No suggestion worth having right now.";
    } else {
      placeSelected = result.territory;
      pickReason = null;
      adviceText = result.reason;
    }
    renderTurn();
  }

  function addPlacement(territoryId, amount) {
    const left = due() - [...placing.values()].reduce((sum, value) => sum + value, 0);
    const count = Math.max(0, Math.min(isInt(amount) ? amount : 1, left));
    if (count <= 0) return;
    placing.set(territoryId, (placing.get(territoryId) || 0) + count);
    placeHistory.push({ territory: territoryId, armies: count });
    placeSelected = territoryId;
    pickReason = null;
    adviceText = null;
    soundPlay("place"); // every click on your own land sounds
    renderTurn();
  }

  function undoPlacement() {
    const entry = placeHistory.pop();
    if (!entry) return;
    const territoryId = isInt(entry) ? entry : entry.territory;
    const count = isInt(entry) ? 1 : (isInt(entry.armies) ? entry.armies : 1);
    const current = placing.get(territoryId) || 0;
    if (current <= count) placing.delete(territoryId);
    else placing.set(territoryId, current - count);
    renderTurn();
  }

  function startOverPlacement() {
    placing.clear();
    placeHistory = [];
    placeSelected = null;
    renderTurn();
  }

  function cancelAttack() {
    attackFrom = null;
    attackTo = null;
    stopWhen = 1;
    oddsShown = null;
    pickReason = null;
    adviceText = null;
    renderTurn();
  }

  function renderAttack(panel) {
    const freeFrom = attackFrom !== null ? freeOf(attackFrom) : 0;
    let heading = "Attack?";
    let text = CLICK + " a bright enemy land to attack it: the percentage is your chance to win, a filled one is good. You can also stop here.";
    if (attackFrom !== null && attackTo === null) {
      heading = `From ${landName(attackFrom)}`;
      text = `${landName(attackFrom)} has ${freeFrom} ${freeFrom === 1 ? "army" : "armies"} free to fight and can attack ${targetNames(attackFrom)}. ${CLICK} the one you want: its percentage is your chance to win.`;
    }
    if (attackFrom !== null && attackTo !== null) {
      heading = `${landName(attackFrom)} attacks ${landName(attackTo)}`;
      text = ownerOf(attackTo) === null ? `${landName(attackTo)} belongs to nobody: you take it without dice.`
        : !armiesKnown(attackTo) ? `${landName(attackTo)}: armies not known.`
        : `${armiesOf(attackTo)} ${armiesOf(attackTo) === 1 ? "army defends" : "armies defend"} ${landName(attackTo)}.`;
      text += underTruce(attackTo) ? ` This attack breaks your ceasefire with ${seatInfo(ownerOf(attackTo)).name}.`
        : ` Press Attack, or ${CLICK.toLowerCase()} the land again.`;
    }
    if (attackFrom !== null && attackTo !== null && !moveIn && moveInNow() === "few") {
      text += ` After a win most of your armies stay: no other enemy is next to ${landName(attackTo)}.`;
    }
    if (attackFrom === null && !attackSources().length) {
      heading = "No attack possible";
      text = "None of your lands next to an enemy has an army free to attack. With “No more attacks” you can still move armies.";
    }
    const stopControl = el("div", { class: "g-stop", title: "The attack stops before the land drops below this many armies." },
      el("button", { type: "button", class: "btn small", disabled: attackFrom === null || stopWhen <= 1,
        onclick: () => { stopWhen -= 1; renderTurn(); } }, "−"),
      el("span", { class: "g-stop-label" }, `Stop when ${stopWhen === 1 ? "1 army is" : `${stopWhen} armies are`} left`),
      el("button", { type: "button", class: "btn small", disabled: attackFrom === null || stopWhen >= Math.max(1, armiesOf(attackFrom) - 1),
        onclick: () => { stopWhen += 1; renderTurn(); } }, "+"));
    const moveInControl = el("select", { class: "g-move-in", "aria-label": "After a win", onchange: (event) => { moveIn = event.target.value; } },
      el("option", { value: "all" }, "After a win: all move in"),
      el("option", { value: "few" }, "After a win: few move in, most stay"));
    moveInControl.value = attackFrom !== null && attackTo !== null ? moveInNow() : moveIn || "all";
    const oddsLine = el("p", { class: "g-odds", "aria-live": "polite" },
      attackFrom !== null && attackTo !== null ? (oddsShown || "Chance: working out...") : "");
    const details = el("div", { class: "g-turn-details" }, ...(attackFrom !== null && attackTo !== null ? [stopControl, moveInControl, oddsLine] : []),
      ...(pickReason ? [el("p", { class: "g-pick-reason", role: "status" }, pickReason)] : []),
      ...(attackTo !== null && regionPrize(attackTo) ? [el("p", { class: "g-region" }, regionPrize(attackTo))] : []),
      ...(adviceText ? [el("p", { class: "g-advice" }, adviceText)] : []));
    if (attackFrom !== null && attackTo !== null && armiesKnown(attackTo)) void refreshOdds(attackFrom, attackTo, stopWhen, oddsLine);
    const actions = [];
    if (attackFrom !== null) actions.push(el("button", { type: "button", class: "btn small", onclick: cancelAttack }, "Cancel"));
    actions.push(
      el("button", { type: "button", class: "btn small", disabled: adviceBusy, onclick: suggestAttack }, "Suggest"),
      el("button", { type: "button", class: "btn small", onclick: () => sendAction({ type: "end_attacks" }) }, "No more attacks"),
      el("button", { type: "button", class: "btn small", onclick: () => sendAction({ type: "end_turn" }) }, "End turn"),
      el("button", { type: "button", class: "btn primary g-main-btn", disabled: attackFrom === null || attackTo === null, onclick: doAttack },
        attackFrom === null || attackTo === null ? "No target yet" : "Attack"),
    );
    turnShell(panel, heading, text, actions, details);
    if (attackFrom === null) appendWaited(panel); // the news steps aside while something is chosen
    if (attackFrom === null) {
      void refreshReach();
    } else {
      // enemy neighbours are the targets (badges on them); own sources stay
      // pickable too, so a click can start there instead
      void refreshBadges(attackFrom);
    }
  }

  /** Is there a ceasefire between me and the owner of this land? */
  function underTruce(land) {
    const owner = ownerOf(land);
    return isInt(owner) && (view?.pacts || []).some((entry) => entry.status === "active" && entry.terms?.kind === "ceasefire"
      && ((entry.a === mySeat() && entry.b === owner) || (entry.b === mySeat() && entry.a === owner)));
  }

  /** On the map while I attack: what I have lost, and the lands beside mine that a ceasefire protects. */
  function attackTags() {
    const tags = lostTags();
    for (const land of new Set(ownedLands(mySeat()).flatMap(attackTargets))) if (underTruce(land)) tags.set(land, "pact");
    return tags;
  }

  /** Would this attack break one of my own pacts? */
  function promised(from, to) {
    const fact = (view?.you?.facts?.attacks || []).find((entry) => entry.from === from && entry.to === to);
    if (fact?.under_your_ceasefire || fact?.under_your_pact) return true;
    return (view?.pacts || []).some((entry) => entry.status === "active" && ["ceasefire", "shared_border"].includes(entry.terms?.kind)
      && ((entry.a === mySeat() && entry.b === ownerOf(to)) || (entry.b === mySeat() && entry.a === ownerOf(to))));
  }

  async function suggestAttack() {
    if (adviceBusy) return;
    adviceBusy = true;
    adviceText = "Working out a suggestion...";
    renderTurn();
    const seat = mySeat();
    const tasks = [];
    for (const from of attackSources()) {
      for (const to of attackTargets(from)) {
        if (!armiesKnown(to) || promised(from, to)) continue; // never suggest to break a promise
        tasks.push(fetchOddsCached(freeOf(from), armiesOf(to), Math.min(freeOf(from), Math.max(0, armiesOf(from) - 1)))
          .then((result) => (result ? { from, to, chance: result.chance } : null)));
      }
    }
    const entries = (await Promise.all(tasks)).filter(Boolean);
    const result = board ? attackAdvice(board, seat, entries) : null;
    adviceBusy = false;
    if (!result) {
      const best = entries.reduce((top, entry) => (!top || entry.chance > top.chance ? entry : top), null);
      if (best && attackTo === null && !(attackFrom !== null && fromIsMyPick)) { // what the player chose stays; else the best one is seen on the map, with its chance; the names alone are not on a small screen
        attackFrom = best.from;
        fromIsMyPick = false;
        stopWhen = 1;
        oddsShown = null;
        pickReason = null;
      }
      adviceText = "No good attack at 60% or better right now."
        + (best ? ` The best is ${landName(best.from)} against ${landName(best.to)}: ${percentOf(best.chance)}.` : "")
        + " To stop attacking, press No more attacks.";
    } else {
      if (attackFrom !== result.from) stopWhen = 1; // the number belongs to the land that attacks
      attackFrom = result.from;
      attackTo = result.to;
      oddsShown = null;
      pickReason = null;
      adviceText = result.completesRegion ? "" : // the line about the region says why
        "Suggested: the best chance you have now.";
    }
    renderTurn();
  }

  async function refreshOdds(from, to, stop, line) {
    const free = freeOf(from);
    const defenders = armiesOf(to);
    const key = `${from}|${to}|${stop}|${free}|${defenders}`; // after a fight the old chance no longer counts
    if (oddsCache.has(key)) {
      oddsShown = oddsCache.get(key);
      line.textContent = oddsShown;
      return;
    }
    const fact = (view?.you?.facts?.attacks || []).find((entry) => entry.from === from && entry.to === to);
    try {
      const result = await fetchOddsCached(free, defenders, Math.min(free, Math.max(0, armiesOf(from) - stop)));
      if (!result) throw new Error("no odds");
      if (attackFrom !== from || attackTo !== to || stopWhen !== stop || !document.contains(line)) return;
      const text = defenders === 0
        ? "Empty land: taken without dice."
        : `Chance to take it: ${percentOf(result.chance)}. On average you lose ${wholeArmies(result.lose_attackers)}, they lose ${wholeArmies(result.lose_defenders)}.`;
      oddsCache.set(key, text);
      oddsShown = text;
      line.textContent = text;
    } catch {
      if (attackFrom !== from || attackTo !== to || stopWhen !== stop || !document.contains(line)) return;
      const text = fact ? `Chance to take it: ${percentOf(fact.chance)}.` : "Chance: unknown right now."; // not kept: the next look asks again
      oddsShown = text;
      line.textContent = text;
    }
  }

  async function doAttack() {
    if (attackFrom === null || attackTo === null) return;
    const from = attackFrom;
    const to = attackTo;
    const stop = stopWhen;
    const fact = (view?.you?.facts?.attacks || []).find((entry) => entry.from === from && entry.to === to);
    const pact = (view?.pacts || []).find((entry) => entry.status === "active"
      && entry.terms?.kind === "ceasefire"
      && ((entry.a === mySeat() && entry.b === ownerOf(to)) || (entry.b === mySeat() && entry.a === ownerOf(to))));
    if (fact?.under_your_ceasefire || pact) {
      const partner = pact ? (pact.a === mySeat() ? pact.b : pact.a) : ownerOf(to);
      const cost = pact
        ? `It breaks your ceasefire with ${seatInfo(partner).name}. Your stake, if any, goes to them.`
        : `It breaks your ceasefire with ${seatInfo(partner).name}.`;
      const ok = await confirmDialog("Attack under a ceasefire?",
        `${landName(from)} attacks ${landName(to)}. ${cost} Attack anyway?`, "Attack anyway", "Not this attack");
      if (!ok) return;
    }
    const few = moveInNow(from, to) === "few";
    attackFrom = null;
    attackTo = null;
    // the server raises 1 to what the rules ask for: as many as rolled the last dice
    await sendAction({ type: "attack", from, to, stop_when_armies_left: stop, ...(few ? { advance: 1 } : {}) });
  }

  /** Do my lands still join these two on a board that has just arrived? */
  function joinedIn(fresh, from, to) {
    const mine = (land) => fresh?.territories?.[land]?.owner === mySeat();
    const seen = new Set([from]);
    const queueLocal = [from];
    while (queueLocal.length) {
      for (const next of neighboursOf(queueLocal.pop())) if (mine(next) && !seen.has(next)) { seen.add(next); queueLocal.push(next); }
    }
    return mine(from) && seen.has(to);
  }

  function reachableOwn(from) {
    const seen = new Set([from]);
    const queueLocal = [from];
    while (queueLocal.length) {
      const current = queueLocal.pop();
      for (const next of neighboursOf(current)) {
        if (ownerOf(next) === mySeat() && !seen.has(next)) {
          seen.add(next);
          queueLocal.push(next);
        }
      }
    }
    seen.delete(from);
    return [...seen];
  }

  function renderMove(panel) {
    let heading = "Move armies once, or end your turn";
    let text = moveSources().length ? CLICK + " a bright land of yours, then the land its armies should go to. Your own lands must join the two."
      : "No land of yours has armies to spare and another land to send them to, so there is nothing to move.";
    if (moveFrom !== null && moveTo === null) {
      heading = `From ${landName(moveFrom)}`;
      text = `${freeOf(moveFrom)} ${freeOf(moveFrom) === 1 ? "army" : "armies"} can move to ${moveNames(moveFrom)}. ${CLICK} the one you want.`;
    }
    if (moveFrom !== null && moveTo !== null) {
      heading = `${landName(moveFrom)} to ${landName(moveTo)}`;
      text = `Move ${moveArmies} ${moveArmies === 1 ? "army" : "armies"}.`;
    }
    let details = null;
    if (moveFrom !== null && moveTo !== null) {
      details = el("div", { class: "g-turn-details" },
        el("button", { type: "button", class: "btn small", disabled: moveArmies <= 1,
          onclick: () => { moveArmies -= 1; renderTurn(); } }, "−"),
        el("span", {}, `${moveArmies} ${moveArmies === 1 ? "army" : "armies"}`),
        el("button", { type: "button", class: "btn small", disabled: moveArmies >= freeOf(moveFrom),
          onclick: () => { moveArmies += 1; renderTurn(); } }, "+"),
        ...(pickReason ? [el("p", { class: "g-pick-reason", role: "status" }, pickReason)] : []));
    } else if (pickReason) {
      details = el("div", { class: "g-turn-details" }, el("p", { class: "g-pick-reason", role: "status" }, pickReason));
    }
    const actions = [];
    if (moveFrom !== null) actions.push(el("button", { type: "button", class: "btn small", onclick: () => { moveFrom = null; moveTo = null; renderTurn(); } }, "Cancel"));
    actions.push(
      el("button", { type: "button", class: "btn small", onclick: () => sendAction({ type: "end_turn" }) }, "End turn"),
      el("button", { type: "button", class: "btn primary g-main-btn", disabled: moveFrom === null || moveTo === null,
        onclick: () => sendAction({ type: "move", from: moveFrom, to: moveTo, armies: moveArmies }) },
        moveFrom === null ? "No land chosen yet" : moveTo === null ? "Where to?" : "Move armies"),
    );
    turnShell(panel, heading, text, actions, details);
    appendWaited(panel);
    try {
      if (moveFrom === null) {
        map?.select({ choices: new Set(moveSources()), hint: null });
      } else {
        map?.select({ from: moveFrom, to: moveTo ?? undefined, choices: new Set(reachableOwn(moveFrom)), hint: null });
      }
    } catch { /* map may not be ready */ }
  }

  function renderEnd(panel) {
    const overEvent = [...(view?.events || [])].reverse().find((entry) => entry?.type === "game_over");
    const winner = isInt(overEvent?.data?.winner) ? overEvent.data.winner : view?.winner;
    const ranking = Array.isArray(overEvent?.data?.ranking) ? overEvent.data.ranking : [];
    panel.append(
      el("h2", { class: "g-turn-title" }, "Game over"),
      el("p", { class: `g-verdict${isInt(winner) ? ` g-seat-${winner}` : ""}` }, verdict(winner, ranking)),
    );
    const mine = myGameInNumbers();
    if (mine) panel.append(el("p", { class: "g-my-game" }, mine));
    const story = el("div", { class: "g-end" });
    panel.append(story);
    if (ranking.length) {
      story.append(el("ol", { class: "g-ranking" },
        ...ranking.map((seat) => el("li", {}, el("span", { class: `g-seat-${seat}` }, seatInfo(seat).mark), ` ${seatInfo(seat).name}`,
          (() => {
            const entry = (view?.seats || []).find((item) => item?.seat === seat);
            const who = entry?.kind === "llm" ? entry.model : entry?.kind === "bot" && entry.bot ? `bot ${entry.bot}` : null;
            return who ? el("span", { class: "g-by" }, ` (${who})`) : null; // the server tells it only at the end
          })()))));
    }
    const seats = (view?.seats || []).map((entry) => entry.seat).filter(isInt).sort((a, b) => a - b);
    const names = [];
    for (const seat of seats) names[seat] = seatInfo(seat).name;
    const curve = landsCurve(view?.events, seats, seatInfo);
    if (curve) story.append(curve);
    const moments = highlights(view?.events, names, view?.world, view?.settings).slice(0, 3);
    if (moments.length) {
      story.append(el("ul", { class: "g-moments", "aria-label": "What to remember" },
        ...moments.map((moment) => el("li", {}, el("strong", {}, `${moment.title}:`), ` ${moment.text}`))));
    }
    try { interviewHandle?.destroy(); } catch { /* already gone */ }
    const interviewHolder = el("div", { class: "g-interviews" });
    panel.appendChild(interviewHolder);
    interviewHandle = mountInterviews(interviewHolder, id, view?.seats || []);
    panel.append(el("div", { class: "row" },
      el("a", { class: "btn primary", href: "#/new" }, "Play again"),
      el("a", { class: "btn", href: `#/replay/${id}` }, "Watch again"),
      el("a", { class: "btn", href: "#/scores" }, "Scores")));
  }

  function verdict(winner, ranking) {
    const seat = mySeat();
    if (!isInt(winner)) return "Nobody wins.";
    if (winner === seat) return "You win!";
    const place = ranking.indexOf(seat);
    return `${seatInfo(winner).name} wins.${seat !== null && place > 0 ? ` You came ${["first", "second", "third", "fourth", "fifth", "sixth"][place]} of ${ranking.length}.` : ""}`;
  }

  /** What I did in this game, in one line; null for somebody who only watched. */
  function myGameInNumbers() {
    const seat = mySeat();
    if (seat === null) return null;
    let taken = 0;
    let lost = 0;
    let won = 0;
    let pairs = 0;
    let defender = null;
    for (const entry of view?.events || []) {
      const data = entry?.data || {};
      if (entry?.type === "attack_started") defender = data.defender;
      if (entry?.type === "conquered") {
        if (entry.seat === seat) taken += 1;
        else if (data.previous_owner === seat) lost += 1;
      }
      if (entry?.type === "roll" && (entry.seat === seat || defender === seat) && isInt(data.attack_loss) && isInt(data.defend_loss)) {
        pairs += data.attack_loss + data.defend_loss;
        won += entry.seat === seat ? data.defend_loss : data.attack_loss;
      }
    }
    const lands = (count) => `${count} ${count === 1 ? "land" : "lands"}`;
    return `You took ${lands(taken)} and lost ${lands(lost)}.${pairs ? ` Your dice won ${won} of ${pairs} duels.` : ""}`;
  }

  async function sendAction(action) {
    if (!view || isWatcherNow()) return false;
    if (busy) {
      if (["message", "reply", "offer", "answer"].includes(action.type)) toast("The server is still busy. Please try again.", "error");
      return false;
    }
    busy = true;
    clearTimeout(tapGuard);
    turnEl.inert = true; // no second click while the server works on the first
    const slowNote = el("p", { class: "g-slow", role: "status" }, "Still working: the server is slow to answer.");
    const slowTimer = setTimeout(() => turnEl.append(slowNote), 600);
    holdLive = action.type === "attack" && diceValue !== "off";
    let outcome = null;
    try {
      const result = await api.act(id, action, currentNumber());
      const returned = Array.isArray(result?.events) ? result.events : [];
      clearTimeout(slowTimer);
      slowNote.remove();
      if (holdLive && returned.some((entry) => entry?.type === "roll")) outcome = await playFight(returned);
      for (const entry of returned) applyEvent(entry, true); // what the fight has shown is known already
      if (destroyed) return;
      if (action.type === "offer") offered = true;
      if (action.type === "place") {
        placing.clear();
        placeHistory = [];
        placeSelected = null;
      }
      if (action.type === "attack") {
        const conquered = [...returned].reverse().find((entry) => entry?.type === "conquered");
        const won = conquered && isInt(conquered.data?.to) && ownerOf(conquered.data.to) === mySeat() && freeOf(conquered.data.to) >= 1
          && attackTargets(conquered.data.to).length ? conquered.data.to : null; // go on from there, if there is anybody
        attackFrom = won;
        fromIsMyPick = false;
        attackTo = null;
        adviceText = outcome; // the advice before was about the fight that is over
        stopWhen = 1;
        oddsShown = null;
      }
      if (action.type === "move") {
        moveFrom = null;
        moveTo = null;
      }
      await reloadView({ keepDraft: action.type !== "place" });
      return true;
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && error.code === "stale") {
        await reloadView({ keepDraft: true, silent: true });
      } else {
        toast(error instanceof Error ? error.message : "The server could not do that.", "error");
        if (error instanceof ApiError && error.code === "unreadable") await reloadView({ keepDraft: true, silent: true }); // it may have been done
      }
      return false; // the chat keeps what was written
    } finally {
      clearTimeout(slowTimer);
      slowNote.remove();
      busy = false;
      holdLive = false;
      // a tap meant for the dice must not land on "No more attacks", which has just taken their place
      if (outcome && !fightPressed) tapGuard = setTimeout(() => { turnEl.inert = false; }, 450);
      else turnEl.inert = false;
      if (!destroyed && queue.length) void processQueue();
    }
  }

  function fightSide(territoryId, seat) {
    const info = isInt(seat) ? seatInfo(seat) : { name: "nobody", mark: "" };
    return {
      land: landName(territoryId), name: seat === mySeat() ? "you" : info.name, mark: info.mark, seat,
      armies: armiesKnown(territoryId) ? armiesOf(territoryId) : null,
    };
  }

  function openFight(from, to, attacker, defender) {
    closeFight();
    turnEl.classList.add("g-turn--fight");
    fight = openBattle(turnEl, {
      attacker: fightSide(from, attacker), defender: fightSide(to, defender), onSkip: () => {},
    });
    try { map?.select({ from, to, choices: new Set(), hint: null }); } catch { /* map may not be ready */ }
    return fight;
  }

  /** With `only`: nothing happens when another fight has taken the panel meanwhile. */
  function closeFight(only = fight) {
    if (!fight || only !== fight) return;
    fight.close();
    fight = null;
    turnEl.classList.remove("g-turn--fight");
    shownTurn = ""; // the panel has to be drawn again, whatever it showed before
  }

  async function showRoll(shown, entry, ms) {
    soundPlay("dice");
    try { map?.showAttack([entry], { dice: false }); } catch { /* decoration */ }
    await shown.roll(entry.data || {}, ms);
    if (!destroyed) applyEvent(entry, true, true); // now the map may tell what the dice did; the sound is out already
  }

  /** My own attack, roll by roll. Returns one sentence about how it ended. */
  async function playFight(entries) {
    const rolls = entries.filter((entry) => entry?.type === "roll");
    const { from, to } = rolls[0].data;
    const enemy = ownerOf(to);
    const shown = openFight(from, to, mySeat(), enemy);
    turnEl.inert = false; // for Skip; nothing else can be clicked now
    if (document.activeElement === document.body) turnEl.querySelector(".b-skip")?.focus({ preventScroll: true });
    try {
      for (const entry of entries) {
        if (destroyed) return null;
        if (entry?.type === "roll") await showRoll(shown, entry, rollMs(rolls.length, diceValue));
        else applyEvent(entry, true);
      }
      const won = entries.find((entry) => entry?.type === "conquered");
      const taken = Boolean(won);
      const went = won?.data?.armies;
      const [mine, theirs] = shown.lost();
      const text = `${taken ? `You took ${landName(to)}.` : `${landName(to)} holds.`} You lost ${mine || "nothing"}, they lost ${theirs || "nothing"}.${
        taken && isInt(went) ? ` ${went} ${went === 1 ? "army" : "armies"} moved in, ${armiesOf(from)} stayed in ${landName(from)}.` : ""}`;
      await shown.finish(text, taken, diceValue === "fast" ? 350 : 1400);
      fightPressed = shown.skipped;
      if (!fightPressed) turnEl.inert = true; // sendAction opens it again
      return text;
    } finally {
      closeFight(shown);
    }
  }

  /** Somebody attacks me: the same view, as the news comes in. True when the entry has been shown here. */
  async function showFightAgainstMe(entry) {
    const data = entry.data || {};
    if (entry.type === "attack_started" && isInt(mySeat()) && data.defender === mySeat() && diceValue !== "off"
        && !quietCatchUp && !fight && !turnEl.hidden && !onlyWaiting()) {
      openFight(data.from, data.to, entry.seat, mySeat());
      applyEvent(entry, true);
      return true;
    }
    const shown = fight;
    if (!shown) return false;
    if (entry.type === "roll") {
      const left = queue.findIndex((other) => other.type === "attack_ended");
      const more = queue.filter((other) => other.type === "attack_started" && other.data?.defender === mySeat()).length;
      await showRoll(shown, entry, rollMs((left < 0 ? 4 : left + 1) * (1 + more), diceValue)); // many fights: each one shorter
      return true;
    }
    if (entry.type === "conquered") {
      applyEvent(entry, true);
      return true;
    }
    if (entry.type === "attack_ended") {
      applyEvent(entry, true);
      const who = seatInfo(entry.seat).name;
      const [theirs, mine] = shown.lost();
      await shown.finish(`${data.captured ? `${who} took ${landName(data.to)} from you.` : `${landName(data.to)} holds against ${who}!`} `
        + `You lost ${mine || "nothing"}, they lost ${theirs || "nothing"}.`, !data.captured, 1100);
    }
    closeFight(shown);
    renderTurn();
    return entry.type === "attack_ended";
  }

  /**
   * Bots move at once: the new view often holds whole turns nobody has seen. They are told first, at the chosen
   * pace, like news from the live line; until then this page has nothing to do for me. True when there is something.
   */
  function tellMissed(fresh) {
    if (!board || !view || paceValue === "instant" || quietCatchUp || !isInt(board.lastNo)) return false;
    const waiting = new Set(queue.map((entry) => entry.no));
    const missed = (fresh?.events || []).filter((entry) => isInt(entry?.no) && entry.no > board.lastNo);
    if (missed.length > TELL_AT_MOST || !missed.some((entry) => isInt(entry.seat) && entry.seat !== mySeat() && !QUIET.has(entry.type))) return false;
    queue = [...queue, ...missed.filter((entry) => !waiting.has(entry.no))].sort((a, b) => a.no - b.no);
    view = { ...view, you: { ...(view.you || {}), allowed: [], waiting: [] } };
    renderTurn();
    void processQueue();
    refreshSoon();
    return true;
  }

  async function reloadView(options = {}) {
    if (destroyed || accessEnded) return null;
    if (!holdLive && !draining) closeFight(); // the rest of that fight is in the view that comes now
    let fresh;
    viewAsked += 1;
    const asked = viewAsked;
    try {
      fresh = await api.view(id, watchCred());
    } catch (error) {
      if (!options.silent) toast(error instanceof Error ? error.message : "Could not load the game.", "error");
      return null;
    }
    if (destroyed) return null;
    if (asked < viewShown) return view; // a newer answer is on the page already: an older one must not undo it
    if (tellMissed(fresh)) return view; // asked again when it has been told
    viewShown = asked;
    if (options.keepDraft) {
      const seat = fresh?.you?.seat;
      if (!isInt(seat) || !(fresh?.phase === "placement" || fresh?.phase === "reinforce")) {
        placing.clear();
        placeHistory = [];
        placeSelected = null;
      } else {
        const total = isInt(fresh?.you?.facts?.armies_due) ? fresh.you.facts.armies_due
          : (fresh?.turn?.seat === seat && isInt(fresh?.turn?.armies_due) ? fresh.turn.armies_due : 0);
        const kept = new Map();
        for (const [territoryId, count] of placing) {
          if (fresh?.territories?.[territoryId]?.owner === seat) kept.set(territoryId, count);
        }
        placing = kept;
        placeHistory = placeHistory.filter((entry) => kept.has(isInt(entry) ? entry : entry?.territory));
        if (placeSelected !== null && !kept.has(placeSelected) && fresh?.territories?.[placeSelected]?.owner !== seat) {
          placeSelected = null;
        }
      }
      const freshFree = (land) => { // what may leave this land now; a new pact can hold armies back
        const entry = fresh?.territories?.[land];
        return entry && entry.owner === mySeat() ? Math.max(0, (entry.armies ?? 0) - Math.max(1, (entry.reserved || 0) + 1)) : 0;
      };
      if ((attackFrom !== null && !(fresh?.phase === "attack" && freshFree(attackFrom) >= 1))
          || (attackTo !== null && !(fresh?.phase === "attack" && fresh?.territories?.[attackTo]
            && fresh.territories[attackTo].owner !== mySeat()))) {
        attackFrom = null;
        attackTo = null;
        stopWhen = 1;
        oddsShown = null;
      }
      if (attackFrom !== null) stopWhen = Math.max(1, Math.min(stopWhen, fresh.territories[attackFrom].armies - 1));
      if (moveFrom !== null && !(fresh?.phase === "move" && freshFree(moveFrom) >= 1
          && neighboursOf(moveFrom).some((next) => joinedIn(fresh, moveFrom, next)))) { // nothing to move, or nowhere to go
        moveFrom = null;
        moveTo = null;
      }
      if (moveTo !== null && !joinedIn(fresh, moveFrom, moveTo)) moveTo = null;
      if (moveFrom !== null) moveArmies = Math.max(1, Math.min(moveArmies, freshFree(moveFrom)));
    } else {
      placing.clear();
      placeHistory = [];
      placeSelected = null;
      attackFrom = null;
      attackTo = null;
      moveFrom = null;
      moveTo = null;
      adviceText = null;
      pickReason = null;
    }
    if (isInt(fresh?.turn_no) && fresh.turn_no !== prevTurnNo) {
      prevTurnNo = fresh.turn_no;
      endTurnAskedFor = null;
    }
    view = fresh;
    status = fresh.status || status;
    board = boardFromView(fresh);
    rebuildRecent(fresh);
    try { map?.setMe(mySeat()); map?.update(board, { animate: false }); } catch { /* map may not be ready */ }
    feedChat(fresh);
    renderHeader();
    renderPlayers();
    renderTurn();
    maybeGuide();
    maybeEliminated();
    maybeOver();
    return fresh;
  }

  function maybeOver() {
    if (view?.phase === "over" && !overHandled) {
      overHandled = true;
      restartLive();
    }
  }

  async function maybeEliminated() {
    const seat = mySeat();
    if (seat === null || eliminatedShown || view?.phase === "over") return;
    const player = view?.players?.find((entry) => entry.seat === seat);
    if (!player || player.alive) return;
    eliminatedShown = true;
    const value = await dialog({
      title: "You were knocked out",
      body: `You finished${isInt(player.rank) ? ` in place ${player.rank}` : ""}. Keep watching, fast-forward to the result, or leave?`,
      buttons: [
        { label: "Keep watching", value: "watch" },
        { label: "Fast-forward", value: "fast", primary: true },
        { label: "Leave", value: "leave" },
      ],
    });
    if (destroyed) return;
    if (value === "fast") {
      paceValue = "instant";
      diceValue = "off";
      store.set("pactbreaker.game.pace", "instant");
      store.set("pactbreaker.game.dice", "off");
      paceSelect.value = "instant";
      diceSelect.value = "off";
      flushQueue();
      renderTurn();
    } else if (value === "leave") {
      location.hash = "#/";
    }
  }

  async function maybeGuide() {
    if (store.get("pactbreaker.guide.seen", false)) return;
    if (!isMyTurn()) return;
    store.set("pactbreaker.guide.seen", true);
    try {
      const guide = await import("./guide.js");
      if (!destroyed && typeof guide.startGuide === "function") {
        guide.startGuide(root, { onClose: () => { store.set("pactbreaker.guide.seen", true); } });
      }
    } catch { /* guide is optional */ }
  }

  // Everything the chat has not seen yet; it ignores what it knows already.
  function feedChat(fresh) {
    if (!chat) return;
    try {
      chat.setOpen(Boolean(fresh.you?.minds_open));
      for (const entry of fresh.events || []) if (entry.no > chatNo) tellChat(entry);
      chat.setBoard(board);
      chat.compose(fresh.you?.waiting || []);
    } catch (error) { console.error(error); }
  }

  function tellChat(entry) {
    chatNo = Math.max(chatNo, entry.no || 0);
    chat?.event(entry);
    const forMe = ["message", "offer", "reply", "answer"].includes(entry.type)
      && entry.data?.from !== mySeat() && (entry.data?.text || entry.data?.terms || entry.data?.answer);
    if (forMe && root.dataset.phoneTab !== "chat") {
      unread += 1;
      updateBadge();
    }
  }

  // After the shown events caught up: ask the server what is true now, and whose turn it is.
  function refreshSoon() {
    if (accessEnded) return;
    clearTimeout(drainTimer);
    drainTimer = setTimeout(() => {
      if (destroyed) return;
      if (queue.length || draining || busy) refreshSoon();
      else void reloadView({ keepDraft: true, silent: true });
    }, 120);
  }

  function applyEvent(entry, immediate = false, burst = false) {
    if (!entry || typeof entry !== "object" || !board) return;
    if (isInt(entry.no) && isInt(board.lastNo) && entry.no <= board.lastNo) return;
    try {
      board = boardApply(board, entry);
    } catch {
      return;
    }
    if (entry.type === "roll" && Array.isArray(entry.data?.attack) && diceValue === "show" && !immediate) {
      try { map?.showAttack([entry]); } catch { /* dice are decoration */ }
    }
    if (entry.type === "black_death" || entry.type === "final_plague") {
      const ids = (entry.data?.territories || []).map((pair) => pair?.[0]).filter((value) => isInt(value));
      try { map?.showPlague(ids); } catch { /* decoration */ }
    }
    try { map?.setMe(mySeat()); map?.update(board, { animate: ["conquered", "placed", "black_death", "final_plague"].includes(entry.type) }); } catch { /* map may not be ready */ }
    eventSound(entry, burst); // the sound lands with the picture it belongs to
    autoSpeak(entry);
    if (boardImportant(entry)) {
      const line = safe(() => boardDescribe(entry, board), "");
      if (line) setLatest(line);
    }
    if (!["roll", "attack_started", "turn_ended", "dice_revealed", "dice_changed"].includes(entry.type)) {
      const line = safe(() => boardDescribe(entry, board), "");
      if (line && !recentLines.some((known) => isInt(entry.no) && known.no === entry.no)) {
        recentLines = [{ no: isInt(entry.no) ? entry.no : null, seat: eventSeat(entry), text: line }, ...recentLines].slice(0, 4);
      }
    }
    try { tellChat(entry); chat?.setBoard(board); } catch (error) { console.error(error); }
    renderHeader();
    renderPlayers();
    if (!isMyTurn()) renderTurn(); // the panel tells the same moment as the header
    refreshSoon();
    if (entry.type === "game_over") {
      overHandled = false;
      void reloadView({ keepDraft: false }).then(() => {
        if (!destroyed && view?.phase === "over") restartLive();
      });
    }
    if (entry.type === "placed" && entry.seat === mySeat()) {
      placing.clear();
      placeHistory = [];
      placeSelected = null;
    }
  }

  function flushQueue() {
    if (holdLive) return; // comes right after my own fight
    closeFight();
    if (!queue.length) return;
    const pending = queue;
    queue = [];
    const burst = pending.length > 6; // more than six waited: only the important ones sound
    for (const entry of pending) applyEvent(entry, false, burst);
  }

  async function processQueue() {
    if (draining || holdLive) return;
    draining = true;
    try {
      while (queue.length && !destroyed) {
        if (paceValue === "instant") {
          flushQueue();
          break;
        }
        const burst = queue.length > 6; // more than six wait: only the important ones sound
        if (holdLive) break; // my own fight has the panel; the rest is told after it
        const entry = queue.shift();
        if (isInt(entry.no) && isInt(board?.lastNo) && entry.no <= board.lastNo) continue; // a fresh view knew it before us
        if (await showFightAgainstMe(entry)) continue;
        applyEvent(entry, false, burst);
        // only what can be seen takes time; a long queue goes faster instead of being skipped
        const share = QUIET.has(entry.type) ? 0 : entry.type === "roll" ? 0.6 : 1;
        const visible = queue.filter((other) => !QUIET.has(other.type)).length + 1;
        await wait(Math.min(PACE_MS[paceValue] * share, MAX_BEHIND_MS / visible));
      }
    } finally {
      draining = false;
      if (quietCatchUp && !queue.length && !destroyed) quietCatchUp = false; // the catch-up is over
    }
  }

  function enqueue(entry) {
    if (destroyed || !entry) return;
    if (isInt(entry.no) && isInt(board?.lastNo) && entry.no <= board.lastNo) return;
    if (!holdLive && !queue.length && !draining && (paceValue === "instant" || (isMyTurn() && entry.seat === mySeat()))) {
      applyEvent(entry);
      return;
    }
    queue.push(entry);
    void processQueue();
  }

  function endAccess() {
    accessEnded = true;
    connectionLost = false;
    clearTimeout(drainTimer);
    try { liveHandle?.close(); } catch { /* already closed */ }
    toast("You no longer have access to this game.", "error");
    renderHeader();
    renderTurn();
    try { chat?.end(); } catch { /* chat may not be ready */ }
  }

  function startLive(after) {
    if (destroyed || accessEnded) return;
    try { liveHandle?.close(); } catch { /* already closed */ }
    liveHandle = live(id, {
      after,
      token: watchCred(),
      onEvent: (entry) => enqueue(entry),
      onText: (piece) => { try { chat?.text(piece); } catch { /* chat may not be ready */ } },
      onThinking: (piece) => { try { chat?.thinking(piece); } catch { /* chat may not be ready */ } },
      onDiary: (piece) => { try { chat?.diary(piece); } catch { /* chat may not be ready */ } },
      onStatus: (next) => {
        if (!next || typeof next !== "object") return;
        const previousOpen = mindsWasOpen;
        status = next;
        seconds = isInt(next.seconds) ? next.seconds : 0;
        renderHeader();
        if (typeof next.message === "string" && next.message.startsWith("cheat used") && !mindsRestarted) {
          mindsRestarted = true;
          void reloadView({ keepDraft: true }).then((fresh) => {
            if (!destroyed && fresh) {
              mindsWasOpen = Boolean(fresh.you?.minds_open);
              restartLive();
            }
          });
        } else {
          refreshSoon();
        }
        void previousOpen;
      },
      onState: (state) => {
        if (state === "refused") {
          void goOnAsHost().then((goesOn) => { if (!goesOn && !destroyed) endAccess(); });
        } else if (state === "connected") {
          if (wasConnectionLost) {
            wasConnectionLost = false;
            connectionLost = false;
            void reloadView({ keepDraft: true, silent: true });
            renderHeader();
          }
        } else if (state === "reconnecting") {
          connectionLost = true;
          wasConnectionLost = true;
          quietCatchUp = true; // what the page catches up on after a lost connection stays silent
          clearTimeout(reconnectQuietTimer);
          reconnectQuietTimer = setTimeout(() => {
            reconnectQuietTimer = null;
            if (!destroyed && !queue.length && !draining) quietCatchUp = false;
          }, 1500);
          renderHeader();
        }
      },
    });
  }

  // minds are open now: other event numbers, and everything said and thought becomes visible
  function restartLive() {
    if (destroyed || accessEnded || !view) return;
    if (view.you?.minds_open) {
      try { chat?.destroy(); } catch { /* already destroyed */ }
      chat = null;
      chatNo = 0;
      clear(chatEl);
      void loadChat();
    }
    startLive(currentNumber());
  }

  /** Why none of my lands can attack this one. */
  function outOfReach(territoryId) {
    const name = landName(territoryId);
    const near = ownedLands(mySeat()).filter((entry) => neighboursOf(entry).includes(territoryId));
    if (near.length === 1) return `You cannot attack ${name} now: ${landName(near[0])} next to it has no army free. One must always stay.`;
    if (near.length) return `You cannot attack ${name} now: your lands next to it have no army free. One must always stay in each.`;
    return behindMountains(territoryId).some((entry) => ownerOf(entry) === mySeat())
      ? `Mountains stand between ${name} and your lands: no way through.` : `You cannot attack ${name}: it is not next to any land of yours.`;
  }

  function pickReasonFor(territoryId) {
    const seat = mySeat();
    if (seat === null || !isMyTurn() || onlyWaiting() || !view) return null;
    const name = landName(territoryId);
    const owner = ownerOf(territoryId);
    const notYours = owner === null ? `${name} belongs to nobody.` : `${name} belongs to ${seatInfo(owner).name}.`;
    if (view.phase === "placement" || view.phase === "reinforce") {
      return owner === seat ? null : `${notYours} Yours are the bright ones with ${seatInfo(seat).mark}.`;
    }
    if (view.phase === "attack") {
      if (attackFrom === null) {
        if (owner !== seat) return outOfReach(territoryId);
        if (freeOf(territoryId) < 1) return `${name} needs at least 2 armies to attack.`;
        if (!hasTarget(territoryId)) {
          return behindMountains(territoryId).some((next) => isInt(ownerOf(next)) && ownerOf(next) !== seat)
            ? `Mountains stand between ${name} and the enemy: no attack from there.` : `${name} has no enemy next to it. You can move its armies after your attacks.`;
        }
        return null;
      }
      if (territoryId === attackFrom) return null;
      if (owner === seat) return `${name} is already yours${freeOf(territoryId) >= 1 ? "" : ", and too weak to attack from"}. ${landName(attackFrom)} can attack ${targetNames(attackFrom)}.`;
      if (!neighboursOf(attackFrom).includes(territoryId)) {
        return behindMountains(attackFrom).includes(territoryId)
          ? `Mountains stand between ${landName(attackFrom)} and ${name}: no way through.` : `${name} is not next to ${landName(attackFrom)}.`;
      }
      return null;
    }
    if (view.phase === "move") {
      if (moveFrom === null) {
        if (owner !== seat) return notYours;
        if (freeOf(territoryId) < 1) return `${name} has no free armies to move.`;
        if (!reachableOwn(territoryId).length) return `${name} stands alone: no other land of yours is joined to it.`;
        return null;
      }
      if (territoryId === moveFrom) return null;
      if (owner !== seat) return `${notYours} From ${landName(moveFrom)} you can move to ${moveNames(moveFrom)}.`;
      if (!reachableOwn(moveFrom).includes(territoryId)) return `${name} is not joined to ${landName(moveFrom)} by your lands. From there you can move to ${moveNames(moveFrom)}.`;
      return null;
    }
    return null;
  }

  function strongestBeside(target) {
    return attackSources().filter((entry) => neighboursOf(entry).includes(target))
      .sort((a, b) => freeOf(b) - freeOf(a) || a - b)[0];
  }

  /** An enemy land was clicked that the chosen land cannot reach (or none is chosen yet): start from my strongest land next to it. */
  function attackFromStrongest(target) {
    if (view?.phase !== "attack" || ownerOf(target) === mySeat()) return false;
    const from = strongestBeside(target);
    if (from === undefined) return false;
    attackFrom = from;
    attackTo = target;
    targetPickedAt = Date.now();
    stopWhen = 1;
    oddsShown = null;
    pickReason = null;
    adviceText = null;
    renderTurn();
    return true;
  }

  function onPick(territoryId) {
    const amount = (pointerDownInfo?.shift || longPressPending) ? 5 : 1;
    longPressPending = false;
    pointerDownInfo = null;
    if (!isMyTurn() || busy || onlyWaiting()) return;
    const seat = mySeat();
    if (view.phase === "placement" || view.phase === "reinforce") {
      if (ownerOf(territoryId) !== seat) { showPickReason(pickReasonFor(territoryId)); return; }
      addPlacement(territoryId, amount);
      return;
    }
    if (view.phase === "attack") {
      if (attackFrom === null) {
        if (ownerOf(territoryId) === seat && freeOf(territoryId) >= 1 && hasTarget(territoryId)) {
          attackFrom = territoryId;
          fromIsMyPick = true;
          attackTo = null;
          stopWhen = 1;
          oddsShown = null;
          pickReason = null;
          adviceText = null;
          renderTurn();
        } else if (!attackFromStrongest(territoryId)) showPickReason(pickReasonFor(territoryId));
        return;
      }
      if (territoryId === attackFrom) {
        cancelAttack();
        return;
      }
      if (territoryId === attackTo) { // the chosen target again: go; a hasty double click only chooses
        if (Date.now() - targetPickedAt > 400) void doAttack();
        return;
      }
      if (neighboursOf(attackFrom).includes(territoryId) && ownerOf(territoryId) !== seat) {
        attackTo = territoryId;
        targetPickedAt = Date.now(); // the stop number stays: it belongs to the land that attacks
        oddsShown = null;
        pickReason = null;
        adviceText = null;
        renderTurn();
        return;
      }
      if (ownerOf(territoryId) === seat && freeOf(territoryId) >= 1 && attackTargets(territoryId).length) {
        attackFrom = territoryId;
        fromIsMyPick = true;
        attackTo = null;
        stopWhen = 1;
        oddsShown = null;
        pickReason = null;
        adviceText = null;
        renderTurn();
        return;
      }
      if (!attackFromStrongest(territoryId)) showPickReason(pickReasonFor(territoryId));
      return;
    }
    if (view.phase === "move") {
      if (moveFrom === null) {
        if (ownerOf(territoryId) === seat && freeOf(territoryId) >= 1 && reachableOwn(territoryId).length) {
          moveFrom = territoryId;
          const ways = reachableOwn(territoryId);
          moveTo = ways.length === 1 ? ways[0] : null; // one way is no question
          moveArmies = freeOf(territoryId);
          pickReason = null;
          renderTurn();
        } else showPickReason(pickReasonFor(territoryId));
        return;
      }
      if (territoryId !== moveTo && ownerOf(territoryId) === seat && reachableOwn(moveFrom).includes(territoryId)) {
        moveTo = territoryId;
        pickReason = null;
        renderTurn();
      } else if (territoryId === moveFrom) {
        moveFrom = null;
        moveTo = null;
        pickReason = null;
        renderTurn();
      } else showPickReason(pickReasonFor(territoryId));
      return;
    }
  }

  function onRejectPick(territoryId) {
    if (!isMyTurn() || busy || onlyWaiting()) return;
    if (view?.phase === "attack" && territoryId === attackFrom) { cancelAttack(); return; }
    if (view?.phase === "move" && territoryId === moveFrom) { moveFrom = null; moveTo = null; renderTurn(); return; }
    if (attackFromStrongest(territoryId)) return;
    const reason = pickReasonFor(territoryId);
    if (reason) showPickReason(reason);
  }

  const heldKeys = new Set();
  let keySequence = [];
  async function triggerCheat() {
    if (isWatcherNow()) return;
    if (Date.now() - cheatArmedAt < 5000) return;
    cheatArmedAt = Date.now();
    const ok = await dialog({
      title: "Open all thoughts?",
      body: "This opens every player's thoughts and secret talk for everyone in the game. The game stops counting for ratings.",
      buttons: [{ label: "Cancel", value: false }, { label: "Open thoughts", value: true, primary: true }],
    });
    if (!ok || destroyed) return;
    try {
      await api.cheat(id);
      toast("Thoughts are open for everyone now.", "good");
      mindsRestarted = false;
      await reloadView({ keepDraft: true });
      restartLive();
    } catch (error) {
      toast(error instanceof Error ? error.message : "The server could not do that.", "error");
    }
  }

  function cancelSelection() {
    if (attackFrom !== null || attackTo !== null) { cancelAttack(); return; }
    if (moveFrom !== null || moveTo !== null) { moveFrom = null; moveTo = null; renderTurn(); return; }
    if (placeSelected !== null) { placeSelected = null; renderTurn(); }
  }

  function canStillAttack() {
    const seat = mySeat();
    if (seat === null) return false;
    return ownedLands(seat).some((territoryId) => freeOf(territoryId) >= 1
      && neighboursOf(territoryId).some((next) => ownerOf(next) !== seat));
  }

  async function endTurnKey() {
    if (busy || !isMyTurn() || onlyWaiting()) return;
    if (!["attack", "move"].includes(view.phase)) return;
    if (!allowed().includes("end_turn")) return;
    const turnKey = `${view?.turn_no ?? ""}:${view?.turn?.seat ?? ""}`;
    if (view.phase === "attack" && canStillAttack() && endTurnAskedFor !== turnKey) {
      endTurnAskedFor = turnKey;
      const ok = await confirmDialog("End your turn now?",
        "You could still attack with armies that are free. Ending now may count as idle. End your turn anyway?",
        "End turn", "Keep playing");
      if (!ok) return;
    }
    await sendAction({ type: "end_turn" });
  }

  function onKeyDown(event) {
    if (destroyed) return;
    if (document.querySelector("dialog[open]")) return;
    const target = event.target;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) return;
    const key = String(event.key || "").toLowerCase();
    if (event.key === "Escape") {
      if (soundPanelEl) { closeSoundPanel(); return; }
      if (optionsOpen) { setOptionsOpen(false); return; }
      cancelSelection();
      return;
    }
    if (event.key === "Enter") {
      if (target && (target.tagName === "BUTTON" || target.tagName === "A" || target.closest?.(".g-map"))) return;
      const main = turnEl.querySelector(".g-main-btn");
      if (main && !main.disabled) { event.preventDefault(); main.click(); }
      return;
    }
    if (key === "e") { void endTurnKey(); return; }
    if (key === "m") {
      // M mutes; but M right after I and L is part of the cheat, not a mute
      const recent = keySequence.filter((entry) => Date.now() - entry.at < 900).map((entry) => entry.key);
      const inCheat = recent.length >= 2 && recent[recent.length - 2] === "i" && recent[recent.length - 1] === "l";
      if (!inCheat) { toggleMute(); return; }
    }
    if (!["i", "l", "m"].includes(key)) return;
    heldKeys.add(key);
    if (heldKeys.has("i") && heldKeys.has("l") && heldKeys.has("m")) {
      void triggerCheat();
      return;
    }
    const now = Date.now();
    keySequence = [...keySequence.filter((entry) => now - entry.at < 900), { key, at: now }];
    if (keySequence.map((entry) => entry.key).join("") === "ilm") {
      keySequence = [];
      void triggerCheat();
    }
  }

  function onKeyUp(event) {
    heldKeys.delete(String(event.key || "").toLowerCase());
  }

  async function loadChat() {
    try {
      const module = await import("./chat.js");
      if (destroyed || typeof module.createChat !== "function") return;
      const speechOk = await speechAvailable();
      if (destroyed) return;
      const speech = speechOk ? (text, seat, no) => {
        if (destroyed || !isInt(no)) return;
        if (voice.playing) { voice.stop(); return; } // a click while it speaks stops it
        speakLine(no, seat);
      } : null;
      chat = module.createChat(chatEl, {
        // the top-level seat of an outsider view is a sentinel nobody has: chat
        // must get the caller's own seat (null for a host or a watcher), not it
        game: { ...view, id, seat: isInt(view.you?.seat) ? view.you.seat : null },
        api,
        onSend: (action) => sendAction(action),
        ...(speech ? { speech } : {}),
      });
      if (view) {
        chatNo = Math.max(chatNo, view.events?.at(-1)?.no || 0); // it has read these from the view itself
        chat.setBoard(board);
        chat.setOpen(Boolean(view.you?.minds_open));
        chat.compose(view.you?.waiting || []);
        if (view.you?.minds_open) {
          const { thoughts } = await api.thoughts(id, undefined, watchCred());
          for (const thought of thoughts || []) {
            if (thought.kind === "diary") chat?.diary(thought);
            else if (thought.kind === "thinking") chat?.thinking(thought);
          }
        }
      }
    } catch (error) {
      console.error(error);
      if (chat) return;
      clear(chatEl);
      chatEl.append(el("p", { class: "g-chat-fallback" }, "Talk is not available on this screen. You can still play the map."));
    }
  }

  async function init() {
    for (;;) {
      try {
        view = await api.view(id, watchCred());
        break;
      } catch (error) {
        if (destroyed) return;
        if (!(error instanceof ApiError && error.status === 0)) {
          if (await goOnAsHost() || destroyed) return;
          clear(root);
          root.append(el("main", { class: "panel stack" },
            el("h1", { tabindex: -1 }, "Could not open the game"),
            el("p", {}, error instanceof Error ? error.message : "The server did not answer."),
            el("div", { class: "row" },
              el("button", { type: "button", class: "btn primary", onclick: () => location.reload() }, "Try again"),
              el("a", { class: "btn", href: "#/" }, "Go to the start menu"))));
          return;
        }
        connectionLost = true;
        clear(root);
        root.append(el("main", { class: "panel stack" },
          el("h1", { tabindex: -1 }, "The connection is lost. Trying again..."),
          el("p", {}, "The connection is lost. Trying again...")));
        await new Promise((resolve) => setTimeout(resolve, 2000));
        if (destroyed) return;
      }
    }
    connectionLost = false;
    if (destroyed) return;
    root.append(headerEl, optionsEl, playersEl, tabsEl, mainEl);
    status = view.status || status;
    if (isInt(status?.seconds)) seconds = status.seconds;
    mindsWasOpen = Boolean(view.you?.minds_open);
    board = boardFromView(view);
    try {
      map = createMap(mapEl, view.world, currentTheme());
      map.onPick(onPick);
      try { map.onReject(onRejectPick); } catch { /* older map: keyboard picks still explain */ }
      map.setMe(mySeat()); map.update(board, { animate: false });
    } catch (error) {
      toast("The map could not be drawn.", "error");
    }
    // Added after createMap, so the map's own pointerup (and its pick) runs first.
    mapWrap.addEventListener("pointerdown", (event) => {
      pointerDownInfo = { x: event.clientX, y: event.clientY, shift: Boolean(event.shiftKey), pointerId: event.pointerId };
      longPressPending = false;
      clearTimeout(longPressTimer);
      longPressTimer = setTimeout(() => { longPressPending = true; }, 450);
    });
    mapWrap.addEventListener("pointermove", (event) => {
      if (pointerDownInfo && Math.hypot(event.clientX - pointerDownInfo.x, event.clientY - pointerDownInfo.y) > 10) {
        clearTimeout(longPressTimer);
      }
    });
    const clearPress = () => { clearTimeout(longPressTimer); pointerDownInfo = null; longPressPending = false; };
    mapWrap.addEventListener("pointerup", clearPress);
    mapWrap.addEventListener("pointercancel", clearPress);
    turnEl.addEventListener("click", (event) => {
      if (event.target.closest("button, a, select, input, textarea")) return;
      if (turnEl.classList.contains("g-turn-urgent") && window.matchMedia(PHONE).matches) setPhoneTab("chat");
    });
    if (isInt(view?.turn_no)) prevTurnNo = view.turn_no;
    renderHeader();
    renderPlayers();
    renderTurn();
    void loadChat();
    void maybeGuide();
    startLive(currentNumber());
    timer = setInterval(() => {
      if (status && ["running", "pausing", "waiting"].includes(status.state)) seconds += 1;
      if (status?.state === "running") renderHeader();
      renderLongWait();
    }, 1000);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("keyup", onKeyUp);
    document.addEventListener("pagehide", onPageHide);
  }

  void init();

  return {
    destroy() {
      destroyed = true;
      if (timer) clearInterval(timer);
      if (drainTimer) clearTimeout(drainTimer);
      clearTimeout(reconnectQuietTimer);
      voice.stop(); // leaving the page stops everything
      closeSoundPanel();
      document.removeEventListener("pagehide", onPageHide);
      try { liveHandle?.close(); } catch { /* already closed */ }
      try { chat?.destroy(); } catch { /* already destroyed */ }
      try { interviewHandle?.destroy(); } catch { /* already gone */ }
      try { map?.destroy(); } catch { /* already destroyed */ }
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("keyup", onKeyUp);
      clearTimeout(longPressTimer);
      document.title = "Pactbreaker";
      queue = [];
    },
  };
}
