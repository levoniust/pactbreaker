"""Tests for after.js: replay (#/replay/ID) and scores (#/scores).

Playwright against the real server with bots. No test waits longer than 15 s.
"""

from __future__ import annotations

import json
import time

import pytest

from tests.web.conftest import WEB_DIR

SIZES = [(1280, 800), (820, 1180), (390, 844)]


def assert_clean_console(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def wait_for_over(web, game, timeout=12.0):
    deadline = time.monotonic() + timeout
    token = game.get("host_token") or game["seat_tokens"]["0"]
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
        if status == 200 and (data.get("phase") == "over" or data.get("status", {}).get("state") == "over"):
            return data
        time.sleep(0.2)
    raise AssertionError("the bot game did not finish in time")


def seed_tokens(page, web, game):
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([admin, id, host, seatTokens]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                [id]: {seat: 0, token: seatTokens["0"] || null, host: host || null}}));
        }""",
        [web.admin_token, game["id"], game.get("host_token"), game.get("seat_tokens", {})],
    )


def finished_game(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    wait_for_over(web, game)
    return game


# -- replay ------------------------------------------------------------------

def test_replay_shows_result_map_timeline_and_panels(web):
    game = finished_game(web)
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    text = web.page.locator(".a").inner_text()
    assert "wins the game" in text or "no winner" in text
    assert web.page.locator(".a-map svg").count() >= 1
    assert web.page.locator(".a-range").count() == 1
    assert web.page.get_by_role("button", name="Play").count() == 1
    assert web.page.get_by_role("button", name="Next important moment").count() == 1
    assert web.page.get_by_role("button", name="Next betrayal").count() == 1
    assert web.page.locator(".a-chart").count() == 1
    assert web.page.get_by_role("heading", name="Who can be trusted?").count() == 1
    assert web.page.locator(".a-position").inner_text().startswith("Event 1 of ")
    assert "What happened" in text
    # stepping one event forward with the button
    web.page.get_by_role("button", name="Next event").click()
    assert web.page.locator(".a-position").inner_text().startswith("Event 2 of ")
    # arrow key = one event
    web.page.get_by_role("button", name="Play").click()  # focus a non-input control
    web.page.keyboard.press("ArrowRight")
    assert web.page.locator(".a-position").inner_text().startswith("Event 3 of ")
    assert_clean_console(web)


def test_replay_still_playing_says_up_to_now(web):
    # a person seat never acts on its own, so this game stays unfinished
    game = web.new_game(seats=["person", "bot"], settings="quick")
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.get_by_role("heading", name="Result").wait_for(timeout=8000)
    assert "still playing" in web.page.locator(".a-result").inner_text().lower()
    assert_clean_console(web)


def test_replay_unknown_game_and_missing_id(web):
    web.page.goto(web.base_url + "#/replay")
    web.page.get_by_role("heading", name="No game to replay").wait_for(timeout=5000)
    web.page.goto(web.base_url + "#/replay/no-such-game")
    web.page.get_by_role("heading", name="This replay could not be loaded").wait_for(timeout=8000)
    assert_clean_console(web)


def test_replay_opens_a_saved_game_once_and_refused_thoughts(web):
    game = finished_game(web)
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game.get("host_token") or game["seat_tokens"]["0"])
    assert status == 200 and view["events"]
    calls = {"view": 0, "open": 0}

    def handle(route):
        url = route.request.url
        if url.endswith(f"/api/games/{game['id']}") and route.request.method == "GET":
            calls["view"] += 1
            if calls["view"] == 1:
                route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": {"message": "no such game"}}))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(view))
        elif url.endswith(f"/api/games/{game['id']}/open"):
            calls["open"] += 1
            route.fulfill(status=201, content_type="application/json",
                          body=json.dumps({"id": game["id"], "host_token": "host-token", "seat_tokens": {"0": "seat-token"}}))
        elif url.endswith(f"/api/games/{game['id']}/thoughts"):
            route.fulfill(status=403, content_type="application/json", body=json.dumps({"error": {"message": "no access"}}))
        else:
            route.continue_()

    web.page.route("**/api/games/**", handle)
    try:
        seed_tokens(web.page, web, game)
        web.page.goto(web.base_url + f"#/replay/{game['id']}")
        web.page.get_by_role("heading", name="Result").wait_for(timeout=8000)
        assert calls == {"view": 2, "open": 1}, calls
        assert "Thoughts open when the game is over." in web.page.locator(".a-side").first.inner_text() or \
            "Thoughts open when the game is over." in web.page.locator(".a").inner_text()
        # tokens from openGame were saved
        saved = web.page.evaluate("localStorage.getItem('pactbreaker.tokens')")
        assert "host-token" in saved and "seat-token" in saved
    finally:
        web.page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_screenshots_three_sizes(web, tmp_path):
    game = finished_game(web)
    for width, height in SIZES:
        page = web.new_page(viewport=(width, height), path=None)
        seed_tokens(page, web, game)
        page.goto(web.base_url + f"#/replay/{game['id']}")
        page.wait_for_selector(".a-map svg", timeout=8000)
        page.wait_for_timeout(150)
        path = tmp_path / f"replay-{width}x{height}.png"
        page.screenshot(path=str(path))
        assert path.exists() and path.stat().st_size > 1000
    assert_clean_console(web)


# -- scores ------------------------------------------------------------------

def test_scores_empty_state(web):
    web.page.goto(web.base_url + "#/scores")
    web.page.get_by_role("heading", name="No scores yet").wait_for(timeout=5000)
    assert "No games have been counted yet" in web.page.locator(".a").inner_text()
    assert_clean_console(web)


def test_scores_table_sort_and_help(web):
    game = finished_game(web)
    deadline = time.monotonic() + 12.0
    rows = []
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        rows = data.get("rows", []) if status == 200 else []
        if len(rows) >= 2:
            break
        time.sleep(0.2)
    assert len(rows) >= 2, "finished game did not reach the scoreboard"
    web.page.goto(web.base_url + "#/scores")
    web.page.locator("tbody tr").nth(1).wait_for(timeout=8000)
    text = web.page.locator(".a").inner_text()
    assert "fewer than 10 games mean little" in text
    for label in ("Rank", "Player", "Elo", "Games", "Wins", "Losses", "Ties"):
        assert label in text
    assert web.page.locator("tbody tr").count() == len(rows)
    # (?) help explains a column
    web.page.get_by_role("button", name="Help: Elo").click()
    assert "Elo" in web.page.locator(".a-help-text").inner_text()
    # sorting by Wins changes the sort marker
    web.page.get_by_role("button", name="Sort by Wins").click()
    assert web.page.locator('th[aria-sort="descending"]').count() == 1
    assert web.page.locator("tbody tr").count() == len(rows)
    assert_clean_console(web)


def test_scores_phone_cards(web):
    game = finished_game(web)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        if status == 200 and len(data.get("rows", [])) >= 2:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("finished game did not reach the scoreboard")
    page = web.new_page(viewport=(390, 844), path="#/scores")
    page.locator("tbody tr").nth(1).wait_for(timeout=8000)
    assert page.locator(".a-score-helps").is_visible()
    assert not page.locator(".a-table thead").is_visible()
    assert page.locator("tbody tr").count() >= 2
    assert_clean_console(web)


def test_scores_screenshots_three_sizes(web, tmp_path):
    finished_game(web)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        if status == 200 and len(data.get("rows", [])) >= 2:
            break
        time.sleep(0.2)
    for width, height in SIZES:
        page = web.new_page(viewport=(width, height), path="#/scores")
        page.locator("tbody tr").nth(1).wait_for(timeout=8000)
        page.wait_for_timeout(150)
        path = tmp_path / f"scores-{width}x{height}.png"
        page.screenshot(path=str(path))
        assert path.exists() and path.stat().st_size > 1000
    assert_clean_console(web)


# -- static rules --------------------------------------------------------------

def test_after_files_no_innerhtml_no_hex_colours():
    js = (WEB_DIR / "js" / "after.js").read_text()
    assert "innerHTML" not in js
    assert "document.write" not in js
    css = (WEB_DIR / "css" / "after.css").read_text()
    assert "#" not in css.replace("attr(data-label)", ""), "colours only from theme variables"
    assert "http" not in css.lower() and "cdn" not in css.lower()
