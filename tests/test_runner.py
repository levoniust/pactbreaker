"""Tests for pactbreaker.runner: the turn loop, threads, stale answers, replace, offline retry, pause, limits.

engine.py, bots.py, store.py and llm/seat.py are written at the same time, so the tests use small fakes
that follow CONTRACTS.md. Bots and LlmSeat are replaced by stand-ins during each test,
also when the real modules exist.
"""

from __future__ import annotations

import sys
import threading
import time
import types

import pytest
from hypothesis import given
from hypothesis import strategies as st

import pactbreaker.runner as rmod
from pactbreaker.llm.connect import Offline
from pactbreaker.model import GameState, Phase, Player, Region, RuleError, Settings, Territory, Turn, WorldMap
from pactbreaker.runner import Runner


# -- fakes that follow CONTRACTS.md ----------------------------------------------------


def ring_world() -> WorldMap:
    """A ring of 4 territories: 0-1-2-3-0, two regions (0: 0,1 | 1: 2,3)."""
    return WorldMap(
        name="test ring",
        territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
        regions=(Region(0, "north", 1), Region(1, "south", 1)),
        edges=((0, 1), (1, 2), (2, 3), (3, 0)),
    )


class FakeDice:
    def fingerprint(self) -> str:
        return "f" * 64


class FakeGame:
    """A game that accepts any action from the active seat. end_turn (and clearing the last open
    reply) hands the turn on; a "forbidden" action is refused; replies are listed in `self.replies`."""

    def __init__(self, seats: int = 2, max_rounds: int = 3):
        self.state = GameState(
            settings=Settings(),
            world=ring_world(),
            players=[Player(seat=i, name=f"P{i}") for i in range(seats)],
            order=list(range(seats)),
            owner=[i % seats for i in range(4)],
            armies=[2] * 4,
            turn=Turn(seat=0),
        )
        self.dice = FakeDice()
        self.events: list[dict] = []
        self.actions: list[tuple[int, dict]] = []
        self.fallbacks: list[tuple[int, str]] = []
        self.max_rounds = max_rounds
        self.replies: list[dict] = []  # open talk: [{"seat", "kind": "reply"|"answer", "id"}]
        self._next_reply_id = 1

    def awaiting(self) -> list[dict]:
        if self.state.phase == Phase.OVER:
            return []
        if self.replies:
            return [dict(r) for r in self.replies]
        return [{"seat": self.state.turn.seat, "kind": "turn"}]

    def act(self, seat: int, action: dict) -> list[dict]:
        etype = action.get("type", "unknown")
        if etype in ("reply", "answer"):
            entry = next((r for r in self.replies if r.get("id") == action.get("id")), None)
            if entry is None or entry["seat"] != seat:
                raise RuleError("no", "no such open talk for this seat")
            self.actions.append((seat, dict(action)))
            self.replies.remove(entry)
            if "counter" in action:  # a counter-offer goes back to the one who asked
                self.replies.append({"seat": entry["from"], "kind": etype, "id": self._next_reply_id})
                self._next_reply_id += 1
            if not self.replies:
                self._advance()
            return [self._event(seat, etype, dict(action))]
        if seat != self.state.turn.seat:
            raise RuleError("not_your_turn", f"seat {seat} is not the active player")
        if etype == "forbidden":
            raise RuleError("no", "forbidden action")
        self.actions.append((seat, dict(action)))
        ev = self._event(seat, etype, dict(action))
        if etype in ("message", "offer"):
            talk = "reply" if etype == "message" else "answer"
            to = action.get("to")
            if to == "all":
                targets = [s for s in self.state.alive() if s != seat]
            elif isinstance(to, list):
                targets = [int(t) for t in to]
            else:
                targets = [int(to)]
            for t in targets:
                self.replies.append({"seat": t, "kind": talk, "id": self._next_reply_id, "from": seat})
                self._next_reply_id += 1
        elif etype == "end_turn":
            self._advance()
        return [ev]

    def fallback(self, seat: int, reason: str) -> list[dict]:
        self.fallbacks.append((seat, reason))
        self.replies = []
        ev = self._event(seat, "fallback", {"seat": seat, "reason": reason})
        self._advance()
        return [ev]

    def _event(self, seat: int, etype: str, data: dict) -> dict:
        ev = {"no": len(self.events) + 1, "round": self.state.round, "turn_no": self.state.turn_no,
              "seat": seat, "type": etype, "visible_to": None, "data": data}
        self.events.append(ev)
        return ev

    def _advance(self) -> None:
        s = self.state
        s.turn_no += 1
        if s.turn_no % len(s.order) == 0:
            s.round += 1
            if s.round > self.max_rounds:
                s.phase = Phase.OVER
        s.turn.seat = s.order[s.turn_no % len(s.order)]


