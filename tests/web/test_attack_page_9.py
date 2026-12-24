"""Page attack 5 (report ATTACK-PAGE-8): getting into a game — quickstart.js,
start.js and after.js. Proven mistakes are @pytest.mark.xfail(strict=True);
everything else is a regression guard. Real server and browser, port 0.
Each test is kept under 3 s in practice; pytest.mark.timeout(40) is the hard
limit, as in the earlier rounds."""
from __future__ import annotations

import json
import re
import time

import pytest

from pactbreaker.settings import make as make_settings

pytestmark = pytest.mark.timeout(40)


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def open_screen(web, hash_path, viewport=(1280, 800), admin=True):
    page = web.new_page(viewport, path="#/")
    if admin:
        page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if hash_path and hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    else:
        page.reload()
    page.wait_for_load_state("domcontentloaded")
    return page


def delay_post(page, fragment, ms):
    page.evaluate(
        """([fragment, ms]) => {
          const orig = window.fetch;
          window.fetch = async (...args) => {
            if (String(args[0]).includes(fragment) && (args[1] || {}).method === 'POST') {
              await new Promise(r => setTimeout(r, ms));
            }
            return orig(...args);
          };
        }""",
        [fragment, ms])


def wait_over(web, game, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
        if status == 200 and data.get("phase") == "over":
            return data
        time.sleep(0.15)
    raise AssertionError("the bot game did not finish in time")


def finished_game(web, seats=("greedy", "defender")):
    settings = {**make_settings("quick").to_dict(), "players": len(seats),
                "win_mode": "round_limit", "round_limit": 1}
    game = web.new_game(list(seats), settings=settings)
    wait_over(web, game)
    return game


def seed_tokens(page, web, game, seat=0):
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        "([admin, id, host, seatTokens, seat]) => localStorage.setItem('pactbreaker.tokens', "
        "JSON.stringify({[id]: {seat, token: seatTokens[String(seat)] || null, host}}))",
        [web.admin_token, game["id"], game.get("host_token"), game.get("seat_tokens", {}), seat])


def _serve_view(page, game, view):
    def handle(route):
        url = route.request.url
        if url.endswith(f"/api/games/{game['id']}") and route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(view))
        elif url.endswith(f"/api/games/{game['id']}/thoughts"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"thoughts": []}))
        else:
            route.continue_()
    page.route("**/api/games/**", handle)


# ------------------------------------------------------------------ proven mistakes (xfail)

def test_person_name_survives_kind_round_trip_and_reload(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=5000)
    page.get_by_label("Seat 1: name at the table").fill("Zebra")
    page.get_by_label("Seat 1: who sits here").select_option("bot")
    page.wait_for_timeout(300)
    page.reload()
    page.locator("button.s-start").wait_for(timeout=5000)
    page.get_by_label("Seat 1: who sits here").select_option("me")
    page.wait_for_timeout(300)
    assert page.get_by_label("Seat 1: name at the table").input_value() == "Zebra"


def test_add_a_seat_after_shrinking_restores_the_stashed_seat(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=5000)
    page.get_by_label("Seat 3: who sits here").select_option("llm")
    page.wait_for_timeout(300)
    page.get_by_label("Number of players").select_option("2")
    page.wait_for_timeout(300)
    assert page.locator(".s-seat-row").count() == 2
    page.get_by_role("button", name="Add a seat").click()
    page.wait_for_timeout(300)
    assert page.locator(".s-seat-row").count() == 3
    assert page.get_by_label("Seat 3: who sits here").input_value() == "llm"


def test_watched_count_survives_a_trip_through_computers(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    page.get_by_role("group", name="How many players?").get_by_role("button", name="6 players", exact=True).click()
    page.get_by_role("button", name=re.compile("^Computers")).click()
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="1 opponent", exact=True).click()
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    pressed = page.get_by_role("group", name="How many players?").locator("[aria-pressed='true']").inner_text()
    assert pressed == "6", pressed


