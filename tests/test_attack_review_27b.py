"""Attack review, round 27, part B: newest changes, back end only.

Joint-target signing turn first (only attacks after the signing count,
reachable while attacks are still possible), then the last twelve commits
touching src/pactbreaker outside web: _fog_clear_to, _freed, drawn-map
overlap, elo / Scoreboard, series / tournament / setup_of, runner
new_person and save-failure retry, estimate, models identity / _gone,
border_lands / on_captured, _model_gone / _refuse_without_model, and
saved games (export, import, fork, continue, damaged / cut-off files, a
full disk at every write).

No src/ file was changed. Proven mistakes are strict xfails; everything
else asserts behaviour probed through the real code and found sound.
Every test is @pytest.mark.timeout(30) and runs in well under 3 s;
servers use port 0 and no live stream is read.
"""
from __future__ import annotations

import http.client
import inspect
import json
import os
import sqlite3
import threading
import time
from unittest import mock

import pytest

from pactbreaker import engine, maps as maps_mod, pacts, plague, series as series_mod, tournament as tournament_mod, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard, setup_key, update
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import GameState, Phase, Player, RuleError, Settings, Turn
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import SaveError, Store, TokenVault, hash_token
from pactbreaker.tournament import Tournaments
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover
    from tests.pretend_llm import PretendLLM  # type: ignore
try:
    from test_runner import FakeGame
except ImportError:  # pragma: no cover
    from tests.test_runner import FakeGame  # type: ignore

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _place_due(game, seat):
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})


def _sign_joint(game, to=2, target=1, rounds=2):
    game.act(0, {"type": "offer", "to": to, "terms": {"kind": "joint_target", "rounds": rounds,
                                                     "secret": False, "target": target}, "sources": []})
    game.act(to, {"type": "answer", "id": game.state.next_talk_id - 1, "answer": "accept", "sources": []})


# ------------------------------------------------------------------ contracts


@T
def test_contract_signatures_for_this_part():
    checks = [
        (pacts.check_terms, ["state", "terms", "a", "b"]),
        (pacts.check_sources, ["state", "seat", "terms", "sources"]),
        (pacts.sign, ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"]),
        (pacts.border_lands, ["pact"]),
        (pacts.on_captured, ["state", "territory"]),
        (plague.start_turn, ["state", "seat"]),
        (plague.record_attack, ["state", "defender", "free_before", "defenders", "lost", "captured"]),
        (plague.tried_target, ["state", "pact"]),
        (plague.in_reach, ["state", "seat", "target", "due"]),
        (engine._fog_clear_to, ["type", "data", "state", "owners"]),
        (update, ["ratings", "ranking"]),
        (setup_key, ["model", "thinking", "personality"]),
        (series_mod.schedule, ["world_seeds", "entrants", "players", "variants"]),
        (series_mod._scoreboard_entry, ["record", "spec"]),
        (Runner.new_person, ["seat"]),
        (decisions, ["settings"]),
        (duration, ["settings", "seats"]),
        (Store.export, ["game_id"]),
        (Store.import_, ["data"]),
        (Store.fork, ["game_id", "event_no"]),
        (GameServer.setup_of, ["spec"]),
        (Tournaments.create, ["name", "settings", "entrants", "worlds"]),
    ]
    for fn, params in checks:
        names = [n for n in inspect.signature(fn).parameters if n not in ("self", "cls")]
        assert names[:len(params)] == params, (fn.__qualname__, names)
    assert hasattr(ModelBook, "identity") and hasattr(plague, "_since_signing")


# ------------------------------------------------- joint target, signing turn


@T
def test_signing_turn_capture_before_signing_does_not_count():
    settings = Settings(players=3, start_pool=0, start_armies=8, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 30, picks=[]))
    _place_due(game, 0)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 7})
    assert game.state.owner[2] == 0  # captured before the signing
    _sign_joint(game)
    pact = game.state.pacts[-1]
    assert pact.took_since is False and pact.fail_since == 1.0
    game.act(0, {"type": "end_turn"})
    assert pact.tried == []


@T
def test_signing_turn_replacement_resets_since_signing():
    settings = Settings(players=3, start_pool=0, start_armies=8, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 30, picks=[]))
    _place_due(game, 0)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].took_since is True
    _sign_joint(game)  # same kind, same pair: replaces the first one
    first, second = game.state.pacts[-2], game.state.pacts[-1]
    assert second.took_since is False and second.fail_since == 1.0 and second.reachable == [0]
    game.act(0, {"type": "end_turn"})
    assert first.tried == [] and second.tried == []


