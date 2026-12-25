"""Page attack round 6 (report ATTACK-PAGE-9): talking, pacts and tournaments.

Subjects: src/pactbreaker/web/js/chat.js and js/tournaments.js only.
Chat is driven through the real chat.js in a small stand-in page, as in
test_chat.py, fed with made-up events and a made-up board. Tournaments are
driven through the real server (port 0) with the real pages, using route
interception only where a race or a fixed summary must be made exact.
Proven mistakes are @pytest.mark.xfail(strict=True); everything else is a
guard recording behaviour that survived. Every test has
@pytest.mark.timeout(40) and is built to stay under 3 s in practice.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading

import pytest

from pactbreaker import server as srv

pytestmark = pytest.mark.timeout(40)


# ---------------------------------------------------------------- chat harness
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
  ], edges: [[0, 1], [0, 2], [1, 2], [2, 3]] },
  turn: { seat: 0, phase: "ATTACK", round: 2, turn_no: 6 },
  events: [],
};
window.__game = game;
window.__sent = [];
window.__heard = [];
window.__chat = createChat(document.getElementById("app"), {
  game, api: {},
  onSend: async (action) => { window.__sent.push(action); return {}; },
  speech: (text, seat) => { window.__heard.push([text, seat]); },
});
window.__board = null;
window.__feed = (events) => { for (const e of events) window.__chat.event(e, window.__board); };
window.__setBoard = (board) => { window.__board = board; window.__chat.setBoard(board); };
"""

INDEX_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pactbreaker chat attack</title>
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


@pytest.fixture
def site(tmp_path, browser):
    src_web = os.path.join(os.path.dirname(srv.__file__), "web")
    web = tmp_path / "web"
    (web / "js").mkdir(parents=True)
    (web / "css").mkdir()
    shutil.copy(os.path.join(src_web, "js", "chat.js"), web / "js" / "chat.js")
    shutil.copy(os.path.join(src_web, "css", "chat.css"), web / "css" / "chat.css")
    shutil.copy(os.path.join(src_web, "css", "base.css"), web / "css" / "base.css")
    for name in ("ui.js", "board.js", "themes.js", "words.js"):
        shutil.copy(os.path.join(src_web, "js", name), web / "js" / name)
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
    ], "edges": [[0, 1], [0, 2], [1, 2], [2, 3]]},
}


def event(no, type_, data, seat=0, round_=2, turn_no=6):
    return {"no": no, "round": round_, "turn_no": turn_no, "seat": seat, "type": type_, "visible_to": None, "data": data}


def feed(page, events):
    page.evaluate("(events) => window.__feed(events)", events)


def set_board(page, board=BOARD):
    page.evaluate("(board) => window.__setBoard(board)", board)


def sent(page):
    return page.evaluate("() => window.__sent")


def assert_clean_site(site):
    assert not site.errors, site.errors


# ------------------------------------------------------------- proven mistakes



def test_tab_arrow_key_keeps_focus_on_the_new_tab(site):
    page = site.new_page()
    page.locator(".c-tab[data-tab='all']").focus()
    page.keyboard.press("ArrowRight")
    focused = page.evaluate("() => document.activeElement?.getAttribute('data-tab')")
    assert focused == "seat:0", focused
    assert page.locator(".c-tab[data-tab='seat:0']").get_attribute("aria-selected") == "true"



def test_clicking_a_tab_keeps_focus_on_it(site):
    page = site.new_page()
    page.locator(".c-tab[data-tab='seat:1']").click()
    focused = page.evaluate("() => document.activeElement?.getAttribute('data-tab')")
    assert focused == "seat:1", focused



