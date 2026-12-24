# Attack review, round 19, part B (newest changes, back end only)

Second reader, back end only, never `src/pactbreaker/web`. Subjects: the
last twelve commits that touch `src/pactbreaker` outside its web folder
(`git log -12 -p -- src/pactbreaker/*.py src/pactbreaker/llm`), in
particular the overlap check of drawn lands in `maps.py`, the scoreboard
file and record in `elo.py`, tournaments that now count on the scoreboard
(`series.py`, `tournament.py`, `setup_of` in `server.py`), `new_person`
and the retry after a failed save in `runner.py`, and `estimate.py`.
Then saved games: export, import, fork, continue, damaged and cut-off
files, a full disk at every write. Read first: `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only
the findings of `docs/ATTACK-REVIEW-18A.md` and
`docs/ATTACK-REVIEW-18B.md` were read. No `src/` file was changed.

Method: throwaway probes under a 30 s hard limit (geometry families
against grid-sample ground truth, random star polygons, Elo and
`PaceBook` file damage, two threads recording and adding, `Runner`
deadlines and save failures with a store made to fail once or twice,
real bot games compared event-for-event between a clean run and a run
with a failed save, real `GameServer`s on port 0, and `Store` forks and
imports of tampered exports), then the committed suite
`tests/test_attack_review_19b.py`: 39 tests, every one
`@pytest.mark.timeout(30)`, slowest 1.26 s. A suspicion became a finding
only when a strict xfail test proves it through the real code; what
could not be proved is listed separately at the end. At most two test
processes were run at once. A live stream (`GET .../live`) was never read.

## Suite result

`tests/test_attack_review_19b.py`: **37 passed, 2 xfailed (strict)**.
With `--runxfail` both fail on their assertions. Together with
`tests/test_pace.py`, `tests/test_elo.py`, `tests/test_series.py`,
`tests/test_tournament.py` and `tests/test_attack_review_18b.py`:
**158 passed, 2 xfailed**.

## Findings

### 1. A seat without an explicit effort is rated under a different key from the same model at the same level

`src/pactbreaker/server.py:2936-2949` (`GameServer.setup_of`, the
unification of the old `_setup_key` with `Series`'s `setup_of`):

```python
return setup_key(model, str(spec.get("effort") or ""), spec.get("personality"))
```

A seat with no `effort` plays at the model's book effort: `book.open`
with `effort=None` uses the entry's effort
(`src/pactbreaker/models.py:333`), and `GameServer._effort`
(`server.py:2865`) already knows this — it is used for `note_pace` and
`with_pace` — but `setup_of` keys the seat as `""`. The same model at
the same real level therefore splits into two scoreboard entries, in
ordinary games (via `_ranking` / `_record_habits`) and in tournaments
(via `Series._play_one` -> `_scoreboard_entry`).

Example (proved, `test_setup_of_uses_the_models_default_effort_when_the_seat_gives_none`):
add a model with book effort `"medium"`; then
`setup_of({"kind": "llm", "model_id": mid})` returns `"my-model||"`
while `setup_of({"kind": "llm", "model_id": mid, "effort": "medium"})`
returns `"my-model|medium|"`, although both seats play at `medium`.
The same holds for a tournament entrant (`{"model_id": mid}`, no kind,
no effort). **Severity: low** — ratings are split, not lost: each key
keeps its own history, but a model with and without an explicit effort
looks like two different setups and the counts per setup are halved.
Fix: key the effort with `self._effort(spec)` in `setup_of`'s `llm`
branch, as `note_pace` / `with_pace` already do.

### 2. `duration` accepts a boolean `seconds` as one second

`src/pactbreaker/estimate.py:197-204` (`duration`):

```python
try:
    seconds = float(seconds)
except (TypeError, ValueError):
    raise ValueError(...)
