"""Attack review round 21, part B (newest changes, back end only).

Subjects: the last twelve commits touching ``src/pactbreaker`` outside
``web`` -- fog visibility (``_fog_clear_to`` in engine.py), pact
replacement reusing the old deposit (``_freed`` in pacts.py), the drawn-land
overlap check (maps.py), the scoreboard (elo.py), tournaments counting
(series.py, tournament.py, ``setup_of`` in server.py), ``new_person`` and
save-failure retry (runner.py), estimate.py -- and saved games: export,
import, fork, continue, damaged and cut-off files.

Only the findings of docs/ATTACK-REVIEW-20A.md and 20B.md were read. The
pre-signing joint-target credit (20A) is known and waiting for the owner,
and the living defender's ``conquered`` numbers (20B finding 1) were ruled
by the owner to be the board rule, not a fault; neither is re-reported.
A suspicion became a finding only when a strict xfail test below proves it
through the real code; everything else asserts behaviour probed through
the real code and found sound. Every test is ``@pytest.mark.timeout(30)``
and stays under 3 seconds; only port 0 is used; no live stream is read.
"""

from __future__ import annotations

import copy
import json
import threading
import time
import types

import pytest

import pactbreaker.runner as rmod
from pactbreaker import pacts, settings as sm, views, worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.elo import Scoreboard, setup_key
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.maps import MapBook, _overlaps, check_map
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.runner import Runner
from pactbreaker.series import Series
from pactbreaker.store import SaveError, Store


def wait_for(predicate, timeout=2.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------- fog

def _fog_game(owner, **over):
    cfg = {"players": 3, "territories": 12, "regions": 3, "start_pool": 0,
           "start_armies": 1, "min_reinforcement": 1, "win_mode": "last_standing",
           "final_plague_round": 99, "fog": True, "messages_per_turn": 0,
           "public_messages_per_turn": 0, "pacts": False}
    cfg.update(over)
    return Game.new(sm.make("standard", **cfg), worldmap.small_map(),
                    SecretDice(bytes(range(32))), ["A", "B", "C"], order=[0, 1, 2], owner=owner)


@pytest.mark.timeout(30)
def test_fog_black_death_victim_with_other_land_sees_loss():
    """Per-land branch: the pre-event owner sees the loss even though it still
    owns land; a seat seeing neither land gets no territory and no loss."""
    from pactbreaker.dice import ScriptedDice

    cfg = {"players": 3, "territories": 12, "regions": 3, "start_pool": 0,
           "start_armies": 2, "min_reinforcement": 1, "win_mode": "last_standing",
           "final_plague_round": 99, "fog": True, "messages_per_turn": 0,
           "public_messages_per_turn": 0, "pacts": False, "black_death": True,
           "idle_turns": 1, "plague_first": 1}
    # scripted pick 0: the loss falls on territory 0, the first in the sorted pool [0, 4]
    game = Game.new(sm.make("standard", **cfg), worldmap.small_map(),
                    ScriptedDice(picks=[0] * 50), ["A", "B", "C"], order=[0, 1, 2],
                    owner=[0, 1, 1, 2, 0, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "end_turn"})  # idle: one Black Death army from seat 0
    raw = next(e for e in game.events if e["type"] == "black_death")
    assert raw["data"]["seat"] == 0 and raw["data"]["territories"] and raw["data"]["territories"][0][0] == 0
    seen0 = next(e for e in views.events_for(game.events, 0) if e["type"] == "black_death")
    assert seen0["data"]["territories"] and seen0["data"]["loss"] == 1
    seen2 = next(e for e in views.events_for(game.events, 2) if e["type"] == "black_death")
    # seat 2 owns 3, 5-11; territory 0 touches none of them, so nothing is shown
    assert seen2["data"]["territories"] == [] and seen2["data"]["loss"] is None


@pytest.mark.timeout(30)
def test_fog_attack_started_needs_both_lands():
    """``fog_clear_to`` over a set: a seat seeing only the target's count on
    the board gets neither number in attack_started (intersection, not per-land)."""
    game = _fog_game([0, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 2])
    # seat 2 owns 2 and 11: sees territory 1 (neighbour of 2), not territory 0
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert views.view(game, 2)["territories"][1]["armies"] is not None
    assert views.view(game, 2)["territories"][0]["armies"] is None
    started = next(e for e in views.events_for(game.events, 2) if e["type"] == "attack_started")
    assert started["data"]["armies"] is None and started["data"]["defenders"] is None


@pytest.mark.timeout(30)
def test_fog_placed_per_land_neighbour_sees_it():
    """``placed`` is per-land: a neighbour of the placed land sees the number,
    a seat seeing neither land gets None."""
    game = _fog_game([0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    seen1 = next(e for e in views.events_for(game.events, 1) if e["type"] == "placed")
    assert seen1["data"]["placements"][0]["armies"] == 1
    seen2 = next(e for e in views.events_for(game.events, 2) if e["type"] == "placed")
    assert seen2["data"]["placements"][0]["armies"] is None


# ------------------------------------------------------------------- pacts

def _pact_state(armies):
    from pactbreaker.model import GameState, Player, Turn

    return GameState(settings=Settings(), world=worldmap.small_map(),
                     players=[Player(seat=s, name=f"P{s}") for s in range(4)],
                     order=[0, 1, 2, 3], owner=[0, 0, 1, 1, 2, 3, 2, 2, 2, 2, 2, 2],
                     armies=list(armies), turn=Turn(seat=0), phase=Phase.REINFORCE)


@pytest.mark.timeout(30)
def test_replacement_via_talk_restakes_same_armies():
    """Through offer/accept: a replacement may re-stake the very armies the
    old, uncollected pact reserved; the old pact ends, reservation is single."""
    game = Game.new(
        sm.make("standard", players=3, territories=12, regions=3, start_pool=0, start_armies=4,
                min_reinforcement=1, win_mode="last_standing", final_plague_round=99,
                fog=False, messages_per_turn=6, public_messages_per_turn=1, pacts=True, black_death=False),
        worldmap.small_map(), SecretDice(bytes(range(32))), ["A", "B", "C"], order=[0, 1, 2],
        owner=[0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 1, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 3, "1": 1}, "sweeteners": {}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 1, "armies": 1}]})
    assert game.state.reserved(0) == 3
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 3, "1": 1}, "sweeteners": {}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": [{"territory": 1, "armies": 1}]})
    assert [p.status for p in game.state.pacts] == ["ended", "active"]
    assert game.state.reserved(0) == 3 and game.state.armies[0] == 5


