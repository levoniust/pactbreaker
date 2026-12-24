"""Sound connected to the front end: game.js, after.js, chat.js and their css.

A stand-in for sound.js's play() (window.__sounds) counts the sounds the page would
make. Whole bot games on the real server check the order and the absence of doubles;
scripted two-person games check what plays and when; speech is tested against a fake
TTS service. Screenshots at 1280x800 and 390x844 check the header stays one line.
No test waits longer than ~15 s.

Run with the project Python: python -m pytest tests/web/test_sound_connected.py
"""

from __future__ import annotations

import http.server
import threading
import time

import pytest

from pactbreaker import bots as bots_module
from pactbreaker.settings import make as make_settings
from tests.web.test_after import seed_tokens, wait_for_over

KINDS = {"place", "dice", "hit", "conquer", "pact", "betrayal", "offer", "yourturn",
         "plague", "knockout", "victory", "click"}
IMPORTANT = {"conquer", "betrayal", "pact", "plague", "knockout", "victory"}
STUB = "window.__log = []; window.__sounds = (kind) => window.__log.push(kind);"


def assert_clean_console(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def quick2():
    settings = make_settings("quick").to_dict()
    settings["players"] = 2
    settings["round_limit"] = 2
    return settings


def open_sound_page(web, game, seat=0, viewport=(1280, 800)):
    """The game page for `seat`, with the counting stand-in installed before any script."""
    page = web.new_page(viewport, path=None)
    page.add_init_script(STUB)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    entry = {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}
    page.evaluate(
        """async ([id, entry]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', 'instant');
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], entry],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def open_replay(web, game, seat=None, viewport=(1280, 800)):
    """The replay page. With a seat it watches as that seat (so private messages are visible);
    without, as the host."""
    page = web.new_page(viewport, path=None)
    page.add_init_script(STUB)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    seat_tokens = game.get("seat_tokens") or {}
    token = seat_tokens.get(str(seat)) if seat is not None else None
    page.evaluate(
        """([admin, id, seat, token, host]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                [id]: {seat: seat, token: token, host: token ? null : host}}));
        }""",
        [web.admin_token, game["id"], seat if seat is not None else 0, token, game["host_token"]],
    )
    page.goto(web.base_url + f"#/replay/{game['id']}")
    page.locator(".a-header").wait_for(timeout=10000)
    return page


def two_people(web):
    """Two people. Returns (game, actor, other, place, message): the first seat places,
    the other places, the first sends private messages to the other."""
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    gid = game["id"]
    tokens = game["seat_tokens"]
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=tokens["0"])
    actor = view["turn"]["seat"]  # the first turn belongs to a seat chosen at random
    other = 1 - actor

    def place(seat):
        _, v, _ = web.request("GET", f"/api/games/{gid}", token=tokens[str(seat)])
        due = v["turn"]["armies_due"]
        mine = next(t["id"] for t in v["territories"] if t["owner"] == seat)
        status, data, _ = web.request(
            "POST", f"/api/games/{gid}/act",
            {"action": {"type": "place", "placements": [{"territory": mine, "armies": due}]},
             "number": v["number"]},
            token=tokens[str(seat)])
        assert status == 200, data

    def message():
        _, v, _ = web.request("GET", f"/api/games/{gid}", token=tokens[str(actor)])
        status, data, _ = web.request(
            "POST", f"/api/games/{gid}/act",
            {"action": {"type": "message", "to": other, "text": "hello there"}, "number": v["number"]},
            token=tokens[str(actor)])
        assert status == 200, data

    return game, actor, other, place, message


def wav_sine(seconds=0.25, rate=44100, freq=440):
    import math
    import struct

    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
                      for i in range(n))
    return (b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(frames)) + frames)


class _FakeSpeech:
    def __init__(self, seconds=0.25):
        self.body = wav_sine(seconds)
        self.count = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                outer.count += 1
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def turn_on_speech(web, fake):
    status, data, _ = web.request("POST", "/api/speech",
                                  {"url": fake.url, "model": "tts-1", "voices": ["v0"]},
                                  token=web.admin_token)
    assert status == 200, data


# -- the play screen -------------------------------------------------------------------------


def test_events_sound_in_order_and_loading_is_silent(web):
    game, actor, other, place, message = two_people(web)
    page = open_sound_page(web, game, seat=other)
    assert page.evaluate("() => window.__log") == [], "events loaded with the page play nothing"
    place(actor)
    page.wait_for_function("() => window.__log.length >= 1", timeout=5000)
    place(other)  # the page's own seat: the clicks sound, the confirming event stays quiet
    page.wait_for_function("() => window.__log.includes('yourturn')", timeout=5000)
    message()
    page.wait_for_function("() => window.__log.length >= 3", timeout=5000)
    page.wait_for_timeout(400)
    assert page.evaluate("() => window.__log") == ["place", "yourturn", "click"]
    assert_clean_console(web)


@pytest.fixture
def slow_bots(monkeypatch):
    """Two bots finish a game before a page is open: give them time to be watched."""
    act = bots_module._BaseBot.act

    def slowly(self, view, seat):
        time.sleep(0.06)
        return act(self, view, seat)

    monkeypatch.setattr(bots_module._BaseBot, "act", slowly)


def bot_page(web, game, viewport=(1280, 800)):
    """A page watching two bots (seat 0's token and the host token); sounds flow while they play."""
    page = web.new_page(viewport, path=None)
    page.add_init_script(STUB)
    seed_tokens(page, web, game)
    page.evaluate(
        """async () => {
          const uiMod = await import('/js/ui.js');
          uiMod.store.set('pactbreaker.game.pace', 'instant');
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""")
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def host_only_page(web, game, viewport=(1280, 800)):
    """The game page as the host: no seat, so every placement event sounds."""
    page = web.new_page(viewport, path=None)
    page.add_init_script(STUB)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, host]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, {host});
          uiMod.store.set('pactbreaker.game.pace', 'instant');
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], game["host_token"]],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def act(web, game, seat, action):
    _, v, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    status, data, _ = web.request("POST", f"/api/games/{game['id']}/act",
                                  {"action": action, "number": v["number"]},
                                  token=game["seat_tokens"][str(seat)])
    assert status == 200, data


