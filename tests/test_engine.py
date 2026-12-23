"""Engine tests, played with the real odds, dice, pacts, talk, plague and victory modules."""

import copy
import random

import pytest
from hypothesis import given
from hypothesis import settings as hypo_settings
from hypothesis import strategies as st

from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.odds import capture_chance
from pactbreaker.model import Phase, Region, RuleError, Settings, Territory, WorldMap


class DeterministicDice:
    def __init__(self, seed=1):
        self._rng = random.Random(seed)
        self.position = 0

    def roll(self, count):
        self.position += count
        return [self._rng.randint(1, 6) for _ in range(count)]

    def below(self, n):
        return self._rng.randrange(n)


def make_world():
    territories = tuple(
        Territory(id=i, name=f"T{i}", region=0 if i < 3 else 1, x=float(i * 100), y=0.0)
        for i in range(6))
    return WorldMap(name="test", territories=territories,
                    regions=(Region(0, "North", 2), Region(1, "South", 2)),
                    edges=((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 0)))


def make_line_world(n=4):
    territories = tuple(Territory(id=i, name=f"T{i}", region=i // 2, x=float(i * 100), y=0.0) for i in range(n))
    regions = tuple(Region(r, f"R{r}", 1) for r in range((n + 1) // 2))
    return WorldMap(name="line", territories=territories, regions=regions,
                    edges=tuple((i, i + 1) for i in range(n - 1)))


def new_game(names=("A", "B"), owner=(0, 0, 0, 1, 1, 1), order=(0, 1), dice=None, **settings):
    settings.setdefault("duel_handicap", 0)  # the plain rules; the handicap has its own test
    return Game.new(Settings(players=len(names), **settings), make_world(), dice or DeterministicDice(1),
                    list(names), order=list(order), owner=list(owner))


def snapshot(game, dice):
    return copy.deepcopy(game.state.to_dict()), copy.deepcopy(game.events), list(getattr(dice, "_rolls", []))


def assert_unchanged(game, dice, snap):
    state_dict, events, rolls = snap
    assert game.state.to_dict() == state_dict
    assert game.events == events
    assert list(getattr(dice, "_rolls", [])) == rolls


def place_all(game, territory=None):
    seat = game.state.turn.seat
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": territory if territory is not None else game.state.owned(seat)[0],
                                        "armies": due}]})


def to_attack(game):
    """Finish placement for everyone, then place the first reinforce turn."""
    while game.state.phase == Phase.PLACEMENT:
        place_all(game)
    place_all(game)


def test_new_explicit_owner_and_placement_due():
    game = new_game(late_bonus=2)
    assert game.state.phase == Phase.PLACEMENT
    assert game.state.owner == [0, 0, 0, 1, 1, 1]
    assert game.state.armies == [2, 2, 2, 2, 2, 2]
    assert game.state.turn.seat == 0 and game.state.turn.armies_due == 3
    assert [e["type"] for e in game.events] == ["game_started", "turn_started"]
    assert [e["no"] for e in game.events] == [1, 2]
    assert game.events[0]["data"]["order"] == [0, 1]
    place_all(game)
    assert game.state.turn.seat == 1 and game.state.turn.armies_due == 3 + 2


def test_new_deals_evenly_with_empty_leftovers():
    world = make_world()
    game = Game.new(Settings(players=4), world, DeterministicDice(7), ["A", "B", "C", "D"],
                    order=[0, 1, 2, 3], owner=None)
    assert sorted(game.state.owner.count(s) for s in range(4)) == [1, 1, 1, 1]
    assert game.state.owner.count(None) == 2
    assert all(a == 0 for a, o in zip(game.state.armies, game.state.owner) if o is None)
    assert all(a == 2 for a, o in zip(game.state.armies, game.state.owner) if o is not None)


def test_new_rejects_bad_order_and_owner():
    with pytest.raises(RuleError):
        new_game(order=(0, 0))
    with pytest.raises(RuleError):
        new_game(owner=(0, 0))


def test_reinforcement_formula():
    game = new_game()
    state = game.state
    assert reinforcement(state, 0) == 3 + 2  # max(min 3, 3//3), region 0 complete
    state.round = 10
    assert reinforcement(state, 0) == 6  # +1 escalation
    state.round = 12
    assert reinforcement(state, 0) == 7  # +2 escalation


