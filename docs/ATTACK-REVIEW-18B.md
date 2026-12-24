# Attack review, round 18, part B (tournaments, scores and time limits)

Second reader, back end only, never `src/pactbreaker/web`. Subjects:
`src/pactbreaker/series.py`, `src/pactbreaker/elo.py`,
`src/pactbreaker/habits.py`, the tournaments in `src/pactbreaker/server.py`,
and in `src/pactbreaker/runner.py` the time limits of people, replies that
are not given, pauses while a clock runs, a seat that is freed and taken
again, and a failing save at every kind of step (person, bot, model, reply,
last move of the game). Tournaments were played through the real server on
port 0: start, stop, go on after a restart, delete while running, two at
once, a player that always fails, seats rotating fairly, results adding up.
Scoreboard: ratings adding up over many games, ties, knocked out in the
same round, the same model twice in a game, unknown names, a damaged file,
two games ending at once. Read first: `docs/PLAN.md` sections 2 and 3, all
of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the findings
of `docs/ATTACK-REVIEW-17A.md` and `docs/ATTACK-REVIEW-17B.md` were read
(their fixes are in HEAD: the save-failure retry, the replace deadline
reset, `PaceBook.seconds`).

Method: probes under a 30 s hard limit, then the committed suite in
`tests/test_attack_review_18b.py` — 32 tests, every one
`@pytest.mark.timeout(30)`, slowest 2.21 s (the free-and-rejoin deadline
test), port 0 only, no live stream read. No `src/` file was changed.
A suspicion became a finding only when a test proved it through the real
code; what could not be proved is listed separately at the end.

## Suite result

`tests/test_attack_review_18b.py`: **22 passed, 10 xfailed (strict)**.
With `--runxfail` all 10 fail on their assertions. Together with
`test_elo.py`, `test_series.py`, `test_tournament.py`, `test_habits.py`,
`test_runner.py` and `test_attack_review_17b.py`: **163 passed** (the
round-17B xfails assert the fixed behaviour now).

## Findings

### 1. A first game between identical setups crashes the scoreboard record

`src/pactbreaker/elo.py:50-52` (`update` builds `out` only from the input
ratings plus keys that gained a delta) and `src/pactbreaker/elo.py:115-131`
(`record` then reads `new[key]` for every setup in the game, after already
incrementing the in-memory `stats` counters, with the rollback only
covering a failure inside `_save()`).

`update({}, [["A"], ["A"]])` returns `{}`: the only duel is between two
copies of the same setup, which is skipped, so no delta is made and the
unknown key never enters the output — although `update` promises that
unknown keys start at `START_RATING`. `Scoreboard.record` therefore raises
`KeyError: 'A'` before writing anything, leaving `stats` incremented in
memory. The same happens for `[["A", "A"]]` and for a single-seat
`[["A"]]`.

Example (proved, `test_scoreboard_first_game_with_only_identical_setups`
and `test_server_same_bot_game_is_recorded_once`): the first game ever
recorded between two greedy bots. Through the real server the game goes
`over`, but `GET /api/scoreboard` shows
`{"setup": "bot:greedy||", "rating": 1500.0, "games": 5, ...}` — the
count grows with every retried attempt from `_record_if_over`
(`src/pactbreaker/server.py:2456-2477`), no `scoreboard.json` is ever
written, and `record.recorded` stays `False`. This is exactly the case
PLAN.md section 2 names: "One LLM may fill several seats … Duels between
identical setups do not change the rating" — they should still count as a
game, with no rating change.
**Severity: medium** — the rating itself is unharmed, but the first
same-setup game is never recorded and the in-memory counts lie until a
restart. **Fix:** include every key of the ranking in `update`'s output at
its starting rating, and/or guard `entry["after"]` with
`new.get(key, START_RATING)` and roll `self._data` back on any exception
in `record`, not only on a `_save` failure.

### 2. A damaged scoreboard file with a sane top level is accepted, then crashes

`src/pactbreaker/elo.py:84-87` (`Scoreboard.__init__` checks only that the
file parses and that `ratings`/`stats`/`log` have the right top-level
types). A hand-edited or torn file whose entries are damaged loads fine
and then raises `TypeError`/`KeyError` in `table()`, `history()` or
`record()` instead of the `ValueError("scoreboard file is damaged")` the
constructor promises.

