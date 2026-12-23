"""Attack review round 5: a second reader over what round 4 changed, the LLM
protocol, the lenient places in ``parse()``, and the player-facing rules text.

Four subjects, every suspicion proved by running real code (or listed as an
unproven suspicion in ``docs/ATTACK-REVIEW-5.md``):

1. fresh eyes on round 4's changes -- ``Runner._commit`` /
   ``_retry_after_save_failure`` / ``stop()``, ``GameRecord.switch`` and the
   lock order in ``server.py``, ``Hub.publish`` / ``Hub.catch_up``: deadlocks,
   silently stopped games, duplicated or missing events, double-counted
   budget/time limits, endless retries that hide a permanent error.
2. the questions in ``llm/protocol.py`` (``_own_numbers``,
   ``_possible_moves``, ``_pact_duties``, ``_answer_shapes``, kind ``talk``,
   ``views._marked``) checked number-by-number and promise-by-promise against
   what the engine really does, over many random games across every settings
   combination, and checked for leaks of secret pacts or foreign numbers.
3. the lenient places in ``parse()`` that could read a wrong or half-finished
   answer as something not meant.
4. ``docs/HOW-TO-PLAY.md`` checked number-by-number against the real rules
   (the combat tables are pinned by ``tests/test_attack_review_5.py`` and the
   rest verified by reading in the review).

Forced orderings use a ``threading.Event`` or a controlled sleep, never luck.
No single test runs for more than about three seconds.
"""
from __future__ import annotations

import threading
import time

import pytest

from pactbreaker import simulate, views
from pactbreaker.llm import protocol
from pactbreaker.llm.protocol import parse
from pactbreaker.model import Pact
from pactbreaker.runner import Runner
from pactbreaker.server import GameRecord, Handler, Hub
from pactbreaker.store import Store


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


class _FakeServer:
    def __init__(self, store):
        self.store = store
        self.book = None  # bot seats need no model
        self.log_lines: list[str] = []
        self.lock = threading.RLock()


class _FakeHandler:
    """The real host handlers, bound to a stand-in that records the JSON answer."""

    def __init__(self, server):
        self.server = server
        self.responses: list[tuple[int, dict]] = []

    def _json(self, code, obj):
        self.responses.append((code, obj))

    _host_stop = Handler._host_stop
    _host_continue = Handler._host_continue
    _resolve_models = Handler._resolve_models
    _publish_hook = Handler._publish_hook
    _record_if_over = Handler._record_if_over


# ---------------------------------------------------------------------------
# Subject 1 -- round 4's changes, with fresh eyes
# ---------------------------------------------------------------------------


def test_host_stop_response_returns_promptly_while_a_save_is_stuck(tmp_path):
    """Round 4 made ``Runner.stop()`` return within about STOP_JOIN_SECONDS even while a save is
    stuck. But the host handler then answers ``{"status": record.status()}``, and ``status()`` takes
    the runner lock the stuck save holds. So the stop response stalls for the whole stuck save (and
    holds ``record.switch`` the whole time) -- exactly what ``minds_open()`` avoids by reading the
    phase without the lock: "one stuck save must not stall every request"."""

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
    seats = _bot_seats()
    runner = Runner(game, seats, store, game_id, publish=None, sleep=time.sleep)
    record = GameRecord(id=game_id, game=game, runner=runner, host_token="host",
                        seat_tokens={}, seats=seats, open_minds=False)
    handler = _FakeHandler(_FakeServer(store))
    runner.start()
    try:
        assert store.entered.wait(5), "the runner never reached a save"
        done = threading.Event()

        def press_stop():
            handler._host_stop(record)
            done.set()

        threading.Thread(target=press_stop, daemon=True).start()
        # stop() returns within about STOP_JOIN_SECONDS, then the handler calls status(), which
        # blocks on the runner lock the stuck save holds: the answer does not come back promptly.
        returned = done.wait(2.0)  # desired: the answer comes back even while the save is stuck
        switch_held = record.switch.locked()
        store.stuck.set()  # let the save finish so the thread unwinds
        done.wait(5.0)
        assert returned, (
            f"the stop handler stalled on record.status() while the save was stuck (record.switch "
            f"held={switch_held}): a stuck save stalls every host request, against round 4's prompt stop"
        )
    finally:
        store.stuck.set()
        runner.stop()


def test_hub_dedups_a_late_save_and_catch_up_replays_only_the_gap():
    """``Hub.publish`` drops an event whose number is not past the watermark, so a stopped runner
    that reports a late save after the game was reloaded cannot double it; ``catch_up`` replays only
    ``events[last_event_no:]``. Neither duplicates nor misses an event."""
    hub = Hub()
    conn = hub.add()
    events = [{"no": i, "type": "x"} for i in range(1, 6)]
    for e in events:
        hub.publish("event", e)
    for e in events:  # a late save from the old runner: every number is already past the watermark
        hub.publish("event", e)
    hub.catch_up(events)  # watermark is 5, so nothing new is replayed
    hub.catch_up(events + [{"no": 6, "type": "y"}])  # the gap: only event 6 is new
    nos = []
    while not conn.queue.empty():
        rec = conn.queue.get_nowait()
        if rec is not None and rec.get("kind") == "event":
            nos.append(rec["data"]["no"])
    assert nos == [1, 2, 3, 4, 5, 6], f"the stream duplicated or missed an event: {nos}"


