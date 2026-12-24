"""Attack review, round 30, part B (newest changes, back end only).

Subjects: the last twelve backend commits (`git log -12 -- src/pactbreaker/*.py
src/pactbreaker/llm`), re-probed: signed-turn joint targets (signed_turn /
fail_since / took_since, tried_target / _since_signing, reachable in the signing
turn), _fog_clear_to, _freed, drawn-land overlap, Elo / Scoreboard, series /
tournament / setup_of, Runner.new_person and save-failure retry, estimate.py,
ModelBook identity / _gone, shared-border taken / border_lands / on_captured,
saved games whose model was removed, and saved games (export, import, fork,
continue, damaged and cut-off files, full disk at writes). Only the findings of
docs/ATTACK-REVIEW-29A.md and docs/ATTACK-REVIEW-29B.md were read. No src/
file is changed. No strict xfail: every probe below passed through the real
code, so no proven mistake was found this round. Every test is
@pytest.mark.timeout(30) and runs in well under a second, servers use port 0
and no live stream is read.
"""
from __future__ import annotations

import inspect
import json
import os
import threading
import time
from unittest import mock

import pytest

from pactbreaker import maps as maps_mod
from pactbreaker import pacts, plague, series as series_mod
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.elo import Scoreboard, update
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer, Handler
from pactbreaker.store import SaveError, Store, TokenVault, hash_token
from pactbreaker.views import events_for
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _finish_turn(game):
    seat = game.state.turn.seat
    if game.state.phase.value == "reinforce":
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0],
                                        "armies": game.state.turn.armies_due}]})
    if game.state.phase.value == "attack":
        game.act(seat, {"type": "end_attacks"})
    if game.state.phase.value == "move":
        game.act(seat, {"type": "end_turn"})


def _sign_joint(game, to=2, target=1, rounds=3):
    game.act(0, {"type": "offer", "to": to,
                 "terms": {"kind": "joint_target", "rounds": rounds, "secret": False,
                           "target": target}, "sources": []})
    game.act(to, {"type": "answer", "id": game.state.turn.open[-1]["id"],
                  "answer": "accept", "sources": []})
    return game.state.pacts[-1]


# ------------------------------------------------------------------ signatures

@T
def test_contract_signatures_for_this_part():
    checks = [
        (pacts.check_terms, ["state", "terms", "a", "b"]),
        (pacts.check_sources, ["state", "seat", "terms", "sources"]),
        (pacts.sign, ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"]),
        (pacts.border_lands, ["pact"]),
        (pacts.on_captured, ["state", "territory"]),
        (plague.start_turn, ["state", "seat"]),
        (plague.record_reach, ["state", "seat", "due"]),
        (plague.before_attack, ["state", "seat", "defender"]),
        (plague.record_attack, ["state", "defender", "free_before", "defenders", "lost", "captured"]),
        (plague.tried_target, ["state", "pact"]),
        (plague.in_reach, ["state", "seat", "target", "due"]),
        (update, ["ratings", "ranking", "k"]),
        (Scoreboard.record, ["self", "result"]),
        (decisions, ["settings", "measured"]),
        (duration, ["settings", "seats", "measured"]),
        (ModelBook.identity, ["self", "model_id"]),
        (ModelBook.remove, ["self", "model_id"]),
        (Runner.new_person, ["self", "seat"]),
        (Runner.submit, ["self", "seat", "action", "number"]),
        (series_mod.schedule, ["world_seeds", "entrants", "players", "variants"]),
        (Store.fork, ["self", "game_id", "event_no"]),
        (Store.import_, ["self", "data"]),
    ]
    for fn, names in checks:
        assert list(inspect.signature(fn).parameters)[:len(names)] == names, fn.__name__


# ------------------------------------------------------------------ signed turn

@T
def test_pre_signing_high_risk_failed_attack_does_not_count():
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[1, 1, 1, 6, 6] * 5, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    pact = _sign_joint(game)
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_post_signing_weak_attack_does_not_count_but_weak_plus_strong_does():
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99)

    def fresh(rolls):
        game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                    ScriptedDice(rolls=rolls, picks=[]))
        game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
        return game

    game = fresh([1, 1, 1, 6, 6] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 7})
    assert plague.tried_target(game.state, game.state.pacts[-1]) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []

    game = fresh([1, 1, 1, 6, 6, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 7})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0 and game.state.pacts[-1].took_since is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_replacement_in_the_signing_turn_resets_since_counters():
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    _sign_joint(game, rounds=3)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    old = game.state.pacts[-1]  # act() deep-copies the state: re-fetch, never keep a stale pact
    assert old.took_since is True
    new = _sign_joint(game, rounds=3)
    assert new is not old and new.fail_since == 1.0 and new.took_since is False
    assert game.state.pacts[0].status == "ended"
    game.act(0, {"type": "end_turn"})
    assert new.tried == []


