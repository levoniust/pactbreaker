"""Attack review round 6: a second reader over what round 5 changed, the parts few have read
(fork, replace, world codes, extreme settings, the stream, tokens across games), long six-player
games with both plagues and pacts, and every way a secret could leave early.

Four subjects, every suspicion proved by running real code (or listed as an unproven suspicion
in ``docs/ATTACK-REVIEW-6.md``):

1. round 5's changes -- ``Runner._shown`` / ``status()`` without the lock, ``_wake``,
   ``pause(False)`` / ``stop()`` while a save is stuck, and ``parse()`` / ``_tail()`` /
   ``_strip_think()`` in ``llm/protocol.py``: is a good answer now refused?
2. the parts few have read -- ``server.py`` fork (messages, pacts, diaries, dice; what the copy
   reveals), replace of a player in every phase and while an offer or message waits for that
   player, world codes in and out, settings with extreme-but-allowed values, the event stream on
   late connect / reconnect / slow reader, and tokens of one game used on another.
3. long games -- six players, round limits, Black Death and Final Plague with pacts, stakes and
   reserved armies: total armies after every event, and every pact ending properly when a
   partner is knocked out mid-turn.
4. cheating -- every way to see a secret pact, reserved armies, private words, thoughts or the
   dice key before the end: through every server address, error text and stream.

Forced orderings use a ``threading.Event`` or a controlled sleep, never luck.
No single test runs for more than about three seconds.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time

import pytest

from pactbreaker import simulate, views
from pactbreaker.llm.protocol import parse
from pactbreaker.model import Phase, Settings
from pactbreaker.runner import Runner
from pactbreaker.server import GameServer
from pactbreaker.store import SaveError, Store


def _game(players: int = 2, seed: int = 1, **changes):
    return simulate._build_game(players, seed, 1, "mixed", changes)


def _bot_seats(names: str = "AB") -> list[dict]:
    return [{"kind": "bot", "name": n, "bot": "greedy"} for n in names]


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# server rig (the same shape tests/test_server_review.py uses)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Subject 1 -- round 5's changes
# ---------------------------------------------------------------------------

def test_a_thinking_wrapper_around_a_good_answer_is_not_refused():
    """``_strip_think`` matches the start tag by prefix (``<think`` matches ``<thinking``) but the
    end tag exactly (``</think>`` never matches ``</thinking>``). A model that wraps its answer in
    ``<thinking>...</thinking>`` -- a real reasoning-model output -- loses the whole answer and is
    refused, asked again, and falls back. A good answer must not be refused."""
    text = '<thinking>let me weigh the borders</thinking>{"diary": "d", "message": {"to": 1, "text": "hi"}}'
    actions, diary = parse(text, "talk")
    assert actions == [{"type": "message", "to": 1, "text": "hi"}]
    assert diary == "d"


def test_a_think_tag_inside_a_json_string_does_not_refuse_the_answer():
    """Same trap from the other side: ``_strip_think`` runs before the JSON is parsed, so a
    ``<think>`` written inside a diary or a message (talking about thinking) drops the rest of the
    answer. The string is data; a tag inside it is not a tag."""
    text = '{"diary": "I <think> about war", "message": {"to": 1, "text": "hi"}}'
    actions, diary = parse(text, "talk")
    assert actions == [{"type": "message", "to": 1, "text": "hi"}]
    assert diary == "I <think> about war"


def test_a_good_answer_is_not_refused_by_fences_quotes_or_brackets():
    """Round 5 made ``parse()`` refuse an answer when an unfinished tail quotes ``"diary"``. The
    surrounding text a model writes around a good answer must never trip that: code fences, JSON
    quoted after the answer, brackets and quotes in prose."""
    good = '{"diary": "d", "placements": [{"territory": 0, "armies": 3}]}'
    # a code fence around it
    fenced = "```json\n" + good + "\n```"
    assert parse(fenced, "placement")[0] == [{"type": "place", "placements": [{"territory": 0, "armies": 3}]}]
    # JSON quoted after the answer (the format reminder a model sometimes repeats)
    quoted = good + ' — the format is {"diary": str, "placements": list}'
    assert parse(quoted, "placement")[0] == [{"type": "place", "placements": [{"territory": 0, "armies": 3}]}]
    # brackets and quotes in prose after the answer, none of them quoting "diary"
    prose = good + " I will {attack} carefully, and [1] then \"end\" the turn"
    assert parse(prose, "placement")[0] == [{"type": "place", "placements": [{"territory": 0, "armies": 3}]}]
    # an incomplete second object without a diary key: the complete answer still counts
    half = good + ' {"placements": [{"territory": 1'
    assert parse(half, "placement")[0] == [{"type": "place", "placements": [{"territory": 0, "armies": 3}]}]


def test_pause_off_returns_promptly_while_a_save_is_stuck(tmp_path):
    """Round 5's ``_wake`` takes the lock with a timeout so a stuck save cannot make ``stop()`` or
    ``pause(False)`` wait for it. ``pause(False)`` must return within about STOP_JOIN_SECONDS while
    a save is stuck, and the game must go on afterwards (the save holder wakes the waiters itself)."""

    class StuckStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.entered = threading.Event()
            self.stuck = threading.Event()

        def append(self, *args, **kwargs):
            self.entered.set()
            self.stuck.wait(10)  # stand-in for a locked file or a full disk
            return super().append(*args, **kwargs)

    store = StuckStore(tmp_path / "g.db")
    game = _game()
    game_id = store.create(game, game.dice, {})
    runner = Runner(game, _bot_seats(), store, game_id, publish=None, sleep=time.sleep)
    runner.start()
    try:
        assert store.entered.wait(5), "the runner never reached a save"
        done = threading.Event()

        def press_resume():
            runner.pause(False)
            done.set()

        threading.Thread(target=press_resume, daemon=True).start()
        returned = done.wait(2.5)  # desired: about STOP_JOIN_SECONDS, never the stuck save
        assert returned, "pause(False) waited for the stuck save"
        store.stuck.set()  # let the save finish
        runner.stop()  # the game goes on and then stops cleanly
        assert _wait_until(lambda: runner._thread is None or not runner._thread.is_alive(), 5.0)
    finally:
        store.stuck.set()
        runner.stop()


def test_status_reads_the_last_shown_state_without_the_lock(tmp_path):
    """Round 5's fix: ``status()`` reads ``_shown`` (replaced as a whole) and the pause flags, never
    the lock a stuck save holds. It must answer promptly while a save is stuck."""

    class StuckStore(Store):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.entered = threading.Event()
            self.stuck = threading.Event()

        def append(self, *args, **kwargs):
            self.entered.set()
            self.stuck.wait(10)
            return super().append(*args, **kwargs)

    store = StuckStore(tmp_path / "g.db")
    game = _game()
    game_id = store.create(game, game.dice, {})
    runner = Runner(game, _bot_seats(), store, game_id, publish=None, sleep=time.sleep)
    runner.start()
    try:
        assert store.entered.wait(5)
        done = threading.Event()
        seen = {}

        def ask_status():
            seen.update(runner.status())
            done.set()

        threading.Thread(target=ask_status, daemon=True).start()
        assert done.wait(2.0), "status() waited for the stuck save"
        assert seen.get("state") in ("running", "waiting", "pausing", "paused")
        store.stuck.set()
        runner.stop()
        _wait_until(lambda: runner._thread is None or not runner._thread.is_alive(), 5.0)
    finally:
        store.stuck.set()
        runner.stop()

# ---------------------------------------------------------------------------
# Subject 2 -- the parts few have read: fork, replace, world codes, the stream, tokens
# ---------------------------------------------------------------------------

def test_a_world_code_the_server_produced_can_be_used_again(server):
    """``generate(settings, None)`` encodes the game's settings and seed into ``world.code`` and the
    store keeps it in meta; a seat reads it back in the view. For extreme-but-allowed settings that
    code is longer than 200 characters, and ``_opt_str(body, "world_code", maximum=200)`` refuses it
    -- the server's own output does not fit the server's own input. A created game must be
    reproducible from its own code."""
    client, _httpd, admin = server
    extreme = {"players": 6, "territories": 60, "regions": 6, "start_armies": 50, "start_pool": 20,
               "escalation_start": 1000, "escalation_every": 100, "escalation_amount": 100,
               "message_length": 5000, "plague_first": 1000, "plague_growth": 10,
               "final_plague_round": 1000, "win_mode": "round_limit", "round_limit": 1000}
    seats = [{"kind": "bot", "name": f"B{i}", "bot": "greedy"} for i in range(6)]
    status, game, _ = client.req("POST", "/api/games", {"settings": extreme, "seats": seats}, token=admin)
    assert status == 201, game
    _status, body, _ = client.req("GET", f"/api/games/{game['id']}", token=game["host_token"])
    code = body["world"]["code"]
    assert len(code) > 200, "the settings are not extreme enough to produce a long code"
    status, refuted, _ = client.req("POST", "/api/games",
                                    {"settings": extreme, "seats": seats, "world_code": code}, token=admin)
    assert status == 201, refuted  # desired: the server's own code is accepted again


def test_world_code_round_trip_and_garbage_is_a_clean_error():
    """encode/decode round-trip the settings and the seed; a garbage code is a clean ValueError,
    never a crash or a leak."""
    from pactbreaker.worldgen import decode, encode

    settings = Settings(players=5, territories=30, regions=4, message_length=123, win_mode="domination")
    code = encode(settings, 42)
    back, seed = decode(code)
    assert back == settings and seed == 42
    for garbage in ("", "PB2.x", "PB1.!!!!", "PB1.", code[:-4] + "####", code + "trailing"):
        with pytest.raises(ValueError):
            decode(garbage)


def test_a_game_can_be_created_from_its_own_code_when_it_fits(server):
    """The positive side: a code that fits the 200-character limit is accepted and gives the same
    map (same settings, same seed)."""
    client, _httpd, admin = server
    settings = {"players": 2, "territories": 12, "regions": 3}
    seats = BOT_BOT
    _status, first, _ = client.req("POST", "/api/games", {"settings": settings, "seats": seats}, token=admin)
    assert first["id"]
    _status, body, _ = client.req("GET", f"/api/games/{first['id']}", token=first["host_token"])
    code = body["world"]["code"]
    assert len(code) <= 200
    status, second, _ = client.req("POST", "/api/games",
                                   {"settings": settings, "seats": seats, "world_code": code}, token=admin)
    assert status == 201, second
    _status, view2, _ = client.req("GET", f"/api/games/{second['id']}", token=second["host_token"])
    assert view2["world"] == body["world"]  # the same map comes back


def _play_until_events(httpd, game_id, count, timeout=5.0):
    """Wait until the runner has stored at least `count` events for the game."""
    record = httpd.find(game_id)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if record is not None and len(record.game.events) >= count:
            return True
        time.sleep(0.02)
    return False


def test_fork_copies_state_pacts_and_thoughts_and_leaves_the_source_alone(tmp_path):
    """A fork copies the whole state faithfully (a signed secret pact with its stake survives, a
    message-free board is unchanged), gives the copy one dice_changed event carrying only the
    fingerprint, fresh dice and counted False, carries the thoughts along, and leaves the source
    untouched. The copy's one event reveals no pact, no private words, no reserved armies."""
    from pactbreaker import pacts
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.model import Settings
    from pactbreaker.worldmap import small_map

    store = Store(tmp_path / "g.db")
    settings = Settings(players=3, territories=12, regions=3, pacts=True, secret_pacts=True,
                        stakes=True, sweeteners=True)
    world = small_map()
    dice = SecretDice(bytes(range(32)))
    game = Game.new(settings, world, dice, ["A", "B", "C"])
    # sign a secret ceasefire between seat 0 and seat 1 with a one-army stake from seat 0
    owned0 = [t for t in game.state.owned(0) if game.state.armies[t] >= 2]
    stake_tid = owned0[0]
    emitted = []
    pacts.sign(game.state, 0, 1,
               {"kind": "ceasefire", "rounds": 2, "secret": True,
                "stakes": {"0": 1}, "sweeteners": {}},
               [{"territory": stake_tid, "armies": 1}], [],
               lambda type_, data, visible_to: emitted.append((type_, data, visible_to)))
    assert game.state.pacts and game.state.pacts[0].status == "active"
    game_id = store.create(game, dice, {"seats": [], "open_minds": False})
    store.add_thoughts(game_id, [{"no": 1, "seat": 0, "turn_no": 0, "kind": "diary", "text": "secret plan"}])

    src_events_before = len(store.load(game_id)[0].events)
    new_id = store.fork(game_id, len(game.events))
    fork_game, fork_meta = store.load(new_id)
    src_game, _src_meta = store.load(game_id)

    # the copy: one dice_changed event that carries only the fingerprint, fresh dice, counted False
    assert len(fork_game.events) == 1
    assert fork_game.events[0]["type"] == "dice_changed"
    assert set(fork_game.events[0]["data"]) == {"fingerprint"}  # no pact, no words, no armies
    assert fork_game.dice.fingerprint() != dice.fingerprint()
    assert fork_meta["counted"] is False
    # the whole state came across: the signed secret pact with its stake, unchanged
    assert fork_game.state.to_dict() == src_game.state.to_dict()
    assert fork_game.state.pacts[0].status == "active"
    assert fork_game.state.pacts[0].terms["secret"] is True
    assert fork_game.state.pacts[0].stakes[0][0][0] == stake_tid
    # the source is untouched: same events, same dice, pact still there
    assert src_events_before == len(src_game.events)
    assert src_game.dice.fingerprint() == dice.fingerprint()
    assert src_game.state.pacts[0].status == "active"
    # the diary thought was carried along (re-stamped to the copy's one event)
    assert store.thoughts(new_id)[0]["text"] == "secret plan"

    # what the copy reveals: each seat sees exactly what it saw in the source (the state came across
    # whole), and the secret pact stays hidden from the seat that is not a party
    from pactbreaker import views
    for seat in (0, 1, 2):
        fork_view = views.view(fork_game, seat)
        src_view = views.view(src_game, seat)
        for key in ("territories", "players", "turn", "phase", "round", "order"):
            assert fork_view[key] == src_view[key], f"seat {seat} sees a different {key} in the copy"
    # the two parties see the secret pact; the third seat does not (in the copy, as in the source)
    assert any(p["terms"]["secret"] for p in views.view(fork_game, 0)["pacts"])
    assert any(p["terms"]["secret"] for p in views.view(fork_game, 1)["pacts"])
    assert views.view(fork_game, 2)["pacts"] == []
    # and the copy's own event carries no secret: a bare dice_changed fingerprint, visible to all
    copy_events = views.view(fork_game, 2)["events"]
    assert len(copy_events) == 1 and copy_events[0]["type"] == "dice_changed"
    assert set(copy_events[0]["data"]) == {"fingerprint"}


