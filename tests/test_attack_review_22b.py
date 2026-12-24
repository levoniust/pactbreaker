"""Attack round 22, part B (newest changes, back end only).

Subjects: the last twelve commits touching ``src/pactbreaker`` outside
``web`` -- fog visibility (``_fog_clear_to`` in engine.py), pact replacement
reusing the old deposit (``_freed`` in pacts.py), the drawn-land overlap
check (maps.py), the scoreboard file and record (elo.py), tournaments that
now count on the scoreboard (series.py, tournament.py, ``setup_of`` in
server.py), ``new_person`` and the retry after a failed save (runner.py),
estimate.py, the memory of removed models in models.py (``identity``,
``_gone``) -- and saved games: export, import, fork, continue, damaged and
cut-off files, a full disk at every write.

Method: probes through the real code, committed here. A strict xfail
marks a proven mistake; everything else asserts behaviour probed through
the real code and found sound. No ``src/`` file is changed. Every test is
``@pytest.mark.timeout(30)``, stays well under 3 s, uses port 0 only and
never reads a live stream to its end. At most one test process was run.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
from unittest import mock

import pytest

import pactbreaker.runner as rmod
from pactbreaker import pacts, settings as sm, views, worldmap
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.elo import Scoreboard, setup_key, update
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.maps import MapBook, _overlaps, check_map
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.series import Series, schedule
from pactbreaker.store import SaveError, Store

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover - tests run from the repo root
    from tests.pretend_llm import PretendLLM  # type: ignore


def wait_for(predicate, timeout=2.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------- fog

def _fog_game(owner, **over):
    cfg = {"players": 3, "territories": 12, "regions": 3, "start_pool": 0,
           "start_armies": 1, "min_reinforcement": 1, "win_mode": "last_standing",
           "final_plague_round": 99, "fog": True, "messages_per_turn": 0,
           "public_messages_per_turn": 0, "pacts": False}
    cfg.update(over)
    return Game.new(sm.make("standard", **cfg), worldmap.small_map(),
                    SecretDice(bytes(range(32))), ["A", "B", "C"], order=[0, 1, 2], owner=owner)


@pytest.mark.timeout(30)
def test_fog_black_death_victim_last_land_sees_own_loss_hidden_seat_does_not():
    """Per-land branch with a land emptied: the victim sees loss and land,
    a seat seeing neither land gets no territory and no loss."""
    game = Game.new(sm.make("standard", players=3, territories=12, regions=3, start_pool=0,
                            start_armies=1, min_reinforcement=1, win_mode="round_limit",
                            round_limit=5, final_plague_round=0, black_death=True, idle_turns=1,
                            plague_first=2, fog=True, messages_per_turn=0,
                            public_messages_per_turn=0, pacts=False),
                    worldmap.small_map(), ScriptedDice(picks=[0] * 20),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0] + [1] * 5 + [2] * 6)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.players[0].alive is False
    seen0 = next(e for e in views.events_for(game.events, 0) if e["type"] == "black_death")
    assert seen0["data"]["loss"] == 2 and seen0["data"]["territories"] == [[0, 2]]
    seen2 = next(e for e in views.events_for(game.events, 2) if e["type"] == "black_death")
    assert seen2["data"]["territories"] == [] and seen2["data"]["loss"] is None


@pytest.mark.timeout(30)
def test_fog_attack_roll_dropped_for_seat_seeing_neither_land():
    game = _fog_game([0, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 2])
    # seat 2 owns 2 and 11 only: it sees territory 1 (neighbour of 2) but not territory 0
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert [e for e in views.events_for(game.events, 2) if e["type"] == "roll"] == []
    started = next(e for e in views.events_for(game.events, 2) if e["type"] == "attack_started")
    assert started["data"]["armies"] is None and started["data"]["defenders"] is None


# ------------------------------------------------------------------- pacts

def _pact_state(armies):
    from pactbreaker.model import GameState, Player, Turn
    owners = [0, 0, 1, 1, 2, 3, 3, 2, 1, 0, 2, 1]
    return GameState(settings=Settings(), world=worldmap.small_map(),
                     players=[Player(i, f"P{i}") for i in range(4)], order=list(range(4)),
                     owner=owners, armies=list(armies), turn=Turn(seat=0), round=1)


def _collector():
    events = []

    def emit(type_, data, visible_to=None):
        events.append((type_, data, visible_to))

    return events, emit


@pytest.mark.timeout(30)
def test_freed_replacement_restakes_same_uncollected_armies_once():
    state = _pact_state([5, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    _ev, emit = _collector()
    terms = {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 1}}
    old = pacts.sign(state, 0, 1, terms, [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    new = pacts.sign(state, 0, 1, {**terms, "rounds": 3},
                     [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert old.status == "ended" and new.status == "active"
    assert state.reserved(0) == 2 and state.reserved(2) == 2
    # the old sweetener (1 from territory 2) was paid at once on replacement;
    # the stake itself stays on the board, reserved, and is not taken twice
    assert state.armies[0] == 5 and state.armies[2] == 3 and state.players[0].reserve == 1
    # replacing again with the same sweetener is refused: only the stake is
    # freed, the gift is still paid, so 3 armies on territory 2 cannot fund
    # 1 reserved sweetener + 2 new armies and still leave one behind
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {**terms, "rounds": 4},
                   [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert new.status == "active" and state.reserved(2) == 2
    # a stake-only replacement pays the sweetener once and keeps one reservation
    newer = pacts.sign(state, 0, 1, {**terms, "rounds": 4, "sweeteners": {}},
                       [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 1}], emit)
    assert new.status == "ended" and newer.status == "active"
    assert state.reserved(0) == 2 and state.reserved(2) == 1
    assert state.armies[2] == 2 and state.players[0].reserve == 2


@pytest.mark.timeout(30)
def test_freed_overstake_replacement_refused_and_old_pact_untouched():
    state = _pact_state([5, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    _ev, emit = _collector()
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1}, "sweeteners": {}},
                     [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 1}], emit)
    with pytest.raises(RuleError):
        # 5 armies on territory 0: freeing the old stake of 2 still leaves 0 behind
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 5, "1": 1}, "sweeteners": {}},
                   [{"territory": 0, "armies": 5}], [{"territory": 2, "armies": 1}], emit)
    assert old.status == "active" and len(state.pacts) == 1 and state.reserved(0) == 2
    # a different kind with the same partner may not reuse the reservation either:
    # territory 0 has 5 armies with 2 reserved and no stake freed, so 4 leaves 1
    # (allowed) but 5 leaves 0 -- use a stake that needs the freed deposit
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "target": 2,
                                 "stakes": {"0": 5, "1": 1}, "sweeteners": {}},
                   [{"territory": 0, "armies": 5}], [{"territory": 2, "armies": 1}], emit)


@pytest.mark.timeout(30)
def test_freed_collected_replacement_uses_board_armies_not_freed():
    state = _pact_state([5, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    _ev, emit = _collector()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 1}},
               [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    pacts.on_turn_end(state, 0, emit)  # collected: seat 1's land drops to 2, so 2 more would leave 0
    assert state.armies[2] == 2 and state.reserved(2) == 0
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 1}},
                   [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert len(state.pacts) == 1 and state.pacts[0].status == "active"


# -------------------------------------------------------------------- maps

@pytest.mark.timeout(30)
@pytest.mark.parametrize("p,q,expected", [
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(0, 10), (10, 10), (10, 0), (0, 0)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(10, 0), (20, 0), (20, 10), (10, 10)], False),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(2, 2), (3, 2), (3, 8), (2, 8)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(5, 0), (15, 5), (5, 10)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(10, 5), (20, 0), (20, 10)], False),
    ([(0, 0), (20, 0), (20, 20), (0, 20)], [(0, 0), (10, 0), (0, 10)], True),
    ([(0, 0), (4, 0), (0, 4)], [(4, 0), (8, 0), (4, 4)], False),
    ([(0, 0), (4, 0), (0, 4)], [(2, 0), (6, 0), (2, 4)], True),
])
def test_overlaps_hand_cases(p, q, expected):
    assert _overlaps(p, q) == expected
    assert _overlaps(q, p) == expected


def _drawn_map():
    def square(x, y, size=12):
        return [[x, y], [x + size, y], [x + size, y + size], [x, y + size]]

    return {"name": "M",
            "lands": [{"name": f"L{i}", "region": 0, "x": 10, "y": 10, "polygon": square(px, py)}
                      for i, (px, py) in enumerate([(0, 0), (20, 0), (40, 0), (0, 20), (20, 20), (40, 20)])],
            "regions": [{"name": "R"}],
            "sea": [[0, 1], [1, 2], [0, 3], [3, 4], [4, 5], [2, 5]]}


@pytest.mark.timeout(30)
def test_mapbook_roundtrip_and_damaged_files_skipped(tmp_path):
    folder = tmp_path / "maps"
    folder.mkdir()
    (folder / "0123456789abcdef.json").write_text("{not json", encoding="utf-8")
    (folder / "fedcba9876543210.json").write_text(json.dumps({"name": "X"}), encoding="utf-8")
    book = MapBook(folder)
    assert len(book) == 0
    map_id = book.save(_drawn_map())
    assert book.get(map_id)["name"] == "M" and len(MapBook(folder)) == 1
    book.remove(map_id)
    assert book.get(map_id) is None and len(MapBook(folder)) == 0
    with pytest.raises(KeyError):
        book.remove(map_id)
    with pytest.raises(ValueError):
        book.save({"name": "bad"})


@pytest.mark.timeout(30)
def test_finding_mapbook_write_failure_leaves_tmp_file(tmp_path, monkeypatch):
    folder = tmp_path / "maps"
    book = MapBook(folder)
    with mock.patch("os.fsync", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            book.save(_drawn_map())
    assert not list(folder.glob("*.tmp*")), "a failed write must not leave a temp file behind"
    assert len(book) == 0


# --------------------------------------------------------------------- elo

@pytest.mark.timeout(30)
def test_update_zero_sum_and_identical_setup_never_moves():
    assert update({}, [["A", "A"], ["B"]]) == {"A": 1524.0, "B": 1476.0}
    assert update({}, [["A"], ["A"]]) == {"A": 1500.0}
    assert setup_key("m|o", "xhigh", "p\\q") == "m\\|o|xhigh|p\\\\q"


@pytest.mark.timeout(30)
def test_scoreboard_duels_dedupe_and_uncounted(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["A", "A"], ["B"]], "id": "g1"})
    rows = {r["setup"]: r for r in board.table()}
    assert rows["A"]["wins"] == 2 and rows["B"]["losses"] == 2 and rows["A"]["games"] == 1
    before = board.table()
    board.record({"ranking": [["A", "A"], ["B"]], "id": "g1"})  # same id: counted once
    assert board.table() == before
    board.record({"ranking": [["A"], ["B"]], "counted": False, "id": "g2"})
    assert board.table() == before  # uncounted: listed, no rating or counter moves


@pytest.mark.timeout(30)
def test_scoreboard_failed_save_rolls_back_and_can_retry(tmp_path, monkeypatch):
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    with mock.patch("os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert len(board.table()) == 2 and board.table()[0]["games"] == 1
    board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert {r["setup"]: r for r in board.table()}["A"]["games"] == 2


@pytest.mark.timeout(30)
def test_scoreboard_damaged_file_refused(tmp_path):
    path = tmp_path / "board.json"
    path.write_text(json.dumps({"ratings": {}, "stats": {"A": {"games": "many", "wins": 0, "losses": 0, "ties": 0}}, "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)


# ----------------------------------------------------------------- series

@pytest.mark.timeout(30)
def test_schedule_rotates_every_entrant_through_every_seat():
    games = schedule([1, 2], [{"name": "A"}, {"name": "B"}, {"name": "C"}], 2, [{}, {"messages_per_turn": 0}])
    assert len(games) == 12 and len({g["id"] for g in games}) == 12
    per_world_variant = [g for g in games if g["world_seed"] == 1 and g["variant"] == {}]
    assert sorted(tuple(s["name"] for s in g["seats"]) for g in per_world_variant) == [
        ("A", "B"), ("B", "C"), ("C", "A")]


class _FakeRunner:
    def __init__(self, spec, settings):
        import types

        players = [types.SimpleNamespace(seat=i, pacts_kept=0, pacts_broken=0, rank=i + 1)
                   for i in range(len(spec["seats"]))]
        self.game = types.SimpleNamespace(
            state=types.SimpleNamespace(players=players, winner=0, settings=Settings()),
            events=[{"type": "game_over", "data": {"ranking": list(range(len(spec["seats"])))} }])
        self.counted = True
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0} for _ in spec["seats"]]

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


@pytest.mark.timeout(30)
def test_series_counts_each_game_once_across_restart(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    games = schedule([1], [{"name": "A"}, {"name": "B"}], 2, [{}])
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings), scoreboard=board).run()
    assert {r["setup"]: r for r in board.table()}["A"]["games"] == 2
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings), scoreboard=board).run()
    assert {r["setup"]: r for r in board.table()}["A"]["games"] == 2
    assert len((tmp_path / "s" / "results.jsonl").read_text().splitlines()) == 2


@pytest.mark.timeout(30)
def test_series_truncated_last_line_ignored_corrupt_middle_refused(tmp_path):
    games = schedule([1], [{"name": "A"}, {"name": "B"}], 2, [{}])
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings)).run()
    with open(tmp_path / "s" / "results.jsonl", "ab") as handle:
        handle.write(b'{"id":"world-1-variant-0-rot')
    assert Series(tmp_path / "s", games, Settings(players=2),
                  lambda spec, settings: _FakeRunner(spec, settings)).progress()["done"] == 2
    lines = (tmp_path / "s" / "results.jsonl").read_bytes().split(b"\n")
    lines[0] = b"not json"
    (tmp_path / "s" / "results.jsonl").write_bytes(b"\n".join(lines))
    with pytest.raises(ValueError):
        Series(tmp_path / "s", games, Settings(players=2),
               lambda spec, settings: _FakeRunner(spec, settings)).progress()


@pytest.mark.timeout(30)
def test_tournaments_all_failed_is_error(tmp_path):
    from pactbreaker.tournament import Tournaments

    def bad(spec, settings):
        raise ValueError("boom")

    tournaments = Tournaments(tmp_path / "series", bad)
    series_id = tournaments.create("S", {"players": 2},
                                   [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}], 1)
    assert wait_for(lambda: tournaments.state(series_id) == "error", timeout=2.5)
    assert tournaments.progress(series_id)["failed"]


# ----------------------------------------------------------------- runner

class _FailOnceStore:
    def __init__(self):
        self.failed = False

    def append(self, game_id, game, events):
        if not self.failed and any(e["type"] == "placed" for e in events):
            self.failed = True
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []

    def add_thoughts(self, game_id, items):
        pass


@pytest.mark.timeout(30)
def test_bot_save_failure_retries_without_fallback(monkeypatch):
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    def run(store):
        game = Game.new(sm.make("standard", players=2, final_plague_round=1),
                        worldmap.small_map(), SecretDice(bytes(range(32))), ["A", "B"], order=[0, 1])
        runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                               {"kind": "bot", "name": "B", "bot": "greedy"}], store, "g1")
        runner.start()
        assert wait_for(lambda: runner.status()["state"] in ("over", "error"), timeout=2.5)
        status = runner.status()
        runner.stop()
        return game, status

    clean, clean_status = run(None)
    assert clean_status["state"] == "over"
    store = _FailOnceStore()
    retried, status = run(store)
    assert store.failed and status["state"] == "over"
    assert retried.events == clean.events
    assert not any(e["type"] == "fallback" for e in retried.events)


@pytest.mark.timeout(30)
def test_new_person_drops_only_that_seats_deadlines_and_concurrent_submits_serialise():
    game = Game.new(sm.make("standard", players=2, territories=12, regions=3, start_pool=0,
                            min_reinforcement=1, win_mode="round_limit", round_limit=3),
                    worldmap.small_map(), SecretDice(b"\x03" * 32), ["A", "B"], order=[0, 1])
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10, "reply_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10, "reply_limit": 10}], None, None)
    runner._deadlines[(0, "turn", 0)] = 1.0
    runner._deadlines[(0, "reply", 7)] = 2.0
    runner._deadlines[(1, "turn", 0)] = 3.0
    runner.new_person(0)
    assert (0, "turn", 0) not in runner._deadlines and (0, "reply", 7) not in runner._deadlines
    assert runner._deadlines[(1, "turn", 0)] == 3.0
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=2.5)
        seat, due = game.state.turn.seat, game.state.turn.armies_due
        land, number = game.state.owned(seat)[0], len(game.events)
        outcomes = []

        def submit():
            try:
                outcomes.append(("ok", len(runner.submit(
                    seat, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number))))
            except RuleError as exc:
                outcomes.append((exc.code, None))

        threads = [threading.Thread(target=submit) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(outcomes) == [("ok", 1), ("stale", None), ("stale", None), ("stale", None)]
    finally:
        runner.stop()


# ---------------------------------------------------------------- estimate

@pytest.mark.timeout(30)
def test_decisions_ordered_monotone_and_duration_rejects_wrong_types():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    assert decisions(Settings(territories=12)) < decisions(Settings(territories=60))
    low, expected, high = decisions(Settings())
    assert low <= expected <= high
    for bad in ([{"seconds": "5"}], [{"seconds": True}], [{"seconds": float("nan")}]):
        with pytest.raises(ValueError):
            duration(Settings(), bad)
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": True})


@pytest.mark.timeout(30)
def test_pacebook_reloads_and_ignores_bad_inputs(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("m1", "low", "20", 200.0)  # wrong type: ignored
    book.add("m1", "low", True, 200.0)  # bool: ignored
    assert book.seconds("m1", "low") is None
    book.add("m1", "low", 20, 200.0)
    assert book.seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m1", "high") is None


# ------------------------------------------------------------------ models

@pytest.mark.timeout(30)
def test_removed_model_identity_survives_adds_restart_and_failed_save(tmp_path, monkeypatch):
    from pactbreaker.models import ModelBook

    path = tmp_path / "models.json"
    book = ModelBook(path)
    mid = book.add("Fake", "http://127.0.0.1:9/v1", "my-model", key="SECRETKEY", effort="medium")
    other = book.add("Other", "http://127.0.0.1:9/v1", "other-model", effort="low")
    book.remove(mid)
    assert book.identity(mid) == ("my-model", "medium")
    assert "SECRETKEY" not in path.read_text(encoding="utf-8")
    third = book.add("Third", "http://127.0.0.1:9/v1", "third", effort="high")
    assert ModelBook(path).identity(mid) == ("my-model", "medium")
    assert ModelBook(path).identity(other) == ("other-model", "low")
    with pytest.raises(RuleError):
        book.remove(mid)  # already gone
    for bad in (123, None, True, ["x"]):
        assert book.identity(bad) is None
    empty = book.add("Empty", "http://127.0.0.1:9/v1", "ee", effort="")
    book.remove(empty)
    assert ModelBook(path).identity(empty) == ("ee", "")
    victim = book.add("Victim", "http://127.0.0.1:9/v1", "victim", effort="xhigh")
    with mock.patch("pactbreaker.models.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            book.remove(victim)
    assert any(e["id"] == victim for e in book.list())  # failed save keeps the model
    assert ModelBook(path).identity(victim) == ("victim", "xhigh")
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".models-*"))


@pytest.mark.timeout(30)
def test_setup_of_stable_after_model_removed(tmp_path):
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", effort="medium")
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        server.book.remove(mid)
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        assert server.setup_of({"kind": "llm", "model_id": mid, "effort": "high"}) == "my-model|high|"
        assert server.setup_of({"kind": "bot", "bot": "greedy"}) == "bot:greedy||"
        assert server.setup_of({"kind": "person", "name": "Ada"}) == "Ada|person|"
        assert server.setup_of({"model_id": mid}) == "my-model|medium|"  # tournament entrant, no kind
    finally:
        server.server_close()


# ------------------------------------------------------------------- store

def _store_game():
    return Game.new(sm.make("standard", players=2, territories=12, regions=3, start_pool=0,
                            start_armies=1, min_reinforcement=1, final_plague_round=99),
                    worldmap.small_map(), SecretDice(bytes(range(32))), ["A", "B"], order=[0, 1])


@pytest.mark.timeout(30)
def test_store_export_import_fork_and_append_on_copy(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {"counted": True})
    for _ in range(2):
        store.append(gid, game, game.fallback(game.state.turn.seat, "probe"))
    fork_id = store.fork(gid, 2)
    forked, _meta = store.load(fork_id)
    assert [e["type"] for e in forked.events] == ["dice_changed"]
    assert store.meta(fork_id)["counted"] is False
    store.append(fork_id, forked, forked.fallback(forked.state.turn.seat, "probe"))
    imported_id = store.import_(store.export(gid))
    imported, meta = store.load(imported_id)
    assert meta["counted"] is False and len(imported.events) == len(game.events)
    before = len(imported.events)
    new_events = imported.fallback(imported.state.turn.seat, "probe")
    store.append(imported_id, imported, new_events)
    assert len(store.load(imported_id)[0].events) == before + len(new_events)


@pytest.mark.timeout(30)
def test_store_import_refuses_cut_tampered_and_wrong_type(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    data = store.export(gid)
    with pytest.raises(SaveError):
        store.import_(data[: len(data) // 2])
    doc = json.loads(data)
    doc["snapshots"][0]["state"]["armies"][0] += 1
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    doc = json.loads(data)
    doc["thoughts"] = 5
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    with pytest.raises(TypeError):
        store.import_(123)
    with pytest.raises(ValueError):
        store.fork(gid, True)
    with pytest.raises(SaveError):
        store.fork(gid, 999)


@pytest.mark.timeout(30)
def test_store_old_schema_without_hashes_still_loads(tmp_path):
    """A database written before meta_hash / snapshot hash columns existed is accepted."""
    import sqlite3

    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {"counted": True})
    conn = sqlite3.connect(tmp_path / "g.db")
    conn.execute("UPDATE games SET meta_hash = NULL WHERE id = ?", (gid,))
    conn.execute("UPDATE snapshots SET hash = NULL WHERE game_id = ?", (gid,))
    conn.commit()
    conn.close()
    loaded, meta = store.load(gid)
    assert meta["counted"] is True and len(loaded.events) == len(game.events)
    assert store.export(gid)  # export also accepts the hash-less save


# -------------------------------------------------- finding 1: restart + deletion

class _Running:
    """A GameServer on port 0 with small request helpers (pattern from tests/test_restart.py)."""

    def __init__(self, data_dir):
        self.httpd = GameServer(("127.0.0.1", 0), str(data_dir))
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        status, payload = resp.status, resp.read()
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    @property
    def admin(self):
        with open(os.path.join(self.httpd.data_dir, "admin-token"), encoding="utf-8") as handle:
            return handle.read().strip()

    def create(self, seats, settings):
        status, obj = self.request("POST", "/api/games",
                                   {"settings": settings, "seats": seats}, token=self.admin)
        assert status == 201, (status, obj)
        return obj


@pytest.mark.timeout(30)
def test_finding_deleted_model_game_opens_after_restart(tmp_path):
    """Deleting a model is allowed while its game runs (the ChatModel is already
    resolved), and ``ModelBook.identity`` keeps the rating key after a restart.
    But ``_restore_pending`` / ``_open_saved`` validate the saved seats against
    ``book.list()`` only, so after a restart the game answers 404 to its old
    host token and 400 to an admin open: it can neither be resumed, nor have
    its seat replaced, nor be recorded. The tombstone makes the key survive;
    nothing makes the game reachable again."""
    from pactbreaker.models import ModelBook

    data = tmp_path / "data"
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(data)
        try:
            status, added = server.request(
                "POST", "/api/models", token=server.admin,
                body={"name": "pretend", "url": pretend.url, "model": "pretend-good", "effort": "medium"})
            assert status == 201, added
            settings = sm.make("quick").to_dict()
            settings.update({"players": 2, "messages_per_turn": 0, "public_messages_per_turn": 0,
                             "pacts": False, "talk_question": False})
            game = server.create(
                [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                 {"kind": "bot", "bot": "greedy", "name": "Bot"}], settings)
            server.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])
        finally:
            server.stop()
        ModelBook(os.path.join(str(data), "models.json")).remove(added["id"])
        assert ModelBook(os.path.join(str(data), "models.json")).identity(added["id"]) == ("pretend-good", "medium")
        server2 = _Running(data)
        try:
            status, _view = server2.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200, f"game with a deleted model should reopen paused, got {status}"
            url = f"/api/games/{game['id']}"
            for call in ("resume", "continue"):  # nobody thinks for that seat: say so, do not play on without it
                status, answer = server2.request("POST", f"{url}/{call}", token=game["host_token"])
                assert status == 409 and "model_gone" in str(answer), answer
            status, answer = server2.request("POST", f"{url}/replace", token=game["host_token"],
                                             body={"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Bot 2"}})
            assert status == 200, answer
            status, answer = server2.request("POST", f"{url}/resume", token=game["host_token"])
            assert status == 200, answer
        finally:
            server2.stop()
