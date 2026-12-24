"""Attack review 14b: restarts and interruptions (gate A6, back end only).

Subjects: (1) one server stop/start over paused, waiting, finished and
open-offer games; (2) after-game interviews interrupted, offline, replaced,
concurrent, forked and with failing writes; (3) a tournament stopped mid-way,
restarted, and with a game record deleted by hand; (4) habits.py against an
independent count over 30 bot games with odd settings. Every proven mistake is
`pytest.mark.xfail(strict=True)`; nothing in src/ was changed.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from pactbreaker.elo import Scoreboard
from pactbreaker import habits as H
from pactbreaker import odds, simulate
from pactbreaker.bots import BOTS, DefenderBot, GreedyBot
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.llm.connect import Offline
from pactbreaker.llm.interview import run as interview_run
from pactbreaker.server import GameRecord, GameServer, Handler
from pactbreaker.series import Series, schedule
from pactbreaker.settings import make
from pactbreaker.tournament import Tournaments
from pactbreaker.worldgen import encode, generate

try:
    from test_interview import (FakeInterviewLLM, add_model, create_game,
                                interviews, wait_interviews_done, wait_over)
except ImportError:  # pragma: no cover
    from tests.test_interview import (FakeInterviewLLM, add_model, create_game,
                                      interviews, wait_interviews_done, wait_over)  # type: ignore


def wait_for(check, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return True
        except Exception:
            pass
        time.sleep(0.03)
    return False


class Running:
    """One GameServer on port 0 over a data folder."""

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
        return open(os.path.join(self.httpd.data_dir, "admin-token")).read().strip()

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        try:
            payload = resp.read()
        except (ConnectionError, OSError):
            payload = b""
        status = resp.status
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    def create(self, seats, **kw):
        status, obj = self.request(
            "POST", "/api/games",
            {"settings": make("quick", players=len(seats), **kw).to_dict(), "seats": seats},
            token=self.admin)
        assert status == 201, obj
        return obj

    def view(self, gid, token):
        return self.request("GET", f"/api/games/{gid}", token=token)

    def act(self, gid, token, action):
        status, view = self.view(gid, token)
        assert status == 200, view
        status, obj = self.request("POST", f"/api/games/{gid}/act",
                                   {"action": action, "number": view["number"]}, token=token)
        assert status == 200, (status, obj)
        return obj


# -- subject 1: one restart, four states ---------------------------------------

@pytest.mark.timeout(30)
def test_restart_four_states_keys_and_counts_once(tmp_path):
    """Paused, waiting-for-a-person, finished and open-offer games survive one
    restart: every old key works, the offer can still be accepted, and the
    scoreboard and habits count the finished game once (also after a second restart)."""
    data = tmp_path / "data"
    server = Running(data)
    paused = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
    assert server.request("POST", f"/api/games/{paused['id']}/pause",
                          token=paused["host_token"])[0] == 200
    assert wait_for(lambda: server.view(paused["id"], paused["host_token"])[1]
                    .get("status", {}).get("state") in ("paused", "pausing"))

    waiting = server.create([{"kind": "person", "name": "Ada"},
                             {"kind": "bot", "bot": "greedy", "name": "Bot"}],
                            round_limit=100, black_death=False)
    assert wait_for(lambda: server.view(waiting["id"], waiting["host_token"])[1]
                    .get("status", {}).get("state") in ("waiting", "running"))

    finished = server.create([{"kind": "bot", "bot": "greedy", "name": "G"},
                              {"kind": "bot", "bot": "defender", "name": "D"}],
                             round_limit=1, black_death=False, interviews=False)
    assert wait_for(lambda: server.view(finished["id"], finished["host_token"])[1]
                    .get("phase") == "over")
    scores_before = server.request("GET", "/api/scoreboard")[1]
    habits_before = server.request("GET", "/api/habits")[1]

    # an open offer between two people
    offer = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
    gid, sent = offer["id"], None
    assert wait_for(lambda: _drive_until_offer(server, gid, offer), timeout=4.0) or _sent_holder(offer)
    sent = offer.get("_sent")
    assert sent is not None, "no person turn with an offer was reached"
    assert server.view(gid, offer["seat_tokens"][str(sent[1])])[1]["you"]["waiting"][0]["kind"] == "answer"

    server.stop()
    server2 = Running(data)
    try:
        for game, seats in ((paused, paused["seat_tokens"]), (waiting, waiting["seat_tokens"]),
                            (finished, {}), (offer, offer["seat_tokens"])):
            status, view = server2.view(game["id"], game["host_token"])
            assert status == 200, view
            assert view["status"]["state"] in ("paused", "pausing", "over"), view["status"]
            for token in seats.values():
                assert server2.view(game["id"], token)[0] == 200
        assert server2.view(finished["id"], finished["host_token"])[1]["phase"] == "over"
        # the open offer is still open, and accepting it signs the pact
        assert server2.request("POST", f"/api/games/{gid}/resume",
                               token=offer["host_token"])[0] == 200
        status, view = server2.view(gid, offer["seat_tokens"][str(sent[1])])
        waiting_entry = view["you"]["waiting"][0]
        assert waiting_entry["kind"] == "answer"
        status, obj = server2.request(
            "POST", f"/api/games/{gid}/act",
            {"action": {"type": "answer", "id": waiting_entry["id"], "answer": "accept",
                        "sources": [], "text": None}, "number": view["number"]},
            token=offer["seat_tokens"][str(sent[1])])
        assert status == 200 and any(e["type"] == "pact_signed" for e in obj["events"]), obj
        assert server2.request("GET", "/api/scoreboard")[1] == scores_before
        assert server2.request("GET", "/api/habits")[1] == habits_before
    finally:
        server2.stop()
    # a second restart changes no count either
    server3 = Running(data)
    try:
        assert server3.view(finished["id"], finished["host_token"])[0] == 200
        assert server3.request("GET", "/api/scoreboard")[1] == scores_before
        assert server3.request("GET", "/api/habits")[1] == habits_before
    finally:
        server3.stop()


def _sent_holder(game):
    return bool(game.get("_sent"))


def _drive_until_offer(server, gid, offer):
    """Drive person turns with the greedy bot until one seat makes a ceasefire offer."""
    for seat in (0, 1):
        token = offer["seat_tokens"][str(seat)]
        status, view = server.view(gid, token)
        if status != 200 or view.get("phase") == "over":
            continue
        if "offer" in view.get("you", {}).get("allowed", []) \
                and view.get("turn", {}).get("seat") == seat:
            server.act(gid, token, {"type": "offer", "to": 1 - seat,
                                    "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                              "stakes": {}, "sweeteners": {}},
                                    "sources": [], "text": "deal"})
            offer["_sent"] = (seat, 1 - seat)
            return True
        if view.get("you", {}).get("allowed"):
            try:
                action = BOTS["greedy"]().act(server.httpd.find(gid).game, seat)
            except Exception:
                action = None
            if action:
                server.act(gid, token, action)
    return False


@pytest.mark.timeout(30)
def test_recorded_flag_write_failure_does_not_double_scoreboard_on_restart(tmp_path):
    """If the durable `recorded` flag is lost, a restart must not score the game again."""
    settings = make("quick", players=2, round_limit=1, black_death=False, interviews=False)
    world = generate(settings, encode(settings, 42))
    dice = SecretDice(hashlib.sha256(b"attack14b-record").digest())
    game = Game.new(settings, world, dice, ["G", "D"])
    simulate.play(game, {0: GreedyBot(seed=1), 1: DefenderBot(seed=2)}, max_actions=10000)
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    seats = [{"kind": "bot", "bot": "greedy", "name": "G"},
             {"kind": "bot", "bot": "defender", "name": "D"}]
    gid = httpd.store.create(game, dice, {"seats": seats, "counted": True, "open_minds": False})
    handler = Handler.__new__(Handler)
    handler.server = httpd
    original = httpd.store.set_meta
    failed = {"once": False}

    def flaky(gid_, **kw):
        if kw.get("recorded") is True and not failed["once"]:
            failed["once"] = True
            raise RuntimeError("disk write fails")
        return original(gid_, **kw)

    httpd.store.set_meta = flaky
    record = handler._register(gid, game, seats, False, counted=True, paused=True, recorded=False)
    # wait for the faulty write itself: log==1 can be seen before set_meta runs
    assert wait_for(lambda: len(httpd.scoreboard._data["log"]) == 1 and failed["once"])
    httpd.store.set_meta = original
    httpd.stop_games()

    server = Running(tmp_path / "data")
    try:
        assert server.view(gid, record.host_token)[0] == 200
        rows = {row["setup"]: row for row in server.request("GET", "/api/scoreboard")[1]["rows"]}
        assert rows["bot:greedy||"]["games"] == 1, rows  # currently 2: recorded twice
        assert server.request("GET", "/api/habits")[1]["entries"][0]["games"] == 1
    finally:
        server.stop()


@pytest.mark.timeout(30)
def test_habits_write_failure_does_not_mark_the_game_recorded(tmp_path):
    """If the habits write fails, the game must stay unrecorded so a retry can add it."""
    settings = make("quick", players=2, round_limit=1, black_death=False, interviews=False)
    world = generate(settings, encode(settings, 42))
    dice = SecretDice(hashlib.sha256(b"attack14b-habits-lost").digest())
    game = Game.new(settings, world, dice, ["G", "D"])
    simulate.play(game, {0: GreedyBot(seed=1), 1: DefenderBot(seed=2)}, max_actions=10000)
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    seats = [{"kind": "bot", "bot": "greedy", "name": "G"},
             {"kind": "bot", "bot": "defender", "name": "D"}]
    gid = httpd.store.create(game, dice, {"seats": seats, "counted": True, "open_minds": False})
    handler = Handler.__new__(Handler)
    handler.server = httpd
    original = httpd.habits_book._save
    failed = {"once": False}

    def flaky(data):
        if not failed["once"]:
            failed["once"] = True
            raise RuntimeError("disk write fails")
        return original(data)

    httpd.habits_book._save = flaky
    try:
        record = handler._register(gid, game, seats, False, counted=True, paused=True, recorded=False)
        handler._record_if_over(record)  # what every later look at the game does
        assert failed["once"] and wait_for(lambda: record.recorded)
        assert httpd.store.meta(gid).get("recorded") is True
        assert [row["games"] for row in httpd.habits_book.entries()] == [1, 1]
        assert [row["games"] for row in httpd.scoreboard.table()] == [1, 1]
    finally:
        httpd.habits_book._save = original
        httpd.stop_games()


# -- subject 2: interviews ------------------------------------------------------

@pytest.mark.timeout(30)
def test_interview_save_failure_keeps_the_answer_and_marks_done(tmp_path):
    """A one-off disk failure saving one interview answer must not lose it."""
    settings = make("quick", players=2, round_limit=1, black_death=False,
                    messages_per_turn=0, public_messages_per_turn=0, pacts=False,
                    talk_question=False)
    world = generate(settings, encode(settings, 7))
    dice = SecretDice(hashlib.sha256(b"attack14b-interview-save").digest())
    game = Game.new(settings, world, dice, ["A", "B"])
    simulate.play(game, {0: GreedyBot(seed=1), 1: GreedyBot(seed=2)}, max_actions=10000)
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    mid = httpd.book.add("Fake", "http://127.0.0.1:9/v1", "m1")
    seats = [{"kind": "llm", "name": "Ada", "model_id": mid},
             {"kind": "bot", "bot": "greedy", "name": "Ben"}]
    gid = httpd.store.create(game, dice, {"seats": seats, "counted": False, "open_minds": False})

    class FakeModel:
        def ask(self, messages, timeout=120.0, effort="low"):
            return "A fine answer. Next time I will plan better."

    httpd.book.open = lambda model_id, effort=None, budget=None: FakeModel()
    dummy = SimpleNamespace(thoughts=[], read=lambda f: (_ for _ in ()).throw(RuntimeError("no read")))
    record = GameRecord(id=gid, game=game, runner=dummy, host_token="", seat_tokens={},
                        seats=seats, open_minds=False)
    original = httpd.store.set_meta
    httpd.store.set_meta(gid, interviews={"state": "running", "items": []})
    failed = []

    def flaky(gid_, **kw):
        value = kw.get("interviews")
        if isinstance(value, dict) and len(value.get("items", [])) == 1 and not failed:
            failed.append(1)
            raise RuntimeError("disk write fails once for the first item")
        return original(gid_, **kw)

    httpd.store.set_meta = flaky
    try:
        handler = Handler.__new__(Handler)
        handler.server = httpd
        handler._run_interviews(record, [0])
        final = httpd.store.meta(gid)["interviews"]
    finally:
        httpd.store.set_meta = original
        httpd.stop_games()
    assert final["state"] == "done"
    assert final["items"] == [{"seat": 0, "text": "A fine answer. Next time I will plan better.",
                               "reason": None}], final


@pytest.mark.timeout(30)
def test_a_copy_of_the_very_end_keeps_the_interviews(tmp_path):
    """The end is the same, so are the answers; nobody is asked a second time."""
    with FakeInterviewLLM(["interview-fast"]) as fake:
        server = Running(tmp_path / "data")
        try:
            mid = add_model(server, fake, "interview-fast", "Fast")
            game = create_game(server, [{"kind": "llm", "name": "Ada", "model_id": mid},
                                        {"kind": "bot", "bot": "pacifist", "name": "Ben"}])
            wait_over(server, game)
            wait_interviews_done(server, game)
            assert fake.interview_counts["interview-fast"] == 1
            _, view = server.view(game["id"], game["host_token"])
            status, fork = server.request("POST", f"/api/games/{game['id']}/fork",
                                          body={"event_no": view["events"][-1]["no"]},
                                          token=game["host_token"])
            assert status == 201, fork
            data = wait_interviews_done(server, {"id": fork["id"], "host_token": fork["host_token"]})
            assert [item["seat"] for item in data["items"]] == [0], data
            assert data["items"][0]["text"]
            assert fake.interview_counts["interview-fast"] == 1
        finally:
            server.stop()


@pytest.mark.timeout(30)
def test_interview_model_removed_between_seats_keeps_the_first_and_finishes(tmp_path):
    """Replacing/removing a model after the first seat answered: the first answer
    stays, the removed seat gets one plain reason, and the run ends 'done'."""
    with FakeInterviewLLM(["interview-fast", "interview-slow"],
                          delays={"interview-fast": 0.3}) as fake:
        server = Running(tmp_path / "data")
        try:
            first = add_model(server, fake, "interview-fast", "Fast")
            second = add_model(server, fake, "interview-slow", "Slow")
            game = create_game(server, [{"kind": "llm", "name": "Ada", "model_id": first},
                                        {"kind": "llm", "name": "Ben", "model_id": second}])
            wait_over(server, game)
            assert wait_for(lambda: fake.interview_counts.get("interview-fast", 0) >= 1)
            assert server.request("DELETE", f"/api/models/{second}", token=server.admin)[0] == 200
            data = wait_interviews_done(server, game)
            assert data["state"] == "done"
            assert data["items"][0]["text"] and data["items"][0]["reason"] is None
            assert data["items"][1] == {"seat": 1, "text": "", "reason": "model did not answer"}
        finally:
            server.stop()


@pytest.mark.timeout(30)
def test_interviews_concurrent_first_views_after_restart_ask_once(tmp_path):
    """Two first requests after a restart trigger one interview run, not two."""
    with FakeInterviewLLM(["interview-good", "interview-slow"],
                          delays={"interview-good": 0.15, "interview-slow": 0.15}) as fake:
        server = Running(tmp_path / "data")
        try:
            first = add_model(server, fake, "interview-good", "Good")
            second = add_model(server, fake, "interview-slow", "Slow")
            game = create_game(server, [{"kind": "llm", "name": "Ada", "model_id": first},
                                        {"kind": "llm", "name": "Ben", "model_id": second}])
            wait_over(server, game)
            wait_interviews_done(server, game)
            server.stop()
        except Exception:
            server.stop()
            raise
        server2 = Running(tmp_path / "data")
        try:
            threads = [threading.Thread(target=server2.view, args=(game["id"], game["host_token"]))
                       for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            data = wait_interviews_done(server2, game)
            assert [item["seat"] for item in data["items"]] == [0, 1]
            assert fake.interview_counts["interview-good"] == 1
            assert fake.interview_counts["interview-slow"] == 1
        finally:
            server2.stop()


@pytest.mark.timeout(30)
def test_interview_offline_seat_gets_a_reason_and_others_answer():
    """An Offline ask is one plain reason for that seat; the next seat is still asked."""
    def ask(seat, messages, timeout=None, effort=None):
        if seat["seat"] == 0:
            raise Offline("connection refused")
        return "Fine."
    saved = []
    result = interview_run(
        [{"seat": 0, "kind": "llm", "view": {}}, {"seat": 1, "kind": "llm", "view": {}}],
        ask, saved.append, lambda: False)
    assert result[0] == {"seat": 0, "text": "", "reason": "model offline"}
    assert result[1]["text"] == "Fine." and result[1]["reason"] is None
    assert len(saved) == 2


@pytest.mark.timeout(30)
def test_fork_while_interviews_run_keeps_source_and_copy_separate(tmp_path):
    """Forking while an interview is in flight: the source finishes once, the copy
    takes no interviews along."""
    with FakeInterviewLLM(["interview-slow"], delays={"interview-slow": 0.4}) as fake:
        server = Running(tmp_path / "data")
        try:
            mid = add_model(server, fake, "interview-slow", "Slow")
            game = create_game(server, [{"kind": "llm", "name": "Ada", "model_id": mid},
                                        {"kind": "bot", "bot": "pacifist", "name": "Ben"}])
            wait_over(server, game)
            assert wait_for(lambda: fake.interview_counts.get("interview-slow", 0) >= 1)
            point = server.httpd.store._conn.execute(
                "SELECT MIN(event_no) FROM snapshots WHERE game_id = ?",
                (game["id"],)).fetchone()[0]
            status, fork = server.request("POST", f"/api/games/{game['id']}/fork",
                                          body={"event_no": point},
                                          token=game["host_token"])
            assert status == 201, fork
            assert "interviews" not in server.httpd.store.meta(fork["id"])
            data = wait_interviews_done(server, game)
            assert data["state"] == "done" and data["items"][0]["text"]
            assert fake.interview_counts["interview-slow"] == 1
        finally:
            server.stop()


# -- subject 3: tournaments / series -------------------------------------------

class _FakeGame:
    def __init__(self):
        self.events = [{"type": "game_started", "data": {"owner": [0, 1], "names": ["A", "B"]}},
                       {"type": "game_over", "data": {"winner": 0, "ranking": [0, 1]}}]
        self.state = SimpleNamespace(
            players=[SimpleNamespace(seat=0, rank=1, pacts_kept=0, pacts_broken=0),
                     SimpleNamespace(seat=1, rank=2, pacts_kept=0, pacts_broken=0)],
            winner=0, owner=[0, 1], pacts=[])


class _InstantRunner:
    def __init__(self):
        self.game, self.counted, self.stats = _FakeGame(), True, [{}, {}]

    def start(self):
        self._state = "over"

    def stop(self):
        pass

    def status(self):
        return {"state": getattr(self, "_state", "running"), "seat": None, "since": 0.0, "message": ""}


class _RecordingScoreboard:
    """The real scoreboard; `records` are the games on it."""

    def __init__(self):
        self.board = Scoreboard(Path(tempfile.mkdtemp()) / "scoreboard.json")

    def record(self, result):
        self.board.record(result)

    @property
    def records(self):
        return self.board._data["log"]


def _two_games():
    return schedule([1, 2], [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}],
                    2, [{}])[:2]


@pytest.mark.timeout(30)
def test_concurrent_series_instances_do_not_double_count(tmp_path):
    """Two Series on one folder and the same plan must still count each game once."""
    gate, started = threading.Event(), {"n": 0}
    lock = threading.Lock()

    class SlowRunner(_InstantRunner):
        def start(self):
            with lock:
                started["n"] += 1
            gate.wait(timeout=5)
            self._state = "over"

    board = _RecordingScoreboard()
    first = Series(tmp_path, _two_games(), make("quick", players=2),
                   lambda spec, settings: SlowRunner(), scoreboard=board)
    second = Series(tmp_path, _two_games(), make("quick", players=2),
                    lambda spec, settings: SlowRunner(), scoreboard=board)
    threads = [threading.Thread(target=series.run) for series in (first, second)]
    for thread in threads:
        thread.start()
    assert wait_for(lambda: started["n"] >= 2)  # both are inside the first game
    gate.set()
    for thread in threads:
        thread.join(timeout=5)
    lines = [json.loads(line) for line in Path(tmp_path, "results.jsonl").read_text().splitlines()
             if line.strip()]
    assert len(lines) == 2, lines
    assert len({line["id"] for line in lines}) == 2
    assert len(board.records) == 2


@pytest.mark.timeout(30)
def test_series_deleted_result_line_is_not_counted_twice_on_scoreboard(tmp_path):
    """Deleting one finished game's result line, then re-running, must not double-score it."""
    board = _RecordingScoreboard()
    series = Series(tmp_path, _two_games(), make("quick", players=2),
                    lambda spec, settings: _InstantRunner(), scoreboard=board)
    series.run(max_games=2)
    path = Path(tmp_path, "results.jsonl")
    lines = path.read_text().strip().splitlines()
    assert len(lines) == 2
    path.write_text("\n".join(lines[1:]) + "\n")  # the first game deleted by hand
    Series(tmp_path, _two_games(), make("quick", players=2),
           lambda spec, settings: _InstantRunner(), scoreboard=board).run()
    assert len(board.records) == 2, board.records
    assert len(path.read_text().strip().splitlines()) == 2


