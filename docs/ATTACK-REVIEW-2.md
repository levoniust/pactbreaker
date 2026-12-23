# ATTACK-REVIEW-2 — second attack round: the seams *between* the parts

Scope: only the joints between parts. Each single part was already read twice
(`docs/ATTACK-REVIEW.md`, `tests/test_hunt.py`, the `*REVIEW.md` files), so this round
attacks the seven seams the brief lists, through the real code only — no fakes, no mocks
in the engine paths, nothing in `src/` changed.

## Method

1. **Differential sweep** (`save/load transparency`): for each `(seats, settings)` combo
   and seed, the game is played **twice with identical bot choices** — once straight
   through, once saving to a real `Store` mid-game and continuing from a second `Store`
   + `load`. The two full event-type sequences must be identical. `simulate.check_invariants`
   plus structural invariants run after every act. 16 combos × 8 seeds × 2 runs = 256
   runs, **0 failures**.
2. **A custom bot that stakes and sweetens every pact kind** (`ceasefire` with
   stakes+sweetener, `shared_border` with `max_armies`+`borders`, `joint_target` with a
   third seat as target, and a partner-attacking `_choose_attack`). The built-in `BOTS`
   only ever offer an empty `ceasefire`, so the stake/sweetener/joint paths are otherwise
   never exercised. Coverage over 60 games: `{ceasefire: 203, joint_target: 12,
   shared_border: 5}` signed; earlier run `{signed: 72, signed_staked: 16,
   signed_sweet: 16, broken: 61}`.
3. **Hand-built conservation scenarios** with exact totals (`board + reserves + escrow
   of collected active stakes + current due`) for the reserve/escrow paths the random
   sweep cannot pin precisely.
4. **Map-size sweep** over `worldgen.generate` (12 and 60 territories × seats 2/4/6 ×
   `final_plague_round` 1/2/5).

## Findings

**No proven engine mistake was found this round.** Every seam below was exercised through
the real code and held. Nothing is padded to fill the report.

### Seam 1 — a player eliminated while talk / offer / pact is open
- *Talk*: `Turn.open` is per-turn (a fresh `Turn` in `engine._start_turn`), and
  `engine._fallback` raises `RuleError("open_talk", ...)` rather than ending the turn
  while another seat's talk is open; an eliminated seat's open talk is silenced. A
  dangling open talk across turns is impossible by construction. **Clean.**
- *Pact*: `pacts.on_eliminated` voids the seat's active pacts, returns a collected
  partner's stake, and settles joint-target pacts aimed at the seat. Hand-built:
  survivor's stake returned from escrow, eliminated party's stake lost, sweetener stays
  with the dead recipient; total conserved (33→33). **Clean.**

### Seam 2 — knocked-out partner + stake + sweetener in the same step as plague / Final Plague
- `victory.eliminate_many` calls `pacts.on_eliminated` for every dead seat and
  `on_last_two` at two survivors. Hand-built conservation: collected-break 48→48,
  replace 48→48, joint-settle (one tried) 48→48, joint-settle (neither tried) sink =
  both stakes (as designed), plague-elimination 33→33. Sweep with
  `final_plague_round` 1/2/5 plus the staking bot: `check_invariants` clean. **Clean.**

### Seam 3 — three ways to win reached simultaneously by several players
- `victory.check_end` picks exactly one winner (winner rank 1; dead-unranked players take
  the next free slots; ranks unique) and emits `game_over` once (a repeat call is a
  no-op). Hand-built domination + round-limit + last-standing all true at once: one
  winner, ranks `[1, 2, 3]` unique. **Clean.**

### Seam 4 — replace a seat, pause, save, copy, load mid-phase, compared with an uninterrupted game
- *Engine-level save/load transparency*: the plain run and the save/load-continue run
  produce identical event-type sequences (sweep, 256 runs; pinned by
  `test_save_load_mid_game_is_transparent`). **Clean at the engine seam.**
- Runner-level seat-replacement / pause / copy is covered by `test_runner_review.py` and
  `test_seat_review.py`; it is not re-verified here to avoid repeating those reviews.

### Seam 5 — new hashes in `store.py`: every write loadable, old saves, two programs on one file
- Finding **F1** from the first review is confirmed fixed in `bb26210`: `store._verify`
  re-hashes each snapshot and the game meta (`snapshots.hash`, `games.meta_hash`) and the
  stored dice key against the events' fingerprint (`dice_edited`); older saves written
  before the columns existed have no hash and are **accepted**, never rejected. Pinned by
  `test_old_save_without_hashes_still_loads` and the existing `test_attack_review.py`.
  **Clean.**

### Seam 6 — dynamic Final Plague round and very small / large maps
- Map sweep (12 and 60 territories × seats 2/4/6 × `final_plague_round` 1/2/5): every game
  reaches `Phase.OVER` with `check_invariants` clean. The only errors raised were correct
  settings validation ("too many players for the map", "no Final Plague and no round
  limit"). Pinned by `test_small_and_large_maps_finish_with_conservation`. **Clean.**

### Seam 7 — numbers shown to a model in the prompt vs the real state, in every phase
- `views.facts` and `llm/protocol._own_numbers` show the real `armies_due` in REINFORCE;
  the ATTACK/MOVE prompts return early and never show the (stale) due misleadingly.
  `engine._act_place` validates the sum against `turn.armies_due` and moves to ATTACK, so
  a second placement in the same turn is impossible. Pinned by
  `test_placement_numbers_match_state_in_reinforce`. **Clean.**

## Pre-existing / environmental failures (out of scope, not this round's findings)

- `tests/test_tune.py::test_pool_result_matches_sequential` and
  `tests/test_gate_crash.py::test_the_real_server_survives_three_kills` fail on this
  Windows box **even with my test file moved aside** (verified). They are a
  multiprocessing-pool and a server-restart test in files I may not touch; most likely
  environment-dependent. Not caused by this round.
- `tests/test_hunt.py::test_capture_chance_asymmetric_battles_do_not_rebuild_the_table`
  passes on its own (flaky under full-suite ordering).

Full suite on this box: `3 failed, 1699 passed, 2 skipped` — the 3 above; my
`tests/test_attack_review_2.py` is `9 passed`.

## Unprovable suspicions (listed per the brief, none proven)

- `engine._act_place` never decrements `turn.armies_due`, so the field stays stale after
  a placement. It is internal only: never shown misleadingly in ATTACK/MOVE, and no second
  placement is possible, so it has no observable effect. Decrementing it would be tidier,
  not a fix.
- Runner-level seat-replacement / pause / copy mid-phase was not re-verified here (owned by
  the runner/seat reviews); the engine-level save/load seam underneath it is clean.

## Contract-reading notes

- "Knocked-out partner" read as the pact partner being eliminated (by plague or combat) in
  the same step a stake/sweetener settles; `on_eliminated` + `eliminate_many` handle it.
- "Three ways to win" read as domination + round-limit + last-standing being simultaneously
  satisfiable; `check_end` must still pick exactly one winner.
- Sweetener is paid to the partner at **collection**, not at break; if the recipient is
  later eliminated the sweetener stays with the dead player (lost) — consistent with
  PLAN.md "sweeteners are never returned".