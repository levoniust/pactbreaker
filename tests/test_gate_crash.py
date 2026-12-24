"""Tests for the gate A5 crash tester (tests/gate_crash.py).

The checkers get fault-injection unit tests over synthetic event lists. The crash runs need a server
process: while `pactbreaker.server` and `pactbreaker.store` are not written yet, a stand-in server
(FAKE_SERVER_SRC below) plays a real engine bot game and persists it one action at a time, so the
restart logic is exercised for real. FAKE_BUG injects faults on purpose; each must be caught. The
real-server run skips until server.py, store.py and engine.py all exist.
"""

from __future__ import annotations

import itertools
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate_crash
from gate_crash import (
    CheckError,
    check_armies,
    check_armies_segment,
    check_dice,
    check_game_over,
    check_numbers,
    check_prefix,
    game_settings,
    roll_groups,
    run_campaign,
)
from pactbreaker import engine, settings as settings_mod, worldgen
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.simulate import play

FAKE_SERVER_SRC = r'''
"""Stand-in for pactbreaker.server while the real one is being written.

Same command line and the few endpoints the crash tester uses. Plays a real engine bot game, saved
atomically after every action; a restart reopens the saved game paused. FAKE_BUG injects faults on
purpose: drop_last (an event is lost), extra_army (the board lies), dice_reset (the dice restart),
fingerprint (the dice key changes between restarts)."""
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pactbreaker import engine, settings as settings_mod, worldgen
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.model import RuleError

GAME_ID = "game-1"
INTERVAL = float(os.environ.get("FAKE_INTERVAL", "0.05"))  # tests speed games up to make them finish
STATE = {}


class Saved:
    """One game with its dice, saved atomically after every action."""

    def __init__(self, folder, bug, seats, settings=None, run=True):
        self.folder = folder
        self.bug = bug
        self.seats = seats
        self.settings = settings or {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.running = False
        self._bots = {}
        self.tokens = {"admin": STATE.get("admin", ""), "host": secrets.token_hex(16)}
        self._load(inject=False)
        self._save()
        if run:
            self._start()

    def _path(self):
        return os.path.join(self.folder, "state.json")

    def _new_game(self):
        conf = settings_mod.make("standard", **self.settings)
        world = worldgen.generate(conf)
        names = [str(s.get("name") or f"Seat {i}") for i, s in enumerate(self.seats)]
        self.game = engine.Game.new(conf, world, SecretDice.fresh(), names)

    def _load(self, inject=True):
        path = self._path()
        if not os.path.exists(path):
            self._new_game()
            return
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
        position = state["dice_position"]
        if inject and self.bug == "dice_reset":
            position = 0  # the key stays, the rolls repeat from the start
        dice = SecretDice(bytes.fromhex(state["dice_key"]), position)
        self.game = engine.Game.from_dict(state["game"], dice)
        if inject and self.bug == "drop_last":
            self.game.events = self.game.events[:-1]

    def _save(self):
        tmp = self._path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"game": self.game.to_dict(), "dice_key": self.game.dice.key.hex(),
                       "dice_position": self.game.dice.position}, handle)
            handle.flush()
        os.replace(tmp, self._path())

    def _start(self):
        if self.running:
            return
        self.stop.clear()
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _halt(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.thread = None
        self.running = False

    def _loop(self):
        while not self.stop.is_set():
            with self.lock:
                if self.game.state.phase == "over" or not self.game.awaiting():
                    break
                seat = int(self.game.awaiting()[0]["seat"])
                spec = self.seats[seat] if seat < len(self.seats) else {"bot": "greedy"}
                bot = self._bots.get(seat)
                if bot is None:
                    bot = BOTS[spec.get("bot", "greedy")]()
                    self._bots[seat] = bot
                try:
                    self.game.act(seat, bot.act(self.game, seat))
                except RuleError:
                    self.game.fallback(seat, "illegal action")
                except Exception:
                    self.game.fallback(seat, "bot error")
                self._save()
            time.sleep(INTERVAL)
        self.running = False

    def reopen(self):
        self._halt()
        self._bots.clear()
        self._load(inject=True)
        self._save()  # whatever the load lost or rewound is what the store now holds

    def view(self):
        with self.lock:
            self._load(inject=False)  # always answer from what is on disk, never from memory
            state = self.game.state
            territories = [{"id": t, "owner": state.owner[t], "armies": state.armies[t]}
                           for t in range(len(state.armies))]
            if self.bug == "extra_army" and territories:
                territories[0]["armies"] += 1
            players = [{"seat": p.seat, "name": p.name, "alive": p.alive} for p in state.players]
            fingerprint = "fake-stable-fingerprint"
            if self.bug == "fingerprint":
                fingerprint = "fake-" + secrets.token_hex(6)
            return {"id": GAME_ID, "phase": str(state.phase), "winner": getattr(state, "winner", None),
                    "players": players, "territories": territories,
                    "events": [dict(e) for e in self.game.events],
                    "dice": {"fingerprint": fingerprint},
                    "turn": {"seat": state.turn.seat, "round": state.round, "turn_no": state.turn_no}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload, text=False):
        raw = (payload if text else json.dumps(payload)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain" if text else "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _who(self):
        header = self.headers.get("Authorization", "")
        token = header[7:] if header.startswith("Bearer ") else ""
        if token == STATE["admin"]:
            return "admin"
        saved = STATE["saved"]
        if saved is not None and token == saved.tokens["host"]:
            return "host"
        return None

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _route(self):
        parts = [p for p in self.path.split("?")[0].strip("/").split("/") if p]
        who = self._who()
        saved = STATE["saved"]
        if parts[:2] == ["api", "games"] and len(parts) == 2:
            if self.command == "GET":
                if who != "admin":
                    return self._send(401, {"error": "unauthorized"})
                return self._send(200, {"games": [] if saved is None else
                                        [{"id": GAME_ID, "phase": saved.view()["phase"]}]})
            if who != "admin":
                return self._send(401, {"error": "unauthorized"})
            body = self._body()
            seats = (body.get("seats") or
                     [{"kind": "bot", "bot": "greedy", "name": "a"},
                      {"kind": "bot", "bot": "greedy", "name": "b"}])
            if not isinstance(seats, list) or not 2 <= len(seats) <= 8:
                return self._send(400, {"error": "seats must be 2 to 8 bot specs"})
            game_settings = body.get("settings") or {}
            players = game_settings.get("players")
            if players is not None and len(seats) != players:
                return self._send(400, {"error": "seats must match the settings players"})
            # a create always makes a fresh game in the same folder: halt the old game, drop its save
            if saved is not None:
                saved._halt()
            state_path = os.path.join(STATE["folder"], "state.json")
            if os.path.exists(state_path):
                os.remove(state_path)
            saved = Saved(STATE["folder"], STATE["bug"], seats, settings=game_settings)
            STATE["saved"] = saved
            return self._send(201, {"id": GAME_ID, "host_token": saved.tokens["host"]})
        if len(parts) >= 3 and parts[:2] == ["api", "games"] and parts[2] == GAME_ID:
            if who is None:
                return self._send(401, {"error": "unauthorized"})
            action = parts[3] if len(parts) >= 4 else None
            if action == "open" and self.command == "POST" and who == "admin":
                if saved is None:
                    saved = Saved(STATE["folder"], STATE["bug"], [], run=False)
                    STATE["saved"] = saved
                saved.reopen()
                saved.tokens["host"] = secrets.token_hex(16)
                return self._send(201, {"id": GAME_ID, "host_token": saved.tokens["host"]})
            if saved is None:
                return self._send(404, {"error": "no game"})
            if len(parts) == 3:
                if self.command != "GET":
                    return self._send(405, {"error": "method"})
                return self._send(200, saved.view())
            if action == "resume" and self.command == "POST":
                saved._start()
                return self._send(200, {"running": True})
            if action == "pause" and self.command == "POST":
                saved._halt()
                return self._send(200, {"running": False})
            if action == "stop" and self.command == "POST" and who == "admin":
                return self._send(200, {"ok": True})
            if action == "export" and self.command == "GET":
                v = saved.view()
                ev = v.get("events") or []
                over = (v.get("winner") is not None or str(v.get("phase", "")).endswith("over")
                        or (ev and ev[-1].get("type") == "game_over"))
                if not over and who != "admin":
                    return self._send(403, {"error": "export of a running game is admin only"})
                return self._send(200, {"events": ev}, text=False)
            return self._send(404, {"error": "not found"})
        return self._send(404, {"error": "not found"})

    def do_GET(self):
        self._route()

    def do_POST(self):
        self._route()


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    os.makedirs(args.data, exist_ok=True)
    STATE["folder"] = args.data
    STATE["bug"] = os.environ.get("FAKE_BUG", "")
    STATE["admin"] = secrets.token_hex(16)
    STATE["saved"] = None
    with open(os.path.join(args.data, "admin-token"), "w", encoding="utf-8") as handle:
        handle.write(STATE["admin"])
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
'''


