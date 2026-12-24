# Attack review, round 21, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` — fog visibility (`_fog_clear_to` in engine.py), pact replacement
reusing the old deposit (`_freed` in pacts.py), the drawn-land overlap
check (maps.py), the scoreboard file and record (elo.py), tournaments
that now count on the scoreboard (series.py, tournament.py, `setup_of`
in server.py), `new_person` and the retry after a failed save
(runner.py), estimate.py — and saved games: export, import, fork,
continue, damaged and cut-off files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`,
then `src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-20A.md` and `docs/ATTACK-REVIEW-20B.md` were read.
No `src/` file changed.

Method: throwaway probes under a 30 s hard limit, then the committed
suite in `tests/test_attack_review_21b.py` (24 tests, every one
`@pytest.mark.timeout(30)`, slowest well under 1 s, port 0 only, no live
stream read). A suspicion became a finding only when a strict xfail
test below proves it through the real code; everything else asserts
behaviour probed through the real code and found sound. The
pre-signing joint-target credit (20A finding 1) is known and waiting
for the owner, and the living defender's `conquered` numbers (20B
finding 1) were ruled by the owner to be the board rule, not a fault;
neither is re-reported.

## Suite result

`tests/test_attack_review_21b.py`: **23 passed, 1 xfailed (strict)**.
With `--runxfail` the one xfail fails on its assertion, as it should.

## Findings

### 1. Deleting a model mid-game splits its rating

- **Where:** `src/pactbreaker/server.py:2936-2949` (`GameServer.setup_of`),
  with `_effort` at `server.py:2865-2869`. The book id is translated
  back to the model name and the book effort only while the entry
  exists in `ModelBook`; the seat spec stored with the game
  (`server.py:1207-1211`) holds only `model_id`, so the translation
  cannot be recovered once the entry is gone.
- **Example:** add a model named `my-model` at effort `medium`;
  `setup_of({"kind": "llm", "model_id": mid}) == "my-model|medium|"`.
  `book.remove(mid)` (the `DELETE /api/models/ID` call, which has no
  guard against running games, and a game already resolved its
  `ChatModel` at creation, so it plays on) and the same call returns
  `"<mid>||"` — a second rating entry for the same setup, with no
  games, wins or history under the first key.
- **Why it is wrong:** one rating entry per setup is the whole point
  of `setup_of` ("One rating entry per setup, in games and in
  tournaments: the same model at another level or personality is a
  new key"), and `PLAN.md` section 2 rates "the same model at *xhigh*
  and at *low*" as two entries — by model, not by book id. Deleting
  the book entry changes the identity of games already in progress.
  The same loss hits `_record_habits` (same `_setup_key`) and series
  scoring, which routes through `setup_of`.
- **Severity:** low. Statistics only: no armies, dice, secrets or
  game flow are affected, and the game finishes normally. The
  affected setup's rating history is split across two keys.
- **Suggested fix:** snapshot the model name and the resolved effort
  into the seat spec at creation (`_seat_spec` / `_tournament_seat`),
  or keep a tombstone in `ModelBook` for removed ids, so `setup_of`
  never has to look the name up at rating time.
- **Test:** `test_finding_setup_of_changes_when_model_is_deleted`
  (strict xfail; fails with `"<mid>||"` on current code).

## What was tried, and what came out

- **Fog (`_fog_clear_to`, engine.py; `views.py`).** Re-probed the
  per-land branch with a scripted Black Death loss: the victim, still
  owning other land, sees the loss; a seat seeing neither land gets
  `territories: []` and `loss: null`. `placed` is per-land: a
  neighbour sees the number, a seat seeing neither land gets `null`.
  `armies_left` after a secret ceasefire: every seat in this setup
  saw both lands (neighbours), and the numbers matched the board.
  `attack_started` / `roll` / `conquered` / `attack_ended` use
  `fog_clear_to` over the pair `[from, to]`: a seat seeing only the
  target on the board gets `null` for both numbers — intersection
  semantics over the set, not per-land (see Contract reading). The
  20A/20B fog cases (last-land defender, third seat, living
  defender's `conquered`) hold. No new fault.
- **`_freed` (pacts.py).** Through talk: offer → accept signs, then a
  replacement offer → accept re-stakes the same uncollected armies
  from the same territories; the old pact ends and the reservation
  stays single. Direct `sign`: an over-stake replacement is refused
  and leaves the old pact active and the board untouched; a new kind
  with the same partner cannot reuse the old reservation; replacing
  twice with stake and sweetener on one territory pays the old
  sweetener once and keeps one reservation. Sound.
- **Drawn maps (maps.py).** `_overlaps` agrees, in both directions,
  on identical reversed polygons, shared full and partial edges,
  point touches, a strip inside another land, and a chord sharing a
  border; a 300-case random star-polygon probe against a 0.25-grid
  ground truth found no disagreement. `check_map` reports an
  overlap in a six-land map; `MapBook` skips a non-JSON file and a
  JSON file that is not a valid map at start. Sound.
- **Scoreboard (elo.py).** Duel counting of the 20B fix holds
  (`[[A, A], [B]]` then `[[A], [A, B]]`); a damaged file with a
  string `games` is refused; a `_save` failure rolls memory back
  exactly and the game can be recorded again. Two instances on one
  file and a few damaged-file shapes that `table()` still renders
  (float/negative counters, a `rating` key inside `stats`) are
  remarks/unproven below, not findings. Sound apart from Finding 1's
  `setup_of` half.
- **Tournaments counting (series.py, tournament.py, `setup_of`).**
  `setup_of` keys a seat with no effort at the model's book effort
  and a bot entrant as `bot:<name>||`; a `Series` with a fake runner
  counts each game once and a second run over the same folder
  re-counts nothing (result file + scoreboard id). The one
  scoreboard fault is Finding 1. A scoreboard write that fails
  leaves the result in `results.jsonl` and is never retried on a
  later run — the module docstring states this trade-off
  explicitly ("can lose a scoreboard update but can never count a
  game twice"), so it is not asserted. `Tournaments.state` reporting
  `"done"` with some failed games is unproven (no contract pins the
  state words).
- **`new_person` and save-failure retry (runner.py).** `new_person`
  drops only that seat's deadlines (turn and reply), leaving other
  seats' alone. A bot game whose store fails once on `placed`
  finishes event-for-event identical to a clean run, with no
  fallback; the 17B/20B LLM and person save-failure cases still
  pass. Sound.
- **Estimate (estimate.py).** `duration` rejects string and bool
  seat seconds and string/bool `measured` seconds (20B regression);
  `decisions` is ordered `low <= expected <= high` and grows with
  players, map size and messages. `PaceBook` re-reads the file in
  `seconds`, so a second instance sees the first instance's adds.
  The `measured["decisions"]` coercion is API-only (no caller in
  `src/` passes `measured`); remark below. Sound.
- **Saved games (store.py, server fork/continue).** Create, append
  (including after `load`), export → import → append, and fork at
  snapshot event numbers (first and later, partial) followed by an
  append on the fork all work; the fork's events are just
  `dice_changed` and its `counted` is `False`. Import refuses a
  cut-off export, a tampered snapshot state (hash mismatch) and a
  non-list `thoughts`. A fork at a non-snapshot event number raises
  `SaveError("no_snapshot")`, which the server answers as a clean
  400. Fork of a scripted-dice game refuses with `SaveError` (no
  fresh dice of that kind) — test-only dice, not a production path.
  Old-schema migration (dropping `meta_hash` / snapshot `hash`) was
  re-run and still loads. Sound.

## Unproven suspicions (not findings)

- **Two `Store` instances on one file mixing a `load`.** `load` runs
  `_verify` under a read transaction but re-queries the snapshots
  and events afterwards, outside it. Two instances appending at the
  same moment could in principle yield a state newer than its
  event list. A 200-load probe against a second instance appending
  saw no inconsistency; the server uses one `Store`. Not asserted.
- **`Store._verify` accepts a negative thought `no`** inserted by
  hand into the SQLite file (it checks only `> len(events)`), while
  `add_thoughts` and `import_` refuse negatives; an export of such
  a save then refuses to import. Only reachable by editing the
  database directly. Not asserted.
- **Fork/import keep a stale `meta["recorded"] = True`.** Display
  only: `fork` sets `counted = False` in meta and `_host_fork` /
  `_open_saved` register it uncounted, so `_record_if_over` never
  scores it. Not asserted.
- **A series with some failed games reports state `"done"`.**
  `done + failed >= total` with at least one finished game; `"done"`
  may mean "finished, no longer running". Failures are listed in
  `progress`. Not asserted.
- **Scoreboard files with float or negative counters, or a `rating`
  key inside a `stats` entry**, pass `_entries_ok` and are rendered
  by `table()`. Only a hand-edited file can produce them; `record`
  only ever writes ints. Not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `decisions(..., measured={"decisions": "123"})` returns
  `(1.0, 2.0, 3.0)` and bool triples are accepted: `measured` is a
  public-API parameter with no caller in `src/` (`server.py` calls
  `duration` with no `measured`).
- `duration(..., [{"name": 42}])` gives `slowest: 42`; harmless
  display, and the settings screen is the only caller.
- `Runner.start()` after `stop()` on the same `Runner` keeps the
  old `_deadlines`; the server's `continue` always builds a new
  `Runner` via `_rebuild_runner`, so this path is API-only.
  `new_person(99)` and `new_person` on a bot seat are silent
  no-ops; the server calls it only with a validated person seat.
- `Game`/`Store` helpers accept `True` as event number 1
  (`True == 1`) and normalise it on insert; harmless.
- `Scoreboard.record` with no `id` cannot dedupe, so the same game
  recorded twice counts twice. Every production caller passes an
  `id`. `Store.load` on a full/read-only disk raises raw
  `sqlite3.OperationalError`, not `SaveError`; the `Runner`
  converts it to `SaveFailed`, as the contract promises.

## Contract reading

The fog paragraph is read as in 20A/20B: `fog_clear_to(state,
territories)` lists the seats allowed to see *a set* of territories'
counts (all of them), and the engine passes `[from, to]` for attack
events — so a seat seeing only one of the two lands gets neither
number in `attack_started`/`roll`/`conquered`/`attack_ended`, even
though it may see that one land's count on the board. The
per-land `clear_to` lists apply to `placed`, `game_started`,
`armies_left`, `black_death` and `final_plague`, whose numbers are
listed per land. Every function named for this part in
`CONTRACTS.md` exists with the given signature; this round only
attacked them, and did not implement or change any of them. Where
the contracts are silent (series `"done"` with failures, the
scoreboard key after a model is deleted) the reading above is
stated and, for the key, asserted as Finding 1 because
`setup_of`'s own docstring pins one key per setup.

## What became of the findings

Open: Finding 1 is a strict xfail in
`tests/test_attack_review_21b.py` and will turn red the moment the
code is fixed, at which point the mark must come off.

## What became of the finding

Fixed on 12-24: the model book keeps the name and the thinking level of a removed model (no key, no address), so games
that still run, also after a restart, are counted for the same setup.