def turn_seat(web, game):
    _, v, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    return v["turn"]["seat"]


def reinforce_place(web, game, seat):
    """The current seat puts its reinforcement armies on one of its lands."""
    _, v, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    due = v["turn"]["armies_due"]
    land = next(t["id"] for t in v["territories"] if t["owner"] == seat)
    act(web, game, seat, {"type": "place", "placements": [{"territory": land, "armies": due}]})


def test_reload_is_silent_then_live_events_sound(web):
    game, actor, other, place, message = two_people(web)
    page = host_only_page(web, game)
    place(actor)
    place(other)
    page.wait_for_function("() => window.__log.length >= 2", timeout=5000)
    page.reload()
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(1200)
    assert page.evaluate("() => window.__log") == [], "a reload or a lost connection catches up silently"
    reinforce_place(web, game, turn_seat(web, game))  # a live placement must sound again
    page.wait_for_function("() => window.__log.length >= 1", timeout=5000)
    assert page.evaluate("() => window.__log") == ["place"]
    assert_clean_console(web)


def test_m_key_mutes_and_unmutes(web):
    game, actor, other, place, message = two_people(web)
    page = host_only_page(web, game)
    place(actor)
    place(other)
    page.wait_for_function("() => window.__log.length >= 2", timeout=5000)
    button = page.locator(".g-sound")
    assert button.get_attribute("aria-label") == "Sound"
    box = button.bounding_box()
    assert box and abs(box["width"] - 44) < 1 and abs(box["height"] - 44) < 1, "the button is 44 px"
    page.keyboard.press("m")
    page.wait_for_timeout(200)
    assert page.locator(".g-sound--muted").count() == 1
    assert page.get_by_text("Sound off").count() >= 1
    reinforce_place(web, game, turn_seat(web, game))
    page.wait_for_timeout(600)
    assert page.evaluate("() => window.__log") == ["place", "place"], "muted plays nothing"
    page.keyboard.press("m")
    page.wait_for_timeout(200)
    assert page.locator(".g-sound--muted").count() == 0
    assert page.get_by_text("Sound on").count() >= 1
    seat = turn_seat(web, game)
    act(web, game, seat, {"type": "end_attacks"})
    act(web, game, seat, {"type": "end_turn"})
    reinforce_place(web, game, turn_seat(web, game))  # the next seat places: that sounds
    page.wait_for_function("() => window.__log.length >= 3", timeout=5000)
    assert page.evaluate("() => window.__log") == ["place", "place", "place"]
    assert_clean_console(web)


def test_m_while_typing_does_not_mute(web):
    game, actor, other, place, message = two_people(web)
    page = open_sound_page(web, game, seat=other)
    page.locator(".g-sound").click()
    panel = page.locator(".g-soundpanel")
    assert panel.count() == 1
    panel.locator("input").first.focus()
    page.keyboard.press("m")
    page.wait_for_timeout(200)
    assert page.locator(".g-sound--muted").count() == 0
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    page.keyboard.press("Escape")
    assert panel.count() == 0
    assert_clean_console(web)


