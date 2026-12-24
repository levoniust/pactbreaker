"""Tests for the tournaments server: many series, each in its own folder, each in threads of its own.

Bots only: real engine, real worldgen, bot seats. `HeldRunner` hides "over" from a series so a
stop, a continue and a delete can be checked while games are still being played.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from pactbreaker import views
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Settings
from pactbreaker.runner import Runner
from pactbreaker.tournament import Tournaments
from pactbreaker.worldgen import encode, generate

SETTINGS = Settings(players=2, territories=12, regions=3, messages_per_turn=0,
                    public_messages_per_turn=0, pacts=False)
BOTS3 = [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "random"}, {"name": "Cid", "bot": "defender"}]


def _make_runner(created: list, held: dict | None = None):
    """A make_runner over real bot games; with `held`, "over" stays hidden while hold is set."""
    def make_runner(spec, settings):
        world = generate(settings, encode(settings, spec["world_seed"]))
        game = Game.new(settings, world, SecretDice.fresh(), [str(s["name"]) for s in spec["seats"]])
        seats = [{"kind": "bot", **e} for e in spec["seats"]]
        runner = Runner(game, seats, None, None)
        if held is not None:
            runner = HeldRunner(runner, held)
        created.append(runner)
        return runner
    return make_runner


class HeldRunner:
    """Wraps a real bot runner: "over" and "error" stay hidden while `held["hold"]` is set."""

    def __init__(self, inner: Runner, held: dict):
        self.inner = inner
        self.held = held
        self.stopped = False

    def __getattr__(self, name):
        return getattr(self.inner, name)  # the series reads .game and the rest from the runner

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


def _wait_until(predicate, timeout=10.0):
    """Poll until predicate() is true; returns the last value."""
    deadline = time.monotonic() + timeout
    value = None
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    return value


def _wait_state(t, series_id, want, timeout=10.0):
    """Poll the state of a series until it is `want`; returns the state seen last."""
    def poll():
        state = t.state(series_id)
        return state if state == want else None
    return _wait_until(poll, timeout)


def _results_lines(folder, series_id):
    path = os.path.join(str(folder), series_id, "results.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def test_three_bots_on_four_worlds_finish(tmp_path):
    """3 bots on 4 worlds: every game of the schedule is played, recorded once, and the series is done."""
    created: list = []
    t = Tournaments(tmp_path, _make_runner(created))
    series_id = t.create("test", SETTINGS.to_dict(), BOTS3, worlds=4)
    assert _wait_state(t, series_id, "done") == "done"
    progress = t.progress(series_id)
    assert progress["total"] == 12  # 4 worlds x 3 rotations
    assert progress["done"] == 12
    assert progress["failed"] == []
    assert len(_results_lines(tmp_path, series_id)) == 12
    summary = t.summary(series_id)
    assert summary["done"] == 12
    assert sorted(summary["entrants"]) == ["Ann", "Bob", "Cid"]


def test_stop_and_continue(tmp_path):
    """A stopped series stays stopped; continue plays the rest; no finished game is counted twice."""
    created: list = []
    held = {"hold": True}
    t = Tournaments(tmp_path, _make_runner(created, held))
    series_id = t.create("test", SETTINGS.to_dict(), BOTS3, worlds=2, parallel=2)
    assert _wait_until(lambda: len(t.live(series_id)) == 2)  # both workers play at once
    t.stop(series_id)
    assert t.state(series_id) == "stopped"
    assert t.progress(series_id)["done"] == 0
    assert _results_lines(tmp_path, series_id) == []  # nothing finished while held
    held["hold"] = False
    t.continue_(series_id)
    assert _wait_state(t, series_id, "done") == "done"
    lines = _results_lines(tmp_path, series_id)
    assert len(lines) == 6  # 2 worlds x 3 rotations, each exactly once
    assert len({line["id"] for line in lines}) == 6


def test_survives_a_new_server_on_the_same_folder(tmp_path):
    """After a restart nothing starts by itself; continue picks up where the file left off."""
    created: list = []
    t = Tournaments(tmp_path, _make_runner(created))
    series_id = t.create("test", SETTINGS.to_dict(), BOTS3, worlds=2)
    assert _wait_state(t, series_id, "done") == "done"
    lines_before = _results_lines(tmp_path, series_id)
    assert len(lines_before) == 6

    t2 = Tournaments(tmp_path, _make_runner(created))  # a new server on the same folder
    assert t2.state(series_id) == "done" and not t2.get(series_id).workers  # nothing started by itself
    assert t2.progress(series_id)["done"] == t2.progress(series_id)["total"] == 6
    t2.continue_(series_id)
    assert _wait_state(t2, series_id, "done") == "done"
    lines_after = _results_lines(tmp_path, series_id)
    assert len(lines_after) == 6  # every game was skipped: nothing counted twice
    assert [line["id"] for line in lines_after] == [line["id"] for line in lines_before]


def test_two_games_run_at_once(tmp_path):
    """parallel=2 splits the schedule over two workers: two games are in play at the same time."""
    created: list = []
    held = {"hold": True}
    t = Tournaments(tmp_path, _make_runner(created, held))
    series_id = t.create("test", SETTINGS.to_dict(), BOTS3, worlds=2, parallel=2)
    assert _wait_until(lambda: len(created) >= 2)  # both workers made a game at once
    assert len(t.live(series_id)) == 2  # both games are in play at the same moment (held, so stable)
    t.stop(series_id)


def test_deleting_a_running_one_stops_it_first(tmp_path):
    """Delete stops the workers before the folder goes away."""
    created: list = []
    held = {"hold": True}
    t = Tournaments(tmp_path, _make_runner(created, held))
    series_id = t.create("test", SETTINGS.to_dict(), BOTS3, worlds=2, parallel=2)
    assert _wait_until(lambda: len(t.live(series_id)) == 2)
    t.delete(series_id)
    with pytest.raises(KeyError):
        t.get(series_id)
    assert not os.path.exists(os.path.join(str(tmp_path), series_id))
    assert created  # games were made
    assert all(runner.stopped for runner in created)  # every worker was asked to stop first


def test_server_series_endpoints(env):
    """The HTTP way: create, list, get, stop, continue, delete."""
    status, _, obj = env.json("POST", "/api/series", token=env.admin, body={
        "name": "web", "settings": SETTINGS.to_dict(), "entrants": BOTS3, "worlds": 2})
    assert status == 201, obj
    series_id = obj["id"]

    status, _, obj = env.json("GET", "/api/series", token=env.admin)
    assert status == 200
    assert [s["id"] for s in obj["series"]] == [series_id]

    status, _, obj = env.json("GET", f"/api/series/{series_id}", token=env.admin)
    assert status == 200
    assert obj["name"] == "web"
    assert obj["state"] in ("running", "done")
    assert obj["progress"]["total"] == 6
    assert "summary" in obj and "live" in obj

    assert _wait_until(lambda: env.json("GET", f"/api/series/{series_id}", token=env.admin)[2]["state"] == "done")

    status, _, obj = env.json("POST", f"/api/series/{series_id}/stop", token=env.admin)
    assert status == 409  # not running any more
    status, _, obj = env.json("POST", f"/api/series/{series_id}/continue", token=env.admin)
    assert status == 200
    assert _wait_until(lambda: env.json("GET", f"/api/series/{series_id}", token=env.admin)[2]["state"] == "done")

    status, _, obj = env.json("DELETE", f"/api/series/{series_id}", token=env.admin)
    assert status == 200 and obj == {"ok": True}
    status, _, obj = env.json("GET", f"/api/series/{series_id}", token=env.admin)
    assert status == 404
    status, _, obj = env.json("GET", "/api/series", token=env.admin)
    assert obj["series"] == []


def test_server_wrong_inputs_get_a_clean_400(env):
    """Every wrong input is refused with a message in plain words."""
    base = {"name": "web", "settings": SETTINGS.to_dict(), "entrants": BOTS3, "worlds": 2}

    def post(body):
        return env.json("POST", "/api/series", token=env.admin, body=body)

    status, _, obj = post({**base, "worlds": 0})
    assert status == 400 and "worlds" in obj["error"]["message"]
    status, _, obj = post({**base, "worlds": 51})
    assert status == 400 and "worlds" in obj["error"]["message"]
    status, _, obj = post({**base, "parallel": 0})
    assert status == 400 and "parallel" in obj["error"]["message"]
    status, _, obj = post({**base, "parallel": 9})
    assert status == 400 and "parallel" in obj["error"]["message"]
    status, _, obj = post({**base, "entrants": []})
    assert status == 400 and "entrants" in obj["error"]["message"]
    status, _, obj = post({**base, "entrants": [{"name": "Ann", "bot": "nope"}]})
    assert status == 400 and "bot" in obj["error"]["message"]
    status, _, obj = post({**base, "entrants": [{"name": "Ann"}]})
    assert status == 400 and "model_id" in obj["error"]["message"]
    status, _, obj = post({**base, "name": ""})
    assert status == 400 and "name" in obj["error"]["message"]
    status, _, obj = post({**base, "settings": {"players": 99}})
    assert status == 400 and "players" in obj["error"]["message"]
    status, _, obj = post({k: v for k, v in base.items() if k != "settings"})
    assert status == 400 and "settings" in obj["error"]["message"]
    status, _, obj = post({**base, "entrants": [{"name": "Ann", "bot": "greedy"},
                                                {"name": "Bob", "bot": "random"}]})
    # players=2 needs at least 2 entrants: two is fine, one is not
    assert status == 201
    series_id = obj["id"]
    env.json("DELETE", f"/api/series/{series_id}", token=env.admin)
    status, _, obj = post({**base, "entrants": [{"name": "Ann", "bot": "greedy"}]})
    assert status == 400 and "entrants" in obj["error"]["message"]


def test_server_cloud_models_are_refused(env):
    """A cloud model never plays in a tournament: the create is refused in words."""
    status, _, added = env.json("POST", "/api/models", token=env.admin, body={
        "name": "cloud", "url": "http://127.0.0.1:9/v1", "model": "c", "cloud": True})
    assert status == 201, added
    status, _, obj = env.json("POST", "/api/series", token=env.admin, body={
        "name": "web", "settings": SETTINGS.to_dict(),
        "entrants": [{"name": "Ann", "model_id": added["id"]}, {"name": "Bob", "bot": "random"}],
        "worlds": 1})
    assert status == 400 and "cloud" in obj["error"]["message"]
    status, _, obj = env.json("POST", "/api/series", token=env.admin, body={
        "name": "web", "settings": SETTINGS.to_dict(),
        "entrants": [{"name": "Ann", "model_id": "no-such-model"}, {"name": "Bob", "bot": "random"}],
        "worlds": 1})
    assert status == 400 and "book" in obj["error"]["message"]


def test_tournament_runner_is_watchable(tmp_path):
    """The factory makes a normal game record: minds open, host token, and gone once the game is over."""
    from pactbreaker import server as srv
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        game_id = "aa11-world-7-variant-0-rotation-0"
        spec = {"id": game_id, "world_seed": 42,
                "seats": [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "random"}]}
        runner = httpd._tournament_runner(spec, SETTINGS)
        record = httpd.find(game_id)
        assert record is not None
        assert record.minds_open()  # the watcher sees all minds
        assert "Ann" not in json.dumps(views.view(record.game, 1))  # the models never read each other's names
        assert record.host_token  # the host token is there for watching
        runner.start()
        deadline = time.monotonic() + 10
        while httpd.find(game_id) is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert httpd.find(game_id) is None  # over: the record leaves the live list
    finally:
        httpd.server_close()


def test_tournament_runner_refuses_cloud(tmp_path):
    """A cloud model never plays in a tournament, also when a game is made."""
    from pactbreaker import server as srv
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        model_id = httpd.book.add("cloud", "http://127.0.0.1:9/v1", "c", cloud=True)
        spec = {"id": "bb22-world-7-variant-0-rotation-0", "world_seed": 42,
                "seats": [{"name": "Ann", "model_id": model_id}, {"name": "Bob", "bot": "random"}]}
        with pytest.raises(ValueError, match="cloud"):
            httpd._tournament_runner(spec, SETTINGS)
    finally:
        httpd.server_close()


def test_tournament_runner_resolves_llm_seats(tmp_path):
    """An llm seat carries its resolved model for the runner; the record's seats stay JSON-safe."""
    from pactbreaker import server as srv
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        model_id = httpd.book.add("local", "http://127.0.0.1:9/v1", "m")
        spec = {"id": "cc33-world-7-variant-0-rotation-0", "world_seed": 42,
                "seats": [{"name": "Ann", "model_id": model_id}, {"name": "Bob", "bot": "random"}]}
        runner = httpd._tournament_runner(spec, SETTINGS)
        record = httpd.find(spec["id"])
        json.dumps(record.seats)  # JSON-safe: no model object inside
        assert "model" not in record.seats[0]
        assert "model" in runner._seats[0]  # the runner's seat carries the resolved model
        httpd.unregister(record)
    finally:
        httpd.server_close()


