"""Page attack 4 (report ATTACK-PAGE-6): getting into a game — quickstart.js,
start.js and after.js. Proven mistakes are @pytest.mark.xfail(strict=True);
everything else is a regression guard. Real server and browser, port 0."""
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


def record(web, game_id):
    return next(r for r in web.httpd.games() if r.id == game_id)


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


# ------------------------------------------------------------------ guards: damaged storage

def test_damaged_seat_with_numeric_name_is_dropped_not_shown(web):
    page = open_screen(web, "#/")
    page.evaluate("""() => localStorage.setItem('pactbreaker.new-seats', JSON.stringify([
      {kind: 'bot', bot: 'greedy', name: 42},
      {kind: 'bot', bot: 'greedy', name: 'Cleo'},
      {kind: 'bot', bot: 'greedy', name: 'Dan'}]))""")
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator(".s-seat-row").first.wait_for(timeout=5000)
    assert "The settings could not be loaded" not in page.locator("body").inner_text()
    assert page.locator(".s-seat-row").count() >= 2
    assert_clean(web)


def test_saved_name_of_only_spaces_is_not_prefilled(web):
    page = open_screen(web, "#/")
    page.evaluate("() => localStorage.setItem('pactbreaker.name', JSON.stringify('   '))")
    page.reload()
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    assert page.get_by_label("Your name").input_value() == ""
    assert_clean(web)


# ------------------------------------------------------------------ xfails: proven mistakes

