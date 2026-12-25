"""Tests for the start screens: the menu (#/), a new game (#/new), the AI model book
(#/models), saved games (#/saves) and joining a friend (#/join/CODE).

Headless Chromium against the real server (the `web` fixture), at 1280x800, 820x1180
and 390x844. Each test stays well under 15 s: no long model tests, no big maps.
"""

from __future__ import annotations

import json
import re
import threading
import time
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
    page.locator(".s-estimate").filter(has_text=re.compile(r"As fast|About")).first.wait_for(timeout=8000)


def seat_select(page, number):
    return page.get_by_label(f"Seat {number}: who sits here")


def seat_row(page, number):
    return page.locator(".s-seat-row").nth(number - 1)


def add_dead_model(web, name="Local"):
    status, data, _ = web.request(
        "POST", "/api/models",
        {"name": name, "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
        token=web.admin_token)
    assert status == 201, data
    return data["id"]


def square_map(name="Test Map", cols=3, rows=3):
    """A rows x cols grid of touching squares: a valid drawn map without the editor."""
    step = 100.0
    lands = []
    for r in range(rows):
        for c in range(cols):
            x, y = c * step, r * step
            lands.append({
                "name": f"L{r * cols + c}",
                "region": 0,
                "x": x + step / 2,
                "y": y + step / 2,
                "polygon": [[x, y], [x + step, y], [x + step, y + step], [x, y + step]],
            })
    return {"name": name, "lands": lands, "regions": [{"name": "R0"}], "sea": []}


# --- the menu -------------------------------------------------------------------


@pytest.mark.parametrize("whole", [True, False])
def test_somebody_without_the_host_link_can_paste_it_and_start(web, whole):
    page = web.new_page()
    page.get_by_role("link", name="Start a game").click()
    page.get_by_role("heading", name="Are you the host?").wait_for(timeout=5000)
    use = page.get_by_role("button", name="Use this link")
    use.click()
    page.get_by_text("Paste the host link first").wait_for(timeout=3000)
    page.get_by_label("Host link").fill(web.base_url + "#admin=wrong")
    use.click()
    page.get_by_text("This link does not fit this server").wait_for(timeout=5000)
    assert page.evaluate("localStorage.getItem('pactbreaker.admin')") is None  # a wrong key is not kept
    page.get_by_label("Host link").fill((web.base_url + "#admin=" if whole else " ") + web.admin_token + " ")
    page.get_by_label("Host link").press("Enter")
    page.get_by_role("button", name="Play now").wait_for(timeout=8000)  # the three steps, not the page with every setting


def test_menu_shows_the_right_choices(web):
    guest = web.new_page()
    guest.get_by_role("link", name="Join a friend").wait_for(timeout=5000)
    assert guest.get_by_role("button", name="Play now").count() == 0
    assert guest.get_by_role("link", name="New game").count() == 0
    assert guest.get_by_role("link", name="Start a game").count() == 1  # leads to the place for the host link
    assert guest.locator(".s-go-on").inner_text() == ""  # no game on this device: no card, no empty box

    admin = open_screen(web, "#/")
    admin.get_by_role("button", name="Play now").wait_for(timeout=5000)
    for label in ("New game", "Join a friend"):
        assert admin.get_by_role("link", name=label).count() == 1
    for label in ("AI models", "Saved games", "Scores", "Rules", "Look"):
        assert admin.get_by_role("button" if label == "Look" else "link", name=label).count() == 1
    assert admin.get_by_role("button", name="Play now").is_enabled()
    assert_clean(web)


def test_menu_go_on_card_shows_a_running_game(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/")
    page.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}],
    )
    page.reload()
    card = page.get_by_role("button", name=re.compile("Go on"))
    card.wait_for(timeout=8000)
    assert "Round 1 with Bot 2" in card.inner_text()
    card.click()
    page.wait_for_url(re.compile(rf"#/game/{game['id']}"), timeout=8000)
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
    play = page.get_by_role("button", name="Play now")
    play.wait_for(timeout=5000)
    play.click()
    page.get_by_text("Type the name the others will see").wait_for(timeout=3000)
    name = page.get_by_label("Your name")
    assert name.evaluate("e => e === document.activeElement")  # the cursor is already there
    assert web.request("GET", "/api/games", token=web.admin_token)[1]["games"] == []
    name.fill("Robin")
    assert page.get_by_text("Type the name the others will see").count() == 0 or page.locator(".q-start .s-problem").is_hidden()
    name.press("Enter")

    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    status, games, _ = web.request("GET", "/api/games", token=web.admin_token)
    assert status == 200 and len(games["games"]) == 1
    game_id = games["games"][0]["id"]
    status, detail, _ = web.request("GET", f"/api/games/{game_id}", token=page.evaluate(
        "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].token", game_id))
    assert status == 200
    assert detail["players"][0]["name"] == "Robin"
    kinds = [p["name"] for p in detail["players"][1:]]
    assert len(set(kinds)) == 3 and set(kinds) <= {"Ada", "Ben", "Cleo", "Dan"}  # simple bots under names that do not tell what they are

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
        page.get_by_label("Your name").fill("Robin")
        page.get_by_role("button", name="Play now").click()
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


