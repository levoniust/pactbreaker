# Attack review 14b — restarts and interruptions

Subjects (gate A6, back end only, never `src/pactbreaker/web`): (1) the whole
server stopped and started again on the same data folder, with a paused game, a
game waiting for a person, a finished game and a game with an open offer between
two people; (2) the after-game interviews (`_maybe_interviews`,
`_run_interviews` in `server.py`) when the server stops in the middle, the model
is offline or replaced, two readers arrive at once, a game is copied while they
run, or a disk write fails; (3) a tournament (`series.py` / `tournament.py`)
stopped in the middle, restarted, and with a game deleted by hand; (4)
`habits.py` against an independent count over 30 bot games with odd settings
(fog, plague, final plague, 6 players, short round limits).

Method: read `docs/PLAN.md` §§2–3, all of `docs/CONTRACTS.md` and
`src/pactbreaker/model.py` first, then `server.py`, `series.py`,
`tournament.py`, `habits.py` and `llm/interview.py` line by line, asking at each
step: two threads at once? stops here? odd input? secret leaks? Every suspicion
below was proved by playing through the real code in
`tests/test_attack_review_14b.py` (real `GameServer` on port 0, real bot games,
`FakeInterviewLLM` from `tests/test_interview.py`) before being called a
mistake. Each proven mistake is a `pytest.mark.xfail(strict=True)` test. Nothing
in `src/` was changed. Only the headings of `docs/ATTACK-REVIEW-12.md` and §6 of
`docs/ATTACK-REVIEW-13.md` were read, as instructed.

## Suite result

`tests/test_attack_review_14b.py`: **9 passed, 6 xfailed, 4.16 s total, slowest
single test 1.08 s** (every test is `@pytest.mark.timeout(30)` and runs well
under the 3 s limit; port 0 throughout; no live stream is ever read to its end).
The 6 xfails are the 6 findings below. The pre-existing suites for the touched
areas were re-run after the new tests were written (see "What was done").

## Findings

### 1. A failed `recorded` write makes a restart score a finished game twice

`src/pactbreaker/server.py:2426-2435` (`_record_if_over`):

```python
self.server.scoreboard.record({...})
record.recorded = True
self.server.store.set_meta(record.id, recorded=True)
```

The in-memory flag is set *before* the durable one. If `set_meta` raises (or the
process is killed between the two writes — the scoreboard file is replaced
atomically first, the SQLite meta second), the game is scored, `meta.recorded`
stays missing, and the next `_restore_pending` + `_record_if_over` scores it
again. `HabitBook` is not affected: `add` keeps game ids. This breaks the
CONTRACTS.md `store.py` promise (server.py section): "`counted`, `recorded`,
… in meta are written with `set_meta` the moment they change, so a restart
never … puts a game on the scoreboard twice."

Example (proven, `test_recorded_flag_write_failure_does_not_double_scoreboard_on_restart`):
a finished bot game is registered with `store.set_meta` patched to fail once for
`recorded=True`. The scoreboard log has one entry and the meta has no
`recorded`. A fresh server on the same folder then answers the host's view and
the scoreboard shows `bot:greedy||` with `games: 2, wins: 2` (rating moved
twice); habits still shows `games: 1`.

Severity: **medium** — statistics/ratings silently double after a transient
write failure or a kill at exactly the wrong moment.

Suggested fix: write the durable flag first and only then set the in-memory one
(a crash then loses the scoreboard entry rather than doubling it, and
`_record_if_over` can retry), or keep `record.recorded` unset until
`set_meta` returns and re-raise/retry on failure instead of swallowing it.

### 2. A failed habits write is swallowed, so the game is marked recorded and never counted in habits

`src/pactbreaker/server.py:2577-2595` (`_record_habits`) catches every
exception and only logs it; `_record_if_over` (`server.py:2429-2435`) then
unconditionally records the scoreboard and sets `recorded`. The comment at
`server.py:2429-2430` says habits go first *so a retry cannot double-count* —
but a swallowed habits failure means there is no retry.