@T
def test_signing_in_move_records_no_reachable_and_signing_in_reinforce_uses_due():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=0, idle_turns=99)
    game = _new(settings, [2, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 1, 6, 1] * 10, picks=[]))
    assert game.state.phase == Phase.REINFORCE and game.state.free_armies(1) == 0
    _sign_joint(game)
    assert game.state.pacts[-1].reachable == [0]  # only armies_due could still reach land 2
    # a second game, signed in MOVE: no attack is possible afterwards
    game2 = _new(Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99),
                 [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                 ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game2, 0)
    game2.act(0, {"type": "end_attacks"})
    _sign_joint(game2)
    assert game2.state.pacts[-1].reachable == []


@T
def test_old_save_signed_turn_minus_one_keeps_old_rule_and_round_trips():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, effort_share=0.5, final_plague_round=0, idle_turns=99)
    state.turn.best_by_target = {1: 0.8}
    plague.record_attack(state, 1, 8, 2, 2, False)  # high risk, well above half of 0.8
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1},
                      [], [], Recorder())
    # signing resets the since-signing counters, so the pre-signing attack does not count yet
    assert pact.took_since is False and pact.fail_since == 1.0 and not plague.tried_target(state, pact)
    pact.signed_turn = -1  # as restored from a save made before the new fields
    assert plague.tried_target(state, pact)
    # a pact dict from before the new fields restores with the defaults
    d = pact.__dict__.copy()
    for key in ("signed_turn", "fail_since", "took_since"):
        d.pop(key, None)
    from pactbreaker.model import Pact
    restored = Pact(**d)
    assert (restored.signed_turn, restored.fail_since, restored.took_since) == (-1, 1.0, False)
    assert plague.tried_target(state, restored)  # old rule, decided, not a finding


@T
def test_since_signing_accumulates_only_after_signing_and_only_for_parties():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, effort_share=0.5, final_plague_round=0, idle_turns=99)
    state.turn.best_by_target = {1: 0.8, 2: 0.8}
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1},
                      [], [], Recorder())
    plague.record_attack(state, 2, 5, 5, 3, False)  # wrong target: does not move fail_since
    assert pact.fail_since == 1.0
    plague.record_attack(state, 1, 5, 5, 1, False)  # low risk
    assert not plague.tried_target(state, pact)
    plague.record_attack(state, 1, 5, 5, 3, False)
    assert plague.tried_target(state, pact)


# ------------------------------------------------------------------ fog


@T
def test_fog_loser_sees_rolls_but_not_advance_and_far_seat_sees_neither():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    _place_due(game, 0)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0
    seen1 = views.events_for(game.events, 1)
    assert any(e["type"] == "roll" for e in seen1)
    conquered = [e for e in seen1 if e["type"] == "conquered"][0]
    assert conquered["data"]["armies"] is None
    # seat 2 touches land 2 via land 6, so it may see this fight
    assert any(e["type"] == "roll" for e in views.events_for(game.events, 2))
    # an outsider sees no rolls and null numbers
    outsider = views.events_for(game.events, 99)
    assert not any(e["type"] == "roll" for e in outsider)
    assert [e for e in outsider if e["type"] == "attack_started"][0]["data"]["armies"] is None


@T
def test_fog_black_death_per_land_and_previous_owner():
    settings = Settings(players=3, start_pool=0, start_armies=1, fog=True,
                        final_plague_round=0, idle_turns=2, plague_first=2)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[0] * 20))
    for seat in (0, 1, 2, 0, 1, 2):
        if game.state.phase == Phase.REINFORCE:
            game.act(seat, {"type": "place",
                            "placements": [{"territory": game.state.owned(seat)[0],
                                            "armies": game.state.turn.armies_due}]})
        game.act(seat, {"type": "end_turn"})
    deaths1 = [e for e in views.events_for(game.events, 1) if e["type"] == "black_death"]
    assert deaths1[0]["data"]["territories"] == [] and deaths1[0]["data"]["loss"] is None
    assert deaths1[1]["data"]["territories"] == [[2, 2]] and deaths1[1]["data"]["loss"] == 2
    assert deaths1[2]["data"]["territories"] == [] and deaths1[2]["data"]["loss"] is None
    assert all("clear_to" not in e for e in views.events_for(game.events, 1))


