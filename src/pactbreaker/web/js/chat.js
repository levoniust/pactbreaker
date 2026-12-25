// chat.js — the reading window: talk, thoughts, pacts, and writing
// messages and offers. See docs/FRONTEND.md (js/chat.js).
// Imports describe/important from board.js and el/clear/toast from ui.js.
// All player or model text goes in with textContent (via el), never as markup.

import { el, clear, toast } from "./ui.js";
import { describe, important } from "./board.js";
import { withNames } from "./words.js";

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
const SUMMARY_TYPES = new Set(["conquered", "pact_signed", "pact_broken", "pact_ended", "eliminated", "black_death", "final_plague"]);
const KIND_SENTENCES = {
  ceasefire: "Neither side may attack the other.",
  shared_border: "Neither side may keep too many armies on the named border lands.",
  joint_target: "Both sides promise to attack the same player. Only attacks after signing count.",
  end_pact: "The named pact ends early and its deposits come back.",
};

export function createChat(container, options) {
  ensureCss();
  const opts = isObject(options) ? options : {};
  const game = isObject(opts.game) ? opts.game : {};
  const api = isObject(opts.api) ? opts.api : null;
  const onSend = typeof opts.onSend === "function" ? opts.onSend : null;
  const speechFn = typeof opts.speech === "function" ? opts.speech : null;

  let destroyed = false;
  let entries = [];
  let seq = 0;
  let seenEvents = new Set();
  let entriesByTalkId = new Map(); // talk id -> {kind, from, to, text, terms, sources, public}
  let pactById = new Map(); // pact id -> {id, a, b, terms, signed_round, last_round, status, broken_by, reason, kept}
  let draftByKey = new Map(); // "text|seat|turn_no" -> entry (live streams)
  let currentBoard = null;
  let mindsOpen = !!(game.you && game.you.minds_open === true);
  let showThoughts = true;
  let activeTab = "all";
  let following = true;
  let unseen = 0;
  let waiting = [];
  let sending = false;
  let pendingTurn = { started: false, turn_no: null, round: null, seat: null, lines: [] };
  let tabSeatCount = -1;
  let composerSignature = "";
  let composerSeatSig = "";
  let offerOpen = false;
  let lastTop = 0;
  let followTries = 0;
  let verifyPending = false;
  let followFrame = 0;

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
    const fallbackMarks = ["●", "◆", "▲", "■", "★", "✦"];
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
        reserved: intOr(currentBoard.reserved && currentBoard.reserved[id], 0),
      }));
    }
    if (Array.isArray(game.territories)) {
      return game.territories.filter(isObject).map((t) => ({
        id: seatInt(t.id), owner: seatInt(t.owner), armies: intOr(t.armies, 0), reserved: intOr(t.reserved, 0),
      })).filter((t) => t.id !== null);
    }
    return [];
  }
  function myTerritories() { return territoryList().filter((t) => t.owner === mySeat); }
  function bestFreeLand() {
    const lands = myTerritories().slice().sort((a, b) => ((b.armies - b.reserved) - (a.armies - a.reserved)) || (a.id - b.id));
    return lands[0] || null;
  }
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
  function worldEdges() {
    const worlds = [currentBoard && currentBoard.world, game.world];
    for (const world of worlds) {
      if (world && Array.isArray(world.edges)) return world.edges;
    }
    return null;
  }

  // ----- plain words for pact terms ----------------------------------------
  function kindLabel(kind) {
    if (kind === "ceasefire") return "Ceasefire";
    if (kind === "shared_border") return "Limit armies on our border";
    if (kind === "joint_target") return "Attack someone together";
    if (kind === "end_pact") return "End a pact";
    return "Pact";
  }
  function promiseSentence(terms, a, b) { return KIND_SENTENCES[isObject(terms) ? terms.kind : ""] || "Both sides promise what the pact says."; }
  function breakSentence(terms) {
    if (isObject(terms) && terms.kind === "end_pact") return "If both sides agree, the deposits come back and nothing is lost.";
    const deposits = isObject(terms) && isObject(terms.stakes) && Object.values(terms.stakes).some((value) => value > 0);
    return deposits ? "If a side breaks it, its deposit goes to the other side, and the break stays on its record."
      : "If a side breaks it, that stays on its record. There is no deposit to lose.";
  }
  // One sentence saying exactly what is being offered.
  function summarySentence(terms, fromSeat, toSeat, perspective) {
    const t = isObject(terms) ? terms : {};
    const from = seatInt(fromSeat), to = seatInt(toSeat), me = seatInt(perspective);
    const other = me === from ? to : from;
    const myDeposit = amount(t.stakes, me), otherDeposit = amount(t.stakes, other);
    const myGift = amount(t.sweeteners, me), otherGift = amount(t.sweeteners, other);
    if (t.kind === "end_pact") {
      return `This ends the pact between ${seatName(from)} and ${seatName(to)} early, and the deposits come back.`;
    }
    const rounds = intOr(t.rounds, 1);
    const roundWord = `${rounds} ${rounds === 1 ? "round" : "rounds"}${t.secret ? " (secret)" : ""}`;
    let main;
    if (t.kind === "shared_border") {
      const borders = idList(t.borders);
      const where = borders.length ? ` (${borders.map(landName).join(", ")})` : "";
      main = `limit armies on the border lands${where} to at most ${armiesWord(intOr(t.max_armies, 1))} for ${roundWord}`;
    } else if (t.kind === "joint_target") {
      const target = seatInt(t.target);
      main = `attack ${target === null ? "someone" : seatName(target)} together for ${roundWord}`;
    } else if (t.kind === "ceasefire") {
      main = `a ceasefire for ${roundWord}`;
    } else {
      main = `a pact for ${roundWord}`;
    }
    let head;
    if (me === from) head = `You offer ${seatName(to)} ${main}`;
    else if (me === to) head = `${seatName(from)} offers you ${main}`;
    else head = `${seatName(from)} offers ${seatName(to)} ${main}`;
    // only what is really on the table is named
    const sentence = (who, one, deposit, gift) => {
      const bits = [];
      if (deposit) bits.push(`${one ? "puts" : "put"} up ${armiesWord(deposit)} as a deposit`);
      if (gift) bits.push(`${one ? "gives" : "give"} ${armiesWord(gift)} as a gift`);
      return bits.length ? ` ${who} ${bits.join(" and ")}.` : "";
    };
    return head + "." + sentence(me === from || me === to ? "You" : seatName(me), !(me === from || me === to), myDeposit, myGift)
      + sentence(other === null ? "They" : seatName(other), other !== null, otherDeposit, otherGift) + " " + breakSentence(t);
  }
  function sideBlock(terms, seat, heading) {
    const deposit = amount(terms && terms.stakes, seat);
    const gift = amount(terms && terms.sweeteners, seat);
    if (!deposit && !gift) return null;
    const kids = [el("p", { class: "c-side-head" }, heading)];
    if (deposit) kids.push(el("p", {}, `Deposit: ${armiesWord(deposit)}`));
    if (gift) kids.push(el("p", {}, `Gift: ${armiesWord(gift)}`));
    return el("div", { class: "c-offer-side" }, kids);
  }
  function offerCardNode(data) {
    const terms = isObject(data.terms) ? data.terms : {};
    const from = seatInt(data.seat ?? data.from), to = seatInt(data.to);
    const meta = [kindLabel(terms.kind)];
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
    ];
    const sides = [sideBlock(terms, from, `${seatName(from)} promise`), sideBlock(terms, to, `${seatName(to)} promise`)].filter(Boolean);
    if (sides.length) children.push(el("div", { class: "c-offer-grid" }, sides));
    children.push(el("p", { class: "c-offer-break" }, breakSentence(terms)));
    if (typeof data.text === "string" && data.text.trim()) {
      const note = el("p", { class: "c-offer-note" }, data.text);
      children.push(note);
      const listen = listenButton(data.text, from, data.no);
      if (listen) children.push(listen);
    }
    return el("div", { class: "c-offer-card" }, children);
  }
  function listenButton(text, seat, no) {
    if (!speechFn || !isInt(no) || typeof text !== "string" || !text) return null;
    const btn = el("button", { type: "button", class: "c-listen", "aria-label": "Listen" }, "Listen");
    btn.addEventListener("click", () => {
      try { speechFn(text, seatInt(seat), no); } catch { toast("Could not play the sound.", "error"); }
    });
    return btn;
  }

  // ----- DOM ---------------------------------------------------------------
  const root = el("section", { class: "c-chat", "aria-label": "Chat" });
  const toolbarEl = el("div", { class: "c-toolbar" });
  const thoughtsSwitch = el("input", { type: "checkbox", class: "c-switch", id: "c-show-thoughts", checked: true, "aria-label": "Show thoughts" });
  thoughtsSwitch.addEventListener("change", () => {
    showThoughts = !!thoughtsSwitch.checked;
    renderList();
    if (following) scrollToBottom();
  });
  toolbarEl.appendChild(el("label", { class: "c-switch-label", for: "c-show-thoughts" }, thoughtsSwitch, "Show thoughts"));
  const tabsNav = el("div", { class: "c-tabs", role: "tablist", "aria-label": "Chat tabs" });
  const bodyWrap = el("div", { class: "c-body" });
  const scrollEl = el("div", { class: "c-scroll", tabindex: "0", role: "log", "aria-label": "Messages" });
  const listEl = el("div", { class: "c-list", id: "c-list" });
  scrollEl.appendChild(listEl);
  const toBottomBtn = el("button", { type: "button", class: "c-to-bottom", hidden: true }, "To the bottom");
  const offerHost = el("div", { class: "c-offer-host", hidden: true });
  bodyWrap.appendChild(scrollEl);
  bodyWrap.appendChild(toBottomBtn);
  bodyWrap.appendChild(offerHost);
  const composerEl = el("div", { class: "c-composer", "aria-label": "Write" });
  toolbarEl.hidden = !mindsOpen; // no switch for something this player cannot see
  root.appendChild(toolbarEl);
  root.appendChild(tabsNav);
  root.appendChild(bodyWrap);
  root.appendChild(composerEl);
  if (container && typeof container.appendChild === "function") container.appendChild(root);

  function activePactCount() {
    let count = 0;
    for (const pact of pactById.values()) if (pact.status === "active") count += 1;
    return count;
  }
  function updatePactsTabLabel() {
    const tab = tabsNav.querySelector('.c-tab[data-tab="pacts"]');
    if (!tab) return;
    const label = `Pacts (${activePactCount()})`;
    tab.textContent = label;
    tab.setAttribute("aria-label", label);
  }
  function measureTabs() {
    if (!tabsNav.firstChild) return;
    tabsNav.classList.remove("c-tabs-compact");
    const gap = 4;
    let total = 0;
    for (const tab of tabsNav.querySelectorAll(".c-tab")) total += tab.offsetWidth + gap;
    if (total > tabsNav.clientWidth * 1.8 && tabsNav.clientWidth > 0) tabsNav.classList.add("c-tabs-compact");
  }
  function buildTabs() {
    const hadFocus = tabsNav.contains(document.activeElement);
    clear(tabsNav);
    const seats = [];
    const seen = new Set();
    for (const s of seatSources()) {
      const n = seatInt(s && s.seat);
      if (n === null || seen.has(n)) continue;
      seen.add(n); seats.push(n);
    }
    tabSeatCount = seats.length;
    if (activeTab.startsWith("seat:") && !seats.includes(Number(activeTab.slice(5)))) activeTab = "all";
    const makeTab = (key, label, playerSeat) => {
      const attrs = {
        type: "button", class: "c-tab" + (playerSeat !== undefined ? " c-player-tab" : ""),
        role: "tab", id: `c-tab-${key}`,
        "aria-selected": activeTab === key ? "true" : "false",
        "aria-controls": "c-list", "data-tab": key, tabindex: activeTab === key ? "0" : "-1",
      };
      if (playerSeat !== undefined) { attrs.title = label; attrs["aria-label"] = label; }
      const kids = playerSeat !== undefined
        ? [el("span", { class: "c-tab-mark", "aria-hidden": "true" }, seatInfo(playerSeat).mark.split(" ")[0]),
           el("span", { class: "c-tab-name" }, label)]
        : [el("span", { class: "c-tab-name" }, label)];
      const btn = el("button", attrs, kids);
      btn.addEventListener("click", () => selectTab(key));
      return btn;
    };
    tabsNav.appendChild(makeTab("all", "All talk"));
    for (const n of seats) tabsNav.appendChild(makeTab(`seat:${n}`, seatName(n), n));
    tabsNav.appendChild(makeTab("pacts", `Pacts (${activePactCount()})`));
    if (hadFocus) tabsNav.querySelector("[aria-selected='true']")?.focus({ preventScroll: true }); // the old button is gone
    measureTabs();
  }
  function selectTab(key) {
    if (destroyed) return;
    activeTab = key;
    const to = composerEl.querySelector("#c-msg-to");
    if (to && (key === "all" || key.startsWith("seat:"))) { // who I read is who I write to; the box below still shows it
      const value = key === "all" ? "all" : key.slice(5);
      if ([...to.options].some((option) => option.value === value)) to.value = value;
    }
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
    selectTab(next.getAttribute("data-tab")); // the focus goes along
  });
  if (typeof ResizeObserver === "function") {
    try { new ResizeObserver(() => measureTabs()).observe(tabsNav); } catch { /* measuring is a nicety */ }
  }

  function scrollToBottom() {
    if (!scrollEl) return;
    scrollEl.scrollTop = scrollEl.scrollHeight;
    following = true;
    lastTop = scrollEl.scrollTop;
    unseen = 0;
    updateToBottom();
    // Lines get their true height only when they come into view, so the end
    // may move once more after layout. Re-check on the next frame.
    if (!verifyPending) {
      verifyPending = true;
      // A delay, not just a frame: entries take a moment to take their true
      // height when they come into view, and the end moves with them.
      setTimeout(() => {
        verifyPending = false;
        if (destroyed || !following) return;
        if (scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight > 2 && followTries < 20) {
          followTries += 1;
          scrollToBottom();
        } else followTries = 0;
      }, 80);
    }
  }
  // Once per frame, however many lines arrive: each scroll makes the browser lay out the whole list.
  function followSoon() {
    if (followFrame) return;
    followFrame = requestAnimationFrame(() => {
      followFrame = 0;
      if (!destroyed && following) scrollToBottom();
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
      el("span", { class: `c-name c-seat-${info.seat}` }, info.name),
    ];
    const metaParts = [];
    const to = entry.to;
    const involvesMe = mySeat !== null && (seatInt(entry.seat) === mySeat || seatInt(to) === mySeat);
    if (to !== undefined && to !== null) {
      if (to === "all") metaParts.push("Everyone");
      else if (entry.visibility === "Private" && involvesMe) {
        const other = seatInt(entry.seat) === mySeat ? seatInt(to) : seatInt(entry.seat);
        metaParts.push(`Private: only you and ${seatName(other)}`);
      } else if (entry.visibility === "Private") {
        metaParts.push(`Private to ${seatName(to)}`);
      } else {
        metaParts.push(`to ${seatName(to)}`);
      }
    }
    if (isInt(entry.round)) metaParts.push(`R${entry.round}`);
    if (metaParts.length) kids.push(el("span", { class: "c-meta" }, metaParts.join(" · ")));
    return el("p", { class: "c-head" }, kids);
  }

  function thoughtMoreButton(node, entry) {
    const existing = node.querySelector(".c-more");
    if (existing) return existing;
    if (!entry.text || entry.text.length <= 180) return null;
    const btn = el("button", { type: "button", class: "c-more" }, "more");
    btn.addEventListener("click", () => {
      const open = node.classList.toggle("c-expanded");
      btn.textContent = open ? "less" : "more";
    });
    node.appendChild(btn);
    return btn;
  }
  function silentText(entry) {
    const names = entry.silent.map(seatName);
    return `${names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0]} did not answer.`;
  }
  function talkedText(entry) {
    const from = seatInt(entry.seat), to = seatInt(entry.to);
    const count = entry.count && entry.count > 1 ? ` (×${entry.count})` : "";
    if (mySeat !== null && (from === mySeat || to === mySeat)) {
      const other = from === mySeat ? to : from;
      return `Private: only you and ${seatName(other)}${count}`;
    }
    return `${seatName(from)} and ${seatName(to)} talk in private${count}`;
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
      case "reply": {
        if (entry.silent) {
          attrs.class += " c-silent"; // no head: the sentence says who
          node = el("article", attrs, el("p", { class: "c-text" }, silentText(entry)));
          break;
        }
        const kids = [headerNode(entry), el("p", { class: "c-text" }, entry.text)];
        const listen = entry.text ? listenButton(entry.text, entry.seat, entry.no) : null;
        if (listen) kids.push(listen);
        node = el("article", attrs, kids);
        break;
      }
      case "live": {
        const kids = [headerNode(entry), el("p", { class: "c-text" }, liveWords(entry.text)), el("p", { class: "c-live-note" }, "writing…")];
        const listen = entry.text ? listenButton(entry.text, entry.seat, entry.no) : null;
        if (listen) kids.push(listen);
        node = el("article", attrs, kids);
        break;
      }
      case "talked":
        node = el("article", attrs, el("p", { class: "c-text" }, talkedText(entry)));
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
        const why = entry.why === "attack" ? " by attacking" :
          entry.why === "joint_target" ? " by not attacking the target" :
          entry.why === "shared_border" ? " by keeping too many armies on a border land" : "";
        node = el("article", attrs, headerNode(entry),
          el("p", { class: "c-text" }, `${seatName(entry.seat)} broke a pact with ${seatName(entry.to)}${why}.`));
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
      case "diary": {
        node = el("article", attrs, headerNode(entry),
          entry.kind === "thinking" ? el("p", { class: "c-thought-label" }, "thinks:") : null,
          el("p", { class: "c-text c-thought-text" }, entry.kind === "diary" ? named(entry.text) : entry.text || ""));
        thoughtMoreButton(node, entry);
        break;
      }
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

  const answeredOffers = new Set(); // the ids of offers that somebody has answered
  function waitingAnswerIds() {
    const ids = new Set();
    for (const w of waiting) if (w.kind === "answer" && isInt(w.id)) ids.add(w.id);
    return ids;
  }
  function matches(entry, tab) {
    if (tab === "pacts") return false;
    if (entry.kind === "offer" && isInt(entry.id) && waitingAnswerIds().has(entry.id)) return false;
    if (tab === "all") {
      if (entry.kind === "diary") return mindsOpen && showThoughts; // the short notes; the long thinking has the player's tab
      return ["message", "reply", "offer", "answer", "talked", "pact_signed", "pact_broken", "pact_ended",
        "pact_conflict", "summary", "game_over", "live"].includes(entry.kind);
    }
    if (tab.startsWith("seat:")) {
      const n = Number(tab.slice(5));
      if (entry.kind === "thinking" || entry.kind === "diary") return entry.seat === n && mindsOpen && showThoughts;
      if (entry.kind === "live") return entry.seat === n;
      if (["message", "reply", "offer", "answer", "talked"].includes(entry.kind)) return entry.silent?.includes(n) || entry.seat === n || seatInt(entry.to) === n;
      if (["pact_signed", "pact_broken", "pact_ended"].includes(entry.kind)) return entry.seat === n || entry.to === n || entry.a === n || entry.b === n;
      if (entry.kind === "pact_conflict") return entry.seat === n;
      return false;
    }
    return false;
  }

  function renderPactsList() {
    clear(listEl);
    const pacts = Array.from(pactById.values()).sort((x, y) => (x.id || 0) - (y.id || 0));
    const pending = entries.filter((e) => e.kind === "offer" && !(isInt(e.id) && (waitingAnswerIds().has(e.id) || answeredOffers.has(e.id))));
    if (!pacts.length && !pending.length) {
      listEl.appendChild(el("p", { class: "c-empty" }, "No pacts yet."));
      return;
    }
    if (pacts.length) {
      listEl.appendChild(el("h3", { class: "c-pacts-head" }, "Pacts"));
      for (const pact of pacts) {
        const terms = isObject(pact.terms) ? pact.terms : {};
        const status = pact.status === "broken" ? `Broken by ${seatName(pact.broken_by)}` :
          pact.status === "ended" ? `Ended${pact.reason ? ` (${pact.reason})` : ""}` :
            pact.status === "void" ? "Void: one of the two was knocked out" : "Active";
        const bits = [
          el("p", { class: "c-pact-title" }, `${seatName(pact.a)} and ${seatName(pact.b)}`),
          el("p", {}, promiseSentence(terms, pact.a, pact.b)),
          el("p", {}, isInt(pact.last_round) ? `Until round ${pact.last_round}` : kindLabel(terms.kind)),
          el("p", {}, `${status} · ${terms.secret ? "Secret" : "Public"}`),
        ];
        listEl.appendChild(el("article", { class: "c-pact", "data-pact-id": String(pact.id ?? "") }, bits));
      }
    }
    if (pending.length) {
      listEl.appendChild(el("h3", { class: "c-pacts-head" }, "Offers"));
      for (const offer of pending) {
        listEl.appendChild(el("article", { class: "c-entry c-offer", "data-kind": "offer" }, headerNode(offer), offerCardNode(offer)));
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
      if (["pact_signed", "pact_broken", "pact_ended", "offer", "answer"].includes(entry.kind)) renderPactsList();
      return;
    }
    if (!matches(entry, activeTab)) return;
    const node = entryNode(entry);
    entry._node = node;
    listEl.appendChild(node);
    if (following) followSoon();
    else { unseen += 1; updateToBottom(); }
  }

  /** Three players who do not answer are one line, not three cards. True when the line before has taken the name. */
  function joinSilence(seat, to, turnNo) {
    const last = entries.at(-1);
    if (!last?.silent || seatInt(last.to) !== to || last.turn_no !== turnNo) return false;
    if (!last.silent.includes(seat)) last.silent.push(seat);
    const words = last._node?.querySelector(".c-text");
    if (words) words.textContent = silentText(last);
    else if (matches(last, activeTab)) { last._node = entryNode(last); listEl.appendChild(last._node); }
    return true;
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
      if (onSend) {
        if (await onSend(action) === false) return false; // refused and explained already: the words stay
      }
      else if (api && typeof api.act === "function") {
        await api.act(game.id ?? game.game_id, action, game.number);
      } else {
        throw new Error("Sending is not connected.");
      }
      if (action.type === "answer") answeredOffers.add(action.id);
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
    for (const btn of offerHost.querySelectorAll("button")) btn.disabled = busy;
  }
  function readIntInput(node, fallback) { return nonNegInt(node && node.value, fallback); }
  function fieldRow(label, input, help) {
    const kids = [el("label", { for: input.id }, label)];
    if (help) kids.push(el("p", { class: "c-help" }, help));
    kids.push(input);
    return el("div", { class: "c-field" }, kids);
  }
  function numberInput(id, value, label) {
    return el("input", { id, type: "number", min: "0", step: "1", value: String(value), "aria-label": label });
  }
  function textArea(id, label, placeholder, rows) {
    return el("textarea", { id, rows: String(rows || 2), "aria-label": label, placeholder: placeholder || "" });
  }
  function selectNode(id, label, options, selected) {
    const node = el("select", { id, "aria-label": label });
    for (const option of options) node.appendChild(el("option", { value: String(option.value) }, option.label));
    if (selected !== undefined && selected !== null) node.value = String(selected);
    return node;
  }
  function radioGroup(name, label, options, selected) {
    const fieldset = el("fieldset", { class: "c-radio-group" }, el("legend", {}, label));
    for (const option of options) {
      const input = el("input", { type: "radio", name, value: String(option.value), ...(String(option.value) === String(selected) ? { checked: true } : {}) });
      const kids = [input, el("span", { class: "c-radio-text" }, option.label)];
      if (option.desc) kids.push(el("span", { class: "c-radio-desc" }, option.desc));
      fieldset.appendChild(el("label", { class: "c-radio-label" }, kids));
    }
    return fieldset;
  }
  function groupValue(group) {
    const checked = group && group.querySelector("input[type=radio]:checked");
    return checked ? checked.value : null;
  }
  function sourceRow(territory, armies) {
    const lands = myTerritories();
    let first;
    if (lands.length) {
      first = selectNode("", "Land for the deposit or gift",
        lands.map((t) => ({ value: t.id, label: `${landName(t.id)} (${armiesWord(t.armies)})` })),
        territory ?? bestFreeLand()?.id ?? lands[0].id);
    } else {
      first = el("input", { type: "number", min: "0", step: "1", value: String(territory ?? 0), "aria-label": "Land number" });
    }
    const input = numberInput("", armies ?? 0, "Armies from this land");
    const remove = el("button", { type: "button", class: "c-small-btn" }, "Remove");
    const row = el("div", { class: "c-source-row" }, first, input, remove);
    remove.addEventListener("click", () => row.remove());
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
  function autoGrow(textarea) {
    if (!textarea || textarea.tagName !== "TEXTAREA") return;
    const charsPerLine = Math.max(10, Math.floor((textarea.clientWidth || 200) / 8));
    let lines = 0;
    for (const part of textarea.value.split("\n")) lines += Math.max(1, Math.ceil(part.length / charsPerLine));
    textarea.rows = Math.min(4, Math.max(1, lines));
  }

  // ----- offer panel (new offer and counter-offer) --------------------------
  function buildOfferForm({ fixedTo = null, firstTo = null, initialTerms = null, counterId = null, heading, onCancel = null }) {
    const terms0 = isObject(initialTerms) ? initialTerms : {};
    const recipients = fixedTo === null ? livingSeats(mySeat) : [fixedTo];
    const chosenTab = activeTab.startsWith("seat:") ? Number(activeTab.slice(5)) : null;
    const firstRecipient = [firstTo, chosenTab].find((n) => recipients.includes(n)) ?? recipients[0]; // chosenTab: the one whose talk is open
    const recipientSelect = fixedTo === null
      ? selectNode("c-offer-to", "Offer to",
          recipients.map((n) => ({ value: n, label: `${seatInfo(n).mark} ${seatName(n)}` })), firstRecipient ?? "")
      : null;
    const kindGroup = radioGroup("c-offer-kind", "2. What kind of pact?", [
      { value: "ceasefire", label: "Ceasefire", desc: KIND_SENTENCES.ceasefire },
      { value: "shared_border", label: "Limit armies on our border", desc: KIND_SENTENCES.shared_border },
      { value: "joint_target", label: "Attack someone together", desc: KIND_SENTENCES.joint_target },
      { value: "end_pact", label: "End a pact", desc: KIND_SENTENCES.end_pact },
    ], terms0.kind || "ceasefire");
    const roundsInput = numberInput("c-offer-rounds", intOr(terms0.rounds, 3), "Rounds");
    const visibilityGroup = radioGroup("c-offer-secret", "4. Public or secret?", [
      { value: "public", label: "Public", desc: "Everyone can see it." },
      { value: "secret", label: "Secret", desc: "Only you and them can see it." },
    ], terms0.secret ? "secret" : "public");
    const myStake = numberInput("c-offer-my-stake", amount(terms0.stakes, mySeat), "Your deposit");
    const theirStake = numberInput("c-offer-their-stake", amount(terms0.stakes, fixedTo ?? recipients[0]), "Their deposit");
    const myGift = numberInput("c-offer-my-gift", amount(terms0.sweeteners, mySeat), "Your gift");
    const theirGift = numberInput("c-offer-their-gift", amount(terms0.sweeteners, fixedTo ?? recipients[0]), "Their gift");
    const maxArmies = numberInput("c-offer-max", intOr(terms0.max_armies, 2), "Most armies on a border land");
    const targetSelect = selectNode("c-offer-target", "Target", [], "");
    const pactSelect = selectNode("c-offer-pact", "Pact to end", [], "");
    const bordersBox = el("div", { class: "c-borders", "aria-label": "Border lands" });
    const note = textArea("c-offer-note", "Note (optional)", "Say why, if you like.", 1);
    const summary = el("p", { class: "c-offer-summary", "aria-live": "polite" }, "");
    const errorBox = el("p", { class: "c-form-error", hidden: true, role: "alert" }, "");
    const sourcesBox = el("div", { class: "c-sources" });
    const addSourceBtn = el("button", { type: "button", class: "c-small-btn" }, "Add another land");
    const submitBtn = el("button", { type: "button", class: "primary" }, counterId === null ? "Send offer" : "Send counter-offer");
    const cancelBtn = el("button", { type: "button" }, "Cancel");
    const details = el("details", { class: "c-deposit-details" },
      el("summary", {}, "Add a deposit or a gift"),
      el("div", { class: "c-deposit-grid" },
        el("div", { class: "c-deposit-side" },
          el("p", { class: "c-side-head" }, "You"),
          fieldRow("Your deposit", myStake), fieldRow("Your gift", myGift)),
        el("div", { class: "c-deposit-side" },
          el("p", { class: "c-side-head" }, "Them"),
          fieldRow("Their deposit", theirStake), fieldRow("Their gift", theirGift))),
      el("div", { class: "c-field" },
        el("span", { class: "c-field-label" }, "Your lands for the deposit and gift"),
        el("p", { class: "c-help" }, "The land with the most free armies is chosen for you. Change it if you like. At least one army stays in each land."),
        sourcesBox, addSourceBtn));
    let sourcesTouched = false;
    sourcesBox.addEventListener("input", () => { sourcesTouched = true; });
    sourcesBox.addEventListener("change", () => { sourcesTouched = true; });

    function currentTo() { return fixedTo ?? (recipientSelect ? seatInt(recipientSelect.value) : null); }
    function refreshTargetOptions() {
      const to = currentTo();
      const chosen = seatInt(targetSelect.value || null); // stays when it still fits
      const options = livingSeats(mySeat).filter((n) => n !== to).map((n) => ({ value: n, label: seatName(n) }));
      clear(targetSelect);
      for (const option of options) targetSelect.appendChild(el("option", { value: String(option.value) }, option.label));
      const wanted = chosen ?? seatInt(terms0.target);
      if (wanted !== null && options.some((o) => o.value === wanted)) targetSelect.value = String(wanted);
    }
    function refreshPactOptions() {
      const to = currentTo();
      const options = Array.from(pactById.values())
        .filter((p) => p.status === "active" && (seatInt(p.a) === mySeat || seatInt(p.b) === mySeat))
        .filter((p) => to === null || seatInt(p.a) === to || seatInt(p.b) === to)
        .map((p) => ({ value: p.id, label: `Pact ${p.id} with ${seatName(seatInt(p.a) === mySeat ? p.b : p.a)}` }));
      clear(pactSelect);
      for (const option of options) pactSelect.appendChild(el("option", { value: String(option.value) }, option.label));
    }
    let ticked = idList(terms0.borders); // all lands ever ticked and not unticked: they stay when they still fit
    bordersBox.addEventListener("change", (event) => {
      const id = seatInt(event.target.value);
      ticked = event.target.checked ? [...ticked, id] : ticked.filter((other) => other !== id);
    });
    function refreshBorders() {
      clear(bordersBox);
      const to = currentTo();
      const edges = worldEdges();
      const all = territoryList();
      const owners = new Map(all.map((t) => [t.id, t.owner]));
      const lands = all.filter((t) => t.owner === mySeat || t.owner === to);
      const between = (one, other) => (owners.get(one) === mySeat && owners.get(other) === to) || (owners.get(one) === to && owners.get(other) === mySeat);
      const borderLands = edges // only where the two of us touch: the server takes no other land
        ? lands.filter((t) => edges.some((edge) => (edge[0] === t.id || edge[1] === t.id) && between(edge[0], edge[1])))
        : lands;
      if (!borderLands.length) bordersBox.appendChild(el("p", { class: "c-help" }, "You two have no common border now."));
      for (const land of borderLands) {
        const input = el("input", { type: "checkbox", value: String(land.id), ...(ticked.includes(land.id) ? { checked: true } : {}) });
        bordersBox.appendChild(el("label", { class: "c-border-label" }, input, ` ${landName(land.id)}`));
      }
    }
    function addSourceRow(territory, armies) { sourcesBox.appendChild(sourceRow(territory, armies)); }
    function readTerms() {
      const to = currentTo();
      const kind = groupValue(kindGroup) || "ceasefire";
      const terms = { kind, secret: groupValue(visibilityGroup) === "secret" };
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
      const kind = terms.kind;
      const show = (node, on) => { if (node) node.style.display = on ? "" : "none"; };
      show(roundsField, kind !== "end_pact");
      show(details, kind !== "end_pact");
      show(maxField, kind === "shared_border");
      show(bordersField, kind === "shared_border");
      show(targetField, kind === "joint_target");
      show(pactField, kind === "end_pact");
      if (kind !== "end_pact") {
        const due = readIntInput(myStake, 0) + readIntInput(myGift, 0);
        const rows = sourcesBox.querySelectorAll(".c-source-row");
        if (due > 0 && !rows.length && myTerritories().length) {
          const best = bestFreeLand();
          if (best) addSourceRow(best.id, due);
        } else if (due > 0 && rows.length === 1 && !sourcesTouched) {
          const input = rows[0].querySelector("input[type='number']");
          if (input && seatInt(input.value) !== due) input.value = String(due);
        }
      }
    }
    function fail(text) { errorBox.hidden = false; errorBox.textContent = text; toast(text, "error"); }
    async function submit() {
      errorBox.hidden = true; errorBox.textContent = "";
      const { terms, to } = readTerms();
      if (to === null || to === mySeat) return fail("Choose someone else to offer to.");
      if (terms.kind !== "end_pact" && (!isInt(terms.rounds) || terms.rounds < 1)) return fail("How many rounds? At least 1.");
      if (terms.kind === "shared_border" && (!terms.borders || !terms.borders.length)) return fail(bordersBox.querySelector("input") ? "Choose at least one border land." : "You two have no common border now. Choose another kind of pact.");
      if (terms.kind === "shared_border" && !(terms.max_armies >= 1)) return fail("How many armies on a border land? At least 1.");
      if (terms.kind === "joint_target" && seatInt(terms.target) === null) return fail("Choose a target.");
      if (terms.kind === "end_pact" && seatInt(terms.pact_id) === null) return fail("Choose a pact to end.");
      const sources = terms.kind === "end_pact" ? [] : readSourceRows(sourcesBox);
      if (terms.kind !== "end_pact") {
        const due = readIntInput(myStake, 0) + readIntInput(myGift, 0);
        const total = sources.reduce((sum, s) => sum + s.armies, 0);
        if (total !== due) return fail(`Your deposit and gift add up to ${due} armies, but the lands you named give ${total}.`);
      }
      const text = note.value.trim();
      const action = counterId === null
        ? { type: "offer", to, terms, sources, ...(text ? { text } : {}) }
        : { type: "answer", id: counterId, answer: "counter", terms, sources, ...(text ? { text } : {}) };
      if (await send(action)) {
        if (counterId !== null) {
          waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === counterId));
          renderComposer();
        } else {
          closeOfferPanel();
        }
      }
    }
    const roundsField = el("div", { class: "c-field" }, el("p", { class: "c-step" }, "3. How many rounds?"), roundsInput);
    const maxField = fieldRow("Most armies on a border land", maxArmies);
    const bordersField = fieldRow("Border lands", bordersBox);
    const targetField = fieldRow("Who should you both attack?", targetSelect);
    const pactField = fieldRow("Pact to end", pactSelect);
    refreshTargetOptions();
    refreshPactOptions();
    refreshBorders();
    addSourceBtn.addEventListener("click", () => {
      const best = bestFreeLand();
      addSourceRow(best ? best.id : 0, 0);
    });
    submitBtn.addEventListener("click", submit);
    cancelBtn.addEventListener("click", () => {
      if (counterId !== null && typeof onCancel === "function") onCancel();
      else closeOfferPanel();
    });
    for (const node of [roundsInput, myStake, theirStake, myGift, theirGift, maxArmies, targetSelect, pactSelect]) {
      node.addEventListener("input", refresh);
      node.addEventListener("change", refresh);
    }
    kindGroup.addEventListener("change", refresh);
    visibilityGroup.addEventListener("change", refresh);
    if (recipientSelect) {
      recipientSelect.addEventListener("change", () => { refreshTargetOptions(); refreshPactOptions(); refreshBorders(); refresh(); });
    }
    const kids = [el("h3", { class: "c-panel-head" }, heading)];
    if (recipientSelect) kids.push(el("div", { class: "c-field" }, el("p", { class: "c-step" }, "1. With whom?"), recipientSelect));
    kids.push(kindGroup);
    kids.push(maxField, bordersField, targetField, pactField);
    kids.push(roundsField);
    kids.push(visibilityGroup);
    kids.push(el("div", { class: "c-field" }, el("p", { class: "c-step" }, "5. Add a deposit or a gift?"), details));
    kids.push(fieldRow("Note (optional)", note));
    kids.push(errorBox);
    kids.push(summary);
    const scrollPart = el("div", { class: "c-panel-scroll" }, kids);
    const form = el("form", { class: "c-form c-offer-form c-offer-panel" + (counterId === null ? " c-offer-panel--overlay" : ""),
      onsubmit: (e) => { e.preventDefault(); submit(); } },
      scrollPart, el("div", { class: "c-panel-footer" }, submitBtn, cancelBtn));
    // Conditional fields belong with step 2, but keep them easy to find.
    refresh();
    return form;
  }

  function openOfferPanel(firstTo = null) {
    if (destroyed) return;
    if (offerOpen) {
      if (firstTo === null) return;
      closeOfferPanel(true);
    }
    offerOpen = true;
    clear(offerHost);
    offerHost.hidden = false;
    bodyWrap.classList.add("c-has-offer");
    root.classList.add("c-offering"); // the offer has the whole chat to itself
    offerHost.appendChild(buildOfferForm({ heading: "Make an offer", firstTo }));
    const first = offerHost.querySelector("select, input");
    if (first) first.focus();
  }
  function closeOfferPanel(silent) {
    if (!offerOpen) return;
    offerOpen = false;
    clear(offerHost);
    offerHost.hidden = true;
    bodyWrap.classList.remove("c-has-offer");
    root.classList.remove("c-offering");
    if (!silent) {
      const btn = composerEl.querySelector(".c-offer-btn");
      if (btn) btn.focus();
    }
  }

  function buildMessageForm() {
    const toAll = talkLeft().toAll > 0;
    const recipient = selectNode("c-msg-to", "Send to", [
      ...(toAll ? [] : [{ value: "", label: "To whom?" }]),
      { value: "all", label: toAll ? "Everyone" : "Everyone: again next turn" },
      ...livingSeats(mySeat).map((n) => ({ value: n, label: `${seatInfo(n).mark} ${seatName(n)}` })),
    ], activeTab.startsWith("seat:") && livingSeats(mySeat).includes(Number(activeTab.slice(5))) ? Number(activeTab.slice(5)) : toAll ? "all" : "");
    if (!toAll) recipient.querySelector("option[value=all]").disabled = true;
    const text = textArea("c-msg-text", "Message", "Write…", 1);
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    const submitBtn = el("button", { type: "button", class: "primary" }, "Send");
    submitBtn.setAttribute("aria-label", "Send message");
    const offerBtn = el("button", { type: "button", class: "c-offer-btn" }, "Offer a pact");
    async function submit() {
      const value = text.value.trim();
      if (!value) { text.focus(); errorBox.hidden = false; errorBox.textContent = "Write something first."; return; }
      const to = recipient.value === "all" ? "all" : seatInt(recipient.value);
      if (to === null && recipient.value !== "all") { errorBox.hidden = false; errorBox.textContent = "Choose who to send this to."; return; }
      if (await send({ type: "message", to, text: value })) {
        const field = composerEl.querySelector("#c-msg-text") || text; // drawn anew while the message was on its way
        if (field.value.trim() === value) field.value = "";
        autoGrow(field);
        field.focus();
      }
    }
    submitBtn.addEventListener("click", submit);
    offerBtn.addEventListener("click", () => openOfferPanel());
    text.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); submit(); }
    });
    text.addEventListener("input", () => { autoGrow(text); errorBox.hidden = true; });
    const form = el("form", { class: "c-form c-message-form c-composer-row", onsubmit: (e) => { e.preventDefault(); submit(); } },
      text, errorBox, recipient, submitBtn, offerBtn);
    autoGrow(text);
    return form;
  }

  function buildReplyCard(entry) {
    const from = seatInt(entry.from);
    const card = el("div", { class: "c-waiting-card", "data-kind": "reply", "data-id": String(entry.id ?? "") },
      el("h3", { class: "c-form-head" }, `Message from ${seatName(from)}`),
      typeof entry.text === "string" && entry.text ? el("p", { class: "c-waiting-text" }, entry.text) : el("p", { class: "c-waiting-text" }, "A message is waiting for your reply."));
    if (typeof entry.text === "string" && entry.text) {
      const listen = listenButton(entry.text, from, entry.no);
      if (listen) card.appendChild(listen);
    }
    const text = textArea("c-reply-text", "Your reply", "", 2);
    card.appendChild(fieldRow("Your reply", text));
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    card.appendChild(errorBox);
    const sendBtn = el("button", { type: "button", class: "primary" }, "Send reply");
    const silentBtn = el("button", { type: "button" }, "Say nothing");
    card.appendChild(el("div", { class: "c-btn-row" }, sendBtn, silentBtn));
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
      el("h3", { class: "c-form-head" },
        "Offer from ",
        el("span", { class: `c-mark c-seat-${from}`, "aria-hidden": "true" }, seatInfo(from).mark),
        ` ${seatName(from)}`),
      el("p", { class: "c-offer-summary", "aria-live": "polite" }, summarySentence(terms, from, mySeat, mySeat)));
    const sideLines = [];
    for (const [seat, isMe] of [[mySeat, true], [from, false]]) {
      const deposit = amount(terms.stakes, seat), gift = amount(terms.sweeteners, seat);
      if (!deposit && !gift) continue;
      const parts = [];
      if (deposit) parts.push(`deposit ${armiesWord(deposit)}`);
      if (gift) parts.push(`gift ${armiesWord(gift)}`);
      sideLines.push(el("p", { class: "c-answer-side" }, `${isMe ? "You" : seatName(seat)}: ${parts.join(", ")}`));
    }
    if (sideLines.length) card.appendChild(el("div", { class: "c-answer-sides" }, sideLines));
    const due = amount(terms.stakes, mySeat) + amount(terms.sweeteners, mySeat);
    const sourcesBox = el("div", { class: "c-sources" });
    if (terms.kind !== "end_pact" && due > 0) {
      if (myTerritories().length) sourcesBox.appendChild(sourceRow(bestFreeLand().id, due));
      card.appendChild(el("div", { class: "c-field" },
        el("span", { class: "c-field-label" }, "Your lands for the deposit and gift"),
        el("p", { class: "c-help" }, `Your deposit and gift add up to ${due} armies. Name the lands they come from.`),
        sourcesBox,
        el("button", { type: "button", class: "c-small-btn" }, "Add another land")));
      card.lastChild.querySelector(".c-small-btn").addEventListener("click", () => {
        const best = bestFreeLand();
        sourcesBox.appendChild(sourceRow(best ? best.id : 0, 0));
      });
    }
    const noteWrap = el("div", { class: "c-field", hidden: true },
      el("span", { class: "c-field-label" }, "Note (optional)"),
      textArea("c-answer-text", "Note (optional)", "Say why, if you like.", 2));
    const noteLink = el("button", { type: "button", class: "c-note-link" }, "Add a note");
    noteLink.addEventListener("click", () => {
      const nowHidden = noteWrap.hidden;
      noteWrap.hidden = !nowHidden;
      noteLink.textContent = nowHidden ? "Hide note" : "Add a note";
      if (nowHidden) noteWrap.querySelector("textarea").focus();
    });
    card.appendChild(noteWrap);
    card.appendChild(noteLink);
    const errorBox = el("p", { class: "c-form-error", hidden: true }, "");
    card.appendChild(errorBox);
    const acceptBtn = el("button", { type: "button", class: "primary" }, "Accept");
    const refuseBtn = el("button", { type: "button", class: "danger" }, "Refuse");
    const counterBtn = el("button", { type: "button" }, "Change it");
    card.appendChild(el("div", { class: "c-btn-row" }, acceptBtn, refuseBtn, counterBtn));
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
      const text = noteWrap.querySelector("textarea").value.trim();
      if (await send({ type: "answer", id: entry.id, answer: "accept", sources, ...(text ? { text } : {}) })) {
        waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === entry.id));
        renderComposer();
      }
    });
    refuseBtn.addEventListener("click", async () => {
      const text = noteWrap.querySelector("textarea").value.trim();
      if (await send({ type: "answer", id: entry.id, answer: "refuse", ...(text ? { text } : {}) })) {
        waiting = waiting.filter((w) => !(w.kind === "answer" && w.id === entry.id));
        renderComposer();
      }
    });
    counterBtn.addEventListener("click", () => {
      clear(counterBox);
      counterBox.hidden = false;
      counterBox.appendChild(buildOfferForm({
        fixedTo: from, initialTerms: terms, counterId: entry.id, heading: "Change the offer",
        onCancel: () => { clear(counterBox); counterBox.hidden = true; },
      }));
    });
    return card;
  }

  function myTurnNow() {
    if (currentBoard && currentBoard.turn !== undefined) return seatInt(currentBoard.turn) === mySeat;
    if (game.turn && seatInt(game.turn.seat) === mySeat) return true;
    return false;
  }
  /** What the rules still let me say in this turn; the server counts too and has the last word. */
  function talkLeft() {
    const mine = pendingTurn.turn_no === null ? [] : entries.filter((entry) => entry.turn_no === pendingTurn.turn_no
      && entry.seat === mySeat && (entry.kind === "message" || entry.kind === "offer"));
    const limit = (value) => (isInt(value) ? value : Infinity);
    return { any: limit(game.settings?.messages_per_turn) - mine.length,
      toAll: limit(game.settings?.public_messages_per_turn) - mine.filter((entry) => entry.to === "all").length };
  }
  const settingUp = () => (currentBoard?.phase || game.phase) === "placement"; // the rules have no talk before round 1
  function canWrite() {
    if (settingUp() || (currentBoard?.phase || game.phase) === "over") return false;
    return waiting.some((w) => w.kind === "turn") || myTurnNow() ||
      (waiting.length === 0 && !isInt(game.turn && game.turn.seat) && !isInt(currentBoard && currentBoard.turn));
  }
  function snapshotComposer() {
    const data = {};
    for (const node of composerEl.querySelectorAll("[id]")) {
      if (node.tagName === "TEXTAREA" || node.tagName === "SELECT") data[node.id] = node.value;
      else if (node.tagName === "INPUT" && node.type !== "radio" && node.type !== "checkbox") data[node.id] = node.value;
    }
    return data;
  }
  function seatSignature() {
    return JSON.stringify([currentBoard?.phase === "over", settingUp(), seatSources().map((s) => [seatInt(s && s.seat), s && s.name, s && s.alive !== false])]);
  }
  let ended = false;
  /** The seat was given away: nothing written here could be sent any more. */
  function end() {
    if (destroyed || ended) return;
    ended = true;
    waiting = [];
    closeOfferPanel(true);
    renderComposer();
  }

  function renderComposer() {
    if (destroyed) return;
    composerSeatSig = seatSignature();
    const saved = snapshotComposer();
    const focused = document.activeElement;
    const focusSaved = focused && composerEl.contains(focused) && typeof focused.id === "string" && focused.id
      ? { id: focused.id, start: typeof focused.selectionStart === "number" ? focused.selectionStart : null,
          end: typeof focused.selectionEnd === "number" ? focused.selectionEnd : null } : null;
    clear(composerEl);
    if (ended) {
      composerEl.appendChild(el("p", { class: "c-status" }, "You no longer have access to this game."));
      return;
    }
    const pending = waiting.filter((w) => w.kind === "reply" || w.kind === "answer");
    if (pending.length) {
      composerEl.appendChild(el("p", { class: "c-waiting-head" }, "Answer these first."));
      for (const entry of pending) composerEl.appendChild(entry.kind === "reply" ? buildReplyCard(entry) : buildAnswerCard(entry));
    } else if (mySeat === null) {
      composerEl.appendChild(el("p", { class: "c-status" }, "You are watching this game. You cannot write."));
    } else if (canWrite() && talkLeft().any <= 0) {
      composerEl.appendChild(el("p", { class: "c-status" }, game.settings.messages_per_turn > 0
        ? "You have said all you can in this turn. You can write again in your next one." : "There is no talk in this game."));
    } else if (canWrite()) {
      composerEl.appendChild(buildMessageForm());
    } else {
      composerEl.appendChild(el("p", { class: "c-status" }, currentBoard?.phase === "over" ? "The game is over." : settingUp() ? "Talking starts with your first turn." : "Not your turn. You can write when it is your turn."));
    }
    for (const [id, value] of Object.entries(saved)) {
      if (!id) continue; // a field without a name cannot be found again
      const node = composerEl.querySelector(`#${CSS.escape(id)}`);
      if (node?.tagName === "SELECT" && ![...node.options].some((option) => option.value === value && !option.disabled)) continue;
      if (node && node.value !== value) { node.value = value; autoGrow(node); }
    }
    const msg = composerEl.querySelector("#c-msg-text");
    if (msg) autoGrow(msg);
    if (focusSaved) {
      const node = composerEl.querySelector(`#${CSS.escape(focusSaved.id)}`);
      if (node) {
        try {
          node.focus();
          if (focusSaved.start !== null && typeof node.setSelectionRange === "function") {
            node.setSelectionRange(focusSaved.start, Math.max(focusSaved.start, focusSaved.end ?? focusSaved.start));
          }
        } catch { /* focus is a courtesy, never a reason to fail */ }
      }
    }
    renderList();
  }

  function compose(next) {
    if (destroyed) return;
    const list = Array.isArray(next) ? next : (next ? [next] : []);
    const parsed = [];
    for (const w of list) {
      if (!isObject(w)) continue;
      if (w.kind === "turn") { parsed.push({ kind: "turn", seat: seatInt(w.seat) }); continue; }
      const id = seatInt(w.id);
      const stored = id !== null ? entriesByTalkId.get(id) : null;
      if (w.kind === "reply" || w.kind === "answer") {
        parsed.push(stored ? { ...stored, kind: w.kind, id } : { kind: w.kind, id, from: null, to: mySeat, text: "", terms: null });
      } else if (w.kind === "message" || w.kind === "offer") {
        const entry = stored || w;
        parsed.push({ ...entry, kind: w.kind === "message" ? "reply" : "answer", id: id ?? entry.id });
      }
    }
    waiting = parsed;
    if (offerOpen && (waiting.some((w) => w.kind === "reply" || w.kind === "answer") || mySeat === null || !canWrite())) closeOfferPanel(true);
    // the same question again: nothing is drawn anew, or half-written words would be lost
    const category = waiting.some((w) => w.kind === "reply" || w.kind === "answer") ? "waiting"
      : mySeat === null ? "watch" : canWrite() ? "write" : "noturn";
    const signature = JSON.stringify([waiting.map((w) => [w.kind, w.id]), category]);
    if (signature === composerSignature && composerEl.firstChild) return;
    composerSignature = signature;
    renderComposer();
  }

  // ----- events and streams ---------------------------------------------------
  function flushSummary() {
    if (!pendingTurn.started && !pendingTurn.lines.length) return;
    const { round, turn_no: turnNo, seat } = pendingTurn;
    if (pendingTurn.lines.length) {
      const head = isInt(turnNo) ? `Round ${round}, turn ${turnNo}:` : `Round ${round}:`;
      appendEntry({ kind: "summary", seat: null, round, turn_no: turnNo, text: `${head} ${pendingTurn.lines.join(" ")}` });
    }
    pendingTurn = { started: false, turn_no: null, round: null, seat: null, lines: [] };
  }
  function noteImportant(e) {
    if (!SUMMARY_TYPES.has(e.type)) return;
    try { if (!important(e) && !["pact_ended", "eliminated", "black_death", "final_plague"].includes(e.type)) return; }
    catch { return; }
    let line = "";
    try { line = describe(e, currentBoard ?? { world: game.world, seats: seatSources() }, seatNames()); } catch { line = ""; }
    if (typeof line === "string" && line.trim()) {
      line = line.trim();
      const land = e.type === "conquered" ? landName(e.data?.to) : "";
      if (land && line.includes(land)) { // several lands taken from the same player in a row: one sentence
        const pair = `${e.seat}|${e.data.previous_owner ?? "empty"}`;
        const run = pendingTurn.run;
        if (run?.pair === pair) {
          if (!run.lands.includes(land)) run.lands.push(land);
          const names = [...run.lands];
          const last = names.pop();
          pendingTurn.lines[pendingTurn.lines.length - 1] = run.before + (names.length ? `${names.join(", ")} and ${last}` : last) + run.after;
          return;
        }
        const at = line.indexOf(land, line.indexOf(" took ") + 1);
        pendingTurn.run = { pair, lands: [land], before: line.slice(0, at), after: line.slice(at + land.length) };
      } else {
        pendingTurn.run = null;
      }
      pendingTurn.lines.push(line);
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
    if (SUMMARY_TYPES.has(type)) noteImportant(e);
    switch (type) {
      case "turn_started":
        flushSummary();
        pendingTurn = { started: true, turn_no: turnNo, round, seat, lines: [] };
        break;
      case "turn_ended":
        if (offerOpen && seatInt(e.seat) === mySeat) {
          closeOfferPanel(true); // what it lists belongs to the turn that is over
          toast("Your turn is over. The offer was not sent.", "info");
        }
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
          visibility: data.to === "all" ? "Public" : "Private", round, turn_no: turnNo, no: e.no, id: seatInt(data.id), text: str(data.text) });
        if (mySeat !== null && seatInt(data.from) === mySeat) renderComposer(); // one message less to say
        break;
      case "reply": {
        const original = entriesByTalkId.get(seatInt(data.id));
        rememberTalk(data, "reply");
        // a public message waits for everybody with the same number: only my own answer takes my card away
        if (seatInt(data.from) === mySeat) waiting = waiting.filter((w) => w.id !== seatInt(data.id));
        dropLiveDrafts(data.from, turnNo);
        const words = typeof data.text === "string" && data.text ? data.text : null;
        if (words || !joinSilence(seatInt(data.from), seatInt(data.to), turnNo)) {
          appendEntry({ kind: "reply", seat: seatInt(data.from), to: seatInt(data.to), id: seatInt(data.id),
            visibility: original && original.public ? "Public" : "Private", round, turn_no: turnNo, no: e.no,
            text: words, silent: words ? null : [seatInt(data.from)] });
        }
        renderComposer();
        break;
      }
      case "offer":
        rememberTalk(data, "offer");
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "offer", seat: seatInt(data.from), to: seatInt(data.to), visibility: "Private",
          round, turn_no: turnNo, no: e.no, id: seatInt(data.id), terms: isObject(data.terms) ? data.terms : {}, text: typeof data.text === "string" ? data.text : "" });
        break;
      case "answer":
        if (seatInt(data.id) !== null) answeredOffers.add(seatInt(data.id));
        waiting = waiting.filter((w) => w.id !== seatInt(data.id));
        dropLiveDrafts(data.from, turnNo);
        appendEntry({ kind: "answer", seat: seatInt(data.from), to: seatInt(data.to), visibility: "Private",
          round, turn_no: turnNo, no: e.no, answer: typeof data.answer === "string" ? data.answer : "",
          text: typeof data.text === "string" ? data.text : "" });
        renderComposer();
        break;
      case "talked": {
        const from = seatInt(data.from), to = seatInt(data.to);
        if (mySeat !== null && (from === mySeat || to === mySeat)) break; // I see the words themselves
        const last = entries[entries.length - 1];
        if (last && last.kind === "talked" && ((last.seat === from && seatInt(last.to) === to) || (last.seat === to && seatInt(last.to) === from))) {
          last.count = (last.count || 1) + 1;
          const body = last._node && last._node.querySelector(".c-text");
          if (body) body.textContent = talkedText(last);
          return;
        }
        appendEntry({ kind: "talked", seat: from, to, visibility: "Private", round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_signed": {
        const terms = isObject(data.terms) ? data.terms : {};
        const pact = { id: seatInt(data.pact_id), a: seatInt(data.a), b: seatInt(data.b), terms,
          signed_round: round, last_round: isInt(data.last_round) ? data.last_round : (isInt(terms.rounds) && isInt(round) ? round + terms.rounds : null),
          status: "active", broken_by: null };
        if (pact.id !== null) pactById.set(pact.id, pact);
        updatePactsTabLabel();
        appendEntry({ kind: "pact_signed", seat: seatInt(data.a), a: pact.a, b: pact.b, terms,
          last_round: pact.last_round, round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_broken": {
        const existing = seatInt(data.pact_id) !== null ? pactById.get(seatInt(data.pact_id)) : null;
        const terms = isObject(data.terms) ? data.terms : (existing && existing.terms) || {};
        if (existing) { existing.status = "broken"; existing.broken_by = seatInt(data.by); }
        updatePactsTabLabel();
        appendEntry({ kind: "pact_broken", seat: seatInt(data.by), to: seatInt(data.victim),
          a: seatInt(data.by), b: seatInt(data.victim), terms, why: typeof data.why === "string" ? data.why : "",
          round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_ended": {
        const existing = seatInt(data.pact_id) !== null ? pactById.get(seatInt(data.pact_id)) : null;
        if (existing) { existing.status = "ended"; existing.reason = typeof data.reason === "string" ? data.reason : ""; existing.kept = idList(data.kept); }
        updatePactsTabLabel();
        appendEntry({ kind: "pact_ended", seat: null, a: existing ? existing.a : null, b: existing ? existing.b : null,
          why: typeof data.reason === "string" ? data.reason : "", round, turn_no: turnNo, no: e.no });
        break;
      }
      case "pact_conflict":
        appendEntry({ kind: "pact_conflict", seat, round, turn_no: turnNo, no: e.no });
        break;
      default:
        break;
    }
  }

  function parseStream(p, kind) {
    if (typeof p === "string") return { piece: p, seat: null, turn_no: null, full: false };
    if (!isObject(p)) return null;
    const piece = typeof p.text === "string" ? p.text : (typeof p.piece === "string" ? p.piece : "");
    return { piece, seat: seatInt(p.seat), turn_no: isInt(p.turn_no) ? p.turn_no : null,
      full: p.kind === kind || isInt(p.no) };
  }
  /** Models note numbers ("seat 0", "territory 9"); a reader knows the names. */
  function named(text) {
    const world = currentBoard?.world || game.world;
    return withNames(text, world?.territories, seatNames().map((name, seat) => ({ seat, name })));
  }
  /** A model writes its answer as data; a reader wants only the words in it, also while they are half written. */
  function liveWords(raw) {
    const text = String(raw || "");
    if (!text.trimStart().startsWith("{") && !text.includes('"diary"')) return text;
    const words = [];
    for (const [, part] of text.matchAll(/"(?:diary|text)"\s*:\s*"((?:[^"\\]|\\.)*)/g)) {
      try { words.push(JSON.parse(`"${part}"`)); } catch { words.push(part.replace(/\\./g, " ")); }
    }
    return words.join("\n");
  }
  function streamText(p, kind) {
    if (destroyed) return;
    const parsed = parseStream(p, kind);
    if (!parsed || !parsed.piece) return;
    const key = `${kind}|${parsed.seat}|${parsed.turn_no}`;
    let entry = draftByKey.get(key);
    if (entry && !entries.includes(entry)) { draftByKey.delete(key); entry = undefined; }
    if (entry?.finished) { // a player thinks several times in one turn: each time is an entry of its own
      if (parsed.full && entries.some((other) => other.finished && other.kind === entry.kind && other.seat === parsed.seat
        && other.turn_no === parsed.turn_no && other.text === parsed.piece)) return; // told a second time
      entry = undefined;
    }
    if (!entry) {
      entry = { kind: kind === "thinking" ? "thinking" : "live", seat: parsed.seat, turn_no: parsed.turn_no,
        round: currentRound(), text: "" };
      draftByKey.set(key, entry);
      appendEntry(entry);
    }
    entry.text = parsed.full ? parsed.piece : entry.text + parsed.piece;
    if (parsed.full && kind === "thinking") entry.finished = true;
    if (entry._node) {
      const body = entry._node.querySelector(".c-text");
      if (body) body.textContent = entry.kind === "live" ? liveWords(entry.text) : entry.text;
      if (entry.kind === "thinking") thoughtMoreButton(entry._node, entry);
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
    else updatePactsTabLabel();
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
    if (pacts.length) updatePactsTabLabel();
    if (activeTab === "pacts") renderPactsList();
    // A player died or a name changed: the composer recipient list must follow.
    if (composerEl.firstChild && seatSignature() !== composerSeatSig) renderComposer();
  }
  function setOpen(minds) {
    if (destroyed) return;
    const next = !!minds;
    if (next === mindsOpen) return;
    mindsOpen = next;
    toolbarEl.hidden = !mindsOpen;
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
    if (followFrame) cancelAnimationFrame(followFrame);
    if (root.parentNode) root.remove();
  }
  return { event, text, thinking, diary, setBoard, setOpen, compose, end, destroy, offerTo: openOfferPanel };
}
