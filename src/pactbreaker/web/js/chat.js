// chat.js — the reading window: talk, thoughts, pacts, and writing
// messages and offers. See docs/FRONTEND.md (js/chat.js).
// Imports describe/important from board.js and el/clear/toast from ui.js.
// All player or model text goes in with textContent (via el), never as markup.

import { el, clear, toast } from "./ui.js";
import { describe, important } from "./board.js";

const CSS_HREF = new URL("../css/chat.css", import.meta.url).href;
let cssAdded = false;

function ensureCss() {
  if (cssAdded) return;
  if (document.querySelector("link[href$='chat.css']")) { cssAdded = true; return; }
  cssAdded = true;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  document.head.appendChild(link);
}

function isInt(value) { return typeof value === "number" && Number.isInteger(value); }
function seatInt(value) {
  if (isInt(value)) return value;
  if (typeof value === "string" && value.trim() !== "" && Number.isInteger(Number(value))) return Number(value);
  return null;
}
function intOr(value, fallback) { const n = seatInt(value); return n === null ? fallback : n; }
function nonNegInt(value, fallback) { const n = seatInt(value); return n === null || n < 0 ? fallback : n; }
function str(value) { return typeof value === "string" ? value : ""; }
function isObject(value) { return value !== null && typeof value === "object" && !Array.isArray(value); }

// Amounts in terms may be keyed by seat as a string or a number, and a value may
// be a plain total, a list of [territory, armies] pairs, or an object with a total.
function amount(map, seat) {
  if (!isObject(map) || seat === null) return 0;
  const value = map[seat] !== undefined ? map[seat] : map[String(seat)];
  if (isInt(value)) return value;
  if (typeof value === "string" && Number.isInteger(Number(value))) return Number(value);
  if (Array.isArray(value)) {
    let total = 0;
    for (const part of value) {
      if (Array.isArray(part) && isInt(part[1])) total += part[1];
      else if (isObject(part)) total += intOr(part.armies, 0);
    }
    return total;
  }
  if (isObject(value)) return intOr(value.total ?? value.armies, 0);
  return 0;
}
function idList(value) {
  if (!Array.isArray(value)) return [];
  const out = [];
  for (const item of value) {
    const n = seatInt(item);
    if (n !== null) out.push(n);
  }
  return out;
}
function armiesWord(n) { return `${n} ${n === 1 ? "army" : "armies"}`; }

