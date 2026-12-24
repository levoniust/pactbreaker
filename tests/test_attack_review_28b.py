"""Attack review, round 28, part B: newest changes, back end only.

Subjects: the last twelve commits touching src/pactbreaker outside web
(git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm), newest first:
the before_attack fix for a target reached during the turn, the signing-turn
rule (signed_turn / fail_since / took_since, tried_target / _since_signing),
reachable in the signing turn (in_reach / pacts.sign), _fog_clear_to,
_freed, drawn-land overlap, elo / Scoreboard, series / tournament /
setup_of, runner new_person and save-failure retry, estimate, models
identity / _gone, border_lands / taken / on_captured, _model_gone /
_refuse_without_model, and saved games (export, import, fork, continue,
damaged / cut-off files, full disk at every write). Only the findings of
docs/ATTACK-REVIEW-27A.md and 27B.md were read. No src/ file is changed.

Every test is @pytest.mark.timeout(30) and runs in well under a second
in practice; servers use port 0, no live stream is read.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
from unittest import mock

import pytest

from pactbreaker import maps as maps_mod
from pactbreaker import pacts, plague, settings as sm, series as series_mod, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard, setup_key, update
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import SaveError, Store
from pactbreaker.tournament import Tournaments
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover
    from tests.pretend_llm import PretendLLM  # type: ignore

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _place(game, seat=None):
    seat = game.state.turn.seat if seat is None else seat
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})


def _finish_turn(game):
    seat = game.state.turn.seat
    if game.state.phase.value == "reinforce":
        _place(game, seat)
    if game.state.phase.value == "attack":
        game.act(seat, {"type": "end_attacks"})
    if game.state.phase.value == "move":
        game.act(seat, {"type": "end_turn"})


# ------------------------------------------------------------------ joint target, newest fix

@T
def test_before_attack_sets_best_for_target_reached_during_the_turn():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 2, 2, 0, 1, 2, 2, 1, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3 + [1, 1, 1, 6, 6] * 10, picks=[]))
    _place(game)
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 3, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert 0.5 < 1.0 - pact.fail_since <= game.state.turn.best_by_target[2] + 1e-12
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_before_attack_does_not_overwrite_a_start_of_turn_benchmark():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    before = game.state.turn.best_by_target[1]
    assert before > 0
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.turn.best_by_target[1] == before


@T
def test_before_attack_rollback_on_dice_exhaustion():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(rolls=[6, 6], picks=[]))
    _place(game)
    snapshot = dict(game.state.turn.best_by_target)
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.turn.best_by_target == snapshot and len(game.dice._rolls) == 2


@T
def test_signed_turn_only_attacks_after_signing_count_and_replacement_resets():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    dst = next(n for n in game.state.world.neighbours(1) if game.state.owner[n] == 1)
    game.act(0, {"type": "attack", "from": 1, "to": dst, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.signed_turn == game.state.turn_no and pact.fail_since == 1.0 and pact.took_since is False
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 3,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].fail_since == 1.0 and game.state.pacts[-1].took_since is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_minus_one_old_save_keeps_whole_turn_rule():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, effort_share=0.5)
    state.turn_no = 3
    state.turn.best_by_target = {1: 0.8, 2: 0.8}
    plague.record_attack(state, 1, 5, 5, 3, False)  # high risk before the signing
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1},
                      [], [], Recorder())
    pact.signed_turn = -1  # an older save
    plague.record_attack(state, 1, 5, 5, 1, False)  # low risk after; combined (old rule) is a try
    assert plague.tried_target(state, pact)


@T
def test_reachable_in_signing_turn_by_phase():
    def signed(phase):
        game = _new(Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20),
                    [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(rolls=[6, 6, 6, 1, 1] * 5, picks=[]))
        _place(game)
        if phase == "move":
            game.act(0, {"type": "end_attacks"})
        game.act(0, {"type": "offer", "to": 2,
                     "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1}, "sources": []})
        game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
        return game.state.pacts[-1].reachable

    assert signed("attack") == [0]
    assert signed("move") == []


# ------------------------------------------------------------------ fog

@T
def test_fog_loser_sees_roll_not_advance_and_outsider_sees_no_roll():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    loser = {e["type"]: e["data"] for e in views.events_for(game.events, 1)}
    assert loser["roll"]["attack"] == [6, 6, 6] and "position" not in loser["roll"]
    assert loser["conquered"]["armies"] is None and loser["attack_ended"]["lost"] is None
    outsider = {e["type"]: e["data"] for e in views.events_for(game.events, 99)}
    assert "roll" not in outsider and outsider["conquered"]["armies"] is None


@T
def test_fog_final_plague_filtered_per_land_and_outsider():
    settings = Settings(players=3, start_pool=0, final_plague_round=1, black_death=True,
                        idle_turns=1, plague_first=1, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(picks=[0] * 50))
    for seat in (0, 1, 2):
        if game.state.phase.value == "reinforce":
            _place(game, seat)
        game.act(seat, {"type": "end_turn"})
    seen = {seat: next(e["data"] for e in views.events_for(game.events, seat) if e["type"] == "final_plague")
            for seat in (0, 1, 2, 99)}
    assert seen[99]["territories"] == [] and set(seen[99]["losses"].values()) == {None}
    assert seen[1]["territories"] == [[2, 1]] and seen[1]["losses"] == {0: None, 1: 1, 2: None}
    assert seen[0]["territories"] == [[0, 1], [2, 1], [4, 1]]


@T
def test_fog_turn_started_only_active_and_landless():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    assert {e["data"]["armies_due"] for e in views.events_for(game.events, 1) if e["type"] == "turn_started"}
    assert all(e["data"]["armies_due"] is None or e["seat"] == 0
               for e in views.events_for(game.events, 1) if e["type"] == "turn_started")


# ------------------------------------------------------------------ pacts: _freed, borders

def _staked_state(armies0=10):
    return make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                      armies_map={0: armies0, 1: 2, 2: 10, 3: 2, 4: 2, 5: 2, 6: 2, 7: 2, 8: 2, 9: 2, 10: 2, 11: 2})


@T
def test_freed_reuses_stake_twice_and_not_after_collection():
    state = _staked_state()
    for stake in (4, 6, 7):
        pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                        "stakes": {"0": stake, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                          [{"territory": 0, "armies": stake}], [], Recorder())
    assert pact.stakes[0] == [[0, 7]] and state.reserved(0) == 7
    pacts.on_turn_end(state, 0, Recorder())  # collect: off the board, no longer free
    assert pact.collected is True and state.reserved(0) == 0
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 9, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 9}], [], Recorder())


@T
def test_freed_does_not_free_sweetener_or_other_kind_or_partner():
    state = _staked_state()
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                   "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 2, "1": 0}},
                     [{"territory": 0, "armies": 6}], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 9, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 9}], [], Recorder())
    assert old.status == "active" and state.reserved(0) == 6
    # a different partner frees nothing: territory 0 holds 10, reserved 6, 5 would leave 0 beside reservations
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 2, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 5, "2": 0}, "sweeteners": {"0": 0, "2": 0}},
                   [{"territory": 0, "armies": 5}], [], Recorder())


@T
def test_taken_border_land_recapture_does_not_count_and_on_captured_is_idempotent():
    state = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], Recorder())
    pacts.on_captured(state, 1)
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [0]
    state.armies[1] = 9
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "active"
    state.armies[0] = 9
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "broken"


# ------------------------------------------------------------------ maps

@T
def test_overlaps_identical_reversed_touching_and_half_shifted():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert maps_mod._overlaps(square, square[::-1])
    assert not maps_mod._overlaps(square, [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)])
    assert maps_mod._overlaps(square, [(5.0, 5.0), (15.0, 5.0), (15.0, 15.0), (5.0, 15.0)])
    assert not maps_mod._overlaps(square, [(20.0, 0.0), (30.0, 0.0), (30.0, 10.0), (20.0, 10.0)])


@T
def test_check_map_far_point_is_refused_quickly(tmp_path):
    data = {"name": "Far", "regions": [{"name": "R"}],
            "lands": [{"name": "A", "region": 0, "x": 10, "y": 10,
                       "polygon": [[10, 10], [2000, 10], [2000, 20], [10, 20]]}],
            "sea": []}
    start = time.monotonic()
    assert maps_mod.check_map(data)
    assert time.monotonic() - start < 2


@T
def test_map_book_failed_replace_leaves_no_entry_or_temp(tmp_path, monkeypatch):
    book = maps_mod.MapBook(tmp_path / "maps")
    data = {"name": "Grid", "regions": [{"name": "R"}],
            "lands": [{"name": f"L{i}", "region": 0, "x": 10 * i, "y": 10,
                       "polygon": [[10 * i, 0], [10 * i + 10, 0], [10 * i + 10, 10], [10 * i, 10]]}
                      for i in range(6)],
            "sea": []}
    assert maps_mod.check_map(data) == []
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.save(data)
    assert len(book) == 0 and list((tmp_path / "maps").iterdir()) == []


# ------------------------------------------------------------------ elo

@T
def test_elo_update_zero_sum_same_setup_and_input_untouched():
    ratings = {"A": 1500.0, "B": 1500.0, "C": 1600.0}
    out = update(ratings, [["A"], ["B"], ["C"]])
    assert ratings == {"A": 1500.0, "B": 1500.0, "C": 1600.0}
    assert abs(sum(out.values()) - sum(ratings.values())) < 1e-9
    assert update({}, [["A", "A"]])["A"] == 1500.0


@T
def test_elo_scoreboard_duel_with_same_setup_in_both_groups_and_duplicate_id(tmp_path):
    board = Scoreboard(tmp_path / "sb.json")
    board.record({"ranking": [["A", "B"], ["A", "C"]], "id": "g1", "counted": True})
    board.record({"ranking": [["C"], ["A"], ["B"]], "id": "g1", "counted": True})  # duplicate: ignored
    rows = {r["setup"]: r for r in board.table()}
    assert (rows["A"]["wins"], rows["A"]["losses"], rows["A"]["ties"]) == (1, 1, 2)
    assert (rows["B"]["wins"], rows["B"]["losses"], rows["B"]["ties"]) == (2, 0, 1)
    assert setup_key("a|b", "c", None) != setup_key("a", "b|c", None)


@T
def test_elo_scoreboard_concurrent_uncounted_and_damaged(tmp_path):
    board = Scoreboard(tmp_path / "sb.json")
    threads = [threading.Thread(target=board.record, args=({"ranking": [[f"K{i}"], ["Z"]], "id": f"id{i}"},))
               for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads((tmp_path / "sb.json").read_text())["log"]) == 8
    board.record({"ranking": [["U"], ["V"]], "id": "uncounted", "counted": False})
    assert {r["setup"]: r["games"] for r in board.table()}["U"] == 0
    (tmp_path / "bad.json").write_text('{"ratings": {"A": "high"}, "stats": {}, "log": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        Scoreboard(tmp_path / "bad.json")


# ------------------------------------------------------------------ series / tournament / setup_of

class _FakeGame:
    def __init__(self, spec, settings):
        self.state = type("S", (), {"players": [type("P", (), {"seat": i, "rank": i + 1,
                                                                 "pacts_kept": 0, "pacts_broken": 0})()
                                                for i in range(settings.players)],
                                      "owner": [0] * 4})()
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


def _make_runner(spec, settings):
    return _FakeRunner(_FakeGame(spec, settings))


@T
def test_series_schedule_fair_and_unique_with_duplicate_seeds():
    entrants = [{"name": n, "model_id": f"m-{n}"} for n in "ABCD"]
    games = series_mod.schedule([10, 20], entrants, 3, [{}, {"messages_per_turn": 0}])
    assert len(games) == 16
    assert {tuple(sorted(e["name"] for e in g["seats"])) for g in games} == {("A", "B", "C"), ("A", "B", "D"),
                                                                             ("A", "C", "D"), ("B", "C", "D")}
    dup = series_mod.schedule([10, 10], entrants, 2, [{}])
    assert len({g["id"] for g in dup}) == len(dup) == 8


@T
def test_series_custom_setup_of_rated_once_after_restart(tmp_path):
    sb = Scoreboard(tmp_path / "sb.json")
    entrants = [{"name": "A", "model_id": "m1", "effort": "low"}, {"name": "B", "model_id": "m2"}]
    games = series_mod.schedule([7], entrants, 2, [{}])
    setup_of = lambda e: f"KEY-{e['model_id']}-{e.get('effort', 'default')}"  # noqa: E731
    series_mod.Series(tmp_path / "s", games, Settings(players=2), _make_runner,
                      scoreboard=sb, setup_of=setup_of).run()
    after_first = sb.table()
    assert {r["setup"] for r in after_first} == {"KEY-m1-low", "KEY-m2-default"}
    series_mod.Series(tmp_path / "s", games, Settings(players=2), _make_runner,
                      scoreboard=sb, setup_of=setup_of).run()
    assert sb.table() == after_first


@T
def test_tournament_restart_done_and_continue_does_not_replay(tmp_path):
    folder = tmp_path / "series"
    t = Tournaments(folder, _make_runner)
    sid = t.create("T", {"players": 2}, [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}],
                   1, parallel=1)
    deadline = time.monotonic() + 5
    while t.state(sid) != "done" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert t.state(sid) == "done"
    assert Tournaments(folder, _make_runner).state(sid) == "done"


@T
def test_setup_of_identity_after_removal(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("M", "http://127.0.0.1:9/v1", "model-x", effort="low")
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "model-x|low|"
        assert server.setup_of({"model_id": mid, "effort": "high"}) == "model-x|high|"
        server.book.remove(mid)
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "model-x|low|"
        assert server.setup_of({"kind": "llm", "model_id": "nope"}) == "nope||"
        assert server.setup_of({"kind": "bot", "bot": "greedy"}) == "bot:greedy||"
    finally:
        server.server_close()


# ------------------------------------------------------------------ runner / estimate / models

@T
def test_new_person_drops_only_that_seat_twice_and_gets_fresh_deadline():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A", "time_limit": 0.4},
                           {"kind": "person", "name": "B", "time_limit": 60}], None, None)
    runner.start()
    try:
        deadline = time.monotonic() + 5
        while not runner._deadlines and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(k[0] == 0 for k in runner._deadlines)
        runner.new_person(0)
        runner.new_person(0)
        assert not any(k[0] == 0 for k in runner._deadlines)
        # waiting again: a fresh deadline, not the old one
        deadline = time.monotonic() + 5
        while not any(k[0] == 0 for k in runner._deadlines) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(k[0] == 0 for k in runner._deadlines)
    finally:
        runner.stop()


class _FlakyStore:
    def __init__(self):
        self.calls = 0

    def append(self, game_id, game, events):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []


@T
def test_submit_save_failed_rolls_back_and_retry_works():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}],
                    _FlakyStore(), "g1")
    due, land, number = game.state.turn.armies_due, game.state.owned(0)[0], len(game.events)
    with pytest.raises(RuleError) as excinfo:
        runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert excinfo.value.code == "save_failed"
    assert len(game.events) == number and game.state.turn.armies_due == due
    assert runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert game.state.phase.value == "attack"


@T
def test_duration_rejects_bad_seconds_and_measured(tmp_path):
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "5"}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": float("nan")})
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))


@T
def test_pace_book_escaping_concurrent_and_failed_write_heals(tmp_path, monkeypatch):
    book = PaceBook(tmp_path / "pace.json")
    book.add("a|b", "c", 10, 100.0)
    book.add("a", "b|c", 10, 200.0)
    assert book.seconds("a|b", "c") == 10.0 and book.seconds("a", "b|c") == 20.0
    threads = [threading.Thread(target=book.add, args=("m", "x", 1, 5.0)) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with mock.patch("os.replace", side_effect=OSError("full")):
        book.add("gone", "x", 10, 50.0)  # kept in memory, decided behaviour
    assert book.seconds("gone", "x") == 5.0
    book.add("gone", "x", 10, 50.0)  # next working write heals the file
    assert PaceBook(tmp_path / "pace.json").seconds("gone", "x") == 5.0


@T
def test_model_identity_gone_after_removal_restart_and_failed_save(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    gone_id = book.add("Local", "http://127.0.0.1:1/v1", "model-a", effort="xhigh")
    book.remove(gone_id)
    assert book.identity(gone_id) == ("model-a", "xhigh")
    assert book.identity(True) is None and book.identity(["x"]) is None
    new_id = book.add("New", "http://127.0.0.1:2/v1", "model-c")
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.remove(new_id)
    assert book.identity(gone_id) == ("model-a", "xhigh") and book.list()
    assert ModelBook(path).identity(gone_id) == ("model-a", "xhigh")
    with pytest.raises(RuleError):
        book.remove(gone_id)  # already gone


# ------------------------------------------------------------------ store: saved games

def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], dice or SecretDice(b"K" * 32))
    game_id = store.create(game, game.dice, {"seats": [{"kind": "bot", "name": "A", "bot": "greedy"}] * 3})
    return store, game, game_id


@T
def test_export_import_round_trip_uncounted_and_cut_off_files_refused(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store.append(game_id, game, game.act(0, {"type": "place",
                                             "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]}))
    data = store.export(game_id)
    new_id = store.import_(data)
    imported, meta = store.load(new_id)
    assert meta["counted"] is False and len(imported.events) == len(game.events)
    assert store.import_(data) != new_id  # a second import gets a fresh id
    for cut in (10, len(data) // 2, len(data) - 10):
        with pytest.raises(SaveError):
            store.import_(data[:cut])
    doc = json.loads(data)
    doc["meta"]["seats"] = []
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


@T
def test_import_accepts_old_save_without_hashes(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    doc = json.loads(store.export(game_id))
    doc.pop("meta_hash", None)
    for snap in doc["snapshots"]:
        snap.pop("hash", None)
    new_id = store.import_(json.dumps(doc).encode())
    assert store.load(new_id)[0].state.round == 1


@T
def test_set_meta_damaged_meta_raises_save_error(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store._conn.execute("UPDATE games SET meta = ? WHERE id = ?", ("not json", game_id))
    store._conn.commit()
    with pytest.raises(SaveError):
        store.set_meta(game_id, recorded=True)


@T
def test_fork_uncounted_dice_changed_only_and_scripted_refused(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    fork_id = store.fork(game_id, len(game.events))
    forked, meta = store.load(fork_id)
    assert meta["counted"] is False and [e["type"] for e in forked.events] == ["dice_changed"]
    assert forked.events[0]["data"]["fingerprint"] != SecretDice(b"K" * 32).fingerprint()
    with pytest.raises(SaveError):
        store.fork(game_id, len(game.events) + 1)  # no snapshot there
    scripted_store, scripted, scripted_id = _store_game(tmp_path / "second",
                                                        dice=ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    with pytest.raises(SaveError):
        scripted_store.fork(scripted_id, len(scripted.events))


@T
def test_concurrent_set_meta_merges_and_thoughts_in_order(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    threads = [threading.Thread(target=store.set_meta, args=(game_id,), kwargs={f"k{i}": i}) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    meta = store.meta(game_id)
    assert all(meta[f"k{i}"] == i for i in range(8))
    store.add_thoughts(game_id, [{"no": 1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "first"},
                                 {"no": 1, "seat": 1, "turn_no": 0, "kind": "diary", "text": "second"}])
    assert [t["text"] for t in store.thoughts(game_id)] == ["first", "second"]


# ------------------------------------------------------------------ server: gone model

class _Running:
    def __init__(self, data_dir):
        self.httpd = GameServer(("127.0.0.1", 0), str(data_dir))
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    @property
    def admin(self):
        return open(os.path.join(str(self.httpd.data_dir), "admin-token")).read().strip()

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload, status = resp.read(), resp.status
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def _pretend_game(server, pretend):
    status, added = server.request("POST", "/api/models", token=server.admin,
                                   body={"name": "pretend", "url": pretend.url, "model": "pretend-good"})
    assert status == 201, added
    settings = sm.make("quick").to_dict()
    settings.update({"players": 2, "messages_per_turn": 0, "public_messages_per_turn": 0,
                     "pacts": False, "talk_question": False})
    status, game = server.request("POST", "/api/games",
                                  {"settings": settings,
                                   "seats": [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                                             {"kind": "bot", "bot": "greedy", "name": "Bot"}]},
                                  token=server.admin)
    assert status == 201, game
    return added, game


@T
def test_removed_model_continue_409_until_replace_and_fork_paused(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            added, game = _pretend_game(server, pretend)
            assert server.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])[0] == 200
            server.httpd.find(game["id"]).runner.stop()
            server.httpd._games.clear()  # as a restart would
            assert server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)[0] in (200, 204)
            status, view = server.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
            status, answer = server.request("POST", f"/api/games/{game['id']}/continue",
                                            token=game["host_token"])
            assert status == 409 and answer["error"]["code"] == "model_gone", answer
            status, _ = server.request("POST", f"/api/games/{game['id']}/replace",
                                       {"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Model"}},
                                       token=game["host_token"])
            assert status == 200
            status, _ = server.request("POST", f"/api/games/{game['id']}/continue",
                                       token=game["host_token"])
            assert status == 200
        finally:
            server.stop()