def test_reinforcement_region_bonus():
    game = Game.new(Settings(players=2), make_world(), DeterministicDice(1), ["A", "B"],
                    order=[0, 1], owner=[0, 0, 0, 0, 0, 1])
    assert reinforcement(game.state, 0) == 3 + 2  # owns region 0 completely


def test_place_wrong_total_and_not_owned_change_nothing():
    dice = ScriptedDice()
    game = new_game(dice=dice)
    snap = snapshot(game, dice)
    with pytest.raises(RuleError):
        game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    assert_unchanged(game, dice, snap)
    with pytest.raises(RuleError):
        game.act(0, {"type": "place", "placements": [{"territory": 3, "armies": 3}]})
    assert_unchanged(game, dice, snap)
    with pytest.raises(RuleError):
        game.act(1, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    assert_unchanged(game, dice, snap)


def test_placement_advances_to_first_reinforce_with_reserve():
    game = new_game(start_pool=1)
    place_all(game)
    place_all(game)
    assert game.state.phase == Phase.REINFORCE
    assert game.state.turn.seat == 0
    assert game.state.turn.armies_due == 5  # reserve 0 + 3 + region bonus 2
    assert game.events[-1]["type"] == "turn_started"


def test_attacks_listing_and_chance():
    game = new_game()
    assert game.attacks(0) == []
    to_attack(game)
    assert game.state.phase == Phase.ATTACK
    listed = game.attacks(0)
    assert {(a["from"], a["to"]) for a in listed} == {(2, 3), (0, 5)}
    listed.sort(key=lambda a: -a["from"])
    assert listed[0]["defenders"] == 5 and listed[0]["owner"] == 1
    assert listed[0]["free"] == 1 and listed[0]["chance"] == pytest.approx(capture_chance(1, 5))


def test_attack_conquest_default_advance():
    dice = ScriptedDice(rolls=[6, 1, 1, 6, 1])  # one free army: one die against two, then one against one
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    events = game.act(0, {"type": "attack", "from": 2, "to": 3})
    assert [e["type"] for e in events] == ["attack_started", "roll", "roll", "conquered", "attack_ended"]
    assert events[1]["data"] == {"from": 2, "to": 3, "attack": [6], "defend": [1, 1],
                                 "attack_loss": 0, "defend_loss": 1}
    assert game.state.owner[3] == 0
    assert game.state.armies[3] == 1 and game.state.armies[2] == 1
    assert events[-1]["data"]["captured"] is True and events[-1]["data"]["chance"] == 1.0


def test_attack_stop_when_and_losses():
    dice = ScriptedDice(rolls=[1, 1, 1, 6, 6])
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    # territory 2: 2 armies, free 1, stop_when 1 -> one roll, attacker loses 1, stop
    game.act(0, {"type": "attack", "from": 2, "to": 3, "stop_when_armies_left": 1})
    assert game.state.armies[2] == 1 and game.state.armies[3] == 2
    assert game.state.owner[3] == 1


def test_an_impossible_advance_never_reveals_the_dice():
    """Refusing it after the rolls would tell the player that this attack is going to succeed."""
    for advance, moved in ((1, 3), (99, 4), (None, 4)):
        game = new_game(dice=ScriptedDice(rolls=[6, 6, 6, 1, 1]), start_pool=0)
        place_all(game, territory=0)
        game.state.armies[0], game.state.armies[5] = 5, 2
        action = {"type": "attack", "from": 0, "to": 5}
        if advance is not None:
            action["advance"] = advance
        game.act(0, action)
        assert game.state.owner[5] == 0
        assert (game.state.armies[0], game.state.armies[5]) == (5 - moved, moved)


def test_attack_invalid_targets_change_nothing():
    dice = ScriptedDice(rolls=[6, 6, 6, 1, 1])
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    for bad in ({"type": "attack", "from": 2, "to": 4},
                {"type": "attack", "from": 2, "to": 1},
                {"type": "attack", "from": 3, "to": 2},
                {"type": "attack", "from": 2, "to": 3, "stop_when_armies_left": 2}):
        snap = snapshot(game, dice)
        with pytest.raises(RuleError):
            game.act(0, bad)
        assert_unchanged(game, dice, snap)


def test_attack_empty_land_takes_without_dice():
    world = make_line_world(4)
    dice = ScriptedDice(rolls=[])
    game = Game.new(Settings(players=2, start_pool=0), world, dice, ["A", "B"],
                    order=[0, 1], owner=[0, None, 1, 1])
    while game.state.phase == Phase.PLACEMENT:
        place_all(game)
    place_all(game)  # reinforce: 3 onto territory 0
    events = game.act(0, {"type": "attack", "from": 0, "to": 1, "advance": 2})
    assert [e["type"] for e in events] == ["attack_started", "conquered", "attack_ended"]
    assert game.state.owner[1] == 0 and game.state.armies[1] == 2
    assert dice._rolls == []


def test_move_through_own_territories_ends_the_turn():
    game = new_game(start_pool=0)
    to_attack(game)
    game.act(0, {"type": "end_attacks"})
    with pytest.raises(RuleError):
        game.act(0, {"type": "move", "from": 0, "to": 3, "armies": 1})
    game.act(0, {"type": "move", "from": 0, "to": 2, "armies": 1})
    assert game.state.armies[0] == 6 and game.state.armies[2] == 3  # 2 + 5 reinforcements - 1, and 2 + 1
    assert game.state.turn.seat == 1 and game.state.phase == Phase.REINFORCE


def test_end_turn_advances_and_emits_turn_ended():
    game = new_game(start_pool=0)
    to_attack(game)
    events = game.act(0, {"type": "end_turn"})
    assert events[-1]["type"] == "turn_started"
    assert any(e["type"] == "turn_ended" for e in events)
    assert game.state.turn.seat == 1 and game.state.phase == Phase.REINFORCE


def test_message_open_gating_and_reply():
    game = new_game(start_pool=0)
    to_attack(game)
    game.act(0, {"type": "message", "to": 1, "text": "hello\x00 there"})
    assert game.awaiting() == [{"seat": 1, "kind": "reply", "id": 0}]
    assert game.allowed(1) == ["reply"]
    assert game.allowed(0) == []
    with pytest.raises(RuleError):
        game.act(0, {"type": "attack", "from": 2, "to": 3})
    with pytest.raises(RuleError):
        game.act(0, {"type": "reply", "id": 0, "text": "wrong sender"})
    game.act(1, {"type": "reply", "id": 0, "text": None})
    assert game.state.turn.open == []
    assert game.allowed(0)[0] == "attack"


def test_public_message_awaits_every_other_player():
    game = new_game(names=("A", "B", "C"), owner=(0, 0, 1, 1, 2, 2), order=(0, 1, 2), start_pool=0)
    while game.state.phase == Phase.PLACEMENT:
        place_all(game)
    place_all(game)
    game.act(0, {"type": "message", "to": "all", "text": "hi all"})
    assert {a["seat"] for a in game.awaiting()} == {1, 2}
    assert all(a["kind"] == "reply" and a["id"] == 0 for a in game.awaiting())


def test_offer_accept_signs_pact():
    game = new_game(start_pool=0)
    to_attack(game)
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 0, "1": 0}, "sweeteners": {}}
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    assert game.awaiting() == [{"seat": 1, "kind": "answer", "id": 0}]
    events = game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert any(e["type"] == "pact_signed" for e in events)
    assert len(game.state.pacts) == 1 and game.state.pacts[0].status == "active"
    assert game.state.pacts[0].last_round == 1 + 3


