"""Tests for pactbreaker.server: the visibility wall over HTTP, tokens, the stream, odd inputs.

The engine, runner, store, settings, worldgen, dice and report are built at the same time; while a
real one is missing, a small fake that follows CONTRACTS.md is installed in sys.modules. Marker
texts (secret pact, private message, diary, thinking, dice key, API key) check that no endpoint,
the event stream, the error answers or the logs ever carry a secret of another seat.
"""

from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import select
import socket
import sys
import threading
import time
import types
import uuid

import pytest
from hypothesis import HealthCheck, given, settings as hsettings
from hypothesis import strategies as st

from pactbreaker.model import (
    GameState, Pact, Phase, Player, RuleError, Region, Settings, Territory, Turn, WorldMap,
)

# --- fakes for the modules that are written at the same time -------------------------------

FAKE_WORLD = WorldMap(
    name="fake ring",
    territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
    regions=(Region(0, "north", 1), Region(1, "south", 1)),
    edges=((0, 1), (1, 2), (2, 3), (3, 0)),
)


def _fake_settings():
    mod = types.ModuleType("pactbreaker.settings")
    mod.SPECS = [{"name": "players", "group": "Players", "label": "Players", "help": "how many",
                  "kind": "int", "default": 4, "minimum": 2, "maximum": 6, "choices": None,
                  "advanced": False}]
    mod.PRESETS = {"standard": {}, "quick": {"players": 2}}

    def make(preset="standard", **changes):
        if preset not in mod.PRESETS:
            raise ValueError(f"unknown preset {preset!r}")
        return Settings.from_dict({**mod.PRESETS[preset], **changes})

    def check(settings):
        return [] if settings.players >= 2 else ["players must be at least 2"]

    mod.make, mod.check, mod.describe = make, check, lambda: list(mod.SPECS)
    return mod


def _fake_worldgen():
    mod = types.ModuleType("pactbreaker.worldgen")

    def generate(settings, code=None):
        d = FAKE_WORLD.to_dict()
        d["code"] = code or "FAKECODE"
        return WorldMap.from_dict(d)

    mod.generate = generate
    mod.fairness = lambda world, players: {"ok": True, "reasons": []}
    mod.encode = lambda settings, seed: "ENCODED"
    mod.decode = lambda code: (_ for _ in ()).throw(ValueError("bad code"))
    return mod


def _fake_dice():
    mod = types.ModuleType("pactbreaker.dice")

    class SecretDice:
        def __init__(self, key, position=0):
            if len(key) != 32:
                raise ValueError("key must be 32 bytes")
            self.key = key
            self.position = position

        @classmethod
        def fresh(cls):
            # a marker inside the key: the tests check it never leaves the server
            return cls(os.urandom(16) + b"MKDICEKEY-secret")

        def fingerprint(self):
            return hashlib.sha256(self.key).hexdigest()

        def below(self, n):
            self.position += 1
            return 0

        def roll(self, count):
            self.position += 1
            return [1] * count

    class ScriptedDice:
        def __init__(self, rolls=(), picks=()):
            self.rolls = list(rolls)
            self.picks = list(picks)

        def fingerprint(self):
            return "0" * 64

        def below(self, n):
            return self.picks.pop(0)

        def roll(self, count):
            return [self.rolls.pop(0) for _ in range(count)]

    mod.SecretDice, mod.ScriptedDice = SecretDice, ScriptedDice
    return mod


def _fake_engine():
    mod = types.ModuleType("pactbreaker.engine")

    class Game:
        def __init__(self, state, dice):
            self.state = state
            self.dice = dice
            self.events = []

        @classmethod
        def new(cls, settings, world, dice, names, order=None, owner=None):
            n = len(names)
            order = list(order) if order is not None else list(range(n))
            owner = list(owner) if owner is not None else [i % n for i in range(len(world.territories))]
            state = GameState(
                settings=settings, world=world,
                players=[Player(seat=i, name=names[i]) for i in range(n)],
                order=order, owner=owner, armies=[2] * len(world.territories),
                turn=Turn(seat=order[0]),
            )
            return cls(state, dice)

        def act(self, seat, action):
            if self.state.phase == Phase.OVER:
                raise RuleError("over", "the game is over")
            if not isinstance(action, dict) or not action.get("type"):
                raise RuleError("bad_action", "the action has no type")
            if action["type"] == "win":  # a way to finish the game in tests
                self.state.winner = seat
                self.state.phase = Phase.OVER
                ranking = [seat] + [s for s in range(len(self.state.players)) if s != seat]
                ev = {"no": len(self.events) + 1, "round": self.state.round,
                      "turn_no": self.state.turn_no, "seat": seat, "type": "game_over",
                      "visible_to": None, "ranking": ranking,
                      "data": {"winner": seat, "reason": "test win"}}
                self.events.append(ev)
                return [ev]
            open_talk = any(seat in (e.get("from"), e.get("to")) for e in self.state.turn.open)
            if seat != self.state.turn.seat and not open_talk:
                raise RuleError("not_your_turn", "only the active player may act")
            ev = {"no": len(self.events) + 1, "round": self.state.round, "turn_no": self.state.turn_no,
                  "seat": self.state.turn.seat, "type": action["type"], "visible_to": None,
                  "data": dict(action)}
            self.events.append(ev)
            return [ev]

        def awaiting(self):
            return [{"seat": self.state.turn.seat, "kind": "turn"}]

        def allowed(self, seat):
            return ["end_turn"]

        def attacks(self, seat):
            return []

        def fallback(self, seat, reason):
            return self.act(seat, {"type": "end_turn"})

        def to_dict(self):
            return {"state": self.state.to_dict(), "events": self.events}

        @classmethod
        def from_dict(cls, d, dice):
            return cls(GameState.from_dict(d["state"]), dice)

    mod.Game = Game
    return mod


def _fake_runner():
    mod = types.ModuleType("pactbreaker.runner")
    starts: list[str] = []  # every game_id whose runner was started, for the continue race test

    class Runner:
        def __init__(self, game, seats, store, game_id, publish=None, sleep=time.sleep):
            self.game = game
            self.seats = list(seats)
            self.store = store
            self.game_id = game_id
            self.publish = publish
            self.thoughts = []
            self._state = "waiting"
            self._lock = threading.Lock()

        def start(self):
            starts.append(self.game_id)
            self._state = "running"
            self._pub("status", self.status())

        def stop(self):
            self._state = "stopped"
            self._pub("status", self.status())

        def pause(self, on):
            with self._lock:
                self._state = "paused" if on else "running"
            self._pub("status", self.status())

        def submit(self, seat, action, number):
            if number != len(self.game.events):
                raise RuleError("stale", f"the game has {len(self.game.events)} events, you said {number}")
            events = self.game.act(seat, action)
            for ev in events:
                self._pub("event", ev)
            return events

        def replace(self, seat, spec):
            self.seats[seat] = dict(spec)
            self._pub("status", self.status())

        def status(self):
            return {"state": self._state, "seat": self.game.state.turn.seat,
                    "since": time.time(), "message": ""}

        def _pub(self, kind, data):
            if self.publish is not None:
                self.publish(kind, data)

    mod.Runner = Runner
    mod.STARTS = starts
    return mod


def _fake_store():
    """CONTRACTS.md store.py, in memory: exactly its functions, nothing more."""
    mod = types.ModuleType("pactbreaker.store")

    class SaveError(Exception):
        pass

    class Store:
        def __init__(self, path):
            self.path = str(path)
            self._games: dict[str, dict] = {}

        def create(self, game, dice, meta):
            game_id = uuid.uuid4().hex
            self._games[game_id] = {"game": game, "dice": dice, "meta": dict(meta), "thoughts": []}
            return game_id

        def append(self, game_id, game, new_events):
            # one transaction of events and snapshot; the fake keeps the one game object, its
            # events live on it and the list reads them from there
            self._entry(game_id)["game"] = game

        def load(self, game_id):
            entry = self._entry(game_id)
            return entry["game"], dict(entry["meta"])

        def fork(self, game_id, event_no):
            entry = self._entry(game_id)
            if isinstance(event_no, bool) or not isinstance(event_no, int) or event_no < 0:
                raise ValueError("event_no must be a whole number >= 0")
            game = entry["game"]
            meta = dict(entry["meta"])
            meta["counted"] = False  # a copy never counts
            meta.pop("recorded", None)
            dice = importlib.import_module("pactbreaker.dice").SecretDice.fresh()  # new dice
            fresh = type(game).from_dict(game.to_dict(), dice)
            fresh.events.append({"no": len(fresh.events) + 1, "round": fresh.state.round,
                                 "turn_no": fresh.state.turn_no, "seat": None, "type": "dice_changed",
                                 "visible_to": None, "data": {"fingerprint": dice.fingerprint()}})
            new_id = uuid.uuid4().hex
            self._games[new_id] = {"game": fresh, "dice": dice, "meta": meta, "thoughts": []}
            return new_id

        def add_thoughts(self, game_id, thoughts):
            self._entry(game_id)["thoughts"].extend(thoughts)

        def thoughts(self, game_id):
            return list(self._entry(game_id)["thoughts"])

        def set_meta(self, game_id, **changes):
            entry = self._entry(game_id)
            entry["meta"].update(changes)
            return dict(entry["meta"])

        def list(self):
            return [{"id": gid, "meta": dict(e["meta"]), "events": list(e["game"].events),
                     "thoughts": list(e["thoughts"])} for gid, e in self._games.items()]

        def delete(self, game_id):
            self._entry(game_id)  # SaveError when unknown
            del self._games[game_id]

        def export(self, game_id):
            entry = self._entry(game_id)
            return json.dumps({"meta": entry["meta"], "game": entry["game"].to_dict()}).encode("utf-8")

        def import_(self, data):
            try:
                obj = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise SaveError("the save is damaged") from None
            if not isinstance(obj, dict) or "game" not in obj or "meta" not in obj:
                raise SaveError("the save is damaged")
            dice = importlib.import_module("pactbreaker.dice").SecretDice.fresh()
            game = importlib.import_module("pactbreaker.engine").Game.from_dict(obj["game"], dice)
            meta = dict(obj["meta"])
            meta["counted"] = False  # an imported game is never counted
            meta.pop("recorded", None)
            new_id = uuid.uuid4().hex
            self._games[new_id] = {"game": game, "dice": dice, "meta": meta, "thoughts": []}
            return new_id

        def _entry(self, game_id):
            if game_id not in self._games:
                raise SaveError("no such game")
            return self._games[game_id]

    mod.Store, mod.SaveError = Store, SaveError
    return mod


