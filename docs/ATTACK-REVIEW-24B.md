# Attack review, round 24, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`):
fog visibility (`_fog_clear_to` in engine.py), pact replacement reusing
the old deposit (`_freed` in pacts.py), the drawn-land overlap check
(maps.py), the scoreboard file and record (elo.py), tournaments that now
count on the scoreboard (series.py, tournament.py, `setup_of` in
server.py), `new_person` and the retry after a failed save (runner.py),
estimate.py, the memory of removed models in models.py (`identity`,
`_gone`), shared borders with lands that changed hands (`taken`,
`border_lands`, `on_captured` in pacts.py), saved games whose model was
removed (`_model_gone`, `_refuse_without_model` in server.py) — plus the
new joint-target signing-turn rule since today (only attacks after the
signing count: `tried_target` and `_since_signing` in plague.py,
`signed_turn`, `fail_since` and `took_since` in model.py), and saved
games: export, import, fork, continue, damaged and cut-off files, a
full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the findings
of `docs/ATTACK-REVIEW-23B.md` were read; there is no
`ATTACK-REVIEW-23A.md` in this bundle. No `src/` file was changed.
`docs/ATTACK-REVIEW-23B.md` findings 1 and 2 are already fixed at the
head (`da026f6`) and were re-probed below, not re-reported.

Method: throwaway probes under a 30 s hard limit (real `Game`,
`pacts.sign`, `Store`, `Scoreboard`, `Series`, `Tournaments`,
`ModelBook`, a real `GameServer` on port 0), then the committed suite
`tests/test_attack_review_24b.py`. A suspicion became a finding only
when a strict xfail test proves it through the real code; everything
else asserts behaviour probed through the real code and found sound.
Two of my first probes were wrong in their setup (armies placed on the
wrong land so attacks never captured, and a stale `Pact` object held
across `Game.act`, which deep-copies active pacts) and one test used a
staked attack source with too few free armies; all were corrected
before anything was called a mistake. At most one test process was run
at a time, no live stream was read, and no test takes more than 3 s.

## Suite result

`tests/test_attack_review_24b.py`: **35 passed, 1 xfailed (strict)**,
in about 0.4 s; every test is `@pytest.mark.timeout(30)`, port 0 only.
The xfail fails on its intended assertion under `--runxfail`.
Alongside, the untouched suites `test_attack_review_23b`,
`test_attack_review_20a` (66 passed) and `test_pacts`, `test_fog`,
`test_store`, `test_elo`, `test_series`, `test_tournament`,
`test_models`, `test_estimate` (295 passed) still pass.

## Findings

### 1. A pre-feature save loaded mid-turn credits attacks made before the signing

- **Where:** `src/pactbreaker/model.py:260-263` (`GameState.from_dict`
  builds `Pact(**p)`, so a pact dict without the new fields gets the
  defaults `signed_turn=-1`, `fail_since=1.0`, `took_since=False`),
  `src/pactbreaker/plague.py:169-175` (`tried_target`: when
  `signed_turn != state.turn_no` it falls back to `real_try(state,
  target=...)`, which uses the whole turn's `fail_by_target` /
  `captured_from`), `src/pactbreaker/engine.py:795-796`
  (`Game.from_dict` discards the loaded events for this purpose).
- **Example:** seat 0 captures a land of seat 1, offers a
  `joint_target` pact against 1 to seat 2, seat 2 accepts, and the
  game is then saved by the previous version (the pact dict has no
  `signed_turn` / `fail_since` / `took_since`). Loading that save and
  ending seat 0's turn gives `pact.tried == [0]` — the pre-signing
  capture counts. The same sequence in a live game, or in a save
  written by the current version (which stores the three fields),
  gives `tried == []`, as the new rule requires. The test strips
  exactly those three fields from `Game.to_dict()` and loads through
  `Game.from_dict` with the events present.
- **Why it is wrong:** the rule decided on 12-24 is "in the turn in
  which a joint-target pact is signed, only attacks after the signing
  count". A mid-turn save from an earlier version is exactly a
  restart in the signing turn, and the loaded state still carries the
  pre-signing attacks in `turn.fail_by_target` / `captured_from`, so
  the fallback credits them. The information needed to do better is
  present at load time: `Game.from_dict` receives the event chain,
  which contains the `pact_signed` event and its `turn_no`, and the
  `attack_ended` / `conquered` events after it.
- **Severity:** low. Only saves written before commit `2dfe5ae` and
  reloaded while the signing turn is still open are affected; a pact
  signed in an earlier turn loads correctly because `start_turn`
  reset the whole-turn counters. No armies, dice or secrets are
  affected, and only the `tried` credit (kept/broken at settlement)
  is at stake.