# -- helpers ----------------------------------------------------------------------


def ev(number: int, kind: str, seat: int = 0, **data) -> dict:
    return {"no": number, "round": 1, "turn_no": 1, "seat": seat, "type": kind,
            "visible_to": None, "data": data}


def started(**over) -> dict:
    data = {"order": [0, 1], "owner": [0, 1], "armies": [5, 5], "names": ["a", "b"], "fingerprint": "fp"}
    data.update(over)
    return ev(1, "game_started", **data)


def placed_at(number: int, territory: int, armies: int, seat: int = 0) -> dict:
    return ev(number, "placed", seat, placements=[{"territory": territory, "armies": armies}])


def board(owner: list, armies: list) -> list[dict]:
    return [{"id": i, "owner": o, "armies": n} for i, (o, n) in enumerate(zip(owner, armies))]


def fake_argv(monkeypatch, tmp_path: Path) -> None:
    fake = tmp_path / "fake_server.py"
    fake.write_text(FAKE_SERVER_SRC, encoding="utf-8")
    monkeypatch.setattr(gate_crash, "server_argv",
                        lambda port, data_dir, host="127.0.0.1", python=None:
                        [sys.executable, str(fake), "--port", str(port), "--data", str(data_dir),
                         "--host", host])


# -- the checkers, fault injection ------------------------------------------------


