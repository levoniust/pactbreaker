"""Plain-words tests for the new-game settings and the saves page.

The page must never show an inside name (a setting name or a raw choice such
as ``last_standing``), shares are per cent, a 0 that means off or no limit is
a switch, settings with no effect for the present choices are hidden, and a
hidden setting is sent as its default. Screenshots are taken at the three
sizes in two themes.
"""

from __future__ import annotations

import re

import pytest


pytestmark = pytest.mark.timeout(15)


def open_screen(web, hash_path, viewport=(1280, 800), admin=True, theme=None):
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
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors


def wait_ready(page):
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator(".s-estimate").filter(has_text=re.compile(r"As fast|About")).first.wait_for(timeout=8000)


def open_more(page):
    page.locator("details.s-more > summary").click()


def open_group(page, name):
    page.locator(f".s-group[data-group='{name}'] > summary").click()


def open_all_groups(page):
    # searching expands every group, and clearing the search leaves them open
    page.get_by_label("Search settings").fill("the")
    page.wait_for_timeout(150)  # the groups tell that they are open a moment later; nobody types faster than that
    page.get_by_label("Search settings").fill("")


def row(page, name):
    return page.locator(f".s-setting[data-setting='{name}']")


def set_number(page, name, value):
    row(page, name).locator("input[type='number']").evaluate(
        "(el, v) => { el.value = String(v); el.dispatchEvent(new Event('change')); }", value)


def specs(web):
    status, data, _ = web.request("GET", "/api/settings")
    assert status == 200, data
    return data["specs"]


def test_settings_words_from_the_server_are_plain(web):
    all_specs = specs(web)
    assert all_specs, "no settings came back"
    for spec in all_specs:
        assert spec["label"], spec
        assert spec["help"], spec
        for text in (spec["label"], spec["help"]):
            assert "_" not in text, text
        if "_" in spec["name"]:
            assert spec["name"] not in spec["label"] and spec["name"] not in spec["help"], spec
        if spec["kind"] in ("int", "float"):
            assert "Higher:" in spec["help"], spec
        if spec["kind"] == "bool":
            assert "On:" in spec["help"] or "Off:" in spec["help"], spec
        if spec["kind"] == "choice":
            for choice in spec["choices"]:
                if "_" in choice:
                    assert choice not in spec["label"] and choice not in spec["help"], spec


def test_no_inside_name_on_the_page(web):
    all_specs = specs(web)
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_all_groups(page)
    text = page.locator("body").inner_text()
    for spec in all_specs:
        if "_" in spec["name"]:
            assert spec["name"] not in text, spec["name"]
        for choice in spec.get("choices") or []:
            if "_" in choice:
                assert choice not in text, choice
    assert "Last one standing" in text
    shape_options = row(page, "shape").locator("option").all_inner_texts()
    assert shape_options == ["One big land", "Islands", "A ring", "Two fronts"]
    assert row(page, "shape").locator("option").evaluate_all(
        "els => els.map(el => el.value)") == ["continent", "islands", "ring", "two_fronts"]
    assert "One new army for every this many lands" in row(page, "territory_divisor").inner_text()
    assert "Growing armies start in round" in row(page, "escalation_start").inner_text()
    assert_clean(web)


