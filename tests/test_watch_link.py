"""Watch links: a watcher sees the public game only, and can do nothing.

Marker words are planted in a private message, a secret pact, thoughts, a
diary entry and a model name, then looked for in every answer a watcher
gets: the view, the live stream, odd inputs, a restart, and after the game
is over.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from pactbreaker.model import Pact, Phase
from pactbreaker.server import GameServer
from pactbreaker.settings import make

SECRETS = ("MKPRIV-wolf", "MKPACT-secret", "MKTHINK-x", "MKDIARY-x", "MKMODEL-secret", "MKPERSON-secret")
PUBLIC = "MKPUBLIC-ok"


def _call(base, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            raw = answer.read()
            return answer.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else {}


@pytest.fixture
def server(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path / "data"
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def make_game(base, admin, seats, **settings_changes):
    open_minds = settings_changes.pop("open_minds", False)
    settings = make("quick", **settings_changes).to_dict()
    settings["players"] = len(seats)
    status, made = _call(base, "POST", "/api/games",
                         token=admin, body={"settings": settings, "seats": seats,
                                            "open_minds": open_minds})
    assert status == 201, made
    return made


def seed_markers(httpd, game_id):
    """Private words, a secret pact, a public pact and a public word, all marked."""
    record = httpd.find(game_id)
    with record.runner._cv:  # no bot moves in between
        g = record.game
        g.state.pacts.append(Pact(id=1, a=0, b=1,
                                  terms={"kind": "ceasefire", "rounds": 3, "secret": True,
                                         "text": "MKPACT-secret"},
                                  signed_round=1, last_round=4))
        g.state.pacts.append(Pact(id=2, a=0, b=1,
                                  terms={"kind": "ceasefire", "rounds": 3, "secret": False,
                                         "text": PUBLIC},
                                  signed_round=1, last_round=4))
        record.runner.thoughts.append({"no": 1, "seat": 0, "turn_no": 0, "kind": "thinking",
                                       "text": "MKTHINK-x"})
        record.runner.thoughts.append({"no": 2, "seat": 0, "turn_no": 0, "kind": "diary",
                                       "text": "MKDIARY-x"})
        events = [
            {"no": len(g.events) + 1, "type": "message", "visible_to": [0, 1],
             "data": {"from": 0, "to": 1, "text": "MKPRIV-wolf"}},
            {"no": len(g.events) + 2, "type": "message", "visible_to": None,
             "data": {"from": 0, "to": "all", "text": PUBLIC}},
        ]
        g.events.extend(events)
        httpd.store.append(game_id, g, events)
    for event in events:
        record.hub.publish("event", event)
    record.hub.publish("thinking", {"seat": 0, "text": "MKTHINK-x"})
    record.hub.publish("diary", {"seat": 0, "text": "MKDIARY-x"})


def collect_stream(base, path, token, seconds=1.5):
    """Read the first records of a stream for a little while, then stop."""
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    records = []
    try:
        with urllib.request.urlopen(request, timeout=5) as stream:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                stream.timeout = 0.5
                try:
                    line = stream.readline()
                except OSError:
                    break
                if not line:
                    break
                if line.startswith(b"data: "):
                    records.append(json.loads(line[6:].decode()))
    except OSError:
        pass
    return records


def test_watch_link_is_host_only_and_replaces_the_old_one(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    path = f"/api/games/{made['id']}"
    assert _call(base, "POST", path + "/watch", token=httpd.admin_token, body={})[0] == 403
    assert _call(base, "POST", path + "/watch", body={})[0] == 403
    assert _call(base, "POST", path + "/watch", token=made["seat_tokens"]["0"], body={})[0] == 403
    status, first = _call(base, "POST", path + "/watch", token=made["host_token"], body={})
    assert status == 200 and len(first["watch_token"]) == 64
    status, second = _call(base, "POST", path + "/watch", token=made["host_token"], body={})
    assert status == 200 and second["watch_token"] != first["watch_token"]
    assert _call(base, "GET", path, token=first["watch_token"])[0] == 403
    status, view = _call(base, "GET", path, token=second["watch_token"])
    assert status == 200 and view["you"]["role"] == "watch" and view["you"]["seat"] is None
    assert "room" not in view and view["you"]["facts"] is None


def test_watcher_sees_public_only_and_can_do_nothing(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"},
        {"kind": "bot", "bot": "greedy", "name": "Cleo"}])
    seed_markers(httpd, made["id"])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    watch = issued["watch_token"]
    status, view = _call(base, "GET", f"/api/games/{made['id']}", token=watch)
    assert status == 200
    blob = json.dumps(view)
    assert PUBLIC in blob
    for secret in SECRETS:
        assert secret not in blob, secret
    assert view["seats"][2]["model"] is None
    assert _call(base, "GET", f"/api/games/{made['id']}/thoughts", token=watch)[0] == 403
    for method, path, body in (
        ("POST", f"/api/games/{made['id']}/act", {"action": {"type": "end_turn"}, "number": 0}),
        ("POST", f"/api/games/{made['id']}/pause", None),
        ("POST", f"/api/games/{made['id']}/cheat", None),
        ("POST", f"/api/games/{made['id']}/speech", {"no": 1}),
        ("POST", f"/api/games/{made['id']}/watch", {}),
        ("POST", f"/api/games/{made['id']}/free", {"seat": 0}),
    ):
        assert _call(base, method, path, token=watch, body=body)[0] == 403, path
    records = collect_stream(base, f"/api/games/{made['id']}/live", watch, seconds=1.2)
    assert records and PUBLIC in json.dumps(records)
    assert not any(rec["kind"] in ("text", "thinking", "diary") for rec in records)
    for secret in SECRETS:
        assert secret not in json.dumps(records), secret
    # ending the link takes the token away at once
    status, ended = _call(base, "POST", f"/api/games/{made['id']}/watch",
                          token=made["host_token"], body={"off": True})
    assert status == 200 and ended == {"off": True}
    assert _call(base, "GET", f"/api/games/{made['id']}", token=watch)[0] == 403


def test_watcher_sees_no_numbers_under_fog(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}],
        fog=True)
    record = httpd.find(made["id"])
    with record.runner._cv:
        g = record.game
        events = [
            {"no": len(g.events) + 1, "type": "attack_started", "visible_to": None,
             "data": {"from": 0, "to": 1, "attacker": 0, "defender": 1, "armies": 5, "defenders": 4},
             "clear_to": [0]},
            {"no": len(g.events) + 2, "type": "roll", "visible_to": None,
             "data": {"from": 0, "to": 1, "attack": [6], "defend": [5],
                      "attack_loss": 1, "defend_loss": 0},
             "clear_to": [0]},
        ]
        g.events.extend(events)
        httpd.store.append(made["id"], g, events)
    for event in events:
        record.hub.publish("event", event)
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    status, view = _call(base, "GET", f"/api/games/{made['id']}", token=issued["watch_token"])
    assert status == 200
    assert {t["armies"] for t in view["territories"]} == {None}
    assert not any(e["type"] == "roll" for e in view["events"])
    assert all(e["data"].get("armies") is None for e in view["events"] if e["type"] == "attack_started")
    assert "clear_to" not in json.dumps(view)


def test_open_minds_stay_closed_for_a_watcher_without_minds(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}],
        open_minds=True)
    seed_markers(httpd, made["id"])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={"minds": True})
    status, view = _call(base, "GET", f"/api/games/{made['id']}", token=issued["watch_token"])
    assert status == 200 and view["you"]["minds_open"] is False
    for secret in SECRETS:
        assert secret not in json.dumps(view), secret


def test_minds_only_in_a_no_person_game(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "bot", "bot": "greedy", "name": "Ada"}, {"kind": "bot", "bot": "defender", "name": "Ben"}])
    _call(base, "POST", f"/api/games/{made['id']}/pause", token=made["host_token"])
    seed_markers(httpd, made["id"])
    _, closed = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    _, view = _call(base, "GET", f"/api/games/{made['id']}", token=closed["watch_token"])
    assert view["you"]["minds_open"] is False
    assert "MKPRIV-wolf" not in json.dumps(view)
    _, open_ = _call(base, "POST", f"/api/games/{made['id']}/watch",
                     token=made["host_token"], body={"minds": True})
    status, view = _call(base, "GET", f"/api/games/{made['id']}", token=open_["watch_token"])
    assert status == 200 and view["you"]["minds_open"] is True
    assert "MKPRIV-wolf" in json.dumps(view) and "MKPACT-secret" in json.dumps(view)


def test_model_names_and_personalities_stay_hidden(server):
    httpd, base, _data = server
    status, model = _call(base, "POST", "/api/models", token=httpd.admin_token, body={
        "name": "MKMODEL-secret", "url": "http://127.0.0.1:9/v1", "model": "MKMODEL-secret"})
    assert status == 201, model
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"},
        {"kind": "llm", "name": "Ben", "model_id": model["id"], "personality": "MKPERSON-secret"}])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    _, view = _call(base, "GET", f"/api/games/{made['id']}", token=issued["watch_token"])
    assert view["seats"][1]["model"] is None
    assert view["seats"][1]["personality"] is None
    assert "MKMODEL-secret" not in json.dumps(view) and "MKPERSON-secret" not in json.dumps(view)


def test_watch_token_survives_a_restart_and_stays_a_hash(server, tmp_path):
    httpd, base, data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    watch = issued["watch_token"]
    vault_text = (data / "watch-tokens.json").read_text(encoding="utf-8")
    assert watch not in vault_text
    assert hashlib.sha256(watch.encode()).hexdigest() in vault_text
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()
    again = GameServer(("127.0.0.1", 0), str(data))
    thread = threading.Thread(target=again.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        base2 = f"http://127.0.0.1:{again.server_address[1]}"
        status, view = _call(base2, "GET", f"/api/games/{made['id']}", token=watch)
        assert status == 200 and view["you"]["role"] == "watch"
        assert _call(base2, "POST", f"/api/games/{made['id']}/pause", token=watch)[0] == 403
    finally:
        again.stop_games()
        again.shutdown()
        again.server_close()
        thread.join(timeout=5)


def test_watcher_sees_everything_after_the_game_is_over(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    seed_markers(httpd, made["id"])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    watch = issued["watch_token"]
    record = httpd.find(made["id"])
    with record.runner._cv:
        g = record.game
        g.state.phase = Phase.OVER
        g.state.winner = 0
        event = {"no": len(g.events) + 1, "type": "game_over", "visible_to": None,
                 "data": {"winner": 0, "ranking": [0, 1], "reason": "test"}}
        g.events.append(event)
        httpd.store.append(made["id"], g, [event])
    record.hub.publish("event", event)
    status, view = _call(base, "GET", f"/api/games/{made['id']}", token=watch)
    assert status == 200 and view["you"]["minds_open"] is True
    for secret in ("MKPRIV-wolf", "MKPACT-secret"):
        assert secret in json.dumps(view), secret


def test_odd_watch_bodies(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    path = f"/api/games/{made['id']}/watch"
    assert _call(base, "POST", path, token=made["host_token"], body={"minds": "yes"})[0] == 400
    assert _call(base, "POST", path, token=made["host_token"], body={"off": 1})[0] == 400
    assert _call(base, "POST", path, token=made["host_token"])[0] == 200  # no body at all
    assert _call(base, "GET", f"/api/games/{made['id']}/watch", token=made["host_token"])[0] == 404
    assert _call(base, "POST", "/api/games/nope/watch", token=made["host_token"], body={})[0] == 404


def test_ending_a_link_closes_its_streams(server):
    httpd, base, _data = server
    made = make_game(base, httpd.admin_token, [
        {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _, issued = _call(base, "POST", f"/api/games/{made['id']}/watch",
                      token=made["host_token"], body={})
    sock = socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5)
    try:
        request = (f"GET /api/games/{made['id']}/live HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                   f"Authorization: Bearer {issued['watch_token']}\r\n\r\n")
        sock.sendall(request.encode())
        first = b""
        while b"\r\n\r\n" not in first:
            chunk = sock.recv(4096)
            if not chunk:
                raise AssertionError("stream closed before the headers")
            first += chunk
        assert b" 200 " in first.split(b"\r\n", 1)[0]
        _call(base, "POST", f"/api/games/{made['id']}/watch",
              token=made["host_token"], body={"off": True})
        sock.settimeout(3)
        try:
            while sock.recv(4096):
                pass  # drain what was already sent before the close
        except socket.timeout:
            raise AssertionError("the stream stayed open after the link ended") from None
    finally:
        sock.close()
