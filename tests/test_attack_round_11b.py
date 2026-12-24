"""Eleventh attack round, part b: the path of a long game, the save rollback, the shared results
folder and the tournament states the last two commits touched.

Every test here drives the real code (engine, runner, store, series, tournament) and is expected
to PASS on this copy: they pin down behaviour that held, and the one bug that was confirmed is
described in docs/ATTACK-REVIEW-11.md instead of being tested (it is already fixed on main, and
reproducing it here would run a game that never ends). No test touches the network; the long game
uses an in-memory store and finishes by conquest well inside the time budget.
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

import pytest

from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Settings
from pactbreaker.runner import Runner, SaveFailed
from pactbreaker.series import Series
from pactbreaker.store import Store
from pactbreaker.tournament import Tournaments
from pactbreaker.views import events_for, own_events
from pactbreaker.worldgen import generate


def wait_for(fn, timeout: float = 4.0):
    """Poll fn() until it is truthy or the timeout passes; return the last value."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    return fn()


def long_settings() -> Settings:
    """Six players on a 24-land map, no talk, round limit far away so conquest ends the game.

    Black Death and the Final Plague stay ON: with them off and a round limit, a tie at the limit
    never ends (the bug described in the review doc), so this configuration must not use that.
    """
    return Settings(players=6, territories=24, regions=6, messages_per_turn=0,
                    public_messages_per_turn=0, pacts=False, win_mode="round_limit", round_limit=100)


# -- subject 3: the path of a long game ---------------------------------------------------


def test_long_bot_game_stays_correct_and_quick():
    """A six-bot game to the end: thousands of events, a save that verifies and reloads, and a
    per-seat view that renumbers cleanly -- all inside the time budget."""
    settings = long_settings()
    world = generate(settings, None)
    dice = SecretDice.fresh()
    game = Game.new(settings, world, dice, [f"P{i}" for i in range(6)])
    store = Store(":memory:")
    gid = store.create(game, dice, {"who": "test"})
    published: list[str] = []
    seats = [{"kind": "bot", "name": f"P{i}", "bot": b}
             for i, b in enumerate(["greedy", "random", "defender", "opportunist", "defender", "faker"])]
    runner = Runner(game, seats, store, gid,
                    publish=lambda kind, data: published.append(kind) if kind == "event" else None)
    baseline = len(game.events)  # game_started and the first placements are made before the runner exists
    started = time.monotonic()
    runner.start()
    try:
        done = wait_for(lambda: runner.status()["state"] in ("over", "error", "stopped"))
    finally:
        runner.stop()
    elapsed = time.monotonic() - started

    assert done, "the game never finished"
    assert runner.status()["state"] == "over"
    assert len(game.events) >= 1000, f"expected a long game, got {len(game.events)} events"
    assert game.state.round >= 10
    assert elapsed < 5.0, f"the long game took {elapsed:.2f}s"
    assert len(published) == len(game.events) - baseline  # every event made during play went out

    # the save verifies and reloads to the same game
    loaded, meta = store.load(gid)
    assert meta == {"who": "test"}
    assert len(loaded.events) == len(game.events)
    assert loaded.state.phase == game.state.phase
    assert loaded.state.round == game.state.round

    # every seat sees a clean 1..n numbering; an outsider (a bool seat) sees only the public events
    for seat in range(6):
        own = own_events(game.events, seat)
        assert [e["no"] for e in own] == list(range(1, len(own) + 1))
        assert len(own) <= len(game.events)
    public = events_for(game.events, True)  # bool seat -> outsider
    assert all(e.get("visible_to") is None for e in public)
    assert len(public) <= len(events_for(game.events, None))  # a spectator sees at least those


# -- subject 3: a failed save puts the game back exactly ---------------------------------


class RebindGame:
    """A game double that keeps the engine's contract: state and events are replaced, never mutated
    in place, so checkpoint()/restore() by reference rolls a failed save back exactly."""

    def __init__(self) -> None:
        self.state: dict = {"round": 1}
        self.events: list[dict] = [{"no": 1, "type": "game_started"}]

    def act(self, seat: int, action: dict) -> list[dict]:
        self.events = self.events + [{"no": len(self.events) + 1, "type": "move", "seat": seat}]
        self.state = {"round": self.state["round"] + 1}
        return self.events[-1:]

    def checkpoint(self):
        return (self.state, self.events, None)

    def restore(self, mark) -> None:
        self.state, self.events, _ = mark


