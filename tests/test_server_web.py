"""Tests for the web server part: the static files of web/, the room join, the extras in the
game view, thoughts, odds and the world preview. The server is real; the web/ folder is a tiny
stand-in made in a temporary place, exactly the files the front end contract lists."""

from __future__ import annotations

import http.client
import json
import os
import threading

import pytest

from pactbreaker import server as srv

SEATS4 = [{"kind": "person", "name": "Alpha"},
          {"kind": "person", "name": "Beta"},
          {"kind": "person", "name": "Gamma"},
          {"kind": "person", "name": "Delta"}]
ALPHABET = srv._ROOM_ALPHABET


def make_web(root) -> str:
    """A tiny web/ folder: the page, one css and one js file, as the front end contract lists."""
    web = os.path.join(str(root), "web")
    os.makedirs(os.path.join(web, "css"), exist_ok=True)
    os.makedirs(os.path.join(web, "js"), exist_ok=True)
    with open(os.path.join(web, "index.html"), "w", encoding="utf-8") as handle:
        handle.write("<!doctype html><title>Pactbreaker</title><div id=\"app\"></div>")
    with open(os.path.join(web, "css", "base.css"), "w", encoding="utf-8") as handle:
        handle.write("body { margin: 0 }")
    with open(os.path.join(web, "js", "main.js"), "w", encoding="utf-8") as handle:
        handle.write("console.log('hi')")
    return web


class Env:
    """One server on a free port, plus small request helpers."""

    def __init__(self, httpd, tmp_path, web_dir=None):
        self.httpd = httpd
        self.port = httpd.server_address[1]
        self.tmp_path = str(tmp_path)
        self.web_dir = web_dir

    @property
    def admin(self) -> str:
        with open(os.path.join(self.tmp_path, "data", "admin-token"), encoding="utf-8") as handle:
            return handle.read().strip()

    def request(self, method, path, body=None, token=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        try:
            payload = resp.read()
        except (ConnectionError, OSError):
            payload = b""
        status, resp_headers = resp.status, dict(resp.getheaders())
        conn.close()
        return status, resp_headers, payload

    def json(self, *args, **kw):
        status, headers, payload = self.request(*args, **kw)
        try:
            return status, headers, json.loads(payload)
        except ValueError:
            return status, headers, payload

    def create_game(self, seats=None, settings=None, **kw):
        body = {"settings": settings if settings is not None else {},
                "seats": seats if seats is not None else SEATS4, **kw}
        status, headers, obj = self.json("POST", "/api/games", body=body, token=self.admin)
        assert status == 201, (status, obj)
        return obj

    def record(self, game_id):
        return self.httpd.find(game_id)


def serve(httpd):
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def env(tmp_path):
    web = make_web(tmp_path)
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=web)
    thread = serve(httpd)
    try:
        yield Env(httpd, tmp_path, web_dir=web)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


# --- the static files of web/ -----------------------------------------------------------------

def test_static_page_and_assets(env):
    status, headers, payload = env.request("GET", "/")
    assert status == 200 and b'id="app"' in payload
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["Cache-Control"] == "no-cache"
    assert headers["Content-Security-Policy"] == "default-src 'self'"
    status, headers, payload = env.request("GET", "/index.html")
    assert status == 200 and b'id="app"' in payload
    status, headers, payload = env.request("GET", "/css/base.css")
    assert status == 200 and headers["Content-Type"] == "text/css; charset=utf-8"
    assert headers["Cache-Control"] == "no-cache"
    status, headers, payload = env.request("GET", "/js/main.js")
    assert status == 200 and headers["Content-Type"] == "text/javascript; charset=utf-8"


def test_static_never_leaves_the_folder(env, tmp_path):
    bad = ["/../server.py", "/css/../../server.py", "/%2e%2e/server.py", "/%2e%2e%2fserver.py",
           "/css/%2e%2e/server.py", "//etc/passwd", "/C:/Windows/win.ini", "/css/./base.css",
           "/notes.txt", "/css", "/css/", "/index.html/x"]
    for path in bad:
        status, headers, payload = env.request("GET", path)
        assert 400 <= status < 500, (path, status)
        assert b"server.py" not in payload and b"margin" not in payload  # no file content leaks
    # a backslash and a NUL are refused before anything else
    for path in ["/css\\..\\server.py", "/css/%00.css"]:
        status, _, payload = env.request("GET", path)
        assert 400 <= status < 500


