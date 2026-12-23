# Runner review: runner.py, store.py, watch.py

Second reader, line by line. Each proven mistake had a test in
`tests/test_runner_review.py` marked `pytest.mark.xfail(strict=True)`.
All 13 are now fixed and their xfail marks removed. Passing tests in the
same file pin behaviour that is already correct (pause during a running turn, stale submits, reply timeouts,
real-game store round trip, watch log growth, port-0 server). Signatures in
CONTRACTS.md for `Runner`, `Store` and the `watch` entry points are checked
by test; `Runner.__init__` has one extra optional `clock` parameter, treated
as a compatible extension.

Result after fixes: all tests in the file pass (xfail marks removed). Every test runs in under 3 seconds and uses
only port 0 or no socket.

## Proven mistakes

### 1. [fixed] `pause(True)` before `start()` plays the first turn — high

`src/pactbreaker/runner.py:89-94` records `_pause_turn_no = game.state.turn_no`;
`runner.py:164` only pauses when `turn_no != _pause_turn_no`. Before start,
no turn is running, yet the first loop iteration sees equal turn numbers and
acts. Example: bot game, `pause(True)`, then `start()` — seat 0 plays
`end_turn` before the runner reports `paused`. This defeats
`server.py:834-836`, which calls `pause(True)` before `start()` for
open/fork so "no model is asked in between".
Test: `test_pause_before_start_does_not_act`.
Fix: use a sentinel distinct from every turn number (e.g. `None` = pause at
the next loop entry), or set a "turn in progress" flag only in `_take_turn`
and only defer when that flag is set.

### 2. [fixed] `submit()` is not refused while fully paused — medium-high

`runner.py:97-110` checks only person-ness and staleness. Example:
person/person game, pause, submit seat 0's `end_turn` (finishing the running
turn), wait for status `paused`, then `submit(1, end_turn, ...)` succeeds
and the next turn advances while the page still says `paused`.
Test: `test_submit_while_paused_is_refused`.
Fix: refuse with `RuleError` when `_pause_ack` is true (fully paused);
keep allowing submits while `pausing`, when the running turn must finish.

### 3. [fixed] `submit()` is not refused after `stop()` — medium

Same lines, no `_stopped` check. Example: start, wait for a person, `stop()`
(thread dead), then `submit(0, end_turn, ...)` applies and saves, although
no runner thread is running and the status still says `waiting`.
Test: `test_submit_after_stop_is_refused`.
Fix: refuse when the runner is stopped (and not being restarted).

### 4. [fixed] Concurrent `start()` creates two runner threads — high

`runner.py:68-76`: the thread is created inside the lock, but
`thread.start()` runs outside it, and the guard is
`_thread is not None and _thread.is_alive()`. A second `start()` while the
first is still in `Thread.start()` sees `is_alive() == False` and creates a
second thread. Example (blocking `Thread.start` + a slow bot): both threads
ask the bot for seat 0; the game gets a duplicate/wrong-seat action.
Test: `test_concurrent_start_creates_only_one_runner_thread`.
Fix: start the thread inside the lock, or add a `_starting` flag checked
under the lock.

### 5. [fixed] `start()` after `stop()` while the old thread is alive does nothing — medium-high

`runner.py:68-72`: if the old thread survived `stop()`'s join timeout
(busy model), `start()` returns because it is alive, leaving `_stopped`
true; when the old decide returns, `_stale` discards it and the loop exits.
Example: patched `STOP_JOIN_SECONDS=0.1`, slow decide, `stop()`, `start()`,
release — no action, status still `running`.
Test: `test_start_after_stop_while_thread_alive_restarts`.
Fix: give stop/start an epoch: a new `start()` invalidates the old thread
(the old thread must check the epoch, not just the shared `_stopped` flag
that `start()` clears).

### 6. [fixed] Spin-guard tries survive stop/start — medium

`runner.py:301-314`: `_spin_tries`/`_spin_key` are never reset in
`start()`. Example: stop during a slow decide, restart after the thread
dies — the loop falls back with `no progress` without asking the seat again.
Test: `test_restart_after_stop_gives_seat_a_fresh_spin_budget`.
Fix: reset the spin-guard state when a new runner epoch starts.

### 7. [fixed] `Store.export()` returns bytes for a snapshot `load()` refuses — medium

`store.py:871-895` exports after only `_verify()`; `_verify()` (lines
372-422) JSON-parses snapshots but never rebuilds the game or dice.
Example: play one real action, corrupt the latest snapshot state to
`{"totally": "wrong"}` — `load()` raises `SaveError`, `export()` returns
bytes that `import_()` then refuses.
Test: `test_export_refuses_damaged_snapshot_that_load_refuses`.
Fix: validate like `load()` (fill world/settings, `_dice_from_record`,
`Game.from_dict`) before dumping.

### 8. [fixed] `Store.fork()` creates a save `load()` then refuses — medium-high

`store.py:785-857` only `_loads` the source snapshot and fills
`world`/`settings`; it never rebuilds the game. Example: corrupt the second
snapshot the same way — `fork()` returns a new id, `load(forked_id)`
raises `SaveError: bad_state`.
Test: `test_fork_refuses_damaged_snapshot`.
Fix: rebuild the game from the source snapshot (like `import_` does at
store.py:713-719) before inserting; let the exception roll back the
transaction.

### 9. [fixed] Watch board publishes `runner.last_error` — low-medium

