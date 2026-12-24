"""Play on from here with people at the table: no secret before its time, and nobody gets a friend's key."""

from __future__ import annotations

from test_attack_review_12 import Running

PEOPLE = [{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}, {"kind": "person", "name": "Cleo"},
          {"kind": "bot", "bot": "greedy", "name": "Dan"}]


def _with_friends(server, **extra):
    game = server.create(PEOPLE, {"open_seats": [1, 2], **extra})
    keys = {0: game["seat_tokens"]["0"]}
    for seat in (1, 2):
        status, joined = server.request("POST", f"/api/rooms/{game['room']}/join", {"seat": seat, "name": f"Friend {seat}"})
        assert status == 200, joined
        keys[seat] = joined["token"]
    return game, keys


def test_a_running_game_with_people_cannot_be_copied(tmp_path):
    with Running(tmp_path) as server:
        game, keys = _with_friends(server)
        for body in ({"event_no": 1}, {"event_no": 1, "seat_token": keys[0]}):
            status, answer = server.request("POST", f"/api/games/{game['id']}/fork", body, token=game["host_token"])
            assert status == 409 and answer["error"]["code"] == "still_secret", answer
        assert len(server.httpd.store.list()) == 1, "a refused copy stores nothing"


def test_a_copy_gives_the_host_only_the_own_seat_and_friends_join_with_the_code(tmp_path):
    with Running(tmp_path) as server:
        game, keys = _with_friends(server, open_minds=True)
        no = len(server.record(game["id"]).game.events)
        for proof, kept in ((keys[0], ["0"]), (keys[2], ["2"]), ("wrong", []), (None, [])):
            body = {"event_no": no, **({"seat_token": proof} if proof else {})}
            status, copy = server.request("POST", f"/api/games/{game['id']}/fork", body, token=game["host_token"])
            assert status == 201, copy
            assert sorted(copy["seat_tokens"]) == kept
            assert not set(copy["seat_tokens"].values()) & set(keys.values()), "old keys stay with the old game"
            status, room = server.request("GET", f"/api/rooms/{copy['room']}")
            assert [str(f["seat"]) for f in room["free"]] == [s for s in ("0", "1", "2") if s not in kept]
        # the friend's seat is still free after a restart of the server
    with Running(tmp_path) as server:
        status, room = server.request("GET", f"/api/rooms/{copy['room']}")
        assert status == 200 and [f["seat"] for f in room["free"]] == [0, 1, 2]
        status, joined = server.request("POST", f"/api/rooms/{copy['room']}/join", {"seat": 1, "name": "Ben again"})
        assert status == 200 and server.view(copy["id"], joined["token"])["you"]["seat"] == 1
