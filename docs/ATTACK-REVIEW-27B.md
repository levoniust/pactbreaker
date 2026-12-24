# Attack review, round 27, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`),
with the joint-target signing-turn rule first: in the turn a
joint-target pact is signed only attacks after the signing count
(`plague._since_signing` / `tried_target`, `model.signed_turn` /
`fail_since` / `took_since`, `pacts.sign`), and the target counts as
within reach in the signing turn while attacks are still possible
(`plague.in_reach`, `pacts.sign`). Decided, not a finding: a pact from
an older save (`signed_turn` -1) keeps the old rule for that one turn;
after a failed write of the token file memory keeps the new state.
Then fog visibility (`_fog_clear_to` in engine.py), pact replacement
reusing the old deposit (`_freed` in pacts.py), the drawn-land overlap
check (maps.py), the scoreboard file and record in elo.py, tournaments
that now count on the scoreboard (series.py, tournament.py, `setup_of`
in server.py), `new_person` and the retry after a failed save in
runner.py, estimate.py, the memory of removed models in models.py
(`identity`, `_gone`), shared borders with lands that changed hands
(`taken`, `border_lands`, `on_captured` in pacts.py), saved games
whose model was removed (`_model_gone`, `_refuse_without_model` in
server.py) — and saved games: export, import, fork, continue, damaged
and cut-off files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`, and the findings
of `docs/ATTACK-REVIEW-26A.md` / `26B.md` only. No `src/` file was
changed. Probes were throwaway scripts under a 30 s hard limit, then
the committed suite `tests/test_attack_review_27b.py`. A suspicion
became a finding only when a strict-xfail test proves it through the
real code; everything else asserts behaviour probed through the real
code and found sound. The one xfail was read once with `--runxfail`:
it fails on the named reason (`JSONDecodeError` from `json.loads` in
`set_meta`), not on a wrong move in the test. Five initial test
failures were all errors in my own test setups (a chance below the
needed threshold, a land that is in fact a neighbour, a missing `sea`
key, a placement that advances the turn, a PaceBook average), fixed
before any finding was claimed.

## Suite result

`tests/test_attack_review_27b.py`: **38 passed, 1 xfailed (strict)**
in about 1.1 s; slowest test 0.53 s. Every test is
`@pytest.mark.timeout(30)`, under 3 s, servers use port 0, no live
stream was read, at most one test process was run at a time.
Untouched suites `test_attack_review_26b`, `test_pacts`,
`test_plague`, `test_store`, `test_elo`, `test_series`,
`test_runner`, `test_estimate`, `test_models`, `test_fog`,
`test_tournament`, `test_maps`: **479 passed**.

## Finding

### 1. `Store.set_meta` raises `JSONDecodeError`, not `SaveError, on a damaged meta

- **Line:** `Store.set_meta` (`src/pactbreaker/store.py:700-720`), the
  `meta = json.loads(row[0])` at line 712. It is the only unguarded
  `json.loads` on stored data in the store: `_verify` (line 456),
  `meta()` and `list()` go through `_loads` and raise `SaveError`, and
  `set_meta` itself raises `SaveError` for a non-object meta.
- **Example:** `test_store_set_meta_on_damaged_meta_raises_save_error`
  (strict xfail, verified with `--runxfail`). A save is created, then
  its `meta` column is set to the text `not json` (as a damaged or
  hand-edited file would leave it). `store.set_meta(game_id,
  recorded=True)` raises `json.decoder.JSONDecodeError`, not
  `SaveError`. Callers that catch only `SaveError` —
  `_post_room_join` and `_host_free` in `server.py` — therefore fall
  through to a generic 500, and in `_post_room_join` the seat was
  already joined in memory before the call, so the issued token is
  not saved to the vault.
- **Severity:** low. A meta written by the store is always valid JSON
  (every write is one SQLite transaction), so in practice this needs
  a damaged or externally edited save file; `load` / `export` /
  `import_` already refuse such a save with `SaveError`. The
  inconsistency still leaks a raw decoder error where the store's own
  error type is promised.
- **Suggested fix:** parse the stored meta with `_loads(row[0],
  "meta")` (or wrap the `json.loads` and raise `SaveError("bad_meta",
  ...)`), as `meta()` / `list()` already do. Guarded by the strict
  xfail above.

