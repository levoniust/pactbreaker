"""Attack review round 4: Windows and timing (gate A6).

Forced-order attacks, every ordering made with a ``threading.Event`` or a
controlled sleep -- never with luck:

1. a store stuck while the runner saves (locked database file, full disk):
   does ``stop()`` return promptly, as the runner docstring promises?
2. a save that fails mid-game (disk full, a second program on the same
   ``games.db``): does the runner report the error state its docstring
   promises, and does the failed action stay visible in views?
3. the host pressing stop and continue at the same moment: does the record
   lock claim the decision, as its own comment promises?
4. two programs writing the same save: does the file survive?
5. a store that fails three saves then works: does the retry end the same
   complete game (an LLM, a bot and a person seat), losing nothing, doubling
   nothing, publishing nothing the store never got?
6. an error in the runner thread: does the host's continue bring it back?

Every attack here is a regression test for a finding that round 4 proved and
this change fixed; each one now passes, and must keep passing. The forced
orderings use a ``threading.Event`` or a controlled sleep, never luck.
"""
from __future__ import annotations

import copy
import threading
import time

import pytest

from pactbreaker import simulate
from pactbreaker.runner import Runner
from pactbreaker.server import GameRecord, Handler
from pactbreaker.store import Store


def _game(players: int = 2, seed: int = 1):
    return simulate._build_game(players, seed, 1, "mixed", {})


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
# 1. a stuck store: stop() must return promptly (runner docstring: "always
#    returns within about STOP_JOIN_SECONDS")
# ---------------------------------------------------------------------------


def test_stop_returns_promptly_while_the_store_is_stuck(tmp_path):
    """A locked database file or a full disk blocks the save, and the save runs under the
    runner lock. stop() must not wait for that lock: it sets the stop flag without it and takes
    the lock only to wake waiters, with a timeout, so it returns within STOP_JOIN_SECONDS."""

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
    runner = Runner(game, _bot_seats(), store, game_id)
    runner.start()
    try:
        assert store.entered.wait(5), "the runner never reached a save"
        done = threading.Event()

        def stop_soon():
            runner.stop()
            done.set()

        threading.Thread(target=stop_soon, daemon=True).start()
        returned = done.wait(2.0)  # STOP_JOIN_SECONDS is 1.5
        store.stuck.set()
        assert returned, (
            "stop() did not return within about STOP_JOIN_SECONDS while the store was "
            "stuck: the save holds the runner lock, and stop() waits for the lock"
        )
    finally:
        store.stuck.set()
        runner.stop()


# ---------------------------------------------------------------------------
# 2. a save that fails: the runner must not hang the game (docstring:
#    "unexpected errors must not hang the game: state 'error', game saved"),
#    and round 3's rule holds: nobody sees an action before it is saved
# ---------------------------------------------------------------------------