@T
def test_fog_clear_to_previous_owner_for_armies_left_and_dead_see_all():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.players[1].alive = False
    # land 9 is far from seat 0's lands; its previous owner (2) and the dead seat see it
    clear = engine._fog_clear_to("armies_left", {"seat": 2, "territories": [[9, 2]]},
                                 state, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    assert 2 in clear[0] and 1 in clear[0] and 0 not in clear[0]
    # turn_started is only the active seat, plus dead / landless seats
    clear = engine._fog_clear_to("turn_started", {"armies_due": 3, "best_chance": 0.5},
                                 state, list(state.owner))
    assert clear == [0, 1]


# ------------------------------------------------------------------ _freed


@T
def test_freed_reuses_old_stake_twice_but_not_sweetener_or_other_partner():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                       armies_map=[9] * 12)
    rec = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {0: 4, 1: 0}, "sweeteners": {0: 1, 1: 0}},
               [{"territory": 0, "armies": 5}], [], rec)
    # second pact: stake 6 reuses the old stake 4; the old sweetener is paid, not freed
    assert state.players[1].reserve == 0
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {0: 6, 1: 0}, "sweeteners": {0: 0, 1: 0}},
               [{"territory": 0, "armies": 6}], [], rec)
    assert state.armies[0] == 8 and state.players[1].reserve == 1 and state.reserved(0) == 6
    # third pact: stake 8 reuses the second stake 6, still leaves one behind
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {0: 7, 1: 0}, "sweeteners": {0: 0, 1: 0}},
               [{"territory": 0, "armies": 7}], [], rec)
    assert state.reserved(0) == 7 and state.armies[0] == 8
    # a stake for a different partner frees nothing
    with pytest.raises(RuleError):
        pacts.check_sources(state, 0, {"kind": "ceasefire", "stakes": {0: 8, 2: 0}},
                            [{"territory": 0, "armies": 8}], partner=2)


@T
def test_freed_nothing_after_collection_and_overuse_refused_without_change():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[9] * 12)
    rec = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                    "stakes": {0: 4, 1: 0}}, [{"territory": 0, "armies": 4}], [], rec)
    pacts.on_turn_end(state, 0, rec)  # collects: stake leaves the board
    assert pact.collected and state.armies[0] == 5
    before = [(p.id, p.status) for p in state.pacts]
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {0: 5, 1: 0}}, [{"territory": 0, "armies": 5}], [], rec)
    assert [(p.id, p.status) for p in state.pacts] == before


# ------------------------------------------------------------------ maps


@T
def test_maps_overlap_touching_identical_and_half_shifted():
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert maps_mod._overlaps(square, [(10, 0), (20, 0), (20, 10), (10, 10)]) is False
    assert maps_mod._overlaps(square, [(9, 0), (20, 0), (20, 10), (9, 10)]) is True
    assert maps_mod._overlaps(square, [(0, 10), (10, 10), (10, 0), (0, 0)]) is True
    assert maps_mod._overlaps(square, [(5, 0), (15, 5), (5, 10)]) is True
    assert maps_mod._overlaps(square, [(30, 30), (40, 30), (40, 40), (30, 40)]) is False


