"""Measure whether the rules are fair and how long games last, with bots (CONTRACTS.md, tune.py).

`measure` plays `games` games starting at `first_seed`, rotating the bot names through the seats so a
strong bot does not look like a strong seat. One failing game is recorded in ``failed`` (with its seed)
and does not stop the rest. At most half the cores, and at most 6 processes, are used, and the seeds
give the same result with any number of processes.

The real game goes through `play_game`, which lazily imports engine/worldgen/simulate/bots (written at the
same time, so they may not exist yet). A caller may instead pass a `play` callable, or patch the
module-level `play_game`: either takes ``(settings, bot_names, seed)`` -- ``bot_names`` already rotated
for that game -- and returns a summary dict with ``winner`` (a seat) and ``rounds`` (an int), plus any of
``turn_position``, ``start_area``, ``plague_ended`` and ``first_elimination_round``. Missing optional
fields are derived from ``order`` / ``start_areas`` when present, and otherwise fall back as documented
in `_normalize_result`. An injected `play` always runs in this process, in seed order: arbitrary
callables are not picklable for a process pool.

`win_by_*` values are plain shares, exactly as the contract writes them; the 95 % Wilson interval for
each share is in the sibling ``*_ci95`` key. `plague_ended` is a plain share, with its interval in
``plague_ended_ci95``. ``games`` counts successful games (the denominator of every share);
``attempted`` is the requested number; a `play` result may give any int/str `start_area` label.

`final_plague_table` returns ``{"<players>:<territories>": round}`` where ``round`` is one more than
the 90th percentile of game lengths measured without a Final Plague, so the plague decides at most
about 10 % of games (pass `percentile=75` for the PLAN.md / CONTRACTS.md rule of later than three
quarters of games; the engine checks the end of a round before the plague).

A shape of ``"mixed"`` in `play_game` cycles through the real shapes (continent, islands, ring,
two_fronts) by seed, like `simulate --shape mixed`, so measurements are on random maps of every
kind, not only the starter map. `start_area` in the real adapter is the winner's initial territory
count, so on evenly dealt maps it has one category and says nothing; use an injected `play` that
reports a real starting-area label to measure that.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import multiprocessing
import os
import sys
from pathlib import Path
from typing import Any, Callable

from .model import Settings

__all__ = ["measure", "fair", "final_plague_table", "play_game", "main"]

Z95 = 1.959963984540054  # standard normal quantile for a two-sided 95 % interval

PlayFn = Callable[[Settings, list[str], int], dict[str, Any]]


def _require_int(value: Any, name: str) -> int:
    """An int, and nothing else: bools, floats and strings are rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, got {value!r}")
    return value


def _as_int(value: Any, name: str) -> int:
    """An int from a play result: integral floats are accepted, anything else is not."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an int, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    raise ValueError(f"{name} must be an int, got {value!r}")


MAX_PROCESSES = 6  # never more than this, whatever the machine has


def _core_cap() -> int:
    """Half the cores, at most MAX_PROCESSES, at least one."""
    cores = os.cpu_count()
    if not cores or cores < 1:
        return 1
    return max(1, min(MAX_PROCESSES, cores // 2))


def _effective_processes(requested: int | None) -> int:
    """The requested process count, clamped to half the cores; None means half the cores."""
    cap = _core_cap()
    if requested is None:
        return cap
    requested = _require_int(requested, "processes")
    if requested < 1:
        raise ValueError(f"processes must be at least 1, got {requested}")
    return min(requested, cap)


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Linear interpolation between the closest ranks (the usual type-7 definition)."""
    if not sorted_values:
        raise ValueError("percentile of an empty list")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(sorted_values[low])
    return float(sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (rank - low))


def _wilson(wins: int, n: int) -> tuple[float, list[float]]:
    """Share and its 95 % Wilson score interval, clamped to [0, 1]."""
    if n <= 0:
        return 0.0, [0.0, 1.0]
    p = wins / n
    denom = 1.0 + Z95 * Z95 / n
    centre = (p + Z95 * Z95 / (2.0 * n)) / denom
    half = Z95 * math.sqrt(p * (1.0 - p) / n + Z95 * Z95 / (4.0 * n * n)) / denom
    lo = min(p, max(0.0, centre - half))  # never exclude the observed share itself
    hi = max(p, min(1.0, centre + half))
    return p, [lo, hi]


def _start_area_value(value: Any, name: str = "start_area") -> int | str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{name} must be an int or a str, got {value!r}")
    if isinstance(value, str) and not value:
        raise ValueError(f"{name} must not be empty")
    return value