# ---------------------------------------------------------------------------
# Subject 2 -- the protocol's numbers and promises vs the engine, and leaks
# ---------------------------------------------------------------------------


def test_view_filters_and_own_numbers_hold_across_random_games():
    """Many random games over every settings combination (players 2-6, pacts / stakes / sweeteners /
    secret pacts on and off, messages 0 / 2-6, Black Death on and off): for every seat the view hides
    a foreign reserve and a reserved army on land the seat does not own, a secret pact never reaches a
    third party, stakes and sweeteners stay with the parties, and ``facts`` carries only the seat's own
    reserve and its own armies due."""
    import random

    rng = random.Random(20261223)
    checked = 0
    for i in range(100):
        players = rng.randint(2, 6)
        changes = {
            "territories": players * 4,
            "pacts": rng.choice([True, False]),
            "stakes": rng.choice([True, False]),
            "sweeteners": rng.choice([True, False]),
            "secret_pacts": rng.choice([True, False]),
            "messages_per_turn": rng.choice([0, 2, 6]),
            "public_messages_per_turn": rng.choice([0, 1, 2]),
            "black_death": rng.choice([True, False]),
        }
        try:
            game = _game(players, rng.randint(1, 1_000_000), **changes)
        except Exception:
            continue  # a settings/map combination worldgen will not build: not what is under test
        state = game.state
        for seat in range(players):
            view = views.view(game, seat)
            facts = views.facts(game, seat)
            for p in view["players"]:
                if p["seat"] != seat:
                    assert "reserve" not in p, f"seat {seat} saw seat {p['seat']}'s reserve"
            for t in view["territories"]:
                if t["owner"] != seat:
                    assert "reserved" not in t, f"seat {seat} saw a reserved army on territory {t['id']}"
                else:
                    assert "reserved" in t, f"seat {seat} did not see its own reserved army on {t['id']}"
            assert facts["reserve"] == state.players[seat].reserve
            active = state.turn.seat == seat
            assert facts["armies_due"] == (state.turn.armies_due if active else 0), \
                "armies_due leaked to a seat that is not active"
            for pact in state.pacts:
                shown = [p for p in view["pacts"] if p["id"] == pact.id]
                party = seat in (pact.a, pact.b)
                if pact.terms.get("secret") and not party:
                    assert not shown, f"a secret pact leaked to third party {seat}"
                for entry in shown:
                    if not party:
                        assert "stakes" not in entry and "sweeteners" not in entry, \
                            f"stakes leaked to non-party {seat}"
        checked += 1
    assert checked >= 40, f"only {checked} random games could be built"


def test_secret_pact_and_reserved_armies_stay_with_the_parties():
    """A secret pact between seats 0 and 1: a third party (seat 2) sees neither the pact nor the
    stakes nor the reserved army on the staked territory; a party sees the pact with its stakes, and
    the owner sees the reserved army."""
    game = _game(3, 7, territories=12, pacts=True, secret_pacts=True, stakes=True)
    state = game.state
    state.owner[0] = 0
    state.armies[0] = 3
    state.pacts.append(Pact(id=1, a=0, b=1,
                            terms={"kind": "ceasefire", "rounds": 2, "secret": True},
                            signed_round=1, last_round=2, stakes={0: [[0, 1]]}, sweeteners={}))
    third = views.view(game, 2)
    party = views.view(game, 0)
    assert all(p["id"] != 1 for p in third["pacts"]), "a secret pact leaked to a third party"
    mine = next(p for p in party["pacts"] if p["id"] == 1)
    assert mine.get("stakes") == {0: [[0, 1]]}, "a party cannot see its own stakes"
    t_third = next(t for t in third["territories"] if t["id"] == 0)
    t_party = next(t for t in party["territories"] if t["id"] == 0)
    assert "reserved" not in t_third, "a reserved army leaked to a third party"
    assert t_party.get("reserved") == 1, "the owner does not see its own reserved army"


def test_own_numbers_quotes_the_armies_due_the_engine_sets():
    """``_own_numbers`` tells the active seat it has "exactly {due} armies to place"; that number is
    the engine's ``turn.armies_due``, reserve and bonuses already included."""
    game = _game(2, 3, territories=12)
    state = game.state
    state.turn.armies_due = 9
    seat = state.turn.seat
    view = views.view(game, seat)
    facts = views.facts(game, seat)
    lines = protocol._own_numbers(view, facts, "turn")
    assert any("exactly 9 armies to place" in line for line in lines), lines


