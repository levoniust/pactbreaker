# Attack review, round 28, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat lives in `engine.py`; there is no separate
`combat.py`), `pacts.py`, `plague.py`, `victory.py`, `talk.py`,
`views.py` and `dice.py`. Read `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the findings
of `docs/ATTACK-REVIEW-27A.md` / `27B.md` were read. No `src/` file was
changed. The new rules were probed first: in the turn a joint-target
pact is signed only attacks after the signing count (`signed_turn` /
`fail_since` / `took_since` in `model.py`, `tried_target` /
`_since_signing` in `plague.py`); a pact from an older save
(`signed_turn` -1) keeps the old rule (decided, not a finding); and in
the signing turn the target counts as within reach while attacks are
still possible (`in_reach` in `plague.py`, `sign` in `pacts.py`).

## Suite result

`tests/test_attack_review_28a.py`: **21 passed, 1 xfailed (strict)**
in about 6.8 s; slowest test 2.31 s. Every test is
`@pytest.mark.timeout(30)` and under 3 s, no ports are used, no live
stream was read, and at most one test process was run at a time. The
xfail was read once with `--runxfail` and fails for the reason named
below (pact `ended` instead of `broken` by seat 0), not on a wrong move
in the test. Untouched suites `test_pacts`, `test_plague`, `test_fog`,
`test_engine`: 229 passed.

## Findings

### 1. Gaining adjacency to a joint-target target mid-turn, in the
### pact's last round, leaves the seat out of `reachable`, so a
### weak attack (or no attack) settles neutral instead of breaking

- **Line:** `plague.reachable` is only filled by `plague.start_turn`
  (`src/pactbreaker/plague.py:117-128`) and by `pacts.sign`
  (`src/pactbreaker/pacts.py:433-437`). `plague.before_attack`
  (`src/pactbreaker/plague.py:131-137`) refreshes
  `best_by_target` when a target came within reach only during the
  turn, but never adds the seat to any pact's `reachable`; neither
  does `pacts.on_captured`. `_settle_joint_target`
  (`src/pactbreaker/pacts.py:517-521`) breaks only seats in
  `reachable` and not in `tried`, so a seat that was never recorded
  is neither kept nor broken.
- **Example:** `test_joint_target_reachable_after_gaining_adjacency_in_last_round`
  (strict xfail, verified with `--runxfail`). Four players on the
  small map. Seat 0 signs a 1-round joint-target pact (target seat 2,
  partner seat 1) in round 1 while not adjacent to seat 2, so
  `reachable == []`. In round 2, `last_round`, seat 0 captures land 1
  from seat 3, becoming adjacent to target land 2, then attacks land
  2 with `stop_when_armies_left: 10` (one roll, attacker loses 1,
  defender loses 1; chance 0.013 against a refreshed best chance of
  0.65, so `real_try(state, target=2)` is `False`). After the round,
  the pact is `ended`, `kept == []`, `reachable == []` and no player
  has a broken pact. Seat 0 was close enough to attack the target
  and did not get a real try, so it should break the pact.
- **Severity:** medium. It changes a pact outcome a player can
  really cause, and a stake can be returned instead of going to the
  partner or being destroyed. It only bites when adjacency is
  gained during the pact's last round (or is lost again before the
  next turn's `start_turn`), because a later turn start records
  `reachable` for a seat that is still adjacent.
- **Suggested fix:** record `reachable` when adjacency first
  becomes usable, not only at turn start and signing: in
  `plague.before_attack`, after refreshing `best_by_target`, add the
  seat to `reachable` of every active joint-target pact of that
  seat whose target is the defender, when `in_reach(state, seat,
  defender, 0)` holds; and in `pacts.on_captured`, do the same for
  pacts whose target is adjacent to the captured land. Both run only
  while attacks are possible, so signing in `MOVE` still records
  nothing. Guarded by the strict xfail above.

## Referee and game sweeps

The referee is written from PLAN.md section 2 and CONTRACTS.md,
without importing `pactbreaker.simulate`. It rebuilds owners and army
counts from the event stream only (`game_started`, `placed`, `roll`
losses recomputed from the sorted dice with defender wins ties,
`conquered`, `moved`, `armies_left`, `black_death`, `final_plague`)
and compares them with the state after **every** action. It also
checks event numbering, `owner is None` exactly when armies are 0,
alive players hold land (except the Final Plague all-die survivor at
game over), `reserved` recomputed from active uncollected pacts,
uncollected allocations exactly matching the promised terms,
collected allocations never exceeding them, pact-id uniqueness and
`last_round == signed_round + rounds`, `turn_ended` idle/streak and
`next_loss` against the level before the act, `pact_broken`
by/victim being the two parties, `pact_ended` reasons and a `time`
end of a non-joint pact crediting both parties, elimination ranks,
a single `game_over` with a ranking permutation, winner rank 1 and
winner score at least as high as every other living player's, and
`dice_revealed` last with the real dice key. A refused action is
checked to change neither state nor dice position.

**66 short games** (300 actions at most each), all passing:

- 20 preset games: quick, duel, standard, pure_strategy and
  snake_pit on the small map with `territories`/`regions`
  overridden to 12/3, with bot sets rotated through greedy,
  defender, opportunist and random;
- 24 win-mode games: `last_standing` / `domination` x fog on/off
  (with `pact_yield` 1 in the fog games) plus `round_limit`, with
  greedy / traitor / faker bots;
- 10 staked random-legal games: a random actor built only from
  `game.allowed` / `game.attacks` offering staked, secret and
  public pacts of every kind (ceasefire, shared_border with real
  borders, joint_target) and answering offers with real sources,
  refuse or counter, fog on and off;
- 8 mixed games: traitor / greedy / pacifist bots with the random
  actor on one seat, fog on and off;
- 10 player-count games: 2, 3, 4, 5 and 6 players.

Odd inputs through `Game.act` (bool / float / string fields, huge
`advance`, stale ids, extra fields, non-active and non-int seats, in
REINFORCE, ATTACK and with talk open) were also probed: every refusal
was a `RuleError` with state and dice position unchanged.

## What was tried, and what came out

- **New rule: signed turn.** Pre-signing high-risk attack plus a
  signing: `fail_since == 1.0`, `took_since is False`, no `tried`.
  Post-signing capture: `took_since`, `tried == [0]`. Signing via a
  counter accepted by the active player marks `reachable == [0]`.
  A pact restored with `signed_turn == -1` falls through to
  `real_try` (old rule, decided). **All passed**, except finding 1,
  which is about `reachable`, not `tried`.
- **New rule: reachable in the signing turn.** Signing in REINFORCE
  with `armies_due` records `reachable`; signing in MOVE records
  none; signing after exhausting the only target-adjacent land
  records none. A target that came within reach only during the
  turn gets its best chance just before the first attack on it, so
  a high-risk post-signing attack counts as a try. **All passed**,
  except finding 1.
- **engine.py / combat.** Refused actions change nothing including
  dice position; advance is clamped into the allowed range; empty
  land is taken without dice; move path through own territories;
  reinforcement region bonus and escalation; same key deals the
  same game. **All passed.**
- **pacts.py.** A pact ends in the turn somebody is knocked out:
  a joint-target pact against a target eliminated by a third
  player ends at once as neither kept nor broken; a joint-target
  pact of a party eliminated by an attack is `void`, with no kept
  or broken credit. Three pacts of different kinds between the
  same two players co-exist. A stale offer id after a counter is
  refused for both seats, then the counter is acceptable.
  Ceasefire yield is 0 in the signing round. **All passed.**
- **plague.py.** `take_armies` (hand cases and a hypothesis
  property: no last army is taken while excess armies remain);
  idle streak and level memory; Final Plague with one land each:
  best by territories, then armies, then lowest seat survives, and
  when all fall together the best-before player wins with ranks
  2 and 3 to the rest; `best_chance` against a target excludes
  empty land. **All passed.**
- **victory.py.** Domination is not checked mid-round and is
  checked at round end; round-limit games in the sweeps end by
  their own rule. **All passed.**
- **talk.py.** Public message needs one reply per living seat,
  double reply refused; offer chain stops after 3 offers in total
  (initial plus counters). **All passed.**
- **views.py.** Secret joint-target / ceasefire pact and private
  message hidden from a third seat and from outsider seat 99,
  visible to the parties and the spectator. Fog: own, neighbour
  and partner counts visible, far counts `null`; the loser of a
  captured land sees the rolls but not `conquered.armies` when the
  land is out of sight, and far seats see no rolls at all. Dead
  seats and spectators see every board count. **All passed.**
- **dice.py.** `below` for n = 2, 3, 5, 7, 10, 100, 256 and 257
  matches an independently recomputed HMAC-SHA256 stream byte for
  byte, including position; `roll` for 6 matches the same
  recomputation, resume from a position matches, fingerprint is
  SHA-256 of the key, bad key length and negative position
  refused. **All passed.**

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
  Only the breaker's stake and sweetener go to the victim; the
  victim's own uncollected sweetener stays on the board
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
- `Game.new` accepts `start_armies == 0` (it checks only
  `>= 0`), which would create owner-not-None / 0-army lands;
  `settings.check` requires at least 1 and production games go
  through `settings.make`.
- `talk.answer` accepting an `end_pact` checks only that the pact
  is active, not that the offer's parties are the pact's
  parties. Through `Game` the open entry can only have been
  created by `make_offer` / a counter, both of which validate the
  pair in `pacts.check_terms`, and no action is allowed while
  talk is open.
- Zero-army source entries are refused by `pacts.check_sources`
  (`amount <= 0`) even when the total is 0, e.g. an `end_pact`
  accept with `[{"territory": 0, "armies": 0}]`. Bots and the LLM
  protocol use empty source lists for zero stakes; the refusal is
  clean and atomic.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the
  old rule — `tried_target` falls through to `real_try` whenever
  `signed_turn != state.turn_no`, and `-1` never equals a real
  `turn_no`. Read as decided, even though the code does this for
  the whole life of the pact, not only "for that one turn": there
  is no load-time marker that could distinguish the first turn
  after a load, and for later turns the whole-turn reading is the
  correct one anyway.
- **Reachable in the signing turn:** read as "attacks are still
  possible at the signing" (`Phase.REINFORCE` with `armies_due`,
  or `Phase.ATTACK` with free armies), not "was adjacent at some
  earlier moment of the turn" — signing after exhausting the only
  target-adjacent land records nothing, and signing in MOVE
  records nothing.
- **`reachable` in general:** read as "was close enough to attack
  the target at some point while the pact ran", per PLAN.md
  section 2 and HOW-TO-PLAY ("a side that was close enough to
  attack the target but did not get a real try breaks the pact";
  "was never within your reach" is the neutral case). Finding 1
  rests on this reading; CONTRACTS.md's `start_turn` /
  `sign` description lists where `reachable` is filled, but
  `before_attack` already refreshes the benchmark for the same
  mid-turn gain, so a definition that only ever recorded turn
  starts would leave the refreshed benchmark with no settlement
  consequence for a weak attack.
- **Presets:** quick / duel / standard / pure_strategy /
  snake_pit run on the small map with `territories` / `regions`
  overridden to 12 / 3.
- Every function named for this part in `CONTRACTS.md` exists
  with the given signature (the signature test checks the
  contract prefix, stripping `self` / `cls`).

## What became of the findings

Real, and fixed on 12-24: `plague.record_reach` remembers the reach at the start of the turn, before each attack and after
each capture. A land won beside the target counts only when an army there is free to attack.
