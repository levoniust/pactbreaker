"""The start page for slow games over days: the cards, the bell (title, notice,
notification) and the promise of no request storms. Real server where it helps,
intercepted routes for the odd corners."""

from __future__ import annotations

import json
import re
import time

import pytest

TOKENS_KEY = "pactbreaker.tokens"
ON_KEY = "pactbreaker.turnbell"
THEME_KEY = "pactbreaker-theme"


def open_screen(web, hash_path="#/", tokens_map=None, on=None, theme=None, viewport=(1280, 800)):
    """A page on `web` at `hash_path`, with the given tokens / bell switch / theme in place."""
    page = web.new_page(viewport, path="#/")
    if tokens_map is not None:
        page.evaluate("t => localStorage.setItem('pactbreaker.tokens', t)", json.dumps(tokens_map))
    if on is not None:
        page.evaluate("v => localStorage.setItem('pactbreaker.turnbell', v)", json.dumps({"on": v}))
    if theme is not None:
        page.evaluate("t => localStorage.setItem('pactbreaker-theme', t)", theme)
    if hash_path and hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    return page


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors


def set_tokens(web, page, tokens_map):
    page.evaluate("t => localStorage.setItem('pactbreaker.tokens', t)", json.dumps(tokens_map))


def wait_js(page, expression, timeout=8000):
    """wait_for_function would eval a string, and the page's CSP refuses that."""
    end = time.time() + timeout / 1000
    while time.time() < end:
        if page.evaluate(expression):
            return True
        page.wait_for_timeout(200)
    raise AssertionError(f"still not true after {timeout} ms: {expression}")


def person_game(web, i=0):
    return web.new_game(seats=["person", "person"])


def pause_game(web, game):
    status, data, _ = web.request("POST", f"/api/games/{game['id']}/pause", {}, token=game["host_token"])
    assert status == 200, data


# --- the cards ----------------------------------------------------------------


def turn_seat(web, game, seat):
    """Whose turn it is, from the seat's own view (the order is the engine's, not mine)."""
    status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, data
    return data["turn"]["seat"]


def test_cards_for_your_turn_and_others(web):
    game_a = person_game(web)  # one card waits for me, one shows the other player
    game_b = person_game(web)
    game_c = web.new_game(seats=["bot", "bot"])
    pause_game(web, game_c)
    ts_a = turn_seat(web, game_a, 0)
    ts_b = turn_seat(web, game_b, 0)
    other_b = 1 - ts_b
    tokens_map = {
        game_a["id"]: {"seat": ts_a, "token": game_a["seat_tokens"][str(ts_a)], "host": game_a["host_token"]},
        game_b["id"]: {"seat": other_b, "token": game_b["seat_tokens"][str(other_b)]},
        game_c["id"]: {"host": game_c["host_token"]},  # a bot game has no seat token: the host watches it
    }
    page = open_screen(web, tokens_map=tokens_map)
    mine = page.locator(".s-card--mine")
    mine.first.wait_for(timeout=8000)
    assert mine.count() == 1
    assert "Your turn" in mine.first.inner_text()
    assert "Round 1 with Person " in mine.first.inner_text()
    texts = " | ".join(page.locator(".s-go-on .s-card").all_inner_texts())
    assert f"Person {ts_b + 1} is on turn" in texts
    assert "Paused" in texts
    # the game that waits for me stands on top
    assert page.locator(".s-go-on .s-card").first.get_attribute("class").find("s-card--mine") >= 0
    # clicking a card goes to its game
    page.locator(".s-go-on .s-card").first.click()
    page.wait_for_url(re.compile(rf"#/game/{game_a['id']}"), timeout=8000)
    assert_clean(web)