def test_fork_at_the_newest_point_and_beyond_the_chain(server):
    """The newest point always has a snapshot (the runner saves after every batch), so a fork there
    works; a point beyond the chain is a clean 400 (no snapshot), never a crash."""
    client, httpd, admin = server
    game = make_game(client, admin, BOT_BOT)  # both bots: the game moves on its own
    gid = game["id"]
    assert _play_until_events(httpd, gid, 3), "the game did not move"
    record = httpd.find(gid)
    newest = len(record.game.events)
    status, forked, _ = client.req("POST", f"/api/games/{gid}/fork",
                                   {"event_no": newest}, token=game["host_token"])
    assert status == 201, forked
    assert forked["id"] != gid
    assert forked["host_token"] != game["host_token"]  # new tokens
    copy_record = httpd.find(forked["id"])
    assert copy_record is not None and copy_record is not record
    status, refused, _ = client.req("POST", f"/api/games/{gid}/fork",
                                    {"event_no": newest + 50}, token=game["host_token"])
    assert status == 400, refused  # beyond the chain: a clean refusal


def test_fork_at_a_point_without_a_snapshot_is_a_clean_error(tmp_path):
    """A game created with opening events has its first snapshot at that event, not at 0; a fork at
    a point with no snapshot is a SaveError (no_snapshot), which the server turns into a clean 400."""
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.model import Settings
    from pactbreaker.worldmap import small_map

    store = Store(tmp_path / "g.db")
    game = Game.new(Settings(players=2, territories=12, regions=3), small_map(),
                    SecretDice(bytes(range(32))), ["A", "B"])
    game_id = store.create(game, game.dice, {})
    opening = len(game.events)
    with pytest.raises(SaveError) as excinfo:
        store.fork(game_id, opening - 1)  # one before the first snapshot
    assert excinfo.value.code == "no_snapshot"
    # the first snapshot point itself works
    new_id = store.fork(game_id, opening)
    assert new_id != game_id


