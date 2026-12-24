"""Foundation tests: static files, the router, ui.js, api.js and live().

Run with the project Python: python -m pytest tests/web/
"""

from __future__ import annotations

import json
import threading
import urllib.parse
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pactbreaker.bots import BOTS
from tests.web.conftest import WEB_DIR

def assert_clean_console(web):
    # A missing screen module is probed once and answers 404; that one
    # resource error is the expected "not built yet" path, nothing else is.
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


ROUTES = ["#/", "#/new", "#/models", "#/saves", "#/join", "#/join/TESTCODE",
          "#/game/abc123", "#/replay/abc123", "#/scores", "#/rules", "#/nope"]


# -- static files --------------------------------------------------------------------------

def test_index_and_static_files(web):
    status, body, headers = web.request("GET", "/")
    assert status == 200
    assert 'id="app"' in body and 'id="toasts"' in body
    assert 'src="js/main.js"' in body and 'href="css/base.css"' in body
    assert headers.get("Cache-Control") == "no-cache"
    assert headers.get("Content-Security-Policy") == "default-src 'self'"

    status, body, headers = web.request("GET", "/css/base.css")
    assert status == 200
    for name in ("--bg", "--panel", "--text", "--dim", "--line", "--accent", "--warn",
                 "--good", "--seat0", "--seat5", "--glow"):
        assert name in body
    for cls in (".panel", ".row", ".btn", ".primary", ".danger", ".quiet", ".field",
                ".tabs", ".chip", "dialog", "#toasts", "prefers-reduced-motion"):
        assert cls in body

    for path in ("/js/main.js", "/js/ui.js", "/js/api.js"):
        status, body, _headers = web.request("GET", path)
        assert status == 200, path
    status, _body, _headers = web.request("GET", "/js/not-there.js")
    assert status == 404
    status, _body, _headers = web.request("GET", "/api/unknown")
    assert status == 404


def test_static_traversal_is_refused(web):
    for path in ("/%2e%2e/pyproject.toml", "/css/%2e%2e/index.html", "/../pyproject.toml"):
        status, _body, _headers = web.request("GET", path)
        assert status == 404, path


def test_web_files_have_no_innerhtml_or_downloads():
    for path in WEB_DIR.rglob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert "innerHTML" not in text, path
        assert "document.write" not in text, path
    for path in WEB_DIR.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert "cdn." not in text.lower() and "unpkg" not in text.lower()


# -- router --------------------------------------------------------------------------------

def test_an_unknown_address_and_a_broken_screen_say_so(web):
    page = web.goto("#/nowhere/at/all")
    page.get_by_role("heading", name="There is no such page").wait_for(timeout=5000)
    page.get_by_role("link", name="Go to the start menu").wait_for(timeout=5000)
    assert_clean_console(web)
    page = web.new_page(path=None)
    page.route("**/js/after.js", lambda r: r.fulfill(body="export function show() { throw new Error('boom'); }",
                                                    content_type="text/javascript"))
    page.goto(web.base_url + "#/scores")
    page.get_by_role("heading", name="Something went wrong here").wait_for(timeout=5000)
    assert any("boom" in text for text in web.console_errors)


def test_a_select_and_a_slider_keep_their_value(web):
    assert web.page.evaluate("""async () => { const {el} = await import('/js/ui.js');
        return [el('select', {value: 'b'}, el('option', {value: 'a'}, 'A'), el('option', {value: 'b'}, 'B')).value,
                el('input', {value: 250, type: 'range', min: 200, max: 300}).value]; }""") == ["b", "250"]


def test_live_stops_when_access_is_gone(web):
    states = web.page.evaluate("""async () => { const {live} = await import('/js/api.js'); const seen = []; let asked = 0;
        live('x', {onState: (s) => seen.push(s), fetchImpl: async () => { asked += 1; return new Response('{}', {status: 403}); }});
        await new Promise((r) => setTimeout(r, 1500)); return [seen, asked]; }""")
    assert states == [["refused"], 1]


