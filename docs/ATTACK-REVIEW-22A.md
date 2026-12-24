# Attack review, round 22, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`,
and `odds.py` for the chances those use. Read `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`;
only the findings of `docs/ATTACK-REVIEW-21A.md` / `21B.md` were
consulted. No `src/` file was changed.

## Suite result

`tests/test_attack_review_22a.py`: **79 passed, 2 xfailed (strict)**,
in about 4.0 s; slowest test 0.61 s. Every test is
`@pytest.mark.timeout(30)`, under 3 s, no ports (nothing listens), at most
one test process was run at a time. No live stream was read. Alongside,
the untouched suites `test_hunt`, `test_pacts`, `test_plague`,
`test_victory`, `test_dice`, `test_odds` (337 passed) and `test_engine`,
`test_talk`, `test_views`, `test_fog`, `test_pact_yield`,
`test_attack_review_21a` (259 passed) still pass. Both xfails fail on
their intended assertion under `--runxfail` (pact `broken` instead of
`active`; fallback places on territory 1 instead of 0).

The referee in the test file is written from PLAN.md section 2 and
CONTRACTS.md without copying `src/pactbreaker`: it rebuilds owners and
armies only from the event stream (`game_started`, `placed`, `roll` /
`conquered`, `moved`, `armies_left`, `black_death`, `final_plague`,
`eliminated`), recomputes reinforcement (territories/3, `ceil(region/2)`
bonuses, escalation, ceasefire yield), best chances and attack chances
by its own dice-outcome enumeration, idle counts, Black Death levels and
`next_loss`, reserved armies from pact allocations, kept/broken counters
from pact events, reserve movements from pact transitions (collection
sweeteners credited at batch start, stake returns and gifts per pact
ending, joint-target settlements by `tried` / `reachable`), region
scores, elimination ranks (single and final-plague batches, by
territories / armies before the hit), and `game_over` winner and ranking.
It compares all of that after every act, and checks every contract
signature of the subjects. It plays **262 short referee games**: 120 bot
games over all six presets, 72 over all three win modes × fog on/off,
50 random-legal-move games with stakes, sweeteners, secret and public
pacts and `pact_yield` on/off, and 20 pacifist / traitor / faker /
defender games. The referee caught one bug in *itself* during
development: a final-plague batch credits a partner's stake when the
first mate's `pact_ended` is emitted, before the second mate's
`eliminated` event — the referee now checks that sequentially, not
against the final alive set.

## Findings

### 1. The fallback breaks a shared-border pact when two pacts cap the same land

- **Where:** `src/pactbreaker/engine.py:293-301`
  (`Game._most_threatened`), used by `Game._fallback`.
- **Example:** seat 0 owns territories 0 and 1; seat 1 owns 2; seat 2
  owns 4. Seat 0 signs a `shared_border` pact with seat 1 capping
  territory 1 at 2, then one with seat 2 capping the same territory at
  5. Territory 1 has 2 armies, territory 2 has 10, territory 4 has 3,
  and 1 army is due. `game.fallback(0, "timeout")` places the army on
  territory 1 (2 + 1 = 3, over the cap of 2), and the turn-end
  `shared_border` check breaks the first pact. Signed in the reverse
  order, the same fallback places on territory 0 and no pact breaks.
- **Why it is wrong:** `_most_threatened` collects the caps into a
  dict `{t: p.terms["max_armies"] ...}`, so the last-signed pact for a
  land silently overwrites the others. PLAN.md section 2 (fallback):
  armies are placed "on the most threatened border territory without
  breaking a pact", and the docstring of `_most_threatened` says the
  same, "unless there is no other". Here a safe land (territory 0)
  exists, and the fallback breaks a pact through no choice of the
  player — the pact is broken on the public record and its stake is
  forfeited, for a failed or timed-out answer.
- **Severity:** low-medium. It only fires on the fallback path, but
  then it is a rule violation with a permanent public record and a
  lost stake. It depends on signing order, which neither player can
  see as a risk.
- **Suggested fix:** keep every cap per land (a list, or the minimum)
  and treat the land as breaking when `armies + due` exceeds *any* of
  them.
- **Test:** `test_fallback_two_shared_border_caps_chooses_safe_land`
  (strict xfail; a single-cap control test passes).

### 2. A shared-border pact breaks when a land is taken later

- **Where:** `src/pactbreaker/pacts.py:561-571` (`on_turn_end`): a
  violation is any named border territory with `state.owner[tid] ==
  seat` and `armies > max_armies` at the end of `seat`'s turn.
- **Example:** through the real engine, seat 0 signs a `shared_border`
  pact with seat 1, `max_armies` 2, `borders` [1, 2] (territory 1
  seat 0's, territory 2 seat 1's). Seat 0 attacks territory 2, takes
  it with the default advance (5 armies in). At the end of the turn the
  pact is `broken` by seat 0, although seat 0's own border territory
  (1) holds only 1 army.
