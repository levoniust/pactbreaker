"""Third attack round: the running program — Runner, Server and LlmSeat — with the pretend
models of tests/pretend_llm.py.

Round 1 attacked the save format, round 2 the seams between the parts. This round attacks the
program while it runs, in four areas:

1. Chaos and lifecycle: pause, resume, stop, save, reopen, replace and a person's submit at
   random moments of every phase and while a model is still thinking, over many seeds: events
   stay complete (nothing lost, nothing doubled), no two threads ever drive one game, armies
   stay conserved, every save stays loadable.
2. The new talk question (Settings.talk_question): replaced player, restart, error, offline,
   budget, message limit, pacts off, knocked out — it never costs a turn, never repeats and
   never shows private information.
3. Answers that end the attacks and the turn together (llm/protocol.py), played through the
   real engine: one turn ends exactly once, no phase is entered twice.
4. What spectators and other players see in the SSE stream across those lifecycle moments:
   never another seat's diary, thought or secret pact.

Method: every suspicion is proven through the real code (real Runner, Store, Game, Server,
LlmSeat, ChatModel and pretend models). A proven mistake gets a failing test marked
``pytest.mark.xfail(strict=True)`` plus an entry in docs/ATTACK-REVIEW-3.md; unprovable
suspicions go in that report's separate list. Nothing here touches ``src/``.
"""
from __future__ import annotations

import http.client
import json
import random
import socket
import threading
import time

import pytest

from pactbreaker import bots, settings as S, simulate, views, worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.llm.connect import Budget, ChatModel, Offline, Reply
from pactbreaker.llm.protocol import BadAnswer, parse
from pactbreaker.model import Pact, Phase, Turn
from pactbreaker.runner import Runner
from pactbreaker.store import Store
from pretend_llm import PretendLLM

# ---------------------------------------------------------------------------
# helpers: a healthy game, a chaos driver, a stream reader
# ---------------------------------------------------------------------------


def _game(seed: int, players: int = 3, **cfg) -> Game:
    """A fresh game over the small map; the dice key follows the seed so runs differ."""
    s = S.make("standard", players=players, final_plague_round=cfg.pop("final_plague_round", 1), **cfg)
    return Game.new(s, worldmap.small_map(), SecretDice(bytes([seed % 251]) * 32),
                    [f"P{i}" for i in range(players)], order=list(range(players)))


def _snapshot(g: Game) -> dict:
    return {
        "owner": list(g.state.owner),
        "armies": list(g.state.armies),
        "players": [{"seat": p.seat, "alive": p.alive} for p in g.state.players],
    }


def _assert_healthy(game: Game, before: dict, store: Store | None = None,
                    game_id: str | None = None, players: int = 3, nev: int = 0) -> None:
    """Events complete and in order, turn accounting, conservation, save loadable.

    `nev` is the number of events that already existed when `before` was taken (the game was
    already created); only events after it are replayed for conservation, as in round 2.
    Placement turns emit turn_started without turn_ended (the engine walks the order without
    ending turns), so the leading run of turn_started events may hold players+1 of them. After
    the first turn_ended, at most one turn is in flight at any time: two threads driving one
    game would break that. A game stopped mid-turn may be in any phase, so the only phase guard
    is that a finished game must have ended at least one turn.
    """
    events = game.events
    assert [e["no"] for e in events] == list(range(1, len(events) + 1)), \
        "event numbers are not 1..N in order: lost or doubled events"
    in_flight = 0
    placement_done = False
    run = 0
    for e in events:
        if e["type"] == "turn_started":
            if placement_done:
                in_flight += 1
                assert in_flight == 1, "two turns in flight: two threads drove one game"
            else:
                run += 1
                assert run <= players + 1, "too many placement turns before the first turn ended"
        elif e["type"] == "turn_ended":
            if not placement_done:
                placement_done = True
            else:
                in_flight -= 1
                assert in_flight == 0, "turn_ended without its turn_started"
    if game.state.phase == Phase.OVER:
        assert placement_done, "the game ended without ever ending a turn"
    simulate.check_invariants(before, events[nev:], game)
    if store is not None:
        loaded, _meta = store.load(game_id)
        assert [(e["no"], e["type"]) for e in loaded.events] == \
            [(e["no"], e["type"]) for e in events], "the save does not load back to the same events"


def _seat_specs(pretend: PretendLLM | None, players: int) -> list[dict]:
    """Seat 0 an LLM (pretend good) when given, the last seat a person, the rest greedy bots."""
    specs: list[dict] = []
    for i in range(players):
        if pretend is not None and i == 0:
            specs.append({"kind": "llm", "name": f"P{i}",
                          "model": ChatModel(pretend.url, "pretend-good", effort=""),
                          "time_limit": 30})
        elif i == players - 1:
            specs.append({"kind": "person", "name": f"P{i}", "time_limit": 0.02})
        else:
            specs.append({"kind": "bot", "name": f"P{i}", "bot": "greedy"})
    return specs


