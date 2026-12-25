"""Page attack 6: the map editor and the helpers around a game.

Subjects: editor.js (drawing, joining and removing lands and regions, undo,
saving/loading, renaming, leaving with unsaved work, keyboard, phone),
guide.js, turnbell.js, speech.js, sound.js, habits.js, highlights.js,
interview.js. Proven faults are @pytest.mark.xfail(strict=True) with the
reason named; the rest are guards that pass. Boards are built by hand, never
left to luck. Every test is under a few seconds.
"""

from __future__ import annotations

import json
import math
import struct

import pytest

from tests.web.test_editor import drag, open_editor, tap


def mark_errors(web):
    return len(web.console_errors) + len(web.page_errors)


def errors_since(web, mark):
    # a refused Save is a real 400 from the server; that resource error is the
    # expected answer, not a page fault (as in test_game.assert_clean)
    return [e for e in web.console_errors[mark:] if "Failed to load resource" not in e] + web.page_errors


def map_data(page):
    return page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")


def problems(page):
    return page.evaluate("import('/js/editor.js').then(m => m.currentProblems())")


def _kb_to(page, cx, cy, start):
    """Move the editor cursor from (row, col) `start` to cell (cx, cy)."""
    r, c = start
    while r < cy:
        page.keyboard.press("ArrowDown")
        r += 1
    while r > cy:
        page.keyboard.press("ArrowUp")
        r -= 1
    while c < cx:
        page.keyboard.press("ArrowRight")
        c += 1
    while c > cx:
        page.keyboard.press("ArrowLeft")
        c -= 1


# -- editor: sea routes and joins -------------------------------------------------

@pytest.mark.timeout(40)
def test_sea_route_retap_removes_it(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 20, 40)
    page.get_by_role("button", name="Sea route", exact=True).click()
    tap(page, 20, 20)
    tap(page, 20, 40)
    assert map_data(page)["sea"] == [[0, 1]]
    tap(page, 20, 20)
    tap(page, 20, 40)
    assert map_data(page)["sea"] == [], map_data(page)
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_keyboard_sea_route_retap_removes_it(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 20, 40)
    page.get_by_role("button", name="Sea route", exact=True).click()
    page.locator(".ed-svg").focus()
    _kb_to(page, 20, 20, (40, 20))
    page.keyboard.press("Enter")
    _kb_to(page, 20, 40, (20, 20))
    page.keyboard.press("Enter")
    assert map_data(page)["sea"] == [[0, 1]], map_data(page)
    _kb_to(page, 20, 20, (40, 20))
    page.keyboard.press("Enter")
    _kb_to(page, 20, 40, (20, 20))
    page.keyboard.press("Enter")
    assert map_data(page)["sea"] == [], map_data(page)
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_join_keeps_sea_route_to_merged_land(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)  # A = 0
    tap(page, 20, 40)  # B = 1
    tap(page, 20, 60)  # C = 2
    page.get_by_role("button", name="Sea route", exact=True).click()
    tap(page, 20, 40)
    tap(page, 20, 60)
    assert map_data(page)["sea"] == [[1, 2]]
    page.get_by_role("button", name="Join two lands", exact=True).click()
    tap(page, 20, 40)  # B first, then A: B joins into A
    tap(page, 20, 20)
    assert map_data(page)["sea"] == [[0, 1]], map_data(page)
    assert errors_since(web, mark) == []


# -- editor: the wrong land is named ------------------------------------------------

