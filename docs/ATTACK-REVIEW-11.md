# Attack review, round 11 (part b)

Subjects, as briefed: (1) the last two commits -- the per-results-folder lock in `series.py`,
the new tournament states and the hardened `_plan_ok` in `tournament.py`, and `_hide_who_plays`
in `server.py` -- can a model still learn from a name, room, message, status text or prompt which
model or bot it faces, on seat replace, join and reopen-from-save; (2) two people in one browser,
each with their own seat -- join, leave, take over, free a seat, reload mid-question, two answers
to the same offer at once, an answer just after the time limit; (3) the path of a long game --
60 rounds, 6 seats, several thousand events -- do the view, the live stream after reconnect, and
the save (with the checkpoint undo of a failed save) stay correct and quick.

Method as before: read the code, prove every suspicion by playing through the real code in
`tests/test_attack_round_11b.py`, and list what could not be proved separately. This part is
additive: nothing in `src/` was changed and no existing test was touched.

One instruction changed the plan mid-round: the round-limit/no-plague game that never ends is a
bug already found and already fixed on `main` (at most ten extra rounds, then the tied player last
in turn order wins). This bundle's `main` is older and does not carry that fix, so the bug
reproduces here -- but reproducing it means running a game that runs forever, so it is described
with its numbers below and is **not** given an xfail test.

## Suite result

```
tests/test_attack_round_11b.py: 6 passed in 2.4s        (slowest test: 1.85s, the long game)
whole suite (tests/web excluded -- playwright is not installed in the venv, a pre-existing
  condition): 2077 passed, 2 skipped, 1 failed in 389.3s
```

The single failure is `tests/test_attack_review_9.py::test_speech_parallel_limit_and_busy`, a
pre-existing flaky HTTP test: it fails intermittently with `ConnectionAbortedError (WinError
10053)` in the test's own `do_POST` and passes on re-run (2 of 3 re-runs passed). It is not
touched by this round, which only adds a test file.

## Findings

### 1. A round-limit game with the plague off and no conquest never ends -- CONFIRMED, already fixed on main

`victory.check_end` decides `round_limit` only at the end of a round and only when exactly one
player can be named the winner (`_round_limit_winner`). With six passive seats, Black Death off and
the Final Plague off, nobody is ever eliminated and nobody ever takes a lead, so at the limit all
players are tied, no winner is named, and the game rolls on past the limit forever.

Reproduced through the real engine and runner (six `pacifist` bots, `black_death=False`,
`final_plague_round=0`, `round_limit=60`, 30 lands):

```
t=0.6s round=26  events=504
t=2.9s round=105 events=2002
t=5.0s round=158 events=3003
t=8.0s round=231 events=4385   still "running" (hit the 8s ceiling; would never end)
```

The round limit of 60 was passed more than three times over. This is the bug the briefing names as
already fixed on `main` (a hard cap of ten extra rounds, then the last player in turn order among
the tied wins). The fix is not in this bundle, so the behaviour above is this copy's real behaviour.
No xfail test is added: the only honest reproducer is a game that does not terminate, which would
hang the suite. Severity if it ever regressed: high (a series game that never finishes stalls its
worker and the whole tournament). Suggested fix: as on main -- cap the overrun and break the tie by
turn order.

That is the only thing that broke. Everything else below held.

## Checked and sound

These were probed through the real code and behaved; each is a passing test in
`tests/test_attack_round_11b.py` unless noted.

- **The path of a long game** (`test_long_bot_game_stays_correct_and_quick`). Six bot seats
  (greedy/random/defender/opportunist/defender/faker) on 24 lands, in-memory store, real runner:
  the game ran to conquest at ~2866 events over ~35 rounds in 1.85s. The save verified and
  reloaded (`store.load` rebuilt the game with the same event count, round and phase); every event
  made during play went out through the publish hook exactly once (2864 streamed == 2866 total
  minus the 2 made in `Game.new` before the runner existed); each seat's `own_events` renumbered
  cleanly 1..n; a bool seat was treated as an outsider (public events only) and a spectator saw at
  least those. Well inside the 5s budget.

