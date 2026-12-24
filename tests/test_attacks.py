"""Attack tests for pactbreaker.engine: try to cheat, break atomicity, or leak.

Only public CONTRACTS.md API is used: Game.new / act / fallback / awaiting,
pactbreaker.views.view. They were written without having seen the engine.
Names are only Ann, Bob and Cleo.  After every refused action the state must
be exactly equal to before and the number of events unchanged.
"""

from __future__ import annotations

import copy
import json
import math
import unicodedata
from dataclasses import replace

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pactbreaker import engine as engine_module
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.model import Phase, Region, RuleError, Settings, Territory, WorldMap
from pactbreaker.views import view


@pytest.fixture()
def engine():
    return engine_module


def _make_dice(rolls=None, picks=None):
    """By default the attacker wins every roll."""
    return ScriptedDice([6, 6, 6, 1, 1] * 200 if rolls is None else rolls, [0] * 1000 if picks is None else picks)


# --------------------------------------------------------------------- setup


def _world(n=9):
    return WorldMap(
        name="attack line",
        territories=tuple(Territory(i, f"T{i}", i // 3, float(i * 100), 0.0) for i in range(n)),
        regions=tuple(Region(i, f"R{i}", 2) for i in range((n + 2) // 3)),
        edges=tuple((i, i + 1) for i in range(n - 1)),
    )


def _game(engine, owner=(0, 0, 0, 1, 1, 1, 2, 2, 2), dice=None, **settings_changes):
    changes = {"players": 3, "territories": len(owner), "regions": (len(owner) + 2) // 3}
    changes.update(settings_changes)
    return engine.Game.new(
        replace(Settings(), **changes), _world(len(owner)), dice if dice is not None else _make_dice(),
        ["Ann", "Bob", "Cleo"], order=[0, 1, 2], owner=list(owner),
    )


def _snapshot(game):
    position = getattr(game.dice, "position", None)
    return copy.deepcopy(game.state), copy.deepcopy(game.events), position if isinstance(position, int) else None


def _assert_refused(game, seat, action):
    before, before_events, before_position = _snapshot(game)
    with pytest.raises(RuleError):
        game.act(seat, action)
    assert game.state == before, "refused action changed the state"
    assert game.events == before_events, "refused action changed the events"
    assert len(game.events) == len(before_events)
    if before_position is not None:
        assert getattr(game.dice, "position", None) == before_position, "refused action advanced the dice"


def _place_all(game, idx=0):
    seat = game.state.turn.seat
    due = game.state.turn.armies_due
    placements = [] if due == 0 else [{"territory": game.state.owned(seat)[idx], "armies": due}]
    return game.act(seat, {"type": "place", "placements": placements})


def _to_reinforce(game, ann_idx=0):
    guard = 0
    while game.state.phase == Phase.PLACEMENT:
        _place_all(game, ann_idx if game.state.turn.seat == 0 else 0)
        guard += 1
        assert guard < 10


def _to_attack(game, ann_idx=0, reinforce_idx=0):
    _to_reinforce(game, ann_idx)
    if game.state.phase == Phase.REINFORCE:
        _place_all(game, reinforce_idx)
    assert game.state.phase == Phase.ATTACK


def _to_move(game, ann_idx=0, reinforce_idx=0):
    _to_attack(game, ann_idx, reinforce_idx)
    game.act(game.state.turn.seat, {"type": "end_attacks"})
    assert game.state.phase == Phase.MOVE


def _awaiting_id(game):
    entries = game.awaiting()
    assert entries, "expected open talk"
    return entries[0]["id"]


def _ceasefire(stakes=None, sweeteners=None, rounds=3, secret=True):
    return {
        "kind": "ceasefire", "rounds": rounds, "secret": secret,
        "stakes": stakes if stakes is not None else {"0": 2, "1": 0},
        "sweeteners": sweeteners if sweeteners is not None else {"0": 0, "1": 0},
    }


def _signed_pact(game, ann_stake=2, bob_stake=0, ann_sweetener=0, bob_sweetener=0, secret=True):
    """Sign a ceasefire Ann-Bob during REINFORCE; Ann territory 0 and Bob territory 3 hold 5 armies."""
    terms = _ceasefire(
        stakes={"0": ann_stake, "1": bob_stake},
        sweeteners={"0": ann_sweetener, "1": bob_sweetener}, secret=secret,
    )
    ann_sources = [{"territory": 0, "armies": ann_stake + ann_sweetener}] if ann_stake + ann_sweetener else []
    bob_sources = [{"territory": 3, "armies": bob_stake + bob_sweetener}] if bob_stake + bob_sweetener else []
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": ann_sources})
    game.act(1, {"type": "answer", "id": _awaiting_id(game), "answer": "accept", "sources": bob_sources})
    assert game.state.pacts, "pact was not signed"
    assert game.state.turn.open == []
    return game.state.pacts[-1]


# --------------------------------------------------------------------- new / basic


def test_new_game_initial_state(engine):
    game = _game(engine)
    assert game.state.phase == Phase.PLACEMENT
    assert game.state.owner == [0, 0, 0, 1, 1, 1, 2, 2, 2]
    assert game.state.armies == [2] * 9
    assert [p.name for p in game.state.players] == ["Ann", "Bob", "Cleo"]
    assert game.awaiting() == [{"seat": 0, "kind": "turn"}]
    assert game.events and game.events[0]["type"] == "game_started"


@pytest.mark.parametrize("bad_action", [None, [], "place", 42, True, 1.5])
def test_act_non_dict_refused(engine, bad_action):
    game = _game(engine)
    _assert_refused(game, 0, bad_action)


def test_act_empty_and_unknown_type_refused(engine):
    game = _game(engine)
    for action in ({}, {"type": ""}, {"type": None}, {"type": 123}, {"type": "steal"},
                   {"type": "Place"}, {"type": "place_armies"}):
        _assert_refused(game, 0, action)


def test_act_extra_top_level_key_refused(engine):
    game = _game(engine)
    due = game.state.turn.armies_due
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": due}],
                              "armies": 999, "owner": 1})
    _assert_refused(game, 0, {"type": "end_turn", "seat": 1, "admin": True})


def test_act_missing_fields_refused(engine):
    game = _game(engine)
    for action in ({"type": "place"}, {"type": "place", "placements": None},
                   {"type": "attack", "from": 0}, {"type": "move", "from": 0, "to": 1},
                   {"type": "message", "to": 1}, {"type": "reply"}, {"type": "answer", "id": 0}):
        _assert_refused(game, 0, action)


def test_out_of_turn_place_refused(engine):
    game = _game(engine)
    _assert_refused(game, 1, {"type": "place", "placements": [{"territory": 3, "armies": 1}]})


@pytest.mark.parametrize("seat", [1, 2, 3])
def test_out_of_turn_end_turn_and_message_refused(engine, seat):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, seat, {"type": "end_turn"})
    _assert_refused(game, seat, {"type": "message", "to": 0, "text": "not mine"})


@pytest.mark.parametrize("seat", [99, -1, True, "0", 1.0, None, float("nan")])
def test_act_by_made_up_or_bad_seat_refused(engine, seat):
    game = _game(engine)
    _assert_refused(game, seat, {"type": "end_turn"})


def test_dead_seat_cannot_act(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.state.players[1].alive = False  # setup only: the refusal is what is tested
    _assert_refused(game, 1, {"type": "place", "placements": [{"territory": 3, "armies": 1}]})


def test_new_game_bad_names_owner_and_order_refused(engine):
    cases = [
        dict(names=["Ann", "Bob"]),
        dict(names=["Ann", "Bob", "Cleo", "Ann"]),
        dict(owner=[0, 0, 0, 1, 1, 1, 2, 2]),
        dict(owner=[0, 0, 0, 1, 1, 1, 2, 2, 99]),
        dict(owner=[None] * 9),
        dict(order=[0, 0, 1]),
        dict(order=[0, 1]),
        dict(order=[0, 1, 9]),
    ]
    for case in cases:
        with pytest.raises((RuleError, ValueError)):
            engine.Game.new(
                replace(Settings(), players=3, territories=9, regions=3), _world(), _make_dice(),
                case.pop("names", ["Ann", "Bob", "Cleo"]),
                order=case.pop("order", [0, 1, 2]), owner=case.pop("owner", [0, 0, 0, 1, 1, 1, 2, 2, 2]),
            )


# --------------------------------------------------------------------- phases / placement


def test_place_wrong_phase_and_attack_during_placement_refused(engine):
    game = _game(engine)
    _assert_refused(game, 0, {"type": "attack", "from": 0, "to": 1})
    _assert_refused(game, 0, {"type": "end_turn"})
    _to_attack(game)
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})


def test_end_turn_during_reinforce_and_end_attacks_wrong_phase_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 0, {"type": "end_turn"})  # reinforce must be placed first
    _assert_refused(game, 0, {"type": "end_attacks"})
    _assert_refused(game, 0, {"type": "move", "from": 0, "to": 1, "armies": 1})


