"""Tests for after.js: replay (#/replay/ID) and scores (#/scores).

Playwright against the real server with bots. No test waits longer than 15 s.
"""

from __future__ import annotations

import re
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

def fetch_view(web, game):
    status, view, _ = web.request("GET", f"/api/games/{game['id']}",
                                  token=game.get("host_token") or game["seat_tokens"]["0"])
    assert status == 200 and view["events"], view
    return view


def serve_view(page, game, view):
    """Intercept the game view (and thoughts) for this page; caller unroutes."""
    def handle(route):
        url = route.request.url
        if url.endswith(f"/api/games/{game['id']}") and route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(view))
        elif url.endswith(f"/api/games/{game['id']}/thoughts"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"thoughts": []}))
        else:
            route.continue_()
    page.route("**/api/games/**", handle)


def pact_event(no, round_no, kind, **data):
    event = {"no": no, "round": round_no, "turn_no": 1, "seat": 0, "type": kind, "visible_to": None, "data": data}
    return event


def test_replay_shows_result_map_timeline_and_panels(web):
    game = finished_game(web)
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    header = web.page.locator(".a-header").inner_text()
    assert " won · " in header or "No winner" in header
    assert web.page.get_by_role("heading", name="Result").count() == 0
    assert web.page.locator(".a-map svg").count() >= 1
    assert web.page.get_by_role("button", name="Next important moment").count() == 1
    assert web.page.get_by_role("button", name="Next betrayal").count() == 1
    assert web.page.locator(".a-controls").get_by_role("button", name="Play").count() == 1
    assert web.page.get_by_role("button", name="Previous event").count() == 1
    assert web.page.get_by_role("button", name="Next event").count() == 1
    for label in ("Slow", "Normal", "Fast"):
        assert web.page.get_by_role("button", name=label, exact=True).count() == 1  # a land may be called Faston
    assert web.page.locator("select").count() == 0
    assert web.page.locator(".a-chart").count() == 1
    assert web.page.locator(".a-big-play").is_visible()
    labels = [web.page.locator(".a-tl-label").nth(i).inner_text() for i in range(3)]
    assert labels == ["Lands", "Pacts", "Knocked out and plague"], labels
    assert web.page.locator(".a-nowline").count() == 1
    assert web.page.locator(".a-position").inner_text().startswith("Event 1 of ")
    # "Event 11 of 573" told a newcomer nothing: the round, and how long the film still goes on at this speed
    position = web.page.locator(".a-position").inner_text()
    found = re.search(r"Event 1 of (\d+) · Round \d+ of \d+ · (?:under 1|(\d+)) min left$", position)
    assert found, position
    seconds = (int(found[1]) - 1) * 0.8
    assert int(found[2] or 0) == (0 if seconds < 60 else int(seconds / 60 + 0.5)), position
    assert "What happened" in web.page.locator(".a").inner_text()
    # tabs: What happened is first and selected
    assert web.page.locator('.a-tab[aria-selected="true"]').inner_text() == "What happened"
    # one screen at 1280x800, map at least 60% wide
    fit = web.page.evaluate("""() => ({
        scroll: document.documentElement.scrollHeight,
        mapW: document.querySelector('.a-map').getBoundingClientRect().width,
        mapH: document.querySelector('.a-map').getBoundingClientRect().height,
        controlsBottom: document.querySelector('.a-controls').getBoundingClientRect().bottom,
    })""")
    assert fit["scroll"] <= 800, fit
    assert fit["mapW"] >= 0.6 * 1280, fit
    assert fit["mapH"] >= 300, fit
    assert fit["controlsBottom"] <= 800, fit
    # stepping one event forward with the button
    web.page.get_by_role("button", name="Next event").click()
    assert web.page.locator(".a-position").inner_text().startswith("Event 2 of ")
    # arrow key = one event
    web.page.evaluate("document.body.focus()")
    web.page.keyboard.press("ArrowRight")
    assert web.page.locator(".a-position").inner_text().startswith("Event 3 of ")
    web.page.get_by_role("button", name="Previous event").click()
    assert web.page.locator(".a-position").inner_text().startswith("Event 2 of ")
    assert_clean_console(web)


def test_replay_play_pause_and_space(web):
    game = finished_game(web)
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    web.page.wait_for_function(
        "() => document.querySelector('.a-position')?.textContent.startsWith('Event 1 of ')", timeout=8000)
    web.page.locator(".a-big-play").click()
    web.page.wait_for_function(
        "() => [...document.querySelectorAll('.a-controls button')].some(b => b.textContent === 'Pause')", timeout=5000)
    web.page.wait_for_function(
        "() => document.querySelector('.a-position').textContent.startsWith('Event 2 of ')", timeout=5000)
    web.page.evaluate("document.body.focus()")
    web.page.keyboard.press(" ")
    web.page.wait_for_function(
        "() => document.querySelector('.a-position').textContent.startsWith('Event 2 of ')", timeout=5000)
    assert web.page.locator(".a-controls").get_by_role("button", name="Play").count() == 1
    assert_clean_console(web)