Example (proved, `test_scoreboard_damaged_partial_file_is_refused`):
`{"ratings": {}, "stats": {"A": 5}, "log": []}` loads, then `table()`
raises `TypeError: 'int' object is not a mapping`; a log entry without
`counted` makes `history()` raise `KeyError`. The constructor already
refuses broken JSON; the same refusal should cover damaged entries.
**Severity: low** (the file is written atomically, so this needs a hand
edit or an older/different writer; but the server then answers 500 on
`GET /api/scoreboard` instead of a clean refusal). **Fix:** validate the
entry shapes in `__init__` (rating values numeric, `stats` values dicts
with the four counters, log entries with `game`/`counted`/`after` where
claimed) and raise the same `ValueError`.

### 3. A freed and retaken person seat keeps the old player's deadline

`src/pactbreaker/runner.py:490-495` (`_wait_person` uses
`self._deadlines.setdefault(key, …)`, so a re-entered wait keeps the first
deadline) is safe for spurious wake-ups, but the server's free/join path
never tells the runner a new player arrived: `_host_free`
(`src/pactbreaker/server.py:2062-2090`) and `_post_room_join`
(`src/pactbreaker/server.py:2204-2247`) only change tokens and meta,
unlike `Runner.replace` (`src/pactbreaker/runner.py:177-178`), which drops
the replaced seat's deadlines — the round-17B fix for the same family.

Example (proved, `test_server_free_and_rejoin_resets_the_turn_deadline`):
seat 0 with a 2.0 s turn limit is freed at 0.4 s and rejoined by a new
player; at 2.0 s the new player is fallen back with `"time ran out"`
although only 1.6 s had passed for them. **Severity: low.** **Fix:** give
`Runner` a deadline-clearing entry point and call it from `_host_free`
(and/or `_post_room_join`), as `replace` does.

## What was tried, and what came out

1. **Elo arithmetic.** 200 random rankings with tie groups: points add to
   zero and every key is preserved. Ten sequential games between two
   setups: games/wins add up, ratings sum to `2 * START_RATING`, history
   grows and survives reopening. Four threads recording 80 distinct games
   on one `Scoreboard`: all land exactly once, ratings add up (two games
   ending at once — sound). Ties, unknown keys starting at 1500, uncounted
   games listed but unchanged, and atomic writes were already covered by
   `test_elo.py` and still pass. Knocked out in the same round: the
   `game_over` ranking from a real game is flat and distinct (victory
   ranks same-round eliminations by pre-hit territories, then armies), so
   each duel in the pair is scored separately — no tie group is invented
   by `_ranking`.
2. **Habits.** A real Greedy/Traitor bot game: turns, attacks started and
   lands taken sum to the event counts, exactly one `games_won`. `HabitBook`
   records a game once, survives a broken file by starting empty (by
   design), and `describe` thresholds were already covered.
3. **Series.** Schedule rotates every entrant through every seat once per
   world and variant (existing `test_series.py`). A 3-bot tournament on
   2 worlds: 6 unique results, each entrant exactly twice in seat 0 and
   twice in seat 1, summary games add to `done * players`. Parallel=2:
   9 games, each once. Truncated last lines, corrupt middle lines and
   failing factories were already covered and still pass.
4. **Tournaments through the real server.** Two series at once both
   finish; stop while an offline model retries returns promptly with no
   results; delete while running removes the folder and 404s afterwards;
   a server restart starts nothing by itself and `continue` replays
   nothing (results byte-identical); a model that always answers garbage
   gets fallbacks and the series finishes with results recorded.
5. **Runner: people and time.** A reply that is never given times out
   into a fallback that silences only the replier (reply event with
   `text: null`); the active player's turn goes on. Pausing during a
   person wait does not freeze the clock: the turn ends by its limit, and
   only then does the status become `paused` (pause takes effect between
   turns, as CONTRACTS says). Replacing a person resets the deadline
   (round-17B fix, still passing).