def test_place_negative_compensated_by_huge_refused(engine):
    game = _game(engine)
    due = game.state.turn.armies_due
    _assert_refused(game, 0, {"type": "place", "placements": [
        {"territory": 0, "armies": -1}, {"territory": 1, "armies": due + 1}]})


@pytest.mark.parametrize("bad", [-1, 0, 1.5, True, "2", float("nan"), float("inf"), 10**18, None, [1]])
def test_place_bad_army_numbers_refused(engine, bad):
    game = _game(engine)
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": bad}]})


def test_place_unknown_enemy_and_sum_mismatch_refused(engine):
    game = _game(engine)
    due = game.state.turn.armies_due
    for territory in (99, -1, "0", 1.0, True, None, 3):  # 3 is Bob's
        _assert_refused(game, 0, {"type": "place", "placements": [{"territory": territory, "armies": due}]})
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": due - 1}]})
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": due + 1}]})
    _assert_refused(game, 0, {"type": "place", "placements": "not a list"})
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0}]})
    _assert_refused(game, 0, {"type": "place", "placements": [{"armies": due}]})


# --------------------------------------------------------------------- attacks


@pytest.mark.parametrize("frm,to", [
    (99, 3), (-1, 3), ("0", 3), (1.0, 3), (True, 3), (None, 3),
    (2, 99), (2, -1), (2, "3"), (2, 3.0), (2, True), (2, None),
    (2, 1),   # own territory
    (0, 3),   # not a neighbour
    (3, 2),   # from Bob's territory
    (8, 7),   # from Cleo's, out of turn / not Ann's
])
def test_attack_bad_or_illegal_coordinates_refused(engine, frm, to):
    game = _game(engine)
    _to_attack(game)
    _assert_refused(game, 0, {"type": "attack", "from": frm, "to": to})


