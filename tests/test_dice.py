"""Dice tests: exactly uniform, repeatable from key and position, no link between rolls.

The chi-square tests use fixed keys, so they are deterministic and can be re-run.
"""

import hashlib
import itertools
import math

import pytest
from hypothesis import given, settings, strategies as st

from pactbreaker.dice import ScriptedDice, SecretDice

KEY = bytes(range(32))
KEY2 = bytes(range(32, 64))


# --- chi-square p-value, standard library only (regularised upper incomplete gamma) ---

def _gser(a: float, x: float) -> float:
    """Series for P(a, x), the regularised lower incomplete gamma."""
    ap = a
    s = 1.0 / a
    d = s
    for _ in range(3000):
        ap += 1
        d *= x / ap
        s += d
        if abs(d) < abs(s) * 1e-14:
            break
    return s * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gcf(a: float, x: float) -> float:
    """Continued fraction for Q(a, x), the regularised upper incomplete gamma."""
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 3000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf(x: float, df: int) -> float:
    """P(chi-square with df degrees of freedom >= x)."""
    if x <= 0:
        return 1.0
    a = df / 2.0
    xx = x / 2.0
    return 1.0 - _gser(a, xx) if xx < a + 1.0 else _gcf(a, xx)


def chi2_stat(samples, k: int) -> float:
    """Chi-square statistic of `samples` over k equally likely categories."""
    counts = [0] * k
    for s in samples:
        counts[s] += 1
    e = len(samples) / k
    return sum((c - e) ** 2 / e for c in counts)


def test_chi2_helper_matches_known_quantiles():
    # df=5: 95th percentile 11.07, 99.9th 20.52; df=35: 95th percentile 49.8
    assert chi2_sf(11.07, 5) == pytest.approx(0.05, abs=0.002)
    assert chi2_sf(20.52, 5) == pytest.approx(0.001, abs=0.0005)
    assert chi2_sf(49.8, 35) == pytest.approx(0.05, abs=0.005)
    assert chi2_sf(0, 5) == 1.0


# --- construction and keys ---

def test_fresh_gives_32_random_bytes():
    a, b = SecretDice.fresh(), SecretDice.fresh()
    assert len(a.key) == 32 and len(b.key) == 32
    assert a.key != b.key
    assert a.position == 0


def test_key_must_be_exactly_32_bytes():
    for bad in (b"", b"x" * 31, b"x" * 33, b"x" * 64):
        with pytest.raises(ValueError):
            SecretDice(bad)
    with pytest.raises(TypeError):
        SecretDice("not bytes")  # type: ignore[arg-type]


def test_bytearray_key_is_accepted_and_gives_the_same_stream():
    d1 = SecretDice(KEY)
    d2 = SecretDice(bytearray(KEY))
    assert d1.roll(5) == d2.roll(5)


def test_position_must_not_be_negative():
    with pytest.raises(ValueError):
        SecretDice(KEY, -1)


def test_fingerprint_is_sha256_hex_of_the_key():
    d = SecretDice(KEY)
    assert d.fingerprint() == hashlib.sha256(KEY).hexdigest()
    assert len(d.fingerprint()) == 64
    assert d.fingerprint() == SecretDice(KEY, 99).fingerprint()  # position does not matter
    assert d.fingerprint() != SecretDice(KEY2).fingerprint()
    assert KEY.hex() not in d.fingerprint()


# --- repeatability from key and position ---

def test_same_key_and_position_give_the_same_results():
    d1, d2 = SecretDice(KEY, 3), SecretDice(KEY, 3)
    seq1 = [d1.below(6) for _ in range(50)] + d1.roll(4) + [d1.below(100) for _ in range(20)]
    seq2 = [d2.below(6) for _ in range(50)] + d2.roll(4) + [d2.below(100) for _ in range(20)]
    assert seq1 == seq2
    assert d1.position == d2.position


def test_calls_advance_the_position():
    d = SecretDice(KEY)
    assert d.position == 0
    d.below(6)
    assert d.position >= 1
    d.roll(3)
    assert d.position >= 4


def test_position_alone_replays_the_stream_clean():
    d = SecretDice(KEY, 0)
    _ = [d.below(7) for _ in range(30)] + d.roll(5)
    pos = d.position
    cont1 = [d.below(3) for _ in range(25)]
    d2 = SecretDice(KEY, pos)
    assert [d2.below(3) for _ in range(25)] == cont1


def test_different_positions_give_different_streams():
    d1, d2 = SecretDice(KEY, 0), SecretDice(KEY, 1000)
    s1 = [d1.below(6) for _ in range(20)]
    s2 = [d2.below(6) for _ in range(20)]
    assert s1 != s2


def test_different_keys_give_different_streams():
    s1 = [SecretDice(KEY).below(6) for _ in range(10)]
    s2 = [SecretDice(KEY2).below(6) for _ in range(10)]
    assert s1 != s2


def test_huge_n_consumes_many_bytes_and_replays():
    d = SecretDice(KEY, 0)
    v = d.below(2 ** 200 + 5)  # 201-bit draws: more than one attempt is common
    assert 0 <= v < 2 ** 200 + 5
    assert d.position >= 26  # at least one 26-byte attempt
    d2 = SecretDice(KEY, 0)
    assert d2.below(2 ** 200 + 5) == v
    assert d2.position == d.position