def test_offer_counter_replaces_and_refuse_makes_no_pact():
    game = new_game(start_pool=0)
    to_attack(game)
    terms = {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 0, "1": 0}, "sweeteners": {}}
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    events = game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                          "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 0, "1": 0}, "sweeteners": {}},
                          "sources": []})
    assert game.awaiting() == [{"seat": 0, "kind": "answer", "id": 1}]
    game.act(0, {"type": "answer", "id": 1, "answer": "refuse"})
    assert game.state.pacts == []


def test_attack_on_ceasefire_partner_breaks_before_first_roll():
    dice = ScriptedDice(rolls=[6, 6, 6, 1, 1])
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 0, "1": 0}, "sweeteners": {}}
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    place_all(game)  # seat 1 reinforce onto territory 3
    # seat 1 attacks territory 2 (owned by 0, 2 armies) from 3 with free 4 after placement
    events = game.act(1, {"type": "attack", "from": 3, "to": 2})
    types = [e["type"] for e in events]
    assert types.index("pact_broken") < types.index("roll")
    assert game.state.pacts[0].status == "broken"
    assert game.state.players[1].pacts_broken == 1


def test_black_death_after_two_idle_turns():
    game = new_game(start_pool=0)
    for seat in (0, 1):
        assert not any(e["type"] == "black_death" for e in game.fallback(seat, "timeout"))
    before = game.state.total_armies(0)
    events = game.fallback(0, "timeout")  # second idle turn in a row: 5 new armies, 2 lost
    assert [e["data"]["loss"] for e in events if e["type"] == "black_death"] == [2]
    assert game.state.total_armies(0) == before + 5 - 2