@T
def test_maps_check_far_point_is_refused_quickly(tmp_path):
    data = {"name": "Far", "regions": [{"name": "R"}],
            "lands": [{"name": f"L{i}", "region": 0, "x": 10, "y": 10,
                       "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]]} for i in range(6)]}
    data["lands"][0]["polygon"] = [[0, 0], [100000, 0], [100000, 10], [0, 10]]
    start = time.monotonic()
    problems = maps_mod.check_map(data)
    assert problems and time.monotonic() - start < 2


@T
def test_mapbook_failed_write_leaves_no_entry_and_no_temp_file(tmp_path, monkeypatch):
    book = maps_mod.MapBook(tmp_path / "maps")
    good = {"name": "Ok", "regions": [{"name": "R"}], "sea": [],
            "lands": [{"name": f"L{i}", "region": 0, "x": 10 * i, "y": 10,
                       "polygon": [[i * 10, 0], [i * 10 + 10, 0], [i * 10 + 10, 10], [i * 10, 10]]}
                      for i in range(6)]}
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.save(good)
    assert len(book) == 0 and list((tmp_path / "maps").glob("*.tmp*")) == []


# ------------------------------------------------------------------ elo


@T
def test_elo_identical_setups_change_nothing_and_input_untouched():
    ratings = {"A": 1600.0, "B": 1400.0}
    out = update(ratings, [["A", "A"], ["A"]])
    assert out == {"A": 1600.0, "B": 1400.0} and ratings == {"A": 1600.0, "B": 1400.0}
    out = update({}, [["A"], ["B"]])
    assert out["A"] + out["B"] == 3000.0 and out["A"] > 1500 > out["B"]


@T
def test_elo_scoreboard_duplicate_id_uncounted_and_concurrent(tmp_path):
    sb = Scoreboard(tmp_path / "sb.json")
    sb.record({"ranking": [["A", "A"], ["B"]], "id": "g1"})
    first = sb.table()
    sb.record({"ranking": [["B"], ["A"]], "id": "g1"})  # same id: ignored, order does not matter
    assert sb.table() == first
    sb.record({"ranking": [["C"], ["A"]], "counted": False, "id": "g2"})
    assert sb.table()[0]["setup"] == "A" or sb.table()[0]["rating"] == first[0]["rating"]
    assert [row["setup"] for row in sb.table()] and any(r["setup"] == "C" and r["games"] == 0 for r in sb.table())
    threads = [threading.Thread(target=sb.record,
                                args=({"ranking": [["A"], ["B"]], "id": f"c{i}"},)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads((tmp_path / "sb.json").read_text())["log"]) == 10


@T
def test_elo_scoreboard_damaged_file_refused(tmp_path):
    path = tmp_path / "sb.json"
    path.write_text(json.dumps({"ratings": {"A": "strong"}, "stats": {}, "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)
    path.write_text(json.dumps({"ratings": {}, "stats": {"A": {"games": 1}}, "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)


@T
def test_elo_scoreboard_failed_save_rolls_memory_back(tmp_path, monkeypatch):
    sb = Scoreboard(tmp_path / "sb.json")
    sb.record({"ranking": [["A"], ["B"]], "id": "g1"})
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            sb.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert [r["games"] for r in sb.table()] == [1, 1]
    sb.record({"ranking": [["A"], ["B"]], "id": "g2"})  # retry works
    assert [r["games"] for r in sb.table()] == [2, 2]


# ------------------------------------------------------- series / tournament


@T
def test_series_schedule_is_fair_and_ids_unique_on_duplicate_seeds():
    entrants = [{"name": n, "model_id": f"m-{n}"} for n in "ABCD"]
    games = series_mod.schedule([10, 20], entrants, 3, [{}, {"messages_per_turn": 0}])
    assert len(games) == 16
    from collections import Counter
    assert Counter(e["name"] for g in games for e in g["seats"]) == Counter({n: 12 for n in "ABCD"})
    dup = series_mod.schedule([10, 10], entrants, 2, [{}])
    assert len({g["id"] for g in dup}) == len(dup) == 8


class _FakeGame:
    def __init__(self, spec, settings):
        self.state = type("S", (), {"players": [type("P", (), {"seat": i, "rank": i + 1,
                                                                "pacts_kept": 0, "pacts_broken": 0})()
                                                 for i in range(settings.players)],
                                     "owner": [0] * 4})()
        self.events = [{"type": "game_over", "data": {"ranking": list(range(settings.players))}, "seat": 0}]


class _FakeRunner:
    def __init__(self, game):
        self.game = game
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0}] * len(game.state.players)
        self.counted = True

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


def _make_runner(spec, settings):
    return _FakeRunner(_FakeGame(spec, settings))


@T
def test_series_ratings_once_after_restart_with_custom_setup_of(tmp_path):
    sb = Scoreboard(tmp_path / "sb.json")
    entrants = [{"name": "A", "model_id": "m1", "effort": "low"}, {"name": "B", "model_id": "m2"}]
    games = series_mod.schedule([7], entrants, 2, [{}])
    setup_of = lambda e: f"KEY-{e['model_id']}-{e.get('effort', 'default')}"  # noqa: E731
    series_mod.Series(tmp_path / "s", games, Settings(players=2), _make_runner,
                      scoreboard=sb, setup_of=setup_of).run()
    after_first = sb.table()
    assert {r["setup"] for r in after_first} == {"KEY-m1-low", "KEY-m2-default"}
    series_mod.Series(tmp_path / "s", games, Settings(players=2), _make_runner,
                      scoreboard=sb, setup_of=setup_of).run()
    assert sb.table() == after_first


@T
def test_series_truncated_last_line_is_replayed_once(tmp_path):
    folder = tmp_path / "s"
    folder.mkdir()
    games = series_mod.schedule([7], [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}], 2, [{}])
    (folder / "results.jsonl").write_text(json.dumps({"id": games[0]["id"]}) + "\n"
                                          + '{"id": "partial', encoding="utf-8")
    series_mod.Series(folder, games, Settings(players=2), _make_runner).run()
    ids = [json.loads(line)["id"] for line in (folder / "results.jsonl").read_text().splitlines() if line]
    assert ids.count(games[0]["id"]) == 1 and len(ids) == len(games)


@T
def test_tournament_restart_is_done_and_continue_does_not_replay(tmp_path):
    folder = tmp_path / "series"
    t = Tournaments(folder, _make_runner)
    sid = t.create("T", {"players": 2}, [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}],
                   1, parallel=1)
    deadline = time.monotonic() + 5
    while t.state(sid) != "done" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert t.state(sid) == "done" and t.progress(sid)["done"] == 2
    t2 = Tournaments(folder, _make_runner)
    assert t2.state(sid) == "done" and t2.progress(sid)["done"] == 2


@T
def test_setup_of_uses_identity_after_removal_and_defaults(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("M", "http://127.0.0.1:9/v1", "model-x", effort="low")
        assert server.setup_of({"kind": "llm", "model_id": mid, "name": "A"}) == "model-x|low|"
        assert server.setup_of({"model_id": mid, "name": "A"}) == "model-x|low|"
        server.book.remove(mid)
        assert server.setup_of({"kind": "llm", "model_id": mid, "name": "A"}) == "model-x|low|"
        assert server.setup_of({"kind": "llm", "model_id": "nope", "name": "A"}) == "nope||"
        assert server.setup_of({"kind": "bot", "bot": "greedy", "name": "A"}) == "bot:greedy||"
    finally:
        server.server_close()


# ------------------------------------------------------------------ runner


@T
def test_new_person_drops_only_its_seat_deadlines_twice():
    game = FakeGame(seats=2)
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}], None, None)
    runner._deadlines = {(0, "turn", 0): 1.0, (0, "reply", 3): 2.0, (1, "turn", 0): 3.0}
    runner.new_person(0)
    assert runner._deadlines == {(1, "turn", 0): 3.0}
    runner.new_person(0)  # twice is harmless
    assert runner._deadlines == {(1, "turn", 0): 3.0}


@T
def test_new_person_gets_a_fresh_deadline_in_the_wait():
    game = FakeGame(seats=2)
    runner = Runner(game, [{"kind": "person", "name": "A", "time_limit": 0.4},
                           {"kind": "person", "name": "B", "time_limit": 30}], None, None)
    runner.start()
    try:
        assert runner.status()["state"] == "waiting" or runner._deadlines
        time.sleep(0.15)
        first_deadline = runner._deadlines[(0, "turn", 0)]
        runner.new_person(0)
        time.sleep(0.2)  # past the original 0.4 s deadline would be wrong; still waiting on seat 0
        assert runner._deadlines[(0, "turn", 0)] > first_deadline
        assert game.fallbacks == []
    finally:
        runner.stop()


class _FailStore:
    def __init__(self):
        self.calls = 0
        self.saved = []

    def thoughts(self, game_id):
        return []

    def append(self, game_id, game, events):
        self.calls += 1
        if self.calls == 1:
            raise OSError("full")
        self.saved.append(list(events))


@T
def test_runner_submit_save_failure_rolls_back_and_same_action_retries():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0, 0, 0, 1, 1, 1, 0, 1, 0, 1, 0, 1], [0, 1],
                ScriptedDice(rolls=[6] * 20, picks=[]))
    store = _FailStore()
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}], store, "g1")
    seat = game.state.turn.seat
    number = len(views.events_for(game.events, seat))
    action = {"type": "place", "placements": [{"territory": game.state.owned(seat)[0],
                                               "armies": game.state.turn.armies_due}]}
    armies_before = list(game.state.armies)
    with pytest.raises(RuleError) as excinfo:
        runner.submit(seat, action, number)
    assert excinfo.value.code == "save_failed"
    assert game.state.armies == armies_before and len(game.events) == number
    events = runner.submit(seat, action, number)
    assert events and store.saved and len(game.events) == number + 1


