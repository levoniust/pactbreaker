# Attack review, round 21, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`,
and `odds.py` for the chances those use. Read `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`;
only the findings of `docs/ATTACK-REVIEW-20A.md` / `20B.md` were
consulted. No `src/` file was changed.

## Suite result

`tests/test_attack_review_21a.py`: **78 passed, 0 xfailed**, in about
4.5 s; slowest test 0.62 s. Every test is `@pytest.mark.timeout(30)`,
under 3 s, no ports (nothing listens), at most one test process was run
at a time. No live stream was read. Alongside, the untouched suites
`test_hunt`, `test_pacts`, `test_plague`, `test_victory`, `test_dice`,
`test_odds` (337 passed) and `test_engine`, `test_talk`, `test_views`,
`test_fog`, `test_pact_yield` (181 passed) still pass.

The referee in the test file is written from PLAN.md section 2 without
copying `src`: it rebuilds owners and armies only from the event stream
(`game_started`, `placed`, `roll`/`conquered`, `moved`, `armies_left`,
`black_death`, `final_plague`, `eliminated`), recomputes reinforcement
(territories/3, `ceil(region/2)` bonuses, escalation, ceasefire yield),
best chances and attack chances by its own dice-outcome enumeration,
idle counts, Black Death levels and `next_loss`, reserved armies and
free armies from pact allocations, kept/broken counters from pact
events, reserve movements from pact transitions, region scores,
elimination ranks (single and final-plague batches, by territories /
armies before the hit), and `game_over` winner and ranking. It compares
all of that after every act, and checks every contract signature of the
subjects. It plays **262 short referee games**: 120 bot games over all
six presets, 72 over all three win modes × fog on/off, 50 random-legal-
move games with stakes, sweeteners, secret and public pacts and
`pact_yield` on/off, and 20 pacifist / traitor / faker / defender
games. The referee caught three bugs in *itself* during development
(placement vs reinforcement turn detection, the dynamic last-army
rule, and reserve handling when a pact is collected and then voided
in one end-turn batch) and one real subtlety in the code under test
that is not a fault: a ceasefire broken by the attack itself has
already left `free_before`'s reserved armies, which the referee now
takes from the pre-batch pact snapshot.

## Findings

None. No suspicion was proved through the real code, so there are no
`pytest.mark.xfail(strict=True)` tests in this file and nothing to fix
in `src/`. The joint-target case from round 20A (an attack made
earlier in the turn in which a joint-target pact is signed counts for
that pact) is known and waiting for the owner; the referee does not
assert `tried` marking for that case, and it is not counted here.

## What was tried, and what came out

- **engine.py** — 262 referee games (above); failed acts changing
  nothing, including dice position and events; `ScriptedDice`
  exhaustion mid-attack rolling back state, events and the one roll
  left; empty-land capture with no dice and advance clamping (referee
  checks the last-roll minimum whenever no pact was reserved at
  attack start); move through own territories and enemy-blocked
  moves; placement and reinforcement dues; fallback in open talk
  (silence) and in MOVE (turn ends); `Game.new` dealing, `to_dict` /
  `from_dict` round-trip, `dice_revealed` last with a fingerprint that
  matches the revealed key. All passed.
- **pacts.py** — three pacts of different kinds between one pair
  co-exist and only the same kind replaces (with `offers_per_pact=4`
  for four offers in one turn, see Unproven); pact ending in the
  knockout turn (the eliminating attack breaks the ceasefire first,
  not a time end and not a void); stale offers refused and kept open
  (stake worn down, shared-border land changing owner); shared-border
  violation breaks at turn end; `ceasefire_yield` (public, earlier
  round only, distinct partners, partner alive); joint-target target
  eliminated credits the tried party and breaks nobody; end-pact by
  agreement returns collected stakes, pays the sweetener, no kept
  credit; `sign` with a bad second source changes nothing; odd
  terms refused (kinds, rounds, secret type, float stakes, extra
  seats, `max_stake`, empty borders, self-target, unknown
  `pact_id`, fields of other kinds). Referee checked reserved
  armies, collected amounts, kept/broken counters and reserves in
  all 262 games, including collected-then-voided pacts in one batch.
  All passed.
