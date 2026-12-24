"""Mistakes found by the second reader of server.py, views.py and models.py; all are fixed, these tests keep it so."""

from __future__ import annotations

import http.client
import inspect
import json
import os
import socket
import threading
import time

import pytest
from hypothesis import given, settings as hsettings
from hypothesis import strategies as st

from pactbreaker import server as server_mod
from pactbreaker.model import GameState, Pact, Phase, Player, Region, RuleError, Settings, Territory, Turn, WorldMap
from pactbreaker.server import GameServer, Handler, main
from pactbreaker.store import SaveError, Store
from pactbreaker.views import events_for, facts, spectator, view

WORLD = WorldMap(
    name="test ring",
    territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
    regions=(Region(0, "north", 1), Region(1, "south", 1)),
    edges=((0, 1), (1, 2), (2, 3), (3, 0)),
)


class FakeDice:
    def fingerprint(self) -> str:
        return "f" * 64


class FakeGame:
    def __init__(self, state: GameState):
        self.state = state
        self.dice = FakeDice()
        self.events: list[dict] = []

    def attacks(self, seat: int) -> list[dict]:
        return []


def make_state(players: int = 3, **kw) -> GameState:
    owner = [0, 0, 1, 2][:players] + [None] * max(0, 4 - players)
    return GameState(
        settings=Settings(), world=WORLD,
        players=[Player(seat=i, name=f"P{i}") for i in range(players)],
        order=list(range(players)), owner=owner, armies=[3, 2, 4, 1],
        turn=Turn(seat=0, armies_due=5), phase=Phase.REINFORCE, **kw,
    )


def event(no: int, etype: str, data: dict, visible_to: list[int] | None = None) -> dict:
    return {"no": no, "round": 1, "turn_no": 0, "seat": 0, "type": etype, "visible_to": visible_to, "data": data}


def private_game() -> FakeGame:
    g = FakeGame(make_state(3))
    g.events.append(event(1, "message", {"id": 1, "from": 0, "to": 1, "text": "MKPRIV-wolf"}, [0, 1]))
    g.state.players[1].reserve = 777777
    return g


# ---------------------------------------------------------------- signatures

def test_views_signatures_match_contracts():
    assert list(inspect.signature(view).parameters) == ["game", "seat"]
    assert list(inspect.signature(facts).parameters) == ["game", "seat"]
    assert list(inspect.signature(spectator).parameters) == ["game"]
    assert list(inspect.signature(events_for).parameters) == ["events", "seat"]


def test_models_signatures_match_contracts():
    from pactbreaker.models import ModelBook

    assert list(inspect.signature(ModelBook.add).parameters) == [
        "self", "name", "url", "model", "key", "effort", "slots", "cloud"]
    assert list(inspect.signature(ModelBook.remove).parameters) == ["self", "model_id"]
    assert list(inspect.signature(ModelBook.list).parameters) == ["self"]
    # open()/test() have one extra optional parameter each (budget / progress).
    assert list(inspect.signature(ModelBook.open).parameters)[:3] == ["self", "model_id", "effort"]
    assert list(inspect.signature(ModelBook.test).parameters)[:2] == ["self", "model_id"]


def test_server_entry_signatures():
    assert list(inspect.signature(GameServer.__init__).parameters)[:3] == ["self", "addr", "data_dir"]
    assert list(inspect.signature(main).parameters) == ["argv"]


# ------------------------------------------------------- views: proven bugs

def test_view_rejects_bool_and_float_seats():
    g = private_game()
    for bad in (True, 1.0):
        with pytest.raises((RuleError, ValueError)):
            view(g, bad)  # type: ignore[arg-type]


def test_events_for_treats_bool_and_float_seats_as_outsiders():
    evs = [event(1, "roll", {}, None), event(2, "message", {"text": "MKPRIV-wolf"}, [0, 1])]
    for bad in (True, 1.0):
        assert [e["no"] for e in events_for(evs, bad)] == [1]  # type: ignore[arg-type]


def test_view_events_are_copies_not_live_history():
    g = private_game()
    shown = view(g, 0)
    shown["events"][0]["data"]["text"] = "HACKED"
    shown["events"][0]["visible_to"] = []
    assert g.events[0]["data"]["text"] == "MKPRIV-wolf"
    assert g.events[0]["visible_to"] == [0, 1]


