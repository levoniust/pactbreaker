"""Nobody else may notice that a secret pact was signed: not by numbers, gaps or refusals."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from pactbreaker import pacts, simulate, views
from pactbreaker.model import Phase, RuleError
from pactbreaker.server import GameServer


def _ready(seed=3):
    game = simulate._build_game(4, seed, seed, "mixed", {"start_armies": 4})
    while game.state.phase == Phase.PLACEMENT:
        seat = game.awaiting()[0]["seat"]
        game.act(seat, {"type": "place", "placements": [{"territory": game.state.owned(seat)[0], "armies": game.state.turn.armies_due}]})
    return game


def _deal(game, answer, kind="ceasefire"):
    me = game.state.turn.seat
    other = (me + 1) % 4
    game.act(me, {"type": "offer", "to": other, "sources": [], "terms": {"kind": kind, "rounds": 2, "secret": True}})
    talk = game.awaiting()[0]["id"]
    game.act(other, {"type": "answer", "id": talk, "answer": answer, **({"sources": []} if answer == "accept" else {})})
    return me, other


def _third(game):
    me = game.state.turn.seat
    return (me + 2) % 4, (me + 3) % 4


def test_a_third_player_sees_the_same_after_a_secret_yes_and_a_secret_no():
    seen = []
    for answer in ("accept", "refuse"):
        game = _ready()
        _deal(game, answer)
        third, _ = _third(game)
        view = views.view(game, third)
        assert "ceasefire" not in json.dumps(view["events"]) and view["pacts"] == []
        seen.append((view, views.facts(game, third)))
    first, second = (json.dumps(s, default=str, sort_keys=True) for s in seen)
    assert first == second


def test_no_gap_in_the_numbers_after_a_secret_yes():
    seen = []
    for answer in ("accept", "refuse"):
        game = _ready()
        me, _ = _deal(game, answer)
        game.act(me, {"type": "place", "placements": [{"territory": game.state.owned(me)[0], "armies": game.state.turn.armies_due}]})
        third, _ = _third(game)
        seen.append([(e["no"], e["type"]) for e in views.view(game, third)["events"]])
    assert seen[0] == seen[1]
    assert [no for no, _ in seen[0]] == list(range(1, len(seen[0]) + 1))


def test_public_and_secret_numbers_never_meet():
    game = _ready()
    me = game.state.turn.seat
    for i, (other, secret) in enumerate([(1, True), (2, False), (3, True), (1, True), (2, True), (3, False)]):
        kind = "ceasefire" if i < 3 else "joint_target"
        target = {"target": (me + other % 3 + 1) % 4} if kind == "joint_target" else {}
        pacts.sign(game.state, me, (me + other) % 4, {"kind": kind, "rounds": 1, "secret": secret, **target}, [], [], lambda *a: None)
    numbers = [p.id for p in game.state.pacts]
    assert len(set(numbers)) == 6
    assert [p.id for p in game.state.pacts if not p.terms["secret"]] == [0, 2]
    assert all(pacts.find(game.state, p.id) is p for p in game.state.pacts)


def test_an_action_answers_only_with_what_its_seat_may_know_and_hidden_events_block_nobody(tmp_path):
    """The first player has a ceasefire with the second and now signs against them with the third: the warning about
    that is private. The third may not read it, and both go on playing with the number from their own view."""
    server = GameServer(("127.0.0.1", 0), str(tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/games"

    def call(path, token, body=None):
        request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), {"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)

    try:
        admin = (tmp_path / "admin-token").read_text().strip()
        made = call("", admin, {"settings": {}, "seats": [{"kind": "person", "name": f"P{s}"} for s in range(4)]})
        tokens = {int(seat): token for seat, token in made["seat_tokens"].items()}

        def act(seat, action):
            number = call(f"/{made['id']}", tokens[seat])["number"]
            return call(f"/{made['id']}/act", tokens[seat], {"action": action, "number": number})["events"]

        def look(seat):
            return call(f"/{made['id']}", tokens[seat])

        while (view := look(0))["phase"] == "placement":
            seat = view["turn"]["seat"]
            land = next(t["id"] for t in view["territories"] if t["owner"] == seat)
            act(seat, {"type": "place", "placements": [{"territory": land, "armies": look(seat)["turn"]["armies_due"]}]})
        first = view["turn"]["seat"]
        second, third, fourth = ((first + n) % 4 for n in (1, 2, 3))
        for partner, terms in ((second, {"kind": "ceasefire"}), (third, {"kind": "joint_target", "target": second})):
            act(first, {"type": "offer", "to": partner, "sources": [], "terms": {"rounds": 2, "secret": True, **terms}})
            heard = act(partner, {"type": "answer", "id": look(partner)["turn"]["open"][0]["id"], "answer": "accept", "sources": []})
        assert [e["type"] for e in heard] == ["pact_signed", "answer"]
        assert [e["no"] for e in heard] == [e["no"] for e in look(third)["events"][-2:]]
        assert "pact_conflict" in [e["type"] for e in look(first)["events"][-3:]]
        assert "pact" not in json.dumps([e["type"] for e in look(fourth)["events"]])
        numbers = {seat: look(seat)["number"] for seat in range(4)}
        assert numbers[first] > numbers[third] > numbers[fourth]
        act(first, {"type": "message", "to": third, "text": "good"})
        act(third, {"type": "reply", "id": look(third)["turn"]["open"][0]["id"], "text": "yes"})  # was "stale" for ever
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()


def test_the_next_signed_pact_does_not_tell_how_many_secret_ones_exist():
    numbers = []
    for answer in ("accept", "refuse"):
        game = _ready()
        _deal(game, answer)
        me = game.state.turn.seat
        other = (me + 2) % 4
        game.act(me, {"type": "offer", "to": other, "sources": [], "terms": {"kind": "ceasefire", "rounds": 2, "secret": True}})
        game.act(other, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "accept", "sources": []})
        numbers.append([p["id"] for p in views.view(game, other)["pacts"]])
    assert numbers[0] == numbers[1]


def test_asking_for_wrong_pact_numbers_tells_nothing():
    answers = []
    for answer in ("accept", "refuse"):
        game = _ready()
        me, _ = _deal(game, answer)
        game.act(me, {"type": "place", "placements": [{"territory": game.state.owned(me)[0], "armies": game.state.turn.armies_due}]})
        game.act(me, {"type": "end_turn"})
        asker = game.state.turn.seat
        while asker in (me, (me + 1) % 4):
            if game.state.phase == Phase.REINFORCE:
                game.act(asker, {"type": "place", "placements": [{"territory": game.state.owned(asker)[0], "armies": game.state.turn.armies_due}]})
            game.act(asker, {"type": "end_turn"})
            asker = game.state.turn.seat
        heard = []
        for number in range(8):
            with pytest.raises(RuleError) as refusal:
                game.act(asker, {"type": "offer", "to": (asker + 1) % 4, "sources": [], "terms": {"kind": "end_pact", "pact_id": number}})
            heard.append((refusal.value.code, refusal.value.message.replace(str(number), "N")))
        answers.append(heard)
    assert answers[0] == answers[1]
    assert len(set(answers[0])) == 1


def test_secrets_open_only_when_the_end_is_saved(tmp_path):
    """The last move is calculated but its save fails: the game goes back, so nobody may have seen anything."""
    server = GameServer(("127.0.0.1", 0), str(tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/games"

    def call(path, token, body=None):
        request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), {"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)

    try:
        admin = (tmp_path / "admin-token").read_text().strip()
        made = call("", admin, {"settings": {"win_mode": "round_limit", "round_limit": 1, "final_plague_round": 0},
                                "seats": [{"kind": "person", "name": f"P{s}"} for s in range(4)]})
        tokens = {int(seat): token for seat, token in made["seat_tokens"].items()}
        record = server.find(made["id"])
        real, seen = record.runner.store.append, []

        def act(action):
            seat = record.game.state.turn.seat
            number = call(f"/{made['id']}", tokens[seat])["number"]
            return call(f"/{made['id']}/act", tokens[seat], {"action": action, "number": number})

        def broken(game_id, game, events):
            if any(e["type"] == "game_over" for e in events):
                seen.append(record.minds_open())
                raise OSError("disk full")
            return real(game_id, game, events)

        record.runner.store.append = broken
        with pytest.raises(urllib.error.HTTPError):
            for _ in range(60):
                seat, due = record.game.state.turn.seat, record.game.state.turn.armies_due
                if record.game.state.phase in (Phase.PLACEMENT, Phase.REINFORCE):
                    act({"type": "place", "placements": [{"territory": record.game.state.owned(seat)[0], "armies": due}]})
                else:
                    act({"type": "end_turn"})
        assert seen and not any(seen) and not record.minds_open()
        record.runner.store.append = real
        act({"type": "end_turn"})
        assert record.minds_open()
        assert any(e["type"] == "dice_revealed" for e in call(f"/{made['id']}", tokens[0])["events"])
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()
