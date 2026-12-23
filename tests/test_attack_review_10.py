"""Tenth attack round (gate A6): tournaments and series under concurrency, damaged
result files, the last commit (seat tokens, the speech deadline, own maps), and a
fresh-eyes pass over views.py, engine stakes and store.py.

Method as before: prove every suspicion by playing through the real code and mark it
``pytest.mark.xfail(strict=True)``; what could not be proved is in
docs/ATTACK-REVIEW-10.md, not here. No test takes more than about 3 s, and the only
ports used are port 0 (the system hands out the real port).
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import types
from pathlib import Path

import pytest

from pactbreaker import tournament as tournament_mod
from pactbreaker.model import Settings
from pactbreaker.server import GameServer, Handler
from pactbreaker.series import Series

TIMEOUT = 10  # generous; nothing here should take long

SETTINGS = Settings(players=2, territories=12, regions=3, messages_per_turn=0,
                    public_messages_per_turn=0, pacts=False)
BOTS2 = [{"name": "Ann", "bot": "greedy"}, {"name": "Bob", "bot": "random"}]


# -- scaffolding (same shape as tests/test_attack_review_9.py) ----------------


def _start_server(data_dir, web_dir=None):
    httpd = GameServer(("127.0.0.1", 0), data_dir, web_dir=web_dir)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    token = (Path(data_dir) / "admin-token").read_text(encoding="utf-8").strip()
    return httpd, port, token


def _stop_server(httpd):
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()


class _Client:
    def __init__(self, port):
        self.port = port

    def req(self, method, path, body=None, token=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=TIMEOUT)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if raw:
            payload = body
        else:
            payload = json.dumps(body) if body is not None else None
        try:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data
        finally:
            conn.close()


def _wait_for(cond, timeout=5.0, interval=0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(interval)
    return cond()


def _create_series(client, admin, entrants=None, **extra):
    body = {"name": "attack", "settings": SETTINGS.to_dict(),
            "entrants": entrants if entrants is not None else BOTS2, "worlds": 1}
    body.update(extra)
    status, data = client.req("POST", "/api/series", body, admin)
    assert status == 201, (status, data)
    return json.loads(data)["id"]


class _HeldStopRunner:
    """A game that never ends on its own and whose stop() blocks: the worker thread
    stays alive through the join window of stop() and delete()."""

    def __init__(self, release):
        self._release = release

    def start(self):
        pass

    def status(self):
        return {"state": "running"}

    def stop(self):
        self._release.wait(5)


class _QuickRunner:
    """A game that is over at once but yields no ranking: the series fails it fast
    and the worker goes on, so a series reaches "done" without a real engine."""

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


class _RankRunner:
    """A finished game the series can read a ranking from, without a real engine."""

    def __init__(self):
        self.game = types.SimpleNamespace(
            state=None,
            events=[{"type": "game_over", "data": {"ranking": [[0], [1]]}}])

    def start(self):
        pass

    def status(self):
        return {"state": "over"}

    def stop(self):
        pass


class _SlowDict(dict):
    """A dict whose iteration is widened step by step; the real dict iterator
    still checks the size, so a change during iteration raises, as it must."""

    def __iter__(self):
        real = super().__iter__()
        for key in real:
            time.sleep(0.1)
            yield key


# -- 1 and 2: the handlers read state() outside the try --------------------------


def test_stop_during_delete_must_not_answer_500(tmp_path, monkeypatch):
    httpd, port, admin = _start_server(tmp_path)
    monkeypatch.setattr(tournament_mod, "_JOIN_SECONDS", 0.3)
    release = threading.Event()
    started = threading.Event()

    def factory(spec, settings):
        started.set()
        return _HeldStopRunner(release)

    httpd.tournaments.make_runner = factory
    client = _Client(port)
    try:
        series_id = _create_series(client, admin)
        assert started.wait(5)
        result = {}

        def do_stop():
            result["status"] = client.req("POST", f"/api/series/{series_id}/stop", None, admin)[0]

        thread = threading.Thread(target=do_stop)
        thread.start()
        time.sleep(0.1)  # stop() is now waiting in its join window
        status, data = client.req("DELETE", f"/api/series/{series_id}", None, admin)
        assert status == 200, (status, data)
        thread.join(5)
        assert result["status"] in (200, 404, 409), result["status"]  # never 500
    finally:
        release.set()
        _stop_server(httpd)


def test_continue_during_delete_must_not_answer_500(tmp_path):
    httpd, port, admin = _start_server(tmp_path)
    httpd.tournaments.make_runner = lambda spec, settings: _QuickRunner()
    client = _Client(port)
    try:
        series_id = _create_series(client, admin)
        assert _wait_for(lambda: httpd.tournaments.state(series_id) != "running")
        real_continue = httpd.tournaments.continue_

        def slow_continue(sid):
            real_continue(sid)
            time.sleep(0.4)  # widen the window between continue_ and the handler's state() read

        httpd.tournaments.continue_ = slow_continue
        result = {}

        def do_continue():
            result["status"] = client.req("POST", f"/api/series/{series_id}/continue", None, admin)[0]

        thread = threading.Thread(target=do_continue)
        thread.start()
        time.sleep(0.15)  # continue_ is done; the handler has not read state() yet
        status, data = client.req("DELETE", f"/api/series/{series_id}", None, admin)
        assert status == 200, (status, data)
        thread.join(5)
        assert result["status"] in (200, 404, 409), result["status"]  # never 500
    finally:
        _stop_server(httpd)


# -- 3: a damaged results.jsonl ---------------------------------------------------


def test_damaged_results_file_breaks_the_whole_series_list(tmp_path):
    httpd, port, admin = _start_server(tmp_path)
    httpd.tournaments.make_runner = lambda spec, settings: _RankRunner()
    client = _Client(port)
    try:
        series_id = _create_series(client, admin)
        assert _wait_for(lambda: httpd.tournaments.state(series_id) == "done")
        path = Path(httpd.tournaments.folder) / series_id / "results.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        path.write_text(lines[0] + "\nnot json at all\n" + lines[1] + "\n", encoding="utf-8")
        status, data = client.req("GET", "/api/series", None, admin)
        assert status == 200, (status, data)  # the list must survive one damaged folder
        obj = json.loads(data)
        assert any(s["id"] == series_id for s in obj["series"])
        status, data = client.req("GET", f"/api/series/{series_id}", None, admin)
        assert status == 200, (status, data)
    finally:
        _stop_server(httpd)


# -- 4: _append_result truncates to a stale offset --------------------------------


def test_append_result_race_drops_a_finished_game(tmp_path):
    series = Series(tmp_path / "ser", [{"id": "g1"}, {"id": "g2"}], Settings(),
                    lambda spec, settings: None)
    # a valid record and a truncated last line, as after a crash mid-append
    series.results_path.write_text(json.dumps({"id": "g0"}, sort_keys=True) + "\npar",
                                   encoding="utf-8")
    real_load = series._load_results
    gate = threading.Event()
    paused = threading.Event()
    counter = {"n": 0}

    def hooked_load():
        result = real_load()
        counter["n"] += 1
        if counter["n"] == 1:
            paused.set()
            gate.wait(1)
        return result

    series._load_results = hooked_load
    errors = []

    def append_a():
        try:
            series._append_result({"id": "gA"})
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=append_a)
    thread.start()
    assert paused.wait(5)
    series._append_result({"id": "gB"})  # the second worker finishes its game while A waits
    gate.set()
    thread.join(5)
    assert not errors, errors
    ids = [json.loads(line)["id"]
           for line in series.results_path.read_text(encoding="utf-8").splitlines()]
    assert "gB" in ids, ids  # currently gB is cut away by A's stale truncate


# -- 5: _reap_series iterates tournament_records without the lock -----------------


def test_reap_series_iterates_tournament_records_unsynchronized(tmp_path):
    httpd, port, admin = _start_server(tmp_path)
    try:
        records = _SlowDict()
        records["abc-1"] = types.SimpleNamespace(id="abc-1")
        httpd.tournament_records = records
        stub = types.SimpleNamespace(server=httpd)
        errors = []

        def run_reap():
            try:
                Handler._reap_series(stub, "abc")
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run_reap)
        thread.start()
        time.sleep(0.05)
        with httpd.lock:
            records["abc-2"] = types.SimpleNamespace(id="abc-2")  # what _tournament_runner does
        thread.join(5)
        assert not errors, errors
    finally:
        _stop_server(httpd)


# -- verification: things that are sound ------------------------------------------


def test_model_vanishing_from_the_book_fails_the_games_cleanly(tmp_path):
    """A model deleted while its series exists: the games are refused in words, the
    series endpoints keep answering, nothing answers 500."""
    httpd, port, admin = _start_server(tmp_path)
    client = _Client(port)
    try:
        ids = []
        for name in ("m1", "m2"):
            status, data = client.req("POST", "/api/models",
                                      {"name": name, "url": "http://127.0.0.1:1/x", "model": "m"},
                                      admin)
            assert status == 201, (status, data)
            ids.append(json.loads(data)["id"])
        series_id = _create_series(client, admin,
                                   entrants=[{"name": "a", "model_id": ids[0]},
                                             {"name": "b", "model_id": ids[1]}])
        status, data = client.req("POST", f"/api/series/{series_id}/stop", None, admin)
        assert status == 200, (status, data)
        for model_id in ids:
            status, data = client.req("DELETE", f"/api/models/{model_id}", None, admin)
            assert status == 200, (status, data)
        status, data = client.req("POST", f"/api/series/{series_id}/continue", None, admin)
        assert status == 200, (status, data)
        assert _wait_for(lambda: httpd.tournaments.state(series_id) != "running", timeout=10)
        status, data = client.req("GET", f"/api/series/{series_id}", None, admin)
        assert status == 200, (status, data)
        obj = json.loads(data)
        failed = obj["progress"]["failed"]
        assert len(failed) == obj["progress"]["total"] == 2, obj["progress"]
        assert all("model in the book" in entry["why"] for entry in failed), failed
    finally:
        _stop_server(httpd)


def test_damaged_series_json_is_skipped_not_fatal(tmp_path):
    """A series folder whose plan file is damaged is skipped on load; the rest load."""
    folder = tmp_path / "series"
    bad = folder / "abcdefgh"
    bad.mkdir(parents=True)
    (bad / "series.json").write_text("{not json", encoding="utf-8")
    good = folder / "0123456789abcdef"
    good.mkdir(parents=True)
    (good / "series.json").write_text(json.dumps(
        {"id": "0123456789abcdef", "name": "g", "players": 2,
         "entrants": [{"name": "a", "bot": "greedy"}, {"name": "b", "bot": "random"}],
         "world_seeds": [1], "compare_talk": False, "parallel": 1,
         "settings": SETTINGS.to_dict()}), encoding="utf-8")
    tournaments = tournament_mod.Tournaments(folder, lambda spec, settings: None)
    assert [entry.id for entry in tournaments._entries.values()] == ["0123456789abcdef"]
    assert tournaments.state("0123456789abcdef") == "stopped"


def test_half_damaged_series_json_breaks_the_list(tmp_path):
    """A folder whose plan passes the shallow load check but lacks the rest of the plan."""
    folder = tmp_path / "series"
    half = folder / "abcdefgh"
    half.mkdir(parents=True)
    (half / "series.json").write_text(json.dumps(
        {"id": "abcdefgh", "players": 2,
         "entrants": [{"name": "a", "bot": "greedy"}, {"name": "b", "bot": "random"}],
         "world_seeds": [1]}), encoding="utf-8")  # compare_talk, parallel, settings, name missing
    tournaments = tournament_mod.Tournaments(folder, lambda spec, settings: None)
    assert tournaments.list() == []  # a plan that cannot run is skipped, never read with a KeyError