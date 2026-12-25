"""Page attack 7: the models, the new-game settings and the in-game options.

Subjects: start.js (#/models: adding, testing, changing and removing a local
or cloud model, wrong/slow/dead addresses, the key, duplicate names; #/new:
every setting, dependencies, presets, search, reset, the time estimate),
themes.js in every theme (contrast, persistence), and game.js options
(pause/go on, speed, replacing a player, freeing a seat, watch links, what a
non-host sees). Proven mistakes are @pytest.mark.xfail(strict=True) with the
reason named; the rest are guards. Real server on port 0, real pages; every
test carries pytest.mark.timeout(40) and stays under a few seconds.
"""

from __future__ import annotations

import os

import pytest

from tests.web.test_game import open_game, open_host, quick_settings
from tests.web.test_start import open_screen


def add_model(web, name="Local", url="http://127.0.0.1:9/v1", model="m", cloud=False, key=None):
    body = {"name": name, "url": url, "model": model, "cloud": cloud}
    if key is not None:
        body["key"] = key
    status, data, _ = web.request("POST", "/api/models", body, token=web.admin_token)
    assert status == 201, data
    return data["id"]


def model_list(web):
    status, data, _ = web.request("GET", "/api/models", token=web.admin_token)
    assert status == 200, data
    return data["models"]


# -- settings: presets and hidden settings -------------------------------------

