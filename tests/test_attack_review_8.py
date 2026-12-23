"""Attack review round 8 (gate A6): second reader over the last two commits and over
estimate.py, victory.py and plague.py.

Method as before: prove every suspicion by playing through the real code and mark it
``pytest.mark.xfail(strict=True)``; what could not be proved is in
docs/ATTACK-REVIEW-8.md, not here. No test takes more than about 3 s, and the only
ports used are port 0 (the system hands out the real port).
"""
from __future__ import annotations

import dataclasses
import http.client
import json
import os
import select
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from hypothesis import given, settings as hypo_settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).parent))
from helpers import Recorder, make_state  # noqa: E402

import pactbreaker.runner as rmod  # noqa: E402
from pactbreaker import estimate, pacts, plague, victory  # noqa: E402
from pactbreaker.dice import ScriptedDice  # noqa: E402
from pactbreaker.llm.connect import Offline  # noqa: E402
from pactbreaker.model import (  # noqa: E402
    GameState,
    Pact,
    Phase,
    Player,
    Region,
    RuleError,
    Settings,
    Territory,
    Turn,
    WorldMap,
)
from pactbreaker.runner import Runner  # noqa: E402
from pactbreaker.server import GameRecord, GameServer  # noqa: E402


# ---------------------------------------------------------------------------
# runner fakes (same shape as tests/test_runner.py, kept local so this file stands alone)
# ---------------------------------------------------------------------------

def ring_world() -> WorldMap:
    return WorldMap(
        name="test ring",
        territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
        regions=(Region(0, "north", 1), Region(1, "south", 1)),
        edges=((0, 1), (1, 2), (2, 3), (3, 0)),
    )


class FakeGame:
    """Accepts any action from the active seat; end_turn hands the turn on."""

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
        self.events: list[dict] = []
        self.actions: list[tuple[int, dict]] = []
        self.fallbacks: list[tuple[int, str]] = []
        self.max_rounds = max_rounds
        self.replies: list[dict] = []

    def awaiting(self) -> list[dict]:
        if self.state.phase == Phase.OVER:
            return []
        if self.replies:
            return [dict(r) for r in self.replies]
        return [{"seat": self.state.turn.seat, "kind": "turn"}]

    def act(self, seat: int, action: dict) -> list[dict]:
        if seat != self.state.turn.seat:
            raise RuleError("not_your_turn", f"seat {seat} is not the active player")
        self.actions.append((seat, dict(action)))
        if action.get("type") == "end_turn":
            self._advance()
        return [self._event(seat, action.get("type", "unknown"), dict(action))]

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


class FailFirstStore:
    def __init__(self):
        self.appends = 0

    def append(self, game_id, game, events) -> None:
        self.appends += 1
        if self.appends == 1:
            raise OSError("disk gone")


class QuickBot:
    def act(self, game, seat: int) -> dict:
        return {"type": "end_turn"}


_bots_mod = types.ModuleType("pactbreaker.bots")
_bots_mod.BOTS = {}
_llm_seat_mod = types.ModuleType("pactbreaker.llm.seat")
_llm_seat_mod.LlmSeat = None


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    monkeypatch.setitem(sys.modules, "pactbreaker.bots", _bots_mod)
    monkeypatch.setitem(sys.modules, "pactbreaker.llm.seat", _llm_seat_mod)


def wait_for(fn, timeout: float = 3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    return fn()


def make_runner(game, seats, store=None, publish=None) -> Runner:
    return Runner(game, seats, store, "g1", publish=publish, sleep=lambda s: None)


# ---------------------------------------------------------------------------
# Runner status: before start, after stop, during an outage with a failed save
# ---------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="status() before start() says 'running' with seat None")
def test_status_before_start_is_not_running():
    r = make_runner(FakeGame(seats=2), [{"kind": "person", "name": "Ann"}] * 2)
    assert r.status()["state"] != "running"


@pytest.mark.xfail(strict=True, reason="after stop() the thread is dead but status() still says 'waiting'")
def test_status_after_stop_is_not_waiting_or_running():
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person", "name": "Ann"}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    r.stop()
    assert not r._thread.is_alive()
    assert r.status()["state"] not in ("running", "waiting", "offline")


@pytest.mark.xfail(
    strict=True,
    reason="Offline + a failing _save([]) in the Offline handler becomes 'error' instead of an offline retry",
)
def test_offline_with_failing_save_retries_instead_of_error(monkeypatch):
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    class FlakySeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            FlakySeat.calls += 1
            if FlakySeat.calls == 1:
                raise Offline("connection refused")
            return [{"type": "end_turn"}]

    FlakySeat.calls = 0
    _llm_seat_mod.LlmSeat = FlakySeat
    _bots_mod.BOTS["quick"] = QuickBot
    store = FailFirstStore()  # the first append is the Offline handler's _save([]); later saves work
    r = make_runner(FakeGame(seats=2, max_rounds=1),
                    [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "quick"}], store=store)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over", timeout=1.5)
    assert FlakySeat.calls == 2
    r.stop()