def test_static_refuses_links_out(env, tmp_path):
    web = env.web_dir
    link = os.path.join(web, "escape")
    try:
        os.symlink(str(tmp_path), link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow symlinks")
    try:
        status, _, payload = env.request("GET", "/escape/data/admin-token")
        assert status == 404  # a link out of web/ is refused, its target never shown
        # a link that stays inside web/ is a file of web/ and works
        os.symlink("index.html", os.path.join(web, "link.html"), target_is_directory=False)
        status, _, payload = env.request("GET", "/link.html")
        assert status == 200 and b'id="app"' in payload
    finally:
        for name in ("escape", "link.html"):
            path = os.path.join(web, name)
            if os.path.islink(path):
                os.remove(path)


def test_no_static_without_web_dir(tmp_path):
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))  # no web_dir: nothing changes
    thread = serve(httpd)
    env = Env(httpd, tmp_path)
    try:
        assert env.request("GET", "/")[0] == 404
        assert env.request("GET", "/css/base.css")[0] == 404
        assert env.request("HEAD", "/")[0] == 405
        assert env.request("POST", "/css/base.css")[0] == 404
        assert env.json("GET", "/api/settings")[0] == 200  # the api is untouched
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


# --- create: the room code -------------------------------------------------------------------

def test_create_returns_room_and_tokens(env):
    game = env.create_game()
    assert len(game["host_token"]) == 64 and set(game["seat_tokens"]) == {"0", "1", "2", "3"}
    room = game["room"]
    assert isinstance(room, str) and len(room) == 8
    assert all(c in ALPHABET for c in room)  # 8 letters without look-alikes: no I, L or O
    assert not set(room) & set("ILO")
    game2 = env.create_game()
    assert game2["room"] != room  # every game gets its own code


# --- the game view extras --------------------------------------------------------------------

def test_view_extras_for_seat_and_host(env):
    game = env.create_game()
    gid, host = game["id"], game["host_token"]
    seat_token = game["seat_tokens"]["1"]
    status, _, view = env.json("GET", f"/api/games/{gid}", token=seat_token)
    assert status == 200
    you = view["you"]
    assert you["seat"] == 1 and you["role"] == "seat"
    assert isinstance(you["allowed"], list) and all(isinstance(a, str) for a in you["allowed"])
    assert isinstance(you["waiting"], list)
    assert all(isinstance(e, dict) and "seat" in e and "kind" in e for e in you["waiting"])
    assert you["minds_open"] is False  # people play, minds closed
    assert isinstance(you["facts"], dict) and you["facts"]["seat"] == 1
    assert len(view["seats"]) == 4
    first = view["seats"][0]
    assert first == {"seat": 0, "name": "Alpha", "kind": "person", "model": None,
                     "personality": None, "effort": None}
    assert "room" not in view  # the seat never sees the room code
    assert isinstance(view["status"], dict) and "state" in view["status"]
    assert "events" in view and "number" in view  # the old view is still there
    status, _, host_view = env.json("GET", f"/api/games/{gid}", token=host)
    assert status == 200
    assert host_view["you"]["role"] == "host" and host_view["you"]["seat"] is None
    assert host_view["you"]["facts"] is None and host_view["you"]["allowed"] == []
    assert host_view["room"] == game["room"]  # the host is told the code
    status, _, _ = env.json("GET", f"/api/games/{gid}")
    assert status == 403  # without a token: as before