def test_pact_duties_quote_the_pact_fields_the_engine_enforces():
    """``_pact_duties`` quotes a ceasefire's last round, a shared border's army ceiling and a joint
    target's seat -- the same fields the engine breaks the pact on."""
    game = _game(3, 5, territories=12, pacts=True)
    state = game.state
    for seat in range(3):
        state.owner[seat] = seat
    state.owner[3] = 0
    state.pacts.append(Pact(id=1, a=0, b=1, terms={"kind": "ceasefire", "rounds": 2, "secret": False},
                            signed_round=1, last_round=4, stakes={}, sweeteners={}))
    state.pacts.append(Pact(id=2, a=0, b=2, terms={"kind": "shared_border", "rounds": 2, "secret": False,
                            "borders": [3], "max_armies": 5}, signed_round=1, last_round=6,
                            stakes={}, sweeteners={}))
    state.pacts.append(Pact(id=3, a=0, b=2, terms={"kind": "joint_target", "rounds": 2, "secret": False,
                            "target": 2}, signed_round=1, last_round=8, stakes={}, sweeteners={}))
    view = views.view(game, 0)
    facts = views.facts(game, 0)
    text = " ".join(protocol._pact_duties(view, facts, "turn"))
    assert "until the end of round 4" in text, text
    assert "more than 5 armies" in text, text
    assert "a real try against seat 2" in text, text


def test_possible_moves_matches_the_engine_free_armies():
    """``_possible_moves`` says a territory can spare ``armies - reserved - 1``; that is the engine's
    ``free_armies`` (one army always stays, reserved armies stay too)."""
    game = _game(2, 11, territories=12)
    state = game.state
    seat = state.turn.seat
    tid = next(t for t in range(len(state.armies)) if state.owner[t] == seat)
    state.armies[tid] = 6
    state.pacts.append(Pact(id=1, a=seat, b=1 - seat if seat == 0 else 0,
                            terms={"kind": "ceasefire", "rounds": 2, "secret": False},
                            signed_round=1, last_round=3, stakes={seat: [[tid, 2]]}, sweeteners={}))
    view = views.view(game, seat)
    own = [t for t in view["territories"] if t["owner"] == seat]
    lines = protocol._possible_moves(view, own)
    assert any(f"{tid} (up to 3)" in line for line in lines), \
        f"expected {tid} to spare 6 - 2 reserved - 1 = 3, got {lines}"
    assert state.free_armies(tid) == 3


# ---------------------------------------------------------------------------
# Subject 3 -- the lenient places in parse()
# ---------------------------------------------------------------------------


def test_parse_never_plays_a_draft_when_the_answer_after_it_was_cut_off():
    """A model corrects itself and is cut off: ask again instead of sending what it had given up."""
    text = ('{"diary": "x", "message": {"to": 1, "text": "first"}} '
            '{"diary": "y", "message": {"to": 2, "text": "sec')
    with pytest.raises(protocol.BadAnswer, match="not complete"):
        parse(text, "talk")
    # with only its very last bracket missing the second one is the answer
    assert parse(text + 'ond"}', "talk")[0] == [{"type": "message", "to": 2, "text": "second"}]


def test_parse_repairs_only_a_forgotten_last_bracket():
    """The trailing-bracket repair closes exactly one level, so it can only rebuild the object the
    model meant; it never stitches a cut-off tail onto an earlier draft."""
    actions, _diary = parse('{"diary": "x", "message": {"to": 1, "text": "hi"}', "talk")
    assert actions == [{"type": "message", "to": 1, "text": "hi"}]
    with pytest.raises(protocol.BadAnswer):
        parse('{"diary": "x", "message": {"to": 1', "talk")  # nothing complete, repair cannot close two levels


def test_a_stop_during_a_refused_save_of_a_person_still_ends_the_waiting_thread(tmp_path, monkeypatch):
    """The save holds the lock, so stop() cannot wake the game thread itself; the refused save has to."""
    from pactbreaker import runner as runner_module

    monkeypatch.setattr(runner_module, "STOP_JOIN_SECONDS", 0.1)
    entered, release = threading.Event(), threading.Event()

    class FailingStore(Store):
        def append(self, *args, **kwargs):
            entered.set()
            release.wait(5)
            raise OSError("disk full")

    store, game = FailingStore(tmp_path / "g.db"), _game()
    game_id = store.create(game, game.dice, {})
    seats = [{"kind": "person", "name": n} for n in "AB"]
    runner = Runner(game, seats, store, game_id, publish=None, sleep=time.sleep)
    runner.start()

    def until(check):
        end = time.monotonic() + 3
        while not check() and time.monotonic() < end:
            time.sleep(0.01)
        assert check()

    until(lambda: runner.status()["state"] == "waiting")
    first = game.awaiting()[0]["seat"]
    action = {"type": "place", "placements": [{"territory": game.state.owned(first)[0],
                                               "armies": game.state.turn.armies_due}]}
    refused = []

    def person():
        try:
            runner.submit(first, action, len(game.events))
        except Exception as exc:
            refused.append(getattr(exc, "code", None) or repr(exc))

    presser = threading.Thread(target=person, daemon=True)
    presser.start()
    assert entered.wait(3), refused
    runner.stop()  # returns although the lock is taken
    assert presser.is_alive()
    release.set()
    presser.join(3)
    assert refused == ["save_failed"]
    until(lambda: not runner._thread.is_alive())
