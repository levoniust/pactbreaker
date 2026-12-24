# Attack review, round 27, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat lives in `engine.py`; there is no separate
`combat.py`), `pacts.py`, `plague.py`, `victory.py`, `talk.py`,
`views.py`, `dice.py` and `odds.py` for the chances those use.
Read `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`, then
`src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-26A.md` and `docs/ATTACK-REVIEW-26B.md` were read
(they are already fixed in this bundle, except the decided
token-vault behaviour). No `src/` file was changed. The new rules were
probed first: in the turn a joint-target pact is signed only attacks
after the signing count (`signed_turn` / `fail_since` / `took_since`
in `model.py`, `tried_target` / `_since_signing` in `plague.py`); a
pact from an older save (`signed_turn` -1) keeps the old rule (decided,
not a finding); and in the signing turn the target counts as within
reach while attacks are still possible (`in_reach` in `plague.py`,
`sign` in `pacts.py`).

## Suite result

`tests/test_attack_review_27a.py`: **50 passed, 2 xfailed (strict)**
in about 6.8 s; slowest test 2.23 s. Every test is
`@pytest.mark.timeout(30)` and under 3 s, no ports are used, no live
stream was read, and at most one test process was run at a time.
Both xfails were read once with `--runxfail` and fail for the reason
named below, not on a wrong move in the test.

## Findings

### 1. Gaining adjacency mid-turn makes a genuine try against a
### joint-target target not count

- **Line:** `plague.tried_target` (`src/pactbreaker/plague.py:166-172`)
  and `plague.real_try` (`src/pactbreaker/plague.py:185-193`), both
  using `state.turn.best_by_target[target]` filled once by
  `plague.start_turn` (`src/pactbreaker/plague.py:104-128`). The
  `need <= 0` guard in `real_try` (line 190-192) turns a zero snapshot
  into "never a try unless captured".
- **Example:** `test_signed_turn_try_after_gaining_adjacency` and
  `test_real_try_after_gaining_adjacency_in_later_turn` (strict
  xfails, verified with `--runxfail`). Seat 0 owns lands 0 and 4,
  both next only to seat 1 lands, so `best_by_target[2] == 0.0` at
  the start of the turn. Seat 0 captures land 1, signs (or, in the
  second test, already holds) a joint-target pact against seat 2,
  and then attacks land 2 (seat 2) with a genuine risk:
  `fail_since` 0.36 / chance 0.64 in the signing turn
  (`reachable == [0]` recorded by `pacts.sign`), and chance 0.65,
  `fail_by_target[2]` 0.35 in the later turn. Both times
  `tried_target` / `real_try(state, target=2)` return `False` and
  `end_turn` leaves `pact.tried` empty, so at expiry a reachable
  seat is a breaker despite a post-signing / later-turn risk well
  above half of the best chance actually available from the newly
  adjacent land (`capture_chance(7, 6) == 0.64`,
  `capture_chance(11, 9) == 0.72`). The signing-turn case is the
  new rule of this round; the later-turn case shows the root cause
  is the start-of-turn snapshot, not the signing itself.
- **Severity:** medium. It changes a pact outcome a player can
  really cause: capture a land, sign, then attack the target hard
  and lose, and the pact still counts as broken at expiry (stakes
  to the partner or destroyed). It only bites when the player had
  no target-adjacent land at the start of the turn, so it is not
  every joint-target pact.
- **Suggested fix:** refresh the benchmark when an attack against
  a target is recorded: in `plague.record_attack`, set
  `state.turn.best_by_target[defender] = max(existing,
  capture_chance(free_before, defenders))` (fought to the end, no
  `max_loss`) before / alongside the `fail_by_target` update, and
  use the refreshed value in `tried_target`. That gives a newly
  adjacent target a real "half of the best" threshold (0.32 / 0.36
  in the examples) without lowering the threshold for attacks that
  were possible at the start of the turn. Guarded by the two strict
  xfails above.

## Referee and game sweeps

The referee is written from PLAN.md section 2 and CONTRACTS.md,
without importing `pactbreaker.simulate`. It compares after
**every** act: owner/armies consistency (owner `None` exactly when
0 armies), alive players hold land and dead players hold none,
`reserved` recomputed from active uncollected pacts, active-pact
allocations against the promised terms (uncollected: exactly the
promise, collected: never more), pact-id uniqueness, army deltas
rebuilt from the event stream only (`placed`, `roll` loss sums and
sorted dice, `conquered`, `moved`, `armies_left`, `black_death`,
`final_plague`), `turn_ended` `next_loss` / `idle_streak` (level
snapshot taken before the act), `pact_ended` reasons and `kept`
parties (a `time` end of a non-joint pact credits both), `pact_broken`
by/victim are the two parties, and at game over the rank
permutation, `game_over` ranking against ranks, winner rank 1, a
single `game_over` and `dice_revealed` last with the real dice key.
The actor is not only bots: a `_StakedRandom` actor built only
from `game.allowed` / `game.attacks` offers staked, secret and
public pacts of every kind (ceasefire, shared_border,
joint_target) with real sources, and answers offers with real
sources or refuses. **232 short games**:

- 54 preset games: quick, duel, standard, pure_strategy and
  snake_pit on the small map with `territories`/`regions`
  overridden to 12/3 (10 each), campaign with 5 players on a
  generated world of 15 territories / 4 regions (4);
- 48 win-mode games: `last_standing` / `domination` x fog on/off
  (10 each, `pact_yield` 1 in the fog games) plus `round_limit`
  (8);
- 70 staked random-legal games: all `_StakedRandom`, and mixed
  with traitor / greedy / defender bots (35 each), fog on and off;
- 60 player-count games: 2, 3 and 4 players x win modes (10 each).

Bot sets rotated through greedy, defender, opportunist, random,
faker, pacifist and traitor. No referee game failed.

## What was tried, and what came out

- **New rule: signed turn.** Pre-signing high-risk attack plus a
  signing: `fail_since == 1.0`, `took_since is False`, no `tried`.
  Post-signing token attack: `fail_since < 1.0` but not a try.
  Post-signing capture: `took_since`, `tried == [0]`. Replacement
  of the same kind in the same turn resets both counters. A pact
  restored with `signed_turn == -1` falls through to `real_try`
  (old rule). JSON round-trip preserves `signed_turn` /
  `fail_since` / `took_since` / `reachable`, and a mid-game
  round-trip continues identically. Signing in REINFORCE with
  free 0 but `armies_due` 3 records `reachable`; signing in MOVE
  records none; signing after exhausting the only target-adjacent
  land records none. **All passed, except finding 1.**
- **New rule: reachable in the signing turn.** Covered above, plus
  the cut-off case is exercised by the referee sweeps. **Passed.**
- **engine.py / combat.** Refused actions change nothing including
  dice position and event count; `ScriptedDice` exhaustion
  mid-attack rolls back state, events and dice. Empty land is
  taken without dice and `advance` clamped to all free armies.
  Reinforcement region bonus and escalation hand-computed; same
  key deals the same game. **All passed.**
- **pacts.py.** Pact broken in the knockout turn: uncollected
  stake + sweetener to the victim, `pact_broken` before
  `eliminated`. Three pacts between one pair of different kinds
  co-exist. Collected joint-target settlement: one tried, one
  reachable breaker, tried party kept, breaker broken. Collected
  shared-border break after piling on in the next turn: victim
  gets both stakes in the next reinforcement. Ceasefire yield:
  0 in the signing round, paid from the next round for a public
  pact. Replacement frees only the uncollected stake, not the
  sweetener (paid at once). Staked collection and uncollected
  break write back what was actually taken. **All passed.**
- **plague.py.** `take_armies`: last armies only when every land
  is at 1 (hand cases and a hypothesis property), count capped
  at the total. Idle streak / level memory: two idle turns lose
  2, `next_loss` then 4. Final plague with one land each: all
  hit at once, best-before (territories, then armies, then lowest
  seat) survives, ranks 2 and 3. `best_chance` against a target
  excludes empty land. `in_reach` agrees with `start_turn` on
  free + due. **All passed, except finding 1.**
- **victory.py.** Domination only at round end. Round-limit tie
  continues to `round_limit + 10`, then the last player in turn
  order wins. Scores and game-over order checked by the referee
  in every game. **All passed.**
- **talk.py.** Public message needs one reply per living seat,
  double reply refused, second public message refused after the
  replies. Offer chain stops after 3 offers in total (initial +
  2 counters); refuse still allowed. Stale offer id after a
  counter is refused for both seats, then the counter is
  acceptable. **All passed.**
- **views.py.** Secret joint-target pact and private message
  hidden from a third seat and from outsider seat 99, visible to
  the parties and the spectator; `facts` for a third seat lists
  no pact. Fog: own, neighbour and ceasefire-partner counts
  visible, far counts `null`, victim of an uncollected break sees
  the stake taken, dead seats and spectators see every number on
  the board. **All passed.**
- **dice.py / odds.py.** `below` for n = 2, 3, 5, 7, 10, 100,
  256 and 257 matches an independently recomputed
  HMAC-SHA256 stream byte for byte, including position; `roll`
  for 6 matches the same recomputation, resume from a position
  matches, fingerprint is SHA-256 of the key, bad key length and
  negative position refused. PLAN.md table for 3 v 2, spot
  checks for `capture_chance`, edge rules (defenders <= 0 -> 1.0,
  attackers <= 0 / `max_loss <= 0` -> 0.0, `max_loss` 99 equals
  fight to the end), and `capture_chance` / `roll_distribution`
  against an independent brute-force enumeration for small
  battles. **All passed.**
- **Fallback / odd inputs.** Fallback in REINFORCE places on the
  most threatened border land that does not break a shared-border
  cap. Odd inputs through `Game.act` (bool / float / string
  fields, huge `advance`, stale ids, zero-army sources, extra
  fields, non-active seats) refuse cleanly with `RuleError` and
  change nothing. **All passed.**

