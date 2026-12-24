"""Attack review round 20, part B (newest changes, back end only).

Subjects: the last twelve commits touching ``src/pactbreaker`` outside
``web`` -- in particular fog visibility (``_fog_clear_to`` in engine.py),
pact replacement reusing the old deposit (``_freed`` in pacts.py), the
drawn-land overlap check (maps.py), the scoreboard (elo.py), tournaments
counting (series.py, tournament.py, ``setup_of`` in server.py),
``new_person`` and save-failure retry (runner.py), estimate.py -- and
saved games: export, import, fork, continue, damaged and cut-off files,
a full disk at every write. Only the findings of
docs/ATTACK-REVIEW-19A.md / 19B.md were read. No ``src/`` file changed.

A suspicion became a finding only when a strict xfail test below proves
it through the real code; everything else asserts behaviour probed
through the real code and found sound. Every test is
``@pytest.mark.timeout(30)`` and stays under 3 seconds; only port 0 is
used (one GameServer test); no live stream is read.
"""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import time
import types

import pytest

import pactbreaker.runner as rmod
from pactbreaker import pacts, settings as sm, views, worldmap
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


# --------------------------------------------------------------------- fog

def _fog_game(owner, rolls=(6, 1)):
    s = sm.make("standard", players=3, territories=12, regions=3, start_pool=0,
                start_armies=1, min_reinforcement=1, win_mode="last_standing",
                final_plague_round=99, fog=True, messages_per_turn=0,
                public_messages_per_turn=0, pacts=False)
    return Game.new(s, worldmap.small_map(), ScriptedDice(rolls=list(rolls)),
                    ["A", "B", "C"], order=[0, 1, 2], owner=owner)