NEVER_WORLD = st.one_of(st.none(), st.booleans(), st.integers(-1000, -1), st.integers(51, 10 ** 9),
                        st.floats(allow_nan=False), st.text(), st.lists(st.integers()),
                        st.dictionaries(st.text(), st.integers()))
NEVER_PARALLEL = st.one_of(st.none(), st.booleans(), st.integers(-1000, 0), st.integers(9, 10 ** 9),
                           st.floats(allow_nan=False), st.text(), st.lists(st.integers()),
                           st.dictionaries(st.text(), st.integers()))
NEVER_NAME = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False),
                       st.lists(st.integers()), st.dictionaries(st.text(), st.integers()))
NEVER_ENTRANT = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False),
                          st.text(), st.lists(st.integers()), st.dictionaries(st.text(), st.integers()))


@given(worlds=NEVER_WORLD)
def test_odd_worlds_are_refused_in_words(worlds):
    """An odd worlds: ValueError in words, never another exception, nothing written."""
    with tempfile.TemporaryDirectory() as folder:
        t = Tournaments(folder, _make_runner([]))
        with pytest.raises(ValueError) as caught:
            t.create("x", SETTINGS.to_dict(), BOTS3, worlds)
        assert str(caught.value).strip()
        assert os.listdir(folder) == []  # nothing was written


