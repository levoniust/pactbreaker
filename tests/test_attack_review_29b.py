"""Attack review, round 29, part B (newest changes, back end only).

Subjects: the last twelve commits touching src/pactbreaker outside web
(git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm): the
mid-turn-reach fixes (before_attack / record_reach, plague.py, engine.py),
the signing-turn rule (signed_turn / fail_since / took_since), reachable
in the signing turn (in_reach / pacts.sign), _fog_clear_to, _freed,
drawn-land overlap, elo / Scoreboard, series / tournament / setup_of,
runner new_person and save-failure retry, estimate.py, models identity /
_gone, border_lands / taken / on_captured, _model_gone /
_refuse_without_model, and saved games (export, import, fork, continue,
damaged / cut-off files, full disk at every write). Only the findings of
docs/ATTACK-REVIEW-28A.md and docs/ATTACK-REVIEW-28B.md were read.
No src/ file is changed. No strict xfail: every probe below passed
through the real code, so no proven mistake was found this round.
Every test is @pytest.mark.timeout(30) and runs in well under a second;
servers use port 0 and no live stream is read.
"""
from __future__ import annotations

import json
import os
import threading
import time
from unittest import mock

import pytest

from pactbreaker import maps as maps_mod
from pactbreaker import pacts, plague, series as series_mod, views
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.elo import Scoreboard
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook, decisions
from pactbreaker.model import RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer, Handler
from pactbreaker.store import SaveError, Store, TokenVault, hash_token
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _place(game, seat=None):
    seat = game.state.turn.seat if seat is None else seat
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})


def _finish_turn(game):
    seat = game.state.turn.seat
    if game.state.phase.value == "reinforce":
        _place(game, seat)
    if game.state.phase.value == "attack":
        game.act(seat, {"type": "end_attacks"})
    if game.state.phase.value == "move":
        game.act(seat, {"type": "end_turn"})


# ------------------------------------------------------------------ signing turn / reach

@T
def test_signing_turn_empty_land_capture_is_not_a_try_against_the_target():
    # Seat 0 signs a joint target against seat 1, then takes empty land 2
    # (defender None). A capture of empty land is not an attack on seat 1,
    # so took_since stays False and no try is recorded.
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, None, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 3, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0
    assert pact.took_since is False and pact.fail_since == 1.0
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_reach_recorded_after_capturing_an_empty_land_beside_the_target():
    # At signing, seat 0 owns only land 0 (not beside target land 2).
    # Capturing empty land 1 in ATTACK makes land 2 reachable: record_reach
    # after the capture must mark it, so ending the turn without attacking
    # the target settles as a break at the deadline, not neutral.
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, None, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == []  # not beside the target at signing
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].reachable == [0]  # new land 1 lies beside land 2
    for _ in range(20):
        if game.state.round > 2 or game.state.phase.value == "over":
            break
        _finish_turn(game)
    pact = game.state.pacts[0]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[0].pacts_broken == 1


@T
def test_signing_turn_pre_signing_capture_does_not_set_fail_since():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0  # a capture, before any pact
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.fail_since == 1.0 and pact.took_since is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_final_plague_loss_overflow_guard():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, plague_first=2, plague_growth=1.5, final_plague_round=1)
    state.round = 5000  # 1.5**4999 overflows a float
    assert plague._final_loss(state) == 10**9


# ------------------------------------------------------------------ fog

@T
def test_fog_collect_armies_left_partner_sees_far_seat_does_not():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99, fog=True)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    # Ceasefire with a stake on land 0; collected at the end of this turn.
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                           "stakes": {"0": 2, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    _finish_turn(game)
    assert game.state.pacts[-1].collected
    left = {seat: [e["data"] for e in views.events_for(game.events, seat) if e["type"] == "armies_left"]
            for seat in (0, 1, 2, 99)}
    assert left[0] and left[0][0]["territories"]  # the owner sees the number
    assert left[1] and left[1][0]["territories"]  # the ceasefire partner sees it too
    assert left[2][0]["territories"]  # seat 2 owns land 4, next to land 0
    assert left[99][0]["territories"] == []  # an outsider sees none of it


# ------------------------------------------------------------------ _freed

def _staked_state(armies0=10):
    return make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                      armies_map={0: armies0, 1: 2, 2: 10, 3: 2, 4: 2, 5: 2, 6: 2, 7: 2, 8: 2, 9: 2, 10: 2, 11: 2})


