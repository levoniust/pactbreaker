"""Attack review round 19, part B (newest changes, back end only).

Subjects: the overlap check of drawn lands in ``maps.py``, the scoreboard
file and record in ``elo.py``, tournaments that now count on the scoreboard
(``series.py``, ``tournament.py``, ``setup_of`` in ``server.py``),
``new_person`` and the retry after a failed save in ``runner.py``,
``estimate.py`` (``PaceBook``), and saved games (export, import, fork,
continue, damaged and cut-off files, a full disk at every write).

Read first: ``docs/PLAN.md`` sections 2 and 3, all of ``docs/CONTRACTS.md``,
then ``src/pactbreaker/model.py``. Only the findings of
``docs/ATTACK-REVIEW-18A.md`` and ``docs/ATTACK-REVIEW-18B.md`` were read.
No ``src/`` file was changed. A suspicion became a finding only when a
strict xfail test proves it through the real code; everything else asserts
behaviour probed through the real code and found sound. Every test is
``@pytest.mark.timeout(30)`` and stays under 3 seconds; ports are port 0.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import types

import pytest

import pactbreaker.runner as rmod
from pactbreaker import settings as sm, worldgen, worldmap
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game
from pactbreaker.elo import START_RATING, Scoreboard, update
from pactbreaker.estimate import PaceBook, decisions, duration
from pactbreaker.maps import MapBook, _overlaps, check_map
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.runner import Runner
from pactbreaker.series import Series, schedule
from pactbreaker.store import SaveError, Store


def wait_for(predicate, timeout=2.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------- maps.py

def _sq(x0, y0, w=10, h=10):
    return [(float(x0), float(y0)), (float(x0 + w), float(y0)),
            (float(x0 + w), float(y0 + h)), (float(x0), float(y0 + h))]


@pytest.mark.timeout(30)
@pytest.mark.parametrize("p,q,expected", [
    (_sq(0, 0), _sq(10, 0), False),          # share a full edge only
    (_sq(0, 0), _sq(10, 10), False),         # touch at one point only
    (_sq(0, 0), _sq(0, 10), False),          # share a horizontal edge only
    (_sq(0, 0), _sq(5, 5), True),            # partial overlap
    (_sq(0, 0), _sq(9.95, 0), True),         # thin 0.05 strip of overlap
    (_sq(0, 0), _sq(2, 2, 4, 4), True),      # one land inside another
    (_sq(0, 0), [(2, 0), (8, 0), (8, 4), (2, 4)], True),  # inside, touching one edge
    (_sq(0, 0), _sq(0, 0)[::-1], True),      # identical, drawn the other way round
    (_sq(0, 0), [(0, 0), (5, 0), (10, 0), (10, 10), (0, 10)], True),  # identical, extra collinear point
    (_sq(0, 0), [(10, 2), (20, 2), (20, 12), (10, 12)], False),  # share a partial edge only
    (_sq(0, 0), [(5, -5), (15, -5), (15, 5), (5, 5)], True),     # T-junction protruding in
])
def test_overlaps_touching_is_not_overlapping_but_area_is(p, q, expected):
    """The rewritten overlap check: disjoint interiors pass, shared area fails."""
    assert _overlaps(p, q) is expected
    assert _overlaps(q, p) is expected


@pytest.mark.timeout(30)
def test_check_map_accepts_a_worldgen_world_as_a_drawn_map():
    """Voronoi cells from worldgen share polygon segments; check_map must not call them overlaps."""
    st = Settings(shape="continent", territories=30, regions=6, players=4)
    world = worldgen.generate(st, worldgen.encode(st, 1))
    data = {"name": "W",
            "lands": [{"name": t.name, "region": t.region, "x": t.x, "y": t.y,
                       "polygon": [list(p) for p in t.polygon]} for t in world.territories],
            "regions": [{"name": r.name} for r in world.regions],
            "sea": [[a, b] for a, b in world.sea_edges]}
    assert check_map(data) == []


@pytest.mark.timeout(30)
def test_mapbook_skips_a_file_whose_check_crashes(tmp_path):
    """A damaged file on disk is skipped at start, never fatal (MapBook docstring)."""
    with open(tmp_path / "0123456789abcdef.json", "w", encoding="utf-8") as handle:
        json.dump({"name": "Bad", "lands": "not-a-list", "regions": []}, handle)
    assert MapBook(tmp_path).list() == []


# --------------------------------------------------------------------- elo.py

@pytest.mark.timeout(30)
@pytest.mark.parametrize("ranking", [[["A"], ["A"]], [["A", "A"]], [["A"]]])
def test_first_game_between_identical_setups_counts(tmp_path, ranking):
    """Round-18 fix, re-probed: no rating change, but the game is recorded once."""
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": ranking, "id": "first"})
    rows = board.table()
    assert len(rows) == 1 and rows[0]["setup"] == "A"
    assert rows[0]["games"] == 1 and rows[0]["rating"] == pytest.approx(START_RATING)
    assert rows[0]["wins"] == rows[0]["losses"] == rows[0]["ties"] == 0


@pytest.mark.timeout(30)
def test_record_rolls_back_when_the_write_fails(tmp_path, monkeypatch):
    """A failed _save leaves memory and file exactly as they were; the retry lands once."""
    path = tmp_path / "board.json"
    board = Scoreboard(path)
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    real_save = board._save
    calls = {"n": 0}

    def failing_save():
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("disk full")
        return real_save()

    monkeypatch.setattr(board, "_save", failing_save)
    with pytest.raises(PermissionError):
        board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert board.table()[0]["games"] == 1
    assert len(json.loads(path.read_text())["log"]) == 1
    board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert len(json.loads(path.read_text())["log"]) == 2
    assert board.table()[0]["games"] == 2


@pytest.mark.timeout(30)
def test_record_in_a_read_only_directory_rolls_back(tmp_path):
    """Same rollback through a real failed write, not a stub."""
    data = tmp_path / "data"
    data.mkdir()
    board = Scoreboard(data / "board.json")
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    os.chmod(data, 0o555)
    try:
        with pytest.raises(OSError):
            board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    finally:
        os.chmod(data, 0o755)
    assert board.table()[0]["games"] == 1
    assert len(json.loads((data / "board.json").read_text())["log"]) == 1
    board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert board.table()[0]["games"] == 2


@pytest.mark.timeout(30)
def test_update_is_zero_sum_and_keeps_unknown_keys(tmp_path):
    assert update({}, [["A"], ["B"]]) == {"A": pytest.approx(1512.0), "B": pytest.approx(1488.0)}
    out = update({"A": 1600.0}, [["A", "B"], ["C"]])
    assert set(out) == {"A", "B", "C"} and sum(out.values()) == pytest.approx(1600.0 + 2 * START_RATING)


# ------------------------------------------------------------------ estimate.py

@pytest.mark.timeout(30)
def test_pacebook_survives_a_failed_write_and_keeps_its_memory(tmp_path):
    """17B fix: after a failed write, seconds() still answers from memory and the next
    add builds on it instead of discarding it."""
    data = tmp_path / "data"
    data.mkdir()
    book = PaceBook(data / "pace.json")
    os.chmod(data, 0o555)
    try:
        book.add("m", "low", 20, 40.0)
    finally:
        os.chmod(data, 0o755)
    assert book.seconds("m", "low") == pytest.approx(2.0)
    book.add("m", "low", 20, 40.0)
    assert json.loads((data / "pace.json").read_text())["m|low"] == [40.0, 80.0]
    assert PaceBook(data / "pace.json").seconds("m", "low") == pytest.approx(2.0)


@pytest.mark.timeout(30)
def test_pacebook_two_instances_sequentially_keep_each_others_adds(tmp_path):
    first, second = PaceBook(tmp_path / "pace.json"), PaceBook(tmp_path / "pace.json")
    first.add("m1", "low", 20, 200.0)
    second.add("m2", "low", 20, 400.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(tmp_path / "pace.json").seconds("m2", "low") == pytest.approx(20.0)


@pytest.mark.timeout(30)
def test_decisions_grow_with_players_map_and_messages():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    assert decisions(Settings(territories=12)) < decisions(Settings(territories=60))
    assert decisions(Settings(messages_per_turn=0)) < decisions(Settings(messages_per_turn=6))


@pytest.mark.timeout(30)
def test_duration_rejects_bool_seconds():
    """PROVEN MISTAKE (estimate.py:197-204): ``float(True)`` is accepted as 1 second,
    so ``{"seconds": true}`` silently estimates a one-second decision instead of
    being refused as the wrong type, unlike every numeric field in settings.py."""
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": True}])


# ------------------------------------------------------------ server.setup_of

@pytest.mark.timeout(30)
def test_setup_of_uses_the_models_default_effort_when_the_seat_gives_none(tmp_path):
    """PROVEN MISTAKE (server.py:2936-2946, ``GameServer.setup_of``): a seat with no
    explicit effort plays at the model's book effort (``book.open`` with
    ``effort=None``), and ``GameServer._effort`` already knows that, but
    ``setup_of`` keys it as ``""``. The same model at the same real level
    therefore splits into two scoreboard entries, ``my-model||`` and
    ``my-model|medium|``, in ordinary games and in tournaments alike."""
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", effort="medium")
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        assert server.setup_of({"kind": "llm", "model_id": mid, "effort": "medium"}) == "my-model|medium|"
        assert server.setup_of({"model_id": mid}) == "my-model|medium|"
    finally:
        server.server_close()


# ------------------------------------------------------------------- runner.py

def _person_game(**over):
    cfg = {"players": 2, "final_plague_round": 2, "talk_question": False,
           "messages_per_turn": 2, "public_messages_per_turn": 1, "pacts": False}
    cfg.update(over)
    return Game.new(sm.make("standard", **cfg), worldmap.small_map(),
                    SecretDice(bytes(range(32))), ["P0", "P1"], order=[0, 1])


def _place(runner, game, seat):
    assert wait_for(lambda: runner.status()["state"] == "waiting"
                    and runner.status().get("seat") == seat)
    runner.submit(seat, {"type": "place",
                         "placements": [{"territory": game.state.owned(seat)[0],
                                         "armies": game.state.turn.armies_due}]},
                  len(game.events))


@pytest.mark.timeout(30)
def test_new_person_resets_a_reply_deadline_not_only_a_turn_deadline():
    """``new_person`` drops deadlines of every kind for the seat, so a rejoining
    player gets a fresh reply limit, not the remainder of the old one."""
    game = _person_game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10, "reply_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10, "reply_limit": 1.0}],
                    None, None)
    runner.start()
    try:
        _place(runner, game, 0)
        _place(runner, game, 1)
        _place(runner, game, 0)
        runner.submit(0, {"type": "message", "to": 1, "text": "hi"}, len(game.events))
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 1)
        time.sleep(0.4)
        runner.new_person(1)
        time.sleep(0.8)  # past the first player's 1.0 s deadline, 0.8 s for the new one
        assert runner.status()["state"] == "waiting" and runner.status()["seat"] == 1
        assert not any(e["type"] == "fallback" for e in game.events)
    finally:
        runner.stop()


@pytest.mark.timeout(30)
def test_new_person_for_another_seat_does_not_reset_the_waiting_players_deadline():
    game = _person_game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 1.0},
                           {"kind": "person", "name": "P1", "time_limit": 5}], None, None)
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 0)
        time.sleep(0.6)
        runner.new_person(1)  # a different seat joins: seat 0 keeps its clock
        time.sleep(0.6)
        assert any(e["type"] == "fallback" for e in game.events)
    finally:
        runner.stop()


class _FailOnceStore:
    def __init__(self, fail_on):
        self.fail_on = fail_on
        self.failed = False

    def append(self, game_id, game, events):
        if not self.failed and any(e["type"] == self.fail_on for e in events):
            self.failed = True
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []

    def add_thoughts(self, game_id, items):
        pass


def _bot_game(dice):
    return Game.new(sm.make("standard", players=2, final_plague_round=1),
                    worldmap.small_map(), dice, ["A", "B"], order=[0, 1])


def _run_bots(game, store, timeout=2.5):
    runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                           {"kind": "bot", "name": "B", "bot": "greedy"}], store, "g1")
    runner.start()
    end = time.monotonic() + timeout
    while time.monotonic() < end and runner.status()["state"] not in ("over", "error"):
        time.sleep(0.02)
    status = runner.status()
    runner.stop()
    return status


@pytest.mark.timeout(30)
@pytest.mark.parametrize("make_dice", [lambda: SecretDice(bytes(range(32))),
                                      lambda: ScriptedDice(rolls=[3, 1, 2, 4] * 200, picks=[0, 1] * 200)])
@pytest.mark.parametrize("fail_on", ["placed", "attack_started", "game_over"])
def test_bot_save_failure_retry_reproduces_the_clean_run(make_dice, fail_on, monkeypatch):
    """A failed save rolls the game back exactly, dice included: the retried run is
    event-for-event the run with no failure, and nothing falls back."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    clean_game = _bot_game(make_dice())
    _run_bots(clean_game, None)
    store = _FailOnceStore(fail_on)
    retried = _bot_game(make_dice())
    status = _run_bots(retried, store)
    assert store.failed and status["state"] == "over"
    assert retried.events == clean_game.events
    assert not any(e["type"] == "fallback" for e in retried.events)