Example (proven, `test_habits_write_failure_does_not_mark_the_game_recorded`):
patching `HabitBook._save` to fail once, a finished bot game ends with scoreboard
log 1, `meta recorded: True`, and `habits_book.entries() == []` — the game is
lost from `habits.json` for good, with only a log line.

Severity: **low–medium** — one game's habits silently missing; no scoreboard
error, and nothing ever re-adds it.

Suggested fix: have `_record_habits` report failure to `_record_if_over`
(return a bool / raise) and skip the `recorded` mark when habits did not land
(`HabitBook.add` dedups by game id, so the retry is safe).

### 3. Two `Series` instances on one folder play and score the same game twice

`src/pactbreaker/series.py:339` checks `_done_ids()` and then plays;
`series.py:278-302` (`_append_result`) holds `_folder_lock` only for the
truncation + append itself and never re-checks for a duplicate id. The lock's
comment acknowledges several workers sharing the file, but the check-then-play
gap is unguarded, and `_run_lock` is per instance.

Example (proven, `test_concurrent_series_instances_do_not_double_count`): two
`Series` over the same folder and the same 2-game schedule, with runners held
on a gate until both are inside the first game. After releasing the gate,
`results.jsonl` has 4 lines — each game id twice — and the scoreboard got 4
records. `Series.summary` then counts the duplicated records again (entrant
`games` 4 instead of 2), while `progress` hides it by counting distinct games.

Severity: **medium** — violates the `series.py` promise "A game is never
counted twice, also not after a crash". `Tournaments` avoids this only by
cutting the schedule into disjoint chunks; direct `Series` use does not.

Suggested fix: re-check under `_folder_lock` inside `_append_result` (skip /
raise on a duplicate id already present), or take the folder lock around the
check + play decision; and dedup by `id` in `summary` as defence in depth.

### 4. Deleting one result line by hand replays the game and double-scores it

`src/pactbreaker/series.py:274-276` (`_done_ids`) and `:339`: a game is
"done" exactly when its id is in `results.jsonl`. Deleting one line makes the
game look unplayed, so `run()` replays it and appends a fresh record — and
`series.py:397-401` then records it on the scoreboard a second time (the
scoreboard has no game-id dedup). Nothing anywhere says the file was edited.

Example (proven, `test_series_deleted_result_line_is_not_counted_twice_on_scoreboard`):
run 2 fake games (scoreboard: 2 records), delete the first line by hand, run
again. The scoreboard now has 3 records, the deleted game twice; the file
again has 2 lines, so `progress` reports `done == total` and hides it.

Severity: **low–medium** — needs a hand edit of the file (or any loss of one
line), but the replay itself is legitimate-looking; the silent second
scoreboard entry is the damage.

Suggested fix: make the scoreboard dedup by game id (`Series` passes
`spec["id"]` as `game` in `_scoreboard_entry`), or keep a durable "scored"
marker outside `results.jsonl` and check it before scoring a replayed game.

### 5. One failed interview save loses the answer and marks the game `done`

`src/pactbreaker/server.py:2540-2550` (`save` inside `_run_interviews`) calls
`_set_interviews` and ignores its `False` return (`server.py:2448-2454`); then
`server.py:2552-2555` ignores the return value of `_interview.run` and re-reads
meta for the final `{"state": "done", ...}`. So a transient failure saving one
item is followed by a `done` written from the stale meta, and
`interview_checked` prevents any re-ask on this record or after a restart.

Example (proven, `test_interview_save_failure_keeps_the_answer_and_marks_done`):
a finished game with one LLM seat, `store.set_meta` patched to fail only when
saving the first (single-item) interview. The model answered; the final meta is
`{"state": "done", "items": []}`.

Severity: **low–medium** — one answer silently lost and the game reported as
interviewed; no event, rating or scoreboard is touched.

