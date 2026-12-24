# Attack review, round 29, part B (newest changes, back end only)

Subjects: the last twelve commits touching `src/pactbreaker` outside
`web` (`git log -12 -- src/pactbreaker/*.py src/pactbreaker/llm`), newest
first: the mid-turn-reach fixes (`before_attack` / `record_reach` in
`plague.py`, `engine.py`), the signing-turn rule (`signed_turn` /
`fail_since` / `took_since`, `tried_target` / `_since_signing`), reachable
in the signing turn (`in_reach` / `pacts.sign`), `_fog_clear_to` in
`engine.py`, `_freed` in `pacts.py`, drawn-land overlap in `maps.py`, the
scoreboard file and record in `elo.py`, tournaments that now count on the
scoreboard (`series.py`, `tournament.py`, `setup_of` in `server.py`),
`new_person` and the retry after a failed save in `runner.py`,
`estimate.py`, the memory of removed models in `models.py` (`identity`,
`_gone`), shared borders with lands that changed hands (`taken`,
`border_lands`, `on_captured` in `pacts.py`), saved games whose model
was removed (`_model_gone`, `_refuse_without_model` in `server.py`) —
and saved games: export, import, fork, continue, damaged and cut-off
files, a full disk at every write.

Read first: `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`, and the findings of
`docs/ATTACK-REVIEW-28A.md` and `docs/ATTACK-REVIEW-28B.md` only. No
`src/` file was changed. Probes were throwaway scripts under a 30 s hard
limit, then the committed suite `tests/test_attack_review_29b.py`. No
strict-xfail test was needed: every probe below passed through the real
code, so no proven mistake was found this round.

Decided, not findings: a pact from an older save (`signed_turn` -1)
keeps the old rule for that one turn; after a failed write of the token
file memory keeps the new state.

## Suite result

`tests/test_attack_review_29b.py`: **20 passed** in about 0.1 s; every
test is `@pytest.mark.timeout(30)` and runs well under a second, uses
port 0 where a server is needed, and reads no live stream. Untouched
suites still pass: `test_attack_review_28a` / `test_attack_review_28b`,
`test_pacts`, `test_plague`, `test_fog`, `test_elo`, `test_estimate`,
`test_models`, `test_store`, `test_series`, `test_tournament`,
`test_maps`, `test_runner` (497 passed), and `test_server` /
`test_engine` (102 passed). Four initial failures in the new suite were
errors in my own test setups (a "far" seat that is in fact a neighbour,
a tie count that forgot the second A seat, a land that was not empty, and
an assertion that `end_attacks` returns events); all four were fixed
before any finding was claimed, and none of them was a finding.

## Findings

None. No proven mistake was found in this round. The round is not
asserted clean in the sense of gate A6 (two complete runs in a row),
but nothing here gives a player, a host, an AI model, a broken or
hostile model server, a crash or a restart a way to break a rule.

## What was tried, per subject

- **Joint target, signing turn / reach** — through a real `Game`:
  capturing *empty* land after signing leaves `took_since` False and
  `fail_since` at 1.0 (an attack on no defender is no attack on the
  target) and records no try; a pre-signing capture leaves both
  counters untouched. Capturing empty land *beside* the target after
  signing records `reachable` via `record_reach` in `_finish_attack`
  (the empty-land path), so ending the turn without attacking the
  target settles as a break at the deadline, not neutral. `plague._final_loss`
  at round 5000 with growth 1.5 hits the overflow guard and returns
  `10**9`, and `take_armies` caps at the armies actually held.
  **All passed.**
- **Fog (`_fog_clear_to`)** — a ceasefire stake collected at turn end:
  the owner and the ceasefire partner see the `armies_left` number, a
  neighbour seat sees it too, and an outsider (seat 99) gets an empty
  list. The per-land `owners` snapshot is taken before the plague loss
  is applied, so a victim still sees their own land in `black_death`
  (re-probed). **All passed.**
- **`_freed`** — stake 4 + sweetener 2 replaced by stake 6: the freed
  stake is reused, the old sweetener is paid to the partner at once,
  board + reserve still add up to the original 10, and asking for a new
  sweetener on top of the full stake is refused with the new pact and
  the board unchanged. **All passed.**
- **Border lands** — an empty-land capture of a named border land goes
  through `_attack_empty` -> `_finish_attack` -> `on_captured` and marks
  it `taken`; `border_lands` then omits it. **All passed.**
- **Maps** — a polygon point at `1e308` is refused by `check_map` in
  well under a second (the coordinate guard keeps it out of the
  neighbour search); touching squares are fine, identical reversed
  polygons overlap. **All passed.**
- **Elo / Scoreboard** — a ranking `[["A", "B"], ["A", "C"]]` counts
  every duel once for both sides and each A seat's own tie; a write
  with `os.replace` failing raises, leaves memory and file empty, and
  the same record succeeds on retry. **All passed.**
- **Series / tournament / `setup_of`** — a results file cut mid-line is
  truncated away on the next run, the cut game is replayed exactly
  once, and the scoreboard dedups it by series id + game id (games stay
  at 2). **All passed.**
- **Runner: `new_person`, save-failure retry** — `new_person` drops
  only that seat's deadline and the seat gets a fresh one; a store
  failing on its *second* append makes the second `submit` raise
  `RuleError("save_failed")` with phase and event count unchanged, and
  the same action succeeds on retry. **All passed.**
