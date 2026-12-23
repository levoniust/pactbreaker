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

Each ``@pytest.mark.xfail(strict=True)`` test states the behaviour the code
promises in its own docstring/comment and fails until that is fixed. The
plain tests document what already holds.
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


@pytest.mark.xfail(strict=True, reason="the save runs under the runner lock, so stop() waits for "
                                       "the lock instead of honouring STOP_JOIN_SECONDS")
def test_stop_returns_promptly_while_the_store_is_stuck(tmp_path):
    """A locked database file or a full disk blocks the save; the save runs
    under the runner lock, so stop() waits for the lock instead of honouring
    its join timeout: every player of the game hangs until the store wakes up."""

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
    runner._thread.join(5)
    return store, game_id, runner


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # the runner's death is the point
@pytest.mark.xfail(strict=True, reason="a failed save kills the runner silently: the error path "
                                       "saves first, and that save fails too")
def test_a_failed_save_leaves_the_game_in_an_error_state(tmp_path):
    store, game_id, runner = _run_until_the_save_fails(tmp_path)
    state = runner.status()["state"]
    assert state == "error", (
        f"status says {state!r} after the save failed: the thread is dead but the game "
        "looks alive, and it stays that way after the store recovers"
    )


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # the runner's death is the point
@pytest.mark.xfail(strict=True, reason="the failed action stays in memory; views read through "
                                       "Runner.read, so they show an action the store never got")
def test_a_failed_save_does_not_leave_an_unsaved_action_visible(tmp_path):
    store, game_id, runner = _run_until_the_save_fails(tmp_path)
    in_memory = runner.read(lambda g: len(g.events))
    on_disk = len(store.load(game_id)[0].events)
    assert in_memory == on_disk, (
        f"views would show {in_memory - on_disk} action(s) the store never got; "
        "they vanish on reopen"
    )


# ---------------------------------------------------------------------------
# 3. stop and continue at the same moment: the record lock claims the decision
# ---------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="stop does not claim record.stopped under the record lock, "
                                       "so a concurrent continue answers 200 for a dying game")
def test_continue_during_a_pending_stop_does_not_claim_the_game_resumed(tmp_path):
    """The record lock "claims the decision (two presses at once start one
    runner)". Continue claims; stop does not -- it sets ``record.stopped``
    after ``runner.stop()`` returns, so a continue that slips into the stop
    takes the paused path and answers 200 for a game that ends stopped and
    dead."""

    class FakeHandler:
        def __init__(self):
            self.responses: list[tuple[int, dict]] = []

        def _json(self, code, obj):
            self.responses.append((code, obj))

        _host_stop = Handler._host_stop
        _host_continue = Handler._host_continue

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
        handler = FakeHandler()
        stop_done = threading.Event()

        def press_stop():
            handler._host_stop(record)
            stop_done.set()

        threading.Thread(target=press_stop, daemon=True).start()
        time.sleep(0.1)  # stop is inside; record.stopped is still False
        handler._host_continue(record)
        cont_code = handler.responses[-1][0]
        assert stop_done.wait(5), "the stop press never finished"
        assert not (cont_code == 200 and record.stopped), (
            "continue answered 200 on a game that ended stopped and dead: stop does not "
            "claim record.stopped under the record lock, so the claim is half-implemented"
        )
    finally:
        runner.stop()


# ---------------------------------------------------------------------------
# 4. two programs on the same games.db: the save survives (this one holds)
# ---------------------------------------------------------------------------


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # the losing runner's death is the point
def test_a_second_program_on_the_same_save_cannot_write_over_it(tmp_path):
    """The second program opened the game before the first saved anything and
    now plays from event 0: its write check refuses, its runner dies (the
    failed-save finding above), and the file keeps the first program's chain."""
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
    second._thread.join(5)
    assert not second._thread.is_alive(), "the second runner survived writing over the save"

    loaded, _meta = store.load(game_id)
    assert len(loaded.events) == saved, "the second program wrote over the save"
    assert [(e["no"], e["type"]) for e in loaded.events] == \
        [(e["no"], e["type"]) for e in game.events][:saved], "the chain changed"