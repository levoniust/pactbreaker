"""Attack review, round 26, part B: newest changes, back end only.

Joint-target signing turn first: only attacks after the signing count
(plague._since_signing / tried_target, model.signed_turn / fail_since /
took_since, pacts.sign), and the target counts as within reach in the
signing turn while attacks are still possible (plague.in_reach).
Decided, not a finding: a pact from an older save (signed_turn -1) keeps
the old rule. Then the last twelve commits touching src/pactbreaker
outside web: _fog_clear_to, _freed, drawn-map overlap, elo / Scoreboard,
series / tournament / setup_of, runner new_person and save-failure retry,
estimate, models identity / _gone, border_lands / on_captured,
_model_gone / _refuse_without_model, and saved games (export, import,
fork, continue, damaged / cut-off files, a full disk at every write).

No src/ file was changed. Proven mistakes are strict xfails; everything
else asserts behaviour probed through the real code and found sound.
Every test is @pytest.mark.timeout(30) and runs in well under 3 s;
servers use port 0 and no live stream is read.
"""
from __future__ import annotations

import http.client
import inspect
import json
import os
import threading
from unittest import mock

import pytest

from pactbreaker import engine, maps as maps_mod, pacts, plague, series as series_mod, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard, setup_key, update
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import GameState, Phase, RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import SaveError, Store, TokenVault, hash_token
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


def _place_due(game, seat):
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})


def _pact(game):
    return game.state.pacts[-1]


# ------------------------------------------------------------------ contracts


@T
def test_contract_signatures_for_this_part():
    checks = [
        (pacts.check_terms, ["state", "terms", "a", "b"]),
        (pacts.check_sources, ["state", "seat", "terms", "sources"]),
        (pacts.sign, ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"]),
        (pacts.border_lands, ["pact"]),
        (pacts.on_captured, ["state", "territory"]),
        (plague.start_turn, ["state", "seat"]),
        (plague.record_attack, ["state", "defender", "free_before", "defenders", "lost", "captured"]),
        (plague.tried_target, ["state", "pact"]),
        (plague.in_reach, ["state", "seat", "target", "due"]),
        (engine._fog_clear_to, ["type", "data", "state", "owners"]),
        (update, ["ratings", "ranking"]),
        (setup_key, ["model", "thinking", "personality"]),
        (series_mod.schedule, ["world_seeds", "entrants", "players", "variants"]),
        (series_mod._scoreboard_entry, ["record", "spec"]),
        (Runner.new_person, ["seat"]),
        (decisions, ["settings"]),
        (duration, ["settings", "seats"]),
        (Store.export, ["game_id"]),
        (Store.import_, ["data"]),
        (Store.fork, ["game_id", "event_no"]),
        (GameServer.setup_of, ["spec"]),
    ]
    for fn, params in checks:
        names = [n for n in inspect.signature(fn).parameters if n not in ("self", "cls")]
        assert names[:len(params)] == params, (fn.__qualname__, names)
    assert hasattr(ModelBook, "identity") and hasattr(plague, "_since_signing")


# ------------------------------------------------- joint target, signing turn


def _joint_state(turn_no=3):
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, effort_share=0.5, final_plague_round=0, idle_turns=99)
    state.turn_no = turn_no
    state.turn.best_by_target = {1: 0.8, 2: 0.8}
    return state


@T
def test_signing_turn_only_attacks_after_count_and_accumulate():
    state = _joint_state()
    plague.record_attack(state, 1, 5, 5, 3, False)  # high risk, before signing
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False,
                                    "target": 1}, [], [], Recorder())
    assert pact.signed_turn == state.turn_no and pact.fail_since == 1.0
    plague.record_attack(state, 1, 5, 5, 1, False)  # low risk after
    assert plague.real_try(state, target=1)  # old rule would count the pair
    assert not plague.tried_target(state, pact)
    plague.record_attack(state, 1, 5, 5, 3, False)  # since-signing total now enough
    assert plague.tried_target(state, pact)