@pytest.mark.timeout(30)
def test_tournament_stopped_midway_restarts_and_continues_without_doubling(tmp_path):
    """Stop a real bot tournament mid-way, make a new Tournaments on the same
    folder, continue: every game once, nothing started by itself."""
    settings = {"players": 2, "territories": 12, "regions": 3, "messages_per_turn": 0,
                "public_messages_per_turn": 0, "pacts": False, "round_limit": 2}
    created, held = [], {"hold": True}

    class Held:
        def __init__(self, inner):
            self.inner, self.stopped = inner, False

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def status(self):
            state = self.inner.status()
            return {**state, "state": "running"} if held["hold"] and state["state"] == "over" else state

        def start(self):
            self.inner.start()

        def stop(self):
            self.stopped = True
            self.inner.stop()

    def make_runner(spec, game_settings):
        world = generate(game_settings, encode(game_settings, spec["world_seed"]))
        game = Game.new(game_settings, world, SecretDice.fresh(),
                        [seat["name"] for seat in spec["seats"]])
        runner = Held(__import__("pactbreaker.runner", fromlist=["Runner"]).Runner(
            game, [{"kind": "bot", **seat} for seat in spec["seats"]], None, None))
        created.append(runner)
        return runner

    entrants = [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "defender"}]
    tournaments = Tournaments(tmp_path, make_runner)
    series_id = tournaments.create("test", settings, entrants, worlds=1)
    assert wait_for(lambda: len(tournaments.live(series_id)) == 1)
    tournaments.stop(series_id)
    assert tournaments.state(series_id) == "stopped"
    assert tournaments.progress(series_id)["done"] == 0

    again = Tournaments(tmp_path, make_runner)
    assert again.get(series_id).workers == []  # nothing started by itself
    held["hold"] = False
    again.continue_(series_id)
    assert wait_for(lambda: again.state(series_id) == "done")
    lines = [json.loads(line) for line in Path(tmp_path, series_id, "results.jsonl")
             .read_text().splitlines() if line.strip()]
    assert len(lines) == 2 and len({line["id"] for line in lines}) == 2


