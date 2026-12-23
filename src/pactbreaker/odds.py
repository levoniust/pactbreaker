"""Exact combat odds. Every chance comes from going through every possible dice result.

Combat rule (PLAN.md section 2): both sides sort their dice highest first and the top
min(attack_dice, defend_dice) pairs are compared one by one; the defender wins ties.
Each comparison costs exactly one army, so attacker loss + defender loss is always
min(attack_dice, defend_dice) for a single roll.

Memory and threads: the DP runs over (armies left, defenders) only — armies lost is
start minus left, so a bounded battle just stops at an armies-left threshold. Final
numbers are cached per (a, d, max_loss, dice) in an lru_cache of at most 100,000
entries. Battles fought to the end (max_loss None) share one table per dice setting
that grows when needed, under a lock because games run in threads. Bounded battles
build a temporary table, take their one cell and drop it; no other table is kept.
"""

from __future__ import annotations

import math
import operator
import threading
from functools import lru_cache

# A battle is exact while its state count stays inside this budget; larger battles are
# scaled down proportionally (CONTRACTS.md allows this). 300 v 300 fought to the end
# is 90,000 states, far inside it.
_MAX_STATES = 1_000_000
_NUMBERS_CACHE = 100_000


def _index(value: object, name: str) -> int:
    """int-anything check; raises TypeError with the parameter's name."""
    try:
        return operator.index(value)
    except TypeError:
        raise TypeError(f"{name} must be an int") from None


def _desc_tuples(n: int) -> list[tuple[tuple[int, ...], int]]:
    """Every non-increasing sequence of n dice values 1..6 with how many raw rolls give it."""
    out: list[tuple[tuple[int, ...], int]] = []

    def rec(prefix: tuple[int, ...]) -> None:
        if len(prefix) == n:
            counts: dict[int, int] = {}
            for v in prefix:
                counts[v] = counts.get(v, 0) + 1
            ways = math.factorial(n)
            for c in counts.values():
                ways //= math.factorial(c)
            out.append((prefix, ways))
            return
        last = prefix[-1] if prefix else 6
        for v in range(min(6, last), 0, -1):
            rec(prefix + (v,))

    rec(())
    return out


@lru_cache(maxsize=None)
def _distribution(attack_dice: int, defend_dice: int) -> dict[tuple[int, int], float]:
    """(attacker loss, defender loss) -> chance, from every possible dice result."""
    k = min(attack_dice, defend_dice)
    if math.comb(attack_dice + 5, 5) * math.comb(defend_dice + 5, 5) > 50_000_000:
        raise ValueError(f"too many dice to enumerate: {attack_dice} v {defend_dice}")
    totals = 6 ** (attack_dice + defend_dice)
    acc: dict[tuple[int, int], int] = {}
    for at, amult in _desc_tuples(attack_dice):
        for dt, dmult in _desc_tuples(defend_dice):
            wins = sum(1 for i in range(k) if at[i] > dt[i])
            key = (k - wins, wins)
            acc[key] = acc.get(key, 0) + amult * dmult
    return {key: count / totals for key, count in acc.items()}


def roll_distribution(attack_dice: int, defend_dice: int) -> dict[tuple[int, int], float]:
    """Exact chance of every (attacker loss, defender loss) outcome of one roll."""
    na = _index(attack_dice, "attack_dice")
    nd = _index(defend_dice, "defend_dice")
    if na < 1 or nd < 1:
        raise ValueError("dice counts must be at least 1")
    return dict(_distribution(na, nd))