- **Why it is wrong:** PLAN.md section 2, shared border: "if one of
  the named territories **you still own** holds more than N armies at
  the end of your own turn. **Territories taken later do not count.**"
  Territory 2 was not seat 0's when the pact was signed; taking it
  later must not count against seat 0. With the default advance (all
  free armies) leaving more than N on a captured land is almost
  automatic, so a `shared_border` pact is nearly unkeepable as soon as
  either side attacks the other's named border land. The check is
  also asymmetric: once the land changes hands, the original owner is
  no longer checked on it, but the capturer is.
- **Severity:** medium. A normal attack, not a deliberate breach of
  the cap on one's own border, forfeits the pact and its stake.
- **Suggested fix:** record the signing-time owner of each border
  territory when the pact is signed (a new `Pact` field or a snapshot
  stored with the pact) and only check territories whose signing
  owner is the checking seat and which that seat still owns. The
  current `Pact` model stores no such snapshot, so the fix needs one.
- **Test:** `test_shared_border_captured_land_does_not_break`
  (strict xfail; a control test that a land lost to a third player
  does not break the pact passes).

## What was tried, and what came out

- **engine.py** — 262 referee games (above); failed acts changing
  nothing, including dice position and events; `ScriptedDice`
  exhaustion mid-attack rolling back state, events and the one roll
  left, both plain and after a ceasefire break; empty-land capture
  with no dice and advance clamped to all free armies; move through
  own territories and a no-path move refused; placement and
  reinforcement dues; fallback in open talk and in MOVE; `Game.new`
  dealing, `to_dict` / `from_dict` round-trip, `dice_revealed` last
  with a fingerprint that matches the revealed key. All passed except
  Finding 1.
- **pacts.py** — three pacts of different kinds between one pair
  co-exist under the default `offers_per_pact=3`, with distinct ids;
  pact ending in the knockout turn (the eliminating attack breaks the
  ceasefire first, not a time end and not a void); stale offers
  refused and kept open (proposer's stake worn down, and accepter's
  stake worn down); shared-border violation breaks at turn end and a
  land lost to a third player does not count; `ceasefire_yield`
  (public, earlier round only, partner alive); joint-target target
  eliminated credits the tried party and breaks nobody; `sign` with a
  bad second source changes nothing; odd terms refused (kinds,
  rounds, secret type, float stakes, extra seats, `max_stake`, empty
  borders, self-target, unknown `pact_id`, fields of other kinds).
  The referee checked reserved armies, collected amounts, kept/broken
  counters and reserves in all 262 games. All passed except
  Finding 2.
- **plague.py** — idle behaviour checked by the referee in every
  game; `take_armies` last-army rule as a hypothesis property test
  (40 examples); final plague with one land each and all-die (best
  before wins); `end_turn` in a Final Plague round counts the idle
  streak without taking a loss; `end_turn` with `dice=None` raises
  `RuleError` before changing the turn. All passed.
- **victory.py** — referee checked ranks, scores (territories +
  region bonuses), domination and round-limit only at round end
  (including the 10 extra tied rounds) in all win-mode games;
  `eliminate_many` batch ranks by territories/armies before the hit.
  All passed.
- **combat (in engine.py) / odds.py** — referee recomputed every
  roll's losses from the sorted dice (defender wins ties, dice counts
  exact when nothing is reserved), every attack's chance from its own
  enumeration, and every `best_chance`. PLAN.md table value for 3 v 2
  spot-checked, distribution sums, grid agreement with the independent
  enumeration up to 8 v 5, scaled-down 10000 v 10000 in range, odds
  from several threads at once, and `capture_chance` order
  independence: interleaving 300 v 300 and 1 v 1 calls did not change
  earlier results. All passed.
- **talk.py** — open talk blocks everything but reply/answer;
  stale offers above; text cleaning (control characters, direction
  marks, truncation to `message_length`); three pacts in one turn
  (see above); offer budget stays per turn per pair, as pinned by
  `test_fresh_offer_blocked_after_offer_limit_in_turn`. All passed.
- **views.py** — secret pact hidden from a third seat in `pacts`
  and `events`, visible with stakes to the parties and the
  spectator; public pact stakes only for parties; private message
  hidden, public message and `talked` visible to all; fog hides
  non-adjacent, non-partner lands; outsider seat 99 sees no counts
  and no secret pact; `own_events` renumbers without gaps; bool /
  float seats refused. All passed.
- **dice.py** — same key/position gives the same stream, position
  resume mid-block gives the next roll of a fresh stream, fingerprint
  is SHA-256 of the key, `below(1)` consumes nothing, `roll(0)`,
  bad key length/type, negative position, `below(0)`, `roll(-1)`,
  scripted rolls/picks out of range. All passed.

## Unproven suspicions (not findings)

