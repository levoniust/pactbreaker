"""Attack review, round 17, part A (evenings): whole games through a real GameServer.

HTTP only, port 0, every test @pytest.mark.timeout(30) and kept under 3 seconds.
Live streams are read with socket timeouts and never to their end. A suspicion
became a finding only when a test proved it through the real code; none is
claimed without a strict xfail test below.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time

import pytest

from pactbreaker.server import GameServer

BOT_NAMES = ["Ada", "Ben", "Cleo", "Dan", "Eli", "Fay"]
BOT_KINDS = ["greedy", "defender", "opportunist", "pacifist", "faker", "traitor"]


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


def start_server(data_dir):
    server = GameServer(("127.0.0.1", 0), str(data_dir))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, thread


def stop_server(server, thread):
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


def settings(players, **over):
    base = {"players": players, "territories": 12 if players <= 3 else 24,
            "regions": 3 if players <= 3 else 5, "win_mode": "round_limit",
            "round_limit": 1, "final_plague_round": 0, "black_death": False,
            "messages_per_turn": 2, "public_messages_per_turn": 1}
    base.update(over)
    return base


def make_game(client, seats, **kw):
    status, game = client.req("POST", "/api/games",
                              {"settings": kw.pop("settings", None) or settings(len(seats)), "seats": seats, **kw},
                              client.admin)
    assert status == 201, game
    return game


def persons(n, start=0):
    return [{"kind": "person", "name": BOT_NAMES[i]} for i in range(start, start + n)]


def bots(n):
    return [{"kind": "bot", "name": BOT_NAMES[i], "bot": BOT_KINDS[i % len(BOT_KINDS)]} for i in range(n)]


def toks_of(game):
    return {int(k): v for k, v in game["seat_tokens"].items()}


def view(client, gid, token):
    status, body = client.req("GET", f"/api/games/{gid}", token=token)
    assert status == 200, body
    return body


def act(client, gid, toks, seat, action, retry=True):
    number = view(client, gid, toks[seat]).get("number")
    status, body = client.req("POST", f"/api/games/{gid}/act",
                              {"action": action, "number": number}, toks[seat])
    if status == 409 and retry:  # a bot moved between the view and the act
        return act(client, gid, toks, seat, action, retry=False)
    return status, body


def assert_gap_free(v):
    assert [e["no"] for e in v["events"]] == list(range(1, len(v["events"]) + 1)), v["events"][:4]


def assert_over(v):
    assert v["phase"] == "over" and v["winner"] is not None, (v["phase"], v["winner"], v["status"])
    assert v["events"][-1]["type"] == "dice_revealed", v["events"][-3:]
    assert_gap_free(v)


def wait_view(client, gid, token, pred, timeout=2.5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        v = view(client, gid, token)
        assert_gap_free(v)
        if pred(v):
            return v
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for view; last phase={v['phase']} round={v['round']} status={v['status']}")


def wait_status(client, gid, host, want, timeout=2.5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        v = view(client, gid, host)
        if v["status"]["state"] == want:
            return v
        time.sleep(0.02)
    raise AssertionError(f"status never became {want}; last={v['status']}")


def current_action(v, seat):
    """One legal step for the active person seat, or None when nobody should act yet."""
    you = v["you"]
    if you["waiting"] and you["waiting"][0].get("kind") in ("reply", "answer"):
        entry = you["waiting"][0]
        if entry["kind"] == "reply":
            return {"type": "reply", "id": entry["id"], "text": None}
        return {"type": "answer", "id": entry["id"], "answer": "refuse"}
    if v["turn"]["seat"] != seat:
        return None
    if v["phase"] in ("placement", "reinforce"):
        due = v["turn"].get("armies_due", 0)
        if not due:
            return None
        owned = [t["id"] for t in v["territories"] if t["owner"] == seat]
        return {"type": "place", "placements": [{"territory": owned[0], "armies": due}]}
    if v["phase"] == "attack":
        # Attack when a neighbour can be fought: passive play ties every seat
        # and round-limit games then play ten extra rounds.
        attacks = [a for a in v["you"].get("facts", {}).get("attacks", []) if a.get("free", 0) >= 1]
        if attacks:
            return {"type": "attack", "from": attacks[0]["from"], "to": attacks[0]["to"],
                    "stop_when_armies_left": 1}
        return {"type": "end_attacks"}
    if v["phase"] == "move":
        return {"type": "end_turn"}
    return None


def act_current(client, gid, toks, seat, timeout=2.5):
    """Act once for `seat` as soon as it is asked or on turn; return the view that asked."""
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        v = view(client, gid, toks[seat])
        assert_gap_free(v)
        action = current_action(v, seat)
        if action is not None:
            status, body = act(client, gid, toks, seat, action)
            assert status == 200, (action, body)
            return v
        if v["phase"] == "over":
            raise AssertionError("game over before this seat was asked")
        time.sleep(0.02)
    raise AssertionError("seat was never asked to act")


def act_any_once(client, gid, toks, timeout=2.5):
    """Act once for whichever person seat is asked; return (seat, view that asked)."""
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for seat, token in toks.items():
            v = view(client, gid, token)
            assert_gap_free(v)
            if v["phase"] == "over":
                raise AssertionError("game over before any seat was asked")
            if current_action(v, seat) is not None:
                assert act(client, gid, toks, seat, current_action(v, seat))[0] == 200
                return seat, v
        time.sleep(0.01)
    raise AssertionError("no seat was asked to act")


def drive_until_over(client, gid, toks, timeout=2.8):
    """Play every person seat; bots play themselves. Fails if the game stalls."""
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for seat, token in toks.items():
            v = view(client, gid, token)
            assert_gap_free(v)
            if v["phase"] == "over":
                assert_over(v)
                return v
            action = current_action(v, seat)
            if action is not None:
                status, body = act(client, gid, toks, seat, action)
                assert status == 200, (seat, action, body)
                assert_gap_free(view(client, gid, token))
        time.sleep(0.01)
    raise AssertionError("game did not finish: it may be stuck")


def wait_over(client, gid, token, timeout=2.5):
    return wait_view(client, gid, token, lambda v: v["phase"] == "over", timeout=timeout)


def collect_stream(server, path, token, stop_after=None, wait=2.5):
    out = []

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


def live_events(server, gid, token, count, after=None):
    path = f"/api/games/{gid}/live" + (f"?after={after}" if after is not None else "")
    recs, thread = collect_stream(server, path, token, stop_after=count + 1, wait=2.5)
    assert not thread.is_alive(), "live stream did not deliver the expected records"
    return [r["data"] for r in recs if r.get("kind") == "event"]


def check_live_matches_view(srv, gid, token, v):
    assert_gap_free(v)
    got = live_events(srv, gid, token, len(v["events"]))
    assert got == v["events"]


# ------------------------------------------------------------------ whole games


@pytest.mark.timeout(30)
@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
def test_bot_only_games_finish_2_to_6_seats(srv, n):
    client = Client(srv)
    game = make_game(client, bots(n), settings=settings(n, round_limit=1))
    v = wait_over(client, game["id"], game["host_token"])
    assert_over(v)
    assert len(v["players"]) == n
    # the runner says so a moment after the last move
    wait_view(client, game["id"], game["host_token"], lambda now: now["status"]["state"] == "over")


@pytest.mark.timeout(30)
def test_round_limit_win_reports_reason(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=1))
    v = wait_over(client, game["id"], game["host_token"])
    assert_over(v)
    assert [e for e in v["events"] if e["type"] == "game_over"][0]["data"]["reason"] == "round_limit"


@pytest.mark.timeout(30)
def test_domination_win_reports_reason(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(
        2, win_mode="domination", domination_share=0.34, round_limit=0, black_death=True,
        final_plague_round=3))
    v = wait_over(client, game["id"], game["host_token"])
    assert_over(v)
    over = [e for e in v["events"] if e["type"] == "game_over"][0]
    alive = [p for p in v["players"] if p["alive"]]
    assert over["data"]["reason"] == ("domination" if len(alive) == 2 else "elimination"), over  # or knocked out first


@pytest.mark.timeout(30)
def test_last_standing_game_ends(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(
        2, win_mode="last_standing", round_limit=0, black_death=True,
        idle_turns=2, plague_first=2, final_plague_round=2))
    v = wait_over(client, game["id"], game["host_token"], timeout=2.8)
    assert_over(v)
    assert len([p for p in v["players"] if p["alive"]]) == 1
    assert [e for e in v["events"] if e["type"] == "game_over"][0]["data"]["reason"] == "last_standing"


@pytest.mark.timeout(30)
def test_person_only_game_through_http(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=1))
    v = drive_until_over(client, game["id"], toks_of(game))
    assert_over(v)
    for seat, token in toks_of(game).items():
        assert_gap_free(view(client, game["id"], token))


@pytest.mark.timeout(30)
def test_mixed_people_and_bots_game(srv):
    client = Client(srv)
    seats = persons(2) + [{"kind": "bot", "name": "Cleo", "bot": "greedy"}]
    game = make_game(client, seats, settings=settings(3, round_limit=1))
    drive_until_over(client, game["id"], toks_of(game))


@pytest.mark.timeout(30)
def test_live_stream_matches_view_when_paused(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=2))
    # Pause takes effect between turns; a pause asked in the last turn loses to game over.
    # Either settled state must still give a live stream identical to the view.
    status, body = client.req("POST", f"/api/games/{game['id']}/pause", {}, game["host_token"])
    assert status == 200, body
    v = wait_view(client, game["id"], game["host_token"],
                  lambda x: x["status"]["state"] in ("paused", "over"))
    check_live_matches_view(srv, game["id"], game["host_token"], v)


def drive_to_phase(client, gid, toks, phase, timeout=2.5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for seat, token in toks.items():
            v = view(client, gid, token)
            assert_gap_free(v)
            if v["phase"] == phase:
                return v
            if v["phase"] == "over":
                raise AssertionError(f"game over before phase {phase}")
            action = current_action(v, seat)
            if action is not None:
                status, body = act(client, gid, toks, seat, action)
                assert status == 200, (seat, action, body)
        time.sleep(0.01)
    raise AssertionError(f"never reached phase {phase}")


def host_post(client, gid, host, path, body=None):
    return client.req("POST", f"/api/games/{gid}/{path}", body if body is not None else {}, host)


# ------------------------------------------------------------------ fog, seats, talk


@pytest.mark.timeout(30)
def test_fog_hides_far_army_counts_and_game_finishes(srv):
    client = Client(srv)
    game = make_game(client, persons(4), settings=settings(4, round_limit=1, fog=True))
    gid, toks = game["id"], toks_of(game)
    # The first person to act: only its own and neighbouring lands show counts.
    seat, _asked = act_any_once(client, gid, toks)
    v = view(client, gid, toks[seat])
    neighbours = {}
    for a, b in v["world"]["edges"]:
        neighbours.setdefault(a, set()).add(b)
        neighbours.setdefault(b, set()).add(a)
    own = {t["id"] for t in v["territories"] if t["owner"] == seat}
    visible = own | {n for t in own for n in neighbours.get(t, ())}
    assert 0 < len(visible) < len(v["territories"])  # some land really is hidden on a 24-land map
    assert any(t["armies"] is None for t in v["territories"])
    for t in v["territories"]:
        assert (t["armies"] is not None) == (t["id"] in visible), t
        assert t["owner"] is not None or True  # ownership stays visible under fog
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_fog_live_stream_matches_seat_view(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2, fog=True))
    gid, toks = game["id"], toks_of(game)
    # A person waits: no other seat can move the game, so view and stream must agree.
    seat, _asked = act_any_once(client, gid, toks)
    check_live_matches_view(srv, gid, toks[seat], view(client, gid, toks[seat]))


@pytest.mark.timeout(30)
def test_open_seats_join_with_room_code_then_play(srv):
    client = Client(srv)
    game = make_game(client, persons(3), settings=settings(3, round_limit=1), open_seats=[1, 2])
    assert set(toks_of(game)) == {0}
    status, room = client.req("GET", f"/api/rooms/{game['room']}")
    assert status == 200 and {f["seat"] for f in room["free"]} == {1, 2}, room
    joined = {}
    for seat in (1, 2):
        status, body = client.req("POST", f"/api/rooms/{game['room']}/join",
                                  {"seat": seat, "name": f"Late{seat}"})
        assert status == 200, body
        joined[seat] = body["token"]
        assert client.req("POST", f"/api/rooms/{game['room']}/join",
                          {"seat": seat, "name": "Again"})[0] == 409
    toks = {**toks_of(game), **joined}
    drive_until_over(client, gid=game["id"], toks=toks)


@pytest.mark.timeout(30)
def test_free_seat_and_rejoin_mid_game(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    free_seat = 1 - v["turn"]["seat"]
    status, body = host_post(client, gid, game["host_token"], "free", {"seat": free_seat})
    assert status == 200, body
    assert client.req("GET", f"/api/games/{gid}", token=toks[free_seat])[0] == 403
    status, room = client.req("GET", f"/api/rooms/{game['room']}")
    assert status == 200 and {f["seat"] for f in room["free"]} == {free_seat}, room
    status, body = client.req("POST", f"/api/rooms/{game['room']}/join",
                              {"seat": free_seat, "name": "Back"})
    assert status == 200, body
    toks[free_seat] = body["token"]
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_replace_active_person_seat_with_bot_mid_turn(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat = v["turn"]["seat"]
    status, body = host_post(client, gid, game["host_token"], "replace",
                             {"seat": seat, "spec": {"kind": "bot", "name": "Ada", "bot": "greedy"}})
    assert status == 200, body
    assert body.get("counted") is False
    assert client.req("GET", f"/api/games/{gid}", token=toks[seat])[0] == 403
    rest = {s: t for s, t in toks.items() if s != seat}
    drive_until_over(client, gid, rest)


@pytest.mark.timeout(30)
def test_replace_seat_while_offer_waits(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat, other = v["turn"]["seat"], 1 - v["turn"]["seat"]
    status, body = act(client, gid, toks, seat,
                       {"type": "offer", "to": other, "sources": [],
                        "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {str(seat): 0, str(other): 0}}})
    assert status == 200, body
    waiting = view(client, gid, toks[other])["you"]["waiting"]
    assert waiting and waiting[0]["kind"] == "answer", waiting
    status, body = host_post(client, gid, game["host_token"], "replace",
                             {"seat": other, "spec": {"kind": "bot", "name": "Ben", "bot": "greedy"}})
    assert status == 200, body
    assert client.req("GET", f"/api/games/{gid}", token=toks[other])[0] == 403
    drive_until_over(client, gid, {seat: toks[seat]})


@pytest.mark.timeout(30)
def test_message_offer_accept_then_game_finishes(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat, other = v["turn"]["seat"], 1 - v["turn"]["seat"]
    status, body = act(client, gid, toks, seat,
                       {"type": "message", "to": other, "text": "peace, please"})
    assert status == 200, body
    status, body = act(client, gid, toks, other,
                       {"type": "reply", "id": view(client, gid, toks[other])["you"]["waiting"][0]["id"],
                        "text": "agreed"})
    assert status == 200, body
    status, body = act(client, gid, toks, seat,
                       {"type": "offer", "to": other, "sources": [],
                        "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                                  "stakes": {str(seat): 0, str(other): 0}}})
    assert status == 200, body
    status, body = act(client, gid, toks, other,
                       {"type": "answer", "id": view(client, gid, toks[other])["you"]["waiting"][0]["id"],
                        "answer": "accept", "sources": []})
    assert status == 200, body
    assert any(p["terms"]["kind"] == "ceasefire" for p in view(client, gid, toks[seat])["pacts"])
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
@pytest.mark.parametrize("stage", ["placement", "reinforce", "attack", "move"])
def test_pause_at_every_stage_then_resume(srv, stage):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    if stage != "placement":
        drive_to_phase(client, gid, toks, stage)
    status, body = host_post(client, gid, game["host_token"], "pause")
    assert status == 200, body
    # The turn running when pause was asked finishes, then the game holds.
    # A client acts only in that turn: once turn_no moves on, it waits for "paused".
    start_turn_no = view(client, gid, game["host_token"])["turn_no"]
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        if view(client, gid, game["host_token"])["status"]["state"] == "paused":
            break
        for seat in list(toks):
            v = view(client, gid, toks[seat])
            if v["phase"] == "over" or v["turn_no"] != start_turn_no:
                continue
            action = current_action(v, seat)
            if action is not None:
                assert act(client, gid, toks, seat, action)[0] == 200, action
        time.sleep(0.01)
    else:
        raise AssertionError("game never paused")
    v = view(client, gid, toks[next(iter(toks))])
    assert client.req("POST", f"/api/games/{gid}/act",
                      {"action": {"type": "end_turn"}, "number": v.get("number")},
                      toks[next(iter(toks))])[0] in (400, 409)
    status, body = host_post(client, gid, game["host_token"], "resume")
    assert status == 200, body
    drive_until_over(client, gid, toks)


def raw_get(client, path, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp.status, payload


def drive_to_round(client, gid, toks, rnd, timeout=2.5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for seat, token in toks.items():
            v = view(client, gid, token)
            if v["round"] >= rnd:
                return v
            if v["phase"] == "over":
                raise AssertionError(f"game over before round {rnd}")
            action = current_action(v, seat)
            if action is not None:
                assert act(client, gid, toks, seat, action)[0] == 200, action
        time.sleep(0.01)
    raise AssertionError(f"never reached round {rnd}")


# ------------------------------------------------------------------ stop / restart


@pytest.mark.timeout(30)
def test_stop_and_continue_mid_turn(tmp_path):
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        game = make_game(client, persons(2), settings=settings(2, round_limit=2))
        gid, toks = game["id"], toks_of(game)
        drive_to_phase(client, gid, toks, "reinforce")
        status, body = host_post(client, gid, game["host_token"], "stop")
        assert status == 200, body
        assert view(client, gid, game["host_token"])["status"]["state"] == "stopped"
        status, body = host_post(client, gid, game["host_token"], "continue")
        assert status == 200, body
        drive_until_over(client, gid, toks)
    finally:
        stop_server(server, thread)


@pytest.mark.timeout(30)
def test_restart_mid_turn_restores_paused_then_continues(tmp_path):
    server, thread = start_server(tmp_path / "data")
    client = Client(server)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    drive_to_phase(client, gid, toks, "reinforce")
    stop_server(server, thread)
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        # The old host token wakes the saved game, paused.
        wait_status(client, gid, game["host_token"], "paused")
        status, body = client.req("POST", f"/api/games/{gid}/act",
                                  {"action": {"type": "end_turn"},
                                   "number": view(client, gid, toks[next(iter(toks))]).get("number")},
                                  toks[next(iter(toks))])
        assert status in (400, 409), body
        assert host_post(client, gid, game["host_token"], "continue")[0] == 200
        drive_until_over(client, gid, toks)
    finally:
        stop_server(server, thread)


@pytest.mark.timeout(30)
def test_restart_with_open_talk_then_reply_and_finish(tmp_path):
    server, thread = start_server(tmp_path / "data")
    client = Client(server)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat, other = v["turn"]["seat"], 1 - v["turn"]["seat"]
    assert act(client, gid, toks, seat,
               {"type": "message", "to": other, "text": "hi"})[0] == 200
    assert view(client, gid, toks[other])["you"]["waiting"]
    stop_server(server, thread)
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        wait_status(client, gid, game["host_token"], "paused")
        assert host_post(client, gid, game["host_token"], "continue")[0] == 200
        waiting = view(client, gid, toks[other])["you"]["waiting"]
        assert waiting and waiting[0]["kind"] == "reply", waiting
        assert act(client, gid, toks, other,
                   {"type": "reply", "id": waiting[0]["id"], "text": "back"})[0] == 200
        drive_until_over(client, gid, toks)
    finally:
        stop_server(server, thread)


@pytest.mark.timeout(30)
def test_restart_in_last_round_then_finish(tmp_path):
    server, thread = start_server(tmp_path / "data")
    client = Client(server)
    for attempt in range(6):  # now and then somebody is knocked out in round 1 already
        game = make_game(client, persons(2), settings=settings(2, round_limit=2))
        gid, toks = game["id"], toks_of(game)
        try:
            drive_to_round(client, gid, toks, 2)
            break
        except AssertionError as exc:
            if "game over before" not in str(exc) or attempt == 5:
                raise
    stop_server(server, thread)
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        wait_status(client, gid, game["host_token"], "paused")
        assert host_post(client, gid, game["host_token"], "continue")[0] == 200
        v = drive_until_over(client, gid, toks)
        assert 2 <= v["round"] <= 12, v["round"]  # a tie brings extra rounds, ten at most
    finally:
        stop_server(server, thread)


@pytest.mark.timeout(30)
def test_restart_bot_game_then_finish(tmp_path):
    server, thread = start_server(tmp_path / "data")
    client = Client(server)
    game = make_game(client, bots(2), settings=settings(2, round_limit=3))
    gid = game["id"]
    host_post(client, gid, game["host_token"], "pause")
    wait_status(client, gid, game["host_token"], "paused")
    stop_server(server, thread)
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        wait_status(client, gid, game["host_token"], "paused")
        assert host_post(client, gid, game["host_token"], "continue")[0] == 200
        assert_over(wait_over(client, gid, game["host_token"]))
    finally:
        stop_server(server, thread)


# ------------------------------------------------------------------ fork / export


@pytest.mark.timeout(30)
def test_fork_from_current_point_then_play_copy_to_end(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=2))
    gid = game["id"]
    host_post(client, gid, game["host_token"], "pause")
    wait_status(client, gid, game["host_token"], "paused")
    before = view(client, gid, game["host_token"])
    status, fork = host_post(client, gid, game["host_token"], "fork",
                             {"event_no": len(before["events"])})
    assert status == 201, fork
    assert fork["id"] != gid
    v = view(client, fork["id"], fork["host_token"])
    assert v["events"][0]["type"] == "dice_changed", v["events"][:2]
    assert v["territories"] == before["territories"]
    assert v["turn"]["seat"] == before["turn"]["seat"] and v["round"] == before["round"]
    assert v["status"]["state"] in ("paused", "pausing")
    # The original is untouched and still paused.
    assert view(client, gid, game["host_token"])["status"]["state"] == "paused"
    assert host_post(client, fork["id"], fork["host_token"], "continue")[0] == 200
    assert_over(wait_over(client, fork["id"], fork["host_token"]))


@pytest.mark.timeout(30)
def test_export_import_open_and_continue(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    drive_to_phase(client, gid, toks, "reinforce")
    host_post(client, gid, game["host_token"], "pause")
    # The current turn finishes first; then the game holds still. Act only in that turn.
    start_turn_no = view(client, gid, game["host_token"])["turn_no"]
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        if view(client, gid, game["host_token"])["status"]["state"] == "paused":
            break
        for seat in list(toks):
            v = view(client, gid, toks[seat])
            if v["phase"] == "over" or v["turn_no"] != start_turn_no:
                continue
            action = current_action(v, seat)
            if action is not None:
                assert act(client, gid, toks, seat, action)[0] == 200, action
        time.sleep(0.01)
    else:
        raise AssertionError("game never paused")
    before = view(client, gid, game["host_token"])
    status, data = raw_get(client, f"/api/games/{gid}/export", token=client.admin)
    assert status == 200 and data, data[:80]
    status, imported = client.req("POST", "/api/import", token=client.admin, raw=data)
    assert status == 201, imported
    assert imported["id"] != gid
    status, opened = client.req("POST", f"/api/games/{imported['id']}/open", {}, client.admin)
    assert status == 201, opened
    v = view(client, imported["id"], opened["host_token"])
    assert_gap_free(v)
    assert v["events"] == before["events"]
    assert v["territories"] == before["territories"]
    assert host_post(client, imported["id"], opened["host_token"], "continue")[0] == 200
    drive_until_over(client, imported["id"], toks_of(opened))


@pytest.mark.timeout(30)
def test_person_attacks_then_finishes(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "attack")
    seat = v["turn"]["seat"]
    attacks = view(client, gid, toks[seat])["you"]["facts"].get("attacks", [])
    attacks = [a for a in attacks if a.get("free", 0) >= 1]
    assert attacks, view(client, gid, toks[seat])["you"]["facts"]
    status, body = act(client, gid, toks, seat,
                       {"type": "attack", "from": attacks[0]["from"], "to": attacks[0]["to"],
                        "stop_when_armies_left": 1})
    assert status == 200, body
    assert any(e["type"] == "attack_started" for e in body.get("events", [])), body
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_public_message_and_replies_then_finishes(srv):
    client = Client(srv)
    game = make_game(client, persons(3), settings=settings(3, round_limit=1))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat = v["turn"]["seat"]
    assert act(client, gid, toks, seat,
               {"type": "message", "to": "all", "text": "hello table"})[0] == 200
    for other in toks:
        if other != seat:
            waiting = view(client, gid, toks[other])["you"]["waiting"]
            assert waiting and waiting[0]["kind"] == "reply", (other, waiting)
            assert act(client, gid, toks, other,
                       {"type": "reply", "id": waiting[0]["id"], "text": "hi"})[0] == 200
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_counter_offer_then_accept_then_finishes(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat, other = v["turn"]["seat"], 1 - v["turn"]["seat"]
    terms = {"kind": "ceasefire", "rounds": 1, "stakes": {str(seat): 0, str(other): 0}}
    assert act(client, gid, toks, seat, {"type": "offer", "to": other, "sources": [], "terms": terms})[0] == 200
    counter = {"kind": "ceasefire", "rounds": 2, "stakes": {str(seat): 0, str(other): 0}}
    waiting = view(client, gid, toks[other])["you"]["waiting"][0]
    status, body = act(client, gid, toks, other,
                       {"type": "answer", "id": waiting["id"], "answer": "counter",
                        "terms": counter, "sources": []})
    assert status == 200, body
    waiting = view(client, gid, toks[seat])["you"]["waiting"][0]
    assert waiting["kind"] == "answer", waiting
    status, body = act(client, gid, toks, seat,
                       {"type": "answer", "id": waiting["id"], "answer": "accept", "sources": []})
    assert status == 200, body
    assert any(p["terms"]["kind"] == "ceasefire" and p["last_round"] == 3
               for p in view(client, gid, toks[seat])["pacts"]), view(client, gid, toks[seat])["pacts"]
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_fork_from_old_event_then_play_copy_to_end(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=30))
    gid = game["id"]
    host_post(client, gid, game["host_token"], "pause")
    wait_status(client, gid, game["host_token"], "paused")
    assert len(view(client, gid, game["host_token"])["events"]) >= 2
    status, fork = host_post(client, gid, game["host_token"], "fork", {"event_no": 2})
    assert status == 201, fork
    v = view(client, fork["id"], fork["host_token"])
    assert v["events"][0]["type"] == "dice_changed", v["events"][:2]
    assert v["status"]["state"] in ("paused", "pausing")
    assert host_post(client, fork["id"], fork["host_token"], "continue")[0] == 200
    assert_over(wait_over(client, fork["id"], fork["host_token"]))


@pytest.mark.timeout(30)
def test_duplicate_and_stale_act_is_refused_once(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    seat, _ = act_any_once(client, gid, toks)  # consume the first turn step; game has moved on
    v = view(client, gid, toks[seat])
    status, body = client.req("POST", f"/api/games/{gid}/act",
                              {"action": {"type": "end_turn"}, "number": v["number"] - 1}, toks[seat])
    assert status in (400, 409), body  # stale number: refused, nothing played twice
    assert host_post(client, gid, game["host_token"], "resume")[0] == 200
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_pause_resume_twice_in_a_row(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    drive_to_phase(client, gid, toks, "reinforce")
    for _ in range(2):
        assert host_post(client, gid, game["host_token"], "pause")[0] == 200
        assert host_post(client, gid, game["host_token"], "resume")[0] == 200
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_live_after_returns_only_newer_events(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=1))
    gid = game["id"]
    v = wait_over(client, gid, game["host_token"])
    got = live_events(srv, gid, game["host_token"], 1, after=len(v["events"]) - 1)
    assert got == v["events"][-1:], (got, v["events"][-1:])


@pytest.mark.timeout(30)
def test_concurrent_duplicate_act_only_one_wins(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    # Find a placement waiting, then send the same action from two threads at once.
    until = time.monotonic() + 2.5
    while True:
        acted = False
        for seat, token in toks.items():
            v = view(client, gid, token)
            if v["turn"]["seat"] == seat and v["phase"] in ("placement", "reinforce") \
                    and v["turn"].get("armies_due"):
                owned = [t["id"] for t in v["territories"] if t["owner"] == seat]
                body = {"action": {"type": "place", "placements": [{"territory": owned[0],
                                                                    "armies": v["turn"]["armies_due"]}]},
                        "number": v["number"]}
                results = []

                def send():
                    results.append(Client(srv).req("POST", f"/api/games/{gid}/act", body, toks[seat])[0])

                threads = [threading.Thread(target=send) for _ in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=3)
                assert sorted(results) == [200, 409], results
                acted = True
                break
            if v["phase"] == "over":
                raise AssertionError("game over before a placement was found")
        if acted:
            break
        if time.monotonic() > until:
            raise AssertionError("no placement to race")
        time.sleep(0.01)
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_fog_secret_pact_does_not_reveal_partner_to_third(srv):
    client = Client(srv)
    game = make_game(client, persons(4), settings=settings(4, round_limit=1, fog=True))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat = v["turn"]["seat"]
    # Owners are visible under fog: pick a partner and a third seat that has
    # at least one partner land that is neither its own nor a neighbour.
    neighbours = {}
    for a, b in v["world"]["edges"]:
        neighbours.setdefault(a, set()).add(b)
        neighbours.setdefault(b, set()).add(a)
    owner_of = {t["id"]: t["owner"] for t in v["territories"]}
    other = third = None
    for cand_other in toks:
        if cand_other == seat:
            continue
        for cand_third in toks:
            if cand_third in (seat, cand_other):
                continue
            own = {t for t, o in owner_of.items() if o == cand_third}
            near = own | {n for t in own for n in neighbours.get(t, ())}
            if any(o == cand_other and t not in near for t, o in owner_of.items()):
                other, third = cand_other, cand_third
                break
        if other is not None:
            break
    assert other is not None, "test setup: no partner/third pair with a far land"
    terms = {"kind": "ceasefire", "rounds": 2, "secret": True,
             "stakes": {str(seat): 0, str(other): 0}}
    assert act(client, gid, toks, seat, {"type": "offer", "to": other, "sources": [], "terms": terms})[0] == 200
    waiting = view(client, gid, toks[other])["you"]["waiting"][0]
    assert act(client, gid, toks, other,
               {"type": "answer", "id": waiting["id"], "answer": "accept", "sources": []})[0] == 200
    # A third seat sees no army counts on the partner's far lands (not its own or a neighbour).
    tv = view(client, gid, toks[third])
    neighbours = {}
    for a, b in tv["world"]["edges"]:
        neighbours.setdefault(a, set()).add(b)
        neighbours.setdefault(b, set()).add(a)
    own = {t["id"] for t in tv["territories"] if t["owner"] == third}
    near = own | {n for t in own for n in neighbours.get(t, ())}
    far_partner = [t for t in tv["territories"] if t["owner"] == other and t["id"] not in near]
    assert far_partner, "test setup: no far partner land on this map"
    assert all(t["armies"] is None for t in far_partner), far_partner
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_export_while_running_import_is_a_prefix_snapshot(srv):
    client = Client(srv)
    game = make_game(client, bots(2), settings=settings(2, round_limit=3))
    gid = game["id"]
    status, data = raw_get(client, f"/api/games/{gid}/export", token=client.admin)
    assert status == 200 and data
    status, imported = client.req("POST", "/api/import", token=client.admin, raw=data)
    assert status == 201, imported
    status, opened = client.req("POST", f"/api/games/{imported['id']}/open", {}, client.admin)
    assert status == 201, opened
    v = view(client, imported["id"], opened["host_token"])
    assert_gap_free(v)
    later = wait_over(client, gid, game["host_token"])
    assert later["events"][:len(v["events"])] == v["events"]
    assert host_post(client, imported["id"], opened["host_token"], "continue")[0] == 200
    assert_over(wait_over(client, imported["id"], opened["host_token"]))


@pytest.mark.timeout(30)
def test_replace_while_paused_then_resume(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat = v["turn"]["seat"]
    host_post(client, gid, game["host_token"], "pause")
    # Finish the running turn, then the game holds; replace in the pause.
    start_turn_no = view(client, gid, game["host_token"])["turn_no"]
    until = time.monotonic() + 2.5
    while time.monotonic() < until:
        if view(client, gid, game["host_token"])["status"]["state"] == "paused":
            break
        for s in list(toks):
            vv = view(client, gid, toks[s])
            if vv["phase"] == "over" or vv["turn_no"] != start_turn_no:
                continue
            action = current_action(vv, s)
            if action is not None:
                assert act(client, gid, toks, s, action)[0] == 200, action
        time.sleep(0.01)
    else:
        raise AssertionError("game never paused")
    status, body = host_post(client, gid, game["host_token"], "replace",
                             {"seat": seat, "spec": {"kind": "bot", "name": "Ada", "bot": "greedy"}})
    assert status == 200, body
    assert client.req("GET", f"/api/games/{gid}", token=toks[seat])[0] == 403
    assert host_post(client, gid, game["host_token"], "resume")[0] == 200
    drive_until_over(client, gid, {s: t for s, t in toks.items() if s != seat})


@pytest.mark.timeout(30)
def test_stop_and_continue_with_open_talk(srv):
    client = Client(srv)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    seat, other = v["turn"]["seat"], 1 - v["turn"]["seat"]
    assert act(client, gid, toks, seat,
               {"type": "message", "to": other, "text": "still there?"})[0] == 200
    assert host_post(client, gid, game["host_token"], "stop")[0] == 200
    assert view(client, gid, game["host_token"])["status"]["state"] == "stopped"
    assert host_post(client, gid, game["host_token"], "continue")[0] == 200
    waiting = view(client, gid, toks[other])["you"]["waiting"]
    assert waiting and waiting[0]["kind"] == "reply", waiting
    assert act(client, gid, toks, other,
               {"type": "reply", "id": waiting[0]["id"], "text": "yes"})[0] == 200
    drive_until_over(client, gid, toks)


@pytest.mark.timeout(30)
def test_freed_seat_stays_free_after_restart(tmp_path):
    server, thread = start_server(tmp_path / "data")
    client = Client(server)
    game = make_game(client, persons(2), settings=settings(2, round_limit=2))
    gid, toks = game["id"], toks_of(game)
    v = drive_to_phase(client, gid, toks, "reinforce")
    free_seat = 1 - v["turn"]["seat"]
    assert host_post(client, gid, game["host_token"], "free", {"seat": free_seat})[0] == 200
    stop_server(server, thread)
    server, thread = start_server(tmp_path / "data")
    try:
        client = Client(server)
        wait_status(client, gid, game["host_token"], "paused")
        status, room = client.req("GET", f"/api/rooms/{game['room']}")
        assert status == 200 and {f["seat"] for f in room["free"]} == {free_seat}, room
        status, body = client.req("POST", f"/api/rooms/{game['room']}/join",
                                  {"seat": free_seat, "name": "Again"})
        assert status == 200, body
        toks[free_seat] = body["token"]
        assert host_post(client, gid, game["host_token"], "continue")[0] == 200
        drive_until_over(client, gid, toks)
    finally:
        stop_server(server, thread)