def test_model_names_only_with_open_minds(env):
    status, _, obj = env.json("POST", "/api/models", token=env.admin, body={
        "name": "Bookmodel", "url": "http://127.0.0.1:9/v1", "model": "m-1", "effort": "low"})
    assert status == 201
    model_id = obj["id"]
    seats = [{"kind": "person", "name": "Alpha"}, {"kind": "llm", "name": "L1", "model_id": model_id},
             {"kind": "person", "name": "Gamma"}, {"kind": "person", "name": "Delta"}]
    closed = env.create_game(seats=seats)
    status, _, view = env.json("GET", f"/api/games/{closed['id']}", token=closed["host_token"])
    assert status == 200
    assert view["seats"][1]["model"] is None  # a person plays, minds closed: no model name
    open_game = env.create_game(seats=seats, open_minds=True)
    status, _, view = env.json("GET", f"/api/games/{open_game['id']}", token=open_game["host_token"])
    assert status == 200
    assert view["seats"][1]["model"] == "Bookmodel"  # minds open: the name shows
    assert view["you"]["minds_open"] is True
    alone = env.create_game(seats=[{"kind": "llm", "name": f"L{i}", "model_id": model_id} for i in range(4)])
    status, _, view = env.json("GET", f"/api/games/{alone['id']}", token=alone["host_token"])
    assert status == 200
    assert all(s["model"] == "Bookmodel" for s in view["seats"])  # no person plays: minds are open


# --- thoughts --------------------------------------------------------------------------------

def test_thoughts_need_open_minds(env):
    game = env.create_game()
    gid, host = game["id"], game["host_token"]
    status, _, obj = env.json("GET", f"/api/games/{gid}/thoughts", token=host)
    assert status == 403  # minds closed
    assert env.json("GET", f"/api/games/{gid}/thoughts")[0] == 403  # no token
    open_game = env.create_game(open_minds=True)
    record = env.record(open_game["id"])
    record.runner.thoughts.extend([
        {"no": 1, "seat": 0, "turn_no": 0, "kind": "thinking", "text": "one"},
        {"no": 2, "seat": 1, "turn_no": 1, "kind": "diary", "text": "two"},
    ])
    status, _, obj = env.json("GET", f"/api/games/{open_game['id']}/thoughts", token=open_game["host_token"])
    assert status == 200 and [t["text"] for t in obj["thoughts"]] == ["one", "two"]
    status, _, obj = env.json("GET", f"/api/games/{open_game['id']}/thoughts?after=1",
                              token=open_game["host_token"])
    assert status == 200 and [t["text"] for t in obj["thoughts"]] == ["two"]
    status, _, obj = env.json("GET", f"/api/games/{open_game['id']}/thoughts?after=5",
                              token=open_game["host_token"])
    assert status == 200 and obj["thoughts"] == []
    assert env.json("GET", f"/api/games/{open_game['id']}/thoughts?after=x",
                    token=open_game["host_token"])[0] == 400
    seat_token = open_game["seat_tokens"]["0"]
    assert env.json("GET", f"/api/games/{open_game['id']}/thoughts", token=seat_token)[0] == 200


# --- odds ------------------------------------------------------------------------------------

def test_odds(env):
    from pactbreaker.odds import capture_chance, expected_losses

    status, _, obj = env.json("POST", "/api/odds", body={"attackers": 10, "defenders": 5})
    assert status == 200  # no token: pure mathematics
    assert obj["chance"] == pytest.approx(capture_chance(10, 5))
    assert 0.0 <= obj["chance"] <= 1.0
    e_att, e_def = expected_losses(10, 5)
    assert obj["lose_attackers"] == pytest.approx(e_att) and obj["lose_defenders"] == pytest.approx(e_def)
    assert obj["lose_attackers"] >= 0 and obj["lose_defenders"] >= 0
    status, _, obj = env.json("POST", "/api/odds", body={"attackers": 5, "defenders": 0})
    assert status == 200 and obj["chance"] == 1.0  # empty land: taken without dice
    status, _, obj = env.json("POST", "/api/odds", body={"attackers": 0, "defenders": 3})
    assert status == 200 and obj["chance"] == 0.0
    status, _, obj = env.json("POST", "/api/odds", body={"attackers": 5, "defenders": 3, "max_loss": 0})
    assert status == 200 and obj["chance"] == 0.0
    status, _, obj = env.json("POST", "/api/odds", body={"attackers": 20, "defenders": 1, "max_loss": 2})
    assert status == 200 and 0.0 <= obj["chance"] <= 1.0


