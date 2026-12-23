"""Mistakes found by the second reader of runner.py, store.py and watch.py; all are fixed, these tests keep it so."""

from __future__ import annotations

import inspect
import json
import secrets
import sqlite3
import sys
import threading
import time
import types
import urllib.error
import urllib.request

import pytest
from hypothesis import given, settings as hypothesis_settings
from hypothesis import strategies as st

import pactbreaker.runner as rmod
from pactbreaker import settings as settings_module, watch, worldmap
from pactbreaker.bots import BOTS as REAL_BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import GameState, Phase, Player, Region, RuleError, Settings, Territory, Turn, WorldMap
from pactbreaker.runner import Runner
from pactbreaker.store import SaveError, Store


# -- fakes (same shape as tests/test_runner.py) --------------------------------


def ring_world() -> WorldMap:
    return WorldMap(
        name="test ring",
        territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
        regions=(Region(0, "north", 1), Region(1, "south", 1)),
        edges=((0, 1), (1, 2), (2, 3), (3, 0)),
    )


class FakeDice:
    def fingerprint(self) -> str:
        return "f" * 64


class FakeGame:
    def __init__(self, seats: int = 2, max_rounds: int = 3):
        self.state = GameState(
            settings=Settings(),
            world=ring_world(),
            players=[Player(seat=i, name=f"P{i}") for i in range(seats)],
            order=list(range(seats)),
            owner=[i % seats for i in range(4)],
            armies=[2] * 4,
            turn=Turn(seat=0),
        )
        self.dice = FakeDice()
        self.events: list[dict] = []
        self.actions: list[tuple[int, dict]] = []
        self.fallbacks: list[tuple[int, str]] = []
        self.max_rounds = max_rounds
        self.replies: list[dict] = []
        self._next_reply_id = 1

    def awaiting(self) -> list[dict]:
        if self.state.phase == Phase.OVER:
            return []
        if self.replies:
            return [dict(r) for r in self.replies]
        return [{"seat": self.state.turn.seat, "kind": "turn"}]

    def act(self, seat: int, action: dict) -> list[dict]:
        etype = action.get("type", "unknown")
        if etype in ("reply", "answer"):
            entry = next((r for r in self.replies if r.get("id") == action.get("id")), None)
            if entry is None or entry["seat"] != seat:
                raise RuleError("no", "no such open talk for this seat")
            self.actions.append((seat, dict(action)))
            self.replies.remove(entry)
            if not self.replies:
                self._advance()
            return [self._event(seat, etype, dict(action))]
        if seat != self.state.turn.seat:
            raise RuleError("not_your_turn", f"seat {seat} is not the active player")
        if etype == "forbidden":
            raise RuleError("no", "forbidden action")
        self.actions.append((seat, dict(action)))
        ev = self._event(seat, etype, dict(action))
        if etype in ("message", "offer"):
            talk = "reply" if etype == "message" else "answer"
            to = action.get("to")
            targets = [s for s in self.state.alive() if s != seat] if to == "all" else [int(to)]
            for t in targets:
                self.replies.append({"seat": t, "kind": talk, "id": self._next_reply_id, "from": seat})
                self._next_reply_id += 1
        elif etype == "end_turn":
            self._advance()
        return [ev]

    def fallback(self, seat: int, reason: str) -> list[dict]:
        self.fallbacks.append((seat, reason))
        self.replies = []
        ev = self._event(seat, "fallback", {"seat": seat, "reason": reason})
        self._advance()
        return [ev]

    def _event(self, seat: int, etype: str, data: dict) -> dict:
        ev = {"no": len(self.events) + 1, "round": self.state.round, "turn_no": self.state.turn_no,
              "seat": seat, "type": etype, "visible_to": None, "data": data}
        self.events.append(ev)
        return ev

    def _advance(self) -> None:
        s = self.state
        s.turn_no += 1
        if s.turn_no % len(s.order) == 0:
            s.round += 1
            if s.round > self.max_rounds:
                s.phase = Phase.OVER
        s.turn.seat = s.order[s.turn_no % len(s.order)]


class FakeStore:
    def __init__(self):
        self.appends: list[tuple[str, int, int]] = []

    def append(self, game_id, game, events) -> None:
        self.appends.append((game_id, len(game.events), len(events)))


