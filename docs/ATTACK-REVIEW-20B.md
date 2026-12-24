# Attack review, round 20, part B (newest changes, back end only)

Second reader, back end only, never `src/pactbreaker/web`. Subjects: the
last twelve commits that touch `src/pactbreaker` outside its web folder
(`git log -12 -p -- src/pactbreaker/*.py src/pactbreaker/llm`), in
particular fog visibility (`_fog_clear_to` in `engine.py`), a new pact
reusing the deposit of the pact it replaces (`_freed` in `pacts.py`),
the overlap check of drawn lands in `maps.py`, the scoreboard file and
record in `elo.py`, tournaments that now count on the scoreboard
(`series.py`, `tournament.py`, `setup_of` in `server.py`), `new_person`
and the retry after a failed save in `runner.py`, and `estimate.py`.
Then saved games: export, import, fork, continue, damaged and cut-off
files, a full disk at every write. Read first: `docs/PLAN.md` sections
2 and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`.
Only the findings of `docs/ATTACK-REVIEW-19A.md` and
`docs/ATTACK-REVIEW-19B.md` were read. No `src/` file was changed.

Method: throwaway probes under a 30 s hard limit (fog cases through the
real engine, `_freed` through direct `sign` and through talk
offer/accept/counter, 400 random star polygons against a grid ground
truth, Elo and Series concurrency, a real `GameServer` on port 0,
`Runner` save failures and concurrent submits, `Store` forks, imports,
old-schema migration and a read-only disk), then the committed suite
`tests/test_attack_review_20b.py`: 40 tests, every one
`@pytest.mark.timeout(30)`, slowest 1.6 s for the whole file. A suspicion
became a finding only when a strict xfail test below proves it through
the real code; what could not be proved is listed separately at the end.
At most two test processes were run at once. A live stream
(`GET .../live`) was never read.

## Suite result

`tests/test_attack_review_20b.py`: **35 passed, 5 xfailed (strict)**.
With `--runxfail` all five fail on their assertions. Together with
`tests/test_attack_review_19a.py`, `test_attack_review_19b.py`,
`test_elo.py`, `test_estimate.py`, `test_store.py`, `test_fog.py`:
**155 passed**; and with `test_series.py`, `test_tournament.py`,
`test_pace.py`, `test_runner.py`, `test_runner_review.py`,
`test_pacts.py`, `test_maps.py`: **276 passed**.

## Findings

### 1. Fog: a defender that still holds other land loses the numbers of the conquest

- **Where:** `src/pactbreaker/engine.py:62-77` (`_fog_clear_to`, the
  single-land branch for `attack_started` / `roll` / `conquered` /
  `attack_ended` / `moved`), called from `_make_emit` at
  `engine.py:95-96`, which updates the pre-event `owners` snapshot after
  every emit.
- **Example:** fog on, seat 0 attacks seat 1's territory 1 with scripted
  rolls 6 vs 1 and takes it; seat 1 still owns distant territory 10.
  Raw `conquered` / `attack_ended` carry `clear_to [0, 2]` -- seat 1 is
  missing. `views.events_for(events, 1)` returns
  `conquered: {"armies": null}` and `attack_ended: {"lost": null,
  "killed": null, ...}`, although seat 1 saw `attack_started` and the
  `roll` (the land was still its own then).
- **Why it is wrong:** the per-land branch adds the pre-event owner
  (`owners[t]`, engine.py:77), which is exactly the 19A fix for
  `black_death` / `final_plague`; the single-land branch ignores
  `owners` and recomputes `fog_clear_to` from the post-transfer board,
  where the defender no longer owns the land. `attack_ended` is worse:
  it is emitted after `conquered`, so the `owners` snapshot has already
  been updated to the new owner by then. The 19A fix covered only the
  last-land case, via `out` (seats not in `state.owner`); a defender
  with any other land falls through.
- **Severity:** low--medium. Display/replay only, like 19A findings 1--3:
  the board view for a living seat is unchanged, but the event history
  hides from a player the numbers of a conquest of their own land.
- **Suggested fix:** for `conquered`, add the pre-event owner
  (`owners[data["to"]]`, or `data["previous_owner"]` when not `None`) to
  the clear list, and carry the defender's pre-conquest visibility into
  `attack_ended` (capture it before the owner transfer in
  `_act_attack`, or add `previous_owner` there too). Do not rely on the
  `owners` snapshot at `attack_ended` time.
- **Test:** `test_finding_fog_defender_with_other_land_sees_conquest`
  (strict xfail).

### 2. Scoreboard wins/losses are counted per group occurrence, not per duel

- **Where:** `src/pactbreaker/elo.py:138-147` (`Scoreboard.record`,
  the counted branch). Wins are incremented once per entry of the
  winning group, losses once per entry of the losing group, and both
  loops skip a key when it appears anywhere in the other group.
- **Example:** `record({"ranking": [["A", "A"], ["B"]]})` gives A
  `wins: 2` but B `losses: 1` (each A copy beat B, so B lost two
  duels; `update()` rates both duels). `record({"ranking": [["A"],
  ["A", "B"]]})` gives A `wins: 0` and `rating` +12 -- the lone A beat
  B, its duel with its own copy being skipped by `update()`, but the
  membership test `key_a not in ranking[j]` suppresses the win because
  A also sits in the losing group.
- **Why it is wrong:** the module docstring says a multi-player game
  counts as a set of duels, and `update()` and the existing test
  `test_scoreboard_ties_and_doubles` ("each A copy won one duel against
  B") count per duel. `sum(wins) != sum(losses)` for the same game.
  Ratings are correct; only the record is wrong.
- **Severity:** low. Display/statistics only.
- **Suggested fix:** loop over duel pairs: for groups `i < j`, for
  `a` in `ranking[i]`, `b` in `ranking[j]`, if `a != b` then
  `wins[a] += 1` and `losses[b] += 1`. Ties, already counted per
  occurrence inside one group, are unaffected.
- **Test:** `test_finding_wins_and_losses_count_duels` (strict xfail).

### 3. `duration` accepts wrong types for `seconds` via `float()` coercion

- **Where:** `src/pactbreaker/estimate.py:201-206` (seat `seconds`) and
  `estimate.py:210-214` (`measured["seconds"]`).
- **Example:** `duration(Settings(), [{"seconds": "5"}])` returns a
  normal estimate (5 s per decision) instead of raising `ValueError`.
  `POST /api/settings/check` forwards the caller's seats straight to
  `duration` (`server.py:943-944`), so a wrong-typed request gets a
  200 estimate where `CONTRACTS.md` requires a clean 4xx for wrong
  types -- the same class as the 19B bool fix, one coercion over.
  `duration(Settings(), [{"seconds": 1}], measured={"seconds": True})`
  likewise returns an estimate at 1 s per decision; `float(True)` is
  1.0. No current `src/` caller passes `measured` (the server passes a
  list of measured seat indices separately), so that half is an
  API-only fault until a caller does.
- **Severity:** low. Only the estimate is wrong, by an arbitrary
  factor, and the request is accepted.
- **Suggested fix:** reject anything that is not an `int` or `float`
  (bool excluded) before the `float()` conversion, in both places --
  as `settings.check` and `Handler._opt_number` already do.
- **Tests:** `test_finding_duration_rejects_string_seconds` and
  `test_finding_duration_rejects_bool_measured_seconds` (strict xfail).

### 4. `Store.import_` raises `TypeError`, not `SaveError`, for a non-list `thoughts`

- **Where:** `src/pactbreaker/store.py:831`
  (`for raw in doc.get("thoughts") or []`).
- **Example:** a valid export whose `thoughts` field is replaced by
  `5` makes `import_` raise `TypeError: 'int' object is not iterable`;
  `thoughts: {}` is silently accepted as "no thoughts". The server
  catches a generic `Exception` in `_post_import`, so the HTTP answer
  is still a 400, but the store's own contract (module docstring:
  `SaveError` for a damaged save; `TypeError` only for an argument of
  the wrong type, and the argument here is bytes) is broken for direct
  callers.
- **Severity:** low.
- **Suggested fix:** check `isinstance(doc.get("thoughts", []), list)`
  before iterating and raise `SaveError("bad_save", ...)`, as for
  `events` / `snapshots`.
- **Test:** `test_finding_import_rejects_non_list_thoughts_with_saveerror`
  (strict xfail).

## What was tried, and what came out

1. **Fog (`_fog_clear_to`, engine.py; `views.py`).** Re-probed the 19A
   fixes (last-land defender, black-death victim, final-plague
   one-land victims) -- all hold. Hand cases for a third seat with no
   visibility of either land (numbers null, rolls dropped, spectator
   sees all) pass. The one fault is Finding 1: the pre-event owner
   logic was never applied to the single-land branch. `_fog_clear_to`
   for `turn_started` / `placed` / `armies_left` and the per-land
   owner addition for plague events behave as intended; no landless
   living seat is reachable at `turn_started` in normal play, because
   eliminations run first.
2. **`_freed` (pacts.py).** Direct `sign` re-staking the same
   uncollected stake and sweetener, through talk `offer` -> `accept`
   and through `counter` -> `accept`, reversed seat order, a
   sweetener-only old pact replaced by a stake, and an over-stake
   replacement (refused, old pact untouched) all behave correctly;
   after a replacement the old sweetener is paid and the reserved
   totals match the new pact. The `float()`-style edge cases (armies
   worn down on a reserved territory before replacement) were checked
   by hand calculation against `_take`'s leave-one rule and agree.
   Sound.
3. **Drawn-map overlap (`maps.py`).** Hand cases (shared full and
   partial edges, point touches, T-junction, one land inside another,
   identical polygons reversed and with an extra collinear point, a
   0.05-wide strip, distant squares) agree with `_overlaps` in both
   directions. A throwaway probe of 400 random star polygons against a
   0.25 grid ground truth, refined to 0.05 on disagreement, found no
   false negatives or positives. `MapBook` skips a semantically
   damaged file at start. Sound.
4. **Scoreboard (`elo.py`).** `update` is zero-sum, identical setups
   change nothing, unknown keys start at 1500. `record` dedupes by
   `id`, rolls memory and file back exactly when `_save` fails, and a
   damaged file (string `games`, missing stats keys, counted log entry
   without `after`) is refused. Four threads recording 40 distinct
   games on one instance all land exactly once. The only fault is
   Finding 2 (wins/losses per group, not per duel; ratings fine).
5. **Tournaments counting (`series.py`, `tournament.py`, `setup_of`).**
   `setup_of` keys a seat with no effort at the model's book effort in
   ordinary games and for bare tournament entrants (19B regression).
   A `Series` with a fake runner counts each game once and a second
   run over the same folder re-counts nothing (scoreboard dedup by
   series id); a cut-off last line of `results.jsonl` is ignored and
   truncated before the next append, and the replayed game is not
   rated twice. `schedule` rotates every entrant through every seat
   once per world and variant. Sound apart from the unproven items
   below.
6. **Runner: `new_person` and save-failure retry.** `new_person`
   resets a waiting player's turn deadline and a reply deadline, and
   does not reset another seat's deadline. A bot game whose store
   fails once on `placed` or `game_over` finishes event-for-event
   identical to a clean run (dice restored); a person's `submit`
   failing twice answers `RuleError("save_failed")` with the game
   unchanged and the third identical submit lands; two concurrent
   `submit` calls with the same number give one `ok` and one `stale`.
   Sound.
7. **Estimate (`estimate.py`, `PaceBook`).** `decisions` grows with
   players, map size and messages; `duration` rejects bool seat
   seconds (19B regression). `PaceBook` survives a failed write (memory
   stays authoritative, the next `add` builds on it), skips damaged
   entries, and one instance under four threads keeps all 40 adds.
   The only faults are Finding 3.
8. **Saved games (`store.py`, server fork/continue).** Fork succeeds
   at snapshot event numbers, the fork continues, exports and imports,
   its dice start at position 0 and `counted` is False. Import refuses
   a cut-off export and a tampered state, and accepts an export whose
   hashes were stripped (old saves). An append into a read-only
   directory raises `sqlite3.OperationalError` and leaves only the
   creation events stored (the Runner converts it to `SaveFailed`).
   A database from before the hash columns migrates and loads. A
   second `Store` instance on one file loads fine, and four threads
   loading concurrently from one instance see the same game. Sound
   apart from Finding 4. Server-side `continue` / `_restore_pending`
   and fork's `counted=False` registration were read and probed
   through the existing suites; a fork or import keeping a stale
   `meta["recorded"]` flag is display-only because the record is
   created with `counted=False`.

## Unproven suspicions (not findings)

- **A series with some failed games reports state `"done"`.**
  `tournament.py:256-258` returns `"done"` when done + failed covers
  the plan and at least one game finished. Reproduced in 19B and
  again here in spirit; "done" may mean "finished, no longer
  running" rather than "all succeeded", and the failures are listed
  in `progress`. Not asserted.
- **A tournament game whose scoreboard write fails is never scored.**
  `Series._play_one` notes a `setup_of` / `record` failure in memory
  and returns `"done"`; the result line is already in
  `results.jsonl`, so a later run skips the game. This needs the
  scoreboard write to fail, and the series docstring accepts the
  trade-off (never counted twice, possibly lost once). Not asserted.
- **Deleting a model mid-game splits its rating.** After deletion,
  `setup_of` falls back to the book `id` instead of the model name
  used before (probed: `my-model|medium|` becomes
  `<id>||`). The seat spec stored in the save carries only the
  `model_id`, so the name cannot be recovered. No contract pins the
  fallback. Not asserted.
- **A negative `thoughts.no` inserted by hand into the SQLite file
  loads fine** (`_verify` checks only `> len(events)`), where
  `add_thoughts` and `import_` refuse negatives. Only reachable by
  editing the database directly; the export of such a save then
  refuses to import. Not asserted.
- **`duration` with a non-string `name`** (`{"name": 42}`) returns
  `slowest: 42`. Harmless in the estimate itself; whether the
  settings screen must refuse it is not pinned down. Not asserted.
  (The `measured["decisions"]` coercion of bools/strings is the same
  `float()` class as Finding 3 but has no caller in `src/` at all,
  so it is left as a remark, not a second finding.)

## Remarks (inner functions, no production caller can pass these values)

- Two `Scoreboard` or `PaceBook` instances on one file can lose each
  other's concurrent adds (each keeps its own memory; the second
  write wins). `GameServer` creates exactly one of each; sequential
  two-instance adds are covered by the re-read in `add` / `seconds`.
  Probing two `PaceBook` instances adding concurrently lost half the
  adds.
- `new_person(99)` and `new_person` on a bot seat are silent no-ops;
  `replace` validates its seat, `new_person` does not. The server
  only calls it with a validated person seat.
- `update` with a boolean or NaN `k` / rating, `duration` with
  `measured` values of boolean type for `decisions`, and
  `Runner._wait_person` with `time_limit: True` (counted as 1.0 s)
  are accepted by `float()`; `Handler._opt_number` and the
  scoreboard's file validation refuse booleans from real callers.
- `Store.append` / `create` on a full or read-only disk raise raw
  `sqlite3.OperationalError`, not `SaveError`. The `Runner` converts
  any `_save` exception into `SaveFailed` and rolls back, which is
  the contract the runner promises; a direct `Store` caller (or a
  server create) sees the raw error, with the transaction rolled
  back.
- `Store.import_` accepts `data` as a `str` as well as bytes, and an
  event with `no: true` for event 1 (`True == 1`) is normalised to
  `1` on re-insert. Harmless.
- `Scoreboard.record` with no `id` cannot dedupe, so the same game
  recorded twice counts twice. Every production caller passes an
  `id`.

## Contract reading

Every function named for this part in `CONTRACTS.md` exists with the
given signature (`Series.__init__` with `setup_of`, `elo.update` /
`Scoreboard` / `setup_key`, `runner.Runner`, `estimate.decisions` /
`duration` and `PaceBook`, `maps.check_map` / `_overlaps` / `MapBook`,
`store.Store` with `export` / `import_` / `fork`). This round only
attacked them; it did not implement or change them. The fog paragraph
was read as in 19A -- a seat sees the numbers of events naming lands
it held when the event happened, not only after a transfer -- which
is what Finding 1 rests on; the per-land branch of `_fog_clear_to`
already implements that reading for plague events. Where the
contracts are silent (a series with failures being `"done"`, the
scoreboard key after a model is deleted, whether `duration` must
reject booleans in `measured`) the reading is the code's, except
that Finding 3's seat-`seconds` half rests on the explicit "wrong
types get a clean 4xx" rule for the server.

## What became of the findings

Open: all five are strict xfails in `tests/test_attack_review_20b.py`
and will turn red the moment the code is fixed, at which point the
marks must come off.

## What became of the findings

2, 3 and 4 were fixed on 12-24. 1 is no fault: the land is out of the defender's sight after the conquest, and the
number of armies that moved in is the number standing there, which the board hides too. The losses are known from the
rolls, which the defender saw. `docs/CONTRACTS.md` says so now, and the test states the rule.
