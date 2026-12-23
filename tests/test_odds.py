"""Odds tests. The two tables of PLAN.md section 2 are the answer key: every number in
them is checked here. Small cases are hand-computed; big cases are cross-checked
against a plain simulation that does not share code with odds.py."""

import random
import time
from fractions import Fraction

import pytest
from hypothesis import given, settings, strategies as st

from pactbreaker.odds import capture_chance, expected_losses, roll_distribution

# PLAN.md section 2, first table: chance per roll, in percent, by outcome.
TABLE1 = {
    (3, 2): {(0, 2): 37.17, (1, 1): 33.58, (2, 0): 29.26},
    (2, 2): {(0, 2): 22.76, (1, 1): 32.41, (2, 0): 44.83},
    (1, 2): {(0, 1): 25.46, (1, 0): 74.54},
    (3, 1): {(0, 1): 65.97, (1, 0): 34.03},
    (2, 1): {(0, 1): 57.87, (1, 0): 42.13},
    (1, 1): {(0, 1): 41.67, (1, 0): 58.33},
}

# PLAN.md section 2, second table: chance of taking a territory fought to the end.
TABLE2 = {
    2: {3: 65.6, 5: 89.0, 8: 98.0, 10: 99.4, 15: 100.0},
    3: {3: 47.0, 5: 76.9, 8: 94.7, 10: 98.1, 15: 99.9},
    5: {3: 20.6, 5: 50.6, 8: 81.8, 10: 91.6, 15: 99.0},
    8: {3: 5.4, 5: 22.4, 8: 54.7, 10: 72.4, 15: 94.3},
    10: {3: 2.1, 5: 11.8, 8: 38.0, 10: 56.8, 15: 87.7},
}


# --- the tables, every number ---

@pytest.mark.parametrize("pair,expected", sorted(TABLE1.items()))
def test_table1_roll_distribution(pair, expected):
    na, nd = pair
    dist = roll_distribution(na, nd)
    assert set(dist) == set(expected)
    for key, percent in expected.items():
        assert round(dist[key] * 100, 2) == percent, f"{na}v{nd} {key}"
    assert sum(dist.values()) == pytest.approx(1.0, abs=1e-9)


@pytest.mark.parametrize("defenders", sorted(TABLE2))
def test_table2_capture_chance(defenders):
    for attackers, percent in TABLE2[defenders].items():
        got = round(capture_chance(attackers, defenders) * 100, 1)
        assert got == percent, f"{attackers} v {defenders}"


# --- hand-computed cases ---

def test_one_vs_one_by_hand():
    dist = roll_distribution(1, 1)
    assert dist[(0, 1)] == pytest.approx(float(Fraction(15, 36)))  # attacker rolls higher
    assert dist[(1, 0)] == pytest.approx(float(Fraction(21, 36)))  # defender wins ties
    assert capture_chance(1, 1) == pytest.approx(float(Fraction(15, 36)))


def test_two_vs_one_by_hand():
    # one roll: the attacker wins when at least one of two dice beats the defender die
    assert roll_distribution(2, 1)[(0, 1)] == pytest.approx(float(Fraction(125, 216)))
    # fought to the end: win the roll (capture), or lose the army and fight 1 v 1 on
    assert capture_chance(2, 1) == pytest.approx(float(Fraction(125, 216) + Fraction(91, 216) * Fraction(15, 36)))


def test_max_loss_one_is_one_roll():
    # with a budget of one loss, capture is only possible on the first roll:
    # the defender must lose both dice at once.
    dist = roll_distribution(3, 2)
    assert capture_chance(3, 2, max_loss=1) == pytest.approx(float(Fraction(2890, 7776)))
    assert dist[(0, 2)] == pytest.approx(float(Fraction(2890, 7776)))


def test_expected_losses_one_vs_one_by_hand():
    e_att, e_def = expected_losses(1, 1)
    assert e_att == pytest.approx(float(Fraction(21, 36)))  # loses unless the first roll wins
    assert e_def == pytest.approx(float(Fraction(15, 36)))


def test_expected_losses_one_vs_two_by_hand():
    # 55/216 of the time the attacker wins the pair and fights on as (1, 1);
    # 161/216 of the time the attacker is spent.
    e_att = Fraction(55, 216) * Fraction(21, 36) + Fraction(161, 216)
    e_def = Fraction(55, 216) * (1 + Fraction(15, 36))
    got_att, got_def = expected_losses(1, 2)
    assert got_att == pytest.approx(float(e_att))
    assert got_def == pytest.approx(float(e_def))