## Unproven suspicions (not findings)

- **Historical fog events for a seat that dies later.** `clear_to`
  is frozen at emit time, so a seat knocked out afterwards still
  gets `null` numbers for far fights that happened while it was
  alive, even though `views.view` then shows every board count.
  PLAN.md says knocked-out seats see everything; CONTRACTS.md's
  fog paragraph for events only describes the stored `clear_to`.
  Not asserted: fixing it would need `events_for` to know the
  current state.
- **Victim's sweetener on an uncollected break / elimination.**
  Only the breaker's stake and sweetener go to the victim;
  the victim's own uncollected sweetener stays on the board
  (reservation lifted). This matches CONTRACTS.md's breaking
  paragraph, but PLAN.md calls a sweetener "handed over when the
  pact starts", so the deferred payment is ambiguous. Not
  asserted.
- **Domination tie-break** on equal share and armies picks the
  lowest seat. PLAN.md pins a last-in-turn-order tie-break only
  for the round limit. Not asserted.
- **Uncollected joint-target settlement** with breakers is
  unreachable through `Game` (`pacts.on_turn_end` collects every
  uncollected pact at the end of the signing turn, before any
  `on_round_end` or `on_eliminated` settlement). Probed only by
  direct `pacts` calls in earlier rounds; internally consistent.
  Not asserted as a game finding.
- **`Game.attacks` in REINFORCE** reports chances on pre-placement
  free armies, unlike `plague.best_chance` which assumes all due
  armies placed there. Whether `facts` should show post-placement
  odds is not stated. Not asserted.

## Remarks (inner functions, values no production caller can pass)

- Zero-army source entries are refused by `pacts.check_sources`
  (`amount <= 0`) even when the total is 0, e.g. an `end_pact`
  accept with `[{"territory": 0, "armies": 0}]`. Bots and the
  LLM protocol use empty source lists for zero stakes; the refusal
  is clean and atomic, so it is recorded here, not as a finding
  (already noted in round 26B).
- Concurrent `Game.act` calls on one `Game` are not locked;
  `runner.py` holds its lock around every game touch. Runner is
  not a subject of this round.
- `SecretDice` accepts a bool `position` / `roll(True)` via
  `operator.index`, and `ScriptedDice.below(1)` consumes a pick
  while `SecretDice.below(1)` consumes nothing; no caller in
  `src/` passes bools, and existing tests pin the `below(1)`
  asymmetry.
- `engine._act_attack` on a land whose owner is not `None` but
  whose army count is 0 (a hand-built state; the engine never
  creates one) rolls nothing and ends uncaptured.
- `victory.check_end` with zero living players assigns ranks by
  seat; production elimination paths set ranks first.
- `talk.answer` accepting an `end_pact` checks only that the
  pact is active, not that the offer's parties are the pact's
  parties. Through `Game` the open entry can only have been
  created by `make_offer` / a counter, both of which validate
  the pair in `pacts.check_terms`, and no action is allowed
  while talk is open.
- `Game.new` accepts `start_armies == 0` (it checks only
  `>= 0`), which would create owner-not-None / 0-army lands;
  `settings.check` requires at least 1 and production games go
  through `settings.make`.
- `engine._act_talk_reply` allows a `terms` field on an
  `accept`; `talk.answer` ignores it and uses the entry's
  terms, so it has no effect.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the
  old rule — `tried_target` falls through to `real_try` whenever
  `signed_turn != state.turn_no`, and `-1` never equals a real
  `turn_no`. Read as decided, even though the code does this for
  the whole life of the pact, not only "for that one turn": there
  is no load-time marker that could distinguish the first turn
  after a load, and for later turns the whole-turn reading is
  the correct one anyway.
- **Reachable in the signing turn:** read as "attacks are still
  possible at the signing" (`Phase.REINFORCE` with `armies_due`,
  or `Phase.ATTACK` with free armies), not "was adjacent at some
  earlier moment of the turn" — signing after exhausting the only
  target-adjacent land records nothing, and signing in MOVE
  records nothing.
- **Presets:** quick / duel / standard / pure_strategy /
  snake_pit run on the small map with `territories` / `regions`
  overridden to 12 / 3; campaign needs 15 territories for 5
  players and runs on a generated world. `settings.check`
  allows the overrides used.
- Every function named for this part in `CONTRACTS.md` exists
  with the given signature (the signature test checks the
  contract prefix, stripping `self` / `cls`), including the new
  `plague.in_reach`.

## What became of the findings

Real, and fixed on 12-24, but not as suggested: with the attack's own chance as the bar, a token attack would have counted
as a try. A target that was out of reach at the start of the turn now gets its best chance just before the first attack on
it, from the best land beside it (`plague.before_attack`). A target within reach at the start keeps the bar it had. A
test for the token attack was added.