def _lookup_by_seat(container: Any, seat: int, name: str) -> int | str | None:
    """`container` keyed by seat: a dict (int or str keys) or a list indexed by seat."""
    if isinstance(container, dict):
        for key in (seat, str(seat)):
            if key in container:
                return _start_area_value(container[key], name)
        return None
    if isinstance(container, (list, tuple)) and 0 <= seat < len(container):
        if container[seat] is not None:
            return _start_area_value(container[seat], name)
    return None


def _normalize_result(raw: Any, players: int, bot_names: list[str]) -> dict[str, Any]:
    """Validate one play result and fill in the optional fields.

    `turn_position` comes from `order` if given, else from the result's own `turn_position`, else from
    the winner's seat. `start_area` comes from the result's `start_area`, else from `start_areas` /
    `initial_counts` / `initial_territory_counts` looked up by the winner, else from the winner's seat
    (a last resort: real areas must be supplied by `play` to be measured). `plague_ended` defaults to
    False and `first_elimination_round` to None.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"play returned {type(raw).__name__}, not a dict")
    if "winner" not in raw:
        raise ValueError("play result has no 'winner'")
    winner = _as_int(raw["winner"], "winner")
    if not 0 <= winner < players:
        raise ValueError(f"winner {winner} is not a seat in 0..{players - 1}")

    rounds: Any = None
    for key in ("rounds", "round", "final_round"):
        if key in raw and raw[key] is not None:
            rounds = raw[key]
            break
    if rounds is None:
        raise ValueError("play result has no 'rounds'")
    rounds = _as_int(rounds, "rounds")
    if rounds < 1:
        raise ValueError(f"rounds must be at least 1, got {rounds}")

    if raw.get("order") is not None:
        order = raw["order"]
        if (not isinstance(order, (list, tuple)) or len(order) != players
                or any(isinstance(o, bool) or not isinstance(o, int) for o in order)
                or set(order) != set(range(players))):
            raise ValueError(f"'order' must be a permutation of the seats, got {order!r}")
        turn_position = list(order).index(winner)
    elif raw.get("turn_position") is not None:
        turn_position = _as_int(raw["turn_position"], "turn_position")
        if not 0 <= turn_position < players:
            raise ValueError(f"turn_position {turn_position} is not in 0..{players - 1}")
    else:
        turn_position = winner

    start_area: int | str | None = None
    if raw.get("start_area") is not None:
        start_area = _start_area_value(raw["start_area"])
    if start_area is None:
        for key in ("start_areas", "initial_counts", "initial_territory_counts"):
            if raw.get(key) is not None:
                start_area = _lookup_by_seat(raw[key], winner, key)
                if start_area is not None:
                    break
    if start_area is None:
        start_area = winner

    plague_ended = False
    for key in ("plague_ended", "ended_by_plague", "final_plague_ended", "final_plague"):
        if key in raw and raw[key] is not None:
            if not isinstance(raw[key], bool):
                raise ValueError(f"{key} must be a bool, got {raw[key]!r}")
            plague_ended = raw[key]
            break

    first_elimination: int | None = None
    for key in ("first_elimination_round", "first_elimination", "first_eliminated_round"):
        if key in raw and raw[key] is not None:
            first_elimination = _as_int(raw[key], key)
            if first_elimination < 1:
                raise ValueError(f"{key} must be at least 1, got {first_elimination}")
            break

    return {
        "winner": winner,
        "turn_position": turn_position,
        "start_area": start_area,
        "rounds": rounds,
        "plague_ended": plague_ended,
        "first_elimination_round": first_elimination,
    }


def play_game(settings: Settings, bot_names: list[str], seed: int) -> dict[str, Any]:
    """Play one real game for `seed` with the given seat bots and summarise it for `measure`.

    The dice key, the bot seeds and the world code are all derived from `seed`, so the same seed
    always gives the same game. A shape of ``"mixed"`` cycles through the real shapes by seed, like
    `simulate --shape mixed`. `start_area` is the winner's initial territory count (see the module
    docstring).
    """
    if not bot_names or len(bot_names) != settings.players:
        raise ValueError(f"bot_names must have one entry per player ({settings.players}), got {len(bot_names)}")
    from .bots import BOTS
    from .dice import SecretDice
    from .engine import Game
    from .settings import SHAPE_CHOICES
    from .simulate import play
    from .worldgen import encode, generate

    unknown = [name for name in bot_names if name not in BOTS]
    if unknown:
        raise ValueError(f"unknown bot(s): {', '.join(unknown)}")
    if settings.shape == "mixed":
        settings = dataclasses.replace(settings, shape=SHAPE_CHOICES[seed % len(SHAPE_CHOICES)])
    world = generate(settings, encode(settings, seed))
    dice = SecretDice(hashlib.sha256(f"pactbreaker-tune:{seed}".encode()).digest())
    game = Game.new(settings, world, dice, names=list(bot_names))
    initial_counts = [sum(1 for owner in game.state.owner if owner == seat) for seat in range(len(bot_names))]
    bots = {seat: BOTS[name](seed=seed * 1000 + seat * 17) for seat, name in enumerate(bot_names)}
    result = play(game, bots, 200_000)

    state = game.state
    if isinstance(result, dict):
        winner = result.get("winner", state.winner)
        rounds = result.get("rounds", result.get("round", state.round))
        order = result.get("order", state.order)
        plague_ended = result.get("plague_ended")
        if plague_ended is None:
            plague_ended = any(event.get("type") == "final_plague" for event in game.events)
        first_elimination = result.get("first_elimination_round")
        if first_elimination is None:
            for event in game.events:
                if event.get("type") == "eliminated":
                    first_elimination = event.get("round")
                    break
        start_area = result.get("start_area")
    else:
        winner, rounds, order = state.winner, state.round, state.order
        plague_ended = any(event.get("type") == "final_plague" for event in game.events)
        first_elimination = next((event.get("round") for event in game.events
                                  if event.get("type") == "eliminated"), None)
        start_area = None
    if winner is None or rounds is None:
        raise ValueError("play finished without a winner or a round count")
    if start_area is None:
        winner_seat = _as_int(winner, "winner")
        start_area = initial_counts[winner_seat]
    return {
        "winner": winner,
        "turn_position": (list(order).index(_as_int(winner, "winner")) if order is not None else winner),
        "start_area": start_area,
        "rounds": rounds,
        "plague_ended": bool(plague_ended),
        "first_elimination_round": first_elimination,
        "order": list(order) if order is not None else None,
    }


def _run_one(task: tuple[int, Settings, list[str]]) -> tuple[int, dict[str, Any] | None, str | None]:
    """One game for a worker process; a failure becomes (seed, None, why), never an exception."""
    seed, settings, bot_names = task
    try:
        return seed, _normalize_result(play_game(settings, bot_names, seed), len(bot_names), bot_names), None
    except Exception as exc:  # one failing game must not stop the rest
        return seed, None, f"{type(exc).__name__}: {exc}"


def measure(settings: Settings, bots: list[str], games: int, first_seed: int = 1,
            processes: int | None = None, play: PlayFn | None = None) -> dict[str, Any]:
    """Play `games` games (seeds `first_seed`, `first_seed + 1`, ...) and summarise fairness and length.

    Game `i` (0-based) uses the bot list rotated by `i`, so each bot occupies each seat equally often.
    `play`, when given, is called as ``play(settings, rotated_bots, seed)`` in this process and in
    seed order; when it is None the module-level `play_game` is used, in a pool of at most half the
    cores (one process, or this one, when that is all there is). The returned ``failed`` list holds
    ``{"seed", "why"}`` for every game that raised or gave an unusable result.
    """
    players = _require_int(getattr(settings, "players", None), "settings.players")
    if players < 2:
        raise ValueError(f"settings.players must be at least 2, got {players}")
    if isinstance(bots, (str, bytes)) or not isinstance(bots, (list, tuple)):
        raise ValueError(f"bots must be a list of bot names, got {bots!r}")
    bot_list = list(bots)
    if not bot_list or any(not isinstance(name, str) or not name for name in bot_list):
        raise ValueError("bots must be a non-empty list of non-empty bot name strings")
    if len(bot_list) != players:
        raise ValueError(f"expected {players} bot names (one per player), got {len(bot_list)}")
    games = _require_int(games, "games")
    if games < 1:
        raise ValueError(f"games must be at least 1, got {games}")
    first_seed = _require_int(first_seed, "first_seed")
    effective = _effective_processes(processes)
    if play is not None and not callable(play):
        raise ValueError(f"play must be callable, got {play!r}")

    tasks: list[tuple[int, Settings, list[str]]] = []
    for i in range(games):
        shift = i % players
        tasks.append((first_seed + i, settings, bot_list[shift:] + bot_list[:shift]))

    outcomes: list[tuple[int, dict[str, Any] | None, str | None]] = []
    if play is not None:
        for seed, setting, rotated in tasks:
            try:
                outcomes.append((seed, _normalize_result(play(setting, rotated, seed), players, rotated), None))
            except Exception as exc:  # one failing game must not stop the rest
                outcomes.append((seed, None, f"{type(exc).__name__}: {exc}"))
    elif effective <= 1 or games == 1:
        outcomes = [_run_one(task) for task in tasks]
    else:
        try:
            context = multiprocessing.get_context("fork")  # patched globals reach the workers
        except ValueError:  # no fork start method on this platform
            context = multiprocessing.get_context()
        with context.Pool(processes=effective) as pool:
            outcomes = pool.map(_run_one, tasks)

    failed = [{"seed": seed, "why": why or "unknown error"} for seed, result, why in outcomes if result is None]
    successes = [(task, result) for task, (seed, result, why) in zip(tasks, outcomes) if result is not None]
    n_ok = len(successes)

    turn_wins = [0] * players
    bot_wins: dict[str, int] = {}
    for name in bot_list:
        bot_wins.setdefault(name, 0)
    start_wins: dict[int | str, int] = {}
    round_values: list[int] = []
    plague_wins = 0
    first_eliminations: list[int] = []
    for (_, _, rotated), result in successes:
        turn_wins[result["turn_position"]] += 1
        bot_wins[rotated[result["winner"]]] += 1
        start_wins[result["start_area"]] = start_wins.get(result["start_area"], 0) + 1
        round_values.append(result["rounds"])
        plague_wins += 1 if result["plague_ended"] else 0
        if result["first_elimination_round"] is not None:
            first_eliminations.append(result["first_elimination_round"])

    try:
        start_labels: list[int | str] = sorted(start_wins)
    except TypeError:  # mixed int and str labels: keep first-seen order
        start_labels = list(start_wins)

    if round_values:
        ordered = sorted(round_values)
        rounds_out: dict[str, Any] = {
            "p25": _percentile(ordered, 25), "p50": _percentile(ordered, 50),
            "p75": _percentile(ordered, 75), "p90": _percentile(ordered, 90),
            "max": max(round_values),
        }
    else:
        rounds_out = {"p25": None, "p50": None, "p75": None, "p90": None, "max": None}

    turn_shares, turn_ci = [], []
    for wins in turn_wins:
        share, ci = _wilson(wins, n_ok)
        turn_shares.append(share)
        turn_ci.append(ci)
    start_shares, start_ci = [], []
    for label in start_labels:
        share, ci = _wilson(start_wins[label], n_ok)
        start_shares.append(share)
        start_ci.append(ci)
    bot_shares: dict[str, float] = {}
    bot_ci: dict[str, list[float]] = {}
    for name, wins in bot_wins.items():
        share, ci = _wilson(wins, n_ok)
        bot_shares[name] = share
        bot_ci[name] = ci
    plague_share, plague_ci = _wilson(plague_wins, n_ok)

    return {
        "games": n_ok,
        "attempted": games,
        "players": players,
        "bots": bot_list,
        "first_seed": first_seed,
        "processes": effective,
        "win_by_turn_position": turn_shares,
        "win_by_turn_position_ci95": turn_ci,
        "win_by_turn_position_wins": turn_wins,
        "start_areas": start_labels,
        "win_by_start_area": start_shares,
        "win_by_start_area_ci95": start_ci,
        "win_by_start_area_wins": [start_wins[label] for label in start_labels],
        "win_by_bot": bot_shares,
        "win_by_bot_ci95": bot_ci,
        "win_by_bot_wins": dict(bot_wins),
        "rounds": rounds_out,
        "plague_ended": plague_share,
        "plague_ended_ci95": plague_ci,
        "first_elimination_round": _percentile(sorted(first_eliminations), 50) if first_eliminations else None,
        "failed": failed,
    }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _share_of(entry: Any) -> float | None:
    if _is_number(entry):
        return float(entry)
    if isinstance(entry, dict):
        for key in ("share", "value", "proportion", "p"):
            if key in entry and _is_number(entry[key]):
                return float(entry[key])
    return None


def _validate_ci(ci: Any) -> tuple[list[float] | None, bool]:
    """(interval, present) for a raw interval value; present but malformed gives (None, True)."""
    if (isinstance(ci, (list, tuple)) and len(ci) == 2 and all(_is_number(v) for v in ci)
            and 0.0 <= ci[0] <= ci[1] <= 1.0):
        return [float(ci[0]), float(ci[1])], True
    return None, True


def _ci_of(entry: Any, result: dict, key: str, index: Any) -> tuple[list[float] | None, bool]:
    """(interval, present): from a dict entry's own `ci95`, else from the sibling `<key>_ci95`."""
    if isinstance(entry, dict):
        for name in ("ci95", "interval", "ci"):
            if name in entry:
                return _validate_ci(entry[name])
    sibling = result.get(f"{key}_ci95")
    if isinstance(sibling, dict) and index in sibling:
        return _validate_ci(sibling[index])
    if isinstance(sibling, (list, tuple)) and isinstance(index, int) and 0 <= index < len(sibling):
        return _validate_ci(sibling[index])
    return None, False