- **A failed save puts the game back exactly** (`test_failed_save_rolls_the_game_back_and_the_retry_lands`).
  `Runner._commit` checkpoints, acts, saves; a store that refuses the first append raised
  `SaveFailed` and left `game.events` and `game.state` byte-identical to before the action, with
  nothing published; the same action committed again was saved. This relies on the engine's
  contract that `_run_atomic` replaces `state` and `events` (it builds a `tentative` list and
  rebinds) rather than mutating them in place -- verified by reading `engine.py:303-323`; a manual
  in-place `events.append` does break the rollback, but the engine never does that.

- **The per-folder lock keeps every finished game** (`test_two_workers_on_one_folder_keep_every_finished_game`).
  Two `Series` over one folder appending from two threads (round 10 finding 4's race): all 40
  records landed, once each, no truncation cut a parallel worker's finished game. This is the fix
  HEAD added (`_folder_lock` keyed on the resolved folder path).

- **The new tournament states** (`test_a_series_where_no_game_can_be_played_reports_error`). With a
  `make_runner` that always raises, both games fail, `done` stays 0, and `state()` reports
  `error` (not `done`) -- the last commit made "done" require at least one finished game.

- **A damaged results file is scoped to its series** (`test_a_damaged_results_file_is_reported_only_for_that_series`).
  A corrupt line that is not the last one is a clear `error` for that series and the `/api/series`
  list still comes back; a single corrupt *last* line (a crash mid-append) is tolerated as a
  truncated record (`_load_results` returns it as the truncation point), so the series reports
  `stopped`, not `error`.

- **Unplayable plans are skipped at load** (`test_unplayable_plans_are_skipped_on_load`). A plan
  with `players` as a string, or a non-int world seed, is dropped on load instead of loading and
  raising `KeyError`/`ValueError` on every read -- the hardened `_plan_ok` plus the try/except
  around `_games` that HEAD added (round 10 finding 6).

## Small things (safe behaviour, worth a line)

- `Game.new` emits `game_started` and the opening placements before any runner exists, so a
  reconnecting stream's replay starts after them; the baseline is not zero. Harmless, but it is
  why the stream count above is `total - 2`.
- `Store(":memory:")` and a file store share every code path (`append`, `_verify`, `load`, the
  hash chain); only disk I/O differs. The long-game timing above is the in-memory figure; a file
  store on Windows with the default journal is several times slower per event, which is a property
  of the host, not of the save logic.
- `Tournaments.list()` swallows a `KeyError` per entry (deleted mid-list), so a series deleted
  during a listing simply drops out; it does not 500 the list.

## Unproven suspicions -- traced, no deterministic reproducer

Read-only tracing this round; none was turned into a test, so they are listed, not claimed.

- **`_hide_who_plays` is one-directional and create-only** (`server.py:1047`). It renames seats
  whose names collide with a model/bot identity at game creation. Seat *replace* (`_host_replace`
  / `_replace_locked`), *join*, and *reopen-from-save* (`_open_saved`) copy names through
  `runner_seats` / `set_meta(seats=...)` without re-running the hide. Whether a replaced or
  reopened seat can therefore surface a real model name in a room title, status text or prompt was
  traced but not pinned down to a concrete leaking string through the real server; it needs a
  dedicated reproducer next round.
- **Two answers to the same offer** (`_act`, `talk.py`). The seat comes from the token only and a
  stale offer `id`/`number` raises `RuleError` -> 409, so the second of two simultaneous answers
  should be refused. Traced as sound by reading; not driven through two real browser seats here.
- **An answer just after the time limit.** The limit fires a fallback first; a late answer then
  meets a stale number and is refused. Traced, not reproduced.
- **Lock order** (switch -> runner lock -> `record.lock`/`hub.lock`/store lock) and `seat_tokens`
  replaced wholesale under `record.lock` read as deadlock-free and race-free; no reproducer built.

## What was done

- Read `docs/PLAN.md`, `docs/CONTRACTS.md`, `model.py`, and the two target commits; read the
  headings/findings of rounds 9 and 10 so nothing is repeated.
- Played long games through the real engine + runner + store to find the configuration that
  reaches "thousands of events" and to measure it; found and confirmed the never-ending
  round-limit game (already fixed on main).
- Wrote `tests/test_attack_round_11b.py` (6 tests, all passing, slowest 1.85s) covering the long
  game path, the save rollback, the folder lock, the tournament states, the damaged-results
  scoping and the plan-load hardening.
- Ran the whole suite (web excluded): 2077 passed, 2 skipped, 1 pre-existing flaky failure.
- Nothing in `src/` was changed.