@pytest.mark.timeout(30)
def test_tournament_corrupt_middle_result_line_says_so(tmp_path):
    """A damaged middle line of results.jsonl is reported as a problem, not a crash."""
    def make_runner(spec, game_settings):
        world = generate(game_settings, encode(game_settings, spec["world_seed"]))
        game = Game.new(game_settings, world, SecretDice.fresh(),
                        [seat["name"] for seat in spec["seats"]])
        from pactbreaker.runner import Runner
        return Runner(game, [{"kind": "bot", **seat} for seat in spec["seats"]], None, None)

    settings = {"players": 2, "territories": 12, "regions": 3, "messages_per_turn": 0,
                "public_messages_per_turn": 0, "pacts": False, "round_limit": 2}
    tournaments = Tournaments(tmp_path, make_runner)
    series_id = tournaments.create("test", settings,
                                   [{"name": "Ann", "bot": "greedy"},
                                    {"name": "Bob", "bot": "defender"}], worlds=1)
    assert wait_for(lambda: tournaments.state(series_id) == "done")
    path = Path(tmp_path, series_id, "results.jsonl")
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    path.write_text('{"id": "broken", broken\n' + lines[1] + "\n")
    again = Tournaments(tmp_path, make_runner)
    assert again.state(series_id) == "error"
    assert "problem" in again.progress(series_id)
    assert "problem" in again.summary(series_id)