export function createChat(container, options) {
  ensureCss();
  const opts = isObject(options) ? options : {};
  const game = isObject(opts.game) ? opts.game : {};
  const api = isObject(opts.api) ? opts.api : null;
  const onSend = typeof opts.onSend === "function" ? opts.onSend : null;

  let destroyed = false;
  let entries = [];
  let seq = 0;
  let seenEvents = new Set();
  let entriesByTalkId = new Map(); // talk id -> {kind, from, to, text, terms, sources, public}
  let pactById = new Map(); // pact id -> {id, a, b, terms, signed_round, last_round, status, broken_by, reason, kept}
  let draftByKey = new Map(); // "text|seat|turn_no" -> entry (live streams)
  let currentBoard = null;
  let mindsOpen = !!(game.you && game.you.minds_open === true);
  let activeTab = "all";
  let following = true;
  let unseen = 0;
  let waiting = [];
  let sending = false;
  let composerBlocked = false;
  let pendingTurn = { started: false, turn_no: null, round: null, seat: null, lines: [] };
  let tabSeatCount = -1;
  let composerSignature = "";

  const mySeat = (() => {
    if (game.you && seatInt(game.you.seat) !== null) return seatInt(game.you.seat);
    return seatInt(game.seat);
  })();

  // ----- seat / land lookup -------------------------------------------------
  function seatSources() {
    if (currentBoard && Array.isArray(currentBoard.seats) && currentBoard.seats.length) return currentBoard.seats;
    if (Array.isArray(game.seats) && game.seats.length) return game.seats;
    if (Array.isArray(game.players) && game.players.length) return game.players;
    return [];
  }
  function seatInfo(seat) {
    const n = seatInt(seat);
    if (n === null) return { seat: null, name: "Someone", mark: "?", alive: true };
    const found = seatSources().find((s) => isObject(s) && seatInt(s.seat) === n);
    const fallbackMarks = ["●", "◆", "▲", "■", "★", "✚"];
    const letter = String.fromCharCode(65 + (n % 26));
    return {
      seat: n,
      name: found && typeof found.name === "string" && found.name.trim() ? found.name : `Player ${n + 1}`,
      mark: found && typeof found.mark === "string" && found.mark.trim() ? found.mark : `${fallbackMarks[n % fallbackMarks.length]} ${letter}`,
      alive: !(found && found.alive === false),
    };
  }
  function seatName(seat) { return seatInfo(seat).name; }
  function seatNames() {
    const list = [];
    for (const s of seatSources()) {
      const n = seatInt(s && s.seat);
      if (n !== null) list[n] = typeof s.name === "string" && s.name ? s.name : `Player ${n + 1}`;
    }
    return list;
  }
  function landName(id) {
    const n = seatInt(id);
    if (n === null) return "a land";
    const worlds = [currentBoard && currentBoard.world, game.world];
    for (const world of worlds) {
      if (world && Array.isArray(world.territories)) {
        const found = world.territories.find((t) => isObject(t) && seatInt(t.id) === n);
        if (found && typeof found.name === "string" && found.name) return found.name;
      }
    }
    return `Land ${n + 1}`;
  }
  function territoryList() {
    if (currentBoard && Array.isArray(currentBoard.owner)) {
      return currentBoard.owner.map((owner, id) => ({
        id, owner: seatInt(owner), armies: intOr(currentBoard.armies && currentBoard.armies[id], 0),
      }));
    }
    if (Array.isArray(game.territories)) {
      return game.territories.filter(isObject).map((t) => ({
        id: seatInt(t.id), owner: seatInt(t.owner), armies: intOr(t.armies, 0),
      })).filter((t) => t.id !== null);
    }
    return [];
  }
  function myTerritories() { return territoryList().filter((t) => t.owner === mySeat); }
  function livingSeats(except) {
    const seen = new Set();
    const out = [];
    for (const s of seatSources()) {
      const n = seatInt(s && s.seat);
      if (n === null || n === except || seen.has(n)) continue;
      if (s.alive === false) continue;
      seen.add(n); out.push(n);
    }
    return out;
  }
  function currentRound() {
    if (isInt(currentBoard && currentBoard.round)) return currentBoard.round;
    if (isInt(game.round)) return game.round;
    if (isInt(game.turn && game.turn.round)) return game.turn.round;
    return null;
  }

  // ----- plain words for pact terms ----------------------------------------
  function kindLabel(kind) {
    if (kind === "ceasefire") return "Ceasefire";
    if (kind === "shared_border") return "Shared border";
    if (kind === "joint_target") return "Joint target";
    if (kind === "end_pact") return "End a pact";
    return "Pact";
  }
  function promiseSentence(terms, a, b) {
    const t = isObject(terms) ? terms : {};
    if (t.kind === "ceasefire") return `Neither side may attack the other.`;
    if (t.kind === "shared_border") {
      const max = intOr(t.max_armies, 1);
      return `Neither side may keep more than ${armiesWord(max)} on the named border lands at the end of their turn.`;
    }
    if (t.kind === "joint_target") {
      const target = seatInt(t.target);
      return target === null ? "Both sides promise to attack the same player." :
        `Both sides promise to attack ${seatName(target)}.`;
    }
    if (t.kind === "end_pact") return "The named pact ends early and its deposits come back.";
    return "Both sides promise what the pact says.";
  }
  function breakSentence(terms) {
    if (isObject(terms) && terms.kind === "end_pact") {
      return "If both sides agree, the deposits come back and nothing is lost.";
    }
    return "If a side breaks it, that side's deposit goes to the other side, and the break stays on the breaker's record.";
  }
  // One sentence, as asked for before sending or accepting an offer.
  function summarySentence(terms, fromSeat, toSeat, perspective) {
    const t = isObject(terms) ? terms : {};
    const from = seatName(fromSeat), to = seatName(toSeat);
    const me = seatInt(perspective);
    const other = me === seatInt(fromSeat) ? seatInt(toSeat) : seatInt(fromSeat);
    const myDeposit = amount(t.stakes, me), otherDeposit = amount(t.stakes, other);
    const myGift = amount(t.sweeteners, me), otherGift = amount(t.sweeteners, other);
    if (t.kind === "end_pact") {
      return `This ends the pact between ${from} and ${to} early, and the deposits come back.`;
    }
    const rounds = intOr(t.rounds, 1);
    const who = me === seatInt(fromSeat) ? "You offer" : "This offers";
    const parts = [
      `${who} ${toSeat === me ? "them" : to} ${kindLabel(t.kind).toLowerCase()} for ${rounds} ${rounds === 1 ? "round" : "rounds"}${t.secret ? " (secret)" : ""}`,
      `you put up ${armiesWord(myDeposit)} as a deposit and give ${armiesWord(myGift)}`,
      `${other === null ? "they" : seatName(other)} put up ${armiesWord(otherDeposit)} and give ${armiesWord(otherGift)}`,
    ];
    return parts.join(", ") + `, and if a side breaks it, that side's deposit goes to the other side.`;
  }
  function sideLines(terms, seat, headingName) {
    const deposit = amount(terms && terms.stakes, seat);
    const gift = amount(terms && terms.sweeteners, seat);
    const lines = [el("p", { class: "c-side-head" }, headingName)];
    lines.push(deposit > 0 ? el("p", {}, `Deposit: ${armiesWord(deposit)}`) : el("p", {}, "No deposit"));
    lines.push(gift > 0 ? el("p", {}, `Gift: ${armiesWord(gift)}`) : el("p", {}, "No gift"));
    return el("div", { class: "c-offer-side" }, lines);
  }
  function offerCardNode(data) {
    const terms = isObject(data.terms) ? data.terms : {};
    const from = seatInt(data.seat ?? data.from), to = seatInt(data.to);
    const meta = [];
    meta.push(kindLabel(terms.kind));
    if (terms.kind !== "end_pact") meta.push(`${intOr(terms.rounds, 1)} ${intOr(terms.rounds, 1) === 1 ? "round" : "rounds"}`);
    meta.push(terms.secret ? "Secret" : "Public");
    if (terms.kind === "shared_border") {
      meta.push(`at most ${armiesWord(intOr(terms.max_armies, 1))} on the border lands`);
      const borders = idList(terms.borders);
      if (borders.length) meta.push(`Border lands: ${borders.map(landName).join(", ")}`);
    }
    if (terms.kind === "joint_target" && seatInt(terms.target) !== null) meta.push(`Target: ${seatName(terms.target)}`);
    if (terms.kind === "end_pact") meta.push(`Pact number ${intOr(terms.pact_id, 0)}`);
    const children = [
      el("p", { class: "c-offer-meta" }, meta.join(" · ")),
      el("p", { class: "c-offer-promise" }, promiseSentence(terms, from, to)),
      el("div", { class: "c-offer-grid" },
        sideLines(terms, from, `${seatName(from)} promise`),
        sideLines(terms, to, `${seatName(to)} promise`)),
      el("p", { class: "c-offer-break" }, breakSentence(terms)),
    ];
    if (typeof data.text === "string" && data.text.trim()) {
      children.push(el("p", { class: "c-offer-note" }, data.text));
    }
    return el("div", { class: "c-offer-card" }, children);
  }

  // ----- DOM ---------------------------------------------------------------
  const root = el("section", { class: "c-chat", "aria-label": "Chat" });
  const tabsNav = el("div", { class: "c-tabs", role: "tablist", "aria-label": "Chat tabs" });
  const bodyWrap = el("div", { class: "c-body" });
  const scrollEl = el("div", { class: "c-scroll", tabindex: "0", role: "log", "aria-label": "Messages" });
  const listEl = el("div", { class: "c-list" });
  scrollEl.appendChild(listEl);
  const toBottomBtn = el("button", { type: "button", class: "c-to-bottom", hidden: true },
    "To the bottom");
  bodyWrap.appendChild(scrollEl);
  bodyWrap.appendChild(toBottomBtn);
  const composerEl = el("div", { class: "c-composer", "aria-label": "Write" });
  root.appendChild(tabsNav);
  root.appendChild(bodyWrap);
  root.appendChild(composerEl);
  if (container && typeof container.appendChild === "function") container.appendChild(root);

  function buildTabs() {
    clear(tabsNav);
    const seats = [];
    const seen = new Set();
    for (const s of seatSources()) {
      const n = seatInt(s && s.seat);
      if (n === null || seen.has(n)) continue;
      seen.add(n); seats.push(n);
    }
    tabSeatCount = seats.length;
    const makeTab = (key, label) => {
      const btn = el("button", {
        type: "button", class: "c-tab", role: "tab", id: `c-tab-${key}`,
        "aria-selected": activeTab === key ? "true" : "false",
        "aria-controls": "c-list", "data-tab": key, tabindex: activeTab === key ? "0" : "-1",
      }, label);
      btn.addEventListener("click", () => selectTab(key));
      return btn;
    };
    tabsNav.appendChild(makeTab("all", "All talk"));
    for (const n of seats) tabsNav.appendChild(makeTab(`seat:${n}`, seatName(n)));
    tabsNav.appendChild(makeTab("pacts", "Pacts"));
    if (!seats.includes(parseInt(activeTab.slice(5), 10)) && activeTab.startsWith("seat:")) activeTab = "all";
  }
  function selectTab(key) {
    if (destroyed) return;
    activeTab = key;
    following = true;
    unseen = 0;
    updateToBottom();
    buildTabs();
    renderList();
    scrollToBottom();
  }
  tabsNav.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    const tabs = Array.from(tabsNav.querySelectorAll(".c-tab"));
    const index = tabs.indexOf(document.activeElement);
    if (index === -1) return;
    event.preventDefault();
    const next = tabs[(index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
    selectTab(next.getAttribute("data-tab"));
    next.focus();
  });

  function scrollToBottom() {
    if (!scrollEl) return;
    scrollEl.scrollTop = scrollEl.scrollHeight;
    following = true;
    lastTop = scrollEl.scrollTop;
    unseen = 0;
    updateToBottom();
  }
  // Once per frame, however many lines arrive: each scroll makes the browser lay out the whole list.
  let followFrame = 0;
  let lastTop = 0;
  let followTries = 0;
  function followSoon() {
    if (followFrame) return;
    followFrame = requestAnimationFrame(() => {
      followFrame = 0;
      if (destroyed || !following) return;
      scrollToBottom();
      // lines get their true height only when they come into view, so the end may move once more
      if (scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight > 2 && followTries < 5) { followTries += 1; followSoon(); }
      else followTries = 0;
    });
  }
  function updateToBottom() {
    if (unseen > 0 && !following) {
      toBottomBtn.hidden = false;
      toBottomBtn.textContent = `To the bottom (${unseen} new)`;
    } else {
      toBottomBtn.hidden = true;
      toBottomBtn.textContent = "To the bottom";
    }
  }
  toBottomBtn.addEventListener("click", () => scrollToBottom());
  scrollEl.addEventListener("scroll", () => {
    const nearBottom = scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight <= 80;
    if (nearBottom) {
      if (!following) { following = true; unseen = 0; updateToBottom(); }
    } else if (following && scrollEl.scrollTop < lastTop) {
      following = false; // only a person scrolls up
    }
    lastTop = scrollEl.scrollTop;
  }, { passive: true });

  function headerNode(entry) {
    const info = seatInfo(entry.seat);
    const kids = [
      el("span", { class: `c-mark c-seat-${info.seat}`, "aria-hidden": "true" }, info.mark),
      el("span", { class: "c-name" }, info.name),
    ];
    const metaParts = [];
    if (entry.to !== undefined && entry.to !== null) {
      metaParts.push(entry.to === "all" ? "to Everyone" : `to ${seatName(entry.to)}`);
    }
    if (entry.visibility) metaParts.push(entry.visibility);
    if (isInt(entry.round)) metaParts.push(`Round ${entry.round}`);
    if (metaParts.length) kids.push(el("span", { class: "c-meta" }, metaParts.join(" · ")));
    return el("p", { class: "c-head" }, kids);
  }

  function entryNode(entry) {
    const cls = ["c-entry"];
    if (entry.kind) cls.push(`c-${entry.kind}`);
    if (entry.seat !== null && entry.seat !== undefined) cls.push(`c-seat-${entry.seat}`);
    const attrs = { class: cls.join(" "), "data-kind": entry.kind };
    if (entry.seat !== null && entry.seat !== undefined) attrs["data-seat"] = String(entry.seat);
    if (isInt(entry.no)) attrs["data-no"] = String(entry.no);
    let node;
    switch (entry.kind) {
      case "message":
      case "reply":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, entry.kind === "reply" && !entry.text ? "No reply was sent." : entry.text));
        break;
      case "live":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, entry.text || ""),
          el("p", { class: "c-live-note" }, "writing…"));
        break;
      case "talked":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, `${seatName(entry.seat)} is talking privately with ${seatName(entry.to)}.`));
        break;
      case "offer":
        node = el("article", attrs, headerNode(entry), offerCardNode(entry));
        break;
      case "answer": {
        const verb = entry.answer === "accept" ? "Accepted the offer." :
          entry.answer === "refuse" ? "Refused the offer." :
          entry.answer === "counter" ? "Countered the offer." : "Answered the offer.";
        const kids = [headerNode(entry), el("p", { class: "c-text" }, verb)];
        if (typeof entry.text === "string" && entry.text.trim()) kids.push(el("p", { class: "c-text" }, entry.text));
        node = el("article", attrs, kids);
        break;
      }
      case "pact_signed":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, `${promiseSentence(entry.terms, entry.a, entry.b)} ${seatName(entry.a)} and ${seatName(entry.b)} signed it${isInt(entry.last_round) ? `, until round ${entry.last_round}` : ""}.`));
        break;
      case "pact_broken": {
        const why = entry.why === "attack" ? "after attacking" :
          entry.why === "joint_target" ? "after not attacking the target" :
          entry.why === "shared_border" ? "after keeping too many armies on a border land" : "";
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, `${seatName(entry.seat)} broke a pact with ${seatName(entry.to)}${why ? ` ${why}` : ""}.`));
        break;
      }
      case "pact_ended": {
        const reason = { time: "because its time ran out", agreed: "by agreement", replaced: "because it was replaced",
          last_two: "because only two players were left", eliminated: "because a player was eliminated" }[entry.why] || "";
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, `A pact${isInt(entry.a) && isInt(entry.b) ? ` between ${seatName(entry.a)} and ${seatName(entry.b)}` : ""} ended${reason ? ` ${reason}` : ""}.`));
        break;
      }
      case "pact_conflict":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, "You have pacts that pull in different directions."));
        break;
      case "summary":
        node = el("article", attrs, el("p", { class: "c-summary-text" }, entry.text));
        break;
      case "thinking":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-thought-label" }, "Thinking"),
          el("p", { class: "c-text" }, entry.text || ""));
        break;
      case "diary":
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-thought-label" }, "Diary"),
          el("p", { class: "c-text" }, entry.text || ""));
        break;
      case "game_over": {
        const winner = seatInt(entry.winner);
        node = el("article", attrs, el("p", { class: "c-text" },
          winner === null ? "The game is over." : `${seatName(winner)} won the game.`));
        break;
      }
      default:
        node = el("article", attrs, el("p", { class: "c-text" }, entry.text || ""));
    }
    return node;
  }

  function matches(entry, tab) {
    if (tab === "pacts") return false;
    if (tab === "all") {
      return ["message", "reply", "offer", "answer", "talked", "pact_signed", "pact_broken", "pact_ended",
        "pact_conflict", "summary", "game_over", "live"].includes(entry.kind);
    }
    if (tab.startsWith("seat:")) {
      const n = Number(tab.slice(5));
      if (entry.kind === "thinking" || entry.kind === "diary" || entry.kind === "live") {
        return entry.seat === n && (entry.kind === "live" ? true : mindsOpen);
      }
      if (["message", "reply", "offer", "answer", "talked"].includes(entry.kind)) {
        return entry.seat === n || seatInt(entry.to) === n;
      }
      if (["pact_signed", "pact_broken", "pact_ended"].includes(entry.kind)) {
        return entry.seat === n || entry.to === n || entry.a === n || entry.b === n;
      }
      if (entry.kind === "pact_conflict") return entry.seat === n;
      return false;
    }
    return false;
  }

  function renderPactsList() {
    clear(listEl);
    const pacts = Array.from(pactById.values()).sort((x, y) => (x.id || 0) - (y.id || 0));
    if (!pacts.length && !entries.some((e) => e.kind === "offer")) {
      listEl.appendChild(el("p", { class: "c-empty" }, "No pacts yet."));
      return;
    }
    if (pacts.length) {
      listEl.appendChild(el("h3", { class: "c-pacts-head" }, "Pacts"));
      for (const pact of pacts) {
        const terms = isObject(pact.terms) ? pact.terms : {};
        const status = pact.status === "broken" ? `Broken by ${seatName(pact.broken_by)}` :
          pact.status === "ended" ? `Ended${pact.reason ? ` (${pact.reason})` : ""}` : "Active";
        const bits = [
          el("p", { class: "c-pact-title" }, `${seatName(pact.a)} and ${seatName(pact.b)}`),
          el("p", {}, promiseSentence(terms, pact.a, pact.b)),
          el("p", {}, isInt(pact.last_round) ? `Until round ${pact.last_round}` : kindLabel(terms.kind)),
          el("p", {}, `${status} · ${terms.secret ? "Secret" : "Public"}`),
        ];
        listEl.appendChild(el("article", { class: "c-pact", "data-pact-id": String(pact.id ?? "") }, bits));
      }
    }
    const pending = entries.filter((e) => e.kind === "offer");
    if (pending.length) {
      listEl.appendChild(el("h3", { class: "c-pacts-head" }, "Offers"));
      for (const offer of pending) {
        const node = el("article", { class: "c-entry c-offer", "data-kind": "offer" }, headerNode(offer), offerCardNode(offer));
        listEl.appendChild(node);
      }
    }
  }

  function renderList() {
    if (destroyed) return;
    if (activeTab === "pacts") { renderPactsList(); return; }
    clear(listEl);
    for (const entry of entries) {
      if (!matches(entry, activeTab)) continue;
      const node = entryNode(entry);
      entry._node = node;
      listEl.appendChild(node);
    }
  }

  function appendEntry(entry) {
    entry._id = ++seq;
    entries.push(entry);
    if (activeTab === "pacts") {
      if (["pact_signed", "pact_broken", "pact_ended", "offer"].includes(entry.kind)) renderPactsList();
      return;
    }
    if (!matches(entry, activeTab)) return;
    const node = entryNode(entry);
    entry._node = node;
    listEl.appendChild(node);
    if (following) followSoon();
    else { unseen += 1; updateToBottom(); }
  }

  function removeEntry(entry) {
    const index = entries.indexOf(entry);
    if (index >= 0) entries.splice(index, 1);
    if (entry._node && entry._node.parentNode) entry._node.remove();
    entry._node = null;
  }
  function dropLiveDrafts(seat, turnNo) {
    for (const entry of Array.from(entries)) {
      if (entry.kind === "live" && entry.seat === seatInt(seat) && (turnNo === null || entry.turn_no === turnNo)) {
        draftByKey.delete(`text|${entry.seat}|${entry.turn_no}`);
        removeEntry(entry);
      }
    }
  }

  // ----- sending -------------------------------------------------------------
  async function send(action) {
    if (sending) return false;
    sending = true;
    setComposerBusy(true);
    try {
      if (onSend) await onSend(action);
      else if (api && typeof api.act === "function") {
        await api.act(game.id ?? game.game_id, action, game.number);
      } else {
        throw new Error("Sending is not connected.");
      }
      return true;
    } catch (error) {
      toast(error && error.message ? String(error.message) : "That did not go through. Please try again.", "error");
      return false;
    } finally {
      sending = false;
      setComposerBusy(false);
    }
  }
  function setComposerBusy(busy) {
    for (const btn of composerEl.querySelectorAll("button")) btn.disabled = busy;
  }
  function readIntInput(node, fallback) { return nonNegInt(node && node.value, fallback); }
  function fieldRow(label, input, help) {
    const kids = [el("label", { for: input.id }, label)];
    if (help) kids.push(el("p", { class: "c-help" }, help));
    kids.push(input);
    return el("div", { class: "c-field" }, kids);
  }
  function numberInput(id, value, label) {
    const input = el("input", { id, type: "number", min: "0", step: "1", value: String(value), "aria-label": label });
    return input;
  }
  function textArea(id, label, placeholder) {
    return el("textarea", { id, rows: "3", "aria-label": label, placeholder: placeholder || "" });
  }
  function selectNode(id, label, options, selected) {
    const node = el("select", { id, "aria-label": label });
    for (const option of options) {
      node.appendChild(el("option", { value: String(option.value) }, option.label));
    }
    node.value = String(selected);
    return node;
  }
  function sourceRow(territory, armies, onRemove) {
    const lands = myTerritories();
    let first;
    if (lands.length) {
      first = selectNode("", "Land for the deposit or gift",
        lands.map((t) => ({ value: t.id, label: `${landName(t.id)} (${armiesWord(t.armies)})` })),
        territory ?? lands[0].id);
    } else {
      first = el("input", { type: "number", min: "0", step: "1", value: String(territory ?? 0), "aria-label": "Land number" });
    }
    const input = numberInput("", armies ?? 0, "Armies from this land");
    const remove = el("button", { type: "button", class: "c-small-btn" }, "Remove");
    const row = el("div", { class: "c-source-row" }, first, input, remove);
    remove.addEventListener("click", () => {
      if (typeof onRemove === "function") onRemove();
      row.remove();
    });
    return row;
  }
  function readSourceRows(container) {
    const rows = [];
    for (const row of container.querySelectorAll(".c-source-row")) {
      const controls = Array.from(row.children).filter((c) => c.tagName === "SELECT" || c.tagName === "INPUT");
      if (controls.length < 2) continue;
      const territory = seatInt(controls[0].value);
      const armies = seatInt(controls[1].value);
      if (territory !== null && armies !== null && armies > 0) rows.push({ territory, armies });
    }
    return rows;
  }

  // Offer form shared by a new offer and a counter-offer.
  function buildOfferForm({ fixedTo = null, initialTerms = null, counterId = null, heading }) {
    const terms0 = isObject(initialTerms) ? initialTerms : {};
    const recipients = fixedTo === null ? livingSeats(mySeat) : [fixedTo];
    const recipientSelect = fixedTo === null
      ? selectNode("c-offer-to", "Offer to", recipients.map((n) => ({ value: n, label: seatName(n) })), recipients[0] ?? "")
      : null;
    const kindSelect = selectNode("c-offer-kind", "Kind of pact", [
      { value: "ceasefire", label: "Ceasefire" }, { value: "shared_border", label: "Shared border" },
      { value: "joint_target", label: "Joint target" }, { value: "end_pact", label: "End a pact" },
    ], terms0.kind || "ceasefire");
    const roundsInput = numberInput("c-offer-rounds", intOr(terms0.rounds, 3), "Rounds");
    const visibilitySelect = selectNode("c-offer-secret", "Secret or public", [
      { value: "public", label: "Public" }, { value: "secret", label: "Secret" },
    ], terms0.secret ? "secret" : "public");
    const myStake = numberInput("c-offer-my-stake", amount(terms0.stakes, mySeat), "Your deposit");
    const theirStake = numberInput("c-offer-their-stake", amount(terms0.stakes, fixedTo ?? recipients[0]), "Their deposit");
    const myGift = numberInput("c-offer-my-gift", amount(terms0.sweeteners, mySeat), "Your gift");
    const theirGift = numberInput("c-offer-their-gift", amount(terms0.sweeteners, fixedTo ?? recipients[0]), "Their gift");
    const maxArmies = numberInput("c-offer-max", intOr(terms0.max_armies, 2), "Most armies on a border land");
    const targetSelect = selectNode("c-offer-target", "Target", [], "");
    const pactSelect = selectNode("c-offer-pact", "Pact to end", [], "");
    const bordersBox = el("div", { class: "c-borders", "aria-label": "Border lands" });
    const note = textArea("c-offer-note", "Note (optional)", "Say why, if you like.");
    const summary = el("p", { class: "c-offer-summary", "aria-live": "polite" }, "");
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    const sourcesBox = el("div", { class: "c-sources" });
    const sourcesHelp = el("p", { class: "c-help" }, "Name the lands your deposit and gift come from. At least one army stays in each land.");
    const addSourceBtn = el("button", { type: "button", class: "c-small-btn" }, "Add another land");
    const submitBtn = el("button", { type: "button", class: "primary" }, counterId === null ? "Send offer" : "Send counter-offer");

    function refreshTargetOptions() {
      const to = fixedTo ?? seatInt(recipientSelect && recipientSelect.value);
      const options = livingSeats(mySeat).filter((n) => n !== to).map((n) => ({ value: n, label: seatName(n) }));
      clear(targetSelect);
      for (const option of options) targetSelect.appendChild(el("option", { value: String(option.value) }, option.label));
      if (seatInt(terms0.target) !== null && options.some((o) => o.value === seatInt(terms0.target))) targetSelect.value = String(terms0.target);
    }
    function refreshPactOptions() {
      const to = fixedTo ?? seatInt(recipientSelect && recipientSelect.value);
      const options = Array.from(pactById.values())
        .filter((p) => p.status === "active" && seatInt(p.a) === mySeat || p.status === "active" && seatInt(p.b) === mySeat)
        .filter((p) => to === null || seatInt(p.a) === to || seatInt(p.b) === to)
        .map((p) => ({ value: p.id, label: `Pact ${p.id} with ${seatName(seatInt(p.a) === mySeat ? p.b : p.a)}` }));
      clear(pactSelect);
      for (const option of options) pactSelect.appendChild(el("option", { value: String(option.value) }, option.label));
    }
    function refreshBorders() {
      clear(bordersBox);
      const to = fixedTo ?? seatInt(recipientSelect && recipientSelect.value);
      const lands = territoryList().filter((t) => t.owner === mySeat || t.owner === to);
      for (const land of lands) {
        const label = el("label", { class: "c-border-label" },
          el("input", { type: "checkbox", value: String(land.id) }), ` ${landName(land.id)}`);
        bordersBox.appendChild(label);
      }
    }
    function addSourceRow(territory, armies) {
      sourcesBox.appendChild(sourceRow(territory, armies));
    }
    function readTerms() {
      const to = fixedTo ?? seatInt(recipientSelect && recipientSelect.value);
      const kind = kindSelect.value;
      const terms = { kind, secret: visibilitySelect.value === "secret" };
      if (kind !== "end_pact") {
        terms.rounds = readIntInput(roundsInput, 1);
        const stakes = {}; const sweeteners = {};
        const myS = readIntInput(myStake, 0), theirS = readIntInput(theirStake, 0);
        const myG = readIntInput(myGift, 0), theirG = readIntInput(theirGift, 0);
        if (myS > 0) stakes[mySeat] = myS; if (to !== null && theirS > 0) stakes[to] = theirS;
        if (myG > 0) sweeteners[mySeat] = myG; if (to !== null && theirG > 0) sweeteners[to] = theirG;
        if (Object.keys(stakes).length) terms.stakes = stakes;
        if (Object.keys(sweeteners).length) terms.sweeteners = sweeteners;
      }
      if (kind === "shared_border") {
        terms.max_armies = readIntInput(maxArmies, 1);
        terms.borders = Array.from(bordersBox.querySelectorAll("input[type=checkbox]:checked")).map((c) => seatInt(c.value)).filter((n) => n !== null);
      }
      if (kind === "joint_target") terms.target = seatInt(targetSelect.value);
      if (kind === "end_pact") terms.pact_id = seatInt(pactSelect.value);
      return { terms, to };
    }
    function refresh() {
      const { terms, to } = readTerms();
      summary.textContent = summarySentence(terms, mySeat, to, mySeat);
      const kind = kindSelect.value;
      roundsInput.closest(".c-field").style.display = kind === "end_pact" ? "none" : "";
      for (const input of [myStake, theirStake, myGift, theirGift]) {
        input.closest(".c-field").style.display = kind === "end_pact" ? "none" : "";
      }
      maxArmies.closest(".c-field").style.display = kind === "shared_border" ? "" : "none";
      bordersBox.closest(".c-field").style.display = kind === "shared_border" ? "" : "none";
      targetSelect.closest(".c-field").style.display = kind === "joint_target" ? "" : "none";
      pactSelect.closest(".c-field").style.display = kind === "end_pact" ? "" : "none";
      sourcesBox.closest(".c-field").style.display = kind === "end_pact" ? "none" : "";
      sourcesHelp.style.display = kind === "end_pact" ? "none" : "";
      addSourceBtn.style.display = kind === "end_pact" ? "none" : "";
    }
    async function submit() {
      errorBox.hidden = true; errorBox.textContent = "";
      const { terms, to } = readTerms();
      if (to === null || to === mySeat) { errorBox.hidden = false; errorBox.textContent = "Choose someone else to offer to."; toast("Choose someone else to offer to.", "error"); return; }
      if (terms.kind !== "end_pact" && (!isInt(terms.rounds) || terms.rounds < 1)) { errorBox.hidden = false; errorBox.textContent = "How many rounds? At least 1."; return; }
      if (terms.kind === "shared_border" && (!terms.borders || !terms.borders.length)) { errorBox.hidden = false; errorBox.textContent = "Choose at least one border land."; return; }
      if (terms.kind === "joint_target" && seatInt(terms.target) === null) { errorBox.hidden = false; errorBox.textContent = "Choose a target."; return; }
      if (terms.kind === "end_pact" && seatInt(terms.pact_id) === null) { errorBox.hidden = false; errorBox.textContent = "Choose a pact to end."; return; }
      const sources = terms.kind === "end_pact" ? [] : readSourceRows(sourcesBox);
      if (terms.kind !== "end_pact") {
        const due = readIntInput(myStake, 0) + readIntInput(myGift, 0);
        const total = sources.reduce((sum, s) => sum + s.armies, 0);
        if (total !== due) { errorBox.hidden = false; errorBox.textContent = `Your deposit and gift add up to ${due} armies, but the lands you named give ${total}.`; toast(errorBox.textContent, "error"); return; }
      }
      const text = note.value.trim();
      const action = counterId === null
        ? { type: "offer", to, terms, sources, ...(text ? { text } : {}) }
        : { type: "answer", id: counterId, answer: "counter", terms, sources, ...(text ? { text } : {}) };
      if (await send(action)) {
        if (counterId !== null) waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === counterId));
        composerBlocked = true;
        note.value = "";
        renderComposer();
      }
    }
    refreshTargetOptions();
    refreshPactOptions();
    refreshBorders();
    const due0 = amount(terms0.stakes, mySeat) + amount(terms0.sweeteners, mySeat);
    if (due0 > 0 && myTerritories().length) addSourceRow(myTerritories()[0].id, due0);
    addSourceBtn.addEventListener("click", () => {
      const lands = myTerritories();
      addSourceRow(lands.length ? lands[lands.length - 1].id : 0, 0);
    });
    submitBtn.addEventListener("click", submit);
    for (const node of [kindSelect, visibilitySelect, roundsInput, myStake, theirStake, myGift, theirGift, maxArmies, targetSelect, pactSelect]) {
      node.addEventListener("input", refresh);
      node.addEventListener("change", refresh);
    }
    if (recipientSelect) {
      recipientSelect.addEventListener("change", () => { refreshTargetOptions(); refreshPactOptions(); refreshBorders(); refresh(); });
    }
    const kids = [el("h3", { class: "c-form-head" }, heading)];
    if (recipientSelect) kids.push(fieldRow("Offer to", recipientSelect));
    kids.push(
      fieldRow("Kind of pact", kindSelect),
      fieldRow("Rounds", roundsInput),
      fieldRow("Secret or public", visibilitySelect),
      fieldRow("Your deposit", myStake),
      fieldRow("Their deposit", theirStake),
      fieldRow("Your gift", myGift),
      fieldRow("Their gift", theirGift),
      fieldRow("Most armies on a border land", maxArmies),
      fieldRow("Border lands", bordersBox),
      fieldRow("Target", targetSelect),
      fieldRow("Pact to end", pactSelect),
    );
    kids.push(summary);
    kids.push(el("div", { class: "c-field" },
      el("span", { class: "c-field-label", id: "c-sources-label" }, "Your lands for the deposit and gift"),
      sourcesHelp, sourcesBox, addSourceBtn));
    kids.push(fieldRow("Note (optional)", note));
    kids.push(errorBox, submitBtn);
    refresh();
    return el("form", { class: "c-form c-offer-form", onsubmit: (e) => { e.preventDefault(); submit(); } }, kids);
  }

  function buildMessageForm() {
    const recipient = selectNode("c-msg-to", "Send to", [
      { value: "all", label: "Everyone" },
      ...livingSeats(mySeat).map((n) => ({ value: n, label: seatName(n) })),
    ], "all");
    const text = textArea("c-msg-text", "Message", "Write a message…");
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    const submitBtn = el("button", { type: "button", class: "primary" }, "Send message");
    async function submit() {
      const value = text.value.trim();
      if (!value) { errorBox.hidden = false; errorBox.textContent = "Write something first."; toast("Write something first.", "error"); return; }
      const to = recipient.value === "all" ? "all" : seatInt(recipient.value);
      if (to === null && recipient.value !== "all") { errorBox.hidden = false; errorBox.textContent = "Choose who to send this to."; return; }
      if (await send({ type: "message", to, text: value })) {
        composerBlocked = true;
        text.value = "";
        renderComposer();
      }
    }
    submitBtn.addEventListener("click", submit);
    const form = el("form", { class: "c-form c-message-form", onsubmit: (e) => { e.preventDefault(); submit(); } },
      el("h3", { class: "c-form-head" }, "Write a message"),
      fieldRow("Send to", recipient),
      fieldRow("Message", text),
      errorBox, submitBtn);
    return form;
  }

  function buildReplyCard(entry) {
    const from = seatInt(entry.from);
    const card = el("div", { class: "c-waiting-card", "data-kind": "reply", "data-id": String(entry.id ?? "") },
      el("h3", { class: "c-form-head" }, `Message from ${seatName(from)}`),
      typeof entry.text === "string" && entry.text ? el("p", { class: "c-waiting-text" }, entry.text) : el("p", { class: "c-waiting-text" }, "A message is waiting for your reply."));
    const text = textArea("c-reply-text", "Your reply");
    card.appendChild(fieldRow("Your reply", text));
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    card.appendChild(errorBox);
    const sendBtn = el("button", { type: "button", class: "primary" }, "Send reply");
    const silentBtn = el("button", { type: "button" }, "Say nothing");
    const row = el("div", { class: "c-btn-row" }, sendBtn, silentBtn);
    card.appendChild(row);
    sendBtn.addEventListener("click", async () => {
      const value = text.value.trim();
      if (!value) { errorBox.hidden = false; errorBox.textContent = "Write something, or choose Say nothing."; return; }
      if (await send({ type: "reply", id: entry.id, text: value })) {
        waiting = waiting.filter((w) => !(w.kind === "reply" && w.id === entry.id));
        renderComposer();
      }
    });
    silentBtn.addEventListener("click", async () => {
      if (await send({ type: "reply", id: entry.id, text: null })) {
        waiting = waiting.filter((w) => !(w.kind === "reply" && w.id === entry.id));
        renderComposer();
      }
    });
    return card;
  }

  function buildAnswerCard(entry) {
    const from = seatInt(entry.from);
    const terms = isObject(entry.terms) ? entry.terms : {};
    const card = el("div", { class: "c-waiting-card c-answer-card", "data-kind": "answer", "data-id": String(entry.id ?? "") },
      el("h3", { class: "c-form-head" }, `Offer from ${seatName(from)}`),
      offerCardNode(entry),
      el("p", { class: "c-offer-summary", "aria-live": "polite" }, summarySentence(terms, from, mySeat, mySeat)));
    const due = amount(terms.stakes, mySeat) + amount(terms.sweeteners, mySeat);
    const sourcesBox = el("div", { class: "c-sources" });
    if (terms.kind !== "end_pact" && due > 0) {
      const lands = myTerritories();
      if (lands.length) {
        const row = sourceRow(lands[0].id, due, () => row.remove());
        sourcesBox.appendChild(row);
      }
    }
    const addBtn = el("button", { type: "button", class: "c-small-btn" }, "Add another land");
      addBtn.addEventListener("click", () => {
      const lands = myTerritories();
      sourcesBox.appendChild(sourceRow(lands.length ? lands[lands.length - 1].id : 0, 0));
    });
    if (terms.kind !== "end_pact") {
      card.appendChild(el("div", { class: "c-field" },
        el("span", { class: "c-field-label" }, "Your lands for the deposit and gift"),
        el("p", { class: "c-help" }, `Your deposit and gift add up to ${due} armies. Name the lands they come from.`),
        sourcesBox, addBtn));
    }
    const note = textArea("c-answer-text", "Note (optional)", "Say why, if you like.");
    card.appendChild(fieldRow("Note (optional)", note));
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    card.appendChild(errorBox);
    const acceptBtn = el("button", { type: "button", class: "primary" }, "Accept");
    const refuseBtn = el("button", { type: "button", class: "danger" }, "Refuse");
    const counterBtn = el("button", { type: "button" }, "Counter-offer");
    const row = el("div", { class: "c-btn-row" }, acceptBtn, refuseBtn, counterBtn);
    card.appendChild(row);
    const counterBox = el("div", { class: "c-counter-box", hidden: true });
    card.appendChild(counterBox);
    acceptBtn.addEventListener("click", async () => {
      errorBox.hidden = true;
      const sources = terms.kind === "end_pact" ? [] : readSourceRows(sourcesBox);
      const total = sources.reduce((sum, s) => sum + s.armies, 0);
      if (terms.kind !== "end_pact" && total !== due) {
        errorBox.hidden = false; errorBox.textContent = `Your deposit and gift add up to ${due} armies, but the lands you named give ${total}.`;
        toast(errorBox.textContent, "error"); return;
      }
      const text = note.value.trim();
      if (await send({ type: "answer", id: entry.id, answer: "accept", sources, ...(text ? { text } : {}) })) {
        waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === entry.id));
        renderComposer();
      }
    });
    refuseBtn.addEventListener("click", async () => {
      const text = note.value.trim();
      if (await send({ type: "answer", id: entry.id, answer: "refuse", ...(text ? { text } : {}) })) {
        waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === entry.id));
        renderComposer();
      }
    });
    counterBtn.addEventListener("click", () => {
      clear(counterBox);
      counterBox.hidden = false;
      counterBox.appendChild(buildOfferForm({
        fixedTo: from, initialTerms: terms, counterId: entry.id, heading: "Counter-offer",
      }));
    });
    return card;
  }

  function myTurnNow() {
    if (currentBoard && currentBoard.turn !== undefined) return seatInt(currentBoard.turn) === mySeat;
    if (game.turn && seatInt(game.turn.seat) === mySeat) return true;
    return false;
  }
  function renderComposer() {
    if (destroyed) return;
    clear(composerEl);
    const pending = waiting.filter((w) => w.kind === "reply" || w.kind === "answer");
    if (pending.length) {
      composerEl.appendChild(el("p", { class: "c-waiting-head" }, "Answer these first."));
      for (const entry of pending) {
        composerEl.appendChild(entry.kind === "reply" ? buildReplyCard(entry) : buildAnswerCard(entry));
      }
      return;
    }
    if (composerBlocked) {
      composerEl.appendChild(el("p", { class: "c-status" }, "Waiting for an answer."));
      return;
    }
    if (mySeat === null) {
      composerEl.appendChild(el("p", { class: "c-status" }, "You are watching this game. You cannot write."));
      return;
    }
    if (waiting.some((w) => w.kind === "turn") || myTurnNow() || waiting.length === 0 && !isInt(game.turn && game.turn.seat) && !isInt(currentBoard && currentBoard.turn)) {
      composerEl.appendChild(buildMessageForm());
      composerEl.appendChild(buildOfferForm({ heading: "Make an offer" }));
      return;
    }
    composerEl.appendChild(el("p", { class: "c-status" }, "Not your turn. You can write when it is your turn."));
  }

  function compose(next) {
    if (destroyed) return;
    composerBlocked = false;
    const list = Array.isArray(next) ? next : (next ? [next] : []);
    waiting = [];
    for (const w of list) {
      if (!isObject(w)) continue;
      if (w.kind === "turn") { waiting.push({ kind: "turn", seat: seatInt(w.seat) }); continue; }
      const id = seatInt(w.id);
      const stored = id !== null ? entriesByTalkId.get(id) : null;
      if (w.kind === "reply" || w.kind === "answer") {
        waiting.push(stored ? { ...stored, kind: w.kind, id } : { kind: w.kind, id, from: null, to: mySeat, text: "", terms: null });
      } else if (w.kind === "message" || w.kind === "offer") {
        const entry = stored || w;
        waiting.push({ ...entry, kind: w.kind === "message" ? "reply" : "answer", id: id ?? entry.id });
      }
    }
    // the same question again: nothing is drawn anew, or half-written words would be lost
    const signature = JSON.stringify([waiting.map((w) => [w.kind, w.id, Boolean(w.terms || w.text)]), myTurnNow()]);
    if (signature === composerSignature && composerEl.firstChild) return;
    composerSignature = signature;
    renderComposer();
  }

  // ----- events and streams ---------------------------------------------------
  function flushSummary() {
    if (!pendingTurn.started && !pendingTurn.lines.length) return;
    const round = pendingTurn.round, turnNo = pendingTurn.turn_no, seat = pendingTurn.seat;
    const text = pendingTurn.lines.length
      ? `Round ${round}, turn ${turnNo}: ${pendingTurn.lines.join(" ")}`
      : `Round ${round}, turn ${turnNo}: ${seatName(seat)} played a turn.`;
    pendingTurn = { started: false, turn_no: null, round: null, seat: null, lines: [] };
    appendEntry({ kind: "summary", seat: null, round, turn_no: turnNo, text });
  }
  function noteImportant(e) {
    try {
      if (!important(e)) return;
    } catch { return; }
    let line = "";
    try { line = describe(e, currentBoard ?? { world: game.world, seats: seatSources() }, seatNames()); } catch { line = ""; }
    if (typeof line === "string" && line.trim()) {
      pendingTurn.lines.push(line.trim());
      if (!pendingTurn.started) { pendingTurn.turn_no = e.turn_no ?? pendingTurn.turn_no; pendingTurn.round = e.round ?? pendingTurn.round; pendingTurn.seat = seatInt(e.seat); }
    }
  }
  function rememberTalk(data, kind) {
    const id = seatInt(data.id);
    if (id === null) return;
    entriesByTalkId.set(id, {
      kind, id, from: seatInt(data.from), to: data.to === "all" ? "all" : seatInt(data.to),
      text: typeof data.text === "string" ? data.text : "", terms: isObject(data.terms) ? data.terms : null,
      sources: Array.isArray(data.sources) ? data.sources : null,
      public: data.to === "all",
    });
  }
  function event(e, board) {
    if (destroyed || !isObject(e)) return;
    if (board !== undefined && board !== null) setBoard(board);
    const data = isObject(e.data) ? e.data : {};
    const type = typeof e.type === "string" ? e.type : "";
    if (!type) return;
    if (isInt(e.no)) {
      const key = `${e.no}|${type}|${data.id ?? ""}|${data.pact_id ?? ""}`;
      if (seenEvents.has(key)) return;
      seenEvents.add(key);
    }
    const round = isInt(e.round) ? e.round : currentRound();
    const turnNo = isInt(e.turn_no) ? e.turn_no : null;
    const seat = seatInt(e.seat);
    switch (type) {
      case "turn_started":
        flushSummary();
        pendingTurn = { started: true, turn_no: turnNo, round, seat, lines: [] };
        break;
      case "turn_ended":
      case "round_ended":
        flushSummary();
        break;
      case "game_over":
        flushSummary();
        appendEntry({ kind: "game_over", seat: null, round, turn_no: turnNo, winner: seatInt(data.winner) });
        break;
      case "message":
        rememberTalk(data, "message");
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "message", seat: seatInt(data.from), to: data.to === "all" ? "all" : seatInt(data.to),
          visibility: data.to === "all" ? "Public" : "Private", round, turn_no: turnNo, no: e.no, text: str(data.text) });
        break;
      case "reply": {
        const original = entriesByTalkId.get(seatInt(data.id));
        rememberTalk(data, "reply");
        waiting = waiting.filter((w) => w.id !== seatInt(data.id));
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "reply", seat: seatInt(data.from), to: seatInt(data.to),
          visibility: original && original.public ? "Public" : "Private", round, turn_no: turnNo, no: e.no,
          text: typeof data.text === "string" ? data.text : null });
        renderComposer();
        break;
      }
      case "offer":
        rememberTalk(data, "offer");
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "offer", seat: seatInt(data.from), to: seatInt(data.to), visibility: "Private",
          round, turn_no: turnNo, no: e.no, terms: isObject(data.terms) ? data.terms : {}, text: typeof data.text === "string" ? data.text : "" });
        break;
      case "answer":
        waiting = waiting.filter((w) => w.id !== seatInt(data.id));
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "answer", seat: seatInt(data.from), to: seatInt(data.to), visibility: "Private",
          round, turn_no: turnNo, no: e.no, answer: typeof data.answer === "string" ? data.answer : "",
          text: typeof data.text === "string" ? data.text : "" });
        composerBlocked = false;
        renderComposer();
        break;
      case "talked":
        appendEntry({ kind: "talked", seat: seatInt(data.from), to: seatInt(data.to), visibility: "Private",
          round, turn_no: turnNo, no: e.no });
        break;
      case "pact_signed": {
        const terms = isObject(data.terms) ? data.terms : {};
        const pact = { id: seatInt(data.pact_id), a: seatInt(data.a), b: seatInt(data.b), terms,
          signed_round: round, last_round: isInt(data.last_round) ? data.last_round : (isInt(terms.rounds) && isInt(round) ? round + terms.rounds : null),
          status: "active", broken_by: null };
        if (pact.id !== null) pactById.set(pact.id, pact);
        appendEntry({ kind: "pact_signed", seat: seatInt(data.a), a: pact.a, b: pact.b, terms,
          last_round: pact.last_round, round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_broken": {
        const existing = seatInt(data.pact_id) !== null ? pactById.get(seatInt(data.pact_id)) : null;
        const terms = isObject(data.terms) ? data.terms : (existing && existing.terms) || {};
        if (existing) { existing.status = "broken"; existing.broken_by = seatInt(data.by); }
        appendEntry({ kind: "pact_broken", seat: seatInt(data.by), to: seatInt(data.victim),
          a: seatInt(data.by), b: seatInt(data.victim), terms, why: typeof data.why === "string" ? data.why : "",
          round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_ended": {
        const existing = seatInt(data.pact_id) !== null ? pactById.get(seatInt(data.pact_id)) : null;
        if (existing) { existing.status = "ended"; existing.reason = typeof data.reason === "string" ? data.reason : ""; existing.kept = idList(data.kept); }
        appendEntry({ kind: "pact_ended", seat: null, a: existing ? existing.a : null, b: existing ? existing.b : null,
          why: typeof data.reason === "string" ? data.reason : "", round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_conflict":
        appendEntry({ kind: "pact_conflict", seat, round, turn_no: turnNo, no: e.no });
        break;
      default:
        noteImportant(e);
    }
  }

  function parseStream(p, kind) {
    if (typeof p === "string") return { piece: p, seat: null, turn_no: null, full: false };
    if (!isObject(p)) return null;
    const piece = typeof p.text === "string" ? p.text : (typeof p.piece === "string" ? p.piece : "");
    return { piece, seat: seatInt(p.seat), turn_no: isInt(p.turn_no) ? p.turn_no : null,
      full: p.kind === kind || isInt(p.no) };
  }
  function streamText(p, kind) {
    if (destroyed) return;
    const parsed = parseStream(p, kind);
    if (!parsed || !parsed.piece) return;
    const key = `${kind}|${parsed.seat}|${parsed.turn_no}`;
    let entry = draftByKey.get(key);
    if (entry && !entries.includes(entry)) { draftByKey.delete(key); entry = undefined; }
    if (!entry) {
      entry = { kind: kind === "thinking" ? "thinking" : "live", seat: parsed.seat, turn_no: parsed.turn_no,
        round: currentRound(), text: "" };
      draftByKey.set(key, entry);
      appendEntry(entry);
    }
    entry.text = parsed.full ? parsed.piece : entry.text + parsed.piece;
    if (entry._node) {
      const body = entry._node.querySelector(".c-text");
      if (body) body.textContent = entry.text;
    }
  }
  function text(p) { streamText(p, "text"); }
  function thinking(p) { streamText(p, "thinking"); }
  function diary(p) {
    if (destroyed) return;
    if (typeof p === "string") {
      appendEntry({ kind: "diary", seat: null, round: currentRound(), text: p });
      return;
    }
    if (!isObject(p) || typeof p.text !== "string" || !p.text) return;
    appendEntry({ kind: "diary", seat: seatInt(p.seat), turn_no: isInt(p.turn_no) ? p.turn_no : null,
      round: currentRound(), no: isInt(p.no) ? p.no : undefined, text: p.text });
  }

  function setBoard(board) {
    if (destroyed || !isObject(board)) return;
    currentBoard = board;
    if (Array.isArray(board.seats) && board.seats.length !== tabSeatCount) buildTabs();
    const pacts = board.pacts instanceof Map ? Array.from(board.pacts.values())
      : Array.isArray(board.pacts) ? board.pacts
      : isObject(board.pacts) ? Object.values(board.pacts) : [];
    for (const pact of pacts) {
      if (!isObject(pact)) continue;
      const id = seatInt(pact.id);
      if (id === null) continue;
      const existing = pactById.get(id);
      pactById.set(id, {
        id, a: seatInt(pact.a), b: seatInt(pact.b), terms: isObject(pact.terms) ? pact.terms : {},
        signed_round: isInt(pact.signed_round) ? pact.signed_round : null,
        last_round: isInt(pact.last_round) ? pact.last_round : null,
        status: typeof pact.status === "string" ? pact.status : (existing ? existing.status : "active"),
        broken_by: seatInt(pact.broken_by) ?? (existing ? existing.broken_by : null),
        reason: typeof pact.reason === "string" ? pact.reason : (existing ? existing.reason : ""),
      });
    }
    if (activeTab === "pacts") renderPactsList();
  }
  function setOpen(minds) {
    if (destroyed) return;
    const next = !!minds;
    if (next === mindsOpen) return;
    mindsOpen = next;
    renderList();
    if (following) scrollToBottom();
  }

  buildTabs();
  if (Array.isArray(game.events)) for (const e of game.events) event(e);
  if (Array.isArray(game.pacts)) {
    const saved = currentBoard;
    currentBoard = { ...game };
    setBoard({ pacts: game.pacts });
    currentBoard = saved;
  }
  if (game.you && Array.isArray(game.you.waiting)) compose(game.you.waiting);
  else compose([]);

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    if (root.parentNode) root.remove();
  }
  return { event, text, thinking, diary, setBoard, setOpen, compose, destroy };
}
