"""Attack review, round 16, part A: who may see and do what on the server.

Every probe plays through a real GameServer on port 0 (CONTRACTS.md, server.py).
Caller kinds: admin, host, each seat, watcher with and without minds, nobody,
a link of another game, and an old link that was replaced / freed / ended.
Secrets hunted: model and bot names, personalities, private talk, secret pacts,
thoughts, dice keys, tokens, paths. No test reads a live stream to its end;
each is @pytest.mark.timeout(30) and kept under 3 seconds.
"""

from __future__ import annotations

import http.client
import http.server
import json
import socket
import threading
import time

import pytest

from pactbreaker import bots, views
from pactbreaker.server import GameServer

PERSONS3 = [{"kind": "person", "name": n} for n in ("Ann", "Ben", "Cleo")]
PERSONS2 = [{"kind": "person", "name": n} for n in ("Ann", "Ben")]


@pytest.fixture()
def srv(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class Client:
    def __init__(self, server):
        self.port = server.server_address[1]
        self.admin = server.admin_token

    def req(self, method, path, body=None, token=None, raw=None, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload


def make_game(client, seats, settings=None, **kw):
    status, game = client.req("POST", "/api/games",
                              {"settings": settings or {"players": len(seats), "territories": 12, "regions": 3},
                               "seats": seats, **kw}, client.admin)
    assert status == 201, game
    return game


def toks_of(game):
    return {int(k): v for k, v in game["seat_tokens"].items()}


def view(client, gid, token):
    status, body = client.req("GET", f"/api/games/{gid}", token=token)
    assert status == 200, body
    return body


def act(client, gid, toks, seat, action):
    number = view(client, gid, toks[seat]).get("number")
    return client.req("POST", f"/api/games/{gid}/act", {"action": action, "number": number}, toks[seat])


def drive_placements(client, gid, toks, server):
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        rec = server.find(gid)
        if rec.game.state.phase.value != "placement":
            return
        awaiting = rec.game.awaiting()
        if awaiting and awaiting[0]["seat"] in toks:
            seat = awaiting[0]["seat"]
            shown = view(client, gid, toks[seat])
            owned = [t["id"] for t in shown["territories"] if t["owner"] == seat]
            status, body = act(client, gid, toks, seat,
                               {"type": "place", "placements": [{"territory": owned[0], "armies": shown["turn"]["armies_due"]}]
                                if shown["turn"]["armies_due"] else []})
            assert status == 200, body
        time.sleep(0.01)
    raise AssertionError("placements did not finish")


def drive_first_reinforce(client, gid, toks, server):
    drive_placements(client, gid, toks, server)
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        rec = server.find(gid)
        if rec.game.state.phase.value == "reinforce" and rec.game.awaiting() and rec.game.awaiting()[0]["seat"] in toks:
            seat = rec.game.awaiting()[0]["seat"]
            shown = view(client, gid, toks[seat])
            owned = [t["id"] for t in shown["territories"] if t["owner"] == seat]
            status, body = act(client, gid, toks, seat,
                               {"type": "place", "placements": [{"territory": owned[0], "armies": shown["turn"]["armies_due"]}]})
            assert status == 200, body
            return seat
        time.sleep(0.01)
    raise AssertionError("no person reinforce turn")


def collect_stream(server, path, token, stop_after=None, wait=2.5):
    """Read a live stream into a list, stopping at stop_after records or on timeout/close."""
    out: list = []

    def run():
        try:
            sock = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=3)
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                         f"Authorization: Bearer {token}\r\nConnection: close\r\n\r\n".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    return
                head += chunk
            data = head.split(b"\r\n\r\n", 1)[1]
            while True:
                while b"\n\n" in data:
                    rec, data = data.split(b"\n\n", 1)
                    if rec.startswith(b"data: "):
                        out.append(json.loads(rec[6:]))
                    if stop_after and len(out) >= stop_after:
                        sock.close()
                        return
                sock.settimeout(1.0)
                try:
                    chunk = sock.recv(65536)
                except OSError:
                    return
                if not chunk:
                    return
                data += chunk
        except OSError:
            return

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=wait)
    return out, thread