@T
def test_signing_turn_capture_after_signing_credits_token_before_does_not():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game, 0)
    dst = next(n for n in game.state.world.neighbours(1) if game.state.owner[n] == 1)
    game.act(0, {"type": "attack", "from": 1, "to": dst, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert _pact(game).took_since is False
    game.act(0, {"type": "end_turn"})
    assert _pact(game).tried == []


@T
def test_signing_in_reinforce_counts_due_only_adjacency_and_credits_after():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=0, idle_turns=99)
    game = _new(settings, [2, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 1, 6, 1] * 10, picks=[]))
    assert game.state.phase == Phase.REINFORCE and game.state.free_armies(1) == 0
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert _pact(game).reachable == [0]  # due armies could still be placed on land 1
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert _pact(game).took_since or _pact(game).fail_since < 1.0
    game.act(0, {"type": "end_turn"})
    # the scripted fight took risk far above half the best chance: credited
    assert _pact(game).tried == [0]


@T
@pytest.mark.parametrize("phase,within", [("attack", True), ("move", False)])
def test_signing_reachable_only_while_attacks_are_possible(phase, within):
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game, 0)
    if phase == "move":
        game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 1,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert _pact(game).reachable == ([0] if within else [])


@T
def test_old_save_signed_turn_minus_one_keeps_old_rule_and_round_trips():
    state = _joint_state()
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False,
                                    "target": 1}, [], [], Recorder())
    pact.signed_turn, pact.fail_since, pact.took_since = -1, 1.0, False
    plague.record_attack(state, 1, 5, 5, 3, False)
    plague.record_attack(state, 1, 5, 5, 1, False)
    assert plague.tried_target(state, pact)  # whole turn counts, as decided

    data = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3).to_dict()
    for key in ("signed_turn", "fail_since", "took_since"):
        data["pacts"] = []
    restored = GameState.from_dict(data)
    assert restored.pacts == []
    # a pact dict without the new fields restores the -1 defaults
    state = _joint_state()
    pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False,
                             "target": 1}, [], [], Recorder())
    data = state.to_dict()
    for key in ("signed_turn", "fail_since", "took_since"):
        data["pacts"][0].pop(key, None)
    restored = GameState.from_dict(data).pacts[0]
    assert (restored.signed_turn, restored.fail_since, restored.took_since) == (-1, 1.0, False)


@T
def test_replacement_in_signing_turn_resets_since_signing_count():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game, 0)
    dst = next(n for n in game.state.world.neighbours(1) if game.state.owner[n] == 1)
    game.act(0, {"type": "attack", "from": 1, "to": dst, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 3,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    assert [p.status for p in game.state.pacts] == ["ended", "active"]
    assert _pact(game).tried == []


# ------------------------------------------------------------------ fog


@T
def test_fog_loser_sees_roll_not_moved_in_and_partner_sees_far_placement():
    settings = Settings(players=3, start_pool=0, fog=True, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    loser = {e["type"]: e["data"] for e in views.events_for(game.events, 1)}
    assert loser["roll"]["attack"] == [6, 6, 6] and "position" not in loser["roll"]
    assert loser["conquered"]["armies"] is None and loser["attack_ended"]["lost"] is None
    outsider = {e["type"]: e["data"] for e in views.events_for(game.events, 99)}
    assert outsider["attack_started"]["armies"] is None and "roll" not in outsider


@T
def test_fog_black_death_only_lands_in_sight():
    settings = Settings(players=3, start_pool=0, fog=True, final_plague_round=0,
                        idle_turns=1, plague_first=2, plague_growth=2)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[0, 0, 0, 0]))
    _place_due(game, 0)
    game.act(0, {"type": "end_turn"})
    seen = {seat: next(e["data"] for e in views.events_for(game.events, seat) if e["type"] == "black_death")
            for seat in (0, 1, 2)}
    assert seen[0]["territories"] == [[0, 2]] and seen[0]["loss"] == 2
    assert seen[1]["territories"] == [] and seen[1]["loss"] is None
    assert seen[2]["territories"] == [[0, 2]]  # land 0 touches seat 2's land 4


@T
def test_fog_victim_sees_stake_taken_on_ceasefire_break():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=99, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                    "stakes": {"0": 2, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    victim = [e["data"] for e in views.events_for(game.events, 1) if e["type"] == "armies_left"]
    assert victim and victim[-1]["territories"] == [[0, 2]], victim


@T
def test_fog_victim_sees_stake_taken_on_shared_border_break():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=99, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 3,
                          "borders": [1], "stakes": {"0": 2, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})  # armies on land 1 are 6 > 3: break, stake taken
    victim = [e["data"] for e in views.events_for(game.events, 1) if e["type"] == "armies_left"]
    assert victim and victim[-1]["territories"] == [[0, 2]], victim


# ------------------------------------------------------------------ _freed


def _staked_state(armies0=10):
    return make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                      armies_map={0: armies0, 1: 2, 2: 10, 3: 2, 4: 2, 5: 2, 6: 2, 7: 2, 8: 2, 9: 2,
                                  10: 2, 11: 2})


