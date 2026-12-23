"""Tests for pactbreaker.elo: hand-computed duels, zero sum, ties, identical setups, safe JSON."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pactbreaker.elo import START_RATING, Scoreboard, setup_key, update

A, B, C = "m1|xhigh|", "m1|low|", "m2|xhigh|"


def test_hand_computed_equal_ratings():
    """1500 v 1500, k=24: each duel is a coin flip by expectation, so +12 and -12."""
    out = update({A: 1500.0, B: 1500.0}, [[A], [B]])
    assert out[A] == pytest.approx(1512.0)
    assert out[B] == pytest.approx(1488.0)
    assert out[A] + out[B] == pytest.approx(1500.0 + 1500.0)


def test_hand_computed_upset():
    """The stronger player wins the expected share; the loser pays exactly what the winner gains."""
    out = update({A: 1600.0, B: 1500.0}, [[A], [B]])
    expected_a = 1.0 / (1.0 + 10.0 ** ((1500.0 - 1600.0) / 400.0))
    assert out[A] == pytest.approx(1600.0 + 24 * (1.0 - expected_a))
    assert out[B] == pytest.approx(1500.0 - 24 * (1.0 - expected_a))  # E_b = 1 - E_a
    assert out[A] + out[B] == pytest.approx(3100.0)


def test_tie_group():
    """Same rank: each side got 0.5. Equal ratings: nothing moves. Unequal: the weaker gains."""
    assert update({A: 1500.0, B: 1500.0}, [[A, B]]) == {A: 1500.0, B: 1500.0}
    out = update({A: 1600.0, B: 1500.0}, [[A, B]])
    expected_a = 1.0 / (1.0 + 10.0 ** ((1500.0 - 1600.0) / 400.0))
    assert out[A] == pytest.approx(1600.0 + 24 * (0.5 - expected_a))  # the stronger one loses points
    assert out[B] == pytest.approx(1500.0 + 24 * (expected_a - 0.5))
    assert out[A] + out[B] == pytest.approx(3100.0)


def test_identical_setup_in_two_seats_never_changes_itself():
    """Two copies of one setup: their duel is skipped, and a lone copy in a tie changes nothing."""
    out = update({A: 1500.0}, [[A, A], [B]])  # B unknown, starts at 1500 too
    # the two A copies duel nothing; each duels B once, so A moves twice as far as one duel
    out2 = update({A: 1500.0, B: 1500.0}, [[A, A], [B]])
    assert out2[A] == pytest.approx(1500.0 + 2 * 12.0)
    assert out2[B] == pytest.approx(1500.0 - 2 * 12.0)
    assert out[A] + out[B] == pytest.approx(START_RATING + START_RATING)
    # both copies tied alone: nothing at all
    assert update({A: 1500.0}, [[A, A]]) == {A: 1500.0}


def test_unknown_keys_start_at_default_and_input_untouched():
    ratings = {A: 1500.0}
    out = update(ratings, [[A], [B]])
    assert ratings == {A: 1500.0}  # not changed
    assert B in out
    assert out[A] != 1500.0


def test_absurd_ratings_do_not_overflow():
    """Ratings billions apart: the power is clamped, and the sum still adds up."""
    out = update({A: -1e9, B: 1e9}, [[A], [B]])
    # the clamp makes the expected score 0, so the maximum k moves, and the sum still adds up
    assert out[A] == pytest.approx(-1e9 + 24.0)
    assert out[B] == pytest.approx(1e9 - 24.0)
    assert sum(out.values()) == pytest.approx(0.0)


def test_k_scales_linearly():
    one = update({A: 1500.0, B: 1500.0}, [[A], [B]], k=24)
    two = update({A: 1500.0, B: 1500.0}, [[A], [B]], k=48)
    assert one[A] - 1500.0 == pytest.approx((two[A] - 1500.0) / 2.0)


# strategy: distinct keys split into groups (ties), rating per key
ranking_st = st.lists(st.text(min_size=1, max_size=4), min_size=2, max_size=8, unique=True).flatmap(
    lambda keys: st.tuples(
        st.just(keys),
        st.lists(st.sampled_from(keys), min_size=len(keys), max_size=len(keys)).map(lambda picks: sorted(picks)),
    )
)


@given(st.floats(1200, 2000, allow_nan=False), st.integers(2, 6))
def test_zero_sum_property(base: float, n: int):
    """Points won and lost always add up to zero, whatever the ranking."""
    keys = [f"k{i}" for i in range(n)]
    ratings = {k: base + 50 * i for i, k in enumerate(keys)}
    # worst case shape: one group per player, best first
    ranking = [[k] for k in keys]
    out = update(ratings, ranking)
    assert sum(out.values()) == pytest.approx(sum(ratings.values()))
    # and with ties mixed in
    ranking = [keys, [keys[0]]] if n > 2 else [keys]
    out = update(ratings, ranking)
    assert sum(out.values()) == pytest.approx(sum(ratings.values()))


def test_setup_key():
    assert setup_key("m1", "xhigh", None) == "m1|xhigh|"
    assert setup_key("m1", "xhigh", "schemer") != setup_key("m1", "xhigh", None)
    assert setup_key("m1", "low", None) != setup_key("m1", "xhigh", None)
    assert isinstance(setup_key("m", "t", None), str)


def test_scoreboard_counts_and_history(tmp_path):
    path = tmp_path / "board.json"
    board = Scoreboard(path)
    board.record({"ranking": [[A], [B]]})
    board.record({"ranking": [[B], [A]]})
    table = board.table()
    assert {row["setup"] for row in table} == {A, B}
    by_setup = {row["setup"]: row for row in table}
    assert by_setup[A]["games"] == 2 and by_setup[A]["wins"] == 1 and by_setup[A]["losses"] == 1
    history = board.history(A)
    assert len(history) == 2
    assert history[0]["rating"] == pytest.approx(1512.0)
    # game 2: B beats A; A was 1512, B was 1488, so A loses 24 * E_a
    e_a = 1.0 / (1.0 + 10.0 ** ((1488.0 - 1512.0) / 400.0))
    assert history[1]["rating"] == pytest.approx(1512.0 - 24.0 * e_a)
    # reopen: state survived the file
    again = Scoreboard(path)
    assert again.table() == table
    assert again.history(A) == history


def test_scoreboard_uncounted_listed_but_nothing_changes(tmp_path):
    path = tmp_path / "board.json"
    board = Scoreboard(path)
    board.record({"ranking": [[A], [B]]})
    before = board.table()
    board.record({"ranking": [[B], [A]], "counted": False, "reason": "cheat used"})
    assert board.table() == before
    assert board.history(A) == [{"game": 1, "rating": pytest.approx(1512.0)}]
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert len(raw["log"]) == 2 and raw["log"][1]["counted"] is False


def test_scoreboard_writes_atomically(tmp_path, monkeypatch):
    """A failure while writing leaves the old file intact and no half file behind."""
    path = tmp_path / "board.json"
    board = Scoreboard(path)
    board.record({"ranking": [[A], [B]]})
    good = path.read_text(encoding="utf-8")
    monkeypatch.setattr(json, "dump", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        board.record({"ranking": [[B], [A]]})
    assert path.read_text(encoding="utf-8") == good
    assert list(tmp_path.iterdir()) == [path]  # no .tmp left behind


def test_scoreboard_rejects_odd_input(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    for bad in ({}, {"ranking": []}, {"ranking": [[]]}, {"ranking": [[1]]}, {"ranking": "AB"}):
        with pytest.raises(ValueError):
            board.record(bad)


def test_scoreboard_ties_and_doubles(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [[A, A], [B]]})  # identical setup: its own duel counts nowhere
    row_a = next(r for r in board.table() if r["setup"] == A)
    # the A v A duel counts nowhere; each A copy won one duel against B, and they tied with each other
    assert row_a["wins"] == 2 and row_a["ties"] == 1 and row_a["games"] == 1