# ------------------------------------------------------------------ estimate


@T
def test_estimate_duration_rejects_non_numbers_and_pacebook_escapes():
    settings = Settings(players=2)
    for bad in (True, "fast", float("inf"), float("nan")):
        with pytest.raises(ValueError):
            duration(settings, [{"seconds": bad}])
        with pytest.raises(ValueError):
            duration(settings, [{"seconds": 1}], measured={"seconds": bad})
    assert duration(settings, [{"seconds": 10}, {"seconds": None}])["slowest"] == "seat 0"
    low, exp, high = decisions(Settings(players=2)), decisions(Settings(players=4)), decisions(Settings(players=6))
    assert low[1] < exp[1] < high[1]


@T
def test_pacebook_failed_write_keeps_memory_and_escapes_collisions(tmp_path, monkeypatch):
    book = PaceBook(tmp_path / "p.json")
    book.add("a|b", "c", 10, 20)
    book.add("a", "b|c", 10, 40)
    assert book.seconds("a|b", "c") == 2.0 and book.seconds("a", "b|c") == 4.0
    with mock.patch("os.replace", side_effect=OSError("full")):
        book.add("a|b", "c", 10, 40)  # write fails: memory keeps the new state, by design
    assert book.seconds("a|b", "c") == 3.0
    book.add("a|b", "c", 10, 60)  # a working write heals the file, from the kept memory (20 asked, 60 s)
    assert PaceBook(tmp_path / "p.json").seconds("a|b", "c") == 4.0