def test_bot_error_fallback_reason_is_fixed_and_public():
    class BadBot:
        def act(self, game, seat: int) -> dict:
            raise RuntimeError("reserved armies on territory 3, stake 6")

    _bots_mod.BOTS["bad"] = BadBot
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "bad"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert game.fallbacks == [(0, "bot error")]  # the exception text stays out of the public event
    r.stop()


def test_pause_during_person_wait_still_allows_the_turn_to_finish():
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person", "name": "Ann"}, {"kind": "bot", "bot": "quick"}])
    _bots_mod.BOTS["quick"] = QuickBot
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    r.pause(True)
    assert r.status()["state"] == "pausing"
    events = r.submit(0, {"type": "end_turn"}, len(game.events))
    assert len(events) == 1
    assert wait_for(lambda: r.status()["state"] == "paused")
    r.pause(False)
    assert wait_for(lambda: r.status()["state"] == "over")
    r.stop()


# ---------------------------------------------------------------------------
# estimate.py
# ---------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="players 6 -> 7 with final_plague_round=1 shortens every bound")
def test_more_players_never_shorter_with_early_final_plague():
    base = Settings(final_plague_round=1)
    six = estimate.decisions(dataclasses.replace(base, players=6))
    seven = estimate.decisions(dataclasses.replace(base, players=7))
    assert all(new >= old for new, old in zip(seven, six))


@pytest.mark.xfail(strict=True, reason="territory_divisor=0 raises ZeroDivisionError, not ValueError")
def test_estimate_territory_divisor_zero_is_a_value_error():
    with pytest.raises(ValueError):
        estimate.decisions(Settings(final_plague_round=5, territory_divisor=0))


@pytest.mark.xfail(strict=True, reason="measured seconds None raises TypeError, not ValueError like the other bad seconds")
def test_duration_measured_seconds_none_is_a_value_error():
    with pytest.raises(ValueError):
        estimate.duration(Settings(), [{"seconds": 1}], measured={"seconds": None})


@pytest.mark.xfail(strict=True, reason="a non-dict seat raises AttributeError, not ValueError")
def test_duration_non_dict_seat_is_a_value_error():
    with pytest.raises(ValueError):
        estimate.duration(Settings(), [None])


@hypo_settings(max_examples=30, deadline=2000)
@given(
    players=st.integers(2, 6),
    territories=st.integers(12, 60),
    messages=st.integers(0, 6),
    final_plague_round=st.sampled_from([0, 1, 2, 5, 30]),
)
def test_estimate_bounds_ordered_for_every_win_mode(players, territories, messages, final_plague_round):
    for win_mode, extra in (
        ("last_standing", {}),
        ("domination", {"domination_share": 0.6}),
        ("round_limit", {"round_limit": 7}),
    ):
        s = dataclasses.replace(Settings(win_mode=win_mode, final_plague_round=final_plague_round), players=players,
                                territories=territories, messages_per_turn=messages, **extra)
        low, expected, high = estimate.decisions(s)
        assert 0 < low <= expected <= high


def test_estimate_more_players_and_land_never_shorter_within_checked_ranges():
    for final_plague_round in (0, 1, 2, 5, 30):
        prev = None
        for players in range(2, 7):
            cur = estimate.decisions(Settings(final_plague_round=final_plague_round, players=players))
            if prev is not None:
                assert all(c >= p for c, p in zip(cur, prev))
            prev = cur
        prev = None
        for territories in range(12, 61):
            cur = estimate.decisions(Settings(final_plague_round=final_plague_round, territories=territories))
            if prev is not None:
                assert all(c >= p for c, p in zip(cur, prev))
            prev = cur