def test_expected_losses_with_max_loss_by_hand():
    # budget of one loss over 3 v 2: outcomes 2890/7776 capture (0 lost by the
    # attacker, 2 by the defender), 2611/7776 stop after one loss each, 2275/7776
    # spend two attacker losses.
    e_att = Fraction(2611 * 1 + 2275 * 2, 7776)
    e_def = Fraction(2890 * 2 + 2611 * 1, 7776)
    got_att, got_def = expected_losses(3, 2, max_loss=1)
    assert got_att == pytest.approx(float(e_att))
    assert got_def == pytest.approx(float(e_def))


# --- an independent simulation, no shared code with odds.py ---

def _simulate_capture(a: int, d: int, max_loss: int | None, rng: random.Random,
                      ad: int = 3, dd: int = 2) -> bool:
    lost = 0
    while True:
        na, nd = min(ad, a), min(dd, d)
        at = sorted((rng.randint(1, 6) for _ in range(na)), reverse=True)
        dt = sorted((rng.randint(1, 6) for _ in range(nd)), reverse=True)
        wins = sum(1 for i in range(min(na, nd)) if at[i] > dt[i])
        a -= min(na, nd) - wins
        d -= wins
        lost += min(na, nd) - wins
        if d <= 0:
            return True  # the target is taken, whatever the cost
        if max_loss is not None and lost >= max_loss:
            return False
        if a <= 0:
            return False


def _simulate_losses(a: int, d: int, max_loss: int | None, rng: random.Random) -> tuple[int, int]:
    lost_a = lost_d = 0
    while True:
        na, nd = min(3, a), min(2, d)
        at = sorted((rng.randint(1, 6) for _ in range(na)), reverse=True)
        dt = sorted((rng.randint(1, 6) for _ in range(nd)), reverse=True)
        wins = sum(1 for i in range(min(na, nd)) if at[i] > dt[i])
        al, dl = min(na, nd) - wins, wins
        a -= al
        d -= dl
        lost_a += al
        lost_d += dl
        if d <= 0 or a <= 0 or (max_loss is not None and lost_a >= max_loss):
            return lost_a, lost_d


@pytest.mark.parametrize("a,d", [(3, 2), (5, 3), (8, 5), (2, 8), (4, 4)])
def test_capture_chance_matches_simulation(a, d):
    rng = random.Random(20261222)
    trials = 20_000
    wins = sum(_simulate_capture(a, d, None, rng) for _ in range(trials))
    got = capture_chance(a, d)
    assert abs(wins / trials - got) < 0.05


@pytest.mark.parametrize("a,d,m", [(3, 2, 1), (5, 3, 2), (4, 4, 3), (6, 2, 4)])
def test_capture_chance_with_max_loss_matches_simulation(a, d, m):
    rng = random.Random(7)
    trials = 20_000
    wins = sum(_simulate_capture(a, d, m, rng) for _ in range(trials))
    got = capture_chance(a, d, max_loss=m)
    assert abs(wins / trials - got) < 0.05


@pytest.mark.parametrize("a,d", [(3, 2), (5, 3), (2, 5)])
def test_expected_losses_match_simulation(a, d):
    rng = random.Random(99)
    trials = 20_000
    ea = ed = 0.0
    for _ in range(trials):
        x, y = _simulate_losses(a, d, None, rng)
        ea += x
        ed += y
    ea /= trials
    ed /= trials
    got_att, got_def = expected_losses(a, d)
    assert abs(ea - got_att) < 0.05
    assert abs(ed - got_def) < 0.05


# --- edge rules from CONTRACTS.md ---

def test_edge_rules():
    assert capture_chance(5, 0) == 1.0  # no defenders: taken without dice
    assert capture_chance(0, 5) == 0.0
    assert capture_chance(0, 0) == 1.0  # defenders rule comes first
    assert capture_chance(-3, 5) == 0.0
    assert capture_chance(5, -2) == 1.0
    assert capture_chance(3, 2, max_loss=0) == 0.0
    assert capture_chance(3, 2, max_loss=-5) == 0.0
    assert expected_losses(5, 0) == (0.0, 0.0)
    assert expected_losses(0, 5) == (0.0, 0.0)
    assert expected_losses(3, 2, max_loss=0) == (0.0, 0.0)


def test_bad_dice_counts():
    for args in ((0, 2), (1, 0), (-1, 2), (2, -3)):
        with pytest.raises(ValueError):
            roll_distribution(*args)
        with pytest.raises(ValueError):
            capture_chance(3, 2, attack_dice=args[0], defend_dice=args[1])


def test_too_many_dice_to_enumerate():
    with pytest.raises(ValueError):
        roll_distribution(30, 30)


def test_non_int_arguments():
    with pytest.raises(TypeError):
        roll_distribution(1.5, 2)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        capture_chance("3", 2)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        expected_losses(3, 2, max_loss=1.0)  # type: ignore[arg-type]


