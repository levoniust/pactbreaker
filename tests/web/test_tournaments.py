"""Tests for the tournament screens: the list (#/tournaments), the short new form and one
tournament (#/tournaments/ID). Headless Chromium against the real server (the `web`
fixture). Bot tournaments on small quick maps only: each test stays well under 15 s.
Screenshots are taken at 1280x800 and 390x844 in the grid and light themes."""

from __future__ import annotations

import re
import time

import pytest


pytestmark = pytest.mark.timeout(15)


def open_screen(web, hash_path, viewport=(1280, 800), admin=True, theme=None):
    """A page on `web` showing `hash_path`, with the admin token in place unless asked not to."""
    page = web.new_page(viewport, path="#/")
    if admin:
        page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if theme:
        page.evaluate("t => localStorage.setItem('pactbreaker-theme', t)", theme)
        page.reload()  # main.js applies the saved look on load
        page.wait_for_load_state("domcontentloaded")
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
    page.locator(".t-pick input[type=checkbox]").first.wait_for(timeout=5000)
    return page


def tick(page, name):
    """Tick one player by its visible name."""
    page.get_by_label(name, exact=False).first.click()


def start_enabled(page):
    return page.wait_for_function(
        "() => { const b = document.querySelector('.t-start'); return b ? !b.disabled : false; }",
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
    page.get_by_text("Tournaments need the admin link").first.wait_for(timeout=5000)
    assert_clean(web)


# --- the new form: the short first screen ------------------------------------------------


def test_first_screen_is_short_and_filled_in(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    # the name is filled in, after the tournaments that already are
    name = page.locator("[data-focus=name]")
    assert name.input_value() == "Tournament 1"
    # the first screen holds only: who plays (ticks), the games slider, and Start
    assert page.locator(".t-pick input[type=checkbox]").count() >= 7  # the seven bots at least
    assert page.locator(".t-slider-row input[type=range]").count() == 1
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    # the reason for the lock stands next to Start
    reason = page.locator(".t-reason")
    assert reason.is_visible()
    assert "at least two players" in reason.inner_text()
    # at 1280x800 the first screen needs no scrolling
    overflow = page.evaluate("() => document.documentElement.scrollHeight - window.innerHeight")
    assert overflow <= 2, f"the first screen scrolls by {overflow}px"
    assert_clean(web)


def test_two_ticks_make_games_and_the_server_estimate(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    tick(page, "Greedy")
    tick(page, "Defender")
    # Fair is the middle stop: 3 maps per pairing, so 6 games with two players
    line = page.locator(".t-games-line")
    line.filter(has_text=re.compile(r"Fair: 3 maps per pairing, 6 games in all")).first.wait_for(timeout=5000)
    estimate = page.locator(".t-estimate")
    estimate.filter(has_text=re.compile(r"That makes 6 games")).first.wait_for(timeout=5000)
    # bots have no thinking time: no number is invented, and there is no model to test first
    estimate.filter(has_text=re.compile(r"Bots play without thinking time")).first.wait_for(timeout=8000)
    assert page.locator(".t-estimate a").count() == 0
    start_enabled(page)
    assert not page.get_by_role("button", name="Start tournament").is_disabled()
    assert page.locator(".t-reason").is_hidden()
    assert_clean(web)


def test_slider_stops_count_games(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    tick(page, "Random")
    tick(page, "Pacifist")
    # Quick look: 1 map per pairing
    page.get_by_role("button", name=re.compile(r"Quick look")).click()
    page.locator(".t-games-line").filter(has_text=re.compile(r"2 games in all")).first.wait_for(timeout=5000)
    assert page.locator(".t-slider-row input[type=range]").input_value() == "0"
    # Thorough: 8 maps per pairing
    page.get_by_role("button", name=re.compile(r"Thorough")).click()
    page.locator(".t-games-line").filter(has_text=re.compile(r"16 games in all")).first.wait_for(timeout=5000)
    assert page.locator(".t-slider-row input[type=range]").input_value() == "2"
    # the slider itself works with the keyboard too
    page.locator(".t-slider-row input[type=range]").focus()
    page.keyboard.press("ArrowLeft")
    page.locator(".t-games-line").filter(has_text=re.compile(r"Fair: 3 maps")).first.wait_for(timeout=5000)
    assert_clean(web)


def test_more_settings_group_defaults_and_diff_sentence(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    more = page.locator("details.t-more")
    assert more.get_attribute("open") is None  # closed at first
    assert page.locator(".t-more-diff").inner_text() == "All at the defaults"
    more.locator("> summary").click()
    # the present defaults
    assert page.locator("[data-focus=territories]").input_value() == "24"
    assert page.locator("[data-focus=rounds]").input_value() == "12"
    assert page.locator("[data-focus=parallel]").input_value() == "1"
    # a short sentence next to the title says what differs from the default
    page.locator("[data-focus=rounds]").fill("60")
    page.locator("[data-focus=rounds]").dispatch_event("change")
    page.locator(".t-more-diff").filter(has_text=re.compile(r"60 rounds")).first.wait_for(timeout=5000)
    page.locator("[data-focus=territories]").fill("48")
    page.locator("[data-focus=territories]").dispatch_event("change")
    page.locator(".t-more-diff").filter(has_text=re.compile(r"Large map, 60 rounds")).first.wait_for(timeout=5000)
    assert_clean(web)


def test_locked_start_reason_opens_the_group_and_focuses(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    tick(page, "Greedy")
    tick(page, "Defender")
    more = page.locator("details.t-more")
    more.locator("> summary").click()
    # a map too small: the server's words stand as the reason next to Start
    page.locator("[data-focus=territories]").fill("5")
    page.locator("[data-focus=territories]").dispatch_event("change")
    reason = page.locator(".t-reason")
    reason.filter(has_text=re.compile(r"at least 12 territories")).first.wait_for(timeout=8000)
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    # the reason is a button: it puts the focus on the setting
    reason.click()
    focused = page.evaluate("() => document.activeElement.getAttribute('data-focus')")
    assert focused == "territories"
    # and a fixed map is free again
    page.locator("[data-focus=territories]").fill("24")
    page.locator("[data-focus=territories]").dispatch_event("change")
    start_enabled(page)
    assert_clean(web)


def test_reason_button_finds_the_players_without_the_group(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    # nothing is ticked: the reason points at the list, not at the closed group
    page.locator(".t-reason").click()
    focused = page.evaluate("() => document.activeElement.getAttribute('data-focus')")
    assert focused == "entrants"
    assert page.locator("details.t-more").get_attribute("open") is None
    assert_clean(web)


def test_model_tick_gets_a_thinking_level(web):
    # a dead model in the book: an entrant may be an AI, the server accepts it here
    status, data, _ = web.request("POST", "/api/models",
                                  {"name": "Dead", "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
                                  token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.t-pick-name')).some(n => n.textContent === 'Dead')",
        timeout=5000)
    tick(page, "Dead")
    page.locator("details.t-more > summary").click()
    level = page.locator(".t-efforts select")
    level.first.wait_for(timeout=5000)
    assert level.first.input_value() == ""  # as the model is set
    level.first.select_option("high")
    page.locator(".t-more-diff").filter(has_text=re.compile(r"thinking level set")).first.wait_for(timeout=5000)
    assert_clean(web)


# --- creating and following a real tournament ---------------------------------------------


def test_create_with_bots_and_follow(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    tick(page, "Greedy")
    tick(page, "Defender")
    # Quick look, and short rounds in the group
    page.get_by_role("button", name=re.compile(r"Quick look")).click()
    page.locator("details.t-more > summary").click()
    page.locator("[data-focus=rounds]").fill("6")
    page.locator("[data-focus=rounds]").dispatch_event("change")
    start_enabled(page)
    page.get_by_role("button", name="Start tournament").click()
    page.wait_for_url(re.compile(r"#/tournaments/[a-z0-9]+"), timeout=8000)
    page.locator(".t-rank-section").wait_for(timeout=8000)
    # the sentence on top: a leader, level players, or the honest words
    page.locator(".t-sentence").filter(
        has_text=re.compile(r"leads with|won|level|Too few|No games|No results")).first.wait_for(timeout=8000)
    # then the table, then the games
    sections = page.locator("main.t-panel > section, main.t-panel > p.t-sentence")
    assert sections.count() >= 3
    assert page.locator(".t-table").count() >= 1
    games = page.locator(".t-games-section")
    assert games.locator(".t-bar[role=progressbar]").count() == 1
    # the little tournament finishes quickly, then the state is done
    series_id = page.url.split("/tournaments/")[1]
    wait_state(web, series_id, "done")
    # the screen refreshes itself every 5 s while something runs, so the done chip arrives on a tick
    page.locator(".t-state--done").wait_for(timeout=8000)
    # a grid of who won against whom is shown when the summary has differences
    assert page.locator(".t-h2h-section").count() == 1
    assert_clean(web)


def test_pause_and_go_on(web):
    # 64 games: enough to have a window to pause in
    series_id = make_tournament(web, worlds=16, players=4, rounds=30, name="Long duel")
    page = open_screen(web, f"#/tournaments/{series_id}")
    pause = page.get_by_role("button", name="Pause")
    pause.wait_for(timeout=8000)
    pause.click()
    page.get_by_role("button", name="Go on").wait_for(timeout=8000)
    page.get_by_role("button", name="Go on").click()
    pause.wait_for(timeout=8000)  # running again
    pause.click()
    page.get_by_role("button", name="Go on").wait_for(timeout=8000)  # and paused again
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
    # pause the tournament so it does not linger in the background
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
    # the new form at six players fits too, at the phone width
    form = open_screen(web, "#/tournaments", (390, 844))
    open_new_form(form)
    for name in ("Greedy", "Defender", "Random", "Opportunist", "Pacifist", "Faker"):
        tick(form, name)
    form.locator(".t-games-line").filter(has_text=re.compile(r"18 games in all")).first.wait_for(timeout=5000)
    # long model names wrap: no sideways overflow anywhere
    overflow = form.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 2, f"form horizontal overflow of {overflow}px"
    assert_clean(web)


def test_edge_too_many_ticks_are_refused(web):
    page = open_screen(web, "#/tournaments")
    open_new_form(page)
    for name in ("Greedy", "Defender", "Random", "Opportunist", "Pacifist", "Faker", "Traitor"):
        tick(page, name)
    page.locator(".t-reason").filter(has_text=re.compile(r"At most 6 players")).first.wait_for(timeout=5000)
    assert page.get_by_role("button", name="Start tournament").is_disabled()
    # untick one and it is free again
    page.get_by_label("Traitor").first.click()
    start_enabled(page)
    assert_clean(web)


def test_edge_model_book_unreachable_keeps_bots(web):
    # the model book cannot be read: the page says so and bots still work
    page = web.new_page((1280, 800), path="#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.route("**/api/models*", lambda route: route.abort())
    page.evaluate("() => { location.hash = '#/tournaments'; }")
    page.get_by_role("button", name="New tournament").wait_for(timeout=5000)
    page.get_by_role("button", name="New tournament").click()
    page.get_by_text("model book could not be read").wait_for(timeout=5000)
    tick(page, "Greedy")
    tick(page, "Defender")
    start_enabled(page)
    assert not page.get_by_role("button", name="Start tournament").is_disabled()
    assert_clean(web)


def test_screenshots(web):
    series_id = make_tournament(web, worlds=2, name="Picture duel")
    made = []
    for theme in ("grid", "light"):
        for viewport in ((1280, 800), (390, 844)):
            page = open_screen(web, "#/tournaments", viewport, theme=theme)
            page.locator(".t-item").first.wait_for(timeout=5000)
            page.wait_for_timeout(150)
            made.append(web.screenshot_page(page, f"tournaments-list-{theme}-{viewport[0]}x{viewport[1]}"))
            p = open_screen(web, "#/tournaments", viewport, theme=theme)
            open_new_form(p)
            tick(p, "Greedy")
            tick(p, "Defender")
            p.locator(".t-estimate").filter(
                has_text=re.compile(r"That makes 6 games")).first.wait_for(timeout=8000)
            p.wait_for_timeout(150)
            made.append(web.screenshot_page(p, f"tournaments-new-{theme}-{viewport[0]}x{viewport[1]}"))
            q = open_screen(web, f"#/tournaments/{series_id}", viewport, theme=theme)
            q.locator(".t-table").first.wait_for(timeout=5000)
            q.wait_for_timeout(150)
            made.append(web.screenshot_page(q, f"tournaments-one-{theme}-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 12
    assert_clean(web)