def test_admin_hash_is_taken_once_and_removed(web):
    web.page.evaluate("localStorage.clear()")
    web.goto("#admin=TESTTOKEN123")
    assert web.page.evaluate("JSON.parse(localStorage.getItem('pactbreaker.admin'))") == "TESTTOKEN123"
    assert web.page.evaluate("location.hash") == "#/"


def test_screenshots_at_three_sizes(web):
    made = web.screenshots("foundation-home", "#/")
    assert len(made) == 3
    for path in made:
        assert isinstance(path, Path) and path.exists() and path.stat().st_size > 0
    assert_clean_console(web)


# -- ui.js ---------------------------------------------------------------------------------

async_ui = """
async () => {
  const ui = await import('/js/ui.js');
  const out = {};
  const button = ui.el('button', {class: 'primary', 'aria-label': 'Close', onclick: () => {}}, '<b>hi</b>');
  out.tag = button.tagName;
  out.className = button.className;
  out.aria = button.getAttribute('aria-label');
  out.text = button.textContent;
  out.children = button.childNodes.length;
  const shape = ui.svg('circle', {cx: '1', r: '2'});
  out.svgNS = shape.namespaceURI;
  out.svgAttr = shape.getAttribute('cx');
  const holder = ui.el('div', {}, 'x', [ui.el('span', {}, 'y')]);
  out.holderText = holder.textContent;
  ui.clear(holder);
  out.cleared = holder.childNodes.length;
  ui.store.set('k', {n: 3});
  out.stored = ui.store.get('k', null);
  out.fallback = ui.store.get('missing', 'd');
  ui.store.remove('k');
  out.removed = ui.store.get('k', 'gone');
  out.durations = [0, 1, 40, 90, 3600, 5400, 86400, 90000, -1, 'x', null].map(ui.duration);
  const input = document.createElement('input');
  const wrapped = ui.field({label: 'Name', help: 'Shown to others', input});
  out.fieldFor = wrapped.querySelector('label').getAttribute('for') === input.id;
  out.fieldDescribed = input.getAttribute('aria-describedby');
  out.fieldHelp = wrapped.querySelector('.help').textContent;
  return out;
}
"""


def test_ui_helpers(web):
    out = web.page.evaluate(async_ui)
    assert out["tag"] == "BUTTON"
    assert out["className"] == "primary"
    assert out["aria"] == "Close"
    assert out["text"] == "<b>hi</b>"
    assert out["children"] == 1
    assert out["svgNS"] == "http://www.w3.org/2000/svg"
    assert out["svgAttr"] == "1"
    assert out["holderText"] == "xy"
    assert out["cleared"] == 0
    assert out["stored"] == {"n": 3}
    assert out["fallback"] == "d"
    assert out["removed"] == "gone"
    assert out["durations"] == ["0 seconds", "1 second", "40 seconds", "about 2 minutes",
                               "about 1 hour", "about 2 hours", "about 1 day", "about 1 day", "", "", ""]
    assert out["fieldFor"] is True
    assert out["fieldHelp"] == "Shown to others"
    assert out["fieldDescribed"] and out["fieldDescribed"] in str(out)


def test_ui_dialog_resolves_and_escape(web):
    web.page.evaluate("async () => { window.__dlg = (await import('/js/ui.js')).dialog({title: 'Pick', body: 'Choose one', buttons: [{label: 'No', value: false}, {label: 'Yes', value: true, primary: true}]}); }")
    web.page.get_by_role("button", name="Yes").click()
    assert web.page.evaluate("window.__dlg") is True
    web.page.evaluate("async () => { window.__dlg2 = (await import('/js/ui.js')).dialog({title: 'Again', body: 'x', buttons: [{label: 'Ok', value: 1, primary: true}]}); }")
    web.page.keyboard.press("Escape")
    assert web.page.evaluate("window.__dlg2") is None