`watch.py:171-174`: `board()` includes `error=self.runner.last_error`.
`runner.py:263,353` stores `repr(exc)` there precisely so details stay out
of public events. Example: set `last_error` to a marker containing a server
URL; `json.dumps(show.board())` contains it, and `/data` is unauthenticated.
Test: `test_watch_board_does_not_expose_last_error`.
Fix: drop `error` from `board()`, or expose only a generic flag.

### 10. [fixed] Watch board returns the live `runner.stats` list — low

`watch.py:174`: `stats=self.runner.stats` (same list and dicts). Mutating
the returned board (`board["stats"][0]["questions"] = 999`) corrupts the
runner's statistics. Same class of aliasing bug already fixed for
`views.py` in the first hunt.
Test: `test_watch_board_returns_copies_of_stats`.
Fix: `copy.deepcopy(self.runner.stats)` (and copy `self.labels`).

### 11. [fixed] `replace()` keeps the old occupant's statistics — low-medium

`runner.py:112-124` resets the bot/LLM objects, diary and `counted`, but not
`stats[seat]`. Example: LLM plays (questions ≥ 1), replaced by a bot —
`stats[0]` still shows the old LLM's questions, and a resumed watch game
merges the saved stats the same way.
Test: `test_replace_resets_stats_for_new_occupant`.
Fix: reset `stats[seat]` to `{"questions": 0, "retries": 0, "seconds": 0.0}`
in `replace()`.

### 12. [fixed] `replace()` with a bad seat crashes or replaces the wrong seat — low

`runner.py:115-116` indexes `_seats`/`_gens` unchecked. Example:
`replace(99, ...)` raises `IndexError`; `replace(-1, ...)` silently
replaces the last seat and sets `counted = False`.
Test: `test_replace_rejects_out_of_range_seat`.
Fix: validate `0 <= seat < len(self._seats)` (and that `spec` is a dict)
before mutating, raising `RuleError("bad_seat", ...)`.

### 13. [fixed] `pause(True)` again while paused flips status to `pausing` — low

`runner.py:89-94` resets `_pause_ack = False` unconditionally; status
(`runner.py:130-132`) derives `paused`/`pausing` from that flag. Example:
reach `paused`, call `pause(True)` again — status becomes `pausing` and
stays there although the runner is still waiting in the pause loop.
Test: `test_pause_again_while_paused_stays_paused`.
Fix: only reset the ack on a not-paused → paused transition, or re-set it
when the pause wait loop re-enters.

## Checked, not called a mistake

- Pause during a running turn or a talk defers until the turn number
  changes; replies are part of the active player's turn.
- Person deadlines are per turn: `setdefault` preserves the deadline
  across intermediate actions of the same turn.
- `_play_one` re-checks generation, entry and turn number under the lock;
  LLM retry-once / drop-later / message-opens-talk handling behaves as
  contracted in the existing tests.
- Store append tail check, hash chain, `import_` forcing `counted=False`,
  `set_meta` read-modify-write under the store lock, thought ordering.
- `Log.since` copies records under its lock and growing text records
  re-appear; `/data?after=...` rejects bad input with 400; board shows no
  dice key before `dice_revealed`.
- Two pages reading `board()` concurrently: `Game._run_atomic` swaps
  `state`/`events` as whole objects and `views` copies, so no torn read
  was proven (finding 10 is the exception).

## Not proven — separate list, do not act on these yet

- `_run` status message includes `repr(exc)` (`runner.py:144`) and the
  offline message includes the exception (`runner.py:256`). Probed, but the
  existing test `test_unexpected_error_sets_state_error_and_saves` expects
  the exception text in the message, so whether status is host-facing or
  public is unclear.
- Definition of `Runner.stats` `retries`: with two decide() calls each
  reporting `last_attempts=2`, the runner reports `retries=3`. CONTRACTS
  gives only the shape, and the existing test expects `retries ==
  questions` when decide always raises with `last_attempts=2`.
- `_collect_thoughts` runs outside the lock after a `_stale` check; a
  `replace()` interleaving between the check and collection could append
  the old seat's diary after the `replaced` marker. Not proven
  deterministically. Same for `on_text`/`on_thinking` publishing after a
  replace.
- `Log.restore` drops a diary thought with `no == len(events)` when the
  saved log already has all events (`watch.py:79`). Semantics versus the
  streamed raw answer are unclear.
- `submit()` accepts `0.0` (and `True` when one event exists) as `number`
  because `==` compares equal (`runner.py:103`). The server validates int
  types; unclear whether `Runner` should too.
- `Store.append` skips the tail check when `game.events` is not a list
  (`store.py:513-521`); the real `Game` always has a list.
- Two `Store` instances on one file: the RLock is per instance and
  `__init__` sets no `busy_timeout`. Server and watch each use one
  instance per process; concurrent instances not proven.
- `Show.save()` always writes the same `.part` file (`watch.py:179-182`);
  only the runner thread and `main`'s finally call it, and the finally
  runs after a stop join that can time out. Concurrent-save corruption
  not proven.
- `Store.fork()` raises `SaveError` for a `ScriptedDice` source
  (`store.py:278-286`); unclear whether fork should work for test dice.
- Odd-input crashes with no contract: `Show._seat` raises `KeyError` for a
  seat spec missing `url`/`model`/`bot`; `Store.delete(123)` raises
  `TypeError` instead of `SaveError`. Server-side validation exists for
  seats; `watch.main` only catches `ValueError`.
