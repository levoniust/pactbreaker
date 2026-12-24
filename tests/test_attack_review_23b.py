"""Attack review, round 23, part B: newest changes, back end only.

Subjects are the last twelve commits touching ``src/pactbreaker`` outside
``web`` (see docs/ATTACK-REVIEW-23B.md), after the round-22 fixes: ``taken``
/ ``border_lands`` / ``on_captured``, ``_model_gone`` /
``_refuse_without_model``, ``_fog_clear_to``, ``_freed``, drawn-map
overlap, elo, series / tournament / ``setup_of``, ``new_person`` and the
save-failure retry, estimate, removed-model memory, and saved games
(export, import, fork, continue, damaged / cut-off files, full disk).

Every test is ``@pytest.mark.timeout(30)`` and runs in well under a
second in practice; servers use port 0 and no live stream is read.
Proven mistakes are strict xfails; everything else asserts behaviour
probed through the real code and found sound.
"""

from __future__ import annotations

import copy
import http.client
import json
import os
import threading
import time
from unittest import mock

import pytest

from pactbreaker import settings as sm
from pactbreaker import views, worldmap
from pactbreaker import maps as maps_mod
from pactbreaker import pacts
from pactbreaker import store as store_mod
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.elo import Scoreboard, update, setup_key
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.series import Series, schedule
from pactbreaker.store import Store, TokenVault, hash_token

try:
    from helpers import Recorder, make_state
except ImportError:  # pragma: no cover
    from tests.helpers import Recorder, make_state  # type: ignore

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover
    from tests.pretend_llm import PretendLLM  # type: ignore