## What was tried, per subject

- **Joint target, signing turn** — through a real `Game`: a capture
  before the signing leaves `took_since` False and `fail_since` 1.0
  and earns no `tried`; a replacement in the same turn resets both
  counters; signing in REINFORCE with `free_armies == 0` records
  `reachable` on `armies_due` alone, signing in MOVE records none.
  Directly: `fail_since` moves only for the pact's target, low-risk
  post-signing attacks accumulate, and a high-risk pre-signing attack
  does not count until `signed_turn` is set to -1 (the old-save rule,
  decided). A pact dict without the three new fields restores with
  defaults `-1 / 1.0 / False`. **All passed.**
- **Fog (`_fog_clear_to`)** — the loser of a captured land sees the
  `roll`s but `conquered.armies` is null; an outsider (seat 99) gets
  no rolls and null numbers; Black Death is filtered per land (the
  victim and a neighbour see their land, a far seat gets
  `territories == []` and `loss is None`); `_fog_clear_to` for
  `armies_left` adds the previous owner and dead seats, and
  `turn_started` goes only to the active seat plus dead / landless
  seats. The 26B fix (victim sees the stake taken on an uncollected
  break) stays fixed in the surrounding paths: `_collect`,
  `_pay_gifts` and `_settle_joint_target` all emit `armies_left`
  while the pact is still active. **All passed.**
- **`_freed`** — stake 4 -> 6 -> 7 reuses the deposit twice; a new
  sweetener is not freed and the old sweetener is paid at once
  (reserve moves, board drops); a stake for a different partner frees
  nothing; after collection the stake is off the board and frees
  nothing, and an over-use sign is refused with the pact list
  unchanged. **All passed.**
- **Border lands (`taken`, `border_lands`, `on_captured`)** —
  `on_captured` appends once; piling armies on a taken land does not
  break, piling on a still-counted land does; `_most_threatened`
  avoids the cap on a counted land and uses it once the land is
  taken. **All passed.**
- **Maps** — identical reversed polygons overlap, merely touching
  squares do not, a T-junction and a half-shifted square overlap; a
  far point is refused by `check_map` in well under 2 s; a
  `MapBook.save` with `os.replace` failing leaves no entry and no
  temp file. A separate 3,000-pair star-shaped random probe against
  dense point sampling found no `_overlaps` false negative. **All
  passed.**
- **Elo / Scoreboard** — `update` with the same setup in two seats
  changes nothing and leaves its input untouched, and points add to
  zero; a duplicate `id` is ignored in both orders; uncounted games
  are listed with `games == 0`; 8 concurrent `record` calls give 8
  whole log lines; damaged files (string rating, missing counters)
  are refused; a failed save rolls memory back and the retry works.
  **All passed.**
- **Series / tournament / `setup_of`** — `schedule` gives every
  entrant 12 seat appearances over 2 worlds x 2 variants, and ids
  stay unique with duplicate world seeds; a `Series` with a custom
  `setup_of` rates exactly once, also after a restart; a truncated
  last line of `results.jsonl` is replayed exactly once; a
  `Tournaments` entry is `done` after a restart and `continue`
  replays nothing; `GameServer.setup_of` returns the model's name
  and default effort via `identity` after removal. **All passed.**
- **Runner: `new_person`, save-failure retry** — `new_person` drops
  only that seat's deadlines, twice harmlessly, and a waiting person
  gets a fresh deadline (checked against a 0.4 s limit with a real
  wait); `submit` with a store failing once raises
  `RuleError("save_failed")`, leaves armies and event count
  untouched, and the same action succeeds on retry. **All passed.**
- **estimate.py** — `duration` refuses bool, string, infinite and
  NaN seconds (seat and measured); `decisions` grows with players;
  `PaceBook` key escaping separates `"a|b" / "c"` from
  `"a" / "b|c"`, a failed write is kept in memory and healed by the
  next working write, and 8 concurrent `add`s give the right
  average. **All passed.**
- **Models (`identity`, `_gone`)** — identity survives removal, a
  restart and a failed-save add (no phantom entry); removing twice
  raises `unknown_model`; unhashable / bool ids give `None`; an old
  file without `gone` loads, and a `gone` entry whose effort is not
  a string is filtered out. **All passed.**