Suggested fix: use the list returned by `_interview.run` (merged with any
previously saved items) for the final `done` write, and treat a failed
`save` as "keep going, but do not mark `done` until every item is durably
saved" — or retry the save once before giving up.

### 6. Forking a finished game never gets its own interviews

`src/pactbreaker/store.py:944` pops `meta["interviews"]` on fork with the
comment "the copy has its own end, and its own interviews after it". But
`_maybe_interviews` (`server.py:2471-2474`) returns early, marking
`interview_checked`, whenever `saved is None and record.ended_before` — and
`GameRecord.__post_init__` (`server.py:246-247`) sets `ended_before` from the
phase, so a fork taken at the last event is treated exactly like an old game
from before interviews existed.

Example (proven, `test_fork_of_a_finished_game_gets_its_own_interview`): a
finished LLM+bot game with its interview done is forked at its last event.
The copy's `GET .../interviews` immediately returns
`{"state": "done", "items": []}`, and after waiting the model has still been
asked exactly once in total (for the source).

Severity: **low** — interviews are informational only; the copy's endpoint
claims `done` with no items and nothing ever asks.

Suggested fix: distinguish a fresh fork from a reopened old game (e.g. a
`forked` marker in the forked meta, or only apply the `ended_before` skip to
records restored via `_restore_pending`), so a fork at an over-state snapshot
asks its LLM seats like a new game.

## Checked and sound

- **Subject 1 (normal path).** `test_restart_four_states_keys_and_counts_once`:
  paused, waiting-for-a-person, finished and open-offer games in one data
  folder survive a restart (and a second one) — old host/seat keys work,
  restored games come back `paused`, the waiting offer is still open and
  accepting it signs the pact, and scoreboard/habits are byte-identical before
  and after. Two concurrent first views of a finished game record it once
  (covered by the same test's second restart and by the lock in
  `_record_if_over`).
- **Interviews, server stopped in the middle.** Already covered by
  `tests/test_interview.py::test_interviews_resume_after_restart_asks_only_missing`;
  re-checked with a slow second seat — the answered seat is not re-asked, the
  in-flight seat is, and the run ends `done`.
- **Interviews, two readers at once.** `test_interviews_concurrent_first_views_after_restart_ask_once`:
  two concurrent first `GET`s after a restart trigger one run — each model
  asked exactly once. `_restore_pending` is serialised by `server.lock` and
  `_maybe_interviews` by `interview_lock` + `interview_checked`.
- **Interviews, model replaced.** `test_interview_model_removed_between_seats_keeps_the_first_and_finishes`:
  deleting the second model's book entry after the first seat answered keeps
  the first answer, gives the second one plain `model did not answer`, and ends
  `done`. A removed-before-first model fails the same way, per seat, without
  stopping the others.
- **Interviews, model offline.** `test_interview_offline_seat_gets_a_reason_and_others_answer`:
  an `Offline` ask yields `{"text": "", "reason": "model offline"}` and the
  next seat is still asked (the server `ask` path reaches the same
  `interview.run` per-seat handler).
- **Interviews, game copied while they run.** `test_fork_while_interviews_run_keeps_source_and_copy_separate`:
  forking at an early snapshot mid-interview leaves the source to finish once
  and the copy with no `interviews` in its meta.
- **Interviews never change events/ratings.** Confirmed again via the source
  game in the fork-while-running test and by the pre-existing
  `test_interviews_do_not_change_events_or_scoreboard`; the only writes are
  `store.set_meta(..., interviews=...)`.
- **Tournament stopped mid-way and restarted.** `test_tournament_stopped_midway_restarts_and_continues_without_doubling`:
  a real bot tournament held mid-game, stopped, a fresh `Tournaments` on the
  same folder starts nothing by itself, `continue_` finishes exactly the
  remaining games, each once.