# ---------------------------------------------------------------------------
# Subject 2 (cont.) -- replace, extreme settings, tokens across games, the stream
# ---------------------------------------------------------------------------

def test_replace_with_a_bad_spec_changes_nothing(server):
    """A refused replace (unknown bot, a person spec, a too-long name) leaves the game exactly as it
    was: the old seat token still works and the seat is unchanged. Only a valid LLM/bot spec takes."""
    client, _httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    gid, token = game["id"], game["seat_tokens"]["0"]
    for bad in ({"kind": "bot", "name": "X", "bot": "not-a-bot"},
                {"kind": "person", "name": "X"},
                {"kind": "bot", "name": "n" * 101, "bot": "greedy"},
                {"kind": "llm", "name": "X", "model_id": "no-such-model"}):
        status, body, _ = client.req("POST", f"/api/games/{gid}/replace",
                                     {"seat": 0, "spec": bad}, token=game["host_token"])
        assert status == 400, body
    # the refused replaces changed nothing: the old token still reads the game
    status, _view, _ = client.req("GET", f"/api/games/{gid}", token=token)
    assert status == 200
    # a valid bot spec does take the seat, and the old person token then dies
    status, body, _ = client.req("POST", f"/api/games/{gid}/replace",
                                 {"seat": 0, "spec": {"kind": "bot", "name": "X", "bot": "greedy"}},
                                 token=game["host_token"])
    assert status == 200, body
    assert body["counted"] is False
    status, _body, _ = client.req("GET", f"/api/games/{gid}", token=token)
    assert status == 403  # the old person's token is gone with the replace