class QuickBot:
    queue: list[dict] = []

    def act(self, game, seat: int) -> dict:
        if self.queue:
            return self.queue.pop(0)
        for e in game.awaiting():
            if int(e["seat"]) == seat and e.get("kind") in ("reply", "answer"):
                return {"type": e["kind"], "id": e["id"], "text": "ok"}
        return {"type": "end_turn"}


class EndTurnSeat:
    def __init__(self, model, settings, personality=None, time_limit=600):
        pass

    def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
        return [{"type": "end_turn"}]


_bots_mod = types.ModuleType("pactbreaker.bots")
_bots_mod.BOTS = {}
_llm_seat_mod = types.ModuleType("pactbreaker.llm.seat")
_llm_seat_mod.LlmSeat = None


@pytest.fixture()
def fake_modules(monkeypatch):
    monkeypatch.setitem(sys.modules, "pactbreaker.bots", _bots_mod)
    monkeypatch.setitem(sys.modules, "pactbreaker.llm.seat", _llm_seat_mod)
    _bots_mod.BOTS.clear()
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    _llm_seat_mod.LlmSeat = EndTurnSeat
    yield


def wait_for(fn, timeout: float = 2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    return fn()


def make_runner(game, seats, store=None, publish=None, sleep=None) -> Runner:
    return Runner(game, seats, store, "g1", publish=publish,
                  sleep=sleep or (lambda seconds: None))


def real_game(players=4):
    return Game.new(settings_module.make("standard", players=players),
                    worldmap.small_map(), SecretDice(secrets.token_bytes(32)), list("ABCD")[:players])


# -- CONTRACTS.md signatures ----------------------------------------------------


def test_runner_signatures_match_contracts():
    assert list(inspect.signature(Runner.__init__).parameters)[:7] == [
        "self", "game", "seats", "store", "game_id", "publish", "sleep"]
    assert list(inspect.signature(Runner.start).parameters) == ["self"]
    assert list(inspect.signature(Runner.stop).parameters) == ["self"]
    assert list(inspect.signature(Runner.pause).parameters) == ["self", "on"]
    assert list(inspect.signature(Runner.submit).parameters) == ["self", "seat", "action", "number"]
    assert list(inspect.signature(Runner.replace).parameters) == ["self", "seat", "spec"]
    assert list(inspect.signature(Runner.status).parameters) == ["self"]
    assert inspect.signature(Runner.__init__).parameters["publish"].default is None


def test_store_signatures_match_contracts():
    assert list(inspect.signature(Store.__init__).parameters) == ["self", "path"]
    assert list(inspect.signature(Store.create).parameters) == ["self", "game", "dice", "meta"]
    assert list(inspect.signature(Store.append).parameters) == ["self", "game_id", "game", "new_events"]
    assert list(inspect.signature(Store.load).parameters) == ["self", "game_id"]
    assert list(inspect.signature(Store.fork).parameters) == ["self", "game_id", "event_no"]
    assert list(inspect.signature(Store.add_thoughts).parameters) == ["self", "game_id", "thoughts"]
    assert list(inspect.signature(Store.thoughts).parameters) == ["self", "game_id"]
    assert list(inspect.signature(Store.list).parameters) == ["self"]
    assert list(inspect.signature(Store.delete).parameters) == ["self", "game_id"]
    assert list(inspect.signature(Store.export).parameters) == ["self", "game_id"]
    assert list(inspect.signature(Store.import_).parameters) == ["self", "data"]
    assert "changes" in inspect.signature(Store.set_meta).parameters


def test_watch_signatures_match_contracts():
    assert list(inspect.signature(watch.serve).parameters) == ["show", "host", "port"]
    assert list(inspect.signature(watch.main).parameters) == ["argv"]
    assert list(inspect.signature(watch.Log.publish).parameters) == ["self", "kind", "data"]
    assert list(inspect.signature(watch.Log.since).parameters) == ["self", "revision"]
    assert list(inspect.signature(watch.Log.restore).parameters) == ["self", "records", "events", "thoughts"]
    assert list(inspect.signature(watch.Replay.data).parameters) == ["self", "revision"]


# -- behaviour that is already correct ------------------------------------------


def test_pause_during_a_running_turn_finishes_that_turn(fake_modules):
    entered, release = threading.Event(), threading.Event()

    class TwoTurnSeat:
        calls = 0

        def __init__(self, *args, **kwargs):
            pass

        def decide(self, game, seat, waiting, **kwargs):
            TwoTurnSeat.calls += 1
            if TwoTurnSeat.calls == 1:
                entered.set()
                release.wait(2)
                return [{"type": "attack", "from": 0, "to": 1}]
            return [{"type": "end_turn"}]

    TwoTurnSeat.calls = 0
    _llm_seat_mod.LlmSeat = TwoTurnSeat
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "person"}])
    r.start()
    assert entered.wait(2)
    r.pause(True)
    release.set()
    assert wait_for(lambda: r.status()["state"] == "paused")
    assert [a.get("type") for seat, a in game.actions if seat == 0] == ["attack", "end_turn"]
    r.pause(False)
    assert wait_for(lambda: r.status()["state"] in ("waiting", "over"))
    r.stop()