- **Suggested fix:** in `Game.from_dict`, after building the state,
  for each pact with `signed_turn == -1` whose `pact_signed` event
  has `turn_no == state.turn_no`, rebuild `signed_turn`,
  `fail_since` and `took_since` from the events after that signing;
  at minimum, mark it as signed in this turn with
  `fail_since = 1.0` and `took_since = False` (conservative: loses a
  post-signing credit in that one save rather than crediting a
  pre-signing attack).
- **Test:** `test_old_save_without_signing_turn_fields_does_not_credit_pre_signing_attack`
  (strict xfail; fails under `--runxfail` with `tried == [0]`).

## What was tried, and what came out

- **Joint-target signing turn (new rule).** Pre-signing capture only:
  `tried == []`. Pre-signing risk plus a weak post-signing attack:
  `fail_since` contains only the post-signing attack and `tried ==
  []`, while the combined whole-turn chance would have passed. A
  strong post-signing attack counts. Restart mid-turn through
  `Game.to_dict` / `from_dict` and through `Store` create/append/load,
  and fork at the signing snapshot, all keep `signed_turn` /
  `fail_since` / `took_since` and give `tried == []`. Replacing a
  joint-target pact in the same turn resets `fail_since` /
  `took_since`, with and without stakes reused through `_freed`.
  The recipient's next turn counts its whole turn. `plague.tried_target`
  directly returns `False` after a pre-signing capture. The
  elimination shortcut in `engine.py:577-581` only fires for pacts
  already active, and `check_terms` refuses a target that is no
  longer alive, so an elimination before the signing cannot be
  credited and one after it is. All sound apart from Finding 1
  (pre-feature saves).
- **The round-23 fixes, re-audited.** `TokenVault._persist` loops on
  `os.write` and a short write followed by `OSError` returns `False`
  and keeps the previous file (probed with a patched `os.write`).
  `check_map` marks a polygon bad for a coordinate outside 0..1000
  or over `MAX_NUM` and never calls `border_neighbours` for it
  (probed with a spy). Both sound.
- **`_fog_clear_to` (`engine.py:62-77`).** A living defender who
  loses an isolated land sees the `roll`s but gets `armies` /
  `lost` / `killed` as `null` on `conquered` / `attack_ended`, and
  its view hides that land's count; a defender who still borders
  the land sees the numbers. `black_death` per-land `clear_to`
  includes the pre-event owner. All sound.
- **`_freed` (`pacts.py:336-343`).** Same-kind replacement re-stakes
  a larger amount on the same land (stake 4 on 5 armies), collects
  once, and leaves one army; a sweetener is not freed, so a new
  stake that would leave fewer than 1 army besides it is refused
  with the board untouched; a different-kind pact does not free the
  deposit. All sound.
- **Drawn maps (`maps.py`).** Far polygon points are refused before
  the neighbour search (above); overlapping squares are reported
  and edge-touching squares are not; `MapBook.save` with `os.fsync`
  raising leaves no temp file and no in-memory entry. All sound.
- **Scoreboard (`elo.py`).** `update` is zero-sum and skips
  same-setup duels; `record` ignores a duplicate `id` and, when
  `_save` fails, rolls memory back so the game can be recorded
  again; 12 concurrent `record` calls land exactly 12 histories;
  `setup_key` escaping keeps `"a|b"` and `"a\\b"` distinct. All
  sound.
- **Tournaments counting (`series.py`, `tournament.py`, `setup_of`).**
  `schedule` puts every entrant in every seat once per world. A
  `Series` restart skips a finished game and replays a truncated
  last `results.jsonl` line exactly once; parallel `Tournaments`
  pieces are disjoint and finish `done`. `setup_of` / `_effort`
  use the explicit seat effort over the book effort and
  `ModelBook.identity` for removed models (see below). All sound.
- **`new_person` and save-failure retry (`runner.py`).** A bot game
  whose store fails once on a `placed` event finishes event-for-event
  identical to a clean run (with `OFFLINE_RETRY_SECONDS` shortened
  in the test, as the 60 s wait is by design), with no fallback.
  `new_person` drops only that seat's deadlines. `Runner._commit`
  with a failing `append` raises `SaveFailed` and restores events
  and armies exactly; the next commit succeeds. All sound.
- **Estimate (`estimate.py`).** `decisions` is ordered
  `low <= expected <= high`; `duration` rejects bool and NaN seat
  seconds; `PaceBook` keys escape `%` and `|` and a second instance
  sees the first instance's adds. All sound.