class FakeStore:
    def __init__(self):
        self.appends: list[tuple[str, int, int]] = []

    def append(self, game_id, game, events) -> None:
        self.appends.append((game_id, len(game.events), len(events)))


class Recorder:
    def __init__(self):
        self.items: list[tuple[str, object]] = []

    def __call__(self, kind, data) -> None:
        self.items.append((kind, data))

    def kinds(self) -> list[str]:
        return [k for k, _ in self.items]

    def find(self, kind: str) -> list:
        return [d for k, d in self.items if k == kind]


class RecordingSleep:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class QuickBot:
    """Returns one prepared action per call, then answers whatever it was asked, else end_turn;
    it gets the game object."""

    queue: list[dict] = []

    def act(self, game, seat: int) -> dict:
        if self.queue:
            return self.queue.pop(0)
        for e in game.awaiting():
            if int(e["seat"]) == seat and e.get("kind") in ("reply", "answer"):
                return {"type": e["kind"], "id": e["id"], "text": "ok"}
        return {"type": "end_turn"}


# -- stubs for the modules that are written at the same time -----------------------------


_bots_mod = types.ModuleType("pactbreaker.bots")
_bots_mod.BOTS = {}
_llm_seat_mod = types.ModuleType("pactbreaker.llm.seat")
_llm_seat_mod.LlmSeat = None


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    """The runner imports bots and LlmSeat when it needs them: give it the stand-ins, for one test only."""
    monkeypatch.setitem(sys.modules, "pactbreaker.bots", _bots_mod)
    monkeypatch.setitem(sys.modules, "pactbreaker.llm.seat", _llm_seat_mod)


def wait_for(fn, timeout: float = 5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    return fn()


def make_runner(game, seats, store=None, publish=None, sleep=None) -> Runner:
    return Runner(game, seats, store, "g1", publish=publish, sleep=sleep or RecordingSleep())


# -- the turn loop -----------------------------------------------------------------------


def test_bot_game_runs_to_end_and_saves_after_every_action():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=3)
    store = FakeStore()
    rec = Recorder()
    r = make_runner(game, [{"kind": "bot", "name": "Q", "bot": "quick"}] * 2, store=store, publish=rec)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert game.state.phase == Phase.OVER
    assert len(game.actions) == 6  # 2 seats x 3 rounds
    assert len(store.appends) == 6  # one append per action
    assert sum(new for _, _, new in store.appends) == len(game.events)
    assert all(gid == "g1" for gid, _, _ in store.appends)
    assert r.counted is True
    assert "event" in rec.kinds() and "status" in rec.kinds()
    r.stop()


def test_bot_gets_the_game_object():
    class GrabBot:
        def __init__(self):
            self.game = None

        def act(self, game, seat):
            self.game = game
            return {"type": "end_turn"}

    _bots_mod.BOTS["grab"] = GrabBot
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "grab"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert r._bots[0].game is game  # the Game itself, not a view dict
    r.stop()


def test_person_seat_waits_and_submit_applies_once():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)
    store = FakeStore()
    r = make_runner(game, [{"kind": "person", "name": "Ann"}, {"kind": "bot", "bot": "quick"}], store=store)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    with pytest.raises(RuleError) as excinfo:
        r.submit(0, {"type": "end_turn"}, 999)
    assert excinfo.value.code == "stale"
    assert game.actions == []
    ev = r.submit(0, {"type": "end_turn"}, len(game.events))
    assert len(ev) == 1 and ev[0]["type"] == "end_turn"
    assert wait_for(lambda: r.status()["state"] == "over")
    assert [seat for seat, _ in game.actions] == [0, 1]
    r.stop()