def test_sound_button_opens_a_panel_that_closes(web):
    game, actor, other, place, message = two_people(web)
    page = open_sound_page(web, game, seat=other)
    page.locator(".g-sound").click()
    panel = page.locator(".g-soundpanel")
    assert panel.count() == 1
    assert panel.locator("input[type=range]").count() >= 2
    assert panel.get_by_role("button", name="Try it").count() == 1
    page.keyboard.press("Escape")
    assert panel.count() == 0, "Escape closes the panel"
    page.locator(".g-sound").click()
    assert panel.count() == 1
    page.locator(".g-map").click(position={"x": 12, "y": 12})
    assert panel.count() == 0, "a click outside closes the panel"
    assert_clean_console(web)


@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_header_fits_one_line(web, viewport):
    game, actor, other, place, message = two_people(web)
    page = open_sound_page(web, game, seat=other, viewport=viewport)
    header = page.locator(".g-header")
    header.wait_for(timeout=5000)
    box = header.bounding_box()
    assert box["height"] <= 48
    content = page.evaluate(
        "() => { const h = document.querySelector('.g-header'); return h.scrollHeight; }")
    assert content <= 49, "the header must not wrap to a second line"
    btn = page.locator(".g-sound").bounding_box()
    assert btn and btn["y"] >= box["y"] - 1
    assert btn and btn["y"] + btn["height"] <= box["y"] + box["height"] + 1
    web.screenshot_page(page, f"sound-connected-header-{viewport[0]}")
    assert_clean_console(web)


def test_whole_bot_game_sounds_in_order(web, slow_bots):
    game = web.new_game(seats=["greedy", "defender"], settings=quick2())
    page = bot_page(web, game)  # the host watches: no seat, so placements and conquests sound
    wait_for_over(web, game, timeout=12.0)
    page.wait_for_timeout(600)
    log = page.evaluate("() => window.__log")
    assert log, "the whole game played with no sound at all"
    assert set(log) <= KINDS, log
    for a, b in zip(log, log[1:]):
        if a == b:
            assert a in {"dice", "place"}, f"doubled {a} in {log}"
    events = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["events"]
    if any(event["type"] == "conquered" for event in events):  # two rounds with bad dice may have none
        assert "conquer" in log, f"a land was taken and that must sound: {log}"
    assert_clean_console(web)


def test_leaving_the_page_stops_every_sound(web, slow_bots):
    game = web.new_game(seats=["greedy", "defender"], settings=quick2())
    page = bot_page(web, game)
    page.wait_for_function("() => window.__log.length >= 2", timeout=12000)
    page.evaluate("() => { location.hash = '#/scores'; }")
    page.wait_for_timeout(400)
    count = page.evaluate("() => window.__log.length")
    page.wait_for_timeout(2500)
    assert page.evaluate("() => window.__log.length") == count, "no sound after the page changed"
    assert_clean_console(web)


def test_play_header_fits_one_line(web):
    game = web.new_game(seats=["greedy", "defender"], settings=quick2())
    for vp in [(1280, 800), (390, 844)]:
        page = bot_page(web, game, viewport=vp)
        page.wait_for_timeout(300)
        info = page.evaluate("""() => {
          const h = document.querySelector('.g-header');
          const s = document.querySelector('.g-sound').getBoundingClientRect();
          const r = h.getBoundingClientRect();
          return {hh: Math.round(r.height), over: h.scrollWidth - h.clientWidth,
                  sw: Math.round(s.width), sh: Math.round(s.height)};
        }""")
        assert info["hh"] <= 48, f"the header wrapped at {vp}: {info}"
        assert info["over"] <= 0, f"the header overflows sideways at {vp}: {info}"
        assert info["sw"] == 44 and info["sh"] == 44, f"the sound button is 44 px at {vp}: {info}"
        page.close()
    assert_clean_console(web)


# -- spoken messages --------------------------------------------------------------------------


def test_no_listen_button_without_speech(web):
    game, actor, other, place, message = two_people(web)
    place(actor)
    place(other)
    message()
    page = open_sound_page(web, game, seat=other)
    page.wait_for_timeout(800)
    assert page.locator(".c-listen").count() == 0, "nothing shows when speech is not set up"
    assert_clean_console(web)


def test_listen_button_speaks_and_clicking_again_stops(web):
    fake = _FakeSpeech(seconds=2.0)
    try:
        turn_on_speech(web, fake)
        game, actor, other, place, message = two_people(web)
        place(actor)
        place(other)
        message()
        page = open_sound_page(web, game, seat=other)
        listen = page.locator(".c-listen").first
        listen.wait_for(timeout=8000)
        page.mouse.click(5, 5)  # the first gesture: the browser allows sound now
        listen.click()
        page.wait_for_function(
            """async () => { const s = await import('/js/sound.js'); return s.voice.playing; }""",
            timeout=6000)
        for _ in range(60):  # "playing" begins with the request, a moment before the server counts it
            if fake.count:
                break
            page.wait_for_timeout(50)
        assert fake.count >= 1
        listen.click()
        page.wait_for_function(
            """async () => { const s = await import('/js/sound.js'); return !s.voice.playing; }""",
            timeout=4000)
        assert fake.count == 1, "the second click stopped the line instead of starting another"
        assert_clean_console(web)
    finally:
        fake.close()