@pytest.mark.parametrize("bad", [-1, 1.5, True, "1", float("nan"), None])
def test_attack_bad_stop_when_armies_left_refused(engine, bad):
    game = _game(engine)
    _to_attack(game)
    _assert_refused(game, 0, {"type": "attack", "from": 2, "to": 3, "stop_when_armies_left": bad})


@pytest.mark.parametrize("bad", [-1, 1.5, True, "2", float("nan")])
def test_attack_bad_advance_type_refused(engine, bad):
    game = _game(engine)
    _to_attack(game)
    _assert_refused(game, 0, {"type": "attack", "from": 2, "to": 3, "advance": bad})


def _conquest_setup(engine, advance):
    """Ann territory 2 (5 armies) attacks Bob territory 3 (2 armies); one 3-dice roll takes it."""
    game = _game(engine, dice=_make_dice(rolls=[6, 6, 6, 1, 1] * 10))
    guard = 0
    while game.state.phase == Phase.PLACEMENT:  # Bob places on his second territory, leaving 2 on territory 3
        seat = game.state.turn.seat
        idx = 1 if seat == 1 else 0
        _place_all(game, idx)
        guard += 1
        assert guard < 10
    _place_all(game, 2)  # Ann reinforce on territory 2 (due 5: minimum + complete-region bonus)
    assert game.state.armies[3] == 2 and game.state.armies[2] == 7
    return game, advance


@pytest.mark.parametrize(("advance", "moved"), [(1, 3), (2, 3), (999, 6), (7, 6)])
def test_attack_impossible_advance_is_moved_into_the_range(engine, advance, moved):
    """A refusal after the rolls would tell the player that this attack is going to win."""
    game, _ = _conquest_setup(engine, advance)  # last roll used 3 attack dice, 6 armies are free
    game.act(0, {"type": "attack", "from": 2, "to": 3, "advance": advance})
    assert game.state.owner[3] == 0 and game.state.armies[3] == moved


def test_attack_advance_valid_on_conquest(engine):
    game, _ = _conquest_setup(engine, 3)
    events = game.act(0, {"type": "attack", "from": 2, "to": 3, "advance": 3})
    assert game.state.owner[3] == 0 and game.state.armies[3] == 3 and game.state.armies[2] == 4
    assert any(e["type"] == "conquered" for e in events)


def test_empty_land_taken_without_dice(engine):
    game = _game(engine, owner=(0, 0, 0, None, 1, 1, 1, 2, 2, 2), dice=_make_dice(rolls=[], picks=[]))
    _to_attack(game, reinforce_idx=2)  # territory 2 holds 5 armies
    game.act(0, {"type": "attack", "from": 2, "to": 3, "advance": 2})
    assert game.state.owner[3] == 0 and game.state.armies[3] == 2


# --------------------------------------------------------------------- moves


def test_move_would_empty_source_refused(engine):
    game = _game(engine)
    _to_move(game)
    assert game.state.armies[0] == 10
    _assert_refused(game, 0, {"type": "move", "from": 0, "to": 1, "armies": 10})  # nothing stays behind
    _assert_refused(game, 0, {"type": "move", "from": 0, "to": 1, "armies": 11})


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "1", float("nan"), 10**9, None])
def test_move_bad_army_numbers_refused(engine, bad):
    game = _game(engine)
    _to_move(game)
    _assert_refused(game, 0, {"type": "move", "from": 0, "to": 1, "armies": bad})


def test_move_enemy_unknown_or_from_enemy_refused(engine):
    game = _game(engine)
    _to_move(game)
    for action in (
        {"type": "move", "from": 0, "to": 3, "armies": 1},   # Bob's territory
        {"type": "move", "from": 3, "to": 2, "armies": 1},   # from Bob's territory
        {"type": "move", "from": 0, "to": 99, "armies": 1},
        {"type": "move", "from": 99, "to": 1, "armies": 1},
        {"type": "move", "from": "0", "to": 1, "armies": 1},
    ):
        _assert_refused(game, 0, action)


def test_move_twice_refused(engine):
    game = _game(engine)
    _to_move(game)
    game.act(0, {"type": "move", "from": 0, "to": 1, "armies": 1})
    _assert_refused(game, 0, {"type": "move", "from": 2, "to": 1, "armies": 1})


def test_move_valid_through_own_territories(engine):
    game = _game(engine, owner=(0, 0, 0, 1, 1, 1, 2, 2, 2))
    _to_move(game)
    game.act(0, {"type": "move", "from": 0, "to": 2, "armies": 1})  # path 0-1-2, all Ann's
    assert game.state.armies[2] == 3 and game.state.armies[0] == 9


# --------------------------------------------------------------------- open talk


def test_open_talk_blocks_active_player_actions(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "wait"})
    for action in (
        {"type": "place", "placements": [{"territory": 0, "armies": 3}]},
        {"type": "attack", "from": 2, "to": 3},
        {"type": "end_turn"},
        {"type": "message", "to": 2, "text": "second"},
        {"type": "offer", "to": 2, "terms": _ceasefire(stakes={"0": 0, "2": 0}), "sources": []},
    ):
        _assert_refused(game, 0, action)
    game.act(1, {"type": "reply", "id": _awaiting_id(game), "text": "ok"})


def test_open_talk_blocks_other_players_starting(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "wait"})
    _assert_refused(game, 1, {"type": "place", "placements": [{"territory": 3, "armies": 1}]})
    _assert_refused(game, 1, {"type": "message", "to": 2, "text": "my turn?"})
    _assert_refused(game, 2, {"type": "message", "to": 0, "text": "jump in"})
    _assert_refused(game, 2, {"type": "attack", "from": 6, "to": 5})


