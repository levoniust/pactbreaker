"""Tests for the web chat (js/chat.js, css/chat.css).

Headless Chromium against the real server, at 1280x800, 820x1180 and
390x844. The real chat.js, ui.js and board.js are served; only main.js is a
small stand-in in the test's temporary web folder. The test page feeds chat.js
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

from pactbreaker import server as srv

SIZES = [(1280, 800), (820, 1180), (390, 844)]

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
    assert entries.count() == 3  # "talked" is about my own talk: no line
    first = entries.first.text_content()
    assert "Bea" in first and "Everyone" in first and "R2" in first
    assert "<b>hello</b> everyone" in first
    assert page.locator(".c-list b").count() == 0  # text only, never markup
    assert "◆ B" in first  # mark, not colour alone
    assert "Private: only you and Bea" in entries.nth(1).text_content()
    assert "Private: only you and Bea" in entries.nth(2).text_content()
    # Player tab: only Bea's and Ada's talk with Bea.
    page.locator(".c-tab[data-tab='seat:1']").click()
    assert page.locator(".c-list .c-entry").count() == 3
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
    page.evaluate("""() => { for (const part of ['{"dia', 'ry": "I will \\\\"wait\\\\" for', ' Bea", "mess', 'age": {"to": 1, "text": "Pea'])
      window.__chat.text({seat: 2, turn_no: 6, text: part}); }""")
    draft = page.locator(".c-list").text_content()
    assert 'I will "wait" for Bea' in draft and "Pea" in draft and "{" not in draft and "diary" not in draft
    assert page.locator(".c-thought").count() == 0  # minds closed
    page.locator(".c-tab[data-tab='seat:1']").click()
    assert "thinking piece" not in page.locator(".c-list").text_content()
    page.evaluate("() => window.__chat.setOpen(true)")
    assert "thinking piece" in page.locator(".c-list").text_content()
    assert "dear diary" in page.locator(".c-list").text_content()
    assert "thinks:" in page.locator(".c-list").text_content()
    # The Show thoughts switch hides them again, and shows them back.
    page.locator("#c-show-thoughts").uncheck()
    assert "thinking piece" not in page.locator(".c-list").text_content()
    page.locator("#c-show-thoughts").check()
    assert "thinking piece" in page.locator(".c-list").text_content()
    # The real message event replaces the streamed draft.
    feed(page, [event(9, "message", {"id": 9, "from": 1, "to": "all", "text": "Hello there"}, seat=1)])
    assert page.locator(".c-list .c-entry").count() == 3
    assert not site.errors, site.errors


def test_long_thought_is_clamped_with_more(site):
    page = site.new_page()
    page.locator(".c-tab[data-tab='seat:1']").click()
    page.locator("#c-show-thoughts").check()
    page.evaluate("() => window.__chat.setOpen(true)")
    page.evaluate("() => window.__chat.thinking({seat: 1, turn_no: 6, text: 'A long thought. ' + 'word '.repeat(80)})")
    thought = page.locator(".c-thinking").first
    assert thought.count() == 1
    assert thought.locator(".c-more").count() == 1
    assert page.evaluate("() => getComputedStyle(document.querySelector('.c-thought-text')).webkitLineClamp") == "4"
    thought.locator(".c-more").click()
    assert thought.locator(".c-more").text_content() == "less"
    assert not site.errors, site.errors


def test_silence_is_one_line_with_all_names(site):
    page = site.new_page()
    feed(page, [event(1, "message", {"id": 1, "from": 0, "to": "all", "text": "Peace?"}, seat=0),
                event(2, "reply", {"id": 1, "from": 1, "to": 0, "text": None}, seat=1),
                event(3, "reply", {"id": 1, "from": 2, "to": 0, "text": None}, seat=2)])
    silent = page.locator(".c-list .c-silent")
    assert silent.count() == 1 and silent.text_content() == "Bea and Cy did not answer."
    page.locator(".c-tab[data-tab='seat:2']").click()  # also on the page of the second one
    assert page.locator(".c-list .c-silent").count() == 1
    page.locator(".c-tab[data-tab='all']").click()
    feed(page, [event(4, "message", {"id": 4, "from": 0, "to": 1, "text": "Bea?"}, seat=0),
                event(5, "reply", {"id": 4, "from": 1, "to": 0, "text": "Yes."}, seat=1)])
    assert page.locator(".c-list .c-silent").count() == 1
    assert not site.errors, site.errors


def test_talked_between_others_joined_into_one_line(site):
    page = site.new_page()
    feed(page, [
        event(1, "talked", {"from": 1, "to": 2}, seat=1),
        event(2, "talked", {"from": 2, "to": 1}, seat=2),
        event(3, "talked", {"from": 1, "to": 2}, seat=1),
    ])
    talked = page.locator(".c-list .c-talked")
    assert talked.count() == 1
    assert "Bea and Cy talk in private" in talked.first.text_content()
    feed(page, [event(4, "talked", {"from": 1, "to": 0}, seat=1)])
    assert page.locator(".c-list .c-talked").count() == 1  # my own talk is there word by word, no line about it
    assert not site.errors, site.errors


def test_summary_only_important_things(site):
    page = site.new_page()
    feed(page, [
        event(1, "turn_started", {"armies_due": 5}, seat=1),
        event(2, "placed", {"placements": [{"territory": 1, "armies": 5}]}, seat=1),
        event(3, "turn_ended", {"idle": False}, seat=1),
    ])
    assert page.locator(".c-summary").count() == 0  # a quiet turn leaves no summary
    feed(page, [
        event(4, "turn_started", {"armies_due": 5}, seat=1),
        event(5, "black_death", {"seat": 1, "loss": 2, "territories": [[1, 2]], "emptied": []}, seat=1),
        event(6, "turn_ended", {"idle": False}, seat=1),
    ])
    assert page.locator(".c-summary").count() == 1
    assert "Black Death" in page.locator(".c-summary").text_content()
    assert "played a turn" not in page.locator(".c-list").text_content()
    assert not site.errors, site.errors


def test_several_lands_taken_in_a_row_are_one_sentence(site):
    page = site.new_page()
    take = lambda number, land, loser: event(number, "conquered", {"from": 1, "to": land, "armies": 1, "previous_owner": loser, "attacker": 1}, seat=1)
    feed(page, [
        event(1, "turn_started", {"armies_due": 5}, seat=1),
        take(2, 2, 0), take(3, 0, 0), take(4, 3, 2),
        event(5, "turn_ended", {"idle": False}, seat=1),
    ])
    text = page.locator(".c-summary").text_content()
    assert text.count("Bea took ") == 2 and " and " in text.split(" from Ada.")[0] and text.count("from Ada") == 1, text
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
    assert "Bea took Ossary from Ada." in page.locator(".c-summary").text_content()
    assert "Pacts (" in page.locator(".c-tab[data-tab='pacts']").text_content()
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
    card.first.wait_for(timeout=8000)
    assert card.count() == 1
    # One card only: the offer is not repeated in the list.
    assert page.locator(".c-list .c-offer-card").count() == 0
    assert "You: deposit 2 armies, gift 1 army" in card.text_content()
    assert "Bea: deposit 4 armies" in card.text_content()
    assert "(secret)" in card.text_content()
    assert card.locator(".c-note-link").count() == 1
    assert card.locator(".c-note-link").text_content() == "Add a note"
    summary = card.locator(".c-offer-summary").text_content()
    assert "break" in summary and summary.endswith(".")
    assert "You put up 2 armies as a deposit and give 1 army as a gift. Bea puts up 4 armies as a deposit." in summary
    assert "its deposit goes to the other side" in summary
    card.get_by_role("button", name="Accept").click()
    page.wait_for_timeout(100)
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
    card = page.locator(".c-answer-card")
    # No deposit or gift due: no side lines and no lands are asked for.
    assert card.locator(".c-answer-side").count() == 0
    assert card.locator(".c-sources").count() == 0
    card.get_by_role("button", name="Refuse").click()
    actions = sent(page)
    assert actions[0]["answer"] == "refuse" and actions[0]["id"] == 7
    assert not site.errors, site.errors


def test_answer_card_note_and_change_it(site):
    page = site.new_page()
    set_board(page)
    feed(page, [event(4, "offer", {"id": 42, "from": 1, "to": 0,
        "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                  "stakes": {"1": 4, "0": 2}, "sweeteners": {"0": 1, "1": 0}},
        "text": "Truce?"}, seat=1)])
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 42}])")
    card = page.locator(".c-answer-card")
    assert card.locator("#c-answer-text").is_hidden()  # note starts hidden
    card.locator(".c-note-link").click()
    card.locator("#c-answer-text").fill("I need more time")
    card.get_by_role("button", name="Change it").click()
    counter = page.locator(".c-counter-box .c-offer-panel")
    assert counter.count() == 1
    assert counter.locator(".c-offer-summary").text_content()
    counter.get_by_role("button", name="Cancel").click()
    assert page.locator(".c-counter-box .c-offer-panel").count() == 0
    assert card.locator("#c-answer-text").input_value() == "I need more time"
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
    form = page.locator(".c-message-form")
    form.locator("textarea").fill("Good luck all")
    form.get_by_role("button", name="Send message").click()
    assert sent(page) == [{"type": "message", "to": "all", "text": "Good luck all"}]
    # Enter sends, Shift+Enter makes a new line, and a player can be chosen.
    form.locator("textarea").fill("Hi Bea")
    form.locator("select").select_option("1")
    form.locator("textarea").press("Enter")
    assert sent(page)[-1] == {"type": "message", "to": 1, "text": "Hi Bea"}
    form.locator("textarea").fill("first")
    form.locator("textarea").press("Shift+Enter")
    form.locator("textarea").type("second")
    assert sent(page) == [{"type": "message", "to": "all", "text": "Good luck all"},
                         {"type": "message", "to": 1, "text": "Hi Bea"}]
    assert form.locator("textarea").input_value() == "first\nsecond"
    assert not site.errors, site.errors


def test_draft_survives_events_and_tab_change(site):
    page = site.new_page()
    set_board(page)
    page.locator(".c-message-form textarea").fill("half written")
    feed(page, [event(20, "message", {"id": 20, "from": 1, "to": "all", "text": "new news"}, seat=1)])
    assert page.locator(".c-message-form textarea").input_value() == "half written"
    page.locator(".c-tab[data-tab='seat:1']").click()
    page.locator(".c-tab[data-tab='all']").click()
    assert page.locator(".c-message-form textarea").input_value() == "half written"
    assert not site.errors, site.errors


def test_not_my_turn_shows_one_line(site):
    page = site.new_page()
    set_board(page, {**BOARD, "turn": 1})
    page.evaluate("() => window.__chat.compose([])")
    composer = page.locator(".c-composer")
    assert "Not your turn" in composer.inner_text()
    assert composer.locator("textarea").count() == 0
    assert composer.get_by_role("button", name="Offer a pact").count() == 0
    assert not site.errors, site.errors


def test_compose_offer_send(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    assert form.count() == 1
    assert form.locator(".c-deposit-details").get_attribute("open") is None  # closed by default
    summary = form.locator(".c-offer-summary").text_content()
    assert "break" in summary and summary.endswith(".")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[aria-label='Rounds']").fill("3")
    form.locator(".c-deposit-details summary").click()
    form.locator("input[aria-label='Your deposit']").fill("4")
    form.locator("input[aria-label='Their deposit']").fill("0")
    form.locator("input[aria-label='Your gift']").fill("1")
    form.locator("input[aria-label='Their gift']").fill("0")
    # The land with the most free armies is chosen by itself, for the whole 5.
    assert form.locator(".c-source-row").count() == 1
    assert form.locator(".c-source-row select").input_value() == "0"
    assert form.locator(".c-source-row input[type='number']").input_value() == "5"
    form.get_by_role("button", name="Send offer").click()
    assert page.locator(".c-offer-panel").count() == 0
    actions = sent(page)
    assert len(actions) == 1
    offer = actions[0]
    assert offer["type"] == "offer" and offer["to"] == 1
    assert offer["terms"]["kind"] == "ceasefire" and offer["terms"]["rounds"] == 3
    assert offer["terms"]["stakes"] == {"0": 4} and offer["terms"]["sweeteners"] == {"0": 1}
    assert sum(s["armies"] for s in offer["sources"]) == 5
    assert not site.errors, site.errors


def test_offer_panel_shared_border_and_cancel(site):
    page = site.new_page()
    set_board(page)
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='shared_border']").check()
    form.locator("input[aria-label='Most armies on a border land']").fill("2")
    form.locator(".c-borders input[value='0']").check()
    form.get_by_role("button", name="Send offer").click()
    actions = sent(page)
    assert actions[0]["terms"]["kind"] == "shared_border"
    assert actions[0]["terms"]["max_armies"] == 2
    assert actions[0]["terms"]["borders"] == [0]
    page.get_by_role("button", name="Offer a pact").click()
    page.locator(".c-offer-panel").get_by_role("button", name="Cancel").click()
    assert page.locator(".c-offer-panel").count() == 0
    assert len(sent(page)) == 1
    assert not site.errors, site.errors


def test_speech_listen_only_with_speech(site):
    page = site.new_page()
    feed(page, [event(1, "message", {"id": 1, "from": 1, "to": "all", "text": "speak this"}, seat=1)])
    page.locator(".c-list .c-entry").first.get_by_role("button", name="Listen").click()
    assert page.evaluate("() => window.__heard") == [["speak this", 1]]
    # A chat made without opts.speech has no Listen buttons at all.
    heard = page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      const chat = mod.createChat(holder, {game: window.__game, api: {}, onSend: async () => ({})});
      chat.setBoard(window.__board);
      chat.event({no: 99, round: 2, turn_no: 6, seat: 1, type: 'message', visible_to: null,
        data: {id: 99, from: 1, to: 'all', text: 'quiet'}});
      const n = holder.querySelectorAll('.c-listen').length;
      chat.destroy();
      return n;
    }""")
    assert heard == 0
    assert not site.errors, site.errors


