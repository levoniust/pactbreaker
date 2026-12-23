import importlib.util
import itertools
import sys
import types
from dataclasses import replace
from functools import lru_cache

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

if importlib.util.find_spec("pactbreaker.odds") is None:

    def _stub_distribution(attack_dice, defend_dice):
        @lru_cache(maxsize=None)
        def dist(a, d):
            counts = {}
            for roll in itertools.product(range(1, 7), repeat=a + d):
                attack = sorted(roll[:a], reverse=True)
                defend = sorted(roll[a:], reverse=True)
                a_loss = 0
                d_loss = 0
                for x, y in zip(attack, defend):
                    if x > y:
                        d_loss += 1
                    else:
                        a_loss += 1
                counts[(a_loss, d_loss)] = counts.get((a_loss, d_loss), 0) + 1
            total = 6 ** (a + d)
            return tuple((key, value / total) for key, value in counts.items())

        return dist(attack_dice, defend_dice)

    def _stub_capture_chance(attackers, defenders, max_loss=None, attack_dice=3, defend_dice=2):
        if defenders <= 0:
            return 1.0
        if attackers <= 0:
            return 0.0
        if max_loss is not None and max_loss <= 0:
            return 0.0
        fail_at = attackers - max_loss if max_loss is not None else 0

        @lru_cache(maxsize=None)
        def prob(a, d):
            if d <= 0:
                return 1.0
            if a <= 0 or a <= fail_at:
                return 0.0
            result = 0.0
            for (a_loss, d_loss), chance in _stub_distribution(min(attack_dice, a), min(defend_dice, d)):
                result += chance * prob(a - a_loss, d - d_loss)
            return result

        return prob(attackers, defenders)

    _odds_stub = types.ModuleType("pactbreaker.odds")
    _odds_stub.capture_chance = _stub_capture_chance
    sys.modules["pactbreaker.odds"] = _odds_stub

import pactbreaker.plague as plague
from pactbreaker.model import GameState, Pact, Phase, Player, Region, Settings, Territory, Turn, WorldMap


def make_world(n=5):
    territories = tuple(Territory(i, f"T{i}", 0, float(i * 100), 0.0, ()) for i in range(n))
    return WorldMap("line", territories, (Region(0, "R", 1),), tuple((i, i + 1) for i in range(n - 1)))


def make_state(owner, armies, *, settings=None, seat=0, armies_due=0, round=1):
    base = Settings()
    if settings is not None:
        base = settings
    owners = [o for o in owner if o is not None]
    players = [Player(i, f"P{i}") for i in range(max(owners) + 1 if owners else 1)]
    if len(players) < 2:
        players.append(Player(len(players), f"P{len(players)}"))
    return GameState(
        settings=base,
        world=make_world(len(owner)),
        players=players,
        order=[p.seat for p in players],
        owner=list(owner),
        armies=list(armies),
        turn=Turn(seat=seat, armies_due=armies_due),
        phase=Phase.REINFORCE,
        round=round,
    )


class FirstDice:
    def below(self, n):
        return 0


class LastDice:
    def below(self, n):
        return n - 1


class PickDice:
    def __init__(self, picks):
        self.picks = list(picks)

    def below(self, n):
        if not self.picks:
            raise AssertionError("dice picks exhausted")
        pick = self.picks.pop(0)
        if not 0 <= pick < n:
            raise AssertionError(f"pick {pick} out of range {n}")
        return pick


class Recorder:
    def __init__(self):
        self.events = []

    def __call__(self, type, data, visible_to=None):
        self.events.append({"type": type, "data": data, "visible_to": visible_to})

    def of(self, type):
        return [event for event in self.events if event["type"] == type]