def test_replace_during_the_first_phase(server):
    """The game opens in PLACEMENT; replacing a person seat there must work like any other phase:
    200, the old token dead, counted False, and the game goes on with the new bot."""
    client, httpd, admin = server
    game = make_game(client, admin, PERSON_BOT)
    gid = game["id"]
    record = httpd.find(gid)
    assert record.game.state.phase == Phase.PLACEMENT
    status, body, _ = client.req("POST", f"/api/games/{gid}/replace",
                                 {"seat": 0, "spec": {"kind": "bot", "name": "X", "bot": "greedy"}},
                                 token=game["host_token"])
    assert status == 200, body
    status, _b, _ = client.req("GET", f"/api/games/{gid}", token=game["seat_tokens"]["0"])
    assert status == 403
    # both seats are now bots: the game moves on its own
    assert _play_until_events(httpd, gid, 3), "the replaced game did not move"


def test_replace_while_an_offer_waits_for_that_seat(tmp_path):
    """Replace the recipient of a pending offer: the offer is not orphaned (it stays open for the
    seat), and the game goes on without a crash. The new player does not inherit the old diary."""
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.model import Phase, Settings
    from pactbreaker.worldmap import small_map

    store = Store(tmp_path / "g.db")
    settings = Settings(players=2, territories=12, regions=3, pacts=True)
    game = Game.new(settings, small_map(), SecretDice(bytes(range(32))), ["A", "B"])
    gid = store.create(game, game.dice, {"seats": [], "open_minds": False})
    # place by hand (no runner yet, so no race): every seat puts its whole due on one territory
    guard = 0
    while game.state.phase == Phase.PLACEMENT and guard < 50:
        seat = game.state.turn.seat
        due = game.state.turn.armies_due
        tid = game.state.owned(seat)[0]
        game.act(seat, {"type": "place", "placements": [{"territory": tid, "armies": due}]})
        guard += 1
    assert game.state.phase == Phase.REINFORCE, game.state.phase
    active = game.state.turn.seat
    other = 1 - active
    game.act(active, {"type": "offer", "to": other,
                      "terms": {"kind": "ceasefire", "rounds": 2},
                      "sources": [], "text": "truce?"})
    assert game.state.turn.open, "the offer did not open talk"
    # a runner on this game replaces the recipient while the offer waits for them
    runner = Runner(game, _bot_seats("AB"), store, gid, publish=None, sleep=time.sleep)
    runner.replace(other, {"kind": "bot", "name": "New", "bot": "greedy"})
    assert game.state.turn.open, "the pending offer was orphaned by the replace"
    # the diary of the replaced seat is reset (the new player does not inherit it)
    assert any(t["kind"] == "replaced" and t["seat"] == other for t in runner.thoughts)
    # the game goes on: start and stop without a crash
    runner.start()
    time.sleep(0.3)
    runner.stop()
    assert not _wait_until(lambda: runner._thread.is_alive(), 0.2)