@T
def test_reachable_in_reinforce_and_not_in_move_but_next_turn():
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[]))
    assert game.state.phase.value == "reinforce"
    pact = _sign_joint(game)
    assert pact.reachable == [0]  # due armies beside the target: within reach

    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "end_attacks"})
    assert game.state.phase.value == "move"
    pact = _sign_joint(game)
    assert pact.reachable == []  # sign records reach only before MOVE (CONTRACTS)
    game.act(0, {"type": "end_turn"})
    _finish_turn(game)
    _finish_turn(game)
    assert 0 in game.state.pacts[-1].reachable


@T
def test_old_save_signed_turn_minus_one_keeps_whole_turn_rule():
    # Decided, not a finding: a pact loaded from before signed_turn existed
    # falls back to real_try over the whole turn.
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99, effort_share=0.5)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[]))
    pact = _sign_joint(game)
    pact.signed_turn = -1
    game.state.turn.fail_by_target[1] = 0.5  # a pre-signing attack, chance 0.5
    game.state.turn.best_by_target[1] = 1.0  # need = 0.5
    assert plague.tried_target(game.state, pact) is True
    assert pact.fail_since == 1.0  # no post-signing attack was needed


# ------------------------------------------------------------------ fog

@T
def test_fog_loser_sees_rolls_but_not_conquered_armies():
    settings = Settings(players=4, start_pool=0, start_armies=3,
                        final_plague_round=0, idle_turns=99, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 3, 3, 3, 3, 3, 3], [0, 1, 2, 3],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0
    seen = {seat: events_for(game.events, seat) for seat in (0, 1, 3, 99)}
    assert any(e["type"] == "roll" for e in seen[1])  # defender: the fight is visible
    conquered = [e for e in seen[1] if e["type"] == "conquered"][0]
    assert conquered["data"]["armies"] is None  # land 2 is out of sight now
    assert any(e["type"] == "roll" for e in seen[0])
    assert not any(e["type"] == "roll" for e in seen[3])  # far seat sees no rolls
    assert [e for e in seen[99] if e["type"] == "conquered"][0]["data"]["armies"] is None


@T
def test_fog_black_death_victim_sees_own_loss_far_seat_does_not():
    settings = Settings(players=4, start_pool=0, start_armies=3,
                        final_plague_round=0, idle_turns=1, plague_first=2, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 3, 3, 3, 3, 3, 3], [0, 1, 2, 3],
                ScriptedDice(rolls=[], picks=[0, 0]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    victim = [e["data"] for e in events_for(game.events, 0) if e["type"] == "black_death"]
    far = [e["data"] for e in events_for(game.events, 3) if e["type"] == "black_death"]
    assert victim[0]["territories"] == [[0, 2]]
    assert far[0]["territories"] == [] and far[0]["loss"] is None


# ------------------------------------------------------------------ _freed

def _staked_state(armies0=10):
    return make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                      armies_map={0: armies0, 1: 2, 2: 10, 3: 2, 4: 2, 5: 2,
                                  6: 2, 7: 2, 8: 2, 9: 2, 10: 2, 11: 2})


