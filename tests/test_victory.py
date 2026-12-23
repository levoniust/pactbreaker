"""Winning, ranking and elimination tests."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from helpers import Recorder, make_state, stub_pacts  # noqa: E402

from pactbreaker.model import Phase, Settings  # noqa: E402
from pactbreaker.worldmap import owned_regions  # noqa: E402
from pactbreaker.victory import check_end, eliminate_if_empty, eliminate_many, score  # noqa: E402


def _regions_four_per_player():
    # Seat 0 owns region 0 (t0-3), seat 1 owns region 1 (t4-7), seat 2 owns region 2 (t8-11).
    return [0] * 4 + [1] * 4 + [2] * 4


def _empty(state, *territory_ids, armies=0):
    for territory_id in territory_ids:
        state.owner[territory_id] = None
        state.armies[territory_id] = armies


class TestScore:
    def test_full_region_counts_territories_and_bonus(self):
        state = make_state(_regions_four_per_player())
        assert score(state, 0) == 4 + 2

    def test_two_complete_regions(self):
        state = make_state(_regions_four_per_player())
        state.owner = [0] * 4 + [0] * 4 + [2] * 4
        assert score(state, 0) == 8 + 4

    def test_partial_region_counts_only_territories(self):
        state = make_state([0] * 3 + [None] + [1] * 4 + [2] * 4)
        assert score(state, 0) == 3

    def test_unknown_seat_rejected(self):
        state = make_state(_regions_four_per_player())
        with pytest.raises(ValueError, match="unknown seat"):
            score(state, 99)


class TestEliminateIfEmpty:
    def test_alive_with_land_is_untouched(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state(_regions_four_per_player())
        recorder = Recorder()
        assert eliminate_if_empty(state, 0, None, recorder) is False
        assert recorder.events == []
        assert calls == []
        assert state.alive() == [0, 1, 2]

    def test_ownerless_player_is_eliminated(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 4 + [2] * 4)
        recorder = Recorder()
        assert eliminate_if_empty(state, 1, None, recorder) is True
        assert state.players[1].alive is False
        # 3 players -> 2 remain -> rank 2 + 1 = 3
        assert state.players[1].rank == 3
        assert recorder.events == [
            {"type": "eliminated", "data": {"seat": 1, "by": None, "rank": 3}, "visible_to": None}
        ]
        assert calls == [("on_eliminated", 1), ("on_last_two",)]

    def test_last_two_not_fired_with_three_surviving(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        # seat 3 owns nothing; after elimination 3 remain -> no last-two ending
        state = make_state([0] * 4 + [1] * 4 + [2] * 3 + [None], seats=4)
        recorder = Recorder()
        assert eliminate_if_empty(state, 3, None, recorder) is True
        assert state.players[3].alive is False
        assert state.players[3].rank == 4
        assert calls == [("on_eliminated", 3)]

    def test_last_two_fired_exactly_at_two_surviving(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        # seat 2 owns nothing; seat 1 owns region 1; seat 0 owns region 0
        state = make_state([0] * 4 + [1] * 4 + [None] * 4, seats=3)
        assert eliminate_if_empty(state, 2, None, Recorder()) is True
        # 2 remain (0 and 1) -> the last-two ending fires
        assert calls == [("on_eliminated", 2), ("on_last_two",)]

    def test_killer_is_recorded_in_the_event(self, monkeypatch):
        stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 4 + [2] * 4)
        recorder = Recorder()
        assert eliminate_if_empty(state, 1, 0, recorder) is True
        assert recorder.events[0]["data"]["by"] == 0

    def test_elimination_is_idempotent(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 4 + [2] * 4)
        recorder = Recorder()
        assert eliminate_if_empty(state, 1, None, recorder) is True
        before = list(recorder.events)
        assert eliminate_if_empty(state, 1, None, recorder) is False
        assert recorder.events == before
        assert calls == [("on_eliminated", 1), ("on_last_two",)]

    def test_last_player_eliminated_gets_rank_one(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=1)
        recorder = Recorder()
        assert eliminate_if_empty(state, 0, None, recorder) is True
        assert state.alive() == []
        assert state.players[0].rank == 1
        assert calls == [("on_eliminated", 0)]

    def test_nothing_changes_when_game_is_over(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=1, phase=Phase.OVER)
        recorder = Recorder()
        assert eliminate_if_empty(state, 0, None, recorder) is False
        assert recorder.events == []
        assert calls == []

    def test_invalid_killer_rejected_and_state_untouched(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 4 + [2] * 4)
        recorder = Recorder()
        for bad in ("a bird", 1, 99, -1.5):
            with pytest.raises(ValueError):
                eliminate_if_empty(state, 1, bad, recorder)
        assert state.players[1].alive is True
        assert recorder.events == []
        assert calls == []

    def test_self_elimination_rejected(self, monkeypatch):
        stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [1] * 4 + [2] * 4)
        state.owner[8] = None
        state.armies[8] = 0
        with pytest.raises(ValueError, match="itself"):
            eliminate_if_empty(state, 2, 2, Recorder())

    def test_unknown_seat_rejected(self, monkeypatch):
        stub_pacts(monkeypatch)
        state = make_state(_regions_four_per_player())
        with pytest.raises(ValueError, match="unknown seat"):
            eliminate_if_empty(state, 99, None, Recorder())


class TestEliminateMany:
    def test_no_deaths_is_a_noop(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state(_regions_four_per_player())
        recorder = Recorder()
        eliminate_many(state, {0: (4, 8), 1: (4, 8), 2: (4, 8)}, recorder)
        assert recorder.events == []
        assert calls == []
        assert state.alive() == [0, 1, 2]

    def test_partial_elimination_ranks_best_dead_first(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state(_regions_four_per_player())
        for territory_id in range(4, 12):
            state.owner[territory_id] = None
            state.armies[territory_id] = 0
        # seat 0 survives with land; both other players died
        recorder = Recorder()
        before = {0: (4, 8), 1: (4, 8), 2: (3, 6)}
        eliminate_many(state, before, recorder)
        assert state.alive() == [0]
        assert state.players[1].alive is False
        assert state.players[2].alive is False
        assert state.players[0].alive is True
        assert state.players[0].rank is None
        # seat 1 (4 territories, 8 armies) ranks better than seat 2 (3 territories, 6 armies)
        assert state.players[1].rank == 2
        assert state.players[2].rank == 3
        assert [e["type"] for e in recorder.events] == ["eliminated", "eliminated"]
        assert recorder.events[0]["data"]["seat"] == 1
        assert recorder.events[0]["data"]["by"] is None
        assert calls == [("on_eliminated", 1), ("on_eliminated", 2)]

    def test_best_one_wins_when_everyone_dies(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=3)
        recorder = Recorder()
        before = {0: (3, 2), 1: (3, 16), 2: (3, 4)}
        eliminate_many(state, before, recorder)
        # seat 1 (most territories too) survives with rank 1
        assert state.alive() == [1]
        assert state.players[1].rank == 1
        assert state.players[0].alive is False
        assert state.players[2].alive is False
        # seat 2 (4 armies) ranks better than seat 0 (2 armies)
        assert state.players[2].rank == 2
        assert state.players[0].rank == 3
        assert calls == [("on_eliminated", 2), ("on_eliminated", 0)]

    def test_exact_tie_goes_to_lowest_seat(self, monkeypatch):
        stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=2)
        recorder = Recorder()
        before = {0: (2, 4), 1: (2, 4)}
        eliminate_many(state, before, recorder)
        assert state.players[0].rank == 1
        assert state.players[1].rank == 2
        assert state.alive() == [0]

    def test_survivor_is_not_ranked_and_last_two_end_pacts(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [1] * 4 + [2] * 4, seats=3)
        # empty seat 2's land (region 2)
        for territory_id in range(8, 12):
            state.owner[territory_id] = None
            state.armies[territory_id] = 0
        recorder = Recorder()
        before = {0: (4, 8), 1: (4, 8), 2: (4, 8)}
        eliminate_many(state, before, recorder)
        assert state.alive() == [0, 1]
        assert state.players[0].rank is None
        assert state.players[1].rank is None
        assert state.players[2].rank == 3
        assert calls == [("on_eliminated", 2), ("on_last_two",)]

    def test_already_dead_players_are_ignored(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 8, seats=2)
        state.players[1].alive = False
        state.players[1].rank = 4
        recorder = Recorder()
        eliminate_many(state, {0: (4, 8), 1: (4, 8)}, recorder)
        assert state.players[1].alive is False
        assert state.players[1].rank == 4
        assert recorder.events == []
        assert calls == []

    def test_invalid_input_rejected_and_state_untouched(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([0] * 4 + [None] * 8, seats=2)
        recorder = Recorder()
        with pytest.raises(ValueError, match="non-negative"):
            eliminate_many(state, {0: (-1, 2)}, recorder)
        with pytest.raises(ValueError, match="exceeds map size"):
            eliminate_many(state, {0: (99, 2)}, recorder)
        with pytest.raises(ValueError, match="territories, armies"):
            eliminate_many(state, {0: (4,)}, recorder)
        with pytest.raises(ValueError, match="unknown seat"):
            eliminate_many(state, {99: (4, 8)}, recorder)
        assert state.alive() == [0, 1]
        assert recorder.events == []
        assert calls == []

    def test_game_over_phase_is_respected(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=2, phase=Phase.OVER)
        recorder = Recorder()
        eliminate_many(state, {0: (2, 2), 1: (2, 2)}, recorder)
        assert recorder.events == []
        assert calls == []
        assert state.alive() == [0, 1]

    def test_survivor_survives_all_die_and_is_not_evicted(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        state = make_state([None] * 12, seats=2)
        recorder = Recorder()
        before = {0: (2, 4), 1: (2, 4)}
        eliminate_many(state, before, recorder)
        assert state.players[0].alive is True
        assert state.players[0].rank == 1
        assert state.players[1].rank == 2
        assert calls == [("on_eliminated", 1)]


class TestCheckEndLastStanding:
    def test_not_over_with_two_alive(self):
        state = make_state(_regions_four_per_player())
        recorder = Recorder()
        assert check_end(state, recorder, False) is False
        assert recorder.events == []

    def test_over_with_one_alive(self):
        state = make_state(_regions_four_per_player())
        state.players[1].alive = False
        state.players[1].rank = 3
        state.players[2].alive = False
        state.players[2].rank = 2
        recorder = Recorder()
        assert check_end(state, recorder, False) is True
        assert state.winner == 0
        assert state.phase == Phase.OVER
        assert state.players[0].rank == 1
        assert state.players[1].rank == 3
        assert state.players[2].rank == 2
        assert recorder.events[0]["type"] == "game_over"
        assert recorder.events[0]["data"]["reason"] == "last_standing"
        assert recorder.events[0]["data"]["winner"] == 0
        assert recorder.events[0]["data"]["ranking"] == [0, 2, 1]

    def test_universal_one_alive_even_in_round_limit_mode(self):
        settings = Settings(win_mode="round_limit", round_limit=10)
        state = make_state(_regions_four_per_player(), settings=settings)
        state.players[1].alive = False
        state.players[1].rank = 3
        state.players[2].alive = False
        state.players[2].rank = 2
        recorder = Recorder()
        assert check_end(state, recorder, True) is True
        assert state.winner == 0
        assert recorder.events[0]["data"]["reason"] == "elimination"

    def test_no_players_alive_ends_the_game(self):
        state = make_state([None] * 12, seats=2)
        state.players[0].alive = False
        state.players[0].rank = 1
        state.players[1].alive = False
        state.players[1].rank = 2
        recorder = Recorder()
        assert check_end(state, recorder, False) is True
        assert state.winner is None
        assert recorder.events[0]["data"]["reason"] == "elimination"

    def test_idempotent_when_already_over(self):
        state = make_state(_regions_four_per_player())
        state.players[1].alive = False
        state.players[1].rank = 2
        state.players[2].alive = False
        state.players[2].rank = 3
        recorder = Recorder()
        assert check_end(state, recorder, False) is True
        assert check_end(state, recorder, False) is True
        assert len(recorder.events) == 1


class TestCheckEndDomination:
    def test_winning_at_round_end(self):
        settings = Settings(win_mode="domination", domination_share=0.5)
        state = make_state([0] * 6 + [1] * 6, seats=2, settings=settings)
        recorder = Recorder()
        assert check_end(state, recorder, True) is True
        assert state.winner == 0
        assert state.phase == Phase.OVER

    def test_not_over_below_threshold(self):
        settings = Settings(win_mode="domination", domination_share=0.6)
        # 6 territories each of 12 = 50% < 60%
        state = make_state([0] * 6 + [1] * 6, seats=2, settings=settings)
        assert check_end(state, Recorder(), True) is False

    def test_not_decided_before_round_end(self):
        settings = Settings(win_mode="domination", domination_share=0.4)
        state = make_state([0] * 6 + [1] * 6, seats=2, settings=settings)
        assert check_end(state, Recorder(), False) is False

    def test_share_tie_breaks_by_armies(self):
        settings = Settings(win_mode="domination", domination_share=0.5)
        state = make_state(
            [0] * 6 + [1] * 6,
            seats=2,
            settings=settings,
            armies_map=[2 if i < 6 else 20 for i in range(12)],
        )
        assert check_end(state, Recorder(), True) is True
        assert state.winner == 1

    def test_winner_is_whoever_reaches_the_share(self):
        settings = Settings(win_mode="domination", domination_share=0.6)
        state = make_state([0] * 8 + [1] * 4, seats=2, settings=settings)
        assert check_end(state, Recorder(), True) is True
        assert state.winner == 0


class TestCheckEndRoundLimit:
    def test_not_over_before_limit(self):
        settings = Settings(win_mode="round_limit", round_limit=5)
        state = make_state(_regions_four_per_player(), settings=settings, round=4)
        assert check_end(state, Recorder(), True) is False

    def test_over_at_limit_with_clear_winner(self):
        settings = Settings(win_mode="round_limit", round_limit=5)
        state = make_state([0] * 4 + [1] * 4 + [2] * 4, settings=settings, round=5)
        recorder = Recorder()
        # seat 0 and 1 both score 6, seat 2 scores 6: tie -> armies -> all 8 -> extra rounds
        assert check_end(state, recorder, True) is False
        # seat 0 gains an extra territory (not complete region)
        state.owner = [0] * 5 + [1] * 4 + [2] * 3
        recorder2 = Recorder()
        assert check_end(state, recorder2, True) is True
        assert state.winner == 0
        assert recorder2.events[0]["data"]["reason"] == "round_limit"

    def test_tie_broken_by_most_armies(self):
        settings = Settings(win_mode="round_limit", round_limit=3)
        state = make_state(
            _regions_four_per_player(),
            settings=settings,
            round=3,
            armies_map=[5 if i < 4 else 2 for i in range(12)],
        )
        assert check_end(state, Recorder(), True) is True
        assert state.winner == 0

    def test_full_tie_continues_to_extra_rounds(self):
        settings = Settings(win_mode="round_limit", round_limit=3)
        state = make_state(_regions_four_per_player(), settings=settings, round=3)
        # all scores 6, all armies 8 -> exact tie
        assert check_end(state, Recorder(), True) is False

    def test_not_decided_before_round_end(self):
        settings = Settings(win_mode="round_limit", round_limit=3)
        state = make_state(_regions_four_per_player(), settings=settings, round=3)
        assert check_end(state, Recorder(), False) is False

    def test_round_limit_zero_never_ends_by_time(self):
        settings = Settings(win_mode="round_limit", round_limit=0)
        state = make_state(_regions_four_per_player(), settings=settings, round=99)
        assert check_end(state, Recorder(), True) is False


class TestRankingOrder:
    def test_ranking_lists_winner_first_and_everyone(self):
        state = make_state(_regions_four_per_player(), seats=4)
        state.players[1].alive = False
        state.players[1].rank = 3
        state.players[2].alive = False
        state.players[2].rank = 2
        state.players[3].alive = False
        state.players[3].rank = 4
        recorder = Recorder()
        assert check_end(state, recorder, False) is True
        assert recorder.events[0]["data"]["ranking"] == [0, 2, 1, 3]

    def test_ranking_includes_unranked_dead_players(self):
        state = make_state(_regions_four_per_player(), seats=4)
        state.players[1].alive = False
        state.players[1].rank = None
        state.players[2].alive = False
        state.players[2].rank = None
        state.players[3].alive = False
        state.players[3].rank = None
        state.owner = [0] * 4 + [None] * 8  # seat 0 holds region 0; others dead
        recorder = Recorder()
        assert check_end(state, recorder, False) is True
        ranking = recorder.events[0]["data"]["ranking"]
        assert set(ranking) == {0, 1, 2, 3}
        assert ranking[0] == 0

    def test_all_die_best_survivor_wins_and_ranks(self, monkeypatch):
        calls = stub_pacts(monkeypatch)
        # Everyone is empty after the Final Plague: three die, one survives.
        state = make_state([None] * 12, seats=3)
        recorder = Recorder()
        before = {0: (2, 4), 1: (4, 8), 2: (3, 6)}
        eliminate_many(state, before, recorder)
        assert state.alive() == [1]
        assert state.players[1].rank == 1
        assert state.players[2].rank == 2
        assert state.players[0].rank == 3
        recorder2 = Recorder()
        assert check_end(state, recorder2, False) is True
        assert recorder2.events[0]["data"]["winner"] == 1
        assert recorder2.events[0]["data"]["ranking"] == [1, 2, 0]



# ---------------------------------------------------------------------------
# Hypothesis property tests
# ---------------------------------------------------------------------------
import sys as _sys
import types as _types

import pytest  # noqa: E402
from hypothesis import given
from hypothesis import strategies as _hs


def _stubbed_pacts_module(monkeypatch=None):
    """Install a silent fake pactbreaker.pacts; restore it afterwards."""
    old = _sys.modules.get("pactbreaker.pacts")
    stub = _types.ModuleType("pactbreaker.pacts")
    stub.on_eliminated = lambda *args: None
    stub.on_last_two = lambda *args: None
    _sys.modules["pactbreaker.pacts"] = stub

    def restore():
        if old is not None:
            _sys.modules["pactbreaker.pacts"] = old
        else:
            del _sys.modules["pactbreaker.pacts"]

    return restore


@given(
    before_territories=_hs.lists(_hs.integers(min_value=1, max_value=4), min_size=3, max_size=3),
)
def test_eliminate_many_all_dead_property(before_territories):
    """When everyone dies, the best-held player survives with rank 1 and the rest are ranked."""
    owners = [None] * 12
    state = make_state(owners, seats=3)
    before = {seat: (before_territories[seat], 8) for seat in range(3)}
    recorder = Recorder()
    restore = _stubbed_pacts_module()
    try:
        eliminate_many(state, before, recorder)
    finally:
        restore()
    winner = max(before, key=lambda s: before[s][0])
    assert state.players[winner].alive is True
    assert state.players[winner].rank == 1
    for seat in (0, 1, 2):
        if seat == winner:
            continue
        assert state.players[seat].alive is False
        assert state.players[seat].rank is not None
    ranks = [state.players[s].rank for s in (0, 1, 2)]
    assert len(set(ranks)) == 3
    assert ranks.index(1) == winner
    assert recorder.events[0]["data"]["by"] is None


@given(seats=_hs.sampled_from([2, 3]))
def test_check_end_invariants_property(seats):
    """After a last-standing ending the result is internally consistent."""
    state = make_state([0] * 4 + [None] * 8, seats=seats)
    for seat in range(1, seats):
        state.players[seat].alive = False
        state.players[seat].rank = seat + 1
    recorder = Recorder()
    assert check_end(state, recorder, True) is True
    assert state.phase == Phase.OVER
    assert state.winner == 0
    ranking = recorder.events[0]["data"]["ranking"]
    assert set(ranking) == set(range(seats))
    assert len(ranking) == seats
    ranks = [state.players[s].rank for s in ranking]
    assert len(set(ranks)) == seats
    assert ranking[0] == 0
    assert state.players[0].rank == 1


@given(owners=_hs.lists(
    _hs.sampled_from([0, 1, 2, None]), min_size=12, max_size=12
))
def test_owned_regions_consistency_property(owners):
    """owned_regions reports exactly the complete regions."""
    state = make_state(owners, seats=3)
    for region in (0, 1, 2):
        members = [t for t in range(12) if t // 4 == region]
        owners_of = [state.owner[t] for t in members]
        if all(o == owners_of[0] for o in owners_of) and owners_of[0] is not None:
            assert region in owned_regions(state, owners_of[0])
        else:
            for s in (0, 1, 2):
                assert region not in owned_regions(state, s)