def test_the_number_of_players_is_only_at_the_top_and_the_end_in_both_places(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_all_groups(page)
    assert row(page, "players").count() == 0
    for name in ("win_mode", "domination_share", "round_limit"):  # a newcomer looked for them in the section
        assert row(page, name).count() == 1, name
    # the way to win needs a number: it shows at the top, in per cent
    page.get_by_label("How the game ends").select_option("domination")
    top = page.locator(".s-top")
    assert top.locator("input[type='number']").input_value() == "60"
    assert "%" in top.inner_text()
    assert "Rounds before the best score wins" not in top.inner_text()
    page.get_by_label("How the game ends").select_option("round_limit")
    assert "Rounds before the best score wins" in top.inner_text()
    assert "%" not in top.locator(".s-stepper").first.inner_text()
    assert_clean(web)


def test_shares_are_per_cent_and_steppers_are_large(web):
    page = open_screen(web, "#/new", viewport=(390, 844))
    wait_ready(page)
    open_more(page)
    open_group(page, "Black Death")
    effort = row(page, "effort_share")
    assert effort.locator("input[type='number']").input_value() == "50"
    assert "%" in effort.inner_text()
    box = effort.locator(".s-step-btn").first.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44, box
    effort.locator(".s-step-btn").first.focus()
    page.keyboard.press("Enter")
    assert effort.locator("input[type='number']").input_value() == "49"
    assert_clean(web)


def test_zero_means_off_or_no_limit_with_a_switch(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "Armies")
    escalation = row(page, "escalation_start")
    assert escalation.locator("input[type='number']").input_value() == "10"
    escalation.get_by_label(re.compile(r"Off")).check()
    assert "Off" in escalation.inner_text()
    assert escalation.locator("input[type='number']").is_disabled()
    open_group(page, "Politics")
    assert "No limit" in row(page, "max_stake").inner_text()
    assert row(page, "max_stake").get_by_label(re.compile(r"No limit")).is_checked()
    assert_clean(web)


def test_hidden_settings_have_no_effect(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "Black Death")
    row(page, "black_death").locator(".s-switch").uncheck()
    assert row(page, "idle_turns").is_hidden()
    assert row(page, "effort_share").is_hidden()
    assert row(page, "final_plague_round").is_visible()
    assert "Off, Final Plague in round 30" in page.locator(".s-group[data-group='Black Death'] > summary").inner_text()
    set_number(page, "final_plague_round", 0)
    assert row(page, "plague_first").is_hidden()
    set_number(page, "final_plague_round", 12)
    assert row(page, "plague_first").is_visible()
    open_group(page, "Politics")
    row(page, "pacts").locator(".s-switch").uncheck()
    for name in ("secret_pacts", "stakes", "sweeteners", "max_stake", "offers_per_pact"):
        assert row(page, name).is_hidden(), name
    assert_clean(web)


def test_groups_open_one_at_a_time_with_a_summary(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "Black Death")
    summary = page.locator(".s-group[data-group='Black Death'] > summary")
    assert "after 2 idle turns" in summary.inner_text()
    assert summary.locator(".s-group-changes").is_hidden()
    open_group(page, "Armies")
    page.wait_for_function(
        "() => !document.querySelector(\".s-group[data-group='Black Death']\").open")
    set_number(page, "start_pool", 5)
    assert page.locator(".s-group[data-group='Armies'] .s-group-changes").inner_text() == "1 changed"
    assert_clean(web)


def test_fog_of_war_appears_from_the_server(web):
    fog = next(spec for spec in specs(web) if spec["name"] == "fog")
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "World")
    fog_row = row(page, "fog")
    assert fog_row.is_visible()
    assert fog["label"] in fog_row.inner_text()
    assert fog["help"] in fog_row.inner_text()
    assert_clean(web)


def test_sent_payload_is_what_is_shown(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "Black Death")
    set_number(page, "idle_turns", 5)
    row(page, "black_death").locator(".s-switch").uncheck()
    assert row(page, "idle_turns").is_hidden()
    page.get_by_label("Seat 1: name at the table").fill("Robin")
    captured = {}

    def handle(route):
        if route.request.method == "POST" and route.request.url.endswith("/api/games"):
            captured["body"] = route.request.post_data_json
            route.abort()
        else:
            route.continue_()

    page.route("**/api/games", handle)
    try:
        page.wait_for_function("() => !document.querySelector('button.s-start').disabled", timeout=8000)
        page.get_by_role("button", name="Start", exact=True).click()
        deadline = 0
        while "body" not in captured and deadline < 40:
            page.wait_for_timeout(100)
            deadline += 1
    finally:
        page.unroute("**/api/games", handle)
    assert "body" in captured, "Start did not send a game"
    settings = captured["body"]["settings"]
    assert settings["black_death"] is False
    assert settings["idle_turns"] == 2, "hidden idle turns must be sent as the default, not as 5"
    assert settings["domination_share"] == 0.6
    assert settings["round_limit"] == 0
    assert_clean(web)


def test_odd_inputs_do_not_break_the_page(web):
    page = open_screen(web, "#/new")
    wait_ready(page)
    open_more(page)
    open_group(page, "World")
    territories = row(page, "territories")
    territories.locator("input[type='number']").evaluate(
        "(el) => { el.value = 'abc'; el.dispatchEvent(new Event('change')); }")
    assert territories.locator("input[type='number']").input_value() == "24"
    set_number(page, "territories", 9999)
    territories.locator(".s-problem").filter(has_text="60").wait_for(timeout=8000)
    set_number(page, "territories", 24)
    page.get_by_label("Search settings").fill("zzzqqq")
    assert page.locator(".s-setting").filter(has_text="Lands on the map").is_hidden()
    page.get_by_label("Search settings").fill("")
    page.get_by_label("How the game ends").select_option("domination")
    page.locator(".s-top .s-stepper input[type='number']").evaluate(
        "(el) => { el.value = '0'; el.dispatchEvent(new Event('change')); }")
    page.wait_for_function("() => document.querySelector('button.s-start').disabled", timeout=8000)
    assert_clean(web)


