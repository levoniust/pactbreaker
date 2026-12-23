"""Tests for pactbreaker.tune: statistics on made-up games, failures, fairness, real mixed maps.

The real engine, worldgen, simulate and bots are used only in the small integration tests at the
end; everything else injects a fake `play` (or patches `tune.play_game`, so a process pool sees the
same fake after forking) and knows the true answer.
"""

from __future__ import annotations

import json
import math
import os
import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

import pactbreaker.tune as tune
from pactbreaker.model import Settings
from pactbreaker.tune import fair, final_plague_table, measure, play_game


def fair_play(settings, bots, seed):
    """A fair coin per seat: seeds 1..20000 give each of 4 seats exactly 5000 wins."""
    n = settings.players
    return {
        "winner": seed % n,
        "rounds": 10 + seed % 5,
        "start_area": seed % n,
        "plague_ended": seed % 3 == 0,
        "first_elimination_round": 5 + seed % 4,
        "order": list(range(n)),
    }


def recording_play(calls):
    def play(settings, bots, seed):
        calls.append((seed, list(bots), settings))
        return fair_play(settings, bots, seed)

    return play


# -- statistics on made-up games ---------------------------------------------------------------


def test_fair_coin_called_fair_over_20000():
    result = measure(Settings(), ["greedy"] * 4, 20000, play=fair_play)
    assert result["games"] == result["attempted"] == 20000
    assert result["failed"] == []
    assert result["win_by_turn_position"] == pytest.approx([0.25] * 4)
    assert result["win_by_turn_position_wins"] == [5000] * 4
    assert all(lo <= 0.25 <= hi and hi - lo < 0.02 for lo, hi in result["win_by_turn_position_ci95"])
    ok, why = fair(result)
    assert ok, why


def test_seat_with_30_percent_found_over_20000():
    def biased(settings, bots, seed):
        rng = random.Random(seed)
        winner = 0 if rng.random() < 0.30 else 1 + rng.randrange(settings.players - 1)
        return {"winner": winner, "rounds": 12, "start_area": winner}

    result = measure(Settings(), ["a", "b", "c", "d"], 20000, play=biased)
    assert 0.28 < result["win_by_turn_position"][0] < 0.32
    ok, why = fair(result)
    assert not ok and "win_by_turn_position[0]" in why


def test_rounds_percentiles_first_elimination_and_plague_hand_computed():
    def play(settings, bots, seed):
        return {
            "winner": 0,
            "rounds": {1: 10, 2: 20, 3: 30, 4: 40}[seed],
            "start_area": 0,
            "plague_ended": seed <= 2,
            "first_elimination_round": {1: None, 2: 5, 3: 7, 4: 9}[seed],
        }

    result = measure(Settings(), ["greedy"] * 4, 4, play=play)
    assert result["rounds"] == {"p25": 17.5, "p50": 25.0, "p75": 32.5, "p90": 37.0, "max": 40}
    assert result["first_elimination_round"] == 7.0
    assert result["plague_ended"] == pytest.approx(0.5)
    assert result["plague_ended_ci95"][0] < 0.5 < result["plague_ended_ci95"][1]


def test_bots_rotate_one_step_per_game():
    calls = []
    measure(Settings(), ["a", "b", "c", "d"], 5, first_seed=11, play=recording_play(calls))
    assert [seed for seed, _, _ in calls] == [11, 12, 13, 14, 15]
    assert [bots for _, bots, _ in calls] == [
        ["a", "b", "c", "d"], ["b", "c", "d", "a"], ["c", "d", "a", "b"],
        ["d", "a", "b", "c"], ["a", "b", "c", "d"],
    ]


def test_one_failing_game_is_reported_with_its_seed_and_does_not_stop_the_rest():
    def play(settings, bots, seed):
        if seed == 3:
            raise RuntimeError("boom")
        if seed == 5:
            return {"winner": 99, "rounds": 10}  # unusable result, not an exception
        return fair_play(settings, bots, seed)

    result = measure(Settings(), ["greedy"] * 4, 6, play=play)
    assert result["games"] == 4 and result["attempted"] == 6
    assert [f["seed"] for f in result["failed"]] == [3, 5]
    assert "boom" in result["failed"][0]["why"]
    assert sum(result["win_by_turn_position_wins"]) == 4  # denominator is the successes only


