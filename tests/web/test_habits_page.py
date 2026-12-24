"""Tests for the "How they play" section on the Scores page (habits.js, habits.css).

Playwright against the real server with bots. No test waits longer than 15 s.
"""

from __future__ import annotations

import time

import pytest

SIZES = [(1280, 800), (390, 844)]
SIX_BOTS = ["greedy", "defender", "random", "opportunist", "pacifist", "traitor"]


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


def wait_for_habits(web, min_entries, timeout=12.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/habits")
        if status == 200 and len(data.get("entries", [])) >= min_entries:
            return data
        time.sleep(0.2)
    raise AssertionError("the habits did not reach the book in time")


# -- the page ------------------------------------------------------------------

def test_habits_page_before_anything(web):
    status, data, _ = web.request("GET", "/api/habits")  # the same rights as the scoreboard: no token
    assert status == 200 and data.get("entries") == []
    web.page.goto(web.base_url + "#/scores")
    web.page.get_by_role("heading", name="No scores yet").wait_for(timeout=5000)
    web.page.get_by_role("heading", name="How they play").wait_for(timeout=5000)
    web.page.locator(".h-section .h-empty", has_text="No game has been counted yet").wait_for(timeout=5000)
    text = web.page.locator(".h-section").inner_text()
    assert "keeps its word" in text.lower()  # the sentence says what will be here
    assert_clean_console(web)


def test_habits_page_one_model(web):
    # two identical bot seats: one setup key, so one card with two games behind it
    game = web.new_game(seats=["greedy", "greedy"], settings="quick")
    wait_for_over(web, game)
    data = wait_for_habits(web, 1)
    assert len(data["entries"]) == 1
    entry = data["entries"][0]
    assert entry["setup"].startswith("bot:greedy")
    assert entry["games"] == 1  # one game; the two identical seats merge into this one entry
    assert set(entry["numbers"]) >= {"keeps_its_word", "boldness", "hunts_the_leader", "says_yes", "talks"}
    web.page.goto(web.base_url + "#/scores")
    web.page.locator(".h-card").wait_for(timeout=8000)
    assert web.page.locator(".h-card").count() == 1
    assert "Bot greedy" in web.page.locator(".h-card h3").inner_text()
    assert web.page.locator(".h-bar-name").count() == 5  # five bars per card
    for name in ("Keeps its word", "Boldness", "Goes after the leader", "Says yes to offers", "Talks"):
        assert web.page.locator(".h-bar-name", has_text=name).count() == 1
    counts = web.page.locator(".h-counts").all_inner_texts()
    assert len(counts) == 5
    assert all(c for c in counts)  # every bar shows its counts in words
    assert_clean_console(web)


def make_settings(preset, **changes):
    from pactbreaker.settings import make as make_settings

    return make_settings(preset, **changes)


def test_habits_page_six_models_and_compare(web, tmp_path):
    game = web.new_game(seats=SIX_BOTS, settings=make_settings("quick", players=6, territories=18).to_dict())
    wait_for_over(web, game)
    data = wait_for_habits(web, 6)
    assert len(data["entries"]) == 6
    web.page.goto(web.base_url + "#/scores")
    web.page.locator(".h-card").first.wait_for(timeout=8000)
    assert web.page.locator(".h-card").count() == 6
    assert web.page.locator(".h-bar-name").count() == 30  # six cards, five bars each
    # clicking a bar name opens a Compare of all models for that habit, sorted
    web.page.locator(".h-bar-name", has_text="Goes after the leader").first.click()
    panel = web.page.locator(".h-compare")
    panel.wait_for(timeout=5000)
    items = panel.locator(".h-compare-list li").all_inner_texts()
    assert len(items) == 6
    assert "Compare: Goes after the leader" in panel.inner_text()
    # sorted: the highest share first; "too few to tell" lines carry no number
    numbers = []
    for line in items:
        if "—" not in line:
            continue
        token = line.split("—")[1].strip().split(" ")[0]
        if token.endswith("%"):
            numbers.append(int(token[:-1]))
    assert numbers == sorted(numbers, reverse=True)
    # clicking it again closes the panel
    web.page.locator(".h-bar-name", has_text="Goes after the leader").first.click()
    assert web.page.locator(".h-compare").count() == 0
    # keyboard only: focus a bar name and press Enter
    second = web.page.locator(".h-card").nth(1)
    second.locator(".h-bar-name", has_text="Boldness").click()
    assert web.page.locator('.h-bar-name[aria-expanded="true"]').count() == 1
    assert web.page.evaluate("document.querySelector('.h-compare-host').previousElementSibling === document.querySelectorAll('.h-card')[1]")
    second.locator(".h-bar-name", has_text="Boldness").click()
    button = web.page.locator(".h-bar-name", has_text="Boldness").first
    button.focus()
    web.page.keyboard.press("Enter")
    assert web.page.locator(".h-compare").count() == 1
    assert "Compare: Boldness" in web.page.locator(".h-compare").inner_text()
    web.page.keyboard.press("Enter")
    assert web.page.locator(".h-compare").count() == 0
    # every bar shows a number and the counts behind it, or "too few to tell"
    texts = web.page.locator(".h-num").all_inner_texts()
    assert texts and all(t and ("%" in t or "too few to tell" in t or "letters per turn" in t) for t in texts)
    for width, height in SIZES:
        page = web.new_page(viewport=(width, height), path="#/scores")
        page.locator(".h-card").first.wait_for(timeout=8000)
        page.wait_for_timeout(150)
        path = tmp_path / f"habits-{width}x{height}.png"
        page.screenshot(path=str(path))
        assert path.exists() and path.stat().st_size > 1000
    assert_clean_console(web)


def test_habits_fault_never_stops_a_game(web, monkeypatch):
    def broken(game_id, entries):
        raise RuntimeError("book down")

    monkeypatch.setattr(web.httpd.habits_book, "add", broken)
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    wait_for_over(web, game)
    deadline = time.monotonic() + 12.0
    rows = []
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        rows = data.get("rows", []) if status == 200 else []
        if len(rows) >= 2:
            break
        time.sleep(0.2)
    assert len(rows) >= 2  # the game finished and the scoreboard still recorded it
    assert any("habits record failed" in line for line in web.httpd.log_lines)
    assert_clean_console(web)


def test_habits_files_no_innerhtml_no_hex_colours():
    from tests.web.conftest import WEB_DIR

    js = (WEB_DIR / "js" / "habits.js").read_text()
    assert "innerHTML" not in js
    assert "document.write" not in js
    css = (WEB_DIR / "css" / "habits.css").read_text()
    assert "#" not in css.replace("attr(data-label)", ""), "colours only from theme variables"
    assert "http" not in css.lower() and "cdn" not in css.lower()
