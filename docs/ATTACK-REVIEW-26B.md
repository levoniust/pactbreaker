# Attack review, round 26, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`),
with the joint-target signing-turn rule first: in the turn a
joint-target pact is signed only attacks after the signing count
(`plague._since_signing` / `tried_target`, `model.signed_turn` /
`fail_since` / `took_since`, `pacts.sign`), and the target counts as
within reach in the signing turn while attacks are still possible
(`plague.in_reach`, `pacts.sign`). Decided, not a finding: a pact
from an older save (`signed_turn` -1) keeps the old rule for that
one turn. Then fog visibility (`_fog_clear_to` in engine.py), pact
replacement reusing the old deposit (`_freed` in pacts.py), the
drawn-land overlap check (maps.py), the scoreboard file and record
(elo.py), tournaments that now count on the scoreboard (series.py,
tournament.py, `setup_of` in server.py), `new_person` and the retry
after a failed save (runner.py), estimate.py, the memory of removed
models in models.py (`identity`, `_gone`), shared borders with lands
that changed hands (`taken`, `border_lands`, `on_captured` in
pacts.py), saved games whose model was removed (`_model_gone`,
`_refuse_without_model` in server.py) — and saved games: export,
import, fork, continue, damaged and cut-off files, a full disk at
every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`, and the
findings of `docs/ATTACK-REVIEW-25A.md` / `25B.md` only. No `src/`
file was changed. Probes were throwaway scripts under a 30 s hard
limit, then the committed suite `tests/test_attack_review_26b.py`.
A suspicion became a finding only when a strict-xfail test proves
it through the real code; everything else asserts behaviour probed
through the real code and found sound. Each xfail was read once
with `--runxfail` and fails for the reason named in the report.

## Suite result

`tests/test_attack_review_26b.py`: **36 passed, 3 xfailed (strict)**
in about 1.4 s; slowest test under 3 s. Every test is
`@pytest.mark.timeout(30)`, servers use port 0, no live stream was
read, at most one test process was run at a time. Together with
`test_attack_review_25a`, `25b`, `test_fog`, `test_pacts`,
`test_plague`, `test_store`, `test_elo`, `test_series` and
`test_runner`: **389 passed**.

## Findings

### 1. Fog: the victim of an uncollected break does not see the stake taken

- **Line:** `pacts._break_pact` (`src/pactbreaker/pacts.py:451-466`)
  sets `pact.status = "broken"` *before* calling `_take` /
  `_emit_armies_left`; `_fog_clear_to` in `src/pactbreaker/engine.py:62-77`
  computes `clear_to` from the state at emit time, so the victim is
  no longer a partner of the breaker and `_partners` (views.py)
  no longer shows the breaker's far lands.
- **Example:** `test_fog_victim_sees_stake_taken_on_ceasefire_break`
  and `test_fog_victim_sees_stake_taken_on_shared_border_break`
  (strict xfails, verified with `--runxfail`). Fog on, seat 0
  stakes 2 on territory 0, a land seat 1 (owner of 2, 3) does not
  touch. On the break the raw event is
  `armies_left {seat: 0, territories: [[0, 2]]}`, but
  `views.events_for(game.events, 1)` gives `territories: []` — while
  the attacker and a neighbouring third seat see `[[0, 2]]`.
  The same happens for a shared-border break at `on_turn_end`.
  `_settle_joint_target` (`pacts.py:533-541`) takes the breaker's
  stakes *before* setting the status, so a joint-target victim does
  see them: the two break paths disagree.
- **Severity:** low. No leak and no army is lost: the victim still
  receives the stake in `reserve` (visible only to them) and still
  sees the pact's stakes in `_pact_dict`. But the one event that
  says the armies left the board hides exactly that fact from the
  one seat it was taken *for*, and a fog view cannot be reconciled
  with the reserve increase.
- **Suggested fix:** in `_break_pact`, take the stake and sweetener
  and emit `armies_left` while the pact is still active (set
  `status` / `broken_by` / `pacts_broken` after the emit, as
  `_settle_joint_target` does), or pass the previous partners into
  `_fog_clear_to` the way the previous owner is already passed
  through `_make_emit`'s `owners` snapshot. Guarded by the two
  strict xfails above.

### 2. `TokenVault`: a failed persist leaves memory and file disagreeing

- **Line:** `TokenVault.set_game` / `remove_game` / `prune`
  (`src/pactbreaker/store.py:1120-1148`), and
  `_WatchVault.set_watch` / `remove_watch`
  (`src/pactbreaker/server.py:186-198`): they mutate `self._games`
  *before* calling `_persist`, and `_persist` returning `False`
  does not roll the mutation back (unlike `ModelBook.add` /
  `remove`, `Scoreboard.record`, `HabitBook` and `MapBook.save`,
  which save before changing memory).
- **Example:** `test_token_vault_failed_persist_rolls_memory_back`
  (strict xfail, verified with `--runxfail`). With
  `os.replace` patched to raise `OSError("full")`, `set_game`
  returns `False` but `vault.get("g1")` already shows the new
  hashes and a fresh `TokenVault` from the file still shows the
  old ones; a failed `remove_game` likewise drops the entry from
  memory only.
- **Severity:** low. The process keeps working (`_save_tokens` /
  `_save_watch` swallow the failure and log it), and a later
  successful persist rewrites the whole file from memory, healing
  it. The loss only shows after a restart in between: a new token
  issued by `/open` is lost and, worse, a token that was just
  revoked (re-issued host/seat tokens, an ended watch link) comes
  back from the file.
- **Suggested fix:** snapshot `self._games` before mutating and
  restore it when `_persist` returns `False`, in `TokenVault` and
  `_WatchVault` (both go through `_persist`); or pass the new
  mapping into `_persist` and commit it only on success. Guarded
  by the strict xfail above.

## What was tried, per subject

- **Joint target, signing turn** — pre-signing high risk plus
  post-signing low risk does not count (`fail_since` starts at
  1.0), post-signing risk accumulates, capture after the signing
  sets `took_since`, capture before does not, replacement in the
  signing turn resets the count, and a high-risk post-signing
  attack credits `tried`. Signing in REINFORCE before placing
  records `reachable` on the strength of `armies_due` alone
  (`free_armies(1) == 0`, due 3); signing in ATTACK records it,
  in MOVE it does not. `signed_turn` -1 keeps the old rule, and a
  pact dict without the three new fields restores `-1 / 1.0 /
  False`. **All passed.**
- **Fog (`_fog_clear_to`)** — loser sees the `roll` (no
  `position`) but not `conquered.armies` / `attack_ended` numbers;
  outsider (seat 99) gets nulls and no rolls; Black Death gives
  per-land `clear_to` (a seat touching the land sees it, a far
  seat gets `territories == []` and `loss is None`); a ceasefire
  partner sees a far placement. **All passed, except finding 1.**
- **`_freed`** — stake 4 → 6 → 9 reuses the deposit twice, 10 is
  refused and the active pact is untouched; a new sweetener is not
  freed and the old sweetener is paid at once; a different
  partner does not free; after collection the stake is off the
  board and frees nothing. **All passed.**
- **Border lands (`taken`, `border_lands`, `on_captured`)** —
  `on_captured` appends once, a recaptured and piled-up land no
  longer breaks, a still-counted land above `max_armies` does;
  through a real `Game`, seat 1 captures land 1, `taken == [1]`
  and piling 8 armies on it at `on_turn_end` does not break.
  **All passed.**
- **Maps** — identical reversed polygons overlap, merely touching
  squares do not, a T-junction and a half-shifted square overlap,
  far points are refused by `check_map`, stripped names collide.
  A separate 2,753-polygon concave star-shaped Monte-Carlo probe
  found no `_overlaps` false negative. **All passed.**
- **Elo / Scoreboard** — `update({}, [["A", "A"]])` stays at
  1500, input dict untouched, points add to zero; duplicate `id`
  ignored in both orders and counted flags; damaged files
  (string rating, missing stats counters) refused; 8 concurrent
  `record` calls produce 8 whole log lines. **All passed.**
- **Series / tournament / `setup_of`** — `schedule` rotates every
  entrant through every seat once per world; `_scoreboard_entry`
  uses the supplied `setup_of`; a real `Series` with a fake
  runner rates 3 games, a second run over the same folder
  (restart) rates none again, `counted=False` games are logged
  but move no rating; `GameServer.setup_of` returns the model's
  name and default effort via `identity` after removal, and the
  raw `model_id` for an unknown id. **All passed.**
- **Runner: `new_person`, save-failure retry** — `new_person`
  drops only that seat's deadlines, twice harmlessly; `submit`
  with a failing store raises `RuleError("save_failed")`, events,
  `armies_due` and dice position roll back, and the same action
  succeeds on retry; a bot thread with the first two appends
  failing recovers (offline retry) and finishes a round-limit
  game. **All passed.**
- **estimate.py** — `duration` refuses bool, string and infinite
  seconds (seat and measured); `decisions` grows with players;
  `PaceBook` key escaping separates `"a|b" / "c"` from
  `"a" / "b|c"`, a corrupt file reads empty, 6 concurrent `add`s
  give the right average, and a failed write is kept in memory
  and healed by the next successful add. **All passed.**
- **Models (`identity`, `_gone`)** — identity survives removal,
  a later add, a restart and a failed-save removal; removing
  twice raises `unknown_model`; unhashable / bool ids give
  `None`; an old file without `gone` loads and adds. **All
  passed.**
- **Saved games whose model was removed** — a running game still
  holds its model object, so `/resume` after removal succeeds;
  after `/stop`, `/continue` gives 409 `model_gone` until
  `/replace` to a bot, then succeeds. A fork with a removed
  model starts paused, `/resume` gives 409 `model_gone`, and
  `/replace` then allows resume. **All passed.**
- **Saved games: export, import, fork, continue, damaged,
  full disk** — export/import round-trip keeps `signed_turn`
  and forces `counted = False`, a second import gets a new id;
  cuts at 10, half and -10 bytes and a meta edit are refused and
  store nothing; fork is uncounted, `dice_changed`-only, fresh
  dice, continues with its own dice, and refuses a missing
  snapshot and a `ScriptedDice` game; 8 concurrent `set_meta`
  calls merge; thoughts come back in event order. Full-disk
  failures were probed at `ModelBook.add` / `remove`,
  `PaceBook.add`, `TokenVault.set_game` / `remove_game` and the
  runner's store — only the token vault diverges (finding 2).
  **All passed, except finding 2.**

## Unproven suspicions (not findings)

- **`TokenVault._persist` `os.write` returning 0.** The loop
  `while left: left = left[os.write(fd, left):]` would spin
  forever if `os.write` returned 0 for a non-empty buffer. On a
  regular file a short write raises `ENOSPC` instead, so this is
  not provable through real code (as in round 25B).
- **`armies_left` on a collected break and joint-target settles
  take before marking broken, so those victims do see it** —
  only the uncollected `_break_pact` path is finding 1; whether
  the victim's knowledge of the pact stakes in `_pact_dict`
  makes finding 1 a mere inconsistency rather than a loss of
  information is a judgement call, recorded as low severity.
- **A model removed before `_gone` existed** cannot be restored
  by `_models_of` / `_open_saved`: no name or effort survives in
  the save, so refusing is the only safe reading. Not claimed.
- **`_restore_pending` / `_rebuild_runner` resolving models
  without the `_refuse` check itself** — a model removed between
  the check and the rebuild leaves the game stopped with a clean
  refusal on the next `continue` (as noted in round 25B).
  Recoverable; not claimed.
- **`Series` appends the result before rating it**, so a
  transient scoreboard failure permanently skips that game's
  rating, while `Server._record_if_over` retries. The series
  docstring states this trade-off explicitly ("can lose a
  scoreboard update but can never count a game twice"), so it is
  behaviour described by the code's own contract, not claimed.

## Remarks (inner functions, values no caller in src/ can pass)

- `plague.in_reach` has no bounds checks on territory ids, unlike
  the code it replaced in `start_turn`; `state.owned(seat)` and
  `state.world.neighbours` only produce valid ids for a real
  `GameState`. Direct calls on a hand-built state with a longer
  `owner` list than `world.territories` would raise.
- `pacts.sign` records signing-turn reachability for
  `state.turn.seat` only; production talk always has the
  proposer (or the accepter, on a counter) as the active seat.
  A direct `pacts.sign` with a third party on turn records
  nothing for either party.
- `decisions(..., measured={"decisions": (True, 1, 2)})` accepts
  bools as 1.0; no `src/` caller passes `measured` with such
  values (the server passes `measured=None`).
- `Scoreboard` loading accepts a hand-edited file whose
  `stats` entries carry extra keys (e.g. a `rating` key that
  `table()` spreads over the real one); the writer never emits
  extra keys and production callers always pass an `id`.
- `Runner._commit` on a game double without `checkpoint` has no
  rollback on a failed save; real `Game` checkpoints state,
  events and dice. Test doubles only.
- `pacts.check_sources` with a zero-army source entry raises
  `invalid_sources` (`amount <= 0`) even when the total is 0;
  production offers use empty source lists for zero stakes.

## What became of the findings

Finding 1 was real and is fixed on 12-24: the stake is taken while the two are still partners, so the victim sees it in
the fog. Finding 2 is not changed, on purpose: memory keeps the new state, and the next write that works puts the file
right. Going back would bring a link to life again that somebody has just ended. The test now checks this.
