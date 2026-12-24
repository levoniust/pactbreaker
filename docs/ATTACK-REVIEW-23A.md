# Attack review, round 23, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`
and `odds.py` for the chances those use. Read `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`;
only the findings of `docs/ATTACK-REVIEW-22A.md` and
`docs/ATTACK-REVIEW-22B.md` were consulted. No `src/` file was changed.

## Suite result

`tests/test_attack_review_23a.py`: **37 passed** in about 3.9 s;
slowest test 1.29 s. Every test is `@pytest.mark.timeout(30)`, under
3 s, no ports (nothing listens), at most one test process was run at a
time. No live stream was read. Alongside, the untouched suites
`test_hunt`, `test_pacts`, `test_plague`, `test_victory`, `test_dice`,
`test_odds`, `test_engine`, `test_talk`, `test_views`, `test_fog`
still pass (471 passed). There are **no findings**: nothing proven
wrong, so no strict-xfail test was written. The round-22 findings are
both fixed and are re-checked as regressions below.

## Referee and game sweeps

The referee in the test file is written from PLAN.md section 2 and
CONTRACTS.md without copying `src/pactbreaker`: it rebuilds owners and
armies only from the event stream, recomputes reinforcement
(territories/3, region bonuses, escalation, reserve and ceasefire
yield), best chances and attack chances by its own dice-outcome
enumeration, idle counts, Black Death levels and `next_loss`, pact
settlement reserves from pact transitions (collection sweeteners,
stake returns, gifts, joint-target settlements), region scores,
elimination ranks (single and final-plague batches, by territories /
armies before the hit) and the `game_over` winner and ranking. It
compares all of that after every act, and checks every contract
signature of the subjects. It plays **353 short referee games**: 56
bot games over all six presets, 30 over all three win modes × fog
on/off, 26 random-legal-move games with stakes, sweeteners, secret
and public pacts and `pact_yield` on/off, 6 pacifist / traitor /
faker / defender games, 1 campaign game on a generated world, 150
short bot games and 90 short random-legal games with `pact_yield` on.
Three bugs in the referee itself were found and fixed during
development (event `seat` vs `data["seat"]` on `eliminated` /
`armies_left`, final-plague batch ranks, and armies-left amounts
merged across two pact transitions in one batch); none was a bug in
`src/`.

## Findings

None. Every suspicion that was probed either held or is listed as
unproven below.

## What was tried, and what came out

- **engine.py** — 353 referee games (above); failed acts changing
  nothing, including the dice rolls and event count, on eight illegal
  action shapes; `ScriptedDice` exhaustion mid-attack rolling back
  state, events and the rolls left; empty-land capture with no dice
  and `advance` clamped to all free armies; move path checks; placement
  and reinforcement dues; fallback in open talk (silenced by the
  addressed seat, then usable by the proposer), in REINFORCE and in
  MOVE; `Game.new` dealing (4 players × 3, no leftovers) and
  `to_dict` / `from_dict` round-trip; `dice_revealed` last with a
  fingerprint that matches the revealed key. All passed.
- **pacts.py** — pact ending in the knockout turn breaks by attack
  before the first roll (not void, not time), with the uncollected
  stake taken to the victim's reserve; three pacts of different kinds
  between one pair co-exist with distinct ids; stale offers refused
  and kept open for both a worn-down proposer and a worn-down
  acceptor, then acceptable once restored; replacement reusing the
  same uncollected stake leaves exactly one reservation; ceasefire
  yield 0 in the signing round and 1 from the next round; shared
  border captured land no longer counts (the round-22 fix, with the
  defender left holding another land); fallback with two caps on one
  land places on the safe land (the other round-22 fix); joint target
  knockout credits the attacker and ends the pact; `end_pact` by
  offer and accept; odd terms refused (kinds, rounds, secret type,
  float stakes, extra seats, duplicate or foreign borders, self
  target, fields of other kinds); secret pact ids unique and odd,
  public ids even; referee checked reserved armies, collected stakes
  and reserves in all 353 games. All passed.
- **plague.py** — idle behaviour checked by the referee in every
  game; `take_armies` last-army rule by hand cases and a hypothesis
  property (40 examples); `best_chance` is 100 % against empty land
  and lower against a named target; final plague with one land each:
  all die, best-before wins, ranks 1, 2, 3; `end_turn` in a
  final-plague round counts the idle streak without taking a loss
  (referee). All passed.
- **victory.py** — referee checked ranks, scores (territories +
  region bonuses), domination and round-limit only at round end in
  all win-mode games; round-limit tie plays at most ten extra rounds,
  then the last player in turn order wins. All passed.
- **combat (in engine.py) / odds.py** — referee recomputed every
  roll's losses from the sorted dice (defender wins ties, dice counts
  exact), every attack's chance and every `best_chance` by its own
  enumeration; PLAN.md table value for 3 v 2 spot-checked, distribution
  sums, edge rules, odds from several threads at once (300 v 300
  interleaved with 1 v 1, consistent). All passed.