# ------------------------------------------------------------------ models


@T
def test_models_identity_survives_removal_restart_and_failed_save(tmp_path, monkeypatch):
    path = tmp_path / "m.json"
    book = ModelBook(path)
    mid = book.add("Name", "https://example.test", "model-x", key="secret", effort="low")
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.add("Other", "https://example.test", "model-y")
    assert [m["id"] for m in book.list()] == [mid]  # no phantom on a failed save
    book.remove(mid)
    assert book.identity(mid) == ("model-x", "low") and book.list() == []
    with pytest.raises(RuleError):
        book.remove(mid)
    assert ModelBook(path).identity(mid) == ("model-x", "low")
    assert book.identity(["unhashable"]) is None and book.identity(True) is None


@T
def test_models_old_file_without_gone_loads_and_bad_gone_is_filtered(tmp_path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"version": 1, "models": [
        {"id": "abc", "name": "Old", "url": "http://x", "model": "m-old", "key": "k",
         "effort": "low", "slots": 1, "cloud": False}]}), encoding="utf-8")
    assert ModelBook(path).identity("abc") == ("m-old", "low")
    data = json.loads(path.read_text())
    data["gone"] = {"gone1": {"model": "m-gone", "effort": 5}}
    path.write_text(json.dumps(data))
    assert ModelBook(path).identity("gone1") is None  # effort is not a string: not trusted


# ------------------------------------------------------------------ borders


@T
def test_border_taken_is_once_and_piling_on_taken_land_does_not_break():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[4] * 12)
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                                    "max_armies": 3, "borders": [1, 2]}, [], [], Recorder())
    pacts.on_captured(state, 1)
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [2]
    state.armies[1] = 8
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "active"  # taken land no longer counts, though still owned by seat 0 here
    state.armies[2] = 8
    pacts.on_turn_end(state, 1, Recorder())
    assert pact.status == "broken"


@T
def test_most_threatened_ignores_cap_on_taken_land():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[2, 2, 9, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                                    "max_armies": 3, "borders": [1]}, [], [], Recorder())
    dummy = Game.__new__(Game)
    assert dummy._most_threatened(state, 0, 3) == 0  # capped land 1: avoid breaking the pact
    pacts.on_captured(state, 1)
    # land 1 is still the most threatened (enemy 9 on land 2) and its cap no longer counts
    assert dummy._most_threatened(state, 0, 3) == 1


# ------------------------------------------------------------------ store


def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                dice or SecretDice(b"K" * 32))
    game_id = store.create(game, game.dice, {"counted": True})
    return store, game, game_id