def test_submit_refuses_a_seat_that_is_not_a_person():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}, {"kind": "person"}])
    with pytest.raises(RuleError) as excinfo:
        r.submit(0, {"type": "end_turn"}, 0)
    assert excinfo.value.code == "not_a_person"
    assert game.actions == [] and game.events == []


def test_message_is_published_as_text():
    game = FakeGame(seats=2, max_rounds=2)
    rec = Recorder()
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}], publish=rec)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.submit(0, {"type": "message", "to": 1, "text": "hi"}, len(game.events))
    assert wait_for(lambda: r.status()["seat"] == 1)  # the addressed person must answer
    texts = rec.find("text")
    assert any(isinstance(t, dict) and t.get("type") == "message" for t in texts)
    r.stop()


# -- LLM answers: refusal rules ----------------------------------------------------------


def test_llm_none_answer_uses_fallback():
    class NoneSeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            return None

    _llm_seat_mod.LlmSeat = NoneSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "name": "M", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert game.fallbacks == [(0, "no answer")]
    r.stop()


def test_llm_without_model_falls_back():
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "name": "M"}])  # no model key
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert game.fallbacks == [(0, "no model")]
    r.stop()


def test_refused_first_action_asks_again_with_the_error():
    class RetrySeat:
        calls = 0
        seen_error = "not asked"

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            RetrySeat.calls += 1
            RetrySeat.seen_error = error
            if RetrySeat.calls == 1:
                return [{"type": "forbidden"}]
            return [{"type": "end_turn"}]

    RetrySeat.calls = 0
    _llm_seat_mod.LlmSeat = RetrySeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert RetrySeat.calls == 2
    assert RetrySeat.seen_error == "forbidden action"  # the exact reason of the refusal
    assert game.fallbacks == []
    assert [a.get("type") for _, a in game.actions] == ["end_turn"]
    r.stop()


def test_second_refusal_uses_fallback():
    class StubbornSeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            StubbornSeat.calls += 1
            return [{"type": "forbidden"}]

    StubbornSeat.calls = 0
    _llm_seat_mod.LlmSeat = StubbornSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert StubbornSeat.calls == 2  # one retry, then fallback
    assert game.fallbacks == [(0, "illegal action")]  # public, so without details
    assert any(t["kind"] == "mistake" and "forbidden action" in t["text"] for t in r.thoughts)
    r.stop()


def test_refused_later_action_drops_the_rest_and_asks_afresh():
    class PartialSeat:
        calls = 0
        seen_error = "not asked"

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            PartialSeat.calls += 1
            PartialSeat.seen_error = error
            if PartialSeat.calls == 1:
                return [{"type": "attack", "from": 0, "to": 1}, {"type": "forbidden"}]
            return [{"type": "end_turn"}]

    PartialSeat.calls = 0
    _llm_seat_mod.LlmSeat = PartialSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert [a.get("type") for _, a in game.actions] == ["attack", "end_turn"]  # the forbidden one was dropped
    assert game.fallbacks == []
    assert PartialSeat.calls == 2 and PartialSeat.seen_error is None  # asked afresh, without an error
    r.stop()


def test_message_leaving_something_open_drops_the_rest():
    class TalkSeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            TalkSeat.calls += 1
            if TalkSeat.calls == 1:
                return [{"type": "message", "to": 1, "text": "threat"}, {"type": "end_turn"}]
            return [{"type": "end_turn"}]

    TalkSeat.calls = 0
    _llm_seat_mod.LlmSeat = TalkSeat
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "person"}])
    r.start()
    assert wait_for(lambda: game.replies and r.status()["state"] == "waiting")
    reply_id = game.replies[0]["id"]
    r.submit(1, {"type": "reply", "id": reply_id, "text": "ok"}, len(game.events))
    assert wait_for(lambda: game.state.turn_no == 1)  # talk cleared, the turn is on
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 1)
    r.submit(1, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: TalkSeat.calls == 2)  # seat 0 asked afresh
    assert wait_for(lambda: game.state.turn_no == 3)  # its end_turn applied
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 1)
    r.submit(1, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: r.status()["state"] == "over")
    seat0 = [a for seat, a in game.actions if seat == 0]
    assert [a.get("type") for a in seat0] == ["message", "end_turn"]  # the first end_turn was dropped
    assert TalkSeat.calls == 2
    r.stop()