def _fake_report():
    mod = types.ModuleType("pactbreaker.report")
    mod.html = lambda game, thoughts, models: (
        "<!doctype html><html><body>REPORT"
        + json.dumps({"thoughts": thoughts, "models": models})
        + "</body></html>"
    )
    return mod


_BUILDERS = {"settings": _fake_settings, "worldgen": _fake_worldgen, "engine": _fake_engine,
             "runner": _fake_runner, "store": _fake_store, "report": _fake_report, "dice": _fake_dice}


def _install_fakes() -> None:
    """Install a fake only where the real module is missing (CONTRACTS.md rule for tests)."""
    import pactbreaker  # noqa: F401  (the package itself is real)

    for name, builder in _BUILDERS.items():
        full = f"pactbreaker.{name}"
        if importlib.util.find_spec(full) is None:
            sys.modules[full] = builder()


_install_fakes()
import pactbreaker.server as srv  # noqa: E402  (after the fakes are in place)


# --- test helpers ---------------------------------------------------------------------------

SEATS4 = [{"kind": "person", "name": "Ann"},
          {"kind": "person", "name": "Bob"},
          {"kind": "person", "name": "Cat"},
          {"kind": "bot", "name": "Bot1", "bot": "greedy"}]
API_KEY_MARKER = "MKAPIKEY-supersecret"
DICE_KEY_MARKER = "MKDICEKEY"


class Env:
    """One server on a free port, plus small request helpers."""

    def __init__(self, httpd, tmp_path, allow_hosts=()):
        self.httpd = httpd
        self.port = httpd.server_address[1]
        self.tmp_path = tmp_path
        self.allow_hosts = allow_hosts

    @property
    def admin(self) -> str:
        """The admin token of this server's data folder."""
        path = os.path.join(str(self.tmp_path / "data"), "admin-token")
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()

    def request(self, method, path, body=None, token=None, host=None, raw=None, extra_headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if host is not None:
            headers["Host"] = host
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        try:
            payload = resp.read()
        except (ConnectionError, OSError):
            payload = b""  # the server closed the connection with the body still unread
        status, resp_headers = resp.status, dict(resp.getheaders())
        conn.close()
        return status, resp_headers, payload

    def json(self, *args, **kw):
        status, headers, payload = self.request(*args, **kw)
        try:
            return status, headers, json.loads(payload)
        except ValueError:
            return status, headers, payload

    def create_game(self, seats=None, settings=None, **kw):
        body = {"settings": settings if settings is not None else {},
                "seats": seats if seats is not None else SEATS4, **kw}
        status, headers, obj = self.json("POST", "/api/games", body=body, token=self.admin)
        assert status == 201, (status, obj)
        return obj

    def record(self, game_id):
        return self.httpd.find(game_id)

    def dice_key_hex(self, game_id):
        """The secret dice key of a game, for leak checks only."""
        record = self.record(game_id)
        return record.game.dice.key.hex()


def _wrong_end(token: str) -> str:
    """The token with another last character, never by chance the right one."""
    return token[:-1] + ("1" if token[-1] == "0" else "0")


def _no_readers(record) -> bool:
    """True as soon as every reader is dropped; waits a while, because the computer may be busy."""
    deadline = time.monotonic() + 5
    while record.hub.conns and time.monotonic() < deadline:
        time.sleep(0.02)
    return not record.hub.conns


class Stream:
    """A raw SSE connection: reads records as they arrive, never blocks the game."""

    def __init__(self, env, path, token=None):
        self.sock = socket.create_connection(("127.0.0.1", env.port), timeout=5)
        request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{env.port}\r\n"
        if token is not None:
            request += f"Authorization: Bearer {token}\r\n"
        self.sock.sendall(request.encode("utf-8") + b"\r\n")
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("server closed before the headers")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        self.head = head.decode("latin-1")

    @property
    def status(self) -> int:
        """The response status of this connection (403 when the stream refused the caller)."""
        return int(self.head.split(" ", 2)[1])

    def read(self, count=1, timeout=5.0):
        """The next `count` data records as dicts; ping comments are skipped."""
        out = []
        deadline = time.monotonic() + timeout
        while len(out) < count:
            while b"\n\n" in self.buf:
                record, self.buf = self.buf.split(b"\n\n", 1)
                for line in record.split(b"\n"):
                    if line.startswith(b"data: "):
                        out.append(json.loads(line[6:].decode("utf-8")))
            if len(out) >= count:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"stream gave only {len(out)} of {count} records")
            select.select([self.sock], [], [], 0.2)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("server closed the stream")
            self.buf += chunk
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _serve(httpd) -> threading.Thread:
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def env(tmp_path):
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = _serve(httpd)
    try:
        yield Env(httpd, tmp_path)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture
def env_host(tmp_path):
    """A server that also accepts the Host name 'mybox' (the --allow-host case)."""
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), allow_hosts=("mybox",))
    thread = _serve(httpd)
    try:
        yield Env(httpd, tmp_path, allow_hosts=("mybox",))
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def force_deal(monkeypatch):
    """Force the starting ownership round-robin, so tests know whose turn it is."""
    from pactbreaker.engine import Game

    real_new = Game.__dict__["new"].__func__

    def deterministic_new(cls, settings, world, dice, names, order=None, owner=None):
        if owner is None:
            owner = [i % len(names) for i in range(len(world.territories))]
        if order is None:
            order = list(range(len(names)))  # seat 0 first, every test knows whose turn it is
        return real_new(cls, settings, world, dice, names, order, owner)

    monkeypatch.setattr(Game, "new", classmethod(deterministic_new))


def seed_markers(env, game_id):
    """Give the stored game a private message, a pact, thoughts and a diary, all marked."""
    record = env.record(game_id)
    with record.runner._cv:  # no bot moves in between
        g = record.game
        g.state.players[0].reserve = 777777
        g.state.pacts.append(Pact(id=1, a=0, b=1, terms={"secret": True, "text": "MKPACT-term"},
                                  signed_round=1, last_round=1))
        record.runner.thoughts.append({"no": 1, "seat": 0, "turn_no": 0, "kind": "thinking",
                                       "text": "MKTHINK-x"})
        record.runner.thoughts.append({"no": 2, "seat": 0, "turn_no": 0, "kind": "diary",
                                       "text": "MKDIARY-x"})
        ev1 = {"no": len(g.events) + 1, "type": "message", "visible_to": [0, 1],
               "data": {"from": 0, "to": 1, "text": "MKPRIV-wolf"}}
        ev2 = {"no": len(g.events) + 2, "type": "roll", "visible_to": None, "data": {"rolls": [6]}}
        g.events.extend([ev1, ev2])
        env.httpd.store.append(game_id, g, [ev1, ev2])  # like the runner: what is not saved is a gap
    record.hub.publish("event", ev1)
    record.hub.publish("event", ev2)
    record.hub.publish("thinking", {"seat": 0, "text": "MKTHINK-x"})
    record.hub.publish("diary", {"seat": 0, "text": "MKDIARY-x"})
    return env.dice_key_hex(game_id)


# --- settings and models (admin only) -------------------------------------------------------

def test_settings_endpoint(env):
    status, _, obj = env.json("GET", "/api/settings")
    assert status == 200
    assert obj["specs"] and obj["presets"]  # both lists are filled
    assert "players" in json.dumps(obj)
    status, _, obj = env.json("POST", "/api/settings/check", body={"preset": "standard"})
    assert status == 200 and obj["problems"] == []
    status, _, obj = env.json("POST", "/api/settings/check",
                              body={"preset": "standard", "changes": {"players": 1}})
    assert status == 200 and obj["problems"]  # the problems list says why
    status, _, obj = env.json("POST", "/api/settings/check",
                              body={"preset": "standard", "seats": [{"kind": "bot", "name": "a"}]})
    assert status == 200 and obj["estimate"]  # {"low", "expected", "high"}


def test_models_add_list_test_delete(env, monkeypatch):
    admin = env.admin
    monkeypatch.setattr(srv.ModelBook, "test",
                        lambda self, model_id, progress=None: {"verdict": "ok"})  # never a real network
    status, _, obj = env.json("POST", "/api/models", token=admin, body={
        "name": "local", "url": "http://127.0.0.1:9/v1", "model": "m", "key": API_KEY_MARKER})
    assert status == 201
    model_id = obj["id"]
    status, _, obj = env.json("POST", "/api/models", token=admin,
                              body={"name": "cloud", "url": "http://127.0.0.1:9/v1",
                                    "model": "c", "cloud": True})
    assert status == 201
    status, _, obj = env.json("GET", "/api/models", token=admin)
    assert status == 200 and len(obj["models"]) == 2
    blob = json.dumps(obj)
    assert API_KEY_MARKER not in blob  # the key never travels, not even to the admin
    assert obj["models"][1]["cloud"] is True
    status, _, obj = env.json("POST", f"/api/models/{model_id}/test", token=admin)
    assert status == 200 and obj["verdict"] == "ok"
    status, _, obj = env.json("DELETE", f"/api/models/{model_id}", token=admin)
    assert status == 200 and obj["ok"] is True
    # without an admin token: refused before anything else
    status, _, obj = env.json("GET", "/api/models")
    assert status == 403 and obj["error"]["code"] == "admin_required"
    status, _, obj = env.json("POST", "/api/models", body={"name": "x", "url": "u", "model": "m"})
    assert status == 403 and obj["error"]["code"] == "admin_required"