@given(parallel=NEVER_PARALLEL)
def test_odd_parallel_are_refused_in_words(parallel):
    with tempfile.TemporaryDirectory() as folder:
        t = Tournaments(folder, _make_runner([]))
        with pytest.raises(ValueError) as caught:
            t.create("x", SETTINGS.to_dict(), BOTS3, 2, parallel=parallel)
        assert str(caught.value).strip()
        assert os.listdir(folder) == []


@given(name=NEVER_NAME)
def test_odd_names_are_refused_in_words(name):
    with tempfile.TemporaryDirectory() as folder:
        t = Tournaments(folder, _make_runner([]))
        with pytest.raises(ValueError) as caught:
            t.create(name, SETTINGS.to_dict(), BOTS3, 2)
        assert str(caught.value).strip()


@given(entrant=NEVER_ENTRANT)
def test_odd_entrants_are_refused_in_words(entrant):
    with tempfile.TemporaryDirectory() as folder:
        t = Tournaments(folder, _make_runner([]))
        with pytest.raises(ValueError) as caught:
            t.create("x", SETTINGS.to_dict(), [entrant, BOTS3[1]], 2)
        assert str(caught.value).strip()


def test_odd_series_ids_change_nothing(tmp_path):
    """Odd ids find no series: KeyError, and no folder is touched."""
    t = Tournaments(tmp_path, _make_runner([]))
    for odd in (None, "", "../etc", "a" * 65, 123, "series.json"):
        for call in (t.get, t.state, t.progress, t.summary, t.stop, t.continue_, t.delete):
            with pytest.raises((KeyError, ValueError)):
                call(odd)
    assert os.listdir(tmp_path) == []