def test_void_pact_is_not_shown_as_active(site):
    page = site.new_page()
    feed(page, [event(4, "pact_signed", {"pact_id": 0, "a": 0, "b": 1, "terms": {
        "kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}}, seat=0)])
    # game.js feeds the board after every event; a party was knocked out,
    # so boardFromView marks the pact void (board.js pact_ended).
    set_board(page, {**BOARD, "pacts": [{"id": 0, "a": 0, "b": 1, "status": "void",
                                         "terms": {"kind": "ceasefire", "rounds": 3, "secret": False},
                                         "last_round": 5}]})
    page.locator(".c-tab[data-tab='pacts']").click()
    pact = page.locator(".c-pact").first.text_content()
    assert "Void" in pact, pact
    assert "Active" not in pact, pact



def test_joint_target_target_survives_changing_the_recipient(site):
    board = {**BOARD, "seats": BOARD["seats"] + [{"seat": 3, "name": "Dee", "alive": True, "mark": "■ D"}],
             "owner": [0, 1, 0, 2, 3], "armies": [5, 4, 3, 2, 2],
             "world": {**BOARD["world"], "territories": BOARD["world"]["territories"] + [{"id": 4, "name": "Hale"}]}}
    page = site.new_page()
    set_board(page, board)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='joint_target']").check()
    form.locator("select[aria-label='Target']").select_option("3")
    form.locator("select[aria-label='Offer to']").select_option("2")
    assert form.locator("select[aria-label='Target']").input_value() == "3"
    assert_clean_site(site)



def test_border_land_still_on_the_border_survives_changing_the_recipient(site):
    # Land 2 (mine) lies next to land 1 (Bea) and land 3 (Cy), so it is a border land
    # against both; land 0 (mine) touches only Bea.
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='shared_border']").check()
    form.locator(".c-borders input[value='2']").check()
    assert form.locator(".c-borders input[value='2']").is_checked()
    form.locator("select[aria-label='Offer to']").select_option("2")
    assert form.locator(".c-borders input[value='2']").is_checked()
    assert form.locator(".c-borders input[value='0']").count() == 0
    assert_clean_site(site)



def test_two_full_thoughts_in_one_turn_both_show(site):
    page = site.new_page()
    page.evaluate("""() => {
      window.__chat.setOpen(true);
      window.__chat.thinking({seat: 1, turn_no: 6, no: 10, kind: "thinking", text: "first decision thought"});
      window.__chat.thinking({seat: 1, turn_no: 6, no: 11, kind: "thinking", text: "second decision thought"});
    }""")
    page.locator(".c-tab[data-tab='seat:1']").click()
    text = page.locator(".c-list").text_content()
    assert "first decision thought" in text, text
    assert "second decision thought" in text, text
    assert_clean_site(site)



def test_answered_offer_leaves_the_pacts_tab_offers(site):
    page = site.new_page()
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    page.locator(".c-answer-card").get_by_role("button", name="Accept").click()
    assert sent(page)[0]["answer"] == "accept"
    page.locator(".c-tab[data-tab='pacts']").click()
    assert page.locator(".c-pacts-head", has_text="Offers").count() == 0
    assert page.locator(".c-offer-card").count() == 0
    assert_clean_site(site)



def test_no_message_form_once_the_game_is_over(site):
    page = site.new_page()
    set_board(page, {**BOARD, "phase": "over", "turn": 0})
    page.evaluate("() => window.__chat.compose([])")
    composer = page.locator(".c-composer")
    assert "The game is over." in composer.inner_text()
    assert composer.locator("textarea").count() == 0
    assert_clean_site(site)


# ------------------------------------------------------------------- guards


def test_scroll_position_survives_a_reply_rebuild(site):
    page = site.new_page()
    feed(page, [event(i, "message", {"id": i, "from": 1, "to": "all", "text": f"note {i}"}, seat=1)
                for i in range(1, 31)])
    page.wait_for_function("""() => {
      const s = document.querySelector('.c-scroll');
      return s.scrollHeight - s.scrollTop - s.clientHeight <= 80;
    }""", timeout=3000)
    page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      s.scrollTop = Math.floor(s.scrollHeight / 3);
      s.dispatchEvent(new Event('scroll'));
    }""")
    before = page.evaluate("() => document.querySelector('.c-scroll').scrollTop")
    # A reply rebuilds the composer, which rebuilds the list.
    feed(page, [event(31, "reply", {"id": 1, "from": 2, "to": 0, "text": "answer"}, seat=2)])
    after = page.evaluate("() => document.querySelector('.c-scroll').scrollTop")
    assert after == before, (before, after)
    assert_clean_site(site)


def test_failing_send_keeps_the_message_draft(site):
    page = site.new_page()
    page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      window.__failing = mod.createChat(holder, {game: window.__game, api: {},
        onSend: async () => { throw new Error('The server did not answer.'); }});
      window.__failing.setBoard(window.__board || null);
    }""")
    holder = page.locator(".c-chat").last
    holder.locator(".c-message-form textarea").fill("keep my words")
    holder.locator(".c-message-form").get_by_role("button", name="Send message").click()
    page.wait_for_timeout(150)
    assert holder.locator(".c-message-form textarea").input_value() == "keep my words"
    assert page.locator("#toasts").text_content()
    assert_clean_site(site)


def test_slow_send_keeps_words_typed_while_waiting(site):
    page = site.new_page()
    set_board(page)
    page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      window.__resolver = null;
      window.__slow = mod.createChat(holder, {game: window.__game, api: {},
        onSend: () => new Promise((resolve) => { window.__resolver = resolve; })});
      window.__slow.setBoard(window.__board);
    }""")
    holder = page.locator(".c-chat").last
    holder.locator(".c-message-form textarea").fill("hello")
    holder.locator(".c-message-form").get_by_role("button", name="Send message").click()
    page.wait_for_timeout(100)
    assert holder.locator(".c-message-form").get_by_role("button", name="Send message").is_disabled()
    holder.locator(".c-message-form textarea").fill("hello world")
    page.evaluate("() => window.__resolver({})")
    page.wait_for_timeout(100)
    assert holder.locator(".c-message-form textarea").input_value() == "hello world"
    assert_clean_site(site)


def test_offer_panel_stays_open_and_keeps_inputs_when_the_board_changes(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[aria-label='Rounds']").fill("4")
    set_board(page, {**BOARD, "owner": [0, 1, 1, 2], "armies": [5, 4, 6, 2]})
    assert form.count() == 1
    assert form.locator("input[aria-label='Rounds']").input_value() == "4"
    assert form.locator("select[aria-label='Offer to']").input_value() == "1"
    assert_clean_site(site)


def test_offer_panel_closes_when_my_turn_ends(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    assert page.locator(".c-offer-panel").count() == 1
    feed(page, [event(9, "turn_ended", {"idle": False}, seat=0)])
    assert page.locator(".c-offer-panel").count() == 0
    assert "Your turn is over" in page.locator("#toasts").text_content()
    assert_clean_site(site)


def test_end_pact_offer_and_answer(site):
    page = site.new_page()
    set_board(page, {**BOARD, "pacts": [{"id": 0, "a": 0, "b": 1, "status": "active",
                                         "terms": {"kind": "ceasefire", "rounds": 3, "secret": False},
                                         "last_round": 5}]})
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='end_pact']").check()
    form.locator("select[aria-label='Pact to end']").select_option("0")
    assert "ends the pact between Ada and Bea early" in form.locator(".c-offer-summary").text_content()
    form.get_by_role("button", name="Send offer").click()
    offer = sent(page)[0]
    assert offer["type"] == "offer" and offer["terms"] == {"kind": "end_pact", "secret": False, "pact_id": 0}
    assert offer["sources"] == []
    assert_clean_site(site)


def test_counter_keeps_the_note_after_cancel(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                  "stakes": {"1": 4, "0": 2}, "sweeteners": {"0": 1, "1": 0}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    card = page.locator(".c-answer-card")
    card.locator(".c-note-link").click()
    card.locator("#c-answer-text").fill("I need more time")
    card.get_by_role("button", name="Change it").click()
    counter = page.locator(".c-counter-box .c-offer-panel")
    counter.get_by_role("button", name="Cancel").click()
    assert page.locator(".c-counter-box .c-offer-panel").count() == 0
    assert card.locator("#c-answer-text").input_value() == "I need more time"
    assert_clean_site(site)


def test_long_and_strange_message_text_is_shown_as_text(site):
    page = site.new_page()
    feed(page, [event(1, "message", {"id": 1, "from": 1, "to": "all",
                                     "text": "<script>alert(1)</script>  héllo\n" + "x" * 600}, seat=1)])
    entry = page.locator(".c-list .c-entry").first.text_content()
    assert "<script>" in entry and "héllo" in entry
    assert page.locator(".c-list script").count() == 0
    assert_clean_site(site)


def test_phone_chat_fits_with_six_players(site):
    board = {**BOARD,
             "seats": [{"seat": i, "name": f"A very long player name {i}", "alive": True, "mark": f"● {chr(65 + i)}"}
                       for i in range(6)],
             "owner": [0, 1, 2, 3, 4, 5], "armies": [5, 4, 3, 2, 2, 2],
             "world": {**BOARD["world"], "territories": BOARD["world"]["territories"]
                       + [{"id": i, "name": f"Land {i}"} for i in range(4, 6)]}}
    page = site.new_page((390, 844))
    set_board(page, board)
    feed(page, [event(1, "message", {"id": 1, "from": 1, "to": "all",
                                     "text": "A very long message about the plan for the next few rounds."}, seat=1)])
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, overflow
    assert page.locator(".c-tab").count() == 8
    assert_clean_site(site)


def test_shared_border_with_zero_max_armies_does_not_send(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='shared_border']").check()
    form.locator("input[aria-label='Most armies on a border land']").fill("0")
    form.locator(".c-borders input[value='0']").check()
    form.get_by_role("button", name="Send offer").click()
    assert sent(page) == []
    assert "At least 1" in form.locator(".c-form-error").text_content()
    assert_clean_site(site)


def test_public_message_limit_disables_everyone(site):
    page = site.new_page()
    set_board(page)
    page.evaluate("() => { window.__game.settings = {messages_per_turn: 6, public_messages_per_turn: 1}; }")
    feed(page, [event(1, "turn_started", {"armies_due": 5}, seat=0),
                event(2, "message", {"id": 2, "from": 0, "to": "all", "text": "first public"}, seat=0)])
    page.evaluate("() => window.__chat.compose([])")
    everyone = page.locator(".c-message-form select option[value='all']")
    assert everyone.is_disabled()
    assert "again next turn" in everyone.text_content()
    assert_clean_site(site)


def test_message_limit_says_no_more_this_turn(site):
    page = site.new_page()
    set_board(page)
    page.evaluate("() => { window.__game.settings = {messages_per_turn: 1, public_messages_per_turn: 1}; }")
    feed(page, [event(1, "turn_started", {"armies_due": 5}, seat=0),
                event(2, "message", {"id": 2, "from": 0, "to": 1, "text": "one"}, seat=0)])
    page.evaluate("() => window.__chat.compose([])")
    assert "said all you can in this turn" in page.locator(".c-composer").inner_text()
    assert page.locator(".c-message-form textarea").count() == 0
    assert_clean_site(site)


def test_accept_with_wrong_source_total_shows_error_and_keeps_card(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                  "stakes": {"1": 4, "0": 2}, "sweeteners": {"0": 1, "1": 0}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    card = page.locator(".c-answer-card")
    card.locator(".c-sources input[type='number']").fill("2")  # due is 3
    card.get_by_role("button", name="Accept").click()
    assert sent(page) == []
    assert page.locator(".c-answer-card").count() == 1
    assert "add up to 3 armies, but the lands you named give 2" in card.locator(".c-form-error").text_content()
    assert_clean_site(site)


def test_failing_accept_keeps_the_answer_card(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      window.__failingAnswer = mod.createChat(holder, {game: window.__game, api: {},
        onSend: async () => { throw new Error('The offer was already answered.'); }});
      window.__failingAnswer.setBoard(window.__board);
    }""")
    page.evaluate("""() => {
      window.__failingAnswer.event({no: 4, round: 2, turn_no: 6, seat: 1, type: 'offer',
        data: {id: 42, from: 1, to: 0,
          terms: {kind: 'ceasefire', rounds: 2, secret: false, stakes: {}, sweeteners: {}}, text: 'Truce?'}});
      window.__failingAnswer.compose([{seat: 0, kind: 'answer', id: 42}]);
    }""")
    card = page.locator(".c-chat").last.locator(".c-answer-card")
    card.get_by_role("button", name="Accept").click()
    page.wait_for_timeout(150)
    assert page.locator(".c-chat").last.locator(".c-answer-card").count() == 1
    assert "already answered" in page.locator("#toasts").text_content()
    assert_clean_site(site)