def test_show_all_with_eight_games(web):
    games = [person_game(web) for _ in range(8)]
    tokens_map = {g["id"]: {"seat": 0, "token": g["seat_tokens"]["0"]} for g in games}
    page = open_screen(web, tokens_map=tokens_map)
    page.locator(".s-go-on .s-card").first.wait_for(timeout=8000)
    page.get_by_role("button", name=re.compile(r"Show all \(8\)")).wait_for(timeout=8000)  # all eight have answered
    assert page.locator(".s-go-on .s-card").count() == 6
    more = page.get_by_role("button", name=re.compile(r"Show all \(8\)"))
    more.wait_for(timeout=5000)
    more.click()
    assert page.locator(".s-go-on .s-card").count() == 8
    page.get_by_role("button", name="Show fewer").click()
    assert page.locator(".s-go-on .s-card").count() == 6
    assert_clean(web)


def test_over_card_and_ago_only_from_the_server(web):
    gid_over = "over-game-0001"
    gid_running = "running-game-0001"
    views = {
        gid_over: {
            "phase": "over", "round": 9, "winner": 1,
            "players": [{"seat": 0, "name": "Ada"}, {"seat": 1, "name": "Cleo"}],
            "turn": {"seat": 1, "turn_no": 30},
            "status": {"state": "over", "seconds": 3 * 3600},  # the server's own time: 3 hours
            "you": {"seat": 0, "role": "seat", "allowed": [], "waiting": []},
        },
        gid_running: {  # no time from the server at all: no "ago", never guessed
            "phase": "attack", "round": 4, "winner": None,
            "players": [{"seat": 0, "name": "Ada"}, {"seat": 1, "name": "Cleo"}],
            "turn": {"seat": 1, "turn_no": 12},
            "status": {"state": "running"},
            "you": {"seat": 0, "role": "seat", "allowed": [], "waiting": []},
        },
    }

    def handler(route):
        gid = route.request.url.rsplit("/api/games/", 1)[-1].split("?")[0]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(views[gid]))

    page = web.new_page()
    for gid in views:
        page.route(f"{web.base_url}/api/games/{gid}", handler)
    set_tokens(web, page, {gid: {"seat": 0, "token": "t-" + gid} for gid in views})
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    cards = page.locator(".s-go-on .s-card")
    cards.first.wait_for(timeout=8000)
    assert cards.count() == 2
    first, second = cards.first.inner_text(), cards.nth(1).inner_text()
    assert "Over: Cleo won" in first
    assert "3 hours ago" in first
    assert "Round 9 with " in first
    assert "ago" not in second  # the server gave no time: nothing guessed
    assert_clean(web)


# --- no request storms ---------------------------------------------------------


def test_one_request_per_game_and_no_pileup_on_a_dead_server(web):
    games = [person_game(web) for _ in range(20)]
    tokens_map = {g["id"]: {"seat": 0, "token": g["seat_tokens"]["0"]} for g in games}
    counts = {"n": 0}

    def handler(route):
        counts["n"] += 1
        # the server that does not answer: the request is left hanging, never answered

    page = web.new_page()
    page.route(re.compile(r"/api/games/[^/]+$"), handler)
    set_tokens(web, page, tokens_map)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(4000)
    first = counts["n"]
    assert 1 <= first <= 20, counts  # one look, and never more than one per game
    page.wait_for_timeout(3000)
    assert counts["n"] == first, counts  # the slow round is still going: no second round

    # a second tab: the same promise, on its own
    page2 = web.new_page()
    page2.route(re.compile(r"/api/games/[^/]+$"), handler)
    set_tokens(web, page2, tokens_map)
    page2.reload()
    page2.wait_for_load_state("domcontentloaded")
    page2.wait_for_timeout(3000)
    assert counts["n"] - first <= 20
    page.close()
    page2.close()


def test_no_timer_goes_on_after_the_page_is_left(web):
    game = person_game(web)
    tokens_map = {game["id"]: {"seat": 0, "token": game["seat_tokens"]["0"]}}
    counts = {"n": 0}

    def handler(route):
        counts["n"] += 1
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"phase": "placement", "round": 1, "winner": None,
                                       "players": [{"seat": 0, "name": "Ada"}, {"seat": 1, "name": "Cleo"}],
                                       "turn": {"seat": 0, "turn_no": 1},
                                       "status": {"state": "waiting"},
                                       "you": {"seat": 0, "role": "seat", "allowed": ["place"], "waiting": []}}))

    page = web.new_page()
    page.route(re.compile(r"/api/games/[^/]+$"), handler)
    set_tokens(web, page, tokens_map)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1500)
    assert counts["n"] >= 1
    page.close()
    before = counts["n"]
    time.sleep(2.5)
    assert counts["n"] == before  # the page is gone: no request follows it
    web.last_game = game