def test_quickstart_leave_and_return_does_not_hijack(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    delay_post(page, "/api/games", 700)
    page.get_by_role("button", name="Play now").click()
    page.locator(".q-play:disabled").wait_for(timeout=5000)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.wait_for_timeout(150)
    page.evaluate("() => { location.hash = '#/'; }")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.wait_for_timeout(1300)
    assert page.url.endswith("#/"), page.url


def test_start_leave_and_return_to_new_does_not_hijack(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=5000)
    delay_post(page, "/api/games", 700)
    page.locator("button.s-start").click()
    page.wait_for_function("() => document.querySelector('button.s-start')?.textContent.includes('Starting')", timeout=5000)
    page.evaluate("() => { location.hash = '#/'; }")
    page.wait_for_timeout(150)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator("button.s-start").wait_for(timeout=5000)
    page.wait_for_timeout(1300)
    assert page.url.endswith("#/new"), page.url


# ------------------------------------------------------------------ guards: quickstart / new game

def test_person_name_survives_bot_then_llm_then_me(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=5000)
    page.get_by_label("Seat 1: name at the table").fill("Zebra")
    page.get_by_label("Seat 1: who sits here").select_option("bot")
    page.wait_for_timeout(200)
    page.get_by_label("Seat 1: who sits here").select_option("llm")
    page.wait_for_timeout(200)
    page.get_by_label("Seat 1: who sits here").select_option("me")
    page.wait_for_timeout(200)
    assert page.get_by_label("Seat 1: name at the table").input_value() == "Zebra"
    assert_clean(web)


def test_handover_to_every_setting_and_back_keeps_the_table(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="1 friend", exact=True).click()
    page.get_by_role("group", name="And computers?").get_by_role("button", name="0 computers", exact=True).click()
    page.get_by_role("link", name="New game with every setting").click()
    page.locator(".s-seat-row").nth(1).wait_for(timeout=8000)
    assert page.locator(".s-seat-row").count() == 2
    page.evaluate("() => { location.hash = '#/'; }")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator(".s-seat-row").nth(1).wait_for(timeout=8000)
    assert page.locator(".s-seat-row").count() == 2
    assert_clean(web)


def test_model_removed_before_start_blocks_start(web):
    ids = []
    for name in ("Alpha", "Beta"):
        status, data, _ = web.request(
            "POST", "/api/models", {"name": name, "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
            token=web.admin_token)
        assert status == 201, data
        ids.append(data["id"])
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    page.get_by_label("Seat 2: who sits here").select_option("llm")
    assert page.get_by_label("Seat 2: which model").input_value() == ids[0]
    before = len(web.httpd.games())
    status, _, _ = web.request("DELETE", f"/api/models/{ids[0]}", token=web.admin_token)
    assert status == 200
    page.locator("button.s-start").click()
    page.wait_for_function("() => document.querySelector('button.s-start') && !document.querySelector('button.s-start').textContent.includes('Starting')", timeout=5000)
    page.wait_for_function("() => document.querySelector('[aria-label=\"Seat 2: which model\"]')?.value === ''", timeout=5000)
    assert len(web.httpd.games()) == before
    assert_clean(web)


def test_friends_dialog_copy_link(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="1 friend", exact=True).click()
    page.get_by_role("group", name="And computers?").get_by_role("button", name="0 computers", exact=True).click()
    page.get_by_label("Your name").fill("Robin")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.get_by_role("button", name="Play now").click()
    page.get_by_role("heading", name="Seats for your friends").wait_for(timeout=8000)
    code = page.locator(".s-room-code").inner_text().strip()
    page.get_by_role("button", name="Copy the link").click()
    page.get_by_text("Copied.").wait_for(timeout=5000)
    # the copied text is the join address for this code, whatever the origin is
    assert page.evaluate("() => navigator.clipboard.readText()").endswith(f"#/join/{code}")
    assert_clean(web)


def test_start_page_fits_phone_390(web):
    page = open_screen(web, "#/", (390, 844))
    page.locator(".q-play").wait_for(timeout=8000)
    page.wait_for_timeout(200)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert_clean(web)


# ------------------------------------------------------------------ guards: joining

def test_join_wrong_code_says_so(web):
    page = open_screen(web, "#/join")
    page.get_by_label("Room code").fill("ZZZZZZZZ")
    page.get_by_role("button", name="Look it up").click()
    page.get_by_text("No game with that code.").wait_for(timeout=8000)
    assert_clean(web)


def test_join_full_game_says_every_seat_is_taken(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    status, _, _ = web.request("POST", f"/api/rooms/{game['room']}/join", {"seat": 1, "name": "Robin"})
    assert status == 200
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_text("Every seat is taken").wait_for(timeout=8000)
    assert_clean(web)


def test_join_keeps_a_40_letter_name(web):
    game = web.new_game(seats=["person", "person", "person"], open_seats=[1, 2])
    status, first, _ = web.request("POST", f"/api/rooms/{game['room']}/join",
                                   {"seat": 1, "name": "Robin"})
    assert status == 200, first
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=5000)  # one free seat: no seat choice
    page.get_by_label("Your name").fill("R" * 40)
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert page.evaluate(
        "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].seat", game["id"]) == 2
    assert_clean(web)


def test_two_people_joining_the_same_seat_at_once_leave_one_with_it(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    pages = []
    for name in ("Robin", "Rachael"):
        page = open_screen(web, f"#/join/{game['room']}")
        page.get_by_role("button", name="Join the game").wait_for(timeout=5000)
        page.get_by_label("Your name").fill(name)
        page.evaluate(
            """() => {
              const orig = window.fetch;
              window.fetch = async (...args) => {
                if (String(args[0]).includes('/join') && (args[1] || {}).method === 'POST') {
                  await new Promise(r => setTimeout(r, 700));
                }
                return orig(...args);
              };
            }""")
        pages.append(page)
    pages[0].get_by_role("button", name="Join the game").click()
    pages[0].wait_for_timeout(250)
    pages[1].get_by_role("button", name="Join the game").click()
    pages[1].get_by_text("this seat is taken").wait_for(timeout=8000)
    assert pages[0].evaluate(
        "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))?.[id]?.seat", game["id"]) == 1
    assert_clean(web)


# ------------------------------------------------------------------ guards: replay (after.js)

def test_replay_round_and_time_left_at_all_three_speeds(web):
    game = finished_game(web)
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200 and view["events"]
    copies = max(1, -(-240 // len(view["events"])))
    view = {**view, "events": view["events"] * copies}
    total = len(view["events"])
    assert total >= 240
    page = web.new_page(path=None)
    seed_tokens(page, web, game)
    _serve_view(page, game, view)
    try:
        page.goto(web.base_url + f"#/replay/{game['id']}")
        page.wait_for_selector(".a-map svg", timeout=8000)
        def expected(ms):
            left = round(((total - 1) * ms) / 1000)
            return "under 1 min left" if left < 60 else f"{round(left / 60)} min left"
        for label, ms in (("Slow", 800), ("Normal", 400), ("Fast", 200)):
            page.get_by_role("button", name=label, exact=True).click()
            page.wait_for_function(
                "(want) => document.querySelector('.a-position')?.textContent.includes(want)",
                arg=expected(ms), timeout=8000)
            assert page.locator(".a-position").inner_text().startswith("Event 1 of ")
        page.get_by_role("button", name="Next event").click()
        assert "Round 1 of 1" in page.locator(".a-position").inner_text()
    finally:
        page.unroute("**/api/games/**")
    assert_clean(web)


def test_replay_changing_speed_while_playing_changes_the_pace(web):
    game = finished_game(web)
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200 and len(view["events"]) >= 6
    view = {**view, "events": view["events"][:6]}
    page = web.new_page(path=None)
    seed_tokens(page, web, game)
    _serve_view(page, game, view)
    try:
        page.goto(web.base_url + f"#/replay/{game['id']}")
        page.wait_for_selector(".a-map svg", timeout=8000)
        page.get_by_role("button", name="Play", exact=True).click()
        page.wait_for_function("() => document.querySelector('.a-position')?.textContent.startsWith('Event 2')", timeout=3000)
        page.get_by_role("button", name="Fast", exact=True).click()
        page.wait_for_function("() => document.querySelector('.a-position')?.textContent.startsWith('Event 3')", timeout=1200)
    finally:
        page.unroute("**/api/games/**")
    assert_clean(web)