def _submit_for_person(runner: Runner, players: int, rng: random.Random) -> None:
    """The chaos driver plays the person seat with a greedy bot; a stale or illegal answer is skipped."""
    victim = players - 1
    if runner._spec(victim).get("kind") != "person":
        return
    waiting = runner.game.awaiting()
    if not waiting or waiting[0].get("seat") != victim:
        return
    try:
        action = bots.BOTS["greedy"](seed=rng.randint(0, 10**6)).act(runner.game, victim)
    except Exception:
        return  # a torn read while the runner acts: skip this submit
    if not action:
        return
    try:
        runner.submit(victim, action, len(runner.game.events))
    except Exception:
        pass  # stale number or a refusal: the person seat falls back on its own time limit


def _chaos_run(tmp_path, seed: int, pretend: PretendLLM | None = None,
               ops: tuple[str, ...] = ("pause", "replace", "reopen", "submit", "noop"),
               budget: float = 8.0) -> Game:
    """One chaos run: a real Runner, lifecycle operations from this thread at random moments."""
    rng = random.Random(seed)
    players = 3
    game = _game(seed, players)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / f"chaos-{seed}.db")
    game_id = store.create(game, game.dice, {"name": "chaos"})
    specs = _seat_specs(pretend, players)
    holder: dict[str, Runner] = {}

    def _make(game_obj: Game) -> Runner:
        r = Runner(game_obj, [dict(s) for s in specs], store, game_id, publish=None, sleep=time.sleep)
        holder["runner"] = r
        r.start()
        return r

    cur = _make(game)
    replaced = False
    reopens_left = 4  # reopen is the costly op (stop, load, breather); four sample it well within 3s
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        state = cur.status()["state"]
        if state in ("over", "error"):
            break
        op = rng.choice(ops)
        try:
            if op == "pause":
                cur.pause(True)
                time.sleep(rng.uniform(0.0, 0.02))
                cur.pause(False)
            elif op == "replace" and not replaced:
                replaced = True
                victim = rng.randrange(players)
                spec = {"kind": "bot", "name": f"B{victim}", "bot": "greedy"}
                specs[victim] = dict(spec)
                cur.replace(victim, spec)
            elif op == "reopen" and reopens_left > 0:
                reopens_left -= 1
                cur.stop()
                frozen = len(cur.game.events)
                time.sleep(0.05)
                assert len(cur.game.events) == frozen, "events moved after stop: a thread still drives"
                game2, _meta = store.load(game_id)
                cur = _make(game2)
                time.sleep(0.05)  # give the reopened runner a turn to make; else the person limit never runs out
            elif op == "submit":
                _submit_for_person(cur, players, rng)
        except Exception as exc:
            pytest.fail(f"chaos op {op!r} failed in seed {seed}: {exc!r}")
        time.sleep(rng.uniform(0.0, 0.01))
    cur.stop()
    _assert_healthy(cur.game, before, store, game_id, players, nev)
    return cur.game


# -- area 1: chaos over many seeds, with and without the pretend model --------


def test_lifecycle_smoke_runs_first_and_warms_the_process(tmp_path):
    """The smallest real chaos cycle: it also pays the process's first-use costs (HTTP bind,
    sqlite schema, thread spawn) so the timing of the tests below stays comparable. Not padding:
    a broken lifecycle plumbing fails here first."""
    _chaos_run(tmp_path, 1, None, ops=("replace", "reopen", "submit", "noop"), budget=3.0)


@pytest.mark.parametrize("seed", range(4))
def test_chaos_with_a_pretend_model(tmp_path, seed):
    """Pause, replace, stop+reopen and submit land at random moments while an LLM plays."""
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        _chaos_run(tmp_path, seed, pretend)


@pytest.mark.parametrize("seed", range(8, 12))
def test_chaos_replace_and_reopen_only(tmp_path, seed):
    """The two operations that move the thread around, over bots and the person seat."""
    _chaos_run(tmp_path, seed, None, ops=("replace", "reopen", "noop"))


@pytest.mark.parametrize("seed", range(20, 25))
def test_chaos_bots_only_is_quick_and_healthy(tmp_path, seed):
    """The same lifecycle chaos over hundreds of short runs: no HTTP, every save loadable."""
    _chaos_run(tmp_path, seed, None, budget=4.0)


# -- area 1: the deterministic moments the random sweep only samples ----------