- **plague.py** — PLAN.md idle behaviour is checked by the referee
  in every game (idle, streak, `next_loss`, Black Death amount capped
  by total armies, dynamic last-army rule); `take_armies` last-army
  rule as a hypothesis property test (60 examples, `ScriptedDice`
  picks fixed); final plague with one land each (losses, ranks 1–3,
  winner) and all-die final plague (best-before wins, ranks by
  seat on a tie); `end_turn` with `dice=None` raises `RuleError`
  before changing the turn. All passed.
- **victory.py** — referee checked ranks, scores (territories +
  region bonuses), domination and round-limit only at round end
  (including the 10 extra tied rounds) in all win-mode games;
  `eliminate_many` batch ranks by territories/armies before the hit.
  All passed.
- **combat (in engine.py) / odds.py** — referee recomputed every
  roll's losses from the sorted dice (defender wins ties, defence
  dice count exact, attack dice count exact when nothing is
  reserved), every attack's chance from its own enumeration, and
  every `best_chance`. PLAN.md tables spot-checked, distribution
  sums, grid agreement with the independent enumeration up to
  8 v 5, scaled-down 10000 v 10000 in range, `capture_chance` /
  `expected_losses` from four threads at once. All passed.
- **talk.py** — open talk blocks everything but reply/answer;
  message and public-message limits; counter budgets (non-active
  counter costs no message, active counter costs one); text
  cleaning (control characters, direction marks, truncation to
  `message_length`); stale offer above. All passed.
- **views.py** — secret pact hidden from a third seat in `pacts`
  and `events`, visible with stakes to the parties and the
  spectator; public pact stakes only for parties; private message
  hidden, public message and `talked` visible to all; fog hides
  non-adjacent, non-partner lands; outsider seat 99 sees no counts
  and no secret pact; `own_events` renumbers without gaps; bool /
  float seats refused; a knocked-out-style fog check is covered by
  the referee's dead-seat handling. A living defender who still
  holds other land sees the rolls of a fight on a land they lost,
  but not the conquered `armies` or the `attack_ended` numbers —
  the current contract reading (see Contract reading). All passed.
- **dice.py** — same key/position gives the same stream, fingerprint
  is SHA-256 of the key, `below(1)` consumes nothing, `roll(0)`,
  bad key length/type, negative position, `below(0)`, `roll(-1)`,
  scripted rolls/picks out of range and exhaustion. All passed.

## Unproven suspicions (not findings)

- **Fog: attack events use one `clear_to` for both lands.** A seat
  adjacent to only one of `from`/`to` gets both numbers as `null`
  and no `roll`s, although the land it touches is visible to it.
  CONTRACTS says `clear_to` is "one list for each land where an
  event names several"; the `views.py` docstring says "one per
  *listed* land", and a `roll` is a fight, not two land numbers, so
  the whole-fight reading is plausible. Not asserted.
- **`offers_per_pact` counts per turn per pair, not per talk.**
  `Turn.offers_made` is never reset when a talk closes, so three
  accepted offers in one turn block a fourth, different pact to
  the same seat. PLAN says "after 3 offers on the same pact in one
  turn" and CONTRACTS "after `offers_per_pact` offers in one talk";
  whether a new talk resets the count is not pinned down. Not
  asserted (the three-pacts test sets `offers_per_pact=4`).
- **Pacts in a starting duel.** `on_last_two` is only called when
  an elimination leaves two players, so a 2-player game can sign
  pacts that run their course (yield is 0 there). PLAN's "when
  only two players are left, all pacts end by themselves" is
  ambiguous for a game that starts with two. Not asserted.
