"""Tests for pactbreaker.estimate: hand-computed formula, monotonicity, shared servers, measured data."""

from __future__ import annotations

import dataclasses

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pactbreaker.estimate import decisions, duration
from pactbreaker.model import Settings

BASE = Settings()  # 4 players, 24 territories, 6 messages, last standing, Final Plague round 30


def two_seats(seconds: float = 60.0) -> list[dict]:
    return [
        {"name": "Red", "seconds": seconds, "server": "s0"},
        {"name": "Blue", "seconds": seconds, "server": "s1"},
    ]


def test_hand_computed_decisions():
    """(3 core + 6/4 messages) * (1 + 12/48 map) = 5.625 per turn; (10 + 2*2) rounds * 4 players = 56 turns."""
    low, expected, high = decisions(BASE)
    assert expected == pytest.approx(56 * 5.625)  # 315
    assert low == pytest.approx(0.5 * expected)
    assert high == pytest.approx(2.0 * expected)
    assert low <= expected <= high


def test_round_limit_fixes_the_rounds_but_not_the_length_of_a_turn():
    s = dataclasses.replace(BASE, win_mode="round_limit", round_limit=7, final_plague_round=0)
    low, expected, high = decisions(s)
    assert (low, expected, high) == pytest.approx((0.7 * 157.5, 157.5, 1.5 * 157.5))


def test_final_plague_caps_the_high():
    s = dataclasses.replace(BASE, final_plague_round=5)
    low, expected, high = decisions(s)
    # armies 24, income 4, losses 4, 12, 28, 60: 60 >= 24 + 4*4 at k=4 -> cap 5 + 4
    assert expected == pytest.approx(9 * 4 * 5.625)
    # armies 72: losses add to 124 >= 72 + 4*5 at k=5 -> cap 5 + 5, but turns may be long: 9 * 1.5 rounds' worth
    assert high == pytest.approx(9 * 1.5 * 4 * 5.625)
    assert low == pytest.approx(9 * 0.7 * 4 * 5.625)


def test_final_plague_growth_one_is_linear():
    s = dataclasses.replace(BASE, final_plague_round=5, plague_growth=1, plague_first=8)
    # losses 8 per round, the first in round 5: 8n >= 24 + 4n at the 6th loss -> round 10; high armies 72: 18th -> 22
    low, expected, high = decisions(s)
    assert expected == pytest.approx(10 * 4 * 5.625)
    assert high == pytest.approx(22 * 4 * 5.625)


def test_duration_hand_computed():
    out = duration(BASE, two_seats(60.0))
    assert out["expected"] == pytest.approx(315 * 60.0)  # decisions x average seconds
    assert out["slowest"] == "Red"
    assert out["low"] < out["expected"] < out["high"]


def test_server_key_is_unused_and_missing_seconds_count_as_zero():
    """Only one player acts at a time: the server changes nothing, and people and bots cost no time."""
    with_server = duration(BASE, [{"seconds": 60, "server": "same"}, {"seconds": 60, "server": "same"}])
    without_server = duration(BASE, [{"seconds": 60}, {"seconds": 60}])
    assert with_server == without_server
    mixed = duration(BASE, [{"name": "Red", "seconds": 60}, {"name": "Ann"}])  # Ann has no seconds
    assert mixed["expected"] == pytest.approx(315 * 30.0)  # average of 60 and 0
    assert mixed["slowest"] == "Red"


def test_measured_replaces_the_guess():
    out = duration(BASE, two_seats(60.0), measured={"decisions": (10, 20, 30), "seconds": 5.0})
    assert out["expected"] == pytest.approx(20 * 5.0)  # 100
    assert decisions(BASE, measured={"decisions": [1, 2, 3]}) == (1.0, 2.0, 3.0)


def test_odd_seats():
    with pytest.raises(ValueError):
        duration(BASE, [])
    with pytest.raises(ValueError):
        duration(BASE, [{"seconds": -1}])
    with pytest.raises(ValueError):
        duration(BASE, [{"seconds": "fast"}])
    # a seat with neither seconds nor server is fine: it costs no time
    assert duration(BASE, [{"name": "Bot"}])["expected"] == 0.0


def test_odd_settings_rejected():
    with pytest.raises(ValueError):
        decisions(dataclasses.replace(BASE, players=1))
    with pytest.raises(ValueError):
        decisions(dataclasses.replace(BASE, territories=0))
    with pytest.raises(ValueError):
        decisions(dataclasses.replace(BASE, messages_per_turn=-1))
    with pytest.raises(ValueError):
        decisions(dataclasses.replace(BASE, win_mode="round_limit", round_limit=0))


players_st = st.integers(2, 6)
territories_st = st.integers(12, 60)
messages_st = st.integers(0, 6)
seconds_st = st.floats(1.0, 300.0, allow_nan=False)


@given(players_st, players_st, territories_st, territories_st, messages_st, messages_st, seconds_st, seconds_st)
def test_more_players_bigger_map_slower_model_never_shorter(
    p1: int, p2: int, t1: int, t2: int, m1: int, m2: int, s1: float, s2: float
):
    """The three settings with most effect only ever lengthen the estimate."""
    def est(players: int, territories: int, messages: int, seconds: float) -> float:
        s = dataclasses.replace(BASE, players=players, territories=territories, messages_per_turn=messages)
        return duration(s, [{"seconds": seconds, "server": "x"}])["expected"]

    plo, phi = sorted((p1, p2))
    tlo, thi = sorted((t1, t2))
    mlo, mhi = sorted((m1, m2))
    slo, shi = sorted((s1, s2))
    assert est(phi, tlo, mlo, slo) >= est(plo, tlo, mlo, slo) - 1e-9
    assert est(plo, thi, mlo, slo) >= est(plo, tlo, mlo, slo) - 1e-9
    assert est(plo, tlo, mhi, slo) >= est(plo, tlo, mlo, slo) - 1e-9
    assert est(plo, tlo, mlo, shi) >= est(plo, tlo, mlo, slo) - 1e-9


@given(players_st, territories_st, messages_st)
def test_low_expected_high_ordered_and_positive(players: int, territories: int, messages: int):
    s = dataclasses.replace(BASE, players=players, territories=territories, messages_per_turn=messages)
    low, expected, high = decisions(s)
    assert 0 < low <= expected <= high
    out = duration(s, two_seats(30.0))
    assert 0 < out["low"] <= out["expected"] <= out["high"]


@given(st.floats(0.0, 120.0, allow_nan=False), st.floats(0.0, 120.0, allow_nan=False))
def test_duration_is_decisions_times_average_seconds(a: float, b: float):
    s = dataclasses.replace(BASE, final_plague_round=0)
    out = duration(s, [{"seconds": a}, {"seconds": b}])
    low, expected, high = decisions(s)
    average = (a + b) / 2.0
    assert out["expected"] == pytest.approx(expected * average)
    assert out["low"] == pytest.approx(low * average)
    assert out["high"] == pytest.approx(high * average)


def test_zero_seconds_seat_still_works():
    """A person or fast bot seat: no crash, and the estimate stays positive."""
    out = duration(BASE, two_seats(0.0))
    assert out["expected"] == 0.0 or out["low"] == 0.0  # both seats at 0 seconds -> 0
    assert duration(BASE, two_seats(0.0))["slowest"] == "Red"