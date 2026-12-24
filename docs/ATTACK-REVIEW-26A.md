# Attack review, round 26, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat lives in `engine.py`; there is no separate
`combat.py`), `pacts.py`, `plague.py`, `victory.py`, `talk.py`,
`views.py`, `dice.py` and `odds.py` for the chances those use.
Read `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`, then
`src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-25A.md` and `docs/ATTACK-REVIEW-25B.md` were read
(they are already fixed in this bundle). No `src/` file was changed.
The new rules were probed first: in the turn a joint-target pact is
signed only attacks after the signing count (`signed_turn` /
`fail_since` / `took_since` in `model.py`, `tried_target` /
`_since_signing` in `plague.py`); a pact from an older save
(`signed_turn` -1) keeps the old rule for that one turn (decided, not a
finding); and in the signing turn the target counts as within reach
while attacks are still possible (`in_reach` in `plague.py`, `sign` in
`pacts.py`).

## Suite result

`tests/test_attack_review_26a.py`: **51 passed, 1 xfailed (strict)**
in about 5.2 s; slowest test 1.97 s. Every test is
`@pytest.mark.timeout(30)`, under 3 s, no ports (nothing listens), no
live stream was read, and at most one test process was run at a time.
The xfail was read once with `--runxfail`: it fails on the named
reason (`pact.stakes[0]` still `[[0, 2]]` after only 1 army could be
taken), not on a wrong move in the test. Untouched suites
`test_hunt`, `test_pacts`, `test_plague`, `test_victory`, `test_dice`,
`test_odds`, `test_engine`, `test_talk`, `test_views`, `test_fog`,
`test_attacks`, `test_attack_review_25a` still pass (**683 passed**).

## Finding

### 1. An uncollected ceasefire break leaves the pact's recorded stakes
### and sweeteners at the promised amounts

- **Line:** `pacts._break_pact` (`src/pactbreaker/pacts.py:451-473`),
  the `was_collected is False` branch (lines 462-466): it calls
  `_take` for the breaker's stake and sweetener and credits the victim,
  but never writes the taken allocations back to
  `pact.stakes[breaker]` / `pact.sweeteners[breaker]`. Every other
  path that takes armies off the board does write them back:
  `_collect` (`pacts.py:492-493`), `_settle_joint_target`
  (`pacts.py:542-543`) and `_pay_gifts` (`pacts.py:369`).
- **Example:** `test_break_uncollected_writes_back_taken_allocations`
  (strict xfail). Seat 0 signs a ceasefire with seat 1: stake 2 plus
  sweetener 1, both from territory 0 (6 armies). The stake land then
  drops to 2 armies (battle losses by a third player), so `on_attack`
  can take only 1 army in total (`_take` leaves one behind).
  `armies[0]` becomes 1 and the victim's reserve becomes 1, but
  `pact.stakes[0]` still reads `[[0, 2]]` and `pact.sweeteners[0]`
  still reads `[[0, 1]]` — the record claims 3 armies were taken
  when 1 was. The same happens through `Game.act` whenever a stake
  land has been fought down before the breaker attacks the partner.
- **Severity:** low. The reserve and the board are correct, and no
  later rule reads a broken pact's allocations, so no armies are
  created or lost and no decision is changed. It is a wrong record:
  `views._pact_dict` shows the stale amounts to both parties, and a
  reader trusting `pact.stakes` would over-count what was taken.
- **Suggested fix:** in the uncollected branch of `_break_pact`,
  after the two `_take` calls, set `pact.stakes[breaker] = stake_taken`
  and `pact.sweeteners[breaker] = sweet_taken`, as `_collect` and
  `_settle_joint_target` do.

## Referee and game sweeps

The referee is written from PLAN.md section 2 and CONTRACTS.md,
without importing `pactbreaker.simulate`. It compares after **every**
act: owner/armies consistency (owner `None` exactly when 0 armies),
alive players hold land and dead players hold none, the region score
recomputed by its own `ceil(size / 2)`, `reserved` recomputed from
active uncollected pacts, active-pact allocations against the
promised terms (uncollected: exactly the promise), pact-id uniqueness,
army deltas rebuilt from the event stream only (`placed`, `roll`
loss sums and sorted dice, `conquered`, `moved`, `armies_left`,
`black_death`, `final_plague`), `turn_ended` `next_loss` /
`idle_streak` (level snapshot taken before the act, so a
`black_death` in the same act counts), `pact_ended` reasons and
`kept` parties, and at game over the rank permutation, `game_over`
ranking against ranks, winner rank 1, a single `game_over` and
`dice_revealed` last with the real dice key. **214 short games**:

- 44 preset games: quick, duel, standard, pure_strategy and
  snake_pit on the small map with `territories`/`regions` overridden
  to 12/3 (8 each), campaign with 5 players on a generated world of
  15 territories / 4 regions (4);
