# Attack review, round 25, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`),
with the new joint-target rule first: in the turn a joint-target pact
is signed, only attacks after the signing count
(`plague._since_signing` / `tried_target`, `model.signed_turn` /
`fail_since` / `took_since`, `pacts.sign`). Decided, not a finding:
a pact from an older save (`signed_turn` -1) keeps the old rule for
that one turn. Then fog visibility (`_fog_clear_to` in engine.py),
pact replacement reusing the old deposit (`_freed` in pacts.py), the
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
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`.
`docs/ATTACK-REVIEW-24A.md` / `24B.md` were not present in this
bundle, so nothing was read from them. No `src/` file was changed.

Method: throwaway probes under a 30 s hard limit (real `Game` /
`pacts.sign` / `plague.record_attack` / `Store` / `Scoreboard` /
`Series` / `Runner`, a real `GameServer` on port 0 with a
`PretendLLM`, 3,000 random convex polygons against Monte-Carlo
sampling for `_overlaps`, monkeypatched `os.replace` for full-disk
writes), then the committed suite
`tests/test_attack_review_25b.py`. A suspicion became a finding
only when a strict-xfail test proves it through the real code;
everything else asserts behaviour probed through the real code and
found sound. Two first probes had wrong setups (placing on the
first owned land instead of the attacking one, and a first fork
attempt at a non-snapshot event) and were corrected before anything
was called a mistake.

## Suite result

`tests/test_attack_review_25b.py`: **27 passed, 1 xfailed (strict)**,
in about 1.3 s; slowest test 0.53 s. Every test is
`@pytest.mark.timeout(30)`, servers use port 0, no live stream is
read, at most one test process was run at a time. Together with
`tests/test_attack_review_23b.py` and `tests/test_restart.py`:
70 passed, 1 xfailed.

## Finding

### 1. Forking a game whose model was removed answers 400 `unknown_model` instead of a paused copy

- **Line:** `src/pactbreaker/server.py:2037` (`_host_fork` calls
  `self._resolve_models(seats, budget)` with the default
  `saved=False`), against `server.py:1454-1465` (`_resolve_models`
  only leaves a removed model's seat model-less when `saved=True`)
  and `server.py:1531` / `1552` (`_register` uses `saved=True` for
  restored and opened saves, exactly so a removed model opens paused
  and `/resume` / `/continue` then answer 409 `model_gone`).
- **Example:** create an LLM-vs-bot game, pause it, delete the model
  from the book, then `POST /api/games/ID/fork` with a snapshot
  `event_no`. Current answer: `400 {"error": {"code":
  "unknown_model", ...}}`. The same game opened with `POST .../open`
  starts paused and `continue` gives a clean 409 `model_gone` until
  `/replace` — the copy should behave the same.
- **Seriousness:** low. Nothing is stored (resolution happens before
  `store.fork`), nothing crashes, and the host can `/replace` the
  seat in the original first. It is an inconsistency in the
  saved-games-with-a-removed-model family, not data loss or a leak.
- **Suggested fix:** resolve the fork with `saved=True`
  (`_resolve_models(seats, budget, saved=True)`), so the copy starts
  paused with a model-less seat and `/resume` / `/continue` refuse
  with 409 `model_gone` until `/replace` gives the seat to another
  model or a bot. Guarded by the strict xfail
  `test_fork_after_a_model_is_removed_starts_paused`.

## What was tried, per subject

### New rule: joint target, only attacks after the signing count

- High-risk attack before the signing, low-risk after (combined
  risk above `effort_share * best_by_target`, since-signing risk
  below): `tried_target` is False while `real_try` is True. Sound.
- Two low/high-risk attacks after the signing accumulate in
  `fail_since`: second attack tips it over. Sound.
- Capture before the signing, then signing, then `end_turn`:
  `tried == []`. Attack after signing only (capture): credited.
  Replacement of the same kind in the same turn resets the count:
  an attack before the replacement does not count for the new pact.
  Sound.
- Old save: `signed_turn` set to -1 after signing, pre-signing
  risk plus a low post-signing attack credits via `real_try`
  (old rule). Sound, as decided. `GameState.from_dict` of a pact
  dict without `signed_turn` / `fail_since` / `took_since` restores
  the defaults `-1 / 1.0 / False`. Sound.
- `_finish_attack` elimination credit: an attack that takes the
  target's last land after the signing marks `tried` before
  `on_eliminated` settles the pact with `allow_breaks=False`.
  Sound (already covered by round 20A tests).

### Fog (`_fog_clear_to`, engine.py / views.py)

- Conquest in fog: the defender who lost a land sees the `roll`
  (attack/defend dice, no `position`) but `conquered.armies` and
  the `attack_ended` numbers are null; the attacker sees all.
  Matches `docs/CONTRACTS.md` § Events. Sound.
- Black Death: per-land `clear_to` — the victim and seats touching
  the land see the loss, others get `territories == []` and
  `loss is None`. Final Plague: seats see only lands in their
  `clear_to`; the `losses` dict nulls other seats. Sound.
- `game_started` / `placed` per-land redaction, `turn_started`
  only the active seat, outsider (`seat=99`) sees numbers nulled
  and no rolls. Sound.

### `_freed` (pacts.py)

- Replacement stake 6 reusing freed stake 4 (armies 10) passes;
  stake 10 is refused and the old pact, its stakes and the
  reservation are untouched. A new sweetener is not freed: stake 6
  passes after paying the old sweetener of 2 (partner reserve +2,
  armies 8); stake 9 is refused because the old sweetener is
  still due. Different kind / different partner does not free.
  Collected pacts free nothing (and reserve nothing). Sound.

### Border lands (`taken`, `border_lands`, `on_captured`)

- `on_captured` appends once, `border_lands` excludes it, a
  recaptured land piled above `max_armies` no longer breaks;
  a still-counted land above `max_armies` at `on_turn_end` breaks.
  Non-shared-border and ended pacts ignore captures. Sound.
- `on_turn_end` collects uncollected pacts even for a non-party
  seat: not reachable as a bug through `Game`, since talk (and
  hence signing) is only allowed in REINFORCE/ATTACK/MOVE and the
  signing turn ends through `_end_turn_sequence`. Noted, not a
  finding.

### Drawn-map overlap (maps.py)

- 3,000 random convex polygons: no case where a Monte-Carlo
  sample lay strictly inside both polygons while `_overlaps`
  returned False. Identical-reversed polygons overlap; merely
  touching squares do not; a far polygon point is refused by
  `check_map` instead of starting a long neighbour search. Sound.

### Scoreboard and record (elo.py)

- `update({}, [["A", "A"]])` leaves A at 1500.0; duplicate
  `id` is ignored even with the ranking reversed; damaged
  files (string rating, missing stats key, counted entry without
  `after`, `Infinity`, boolean games) are refused; 8 concurrent
  `record` calls produce 8 whole log lines. Sound.

### Series / tournament / `setup_of`

- `schedule` rotates every entrant through every seat once per
  world; `_scoreboard_entry` uses the supplied `setup_of` for the
  ranking keys. Sound. `_series_id` raising on a damaged
  non-empty file only skips the rating of that game (no double
  count). Sound.

### Runner: `new_person`, save-failure retry

- `new_person` drops turn and reply deadlines of that seat only.
- `submit` with a failing store raises `RuleError("save_failed")`,
  events and dice position are rolled back, and the same action
  succeeds on retry. A bot thread with the first two appends
  failing recovers (offline retry) and finishes the game. Sound.

### estimate.py / PaceBook

- `decisions` grows with players; `duration` refuses boolean and
  string `seconds` (seat and `measured`). PaceBook key escaping
  separates `"a|b" / "c"` from `"a" / "b|c"`; a corrupt pace file
  reads as empty. Sound.

### Models (`identity`, `_gone`)

- Removing a model keeps `identity()` after `add`, after a
  restart, and after a failed-save removal (`os.replace` raising
  keeps the model in memory and file). Old files without `gone`
  load; damaged `gone` entries are filtered. Sound.

### Saved games whose model was removed

- Restore after a restart opens paused; `continue` gives 409
  `model_gone`. A running game that still holds its model object
  resumes normally after the model leaves the book. Sound, except
  for fork (Finding 1).

### Saved games: export, import, fork, continue, damaged, full disk

- Export/import round-trip preserves `signed_turn` /
  `fail_since`, forces `counted = False`; truncated and
  meta-edited exports are refused. Fork at a snapshot is
  uncounted with only a `dice_changed` event and fresh dice;
  fork of a ScriptedDice game is refused. Concurrent `set_meta`
  merges all keys. Full-disk `os.replace` failures in
  `ModelBook.remove` / `add` keep memory and file unchanged.
  Sound.

## Unproven suspicions (not findings)

- `TokenVault._persist` (`store.py:1161-1163`) loops on
  `os.write` while `left` is non-empty; an `os.write` that
  returned 0 would loop forever. On a regular file a short write
  raises `ENOSPC` rather than returning 0, so this was not
  provable through real code and is not claimed.
- `resume` on a stopped game returns 200 with
  `state: "stopped"` instead of restarting or refusing.
  `continue` is the documented way back after a stop
  (`docs/CONTRACTS.md`, runner), so this is noted, not called
  a mistake.
- `_rebuild_runner` resolves models without the `_refuse` check
  itself; a model removed between the check and the rebuild
  leaves the game stopped with a clean refusal on the next
  `continue`. Recoverable; not claimed.

## Remarks (inner functions, values no caller in src/ can pass)

- `Runner.submit` with a non-int seat raises `TypeError` instead
  of `RuleError`; the only caller, `server._act`, takes the seat
  from the token (always an int). `Runner.new_person(True)` would
  drop seat 1's deadlines (`True == 1`); the only caller passes
  `_int`-validated seats.
- `Scoreboard.record(None)` raises `AttributeError`;
  `decisions(..., measured="123")` unpacks the string as a triple;
  `Scoreboard.record` accepts an unhashable `id`. All callers in
  `src/` pass dicts, triples and string ids.
- `estimate.decisions` / `duration` have no `src/` caller passing
  `measured`; the server passes `measured=None`.

## What became of the findings

Real, and fixed on 12-24: a copy of a game whose model was removed opens paused, like the saved game itself. Two older
tests expected the refusal and were changed.