# ------------------------------------------------------------- views: pins

def test_view_out_of_range_int_is_outsider():
    # The server's watching host uses len(players) as this sentinel; it must stay safe.
    g = private_game()
    v = view(g, 99)
    assert "MKPRIV-wolf" not in json.dumps(v)
    assert all("reserve" not in p for p in v["players"])


def test_facts_rejects_bool_float_and_out_of_range_seats():
    g = FakeGame(make_state(3))
    for bad in (-1, 99, True, 1.0, "1"):
        with pytest.raises((RuleError, ValueError)):
            facts(g, bad)  # type: ignore[arg-type]


@given(st.one_of(st.booleans(), st.text(max_size=5), st.floats(allow_nan=False, allow_infinity=False)))
@hsettings(max_examples=30, deadline=2000)
def test_facts_rejects_non_int_seats_property(bad):
    with pytest.raises((RuleError, ValueError)):
        facts(FakeGame(make_state(3)), bad)  # type: ignore[arg-type]


@given(st.lists(st.integers(0, 2), max_size=4))
@hsettings(max_examples=30, deadline=2000)
def test_events_for_only_shows_listed_seats(visible):
    evs = [event(1, "roll", {}, None), event(2, "message", {"text": "x"}, visible)]
    for seat in range(3):
        got = [e["no"] for e in events_for(evs, seat)]
        assert got == [1] + ([2] if seat in visible else [])


def test_secret_pact_still_hidden_from_outsider():
    g = FakeGame(make_state(3))
    g.state.pacts.append(Pact(id=0, a=0, b=1,
                              terms={"kind": "ceasefire", "rounds": 2, "secret": True, "marker": "MKSECRET"},
                              signed_round=1, last_round=3))
    assert "MKSECRET" not in json.dumps(view(g, 2))
    assert "MKSECRET" in json.dumps(spectator(g))


# ------------------------------------------------------ models: proven bug

def test_modelbook_save_failure_leaves_memory_matching_file(tmp_path, monkeypatch):
    from pactbreaker.models import ModelBook

    book = ModelBook(tmp_path / "models.json")
    first = book.add("A", "http://127.0.0.1:9/v1", "m1", key="SECRET-A")

    def boom(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        book.add("B", "http://127.0.0.1:9/v1", "m2", key="SECRET-B")
    assert [m["id"] for m in book.list()] == [first]  # no phantom add
    with pytest.raises(OSError):
        book.remove(first)
    assert [m["id"] for m in book.list()] == [first]  # no phantom remove
    monkeypatch.undo()
    assert [m["id"] for m in ModelBook(tmp_path / "models.json").list()] == [first]


# ------------------------------------------------------- models: pins

def test_modelbook_list_and_repr_never_show_keys(tmp_path):
    from pactbreaker.models import ModelBook

    book = ModelBook(tmp_path / "models.json")
    book.add("M", "http://127.0.0.1:9/v1", "m1", key="TOP-SECRET-KEY")
    assert book.list()[0]["has_key"] is True
    assert "TOP-SECRET-KEY" not in json.dumps(book.list())
    assert "TOP-SECRET-KEY" not in repr(book)


def test_modelbook_add_validates_and_open_unknown_raises(tmp_path):
    from pactbreaker.models import ModelBook

    book = ModelBook(tmp_path / "models.json")
    with pytest.raises(ValueError):
        book.add("M", "ftp://example.invalid", "m1")
    with pytest.raises(ValueError):
        book.add("M", "http://127.0.0.1:9/v1", "m1", effort="banana")
    with pytest.raises(RuleError):
        book.open("no-such-model")
    with pytest.raises(RuleError):
        book.remove("no-such-model")


# ------------------------------------------------------------- server rig

def _start(data_dir: str):
    httpd = GameServer(("127.0.0.1", 0), data_dir)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    admin = open(os.path.join(data_dir, "admin-token"), encoding="utf-8").read().strip()
    return httpd, thread, httpd.server_address[1], admin


def _stop(httpd, thread):
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=3)