class FailOnceStore:
    """Refuses the first append (a full disk), then works."""

    def __init__(self) -> None:
        self.calls = 0
        self.saved = 0

    def append(self, game_id, game, events) -> None:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("disk full")
        self.saved += 1


def test_failed_save_rolls_the_game_back_and_the_retry_lands():
    """_commit is one step: a store that refuses leaves memory exactly as it was and raises
    SaveFailed; the same action committed again is saved."""
    game = RebindGame()
    store = FailOnceStore()
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}],
                    store, "g1")
    events_before = list(game.events)
    state_before = dict(game.state)

    with pytest.raises(SaveFailed):
        runner._commit(lambda: game.act(0, {"type": "move"}))
    assert game.events == events_before  # the new events are gone
    assert game.state == state_before  # and the state is back
    assert store.saved == 0  # nothing unsaved was published

    runner._commit(lambda: game.act(0, {"type": "move"}))
    assert len(game.events) == len(events_before) + 1
    assert store.saved == 1


# -- subject 1: the shared results folder and the tournament states ----------------------


def test_two_workers_on_one_folder_keep_every_finished_game():
    """The per-folder lock serialises appends from two Series over the same file, so no finished
    game is cut away by the other's truncate (round 10 finding 4, now fixed)."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "shared"
        games = [{"id": f"g{i}", "seats": [{"name": "A"}, {"name": "B"}]} for i in range(40)]
        make = lambda: Series(folder, games, {"players": 2}, lambda spec, settings: None)
        first, second = make(), make()

        def append(series, ids):
            for i in ids:
                series._append_result({"id": i, "seats": [{"name": "A"}, {"name": "B"}], "places": [1, 2]})

        threads = [threading.Thread(target=append, args=(first, range(0, 40, 2))),
                   threading.Thread(target=append, args=(second, range(1, 40, 2)))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        lines = (folder / "results.jsonl").read_text(encoding="utf-8").splitlines()
        got = sorted(json.loads(line)["id"] for line in lines)
        assert got == list(range(40))  # every game, once each


def _write_plan(folder: Path, **overrides) -> None:
    meta = {"id": folder.name, "name": "n", "settings": {"players": 2}, "players": 2,
            "entrants": [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "random"}],
            "world_seeds": [1], "compare_talk": False, "parallel": 1}
    meta.update(overrides)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "series.json").write_text(json.dumps(meta), encoding="utf-8")


def _boom(spec, settings):
    raise RuntimeError("boom")


def test_a_series_where_no_game_can_be_played_reports_error():
    """Every game fails to start: done stays 0, so the state is error, not done (the last commit
    made 'done' require at least one finished game)."""
    with tempfile.TemporaryDirectory() as tmp:
        tour = Tournaments(Path(tmp), _boom)
        sid = tour.create("s", {"players": 2},
                          [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "random"}], 1)
        state = wait_for(lambda: tour.state(sid) if tour.state(sid) in ("error", "done", "stopped") else None)
        assert state == "error"
        progress = tour.progress(sid)
        assert progress["done"] == 0
        assert len(progress["failed"]) == 2


def test_a_damaged_results_file_is_reported_only_for_that_series():
    """A corrupt line that is not the last one is a clear error for that series; the list still
    comes back, and a truncated last line (a crash mid-append) is tolerated."""
    with tempfile.TemporaryDirectory() as tmp:
        parent = Path(tmp)
        bad = parent / "bad"
        _write_plan(bad)
        (bad / "results.jsonl").write_text("{corrupt\n{corrupt\n", encoding="utf-8")
        tour = Tournaments(parent, _boom)
        assert [(e["id"], e["state"]) for e in tour.list()] == [("bad", "error")]

        ok = parent / "ok"
        _write_plan(ok)
        (ok / "results.jsonl").write_text("{truncated\n", encoding="utf-8")  # one bad LAST line
        tour2 = Tournaments(parent, _boom)
        assert [(e["id"], e["state"]) for e in tour2.list()] == [("bad", "error"), ("ok", "stopped")]


def test_unplayable_plans_are_skipped_on_load():
    """A plan with the wrong types (players as a string, a non-int world seed) is dropped at load
    instead of loading and raising on every read (round 10 finding 6, now fixed)."""
    with tempfile.TemporaryDirectory() as tmp:
        parent = Path(tmp)
        _write_plan(parent / "strplayers", players="2")
        _write_plan(parent / "badseed", world_seeds=["x"])
        tour = Tournaments(parent, _boom)
        assert tour.list() == []