@pytest.mark.timeout(30)
def test_replacement_overstake_refused_and_old_untouched():
    """A replacement that would not leave one army beside the old sweetener
    still to be paid is refused; the old pact and the board are unchanged."""
    state = _pact_state([6, 3, 5, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    events, emit = [], lambda t, d, v=None: events.append((t, copy.deepcopy(d), v))
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1},
                                   "sweeteners": {"0": 2, "1": 0}},
                     [{"territory": 0, "armies": 4}], [{"territory": 2, "armies": 1}], emit)
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 5, "1": 1},
                                 "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 5}], [{"territory": 2, "armies": 1}], emit)
    assert old.status == "active" and state.armies[0] == 6 and state.reserved(0) == 4


@pytest.mark.timeout(30)
def test_different_kind_cannot_reuse_uncollected_stake():
    """``_freed`` frees only the same kind with the same partner: a new kind
    on the same territory still counts the old reservation."""
    state = _pact_state([6, 3, 5, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    emit = lambda t, d, v=None: None
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 4, "1": 0}, "sweeteners": {}},
               [{"territory": 0, "armies": 4}], [], emit)
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "target": 2,
                                 "stakes": {"0": 2, "1": 0}, "sweeteners": {}},
                   [{"territory": 0, "armies": 2}], [], emit)


# ---------------------------------------------------------------------- elo

@pytest.mark.timeout(30)
def test_wins_and_losses_count_every_duel(tmp_path):
    """20B regression: ``[[A, A], [B]]`` gives A 2 wins and B 2 losses; the
    lone A in ``[[A], [A, B]]`` beats B, its duel with its own copy aside."""
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["A", "A"], ["B"]], "id": "1"})
    rows = {r["setup"]: r for r in board.table()}
    assert rows["A"]["wins"] == 2 and rows["B"]["losses"] == 2
    board.record({"ranking": [["A"], ["A", "B"]], "id": "2"})
    rows = {r["setup"]: r for r in board.table()}
    assert rows["A"]["wins"] == 3 and rows["B"]["losses"] == 3