def test_numbers_accepts_a_clean_run():
    check_numbers([ev(1, "game_started"), ev(2, "turn_started"), ev(3, "roll")])


def test_numbers_catches_a_gap():
    with pytest.raises(CheckError, match="gap or repetition"):
        check_numbers([ev(1, "game_started"), ev(3, "roll")])


def test_numbers_catches_a_repetition():
    with pytest.raises(CheckError, match="gap or repetition"):
        check_numbers([ev(1, "game_started"), ev(1, "roll")])


def test_numbers_catches_a_run_that_starts_later_than_one():
    with pytest.raises(CheckError, match="expected 1"):
        check_numbers([ev(2, "game_started")])


def test_numbers_catches_a_non_integer_number():
    with pytest.raises(CheckError, match="non-integer"):
        check_numbers([ev(1, "game_started"), {"no": "2", "type": "roll", "data": {}}])


def test_prefix_accepts_growth():
    before = [ev(1, "game_started"), ev(2, "turn_started")]
    after = before + [ev(3, "roll")]
    check_prefix(before, after)
    check_prefix(before, before)


def test_prefix_catches_lost_events():
    before = [ev(1, "game_started"), ev(2, "turn_started"), ev(3, "roll")]
    with pytest.raises(CheckError, match="shorter"):
        check_prefix(before, before[:2])


def test_prefix_catches_changed_events():
    before = [ev(1, "game_started"), ev(2, "turn_started")]
    after = [ev(1, "game_started", names=["a", "CHANGED"]), ev(2, "turn_started")]
    with pytest.raises(CheckError, match="changed across the kill"):
        check_prefix(before, after)


def test_armies_accepts_a_consistent_board():
    events = [started(), placed_at(2, 0, 3)]
    check_armies(events, board([0, 1], [8, 5]))


def test_armies_catch_vanished_armies():
    events = [started(), placed_at(2, 0, 3)]
    with pytest.raises(CheckError, match="armies appeared or vanished"):
        check_armies(events, board([0, 1], [7, 5]))