- 72 win-mode games: `last_standing` / `domination` / `round_limit`
  × fog on/off (12 each; `pact_yield` 1 in the fog games);
- 50 random-legal games: a random actor built only from
  `game.allowed` / `game.attacks` (zero-stake secret and public
  offers, answers only when nothing is due), alone and mixed with
  traitor / greedy / defender bots;
- 48 player-count games: 2, 3 and 4 players × win modes, fog on
  for the 4-player games.

Bot sets rotated through greedy, defender, opportunist, random,
faker, pacifist and traitor. No referee game failed.

## What was tried, and what came out

- **New rule: signed turn.** Pre-signing high-risk attack plus a
  signing: `fail_since == 1.0`, `took_since is False`, no `tried`.
  Post-signing token attack: `fail_since < 1.0` but not a try.
  Post-signing capture: `took_since`, `tried == [0]`. Two
  post-signing attacks accumulate in `fail_since`. A replacement of
  the same kind in the same turn resets both counters. A pact
  restored with `signed_turn == -1` falls back to `real_try`
  (old rule). JSON round-trip preserves `signed_turn` /
  `fail_since` / `took_since` / `reachable`; a save without the new
  fields restores the defaults `-1 / 1.0 / False`. **All passed.**
- **New rule: reachable in the signing turn.** Signed in REINFORCE
  (free 0 on both target-adjacent lands but `armies_due` 3) or in
  ATTACK with free armies: `reachable == [0]`. Signed in MOVE:
  `[]`. Signed after a pre-signing attack exhausted the only
  target-adjacent land (`free_armies == 0`): `[]`. Reachable then
  cut off by a third player taking the adjacent land: seat 0 is a
  breaker at expiry, pact `broken`. **All passed** — the 25A
  finding stays fixed.
- **engine.py / combat.** Refused actions change nothing including
  dice and event count (not-active, not-owned, own target, wrong
  phase, bad `stop_when`/`advance`); `ScriptedDice` exhaustion
  mid-attack rolls back state, events and the dice stream. Empty
  land is taken without dice, `advance` clamped to all free armies.
  Move through own lands ends the turn. Reinforcement region bonus
  and escalation hand-computed. Same key deals the same game.
  **All passed.**
- **pacts.py.** Pact ends in the knockout turn: ceasefire broken by
  the attack before the first roll, uncollected stake + sweetener to
  the victim, `pact_broken` before `eliminated`, no `pact_ended`
  void; joint target eliminated by a party in the signing turn
  credits that party and ends `kept`; eliminated by the other party
  credits only the eliminator. Three pacts between one pair of
  different kinds co-exist; a second ceasefire ends only the first
  (`agreed`, since the successor is secret, no kept credit);
  secret pact ids are unique per pair. Stale offer id after a
  counter is refused for both seats, then the counter is acceptable.
  Replacement frees only an uncollected stake of the same kind, not
  its sweetener (paid at replacement); a collected old pact frees
  nothing. Shared-border land taken since signing no longer counts,
  a still-counted land above `max_armies` breaks. `ceasefire_yield`:
  0 in the signing round, for a secret pact, or with the partner
  dead; paid from the next round for a public pact. Collected
  joint-target settlement: one tried, one reachable breaker —
  tried party kept, breaker broken, both stakes to the tried party.
  `check_terms` refuses a self target, bool rounds, duplicate
  borders, non-bool secret, unknown fields, unknown target. **All
  passed, except finding 1 above.**
- **plague.py.** `take_armies`: last armies only when every land is
  at 1 (hand cases and a hypothesis property), count capped at the
  total. Idle streak / level memory: a real try stops the loss, the
  next two idle turns lose the doubled amount. Final plague with
  one land each: all hit at once, best-before (territories, then
  armies) survives, ranks 2 and 3. `best_chance` against a target
  excludes empty land and counts `armies_due`. `in_reach` agrees
  with `start_turn` on free + due. **All passed.**
- **victory.py.** Domination only at round end. Round-limit tie:
  continues at round 14, last player in turn order wins at
  `round_limit + 10`. Scores, ranks and game-over order checked by
  the referee in every game. **All passed.**
- **talk.py.** Public message needs one reply per living seat,
  double reply refused, second public message refused. Offer chain
  stops after `offers_per_pact` (3) offers — counter refused, refuse
  still allowed. Text cleaning (control / direction characters) and
  truncation. Fallback on open talk silences only that seat;
  fallback on a turn places on the most threatened border and ends
  it. **All passed.**
- **views.py.** Secret joint-target pact and private message are
  hidden from a third seat and from outsider seat 99, visible with
  stakes to the parties and the spectator; `facts` for a third seat
  lists no pact. Fog: own and neighbour counts visible, far counts
  `null`, `clear_to` never exposed, dead seats see everything,
  attack `roll`s dropped and numbers nulled for a seat seeing only
  one land of the fight. **All passed.**
