"""Mistakes found by the first bug hunt, one test each. All failed before the fix."""

import hashlib
import http.client
import json
import os
import threading
import time

import pytest

from pactbreaker import engine, odds, settings as settings_module, simulate, views, victory, worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard
from pactbreaker.llm.protocol import BadAnswer, parse
from pactbreaker.model import GameState, Pact, Phase, Player, RuleError, Turn
from pactbreaker.odds import capture_chance
from pactbreaker.store import SaveError, Store


def _game(**changes):
    return engine.Game.new(
        settings_module.make("standard", **changes),
        worldmap.small_map(),
        SecretDice(bytes(range(32))),
        ["Ann", "Bob", "Cleo", "Dee"],
        order=[0, 1, 2, 3],
        owner=[0, 0, 1, 1, 2, 2, 3, 3, 0, 1, 2, 3],
    )


# --- odds.py: the endless DP table grows to a full rectangle ----------------

def test_capture_chance_asymmetric_battles_do_not_rebuild_the_table():
    # A clean slate: this test times its own two battles, not a table an earlier test left warm.
    odds._numbers.cache_clear()
    odds._endless.clear()
    started = time.perf_counter()
    first = capture_chance(2000, 500)
    between = time.perf_counter()
    second = capture_chance(500, 2000)
    ended = time.perf_counter()
    assert first > second
    assert second < 1e-10
    # The second battle grows the table the first one built instead of building its own: it widens
    # 500 rows rather than building 2000, so it fills in fewer cells and is quicker than the first.
    # Measured against the first call rather than against one second, so the test does not hinge on
    # the speed of this machine -- the old `elapsed < 1.0` sat only ~5% under its ceiling.
    assert ended - between < between - started


# --- bots.py: Traitor offers when pacts are off ------------------------------

def test_traitor_bot_does_not_offer_when_pacts_are_off():
    game = _game(pacts=False)
    bots = {i: BOTS[name](seed=i) for i, name in enumerate(["traitor", "greedy", "opportunist", "defender"])}
    result = simulate.play(game, bots, max_actions=3000)
    assert result["phase"] == "over"


# --- views.py: returned structures are live references -----------------------

def test_view_returns_copies_not_live_state():
    game = _game()
    game.state.pacts.append(Pact(
        id=0, a=0, b=1,
        terms={"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {0: 2, 1: 1}, "sweeteners": {}},
        signed_round=1, last_round=3, stakes={0: [[0, 2]], 1: [[2, 1]]},
    ))
    shown = views.view(game, 0)
    shown["pacts"][0]["terms"]["kind"] = "HACKED"
    shown["pacts"][0]["stakes"][0][0][1] = 999
    shown["order"].append(99)
    shown["events"].append({"type": "fake"})
    assert game.state.pacts[0].terms["kind"] == "ceasefire"
    assert game.state.pacts[0].stakes == {0: [[0, 2]], 1: [[2, 1]]}
    assert game.state.order == [0, 1, 2, 3]
    assert all(event["type"] != "fake" for event in game.events)


def test_facts_returns_copies_not_live_state():
    game = _game()
    game.state.pacts.append(Pact(
        id=0, a=0, b=1,
        terms={"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {0: 1, 1: 1}, "sweeteners": {}},
        signed_round=1, last_round=3, stakes={0: [[0, 1]], 1: [[2, 1]]},
    ))
    shown = views.facts(game, 0)
    shown["pacts"][0]["stakes"][0][1] = 888
    assert game.state.pacts[0].stakes[0] == [[0, 1]]


def test_facts_rejects_out_of_range_seats():
    game = _game()
    game.state.players[3].reserve = 424242
    with pytest.raises((ValueError, RuleError)):
        views.facts(game, -1)
    with pytest.raises((ValueError, RuleError)):
        views.facts(game, 99)


# --- victory.py: no winner means ranks start at 2 ----------------------------

def test_check_end_with_no_alive_player_uses_ranks_from_one():
    state = GameState(
        settings=settings_module.make("standard"),
        world=worldmap.small_map(),
        players=[Player(0, "Ann"), Player(1, "Bob")],
        order=[0, 1],
        owner=[None] * 12,
        armies=[0] * 12,
        turn=Turn(seat=0),
        phase=Phase.REINFORCE,
    )
    state.players[0].alive = False
    state.players[1].alive = False
    events = []
    assert victory.check_end(state, lambda kind, data, visible_to=None: events.append((kind, data)), False) is True
    assert state.winner is None
    assert {state.players[0].rank, state.players[1].rank} == {1, 2}


# --- elo.py: ties with a duplicated setup are undercounted --------------------

def test_scoreboard_ties_count_every_duel_for_duplicated_setups(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["Ann|xhigh|", "Ann|xhigh|", "Bob|xhigh|"]]})
    by_setup = {row["setup"]: row for row in board.table()}
    assert by_setup["Ann|xhigh|"]["ties"] == 2  # a duel against itself is no tie
    assert by_setup["Bob|xhigh|"]["ties"] == 2


