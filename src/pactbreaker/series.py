"""Test series: many games by themselves, for comparing entrants fairly.

`schedule` rotates every entrant through every seat on every world, once per variant.
`Series` plays the games one after another through a caller-supplied `make_runner`,
appending one JSON line per finished game to `results.jsonl` (flushed and fsynced
before the next game starts) and only then recording it on the scoreboard, so a
crash between the two writes can lose a scoreboard update but can never count a
game twice: on restart, every id already in the file is skipped.  A truncated
last line (a crash mid-append) is ignored on load and truncated away before the
next append, so the half-written game is played again, once.

Differences between two entrants are paired by game: both sat at the same table.
Differences between two variants are paired per entrant: the same entrant in the
same seat on the same world, once with each variant. (The average over all seats
would always be (players + 1) / 2 and could never show anything.) The 95% interval
uses Student's t, because series with LLMs are short. With fewer than
MIN_DIFFERENCE_GAMES pairs the summary says so in words and names no winner;
otherwise only when the interval excludes zero. Whoever compares many pairs at once
must expect that about one in twenty looks like a difference by chance.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import hashlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .model import Settings

__all__ = ["schedule", "Series", "MIN_DIFFERENCE_GAMES"]

MIN_DIFFERENCE_GAMES = 10
# two-sided 95% quantiles of Student's t for 1, 2, 3... degrees of freedom; beyond the table the next smaller entry is used
_T_95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
         2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)
_POLL_SECONDS = 0.005


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read `key` from a dict or from an attribute, else `default`."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _entrant_key(entrant: Any) -> str:
    """A short, stable name for an entrant: its name when it has one."""
    if isinstance(entrant, dict):
        for field in ("name", "model_id", "model", "id", "setup_key", "setup", "key"):
            value = entrant.get(field)
            if isinstance(value, str) and value:
                return value
            if _is_int(value):
                return str(value)
        return json.dumps(entrant, sort_keys=True, default=str)
    return str(entrant)


def _distinct_entrants(seat_lists: list[list[Any]]) -> list[Any]:
    """Entrants in first-seen order, duplicates (by JSON form) removed."""
    seen: list[Any] = []
    for seats in seat_lists:
        for entrant in seats:
            if isinstance(entrant, dict):
                key = json.dumps(entrant, sort_keys=True, default=str)
                if any(json.dumps(e, sort_keys=True, default=str) == key for e in seen):
                    continue
            elif entrant in seen:
                continue
            seen.append(copy.deepcopy(entrant))
    return seen


def _key_map(distinct: list[Any]) -> dict[str, str]:
    """JSON form of an entrant -> its summary key (name unless names repeat)."""
    names = [_entrant_key(e) if isinstance(e, dict) and isinstance(e.get("name"), str) and e.get("name") else None
             for e in distinct]
    duplicated = {name for name in names if name and names.count(name) > 1}
    mapping: dict[str, str] = {}
    for entrant, name in zip(distinct, names):
        form = json.dumps(entrant, sort_keys=True, default=str) if isinstance(entrant, dict) else str(entrant)
        if name and name not in duplicated:
            mapping[form] = name
        else:
            mapping[form] = form
    return mapping


def _key_for(entrant: Any, key_map: dict[str, str]) -> str:
    if isinstance(entrant, dict):
        return key_map.get(json.dumps(entrant, sort_keys=True, default=str), _entrant_key(entrant))
    return key_map.get(str(entrant), _entrant_key(entrant))


def _variant_key(variant: Any) -> str:
    if not isinstance(variant, dict):
        variant = {}
    return json.dumps(variant, sort_keys=True, default=str)


def schedule(world_seeds: list[int], entrants: list[dict], players: int, variants: list[dict]) -> list[dict]:
    """One game per world, per variant, per rotation of the seats.

    Rotation `r` puts `entrants[(r + seat) % len(entrants)]` in each seat, so with
    `len(entrants)` rotations every entrant sits in every seat exactly once per
    world and variant (and `players` times in all).  Inputs are not changed and
    every returned seat/variant dict is a copy.
    """
    if not isinstance(world_seeds, (list, tuple)) or not world_seeds:
        raise ValueError("world_seeds must be a non-empty list of ints")
    for seed in world_seeds:
        if not _is_int(seed):
            raise ValueError(f"world_seed must be an int, got {seed!r}")
    if not isinstance(entrants, (list, tuple)) or not entrants:
        raise ValueError("entrants must be a non-empty list of dicts")
    for entrant in entrants:
        if not isinstance(entrant, dict):
            raise ValueError(f"entrant must be a dict, got {entrant!r}")
    if not _is_int(players):
        raise ValueError(f"players must be an int, got {players!r}")
    if players < 2:
        raise ValueError("players must be at least 2")
    if players > len(entrants):
        raise ValueError("players must not exceed the number of entrants")
    if not isinstance(variants, (list, tuple)) or not variants:
        raise ValueError("variants must be a non-empty list of dicts")
    for variant in variants:
        if not isinstance(variant, dict):
            raise ValueError(f"variant must be a dict, got {variant!r}")

    games: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for world_index, seed in enumerate(world_seeds):
        for variant_index, variant in enumerate(variants):
            for rotation in range(len(entrants)):
                game_id = f"world-{seed}-variant-{variant_index}-rotation-{rotation}"
                if game_id in used_ids:  # a repeated world seed: keep ids unique
                    game_id = f"{game_id}-{world_index}"
                used_ids.add(game_id)
                games.append(
                    {
                        "id": game_id,
                        "world_seed": seed,
                        "seats": [copy.deepcopy(entrants[(rotation + seat) % len(entrants)])
                                  for seat in range(players)],
                        "variant": copy.deepcopy(variant),
                    }
                )
    return games


def _sample_mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _sample_variance(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return sum((v - mean) ** 2 for v in values) / (len(values) - 1)


def _mean_and_ci(values: list[float]) -> tuple[float | None, float | None, float | None]:
    """(mean, 95% low, 95% high); the interval needs at least two values."""
    if not values:
        return None, None, None
    mean = sum(values) / len(values)
    variance = _sample_variance(values)
    if variance is None:
        return mean, None, None
    degrees = len(values) - 1
    t = _T_95[degrees - 1] if degrees <= len(_T_95) else (2.021 if degrees < 60 else 2.000 if degrees < 120 else 1.980)
    half = t * math.sqrt(variance / len(values))
    return mean, mean - half, mean + half


def _empty_entrant_stats() -> dict[str, Any]:
    return {
        "games": 0,
        "wins": 0,
        "win_rate": None,
        "mean_place": None,
        "places": [],
        "land_over_time": None,
        "pacts_offered": 0,
        "pacts_kept": 0,
        "pacts_broken": 0,
        "retries": 0,
        "fallbacks": 0,
        "seconds": 0.0,
    }


_FOLDER_LOCKS: dict[str, threading.Lock] = {}
_FOLDER_LOCKS_GUARD = threading.Lock()


def _folder_lock(folder: Path) -> threading.Lock:
    """One lock for all Series objects on the same folder."""
    with _FOLDER_LOCKS_GUARD:
        return _FOLDER_LOCKS.setdefault(str(folder.resolve()), threading.Lock())


class Series:
    """Play `games` one after another, resuming from `folder/results.jsonl`."""

    def __init__(self, folder, games: list[dict], settings: Settings, make_runner,
                 scoreboard=None, setup_of=None):
        if games is None:
            raise ValueError("games must be a list")
        if not callable(make_runner):
            raise ValueError("make_runner must be callable")
        if scoreboard is not None and not callable(getattr(scoreboard, "record", None)):
            raise ValueError("scoreboard must provide record(result)")
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.results_path = self.folder / "results.jsonl"
        self.games: list[Any] = [copy.deepcopy(g) for g in games]
        if isinstance(settings, dict):
            settings = Settings(**settings)
        self.settings = Settings() if settings is None else settings
        self.make_runner: Callable = make_runner
        self.scoreboard = scoreboard
        self.setup_of = setup_of or _scoreboard_key  # entrant -> its name on the scoreboard
        self._failed: list[dict[str, Any]] = []
        self._running: Any = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()

    # -- loading and appending results ---------------------------------------------------

    def _load_results(self) -> tuple[list[dict[str, Any]], int | None]:
        """Valid records and the byte offset of a truncated last line, if any.

        Only the last line may be incomplete (a crash mid-append); a bad line
        anywhere else is a clear error.
        """
        if not self.results_path.exists():
            return [], None
        data = self.results_path.read_bytes()
        if not data:
            return [], None
        ends_with_newline = data.endswith(b"\n")
        segments = data.split(b"\n")
        if ends_with_newline:
            segments = segments[:-1]
        records: list[dict[str, Any]] = []
        position = 0
        for index, segment in enumerate(segments):
            start = position
            position += len(segment) + 1
            try:
                record = json.loads(segment.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                if index == len(segments) - 1:
                    return records, start
                raise ValueError(f"corrupt results.jsonl line {index + 1}") from None
            if not isinstance(record, dict) or "id" not in record:
                if index == len(segments) - 1:
                    return records, start
                raise ValueError(f"corrupt results.jsonl line {index + 1}: not a game record")
            records.append(record)
        return records, None

    def _done_ids(self) -> list[Any]:
        records, _ = self._load_results()
        return [record["id"] for record in records]

    def _append_result(self, record: dict[str, Any]) -> bool:
        """One line, flushed and fsynced, before the next game starts. False: another worker has written this game.

        Several workers share the file: looking for a broken last line and cutting it away must not
        overlap with another worker's append, or its finished game would be cut away too."""
        with _folder_lock(self.folder):
            written, truncated = self._load_results()
            if any(other["id"] == record["id"] for other in written):
                return False
            if truncated is not None:
                with open(self.results_path, "r+b") as handle:
                    handle.truncate(truncated)
            self.folder.mkdir(parents=True, exist_ok=True)
            if self.results_path.exists() and self.results_path.stat().st_size > 0:
                with open(self.results_path, "rb") as handle:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        # A complete record lost only its newline: keep it valid
                        # instead of merging the next record into its line.
                        with open(self.results_path, "ab") as tail:
                            tail.write(b"\n")
                            tail.flush()
                            os.fsync(tail.fileno())
            with open(self.results_path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        return True

    def _note_failure(self, game_id: Any, why: str) -> None:
        with self._lock:
            for entry in self._failed:
                if entry["id"] == game_id:
                    entry["why"] = why
                    return
            self._failed.append({"id": game_id, "why": why})

    # -- running -------------------------------------------------------------------------

    def run(self, max_games: int | None = None, stop: threading.Event | None = None) -> None:
        """Play remaining games in order; `max_games` counts games attempted this call."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Series.run() is already running")
        try:
            self._run_locked(max_games, stop)
        finally:
            self._run_lock.release()

    def _run_locked(self, max_games: int | None = None, stop: threading.Event | None = None) -> None:
        if max_games is not None and (not _is_int(max_games) or max_games < 0):
            raise ValueError("max_games must be a non-negative int or None")
        attempted = 0
        for index, game_spec in enumerate(self.games):
            if stop is not None and stop.is_set():
                return
            if max_games is not None and attempted >= max_games:
                return
            if not isinstance(game_spec, dict):
                self._note_failure(f"game-{index}", "game spec must be a dict")
                attempted += 1
                continue
            spec = copy.deepcopy(game_spec)
            if spec.get("id") is None:
                spec["id"] = f"game-{index}"
            if any(done == spec["id"] for done in self._done_ids()):
                continue
            attempted += 1
            with self._lock:
                self._running = spec["id"]
            try:
                outcome = self._play_one(spec, stop)
            finally:
                with self._lock:
                    self._running = None
            if outcome == "stopped":
                return

    def _play_one(self, spec: dict[str, Any], stop) -> str:
        """One game: "done", "failed" or "stopped" (unfinished, not recorded)."""
        variant = spec.get("variant") or {}
        if not isinstance(variant, dict):
            self._note_failure(spec["id"], "variant must be a dict")
            return "failed"
        try:
            effective = dataclasses.replace(self.settings, **variant)
        except Exception as exc:  # unknown or invalid setting: this game, not the series
            self._note_failure(spec["id"], f"invalid variant: {exc}")
            return "failed"
        try:
            runner = self.make_runner(copy.deepcopy(spec), effective)
        except Exception as exc:
            self._note_failure(spec["id"], str(exc) or repr(exc))
            return "failed"
        started = time.monotonic()
        try:
            runner.start()
        except Exception as exc:
            self._note_failure(spec["id"], str(exc) or repr(exc))
            return "failed"
        outcome = self._wait_over(runner, stop)
        if outcome == "stopped":
            try:
                runner.stop()
            except Exception:
                pass
            return "stopped"
        if outcome == "error":
            self._note_failure(spec["id"], _status_message(runner) or "runner reported an error")
            return "failed"
        try:
            record = _extract_result(runner, spec, time.monotonic() - started)
        except Exception as exc:
            self._note_failure(spec["id"], f"could not read the result: {exc}")
            return "failed"
        if not record.get("ranking"):
            self._note_failure(spec["id"], "the game ended without a ranking")
            return "failed"
        try:
            if not self._append_result(record):
                return "done"
        except Exception as exc:
            self._note_failure(spec["id"], f"could not write the result: {exc}")
            return "failed"
        if self.scoreboard is not None and record.get("ranking"):
            try:
                # known by folder and game: a result line lost by hand is played again, but not rated twice
                place = self._series_id()
                self.scoreboard.record({**_scoreboard_entry(record, spec, self.setup_of), "id": f"{place}:{spec['id']}"})
            except Exception as exc:
                self._note_failure(spec["id"], f"scoreboard: {exc}")
        return "done"

    def _series_id(self) -> str:
        """Who this series is, kept in its folder: a copied or moved folder stays the same series."""
        path = self.folder / "series-id"
        try:
            known = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            known = ""
        except UnicodeDecodeError:
            known = "?"
        if re.fullmatch(r"[0-9a-f]{16}", known):
            return known
        if known:  # a new one could rate games twice
            raise ValueError("the file series-id is damaged: this game is not rated")
        # from the path, as older versions did it: what they have rated stays known
        fresh = hashlib.sha256(str(self.folder.resolve()).encode()).hexdigest()[:16]
        half = self.folder / f"series-id.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            half.write_text(fresh + "\n", encoding="utf-8")
            os.replace(half, path)  # whole or not at all
        except OSError:  # a folder that cannot be written: the path alone will do
            with contextlib.suppress(OSError):
                half.unlink(missing_ok=True)
        return fresh

    def _wait_over(self, runner: Any, stop) -> str:
        while True:
            if stop is not None and stop.is_set():
                return "stopped"
            state = _runner_state(runner)
            if state == "over":
                return "over"
            if state == "error":
                return "error"
            if state == "stopped":
                return "stopped"
            if state is None:
                # No status() API: start() was synchronous, so the game has finished.
                return "over"
            time.sleep(_POLL_SECONDS)

    # -- progress and summary ------------------------------------------------------------

    def progress(self) -> dict[str, Any]:
        """{"done", "total", "running", "failed": [{"id", "why"}]}."""
        done_ids = self._done_ids()
        done = sum(1 for index, game in enumerate(self.games) if isinstance(game, dict)
                   and any(done_id == (game.get("id") or f"game-{index}") for done_id in done_ids))
        with self._lock:
            running, failed = self._running, copy.deepcopy(self._failed)
        return {"done": done, "total": len(self.games), "running": running, "failed": failed}

    def summary(self) -> dict[str, Any]:
        """Per entrant and per variant, plus paired/pooled differences with 95% intervals."""
        records, _ = self._load_results()
        distinct = _distinct_entrants(
            [game["seats"] for game in self.games if isinstance(game, dict) and isinstance(game.get("seats"), list)]
            + [record["seats"] for record in records if isinstance(record.get("seats"), list)]
        )
        key_map = _key_map(distinct)
        entrants: dict[str, dict[str, Any]] = {key_map[json.dumps(e, sort_keys=True, default=str)
                                                if isinstance(e, dict) else str(e)]: _empty_entrant_stats()
                                               for e in distinct}
        variant_stats: dict[str, dict[str, Any]] = {}
        for game in self.games:
            if isinstance(game, dict):
                key = _variant_key(game.get("variant"))
                variant_stats.setdefault(key, {"games": 0, "entrants": {
                    k: _empty_entrant_stats() for k in entrants}})

        game_places: list[dict[str, int]] = []
        paired: dict[tuple[str, str], dict[str, list[int]]] = {}  # (table, entrant) -> variant -> places
        land: dict[tuple[str, ...], list[float]] = {}  # ("entrant", key) or ("variant", variant, key)
        uncounted_games = 0

        for record in records:
            if not record.get("counted", True):
                uncounted_games += 1
                continue
            variant_key = _variant_key(record.get("variant"))
            vstat = variant_stats.setdefault(variant_key, {"games": 0, "entrants": {
                k: _empty_entrant_stats() for k in entrants}})
            vstat["games"] += 1
            seats = record.get("seats") if isinstance(record.get("seats"), list) else []
            per_seat = record.get("per_seat") if isinstance(record.get("per_seat"), list) else []
            if not per_seat:
                per_seat = _per_seat_fallback(record, seats)
            places_for_game: dict[str, int] = {}
            for entry in per_seat:
                if not isinstance(entry, dict):
                    continue
                seat = entry.get("seat")
                entrant = entry.get("entrant", seats[seat] if _is_int(seat) and 0 <= seat < len(seats) else None)
                key = _key_for(entrant, key_map) if entrant is not None else str(seat)
                for stats in (entrants.setdefault(key, _empty_entrant_stats()),
                              vstat["entrants"].setdefault(key, _empty_entrant_stats())):
                    stats["games"] += 1
                    stats["pacts_offered"] += int(entry.get("pacts_offered") or 0)
                    stats["pacts_kept"] += int(entry.get("pacts_kept") or 0)
                    stats["pacts_broken"] += int(entry.get("pacts_broken") or 0)
                    stats["retries"] += int(entry.get("retries") or 0)
                    stats["fallbacks"] += int(entry.get("fallbacks") or 0)
                    stats["seconds"] += float(entry.get("seconds") or 0.0)
                    place = entry.get("place")
                    if _is_int(place):
                        stats["places"].append(place)
                        if place == 1:
                            stats["wins"] += 1
                        places_for_game[key] = place
                    land_value = entry.get("land_over_time")
                    if isinstance(land_value, (int, float)) and not isinstance(land_value, bool):
                        land.setdefault(("entrant", key), []).append(float(land_value))
                        land.setdefault(("variant", variant_key, key), []).append(float(land_value))
            if places_for_game:
                game_places.append(places_for_game)
            table = json.dumps([record.get("world_seed"), [_key_for(e, key_map) for e in seats]])
            for key, place in places_for_game.items():
                paired.setdefault((table, key), {}).setdefault(variant_key, []).append(place)

        for stats, scope in ((entrants, "entrant"),):
            for key, values in stats.items():
                values["mean_place"] = _sample_mean([float(p) for p in values["places"]])
                values["win_rate"] = (values["wins"] / values["games"]) if values["games"] else None
                land_values = land.get((scope, key), [])
                values["land_over_time"] = _sample_mean(land_values)
        for variant_key, vstat in variant_stats.items():
            for key, values in vstat["entrants"].items():
                values["mean_place"] = _sample_mean([float(p) for p in values["places"]])
                values["win_rate"] = (values["wins"] / values["games"]) if values["games"] else None
                land_values = land.get(("variant", variant_key, key), [])
                values["land_over_time"] = _sample_mean(land_values)

        done = sum(1 for index, game in enumerate(self.games) if isinstance(game, dict)
                   and any(record["id"] == (game.get("id") or f"game-{index}") for record in records))
        return {
            "total": len(self.games),
            "done": done,
            "uncounted_games": uncounted_games,
            "entrants": entrants,
            "variants": variant_stats,
            "differences": {
                "entrants": _entrant_differences(game_places),
                "variants": _variant_differences(paired),
            },
            "failed": copy.deepcopy(self._failed),
        }


def _runner_state(runner: Any) -> str | None:
    status = getattr(runner, "status", None)
    if not callable(status):
        return None
    try:
        value = status()
    except Exception:
        return "error"  # a runner that cannot say how it is must not pass as a finished game
    if isinstance(value, dict):
        value = value.get("state")
    return value if isinstance(value, str) else "error"


def _status_message(runner: Any) -> str | None:
    status = getattr(runner, "status", None)
    if callable(status):
        try:
            value = status()
        except Exception:
            return None
        if isinstance(value, dict) and isinstance(value.get("message"), str):
            return value["message"]
    return None


def _per_seat_fallback(record: dict[str, Any], seats: list[Any]) -> list[dict[str, Any]]:
    """Per-seat entries from a record written without them: places only."""
    places: dict[Any, Any] = {}
    raw = record.get("places")
    if isinstance(raw, dict):
        places = {int(k): v for k, v in raw.items() if str(k).lstrip("-").isdigit()}
    out = []
    for seat, entrant in enumerate(seats):
        out.append({"seat": seat, "entrant": entrant, "place": places.get(seat),
                    "pacts_offered": 0, "pacts_kept": 0, "pacts_broken": 0,
                    "retries": 0, "fallbacks": 0, "land_over_time": None,
                    "seconds": record.get("seconds") or 0.0})
    return out


def _parse_ranking(ranking: Any) -> tuple[dict[int, int], list[list[int]]] | None:
    """(seat -> place, groups best first) from a flat seat list or grouped lists."""
    if not isinstance(ranking, (list, tuple)) or not ranking:
        return None
    if all(isinstance(group, (list, tuple)) for group in ranking):
        places: dict[int, int] = {}
        groups: list[list[int]] = []
        for group_index, group in enumerate(ranking):
            if not group or not all(_is_int(seat) for seat in group):
                return None
            groups.append([int(seat) for seat in group])
            for seat in group:
                places[int(seat)] = group_index + 1
        return places, groups
    if all(_is_int(seat) for seat in ranking):
        return {int(seat): index + 1 for index, seat in enumerate(ranking)}, [[int(s)] for s in ranking]
    return None


def _places_and_ranking(game: Any, runner: Any, seats: list[Any]) -> tuple[dict[int, int | None],
                                                                           list[list[int]] | None]:
    places: dict[int, int | None] = {seat: None for seat in range(len(seats))}
    ranking: list[list[int]] | None = None
    events = _get(game, "events") if game is not None else None
    if isinstance(events, list):
        for event in reversed(events):
            if isinstance(event, dict) and event.get("type") == "game_over":
                parsed = _parse_ranking(_get(event.get("data"), "ranking"))
                if parsed:
                    ranking = parsed[1]
                    for seat, place in parsed[0].items():
                        if seat in places:
                            places[seat] = place
                break
    state = _get(game, "state") if game is not None else None
    players = _get(state, "players") if state is not None else None
    if isinstance(players, (list, tuple)):
        for player in players:
            seat, rank = _get(player, "seat"), _get(player, "rank")
            if _is_int(seat) and _is_int(rank) and seat in places and places[seat] is None:
                places[seat] = rank
    winner = _get(state, "winner") if state is not None else None
    if winner is None:
        winner = _get(runner, "winner")
    if _is_int(winner) and winner in places and places[winner] is None:
        places[winner] = 1
    if ranking is None and all(place is not None for place in places.values()) and places:
        by_place: dict[int, list[int]] = {}
        for seat, place in places.items():
            by_place.setdefault(place, []).append(seat)
        ranking = [by_place[place] for place in sorted(by_place)]
    return places, ranking


def _retries_by_seat(runner: Any, seat_count: int) -> dict[int, int]:
    raw = getattr(runner, "retries", None)
    counts: dict[int, int] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                seat = int(key)
            except (TypeError, ValueError):
                continue
            if _is_int(value) and value > 0:
                counts[seat] = value
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            seat = _get(item, "seat") if isinstance(item, (dict,)) or hasattr(item, "seat") else item
            if _is_int(seat):
                counts[seat] = counts.get(seat, 0) + 1
    return {seat: n for seat, n in counts.items() if 0 <= seat < seat_count}


def _land_over_time(events: Any, state: Any, seat_count: int) -> dict[int, float | None]:
    """Mean territories owned, sampled at `game_started` and after every event."""
    samples: dict[int, list[int]] = {seat: [] for seat in range(seat_count)}

    def sample(owner: list[Any]) -> None:
        for seat in range(seat_count):
            samples[seat].append(sum(1 for owner_seat in owner if owner_seat == seat))

    owner: list[Any] | None = None
    if isinstance(events, list):
        for event in events:
            if not isinstance(event, dict):
                continue
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            etype = event.get("type")
            if etype == "game_started" and isinstance(data.get("owner"), list):
                owner = list(data["owner"])
            elif etype == "conquered" and owner is not None and _is_int(data.get("to")):
                seat = event.get("seat")
                if _is_int(seat) and 0 <= data["to"] < len(owner):
                    owner[data["to"]] = seat
            elif etype in ("black_death", "final_plague") and owner is not None:
                for tid in data.get("emptied") or ():
                    if _is_int(tid) and 0 <= tid < len(owner):
                        owner[tid] = None
            if owner is not None:
                sample(owner)
    if not samples[0] and isinstance(_get(state, "owner"), list):
        sample(list(_get(state, "owner")))
    return {seat: _sample_mean([float(n) for n in values]) for seat, values in samples.items()}


def _extract_result(runner: Any, spec: dict[str, Any], elapsed: float) -> dict[str, Any]:
    """A finished game's record, from the runner's game (and its events/state)."""
    seats = spec.get("seats") if isinstance(spec.get("seats"), list) else []
    game = getattr(runner, "game", None)
    state = _get(game, "state") if game is not None else None
    events = _get(game, "events") if game is not None else None
    events = events if isinstance(events, list) else []

    seconds = elapsed
    for attribute in ("seconds", "duration", "elapsed", "elapsed_seconds"):
        value = getattr(runner, attribute, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            seconds = float(value)
            break

    places, ranking = _places_and_ranking(game, runner, seats)

    players_by_seat: dict[int, Any] = {}
    players = _get(state, "players") if state is not None else None
    if isinstance(players, (list, tuple)):
        for player in players:
            if _is_int(_get(player, "seat")):
                players_by_seat[_get(player, "seat")] = player

    offered: dict[int, int] = {}
    event_kept: dict[int, int] = {}
    event_broken: dict[int, int] = {}
    event_fallbacks: dict[int, int] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        etype = event.get("type")
        if etype == "offer":
            seat = data.get("from", event.get("seat"))
            if _is_int(seat):
                offered[seat] = offered.get(seat, 0) + 1
        elif etype == "pact_ended":
            for seat in data.get("kept") or ():
                if _is_int(seat):
                    event_kept[seat] = event_kept.get(seat, 0) + 1
        elif etype == "pact_broken":
            if _is_int(data.get("by")):
                event_broken[data["by"]] = event_broken.get(data["by"], 0) + 1
        elif etype == "fallback":
            seat = data.get("seat", event.get("seat"))
            if _is_int(seat):
                event_fallbacks[seat] = event_fallbacks.get(seat, 0) + 1

    retries = _retries_by_seat(runner, len(seats))
    stats = getattr(runner, "stats", None)
    stats = stats if isinstance(stats, list) and len(stats) == len(seats) else [{} for _ in seats]
    land = _land_over_time(events, state, len(seats))
    per_seat: list[dict[str, Any]] = []
    for seat, entrant in enumerate(seats):
        player = players_by_seat.get(seat)
        kept = _get(player, "pacts_kept") if player is not None else None
        broken = _get(player, "pacts_broken") if player is not None else None
        per_seat.append({
            "seat": seat,
            "entrant": copy.deepcopy(entrant),
            "place": places.get(seat),
            "pacts_offered": offered.get(seat, 0),
            "pacts_kept": int(kept) if _is_int(kept) else event_kept.get(seat, 0),
            "pacts_broken": int(broken) if _is_int(broken) else event_broken.get(seat, 0),
            "retries": int(stats[seat].get("retries", retries.get(seat, 0))),
            "questions": int(stats[seat].get("questions", 0)),
            "fallbacks": event_fallbacks.get(seat, 0),
            "land_over_time": land.get(seat),
            "seconds": float(stats[seat].get("seconds", 0.0)),  # own thinking time, not the length of the game
        })
    winner = next((seat for seat, place in places.items() if place == 1), None)
    return {
        "id": spec.get("id"),
        "world_seed": spec.get("world_seed"),
        "seats": copy.deepcopy(seats),
        "variant": copy.deepcopy(spec.get("variant") or {}),
        "ranking": ranking,
        "places": {str(seat): place for seat, place in places.items()},
        "winner": winner,
        "seconds": float(seconds),
        "duration": float(seconds),
        "counted": bool(getattr(runner, "counted", True)),
        "per_seat": per_seat,
    }


def _scoreboard_key(entrant: Any) -> str:
    if isinstance(entrant, dict) and (entrant.get("model") or entrant.get("model_id")):
        thinking = entrant.get("thinking") or entrant.get("effort") or ""
        try:
            from .elo import setup_key
        except Exception:
            return f"{entrant.get('model') or entrant.get('model_id')}|{thinking}|{entrant.get('personality') or ''}"
        return setup_key(str(entrant.get("model") or entrant.get("model_id")), str(thinking),
                         entrant.get("personality"))
    return _entrant_key(entrant)


def _scoreboard_entry(record: dict[str, Any], spec: dict[str, Any], setup_of=_scoreboard_key) -> dict[str, Any]:
    seats = record.get("seats") if isinstance(record.get("seats"), list) else []
    ranking = [[setup_of(seats[seat]) if _is_int(seat) and 0 <= seat < len(seats) else str(seat)
                for seat in group] for group in record["ranking"]]
    return {"ranking": ranking, "counted": bool(record.get("counted", True)),
            "reason": "" if record.get("counted", True) else "runner did not count this game",
            "game": spec.get("id")}


def _judge(diffs: list[float], a: str, b: str) -> dict[str, Any]:
    """Mean difference in place, a minus b, with its interval and a verdict; a smaller place is better."""
    mean, low, high = _mean_and_ci(diffs)
    entry: dict[str, Any] = {"games": len(diffs), "mean_diff": mean, "ci_low": low, "ci_high": high,
                             "interval": [low, high] if low is not None else None,
                             "insufficient": len(diffs) < MIN_DIFFERENCE_GAMES, "winner": None}
    if entry["insufficient"]:
        entry["note"] = f"too few games ({len(diffs)}) to name a winner"
    elif high < 0:
        entry["winner"] = a
    elif low > 0:
        entry["winner"] = b
    else:
        entry["note"] = "no clear winner at 95% confidence"
    return entry


def _entrant_differences(game_places: list[dict[str, int]]) -> list[dict[str, Any]]:
    keys = sorted({key for places in game_places for key in places})
    out: list[dict[str, Any]] = []
    for index, a in enumerate(keys):
        for b in keys[index + 1:]:
            diffs = [float(places[a] - places[b]) for places in game_places if a in places and b in places]
            if diffs:
                out.append({"a": a, "b": b, **_judge(diffs, a, b)})
    return out


def _variant_differences(paired: dict[tuple[str, str], dict[str, list[int]]]) -> list[dict[str, Any]]:
    """For every entrant: does it finish better with variant a or with b, at the same table on the same world?"""
    variants = sorted({variant for by_variant in paired.values() for variant in by_variant})
    entrants = sorted({entrant for _, entrant in paired})
    out: list[dict[str, Any]] = []
    for index, a in enumerate(variants):
        for b in variants[index + 1:]:
            for entrant in entrants:
                diffs = [float(x - y) for (_, who), places in paired.items() if who == entrant
                         for x, y in zip(places.get(a, []), places.get(b, []))]
                if diffs:
                    out.append({"a": a, "b": b, "entrant": entrant, **_judge(diffs, a, b)})
    return out