@T
def test_store_export_import_fork_round_trip(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store.append(game_id, game, game.act(0, {"type": "place",
                                             "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]}))
    data = store.export(game_id)
    new_id = store.import_(data)
    imported, meta = store.load(new_id)
    assert meta["counted"] is False and len(imported.events) == len(game.events)
    assert store.import_(data) != new_id
    fork_id = store.fork(game_id, len(game.events))
    forked, fmeta = store.load(fork_id)
    assert fmeta["counted"] is False and [e["type"] for e in forked.events] == ["dice_changed"]
    assert store.append(fork_id, forked, forked.act(0, {"type": "end_turn"})) is None
    with pytest.raises(SaveError):
        store.fork(game_id, 999)


@T
def test_store_import_refuses_cuts_and_edited_meta(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    data = store.export(game_id)
    for cut in (10, len(data) // 2, len(data) - 10):
        with pytest.raises(SaveError):
            store.import_(data[:cut])
    doc = json.loads(data)
    doc["meta"]["counted"] = False  # meta edited, hash no longer matches
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    assert len(store.list()) == 1


@T
def test_store_import_accepts_missing_hashes_like_older_saves(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    doc = json.loads(store.export(game_id))
    doc.pop("meta_hash", None)
    for snap in doc["snapshots"]:
        snap.pop("hash", None)
    assert store.import_(json.dumps(doc).encode()) != game_id


@T
def test_store_concurrent_set_meta_and_thoughts_order(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    threads = [threading.Thread(target=store.set_meta, args=(game_id,), kwargs={f"k{i}": i}) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert {f"k{i}": i for i in range(8)}.items() <= store.meta(game_id).items()
    store.add_thoughts(game_id, [{"no": 2, "seat": 0, "turn_no": 0, "kind": "diary", "text": "late"},
                                 {"no": 1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "early"}])
    assert [t["text"] for t in store.thoughts(game_id)] == ["early", "late"]


@T
def test_store_set_meta_on_damaged_meta_raises_save_error(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    con = sqlite3.connect(store.path)
    con.execute("UPDATE games SET meta = ? WHERE id = ?", ("not json", game_id))
    con.commit()
    con.close()
    with pytest.raises(SaveError):
        store.set_meta(game_id, recorded=True)


@T
def test_token_vault_failed_write_keeps_memory_by_design(tmp_path):
    vault = TokenVault(tmp_path / "tok.json")
    assert vault.set_game("g1", hash_token("aaa"), {0: hash_token("seat")})
    with mock.patch("os.replace", side_effect=OSError("full")):
        assert vault.set_game("g1", hash_token("bbb"), {}) is False
    assert vault.get("g1")["host"] == hash_token("bbb")  # decided, not a finding
    assert TokenVault(tmp_path / "tok.json").get("g1")["host"] == hash_token("aaa")


# ------------------------------------------------------------------ server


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


def _make_llm_game(server, model_id):
    status, game = server.request(
        "POST", "/api/games",
        {"settings": {"players": 2, "territories": 12, "regions": 3, "messages_per_turn": 0,
                      "public_messages_per_turn": 0, "pacts": False, "talk_question": False},
         "seats": [{"kind": "llm", "name": "Ann", "model_id": model_id},
                   {"kind": "bot", "bot": "greedy", "name": "Bob"}]},
        token=server.admin)
    assert status == 201, game
    return game


@T
def test_server_restart_with_removed_model_restores_paused_then_refuses_resume(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        data = tmp_path / "data"
        server = _Running(data)
        try:
            _, added = server.request("POST", "/api/models", token=server.admin,
                                      body={"name": "pretend", "url": pretend.url, "model": "pretend-good"})
            game = _make_llm_game(server, added["id"])
            assert server.request("POST", f"/api/games/{game['id']}/pause",
                                  token=game["host_token"])[0] == 200
            server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)
            assert server.request("POST", f"/api/games/{game['id']}/stop",
                                  token=game["host_token"])[0] == 200
        finally:
            server.stop()
        # after a restart the old token restores the game, paused, with no model for seat 0
        server = _Running(data)
        try:
            status, view = server.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
            status, body = server.request("POST", f"/api/games/{game['id']}/continue",
                                          token=game["host_token"])
            assert status == 409 and body["error"]["code"] == "model_gone", body
            status, _ = server.request("POST", f"/api/games/{game['id']}/replace",
                                       {"seat": 0, "spec": {"kind": "bot", "name": "Ann", "bot": "greedy"}},
                                       token=game["host_token"])
            assert status == 200
            assert server.request("POST", f"/api/games/{game['id']}/continue",
                                  token=game["host_token"])[0] == 200
        finally:
            server.stop()