def test_who_dies_of_the_plague_does_not_get_the_round_repeated():
    game = new_game(names=("A", "B", "C"), owner=(0, 0, 1, 1, 2, None), order=(0, 1, 2), start_pool=0)
    game.fallback(0, "x")
    game.fallback(1, "x")
    game.state.players[2].idle_streak, game.state.players[2].plague_level = 5, 9
    events = game.fallback(2, "x")
    types = [e["type"] for e in events]
    assert not game.state.players[2].alive and "eliminated" in types and "round_ended" in types
    assert (game.state.round, game.state.turn.seat) == (2, 0)


def test_final_plague_at_round_end():
    game = new_game(start_pool=0, final_plague_round=2)
    for _ in range(2):
        while game.state.turn.seat == 0 or game.state.phase != Phase.OVER:
            seat = game.state.turn.seat
            game.fallback(seat, "idle")
            if game.state.round > 2:
                break
        if game.state.round > 2:
            break
    assert any(e["type"] == "final_plague" and e["data"]["round"] == 2 for e in game.events)


def test_taking_the_last_land_ends_the_game_at_once():
    game = Game.new(Settings(players=2, start_pool=0), make_line_world(2), ScriptedDice(rolls=[6, 6, 6, 1, 1]), ["A", "B"],
                    order=[0, 1], owner=[0, 1])
    place_all(game)
    events = game.act(0, {"type": "attack", "from": 0, "to": 1})
    assert [e["type"] for e in events][-2:] == ["eliminated", "game_over"]
    assert game.state.phase == Phase.OVER and game.state.winner == 0 and game.state.players[1].rank == 2


def test_eliminating_a_joint_target_credits_the_attacker():
    game = new_game(names=("A", "B", "C", "D"), owner=(0, 0, 1, 1, 3, 2), order=(0, 1, 2, 3), start_pool=0,
                    dice=ScriptedDice(rolls=[6, 6, 6, 1, 1]))
    place_all(game, territory=0)
    terms = {"kind": "joint_target", "target": 2, "rounds": 3, "stakes": {"0": 1}}
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 0, "to": 5})
    assert not game.state.players[2].alive and game.state.phase == Phase.ATTACK
    assert game.state.players[0].pacts_kept == 1 and game.state.players[1].pacts_broken == 0


def test_round_limit_victory():
    game = new_game(owner=(0, 0, 0, 0, 1, 1), start_pool=0, win_mode="round_limit", round_limit=1)
    game.fallback(0, "idle")
    game.fallback(1, "idle")
    assert game.state.phase == Phase.OVER and game.state.winner == 0


def test_fallback_with_open_talk_silences():
    game = new_game(start_pool=0)
    to_attack(game)
    game.act(0, {"type": "message", "to": 1, "text": "talk?"})
    events = game.fallback(1, "timeout")
    assert events[0]["type"] == "fallback"
    assert any(e["type"] == "reply" and e["data"]["text"] is None for e in events)
    assert game.state.turn.open == []


def test_fallback_places_and_ends_turn_without_attack():
    game = new_game(start_pool=0)
    while game.state.phase == Phase.PLACEMENT:
        game.fallback(game.state.turn.seat, "idle")
    events = game.fallback(0, "idle")
    assert any(e["type"] == "placed" for e in events)
    assert game.state.turn.seat == 1
    assert game.state.phase == Phase.REINFORCE


def test_to_dict_from_dict_round_trip():
    dice = DeterministicDice(3)
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    restored = Game.from_dict(game.to_dict(), DeterministicDice(3))
    assert restored.state.to_dict() == game.state.to_dict()
    assert restored.events == game.events
    restored.act(0, {"type": "end_turn"})
    assert restored.state.turn.seat == 1


def test_event_numbers_have_no_gaps_after_many_actions():
    game = new_game(start_pool=0)
    while game.state.phase == Phase.PLACEMENT:
        place_all(game)
    place_all(game)
    game.act(0, {"type": "message", "to": 1, "text": "x"})
    game.act(1, {"type": "reply", "id": 0, "text": "y"})
    game.act(0, {"type": "end_turn"})
    assert [e["no"] for e in game.events] == list(range(1, len(game.events) + 1))


