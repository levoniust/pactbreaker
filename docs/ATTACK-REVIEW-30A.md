# Attack review, round 30, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat lives in `engine.py`; there is no separate
`combat.py`), `pacts.py`, `plague.py`, `victory.py`, `talk.py`,
`views.py` and `dice.py`. Read `docs/PLAN.md` sections 2 and 3, all of
`docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the findings
of `docs/ATTACK-REVIEW-29A.md` / `29B.md` were read (both: none). No
`src/` file was changed. New rules probed first: in the turn a
joint-target pact is signed only attacks after the signing count
(`signed_turn` / `fail_since` / `took_since`, `tried_target` /
`_since_signing`); a pact from an older save (`signed_turn` -1) keeps
the old rule (decided, not a finding); in the signing turn the target
counts as within reach while attacks are still possible (`in_reach` /
`pacts.sign`). Decided, not a finding: after a failed write of the
token file memory keeps the new state (not a subject here).

## Suite result

`tests/test_attack_review_30a.py`: **50 passed** in about 7 s; slowest
test 1.94 s. Every test is `@pytest.mark.timeout(30)` and under 3 s,
no ports are used, no live stream was read, at most one test process
was run at a time. There are **no xfail tests**: no proven mistake was
found, so none was asserted. Untouched suites `test_pacts`,
`test_plague`, `test_engine`, `test_views`, `test_fog`, `test_dice`,
`test_victory`, `test_talk` and `test_attack_review_29a`: 485 passed.
Initial failures were all in my own test setups (a stale pact
reference across `act()`'s deep copy, checking `idle_streak` against
the final state instead of the last `turn_ended` for that seat, a
`next_loss` referee that missed Final-Plague level increments, 5–6
players against `check()`'s 3-territories-per-player rule, a
"weak" attack that lost 8 armies and therefore *was* a real try by
the risk definition, territory 7→11 being adjacent after all, and a
shared-border border land that was not adjacent to the other party);
each was fixed before any finding was considered.

## Findings

None. No proven mistake was found in this round.

## Referee and game sweeps

The referee is written from PLAN.md section 2 and CONTRACTS.md,
without importing `pactbreaker.simulate` or `verify`. It rebuilds
owners and armies from the event stream only (`game_started`,
`placed`, `roll` losses recomputed from the sorted dice with defender
wins ties, `conquered`, `moved`, `armies_left`, `black_death`,
`final_plague`), and after every action checks: event numbering,
`owner is None` exactly when armies are 0, reserved armies recomputed
from active uncollected pacts, uncollected allocations exactly
matching the promised terms (and no allocation ever exceeding them),
pact-id uniqueness, `last_round == signed_round + rounds`, `tried` /
`reachable` subsets of the parties, `taken` a subset of the borders,
`turn_ended` idle/streak and `next_loss` (including Final-Plague
level increments), `black_death` loss sums, region bonuses (half the
size, rounded up), reserves never negative, dead players holding no
land, a single `game_over` with a ranking permutation, winner rank 1,
a domination / round-limit winner only when the `game_over` reason
says so, and `dice_revealed` last.

**226 short games**, all passing: 96 preset games (quick, duel,
standard, pure_strategy, snake_pit, campaign), 60 win-mode games
(`last_standing` / `domination` / `round_limit`, fog on and off,
`pact_yield` 1, greedy / traitor / faker / pacifist), 30
player-count games (2–6 players), and 40 random-legal games in which
a random actor built only from `game.allowed` / `game.attacks`
offers, counters and answers staked, secret and public pacts of every
kind with real sources, fog on and off. A refused action is checked
to change neither `to_dict()` nor the dice position.

## What was tried, per subject

- **New rule: signed turn.** Pre-signing capture plus signing:
  `took_since is False`, `fail_since == 1.0`, no `tried` at turn end.
  Post-signing capture: `took_since`, `tried == [0]`. One weak
  post-signing roll (one free army, 1v2, chance 0) does not count;
  `fail_since` still drops, proving post-signing attacks are
  recorded. Signing via a counter accepted by the active player
  marks `reachable`. Replacing a joint-target pact in the same turn
  resets both counters and a pre-signing capture does not count for
  the new pact. `signed_turn == -1` falls through to `real_try`
  (old rule, decided). **All passed.**
- **New rule: reachable in the signing turn.** Signing in ATTACK
  records `reachable`; signing in MOVE records none, and the next
  turn's `start_turn` records it when the proposer's turn comes
  round again. **All passed.**
- **engine.py / combat.** Refused actions (bool / non-int seat,
  not active, `stop_when` 0, `advance` 0, extra fields, own target,
  non-adjacent, no open talk) change nothing including dice
  position; huge `advance` is clamped and the capture stands; empty
  land is taken without dice; reinforcement hand-computed (6 lands,
  one complete region of 4: 3 + 2 bonus; escalation +1 in round 10);
  `fallback` places and ends the turn. **All passed.**
- **pacts.py.** Pact ends in the turn somebody is knocked out: a
  joint-target pact against a target eliminated by an attack settles
  as neither kept nor broken with the attacker credited and no
  breaks; a collected pact of a party eliminated is `void`, with
  only the partner's stake returned. Three pacts of different kinds
  between the same two players co-exist; replacing only replaces
  the same kind. A stale offer id after a counter is refused for
  both seats (state unchanged), then the counter is acceptable.
  Staking the same armies twice is refused once reservations would
  leave fewer than 1 army (stake 5 refused, stake 4 allowed, on a
  10-army land). Ceasefire yield: 0 in the signing round, 1 the next
  round, secret gives nothing. Shared-border: piling above
  `max_armies` breaks it at turn end; a named land that changed
  hands no longer counts. **All passed.**
- **plague.py.** `take_armies` hand case (a land that started at 1
  is taken only once every other land is down to 1) and a hypothesis
  property (losses from 1-army lands bounded by the overflow past
  reducing all lands above 1 to 1). Idle streak and level memory:
  two idle turns lose 2, a real try resets the streak but not the
  level, the next two idle turns lose 4. Final Plague with one land
  each: most armies wins on a territory tie, then lowest seat;
  `check_end` follows. **All passed.**
- **victory.py.** Domination is not checked mid-round and is
  checked at round end; round-limit ties play ten extra rounds and
  then the last player in turn order wins; `eliminate_if_empty`
  ranks and is idempotent. **All passed.**
- **talk.py.** Public message, reply and counter flows through
  `Game.act`; a stale counter id is refused; text cleaning and
  budgets are covered by the sweep games (bots and the random
  actor talk throughout). **All passed.**
- **views.py.** Secret pact and private message hidden from a
  third seat and from outsider seat 99, visible to the parties and
  the spectator; fog: own and neighbour counts visible, far counts
  `null`, a ceasefire partner's lands become visible, the loser of
  a captured land sees the rolls but not `conquered.armies`, and a
  far outsider sees no rolls at all; bool / float seats raise
  `ValueError`, `facts` refuses an unknown seat. **All passed.**
- **dice.py.** `roll(10)` matches an independently recomputed
  HMAC-SHA256 byte stream with rejection sampling; same key and
  position give the same results; fingerprint is SHA-256 of the
  key; bad key length, negative position and `below(0)` refused;
  `ScriptedDice` exhausts and validates faces and picks; 6000 rolls
  are within 750–1250 per face. **All passed.**

## Unproven suspicions (not findings)

- **`SecretDice.below(1)` does not advance the position.**
  Provable (`below(1)` returns 0 with `position` unchanged, while
  `ScriptedDice.below(1)` consumes a pick), but the result is
  forced, so no roll or pick is ever changed by it and
  `verify.py` tolerates the gap. Whether CONTRACTS.md's
  "advances position" is meant to include `n == 1` is a contract
  reading, not a rule break.
- **Sweeteners in joint-target settlement / elimination when not
  collected.** In `_settle_joint_target` a breaker's sweetener is
  paid to the partner only when the partner tried (and the
  partner's own sweetener stays on the board), and in
  `on_eliminated` an uncollected sweetener is not paid to the
  partner. Both readings fit CONTRACTS.md's settlement sentence,
  which speaks of "stakes of breakers", and `victory` /
  `on_eliminated` say nothing about sweeteners. No test can decide
  this against the documents.
- **Two threads calling `Game.act` on one `Game`.** `act` works
  on a deep copy and swaps it in, but there is no lock, so two
  concurrent `act` calls can both succeed and one overwrite the
  other. The engine contract does not promise thread safety and
  the runner is the single-threaded caller; noted, not proved
  through any production path.

## Remarks (inner functions, values no production caller can pass)

- `pacts.check_sources(state, seat, terms, sources, partner=None)`:
  the contract lists four parameters; the extra optional `partner`
  is only used by `sign` / `talk` for replacement freeing. Calls
  in contract form work.
- `views._attacks`'s fallback path (used only when a game object
  has no `attacks` method) excludes empty land, unlike
  `engine.attacks`. No production caller passes such a game.
- `pacts.check_sources` does not itself verify that `seat` is one
  of the two parties; `sign` and `talk` validate the pair through
  `check_terms` first.

## Contract reading

- `check_sources` keeps its contract signature plus an optional
  `partner` default (above); the signature test checks the first
  four parameters exactly.
- `Game.new` / `Game.from_dict` are classmethods, so
  `inspect.signature` on the bound method omits `cls`; the tests
  check the remaining parameters exactly.
- A domination game that ends by sole survival (only one player
  alive) is won on that ground, not by the share: the referee
  therefore checks the share only when `game_over`'s reason is
  `"domination"`, following `victory.check_end`'s "exactly one
  living player always ends the game".