- **Tournament results file damaged.** `test_tournament_corrupt_middle_result_line_says_so`:
  a corrupt middle line of `results.jsonl` makes `state()` return `"error"`
  and `progress`/`summary` carry a plain `problem` — no crash, no silent
  replay. (A corrupt *last* line is the documented truncated-append case and
  is repaired on the next append.)
- **Habits.** `test_habits_match_independent_count_over_30_odd_bot_games`:
  30 bot games (2/3/4/6 players, fog on and off, black death on and off, final
  plague in 6 of them, round limits 2–5, traitor/faker/pacifist/greedy/
  defender/random) match a second, independently written count on every
  `COUNT_KEYS` entry for every seat, including `regions_completed` after
  plague emptyings and `pacts_broken_last_round`. One earlier probe mismatch
  was a bug in the probe's own region replay (it forgot `emptied`), not in
  `habits.py`. `test_habit_book_same_setup_two_seats_counts_the_game_once`
  confirms a setup with two seats in one game sums counts but counts the game
  once.

## Unproven suspicions — traced, no deterministic reproducer / not called a mistake

- **Two `HabitBook` instances on one path** (e.g. two server processes on one
  data folder): each loads its own in-memory copy, so a write by the second
  overwrites the first's game — proved in a scratch probe, but the server
  creates exactly one `HabitBook` per process and a second process on the same
  folder also contends for the SQLite store and token vaults, so this is not
  called a mistake of `habits.py` itself.
- **`Tournaments._load` silently skips a series whose `series.json` was
  deleted or damaged** (proved in a scratch probe: the series disappears from
  `list()` and the HTTP layer answers `404 no_series`; `results.jsonl` is left
  orphaned). The plan is gone, so the games cannot be rebuilt — there is
  nothing correct to do but say "no such series"; not called a mistake.
- **`_maybe_interviews` initial `running` write failing** (the
  `_set_interviews` before the thread starts): per-item saves can still land
  and the final `done` write succeeds, so this is recoverable on its own; only
  a per-item failure (finding 5) loses data.
- **A region already complete at `game_started` is never counted** in
  `regions_completed`: `habits.py` only counts completions on `conquered`,
  and `CONTRACTS.md` does not define the counter. The pre-existing
  `tests/test_habits.py` independent count makes the same choice; left as an
  ambiguous contract reading, not a finding.
- **Series `progress()`/`summary()` raise `ValueError` directly on a corrupt
  middle line** when called on a bare `Series` (the `Tournaments` wrapper
  catches this and reports `problem`/`error`). No production caller uses a
  bare `Series` for display; not called a mistake.

## What was done

- Cloned the bundle into `goblin-pactbreaker-attack-round-14-re`, branch
  `goblin/pactbreaker-attack-round-14-re`; worked only there, no `src/`
  changes, no push, no deployment.
- Probed each subject with throwaway scripts under a 30 s limit before writing
  tests (habits 30 games: 0 mismatches after fixing the probe; concurrent
  `Series`: 4 lines for 2 games; scoreboard double after a failed `recorded`
  write; interview answer lost after a failed save; forked finished game:
  `done`/`[]`, model asked once).
- Added only `docs/ATTACK-REVIEW-14B.md` and
  `tests/test_attack_review_14b.py` (15 tests: 9 passed, 6 `xfail(strict)`).
- Re-ran the new file plus `tests/test_interview.py`, `tests/test_restart.py`,
  `tests/test_series.py`, `tests/test_tournament.py` and `tests/test_habits.py`.

## What became of the findings

All six places are changed; their tests are ordinary tests now. Corrections to the report: the schedule in the tests of
findings 3 and 4 had four games, not two, so "4 lines" proved nothing by itself. The gap between looking and playing was
real all the same: a game is now checked again under the folder's lock when it is written, and the scoreboard leaves out a
game whose id it has. Finding 6: a copy of the very last moment has the same end, so it keeps the interviews of the source;
a copy from an earlier point gets its own.