- **estimate.py** — `decisions` grows with map size; `PaceBook.add`
  ignores bool `questions`/`seconds` (the `_usable` guard). **All passed.**
- **Models (`identity`, `_gone`)** — re-adding the same model after
  removal gets a new id, the old identity (including an empty effort)
  survives, and a fresh `ModelBook` on the same file still knows it.
  **All passed.**
- **Saved games whose model was removed** — a gone *cloud* model is
  neither in `book.list()` nor `_is_cloud`, and both `_resolve_deferred`
  and `_resolve_models(..., saved=True)` leave it model-less instead of
  opening it, while a fresh (unsaved) resolve refuses it with
  `unknown_model`. **All passed.**
- **Saved games: export, import, fork, continue, damaged, full disk** —
  a fork after an `append` carries thoughts re-stamped to `no: 1`,
  `counted` is False, and the source is untouched; a token-vault write
  whose `os.write` takes only 3 bytes at a time loops and completes,
  leaving a valid file. **All passed.**

## Unproven suspicions (not findings)

- **`TokenVault._persist` has no guard against `os.write` returning 0.**
  The short-write loop `while left: left = left[os.write(fd, left):]`
  spins forever if a write returns 0 for a non-empty buffer (probed
  with a mock: hundreds of thousands of calls in 3 s, stopped only by an
  external interrupt, which `TimeoutError` then swallowed as an
  `OSError`). A regular-file `write(2)` returning 0 for a non-zero count
  is not a documented full-disk behaviour (a full disk gives `ENOSPC`,
  which is handled), so this was not asserted. A `if not written: raise
  OSError` guard would close it.
- **`Scoreboard` loading accepts extra keys in a `stats` entry.** A
  hand-edited `{"rating": 9999}` key in a stats entry is spread over the
  real rating by `table()` (probed). The writer never emits extra keys
  and the scoreboard file has no hash; the host is trusted locally.
  Same as rounds 27B and 28B.
- **`Store.set_meta` does not re-check `meta_hash`.** A hand-edited
  meta (hash mismatch) is accepted and re-hashed by `set_meta`, so a
  later `load` passes (probed). `CONTRACTS.md` lists re-checking for
  `load` / `import_` / `export` only, and in production `set_meta` runs
  only on games verified at load. Same as rounds 27B and 28B.
- **`_host_resume` re-checks the budget need before taking
  `record.switch`**, unlike `_host_continue`, which re-checks inside it.
  Two concurrent resumes could both add `cloud_requests` before either
  rebuilds; not proved through the real HTTP code, and the host may
  grant themselves a larger budget in one request anyway. Same as 28B.
- **`before_attack` benchmark after gaining a stronger land.** A token
  attack from a weak newly-captured land sets the benchmark once; a
  stronger land captured later in the same turn does not raise it. The
  fixing commit and `PLAN.md` define the benchmark as "just before the
  first attack on it" / start of turn. Same reading as 28B, not asserted.
- **`Series` appends the result before rating it**, so a transient
  scoreboard failure permanently skips that game's rating. The module
  docstring states this trade-off explicitly (never count twice, may
  lose a scoreboard update). Same as 28B.
- **Two `Store` / `Scoreboard` / `ModelBook` instances on one file**
  each cache state and can lose each other's writes; the server uses
  one instance of each. Concurrent threads on one instance are locked
  and pass. Same as 28B.

## Remarks (inner functions, values no production caller can pass)

- `estimate.decisions` accepts a bool in `measured["decisions"]`
  (`float(True) == 1.0`); `duration` rejects bools in seconds, and
  production `measured` comes from finished games, not from a player.
  Same as 28B.
- `pacts.check_sources` with `partner` equal to `seat` would free that
  seat's own stakes; production callers pass the other party.
- `plague.in_reach` / `pacts.sign`'s reachable check have no bounds
  checks on territory ids; `state.owned(seat)` and
  `state.world.neighbours` only produce valid ids for a real
  `GameState`, and offers are refused in PLACEMENT. Same as 28B.
- `engine._restore_dice` swallows a second failure with `pass`. Both
  dice types in production are plain objects whose `__dict__` is
  restorable, and the snapshot was deep-copied successfully at
  `checkpoint()` time, so the fallback path is not reachable through
  the real `Game`.

## Contract reading

- **Signed-turn rule, `-1`:** as in 28B — a pact from an older save
  keeps the whole-turn rule whenever `signed_turn != state.turn_no`;
  there is no load-time marker that could distinguish the first turn
  after a load, and for later turns the whole-turn reading is the
  correct one anyway.
- **Reachable in the signing turn:** "attacks are still possible"
  (`Phase.REINFORCE` with `armies_due`, or `Phase.ATTACK` with free
  armies), not "was adjacent at some earlier moment of the turn".
  Capturing a land beside the target later in the same turn also
  records reach (HEAD fix, re-probed via the empty-land path).
- **Fork thoughts:** carried along and re-stamped to the boundary
  event `no: 1`, as `Store.fork`'s docstring states.
- Every function named for this part in `CONTRACTS.md` exists with the
  given signature (the signature test in `test_attack_review_27b`
  checks the contract prefix, stripping `self` / `cls`).