def _cell(a: int, d: int, dist: dict[tuple[int, int], float], threshold: int | None,
          cap: list[list[float]], eat: list[list[float]],
          edf: list[list[float]]) -> tuple[float, float, float]:
    """One DP cell from the per-roll outcome distribution. `threshold` is the armies-
    left level at which a bounded battle stops (start minus max_loss); None never stops."""
    c = e_a = e_d = 0.0
    for (al, dl), p in dist.items():
        na, nd = a - al, d - dl
        if nd <= 0:  # the target is taken, whatever the cost
            c += p
            e_a += p * al
            e_d += p * dl
        elif (threshold is not None and na <= threshold) or na <= 0:
            e_a += p * al  # stopped by max_loss, or the attacker is spent
            e_d += p * dl
        else:
            c += p * cap[na][nd]
            e_a += p * (al + eat[na][nd])
            e_d += p * (dl + edf[na][nd])
    return c, e_a, e_d


def _dists_for(a_max: int, d_max: int, attack_dice: int, defend_dice: int,
               cache: dict[tuple[int, int], dict[tuple[int, int], float]] | None = None
               ) -> dict[tuple[int, int], dict[tuple[int, int], float]]:
    """Per-roll outcome distributions for every (na, nd) a battle up to a_max v d_max can roll."""
    cache = {} if cache is None else cache
    for na in range(1, min(attack_dice, a_max) + 1):
        for nd in range(1, min(defend_dice, d_max) + 1):
            if (na, nd) not in cache:
                cache[(na, nd)] = _distribution(na, nd)
    return cache


def _battle(a_max: int, d_max: int, threshold: int | None, attack_dice: int, defend_dice: int):
    """Bottom-up DP over (free armies, defenders) for one bounded battle. Returns the
    (capture, e_att, e_def) tables; the caller keeps nothing but the start cell."""
    dists = _dists_for(a_max, d_max, attack_dice, defend_dice)
    cap = [[0.0] * (d_max + 1) for _ in range(a_max + 1)]
    eat = [[0.0] * (d_max + 1) for _ in range(a_max + 1)]
    edf = [[0.0] * (d_max + 1) for _ in range(a_max + 1)]
    for a in range(1, a_max + 1):
        for d in range(1, d_max + 1):
            cap[a][d], eat[a][d], edf[a][d] = _cell(
                a, d, dists[(min(attack_dice, a), min(defend_dice, d))], threshold, cap, eat, edf)
    return cap, eat, edf


class _EndlessTable:
    """DP table for battles fought to the end, one dice setting. Grows when a bigger
    battle is asked for; callers hold the module lock around every use."""

    __slots__ = ("cap", "eat", "edf", "max_a", "max_d", "attack_dice", "defend_dice")

    def __init__(self, attack_dice: int, defend_dice: int) -> None:
        self.attack_dice = attack_dice
        self.defend_dice = defend_dice
        # rows and columns are indexed by army count, with a dummy zero row 0 / column 0
        self.cap: list[list[float]] = [[0.0]]
        self.eat: list[list[float]] = [[0.0]]
        self.edf: list[list[float]] = [[0.0]]
        self.max_a = 0
        self.max_d = 0

    def ensure(self, a_max: int, d_max: int) -> None:
        old_a, old_d = self.max_a, self.max_d
        if a_max <= old_a and d_max <= old_d:
            return
        a_max, d_max = max(a_max, old_a), max(d_max, old_d)  # never shrink: the table stays a full rectangle
        for table in (self.cap, self.eat, self.edf):
            for row in table:
                row.extend([0.0] * (d_max - old_d))
            for _ in range(a_max - old_a):
                table.append([0.0] * (d_max + 1))
        dists = _dists_for(a_max, d_max, self.attack_dice, self.defend_dice)
        for a in range(1, a_max + 1):
            for d in range(1, d_max + 1):
                if a <= old_a and d <= old_d:
                    continue  # already computed; the smaller cells never change
                self.cap[a][d], self.eat[a][d], self.edf[a][d] = _cell(
                    a, d, dists[(min(self.attack_dice, a), min(self.defend_dice, d))],
                    None, self.cap, self.eat, self.edf)
        self.max_a, self.max_d = a_max, d_max


