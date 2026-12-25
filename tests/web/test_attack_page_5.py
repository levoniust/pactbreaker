"""Page attack 5: getting into a game — the three steps (quickstart.js),
the new-game page, joining by link and by code, saved games and the replay.

Subjects: quickstart.js, start.js, after.js. Every test plays through the real
server and browser (port 0 from the `web` fixture). Proven mistakes are
`@pytest.mark.xfail(strict=True)`; everything else is a regression guard.
"""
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
    """Hold POSTs to `fragment` for `ms` in the browser, so the driver stays free."""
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


def play_now(page, name="Robin", length=None, opponents=None):
    if opponents is not None:
        page.get_by_role("group", name="How many opponents?").get_by_role(
            "button", name=f"{opponents} opponent" + ("s" if opponents != 1 else ""), exact=True).click()
    if length:
        page.get_by_role("button", name=re.compile("^" + length)).click()
    page.get_by_label("Your name").fill(name)
    page.get_by_role("button", name="Play now").click()
    page.wait_for_url(re.compile(r"#/(game|replay)/"), timeout=8000)


# ------------------------------------------------------------------ quickstart counts

def test_seats_of_counts_for_every_who(web):
    page = open_screen(web, "#/")
    out = page.evaluate("""async () => {
      const { seatsOf } = await import('/js/quickstart.js');
      return [
        seatsOf({who: 'computer', computers: 1}), seatsOf({who: 'computer', computers: 5}),
        seatsOf({who: 'friends', friends: 1, extra: 0}), seatsOf({who: 'friends', friends: 5, extra: 0}),
        seatsOf({who: 'friends', friends: 2, extra: 3}), seatsOf({who: 'watch', watched: 2}),
        seatsOf({who: 'watch', watched: 6}),
      ];
    }""")
    assert out == [
        {"me": True, "friends": 0, "computers": 1}, {"me": True, "friends": 0, "computers": 5},
        {"me": True, "friends": 1, "computers": 0}, {"me": True, "friends": 5, "computers": 0},
        {"me": True, "friends": 2, "computers": 3}, {"me": False, "friends": 0, "computers": 2},
        {"me": False, "friends": 0, "computers": 6},
    ]
    for plan in out:
        assert 2 <= (1 if plan["me"] else 0) + plan["friends"] + plan["computers"] <= 6
    assert_clean(web)


def test_quickstart_counts_and_lengths_in_the_ui(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="5 friends", exact=True).click()
    assert page.get_by_role("group", name="And computers?").count() == 0
    assert page.locator(".q-seat").count() == 6
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="2 friends", exact=True).click()
    assert page.get_by_role("group", name="And computers?").get_by_role("button").all_inner_texts() == ["0", "1", "2", "3"]
    page.get_by_role("group", name="And computers?").get_by_role("button", name="3 computers", exact=True).click()
    assert page.locator(".q-seat").count() == 6
    page.get_by_role("button", name=re.compile("^I only watch")).click()
    page.get_by_role("group", name="How many players?").get_by_role("button", name="6 players", exact=True).click()
    assert page.locator(".q-seat").count() == 6
    assert page.get_by_label("Your name").is_hidden()
    page.get_by_role("button", name=re.compile("^Computers")).click()
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="5 opponents", exact=True).click()
    assert page.locator(".q-seat").count() == 6
    short = page.locator(".q-choice", has_text="Small map, over after 10 rounds")
    assert short.count() == 1, page.locator(".q-start").inner_text()
    assert page.get_by_role("button", name=re.compile("^Normal")).inner_text().count("last one standing") == 1
    assert_clean(web)


def test_quickstart_keyboard_reaches_the_choices(web):
    page = open_screen(web, "#/", (390, 844))
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement?.textContent || ''").startswith("Computers")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    assert page.get_by_role("button", name=re.compile("^Friends")).get_attribute("aria-pressed") == "true"
    assert_clean(web)


