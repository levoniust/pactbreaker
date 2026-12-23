"""Tests for pactbreaker.series: fair rotations, resumable results, failures, intervals.

engine.py and store.py are written at the same time, so Game and Runner are small fakes
following CONTRACTS.md.  They are used unconditionally: no test is switched off because
another module exists.  Names are only Ann, Bob and Cleo.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from collections import Counter
from types import SimpleNamespace

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from pactbreaker.model import Settings
from pactbreaker.series import Series, schedule

ANN = {"name": "Ann"}
BOB = {"name": "Bob"}
CLEO = {"name": "Cleo"}
ENTRANTS = [ANN, BOB, CLEO]


def _ev(seat: int, etype: str, data: dict) -> dict:
    return {"seat": seat, "type": etype, "data": data}


class PlayerStub:
    def __init__(self, seat: int, rank=None, kept: int = 0, broken: int = 0):
        self.seat = seat
        self.rank = rank
        self.pacts_kept = kept
        self.pacts_broken = broken
        self.alive = True


class FakeGame:
    """State, events and final owner as a finished game leaves them."""

    def __init__(self, seat_count: int, places: dict | None = None, *, kept: dict | None = None,
                 broken: dict | None = None, initial_owner: list | None = None,
                 final_owner: list | None = None, events_extra: list | None = None,
                 include_started: bool = True):
        self.places = {seat: seat + 1 for seat in range(seat_count)} if places is None else dict(places)
        self.events: list[dict] = []
        if include_started:
            self._add(0, "game_started", {"owner": initial_owner if initial_owner is not None
                                          else [seat % seat_count for seat in range(4)]})
        for extra in events_extra or []:
            self._add(extra["seat"], extra["type"], extra["data"])
        winner = next((seat for seat, place in self.places.items() if place == 1), 0)
        ranking = sorted(self.places, key=lambda seat: self.places[seat])
        self._add(winner, "game_over", {"winner": winner, "ranking": ranking})
        self.state = SimpleNamespace(
            players=[PlayerStub(seat, self.places.get(seat), (kept or {}).get(seat, 0),
                                (broken or {}).get(seat, 0)) for seat in range(seat_count)],
            winner=winner,
            owner=final_owner if final_owner is not None else
            (initial_owner if initial_owner is not None else [seat % seat_count for seat in range(4)]),
            pacts=[],
        )

    def _add(self, seat: int, etype: str, data: dict) -> None:
        self.events.append({"no": len(self.events) + 1, "round": 1, "turn_no": 0, "seat": seat,
                            "type": etype, "visible_to": None, "data": data})


class FakeRunner:
    """A Runner that is over as soon as it starts (unless `error`), with a status()."""

    def __init__(self, game: FakeGame, settings=None, *, error: bool = False,
                 seconds: float | None = None, retries: dict | None = None, counted: bool = True):
        self.game = game
        self.settings = settings
        self.counted = counted
        self._state = "running"
        self.stopped = False
        self.started = False
        if seconds is not None:
            self.seconds = seconds
        if retries is not None:  # like the real runner: own numbers for every seat
            self.stats = [{"questions": 5, "retries": retries.get(seat, 0), "seconds": 1.5 * seat} for seat in range(3)]
        self._error = error

    def start(self) -> None:
        self.started = True
        self._state = "error" if self._error else "over"

    def stop(self) -> None:
        self.stopped = True

    def status(self) -> dict:
        return {"state": self._state, "seat": None, "since": 0.0,
                "message": "boom" if self._error else ""}


class BlockingRunner(FakeRunner):
    """Finishes after a delay, unless stop() is called first."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._delay = 0.3

    def start(self) -> None:
        self.started = True

        def finish():
            time.sleep(self._delay)
            if not self.stopped:
                self._state = "over"

        threading.Thread(target=finish, daemon=True).start()


class RecordingScoreboard:
    def __init__(self):
        self.records: list[dict] = []

    def record(self, result: dict) -> None:
        self.records.append(copy.deepcopy(result))