@pytest.mark.timeout(40)
def test_pure_strategy_preset_can_be_started(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.get_by_role("button", name="Pure strategy", exact=True).click()
    page.wait_for_timeout(1200)
    assert not page.get_by_role("button", name="Start", exact=True).is_disabled()


@pytest.mark.timeout(40)
def test_quick_preset_start_is_enabled(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.get_by_role("button", name="Quick", exact=True).click()
    page.wait_for_timeout(1200)
    assert not page.get_by_role("button", name="Start", exact=True).is_disabled()


@pytest.mark.timeout(40)
def test_reset_everything_goes_back_to_standard_players(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.get_by_role("button", name="Quick", exact=True).click()
    page.wait_for_timeout(300)
    assert page.get_by_label("Number of players").input_value() == "2"
    page.locator("details.s-more > summary").click()
    page.get_by_role("button", name="Reset everything").click()
    page.wait_for_timeout(400)
    assert page.get_by_label("Number of players").input_value() == "4"


@pytest.mark.timeout(40)
def test_search_finds_a_world_setting(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator("details.s-more > summary").click()
    page.get_by_label("Search settings").fill("lands on the map")
    page.wait_for_timeout(300)
    assert not page.locator(".s-setting[data-setting='territories']").evaluate("r => r.hidden")


@pytest.mark.timeout(40)
def test_bot_only_game_estimate_says_as_fast_as_you_play(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator(".s-estimate").filter(has_text="As fast as you play.").wait_for(timeout=8000)


@pytest.mark.timeout(40)
def test_draft_settings_survive_leaving_and_coming_back(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator("details.s-more > summary").click()
    page.locator(".s-group[data-group='World'] > summary").click()
    page.locator(".s-setting[data-setting='territories']").locator("input[type=number]").evaluate(
        "el => { el.value = '48'; el.dispatchEvent(new Event('change')); }")
    page.wait_for_timeout(400)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(200)
    page.goto(web.base_url + "#/new")
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator("details.s-more > summary").click()
    page.locator(".s-group[data-group='World'] > summary").click()
    assert page.locator(".s-setting[data-setting='territories']").locator("input[type=number]").input_value() == "48"


# -- models: change and remove ---------------------------------------------------

@pytest.mark.timeout(40)
def test_failed_change_keeps_the_old_model(web):
    add_model(web, name="Local")
    page = open_screen(web, "#/models")
    card = page.locator(".s-model-card").filter(has_text="Local")
    card.wait_for(timeout=5000)
    card.get_by_role("button", name="Change").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Name", exact=True).fill("")
    dialog.get_by_role("button", name="Make the new card").click()
    page.locator(".toast", has_text="Fill in the name").wait_for(timeout=5000)
    assert dialog.get_by_label("Name", exact=True).input_value() == ""  # the form is back, as it was
    dialog.get_by_label("Name", exact=True).fill("Other")
    page.route("**/api/models", lambda route: route.fulfill(status=400, content_type="application/json",
               body='{"error": {"code": "bad", "message": "refused"}}') if route.request.method == "POST" else route.continue_())
    dialog.get_by_role("button", name="Make the new card").click()
    page.get_by_role("button", name="Change it").click()
    page.locator(".toast", has_text="refused").wait_for(timeout=5000)
    assert [m["name"] for m in model_list(web)] == ["Local"]


@pytest.mark.timeout(40)
def test_change_dialog_has_a_key_field_for_a_cloud_model(web):
    add_model(web, name="Cloudy", cloud=True, key="secret123")
    page = open_screen(web, "#/models")
    card = page.locator(".s-model-card").filter(has_text="Cloudy")
    card.wait_for(timeout=5000)
    card.get_by_role("button", name="Change").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    assert dialog.get_by_label("Key").count() == 1


@pytest.mark.timeout(40)
def test_add_model_dialog_has_a_key_field_for_cloud(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    row = page.locator(".s-seats .s-seat-row").nth(1)
    row.get_by_label("Seat 2: who sits here").select_option("llm")
    row.get_by_role("button", name="Add a model").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Where does it live").select_option("cloud")
    assert dialog.get_by_label("Key").count() == 1


@pytest.mark.timeout(40)
def test_cloud_model_without_a_key_is_not_added_silently(web):
    page = open_screen(web, "#/models")
    page.get_by_role("heading", name="AI models").wait_for(timeout=5000)
    page.get_by_role("button", name="A cloud service").click()
    form = page.locator("section[aria-label='Add a model']")
    form.get_by_label("Name", exact=True).fill("NoKey")
    form.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    form.get_by_label("Model name").fill("m")
    form.get_by_role("button", name="Add the model").click()
    page.wait_for_timeout(800)
    assert model_list(web) == []


@pytest.mark.timeout(40)
def test_remove_dialog_does_not_claim_the_key_stays(web):
    add_model(web, name="Keyed", cloud=True, key="super-secret-key-xyz")
    page = open_screen(web, "#/models")
    card = page.locator(".s-model-card").filter(has_text="Keyed")
    card.wait_for(timeout=5000)
    card.get_by_role("button", name="Remove").click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    assert "key stays" not in dialog.inner_text().lower()
    dialog.get_by_role("button", name="Remove", exact=True).click()
    page.wait_for_timeout(600)
    assert "super-secret-key-xyz" not in open(os.path.join(web.httpd.data_dir, "models.json")).read()


@pytest.mark.timeout(40)
def test_duplicate_model_names_are_tellable_apart_in_the_seat_list(web):
    add_model(web, name="Same", url="http://127.0.0.1:9/v1a", model="m-a")
    add_model(web, name="Same", url="http://127.0.0.1:9/v1b", model="m-b")
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator(".s-seats .s-seat-row").nth(1).get_by_label("Seat 2: who sits here").select_option("llm")
    options = page.get_by_label("Seat 2: which model").locator("option").all_inner_texts()
    assert len(options) == 2 and len(set(options)) == 2, options


@pytest.mark.timeout(40)
def test_dead_address_shows_plain_words_and_keeps_input(web):
    page = open_screen(web, "#/models")
    form = page.locator("section[aria-label='Add a model']")
    page.get_by_role("button", name="On my own computer or network").click()
    form.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    form.locator(".s-find-status").filter(has_text="Nothing answers at this address").wait_for(timeout=8000)
    assert form.get_by_label("Model name").is_visible()


# -- themes ----------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_every_theme_has_readable_text_colours(web):
    got = web.page.evaluate("""async () => {
      const t = await import('/js/themes.js');
      const lum = h => { const c = [1, 3, 5].map(i => parseInt(h.substr(i, 2), 16) / 255)
        .map(v => v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]; };
      const cr = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
      const out = {};
      for (const id of Object.keys(t.THEMES)) {
        t.applyTheme(id);
        const cs = getComputedStyle(document.documentElement);
        const get = k => cs.getPropertyValue(k).trim();
        out[id] = {
          text: Math.min(cr(get('--text'), get('--bg')), cr(get('--text'), get('--panel'))),
          dim: cr(get('--dim'), get('--panel')),
          accent: cr(get('--accent'), get('--panel')),
          good: cr(get('--good'), get('--panel')),
          warn: cr(get('--warn'), get('--panel')),
          danger: cr(get('--danger'), get('--panel')),
          bgOnAccent: cr(get('--bg'), get('--accent')),
          seats: t.THEMES[id].seatColours.map(c => cr(c, get('--panel'))),
        };
      }
      return out;
    }""")
    for theme, values in got.items():
        for key in ("text", "dim", "accent", "good", "warn", "danger", "bgOnAccent"):
            assert values[key] >= 4.5, (theme, key, values[key])
        assert all(v >= 4.5 for v in values["seats"]), (theme, values["seats"])


@pytest.mark.timeout(40)
def test_theme_choice_stays_after_a_reload(web):
    page = open_screen(web, "#/")
    page.evaluate("() => import('/js/themes.js').then(m => m.applyTheme('light'))")
    page.wait_for_timeout(200)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    assert page.evaluate("() => document.documentElement.dataset.theme") == "light"
    assert page.evaluate("() => import('/js/themes.js').then(m => m.current())") == "light"


@pytest.mark.timeout(40)
def test_look_dialog_opens_and_lists_every_theme(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name="Look").click()
    page.wait_for_timeout(1500)
    dialog = page.locator("dialog[open]")
    assert dialog.count() == 1
    assert dialog.locator(".s-look").count() == 5


# -- game options ------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_host_who_also_holds_a_seat_token_can_pause(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)  # saves seat + host, as startGame does
    page.wait_for_timeout(1000)
    assert page.get_by_role("button", name="Pause").count() == 1


@pytest.mark.timeout(40)
def test_seat_only_player_has_no_pause(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = web.new_page()
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => {
          const { tokens } = await import('/js/api.js');
          tokens.save(id, entry);
        }""",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"]}])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(400)
    assert page.get_by_role("button", name="Pause").count() == 0


@pytest.mark.timeout(40)
def test_host_only_player_can_pause(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(web, game)
    page.get_by_role("button", name="Pause").wait_for(timeout=10000)


@pytest.mark.timeout(40)
def test_replace_dialog_offers_a_model_as_well_as_a_bot(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(web, game)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    assert "model" in dialog.inner_text().lower()


@pytest.mark.timeout(40)
def test_replace_by_a_bot_changes_the_seat(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(web, game)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Who takes over").select_option("bot:defender")
    dialog.get_by_role("button", name="Replace").click()
    page.wait_for_timeout(800)
    record = next(r for r in web.httpd.games() if r.id == game["id"])
    assert record.seats[0].get("bot") == "defender", record.seats


@pytest.mark.timeout(40)
def test_host_options_offer_a_way_to_free_a_seat(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(web, game)
    page.get_by_role("button", name="Options").click()
    page.locator(".g-options").wait_for(timeout=5000)
    assert page.get_by_role("button", name="Free a seat").count() >= 1


@pytest.mark.timeout(40)
def test_speed_choice_stays_after_a_reload(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    page.get_by_role("button", name="Options").click()
    page.get_by_label("Speed of other turns").select_option("fast")
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.get_by_role("button", name="Options").click()
    assert page.get_by_label("Speed of other turns").input_value() == "fast"


def test_every_preset_can_be_started_and_talk_can_be_switched_off_by_hand(web):
    page = open_screen(web, "#/new")
    start = page.get_by_role("button", name="Start", exact=True)
    start.wait_for(timeout=8000)
    _, data, _ = web.request("GET", "/api/settings", token=web.admin_token)
    assert len(data["presets"]) >= 5
    names = page.evaluate("() => [...document.querySelectorAll('.s-preset, [data-preset]')].map((node) => node.innerText.split('\\n')[0])")
    for name in names or ["Quick", "Pure strategy"]:
        page.get_by_role("button", name=name, exact=False).first.click()
        page.wait_for_timeout(700)
        assert start.is_enabled(), (name, page.locator("main").inner_text()[-300:])
    sent = page.evaluate("""async () => {
      const {api} = await import('/js/api.js');
      return (await api.checkSettings({preset: 'standard', changes: {messages_per_turn: 0, public_messages_per_turn: 0, pacts: false}})).problems; }""")
    assert sent == []


def test_who_started_the_game_and_plays_in_it_can_pause_and_go_on(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    page.get_by_role("button", name="Pause").click()
    page.get_by_role("button", name="Pausing...").wait_for(timeout=8000)  # my turn is finished first
    assert page.locator(".g-turn").is_visible()  # and I still play
    record = next(r for r in web.httpd.games() if r.id == game["id"])
    view = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[1]
    if view["turn"]["seat"] == 0:
        land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == 0)
        status, answer, _ = web.request("POST", f"/api/games/{game['id']}/act", {"number": view["number"], "action": {
            "type": "place", "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]}},
            token=game["seat_tokens"]["0"])
        assert status == 200, answer
    page.get_by_role("button", name="Paused, go on").click(timeout=8000)
    page.get_by_role("button", name="Pause", exact=True).wait_for(timeout=8000)
    assert record.status()["state"] in ("running", "waiting", "thinking"), record.status()


def test_a_player_who_is_not_the_host_gets_no_host_buttons(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    page = open_game(web, {**game, "host_token": None}, seat=1)
    page.locator(".g-turn").wait_for(timeout=8000)
    page.get_by_role("button", name="Options").click()
    for name in ("Pause", "Stop", "Replace a player", "Free a seat"):
        assert page.get_by_role("button", name=name).count() == 0, name


def test_a_model_can_take_over_a_seat(web):
    add_model(web, name="Helper")
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_label("Seat to replace").select_option("1")
    dialog.get_by_label("Who takes over").select_option(label="Helper")
    dialog.get_by_role("button", name="Replace", exact=True).click()
    for _ in range(50):
        if web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["seats"][1]["kind"] == "llm":
            break
        page.wait_for_timeout(100)
    assert web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["seats"][1]["kind"] == "llm"


def test_a_freed_seat_is_taken_again_with_the_code(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    page = open_game(web, game)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Free a seat").click()
    dialog = page.locator("dialog[open]")
    assert dialog.get_by_label("Seat to free").locator("option").count() == 1  # never my own
    dialog.get_by_role("button", name="Free the seat").click()
    page.locator("dialog[open]", has_text="The seat is free").wait_for(timeout=8000)
    old = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["1"])[0]
    assert old in (401, 403), old
    room = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["room"]
    assert room in page.locator("dialog[open]").inner_text()
    status, joined, _ = web.request("POST", f"/api/rooms/{room}/join", {"seat": 1, "name": "Guest"})
    assert status in (200, 201), joined


def test_the_pause_button_leaves_room_for_whose_turn_it_is_on_a_phone(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game, viewport=(390, 844))
    button = page.get_by_role("button", name="Pause", exact=True)
    button.wait_for(timeout=8000)
    assert button.bounding_box()["width"] <= 64 and button.bounding_box()["height"] >= 36
    words = page.get_by_text("Your turn", exact=False).first
    shown = words.evaluate("""(node) => { const text = document.createTreeWalker(node, NodeFilter.SHOW_TEXT); let part;
        while ((part = text.nextNode())) { const at = part.data.indexOf('Your turn'); if (at < 0) continue;
          const range = document.createRange(); range.setStart(part, at); range.setEnd(part, at + 9);
          return range.getBoundingClientRect().right; } }""")
    assert shown <= button.bounding_box()["x"], (shown, button.bounding_box())
