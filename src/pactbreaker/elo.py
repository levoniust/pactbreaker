"""Elo ratings and the scoreboard (CONTRACTS.md, elo.py).

A game with several players counts as a set of duels: earlier in the ranking beats later,
the same rank is a tie. Duels between two copies of the same setup change nothing.
The scoreboard is one JSON file, written safely: a new file, then os.replace over the old one.
"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

START_RATING = 1500.0

__all__ = ["update", "Scoreboard", "setup_key", "START_RATING"]


def _expected(ra: float, rb: float) -> float:
    """Chance a wins from rating difference (standard Elo). The exponent is clamped so that
    absurd ratings cannot overflow the power."""
    exponent = max(-300.0, min(300.0, (rb - ra) / 400.0))
    return 1.0 / (1.0 + 10.0**exponent)


def update(ratings: dict[str, float], ranking: list[list[str]], k: float = 24) -> dict[str, float]:
    """Apply one finished game as a set of duels and return the new ratings dict.

    `ranking`: seats grouped best first; each inner list ties. Keys are setup keys (str).
    Unknown keys start at START_RATING. Duels between the same key (one setup in two seats)
    are skipped, so the setup never changes from its own copies. Points won and lost add to zero.
    The input dict is not changed.
    """
    flat: list[tuple[str, int]] = [(key, gi) for gi, group in enumerate(ranking) for key in group]
    delta: dict[str, float] = {}
    for i, (a, ga) in enumerate(flat):
        for b, gb in flat[i + 1 :]:
            if a == b:
                continue  # identical setup in two seats: this duel changes nothing
            ra = ratings.get(a, START_RATING)
            rb = ratings.get(b, START_RATING)
            ea = _expected(ra, rb)
            sa = 1.0 if ga < gb else (0.5 if ga == gb else 0.0)
            delta[a] = delta.get(a, 0.0) + k * (sa - ea)
            delta[b] = delta.get(b, 0.0) + k * ((1.0 - sa) - (1.0 - ea))
    out = {key: ratings.get(key, START_RATING) for key in [*ratings, *(key for key, _ in flat)]}
    for key in delta:
        out[key] = out.get(key, START_RATING) + delta[key]
    return out


def _escape_field(value: Any) -> str:
    """Escape backslash and pipe inside one field, so ordinary keys stay as they are."""
    return str(value).replace("\\", "\\\\").replace("|", "\\|")


def setup_key(model: str, thinking: str, personality: str | None) -> str:
    """One rating entry per setup: the same model at another thinking level or personality is a new key."""
    return f"{_escape_field(model)}|{_escape_field(thinking)}|{_escape_field(personality or '')}"


def _entries_ok(data: dict[str, Any]) -> bool:
    """Every rating, record and game of a scoreboard file has the shape that table() and history() need."""

    def number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    return (all(number(rating) for rating in data["ratings"].values())
            and all(isinstance(stats, dict) and all(number(stats.get(name)) for name in ("games", "wins", "losses", "ties"))
                    for stats in data["stats"].values())
            and all(isinstance(entry, dict) and isinstance(entry.get("ranking"), list) and "game" in entry and "counted" in entry
                    and (not entry["counted"] or isinstance(entry.get("after"), dict) and all(map(number, entry["after"].values())))
                    for entry in data["log"]))


class Scoreboard:
    """One JSON file with ratings, per-setup records and the log of every game, counted or not.

    `record(result)` takes {"ranking": [[key, ...], ...] best first, "counted": bool = True,
    "reason": str, "id": str}; a game with an id that was recorded before is left out. Uncounted games (cheat code, Open minds, handicaps) are listed but change
    nothing. Every write goes to a new file first and then replaces the old one, so a kill at
    any moment leaves the previous file intact.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"ratings": {}, "stats": {}, "log": []}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"scoreboard file is damaged: {self.path}") from exc
            if not isinstance(data, dict) or not isinstance(data.get("ratings"), dict) \
                    or not isinstance(data.get("stats"), dict) or not isinstance(data.get("log"), list):
                raise ValueError(f"scoreboard file is damaged: {self.path}")
            if not _entries_ok(data):
                raise ValueError(f"scoreboard file is damaged: {self.path}")
            self._data = data

    def record(self, result: dict[str, Any]) -> None:
        ranking = result.get("ranking")
        if not isinstance(ranking, list) or not ranking or not all(isinstance(g, list) and g for g in ranking):
            raise ValueError("result['ranking'] must be a non-empty list of non-empty lists")
        for group in ranking:
            for key in group:
                if not isinstance(key, str):
                    raise ValueError("ranking entries must be setup key strings")
        counted = bool(result.get("counted", True))
        reason = str(result.get("reason", ""))
        game_id = result.get("id")
        with self._lock:
            if game_id is not None and any(entry.get("id") == game_id for entry in self._data["log"]):
                return  # this game is on the board already
            before = copy.deepcopy(self._data)
            try:
                entry: dict[str, Any] = {
                    "game": len(self._data["log"]) + 1,
                    "ranking": ranking,
                    "counted": counted,
                    "reason": reason,
                }
                if game_id is not None:
                    entry["id"] = game_id
                setups = {key for group in ranking for key in group}
                for key in setups:  # seen even in an uncounted game; counters move only when counted
                    self._data["stats"].setdefault(key, {"games": 0, "wins": 0, "losses": 0, "ties": 0})
                if counted:
                    new = update(self._data["ratings"], ranking)
                    for key in setups:
                        self._data["stats"][key]["games"] += 1
                    stats = self._data["stats"]
                    for i in range(len(ranking)):
                        for j in range(i + 1, len(ranking)):
                            for key_a in ranking[i]:
                                for key_b in ranking[j]:
                                    if key_a != key_b:  # every duel counts once for both; none against itself
                                        stats[key_a]["wins"] += 1
                                        stats[key_b]["losses"] += 1
                        for key in ranking[i]:  # every duel with another setup in the same place; none against itself
                            stats[key]["ties"] += sum(other != key for other in ranking[i])
                    entry["after"] = {key: new[key] for key in sorted(setups)}
                    self._data["ratings"] = {key: new[key] for key in sorted(new)}
                self._data["log"].append(entry)
                self._save()
            except BaseException:
                self._data = before  # memory and file stay the same, the game can be recorded again
                raise

    def table(self) -> list[dict[str, Any]]:
        """One row per setup seen so far, best rating first: setup, rating, games, wins, losses, ties."""
        with self._lock:
            rows = []
            for key, stats in self._data["stats"].items():
                rows.append(
                    {
                        "setup": key,
                        "rating": self._data["ratings"].get(key, START_RATING),
                        **stats,
                    }
                )
            rows.sort(key=lambda r: (-r["rating"], r["setup"]))
            return rows

    def history(self, setup: str) -> list[dict[str, Any]]:
        """Rating of one setup after every counted game it appeared in: [{"game": n, "rating": x}, ...]."""
        with self._lock:
            out = []
            for entry in self._data["log"]:
                if entry["counted"] and setup in entry.get("after", {}):
                    out.append({"game": entry["game"], "rating": entry["after"][setup]})
            return out

    def _save(self) -> None:
        """Write a new file, then replace: the old file survives any kill at any moment."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, indent=1, sort_keys=True)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