# -- LLM seats that were asked to reply or answer -----------------------------------------


def test_llm_replies_to_a_private_message():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = [{"type": "message", "to": 1, "text": "join me"}]

    class ReplySeat:
        asked = []

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            ReplySeat.asked.append(waiting)
            if waiting.get("kind", "turn") == "turn":
                return [{"type": "end_turn"}]
            return [{"type": "reply", "id": waiting["id"], "text": "no"}]

    ReplySeat.asked = []
    _llm_seat_mod.LlmSeat = ReplySeat
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}, {"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")  # a spin would fail here, not hang
    assert ReplySeat.asked and ReplySeat.asked[0]["kind"] == "reply"  # decide was asked for the reply entry
    assert game.fallbacks == []
    assert [seat for seat, _ in game.actions] == [0, 1, 1]  # message, reply, then the turn after it
    assert game.actions[1][1]["type"] == "reply"
    r.stop()


def test_three_llms_reply_to_one_public_message():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = [{"type": "message", "to": "all", "text": "everyone"}]

    class ReplySeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            if waiting.get("kind", "turn") == "turn":
                return [{"type": "end_turn"}]
            return [{"type": "reply", "id": waiting["id"], "text": f"seat {seat} here"}]

    _llm_seat_mod.LlmSeat = ReplySeat
    game = FakeGame(seats=4, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}] + [{"kind": "llm", "model": object()}] * 3)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    replies = [(seat, a["id"]) for seat, a in game.actions if a.get("type") == "reply"]
    assert replies == [(1, 1), (2, 2), (3, 3)]  # each LLM answered the entry it was asked for
    assert game.fallbacks == []
    r.stop()


def test_offer_counter_answer_chain():
    class ChainSeat:
        seen = []

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            kind = waiting.get("kind", "turn")
            ChainSeat.seen.append((seat, kind, waiting.get("id")))
            if seat == 0 and kind == "turn":
                return [{"type": "offer", "to": 1, "text": "peace"}]
            if kind == "answer":
                if seat == 1:
                    return [{"type": "answer", "id": waiting["id"], "counter": {"give": 1}, "text": "counter"}]
                return [{"type": "answer", "id": waiting["id"], "text": "deal"}]
            return [{"type": "end_turn"}]

    ChainSeat.seen = []
    _llm_seat_mod.LlmSeat = ChainSeat
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert ChainSeat.seen[:3] == [(0, "turn", None), (1, "answer", 1), (0, "answer", 2)]
    types = [a.get("type") for _, a in game.actions]
    assert types == ["offer", "answer", "answer", "end_turn"]  # the last turn ends the game
    assert "counter" in game.actions[1][1]
    assert game.fallbacks == []
    r.stop()