def raw_get(server, path, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=3)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp.status, payload


# ------------------------------------------------------------------ the matrix

@pytest.mark.timeout(30)
def test_read_endpoints_against_every_caller(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    watch = made["watch_token"]
    other = make_game(client, PERSONS2)
    callers = {"host": host, "seat0": toks[0], "seat1": toks[1], "watch": watch,
               "none": None, "admin": client.admin, "other_host": other["host_token"],
               "other_seat": list(other["seat_tokens"].values())[0], "bad": "0" * 64}
    for label, token in callers.items():
        assert client.req("GET", f"/api/games/{gid}", token=token)[0] == (200 if label in ("host", "seat0", "seat1", "watch") else 403), label
        assert client.req("GET", f"/api/games/{gid}/thoughts", token=token)[0] == 403, label
        assert client.req("GET", f"/api/games/{gid}/report", token=token)[0] == 403, label
        assert client.req("GET", f"/api/games/{gid}/export", token=token)[0] == (200 if label == "admin" else 403), label
        assert client.req("GET", f"/api/games/{gid}/interviews", token=token)[0] == (409 if label in ("host", "seat0", "seat1", "watch") else 403), label
    # a watch token is read-only on every POST of this game
    for path, body in [("act", {"action": {"type": "end_turn"}, "number": 0}), ("pause", {}), ("cheat", {}),
                       ("fork", {"event_no": 1}), ("watch", {}), ("free", {"seat": 0})]:
        assert client.req("POST", f"/api/games/{gid}/{path}", body, watch)[0] == 403, path


@pytest.mark.timeout(30)
def test_host_only_posts_and_act(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    # act: nobody but a seat; a seat with a stale number gets 409, not a move
    for token in (host, None, client.admin, "0" * 64):
        assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": 0}, token)[0] == 403
    assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": 0}, toks[0])[0] == 409
    # pause / resume / stop / continue: host only
    for path in ("pause", "resume", "stop", "continue"):
        for token in (toks[0], None, client.admin):
            assert client.req("POST", f"/api/games/{gid}/{path}", {}, token)[0] == 403, (path, token)
        assert client.req("POST", f"/api/games/{gid}/{path}", {}, host)[0] == 200, path
    # fork with people and closed minds: host gets 409 still_secret, others 403
    assert client.req("POST", f"/api/games/{gid}/fork", {"event_no": 2}, toks[0])[0] == 403
    assert client.req("POST", f"/api/games/{gid}/fork", {"event_no": 2}, host)[0] == 409
    # replace: host only, and the old seat token dies at once
    assert client.req("POST", f"/api/games/{gid}/replace",
                      {"seat": 1, "spec": {"kind": "bot", "bot": "greedy", "name": "X"}}, toks[0])[0] == 403
    assert client.req("POST", f"/api/games/{gid}/replace",
                      {"seat": 1, "spec": {"kind": "bot", "bot": "greedy", "name": "X"}}, host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}", token=toks[1])[0] == 403
    # free: host only; the freed seat's token dies
    assert client.req("POST", f"/api/games/{gid}/free", {"seat": 0}, toks[1])[0] == 403
    assert client.req("POST", f"/api/games/{gid}/free", {"seat": 0}, host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}", token=toks[0])[0] == 403
    assert client.req("POST", f"/api/games/{gid}/free", {"seat": 0}, host)[0] == 409


@pytest.mark.timeout(30)
def test_watch_creation_replacement_and_off(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host = game["id"], game["host_token"]
    assert client.req("POST", f"/api/games/{gid}/watch", {}, list(game["seat_tokens"].values())[0])[0] == 403
    status, first = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    assert status == 200 and len(first["watch_token"]) == 64
    assert client.req("GET", f"/api/games/{gid}", token=first["watch_token"])[0] == 200
    status, second = client.req("POST", f"/api/games/{gid}/watch", {"minds": True}, host)
    assert status == 200 and second["watch_token"] != first["watch_token"]
    assert client.req("GET", f"/api/games/{gid}", token=first["watch_token"])[0] == 403
    assert client.req("GET", f"/api/games/{gid}", token=second["watch_token"])[0] == 200
    assert client.req("POST", f"/api/games/{gid}/watch", {"off": True}, host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}", token=second["watch_token"])[0] == 403
    assert client.req("POST", f"/api/games/{gid}/watch", {"off": "yes"}, host)[0] == 400
    assert client.req("POST", f"/api/games/{gid}/watch", {"minds": 1}, host)[0] == 400


@pytest.mark.timeout(30)
def test_cheat_opens_for_people_but_not_for_a_watcher(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    watch = made["watch_token"]
    assert client.req("POST", f"/api/games/{gid}/cheat", {}, watch)[0] == 403
    assert client.req("POST", f"/api/games/{gid}/cheat", {}, toks[0])[0] == 200
    assert view(client, gid, toks[0])["seat"] is None  # spectator view once minds are open
    assert client.req("GET", f"/api/games/{gid}/thoughts", token=toks[0])[0] == 200
    watched = view(client, gid, watch)
    assert watched["you"]["minds_open"] is False
    assert watched["seat"] == 2  # the outsider sentinel, not a real seat
    assert client.req("GET", f"/api/games/{gid}/thoughts", token=watch)[0] == 403


# ------------------------------------------------------------ secrets, in play

@pytest.mark.timeout(30)
def test_private_talk_and_secret_pact_never_reach_outsiders(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    seat = drive_first_reinforce(client, gid, toks, srv)
    other, third = (seat + 1) % 3, (seat + 2) % 3
    status, body = act(client, gid, toks, seat,
                       {"type": "message", "to": other, "text": "SECRET-PRIVATE-16A"})
    assert status == 200, body
    status, body = act(client, gid, toks, other, {"type": "reply", "id": 0, "text": "SECRET-REPLY-16A"})
    assert status == 200, body
    terms = {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}}
    status, body = act(client, gid, toks, seat,
                       {"type": "offer", "to": other, "terms": terms, "sources": [], "text": "SECRET-OFFER-16A"})
    assert status == 200, body
    shown = view(client, gid, toks[other])
    oid = shown["turn"]["open"][0]["id"]
    status, body = act(client, gid, toks, other,
                       {"type": "answer", "id": oid, "answer": "accept", "sources": [], "text": "SECRET-ANSWER-16A"})
    assert status == 200, body
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    outsiders = [("host", host), ("third", toks[third]), ("watch", made["watch_token"])]
    for label, token in outsiders:
        shown = view(client, gid, token)
        blob = json.dumps(shown)
        for marker in ("SECRET-PRIVATE-16A", "SECRET-REPLY-16A", "SECRET-OFFER-16A", "SECRET-ANSWER-16A"):
            assert marker not in blob, (label, marker)
        assert shown["pacts"] == [], label
        assert [e["no"] for e in shown["events"]] == list(range(1, len(shown["events"]) + 1)), label
    for party in (seat, other):
        shown = view(client, gid, toks[party])
        assert shown["pacts"] and shown["pacts"][0]["id"] % 2 == 1  # a secret pact gets an odd number
        assert "SECRET-OFFER-16A" in json.dumps(shown)
    assert "clear_to" not in json.dumps([view(client, gid, t) for _, t in outsiders])


@pytest.mark.timeout(30)
def test_act_number_is_the_callers_visible_count_not_the_real_one(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    seat = drive_first_reinforce(client, gid, toks, srv)
    other, third = (seat + 1) % 3, (seat + 2) % 3
    assert act(client, gid, toks, seat, {"type": "message", "to": other, "text": "HIDDEN-16A"})[0] == 200
    real = len(srv.find(gid).game.events)
    visible = view(client, gid, toks[third]).get("number")
    assert visible == real - 1  # the private message is hidden from the third seat
    assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": real}, toks[third])[0] == 409
    assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": visible + 1}, toks[third])[0] == 409
    # with the right visible number the stale check passes and the engine refuses instead
    assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": visible}, toks[third])[0] == 400


@pytest.mark.timeout(30)
def test_open_minds_watchers_stay_outsiders_until_over(srv):
    client = Client(srv)
    seats = [{"kind": "person", "name": "Ann"},
             {"kind": "bot", "name": "Ben", "bot": "greedy", "personality": "schemer"},
             {"kind": "bot", "name": "Cleo", "bot": "traitor"}]
    game = make_game(client, seats, open_minds=True)
    gid, host = game["id"], game["host_token"]
    host_view = view(client, gid, host)
    assert host_view["seats"][1]["personality"] == "schemer" and host_view["seats"][1]["bot"] == "greedy"
    for minds in (False, True):  # a person plays: minds:true for a watch link changes nothing
        _, made = client.req("POST", f"/api/games/{gid}/watch", {"minds": minds}, host)
        shown = view(client, gid, made["watch_token"])
        assert shown["you"]["minds_open"] is False
        assert all(s["personality"] is None and "bot" not in s for s in shown["seats"])
        assert client.req("GET", f"/api/games/{gid}/thoughts", token=made["watch_token"])[0] == 403


@pytest.mark.timeout(30)
def test_bot_only_watch_minds_only_when_asked(srv):
    client = Client(srv)
    game = make_game(client, [{"kind": "bot", "name": "A", "bot": "greedy"},
                              {"kind": "bot", "name": "B", "bot": "defender"}])
    gid, host = game["id"], game["host_token"]
    srv.find(gid).runner.thoughts.append({"no": 1, "seat": 0, "turn_no": 0, "kind": "thinking", "text": "BOT-THINK-16A"})
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    shown = view(client, gid, made["watch_token"])
    assert all("bot" not in s for s in shown["seats"])
    assert client.req("GET", f"/api/games/{gid}/thoughts", token=made["watch_token"])[0] == 403
    _, made = client.req("POST", f"/api/games/{gid}/watch", {"minds": True}, host)
    shown = view(client, gid, made["watch_token"])
    assert [s.get("bot") for s in shown["seats"]] == ["greedy", "defender"]
    assert client.req("GET", f"/api/games/{gid}/thoughts", token=made["watch_token"])[0] == 200


@pytest.mark.timeout(30)
def test_fog_views_and_live_hide_other_numbers(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3, {"players": 3, "territories": 24, "regions": 5, "fog": True})
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    drive_first_reinforce(client, gid, toks, srv)
    host_view = view(client, gid, host)
    assert {t["armies"] for t in host_view["territories"]} == {None}
    assert "clear_to" not in json.dumps(host_view)
    seat_view = view(client, gid, toks[0])
    lands = seat_view["territories"]
    mine = {number for number, land in enumerate(lands) if land["owner"] == 0}
    seen = mine | {b if a in mine else a for a, b in seat_view["world"]["edges"] if a in mine or b in mine}
    assert {number for number, land in enumerate(lands) if land["armies"] is not None} == seen  # these and no others
    assert "clear_to" not in json.dumps(seat_view)
    live, thread = collect_stream(srv, f"/api/games/{gid}/live", toks[0])
    assert not thread.is_alive()
    events = [r["data"] for r in live if r["kind"] == "event"]
    assert events == seat_view["events"] and len(events) == 9
    live, thread = collect_stream(srv, f"/api/games/{gid}/live", host)
    assert not thread.is_alive()
    events = [r["data"] for r in live if r["kind"] == "event"]
    assert events == host_view["events"] and not any(e["type"] == "roll" for e in events)


# ----------------------------------------------------------------------- rooms

@pytest.mark.timeout(30)
def test_room_join_once_and_free_rejoin_mid_game(srv):
    client = Client(srv)
    seats = [{"kind": "person", "name": "Ann"}, {"kind": "person", "name": "Ben"},
             {"kind": "bot", "name": "Cleo", "bot": "greedy"}]
    game = make_game(client, seats, open_seats=[1])
    gid, host, room = game["id"], game["host_token"], game["room"]
    assert sorted(game["seat_tokens"]) == ["0"]
    assert [f["seat"] for f in client.req("GET", f"/api/rooms/{room}")[1]["free"]] == [1]
    status, joined = client.req("POST", f"/api/rooms/{room}/join", {"seat": 1, "name": "Late Ben"})
    assert status == 200 and joined["seat"] == 1
    assert client.req("POST", f"/api/rooms/{room}/join", {"seat": 1, "name": "Other"})[0] == 409
    assert client.req("POST", f"/api/rooms/{room}/join", {"seat": 2, "name": "Bot"})[0] == 400
    assert client.req("GET", "/api/rooms/ZZZZZZZZ")[0] == 404
    # drive past the placements, then free and rejoin: the old link dies, the new one works
    toks = {0: game["seat_tokens"]["0"], 1: joined["token"]}
    drive_placements(client, gid, toks, srv)
    assert client.req("POST", f"/api/games/{gid}/free", {"seat": 0}, host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}", token=game["seat_tokens"]["0"])[0] == 403
    status, rejoined = client.req("POST", f"/api/rooms/{room}/join", {"seat": 0, "name": "Replacement"})
    assert status == 200
    assert view(client, gid, rejoined["token"])["you"]["seat"] == 0


@pytest.mark.timeout(30)
def test_two_joins_at_once_leave_the_seat_with_one_person(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2, open_seats=[1])
    gid, room = game["id"], game["room"]
    barrier, results = threading.Barrier(2), []

    def join():
        barrier.wait(timeout=3)
        conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
        conn.request("POST", f"/api/rooms/{room}/join",
                     body=json.dumps({"seat": 1, "name": "Guest"}).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        results.append(resp.status)
        resp.read()
        conn.close()

    threads = [threading.Thread(target=join) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert sorted(results) == [200, 409]


@pytest.mark.timeout(30)
def test_fork_keeps_one_seat_and_frees_the_rest(srv):
    client = Client(srv)
    seats = [{"kind": "person", "name": "Ann"}, {"kind": "person", "name": "Ben"},
             {"kind": "bot", "name": "GreedyBot", "bot": "greedy"}]
    game = make_game(client, seats)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    assert [p["name"] for p in view(client, gid, toks[0])["players"]] == ["Ann", "Ben", "Ada"]
    assert client.req("POST", f"/api/games/{gid}/cheat", {}, host)[0] == 200
    other = make_game(client, PERSONS2)
    status, copy = client.req("POST", f"/api/games/{gid}/fork",
                              {"event_no": 2, "seat_token": list(other["seat_tokens"].values())[0]}, host)
    assert status == 201 and copy["seat_tokens"] == {}  # a link of another game keeps nobody
    assert {f["seat"] for f in client.req("GET", f"/api/rooms/{copy['room']}")[1]["free"]} == {0, 1}
    status, copy = client.req("POST", f"/api/games/{gid}/fork", {"event_no": 2, "seat_token": toks[1]}, host)
    assert status == 201 and set(copy["seat_tokens"]) == {"1"}
    assert [p["name"] for p in view(client, copy["id"], copy["seat_tokens"]["1"])["players"]] == ["Ann", "Ben", "Ada"]
    assert client.req("GET", f"/api/games/{copy['id']}", token=toks[0])[0] == 403
    assert client.req("POST", f"/api/rooms/{copy['room']}/join", {"seat": 0, "name": "New Ann"})[0] == 200


# ----------------------------------------------------------------------- live

@pytest.mark.timeout(30)
def test_live_replay_after_and_a_public_event_arriving_mid_stream(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    seat = drive_first_reinforce(client, gid, toks, srv)
    third = (seat + 2) % 3
    live, thread = collect_stream(srv, f"/api/games/{gid}/live?after=5", toks[third], stop_after=6)
    assert not thread.is_alive()
    events = [r["data"] for r in live if r["kind"] == "event"]
    assert [e["no"] for e in events] == [6, 7, 8, 9, 10] or events[0]["no"] == 6
    # a public event while connected arrives live, exactly once, in view order
    out: list = []
    thread = threading.Thread(target=lambda: collect_stream_into(srv, f"/api/games/{gid}/live", toks[third], out),
                              daemon=True)
    thread.start()
    time.sleep(0.4)
    assert act(client, gid, toks, seat, {"type": "end_turn"})[0] == 200
    thread.join(timeout=3)
    assert not thread.is_alive()
    events = [r["data"] for r in out if r["kind"] == "event"]
    assert len(events) == len({e["no"] for e in events})
    assert events == view(client, gid, toks[third])["events"][:len(events)]
    assert events[-1]["type"] == "turn_started"


def collect_stream_into(server, path, token, out):
    """Collect a stream until the socket goes quiet (used for the mid-stream event test)."""
    try:
        sock = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=3)
        sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                     f"Authorization: Bearer {token}\r\nConnection: close\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                return
            head += chunk
        data = head.split(b"\r\n\r\n", 1)[1]
        while True:
            while b"\n\n" in data:
                rec, data = data.split(b"\n\n", 1)
                if rec.startswith(b"data: "):
                    out.append(json.loads(rec[6:]))
            sock.settimeout(1.0)
            try:
                chunk = sock.recv(65536)
            except OSError:
                return
            if not chunk:
                return
            data += chunk
    except OSError:
        return


@pytest.mark.timeout(30)
def test_live_private_reply_is_not_sent_to_a_third_seat(srv):
    client = Client(srv)
    game = make_game(client, PERSONS3)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    seat = drive_first_reinforce(client, gid, toks, srv)
    other, third = (seat + 1) % 3, (seat + 2) % 3
    assert act(client, gid, toks, seat, {"type": "message", "to": other, "text": "SECRET-LIVE-16A"})[0] == 200
    out: list = []
    thread = threading.Thread(target=lambda: collect_stream_into(srv, f"/api/games/{gid}/live", toks[third], out),
                              daemon=True)
    thread.start()
    time.sleep(0.35)
    shown = view(client, gid, toks[other])
    assert act(client, gid, toks, other, {"type": "reply", "id": shown["turn"]["open"][0]["id"], "text": "SECRET-LIVE-REPLY-16A"})[0] == 200
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert "SECRET-LIVE" not in json.dumps(out)


@pytest.mark.timeout(30)
def test_replacing_a_seat_closes_its_live_stream(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    out: list = []
    thread = threading.Thread(target=lambda: collect_stream_into(srv, f"/api/games/{gid}/live", toks[0], out),
                              daemon=True)
    thread.start()
    time.sleep(0.35)
    assert client.req("POST", f"/api/games/{gid}/replace",
                      {"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "NewBot"}}, host)[0] == 200
    thread.join(timeout=3)
    assert not thread.is_alive()  # the stream ended by itself, not on timeout
    assert client.req("GET", f"/api/games/{gid}", token=toks[0])[0] == 403


@pytest.mark.timeout(30)
def test_ending_a_watch_link_closes_its_live_stream(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host = game["id"], game["host_token"]
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    out: list = []
    thread = threading.Thread(target=lambda: collect_stream_into(srv, f"/api/games/{gid}/live", made["watch_token"], out),
                              daemon=True)
    thread.start()
    time.sleep(0.35)
    assert client.req("POST", f"/api/games/{gid}/watch", {"off": True}, host)[0] == 200
    thread.join(timeout=3)
    assert not thread.is_alive()


# ------------------------------------------------------------------ restart

@pytest.mark.timeout(30)
def test_old_links_restore_after_a_restart_and_open_rotates_them(tmp_path):
    data = str(tmp_path / "data")
    server1 = GameServer(("127.0.0.1", 0), data)
    thread1 = threading.Thread(target=server1.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread1.start()
    try:
        client = Client(server1)
        game = make_game(client, [{"kind": "person", "name": "Ann"}, {"kind": "person", "name": "Ben"},
                                  {"kind": "bot", "name": "Cleo", "bot": "greedy"}])
        gid, host, toks = game["id"], game["host_token"], toks_of(game)
        assert client.req("POST", f"/api/games/{gid}/free", {"seat": 1}, host)[0] == 200
        _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
        watch = made["watch_token"]
    finally:
        server1.stop_games()
        server1.shutdown()
        server1.server_close()
        thread1.join(timeout=3)
    server2 = GameServer(("127.0.0.1", 0), data)
    thread2 = threading.Thread(target=server2.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread2.start()
    try:
        client = Client(server2)
        assert client.req("GET", f"/api/games/{gid}", token=toks[0])[0] == 200
        assert client.req("GET", f"/api/games/{gid}", token=host)[0] == 200
        assert client.req("GET", f"/api/games/{gid}", token=watch)[0] == 200
        assert client.req("GET", f"/api/games/{gid}", token=toks[1])[0] == 403  # freed before the restart
        assert client.req("POST", f"/api/rooms/{game['room']}/join", {"seat": 1, "name": "New Ben"})[0] == 200
        status, opened = client.req("POST", f"/api/games/{gid}/open", {}, client.admin)
        assert status == 201 and set(opened["seat_tokens"]) == {"0", "1"}
        assert client.req("GET", f"/api/games/{gid}", token=toks[0])[0] == 403
        assert client.req("GET", f"/api/games/{gid}", token=opened["seat_tokens"]["0"])[0] == 200
        assert client.req("POST", f"/api/games/{gid}/open", {}, client.admin)[0] == 409
    finally:
        server2.stop_games()
        server2.shutdown()
        server2.server_close()
        thread2.join(timeout=3)


# ------------------------------------------------------------------ over, odd

@pytest.mark.timeout(30)
def test_a_finished_game_opens_export_and_thoughts_but_report_stays_host_only(srv):
    client = Client(srv)
    seats = [{"kind": "person", "name": "Ann"}, {"kind": "bot", "name": "Ben", "bot": "greedy"}]
    game = make_game(client, seats, {"players": 2, "territories": 12, "regions": 3,
                                     "win_mode": "round_limit", "round_limit": 1, "final_plague_round": 0})
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    person = bots.BOTS["greedy"](seed=1)
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        rec = srv.find(gid)
        if rec.game.state.phase.value == "over":
            break
        if any(w["seat"] == 0 for w in rec.game.awaiting()):
            action, number = rec.runner.read(
                lambda g: (person.act(g, 0), len(views.own_events(g.events, 0))))
            client.req("POST", f"/api/games/{gid}/act", {"action": action, "number": number}, toks[0])
        else:
            time.sleep(0.01)
    assert srv.find(gid).game.state.phase.value == "over"
    _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
    assert client.req("GET", f"/api/games/{gid}/export", token=toks[0])[0] == 200
    assert client.req("GET", f"/api/games/{gid}/export", token=host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}/export", token=made["watch_token"])[0] == 403
    assert client.req("GET", f"/api/games/{gid}/export", token=client.admin)[0] == 200
    assert client.req("GET", f"/api/games/{gid}/report", token=host)[0] == 200
    assert client.req("GET", f"/api/games/{gid}/report", token=toks[0])[0] == 403
    assert client.req("GET", f"/api/games/{gid}/report", token=client.admin)[0] == 403
    assert client.req("GET", f"/api/games/{gid}/thoughts", token=made["watch_token"])[0] == 200
    status, body = client.req("GET", f"/api/games/{gid}/interviews", token=made["watch_token"])
    assert status == 200 and body["state"] == "done"


@pytest.mark.timeout(30)
def test_odd_inputs_get_clean_4xx_and_change_nothing(srv):
    client = Client(srv)
    game = make_game(client, PERSONS2)
    gid, host, toks = game["id"], game["host_token"], toks_of(game)
    before = len(srv.find(gid).game.events)
    shown = view(client, gid, toks[0])
    for bad in ({"action": {"type": "end_turn"}, "number": True},
                {"action": {"type": "end_turn"}, "number": 1.5},
                {"action": {"type": "end_turn"}, "number": "1"},
                {"action": {"type": "end_turn", "seat": 1}, "number": shown.get("number")},
                {"action": "end_turn", "number": shown.get("number")}):
        assert client.req("POST", f"/api/games/{gid}/act", bad, toks[0])[0] == 400, bad
    assert len(srv.find(gid).game.events) == before
    assert raw_get(srv, f"/api/games/{gid}/live?after=x", toks[0])[0] == 400
    assert raw_get(srv, f"/api/games/{gid}/live?after=-1", toks[0])[0] == 400
    assert client.req("POST", f"/api/games/{gid}/fork", {"event_no": -1}, host)[0] == 400
    assert client.req("POST", f"/api/games/{gid}/fork", {"event_no": True}, host)[0] == 400
    assert client.req("POST", "/api/import", raw=b"not json", token=client.admin)[0] == 400
    assert client.req("POST", "/api/import", raw=b"{}")[0] == 403
    assert client.req("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"}, "number": 0},
                      token=None)[0] == 403


@pytest.mark.timeout(30)
def test_speech_only_for_the_party_and_only_when_on(tmp_path):
    seen: list = []

    class FakeSpeech(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.append(json.loads(body))
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"RIFF")

        def log_message(self, *args):
            pass

    speech = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSpeech)
    threading.Thread(target=speech.serve_forever, daemon=True).start()
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        client = Client(server)
        url = f"http://127.0.0.1:{speech.server_address[1]}"
        assert client.req("POST", "/api/speech", {"url": url, "model": "m", "voices": ["v0", "v1", "v2"]},
                          client.admin)[0] == 200
        assert client.req("GET", "/api/speech", token=client.admin)[1]["has_key"] is False
        game = make_game(client, PERSONS3)
        gid, host, toks = game["id"], game["host_token"], toks_of(game)
        seat = drive_first_reinforce(client, gid, toks, server)
        other, third = (seat + 1) % 3, (seat + 2) % 3
        assert act(client, gid, toks, seat, {"type": "message", "to": other, "text": "SECRET-SPEECH-16A"})[0] == 200
        number = view(client, gid, toks[seat])["events"][-1]["no"]
        seen.clear()
        assert client.req("POST", f"/api/games/{gid}/speech", {"no": number}, toks[seat])[0] == 200
        assert seen and seen[-1]["input"] == "SECRET-SPEECH-16A"
        assert client.req("POST", f"/api/games/{gid}/speech", {"no": number}, toks[third])[0] == 404
        assert client.req("POST", f"/api/games/{gid}/speech", {"no": number}, host)[0] == 404
        _, made = client.req("POST", f"/api/games/{gid}/watch", {}, host)
        assert client.req("POST", f"/api/games/{gid}/speech", {"no": number}, made["watch_token"])[0] == 403
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        speech.shutdown()