def test_ui_toast_is_readable(web):
    out = web.page.evaluate("""async () => {
      const ui = await import('/js/ui.js');
      const node = ui.toast('Saved.', 'good');
      const live = document.getElementById('toasts').getAttribute('aria-live');
      const text = node.textContent;
      node.remove();
      return {live, text, role: node.getAttribute('role')};
    }""")
    assert out == {"live": "polite", "text": "Saved.", "role": "status"}


# -- api.js --------------------------------------------------------------------------------

def test_api_settings_scoreboard_and_odds(web):
    out = web.page.evaluate("""async () => {
      const {api} = await import('/js/api.js');
      const settings = await api.settings();
      const board = await api.scoreboard();
      const good = await api.odds(5, 3);
      const empty = await api.odds(0, 5);
      const open = await api.odds(5, 0);
      return {presets: Object.keys(settings.presets), specs: settings.specs.length,
              boardRows: Array.isArray(board.rows), good: good.chance,
              empty: empty.chance, open: open.chance};
    }""")
    assert "quick" in out["presets"] and "standard" in out["presets"]
    assert out["specs"] > 10
    assert out["boardRows"] is True
    assert 0 < out["good"] < 1 and out["empty"] == 0.0 and out["open"] == 1.0


def test_api_error_shape(web):
    out = web.page.evaluate("""async () => {
      const {call, ApiError} = await import('/js/api.js');
      try { await call('GET', '/api/nope'); return {thrown: false}; }
      catch (e) { return {thrown: e instanceof ApiError, code: e.code, status: e.status, message: typeof e.message}; }
    }""")
    assert out == {"thrown": True, "code": "not_found", "status": 404, "message": "string"}