@T
def test_freed_replacement_conserves_armies_and_sweetener_is_not_freed():
    state = _staked_state()
    rec = Recorder()
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False,
             "stakes": {"0": 4, "1": 0}, "sweeteners": {"0": 2, "1": 0}}
    old = pacts.sign(state, 0, 1, terms, [{"territory": 0, "armies": 6}], [], rec)
    assert state.armies[0] == 10 and state.reserved(0) == 6
    # Reuse the freed stake (4) plus 2 more; the old sweetener (2) is paid to
    # seat 1 at once. Board + reserve must still add up to the original 10.
    new = pacts.sign(state, 0, 1, {**terms, "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                     [{"territory": 0, "armies": 6}], [], rec)
    assert new.stakes[0] == [[0, 6]] and state.armies[0] == 8 and state.reserved(0) == 6
    assert state.players[1].reserve == 2 and old.status == "ended"
    assert state.armies[0] + state.players[1].reserve == 10
    # A sweetener is not freed: asking for a new sweetener on top of the full
    # stake leaves fewer than 1 army besides reservations and is refused.
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {**terms, "stakes": {"0": 6, "1": 0}, "sweeteners": {"0": 2, "1": 0}},
                   [{"territory": 0, "armies": 8}], [], rec)
    assert new.status == "active" and state.armies[0] == 8 and state.reserved(0) == 6


# ------------------------------------------------------------------ borders

@T
def test_on_captured_via_empty_land_marks_border_taken():
    # A named land that has become empty (e.g. by the plague) is still a
    # land that changes hands when walked into: the empty-land capture path
    # (_attack_empty -> _finish_attack -> on_captured) marks it taken.
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, None, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    _place(game)
    from pactbreaker.model import Pact
    game.state.pacts.append(Pact(
        id=0, a=0, b=1, signed_round=1, last_round=4,
        terms={"kind": "shared_border", "rounds": 3, "secret": False,
               "max_armies": 3, "borders": [2, 3], "stakes": {}, "sweeteners": {}}))
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})  # empty land
    assert game.state.pacts[-1].taken == [2]
    assert pacts.border_lands(game.state.pacts[-1]) == [3]


# ------------------------------------------------------------------ maps

def _square(cx, cy, half=10):
    return [[cx - half, cy - half], [cx + half, cy - half], [cx + half, cy + half], [cx - half, cy + half]]


def _map_with(polys):
    return {"name": "Test", "lands": [
        {"name": f"L{i}", "region": 0, "x": 50.0, "y": 50.0, "polygon": poly}
        for i, poly in enumerate(polys)], "regions": [{"name": "R"}], "sea": []}


@T
def test_check_map_far_point_1e308_refused_quickly():
    polys = [_square(50, 50), _square(90, 50), _square(50, 90), _square(90, 90),
             _square(200, 200)]
    polys[0] = [[0.0, 0.0], [1e308, 0.0], [1e308, 1.0], [0.0, 1.0]]
    problems = maps_mod.check_map(_map_with(polys))
    assert problems and any("outside the map" in p or "huge number" in p for p in problems)


@T
def test_check_map_touching_squares_fine_identical_reversed_overlaps():
    touching = [_square(50, 50), _square(70, 50), _square(50, 70), _square(70, 70), _square(50, 90), _square(70, 90)]
    assert not maps_mod.check_map(_map_with(touching))
    dup = [_square(50, 50), list(reversed(_square(50, 50))), _square(70, 50),
           _square(50, 70), _square(70, 70), _square(50, 90)]
    assert any("overlap" in p for p in maps_mod.check_map(_map_with(dup)))


# ------------------------------------------------------------------ elo