# --- protocol.py: parse accepts a stop value the engine rejects --------------

def test_parse_rejects_stop_when_armies_left_zero():
    with pytest.raises(BadAnswer):
        parse('{"diary": "x", "attacks": [{"from": 0, "to": 1, "stop_when_armies_left": 0}]}', "attack")


# --- dice.py: ScriptedDice stores bools instead of die faces -----------------

def test_scripted_dice_normalises_bool_values_to_ints():
    rolls = ScriptedDice(rolls=[True, 3]).roll(2)
    assert rolls == [1, 3]
    assert all(type(value) is int for value in rolls)
    pick = ScriptedDice(picks=[True]).below(2)
    assert pick == 1 and type(pick) is int


# --- store.py: import_ accepts a save load() then refuses --------------------

def test_import_rejects_save_without_world_and_settings(tmp_path):
    game = engine.Game.new(
        settings_module.make("standard"),
        worldmap.small_map(),
        SecretDice(bytes(range(32))),
        ["Ann", "Bob", "Cleo", "Dee"],
        order=[0, 1, 2, 3],
        owner=[0, 0, 1, 1, 2, 2, 3, 3, 0, 1, 2, 3],
    )
    store = Store(tmp_path / "s.db")
    game_id = store.create(game, game.dice, {})
    doc = json.loads(store.export(game_id))
    doc["snapshots"][0]["state"].pop("world")
    doc["snapshots"][0]["state"].pop("settings")
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


# --- server.py: seat validation and refused creates ---------------------------

