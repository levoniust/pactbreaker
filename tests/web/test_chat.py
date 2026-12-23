"""Tests for the web chat (js/chat.js, css/chat.css).

Headless Chromium against the real server, at 1280x800, 820x1180 and
390x844. The real chat.js and chat.css are served; ui.js, board.js and
main.js are tiny stand-ins in the test's temporary web folder (the real
board.js and game.js are other parts' work). The test page feeds chat.js
with the real events of a bot game and with made-up streams of text
pieces, thoughts, diaries and waiting talk.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

from pactbreaker import server as srv

SIZES = [(1280, 800), (820, 1180), (390, 844)]

UI_STANDIN = """
const NS = "http://www.w3.org/2000/svg";
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined) continue;
    if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "class") node.className = v;
    else if (k === "dataset" && typeof v === "object") for (const [n, i] of Object.entries(v)) node.dataset[n] = String(i);
    else if (k === "text") node.textContent = String(v);
    else if (k === "checked" || k === "disabled" || k === "hidden") node[k] = !!v;
    else if (k === "value") { /* set after children */ }
    else node.setAttribute(k, v);
  }
  const add = (c) => {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) { c.forEach(add); return; }
    node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  };
  children.forEach(add);
  if (props && props.value !== null && props.value !== undefined) node.value = props.value;
  return node;
}
export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined) continue;
    if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c === null || c === undefined) continue;
    node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  }
  return node;
}
export function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
export function toast(text, kind = "info") {
  const box = document.getElementById("toasts");
  if (box) { const p = document.createElement("p"); p.textContent = text + ":" + kind; box.appendChild(p); }
}
export function dialog() { return Promise.resolve(null); }
export function confirmDialog() { return Promise.resolve(false); }
export function field({ label, input }) { return input; }
export const store = { get(k, f) { try { const v = localStorage.getItem(k); return v === null ? f : JSON.parse(v); } catch { return f; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
  remove(k) { try { localStorage.removeItem(k); } catch {} } };
export function duration(s) { return s + " seconds"; }
"""

BOARD_STANDIN = """
// tiny stand-in for js/board.js (contract: docs/FRONTEND.md), for chat tests only
export function important(e) {
  return ["conquered", "pact_signed", "pact_broken", "eliminated", "black_death",
    "final_plague", "game_over", "offer", "message"].includes(e && e.type);
}
export function describe(e, board, names) {
  const name = (s) => (Array.isArray(names) && names[Number(s)]) || ("Player " + (Number(s) + 1));
  const d = (e && e.data) || {};
  switch (e && e.type) {
    case "conquered": return name(d.attacker) + " took land " + d.to + " from " + name(d.previous_owner) + ".";
    case "pact_signed": return name(d.a) + " and " + name(d.b) + " signed a pact.";
    case "pact_broken": return name(d.by) + " broke a pact.";
    case "eliminated": return name(d.seat) + " was eliminated.";
    case "black_death": return "The Black Death took armies from " + name(d.seat) + ".";
    case "final_plague": return "The Final Plague struck.";
    case "game_over": return name(d.winner) + " won.";
    default: return "";
  }
}
"""

MAIN_STANDIN = """
import { createChat } from "./chat.js";
const game = {
  id: "test-game", number: 7,
  you: { seat: 0, role: "seat", waiting: [{ seat: 0, kind: "turn" }] },
  seats: [
    { seat: 0, name: "Ada", kind: "person" },
    { seat: 1, name: "Bea", kind: "bot" },
    { seat: 2, name: "Cy", kind: "bot" },
  ],
  players: [
    { seat: 0, name: "Ada", alive: true },
    { seat: 1, name: "Bea", alive: true },
    { seat: 2, name: "Cy", alive: true },
  ],
  world: { territories: [
    { id: 0, name: "Rebgan" }, { id: 1, name: "Marlow" },
    { id: 2, name: "Ossary" }, { id: 3, name: "Fen" },
  ] },
  turn: { seat: 0, phase: "ATTACK", round: 2, turn_no: 6 },
  events: [],
};
window.__game = game;
window.__sent = [];
window.__chat = createChat(document.getElementById("app"), {
  game, api: {},
  onSend: async (action) => { window.__sent.push(action); return {}; },
});
window.__board = null;
window.__feed = (events) => { for (const e of events) window.__chat.event(e, window.__board); };
window.__setBoard = (board) => { window.__board = board; window.__chat.setBoard(board); };
"""

INDEX_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pactbreaker chat test</title>
<link rel="stylesheet" href="css/base.css"></head>
<body>
<div id="app"></div>
<div id="toasts" aria-live="polite"></div>
<script type="module" src="js/main.js"></script>
</body>
</html>
"""


class Site:
    def __init__(self, base, admin_token, browser):
        self.base = base
        self.admin = admin_token
        self._browser = browser
        self.errors = []
        self._contexts = []

    def new_page(self, viewport=(1280, 800)):
        context = self._browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
        self._contexts.append(context)
        page = context.new_page()
        self.errors = []
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.goto(self.base + "/")
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_selector(".c-chat")
        return page

    def close(self):
        for context in self._contexts:
            try:
                context.close()
            except Exception:
                pass


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture
def site(tmp_path, browser):
    src_web = os.path.join(os.path.dirname(srv.__file__), "web")
    web = tmp_path / "web"
    (web / "js").mkdir(parents=True)
    (web / "css").mkdir()
    shutil.copy(os.path.join(src_web, "js", "chat.js"), web / "js" / "chat.js")
    shutil.copy(os.path.join(src_web, "css", "chat.css"), web / "css" / "chat.css")
    shutil.copy(os.path.join(src_web, "css", "base.css"), web / "css" / "base.css")
    (web / "js" / "ui.js").write_text(UI_STANDIN, encoding="utf-8")
    (web / "js" / "board.js").write_text(BOARD_STANDIN, encoding="utf-8")
    (web / "js" / "main.js").write_text(MAIN_STANDIN, encoding="utf-8")
    (web / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(web))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    fixture = Site(f"http://127.0.0.1:{httpd.server_address[1]}", httpd.admin_token, browser)
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


BOARD = {
    "seats": [
        {"seat": 0, "name": "Ada", "alive": True, "mark": "● A"},
        {"seat": 1, "name": "Bea", "alive": True, "mark": "◆ B"},
        {"seat": 2, "name": "Cy", "alive": True, "mark": "▲ C"},
    ],
    "owner": [0, 1, 0, 2],
    "armies": [5, 4, 3, 2],
    "reserved": [0, 0, 0, 0],
    "round": 2,
    "turn": 0,
    "phase": "ATTACK",
    "pacts": [],
    "world": {"territories": [
        {"id": 0, "name": "Rebgan"}, {"id": 1, "name": "Marlow"},
        {"id": 2, "name": "Ossary"}, {"id": 3, "name": "Fen"},
    ]},
}


def event(no, type_, data, seat=0, round_=2, turn_no=6):
    return {"no": no, "round": round_, "turn_no": turn_no, "seat": seat, "type": type_, "visible_to": None, "data": data}


def feed(page, events):
    page.evaluate("(events) => window.__feed(events)", events)


def set_board(page, board=BOARD):
    page.evaluate("(board) => window.__setBoard(board)", board)


def sent(page):
    return page.evaluate("() => window.__sent")


def test_chat_renders_public_private_and_round(site):
    page = site.new_page()
    assert page.locator("link[href$='chat.css']").count() == 1
    assert page.locator(".c-tab").count() == 5  # All talk, 3 players, Pacts
    feed(page, [
        event(1, "turn_started", {"armies_due": 5}, seat=0),
        event(2, "message", {"id": 1, "from": 1, "to": "all", "text": "<b>hello</b> everyone"}, seat=1),
        event(3, "message", {"id": 2, "from": 1, "to": 0, "text": "secret plan"}, seat=1),
        event(4, "talked", {"from": 1, "to": 0}, seat=1),
        event(5, "reply", {"id": 2, "from": 0, "to": 1, "text": "sounds good"}, seat=0),
    ])
    entries = page.locator(".c-list .c-entry")
    assert entries.count() == 4
    first = entries.first.text_content()
    assert "Bea" in first and "to Everyone" in first and "Public" in first and "Round 2" in first
    assert "<b>hello</b> everyone" in first
    assert page.locator(".c-list b").count() == 0  # text only, never markup
    assert "◆ B" in first  # mark, not colour alone
    assert "Private" in entries.nth(1).text_content()
    assert "talking privately" in entries.nth(2).text_content()
    # Player tab: only Bea's and Ada's talk with Bea.
    page.locator(".c-tab[data-tab='seat:1']").click()
    assert page.locator(".c-list .c-entry").count() == 4
    page.locator(".c-tab[data-tab='seat:2']").click()
    assert page.locator(".c-list .c-entry").count() == 0
    assert not site.errors, site.errors


def test_streams_join_and_thoughts_need_open_minds(site):
    page = site.new_page()
    page.evaluate("""() => {
      window.__chat.text({seat: 1, turn_no: 6, text: "Hel"});
      window.__chat.text({seat: 1, turn_no: 6, text: "lo there"});
      window.__chat.thinking({seat: 1, turn_no: 6, text: "thinking piece"});
      window.__chat.diary({seat: 1, turn_no: 6, text: "dear diary"});
    }""")
    assert "Hello there" in page.locator(".c-list").text_content()
    assert page.locator(".c-thought").count() == 0  # minds closed
    page.locator(".c-tab[data-tab='seat:1']").click()
    assert "thinking piece" not in page.locator(".c-list").text_content()
    page.evaluate("() => window.__chat.setOpen(true)")
    assert "thinking piece" in page.locator(".c-list").text_content()
    assert "dear diary" in page.locator(".c-list").text_content()
    # The real message event replaces the streamed draft.
    feed(page, [event(9, "message", {"id": 9, "from": 1, "to": "all", "text": "Hello there"}, seat=1)])
    assert page.locator(".c-list .c-entry").count() == 3
    assert not site.errors, site.errors


def test_turn_summary_and_pacts_tab(site):
    page = site.new_page()
    feed(page, [
        event(1, "turn_started", {"armies_due": 5}, seat=1),
        event(2, "conquered", {"from": 1, "to": 2, "armies": 2, "previous_owner": 0, "attacker": 1}, seat=1),
        event(3, "turn_ended", {"idle": False}, seat=1),
        event(4, "pact_signed", {"pact_id": 0, "a": 0, "b": 1, "terms": {
            "kind": "ceasefire", "rounds": 3, "secret": False,
            "stakes": {"0": 2, "1": 4}, "sweeteners": {"0": 1, "1": 0}}}, seat=0),
        event(5, "pact_broken", {"pact_id": 0, "by": 1, "victim": 0,
            "terms": {"kind": "ceasefire", "rounds": 3, "secret": False}, "why": "attack"}, seat=1),
    ])
    assert page.locator(".c-summary").count() == 1
    assert "Bea took land 2 from Ada." in page.locator(".c-summary").text_content()
    page.locator(".c-tab[data-tab='pacts']").click()
    pact = page.locator(".c-pact").first.text_content()
    assert "Ada and Bea" in pact and "Until round 5" in pact and "Broken by Bea" in pact
    assert not site.errors, site.errors


def test_waiting_offer_card_and_accept(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                  "stakes": {"1": 4, "0": 2}, "sweeteners": {"0": 1, "1": 0}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    card = page.locator(".c-answer-card")
    assert card.count() == 1
    assert "Bea promise" in card.text_content() and "Ada promise" in card.text_content()
    assert "Deposit: 4 armies" in card.text_content() and "Gift: 1 army" in card.text_content()
    assert "Secret" in card.text_content()
    summary = card.locator(".c-offer-summary").text_content()
    assert "break" in summary and summary.endswith(".")
    card.get_by_role("button", name="Accept").click()
    actions = sent(page)
    assert len(actions) == 1
    assert actions[0]["type"] == "answer" and actions[0]["id"] == 42 and actions[0]["answer"] == "accept"
    assert sum(s["armies"] for s in actions[0]["sources"]) == 3  # deposit 2 + gift 1
    assert not site.errors, site.errors


def test_waiting_offer_refuse(site):
    page = site.new_page()
    feed(page, [event(4, "offer", {"id": 7, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                  "stakes": {}, "sweeteners": {}}, "text": None}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 7}])")
    page.locator(".c-answer-card").get_by_role("button", name="Refuse").click()
    actions = sent(page)
    assert actions[0]["answer"] == "refuse" and actions[0]["id"] == 7
    assert not site.errors, site.errors


def test_waiting_reply_and_say_nothing(site):
    page = site.new_page()
    feed(page, [event(3, "message", {"id": 9, "from": 1, "to": 0, "text": "Hello Ada"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'reply', id: 9}])")
    assert "Hello Ada" in page.locator(".c-waiting-card").text_content()
    page.locator(".c-waiting-card textarea").fill("Hello Bea")
    page.locator(".c-waiting-card").get_by_role("button", name="Send reply").click()
    assert sent(page) == [{"type": "reply", "id": 9, "text": "Hello Bea"}]

    page = site.new_page()
    feed(page, [event(3, "message", {"id": 9, "from": 1, "to": 0, "text": "Hello Ada"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'reply', id: 9}])")
    page.locator(".c-waiting-card").get_by_role("button", name="Say nothing").click()
    assert sent(page) == [{"type": "reply", "id": 9, "text": None}]
    assert not site.errors, site.errors


def test_compose_message_send(site):
    page = site.new_page()
    set_board(page)
    page.locator(".c-message-form textarea").fill("Good luck all")
    page.locator(".c-message-form").get_by_role("button", name="Send message").click()
    assert sent(page) == [{"type": "message", "to": "all", "text": "Good luck all"}]
    assert not site.errors, site.errors


def test_compose_offer_send(site):
    page = site.new_page()
    set_board(page)
    form = page.locator(".c-offer-form")
    summary = form.locator(".c-offer-summary").text_content()
    assert "break" in summary
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[aria-label='Rounds']").fill("3")
    form.locator("input[aria-label='Your deposit']").fill("4")
    form.locator("input[aria-label='Their deposit']").fill("0")
    form.locator("input[aria-label='Your gift']").fill("1")
    form.locator("input[aria-label='Their gift']").fill("0")
    form.get_by_role("button", name="Add another land").click()
    form.locator(".c-source-row input[type='number']").fill("5")
    form.get_by_role("button", name="Send offer").click()
    actions = sent(page)
    assert len(actions) == 1
    offer = actions[0]
    assert offer["type"] == "offer" and offer["to"] == 1
    assert offer["terms"]["kind"] == "ceasefire" and offer["terms"]["rounds"] == 3
    assert offer["terms"]["stakes"] == {"0": 4} and offer["terms"]["sweeteners"] == {"0": 1}
    assert sum(s["armies"] for s in offer["sources"]) == 5
    assert not site.errors, site.errors


def test_scroll_follows_until_reader_scrolls_up(site):
    page = site.new_page()
    feed(page, [event(i, "message", {"id": i, "from": 1, "to": "all", "text": f"note {i}"}, seat=1)
                for i in range(1, 31)])
    near = page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      return s.scrollHeight - s.scrollTop - s.clientHeight;
    }""")
    assert near <= 80, near
    page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      s.scrollTop = 0;
      s.dispatchEvent(new Event('scroll'));
    }""")
    feed(page, [event(31, "message", {"id": 31, "from": 1, "to": "all", "text": "newest"}, seat=1)])
    button = page.locator(".c-to-bottom")
    assert button.is_visible()
    assert "(1 new)" in button.text_content()
    button.click()
    near = page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      return s.scrollHeight - s.scrollTop - s.clientHeight;
    }""")
    assert near <= 80, near
    assert not site.errors, site.errors


def test_5000_entries_use_content_visibility(site):
    page = site.new_page()
    elapsed = page.evaluate("""() => {
      const start = performance.now();
      const events = [];
      for (let i = 1; i <= 5000; i++) {
        events.push({no: i, round: 2, turn_no: 6, seat: 1, type: 'message',
          visible_to: null, data: {id: i, from: 1, to: 'all', text: 'note ' + i}});
      }
      window.__feed(events);
      return performance.now() - start;
    }""")
    assert elapsed < 8000, elapsed
    assert page.locator(".c-list .c-entry").count() == 5000
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('.c-entry')).contentVisibility") == "auto"
    assert not site.errors, site.errors


def test_odd_inputs_do_not_break_chat(site):
    page = site.new_page()
    page.evaluate("""() => {
      const c = window.__chat;
      c.event(null); c.event({}); c.event({type: 'message'});
      c.event({no: 1, round: 2, turn_no: 6, seat: '1', type: 'message',
        data: {id: 1, from: '1', to: 'all', text: 'string seats'}});
      c.event({no: 2, round: 2, turn_no: 6, seat: 1, type: 'offer',
        data: {id: 2, from: 1, to: 0, terms: null, text: 42}});
      c.event({no: 3, round: 2, turn_no: 6, seat: 1, type: 'nonsense', data: {}});
      c.text({seat: 1, turn_no: 6, text: 42});
      c.text('plain piece');
      c.thinking(null); c.diary('a note'); c.diary({seat: 99, text: 'far away'});
      c.setBoard(null); c.setOpen('yes');
      c.compose([{seat: 0, kind: 'mystery', id: 1}, null, 'junk']);
      c.compose([]);
    }""")
    feed(page, [event(10, "message", {"id": 10, "from": 1, "to": "all", "text": "still here"}, seat=1)])
    assert "still here" in page.locator(".c-list").text_content()
    assert not site.errors, site.errors


def test_real_bot_game_events(site):
    from pactbreaker.settings import make as make_settings

    def request(method, path, body=None, token=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(site.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    settings = make_settings("quick").to_dict()
    settings["players"] = 2
    status, created = request("POST", "/api/games",
                              {"settings": settings,
                               "seats": [{"kind": "bot", "bot": "greedy", "name": "Bot One"},
                                         {"kind": "bot", "bot": "pacifist", "name": "Bot Two"}]},
                              token=site.admin)
    assert status == 201, created
    deadline = time.time() + 8
    view = {}
    while time.time() < deadline:
        status, view = request("GET", f"/api/games/{created['id']}", token=created["host_token"])
        if status == 200 and len(view.get("events", [])) >= 5:
            break
        time.sleep(0.25)
    assert len(view.get("events", [])) >= 5, view
    page = site.new_page()
    set_board(page, {**BOARD,
                     "seats": [{"seat": i, "name": s["name"], "alive": True, "mark": "● " + chr(65 + i)}
                               for i, s in enumerate([{"name": "Bot One"}, {"name": "Bot Two"}])],
                     "pacts": []})
    feed(page, view["events"])
    assert page.locator(".c-tab").count() >= 4
    assert page.locator(".c-list .c-entry").count() >= 1
    assert not site.errors, site.errors


@pytest.mark.parametrize("width,height", SIZES)
def test_screenshots_and_no_overflow(site, tmp_path, width, height):
    page = site.new_page((width, height))
    set_board(page)
    feed(page, [
        event(1, "turn_started", {"armies_due": 5}, seat=1),
        event(2, "message", {"id": 1, "from": 1, "to": "all", "text": "A very long name and a long message about the plan for the next few rounds."}, seat=1),
        event(3, "offer", {"id": 42, "from": 1, "to": 0,
            "terms": {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 2,
                      "borders": [0, 1], "stakes": {"1": 4, "0": 2}, "sweeteners": {"0": 1, "1": 0}},
            "text": "Keep the border quiet?"}, seat=1),
        event(4, "turn_ended", {}, seat=1),
    ])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    assert "Bea promise" in page.locator(".c-list .c-offer-card").first.text_content()
    assert page.locator(".c-to-bottom").is_hidden()
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, overflow
    page.screenshot(path=str(tmp_path / f"chat-{width}x{height}.png"))
    assert not site.errors, site.errors