def test_admin_token(env, tmp_path, capsys, monkeypatch):
    """The admin token: 32 random bytes in admin-token (0600), created once, printed at startup."""
    from pactbreaker.server import main

    data = tmp_path / "admintest"
    server = srv.GameServer(("127.0.0.1", 0), str(data))
    server.server_close()
    token = (data / "admin-token").read_text(encoding="utf-8").strip()
    assert len(token) == 64 and all(c in "0123456789abcdef" for c in token)  # 32 bytes as hex
    if os.name == "posix":
        assert os.stat(data / "admin-token").st_mode & 0o777 == 0o600  # private file
    server2 = srv.GameServer(("127.0.0.1", 0), str(data))
    server2.server_close()
    assert (data / "admin-token").read_text(encoding="utf-8").strip() == token  # created once
    # main() prints it at startup and writes it to the data folder
    data2 = tmp_path / "admintest2"
    captured = {}

    def fake_serve(self):
        captured["token"] = self.admin_token
        raise KeyboardInterrupt

    monkeypatch.setattr(srv.GameServer, "serve_forever", fake_serve)
    assert main(["--port", "0", "--data", str(data2)]) == 0
    out = capsys.readouterr().out
    assert "admin token" in out and captured["token"] in out
    assert (data2 / "admin-token").read_text(encoding="utf-8").strip() == captured["token"]


# --- game create, list, validation ----------------------------------------------------------

def test_create_and_list(env):
    game = env.create_game()
    assert len(game["host_token"]) == 64 and len(game["seat_tokens"]) == 3  # people seats only
    assert set(game["seat_tokens"]) == {"0", "1", "2"}
    tokens = {game["host_token"], *game["seat_tokens"].values()}
    assert len(tokens) == 4 and all(len(t) == 64 for t in tokens)  # 32 random bytes as hex
    status, _, listing = env.json("GET", "/api/games", token=env.admin)
    assert status == 200
    assert listing["games"][0]["id"] == game["id"] and listing["games"][0]["open"] is True
    assert game["host_token"] not in json.dumps(listing)  # the list never carries a token
    status, _, obj = env.json("GET", "/api/games")
    assert status == 403 and obj["error"]["code"] == "admin_required"  # listing needs the admin


def test_create_validation(env):
    admin = env.admin
    # a seat spec of the wrong shape: seat tokens only for people
    bad_seats = [{"kind": "person", "name": "a"}, {"kind": "person", "name": "b"},
                 {"kind": "person", "name": "c"}, {"kind": "x"}]
    status, _, obj = env.json("POST", "/api/games", token=admin,
                              body={"settings": {}, "seats": bad_seats})
    assert status == 400 and "seat 3" in obj["error"]["message"]
    # a bad preset
    status, _, obj = env.json("POST", "/api/games", token=admin,
                              body={"settings": {"preset": "nope"}, "seats": SEATS4})
    assert status == 400
    # an unknown setting: refused cleanly
    status, _, obj = env.json("POST", "/api/games", token=admin,
                              body={"settings": {"unknown_key": 1}, "seats": SEATS4})
    assert status == 400 and obj["error"]["code"] == "unknown_setting"
    # seats must be a list, settings must be an object
    for bad in ({"settings": {}, "seats": "no"}, {"settings": "no", "seats": []}):
        status, _, obj = env.json("POST", "/api/games", token=admin, body=bad)
        assert status == 400
    # an llm seat without a model: refused
    no_model = [{"kind": "person", "name": "a"}, {"kind": "person", "name": "b"},
                {"kind": "person", "name": "c"}, {"kind": "llm", "name": "x"}]
    status, _, obj = env.json("POST", "/api/games", token=admin,
                              body={"settings": {}, "seats": no_model})
    assert status == 400 and "model_id" in obj["error"]["message"]


def test_create_needs_clean_settings_and_matching_seats(env):
    admin = env.admin
    # the settings have a problem: refused before anything is made
    status, _, obj = env.json("POST", "/api/games", token=admin, body={
        "settings": {"players": 1},
        "seats": [{"kind": "bot", "name": "a"}, {"kind": "bot", "name": "b"}]})
    assert status == 400 and "problems" in obj["error"]["message"]
    # three seats but the settings say four players: refused
    status, _, obj = env.json("POST", "/api/games", token=admin,
                              body={"settings": {}, "seats": SEATS4[:3]})
    assert status == 400 and "players" in obj["error"]["message"]
    # five seats with four players: refused
    status, _, obj = env.json("POST", "/api/games", token=admin, body={
        "settings": {}, "seats": SEATS4 + [{"kind": "bot", "name": "extra"}]})
    assert status == 400
    # four seats, four players: accepted
    assert env.create_game()["id"]


def test_replace_validated_like_create(env):
    """A replacement spec is checked exactly like a seat at creation."""
    game = env.create_game()
    gid, host = game["id"], game["host_token"]
    for spec in ({"kind": "alien", "name": "x"}, {"kind": "bot", "name": ""}, {"name": "x"},
                 {"kind": "llm", "name": "x"},  # no model_id
                 {"kind": "bot", "name": "x", "time_limit": float("inf")}):
        status, _, obj = env.json("POST", f"/api/games/{gid}/replace", token=host,
                                  body={"seat": 3, "spec": spec})
        assert status == 400, (spec, status)
    status, _, obj = env.json("POST", f"/api/games/{gid}/replace", token=host,
                              body={"seat": 3, "spec": {"kind": "bot", "name": "New", "bot": "random"}})
    assert status == 200 and obj["counted"] is False


# --- the visibility wall over HTTP ---------------------------------------------------------

def test_view_seat_host_anonymous(env):
    game = env.create_game()
    dice_key = seed_markers(env, game["id"])
    seat0, seat2 = game["seat_tokens"]["0"], game["seat_tokens"]["2"]
    host = game["host_token"]

    status, _, v0 = env.json("GET", f"/api/games/{game['id']}", token=seat0)
    assert status == 200
    blob0 = json.dumps(v0)
    assert "MKPRIV-wolf" in blob0 and "MKPACT-term" in blob0  # its own secrets (seat 0 is a party)
    assert v0["players"][0]["reserve"] == 777777
    assert dice_key not in blob0  # the dice key never travels

    status, _, v2 = env.json("GET", f"/api/games/{game['id']}", token=seat2)
    assert status == 200
    blob2 = json.dumps(v2)
    assert "MKPRIV-wolf" not in blob2 and "MKPACT-term" not in blob2  # not a party of either
    assert all("reserve" not in p for p in v2["players"] if p["seat"] != 2)  # others' reserves hidden
    assert v2["players"][2]["reserve"] == 0  # its own reserve is visible
    assert any(e["type"] == "roll" for e in v2["events"])  # the public game is visible

    status, _, vh = env.json("GET", f"/api/games/{game['id']}", token=host)
    assert status == 200
    blobh = json.dumps(vh)
    assert "MKPRIV-wolf" not in blobh and "MKPACT-term" not in blobh  # watching host: public game
    assert dice_key not in blobh

    status, _, obj = env.json("GET", f"/api/games/{game['id']}")
    assert status == 403  # nobody without a token
    for bad in ("nonsense", _wrong_end(seat0)):
        status, _, obj = env.json("GET", f"/api/games/{game['id']}", token=bad)
        assert status == 403 and obj["error"]["code"] == "no_access"


def test_host_sees_everything_without_people(env):
    """No people in the game: no seat tokens are made, and the host sees everything anyway."""
    seats = [{"kind": "bot", "name": "B1", "bot": "greedy"}, {"kind": "bot", "name": "B2", "bot": "greedy"}]
    game = env.create_game(seats=seats, settings={"players": 2})
    assert game["seat_tokens"] == {}
    env.json("POST", f"/api/games/{game['id']}/stop", token=game["host_token"])  # a bot's move would overwrite the markers
    assert not env.record(game["id"]).runner._thread.is_alive()
    seed_markers(env, game["id"])
    status, _, v = env.json("GET", f"/api/games/{game['id']}", token=game["host_token"])
    blob = json.dumps(v)
    assert "MKPRIV-wolf" in blob and "MKPACT-term" in blob  # no people: nobody's secret is at risk
    assert v["players"][0]["reserve"] == 777777  # spectators: every reserve


def test_host_sees_everything_after_cheat(env):
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    status, _, obj = env.json("POST", f"/api/games/{gid}/cheat", token=game["seat_tokens"]["0"])
    assert status == 200 and obj["ok"] is True
    status, _, v = env.json("GET", f"/api/games/{gid}", token=game["host_token"])
    assert status == 200
    blob = json.dumps(v)
    assert "MKPRIV-wolf" in blob and "MKPACT-term" in blob  # the host sees everything
    status, _, obj = env.json("GET", f"/api/games/{gid}")
    assert status == 403  # nobody sees it without a token


def test_people_see_everything_when_minds_open(env, monkeypatch):
    """A game with open minds: every person sees everything, the bot seat has no token."""
    force_deal(monkeypatch)  # seat 0 (a person) moves first: no bot event shifts the replay
    game = env.create_game(open_minds=True)
    gid = game["id"]
    seed_markers(env, gid)
    assert set(game["seat_tokens"]) == {"0", "1", "2"}  # people seats only
    v = env.json("GET", f"/api/games/{gid}", token=game["seat_tokens"]["2"])[2]
    blob = json.dumps(v)
    assert "MKPRIV-wolf" in blob and "MKPACT-term" in blob  # a person sees everything
    assert v["players"][0]["reserve"] == 777777  # the spectator view: every reserve
    s = Stream(env, f"/api/games/{gid}/live", token=game["seat_tokens"]["2"])
    try:
        base = len(env.record(gid).game.events) - 2  # the engine's own start events before the seeds
        recs = s.read(base + 4)  # status, the engine's events, private message, public roll, thinking
        blob = json.dumps(recs)
        assert "MKPRIV-wolf" in blob and "MKTHINK-x" in blob  # the stream gives all events
    finally:
        s.close()