def _wait_for_request(pretend: PretendLLM, needle: str, timeout: float = 10.0) -> None:
    """Wait until a request whose body contains `needle` has arrived."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with pretend._lock:
            if any(needle in body.decode("utf-8", "replace") for _path, body in pretend.requests):
                return
        time.sleep(0.01)
    raise AssertionError(f"no request containing {needle!r} arrived")


def _bot_seats(count: int) -> list[dict]:
    """Greedy bot specs for seats 1..count (seat 0 is the LLM under test)."""
    return [{"kind": "bot", "name": f"P{i}", "bot": "greedy"} for i in range(1, count + 1)]


def _two_bot_seats() -> list[dict]:
    return _bot_seats(2)


def test_stop_while_a_model_thinks_returns_and_freezes(tmp_path):
    """stop() during a 0.4s model call returns quickly; no event follows; the reopened game continues."""
    game = _game(40)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "stop-think.db")
    game_id = store.create(game, game.dice, {"name": "stop-think"})
    with PretendLLM(characters=("pretend-slow",), delay=0.4) as pretend:
        specs = [{"kind": "llm", "name": "P0",
                  "model": ChatModel(pretend.url, "pretend-slow", effort=""), "time_limit": 30},
                 *_two_bot_seats()]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        _wait_for_request(pretend, "You are seat 0")
        began = time.monotonic()
        runner.stop()
        assert time.monotonic() - began < 1.6, "stop() waited for the model instead of returning"
        frozen = len(game.events)
        time.sleep(0.1)
        assert len(game.events) == frozen, "the late answer of the stopped seat was applied"
        # reopen: the saved game continues from where it stopped; the late answer is gone for good
        game2, _meta = store.load(game_id)
        runner2 = Runner(game2, [dict(s) for s in specs], store, game_id, publish=None, sleep=time.sleep)
        runner2.start()
        end = time.monotonic() + 8
        while time.monotonic() < end and len(runner2.game.events) == frozen:
            time.sleep(0.05)
        assert len(runner2.game.events) > frozen, "the reopened game did not continue"
        runner2.stop()
    _assert_healthy(runner2.game, before, store, game_id, 3, nev)


def test_replace_while_a_model_thinks_ignores_the_late_answer(tmp_path):
    """A seat replaced mid-thought: the late answer changes nothing, the bot takes over."""
    game = _game(41)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "replace-think.db")
    game_id = store.create(game, game.dice, {"name": "replace-think"})
    with PretendLLM(characters=("pretend-slow",), delay=0.4) as pretend:
        specs = [{"kind": "llm", "name": "P0",
                  "model": ChatModel(pretend.url, "pretend-slow", effort=""), "time_limit": 30},
                 *_two_bot_seats()]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        _wait_for_request(pretend, "You are seat 0")
        frozen = len(game.events)
        runner.replace(0, {"kind": "bot", "name": "B0", "bot": "greedy"})
        assert runner.counted is False
        # wait past the late answer (0.4s): the bot must have moved the game on, the answer must not
        end = time.monotonic() + 8
        while time.monotonic() < end and len(game.events) == frozen:
            time.sleep(0.05)
        assert len(game.events) > frozen, "the game did not continue after the replace"
        time.sleep(0.5)  # let the late answer arrive (0.4s) and be dropped
        runner.stop()
    _assert_healthy(game, before, store, game_id, 3, nev)
    # the replaced seat's late answer never reached the game: no diary thought was kept from it
    assert not [t for t in runner.thoughts if t["seat"] == 0 and t["kind"] == "diary"
                and not t.get("unused")], "the late answer of the replaced seat left a diary"


def test_pause_resume_between_turns_keeps_one_driver(tmp_path):
    """Pause and resume fire repeatedly while a model plays; the game still finishes once."""
    game = _game(42)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "pause-resume.db")
    game_id = store.create(game, game.dice, {"name": "pause-resume"})
    with PretendLLM(characters=("pretend-good",), delay=0.01) as pretend:
        specs = [{"kind": "llm", "name": "P0",
                  "model": ChatModel(pretend.url, "pretend-good", effort=""), "time_limit": 30},
                 *_two_bot_seats()]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        end = time.monotonic() + 10
        paused_seen = False
        toggles = 0
        while time.monotonic() < end:
            state = runner.status()["state"]
            if state in ("over", "error"):
                break
            if toggles < 5 and state == "running":
                runner.pause(True)
                toggles += 1
            elif state in ("pausing", "paused"):
                paused_seen = True
                runner.pause(False)
            time.sleep(0.02)
        assert runner.status()["state"] == "over"
        assert paused_seen, "pause was never acknowledged between turns"
    _assert_healthy(game, before, store, game_id, 3, nev)

# -- area 2: the talk question (Settings.talk_question) through the real program --


def _request_count(pretend: PretendLLM, seat: int | None = None, kind: str | None = None) -> int:
    """How many requests reached the pretend model, optionally for one seat and one decision kind."""
    with pretend._lock:
        bodies = [body.decode("utf-8", "replace") for _path, body in pretend.requests]
    n = 0
    for body in bodies:
        if seat is not None and f"You are seat {seat}," not in body:
            continue
        if kind is not None and f"Decision: {kind}." not in body:
            continue
        n += 1
    return n


def _turns_per_seat(game: Game, players: int) -> dict[int, int]:
    turns: dict[int, int] = {}
    for e in game.events:
        if e["type"] == "turn_started":
            turns[e["seat"]] = turns.get(e["seat"], 0) + 1
    return turns


def _run_to_end(game: Game, specs: list[dict], store: Store, game_id: str,
                timeout: float = 10.0) -> tuple[Runner, str]:
    """Start a runner, let it finish, stop it; return (runner, final state)."""
    runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
    runner.start()
    end = time.monotonic() + timeout
    while time.monotonic() < end and runner.status()["state"] not in ("over", "error"):
        time.sleep(0.02)
    state = runner.status()["state"]
    runner.stop()
    return runner, state


def _llm_seats(pretend: PretendLLM, players: int, character: str = "pretend-good") -> list[dict]:
    return [{"kind": "llm", "name": f"P{i}",
             "model": ChatModel(pretend.url, character, effort=""), "time_limit": 30}
            for i in range(players)]


def test_talk_question_never_costs_a_turn_and_never_repeats(tmp_path):
    """Every seat is asked about talking once per turn it plays; a good seat never falls back;
    no seat says the same thing twice in one turn."""
    game = _game(50, players=2)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-turn.db")
    game_id = store.create(game, game.dice, {"name": "talk-turn"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        runner, state = _run_to_end(game, _llm_seats(pretend, 2), store, game_id)
        assert state == "over", f"the game did not finish: {state}"
        assert _request_count(pretend, kind="talk") >= 1, "the talk question was never asked"
        turns = _turns_per_seat(game, 2)
        for seat in range(2):
            asked = _request_count(pretend, seat=seat, kind="talk")
            assert asked <= turns.get(seat, 0), \
                f"seat {seat} was asked about talking {asked} times but played {turns.get(seat, 0)} turns"
        assert not [e for e in game.events if e["type"] == "fallback"], "a good seat fell back"
        # never repeats: no seat says the same thing to the same target in one turn
        seen: set[tuple] = set()
        for e in game.events:
            if e["type"] == "talked":
                key = (e["seat"], e["turn_no"], e["data"].get("from"), e["data"].get("to"))
                assert key not in seen, f"seat repeated the same talk in turn {e['turn_no']}: {key}"
                seen.add(key)
    _assert_healthy(game, before, store, game_id, 2, nev)


def test_replace_during_talk_question_ignores_the_late_offer(tmp_path):
    """A seat replaced while its talk question is open: the late offer changes nothing, the bot
    takes over and the game still finishes."""
    game = _game(51, players=2)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-replace.db")
    game_id = store.create(game, game.dice, {"name": "talk-replace"})
    with PretendLLM(characters=("pretend-slow",), delay=0.3) as pretend:
        specs = [{"kind": "llm", "name": "P0",
                  "model": ChatModel(pretend.url, "pretend-slow", effort=""), "time_limit": 30},
                 *_bot_seats(1)]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        _wait_for_request(pretend, "Decision: talk")
        runner.replace(0, {"kind": "bot", "name": "B0", "bot": "greedy"})
        end = time.monotonic() + 8
        while time.monotonic() < end and runner.status()["state"] not in ("over", "error"):
            time.sleep(0.05)
        assert runner.status()["state"] == "over", "the game did not finish after the replace"
        runner.stop()
    _assert_healthy(game, before, store, game_id, 2, nev)
    assert not [e for e in game.events if e["type"] == "talked" and e["data"].get("from") == 0], \
        "the replaced seat's late offer was played"


def test_reopen_during_talk_question_does_not_repeat_the_offer(tmp_path):
    """Stopped and reopened while a talk question is open: the seat is asked again in the same
    turn and its offer is played at most once for that turn — a restart must not double it."""
    game = _game(52, players=2)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-reopen.db")
    game_id = store.create(game, game.dice, {"name": "talk-reopen"})
    with PretendLLM(characters=("pretend-good",), delay=0.25) as pretend:
        specs = [{"kind": "llm", "name": "P0",
                  "model": ChatModel(pretend.url, "pretend-good", effort=""), "time_limit": 30},
                 *_bot_seats(1)]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        _wait_for_request(pretend, "Decision: talk")
        runner.stop()
        game2, _meta = store.load(game_id)
        # the offer was cut off: a fresh model does not remember it and offers again after the reopen. On a busy
        # computer it may have been played before the stop; then it has to stay the only one.
        if not any(e["type"] == "talked" and e["data"].get("from") == 0 for e in game2.events):
            with pretend._lock:
                pretend._offered.discard(("good", 0))
        runner2 = Runner(game2, [dict(s) for s in specs], store, game_id, publish=None, sleep=time.sleep)
        runner2.start()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            talked0 = [e for e in game2.events if e["type"] == "talked" and e["data"].get("from") == 0]
            if talked0 or len(game2.events) > nev + 8:
                break
            time.sleep(0.05)
        runner2.stop()
    _assert_healthy(game2, before, store, game_id, 2, nev)
    assert [e for e in game2.events if e["type"] == "talked" and e["data"].get("from") == 0], \
        "the seat never offered after the reopen"
    seen: set[tuple] = set()
    for e in game2.events:
        if e["type"] == "talked" and e["data"].get("from") == 0:
            key = (e["turn_no"], e["data"].get("to"))
            assert key not in seen, f"the offer repeated after reopen: {key}"
            seen.add(key)


class _OfflineOnTalk:
    """A ChatModel that goes offline once on the talk question, then answers normally."""

    def __init__(self, inner: ChatModel) -> None:
        self._inner = inner
        self.talk_seen = 0
        self.talk_offline = 0

    def ask(self, messages, timeout, on_text=None, on_thinking=None):
        if "Decision: talk" in messages[-1]["content"]:
            self.talk_seen += 1
            if self.talk_offline == 0:
                self.talk_offline += 1
                raise Offline("the server cut the connection mid-question")
        return self._inner.ask(messages, timeout, on_text, on_thinking)


def test_offline_during_talk_question_is_asked_again(tmp_path, monkeypatch):
    """The model going offline on the talk question costs no turn: the seat is asked again in the
    same turn and plays on."""
    import pactbreaker.runner as rmod
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    game = _game(53, players=2)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-offline.db")
    game_id = store.create(game, game.dice, {"name": "talk-offline"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        fake = _OfflineOnTalk(ChatModel(pretend.url, "pretend-good", effort=""))
        specs = [{"kind": "llm", "name": "P0", "model": fake, "time_limit": 30}, *_bot_seats(1)]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if any(e["type"] == "turn_ended" and e["seat"] == 0 for e in game.events):
                break
            time.sleep(0.05)
        runner.stop()
        assert fake.talk_offline == 1, "the talk question never went offline"
        assert fake.talk_seen >= 2, "the offline talk question was not asked again"
        assert not [e for e in game.events if e["type"] == "fallback" and e["seat"] == 0], \
            "the offline talk question cost seat 0 its turn"
    _assert_healthy(game, before, store, game_id, 2, nev)


def test_budget_used_up_waits_without_losing_the_turn(tmp_path):
    """A shared Budget runs out: the refused request is never sent and the game waits, with no emergency
    move; with a higher limit it goes on from there."""
    game = _game(54, players=2)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-budget.db")
    game_id = store.create(game, game.dice, {"name": "talk-budget"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        budget = Budget(2)
        model = ChatModel(pretend.url, "pretend-good", effort="", budget=budget)
        specs = [{"kind": "llm", "name": "P0", "model": model, "time_limit": 30}, *_bot_seats(1)]
        runner = Runner(game, specs, store, game_id, publish=None, sleep=time.sleep)
        runner.start()
        try:
            end = time.monotonic() + 8
            while runner.status()["state"] != "offline" and time.monotonic() < end:
                time.sleep(0.01)
            status = runner.status()
            assert status["state"] == "offline" and "used up" in status["message"], status
            time.sleep(0.3)
            assert budget.used == 2, f"the budget was not respected: used={budget.used}"
            # placement + talk reached the model; the turn question was refused before it was sent
            assert _request_count(pretend, seat=0) == 2, "a refused request was still sent"
            assert not [e for e in game.events if e["type"] == "fallback"], "an emergency move for somebody who pays"
        finally:
            runner.stop()
        budget.allow(10_000)
        game, _meta = store.load(game_id)
        runner, state = _run_to_end(game, specs, store, game_id)
        assert state == "over", f"the game did not finish: {state}"
    _assert_healthy(game, before, store, game_id, 2, nev)


def test_message_limit_zero_never_asks_the_talk_question(tmp_path):
    """messages_per_turn = 0: the talk question is never asked and nothing is ever said."""
    game = _game(55, players=2, messages_per_turn=0, public_messages_per_turn=0, pacts=False)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-limit0.db")
    game_id = store.create(game, game.dice, {"name": "talk-limit0"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        runner, state = _run_to_end(game, _llm_seats(pretend, 2), store, game_id)
        assert state == "over", f"the game did not finish: {state}"
        assert _request_count(pretend, kind="talk") == 0, \
            "the talk question was asked with no messages allowed"
        assert not [e for e in game.events if e["type"] == "talked"], \
            "a message was played with no messages allowed"
    _assert_healthy(game, before, store, game_id, 2, nev)


def test_pacts_off_still_asks_the_talk_question_but_signs_no_pact(tmp_path):
    """pacts = False: the talk question is still asked, but no offer is made and no pact signed."""
    game = _game(56, players=2, pacts=False)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-pacts-off.db")
    game_id = store.create(game, game.dice, {"name": "talk-pacts-off"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        runner, state = _run_to_end(game, _llm_seats(pretend, 2), store, game_id)
        assert state == "over", f"the game did not finish: {state}"
        assert _request_count(pretend, kind="talk") >= 1, "the talk question was not asked with pacts off"
        assert not [e for e in game.events if e["type"] == "talked"], "a message was played with pacts off"
        assert not [e for e in game.events if "pact" in e["type"]], "a pact was made with pacts off"
    _assert_healthy(game, before, store, game_id, 2, nev)


def test_knocked_out_seat_is_never_asked(tmp_path):
    """A seat eliminated before the game starts (owns nothing, dead) is never asked anything."""
    game = _game(57, players=2)
    st = game.state
    for t in range(len(st.owner)):
        if st.owner[t] == 1:
            st.owner[t] = 0  # hand the land to seat 0, keep its armies so conservation holds
    st.players[1].alive = False
    st.players[1].rank = 2
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "talk-knockout.db")
    game_id = store.create(game, game.dice, {"name": "talk-knockout"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        runner, state = _run_to_end(game, _llm_seats(pretend, 2), store, game_id)
        assert state == "over", f"the game did not finish: {state}"
        assert _request_count(pretend, seat=1) == 0, "a knocked out seat was asked"
        assert not [e for e in game.events if e["type"] == "talked" and e["data"].get("from") == 1], \
            "a knocked out seat spoke"
    _assert_healthy(game, before, store, game_id, 2, nev)


# ---------------------------------------------------------------------------
# Area 3: answers that end the attacks and the turn together (llm/protocol.py)
# ---------------------------------------------------------------------------


def _answer_text(actions, diary="the diary line"):
    return json.dumps({"diary": diary, "actions": actions})


def _parse(kind, actions):
    return parse(_answer_text(actions), kind)[0]


def test_attack_answer_combining_end_attacks_and_end_turn_is_normalised():
    """[attack, end_attacks, end_turn] means one thing — attack, then end the turn. The redundant
    end_attacks is dropped and the answer is accepted, not rejected."""
    acts = _parse("attack", [{"type": "attack", "from": 1, "to": 2},
                             {"type": "end_attacks"}, {"type": "end_turn"}])
    assert [a["type"] for a in acts] == ["attack", "end_turn"]
    assert acts[0]["from"] == 1 and acts[0]["to"] == 2  # the attack itself is kept


def test_attack_answer_combining_after_talk_is_normalised():
    acts = _parse("attack", [{"type": "message", "to": "all", "text": "hold"},
                             {"type": "attack", "from": 1, "to": 2},
                             {"type": "end_attacks"}, {"type": "end_turn"}])
    assert [a["type"] for a in acts] == ["message", "attack", "end_turn"]


def test_attack_answer_combining_without_an_attack_is_normalised():
    assert _parse("attack", [{"type": "end_attacks"}, {"type": "end_turn"}]) == [{"type": "end_turn"}]


def test_attack_answer_with_end_turn_before_end_attacks_is_rejected():
    with pytest.raises(BadAnswer):
        _parse("attack", [{"type": "attack", "from": 1, "to": 2},
                          {"type": "end_turn"}, {"type": "end_attacks"}])


def test_attack_answer_with_two_end_attacks_is_rejected():
    with pytest.raises(BadAnswer):
        _parse("attack", [{"type": "attack", "from": 1, "to": 2},
                          {"type": "end_attacks"}, {"type": "end_attacks"}])


def test_attack_answer_with_two_end_turns_is_rejected():
    with pytest.raises(BadAnswer):
        _parse("attack", [{"type": "attack", "from": 1, "to": 2},
                          {"type": "end_turn"}, {"type": "end_turn"}])


def test_attack_answer_end_attacks_alone_is_accepted():
    acts = _parse("attack", [{"type": "attack", "from": 1, "to": 2}, {"type": "end_attacks"}])
    assert [a["type"] for a in acts] == ["attack", "end_attacks"]


def test_attack_answer_attack_alone_is_accepted():
    assert [a["type"] for a in _parse("attack", [{"type": "attack", "from": 1, "to": 2}])] == ["attack"]


def test_move_answer_with_end_turn_is_normalised_to_the_move_alone():
    """The one move ends the turn by itself, so a trailing end_turn is dropped — the engine must
    never see end_turn after the turn already ended."""
    acts = _parse("move", [{"type": "move", "from": 1, "to": 2, "armies": 1}, {"type": "end_turn"}])
    assert acts == [{"type": "move", "from": 1, "to": 2, "armies": 1}]


def test_move_answer_with_two_moves_is_rejected():
    with pytest.raises(BadAnswer):
        _parse("move", [{"type": "move", "from": 1, "to": 2, "armies": 1},
                        {"type": "move", "from": 2, "to": 3, "armies": 1}, {"type": "end_turn"}])


def test_move_answer_end_turn_alone_is_accepted():
    assert _parse("move", [{"type": "end_turn"}]) == [{"type": "end_turn"}]


def test_move_answer_move_alone_is_accepted():
    assert [a["type"] for a in _parse("move", [{"type": "move", "from": 1, "to": 2, "armies": 1}])] == ["move"]


def _find_attack(st, seat):
    for src in range(len(st.owner)):
        if st.owner[src] != seat or st.armies[src] < 2:
            continue
        for nb in st.world.neighbours(src):
            if st.owner[nb] != seat:
                return src, nb
    return None


def _find_move(st, seat):
    for src in range(len(st.owner)):
        if st.owner[src] == seat and st.free_armies(src) >= 1:
            for nb in st.world.neighbours(src):
                if st.owner[nb] == seat:
                    return src, nb
    return None


class _CombinedEndModel(ChatModel):
    """Plays seat 0's attack and move questions with the combined shapes, so the normalised
    answers go through the real engine. Until the seat has moved it answers an attack question
    with [attack, end_attacks] (on to the move); afterwards with [attack, end_attacks, end_turn]
    (the turn ends from the attack phase). A move question is answered [move, end_turn]."""

    def __init__(self, url, model, game, seat, **kw):
        super().__init__(url, model, **kw)
        self._game = game
        self._seat = seat
        self.combined_attack = 0
        self.combined_move = 0

    def ask(self, messages, timeout, on_text=None, on_thinking=None):
        text = " ".join(m.get("content", "") for m in messages if isinstance(m, dict))
        st = self._game.state
        seat = self._seat
        if st.phase == Phase.ATTACK and st.turn.seat == seat and "Decision: attack." in text:
            pair = _find_attack(st, seat)
            if pair and self.combined_move == 0:
                return Reply(text=json.dumps({"diary": "attack, then move", "actions": [
                    {"type": "attack", "from": pair[0], "to": pair[1]}, {"type": "end_attacks"}]}))
            if pair:
                self.combined_attack += 1
                return Reply(text=json.dumps({"diary": "attack, then done", "actions": [
                    {"type": "attack", "from": pair[0], "to": pair[1]},
                    {"type": "end_attacks"}, {"type": "end_turn"}]}))
        if st.phase == Phase.MOVE and st.turn.seat == seat and "Decision: move." in text:
            pair = _find_move(st, seat)
            if pair:
                self.combined_move += 1
                return Reply(text=json.dumps({"diary": "move, then done", "actions": [
                    {"type": "move", "from": pair[0], "to": pair[1], "armies": 1}, {"type": "end_turn"}]}))
        return super().ask(messages, timeout, on_text=on_text, on_thinking=on_thinking)


def test_combined_end_answers_end_the_turn_exactly_once(tmp_path):
    """The combined attack and move answers, played through the real engine: both shapes are
    exercised, every turn ends at most once, and the game stays healthy."""
    game = _game(60, players=2, final_plague_round=3)
    nev = len(game.events)
    before = _snapshot(game)
    store = Store(tmp_path / "combined-end.db")
    game_id = store.create(game, game.dice, {"name": "combined-end"})
    with PretendLLM(characters=("pretend-good",), delay=0.001) as pretend:
        model = _CombinedEndModel(pretend.url, "pretend-good", game, 0, effort="")
        specs = [{"kind": "llm", "name": "P0", "model": model, "time_limit": 30},
                 {"kind": "bot", "name": "P1", "bot": "greedy"}]
        runner, state = _run_to_end(game, specs, store, game_id)
        assert state == "over", f"the game did not finish: {state}"
        assert model.combined_move >= 1, "the combined move answer was never played"
        assert model.combined_attack >= 1, "the combined attack answer was never played"
        started = [e for e in game.events if e["type"] == "turn_started"]
        ended = [e for e in game.events if e["type"] == "turn_ended"]
        assert len(ended) <= len(started), "more turns ended than started"
    _assert_healthy(game, before, store, game_id, 2, nev)


# ---------------------------------------------------------------------------
# Area 4: what other seats and spectators see — the visibility wall (views.py)
# ---------------------------------------------------------------------------


def _pact_game(seed: int, players: int = 3) -> Game:
    game = _game(seed, players=players)
    game.state.pacts.append(Pact(id=1, a=0, b=1,
                                 terms={"secret": True, "text": "MKPACT-term"},
                                 signed_round=1, last_round=1,
                                 stakes={0: [[3, 2]], 1: [[4, 1]]}, sweeteners={0: [[5, 1]]}))
    return game


def test_secret_pact_is_hidden_from_the_view_of_a_seat_not_in_it():
    """A secret pact is shown to its two parties and to spectators, never to another seat."""
    game = _pact_game(70)
    blob0 = json.dumps(views.view(game, 0))
    blob1 = json.dumps(views.view(game, 1))
    blob2 = json.dumps(views.view(game, 2))
    blob_spec = json.dumps(views.spectator(game))
    assert "MKPACT-term" in blob0 and "MKPACT-term" in blob1, "a party cannot see its own pact"
    assert "MKPACT-term" not in blob2, "a seat not in the pact saw a secret pact"
    assert "MKPACT-term" in blob_spec, "the spectator could not see the pact"


def test_secret_pact_stakes_are_shown_only_to_parties_and_spectators():
    game = _pact_game(71)
    p0 = views.view(game, 0)["pacts"]
    p2 = views.view(game, 2)["pacts"]
    ps = views.spectator(game)["pacts"]
    assert len(p0) == 1 and "stakes" in p0[0], "a party cannot see the pact stakes"
    assert p2 == [], "a seat not in the pact saw the secret pact at all"
    assert len(ps) == 1 and "stakes" in ps[0], "the spectator could not see the pact stakes"


def test_private_message_events_are_hidden_from_seats_not_in_them():
    """events_for is the stream's filter: a private message reaches its two seats and the
    spectator, never another seat or an outsider; a public event reaches everybody."""
    priv = {"no": 1, "type": "message", "visible_to": [0, 1],
            "data": {"from": 0, "to": 1, "text": "MKPRIV-wolf"}}
    pub = {"no": 2, "type": "roll", "visible_to": None, "data": {"rolls": [6]}}
    events = [priv, pub]
    t0 = [e["type"] for e in views.events_for(events, 0)]
    t2 = [e["type"] for e in views.events_for(events, 2)]
    ts = [e["type"] for e in views.events_for(events, None)]
    to = [e["type"] for e in views.events_for(events, "outsider")]
    assert t0.count("message") == 1, "a party did not see the private message"
    assert t2.count("message") == 0, "a seat not in the message saw it"
    assert ts.count("message") == 1, "the spectator did not see the private message"
    assert to.count("message") == 0, "an outsider saw a private message"
    assert t2.count("roll") == 1 and to.count("roll") == 1, "a public event was hidden"


def test_public_pact_is_shown_to_every_seat_but_a_secret_one_is_not():
    game = _game(73, players=3)
    game.state.pacts.append(Pact(id=1, a=0, b=1, terms={"secret": False, "text": "PUBPACT-term"},
                                 signed_round=1, last_round=1))
    game.state.pacts.append(Pact(id=2, a=0, b=2, terms={"secret": True, "text": "SEC2-term"},
                                 signed_round=1, last_round=1))
    blob1 = json.dumps(views.view(game, 1))   # party of pact 1, not of pact 2
    blob2 = json.dumps(views.view(game, 2))   # party of pact 2, not of pact 1
    assert "PUBPACT-term" in blob1 and "PUBPACT-term" in blob2, "a public pact was hidden"
    assert "SEC2-term" not in blob1, "seat 1 saw a secret pact it is not in"
    assert "SEC2-term" in blob2, "seat 2 could not see its own secret pact"


# --- a small self-contained server, so the lifecycle of the stream can be attacked without
# --- importing test_server.py (it installs fake modules into sys.modules at import time) -----


class _SrvEnv:
    """One real GameServer on port 0, with the few calls these tests need."""

    def __init__(self, tmp_path):
        from pactbreaker import server as srv
        self.httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        with open(tmp_path / "data" / "admin-token", encoding="utf-8") as handle:
            self.admin = handle.read().strip()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        try:
            payload = resp.read()
        except (ConnectionError, OSError):
            payload = b""
        conn.close()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload

    def create(self, seats, settings=None):
        status, obj = self.request("POST", "/api/games",
                                   {"settings": settings or {}, "seats": seats}, token=self.admin)
        assert status == 201, (status, obj)
        return obj

    def record(self, gid):
        return self.httpd.find(gid)


class _Sse:
    """One stream reader: connects, then drains whatever the server sends within a window."""

    def __init__(self, env, path, token=None):
        self.sock = socket.create_connection(("127.0.0.1", env.port), timeout=5)
        req = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{env.port}\r\n"
        if token:
            req += f"Authorization: Bearer {token}\r\n"
        self.sock.sendall((req + "\r\n").encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("server closed before the headers")
            self.buf += chunk
        self.head, self.buf = self.buf.split(b"\r\n\r\n", 1)

    @property
    def status(self):
        return int(self.head.split(b" ", 2)[1])

    def drain(self, window=0.5):
        """Every record the server sends within `window` seconds; [] when nothing more comes."""
        self.sock.settimeout(window)
        out = []
        try:
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                self.buf += chunk
                while b"\n\n" in self.buf:
                    record, self.buf = self.buf.split(b"\n\n", 1)
                    for line in record.split(b"\n"):
                        if line.startswith(b"data: "):
                            out.append(json.loads(line[6:].decode()))
        except socket.timeout:
            pass
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def test_thoughts_stay_out_of_the_stream_until_the_last_person_is_replaced(tmp_path):
    """Lifecycle x stream: while a person sits, a thinking record is gated from the host too;
    once the last person is replaced the minds open and the host sees the buffered thoughts."""
    env = _SrvEnv(tmp_path)
    try:
        gid = env.create([{"kind": "person", "name": "Ann"}, {"kind": "bot", "name": "B", "bot": "greedy"}],
                         settings={"players": 2})["id"]
        env.request("POST", f"/api/games/{gid}/stop", {}, token=env.admin)
        record = env.record(gid)
        assert record is not None and not record.minds_open(), "a game with a person must have minds closed"
        record.hub.publish("thinking", {"seat": 0, "text": "MKTHINK-1"})

        # minds closed: the host stream gets status and events, never the thought
        stream = _Sse(env, f"/api/games/{gid}/live", token=record.host_token)
        assert stream.status == 200
        first = json.dumps(stream.drain(0.2))
        stream.close()
        assert "MKTHINK-1" not in first, "a thought streamed while a person was still seated"

        # replace the last person: minds open, the buffered thought reaches the host
        status, _ = env.request("POST", f"/api/games/{gid}/replace",
                                {"seat": 0, "spec": {"kind": "bot", "name": "New", "bot": "greedy"}},
                                token=record.host_token)
        assert status == 200
        assert record.minds_open(), "with no person left the minds must be open"
        record.hub.publish("thinking", {"seat": 0, "text": "MKTHINK-2"})
        stream2 = _Sse(env, f"/api/games/{gid}/live", token=record.host_token)
        second = json.dumps(stream2.drain(0.2))
        stream2.close()
        assert "MKTHINK-2" in second, "the host did not see the thought after the minds opened"
        assert "MKTHINK-1" in second, "the buffered thought was lost when the minds opened"
    finally:
        env.close()
