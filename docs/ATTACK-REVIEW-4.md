# ATTACK-REVIEW-4 — fourth attack round: Windows and timing (gate A6)

Scope: the timing and locking seams of the running program — two browsers for one player, an
answer arriving while a player is replaced, a paused / copied / exported / deleted / stopped
game, a live stream connecting while events publish, two servers on the same `games.db`, and a
full disk or a locked database file while the runner saves. Read first: `docs/PLAN.md` §2–§3,
all of `docs/CONTRACTS.md`, `src/pactbreaker/model.py`, then `docs/ATTACK-REVIEW.md`,
`-2.md` and `-3.md` (their findings are not repeated). Nothing in `src/` changed; the only
files touched are this report and `tests/test_attack_review_4.py`. Tests use pytest +
hypothesis only, bind port 0 only, and every test is kept under three seconds (the slowest is
2.1 s). Every ordering below is forced with a `threading.Event` or a controlled sleep — never
with luck.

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

## Suite result — the two consistent failures, diagnosed

All three runs gave the **same** two failures (`2 failed, 1769 passed, 2 skipped`);
`tests/test_gate_crash.py` passed every run. Neither failure is environmental; both are
diagnosed below. Neither is a `src/` bug.

1. **`tests/test_tune.py::test_pool_result_matches_sequential`** (assertion at `:199`).
   Windows multiprocessing has no `fork`: `multiprocessing.get_context('fork')` raises
   `ValueError: cannot find context for 'fork'`. The spawned pool workers do **not** inherit the
   monkeypatched `tune.play_game`, so the real one runs and rejects the placeholder bot names:
   `measure(Settings(), ['a','b','c','d'], 8, processes=2)` returns `games: 0, failed: 8`, first
   `why` = `ValueError: unknown bot(s): a, b, c, d`. The sequential path (`processes=1`,
   in-process) returns 8 games, hence the mismatch (the parallel par has
   `rounds: {p25/p50/p75/p90: None}`). **A test defect** (the patch does not cross the spawn
   boundary), not a program mistake.
2. **`tests/test_hunt.py::test_capture_chance_asymmetric_battles_do_not_rebuild_the_table`.**
   After `capture_chance(2000, 500)`, the idle call `capture_chance(500, 2000)` measured
   **0.953 s** (value `8.35e-126`); the repeat pure lookup is `0.000000 s`. The test asserts
   `elapsed < 1.0`, so it sits ~5% under the ceiling. The cost is `_EndlessTable.ensure(500,
   2000)` growing ragged rows in `_endless[(attack_dice, defend_dice)]` under the module `_lock`
   (`src/pactbreaker/odds.py`). **A timing-threshold marginality**, not a wrong number.

`tests/gate_crash.py --kills 40 --parallel 2` exited 0: `PASS: 40 counted kills over 2 games;
every check held` — `counted kills: 40 of 40 wanted`, `kills that hit a finished game: 0`,
`games: 2`, `events at a kill: smallest 12, largest 611`, `reopened game had more events than
the last view: 0 times`. No failures to explain; the round-3 `Runner.read` fix holds.

## Proven mistakes

Four `@pytest.mark.xfail(strict=True)` tests in `tests/test_attack_review_4.py`, three findings
(the first has two faces). Each test states the behaviour the code promises in its own
docstring/comment and fails until that is fixed.

### 1. A failed save kills the runner silently — and leaves the unsaved action visible