def test_people_see_everything_after_cheat(env, monkeypatch):
    force_deal(monkeypatch)  # seat 0 (a person) moves first: no bot event shifts the replay
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    env.json("POST", f"/api/games/{gid}/cheat", token=game["seat_tokens"]["0"])
    v = env.json("GET", f"/api/games/{gid}", token=game["seat_tokens"]["2"])[2]
    assert "MKPRIV-wolf" in json.dumps(v)
    s = Stream(env, f"/api/games/{gid}/live", token=game["seat_tokens"]["2"])
    try:
        base = len(env.record(gid).game.events) - 2
        assert "MKPRIV-wolf" in json.dumps(s.read(base + 4))
    finally:
        s.close()


def test_people_see_everything_when_over(env):
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    env.record(gid).game.state.phase = Phase.OVER
    v = env.json("GET", f"/api/games/{gid}", token=game["seat_tokens"]["2"])[2]
    assert "MKPRIV-wolf" in json.dumps(v)


def test_llm_seat_gets_a_real_model(env):
    """An LLM seat is given a ChatModel from the book; the ChatModel never leaves the server."""
    from pactbreaker.llm.connect import ChatModel

    status, _, added = env.json("POST", "/api/models", token=env.admin, body={
        "name": "local", "url": "http://mkurl-secret.invalid/v1", "model": "mk-model-secret",
        "key": API_KEY_MARKER})
    assert status == 201
    model_id = added["id"]
    seats = [{"kind": "llm", "name": "L1", "model_id": model_id, "effort": "high"},
             {"kind": "llm", "name": "L2", "model_id": model_id},
             {"kind": "person", "name": "P1"}, {"kind": "person", "name": "P2"}]
    game = env.create_game(seats=seats)
    record = env.record(game["id"])
    assert isinstance(record.runner._seats[0]["model"], ChatModel)  # the runner gets a real model
    assert record.runner._seats[0]["model"].effort == "high"  # the spec effort reaches the model
    assert record.runner._seats[1]["model"].budget is None  # a local model needs no budget
    # the ChatModel never leaves: not in the stored specs, not in any answer
    assert record.seats[0].get("model") is None and record.seats[1].get("model") is None
    blob = json.dumps(game) + json.dumps(env.json("GET", f"/api/games/{game['id']}",
                                                  token=game["host_token"])[2])
    assert "mkurl-secret" not in blob and API_KEY_MARKER not in blob and "mk-model-secret" not in blob


def test_cloud_model_needs_shared_budget(env):
    status, _, added = env.json("POST", "/api/models", token=env.admin, body={
        "name": "cloud", "url": "http://127.0.0.1:9/v1", "model": "cm", "cloud": True})
    assert status == 201
    cloud_id = added["id"]
    seats = [{"kind": "llm", "name": "L1", "model_id": cloud_id},
             {"kind": "llm", "name": "L2", "model_id": cloud_id},
             {"kind": "person", "name": "P1"}, {"kind": "person", "name": "P2"}]
    status, _, obj = env.json("POST", "/api/games", token=env.admin,
                              body={"settings": {}, "seats": seats})
    assert status == 400  # a cloud model without cloud_requests: a clean 400
    game = env.create_game(seats=seats, cloud_requests=5)
    record = env.record(game["id"])
    m0, m1 = record.runner._seats[0]["model"], record.runner._seats[1]["model"]
    assert m0.budget is m1.budget and m0.budget.limit == 5  # one Budget for all cloud seats
    assert record.runner._seats[2].get("model") is None  # people need no model
    v = env.json("GET", f"/api/games/{game['id']}", token=game["host_token"])[2]
    assert "127.0.0.1:9" not in json.dumps(v)  # the model url never travels


def test_token_of_another_game_is_refused(env):
    game = env.create_game()
    other = env.create_game()
    for path in (f"/api/games/{game['id']}", f"/api/games/{game['id']}/report"):
        status, _, obj = env.json("GET", path, token=other["host_token"])
        assert status == 403, (path, status)
    status, _, obj = env.json("POST", f"/api/games/{game['id']}/act", token=other["host_token"],
                              body={"action": {"type": "end_turn"}, "number": 0})
    assert status == 403
    status, _, obj = env.json("POST", f"/api/games/{game['id']}/pause", token=other["seat_tokens"]["0"])
    assert status == 403  # only the host


# --- acting and host operations --------------------------------------------------------------

def test_act_flow(env, monkeypatch):
    force_deal(monkeypatch)
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    token0 = game["seat_tokens"]["0"]
    record = env.record(gid)
    st = record.game.state
    assert st.turn.seat == 0 and st.phase == Phase.PLACEMENT
    owned = [t for t in range(len(st.armies)) if st.owner[t] == 0]
    placements = [{"territory": t, "armies": st.settings.start_pool} for t in owned]
    assert sum(p["armies"] for p in placements) == st.turn.armies_due  # first in order: no late bonus
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=token0,
                              body={"action": {"type": "place", "placements": placements},
                                    "number": len(record.game.events)})
    assert status == 200
    assert obj["events"] and obj["events"][0]["type"] == "placed"  # placed, then the next turn
    number = len(record.game.events)  # placed + the next turn started
    # a stale number: refused, the game did not move
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=token0,
                              body={"action": {"type": "end_turn"}, "number": number - 2})
    assert status == 409 and obj["error"]["code"] == "stale"
    # seat 2 is not the turn seat any more: refused
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["2"],
                              body={"action": {"type": "place", "placements": []}, "number": number - 1})
    assert status == 400 and obj["error"]["code"] == "not_active"
    # an unknown action type: refused cleanly
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["1"],
                              body={"action": {"type": "fly"}, "number": number})
    assert status == 400 and obj["error"]["code"] == "unknown_action"
    # end_turn is not allowed in PLACEMENT
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["1"],
                              body={"action": {"type": "end_turn"}, "number": number})
    assert status == 400 and obj["error"]["code"] == "bad_phase"


def test_seat_cannot_act_for_another_seat(env, monkeypatch):
    force_deal(monkeypatch)
    game = env.create_game()
    gid = game["id"]
    record = env.record(gid)
    st = record.game.state
    owned = [t for t in range(len(st.armies)) if st.owner[t] == 0]
    placements = [{"territory": t, "armies": st.settings.start_pool} for t in owned]
    # the seat comes from the token: a "seat" field in the action is refused, without it seat 0 acts
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["0"],
                              body={"action": {"type": "place", "placements": placements, "seat": 1},
                                    "number": len(record.game.events)})
    assert status == 400 and obj["error"]["code"] == "unknown_field"
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["0"],
                              body={"action": {"type": "place", "placements": placements},
                                    "number": len(record.game.events)})
    assert status == 200 and obj["events"][0]["seat"] == 0  # seat 0 acted, not seat 1
    # now seat 2 cannot act for the current seat (seat 1)
    status, _, obj = env.json("POST", f"/api/games/{gid}/act", token=game["seat_tokens"]["2"],
                              body={"action": {"type": "place", "placements": []},
                                    "number": len(record.game.events)})
    assert status == 400 and obj["error"]["code"] == "not_active"


def test_host_operations(env):
    game = env.create_game()
    gid = game["id"]
    host = game["host_token"]
    for call in ("pause", "resume", "pause"):
        status, _, obj = env.json("POST", f"/api/games/{gid}/{call}", token=host)
        assert status == 200 and "state" in obj["status"]
    status, _, obj = env.json("POST", f"/api/games/{gid}/stop", token=host)
    assert status == 200 and "state" in obj["status"]
    status, _, obj = env.json("POST", f"/api/games/{gid}/continue", token=host)
    assert status == 200 and "state" in obj["status"]
    # replace: an LLM or a bot takes a seat, the game is not counted
    status, _, added = env.json("POST", "/api/models", token=env.admin, body={
        "name": "local", "url": "http://127.0.0.1:9/v1", "model": "m", "key": API_KEY_MARKER})
    model_id = added["id"]
    status, _, obj = env.json("POST", f"/api/games/{gid}/replace", token=host,
                              body={"seat": 3, "spec": {"kind": "bot", "name": "New", "bot": "random"}})
    assert status == 200 and obj["counted"] is False
    record = env.record(gid)
    assert record.seats[3]["kind"] == "bot" and record.counted is False  # the runner got the new spec
    status, _, obj = env.json("POST", f"/api/games/{gid}/replace", token=host,
                              body={"seat": 99, "spec": {"kind": "bot", "name": "x"}})
    assert status == 400
    # fork: an older point with new dice
    seed_markers(env, gid)
    assert env.json("POST", f"/api/games/{gid}/fork", token=host, body={"event_no": 2})[0] == 409  # people are playing
    env.record(gid).cheat = True  # the minds are open: no secret left to protect
    status, _, obj = env.json("POST", f"/api/games/{gid}/fork", token=host, body={"event_no": 2})
    assert status == 201 and obj["id"] != gid
    forked = env.record(obj["id"])
    assert forked is not None and len(forked.game.dice.key) == 32  # new dice
    status, _, obj = env.json("POST", f"/api/games/{gid}/fork", token=host, body={"event_no": -1})
    assert status == 400


def test_continue_twice_starts_one_runner(env, monkeypatch):
    """Pressing continue twice at once must never start two runners."""
    game = env.create_game()
    gid = game["id"]
    created = []
    real = srv.Runner

    class CountingRunner(real):
        def __init__(self, *args, **kwargs):
            created.append(self)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(srv, "Runner", CountingRunner)
    status, _, obj = env.json("POST", f"/api/games/{gid}/stop", token=game["host_token"])
    assert status == 200
    results = []

    def hit():
        results.append(env.json("POST", f"/api/games/{gid}/continue",
                                token=game["host_token"])[0])

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(results) == {200}
    assert len(created) == 1  # exactly one new runner, never two


# --- the event stream -----------------------------------------------------------------------

def test_stream_needs_token(env):
    """The stream needs a valid seat or host token for this game."""
    game = env.create_game()
    other = env.create_game()
    gid = game["id"]
    for token in (None, "nonsense", other["host_token"], _wrong_end(game["seat_tokens"]["0"])):
        s = Stream(env, f"/api/games/{gid}/live", token=token)
        try:
            assert s.status == 403
        finally:
            s.close()