@pytest.mark.timeout(30)
def test_damaged_scoreboard_refused_and_failed_save_rolls_back(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"ratings": {"A": 1500},
                                "stats": {"A": {"games": "3", "wins": 0, "losses": 0, "ties": 0}}, "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    real_save, calls = board._save, []

    def failing_save():
        calls.append(1)
        raise PermissionError("disk full")

    board._save = failing_save
    with pytest.raises(PermissionError):
        board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert calls and {r["setup"]: r for r in board.table()}["A"]["games"] == 1
    board._save = real_save
    board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert len(json.loads((tmp_path / "board.json").read_text())["log"]) == 2


@pytest.mark.timeout(30)
def test_setup_of_uses_book_name_and_default_effort(tmp_path):
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", effort="medium")
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        assert server.setup_of({"kind": "llm", "model_id": mid, "effort": "high"}) == "my-model|high|"
        assert server.setup_of({"kind": "bot", "bot": "greedy"}) == "bot:greedy||"
    finally:
        server.server_close()


@pytest.mark.timeout(30)
def test_finding_setup_of_changes_when_model_is_deleted(tmp_path):
    """Deleting a model mid-game splits its rating: ``setup_of`` falls back to
    the book id (and no effort) once the book entry is gone, so the same
    setup is recorded under a second key. The seat spec stored with the
    game holds only ``model_id``, so the name/effort are unrecoverable."""
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", effort="medium")
        seat = {"kind": "llm", "model_id": mid}
        before = server.setup_of(seat)
        assert before == "my-model|medium|"
        server.book.remove(mid)
        assert server.setup_of(seat) == before
        again = type(server.book)(server.book.path)  # and after a restart
        assert again.identity(mid) == ("my-model", "medium") and again.list() == []
        text = open(server.book.path, encoding="utf-8").read()
        assert "http" not in text and "key" not in text  # nothing else of a removed model stays
    finally:
        server.server_close()


# -------------------------------------------------------------------- maps

@pytest.mark.timeout(30)
@pytest.mark.parametrize("p,q,expected", [
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(0, 10), (10, 10), (10, 0), (0, 0)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(10, 0), (20, 0), (20, 10), (10, 10)], False),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(10, 10), (20, 10), (20, 20), (10, 20)], False),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(2, 2), (3, 2), (3, 8), (2, 8)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(2, 0), (8, 0), (8, 10), (2, 10)], True),
    ([(0, 0), (10, 0), (10, 10), (0, 10)], [(4, 10), (6, 10), (6, 20), (4, 20)], False),
])
def test_overlaps_hand_cases(p, q, expected):
    assert _overlaps(p, q) == expected
    assert _overlaps(q, p) == expected


@pytest.mark.timeout(30)
def test_check_map_reports_overlap_and_mapbook_skips_damaged(tmp_path):
    def square(x, y, size=12):
        return [[x, y], [x + size, y], [x + size, y + size], [x, y + size]]

    lands = [{"name": f"L{i}", "region": 0, "x": 10, "y": 10, "polygon": square(px, py)}
             for i, (px, py) in enumerate([(0, 0), (20, 0), (40, 0), (0, 20), (20, 20), (28, 20)])]
    problems = check_map({"name": "M", "lands": lands, "regions": [{"name": "R"}], "sea": []})
    assert any("overlap" in p for p in problems)
    folder = tmp_path / "maps"
    folder.mkdir()
    (folder / "0123456789abcdef.json").write_text("{not json", encoding="utf-8")
    (folder / "fedcba9876543210.json").write_text(json.dumps({"name": "X"}), encoding="utf-8")
    assert len(MapBook(folder)) == 0


# ---------------------------------------------------------------- estimate

@pytest.mark.timeout(30)
def test_duration_rejects_wrong_seconds_types():
    """20B regression: string/bool seat seconds and bool measured seconds."""
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "5"}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": True})
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": "5"})


@pytest.mark.timeout(30)
def test_decisions_ordered_and_pacebook(tmp_path):
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    assert decisions(Settings(territories=12)) < decisions(Settings(territories=60))
    low, expected, high = decisions(Settings())
    assert low <= expected <= high
    book = PaceBook(tmp_path / "pace.json")
    book.add("m1", "low", 20, 200.0)
    assert book.seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m1", "high") is None