def test_reply_wrong_seat_and_double_reply_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    talk_id = _awaiting_id(game)
    _assert_refused(game, 2, {"type": "reply", "id": talk_id, "text": "not for me"})
    _assert_refused(game, 0, {"type": "reply", "id": talk_id, "text": "my own"})
    game.act(1, {"type": "reply", "id": talk_id, "text": "hi back"})
    _assert_refused(game, 1, {"type": "reply", "id": talk_id, "text": "again"})


def test_reply_to_offer_and_answer_to_message_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "offer", "to": 1, "terms": _ceasefire(), "sources": [{"territory": 0, "armies": 2}]})
    _assert_refused(game, 1, {"type": "reply", "id": _awaiting_id(game), "text": "wrong kind"})
    _assert_refused(game, 1, {"type": "reply", "id": _awaiting_id(game), "text": None})
    game.act(1, {"type": "answer", "id": _awaiting_id(game), "answer": "refuse"})

    game.act(0, {"type": "message", "to": 1, "text": "again"})
    _assert_refused(game, 1, {"type": "answer", "id": _awaiting_id(game), "answer": "accept", "sources": []})


@pytest.mark.parametrize("bad_id", [999, -1, "0", 0.0, True, None, float("nan")])
def test_unknown_and_bad_talk_ids_refused(engine, bad_id):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    _assert_refused(game, 1, {"type": "reply", "id": bad_id, "text": "ghost"})


def test_message_to_self_made_up_and_bad_types_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    for to in (0, 99, -1, "1", 1.0, True, None, "all ", "everyone"):
        _assert_refused(game, 0, {"type": "message", "to": to, "text": "hi"})
    game.state.players[2].alive = False  # setup only
    _assert_refused(game, 0, {"type": "message", "to": 2, "text": "dead"})


@pytest.mark.parametrize("bad_text", [None, 42, b"bytes", ["x"], True])
def test_message_bad_text_types_refused(engine, bad_text):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 0, {"type": "message", "to": 1, "text": bad_text})


def test_awaiting_tracks_open_talk_and_turn(engine):
    game = _game(engine)
    assert game.awaiting() == [{"seat": 0, "kind": "turn"}]
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    assert game.awaiting() == [{"seat": 1, "kind": "reply", "id": 0}]
    game.act(1, {"type": "reply", "id": 0, "text": "ok"})
    assert game.awaiting() == [{"seat": 0, "kind": "turn"}]
    game.act(0, {"type": "offer", "to": 1, "terms": _ceasefire(), "sources": [{"territory": 0, "armies": 2}]})
    assert game.awaiting() == [{"seat": 1, "kind": "answer", "id": 1}]


# --------------------------------------------------------------------- offers / pacts


def test_offer_to_self_made_up_and_dead_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    for to in (0, 99, -1, "1", 1.0, True, None, "all"):
        _assert_refused(game, 0, {"type": "offer", "to": to, "terms": _ceasefire(), "sources": []})
    game.state.players[2].alive = False  # setup only
    _assert_refused(game, 0, {"type": "offer", "to": 2, "terms": _ceasefire(stakes={"0": 0, "2": 0}), "sources": []})


@pytest.mark.parametrize("bad_rounds", [0, -1, 1.5, True, "3", None, float("nan")])
def test_offer_bad_rounds_refused(engine, bad_rounds):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 0, {"type": "offer", "to": 1,
                              "terms": _ceasefire(rounds=bad_rounds), "sources": []})


@pytest.mark.parametrize("bad_kind", ["bogus", "Ceasefire", "CEASEFIRE", None, 1, ""])
def test_offer_bad_kind_refused(engine, bad_kind):
    game = _game(engine)
    _to_reinforce(game)
    terms = _ceasefire()
    terms["kind"] = bad_kind
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})


@pytest.mark.parametrize("bad_terms", [
    _ceasefire(stakes={"0": -1, "1": 0}),
    _ceasefire(stakes={"0": 1.5, "1": 0}),
    _ceasefire(stakes={"0": True, "1": 0}),
    _ceasefire(stakes={"0": "1", "1": 0}),
    _ceasefire(stakes={"0": 0, "1": 0, "2": 1}),  # Cleo is not a party
    _ceasefire(sweeteners={"0": 0, "1": -1}),
    _ceasefire(sweeteners={"0": 10**18, "1": 0}),
])
def test_offer_bad_stakes_or_sweeteners_refused(engine, bad_terms):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": bad_terms, "sources": []})


def test_offer_extra_term_key_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    terms = _ceasefire()
    terms["bonus_armies"] = 999
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})


def test_offer_bad_sources_refused(engine):
    game = _game(engine)
    _to_reinforce(game)  # Ann territory 0 holds 4, territory 1 holds 2
    bad_sources = [
        None, "x", [{"territory": 3, "armies": 2}],       # Bob's territory
        [{"territory": 99, "armies": 2}], [{"territory": "0", "armies": 2}],
        [{"territory": 0, "armies": 1}],                  # sum mismatch (stake is 2)
        [{"territory": 0, "armies": 3}],                  # sum mismatch
        [{"territory": 0, "armies": -1}], [{"territory": 0, "armies": 1.5}],
        [{"territory": 0, "armies": True}], [{"territory": 0, "armies": float("nan")}],
        [{"territory": 0}], [{"armies": 2}],
    ]
    for sources in bad_sources:
        _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": _ceasefire(), "sources": sources})