def test_estimate_final_plague_caps_but_never_breaks_ordering():
    s = Settings(final_plague_round=1, win_mode="round_limit", round_limit=100)
    low, expected, high = estimate.decisions(s)
    assert low <= expected <= high
    assert expected < estimate.decisions(Settings(win_mode="round_limit", round_limit=100))[1]


# ---------------------------------------------------------------------------
# victory.py and plague.py
# ---------------------------------------------------------------------------

def _three_player_state(owners, **settings):
    return make_state(owners, seats=3, settings=Settings(**settings))


def test_eliminate_many_all_die_tie_goes_to_lowest_seat():
    state = _three_player_state([None] * 12)
    recorder = Recorder()
    victory.eliminate_many(state, {0: (2, 4), 1: (2, 4), 2: (2, 4)}, recorder)
    assert state.alive() == [0]
    assert [p.rank for p in state.players] == [1, 2, 3]


def test_round_limit_tie_continues_and_final_plague_all_die_picks_best_before_hit():
    state = _three_player_state([0] * 4 + [1] * 4 + [2] * 4, win_mode="round_limit", round_limit=1)
    state.round = 1
    assert victory.check_end(state, Recorder(), True) is False  # exact tie: extra rounds, not a winner
    # Final Plague empties everyone; before the hit seat 1 held most land.
    state.owner = [None] * 12
    state.armies = [0] * 12
    victory.eliminate_many(state, {0: (4, 8), 1: (5, 8), 2: (4, 9)}, Recorder())
    assert state.alive() == [1]
    assert state.players[1].rank == 1
    assert victory.check_end(state, Recorder(), False) is True
    assert state.winner == 1


def test_plague_end_turn_in_final_round_counts_idle_but_takes_no_loss():
    state = _three_player_state([0] * 4 + [1] * 4 + [2] * 4, final_plague_round=2, idle_turns=2, plague_first=2)
    state.round = 2
    state.turn.seat = 0
    state.players[0].idle_streak = 1
    recorder = Recorder()
    plague.end_turn(state, 0, ScriptedDice(picks=[0] * 10), recorder)
    assert state.players[0].idle_streak == 2
    assert state.players[0].plague_level == 0
    assert state.armies[:4] == [2, 2, 2, 2]
    assert recorder.events == []


def test_final_plague_takes_max_of_final_and_own_loss_and_levels_only_own_plague():
    state = _three_player_state([0] * 4 + [1] * 4 + [2] * 4, final_plague_round=2, idle_turns=2,
                                plague_first=2, plague_growth=2)
    state.round = 3  # final loss = 2 * 2**(3-2) = 4
    state.players[0].idle_streak = 2
    state.players[0].plague_level = 2  # own would-be loss = 2 * 2**2 = 8
    state.players[2].idle_streak = 2  # own would-be loss = 2, final loss wins
    recorder = Recorder()
    plague.final_plague(state, ScriptedDice(picks=[0] * 100), recorder)
    losses = recorder.events[0]["data"]["losses"]
    assert losses == {0: 8, 1: 4, 2: 4}
    assert [p.plague_level for p in state.players] == [3, 0, 1]


def test_player_knocked_out_by_black_death_on_own_turn_empties_territory():
    state = _three_player_state([0] * 4 + [1] * 4 + [2] * 4, idle_turns=1, plague_first=2, plague_growth=2)
    state.turn.seat = 0
    state.armies[0] = 1
    state.players[0].plague_level = 5  # next loss 64, far more than seat 0 holds
    recorder = Recorder()
    plague.end_turn(state, 0, ScriptedDice(picks=[0] * 20), recorder)
    assert recorder.events[0]["type"] == "black_death"
    assert state.owner[0] is None and state.armies[0] == 0
    assert 0 not in state.owned(0)