def _sign_cease(state, stake, sweet=0, territory=0):
    return pacts.sign(state, 0, 1,
                      {"kind": "ceasefire", "rounds": 2, "secret": False,
                       "stakes": {"0": stake, "1": 0}, "sweeteners": {"0": sweet, "1": 0}},
                      [{"territory": territory, "armies": stake + sweet}], [], Recorder())


@T
def test_replacement_reuses_old_stake_twice_and_not_over():
    state = _staked_state()
    _sign_cease(state, 4)
    _sign_cease(state, 6)
    _sign_cease(state, 9)
    assert state.reserved(0) == 9
    with pytest.raises(RuleError):
        _sign_cease(state, 10)
    active = [p for p in state.pacts if p.status == "active"]
    assert len(active) == 1 and active[0].stakes[0] == [[0, 9]]


@T
def test_replacement_sweetener_is_not_freed_and_is_paid_at_once():
    state = _staked_state()
    _sign_cease(state, 4, sweet=2)
    _sign_cease(state, 6)
    assert state.armies[0] == 8 and state.players[1].reserve == 2
    state = _staked_state()
    _sign_cease(state, 4, sweet=2)
    with pytest.raises(RuleError):
        _sign_cease(state, 9)  # old sweetener of 2 still due on top of the new stake
    assert [p.status for p in state.pacts] == ["active"]


@T
def test_freed_only_same_kind_same_partner_and_only_until_collection():
    state = _staked_state()
    _sign_cease(state, 4)
    # a different partner does not free seat 0's stake with seat 1: stake 6 on 10 armies
    # with 4 already reserved leaves 0, so it must be refused
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 2, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 6, "2": 0}, "sweeteners": {"0": 0, "2": 0}},
                    [{"territory": 0, "armies": 6}], [], Recorder())
    # after collection the stake is off the board and frees nothing
    pacts.on_turn_end(state, 0, Recorder())
    assert state.armies[0] == 6 and state.reserved(0) == 0
    with pytest.raises(RuleError):
        _sign_cease(state, 6)
    assert _sign_cease(state, 5).stakes[0] == [[0, 5]]


# ------------------------------------------------------------------ borders


@T
def test_taken_border_land_no_longer_counts_and_capture_is_once():
    state = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], Recorder())
    pacts.on_captured(state, 1)
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [0]
    state.owner[1], state.armies[1] = 0, 9
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "active"
    state = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    state.armies[1] = 5
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], Recorder())
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "broken" and pact.broken_by == 0


@T
def test_engine_capture_marks_taken_and_pile_up_no_longer_breaks():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "offer", "to": 1,
                "terms": {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 6,
                          "borders": [1]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "attack", "from": 2, "to": 1, "stop_when_armies_left": 1})
    game.act(1, {"type": "end_turn"})
    pact = _pact(game)
    assert game.state.owner[1] == 1 and pact.taken == [1] and pact.status == "active"


# ------------------------------------------------------------------ maps


@T
def test_overlap_identical_touching_and_t_junction():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert maps_mod._overlaps(square, square[::-1])
    assert not maps_mod._overlaps(square, [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)])
    assert maps_mod._overlaps(square, [(5.0, -5.0), (15.0, -5.0), (15.0, 5.0), (5.0, 5.0)])
    assert maps_mod._overlaps(square, [(5.0, 5.0), (15.0, 5.0), (15.0, 15.0), (5.0, 15.0)])
    assert not maps_mod._overlaps(square, [(20.0, 20.0), (30.0, 20.0), (30.0, 30.0), (20.0, 30.0)])