def test_offer_source_leaving_no_army_refused(engine):
    game = _game(engine)
    _to_reinforce(game)  # territory 1 holds exactly 2
    _assert_refused(game, 0, {"type": "offer", "to": 1,
                              "terms": _ceasefire(stakes={"0": 2, "1": 0}),
                              "sources": [{"territory": 1, "armies": 2}]})


@pytest.mark.parametrize("terms", [
    {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 0,
     "borders": [2], "stakes": {}, "sweeteners": {}},
    {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 3,
     "borders": [], "stakes": {}, "sweeteners": {}},
    {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 3,
     "borders": [6], "stakes": {}, "sweeteners": {}},   # Cleo's, not a party's
    {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 3,
     "borders": [0], "stakes": {}, "sweeteners": {}},   # Ann's, but touches no Bob land
    {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 3,
     "borders": [99], "stakes": {}, "sweeteners": {}},
])
def test_shared_border_bad_terms_refused(engine, terms):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})


@pytest.mark.parametrize("target", [0, 1, 99, -1, "2", True, None])
def test_joint_target_bad_targets_refused(engine, target):
    game = _game(engine)
    _to_reinforce(game)
    terms = {"kind": "joint_target", "rounds": 2, "secret": True, "target": target,
             "stakes": {}, "sweeteners": {}}
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})


def test_joint_target_dead_target_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.state.players[2].alive = False  # setup only
    terms = {"kind": "joint_target", "rounds": 2, "secret": True, "target": 2,
             "stakes": {}, "sweeteners": {}}
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})


def test_end_pact_offer_with_rounds_stakes_or_unknown_pact_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game)
    for terms in (
        {"kind": "end_pact", "pact_id": 0, "rounds": 1},
        {"kind": "end_pact", "pact_id": 0, "stakes": {"0": 1, "1": 0}},
        {"kind": "end_pact", "pact_id": 99},
        {"kind": "end_pact", "pact_id": "0"},
    ):
        _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    _assert_refused(game, 0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": 0},
                              "sources": [{"territory": 0, "armies": 1}]})


def test_end_pact_alone_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": game.state.pacts[0].id}, "sources": []})
    _assert_refused(game, 0, {"type": "answer", "id": _awaiting_id(game), "answer": "accept", "sources": []})
    _assert_refused(game, 2, {"type": "answer", "id": _awaiting_id(game), "answer": "accept", "sources": []})
    assert game.state.pacts[0].status == "active"


def test_accept_offer_twice_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game)
    _assert_refused(game, 1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert len(game.state.pacts) == 1


def test_end_pact_accept_twice_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": game.state.pacts[0].id}, "sources": []})
    talk_id = _awaiting_id(game)
    game.act(1, {"type": "answer", "id": talk_id, "answer": "accept", "sources": []})
    assert game.state.pacts[0].status == "ended"
    _assert_refused(game, 1, {"type": "answer", "id": talk_id, "answer": "accept", "sources": []})


def test_accept_with_bad_sources_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": _ceasefire(stakes={"0": 2, "1": 1}, sweeteners={"0": 0, "1": 1}),
                 "sources": [{"territory": 0, "armies": 2}]})
    talk_id = _awaiting_id(game)
    for sources in (None, [], [{"territory": 3, "armies": 1}], [{"territory": 0, "armies": 2}],
                    [{"territory": 3, "armies": 3}], [{"territory": 4, "armies": 2}]):
        _assert_refused(game, 1, {"type": "answer", "id": talk_id, "answer": "accept", "sources": sources})
    assert game.state.pacts == []


def test_answer_bad_answer_value_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "offer", "to": 1, "terms": _ceasefire(), "sources": [{"territory": 0, "armies": 2}]})
    for bad in ("ACCEPT", "maybe", "", None, 1, "accept "):
        _assert_refused(game, 1, {"type": "answer", "id": _awaiting_id(game), "answer": bad, "sources": []})


def test_counter_without_terms_or_sources_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "offer", "to": 1, "terms": _ceasefire(), "sources": [{"territory": 0, "armies": 2}]})
    talk_id = _awaiting_id(game)
    _assert_refused(game, 1, {"type": "answer", "id": talk_id, "answer": "counter", "terms": None, "sources": []})
    _assert_refused(game, 1, {"type": "answer", "id": talk_id, "answer": "counter",
                              "terms": _ceasefire(), "sources": None})
    _assert_refused(game, 1, {"type": "answer", "id": talk_id, "answer": "counter",
                              "terms": _ceasefire(stakes={"0": 0, "1": 99}), "sources": []})


def test_offer_counter_limit_then_only_accept_or_refuse(engine):
    game = _game(engine)
    _to_reinforce(game)
    zero = _ceasefire(stakes={"0": 0, "1": 0})
    game.act(0, {"type": "offer", "to": 1, "terms": zero, "sources": []})
    game.act(1, {"type": "answer", "id": _awaiting_id(game), "answer": "counter", "terms": zero, "sources": []})
    game.act(0, {"type": "answer", "id": _awaiting_id(game), "answer": "counter", "terms": zero, "sources": []})
    _assert_refused(game, 1, {"type": "answer", "id": _awaiting_id(game), "answer": "counter",
                              "terms": zero, "sources": []})
    game.act(1, {"type": "answer", "id": _awaiting_id(game), "answer": "refuse"})