# --- exactly uniform, chi-square with a fixed key ---

@pytest.mark.parametrize("n", [2, 3, 6, 7, 10, 37, 100])
def test_below_is_uniform(n: int):
    d = SecretDice(KEY)
    samples = max(6000, 60 * n)
    got = [d.below(n) for _ in range(samples)]
    assert all(0 <= v < n for v in got)
    stat = chi2_stat(got, n)
    assert chi2_sf(stat, n - 1) > 1e-6, f"n={n}: not uniform (stat={stat})"


def test_roll_is_uniform():
    d = SecretDice(KEY)
    got = [d.roll(1)[0] for _ in range(60_000)]
    assert all(1 <= v <= 6 for v in got)
    stat = chi2_stat([v - 1 for v in got], 6)
    assert chi2_sf(stat, 5) > 1e-6, f"roll faces not uniform (stat={stat})"


def test_neighbouring_rolls_are_unlinked():
    """Consecutive pairs must look like independent uniform pairs: no streaks, no patterns."""
    d = SecretDice(KEY)
    seq = [d.below(6) for _ in range(120_000)]
    pairs = [x * 6 + y for x, y in zip(seq, seq[1:])]
    stat = chi2_stat(pairs, 36)
    assert chi2_sf(stat, 35) > 1e-6, f"neighbouring rolls linked (stat={stat})"
    # the same over rolls() and over two different n values, plus a long streak check
    d2 = SecretDice(KEY2)
    rolls = [d2.roll(1)[0] for _ in range(60_000)]
    stat = chi2_stat([(x - 1) * 6 + (y - 1) for x, y in zip(rolls, rolls[1:])], 36)
    assert chi2_sf(stat, 35) > 1e-6
    longest = max(len(list(g)) for _, g in itertools.groupby(seq))
    assert longest < 30  # sixes do not run long: independent draws end runs fast


def test_below_with_rejection_stays_uniform_for_biases_prone_n():
    """n=7 needs a 3-bit mask over 8 values: the rejected value must not leak in."""
    d = SecretDice(KEY)
    samples = [d.below(7) for _ in range(60_000)]
    stat = chi2_stat(samples, 7)
    assert chi2_sf(stat, 6) > 1e-6


# --- hypothesis: shape of the interface ---

@settings(deadline=None, max_examples=60)
@given(st.integers(min_value=1, max_value=500), st.integers(min_value=0, max_value=30))
def test_below_stays_in_range(n, extra):
    d = SecretDice(KEY)
    for _ in range(extra):
        d.below(n)
    assert 0 <= d.below(n) < n


@settings(deadline=None, max_examples=40)
@given(st.integers(min_value=0, max_value=12))
def test_roll_shape(count):
    rolls = SecretDice.fresh().roll(count)
    assert len(rolls) == count
    assert all(1 <= v <= 6 for v in rolls)


@settings(deadline=None, max_examples=30)
@given(st.binary(min_size=32, max_size=32), st.integers(min_value=0, max_value=50))
def test_repeatable_from_key_and_position(key, position):
    a, b = SecretDice(key, position), SecretDice(key, position)
    assert [a.below(6) for _ in range(10)] == [b.below(6) for _ in range(10)]
    assert a.position == b.position


def test_below_one_is_always_zero():
    d = SecretDice(KEY)
    assert [d.below(1) for _ in range(10)] == [0] * 10
    assert d.position == 0  # no randomness needed, nothing consumed


# --- odd inputs ---

def test_bad_n_and_count():
    d = SecretDice(KEY)
    for bad in (0, -1, -100):
        with pytest.raises(ValueError):
            d.below(bad)
    with pytest.raises(ValueError):
        d.roll(-1)
    assert d.roll(0) == []


def test_non_int_arguments():
    d = SecretDice(KEY)
    with pytest.raises(TypeError):
        d.below(2.5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        d.roll("3")  # type: ignore[arg-type]


# --- ScriptedDice ---

def test_scripted_dice_scripts_in_order():
    d = ScriptedDice(rolls=[3, 1, 4, 1, 5], picks=[0, 5, 1])
    assert d.roll(3) == [3, 1, 4]
    assert d.roll(2) == [1, 5]
    assert d.below(6) == 0
    assert d.below(6) == 5
    assert d.below(2) == 1


def test_scripted_dice_errors_when_used_up():
    d = ScriptedDice(rolls=[3], picks=[0])
    assert d.roll(1) == [3]
    with pytest.raises(ValueError):
        d.roll(1)
    assert d.below(6) == 0
    with pytest.raises(ValueError):
        d.below(6)


def test_scripted_dice_validates_scripts():
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[0])
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[7])
    with pytest.raises(ValueError):
        ScriptedDice(picks=[-1])
    d = ScriptedDice(picks=[5])
    with pytest.raises(ValueError):
        d.below(3)  # pick 5 is not below 3


def test_scripted_dice_odd_counts():
    d = ScriptedDice()
    assert d.roll(0) == []
    with pytest.raises(ValueError):
        d.roll(-1)
    with pytest.raises(ValueError):
        d.below(0)