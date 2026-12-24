# Attack review, round 25, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`
and `odds.py` for the chances those use. Read `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`.
`docs/ATTACK-REVIEW-24A.md` / `24B.md` are **not in this bundle**
(`git clone -b main` of the round-25 bundle has no such files, and no
branch contains them), so they could not be read; round 23 was consulted
only as already-fixed history. No `src/` file was changed. The new rule
since round 23 — in the turn of the signing of a joint-target pact only
attacks after the signing count (`tried_target` / `_since_signing` in
`plague.py`, `signed_turn` / `fail_since` / `took_since` in `model.py`) —
was probed first and hardest.

## Suite result

`tests/test_attack_review_25a.py`: **31 passed, 1 xfailed** in about
3.0 s; slowest test 0.85 s. Every test is `@pytest.mark.timeout(30)`,
under 3 s, no ports (nothing listens), at most one test process was run
at a time. No live stream was read. Alongside, the untouched suites
`test_hunt`, `test_pacts`, `test_plague`, `test_victory`, `test_dice`,
`test_odds`, `test_engine`, `test_talk`, `test_views`, `test_fog`,
`test_attacks`, `test_bots`, `test_simulate` still pass (**687 passed**).

## Findings

### 1. Joint-target `reachable` is never recorded in the signing turn, so a
### signing-turn attacker can escape a break by losing adjacency

- **Line:** `plague.start_turn` (`src/pactbreaker/plague.py:95-131`) is the
  only place `pact.reachable` is filled; `pacts.sign`
  (`src/pactbreaker/pacts.py:405-441`) does not record reachability for
  the party whose turn it is; `pacts._settle_joint_target`
  (`src/pactbreaker/pacts.py:510-518`) breaks only seats that are in
  `reachable` and not in `tried`.