def test_distribution_is_a_fresh_copy():
    first = roll_distribution(2, 2)
    first[(9, 9)] = -1.0
    assert (9, 9) not in roll_distribution(2, 2)


# --- speed and caching ---

def test_three_hundred_v_three_hundred_is_fast():
    start = time.perf_counter()
    got = capture_chance(300, 300)
    elapsed = time.perf_counter() - start
    assert 0.0 < got < 1.0
    assert elapsed < 1.0, f"300 v 300 took {elapsed:.2f}s"
    assert expected_losses(300, 300)[0] < 300.0  # same DP, cached


def test_scaled_down_battle_still_answers(monkeypatch):
    import pactbreaker.odds as odds_mod

    monkeypatch.setattr(odds_mod, "_MAX_STATES", 100)
    got = capture_chance(20, 20)  # 400 states: over the budget, so scaled down
    assert 0.0 < got < 1.0


def test_concurrent_games_agree():
    import threading

    keys = [(12, 7, None), (9, 6, 3), (15, 4, 5), (20, 10, None), (6, 9, 2)]
    fresh = [(50, 50, None), (45, 30, 6)]  # fresh sizes: threads race to grow the shared table
    expected = {k: (capture_chance(*k),) + expected_losses(*k) for k in keys}
    errors: list = []
    fresh_results: dict = {k: [] for k in fresh}
    rec = threading.Lock()

    def work():
        try:
            for _ in range(30):
                for k in keys:
                    got = (capture_chance(*k),) + expected_losses(*k)
                    if any(abs(x - y) > 1e-12 for x, y in zip(got, expected[k])):
                        errors.append((k, got, expected[k]))
                for k in fresh:
                    got = (capture_chance(*k),) + expected_losses(*k)
                    with rec:
                        fresh_results[k].append(got)
        except Exception as exc:  # noqa: BLE001 - any crash in a thread is a failure
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    for k, results in fresh_results.items():
        assert len(results) == 8 * 30
        assert all(r == results[0] for r in results), f"{k}: threads disagree"


# --- properties ---

@settings(deadline=None)
@given(st.integers(1, 4), st.integers(1, 4))
def test_distribution_shape(na, nd):
    dist = roll_distribution(na, nd)
    k = min(na, nd)
    assert sum(dist.values()) == pytest.approx(1.0, abs=1e-9)
    for (al, dl), p in dist.items():
        assert 0 <= al <= k and 0 <= dl <= k
        assert al + dl == k  # every comparison costs exactly one army
        assert 0.0 < p <= 1.0


@settings(deadline=None)
@given(st.integers(1, 10), st.integers(1, 8), st.integers(1, 8), st.integers(1, 8))
def test_capture_chance_monotone(a, d, b, m):
    lo, hi = sorted((a, b))
    assert capture_chance(lo, d) <= capture_chance(hi, d) + 1e-12
    assert capture_chance(hi, d) <= 1.0
    assert capture_chance(a, d, max_loss=lo) <= capture_chance(a, d, max_loss=hi) + 1e-12
    assert capture_chance(a, d, max_loss=hi) <= capture_chance(a, d) + 1e-12


@settings(deadline=None)
@given(st.integers(1, 8), st.integers(1, 8))
def test_capture_chance_decreases_in_defenders(a, d):
    if d > 1:
        assert capture_chance(a, d) <= capture_chance(a, d - 1) + 1e-12


@settings(deadline=None)
@given(st.integers(1, 12), st.integers(1, 10), st.integers(0, 12))
def test_expected_losses_within_bodies(a, d, m):
    e_att, e_def = expected_losses(a, d, max_loss=m if m > 0 else None)
    assert 0.0 <= e_att <= a
    assert 0.0 <= e_def <= d


def test_more_attackers_never_hurts():
    for d in range(1, 6):
        chances = [capture_chance(a, d) for a in range(1, 9)]
        assert all(x <= y + 1e-12 for x, y in zip(chances, chances[1:]))


def test_shared_table_grows_in_both_directions_without_the_rectangle_around_them():
    from pactbreaker.odds import _battle, _EndlessTable

    table = _EndlessTable(3, 2)
    asked = [(5, 10), (10, 5), (5, 12), (11, 3), (40, 2), (2, 40)]
    for a, d in asked * 3:
        table.ensure(a, d)
        lengths = [len(row) for row in table.cap]
        assert lengths == sorted(lengths, reverse=True) == [len(r) for r in table.eat] == [len(r) for r in table.edf]
    assert sum(lengths) < 300  # the rectangle would have 41 x 41
    for a, d in asked:
        right = _battle(a, d, None, 3, 2)
        assert (table.cap[a][d], table.eat[a][d], table.edf[a][d]) == tuple(t[a][d] for t in right)