def test_replay_still_playing_says_up_to_now(web):
    # a person seat never acts on its own, so this game stays unfinished
    game = web.new_game(seats=["person", "bot"], settings="quick")
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_function(
        "() => document.querySelector('.a-header')?.textContent.toLowerCase().includes('still playing')", timeout=8000)
    assert "still playing" in web.page.locator(".a-header").inner_text().lower()
    assert web.page.get_by_role("heading", name="Result").count() == 0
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
        web.page.wait_for_selector(".a-map svg", timeout=8000)
        assert calls == {"view": 2, "open": 1}, calls
        web.page.get_by_role("tab", name="Thoughts").click()
        assert "Thoughts open when the game is over." in web.page.locator(".a").inner_text()
        # tokens from openGame were saved
        saved = web.page.evaluate("localStorage.getItem('pactbreaker.tokens')")
        assert "host-token" in saved and "seat-token" in saved
    finally:
        web.page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_timeline_clusters_close_signs(web):
    game = finished_game(web)
    view = fetch_view(web, game)
    events = list(view["events"])
    injected = []
    for k in range(10):
        injected.append(pact_event(1000 + k, 1, "pact_signed", pact_id=900 + k, a=0, b=1,
                                   terms={"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}))
    view = {**view, "events": events[:2] + injected + events[2:]}
    seed_tokens(web.page, web, game)
    serve_view(web.page, game, view)
    try:
        web.page.goto(web.base_url + f"#/replay/{game['id']}")
        web.page.wait_for_selector(".a-map svg", timeout=8000)
        pacts_track = web.page.locator('.a-tl-track[data-row="pacts"]')
        clusters = pacts_track.locator(".a-mark")
        # 10 injected signings sit on consecutive events, far closer than 14 px
        assert clusters.count() >= 1
        first = clusters.first
        assert int(first.get_attribute("data-count")) >= 5, first.get_attribute("data-count")
        assert first.get_attribute("aria-label"), "cluster needs a words tooltip"
        assert "Pact signed" in first.get_attribute("aria-label")
        first.click()
        assert web.page.locator(".a-position").inner_text().startswith("Event 3 of ")
        first.click()
        assert web.page.locator(".a-position").inner_text().startswith("Event 4 of ")
        first.focus()
        assert web.page.locator(".a-tip").is_visible()
        assert "Pact signed" in web.page.locator(".a-tip").inner_text()
    finally:
        web.page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_pacts_tab_grouped_closed_then_open(web):
    game = finished_game(web)
    view = fetch_view(web, game)
    events = list(view["events"])
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 3, "1": 0}, "sweeteners": {}}
    injected = [
        pact_event(2001, 4, "pact_signed", pact_id=901, a=0, b=1, terms=terms),
        pact_event(2002, 4, "pact_signed", pact_id=902, a=1, b=0, terms=terms),
        pact_event(2003, 5, "pact_broken", pact_id=901, by=0, victim=1, terms=terms, why="attack"),
    ]
    view = {**view, "events": events[:2] + injected + events[2:]}
    seed_tokens(web.page, web, game)
    serve_view(web.page, game, view)
    try:
        web.page.goto(web.base_url + f"#/replay/{game['id']}")
        web.page.wait_for_selector(".a-map svg", timeout=8000)
        web.page.get_by_role("tab", name="Pacts").click()
        scores = web.page.locator(".a-pact-scores").inner_text()
        assert "kept 0, broken 1" in scores, scores
        group = web.page.locator(".a-pact-group").first
        header = group.inner_text()
        assert "Bot 1 and Bot 2: 2 pacts, 1 broken by Bot 1" in header, header
        assert group.get_attribute("aria-expanded") == "false"
        assert not web.page.locator(".a-pact-group-list").first.is_visible()
        group.click()
        assert group.get_attribute("aria-expanded") == "true"
        lines = web.page.locator(".a-pact-line").all_inner_texts()
        assert "Round 4: ceasefire until 7, broken by Bot 1, deposit 3 lost" in lines, lines
    finally:
        web.page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_end_shows_winner_on_map(web):
    game = finished_game(web)
    seed_tokens(web.page, web, game)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    for _ in range(400):
        if web.page.locator(".a-end").is_visible():
            break
        button = web.page.get_by_role("button", name="Next important moment")
        if button.is_disabled():
            break
        button.click()
    assert web.page.locator(".a-end").is_visible(), web.page.locator(".a").inner_text()
    assert "wins" in web.page.locator(".a-end-winner").inner_text()
    assert web.page.get_by_role("button", name="Play again").is_visible()
    web.page.get_by_role("button", name="Play again").click()
    assert web.page.locator(".a-position").inner_text().startswith("Event 1 of ")
    assert web.page.get_by_role("button", name="Pause").count() == 1
    assert_clean_console(web)


def test_replay_phone_top_fits_one_screen(web):
    game = finished_game(web)
    page = web.new_page(viewport=(390, 844), path=None)
    seed_tokens(page, web, game)
    page.goto(web.base_url + f"#/replay/{game['id']}")
    page.wait_for_selector(".a-map svg", timeout=8000)
    fit = page.evaluate("""() => ({
        controlsBottom: document.querySelector('.a-controls').getBoundingClientRect().bottom,
        timelineBottom: document.querySelector('.a-timeline').getBoundingClientRect().bottom,
        sentenceBottom: document.querySelector('.a-sentence-row').getBoundingClientRect().bottom,
        mapH: document.querySelector('.a-map').getBoundingClientRect().height,
        sideTop: document.querySelector('.a-side').getBoundingClientRect().top,
    })""")
    assert fit["controlsBottom"] <= 844, fit
    assert fit["timelineBottom"] <= 844, fit
    assert fit["sentenceBottom"] <= 844, fit
    assert fit["mapH"] >= 200, fit
    assert fit["sideTop"] >= 800, fit
    assert_clean_console(web)


def test_replay_6000_events_still_loads(web):
    game = finished_game(web)
    view = fetch_view(web, game)
    events = list(view["events"])
    assert events
    copies = (6000 // len(events)) + 1
    view = {**view, "events": events * copies}
    assert len(view["events"]) >= 6000
    seed_tokens(web.page, web, game)
    serve_view(web.page, game, view)
    try:
        start = time.monotonic()
        web.page.goto(web.base_url + f"#/replay/{game['id']}")
        web.page.wait_for_selector(".a-map svg", timeout=12000)
        assert time.monotonic() - start < 12
        assert web.page.locator(".a-position").inner_text().startswith("Event 1 of ")
        assert int(web.page.locator(".a-position").inner_text().split(" of ")[1].split(" ")[0]) >= 6000
        web.page.get_by_role("button", name="Next event").click()
        assert web.page.locator(".a-position").inner_text().startswith("Event 2 of ")
    finally:
        web.page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_single_event_does_not_break(web):
    game = finished_game(web)
    view = fetch_view(web, game)
    view = {**view, "events": view["events"][:1]}
    seed_tokens(web.page, web, game)
    serve_view(web.page, game, view)
    try:
        web.page.goto(web.base_url + f"#/replay/{game['id']}")
        web.page.wait_for_selector(".a-map svg", timeout=8000)
        assert web.page.locator(".a-position").inner_text().startswith("Event 1 of 1")
        assert web.page.get_by_role("button", name="Next event").is_disabled()
        assert web.page.locator(".a-chart").count() == 1
        assert web.page.locator(".a-tl-track").count() == 2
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


def test_replay_shows_the_whole_map_in_a_low_window(web):
    game = finished_game(web)
    for size in ((1280, 720), (1280, 800), (900, 800), (390, 844)):
        page = web.new_page(viewport=size, path=None)
        page.goto(web.base_url + "/")
        page.evaluate("([id, host]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: {seat: null, token: null, host}}))",
                      [game["id"], game["host_token"]])
        page.goto(web.base_url + f"/#/replay/{game['id']}")
        page.reload()
        page.locator(".pb-map-svg").wait_for(timeout=8000)
        room, drawn = page.locator(".a-map").bounding_box(), page.locator(".pb-map-svg").bounding_box()
        assert drawn["y"] + drawn["height"] <= room["y"] + room["height"] + 1, (size, room, drawn)
        assert drawn["height"] >= 150, (size, drawn)
        # highlights open: the story below keeps its room
        page.evaluate("document.querySelector('.a-highlights').open = true")
        assert page.locator(".a-tabpanel:visible").bounding_box()["height"] >= 100, size


def test_after_the_game_the_ranking_says_who_played(web):
    game = finished_game(web)
    page = web.new_page(path=None)
    page.goto(web.base_url + "/")
    page.evaluate("([id, host]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: {seat: null, token: null, host}}))",
                  [game["id"], game["host_token"]])
    page.goto(web.base_url + f"/#/replay/{game['id']}")
    page.reload()
    page.locator(".a-ranking .a-by").nth(1).wait_for(timeout=8000)
    assert sorted(t.strip() for t in page.locator(".a-ranking .a-by").all_inner_texts()) == ["(bot defender)", "(bot greedy)"]