- **A knocked-out seat does not see other players' secret pacts**
  (`views._pact_shown`). The fog paragraph speaks of seeing every
  *count*; whether "see everything" covers secret pacts after
  elimination is not stated (as in round 20A). Not asserted.
- **Domination tie-break.** With equal share and armies,
  `victory._domination_winner` picks the lowest seat in both turn
  orders. PLAN pins a last-in-turn-order tie-break only for the
  round limit; domination's tie-break is not stated. Not asserted.
- **`Game.attacks` in REINFORCE** returns attacks with the
  pre-placement free armies and chance, not `free + armies_due`
  (unlike `plague.best_chance`). Whether `facts` should show
  post-placement odds is not stated. Not asserted.
- **`_break_pact` does not rewrite a broken pact's recorded
  stakes/sweeteners** to the amounts actually taken when a
  territory was worn down (the victim's reserve is the correct
  amount, as the referee checks). Display only; no later rule uses
  a broken pact's stakes. Not asserted.
- **An `accept` carrying spurious `terms`/`sources` fields is
  silently ignored** by `talk.answer` (the offer's terms are used),
  and zero-army source entries are refused by `check_sources`
  even though `talk.answer` has a special branch for them. The
  outcomes are harmless / consistent, so neither is asserted.
- **One-sided `shared_border` borders** are accepted (each named
  territory must be adjacent to the other party, but at least one
  per side is not required). Whether "at least one" is per side or
  total is ambiguous in CONTRACTS.md. Not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `ScriptedDice.below(1)` consumes a pick, `SecretDice.below(1)`
  consumes nothing. Production uses `SecretDice` only.
- `odds.capture_chance(True, 2)` is treated as `capture_chance(1, 2)`
  via `operator.index`; callers pass real ints.
- `plague.take_armies` with `dice=None` raises `AttributeError`;
  `plague.end_turn` / `final_plague` raise `RuleError` only when a
  loss is actually due and a player has armies. `Game` always
  passes a dice object.
- `engine._act_attack` on a land whose owner is not `None` but
  whose army count is 0 (a hand-built state; the engine never
  creates one) rolls nothing and ends the attack uncaptured.
- `Game.new` with direct `Settings` such as `start_armies=0` is
  accepted; `settings.make` / `check` refuse them.
- Concurrent `Game.act` calls on one `Game` are not locked
  (`SecretDice` position is not locked either); the runner holds
  a lock around every game touch in production, and `odds` was
  probed from four threads and is consistent. Runner is not a
  subject of this round.
- `views._attacks` (the fallback when a game has no `attacks()`
  method) excludes empty land; the production `Game` always has
  `attacks()`.
- `pacts._settle_joint_target`'s uncollected-with-breakers branch
  is only reachable by direct calls: in engine play a pact is
  collected at the first turn end, and a target eliminated in the
  signing turn settles with `allow_breaks=False`.

## Contract reading

- The fog paragraph was read with the round 20B resolution: a
  living player who has lost a land sees the rolls of that fight,
  but not how many armies moved in (the land is out of sight, and
  the board view hides the count too).
- The Black Death last-army rule was read dynamically, per pick:
  picks first reduce every territory above 1 down to 1, and only
  then may a last army go. That is what `take_armies` does, and
  PLAN's "while the player still has a territory with more than
  one" reads naturally that way.
- `pacts.check_sources` in CONTRACTS shows four parameters; the
  implementation adds an optional `partner=None` used only for
  the `_freed` replacement calculation. Existing four-argument
  callers are unaffected.
- Presets were exercised on the small map with `territories` /
  `regions` overridden to 12 / 3 and player counts that
  `settings.check` allows on it (campaign with 4 players, not 5);
  generated worlds were not used in the sweeps.

## What became of the findings

No findings: nothing in this round turned red, so there is no
xfail test to remove. The round 20A finding stays where it was —
an attack in the signing turn counts for a joint-target pact —
waiting for the owner's decision, and this round does not assert
either way.