def test_extreme_but_allowed_settings_create_and_move(server):
    """The extremes of every range at once -- 6 players, 60 territories, 5000-char messages,
    plague_growth 10, round_limit 1000 -- must still create a game and let the bots move."""
    client, httpd, admin = server
    extreme = {"players": 6, "territories": 60, "regions": 6, "start_armies": 50, "start_pool": 20,
               "late_bonus": 20, "duel_handicap": 20, "min_reinforcement": 50, "territory_divisor": 60,
               "escalation_start": 1000, "escalation_every": 100, "escalation_amount": 100,
               "attack_dice": 3, "defend_dice": 2, "messages_per_turn": 50, "public_messages_per_turn": 50,
               "message_length": 5000, "offers_per_pact": 20, "max_stake": 1000,
               "black_death": True, "idle_turns": 20, "plague_first": 1000, "plague_growth": 10,
               "final_plague_round": 1000, "win_mode": "round_limit", "round_limit": 1000}
    seats = [{"kind": "bot", "name": f"B{i}", "bot": "greedy"} for i in range(6)]
    status, game, body = client.req("POST", "/api/games", {"settings": extreme, "seats": seats}, token=admin)
    assert status == 201, body
    assert _play_until_events(httpd, game["id"], 3), "the extreme game did not move"