class _FailingStore(Store):
    """First save ok, every save after fails -- disk full, or a second program
    won the write on the same games.db."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.appends = 0
        self.fail_after = 1

    def append(self, *args, **kwargs):
        self.appends += 1
        if self.appends > self.fail_after:
            raise OSError(28, "No space left on device")
        return super().append(*args, **kwargs)


def _run_until_the_save_fails(tmp_path):
    store = _FailingStore(tmp_path / "g.db")
    game = _game()
    game_id = store.create(game, game.dice, {})
    runner = Runner(game, _bot_seats(), store, game_id)
    runner.start()
    assert _wait_until(lambda: store.appends >= 2), "the runner never reached the failing save"
    # the failed move is rolled back and the runner retries the turn (state 'offline'), like an
    # offline model; the thread does not die, so wait for the retry instead of joining it
    assert _wait_until(lambda: runner.status()["state"] == "offline"), \
        "the runner did not fall back to retrying the failed save"
    return store, game_id, runner


def test_a_failed_save_leaves_the_game_retrying_not_silently_dead(tmp_path):
    """A failed save must not leave the game silently dead: the old error path saved first and a
    broken store hid the state, so status() kept reporting the old state forever. The runner now
    rolls the move back and retries it, visibly (state 'offline'), like an offline model."""
    store, game_id, runner = _run_until_the_save_fails(tmp_path)
    try:
        state = runner.status()["state"]
        assert state == "offline", (
            f"status says {state!r} after the save failed: the runner must retry the rolled-back "
            "move (state 'offline'), not sit in a stale state while the store is broken"
        )
    finally:
        runner.stop()


def test_a_failed_save_does_not_leave_an_unsaved_action_visible(tmp_path):
    store, game_id, runner = _run_until_the_save_fails(tmp_path)
    try:
        in_memory = runner.read(lambda g: len(g.events))
        on_disk = len(store.load(game_id)[0].events)
        assert in_memory == on_disk, (
            f"views would show {in_memory - on_disk} action(s) the store never got; "
            "they vanish on reopen"
        )
    finally:
        runner.stop()


# ---------------------------------------------------------------------------
# 3. stop and continue at the same moment: the record lock claims the decision
# ---------------------------------------------------------------------------


def test_continue_during_a_pending_stop_does_not_claim_the_game_resumed(tmp_path):
    """The record lock "claims the decision (two presses at once start one runner)". Stop must
    claim ``record.stopped`` under that lock BEFORE it stops the runner, so a continue that slips
    into the stop sees the pending stop and takes the restart path (stop the old runner, reload,
    start a new one) instead of answering 200 through the paused path for a game that is dying."""

    class FakeServer:
        def __init__(self, store):
            self.store = store
            self.book = None  # person and bot seats need no model
            self.log_lines: list[str] = []
            self.lock = threading.RLock()

    class FakeHandler:
        def __init__(self, server):
            self.server = server
            self.responses: list[tuple[int, dict]] = []

        def _json(self, code, obj):
            self.responses.append((code, obj))

        _host_stop = Handler._host_stop
        _host_continue = Handler._host_continue
        _rebuild_runner = Handler._rebuild_runner
        _needs_budget = Handler._needs_budget
        _refuse_without_model = Handler._refuse_without_model
        _model_gone = Handler._model_gone
        _BAD_BODY = Handler._BAD_BODY

        def _opt_cloud_requests(self):
            return None  # no body
        _resolve_models = Handler._resolve_models
        _publish_hook = Handler._publish_hook
        _record_if_over = Handler._record_if_over
        _maybe_interviews = Handler._maybe_interviews
        _interviews_meta = Handler._interviews_meta

    game = _game()
    store = Store(tmp_path / "g.db")
    game_id = store.create(game, game.dice, {})
    seats = [{"kind": "person", "name": "P0"},  # waits for ever: no time limit
             {"kind": "bot", "name": "B1", "bot": "greedy"}]
    runner = Runner(game, seats, store, game_id, publish=None, sleep=time.sleep)
    record = GameRecord(id=game_id, game=game, runner=runner, host_token="host",
                        seat_tokens={0: "tok0"}, seats=seats, open_minds=False)
    runner.start()
    try:
        real_stop = runner.stop

        def slow_stop():  # stand-in for the 1.5 s join of a busy runner thread
            time.sleep(0.5)
            real_stop()

        runner.stop = slow_stop
        handler = FakeHandler(FakeServer(store))
        stop_done = threading.Event()

        def press_stop():
            handler._host_stop(record)
            stop_done.set()

        threading.Thread(target=press_stop, daemon=True).start()
        time.sleep(0.1)  # stop has claimed record.stopped and is inside its slow stop
        handler._host_continue(record)
        cont_code = handler.responses[-1][0]
        assert stop_done.wait(5), "the stop press never finished"
        # the continue saw the pending stop and took the restart path: it replaced the runner and
        # reloaded from the store, so the game really resumes -- it did not answer 200 through the
        # paused path for a game that was dying, leaving record.runner untouched
        assert cont_code == 200, f"continue answered {cont_code}, not 200"
        assert not record.stopped, "the record is still stopped after a continue claimed it"
        assert record.runner is not runner, (
            "continue took the paused path for a game that was stopping: stop does not claim "
            "record.stopped under the record lock, so the claim is half-implemented"
        )
    finally:
        runner.stop()
        if record.runner is not runner:
            record.runner.stop()


# ---------------------------------------------------------------------------
# 4. two programs on the same games.db: the save survives (this one holds)
# ---------------------------------------------------------------------------


def test_a_second_program_on_the_same_save_cannot_write_over_it(tmp_path):
    """The second program opened the game before the first saved anything and
    now plays from event 0: its write check refuses every save, so its runner retries
    the turn (state 'offline') and the file keeps the first program's chain."""
    store = Store(tmp_path / "g.db")
    game = _game()
    game_id = store.create(game, game.dice, {})
    first = Runner(game, _bot_seats(), store, game_id)
    first.start()
    assert _wait_until(lambda: len(store.load(game_id)[0].events) >= 2)
    first.stop()
    saved = len(store.load(game_id)[0].events)
    assert saved >= 1

    second_game = copy.deepcopy(_game())  # the same opening, zero events saved
    second = Runner(second_game, _bot_seats(), store, game_id)
    second.start()
    try:
        # the second runner's save is refused (the game drifted from the saved chain), so it
        # retries the turn like an offline model instead of writing over the file
        assert _wait_until(lambda: second.status()["state"] == "offline"), \
            "the second runner never noticed the save was refused"
        loaded, _meta = store.load(game_id)
        assert len(loaded.events) == saved, "the second program wrote over the save"
        assert [(e["no"], e["type"]) for e in loaded.events] == \
            [(e["no"], e["type"]) for e in game.events][:saved], "the chain changed"
    finally:
        second.stop()