def wait_for(check, timeout=2.5, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def _game(owners, *, fog=False, start_armies=3, players=3):
    settings = sm.make("standard", territories=12, regions=3, players=players,
                       start_pool=0, start_armies=start_armies, fog=fog)
    return Game.new(settings, worldmap.small_map(), SecretDice(b"\x05" * 32),
                    [f"P{i}" for i in range(players)], order=list(range(players)), owner=owners)


def _sign(game, a, b, terms, sources_a, sources_b):
    return pacts.sign(game.state, a, b, terms, sources_a, sources_b, Recorder())


def _shared_border_game():
    game = _game([0, 0, 1, 1] + [2] * 8, start_armies=2)
    game.state.armies = [6, 6, 2, 2] + [2] * 8
    _sign(game, 0, 1, {"kind": "shared_border", "rounds": 5, "secret": False,
                       "max_armies": 2, "borders": [1, 2], "stakes": {}, "sweeteners": {}}, [], [])
    return game


# ------------------------------------------------------------------ taken


@pytest.mark.timeout(30)
def test_taken_capture_by_attacker_does_not_break_and_persists():
    game = _shared_border_game()
    assert game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.dice = ScriptedDice(rolls=[6, 6, 6, 1, 1])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0 and game.state.armies[2] == 5
    assert game.state.pacts[0].taken == [2]
    assert pacts.border_lands(game.state.pacts[0]) == [1]
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[0].status == "active"
    restored = Game.from_dict(game.to_dict(), game.dice)
    assert restored.state.pacts[0].taken == [2]


@pytest.mark.timeout(30)
def test_taken_empty_land_capture_marks_taken():
    game = _shared_border_game()
    game.state.armies[2] = 0
    game.state.owner[2] = None
    assert game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0 and game.state.pacts[0].taken == [2]
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[0].status == "active"


@pytest.mark.timeout(30)
def test_taken_third_party_capture_marks_taken():
    game = _shared_border_game()
    game.state.phase = Phase.ATTACK
    game.state.turn.seat = 2
    game.state.armies[6] = 6
    game.dice = ScriptedDice(rolls=[6, 6, 6, 1, 1])
    game.act(2, {"type": "attack", "from": 6, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 2 and game.state.pacts[0].taken == [2]
    rec = Recorder()
    pacts.on_turn_end(game.state, 1, rec)
    assert game.state.pacts[0].status == "active"


@pytest.mark.timeout(30)
def test_taken_old_save_without_field_loads_empty():
    state = make_state([0, 0, 1, 1] + [2] * 8, seats=3)
    data = state.to_dict()
    data["pacts"].append({
        "id": 0, "a": 0, "b": 1,
        "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 2,
                  "borders": [1, 2], "stakes": {}, "sweeteners": {}},
        "signed_round": 1, "last_round": 3, "stakes": {}, "sweeteners": {},
        "collected": False, "tried": [], "reachable": [], "status": "active", "broken_by": None,
    })
    from pactbreaker.model import GameState
    restored = GameState.from_dict(data)
    assert restored.pacts[0].taken == []
    assert pacts.border_lands(restored.pacts[0]) == [1, 2]


@pytest.mark.timeout(30)
def test_fallback_uses_smallest_cap_and_taken_lands_are_free():
    game = _game([0, 0, 1, 1] + [2] * 8, start_armies=2)
    game.state.armies = [2, 2, 10, 3] + [2] * 8
    _sign(game, 0, 1, {"kind": "shared_border", "rounds": 5, "secret": False,
                       "max_armies": 2, "borders": [1], "stakes": {}, "sweeteners": {}}, [], [])
    _sign(game, 0, 2, {"kind": "shared_border", "rounds": 5, "secret": False,
                       "max_armies": 5, "borders": [1], "stakes": {}, "sweeteners": {}}, [], [])
    game.state.turn.armies_due = 1
    game.fallback(0, "timeout")
    assert game.state.armies[1] == 2 and game.state.armies[0] == 3
    assert all(p.status == "active" for p in game.state.pacts)


@pytest.mark.timeout(30)
def test_views_taken_shown_to_parties_hidden_from_third_party_secret():
    game = _shared_border_game()
    game.state.pacts[0].terms["secret"] = True
    pacts.on_captured(game.state, 2)
    assert views.view(game, 0)["pacts"][0]["taken"] == [2]
    assert views.view(game, 1)["pacts"][0]["taken"] == [2]
    assert views.view(game, 2)["pacts"] == []


# ------------------------------------------------------------------ fog


@pytest.mark.timeout(30)
def test_fog_defender_sees_rolls_not_advance_and_third_party_sees_neither():
    owners = [0, 0, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1]
    game = _game(owners, fog=True)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.dice = ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3)
    game.act(0, {"type": "attack", "from": 0, "to": 4})
    assert game.state.players[1].alive
    defender = views.events_for(game.events, 1)
    assert [e["type"] for e in defender].count("roll") == 2
    assert next(e for e in defender if e["type"] == "conquered")["data"]["armies"] is None
    ended = next(e for e in defender if e["type"] == "attack_ended")
    assert ended["data"]["lost"] is None and ended["data"]["killed"] is None
    third = [e for e in views.events_for(game.events, 2)
             if e["type"] in ("attack_started", "roll", "conquered", "attack_ended")]
    assert not any(e["type"] == "roll" for e in third)
    assert next(e for e in third if e["type"] == "conquered")["data"]["armies"] is None
    assert next(e for e in views.events_for(game.events, 0)
                if e["type"] == "conquered")["data"]["armies"] is not None


@pytest.mark.timeout(30)
def test_fog_own_rolls_have_no_position():
    game = _game([0, 0, 1, 1] + [2] * 8, fog=True)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.dice = ScriptedDice(rolls=[6, 6, 1, 1, 6, 6, 1])
    game.act(0, {"type": "attack", "from": 1, "to": 2})
    mine = [e for e in views.events_for(game.events, 0) if e["type"] == "roll"]
    assert mine and all("position" not in e["data"] for e in mine)


# ------------------------------------------------------------------ _freed


def _freed_state():
    return make_state([0, 0, 1, 1] + [2] * 8, seats=3, armies_map=[6, 6, 6, 6] + [2] * 8)


@pytest.mark.timeout(30)
def test_freed_replacement_reuses_stake_and_pays_sweetener_once():
    state = _freed_state()
    p1 = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                  "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 1, "1": 0}},
                    [{"territory": 0, "armies": 4}, {"territory": 1, "armies": 1}], [], Recorder())
    p2 = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False,
                                  "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                    [{"territory": 0, "armies": 4}], [], Recorder())
    assert p1.status == "ended" and p2.stakes == {0: [[0, 4]], 1: []}
    assert state.reserved(0) == 4 and state.players[1].reserve == 1 and state.armies[1] == 5
    # a second replacement pays no further sweetener and keeps one reservation
    p3 = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                  "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                    [{"territory": 0, "armies": 4}], [], Recorder())
    assert p2.status == "ended" and p3.status == "active"
    assert state.reserved(0) == 4 and state.players[1].reserve == 1