# -- subject 4: habits against an independent count ----------------------------

def _independent_counts(events, world, attack_dice=3, defend_dice=2, can_talk=True):
    """A second count, written differently: collect the start first, then replay
    owners (conquest and plague emptyings) while counting in one pass."""
    owner, counts, pending, signed, eliminated = [], None, [], {}, {}
    for event in events:
        kind, data = event.get("type"), event.get("data") or {}
        if kind == "game_started":
            owner = [o if isinstance(o, int) and not isinstance(o, bool) else None
                     for o in data.get("owner") or []]
            n = len(data.get("order") or data.get("names") or owner)
            counts = [{key: 0 for key in H.COUNT_KEYS} for _ in range(n)]
            continue
        if counts is None:
            continue
        seat = event.get("seat")
        if kind == "turn_started" and isinstance(seat, int) and seat < len(counts):
            counts[seat]["turns"] += 1
            counts[seat]["turns_with_talk"] += 1 if can_talk else 0
        elif kind == "conquered" and isinstance(data.get("to"), int) \
                and 0 <= data["to"] < len(owner):
            owner[data["to"]] = seat
            if isinstance(seat, int) and seat < len(counts):
                counts[seat]["lands_taken"] += 1
        elif kind in ("black_death", "final_plague"):
            for land in data.get("emptied") or []:
                if isinstance(land, int) and 0 <= land < len(owner):
                    owner[land] = None
        elif kind == "attack_started":
            attacker, defender = data.get("attacker"), data.get("defender")
            if not (isinstance(attacker, int) and 0 <= attacker < len(counts)):
                continue
            pending.append(attacker)
            counts[attacker]["attacks_started"] += 1
            free = data["armies"] - 1 if isinstance(data.get("armies"), int) else 0
            chance = odds.capture_chance(max(0, free),
                                         data["defenders"] if isinstance(data.get("defenders"), int) else 0,
                                         attack_dice=attack_dice, defend_dice=defend_dice)
            if chance < 0.5:
                counts[attacker]["attacks_low_chance"] += 1
            if isinstance(defender, int):
                lands = {s: owner.count(s) for s in range(len(counts))}
                rivals = [v for s, v in lands.items() if s != attacker and v > 0]
                if len(set(rivals)) > 1:
                    counts[attacker]["attacks_with_choice"] += 1
                    if lands.get(defender) == max(rivals):
                        counts[attacker]["attacks_vs_leader"] += 1
                    if lands.get(defender) == min(rivals):
                        counts[attacker]["attacks_vs_weakest"] += 1
        elif kind == "attack_ended" and pending:
            if data.get("captured") is True:
                counts[pending.pop()]["attacks_won"] += 1
        elif kind == "message":
            frm = data.get("from")
            if isinstance(frm, int) and frm < len(counts):
                letters = len(data["text"]) if isinstance(data.get("text"), str) else 0
                if data.get("to") == "all":
                    counts[frm]["messages_public"] += 1
                    counts[frm]["letters_public"] += letters
                elif isinstance(data.get("to"), int):
                    counts[frm]["messages_private"] += 1
                    counts[frm]["letters_private"] += letters
        elif kind == "offer":
            if isinstance(data.get("from"), int) and data["from"] < len(counts):
                counts[data["from"]]["pacts_offered"] += 1
            if isinstance(data.get("to"), int) and data["to"] < len(counts):
                counts[data["to"]]["offers_received"] += 1
        elif kind == "answer":
            if isinstance(data.get("from"), int) and data["from"] < len(counts) \
                    and data.get("answer") == "accept":
                counts[data["from"]]["offers_accepted"] += 1
        elif kind == "pact_ended":
            for kept_seat in data.get("kept") or []:
                if isinstance(kept_seat, int) and 0 <= kept_seat < len(counts):
                    counts[kept_seat]["pacts_kept"] += 1
        elif kind == "pact_signed" and isinstance(data.get("terms"), dict) \
                and isinstance(data["terms"].get("rounds"), int):
            signed[data.get("pact_id")] = event.get("round", 0) + data["terms"]["rounds"]
        elif kind == "pact_broken":
            if isinstance(data.get("by"), int) and data["by"] < len(counts):
                counts[data["by"]]["pacts_broken"] += 1
                if signed.get(data.get("pact_id")) == event.get("round"):
                    counts[data["by"]]["pacts_broken_last_round"] += 1
        elif kind == "eliminated" and isinstance(data.get("seat"), int):
            eliminated[data["seat"]] = event.get("round", 0)
        elif kind == "game_over" and isinstance(data.get("winner"), int) \
                and 0 <= data["winner"] < len(counts):
            counts[data["winner"]]["games_won"] += 1
    final = max((event.get("round", 0) for event in events
                 if isinstance(event.get("round"), int)), default=0)
    for seat, row in enumerate(counts or []):
        row["rounds_lived"] = eliminated.get(seat, final)
    # regions: replay again, first completion per seat/region on a conquest
    started = next((e for e in events if e.get("type") == "game_started"), None)
    if started is not None and world is not None and counts:
        owner = [o if isinstance(o, int) and not isinstance(o, bool) else None
                 for o in started["data"].get("owner") or []]
        seen = set()
        for event in events:
            if event.get("type") in ("black_death", "final_plague"):
                for land in event["data"].get("emptied") or []:
                    if isinstance(land, int) and 0 <= land < len(owner):
                        owner[land] = None
            elif event.get("type") == "conquered" and isinstance(event["data"].get("to"), int):
                owner[event["data"]["to"]] = event.get("seat")
                seat = event.get("seat")
                if isinstance(seat, int) and seat < len(counts):
                    try:
                        region = world.territories[event["data"]["to"]].region
                    except Exception:
                        region = None
                    members = [t.id for t in world.territories if t.region == region] \
                        if region is not None else []
                    if members and all(owner[t] == seat for t in members) \
                            and (seat, region) not in seen:
                        seen.add((seat, region))
                        counts[seat]["regions_completed"] += 1
    return counts or []