@pytest.mark.timeout(30)
def test_person_submit_save_failure_twice_then_success(monkeypatch):
    class FailNTimes:
        def __init__(self, n):
            self.n, self.calls = n, 0

        def append(self, game_id, game, events):
            self.calls += 1
            if self.calls <= self.n:
                raise RuntimeError("disk full")

        def thoughts(self, game_id):
            return []

        def add_thoughts(self, game_id, items):
            pass

    game = _person_game()
    store = FailNTimes(2)
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10}], store, "g1")
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 0)
        action = {"type": "place", "placements": [{"territory": game.state.owned(0)[0],
                                                   "armies": game.state.turn.armies_due}]}
        for _ in range(2):
            with pytest.raises(RuleError) as caught:
                runner.submit(0, action, len(game.events))
            assert caught.value.code == "save_failed"
            assert len(game.events) == 2
        runner.submit(0, action, len(game.events))
        assert store.calls == 3
    finally:
        runner.stop()


# ------------------------------------------------------------------- series.py

class _FakeGame:
    def __init__(self, spec):
        self.state = types.SimpleNamespace(
            players=[types.SimpleNamespace(seat=i, pacts_kept=0, pacts_broken=0, rank=i + 1)
                     for i in range(len(spec["seats"]))],
            winner=0, settings=Settings())
        self.events = [{"type": "game_over", "seat": 0, "data": {"ranking": list(range(len(spec["seats"])))}}]