@T
def test_scoreboard_duplicate_setup_across_groups_counts_each_duel_once(tmp_path):
    board = Scoreboard(tmp_path / "sb.json")
    board.record({"ranking": [["A", "B"], ["A", "C"]], "id": "g1"})
    rows = {r["setup"]: r for r in board.table()}
    # A_i vs A_j: same setup, skipped. A_i vs C: A wins. B vs A_j: B wins.
    # B vs C: B wins. Each A seat ties with its own group (B, then C).
    assert (rows["A"]["wins"], rows["A"]["losses"], rows["A"]["ties"]) == (1, 1, 2)
    assert (rows["B"]["wins"], rows["B"]["losses"], rows["B"]["ties"]) == (2, 0, 1)
    assert (rows["C"]["wins"], rows["C"]["losses"], rows["C"]["ties"]) == (0, 2, 1)


@T
def test_scoreboard_failed_write_rolls_back_memory_and_retry_works(tmp_path, monkeypatch):
    board = Scoreboard(tmp_path / "sb.json")
    with mock.patch("os.replace", side_effect=OSError("full disk")):
        with pytest.raises(OSError):
            board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    assert board.table() == [] and not (tmp_path / "sb.json").exists()
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    assert {r["setup"]: r["games"] for r in board.table()} == {"A": 1, "B": 1}


# ------------------------------------------------------------------ estimate

@T
def test_decisions_grow_with_map_size():
    assert decisions(Settings(players=2, territories=12)) < decisions(Settings(players=2, territories=60))


@T
def test_pace_book_bool_counts_are_ignored(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("m", "xhigh", True, 10.0)
    book.add("m", "xhigh", 10, True)
    assert book.seconds("m", "xhigh") is None
    book.add("m", "xhigh", 10, 100.0)
    assert book.seconds("m", "xhigh") == 10.0


# ------------------------------------------------------------------ models

@T
def test_model_readd_gets_new_id_and_old_identity_survives(tmp_path):
    book = ModelBook(tmp_path / "models.json")
    old = book.add("M", "http://127.0.0.1:1/v1", "model-x", effort="")
    assert book.identity(old) == ("model-x", "")
    book.remove(old)
    new = book.add("M", "http://127.0.0.1:1/v1", "model-x", effort="")
    assert new != old
    assert book.identity(old) == ("model-x", "") and book.identity(new) == ("model-x", "")
    assert [e["id"] for e in book.list()] == [new]
    assert ModelBook(tmp_path / "models.json").identity(old) == ("model-x", "")


# ------------------------------------------------------------------ runner

class _FlakyStore:
    """Fails the `fail_on`-th append only."""

    def __init__(self, fail_on):
        self.calls = 0
        self.fail_on = fail_on

    def append(self, game_id, game, events):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []


@T
def test_submit_second_save_failure_rolls_back_and_retry_works():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    store = _FlakyStore(fail_on=2)
    runner = Runner(game, [{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}], store, "g1")
    due, land = game.state.turn.armies_due, game.state.owned(0)[0]
    runner.submit(0, {"type": "place", "placements": [{"territory": land, "armies": due}]}, len(game.events))
    assert game.state.phase.value == "attack"
    before = len(game.events)
    with pytest.raises(RuleError) as excinfo:
        runner.submit(0, {"type": "end_attacks"}, before)
    assert excinfo.value.code == "save_failed"
    assert len(game.events) == before and game.state.phase.value == "attack"
    assert runner.submit(0, {"type": "end_attacks"}, before) == []  # end_attacks emits no events
    assert game.state.phase.value == "move"


@T
def test_new_person_leaves_other_seat_deadline_alone():
    settings = Settings(players=2, start_pool=0, final_plague_round=0)
    game = _new(settings, [0] * 6 + [1] * 6, [0, 1], SecretDice(b"K" * 32))
    runner = Runner(game, [{"kind": "person", "name": "A", "time_limit": 60},
                           {"kind": "person", "name": "B", "time_limit": 60}], None, None)
    runner.start()
    try:
        deadline = time.monotonic() + 5
        while not any(k[0] == 0 for k in runner._deadlines) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(k[0] == 0 for k in runner._deadlines)
        seat0_deadline = next(v for k, v in runner._deadlines.items() if k[0] == 0)
        runner.new_person(0)
        assert not any(k[0] == 0 for k in runner._deadlines)
        deadline = time.monotonic() + 5
        while not any(k[0] == 0 for k in runner._deadlines) and time.monotonic() < deadline:
            time.sleep(0.01)
        fresh = next(v for k, v in runner._deadlines.items() if k[0] == 0)
        assert fresh != seat0_deadline
    finally:
        runner.stop()


# ------------------------------------------------------------------ series

class _FakeGame:
    def __init__(self, settings):
        self.state = type("S", (), {
            "players": [type("P", (), {"seat": i, "rank": i + 1,
                                       "pacts_kept": 0, "pacts_broken": 0})()
                        for i in range(settings.players)], "owner": [0] * 4})()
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
    return _FakeRunner(_FakeGame(settings))


@T
def test_series_truncated_last_line_is_replayed_once_and_not_rated_twice(tmp_path):
    folder = tmp_path / "ser"
    board = Scoreboard(tmp_path / "sb.json")
    entrants = [{"name": "A", "model_id": "m1"}, {"name": "B", "model_id": "m2"}]
    games = series_mod.schedule([7], entrants, 2, [{}])
    series_mod.Series(folder, games, Settings(players=2), _make_runner,
                      scoreboard=board, setup_of=lambda e: e["model_id"]).run()
    path = folder / "results.jsonl"
    assert len(path.read_text().splitlines()) == 2
    data = path.read_bytes()
    path.write_bytes(data[:len(data) - 20])  # crash mid-append: last line cut off
    series_mod.Series(folder, games, Settings(players=2), _make_runner,
                      scoreboard=board, setup_of=lambda e: e["model_id"]).run()
    assert len(path.read_text().splitlines()) == 2
    assert {r["setup"]: r["games"] for r in board.table()} == {"m1": 2, "m2": 2}


# ------------------------------------------------------------------ store

def _store_game(tmp_path, dice=None):
    store = Store(tmp_path / "games.db")
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], dice or SecretDice(b"K" * 32))
    game_id = store.create(game, game.dice, {"seats": []})
    return store, game, game_id