def test_odds_bad_input(env):
    for body in [{"defenders": 3}, {"attackers": -1, "defenders": 3}, {"attackers": 1.5, "defenders": 3},
                 {"attackers": True, "defenders": 3}, {"attackers": 5, "defenders": 3, "max_loss": "2"},
                 {"attackers": 5, "defenders": 3, "max_loss": -1}, {"attackers": "5", "defenders": 3}]:
        assert env.json("POST", "/api/odds", body=body)[0] == 400, body
    assert env.json("POST", "/api/odds", raw=b"[1,2]")[0] == 400
    assert env.json("POST", "/api/odds", raw=b"")[0] == 400
    assert env.json("POST", "/api/odds")[0] == 400  # no body at all: a clean 4xx


# --- the world preview ----------------------------------------------------------------------

def test_world_preview(env):
    assert env.json("POST", "/api/world", body={"settings": {}})[0] == 403  # admin only
    status, _, obj = env.json("POST", "/api/world", token=env.admin, body={"settings": {}})
    assert status == 200
    assert isinstance(obj["world"], dict) and obj["world"]["territories"]
    assert isinstance(obj["code"], str) and obj["code"]
    status, _, again = env.json("POST", "/api/world", token=env.admin, body={"settings": {}})
    assert status == 200 and isinstance(again["code"], str) and again["code"]  # a new code: a new map
    fixed = env.json("POST", "/api/world", token=env.admin,
                     body={"settings": {}, "world_code": obj["code"]})[2]
    assert fixed["code"] == obj["code"] and fixed["world"] == obj["world"]  # the same code: the same map
    assert env.json("POST", "/api/world", token=env.admin, body={"settings": {"players": 1}})[0] == 400
    assert env.json("POST", "/api/world", token=env.admin, body={"settings": {"nonsense": 3}})[0] == 400
    assert env.json("POST", "/api/world", token=env.admin, body={})[0] == 400


# --- rooms ----------------------------------------------------------------------------------

def test_room_list_and_join(env):
    game = env.create_game()
    gid, host, room = game["id"], game["host_token"], game["room"]
    status, _, obj = env.json("GET", f"/api/rooms/{room}", )
    assert status == 200 and obj["game"] == gid and isinstance(obj["title"], str)
    assert obj["free"] == []  # every person seat has its token
    status, _, obj = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 4, "name": "Guest"})
    assert status == 400  # no seat 4
    status, _, obj = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 0})
    assert status == 400  # no name
    status, _, obj = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "Guest"})
    assert status == 409 and obj["error"]["code"] == "seat_taken"  # seat 1 holds its token
    status, _, obj = env.json("GET", f"/api/rooms/{room[0:4]}XXXX")
    assert status == 404  # a wrong code
    # the host frees a seat, then somebody joins it
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 1})[0] == 200
    status, _, obj = env.json("GET", f"/api/rooms/{room}")
    assert status == 200 and obj["free"] == [{"seat": 1, "name": "Beta"}]
    status, _, obj = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "Guest"})
    assert status == 200 and obj["game"] == gid and obj["seat"] == 1
    token = obj["token"]
    assert len(token) == 64
    status, _, view = env.json("GET", f"/api/games/{gid}", token=token)
    assert status == 200 and view["you"]["seat"] == 1  # the new token works at once
    status, _, obj = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "Other"})
    assert status == 409  # given away once
    status, _, _ = env.json("GET", f"/api/games/{gid}", token=game["seat_tokens"]["1"])
    assert status == 403  # the old token of the freed seat stopped working