Scenario (the task's "full disk or locked database file while the runner saves"): `store.append`
raises mid-game. One root cause, two proven faces.

**1a — no error state.** `src/pactbreaker/runner.py:178-187`. The `except` handler is commented
*"an unexpected error must not hang the game: state 'error', game saved"*, but it calls
`self._save([])` (line 183) **before** setting `self._state = "error"` (line 184). When the store
is still broken — the normal case for a locked file or a full disk — `_save([])` raises again,
the state is never set, and the thread dies with an unhandled exception. `status()` keeps
reporting the old state (e.g. `"running"`) forever: the player sees a game that looks alive and
does nothing, and it **does not** go on after the lock is gone (the thread is dead; only
stop + continue recovers). The move that failed to save is lost (it is in memory only).
- Test: `test_a_failed_save_leaves_the_game_in_an_error_state` (asserts `state == "error"`;
  today it is `"running"`).
- Severity: **medium** (a realistic failure mode leaves the game silently dead).
- Suggested fix: set `_state` / `_message` / `_emit` **before** — or independently of —
  `_save([])`; wrap the `_save([])` call in `try/except` so the error state is always reached.

**1b — an unsaved action stays visible.** Round 3 fixed *"nobody sees an action before it is
saved"* by routing views through `Runner.read` (which reads the in-memory game). A failed save
breaks that invariant from the other side: the failed action stays in `game.events` (memory), the
store never got it, so views show an action that is **not saved** — and it vanishes on reopen,
when the store's shorter history is loaded.
- Test: `test_a_failed_save_does_not_leave_an_unsaved_action_visible` (asserts the in-memory
  event count equals the stored count; today memory is one ahead).
- Severity: **medium** (a visible move that silently disappears is worse than a clean error).
- Suggested fix: on a save failure, truncate the in-memory events back to the last stored count
  so views never show the divergence, and enter the error state of 1a.

### 2. `stop()` blocks on a stuck store

`src/pactbreaker/runner.py:95-104` and `:501-504`. `_save` runs **under** `_cv` (its own comment:
*"call it inside the lock"*, line 502). A stuck save — a locked database file, a full disk —
holds `_cv` for the whole write, and `stop()` waits for `_cv` (line 98) instead of honouring its
join timeout. The docstring promises `stop()` *"always returns within about
STOP_JOIN_SECONDS, even while a model is thinking or the runner waits out an offline retry"* —
both of those release the lock; a stuck save does not, so the promise is broken. Every player of
the game hangs on it (`status`, view and `submit` all need `_cv`), so they cannot even see that
something is wrong — only SSE heartbeats keep coming. The move is **not** lost and the game
**does** go on once the lock is gone (the save completes).
- Test: `test_stop_returns_promptly_while_the_store_is_stuck` (a `StuckStore` blocks `append`;
  `stop()` does not return within 2 s — `STOP_JOIN_SECONDS` is 1.5).
- Severity: **low-medium** (transient and self-healing, but one locked file freezes every
  player on the game, including their view of the state).
- Suggested fix: do not hold `_cv` across the store write — snapshot `(game_id, game, events)`
  under the lock and write outside it (or use a dedicated writer thread); at minimum set the
  stop flag under a separate lock so `stop()` never needs `_cv`.

### 3. The stop / continue claim is half-implemented

`src/pactbreaker/server.py:1069-1083`. `_host_continue` claims `record.stopped` under
`record.lock` (lines 1081-1083, *"claim it: the other press takes the paused path"*), but
`_host_stop` sets `record.stopped = True` (line 1071) **without** the lock. A continue that
slips into a pending stop reads `stopped=False`, takes the paused path, and answers **200** for a
game that ends stopped and dead — the host is told the game resumed when it did not. The next
continue recovers (the record is then `stopped`), so the lie is transient.
- Test: `test_continue_during_a_pending_stop_does_not_claim_the_game_resumed` (a wrapped
  `runner.stop` stands in for the 1.5 s join of a busy thread; the continue at +0.1 s returns
  200 while `record.stopped` ends `True`).
- Severity: **low** (transient, self-healing).
- Suggested fix: `_host_stop` should claim `record.stopped` under `record.lock` before stopping
  the runner, so a concurrent continue cannot take the paused path on a dying game.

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
  primary-key checks refuse the loser; the file keeps the winner's chain. The losing runner dies
  through finding 1 (not a separate bug). Proven by the passing
  `test_a_second_program_on_the_same_save_cannot_write_over_it`.
- **`store.py` read path**: `_one_view` gives every read one moment; `RLock` + a single
  transaction per write. Sound.

## Unprovable suspicions — traced, no deterministic reproducer

Listed separately, per the brief; none is claimed as a mistake.

- **`_host_replace` partial failure** (`server.py:1122`, `record.seats = new_seats` at `:1141`): if `store.add_thoughts` (inside
  `runner.replace` → `_keep_thought`) raises, `record.seats = new_seats` never runs, so
  `runner._seats` (new) and `record.seats` (old) disagree until reopen. The method's comment
  only promises agreement when `set_meta` fails, so the "correct" behaviour here is undefined.
- **`_record_if_over` under the runner lock**: it runs from the publish hook (holding `_cv`) and
  does `store.set_meta` plus a scoreboard file write — a slow disk stalls the game (finding 2's
  family). Trace only.
- **`minds_open()` reads `self.game.state.phase`** without the runner lock (`server.py:166`): a
  stale phase read could mis-gate thoughts for one publish. Minor; trace only.

## Rules compliance

Standard library only in `src/` (no `src/` change); every test under three seconds (slowest
2.1 s); port 0 only; at most four test processes; no padding — the "checked and sound" list and
the two diagnosed suite failures are reported as such, not dressed up as findings.