@T
def test_freed_replacement_reuses_stake_but_not_sweetener_or_other_kinds():
    state = _staked_state()
    rec = Recorder()
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False,
             "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 2, "1": 0}}
    old = pacts.sign(state, 0, 1, terms, [{"territory": 0, "armies": 6}], [], rec)
    assert state.reserved(0) == 6
    # same kind, same partner: stake 4 is freed, the sweetener 2 is still paid
    new = pacts.sign(state, 0, 1,
                     {"kind": "ceasefire", "rounds": 3, "secret": False,
                      "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                     [{"territory": 0, "armies": 6}], [], rec)
    assert state.reserved(0) == 6 and old.status == "ended" and state.armies[0] == 8
    assert new.stakes[0] == [[0, 6]]
    # a third pact may not over-commit: stake 10 leaves fewer than 1 army
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1,
                   {"kind": "ceasefire", "rounds": 3, "secret": False,
                    "stakes": {"0": 10, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 10}], [], rec)
    assert new.status == "active" and state.reserved(0) == 6  # refusal changed nothing


@T
def test_freed_does_not_free_a_different_kind_or_partner():
    state = _staked_state()
    state.armies[1] = 10
    pacts.sign(state, 0, 1,
               {"kind": "ceasefire", "rounds": 3, "secret": False,
                "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
               [{"territory": 0, "armies": 4}], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1,
                   {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 5,
                    "borders": [1], "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 6}], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 2,
                   {"kind": "ceasefire", "rounds": 3, "secret": False,
                    "stakes": {"0": 6, "2": 0}, "sweeteners": {"0": 0, "2": 0}},
                   [{"territory": 0, "armies": 6}], [], Recorder())


# ------------------------------------------------------------------ borders / taken

@T
def test_taken_land_no_longer_counts_for_shared_border():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                       armies_map={t: 3 for t in range(12)})
    pact = pacts.sign(state, 0, 1,
                      {"kind": "shared_border", "rounds": 3, "secret": False,
                       "max_armies": 2, "borders": [1, 2]}, [], [], Recorder())
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [2]
    state.armies[1] = 5
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "active"  # land 1 changed hands: piling on it is free
    state.armies[2] = 5
    pacts.on_turn_end(state, 1, Recorder())
    assert pact.status == "broken" and pact.broken_by == 1


@T
def test_capture_through_the_engine_marks_border_land_taken():
    settings = Settings(players=3, start_pool=0, start_armies=6,
                        final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False,
                           "max_armies": 2, "borders": [1, 2]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].taken == []
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0 and game.state.pacts[-1].taken == [2]


# ------------------------------------------------------------------ maps

@T
def test_overlap_identical_reversed_and_touching_squares():
    assert maps_mod._overlaps([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]],
                               [[0.0, 10.0], [10.0, 10.0], [10.0, 0.0], [0.0, 0.0]])
    assert not maps_mod._overlaps([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]],
                                  [[10.0, 0.0], [20.0, 0.0], [20.0, 10.0], [10.0, 10.0]])


@T
def test_check_map_far_point_refused_quickly():
    def land(i, point):
        return {"name": f"L{i}", "region": 0, "x": 10.0, "y": 10.0,
                "polygon": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], point]}

    data = {"name": "far", "regions": [{"name": "R"}],
            "lands": [land(0, [1e308, 10.0])] + [land(i, [0.0, 10.0]) for i in range(1, 6)],
            "sea": []}
    start = time.monotonic()
    problems = maps_mod.check_map(data)
    assert time.monotonic() - start < 3
    assert problems


# ------------------------------------------------------------------ elo / scoreboard

@T
def test_elo_update_duplicate_setups_and_scoreboard_dedup(tmp_path):
    assert update({}, [["A", "A"], ["B"]]) == {"A": 1524.0, "B": 1476.0}
    assert update({"A": 1500.0, "B": 1500.0}, [["A", "B"], ["A"]])["B"] > 1500.0
    board = Scoreboard(tmp_path / "sb.json")
    for _ in range(2):
        board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": True})
    assert {r["setup"]: r["games"] for r in board.table()} == {"A": 1, "B": 1}


@T
def test_scoreboard_concurrent_records_and_write_failure_rollback(tmp_path):
    board = Scoreboard(tmp_path / "sb.json")

    def rec(i):
        board.record({"ranking": [["A"], ["B"]], "id": f"g{i}", "counted": True})

    threads = [threading.Thread(target=rec, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads((tmp_path / "sb.json").read_text())["log"]) == 10

    board = Scoreboard(tmp_path / "sb2.json")
    with mock.patch("os.replace", side_effect=OSError("full disk")):
        with pytest.raises(OSError):
            board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": True})
    assert board.table() == []
    board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": True})
    assert len(board.table()) == 2


# ------------------------------------------------------------------ series

class _FakeGame:
    def __init__(self, settings):
        self.state = type("S", (), {
            "players": [type("P", (), {"seat": i, "rank": i + 1,
                                       "pacts_kept": 0, "pacts_broken": 0})()
                        for i in range(settings.players)], "owner": [0] * 4})()
        self.events = [{"type": "game_over", "data": {"ranking": list(range(settings.players))}, "seat": 0}]


class _FakeRunner:
    def __init__(self, game):
        self.game = game
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0}] * len(game.state.players)
        self.counted = True

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