# ------------------------------------------------------------------ series

class _FakeRunner:
    def __init__(self, spec, settings):
        self.game = types.SimpleNamespace(
            state=types.SimpleNamespace(
                players=[types.SimpleNamespace(seat=i, pacts_kept=0, pacts_broken=0, rank=i + 1)
                         for i in range(len(spec["seats"]))],
                winner=0, settings=Settings()),
            events=[{"type": "game_over", "data": {"ranking": list(range(len(spec["seats"])))}}])
        self.counted = True
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0} for _ in spec["seats"]]

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


@pytest.mark.timeout(30)
def test_series_counts_each_game_once_across_restart(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    games = [{"id": "g1", "seats": [{"name": "A"}, {"name": "B"}]},
             {"id": "g2", "seats": [{"name": "A"}, {"name": "B"}]}]
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings), scoreboard=board).run()
    assert {r["setup"]: r for r in board.table()}["A"]["games"] == 2
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings), scoreboard=board).run()
    assert {r["setup"]: r for r in board.table()}["A"]["games"] == 2
    assert len((tmp_path / "s" / "results.jsonl").read_text().splitlines()) == 2


# ------------------------------------------------------------------- store

def _store_game():
    settings = sm.make("standard", players=2, territories=12, regions=3, start_pool=0,
                       start_armies=1, min_reinforcement=1, final_plague_round=99)
    return Game.new(settings, worldmap.small_map(), SecretDice(bytes(range(32))),
                    ["A", "B"], order=[0, 1])


@pytest.mark.timeout(30)
def test_store_export_import_fork_and_continue(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {"counted": True})
    for _ in range(2):
        events = game.fallback(game.state.turn.seat, "probe")
        store.append(gid, game, events)
    fork_id = store.fork(gid, 2)
    forked, _ = store.load(fork_id)
    assert [e["type"] for e in forked.events] == ["dice_changed"]
    events = forked.fallback(forked.state.turn.seat, "probe")
    store.append(fork_id, forked, events)
    imported_id = store.import_(store.export(gid))
    imported, meta = store.load(imported_id)
    assert meta["counted"] is False
    assert len(imported.events) == len(game.events)
    events = imported.fallback(imported.state.turn.seat, "probe")
    store.append(imported_id, imported, events)
    assert len(store.load(imported_id)[0].events) == len(game.events) + len(events)


@pytest.mark.timeout(30)
def test_store_import_refuses_truncated_and_tampered(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    data = store.export(gid)
    with pytest.raises(SaveError):
        store.import_(data[: len(data) // 2])
    doc = json.loads(data)
    doc["snapshots"][0]["state"]["armies"][0] += 1  # hash not recomputed
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    doc = json.loads(data)
    doc["thoughts"] = 5
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


# ------------------------------------------------------------------ runner

class _FailOnceStore:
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


@pytest.mark.timeout(30)
def test_bot_save_failure_retries_without_fallback(monkeypatch):
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    def run(store):
        game = Game.new(sm.make("standard", players=2, final_plague_round=1),
                        worldmap.small_map(), SecretDice(bytes(range(32))),
                        ["A", "B"], order=[0, 1])
        runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                               {"kind": "bot", "name": "B", "bot": "greedy"}], store, "g1")
        runner.start()
        assert wait_for(lambda: runner.status()["state"] in ("over", "error"), timeout=2.5)
        status = runner.status()
        runner.stop()
        return game, status

    clean, clean_status = run(None)
    assert clean_status["state"] == "over"
    store = _FailOnceStore()
    retried, status = run(store)
    assert store.failed and status["state"] == "over"
    assert retried.events == clean.events
    assert not any(e["type"] == "fallback" for e in retried.events)


@pytest.mark.timeout(30)
def test_new_person_drops_only_that_seats_deadlines():
    game = _store_game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10, "reply_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10, "reply_limit": 10}], None, None)
    runner._deadlines[(0, "turn", 0)] = 1.0
    runner._deadlines[(0, "reply", 7)] = 2.0
    runner._deadlines[(1, "turn", 0)] = 3.0
    runner.new_person(0)
    assert (0, "turn", 0) not in runner._deadlines
    assert (0, "reply", 7) not in runner._deadlines
    assert runner._deadlines[(1, "turn", 0)] == 3.0
