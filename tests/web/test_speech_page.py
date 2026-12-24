"""The spoken messages page (#/speech): save, off, plain errors, and the real
speech path through a fake speech program.

POST /api/speech only stores settings, so a saved dead or text-answering
address still reads "Speech is on." on the page; the failure shows only when a
game message is spoken (POST /api/games/ID/speech -> 502). The page says so
instead of inventing a test call. No test waits longer than ~15 s.
"""

from __future__ import annotations

import http.server
import json
import math
import re
import struct
import threading

from tests.web.test_after import seed_tokens


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def open_speech(web, viewport=(1280, 800), admin=True, theme=None):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([adminToken, useAdmin, themeId]) => {
          if (useAdmin) localStorage.setItem('pactbreaker.admin', JSON.stringify(adminToken));
          if (themeId) localStorage.setItem('pactbreaker-theme', themeId);
        }""",
        [web.admin_token, admin, theme],
    )
    page.reload()  # main.js applies the stored theme when it first loads
    page.wait_for_load_state("domcontentloaded")
    page.goto(web.base_url + "#/speech")
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("heading", name="Spoken messages").wait_for(timeout=5000)
    page.locator(".sp-status").filter(has_text=re.compile("Speech is (on|off)")).wait_for(timeout=5000)
    return page


def wav_sine(seconds=0.25, rate=44100, freq=440):
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
                      for i in range(n))
    return (b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
            + b"data" + struct.pack("<I", len(frames)) + frames)


class FakeSpeech:
    """A speech program answering with sound, or with text when mode='text'."""

    def __init__(self, mode="wav"):
        self.mode = mode
        self.body = wav_sine()
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                try:
                    outer.requests.append(json.loads(raw))
                except ValueError:
                    outer.requests.append({})
                if outer.mode == "text":
                    body = b'{"error": "not a sound"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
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


def fill_and_save(page, url, model="test-model", voices="alpha", key=None):
    page.get_by_label("Address").fill(url)
    page.get_by_label("Model name").fill(model)
    page.get_by_label("Voices").fill(voices)
    if key is not None:
        page.get_by_label("Key (optional)").fill(key)
    page.get_by_role("button", name="Save and listen").click()


def two_people_message(web):
    """Two people place, then the first seat sends a private message."""
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    gid, tokens = game["id"], game["seat_tokens"]
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=tokens["0"])
    actor, other = view["turn"]["seat"], 1 - view["turn"]["seat"]

    def place(seat):
        _, v, _ = web.request("GET", f"/api/games/{gid}", token=tokens[str(seat)])
        mine = next(t["id"] for t in v["territories"] if t["owner"] == seat)
        status, data, _ = web.request(
            "POST", f"/api/games/{gid}/act",
            {"action": {"type": "place", "placements": [{"territory": mine, "armies": v["turn"]["armies_due"]}]},
             "number": v["number"]}, token=tokens[str(seat)])
        assert status == 200, data

    place(actor)
    place(other)
    _, v, _ = web.request("GET", f"/api/games/{gid}", token=tokens[str(actor)])
    status, data, _ = web.request(
        "POST", f"/api/games/{gid}/act",
        {"action": {"type": "message", "to": other, "text": "hello there"}, "number": v["number"]},
        token=tokens[str(actor)])
    assert status == 200, data
    return game, actor, other


def message_no(web, game, seat):
    _, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    return [e for e in view["events"] if e["type"] == "message"][-1]["no"]


def game_speech(web, game, seat):
    status, _data, headers = web.request(
        "POST", f"/api/games/{game['id']}/speech",
        {"no": message_no(web, game, seat)}, token=game["seat_tokens"][str(seat)])
    return status, headers


# --- the page -------------------------------------------------------------------


def test_guest_sees_who_can_change_it_and_cannot_save(web):
    page = open_speech(web, admin=False)
    assert "The AIs' messages are read aloud, every player with a voice of their own." in page.locator(".sp-lead").inner_text()
    assert "Only the person with the admin link can change this" in page.locator(".sp-admin-note").inner_text()
    assert page.locator(".sp-status").inner_text() == "Speech is off."
    assert page.get_by_role("button", name="Save and listen").is_disabled()
    assert page.get_by_label("Address").is_disabled()
    assert page.locator("#sp-off").is_disabled()
    assert_clean(web)


def test_save_with_fake_speech_then_a_game_message_is_spoken(web):
    fake = FakeSpeech()
    try:
        page = open_speech(web)
        fill_and_save(page, fake.url, voices="alpha, beta\ngamma, alpha", key="secret-key")
        page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
        assert "no listening test" in page.locator(".sp-note").inner_text()
        assert page.get_by_label("Key (optional)").input_value() == "", "the key is never shown again"
        assert web.request("GET", "/api/speech")[1] == {"on": True}
        game, actor, other = two_people_message(web)
        status, headers = game_speech(web, game, other)
        assert status == 200, headers
        assert headers.get("Content-Type", "").startswith("audio/")
        assert fake.requests, "the saved speech program was asked"
        assert fake.requests[-1]["model"] == "test-model"
        assert fake.requests[-1]["voice"] == ["alpha", "beta", "gamma"][actor % 3]
    finally:
        fake.close()
    assert_clean(web)


def test_save_by_keyboard_only(web):
    fake = FakeSpeech()
    try:
        page = open_speech(web)
        page.keyboard.press("Tab")
        assert page.get_by_label("Address").evaluate("el => el === document.activeElement")
        page.keyboard.type(fake.url)
        page.keyboard.press("Tab")
        page.keyboard.type("keyboard-model")
        page.keyboard.press("Tab")
        page.keyboard.type("one\ntwo")
        page.keyboard.press("Tab")  # key (left empty)
        page.keyboard.press("Tab")  # Save and listen
        assert page.get_by_role("button", name="Save and listen").evaluate("el => el === document.activeElement")
        page.keyboard.press("Enter")
        page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
        assert web.request("GET", "/api/speech")[1] == {"on": True}
    finally:
        fake.close()
    assert_clean(web)


def test_bad_inputs_are_plain_words_and_save_nothing(web):
    page = open_speech(web)
    fill_and_save(page, "example.com")
    page.locator(".sp-note").filter(has_text="starting with http://").wait_for(timeout=5000)
    fill_and_save(page, "http://127.0.0.1:9/?x=1", model="m", voices="v")
    page.locator(".sp-note").filter(has_text="plain address").wait_for(timeout=5000)
    fill_and_save(page, "http://127.0.0.1:9", model="", voices="v")
    page.locator(".sp-note").filter(has_text="Please give the model name.").wait_for(timeout=5000)
    fill_and_save(page, "http://127.0.0.1:9", model="m", voices=" , \n ")
    page.locator(".sp-note").filter(has_text="at least one voice").wait_for(timeout=5000)
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    assert_clean(web)


def test_odd_inputs_and_reload(web):
    page = open_speech(web)
    fill_and_save(page, "HTTP://127.0.0.1:9", voices="v")  # server is case-sensitive
    page.locator(".sp-note").filter(has_text="starting with http://").wait_for(timeout=5000)
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    fill_and_save(page, "http://127.0.0.1:9/", voices="x" * 201)
    page.locator(".sp-note").filter(has_text="200 letters").wait_for(timeout=5000)
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    fill_and_save(page, "http://127.0.0.1:9/", model="m", voices="  one , two  ", key="k ey")
    page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
    page.reload()
    page.get_by_role("heading", name="Spoken messages").wait_for(timeout=5000)
    page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
    assert page.get_by_label("Address").input_value() == ""
    assert page.get_by_label("Key (optional)").input_value() == ""
    assert_clean(web)


def test_off_switch_turns_speech_off_by_keyboard(web):
    page = open_speech(web)
    fill_and_save(page, "http://127.0.0.1:9")
    page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
    assert page.locator("#sp-off").is_checked() is False
    page.locator("#sp-off").focus()
    page.keyboard.press("Space")
    page.locator(".sp-status").filter(has_text="Speech is off.").wait_for(timeout=5000)
    assert page.locator("#sp-off").is_checked()
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    # switching back on does nothing by itself: the form has to be filled in
    page.locator("#sp-off").focus()
    page.keyboard.press("Space")
    page.wait_for_timeout(300)
    assert page.locator("#sp-off").is_checked()
    assert "Fill in the address" in page.locator(".sp-note").inner_text()
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    assert_clean(web)


def test_text_answering_speech_program_fails_only_in_a_game(web):
    fake = FakeSpeech(mode="text")
    try:
        page = open_speech(web)
        fill_and_save(page, fake.url)
        page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
        game, _actor, other = two_people_message(web)
        status, _headers = game_speech(web, game, other)
        assert status == 502, "it answers, but not with sound"
    finally:
        fake.close()
    assert_clean(web)


def test_dead_speech_program_saves_but_fails_only_in_a_game(web):
    page = open_speech(web)
    fill_and_save(page, "http://127.0.0.1:9")
    page.locator(".sp-status").filter(has_text="Speech is on.").wait_for(timeout=5000)
    game, _actor, other = two_people_message(web)
    status, _headers = game_speech(web, game, other)
    assert status == 502, "nothing answers there"
    assert_clean(web)


def test_models_page_links_to_speech(web):
    page = web.new_page(path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.goto(web.base_url + "#/models")
    page.get_by_role("link", name="Spoken messages").wait_for(timeout=5000)
    page.get_by_role("link", name="Spoken messages").click()
    page.wait_for_url(re.compile(r"#/speech"), timeout=5000)
    page.get_by_role("heading", name="Spoken messages").wait_for(timeout=5000)
    assert_clean(web)


def test_screenshots_three_sizes_two_themes(web):
    made = []
    for theme in ("grid", "light"):
        for viewport in ((1280, 800), (820, 1180), (390, 844)):
            page = open_speech(web, viewport=viewport, theme=theme)
            page.wait_for_timeout(150)
            made.append(web.screenshot_page(page, f"speech-{theme}-{viewport[0]}x{viewport[1]}"))
            page.close()
    assert len(made) == 6
    assert_clean(web)


def test_speech_page_with_tokens_does_not_leak_them(web):
    # seed_tokens is only a helper for game pages; the speech page must not
    # show a token, a key or JSON, and must stay clean on a real game.
    game = web.new_game(seats=["greedy", "defender"])
    page = open_speech(web)
    assert game["host_token"] not in page.content()
    assert "{" not in page.locator(".sp-lead").inner_text()
    seed_tokens(page, web, game)  # tokens in storage only; the page never prints them
    page.goto(web.base_url + "#/speech")
    page.get_by_role("heading", name="Spoken messages").wait_for(timeout=5000)
    assert game["host_token"] not in page.content()
    assert_clean(web)