def _started(web, page):
    page.wait_for_url(re.compile(r"#/(game|replay)/"), timeout=15000)
    return next(r for r in web.httpd.games() if r.id == page.url.rsplit("/", 1)[1])


@pytest.mark.parametrize("length, lands, mode", [("Short", 15, "round_limit"), ("Normal", 24, "last_standing"), ("Long", 48, "last_standing")])
def test_the_three_steps_make_the_game_they_say(web, length, lands, mode):
    page = open_screen(web, "#/")
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="2 opponents", exact=True).click()
    page.get_by_role("button", name=re.compile("^" + length)).click()
    page.get_by_label("Your name").fill("Ben")  # also the name of a usual opponent
    assert page.locator(".q-seat").all_inner_texts()[0].endswith("Ben") and page.locator(".q-seat").count() == 3
    page.get_by_role("button", name="Play now").click()
    settings = _started(web, page).game.state.settings
    assert (settings.players, settings.territories, settings.win_mode) == (3, lands, mode)
    if length == "Short":
        assert settings.round_limit == 10
    names = [p.name for p in web.httpd.games()[0].game.state.players]
    assert names[0] == "Ben" and len(set(names)) == 3
    # the choices are kept for the next time
    page.goto(web.base_url)
    page.get_by_role("button", name=re.compile("^" + length)).wait_for(timeout=5000)
    assert page.get_by_role("button", name=re.compile("^" + length)).get_attribute("aria-pressed") == "true"
    assert page.locator(".q-seat").count() == 3
    assert_clean(web)


def test_the_steps_keep_a_seat_for_each_friend(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="4 friends", exact=True).click()
    computers = page.get_by_role("group", name="And computers?")
    assert computers.get_by_role("button").all_inner_texts() == ["0", "1"]  # six seats at most
    assert computers.get_by_role("button", name="1 computer", exact=True).get_attribute("aria-pressed") == "true"
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Play now").click()
    page.get_by_role("heading", name="Seats for your friends").wait_for(timeout=10000)
    code = page.locator(".s-room-code").inner_text()
    guest = web.new_page()
    guest.goto(f"{web.base_url}/#/join/{code}")
    guest.get_by_text("The seats still free").wait_for(timeout=8000)
    page.get_by_role("button", name="Go to the game").click()
    record = _started(web, page)
    assert [s["kind"] for s in record.seats] == ["person"] * 5 + ["bot"]