@T
def test_fork_after_append_carries_thoughts_restamped_and_source_untouched(tmp_path):
    store, game, game_id = _store_game(tmp_path)
    events = game.act(0, {"type": "place",
                          "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    store.append(game_id, game, events)
    store.add_thoughts(game_id, [{"no": len(game.events), "seat": 0, "turn_no": 0,
                                  "kind": "diary", "text": "keep me"}])
    fork_id = store.fork(game_id, len(game.events))
    forked, meta = store.load(fork_id)
    assert meta["counted"] is False and [e["type"] for e in forked.events] == ["dice_changed"]
    assert store.thoughts(fork_id) == [{"no": 1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "keep me"}]
    assert len(store.load(game_id)[0].events) == len(game.events)


@T
def test_token_vault_short_write_loops_and_completes(tmp_path):
    vault = TokenVault(tmp_path / "tokens.json")
    real_write = os.write

    def short(fd, data):
        return real_write(fd, data[:3])  # a nearly full disk takes only a part

    with mock.patch("os.write", side_effect=short):
        assert vault.set_game("g1", hash_token("secret"), {0: hash_token("seat")})
    assert vault.get("g1")["host"] == hash_token("secret")
    assert json.loads((tmp_path / "tokens.json").read_text())["games"]["g1"]["host"] == hash_token("secret")


# ------------------------------------------------------------------ server: gone models

@T
def test_gone_cloud_model_stays_model_less_in_saved_resolve(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Cloud", "https://example.test/v1", "cloud-model", cloud=True, effort="high")
        server.book.remove(mid)
        handler = Handler.__new__(Handler)
        handler.server = server
        seats = [{"kind": "llm", "name": "C", "model_id": mid}]
        assert handler._model_gone(seats[0]) and not handler._is_cloud(mid)
        assert "model" not in handler._resolve_deferred(seats)[0]
        assert "model" not in handler._resolve_models(seats, None, saved=True)[0]
        with pytest.raises(RuleError):
            handler._resolve_models(seats, None)  # a fresh create must refuse it
    finally:
        server.server_close()
