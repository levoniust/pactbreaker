"""Attack review round 18, part B: tournaments, scores and time limits.

Second reader, back end only. Subjects: series.py, elo.py, habits.py,
tournaments in server.py, and in runner.py the time limits of people,
unanswered replies, pauses while a clock runs, freed and retaken seats,
and a failing save at every kind of step. Tournaments go through the real
GameServer on port 0; a live stream is never read. Proven mistakes are
``pytest.mark.xfail(strict=True)`` tests; everything else asserts behaviour
probed through the real code and found sound. Every test is
``@pytest.mark.timeout(30)`` and stays under 3 seconds.
"""

from __future__ import annotations

import http.client
import json
import os
import random
import sys
import threading
import time
import types

import pytest

import pactbreaker.runner as rmod
from pactbreaker import settings as sm, worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.elo import START_RATING, Scoreboard, update
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.runner import Runner
from pactbreaker.tournament import Tournaments
from pactbreaker.worldgen import encode, generate


def wait_for(predicate, timeout=2.5):
    end = time.monotonic() + timeout
    value = None
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    return value


# --------------------------------------------------------------------- elo.py

A, B, C = "m1|xhigh|", "m1|low|", "m2|xhigh|"


@pytest.mark.timeout(30)
def test_update_zero_sum_over_many_random_rankings():
    """Distinct setups split into tie groups: points always add to zero."""
    rng = random.Random(18)
    for _ in range(200):
        keys = ["A", "B", "C", "D"][: rng.randint(2, 4)]
        ratings = {k: rng.uniform(1200, 1800) for k in keys}
        perm = keys[:]
        rng.shuffle(perm)
        groups, i = [], 0
        while i < len(perm):
            n = rng.randint(1, len(perm) - i)
            groups.append(perm[i:i + n])
            i += n
        out = update(ratings, groups)
        assert set(out) == set(keys)
        assert sum(out.values()) == pytest.approx(sum(ratings.values()))


@pytest.mark.timeout(30)
def test_scoreboard_many_games_add_up_and_history_grows(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    for i in range(10):
        board.record({"ranking": [[A], [B]] if i % 2 == 0 else [[B], [A]], "id": f"g{i}"})
    by = {row["setup"]: row for row in board.table()}
    assert by[A]["games"] == by[B]["games"] == 10
    assert by[A]["wins"] == by[B]["wins"] == 5
    assert by[A]["rating"] + by[B]["rating"] == pytest.approx(2 * START_RATING)
    assert len(board.history(A)) == 10
    assert Scoreboard(tmp_path / "board.json").table() == board.table()


@pytest.mark.timeout(30)
def test_scoreboard_two_games_at_once(tmp_path):
    """Four threads recording distinct games on one board: all land, exactly once."""
    board = Scoreboard(tmp_path / "board.json")
    errors = []

    def record(n):
        try:
            for i in range(20):
                board.record({"ranking": [[A], [B]] if (n + i) % 2 == 0 else [[B], [A]],
                              "id": f"t{n}-{i}"})
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=record, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert not errors
    assert json.loads((tmp_path / "board.json").read_text())["log"].__len__() == 80
    by = {row["setup"]: row for row in board.table()}
    assert by[A]["games"] == by[B]["games"] == 80
    assert by[A]["wins"] + by[B]["wins"] == 80
    assert by[A]["rating"] + by[B]["rating"] == pytest.approx(2 * START_RATING)


@pytest.mark.timeout(30)
@pytest.mark.parametrize("ranking", [[["A"], ["A"]], [["A", "A"]], [["A"]]])
def test_scoreboard_first_game_with_only_identical_setups(tmp_path, ranking):
    """One LLM in both seats (PLAN.md section 2): no rating change, but the game counts once."""
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": ranking, "id": "first"})
    rows = board.table()
    assert len(rows) == 1 and rows[0]["setup"] == "A"
    assert rows[0]["games"] == 1 and rows[0]["rating"] == pytest.approx(START_RATING)
    assert rows[0]["wins"] == rows[0]["losses"] == rows[0]["ties"] == 0
    assert (tmp_path / "board.json").exists()


@pytest.mark.timeout(30)
@pytest.mark.parametrize("content", [
    '{"ratings": {}, "stats": {"A": 5}, "log": []}',
    '{"ratings": {"A": "x"}, "stats": {"A": {"games": 1}}, "log": []}',
    '{"ratings": {}, "stats": {}, "log": [{"game": 1, "ranking": [["A"]]}]}',
    '{"ratings": {}, "stats": {}, "log": [{"counted": true, "after": {"A": 1512}}]}',
    '{"ratings": {"A": 1512}, "stats": {"A": {"games": 1}}, "log": []}',
])
def test_scoreboard_damaged_partial_file_is_refused(tmp_path, content):
    (tmp_path / "board.json").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="damaged"):
        Scoreboard(tmp_path / "board.json")


