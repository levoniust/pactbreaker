"""Runs one game in its own thread: asks bots and LlmSeats in turn, waits for people, saves after every action."""

from __future__ import annotations

import contextlib
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any, Callable

from . import views
from .model import Phase, RuleError

if TYPE_CHECKING:  # engine.py and store.py are written at the same time; only the types are needed here
    from .engine import Game
    from .store import Store

__all__ = ["Runner"]

OFFLINE_RETRY_SECONDS = 60.0  # wait this long before asking an offline model again (on the condition)
STOP_JOIN_SECONDS = 1.5  # stop() waits at most this long for a busy runner thread, so it always returns quickly
TEXT_EVENTS = frozenset({"message", "reply", "offer", "answer"})  # events also published as "text"


class SaveFailed(Exception):
    """The store refused to save. The game was put back exactly as it was (Game.checkpoint/restore),
    so memory and file never differ and nothing unsaved is published. Raised inside the lock; the
    runner thread retries the turn like an offline model, a person's submit turns it into a refusal."""


class Runner:
    """Plays one game until it is over, stopped, or paused between turns.

    The game is only ever touched while holding `self._cv` (an RLock-based condition), so people acting
    from other threads and the runner thread can never interleave a change. Long calls (a bot reading,
    an LLM deciding) run outside the lock; every wait runs on the condition, so stop() stays prompt.
    """

    def __init__(self, game: Game, seats: list[dict[str, Any]], store: Store | None, game_id: str | None,
                 publish: Callable[[str, Any], None] | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.game = game
        self.store = store
        self.game_id = game_id
        load = getattr(store, "thoughts", None)  # a resumed game goes on with the thoughts and diaries it had
        self.thoughts: list[dict[str, Any]] = list(load(game_id)) if load is not None and game_id is not None else []
        self.counted = True  # False once a seat was replaced: the game no longer counts for Elo
        self.stats = [{"questions": 0, "retries": 0, "seconds": 0.0} for _ in seats]  # per seat, only LLM seats count
        self.last_error: str | None = None  # details of a program mistake; never part of an event, those are public
        self._publish = publish
        self._sleep = sleep  # kept for the contract; waiting happens on the condition so stop() is prompt
        self._clock = clock
        self._seats = [dict(s) for s in seats]
        self._cv = threading.Condition(threading.RLock())
        self._thread: threading.Thread | None = None
        self._epoch = 0
        self._thread_active = False
        self._stopped = False
        self._turn_begun: int | None = None  # number of the turn this thread has already worked on
        self._poke = False  # something happened that a waiting runner must re-check
        self._pause_on = False
        self._pause_ack = False
        self._pause_turn_no: int | None = None  # the turn that was running when pause was asked
        self._gens = [0] * len(seats)  # bumped on replace: late answers of the old seat are ignored
        self._bots: dict[int, Any] = {}
        self._llm: dict[int, Any] = {}
        self._deadlines: dict[Any, float] = {}  # person limits: key -> when the wait runs out
        self._spin_key: Any = None  # the awaiting entry seen so often without a new event
        self._spin_events = -1
        self._spin_tries = 0
        # (state, seat, since, message): always replaced as a whole, so status() can read it without the lock
        self._shown: tuple[str, int | None, float, str] = ("running", None, clock(), "not started")
        self._error: str | None = None

    # -- public API ------------------------------------------------------------------

    def start(self) -> None:
        """Start the game thread; calling it again while it runs does nothing."""
        with self._cv:
            if self._thread is not None and self._thread_active and not self._stopped:
                return
            self._epoch += 1
            epoch = self._epoch
            self._stopped = False
            self._turn_begun = None
            if self._thread_active:  # the old thread still waits for a model: do not share its player objects
                self._bots.clear()
                self._llm.clear()
            self._spin_key = None
            self._spin_events = -1
            self._spin_tries = 0
            self._thread_active = True
            self._thread = threading.Thread(target=self._run, args=(epoch,),
                                            name=f"runner-{self.game_id}", daemon=True)
            thread = self._thread
            self._cv.notify_all()
        # Start outside the lock: the new thread must be able to take _cv,
        # and _thread_active (set above) already blocks a second start().
        thread.start()

    def stop(self) -> None:
        """Stop after the current action; always returns within about STOP_JOIN_SECONDS, even while a
        model is thinking, a save is stuck or the runner waits out an offline retry. The stop flag is set
        without the lock (a stuck save must not hide it); the lock is taken only to wake waiters, with a
        timeout, so a stuck save cannot make stop() wait for it. A late save may finish and is then still
        reported: what is saved is shown. The thread acts and asks no more. A late answer is ignored."""
        self._stopped = True
        self._poke = True
        deadline = time.monotonic() + STOP_JOIN_SECONDS
        self._wake()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _wake(self) -> None:
        """Wake waiting threads, without waiting for a stuck save: whoever holds the lock then wakes them itself."""
        if self._cv.acquire(timeout=STOP_JOIN_SECONDS):
            try:
                self._cv.notify_all()
            finally:
                self._cv.release()

    def pause(self, on: bool) -> None:
        """Pause takes effect between turns: the turn running when pause was asked finishes first.
        Going on never waits for a stuck save, like stop()."""
        if not on:
            self._pause_on = False
            self._wake()
            return
        with self._cv:
            if not self._pause_on:
                # Defer only if this turn has begun, also between its steps; a pause asked
                # between turns, or before start(), takes effect at the next loop entry.
                now = self.game.state.turn_no
                self._pause_turn_no = now if self._turn_begun == now else None
                self._pause_ack = self._turn_begun is None  # nothing runs yet: it holds from this moment
                self._pause_on = True
            self._cv.notify_all()

    def submit(self, seat: int, action: dict[str, Any], number: int) -> list[dict[str, Any]]:
        """A person's action. `number` must be how many events this seat has been allowed to see so far (the view's
        "number"), else RuleError("stale"); nothing changes. Events hidden from the seat neither count nor block it.
        A save failure is RuleError("save_failed"): the game was put back, so the same action may be sent again."""
        with self._cv:
            if self._stopped:
                raise RuleError("stopped", "the runner is stopped")
            if self._pause_on and self._pause_ack:
                raise RuleError("paused", "the game is paused")
            if self._spec(seat).get("kind", "person") != "person":
                raise RuleError("not_a_person", f"seat {seat} is not played by a person")
            current = len(views.events_for(self.game.events, seat))
            if isinstance(number, bool) or not isinstance(number, int) or number != current:
                raise RuleError("stale", f"the game has moved on: {current} events now, this answer said {number}")
            try:
                events = self._commit(lambda: self.game.act(seat, action))
            except SaveFailed:
                self._cv.notify_all()  # a stop may have come while the save was stuck
                raise RuleError("save_failed",
                                "the game could not be saved; the move was not lost, send the same action again") from None
            self._report(events)
            self._poke = True
            self._cv.notify_all()
            return events

    def new_person(self, seat: int) -> None:
        """Another person sits down on a person's seat: they get their own time, not what is left of the old one."""
        with self._cv:
            self._drop_deadlines(seat)
            self._poke = True
            self._cv.notify_all()

    def _drop_deadlines(self, seat: int) -> None:
        for key in [key for key in self._deadlines if key[0] == seat]:
            del self._deadlines[key]

    def replace(self, seat: int, spec: dict[str, Any]) -> None:
        """Another LLM or bot takes the seat; late answers of the old one are ignored; the game stops counting."""
        with self._cv:
            if not isinstance(seat, int) or isinstance(seat, bool) or not 0 <= seat < len(self._seats):
                raise RuleError("bad_seat", f"unknown seat {seat!r}")
            if not isinstance(spec, dict):
                raise RuleError("bad_spec", "a seat spec must be a dict")
            self._seats[seat] = dict(spec)
            self.stats[seat] = {"questions": 0, "retries": 0, "seconds": 0.0}
            self._gens[seat] += 1
            self._bots.pop(seat, None)
            self._llm.pop(seat, None)
            self._drop_deadlines(seat)
            self.counted = False
            self._keep_thought({"no": len(self.game.events), "seat": seat, "turn_no": self.game.state.turn_no,
                                "kind": "replaced", "text": ""})  # the new player does not get the old diary
            self._shown = (*self._shown[:3], "a seat was replaced: the game no longer counts")
            self._poke = True
            self._cv.notify_all()

    def status(self) -> dict[str, Any]:
        """{"state": running|pausing|paused|offline|waiting|stopped|error|over, "seat", "since", "message"}."""
        state, seat, since, message = self._shown  # no lock: a stuck save must not stall every request
        if state not in ("over", "error") and (self._stopped or not self._thread_active):
            return {"state": "stopped", "seat": None, "since": since, "message": "stopped"}  # nobody works on it now
        if state not in ("over", "error") and self._pause_on:
            state = "paused" if self._pause_ack else "pausing"
        return {"state": state, "seat": seat, "since": since, "message": message}

    def read(self, look: Callable[[Any], Any]) -> Any:
        """`look(game)` between two actions: never half an action, and never one that is not saved yet."""
        with self._cv:
            return look(self.game)

    # -- the game thread -------------------------------------------------------------

    def _run(self, epoch: int) -> None:
        try:
            self._loop(epoch)
        except Exception as exc:  # an unexpected error must not hang the game: state "error", published first
            with self._cv:
                if epoch != self._epoch:
                    return  # a newer start() superseded this thread
                self._error = repr(exc)
                self._shown = ("error", self._shown[1], self._clock(), f"runner stopped with an error: {exc!r}")
                self._emit("status", self.status())  # the error is seen before anything else ...
                with suppress(Exception):  # ... then the save is tried; a broken store must not hide it
                    self._save([])
        finally:
            with self._cv:
                if epoch == self._epoch:
                    self._thread_active = False

    def _loop(self, epoch: int) -> None:
        while True:
            seat: int | None = None
            try:
                with self._cv:
                    if epoch != self._epoch or self._stopped:
                        return
                    if self.game.state.phase == Phase.OVER:
                        self._set_state("over", None, "game over")
                        return
                    waiting = self.game.awaiting()
                    if not waiting:
                        self._set_state("over", None, "game over")
                        return
                    w = waiting[0]
                    seat = int(w["seat"])
                    kind = w.get("kind", "turn")
                    # pause only between turns: the turn running when pause was asked finishes first
                    # (a game opened from a save has begun nothing: there every question waits, an answer too)
                    if self._pause_on and (self._turn_begun is None or kind == "turn" and (
                            self._pause_turn_no is None or self.game.state.turn_no != self._pause_turn_no)):
                        self._pause_ack = True
                        self._set_state("paused", seat, "paused between turns")
                        while self._pause_on and not self._stopped and epoch == self._epoch:
                            self._cv.wait()
                        self._pause_ack = False
                        continue
                    self._turn_begun = self.game.state.turn_no
                    skind = self._spec(seat).get("kind", "person")
                    gen = self._gens[seat]
                    if skind == "person":
                        self._wait_person(seat, w, kind, epoch)
                        continue
                    if self._spin_guard(seat, w, gen):
                        self._fallback(seat, "no progress", gen, epoch)
                        continue
                    self._running(seat)
                self._take_turn(seat, w, skind, gen, epoch)
            except SaveFailed:
                # the save failed and the game was put back: retry the turn like an offline model,
                # asking afresh, so no model answer is ever played twice
                if seat is None or not self._retry_after_save_failure(seat, epoch):
                    return

    def _retry_after_save_failure(self, seat: int, epoch: int) -> bool:
        """A save failed and the game was put back exactly. Set the state to offline (like an offline
        model) and wait on the condition; True = run the turn again, False = stopped or replaced. The
        turn asks afresh from the rolled-back game, so a model answer is never played twice."""
        with self._cv:
            if epoch != self._epoch or self._stopped:
                return False
            gen = self._gens[seat]
            self._spin_key, self._spin_tries = None, 0  # waiting for the disk is not spinning: the turn is not lost
            self._set_state("offline", seat, "the game cannot be saved, trying again")
        return self._wait_retry(seat, gen, epoch)

    def _take_turn(self, seat: int, w: dict[str, Any], skind: str, gen: int, epoch: int) -> None:
        """Ask the seat for its action (outside the lock) and apply it (inside)."""
        if skind == "llm":
            self._llm_turn(seat, w, gen, epoch)
            return
        try:
            action = self._bot_action(seat)
        except Exception as exc:
            self.last_error = self.last_error or repr(exc)
            self._fallback(seat, "bot error", gen, epoch)
            return
        self._apply(seat, action, gen, epoch)

    def _bot_action(self, seat: int) -> dict[str, Any]:
        """One action from the seat's bot; the bot reads the game and never changes it."""
        from .bots import BOTS

        bot = self._bots.get(seat)
        if bot is None:
            bot = BOTS[self._spec(seat)["bot"]]()
            self._bots[seat] = bot
        return bot.act(self.game, seat)

    # -- LLM seats -------------------------------------------------------------------

    def _llm_turn(self, seat: int, w: dict[str, Any], gen: int, epoch: int) -> None:
        """Ask the LlmSeat until its turn is done, refused into a fallback, or dropped for the others."""
        from .llm.connect import Offline, UsedUp
        from .llm.seat import LlmSeat

        obj = self._llm.get(seat)
        if obj is None:
            spec = self._spec(seat)
            model = spec.get("model")
            if model is None:
                self._fallback(seat, "no model", gen, epoch)
                return
            diary = self._saved_diary(seat)
            obj = LlmSeat(model, self.game.state.settings, spec.get("personality"), spec.get("time_limit", 600),
                          **({"diary": diary} if diary else {}))
            self._llm[seat] = obj

        def on_text(piece: str) -> None:
            self._emit("text", {"seat": seat, "turn_no": self.game.state.turn_no, "text": piece})

        def on_thinking(piece: str) -> None:
            self._emit("thinking", {"seat": seat, "turn_no": self.game.state.turn_no, "text": piece})

        retry_error: str | None = None
        while True:
            if self._stale(seat, gen, epoch):
                return
            with self._cv:
                # the retry ask carries the error and must not be cut short by the spin guard
                spinning = retry_error is None and self._spin_guard(seat, w, gen)
                if not spinning and not self._entry_matches(self.game.awaiting(), seat, w):
                    return  # the entry was answered or moved on: ask afresh from the loop
            if spinning:
                self._fallback(seat, "no progress", gen, epoch)
                return
            count = self.stats[seat]
            count["questions"] += 1
            count["retries"] += 1 if retry_error is not None else 0
            asked = self._clock()
            try:
                try:
                    result = obj.decide(self.game, seat, w, on_text=on_text, on_thinking=on_thinking,
                                        error=retry_error)
                finally:
                    count["seconds"] += max(0.0, self._clock() - asked)
                    count["retries"] += max(0, int(getattr(obj, "last_attempts", 1)) - 1)  # asked again by itself
            except Offline as exc:
                with self._cv:
                    if epoch != self._epoch or self._stopped or self._gens[seat] != gen:
                        return
                    with contextlib.suppress(Exception):  # nothing new to save: a failure must not end the retries
                        self._save([])
                    self._set_state("offline", seat, "the paid questions of this game are used up"
                                    if isinstance(exc, UsedUp) else f"model offline: {exc}")
                if not self._wait_retry(seat, gen, epoch):
                    return
                retry_error = None
                self._spin_tries = 0  # waiting out the retry is not spinning
                with self._cv:
                    if self._stale(seat, gen, epoch):
                        return
                    self._running(seat)  # it is asked again: not offline until it fails again
                continue
            except Exception as exc:
                self.last_error = repr(exc)
                self._fallback(seat, "program error", gen, epoch)
                return
            if self._stale(seat, gen, epoch):
                return  # replaced or stopped while deciding: the late answer is ignored
            was_retry = retry_error is not None
            retry_error = None  # only the immediate re-ask carries the error
            self._collect_thoughts(obj, seat, used=result is not None)
            if result is None:
                self._fallback(seat, "no answer", gen, epoch)
                return
            turn_no_at = self.game.state.turn_no
            played = 0
            for action in result:
                outcome = self._play_one(seat, action, gen, turn_no_at, w, epoch)
                if outcome == "gone":
                    return  # turn moved on or something opened: drop the rest, ask afresh from the loop
                if isinstance(outcome, tuple):  # ("refused", reason)
                    self._note_mistake(seat, f"rules: {outcome[1]}")
                    if played:
                        return  # refused later: drop the rest, ask afresh from the loop
                    if not was_retry:
                        retry_error = outcome[1]
                        break  # nothing of this answer was played: ask once more with the error
                    # a second refusal. The fallback is public and the reason may name reserved armies or stakes: noted above
                    self._fallback(seat, "illegal action", gen, epoch)
                    return
                played += 1

    def _entry_matches(self, waiting: list[dict[str, Any]], seat: int, w: dict[str, Any]) -> bool:
        """awaiting() still contains the entry this seat was asked for (inside the lock): a turn as before,
        a reply or answer by the same seat, kind and id (one of several entries for a public message)."""
        kind = w.get("kind", "turn")
        if kind == "turn":
            return (len(waiting) == 1 and int(waiting[0]["seat"]) == seat
                    and waiting[0].get("kind", "turn") == "turn")
        return any(int(e["seat"]) == seat and e.get("kind", "turn") == kind and e.get("id") == w.get("id")
                   for e in waiting)

    def _spin_guard(self, seat: int, w: dict[str, Any], gen: int) -> bool:
        """The same awaiting entry came back 3 times without a new event: the loop must not spin, the seat
        gets a fallback. A new generation (replace) starts the count again. Inside the lock."""
        key = (seat, w.get("kind", "turn"), w.get("id"), gen, self.game.state.phase)  # a new phase is progress
        if key == self._spin_key and len(self.game.events) == self._spin_events:
            self._spin_tries += 1
        else:
            self._spin_key = key
            self._spin_events = len(self.game.events)
            self._spin_tries = 1
        if self._spin_tries >= 3:
            self._spin_tries = 0
            return True
        return False

    def _play_one(self, seat: int, action: dict[str, Any], gen: int, turn_no_at: int,
                  w: dict[str, Any], epoch: int):
        """One action of an LLM answer: "played", ("refused", reason) or "gone". Inside the lock."""
        with self._cv:
            if epoch != self._epoch or self._stopped or self._gens[seat] != gen:
                return "gone"
            if not self._entry_matches(self.game.awaiting(), seat, w):
                return "gone"
            if w.get("kind", "turn") == "turn" and self.game.state.turn_no != turn_no_at:
                return "gone"
            try:
                events = self._commit(lambda: self.game.act(seat, action))
            except RuleError as exc:
                return ("refused", exc.message)
            self._report(events)
            self._poke = True
            self._cv.notify_all()
            return "played"

    def _saved_diary(self, seat: int) -> list[str]:
        """The diary lines of who plays this seat now, from before a restart."""
        lines: list[str] = []
        for t in self.thoughts:
            if t["seat"] == seat and t["kind"] == "replaced":
                lines = []
            elif t["seat"] == seat and t["kind"] == "diary" and not t.get("unused"):
                lines.append(t["text"])
        return lines

    def _keep_thought(self, thought: dict[str, Any]) -> None:
        self.thoughts.append(thought)
        keep = getattr(self.store, "add_thoughts", None)
        if keep is not None and self.game_id is not None:
            try:
                keep(self.game_id, [thought])
            except Exception as exc:  # losing a thought must not end the game; the game itself is saved by _save
                self.last_error = repr(exc)

    def _note_mistake(self, seat: int, reason: str) -> None:
        """Why an answer did not count: only for reports, no player sees it."""
        self._keep_thought({"no": len(self.game.events), "seat": seat, "turn_no": self.game.state.turn_no,
                            "kind": "mistake", "text": str(reason)[:1000]})

    def _collect_thoughts(self, obj: Any, seat: int, used: bool = True) -> None:
        """The diary and thinking text the LlmSeat kept from the last decide(); thoughts, not events."""
        turn_no = self.game.state.turn_no
        for reason in getattr(obj, "last_mistakes", None) or []:
            self._note_mistake(seat, reason)
        for kind, attr in (("diary", "last_diary"), ("thinking", "last_thinking")):
            text = getattr(obj, attr, None)
            if text:
                thought = {"no": len(self.game.events), "seat": seat, "turn_no": turn_no,
                           "kind": kind, "text": text}
                if not used:
                    thought["unused"] = True  # the answer was refused, so the seat did not note it down either
                self._keep_thought(thought)
                self._emit(kind, thought)

    def _wait_retry(self, seat: int, gen: int, epoch: int) -> bool:
        """Wait out the offline retry on the condition; True = ask again, False = stopped or replaced."""
        deadline = self._clock() + OFFLINE_RETRY_SECONDS
        while True:
            with self._cv:
                if epoch != self._epoch or self._stopped or self._gens[seat] != gen:
                    return False
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return True
                self._cv.wait(remaining)

    # -- people ----------------------------------------------------------------------

    def _wait_person(self, seat: int, w: dict[str, Any], kind: str, epoch: int) -> None:
        """Wait for a person's turn or reply; the spec limits (seconds) run out into a fallback."""
        spec = self._spec(seat)
        limit = spec.get("time_limit") if kind == "turn" else spec.get("reply_limit")
        key: Any = (seat, "turn", self.game.state.turn_no) if kind == "turn" else (seat, kind, w.get("id"))
        deadline = self._deadlines.setdefault(key, self._clock() + float(limit)) if limit is not None else None
        self._poke = False
        self._set_state("waiting", seat, f"waiting for {spec.get('name') or seat}")
        timed_out = False
        while epoch == self._epoch and not self._stopped and not self._poke:
            if deadline is None:
                self._cv.wait()
                continue
            remaining = deadline - self._clock()
            if remaining <= 0:
                timed_out = True
                break
            self._cv.wait(remaining)
        if timed_out:
            self._deadlines.pop(key, None)
            with self._cv:
                if epoch != self._epoch or self._stopped:
                    return
                events = self._commit(lambda: self.game.fallback(seat, "time ran out"))
                self._report(events)
                self._poke = True
                self._cv.notify_all()

    # -- applying, saving, publishing, status ------------------------------------------

    def _apply(self, seat: int, action: dict[str, Any], gen: int, epoch: int) -> bool:
        """One bot action into the engine, saved and published; an illegal one becomes a fallback."""
        with self._cv:
            if epoch != self._epoch or self._stopped or self._gens[seat] != gen:
                return False
            try:
                events = self._commit(lambda: self.game.act(seat, action))
            except RuleError as exc:
                self._note_mistake(seat, f"rules: {exc.message}")  # not in the public event: it may name reserved armies
                events = self._commit(lambda: self.game.fallback(seat, "illegal action"))
            self._report(events)
            self._poke = True
            self._cv.notify_all()
            return True

    def _fallback(self, seat: int, reason: str, gen: int, epoch: int) -> bool:
        with self._cv:
            if epoch != self._epoch or self._stopped or self._gens[seat] != gen:
                return False
            events = self._commit(lambda: self.game.fallback(seat, reason))
            self._report(events)
            self._poke = True
            self._cv.notify_all()
            return True

    def _spec(self, seat: int) -> dict[str, Any]:
        """The seat spec; a seat beyond the list (should not happen) is treated as a person."""
        return self._seats[seat] if 0 <= seat < len(self._seats) else {"kind": "person"}

    def _stale(self, seat: int, gen: int, epoch: int) -> bool:
        with self._cv:
            return epoch != self._epoch or self._stopped or self._gens[seat] != gen

    def _commit(self, act: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        """One action and its save as one step, inside the lock. `act` produces the events (it calls
        game.act or game.fallback). The engine replaces state and events rather than changing them, so
        a failed save puts the game back exactly (Game.checkpoint / Game.restore) and SaveFailed is
        raised: memory and file never differ, and nothing unsaved is ever published. A RuleError from
        the engine changes nothing and is not a save failure; it propagates to the caller. A game that
        does not checkpoint (a test double) is still committed and saved; it just has no rollback."""
        mark = self.game.checkpoint() if callable(getattr(self.game, "checkpoint", None)) else None
        events = act()  # a RuleError here leaves the game unchanged; it is not caught
        try:
            self._save(events)
        except Exception as exc:
            if mark is not None:
                self.game.restore(mark)
            raise SaveFailed(str(exc)) from exc
        return events

    def _save(self, events: list[dict[str, Any]]) -> None:
        """The store is written after every action; call it inside the lock."""
        if self.store is not None and self.game_id is not None:
            self.store.append(self.game_id, self.game, events)

    def _report(self, events: list[dict[str, Any]]) -> None:
        """Events out through publish; a broken listener never kills the game. Inside the lock."""
        for ev in events:
            self._emit("event", ev)
            if ev.get("type") in TEXT_EVENTS:
                self._emit("text", ev)

    def _emit(self, kind: str, data: Any) -> None:
        if self._publish is not None:
            with suppress(Exception):
                self._publish(kind, data)

    def _running(self, seat: int) -> None:
        """Inside the lock: this seat is being asked now; whatever the status said before is past."""
        if self._shown[:2] != ("running", seat):
            self._set_state("running", seat, "")

    def _set_state(self, state: str, seat: int | None, message: str) -> None:
        """Inside the lock: change the status and tell the listener about it."""
        self._shown = (state, seat, self._clock(), message)
        self._emit("status", self.status())