def test_llm_refuses_twice_to_answer_then_fallback():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = [{"type": "message", "to": 1, "text": "hi"}]

    class WrongSeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            WrongSeat.calls += 1
            if waiting.get("kind", "turn") == "turn":
                return [{"type": "end_turn"}]
            return [{"type": "answer", "id": 999, "text": "nonsense"}]  # no such talk entry

    WrongSeat.calls = 0
    _llm_seat_mod.LlmSeat = WrongSeat
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}, {"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: game.fallbacks)
    assert WrongSeat.calls == 3  # two refusals of the answer, then a clean turn
    assert game.fallbacks == [(1, "illegal action")]
    r.stop()


def test_public_message_to_person_bot_and_llms():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = [{"type": "message", "to": "all", "text": "everyone"}]

    class ReplySeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            if waiting.get("kind", "turn") == "turn":
                return [{"type": "end_turn"}]
            return [{"type": "reply", "id": waiting["id"], "text": "here"}]

    _llm_seat_mod.LlmSeat = ReplySeat
    game = FakeGame(seats=4, max_rounds=1)
    r = make_runner(game, [{"kind": "bot", "bot": "quick"}, {"kind": "person"},
                           {"kind": "llm", "model": object()}, {"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 1)  # the person first
    r.submit(1, {"type": "reply", "id": 1, "text": "here too"}, len(game.events))
    assert wait_for(lambda: len([a for _, a in game.actions if a.get("type") == "reply"]) == 3)
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 1)  # the person's turn
    assert game.fallbacks == []
    r.stop()


def test_spin_guard_falls_back_when_a_seat_keeps_being_silent():
    class SilentSeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            SilentSeat.calls += 1
            return []  # nothing, every time: the loop must not spin

    SilentSeat.calls = 0
    _llm_seat_mod.LlmSeat = SilentSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: game.fallbacks, 5)  # a spin would fail here, not hang
    assert game.fallbacks[0][0] == 0
    assert "no progress" in game.fallbacks[0][1]
    assert SilentSeat.calls <= 4
    r.stop()


# -- thoughts ------------------------------------------------------------------------------


def test_thoughts_come_from_the_seat_not_from_events():
    class DiarySeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            self.last_diary = "Blue is weak."
            self.last_thinking = "pondering"

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            if on_text is not None:
                on_text("Hello ")
            if on_thinking is not None:
                on_thinking("hmm")
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = DiarySeat
    game = FakeGame(seats=1, max_rounds=1)
    rec = Recorder()
    r = make_runner(game, [{"kind": "llm", "model": object()}], publish=rec)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert r.thoughts == [
        {"no": 0, "seat": 0, "turn_no": 0, "kind": "diary", "text": "Blue is weak."},
        {"no": 0, "seat": 0, "turn_no": 0, "kind": "thinking", "text": "pondering"},
    ]  # no = events so far when decide returned
    assert {"seat": 0, "turn_no": 0, "text": "Hello "} in rec.find("text")  # pieces published while arriving
    assert {"seat": 0, "turn_no": 0, "text": "hmm"} in rec.find("thinking")
    r.stop()


# -- threads: stop, replace, no lost or doubled actions ----------------------------------


def test_stop_while_waiting_for_a_person_always_returns():
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}, {"kind": "person"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    started = time.monotonic()
    r.stop()
    assert time.monotonic() - started < 2.0
    assert not r._thread.is_alive()


def test_stop_while_a_model_thinks_returns_within_two_seconds():
    release = threading.Event()
    entered = threading.Event()

    class SlowSeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            entered.set()
            release.wait(5)
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = SlowSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert entered.wait(5)
    started = time.monotonic()
    r.stop()
    assert time.monotonic() - started < 2.0
    release.set()
    r._thread.join(5)
    assert not r._thread.is_alive()
    assert game.actions == []  # the late answer was ignored


def test_stop_while_waiting_out_an_offline_retry_returns_fast(monkeypatch):
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 30.0)

    class DownSeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            raise Offline("connection refused")

    _llm_seat_mod.LlmSeat = DownSeat
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "llm", "model": object()}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "offline")
    started = time.monotonic()
    r.stop()
    assert time.monotonic() - started < 2.0
    r._thread.join(5)
    assert not r._thread.is_alive()


def test_stop_before_start_returns():
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}] * 2)
    r.stop()  # nothing running: must not raise or hang


def test_start_twice_keeps_one_thread():
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}] * 2)
    r.start()
    first = r._thread
    r.start()
    assert r._thread is first
    r.stop()


def test_replace_ignores_the_late_answer_of_the_old_seat():
    entered = threading.Event()
    release = threading.Event()

    class SlowSeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            entered.set()
            release.wait(5)
            return [{"type": "attack", "from": 0, "to": 1}]

    _llm_seat_mod.LlmSeat = SlowSeat
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert entered.wait(5)
    r.replace(0, {"kind": "bot", "name": "new", "bot": "quick"})
    release.set()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert r.counted is False
    assert all(action.get("type") != "attack" for _, action in game.actions)
    assert game.fallbacks == []
    assert len(game.actions) == 4  # both seats acted as bots for both rounds
    r.stop()