def fair(result: dict, tolerance: float = 0.02) -> tuple[bool, str]:
    """True when every win share is within its expected share ± `tolerance`, with enough games to tell.

    The expected share is `1 / players` for turn positions; for bots it is the share of seats that
    bot occupies (a name in two seats expects twice as much); for start areas it is uniform over
    the categories that occur. "Enough games" means the sample size gives a 95 % interval no wider
    than ±`tolerance` around `1 / players` (normal approximation). When an entry carries a `ci95`
    interval, the whole interval must also lie inside the band; a point estimate inside it is not
    enough evidence.
    Odd inputs give ``(False, reason)``, never an exception. `result` may be a `measure` result or a
    hand-built dict with plain float shares or ``{"share": ..., "ci95": [...]}`` entries.
    """
    if not _is_number(tolerance) or tolerance <= 0:
        return False, f"tolerance must be a positive number, got {tolerance!r}"
    if not isinstance(result, dict):
        return False, f"result must be a dict, got {type(result).__name__}"
    players = result.get("players")
    if not _is_number(players) or int(players) != players or int(players) < 2:
        positions = result.get("win_by_turn_position")
        players = len(positions) if isinstance(positions, list) and len(positions) >= 2 else None
    if players is None:
        return False, "result does not say how many players there were"
    expected = 1.0 / players
    games = result.get("games")
    if not isinstance(games, int) or isinstance(games, bool) or games < 0:
        return False, "result does not say how many games succeeded"
    required = math.ceil(Z95 * Z95 * expected * (1.0 - expected) / (tolerance * tolerance))
    if games < required:
        return False, (f"only {games} games: need at least {required} to tell shares within "
                       f"±{tolerance} of {expected:.4f} (95%)")

    bots_list = result.get("bots")
    bots_list = (bots_list if isinstance(bots_list, list) and len(bots_list) == players
                 and all(isinstance(name, str) for name in bots_list) else None)
    for key in ("win_by_turn_position", "win_by_start_area", "win_by_bot"):
        value = result.get(key)
        if isinstance(value, dict):
            items = list(value.items())
        elif isinstance(value, list):
            items = list(enumerate(value))
        else:
            return False, f"result is missing {key!r}"
        if not items:
            return False, f"result has no entries in {key!r}"
        if key == "win_by_turn_position":
            if len(items) != players:
                return False, f"{key} has {len(items)} entries for {players} players"
            expecteds = [expected] * len(items)
        elif key == "win_by_bot" and bots_list is not None:
            # one name in two seats is expected to win twice as often as a name in one
            expecteds = [bots_list.count(name) / players for name, _entry in items]
        else:
            # start areas: uniform over the categories that occur
            expecteds = [1.0 / len(items)] * len(items)
        for (index, entry), expected in zip(items, expecteds):
            share = _share_of(entry)
            if share is None or not 0.0 <= share <= 1.0:
                return False, f"{key}[{index}] has no valid share, got {entry!r}"
            if abs(share - expected) > tolerance + 1e-12:
                return False, (f"{key}[{index}] share {share:.4f} is outside "
                               f"{expected:.4f} ± {tolerance}")
            ci, present = _ci_of(entry, result, key, index)
            if present and ci is None:
                return False, f"{key}[{index}] has a malformed 95% interval, got {entry!r}"
            if ci is not None and (ci[0] < expected - tolerance - 1e-12
                                   or ci[1] > expected + tolerance + 1e-12):
                return False, (f"{key}[{index}] 95% interval [{ci[0]:.4f}, {ci[1]:.4f}] crosses "
                               f"{expected:.4f} ± {tolerance}: not enough evidence")
    return True, f"all win shares within 1/players ± {tolerance} over {games} games"