def test_submit_stale_number_changes_nothing(fake_modules):
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    with pytest.raises(RuleError) as excinfo:
        r.submit(0, {"type": "end_turn"}, 5)
    assert excinfo.value.code == "stale"
    assert game.actions == [] and game.events == []


@hypothesis_settings(max_examples=12)
@given(offset=st.integers(-3, 3))
def test_submit_number_offset_contract(offset: int):
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}])
    number = len(game.events) + offset
    if offset == 0:
        assert len(r.submit(0, {"type": "end_turn"}, number)) == 1
    else:
        with pytest.raises(RuleError) as excinfo:
            r.submit(0, {"type": "end_turn"}, number)
        assert excinfo.value.code == "stale"
        assert game.actions == []


def test_person_reply_timeout_falls_back(fake_modules):
    game = FakeGame(seats=1, max_rounds=1)
    game.replies = [{"seat": 0, "kind": "reply", "id": 3}]
    r = make_runner(game, [{"kind": "person", "reply_limit": 0.1}])
    r.start()
    assert wait_for(lambda: game.fallbacks)
    assert game.fallbacks[0] == (0, "time ran out")
    r.stop()


def test_replace_waiting_person_wakes_runner(fake_modules):
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.replace(0, {"kind": "bot", "bot": "quick"})
    assert wait_for(lambda: r.status()["state"] == "over")
    assert [seat for seat, _ in game.actions] == [0, 1]
    assert r.counted is False
    r.stop()


def test_store_real_game_round_trip_and_fork(tmp_path):
    store = Store(tmp_path / "s.db")
    game = real_game()
    gid = store.create(game, game.dice, {"counted": True})
    seat = game.awaiting()[0]["seat"]
    before = len(game.events)
    game.act(seat, REAL_BOTS["greedy"](seed=0).act(game, seat))
    store.append(gid, game, game.events[before:])
    loaded, meta = store.load(gid)
    assert loaded.events == game.events and meta["counted"] is True
    imported_id = store.import_(store.export(gid))
    assert store.load(imported_id)[1]["counted"] is False
    forked_id = store.fork(gid, len(game.events))
    forked, fork_meta = store.load(forked_id)
    assert fork_meta["counted"] is False
    assert forked.events[0]["type"] == "dice_changed"
    assert forked.dice.fingerprint() != game.dice.fingerprint()


def test_watch_log_grows_a_record_and_since_copies_it():
    log = watch.Log()
    log.publish("thinking", {"seat": 0, "turn_no": 1, "text": "I "})
    first = log.since(-1)
    log.publish("thinking", {"seat": 0, "turn_no": 1, "text": "wait."})
    assert [r["text"] for r in first["records"]] == ["I "]
    assert [r["text"] for r in log.since(-1)["records"]] == ["I wait."]
    assert log.since(log.revision)["records"] == []


def test_watch_server_on_port_zero_is_read_only(tmp_path):
    config = {"settings": {"territories": 12, "regions": 3},
              "seats": [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "greedy"}]}
    show = watch.Show(config, tmp_path)
    server = watch.serve(show, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(url + "/", timeout=2) as answer:
            assert b"<title>Pactbreaker</title>" in answer.read()
        with urllib.request.urlopen(url + "/data?after=-1", timeout=2) as answer:
            data = json.load(answer)
        assert "dice_revealed" not in json.dumps(data["records"])
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(url + "/data?after=x", timeout=2)
        assert excinfo.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        show.runner.stop()


# -- proven mistakes: pause / submit --------------------------------------------


def test_pause_before_start_does_not_act(fake_modules):
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}] * 2)
    r.pause(True)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "paused")
    assert game.actions == []
    r.stop()