def test_all_games_failing_gives_empty_stats_not_an_exception():
    def play(settings, bots, seed):
        raise ValueError("nope")

    result = measure(Settings(), ["greedy"] * 4, 3, play=play)
    assert result["games"] == 0 and len(result["failed"]) == 3
    assert result["win_by_turn_position"] == [0.0] * 4
    assert result["rounds"] == {"p25": None, "p50": None, "p75": None, "p90": None, "max": None}
    assert result["first_elimination_round"] is None and result["plague_ended"] == 0.0
    ok, why = fair(result)
    assert not ok and why


def test_turn_position_derived_from_order_and_start_area_labels():
    def play(settings, bots, seed):
        return {"winner": 3, "rounds": 8, "order": [3, 2, 1, 0],  # seat 3 goes first
                "start_area": "north" if seed % 2 else "south"}

    result = measure(Settings(), ["greedy"] * 4, 4, play=play)
    assert result["win_by_turn_position_wins"] == [4, 0, 0, 0]
    assert result["start_areas"] == ["north", "south"]
    assert result["win_by_start_area"] == pytest.approx([0.5, 0.5])


def test_duplicate_bot_names_aggregate_in_win_by_bot():
    result = measure(Settings(), ["greedy", "greedy", "defender", "defender"], 8, play=fair_play)
    assert set(result["win_by_bot"]) == {"greedy", "defender"}
    assert sum(result["win_by_bot"].values()) == pytest.approx(1.0)


def test_measure_is_deterministic_and_json_serializable():
    first = measure(Settings(), ["a", "b", "c", "d"], 40, play=fair_play)
    second = measure(Settings(), ["a", "b", "c", "d"], 40, play=fair_play)
    assert first == second
    json.dumps(first)


@pytest.mark.parametrize("games", [0, -1, 1.5, True, "10", None])
def test_measure_rejects_bad_games(games):
    with pytest.raises(ValueError):
        measure(Settings(), ["greedy"] * 4, games, play=fair_play)


@pytest.mark.parametrize("bots", ["greedy", [], ["greedy"] * 3, ["greedy"] * 5, ["greedy", ""], [1, 2, 3, 4]])
def test_measure_rejects_bad_bots(bots):
    with pytest.raises(ValueError):
        measure(Settings(), bots, 4, play=fair_play)


@pytest.mark.parametrize("kwargs", [{"first_seed": "1"}, {"first_seed": 1.5},
                                    {"processes": 0}, {"processes": -1}, {"processes": 2.5},
                                    {"play": 42}])
def test_measure_rejects_bad_first_seed_processes_and_play(kwargs):
    with pytest.raises(ValueError):
        measure(Settings(), ["greedy"] * 4, 4,
                play=kwargs.get("play", fair_play),
                **{k: v for k, v in kwargs.items() if k != "play"})


def test_measure_rejects_one_player_settings():
    with pytest.raises(ValueError):
        measure(Settings(players=1), ["greedy"], 4, play=fair_play)


def test_processes_never_more_than_half_the_cores_or_8(monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 20)
    assert measure(Settings(), ["greedy"] * 4, 2, play=fair_play)["processes"] == 6
    assert measure(Settings(), ["greedy"] * 4, 2, processes=100, play=fair_play)["processes"] == 6
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert measure(Settings(), ["greedy"] * 4, 2, play=fair_play)["processes"] == 1
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert measure(Settings(), ["greedy"] * 4, 2, play=fair_play)["processes"] == 1


def test_pool_result_matches_sequential():
    # Windows multiprocessing has no fork: a monkeypatched tune.play_game never reaches the
    # spawned workers (each re-imports tune and runs the real one), so a patch cannot be used to
    # drive a pool there. The pool is checked with the real, deterministic play_game and real bot
    # names instead -- nothing is patched across a process boundary, so this holds on every OS.
    settings = Settings(players=4, territories=12, shape="mixed")
    bots = ["greedy", "defender", "greedy", "defender"]
    seq = measure(settings, bots, 8, processes=1)
    par = measure(settings, bots, 8, processes=2)
    seq = {k: v for k, v in seq.items() if k != "processes"}
    par = {k: v for k, v in par.items() if k != "processes"}
    assert seq == par and par["games"] == 8