def test_join_gives_the_seat_to_one_person(env):
    game = env.create_game()
    host, room, gid = game["host_token"], game["room"], game["id"]
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 2})[0] == 200
    barrier = threading.Barrier(2)
    results = []

    def join():
        barrier.wait()
        conn = http.client.HTTPConnection("127.0.0.1", env.port, timeout=5)
        conn.request("POST", f"/api/rooms/{room}/join",
                     body=json.dumps({"seat": 2, "name": "Guest"}).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        results.append((resp.status, json.loads(resp.read())))
        conn.close()

    threads = [threading.Thread(target=join) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(results) == 2
    assert sorted(status for status, _ in results) == [200, 409]  # one person only


def test_room_wrong_code_limit(env):
    game = env.create_game()
    room = game["room"]
    wrong = [c * 8 for c in ALPHABET[:srv._ROOM_FAILS]]  # right shape, wrong code
    assert room not in wrong
    for code in wrong:
        assert env.json("GET", f"/api/rooms/{code}")[0] == 404, code
    extra = ALPHABET[srv._ROOM_FAILS % len(ALPHABET)] * 8
    assert env.json("GET", f"/api/rooms/{extra}")[0] == 429  # the next wrong code: wait a minute
    assert env.json("GET", f"/api/rooms/{room}")[0] == 200  # the right code is never locked out
    assert env.json("POST", f"/api/rooms/{extra}/join", body={"seat": 0, "name": "G"})[0] == 429
    assert env.json("POST", f"/api/rooms/{room}/join", body={"seat": 0, "name": "G"})[0] == 409  # seat taken, not limited


def test_free_only_for_the_host(env):
    game = env.create_game()
    gid, host, room = game["id"], game["host_token"], game["room"]
    seat_token = game["seat_tokens"]["0"]
    assert env.json("POST", f"/api/games/{gid}/free", token=seat_token, body={"seat": 1})[0] == 403
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 9})[0] == 400
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={})[0] == 400
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 1})[0] == 200
    assert env.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 1})[0] == 409  # already free
    assert env.json("GET", f"/api/rooms/{room}")[2]["free"] == [{"seat": 1, "name": "Beta"}]
    # a seat token cannot free its own seat either, and a bot seat is no person seat
    game2 = env.create_game(seats=SEATS4[:3] + [{"kind": "bot", "name": "Bot1", "bot": "greedy"}])
    assert env.json("POST", f"/api/games/{game2['id']}/free", token=game2["host_token"],
                    body={"seat": 3})[0] == 400


# --- a freed seat survives a restart ---------------------------------------------------------

def test_freed_seat_survives_restart(tmp_path):
    data = str(tmp_path / "data")
    httpd1 = srv.GameServer(("127.0.0.1", 0), data)
    thread1 = serve(httpd1)
    env1 = Env(httpd1, tmp_path)
    try:
        game = env1.create_game()
        gid, host, room = game["id"], game["host_token"], game["room"]
        assert env1.json("POST", f"/api/games/{gid}/free", token=host, body={"seat": 1})[0] == 200
    finally:
        httpd1.shutdown()
        httpd1.server_close()
        thread1.join(timeout=5)
    # the server starts again on the same data: the room is rebuilt from the save
    httpd2 = srv.GameServer(("127.0.0.1", 0), data)
    thread2 = serve(httpd2)
    env2 = Env(httpd2, tmp_path)
    try:
        admin = env2.admin
        status, _, obj = env2.json("GET", f"/api/rooms/{room}")
        assert status == 200 and obj["game"] == gid  # the room survived
        assert sorted(s["seat"] for s in obj["free"]) == [0, 1, 2, 3]  # closed: every person seat free
        assert env2.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "G"})[0] == 409
        # reopening the saved game: the freed seat gets no token, the others do
        status, _, reopened = env2.json("POST", f"/api/games/{gid}/open", token=admin)
        assert status == 201
        assert set(reopened["seat_tokens"]) == {"0", "2", "3"} and reopened["room"] == room
        assert env2.json("GET", f"/api/rooms/{room}")[2]["free"] == [{"seat": 1, "name": "Beta"}]
        status, _, joined = env2.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "G"})
        assert status == 200 and joined["seat"] == 1  # the freed seat is usable again
        assert env2.json("GET", f"/api/games/{gid}", token=joined["token"])[0] == 200
    finally:
        httpd2.shutdown()
        httpd2.server_close()
        thread2.join(timeout=5)


# --- main() prints one address to click ------------------------------------------------------