# ------------------------------------------------------------------ runner.py

def _game(**over):
    cfg = {"players": 2, "final_plague_round": 2, "talk_question": False,
           "messages_per_turn": 2, "public_messages_per_turn": 1, "pacts": False}
    cfg.update(over)
    return Game.new(sm.make("standard", **cfg), worldmap.small_map(),
                    SecretDice(bytes(range(32))), ["P0", "P1"], order=[0, 1])


def _wait_over(runner, game, timeout=2.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if game.state.phase == Phase.OVER or runner.status()["state"] in ("over", "error"):
            return runner.status()
        time.sleep(0.02)
    return runner.status()


def _place(runner, game, seat):
    assert wait_for(lambda: runner.status()["state"] == "waiting"
                    and runner.status().get("seat") == seat)
    due = game.state.turn.armies_due
    return runner.submit(seat, {"type": "place",
                                "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]},
                         len(game.events))


class _Store:
    """A store that can be made to fail the next append matching a predicate, once."""

    def __init__(self, fail_predicate=None):
        self.fail_predicate = fail_predicate
        self.calls = 0
        self.failed = False

    def append(self, game_id, game, events):
        self.calls += 1
        if self.fail_predicate and not self.failed and self.fail_predicate(events):
            self.failed = True
            raise RuntimeError("disk full")

    def thoughts(self, game_id):
        return []

    def add_thoughts(self, game_id, items):
        pass


@pytest.mark.timeout(30)
def test_person_reply_timeout_silences_only_the_replier():
    """A missing reply counts as silence: the active player's turn goes on."""
    game = _game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10, "reply_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10, "reply_limit": 0.3}],
                    None, None)
    runner.start()
    try:
        _place(runner, game, 0)
        _place(runner, game, 1)
        _place(runner, game, 0)
        runner.submit(0, {"type": "message", "to": 1, "text": "hi"}, len(game.events))
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 1)
        assert wait_for(lambda: any(e["type"] == "fallback" for e in game.events))
        fallback = next(e for e in game.events if e["type"] == "fallback")
        assert fallback["data"] == {"seat": 1, "reason": "time ran out"}
        assert next(e for e in game.events if e["type"] == "reply")["data"]["text"] is None
        assert game.awaiting() == [{"seat": 0, "kind": "turn"}]
    finally:
        runner.stop()


@pytest.mark.timeout(30)
def test_person_reply_save_failure_keeps_the_reply_open(monkeypatch):
    """A failed save puts the game back exactly; the same reply may be sent again."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    store = _Store(lambda evs: any(e["type"] == "reply" for e in evs))
    game = _game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 10, "reply_limit": 10},
                           {"kind": "person", "name": "P1", "time_limit": 10, "reply_limit": 10}],
                    store, "g1")
    runner.start()
    try:
        _place(runner, game, 0)
        _place(runner, game, 1)
        _place(runner, game, 0)
        runner.submit(0, {"type": "message", "to": 1, "text": "hi"}, len(game.events))
        talk_id = game.state.turn.open[0]["id"]
        with pytest.raises(RuleError) as caught:
            runner.submit(1, {"type": "reply", "id": talk_id, "text": "ok"}, len(game.events))
        assert caught.value.code == "save_failed"
        assert game.state.turn.open and game.state.turn.open[0]["id"] == talk_id
        assert not any(e["type"] == "reply" for e in game.events)
        runner.submit(1, {"type": "reply", "id": talk_id, "text": "ok"}, len(game.events))
        assert game.state.turn.open == []
        assert sum(e["type"] == "reply" for e in game.events) == 1
    finally:
        runner.stop()


@pytest.mark.timeout(30)
@pytest.mark.parametrize("fail_first", [
    lambda evs: any(e["type"] == "placed" for e in evs),
    lambda evs: any(e["type"] == "attack_started" for e in evs),
    lambda evs: any(e["type"] == "game_over" for e in evs),
])
def test_bot_save_failure_retries_the_step_once(fail_first, monkeypatch):
    """Bot placement, attack and last move: a failed save retries, never falls back."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    store = _Store(fail_first)
    game = _game(final_plague_round=1)
    runner = Runner(game, [{"kind": "bot", "name": "P0", "bot": "greedy"},
                           {"kind": "bot", "name": "P1", "bot": "greedy"}], store, "g1")
    runner.start()
    status = _wait_over(runner, game)
    runner.stop()
    assert status["state"] == "over" and store.failed
    assert sum(e["type"] == "game_over" for e in game.events) == 1
    assert sum(e["type"] == "dice_revealed" for e in game.events) == 1
    assert not any(e["type"] == "fallback" for e in game.events)