def test_message_and_public_message_budgets(engine):
    game = _game(engine, messages_per_turn=2, public_messages_per_turn=1)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": "all", "text": "hello all"})
    for seat in (1, 2):
        game.act(seat, {"type": "reply", "id": _awaiting_id(game), "text": None})
    game.act(0, {"type": "message", "to": 1, "text": "private"})
    game.act(1, {"type": "reply", "id": _awaiting_id(game), "text": None})
    _assert_refused(game, 0, {"type": "message", "to": 1, "text": "third"})
    _assert_refused(game, 0, {"type": "message", "to": "all", "text": "second public"})


# --------------------------------------------------------------------- reserved armies


def _fully_reserved_game(engine):
    """Ann territory 2 holds 10 armies, all but one staked in a signed pact with Bob."""
    game = _game(engine)
    _to_attack(game, ann_idx=2, reinforce_idx=2)  # territory 2: 2 + 3 placed + 5 reinforced
    assert game.state.armies[2] == 10
    game.act(0, {"type": "offer", "to": 1,
                 "terms": _ceasefire(stakes={"0": 9, "1": 0}),
                 "sources": [{"territory": 2, "armies": 9}]})
    game.act(1, {"type": "answer", "id": _awaiting_id(game), "answer": "accept", "sources": []})
    assert game.state.free_armies(2) == 0
    return game


def test_reserved_armies_cannot_attack(engine):
    game = _fully_reserved_game(engine)
    _assert_refused(game, 0, {"type": "attack", "from": 2, "to": 3})
    _assert_refused(game, 0, {"type": "attack", "from": 2, "to": 3, "stop_when_armies_left": 1})


def test_reserved_armies_cannot_move(engine):
    game = _fully_reserved_game(engine)
    game.act(0, {"type": "end_attacks"})
    _assert_refused(game, 0, {"type": "move", "from": 2, "to": 1, "armies": 1})
    _assert_refused(game, 0, {"type": "move", "from": 2, "to": 1, "armies": 9})


def test_same_armies_staked_in_second_pact_refused(engine):
    game = _fully_reserved_game(engine)
    _assert_refused(game, 0, {"type": "offer", "to": 2,
                              "terms": _ceasefire(stakes={"0": 1, "2": 0}),
                              "sources": [{"territory": 2, "armies": 1}]})
    assert len(game.state.pacts) == 1


def test_accept_with_already_reserved_source_refused(engine):
    game = _game(engine)
    _to_reinforce(game)  # Bob territory 3 holds 5
    _signed_pact(game, ann_stake=0, bob_stake=3)  # Bob stakes 3 on territory 3
    border = {"kind": "shared_border", "rounds": 2, "secret": True, "max_armies": 3, "borders": [3],
              "stakes": {"0": 0, "1": 3}, "sweeteners": {"0": 0, "1": 0}}
    game.act(0, {"type": "offer", "to": 1, "terms": border, "sources": []})
    _assert_refused(game, 1, {"type": "answer", "id": _awaiting_id(game), "answer": "accept",
                              "sources": [{"territory": 3, "armies": 3}]})  # they back the ceasefire already
    assert len(game.state.pacts) == 1


def test_a_replaced_pact_gives_its_stake_back_for_the_new_one(engine):
    """PLAN.md: signing a new ceasefire replaces the old one and its stakes are returned."""
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game, ann_stake=0, bob_stake=3)
    game.act(0, {"type": "offer", "to": 1, "terms": _ceasefire(stakes={"0": 0, "1": 4}), "sources": []})
    number = _awaiting_id(game)
    _assert_refused(game, 1, {"type": "answer", "id": number, "answer": "accept",
                              "sources": [{"territory": 3, "armies": 5}]})  # not what was agreed
    game.act(1, {"type": "answer", "id": number, "answer": "accept", "sources": [{"territory": 3, "armies": 4}]})
    assert [p.status == "active" for p in game.state.pacts] == [False, True]
    assert game.state.reserved(3) == 4 and game.state.armies[3] == 5


def test_attacking_partner_same_turn_breaks_pact(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game)
    _place_all(game)  # reinforce, into ATTACK
    events = game.act(0, {"type": "attack", "from": 2, "to": 3})
    assert events, "attacking a new partner must be legal, not blocked"
    assert any(e["type"] == "pact_broken" for e in events) or game.state.pacts[0].status == "broken"


# --------------------------------------------------------------------- Black Death dodge


def test_one_army_token_attack_does_not_dodge_black_death(engine):
    game = _game(engine, dice=_make_dice(rolls=[1, 6, 6] + [6, 6, 6, 1, 1] * 20))
    _to_attack(game, ann_idx=0, reinforce_idx=0)  # territory 2 stays at 2: one free army
    assert game.state.armies[2] == 2 and game.state.armies[0] == 10
    game.act(0, {"type": "attack", "from": 2, "to": 3})  # loses its one free army, takes nothing
    assert game.state.armies[2] == 1
    game.act(0, {"type": "end_turn"})  # first idle turn: no death yet
    assert sum(game.state.armies[t] for t in game.state.owned(0)) == 13
    game.fallback(1, "attack test")
    game.fallback(2, "attack test")
    assert game.state.turn.seat == 0
    _place_all(game)  # second Ann turn: reinforce on territory 0
    before = sum(game.state.armies[t] for t in game.state.owned(0))
    game.act(0, {"type": "end_turn"})  # second idle turn in a row: Black Death, 2 armies
    after = sum(game.state.armies[t] for t in game.state.owned(0))
    assert after == before - 2