@T
def test_check_map_refuses_far_point_and_strips_duplicate_names():
    data = {"name": "Far", "regions": [{"name": "R"}],
            "lands": [{"name": "A", "region": 0, "x": 10, "y": 10,
                       "polygon": [[10, 10], [2000, 10], [2000, 20], [10, 20]]}], "sea": []}
    assert maps_mod.check_map(data)
    land = {"name": " A ", "region": 0, "x": 10, "y": 10,
            "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]]}
    data = {"name": "M", "regions": [{"name": "R"}],
            "lands": [land, {**land, "name": "A", "x": 20}], "sea": []}
    assert any("same name" in problem for problem in maps_mod.check_map(data))


# ------------------------------------------------------------------ elo


@T
def test_elo_same_setup_duels_do_not_move_and_duplicate_id_is_ignored(tmp_path):
    assert update({}, [["A", "A"]])["A"] == 1500.0
    before = {"A": 1600.0, "B": 1400.0}
    after = update(before, [["A", "A"], ["B"]])
    assert before == {"A": 1600.0, "B": 1400.0}  # input untouched
    assert abs(after["A"] + after["B"] - 3000.0) < 1e-9  # points won and lost add to zero
    board = Scoreboard(tmp_path / "sb.json")
    board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": True})
    board.record({"ranking": [["B"], ["A"]], "id": "g1", "counted": True})
    board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": False})
    assert board.table()[0]["setup"] == "A" and len(board.history("A")) == 1


@T
def test_elo_damaged_file_refused_and_concurrent_records_whole(tmp_path):
    path = tmp_path / "sb.json"
    path.write_text('{"ratings": {"A": "high"}, "stats": {}, "log": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        Scoreboard(path)
    path.write_text('{"ratings": {}, "stats": {"A": {"games": 1, "wins": 1, "losses": 0}}, "log": []}',
                    encoding="utf-8")
    with pytest.raises(ValueError):
        Scoreboard(path)
    board = Scoreboard(tmp_path / "sb2.json")
    threads = [threading.Thread(target=board.record,
                                args=({"ranking": [[f"K{i}"], ["Z"]], "id": f"id{i}"},)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads((tmp_path / "sb2.json").read_text())["log"]) == 8


# ------------------------------------------------------------------ series


@T
def test_series_schedule_rotates_and_scoreboard_entry_uses_setup_of():
    entrants = [{"name": "A"}, {"name": "B"}, {"name": "C"}, {"name": "D"}]
    games = series_mod.schedule([1, 2], entrants, 4, [{}])
    assert len(games) == 8
    for world in (1, 2):
        seen = [g["seats"] for g in games if g["world_seed"] == world]
        for i in range(4):
            assert {seat_list[i]["name"] for seat_list in seen} == {"A", "B", "C", "D"}
    entry = series_mod._scoreboard_entry(
        {"seats": [{"name": "M", "model_id": "m1"}, {"bot": "greedy"}], "ranking": [[0], [1]], "counted": True},
        {"id": "g1"}, setup_of=lambda s: f"setup:{s.get('model_id') or s.get('bot')}")
    assert entry["ranking"] == [["setup:m1"], ["setup:greedy"]]


class _FakeGame:
    def __init__(self):
        self.events = [{"no": 1, "round": 1, "turn_no": 0, "seat": 0, "type": "game_started",
                        "visible_to": None, "data": {"owner": [0, 1]}},
                       {"no": 2, "round": 1, "turn_no": 0, "seat": 0, "type": "game_over",
                        "visible_to": None, "data": {"winner": 0, "ranking": [0, 1]}}]
        from types import SimpleNamespace
        self.state = SimpleNamespace(
            players=[SimpleNamespace(seat=0, rank=1, pacts_kept=0, pacts_broken=0, alive=True),
                     SimpleNamespace(seat=1, rank=2, pacts_kept=0, pacts_broken=0, alive=True)],
            winner=0, owner=[0, 1], pacts=[])


class _FakeRunner:
    def __init__(self, game, settings=None, *, counted=True):
        self.game = game
        self.counted = counted
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0}] * 2
        self._state = "running"

    def start(self):
        self._state = "over"

    def stop(self):
        pass

    def status(self):
        return {"state": self._state, "seat": None, "since": 0.0, "message": ""}


@T
def test_series_records_once_on_restart_and_uncounted_games_do_not_rate(tmp_path):
    games = series_mod.schedule([1], [{"name": "A", "model_id": "m1"}, {"name": "B", "bot": "greedy"},
                                      {"name": "C", "model_id": "m2"}], 2, [{}])
    board = Scoreboard(tmp_path / "sb.json")
    setup = lambda e: f"{e.get('model_id') or e.get('bot')}|{e.get('effort', '')}"  # noqa: E731
    series_mod.Series(tmp_path / "series", games, Settings(players=2),
                      lambda spec, settings: _FakeRunner(_FakeGame(), settings),
                      scoreboard=board, setup_of=setup).run()
    assert len(json.loads((tmp_path / "sb.json").read_text())["log"]) == 3
    # a fresh Series over the same folder (restart) plays nothing again
    series_mod.Series(tmp_path / "series", games, Settings(players=2),
                      lambda spec, settings: _FakeRunner(_FakeGame(), settings),
                      scoreboard=board, setup_of=setup).run()
    assert len(json.loads((tmp_path / "sb.json").read_text())["log"]) == 3
    board2 = Scoreboard(tmp_path / "sb2.json")
    series_mod.Series(tmp_path / "series2", games, Settings(players=2),
                      lambda spec, settings: _FakeRunner(_FakeGame(), settings, counted=False),
                      scoreboard=board2, setup_of=setup).run()
    assert all(r["games"] == 0 and r["rating"] == 1500.0 for r in board2.table())


# ------------------------------------------------------------------ runner


@T
def test_new_person_drops_only_that_seats_deadlines():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}], None, None)
    runner._deadlines = {(0, "turn", 0): 999.0, (0, "reply", 3): 999.0, (1, "turn", 0): 999.0}
    runner.new_person(0)
    runner.new_person(0)  # twice: still only seat 0's, and harmless
    assert runner._deadlines == {(1, "turn", 0): 999.0}