def test_watcher_has_no_composer(site):
    page = site.new_page()
    page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      window.__watcher = mod.createChat(holder, {
        game: {...window.__game, seat: null, you: {seat: null, role: 'host', waiting: []}},
        api: {}, onSend: async () => ({})});
    }""")
    composer = page.locator(".c-chat").last.locator(".c-composer")
    assert "You are watching this game" in composer.inner_text()
    assert composer.locator("textarea").count() == 0
    assert_clean_site(site)


def test_to_bottom_counts_each_new_entry(site):
    page = site.new_page()
    feed(page, [event(i, "message", {"id": i, "from": 1, "to": "all", "text": f"note {i}"}, seat=1)
                for i in range(1, 31)])
    page.wait_for_function("""() => {
      const s = document.querySelector('.c-scroll');
      return s.scrollHeight - s.scrollTop - s.clientHeight <= 80;
    }""", timeout=3000)
    page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      s.scrollTop = 0;
      s.dispatchEvent(new Event('scroll'));
    }""")
    feed(page, [event(i, "message", {"id": i, "from": 1, "to": "all", "text": f"more {i}"}, seat=1)
                for i in range(31, 34)])
    button = page.locator(".c-to-bottom")
    button.wait_for(timeout=3000)
    assert "(3 new)" in button.text_content()
    assert_clean_site(site)