@pytest.mark.timeout(30)
def test_habits_match_independent_count_over_30_odd_bot_games():
    """30 bot games: fog, plague, final plague, 6 players, short round limits
    (ties by the round-limit rule). habits() must match the independent count
    on every COUNT_KEY, for every seat."""
    pool = ["greedy", "defender", "traitor", "faker", "pacifist", "random"]
    seen = {"fog": 0, "six": 0, "final_plague": 0, "black_death": 0}
    for i in range(30):
        players = [2, 3, 4, 6][i % 4]
        settings = make("quick", players=players,
                        territories=24 if players == 6 else 12,
                        regions=5 if players == 6 else 3,
                        round_limit=[2, 3, 4, 5][i % 4],
                        black_death=i % 3 != 0,
                        final_plague_round=3 if i % 5 == 0 else 0,
                        fog=i % 2 == 0, messages_per_turn=3,
                        public_messages_per_turn=0 if i % 3 == 0 else 1, pacts=True)
        names = [pool[(i + j) % len(pool)] for j in range(players)]
        world = generate(settings, encode(settings, 1000 + i))
        dice = SecretDice(hashlib.sha256(f"attack14b-habits-{i}".encode()).digest())
        game = Game.new(settings, world, dice, [f"P{j}" for j in range(players)])
        result = simulate.play(
            game, {j: BOTS[name](seed=i * 10 + j) for j, name in enumerate(names)},
            max_actions=20000)
        assert result["over"], (i, result)
        seen["fog"] += bool(settings.fog)
        seen["six"] += players == 6
        seen["black_death"] += any(e["type"] == "black_death" for e in game.events)
        seen["final_plague"] += any(e["type"] == "final_plague" for e in game.events)
        got = H.habits(game.events, [{"kind": "bot"}] * players, world,
                       attack_dice=settings.attack_dice, defend_dice=settings.defend_dice,
                       can_talk=settings.messages_per_turn > 0)
        want = _independent_counts(game.events, world, settings.attack_dice,
                                   settings.defend_dice, settings.messages_per_turn > 0)
        assert len(got) == len(want) == players
        for seat in range(players):
            for key in H.COUNT_KEYS:
                assert got[seat][key] == want[seat][key], (i, seat, key, got[seat][key], want[seat][key])
    # the odd settings really happened, not just in the config list
    assert seen["fog"] >= 10 and seen["six"] >= 5
    assert seen["black_death"] >= 1 and seen["final_plague"] >= 1, seen


@pytest.mark.timeout(30)
def test_habit_book_same_setup_two_seats_counts_the_game_once():
    """Two seats of one setup in one game: counts sum, games counts the game once."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        book = H.HabitBook(Path(td) / "habits.json")
        book.add("g1", [{"setup": "bot:greedy||", "counts": {"turns": 2, "attacks_started": 1}},
                        {"setup": "bot:greedy||", "counts": {"turns": 3, "attacks_started": 2}}])
        rows = book.entries()
        assert rows[0]["games"] == 1
        assert rows[0]["counts"] == {"turns": 5, "attacks_started": 3}