def test_stream_visibility_per_visitor(env, monkeypatch):
    force_deal(monkeypatch)  # seat 0 (a person) moves first: the runner waits, no bot event races in
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    record = env.record(gid)
    base = len(record.game.events) - 2  # the engine's own start events before the seeds
    s0 = Stream(env, f"/api/games/{gid}/live", token=game["seat_tokens"]["0"])
    s2 = Stream(env, f"/api/games/{gid}/live", token=game["seat_tokens"]["2"])
    sh = Stream(env, f"/api/games/{gid}/live", token=game["host_token"])
    try:
        # replay: status, the engine's events and the seeds, each filtered for this visitor
        r0 = s0.read(base + 3)  # seat 0 is a party of the private message: both seeds
        assert [r["kind"] for r in r0] == ["status"] + ["event"] * (base + 2)
        assert r0[-2]["data"]["data"]["text"] == "MKPRIV-wolf"
        r2 = s2.read(base + 2)  # seat 2 is not a party: only the public roll
        assert [r["kind"] for r in r2] == ["status"] + ["event"] * (base + 1)
        assert r2[-1]["data"]["no"] == base + 1  # no gap: a gap would show that something was hidden
        rh = sh.read(base + 2)  # the host with minds closed: the public game only
        assert rh[-1]["data"]["no"] == base + 1
        # live: a public event goes to every visitor, exactly once
        ev = {"no": base + 3, "type": "roll", "visible_to": None, "data": {}}
        record.game.events.append(ev)
        record.hub.publish("event", ev)
        assert s0.read(1)[0]["data"]["no"] == base + 3
        assert s2.read(1)[0]["data"]["no"] == base + 2
        assert sh.read(1)[0]["data"]["no"] == base + 2
        # a reader that vanishes must not stop the game
        s2.close()
        time.sleep(0.2)  # one ping cycle: the vanished reader is noticed and dropped
        ev = {"no": base + 4, "type": "roll", "visible_to": None, "data": {}}
        record.game.events.append(ev)
        record.hub.publish("event", ev)
        assert s0.read(1)[0]["data"]["no"] == base + 4  # the game still runs for the others
        assert sh.read(1)[0]["data"]["no"] == base + 3
    finally:
        s0.close()
        s2.close()
        sh.close()


def test_stream_replay_no_miss_no_dup(env, monkeypatch):
    """Replay comes from the game's own events: nothing missed, nothing sent twice."""
    force_deal(monkeypatch)  # seat 0 (a person) moves first: the runner waits, no bot event races in
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)  # the seeds, published (the watermark is their highest number)
    record = env.record(gid)
    base = len(record.game.events) - 2
    for no in (base + 3, base + 4, base + 5):  # published before the reader connects: in the replay
        ev = {"no": no, "type": "roll", "visible_to": None, "data": {}}
        record.game.events.append(ev)  # the runner appends before it publishes, always
        record.hub.publish("event", ev)
    host = game["host_token"]
    s = Stream(env, f"/api/games/{gid}/live?after={base}", token=host)
    try:
        # status + the public seed + the three new ones; everything up to after is skipped
        recs = s.read(5)
        nos = [r["data"]["no"] for r in recs if r["kind"] == "event"]
        assert nos == [base + 1, base + 2, base + 3, base + 4]  # the host does not see the private seed
        with pytest.raises(TimeoutError):
            s.read(1, timeout=0.5)  # nothing arrives twice, nothing is missed
    finally:
        s.close()
    # published while the reader listens: each event arrives exactly once
    s2 = Stream(env, f"/api/games/{gid}/live?after={base + 4}", token=host)
    try:
        assert s2.read(1)[0]["kind"] == "status"
        for no in (base + 6, base + 7, base + 8, base + 9, base + 10):
            ev = {"no": no, "type": "roll", "visible_to": None, "data": {}}
            record.game.events.append(ev)
            record.hub.publish("event", ev)
        nos = [r["data"]["no"] for r in s2.read(5) if r["kind"] == "event"]
        assert nos == [base + 5, base + 6, base + 7, base + 8, base + 9]
    finally:
        s2.close()


def test_stream_thoughts_gated(env, monkeypatch):
    monkeypatch.setattr(srv, "_HEARTBEAT", 0.2)
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    closed = Stream(env, f"/api/games/{gid}/live", token=game["host_token"])
    open_game = env.create_game(open_minds=True)
    seed_markers(env, open_game["id"])
    open_stream = Stream(env, f"/api/games/{open_game['id']}/live", token=open_game["host_token"])
    try:
        # minds closed: no thinking, no diary -- drain what arrives, then wait for quiet
        got = []
        deadline = time.monotonic() + 3.0
        while True:
            try:
                got.extend(closed.read(1, timeout=0.3))
            except TimeoutError:
                break
            assert time.monotonic() < deadline, "records kept coming"
        blob = json.dumps(got)
        assert "MKTHINK-x" not in blob and "MKDIARY-x" not in blob
        # open minds: the thoughts and the diary arrive
        base = len(env.record(open_game["id"]).game.events) - 2
        recs = open_stream.read(base + 5)  # status, the engine's events, ev1, ev2, thinking, diary
        blob = json.dumps(recs)
        assert "MKTHINK-x" in blob and "MKDIARY-x" in blob
    finally:
        closed.close()
        open_stream.close()
    # an LLM-only game: no seat tokens at all (only people get them), the host sees the thoughts
    status, _, added = env.json("POST", "/api/models", token=env.admin,
                                body={"name": "m", "url": "http://127.0.0.1:9/v1", "model": "m"})
    model_id = added["id"]
    llm_game = env.create_game(
        seats=[{"kind": "llm", "name": "L1", "model_id": model_id},
               {"kind": "llm", "name": "L2", "model_id": model_id}],
        settings={"players": 2}, open_minds=True)
    assert llm_game["seat_tokens"] == {}  # seat tokens are made only for people
    seed_markers(env, llm_game["id"])
    host_stream = Stream(env, f"/api/games/{llm_game['id']}/live", token=llm_game["host_token"])
    anon = Stream(env, f"/api/games/{llm_game['id']}/live")
    try:
        assert anon.status == 403  # the stream needs a valid seat or host token
        base = len(env.record(llm_game["id"]).game.events) - 2
        assert "MKTHINK-x" in json.dumps(host_stream.read(base + 5))
    finally:
        host_stream.close()
        anon.close()


def test_slow_reader_never_blocks_the_game(env, monkeypatch):
    """A reader that does not read: the game keeps running and its queue fills to _QUEUE."""
    monkeypatch.setattr(srv, "_HEARTBEAT", 0.05)
    game = env.create_game()
    host = game["host_token"]
    gid = game["id"]
    slow = Stream(env, f"/api/games/{gid}/live", token=host)  # connects, then never reads
    assert len(slow.sock.recv(1024)) > 0  # the status record arrived, but we never ask for more
    try:
        record = env.record(gid)
        for i in range(400):  # more than the queue may hold: the oldest drop out, never block
            record.hub.publish("text", {"seat": 0, "text": f"t{i}"})
        ev = {"no": 900, "type": "roll", "visible_to": None, "data": {}}
        record.game.events.append(ev)
        record.hub.publish("event", ev)  # the game still publishes while a reader is slow
        status, _, obj = env.json("GET", f"/api/games/{gid}", token=host)
        assert status == 200  # and the view still answers
        status, _, obj = env.json("GET", "/api/games", token=env.admin)
        assert status == 200
        time.sleep(0.2)  # one ping cycle: the reader that vanished is noticed and dropped
    finally:
        slow.close()
        assert _no_readers(env.record(gid))  # dropped: a dead reader never stays in the game


def test_disconnected_reader_is_dropped(env, monkeypatch):
    monkeypatch.setattr(srv, "_HEARTBEAT", 0.05)
    game = env.create_game()
    host = game["host_token"]
    gid = game["id"]
    Stream(env, f"/api/games/{gid}/live", token=host).close()  # connects and vanishes at once
    assert _no_readers(env.record(gid))