# ---------------------------------------------------------------------------
# 5. a store that fails three saves then works: the retry must end the same
#    complete game, losing nothing, doubling nothing, and publishing nothing
#    the store never got -- for an LLM seat, a bot seat and a person seat
# ---------------------------------------------------------------------------


class _FailThenWorkStore(Store):
    """Fails its first ``fail_n`` saves (a full-disk stand-in), then works again."""

    def __init__(self, *args, fail_n: int = 3, **kwargs):
        super().__init__(*args, **kwargs)
        self.appends = 0
        self.fail_n = fail_n

    def append(self, *args, **kwargs):
        self.appends += 1
        if self.appends <= self.fail_n:
            raise OSError(28, "No space left on device")
        return super().append(*args, **kwargs)


def _play_one_game(store, seat0, publish=None, shape: str = "starter", changes: dict | None = None):
    """One small game to the end; returns (game, runner, game_id)."""
    game = simulate._build_game(2, 1, 1, shape, changes or {})
    game_id = store.create(game, game.dice, {})
    runner = Runner(game, [seat0, {"kind": "bot", "name": "B", "bot": "greedy"}],
                    store, game_id, publish=publish, sleep=time.sleep)
    runner.start()
    return game, runner, game_id


def _finish(runner, timeout: float = 12.0) -> str:
    assert _wait_until(lambda: runner.status()["state"] in ("over", "error"), timeout), \
        "the game never ended"
    return runner.status()["state"]


@pytest.mark.parametrize("kind", ["bot", "person", "llm"])
def test_a_store_that_fails_three_times_then_works(tmp_path, monkeypatch, kind):
    """A store that fails three saves and then works: every failed move is rolled back and retried
    (state 'offline'), so the game still ends as the same complete game -- no event lost, none
    doubled, and the live stream never carried an event the store never got. The failing turn is
    taken by an LLM seat, a bot seat and a person seat in turn."""
    import pactbreaker.runner as runner_mod
    monkeypatch.setattr(runner_mod, "OFFLINE_RETRY_SECONDS", 0.02)

    server = None
    try:
        if kind == "llm":
            from pactbreaker.llm.connect import ChatModel
            from pretend_llm import PretendLLM
            server = PretendLLM(characters=("pretend-good",), delay=0.01).start()
            seat0 = {"kind": "llm", "name": "P",
                     "model": ChatModel(server.url, "pretend-good", effort=""), "time_limit": 5}
        elif kind == "person":
            seat0 = {"kind": "person", "name": "P", "time_limit": 0.05}
        else:
            seat0 = {"kind": "bot", "name": "P", "bot": "greedy"}

        published: list = []
        store = _FailThenWorkStore(tmp_path / "g.db", fail_n=3)
        # the llm and person seats play a longer game than a bot; a smaller ring map keeps the case
        # inside the per-test time budget without changing what is proven (the same save/retry path)
        shape, changes = ("starter", None) if kind == "bot" else ("ring", {"territories": 12})
        game, runner, game_id = _play_one_game(
            store, seat0,
            publish=lambda k, d: published.append((d["no"], d["type"])) if k == "event" else None,
            shape=shape, changes=changes)
        try:
            assert _finish(runner) == "over", "the game did not finish after the failed saves"
            chain = [(e["no"], e["type"]) for e in game.events]
            saved = [(e["no"], e["type"]) for e in store.load(game_id)[0].events]
            assert saved == chain, "the store and the game disagree: an event was lost or doubled"
            nos = [n for n, _ in chain]
            assert nos == list(range(1, len(nos) + 1)), "event numbers are not one unique run"
            assert set(published) <= set(chain), "the live stream carried an event the store never got"
            assert len(published) == len(set(published)), "the live stream repeated an event"
        finally:
            runner.stop()

        if kind == "bot":  # the bot seat is fully deterministic: end as a clean run ends.
            # (a person seat's turn is timed, so a retried turn can land in a different moment;
            #  its invariants above still prove nothing was lost, doubled or published unsaved)
            clean_game, clean_runner, _ = _play_one_game(Store(tmp_path / "clean.db"), seat0)
            try:
                assert _finish(clean_runner) == "over"
                assert [(e["no"], e["type"]) for e in clean_game.events] == chain, \
                    "the game ended differently than a clean run would have"
            finally:
                clean_runner.stop()
    finally:
        if server is not None:
            server.stop()