@pytest.mark.timeout(30)
def test_timeout_fallback_save_failure_retries_once(monkeypatch):
    """Even the fallback itself is rolled back when its save fails, then played once."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    store = _Store(lambda evs: any(e["type"] == "fallback" for e in evs))
    game = _game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 0.3},
                           {"kind": "person", "name": "P1", "time_limit": 5}], store, "g1")
    runner.start()
    try:
        assert wait_for(lambda: any(e["type"] == "fallback" for e in game.events))
        assert sum(e["type"] == "fallback" for e in game.events) == 1
        assert store.calls == 2  # one failed save, one successful retry
        assert runner.status()["state"] == "waiting" and runner.status()["seat"] == 1
    finally:
        runner.stop()


class _StubSeat:
    """An LlmSeat stand-in: places, seat 0 talks once, replies, else ends phases."""

    def __init__(self, model, settings, personality=None, time_limit=600, diary=None):
        self.last_diary = self.last_thinking = ""
        self.last_reply = None
        self.last_attempts = 1
        self.last_mistakes = []

    def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
        if waiting.get("kind") == "reply":
            if seat == 1 and getattr(self, "no_reply", False):
                return None
            return [{"type": "reply", "id": waiting["id"], "text": "ok"}]
        if waiting.get("kind") == "answer":
            return [{"type": "answer", "id": waiting["id"], "answer": "refuse"}]
        state = game.state
        if state.phase in ("placement", "reinforce"):
            due = state.turn.armies_due
            acts = [{"type": "place",
                     "placements": [{"territory": state.owned(seat)[0], "armies": due}]}]
            if seat == 0 and state.round == 1:
                acts.append({"type": "message", "to": 1, "text": "hi"})
            return acts
        return [{"type": "end_attacks"}] if state.phase == "attack" else [{"type": "end_turn"}]


@pytest.fixture()
def stub_llm(monkeypatch):
    module = types.ModuleType("pactbreaker.llm.seat")
    module.LlmSeat = _StubSeat
    monkeypatch.setitem(sys.modules, "pactbreaker.llm.seat", module)
    return module


@pytest.mark.timeout(30)
def test_llm_reply_save_failure_retries_the_reply_once(stub_llm, monkeypatch):
    """A model's reply whose save fails is asked afresh and played exactly once."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    store = _Store(lambda evs: any(e["type"] == "reply" for e in evs))
    game = _game()
    runner = Runner(game, [{"kind": "llm", "name": "P0", "model": object()},
                           {"kind": "llm", "name": "P1", "model": object()}], store, "g1")
    runner.start()
    status = _wait_over(runner, game)
    runner.stop()
    assert status["state"] == "over" and store.failed
    assert sum(e["type"] == "reply" for e in game.events) == 1
    assert not any(e["type"] == "fallback" for e in game.events)