def test_twenty_readers_at_once(env):
    # people only: the runner waits for a person and publishes nothing while the readers watch
    game = env.create_game(seats=[{"kind": "person", "name": f"P{i}"} for i in range(4)])
    gid = game["id"]
    host = game["host_token"]
    streams = [Stream(env, f"/api/games/{gid}/live", token=host) for _ in range(20)]
    try:
        for s in streams:  # every reader got its status record first
            assert s.read(1)[0]["kind"] == "status"
        hub = env.record(gid).hub
        hub.publish("status", {"state": "running", "message": srv._CHEAT_NOTE})  # the one note that is passed on as it is

        # every reader waits for the marker, skipping anything in between; concurrent, because a
        # reader that stops reading can stall a ping write on the server side
        results = [None] * 20
        errors = []

        def wait_marker(i):
            try:
                deadline = time.monotonic() + 5.0
                while True:
                    # read(1) may return more than one record; check them all, the marker can
                    # follow replay events in the same read
                    for rec in streams[i].read(1):
                        if rec["kind"] == "status" and rec["data"].get("message") == srv._CHEAT_NOTE:
                            results[i] = "marker"
                            return
                    if time.monotonic() > deadline:
                        results[i] = "timeout"
                        return
            except Exception as exc:  # noqa: BLE001 - reported below, not swallowed
                errors.append(f"stream {i}: {exc!r}")

        threads = [threading.Thread(target=wait_marker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        assert not errors, errors
        assert results == ["marker"] * 20, results
    finally:
        for s in streams:
            s.close()


# --- bodies, paths, headers, HTTP mechanics ---------------------------------------------------

def test_body_limits_and_shapes(env):
    admin = env.admin
    # a body over the limit: refused with 413 before it is read; the connection may close
    # while we are still sending, and that is fine
    sock = socket.create_connection(("127.0.0.1", env.port), timeout=5)
    try:
        sock.sendall(f"POST /api/models HTTP/1.1\r\nHost: 127.0.0.1:{env.port}\r\n"
                     f"Authorization: Bearer {admin}\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {srv.MAX_BODY + 1}\r\n\r\n".encode("utf-8"))
        try:
            sock.sendall(b"x" * (srv.MAX_BODY + 1))
        except (ConnectionError, OSError):
            pass  # the server refused and closed while the body was still going out
        sock.settimeout(5)
        data = b""
        while b"body_too_large" not in data:
            chunk = sock.recv(4096)
            assert chunk, "no answer at all"
            data += chunk
        assert b" 413 " in data.split(b"\r\n", 1)[0]
    finally:
        sock.close()
    for body in (b"", b"not json", b"[1, 2]", b"{", b'{"a": 1} trailing', b"\xff\xfe"):
        status, _, obj = env.request("POST", "/api/models", raw=body, token=admin,
                                     extra_headers={"Content-Type": "application/json"})
        assert status == 400, (body, status)
        assert json.loads(obj)["error"]["code"] in ("bad_json", "bad_request")
    # a body without Content-Length at all: refused cleanly
    conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=5)
    conn.putrequest("POST", "/api/models")
    conn.putheader("Transfer-Encoding", "chunked")
    conn.putheader("Authorization", f"Bearer {admin}")
    conn.endheaders()
    conn.send(b'{"name": "x"}')
    resp = conn.getresponse()
    assert resp.status in (400, 411, 501)
    try:
        resp.read()
    except (ConnectionError, OSError):
        pass  # the server closed the connection with the body still unread
    conn.close()


def test_refused_before_body_closes_the_connection(env):
    """A refused request before the body is read: the connection must close, not bleed."""
    sock = socket.create_connection(("127.0.0.1", env.port), timeout=5)
    try:
        # no admin token: refused before the body is read; a body left behind would
        # bleed into the next request on this connection
        sock.sendall(b"POST /api/models HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                     b"Content-Length: 11\r\n\r\nhello world")
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            assert chunk, "the server closed before answering"
            data += chunk
        head, rest = data.split(b"\r\n\r\n", 1)
        assert b" 403 " in head.split(b"\r\n", 1)[0]
        # read the whole 403 answer: headers plus its body
        length = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1])
        while len(rest) < length:
            chunk = sock.recv(4096)
            assert chunk
            rest += chunk
        # the server closed the connection: the next request gets nothing back
        try:
            sock.sendall(b"GET /api/settings HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            sock.settimeout(2)
            leftover = sock.recv(4096)
        except (ConnectionError, socket.timeout):
            leftover = b""
        assert leftover == b""  # EOF: no next request was served on this connection
    finally:
        sock.close()


def test_read_timeout_is_set(env):
    assert srv.Handler.timeout == 30.0  # a stalled request cannot hold a thread forever


def test_log_lines_are_bounded(env):
    from collections import deque

    assert isinstance(env.httpd.log_lines, deque) and env.httpd.log_lines.maxlen == 1000
    for _ in range(60):
        env.json("GET", "/api/settings")
    assert len(env.httpd.log_lines) <= 1000


def test_valueerror_text_never_reaches_the_caller(env):
    """Arbitrary ValueError text stays inside the server: fixed text only on the outside."""
    status, _, obj = env.json("POST", "/api/models", token=env.admin,
                              body={"name": "x", "url": "notaurl-secret", "model": "m"})
    assert status == 400
    assert obj["error"]["message"] == "the request has the wrong shape"
    assert "notaurl" not in json.dumps(obj)


def test_nan_and_infinity_refused(env):
    admin = env.admin
    for raw in (b'{"settings": {"players": NaN}, "seats": []}',
                b'{"settings": {}, "seats": [], "cloud_requests": Infinity}',
                b'{"settings": {}, "seats": [], "cloud_requests": -Infinity}'):
        status, _, obj = env.request("POST", "/api/games", raw=raw, token=admin)
        assert status == 400, (raw, status)
    # 1e999 parses as Infinity without a constant: the finite check refuses it
    raw = b'{"settings": {}, "seats": [{"kind": "person", "name": "a", "time_limit": 1e999},' \
          b'{"kind": "person", "name": "b", "time_limit": 1},' \
          b'{"kind": "person", "name": "c", "time_limit": 2},' \
          b'{"kind": "person", "name": "d", "time_limit": 3}]}'
    status, _, obj = env.request("POST", "/api/games", raw=raw, token=admin)
    assert status == 400


def test_unknown_methods_and_paths(env):
    admin = env.admin
    for method, path in (("GET", "/api/unknown"), ("GET", "/api"), ("GET", "/api/"),
                         ("POST", "/api/unknown"), ("GET", "/api/games/abc/live/extra"),
                         ("POST", "/api/games/abc/act")):
        status, _, obj = env.json(method, path, body={} if method == "POST" else None,
                                  token=admin if method == "POST" else None)
        assert status == 404, (method, path, status)
        assert "error" in obj
    # a known shape but an unknown model or a dot-dot segment: refused cleanly, not a 404
    status, _, obj = env.json("POST", "/api/models/abc/test", token=admin)
    assert status == 400 and obj["error"]["code"] == "unknown_model"
    status, _, obj = env.json("GET", "/api/games/..")
    assert status == 404 and obj["error"]["code"] == "not_found"
    for method in ("PUT", "PATCH", "OPTIONS", "HEAD"):
        status, _, obj = env.json(method, "/api/settings")
        assert status == 405, (method, status)
        if method != "HEAD":  # HEAD carries no body by definition
            assert obj["error"]["code"] == "bad_method"
    status, _, obj = env.json("DELETE", "/api/unknown")
    assert status == 404  # DELETE is a real method; an unknown path is a 404


def test_path_tricks(env):
    # backslashes, // and empty or dot-dot segments are refused before any lookup
    for path in ("/api/..", "/api//games", "/api/./games", "/api/games/../settings",
                 "/api\\games", "/api/models/..", "/api/games/abc\\live"):
        status, _, obj = env.json("GET", path)
        assert status in (400, 404), (path, status)
        assert "error" in obj


def test_host_header_rules(env, env_host):
    # wrong Host: refused with 403, even for a public read
    status, _, obj = env.request("GET", "/api/settings", host="evil.example")
    assert status == 403 and json.loads(obj)["error"]["code"] == "bad_host"
    # the server's own address: accepted
    assert env.request("GET", "/api/settings", host=f"127.0.0.1:{env.port}")[0] == 200
    assert env.request("GET", "/api/settings", host="localhost")[0] == 200  # localhost is allowed
    # an allowed extra name: accepted
    assert env_host.request("GET", "/api/settings", host="mybox")[0] == 200
    assert env_host.request("GET", "/api/settings", host="evil.example")[0] == 403
    # never CORS headers
    headers = env.request("GET", "/api/games", host="evil.example")[1]
    assert not any(k.lower().startswith("access-control") for k in headers)


# --- saved games, restart, scoreboard ----------------------------------------------------------

def test_saved_games_and_open(env, tmp_path):
    """A restart: the saved games appear in the list, and an open gives new tokens."""
    import shutil

    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    # "restart": a second server on the same data folder; the fake store has no disk, so the
    # same store instance stands in for "the save survived"
    httpd2 = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), store=env.httpd.store)
    thread2 = _serve(httpd2)
    try:
        env2 = Env(httpd2, tmp_path)
        status, _, listing = env2.json("GET", "/api/games", token=env2.admin)
        assert status == 200
        saved = [g for g in listing["games"] if g["id"] == gid]
        assert saved and saved[0]["open"] is False  # the saved game shows up, not open
        status, _, obj = env2.json("POST", f"/api/games/{gid}/open", token=env2.admin)
        assert status == 201 and obj["id"] == gid
        new_host = obj["host_token"]
        assert new_host != game["host_token"] and len(new_host) == 64  # new tokens
        assert set(obj["seat_tokens"]) == {"0", "1", "2"}
        status, _, v = env2.json("GET", f"/api/games/{gid}", token=obj["seat_tokens"]["0"])
        assert status == 200 and v["players"][0]["reserve"] == 777777  # the saved state is back
        # reopening an open game: 409
        status, _, obj = env2.json("POST", f"/api/games/{gid}/open", token=env2.admin)
        assert status == 409 and obj["error"]["code"] == "already_open"
        # the old tokens of the dead server are gone
        status, _, obj = env2.json("GET", f"/api/games/{gid}", token=game["host_token"])
        assert status == 403
    finally:
        httpd2.shutdown()
        httpd2.server_close()
        thread2.join(timeout=5)
    shutil.rmtree(str(tmp_path / "data"), ignore_errors=True)


def test_scoreboard_recorded_once_and_across_restart(env, tmp_path):
    """A finished counted game goes on the scoreboard exactly once, also across a restart."""
    game = env.create_game()  # four seats, three people: counted
    gid = game["id"]
    host = game["host_token"]
    record = env.record(gid)
    with record.runner._cv:  # like every change of the game: the runner may be playing the bot seat
        st = record.game.state
        # the game is over, the ranking in the game_over event the way victory.py emits it
        st.phase = Phase.OVER
        st.winner = 0
        st.players[0].rank = 1
        for rank, seat in enumerate([1, 2, 3], start=2):
            st.players[seat].rank = rank
        record.game.events.append({
            "no": len(record.game.events) + 1, "round": st.round, "turn_no": st.turn_no, "seat": 0,
            "type": "game_over", "visible_to": None,
            "data": {"winner": 0, "ranking": [0, 1, 2, 3], "reason": "test"},
        })
        env.httpd.store.append(gid, record.game, record.game.events[-1:])
    # the runner publishes nothing more; a stopped game that is continued records it
    env.json("POST", f"/api/games/{gid}/stop", token=host)
    status, _, obj = env.json("POST", f"/api/games/{gid}/continue", token=host)
    assert status == 200
    rows1 = len(env.json("GET", "/api/scoreboard")[2]["rows"])
    assert rows1 > 0  # recorded on the finish
    # continuing again changes nothing
    env.json("POST", f"/api/games/{gid}/stop", token=host)
    env.json("POST", f"/api/games/{gid}/continue", token=host)
    assert len(env.json("GET", "/api/scoreboard")[2]["rows"]) == rows1
    # "restart": the scoreboard comes from its file on disk; the game was already recorded
    httpd2 = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), store=env.httpd.store)
    thread2 = _serve(httpd2)
    try:
        env2 = Env(httpd2, tmp_path)
        status, _, listing = env2.json("GET", "/api/games", token=env2.admin)
        saved = [g for g in listing["games"] if g["id"] == gid]
        assert saved and saved[0]["recorded"] is True  # marked as recorded in the save
        status, _, obj = env2.json("POST", f"/api/games/{gid}/open", token=env2.admin)
        assert status == 201
        assert len(env2.json("GET", "/api/scoreboard")[2]["rows"]) == rows1  # still exactly once
        status, _, obj = env2.json("POST", f"/api/games/{gid}/open", token=env2.admin)
        assert status == 409  # open twice: refused, and still exactly one entry
        assert len(env2.json("GET", "/api/scoreboard")[2]["rows"]) == rows1
    finally:
        httpd2.shutdown()
        httpd2.server_close()
        thread2.join(timeout=5)