def test_only_watching_needs_no_name(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    assert page.get_by_label("Your name").is_hidden()
    page.get_by_role("group", name="How many players?").get_by_role("button", name="2 players", exact=True).click()
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_role("button", name="Watch now").click()
    record = _started(web, page)
    assert [s["kind"] for s in record.seats] == ["bot", "bot"]
    # nothing tells who won before the end comes
    page.get_by_role("heading", name="Who will win?").wait_for(timeout=8000)
    assert not re.search(r"\bwon\b|\b1\. ", page.locator(".a-header").inner_text())
    assert page.locator(".a-timeline").is_hidden() and page.locator(".a-highlights").is_hidden()
    assert page.locator(".a-tab:visible").count() == 1
    assert page.get_by_role("button", name="Play on from here").count() == 0
    # the news list ends at the moment on the map, whatever is still to come
    page.get_by_role("button", name="Pause", exact=True).click()
    for _ in range(12):
        assert page.locator(".a-narration li").last.get_attribute("class") == "a-now"
        page.get_by_role("button", name="Next event").click(timeout=3000)
    assert page.get_by_role("button", name="Next betrayal").is_hidden()
    page.get_by_role("button", name="Show the result").click()
    page.get_by_role("heading", name=re.compile("won · |No winner")).wait_for(timeout=3000)
    assert page.locator(".a-narration li").last.get_attribute("class") != "a-now"
    assert page.get_by_role("button", name="Next betrayal").is_visible()
    assert page.locator(".a-timeline").is_visible() and page.locator(".a-chart-line").count() == 2
    assert page.get_by_role("button", name="Show the result").count() == 0
    assert_clean(web)


def test_the_steps_never_take_a_paid_model_by_themselves(web):
    book = BookModel()
    try:
        assert web.request("POST", "/api/models", {"name": "Paid", "url": book.url, "model": "bookpass", "cloud": True},
                           token=web.admin_token)[0] == 201
        page = open_screen(web, "#/")
        page.get_by_label("Your name").fill("Robin")
        page.get_by_role("button", name="Play now").click()
        assert [s["kind"] for s in _started(web, page).seats] == ["person", "bot", "bot", "bot"]
    finally:
        book.stop()


def test_every_setting_goes_on_from_the_steps(web):
    page = open_screen(web, "#/")
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="5 opponents", exact=True).click()
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("link", name="New game with every setting").click()
    page.get_by_role("button", name="Start", exact=True).wait_for(timeout=8000)
    page.locator(".s-now", has_text="6 players · 30 lands · ends after 10 rounds").wait_for(timeout=5000)
    assert page.get_by_label("Seat 1: name at the table").input_value() == "Robin"
    assert page.locator(".s-problem:visible").count() == 0
    assert_clean(web)