@pytest.mark.timeout(30)
def test_fog_last_land_defender_sees_conquest():
    """19A regression: the seat that loses its last land sees conquered/attack_ended."""
    game = _fog_game([0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.players[1].alive is False
    events = [e for e in views.events_for(game.events, 1)
              if e["type"] in ("conquered", "attack_ended")]
    assert next(e for e in events if e["type"] == "conquered")["data"]["armies"] == 1
    ended = next(e for e in events if e["type"] == "attack_ended")
    assert ended["data"]["lost"] == 0 and ended["data"]["killed"] == 1


@pytest.mark.timeout(30)
def test_fog_third_seat_without_visibility_is_redacted():
    """A seat that sees neither land gets nulls for conquered/attack_ended, rolls dropped."""
    game = _fog_game([0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    # seat 2 owns only 10 and 11, which touch neither 0 nor 1
    events = [e for e in views.events_for(game.events, 2)
              if e["type"] in ("attack_started", "roll", "conquered", "attack_ended")]
    assert [e["type"] for e in events] == ["attack_started", "conquered", "attack_ended"]
    assert events[0]["data"]["armies"] is None
    assert events[1]["data"]["armies"] is None
    assert events[2]["data"]["killed"] is None
    # the spectator still sees the numbers
    assert next(e for e in views.events_for(game.events, None)
                if e["type"] == "conquered")["data"]["armies"] == 1


@pytest.mark.timeout(30)
def test_fog_a_living_defender_does_not_see_how_many_moved_into_the_lost_land():
    """Reported as a fault, but it is the rule of the board: the land is out of sight now, and the number that
    moved in is the number standing there. What the fight cost is known from the rolls, which the defender saw."""
    game = _fog_game([0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 1, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.players[1].alive
    events = {e["type"]: e["data"] for e in views.events_for(game.events, 1)}
    assert events["conquered"]["armies"] is None
    assert views.view(game, 1)["territories"][1]["armies"] is None  # the board says the same
    assert events["roll"]["defend_loss"] == 1 and events["roll"]["attack_loss"] == 0


# ------------------------------------------------------------------- pacts

def _state6(owners, armies, seats=4):
    from pactbreaker.model import GameState, Player, Turn

    return GameState(settings=Settings(), world=worldmap.small_map(),
                     players=[Player(seat=s, name=f"P{s}") for s in range(seats)],
                     order=list(range(seats)), owner=list(owners), armies=list(armies),
                     turn=Turn(seat=0), phase=Phase.REINFORCE)


def _recorder():
    events = []
    return events, lambda t, d, v=None: events.append((t, copy.deepcopy(d), v))


@pytest.mark.timeout(30)
def test_replacement_restakes_same_uncollected_armies():
    """19A regression: a replacement may re-stake the very armies the old pact reserved."""
    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    _events, emit = _recorder()
    pact = pacts.sign(state, 0, 1,
                      {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1},
                       "sweeteners": {"0": 0, "1": 1}},
                      [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    new = pacts.sign(state, 0, 1,
                     {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 2, "1": 1},
                      "sweeteners": {"0": 0, "1": 1}},
                     [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert pact.status == "ended" and new.status == "active"
    assert state.reserved(0) == 2 and state.reserved(2) == 2
    assert state.armies[2] == 3  # the old sweetener was paid on replacement
    assert state.players[0].reserve == 1


@pytest.mark.timeout(30)
def test_replacement_through_offer_and_accept():
    """The _freed check also holds on the talk path, not only direct sign()."""
    from pactbreaker import talk

    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    _e, emit = _recorder()
    pacts.sign(state, 0, 1,
               {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1},
                "sweeteners": {"0": 0, "1": 1}},
               [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    talk.make_offer(state, 0, 1,
                    {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 2, "1": 1},
                     "sweeteners": {"0": 0, "1": 1}},
                    [{"territory": 0, "armies": 2}], None, emit)
    talk.answer(state, 1, state.turn.open[0]["id"], "accept", None,
                [{"territory": 2, "armies": 2}], None, emit)
    assert [(p.id, p.status) for p in state.pacts] == [(0, "ended"), (2, "active")]
    assert state.reserved(0) == 2 and state.reserved(2) == 2


@pytest.mark.timeout(30)
def test_replacement_overstake_is_still_refused():
    """Freeing the old stake does not let the new one leave fewer than 1 army."""
    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    _e, emit = _recorder()
    pacts.sign(state, 0, 1,
               {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 0},
                "sweeteners": {"0": 1, "1": 0}},
               [{"territory": 0, "armies": 3}], [], emit)
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1,
                   {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 4, "1": 0},
                    "sweeteners": {"0": 0, "1": 0}},
                   [{"territory": 0, "armies": 4}], [], emit)
    assert state.pacts[0].status == "active"


# -------------------------------------------------------------------- maps

def _sq(x0, y0, w=10, h=10):
    return [(float(x0), float(y0)), (float(x0 + w), float(y0)),
            (float(x0 + w), float(y0 + h)), (float(x0), float(y0 + h))]


@pytest.mark.timeout(30)
@pytest.mark.parametrize("p,q,expected", [
    (_sq(0, 0), _sq(10, 0), False),
    (_sq(0, 0), _sq(10, 10), False),
    (_sq(0, 0), _sq(5, 5), True),
    (_sq(0, 0), _sq(9.95, 0), True),
    (_sq(0, 0), _sq(2, 2, 4, 4), True),
    (_sq(0, 0), _sq(0, 0)[::-1], True),
    (_sq(0, 0), [(0, 0), (5, 0), (10, 0), (10, 10), (0, 10)], True),
    (_sq(0, 0), [(10, 2), (20, 2), (20, 12), (10, 12)], False),
    (_sq(0, 0), [(5, -5), (15, -5), (15, 5), (5, 5)], True),
    (_sq(0, 0), [(20, 0), (30, 0), (30, 10), (20, 10)], False),
])
def test_overlaps_touching_is_not_area(p, q, expected):
    assert _overlaps(p, q) is expected
    assert _overlaps(q, p) is expected


@pytest.mark.timeout(30)
def test_mapbook_skips_damaged_file_and_keeps_valid(tmp_path):
    with open(tmp_path / "0123456789abcdef.json", "w", encoding="utf-8") as handle:
        json.dump({"name": "Bad", "lands": "not-a-list", "regions": []}, handle)
    assert MapBook(tmp_path).list() == []


# ---------------------------------------------------------------------- elo

@pytest.mark.timeout(30)
def test_update_zero_sum_and_identical_setups(tmp_path):
    assert update({}, [["A", "A"]]) == {"A": 1500.0}
    out = update({"A": 1600.0}, [["A", "B"], ["C"]])
    assert set(out) == {"A", "B", "C"} and sum(out.values()) == pytest.approx(1600.0 + 2 * START_RATING)


@pytest.mark.timeout(30)
def test_record_dedup_by_id_and_rollback_on_failed_save(tmp_path, monkeypatch):
    path = tmp_path / "board.json"
    board = Scoreboard(path)
    board.record({"ranking": [["A"], ["B"]], "id": "g1"})
    board.record({"ranking": [["B"], ["A"]], "id": "g1"})  # duplicate id: ignored
    assert len(json.loads(path.read_text())["log"]) == 1
    real_save = board._save

    def failing_save():
        raise PermissionError("disk full")

    monkeypatch.setattr(board, "_save", failing_save)
    with pytest.raises(PermissionError):
        board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert board.table()[0]["games"] == 1
    monkeypatch.setattr(board, "_save", real_save)
    board.record({"ranking": [["A"], ["B"]], "id": "g2"})
    assert len(json.loads(path.read_text())["log"]) == 2


@pytest.mark.timeout(30)
def test_damaged_scoreboard_file_is_refused(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"ratings": {"A": 1500},
                                "stats": {"A": {"games": "3", "wins": 0, "losses": 0, "ties": 0}},
                                "log": []}))
    with pytest.raises(ValueError):
        Scoreboard(path)


@pytest.mark.timeout(30)
def test_finding_wins_and_losses_count_duels():
    """update() counts duels pairwise; record()'s stats do not.

    [[A, A], [B]]: each A copy beats B, so A wins 2 and B loses 2 -- the
    code gives B only 1 loss. [[A], [A, B]]: the lone A beats B (its duel
    with its own copy is skipped), so A wins 1 -- the code gives A 0,
    because A also appears in the losing group.
    """
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        b = Scoreboard(f"{d}/b.json")
        b.record({"ranking": [["A", "A"], ["B"]], "id": "1"})
        rows = {r["setup"]: r for r in b.table()}
        assert rows["A"]["wins"] == 2 and rows["B"]["losses"] == 2
        b.record({"ranking": [["A"], ["A", "B"]], "id": "2"})
        rows = {r["setup"]: r for r in b.table()}
        assert rows["A"]["wins"] == 3 and rows["B"]["losses"] == 3


# ------------------------------------------------------- series / setup_of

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
    assert board.table()[0]["games"] == 2
    Series(tmp_path / "s", games, Settings(players=2),
           lambda spec, settings: _FakeRunner(spec, settings), scoreboard=board).run()
    assert board.table()[0]["games"] == 2  # restart re-counts nothing
    assert len((tmp_path / "s" / "results.jsonl").read_text().splitlines()) == 2


@pytest.mark.timeout(30)
def test_schedule_rotates_every_entrant_through_every_seat():
    games = schedule([7], [{"name": "A"}, {"name": "B"}, {"name": "C"}], 2, [{}])
    assert len(games) == 3  # one rotation per entrant
    seen = {tuple(seat["name"] for seat in g["seats"]) for g in games}
    assert seen == {("A", "B"), ("B", "C"), ("C", "A")}
    assert len({g["id"] for g in games}) == 3


@pytest.mark.timeout(30)
def test_setup_of_uses_models_default_effort(tmp_path):
    """19B regression: no explicit effort keys the seat at the book effort."""
    from pactbreaker.server import GameServer

    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "my-model", effort="medium")
        assert server.setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"
        assert server.setup_of({"kind": "llm", "model_id": mid, "effort": "medium"}) == "my-model|medium|"
        assert server.setup_of({"model_id": mid}) == "my-model|medium|"
    finally:
        server.server_close()


# ------------------------------------------------------------------- runner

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
def test_new_person_resets_reply_deadline():
    """19B regression: new_person drops a reply deadline, not only a turn deadline."""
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
        time.sleep(0.8)  # past the first 1.0 s deadline, within the fresh one
        assert runner.status()["state"] == "waiting" and runner.status()["seat"] == 1
        assert not any(e["type"] == "fallback" for e in game.events)
    finally:
        runner.stop()


class _FailOnceStore:
    def __init__(self, fail_on):
        self.fail_on, self.failed = fail_on, False

    def append(self, game_id, game, events):
        if not self.failed and any(e["type"] == self.fail_on for e in events):
            self.failed = True
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []

    def add_thoughts(self, game_id, items):
        pass


@pytest.mark.timeout(30)
@pytest.mark.parametrize("fail_on", ["placed", "game_over"])
def test_bot_save_failure_retry_matches_clean_run(fail_on, monkeypatch):
    """A failed save rolls the game back exactly, dice included, and retries."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    def run_bots(store):
        game = Game.new(sm.make("standard", players=2, final_plague_round=1),
                        worldmap.small_map(), SecretDice(bytes(range(32))),
                        ["A", "B"], order=[0, 1])
        runner = Runner(game, [{"kind": "bot", "name": "A", "bot": "greedy"},
                               {"kind": "bot", "name": "B", "bot": "greedy"}], store, "g1")
        runner.start()
        end = time.monotonic() + 2.5
        while time.monotonic() < end and runner.status()["state"] not in ("over", "error"):
            time.sleep(0.02)
        status = runner.status()
        runner.stop()
        return game, status

    clean, clean_status = run_bots(None)
    assert clean_status["state"] == "over"
    store = _FailOnceStore(fail_on)
    retried, status = run_bots(store)
    assert store.failed and status["state"] == "over"
    assert retried.events == clean.events
    assert not any(e["type"] == "fallback" for e in retried.events)


@pytest.mark.timeout(30)
def test_person_submit_save_failure_then_success():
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


@pytest.mark.timeout(30)
def test_two_concurrent_submits_with_same_number_one_lands():
    """Runner holds _cv around submit: the second submit sees the moved-on
    event count and gets 'stale', never a double-played action."""
    game = _person_game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10}], None, None)
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 0)
        action = {"type": "place", "placements": [{"territory": game.state.owned(0)[0],
                                                   "armies": game.state.turn.armies_due}]}
        number = len(game.events)
        results = []

        def submit():
            try:
                runner.submit(0, action, number)
                results.append("ok")
            except RuleError as exc:
                results.append(exc.code)

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == ["ok", "stale"]
        assert len(game.events) == number + 2  # placed + next turn_started, once
    finally:
        runner.stop()


# ----------------------------------------------------------------- estimate

@pytest.mark.timeout(30)
def test_decisions_grow_and_duration_bool_rejected():
    assert decisions(Settings(players=2)) < decisions(Settings(players=6))
    assert decisions(Settings(territories=12)) < decisions(Settings(territories=60))
    with pytest.raises(ValueError):  # 19B regression
        duration(Settings(), [{"seconds": True}])


@pytest.mark.timeout(30)
def test_finding_duration_rejects_string_seconds():
    """POST /api/settings/check forwards the caller's seats to duration()
    (server.py:944); {"seconds": "5"} is the wrong type and must be a
    clean 4xx, not a silently coerced 5-second estimate."""
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": "5"}])


@pytest.mark.timeout(30)
def test_finding_duration_rejects_bool_measured_seconds():
    """Same float() coercion on the measured path: True becomes 1 second."""
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": 1}], measured={"seconds": True})


@pytest.mark.timeout(30)
def test_pacebook_survives_failed_write(tmp_path):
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


# -------------------------------------------------------------------- store

def _store_game(dice=None):
    s = sm.make("standard", players=2, territories=12, regions=3, start_pool=1,
                start_armies=1, min_reinforcement=1, win_mode="last_standing",
                final_plague_round=99, fog=False, messages_per_turn=0,
                public_messages_per_turn=0, pacts=False)
    return Game.new(s, worldmap.small_map(), dice or SecretDice.fresh(),
                    ["A", "B"], order=[0, 1], owner=[0] + [1] * 11)


@pytest.mark.timeout(30)
def test_store_create_append_load_and_fork_continues(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {"seats": [], "counted": True})
    before = len(game.events)
    seat = game.state.turn.seat
    events = game.act(seat, {"type": "place",
                             "placements": [{"territory": game.state.owned(seat)[0],
                                             "armies": game.state.turn.armies_due}]})
    store.append(gid, game, events)
    loaded, meta = store.load(gid)
    assert len(loaded.events) == len(game.events) and meta["counted"] is True
    fork_id = store.fork(gid, before)
    forked, fork_meta = store.load(fork_id)
    assert len(forked.events) == 1 and forked.events[0]["type"] == "dice_changed"
    assert forked.dice.position == 0 and fork_meta["counted"] is False
    seat = forked.state.turn.seat
    events = forked.act(seat, {"type": "place",
                               "placements": [{"territory": forked.state.owned(seat)[0],
                                               "armies": forked.state.turn.armies_due}]})
    store.append(fork_id, forked, events)
    assert len(store.load(fork_id)[0].events) == 1 + len(events)


@pytest.mark.timeout(30)
def test_store_export_import_and_damage(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    data = store.export(gid)
    assert store.load(store.import_(data))[0].events == game.events
    with pytest.raises(SaveError):  # cut off
        store.import_(data[: len(data) // 2])
    doc = json.loads(data)
    doc["snapshots"][-1]["state"]["round"] = 99  # tampered, hash not recomputed
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    doc = json.loads(data)  # old save: hashes stripped, accepted
    for snap in doc["snapshots"]:
        snap.pop("hash", None)
    doc.pop("meta_hash", None)
    assert store.load(store.import_(json.dumps(doc).encode()))[0].events == game.events


@pytest.mark.timeout(30)
def test_store_append_mismatch_and_bad_thoughts_refused(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    with pytest.raises(ValueError):
        store.append(gid, game, [{"fake": 1}])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": -1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "x"}])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": 999, "seat": 0, "turn_no": 0, "kind": "diary", "text": "x"}])


@pytest.mark.timeout(30)
def test_finding_import_rejects_non_list_thoughts_with_saveerror(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    for bad in (5, {}):
        doc = json.loads(store.export(gid))
        doc["thoughts"] = bad
        with pytest.raises(SaveError):
            store.import_(json.dumps(doc).encode())


@pytest.mark.timeout(30)
def test_store_append_on_read_only_disk_rolls_back(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    store = Store(folder / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    os.chmod(folder, 0o555)
    try:
        seat = game.state.turn.seat
        events = game.act(seat, {"type": "place",
                                 "placements": [{"territory": game.state.owned(seat)[0],
                                                 "armies": game.state.turn.armies_due}]})
        with pytest.raises(sqlite3.OperationalError):  # raw sqlite error; Runner converts it to SaveFailed
            store.append(gid, game, events)
    finally:
        os.chmod(folder, 0o755)
    assert len(store.load(gid)[0].events) == 2  # only the creation events survived


@pytest.mark.timeout(30)
def test_store_old_schema_without_hash_columns_loads(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    game = _store_game()
    gid = store.create(game, game.dice, {"counted": True})
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE games DROP COLUMN meta_hash")
    con.execute("ALTER TABLE snapshots DROP COLUMN hash")
    con.commit()
    con.close()
    assert len(Store(path).load(gid)[0].events) == len(game.events)


@pytest.mark.timeout(30)
def test_store_concurrent_loads_from_one_instance(tmp_path):
    store = Store(tmp_path / "g.db")
    game = _store_game()
    gid = store.create(game, game.dice, {})
    errors = []

    def load_many():
        try:
            for _ in range(10):
                assert len(store.load(gid)[0].events) == len(game.events)
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=load_many) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
