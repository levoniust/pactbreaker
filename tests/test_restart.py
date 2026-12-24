"""Restart survival: games come back paused with the old tokens, hashes only on disk.

Every test uses a real second GameServer on the same data folder (shut the first
down first, so the saves and the token file are on disk). Each test fails before
the restart work: the old tokens answer 404 after a restart.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import sqlite3
import threading
import time

import pytest

from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game, Phase
from pactbreaker.server import GameServer
from pactbreaker.settings import make as make_settings
from pactbreaker.store import Store
from pactbreaker.worldgen import encode as encode_world, generate as generate_world

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover - tests run from the repo root
    from tests.pretend_llm import PretendLLM  # type: ignore


def quick(players, round_limit=12):
    settings = make_settings("quick").to_dict()
    settings["players"] = players
    settings["round_limit"] = round_limit
    return settings


def _wrong(token):
    return token[:-1] + ("1" if token[-1] != "1" else "0")


def wait_for(check, timeout=6.0, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception:
            pass
        time.sleep(step)
    raise AssertionError("timed out waiting for condition")


class Running:
    """One server process object on a data folder, with small request helpers."""

    def __init__(self, data_dir, port=0):
        self.httpd = GameServer(("127.0.0.1", port), str(data_dir))
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    @property
    def data_dir(self):
        return os.fspath(self.httpd.data_dir)

    @property
    def admin(self):
        with open(os.path.join(self.data_dir, "admin-token"), encoding="utf-8") as handle:
            return handle.read().strip()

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
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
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

    def create(self, seats, settings=None, **kw):
        status, obj = self.request("POST", "/api/games",
                                   {"settings": settings or quick(len(seats)), "seats": seats, **kw},
                                   token=self.admin)
        assert status == 201, (status, obj)
        return obj

    def view(self, game_id, token):
        return self.request("GET", f"/api/games/{game_id}", token=token)

    def act(self, game_id, token, action):
        status, view = self.view(game_id, token)
        assert status == 200, view
        status, obj = self.request("POST", f"/api/games/{game_id}/act",
                                   {"action": action, "number": view["number"]}, token=token)
        assert status == 200, (status, obj)
        return obj

    def pause(self, game_id, host):
        status, obj = self.request("POST", f"/api/games/{game_id}/pause", token=host)
        assert status == 200, (status, obj)
        return obj

    def status_is(self, game_id, token, wanted):
        status, view = self.view(game_id, token)
        assert status == 200, view
        return view["status"]["state"] in wanted

    def wait_status(self, game_id, token, wanted, timeout=6.0):
        wait_for(lambda: self.status_is(game_id, token, wanted), timeout=timeout)


def restart(server):
    server.stop()
    return Running(server.data_dir)


def assert_no_plain_tokens(data_dir, tokens):
    for root, _dirs, files in os.walk(data_dir):
        for name in files:
            path = os.path.join(root, name)
            try:
                with open(path, "rb") as handle:
                    blob = handle.read()
            except OSError:
                continue
            for token in tokens:
                if token:
                    assert token.encode("utf-8") not in blob, f"plain token found in {name}"


def vault_entry(data_dir, game_id):
    with open(os.path.join(data_dir, "game-tokens.json"), encoding="utf-8") as handle:
        return json.load(handle)["games"][game_id]


def test_people_and_bots_restart_paused_with_old_tokens(tmp_path):
    server = Running(tmp_path / "data")
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Robot"},
             {"kind": "person", "name": "Cleo"}]
    game = server.create(seats)
    server.pause(game["id"], game["host_token"])
    server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
    server.stop()

    vault = os.path.join(tmp_path, "data", "game-tokens.json")
    assert os.stat(vault).st_mode & 0o777 == 0o600
    entry = vault_entry(tmp_path / "data", game["id"])
    assert entry["host"] == hashlib.sha256(game["host_token"].encode()).hexdigest()
    assert entry["seats"]["0"] == hashlib.sha256(game["seat_tokens"]["0"].encode()).hexdigest()
    assert entry["seats"]["2"] == hashlib.sha256(game["seat_tokens"]["2"].encode()).hexdigest()
    assert_no_plain_tokens(tmp_path / "data", [game["host_token"], *game["seat_tokens"].values()])

    server2 = Running(tmp_path / "data")
    try:
        # a wrong token first: exactly the 404 of a game that is not open yet
        status, obj = server2.view(game["id"], _wrong(game["host_token"]))
        assert status == 404 and obj["error"]["code"] == "no_game"
        status, obj = server2.view(game["id"], None)
        assert status == 404
        for token in (game["seat_tokens"]["0"], game["seat_tokens"]["2"], game["host_token"]):
            status, view = server2.view(game["id"], token)
            assert status == 200, view
            assert view["status"]["state"] in ("paused", "pausing")
            assert [s["kind"] for s in view["seats"]] == ["person", "bot", "person"]
            assert [s["name"] for s in view["seats"]] == ["Ada", "Robot", "Cleo"]
        status, view = server2.view(game["id"], game["host_token"])
        assert view.get("room") == game["room"]
        assert server2.httpd.find(game["id"]).budget is None
    finally:
        server2.stop()


def test_pretend_model_restart_during_answer_asks_nothing_until_go_on(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.4) as pretend:
        server = Running(tmp_path / "data")
        status, added = server.request("POST", "/api/models", token=server.admin, body={
            "name": "pretend", "url": pretend.url, "model": "pretend-good"})
        assert status == 201, added
        game = server.create([
            {"kind": "llm", "name": "Model", "model_id": added["id"]},
            {"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}],
            # no talking: else the model may wait for a reply that nobody writes here
            {**quick(3), "messages_per_turn": 0, "public_messages_per_turn": 0, "pacts": False, "talk_question": False})
        # restart while a model answer is in flight
        def play_the_person() -> bool:  # who starts is drawn: the person may be before the model
            status, view = server.view(game["id"], game["seat_tokens"]["1"])
            if status == 200 and view["turn"]["seat"] == 1 and not pretend.requests:
                action = BOTS["greedy"]().act(server.httpd.find(game["id"]).game, 1)
                if action:
                    server.act(game["id"], game["seat_tokens"]["1"], action)
            return bool(pretend.requests)
        wait_for(play_the_person, timeout=12.0)
        server.stop()
        server2 = Running(tmp_path / "data")
        try:
            status, view = server2.view(game["id"], game["host_token"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing")
            seen = len(pretend.requests)
            time.sleep(0.6)
            assert len(pretend.requests) == seen, "a model was asked after the restart, before go on"
            # go on: the game works again and the model is asked again (driving a
            # waiting person turn if one blocks the order first)
            status, obj = server2.request("POST", f"/api/games/{game['id']}/resume", token=game["host_token"])
            assert status == 200, obj
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and len(pretend.requests) <= seen:
                record = server2.httpd.find(game["id"])
                status, view = server2.view(game["id"], game["seat_tokens"]["1"])
                if status == 200 and view["turn"]["seat"] == 1 and view["you"].get("allowed"):
                    action = BOTS["greedy"]().act(record.game, 1)
                    if action:
                        server2.act(game["id"], game["seat_tokens"]["1"], action)
                time.sleep(0.1)
            assert len(pretend.requests) > seen, "the model was not asked after go on"
        finally:
            server2.stop()


def test_restart_during_a_talk_keeps_the_waiting_reply(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"},
                          {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    gid = game["id"]
    # drive placement with the greedy bot, then send a message on a real turn
    sent = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and sent is None:
        for seat, token in ((0, game["seat_tokens"]["0"]), (1, game["seat_tokens"]["1"])):
            status, view = server.view(gid, token)
            allowed = view.get("you", {}).get("allowed", []) if status == 200 else []
            if "message" in allowed:
                other = 1 - seat
                server.act(gid, token, {"type": "message", "to": other, "text": "hello there"})
                sent = (seat, other)
                break
            if "place" in allowed:
                action = BOTS["greedy"]().act(server.httpd.find(gid).game, seat)
                if action:
                    server.act(gid, token, action)
        if sent is None:
            time.sleep(0.1)
    assert sent is not None
    server.pause(gid, game["host_token"])
    server.wait_status(gid, game["host_token"], {"paused", "pausing"})
    server.stop()

    server2 = Running(tmp_path / "data")
    try:
        status, view = server2.view(gid, game["seat_tokens"][str(sent[1])])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
        assert any(e.get("seat") == sent[1] for e in view["you"].get("waiting", []))
        status, _obj = server2.request("POST", f"/api/games/{gid}/resume", token=game["host_token"])
        assert status == 200
        waiting = view["you"]["waiting"]
        assert waiting and waiting[0]["kind"] == "reply"
        server2.act(gid, game["seat_tokens"][str(sent[1])],
                    {"type": "reply", "id": waiting[0]["id"], "text": "back"})
    finally:
        server2.stop()


def test_restart_during_a_persons_turn_keeps_the_turn(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    gid = game["id"]
    # play one action of the person seat, by the greedy bot's own reading of the game
    wait_for(lambda: server.status_is(gid, game["host_token"], {"running", "waiting", "pausing"}), timeout=6.0)
    record = server.httpd.find(gid)
    action = None
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and action is None:
        status, view = server.view(gid, game["seat_tokens"]["0"])
        if status == 200 and view["turn"]["seat"] == 0 and view["you"].get("allowed"):
            action = BOTS["greedy"]().act(record.game, 0)
        else:
            time.sleep(0.1)
    assert action, "the person seat never got a turn"
    server.act(gid, game["seat_tokens"]["0"], action)
    server.pause(gid, game["host_token"])
    server.wait_status(gid, game["host_token"], {"paused", "pausing"})
    server.stop()

    server2 = Running(tmp_path / "data")
    try:
        status, view = server2.view(gid, game["seat_tokens"]["0"])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
        assert view["phase"] in ("placement", "reinforce", "attack", "move")
        status, obj = server2.request("POST", f"/api/games/{gid}/resume", token=game["host_token"])
        assert status == 200, obj
        # the turn goes on after go on: the person seat can act again when it is its turn
        wait_for(lambda: server2.status_is(gid, game["host_token"], {"running", "waiting"}), timeout=6.0)
    finally:
        server2.stop()


def test_two_restarts_in_a_row(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    server.pause(game["id"], game["host_token"])
    server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
    server.stop()
    second = Running(tmp_path / "data")
    status, view = second.view(game["id"], game["seat_tokens"]["0"])
    assert status == 200 and view["status"]["state"] in ("paused", "pausing")
    second.stop()  # no action in between: the hashes must still be there
    third = Running(tmp_path / "data")
    try:
        status, view = third.view(game["id"], game["host_token"])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
    finally:
        third.stop()


def test_restart_after_a_deleted_game(tmp_path):
    server = Running(tmp_path / "data")
    dead = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    alive = server.create([{"kind": "person", "name": "Cleo"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    server.pause(dead["id"], dead["host_token"])
    server.pause(alive["id"], alive["host_token"])
    server.stop()
    Store(tmp_path / "data" / "games.db").delete(dead["id"])
    server2 = Running(tmp_path / "data")
    try:
        status, obj = server2.view(dead["id"], dead["seat_tokens"]["0"])
        assert status == 404 and obj["error"]["code"] == "no_game"
        assert dead["id"] not in json.load(open(tmp_path / "data" / "game-tokens.json")).get("games", {})
        status, view = server2.view(alive["id"], alive["seat_tokens"]["0"])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
    finally:
        server2.stop()


def test_freed_and_replaced_tokens_disappear(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
    gid = game["id"]
    status, obj = server.request("POST", f"/api/games/{gid}/free", body={"seat": 1}, token=game["host_token"])
    assert status == 200, obj
    entry = vault_entry(tmp_path / "data", gid)
    assert "1" not in entry["seats"], "a freed seat kept its hash"
    assert entry["seats"]["0"] == hashlib.sha256(game["seat_tokens"]["0"].encode()).hexdigest()
    # join the freed seat through the room: a new token, and it is the only one for the seat
    status, room = server.request("GET", f"/api/rooms/{game['room']}")
    assert status == 200 and room["free"] == [{"seat": 1, "name": "Ben"}], room
    status, joined = server.request("POST", f"/api/rooms/{game['room']}/join",
                                    body={"seat": 1, "name": "New"}, token=None)
    assert status == 200, joined
    server.stop()

    server2 = Running(tmp_path / "data")
    try:
        status, _obj = server2.view(gid, game["seat_tokens"]["1"])
        assert status == 404, "the freed seat's old token still works after a restart"
        status, view = server2.view(gid, joined["token"])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
        # replace a person seat with a bot: its token disappears too
        status, obj = server2.request("POST", f"/api/games/{gid}/replace",
                                      body={"seat": 0, "spec": {"kind": "bot", "bot": "greedy", "name": "Bot"}},
                                      token=game["host_token"])
        assert status == 200, obj
        assert "0" not in vault_entry(tmp_path / "data", gid)["seats"]
        status, _obj = server2.view(gid, game["seat_tokens"]["0"])
        assert status == 403
    finally:
        server2.stop()


def test_finished_game_watch_again_with_old_token(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    gid = game["id"]
    server.pause(gid, game["host_token"])
    server.wait_status(gid, game["host_token"], {"paused", "pausing"})
    record = server.httpd.find(gid)
    with record.runner._cv:
        st = record.game.state
        st.phase = Phase.OVER
        st.winner = 0
        st.players[0].rank = 1
        st.players[1].rank = 2
        record.game.events.append({
            "no": len(record.game.events) + 1, "round": st.round, "turn_no": st.turn_no, "seat": 0,
            "type": "game_over", "visible_to": None,
            "data": {"winner": 0, "ranking": [0, 1], "reason": "test"},
        })
        server.httpd.store.append(gid, record.game, record.game.events[-1:])
    server.stop()

    server2 = Running(tmp_path / "data")
    try:
        status, view = server2.view(gid, game["seat_tokens"]["0"])
        assert status == 200, view
        assert view["phase"] == "over"
        assert view["you"]["minds_open"] is True
        assert view["status"]["state"] in ("over", "paused", "pausing")
        status, _view = server2.view(gid, game["host_token"])
        assert status == 200
    finally:
        server2.stop()


def test_damaged_token_file_and_damaged_save_do_not_stop_the_server(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    server.stop()
    vault = tmp_path / "data" / "game-tokens.json"
    assert vault.exists()  # hashes are on disk before any damage
    vault.write_text("not json at all {{{", encoding="utf-8")
    server2 = Running(tmp_path / "data")  # starts anyway
    try:
        status, listing = server2.request("GET", "/api/games", token=server2.admin)
        assert status == 200
        status, opened = server2.request("POST", f"/api/games/{game['id']}/open", token=server2.admin)
        assert status == 201, opened
        assert opened["host_token"] != game["host_token"]
        status, _view = server2.view(game["id"], opened["seat_tokens"]["0"])
        assert status == 200
    finally:
        server2.stop()
    # now damage the save itself: the server still starts, other calls work, open says 404
    conn = sqlite3.connect(tmp_path / "data" / "games.db")
    conn.execute("UPDATE events SET hash = ? WHERE game_id = ? AND no = 1", ("0" * 64, game["id"]))
    conn.commit()
    conn.close()
    server3 = Running(tmp_path / "data")
    try:
        status, listing = server3.request("GET", "/api/games", token=server3.admin)
        assert status == 200, listing
        status, obj = server3.request("POST", f"/api/games/{game['id']}/open", token=server3.admin)
        assert status == 404, obj
    finally:
        server3.stop()


def test_model_no_longer_in_the_book(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = Running(tmp_path / "data")
        status, added = server.request("POST", "/api/models", token=server.admin, body={
            "name": "pretend", "url": pretend.url, "model": "pretend-good"})
        assert status == 201
        game = server.create([{"kind": "llm", "name": "Model", "model_id": added["id"]},
                              {"kind": "person", "name": "Ada"}])
        server.pause(game["id"], game["host_token"])
        server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
        server.stop()
        server2 = Running(tmp_path / "data")
        try:
            status, view = server2.view(game["id"], game["seat_tokens"]["1"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing")
            # the model leaves the book: the game comes back paused, and waits for another player on that seat
            status, _obj = server2.request("DELETE", f"/api/models/{added['id']}", token=server2.admin)
            assert status in (200, 204), status
            server2.httpd.find(game["id"]).runner.stop()
            server2.httpd._games.clear()  # forget the live record, as a restart would
            status, obj = server2.view(game["id"], game["seat_tokens"]["1"])
            assert status == 200 and obj["status"]["state"] in ("paused", "pausing"), obj
            status, obj = server2.request("POST", f"/api/games/{game['id']}/resume", token=game["host_token"])
            assert status == 409 and obj["error"]["code"] == "model_gone", obj
            status, _listing = server2.request("GET", "/api/games", token=server2.admin)
            assert status == 200
        finally:
            server2.stop()


def test_cloud_game_restart_paused_without_a_budget(tmp_path):
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        server = Running(tmp_path / "data")
        status, added = server.request("POST", "/api/models", token=server.admin, body={
            "name": "cloud", "url": pretend.url, "model": "pretend-good", "cloud": True})
        assert status == 201, added
        game = server.create([{"kind": "llm", "name": "Model", "model_id": added["id"]},
                              {"kind": "person", "name": "Ada"}], cloud_requests=5)
        server.pause(game["id"], game["host_token"])
        server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
        server.stop()
        server2 = Running(tmp_path / "data")
        try:
            status, view = server2.view(game["id"], game["seat_tokens"]["1"])
            assert status == 200 and view["status"]["state"] in ("paused", "pausing")
            record = server2.httpd.find(game["id"])
            assert record.budget is None and record.cloud_requests is None
            seen = len(pretend.requests)
            time.sleep(0.4)
            assert len(pretend.requests) == seen
            # go on without a new budget: refused, still paused
            status, _obj = server2.request("POST", f"/api/games/{game['id']}/resume", token=game["host_token"])
            assert status == 400
            # a new budget from the host: go on
            status, obj = server2.request("POST", f"/api/games/{game['id']}/resume",
                                          body={"cloud_requests": 3}, token=game["host_token"])
            assert status == 200, obj
            assert server2.httpd.find(game["id"]).budget.limit == 3
        finally:
            server2.stop()


def test_two_hundred_saves_start_fast_and_the_old_token_works(tmp_path):
    server = Running(tmp_path / "data")
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    server.pause(game["id"], game["host_token"])
    server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
    server.stop()
    # seed 200 more saves directly, without opening any of them
    store = Store(tmp_path / "data" / "games.db")
    settings = make_settings("quick")
    for i in range(200):
        world = generate_world(settings, encode_world(settings, 1000 + i))
        seeded = Game.new(settings, world, SecretDice.fresh(), ["A", "B"])
        store.create(seeded, seeded.dice, {"seats": [{"kind": "person", "name": "A"},
                                                    {"kind": "person", "name": "B"}],
                                           "open_minds": False, "counted": True})
    started = time.monotonic()
    server2 = Running(tmp_path / "data")
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, f"starting with 200 saves took {elapsed:.2f}s"
    try:
        status, view = server2.view(game["id"], game["seat_tokens"]["0"])
        assert status == 200 and view["status"]["state"] in ("paused", "pausing")
    finally:
        server2.stop()


@pytest.mark.parametrize("open_minds", [False, True])
def test_closed_minds_stay_closed_after_restart(tmp_path, open_minds):
    server = Running(tmp_path / "data")
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}]
    game = server.create(seats, open_minds=open_minds)
    server.pause(game["id"], game["host_token"])
    server.wait_status(game["id"], game["host_token"], {"paused", "pausing"})
    server.stop()
    server2 = Running(tmp_path / "data")
    try:
        status, view = server2.view(game["id"], game["seat_tokens"]["0"])
        assert status == 200
        assert view["you"]["minds_open"] is open_minds
        # a seat never sees the other seat's secrets through the restored view
        assert view["seats"][1]["model"] is None
        status, thoughts = server2.request("GET", f"/api/games/{game['id']}/thoughts",
                                           token=game["seat_tokens"]["0"])
        assert status == (200 if open_minds else 403)
    finally:
        server2.stop()


def test_no_token_is_readable_on_disk_and_new_links_end_the_old_ones(tmp_path):
    folder = tmp_path / "data"
    server = Running(folder)
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
    tokens = [game["host_token"], *game["seat_tokens"].values()]
    server.stop()
    server2 = Running(folder)
    try:
        files = [p for p in folder.rglob("*") if p.is_file()]
        assert any(p.name == "game-tokens.json" and p.stat().st_mode & 0o077 == 0 for p in files)
        for path in files:
            raw = path.read_bytes()
            assert not any(token.encode() in raw for token in tokens), f"a plain token is in {path.name}"
        status, fresh = server2.request("POST", f"/api/games/{game['id']}/open", token=server2.admin)
        assert status == 201, fresh
        for token in tokens:
            status, _ = server2.view(game["id"], token)
            assert status == 403, "an old link still works after new ones were made"
        assert server2.view(game["id"], fresh["host_token"])[0] == 200
    finally:
        server2.stop()
    server3 = Running(folder)
    try:
        # an old link wakes the game first: the admin still gets new links, and the woken one ends
        assert server3.view(game["id"], fresh["host_token"])[0] == 200
        status, newest = server3.request("POST", f"/api/games/{game['id']}/open", token=server3.admin)
        assert status == 201 and set(newest["seat_tokens"]) == {"0", "1"}
        assert server3.view(game["id"], fresh["host_token"])[0] == 403
        assert server3.view(game["id"], fresh["seat_tokens"]["0"])[0] == 403
        assert server3.view(game["id"], newest["seat_tokens"]["1"])[0] == 200
        assert server3.request("POST", f"/api/games/{game['id']}/open", token=server3.admin)[0] == 409
    finally:
        server3.stop()
    server3 = Running(folder)
    fresh = newest
    try:
        assert all(server3.view(game["id"], token)[0] == 404 for token in tokens)
        assert server3.view(game["id"], fresh["seat_tokens"]["0"])[0] == 200
    finally:
        server3.stop()


def test_an_old_watch_link_does_not_come_back_after_new_links(tmp_path):
    folder = tmp_path / "data"
    server = Running(folder)
    game = server.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
    status, made = server.request("POST", f"/api/games/{game['id']}/watch", token=game["host_token"])
    assert status == 200 and server.view(game["id"], made["watch_token"])[0] == 200
    server.stop()
    server2 = Running(folder)
    try:
        assert server2.request("POST", f"/api/games/{game['id']}/open", token=server2.admin)[0] == 201
        assert server2.view(game["id"], made["watch_token"])[0] == 403
    finally:
        server2.stop()
    server3 = Running(folder)
    try:
        assert server3.view(game["id"], made["watch_token"])[0] == 404
    finally:
        server3.stop()