def test_a_token_of_one_game_does_not_work_on_another(server):
    """Every game has its own tokens: a seat token of game A used on game B (view, act, host calls,
    stream) is refused 403, and so is a host token of A on B. No token crosses games."""
    client, _httpd, admin = server
    game_a = make_game(client, admin, PERSON_BOT)
    game_b = make_game(client, admin, PERSON_BOT)
    a_seat, a_host = game_a["seat_tokens"]["0"], game_a["host_token"]
    b_id = game_b["id"]
    for method, path, body, token in (
            ("GET", f"/api/games/{b_id}", None, a_seat),
            ("GET", f"/api/games/{b_id}", None, a_host),
            ("POST", f"/api/games/{b_id}/act", {"action": {"type": "end_turn"}, "number": 0}, a_seat),
            ("POST", f"/api/games/{b_id}/pause", None, a_host),
            ("POST", f"/api/games/{b_id}/fork", {"event_no": 0}, a_host),
            ("POST", f"/api/games/{b_id}/replace", {"seat": 0, "spec": {"kind": "bot", "name": "X", "bot": "greedy"}}, a_host),
    ):
        status, _body, _ = client.req(method, path, body, token=token)
        assert status == 403, (method, path, status)
    # and the stream of B refuses A's tokens too
    status, _read, _close = _sse(client.port, f"/api/games/{b_id}/live?after=0", token=a_seat)
    assert status == 403  # a seat token of another game is no access to this stream