def test_wilson_interval_contains_the_share():
    assert tune._wilson(0, 10)[0] == 0.0 and tune._wilson(0, 10)[1][0] == 0.0
    share, ci = tune._wilson(5, 10)
    assert share == 0.5 and ci[0] < 0.5 < ci[1]
    assert tune._wilson(10, 10)[1][1] == 1.0
    assert tune._wilson(0, 0) == (0.0, [0.0, 1.0])


@given(st.integers(0, 200), st.integers(1, 200))
def test_wilson_interval_is_inside_unit_and_contains_share(n: int, wins: int):
    wins = min(wins, n)
    share, (lo, hi) = tune._wilson(wins, n)
    assert 0.0 <= lo <= share <= hi <= 1.0


@given(st.lists(st.integers(1, 100), min_size=1, max_size=12))
def test_percentile_is_between_min_and_max_and_monotonic(values):
    ordered = sorted(values)
    p25, p50, p75, p90 = (tune._percentile(ordered, p) for p in (25, 50, 75, 90))
    assert ordered[0] <= p25 <= p50 <= p75 <= p90 <= ordered[-1]


# -- fair() --------------------------------------------------------------------------------------


def _hand_result(**changes):
    result = {
        "games": 20000, "players": 4, "bots": ["a", "b", "c", "d"],
        "win_by_turn_position": [0.25] * 4,
        "win_by_start_area": [0.25] * 4,
        "win_by_bot": {"a": 0.25, "b": 0.25, "c": 0.25, "d": 0.25},
    }
    result.update(changes)
    return result


def test_fair_accepts_exact_shares_and_rejects_tight_tolerance():
    assert fair(_hand_result())[0]  # exact shares are fair at any tolerance
    assert fair(_hand_result(win_by_turn_position=[0.26, 0.25, 0.25, 0.24]))[0]
    assert not fair(_hand_result(win_by_turn_position=[0.27, 0.25, 0.25, 0.23]), tolerance=0.01)[0]


def test_fair_needs_enough_games_to_tell():
    ok, why = fair(_hand_result(games=100))
    assert not ok and "only 100 games" in why and "1801" in why


def test_fair_rejects_a_share_outside_the_band():
    ok, why = fair(_hand_result(win_by_bot={"a": 0.30, "b": 0.23, "c": 0.24, "d": 0.23}))
    assert not ok and "win_by_bot" in why


def test_fair_expects_twice_as_much_from_a_bot_in_two_seats():
    result = _hand_result(bots=["greedy", "greedy", "defender", "defender"],
                          win_by_bot={"greedy": 0.5, "defender": 0.5})
    assert fair(result)[0]


def test_fair_checks_intervals_inside_entries_and_sibling_keys():
    inside = _hand_result(win_by_turn_position=[{"share": 0.25, "ci95": [0.24, 0.26]}] * 4)
    assert fair(inside)[0]
    crossing = _hand_result(win_by_turn_position=[{"share": 0.25, "ci95": [0.22, 0.28]}] * 4)
    assert not fair(crossing)[0]
    sibling = _hand_result(win_by_turn_position_ci95=[[0.22, 0.28]] * 4)
    assert not fair(sibling)[0]
    malformed = _hand_result(win_by_turn_position=[{"share": 0.25, "ci95": [0.9, 0.2]}] * 4)
    assert not fair(malformed)[0]


@pytest.mark.parametrize("result,tolerance", [
    (None, 0.02), ({}, 0.02), ({"games": 20000}, 0.02),
    (_hand_result(), 0.0), (_hand_result(), -0.1), (_hand_result(), math.nan),
    (_hand_result(games="many"), 0.02),
    (_hand_result(win_by_turn_position=[1.2, 0.25, 0.25, 0.25]), 0.02),
    (_hand_result(win_by_start_area=[]), 0.02),
])
def test_fair_never_raises_on_odd_inputs(result, tolerance):
    ok, why = fair(result, tolerance=tolerance)
    assert ok is False and isinstance(why, str) and why


# -- final_plague_table ---------------------------------------------------------------------------


def test_final_plague_table_uses_p90_by_default_and_p75_on_request():
    # seeds 1..20 give rounds 10..14 four times each: p75 = 13.0, p90 = 14.0, p50 = 12.0
    assert final_plague_table([4], [24], 20, play=fair_play) == {"4:24": 15}
    assert final_plague_table([4], [24], 20, play=fair_play, percentile=75) == {"4:24": 14}
    assert final_plague_table([4], [24], 20, play=fair_play, percentile=50) == {"4:24": 13}