def test_dead_players_not_offered_in_composer(site):
    page = site.new_page()
    set_board(page, {**BOARD, "seats": [
        {"seat": 0, "name": "Ada", "alive": True, "mark": "● A"},
        {"seat": 1, "name": "Bea", "alive": True, "mark": "◆ B"},
        {"seat": 2, "name": "Cy", "alive": False, "mark": "▲ C"},
    ]})
    values = page.evaluate("() => Array.from(document.querySelector('#c-msg-to').options).map(o => o.value)")
    assert "2" not in values and values == ["all", "1"]
    assert page.locator(".c-tab[data-tab='seat:2']").count() == 1  # history tab stays
    assert not site.errors, site.errors


def test_joint_target_without_target_does_not_send(site):
    page = site.new_page()
    set_board(page, {**BOARD, "seats": [
        {"seat": 0, "name": "Ada", "alive": True, "mark": "● A"},
        {"seat": 1, "name": "Bea", "alive": True, "mark": "◆ B"},
    ], "owner": [0, 1, 0, 1]})
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("select[aria-label='Offer to']").select_option("1")
    form.locator("input[name='c-offer-kind'][value='joint_target']").check()
    form.get_by_role("button", name="Send offer").click()
    assert "Choose a target." in form.locator(".c-form-error").text_content()
    assert sent(page) == []
    assert not site.errors, site.errors