@pytest.mark.parametrize(
    "defenders,attackers,percent",
    [
        (2, 3, 65.6),
        (2, 5, 89.0),
        (2, 8, 98.0),
        (2, 10, 99.4),
        (2, 15, 100.0),
        (3, 3, 47.0),
        (3, 5, 76.9),
        (3, 8, 94.7),
        (3, 10, 98.1),
        (3, 15, 99.9),
        (5, 3, 20.6),
        (5, 5, 50.6),
        (5, 8, 81.8),
        (5, 10, 91.6),
        (5, 15, 99.0),
        (8, 3, 5.4),
        (8, 5, 22.4),
        (8, 8, 54.7),
        (8, 10, 72.4),
        (8, 15, 94.3),
        (10, 3, 2.1),
        (10, 5, 11.8),
        (10, 8, 38.0),
        (10, 10, 56.8),
        (10, 15, 87.7),
    ],
)
def test_best_chance_matches_plan_capture_table(defenders, attackers, percent):
    state = make_state([0, 1], [attackers + 1, defenders])
    assert plague.best_chance(state, 0, 0) == pytest.approx(percent / 100, abs=0.0015)


@pytest.mark.parametrize(
    "free_before,percent",
    [
        (3, 65.97),
        (2, 57.87),
        (1, 41.67),
    ],
)
def test_record_attack_against_one_defender_with_one_loss_matches_plan_roll_table(free_before, percent):
    state = make_state([0, 1], [free_before + 1, 1])
    assert plague.record_attack(state, 1, free_before, 1, 1, False) == pytest.approx(percent / 100, abs=0.0015)


def test_black_death_example_table_from_plan():
    state = make_state(
        [0, 1, 1, 0, 0],
        [6, 1, 10, 2, 20],
        settings=Settings(final_plague_round=0),
    )
    recorder = Recorder()
    losses = []
    streaks = []
    levels = []
    for turn_no in range(1, 7):
        state.turn = Turn(seat=0, armies_due=0)
        plague.start_turn(state, 0)
        if turn_no == 4:
            assert state.free_armies(0) == 5
            chance = plague.record_attack(state, 1, state.free_armies(0), 1, 1, False)
            assert chance == pytest.approx(0.6597, abs=0.0015)
            assert plague.real_try(state)
        before = sum(state.armies[t] for t in state.owned(0))
        plague.end_turn(state, 0, LastDice(), recorder)
        after = sum(state.armies[t] for t in state.owned(0))
        losses.append(before - after)
        streaks.append(state.players[0].idle_streak)
        levels.append(state.players[0].plague_level)
    assert losses == [0, 2, 4, 0, 0, 8]
    assert streaks == [1, 2, 3, 0, 1, 2]
    assert levels == [0, 1, 2, 2, 2, 3]
    assert [event["data"]["loss"] for event in recorder.of("black_death")] == [2, 4, 8]
    assert [event["data"]["seat"] for event in recorder.of("black_death")] == [0, 0, 0]
    assert plague.next_loss(state, 0) == 16


def test_token_attacks_do_not_count_but_unlucky_honest_attack_does():
    token = make_state([0, 1], [11, 2])
    plague.start_turn(token, 0)
    assert plague.needed(token) > 0.49
    assert plague.record_attack(token, 1, 1, 5, 1, False) < 0.01
    assert not plague.real_try(token)
    assert plague.record_attack(token, 1, 10, 2, 0, False) == 0.0
    assert not plague.real_try(token)

    honest = make_state([0, 1], [11, 2])
    plague.start_turn(honest, 0)
    chance = plague.record_attack(honest, 1, 5, 1, 1, False)
    assert chance == pytest.approx(0.6597, abs=0.0015)
    assert plague.turn_chance(honest) == pytest.approx(chance)
    assert plague.real_try(honest)


def test_multiple_attacks_combine(monkeypatch):
    monkeypatch.setattr(plague, "capture_chance", lambda *args, **kwargs: 0.2)
    state = make_state([0, 1], [5, 2])
    state.turn.best_chance = 0.5
    assert plague.record_attack(state, 1, 3, 2, 1, False) == 0.2
    assert not plague.real_try(state)
    assert plague.record_attack(state, 1, 3, 2, 1, False) == 0.2
    assert plague.turn_chance(state) == pytest.approx(0.36)
    assert plague.real_try(state)


def test_real_try_boundary_is_inclusive(monkeypatch):
    monkeypatch.setattr(plague, "capture_chance", lambda *args, **kwargs: 0.3)
    state = make_state([0, 1], [5, 2])
    state.turn.best_chance = 0.6
    plague.record_attack(state, 1, 3, 2, 1, False)
    assert plague.real_try(state)
    monkeypatch.setattr(plague, "capture_chance", lambda *args, **kwargs: 0.29)
    other = make_state([0, 1], [5, 2])
    other.turn.best_chance = 0.6
    plague.record_attack(other, 1, 3, 2, 1, False)
    assert not plague.real_try(other)