@pytest.mark.timeout(30)
def test_llm_reply_not_given_falls_back_and_turn_goes_on(stub_llm):
    """A model that gives no reply is silenced by fallback; the active player continues."""
    _StubSeat.no_reply = True
    try:
        game = _game()
        runner = Runner(game, [{"kind": "llm", "name": "P0", "model": object()},
                               {"kind": "llm", "name": "P1", "model": object()}], None, None)
        runner.start()
        status = _wait_over(runner, game)
        runner.stop()
    finally:
        _StubSeat.no_reply = False
    assert status["state"] == "over"
    assert [e["data"] for e in game.events if e["type"] == "fallback"] == \
        [{"seat": 1, "reason": "no answer"}]
    assert next(e for e in game.events if e["type"] == "reply")["data"]["text"] is None


@pytest.mark.timeout(30)
def test_pause_during_person_wait_still_uses_the_clock():
    """Pause takes effect between turns: the running turn ends by its limit, then it pauses."""
    game = _game()
    runner = Runner(game, [{"kind": "person", "name": "P0", "time_limit": 0.5},
                           {"kind": "bot", "name": "P1", "bot": "greedy"}], None, None)
    runner.start()
    try:
        assert wait_for(lambda: runner.status()["state"] == "waiting"
                        and runner.status().get("seat") == 0)
        runner.pause(True)
        assert runner.status()["state"] == "pausing"
        assert wait_for(lambda: runner.status()["state"] == "paused")
        assert [e["data"] for e in game.events if e["type"] == "fallback"] == \
            [{"seat": 0, "reason": "time ran out"}]
    finally:
        runner.stop()


# ------------------------------------------------------------------ server HTTP

def _start_server(data_dir):
    from pactbreaker.server import GameServer
    server = GameServer(("127.0.0.1", 0), str(data_dir))
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread):
    server.stop_games()
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