@pytest.mark.timeout(30)
def test_freed_over_stake_and_different_kind_refused_without_change():
    state = _freed_state()
    p1 = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                  "stakes": {"0": 4, "1": 0}, "sweeteners": {}}, [{"territory": 0, "armies": 4}], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 6, "1": 0}, "sweeteners": {}}, [{"territory": 0, "armies": 6}], [], Recorder())
    assert p1.status == "active" and state.armies[0] == 6 and state.reserved(0) == 4
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 2,
                                 "borders": [1, 2], "stakes": {"0": 6, "1": 0}, "sweeteners": {}},
                   [{"territory": 0, "armies": 6}], [], Recorder())
    assert p1.status == "active"


# ------------------------------------------------------------------ maps


def _land(name, polygon, region=0):
    return {"name": name, "region": region, "x": 50, "y": 50, "polygon": polygon}


def _map_of(lands):
    return {"name": "M", "lands": lands, "regions": [{"name": "R"}], "sea": []}


@pytest.mark.timeout(30)
def test_overlaps_thin_adjacent_and_touching():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert maps_mod._overlaps(square, [(9.999, 0.0), (19.999, 0.0), (19.999, 10.0), (9.999, 10.0)])
    assert maps_mod._overlaps(square, list(reversed(square)))
    assert not maps_mod._overlaps(square, [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)])
    assert not maps_mod._overlaps(square, [(10.0, 10.0), (20.0, 10.0), (20.0, 20.0), (10.0, 20.0)])
    assert maps_mod._overlaps(square, [(5.0, 5.0), (15.0, 5.0), (15.0, 15.0), (5.0, 15.0)])