def test_best_chance_empty_land_is_certain_and_no_border_is_zero():
    assert plague.best_chance(make_state([0, None], [2, 0]), 0, 0) == 1.0
    assert plague.best_chance(make_state([0, 0], [2, 2]), 0, 0) == 0.0
    assert plague.best_chance(make_state([0, 1], [2, 1]), 99, 0) == 0.0


def test_best_chance_uses_armies_due_and_target_filter():
    state = make_state([0, 1, 2], [4, 2, 1])
    assert plague.best_chance(state, 0, 2) == pytest.approx(0.890, abs=0.0015)
    assert plague.best_chance(state, 0, 0, target=1) == pytest.approx(0.656, abs=0.0015)
    assert plague.best_chance(state, 0, 0, target=2) == 0.0
    assert plague.best_chance(state, 0, 0, target=99) == 0.0


def test_best_chance_respects_reserved_armies():
    state = make_state([0, 1], [6, 2])
    state.pacts.append(
        Pact(
            id=0,
            a=0,
            b=1,
            terms={"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}},
            signed_round=1,
            last_round=4,
            stakes={0: [[0, 3]]},
        )
    )
    assert state.free_armies(0) == 2
    assert plague.best_chance(state, 0, 0) == pytest.approx(0.3627, abs=0.0015)


def test_start_turn_fills_best_and_resets_attack_state():
    state = make_state([0, 1, 2], [6, 1, 4], armies_due=2)
    plague.record_attack(state, 1, 5, 1, 1, True)
    plague.start_turn(state, 0)
    assert state.turn.seat == 0
    assert state.turn.best_chance == pytest.approx(plague.best_chance(state, 0, 2))
    assert state.turn.best_by_target[1] == pytest.approx(plague.best_chance(state, 0, 2, target=1))
    assert state.turn.best_by_target[2] == 0.0
    assert state.turn.fail_chance == 1.0
    assert state.turn.captured is False
    assert state.turn.captured_from == []
    assert state.turn.fail_by_target == {}
    assert plague.needed(state) == pytest.approx(0.5 * state.turn.best_chance)


def test_start_turn_reachable_is_cumulative_and_joint_only():
    state = make_state([0, 1, 1, 2, 2], [3, 2, 2, 2, 5], armies_due=1)
    pact = Pact(
        id=0,
        a=0,
        b=2,
        terms={"kind": "joint_target", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}, "target": 1},
        signed_round=1,
        last_round=4,
    )
    ceasefire = Pact(
        id=1,
        a=0,
        b=2,
        terms={"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}},
        signed_round=1,
        last_round=4,
    )
    state.pacts = [pact, ceasefire]
    plague.start_turn(state, 0)
    assert pact.reachable == [0]
    assert ceasefire.reachable == []
    plague.start_turn(state, 0)
    assert pact.reachable == [0]
    plague.start_turn(state, 2)
    assert pact.reachable == [0, 2]


def test_record_attack_capture_and_empty_land():
    state = make_state([0, 1], [5, 2])
    assert plague.record_attack(state, 1, 4, 2, 2, True) == 1.0
    assert state.turn.captured is True
    assert state.turn.captured_from == [1]
    assert plague.turn_chance(state) == 1.0
    assert plague.real_try(state)

    empty = make_state([0, None], [3, 0])
    assert plague.record_attack(empty, None, 2, 0, 0, True) == 1.0
    assert empty.turn.captured is True
    assert empty.turn.captured_from == []
    assert not plague.real_try(empty, target=1)


def test_record_attack_odd_inputs():
    state = make_state([0, 1], [5, 2])
    assert plague.record_attack(state, 1, 0, 2, 1, False) == 0.0
    assert plague.record_attack(state, 1, 3, 2, -1, False) == 0.0
    assert plague.record_attack(state, 1, 3, -1, 1, False) == 1.0
    assert plague.record_attack(state, 1, -2, 2, 1, False) == 0.0


def test_real_try_with_target_only_counts_that_seat():
    state = make_state([0, 1, 2], [6, 1, 4])
    plague.start_turn(state, 0)
    assert state.turn.best_by_target[2] == 0.0
    assert not plague.real_try(state, target=2)
    plague.record_attack(state, 1, 5, 1, 1, False)
    assert plague.real_try(state)
    assert plague.real_try(state, target=1)
    assert not plague.real_try(state, target=2)


def test_real_try_with_no_best_chance_is_false():
    state = make_state([0, 0], [2, 2])
    plague.start_turn(state, 0)
    assert state.turn.best_chance == 0.0
    assert plague.needed(state) == 0.0
    assert not plague.real_try(state)


@pytest.mark.parametrize("level,expected", [(0, 2), (1, 4), (2, 8), (3, 16)])
def test_next_loss_formula(level, expected):
    state = make_state([0, 1], [3, 2])
    state.players[0].plague_level = level
    assert plague.next_loss(state, 0) == expected


def test_next_loss_custom_and_disabled():
    state = make_state([0, 1], [3, 2], settings=replace(Settings(), plague_first=3, plague_growth=3))
    state.players[0].plague_level = 2
    assert plague.next_loss(state, 0) == 27
    off = make_state([0, 1], [3, 2], settings=replace(Settings(), black_death=False))
    off.players[0].plague_level = 5
    assert plague.next_loss(off, 0) == 0
    assert plague.next_loss(off, 99) == 0


def test_end_turn_idle_threshold_and_black_death_off():
    state = make_state([0, 1], [10, 2], settings=replace(Settings(), idle_turns=3, final_plague_round=0))
    recorder = Recorder()
    for _ in range(2):
        state.turn = Turn(seat=0)
        plague.start_turn(state, 0)
        plague.end_turn(state, 0, FirstDice(), recorder)
    assert state.players[0].idle_streak == 2
    assert recorder.of("black_death") == []
    state.turn = Turn(seat=0)
    plague.start_turn(state, 0)
    plague.end_turn(state, 0, FirstDice(), recorder)
    assert [event["data"]["loss"] for event in recorder.of("black_death")] == [2]

    off = make_state([0, 1], [10, 2], settings=replace(Settings(), black_death=False, final_plague_round=0))
    off.turn = Turn(seat=0)
    plague.start_turn(off, 0)
    plague.end_turn(off, 0, None, recorder)
    assert off.players[0].idle_streak == 1


def test_end_turn_marks_tried_only_for_target_real_try():
    state = make_state([0, 1, 1, 2], [6, 1, 4, 3])
    pact = Pact(
        id=0,
        a=0,
        b=2,
        terms={"kind": "joint_target", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}, "target": 1},
        signed_round=1,
        last_round=4,
    )
    state.pacts = [pact]
    plague.start_turn(state, 0)
    plague.record_attack(state, 1, 1, 4, 1, False)
    assert not plague.real_try(state, target=1)
    plague.end_turn(state, 0, FirstDice(), Recorder())
    assert pact.tried == []
    plague.start_turn(state, 0)
    plague.record_attack(state, 1, 5, 1, 1, False)
    plague.end_turn(state, 0, FirstDice(), Recorder())
    assert pact.tried == [0]