- **Example:** `test_joint_target_reachable_in_signing_turn_when_adjacency_then_lost`
  (strict xfail). Owners `0,0,1,1,2,...`, start armies 6, seat 0 places
  3 on territory 1, signs a `joint_target` (rounds 1, target 1) with
  seat 2, then makes a token attack `1 -> 2` (`stop_when_armies_left 8`,
  `fail_since` becomes 0.857, not a real try). Seat 2 then takes
  territory 1 from seat 0, so seat 0 has no target-adjacent land at its
  next `start_turn`. At the end of round 2 the pact settles as `broken`
  by seat 2 only: `reachable == [2]`, seat 0's `pacts_broken` stays 0.
  Seat 0 was plainly within reach of the target in the signing turn —
  it attacked the target — so under PLAN.md section 2 ("if the target
  … was never within your reach, the pact ends for you as neither kept
  nor broken") seat 0 should be a breaker. The same escape exists for a
  party who was adjacent at signing but is cut off before their next
  turn, whether or not they attacked.
- **Severity:** medium-low. Narrow: it needs the pact to expire by time
  (early target elimination settles with `allow_breaks=False`), and the
  party's adjacency to be lost between signing and their next
  `start_turn`. When it bites, a breaker keeps a clean record and,
  with stakes, keeps armies a breaker should forfeit.
- **Suggested fix:** record reachability at signing for the active
  party (`state.turn.seat`, if a party of the pact) with the same test
  `start_turn` uses — an owned land adjacent to the target with
  `free_armies + armies_due > 0` — or, more conservatively, treat
  evidence of an attack after the signing (`fail_since < 1.0` or
  `took_since`) as reachable in `_settle_joint_target`. Do not record
  it for the non-active party: their `start_turn` has not run yet.

## Referee and game sweeps

The referee in the test file is written from PLAN.md section 2 and
CONTRACTS.md without copying `src/pactbreaker` (and not using
`simulate.check_invariants`). It rebuilds army deltas per territory
from the event stream only, recomputes `reserved` from active
uncollected pacts, pact stake/sweetener totals against the promised
terms, region scores by its own `ceil(size/2)`, event numbering,
`turn_ended` `next_loss` / `idle_streak` from the pre-act level plus a
Black Death event in the same act, roll loss sums / sorted dice /
faces, `black_death` / `final_plague` loss sums, and at game over the
rank permutation, `game_over` ranking against ranks, winner rank 1,
and `dice_revealed` last with the real dice key. It compares all of
that after **every** act and plays **288 short referee games**:

- 66 bot games over all six presets (quick, duel, standard,
  pure_strategy, snake_pit on the small map with territories/regions
  overridden to 12/3; campaign, 5 players, on generated worlds of
  15 territories / 4 regions);
- 96 bot games over all three win modes (last_standing, domination,
  round_limit) × fog on/off, with `pact_yield` on in the fog games;
- 36 random-legal-move games (pure random actor, and random actors
  mixed with greedy/traitor/defender bots) with secret and public
  pacts, stakes, sweeteners and `pact_yield`;
- 90 further short bot games across 2/3/4 players and the three win
  modes, fog on for the 4-player games.

Bot sets rotated through greedy, defender, opportunist, random,
pacifist, faker and traitor. No referee game failed. A first, heavier
probe (fog views recomputed after every act, 180 games) found one
referee bug of its own — `next_loss` in a `turn_ended` event is
computed before that same act's `final_plague` may raise the level —
which was fixed in the probe; the committed referee snapshots the
level before the act.

## What was tried, and what came out

- **engine.py** — 288 referee games (above); refused actions change
  nothing including dice position and event count (seven garbage
  shapes in ATTACK phase); `ScriptedDice` exhaustion mid-attack rolls
  back state, events and rolls left; empty-land capture with no dice
  and `advance` clamped to the last-dice minimum / all free armies;
  move path through own lands; reinforcement escalation and region
  bonus hand-computed; `Game.new` dealing, `to_dict`/`from_dict`
  round-trip, `dice_revealed` last with a matching fingerprint.
  **All passed.**
- **pacts.py** — signed-turn rule: pre-signing attack leaves
  `fail_since == 1.0` / `took_since is False` and no `tried`;
  post-signing capture marks `tried`; post-signing token attack is
  not a try; `signed_turn` stored (and the `-1` legacy rule, see
  contract reading). Pact ends in the knockout turn: ceasefire
  breaks by attack before the first roll, uncollected stake +
  sweetener to the victim's reserve, then elimination, `pact_broken`
  before `eliminated`, no `pact_ended` void. Three pacts of different
  kinds between one pair co-exist with ids 0/2/4; a second ceasefire
  ends only the first (`agreed`, since the successor is secret) with
  no kept credit. Stale offer id after a counter is refused for both
  seats, then the counter is acceptable. Shared-border land taken
  since signing no longer counts, live border still breaks.
  `ceasefire_yield`: 0 in the signing round / secret / expired /
  partner dead, paid from the next round for a public pact.
  Joint-target collected settlement: one tried, one reachable breaker
  — tried party kept, breaker broken, both stakes to the tried party.
  **All passed, except finding 1 above.**
- **plague.py** — `take_armies` last-army rule by hand cases and a
  hypothesis property (30 examples); idle streak / level memory
  after a real try (2, then 4 lost); final-plague round counts the
  streak without a loss; final plague with one land each: all die,
  best-before (tie: lowest seat) wins, ranks 1/2/3, two survivors
  end pacts `last_two`. **All passed.**
- **victory.py** — domination only at round end; round-limit tie
  plays at most ten extra rounds, then the last player in turn order
  wins; ranks / scores checked by the referee in every game.
  **All passed.**
- **combat (in engine.py) / odds.py** — every roll's loss sum and
  sorted dice checked by the referee in every game; PLAN.md table
  for 3 v 2 and `capture_chance` 3 v 2 / 15 v 10 spot-checked, edge
  rules (`defenders <= 0` → 1.0, `attackers <= 0` / `max_loss <= 0`
  → 0.0); `odds` from four threads at once is consistent.
  **All passed.**
- **talk.py** — open talk blocks everything but reply/answer;
  counter chain of two offers blocks the third (only accept/refuse
  remain); text cleaning / truncation checked in probing; stale
  offers (above). **All passed.**
- **views.py** — secret pact hidden from a third seat and an
  outsider seat (seat 99), visible with stakes to the parties and
  the spectator; private message hidden from a third seat; fog:
  `clear_to` never leaks, roll `position` stripped, and a living
  former owner who still sees both lands sees the rolls but gets
  `armies: null` on `conquered` (visibility is recomputed after the
  conquest). **All passed.**
- **dice.py** — `SecretDice.roll` matches an independently recomputed
  HMAC-SHA256 stream byte for byte, including rejection of values
  ≥ 6 and resume from a position; fingerprint is SHA-256 of the key;
  bad key length and negative position refused. **All passed.**

## Unproven suspicions (not findings)

- **Fog: one `clear_to` for both lands of a fight.** A seat that sees
  only one of the two lands still gets no `roll`s and null numbers
  (probed for an outsider; the former-owner case above behaves
  exactly as CONTRACTS.md line 93 describes). Whether an attack
  should carry one `clear_to` per land is not asserted.
- **Pacts in a starting duel.** `on_last_two` is only called when an
  elimination leaves two players, so a 2-player game can sign a
  pact that runs to `last_round`. PLAN's "when only two players are
  left, all pacts end by themselves" is ambiguous for a game that
  starts with two. Not probed in this round.
- **Domination tie-break** on equal share and armies picks the
  lowest seat. PLAN pins a last-in-turn-order tie-break only for
  the round limit. Probed, not asserted.
- **`Game.attacks` in REINFORCE** returns chances on pre-placement
  free armies, unlike `plague.best_chance`. Whether `facts` should
  show post-placement odds is not stated. Not asserted.
- **Uncollected elimination sweeteners are not paid** when a pact is
  voided before turn end, whereas `on_last_two`, `end_early` and
  replacement pay gifts at once. Re-probed; an existing test
  (`test_on_eliminated_uncollected_lifts_partner_reservation_only`)
  pins the current behaviour, and whether a voided gift is lost is
  not pinned down by the docs. Not asserted.
- **A victim eliminated in the same attack that breaks their pact**
  keeps the credited reserve in state (the engine gives dead seats
  no reinforcement, so it is functionally lost, but the field is
  not zeroed). Not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `pacts.check_sources` in CONTRACTS.md shows four parameters; the
  implementation adds an optional `partner=None` used only for the
  `_freed` replacement calculation. The signature test checks the
  contract prefix; existing four-argument callers are unaffected.
- Concurrent `Game.act` calls on one `Game` are not locked
  (`SecretDice` position is not locked either); the runner holds a
  lock around every game touch in production. Runner is not a
  subject of this round.
- `SecretDice` accepts a bool `position` via `operator.index`
  (True → 1), and `roll(True)` rolls one die; no caller in `src/`
  passes bools. `below(1)` consumes nothing (pinned by an existing
  test); `ScriptedDice.below(1)` consumes a pick.
- `engine._act_attack` on a land whose owner is not `None` but whose
  army count is 0 (a hand-built state; the engine never creates one)
  rolls nothing and ends the attack uncaptured.
- `victory.check_end` with zero living players and no ranks assigns
  ranks by seat; production elimination paths set ranks first.
- `views._player_dict` / `views.facts` compute `next_loss` directly
  (`plague_first * plague_growth ** level`), unlike
  `plague.next_loss` (int, capped on overflow); only direct
  `Settings` bypassing `settings.make` / `check` can diverge.
- `plague.take_armies` / `end_turn` / `final_plague` with
  `dice=None` raise only when a loss is actually due; `Game` always
  passes a dice object. `plague.end_turn` does not reset
  `turn.captured` — `Game._start_turn` builds a fresh `Turn` for
  every turn, so direct repeated calls on one `Turn` are a probe
  artefact, not a game path.
- After a JSON round-trip, `Pact.terms["stakes"]` / `["sweeteners"]`
  keys are strings again (JSON), while `GameState.from_dict`
  normalises `Pact.stakes` / `sweeteners` to int keys; every reader
  of the terms (`bots._amount`, `llm/protocol`, `pacts._amounts`)
  accepts both. `model.py` is out of scope for this round.

## Contract reading

- **Signed-turn rule, `-1`:** a pact from an older save
  (`signed_turn == -1`) keeps the old rule — `tried_target` falls
  through to `real_try` whenever `signed_turn != state.turn_no`, and
  `-1` never equals a real `turn_no`. Read as decided (not a
  finding), even though the code does this for the whole life of the
  pact, not only "for that one turn": there is no load-time marker
  that could distinguish the first turn after a load.
- **Reachable:** read as "was within reach of the target", as
  PLAN.md puts it, not merely "was adjacent at a later `start_turn`"
  — that reading is what makes finding 1 a finding.
- **Presets:** quick / duel / standard / pure_strategy / snake_pit
  run on the small map with `territories` / `regions` overridden to
  12 / 3 (campaign needs 15 territories for 5 players and runs on
  generated worlds); `settings.check` allows the overrides used.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test checks the contract
  prefix, stripping `self` / `cls`).

## What became of the findings

Real, and fixed on 12-24: `pacts.sign` now records the target as within reach for the seat on turn, as long as attacks
are still possible in that turn (not in MOVE). The test had a wrong number of armies in one step and would have failed
without the fault as well; with that corrected it fails on the old code and passes on the new one.