def test_phone_offer_panel_fits(site):
    page = site.new_page((390, 844))
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    assert form.count() == 1
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, overflow
    assert form.get_by_role("button", name="Send offer").is_visible()
    assert form.get_by_role("button", name="Cancel").is_visible()
    assert_clean_site(site)


# ----------------------------------------------------------- tournaments (web)


def open_screen(web, hash_path, viewport=(1280, 800)):
    page = web.new_page(viewport, path="#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if hash_path and hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    else:
        page.reload()
    page.wait_for_load_state("domcontentloaded")
    return page


def assert_clean_web(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def serve_series(page, payload, list_payload=None):
    def handle(route):
        url = route.request.url
        if url.rstrip("/").endswith("/api/series") and route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(list_payload if list_payload is not None else {"series": []}))
        elif "/api/series/" in url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
        else:
            route.continue_()
    page.route("**/api/**", handle)
    return handle


def summary_payload(state="running", done=0, total=4, entrants=None, differences=None, failed=None):
    return {"id": "fixed1", "name": "Fixed duel", "state": state,
            "progress": {"done": done, "total": total, "running": [], "failed": failed or []},
            "summary": {"done": done, "total": total, "entrants": entrants or {},
                        "differences": {"entrants": differences or []}},
            "live": []}


def test_empty_tournament_shows_no_results_and_zero_progress(web):
    page = open_screen(web, "#/")
    serve_series(page, summary_payload(state="running", done=0, total=4))
    page.evaluate("() => { location.hash = '#/tournaments/fixed1'; }")
    page.locator(".t-sentence").filter(has_text="No games are finished yet.").wait_for(timeout=5000)
    assert "0 of 4 games done" in page.locator(".t-progress").text_content()
    assert page.locator(".t-rank-section .t-table tbody tr").count() == 0
    assert "No results yet." in page.locator(".t-rank-section").text_content()
    assert page.get_by_role("button", name="Pause").count() == 1
    assert_clean_web(web)


def test_finished_tournament_numbers_match_the_server(web):
    entrants = {
        "Ada": {"games": 4, "wins": 3, "mean_place": 1.2, "pacts_kept": 2, "pacts_broken": 0, "fallbacks": 1},
        "Ben": {"games": 4, "wins": 1, "mean_place": 2.5, "pacts_kept": 0, "pacts_broken": 1, "fallbacks": 0},
    }
    diffs = [{"a": "Ada", "b": "Ben", "games": 4, "mean_diff": -1.3, "insufficient": False, "winner": "Ada"}]
    page = open_screen(web, "#/")
    serve_series(page, summary_payload(state="done", done=4, total=4, entrants=entrants, differences=diffs))
    page.evaluate("() => { location.hash = '#/tournaments/fixed1'; }")
    page.locator(".t-sentence").filter(has_text="Ada won 3 of 4 games.").wait_for(timeout=5000)
    rows = page.locator(".t-rank-section .t-table tbody tr")
    rows.first.wait_for(timeout=5000)
    assert rows.count() == 2
    cells0 = [c.strip() for c in rows.nth(0).locator("td").all_text_contents()]
    cells1 = [c.strip() for c in rows.nth(1).locator("td").all_text_contents()]
    assert cells0 == ["1", "Ada", "3", "1.2", "+1.30", "2 / 0", "1"], cells0
    assert cells1 == ["2", "Ben", "1", "2.5", "-1.30", "0 / 1", "0"], cells1
    assert "4 of 4 games done" in page.locator(".t-progress").text_content()
    assert page.get_by_role("button", name="Pause").count() == 0
    assert page.get_by_role("button", name="Go on").count() == 0
    assert page.locator(".t-h2h-section .t-h2h").count() == 1
    assert_clean_web(web)


def test_failed_games_are_named_with_their_number(web):
    payload = summary_payload(state="stopped", done=0, total=3,
                              failed=[{"id": "fixed1-1", "why": "model went offline"},
                                      {"id": "fixed1-2", "why": "bad answer"},
                                      {"id": "fixed1-3", "why": "server stopped"},
                                      {"id": "fixed1-4", "why": "fourth failure"}])
    page = open_screen(web, "#/")
    serve_series(page, payload)
    page.evaluate("() => { location.hash = '#/tournaments/fixed1'; }")
    failed = page.locator(".t-failed")
    failed.wait_for(timeout=5000)
    text = failed.text_content()
    assert "4 games could not be played" in text and "and 1 more." in text, text
    assert "model went offline" in text and "fourth failure" not in text, text
    assert page.get_by_role("button", name="Go on").count() == 1
    assert_clean_web(web)


def test_list_progress_numbers_come_from_the_detail(web):
    page = open_screen(web, "#/")
    serve_series(page, summary_payload(state="running", done=2, total=6),
                 list_payload={"series": [{"id": "fixed1", "name": "Fixed duel", "state": "running"}]})
    page.evaluate("() => { location.hash = '#/tournaments'; }")
    row = page.locator(".t-item", has_text="Fixed duel")
    row.wait_for(timeout=5000)
    assert "2 of 6 games" in row.text_content()
    bar = row.locator(".t-bar[role=progressbar]")
    assert bar.get_attribute("aria-valuenow") == "2"
    assert bar.get_attribute("aria-valuemax") == "6"
    assert_clean_web(web)


def test_pause_and_go_on_follow_the_server_state(web):
    state = {"name": "running"}

    def handle(route):
        url = route.request.url
        if route.request.method == "GET" and "/api/series/" in url:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(summary_payload(state=state["name"], done=1, total=4)))
        elif route.request.method == "POST" and url.endswith("/stop"):
            state["name"] = "stopped"
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": "fixed1", "state": "stopped"}))
        elif route.request.method == "POST" and url.endswith("/continue"):
            state["name"] = "running"
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": "fixed1", "state": "running"}))
        else:
            route.continue_()

    page = open_screen(web, "#/")
    page.route("**/api/**", handle)
    page.evaluate("() => { location.hash = '#/tournaments/fixed1'; }")
    page.get_by_role("button", name="Pause").wait_for(timeout=5000)
    page.get_by_role("button", name="Pause").click()
    page.get_by_role("button", name="Go on").wait_for(timeout=5000)
    page.get_by_role("button", name="Go on").click()
    page.get_by_role("button", name="Pause").wait_for(timeout=5000)
    assert_clean_web(web)