def _sse(port: int, path: str, token=None, timeout=5.0):
    """Open a raw SSE connection and return (status, read_records_fn, close_fn)."""
    import socket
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
    sock.settimeout(0.3)  # short: recv must not block past a read's rtimeout when the stream is quiet
    state = {"buf": rest}

    def read(count=1, rtimeout=5.0):
        import select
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
            select.select([sock], [], [], 0.2)
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("server closed the stream")
            state["buf"] += chunk
        state["ready"] = out[count:]  # records that came in the same piece belong to the next read
        return out[:count]

    def close():
        try:
            sock.close()
        except OSError:
            pass

    return status, read, close


def _drain_events(read, first, limit=40):
    """Read one record at a time until a short quiet, returning the event numbers seen (and whether
    anything but the first record arrived)."""
    nos = []
    other = 0
    while len(nos) + other < limit:
        try:
            rec = read(1, rtimeout=0.4)[0]
        except TimeoutError:
            break
        if rec["kind"] == "event":
            nos.append(rec["data"]["no"])
        else:
            other += 1
    return nos, other


def test_a_late_connect_replays_the_events_and_a_reconnect_does_not_double_them(server):
    """The stream on a late connect replays the saved events from the hub buffer in order; a
    reconnect with after=N sends nothing at or before N (watermark vs buffer: no miss, no double)."""
    client, httpd, admin = server
    port = client.port
    game = make_game(client, admin, BOT_BOT)
    gid = game["id"]
    record = httpd.find(gid)
    # pause at once: the bots race, so pause before the game can finish, then wait for the publish
    # watermark to cover every saved event before connecting
    client.req("POST", f"/api/games/{gid}/pause", token=game["host_token"])
    assert _wait_until(lambda: record.runner.status()["state"] == "paused", 5.0)
    assert _wait_until(lambda: record.hub.last_event_no >= len(record.game.events), 5.0)
    newest = len(record.game.events)
    assert newest >= 1, "no events to replay"
    # a late connect: the status record first, then the buffered events, in order and unique
    status, read, close = _sse(port, f"/api/games/{gid}/live", token=game["host_token"])
    assert status == 200
    try:
        assert read(1)[0]["kind"] == "status"
        nos, _other = _drain_events(read, None)
        assert nos, "the late connect replayed no events"
        assert nos == sorted(nos), "the replay is out of order"
        assert len(nos) == len(set(nos)), "the replay sent an event twice"
        assert all(1 <= no <= newest for no in nos), "the replay left the saved range"
    finally:
        close()
    # reconnect with after = the newest event number: nothing at or before it is sent again
    status, read, close = _sse(port, f"/api/games/{gid}/live?after={newest}", token=game["host_token"])
    assert status == 200
    try:
        assert read(1)[0]["kind"] == "status"
        nos, _other = _drain_events(read, None)
        assert nos == [], "the reconnect doubled an event at or before the cursor"
    finally:
        close()


# ---------------------------------------------------------------------------
# Subject 3 -- long 6-player games: Black Death + Final Plague with pacts, stakes and reserved
# armies; army conservation is checked after every action by simulate.play, and at the end no
# eliminated player may still hold an active pact.
# ---------------------------------------------------------------------------

