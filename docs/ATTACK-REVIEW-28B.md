# Attack review, round 28, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`), newest
first: the `before_attack` fix for a target reached during the turn, the
signing-turn rule (`signed_turn` / `fail_since` / `took_since`,
`plague.tried_target` / `_since_signing`), reachable in the signing turn
(`plague.in_reach`, `pacts.sign`), `_fog_clear_to` in `engine.py`,
`_freed` in `pacts.py`, drawn-land overlap in `maps.py`, the scoreboard
file and record in `elo.py`, tournaments that now count on the
scoreboard (`series.py`, `tournament.py`, `setup_of` in `server.py`),
`new_person` and the retry after a failed save in `runner.py`,
`estimate.py`, the memory of removed models in `models.py` (`identity`,
`_gone`), shared borders with lands that changed hands (`taken`,
`border_lands`, `on_captured` in `pacts.py`), saved games whose model
was removed (`_model_gone`, `_refuse_without_model` in `server.py`) —
and saved games: export, import, fork, continue, damaged and cut-off
files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`,
then `src/pactbreaker/model.py`, and the findings of
`docs/ATTACK-REVIEW-27A.md` / `27B.md` only. No `src/` file was changed.
Probes were throwaway scripts under a 30 s hard limit, then the committed
suite `tests/test_attack_review_28b.py`. A suspicion became a finding
only when a strict-xfail test proves it through the real code; none did.

Decided, not findings: a pact from an older save (`signed_turn` -1)
keeps the old rule for that one turn; after a failed write of the token
file memory keeps the new state.

## Suite result

`tests/test_attack_review_28b.py`: **33 passed** in about 0.7 s; slowest
test well under a second. Every test is `@pytest.mark.timeout(30)`,
servers use port 0, no live stream was read, at most one test process
was run at a time. Initial failures were three errors in my own test
setups (too few scripted rolls, a wrong chance bound, and mocking
`os.replace` around an `add` as well as a `remove`), fixed before any
finding was claimed. Untouched suites `test_attack_review_27a` /
`test_attack_review_27b` still pass (92 passed).

## Findings

None. No proven mistake was found in this round; the round is not
asserted clean in the sense of gate A6 (two complete runs in a row),
but nothing here gives a player, a host, an AI model, a broken or
hostile model server, a crash or a restart a way to break a rule.

## What was tried, per subject

- **Joint target, signing turn** — through a real `Game`: a pre-signing
  capture leaves `fail_since == 1.0` / `took_since is False`, a
  replacement in the same turn resets both counters, and only
  post-signing risk counts. A `signed_turn == -1` pact falls through to
  the whole-turn rule (decided). Directly: `record_attack` moves
  `fail_since` only for the pact's target. **All passed.**
- **`before_attack` (newest fix)** — capturing a land adjacent to the
  target sets `best_by_target` before the first attack on it, so a
  genuine post-signing risk counts (`tried == [0]`), while a token
  attack on a target reached during the turn does not. It does not
  overwrite a non-zero start-of-turn benchmark, and a dice-exhaustion
  rollback restores `best_by_target` and the dice. **All passed.**
  Reading: the benchmark is the one "just before the first attack on
  it", as the fixing commit states; a stronger land captured later in
  the same turn does not raise it. That is the same first-attack /
  start-of-turn reading as `PLAN.md`'s best-chance definition, so a
  later-stronger-land token was not asserted as a finding (see
  Unproven suspicions).
- **Reachable in the signing turn** — signing in ATTACK records the
  active seat; signing in MOVE records none; signing in REINFORCE is
  on `armies_due` alone when free armies are 0 (covered by the signing
  tests above and by 27A). **All passed.**
- **Fog (`_fog_clear_to`)** — the loser of a captured land sees the
  `roll`s but `conquered.armies` is null; an outsider (seat 99) gets
  no rolls and null numbers; `final_plague` is filtered per land (a far
  seat gets `territories == []` and every loss null, a neighbouring
  seat only its own land); `turn_started` numbers go to the active
  seat (plus dead / landless seats). **All passed.**
- **`_freed`** — stake 4 -> 6 -> 7 reuses the deposit twice; after
  collection the stake frees nothing; a sweetener is not freed and an
  over-use sign is refused with the old pact unchanged; a different
  partner frees nothing. **All passed.**
- **Border lands** — `on_captured` appends once (twice harmless);
  piling on a taken land does not break, piling on a still-counted land
  does. **All passed.**
- **Maps** — identical reversed polygons overlap, merely touching
  squares do not, a half-shifted square overlaps; a far point is
  refused by `check_map` in well under 2 s; a `MapBook.save` with
  `os.replace` failing leaves no entry and no temp file. A separate
  random-polygon probe against dense point sampling found no
  `_overlaps` false negative (one apparent false positive turned out
  to be a real 0.014-wide sliver, confirmed with a winding-number
  check). **All passed.**
- **Elo / Scoreboard** — `update` is zero-sum and leaves its input
  untouched; same-setup duels change nothing; a setup present in both
  groups counts every duel once for both (A: 1 win, 1 loss, 2 ties
  against B/C); a duplicate `id` is ignored; uncounted games are
  listed with `games == 0`; 8 concurrent `record` calls give 8 whole
  log lines; a damaged file is refused. **All passed.**
- **Series / tournament / `setup_of`** — `schedule` rotates every
  entrant through every seat and keeps ids unique with duplicate
  world seeds; a `Series` with a custom `setup_of` rates exactly once,
  also after a restart; a `Tournaments` entry is `done` after a
  restart and `continue` replays nothing; `GameServer.setup_of`
  returns the model's name and default effort via `identity` after
  removal, and an explicit seat effort wins over the default.
  **All passed.**
- **Runner: `new_person`, save-failure retry** — `new_person` drops
  only that seat's deadlines, twice harmlessly, and a waiting person
  gets a fresh deadline (checked against a 0.4 s limit with a real
  wait); `submit` with a store failing once raises
  `RuleError("save_failed")`, leaves armies and event count
  untouched, and the same action succeeds on retry. **All passed.**
- **estimate.py** — `duration` refuses bool, string, infinite and NaN
  seconds (seat and measured); `decisions` grows with players;
  `PaceBook` key escaping separates `"a|b" / "c"` from
  `"a" / "b|c"`, 8 concurrent `add`s give the right average, a failed
  write is kept in memory and healed by the next working write.
  **All passed.**
- **Models (`identity`, `_gone`)** — identity survives removal, a
  restart and a failed-save remove (no phantom entry); removing twice
  raises `unknown_model`; unhashable / bool ids give `None`.
  **All passed.**
- **Saved games whose model was removed** — after a stop and a
  restart, an old host token restores the game paused, `continue`
  gives 409 `model_gone` until `/replace` gives the seat to a bot,
  then `continue` succeeds. **All passed.**
- **Saved games: export, import, fork, continue, damaged, full
  disk** — export / import round-trip, a second import gets a new id,
  cuts at 10, half and -10 bytes and an edited meta are refused;
  hashes removed (older saves) are accepted; fork is uncounted,
  `dice_changed`-only, at snapshot boundaries only, and refused for
  scripted dice; 8 concurrent `set_meta` calls merge and thoughts
  come back in event order; `set_meta` on damaged meta now raises
  `SaveError` (the 27B finding, fixed in the newest commit);
  full-disk failures were probed at `MapBook.save`, `ModelBook`,
  `PaceBook` and the runner's store, with the token-vault behaviour
  left as decided. **All passed.**

## Unproven suspicions (not findings)

- **`before_attack` benchmark after gaining a stronger land.** A
  token attack from a weak newly-captured land sets the benchmark
  once; a stronger land captured later in the same turn does not
  raise it, so a later token attack is judged against the first
  attack's benchmark. The fixing commit and the 27A report define
  the benchmark as "just before the first attack on it", and
  `PLAN.md` defines the best chance at the start of the turn, so this
  reading was followed; the opposite reading was not asserted.
- **`Store.set_meta` does not re-check `meta_hash`.** A hand-edited
  meta (hash mismatch) is accepted and re-hashed by `set_meta`.
  `CONTRACTS.md` lists re-checking for `load` / `import_` / `export`
  only, and a game open in the server was verified at load, so this
  is not asserted (as in 27B).
- **`Scoreboard` loading accepts extra keys in a `stats` entry** (e.g.
  a `rating` key that `table()` spreads over the real one); the
  writer never emits extra keys and the scoreboard file has no hash.
  Same as 27B: not asserted.
- **`Series` appends the result before rating it**, so a transient
  scoreboard failure permanently skips that game's rating. The
  module docstring states this trade-off explicitly (never count
  twice, may lose a scoreboard update), so it is not asserted.
- **Two `Store` / `Scoreboard` / `ModelBook` instances on one file**
  each cache state and can lose each other's writes; the server
  uses one instance of each. Concurrent threads on one instance are
  locked and pass. Not asserted.
- **Victim's sweetener on an uncollected break / elimination** stays
  on the board instead of being paid; existing tests pin this and
  `CONTRACTS.md` describes only stakes on elimination. Not asserted.

## Remarks (inner functions, values no production caller can pass)

- `plague.in_reach` and `pacts.sign`'s reachable check have no bounds
  checks on territory ids, unlike the code they replaced;
  `state.owned(seat)` and `state.world.neighbours` only produce valid
  ids for a real `GameState`, and offers are refused in PLACEMENT, so
  the reachable check never runs there through `Game`.
- `pacts.check_sources` with `partner` equal to `seat` would free
  that seat's own stakes; production callers pass the other party.
- `estimate.decisions` accepts a bool in `measured["decisions"]`
  (`float(True) == 1.0`); `duration` rejects bools in seconds, and
  production `measured` comes from finished games, not from a player.
- `Store.create` / `append` number events from 1 / `stored + 1`
  regardless of the `no` field inside the passed event dicts; the
  runner only passes events from `Game.act`, which numbers them.
- `GameServer._host_resume` re-checks the budget need before taking
  `record.switch`, unlike `_host_continue` which re-checks inside it;
  the window is only the body read between the check and
  `_new_limit`, and no double budget was provable through the real
  HTTP code, so it is not asserted.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the old
  rule whenever `signed_turn != state.turn_no`; `-1` never equals a
  real `turn_no`. Read as decided, even though the code does this for
  the whole life of the pact, not only "for that one turn": there is
  no load-time marker that could distinguish the first turn after a
  load, and for later turns the whole-turn reading is the correct
  one anyway.
- **Reachable in the signing turn:** "attacks are still possible"
  (`Phase.REINFORCE` with `armies_due`, or `Phase.ATTACK` with free
  armies), not "was adjacent at some earlier moment of the turn" —
  signing in MOVE records nothing, and REINFORCE reach is on the
  strength of `armies_due` alone, the same over-approximation
  `start_turn` uses.
- **Presets / worlds:** server tests use `territories` / `regions`
  overridden to 12 / 3 on the small map, as in round 26.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test in `test_attack_review_27b`
  checks the contract prefix, stripping `self` / `cls`), including
  the new `plague.before_attack` and `plague.in_reach`.