def test_replace_of_a_waiting_seat_wakes_the_runner():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    r.replace(0, {"kind": "bot", "bot": "quick"})
    assert wait_for(lambda: r.status()["state"] == "over")
    assert r.counted is False
    assert [seat for seat, _ in game.actions] == [0, 1]
    r.stop()


def test_two_threads_submitting_the_same_number_apply_it_once():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "person"}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    number = len(game.events)
    ok: list = []
    bad: list = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(5)
        try:
            ok.append(r.submit(0, {"type": "end_turn"}, number))
        except RuleError as exc:
            bad.append(exc.code)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(ok) == 1 and bad == ["stale"]
    assert len(game.actions) >= 1
    r.stop()


# -- pause --------------------------------------------------------------------------------


def test_pause_waits_for_the_running_turn_to_finish():
    entered = threading.Event()
    release = threading.Event()

    class TwoTurnSeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            TwoTurnSeat.calls += 1
            if TwoTurnSeat.calls == 1:
                entered.set()
                release.wait(5)
                return [{"type": "attack", "from": 0, "to": 1}]  # a turn of several actions
            return [{"type": "end_turn"}]

    TwoTurnSeat.calls = 0
    _llm_seat_mod.LlmSeat = TwoTurnSeat
    game = FakeGame(seats=2, max_rounds=2)
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "person"}])
    r.start()
    assert entered.wait(5)
    r.pause(True)  # asked in the middle of the running turn
    assert r.status()["state"] == "pausing"
    release.set()
    assert wait_for(lambda: r.status()["state"] == "paused")
    seat0 = [a.get("type") for seat, a in game.actions if seat == 0]
    assert seat0 == ["attack", "end_turn"]  # the running turn finished first
    r.pause(False)
    assert wait_for(lambda: r.status()["state"] in ("waiting", "over"))
    r.stop()


def test_pause_does_not_stop_a_reply_wait():
    game = FakeGame(seats=2, max_rounds=1)
    game.replies = [{"seat": 0, "kind": "reply", "id": 7}]
    r = make_runner(game, [{"kind": "person"}, {"kind": "bot", "bot": "quick"}])
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting" and r.status()["seat"] == 0)
    r.pause(True)
    time.sleep(0.05)
    assert r.status()["state"] == "pausing"  # the reply is not a turn boundary: still waiting
    r.submit(0, {"type": "reply", "id": 7, "text": "ok"}, len(game.events))
    assert wait_for(lambda: r.status()["state"] == "paused")  # now the turn really ended
    r.pause(False)
    assert wait_for(lambda: r.status()["state"] == "over")
    r.stop()


# -- offline model ------------------------------------------------------------------------


def test_offline_model_is_saved_waited_and_retried(monkeypatch):
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)

    class FlakySeat:
        calls = 0

        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            FlakySeat.calls += 1
            if FlakySeat.calls == 1:
                raise Offline("connection refused")
            return [{"type": "end_turn"}]

    FlakySeat.calls = 0
    _llm_seat_mod.LlmSeat = FlakySeat
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)
    store = FakeStore()
    r = make_runner(game, [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "quick"}], store=store)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert FlakySeat.calls == 2
    assert any(new == 0 for _, _, new in store.appends)  # the offline save happened
    assert game.fallbacks == []
    assert len(game.actions) == 2
    r.stop()


def test_a_model_that_is_asked_again_is_not_offline_any_more(monkeypatch):
    """A slow model may think for minutes after it came back: until its answer the status said "offline"."""
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    seen, runner = [], []

    class FlakySeat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            seen.append(runner[0].status()["state"])
            if len(seen) == 1:
                raise Offline("connection refused")
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = FlakySeat
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    runner.append(make_runner(FakeGame(seats=2, max_rounds=1), [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "quick"}]))
    runner[0].start()
    assert wait_for(lambda: runner[0].status()["state"] == "over")
    assert seen == ["running", "running"]
    runner[0].stop()