- **Fog: attack events use one `clear_to` for both lands.** A seat
  adjacent to only the target (probed: seat 2 owning only territory 3
  in a 1 → 2 fight) gets both `armies` and `defenders` as `null` and
  no `roll`s, although it sees the target on the board. CONTRACTS
  says `clear_to` is "one list for each land where an event names
  several"; the engine treats an attack as one fight. Not asserted.
- **Pacts in a starting duel.** `on_last_two` is only called when an
  elimination leaves two players, so a 2-player game can sign a
  ceasefire that is collected and runs to `last_round` (probed:
  active through round 1). PLAN's "when only two players are left,
  all pacts end by themselves" is ambiguous for a game that starts
  with two. Not asserted.
- **A knocked-out seat does not see other players' secret pacts**
  (`views._pact_shown`). Fog speaks of seeing every *count*; PLAN's
  winning section says secrets are revealed only if no other person
  is still playing, which supports the current behaviour. Not
  asserted.
- **Domination tie-break.** With equal share and armies,
  `victory._domination_winner` picks the lowest seat in both turn
  orders (probed: order [0, 1, 2] picks seat 0). PLAN pins a
  last-in-turn-order tie-break only for the round limit. Not asserted.
- **`Game.attacks` in REINFORCE** returns attacks with the
  pre-placement free armies and chance (probed: due 3, `free` 2), not
  `free + armies_due` (unlike `plague.best_chance`). Whether `facts`
  should show post-placement odds is not stated. Not asserted.
- **One-sided `shared_border` borders** are accepted (probed:
  `borders` [1] only, or [2] only). Whether "at least one" is per
  side or total is ambiguous in CONTRACTS.md. Not asserted.
- **An `accept` carrying spurious `terms` is silently ignored**
  (probed: rounds 99, secret flipped — the offer's terms are signed),
  and an `end_pact` with zero amounts for a third seat is accepted.
  The outcomes are harmless / consistent, so neither is asserted.
- **Uncollected elimination sweeteners are not paid** (probed: pact
  voided before turn end, sweetener armies stay on the giver's
  board), whereas `on_last_two`, `end_early` and replacement pay
  gifts at once. Whether a voided pact's gift is lost is not pinned
  down. Not asserted.
- **The joint-target case from round 20A** (an attack made earlier
  in the turn in which a joint-target pact is signed counts for that
  pact) is known and waiting for the owner; the referee does not
  assert `tried` marking for that case, and it is not counted here.

## Remarks (inner functions, no production caller can pass these values)

- `ScriptedDice.below(1)` consumes a pick, `SecretDice.below(1)`
  consumes nothing. Production uses `SecretDice` only.
- `victory.check_end` with zero living players and no ranks assigns
  ranks by seat; production elimination paths set ranks (or promote
  a final-plague survivor) first.
- `views._player_dict` / `views.facts` compute `next_loss` directly
  (`plague_first * plague_growth ** level`), unlike
  `plague.next_loss` (int, capped on overflow); only direct
  `Settings` bypassing `settings.make` / `check` can diverge.
- `plague.take_armies` with `dice=None` raises `AttributeError`;
  `plague.end_turn` / `final_plague` raise `RuleError` only when a
  loss is actually due and a player has armies. `Game` always passes
  a dice object.
- `engine._act_attack` on a land whose owner is not `None` but whose
  army count is 0 (a hand-built state; the engine never creates one)
  rolls nothing and ends the attack uncaptured.
- Concurrent `Game.act` calls on one `Game` are not locked
  (`SecretDice` position is not locked either); the runner holds a
  lock around every game touch in production, and `odds` was probed
  from several threads and is consistent. Runner is not a subject of
  this round.

## Contract reading

- The fog paragraph was read with the round 20A/20B resolution: an
  attack event is one fight with one `clear_to`; per-land lists
  apply to `placed`, `game_started`, `armies_left`, `black_death`
  and `final_plague`.
- The Black Death last-army rule was read dynamically, per pick:
  picks first reduce every territory above 1 down to 1, and only
  then may a last army go.
- `pacts.check_sources` in CONTRACTS shows four parameters; the
  implementation adds an optional `partner=None` used only for the
  `_freed` replacement calculation. Existing four-argument callers
  are unaffected.
- Presets were exercised on the small map with `territories` /
  `regions` overridden to 12 / 3 and player counts that
  `settings.check` allows on it (campaign with 4 players, not 5);
  generated worlds were not used in the sweeps.

## What became of the findings

Open: Findings 1 and 2 are strict xfails in
`tests/test_attack_review_22a.py` and will turn red the moment the
code is fixed, at which point the marks must come off.

## What became of the findings

Both fixed on 12-24. A pact remembers which named lands have changed hands since the signing (`Pact.taken`); they no longer
count, for nobody. The fallback uses the smallest number when several pacts name one land.