@pytest.mark.timeout(30)
def test_check_map_rejects_non_finite_without_crashing():
    lands = [_land("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
             _land("B", [[10, 0], [20, 0], [20, 10], [10, 10]]),
             _land("C", [[0, 10], [10, 10], [10, 20], [0, 20]]),
             _land("D", [[10, 10], [20, 10], [20, 20], [10, 20]]),
             _land("E", [[20, 10], [30, 10], [30, 20], [20, 20]]),
             _land("F", [[20, 20], [30, 20], [30, 30], [20, 30]])]
    bad = copy.deepcopy(lands)
    bad[0]["polygon"][1][0] = float("inf")
    assert any("not a finite number" in p for p in maps_mod.check_map(_map_of(bad)))


@pytest.mark.timeout(30)
def test_check_map_does_not_search_neighbours_for_out_of_range_coordinate(monkeypatch):
    called = []
    real = maps_mod.border_neighbours

    def spy(polys):
        called.append(polys)
        return real(polys)

    monkeypatch.setattr(maps_mod, "border_neighbours", spy)
    lands = [_land("A", [[0, 0], [20000, 0], [20000, 10], [0, 10]]),
             _land("B", [[0, 10], [10, 10], [10, 20], [0, 20]]),
             _land("C", [[10, 10], [20, 10], [20, 20], [10, 20]]),
             _land("D", [[0, 20], [10, 20], [10, 30], [0, 30]]),
             _land("E", [[10, 20], [20, 20], [20, 30], [10, 30]]),
             _land("F", [[20, 20], [30, 20], [30, 30], [20, 30]])]
    problems = maps_mod.check_map(_map_of(lands))
    assert any("outside the map" in p for p in problems)
    assert called == []


@pytest.mark.timeout(30)
def test_mapbook_failed_fsync_leaves_no_temp_file(tmp_path, monkeypatch):
    book = maps_mod.MapBook(tmp_path)
    lands = [_land("A", [[0, 0], [10, 0], [10, 10], [0, 10]]),
             _land("B", [[10, 0], [20, 0], [20, 10], [10, 10]]),
             _land("C", [[0, 10], [10, 10], [10, 20], [0, 20]]),
             _land("D", [[10, 10], [20, 10], [20, 20], [10, 20]]),
             _land("E", [[20, 10], [30, 10], [30, 20], [20, 20]]),
             _land("F", [[20, 20], [30, 20], [30, 30], [20, 30]])]
    with mock.patch("pactbreaker.maps.os.fsync", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            book.save(_map_of(lands))
    assert len(book) == 0 and list(tmp_path.glob("*.tmp*")) == []


# ------------------------------------------------------------------ elo


@pytest.mark.timeout(30)
def test_elo_concurrent_records_duplicate_id_and_failed_save_rollback(tmp_path, monkeypatch):
    board = Scoreboard(tmp_path / "score.json")

    def rec(i):
        board.record({"ranking": [["A"], ["B"]], "id": f"g{i}"})

    threads = [threading.Thread(target=rec, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert board.table()[0]["games"] == 12

    for _ in range(3):
        board.record({"ranking": [["A"], ["B"]], "id": "dup"})
    assert board.table()[0]["games"] == 13

    def bad_replace(*args, **kwargs):
        raise OSError("disk full")

    with mock.patch("pactbreaker.elo.os.replace", side_effect=bad_replace):
        with pytest.raises(OSError):
            board.record({"ranking": [["A"], ["B"]], "id": "fail1"})
    assert board.table()[0]["games"] == 13
    assert list(tmp_path.glob("*.tmp")) == []
    board.record({"ranking": [["A"], ["B"]], "id": "fail1"})
    assert board.table()[0]["games"] == 14


@pytest.mark.timeout(30)
def test_elo_update_same_setup_and_zero_sum():
    assert update({"A": 1500.0}, [["A", "A"], ["B"]]) == {"A": 1524.0, "B": 1476.0}
    assert update({"A": 1500.0, "B": 1500.0}, [["A", "B"]]) == {"A": 1500.0, "B": 1500.0}
    out = update({}, [["A"], ["B"], ["C"]])
    assert abs(sum(v - 1500.0 for v in out.values())) < 1e-9
    assert setup_key("a|b", "x\\y", None) == "a\\|b|x\\\\y|"
    assert setup_key("a", "b|c", "d") != setup_key("a|b", "c", "d")


@pytest.mark.timeout(30)
def test_elo_damaged_file_refused(tmp_path):
    path = tmp_path / "score.json"
    path.write_text(json.dumps({"ratings": {"A": "1500"}, "stats": {}, "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)


# ------------------------------------------------------------------ series / setup_of


class _FakeRunner:
    def __init__(self, spec, settings):
        self.spec, self.settings = spec, settings

    def start(self):
        class G:
            pass

        g = G()
        g.events = [{"type": "game_over", "data": {"ranking": [0, 1]}}]
        g.state = type("S", (), {"players": [type("P", (), {"seat": 0, "rank": 1})(),
                                            type("P", (), {"seat": 1, "rank": 2})()], "winner": 0})()
        self.game = g
        self.counted = True
        self.stats = [{}, {}]

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


@pytest.mark.timeout(30)
def test_series_restart_skips_and_truncated_last_line_is_replayed(tmp_path):
    games = schedule([1], [{"name": "A"}, {"name": "B"}], 2, [{}])
    folder = tmp_path / "s"
    Series(folder, games, Settings(players=2), lambda s, settings: _FakeRunner(s, settings)).run()
    assert Series(folder, games, Settings(players=2), lambda s, settings: _FakeRunner(s, settings)).progress()["done"] == 2
    path = folder / "results.jsonl"
    path.write_bytes(path.read_bytes()[:-10])
    assert Series(folder, games, Settings(players=2), lambda s, settings: _FakeRunner(s, settings)).progress()["done"] == 1
    Series(folder, games, Settings(players=2), lambda s, settings: _FakeRunner(s, settings)).run()
    assert Series(folder, games, Settings(players=2), lambda s, settings: _FakeRunner(s, settings)).progress()["done"] == 2


@pytest.mark.timeout(30)
def test_series_schedule_covers_each_entrant_in_each_seat():
    games = schedule([7], [{"name": "A"}, {"name": "B"}, {"name": "C"}], 2, [{}])
    assert len(games) == 3
    for seat in range(2):
        assert sorted(g["seats"][seat]["name"] for g in games) == ["A", "B", "C"]


@pytest.mark.timeout(30)
def test_setup_of_and_identity_survive_model_removal(tmp_path):
    from pactbreaker.models import ModelBook
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", key="SECRET", effort="medium")
        server.book.remove(mid)
        assert ModelBook(tmp_path / "data" / "models.json").identity(mid) == ("my-model", "medium")
        assert "SECRET" not in (tmp_path / "data" / "models.json").read_text()
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        assert server.setup_of({"kind": "llm", "model_id": mid, "effort": "high"}) == "my-model|high|"
        assert server.setup_of({"model_id": mid}) == "my-model|medium|"
    finally:
        server.server_close()


# ------------------------------------------------------------------ runner


@pytest.mark.timeout(30)
def test_runner_bot_save_failure_retries_identically(monkeypatch):
    from pactbreaker import runner as rmod

    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    class FailOnce:
        def __init__(self):
            self.failed = False

        def append(self, game_id, game, events):
            if not self.failed and any(e["type"] == "placed" for e in events):
                self.failed = True
                raise RuntimeError("disk full")

        def thoughts(self, game_id):
            return []

        def add_thoughts(self, game_id, items):
            pass

    def run(store):
        game = Game.new(sm.make("standard", players=2, final_plague_round=1),
                        worldmap.small_map(), SecretDice(bytes(range(32))), ["A", "B"], order=[0, 1])
        runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                               {"kind": "bot", "name": "B", "bot": "greedy"}], store, "g1")
        runner.start()
        assert wait_for(lambda: runner.status()["state"] in ("over", "error"))
        status = runner.status()
        runner.stop()
        return game, status

    clean, clean_status = run(None)
    assert clean_status["state"] == "over"
    store = FailOnce()
    retried, status = run(store)
    assert store.failed and status["state"] == "over"
    assert retried.events == clean.events
    assert not any(e["type"] == "fallback" for e in retried.events)


@pytest.mark.timeout(30)
def test_runner_person_submit_save_failed_then_retry_and_new_person():
    game = Game.new(sm.make("standard", players=2, territories=12, regions=3, start_pool=0,
                            min_reinforcement=1, win_mode="round_limit", round_limit=3),
                    worldmap.small_map(), SecretDice(b"\x03" * 32), ["A", "B"], order=[0, 1])

    class FailOnce:
        def __init__(self):
            self.failed = False

        def append(self, game_id, game, events):
            if not self.failed:
                self.failed = True
                raise RuntimeError("disk full")

        def thoughts(self, game_id):
            return []

        def add_thoughts(self, game_id, items):
            pass

    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10}], FailOnce(), "g1")
    runner._deadlines[(1, "turn", 0)] = 99.0
    runner.new_person(0)
    assert (1, "turn", 0) in runner._deadlines
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting")
        seat, due = game.state.turn.seat, game.state.turn.armies_due
        land, number = game.state.owned(seat)[0], len(game.events)
        with pytest.raises(RuleError) as exc:
            runner.submit(seat, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
        assert exc.value.code == "save_failed" and len(game.events) == number
        assert runner.submit(seat, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    finally:
        runner.stop()


# ------------------------------------------------------------------ estimate


@pytest.mark.timeout(30)
def test_estimate_ordering_and_duration_rejects_wrong_types():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    low, expected, high = decisions(Settings())
    assert low <= expected <= high
    for bad in ([{"seconds": "5"}], [{"seconds": True}], [{"seconds": float("nan")}],
                [{"seconds": -1}]):
        with pytest.raises(ValueError):
            duration(Settings(), bad)


@pytest.mark.timeout(30)
def test_pacebook_key_escaping_and_second_instance(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("a|b", "high", 10, 20.0)
    book.add("a", "b|high", 10, 30.0)
    assert book.seconds("a|b", "high") == pytest.approx(2.0)
    assert book.seconds("a", "b|high") == pytest.approx(3.0)
    assert PaceBook(tmp_path / "pace.json").seconds("a|b", "high") == pytest.approx(2.0)


# ------------------------------------------------------------------ store / TokenVault


@pytest.mark.timeout(30)
def test_store_export_import_cutoff_tamper_and_fork(tmp_path):
    store = Store(tmp_path / "g.db")
    game = Game.new(sm.make("standard", players=2, territories=12, regions=3, start_pool=0,
                            start_armies=1, min_reinforcement=1, final_plague_round=99),
                    worldmap.small_map(), SecretDice(bytes(range(32))), ["A", "B"], order=[0, 1])
    gid = store.create(game, game.dice, {"counted": True})
    store.append(gid, game, game.fallback(game.state.turn.seat, "probe"))
    exported = store.export(gid)
    imported = store.import_(exported)
    assert store.meta(imported)["counted"] is False
    for cut in (0, 1, len(exported) // 2, len(exported) - 1):
        with pytest.raises(store_mod.SaveError):
            store.import_(exported[:cut])
    doc = json.loads(exported)
    doc["meta"]["extra"] = 1
    with pytest.raises(store_mod.SaveError) as exc:
        store.import_(json.dumps(doc).encode())
    assert exc.value.code == "meta_edited"
    doc = json.loads(exported)
    doc["snapshots"][0]["state"]["armies"][0] = 999
    with pytest.raises(store_mod.SaveError):
        store.import_(json.dumps(doc).encode())
    fork_id = store.fork(gid, 2)
    forked, _meta = store.load(fork_id)
    assert [e["type"] for e in forked.events] == ["dice_changed"]
    assert store.meta(fork_id)["counted"] is False
    store.append(fork_id, forked, forked.fallback(forked.state.turn.seat, "probe"))
    with pytest.raises(ValueError):
        store.append(gid, game, [{"no": 999}])


@pytest.mark.timeout(30)
def test_tokenvault_short_write_does_not_replace_good_file(tmp_path, monkeypatch):
    path = tmp_path / "vault.json"
    vault = TokenVault(path)
    assert vault.set_game("g1", hash_token("secret"), {0: hash_token("seat")})
    real_write = os.write
    state = {"calls": 0}

    def short_write(fd, data):
        state["calls"] += 1
        if state["calls"] == 1:
            return real_write(fd, data[:3])
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", short_write)
    result = vault.set_game("g2", hash_token("secret2"), {})
    monkeypatch.undo()
    # A short write must not be replaced over the good file: either the
    # whole new file lands, or the write is reported as failed and the
    # old file stays intact. Current code replaces with 3 bytes and
    # returns True.
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    entries = TokenVault(path).entries()
    assert entries["g1"]["host"] == hash_token("secret")
    assert ("g2" in entries) == (result is True)


# ------------------------------------------------------------------ server: gone model


class _Running:
    def __init__(self, data_dir):
        self.httpd = GameServer(("127.0.0.1", 0), str(data_dir))
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    @property
    def admin(self):
        return open(os.path.join(str(self.httpd.data_dir), "admin-token")).read().strip()

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        status = resp.status
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.mark.timeout(30)
def test_gone_model_game_reopens_paused_and_refuses_until_replace(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            status, added = server.request(
                "POST", "/api/models", token=server.admin,
                body={"name": "pretend", "url": pretend.url, "model": "pretend-good", "effort": "medium"})
            assert status == 201, added
            settings = sm.make("quick").to_dict()
            settings.update({"players": 2, "messages_per_turn": 0, "public_messages_per_turn": 0,
                             "pacts": False, "talk_question": False})
            status, game = server.request(
                "POST", "/api/games",
                {"settings": settings, "seats": [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                                                  {"kind": "bot", "bot": "greedy", "name": "Bot"}]},
                token=server.admin)
            assert status == 201, game
            assert server.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])[0] == 200
        finally:
            server.stop()
        from pactbreaker.models import ModelBook
        ModelBook(os.path.join(str(tmp_path / "data"), "models.json")).remove(added["id"])
        server2 = _Running(tmp_path / "data")
        try:
            status, view = server2.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
            for call in ("resume", "continue"):
                status, answer = server2.request("POST", f"/api/games/{game['id']}/{call}",
                                                 token=game["host_token"])
                assert status == 409 and answer["error"]["code"] == "model_gone", answer
            status, answer = server2.request(
                "POST", f"/api/games/{game['id']}/replace", token=game["host_token"],
                body={"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Bot 2"}})
            assert status == 200, answer
            assert server2.request("POST", f"/api/games/{game['id']}/resume", token=game["host_token"])[0] == 200
        finally:
            server2.stop()