def test_api_admin_tokens_and_create_game(web):
    game = web.new_game(["person", "bot"])
    out = web.page.evaluate("""async (game) => {
      const {admin, tokens, api} = await import('/js/api.js');
      admin.take('ADMINTOKEN');
      const before = admin.has();
      tokens.save(game.id, {seat: 0, token: game.seat_tokens['0'], host: game.host_token});
      const found = tokens.forGame(game.id);
      const all = tokens.all();
      const view = await api.view(game.id);
      tokens.remove(game.id);
      const gone = tokens.forGame(game.id);
      admin.forget();
      return {before, found, allHas: Boolean(all[game.id]), gone,
              you: view.you, seats: view.seats.length, status: Boolean(view.status)};
    }""", game)
    assert out["before"] is True
    assert out["found"] == {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"], "watch": None}
    assert out["allHas"] is True
    assert out["gone"] is None
    assert out["you"]["seat"] == 0 and out["you"]["role"] == "seat"
    assert out["you"]["minds_open"] is False
    assert out["seats"] == 2
    assert out["status"] is True


def test_api_check_settings_and_world(web):
    out = web.page.evaluate("""async (token) => {
      const {admin, api} = await import('/js/api.js');
      admin.take(token);
      const checked = await api.checkSettings({preset: 'quick', changes: {}}, [{}, {}]);
      const world = await api.world({players: 2, territories: 12, regions: 3});
      admin.forget();
      return {problems: checked.problems, hasWorld: Boolean(world.world.territories), code: typeof world.code};
    }""", web.admin_token)
    assert out["problems"] == []
    assert out["hasWorld"] is True and out["code"] == "string"


def test_new_game_helper_and_view(web):
    game = web.new_game(2)
    assert len(game["seats"]) == 2 and game["seats"][0]["kind"] == "bot"
    assert game["settings"]["players"] == 2
    assert len(game["room"]) == 8 and all(c not in "ILO" for c in game["room"])
    status, body, _headers = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200
    assert body["you"]["role"] == "host" and body["seats"] and "status" in body and "room" in body
    assert body["events"]


def test_room_join_and_free(web):
    game = web.new_game(["person", "bot"], open_seats=[0])
    status, room, _headers = web.request("GET", f"/api/rooms/{game['room']}")
    assert status == 200 and room["free"] == [{"seat": 0, "name": "Person 1"}]
    status, joined, _headers = web.request("POST", f"/api/rooms/{game['room']}/join",
                                           {"seat": 0, "name": "Person 1"})
    assert status == 200 and joined["token"] and game["seat_tokens"] == {}
    status, _body, _headers = web.request("POST", f"/api/rooms/{game['room']}/join",
                                          {"seat": 0, "name": "Again"})
    assert status == 409
    status, _body, _headers = web.request("POST", f"/api/games/{game['id']}/free",
                                          {"seat": 0}, token=game["host_token"])
    assert status == 200
    status, room, _headers = web.request("GET", f"/api/rooms/{game['room']}")
    assert room["free"] == [{"seat": 0, "name": "Person 1"}]


def test_room_wrong_codes_rate_limited(web):
    for _ in range(20):
        status, _body, _headers = web.request("GET", "/api/rooms/ZZZZZZZZ")
        assert status == 404
    status, _body, _headers = web.request("GET", "/api/rooms/ZZZZZZZZ")
    assert status == 429


def test_live_against_real_server_with_bots(web):
    game = web.new_game(2)
    out = web.page.evaluate("""async (game) => {
      const {tokens, live} = await import('/js/api.js');
      tokens.save(game.id, {host: game.host_token});
      const seen = {events: 0, status: null, states: []};
      const done = new Promise((resolve) => {
        const handle = live(game.id, {
          onEvent: (e) => { seen.events += 1; if (seen.events === 1) resolve(handle); },
          onStatus: (s) => { seen.status = s; },
          onState: (s) => seen.states.push(s),
        });
        window.__live = handle;
      });
      const handle = await done;
      handle.close();
      const after = seen.events;
      await new Promise((r) => setTimeout(r, 300));
      return {first: seen, after, states: seen.states, same: window.__live === handle};
    }""", game)
    assert out["first"]["events"] >= 1
    assert out["after"] == out["first"]["events"]
    assert "connected" in out["states"]
    assert out["same"] is True


# -- live() against a misbehaving server -----------------------------------------------------

class _Misbehaving(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = 0
    after_seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            body = b"<!doctype html><title>misbehaving</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/js/"):
            path = WEB_DIR / self.path.lstrip("/")
            if path.is_file():
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if "/live" in self.path:
            self._stream()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, payload: bytes):
        self.wfile.write(b"data: " + payload + b"\n\n")
        self.wfile.flush()

    def _stream(self):
        type(self).connections += 1
        number = type(self).connections
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        type(self).after_seen.append(query.get("after", [None])[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if number == 1:
            first = json.dumps(
                {"kind": "event", "data": {"no": 1, "type": "game_started", "data": {}}},
                ensure_ascii=False).encode("utf-8")
            self._send(first)
            text = {"kind": "text", "data": {"seat": 0, "turn_no": 1, "text": "café ☃ ok"}}
            raw = json.dumps(text, ensure_ascii=False).encode("utf-8")
            # split inside the two-byte é and inside the three-byte snowman
            chunks = (raw[:10], raw[10:raw.index("é".encode("utf-8")) + 1],
                      raw[raw.index("é".encode("utf-8")) + 1:])
            for i, chunk in enumerate(chunks):
                self.wfile.write((b"data: " if i == 0 else b"") + chunk)
                self.wfile.flush()
                time.sleep(0.03)
            self.wfile.write(b"\n\n")
            self.wfile.flush()
            self._send(json.dumps({"kind": "event", "data": {"no": 2, "type": "turn_started", "data": {}}}).encode())
            self._send(first)  # a duplicate of event 1
            return
        self._send(json.dumps({"kind": "event", "data": {"no": 2, "type": "turn_started", "data": {}}}).encode())
        self._send(json.dumps({"kind": "event", "data": {"no": 3, "type": "placed", "data": {}}}).encode())
        time.sleep(0.3)


def test_live_joins_split_pieces_reconnects_and_dedupes(web):
    _Misbehaving.connections = 0
    _Misbehaving.after_seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Misbehaving)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    page = web.new_page(path=None)
    try:
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/")
        out = page.evaluate("""async () => {
          const {tokens, live} = await import('/js/api.js');
          tokens.save('mis', {host: 'dummy'});
          const seen = {events: [], texts: [], states: []};
          const done = new Promise((resolve, reject) => {
            const handle = live('mis', {
              onEvent: (e) => { seen.events.push(e.no); if (e.no === 3) resolve(handle); },
              onText: (t) => seen.texts.push(t.text),
              onState: (s) => seen.states.push(s),
              onStatus: () => {},
            });
            window.__mis = handle;
            setTimeout(() => reject(new Error('no event 3')), 12000);
          });
          const handle = await done;
          handle.close();
          return seen;
        }""")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert out["events"] == [1, 2, 3]
    assert out["texts"] == ["café ☃ ok"]
    assert out["states"].count("connected") >= 2 and "reconnecting" in out["states"]
    assert _Misbehaving.after_seen[1] == "2"


def test_ui_and_api_odd_inputs(web):
    out = web.page.evaluate("""async () => {
      const ui = await import('/js/ui.js');
      const {tokens} = await import('/js/api.js');
      const sparse = ui.el('div', {}, null, false, undefined, 'a', [null, 'b']);
      localStorage.setItem('pactbreaker.tokens', '{broken');
      const afterCorrupt = tokens.forGame('x');
      localStorage.setItem('pactbreaker.tokens', '{broken');
      ui.store.set('raw', 'plain');
      tokens.save('host-only', {host: 'H'});
      const hostOnly = tokens.forGame('host-only');
      tokens.save('bad', {seat: 1});
      const bad = tokens.forGame('bad');
      tokens.remove('never-there');
      const noHelp = ui.field({label: 'Only'});
      return {sparse: sparse.textContent, afterCorrupt, hostOnly, bad,
              noHelp: noHelp.textContent, raw: ui.store.get('raw', null)};
    }""")
    assert out["sparse"] == "ab"
    assert out["afterCorrupt"] is None
    assert out["hostOnly"] == {"seat": None, "token": None, "host": "H", "watch": None}
    assert out["bad"] is None
    assert out["noHelp"] == "Only"
    assert out["raw"] == "plain"


class _SlowLive(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/js/"):
            path = WEB_DIR / self.path.lstrip("/")
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        time.sleep(1.2)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b'data: {"kind": "status", "data": {}}\n\n')
        except OSError:
            pass


def test_live_close_stops_at_once(web):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SlowLive)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    page = web.new_page(path=None)
    try:
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/")
        out = page.evaluate("""async () => {
          const {tokens, live} = await import('/js/api.js');
          tokens.save('slow', {host: 'dummy'});
          const seen = [];
          const handle = live('slow', {onStatus: () => seen.push('status'), onState: (s) => seen.push(s)});
          handle.close();
          handle.close();
          await new Promise((r) => setTimeout(r, 1500));
          return seen;
        }""")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert out == []


def test_odd_inputs_do_not_crash_the_page(web):
    page = web.goto("#/game/")
    page.get_by_role("heading", name="No game given").wait_for(timeout=5000)
    status, _body, _headers = web.request("POST", "/api/odds", {"attackers": "many", "defenders": 2})
    assert status == 400
    assert_clean_console(web)


def test_every_style_comes_with_the_page(web):
    """No screen may show for a moment without its layout: index.html names every style sheet."""
    page = web.new_page()
    linked = page.evaluate("[...document.querySelectorAll('link[rel=stylesheet]')].map(l => l.getAttribute('href').split('/').pop())")
    assert sorted(linked) == sorted(path.name for path in (WEB_DIR / "css").glob("*.css"))


def test_every_page_has_the_way_back_first(web):
    """Four of six had none."""
    page = web.new_page()
    page.goto(web.base_url + "#admin=" + web.httpd.admin_token)
    page.wait_for_timeout(400)
    for address in ("new", "saves", "models", "scores", "tournaments", "rules", "editor", "join"):
        page.goto(web.base_url + "#/" + address)
        back = page.get_by_role("link", name="Back", exact=True)
        back.first.wait_for(timeout=5000)
        assert back.count() == 1 and back.get_attribute("href") == "#/", address
