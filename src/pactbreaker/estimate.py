"""Time estimate before a game starts (CONTRACTS.md, estimate.py).

A clear formula from the settings: expected number of LLM decisions times the average time the
seats need per decision. More players, a bigger map, more messages and slower models never make
the estimate shorter. Measured games, when there are any, replace the guesses via `measured`.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from .model import Settings

CORE_DECISIONS = 3  # place armies, attack, move/end turn
MESSAGE_SHARE = 0.25  # part of the message budget used per turn (first 10 games of the talking test, 2026-12-23)
TURN_LOW, TURN_HIGH = 0.7, 1.5  # turns differ too, even when the number of rounds is fixed
LOW_FACTOR = 0.5
HIGH_FACTOR = 2.0

PACE_MIN = 10  # so many answers make a measured time worth more than the short test
PACE_KEEP = 500  # beyond this older answers fade, so a faster computer shows soon

__all__ = ["PaceBook", "decisions", "duration"]


class PaceBook:
    """How long each model really took per answer in games played here, by thinking level: one JSON file.

    A missing or broken file starts empty, and a write that fails is no trouble: only an estimate depends on it."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._saved = True  # False: this book knows more than the file, because a write failed
        self._data: dict[str, list[float]] = self._read() or {}

    def _read(self) -> dict[str, list[float]] | None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(raw, dict):
            return None
        return {key: [float(value[0]), float(value[1])] for key, value in raw.items()
                if isinstance(value, list) and len(value) == 2 and all(map(self._usable, value))}

    @staticmethod
    def _key(model_id: str, effort: str) -> str:
        """"model|effort"; a | inside a name is written differently, or two pairs could share one entry."""
        return "|".join(str(part).replace("%", "%25").replace("|", "%7C") for part in (model_id, effort))

    @staticmethod
    def _usable(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e12

    def add(self, model_id: str, effort: str, questions: Any, seconds: Any) -> None:
        if not (self._usable(questions) and self._usable(seconds) and questions >= 1):
            return
        with self._lock:
            if self._saved:  # another program may have added something since
                self._data = self._read() or self._data
            key = self._key(model_id, effort)
            old = self._data.get(key, [0.0, 0.0])
            asked, took = old[0] + questions, old[1] + seconds
            fade = min(1.0, PACE_KEEP / asked)
            self._data[key] = [asked * fade, took * fade]
            tmp = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self._data, handle, indent=1, sort_keys=True)
                os.replace(tmp, self.path)
                self._saved = True
            except OSError:
                self._saved = False
                if tmp is not None and os.path.exists(tmp):
                    os.unlink(tmp)

    def seconds(self, model_id: str, effort: str) -> float | None:
        """Seconds per answer at this thinking level, or None before there are enough answers."""
        with self._lock:
            if self._saved:
                self._data = self._read() or self._data
            asked, took = self._data.get(self._key(model_id, effort), (0.0, 0.0))
        return took / asked if asked >= PACE_MIN else None


def _size_factor(territories: int) -> float:
    """Bigger map: more front, more attacks and moves per turn. 12 territories = 1.0, 60 = 2.0."""
    return 1.0 + (territories - 12) / 48.0


def _plague_rounds(settings: Settings, armies: float) -> int:
    """Rounds K after the start until a player holding `armies` armies is wiped out.

    The start round itself is k = 0. The loss in round k after the start is
    plague_first * plague_growth ** k, added up over the rounds; the player receives income = max(min_reinforcement, territories / players /
    territory_divisor) + escalation_amount each round. With plague_growth 1 the sum is linear.
    """
    if settings.plague_first <= 0:
        return 10_000  # no losses, no end: no cap
    income = (
        max(settings.min_reinforcement, settings.territories / settings.players / settings.territory_divisor)
        + settings.escalation_amount
    )
    cum = 0.0
    for k in range(10_000):
        cum += settings.plague_first * settings.plague_growth**k
        if cum >= armies + income * (k + 1):
            return k
    return 10_000


