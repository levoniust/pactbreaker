"""Play screen tests: game.js and game.css against the real server with bots.

Real board, map and chat; only the test without a chat removes it from a copy
of the web folder. Whole games are played by clicking only what the screen
offers, at all three sizes.
"""

from __future__ import annotations

import re
import shutil
import threading
import time

import pytest

from pactbreaker.server import GameServer
from pactbreaker.settings import make as make_settings
from tests.web.conftest import WEB_DIR, Web

def _make_fixture(tmp_path, browser, with_chat=True):
    web_dir = tmp_path / "web"
    shutil.copytree(WEB_DIR, web_dir)
    if not with_chat:
        (web_dir / "js" / "chat.js").unlink()
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(web_dir))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    fixture = Web(f"http://127.0.0.1:{httpd.server_address[1]}", httpd, browser, tmp_path)
    fixture.page = fixture.new_page()
    return fixture, httpd, thread


@pytest.fixture
def gweb(tmp_path, browser):
    fixture, httpd, thread = _make_fixture(tmp_path, browser, with_chat=True)
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture
def gweb_nochat(tmp_path, browser):
    fixture, httpd, thread = _make_fixture(tmp_path, browser, with_chat=False)
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def quick_settings(round_limit=2):
    settings = make_settings("quick").to_dict()
    settings["players"] = 2
    settings["round_limit"] = round_limit
    return settings