@pytest.fixture
def env(tmp_path):
    """One server on a free port, plus small request helpers (as in test_server.py)."""
    import http.client
    from pactbreaker import server as srv
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Env(httpd, tmp_path)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


class _Env:
    def __init__(self, httpd, tmp_path):
        self.httpd = httpd
        self.port = httpd.server_address[1]
        self.tmp_path = tmp_path

    @property
    def admin(self) -> str:
        path = os.path.join(str(self.tmp_path / "data"), "admin-token")
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()

    def json(self, method, path, body=None, token=None):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            return resp.status, dict(resp.getheaders()), json.loads(payload)
        except ValueError:
            return resp.status, dict(resp.getheaders()), payload

def test_tournament_games_count_on_the_scoreboard_once(env):
    """The plan says so (section 2); under the same names as in ordinary games, and not again after "continue"."""
    status, _, obj = env.json("POST", "/api/series", token=env.admin, body={
        "name": "rated", "settings": SETTINGS.to_dict(), "entrants": BOTS3, "worlds": 2})
    assert status == 201, obj
    path = f"/api/series/{obj['id']}"
    assert _wait_until(lambda: env.json("GET", path, token=env.admin)[2]["state"] == "done")
    first = env.json("GET", "/api/scoreboard", token=env.admin)[2]["rows"]
    assert {row["setup"] for row in first} == {f"bot:{entrant['bot']}||" for entrant in BOTS3}
    assert sum(row["games"] for row in first) == 6 * SETTINGS.players
    assert sum(row["rating"] for row in first) == pytest.approx(1500 * len(first))
    assert env.json("POST", path + "/continue", token=env.admin)[0] == 200
    assert _wait_until(lambda: env.json("GET", path, token=env.admin)[2]["state"] == "done")
    assert env.json("GET", "/api/scoreboard", token=env.admin)[2]["rows"] == first