@pytest.mark.parametrize("bad", [
    None, [], "attack", {"type": "teleport"}, {"type": "place"},
    {"type": "attack", "from": True, "to": 3},
    {"type": "attack", "from": 2, "to": 3, "advance": 0},
    {"type": "message", "to": 0, "text": "self"},
    {"type": "message", "to": 1, "text": 42},
    {"type": "reply", "id": 99, "text": "nope"},
    {"type": "answer", "id": 0, "answer": "maybe"},
])
def test_odd_inputs_raise_rule_error_and_change_nothing(bad):
    dice = ScriptedDice(rolls=[6, 6, 6, 1, 1])
    game = new_game(dice=dice, start_pool=0)
    to_attack(game)
    snap = snapshot(game, dice)
    with pytest.raises(RuleError):
        game.act(0, bad)
    assert_unchanged(game, dice, snap)


@given(n=st.integers(min_value=4, max_value=24), players=st.integers(min_value=2, max_value=6),
       seed=st.integers(min_value=0, max_value=1000))
@hypo_settings(max_examples=25)
def test_property_deal_is_even_and_consistent(n, players, seed):
    if n < players:
        return
    world = WorldMap(name="p", territories=tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(n)),
                     regions=(Region(0, "R", 1),),
                     edges=tuple((i, i + 1) for i in range(n - 1)))
    game = Game.new(Settings(players=players), world, DeterministicDice(seed),
                    [f"P{i}" for i in range(players)], owner=None)
    counts = [game.state.owner.count(s) for s in range(players)]
    assert counts == [n // players] * players
    assert game.state.owner.count(None) == n % players
    assert all(a == (2 if o is not None else 0) for a, o in zip(game.state.armies, game.state.owner))


@given(seat_owned=st.integers(min_value=0, max_value=12), round_no=st.integers(min_value=1, max_value=20))
@hypo_settings(max_examples=30)
def test_property_reinforcement_never_below_minimum(seat_owned, round_no):
    world = make_world()
    game = new_game(start_pool=0)
    state = game.state
    state.round = round_no
    assert reinforcement(state, 0) >= state.settings.min_reinforcement


def test_the_dice_key_is_revealed_only_when_the_game_is_over():
    import hashlib

    game = new_game(dice=SecretDice(bytes(range(32))), start_pool=0, win_mode="round_limit", round_limit=1, owner=(0, 0, 0, 0, 1, 1))
    key = bytes(range(32)).hex()
    promised = game.events[0]["data"]["fingerprint"]
    game.fallback(0, "idle")
    assert key not in repr(game.events) and key not in repr(game.to_dict())
    game.fallback(1, "idle")
    assert game.events[-1]["type"] == "dice_revealed" and game.events[-1]["data"]["key"] == key
    assert hashlib.sha256(bytes.fromhex(key)).hexdigest() == promised


def test_a_refused_action_leaves_no_trace_even_with_finished_pacts():
    game = new_game(start_pool=0)
    to_attack(game)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3}, "sources": []})
    game.act(1, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 2, "to": 3})
    assert game.state.pacts[0].status == "broken"
    before = copy.deepcopy(game.to_dict())
    old = game.state
    with pytest.raises(RuleError):
        game.act(0, {"type": "attack", "from": 0, "to": 1})
    assert game.to_dict() == before and game.state is old
    game.act(0, {"type": "end_turn"})
    assert old.to_dict() == before["state"]  # the state from before the move was not touched


@pytest.mark.parametrize(("handicap", "first_due"), [(0, 3), (2, 1), (3, None), (20, None)])
def test_duel_handicap_takes_starting_armies_from_who_goes_first(handicap, first_due):
    game = new_game(order=(1, 0), duel_handicap=handicap)  # 3 lands each; seat 1 goes first
    if first_due is not None:
        assert (game.state.turn.seat, game.state.turn.armies_due) == (1, first_due)
        game.act(1, {"type": "place", "placements": [{"territory": 3, "armies": first_due}]})
    assert (game.state.phase, game.state.turn.seat, game.state.turn.armies_due) == (Phase.PLACEMENT, 0, 3)


def test_duel_handicap_is_only_for_two_players():
    game = new_game(names=("A", "B", "C"), owner=(0, 0, 1, 1, 2, 2), order=(0, 1, 2), duel_handicap=2)
    assert game.state.turn.armies_due == 2