def test_auto_speak_reads_new_messages_only(web):
    fake = _FakeSpeech()
    try:
        turn_on_speech(web, fake)
        game, actor, other, place, message = two_people(web)
        page = open_sound_page(web, game, seat=other)
        page.evaluate(
            """async () => { const s = await import('/js/sound.js'); s.audioSettings.autoSpeak = true; }""")
        page.mouse.click(5, 5)
        place(actor)
        place(other)
        message()
        deadline = time.monotonic() + 6.0
        while fake.count < 1 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert fake.count >= 1, "a new message to this player is read out"
        before = fake.count
        page.reload()
        page.locator(".g-map svg").wait_for(timeout=10000)
        page.wait_for_timeout(1500)
        assert fake.count == before, "messages loaded with the page are never read out"
        assert_clean_console(web)
    finally:
        fake.close()


# -- the replay ------------------------------------------------------------------------------


def test_replay_header_has_the_same_button(web):
    game = web.new_game(seats=["greedy", "defender"], settings=quick2())
    wait_for_over(web, game, timeout=12.0)
    page = open_replay(web, game)
    btn = page.locator(".a-sound")
    assert btn.get_attribute("aria-label") == "Sound"
    box = btn.bounding_box()
    assert box and abs(box["width"] - 44) < 1 and abs(box["height"] - 44) < 1
    btn.click()
    panel = page.locator(".a-soundpanel")
    assert panel.count() == 1
    page.keyboard.press("Escape")
    assert panel.count() == 0
    page.keyboard.press("m")
    page.wait_for_timeout(200)
    assert page.locator(".a-sound--muted").count() == 1
    page.keyboard.press("m")
    page.wait_for_timeout(200)
    assert page.locator(".a-sound--muted").count() == 0
    web.screenshot_page(page, "sound-connected-replay-header")
    assert_clean_console(web)


def test_replay_sounds_with_the_picture_and_stays_quiet_on_jumps(web):
    game = web.new_game(seats=["greedy", "defender"], settings=quick2())
    wait_for_over(web, game, timeout=12.0)
    page = open_replay(web, game)
    page.get_by_role("button", name="Play", exact=True).click()
    page.wait_for_function("() => window.__log.length >= 1", timeout=12000)
    page.get_by_role("button", name="Fast", exact=True).click()
    page.evaluate("() => { window.__log = []; }")
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        log = page.evaluate("() => window.__log")
        if log:
            break
        time.sleep(0.2)
    log = page.evaluate("() => window.__log")
    assert log, "the fast replay never reached an important moment"
    assert set(log) <= IMPORTANT, f"at the fast speed only important sounds: {log}"
    page.get_by_role("button", name="Pause", exact=True).click()
    page.evaluate("() => { window.__log = []; }")
    page.get_by_role("button", name="Next event").click()
    page.wait_for_timeout(400)
    assert page.evaluate("() => window.__log") == [], "a jump makes no sound"
    assert_clean_console(web)


def test_replay_reads_messages_only_at_one_x(web):
    fake = _FakeSpeech()
    try:
        turn_on_speech(web, fake)
        game, actor, other, place, message = two_people(web)
        place(actor)
        place(other)
        message()
        page = open_replay(web, game, seat=other)
        page.get_by_role("button", name="Play", exact=True).click()
        deadline = time.monotonic() + 12.0
        while fake.count < 1 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert fake.count >= 1, "at 1x the spoken messages are read out"
        page.get_by_role("button", name="Pause", exact=True).click()
        assert_clean_console(web)
    finally:
        fake.close()


def test_replay_silent_spoken_at_the_fast_speed(web):
    fake = _FakeSpeech()
    try:
        turn_on_speech(web, fake)
        game, actor, other, place, message = two_people(web)
        place(actor)
        place(other)
        message()
        page = open_replay(web, game, seat=other)
        page.get_by_role("button", name="Fast", exact=True).click()
        page.get_by_role("button", name="Play", exact=True).click()
        page.wait_for_timeout(3500)  # 17 events at 200 ms: past the message
        assert fake.count == 0, "spoken messages only at 1x"
        assert_clean_console(web)
    finally:
        fake.close()