class _FakeRunner:
    def __init__(self, spec, settings):
        self.game = _FakeGame(spec)
        self.counted = True
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0} for _ in spec["seats"]]

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


@pytest.mark.timeout(30)
def test_series_counts_each_game_once_and_resume_does_not_recount(tmp_path):
    games = schedule([11], [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}], 2, [{}])
    board = Scoreboard(tmp_path / "board.json")

    def make(spec, settings):
        return _FakeRunner(spec, settings)

    series = Series(tmp_path / "series", games, Settings(players=2), make,
                    scoreboard=board, setup_of=lambda e: f"bot:{e['bot']}||")
    series.run()
    assert series.progress()["done"] == 2
    assert {row["setup"] for row in board.table()} == {"bot:greedy||", "bot:defender||"}
    assert sum(row["games"] for row in board.table()) == 4
    again = Series(tmp_path / "series", games, Settings(players=2), make,
                   scoreboard=board, setup_of=lambda e: f"bot:{e['bot']}||")
    again.run()
    assert sum(row["games"] for row in board.table()) == 4
    assert len(board._data["log"]) == 2


# --------------------------------------------------------------------- store.py

def _stored_game(tmp_path, players=4):
    game = Game.new(sm.make("standard", players=players), worldmap.small_map(),
                    SecretDice(secrets.token_bytes(32)), list("ABCD")[:players])
    store = Store(tmp_path / "s.db")
    gid = store.create(game, game.dice, {"counted": True})
    return store, game, gid