def test_armies_catch_appeared_armies():
    events = [started()]
    with pytest.raises(CheckError, match="armies appeared or vanished"):
        check_armies(events, board([0, 1], [6, 5]))


def test_armies_catch_owner_drift():
    events = [started()]
    with pytest.raises(CheckError, match="owner"):
        check_armies(events, board([1, 1], [5, 5]))


def test_armies_catch_an_eliminated_seat_that_still_owns():
    eliminated = ev(2, "eliminated")
    eliminated["data"] = {"seat": 1, "by": 0, "rank": 2}  # the seat is in the data, not on top
    events = [started(), eliminated]
    with pytest.raises(CheckError, match="eliminated seat 1 still owns"):
        check_armies(events, board([0, 1], [5, 5]))


def test_armies_catch_a_alive_seat_that_owns_nothing():
    events = [started(), ev(2, "black_death", seat=0, loss=5, territories=[[0, 5]], emptied=[0])]
    with pytest.raises(CheckError, match="alive seat 0 owns no territory"):
        check_armies(events, board([None, 1], [0, 5]))


def test_armies_total_mode():
    events = [started(armies={"0": 10, "1": 10}, owner=None), placed_at(2, 0, 2)]
    check_armies(events, [{"armies": 12}, {"armies": 10}])
    with pytest.raises(CheckError, match="add up to"):
        check_armies(events, [{"armies": 13}, {"armies": 10}])


def test_armies_reject_a_negative_board():
    events = [started()]
    with pytest.raises(CheckError, match="appeared or vanished"):
        check_armies(events, board([0, 1], [-1, 5]))


def test_roll_groups_reads_the_dice():
    events = [ev(1, "roll", **{"from": 0, "to": 1, "attack": [5, 3], "defend": [4],
                                "attack_loss": 1, "defend_loss": 1, "position": 7}),
              ev(2, "roll", **{"from": 1, "to": 2, "attack": [2], "defend": [6], "position": 12})]
    assert roll_groups(events) == [((5, 3), (4,), 7, 0), ((2,), (6,), 12, 0)]


def test_roll_groups_segments_at_dice_changed():
    events = [ev(1, "roll", **{"attack": [5], "defend": [4], "position": 0}),
              ev(2, "dice_changed", **{"fingerprint": "new"}),
              ev(3, "roll", **{"attack": [2], "defend": [6], "position": 0})]
    assert roll_groups(events) == [((5,), (4,), 0, 0), ((2,), (6,), 0, 1)]


def test_dice_catches_a_restarted_stream():
    stream = [((1, 2), (3,), 0, 0), ((4,), (5, 6), 4, 0), ((1, 2), (3,), 0, 0)]  # 0 after 4: a jump back
    with pytest.raises(CheckError, match="dice restarted"):
        check_dice(None, None, stream, stream[:2])


def test_dice_catches_a_restart_mid_window():
    stream = [((1, 2), (3,), 0, 0), ((4,), (5, 6), 4, 0), ((1, 2), (3,), 0, 0), ((4,), (5, 6), 5, 0)]
    fresh = stream[2:]  # the restart is inside the window
    with pytest.raises(CheckError, match="dice restarted"):
        check_dice(None, None, stream, fresh)


def test_dice_allows_a_continuation_and_one_coinciding_group():
    stream = [((1, 2), (3,), 0, 0), ((4,), (5, 6), 4, 0), ((7,), (8,), 9, 0)]
    check_dice(None, None, stream, stream[2:])  # a continuation, not a replay
    one = ((9, 9), (7,), None, 0)
    check_dice(None, None, [one], [one])  # one group, no position: not a signal


def test_dice_tolerates_a_store_fork():
    # a dice_changed copy restarts at 0 with a new key: not a crash, and the fingerprint may differ
    stream = [((1, 2), (3,), 4, 0), ((1, 2), (3,), 0, 1), ((4,), (5, 6), 5, 1)]
    check_dice("old", "new", stream, stream)
    check_dice("old", "new", stream, stream[1:])


