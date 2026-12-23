# ATTACK-REVIEW-4 — fourth attack round: Windows and timing (gate A6)

Scope: the timing and locking seams of the running program — two browsers for one player, an
answer arriving while a player is replaced, a paused / copied / exported / deleted / stopped
game, a live stream connecting while events publish, two servers on the same `games.db`, and a
full disk or a locked database file while the runner saves. Read first: `docs/PLAN.md` §2–§3,
all of `docs/CONTRACTS.md`, `src/pactbreaker/model.py`, then `docs/ATTACK-REVIEW.md`,
`-2.md` and `-3.md` (their findings are not repeated).

This round proved four findings; **this change fixes all of them** in `src/pactbreaker/engine.py`,
`runner.py` and `server.py`, and every attack below is now a passing regression test. The two
consistent full-suite failures from the attack round are fixed too (both were test defects, both
diagnosed below). Tests use pytest + hypothesis only, bind port 0 only, and every test is kept
under three seconds. Every ordering is forced with a `threading.Event` or a controlled sleep —
never with luck.

## Method

1. **Three full-suite runs on Windows** (`.venv` with pytest + hypothesis, `PYTHONPATH=src`),
   then `tests/gate_crash.py --kills 40 --parallel 2`. Every test that failed even once was
   traced to its exact cause before being called anything else — the lesson of the end of
   `ATTACK-REVIEW-3`, where a Windows failure dismissed as environmental turned out to be a
   real bug.
2. **A lock / show-before-save reading pass** over `server.py`, `runner.py`, `store.py`,
   `watch.py` and `series.py`: every place that reads a running game or shared data without its
   protecting lock, and every place that shows something before it is saved.
3. **Forced-order attacks** (`tests/test_attack_review_4.py`): a store stuck mid-save (a locked
   file / full disk stand-in), a store that fails mid-save, a stop and a continue pressed at the
   same moment, and two programs writing the same save.

## Suite result — the two consistent failures, diagnosed and fixed

All three attack-round runs gave the **same** two failures (`2 failed, 1769 passed`); both are
test defects, not `src/` bugs, and both are fixed here:

1. **`tests/test_tune.py::test_pool_result_matches_sequential`.** Windows multiprocessing has no
   `fork`, so the spawned pool workers do **not** inherit the monkeypatched `tune.play_game`; the
   real one ran and rejected the placeholder bot names (`games: 0, failed: 8`). **Fixed** by
   dropping the cross-process monkeypatch and running **real bots** (`greedy`/`defender`, 4 seats,
   `processes=1` vs `2`), which cross the spawn boundary honestly and match.
2. **`tests/test_hunt.py::test_capture_chance_asymmetric_battles_do_not_rebuild_the_table`.** The
   idle call measured ~0.95 s against an absolute `< 1.0 s` ceiling, ~5% under it — a
   timing-threshold marginality on a real table build. **Fixed** by clearing the odds caches and
   asserting **relative** growth (`ended - between < between - started`), not an absolute second.

`tests/gate_crash.py --kills 40 --parallel 2` exited 0 — the round-3 `Runner.read` fix holds.

## Findings and the fixes they proved

Three findings (the first has two faces), each with the test that now proves the fix.

### 1. A failed save killed the runner silently — and left the unsaved action visible

**What was wrong.** (1a) `_run`'s `except` called `_save([])` *before* setting `state = "error"`;
with the store still broken the save raised again, the state was never set, and the thread died
reporting the old state forever. (1b) a failed save left the action in `game.events` (memory)
while the store never got it, so views showed a move that silently vanished on reopen.

**The fix.** One helper, `Runner._commit(act)` (`runner.py:536`), wraps every act-and-save: it
checkpoints `state`, `events` and the dice with the new public `Game.checkpoint` / `Game.restore`
(`engine.py:290`, `:297`), acts, saves, and on a save failure puts the game back exactly and raises
`SaveFailed` (`runner.py:23`). A person's `submit` then answers `RuleError("save_failed", ...)` and
the same action may be resent; in the runner thread the turn retries like an `offline` model
(`_retry_after_save_failure`, `runner.py:252`) and asks afresh, so no model answer is played twice.
`_run`'s error path now sets and publishes `state = "error"` **before** trying the save, which may
fail quietly.
- Tests: `test_a_failed_save_leaves_the_game_retrying_not_silently_dead`,
  `test_a_failed_save_does_not_leave_an_unsaved_action_visible`,
  `test_a_store_that_fails_three_times_then_works` (bot / person / llm — ends as the same complete
  game, nothing lost, nothing doubled, live stream never carried an unsaved event), and
  `test_continue_after_an_error_brings_the_game_back` (an errored runner is revived by the host's
  continue). All pass.
