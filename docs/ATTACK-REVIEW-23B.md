# Attack review, round 23, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`):
fog visibility (`_fog_clear_to` in engine.py), pact replacement
reusing the old deposit (`_freed` in pacts.py), the drawn-land overlap
check (maps.py), the scoreboard file and record (elo.py), tournaments
that now count on the scoreboard (series.py, tournament.py, `setup_of`
in server.py), `new_person` and the retry after a failed save
(runner.py), estimate.py, the memory of removed models in models.py
(`identity`, `_gone`), shared borders with lands that changed hands
(`taken`, `border_lands`, `on_captured` in pacts.py), saved games
whose model was removed (`_model_gone`, `_refuse_without_model` in
server.py) — and saved games: export, import, fork, continue, damaged
and cut-off files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the
findings of `docs/ATTACK-REVIEW-22A.md` and `docs/ATTACK-REVIEW-22B.md`
were read. No `src/` file was changed. The pre-signing joint-target
credit from 20A is known and waiting for the owner, and is not
re-reported.

Method: throwaway probes under a 30 s hard limit (real `Game` /
`pacts.sign` / `Store` / `Scoreboard` / `Series`, a real `GameServer`
on port 0 with a `PretendLLM`, exact rational-arithmetic ground
truth for `_overlaps`, monkeypatched `os.write` / `fsync` /
`os.replace` for full-disk writes), then the committed suite
`tests/test_attack_review_23b.py`. A suspicion became a finding only
when a strict xfail test proves it through the real code; everything
else asserts behaviour probed through the real code and found sound.
Two of my first probes were wrong in their setup (a defender with
6 armies on the target, and a 3-army defender needing two rolls) and
were corrected before anything was called a mistake.

## Suite result

`tests/test_attack_review_23b.py`: **25 passed, 2 xfailed (strict)**,
in about 0.7 s; every test is `@pytest.mark.timeout(30)`, under a
second, port 0 only, no live stream read, at most one test process
was run at a time. Both xfails fail on their intended assertion under
`--runxfail`. Alongside, the untouched suites
`test_attack_review_22a`, `test_attack_review_22b`, `test_pacts`,
`test_fog`, `test_store`, `test_maps`, `test_elo`, `test_series`
still pass: **402 passed, 2 xfailed** in 10.7 s.

## Findings

### 1. `TokenVault._persist` ignores a short `os.write` and replaces the good vault with a half-written file

- **Where:** `src/pactbreaker/store.py:1159-1166`
  (`TokenVault._persist`).
- **Example:** `set_game("g1", …)` succeeds. Then the first
  `os.write` writes only 3 bytes (simulating a full disk: a regular
  file `write()` may return a short count instead of raising) and
  returns 3. `set_game("g2", …)` returns `True`, but
  `game-tokens.json` now contains exactly `{"g` — the previous,
  valid file has been replaced by a half-written one, and a fresh
  `TokenVault` loads no entries at all. The same code backs the
  watch-token vault (`server.py:156`).
- **Why it is wrong:** the class docstring promises the file is
  written to a temporary file and renamed, "so a crash leaves the
  previous or the next file, never a half-written one". Every other
  atomic writer in the subjects goes through a buffered file
  (`handle.write` / `json.dump` inside a `with`, which flushes and
  raises on close); `TokenVault` is the only raw `os.write`, and its
  return value is discarded, so a short write is silently treated as
  a full write and `os.replace` publishes the truncation. On a full
  disk this loses every host and seat token hash after a restart,
  even though the admin `/open` path can still recover a game.
- **Severity:** medium-low. No game data, dice or secrets are
  affected (only SHA-256 token hashes), and admin recovery exists,
  but the write is meant to be safe and a full disk turns it into a
  loss of all restored-game access at once.
- **Suggested fix:** loop on `os.write` until all bytes are written
  (or use `os.fdopen` with a buffered write, like the other
  writers); on a short write that then raises `OSError`, unlink the
  temp file and return `False`, as the code already does for other
  `OSError`s.
- **Test:** `test_tokenvault_short_write_does_not_replace_good_file`
  (strict xfail; the first `os.write` is short, later calls are
  normal, so a looping fix passes).

### 2. `check_map` runs the unbounded neighbour grid search on a map whose coordinate it already knows is outside the map

- **Where:** `src/pactbreaker/maps.py:433-453` (`check_map`),
  `src/pactbreaker/maps.py:156-203` (`border_neighbours`),
  `_check_number` at `maps.py:291-303`.
- **Example:** a valid 6-land map except one polygon point at
  `x = 20000`. `check_map` reports "outside the map (0 to 1000)",
  but still builds the `border_neighbours` grid, one cell per
  4 units of segment length. Measured: `x = 2·10⁶` takes about
  1.3 s; `x = 1·10⁹` needs about 2.5·10⁸ grid cells (minutes and
  hundreds of MB). `POST /api/maps` calls `check_map` before
  refusing (`server.py:1155`), so one request with a huge
  coordinate hangs a handler thread and can exhaust memory.
  Non-finite points do not do this: they set `bad` and skip the
  stage. Out-of-range / huge points do not.
