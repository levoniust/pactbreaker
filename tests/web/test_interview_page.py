"""After-game interviews on the end screen and in the replay.

Playwright against the real server. The rendering tests serve a finished
game view with an LLM seat and answer the interviews call by hand; one
test plays a real game against the fake model and reads the real answer.
"""

from __future__ import annotations

import json
import time

import pytest

from tests.test_interview import FakeInterviewLLM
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
        if status == 200 and data.get("phase") == "over":
            return data
        time.sleep(0.2)
    raise AssertionError("the game did not finish in time")


def seed_host(page, web, game):
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([admin, id, host]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                [id]: {seat: null, token: null, host: host || null}}));
        }""",
        [web.admin_token, game["id"], game.get("host_token")],
    )


def llm_view(web, game):
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200 and view.get("phase") == "over", view
    view = dict(view)
    view["seats"] = [
        {"seat": 0, "name": "Ada", "kind": "llm", "model": "Some Model", "personality": None, "effort": "low"},
        {"seat": 1, "name": "Ben", "kind": "bot", "model": None, "personality": None, "effort": None, "bot": "greedy"},
    ]
    return view


def serve(web, page, game, view, interviews):
    """Intercept the view and the interviews call; `interviews` is a list of payloads, last one repeats."""
    calls = {"interviews": 0}

    def handle(route):
        url = route.request.url
        if url.endswith(f"/api/games/{game['id']}/interviews"):
            calls["interviews"] += 1
            payload = interviews[min(calls["interviews"] - 1, len(interviews) - 1)]
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
        elif url.endswith(f"/api/games/{game['id']}") and route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(view))
        elif url.endswith(f"/api/games/{game['id']}/thoughts"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"thoughts": []}))
        else:
            route.continue_()

    page.route("**/api/games/**", handle)
    return calls


def finished_bot_game(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    wait_for_over(web, game)
    return game


# -- end screen ---------------------------------------------------------------

def test_end_screen_thinking_then_words_and_polling_stops(web):
    game = finished_bot_game(web)
    view = llm_view(web, game)
    page = web.page
    seed_host(page, web, game)
    calls = serve(web, page, game, view, [
        {"state": "running", "items": []},
        {"state": "done", "items": [{"seat": 0, "text": "I lost to luck. <img src=x onerror=alert(1)> Next time I will plan more.", "reason": None}]},
    ])
    try:
        page.goto(web.base_url + f"#/game/{game['id']}")
        page.wait_for_function("() => document.querySelector('.i-box')?.textContent.includes('is thinking about the game…')",
                               timeout=8000)
        assert page.locator(".i-box .i-title").inner_text() == "Afterwards"
        assert page.locator(".i-card").count() == 1  # only the AI seat, not the bot
        assert "Ada is thinking about the game…" in page.locator(".i-box").inner_text()
        # the second poll brings the answer; the markup in it stays text
        page.wait_for_function("() => document.querySelector('.i-box')?.textContent.includes('I lost to luck.')",
                               timeout=12000)
        assert "<img src=x onerror=alert(1)>" in page.locator(".i-text").inner_text()
        assert page.locator(".i-card img").count() == 0
        seen = calls["interviews"]
        page.wait_for_timeout(4500)
        assert calls["interviews"] == seen, "polling must stop once the interviews are done"
    finally:
        page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_end_screen_no_box_when_no_ai_played(web):
    game = finished_bot_game(web)
    seed_host(web.page, web, game)
    web.page.goto(web.base_url + f"#/game/{game['id']}")
    web.page.wait_for_function("() => document.body.textContent.includes('Game over')", timeout=8000)
    web.page.wait_for_timeout(1000)
    assert web.page.locator(".i-box").count() == 0
    assert_clean_console(web)


def test_end_screen_real_fake_model(web):
    fake = FakeInterviewLLM(["interview-good", "interview-good"]).start()
    try:
        ids = []
        for name in ("First", "Second"):
            status, added, _ = web.request(
                "POST", "/api/models",
                {"name": name, "url": fake.url, "model": "interview-good"}, token=web.admin_token)
            assert status == 201, added
            ids.append(added["id"])
        from pactbreaker.settings import make as make_settings
        settings = make_settings("quick").to_dict()
        settings.update(players=2, round_limit=2, messages_per_turn=0,
                        public_messages_per_turn=0, pacts=False, talk_question=False)
        status, game, _ = web.request(
            "POST", "/api/games",
            {"settings": settings,
             "seats": [{"kind": "llm", "name": "Ada", "model_id": ids[0]},
                       {"kind": "llm", "name": "Ben", "model_id": ids[1]}]},
            token=web.admin_token)
        assert status == 201, game
        wait_for_over(web, game)
        seed_host(web.page, web, game)
        web.page.goto(web.base_url + f"#/game/{game['id']}")
        web.page.wait_for_function(
            "() => [...document.querySelectorAll('.i-text')].some(n => n.textContent.includes('check my pacts'))",
            timeout=12000)
        assert web.page.locator(".i-card").count() == 2
        assert fake.interview_counts["interview-good"] == 2
    finally:
        fake.stop()
    assert_clean_console(web)


# -- replay -------------------------------------------------------------------

def test_replay_interviews_tab_shows_same_cards(web):
    game = finished_bot_game(web)
    view = llm_view(web, game)
    page = web.page
    seed_host(page, web, game)
    serve(web, page, game, view, [
        {"state": "done", "items": [
            {"seat": 0, "text": "I trusted the wrong seat. Next time I will keep my pacts.", "reason": None},
            {"seat": 1, "text": "", "reason": "model did not answer"}]}])
    try:
        page.goto(web.base_url + f"#/replay/{game['id']}")
        page.wait_for_selector(".a-map svg", timeout=8000)
        assert page.get_by_role("tab", name="Interviews").count() == 1
        page.get_by_role("tab", name="Interviews").click()
        assert page.locator('.a-tab[aria-selected="true"]').inner_text() == "Interviews"
        text = page.locator(".i-box").inner_text()
        assert "Afterwards" in text and "Ada" in text
        assert "I trusted the wrong seat." in text
        assert page.locator(".i-card").count() == 1  # the bot seat has no card
        assert "model did not answer" not in text  # no card for a seat that is not an AI
    finally:
        page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_interviews_screenshots_three_sizes(web, tmp_path):
    game = finished_bot_game(web)
    view = llm_view(web, game)
    for width, height in SIZES:
        page = web.new_page(viewport=(width, height), path=None)
        seed_host(page, web, game)
        serve(web, page, game, view, [
            {"state": "done", "items": [{"seat": 0,
                                          "text": "I won because the dice were kind and I kept every pact. "
                                                  "Next time I will attack earlier and talk less.",
                                          "reason": None}]}])
        try:
            page.goto(web.base_url + f"#/replay/{game['id']}")
            page.wait_for_selector(".a-map svg", timeout=8000)
            page.get_by_role("tab", name="Interviews").click()
            page.wait_for_function("() => document.querySelector('.i-text')?.textContent.includes('dice were kind')",
                                   timeout=8000)
            path = tmp_path / f"interviews-{width}x{height}.png"
            page.screenshot(path=str(path))
            assert path.exists() and path.stat().st_size > 1000
        finally:
            page.unroute("**/api/games/**")
    assert_clean_console(web)


def test_replay_interviews_light_theme(web):
    game = finished_bot_game(web)
    view = llm_view(web, game)
    page = web.new_page(viewport=(1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("t => localStorage.setItem('pactbreaker-theme', t)", "light")
    seed_host(page, web, game)
    serve(web, page, game, view, [
        {"state": "done", "items": [{"seat": 0, "text": "A short answer.", "reason": None}]}])
    try:
        page.goto(web.base_url + f"#/replay/{game['id']}")
        page.wait_for_selector(".a-map svg", timeout=8000)
        page.get_by_role("tab", name="Interviews").click()
        page.wait_for_function("() => document.querySelector('.i-text')?.textContent === 'A short answer.'",
                               timeout=8000)
        assert page.locator(".i-card").is_visible()
    finally:
        page.unroute("**/api/games/**")
    assert_clean_console(web)


# -- static rules --------------------------------------------------------------

def test_interview_files_no_innerhtml_no_hex_colours():
    js = (WEB_DIR / "js" / "interview.js").read_text()
    assert "innerHTML" not in js
    assert "document.write" not in js
    assert "setInterval" in js
    css = (WEB_DIR / "css" / "interview.css").read_text()
    assert "#" not in css, "colours only from theme variables"
    assert "http" not in css.lower() and "cdn" not in css.lower()