def test_end_turn_loss_can_empty_a_territory():
    state = make_state([0, 0, 1], [2, 1, 3], settings=replace(Settings(), idle_turns=1, final_plague_round=0))
    state.turn = Turn(seat=0)
    plague.start_turn(state, 0)
    recorder = Recorder()
    plague.end_turn(state, 0, FirstDice(), recorder)
    assert state.owner[0] is None
    assert state.armies[0] == 0
    assert state.owner[1] == 0
    event = recorder.of("black_death")[0]
    assert event["data"] == {"seat": 0, "loss": 2, "territories": [[0, 2]], "emptied": [0]}


def test_end_turn_without_dice_raises_before_changing():
    state = make_state([0, 1], [10, 2], settings=replace(Settings(), idle_turns=1, final_plague_round=0))
    state.turn = Turn(seat=0)
    plague.start_turn(state, 0)
    with pytest.raises(Exception):
        plague.end_turn(state, 0, None, Recorder())
    assert state.players[0].idle_streak == 0
    assert state.armies == [10, 2]


def test_final_plague_round_threshold_and_growth():
    early = make_state([0, 1], [10, 10], round=2, settings=replace(Settings(), final_plague_round=3))
    recorder = Recorder()
    plague.final_plague(early, FirstDice(), recorder)
    assert recorder.events == []
    assert early.armies == [10, 10]

    state = make_state([0, 1], [10, 10], round=3, settings=replace(Settings(), final_plague_round=3))
    recorder = Recorder()
    plague.final_plague(state, FirstDice(), recorder)
    assert recorder.of("final_plague")[0]["data"]["losses"] == {0: 2, 1: 2}
    assert state.armies == [8, 8]
    state.round = 4
    plague.final_plague(state, FirstDice(), recorder)
    assert recorder.of("final_plague")[1]["data"]["losses"] == {0: 4, 1: 4}
    assert state.armies == [4, 4]