- **Why it is wrong:** the overlap / connectivity stage is guarded
  only by `if polygons and all(polygons)`. `_check_number` appends a
  problem for a coordinate outside 0..1000 or over `MAX_NUM` but
  does not mark the polygon bad, so the points are kept and the
  stage runs. The grid in `border_neighbours` is unbounded by any
  coordinate limit, so a rejected map costs unbounded work.
- **Severity:** medium. Any client that can reach `POST /api/maps`
  (admin) can hang the server with one small JSON body; no game
  state is affected, but the request never returns a clean 400.
- **Suggested fix:** mark a polygon bad when a coordinate is
  outside 0..1000 or over `MAX_NUM` (as for non-finite values), or
  skip the overlap / connectivity stage when any problem has been
  found for a polygon; alternatively, cap the number of grid cells
  per segment in `border_neighbours`. Either makes the xfail test
  pass.
- **Test:** `test_check_map_does_not_search_neighbours_for_out_of_range_coordinate`
  (strict xfail; a spy on `border_neighbours` proves the stage runs
  on an out-of-range map, deterministically and without hanging).

## What was tried, and what came out

- **The round-22 fixes, re-audited.**
  - `taken` / `border_lands` / `on_captured` (`pacts.py:561-571`,
    `engine.py:558-561`): capture by the attacker (armies 5 in,
    over the cap of 2), capture of an emptied land, and capture by a
    third party all mark `taken`, and the pact stays `active` at
    turn end; `taken` survives `Game.to_dict` / `from_dict`; an old
    save whose `Pact` has no `taken` field loads with `taken == []`.
    `on_captured` is called from `_finish_attack`, which both the
    dice attack and `_attack_empty` use; plague emptying has no
    observable difference, because any return to ownership goes
    through a capture that marks it. All sound.
  - Fallback caps (`engine.py:290-304`): two `shared_border` pacts
    capping the same land at 2 and 5, fallback with 1 due places on
    the safe land and both pacts stay active.
  - `views._pact_dict` (`views.py:141-142`): `taken` is shown to
    both parties and hidden with the rest of a secret pact from a
    third seat.
  - `_model_gone` / `_refuse_without_model` (`server.py:1441-1452`):
    with a real server and a `PretendLLM`, deleting the model
    before a restart leaves the game opening paused (200), and
    `/resume` and `/continue` answer 409 `model_gone`; after
    `/replace` to a bot, `/resume` answers 200. A running game's
    already-resolved model is still usable (resume 200 in a probe).
    `_register` / `_restore_pending` / `_open_saved` all resolve
    saved games with `saved=True` or `_resolve_deferred`, and
    `_rebuild_runner` is only reached after the refuse check. All
    sound, apart from the unproven fork note below.
- **`_fog_clear_to` (`engine.py:62-77`).** Defender with another
  land still owns: sees 2 rolls, gets `armies` / `lost` / `killed`
  as `null` on `conquered` / `attack_ended`; a third seat seeing
  only one land gets no rolls and `null` numbers; own rolls carry
  no `position`. Secret `shared_border` pact and its `taken` stay
  hidden from a third seat. All sound.
- **`_freed` (`pacts.py:336-343`).** Replacement re-stakes the same
  uncollected armies, pays the old sweetener once, keeps one
  reservation, and a second replacement pays nothing further; an
  over-stake replacement and a different-kind reuse are refused
  with the old pact active and the board untouched. All sound.
- **Drawn maps (`maps.py`).** `_overlaps` agrees with an exact
  rational-arithmetic ground truth on 3000 random star polygons
  (both directions), plus thin overlaps down to ε = 0.001, identical
  polygons, shared-edge neighbours and point touches. `MapBook`
  save with `os.fsync` raising leaves no temp file and no in-memory
  entry. Apart from Finding 2, sound.
- **Scoreboard (`elo.py`).** 12 concurrent `record` calls land
  exactly 12 games; duplicate ids count once; a failed `_save`
  rolls memory back exactly, leaves no temp file, and the game can
  be recorded again; a damaged file with a string counter is
  refused; `update` skips same-setup duels and is zero-sum; `setup_key`
  escaping keeps `"a|b"` / `"x\y"` distinct. All sound.
- **Tournaments counting (`series.py`, `tournament.py`, `setup_of`).**
  `Series` over a restart skips finished games; a truncated last
  `results.jsonl` line is ignored and replayed once, a corrupt
  middle line raises. `schedule` puts each entrant in each seat
  once per world. `setup_of` is stable after `book.remove` (via
  `identity`), uses an explicit seat effort over the book effort,
  and keys tournament entrants with no `kind`. All sound.