def _act_and_append(store, gid, game):
    from pactbreaker.bots import BOTS

    seat = game.awaiting()[0]["seat"]
    before = len(game.events)
    game.act(seat, BOTS["greedy"](seed=0).act(game, seat))
    store.append(gid, game, game.events[before:])


@pytest.mark.timeout(30)
def test_fork_only_at_a_snapshot_and_the_copy_continues(tmp_path):
    store, game, gid = _stored_game(tmp_path)
    for _ in range(3):
        _act_and_append(store, gid, game)
    snapshot_nos = {row[0] for row in
                    __import__("sqlite3").connect(tmp_path / "s.db").execute(
                        "SELECT event_no FROM snapshots WHERE game_id = ?", (gid,)).fetchall()}
    for event_no in range(0, len(game.events) + 1):
        if event_no in snapshot_nos:
            fork_id = store.fork(gid, event_no)
            forked, meta = store.load(fork_id)
            assert forked.events[0]["type"] == "dice_changed" and meta["counted"] is False
        else:
            with pytest.raises(SaveError):
                store.fork(gid, event_no)
    fork_id = store.fork(gid, len(game.events))
    forked, _ = store.load(fork_id)
    _act_and_append(store, fork_id, forked)
    assert store.import_(store.export(fork_id))  # the continued copy round-trips


