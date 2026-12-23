"""Gate A1: wars always end, also wars that are only for show; real dice are fair; the same dice give the same game.

    tests/gate_rules.py [GAMES]     default 1000 games per kind of war (about a minute)
"""
from __future__ import annotations

import collections
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor

from pactbreaker import odds, simulate
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice

WARS = {"nobody attacks": ("pacifist",), "token attacks only": ("faker",), "peace and token attacks": ("pacifist", "faker"),
        "one real attacker": ("greedy", "pacifist", "faker"), "real bots": ("greedy", "opportunist", "defender", "traitor", "random")}
WINS = ("last_standing", "domination", "round_limit")


def game(job):
    war, i = job
    players = 2 + i % 5
    changes = {"win_mode": WINS[i % 3], "final_plague_round": 12}  # settings without any certain end are refused
    if changes["win_mode"] == "round_limit":
        changes.update(round_limit=15, final_plague_round=0)
    try:
        built = simulate._build_game(players, i, i, "mixed", changes)
        names = WARS[war]
        result = simulate.play(built, {s: BOTS[names[(s + i) % len(names)]](seed=i + s) for s in range(players)})
        over = [e for e in built.events if e["type"] == "game_over"]
        return war, built.state.round, over[0]["data"]["reason"] if len(over) == 1 else f"{len(over)} ends", None
    except Exception as exc:
        return war, 0, "", f"{war} {i} {changes}: {exc!r}"[:300]


def rolls(i):
    dice = SecretDice.fresh()
    faces, pairs, fights = collections.Counter(), collections.Counter(), collections.Counter()
    last = None
    for _ in range(60_000):
        values = dice.roll(5)
        for v in values:
            faces[v] += 1
            if last is not None:
                pairs[last, v] += 1
            last = v
        a, d = sorted(values[:3], reverse=True), sorted(values[3:], reverse=True)
        lost = sum(x <= y for x, y in zip(a, d))
        fights[lost, 2 - lost] += 1
    return faces, pairs, fights


def chi2_sigma(seen, expected):
    """How many standard deviations the chi-square sum lies above what is usual (Wilson-Hilferty)."""
    k = len(expected) - 1
    x = sum((seen[key] - n) ** 2 / n for key, n in expected.items())
    return ((x / k) ** (1 / 3) - (1 - 2 / (9 * k))) / math.sqrt(2 / (9 * k))


def main(games: int) -> bool:
    begun, good = time.time(), True
    with ProcessPoolExecutor(6) as pool:
        done = collections.defaultdict(list)
        for war, rounds, reason, error in pool.map(game, [(w, i) for w in WARS for i in range(games)], chunksize=20):
            done[war].append((rounds, reason, error))
        parts = list(pool.map(rolls, range(12)))
    for war, rows in done.items():
        errors = [e for *_, e in rows if e]
        rounds = sorted(r for r, _, e in rows if not e)
        ends = collections.Counter(reason for _, reason, e in rows if not e)
        good &= not errors and not any("ends" in r for r in ends)
        print(f"{war}: {len(rounds)} of {len(rows)} ended, rounds median {rounds[len(rounds) // 2]}, longest {rounds[-1]}, {dict(ends)}", errors[:2])
    faces, pairs, fights = (sum((p[k] for p in parts), collections.Counter()) for k in range(3))
    n = sum(faces.values())
    table = odds.roll_distribution(3, 2)
    fight_n = sum(fights.values())
    for name, seen, expected in (("faces", faces, {f: n / 6 for f in range(1, 7)}),
                                 ("two rolls in a row", pairs, {(a, b): sum(pairs.values()) / 36 for a in range(1, 7) for b in range(1, 7)}),
                                 ("3 dice against 2", fights, {k: p * fight_n for k, p in table.items()})):
        sigma = chi2_sigma(seen, expected)
        good &= sigma < 4
        print(f"dice, {name}: {sum(seen.values()):,} counted, {sigma:+.2f} sigma")
    print("3 against 2, seen:", {k: f"{100 * v / fight_n:.2f} %" for k, v in sorted(fights.items())}, "exact:", {k: f"{100 * p:.2f} %" for k, p in sorted(table.items())})

    def replay():
        built = simulate._build_game(4, 7, 7, "mixed", {})
        simulate.play(built, {s: BOTS["greedy"](seed=s) for s in range(4)})
        return built.events

    same = replay() == replay()
    print("same seed, same game:", same, "| PASSED" if good and same else "| FAILED", f"| {time.time() - begun:.0f} s")
    return good and same


if __name__ == "__main__":
    sys.exit(0 if main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000) else 1)