@pytest.mark.timeout(40)
def test_status_names_the_chosen_land(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    name = map_data(page)["lands"][0]["name"]
    page.get_by_role("button", name="Join two lands", exact=True).click()
    tap(page, 20, 20)
    assert name in page.locator(".ed-status").inner_text()
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_rename_dialog_names_the_renamed_land(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 20, 40)
    names = [land["name"] for land in map_data(page)["lands"]]
    assert names[0] != names[1]
    page.get_by_role("button", name="Name", exact=True).click()
    tap(page, 20, 40)  # second land
    dialog = page.locator("dialog[open]")
    assert dialog.count() == 1
    assert names[1] in dialog.inner_text(), dialog.inner_text()
    dialog.locator("input").fill("Testland")
    dialog.get_by_role("button", name="Name it").click()
    page.wait_for_timeout(150)
    assert map_data(page)["lands"][1]["name"] == "Testland"
    assert errors_since(web, mark) == []


# -- editor: guards ------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_drag_makes_one_land(web):
    page, mark = open_editor(web)
    drag(page, 20, 20, 30, 20, steps=5)
    assert len(map_data(page)["lands"]) == 1, map_data(page)
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_keyboard_paint_at_the_square(web):
    page, mark = open_editor(web)
    page.locator(".ed-svg").focus()
    page.keyboard.press("Enter")
    assert len(map_data(page)["lands"]) == 1
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_save_one_land_says_why(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast", timeout=5000)
    assert "at least 6 lands" in page.locator(".toast").first.inner_text()
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_empty_sea_then_reload_keeps_it_empty(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 20, 40)
    tap(page, 20, 60)
    assert len(map_data(page)["lands"]) == 3
    page.get_by_role("button", name="Empty sea").click()
    page.wait_for_timeout(120)
    assert map_data(page)["lands"] == []
    page.reload()
    page.wait_for_selector(".ed-svg")
    page.wait_for_timeout(300)
    assert map_data(page)["lands"] == [], map_data(page)
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_region_tool_puts_land_in_new_region(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 20, 40)
    page.get_by_role("button", name="Region", exact=True).click()
    page.locator(".ed-chip").nth(1).click()
    tap(page, 20, 40)
    data = map_data(page)
    assert len(data["regions"]) == 2, data
    assert data["lands"][1]["region"] == 1, data
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_new_paint_clears_redo(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(80)
    assert len(map_data(page)["lands"]) == 0
    page.get_by_role("button", name="Redo").click()
    page.wait_for_timeout(80)
    assert len(map_data(page)["lands"]) == 1
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(80)
    tap(page, 40, 40)
    page.wait_for_timeout(80)
    assert page.get_by_role("button", name="Redo").is_disabled()
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_random_world_large_is_usable(web):
    page, mark = open_editor(web)
    page.get_by_role("button", name="Large random world, 40 lands").click()
    page.wait_for_selector(".toast:has-text('A random world is ready')", timeout=10000)
    data = map_data(page)
    assert 6 <= len(data["lands"]) <= 40
    assert problems(page) == [], problems(page)
    assert errors_since(web, mark) == []


@pytest.mark.parametrize("region_tool", [False, True])
@pytest.mark.timeout(40)
def test_phone_editor_fits(web, region_tool):
    page, mark = open_editor(web, viewport=(390, 844))
    if region_tool:
        page.get_by_role("button", name="Region", exact=True).click()
        page.wait_for_timeout(100)
    overflow = page.evaluate(
        """() => { const w = document.documentElement.clientWidth;
          return {doc: document.documentElement.scrollWidth - w,
                  bad: [...document.querySelectorAll('.ed-root *')].filter(n => {
                    const r = n.getBoundingClientRect(); return r.width && (r.right > w + 1 || r.left < -1);
                  }).map(n => n.className || n.tagName).slice(0, 10)}; }""")
    assert overflow == {"doc": 0, "bad": []}, overflow
    assert errors_since(web, mark) == []


@pytest.mark.timeout(40)
def test_try_it_opens_the_preview_for_six_lands(web):
    page, mark = open_editor(web)
    for i in range(6):
        tap(page, 10 + i * 3, 20)
    assert problems(page) == [], problems(page)
    page.get_by_role("button", name="Try it").click()
    page.wait_for_selector("dialog[open]", timeout=5000)
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    page.wait_for_timeout(150)
    assert errors_since(web, mark) == []


# -- turnbell ------------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_turnbell_notice_appears_when_leaving_start_page(web):
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    page = web.page
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    _, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    seat = view["turn"]["seat"]
    page.evaluate("""async ([id, entry]) => {
      const {tokens} = await import('/js/api.js');
      tokens.save(id, entry);
      const tb = await import('/js/turnbell.js');
      tb.start();
      document.dispatchEvent(new Event('visibilitychange')); // the bell already runs: a look now, not in 20 seconds
    }""", [game["id"], {"seat": seat, "token": game["seat_tokens"][str(seat)]}])
    page.wait_for_function("() => document.title.startsWith('(1) Your turn')", timeout=5000)
    assert page.locator(".tb-notice").count() == 0  # on #/ the cards say it
    page.evaluate("location.hash = '#/new'")
    page.wait_for_timeout(100)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(600)
    assert page.locator(".tb-notice").count() == 1


@pytest.mark.timeout(40)
def test_bell_button_toggles_with_stubbed_notification(web):
    got = web.page.evaluate("""async () => {
      window.Notification = class {
        static permission = 'default';
        static async requestPermission() { return 'granted'; }
        constructor() {}
      };
      const tb = await import('/js/turnbell.js');
      const btn = tb.bellButton();
      document.body.appendChild(btn);
      btn.click();
      await new Promise(r => setTimeout(r, 100));
      const first = {text: btn.textContent, pressed: btn.getAttribute('aria-pressed')};
      btn.click();
      await new Promise(r => setTimeout(r, 50));
      return {first, second: {text: btn.textContent, pressed: btn.getAttribute('aria-pressed')}};
    }""")
    assert got["first"] == {"text": "Tell me when it is my turn: on", "pressed": "true"}
    assert got["second"] == {"text": "Tell me when it is my turn", "pressed": "false"}


# -- sound / voice -------------------------------------------------------------------

def _wav():
    n = int(0.25 * 44100)
    data = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / 44100))) for i in range(n))
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 44100, 88200, 2, 16)
            + b"data" + struct.pack("<I", len(data)) + data)