@T
def test_series_truncated_line_replayed_once_and_rated_once(tmp_path):
    folder = tmp_path / "ser"
    board = Scoreboard(tmp_path / "sb.json")
    entrants = [{"name": "A", "model_id": "m1"}, {"name": "B", "model_id": "m2"}]
    games = series_mod.schedule([7], entrants, 2, [{}])

    def make(spec, settings):
        return _FakeRunner(_FakeGame(settings))

    series_mod.Series(folder, games, Settings(players=2), make, scoreboard=board,
                      setup_of=lambda e: e["model_id"]).run()
    path = folder / "results.jsonl"
    assert len(path.read_text().splitlines()) == 2
    path.write_bytes(path.read_bytes()[:-20])  # crash mid-append: last line cut off
    series_mod.Series(folder, games, Settings(players=2), make, scoreboard=board,
                      setup_of=lambda e: e["model_id"]).run()
    assert len(path.read_text().splitlines()) == 2
    assert {r["setup"]: r["games"] for r in board.table()} == {"m1": 2, "m2": 2}


@T
def test_schedule_rotates_every_entrant_through_every_seat():
    entrants = [{"name": n} for n in "ABCD"]
    games = series_mod.schedule([1, 2], entrants, 2, [{}, {"messages_per_turn": 0}])
    assert len(games) == 2 * 2 * 4
    assert len({g["id"] for g in games}) == len(games)
    for seat in range(2):
        assert sorted(g["seats"][seat]["name"] for g in games) == sorted("ABCD" * 4)


# ------------------------------------------------------------------ runner

@T
def test_new_person_drops_only_that_seats_deadline():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A", "time_limit": 60},
                           {"kind": "person", "name": "B", "time_limit": 60}], None, None)
    runner.start()
    try:
        deadline = time.monotonic() + 5
        while not any(k[0] == 0 for k in runner._deadlines) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(k[0] == 0 for k in runner._deadlines)
        first = next(v for k, v in runner._deadlines.items() if k[0] == 0)
        runner.new_person(0)
        assert not any(k[0] == 0 for k in runner._deadlines)
        deadline = time.monotonic() + 5
        while not any(k[0] == 0 for k in runner._deadlines) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert next(v for k, v in runner._deadlines.items() if k[0] == 0) != first
    finally:
        runner.stop()


@T
def test_submit_save_failure_is_rolled_back_and_retryable(tmp_path):
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    store = Store(tmp_path / "games.db")
    game_id = store.create(game, game.dice, {})
    calls = {"n": 0}
    real_append = store.append

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("full disk")
        return real_append(*args, **kwargs)

    store.append = flaky
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}],
                    store, game_id)
    runner.start()
    try:
        due = game.state.turn.armies_due
        runner.submit(0, {"type": "place",
                          "placements": [{"territory": 0, "armies": due}]}, len(game.events))
        before = len(game.events)
        with pytest.raises(RuleError) as excinfo:
            runner.submit(0, {"type": "end_attacks"}, before)
        assert excinfo.value.code == "save_failed"
        assert len(game.events) == before and game.state.phase.value == "attack"
        runner.submit(0, {"type": "end_attacks"}, before)
        assert game.state.phase.value == "move"
    finally:
        runner.stop()


# ------------------------------------------------------------------ estimate / pace

@T
def test_estimate_monotonic_and_pace_book_restart(tmp_path):
    small = decisions(Settings(players=2, territories=12))
    big = decisions(Settings(players=4, territories=60))
    assert big[1] > small[1]
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "fast"}])
    book = PaceBook(tmp_path / "pace.json")
    book.add("m", "xhigh", 10, 50.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m", "xhigh") == 5.0
    book.add("m", "xhigh", True, 50.0)  # a yes is no number of answers
    assert book.seconds("m", "xhigh") == 5.0


# ------------------------------------------------------------------ models

@T
def test_removed_model_identity_survives_restart_and_readd(tmp_path):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    old = book.add("L", "http://x/v1", "model-1", effort="low")
    book.remove(old)
    assert book.identity(old) == ("model-1", "low") and book.list() == []
    assert ModelBook(path).identity(old) == ("model-1", "low")
    new = book.add("L", "http://x/v1", "model-1", effort="high")
    assert book.identity(new) == ("model-1", "high") and book.identity(old) == ("model-1", "low")
    with pytest.raises(RuleError):
        book.remove(old)
    assert book.identity(123) is None and book.identity(True) is None


# ------------------------------------------------------------------ store: saved games

def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                dice or SecretDice(b"K" * 32))
    return store, game, store.create(game, game.dice, {"seats": []})