def test_six_player_plague_game_with_pacts_finishes_and_holds_every_invariant():
    """A 6-player game with Black Death, a Final Plague, pacts, stakes and sweeteners, won on the
    round limit: simulate.play checks army conservation and owner changes after every action, and
    the game must finish. At the end, no dead player still holds an active pact (every pact of an
    eliminated party was voided when they went), and the game really saw the plague."""
    from pactbreaker.bots import BOTS

    changes = {"pacts": True, "stakes": True, "sweeteners": True,
               "black_death": True, "plague_first": 2, "plague_growth": 2, "idle_turns": 1,
               "final_plague_round": 6, "win_mode": "round_limit", "round_limit": 8}
    game = simulate._build_game(6, 7, 1, "mixed", changes)
    names = ["traitor", "faker", "greedy", "opportunist", "pacifist", "random"]
    bots = {seat: BOTS[names[seat]](seed=7 + seat) for seat in range(6)}
    result = simulate.play(game, bots, max_actions=15000)  # invariants checked inside, every action
    assert result["over"] and result["phase"] == "over"

    types = {event["type"] for event in game.events}
    assert "black_death" in types, f"Black Death never struck an idle player: {sorted(types)}"
    assert "final_plague" in types, f"the Final Plague never came: {sorted(types)}"

    # no eliminated player still holds an active pact
    dead = [player.seat for player in game.state.players if not player.alive]
    for pact in game.state.pacts:
        if pact.status != "active":
            continue
        for seat in (pact.a, pact.b):
            assert seat not in dead, f"pact {pact.id} is active with eliminated seat {seat}"


# ---------------------------------------------------------------------------
# Subject 4 -- a secret never leaves its seats: the stream replay (round-5/6 code) filters a
# secret event by visible_to, so a non-party seat and the watching host (minds closed) never see it
# while the two parties do. (test_server.py covers the view/export/error-text leaks; this is the
# replay path on a game with a person seat, which that suite does not fork or stream-with-secrets.)
# ---------------------------------------------------------------------------

def test_the_stream_replay_hides_a_secret_event_from_everyone_but_its_parties(server):
    client, httpd, admin = server
    port = client.port
    seats = [{"kind": "person", "name": "P0"},
             {"kind": "person", "name": "P1"},
             {"kind": "person", "name": "P2"}]
    game = make_game(client, admin, seats)
    gid = game["id"]
    record = httpd.find(gid)
    # seat 0 is a person, so the game sits waiting for them: stable, no runner action to race the
    # injection. Wait only for the opening events to be published so the replay watermark covers them.
    assert _wait_until(lambda: record.hub.last_event_no >= len(record.game.events), 5.0)

    # a secret pact event between seat 0 and seat 1, published so the replay watermark covers it
    marker = "MKSECRET6-stream"
    secret = {"no": len(record.game.events) + 1, "type": "pact_signed", "seat": 0,
              "visible_to": [0, 1], "pact_id": 1, "text": marker}
    record.game.events.append(secret)
    record.hub.publish("event", secret)

    def blob(token):
        # read the raw stream and search the whole output for the marker
        status, read, close = _sse(port, f"/api/games/{gid}/live", token=token)
        assert status == 200
        try:
            read(1)  # status
            out = []
            while True:
                try:
                    out.append(read(1, rtimeout=0.2))
                except TimeoutError:
                    break
            return json.dumps(out)
        finally:
            close()

    # the two parties see it; seat 2 (a non-party) and the watching host (minds closed) do not
    assert marker in blob(game["seat_tokens"]["0"])
    assert marker in blob(game["seat_tokens"]["1"])
    assert marker not in blob(game["seat_tokens"]["2"])
    assert marker not in blob(game["host_token"])


@pytest.mark.parametrize("text, left", [
    ('a <think>x</think> b', 'a  b'), ('<THINKING>x</Thinking>b', 'b'), ('a <think>never closed {"diary": 1}', 'a '),
    ('He said "hm <think>x</think> b', 'He said "hm  b'),  # one quote in the words around it hides nothing
    ('{"d": "a \\" <think> b"}', '{"d": "a \\" <think> b"}'), ('{"d": 1, <think>"x"</think> "e": 2}', '{"d": 1,  "e": 2}'),
    ('<thinker> stays', '<thinker> stays')])
def test_only_real_think_tags_are_removed(text, left):
    from pactbreaker.llm.protocol import _strip_think

    assert _strip_think(text) == left