```

`float(True)` is `1.0`, so a seat with `"seconds": true` — a wrong
type through `POST /api/settings/check`, where `duration` is called
with the caller's seats — silently estimates one second per decision
instead of getting the clean 4xx answer `CONTRACTS.md` requires for
wrong types. (A string `seconds` is refused with a 400 via the
`ValueError` handler; only the boolean slips through, and
`settings.check` rejects booleans for every numeric field.)

Example (proved, `test_duration_rejects_bool_seconds`):
`duration(Settings(), [{"seconds": True}])` returns an estimate
instead of raising `ValueError`. **Severity: low** — only the estimate
is wrong, but it is wrong by an arbitrary factor and the request is
accepted. Fix: reject `bool` before the `float()` conversion, as
`settings.check` and `Handler._opt_number` do.

## What was tried, and what came out

1. **Drawn-map overlap (`maps.py:211-272`).** A family of hand-built
   cases (shared full and partial edges, point touches, T-junctions,
   one land inside another, identical polygons reversed or with an
   extra collinear point, thin 0.05-wide strips) all agreed with
   `_overlaps`; 300 random star polygons against a grid sample found
   only thin true overlaps the coarse grid missed, and a finer grid
   confirmed the first of them — no false negatives in 120 more cases
   at 0.2 resolution. Drawn maps built from `worldgen.generate` worlds
   (seeds 1-10) pass `check_map` cleanly; a maximum-size map (60 lands
   of 196 points) checks in 0.36 s. `MapBook` skips a file whose
   `check_map` input is semantically damaged, and concurrent saves
   give 20 unique ids. Sound.
2. **Scoreboard (`elo.py`).** The round-18 fixes hold: first games
   between identical setups count with no rating change; damaged
   partial files are refused by `_entries_ok`; a failed `_save` (a
   stub raising once, and a real read-only directory) rolls memory
   and file back exactly and the retry lands once. Four threads
   recording 80 distinct games on one `Scoreboard` all land exactly
   once, and `update` stays zero-sum with unknown keys starting at
   1500. Sound.
3. **Tournaments counting (`series.py`, `tournament.py`,
   `server.py:setup_of`).** Through a real `GameServer` on port 0: a
   2-entrant bot tournament counts both games on the scoreboard under
   `bot:greedy||` / `bot:random||`, with ratings summing to
   `2 * START_RATING`; identical-bot entrants count with no rating
   change; personalities split the key; a restart and a `continue`
   re-count nothing. `Series` with a fake runner counts each game
   once and a second run over the same folder re-counts nothing.
   The only fault found is Finding 1, which affects the key, not the
   counting. Sound apart from that.
4. **Runner: `new_person` and save-failure retry.** `new_person`
   resets a waiting player's deadline for a turn and for a reply,
   called twice in a row, and does not reset a different seat's
   deadline. A bot game whose store fails once on `placed`,
   `attack_started` or `game_over` finishes with event lists identical
   to a clean run of the same dice, for `SecretDice` and for
   `ScriptedDice` alike — checkpoint/restore puts the dice back.
   An LLM answer whose second action fails its save is asked afresh
   from the new state (the first action stands, nothing is played
   twice). A person's `submit` that fails its save twice answers
   `RuleError("save_failed")` with the game unchanged, and the third
   identical submit lands. Sound.
5. **Estimate (`estimate.py`, `PaceBook`).** `decisions` grows with
   players, map size and messages, and neither `decisions` nor
   `duration` raises for any of a sweep of combinations that
   `settings.check` accepts. `PaceBook` survives a failed write (its
   in-memory values stay authoritative until the next successful
   write, and the next add builds on them), sees another instance's
   sequential add, and keeps `m|low` and `m1|low` apart. The only
   fault found is Finding 2. Sound apart from that.
6. **Saved games (`store.py`, server fork/continue).** Fork succeeds
   exactly at snapshot event numbers and is refused elsewhere; the
   fork continues, exports and imports. Import refuses a tampered
   state, a tampered dice key, a cut-off export and a bad version,
   and accepts an export whose hashes were stripped (old saves). A
   scripted-dice fork is refused with `SaveError` (no fresh scripted
   dice exists) while export/import of scripted dice works. An
   append into a read-only directory writes nothing: the file keeps
   only the creation events, and through the `Runner` the failure
   becomes `SaveFailed` with the game rolled back. A database in the
   pre-`game_class` schema migrates and lists. Sound.
7. **Settings bool flags.** All eight bool settings (`secret_pacts`,
   `stakes`, `sweeteners`, `black_death`, `pacts`, `talk_question`,
   `fog`, `interviews`) are rejected by `check` and `make` for `1`,
   `0`, `"yes"` and `None`. The round-18 fix is complete.

## Unproven suspicions (not findings)

- **A series with some failed games reports state `"done"`.**
  `tournament.py:254-258` returns `"done"` when done + failed covers
  the plan. Probed: one failed and one finished game gives state
  `"done"` with the failure listed in `progress`. "Done" may mean
  "finished, no longer running" rather than "all succeeded"; the
  failure is visible, so not asserted.
- **A tournament game whose scoreboard write fails is never scored.**
  `Series._play_one` (`series.py:405-411`) notes a `setup_of` /
  `record` failure in memory and returns `"done"`; the result line is
  already in `results.jsonl`, so a later run skips the game. This
  needs `setup_of` to raise, which through the server needs the model
  book to be damaged mid-game; the comment in the code accepts the
  trade-off (never counted twice, possibly lost once). Not asserted.
- **Deleting a model mid-game splits its rating.** After deletion,
  `setup_of` falls back to the book `id` instead of the model name
  used before (probed: the key changes from `my-model||` to the hex
  id). No contract pins the fallback, and `_tournament_runner`
  discards the model name at game creation. Not asserted.
- **A `setup_of` / `duration` name of the wrong type.** `duration`
  returns `slowest: 42` for `{"name": 42}`. Harmless in the estimate
  itself; whether the settings screen must refuse it is not pinned
  down. Not asserted (the bool case of Finding 2 is asserted because
  the number itself is silently reinterpreted).
- **Fork and import keep a stale `meta["recorded"] = True`** from the
  source. Both set `counted = False`, so nothing is ever scored
  twice; only the saved flag misdescribes a copy that was never
  recorded. Not asserted.
- **A negative `thoughts.no` inserted by hand into the SQLite file**
  loads fine (`_verify` checks only `> len(events)`), where
  `add_thoughts` refuses negatives. Only reachable by editing the
  database directly, and no secret is involved. Not asserted.

## Remarks (inner functions, no production caller can pass these values)

- Two `Scoreboard` or `PaceBook` instances on one file overwrite
  each other (each keeps its own memory; the second write loses the
  first instance's adds). `GameServer` creates exactly one of each,
  and the sequential two-instance case is covered by the re-read in
  `add` / `seconds`. Concurrent adds through two instances still
  lose entries between the re-read and the write.
- `new_person(99)` and `new_person` on a bot seat are silent no-ops;
  `replace` validates its seat, `new_person` does not. The server
  only calls it with a validated person seat.
- `update` with a boolean or infinite rating, and `duration` with
  `measured` values of boolean type, are accepted by `float()`; no
  caller in `src/` passes such values (the scoreboard validates its
  file, `measured` is never passed by the server).
- `Store.append` on a full or read-only disk raises
  `sqlite3.OperationalError`, not `SaveError`. The `Runner` converts
  any `_save` exception into `SaveFailed` and rolls back, which is
  the contract the runner promises; a direct `Store` caller sees the
  raw error, with the transaction rolled back.
- `Runner._wait_person` with `time_limit: True` counts it as 1.0 s.
  `Handler._opt_number` refuses booleans for seat limits, so this is
  only a direct `Runner` caller.

## Contract reading

Every function named for this part in `CONTRACTS.md` exists with the
given signature (`Series.__init__` with `setup_of`, `elo.update` /
`Scoreboard` / `setup_key`, `runner.Runner`, `estimate.decisions` /
`duration` and `PaceBook`, `maps.check_map` / `MapBook`, `store.Store`
with `export` / `import_` / `fork`). This round only attacked them;
it did not implement or change them. Where the contracts are silent
(the fallback key after a model is deleted, whether a series with
failures is `"done"`, whether `duration` must reject booleans) the
reading is the code's, except that Finding 2 rests on the explicit
"wrong types get a clean 4xx" rule for the server and on
`settings.check`'s uniform bool rejection.

## What became of the findings

Open: Findings 1 and 2 are not fixed. Their tests are
`pytest.mark.xfail(strict=True)` in `tests/test_attack_review_19b.py`
and will turn red the moment the code is fixed, at which point the
marks must come off.

## What became of the findings

Both were fixed on 12-24.