@T
def test_export_import_round_trip_and_damaged_imports_insert_nothing(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    data = store.export(game_id)
    new_id = store.import_(data)
    assert store.load(new_id)[1]["counted"] is False
    assert len(store.load(new_id)[0].events) == len(game.events)
    with pytest.raises(SaveError):
        store.import_(data[:len(data) // 2])
    bad = bytearray(data)
    bad[200] ^= 1
    with pytest.raises(SaveError):
        store.import_(bytes(bad))
    assert len(store.list()) == 2


@T
def test_fork_after_append_carries_thoughts_and_source_is_untouched(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    events = game.act(0, {"type": "place",
                          "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    store.append(game_id, game, events)
    store.add_thoughts(game_id, [{"no": len(game.events), "seat": 0, "turn_no": 0,
                                  "kind": "diary", "text": "keep me"}])
    fork_id = store.fork(game_id, len(game.events))
    forked, meta = store.load(fork_id)
    assert meta["counted"] is False and [e["type"] for e in forked.events] == ["dice_changed"]
    assert store.thoughts(fork_id)[0]["no"] == 1
    assert len(store.load(game_id)[0].events) == len(game.events)
    with pytest.raises(SaveError):
        store.fork(game_id, 999)


@T
def test_token_vault_short_write_loops_and_corrupt_file_reads_empty(tmp_path):
    vault = TokenVault(tmp_path / "tokens.json")
    real_write = os.write

    def short(fd, data):
        return real_write(fd, data[:3])

    with mock.patch("os.write", side_effect=short):
        assert vault.set_game("g1", hash_token("secret"), {0: hash_token("seat")})
    assert vault.get("g1")["host"] == hash_token("secret")
    (tmp_path / "tokens.json").write_text("{broken")
    assert TokenVault(tmp_path / "tokens.json").get("g1") is None


# ------------------------------------------------------------------ server: gone models

def _serve(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever,
                               kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return httpd


def _request(port, method, path, body=None, token=None):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    status = resp.status
    conn.close()
    return status, json.loads(payload)


@T
def test_gone_model_resolve_and_saved_open(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Cloud", "https://example.test/v1", "cloud-model",
                              cloud=True, effort="high")
        server.book.remove(mid)
        handler = Handler.__new__(Handler)
        handler.server = server
        seats = [{"kind": "llm", "name": "C", "model_id": mid}]
        assert handler._model_gone(seats[0]) and not handler._is_cloud(mid)
        assert "model" not in handler._resolve_deferred(seats)[0]
        assert "model" not in handler._resolve_models(seats, None, saved=True)[0]
        with pytest.raises(RuleError):
            handler._resolve_models(seats, None)  # a fresh create must refuse it
        # setup_of still rates the removed model by its old identity
        assert "cloud-model|high|" in server.setup_of(seats[0])
    finally:
        server.server_close()


@T
def test_concurrent_resumes_grant_the_budget_only_once(tmp_path):
    httpd = _serve(tmp_path)
    try:
        port = httpd.server_address[1]
        admin = (tmp_path / "data" / "admin-token").read_text().strip()
        _, added = _request(port, "POST", "/api/models",
                            {"name": "cloud", "url": "http://127.0.0.1:9/v1",
                             "model": "m", "cloud": True}, admin)
        seats = [{"kind": "person", "name": f"P{i}"} for i in range(3)] + \
                [{"kind": "llm", "name": "L", "model_id": added["id"]}]
        _, game = _request(port, "POST", "/api/games",
                           {"settings": {"players": 4}, "seats": seats,
                            "cloud_requests": 5}, admin)
        record = httpd.find(game["id"])
        record.budget.used = record.budget.limit  # used up: resume needs a new limit
        results = []

        def resume():
            results.append(_request(port, "POST", f"/api/games/{game['id']}/resume",
                                    body={"cloud_requests": 5}, token=game["host_token"]))

        threads = [threading.Thread(target=resume) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert all(status == 200 for status, _ in results)
        # Budget.allow sets limit = used + more, so a second grant does not add again
        assert httpd.find(game["id"]).budget.limit == 10
    finally:
        httpd.shutdown()
        httpd.server_close()