def test_saves_empty_and_one_enriched(web):
    page = open_screen(web, "#/saves")
    page.get_by_role("heading", name="Saved games").wait_for(timeout=5000)
    assert page.locator(".s-save-card").count() == 0
    assert "No saved games yet" in page.locator("body").inner_text()

    game = web.new_game(seats=["person", "bot"])
    page2 = open_screen(web, "#/")
    page2.evaluate(
        "([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}],
    )
    page2.evaluate("() => { location.hash = '#/saves'; }")
    card = page2.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    line = card.locator(".s-save-line")
    line.filter(has_text="Person 1").wait_for(timeout=8000)
    assert "Bot 2" in line.inner_text()
    assert "Round 1" in line.inner_text()
    assert card.get_by_role("button", name="Go on").count() == 1
    assert card.get_by_role("link", name="Watch").count() == 1
    assert_clean(web)


def test_saves_delete_asks_first(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/saves")
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    card.get_by_role("button", name="Delete").click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    assert "Delete this saved game?" in dialog.inner_text()
    dialog.get_by_role("button", name="Keep").click()
    assert card.get_by_role("button", name="Delete").count() == 1
    card.get_by_role("button", name="Delete").click()
    dialog.wait_for(timeout=5000)
    dialog.get_by_role("button", name="Delete", exact=True).click()
    page.get_by_text("not available on this server yet").wait_for(timeout=8000)
    assert page.locator(".s-save-card").filter(has_text=game["id"][:8]).count() == 1
    assert_clean(web)


def test_saves_with_forty_games(web):
    for _ in range(40):
        web.new_game(seats=["bot", "bot"])
    page = open_screen(web, "#/saves")
    page.get_by_role("heading", name="Saved games").wait_for(timeout=5000)
    page.locator(".s-save-card").nth(39).wait_for(timeout=10000)
    assert page.locator(".s-save-card").count() == 40
    assert page.locator(".s-save-card .s-save-line").count() == 40
    assert_clean(web)


def test_new_game_screenshots_in_two_themes(web):
    made = []
    for theme in ("grid", "light"):
        for viewport in ((1280, 800), (820, 1180), (390, 844)):
            page = open_screen(web, "#/new", viewport, theme=theme)
            wait_ready(page)
            open_more(page)
            open_group(page, "Black Death")
            page.wait_for_timeout(150)
            made.append(web.screenshot_page(page, f"start-settings-{theme}-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 6
    assert_clean(web)


def test_saves_screenshot_on_a_phone(web):
    game = web.new_game(seats=["person", "bot"])
    page = open_screen(web, "#/saves", (390, 844))
    card = page.locator(".s-save-card").filter(has_text=game["id"][:8])
    card.wait_for(timeout=8000)
    page.wait_for_timeout(150)
    assert web.screenshot_page(page, "start-saves-390x844")
    assert_clean(web)


def test_the_end_of_the_game_is_found_in_the_section_and_by_the_search(web):
    page = open_screen(web, "#/new")
    page.get_by_text("More settings", exact=True).click()
    page.get_by_label("Search settings").fill("rounds")
    section = page.locator('[data-group="Ending"]')
    choice = section.locator('[data-setting="win_mode"] select')
    choice.select_option("round_limit", timeout=5000)
    rounds = section.locator('[data-setting="round_limit"] input')
    page.get_by_label("Search settings").fill("")
    rounds.wait_for(timeout=4000)
    assert rounds.input_value() == "12"  # a number that works
    rounds.fill("10")
    rounds.press("Enter")
    # the top of the page and the line beside Start say the same
    page.locator(".s-now", has_text="ends after 10 rounds").wait_for(timeout=4000)
    top = page.get_by_label("How the game ends")
    assert top.input_value() == "round_limit"
    assert "Ends after 10 rounds" in section.locator(".s-group-line").inner_text()
    top.select_option("last_standing")
    assert choice.input_value() == "last_standing" and rounds.is_hidden()