def test_pact_new_id_stays_unique_with_old_style_ids():
    state = make_state([0] * 4 + [1] * 4 + [2] * 4, seats=3)
    for pid, secret in [(0, False), (1, True), (2, False), (5, True), (6, False)]:
        state.pacts.append(Pact(id=pid, a=0, b=1, terms={"kind": "ceasefire", "rounds": 2, "secret": secret},
                                signed_round=1, last_round=3, status="ended"))
    taken = {p.id for p in state.pacts}
    for secret in (False, True):
        for a, b in ((0, 1), (0, 2), (1, 2)):
            new_id = pacts._new_id(state, a, b, secret)
            assert new_id not in taken
            assert (new_id % 2 == 0) == (not secret)


# ---------------------------------------------------------------------------
# server: GameRecord.over() and the _stream backlog
# ---------------------------------------------------------------------------

def test_game_record_over_requires_phase_and_published_watermark():
    record = object.__new__(GameRecord)
    state = GameState(Settings(), WorldMap("w", (Territory(0, "T0", 0, 0.0, 0.0),),
                                           (Region(0, "R", 1),), ()), [Player(0, "A")], [0], [0], [1],
                      Turn(seat=0), phase=Phase.OVER)
    game = types.SimpleNamespace(state=state, events=[{"no": 1}, {"no": 2}])
    record.game = game
    record.hub = types.SimpleNamespace(last_event_no=1)
    assert record.over() is False
    record.hub.last_event_no = 2
    assert record.over() is True
    state.phase = Phase.REINFORCE
    assert record.over() is False


def _start_server(data_dir: str):
    httpd = GameServer(("127.0.0.1", 0), data_dir)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return httpd, thread, httpd.server_address[1], open(os.path.join(data_dir, "admin-token")).read().strip()


def _stop_server(httpd, thread):
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=3)


class _Client:
    def __init__(self, port: int):
        self.port = port

    def req(self, method, path, body=None, token=None, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        payload, status = resp.read(), resp.status
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload


def _sse(port: int, path: str, token=None):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
    if token:
        request += f"Authorization: Bearer {token}\r\n"
    sock.sendall(request.encode() + b"\r\n")
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise ConnectionError("closed before headers")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    state = {"buf": rest, "ready": []}

    def read(count=1, timeout=5.0):
        out = state.pop("ready", [])
        deadline = time.monotonic() + timeout
        while len(out) < count:
            while b"\n\n" in state["buf"]:
                record, state["buf"] = state["buf"].split(b"\n\n", 1)
                for line in record.split(b"\n"):
                    if line.startswith(b"data: "):
                        out.append(json.loads(line[6:]))
            if len(out) >= count:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"got {len(out)} of {count}")
            select.select([sock], [], [], 0.2)
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("server closed the stream")
            state["buf"] += chunk
        state["ready"] = out[count:]
        return out[:count]

    def close():
        try:
            sock.close()
        except OSError:
            pass

    return read, close


@pytest.mark.xfail(
    strict=True,
    reason="_stream resends buffered thinking/diary whose 'no' is already <= after (only 'text' is filtered)",
)
def test_stream_after_suppresses_thinking_and_diary_already_seen(tmp_path):
    httpd, thread, port, admin = _start_server(str(tmp_path / "data"))
    try:
        client = _Client(port)
        status, game = client.req(
            "POST", "/api/games",
            {"settings": {"players": 2, "territories": 12, "regions": 3},
             "seats": [{"kind": "person", "name": "P0"}, {"kind": "person", "name": "P1"}],
             "open_minds": True},
            token=admin)
        assert status == 201, game
        tokens = {int(k): v for k, v in game["seat_tokens"].items()}
        record = httpd.find(game["id"])
        # shaped like Runner._collect_thoughts: both carry the event number they were collected at
        record.hub.publish("thinking", {"no": 1, "seat": 0, "turn_no": 0, "kind": "thinking", "text": "OLDTHINK"})
        record.hub.publish("diary", {"no": 2, "seat": 0, "turn_no": 0, "kind": "diary", "text": "OLDDIARY"})
        after = len(record.game.events)
        read, close = _sse(port, f"/api/games/{game['id']}/live?after={after}", token=tokens[0])
        try:
            assert read(1)[0]["kind"] == "status"
            with pytest.raises(TimeoutError):
                read(1, timeout=0.6)  # nothing new: the view already showed every event
        finally:
            close()
    finally:
        _stop_server(httpd, thread)
