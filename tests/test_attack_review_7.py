"""Attack review round 7: a second reader over HEAD (pact numbers, views.own_events,
Runner.submit, server _stream numbering, cheat / load / fork / replace), every leak
channel for a secret pact, and pacts whose partner or target falls mid-turn.

Method as before: prove every suspicion by running real code, mark it
``pytest.mark.xfail(strict=True)``, and put what could not be proved in
docs/ATTACK-REVIEW-7.md, not in a test. No test takes more than about 3 s and
the only ports used are port 0 (the system hands out the real port).
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import select
import threading
import time

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pactbreaker import pacts, simulate, views
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.model import GameState as _GameState
from pactbreaker.worldmap import small_map
from pactbreaker.engine import Game
from pactbreaker.llm.protocol import request
from pactbreaker.model import Phase, Player, Region, RuleError, Settings, Territory, Turn, WorldMap
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import Store

NAMES = ["Ann", "Bob", "Cleo", "Dan"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def line_world(n: int) -> WorldMap:
    return WorldMap("line", tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(n)),
                    (Region(0, "R", 1),), tuple((i, i + 1) for i in range(n - 1)))


def line_game(owners, armies, *, final_plague_round=0, idle_turns=99, black_death=True, names=None):
    players = len(set(o for o in owners if o is not None))
    settings = Settings(players=players, start_pool=0, min_reinforcement=0, territory_divisor=0,
                        late_bonus=0, duel_handicap=0, escalation_start=0, black_death=black_death,
                        idle_turns=idle_turns, plague_first=2, plague_growth=1,
                        final_plague_round=final_plague_round, win_mode="last_standing")
    game = Game.new(settings, line_world(len(owners)), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 64, picks=[0] * 128),
                    list((names or NAMES)[:players]), list(range(players)), list(owners))
    for tid, count in enumerate(armies):
        game.state.armies[tid] = count
    return game


def to_attack(game: Game) -> None:
    if game.state.phase == Phase.REINFORCE:
        game.act(game.state.turn.seat, {"type": "place", "placements": []})


def place_due(game: Game) -> None:
    seat = game.state.turn.seat
    if game.state.phase == Phase.REINFORCE:
        due = game.state.turn.armies_due
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0], "armies": due}] if due else []})


def advance_to(game: Game, seat: int) -> None:
    guard = 0
    while game.state.turn.seat != seat and game.state.phase != Phase.OVER and guard < 20:
        place_due(game)
        game.act(game.state.turn.seat, {"type": "end_turn"})
        guard += 1
    place_due(game)


def totals(game: Game) -> int:
    """Board + reserves + collected stakes of active pacts + the current turn's due.

    armies_due must be counted: at a turn start a reserve is converted into due
    (``_start_turn`` clears the reserve), so counting only board + reserve
    makes every turn start look like an army loss.
    """
    state = game.state
    escrow = sum(n for pact in state.pacts if pact.collected and pact.status == "active"
                 for alloc in pact.stakes.values() for _t, n in alloc)
    return sum(state.armies) + sum(p.reserve for p in state.players) + escrow + state.turn.armies_due


def roll_losses(events) -> int:
    return sum(int(e["data"].get("attack_loss", 0)) + int(e["data"].get("defend_loss", 0))
               for e in events if e["type"] == "roll")


def snapshot(game: Game) -> dict:
    return {"owner": list(game.state.owner), "armies": list(game.state.armies),
            "players": [{"seat": p.seat, "alive": p.alive} for p in game.state.players]}


def _ready(seed=3):
    game = simulate._build_game(4, seed, seed, "mixed", {"start_armies": 4})
    while game.state.phase == Phase.PLACEMENT:
        seat = game.awaiting()[0]["seat"]
        game.act(seat, {"type": "place",
                        "placements": [{"territory": game.state.owned(seat)[0],
                                        "armies": game.state.turn.armies_due}]})
    return game


def _deal_staked(game, answer):
    """A secret ceasefire with stake 1 + sweetener 1 from the active player."""
    me = game.state.turn.seat
    other = (me + 1) % 4
    tid = next(t for t in game.state.owned(me) if game.state.armies[t] >= 3)
    game.act(me, {"type": "offer", "to": other, "sources": [{"territory": tid, "armies": 2}],
                  "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                            "stakes": {str(me): 1}, "sweeteners": {str(me): 1}}})
    talk = game.awaiting()[0]["id"]
    game.act(other, {"type": "answer", "id": talk, "answer": answer,
                     **({"sources": []} if answer == "accept" else {})})
    return me, other, tid


class _Recorder:
    def __init__(self):
        self.events = []

    def __call__(self, type_, data, visible_to=None):
        self.events.append({"type": type_, "data": dict(data), "visible_to": visible_to})


def _state(owners, armies_map, players):
    return _GameState(settings=Settings(), world=line_world(len(owners)), players=players,
                      order=[p.seat for p in players], owner=list(owners),
                      armies=[armies_map[i] if armies_map else 5 for i in range(len(owners))],
                      turn=Turn(seat=0), phase=Phase.REINFORCE)


# ---------------------------------------------------------------------------
# Subject 1 -- pact numbers after a load / fork, and after minds open
# ---------------------------------------------------------------------------

_PAIRS = [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]


@given(st.lists(st.tuples(st.sampled_from(_PAIRS), st.sampled_from(("ceasefire", "joint_target")),
                          st.booleans(), st.integers(1, 2)), min_size=0, max_size=8))
@settings(max_examples=25, deadline=None)
def test_pact_numbers_stay_unique_under_the_current_scheme(calls):
    """HEAD's scheme (public 0,2,4..., secret per pair) is unique when every pact was
    signed under it -- the property the load tests below break."""
    game = Game.new(Settings(players=4, territories=12, regions=3), small_map(),
                    SecretDice(bytes(range(32))), ["A", "B", "C", "D"])
    for (a, b), kind, secret, rounds in calls:
        terms = {"kind": kind, "rounds": rounds, "secret": secret}
        if kind == "joint_target":
            terms["target"] = next(s for s in range(4) if s not in (a, b))
        pacts.sign(game.state, a, b, terms, [], [], lambda *x: None)
    ids = [p.id for p in game.state.pacts]
    assert len(ids) == len(set(ids)), ids


def _old_style_save(tmp_path, name="g.db"):
    """Two public pacts as pre-HEAD code numbered them: ids 0 and 1 in signing order."""
    game = Game.new(Settings(players=4, territories=12, regions=3),
                    small_map(),
                    SecretDice(bytes(range(32))), ["A", "B", "C", "D"])
    for a, b in ((0, 1), (2, 3)):
        pacts.sign(game.state, a, b, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [],
                   lambda *x: None)
    for i, pact in enumerate(game.state.pacts):
        pact.id = i  # the pre-HEAD numbering: len(state.pacts) at signing time
    store = Store(tmp_path / name)
    return store, store.create(game, game.dice, {})


def test_pact_id_after_loading_an_old_style_save_does_not_collide(tmp_path):
    store, game_id = _old_style_save(tmp_path)
    loaded, _meta = store.load(game_id)
    # a new secret ceasefire for pair (0, 1): _new_id gives 2*(pair 0 + pairs*0) + 1 = 1,
    # already the id of the (2, 3) pact loaded from the save
    pacts.sign(loaded.state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True}, [], [],
               lambda *x: None)
    ids = [p.id for p in loaded.state.pacts]
    assert len(ids) == len(set(ids)), ids
    assert pacts.find(loaded.state, 1).a != 0 or pacts.find(loaded.state, 1).terms["secret"] is True


def test_pact_id_in_a_fork_of_an_old_style_save_does_not_collide(tmp_path):
    store, game_id = _old_style_save(tmp_path)
    fork_id = store.fork(game_id, len(store.load(game_id)[0].events))
    forked, _meta = store.load(fork_id)
    pacts.sign(forked.state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True}, [], [],
               lambda *x: None)
    ids = [p.id for p in forked.state.pacts]
    assert len(ids) == len(set(ids)), ids


def test_fork_while_an_offer_waits_keeps_the_offer_and_new_ids_stay_unique(tmp_path):
    game = _ready()
    me = game.state.turn.seat
    other = (me + 1) % 4
    game.act(me, {"type": "offer", "to": other, "sources": [],
                  "terms": {"kind": "ceasefire", "rounds": 2, "secret": True}})
    store = Store(tmp_path / "g.db")
    game_id = store.create(game, game.dice, {})
    game.act(other, {"type": "answer", "id": game.state.turn.open[0]["id"], "answer": "accept", "sources": []})
    store.append(game_id, game, game.events[len(game.events) - 2:])
    fork_id = store.fork(game_id, len(game.events))
    forked, _meta = store.load(fork_id)
    assert forked.state.pacts and forked.state.pacts[0].status == "active"
    assert forked.state.pacts[0].terms["secret"] is True
    pacts.sign(forked.state, me, (me + 2) % 4, {"kind": "ceasefire", "rounds": 1, "secret": False}, [],
               [], lambda *x: None)
    ids = [p.id for p in forked.state.pacts]
    assert len(ids) == len(set(ids)), ids


def test_a_loaded_game_keeps_hiding_a_secret_pact_and_the_partys_number_works(tmp_path):
    game = _ready()
    me, other, _tid = _deal_staked(game, "accept")
    store = Store(tmp_path / "g.db")
    game_id = store.create(game, game.dice, {})
    loaded, _meta = store.load(game_id)
    third = (me + 2) % 4
    assert views.view(loaded, third)["pacts"] == []
    assert all("ceasefire" not in json.dumps(e) for e in views.view(loaded, third)["events"])
    runner = Runner(loaded, [{"kind": "person", "name": f"P{s}"} for s in range(4)], None, None)
    number = len(views.events_for(loaded.events, me))
    # the active player is `me`: a placement with the loaded game's own count works
    if loaded.state.phase == Phase.REINFORCE:
        due = loaded.state.turn.armies_due
        events = runner.submit(me, {"type": "place",
                                    "placements": [{"territory": loaded.state.owned(me)[0], "armies": due}]}, number)
        assert events and events[0]["type"] == "placed"


def test_two_submits_with_the_same_number_give_one_consistent_result():
    game = line_game([0, 0, 1, 1, 2, 2], [5, 5, 3, 3, 3, 3])
    runner = Runner(game, [{"kind": "person", "name": f"P{s}"} for s in range(3)], None, None)
    number = len(views.events_for(game.events, 0))
    assert runner.submit(0, {"type": "place", "placements": []}, number)
    with pytest.raises(RuleError) as refusal:
        runner.submit(0, {"type": "end_turn"}, number)
    assert refusal.value.code == "stale"
    assert game.state.phase == Phase.ATTACK  # only the first submit changed anything


def test_submit_rejects_a_float_number_and_changes_nothing():
    game = line_game([0, 0, 1, 1, 2, 2], [5, 5, 3, 3, 3, 3])
    runner = Runner(game, [{"kind": "person", "name": f"P{s}"} for s in range(3)], None, None)
    with pytest.raises(RuleError):
        runner.submit(0, {"type": "place", "placements": []}, float(len(game.events)))
    assert game.state.phase == Phase.REINFORCE


def test_an_out_of_range_seat_view_sees_only_the_public_game():
    game = _ready()
    me, other, _tid = _deal_staked(game, "accept")
    for seat in (-1, 99):
        view = views.view(game, seat)
        assert view["pacts"] == []
        assert all(p.get("reserve", None) is None for p in view["players"])
        assert all("reserved" not in t for t in view["territories"])
        assert all(e.get("visible_to") is None for e in view["events"])


# ---------------------------------------------------------------------------
# server rig (port 0 only, as in the earlier attack rounds)
# ---------------------------------------------------------------------------

def _start(data_dir: str):
    httpd = GameServer(("127.0.0.1", 0), data_dir)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return httpd, thread, httpd.server_address[1], open(os.path.join(data_dir, "admin-token")).read().strip()


def _stop(httpd, thread):
    httpd.stop_games()
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=3)


class _Client:
    def __init__(self, port: int):
        self.port = port

    def req(self, method, path, body=None, token=None, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        payload, status = resp.read(), resp.status
        conn.close()
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload


@pytest.fixture()
def server(tmp_path):
    httpd, thread, port, admin = _start(str(tmp_path / "data"))
    try:
        yield _Client(port), httpd, admin
    finally:
        _stop(httpd, thread)


def _person_game(client, admin, players=3):
    status, game = client.req("POST", "/api/games",
                              {"settings": {"players": players, "territories": 12, "regions": 3},
                               "seats": [{"kind": "person", "name": f"P{s}"} for s in range(players)]},
                              token=admin)
    assert status == 201, game
    return game, {int(k): v for k, v in game["seat_tokens"].items()}


def _view(client, game, tokens, seat):
    status, body = client.req("GET", f"/api/games/{game['id']}", token=tokens[seat])
    assert status == 200, body
    return body


def _act(client, game, tokens, seat, action, number=None):
    if number is None:
        number = _view(client, game, tokens, seat)["number"]
    return client.req("POST", f"/api/games/{game['id']}/act", {"action": action, "number": number},
                      token=tokens[seat])


def _place_and_end(client, game, tokens, seat):
    view = _view(client, game, tokens, seat)
    if view["phase"] == "reinforce":
        land = next(t["id"] for t in view["territories"] if t["owner"] == seat)
        status, body = _act(client, game, tokens, seat,
                            {"type": "place", "placements": [{"territory": land, "armies": view["turn"]["armies_due"]}]})
        assert status == 200, body
    return _act(client, game, tokens, seat, {"type": "end_turn"})


def _sign_secret_via_server(client, game, tokens, players=3):
    while _view(client, game, tokens, 0)["phase"] == "placement":
        seat = _view(client, game, tokens, 0)["turn"]["seat"]
        _place_and_end(client, game, tokens, seat) if False else None
        view = _view(client, game, tokens, seat)
        land = next(t["id"] for t in view["territories"] if t["owner"] == seat)
        status, body = _act(client, game, tokens, seat,
                            {"type": "place", "placements": [{"territory": land, "armies": view["turn"]["armies_due"]}]})
        assert status == 200, body
    first = _view(client, game, tokens, 0)["turn"]["seat"]
    second, third = (first + 1) % players, (first + 2) % players
    status, body = _act(client, game, tokens, first,
                        {"type": "offer", "to": second, "sources": [],
                         "terms": {"kind": "ceasefire", "rounds": 2, "secret": True}})
    assert status == 200, body
    open_id = _view(client, game, tokens, second)["turn"]["open"][0]["id"]
    status, body = _act(client, game, tokens, second,
                        {"type": "answer", "id": open_id, "answer": "accept", "sources": []})
    assert status == 200, body
    return first, second, third


def test_after_a_cheat_a_player_can_act_with_the_last_event_number(server):
    client, _httpd, admin = server
    game, tokens = _person_game(client, admin)
    first, second, third = _sign_secret_via_server(client, game, tokens)
    status, _body = client.req("POST", f"/api/games/{game['id']}/cheat", {}, token=tokens[third])
    assert status == 200
    for seat in (first, second):
        if _view(client, game, tokens, seat)["turn"]["seat"] == seat:
            status, body = _place_and_end(client, game, tokens, seat)
            assert status == 200, body
    assert _view(client, game, tokens, third)["turn"]["seat"] == third
    view = _view(client, game, tokens, third)
    land = next(t["id"] for t in view["territories"] if t["owner"] == third)
    status, body = _act(client, game, tokens, third,
                        {"type": "place", "placements": [{"territory": land, "armies": view["turn"]["armies_due"]}]},
                        number=view["events"][-1]["no"])
    assert status == 200, body


def _sse(port: int, path: str, token=None, timeout=5.0):
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
    if token:
        request += f"Authorization: Bearer {token}\r\n"
    sock.sendall(request.encode() + b"\r\n")
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise ConnectionError("closed before headers")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ", 2)[1])
    sock.settimeout(0.3)
    state = {"buf": rest}

    def read(count=1, rtimeout=5.0):
        import select as _select
        out = state.pop("ready", [])
        deadline = time.monotonic() + rtimeout
        while len(out) < count:
            while b"\n\n" in state["buf"]:
                record, state["buf"] = state["buf"].split(b"\n\n", 1)
                for line in record.split(b"\n"):
                    if line.startswith(b"data: "):
                        out.append(json.loads(line[6:]))
            if len(out) >= count:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"got {len(out)} of {count}")
            _select.select([sock], [], [], 0.2)
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("server closed the stream")
            state["buf"] += chunk
        state["ready"] = out[count:]
        return out[:count]

    def close():
        try:
            sock.close()
        except OSError:
            pass

    return status, read, close


def test_stream_after_a_cheat_with_the_view_number_resends_nothing(server):
    client, _httpd, admin = server
    game, tokens = _person_game(client, admin)
    first, _second, third = _sign_secret_via_server(client, game, tokens)
    status, _body = client.req("POST", f"/api/games/{game['id']}/cheat", {}, token=tokens[third])
    assert status == 200
    # one public action by the active player, so the third seat's own count and
    # the real numbers are already different
    view = _view(client, game, tokens, first)
    land = next(t["id"] for t in view["territories"] if t["owner"] == first)
    status, body = _act(client, game, tokens, first,
                        {"type": "place", "placements": [{"territory": land, "armies": view["turn"]["armies_due"]}]})
    assert status == 200, body
    after = _view(client, game, tokens, third)["number"]
    status, read, close = _sse(client.port, f"/api/games/{game['id']}/live?after={after}", token=tokens[third])
    assert status == 200
    try:
        assert read(1)[0]["kind"] == "status"
        with pytest.raises(TimeoutError):
            read(1, rtimeout=0.6)  # nothing new: the view already showed every event
    finally:
        close()


def test_report_and_export_are_gated_while_minds_are_closed(server):
    client, _httpd, admin = server
    game, tokens = _person_game(client, admin)
    first, _second, third = _sign_secret_via_server(client, game, tokens)
    assert client.req("GET", f"/api/games/{game['id']}/report", token=tokens[first])[0] == 403
    assert client.req("GET", f"/api/games/{game['id']}/report", token=game["host_token"])[0] == 403
    assert client.req("GET", f"/api/games/{game['id']}/export", token=tokens[third])[0] == 403
    status, _body = client.req("GET", f"/api/games/{game['id']}/export", token=admin)
    assert status == 200
    status, _body = client.req("POST", f"/api/games/{game['id']}/cheat", {}, token=tokens[third])
    assert status == 200
    assert client.req("GET", f"/api/games/{game['id']}/report", token=game["host_token"])[0] == 200


# ---------------------------------------------------------------------------
# Subject 2 -- what a third player may notice
# ---------------------------------------------------------------------------

def test_secret_accept_and_refuse_look_the_same_before_collection():
    seen = []
    for answer in ("accept", "refuse"):
        game = _ready()
        me, _other, _tid = _deal_staked(game, answer)
        third = (me + 2) % 4
        view = views.view(game, third)
        seen.append(([(e["no"], e["type"]) for e in view["events"]], view["pacts"],
                      [(p["seat"], p["pacts_kept"], p["pacts_broken"]) for p in view["players"]]))
    assert seen[0] == seen[1]


def test_secret_accept_only_adds_armies_left_after_the_turn_ends():
    game = _ready()
    me, _other, tid = _deal_staked(game, "accept")
    game.act(me, {"type": "place", "placements": [{"territory": game.state.owned(me)[0],
                                                   "armies": game.state.turn.armies_due}]})
    game.act(me, {"type": "end_turn"})
    third = (me + 2) % 4
    view = views.view(game, third)
    left = [e for e in view["events"] if e["type"] == "armies_left"]
    assert left == [{"no": left[0]["no"], "round": left[0]["round"], "turn_no": left[0]["turn_no"],
                     "seat": left[0]["seat"], "type": "armies_left", "visible_to": None,
                     "data": {"seat": me, "territories": [[tid, 2]]}}]
    # the settings key "secret_pacts" is public configuration; the events and
    # pacts a third player sees must carry no kind, secrecy or signing record
    blob = json.dumps([view["events"], view["pacts"]], default=str)
    assert "ceasefire" not in blob and '"secret"' not in blob and "pact_signed" not in blob
    assert all("reserved" not in t for t in view["territories"] if t["owner"] != third)
    assert all(p.get("reserve") is None for p in view["players"] if p["seat"] != third)


def test_a_third_llms_prompt_has_no_secret_pact_private_words_or_reserved_armies():
    game = _ready()
    me, other, tid = _deal_staked(game, "accept")
    game.act(me, {"type": "message", "to": other, "text": "MARKER-PRIVATE-WORDS-7"})
    game.act(other, {"type": "reply", "id": game.awaiting()[0]["id"], "text": None})
    third = (me + 2) % 4
    prompt = request(views.view(game, third), views.facts(game, third), "turn", [])
    assert "MARKER-PRIVATE-WORDS-7" not in prompt
    lines = prompt.splitlines()
    pacts_at = lines.index("Pacts you may know:")
    assert lines[pacts_at + 1].startswith("Facts")  # no pact lines at all for a third player
    board_line = next(line for line in lines if line.startswith(f'{{"id":{tid},'))
    assert "reserved" not in board_line  # the party's reserved territory shows no count
    party_prompt = request(views.view(game, me), views.facts(game, me), "turn", [])
    assert "ceasefire" in party_prompt and str(game.state.pacts[0].id) in party_prompt


def test_a_bot_fallback_does_not_broadcast_a_reserved_secret_pact():
    game = line_game([0, 1, 1, 2, 2, 2], [5, 3, 3, 3, 3, 3])
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                           "stakes": {"0": 3, "1": 0}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 0, "armies": 4}]})
    game.act(1, {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    game.act(0, {"type": "place", "placements": []})
    published = []
    runner = Runner(game, [{"kind": "person", "name": f"P{s}"} for s in range(3)], None, None,
                    publish=lambda kind, data: published.append((kind, data)))
    assert runner._apply(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1}, 0, 0)
    fallback = [data for kind, data in published if kind == "event" and data["type"] == "fallback"]
    assert fallback, "the illegal attack should have fallen back"
    assert "reserved" not in json.dumps(fallback)
    assert "reserved" not in json.dumps(views.view(game, 2)["events"])


def test_status_messages_are_fixed_for_non_hosts():
    from pactbreaker.server import Handler
    raw = {"state": "offline", "seat": 1, "since": 0.0, "message": "model offline: http://secret:8080"}
    assert Handler._filter_status(raw, False)["message"] == "model offline"
    assert Handler._filter_status(raw, True)["message"] == raw["message"]
    cheat = {"state": "running", "seat": 0, "since": 0.0, "message": "cheat used: thoughts opened, not counted"}
    assert Handler._filter_status(cheat, False)["message"] == cheat["message"]


def test_probing_end_pact_numbers_gives_one_uniform_refusal():
    game = _ready()
    me, other, _tid = _deal_staked(game, "accept")
    game.act(me, {"type": "place", "placements": [{"territory": game.state.owned(me)[0],
                                                   "armies": game.state.turn.armies_due}]})
    game.act(me, {"type": "end_turn"})
    asker = game.state.turn.seat
    while asker in (me, other):
        if game.state.phase == Phase.REINFORCE:
            game.act(asker, {"type": "place", "placements": [{"territory": game.state.owned(asker)[0],
                                                              "armies": game.state.turn.armies_due}]})
        game.act(asker, {"type": "end_turn"})
        asker = game.state.turn.seat
    heard = []
    for number in range(8):
        with pytest.raises(RuleError) as refusal:
            game.act(asker, {"type": "offer", "to": (asker + 1) % 4, "sources": [],
                             "terms": {"kind": "end_pact", "pact_id": number}})
        heard.append((refusal.value.code, refusal.value.message))
    assert len(set(heard)) == 1, heard


# ---------------------------------------------------------------------------
# Subject 3 -- pacts when a partner or the target falls mid-turn
# ---------------------------------------------------------------------------

def test_joint_target_target_dies_in_the_signing_turn_with_sweeteners():
    game = line_game([0, 0, 2, None, 1, 3], [4, 8, 1, 0, 4, 4])
    to_attack(game)
    before = snapshot(game)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
                           "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 1, "1": 1}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept",
                 "sources": [{"territory": 4, "armies": 2}]})
    assert totals(game) == 21
    events = game.act(0, {"type": "attack", "from": 1, "to": 2})
    simulate.check_invariants(before, events, game)
    assert not game.state.players[2].alive
    assert game.state.pacts[0].status == "ended" and game.state.pacts[0].broken_by is None
    assert game.state.players[0].pacts_kept == 1 and game.state.players[1].pacts_broken == 0
    # both sweeteners are paid, both stakes lifted: the only army lost is the roll loss
    assert [p.reserve for p in game.state.players[:2]] == [1, 1]
    assert totals(game) == 21 - roll_losses(events)


def test_ceasefire_collected_break_that_eliminates_the_partner():
    game = line_game([0, 0, 1, 1, 2, 2], [5, 5, 2, 1, 3, 3])
    to_attack(game)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                           "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept",
                 "sources": [{"territory": 2, "armies": 1}]})
    game.act(0, {"type": "end_turn"})  # collects: stake 3 in escrow, sweetener 1 to seat 1
    advance_to(game, 0)
    before = totals(game)
    first = game.act(0, {"type": "attack", "from": 1, "to": 2})
    second = game.act(0, {"type": "attack", "from": 2, "to": 3})
    assert not game.state.players[1].alive
    pact = game.state.pacts[0]
    assert pact.status == "broken" and pact.broken_by == 0
    # victim's reserve: sweetener received at collection (already spent into due
    # and placed by seat 1) + both collected stakes at the break
    assert game.state.players[1].reserve == 3
    assert totals(game) == before - roll_losses(first) - roll_losses(second)


def test_shared_border_partner_eliminated_uncollected_by_the_attacker():
    game = line_game([0, 0, 1, 2, 2, 2], [5, 5, 2, 3, 3, 3])
    to_attack(game)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 10,
                           "borders": [1, 2], "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept",
                 "sources": [{"territory": 2, "armies": 1}]})
    before = totals(game)
    events = game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert not game.state.players[1].alive
    assert game.state.pacts[0].status == "void"
    assert [p.reserve for p in game.state.players] == [0, 0, 0]
    assert totals(game) == before - roll_losses(events)


def _collected_joint_target(state, emit, *, tried, reachable):
    pact = pacts.sign(state, 0, 1,
                      {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                       "stakes": {0: 1, 1: 1}, "sweeteners": {}}, [{"territory": 0, "armies": 1}],
                      [{"territory": 3, "armies": 1}], emit)
    pacts.on_turn_end(state, 0, emit)
    pact.tried, pact.reachable = list(tried), list(reachable)
    state.round = pact.last_round
    return pact


def test_joint_target_expiry_with_one_breaker_returns_both_stakes_to_the_tryer():
    state = _state([0, 0, 0, 1, 1, 1, 2, 2, 2, 2, 2, 2], None,
                   [Player(seat=s, name=f"P{s}") for s in range(3)])
    emit = _Recorder()
    pact = _collected_joint_target(state, emit, tried=[0], reachable=[0, 1])
    before = sum(state.armies) + sum(p.reserve for p in state.players) + 2  # 2 escrowed stakes
    pacts.on_round_end(state, emit)
    assert pact.status == "broken" and pact.broken_by == 1
    assert state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 1
    assert state.players[0].reserve == 2
    assert sum(state.armies) + sum(p.reserve for p in state.players) == before


def test_joint_target_expiry_with_two_breakers_destroys_both_stakes():
    state = _state([0, 0, 0, 1, 1, 1, 2, 2, 2, 2, 2, 2], None,
                   [Player(seat=s, name=f"P{s}") for s in range(3)])
    emit = _Recorder()
    pact = _collected_joint_target(state, emit, tried=[], reachable=[0, 1])
    before = sum(state.armies) + sum(p.reserve for p in state.players) + 2
    pacts.on_round_end(state, emit)
    assert pact.status == "broken" and pact.broken_by == 0
    assert all(p.pacts_broken == 1 for p in state.players[:2])
    assert sum(state.armies) + sum(p.reserve for p in state.players) == before - 2


def test_joint_target_target_emptied_by_the_black_death_on_its_own_turn():
    game = line_game([0, 0, 1, 1, 2, 2], [5, 5, 3, 3, 1, 1], idle_turns=1)
    to_attack(game)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
                           "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                 "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept",
                 "sources": [{"territory": 2, "armies": 1}]})
    game.act(0, {"type": "end_turn"})  # collects the pact; seat 0's own Black Death takes 2
    advance_to(game, 1)
    game.act(1, {"type": "end_turn"})  # seat 1 idles too, still alive
    # seat 2's turn: its own Black Death (loss 2) empties both of its 1-army territories
    place_due(game)
    before = totals(game)
    game.act(2, {"type": "end_turn"})
    assert not game.state.players[2].alive
    pact = game.state.pacts[0]
    assert pact.status == "ended" and pact.broken_by is None
    assert all(p.pacts_broken == 0 for p in game.state.players)
    # both stakes return to their owners: seat 1's is still in reserve, seat 0's
    # has already become the due of its next turn (the first thing _start_turn does)
    assert game.state.players[1].reserve == 1
    assert game.state.turn.seat == 0 and game.state.turn.armies_due == 1
    assert totals(game) == before - 2


def test_stream_reconnect_with_the_own_number_while_minds_are_closed_resends_nothing(server):
    client, _httpd, admin = server
    game, tokens = _person_game(client, admin)
    _first, _second, third = _sign_secret_via_server(client, game, tokens)
    status, read, close = _sse(client.port, f"/api/games/{game['id']}/live", token=tokens[third])
    assert status == 200
    try:
        assert read(1)[0]["kind"] == "status"
        nos = []
        while len(nos) < 20:
            try:
                record = read(1, rtimeout=0.4)[0]
            except TimeoutError:
                break
            if record["kind"] == "event":
                nos.append(record["data"]["no"])
        assert nos and nos == sorted(nos) and len(nos) == len(set(nos))
    finally:
        close()
    status, read, close = _sse(client.port, f"/api/games/{game['id']}/live?after={nos[-1]}",
                               token=tokens[third])
    assert status == 200
    try:
        assert read(1)[0]["kind"] == "status"
        with pytest.raises(TimeoutError):
            read(1, rtimeout=0.5)
    finally:
        close()


def test_bot_games_keep_every_pact_and_army_account_consistent_after_each_action():
    from pactbreaker.bots import BOTS
    changes = {"pacts": True, "stakes": True, "sweeteners": True, "black_death": True,
               "idle_turns": 1, "final_plague_round": 6, "win_mode": "round_limit", "round_limit": 8}
    game = simulate._build_game(4, 11, 1, "mixed", changes)
    bots = {seat: BOTS[name](seed=11 + seat)
            for seat, name in enumerate(("traitor", "faker", "greedy", "opportunist"))}
    guard = 0
    while game.state.phase != Phase.OVER and guard < 15000:
        guard += 1
        seat = game.awaiting()[0]["seat"]
        before = snapshot(game)
        events = game.act(seat, bots[seat].act(game, seat))
        simulate.check_invariants(before, events, game)
        for player in game.state.players:
            assert player.reserve >= 0
            if player.alive:
                assert game.state.owned(player.seat)
        for pact in game.state.pacts:
            if pact.status == "active":
                assert all(game.state.players[s].alive for s in (pact.a, pact.b)), pact
        for tid in game.state.owned(0) + game.state.owned(1) + game.state.owned(2) + game.state.owned(3):
            assert 1 <= game.state.reserved(tid) < game.state.armies[tid] or game.state.reserved(tid) == 0
    assert game.state.phase == Phase.OVER