# --- the bell: title, notice, notification -------------------------------------


def test_title_counts_other_games_and_the_open_game_wins(web):
    game_a = person_game(web)
    game_b = person_game(web)
    ts_a = turn_seat(web, game_a, 0)
    ts_b = turn_seat(web, game_b, 0)
    tokens_map = {
        game_a["id"]: {"seat": ts_a, "token": game_a["seat_tokens"][str(ts_a)]},
        game_b["id"]: {"seat": ts_b, "token": game_b["seat_tokens"][str(ts_b)]},
    }
    page = open_screen(web, tokens_map=tokens_map)
    wait_js(page, "() => document.title === '(2) Your turn - Pactbreaker'")
    # the open game screen decides its own title: game.js wins there
    page.evaluate("h => { location.hash = h; }", f"#/game/{game_a['id']}")
    page.get_by_role("button", name=re.compile(r"Place")).first.wait_for(timeout=8000)
    wait_js(page, "() => document.title === 'Your turn - Pactbreaker'")
    # and back on the start page the count returns
    page.evaluate("() => { location.hash = '#/'; }")
    wait_js(page, "() => document.title === '(2) Your turn - Pactbreaker'")
    assert_clean(web)


def test_notice_once_per_turn_and_go_there(web):
    game = person_game(web)
    ts = turn_seat(web, game, 0)
    tokens_map = {game["id"]: {"seat": ts, "token": game["seat_tokens"][str(ts)]}}
    page = open_screen(web, "#/scores", tokens_map=tokens_map)  # the start page shows its cards instead
    notice = page.locator(".tb-notice")
    notice.wait_for(timeout=8000)
    assert "It is your turn in round 1." in notice.inner_text()
    notice.get_by_role("button", name="Go there").click()
    page.wait_for_url(re.compile(rf"#/game/{game['id']}"), timeout=8000)
    # the bell rang once for this turn: no second notice while the turn lasts
    page.evaluate("h => { location.hash = '#/'; }")
    page.wait_for_timeout(2500)
    assert page.locator(".tb-notice").count() == 0
    assert_clean(web)


def test_one_lost_request_does_not_break_a_screen(web):
    page = web.new_page()
    lost = []
    page.route("**/js/after.js", lambda route: (lost.append(1), route.abort()) if not lost else route.continue_())
    page.evaluate("location.hash = '#/scores'")
    page.get_by_role("heading", name="Scores", exact=True).wait_for(timeout=5000)
    assert lost


def test_notification_when_switched_on_and_hidden(web):
    game = person_game(web)
    ts = turn_seat(web, game, 0)
    tokens_map = {game["id"]: {"seat": ts, "token": game["seat_tokens"][str(ts)]}}
    page = web.new_page()
    page.add_init_script("""
        window.__hidden = true;
        Object.defineProperty(document, "hidden", { configurable: true, get: () => window.__hidden });
        window.__notes = [];
        const Fake = function (title, opts) { window.__notes.push({ title, opts }); };
        Fake.permission = "granted";
        Fake.requestPermission = () => Promise.resolve("granted");
        window.Notification = Fake;
    """)
    set_tokens(web, page, tokens_map)
    page.evaluate(f"localStorage.setItem('{ON_KEY}', JSON.stringify({{on: true}}))")
    page.reload()
    wait_js(page, "() => window.__notes && window.__notes.length > 0")
    note = page.evaluate("() => window.__notes[0]")
    assert note["title"] == "Pactbreaker"
    assert note["opts"]["body"] == "Your turn in round 1"  # the round, never a secret
    assert_clean(web)