def test_estimate_divides_by_games_at_the_same_time(web):
    def handle(route):
        if route.request.method == "POST" and "/api/settings/check" in route.request.url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"problems": [], "estimate": {"low": 60, "expected": 120, "high": 240}}))
        else:
            route.continue_()

    page = open_screen(web, "#/tournaments")
    page.route("**/api/**", handle)
    page.get_by_role("button", name="New tournament").click()
    page.get_by_role("button", name="Start tournament").wait_for(timeout=5000)
    page.get_by_label("Greedy", exact=False).first.click()
    page.get_by_label("Defender", exact=False).first.click()
    page.locator("details.t-more > summary").click()
    page.locator("[data-focus=parallel]").select_option("2")
    page.locator(".t-estimate").filter(has_text="about 6 minutes in total").wait_for(timeout=5000)
    text = page.locator(".t-estimate").text_content()
    assert "about 3 minutes" in text and "about 12 minutes" in text, text
    assert "about 2 minutes per game" in text, text
    assert_clean_web(web)


def test_a_slow_older_check_does_not_overwrite_a_newer_one(web):
    page = open_screen(web, "#/tournaments")
    page.get_by_role("button", name="New tournament").click()
    page.get_by_role("button", name="Start tournament").wait_for(timeout=5000)
    # Hold back the first settings check; every later one answers at once.
    # The real server is behind both: the first is for 24 lands (fine), the
    # second for 5 lands (too small).
    page.evaluate("""() => {
      const orig = window.fetch;
      let held = false;
      window.__checkStarted = false;
      window.fetch = async (...args) => {
        if (String(args[0]).includes('/api/settings/check') && !held) {
          held = true;
          window.__checkStarted = true;
          await new Promise(r => setTimeout(r, 700));
        }
        return orig(...args);
      };
    }""")
    page.get_by_label("Greedy", exact=False).first.click()
    page.get_by_label("Defender", exact=False).first.click()
    page.wait_for_function("() => window.__checkStarted === true", timeout=5000)
    page.locator("details.t-more > summary").click()
    page.locator("[data-focus=territories]").fill("5")
    page.locator("[data-focus=territories]").dispatch_event("change")
    page.wait_for_timeout(1500)
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    assert "at least 12 territories" in page.locator(".t-reason").text_content()
    assert_clean_web(web)


