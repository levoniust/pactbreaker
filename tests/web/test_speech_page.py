"""Tests for the speech page (#/speech) against a fake speech program.

Headless Chromium against the real server (the `web` fixture), at 1280x800 and
390x844, in two themes. Each test stays well under 15 s.
"""
from __future__ import annotations

import json
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


pytestmark = pytest.mark.timeout(15)

KEY = "SPEECH-PAGE-SECRET-99"
VOICES = ["Alloy", "Echo", "Nova", "Onyx", "Fable", "Coral", "Verse", "Harbor"]


def make_wav():
    samples = b"\x00\x00" * 4000
    return (b"RIFF" + struct.pack("<I", 36 + len(samples)) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
            + b"data" + struct.pack("<I", len(samples)) + samples)


class SpeechStandIn:
    """A speech program: models and voices to look up, a wav to try."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, status, obj=None, raw=None, ctype="application/json"):
                blob = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

            def _route(self):
                sent = None
                if self.command == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length:
                        try:
                            sent = json.loads(self.rfile.read(length).decode("utf-8"))
                        except ValueError:
                            sent = None
                with outer.requests_lock:
                    outer.requests.append((self.path, sent, self.headers.get("Authorization")))
                if self.path == "/v1/models":
                    models = ["tts-a", "tts-b"] if outer.mode == "two_models" else ["tts-only"]
                    self._send(200, {"data": [{"id": m} for m in models]})
                elif self.path == "/v1/audio/voices":
                    if outer.mode == "no_voices":
                        self._send(404, {"error": "no such list"})
                    else:
                        self._send(200, {"voices": [{"id": v.lower(), "name": v} for v in VOICES]})
                elif self.path == "/v1/audio/speech":
                    if outer.mode == "slow_try":
                        time.sleep(1.2)
                    self._send(200, raw=make_wav(), ctype="audio/wav")
                else:
                    self._send(404, {"error": "no"})

            def do_GET(self):
                self._route()

            def do_POST(self):
                self._route()

        self.requests_lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    @property
    def host_port(self):
        host, port = self.server.server_address
        return f"{host}:{port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def speech_server():
    server = SpeechStandIn()
    try:
        yield server
    finally:
        server.stop()


def open_screen(web, hash_path, viewport=(1280, 800), admin=True, theme=None):
    if theme:  # saved before the speech page loads, then a fresh load picks it up
        page = web.new_page(viewport, path=None)
        page.goto(web.base_url + "/")
        page.wait_for_load_state("domcontentloaded")
        page.evaluate("t => localStorage.setItem('pactbreaker-theme', t)", theme)
        if admin:
            page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))",
                          web.admin_token)
        page.reload()  # a full load, so main.js applies the saved theme
        page.wait_for_load_state("domcontentloaded")
        page.evaluate("h => { location.hash = h; }", hash_path)
        page.wait_for_load_state("domcontentloaded")
        return page
    page = web.new_page(viewport, path="#/")
    if admin:
        page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))",
                      web.admin_token)
    if hash_path and hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    else:
        page.reload()
    page.wait_for_load_state("domcontentloaded")
    return page


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == [], web.page_errors


def look(page, address):
    page.get_by_label("Address of the speech program").fill(address)
    page.get_by_role("button", name="Look").click()
    page.locator(".sp-status").filter(has_text="Found:").wait_for(timeout=8000)


def test_look_one_model_and_first_six_voices_ticked(web, speech_server):
    page = open_screen(web, "#/speech")
    look(page, speech_server.host_port)  # host and port only: http:// is added
    assert page.get_by_label("Model").input_value() == "tts-only"
    boxes = page.locator('.sp-voices input[type="checkbox"]')
    assert boxes.count() == 8
    assert [boxes.nth(i).is_checked() for i in range(8)] == [True] * 6 + [False] * 2
    assert "Player 1 speaks with Alloy, player 2 with Echo." in page.locator(".sp-player-line").inner_text()
    assert_clean(web)


def test_look_two_models_shows_a_list(web, speech_server):
    speech_server.mode = "two_models"
    page = open_screen(web, "#/speech")
    look(page, speech_server.url)
    select = page.get_by_label("Model")
    assert select.evaluate("el => el.tagName") == "SELECT"
    assert select.locator("option").count() == 2
    assert_clean(web)


def test_look_no_voice_list_shows_one_text_field(web, speech_server):
    speech_server.mode = "no_voices"
    page = open_screen(web, "#/speech")
    look(page, speech_server.url)
    assert page.locator('.sp-voices input[type="checkbox"]').count() == 0
    field = page.get_by_label("Voices", exact=True)
    field.wait_for(timeout=5000)
    field.fill("alloy, echo")
    assert "Player 1 speaks with alloy, player 2 with echo." in page.locator(".sp-player-line").inner_text()
    assert_clean(web)


def test_listen_says_the_voice_is_waking_up(web, speech_server):
    speech_server.mode = "slow_try"
    page = open_screen(web, "#/speech")
    look(page, speech_server.url)
    page.get_by_role("button", name="Listen to Alloy").click()
    page.locator(".sp-status").filter(has_text="The voice is waking up...").wait_for(timeout=5000)
    page.locator(".sp-status").filter(has_text="Playing Alloy.").wait_for(timeout=8000)
    path, sent, _auth = speech_server.requests[-1]
    assert path == "/v1/audio/speech"
    assert sent == {"model": "tts-only", "input": "I will keep my word. For now.",
                    "voice": "Alloy", "response_format": "wav"}
    assert_clean(web)


def test_save_and_reload_filled_in_with_key_hidden(web, speech_server):
    page = open_screen(web, "#/speech")
    look(page, speech_server.url)
    page.locator("summary", has_text="More").click()
    page.get_by_label("Key").fill(KEY)
    page.get_by_role("button", name="Save").click()
    page.locator(".sp-status").filter(has_text="Speech is turned on.").wait_for(timeout=8000)
    status, data, _ = web.request("GET", "/api/speech", token=web.admin_token)
    assert status == 200 and data["has_key"] is True and data["voices"] == VOICES[:6]
    assert KEY not in json.dumps(data)
    assert KEY not in page.locator("body").inner_text()

    page.goto(web.base_url + "#/speech")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_function(
        "url => document.getElementById('speech-url')?.value === url", arg=speech_server.url,
        timeout=8000)
    assert page.get_by_label("Address of the speech program").input_value() == speech_server.url
    assert page.get_by_label("Model").input_value() == "tts-only"
    boxes = page.locator('.sp-voices input[type="checkbox"]')
    assert boxes.count() == 6 and all(boxes.nth(i).is_checked() for i in range(6))
    assert "A key is saved for this address." in page.locator("body").inner_text()
    assert KEY not in page.locator("body").inner_text()
    assert_clean(web)


def test_switch_off(web, speech_server):
    status, _, _ = web.request("POST", "/api/speech",
                               {"url": speech_server.url, "model": "tts-only", "voices": ["Alloy"]},
                               token=web.admin_token)
    assert status == 200
    page = open_screen(web, "#/speech")
    page.wait_for_function(
        "url => document.getElementById('speech-url')?.value === url", arg=speech_server.url,
        timeout=8000)
    assert page.get_by_label("Address of the speech program").input_value() == speech_server.url
    page.get_by_role("button", name="Switch off").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_role("button", name="Switch off").click()
    page.locator(".sp-status").filter(has_text="Speech is turned off.").wait_for(timeout=8000)
    assert web.request("GET", "/api/speech")[1] == {"on": False}
    assert_clean(web)


def test_dead_address_shows_plain_words_and_keeps_the_model_field(web):
    page = open_screen(web, "#/speech")
    page.get_by_label("Address of the speech program").fill("http://127.0.0.1:9")
    page.get_by_role("button", name="Look").click()
    page.locator(".sp-status").filter(has_text="Nothing answers at this address").wait_for(timeout=8000)
    assert page.get_by_label("Model").evaluate("el => el.tagName") == "INPUT"
    assert_clean(web)


def test_guest_needs_the_admin_link(web):
    page = open_screen(web, "#/speech", admin=False)
    page.get_by_role("heading", name="This screen needs the admin link").wait_for(timeout=5000)
    assert_clean(web)


def test_keyboard_reaches_look_from_the_address(web, speech_server):
    page = open_screen(web, "#/speech")
    assert page.evaluate("document.querySelectorAll('[onclick]').length") == 0
    page.get_by_label("Address of the speech program").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent") == "Look"
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("document.activeElement.id") == "speech-url"
    page.keyboard.type(speech_server.host_port)
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent") == "Look"
    page.keyboard.press("Enter")
    page.locator(".sp-status").filter(has_text="Found:").wait_for(timeout=8000)
    assert_clean(web)


def test_settings_that_load_late_do_not_replace_what_was_found(web, speech_server):
    page = web.new_page((1280, 800), path="#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    held = []
    page.route("**/api/speech", lambda route: held.append(route) if route.request.method == "GET" else route.continue_())
    page.evaluate("location.hash = '#/speech'")
    look(page, speech_server.url)
    assert held, "the saved settings were never asked for"
    for route in held:
        route.continue_()
    page.wait_for_timeout(300)
    assert "Found:" in page.locator(".sp-status").inner_text()


def test_screenshots_two_sizes_two_themes(web, speech_server):
    made = []
    for theme in ("grid", "light"):
        for viewport in ((1280, 800), (390, 844)):
            page = open_screen(web, "#/speech", viewport, theme=theme)
            look(page, speech_server.url)
            page.wait_for_timeout(150)
            made.append(web.screenshot_page(page, f"speech-{theme}-{viewport[0]}x{viewport[1]}"))
    assert len(made) == 4
    assert_clean(web)
