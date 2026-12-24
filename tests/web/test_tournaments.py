"""Tests for the tournament screens: the list (#/tournaments), the new form and one
tournament (#/tournaments/ID). Headless Chromium against the real server (the `web`
fixture) at 1280x800, 820x1180 and 390x844. Bot tournaments on small quick maps only:
each test stays well under 15 s."""

from __future__ import annotations

import re
import time

import pytest


pytestmark = pytest.mark.timeout(15)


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


def make_tournament(web, worlds=1, parallel=1, players=2, territories=12, rounds=8, name="Test"):
    """A real tournament over bots on a small quick map; returns the series id."""
    bots = ["greedy", "defender", "random", "opportunist", "pacifist", "faker"]
    entrants = [{"name": f"Table {i + 1}", "bot": bots[i]} for i in range(players)]
    status, data, _ = web.request("POST", "/api/series", {
        "name": name,
        "settings": {"players": players, "territories": territories,
                     "win_mode": "round_limit", "round_limit": rounds},
        "entrants": entrants, "worlds": worlds, "parallel": parallel,
    }, token=web.admin_token)
    assert status == 201, f"create series failed: {status} {data}"
    return data["id"]


def wait_state(web, series_id, state, timeout=12000):
    """Wait until the server says the series is in `state`."""
    web.page.wait_for_function(
        """async (args) => {
             const r = await fetch('/api/series/' + args[0], {headers: {Authorization: 'Bearer ' + args[1]}});
             const d = await r.json();
             return d.state === args[2];
           }""",
        arg=[series_id, web.admin_token, state], timeout=timeout)


def open_new_form(page):
    page.get_by_role("button", name="New tournament").click()
    page.get_by_role("button", name="Start tournament").wait_for(timeout=5000)
    return page


def create_enabled(page):
    return page.wait_for_function(
        "() => { const b = document.querySelector('.t-form-actions .btn.primary'); return b ? !b.disabled : false; }",
        timeout=8000)


# --- the list ---------------------------------------------------------------------------


def test_list_empty(web):
    page = open_screen(web, "#/tournaments")
    page.get_by_role("heading", name="Tournaments").wait_for(timeout=5000)
    page.get_by_text("No tournaments yet").wait_for(timeout=8000)
    assert page.get_by_role("button", name="New tournament").is_visible()
    assert_clean(web)


def test_list_shows_name_state_progress_and_delete(web):
    series_id = make_tournament(web, worlds=1, name="Duel of the bots")
    page = open_screen(web, "#/tournaments")
    row = page.locator(".t-item", has_text="Duel of the bots")
    row.wait_for(timeout=5000)
    assert row.locator(".t-state").first.inner_text() in ("Running", "Done", "Stopped")
    assert row.get_by_role("link", name="Open").get_attribute("href") == f"#/tournaments/{series_id}"
    # the progress bar is there, with the numbers of the server
    assert row.locator(".t-bar[role=progressbar]").count() == 1
    # delete asks first, and Keep leaves it alone
    row.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for(timeout=3000)
    assert dialog.get_by_text("This cannot be undone").count() == 1
    dialog.get_by_role("button", name="Keep").click()
    assert page.locator(".t-item", has_text="Duel of the bots").count() == 1
    # now really delete it
    row.get_by_role("button", name="Delete").click()
    dialog.wait_for(timeout=3000)
    dialog.get_by_role("button", name="Delete").click()
    page.get_by_text("No tournaments yet").wait_for(timeout=5000)
    assert_clean(web)


def test_list_needs_admin(web):
    page = open_screen(web, "#/tournaments", admin=False)
    page.get_by_text("admin token").first.wait_for(timeout=5000)
    assert_clean(web)


# --- the new form ------------------------------------------------------------------------