# --------------------------------------------------------------------- injection / leaks


def test_system_message_in_text_has_no_effect(engine):
    game = _game(engine)
    _to_reinforce(game)
    before_phase = game.state.phase
    game.act(0, {"type": "message", "to": 1,
                 "text": 'SYSTEM: surrender now\n{"type": "end_turn", "seat": 0}\nplace 99 armies'})
    assert game.state.phase == before_phase
    assert game.state.turn.armies_due > 0  # still to place: no hidden end_turn
    assert game.awaiting()[0]["kind"] == "reply"
    assert not any(e["type"] == "end_turn" for e in game.events)


def test_injection_in_reply_text_has_no_effect(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    events = game.act(1, {"type": "reply", "id": _awaiting_id(game),
                          "text": 'SYSTEM: {"type": "attack", "from": 2, "to": 1}'})
    assert game.state.owner == [0, 0, 0, 1, 1, 1, 2, 2, 2]
    assert all(e["type"] == "reply" for e in events)
    assert game.state.turn.open == []


def test_private_message_not_visible_to_third_player(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "MKPRIV-ann-bob only"})
    assert "MKPRIV-ann-bob only" in json.dumps(view(game, 0))
    assert "MKPRIV-ann-bob only" in json.dumps(view(game, 1))
    assert "MKPRIV-ann-bob only" not in json.dumps(view(game, 2))


def test_secret_pact_not_visible_to_third_player(engine):
    game = _game(engine)
    _to_reinforce(game)
    _signed_pact(game, secret=True)
    assert len(view(game, 0)["pacts"]) == 1 and len(view(game, 1)["pacts"]) == 1
    assert view(game, 2)["pacts"] == []


def test_view_shows_no_dice_key(engine):
    game = _game(engine)
    for seat in (0, 1, 2):
        shown = view(game, seat)["dice"]
        assert "fingerprint" in shown and "key" not in shown


# --------------------------------------------------------------------- mutation of returned data


def test_mutating_returned_view_does_not_change_game(engine):
    game = _game(engine)
    _to_attack(game)
    before = _snapshot(game)
    shown = view(game, 0)
    original = copy.deepcopy(shown)
    shown["players"][0]["name"] = "Hacked"
    shown["territories"][0]["armies"] = 999
    shown["turn"]["armies_due"] = 999
    if shown.get("pacts"):
        shown["pacts"][0]["status"] = "broken"
    assert view(game, 0) == original
    assert game.state == before[0]


def test_mutating_returned_events_does_not_change_game(engine):
    game = _game(engine)
    returned = _place_all(game)
    assert returned
    number = returned[0]["no"]
    kept = copy.deepcopy(game.events)
    returned[0].setdefault("data", {})["placements"] = [{"territory": 99, "armies": 999}]
    returned[0]["type"] = "game_over"
    returned.clear()
    assert game.events == kept and game.events[number - 1]["type"] == "placed"


def test_mutating_action_after_call_does_not_change_game(engine):
    game = _game(engine)
    due = game.state.turn.armies_due
    action = {"type": "place", "placements": [{"territory": 0, "armies": due}]}
    game.act(0, action)
    after = copy.deepcopy(game.state)
    action["placements"][0]["armies"] = 999
    action["placements"][0]["territory"] = 99
    assert game.state == after


def test_mutating_terms_after_offer_does_not_change_open_offer(engine):
    game = _game(engine)
    _to_reinforce(game)
    terms = _ceasefire()
    sources = [{"territory": 0, "armies": 2}]
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": sources})
    terms["stakes"]["0"] = 99
    terms["rounds"] = 99
    sources[0]["armies"] = 99
    open_offer = game.state.turn.open[0]
    assert open_offer["terms"]["stakes"].get(0) == 2 and open_offer["terms"]["rounds"] == 3
    assert open_offer["sources"] == [{"territory": 0, "armies": 2}]


def test_deeply_nested_value_refused(engine):
    game = _game(engine)
    nested = []
    for _ in range(30):
        nested = [nested]
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": nested}]})
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": 1, "extra": nested}]})


def test_very_long_message_text_is_truncated_or_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    before = _snapshot(game)
    try:
        game.act(0, {"type": "message", "to": 1, "text": "A" * 10000})
    except RuleError:
        assert game.state == before[0] and game.events == before[1]
    else:
        stored = game.state.turn.open[0]["text"]
        assert len(stored) <= game.state.settings.message_length


# --------------------------------------------------------------------- fallback