class Client:
    def __init__(self, port: int):
        self.port = port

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
        hdrs = resp.getheaders()
        conn.close()
        try:
            return resp.status, json.loads(payload), hdrs
        except ValueError:
            return resp.status, payload, hdrs


@pytest.fixture()
def server(tmp_path):
    httpd, thread, port, admin = _start(str(tmp_path / "data"))
    try:
        yield Client(port), httpd, admin
    finally:
        _stop(httpd, thread)


def make_game(client: Client, admin: str, seats, settings=None):
    status, game, _ = client.req(
        "POST", "/api/games",
        {"settings": settings or {"players": len(seats), "territories": 12, "regions": 3}, "seats": seats},
        token=admin)
    assert status == 201, game
    return game


PERSON_BOT = [{"kind": "person", "name": "Ann"}, {"kind": "bot", "name": "Bob", "bot": "greedy"}]
BOT_BOT = [{"kind": "bot", "name": "Ann", "bot": "greedy"}, {"kind": "bot", "name": "Bob", "bot": "greedy"}]


# ----------------------------------------------------- server: proven bugs

def test_replace_revokes_old_person_token_view(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    seat_token = game["seat_tokens"]["0"]
    status, _, _ = client.req("POST", f"/api/games/{game['id']}/replace",
                              {"seat": 0, "spec": {"kind": "bot", "name": "AnnBot", "bot": "greedy"}},
                              token=game["host_token"])
    assert status == 200
    status, _body, _ = client.req("GET", f"/api/games/{game['id']}", token=seat_token)
    assert status == 403


def test_replace_revokes_old_person_token_live(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    seat_token = game["seat_tokens"]["0"]
    client.req("POST", f"/api/games/{game['id']}/replace",
               {"seat": 0, "spec": {"kind": "bot", "name": "AnnBot", "bot": "greedy"}},
               token=game["host_token"])
    conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=3)
    conn.request("GET", f"/api/games/{game['id']}/live",
                 headers={"Authorization": f"Bearer {seat_token}"})
    resp = conn.getresponse()
    try:
        assert resp.status == 403
    finally:
        conn.close()


def _read_first_stream_record(sock):
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        assert chunk, "stream closed before its first record"
        head += chunk
    _headers, rest = head.split(b"\r\n\r\n", 1)
    while b"\n\n" not in rest:
        chunk = sock.recv(4096)
        assert chunk, "stream closed before its first record"
        rest += chunk
    return json.loads(rest.split(b"\n\n", 1)[0][len(b"data: "):])


def test_status_message_is_fixed_for_seats_but_full_for_host(server):
    client, httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    record = httpd.find(game["id"])
    marker = "model offline: cannot reach http://192.0.2.42:9999/v1"
    record.runner.status = lambda: {"state": "offline", "seat": 0, "since": 123.0, "message": marker}
    status, body, _ = client.req("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])
    assert status == 200 and marker in body["status"]["message"]  # host may see it
    sock = socket.create_connection(("127.0.0.1", client.port), timeout=3)
    try:
        sock.sendall(
            f"GET /api/games/{game['id']}/live HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {game['seat_tokens']['0']}\r\nConnection: close\r\n\r\n".encode())
        first = _read_first_stream_record(sock)
        assert first["kind"] == "status"
        assert first["data"]["state"] == "offline"
        assert first["data"]["message"] == "model offline"
        assert marker not in json.dumps(first)
    finally:
        sock.close()


def test_replace_closes_an_already_open_stream(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    sock = socket.create_connection(("127.0.0.1", client.port), timeout=3)
    try:
        sock.sendall(
            f"GET /api/games/{game['id']}/live HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {game['seat_tokens']['0']}\r\nConnection: close\r\n\r\n".encode())
        assert _read_first_stream_record(sock)["kind"] == "status"
        status, _body, _ = client.req("POST", f"/api/games/{game['id']}/replace",
                                      {"seat": 0, "spec": {"kind": "bot", "name": "AnnBot", "bot": "greedy"}},
                                      token=game["host_token"])
        assert status == 200
        sock.settimeout(3)
        rest = b""  # history already on its way may still arrive, then the stream must end by itself
        while chunk := sock.recv(65536):
            rest += chunk
        shown = [json.loads(line[6:]) for line in rest.split(b"\n\n") if line.startswith(b"data: ")]
        assert all(rec["data"]["visible_to"] is None or 0 in rec["data"]["visible_to"]
                   for rec in shown if rec["kind"] == "event")
    finally:
        sock.close()


def test_fork_without_cloud_budget_stores_nothing(server):
    client, _httpd, admin = server
    _s, model, _ = client.req("POST", "/api/models",
                              {"name": "C", "url": "http://127.0.0.1:9/v1", "model": "c1", "cloud": True},
                              token=admin)
    seats = [{"kind": "llm", "name": "Ann", "model_id": model["id"]},
             {"kind": "bot", "name": "Bob", "bot": "greedy"}]
    status, game, _ = client.req(
        "POST", "/api/games",
        {"settings": {"players": 2, "territories": 12, "regions": 3}, "seats": seats,
         "cloud_requests": 5},
        token=admin)
    assert status == 201, game
    _s2, listing, _ = client.req("GET", "/api/games", token=admin)
    before = len(listing["games"])
    status, _body, _ = client.req("POST", f"/api/games/{game['id']}/fork", {"event_no": 2},
                                  token=game["host_token"])
    assert status == 400
    _s3, listing, _ = client.req("GET", "/api/games", token=admin)
    assert len(listing["games"]) == before


def test_refused_create_stores_nothing_when_resolve_fails(server, monkeypatch):
    client, httpd, admin = server
    _s, model, _ = client.req("POST", "/api/models",
                              {"name": "M", "url": "http://127.0.0.1:9/v1", "model": "m1"}, token=admin)
    def flaky(model_id, effort=None, budget=None):
        raise ValueError("model vanished before the create was stored")

    monkeypatch.setattr(httpd.book, "open", flaky)
    seats = [{"kind": "llm", "name": "Ann", "model_id": model["id"]},
             {"kind": "bot", "name": "Bob", "bot": "greedy"}]
    status, _body, _ = client.req(
        "POST", "/api/games", {"settings": {"players": 2, "territories": 12, "regions": 3}, "seats": seats},
        token=admin)
    assert status == 400
    _s2, listing, _ = client.req("GET", "/api/games", token=admin)
    assert listing["games"] == []


def test_replace_persists_before_mutating_or_rolls_back(server, monkeypatch):
    client, httpd, admin = server
    game = make_game(client, admin, BOT_BOT)

    def fail(_self, _gid, **_kw):
        raise SaveError("disk", "boom")

    monkeypatch.setattr(Store, "set_meta", fail)
    status, _body, _ = client.req("POST", f"/api/games/{game['id']}/replace",
                                  {"seat": 0, "spec": {"kind": "bot", "name": "A2", "bot": "pacifist"}},
                                  token=game["host_token"])
    assert status == 400
    record = httpd.find(game["id"])
    assert record.seats[0]["name"] == "Ann"  # in-memory state matches the stored meta
    assert record.counted is True


def test_open_restores_cheat_from_meta(tmp_path):
    data = str(tmp_path / "data")
    httpd, thread, port, admin = _start(data)
    try:
        client = Client(port)
        game = make_game(client, admin, PERSON_BOT)
        assert client.req("POST", f"/api/games/{game['id']}/cheat", token=game["host_token"])[0] == 200
        _s, view_body, _ = client.req("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
        assert view_body["seat"] is None  # spectator view while minds are open
    finally:
        _stop(httpd, thread)
    httpd, thread, port, _admin = _start(data)
    try:
        client = Client(port)
        status, opened, _ = client.req("POST", f"/api/games/{game['id']}/open", {}, token=admin)
        assert status == 201, opened
        _s, view_body, _ = client.req("GET", f"/api/games/{opened['id']}",
                                      token=opened["seat_tokens"]["0"])
        assert view_body["seat"] is None
        assert all(p["reserve"] is not None for p in view_body["players"])
    finally:
        _stop(httpd, thread)


def test_huge_body_gets_clean_413(server):
    client, _httpd, _admin = server
    status, body, _ = client.req("POST", "/api/settings/check", raw=b"x" * (5 * 1024 * 1024))
    assert status == 413
    assert body["error"]["code"] == "body_too_large"


def test_pause_with_body_does_not_bleed_into_next_request(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    sock = socket.create_connection(("127.0.0.1", client.port), timeout=3)
    try:
        body = b'{"ignored": true}'
        sock.sendall(
            f"POST /api/games/{game['id']}/pause HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"Authorization: Bearer {game['host_token']}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: keep-alive\r\n\r\n".encode() + body)
        first = b""
        while b"\r\n\r\n" not in first:
            first += sock.recv(4096)
        _head, rest = first.split(b"\r\n\r\n", 1)
        assert first.splitlines()[0].startswith(b"HTTP/1.1 200")
        length = int([ln for ln in _head.splitlines() if ln.lower().startswith(b"content-length")][0].split(b":")[1])
        while len(rest) < length:
            rest += sock.recv(4096)
        sock.sendall(b"GET /api/settings HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        second = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            second += chunk
        assert second.splitlines()[0].startswith(b"HTTP/1.1 200"), second[:200]
        assert json.loads(second.split(b"\r\n\r\n", 1)[1])["specs"]
    finally:
        sock.close()


def test_deeply_nested_json_is_a_clean_4xx(server):
    client, _httpd, _admin = server
    status, body, _ = client.req("POST", "/api/settings/check",
                                 raw=('{"a":' * 10000 + "1" + "}" * 10000).encode())
    assert status == 400
    assert body["error"]["code"] == "bad_json"


def test_settings_check_rejects_non_finite_seat_seconds(server):
    client, _httpd, _admin = server
    status, _body, _ = client.req("POST", "/api/settings/check",
                                  raw=b'{"seats": [{"name": "x", "seconds": 1e999}]}')
    assert status == 400


def test_host_call_with_extra_segment_is_not_found(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    status, _body, _ = client.req("POST", f"/api/games/{game['id']}/pause/extra",
                                  token=game["host_token"])
    assert status == 404


def test_unknown_method_is_clean_json_405(server):
    client, _httpd, _admin = server
    sock = socket.create_connection(("127.0.0.1", client.port), timeout=3)
    try:
        sock.sendall(b"FOO /api/games HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        raw = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw += chunk
        assert raw.splitlines()[0].startswith(b"HTTP/1.1 405"), raw[:200]
        assert json.loads(raw.split(b"\r\n\r\n", 1)[1])["error"]["code"] == "bad_method"
    finally:
        sock.close()


def test_responses_do_not_leak_python_version(server):
    client, _httpd, _admin = server
    _status, _body, hdrs = client.req("GET", "/api/settings")
    server_headers = [v for k, v in hdrs if k.lower() == "server"]
    assert server_headers and "Python" not in server_headers[0]


# -------------------------------------------------------- server: pins

def test_handler_int_helper_rejects_bool_float_and_text():
    assert Handler._int({"n": 3}, "n") == 3
    for bad in (True, 1.0, "3", None):
        with pytest.raises(Exception):
            Handler._int({"n": bad}, "n")


def test_view_with_wrong_token_is_403_and_host_gets_outsider_view(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    assert client.req("GET", f"/api/games/{game['id']}", token="0" * 64)[0] == 403
    status, body, _ = client.req("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200
    assert body["seat"] == 2  # len(players): the public outsider sentinel
    assert all("reserve" not in p for p in body["players"])


def test_act_with_host_token_is_403_and_stale_number_is_409(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    assert client.req("POST", f"/api/games/{game['id']}/act",
                      {"action": {"type": "end_turn"}, "number": 0}, token=game["host_token"])[0] == 403
    status, body, _ = client.req("POST", f"/api/games/{game['id']}/act",
                                 {"action": {"type": "end_turn"}, "number": 999},
                                 token=game["seat_tokens"]["0"])
    assert status == 409 and body["error"]["code"] == "stale"


def test_export_and_report_gating_while_minds_are_closed(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    assert client.req("GET", f"/api/games/{game['id']}/export", token=game["seat_tokens"]["0"])[0] == 403
    assert client.req("GET", f"/api/games/{game['id']}/export", token=game["host_token"])[0] == 403
    assert client.req("GET", f"/api/games/{game['id']}/export", token=admin)[0] == 200
    assert client.req("GET", f"/api/games/{game['id']}/report", token=game["host_token"])[0] == 403


def test_cheat_opens_spectator_view_for_people(server):
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    assert client.req("POST", f"/api/games/{game['id']}/cheat", token=game["host_token"])[0] == 200
    _s, body, _ = client.req("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    assert body["seat"] is None


def test_bad_host_unknown_path_and_no_cors(server):
    client, _httpd, _admin = server
    sock = socket.create_connection(("127.0.0.1", client.port), timeout=3)
    try:
        sock.sendall(b"GET /api/settings HTTP/1.1\r\nHost: evil.example\r\nConnection: close\r\n\r\n")
        assert sock.recv(4096).splitlines()[0].startswith(b"HTTP/1.1 403")
    finally:
        sock.close()
    status, body, hdrs = client.req("GET", "/no-such-call")
    assert status == 404 and body["error"]["code"] == "not_found"
    assert not any(k.lower() == "access-control-allow-origin" for k, _v in hdrs)


def test_body_just_over_limit_gets_413(server):
    client, _httpd, _admin = server
    status, body, _ = client.req("POST", "/api/settings/check", raw=b"x" * (1024 * 1024 + 10))
    assert status == 413 and body["error"]["code"] == "body_too_large"


def test_settings_check_valid_and_bad_json(server):
    client, _httpd, _admin = server
    status, body, _ = client.req("POST", "/api/settings/check", {"preset": "standard"})
    assert status == 200 and body["problems"] == []
    status, body, _ = client.req("POST", "/api/settings/check", raw=b"{not json")
    assert status == 400 and body["error"]["code"] == "bad_json"


def test_fork_with_a_forgotten_model_waits_for_another_player(server):
    client, _httpd, admin = server
    _s, model, _ = client.req("POST", "/api/models",
                              {"name": "M", "url": "http://127.0.0.1:9/v1", "model": "m1"}, token=admin)
    game = make_game(client, admin, [{"kind": "llm", "name": "Ann", "model_id": model["id"]},
                                     {"kind": "bot", "name": "Bob", "bot": "greedy"}])
    client.req("DELETE", f"/api/models/{model['id']}", token=admin)
    status, copy, _ = client.req("POST", f"/api/games/{game['id']}/fork", {"event_no": 2}, token=game["host_token"])
    assert status == 201, copy
    status, body, _ = client.req("POST", f"/api/games/{copy['id']}/resume", {}, token=copy["host_token"])
    assert status == 409 and body["error"]["code"] == "model_gone", body
    status, body, _ = client.req("POST", f"/api/games/{copy['id']}/replace",
                                 {"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Ann"}}, token=copy["host_token"])
    assert status == 200, body
    status, body, _ = client.req("POST", f"/api/games/{copy['id']}/resume", {}, token=copy["host_token"])
    assert status == 200, body


def test_a_slow_sender_is_cut_off_after_the_total_limit(server, monkeypatch):
    """One byte now and then kept the thread busy: every byte started the time limit again."""
    client, _httpd, _admin = server
    drain = server_mod.Handler._drain_declared
    monkeypatch.setattr(server_mod.Handler, "_drain_declared", lambda self, size: drain(self, size, seconds=0.6))
    with socket.create_connection(("127.0.0.1", client.port), timeout=3) as sock:
        sock.sendall(b"GET /nothing HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 1000\r\n\r\n")
        started = time.monotonic()
        sock.settimeout(0.1)
        answer = b""
        while not answer and time.monotonic() - started < 2.5:
            sock.sendall(b"x")
            try:
                answer = sock.recv(100)
            except TimeoutError:
                pass
        assert answer.startswith(b"HTTP/1.1 404")
        assert time.monotonic() - started < 2


def test_everybody_is_told_when_a_cheat_is_used():
    shown = server_mod.Handler._filter_status({"state": "running", "message": server_mod._CHEAT_NOTE}, False)
    assert shown["message"] == server_mod._CHEAT_NOTE
    hidden = server_mod.Handler._filter_status({"state": "error", "message": "http://10.0.0.1 broke"}, False)
    assert "10.0.0.1" not in hidden["message"]