def test_final_plague_uses_worse_black_death_loss_and_skips_end_turn_loss():
    settings = replace(Settings(), final_plague_round=3)
    state = make_state([0, 1], [30, 10], round=3, settings=settings)
    state.players[0].idle_streak = 1
    state.turn = Turn(seat=0)
    plague.start_turn(state, 0)
    plague.end_turn(state, 0, FirstDice(), Recorder())
    assert state.players[0].idle_streak == 2
    assert state.armies == [30, 10]
    state.players[0].idle_streak = 3
    state.players[0].plague_level = 3
    recorder = Recorder()
    plague.final_plague(state, FirstDice(), recorder)
    assert recorder.of("final_plague")[0]["data"]["losses"] == {0: 16, 1: 2}


def test_final_plague_empties_last_armies_and_only_alive():
    state = make_state([0, 0, 1], [1, 1, 3], round=3, settings=replace(Settings(), final_plague_round=3))
    state.players[1].alive = False
    recorder = Recorder()
    plague.final_plague(state, PickDice([0, 0]), recorder)
    event = recorder.of("final_plague")[0]
    assert event["data"]["losses"] == {0: 2}
    assert event["data"]["territories"] == [[0, 1], [1, 1]]
    assert event["data"]["emptied"] == [0, 1]
    assert state.owner == [None, None, 1]
    assert state.armies[2] == 3


def test_final_plague_off_when_round_is_zero():
    state = make_state([0, 1], [10, 10], round=99, settings=replace(Settings(), final_plague_round=0))
    recorder = Recorder()
    plague.final_plague(state, FirstDice(), recorder)
    assert recorder.events == []


def test_take_armies_never_takes_last_army_while_surplus_remains():
    original = {0: 5, 1: 5, 2: 1}
    assert plague.take_armies(original, 3, FirstDice()) == {0: 3}
    assert original == {0: 5, 1: 5, 2: 1}
    assert plague.take_armies({0: 2, 1: 1, 2: 1}, 3, FirstDice()) == {0: 2, 1: 1}
    assert plague.take_armies({0: 1, 1: 1, 2: 1}, 2, PickDice([0, 0])) == {0: 1, 1: 1}
    assert plague.take_armies({0: 3, 1: 2}, 10, FirstDice()) == {0: 3, 1: 2}
    assert plague.take_armies({0: 3}, 0, FirstDice()) == {}
    assert plague.take_armies({}, 3, FirstDice()) == {}
    assert plague.take_armies({0: -1, 1: 0}, 3, FirstDice()) == {}


@settings(max_examples=50, deadline=None)
@given(
    armies=st.dictionaries(st.integers(0, 9), st.integers(-1, 5), max_size=6),
    count=st.integers(-2, 25),
)
def test_take_armies_properties(armies, count):
    original = dict(armies)
    result = plague.take_armies(armies, count, FirstDice())
    assert armies == original
    positive = {t: n for t, n in original.items() if n > 0}
    total = sum(positive.values())
    surplus = sum(n - 1 for n in positive.values())
    assert sum(result.values()) == min(max(count, 0), total)
    for tid, lost in result.items():
        assert 0 < lost <= positive[tid]
    if 0 <= count <= surplus:
        for tid, lost in result.items():
            assert positive[tid] - lost >= 1
    if surplus < count <= total:
        emptied = sum(1 for tid, lost in result.items() if positive[tid] - lost == 0)
        assert emptied == count - surplus