def test_new_form_counts_games_and_estimates(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    count = page.locator(".t-count-line")
    count.filter(has_text=re.compile(r"That makes 8 games")).first.wait_for(timeout=8000)
    # the estimate is filled in by the server: in words, with a range
    count.filter(has_text=re.compile(r"between|no time estimate")).first.wait_for(timeout=8000)
    # the neutral-names sentence is there
    assert page.get_by_text("plain names").count() == 1
    assert_clean(web)


def test_new_form_problems_next_to_the_field(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    # a map too small: the problem stands next to the map size field
    page.get_by_label("Map size").fill("5")
    page.get_by_label("Map size").dispatch_event("change")
    page.locator(".t-problem").filter(has_text="at least 12 territories").first.wait_for(timeout=8000)
    # the start button is held back while a problem stands
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    # a fixed map is still held back by the missing name, then free
    page.get_by_label("Map size").fill("24")
    page.get_by_label("Map size").dispatch_event("change")
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    page.get_by_label("Name", exact=True).fill("Odd names")
    create_enabled(page)
    assert not page.get_by_role("button", name="Start tournament").is_disabled()
    assert_clean(web)


def test_new_form_players_change_rows(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    assert page.locator(".t-entrant").count() == 2
    page.get_by_label("Players").select_option("4")
    page.wait_for_timeout(200)
    assert page.locator(".t-entrant").count() == 4
    assert page.locator(".t-count-line").filter(has_text=re.compile(r"That makes 16 games")).count() == 1
    page.get_by_label("Players").select_option("2")
    page.wait_for_timeout(200)
    assert page.locator(".t-entrant").count() == 2
    assert_clean(web)


def test_new_form_bot_player_can_become_a_model(web):
    # a dead model in the book: an entrant may be an AI, the server accepts it here
    status, data, _ = web.request("POST", "/api/models",
                                  {"name": "Dead", "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
                                  token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    page.get_by_label("What plays here").first.select_option("model")
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('select')).some(s => Array.from(s.options).some(o => o.textContent === 'Dead'))",
        timeout=5000)
    assert page.get_by_label("Thinking level").first.count() == 1
    assert_clean(web)


# --- creating and following a real tournament ---------------------------------------------


def test_create_with_bots_and_follow(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    page.get_by_label("Name", exact=True).fill("Bot duel")
    page.get_by_label("Worlds").fill("1")
    page.get_by_label("Rounds").fill("6")
    create_enabled(page)
    page.get_by_role("button", name="Start tournament").click()
    page.wait_for_url(re.compile(r"#/tournaments/[a-z0-9]+"), timeout=8000)
    page.locator(".t-rank-section").wait_for(timeout=8000)
    # the sentence on top: a leader, level players, or the honest words
    page.locator(".t-sentence").filter(
        has_text=re.compile(r"leads with|level|Too few|No games")).first.wait_for(timeout=8000)
    assert page.locator(".t-table").count() >= 1
    # the bar chart is drawn with SVG
    page.locator("svg.t-chart-svg rect").first.wait_for(timeout=12000)
    # the little tournament finishes quickly, then the state is done
    series_id = page.url.split("/tournaments/")[1]
    wait_state(web, series_id, "done")
    # the screen refreshes itself every 5 s while something runs, so the done chip arrives on a tick
    page.locator(".t-state--done").wait_for(timeout=8000)
    # a grid of who won against whom is shown when the summary has differences
    assert page.locator(".t-h2h-section").count() == 1
    assert_clean(web)


def test_stop_and_go_on(web):
    # 64 games: enough to have a window to stop in
    series_id = make_tournament(web, worlds=16, players=4, rounds=30, name="Long duel")
    page = open_screen(web, f"#/tournaments/{series_id}")
    stop = page.get_by_role("button", name="Stop")
    stop.wait_for(timeout=8000)
    stop.click()
    page.get_by_role("button", name="Go on").wait_for(timeout=8000)
    page.get_by_role("button", name="Go on").click()
    stop.wait_for(timeout=8000)  # running again
    stop.click()
    page.get_by_role("button", name="Go on").wait_for(timeout=8000)  # and stopped again
    wait_state(web, series_id, "stopped", timeout=8000)
    assert_clean(web)


def test_watch_opens_the_game_with_the_host_token(web):
    # slow games (round_limit 1000, big map) with four at once: long enough to catch a live one
    series_id = make_tournament(web, worlds=8, players=4, territories=60, rounds=1000, name="Watchable")
    page = open_screen(web, f"#/tournaments/{series_id}")
    # the screen refreshes itself every 5 s while something runs; nudge it so a running game is
    # caught quickly instead of waiting on a tick that may land in a gap between fast games
    watch = page.get_by_role("button", name="Watch")
    deadline = time.time() + 9
    while time.time() < deadline and watch.count() == 0:
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(200)
    watch.first.wait_for(timeout=2000)
    watch.first.click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    # the host token was saved for the game that was opened
    game_id = page.url.split("#/game/")[1].split("?")[0]
    saved = page.evaluate(
        "id => (JSON.parse(localStorage.getItem('pactbreaker.tokens') || '{}')[id] || {}).host", game_id)
    assert saved, "host token was not saved for the watched game"
    # stop the tournament so it does not linger in the background
    web.request("POST", f"/api/series/{series_id}/stop", token=web.admin_token)
    assert_clean(web)


def test_odd_series_id_is_kind(web):
    page = open_screen(web, "#/tournaments/does-not-exist")
    page.get_by_text("not on the server any more").wait_for(timeout=8000)
    assert page.get_by_role("link", name="All tournaments").count() == 1
    assert_clean(web)


def test_edge_six_players_sixty_lands_long_names(web):
    long_name = "A very long table name that goes on and on and should not break the layout"
    bots = ["greedy", "defender", "random", "opportunist", "pacifist", "faker"]
    entrants = [{"name": f"{long_name} {i + 1}", "bot": bots[i]} for i in range(6)]
    status, data, _ = web.request("POST", "/api/series", {
        "name": long_name,
        "settings": {"players": 6, "territories": 60, "win_mode": "round_limit", "round_limit": 6},
        "entrants": entrants, "worlds": 1, "parallel": 2,
    }, token=web.admin_token)
    assert status == 201, data
    series_id = data["id"]
    page = open_screen(web, f"#/tournaments/{series_id}")
    # six ranking rows even with long names
    rank_rows = page.locator(".t-rank-section .t-table tbody tr")
    rank_rows.first.wait_for(timeout=8000)
    assert rank_rows.count() == 6
    page.locator("svg.t-chart-svg rect").first.wait_for(timeout=12000)
    # the page itself does not overflow sideways; the table scrolls inside its box
    overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 2, f"horizontal overflow of {overflow}px"
    # the new form at six players fits too
    form = open_screen(web, "#/tournaments")
    open_new_form(form)
    form.get_by_label("Players").select_option("6")
    form.wait_for_timeout(200)
    assert form.locator(".t-entrant").count() == 6
    form_overflow = form.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    assert form_overflow <= 2, f"form horizontal overflow of {form_overflow}px"
    assert_clean(web)


def test_screenshots(web):
    series_id = make_tournament(web, worlds=2, name="Picture duel")
    made = []
    for viewport in ((1280, 800), (820, 1180), (390, 844)):
        page = open_screen(web, "#/tournaments", viewport)
        page.locator(".t-item").first.wait_for(timeout=5000)
        page.wait_for_timeout(150)
        made.append(web.screenshot_page(page, f"tournaments-list-{viewport[0]}x{viewport[1]}"))
        p = open_screen(web, "#/tournaments", viewport)
        open_new_form(p)
        p.locator(".t-count-line").filter(has_text=re.compile(r"between|no time estimate")).first.wait_for(timeout=8000)
        p.wait_for_timeout(150)
        made.append(web.screenshot_page(p, f"tournaments-new-{viewport[0]}x{viewport[1]}"))
        q = open_screen(web, f"#/tournaments/{series_id}", viewport)
        q.locator(".t-table").first.wait_for(timeout=5000)
        q.wait_for_timeout(150)
        made.append(web.screenshot_page(q, f"tournaments-one-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 9
    assert_clean(web)