_lock = threading.Lock()
_endless: dict[tuple[int, int], _EndlessTable] = {}


@lru_cache(maxsize=_NUMBERS_CACHE)
def _numbers(a: int, d: int, max_loss: int | None, attack_dice: int, defend_dice: int
             ) -> tuple[float, float, float]:
    """(capture chance, expected attacker losses, expected defender losses) for the exact
    battle (a, d). The only cache of battle results: numbers only, bounded size."""
    if max_loss is None:
        with _lock:
            table = _endless.get((attack_dice, defend_dice))
            if table is None:
                table = _EndlessTable(attack_dice, defend_dice)
                _endless[(attack_dice, defend_dice)] = table
            table.ensure(a, d)
            return table.cap[a][d], table.eat[a][d], table.edf[a][d]
    cap, eat, edf = _battle(a, d, a - max_loss, attack_dice, defend_dice)
    return cap[a][d], eat[a][d], edf[a][d]


def _scaled(a: int, d: int, max_loss: int | None) -> tuple[int, int, int | None]:
    """Proportional scale-down for battles far beyond 300 v 300 (CONTRACTS.md allows it).
    Shrinking every dimension by the square root of the budget ratio keeps the state
    count inside the budget."""
    states = a * d
    if states <= _MAX_STATES:
        return a, d, max_loss
    factor = (_MAX_STATES / states) ** 0.5
    return max(1, int(a * factor)), max(1, int(d * factor)), (
        None if max_loss is None else max(1, int(max_loss * factor))
    )


def _prepare(attackers: int, defenders: int, max_loss: int | None,
             attack_dice: int, defend_dice: int) -> tuple[int, int, int | None, int, int] | None:
    """Validate arguments and pick battle sizes (a2, d2, m2, attack_dice, defend_dice).
    None means the battle cannot happen: nothing is taken and nobody is lost."""
    a = _index(attackers, "attackers")
    d = _index(defenders, "defenders")
    ad = _index(attack_dice, "attack_dice")
    dd = _index(defend_dice, "defend_dice")
    if ad < 1 or dd < 1:
        raise ValueError("dice counts must be at least 1")
    if max_loss is not None:
        max_loss = _index(max_loss, "max_loss")
    if d <= 0:
        return None  # no defenders: taken without a fight
    if a <= 0 or (max_loss is not None and max_loss <= 0):
        return None
    a2, d2, m2 = _scaled(a, d, max_loss)
    return a2, d2, m2, ad, dd


def capture_chance(attackers: int, defenders: int, max_loss: int | None = None,
                   attack_dice: int = 3, defend_dice: int = 2) -> float:
    """Chance the territory is taken. `attackers` are free armies; the one that stays
    behind is not counted. `max_loss`: stop once at least this many were lost
    (None = fight to the end). A roll that takes the territory counts even when it also
    reaches max_loss. defenders <= 0 -> 1.0; attackers <= 0 or max_loss <= 0 with
    defenders -> 0.0."""
    pre = _prepare(attackers, defenders, max_loss, attack_dice, defend_dice)
    if pre is None:
        return 1.0 if _index(defenders, "defenders") <= 0 else 0.0
    a2, d2, m2, ad, dd = pre
    return _numbers(a2, d2, m2, ad, dd)[0]


def expected_losses(attackers: int, defenders: int, max_loss: int | None = None,
                    attack_dice: int = 3, defend_dice: int = 2) -> tuple[float, float]:
    """Expected armies lost by the attacker and by the defender, until the battle ends
    (taken, stopped by max_loss, or the attacker is spent). Same edge rules as
    capture_chance; a battle that cannot happen loses nobody."""
    pre = _prepare(attackers, defenders, max_loss, attack_dice, defend_dice)
    if pre is None:
        return 0.0, 0.0
    a2, d2, m2, ad, dd = pre
    _, e_att, e_def = _numbers(a2, d2, m2, ad, dd)
    return e_att, e_def