def test_cheat_survives_a_restart(env, tmp_path):
    """A cheated game stays not counted across a restart: it never reaches the scoreboard."""
    import shutil

    game = env.create_game()  # three people: counted
    gid = game["id"]
    host = game["host_token"]
    status, _, obj = env.json("POST", f"/api/games/{gid}/cheat", token=host)
    assert status == 200 and obj["counted"] is False
    assert env.record(gid).counted is False
    # restart on the same data folder: the save carries cheat and counted=False, not just memory
    httpd2 = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), store=env.httpd.store)
    thread2 = _serve(httpd2)
    try:
        env2 = Env(httpd2, tmp_path)
        listing = env2.json("GET", "/api/games", token=env2.admin)[2]["games"]
        entry = [g for g in listing if g["id"] == gid][0]
        assert entry["counted"] is False  # the cheat is in the save
        opened = env2.json("POST", f"/api/games/{gid}/open", token=env2.admin)
        assert opened[0] == 201
        assert env2.record(gid).counted is False
        # finish it: a cheated game is never recorded, also not after the restart
        record = env2.record(gid)
        st = record.game.state
        st.phase = Phase.OVER
        st.winner = 0
        st.players[0].rank = 1
        for rank, seat in enumerate([1, 2, 3], start=2):
            st.players[seat].rank = rank
        record.game.events.append({
            "no": len(record.game.events) + 1, "round": st.round, "turn_no": st.turn_no, "seat": 0,
            "type": "game_over", "visible_to": None,
            "data": {"winner": 0, "ranking": [0, 1, 2, 3], "reason": "test"},
        })
        new_host = opened[2]["host_token"]
        env2.json("POST", f"/api/games/{gid}/stop", token=new_host)
        env2.json("POST", f"/api/games/{gid}/continue", token=new_host)
        assert env2.json("GET", "/api/scoreboard")[2]["rows"] == []  # not counted: never on it
    finally:
        httpd2.shutdown()
        httpd2.server_close()
        thread2.join(timeout=5)
    shutil.rmtree(str(tmp_path / "data"), ignore_errors=True)


def test_open_checks_the_saves_seats(env):
    """A save is foreign data: its seats pass _seat_spec, and its seat count must fit the game."""
    game = env.create_game()
    gid = game["id"]
    status, _, data = env.request("GET", f"/api/games/{gid}/export", token=env.admin)
    assert status == 200
    obj = json.loads(data)
    # the save names a model that is not in the book: refused at open, never registered
    obj["meta"]["seats"] = [{"kind": "llm", "name": "X", "model_id": "MKPRIV-wolf"}] * 4
    # a plain edit is refused at the import already
    status, _, payload = env.json("POST", "/api/import", raw=json.dumps(obj).encode(), token=env.admin)
    assert status == 400 and "stored hash" in payload["error"]["message"]
    del obj["meta_hash"]  # somebody who removes the hash gets to the next check
    imported = env.json("POST", "/api/import", raw=json.dumps(obj).encode(), token=env.admin)[2]["id"]
    status, _, payload = env.json("POST", f"/api/games/{imported}/open", token=env.admin)
    assert status == 400 and "model_id" in payload["error"]["message"]
    assert env.record(imported) is None  # no record, no runner
    # the seats do not fit the game either
    obj["meta"]["seats"] = [{"kind": "person", "name": "Only"}]
    imported2 = env.json("POST", "/api/import", raw=json.dumps(obj).encode(), token=env.admin)[2]["id"]
    status, _, payload = env.json("POST", f"/api/games/{imported2}/open", token=env.admin)
    assert status == 400 and "fit" in payload["error"]["message"]


def test_cloud_budget_body_only_and_kept(env, monkeypatch):
    """The budget comes only from the body of create/open/fork; continue keeps the one Budget."""
    monkeypatch.setattr(srv.ModelBook, "test",
                        lambda self, model_id, progress=None: {"verdict": "ok"})
    status, _, added = env.json("POST", "/api/models", token=env.admin, body={
        "name": "cloud", "url": "http://127.0.0.1:9/v1", "model": "m",
        "key": API_KEY_MARKER, "cloud": True})
    model_id = added["id"]
    # three people first in the turn order: the runner waits for a person, the llm seat is never asked
    force_deal(monkeypatch)
    seats = [{"kind": "person", "name": f"P{i}"} for i in range(3)] + [
        {"kind": "llm", "name": "L", "model_id": model_id}]
    # a cloud seat without a limit in the body: a clean 400
    status, _, obj = env.json("POST", "/api/games", body={
        "settings": {"players": 4}, "seats": seats}, token=env.admin)
    assert status == 400 and "cloud_requests" in obj["error"]["message"]
    # with a limit in the body: the game keeps that one Budget
    game = env.create_game(seats=seats, settings={"players": 4}, cloud_requests=5)
    gid = game["id"]
    record = env.record(gid)
    assert record.budget is not None and record.budget.limit == 5
    # stop and continue: the same Budget object, not a full new one
    env.json("POST", f"/api/games/{gid}/stop", token=game["host_token"])
    env.json("POST", f"/api/games/{gid}/continue", token=game["host_token"])
    assert env.record(gid).budget is record.budget and record.budget.limit == 5
    # a cloud_requests in the meta means nothing: the body's one Budget survives
    env.httpd.store.set_meta(gid, cloud_requests=99)
    env.json("POST", f"/api/games/{gid}/stop", token=game["host_token"])
    env.json("POST", f"/api/games/{gid}/continue", token=game["host_token"])
    assert env.record(gid).budget is record.budget and record.budget.limit == 5


def test_open_and_fork_start_paused(env, monkeypatch):
    """open and fork call pause(True) before start(): no model is asked in between."""
    calls = []
    real_pause, real_start = srv.Runner.pause, srv.Runner.start

    def pause(self, on):
        calls.append((self.game_id, "pause", on))
        return real_pause(self, on)

    def start(self):
        calls.append((self.game_id, "start"))
        return real_start(self)

    monkeypatch.setattr(srv.Runner, "pause", pause)
    monkeypatch.setattr(srv.Runner, "start", start)
    game = env.create_game(seats=[{"kind": "person", "name": f"P{i}"} for i in range(4)])
    gid = game["id"]
    calls.clear()
    env.record(gid).cheat = True  # with closed minds people's games cannot be copied
    # fork: pause before start, and the game really waits paused
    forked = env.json("POST", f"/api/games/{gid}/fork", token=game["host_token"],
                      body={"event_no": len(env.record(gid).game.events)})[2]["id"]
    fork_calls = [c for c in calls if c[0] == forked]
    assert fork_calls[0][1:] == ("pause", True) and fork_calls[1][1:] == ("start",)
    assert env.record(forked).runner.status()["state"] in ("pausing", "paused")
    # open: pause before start too
    status, _, data = env.request("GET", f"/api/games/{gid}/export", token=env.admin)
    imported = env.json("POST", "/api/import", raw=data, token=env.admin)[2]["id"]
    calls.clear()
    opened = env.json("POST", f"/api/games/{imported}/open", token=env.admin)[2]
    open_calls = [c for c in calls if c[0] == imported]
    assert open_calls[0][1:] == ("pause", True) and open_calls[1][1:] == ("start",)
    assert env.record(imported).runner.status()["state"] in ("pausing", "paused")