# ---------------------------------------------------------------------------
# 6. an error in the runner thread must be recoverable: the host's continue
#    brings the game back (finding 1a's recovery: stop + continue)
# ---------------------------------------------------------------------------


def test_continue_after_an_error_brings_the_game_back(tmp_path):
    """An unexpected error in the runner thread sets state 'error' and publishes it before the
    (possibly failing) save is tried, so the host sees it. A stop then a continue must reload the
    last saved game and a new runner carries on -- prove the continue really brings it back."""

    class FakeServer:
        def __init__(self, store):
            self.store = store
            self.book = None  # bot seats need no model
            self.log_lines: list[str] = []
            self.lock = threading.RLock()

    class FakeHandler:
        def __init__(self, server):
            self.server = server
            self.responses: list[tuple[int, dict]] = []

        def _json(self, code, obj):
            self.responses.append((code, obj))

        _host_stop = Handler._host_stop
        _host_continue = Handler._host_continue
        _rebuild_runner = Handler._rebuild_runner
        _needs_budget = Handler._needs_budget
        _refuse_without_model = Handler._refuse_without_model
        _model_gone = Handler._model_gone
        _BAD_BODY = Handler._BAD_BODY

        def _opt_cloud_requests(self):
            return None  # no body
        _resolve_models = Handler._resolve_models
        _publish_hook = Handler._publish_hook
        _record_if_over = Handler._record_if_over
        _maybe_interviews = Handler._maybe_interviews
        _interviews_meta = Handler._interviews_meta

    store = Store(tmp_path / "g.db")
    game = simulate._build_game(2, 1, 1, "starter", {})
    game_id = store.create(game, game.dice, {})
    seats = _bot_seats()
    real_act = game.act
    calls = {"n": 0}

    def act_that_breaks(seat, action):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("boom")  # unexpected: not a RuleError, not a save failure
        return real_act(seat, action)

    game.act = act_that_breaks
    runner = Runner(game, seats, store, game_id, publish=None, sleep=time.sleep)
    runner.start()
    record = None
    try:
        assert _wait_until(lambda: runner.status()["state"] == "error"), \
            "the runner never reached the error state"
        record = GameRecord(id=game_id, game=game, runner=runner, host_token="host",
                            seat_tokens={}, seats=seats, open_minds=False)
        handler = FakeHandler(FakeServer(store))
        handler._host_stop(record)
        assert record.stopped, "stop did not claim the record"
        handler._host_continue(record)
        assert handler.responses[-1][0] == 200, "continue did not answer 200"
        assert record.runner is not runner, "continue did not start a new runner"
        new_runner = record.runner
        assert _wait_until(lambda: new_runner.status()["state"] != "error"
                           and len(record.game.events) > 1), \
            f"the game did not come back after continue: {new_runner.status()}"
    finally:
        runner.stop()
        if record is not None and record.runner is not runner:
            record.runner.stop()