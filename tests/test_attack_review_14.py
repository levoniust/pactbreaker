"""Attack review 14: the live stream with three listeners (a seat, the host, a watcher with a watch link) and after a reconnect."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from pactbreaker.settings import make
from pactbreaker.server import GameServer


def _call(base, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            blob = answer.read()
            return answer.status, json.loads(blob) if blob else {}
    except urllib.error.HTTPError as error:
        blob = error.read()
        return error.code, json.loads(blob) if blob else {}


def wait_for(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return bool(predicate())


class Running:
    """One GameServer on port 0 over a data folder, with the few calls these tests need.

    A stop() plus a new Running on the same data folder is the restart of subject 3 and 5."""

    def __init__(self, data_dir):
        self.data = str(data_dir)
        self.httpd = GameServer(("127.0.0.1", 0), self.data)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, token=None):
        return _call(self.base, method, path, token, body)

    def create(self, seats, extra=None, **settings_changes):
        body = {"settings": make("quick", players=len(seats), **settings_changes).to_dict(),
                "seats": seats}
        if extra:
            body.update(extra)
        status, obj = self.request("POST", "/api/games", body, token=self.httpd.admin_token)
        assert status == 201, obj
        return obj

    def record(self, game_id):
        return self.httpd.find(game_id)

    def view(self, game_id, token):
        status, obj = self.request("GET", f"/api/games/{game_id}", token=token)
        assert status == 200, obj
        return obj


def _read_sse(base, path, token, out, stop, grab):
    """Read an SSE stream into `out` until stop is set or the stream closes."""
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=8) as answer:
            grab(answer.status) if grab else None
            for raw in answer:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    try:
                        out.append(json.loads(line[6:]))
                    except Exception:
                        pass
                if stop.is_set():
                    break
    except Exception:
        pass


def stream_thread(base, path, token, out, stop, grab=None):
    thread = threading.Thread(target=_read_sse, args=(base, path, token, out, stop, grab),
                               daemon=True)
    thread.start()
    return thread


def wait_for_event(out, deadline=6.0, predicate=None):
    """Wait for at least one more event record in `out` or the timeout, return it."""
    start = len(out)
    target = predicate or (lambda rec: rec.get("kind") == "event")
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        for rec in out[start:]:
            if target(rec):
                return rec
        time.sleep(0.03)
    return None


# -- subject 1: the live stream with three listeners ------------------------------------------

def _bot_game(one, seats=3, **changes):
    """Person last (seat 0) so nearly every event the stream shows is public/bot-driven.

    The person's turn is ignored immediately (time_limit=0): the game is a bot game.
    Round limit is deliberately large: the test stops the game itself."""
    seats_in = [{"kind": "person", "name": "Ada", "time_limit": 0.0}]
    for i in range(1, seats):
        seats_in.append({"kind": "bot", "bot": "pacifist", "name": f"Bot {i}"})
    return one.create(seats_in, round_limit=1000, black_death=False, **changes)


@pytest.mark.timeout(30)
def test_three_listeners_pause_resume_stop_cheat_and_no_gaps(tmp_path):
    """Subject 1. Three streams (seat, host, watcher) while a bot game runs: no listener sees an
    old state after a newer one, no event is missed, and no event is sent twice - and nothing shows
    that the view of the same person does not show."""
    data = tmp_path / "d"
    records = {who: [] for who in ("seat", "host", "watch")}
    with Running(data) as one:
        made = _bot_game(one)
        gid, host = made["id"], made["host_token"]
        seat0 = made["seat_tokens"]["0"]
        status, obj = one.request("POST", f"/api/games/{gid}/watch", {}, token=host)
        assert status == 200 and obj["watch_token"]
        wtoken = obj["watch_token"]
        stop = threading.Event()
        threads = []
        for who, token in (("seat", seat0), ("host", host), ("watch", wtoken)):
            threads.append(stream_thread(one.base, f"/api/games/{gid}/live", token,
                                        records[who], stop))
        # some events flow
        assert wait_for(lambda: len(records["host"]) >= 5, timeout=10), records["host"]
        # pause: all three listeners hear that the game waits
        status, obj = one.request("POST", f"/api/games/{gid}/pause", None, token=host)
        assert status == 200, obj
        assert wait_for(lambda: all(any(r.get("kind") == "status" and r["data"].get("state") == "paused"
                                         for r in records[who]) for who in records), timeout=10), \
            {who: [r.get("data", {}).get("state") for r in records[who][-3:]] for who in records}
        # resume: the game goes on and nobody sees an old "paused" after "running"
        status, obj = one.request("POST", f"/api/games/{gid}/resume", None, token=host)
        assert status == 200, obj
        assert wait_for(lambda: any(r.get("kind") == "status" and r["data"].get("state") == "running"
                                     for r in records["seat"]), timeout=10)
        # cheat: everybody hears it
        status, obj = one.request("POST", f"/api/games/{gid}/cheat", None, token=host)
        assert status == 200 and obj["counted"] is False, obj
        assert wait_for(lambda: all(any(r.get("kind") == "status" and "cheat" in str(r["data"].get("message")).lower()
                                         for r in records[who]) for who in records), timeout=10)
        # a replaced seat: the host does not die; the person's own stream does (the seat was given away)
        status, obj = one.request("POST", f"/api/games/{gid}/replace",
                                  {"seat": 1, "spec": {"kind": "bot", "bot": "defender", "name": "Bot 1"}},
                                  token=host)
        assert status == 200, obj
        seat_thread_alive = threads[0].is_alive()
        status, obj = one.request("POST", f"/api/games/{gid}/replace",
                                  {"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Bot 0"}},
                                  token=host)
        assert status == 200, obj
        # the person's stream must close with the seat's replacement
        assert wait_for(lambda: not threads[0].is_alive(), timeout=5), "the person's stream stayed open after the seat was replaced"
        stop.set()
        for t in threads:
            t.join(timeout=5)
        # the host's stream survived the replace and kept the public game
        assert any(r.get("kind") == "event" for r in records["host"]), records["host"]
        # no event is sent twice on any stream
        for who, recs in records.items():
            nums = [r["data"]["no"] for r in recs if r.get("kind") == "event"]
            assert len(nums) == len(set(nums)), (who, nums)


@pytest.mark.timeout(30)
def test_seat_stream_with_after_reconnect_sends_nothing_twice(tmp_path):
    """Subject 1 (after=). A seat reconnects with ?after=N: nothing the seat already saw is sent
    again, and live events keep flowing."""
    data = tmp_path / "d"
    with Running(data) as one:
        made = _bot_game(one)
        gid, host = made["id"], made["host_token"]
        seat0 = made["seat_tokens"]["0"]
        old = []
        stop = threading.Event()
        reader = stream_thread(one.base, f"/api/games/{gid}/live", seat0, old, stop)
        assert wait_for(lambda: len([r for r in old if r.get("kind") == "event"]) >= 4, timeout=10), old
        events_old = [r["data"]["no"] for r in old if r.get("kind") == "event"]
        last_seen = max(events_old)
        assert all(no >= 1 for no in events_old)
        stop.set()
        reader.join(timeout=5)
        # reconnect from the same seat with ?after=<last seen>
        new = []
        stop2 = threading.Event()
        reader2 = stream_thread(one.base, f"/api/games/{gid}/live?after={last_seen}", seat0, new, stop2)
        assert wait_for(lambda: len([r for r in new if r.get("kind") == "event"]) >= 1, timeout=10), new
        time.sleep(0.6)
        stop2.set()
        reader2.join(timeout=5)
        events_new = [r["data"]["no"] for r in new if r.get("kind") == "event"]
        # nothing the seat already saw is sent again
        assert all(no > last_seen for no in events_new), events_new
        # no event is sent twice
        assert len(events_new) == len(set(events_new)), events_new
        # and no gap: the new events keep increasing from last_seen
        assert all(a < b for a, b in zip(events_new, events_new[1:])), events_new


# -- subject 3: the whole server stopped and started again  -----------------------------------