def test_main_prints_one_address(tmp_path, capsys, monkeypatch):
    captured = {}

    def fake_serve(self):
        captured["token"] = self.admin_token
        captured["port"] = self.server_address[1]
        raise KeyboardInterrupt

    monkeypatch.setattr(srv.GameServer, "serve_forever", fake_serve)
    assert srv.main(["--port", "0", "--data", str(tmp_path / "d")]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1  # one address to click, nothing else
    assert lines[0] == f"admin token: http://127.0.0.1:{captured['port']}/#admin={captured['token']}"
    assert f"#admin={captured['token']}" in lines[0]  # the token rides in the fragment


def test_odd_inputs_to_the_new_calls(env):
    # unknown subpaths of the new calls stay 404, wrong shapes stay 4xx
    assert env.json("GET", "/api/rooms/ABCD1234/extra")[0] == 404
    assert env.json("POST", "/api/rooms/ABCD1234/join/extra", body={})[0] == 404
    assert env.json("GET", "/api/rooms/")[0] == 404  # an empty segment
    assert env.json("POST", "/api/odds", body={"attackers": 1, "defenders": 1, "extra": 2})[0] == 200
    assert env.json("GET", "/api/games/abcd1234/thoughts/extra")[0] == 404
    game = env.create_game()
    host = game["host_token"]
    assert env.json("POST", f"/api/games/{game['id']}/free", token=host, body={"seat": True})[0] == 400
    assert env.json("POST", f"/api/games/{game['id']}/free", token=host,
                    body={"seat": 1, "extra": "x"})[0] == 200  # extra keys are ignored, as everywhere
    assert env.json("POST", f"/api/rooms/{game['room']}/join", token=host,
                    body={"seat": 1, "name": "G", "extra": 1})[0] == 200


def test_seats_for_friends_are_open_from_the_start_and_carry_their_name(env):
    game = env.create_game(open_seats=[1, 3])
    assert sorted(game["seat_tokens"]) == ["0", "2"]
    room = game["room"]
    assert [f["seat"] for f in env.json("GET", f"/api/rooms/{room}")[2]["free"]] == [1, 3]
    assert env.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "   "})[0] == 400
    status, _, joined = env.json("POST", f"/api/rooms/{room}/join", body={"seat": 1, "name": "  Guest   One "})
    assert status == 200
    view = env.json("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[2]
    assert view["seats"][1]["name"] == "Guest One"
    assert env.json("GET", f"/api/games/{game['id']}", token=joined["token"])[2]["you"]["seat"] == 1
    for bad in ([4], [-1], [True], ["1"], 1, None):
        assert env.json("POST", "/api/games", body={"settings": {}, "seats": SEATS4, "open_seats": bad}, token=env.admin)[0] == 400


def test_a_personality_stays_secret_and_a_copy_gets_its_own_code(env):
    seats = SEATS4[:3] + [{"kind": "bot", "name": "Bot", "bot": "traitor", "personality": "schemer"}]
    game = env.create_game(seats=seats)
    view = env.json("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[2]
    assert "schemer" not in json.dumps(view) and "traitor" not in json.dumps(view)
    status, _, copy = env.json("POST", f"/api/games/{game['id']}/fork", body={"event_no": len(view["events"])}, token=game["host_token"])
    assert status == 201, copy
    assert copy["room"] and copy["room"] != game["room"]
    assert env.json("GET", f"/api/rooms/{copy['room']}")[2]["game"] == copy["id"]
    assert env.json("GET", f"/api/rooms/{game['room']}")[2]["game"] == game["id"]


def test_no_seat_is_named_after_its_model_or_bot(env):
    """The players must not learn from a name which model or bot they face."""
    status, _, model = env.json("POST", "/api/models", token=env.admin, body={
        "name": "Bigbrain", "url": "http://127.0.0.1:9", "model": "bigbrain-70b", "cloud": False})
    assert status == 201, model
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "llm", "name": "bigbrain (local)", "model_id": model["id"]},
             {"kind": "bot", "bot": "traitor", "name": "Traitor 2"}, {"kind": "bot", "bot": "greedy", "name": "Otto"}]
    status, _, game = env.json("POST", "/api/games", token=env.admin, body={"settings": {}, "seats": seats})
    assert status == 201, game
    status, _, view = env.json("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    assert [p["name"] for p in view["players"]] == ["Ada", "Ben", "Cleo", "Otto"]
    assert "bigbrain" not in json.dumps(view).lower() and "traitor" not in json.dumps(view).lower()
    status, _, listed = env.json("GET", "/api/games", token=env.admin)
    assert status == 200