- Severity was **medium**; both faces are closed.

### 2. `stop()` blocked on a stuck store

**What was wrong.** `_save` ran under `_cv`, so a stuck save (locked file, full disk) held the lock
for the whole write and `stop()` waited on it instead of honouring `STOP_JOIN_SECONDS`; every
player hung on the game and could not even see the state.

**The fix.** `stop()` (`runner.py:101`) sets the stop flag and pokes **without** the lock, takes the
condition only with a short timeout, and joins with `STOP_JOIN_SECONDS`, so it returns promptly even
with a stuck save. A late save may finish, but the stopped runner no longer acts, publishes or asks.
- Test: `test_stop_returns_promptly_while_the_store_is_stuck` (a `StuckStore` blocks `append`;
  `stop()` returns within the join budget). Passes.
- Severity was **low-medium**; closed.

### 3. The stop / continue claim was half-implemented

**What was wrong.** `_host_continue` claimed `record.stopped` under `record.lock`, but `_host_stop`
set it without the lock; a continue slipping into a pending stop took the paused path and answered
**200** for a game that ended stopped and dead.

**The fix.** `_host_stop` (`server.py:1074`) claims `record.stopped` under `record.lock` before
stopping the runner; a continue during a pending stop waits or is refused, never a false 200. The
lock order between `record.lock` and the runner's lock is documented at both call sites.
- Test: `test_continue_during_a_pending_stop_does_not_claim_the_game_resumed`. Passes.
- Severity was **low**; closed. `_host_replace`'s partial-failure gap (an "unprovable suspicion"
  below) is closed in the same pass: the record's seats and the runner only change after the save.

## Checked and sound — no mistake found

These were exercised by reading and tracing; nothing is padded into the findings above.

- **Two browsers for one player** (same seat token): the stale-number check refuses the second
  submit with 409. Sound.
- **An answer arriving while the player is replaced**: `runner.submit` re-checks the seat spec
  under the lock and refuses with `not_a_person` (400); the replaced seat's token is popped and
  its stream closed. Sound.
- **Paused game**: `submit` refuses with `"paused"` (400) between turns. Sound.
- **Copied (fork) / exported / deleted game**: `store.fork` / `export` / `delete` run under
  `_one_view` (`BEGIN` + rollback, one moment for every read); a fork copies from the last
  saved point with new dice and starts paused. Sound.
- **Live stream connecting while events publish**: `Hub.lock` serialises the connect step
  (watermark + backlog copy) against `publish`, so an event is replayed exactly once — never
  duplicated, never missed. Sound.
- **Two servers / programs on the same `games.db`**: the save's length and `(game_id, no)`
  primary-key checks refuse the loser; the file keeps the winner's chain. The losing runner now
  retries (finding 1) rather than dying. Proven by `test_a_second_program_on_the_same_save_cannot_write_over_it`.
- **`store.py` read path**: `_one_view` gives every read one moment; `RLock` + a single
  transaction per write. Sound.

## Unprovable suspicions — traced, no deterministic reproducer

- **`_record_if_over` under the runner lock**: it runs from the publish hook and does
  `store.set_meta` plus a scoreboard file write — a slow disk stalls the game (finding 2's
  family). Trace only; not changed.
- **`minds_open()` reads `self.game.state.phase`** without the runner lock (`server.py:162`): the
  docstring now explains why the stale read is harmless — taking the runner lock would let one
  stuck save stall every request, and the single atomic reference read can be a turn behind but is
  never torn, which is fine for a visibility decision. No code change needed.

## Rules compliance

Standard library only in `src/`; every test under three seconds; port 0 only; at most four test
processes; no padding — the "checked and sound" list and the two diagnosed suite failures are
reported as such, not dressed up as findings. The full suite is green.

## Added when merging

Four more points found while reading the fixes, all fixed with tests: after an error, continue alone answered 200 but only lifted a pause
(the game stayed dead); a move saved in the moment of a stop was never shown to connected viewers; `stop()` could miss waking a waiting
thread when the lock was busy for more than 50 ms; stop, continue and replace now run strictly one after another (`GameRecord.switch`).
This round found mistakes, so gate A6 still needs two clean rounds in a row.
