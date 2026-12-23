"""Tests for the start screens: the menu (#/), a new game (#/new), the AI model book
(#/models), saved games (#/saves) and joining a friend (#/join/CODE).

Headless Chromium against the real server (the `web` fixture), at 1280x800, 820x1180
and 390x844. Each test stays well under 15 s: no long model tests, no big maps.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


pytestmark = pytest.mark.timeout(15)


class BookModel:
    """A fake OpenAI-compatible server that answers the model-book test questions:
    the format question and the five attack boards. It exists so the quick test in
    Play now has a model that really answers, without pretending to be a person."""

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/v1/models"):
                    self._send(200, {"data": [{"id": "bookpass", "object": "model"}]})
                else:
                    self._send(404, {"error": "no"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                if not self.path.startswith("/v1/chat/completions"):
                    self._send(404, {"error": "no"})
                    return
                text = "".join(m.get("content", "") for m in body.get("messages", []))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(_sse(_answer_for(text)))

            def _send(self, status, obj):
                blob = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.server.server_address
        return f"http://{host}:{port}/v1"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def _answer_for(text):
    if '"ok": true' in text:
        return {"ok": True}
    start = text.find("Board: ")
    board = json.loads(text[start + len("Board: "): text.find(". Name one legal attack")])
    terr = {t["id"]: t for t in board["territories"]}
    for spot in board["territories"]:
        if spot["owner"] != board["turn"] or spot["armies"] < 2:
            continue
        for neighbour in spot["neighbours"]:
            if neighbour in terr and terr[neighbour]["owner"] != board["turn"]:
                return {"from": spot["id"], "to": neighbour}
    return {"from": None, "to": None}


def _sse(answer):
    chunks = [
        {"choices": [{"delta": {"content": json.dumps(answer)}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 1, "completion_tokens": 1}},
    ]
    out = b""
    for chunk in chunks:
        out += b"data: " + json.dumps(chunk).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"


def open_screen(web, hash_path, viewport=(1280, 800), admin=True):
    """A page on `web` showing `hash_path`, with the admin token in place unless asked not to."""
    page = web.new_page(viewport, path="#/")
    if admin:
        page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if hash_path and hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    else:
        page.reload()
    page.wait_for_load_state("domcontentloaded")
    return page


def assert_clean(web):
    """No console errors except the resource 404s main.js makes for routes not built yet."""
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors


def wait_estimate(page):
    """The estimate line is filled in by the server; wait for its real words."""
    page.locator(".s-estimate").filter(has_text=re.compile(r"between|estimate")).first.wait_for(timeout=8000)


def seat_select(page, number):
    return page.get_by_label(f"Seat {number}: who sits here")


def add_dead_model(web, name="Local"):
    status, data, _ = web.request(
        "POST", "/api/models",
        {"name": name, "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
        token=web.admin_token)
    assert status == 201, data
    return data["id"]


# --- the menu -------------------------------------------------------------------


def test_menu_shows_the_right_choices(web):
    guest = web.new_page()
    guest.get_by_role("link", name="Join a friend").wait_for(timeout=5000)
    assert guest.get_by_role("button", name="Play now").count() == 0
    assert guest.get_by_role("link", name="New game").count() == 0
    assert "#admin=" in guest.locator(".s-note").inner_text()

    admin = open_screen(web, "#/")
    admin.get_by_role("button", name="Play now").wait_for(timeout=5000)
    for label in ("New game", "Join a friend"):
        assert admin.get_by_role("link", name=label).count() == 1
    for label in ("AI models", "Saved games", "Scores", "Rules", "Look"):
        assert admin.get_by_role("button" if label == "Look" else "link", name=label).count() == 1
    assert admin.get_by_role("button", name="Play now").is_enabled()
    assert_clean(web)


def test_menu_screenshots(web):
    web.screenshots("start-menu-guest", "#/")
    made = []
    for viewport in ((1280, 800), (820, 1180), (390, 844)):
        page = open_screen(web, "#/", viewport)
        page.get_by_role("button", name="Play now").wait_for(timeout=5000)
        page.wait_for_timeout(150)
        made.append(web.screenshot_page(page, f"start-menu-admin-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 3


def test_play_now_asks_the_name_once_then_remembers(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.get_by_role("button", name="Play now").click()

    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    assert dialog.get_by_text("Your name").count() >= 1
    dialog.locator("input").fill("Robin")
    dialog.get_by_role("button", name="Remember and play").click()

    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    status, games, _ = web.request("GET", "/api/games", token=web.admin_token)
    assert status == 200 and len(games["games"]) == 1
    game_id = games["games"][0]["id"]
    status, detail, _ = web.request("GET", f"/api/games/{game_id}", token=page.evaluate(
        "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].token", game_id))
    assert status == 200
    assert detail["players"][0]["name"] == "Robin"
    kinds = [p["name"] for p in detail["players"][1:]]
    assert kinds == ["Ada", "Ben", "Cleo"]  # simple bots under names that do not tell what they are

    # the second click goes straight to a game: the name is remembered on this device
    page.evaluate("h => { location.hash = h; }", "#/")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    old_url = page.url
    page.get_by_role("button", name="Play now").click()
    assert page.locator("dialog[open]").count() == 0  # no name question: the name is remembered
    page.wait_for_function("(old) => location.href !== old", arg=old_url, timeout=8000)
    assert page.url.split("#/game/")[1] != game_id
    status, games, _ = web.request("GET", "/api/games", token=web.admin_token)
    assert status == 200 and len(games["games"]) == 2
    assert_clean(web)


def test_play_now_seats_a_responding_ai(web):
    book = BookModel()
    try:
        status, data, _ = web.request(
            "POST", "/api/models",
            {"name": "BookPass", "url": book.url, "model": "bookpass", "cloud": False},
            token=web.admin_token)
        assert status == 201, data

        page = open_screen(web, "#/")
        page.get_by_role("button", name="Play now").wait_for(timeout=5000)
        page.get_by_role("button", name="Play now").click()
        page.locator("dialog").wait_for(timeout=5000)
        page.locator("dialog input").fill("Robin")
        page.locator("dialog").get_by_role("button", name="Remember and play").click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=12000)

        game_id = page.url.split("#/game/")[1]
        token = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].token", game_id)
        status, detail, _ = web.request("GET", f"/api/games/{game_id}", token=token)
        assert status == 200
        names = [p["name"] for p in detail["players"]]
        assert names[0] == "Robin"
        assert "BookPass" not in names, names  # nobody at the table may read which model it is
        assert any(seat["kind"] == "llm" for record in web.httpd.games() for seat in record.seats)  # but it sits there
        assert len(names) == 4
    finally:
        book.stop()


# --- a new game -------------------------------------------------------------------


def test_new_game_basics_and_problems(web):
    add_dead_model(web)
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    wait_estimate(page)

    # the top three, in order
    labels = page.locator(".s-top label").all_inner_texts()
    assert labels[0] == "Map size" and labels[1] == "Players" and labels[2] == "AI thinking level"
    assert "12 lands" in page.get_by_role("button", name=re.compile("Small")).inner_text()
    assert page.get_by_role("button", name=re.compile("Medium")).get_attribute("aria-pressed") == "true"

    # more settings start closed
    assert page.locator("details.s-more").get_attribute("open") is None

    # the world preview shows a code even without map.js
    code = page.locator(".s-world-code-row input").input_value()
    assert len(code) >= 4
    page.get_by_role("button", name="Another world").click()
    page.wait_for_function("(old) => document.querySelector('.s-world-code-row input').value !== old", arg=code)

    # an AI seat makes the estimate real, and it changes with the settings
    seat_select(page, 2).select_option("llm")
    page.get_by_label("Seat 2: which model").select_option(label="Local (local)")
    page.wait_for_timeout(700)  # the check that follows the new AI seat
    before = page.locator(".s-estimate").text_content()
    assert "between" in before and not before.startswith("0 seconds"), before
    page.get_by_label("Number of players").select_option("6")
    page.wait_for_function("(old) => document.querySelector('.s-estimate').textContent !== old", arg=before)
    after = page.locator(".s-estimate").text_content()
    assert after != before
    assert page.locator(".s-seats .s-seat-card").count() == 6

    # a problem stands next to its setting, and Start says what is missing
    page.locator("details.s-more summary").click()
    territories = page.locator(".s-setting[data-setting='territories']")
    territories.locator("input").evaluate(
        "el => { el.value = '5'; el.dispatchEvent(new Event('change')); }")
    expect_problem = territories.locator(".s-problem")
    expect_problem.wait_for(timeout=8000)
    assert "12" in expect_problem.inner_text()
    assert page.get_by_role("button", name="Start").is_disabled()

    # presets and back to normal
    page.get_by_role("button", name="Quick", exact=True).click()
    page.wait_for_timeout(400)
    assert page.get_by_label("Number of players").input_value() == "2"
    page.get_by_role("button", name="Back to normal — every setting").click()
    page.wait_for_timeout(400)
    assert page.get_by_label("Number of players").input_value() == "4"
    assert_clean(web)


def test_new_game_screenshots(web):
    made = []
    for viewport in ((1280, 800), (820, 1180), (390, 844)):
        page = open_screen(web, "#/new", viewport)
        page.get_by_role("button", name="Start").wait_for(timeout=8000)
        wait_estimate(page)
        page.wait_for_timeout(150)
        made.append(web.screenshot_page(page, f"start-new-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 3


def test_new_game_create_with_a_friend_seat(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    wait_estimate(page)

    seat_select(page, 2).select_option("friend")
    page.get_by_label("Seat 1: name").fill("Robin")
    page.get_by_label("Seat 2: name").fill("Friend")
    start = page.get_by_role("button", name="Start")
    page.wait_for_function("() => !document.querySelector('button.s-start').disabled", timeout=8000)
    start.click()

    dialog = page.locator("dialog")
    dialog.wait_for(timeout=8000)
    code = dialog.locator(".s-room-code").inner_text().strip()
    assert re.fullmatch(r"[A-Z0-9]{6,12}", code), code
    assert "#/join/" in dialog.locator(".s-room-address").inner_text()
    dialog.get_by_role("button", name="Go to the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)

    game_id = page.url.split("#/game/")[1]
    entry = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id]", game_id)
    assert entry["host"] and entry["seat"] == 0
    status, room, _ = web.request("GET", f"/api/rooms/{code}")
    assert status == 200
    assert any(free["seat"] == 1 for free in room["free"])
    assert_clean(web)


# --- the model book -----------------------------------------------------------------


def test_models_screen_add_test_change_remove(web):
    page = open_screen(web, "#/models")
    page.get_by_role("heading", name="AI models").wait_for(timeout=5000)

    page.get_by_role("button", name="On my own computer or network").click()
    form = page.locator("section[aria-label='Add a model']")
    form.get_by_label("Name", exact=True).fill("Local")
    form.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    form.get_by_label("Model name").fill("m")
    form.get_by_role("button", name="Add the model").click()

    card = page.locator(".s-model-card").filter(has_text="Local")
    card.wait_for(timeout=8000)
    assert card.get_by_text("not tested").count() == 1

    card.get_by_role("button", name="Test").click()
    card.locator(".chip", has_text="unsuitable").wait_for(timeout=10000)  # nothing answers on port 9
    assert card.locator(".s-model-tested").inner_text().startswith("Last test:")

    card.get_by_role("button", name="Change").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Name", exact=True).fill("Local2")
    dialog.get_by_role("button", name="Make the new card").click()
    page.get_by_role("button", name="Change it").click()  # the confirm before the swap
    page.locator(".s-model-card").filter(has_text="Local2").wait_for(timeout=8000)
    assert page.locator(".s-model-card").filter(has_text=re.compile(r"\bLocal\b")).count() == 0

    page.locator(".s-model-card").filter(has_text="Local2").get_by_role("button", name="Remove").click()
    page.locator("dialog[open]").get_by_role("button", name="Remove", exact=True).click()  # the confirm dialog
    page.locator(".s-model-card").wait_for(state="detached", timeout=8000)
    assert_clean(web)


# --- saved games ------------------------------------------------------------------------


def test_saves_screen_lists_and_opens(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/saves")
    page.get_by_role("heading", name="Saved games").wait_for(timeout=5000)
    # this window holds the tokens, as the window that made the game does
    page.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}],
    )
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    assert card.get_by_role("button", name="Go on").count() == 1
    assert card.get_by_role("link", name="Watch again").get_attribute("href") == f"#/replay/{game['id']}"

    card.get_by_role("button", name="Go on").click()
    page.wait_for_url(re.compile(rf"#/game/{game['id']}"), timeout=8000)

    # a window with no token cannot take an open game: it says so
    page2 = open_screen(web, "#/saves")
    card2 = page2.locator(".s-save-card").filter(has_text=game["id"][:8])
    card2.wait_for(timeout=8000)
    card2.get_by_role("button", name="Go on").click()
    page2.get_by_text("open in another window").wait_for(timeout=8000)
    assert card2.get_by_role("button", name="Export").count() == 1
    assert page2.locator("input[type='file']").count() == 1
    assert_clean(web)


# --- join a friend ------------------------------------------------------------------------


def test_join_screen_normalizes_the_code_and_joins(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    code = game["room"]
    messy = f"  {code.lower()}  "  # spaces and small letters do not matter

    page = open_screen(web, f"#/join/{messy.strip()}")
    page.get_by_label("Room code").wait_for(timeout=5000)
    assert page.get_by_label("Room code").input_value() == code
    page.get_by_text("The seats still free").wait_for(timeout=8000)
    page.get_by_label("Your seat").select_option(value="1")
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Join the game").click()

    page.wait_for_url(re.compile(rf"#/game/{game['id']}"), timeout=8000)
    entry = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id]", game["id"])
    assert entry["seat"] == 1 and entry["token"]

    # a code that is not there says so
    page2 = open_screen(web, "#/join")
    page2.get_by_label("Room code").fill("ABCDEFGH")
    page2.get_by_role("button", name="Look it up").click()
    page2.get_by_text("No game with that code.").wait_for(timeout=8000)
    assert_clean(web)