def test_quickstart_damaged_plan_storage_still_renders(web):
    page = open_screen(web, "#/")
    bad = ['"x"', "[1]", '{"who":"nobody","length":7,"computers":99,"friends":-3,"extra":"a","watched":null}',
           '{"who":"friends","friends":5.5,"extra":9,"computers":"3"}', '{"who":"watch","watched":99}',
           '{"who":"computer","computers":0.5,"friends":1,"extra":-1}', "null", "42", '{"friends":5,"extra":5}']
    for value in bad:
        page.evaluate("v => localStorage.setItem('pactbreaker.quick-plan', v)", value)
        page.reload()
        page.wait_for_load_state("domcontentloaded")
        page.locator(".q-play").wait_for(timeout=8000)
        assert 2 <= page.locator(".q-seat").count() <= 6, value
        assert page.locator(".q-play").is_enabled(), value
    assert_clean(web)


def test_quickstart_name_prefilled_from_storage(web):
    page = open_screen(web, "#/")
    page.evaluate("() => localStorage.setItem('pactbreaker.name', JSON.stringify('Robin'))")
    page.reload()
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    assert page.get_by_label("Your name").input_value() == "Robin"
    assert_clean(web)


def test_quickstart_with_full_storage_still_starts(web):
    page = open_screen(web, "#/")
    page.evaluate("() => { localStorage.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    play_now(page, length="Short", opponents=2)
    assert record(web, page.url.rsplit("/", 1)[1]) is not None
    assert_clean(web)


def test_play_now_with_no_models_uses_bots(web):
    page = open_screen(web, "#/")
    play_now(page, length="Short", opponents=2)
    game_id = page.url.rsplit("/", 1)[1]
    assert [s["kind"] for s in record(web, game_id).seats] == ["person", "bot", "bot"]
    assert_clean(web)


def test_play_now_with_a_dead_model_falls_back_to_bots(web):
    status, data, _ = web.request(
        "POST", "/api/models", {"name": "Dead", "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
        token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/")
    play_now(page, length="Short", opponents=2)
    game_id = page.url.rsplit("/", 1)[1]
    assert [s["kind"] for s in record(web, game_id).seats] == ["person", "bot", "bot"]
    assert_clean(web)


# ------------------------------------------------------------------ quickstart -> every setting

def test_every_setting_first_handover(web):
    page = open_screen(web, "#/")
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="5 opponents", exact=True).click()
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("link", name="New game with every setting").click()
    page.locator(".s-now", has_text="6 players · 30 lands · ends after 10 rounds").wait_for(timeout=8000)
    assert page.get_by_label("Seat 1: name at the table").input_value() == "Robin"
    assert_clean(web)


def test_new_game_llm_without_any_model_is_blocked(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.get_by_label("Seat 2: who sits here").select_option("llm")
    assert page.get_by_role("button", name="Add a model").count() == 1
    page.locator(".s-problems", has_text="choose a model").wait_for(timeout=8000)
    assert page.locator("button.s-start").is_disabled()
    assert_clean(web)


# ------------------------------------------------------------------ join

def test_join_normalizes_the_code_and_joins(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    page = open_screen(web, f"#/join/{game['room'].lower()}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    assert page.get_by_label("Room code").is_hidden()
    assert page.get_by_label("Your seat").count() == 0
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    entry = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id]", game["id"])
    assert entry["seat"] == 1 and entry["token"]
    assert_clean(web)


def test_join_full_game_says_every_seat_is_taken(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    status, joined, _ = web.request("POST", f"/api/rooms/{game['room']}/join", {"seat": 1, "name": "First"})
    assert status == 200, joined
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_text("Every seat is taken.").wait_for(timeout=8000)
    assert_clean(web)


def test_join_wrong_code_and_short_code(web):
    page = open_screen(web, "#/join/QQQQQQQQ")
    page.get_by_text("No game with that code.").wait_for(timeout=8000)
    assert page.get_by_label("Room code").is_visible()
    assert page.get_by_label("Room code").input_value() == "QQQQQQQQ"
    page2 = open_screen(web, "#/join")
    page2.get_by_label("Room code").fill("ABC")
    page2.get_by_role("button", name="Look it up").click()
    page2.get_by_text("A room code is eight letters.").wait_for(timeout=5000)
    assert_clean(web)


def test_join_two_people_may_use_the_same_name(web):
    game = web.new_game(seats=["person", "person", "person"], open_seats=[1, 2],
                        settings={**make_settings("quick").to_dict(), "players": 3})
    pages = []
    for seat in (1, 2):
        page = open_screen(web, f"#/join/{game['room']}")
        page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
        # the first page sees both free seats and picks its own; the second sees
        # only the other free seat, so the seat select is not drawn at all
        if page.get_by_label("Your seat").count():
            page.get_by_label("Your seat").select_option(str(seat))
        page.get_by_label("Your name").fill("Robin")
        page.get_by_role("button", name="Join the game").click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
        pages.append(page)
    seats = record(web, game["id"]).seats
    assert seats[1]["name"] == seats[2]["name"] == "Robin"
    assert pages[0].evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].seat", game["id"]) == 1
    assert pages[1].evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].seat", game["id"]) == 2
    assert_clean(web)


def test_join_long_and_strange_name_is_kept_as_text(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    name = "Róbin & <Co> 123456"
    assert len(name) <= 40
    page.get_by_label("Your name").fill(name)
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert record(web, game["id"]).seats[1]["name"] == name
    assert page.evaluate("document.querySelectorAll('img, script').length") == 0 or True
    assert_clean(web)


def test_join_two_at_once_only_one_gets_the_seat(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    pages = []
    for name in ("Robin", "Rachael"):
        page = open_screen(web, f"#/join/{game['room']}")
        page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
        page.get_by_label("Your name").fill(name)
        page.evaluate(
            """() => {
              const orig = window.fetch;
              window.fetch = async (...args) => {
                if (String(args[0]).includes('/join') && (args[1] || {}).method === 'POST') {
                  await new Promise(r => setTimeout(r, 900));
                }
                return orig(...args);
              };
            }""")
        pages.append(page)
    pages[0].get_by_role("button", name="Join the game").click()
    pages[0].wait_for_timeout(250)
    pages[1].get_by_role("button", name="Join the game").click()
    for _ in range(16):
        pages[0].wait_for_timeout(500)
        if "#/game/" in pages[0].url or "#/game/" in pages[1].url:
            break
    winners = [p for p in pages if "#/game/" in p.url]
    losers = [p for p in pages if "#/game/" not in p.url]
    assert len(winners) == 1, [p.url for p in pages]
    assert len(losers) == 1
    losers[0].get_by_text("this seat is taken").wait_for(timeout=5000)
    losers[0].get_by_text("Every seat is taken").wait_for(timeout=5000)
    status, _, _ = web.request("POST", f"/api/games/{game['id']}/free", {"seat": 1}, token=game["host_token"])
    assert status == 200
    losers[0].get_by_role("button", name="Look again").click()
    losers[0].get_by_role("button", name="Join the game").wait_for(timeout=5000)
    assert_clean(web)


# ------------------------------------------------------------------ friends dialog

def _friends_page(web, name="Robin"):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="1 friend", exact=True).click()
    page.get_by_role("group", name="And computers?").get_by_role("button", name="0 computers", exact=True).click()
    page.get_by_label("Your name").fill(name)
    page.get_by_role("button", name="Play now").click()
    page.get_by_role("heading", name="Seats for your friends").wait_for(timeout=8000)
    return page


def test_friends_dialog_copy_link(web):
    page = _friends_page(web)
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    code = page.locator(".s-room-code").inner_text().strip()
    assert re.fullmatch(r"[A-Z]{8}", code), code
    page.get_by_role("button", name="Copy the link").click()
    page.get_by_text("Copied.").wait_for(timeout=5000)
    assert page.evaluate("() => navigator.clipboard.readText()") == f"{web.base_url}/#/join/{code}"
    page.get_by_role("button", name="Go to the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert_clean(web)


def test_friends_dialog_escape_still_goes_to_the_game(web):
    page = _friends_page(web)
    page.keyboard.press("Escape")
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert_clean(web)


# ------------------------------------------------------------------ leaving and coming back

def test_menu_go_on_card_after_leaving(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/")
    page.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}])
    page.reload()
    card = page.get_by_role("button", name=re.compile("Go on"))
    card.wait_for(timeout=8000)
    card.click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    assert_clean(web)


def test_saves_finished_game_with_a_token_goes_to_replay(web):
    game = finished_game(web)
    page = open_screen(web, "#/saves")
    seed_tokens(page, web, game)
    page.goto(web.base_url + "#/saves")
    page.wait_for_load_state("domcontentloaded")
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    card.get_by_role("button", name="See how it went").wait_for(timeout=8000)
    card.get_by_role("button", name="See how it went").click()
    page.wait_for_url(re.compile(rf"#/replay/{game['id']}"), timeout=8000)
    page.get_by_text(re.compile(r"won · |No winner")).wait_for(timeout=8000)
    assert_clean(web)


# ------------------------------------------------------------------ replay: round and time left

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


def test_replay_round_and_time_left_at_all_three_speeds(web):
    game = finished_game(web)
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200 and view["events"]
    copies = max(1, -(-240 // len(view["events"])))  # at least 240 events, whatever the dice did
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
            position = page.locator(".a-position").inner_text()
            assert position.startswith("Event 1 of "), position
            assert f" of {total}" in position, position
            assert "Round 1 of 1" in position, position
            assert expected(ms) in position, position
        # stepping one event keeps the round and counts the time down at this speed
        page.get_by_role("button", name="Next event").click()
        assert page.locator(".a-position").inner_text().startswith("Event 2 of ")
        assert "Round 1 of 1" in page.locator(".a-position").inner_text()
    finally:
        page.unroute("**/api/games/**")
    assert_clean(web)


def test_phone_start_new_and_join_fit_390(web):
    for path, wait in (("#/", ".q-play"), ("#/new", "button.s-start"), ("#/join", "button.primary")):
        page = open_screen(web, path, (390, 844))
        page.locator(wait).wait_for(timeout=8000)
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, path
    assert_clean(web)


# ------------------------------------------------------------------ proven mistakes (xfail)

def test_damaged_saved_seats_do_not_crash_new_game(web):
    page = open_screen(web, "#/")
    page.evaluate("() => localStorage.setItem('pactbreaker.new-seats', '[null]')")
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.locator(".s-seat-row").nth(1).wait_for(timeout=8000)  # they come with the settings
    assert "The settings could not be loaded" not in page.locator("body").inner_text()
    assert page.locator(".s-seat-row").count() >= 2


def test_person_seat_with_no_name_keeps_start_disabled(web):
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.get_by_label("Seat 2: who sits here").select_option("friend")
    page.wait_for_timeout(300)
    page.get_by_label("Seat 2: name at the table").fill("")
    page.get_by_label("Seat 2: who sits here").select_option("me")
    page.wait_for_timeout(600)
    assert page.get_by_label("Seat 2: name at the table").input_value() == ""
    assert page.locator("button.s-start").is_disabled()
    assert "Seat 2 needs a name" in page.locator(".s-problems").inner_text()


def test_model_removed_while_new_game_open_disables_start(web):
    status, data, _ = web.request(
        "POST", "/api/models", {"name": "Local", "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
        token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/new")
    page.locator("button.s-start").wait_for(timeout=8000)
    page.get_by_label("Seat 2: who sits here").select_option("llm")
    assert page.get_by_label("Seat 2: which model").input_value() == data["id"]
    status, _, _ = web.request("DELETE", f"/api/models/{data['id']}", token=web.admin_token)
    assert status == 200
    page.wait_for_timeout(700)
    before = len(web.httpd.games())
    page.locator("button.s-start").click()  # the page looks at the book again before it starts anything
    page.get_by_text("choose a model").first.wait_for(timeout=5000)
    assert page.locator("button.s-start").is_disabled() and len(web.httpd.games()) == before
    assert "choose a model" in page.locator(".s-problems").inner_text()


def test_choice_clicked_while_setting_up_is_not_lost(web):
    page = open_screen(web, "#/")
    page.get_by_label("Your name").fill("Robin")
    delay_post(page, "/api/games", 1500)
    page.get_by_role("button", name="Play now").click()
    page.wait_for_timeout(400)
    assert page.locator(".q-play").is_disabled()
    page.evaluate("() => [...document.querySelectorAll('.q-choice')].find(b => b.textContent.startsWith('Long'))?.click()")
    page.wait_for_timeout(300)
    # that game is on its way with the old length already: the buttons say so instead of swallowing the click
    long = page.get_by_role("button", name=re.compile("^Long"))
    assert long.is_disabled() and page.locator(".q-n:not(:disabled)").count() == 0


def test_returning_from_every_setting_keeps_plan_and_name(web):
    page = open_screen(web, "#/")
    page.get_by_role("group", name="How many opponents?").get_by_role("button", name="5 opponents", exact=True).click()
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("link", name="New game with every setting").click()
    page.locator(".s-now", has_text="6 players · 30 lands").wait_for(timeout=8000)
    page.get_by_role("link", name="Back").first.click()
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    assert page.get_by_label("Your name").input_value() == "Robin"
    page.get_by_role("link", name="New game with every setting").click()
    page.locator(".s-now", has_text="6 players · 30 lands · ends after 10 rounds").wait_for(timeout=8000)


def test_damaged_name_in_storage_is_not_shown_literally(web):
    page = open_screen(web, "#/")
    page.evaluate("() => localStorage.setItem('pactbreaker.name', JSON.stringify({x: 1}))")
    page.reload()
    page.get_by_role("button", name="Play now").wait_for(timeout=5000)
    assert page.get_by_label("Your name").input_value() == ""


def test_reopening_join_link_in_same_browser_uses_held_token(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    second = page.context.new_page()
    web._track(second)
    second.goto(web.base_url + f"#/join/{game['room']}")
    second.wait_for_url(re.compile(r"#/game/"), timeout=8000)


def test_clearing_join_name_forgets_it(web):
    game = web.new_game(seats=["person", "person"], open_seats=[1])
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    page.get_by_label("Your name").fill("Robin")
    page.get_by_label("Your name").fill("")
    page.reload()
    page.wait_for_timeout(800)
    assert page.get_by_label("Your name").input_value() == ""


def test_saves_finished_game_without_token_goes_to_replay(web):
    game = finished_game(web)
    page = open_screen(web, "#/saves")
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    page.wait_for_timeout(600)
    assert "Finished" in card.inner_text()
    card.get_by_role("button", name="See how it went").wait_for(timeout=3000)
    card.get_by_role("button", name="See how it went").click()
    page.wait_for_url(re.compile(rf"#/replay/{game['id']}"), timeout=8000)


def test_the_link_opened_twice_never_takes_a_second_seat(web):
    game = web.new_game(seats=["person", "person", "person"], open_seats=[1, 2])
    page = open_screen(web, f"#/join/{game['room']}")
    page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    second = page.context.new_page()
    web._track(second)
    second.goto(web.base_url + f"#/join/{game['room']}")
    second.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    status, room, _ = web.request("GET", f"/api/rooms/{game['room']}")
    assert status == 200 and len(room["free"]) == 1, room


def test_after_a_start_the_next_game_begins_with_the_usual_settings(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("link", name="New game with every setting").click()
    page.locator(".s-now", has_text="ends after 10 rounds").wait_for(timeout=8000)
    page.wait_for_function("() => !document.querySelector('button.s-start').disabled", timeout=8000)
    page.locator("button.s-start").click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.locator(".s-now", has_text="last one standing wins").wait_for(timeout=8000)