def open_game(web, game, seat=0, viewport=(1280, 800), pace="instant", guide_seen=True):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    entry = {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}
    page.evaluate(
        """async ([id, entry, pace, guideSeen]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', pace);
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', guideSeen);
        }""",
        [game["id"], entry, pace, guide_seen],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def open_host(web, game, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, host]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(id, {host});
        }""",
        [game["id"], game["host_token"]],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def _visible_enabled(page, name):
    locator = page.get_by_role("button", name=name)
    try:
        if locator.count() and locator.first.is_visible() and locator.first.is_enabled(timeout=400):  # it may be gone by now
            return locator.first
    except Exception:
        return None
    return None


def play_to_end(page, deadline=14.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        try:
            if page.get_by_role("heading", name="Game over").count() and page.get_by_role("heading", name="Game over").first.is_visible():
                return True
        except Exception:
            pass
        if page.locator("dialog").count() and page.get_by_role("heading", name="You were knocked out").count():
            button = _visible_enabled(page, "Keep watching") or _visible_enabled(page, "Fast-forward")
            if button:
                button.click()
                page.wait_for_timeout(100)
                continue
        button = _visible_enabled(page, "Place all on")
        if button:
            button.click()
            page.wait_for_timeout(100)
            continue
        button = _visible_enabled(page, "Place armies")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Reply: thanks") or _visible_enabled(page, "Refuse offer") or _visible_enabled(page, "Accept offer")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Attack")
        if button:
            button.click()
            page.wait_for_timeout(200)
            continue
        button = _visible_enabled(page, "Move armies")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "No more attacks")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "End turn")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Write a reply")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        try:
            pickable = page.locator(".pb-land.pb-pickable")
            if pickable.count() and pickable.first.is_visible():
                pickable.first.click(timeout=1000)
                page.wait_for_timeout(120)
                continue
        except Exception:
            pass
        page.wait_for_timeout(150)
    return False


@pytest.mark.parametrize("viewport", [(1280, 800), (820, 1180), (390, 844)])
def test_whole_game_person_against_bot_by_clicking_only(gweb, viewport):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, viewport=viewport)
    assert play_to_end(page, deadline=14.0), "game did not finish"
    page.get_by_role("link", name="Watch again").wait_for(timeout=5000)
    assert page.get_by_role("link", name="Watch again").first.get_attribute("href") == f"#/replay/{game['id']}"
    page.get_by_role("link", name="Scores").wait_for(timeout=5000)
    page.get_by_role("link", name="Play again").wait_for(timeout=5000)
    assert_clean(gweb)


def test_seat_screen_shows_header_players_and_map(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.get_by_role("heading", name="Pactbreaker").wait_for(timeout=5000)
    page.locator(".g-strip").wait_for(timeout=5000)
    text = page.locator(".g-strip").inner_text()
    assert "Person 1" in text and "Bot 2" in text
    assert "Round" in page.locator(".g-status").inner_text()
    page.locator(".g-turn").wait_for(timeout=5000)
    assert_clean(gweb)


def test_host_watches_without_turn_panel_and_can_pause(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    page.get_by_role("button", name="Pause").wait_for(timeout=10000)
    assert page.get_by_role("button", name="Stop").count() == 0
    assert page.get_by_role("button", name="Replace a player").count() == 0
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Stop").wait_for(timeout=5000)
    page.get_by_role("button", name="Replace a player").wait_for(timeout=5000)
    assert page.get_by_role("button", name="Place armies").count() == 0
    assert page.get_by_role("button", name="Attack").count() == 0
    page.get_by_role("button", name="Pause").click()
    page.get_by_role("button", name="Pausing...").or_(page.get_by_role("button", name="Paused, go on")).first.wait_for(timeout=12000)
    assert_clean(gweb)


def test_buttons_of_the_host_stay_the_same_while_the_clock_runs(gweb):
    """A button that is replaced between press and release loses the click."""
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    page.get_by_role("button", name="Pause").wait_for(timeout=10000)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Stop").wait_for(timeout=5000)
    page.evaluate("""() => { window.kept = [...document.querySelectorAll('button')].filter((b) => ['Pause', 'Stop', 'Replace a player'].includes(b.innerText)); }""")
    page.wait_for_timeout(2600)
    assert page.evaluate("window.kept.length === 3 && window.kept.every((b) => b.isConnected)")
    box = page.get_by_role("button", name="Pause").bounding_box()
    page.mouse.move(box["x"] + 10, box["y"] + 10)
    page.mouse.down()
    page.wait_for_timeout(1300)  # a slow finger, longer than one tick of the clock
    page.mouse.up()
    page.get_by_role("button", name="Pausing...").or_(page.get_by_role("button", name="Paused, go on")).first.wait_for(timeout=5000)
    assert_clean(gweb)


def test_header_is_slim_and_options_panel_holds_the_rest(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    header = page.locator(".g-header")
    header.wait_for(timeout=5000)
    assert header.bounding_box()["height"] <= 48
    assert page.get_by_role("button", name="Stop").count() == 0
    page.get_by_role("button", name="Options").click()
    panel = page.locator(".g-options")
    assert panel.is_visible()
    assert page.locator(".g-options select", has_text="Grid").count() >= 0
    assert page.get_by_label("Look").count() == 1
    assert page.get_by_label("Speed of other turns").count() == 1
    assert page.get_by_label("Dice display").count() == 1
    assert page.get_by_role("link", name="Help").count() == 1
    assert page.get_by_role("button", name="Leave").count() == 1
    assert page.get_by_role("button", name="Stop").count() == 1
    assert page.get_by_role("button", name="Replace a player").count() == 1
    assert "Open thoughts" not in panel.inner_text()
    page.keyboard.press("Escape")
    assert not panel.is_visible()


def test_players_one_row_and_turn_panel_compact(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-strip .g-player").first.wait_for(timeout=5000)
    boxes = [card.bounding_box() for card in page.locator(".g-strip .g-player").all()]
    assert len(boxes) >= 2
    assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 2
    assert page.locator(".g-turn").bounding_box()["height"] <= 150
    assert "Place" in page.locator(".g-steps").inner_text()
    assert "Attack" in page.locator(".g-steps").inner_text()
    assert "Move" in page.locator(".g-steps").inner_text()
    status = page.locator(".pb-map-status")
    assert status.is_hidden() and status.inner_text() == ""
    title = page.evaluate("document.title")
    assert title == "Your turn - Pactbreaker" or title.startswith("(1) Your answer - Pactbreaker"), title
    assert_clean(gweb)


def _pickable_ids(page):
    return page.locator(".pb-land.pb-pickable").evaluate_all(
        "els => els.map(el => el.getAttribute('data-id'))")


def _land_by_name(page, name):
    return page.locator(f'.pb-land[aria-label^="{name},"]')


def test_placement_preview_shift_long_press_and_start_over(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-turn").wait_for(timeout=5000)
    if "Place" not in page.locator(".g-turn").inner_text():
        page.wait_for_timeout(500)
    ids = _pickable_ids(page)
    assert ids, "no own land is pickable for placement"
    land = page.locator(f'.pb-land.pb-pickable[data-id="{ids[0]}"]')
    before = int(land.get_attribute("data-armies"))
    land.click(modifiers=["Shift"])
    page.wait_for_timeout(200)
    after = int(land.get_attribute("data-armies"))
    assert after > before
    assert page.get_by_role("button", name="Start over").first.is_enabled()
    page.get_by_role("button", name="Start over").click()
    page.wait_for_timeout(200)
    assert int(land.get_attribute("data-armies")) == before
    assert not page.get_by_role("button", name=re.compile(r"\d+ still to place")).is_enabled()
    box = land.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.wait_for_timeout(650)
    page.mouse.up()
    page.wait_for_timeout(200)
    # a long press adds 5 (capped at what is due), not just 1
    assert int(land.get_attribute("data-armies")) > before + 1
    page.get_by_role("button", name="Start over").click()
    page.wait_for_timeout(200)
    assert int(land.get_attribute("data-armies")) == before
    land.click()
    page.wait_for_timeout(200)
    assert int(land.get_attribute("data-armies")) == before + 1
    assert_clean(gweb)


def _to_attack_phase(page, deadline=12.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        text = page.locator(".g-turn").inner_text() if page.locator(".g-turn").count() else ""
        if "Attack?" in text or "attacks" in text or "From " in text:
            return True
        button = _visible_enabled(page, "Place all on")
        if button:
            button.click(); page.wait_for_timeout(150); continue
        button = _visible_enabled(page, "Place armies")
        if button:
            button.click(); page.wait_for_timeout(150); continue
        pickable = page.locator(".pb-land.pb-pickable")
        if pickable.count() and "Place" in text:
            pickable.first.click(); page.wait_for_timeout(120); continue
        page.wait_for_timeout(150)
    return False


def test_attack_click_changes_from_and_from_again_cancels(gweb):
    for _ in range(4):  # on some worlds the bot leaves me only one land that can attack
        page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
        assert _to_attack_phase(page), "never reached the attack step"
        own = page.locator(".pb-land.pb-pickable[data-owner='0']").evaluate_all("els => els.map(el => el.getAttribute('data-id'))")
        ids = own + [land for land in _pickable_ids(page) if land not in own]  # an own land first: an enemy land chooses a pair at once
        if own and len(ids) >= 2:
            break
    assert len(ids) >= 2, f"need two pickable lands, got {ids}"
    page.locator(f'.pb-land.pb-pickable[data-id="{ids[0]}"]').click()
    page.wait_for_timeout(250)
    title1 = page.locator(".g-turn-title").inner_text()
    assert title1.startswith("From ")
    from_name = title1[len("From "):]
    # second pick: either a new start land or a target; the title must change
    page.locator(f'.pb-land.pb-pickable[data-id="{ids[1]}"]').click()
    page.wait_for_timeout(300)
    title2 = page.locator(".g-turn-title").inner_text()
    assert title2 != title1, (title1, title2)
    current_from = title2.split(" attacks ")[0] if " attacks " in title2 else title2[len("From "):]
    _land_by_name(page, current_from).click()
    page.wait_for_timeout(250)
    assert page.locator(".g-turn-title").inner_text() == "Attack?"
    assert page.get_by_role("button", name="Attack", exact=True).count() == 0
    assert not page.get_by_role("button", name="No target yet").is_enabled()
    assert_clean(gweb)


def test_phone_shows_map_and_all_buttons_on_one_screen(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, viewport=(390, 844))
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(300)
    map_box = page.locator(".g-map").bounding_box()
    turn_box = page.locator(".g-turn").bounding_box()
    assert map_box["height"] >= 0.8 * 390  # as wide as the window: a world would not get larger in a taller box
    buttons = [b.bounding_box() for b in page.locator(".g-turn button:visible").all()]
    assert buttons and max(b["y"] + b["height"] for b in buttons) <= 844, buttons  # no scrolling to play
    assert turn_box["y"] >= map_box["y"] + map_box["height"] - 2
    cards = [c.bounding_box() for c in page.locator(".g-strip .g-player").all()]
    assert max(c["y"] for c in cards) - min(c["y"] for c in cards) < 2
    assert_clean(gweb)


def test_screenshots_at_three_sizes(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.wait_for_timeout(400)
    made = []
    for index, viewport in enumerate([(1280, 800), (820, 1180), (390, 844)]):
        current = page if index == 0 else open_game(gweb, game, viewport=viewport)
        current.wait_for_timeout(300)
        made.append(gweb.screenshot_page(current, f"game-{viewport[0]}x{viewport[1]}"))
    assert all(path.exists() and path.stat().st_size > 0 for path in made)
    assert_clean(gweb)


def test_first_game_offers_guide(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, guide_seen=False, pace="normal")
    page.get_by_text("Welcome").wait_for(timeout=10000)
    for _ in range(5):
        page.get_by_role("button", name="Next").wait_for(timeout=5000)
        page.get_by_role("button", name="Next").click()
    page.get_by_role("button", name="Play").wait_for(timeout=5000)
    page.get_by_role("button", name="Play").click()
    page.wait_for_timeout(300)
    assert page.evaluate("JSON.parse(localStorage.getItem('pactbreaker.guide.seen'))") is True
    assert_clean(gweb)


def test_game_works_without_chat(gweb_nochat):
    game = gweb_nochat.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb_nochat, game)
    page.locator(".g-turn").wait_for(timeout=5000)
    assert "Talk is not available" in page.locator(".g-chat").inner_text()
    assert play_to_end(page, deadline=14.0)
    assert gweb_nochat.page_errors == []


def test_odd_addresses_do_not_crash(gweb):
    page = gweb.goto("#/game/")
    page.get_by_role("heading", name="No game given").wait_for(timeout=5000)
    page = gweb.new_page(path=None)
    page.goto(gweb.base_url + "#/game/unknown123")
    page.get_by_role("heading", name="Could not open the game").wait_for(timeout=10000)
    assert_clean(gweb)


def test_six_players_load(gweb):
    settings = quick_settings(round_limit=1)
    settings.update({"players": 6, "territories": 24, "regions": 5})
    game = gweb.new_game(["person", "bot", "bot", "bot", "bot", "bot"], settings=settings)
    page = open_game(gweb, game)
    page.locator(".g-strip .g-player").first.wait_for(timeout=5000)
    assert page.locator(".g-strip .g-player").count() == 6
    assert_clean(gweb)


def test_reload_in_the_middle(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-turn").wait_for(timeout=5000)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.locator(".g-turn").wait_for(timeout=5000)
    assert_clean(gweb)


def test_cheat_keys_open_a_dialog(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-map svg").wait_for(timeout=5000)
    page.keyboard.press("i")
    page.keyboard.press("l")
    page.keyboard.press("m")
    page.get_by_role("heading", name="Open all thoughts?").wait_for(timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert_clean(gweb)


def test_placing_says_what_stands_next_door(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".pb-land.pb-pickable").first.wait_for(timeout=8000)
    status, view, _ = gweb.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    assert status == 200
    lands, names = view["territories"], [land["name"] for land in view["world"]["territories"]]
    land = int(_pickable_ids(page)[0])
    page.locator(f'.pb-land[data-id="{land}"]').press("Enter")
    sentence = page.locator(".g-turn-sentence")
    sentence.filter(has_text=f"{names[land]} will have {lands[land]['armies'] + 1}.").wait_for(timeout=3000)
    near = [b if a == land else a for a, b in (edge[:2] for edge in view["world"]["edges"]) if land in (a, b)]
    enemies = [n for n in near if lands[n]["owner"] == 1]
    text = sentence.inner_text()
    if enemies:
        most = max(lands[n]["armies"] for n in enemies)
        assert text.endswith(f" with {most}.") and any(f"on {names[n]} with" in text for n in enemies if lands[n]["armies"] == most), text
    else:
        assert "safe here" in text or "only empty land" in text, text
    assert page.locator(f'.pb-land[data-id="{land}"] .pb-land-plus').text_content() == "+1"


def test_the_move_button_says_what_is_missing(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    main, title = page.locator(".g-turn .g-main-btn"), page.locator(".g-turn-title")
    for _step in range(60):
        if title.count() and title.inner_text().startswith("Move armies once"):
            break
        for name in ("No more attacks", "Place armies", "Place all on", "Suggest"):
            button = _visible_enabled(page, name)
            if button:
                button.click()
                break
        page.wait_for_timeout(150)
    assert main.is_disabled() and main.inner_text() == "No land chosen yet"
    ids = _pickable_ids(page)
    if not ids:  # a game in which nobody has an army to spare
        assert "nothing to move" in page.locator(".g-turn-sentence").inner_text()
        return
    view = gweb.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[1]
    mine = {i for i, land in enumerate(view["territories"]) if land["owner"] == 0}
    for land in map(int, ids):  # a land with nowhere to send its armies is no choice
        assert any(land in edge[:2] and set(edge[:2]) <= mine for edge in view["world"]["edges"]), land
    page.locator(f'.pb-land[data-id="{ids[0]}"]').press("Enter")
    start = int(ids[0])
    joined, queue = {start}, [start]
    while queue:
        here = queue.pop()
        for edge in view["world"]["edges"]:
            if here in edge[:2] and set(edge[:2]) <= mine:
                new = set(edge[:2]) - joined
                joined |= new
                queue.extend(new)
    if len(joined) == 2:  # one way is no question: it is chosen already
        page.get_by_role("button", name="Move armies", exact=True).wait_for(timeout=3000)
        assert main.is_enabled()
    else:
        page.get_by_role("button", name="Where to?").wait_for(timeout=3000)
        assert main.is_disabled()


def test_a_sent_message_leaves_the_box(gweb):
    """The box was drawn anew while the message was on its way, and the words came back into it."""
    game = gweb.new_game(["person", "bot", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".c-status", has_text="Talking starts with your first turn.").wait_for(timeout=8000)
    assert page.locator("#c-msg-text").count() == 0
    for _step in range(60):  # until the set-up is over
        if page.locator("#c-msg-text").count():
            break
        for name in ("Place armies", "Place all on", "Suggest"):
            button = _visible_enabled(page, name)
            if button:
                button.click()
                break
        page.wait_for_timeout(150)
    to = page.locator("#c-msg-to")
    for words, whom in (("Hello all", "all"), ("Still there?", "1")):
        to.select_option(whom)
        page.locator("#c-msg-text").fill(words)
        page.get_by_role("button", name="Send message").click()
        page.locator(".c-message .c-text", has_text=words).wait_for(timeout=5000)
        page.wait_for_timeout(700)
        assert page.locator("#c-msg-text").input_value() == ""
        assert page.locator(".c-silent", has_text="did not answer").count() >= 1
        # one message to everyone per turn: the list says so, and nobody else is chosen by itself
        assert to.locator("option[value=all]").is_disabled() and "again next turn" in to.locator("option[value=all]").inner_text()
        assert to.input_value() in ("", whom)
    limit = gweb.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[1]["settings"]["messages_per_turn"]
    for number in range(2, limit):
        to.select_option("1")
        page.locator("#c-msg-text").fill(f"number {number}")
        page.get_by_role("button", name="Send message").click()
        page.locator(".c-message .c-text", has_text=f"number {number}").wait_for(timeout=5000)
        page.wait_for_timeout(300)
    page.locator(".c-status", has_text="You have said all you can in this turn").wait_for(timeout=3000)
