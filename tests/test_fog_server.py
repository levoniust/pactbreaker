"""Fog of war over the real connection: whatever leaves the server is the player's own view, never the engine's event."""

import json
import threading
import time
import urllib.error
import urllib.request

from pactbreaker import bots, views
from pactbreaker.server import GameServer
from pactbreaker.settings import make


def _call(base, method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise AssertionError(f"{method} {path}: {error.read()!r}") from None


def _listen(base, path, token, lines):
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as stream:
            for line in stream:
                if line.startswith(b"data: "):
                    lines.append(line[6:].decode())
    except OSError:
        pass


def test_a_player_and_a_host_get_only_their_own_numbers(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        settings = make("standard", players=4, fog=True).to_dict()
        seats = [{"kind": "person", "name": "Ada"}] + [
            {"kind": "bot", "bot": kind, "name": name} for kind, name in (("greedy", "Ben"), ("defender", "Cleo"), ("defender", "Dan"))]
        made = _call(base, "POST", "/api/games", server.admin_token, {"settings": settings, "seats": seats})
        path, mine = f"/api/games/{made['id']}", made["seat_tokens"]["0"]
        record = server.find(made["id"])
        lines = {"seat": [], "host": []}
        for who, token in (("seat", mine), ("host", made["host_token"])):
            threading.Thread(target=_listen, args=(base, path + "/live", token, lines[who]), daemon=True).start()

        person, answers, until = bots.BOTS["greedy"](seed=3), [], time.time() + 12
        while len(answers) < 18 and time.time() < until and record.game.state.phase != "over":
            if any(w["seat"] == 0 for w in record.game.awaiting()):
                action, number = record.runner.read(
                    lambda game: (person.act(game, 0), len(views.own_events(game.events, 0))))
                answers.append(_call(base, "POST", path + "/act", mine, {"action": action, "number": number}))
            else:
                time.sleep(0.01)
        assert len(answers) >= 8
        assert record.game.state.phase != "over", "the numbers open at the end: play less"
        _call(base, "POST", path + "/pause", made["host_token"])
        time.sleep(0.5)

        view, watched = _call(base, "GET", path, mine), _call(base, "GET", path, made["host_token"])
        assert "clear_to" not in json.dumps([view, watched, answers]) + "".join(lines["seat"] + lines["host"])
        ever = {t for e in record.game.events if e["type"] == "game_started" for t, who in enumerate(e["data"]["owner"]) if who == 0}
        ever |= {e["data"]["to"] for e in record.game.events if e["type"] == "conquered" and e["seat"] == 0}
        near = ever | {t for edge in view["world"]["edges"] if set(edge) & ever for t in edge}
        for shown in (e for e in view["events"] if e["type"] == "attack_started" and e["seat"] != 0):
            if shown["data"]["from"] not in near:  # a fight that was never next to a land of mine
                assert shown["data"]["armies"] is None, shown
        for who, shown in (("seat", view), ("host", watched)):
            live = [rec["data"] for rec in map(json.loads, lines[who]) if rec["kind"] == "event"]
            assert live == shown["events"][:len(live)] and len(live) >= len(shown["events"]) - 1
        assert view["events"] == json.loads(json.dumps(views.own_events(record.game.events, 0)))
        assert {t["armies"] for t in watched["territories"]} == {None}
        assert not any(e["type"] == "roll" for e in watched["events"])
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()