def test_bell_button_off_at_first_on_at_click_and_denied_explains(web):
    game = person_game(web)
    tokens_map = {game["id"]: {"seat": 0, "token": game["seat_tokens"]["0"]}}
    page = open_screen(web, tokens_map=tokens_map)
    button = page.get_by_role("button", name=re.compile(r"Tell me when it is my turn"))
    button.wait_for(timeout=8000)
    assert button.get_attribute("aria-pressed") == "false"  # off at first
    button.click()  # no fake granted here: the real browser is asked at this click only
    page.wait_for_timeout(500)
    state = page.evaluate("k => localStorage.getItem(k)", ON_KEY)
    assert state in (None, '{"on": false}', '{"on":true}'), state
    if state == '{"on":true}':  # the headless browser said yes: it stays remembered
        page.reload()
        page.wait_for_load_state("domcontentloaded")
        assert page.get_by_role("button", name=re.compile(r": on")).count() == 1

    # a browser that says no: the button explains in one sentence
    page2 = web.new_page()
    page2.add_init_script("""
        window.__asked = 0;
        const Fake = function () {};
        Fake.permission = "denied";
        Fake.requestPermission = () => { window.__asked += 1; return Promise.resolve("denied"); };
        window.Notification = Fake;
    """)
    set_tokens(web, page2, tokens_map)
    page2.reload()
    page2.wait_for_load_state("domcontentloaded")
    b2 = page2.get_by_role("button", name=re.compile(r"Tell me when it is my turn"))
    b2.wait_for(timeout=8000)
    b2.click()
    toast = page2.locator("#toasts").inner_text()
    assert "browser" in toast.lower()
    assert b2.get_attribute("aria-pressed") == "false"
    assert page2.evaluate("window.__asked") == 0  # denied: it never asks again
    assert_clean(web)


# --- odd inputs -----------------------------------------------------------------


def test_odd_tokens_and_views_do_not_break_the_page(web):
    gid = "weird-id-0001"

    def handler(route):
        route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": {"message": "boom"}}))

    page = web.new_page()
    page.route(re.compile(r"/api/games/[^/]+$"), handler)
    set_tokens(web, page, {
        "junk": {"seat": "x", "token": 5},  # not a seat, not a token: ignored whole
        gid: {"seat": 0, "token": "t"},  # the server answers 500: the list stays usable
        "empty": {"seat": 1, "token": "t2"},  # answered below with nothing in it
    })
    page.route(re.compile(r".*"), lambda route: route.fulfill(  # the empty one gets an empty view
        status=200, content_type="application/json", body="{}") if route.request.url.endswith("/api/games/empty")
        else route.fallback())
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("link", name="Join a friend").wait_for(timeout=5000)
    cards = page.locator(".s-go-on .s-card")
    cards.first.wait_for(timeout=8000)
    assert cards.count() == 2  # the junk entry is not a game of this browser
    texts = " | ".join(cards.all_inner_texts())
    assert "Running" in texts  # the empty view: plain words, no crash, no round guessed
    assert "boom" not in texts and "{" not in texts
    assert_clean(web)


# --- the looks ------------------------------------------------------------------


@pytest.mark.parametrize("count", [0, 1, 8])
@pytest.mark.parametrize("theme", ["grid", "light"])
@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_start_page_screenshots(web, count, theme, viewport):
    tokens_map = {}
    for i in range(count):
        game = person_game(web)
        tokens_map[game["id"]] = {"seat": 0, "token": game["seat_tokens"]["0"]}
    page = open_screen(web, tokens_map=tokens_map, theme=theme, viewport=viewport)
    if count:
        page.locator(".s-go-on .s-card").first.wait_for(timeout=8000)
    else:
        page.wait_for_timeout(600)  # let the first (empty) look settle
    path = web.screenshot_page(page, f"slow-{count}games-{theme}-{viewport[0]}x{viewport[1]}")
    assert path.exists()
    assert_clean(web)