- **Saved games whose model was removed** — after a stop and a
  server restart, an old host token restores the game paused,
  `continue` gives 409 `model_gone` until `/replace` gives the seat
  to a bot, then `continue` succeeds. **All passed.**
- **Saved games: export, import, fork, continue, damaged, full
  disk** — export / import round-trip, a second import gets a new
  id, cuts at 10, half and -10 bytes and an edited meta are refused
  and store nothing, missing `meta_hash` / snapshot hashes (older
  saves) are accepted; fork is uncounted, `dice_changed`-only and
  continues with its own dice; 8 concurrent `set_meta` calls merge
  and thoughts come back in event order. Full-disk failures were
  probed at `Scoreboard.record`, `ModelBook.add`, `MapBook.save`,
  `PaceBook.add`, `TokenVault` and the runner's store: only the
  token vault diverges, which is the decided behaviour (memory keeps
  the new state, the next working write heals the file). **All
  passed, except finding 1.**

## Unproven suspicions (not findings)

- **`Store.set_meta` does not re-check `meta_hash`.** A hand-edited
  meta (hash mismatch) is accepted and re-hashed by `set_meta`.
  `CONTRACTS.md` lists re-checking for `load` / `import_` /
  `export` only, and a game open in the server was verified at load,
  so this is not asserted. Finding 1 is only the exception type on
  unparseable meta.
- **`Scoreboard` loading accepts a hand-edited file whose `stats`
  entries carry extra keys** (e.g. a `rating` key that `table()`
  spreads over the real one); the writer never emits extra keys and
  the scoreboard file has no hash. Same as round 26B: not asserted.
- **`Series` appends the result before rating it**, so a transient
  scoreboard failure permanently skips that game's rating, and a
  duplicate append returns `done` without rating. The module
  docstring states this trade-off explicitly (never count twice, may
  lose a scoreboard update), so it is not asserted.
- **Two `Store` / `Scoreboard` / `ModelBook` instances on one file**
  each cache state and can lose each other's writes; the server
  uses one instance of each. Concurrent threads on one instance are
  locked and pass. Not asserted.
- **Victim's sweetener on an uncollected break / elimination** stays
  on the board instead of being paid; existing tests pin this and
  `CONTRACTS.md` describes only stakes on elimination. Not asserted.

## Remarks (inner functions, values no production caller can pass)

- `plague.in_reach` has no bounds checks on territory ids, unlike the
  code it replaced in `start_turn`; `state.owned(seat)` and
  `state.world.neighbours` only produce valid ids for a real
  `GameState`.
- `pacts.sign` records signing-turn reachability for
  `state.turn.seat` only; production talk always has the proposer
  (or the accepter, on a counter) as the active seat.
- `GameServer.setup_of({})` returns `"|person|"`; `_ranking` filters
  out-of-range seats before calling it.
- `TokenVault._persist`'s `while left` loop would spin if
  `os.write` returned 0 for a non-empty buffer; on a regular file a
  short write raises `ENOSPC` instead, so this is not provable
  through real code (as in rounds 25B and 26B).
- `Series._load_results` raises `ValueError` on a corrupt line that
  is not the last one; a crash mid-append only damages the last
  line, which is handled, and `Tournaments._worker` contains the
  error. Not asserted.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the old
  rule whenever `signed_turn != state.turn_no`; `-1` never equals a
  real `turn_no`. Read as decided, even though the code does this
  for the whole life of the pact, not only "for that one turn".
- **Reachable in the signing turn:** "attacks are still possible"
  (`Phase.REINFORCE` with `armies_due`, or `Phase.ATTACK` with free
  armies), not "was adjacent at some earlier moment of the turn" —
  signing in MOVE records nothing, and REINFORCE reach is on the
  strength of `armies_due` alone, the same over-approximation
  `start_turn` uses.
- **Presets / worlds:** server tests use `territories` / `regions`
  overridden to 12 / 3 on the small map, as in round 26.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test checks the contract
  prefix, stripping `self` / `cls`).

## What became of the findings

Real, and fixed on 12-24: `set_meta` reads the stored meta like the rest of the store and raises `SaveError`.