def test_dice_falls_back_to_suffixes_without_positions():
    g1, g2, g3 = ((1, 2), (3,), None, 0), ((4,), (5, 6), None, 0), ((7,), (8,), None, 0)
    stream = [g1, g2, g3, g1, g2]  # the stream replays its start
    with pytest.raises(CheckError, match="dice restarted"):
        check_dice(None, None, stream, stream[2:])
    check_dice(None, None, stream, stream)  # nothing new since the start: not a signal


def test_dice_catches_a_changed_fingerprint():
    with pytest.raises(CheckError, match="fingerprint changed"):
        check_dice("aaa", "bbb", [], [])


def test_segment_accepts_a_conquest_window():
    before = [started(owner=[0, 1, 1], armies=[5, 5, 5], names=["a", "b"]), placed_at(2, 0, 2)]
    before.append(ev(3, "roll", **{"from": 0, "to": 1, "attack": [5], "defend": [4],
                                    "attack_loss": 1, "defend_loss": 1}))
    after = before + [ev(4, "conquered", seat=0, **{"from": 0, "to": 1, "armies": 3})]
    players = [{"seat": 0, "alive": True}, {"seat": 1, "alive": True}]
    check_armies_segment(before, after, board([0, 0, 1], [3, 7, 5]), players)


def test_segment_catches_a_broken_window():
    before = [started(owner=[0, 1, 1], armies=[5, 5, 5], names=["a", "b"])]
    after = before + [ev(2, "conquered", seat=0, **{"from": 0, "to": 1, "armies": 3})]
    players = [{"seat": 0, "alive": True}, {"seat": 1, "alive": True}]
    with pytest.raises(CheckError, match="invariants broken"):
        check_armies_segment(before, after, board([0, 0, 1], [3, 8, 5]), players)  # seat 1 gained 4, not 3


def test_segment_ignores_a_window_without_a_territory_board():
    before = [started(owner=None, armies={"0": 5, "1": 5})]
    after = before + [ev(2, "turn_started")]
    check_armies_segment(before, after, board([0, 1], [5, 5]), [])


# -- the crash runs, against the stand-in server ----------------------------------


def test_server_argv_is_the_real_server_command():
    argv = gate_crash.server_argv(1234, "/tmp/data")
    assert argv[1:] == ["-m", "pactbreaker.server", "--port", "1234", "--data", "/tmp/data",
                        "--host", "127.0.0.1"]


def test_a_game_survives_three_kills(monkeypatch, tmp_path):
    fake_argv(monkeypatch, tmp_path)
    result = run_campaign(3, ["greedy", "defender", "opportunist"], folder=str(tmp_path / "run"),
                          parallel=1, kill_delay=lambda: 0.05)
    assert result["errors"] == []
    assert result["ok"], result
    assert result["counted"] == 3
    assert all(record["ok"] and record["counted"] for record in result["records"])
    assert result["events_min"] is not None and result["events_max"] >= result["events_min"]