class _Server:
    def __init__(self, httpd, port, admin):
        self.httpd = httpd
        self.port = port
        self.admin = admin

    def request(self, method, path, body=None, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        try:
            return response.status, json.loads(payload)
        except ValueError:
            return response.status, payload


@pytest.fixture()
def server(tmp_path):
    from pactbreaker.server import GameServer

    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        admin = open(os.path.join(str(tmp_path / "data"), "admin-token"), encoding="utf-8").read().strip()
        yield _Server(httpd, httpd.server_address[1], admin)
    finally:
        httpd.stop_games()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


_BOT_SEATS = [{"kind": "bot", "name": name, "bot": "greedy"} for name in ("Ann", "Bob", "Cleo", "Dee")]


def test_create_rejects_unknown_or_missing_bot(server):
    seats = [{"kind": "bot", "name": "Ann", "bot": "nosuchbot"},
             {"kind": "bot", "name": "Bob", "bot": "greedy"},
             {"kind": "bot", "name": "Cleo", "bot": "greedy"},
             {"kind": "bot", "name": "Dee", "bot": "greedy"}]
    status, _ = server.request("POST", "/api/games", {"settings": {}, "seats": seats}, token=server.admin)
    assert status == 400
    seats = [{"kind": "bot", "name": "Ann"},
             {"kind": "bot", "name": "Bob", "bot": "greedy"},
             {"kind": "bot", "name": "Cleo", "bot": "greedy"},
             {"kind": "bot", "name": "Dee", "bot": "greedy"}]
    status, _ = server.request("POST", "/api/games", {"settings": {}, "seats": seats}, token=server.admin)
    assert status == 400


def test_refused_create_with_bad_effort_stores_nothing(server):
    status, created = server.request(
        "POST", "/api/models",
        {"name": "M", "url": "http://127.0.0.1:9/v1", "model": "m1"}, token=server.admin)
    assert status == 201
    model_id = created["id"]
    seats = [{"kind": "llm", "name": "Ann", "model_id": model_id, "effort": "banana"},
             {"kind": "bot", "name": "Bob", "bot": "greedy"},
             {"kind": "bot", "name": "Cleo", "bot": "greedy"},
             {"kind": "bot", "name": "Dee", "bot": "greedy"}]
    status, _ = server.request("POST", "/api/games", {"settings": {}, "seats": seats}, token=server.admin)
    assert status == 400
    status, listing = server.request("GET", "/api/games", token=server.admin)
    assert status == 200
    assert listing["games"] == []


def test_replace_to_person_is_refused(server):
    status, game = server.request("POST", "/api/games", {"settings": {}, "seats": _BOT_SEATS}, token=server.admin)
    assert status == 201
    status, _ = server.request(
        "POST", f"/api/games/{game['id']}/replace",
        {"seat": 3, "spec": {"kind": "person", "name": "Dee"}}, token=game["host_token"])
    assert status == 400


def test_instructions_say_what_a_border_pact_does_not_forbid():
    """A model believed for three rounds that its border pact forbade attacks."""
    from pactbreaker import settings
    from pactbreaker.llm.protocol import instructions

    text = instructions(settings.make("standard"), None)
    assert "it does not forbid attacks" in text
    assert "Messages are optional" in text


def test_a_refused_move_says_why():
    """A model moved its last army away 11 times: the refusal did not say that one army has to stay."""
    from pactbreaker import settings, simulate
    from pactbreaker.llm.protocol import instructions
    from pactbreaker.model import Phase, RuleError

    game = simulate._build_game(2, 1, 1, "mixed", {})
    state = game.state
    seat = state.turn.seat
    state.phase = Phase.MOVE
    src = state.owned(seat)[0]
    dst = state.owned(seat)[1]
    state.armies[src] = 1
    with pytest.raises(RuleError, match=f"territory {src} has 1 armies, 1 must always stay, so 0 can leave it"):
        game.act(seat, {"type": "move", "from": src, "to": dst, "armies": 1})
    assert "also after a move" in instructions(settings.make("standard"), None)


def test_the_task_names_the_own_lands_and_the_armies_due():
    """A small model worked out its new armies by itself and was refused in almost every round."""
    from pactbreaker import simulate, views
    from pactbreaker.llm.protocol import request

    game = simulate._build_game(3, 2, 2, "mixed", {})
    seat = game.state.turn.seat
    view, facts = views.view(game, seat), views.facts(game, seat)
    own = ", ".join(str(t) for t in game.state.owned(seat))
    head = request(view, facts, "turn", []).split("Your diary")[0]
    assert f"only there: {own}." in head
    assert f"exactly {game.state.turn.armies_due} armies to place" in head
    assert f"never into them: {own}." in request(view, facts, "attack", [])
    assert f"You own these territories: {own}." in request(view, facts, "move", [])
    assert "You own these territories" not in request(view, facts, "reply", [])


@pytest.mark.parametrize("stakes", [True, False])
@pytest.mark.parametrize("sweeteners", [True, False])
@pytest.mark.parametrize("personality", [None, "trader"])
def test_rules_text_names_only_what_is_switched_on(stakes, sweeteners, personality):
    """In a game without gifts the trader kept asking for a sweetener."""
    from pactbreaker import settings
    from pactbreaker.llm.protocol import instructions

    text = instructions(settings.make("standard", stakes=stakes, sweeteners=sweeteners), personality)
    without_note = " ".join(part for part in text.replace("\n", " ").split(". ") if "This game has no" not in part)
    assert ("stake" in without_note.lower()) == stakes
    assert ("sweetener" in without_note.lower()) == sweeteners
    assert ("no stakes" in text) == (not stakes)


def test_a_player_is_told_what_it_already_sent_this_turn():
    """A model sent the same message six times a turn: its attack in the same answer was dropped without a word."""
    from pactbreaker import simulate, views
    from pactbreaker.llm.protocol import request
    from pactbreaker.model import Phase

    game = simulate._build_game(3, 2, 2, "mixed", {})
    while game.state.round < 1 or game.state.phase != Phase.REINFORCE:
        seat = game.awaiting()[0]["seat"]
        due = game.state.turn.armies_due
        game.act(seat, {"type": "place", "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})
    seat = game.state.turn.seat
    other = next(p.seat for p in game.state.players if p.seat != seat)
    ask = lambda: request(views.view(game, seat), views.facts(game, seat), "turn", [])
    assert "Already sent" not in ask()
    game.act(seat, {"type": "message", "to": other, "text": "hello"})
    number = game.awaiting()[0]["id"]
    game.act(other, {"type": "reply", "id": number, "text": None})
    assert f"Already sent and answered this turn: message to seat {other} (texts" in ask()
    assert "Already sent" not in request(views.view(game, other), views.facts(game, other), "reply", [])


@pytest.mark.parametrize("kind, answer, expected", [
    ("attack", {"attacks": [], "end_attacks": True, "end_turn": True}, ["end_turn"]),
    ("attack", {"end_attacks": True, "end_turn": True}, ["end_turn"]),
    ("attack", {"attacks": [{"from": 0, "to": 1}], "end_attacks": True, "end_turn": True}, ["attack", "end_turn"]),
    ("attack", {"actions": [{"type": "end_attacks"}, {"type": "end_turn"}]}, ["end_turn"]),
    ("move", {"move": {"from": 0, "to": 1, "armies": 2}, "end_turn": True}, ["move"]),
    ("move", {"move": None, "end_turn": True}, ["end_turn"]),
    ("move", {"actions": [{"type": "move", "from": 0, "to": 1, "armies": 2}, {"type": "end_turn"}]}, ["move"]),
])
def test_ending_twice_in_one_answer_is_understood(kind, answer, expected):
    """All four models answered like this in a marathon game; it can only mean one thing."""
    actions, _ = parse(json.dumps({"diary": "d", **answer}), kind)
    assert [a["type"] for a in actions] == expected


def test_only_the_very_last_bracket_may_be_missing():
    """A small model forgot it in every fourth offer; anything else that is unfinished stays refused."""
    offer = {"to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": [{"territory": 0, "armies": 1}]}
    whole = json.dumps({"diary": "d", "offer": offer})
    assert parse(whole[:-1], "talk") == parse(whole, "talk")
    for cut in range(2, len(whole)):
        with pytest.raises(BadAnswer):
            parse(whole[:-cut], "talk")
    placements = json.dumps({"diary": "d", "placements": [{"territory": 0, "armies": 1}, {"territory": 1, "armies": 1}]})
    for cut in range(2, len(placements)):
        with pytest.raises(BadAnswer):
            parse(placements[:-cut], "placement")


@pytest.mark.parametrize("answer, kind", [
    ({"message": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": [], "text": "Peace?"}}, "offer"),
    ({"message": None, "offer": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []}}, "offer"),
    ({"to": 1, "text": "Hello"}, "message"),
])
def test_talk_answers_with_one_possible_meaning_are_understood(answer, kind):
    actions, _ = parse(json.dumps({"diary": "d", **answer}), "talk")
    assert [a["type"] for a in actions] == [kind] and actions[0]["to"] == 1


def test_the_talk_question_names_the_lands_that_can_pay_for_a_pact():
    from pactbreaker.llm.protocol import request

    game = simulate._build_game(3, 2, 2, "mixed", {})
    seat = game.awaiting()[0]["seat"]
    own = game.state.owned(seat)
    for t in own:
        game.state.armies[t] = 1
    ask = lambda: request(views.view(game, seat), views.facts(game, seat), "talk", [])
    assert "No territory of yours can spare an army" in ask()
    game.state.armies[own[0]] = 4
    assert f"can come only from these: {own[0]} (up to 3)." in ask()


def test_nobody_sees_an_action_before_it_is_saved(tmp_path):
    """Found on Windows: a visitor saw 59 events, then the program was killed, and the save had 58."""
    from pactbreaker.runner import Runner

    saving, go_on = threading.Event(), threading.Event()

    class SlowStore(Store):
        def append(self, *args, **kwargs):
            saving.set()
            assert go_on.wait(10)
            return super().append(*args, **kwargs)

    game = simulate._build_game(2, 5, 5, "mixed", {})
    store = SlowStore(tmp_path / "g.db")
    game_id = store.create(game, game.dice, {})
    before = len(game.events)
    runner = Runner(game, [{"kind": "bot", "name": n, "bot": "greedy"} for n in "AB"], store, game_id)
    runner.start()
    try:
        assert saving.wait(10)
        assert len(game.events) > before  # the action is done in memory, but not saved
        seen: list[int] = []
        reader = threading.Thread(target=lambda: seen.append(runner.read(lambda g: len(views.spectator(g)["events"]))))
        reader.start()
        reader.join(0.3)
        assert not seen  # the visitor waits for the save
        go_on.set()
        reader.join(10)
        assert seen and seen[0] <= len(Store(tmp_path / "g.db").load(game_id)[0].events)
    finally:
        go_on.set()
        runner.stop()


def test_the_server_reads_a_running_game_only_through_the_runner():
    import inspect

    from pactbreaker import server

    for name in ("_game_view", "_report"):
        source = inspect.getsource(getattr(server.Handler, name))
        assert "record.runner.read" in source and "views.view(record.game" not in source and "report_html(record.game" not in source


def test_a_save_can_be_read_while_another_program_writes_to_it(tmp_path):
    """Between reading the events and the boards the other program saved four more events: "damaged save"."""
    game = simulate._build_game(2, 5, 5, "mixed", {})
    writer = Store(tmp_path / "g.db")
    game_id = writer.create(game, game.dice, {})
    stop, trouble = threading.Event(), []

    def write():
        bots = [BOTS["greedy"](seed=s) for s in range(2)]
        while not stop.is_set() and game.state.phase != Phase.OVER:
            seat = game.awaiting()[0]["seat"]
            try:
                writer.append(game_id, game, game.act(seat, bots[seat].act(game, seat)))
            except Exception as exc:
                trouble.append(exc)
                return

    thread = threading.Thread(target=write)
    thread.start()
    reader, end = Store(tmp_path / "g.db"), time.monotonic() + 2
    try:
        while thread.is_alive() and time.monotonic() < end:
            reader.load(game_id)
            reader.export(game_id)
    finally:
        stop.set()
        thread.join(10)
    assert not trouble


def _with_pact(terms, attacker_next_to_partner=True):
    """A two- or three-player game in ATTACK in which the active seat has one active pact."""
    game = simulate._build_game(3, 2, 2, "mixed", {})
    while game.state.round < 1 or game.state.phase != Phase.REINFORCE:
        seat = game.awaiting()[0]["seat"]
        due = game.state.turn.armies_due
        game.act(seat, {"type": "place", "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})
    seat = game.state.turn.seat
    for t in game.state.owned(seat):
        game.state.armies[t] = 5
    partner = next(a["owner"] for a in game.attacks(seat))
    other = next(p.seat for p in game.state.players if p.seat not in (seat, partner))
    terms = {k: other if v == "other" else v for k, v in terms.items()}
    game.state.pacts.append(Pact(id=0, a=partner, b=seat, terms={"rounds": 2, "secret": True, "sweeteners": {}, **terms,
                                                                "stakes": {seat: 1, partner: 0}},
                                 signed_round=1, last_round=3))
    return game, seat, partner


def test_a_player_is_told_which_attacks_would_break_its_ceasefire():
    """Four of four betrayals in one marathon game were oversights: the attack list did not show whose land was a partner's."""
    from pactbreaker.llm.protocol import request

    game, seat, partner = _with_pact({"kind": "ceasefire"})
    game.state.phase = Phase.ATTACK
    attacks = views.facts(game, seat)["attacks"]
    assert {a["owner"] for a in attacks if a.get("under_your_ceasefire")} == {partner}
    assert all("under_your_ceasefire" not in a for a in attacks if a["owner"] != partner)
    text = request(views.view(game, seat), views.facts(game, seat), "attack", [])
    hit = ", ".join(map(str, sorted({a["to"] for a in attacks if a["owner"] == partner})))
    assert (f"agreed on a ceasefire: neither attacks the other until the end of round 3. It covers {hit}, which belong to seat "
            f"{partner}. You are free to keep your word or not: an attack there would break the pact, seat {partner} would get "
            "your stake of 1, and all players would see it.") in text
    third = next(p.seat for p in game.state.players if p.seat not in (seat, partner))
    assert "under_your_ceasefire" not in json.dumps(views.facts(game, third))  # secret: nobody else learns of it
    game.state.pacts[0].status = "ended"
    assert "agreed on a ceasefire" not in request(views.view(game, seat), views.facts(game, seat), "attack", [])


def test_a_player_is_reminded_of_its_other_pacts():
    from pactbreaker.llm.protocol import request

    game, seat, partner = _with_pact({"kind": "joint_target", "target": "other"})
    assert f"You agreed with seat {partner} on a joint target: a real try against seat" in request(
        views.view(game, seat), views.facts(game, seat), "turn", [])
    game, seat, partner = _with_pact({"kind": "shared_border", "max_armies": 2, "borders": []})
    game.state.pacts[0].terms["borders"] = [game.state.owned(seat)[0], game.state.owned(partner)[0]]
    text = request(views.view(game, seat), views.facts(game, seat), "move", [])
    assert f"holds at most 2 armies: {game.state.owned(seat)[0]}." in text


def test_the_move_question_lists_exactly_the_moves_the_engine_accepts():
    """The most common mistake of the marathon: moving armies that cannot leave."""
    import copy
    import re

    from pactbreaker.llm.protocol import request

    checked = 0
    for index in range(12):
        game = simulate._build_game(3, index, index, "mixed", {})
        bots = [BOTS["greedy"](seed=s) for s in range(3)]
        for _ in range(60):
            if game.state.phase == Phase.OVER:
                break
            seat = game.awaiting()[0]["seat"]
            if game.state.phase == Phase.MOVE:
                text = request(views.view(game, seat), views.facts(game, seat), "move", [])
                told = set()
                for givers, group in re.findall(r"Armies can leave (.*), and go to any other of these connected territories: (.*)\.", text):
                    for source, most in re.findall(r"(\d+) \(up to (\d+)\)", givers):
                        told |= {(int(source), int(t), int(most)) for t in group.split(", ") if t != source}
                assert bool(told) != ("No move is possible now" in text)
                own = game.state.owned(seat)
                for a in own:
                    for b in own:
                        most = game.state.free_armies(a)
                        if a == b or most < 1:
                            continue
                        try:
                            copy.deepcopy(game).act(seat, {"type": "move", "from": a, "to": b, "armies": most})
                            assert (a, b, most) in told
                        except RuleError:
                            assert (a, b, most) not in told
                        checked += 1
            game.act(seat, bots[seat].act(game, seat))
    assert checked > 100


@pytest.mark.parametrize("kind, answer, expected", [
    ("turn", {"placements": [{"territory": 0, "armies": 1}], "attacks": [{"from": 0, "to": 1}]}, ["place"]),
    ("talk", {"message": {"to": 1, "text": "Hi"}, "offer": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []}}, ["offer"]),
])
def test_more_answers_with_one_possible_meaning(kind, answer, expected):
    actions, _ = parse(json.dumps({"diary": "d", **answer}), kind)
    assert [a["type"] for a in actions] == expected
    assert kind == "turn" or actions[0]["text"] == "Hi"


def test_a_message_to_another_player_than_the_offer_is_still_refused():
    with pytest.raises(BadAnswer):
        parse(json.dumps({"diary": "d", "message": {"to": 2, "text": "Hi"},
                          "offer": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []}}), "talk")


def test_the_answer_question_shows_all_three_answers_and_the_right_payment():
    """The only example was "refuse", and a hint about "secret" went into the wrong place."""
    from pactbreaker.llm.protocol import request

    game = simulate._build_game(3, 2, 2, "mixed", {"start_armies": 4})
    while game.state.phase == Phase.PLACEMENT:
        seat = game.awaiting()[0]["seat"]
        game.act(seat, {"type": "place", "placements": [{"territory": game.state.owned(seat)[0], "armies": game.state.turn.armies_due}]})
    me = game.awaiting()[0]["seat"]
    other = next(p.seat for p in game.state.players if p.seat != me)
    game.act(me, {"type": "offer", "to": other, "sources": [], "terms": {
        "kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {me: 0, other: 2}, "sweeteners": {me: 0, other: 1}}})

    def ask():
        waiting = game.awaiting()[0]
        view, facts = {**views.view(game, other), "waiting": waiting}, {**views.facts(game, other), "waiting": waiting}
        return request(view, facts, "answer", [])

    text = ask()
    assert [w for w in ("refuse", "accept", "counter") if f'"answer": "{w}"' in text] == ["refuse", "accept", "counter"]
    line = next(x for x in text.splitlines() if x.startswith("or {") and '"accept"' in x)
    actions, _ = parse(line[3:line.rindex("}") + 1], "answer")
    armies = list(game.state.armies)
    for t in game.state.owned(other):
        game.state.armies[t] = 1
    assert "You cannot accept: you would have to pay 3, but your territories can spare only 0." in ask()
    game.state.armies = armies
    game.act(other, actions[0])  # the engine takes the shown answer as it is
    assert game.state.active_pacts(other)


def test_secret_next_to_the_terms_belongs_into_the_terms():
    answer = {"diary": "d", "id": 3, "answer": "counter", "sources": [], "terms": {"kind": "ceasefire", "rounds": 2}, "secret": True}
    assert parse(json.dumps(answer), "answer")[0][0]["terms"]["secret"] is True
    with pytest.raises(BadAnswer):  # two different answers to one question
        parse(json.dumps({**answer, "terms": {**answer["terms"], "secret": False}}), "answer")
    with pytest.raises(BadAnswer):  # accepting something else than was offered
        parse(json.dumps({"diary": "d", "id": 3, "answer": "accept", "sources": [], "secret": False}), "answer")


@pytest.mark.parametrize("sources", [[[23, 1]], [{"id": 23, "armies": 1}], [{"territory": 23, "armies": 1}]])
def test_payments_written_in_a_short_form_are_understood(sources):
    """Two players lost their say in a six-player game because of these."""
    answer = {"diary": "d", "id": 3, "answer": "accept", "sources": sources}
    assert parse(json.dumps(answer), "answer")[0][0]["sources"] == [{"territory": 23, "armies": 1}]


@pytest.mark.parametrize("sources", [[[23]], [[23, 1, 0]], [["23", 1]], [[23, 0]], [[23, 1], {"id": 23, "armies": 1}],
                                     [{"id": 23, "territory": 4, "armies": 1}]])
def test_unclear_payments_are_still_refused(sources):
    with pytest.raises(BadAnswer):
        parse(json.dumps({"diary": "d", "id": 3, "answer": "accept", "sources": sources}), "answer")


@pytest.mark.parametrize("extra", [{"move": {"from": 25, "to": 28, "armies": 1}}, {"attack": {"from": 1, "to": 2}}, {"move": None}])
def test_later_steps_in_a_placing_answer_do_not_spoil_it(extra):
    answer = {"diary": "d", "placements": [{"territory": 0, "armies": 1}], **extra}
    assert [a["type"] for a in parse(json.dumps(answer), "turn")[0]] == ["place"]
    with pytest.raises(BadAnswer):  # without placements it is no answer to this question
        parse(json.dumps({"diary": "d", **extra}), "turn")


def test_a_single_attack_without_a_list():
    attack = {"from": 1, "to": 2, "stop_when_armies_left": 1}
    assert parse(json.dumps({"diary": "d", "attack": attack}), "attack") == parse(json.dumps({"diary": "d", "attacks": [attack]}), "attack")
    with pytest.raises(BadAnswer):
        parse(json.dumps({"diary": "d", "attack": attack, "attacks": []}), "attack")