- **dice.py / odds.py.** `below(2)` matches an independently
  recomputed HMAC-SHA256 stream byte for byte (top bit, one byte
  per call), resume from a position matches, `below(1)` consumes
  nothing, fingerprint is SHA-256 of the key, bad key length and
  negative position refused. PLAN.md table for 3 v 2, spot checks
  `capture_chance` 3 v 2 / 15 v 10, edge rules (defenders <= 0 →
  1.0, attackers <= 0 / `max_loss <= 0` → 0.0, `max_loss` 99 equals
  fight to the end), four threads over the endless DP tables give
  identical numbers. **All passed.**

## Unproven suspicions (not findings)

- **Victim's sweetener on an uncollected break.** When a ceasefire
  is broken before collection, only the breaker's stake and
  sweetener go to the victim; the victim's sweetener stays on the
  board (reservation lifted). This matches CONTRACTS.md's breaking
  paragraph and an existing test, but PLAN.md calls a sweetener
  "handed over when the pact starts", so the deferred payment is
  ambiguous. Not asserted.
- **`Game.attacks` in REINFORCE** reports chances on pre-placement
  free armies, unlike `plague.best_chance` which assumes all due
  armies placed there. Whether `facts` should show post-placement
  odds is not stated. Not asserted.
- **Domination tie-break** on equal share and armies picks the
  lowest seat. PLAN.md pins a last-in-turn-order tie-break only
  for the round limit. Not asserted.
- **Uncollected joint-target settlement** (`_settle_joint_target`
  with `breakers` and `not collected`) is unreachable through
  `Game`: `pacts.on_turn_end` collects every uncollected pact at
  the end of the signing turn, before any `on_round_end` or
  `on_eliminated` settlement. The uncollected branch was probed
  only by direct `pacts` calls and found internally consistent
  (breaker stake + sweetener to a tried partner, destroyed when
  the partner did not try). Not asserted as a game finding.
- **Reachability when `free_armies` is 0 but `armies_due > 0`** in
  REINFORCE counts as within reach, because `best_chance` /
  `start_turn` assume all due armies can be placed on that land.
  A player who places elsewhere is still counted. Read as the
  same over-approximation `start_turn` uses, not a finding.

## Remarks (inner functions, values no production caller can pass)

- `talk.answer` accepting an `end_pact` checks only that the pact
  is active, not that the offer's parties are the pact's parties
  (`talk.py:259-274`). Through `Game` the open entry can only have
  been created by `make_offer` / a counter, both of which validate
  the pair in `pacts.check_terms`, and no action is allowed while
  talk is open, so the pact cannot change parties in between. A
  fabricated open entry passed straight to `talk.answer` does end
  another pair's pact; that call is not reachable from `src/`.
- Concurrent `Game.act` calls on one `Game` are not locked;
  `runner.py` holds its condition lock around every game touch.
  Runner is not a subject of this round.
- `SecretDice` accepts a bool `position` / `roll(True)` via
  `operator.index`, and `ScriptedDice.below(1)` consumes a pick
  while `SecretDice.below(1)` consumes nothing; no caller in
  `src/` passes bools, and existing tests pin the `below(1)`
  asymmetry.
- `engine._act_attack` on a land whose owner is not `None` but
  whose army count is 0 (a hand-built state; the engine never
  creates one) rolls nothing and ends uncaptured.
- `victory.check_end` with zero living players assigns ranks by
  seat; production elimination paths set ranks first (an existing
  `test_hunt` test pins the from-one numbering).
- `views._player_dict` / `views.facts` compute `next_loss` directly
  instead of through `plague.next_loss`; with `plague_growth` an
  int at most 10 (enforced by `settings.check`) they cannot
  diverge in a checked game.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the
  old rule — `tried_target` falls through to `real_try` whenever
  `signed_turn != state.turn_no`, and `-1` never equals a real
  `turn_no`. Read as decided, even though the code does this for
  the whole life of the pact, not only "for that one turn": there
  is no load-time marker that could distinguish the first turn
  after a load.
- **Reachable in the signing turn:** read as "attacks are still
  possible at the signing" (`Phase.REINFORCE` with
  `armies_due`, or `Phase.ATTACK` with free armies), not "was
  adjacent at some earlier moment of the turn" — signing after
  exhausting the only target-adjacent land records nothing, and
  signing in MOVE records nothing.
- **Presets:** quick / duel / standard / pure_strategy / snake_pit
  run on the small map with `territories` / `regions` overridden
  to 12 / 3; campaign needs 15 territories for 5 players and runs
  on a generated world. `settings.check` allows the overrides used.
- Every function named for this part in `CONTRACTS.md` exists
  with the given signature (the signature test checks the contract
  prefix, stripping `self` / `cls`), including the new
  `plague.in_reach`.

## What became of the findings

Real, and fixed on 12-24: the record of a pact broken early now holds what was really taken.