- **Removed models (`models.py`).** `identity` after `remove`
  survives an intervening `add` and a restart, stores no key or
  URL in `gone`, returns `None` for non-string ids, and a second
  `remove` raises. All sound.
- **Shared borders (`taken`, `border_lands`, `on_captured`).**
  Capturing a named land marks `taken`, `border_lands` becomes
  empty, and the pact stays `active` at turn end even with many
  armies moved in. All sound.
- **Saved games whose model was removed (`server.py`).** With a real
  server on port 0: after deleting the model, `stop` then
  `continue` answers 409 `model_gone`; after `/replace` to a bot,
  `continue` answers 200. Forking with a forgotten model answers
  400 and stores nothing (the existing pinned behaviour). All
  sound.
- **Saved games (`store.py`).** Export -> import forces
  `counted = False`; a cut-off export and a tampered meta are
  refused with `SaveError`; fork at the latest snapshot gives
  exactly one `dice_changed` event, fresh dice, `counted = False`;
  appending a wrong tail is refused and the load still works; a
  second `Store` instance loads the same events. All sound.

## Unproven suspicions (not findings)

- **Fork and import keep a stale `meta["recorded"] = True`.** The
  fork is registered with `counted=False` and `recorded=False`, and
  import forces `counted=False`, so `_record_if_over` never scores
  either. Display only. Not asserted.
- **`Scoreboard._save`, `HabitBook._save` and `PaceBook` do not
  `fsync` before `os.replace`.** A process kill still leaves the
  previous file intact; only a power loss could lose a just-replaced
  file. Not asserted.
- **`Store._verify` accepts a hand-inserted thought with a negative
  `no`** (it checks only `> len(events)`), while `add_thoughts` and
  `import_` refuse negatives; an export of such a save then refuses
  to import. Only reachable by editing the SQLite file directly.
  Not asserted.
- **Long diagonal segments within 0..1000** make `border_neighbours`
  insert many grid cells per segment, so a drawn map could still be
  slow even after the far-point fix; no hang was proved within the
  30 s probe limit, and the stage is bounded by the coordinate
  range now. Not asserted.
- **LLM thoughts are collected before the answer is played**
  (`runner.py:381`), so a `SaveFailed` retry could duplicate a
  diary/thinking entry for the retried answer. Game state is rolled
  back correctly; the thought duplication was not proved with a
  real `LlmSeat`. Not asserted.
- **Series `_series_id` with a damaged, non-hex file** refuses to
  rate games rather than guessing a new id. Deliberate per its
  comment; not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `Scoreboard.record` with no `id` cannot dedupe, and `table()`
  spreads `**stats` after `rating`, so a hand-edited file with a
  `rating` key inside `stats` would win; production callers always
  pass an `id` and the writer never emits extra keys.
- `decisions(..., measured={"decisions": "123"})` iterates the
  string's characters; `measured` has no caller in `src/` that
  passes such values (the server calls `duration` without
  `measured`).
- `Store.fork` of a `ScriptedDice` game raises a clean
  `SaveError("bad_dice")`: production games use `SecretDice`
  (`server.py` creates `SecretDice.fresh()`), for which fork works.
- `_refuse_without_model` reads `record.runner._spec` without a
  `None` check; every record built by `_register` / `_tournament_runner`
  has a runner. Not reachable through the server.
- `TokenVault._persist` changes in-memory state before persisting
  and returns `False` without rolling memory back, as in 23B; the
  loss only shows after a restart, which is unavoidable on a full
  disk.

## Contract reading

- The signing-turn rule is read as applying also to pre-feature
  saves loaded mid-turn when the event chain is available at load
  time — that is Finding 1. New saves store the three fields, so
  they are unaffected.
- `taken` is read as permanent: once a named land changes hands it
  no longer counts, even if it changes back.
- This round only attacked the named functions; it did not
  implement or change any of them. The functions named for this
  part in `CONTRACTS.md` (`plague.tried_target`, `pacts.sign`,
  `views.fog_clear_to`, `elo.update` / `Scoreboard` / `setup_key`,
  `estimate.decisions` / `duration`, `ModelBook.identity`,
  `Series`, `Tournaments`, `Store`, `Runner`, `server.setup_of`)
  exist with the given signatures in the code as read.

## What became of the findings

Not changed, on purpose. It is only about a save written before 12-24 in the middle of the turn of a signing. Both
players signed when an earlier attack in the turn still counted, so that rule holds for the rest of that one turn. The
test now checks this. The round does not count as one without findings.
