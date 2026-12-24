# Attack review, round 30, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside `web`
(`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`), newest first:
mid-turn reach (`before_attack` / `record_reach` in `plague.py`, `engine.py`),
the signing-turn rule (`signed_turn` / `fail_since` / `took_since`,
`tried_target` / `_since_signing`), reachable in the signing turn
(`in_reach` / `pacts.sign`), `_fog_clear_to` in `engine.py`, `_freed` in
`pacts.py`, drawn-land overlap in `maps.py`, the scoreboard file and record
in `elo.py`, tournaments that now count on the scoreboard (`series.py`,
`tournament.py`, `setup_of` in `server.py`), `new_person` and the retry after
a failed save in `runner.py`, `estimate.py`, the memory of removed models in
`models.py` (`identity`, `_gone`), shared borders with lands that changed
hands (`taken`, `border_lands`, `on_captured` in `pacts.py`), saved games
whose model was removed (`_model_gone`, `_refuse_without_model` in
`server.py`) — and saved games: export, import, fork, continue, damaged and
cut-off files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`,
then `src/pactbreaker/model.py`, and the findings of
`docs/ATTACK-REVIEW-29A.md` and `docs/ATTACK-REVIEW-29B.md` only. No `src/`
file was changed. Probes were throwaway scripts under a 30 s hard limit,
then the committed suite `tests/test_attack_review_30b.py`. No
strict-xfail test was needed: every probe below passed through the real
code, so no proven mistake was found this round.

Decided, not findings: a pact from an older save (`signed_turn` -1) keeps
the old rule; after a failed write of the token file memory keeps the new
state. Signing in MOVE records no reach: `CONTRACTS.md` says `pacts.sign`
does the reachable recording "before MOVE", and a move cannot create reach.

## Suite result

`tests/test_attack_review_30b.py`: **27 passed** in about 0.2 s; every
test is `@pytest.mark.timeout(30)` and runs in well under a second, uses
port 0 where a server is needed, and reads no live stream. Untouched
suites still pass, run one process at a time:
`test_attack_review_29a` (118 passed), `test_attack_review_29b` plus
`test_pacts`, `test_plague`, `test_fog`, `test_elo`, `test_estimate`,
`test_models`, `test_store`, `test_series`, `test_tournament`,
`test_maps` (418 passed), `test_runner` / `test_engine` (92 passed),
`test_server` (52 passed). Two initial failures in the new suite were
errors in my own test setups (a stale pact reference across `act()`'s
deep copy, and a placement total that did not match the due armies); both
were fixed before any finding was considered.

## Findings

None. No proven mistake was found in this round.

## What was tried, per subject

- **Joint target, signing turn / reach** — through a real `Game`: a
  pre-signing high-risk failed attack leaves `fail_since == 1.0` and no
  try; a weak post-signing attack does not count, weak plus a strong
  post-signing attack that captures does; a replacement in the signing
  turn resets `fail_since` / `took_since` and ends the old pact; signing
  in REINFORCE records `reachable` (due armies beside the target),
  signing in MOVE records none and the next turn's `start_turn` records
  it; a `signed_turn` of -1 (older save) falls back to `real_try` over
  the whole turn. **All passed.**
- **Fog (`_fog_clear_to`)** — a defender who still owns another land sees
  the rolls of the fight but gets `armies: null` for `conquered` once the
  land is gone; a far seat sees no rolls at all; a Black Death victim
  sees their own loss on a land a far seat (and seat 99) does not. A
  separate sweep of 10 four-player bot-only fog games recomputed the
  expected `clear_to` from the event stream alone (owners and alive
  rebuilt from `game_started` / `conquered` / `emptied` / `eliminated`)
  and found no seat in `clear_to` without both lands visible, dead, or
  landless. **All passed.**
- **`_freed`** — replacement reuses the old stake (board + reserve
  conserved, the old sweetener paid at once); a stake 10 on top of a
  freed stake 6 is refused with the old pact and board unchanged; a
  different kind or a different partner frees nothing. A 200-trial
  random-pact sweep (ceasefire / shared_border / joint_target, random
  sources) never left a territory with fewer than 1 unreserved army.
  **All passed.**
- **Border lands** — `on_captured` marks a named land taken, both called
  directly and through a real capture in `Game`; `border_lands` then
  omits it, `on_turn_end` does not break on piling on it, and piling on
  a still-counted land does break. **All passed.**
- **Maps** — identical reversed polygons overlap, touching squares do
  not; a polygon point at `1e308` is refused in well under a second; a
  300-trial star-polygon sweep against Monte-Carlo sampling found no
  missed overlap; a dense 60-land / 200-point map checks in about 2 s.
  **All passed.**
- **Elo / Scoreboard** — `update` counts every duel once for both sides,
  skips self-duels, and conserves points; `record` dedups by game id
  (twice, and from 10 threads); a write with `os.replace` failing
  raises, leaves memory and file empty, and the same record succeeds on
  retry. **All passed.**
- **Series / tournament / `setup_of`** — a results file cut mid-line is
  truncated away on the next run, the cut game is replayed exactly
  once, and the scoreboard dedups it by series id + game id (games stay
  at 2); `schedule` rotates every entrant through every seat with
  unique ids; `setup_of` still rates a removed model by its old
  identity (`cloud-model|high|`). **All passed.**
- **Runner: `new_person`, save-failure retry** — `new_person` drops
  only that seat's deadline and the seat gets a fresh one; a store
  failing on its *second* append makes the second `submit` raise
  `RuleError("save_failed")` with phase and event count unchanged, and
  the same action succeeds on retry. **All passed.**
- **estimate.py** — `decisions` grows with map size and players;
  `duration` refuses bool / string seconds; `PaceBook.add` ignores bool
  answers and a fresh `PaceBook` on the same file still knows the
  measured time. **All passed.**
- **Models (`identity`, `_gone`)** — re-adding the same model after
  removal gets a new id, the old identity (including an empty effort)
  survives, a fresh `ModelBook` on the same file still knows it, and
  removing the gone id again raises `unknown_model`. **All passed.**
- **Saved games whose model was removed** — through a real server on
  port 0: a gone cloud model stays model-less in `_resolve_deferred`
  and `_resolve_models(..., saved=True)` while a fresh resolve refuses
  it; fork of a game with a removed model opens paused and both
  `resume` and `continue` answer 409 `model_gone` until `/replace`
  gives the seat to a bot; `continue` after `stop` refuses with 409
  `model_gone`; opening a saved game after a restart with the model
  removed succeeds paused and `resume` answers 409 `model_gone`.
  **All passed.**
- **Concurrent resumes / budget** — two simultaneous `/resume` calls
  with the budget used up both answer 200 and the limit becomes
  `used + 5` (10), not `used + 10`: `Budget.allow` sets
  `limit = used + more`, so the second grant does not add again. The
  pre-`switch` re-check in `_host_resume` (noted in 29B) therefore
  grants nothing extra. **All passed.**
- **Saved games: export, import, fork, continue, damaged, full disk** —
  export / import round-trips and sets `counted` False; a truncated
  export and a byte-flipped export are both refused with `SaveError`
  and insert nothing; a fork after an `append` carries thoughts
  re-stamped to `no: 1`, `counted` is False, the source is untouched,
  and forking at a non-snapshot event raises `SaveError`; a token-vault
  write whose `os.write` takes only 3 bytes at a time loops and
  completes, and a corrupt vault file reads as empty; an old-schema
  database (a `game_class` column, no hash columns) is migrated and
  still loads. **All passed.**

## Unproven suspicions (not findings)

- **`TokenVault._persist` has no guard against `os.write` returning 0.**
  The short-write loop spins forever if a write returns 0 for a
  non-empty buffer (probed with a mock: stopped only by an external
  interrupt). A regular-file `write(2)` returning 0 for a non-zero
  count is not a documented full-disk behaviour (a full disk gives
  `ENOSPC`, which is handled), so this was not asserted. A
  `if not written: raise OSError` guard would close it. Same as 29B.
- **`Scoreboard` loading accepts extra keys in a `stats` entry.** A
  hand-edited `{"rating": 9999}` key in a stats entry is spread over
  the real rating by `table()`. The writer never emits extra keys and
  the scoreboard file has no hash; the host is trusted locally. Same
  as 29B.
- **`Store.set_meta` does not re-check `meta_hash`.** A hand-edited
  meta (hash mismatch) is accepted and re-hashed by `set_meta`, so a
  later `load` passes. `CONTRACTS.md` lists re-checking for `load` /
  `import_` / `export` only, and in production `set_meta` runs only on
  games verified at load. Same as 29B.
- **`before_attack` benchmark after gaining a stronger land.** A token
  attack from a weak newly-captured land sets the benchmark once; a
  stronger land captured later in the same turn does not raise it.
  The fixing commit and `CONTRACTS.md` define the benchmark as the
  start of the turn / the first attack on a target that came within
  reach during the turn. Not asserted.
- **Historical fog events for a seat that dies later.** `clear_to` is
  frozen at emit time, so a seat knocked out afterwards still gets no
  rolls for a far fight that happened while it was alive, even though
  `views.view` then shows every board count. `events_for` takes no
  state, so it cannot know the seat died later. Same as 29A / 29B.
- **`Series` appends the result before rating it**, so a transient
  scoreboard failure permanently skips that game's rating. The module
  docstring states this trade-off explicitly (never count twice, may
  lose a scoreboard update). Same as 29B.
- **Two `Store` / `Scoreboard` / `ModelBook` instances on one file**
  each cache state and can lose each other's writes; the server uses
  one instance of each. Concurrent threads on one instance are locked
  and pass. Same as 29B.
- **A concurrent model removal between `_host_resume`'s
  `_refuse_without_model` check and `_rebuild_runner`'s resolve**
  would raise `RuleError` from `book.open` and leave the record
  stopped (recoverable via `/replace` + `/continue`), not a 409.
  Proving it needs a removal landing in a one-statement window; not
  asserted.

## Remarks (inner functions, values no production caller can pass)

- `plague.in_reach` and `pacts.sign`'s reachable check have no bounds
  checks on territory ids; `state.owned(seat)` and
  `state.world.neighbours` only produce valid ids for a real
  `GameState`, and offers are refused in PLACEMENT. Same as 29B.
- `plague._final_loss` / `next_loss` catch `OverflowError` for float
  growth; an int growth over a crafted round of `10**9` would build a
  huge int instead. Rounds only grow by one per real round, and a
  save is foreign data the host trusts; `settings.check` requires
  growth to be an int of at least 2. Not asserted.
- `estimate.decisions` accepts a bool in `measured["decisions"]`
  (`float(True) == 1.0`); `duration` rejects bools in seconds, and
  production `measured` comes from finished games, not from a player.
  Same as 29B.
- `Scoreboard.record` with a non-string `id` (e.g. a list) would fail
  at `json.dump` and roll back; production callers pass a string or
  None. `elo.update` with a bool `k` behaves as `k == 1`; no caller
  passes `k`.
- `plague.end_turn` called twice directly would double-count idle
  streak and plague losses; production calls it once per turn inside
  `Game._run_atomic`, which discards the working state on failure.

## Contract reading

- **Signed-turn rule, `-1`:** as in 29A / 29B — a pact from an older
  save keeps the whole-turn rule whenever `signed_turn != state.turn_no`;
  there is no load-time marker that could distinguish the first turn
  after a load, and for later turns the whole-turn reading is the
  correct one anyway. Decided, not a finding.
- **Reachable in the signing turn:** "before MOVE"
  (`Phase.REINFORCE` with `armies_due`, or `Phase.ATTACK` with free
  armies), per `CONTRACTS.md`'s `start_turn` note, not "was adjacent at
  some earlier moment of the turn". Signing after exhausting the only
  target-adjacent land records nothing.
- **Fork thoughts:** carried along and re-stamped to the boundary
  event `no: 1`, as `Store.fork`'s docstring states.
- **Concurrent resume budget:** `_new_limit` / `Budget.allow` sets an
  absolute limit of `used + more`, so a repeated grant is idempotent;
  the budget is not added twice.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test in
  `tests/test_attack_review_30b.py` checks the contract prefix,
  stripping `self` / `cls`).