class _FlakyStore:
    def __init__(self, failures=1):
        self.calls = 0
        self.failures = failures

    def append(self, game_id, game, events):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []

    def add_thoughts(self, game_id, thoughts):
        pass


@T
def test_submit_save_failed_rolls_back_dice_and_the_same_action_retries():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}],
                    _FlakyStore(), "g1")
    due, land, number = game.state.turn.armies_due, game.state.owned(0)[0], len(game.events)
    position = game.dice.position
    with pytest.raises(RuleError) as excinfo:
        runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert excinfo.value.code == "save_failed"
    assert len(game.events) == number and game.state.turn.armies_due == due
    assert game.dice.position == position
    events = runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert events and game.state.phase == Phase.ATTACK


@T
def test_runner_thread_recovers_from_save_failures(monkeypatch):
    monkeypatch.setattr("pactbreaker.runner.OFFLINE_RETRY_SECONDS", 0.05)
    settings = Settings(players=2, start_pool=0, final_plague_round=0, idle_turns=99,
                        win_mode="round_limit", round_limit=2)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                           {"kind": "bot", "name": "B", "bot": "greedy"}], _FlakyStore(failures=2), "g1")
    runner.start()
    import time as _time
    start = _time.monotonic()
    while _time.monotonic() - start < 8 and runner.status()["state"] != "over":
        _time.sleep(0.05)
    assert runner.status()["state"] == "over"
    runner.stop()


# ------------------------------------------------------------------ estimate


@T
def test_duration_rejects_bad_seconds_and_decisions_grow_with_players():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "5"}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": "5"})
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": float("inf")})


@T
def test_pace_book_escaping_corrupt_file_and_concurrent_adds(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("a|b", "c", 10, 100.0)
    book.add("a", "b|c", 10, 200.0)
    assert book.seconds("a|b", "c") == 10.0 and book.seconds("a", "b|c") == 20.0
    (tmp_path / "bad.json").write_text("not json", encoding="utf-8")
    assert PaceBook(tmp_path / "bad.json").seconds("a|b", "c") is None
    threads = [threading.Thread(target=book.add, args=("m", "xhigh", 10, 100.0)) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert book.seconds("m", "xhigh") == 10.0


@T
def test_pace_book_failed_write_is_kept_in_memory_and_heals(tmp_path, monkeypatch):
    book = PaceBook(tmp_path / "pace.json")
    book.add("m", "xhigh", 10, 100.0)
    with mock.patch("os.replace", side_effect=OSError("full")):
        book.add("m", "xhigh", 10, 100.0)
    assert book.seconds("m", "xhigh") == 10.0
    book.add("m", "xhigh", 10, 100.0)  # next successful write heals the file
    assert PaceBook(tmp_path / "pace.json").seconds("m", "xhigh") == 10.0


# ------------------------------------------------------------------ models


@T
def test_removed_model_identity_survives_add_restart_and_failed_save(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    gone_id = book.add("Local", "http://127.0.0.1:1/v1", "model-a", effort="xhigh")
    book.remove(gone_id)
    assert book.identity(gone_id) == ("model-a", "xhigh")
    book.add("New", "http://127.0.0.1:2/v1", "model-c")
    assert ModelBook(path).identity(gone_id) == ("model-a", "xhigh")
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.remove(book.list()[0]["id"])
    assert book.identity(gone_id) == ("model-a", "xhigh") and book.list()
    with pytest.raises(RuleError):
        book.remove(gone_id)  # twice: already gone
    assert book.identity(["unhashable"]) is None and book.identity(True) is None


@T
def test_old_model_book_without_gone_loads_and_adds(tmp_path):
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"version": 1, "models": [
        {"id": "abc", "name": "Old", "url": "http://x", "model": "m-old", "key": "k",
         "effort": "low", "slots": 1, "cloud": False}]}), encoding="utf-8")
    book = ModelBook(path)
    assert book.identity("abc") == ("m-old", "low")
    book.add("New", "http://x", "m-new")
    assert ModelBook(path).identity("abc") == ("m-old", "low")


