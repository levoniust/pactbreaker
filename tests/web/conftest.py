"""Fixture `web`: a real GameServer with the real web/ folder, plus stand-ins.

The server additions in docs/FRONTEND.md ("Server additions") are written by
another part at the same time. Until the real server serves the static files
and those calls, this stand-in handler serves them here, faithfully to that
section. If the real server already does a part, the stand-in steps aside.
"""

from __future__ import annotations

import inspect
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from pactbreaker import views
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Settings
from pactbreaker.odds import capture_chance, expected_losses
from pactbreaker.server import GameServer, Handler, _ID_RE, _new_token
from pactbreaker.settings import check as check_settings
from pactbreaker.worldgen import generate as generate_world

WEB_DIR = Path(__file__).resolve().parents[2] / "src" / "pactbreaker" / "web"
_ROOM_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ"  # letters only, no I, L or O
_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json",
}
_VIEWPORTS = ((1280, 800), (820, 1180), (390, 844))


class WebHandler(Handler):
    """Static files and the new server calls, until the real server has them."""

    STANDIN_STATIC = True
    STANDIN_API = True

    def _route(self, method):
        # "/" has an empty segment, which the base _route refuses before dispatch:
        # serve the index here, exactly as the real static serving must.
        if method == "GET" and self.STANDIN_STATIC and self.path.partition("?")[0] == "/":
            if not self._host_ok():
                self._fail(403, "bad_host", "this server only answers IP addresses, localhost and allowed names")
                return
            self._serve_static([])
            return
        super()._route(method)

    # -- static files ---------------------------------------------------------------

    def _serve_static(self, segments):
        rel = "index.html" if not segments else "/".join(segments)
        if not (rel == "index.html" or rel.startswith("css/") or rel.startswith("js/")):
            self._fail(404, "not_found", "no such call")
            return
        candidate = (WEB_DIR / rel).resolve()
        try:
            candidate.relative_to(WEB_DIR.resolve())
        except ValueError:
            self._fail(404, "not_found", "no such call")
            return
        if not candidate.is_file():
            self._fail(404, "not_found", "no such call")
            return
        self._bytes(
            200,
            candidate.read_bytes(),
            _STATIC_TYPES.get(candidate.suffix, "application/octet-stream"),
            {
                "Cache-Control": "no-cache",
                "Content-Security-Policy": "default-src 'self'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # -- room stand-in ---------------------------------------------------------------

    def _rooms(self):
        store = getattr(self.server, "_standin_rooms", None)
        if store is None:
            store = self.server._standin_rooms = {}
        return store

    def _room_failures(self):
        failures = getattr(self.server, "_standin_room_failures", None)
        if failures is None:
            failures = self.server._standin_room_failures = []
        return failures

    def _wrong_room(self):
        failures = self._room_failures()
        now = time.time()
        failures[:] = [when for when in failures if now - when < 60]
        if len(failures) >= 20:
            self._fail(429, "too_many", "Too many wrong codes. Try again in a minute.")
            return
        failures.append(now)
        self._fail(404, "no_room", "No such room code.")

    def _room_code(self):
        rooms = self._rooms()
        while True:
            code = "".join(secrets.choice(_ROOM_ALPHABET) for _ in range(8))
            if code not in rooms:
                return code

    def _free_seats(self, record):
        taken = self._rooms().get(record.id, {}).get("taken", set())
        return [
            {"seat": i, "name": seat.get("name")}
            for i, seat in enumerate(record.seats)
            if seat.get("kind") == "person" and i not in taken
        ]

    # -- new calls ---------------------------------------------------------------------

    def _standin_game_view(self, game_id):
        record = self.server.find(game_id)
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        caller = self._caller_of(record)
        if caller.role not in ("seat", "host"):
            self._fail(403, "no_access", "a seat or host token is needed")
            return

        def build(game):
            seat = caller.seat if caller.role == "seat" else None
            if caller.role == "seat":
                shown = views.spectator if record.minds_open() else (lambda g: views.view(g, caller.seat))
                seat_view = shown(game)
                view = {**seat_view, "number": len(seat_view["events"])}
            else:
                view = views.spectator(game) if record.minds_open() else views.view(game, len(game.state.players))
            show_models = record.minds_open() or not record.has_person()
            if caller.role == "seat" and 0 <= caller.seat < len(record.seats) \
                    and record.seats[caller.seat].get("kind") == "llm":
                seats = []
            else:
                seats = [
                    {
                        "seat": i,
                        "name": spec.get("name"),
                        "kind": spec.get("kind"),
                        "model": (spec.get("model_id") or spec.get("bot")) if show_models else None,
                        "personality": spec.get("personality"),
                        "effort": spec.get("effort"),
                    }
                    for i, spec in enumerate(record.seats)
                ]
            out = {
                **view,
                "you": {
                    "seat": seat,
                    "role": caller.role,
                    "allowed": game.allowed(seat) if seat is not None else [],
                    "waiting": [entry for entry in game.awaiting()
                                if seat is not None and entry.get("seat") == seat],
                    "minds_open": record.minds_open(),
                    "facts": views.facts(game, seat) if seat is not None else None,
                },
                "seats": seats,
                "status": record.status(),
            }
            if caller.role == "host":
                out["room"] = next((code for code, data in self._rooms().items()
                                    if data.get("game") == record.id), None)
            return out

        self._json(200, record.runner.read(build))

    def _standin_thoughts(self, game_id, query):
        record = self.server.find(game_id)
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        caller = self._caller_of(record)
        if caller.role not in ("seat", "host"):
            self._fail(403, "no_access", "a seat or host token is needed")
            return
        if not record.minds_open():
            self._fail(403, "no_access", "thoughts need open minds")
            return
        after = None
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        if "after" in params:
            try:
                after = int(params["after"][0])
            except ValueError:
                self._fail(400, "bad_query", "after must be a whole number")
                return
            if after < 0:
                self._fail(400, "bad_query", "after must be a whole number")
                return
        thoughts = list(record.runner.thoughts)
        if after is not None:
            thoughts = thoughts[after:]
        self._json(200, {"thoughts": thoughts})

    def _standin_odds(self):
        body = self._read_json()
        if body is None:
            return
        attackers = self._int(body, "attackers", minimum=0)
        defenders = self._int(body, "defenders", minimum=0)
        max_loss = body.get("max_loss")
        if max_loss is not None:
            max_loss = self._int(body, "max_loss", minimum=0)
        self._json(200, {
            "chance": capture_chance(attackers, defenders, max_loss),
            "lose_attackers": expected_losses(attackers, defenders, max_loss)[0],
            "lose_defenders": expected_losses(attackers, defenders, max_loss)[1],
        })

    def _standin_world(self):
        if not self._admin():
            return
        body = self._read_json()
        if body is None:
            return
        self._need(isinstance(body.get("settings"), dict), "settings must be an object")
        world = generate_world(Settings.from_dict(body["settings"]),
                               self._opt_str(body, "world_code", maximum=2000))
        self._json(200, {"world": world.to_dict(), "code": world.code})

    def _standin_create_game(self):
        if not self._admin():
            return
        body = self._read_json()
        if body is None:
            return
        self._need(isinstance(body.get("settings"), dict), "settings must be an object")
        settings = Settings.from_dict(body["settings"])
        problems = check_settings(settings)
        self._need(not problems, "the settings have problems: " + "; ".join(str(p) for p in problems))
        self._need(isinstance(body.get("seats"), list), "seats must be a list")
        self._need(len(body["seats"]) == settings.players, "the number of seats must equal settings.players")
        known_models = {m["id"] for m in self.server.book.list()}
        seats = [self._seat_spec(raw, known_models, i) for i, raw in enumerate(body["seats"])]
        cloud_requests = body.get("cloud_requests")
        if cloud_requests is not None:
            self._need(isinstance(cloud_requests, int) and not isinstance(cloud_requests, bool)
                       and cloud_requests >= 1, "cloud_requests must be an integer >= 1")
        budget = self._budget_for(seats, cloud_requests)
        runner_seats = self._resolve_models(seats, budget)
        world = generate_world(settings, self._opt_str(body, "world_code", maximum=2000))
        dice = SecretDice.fresh()
        names = [str(seat["name"]) for seat in seats]
        game = Game.new(settings, world, dice, names)
        meta = {"settings": settings.to_dict(), "seats": seats, "names": names, "world_code": world.code,
                "open_minds": self._opt_bool(body, "open_minds"), "counted": not self._opt_bool(body, "open_minds"),
                "created": time.time(), "cloud_requests": cloud_requests, "recorded": False}
        game_id = self.server.store.create(game, dice, meta)
        record = self._register(game_id, game, seats, meta["open_minds"], counted=meta["counted"],
                                cloud_requests=cloud_requests, runner_seats=runner_seats, budget=budget)
        code = self._room_code()
        self._rooms()[code] = {"game": game_id, "title": "Pactbreaker game", "taken": set()}
        self._json(201, {**self._tokens(record), "room": code})

    def _standin_room(self, code):
        rooms = self._rooms()
        if code not in rooms:
            self._wrong_room()
            return
        record = self.server.find(rooms[code]["game"])
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        self._json(200, {"game": record.id, "title": rooms[code].get("title", ""), "free": self._free_seats(record)})

    def _standin_join(self, code):
        rooms = self._rooms()
        if code not in rooms:
            self._wrong_room()
            return
        body = self._read_json()
        if body is None:
            return
        seat = self._int(body, "seat", minimum=0)
        self._need(isinstance(body.get("name"), str) and body["name"], "name must be a non-empty string")
        record = self.server.find(rooms[code]["game"])
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        if not 0 <= seat < len(record.seats):
            self._fail(400, "bad_seat", "no such seat")
            return
        if record.seats[seat].get("kind") != "person":
            self._fail(400, "bad_seat", "that seat is not for a person")
            return
        if seat in rooms[code].get("taken", set()):
            self._fail(409, "seat_taken", "that seat is already taken")
            return
        if seat not in record.seat_tokens:
            record.seat_tokens[seat] = _new_token()
        rooms[code].setdefault("taken", set()).add(seat)
        self._json(200, {"game": record.id, "seat": seat, "token": record.seat_tokens[seat]})

    def _standin_free(self, game_id):
        record = self.server.find(game_id)
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        if self._caller_of(record).role != "host":
            self._fail(403, "no_access", "only the host may do this")
            return
        body = self._read_json()
        if body is None:
            return
        seat = self._int(body, "seat", minimum=0)
        record.seat_tokens.pop(seat, None)
        record.hub.close_seat(seat)
        for data in self._rooms().values():
            if data.get("game") == game_id:
                data.get("taken", set()).discard(seat)
        self._json(200, {"ok": True, "seat": seat})

    def _dispatch(self, method, segments, query):
        if not segments or segments[0] != "api":
            if self.STANDIN_STATIC:
                self._serve_static(segments)
                return
            super()._dispatch(method, segments, query)
            return
        rest = segments[1:]
        if not rest or not self.STANDIN_API:
            super()._dispatch(method, segments, query)
            return
        target, tail = rest[0], rest[1:]
        if method == "GET":
            if target == "games" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                self._standin_game_view(tail[0])
                return
            if target == "games" and len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "thoughts":
                self._standin_thoughts(tail[0], query)
                return
            if target == "rooms" and len(tail) == 1:
                self._standin_room(tail[0])
                return
        elif method == "POST":
            if target == "odds" and not tail:
                self._standin_odds()
                return
            if target == "world" and not tail:
                self._standin_world()
                return
            if target == "games" and not tail:
                self._standin_create_game()
                return
            if target == "games" and len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "free":
                self._standin_free(tail[0])
                return
            if target == "rooms" and len(tail) == 2 and tail[1] == "join":
                self._standin_join(tail[0])
                return
        super()._dispatch(method, segments, query)


class Web:
    """Page helpers over one server and one browser."""

    def __init__(self, base_url, httpd, playwright, browser, tmp_path):
        self.base_url = base_url
        self.httpd = httpd
        self.admin_token = httpd.admin_token
        self.screenshot_dir = Path(tmp_path) / "screenshots"
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.console_errors = []
        self.page_errors = []
        self.pages = []
        self._contexts = []
        self._playwright = playwright
        self._browser = browser
        self.last_game = None

    def _track(self, page):
        def on_console(message):
            if message.type == "error":
                self.console_errors.append(message.text)

        def on_page_error(error):
            self.page_errors.append(str(error))

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        self.pages.append(page)
        return page

    def new_page(self, viewport=(1280, 800), path="#/"):
        context = self._browser.new_context(
            viewport={"width": int(viewport[0]), "height": int(viewport[1])})
        self._contexts.append(context)
        page = self._track(context.new_page())
        if path is not None:
            page.goto(self.base_url + path)
            page.wait_for_load_state("domcontentloaded")
        return page

    def goto(self, path, viewport=None):
        if viewport is None:
            self.page.goto(self.base_url + path)
            self.page.wait_for_load_state("domcontentloaded")
            return self.page
        return self.new_page(viewport, path)

    def screenshot_page(self, page, name):
        path = self.screenshot_dir / f"{name}.png"
        page.screenshot(path=str(path))
        return path

    def screenshots(self, name, path="#/", viewports=_VIEWPORTS):
        made = []
        for viewport in viewports:
            page = self.new_page(viewport, path)
            page.wait_for_timeout(150)
            made.append(self.screenshot_page(page, f"{name}-{viewport[0]}x{viewport[1]}"))
        return made

    def request(self, method, path, body=None, token=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        def decode(raw, headers):
            if raw and "application/json" in headers.get("Content-Type", ""):
                return json.loads(raw)
            return raw.decode("utf-8", "replace") if raw else {}

        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, decode(response.read(), dict(response.headers)), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, decode(error.read(), dict(error.headers)), dict(error.headers)

    def new_game(self, seats=None, settings=None):
        from pactbreaker.settings import make as make_settings

        if seats is None:
            seats = ["bot", "bot"]
        if isinstance(seats, int):
            cycle = ["greedy", "defender", "random", "opportunist", "pacifist", "traitor"]
            seats = [cycle[i % len(cycle)] for i in range(seats)]
        normalized = []
        for i, seat in enumerate(seats):
            if isinstance(seat, dict):
                item = dict(seat)
                item.setdefault("name", f"Person {i + 1}" if item.get("kind") == "person" else f"Bot {i + 1}")
            elif isinstance(seat, str) and seat == "person":
                item = {"kind": "person", "name": f"Person {i + 1}"}
            elif isinstance(seat, str) and seat in BOTS:
                item = {"kind": "bot", "bot": seat, "name": f"Bot {i + 1}"}
            elif isinstance(seat, str) and seat == "bot":
                item = {"kind": "bot", "bot": "greedy", "name": f"Bot {i + 1}"}
            else:
                raise ValueError(f"seat {i} must be a spec dict, 'person', 'bot' or a bot name")
            normalized.append(item)
        if settings is None:
            settings_dict = make_settings("quick").to_dict()
        elif isinstance(settings, str):
            settings_dict = make_settings(settings).to_dict()
        else:
            settings_dict = dict(settings)
        settings_dict["players"] = len(normalized)
        status, data, _headers = self.request(
            "POST", "/api/games", {"settings": settings_dict, "seats": normalized}, token=self.admin_token)
        assert status == 201, f"new_game failed: {status} {data}"
        result = {**data, "seats": normalized, "settings": settings_dict}
        self.last_game = result
        return result

    def close(self):
        for page in self.pages:
            try:
                page.close()
            except Exception:
                pass
        for context in self._contexts:
            try:
                context.close()
            except Exception:
                pass
        try:
            self._browser.close()
        except Exception:
            pass
        try:
            self._playwright.stop()
        except Exception:
            pass


@pytest.fixture
def web(tmp_path, monkeypatch):
    try:
        source = inspect.getsource(Handler._dispatch)
    except Exception:
        source = ""
    if "odds" in source and "rooms" in source and "index.html" in source:
        handler = Handler
    else:
        if "odds" in source and "rooms" in source:
            WebHandler.STANDIN_API = False
        if "index.html" in source:
            WebHandler.STANDIN_STATIC = False
        handler = WebHandler
        monkeypatch.setattr("pactbreaker.server.Handler", handler)
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    fixture = Web(f"http://127.0.0.1:{httpd.server_address[1]}", httpd, playwright, browser, tmp_path)
    fixture.page = fixture.new_page()
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