def _count_list(value: Any, name: str) -> list[int]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a list of ints, got {value!r}")
    out = []
    for item in value:
        item = _require_int(item, name)
        if item < 1:
            raise ValueError(f"{name} entries must be at least 1, got {item}")
        out.append(item)
    return out


def final_plague_table(player_counts, territory_counts, games, play: PlayFn | None = None,
                       processes: int | None = None, percentile: float = 90.0) -> dict[str, int]:
    """Dynamic Final Plague default round per ``"<players>:<territories>"``.

    Each combination is measured with the Final Plague off (``final_plague_round=0``, greedy bots),
    and the round is one more than the given percentile of game lengths. The default is the 90th
    percentile, so the plague decides at most about 10 % of games; `percentile=75` gives the
    PLAN.md / CONTRACTS.md rule of later than three quarters of games. Only 25, 50, 75 and 90 are
    measured. `play` is passed through to `measure` (and runs sequentially when given); without it
    `processes` applies as in `measure`.
    """
    if percentile not in (25.0, 50.0, 75.0, 90.0):
        raise ValueError(f"percentile must be one of 25, 50, 75, 90, got {percentile!r}")
    players_list = _count_list(player_counts, "player_counts")
    territories_list = _count_list(territory_counts, "territory_counts")
    for players in players_list:
        if players < 2:
            raise ValueError(f"player_counts entries must be at least 2, got {players}")
    games = _require_int(games, "games")
    if games < 1:
        raise ValueError(f"games must be at least 1, got {games}")
    table: dict[str, int] = {}
    for players in dict.fromkeys(players_list):
        for territories in dict.fromkeys(territories_list):
            settings = dataclasses.replace(
                Settings(), players=players, territories=territories, final_plague_round=0)
            result = measure(settings, ["greedy"] * players, games,
                             processes=1 if play is not None else processes, play=play)
            if result["games"] == 0:
                raise RuntimeError(f"no successful games for {players} players, "
                                   f"{territories} territories: {result['failed'][:1]}")
            pct = result["rounds"][f"p{int(percentile)}"]
            if pct is None:
                raise RuntimeError(f"no rounds measured for {players} players, {territories} territories")
            table[f"{players}:{territories}"] = int(math.floor(pct)) + 1
    return table