def test_phone_finished_tournament_fits(web):
    entrants = {"Ada": {"games": 2, "wins": 2, "mean_place": 1.0, "pacts_kept": 0, "pacts_broken": 0, "fallbacks": 0}}
    page = open_screen(web, "#/", viewport=(390, 844))
    serve_series(page, summary_payload(state="done", done=2, total=2, entrants=entrants))
    page.evaluate("() => { location.hash = '#/tournaments/fixed1'; }")
    page.locator(".t-rank-section .t-table").first.wait_for(timeout=5000)
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, overflow
    assert_clean_web(web)


def test_real_bot_tournament_back_and_forth(web):
    status, data, _ = web.request("POST", "/api/series", {
        "name": "Back and forth", "settings": {"players": 2, "territories": 12,
                                               "win_mode": "round_limit", "round_limit": 1},
        "entrants": [{"name": "Table 1", "bot": "greedy"}, {"name": "Table 2", "bot": "defender"}],
        "worlds": 1, "parallel": 1}, token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, f"#/tournaments/{data['id']}")
    page.locator(".t-rank-section .t-table").first.wait_for(timeout=8000)
    page.get_by_role("link", name="All tournaments").click()
    page.locator(".t-item", has_text="Back and forth").wait_for(timeout=5000)
    page.get_by_role("link", name="Open").first.click()
    page.locator(".t-rank-section .t-table").first.wait_for(timeout=5000)
    assert_clean_web(web)