def test_odd_inputs_do_not_crash():
    assert plague.best_chance(make_state([0, 1], [3, 2]), 0, -5) == pytest.approx(
        plague.best_chance(make_state([0, 1], [3, 2]), 0, 0)
    )
    assert plague.best_chance(make_state([0, 1], [3, 2]), -1, 0) == 0.0
    state = make_state([0, 1], [5, 2])
    assert plague.record_attack(state, None, 3, 2, 1, False) == pytest.approx(
        plague.record_attack(make_state([0, 1], [5, 2]), 1, 3, 2, 1, False)
    )
    assert plague.record_attack(state, 1, 3, 2, "bad", False) == 0.0
    state.players[0].plague_level = -3
    assert plague.next_loss(state, 0) == 2
    plague.end_turn(make_state([0, 1], [3, 2]), 99, None, Recorder())
    assert plague.take_armies({0: 2.7}, 1, FirstDice()) == {0: 1}
    assert plague.take_armies({0: 2}, 1.9, FirstDice()) == {0: 1}


def test_final_round_end_turn_counts_but_does_not_take_or_raise_level():
    state = make_state([0, 1], [10, 2], round=3, settings=replace(Settings(), final_plague_round=3, idle_turns=1))
    state.turn = Turn(seat=0)
    plague.start_turn(state, 0)
    recorder = Recorder()
    plague.end_turn(state, 0, None, recorder)
    assert state.players[0].idle_streak == 1
    assert state.players[0].plague_level == 0
    assert state.armies == [10, 2]
    assert recorder.events == []


def test_final_plague_with_zero_first_loss_emits_zero_losses():
    state = make_state([0, 1], [10, 10], round=3, settings=replace(Settings(), final_plague_round=3, plague_first=0))
    recorder = Recorder()
    plague.final_plague(state, None, recorder)
    assert recorder.of("final_plague")[0]["data"]["losses"] == {0: 0, 1: 0}
    assert state.armies == [10, 10]


def test_final_plague_still_applies_when_black_death_is_off():
    state = make_state([0, 1], [10, 10], round=3, settings=replace(Settings(), final_plague_round=3, black_death=False))
    state.players[0].idle_streak = 9
    state.players[0].plague_level = 9
    recorder = Recorder()
    plague.final_plague(state, FirstDice(), recorder)
    assert recorder.of("final_plague")[0]["data"]["losses"] == {0: 2, 1: 2}


@settings(max_examples=30, deadline=None)
@given(attackers=st.integers(1, 6), defenders=st.integers(1, 5), due=st.integers(0, 3))
def test_best_chance_is_bounded_and_monotonic(attackers, defenders, due):
    low = plague.best_chance(make_state([0, 1], [attackers + 1, defenders]), 0, due)
    high = plague.best_chance(make_state([0, 1], [attackers + 2, defenders]), 0, due)
    assert 0.0 <= low <= 1.0
    assert 0.0 <= high <= 1.0
    assert high >= low - 1e-9


def test_final_plague_raises_only_the_level_of_idle_players():
    from dataclasses import replace

    from pactbreaker.dice import SecretDice
    from pactbreaker.model import Settings

    state = make_state([0, 0, 1, 1, 1], [9, 9, 9, 9, 9], settings=replace(Settings(), final_plague_round=5), round=5)
    state.players[1].idle_streak = 2
    plague.final_plague(state, SecretDice(bytes(32)), lambda *a: None)
    assert (state.players[0].plague_level, state.players[1].plague_level) == (0, 1)


def test_an_overflowing_loss_is_huge_and_not_zero():
    from dataclasses import replace

    from pactbreaker.model import Settings

    state = make_state([0, 1, 1, 1, 1], [9] * 5, settings=replace(Settings(), plague_growth=1.5))
    state.players[0].plague_level = 5000
    assert plague.next_loss(state, 0) >= 10**9