def main(argv: list[str] | None = None) -> int:
    """Command line: `python -m pactbreaker.tune --players 4 --territories 42 --bots ... --games 20000 [--json out]`."""
    parser = argparse.ArgumentParser(prog="python -m pactbreaker.tune",
                                     description="Measure fairness and game length with bots.")
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--territories", type=int, default=24)
    parser.add_argument("--shape", default="mixed",
                        help="map shape, or 'mixed' to cycle through all shapes by seed (the default)")
    parser.add_argument("--bots", default="greedy,greedy,greedy,greedy",
                        help="comma-separated bot per seat, e.g. greedy,greedy,opportunist,defender")
    parser.add_argument("--games", type=int, default=1000)
    parser.add_argument("--first-seed", type=int, default=1)
    parser.add_argument("--processes", type=int, default=None,
                        help="worker processes (default and maximum: half the cores, at most 6)")
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                        help="change a setting, for example territories=36 or late_bonus=1")
    parser.add_argument("--json", dest="json_out", default=None, metavar="OUT",
                        help="write the result as JSON to this file instead of printing it")
    args = parser.parse_args(argv)
    bot_names = [name.strip() for name in args.bots.split(",")]
    if not args.bots or any(not name for name in bot_names):
        parser.error("--bots must be a comma-separated list of non-empty bot names")
    changes: dict[str, Any] = {}
    for item in args.set:
        name, _, value = item.partition("=")
        if not name or not value:
            parser.error(f"--set needs NAME=VALUE, got {item!r}")
        try:
            changes[name] = json.loads(value)
        except ValueError:
            changes[name] = value
    try:
        from .settings import make as make_settings

        # settings.make() only knows the real shapes; "mixed" is a tune/play_game cycle, set after.
        make_changes = {k: v for k, v in changes.items() if k != "shape"}
        settings = make_settings("standard", players=args.players, territories=args.territories,
                                 **make_changes)
        settings = dataclasses.replace(
            settings, shape=changes.get("shape", args.shape))
        result = measure(settings, bot_names, args.games,
                         first_seed=args.first_seed, processes=args.processes)
    except ValueError as exc:
        print(f"tune: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, indent=2)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    if result["games"] == 0:
        print("tune: no games succeeded", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