@pytest.mark.parametrize("bug", ["drop_last", "extra_army", "dice_reset", "fingerprint"])
def test_the_checker_catches_each_injected_bug(monkeypatch, tmp_path, bug):
    fake_argv(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_BUG", bug)
    result = run_campaign(3, ["greedy", "defender", "opportunist"], folder=str(tmp_path / "run"),
                          parallel=1, kill_delay=lambda: 0.2)
    assert not result["ok"]
    assert result["records"]
    assert any(not record["ok"] for record in result["records"])


def test_a_finished_game_is_checked_and_replaced(monkeypatch, tmp_path):
    # a short game finishes fast, so the worker must check it, count it as finished and make the next
    fake_argv(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_INTERVAL", "0.01")
    short = {"players": 2, "territories": 12, "regions": 3, "win_mode": "round_limit", "round_limit": 1}
    delays = itertools.cycle((0.05, 0.05, 0.8))  # now and then long enough to finish, on a busy computer too
    result = run_campaign(8, ["greedy", "defender"], folder=str(tmp_path / "run"), parallel=1,
                          kill_delay=lambda: next(delays), settings=short)
    assert result["errors"] == [], result["errors"]
    assert result["ok"], result
    assert result["counted"] >= 8
    assert result["finished_hits"] >= 1  # a kill landed on a game that was already over
    assert result["games_total"] >= 2  # the finished game was replaced by a new one


def test_check_game_over_accepts_a_real_finished_game():
    conf = settings_mod.make("standard", players=2, territories=12, regions=3,
                             win_mode="round_limit", round_limit=1)
    game = engine.Game.new(conf, worldgen.generate(conf), SecretDice.fresh(), ["a", "b"])
    play(game, {0: BOTS["greedy"](), 1: BOTS["greedy"]()})
    assert game.events[-1]["type"] == "dice_revealed"
    check_game_over(game.events)


def test_main_prints_a_verdict_and_exits_zero(monkeypatch, tmp_path, capsys):
    fake_argv(monkeypatch, tmp_path)
    code = gate_crash.main(["--kills", "1", "--bots", "greedy,defender", "--parallel", "1",
                            "--folder", str(tmp_path / "run")])
    out = capsys.readouterr().out
    assert code == 0
    assert "counted kills: 1 of 1 wanted" in out
    assert "kills that hit a finished game:" in out
    assert "games:" in out
    assert "events at a kill:" in out
    assert "PASS" in out


def test_main_rejects_bad_arguments():
    with pytest.raises(SystemExit):
        gate_crash.main(["--kills", "0"])
    with pytest.raises(SystemExit):
        gate_crash.main(["--bots", "notabot"])


# -- the real run, once server.py and store.py exist ------------------------------


def _real_modules_exist() -> bool:
    return all(importlib.util.find_spec(f"pactbreaker.{name}") is not None
               for name in ("server", "store", "engine"))


@pytest.mark.skipif(not _real_modules_exist(),
                    reason="server.py and store.py are not written yet; the stand-in covers the runs")
def test_the_real_server_survives_three_kills(tmp_path):
    result = run_campaign(3, ["greedy", "defender", "opportunist"], folder=str(tmp_path / "run"),
                          parallel=1, kill_delay=lambda: 0.2)
    assert result["ok"], result["errors"]
    assert result["counted"] >= 3


# -- the game-over check, pure over the event list --------------------------------


def _finished_game_events(key: bytes = bytes(range(32)), corrupt: str = "") -> list[dict]:
    """A small finished game: two rolls whose dice come from SecretDice(key, position), then the reveal."""
    fp = hashlib.sha256(key).hexdigest()
    dice = SecretDice(key, 0)
    pos1 = dice.position
    attack1 = sorted(dice.roll(3), reverse=True)
    defend1 = sorted(dice.roll(2), reverse=True)
    pos2 = dice.position
    attack2 = sorted(dice.roll(2), reverse=True)
    defend2 = sorted(dice.roll(1), reverse=True)
    if corrupt == "roll":
        attack1 = [1, 1, 1]  # not what the dice give at this position
    events = [
        started(fingerprint=fp),
        ev(2, "roll", **{"from": 0, "to": 1, "attack": attack1, "defend": defend1, "position": pos1}),
        ev(3, "roll", **{"from": 1, "to": 0, "attack": attack2, "defend": defend2, "position": pos2}),
        ev(4, "game_over", winner=0, ranking=[0, 1], reason="round limit"),
    ]
    revealed_key = key if corrupt != "key" else bytes(32)
    if corrupt == "no_reveal":
        events.append(ev(5, "game_over", winner=0, ranking=[0, 1], reason="again"))
    else:
        events.append(ev(5, "dice_revealed", key=revealed_key.hex(), fingerprint=fp))
    return events


def test_game_over_accepts_a_clean_finished_game():
    check_game_over(_finished_game_events())


def test_game_over_catches_a_key_that_does_not_fit():
    with pytest.raises(CheckError, match="does not fit the fingerprint"):
        check_game_over(_finished_game_events(corrupt="key"))


def test_game_over_catches_a_roll_the_dice_do_not_give():
    with pytest.raises(CheckError, match="not what the dice give"):
        check_game_over(_finished_game_events(corrupt="roll"))


def test_game_over_catches_a_game_that_does_not_end_on_the_reveal():
    with pytest.raises(CheckError, match="must end on dice_revealed"):
        check_game_over(_finished_game_events(corrupt="no_reveal"))


def test_game_over_catches_an_empty_event_list():
    with pytest.raises(CheckError, match="no events"):
        check_game_over([])