def test_submit_while_paused_is_refused(fake_modules):
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    r.pause(True)
    # finishing the running turn while pausing is allowed (see test above)
    r.submit(0, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: r.status()["state"] == "paused")
    with pytest.raises(RuleError):
        r.submit(1, {"type": "end_turn"}, len(game.events))
    assert [seat for seat, _ in game.actions] == [0]
    r.pause(False)
    r.stop()


def test_submit_after_stop_is_refused(fake_modules):
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.stop()
    assert not r._thread.is_alive()
    with pytest.raises(RuleError):
        r.submit(0, {"type": "end_turn"}, len(game.events))
    assert game.actions == []


def test_pause_again_while_paused_stays_paused(fake_modules):
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.pause(True)
    r.submit(0, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: r.status()["state"] == "paused")
    r.pause(True)
    time.sleep(0.05)
    assert r.status()["state"] == "paused"
    r.stop()


# -- proven mistakes: replace ----------------------------------------------------


def test_replace_resets_stats_for_new_occupant(fake_modules):
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: game.actions)
    assert r.stats[0]["questions"] >= 1
    r.replace(0, {"kind": "bot", "bot": "quick"})
    assert r.stats[0] == {"questions": 0, "retries": 0, "seconds": 0.0}
    assert wait_for(lambda: r.status()["state"] == "over")
    r.stop()


def test_replace_rejects_out_of_range_seat(fake_modules):
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    before = [dict(s) for s in r._seats]
    with pytest.raises((RuleError, ValueError)):
        r.replace(99, {"kind": "bot", "bot": "quick"})
    with pytest.raises((RuleError, ValueError)):
        r.replace(-1, {"kind": "bot", "bot": "quick"})
    assert r._seats == before and r.counted is True


# -- proven mistakes: start / stop ----------------------------------------------


def test_concurrent_start_creates_only_one_runner_thread(fake_modules, monkeypatch):
    real_thread = threading.Thread
    block_first, bot_entered, bot_release = threading.Event(), threading.Event(), threading.Event()
    created: list[threading.Thread] = []

    class WrappedThread(real_thread):
        def start(self):
            if self.name.startswith("runner-"):
                created.append(self)
                if len(created) == 1:
                    block_first.wait(2)
            return super().start()

    monkeypatch.setattr(rmod, "threading", types.SimpleNamespace(
        Thread=WrappedThread, Condition=threading.Condition, RLock=threading.RLock))
    bot_calls: list[int] = []

    class SlowBot:
        def act(self, game, seat):
            bot_calls.append(seat)
            if len(bot_calls) == 1:
                bot_entered.set()
            bot_release.wait(2)
            return {"type": "end_turn"}

    _bots_mod.BOTS["slow"] = SlowBot
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "slow"}] * 2)
    t1 = real_thread(target=r.start)
    t1.start()
    # first start() is blocked inside Thread.start(), before it returns;
    # a second start() must still see that a thread is starting
    deadline = time.monotonic() + 2
    while not created and time.monotonic() < deadline:
        time.sleep(0.005)
    assert created
    t2 = real_thread(target=r.start)
    t2.start()
    t2.join(2)
    block_first.set()
    t1.join(2)
    assert bot_entered.wait(2)
    time.sleep(0.2)  # a second runner thread would ask for seat 0 again here
    bot_release.set()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert bot_calls == [0, 1]
    assert game.actions == [(0, {"type": "end_turn"}), (1, {"type": "end_turn"})]
    assert game.fallbacks == []
    for thread in created:
        thread.join(2)


def test_start_after_stop_while_thread_alive_restarts(fake_modules, monkeypatch):
    monkeypatch.setattr(rmod, "STOP_JOIN_SECONDS", 0.1)
    entered, release = threading.Event(), threading.Event()

    class SlowSeat:
        def __init__(self, *args, **kwargs):
            pass

        def decide(self, game, seat, waiting, **kwargs):
            entered.set()
            release.wait(2)
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = SlowSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert entered.wait(2)
    r.stop()
    assert r._thread.is_alive()  # stop() timed out on the busy decide()
    r.start()
    release.set()
    r._thread.join(2)
    assert wait_for(lambda: game.actions)
    assert game.actions == [(0, {"type": "end_turn"})]
    assert wait_for(lambda: r.status()["state"] == "over")
    r.stop()