def test_two_opens_at_once_make_one_runner(env, monkeypatch):
    """Two opens at the same moment: one registers, the other is refused, one runner exists."""
    game = env.create_game(seats=[{"kind": "person", "name": f"P{i}"} for i in range(4)])
    gid = game["id"]
    status, _, data = env.request("GET", f"/api/games/{gid}/export", token=env.admin)
    imported = env.json("POST", "/api/import", raw=data, token=env.admin)[2]["id"]
    starts = []
    real_start = srv.Runner.start
    monkeypatch.setattr(srv.Runner, "start",
                        lambda self: (starts.append(self.game_id), real_start(self))[1])
    results = []

    def open_it():
        status, _, _ = env.json("POST", f"/api/games/{imported}/open", token=env.admin)
        results.append(status)

    threads = [threading.Thread(target=open_it) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert sorted(results) == [201, 409]  # one opens, the other is refused
    assert starts.count(imported) == 1  # exactly one runner for the game


def test_open_replay_has_the_whole_history(env):
    """A reopened game with 50 events: a reader that connects gets all 50, not none."""
    game = env.create_game(seats=[{"kind": "person", "name": f"P{i}"} for i in range(4)])
    gid = game["id"]
    record = env.record(gid)
    st = record.game.state
    for i in range(48):  # bring the game to 50 events, all public
        record.game.events.append({"no": len(record.game.events) + 1, "round": st.round,
                                   "turn_no": st.turn_no, "seat": None, "type": "note",
                                   "visible_to": None, "data": {"i": i}})
    assert len(record.game.events) == 50
    env.httpd.store.append(gid, record.game, record.game.events[2:])
    # save it, import it (stored, not open), open it: the reader gets the whole history
    status, _, data = env.request("GET", f"/api/games/{gid}/export", token=env.admin)
    imported = env.json("POST", "/api/import", raw=data, token=env.admin)[2]["id"]
    opened = env.json("POST", f"/api/games/{imported}/open", token=env.admin)
    assert opened[0] == 201
    stream = Stream(env, f"/api/games/{imported}/live", token=opened[2]["host_token"])
    try:
        got = stream.read(51)  # the status record plus all 50 events
        assert got[0]["kind"] == "status"
        nos = [r["data"]["no"] for r in got[1:51]]
        assert nos == list(range(1, 51))
    finally:
        stream.close()


def test_record_failure_is_logged_not_silent(env, monkeypatch):
    """A scoreboard failure is a log line, never silence; the game is not marked recorded."""
    game = env.create_game()  # three people: counted
    gid = game["id"]
    host = game["host_token"]
    record = env.record(gid)

    def broken(payload):
        raise RuntimeError("scoreboard down")

    monkeypatch.setattr(env.httpd.scoreboard, "record", broken)
    # broken before the game ends: its runner may notice the end at any moment
    with record.runner._cv:  # like every change of the game: the runner may be playing the bot seat
        st = record.game.state
        st.phase = Phase.OVER
        st.winner = 0
        st.players[0].rank = 1
        for rank, seat in enumerate([1, 2, 3], start=2):
            st.players[seat].rank = rank
        record.game.events.append({
            "no": len(record.game.events) + 1, "round": st.round, "turn_no": st.turn_no, "seat": 0,
            "type": "game_over", "visible_to": None,
            "data": {"winner": 0, "ranking": [0, 1, 2, 3], "reason": "test"},
        })
        env.httpd.store.append(gid, record.game, record.game.events[-1:])

    env.json("POST", f"/api/games/{gid}/stop", token=host)
    env.json("POST", f"/api/games/{gid}/continue", token=host)
    assert any("scoreboard record failed" in line for line in env.httpd.log_lines)
    assert record.recorded is False  # not marked: it may be recorded again
    monkeypatch.undo()  # the scoreboard works again
    env.json("POST", f"/api/games/{gid}/stop", token=host)
    env.json("POST", f"/api/games/{gid}/continue", token=host)
    assert record.recorded is True
    assert len(env.json("GET", "/api/scoreboard")[2]["rows"]) > 0


# --- export, import, report: minds closed, nobody gets them ----------------------------------

def test_export_import_report(env):
    game = env.create_game()
    gid = game["id"]
    seed_markers(env, gid)
    host = game["host_token"]
    # report: minds closed -> 403 for everyone, the host included
    for token in (host, game["seat_tokens"]["0"]):
        status, _, payload = env.request("GET", f"/api/games/{gid}/report", token=token)
        assert status == 403
    # export of a running game carries the dice key: the admin only (the host may be a player)
    status, headers, data = env.request("GET", f"/api/games/{gid}/export", token=env.admin)
    assert status == 200 and data and "Content-Disposition" in headers
    status, _, obj = env.request("GET", f"/api/games/{gid}/export", token=host)
    assert status == 403  # the host is not the admin while the game runs
    status, _, payload = env.request("GET", f"/api/games/{gid}/export", token=game["seat_tokens"]["0"])
    assert status == 403  # a seat may not carry the save out while the game runs
    # open minds, still running: still admin only
    open_game = env.create_game(open_minds=True)
    seed_markers(env, open_game["id"])
    ogid = open_game["id"]
    status, _, obj = env.request("GET", f"/api/games/{ogid}/export", token=open_game["host_token"])
    assert status == 403
    status, headers, data = env.request("GET", f"/api/games/{ogid}/export", token=env.admin)
    assert status == 200 and data and "Content-Disposition" in headers
    status, headers, page = env.request("GET", f"/api/games/{ogid}/report",
                                        token=open_game["host_token"])
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert b"Pactbreaker game report" in page  # the real report page
    # a finished game: a seat may export it too
    env.record(ogid).game.state.phase = Phase.OVER
    status, headers, data = env.request("GET", f"/api/games/{ogid}/export",
                                        token=open_game["seat_tokens"]["0"])
    assert status == 200 and data
    # import (admin): the exported save is stored and answered with its id, never run, never counted
    status, _, imported = env.json("POST", "/api/import", raw=data, token=env.admin)
    assert status == 201 and set(imported) == {"id"} and imported["id"] != ogid
    listing = env.json("GET", "/api/games", token=env.admin)[2]["games"]
    entry = [g for g in listing if g["id"] == imported["id"]][0]
    assert entry["open"] is False and entry["counted"] is False  # stored, not open, never counted
    opened = env.json("POST", f"/api/games/{imported['id']}/open", token=env.admin)
    assert opened[0] == 201 and opened[2]["id"] == imported["id"]  # only an open gives tokens
    status, _, v = env.json("GET", f"/api/games/{imported['id']}", token=opened[2]["host_token"])
    assert status == 200  # the opened game answers its own host
    status, _, obj = env.request("POST", "/api/import", raw=b"not a save", token=env.admin)
    assert status == 400  # a damaged save is refused cleanly
    # a save the store refuses: 400 with the store's own words, never a crash
    from pactbreaker.store import SaveError

    def broken(data):
        raise SaveError("bad_chain", "the hash chain is broken")

    env.httpd.store.import_ = broken
    status, _, obj = env.json("POST", "/api/import", raw=b"x", token=env.admin)
    assert status == 400 and "hash chain" in obj["error"]["message"]


def test_no_secret_in_answers_or_logs(env, monkeypatch):
    monkeypatch.setattr(srv.ModelBook, "test",
                        lambda self, model_id, progress=None: {"verdict": "ok"})
    game = env.create_game()
    gid = game["id"]
    dice_key = seed_markers(env, gid)  # a secret inside the dice key
    status, _, obj = env.json("POST", "/api/models", token=env.admin, body={
        "name": "local", "url": "http://127.0.0.1:9/v1", "model": "m", "key": API_KEY_MARKER})
    cases = [
        ("GET", f"/api/games/{gid}", {"token": game["seat_tokens"]["0"]}),
        ("GET", f"/api/games/{gid}", {"token": game["host_token"]}),
        ("GET", "/api/models", {"token": env.admin}),
        ("GET", f"/api/games/{gid}/report", {"token": game["host_token"]}),  # minds closed: 403
        ("GET", f"/api/games/{gid}/export", {"token": game["host_token"]}),
        ("GET", "/api/settings", {}),
        ("POST", "/api/models/unknown/test", {"token": env.admin}),
        ("GET", "/api/games/nope", {"token": game["host_token"]}),
        ("GET", "/api/games/../api/scoreboard", {}),
        ("POST", f"/api/games/{gid}/act", {"token": game["host_token"],
                                           "body": {"action": {"type": "end_turn"}, "number": 0}}),
        ("POST", "/api/models", {"raw": b"{oops", "token": env.admin}),
        ("POST", f"/api/games/{gid}/cheat", {}),
        ("GET", f"/api/games/{gid}/live", {}),  # the stream needs a token
    ]
    for method, path, kw in cases:
        status, _, payload = env.request(method, path, **kw)
        text = payload if isinstance(payload, str) else payload.decode("utf-8", "replace")
        assert API_KEY_MARKER not in text, (method, path)
        assert dice_key not in text, (method, path)
        assert "Traceback" not in text and 'File "' not in text
    # the logs hold method and status only
    logs = "\n".join(env.httpd.log_lines)
    assert API_KEY_MARKER not in logs and dice_key not in logs
    assert "MKPRIV-wolf" not in logs and "MKPACT-term" not in logs


def test_any_path_never_crashes_the_server(env):
    for path in ("/api", "/api/", "/api/games", "/api/games/x", "/api/unknown",
                 "/api/games/abc/open", "/api/import", "/api/games/abc/live"):
        env.request("GET", path)
        env.request("POST", path, raw=b"{}")
    status, _, obj = env.json("GET", "/api/settings")
    assert status == 200  # the server is still alive


# --- fuzz: odd paths and bodies never crash the server ----------------------------------------

@hsettings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(st.text(alphabet=st.characters(min_codepoint=33, max_codepoint=126), max_size=80))
def test_random_path_never_crashes(env, path):
    status, _, obj = env.json("GET", "/" + path)
    assert status in (200, 400, 403, 404, 405)
    assert obj is not None


@hsettings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(st.binary(min_size=0, max_size=64))
def test_random_body_never_crashes(env, body):
    status, _, obj = env.request("POST", "/api/games", raw=body, token=env.admin,
                                 extra_headers={"Content-Type": "application/json"})
    assert status in (400, 403, 405, 411, 413)
    assert obj is not None


def _until(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


BOTS2 = [{"kind": "bot", "name": n, "bot": "greedy"} for n in ("A", "B")]


def test_continue_alone_brings_a_game_back_after_an_error(env, monkeypatch):
    """It answered 200 and only lifted a pause nobody had asked for; the game stayed dead."""
    from pactbreaker.engine import Game

    def broken(self, seat, action):
        raise ZeroDivisionError("a mistake in the program")

    with monkeypatch.context() as patch:
        patch.setattr(Game, "act", broken)
        made = env.create_game(seats=BOTS2, settings={"players": 2, "territories": 12, "regions": 3})
        record = env.record(made["id"])
        _until(lambda: record.status()["state"] == "error")
    old, before = record.runner, len(record.game.events)
    status, _, _obj = env.json("POST", f"/api/games/{made['id']}/continue", token=made["host_token"])
    assert status == 200 and record.runner is not old
    _until(lambda: len(record.game.events) > before + 3)
    assert record.status()["state"] != "error"


def test_hub_shows_late_events_once_and_catches_up():
    hub = srv.Hub()
    conn = hub.add()
    events = [{"no": n, "type": "x"} for n in range(1, 6)]
    hub.publish("event", events[0])
    hub.catch_up(events[:3])  # 2 and 3 were saved, but their runner was stopped before it could show them
    hub.publish("event", events[2])  # and now it does, too late
    hub.publish("event", events[3])
    got = []
    while not conn.queue.empty():
        got.append(conn.queue.get_nowait()["data"]["no"])
    assert got == [1, 2, 3, 4]
