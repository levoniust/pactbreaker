# Attack review, round 22, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` — fog visibility (`_fog_clear_to` in engine.py), pact replacement
reusing the old deposit (`_freed` in pacts.py), the drawn-land overlap
check (maps.py), the scoreboard file and record (elo.py), tournaments
that now count on the scoreboard (series.py, tournament.py, `setup_of`
in server.py), `new_person` and the retry after a failed save
(runner.py), estimate.py, the memory of removed models in models.py
(`identity`, `_gone`) — and saved games: export, import, fork,
continue, damaged and cut-off files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`,
then `src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-21A.md` and `docs/ATTACK-REVIEW-21B.md` were read.
No `src/` file changed. The pre-signing joint-target credit from 20A is
known and waiting for the owner, and is not re-reported.

Method: throwaway probes under a 30 s hard limit (exact rational
geometry ground truth for `_overlaps`, a real `GameServer` on port 0
with a `PretendLLM`, real bot games with a store made to fail once,
two threads submitting the same action, hand-inserted SQLite rows),
then the committed suite `tests/test_attack_review_22b.py` (33 tests,
every one `@pytest.mark.timeout(30)`, slowest 0.5 s, port 0 only, no
live stream read, at most one test process at a time). A suspicion
became a finding only when a strict xfail test below proves it through
the real code; everything else asserts behaviour probed through the
real code and found sound. Two of my own first probes were wrong in
their setup (a fog seat that also owned the neighbour land, a stake
that still leaves one army behind) and were corrected before anything
was called a mistake.

## Suite result

`tests/test_attack_review_22b.py`: **31 passed, 2 xfailed (strict)**,
in about 0.7 s. With `--runxfail` both xfails fail on their assertion,
as they should (the restart test fails with 404 instead of 200). With
`test_attack_review_21b`, `test_models`, `test_elo`, `test_maps`,
`test_estimate` and `test_pace`: **177 passed, 2 xfailed**. With
`test_store`, `test_series`, `test_tournament`, `test_fog`,
`test_pacts`, `test_runner` and `test_restart`: **283 passed**.

## Findings

### 1. A game whose model was deleted cannot be reopened after a restart

- **Where:** `src/pactbreaker/server.py:1610-1611` (`_restore_pending`)
  and `src/pactbreaker/server.py:1352` (`_open_saved`), via
  `server.py:1197` (`_seat_spec`, line 1205) and `server.py:1435`
  (`_resolve_models`, which calls `book.open`). The 21B fix kept the
  rating key alive in `ModelBook._gone` (`models.py:210-224`):
  `identity()` survives `remove()`, an `add()`, and a restart, and
  `setup_of` (`server.py:2937`) now uses it. Nothing else uses the
  tombstone.
- **Example:** add a model at effort `medium`, start a game with it
  and a bot, pause, stop the server, `ModelBook.remove(mid)`, start a
  second server on the same data folder. `identity(mid)` still returns
  `("pretend-good", "medium")`, but `GET /api/games/ID` with the old
  host token answers **404** and admin `POST /api/games/ID/open`
  answers **400** ("model_id must name a model in the book").
- **Why it is wrong:** deleting a model is allowed while its game
  runs — the `ChatModel` is already resolved, so the game plays on —
  and the 21B fix's report claims the game keeps its rating "also
  after a restart". In fact the save is stranded: it cannot be resumed,
  its seat cannot be given to another model or bot (`/replace` needs an
  open record), and a finished game cannot be recorded. The tombstone
  was built to make removed models survivable; the restore path never
  consults it.
- **Severity:** medium. No armies, dice or secrets are affected, but a
  routine admin action (removing an unused model) plus any restart
  loses access to every saved game that used it, although the save
  itself is intact and its rating key is preserved. Only a re-add of
  the same model under a *new* id does not help either, because the
  saved seat still names the old id.
- **Suggested fix:** make restore treat a gone model as a deferred
  seat, like a cloud model without a budget: accept the seat spec when
  `book.identity(model_id)` knows the id (name and effort only, no
  key or address), register the runner paused with no model for that
  seat, and let the host `/replace` it; for a game that is already
  over, record it from the saved state using `setup_of`, which already
  reads the tombstone. Alternatively, refuse `DELETE /api/models/ID`
  while a saved, unfinished game names it. Do not put the key or URL
  back into the tombstone: `identity()` deliberately keeps only name
  and thinking level.
- **Test:** `test_finding_deleted_model_game_opens_after_restart`
  (strict xfail; fails with 404 on current code).

### 2. `MapBook._write_atomic` leaves its temp file when the write fails

- **Where:** `src/pactbreaker/maps.py:566-573`
  (`MapBook._write_atomic`).
- **Example:** patch `os.fsync` to raise `OSError` ("disk full") and
  call `MapBook.save(...)` on a valid map. The save raises, no map is
  stored in memory, but `<id>.json.tmp<hex>` is left in the maps
  folder.
- **Why it is wrong:** every other atomic writer in the subjects
  removes its temp file on failure — `ModelBook._save`
  (`models.py:400-404`), `Scoreboard._save` (`elo.py:188-192`),
  `PaceBook.add` (`estimate.py:81-84`), `TokenVault._persist`
  (`store.py:1173-1178`) and `Series._series_id` (`series.py:433-435`).
  A full disk at this write therefore accumulates one temp file per
  failed save, worsening the full disk, and the leftover is only
  ignored, not cleaned, by the next `MapBook` load (it does not end in
  `.json`).
- **Severity:** low. No map is corrupted and the previous file is
  untouched; the damage is stray files on a disk that is already full.
- **Suggested fix:** wrap the write in `try`/`except BaseException`,
  unlink the temp file on failure and re-raise, as `ModelBook._save`
  does.
- **Test:** `test_finding_mapbook_write_failure_leaves_tmp_file`
  (strict xfail; fails on the leftover temp file).

## What was tried, and what came out

- **Fog (`_fog_clear_to`, engine.py:62; `views.py`).** Re-probed the
  per-land branch with a scripted Black Death loss that empties the
  victim's only land: the (now eliminated) victim sees `loss` 2 and
  `territories [[0, 2]]`; a seat seeing neither land gets
  `territories: []` and `loss: null`. An attack on a land a seat only
  partly sees gets no `roll` and `null` numbers in `attack_started`.
  `placed` is per-land (neighbour sees it, hidden seat gets `null`).
  `emptied` in a plague event is not filtered, but it reveals nothing
  the public ownership change does not already show (an emptied land
  is owned by nobody on the board). Sound.
- **`_freed` (pacts.py:336).** Direct `sign`: a replacement re-stakes
  the same uncollected armies from the same territories and leaves
  exactly one reservation; replacing again pays each pact's sweetener
  once and keeps one reservation; a sweetener-only reuse is refused
  once the armies no longer leave one behind (only the stake is
  freed); an over-stake replacement is refused and leaves the old
  pact active and the board untouched; a different kind with the same
  partner may not reuse the reservation; after collection, a
  replacement uses the board armies and is refused when the collected
  stake left too few. Sound.
- **Drawn maps (maps.py).** `_overlaps` agrees, in both directions,
  with an exact rational-arithmetic ground truth (vertex-inside and
  edge-midpoint tests with `Fraction`, no tolerances) on 400 random
  star polygons, 2000 integer rectangles and 2000 integer triangles:
  no disagreement. `check_map` reports an overlap; `MapBook` skips a
  non-JSON file and an invalid JSON file at start, and its
  save/list/get/remove round-trip works. Apart from Finding 2, sound.
- **Scoreboard (elo.py).** `update` is zero-sum and identical setups
  in two seats do not move the rating; `record` counts every duel
  (`[[A, A], [B]]` gives A two wins, B two losses, one game each),
  dedupes by id, and uncounted games move nothing; a failed `_save`
  rolls memory back exactly and the game can be recorded again;
  a damaged file with a string counter is refused. Sound apart from
  the remarks below.
- **Tournaments counting (series.py, tournament.py, `setup_of`).**
  `setup_of` is stable after `book.remove` and after a new
  `ModelBook` reads the file, uses an explicit seat effort over the
  book effort, and keys bots, people and kind-less entrants as before.
  A `Series` counts each game once across a restart; a truncated last
  `results.jsonl` line is ignored, a corrupt middle line raises;
  all-failed `Tournaments` report `"error"`. Sound apart from
  Finding 1's restore half and the unproven state note below.
- **`new_person` and save-failure retry (runner.py).** `new_person`
  drops only that seat's deadlines (turn and reply), leaving other
  seats' alone; four threads submitting the same person action with
  the same number get exactly one `ok` and three `stale`, and the game
  advances once. A bot game whose store fails once on `placed`
  finishes event-for-event identical to a clean run, with no
  fallback. Sound.
- **Estimate (estimate.py).** `decisions` is ordered
  `low <= expected <= high` and grows with players, map size and
  fewer final-plague rounds; `duration` rejects string, bool and NaN
  seat seconds and bool `measured` seconds. `PaceBook` re-reads the
  file on `add`/`seconds`, so a second instance sees the first
  instance's adds, and bad-typed inputs are ignored. Sound.
- **Removed models (models.py).** `identity` after `remove` survives
  an intervening `add` and a restart, stores no key or address,
  handles an empty effort, refuses a double remove, and returns
  `None` (no crash) for non-string ids. A failed `remove` (patched
  `os.replace`) keeps the entry and its identity, and leaves no temp
  file. Sound — except that the tombstone is not consulted on
  restore (Finding 1).
- **Saved games (store.py, server fork/continue).** Export → import
  → append works, and the imported meta is never counted; fork at a
  snapshot event number (first and later) followed by an append on
  the fork works, the fork's events are just `dice_changed` and its
  `counted` is `False`. Import refuses a cut-off export, a tampered
  snapshot state and a non-list `thoughts`. Old-schema migration
  (null `meta_hash` / snapshot `hash`) still loads and exports. A
  two-`Store`-instance load concern from 21B is gone: `_verify` runs
  under `_one_view`, so `load` rebuilds from one consistent set of
  rows. Sound apart from the unproven notes below.

## Unproven suspicions (not findings)

- **Fork/import keep a stale `meta["recorded"] = True`.** Display
  only: `fork` sets `counted = False` and `_host_fork` registers the
  copy uncounted, and `import_` forces `counted = False`, so
  `_record_if_over` never scores either. Not asserted.
- **`Tournaments.state` reports `"done"` with some failed games**
  (one done, one failed in a probe). `done + failed >= total` with at
  least one finished game; `"done"` may mean "finished, no longer
  running", and `progress` lists the failures. No contract pins the
  state words. Not asserted.
- **`Store._verify` accepts a hand-inserted thought with a negative
  `no`** (it checks only `> len(events)`), while `add_thoughts` and
  `import_` refuse negatives; an export of such a save then refuses
  to import. Only reachable by editing the SQLite file directly, and
  the game itself still loads. Not asserted.
- **Server startup fails fast on a damaged data file** — a garbage
  `games.db`, `models.json` or `scoreboard.json` raises from the
  `Store`/`ModelBook`/`Scoreboard` constructor, so the server does
  not start at all. This is consistent across all three books and a
  kill cannot produce a non-SQLite file (writes are transactional);
  whether startup should degrade instead is a design call. Not
  asserted.
- **One-sided `shared_border` borders** (all named lands owned by
  one party) and **`Game.attacks` in REINFORCE** using pre-placement
  free armies: both left unproven in 21A and still unpinned by
  `CONTRACTS.md`. Not re-asserted.

## Remarks (inner functions, no production caller can pass these values)

- `decisions(..., measured={"decisions": "123"})` returns
  `(1.0, 2.0, 3.0)` and bool triples are accepted. `measured` has no
  caller in `src/`: `server.py:944` calls `duration(settings, timed)`
  without it (its own `measured` is a list of seat numbers for the
  response).
- `duration(..., [{"name": 42}])` gives `slowest: 42`; harmless
  display from the settings screen.
- `Scoreboard.record` with no `id` cannot dedupe, so the same game
  recorded twice counts twice; every production caller passes an
  `id`. `Scoreboard.record` with a non-dict `result` raises
  `AttributeError`, and `counted="false"` (a string) counts as
  counted; production callers pass dicts and bools. A hand-edited
  scoreboard file with float/negative counters or a `rating` key
  inside `stats` passes `_entries_ok` (and the extra key would win
  in `table()`'s `**stats` spread) — only a hand edit can produce
  it, as in 21B.
- `Runner.start()` after `stop()` on the same `Runner` keeps the old
  `_deadlines` and pause flags; `new_person(99)` and `new_person`
  on a bot seat are silent no-ops. The server's `continue` always
  builds a new `Runner` and calls `new_person` only with a validated
  person seat.
- `MapBook.save` checks only in-memory ids for a collision, and
  `remove` deletes the file before the memory entry; an id collision
  with a file another process wrote, or a crash between the two,
  is negligible / self-healing on restart.
- `PaceBook` keeps its in-memory data when `_read()` returns an
  empty dict (a hand-reset file), because of the `or self._data`
  fallback; no production caller resets the file.
- Concurrent `Game.act` calls on one `Game` are not locked; the
  runner holds `_cv` around every game touch in production (the
  concurrent-submit probe above goes through `Runner.submit` and is
  safe).

## Contract reading

The fog paragraph is read as in 21A/21B: `fog_clear_to(state,
territories)` lists the seats allowed to see *a set* of territories'
counts (all of them), and the engine passes `[from, to]` for attack
events — so a seat seeing only one of the two lands gets neither
number in `attack_started`/`roll`/`conquered`/`attack_ended`, even
though it may see that one land's count on the board. The per-land
`clear_to` lists apply to `placed`, `game_started`, `armies_left`,
`black_death` and `final_plague`. Every function named for this part
in `CONTRACTS.md` exists with the given signature; this round only
attacked them, and did not implement or change any of them. The
tombstone in `models.py` is read as keeping name and thinking level
only, so Finding 1 is asserted against the restore path (games must
be reopenable), not against any suggestion to keep keys in the book.

## What became of the findings

Open: both findings are strict xfails in
`tests/test_attack_review_22b.py` and will turn red the moment the
code is fixed, at which point the marks must come off. The 21B
finding (rating key splitting on model deletion) is fixed by the
`_gone` tombstone and is verified sound in this round; Finding 1 is
its remaining half, on the restore path.

## What became of the findings

Both fixed on 12-24. A saved game whose model was removed opens paused; going on is refused with `model_gone` until the seat has
been given to another model or a bot. A failed save of a map removes its half file.