@T
def test_server_setup_of_uses_identity_after_removal(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("M", "http://127.0.0.1:9/v1", "model-x", effort="xhigh")
        assert server.setup_of({"kind": "llm", "model_id": mid, "name": "A"}) == "model-x|xhigh|"
        server.book.remove(mid)
        assert server.setup_of({"kind": "llm", "model_id": mid, "name": "A"}) == "model-x|xhigh|"
        assert server.setup_of({"model_id": mid, "name": "A"}) == "model-x|xhigh|"
        assert server.setup_of({"kind": "llm", "model_id": "nope", "name": "A"}) == "nope||"
    finally:
        server.server_close()


# ------------------------------------------------------------------ store


def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                dice or SecretDice(b"K" * 32))
    game_id = store.create(game, game.dice, {"seats": [{"kind": "bot", "name": "A", "bot": "greedy"}] * 3})
    return store, game, game_id


@T
def test_export_import_round_trip_keeps_signing_turn_and_is_uncounted(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store.append(game_id, game, game.act(0, {"type": "place",
                                             "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]}))
    store.append(game_id, game, game.act(0, {"type": "offer", "to": 2,
                                             "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                                                       "target": 1}, "sources": []}))
    store.append(game_id, game, game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []}))
    new_id = store.import_(store.export(game_id))
    imported, meta = store.load(new_id)
    assert meta["counted"] is False
    assert imported.state.pacts[-1].signed_turn == 0
    assert len(imported.events) == len(game.events)
    assert store.import_(store.export(game_id)) != new_id  # a second import is a new save


@T
def test_import_refuses_truncated_and_meta_edited_saves(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    data = store.export(game_id)
    for cut in (10, len(data) // 2, len(data) - 10):
        with pytest.raises(SaveError):
            store.import_(data[:cut])
    doc = json.loads(data)
    doc["meta"]["seats"] = []
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    assert store.list() and len(store.list()) == 1  # refused imports stored nothing


@T
def test_fork_is_uncounted_dice_changed_only_and_continues(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store.append(game_id, game, game.act(0, {"type": "place",
                                             "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]}))
    fork_id = store.fork(game_id, len(game.events))
    forked, meta = store.load(fork_id)
    assert meta["counted"] is False
    assert [e["type"] for e in forked.events] == ["dice_changed"]
    assert forked.events[0]["data"]["fingerprint"] != SecretDice(b"K" * 32).fingerprint()
    events = forked.act(0, {"type": "end_turn"})  # the copy goes on with its own dice
    assert events and store.append(fork_id, forked, events) is None
    with pytest.raises(SaveError):
        store.fork(game_id, 999)  # no snapshot there
    scripted_store, scripted, scripted_id = _store_game(tmp_path / "second",
                                                        dice=ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    with pytest.raises(SaveError):
        scripted_store.fork(scripted_id, len(scripted.events))


@T
def test_concurrent_set_meta_merges_and_thoughts_keep_order(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    threads = [threading.Thread(target=store.set_meta, args=(game_id,), kwargs={f"k{i}": i})
               for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    meta = store.meta(game_id)
    assert {f"k{i}": i for i in range(8)}.items() <= meta.items()
    store.add_thoughts(game_id, [{"no": 2, "seat": 0, "turn_no": 0, "kind": "diary", "text": "late"},
                                 {"no": 1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "early"}])
    assert [t["text"] for t in store.thoughts(game_id)] == ["early", "late"]


@T
def test_token_vault_keeps_the_new_state_after_a_failed_write_and_the_next_one_puts_the_file_right(tmp_path):
    """On purpose: going back would bring a link to life again that has just been ended."""
    vault = TokenVault(tmp_path / "tok.json")
    assert vault.set_game("g1", hash_token("aaa"), {0: hash_token("seat")})
    with mock.patch("os.replace", side_effect=OSError("full")):
        assert vault.set_game("g1", hash_token("bbb"), {}) is False
    assert vault.get("g1")["host"] == hash_token("bbb")
    assert TokenVault(tmp_path / "tok.json").get("g1")["host"] == hash_token("aaa")
    with mock.patch("os.replace", side_effect=OSError("full")):
        assert vault.remove_game("g1") is False
    assert vault.get("g1") is None
    assert vault.set_game("g2", hash_token("ccc"), {})  # the disk has room again
    again = TokenVault(tmp_path / "tok.json")
    assert again.get("g1") is None and again.get("g2")["host"] == hash_token("ccc")


# ------------------------------------------------------------------ server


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
        payload = resp.read()
        status = resp.status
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


def _make_game(server, model_id):
    settings = {"players": 2, "territories": 12, "regions": 3, "messages_per_turn": 0,
                "public_messages_per_turn": 0, "pacts": False, "talk_question": False}
    status, game = server.request("POST", "/api/games",
                                  {"settings": settings,
                                   "seats": [{"kind": "llm", "name": "Ann", "model_id": model_id},
                                             {"kind": "bot", "bot": "greedy", "name": "Bob"}]},
                                  token=server.admin)
    assert status == 201, game
    return game


@T
def test_server_running_game_keeps_its_model_after_removal_then_continue_refuses(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            _, added = server.request("POST", "/api/models", token=server.admin,
                                      body={"name": "pretend", "url": pretend.url, "model": "pretend-good"})
            game = _make_game(server, added["id"])
            assert server.request("POST", f"/api/games/{game['id']}/pause",
                                  token=game["host_token"])[0] == 200
            server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)
            # the runner still holds the model object: resume goes on
            assert server.request("POST", f"/api/games/{game['id']}/resume",
                                  token=game["host_token"])[0] == 200
            # after a stop, a rebuild must refuse until /replace
            assert server.request("POST", f"/api/games/{game['id']}/stop",
                                  token=game["host_token"])[0] == 200
            status, body = server.request("POST", f"/api/games/{game['id']}/continue",
                                          token=game["host_token"])
            assert status == 409 and body["error"]["code"] == "model_gone", body
            status, _ = server.request("POST", f"/api/games/{game['id']}/replace",
                                       {"seat": 0, "spec": {"kind": "bot", "name": "Ann", "bot": "greedy"}},
                                       token=game["host_token"])
            assert status == 200
            assert server.request("POST", f"/api/games/{game['id']}/continue",
                                  token=game["host_token"])[0] == 200
        finally:
            server.stop()


@T
def test_server_fork_with_removed_model_starts_paused_and_replace_allows_resume(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            _, added = server.request("POST", "/api/models", token=server.admin,
                                      body={"name": "pretend", "url": pretend.url, "model": "pretend-good"})
            game = _make_game(server, added["id"])
            assert server.request("POST", f"/api/games/{game['id']}/pause",
                                  token=game["host_token"])[0] == 200
            server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)
            record = server.httpd.find(game["id"])
            status, copy = server.request("POST", f"/api/games/{game['id']}/fork",
                                          body={"event_no": len(record.game.events)},
                                          token=game["host_token"])
            assert status == 201, copy
            status, view = server.request("GET", f"/api/games/{copy['id']}", token=copy["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
            status, body = server.request("POST", f"/api/games/{copy['id']}/resume",
                                          token=copy["host_token"])
            assert status == 409 and body["error"]["code"] == "model_gone", body
            status, _ = server.request("POST", f"/api/games/{copy['id']}/replace",
                                       {"seat": 0, "spec": {"kind": "bot", "name": "Ann", "bot": "greedy"}},
                                       token=copy["host_token"])
            assert status == 200
            assert server.request("POST", f"/api/games/{copy['id']}/resume",
                                  token=copy["host_token"])[0] == 200
        finally:
            server.stop()