def test_waiting_answer_before_offer_event(site):
    page = site.new_page()
    page.evaluate("() => window.__chat.compose([{seat: 0, kind: 'answer', id: 99}])")
    card = page.locator(".c-answer-card")
    card.first.wait_for(timeout=8000)
    assert card.count() == 1
    card.get_by_role("button", name="Accept").click()
    assert sent(page) == [{"type": "answer", "id": 99, "answer": "accept", "sources": []}]
    assert not site.errors, site.errors


def test_speech_that_throws_does_not_break_chat(site):
    page = site.new_page()
    page.evaluate("""async () => {
      const mod = await import('/js/chat.js');
      const holder = document.createElement('div');
      document.getElementById('app').appendChild(holder);
      const chat = mod.createChat(holder, {game: window.__game, api: {},
        onSend: async () => ({}), speech: () => { throw new Error('no sound'); }});
      chat.event({no: 5, round: 2, turn_no: 6, seat: 1, type: 'message', visible_to: null,
        data: {id: 5, from: 1, to: 'all', text: 'still here'}});
      holder.querySelector('.c-listen').click();
    }""")
    assert "still here" in page.locator(".c-chat").last.text_content()
    assert not site.errors, site.errors


@pytest.mark.parametrize("width", [1280, 820, 390])
def test_player_tabs_never_cut_off(site, width):
    page = site.new_page((width, 800))
    feed(page, [event(1, "pact_signed", {"pact_id": 0, "a": 0, "b": 1, "terms": {
        "kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}}, seat=0)])
    pacts_tab = page.locator(".c-tab[data-tab='pacts']")
    assert pacts_tab.count() == 1 and pacts_tab.is_visible()
    assert "Pacts (1)" in pacts_tab.text_content()
    overflow = page.evaluate("() => { const t = document.querySelector('.c-tabs'); return t.scrollWidth - t.clientWidth; }")
    assert overflow <= 1, overflow
    assert not site.errors, site.errors


def at_the_end(page):
    page.wait_for_function("""() => {
      const s = document.querySelector('.c-scroll');
      return s.scrollHeight - s.scrollTop - s.clientHeight <= 80;
    }""", timeout=3000)


def test_scroll_follows_until_reader_scrolls_up(site):
    page = site.new_page()
    feed(page, [event(i, "message", {"id": i, "from": 1, "to": "all", "text": f"note {i}"}, seat=1)
                for i in range(1, 31)])
    at_the_end(page)
    page.evaluate("""() => {
      const s = document.querySelector('.c-scroll');
      s.scrollTop = 0;
      s.dispatchEvent(new Event('scroll'));
    }""")
    feed(page, [event(31, "message", {"id": 31, "from": 1, "to": "all", "text": "newest"}, seat=1)])
    button = page.locator(".c-to-bottom")
    button.wait_for(timeout=3000)
    assert button.is_visible()
    assert "(1 new)" in button.text_content()
    button.click()
    at_the_end(page)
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
    assert elapsed < 2500, elapsed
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
    deadline = time.time() + 12
    view = {}
    while time.time() < deadline:
        status, view = request("GET", f"/api/games/{created['id']}", token=created["host_token"])
        types = {e.get("type") for e in view.get("events", [])} if status == 200 else set()
        # Quiet turns leave no entry by design, and the line for a turn comes when the turn has ended.
        kinds = [e.get("type") for e in view.get("events", [])] if status == 200 else []
        if "game_over" in types or ("conquered" in kinds and "turn_ended" in kinds[kinds.index("conquered"):]):
            break
        time.sleep(0.25)
    assert view.get("events"), view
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
    assert page.locator(".c-answer-card").count() == 1
    assert "Bea" in page.locator(".c-answer-card").text_content()
    assert page.locator(".c-list .c-offer-card").count() == 0  # one card, not two
    assert page.locator(".c-tab[data-tab='pacts']").is_visible()
    assert page.locator(".c-to-bottom").is_hidden()
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, overflow
    page.screenshot(path=str(tmp_path / f"chat-{width}x{height}.png"))
    assert not site.errors, site.errors