6. **Runner: failing saves at every step.** Person submit (including a
   reply): `RuleError("save_failed")`, game unchanged, the same action
   re-sent works. Bot placement, bot attack and the game-over move: the
   step is rolled back and retried after `OFFLINE_RETRY_SECONDS`, the game
   finishes with exactly one `game_over`/`dice_revealed` and no fallback.
   A model reply whose save fails is asked afresh and played exactly
   once. Even a timeout fallback whose save fails is retried once. An
   LLM that gives no reply is silenced by fallback and the turn goes on.

## Unproven suspicions (not findings)

- **A series with some failed games reports state `"done"`.**
  `tournament.py:254-256` returns `"done"` whenever at least one game
  finished and done+failed covers the plan. `progress()` and `summary()`
  do report the failures, and "done" may mean "finished, no longer
  running" rather than "all succeeded". Not asserted.
- **Tournament games never reach the server scoreboard or habits.**
  `Tournaments._worker` (`tournament.py:210`) builds its `Series` with no
  `scoreboard`, and `Tournaments` takes none. PLAN.md section 2 says test
  series add results to the scoreboard, but the tournaments page has its
  own summary from `results.jsonl`, so the omission may be intended. Not
  asserted.
- **A damaged `series-id` file loses the rating forever.**
  `series.py:413-435` refuses to guess a new id (to avoid double-rating),
  `_play_one` notes the failure only in memory, and the next run skips
  the game because its result line exists. The file is written
  atomically, so this needs a hand edit. Not asserted.
- **Deleting a model mid-game splits its rating.** `_setup_key`
  (`server.py:2432-2436`) falls back to the book `id` when the model is
  no longer in the book, instead of the model name used before. No
  contract pins the fallback. Not asserted.
- **Student's t quantiles beyond the table.** `_mean_and_ci`
  (`series.py:185`) uses 2.021 for 31–59 degrees of freedom (the true
  values run 2.04 down to 2.00), so a borderline interval could name a
  winner slightly early. The comment presents it as a fallback; no
  decision flip was constructed. Not asserted.
- **Pause during an offline retry.** `_wait_retry` (`runner.py:476-486`)
  waits the full retry interval before the loop re-checks the pause
  flag, so a pause asked while a model is offline takes effect only
  after the next ask. The turn has not finished, so this follows the
  between-turns rule. Not asserted.

## Remarks (inner functions, no production caller)

- Two `Scoreboard` instances on one file overwrite each other (each
  keeps its own `_data` and lock); `GameServer` creates exactly one.
- `series._scoreboard_key` (`series.py:792-801`) keys bot entrants by
  name only, so two bots with one name would share a rating — but no
  caller in `src/` passes a scoreboard to `Tournaments`.
- `habits()` on hand-made events: a `bool` `armies` counts as a
  zero-free-army attack, a `conquered` event without a seat sets the
  owner to `None`, and `HabitBook.add` accepts negative counts. `habits`
  is only fed real engine events and `HabitBook` only its counts.
- `Runner.start()` on the same instance reuses person deadlines from a
  previous `stop()`; the server rebuilds a fresh `Runner` on
  `continue`/`_rebuild_runner`, so this is only a harness pattern.
- `time_limit`/`reply_limit` of `0` falls back at once: the server
  allows `>= 0` and the contract defines only `None` as no limit, so
  instant expiry is a consistent reading.
- `_land_over_time` (`series.py:700`) indexes `samples[0]`; a spec with
  no seats cannot arise from `schedule`.
- `update` with an empty ranking or a negative `k`: `Scoreboard.record`
  validates the ranking and no caller passes `k`.

## Contract reading

Every function named for this part in CONTRACTS.md exists with the given
signature (`series.schedule`/`Series`, `elo.update`/`Scoreboard`/
`setup_key`, `runner.Runner`, the `/api/series` and `/api/scoreboard`
calls); this round only attacked them, it did not implement or change
them. Where the contracts are silent (tournament state wording, whether
tournaments rate, pause during an offline retry) the reading above is
the code's, and the point is listed under unproven suspicions rather
than asserted.

## What became of the findings

All were fixed on 12-24; the tests of the findings now pass without a mark.