class Client:
    def __init__(self, server):
        self.port = server.server_address[1]
        self.admin = server.admin_token

    def req(self, method, path, body=None, token=None, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload


@pytest.fixture()
def env(tmp_path):
    server, thread = _start_server(tmp_path / "data")
    try:
        yield Client(server), server, tmp_path
    finally:
        _stop_server(server, thread)


def _settings(players=2, **over):
    base = {"players": players, "territories": 12, "regions": 3,
            "win_mode": "round_limit", "round_limit": 1, "final_plague_round": 0,
            "black_death": False, "messages_per_turn": 0, "public_messages_per_turn": 0,
            "pacts": False}
    base.update(over)
    return base


@pytest.mark.timeout(30)
def test_server_same_bot_game_is_recorded_once(env):
    client, _, _ = env
    status, game = client.req("POST", "/api/games",
                              {"settings": _settings(),
                               "seats": [{"kind": "bot", "name": "Ada", "bot": "greedy"},
                                         {"kind": "bot", "name": "Ben", "bot": "greedy"}]},
                              client.admin)
    assert status == 201, game
    assert wait_for(lambda: client.req("GET", f"/api/games/{game['id']}",
                                       token=game["host_token"])[1].get("status", {}).get("state") == "over")
    status, board = client.req("GET", "/api/scoreboard", token=client.admin)
    assert status == 200
    assert board["rows"] == [{"setup": "bot:greedy||", "rating": pytest.approx(START_RATING),
                              "games": 1, "wins": 0, "losses": 0, "ties": 0}]


@pytest.mark.timeout(30)
def test_server_two_bot_games_recorded_once_each(env):
    client, _, _ = env
    games = []
    for seats in ([{"kind": "bot", "name": "Ada", "bot": "greedy"},
                   {"kind": "bot", "name": "Ben", "bot": "random"}],
                  [{"kind": "bot", "name": "Cleo", "bot": "defender"},
                   {"kind": "bot", "name": "Dan", "bot": "opportunist"}]):
        status, game = client.req("POST", "/api/games", {"settings": _settings(), "seats": seats},
                                  client.admin)
        assert status == 201, game
        games.append(game)
    for game in games:
        assert wait_for(lambda g=game: client.req("GET", f"/api/games/{g['id']}",
                                                  token=g["host_token"])[1].get("status", {})
                                                  .get("state") == "over")
    _, board = client.req("GET", "/api/scoreboard", token=client.admin)
    assert len(board["rows"]) == 4
    assert all(row["games"] == 1 for row in board["rows"])
    assert sum(row["rating"] for row in board["rows"]) == pytest.approx(4 * START_RATING)
    assert sum(row["wins"] for row in board["rows"]) == 2
    assert sum(row["losses"] for row in board["rows"]) == 2


@pytest.mark.timeout(30)
def test_server_free_and_rejoin_resets_the_turn_deadline(env):
    client, _, _ = env
    status, game = client.req("POST", "/api/games",
                              {"settings": _settings(round_limit=3),
                               "seats": [{"kind": "person", "name": "Ann", "time_limit": 2.0},
                                         {"kind": "bot", "name": "Ben", "bot": "greedy"}]},
                              client.admin)
    assert status == 201, game
    assert wait_for(lambda: client.req("GET", f"/api/games/{game['id']}",
                                       token=game["host_token"])[1].get("status", {}).get("state") == "waiting"
                                       and client.req("GET", f"/api/games/{game['id']}",
                                                      token=game["host_token"])[1]["status"].get("seat") == 0)
    time.sleep(0.4)
    status, freed = client.req("POST", f"/api/games/{game['id']}/free", {"seat": 0},
                               game["host_token"])
    assert status == 200, freed
    status, joined = client.req("POST", f"/api/rooms/{game['room']}/join",
                                {"seat": 0, "name": "NewAnn"})
    assert status == 200, joined
    time.sleep(1.8)  # past the first player's 2.0 s deadline, before a fresh one from the join
    _, view = client.req("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert view["status"]["state"] == "waiting" and view["status"]["seat"] == 0
    assert not any(e.get("type") == "fallback" for e in view.get("events", []))


# ----------------------------------------------------------------- tournaments

BOT3 = [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "random"},
        {"name": "Cid", "bot": "defender"}]
TOURNAMENT_SETTINGS = Settings(players=2, territories=12, regions=3, messages_per_turn=0,
                               public_messages_per_turn=0, pacts=False)


def _tournament_runner(created, held=None):
    def make_runner(spec, settings):
        world = generate(settings, encode(settings, spec["world_seed"]))
        game = Game.new(settings, world, SecretDice.fresh(), [str(s["name"]) for s in spec["seats"]])
        runner = Runner(game, [{"kind": "bot", **e} for e in spec["seats"]], None, None)
        if held is not None:
            runner = _HeldRunner(runner, held)
        created.append(runner)
        return runner
    return make_runner


class _HeldRunner:
    """Hides 'over' while held['hold'] is set, so stop/continue/delete see live games."""

    def __init__(self, inner, held):
        self.inner = inner
        self.held = held
        self.stopped = False

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def status(self):
        state = self.inner.status()
        if self.held["hold"] and state["state"] in ("over", "error"):
            return {**state, "state": "running", "message": "held"}
        return state

    def start(self):
        self.inner.start()

    def stop(self):
        self.stopped = True
        self.inner.stop()


def _results_lines(folder, series_id):
    path = os.path.join(str(folder), series_id, "results.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


@pytest.mark.timeout(30)
def test_tournament_seats_rotate_fairly_and_results_add_up(tmp_path):
    created: list = []
    t = Tournaments(tmp_path, _tournament_runner(created))
    series_id = t.create("fair", TOURNAMENT_SETTINGS.to_dict(), BOT3, worlds=2)
    assert wait_for(lambda: t.state(series_id) == "done")
    lines = _results_lines(tmp_path, series_id)
    assert len(lines) == 6 and len({line["id"] for line in lines}) == 6
    seats_seen: dict[str, list[int]] = {}
    for line in lines:
        for seat, entrant in enumerate(line["seats"]):
            seats_seen.setdefault(entrant["name"], []).append(seat)
    for name, seats in seats_seen.items():
        assert sorted(seats) == [0, 0, 1, 1], (name, seats)
    summary = t.summary(series_id)
    assert summary["done"] == 6
    assert sum(stats["games"] for stats in summary["entrants"].values()) == 6 * 2
    assert all(stats["games"] == 4 for stats in summary["entrants"].values())
    assert all(stats["wins"] <= stats["games"] and len(stats["places"]) == stats["games"]
               for stats in summary["entrants"].values())


@pytest.mark.timeout(30)
def test_tournament_parallel_games_finish_once_each(tmp_path):
    created: list = []
    held = {"hold": False}
    t = Tournaments(tmp_path, _tournament_runner(created, held))
    series_id = t.create("parallel", TOURNAMENT_SETTINGS.to_dict(), BOT3, worlds=3, parallel=2)
    assert wait_for(lambda: len(created) >= 2)
    assert wait_for(lambda: t.state(series_id) == "done")
    lines = _results_lines(tmp_path, series_id)
    assert len(lines) == 9 and len({line["id"] for line in lines}) == 9
    assert t.progress(series_id)["done"] == 9


@pytest.mark.timeout(30)
def test_server_two_tournaments_at_once(env):
    client, _, _ = env
    ids = []
    for name in ("one", "two"):
        status, obj = client.req("POST", "/api/series",
                                 {"name": name, "settings": _settings(), "entrants": BOT3,
                                  "worlds": 1}, client.admin)
        assert status == 201, obj
        ids.append(obj["id"])
    for series_id in ids:
        assert wait_for(lambda s=series_id: client.req("GET", f"/api/series/{s}",
                                                       token=client.admin)[1].get("state") == "done")
    _, listing = client.req("GET", "/api/series", token=client.admin)
    assert {s["id"] for s in listing["series"]} == set(ids)
    for series_id in ids:
        assert client.req("DELETE", f"/api/series/{series_id}", token=client.admin)[0] == 200


def _add_dead_model(client):
    status, model = client.req("POST", "/api/models",
                               {"name": "dead", "url": "http://127.0.0.1:9/v1", "model": "dead-1"},
                               client.admin)
    assert status == 201, model
    return model["id"]


@pytest.mark.timeout(30)
def test_server_tournament_with_an_offline_player_stops_cleanly(env):
    """A model that never answers waits offline: no fallback, no result; stop is prompt."""
    client, _, _ = env
    model_id = _add_dead_model(client)
    status, obj = client.req("POST", "/api/series",
                             {"name": "offline", "settings": _settings(),
                              "entrants": [{"name": "Dead", "model_id": model_id},
                                           {"name": "Ben", "bot": "random"}], "worlds": 1},
                             client.admin)
    assert status == 201, obj
    series_id = obj["id"]
    assert wait_for(lambda: client.req("GET", f"/api/series/{series_id}",
                                       token=client.admin)[1].get("state") == "running")
    status, stopped = client.req("POST", f"/api/series/{series_id}/stop", {}, client.admin)
    assert status == 200 and stopped["state"] == "stopped", stopped
    _, view = client.req("GET", f"/api/series/{series_id}", token=client.admin)
    assert view["progress"]["done"] == 0


@pytest.mark.timeout(30)
def test_server_tournament_delete_while_running(env, tmp_path):
    client, _, _ = env
    model_id = _add_dead_model(client)
    status, obj = client.req("POST", "/api/series",
                             {"name": "doomed", "settings": _settings(),
                              "entrants": [{"name": "Dead", "model_id": model_id},
                                           {"name": "Ben", "bot": "random"}], "worlds": 1},
                             client.admin)
    assert status == 201, obj
    assert wait_for(lambda: client.req("GET", f"/api/series/{obj['id']}",
                                       token=client.admin)[1].get("state") == "running")
    status, deleted = client.req("DELETE", f"/api/series/{obj['id']}", token=client.admin)
    assert status == 200 and deleted == {"ok": True}
    assert not os.path.exists(tmp_path / "data" / "series" / obj["id"])
    assert client.req("GET", f"/api/series/{obj['id']}", token=client.admin)[0] == 404


@pytest.mark.timeout(30)
def test_server_tournament_restart_starts_nothing_and_continue_keeps_results(tmp_path):
    server, thread = _start_server(tmp_path / "data")
    try:
        client = Client(server)
        status, obj = client.req("POST", "/api/series",
                                 {"name": "kept", "settings": _settings(), "entrants": BOT3,
                                  "worlds": 1}, client.admin)
        assert status == 201, obj
        series_id = obj["id"]
        assert wait_for(lambda: client.req("GET", f"/api/series/{series_id}",
                                           token=client.admin)[1].get("state") == "done")
        before = _results_lines(tmp_path / "data" / "series", series_id)
        assert len(before) == 3
    finally:
        _stop_server(server, thread)
    server, thread = _start_server(tmp_path / "data")
    try:
        client = Client(server)
        _, view = client.req("GET", f"/api/series/{series_id}", token=client.admin)
        assert view["state"] == "done" and view["progress"]["done"] == 3
        status, continued = client.req("POST", f"/api/series/{series_id}/continue", {},
                                       client.admin)
        assert status == 200, continued
        assert wait_for(lambda: client.req("GET", f"/api/series/{series_id}",
                                           token=client.admin)[1].get("state") == "done")
        assert _results_lines(tmp_path / "data" / "series", series_id) == before
    finally:
        _stop_server(server, thread)


# ------------------------------------------------------------------- habits.py

def _bot_game_events(seed=7):
    from pactbreaker import simulate
    from pactbreaker.bots import GreedyBot, TraitorBot
    import hashlib
    game = Game.new(sm.make("quick", players=2), worldmap.small_map(),
                    SecretDice(hashlib.sha256(f"18b-{seed}".encode()).digest()), ["A", "B"])
    assert simulate.play(game, {0: GreedyBot(seed=seed), 1: TraitorBot(seed=seed + 1)})["over"]
    return game.events, worldmap.small_map()


@pytest.mark.timeout(30)
def test_habits_counts_add_up_over_a_real_game():
    from pactbreaker import habits as H
    events, world = _bot_game_events()
    seats = H.habits(events, [{"kind": "bot"}, {"kind": "bot"}], world)
    kinds: dict[str, int] = {}
    for event in events:
        kinds[event["type"]] = kinds.get(event["type"], 0) + 1
    assert sum(c["turns"] for c in seats) == kinds["turn_started"]
    assert sum(c["attacks_started"] for c in seats) == kinds["attack_started"]
    assert sum(c["lands_taken"] for c in seats) == kinds["conquered"]
    assert sum(c["games_won"] for c in seats) == 1
    assert all(c["attacks_won"] <= c["attacks_started"] for c in seats)


@pytest.mark.timeout(30)
def test_habit_book_records_a_game_once_and_survives_damage(tmp_path):
    from pactbreaker import habits as H
    book = H.HabitBook(tmp_path / "habits.json")
    entry = [{"setup": "m|xhigh|", "counts": {"turns": 3, "attacks_started": 2}}]
    assert book.add("g1", entry) and book.add("g1", entry)
    assert book.entries()[0]["games"] == 1
    assert H.HabitBook(tmp_path / "habits.json").entries() == book.entries()
    (tmp_path / "habits.json").write_text("{broken", encoding="utf-8")
    assert H.HabitBook(tmp_path / "habits.json").entries() == []


# ------------------------------------------------- always-failing model server

def _garbage_model_server():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"data": [{"id": "fake-1",
                                         "reasoning": {"supported_efforts": ["low", "xhigh"]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length) if length else None
            chunk = json.dumps({"choices": [{"delta": {"content": "garbage, not json"}}]})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"data: {chunk}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return server


@pytest.mark.timeout(30)
def test_server_tournament_bad_model_falls_back_and_series_finishes(env):
    """A model that always answers garbage gets fallbacks, not a hang; results are recorded."""
    server = _garbage_model_server()
    try:
        client, _, _ = env
        status, model = client.req("POST", "/api/models",
                                   {"name": "bad", "url": f"http://127.0.0.1:{server.server_address[1]}/v1",
                                    "model": "fake-1", "effort": "low"}, client.admin)
        assert status == 201, model
        status, obj = client.req("POST", "/api/series",
                                 {"name": "bad-model",
                                  "settings": _settings(win_mode="last_standing", final_plague_round=2,
                                                        black_death=True, round_limit=0),
                                  "entrants": [{"name": "Bad", "model_id": model["id"]},
                                               {"name": "Ben", "bot": "greedy"}], "worlds": 1},
                                 client.admin)
        assert status == 201, obj
        assert wait_for(lambda: client.req("GET", f"/api/series/{obj['id']}",
                                           token=client.admin)[1].get("state") == "done", timeout=2.5)
        _, view = client.req("GET", f"/api/series/{obj['id']}", token=client.admin)
        assert view["progress"]["done"] == 2 and view["progress"]["failed"] == []
        assert view["summary"]["entrants"]["Bad"]["fallbacks"] > 0
    finally:
        server.shutdown()
        server.server_close()