def test_every_setting_link_stays_put_while_setting_up(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    delay_post(page, "/api/games", 900)
    page.get_by_role("button", name="Play now").click()
    page.locator(".q-play:disabled").wait_for(timeout=5000)
    page.get_by_role("link", name="New game with every setting").click()
    page.wait_for_timeout(1800)
    assert "#/new" in page.url, page.url


def test_changing_a_seat_while_starting_keeps_my_token(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    delay_post(page, "/api/games", 900)
    page.locator("button.s-start").click()
    page.wait_for_function("() => document.querySelector('button.s-start')?.textContent.includes('Starting')", timeout=5000)
    page.get_by_label("Seat 1: who sits here").select_option("bot")
    page.wait_for_timeout(1600)
    entry = page.evaluate("() => { const t = JSON.parse(localStorage.getItem('pactbreaker.tokens') || '{}'); return Object.values(t)[0] || null; }")
    assert entry and entry.get("seat") == 0 and entry.get("token"), entry


def test_damaged_saved_bot_name_does_not_render_blank(web):
    page = open_screen(web, "#/")
    page.evaluate("""() => localStorage.setItem('pactbreaker.new-seats', JSON.stringify([
      {kind: 'me', name: 'Robin'},
      {kind: 'bot', bot: 'not-a-bot', name: 'Ben'},
      {kind: 'bot', bot: 'greedy', name: 'Cleo'}]))""")
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    assert page.locator(".s-seat-row").nth(1).get_by_label("Seat 2: how this bot plays").input_value() != ""


def test_person_name_survives_switching_kind_and_back(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=5000)
    page.get_by_label("Seat 1: name at the table").fill("Zebra")
    page.get_by_label("Seat 1: who sits here").select_option("bot")
    page.wait_for_timeout(300)
    page.get_by_label("Seat 1: who sits here").select_option("me")
    page.wait_for_timeout(300)
    assert page.get_by_label("Seat 1: name at the table").input_value() == "Zebra"


def test_join_control_only_name_is_blocked_on_the_page(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=5000)
    page.evaluate("""() => {
      const input = document.querySelector('[aria-label="Your name"]');
      input.value = '\\u0001\\u0002';
      input.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_timeout(900)
    assert page.locator('.s-problem[role="alert"]:visible').count() == 1


# ------------------------------------------------------------------ replay guards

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


def test_replay_last_event_shows_no_time_left(web):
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
        for _ in range(5):
            page.get_by_role("button", name="Next event").click()
        position = page.locator(".a-position").inner_text()
        assert position.startswith("Event 6 of 6"), position
        assert "left" not in position, position
        assert page.get_by_role("button", name="Next event").is_disabled()
        assert page.get_by_role("button", name="Next important").is_disabled()
        assert page.get_by_role("button", name="Next betrayal").is_disabled()
    finally:
        page.unroute("**/api/games/**")
    assert_clean(web)


def test_replay_fits_phone_390(web):
    game = finished_game(web)
    page = web.new_page((390, 844), path=None)
    seed_tokens(page, web, game)
    page.goto(web.base_url + f"#/replay/{game['id']}")
    page.wait_for_selector(".a-map svg", timeout=8000)
    page.wait_for_timeout(300)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert_clean(web)


# ------------------------------------------------------------------ batch 2

def test_bad_world_code_blocks_start(web):
    page = open_screen(web, "#/new")
    page.wait_for_function("() => (document.querySelector('.s-world-code-row input')?.value || '').length >= 4", timeout=8000)
    code = page.locator(".s-world-code-row input")
    code.fill("not-a-world-code")
    code.press("Tab")
    page.locator(".s-world-draw .s-problem").wait_for(timeout=8000)
    before = len(web.httpd.games())
    page.get_by_text("This world code does not work").wait_for(timeout=4000)
    assert page.locator("button.s-start").is_disabled() and len(web.httpd.games()) == before
    assert page.locator(".s-world-code-row input").input_value() == "not-a-world-code"  # what was typed can be corrected
    page.get_by_role("button", name="Another world").click()  # the way out
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)


def test_join_lookup_does_not_hijack_after_leaving(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    status, joined, _ = web.request("POST", f"/api/rooms/{game['room']}/join", {"seat": 1, "name": "Robin"})
    assert status == 200, joined
    page = open_screen(web, "#/")
    page.evaluate("([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
                  [game["id"], {"seat": 1, "token": joined["token"]}])
    page.evaluate("(code) => { location.hash = '#/join/' + code; }", game["room"])
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)  # with the seat in this browser the link leads to the game
    page.evaluate("() => { location.hash = '#/'; }")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.route("**/api/rooms/**", lambda route: (time.sleep(0.9), route.continue_()) if route.request.method == "GET" else route.continue_())
    page.evaluate("(code) => { location.hash = '#/join/' + code; }", game["room"])
    page.wait_for_timeout(200)
    page.evaluate("() => { location.hash = '#/'; }")
    page.wait_for_timeout(1600)
    assert page.url.endswith("#/"), page.url


def test_leaving_while_starting_does_not_hijack_back(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start:not(:disabled)").wait_for(timeout=8000)
    delay_post(page, "/api/games", 900)
    page.locator("button.s-start").click()
    page.wait_for_function("() => document.querySelector('button.s-start')?.textContent.includes('Starting')", timeout=5000)
    page.evaluate("() => { location.hash = '#/'; }")
    page.wait_for_timeout(1600)
    assert page.url.endswith("#/"), page.url


def test_quickstart_name_survives_watch_round_trip(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    assert page.get_by_label("Your name").is_hidden()
    page.get_by_role("button", name=re.compile("^Computers")).click()
    assert page.get_by_label("Your name").input_value() == "Robin"
    assert_clean(web)


def test_scores_empty_page(web):
    page = open_screen(web, "#/scores")
    page.get_by_text("No scores yet").wait_for(timeout=8000)
    assert_clean(web)


def test_replay_unknown_id_shows_plain_panel(web):
    page = open_screen(web, "#/replay/no-such-game")
    page.get_by_text("This replay could not be loaded").wait_for(timeout=8000)
    assert page.locator("button", has_text="Try again").count() == 1
    assert_clean(web)


# ------------------------------------------------------------------ batch 3

def test_reloading_after_a_model_is_removed_shows_choose_a_model(web):
    ids = []
    for name in ("Alpha", "Beta"):
        status, data, _ = web.request(
            "POST", "/api/models", {"name": name, "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
            token=web.admin_token)
        assert status == 201, data
        ids.append(data["id"])
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.get_by_label("Seat 2: who sits here").select_option("llm")
    assert page.get_by_label("Seat 2: which model").input_value() == ids[0]
    status, _, _ = web.request("DELETE", f"/api/models/{ids[0]}", token=web.admin_token)
    assert status == 200
    page.reload()
    page.wait_for_function("() => document.querySelector('button.s-start')", timeout=8000)
    page.wait_for_timeout(800)
    select = page.get_by_label("Seat 2: which model")
    assert select.count() == 1 and select.input_value() == "", select.all_inner_texts() if select.count() else "no select"


def test_join_loser_can_take_the_other_free_seat(web):
    game = web.new_game(seats=["person", "person", "person"], open_seats=[1, 2],
                        settings={**make_settings("quick").to_dict(), "players": 3})
    pages = []
    for name in ("Robin", "Rachael"):
        page = open_screen(web, f"#/join/{game['room']}")
        page.get_by_role("button", name="Join the game").wait_for(timeout=5000)
        page.get_by_label("Your seat").select_option("1")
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
    pages[1].get_by_label("Your seat").wait_for(state="detached", timeout=5000)  # one free seat is no choice
    assert pages[1].get_by_label("Your name").input_value() == "Rachael"
    pages[1].get_by_role("button", name="Join the game").click()
    pages[1].wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert pages[1].evaluate(
        "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].seat", game["id"]) == 2
    assert_clean(web)


def test_friends_dialog_copy_code(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="1 friend", exact=True).click()
    page.get_by_role("group", name="And computers?").get_by_role("button", name="0 computers", exact=True).click()
    page.get_by_label("Your name").fill("Robin")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.get_by_role("button", name="Play now").click()
    page.get_by_role("heading", name="Seats for your friends").wait_for(timeout=8000)
    code = page.locator(".s-room-code").inner_text().strip()
    page.get_by_role("button", name="Copy the code").click()
    page.get_by_text("Copied.").wait_for(timeout=5000)
    assert page.evaluate("() => navigator.clipboard.readText()") == code
    assert_clean(web)


def test_watch_short_two_players_makes_a_12_land_game(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    page.get_by_role("group", name="How many players?").get_by_role("button", name="2 players", exact=True).click()
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_role("button", name="Watch now").click()
    page.wait_for_url(re.compile(r"#/(game|replay)/"), timeout=8000)
    game = record(web, page.url.rsplit("/", 1)[1])
    settings = game.game.state.settings
    assert (settings.players, settings.territories, settings.win_mode, settings.round_limit) == (2, 12, "round_limit", 10)
    assert_clean(web)


def test_replay_fast_play_advances(web):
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
        page.get_by_role("button", name="Fast", exact=True).click()
        page.get_by_role("button", name="Play", exact=True).click()
        page.wait_for_function("() => document.querySelector('.a-position')?.textContent.startsWith('Event 2')", timeout=3000)
    finally:
        page.unroute("**/api/games/**")
    assert_clean(web)


# ------------------------------------------------------------------ batch 4

def test_export_of_a_running_game_as_admin_downloads(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/saves")
    page.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}])
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    with page.expect_download(timeout=2500) as download_info:
        card.get_by_role("button", name="Export").click()
    assert download_info.value.suggested_filename.startswith("pactbreaker-")


def test_export_of_a_finished_game_as_a_seat_downloads(web):
    game = finished_game(web)
    page = open_screen(web, "#/saves")
    page.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"].get("0"), "host": game["host_token"]}])
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    with page.expect_download(timeout=4000) as download_info:
        card.get_by_role("button", name="Export").click()
    assert download_info.value.suggested_filename.startswith("pactbreaker-")


def test_seat_kind_survives_players_down_and_up(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.get_by_label("Seat 3: who sits here").select_option("llm")
    page.wait_for_timeout(300)
    page.get_by_label("Number of players").select_option("2")
    page.wait_for_timeout(300)
    page.get_by_label("Number of players").select_option("4")
    page.wait_for_timeout(300)
    assert page.get_by_label("Seat 3: who sits here").input_value() == "llm"


def test_join_code_with_hyphen_and_lowercase_works(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    messy = game["room"][:4].lower() + "-" + game["room"][4:].lower()
    page = open_screen(web, "#/join")
    page.get_by_label("Room code").fill(messy)
    page.get_by_role("button", name="Look it up").click()
    page.get_by_role("button", name="Join the game").wait_for(timeout=5000)
    assert page.get_by_label("Your name").count() == 1
    assert_clean(web)


def test_second_join_lookup_is_not_overwritten_by_first(web):
    game_a = web.new_game(seats=["person", "person"], open_seats=[1])
    game_b = web.new_game(seats=["person", "person"], open_seats=[1])
    assert game_a["id"] != game_b["id"]
    page = open_screen(web, "#/join")
    page.evaluate(
        """(slowCode) => {
          const orig = window.fetch;
          window.fetch = async (...args) => {
            if (String(args[0]).includes(slowCode) && (!args[1] || args[1].method !== 'POST')) {
              await new Promise(r => setTimeout(r, 900));
            }
            return orig(...args);
          };
        }""",
        game_a["room"])
    page.get_by_label("Room code").fill(game_a["room"])
    page.get_by_role("button", name="Look it up").click()
    page.get_by_label("Room code").fill(game_b["room"])
    page.get_by_role("button", name="Look it up").click()
    page.wait_for_timeout(1800)
    # both rooms are unnamed worlds, so tell them apart by which room a join would use:
    # the name field belongs to the last lookup rendered; joining must go to B's game
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=5000)
    assert page.url.endswith(game_b["id"]), page.url