- **talk.py** — open talk blocks everything but reply/answer;
  stale offers above; counter chain of three offers blocks the
  fourth; text cleaning (control characters, direction marks,
  truncation to `message_length`); public/private message visibility
  in events and views. All passed.
- **views.py** — secret pact hidden from a third seat and an
  outsider seat, visible with stakes to the parties and the
  spectator; public message and `talked` visible to all, private
  message hidden; fog hides non-adjacent, non-partner lands on the
  board and in events (attack_started / conquered / attack_ended
  numbers null for an outsider, no `roll` at all, and no `position`
  on a party's own rolls); `own_events` renumbers without gaps;
  `facts` under fog only reports neighbours' counts. All passed.
- **dice.py** — `SecretDice` `below` / `roll` sequence matches an
  independently recomputed HMAC-SHA256 stream byte for byte,
  including rejection cases and resume from a position; fingerprint
  is SHA-256 of the key; `below(1)` consumes nothing; bad key
  length, negative position and `below(0)` refused. All passed.

## Unproven suspicions (not findings)

- **Fog: attack events use one `clear_to` for both lands.** Re-probed:
  a seat owning only territory 3 sees territory 2 on the board
  (armies 3) but gets `armies` / `defenders` as `null` and no `roll`s
  in the 1 → 2 fight. CONTRACTS.md says `clear_to` is "one list for
  each land where an event names several"; the engine treats an
  attack as one fight. Not asserted.
- **Pacts in a starting duel.** `on_last_two` is only called when an
  elimination leaves two players, so a 2-player game can sign a
  ceasefire that is collected and runs to `last_round`. PLAN's "when
  only two players are left, all pacts end by themselves" is
  ambiguous for a game that starts with two. Not re-asserted.
- **A knocked-out seat does not see other players' secret pacts**
  (`views._pact_shown`). Fog speaks of seeing every *count*; PLAN's
  winning section says secrets are revealed only if no other person
  is still playing, which supports the current behaviour. Not
  asserted.
- **Domination tie-break** on equal share and armies picks the
  lowest seat. PLAN pins a last-in-turn-order tie-break only for the
  round limit. Not asserted.
- **`Game.attacks` in REINFORCE** returns attacks with the
  pre-placement free armies and chance, unlike
  `plague.best_chance`. Whether `facts` should show post-placement
  odds is not stated. Not asserted.
- **One-sided `shared_border` borders** are accepted. Whether
  "at least one" is per side or total is ambiguous in CONTRACTS.md.
  Not asserted.
- **An `accept` carrying spurious `terms` is silently ignored**, and
  an `end_pact` with zero amounts for a third seat is accepted. The
  outcomes are harmless / consistent, so neither is asserted.
- **Uncollected elimination sweeteners are not paid** when a pact is
  voided before turn end, whereas `on_last_two`, `end_early` and
  replacement pay gifts at once. Whether a voided pact's gift is lost
  is not pinned down. Not asserted.
- **The joint-target case from round 20A** (an attack made earlier
  in the turn in which a joint-target pact is signed counts for that
  pact) is known and waiting for the owner; the referee does not
  assert `tried` marking for that case, and it is not counted here.

## Remarks (inner functions, no production caller can pass these values)

- `ScriptedDice.below(1)` consumes a pick, `SecretDice.below(1)`
  consumes nothing. Production uses `SecretDice` only.
- `plague.take_armies` / `plague.end_turn` / `plague.final_plague`
  with `dice=None` raise `AttributeError` / `RuleError` only when a
  loss is actually due; `Game` always passes a dice object.
- `engine._act_attack` on a land whose owner is not `None` but whose
  army count is 0 (a hand-built state; the engine never creates one)
  rolls nothing and ends the attack uncaptured.
- `victory.check_end` with zero living players and no ranks assigns
  ranks by seat; production elimination paths set ranks first.
- `views._player_dict` / `views.facts` compute `next_loss` directly
  (`plague_first * plague_growth ** level`), unlike
  `plague.next_loss` (int, capped on overflow); only direct
  `Settings` bypassing `settings.make` / `check` can diverge.
- `views.view` raises `ValueError` for a bool / non-int seat while
  `views.facts` raises `RuleError`; both refuse the same inputs.
- `pacts.check_sources` in CONTRACTS.md shows four parameters; the
  implementation adds an optional `partner=None` used only for the
  `_freed` replacement calculation. Existing four-argument callers
  are unaffected.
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
- Presets were exercised on the small map with `territories` /
  `regions` overridden to 12 / 3 and player counts that
  `settings.check` allows on it (campaign on a generated world);
  generated worlds were otherwise not used in the sweeps.
- Every function named for this part in `CONTRACTS.md` exists with
  the given signature (the signature test checks the contract
  parameters as a prefix, so the optional `partner` above is
  allowed).

## What became of the findings

None this round. The two round-22 findings are strict regressions
now: `test_shared_border_captured_land_does_not_break` and
`test_fallback_two_shared_border_caps_chooses_safe_land`.

## What became of the findings

No findings. The tests stay in the suite.