def test_the_status_stops_waiting_for_a_person_who_has_played(monkeypatch):
    seen, runner = [], []

    class Seat:
        def __init__(self, model, settings, personality=None, time_limit=600):
            pass

        def decide(self, game, seat, waiting, on_text=None, on_thinking=None, error=None):
            status = runner[0].status()
            seen.append((status["state"], status["seat"]))
            return [{"type": "end_turn"}]

    _llm_seat_mod.LlmSeat = Seat
    game = FakeGame(seats=2, max_rounds=1)
    runner.append(make_runner(game, [{"kind": "person", "name": "Pia"}, {"kind": "llm", "model": object()}]))
    runner[0].start()
    assert wait_for(lambda: runner[0].status()["state"] == "waiting")
    runner[0].submit(0, {"type": "end_turn"}, len(game.events))
    assert wait_for(lambda: runner[0].status()["state"] == "over")
    assert seen == [("running", 1)]
    runner[0].stop()


# -- person limits ------------------------------------------------------------------------


def test_person_turn_limit_runs_out_into_a_fallback():
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "person", "time_limit": 0.15}])
    r.start()
    assert wait_for(lambda: game.fallbacks)
    assert game.fallbacks[0] == (0, "time ran out")
    assert wait_for(lambda: r.status()["state"] == "over")
    r.stop()


def test_person_reply_limit_runs_out_into_a_fallback():
    game = FakeGame(seats=1, max_rounds=1)
    game.replies = [{"seat": 0, "kind": "reply", "id": 3}]
    r = make_runner(game, [{"kind": "person", "reply_limit": 0.15}])
    r.start()
    assert wait_for(lambda: game.fallbacks)
    assert game.fallbacks[0] == (0, "time ran out")
    r.stop()


def test_person_without_a_limit_waits_forever():
    game = FakeGame(seats=1, max_rounds=1)
    r = make_runner(game, [{"kind": "person"}])  # None = no limit
    r.start()
    assert wait_for(lambda: r.status()["state"] == "waiting")
    time.sleep(0.3)
    assert game.fallbacks == [] and r.status()["state"] == "waiting"
    r.stop()


# -- unexpected error ----------------------------------------------------------------------


def test_unexpected_error_sets_state_error_and_saves():
    class BoomGame(FakeGame):
        def awaiting(self):
            raise RuntimeError("boom")

    game = BoomGame(seats=2)
    store = FakeStore()
    r = make_runner(game, [{"kind": "person"}] * 2, store=store)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "error")
    assert "boom" in r.status()["message"]
    assert store.appends == [("g1", 0, 0)]  # the game was saved
    r.stop()


# -- odd inputs --------------------------------------------------------------------------


@given(offset=st.integers(-5, 5))
def test_submit_number_contract(offset: int):
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}])
    number = len(game.events) + offset
    if offset == 0:
        events = r.submit(0, {"type": "end_turn"}, number)
        assert len(events) == 1 and len(game.actions) == 1
    else:
        with pytest.raises(RuleError) as excinfo:
            r.submit(0, {"type": "end_turn"}, number)
        assert excinfo.value.code == "stale"
        assert game.actions == [] and game.events == []


def test_status_shape_and_allowed_states():
    game = FakeGame(seats=2)
    r = make_runner(game, [{"kind": "person"}] * 2)
    st = r.status()
    assert set(st) == {"state", "seat", "since", "message"}
    allowed = {"running", "pausing", "paused", "stopped", "offline", "waiting", "error", "over"}
    assert st["state"] in allowed
    r.start()
    assert wait_for(lambda: r.status()["state"] in {"waiting", "over"})
    assert r.status()["state"] in allowed
    r.stop()


def test_no_store_no_publish_still_runs():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)
    r = Runner(game, [{"kind": "bot", "bot": "quick"}] * 2, None, None)  # no store, no game id, no publish
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert len(game.actions) == 2
    r.stop()


def test_broken_publish_does_not_kill_the_game():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)

    def angry(kind, data):
        raise RuntimeError("listener is down")

    r = make_runner(game, [{"kind": "bot", "bot": "quick"}] * 2, publish=angry)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert len(game.actions) == 2
    r.stop()