def test_joint_target_offer_sends_target(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='joint_target']").check()
    form.locator("select[aria-label='Target']").select_option("2")
    assert "attack Cy together" in form.locator(".c-offer-summary").text_content()
    form.get_by_role("button", name="Send offer").click()
    offer = sent(page)[0]
    assert offer["terms"]["kind"] == "joint_target" and offer["terms"]["target"] == 2
    assert_clean_site(site)


def test_counter_offer_sends_new_terms(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    card = page.locator(".c-answer-card")
    card.get_by_role("button", name="Change it").click()
    counter = page.locator(".c-counter-box .c-offer-panel")
    counter.locator("input[aria-label='Rounds']").fill("5")
    counter.get_by_role("button", name="Send counter-offer").click()
    action = sent(page)[0]
    assert action["type"] == "answer" and action["id"] == 42 and action["answer"] == "counter"
    assert action["terms"]["rounds"] == 5 and action["terms"]["kind"] == "ceasefire"
    assert page.locator(".c-answer-card").count() == 0
    assert_clean_site(site)


def test_no_talk_during_placement(site):
    page = site.new_page()
    set_board(page, {**BOARD, "phase": "placement", "turn": 0})
    page.evaluate("() => window.__chat.compose([])")
    assert "Talking starts with your first turn." in page.locator(".c-composer").inner_text()
    assert page.locator(".c-message-form textarea").count() == 0
    assert_clean_site(site)


def test_thoughts_streaming_pieces_still_join(site):
    page = site.new_page()
    page.evaluate("""() => {
      window.__chat.setOpen(true);
      window.__chat.thinking({seat: 1, turn_no: 6, text: "Hel"});
      window.__chat.thinking({seat: 1, turn_no: 6, text: "lo there"});
    }""")
    page.locator(".c-tab[data-tab='seat:1']").click()
    assert "Hello there" in page.locator(".c-list").text_content()
    assert_clean_site(site)