- **`new_person` and save-failure retry (`runner.py`).**
  `new_person` drops only that seat's deadlines; a bot game whose
  store fails once on `placed` finishes event-for-event identical
  to a clean run, with no fallback; a person's `submit` on a failed
  save answers `RuleError("save_failed")`, leaves the event count
  unchanged, and the same action then succeeds. All sound.
- **Estimate (`estimate.py`).** `decisions` is ordered
  `low <= expected <= high` and grows with players; `duration`
  rejects string, bool, NaN and negative seat seconds. `PaceBook`
  keys escape `%` and `|` (no collisions), and a second instance
  sees the first instance's adds. All sound.
- **Removed models (`models.py`).** `identity` after `remove`
  survives an intervening `add` and a restart, stores no key or
  URL, handles an empty effort, refuses a double remove, and
  returns `None` for non-string ids; a failed `remove`
  (patched `os.replace`) keeps the entry and leaves no temp file.
  All sound.
- **Saved games (`store.py`, server fork / continue).** Export →
  import → append works, imported meta is never counted; fork at
  snapshot event numbers followed by an append on the fork works,
  the fork has exactly one `dice_changed` event and `counted` is
  `False`; import refuses cut-off exports, a tampered snapshot
  state and a tampered meta; a hash-stripped (old-schema) export
  still imports; appending a wrong tail is refused; a second
  `Store` instance loads the same events. `continue` after a stop
  rebuilds from the last saved state. Apart from Finding 1
  (token vaults) and the unproven notes below, sound.

## Unproven suspicions (not findings)

- **Fork with a removed model still answers 400 `unknown_model`.**
  Probed: after the model is deleted (running or after a restart),
  `/fork` answers 400 and stores nothing, while `/open` /
  restore answer paused and `/resume` / `/continue` answer 409
  `model_gone`. `tests/test_server_review.py`
  (`test_fork_with_a_forgotten_model_stores_nothing`) pins this
  refusal, and `_host_fork` resolves models before storing, so it
  is treated as deliberate, not asserted. If the owner wants fork
  to defer like restore, it needs `_resolve_models(..., saved=True)`
  in `_host_fork`.
- **Fork and import keep a stale `meta["recorded"] = True`.** Display
  only: `fork` sets `counted = False` and the server registers the
  copy uncounted, and `import_` forces `counted = False`, so
  `_record_if_over` never scores either. Not asserted.
- **`Scoreboard._save`, `HabitBook._save` and `PaceBook` do not
  `fsync` before `os.replace`.** A process kill still leaves the
  previous file intact (atomic rename), and the pace book is
  explicitly best-effort; only a power loss could lose a just-
  replaced file. Not asserted.
- **`Store._verify` accepts a hand-inserted thought with a
  negative `no`** (it checks only `> len(events)`), while
  `add_thoughts` and `import_` refuse negatives; an export of such
  a save then refuses to import. Only reachable by editing the
  SQLite file directly. Not asserted.
- **Plague emptying does not call `on_captured`.** No observable
  difference, as argued above: any later ownership of the land
  comes through a capture that marks `taken`. Not asserted.
- **One-sided `shared_border` borders, and `Game.attacks` in
  REINFORCE using pre-placement free armies**, left unpinned in
  21A / 22A and still unpinned by `CONTRACTS.md`. Not re-asserted.

## Remarks (inner functions, no production caller can pass these values)

- `Scoreboard.record` with no `id` cannot dedupe, and `table()`
  spreads `**stats` after `rating`, so a hand-edited file with a
  `rating` key inside `stats` would win; production callers always
  pass an `id` and the writer never emits extra keys.
- `decisions(..., measured={"decisions": "123"})` and bool triples
  are accepted / rejected only partly; `measured` has no caller in
  `src/` that passes such values.
- `TokenVault._persist` changes in-memory state before persisting
  and returns `False` on failure without rolling memory back: the
  current process keeps working and the loss only shows after a
  restart, which is unavoidable on a full disk (and is not Finding
  1, which is the short-write replace).
- `Runner.start()` after `stop()` keeps old pause flags / deadlines
  in some paths; the server's `continue` builds a new `Runner`.
- `check_map` also runs the overlap stage when other, cheap
  problems (duplicate names, missing regions) exist; only
  out-of-range coordinates make that stage unbounded.

## Contract reading

- The `taken` rule is read as permanent: once a named land changes
  hands, it no longer counts, even if it changes back.
- Fork refusing a removed model is read as pinned by the existing
  test, not as a contract requirement either way.
- `CONTRACTS.md` says every function named for this part exists
  with the given signature; this round only attacked them, and did
  not implement or change any of them.

## What became of the findings

Open: Findings 1 and 2 are strict xfails in
`tests/test_attack_review_23b.py` and will turn red the moment the
code is fixed, at which point the marks must come off.

## What became of the findings

Both were real and are fixed on 12-24: the token file is written in a loop until every byte is on the disk, and a land
with a point outside the map is refused before the search for neighbours starts. The two tests are normal tests now.
