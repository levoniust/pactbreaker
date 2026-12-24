# Attack review, round 29, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat lives in `engine.py`; there is no separate
`combat.py`), `pacts.py`, `plague.py`, `victory.py`, `talk.py`,
`views.py` and `dice.py`. Read `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the findings
of `docs/ATTACK-REVIEW-28A.md` / `28B.md` were read. No `src/` file was
changed. The new rules were probed first: in the turn a joint-target
pact is signed only attacks after the signing count (`signed_turn` /
`fail_since` / `took_since` in `model.py`, `tried_target` /
`_since_signing` in `plague.py`); a pact from an older save
(`signed_turn` -1) keeps the old rule (decided, not a finding); and in
the signing turn the target counts as within reach while attacks are
still possible (`in_reach` in `plague.py`, `sign` in `pacts.py`).

## Suite result

`tests/test_attack_review_29a.py`: **118 passed** in about 18 s;
slowest test 1.33 s. Every test is `@pytest.mark.timeout(30)` and under
3 s, no ports are used, no live stream was read, and at most one test
process was run at a time. There are **no xfail tests**: no proven
mistake was found, so none was asserted. Untouched suites
`test_pacts`, `test_plague`, `test_fog`, `test_engine` and
`test_attack_review_28a`: 253 passed. Initial failures were all in my
own test setups (wrong owner layouts for the default `_sign`, stake
amounts against 2-army lands, a `Recorder` used as a list, a stale
pact reference across `act()`'s deep copy, and a `take_armies`
property that ignored the pool shrinking pick by pick); each was fixed
before any finding was considered, and none of them was a game bug.

## Findings

None. No proven mistake was found in this round.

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
`last_round == signed_round + rounds`, `tried` / `reachable` being
subsets of the parties, `taken` a subset of the borders,
`turn_ended` idle/streak and `next_loss` against the level before the
act, `pact_broken` by/victim being the two parties, `pact_ended`
reasons and a `time` end of a non-joint pact crediting both parties,
elimination ranks, a single `game_over` with a ranking permutation,
winner rank 1 and winner score at least as high as every other living
player's, and `dice_revealed` last with the real dice key. A refused
action is checked to change neither state nor dice position.

**204 short games** (300 actions at most each), all passing:

- 60 preset games: quick, duel, standard, pure_strategy and
  snake_pit, 12 games each on the small map with
  `territories`/`regions` overridden to 12/3 where needed, bot sets
  rotated through greedy, defender, opportunist and random;
- 72 win-mode games: `last_standing` / `domination` /
  `round_limit`, fog on and off (with `pact_yield` 1 in the fog
  games), greedy / traitor / faker bots;
- 30 staked random-legal games: a random actor built only from
  `game.allowed` / `game.attacks` offering staked, secret and public
  pacts of every kind (ceasefire, shared_border with real borders,
  joint_target) and answering offers with real sources, refuse or
  counter, fog on and off;
- 18 mixed games: traitor / greedy / pacifist bots with the random
  actor on one seat, fog on and off;
- 24 player-count games: 2, 3, 4, 5 and 6 players.

Odd inputs through `Game.act` (bool / float / string fields, huge
`advance`, stale ids, extra fields, non-active and non-int seats, in
REINFORCE, ATTACK and with talk open) were also probed: every refusal
was a `RuleError` with state and dice position unchanged.

## What was tried, and what came out

- **New rule: signed turn.** Pre-signing high-risk attack plus a
  signing: `fail_since == 1.0`, `took_since is False`, no `tried`.
  Post-signing capture: `took_since`, `tried == [0]`. A weak
  post-signing attack does not count. Signing via a counter accepted
  by the active player marks `reachable == [0]`. A replacement in the
  same turn resets both counters, and a capture before the
  replacement does not count for the new pact. Two joint-target pacts
  with the same target and different partners both count a
  post-signing capture. A pact restored with `signed_turn == -1`
  falls through to `real_try` (old rule, decided). **All passed.**
- **New rule: reachable in the signing turn.** Signing in REINFORCE
  or ATTACK with a free army beside the target records `reachable`;
  signing in MOVE records none, but the next turn's `start_turn`
  records it; signing in ATTACK after exhausting the only
  target-adjacent land records none. Gaining adjacency by capture in
  the pact's last round, with no attack on the target at all, still
  breaks the pact at expiry; a weak attack after such a capture does
  too (the 28A finding, now fixed and re-probed). **All passed.**
- **engine.py / combat.** Refused actions change nothing including
  dice position; advance is clamped into the allowed range; empty
  land is taken without dice; move path through own territories only
  (a cut-off own land is refused, a direct own-land move works);
  reinforcement region bonus and escalation; same key deals the same
  game; `checkpoint`/`restore` restores state, events and dice
  position; `fallback` places and ends the turn. **All passed.**
- **pacts.py.** A pact ends in the turn somebody is knocked out: a
  joint-target pact against a target eliminated by an attack ends at
  once as neither kept nor broken with the attacker credited and no
  breaks; a pact of a party eliminated by an attack is `void`, with
  only the partner's collected stake returned. Three pacts of
  different kinds between the same two players co-exist. A stale
  offer id after a counter is refused for both seats, then the
  counter is acceptable. Ceasefire yield is 0 in the signing round
  and 1 the next round for a public pact. Joint-target settlement:
  one breaker pays both stakes to the tried partner; two breakers
  destroy both stakes. Shared-border: a named land that changed
  hands no longer counts, piling on a still-counted land breaks it.
  Ceasefire break with collected stakes gives the victim both stakes.
  Conflict warning goes only to the party in both contradictory
  pacts. Secret ids are odd, public ids even, no collisions.
  `check_terms` / `check_sources` reject bad kinds, amounts,
  borders, targets and foreign or over-committing sources, and
  sources fill stake before sweetener. **All passed.**
- **plague.py.** `take_armies` (hand cases and a hypothesis
  property: a land that started at 1 is taken only once every land
  above 1 has been reduced to 1); idle streak and level memory via
  the referee's `turn_ended` checks; Final Plague with one land
  each: best by territories, then armies, then lowest seat survives,
  and when all fall together the best-before player wins with ranks
  2 and 3 to the rest; `best_chance` against a target excludes empty
  land; `needed` is the effort share of the best chance. **All
  passed.**
- **victory.py.** Domination is not checked mid-round and is
  checked at round end; round-limit ties continue and, after the
  extra rounds, the last player in turn order wins; score counts
  complete regions; `eliminate_if_empty` ranks and is idempotent.
  **All passed.**
- **talk.py.** Public message needs one reply per living seat,
  double reply refused; offer chain stops after 3 offers in total
  (initial plus counters) while accept still works; text is cleaned
  of control/direction characters and truncated; message budget
  blocks a second message, open talk blocks other actions; `silence`
  answers everything for the seat. **All passed.**
- **views.py.** Secret joint-target / ceasefire pact and private
  message hidden from a third seat and from outsider seat 99,
  visible to the parties and the spectator; public pact shows no
  stake allocations to a third party. Fog: own, neighbour and
  partner counts visible, far counts `null`; the loser of a captured
  land sees the rolls but not `conquered.armies` when the land is out
  of sight, and far seats see no rolls at all. Dead seats and
  spectators see every board count; `own_events` renumber without
  gaps; bool / non-int seats refused. **All passed.**
- **dice.py.** `below` for n = 2, 3, 5, 7, 10, 100, 256 and 257
  matches an independently recomputed HMAC-SHA256 stream byte for
  byte, including position; `roll` matches, resume from a position
  matches, fingerprint is SHA-256 of the key, bad key length and
  negative position refused; scripted dice exhaust cleanly and
  validate faces and picks. **All passed.**

## Unproven suspicions (not findings)

- **Historical fog events for a seat that dies later.** Probed and
  confirmed as observable behaviour, but not asserted: `clear_to` is
  frozen at emit time, so a seat knocked out afterwards still gets
  no rolls for a far fight that happened while it was alive, even
  though `views.view` then shows every board count. PLAN.md says
  knocked-out seats see everything; CONTRACTS.md's fog paragraph for
  events only describes the stored `clear_to`, and `events_for`
  takes no state, so it cannot know the seat died later. Same
  suspicion as 28A.
- **Victim's sweetener on an uncollected break / elimination.**
  Only the breaker's stake and sweetener go to the victim; the
  victim's own uncollected sweetener stays on the board
  (reservation lifted). This matches CONTRACTS.md's breaking
  paragraph, but PLAN.md calls a sweetener "handed over when the
  pact starts", so the deferred payment is ambiguous. Existing tests
  pin the uncollected-elimination behaviour. Not asserted.
- **Domination tie-break** on equal share and armies picks the
  lowest seat. PLAN.md pins a last-in-turn-order tie-break only for
  the round limit. Not asserted.
- **Uncollected joint-target settlement** with breakers is
  unreachable through `Game` (`pacts.on_turn_end` collects every
  uncollected pact at the end of the signing turn, before any
  `on_round_end` or `on_eliminated` settlement). Probed only by
  direct `pacts` calls; internally consistent. Not asserted as a
  game finding.
- **`Game.attacks` in REINFORCE** reports chances on pre-placement
  free armies, unlike `plague.best_chance` which assumes all due
  armies placed there. Whether `facts` should show post-placement
  odds is not stated. Not asserted.
- **Final Plague level when the final loss beats the own loss.**
  A player due a Black Death hit in a Final Plague round loses
  `max(final, own)` but still gets `plague_level + 1` even when the
  final loss was the larger one. Whether the level should rise only
  when the own loss actually applied is not stated. Not asserted.
- **`before_attack` benchmark after gaining a stronger land.** A
  token attack from a weak newly-captured land sets the benchmark
  once; a stronger land captured later in the same turn does not
  raise it. The fixing commit and the 27A/28B reports define the
  benchmark as "just before the first attack on it". Not asserted.

## Remarks (inner functions, values no production caller can pass)

- Concurrent `Game.act` calls on one `Game` are not locked;
  `runner.py` holds its lock around every game touch. Runner is
  not a subject of this round.
- `SecretDice` accepts a bool `position` / `roll(True)` via
  `operator.index`, and `ScriptedDice.below(1)` consumes a pick
  while `SecretDice.below(1)` consumes nothing; no caller in `src/`
  passes bools, and existing tests pin the `below(1)` asymmetry.
- `engine._act_attack` on a land whose owner is not `None` but
  whose army count is 0 (a hand-built state; the engine never
  creates one) rolls nothing and ends uncaptured.
- `Game.new` accepts `start_armies == 0` (it checks only `>= 0`),
  which would create owner-not-None / 0-army lands;
  `settings.check` requires at least 1 and production games go
  through `settings.make`.
- `talk.answer` accepting an `end_pact` checks only that the pact
  is active, not that the offer's parties are the pact's parties.
  Through `Game` the open entry can only have been created by
  `make_offer` / a counter, both of which validate the pair in
  `pacts.check_terms`, and no action is allowed while talk is open.
- Zero-army source entries are refused by `pacts.check_sources`
  (`amount <= 0`) even when the total is 0, e.g. an `end_pact`
  accept with `[{"territory": 0, "armies": 0}]`. Bots and the LLM
  protocol use empty source lists for zero stakes; the refusal is
  clean and atomic.
- A JSON round trip through `Game.to_dict` / `from_dict` leaves
  `pact.terms["stakes"]` keys as strings (allocation keys are
  normalised by `GameState.from_dict`); `pacts._amounts` and the
  protocol's `_amount` accept both key forms, so no caller breaks.
- `plague.end_turn` / `final_plague` mutate tried/streak or apply
  the first seat's losses before a later dice call could fail; the
  engine's atomic wrapper (and the runner's checkpoint) roll the
  whole action back, so this is only visible to direct callers.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save keeps the
  old rule whenever `signed_turn != state.turn_no`; `-1` never
  equals a real `turn_no`. Read as decided, even though the code
  does this for the whole life of the pact, not only "for that one
  turn": there is no load-time marker that could distinguish the
  first turn after a load, and for later turns the whole-turn
  reading is the correct one anyway.
- **Reachable in the signing turn:** read as "attacks are still
  possible at the signing" (`Phase.REINFORCE` with `armies_due`,
  or `Phase.ATTACK` with free armies), not "was adjacent at some
  earlier moment of the turn" — signing after exhausting the only
  target-adjacent land records nothing, and signing in MOVE records
  nothing (a move cannot change ownership, so it cannot create
  reach anyway).
- **`reachable` in general:** read as "was close enough to attack
  the target at some point while the pact ran", per PLAN.md section
  2: recorded at turn start, before each attack, and after each
  capture, per CONTRACTS.md's `record_reach` description.
- **Presets:** quick / duel / standard / pure_strategy /
  snake_pit run on the small map with `territories` / `regions`
  overridden to 12 / 3.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test checks the contract
  prefix, stripping `self` / `cls`), including the new
  `plague.record_reach` and `plague.in_reach`.