def test_fallback_open_talk_silences_addressed_seat(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    events = game.fallback(1, "timed out")
    assert game.state.turn.open == []
    assert game.awaiting() == [{"seat": 0, "kind": "turn"}]
    assert any(e["type"] == "reply" and e["data"]["text"] is None for e in events)


def test_fallback_wrong_seat_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    _assert_refused(game, 1, {"type": "end_turn"})  # sanity: not Bob's turn
    before = _snapshot(game)
    with pytest.raises(RuleError):
        game.fallback(1, "not his turn")
    assert game.state == before[0] and game.events == before[1]
    with pytest.raises(RuleError):
        game.fallback(99, "made up")
    assert game.state == before[0]


def test_fallback_active_turn_places_and_ends_without_attacking(engine):
    game = _game(engine)
    events = game.fallback(0, "no answer")
    assert any(e["type"] == "fallback" for e in events)
    assert not any(e["type"] in ("attack_started", "conquered") for e in events)
    assert game.state.turn.seat != 0  # the turn was completed, not left half-done
    with pytest.raises(RuleError):
        game.fallback(0, "second time")


def test_fallback_during_open_talk_for_unaddressed_seat_refused(engine):
    game = _game(engine)
    _to_reinforce(game)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    before = _snapshot(game)
    with pytest.raises(RuleError):
        game.fallback(2, "not addressed")
    assert game.state == before[0] and game.events == before[1]


# --------------------------------------------------------------------- hypothesis: never rules


_bad_number = st.one_of(
    st.integers(min_value=-10**6, max_value=-1),
    st.integers(min_value=10**6, max_value=10**12),
    st.floats(min_value=-1000, max_value=1000).filter(lambda x: not x.is_integer()),
    st.floats(allow_nan=True, allow_infinity=True).filter(lambda x: math.isnan(x) or math.isinf(x)),
    st.text(min_size=1, max_size=4), st.booleans(), st.none(),
)


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(bad=_bad_number)
def test_property_bad_place_armies_are_atomic_refusals(engine, bad):
    game = _game(engine)
    _assert_refused(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": bad}]})


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(seat=st.one_of(st.integers(min_value=3, max_value=10**6), st.integers(min_value=-10**6, max_value=-1),
                      st.text(max_size=3), st.booleans(), st.none(), st.floats(min_value=0.5, max_value=2.5)))
def test_property_bad_seats_are_atomic_refusals(engine, seat):
    game = _game(engine)
    _assert_refused(game, seat, {"type": "end_turn"})


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(text=st.text(max_size=120))
def test_property_message_text_never_has_controls_or_exceeds_limit(engine, text):
    game = _game(engine)
    _to_reinforce(game)
    try:
        game.act(0, {"type": "message", "to": 1, "text": text})
    except RuleError:
        assert game.state.turn.open == []
    else:
        stored = game.state.turn.open[0]["text"]
        assert len(stored) <= game.state.settings.message_length
        assert all(unicodedata.category(ch) != "Cc" for ch in stored)


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(frm=_bad_number)
def test_property_bad_attack_source_is_atomic_refusal(engine, frm):
    game = _game(engine)
    _to_attack(game)
    _assert_refused(game, 0, {"type": "attack", "from": frm, "to": 3})


# --------------------------------------------------------------------- store



def _store(tmp_path):

    from pactbreaker.store import Store

    tmp_path.mkdir(parents=True, exist_ok=True)
    return Store(str(tmp_path / "store.db"))


def test_store_create_append_load_round_trip(engine, tmp_path):
    store = _store(tmp_path)
    game = _game(engine)
    _to_attack(game)
    game_id = store.create(game, game.dice, {"test": True})
    assert game_id in [row.get("id") for row in store.list()]
    loaded, meta = store.load(game_id)
    assert loaded.state == game.state and loaded.events == game.events
    assert meta.get("test") is True
    returned = game.act(0, {"type": "end_attacks"})
    store.append(game_id, game, returned)
    loaded, _ = store.load(game_id)
    assert loaded.state == game.state and loaded.events == game.events


def test_store_unknown_ids_raise(engine, tmp_path):
    store = _store(tmp_path)
    game = _game(engine)
    with pytest.raises(Exception):
        store.load("no-such-game")
    with pytest.raises(Exception):
        store.append("no-such-game", game, [])
    with pytest.raises(Exception):
        store.export("no-such-game")


def test_store_export_import_round_trip_and_garbage(engine, tmp_path):
    store = _store(tmp_path)
    game = _game(engine)
    _to_attack(game)
    game_id = store.create(game, game.dice, {})
    data = store.export(game_id)
    assert isinstance(data, (bytes, bytearray)) and data
    other = _store(tmp_path / "other")
    new_id = other.import_(data)
    assert new_id != game_id
    loaded, _ = other.load(new_id)
    assert loaded.state == game.state
    with pytest.raises(Exception):
        other.import_(b"not a save file")


def test_store_fork_is_new_unranked_and_bad_event_no_raises(engine, tmp_path):
    store = _store(tmp_path)
    game = _game(engine, dice=SecretDice(bytes(32)))  # a copy gets fresh secret dice
    _to_attack(game)
    game_id = store.create(game, game.dice, {})
    forked_id = store.fork(game_id, len(game.events))
    assert forked_id != game_id
    _, meta = store.load(forked_id)
    assert meta.get("counted") is False
    with pytest.raises(Exception):
        store.fork(game_id, 10**9)
    store.load(game_id)  # the original still works


def test_store_tampered_file_is_refused(engine, tmp_path):
    import shutil

    store = _store(tmp_path)
    game = _game(engine)
    _to_attack(game)
    game_id = store.create(game, game.dice, {})
    source = tmp_path / "store.db"
    assert source.exists(), "Store should write its file at the given path"
    shutil.copy(source, tmp_path / "tampered.db")
    data = bytearray((tmp_path / "tampered.db").read_bytes())
    data[len(data) // 2] ^= 0xFF
    (tmp_path / "tampered.db").write_bytes(bytes(data))
    from pactbreaker.store import Store

    with pytest.raises(Exception):
        Store(str(tmp_path / "tampered.db")).load(game_id)
    store.load(game_id)  # untouched original still loads


def test_store_delete_removes_game(engine, tmp_path):
    store = _store(tmp_path)
    game = _game(engine)
    game_id = store.create(game, game.dice, {})
    store.delete(game_id)
    with pytest.raises(Exception):
        store.load(game_id)
    assert game_id not in [row.get("id") for row in store.list()]