def make_factory(outcomes: dict | None = None, *, calls: list | None = None,
                 fail_ids: set | None = None, error_ids: set | None = None):
    """make_runner(spec, settings): records calls, then builds a fake from outcomes."""

    def make_runner(spec: dict, settings):
        if calls is not None:
            calls.append((copy.deepcopy(spec), settings))
        if fail_ids and spec["id"] in fail_ids:
            raise RuntimeError("factory boom")
        outcome = (outcomes or {}).get(spec["id"])
        if isinstance(outcome, Exception):
            raise outcome
        if callable(outcome):
            return outcome(spec, settings)
        kwargs = dict(outcome or {})
        game = FakeGame(len(spec["seats"]), places=kwargs.get("places"), kept=kwargs.get("kept"),
                        broken=kwargs.get("broken"), initial_owner=kwargs.get("initial_owner"),
                        final_owner=kwargs.get("final_owner"), events_extra=kwargs.get("events_extra"),
                        include_started=kwargs.get("include_started", True))
        return FakeRunner(game, settings, error=bool(error_ids and spec["id"] in error_ids),
                          seconds=kwargs.get("seconds"), retries=kwargs.get("retries"),
                          counted=kwargs.get("counted", True))

    return make_runner


def wait_for(fn, timeout: float = 5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    return fn()


def read_results(folder) -> list[dict]:
    path = folder / "results.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def three_games() -> list[dict]:
    return schedule([1], ENTRANTS, 3, [{}])


# -- schedule ------------------------------------------------------------------------------


def test_schedule_rotates_every_entrant_through_every_seat_on_every_world_and_variant():
    games = schedule([11, 22], ENTRANTS, 3, [{}, {"messages_per_turn": 0}])
    assert len(games) == 2 * 2 * 3
    for seed in (11, 22):
        for variant in ({}, {"messages_per_turn": 0}):
            group = [g for g in games if g["world_seed"] == seed and g["variant"] == variant]
            assert len(group) == 3
            for seat in range(3):
                assert Counter(g["seats"][seat]["name"] for g in group) == Counter(["Ann", "Bob", "Cleo"])
            assert all(len({s["name"] for s in g["seats"]}) == 3 for g in group)


def test_schedule_two_seats_of_three_entrants():
    games = schedule([7], ENTRANTS, 2, [{}])
    assert [[s["name"] for s in g["seats"]] for g in games] == [
        ["Ann", "Bob"], ["Bob", "Cleo"], ["Cleo", "Ann"]]
    assert Counter(g["seats"][0]["name"] for g in games) == Counter(["Ann", "Bob", "Cleo"])
    assert Counter(g["seats"][1]["name"] for g in games) == Counter(["Ann", "Bob", "Cleo"])


def test_schedule_ids_unique_even_with_a_repeated_world_seed():
    games = schedule([5, 5], ENTRANTS, 2, [{}])
    assert len(games) == 6 and len({g["id"] for g in games}) == 6


def test_schedule_does_not_mutate_inputs_and_returns_copies():
    entrants = copy.deepcopy(ENTRANTS)
    variants = [{"messages_per_turn": 0}]
    before = copy.deepcopy((entrants, variants))
    games = schedule([1], entrants, 3, variants)
    assert (entrants, variants) == before
    games[0]["seats"][0]["name"] = "Changed"
    games[0]["variant"]["messages_per_turn"] = 99
    assert entrants[0] == {"name": "Ann"}
    assert games[1]["seats"][2] == {"name": "Ann"}  # Ann's other copy is untouched
    assert variants == [{"messages_per_turn": 0}]


@pytest.mark.parametrize("world_seeds,entrants,players,variants", [
    ([], ENTRANTS, 3, [{}]),
    ([1], [], 3, [{}]),
    ([1], ENTRANTS, 3, []),
    ([1], ENTRANTS, 1, [{}]),
    ([1], ENTRANTS, 4, [{}]),
    ([1.5], ENTRANTS, 3, [{}]),
    ([True], ENTRANTS, 3, [{}]),
    ([1], [{"name": "Ann"}, "Bob"], 2, [{}]),
    ([1], ENTRANTS, 3, [None]),
    ([1], ENTRANTS, "3", [{}]),
])
def test_schedule_rejects_odd_inputs(world_seeds, entrants, players, variants):
    with pytest.raises(ValueError):
        schedule(world_seeds, entrants, players, variants)


@given(names=st.lists(st.sampled_from(["Ann", "Bob", "Cleo"]), min_size=2, max_size=3, unique=True),
       players=st.integers(2, 3))
def test_schedule_fair_for_any_small_entrant_set(names, players):
    assume(players <= len(names))
    games = schedule([1, 2], [{"name": name} for name in names], players,
                     [{}, {"messages_per_turn": 0}])
    assert len(games) == 2 * 2 * len(names)
    for seed in (1, 2):
        for variant in ({}, {"messages_per_turn": 0}):
            group = [g for g in games if g["world_seed"] == seed and g["variant"] == variant]
            for seat in range(players):
                assert Counter(g["seats"][seat]["name"] for g in group) == Counter(names)


# -- running and resuming -------------------------------------------------------------------


def test_run_writes_each_result_before_the_next_game_starts(tmp_path):
    folder = tmp_path / "series"
    games = three_games()
    seen: list[int] = []

    def make_runner(spec, settings):
        if spec["id"] == games[1]["id"]:
            seen.append(len(read_results(folder)))
        if spec["id"] == games[2]["id"]:
            seen.append(len(read_results(folder)))
        return FakeRunner(FakeGame(3), settings)

    Series(folder, games, Settings(), make_runner).run()
    assert seen == [1, 2]
    assert [r["id"] for r in read_results(folder)] == [g["id"] for g in games]


def test_run_max_games_then_restart_loses_and_doubles_nothing(tmp_path):
    games = three_games()
    calls: list = []
    series = Series(tmp_path, games, Settings(), make_factory(calls=calls))
    series.run(max_games=1)
    assert series.progress() == {"done": 1, "total": 3, "running": None, "failed": []}
    series.run(max_games=1)
    assert series.progress()["done"] == 2
    series.run()
    assert series.progress()["done"] == 3
    assert len(calls) == 3
    assert [r["id"] for r in read_results(tmp_path)] == [g["id"] for g in games]


def test_new_instance_skips_done_games_and_scoreboard_is_not_doubled(tmp_path):
    games = three_games()
    board = RecordingScoreboard()
    calls: list = []
    Series(tmp_path, games, Settings(), make_factory(calls=calls), scoreboard=board).run(max_games=1)
    assert len(calls) == 1 and len(board.records) == 1
    calls2: list = []
    Series(tmp_path, games, Settings(), make_factory(calls=calls2), scoreboard=board).run()
    assert calls2 and len(calls) + len(calls2) == 3
    assert len(board.records) == 3
    assert len({r["id"] for r in read_results(tmp_path)}) == 3


def test_stop_set_before_run_does_nothing_then_restart_runs(tmp_path):
    calls: list = []
    series = Series(tmp_path, three_games(), Settings(), make_factory(calls=calls))
    stop = threading.Event()
    stop.set()
    series.run(stop=stop)
    assert calls == [] and series.progress()["done"] == 0
    series.run(stop=threading.Event())
    assert series.progress()["done"] == 3


def test_stop_during_a_game_records_nothing_and_restart_finishes_it_once(tmp_path):
    games = three_games()[:1]

    def make_blocking(spec, settings):
        return BlockingRunner(FakeGame(3), settings)

    series = Series(tmp_path, games, Settings(), make_blocking)
    stop = threading.Event()
    thread = threading.Thread(target=series.run, kwargs={"stop": stop})
    thread.start()
    assert wait_for(lambda: series.progress()["running"] == games[0]["id"])
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    assert read_results(tmp_path) == [] and series.progress()["done"] == 0
    series.run()
    assert series.progress()["done"] == 1
    assert [r["id"] for r in read_results(tmp_path)] == [games[0]["id"]]


def test_truncated_last_line_is_ignored_and_repaired_on_restart(tmp_path):
    games = three_games()
    calls: list = []
    Series(tmp_path, games, Settings(), make_factory(calls=calls)).run(max_games=2)
    path = tmp_path / "results.jsonl"
    data = path.read_bytes()
    path.write_bytes(data[:-7])  # cut the last line off in the middle
    calls2: list = []
    series = Series(tmp_path, games, Settings(), make_factory(calls=calls2))
    assert series.progress()["done"] == 1
    series.run()
    assert [spec["id"] for spec, _ in calls2] == [games[1]["id"], games[2]["id"]]
    records = read_results(tmp_path)  # every line parses again after the repair
    assert [r["id"] for r in records] == [g["id"] for g in games]
    assert series.progress()["done"] == 3


def test_partial_line_appended_by_hand_is_discarded(tmp_path):
    games = three_games()
    Series(tmp_path, games, Settings(), make_factory()).run(max_games=1)
    with open(tmp_path / "results.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"id": "world-1-variant-0-rotation-1", "wor')  # no newline: a crash mid-append
    series = Series(tmp_path, games, Settings(), make_factory())
    assert series.progress()["done"] == 1
    series.run()
    assert len(read_results(tmp_path)) == 3


def test_one_failing_factory_does_not_stop_the_series_and_is_retried(tmp_path):
    games = three_games()
    series = Series(tmp_path, games, Settings(), make_factory(fail_ids={games[1]["id"]}))
    series.run()
    assert series.progress()["done"] == 2
    assert series.progress()["failed"] == [{"id": games[1]["id"], "why": "factory boom"}]
    series.run()  # still failing: no duplicate failure entry, no new results
    assert series.progress()["done"] == 2 and len(series.progress()["failed"]) == 1
    calls: list = []
    Series(tmp_path, games, Settings(), make_factory(calls=calls)).run()
    assert [spec["id"] for spec, _ in calls] == [games[1]["id"]]
    assert series.progress()["done"] == 3


def test_runner_error_status_is_a_failure_and_the_series_goes_on(tmp_path):
    games = three_games()
    series = Series(tmp_path, games, Settings(), make_factory(error_ids={games[1]["id"]}))
    series.run()
    assert series.progress()["done"] == 2
    assert series.progress()["failed"][0]["id"] == games[1]["id"]
    assert "boom" in series.progress()["failed"][0]["why"]


def test_invalid_variant_fails_one_game_only(tmp_path):
    good = {"id": "good-1", "world_seed": 1, "seats": [ANN, BOB], "variant": {}}
    bad = {"id": "bad", "world_seed": 1, "seats": [ANN, BOB], "variant": {"no_such_setting": 1}}
    good2 = {"id": "good-2", "world_seed": 1, "seats": [BOB, ANN], "variant": {}}
    calls: list = []
    series = Series(tmp_path, [good, bad, good2], Settings(), make_factory(calls=calls))
    series.run()
    assert series.progress()["done"] == 2
    assert series.progress()["failed"][0]["id"] == "bad"
    assert [spec["id"] for spec, _ in calls] == ["good-1", "good-2"]


def test_variant_settings_are_applied_and_the_base_is_not_changed(tmp_path):
    games = schedule([1], ENTRANTS, 3, [{}, {"messages_per_turn": 0}])
    settings_seen: list[int] = []
    Series(tmp_path, games, Settings(), lambda spec, s: settings_seen.append(s.messages_per_turn)
           or FakeRunner(FakeGame(3), s)).run()
    assert settings_seen == [6, 6, 6, 0, 0, 0]


def test_spec_without_id_or_variant_gets_defaults(tmp_path):
    games = [{"world_seed": 9, "seats": [ANN, BOB]}]
    series = Series(tmp_path, games, Settings(), make_factory())
    series.run()
    record = read_results(tmp_path)[0]
    assert record["id"] == "game-0" and record["variant"] == {}
    assert series.progress()["done"] == 1


def test_run_rejects_negative_max_games_and_bad_make_runner(tmp_path):
    with pytest.raises(ValueError):
        Series(tmp_path, three_games(), Settings(), None)
    with pytest.raises(ValueError):
        Series(tmp_path, three_games(), Settings(), make_factory()).run(max_games=-1)


def test_nested_folder_is_created(tmp_path):
    folder = tmp_path / "deep" / "series"
    Series(folder, three_games()[:1], Settings(), make_factory()).run()
    assert len(read_results(folder)) == 1


# -- summary ---------------------------------------------------------------------------------


def _games_with_places(places_by_id: dict, variant: dict | None = None) -> list[dict]:
    return [{"id": game_id, "world_seed": 1, "seats": copy.deepcopy(ENTRANTS),
             "variant": dict(variant or {})} for game_id in places_by_id]


def test_summary_before_any_run_seeds_zero_stats(tmp_path):
    summary = Series(tmp_path, three_games(), Settings(), make_factory()).summary()
    assert summary["done"] == 0 and summary["entrants"]["Ann"]["games"] == 0
    assert summary["entrants"]["Ann"]["mean_place"] is None
    assert summary["differences"] == {"entrants": [], "variants": []}


def test_summary_hand_computed_means_and_paired_95_percent_interval(tmp_path):
    # Ann: 1,1,2,1  Bob: 2,3,1,2  Cleo: 3,2,3,3.  Ann-Bob diffs: -1,-2,1,-1
    # mean -0.75; sample variance 4.75/3; SE = sqrt(4.75/3)/2 = 0.629152...;
    # 95% interval: -0.75 +/- 1.96*0.629152 = [-1.98314, 0.48314] (worked out by hand).
    places = {"g1": {0: 1, 1: 2, 2: 3}, "g2": {0: 1, 1: 3, 2: 2},
              "g3": {0: 2, 1: 1, 2: 3}, "g4": {0: 1, 1: 2, 2: 3}}
    games = _games_with_places(places)
    outcomes = {game_id: {"places": p} for game_id, p in places.items()}
    Series(tmp_path, games, Settings(), make_factory(outcomes)).run()
    summary = Series(tmp_path, games, Settings(), make_factory()).summary()
    assert summary["entrants"]["Ann"]["mean_place"] == pytest.approx(1.25)
    assert summary["entrants"]["Ann"]["wins"] == 3
    assert summary["entrants"]["Bob"]["mean_place"] == pytest.approx(2.0)
    assert summary["entrants"]["Cleo"]["mean_place"] == pytest.approx(2.75)
    assert summary["entrants"]["Cleo"]["wins"] == 0
    diff = next(d for d in summary["differences"]["entrants"] if (d["a"], d["b"]) == ("Ann", "Bob"))
    assert diff["games"] == 4
    assert diff["mean_diff"] == pytest.approx(-0.75)
    assert diff["interval"] == pytest.approx([-2.75196, 1.25196], abs=1e-4)  # t for 3 degrees: 3.182
    assert diff["winner"] is None and diff["insufficient"] is True
    assert "too few games" in diff["note"]


def test_difference_names_a_winner_only_when_the_interval_excludes_zero(tmp_path):
    games = _games_with_places({f"g{i}": {0: 1, 1: 2, 2: 3} for i in range(10)})
    Series(tmp_path, games, Settings(), make_factory()).run()
    diff = next(d for d in Series(tmp_path, games, Settings(), make_factory())
                .summary()["differences"]["entrants"] if (d["a"], d["b"]) == ("Ann", "Bob"))
    assert diff["interval"] == pytest.approx([-1.0, -1.0])
    assert diff["winner"] == "Ann" and diff["insufficient"] is False


def _talking_series(tmp_path, count):
    """Ann finishes first when there is talk and third without; Bob the other way round; Cleo is always second."""
    talk = {f"a{i}": {0: 1, 1: 3, 2: 2} for i in range(count)}
    silent = {f"b{i}": {0: 3, 1: 1, 2: 2} for i in range(count)}
    games = _games_with_places(talk, {}) + _games_with_places(silent, {"messages_per_turn": 0})
    outcomes = {game_id: {"places": places} for game_id, places in {**talk, **silent}.items()}
    Series(tmp_path, games, Settings(), make_factory(outcomes)).run()
    rows = Series(tmp_path, games, Settings(), make_factory()).summary()["differences"]["variants"]
    return {row["entrant"]: row for row in rows}


def test_variants_are_compared_for_each_entrant(tmp_path):
    rows = _talking_series(tmp_path, 10)
    silent = '{"messages_per_turn": 0}'
    assert {rows["Ann"]["a"], rows["Ann"]["b"]} == {"{}", silent}
    assert rows["Ann"]["games"] == 10 and abs(rows["Ann"]["mean_diff"]) == 2
    assert rows["Ann"]["winner"] == "{}" and rows["Bob"]["winner"] == silent
    assert rows["Cleo"]["winner"] is None and "no clear winner" in rows["Cleo"]["note"]


def test_variants_with_too_few_games_name_nobody(tmp_path):
    row = _talking_series(tmp_path, 9)["Ann"]
    assert row["insufficient"] is True and row["winner"] is None and "too few games" in row["note"]


def test_a_game_without_ranking_or_with_a_broken_status_is_a_failure(tmp_path):
    games = [{"id": "x", "world_seed": 1, "seats": copy.deepcopy(ENTRANTS), "variant": {}}]
    game = FakeGame(3)
    game.events[:] = [e for e in game.events if e["type"] != "game_over"]
    game.state.winner = None
    for player in game.state.players:
        player.rank = None

    class BrokenStatus(FakeRunner):
        def status(self):
            raise RuntimeError("no idea")

    for runner in (FakeRunner, BrokenStatus):
        series = Series(tmp_path / runner.__name__, games, Settings(), lambda spec, settings: runner(game, settings))
        series.run()
        assert series.progress()["done"] == 0 and [f["id"] for f in series.progress()["failed"]] == ["x"]


def test_real_bot_games_from_schedule_to_summary(tmp_path):
    from pactbreaker import settings as settings_module, worldgen
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.runner import Runner

    base = settings_module.make("standard", players=2, territories=12, regions=3)
    entrants = [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "random"}]

    def make_runner(spec, settings):
        world = worldgen.generate(settings, worldgen.encode(settings, spec["world_seed"]))
        game = Game.new(settings, world, SecretDice.fresh(), [e["name"] for e in spec["seats"]])
        return Runner(game, [{"kind": "bot", **e} for e in spec["seats"]], None, None)

    games = schedule([1, 2, 3], entrants, 2, [{}, {"messages_per_turn": 0, "pacts": False}])
    series = Series(tmp_path, games, base, make_runner)
    series.run()
    assert series.progress()["done"] == 12 and series.progress()["failed"] == []
    rows = series.summary()["differences"]["variants"]
    assert {row["entrant"]: row["games"] for row in rows} == {"Ann": 6, "Bob": 6}


def test_summary_counts_pacts_fallbacks_retries_and_seconds(tmp_path):
    games = _games_with_places({"g1": {0: 1, 1: 2, 2: 3}})
    outcomes = {"g1": {
        "kept": {0: 2, 1: 1, 2: 0}, "broken": {0: 0, 1: 1, 2: 2},
        "retries": {0: 2, 1: 1}, "seconds": 10.0,
        "events_extra": [
            _ev(0, "offer", {"from": 0, "to": 1}), _ev(0, "offer", {"from": 1, "to": 0}),
            _ev(2, "fallback", {"seat": 2, "reason": "test"}),
        ]}}
    Series(tmp_path, games, Settings(), make_factory(outcomes)).run()
    summary = Series(tmp_path, games, Settings(), make_factory()).summary()
    ann, bob, cleo = (summary["entrants"][name] for name in ("Ann", "Bob", "Cleo"))
    assert (ann["pacts_offered"], ann["pacts_kept"], ann["pacts_broken"], ann["retries"]) == (1, 2, 0, 2)
    assert (bob["pacts_offered"], bob["pacts_kept"], bob["pacts_broken"], bob["retries"]) == (1, 1, 1, 1)
    assert (cleo["fallbacks"], cleo["pacts_broken"], cleo["seconds"]) == (1, 2, 3.0)
    assert ann["seconds"] == 0.0  # own thinking time, not the 10 seconds of the whole game


def test_land_over_time_is_the_mean_owned_count_per_event_sample(tmp_path):
    # Samples: initial 2,1,1; Bob takes territory 0: 1,2,1; takes territory 2: 1,3,0;
    # game_over samples the same board again. Means: Ann 5/4, Bob 9/4, Cleo 1/2 (by hand).
    games = _games_with_places({"g1": {0: 2, 1: 1, 2: 3}})
    outcomes = {"g1": {
        "initial_owner": [0, 1, 2, 0], "final_owner": [1, 1, 1, 0],
        "events_extra": [_ev(1, "conquered", {"from": 1, "to": 0}),
                         _ev(1, "conquered", {"from": 1, "to": 2})]}}
    Series(tmp_path, games, Settings(), make_factory(outcomes)).run()
    entrants = Series(tmp_path, games, Settings(), make_factory()).summary()["entrants"]
    assert entrants["Ann"]["land_over_time"] == pytest.approx(1.25)
    assert entrants["Bob"]["land_over_time"] == pytest.approx(2.25)
    assert entrants["Cleo"]["land_over_time"] == pytest.approx(0.5)


def test_land_over_time_without_game_started_uses_the_final_owner(tmp_path):
    games = _games_with_places({"g1": {0: 1, 1: 2, 2: 3}})
    outcomes = {"g1": {"include_started": False, "final_owner": [0, 0, 1, 2]}}
    Series(tmp_path, games, Settings(), make_factory(outcomes)).run()
    entrants = Series(tmp_path, games, Settings(), make_factory()).summary()["entrants"]
    assert (entrants["Ann"]["land_over_time"], entrants["Bob"]["land_over_time"],
            entrants["Cleo"]["land_over_time"]) == (2.0, 1.0, 1.0)


def test_scoreboard_gets_one_ranking_per_finished_game(tmp_path):
    board = RecordingScoreboard()
    Series(tmp_path, three_games(), Settings(), make_factory(), scoreboard=board).run()
    assert len(board.records) == 3
    # First rotation seats Ann, Bob, Cleo; FakeGame gives seat i place i+1.
    assert board.records[0]["ranking"] == [["Ann"], ["Bob"], ["Cleo"]]
    assert all(record["counted"] is True for record in board.records)


def test_grouped_tie_ranking_keeps_both_places(tmp_path):
    game = FakeGame(3, places={0: 2, 1: 1, 2: 2})
    game.events[-1]["data"]["ranking"] = [[1], [0, 2]]  # Bob first, Ann and Cleo tied
    games = [{"id": "t1", "world_seed": 1, "seats": copy.deepcopy(ENTRANTS), "variant": {}}]
    Series(tmp_path, games, Settings(), lambda spec, settings: FakeRunner(game, settings)).run()
    record = read_results(tmp_path)[0]
    assert record["ranking"] == [[1], [0, 2]] and record["winner"] == 1
    entrants = Series(tmp_path, games, Settings(), make_factory()).summary()["entrants"]
    assert entrants["Bob"]["wins"] == 1 and entrants["Ann"]["mean_place"] == 2.0


def test_runner_without_status_is_treated_as_finished(tmp_path):
    class NoStatusRunner:
        def __init__(self, game):
            self.game, self.counted = game, True

        def start(self):
            pass

        def stop(self):
            pass

    games = [{"id": "n1", "world_seed": 1, "seats": [ANN, BOB], "variant": {}}]
    Series(tmp_path, games, Settings(),
           lambda spec, settings: NoStatusRunner(FakeGame(2))).run()
    assert Series(tmp_path, games, Settings(), make_factory()).progress()["done"] == 1


def test_corrupt_middle_line_is_a_clear_error(tmp_path):
    games = [{"id": "a", "world_seed": 1, "seats": [ANN, BOB], "variant": {}},
             {"id": "b", "world_seed": 1, "seats": [ANN, BOB], "variant": {}}]
    Series(tmp_path, games, Settings(), make_factory()).run()
    lines = (tmp_path / "results.jsonl").read_text(encoding="utf-8").splitlines()
    (tmp_path / "results.jsonl").write_text("\n".join([lines[0], "GARBAGE", lines[1]]) + "\n",
                                            encoding="utf-8")
    with pytest.raises(ValueError, match="corrupt results\\.jsonl line 2"):
        Series(tmp_path, games, Settings(), make_factory()).progress()


def test_summary_reads_a_minimal_record_without_per_seat(tmp_path):
    games = [{"id": "m1", "world_seed": 1, "seats": [ANN, BOB], "variant": {}}]
    (tmp_path / "results.jsonl").write_text(json.dumps(
        {"id": "m1", "world_seed": 1, "seats": [ANN, BOB], "variant": {},
         "places": {"0": 1, "1": 2}, "seconds": 3.0}) + "\n", encoding="utf-8")
    ann = Series(tmp_path, games, Settings(), make_factory()).summary()["entrants"]["Ann"]
    assert ann["games"] == 1 and ann["wins"] == 1 and ann["seconds"] == 3.0


def test_max_games_zero_and_a_non_dict_game_entry(tmp_path):
    games = [{"id": "x", "world_seed": 1, "seats": [ANN, BOB], "variant": {}}]
    series = Series(tmp_path, games, Settings(), make_factory())
    series.run(max_games=0)
    assert series.progress()["done"] == 0
    odd = Series(tmp_path, ["nonsense", games[0]], Settings(), make_factory())
    odd.run()
    assert odd.progress()["done"] == 1
    assert odd.progress()["failed"] == [{"id": "game-0", "why": "game spec must be a dict"}]


def test_uncounted_runner_reaches_the_scoreboard_as_uncounted(tmp_path):
    board = RecordingScoreboard()
    games = _games_with_places({"g1": {0: 1, 1: 2, 2: 3}})
    Series(tmp_path, games, Settings(), make_factory({"g1": {"counted": False}}),
           scoreboard=board).run()
    assert len(board.records) == 1 and board.records[0]["counted"] is False