@pytest.mark.timeout(40)
def test_voice_speaks_nothing_while_muted(web):
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    page = web.page
    hits = []
    def handle(route):
        hits.append(route.request.url)
        route.fulfill(status=200, content_type="audio/wav", body=_wav())
    page.route(f"**/api/games/{game['id']}/speech", handle)
    try:
        page.evaluate("""async ([id, entry]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(id, entry);
        }""", [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"]}])
        page.mouse.click(5, 5)
        got = page.evaluate("""async (gid) => {
          const sound = await import('/js/sound.js');
          sound.audioSettings.muted = true;
          const spoken = await sound.voice.speak(gid, 1, {seat: 0});
          return {spoken, playing: sound.voice.playing};
        }""", game["id"])
        assert got == {"spoken": False, "playing": False} and not hits
    finally:
        page.unroute(f"**/api/games/{game['id']}/speech")


@pytest.mark.timeout(40)
def test_voice_stop_while_fetching(web):
    import time
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    page = web.page
    def handle(route):
        time.sleep(0.6)
        route.fulfill(status=200, content_type="audio/wav", body=_wav())
    page.route(f"**/api/games/{game['id']}/speech", handle)
    try:
        page.evaluate("""async ([id, entry]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(id, entry);
        }""", [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"]}])
        page.mouse.click(5, 5)
        got = page.evaluate("""async (gid) => {
          const sound = await import('/js/sound.js');
          const p = sound.voice.speak(gid, 1, {seat: 0});
          await new Promise(r => setTimeout(r, 100));
          sound.voice.stop();
          const during = sound.voice.playing;
          await p;
          return {during, after: sound.voice.playing};
        }""", game["id"])
        assert got == {"during": False, "after": False}, got
    finally:
        page.unroute(f"**/api/games/{game['id']}/speech")


@pytest.mark.timeout(40)
def test_voice_without_a_service_is_quiet(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      return {available: await sound.voice.available(),
              spoken: await sound.voice.speak('nosuchgame', 1, {seat: 0, name: 'A'}),
              playing: sound.voice.playing};
    }""")
    assert got == {"available": False, "spoken": False, "playing": False}


# -- speech page ---------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_speech_two_models_save_the_second(web):
    from tests.web.test_speech_page import SpeechStandIn, open_screen
    fake = SpeechStandIn()
    fake.mode = "two_models"
    try:
        page = open_screen(web, "#/speech")
        page.get_by_label("Address of the speech program").fill(fake.url)
        page.get_by_role("button", name="Look").click()
        page.locator(".sp-status").filter(has_text="Found:").wait_for(timeout=8000)
        select = page.get_by_label("Model")
        assert select.evaluate("el => el.tagName") == "SELECT"
        select.select_option(index=1)
        page.get_by_role("button", name="Save").click()
        page.locator(".sp-status").filter(has_text="Speech is turned on.").wait_for(timeout=8000)
        status, data, _ = web.request("GET", "/api/speech", token=web.admin_token)
        assert data["model"] == "tts-b", data
    finally:
        fake.stop()


# -- guide ---------------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_guide_back_and_skip_call_on_close_once(web):
    got = web.page.evaluate("""async () => {
      const m = await import('/js/guide.js');
      window.__closed = 0;
      const handle = m.startGuide(document.getElementById('app'), {onClose: () => window.__closed++});
      const first = document.querySelector('.gu-step-count').textContent;
      document.querySelector('.gu-primary').click();
      const second = document.querySelector('.gu-step-count').textContent;
      [...document.querySelectorAll('.gu-btn')].find(b => b.textContent === 'Back').click();
      const backAgain = document.querySelector('.gu-step-count').textContent;
      document.querySelector('.gu-skip').click();
      return {first, second, backAgain, closed: window.__closed,
              overlays: document.querySelectorAll('.gu-overlay').length};
    }""")
    assert got == {"first": "Step 1 of 6", "second": "Step 2 of 6", "backAgain": "Step 1 of 6",
                   "closed": 1, "overlays": 0}


# -- habits --------------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_parse_setup_names(web):
    got = web.page.evaluate("""async () => {
      const m = await import('/js/habits.js');
      const bs = String.fromCharCode(92);
      return ['bot:greedy||', 'model' + bs + '|x|low|schemer', 'm|xhigh|', 'person|person|'].map(s => m.parseSetup(s));
    }""")
    assert got == ["Bot greedy", "model|x · low · schemer", "m · xhigh", "person"]


# -- highlights ----------------------------------------------------------------------

def _ev(no, rnd, who, typ, **data):
    return {"no": no, "round": rnd, "turn_no": 1, "seat": who, "type": typ, "visible_to": None, "data": data}


@pytest.mark.timeout(40)
def test_highlights_region_not_broken_by_taking_an_empty_land(web):
    world = {"territories": [{"id": 0, "name": "Oak", "region": 0}, {"id": 1, "name": "Elm", "region": 0},
                             {"id": 2, "name": "Fir", "region": 1}, {"id": 3, "name": "Ash", "region": 1}],
             "regions": [{"id": 0, "name": "West", "bonus": 2}, {"id": 1, "name": "East", "bonus": 1}]}
    events = [_ev(1, 1, 0, "game_started", owner=[0, 1, 1, 1]),
              _ev(2, 1, 0, "conquered", **{"from": 0, "to": 1, "armies": 2, "previous_owner": 1}),
              _ev(3, 2, 0, "black_death", **{"seat": 0, "loss": 1, "territories": [[1, 1]], "emptied": [1]}),
              _ev(4, 2, 1, "conquered", **{"from": 0, "to": 1, "armies": 2, "previous_owner": None}),
              _ev(5, 3, 1, "game_over", winner=1, ranking=[1, 0], reason="x")]
    got = web.page.evaluate("""async ([events, names, world]) => {
      const m = await import('/js/highlights.js');
      return m.highlights(events, names, world);
    }""", [events, ["Ana", "Ben"], world])
    assert not any("West" in e["text"] for e in got), got


@pytest.mark.timeout(40)
def test_highlights_unlikely_win_in_real_bot_games(web):
    import hashlib, random
    from pactbreaker import worldgen
    from pactbreaker.bots import BOTS
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.odds import capture_chance
    from pactbreaker.settings import make
    from pactbreaker.simulate import play

    rng = random.Random(20261224)
    bot_names = list(BOTS)
    found = None
    for i in range(60):
        players = rng.randint(2, 4)
        settings = make("quick", players=players)
        world = worldgen.generate(settings, worldgen.encode(settings, 1000 + i))
        names = [f"Bot {j}" for j in range(players)]
        game = Game.new(settings, world, SecretDice(hashlib.sha256(f"hl6:{i}".encode()).digest()), names)
        play(game, {j: BOTS[bot_names[(i + j) % len(bot_names)]](seed=i * 10 + j) for j in range(players)}, 200_000)
        pending = None
        for ev in game.events:
            if ev["type"] == "attack_started":
                pending = ev["data"]
            elif ev["type"] == "attack_ended" and pending and ev["data"].get("captured"):
                # free armies are at most armies-1 (reserves only lower it), so a
                # chance from armies-1 is an upper bound on the real chance
                if pending.get("armies", 0) > 1 and pending.get("defenders", 0) > 0:
                    if capture_chance(pending["armies"] - 1, pending["defenders"]) <= 0.4:
                        found = ([dict(e) for e in game.events], names,
                                 {"territories": [{"id": t.id, "name": t.name, "region": t.region}
                                                   for t in world.territories],
                                  "regions": [{"id": r.id, "name": r.name, "bonus": r.bonus}
                                              for r in world.regions]})
                        break
        if found:
            break
    assert found is not None, "no unlikely win in 60 bot games"
    events, names, world = found
    got = web.page.evaluate("""async ([events, names, world]) => {
      const m = await import('/js/highlights.js');
      return m.highlights(events, names, world);
    }""", [events, names, world])
    assert any(e["title"] == "The unlikely win" for e in got), got


@pytest.mark.timeout(40)
def test_interview_cards_thinking_then_words(web):
    page = web.page
    calls = {"n": 0}
    def handle(route):
        calls["n"] += 1
        payload = ({"state": "running", "items": []} if calls["n"] == 1
                   else {"state": "done", "items": [{"seat": 0, "text": "It was luck.", "reason": None},
                                                    {"seat": 1, "text": "", "reason": "the model did not answer"}]})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
    page.route("**/api/games/g1/interviews", handle)
    try:
        got = page.evaluate("""async () => {
          const m = await import('/js/interview.js');
          const panel = document.createElement('div');
          document.getElementById('app').appendChild(panel);
          m.mountInterviews(panel, 'g1', [{seat: 0, name: 'Ada', kind: 'llm'}, {seat: 1, name: 'Ben', kind: 'llm'}, {seat: 2, name: 'Cy', kind: 'bot'}]);
          await new Promise(r => setTimeout(r, 300));
          const first = panel.textContent;
          document.dispatchEvent(new Event('visibilitychange')); // onVisible asks again at once
          await new Promise(r => setTimeout(r, 400));
          return {first, after: panel.textContent, cards: panel.querySelectorAll('.i-card').length};
        }""")
        assert "Ada is thinking about the game…" in got["first"], got
        assert "It was luck." in got["after"], got
        assert "No interview: the model did not answer" in got["after"], got
        assert got["cards"] == 2, got  # the bot seat gets no card
    finally:
        page.unroute("**/api/games/g1/interviews")


@pytest.mark.timeout(40)
def test_habits_section_renders_numbers_and_counts(web):
    page = web.page
    def handle(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"entries": [{
            "setup": "bot:greedy||", "games": 2, "style": ["bold"],
            "numbers": {
                "keeps_its_word": {"value": 0.8, "yes": 8, "of": 10},
                "boldness": {"value": 0.6, "yes": 6, "of": 10},
                "hunts_the_leader": {"value": 0.5, "yes": 5, "of": 10},
                "says_yes": {"value": None, "yes": 0, "of": 0},
                "talks": {"value": 15.0, "letters": 150, "of": 10},
            }}]}))
    page.route("**/api/habits", handle)
    try:
        got = page.evaluate("""async () => {
          const m = await import('/js/habits.js');
          const root = m.habitsSection();
          document.getElementById('app').appendChild(root);
          await new Promise(r => setTimeout(r, 300));
          return {text: root.textContent, bars: root.querySelectorAll('.h-bar').length,
                  nums: [...root.querySelectorAll('.h-num')].map(n => n.textContent),
                  counts: [...root.querySelectorAll('.h-counts')].map(n => n.textContent)};
        }""")
        assert got["bars"] == 5, got
        assert got["nums"] == ["80%", "60%", "50%", "too few to tell", "15 letters per turn"], got
        assert got["counts"][0] == "8 of 10 pacts", got
        assert got["counts"][-1] == "150 letters in 10 turns", got
    finally:
        page.unroute("**/api/habits")


@pytest.mark.parametrize("dice", [(3, 2), (3, 3), (1, 2), (2, 1)])
def test_the_page_counts_the_same_chance_as_the_rules(web, dice):
    from pactbreaker.odds import capture_chance

    fights = [(a, d) for a in (1, 2, 3, 5, 9, 14) for d in (1, 2, 3, 4, 8, 13)]
    got = web.page.evaluate("""async ([fights, dice]) => {
      const m = await import('/js/highlights.js');
      return fights.map(([a, d]) => m.takeChance(a, d, ...dice));
    }""", [fights, dice])
    for (a, d), chance in zip(fights, got):
        assert abs(chance - capture_chance(a, d, attack_dice=dice[0], defend_dice=dice[1])) < 1e-9, (a, d, dice)


def test_after_a_turn_is_over_no_notice_comes_on_the_next_page(web):
    """What the bell knew may be some seconds old when the person goes to another page."""
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    page = web.page
    page.goto(web.base_url + "#/")
    _, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    seat = view["turn"]["seat"]
    token = game["seat_tokens"][str(seat)]
    page.evaluate("""async ([id, entry]) => {
      const {tokens} = await import('/js/api.js');
      tokens.save(id, entry);
      document.dispatchEvent(new Event('visibilitychange'));
    }""", [game["id"], {"seat": seat, "token": token}])
    page.wait_for_function("() => document.title.startsWith('(1)')", timeout=5000)
    _, view, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
    land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == seat)
    status, answer, _ = web.request("POST", f"/api/games/{game['id']}/act", {"number": view["number"], "action": {
        "type": "place", "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]}}, token=token)
    assert status == 200, answer
    page.evaluate("location.hash = '#/new'")
    page.wait_for_function("() => !document.title.startsWith('(1)')", timeout=5000)
    assert page.locator(".tb-notice").count() == 0