def test_final_plague_table_measures_without_a_plague_and_deduplicates():
    calls = []
    table = final_plague_table([4, 4], [24, 24], 5, play=recording_play(calls))
    assert table == {"4:24": 14}  # seeds 1..5: rounds 10..14 -> p90 = 13.6 -> floor + 1
    assert len(calls) == 5
    assert all(s.final_plague_round == 0 and s.players == 4 and s.territories == 24
               for _, _, s in calls)


@pytest.mark.parametrize("args", [([1], [24], 5), ([4], [0], 5), ([4], [24], 0), ("4", [24], 5)])
def test_final_plague_table_rejects_bad_counts(args):
    with pytest.raises(ValueError):
        final_plague_table(*args, play=fair_play)


def test_final_plague_table_rejects_bad_percentile_and_empty_is_empty_table():
    with pytest.raises(ValueError):
        final_plague_table([4], [24], 5, play=fair_play, percentile=33)
    assert final_plague_table([], [24], 5, play=fair_play) == {}
    assert final_plague_table([4], [], 5, play=fair_play) == {}


def test_final_plague_table_raises_when_no_game_succeeds():
    def broken(settings, bots, seed):
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        final_plague_table([2], [12], 3, play=broken)


# -- CLI ------------------------------------------------------------------------------------------


def test_cli_writes_json_and_honours_set_and_shape(monkeypatch, tmp_path):
    seen = []

    def fake(settings, bots, seed):
        seen.append(settings)
        return {"winner": seed % len(bots), "rounds": 9, "start_area": 1, "plague_ended": False}

    monkeypatch.setattr(tune, "play_game", fake)
    out = tmp_path / "result.json"
    code = tune.main(["--players", "2", "--territories", "12", "--bots", "greedy,greedy",
                      "--games", "3", "--processes", "1", "--shape", "mixed",
                      "--set", "late_bonus=1", "--json", str(out)])
    assert code == 0
    payload = json.loads(out.read_text())
    assert payload["games"] == 3 and payload["players"] == 2
    assert seen and seen[0].shape == "mixed" and seen[0].late_bonus == 1


def test_cli_bad_bots_or_settings_return_2(capsys):
    assert tune.main(["--players", "4", "--bots", "greedy,greedy", "--games", "1"]) == 2
    assert tune.main(["--players", "4", "--bots", "greedy,greedy,greedy,greedy", "--games", "0"]) == 2
    assert "tune:" in capsys.readouterr().err


# -- real engine, mixed maps (small) ----------------------------------------------------------------


def test_play_game_on_a_mixed_map_is_deterministic():
    settings = Settings(players=2, territories=12, shape="mixed")
    first = play_game(settings, ["greedy", "greedy"], seed=7)
    second = play_game(settings, ["greedy", "greedy"], seed=7)
    assert first == second
    assert first["winner"] in (0, 1) and first["rounds"] >= 1 and first["turn_position"] in (0, 1)
    assert first["start_area"] == 6  # 12 territories dealt evenly over 2 players


def test_play_game_rejects_unknown_bots():
    with pytest.raises(ValueError, match="unknown bot"):
        play_game(Settings(players=2, territories=12), ["greedy", "nope"], seed=1)


def test_real_measure_on_mixed_maps():
    result = measure(Settings(players=2, territories=12, shape="mixed"),
                     ["greedy", "greedy"], games=4, processes=1)
    assert result["games"] == 4 and result["failed"] == []
    assert sum(result["win_by_turn_position"]) == pytest.approx(1.0)
    assert result["rounds"]["p50"] is not None and result["rounds"]["max"] >= result["rounds"]["p50"]


def test_real_measure_pool_matches_sequential():
    settings = Settings(players=2, territories=12, shape="mixed")
    seq = measure(settings, ["greedy", "greedy"], games=6, processes=1)
    par = measure(settings, ["greedy", "greedy"], games=6, processes=2)
    seq = {k: v for k, v in seq.items() if k != "processes"}
    par = {k: v for k, v in par.items() if k != "processes"}
    assert seq == par