def test_only_a_typed_name_goes_on_to_every_setting_too(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("link", name="New game with every setting").click()
    seat = page.get_by_label("Seat 1: name at the table")
    seat.wait_for(timeout=8000)
    assert seat.input_value() == "Robin"


def test_after_a_failed_start_the_steps_work_again(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    page.route("**/api/games", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
    play = page.get_by_role("button", name="Play now")
    play.click()
    page.locator(".toast").first.wait_for(timeout=8000)
    page.wait_for_function("document.activeElement?.classList.contains('q-play')", timeout=5000)
    assert play.is_enabled() and page.get_by_label("Your name").is_enabled()
    page.unroute("**/api/games")
    play.click()
    _started(web, page)


def test_strange_choices_in_the_storage_do_no_harm(web):
    page = open_screen(web, "#/")
    for bad in ('"x"', "[1]", '{"who":"nobody","length":7,"computers":99,"friends":-3,"extra":"a","watched":null}', "null"):
        page.evaluate("v => localStorage.setItem('pactbreaker.quick-plan', v)", bad)
        page.reload()
        page.get_by_role("button", name="Play now").wait_for(timeout=5000)
        assert 2 <= page.locator(".q-seat").count() <= 6
    assert_clean(web)


@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_play_now_is_in_sight_without_scrolling(web, viewport):
    page = open_screen(web, "#/", viewport)
    for who in ("Computers", "Friends", "I only watch"):
        page.get_by_role("button", name=re.compile("^" + who)).click()
        box = page.locator(".q-play").bounding_box()
        assert box["y"] + box["height"] <= viewport[1], who


# --- a new game -------------------------------------------------------------------


def test_an_ai_thinks_as_hard_as_its_model_is_set(web):
    """Once the page sent its own highest level and a model set to 'low' thought for minutes."""
    book = BookModel()
    try:
        assert web.request("POST", "/api/models", {"name": "Quiet", "url": book.url, "model": "bookpass", "effort": "low",
                                                   "cloud": False}, token=web.admin_token)[0] == 201
        page = open_screen(web, "#/new")
        for seat in (1, 2, 3):
            seat_select(page, seat).select_option("llm")
            page.get_by_label(f"Seat {seat}: which model").select_option(label="Quiet (low)")
        seat_row(page, 3).get_by_role("button", name="More").click()
        page.get_by_label("Seat 3: thinking level").select_option("high")
        page.get_by_label("Seat 3: which model").get_by_text("Quiet (high)").wait_for(state="attached", timeout=3000)
        page.get_by_role("button", name="Start", exact=True).click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=12000)
        record = next(r for r in web.httpd.games() if any(s.get("model_id") for s in r.seats))
        assert [s.get("effort") for s in record.seats[:3]] == [None, None, "high"]
    finally:
        book.stop()


def test_new_game_basics_and_problems(web):
    add_dead_model(web)
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    wait_estimate(page)

    # bots and people only: the estimate says as fast as you play, not 0 seconds
    assert page.locator(".s-estimate").text_content().strip() == "As fast as you play."

    # the top three, in order
    labels = page.locator(".s-top label").all_inner_texts()
    assert labels[0] == "Map size" and labels[1] == "Players" and labels[2] == "How the game ends"
    assert page.get_by_role("button", name=re.compile("Medium")).get_attribute("aria-pressed") == "true"

    # more settings start closed
    assert page.locator("details.s-more").get_attribute("open") is None

    # the world preview shows a code even without map.js
    page.wait_for_function("() => (document.querySelector('.s-world-code-row input')?.value || '').length >= 4", timeout=8000)
    code = page.locator(".s-world-code-row input").input_value()
    page.get_by_role("button", name="Another world").click()
    page.wait_for_function("(old) => document.querySelector('.s-world-code-row input').value !== old", arg=code)

    # an AI seat makes the estimate real, and it changes with the settings
    seat_select(page, 2).select_option("llm")
    page.get_by_label("Seat 2: which model").select_option(label="Local (xhigh)")
    page.locator(".s-estimate").filter(has_text="Slowest").wait_for(timeout=8000)
    before = page.locator(".s-estimate").text_content()
    assert "Slowest" in before and not before.startswith("0 seconds"), before
    page.get_by_label("Number of players").select_option("6")
    page.wait_for_function("(old) => document.querySelector('.s-estimate').textContent !== old", arg=before)
    after = page.locator(".s-estimate").text_content()
    assert after != before
    assert page.locator(".s-seats .s-seat-row").count() == 6
    # six players get a bigger map: the boxes under More settings show the same numbers as the heading
    heading = page.locator(".s-group[data-group='World'] .s-group-line").text_content()
    boxes = [page.locator(f"#s-set-{name}").input_value() for name in ("territories", "regions")]
    assert heading.startswith(f"{boxes[0]} lands, {boxes[1]} groups"), (heading, boxes)

    # a problem stands next to its setting, and Start says what is missing
    page.locator("details.s-more > summary").click()
    page.locator(".s-group[data-group='World'] > summary").click()
    territories = page.locator(".s-setting[data-setting='territories']")
    territories.locator("input").evaluate(
        "el => { el.value = '5'; el.dispatchEvent(new Event('change')); }")
    expect_problem = territories.locator(".s-problem")
    expect_problem.wait_for(timeout=8000)
    assert expect_problem.inner_text() == "A map needs at least 12 lands, not 5."
    assert page.get_by_role("button", name="Start").is_disabled()
    assert "does not fit yet" in page.locator(".s-problems").inner_text()
    # from anywhere, also with everything folded, one click leads to it
    page.evaluate("document.querySelectorAll('details').forEach(box => { box.open = false; }); window.scrollTo(0, 0)")
    expect_problem.wait_for(state="hidden")
    web.screenshot_page(page, "problem-bar")
    page.get_by_role("button", name="Show it").click()
    expect_problem.wait_for(timeout=3000)
    assert territories.evaluate("row => row.contains(document.activeElement)")
    box = territories.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= page.locator(".s-bar").bounding_box()["y"]

    # presets and back to default: Quick, then territories back, then everything back
    page.get_by_role("button", name="Quick", exact=True).click()
    page.wait_for_timeout(400)
    assert page.get_by_label("Number of players").input_value() == "2"
    page.locator(".s-group[data-group='World'] > summary").click()
    page.locator(".s-setting[data-setting='territories']").get_by_role("button", name="Back to default").click()
    page.wait_for_timeout(400)
    assert page.get_by_role("button", name="Medium").get_attribute("aria-pressed") == "true"
    page.get_by_role("button", name="Reset everything").click()
    page.wait_for_timeout(400)
    assert page.get_by_label("Number of players").input_value() == "4"
    assert_clean(web)


def test_estimate_says_what_it_rests_on(web):
    add_dead_model(web)
    model = web.httpd.book.list()[0]
    line = "document.querySelector('.s-estimate').textContent"
    for known, words in ((False, "Only a guess"), (True, "Measured in earlier games.")):
        if known:
            web.httpd.pace_book.add(model["id"], model["effort"], 40, 4000)
        page = open_screen(web, "#/new")
        wait_estimate(page)
        seat_select(page, 2).select_option("llm")
        page.get_by_label("Seat 2: which model").select_option(label="Local (xhigh)")
        page.wait_for_function(f"(words) => {line}.includes('Slowest') && {line}.includes(words)", arg=words, timeout=8000)
        web.screenshot_page(page, f"estimate-{known}")
        page.close()


def test_a_game_of_only_bots_is_shown_from_its_first_move(web):
    page = open_screen(web, "#/new")
    page.get_by_label("Number of players").wait_for(timeout=8000)
    seat_select(page, 1).select_option("bot")
    page.get_by_role("button", name="Small, 20 lands").click()
    page.get_by_role("button", name="Start", exact=True).click()
    page.wait_for_url(re.compile(r"#/replay/"), timeout=12000)
    page.get_by_role("button", name="Pause", exact=True).wait_for(timeout=8000)  # it plays by itself
    page.get_by_text(re.compile(r"Event ([5-9]|1\d) of")).wait_for(timeout=12000)
    page.reload()
    page.get_by_role("button", name="Play", exact=True).wait_for(timeout=8000)  # once, not at every visit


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
    page.get_by_label("Seat 1: name at the table").fill("Robin")
    page.get_by_label("Seat 2: name at the table").fill("Friend")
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


def test_new_game_personality_under_more(web):
    add_dead_model(web)
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)

    seat_select(page, 2).select_option("llm")
    row = seat_row(page, 2)
    row.get_by_role("button", name="More").click()
    page.get_by_label("Seat 1: name at the table").fill("Robin")
    personality = page.get_by_label("Seat 2: personality")
    personality.wait_for(timeout=5000)
    options = personality.locator("option").all_inner_texts()
    assert options[:2] == ["None", "Random"]
    assert "cautious" in options and "opportunist" in options and "Own words" in options

    personality.select_option("Own words")
    words = page.get_by_label("Seat 2: personality in your own words")
    words.wait_for(timeout=5000)
    words.fill("a careful fox")

    seat_select(page, 3).select_option("llm")
    seat_row(page, 3).get_by_role("button", name="More").click()
    page.get_by_label("Seat 3: personality").select_option("Random")

    page.get_by_role("button", name="Start").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    record = web.httpd.games()[0]
    seats = record.seats
    assert seats[1].get("personality") == "a careful fox"
    assert seats[2].get("personality") in {
        "cautious", "bold", "loyal", "schemer", "trader", "avenger", "diplomat", "opportunist"}
    assert_clean(web)


def test_new_game_changed_badge_and_search(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator("details.s-more > summary").click()
    page.locator(".s-group[data-group='Armies'] > summary").click()

    start_pool = page.locator(".s-setting[data-setting='start_pool']")
    badge = start_pool.locator(".s-changed-badge")
    assert badge.is_hidden()
    assert start_pool.get_by_role("button", name="Back to default").is_hidden()
    start_pool.locator("input").evaluate(
        "el => { el.value = '5'; el.dispatchEvent(new Event('change')); }")
    assert badge.is_visible()
    assert start_pool.get_by_role("button", name="Back to default").is_visible()
    start_pool.get_by_role("button", name="Back to default").click()
    assert badge.is_hidden()
    assert start_pool.get_by_role("button", name="Back to default").is_hidden()

    # the search field keeps only the rows it matches, old words included
    page.get_by_label("Search settings").fill("armies")
    assert start_pool.is_visible()
    assert page.locator(".s-setting[data-setting='attack_dice']").is_hidden()
    page.get_by_label("Search settings").fill("territory divisor")
    assert page.locator(".s-setting[data-setting='territory_divisor']").is_visible()
    page.get_by_label("Search settings").fill("")
    assert page.locator(".s-setting[data-setting='attack_dice']").is_visible()
    assert_clean(web)


def test_new_game_own_map(web):
    status, data, _ = web.request("POST", "/api/maps", square_map(), token=web.admin_token)
    assert status == 201, data
    map_id = data["id"]

    page = open_screen(web, "#/")
    page.evaluate("id => localStorage.setItem('pactbreaker.map', JSON.stringify(id))", map_id)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.get_by_label("Which world").wait_for(timeout=8000)
    page.get_by_label("Seat 1: name at the table").fill("Robin")

    # the handed-over map is chosen
    assert page.get_by_label("Which world").input_value() == map_id

    # the size choice is replaced by its number of lands, and the player cap is said
    assert "9 lands, from the map editor" in page.locator(".s-top").inner_text()
    assert page.get_by_role("button", name="Small").count() == 0
    players = page.get_by_label("Number of players")
    assert players.locator("option").all_inner_texts() == ["2", "3"]
    assert "at most 3 players" in page.locator(".s-top").inner_text()
    assert page.locator(".s-seats .s-seat-row").count() == 3

    page.get_by_role("button", name="Start").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    # the handoff is cleared once the new game screen is left
    page.wait_for_function("JSON.parse(localStorage.getItem('pactbreaker.map')) === null", timeout=5000)
    record = web.httpd.games()[0]
    assert record.title == "Test Map"  # the drawn map made the world
    assert len(record.seats) == 3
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
    # adding runs the test by itself: nothing answers on port 9
    card.locator(".chip", has_text="unsuitable").wait_for(timeout=10000)
    assert card.locator(".s-model-tested").inner_text().startswith("Last test:")

    card.get_by_role("button", name="Test").click()
    card.locator(".chip", has_text="unsuitable").wait_for(timeout=10000)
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


class FinderPair:
    """A stand-in that reports two models, and nothing for a chat question."""

    daemon_threads = True

    def __init__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/v1/models"):
                    self._send(200, {"data": [{"id": "alpha-one"}, {"id": "beta-two"}]})
                else:
                    self._send(404, {"error": "no"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                self._send(404, {"error": "no"})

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


def open_add_form(page, cloud=False):
    page.get_by_role("button", name="A cloud service" if cloud else "On my own computer or network").click()
    return page.locator("section[aria-label='Add a model']")


def test_models_finder_one_model_fills_in_and_suggests_a_name(web):
    book = BookModel()
    try:
        page = open_screen(web, "#/models")
        page.get_by_role("heading", name="AI models").wait_for(timeout=5000)
        assert "AI models are the minds your AI players play with." in page.locator(".s-models").inner_text()
        form = open_add_form(page)
        assert form.locator(".field > label").all_inner_texts() == [
            "Address", "Model name", "Name", "Thinking level"]
        form.get_by_label("Address").fill(book.url[len("http://"):])  # no http://: added by itself
        page.wait_for_function("() => document.querySelector('[aria-label=\"Address\"]').value.startsWith('http://')")
        form.locator(".s-find-status").filter(has_text="Found: bookpass").wait_for(timeout=8000)
        assert not form.get_by_label("Model name").is_visible()
        assert form.get_by_label("Found models").input_value() == "bookpass"
        assert form.get_by_label("Name", exact=True).input_value() == "Bookpass"
        form.get_by_role("button", name="Add the model").click()
        card = page.locator(".s-model-card").filter(has_text="Bookpass")
        card.wait_for(timeout=10000)
        card.locator(".chip", has_text="ready").wait_for(timeout=12000)
        assert_clean(web)
    finally:
        book.stop()


def test_models_finder_two_models_choose_then_type_myself(web):
    pair = FinderPair()
    try:
        page = open_screen(web, "#/models")
        form = open_add_form(page)
        form.get_by_label("Address").fill(pair.url)
        form.locator(".s-find-status").filter(has_text="Found: alpha-one, beta-two").wait_for(timeout=8000)
        found = form.get_by_label("Found models")
        assert found.locator("option").all_inner_texts() == ["Choose a model", "alpha-one", "beta-two"]
        assert form.get_by_label("Name", exact=True).input_value() == ""
        found.select_option(label="beta-two")
        assert form.get_by_label("Name", exact=True).input_value() == "Beta two"
        form.get_by_role("button", name="Type a name myself").click()
        assert form.get_by_label("Model name").is_visible()
        assert form.get_by_label("Model name").input_value() == "beta-two"
        form.get_by_label("Model name").fill("custom-name")
        # going back to the address without changing it must not bring the list back over the typed name
        form.get_by_label("Address").focus()
        form.get_by_label("Name", exact=True).focus()
        page.wait_for_timeout(900)
        assert form.get_by_label("Model name").input_value() == "custom-name"
        assert form.get_by_label("Model name").is_visible()
        form.get_by_role("button", name="Add the model").click()
        page.locator(".s-model-card").filter(has_text="Beta two").wait_for(timeout=10000)
        assert_clean(web)
    finally:
        pair.stop()


def test_models_finder_cloud_waits_for_key_and_keeps_its_key_note(web):
    book = BookModel()
    try:
        page = open_screen(web, "#/models")
        form = open_add_form(page, cloud=True)
        assert form.locator(".field > label").all_inner_texts() == [
            "Address", "Key", "Model name", "Name", "Thinking level"]
        assert "never shown again" in form.inner_text()
        form.get_by_label("Address").fill(book.url)
        page.wait_for_timeout(800)
        assert form.locator(".s-find-status").inner_text().strip() == ""
        form.get_by_label("Key").fill("a-test-key")
        form.locator(".s-find-status").filter(has_text="Found: bookpass").wait_for(timeout=8000)
        form.get_by_role("button", name="Add the model").click()
        card = page.locator(".s-model-card").filter(has_text="Bookpass")
        card.wait_for(timeout=10000)
        assert "Cloud service" in card.inner_text()
        assert_clean(web)
    finally:
        book.stop()


def test_models_finder_dead_address_shows_plain_words_and_keeps_input(web):
    page = open_screen(web, "#/models")
    form = open_add_form(page)
    form.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    form.locator(".s-find-status").filter(has_text="Nothing answers at this address").wait_for(timeout=8000)
    assert form.get_by_label("Model name").is_visible()
    assert form.get_by_label("Name", exact=True).input_value() == ""
    assert_clean(web)


def test_models_finder_screenshots(web):
    book = BookModel()
    try:
        made = []
        for viewport in ((1280, 800), (820, 1180), (390, 844)):
            page = open_screen(web, "#/models", viewport)
            form = open_add_form(page)
            form.get_by_label("Address").fill(book.url)
            form.locator(".s-find-status").filter(has_text="Found: bookpass").wait_for(timeout=8000)
            page.wait_for_timeout(150)
            made.append(web.screenshot_page(page, f"start-models-finder-{viewport[0]}x{viewport[1]}"))
        assert len(made) == 3
        assert_clean(web)
    finally:
        book.stop()


def test_new_game_offers_to_add_a_model_and_keeps_the_table(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)

    seat_select(page, 2).select_option("llm")
    page.get_by_label("Seat 1: name at the table").fill("Robin")
    row = seat_row(page, 2)
    row.get_by_role("button", name="Add a model").click()  # the book is empty: add one from here
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Name", exact=True).fill("Local")
    dialog.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    dialog.get_by_label("Model name").fill("m")
    dialog.get_by_role("button", name="Add the model").click()

    # the table is still filled in, and the new model sits in the seat
    row = seat_row(page, 2)
    row.get_by_label("Seat 2: which model").wait_for(timeout=8000)
    assert row.get_by_label("Seat 2: which model").input_value() != ""
    assert page.get_by_role("button", name="Start").is_enabled()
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
    assert card.get_by_role("link", name="Watch").get_attribute("href") == f"#/replay/{game['id']}"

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
    for _ in range(60):  # one where the host begins: the friend has to wait
        game = web.new_game(seats=["person", "person"], open_seats=[1])
        if next(r for r in web.httpd.games() if r.id == game["id"]).game.state.turn.seat == 0:
            break
    code = game["room"]
    messy = f"  {code.lower()}  "  # spaces and small letters do not matter

    page = open_screen(web, f"#/join/{messy.strip()}")
    join = page.get_by_role("button", name="Join the game")
    join.wait_for(timeout=8000)
    page.get_by_role("heading", name="You are invited").wait_for(timeout=3000)
    # the link brought the code and there is one free seat: only the name is asked
    assert page.get_by_label("Room code").is_hidden() and page.get_by_label("Your seat").count() == 0
    join.click()
    page.get_by_text("Type the name the others will see.").wait_for(timeout=3000)
    name = page.get_by_label("Your name")
    assert name.evaluate("e => e === document.activeElement")
    name.fill("Robin")
    name.press("Enter")

    page.wait_for_url(re.compile(rf"#/game/{game['id']}"), timeout=8000)
    entry = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id]", game["id"])
    assert entry["seat"] == 1 and entry["token"]

    page.get_by_text("Your lands are the bright ones with ◆.").wait_for(timeout=8000)

    # a link that does not work shows the place for the code
    page3 = open_screen(web, "#/join/QQQQQQQQ")
    page3.get_by_text("No game with that code.").wait_for(timeout=8000)
    assert page3.get_by_label("Room code").input_value() == "QQQQQQQQ" and page3.get_by_label("Room code").is_visible()

    # a code that is not there says so
    page2 = open_screen(web, "#/join")
    page2.get_by_label("Room code").fill("ABCDEFGH")
    page2.get_by_role("button", name="Look it up").click()
    page2.get_by_text("No game with that code.").wait_for(timeout=8000)
    assert_clean(web)

def test_the_map_grows_with_the_table(web):
    page = open_screen(web, "#/new")
    players = page.get_by_label("Number of players")
    players.wait_for(timeout=8000)
    page.get_by_role("button", name="Small, 20 lands").click()
    for count, lands in (("6", 30), ("3", 15), ("2", 12), ("4", 20)):
        page.get_by_label("Number of players").select_option(count)
        button = page.get_by_role("button", name=f"Small, {lands} lands")
        button.wait_for(timeout=5000)
        assert button.get_attribute("aria-pressed") == "true"
    assert page.get_by_text("20 lands, about 5 for each player.").count() == 1
    # a number of my own is left alone, but the page says what it means
    page.locator("details.s-more > summary, .s-more summary").first.click()
    page.locator(".s-group[data-group='World'] > summary").click()
    lands = page.locator(".s-setting[data-setting='territories'] input")
    lands.fill("14")
    lands.press("Enter")
    page.get_by_text("That is tight: somebody may be out in the first round.").wait_for(timeout=5000)
    page.get_by_label("Number of players").select_option("3")
    page.get_by_text("14 lands, about 4 for each player.").wait_for(timeout=5000)
    assert_clean(web)


def test_start_right_after_a_change_is_never_lost(web):
    """While the server looked at the settings, Start was off for a moment and swallowed the click."""
    page = open_screen(web, "#/new")
    start = page.locator("button.s-start")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    page.route("**/api/settings/check", lambda route: (time.sleep(0.4), route.continue_()))
    page.locator(".s-seats input[type=text]").first.fill("Robin")
    start.hover()
    page.mouse.down()  # leaves the field: the settings are checked again
    page.wait_for_timeout(120)
    page.mouse.up()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)


def test_start_waits_for_the_check_and_does_not_start_a_wrong_game(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    asked = []
    page.on("request", lambda request: asked.append(request.url) if request.method == "POST" and request.url.endswith("/api/games") else None)
    page.route("**/api/settings/check", lambda route: (time.sleep(0.4), route.fulfill(
        json={"problems": ["a map needs at least 12 territories, got 3"], "estimate": None})))
    page.evaluate("""() => {
        document.querySelector("button[aria-label='Small, 20 lands']").click();
        document.querySelector("button.s-start").click();
    }""")
    page.wait_for_timeout(1500)
    assert asked == [] and "#/new" in page.url
    assert page.locator("button.s-start").is_disabled()


def test_start_right_after_a_new_size_plays_the_world_of_that_size(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    page.evaluate("""() => {
        document.querySelector("button[aria-label='Small, 20 lands']").click();
        document.querySelector('button.s-start').click();
    }""")
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    game = web.httpd.find(page.url.split("#/game/")[1].split("/")[0]).game
    assert len(game.state.owner) == game.state.settings.territories == 20
