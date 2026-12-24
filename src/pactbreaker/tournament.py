"""Tournaments: many test series, each in its own folder, each in threads of its own.

`Tournaments(folder, make_runner)` keeps the series under `folder`, one subfolder per series
with a safe random id. A series is a `Series` over a schedule of the series' own worlds:
`schedule(world_seeds, entrants, players, variants)` with the entrants the caller chose.
With `parallel` > 1 the schedule is cut into that many pieces, round robin, and one worker
thread runs each piece as its own `Series` on the same folder: `Series.run` plays one game
after another, so several Series on disjoint pieces play several games at once, and every
promise of `Series` stays whole (one line per finished game, fsynced before the next game,
no game counted twice, also after a crash).

A series never starts by itself after a restart of the process: the subfolders are found
again, their state is "stopped", and only `continue` puts the workers back. Games already
in `results.jsonl` are skipped by every new `Series`, so nothing is counted twice.

Every wrong input raises `ValueError` with a message in plain words, meant to be shown.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .bots import BOTS
from .series import Series, schedule

__all__ = ["Tournaments"]

_ID_RE = re.compile(r"[a-z0-9]{1,32}")  # a series id: a safe random token, also a folder name
_META = "series.json"
_JOIN_SECONDS = 3.0  # how long stop and delete wait for a worker to come to rest
_MAX_NAME = 100


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class _Entry:
    """One series: its plan, its workers and whether it was stopped on purpose."""

    def __init__(self, series_id: str, meta: dict[str, Any]):
        self.id = series_id
        self.meta = meta
        self.stopped = False
        self.workers: list[dict[str, Any]] = []  # {"thread", "stop", "error"}


class Tournaments:
    """Many series over one folder; `make_runner(spec, settings)` builds each game's runner."""

    def __init__(self, folder: str | Path, make_runner: Callable, scoreboard: Any = None, setup_of: Any = None):
        if not callable(make_runner):
            raise ValueError("make_runner must be callable")
        self.folder = Path(folder)
        self.make_runner = make_runner
        self.scoreboard = scoreboard
        self.setup_of = setup_of
        self._lock = threading.RLock()
        self._entries: dict[str, _Entry] = {}
        self._load()

    # -- loading after a restart ----------------------------------------------------------

    def _load(self) -> None:
        """Find the series subfolders; none of them starts by itself."""
        try:
            names = sorted(p.name for p in self.folder.iterdir() if p.is_dir())
        except OSError:
            return
        for name in names:
            if not _ID_RE.fullmatch(name):
                continue  # not a series folder of ours
            try:
                meta = json.loads((self.folder / name / _META).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # damaged or missing plan: nothing can be done with it
            if not isinstance(meta, dict) or meta.get("id") != name:
                continue
            if not self._plan_ok(meta):
                continue
            entry = _Entry(name, meta)  # state "stopped": no thread was started
            try:
                self._games(entry)
            except (KeyError, TypeError, ValueError):
                continue  # a plan that gives no games cannot run
            self._entries[name] = entry

    @staticmethod
    def _plan_ok(meta: dict[str, Any]) -> bool:
        """Everything `create` writes is there, in its type."""
        return (isinstance(meta.get("entrants"), list) and bool(meta["entrants"])
                and isinstance(meta.get("world_seeds"), list) and bool(meta["world_seeds"])
                and _is_int(meta.get("players")) and meta["players"] >= 2
                and _is_int(meta.get("parallel")) and isinstance(meta.get("compare_talk"), bool)
                and isinstance(meta.get("settings"), dict) and isinstance(meta.get("name"), str))

    # -- creating ---------------------------------------------------------------------------

    def create(self, name: Any, settings: dict, entrants: list, worlds: Any,
               compare_talk: Any = False, parallel: Any = 1) -> str:
        """Validate, plan and start; returns the new series id. ValueError in words on any wrong input."""
        if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME:
            raise ValueError(f"name must be a short non-empty name of at most {_MAX_NAME} characters")
        if not isinstance(settings, dict):
            raise ValueError("settings must be an object")
        players = settings.get("players")
        if not _is_int(players) or not 2 <= players <= 6:
            raise ValueError("settings.players must be a whole number between 2 and 6")
        if not isinstance(entrants, list) or not entrants:
            raise ValueError("entrants must be a non-empty list")
        for index, entrant in enumerate(entrants):
            self._entrant_ok(entrant, index)
        if len(entrants) < players:
            raise ValueError(f"there must be at least {players} entrants, one for each seat")
        if not _is_int(worlds) or not 1 <= worlds <= 50:
            raise ValueError("worlds must be a whole number between 1 and 50")
        if not isinstance(compare_talk, bool):
            raise ValueError("compare_talk must be a bool")
        if not _is_int(parallel) or not 1 <= parallel <= 8:
            raise ValueError("parallel must be a whole number between 1 and 8")
        parallel = min(parallel, len(entrants) * worlds * (2 if compare_talk else 1))

        series_id = self._new_id()
        seeds = [secrets.randbelow(10 ** 9) for _ in range(worlds)]
        meta = {"id": series_id, "name": name.strip(), "settings": dict(settings),
                "players": players, "entrants": entrants, "world_seeds": seeds,
                "compare_talk": compare_talk, "parallel": parallel, "created": time.time()}
        folder = self.folder / series_id
        folder.mkdir(parents=True, exist_ok=True)
        try:
            (folder / _META).write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise ValueError("the series folder could not be written") from None
        with self._lock:
            entry = _Entry(series_id, meta)
            self._entries[series_id] = entry
            self._start_workers(entry)
        return series_id

    @staticmethod
    def _entrant_ok(entrant: Any, index: int) -> None:
        if not isinstance(entrant, dict):
            raise ValueError(f"entrant {index} must be an object")
        name = entrant.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME:
            raise ValueError(f"entrant {index}: name must be a short non-empty name")
        model_id = entrant.get("model_id")
        bot = entrant.get("bot")
        if model_id is not None and bot is not None:
            raise ValueError(f"entrant {index}: an entrant is a model or a bot, not both")
        if model_id is not None:
            if not isinstance(model_id, str) or not model_id:
                raise ValueError(f"entrant {index}: model_id must be a non-empty string")
            effort = entrant.get("effort")
            if effort is not None and (not isinstance(effort, str) or not effort):
                raise ValueError(f"entrant {index}: effort must be a non-empty string or absent")
        elif bot is not None:
            if not isinstance(bot, str) or bot not in BOTS:
                raise ValueError(f"entrant {index}: bot must be one of {', '.join(sorted(BOTS))}")
        else:
            raise ValueError(f"entrant {index}: an entrant needs a model_id or a bot")
        personality = entrant.get("personality")
        if personality is not None and (not isinstance(personality, str) or not personality):
            raise ValueError(f"entrant {index}: personality must be a non-empty string or absent")

    def _new_id(self) -> str:
        for _ in range(100):
            candidate = secrets.token_hex(8)
            with self._lock:
                if candidate not in self._entries:
                    return candidate
        raise ValueError("no free series id")  # cannot happen with 8 hex characters

    # -- the plan ---------------------------------------------------------------------------

    def _games(self, entry: _Entry) -> list[dict]:
        """The schedule with globally unique ids: the series id in front of every game id."""
        meta = entry.meta
        variants = [{}, {"messages_per_turn": 0}] if meta["compare_talk"] else [{}]
        games = schedule(meta["world_seeds"], meta["entrants"], meta["players"], variants)
        for game in games:
            game["id"] = f"{entry.id}-{game['id']}"
        return games

    def _start_workers(self, entry: _Entry) -> None:
        """Cut the schedule over the workers; call with the lock held."""
        games = self._games(entry)
        parallel = max(1, min(int(entry.meta.get("parallel", 1)), len(games)))
        entry.stopped = False
        entry.workers = []
        for piece in range(parallel):
            chunk = games[piece::parallel]
            if not chunk:
                continue
            stop = threading.Event()
            worker = {"thread": None, "stop": stop, "error": None}
            entry.workers.append(worker)
            worker["thread"] = threading.Thread(target=self._worker, args=(entry, chunk, stop, worker),
                                                name=f"series-{entry.id}-{piece}", daemon=True)
            worker["thread"].start()

    def _worker(self, entry: _Entry, chunk: list[dict], stop: threading.Event, worker: dict) -> None:
        try:
            series = Series(self.folder / entry.id, chunk, entry.meta["settings"], self.make_runner,
                            scoreboard=self.scoreboard, setup_of=self.setup_of)
            worker["series"] = series
            series.run(stop=stop)
        except Exception as exc:
            worker["error"] = str(exc) or repr(exc)

    # -- reading ------------------------------------------------------------------------------

    def get(self, series_id: str) -> _Entry:
        with self._lock:
            entry = self._entries.get(series_id)
        if entry is None:
            raise KeyError(series_id)
        return entry

    def list(self) -> list[dict]:
        with self._lock:
            entries = list(self._entries.values())
        out = []
        for entry in entries:
            try:
                out.append({"id": entry.id, "name": entry.meta.get("name", ""), "state": self.state(entry.id)})
            except KeyError:
                pass  # deleted in this moment
        return out

    def state(self, series_id: str) -> str:
        """running, stopped, done or error."""
        entry = self.get(series_id)
        with self._lock:
            workers = list(entry.workers)
            stopped = entry.stopped
        if any(w["thread"] is not None and w["thread"].is_alive() for w in workers):
            return "running"
        if stopped or not workers:
            known = self.progress(series_id)
            if known.get("problem"):
                return "error"
            if known["done"] >= known["total"] > 0:
                return "done"  # finished before the restart, or in the moment of stopping
            return "stopped"  # nothing runs in this process: a restart leaves every series stopped
        if any(w["error"] for w in workers):
            return "error"
        progress = self._progress(workers, len(self._games(entry)))
        if progress["done"] and progress["done"] + len(progress["failed"]) >= progress["total"]:
            return "done"  # when not one game could be played, that is an error
        return "error"  # a worker left while games were still to play

    def _progress(self, workers: list[dict], planned: int) -> dict:
        """`planned` counts from the first moment, before every worker has its share of the games."""
        done = total = 0
        running: list[str] = []
        failed: list[dict] = []
        seen_ids: set = set()
        for worker in workers:
            series = worker.get("series")
            if series is None:
                continue
            try:
                part = series.progress()
            except ValueError as exc:  # the results file is damaged: say so, for this series only
                return {"done": 0, "total": planned, "running": [], "failed": [], "problem": str(exc)}
            done += part["done"]
            total += part["total"]
            for entry in part["failed"]:
                if entry["id"] not in seen_ids:
                    seen_ids.add(entry["id"])
                    failed.append(entry)
            if part["running"]:
                running.append(part["running"])
        return {"done": done, "total": max(total, planned), "running": running, "failed": failed}

    def progress(self, series_id: str) -> dict:
        """{"done", "total", "running": [game ids], "failed": [{"id", "why"}]} over all workers;
        with "problem" in words when the results file is damaged."""
        entry = self.get(series_id)
        workers = list(entry.workers)
        if not workers:  # after a restart nobody works on it yet, but its results are there
            probe = Series(self.folder / series_id, self._games(entry), entry.meta["settings"], self.make_runner)
            workers = [{"series": probe, "thread": None, "error": None}]
        return self._progress(workers, len(self._games(entry)))

    def summary(self, series_id: str) -> dict:
        """The whole picture: one Series over the full plan reads the shared results file."""
        entry = self.get(series_id)
        with self._lock:
            meta = dict(entry.meta)
        probe = Series(self.folder / series_id, self._games(entry), meta["settings"], self.make_runner)
        try:
            return probe.summary()
        except ValueError as exc:  # a damaged results file: an empty picture that says why
            probe._load_results = lambda: ([], None)  # type: ignore[method-assign]
            return {**probe.summary(), "problem": str(exc)}

    def live(self, series_id: str) -> list[str]:
        """The game ids a worker is playing right now."""
        running = self.progress(series_id)["running"]
        return [str(game_id) for game_id in running]

    # -- steering -----------------------------------------------------------------------------

    def stop(self, series_id: str) -> None:
        """Ask the workers to stop and wait for them to come to rest."""
        entry = self.get(series_id)
        with self._lock:
            if self.state(series_id) != "running":
                raise ValueError("this series is not running")
            workers = list(entry.workers)
            entry.stopped = True
            for worker in workers:
                worker["stop"].set()
        self._join(workers)

    def continue_(self, series_id: str) -> None:
        """Put the workers back; games already in results.jsonl are skipped, never counted twice."""
        entry = self.get(series_id)
        with self._lock:
            if self.state(series_id) == "running":
                raise ValueError("this series is already running")
            self._start_workers(entry)

    def delete(self, series_id: str) -> None:
        """Stop first when it runs, then remove the folder."""
        entry = self.get(series_id)
        with self._lock:
            if self.state(series_id) == "running":
                workers = list(entry.workers)
                entry.stopped = True
                for worker in workers:
                    worker["stop"].set()
            else:
                workers = []
            self._entries.pop(series_id, None)
        self._join(workers)
        shutil.rmtree(self.folder / series_id, ignore_errors=True)

    @staticmethod
    def _join(workers: list[dict]) -> None:
        """One deadline for all of them together, however many are stuck."""
        deadline = time.monotonic() + _JOIN_SECONDS
        for worker in workers:
            thread = worker["thread"]
            if thread is not None and thread.is_alive():
                thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def shutdown(self) -> None:
        """Ask every running series to stop; used when the server goes down."""
        with self._lock:
            entries = list(self._entries.values())
        for entry in entries:
            try:
                self.stop(entry.id)
            except (KeyError, ValueError):
                pass
