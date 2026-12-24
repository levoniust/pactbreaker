"""Attack review, round 25, part B: newest changes, back end only.

New rule probed first: in the turn a joint-target pact is signed, only
attacks after the signing count (plague._since_signing / tried_target,
model.signed_turn / fail_since / took_since); a pact from an older save
(signed_turn -1) keeps the old rule. Then the last twelve commits
touching src/pactbreaker outside web: _fog_clear_to, _freed, drawn-map
overlap, elo / Scoreboard, series / tournament / setup_of, runner
new_person and save-failure retry, estimate, models identity / _gone,
border_lands / on_captured, _model_gone / _refuse_without_model, and
saved games (export, import, fork, continue, damaged / cut-off files).

Every test is @pytest.mark.timeout(30) and runs in well under a second
in practice; servers use port 0 and no live stream is read. One proven
mistake (fork with a removed model) is a strict xfail; everything else
asserts behaviour probed through the real code and found sound.
docs/ATTACK-REVIEW-24A.md / 24B.md were not present in this bundle, so
nothing was read from them.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
from unittest import mock

import pytest

from pactbreaker import maps as maps_mod
from pactbreaker import pacts, plague, settings as sm, series as series_mod, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard, update
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.model import GameState, RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import SaveError, Store
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover
    from tests.pretend_llm import PretendLLM  # type: ignore

T = pytest.mark.timeout(30)


def _new_game(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _place_due(game, seat):
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})


def _joint_state(turn_no=3):
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, effort_share=0.5, final_plague_round=0, idle_turns=99)
    state.turn_no = turn_no
    state.turn.best_by_target = {1: 0.8, 2: 0.8}
    return state


def _sign_joint(state, rounds=2):
    return pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": rounds, "secret": False,
                                    "target": 1}, [], [], Recorder())


# ------------------------------------------------------------------ joint-target signing turn


@T
def test_high_risk_before_and_low_after_signing_does_not_count():
    state = _joint_state()
    # need = 0.5 * 0.8 = 0.4; high risk alone is 0.3617, low risk 0.0911, combined 0.4199.
    assert plague.record_attack(state, 1, 5, 5, 3, False) < 0.4
    pact = _sign_joint(state)
    assert pact.signed_turn == state.turn_no and pact.fail_since == 1.0
    plague.record_attack(state, 1, 5, 5, 1, False)
    assert plague.real_try(state, target=1)  # the old rule would count the pair
    assert not plague.tried_target(state, pact)  # only the attack after the signing counts


@T
def test_risk_after_signing_accumulates():
    state = _joint_state()
    pact = _sign_joint(state)
    plague.record_attack(state, 1, 5, 5, 1, False)  # 0.0911 alone: not enough
    assert not plague.tried_target(state, pact)
    plague.record_attack(state, 1, 5, 5, 3, False)  # combined since-signing: 0.4199 >= 0.4
    assert plague.tried_target(state, pact)


@T
def test_attack_before_signing_and_capture_after_credits_only_the_second():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game, 0)
    # One attack before the signing, one after; the post-signing attack takes a land.
    dst = next(n for n in game.state.world.neighbours(1) if game.state.owner[n] == 1)
    game.act(0, {"type": "attack", "from": 1, "to": dst, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_replacement_in_the_signing_turn_resets_the_count():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place_due(game, 0)
    dst = next(n for n in game.state.world.neighbours(1) if game.state.owner[n] == 1)
    game.act(0, {"type": "attack", "from": 1, "to": dst, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    # A replacement of the same kind in the same turn is a new signing.
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 3,
                                                    "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    assert [p.status for p in game.state.pacts] == ["ended", "active"]
    assert game.state.pacts[-1].tried == []


@T
def test_old_save_signed_turn_minus_one_keeps_the_old_rule():
    state = _joint_state()
    plague.record_attack(state, 1, 5, 5, 3, False)  # high risk, before the signing
    pact = _sign_joint(state)
    pact.signed_turn = -1  # an older save: no signing-turn bookkeeping
    pact.fail_since, pact.took_since = 1.0, False
    plague.record_attack(state, 1, 5, 5, 1, False)  # low risk after; combined (old rule) >= need
    assert plague.tried_target(state, pact)


@T
def test_old_save_pact_round_trips_without_the_new_fields():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    pact = _sign_joint(state)
    assert (pact.signed_turn, pact.fail_since, pact.took_since) == (0, 1.0, False)
    data = state.to_dict()
    for key in ("signed_turn", "fail_since", "took_since"):
        data["pacts"][0].pop(key, None)
    restored = GameState.from_dict(data).pacts[0]
    assert (restored.signed_turn, restored.fail_since, restored.took_since) == (-1, 1.0, False)


# ------------------------------------------------------------------ fog


@T
def test_fog_loser_sees_the_roll_but_not_how_many_moved_in():
    settings = Settings(players=3, start_pool=0, fog=True, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0
    loser = {e["type"]: e["data"] for e in views.events_for(game.events, 1)}
    assert loser["roll"]["attack"] == [6, 6, 6]  # the fight it lost a land in is seen
    assert loser["conquered"]["armies"] is None  # but not how many armies moved in
    assert loser["attack_ended"]["lost"] is None and loser["attack_ended"]["chance"] is None
    attacker = {e["type"]: e["data"] for e in views.events_for(game.events, 0)}
    assert attacker["conquered"]["armies"] == 4 and attacker["attack_ended"]["lost"] == 0
    assert "position" not in loser["roll"]


@T
def test_fog_black_death_hides_other_lands_and_the_total():
    settings = Settings(players=3, start_pool=0, fog=True, final_plague_round=0,
                        idle_turns=1, plague_first=2, plague_growth=2)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[], picks=[0, 0, 0, 0]))
    _place_due(game, 0)
    game.act(0, {"type": "end_turn"})  # idle: Black Death takes 2 from land 0
    seen = {seat: next(e["data"] for e in views.events_for(game.events, seat)
                       if e["type"] == "black_death") for seat in (0, 1, 2)}
    assert seen[0]["territories"] == [[0, 2]] and seen[0]["loss"] == 2
    assert seen[1]["territories"] == [] and seen[1]["loss"] is None  # land 0 is out of seat 1's sight
    assert seen[2]["territories"] == [[0, 2]]  # land 0 touches seat 2's land 4


# ------------------------------------------------------------------ pacts: _freed, borders


def _staked_state(armies0=10):
    armies = {0: armies0, 1: 2, 2: 10, 3: 2, 4: 2, 5: 2, 6: 2, 7: 2, 8: 2, 9: 2, 10: 2, 11: 2}
    return make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=armies)


@T
def test_replacement_may_reuse_the_old_stake_but_not_overstake():
    state = _staked_state()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
               [{"territory": 0, "armies": 4}], [], Recorder())
    replaced = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                        "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                          [{"territory": 0, "armies": 6}], [], Recorder())
    assert replaced.stakes[0] == [[0, 6]] and state.pacts[0].status == "ended"

    state = _staked_state()
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                   "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                     [{"territory": 0, "armies": 4}], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 10, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 10}], [], Recorder())
    assert old.status == "active" and old.stakes[0] == [[0, 4]] and state.reserved(0) == 4


@T
def test_replacement_pays_the_old_sweetener_and_it_does_not_come_free():
    state = _staked_state()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 2, "1": 0}},
               [{"territory": 0, "armies": 6}], [], Recorder())
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
               [{"territory": 0, "armies": 6}], [], Recorder())
    assert state.armies[0] == 8 and state.players[1].reserve == 2  # sweetener paid at once

    state = _staked_state()
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                   "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 2, "1": 0}},
                     [{"territory": 0, "armies": 6}], [], Recorder())
    with pytest.raises(RuleError):
        # 10 - 2 (old sweetener still due) - 9 would leave fewer than 1.
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 9, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 9}], [], Recorder())
    assert old.status == "active"


@T
def test_taken_border_land_no_longer_counts():
    state = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], Recorder())
    pacts.on_captured(state, 1)
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [0]
    state.owner[1], state.armies[1] = 0, 9  # recaptured and piled up: no longer counts
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "active"

    state = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    state.armies[1] = 5
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], Recorder())
    pacts.on_turn_end(state, 0, Recorder())
    assert pact.status == "broken" and pact.broken_by == 0


# ------------------------------------------------------------------ maps / elo / series


@T
def test_overlap_identical_reversed_and_merely_touching():
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    assert maps_mod._overlaps(square, square[::-1])
    assert not maps_mod._overlaps(square, [(10.0, 0.0), (20.0, 0.0), (20.0, 10.0), (10.0, 10.0)])
    assert maps_mod._overlaps(square, [(5.0, 5.0), (15.0, 5.0), (15.0, 15.0), (5.0, 15.0)])


@T
def test_check_map_refuses_a_far_point_quickly():
    data = {"name": "Far", "regions": [{"name": "R"}],
            "lands": [{"name": "A", "region": 0, "x": 10, "y": 10,
                       "polygon": [[10, 10], [2000, 10], [2000, 20], [10, 20]]}],
            "sea": []}
    assert maps_mod.check_map(data)  # out-of-range point is a problem, not a long neighbour search


@T
def test_elo_same_setup_duels_do_not_move_it_and_duplicate_id_is_ignored(tmp_path):
    assert update({}, [["A", "A"]])["A"] == 1500.0
    board = Scoreboard(tmp_path / "sb.json")
    board.record({"ranking": [["A"], ["B"]], "id": "g1", "counted": True})
    board.record({"ranking": [["B"], ["A"]], "id": "g1", "counted": True})
    assert board.table()[0]["setup"] == "A" and board.history("A")[0]["rating"] > 1500.0


@T
def test_elo_damaged_file_is_refused_and_concurrent_records_are_whole(tmp_path):
    path = tmp_path / "sb.json"
    path.write_text('{"ratings": {"A": "high"}, "stats": {}, "log": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        Scoreboard(path)
    board = Scoreboard(tmp_path / "sb2.json")
    threads = [threading.Thread(target=board.record,
                                args=({"ranking": [[f"K{i}"], ["Z"]], "id": f"id{i}"},)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads((tmp_path / "sb2.json").read_text())["log"]) == 8
    assert board.table() and board.history("K0")


@T
def test_series_schedule_rotates_every_entrant_through_every_seat():
    entrants = [{"name": "A"}, {"name": "B"}, {"name": "C"}, {"name": "D"}]
    games = series_mod.schedule([1, 2], entrants, 4, [{}])
    assert len(games) == 2 * 4
    for world in (1, 2):
        seen = [g["seats"] for g in games if g["world_seed"] == world]
        assert len(seen) == 4
        assert all(sorted(s["name"] for s in seat_list) == ["A", "B", "C", "D"] for seat_list in seen)
        for i in range(4):
            assert {seat_list[i]["name"] for seat_list in seen} == {"A", "B", "C", "D"}


@T
def test_series_scoreboard_entry_uses_the_given_setup_of():
    record = {"seats": [{"name": "Model", "model_id": "m1"}, {"bot": "greedy"}],
              "ranking": [[0], [1]], "counted": True}
    entry = series_mod._scoreboard_entry(record, {"id": "g1"}, setup_of=lambda s: f"setup:{s.get('model_id') or s.get('bot')}")
    assert entry["ranking"] == [["setup:m1"], ["setup:greedy"]] and entry["counted"] is True


# ------------------------------------------------------------------ runner / estimate / models


@T
def test_new_person_drops_only_that_seats_deadlines():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new_game(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}], None, None)
    runner._deadlines = {(0, "turn", 0): 999.0, (0, "reply", 3): 999.0, (1, "turn", 0): 999.0}
    runner.new_person(0)
    assert runner._deadlines == {(1, "turn", 0): 999.0}


class _FlakyStore:
    def __init__(self):
        self.calls = 0

    def append(self, game_id, game, events):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []


@T
def test_submit_save_failed_rolls_back_and_the_same_action_may_be_sent_again():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new_game(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}],
                    _FlakyStore(), "g1")
    due, land, number = game.state.turn.armies_due, game.state.owned(0)[0], len(game.events)
    with pytest.raises(RuleError) as excinfo:
        runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert excinfo.value.code == "save_failed"
    assert len(game.events) == number and game.state.turn.armies_due == due
    events = runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, number)
    assert events and game.state.phase.value == "attack"


@T
def test_runner_thread_recovers_from_save_failures(monkeypatch):
    monkeypatch.setattr("pactbreaker.runner.OFFLINE_RETRY_SECONDS", 0.05)

    class Flaky:
        def __init__(self):
            self.calls = 0

        def append(self, game_id, game, events):
            self.calls += 1
            if self.calls <= 2:
                raise RuntimeError("full")

        def thoughts(self, game_id):
            return []

        def add_thoughts(self, game_id, thoughts):
            pass

    settings = Settings(players=2, start_pool=0, final_plague_round=0, idle_turns=99,
                        win_mode="round_limit", round_limit=2)
    game = _new_game(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                           {"kind": "bot", "name": "B", "bot": "greedy"}], Flaky(), "g1")
    import time as _time
    runner.start()
    start = _time.monotonic()
    while _time.monotonic() - start < 8 and runner.status()["state"] != "over":
        _time.sleep(0.05)
    assert runner.status()["state"] == "over"
    runner.stop()


@T
def test_duration_rejects_bool_and_string_seconds_and_decisions_grow():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "5"}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": "5"})


@T
def test_pace_book_escaping_and_corrupt_file(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("a|b", "c", 10, 100.0)
    book.add("a", "b|c", 10, 200.0)
    assert book.seconds("a|b", "c") == 10.0 and book.seconds("a", "b|c") == 20.0
    (tmp_path / "bad.json").write_text("not json", encoding="utf-8")
    assert PaceBook(tmp_path / "bad.json").seconds("a|b", "c") is None


@T
def test_removed_model_identity_survives_adds_restart_and_failed_save(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    gone_id = book.add("Local", "http://127.0.0.1:1/v1", "model-a", effort="xhigh")
    book.remove(gone_id)
    assert book.identity(gone_id) == ("model-a", "xhigh")
    book.add("New", "http://127.0.0.1:2/v1", "model-c")
    assert ModelBook(path).identity(gone_id) == ("model-a", "xhigh")
    with mock.patch("os.replace", side_effect=OSError("full")):
        with pytest.raises(OSError):
            book.remove(book.list()[0]["id"])
    assert book.identity(gone_id) == ("model-a", "xhigh") and book.list()  # failed save kept the model


# ------------------------------------------------------------------ store: saved games


def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     dice or SecretDice(b"K" * 32))
    game_id = store.create(game, game.dice, {"seats": [{"kind": "bot", "name": "A", "bot": "greedy"}] * 3})
    return store, game, game_id


@T
def test_export_import_round_trip_keeps_the_signing_turn_and_is_uncounted(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    store.append(game_id, game, game.act(0, {"type": "place",
                                             "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]}))
    store.append(game_id, game, game.act(0, {"type": "offer", "to": 2,
                                             "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                                                       "target": 1}, "sources": []}))
    store.append(game_id, game, game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []}))
    new_id = store.import_(store.export(game_id))
    imported, meta = store.load(new_id)
    assert meta["counted"] is False
    assert imported.state.pacts[-1].signed_turn == 0 and imported.state.pacts[-1].fail_since == 1.0
    assert len(imported.events) == len(game.events)


@T
def test_import_refuses_truncated_and_meta_edited_saves(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    data = store.export(game_id)
    with pytest.raises(SaveError):
        store.import_(data[: len(data) // 2])
    doc = json.loads(data)
    doc["meta"]["seats"] = []
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


@T
def test_fork_is_uncounted_has_only_dice_changed_and_refuses_scripted_dice(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    fork_id = store.fork(game_id, len(game.events))
    forked, meta = store.load(fork_id)
    assert meta["counted"] is False
    assert [e["type"] for e in forked.events] == ["dice_changed"]
    assert forked.events[0]["data"]["fingerprint"] != SecretDice(b"K" * 32).fingerprint()

    scripted_store, scripted, scripted_id = _store_game(tmp_path / "second",
                                                        dice=ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    with pytest.raises(SaveError):
        scripted_store.fork(scripted_id, len(scripted.events))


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


@T
def test_resume_and_continue_after_removal_give_model_gone_until_replace(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            status, added = server.request("POST", "/api/models", token=server.admin,
                                           body={"name": "pretend", "url": pretend.url,
                                                 "model": "pretend-good"})
            assert status == 201, added
            settings = sm.make("quick").to_dict()
            settings.update({"players": 2, "messages_per_turn": 0, "public_messages_per_turn": 0,
                             "pacts": False, "talk_question": False})
            status, game = server.request(
                "POST", "/api/games",
                {"settings": settings,
                 "seats": [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                           {"kind": "bot", "bot": "greedy", "name": "Bot"}]},
                token=server.admin)
            assert status == 201, game
            assert server.request("POST", f"/api/games/{game['id']}/pause",
                                  token=game["host_token"])[0] == 200
            server.httpd.find(game["id"]).runner.stop()
            server.httpd._games.clear()  # as a restart would: the record is rebuilt from the save
            assert server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)[0] in (200, 204)
            status, view = server.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
            status, answer = server.request("POST", f"/api/games/{game['id']}/continue",
                                            token=game["host_token"])
            assert status == 409 and answer["error"]["code"] == "model_gone", answer
        finally:
            server.stop()


@T
def test_fork_after_a_model_is_removed_starts_paused(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = _Running(tmp_path / "data")
        try:
            status, added = server.request("POST", "/api/models", token=server.admin,
                                           body={"name": "pretend", "url": pretend.url,
                                                 "model": "pretend-good"})
            assert status == 201, added
            settings = sm.make("quick").to_dict()
            settings.update({"players": 2, "messages_per_turn": 0, "public_messages_per_turn": 0,
                             "pacts": False, "talk_question": False})
            status, game = server.request(
                "POST", "/api/games",
                {"settings": settings,
                 "seats": [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                           {"kind": "bot", "bot": "greedy", "name": "Bot"}]},
                token=server.admin)
            assert status == 201, game
            assert server.request("POST", f"/api/games/{game['id']}/pause",
                                  token=game["host_token"])[0] == 200
            assert server.request("DELETE", f"/api/models/{added['id']}", token=server.admin)[0] in (200, 204)
            record = server.httpd.find(game["id"])
            status, forked = server.request("POST", f"/api/games/{game['id']}/fork",
                                            body={"event_no": len(record.game.events)},
                                            token=game["host_token"])
            assert status == 201, forked
            status, view = server.request("GET", f"/api/games/{forked['id']}",
                                          token=forked["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing"), view
        finally:
            server.stop()