def test_restart_after_stop_gives_seat_a_fresh_spin_budget(fake_modules, monkeypatch):
    monkeypatch.setattr(rmod, "STOP_JOIN_SECONDS", 0.1)
    entered, release = threading.Event(), threading.Event()
    calls = 0

    class SlowSeat:
        def __init__(self, *args, **kwargs):
            pass

        def decide(self, game, seat, waiting, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                release.wait(2)
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = SlowSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert entered.wait(2)
    r.stop()
    release.set()
    r._thread.join(2)
    assert not r._thread.is_alive()
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert calls == 2  # the restarted runner asks again instead of falling back
    assert game.actions == [(0, {"type": "end_turn"})]
    assert game.fallbacks == []
    r.stop()


# -- proven mistakes: store export / fork ---------------------------------------


def _played_store(tmp_path):
    store = Store(tmp_path / "s.db")
    game = real_game()
    gid = store.create(game, game.dice, {"counted": True})
    seat = game.awaiting()[0]["seat"]
    before = len(game.events)
    game.act(seat, REAL_BOTS["greedy"](seed=0).act(game, seat))
    store.append(gid, game, game.events[before:])
    return store, gid, game


def _corrupt_latest_snapshot(tmp_path, gid, game):
    conn = sqlite3.connect(tmp_path / "s.db")
    try:
        conn.execute("UPDATE snapshots SET state = ? WHERE game_id = ? AND event_no = ?",
                     ('{"totally": "wrong"}', gid, len(game.events)))
        conn.commit()
    finally:
        conn.close()


def test_export_refuses_damaged_snapshot_that_load_refuses(tmp_path):
    store, gid, game = _played_store(tmp_path)
    _corrupt_latest_snapshot(tmp_path, gid, game)
    with pytest.raises(SaveError):
        store.load(gid)
    with pytest.raises(SaveError):
        store.export(gid)


def test_fork_refuses_damaged_snapshot(tmp_path):
    store, gid, game = _played_store(tmp_path)
    _corrupt_latest_snapshot(tmp_path, gid, game)
    with pytest.raises(SaveError):
        store.fork(gid, len(game.events))


# -- proven mistakes: watch board ----------------------------------------------


def _bot_show(tmp_path):
    config = {"settings": {"territories": 12, "regions": 3},
              "seats": [{"name": "Ann", "bot": "faker"}, {"name": "Bob", "bot": "greedy"}]}
    return watch.Show(config, tmp_path)


def test_watch_board_does_not_expose_last_error(tmp_path):
    show = _bot_show(tmp_path)
    show.runner.last_error = "SECRET-MARKER http://secret-server/v1 key=abc"
    assert "SECRET-MARKER" not in json.dumps(show.board())
    show.runner.stop()


def test_watch_board_returns_copies_of_stats(tmp_path):
    show = _bot_show(tmp_path)
    board = show.board()
    board["stats"][0]["questions"] = 999
    assert show.runner.stats[0]["questions"] == 0
    show.runner.stop()

def test_runner_public_attributes_exist(fake_modules):
    r = make_runner(FakeGame(seats=2), [{"kind": "person"}, {"kind": "bot", "bot": "quick"}])
    assert isinstance(r.thoughts, list) and r.thoughts == []
    assert r.stats == [{"questions": 0, "retries": 0, "seconds": 0.0}] * 2
    assert r.counted is True and r.last_error is None
    assert r.status()["state"] in {"running", "pausing", "paused", "stopped", "offline", "waiting", "error", "over"}


def test_pause_between_two_steps_of_a_turn_waits_for_the_turn_to_end(fake_modules):
    """The turn has begun but no step runs at this moment: the pause still belongs after the turn."""
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}] * 2)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.pause(True)
    assert r._pause_turn_no == game.state.turn_no
    r.submit(0, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: r.status()["state"] == "paused")
    r.stop()


def test_restart_while_the_old_thread_thinks_does_not_share_the_player(fake_modules, monkeypatch):
    monkeypatch.setattr(rmod, "STOP_JOIN_SECONDS", 0.05)
    entered, release = threading.Event(), threading.Event()
    made: list[object] = []

    class SlowBot:
        def __init__(self, *args, **kwargs):
            made.append(self)

        def act(self, game, seat):
            if len(made) == 1:
                entered.set()
                release.wait(2)
            return {"type": "end_turn"}

    _bots_mod.BOTS["slow"] = SlowBot
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "slow"}])
    r.start()
    assert entered.wait(2)
    r.stop()
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    release.set()
    assert len(made) == 2
    assert len(game.actions) == 1
    r.stop()