def test_publish_may_call_back_into_the_runner():
    _bots_mod.BOTS["quick"] = QuickBot
    QuickBot.queue = []
    game = FakeGame(seats=2, max_rounds=1)
    box: dict = {}

    def reentrant(kind, data):
        if kind == "status":  # reading the status from the callback must not deadlock (RLock)
            box["state"] = data["state"]

    r = make_runner(game, [{"kind": "bot", "bot": "quick"}] * 2, publish=reentrant)
    r.start()
    assert wait_for(lambda: r.status()["state"] == "over")
    assert "state" in box
    r.stop()


def test_thinking_time_and_retries_are_counted_and_mistakes_stay_private():
    """Series compare models by these numbers; an exception text could name a server and events are public."""
    from pactbreaker import settings as settings_module, worldmap
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game

    ticks = iter(range(100_000))

    class Clumsy:
        last_attempts = 2

        def __init__(self, *args, **kwargs):
            pass

        def decide(self, *args, **kwargs):
            raise TypeError("http://secret-server/v1 is broken")

    before, _llm_seat_mod.LlmSeat = _llm_seat_mod.LlmSeat, Clumsy
    try:
        settings = settings_module.make("standard", players=2, win_mode="round_limit", round_limit=2)
        game = Game.new(settings, worldmap.small_map(), SecretDice.fresh(), ["Ann", "Bob"])
        runner = Runner(game, [{"kind": "llm", "model": object()}, {"kind": "bot", "bot": "greedy"}], None, None,
                        clock=lambda: float(next(ticks)))
        runner.start()
        deadline = time.time() + 10
        while runner.status()["state"] != "over" and time.time() < deadline:
            time.sleep(0.01)
    finally:
        _llm_seat_mod.LlmSeat = before
    assert runner.status()["state"] == "over"
    assert runner.stats[0]["questions"] > 0 and runner.stats[0]["seconds"] > 0
    assert runner.stats[0]["retries"] == runner.stats[0]["questions"]  # every question was asked twice
    assert runner.stats[1] == {"questions": 0, "retries": 0, "seconds": 0.0}
    assert "secret-server" in runner.last_error and "secret-server" not in repr(game.events)


def test_ending_the_attacks_after_a_deal_is_progress():
    """Happened in the first real game: offer, answer, no attack; ending a phase makes no event and cost the move."""
    from pactbreaker import settings as settings_module, worldmap
    from pactbreaker.dice import ScriptedDice
    from pactbreaker.engine import Game

    terms = {"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {}, "sweeteners": {}}

    class Dealer:
        def __init__(self, *args, **kwargs):
            pass

        def decide(self, game, seat, waiting, **kwargs):
            phase = str(game.state.phase)
            if waiting["kind"] == "answer":
                return [{"type": "answer", "id": waiting["id"], "answer": "accept", "sources": []}]
            if phase == "reinforce":
                due = game.state.turn.armies_due
                return [{"type": "place", "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]}]
            if phase == "attack":
                if not game.state.turn.messages:
                    return [{"type": "offer", "to": 1 - seat, "terms": terms, "sources": []}, {"type": "end_attacks"}]
                return [{"type": "end_attacks"}]
            return [{"type": "end_turn"}]

    before, _llm_seat_mod.LlmSeat = _llm_seat_mod.LlmSeat, Dealer
    try:
        settings = settings_module.make("standard", players=2, start_pool=0, win_mode="round_limit", round_limit=3)
        world = worldmap.small_map()
        game = Game.new(settings, world, ScriptedDice((), [0] * 50), ["Ann", "Bob"], order=[0, 1],
                        owner=[t % 2 for t in range(len(world.territories))])
        runner = Runner(game, [{"kind": "llm", "model": object()}] * 2, None, None)
        runner.start()
        assert wait_for(lambda: runner.status()["state"] in ("over", "error"))
    finally:
        _llm_seat_mod.LlmSeat = before
    assert runner.status()["state"] == "over"
    assert [e for e in game.events if e["type"] == "fallback"] == []