def _rounds(settings: Settings) -> tuple[float, float, float]:
    """Low, expected, high number of rounds for the way to win."""
    players = settings.players
    if settings.win_mode not in ("last_standing", "domination", "round_limit"):
        raise ValueError(f"unknown win_mode {settings.win_mode!r}")
    if settings.win_mode == "domination" and not 0 < settings.domination_share <= 1:
        raise ValueError("domination_share must be greater than 0 and at most 1 for win_mode 'domination'")
    if settings.win_mode == "round_limit":
        if settings.round_limit < 1:
            raise ValueError("round_limit must be at least 1 for win_mode 'round_limit'")
        base = float(settings.round_limit)
        low, expected, high = base, base, base
    else:
        base = (10.0 if settings.win_mode == "last_standing" else 8.0) + 2.0 * (players - 2)
        if settings.win_mode == "domination":
            base *= settings.domination_share / 0.6
        expected = base
        low, high = expected * LOW_FACTOR, expected * HIGH_FACTOR
    if 0 < settings.final_plague_round:
        # the Final Plague guarantees an end: the losses must exceed what a player holds
        per_player = settings.territories / settings.players
        k_expected = _plague_rounds(settings, per_player * 4)
        k_high = _plague_rounds(settings, per_player * 4 * 3)
        expected = min(expected, settings.final_plague_round + k_expected)
        high = min(high, settings.final_plague_round + k_high)
        low = min(low, expected)
    return low, expected, high


def decisions(settings: Settings, measured: dict[str, Any] | None = None) -> tuple[float, float, float]:
    """Low, expected, high number of LLM decisions for the whole game, from the settings.

    Turns = rounds * players; decisions per turn = core actions plus messages, scaled by map size.
    `measured`: dict with "decisions": (low, expected, high) from finished games replaces the guess.
    """
    if measured and "decisions" in measured:
        try:
            low, expected, high = (float(x) for x in measured["decisions"])
        except (TypeError, ValueError) as exc:
            raise ValueError("measured['decisions'] must be a (low, expected, high) triple") from exc
        if not all(math.isfinite(v) for v in (low, expected, high)) or low < 0 \
                or not low <= expected <= high:
            raise ValueError("measured['decisions'] must be finite, non-negative, and ordered low <= expected <= high")
        return low, expected, high
    if not 2 <= settings.players <= 6:
        raise ValueError("players must be 2 to 6")
    if settings.territory_divisor < 1:
        raise ValueError("territory_divisor must be at least 1")
    if settings.territories < 1:
        raise ValueError("territories must be at least 1")
    if settings.messages_per_turn < 0:
        raise ValueError("messages_per_turn must not be negative")
    per_turn = (CORE_DECISIONS + MESSAGE_SHARE * settings.messages_per_turn) * _size_factor(settings.territories)
    low_r, exp_r, high_r = _rounds(settings)
    turns = settings.players
    low, high = min(low_r, exp_r * TURN_LOW), max(high_r, exp_r * TURN_HIGH)
    return low * turns * per_turn, exp_r * turns * per_turn, high * turns * per_turn


def duration(
    settings: Settings, seats: list[dict], measured: dict[str, Any] | None = None
) -> dict[str, Any]:
    """{"low", "expected", "high" seconds, "slowest": name} for the whole game.

    `seats`: one dict per seat with "seconds" (time per decision, missing means 0, as for people
    and bots) and optional "name"; "server" is optional and unused. Only one player acts at a
    time, so the total is the number of decisions times the average seconds of the seats.
    `measured` may hold "decisions" (see decisions()) and/or "seconds" (one number replacing
    every seat's seconds), both from finished games.
    """
    if not seats:
        raise ValueError("seats must not be empty")
    per_seat: list[float] = []
    for i, seat in enumerate(seats):
        if not isinstance(seat, dict):
            raise ValueError(f"seat {i} must be a dict")
        seconds = seat.get("seconds")
        if seconds is None:
            per_seat.append(0.0)  # people and bots: no thinking time
            continue
        try:
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
                raise TypeError("not a number")
            seconds = float(seconds)
        except (TypeError, ValueError):
            raise ValueError(f"seat {i}: 'seconds' must be a number") from None
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"seat {i}: seconds must be a finite number >= 0")
        per_seat.append(seconds)
    if measured and "seconds" in measured:
        try:
            seconds = measured["seconds"]
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
                raise TypeError("not a number")
            seconds = float(seconds)
        except (TypeError, ValueError):
            raise ValueError("measured seconds must be a number") from None
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("measured seconds must be a finite number >= 0")
        per_seat = [seconds] * len(seats)
    average = sum(per_seat) / len(per_seat)
    low_d, exp_d, high_d = decisions(settings, measured)
    slowest = max(range(len(seats)), key=lambda i: per_seat[i])
    name = seats[slowest].get("name") or f"seat {slowest}"
    return {
        "low": low_d * average,
        "expected": exp_d * average,
        "high": high_d * average,
        "slowest": name,
    }