@pytest.mark.timeout(30)
def test_import_rejects_tampered_state_and_dice_but_accepts_a_cut_off_file(tmp_path):
    store, game, gid = _stored_game(tmp_path)
    data = store.export(gid)

    def import_doc(mut):
        doc = json.loads(data)
        mut(doc)
        return store.import_(json.dumps(doc).encode())

    with pytest.raises(SaveError):
        import_doc(lambda d: d["snapshots"][-1]["state"].update(round=99))
    with pytest.raises(SaveError):
        import_doc(lambda d: d["snapshots"][-1]["dice"].update(key="00" * 32))
    with pytest.raises(SaveError):
        store.import_(data[: len(data) // 2])  # cut off in half
    assert store.import_(data)  # the untouched export still imports


@pytest.mark.timeout(30)
def test_old_save_without_hashes_still_loads_and_imports(tmp_path):
    store, game, gid = _stored_game(tmp_path)
    _act_and_append(store, gid, game)
    conn = __import__("sqlite3").connect(tmp_path / "s.db")
    conn.execute("UPDATE games SET meta_hash = NULL")
    conn.execute("UPDATE snapshots SET hash = NULL")
    conn.commit()
    conn.close()
    assert len(store.load(gid)[0].events) == len(game.events)
    assert store.import_(store.export(gid))


@pytest.mark.timeout(30)
def test_scripted_dice_fork_is_refused_not_mangled(tmp_path):
    game = Game.new(sm.make("standard", players=2), worldmap.small_map(),
                    ScriptedDice(rolls=[3] * 200, picks=[0] * 200), ["A", "B"], order=[0, 1])
    store = Store(tmp_path / "s.db")
    gid = store.create(game, game.dice, {})
    with pytest.raises(SaveError):
        store.fork(gid, len(game.events))
    assert store.import_(store.export(gid))  # export/import of scripted dice is fine


@pytest.mark.timeout(30)
def test_append_in_a_read_only_directory_writes_nothing(tmp_path):
    store, game, gid = _stored_game(tmp_path)
    os.chmod(tmp_path, 0o555)
    try:
        from pactbreaker.bots import BOTS

        seat = game.awaiting()[0]["seat"]
        before = len(game.events)
        game.act(seat, BOTS["greedy"](seed=0).act(game, seat))
        with pytest.raises(Exception):
            store.append(gid, game, game.events[before:])
    finally:
        os.chmod(tmp_path, 0o755)
    assert len(store.load(gid)[0].events) == 2  # only the creation events are in the file
