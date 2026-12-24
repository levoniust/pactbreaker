# Attack review, round 20, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`,
and `odds.py` for the chances those use. Read `docs/PLAN.md` sections 2
and 3, all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`;
only the findings of `docs/ATTACK-REVIEW-19A.md` / `19B.md` were
consulted. No `src/` file was changed.

## Suite result

`tests/test_attack_review_20a.py`: **36 passed, 1 xfailed (strict)**.
With `--runxfail` the one xfailed test fails on its assertion. The
sweeps play **270 short games** (48 bot games over six presets, 72 over
all three win modes × fog on/off, 90 random-legal-move games with
stakes, sweeteners, secret and public pacts and `pact_yield` on/off,
40 duels / no-pact / no-Black-Death games, 20 pacifist/traitor games),
checked after every event batch by the referee below. Total suite time
≈ 3.8 s; slowest test 1.42 s. Every test is `@pytest.mark.timeout(30)`
and under 3 s; no ports, no live streams, at most one test process was
run at a time. The 19A regressions (fog `clear_to` timing, re-staking
on replacement) are re-tested as passing tests.

The referee is written from PLAN.md section 2 without copying `src`:
its own shadow board driven only by the event stream; independent
reinforcement (placement dues, territories/3, `ceil(region/2)` bonuses,
escalation), best chances and attack chances by its own dice-outcome
enumeration (it caught two bugs in *itself* during development:
dice-count capping at free armies/defenders, and using the post-act
round instead of the event's round for the Final Plague), real-try /
idle counts, Black Death levels and `next_loss`, reserved armies
recomputed from pact allocations, collected-pact amounts against the
promised terms, region scores, elimination ranks (single and
final-plague batches, by territories/armies before the hit), and
`game_over` winner/ranking. It found no rule violation in any of the
270 games.

## Findings

### 1. A joint-target attack made before the pact was signed counts as tried

- **Where:** `src/pactbreaker/pacts.py` via `plague.end_turn`
  (`src/pactbreaker/plague.py:217-225`): `end_turn` marks every party
  of every *active* joint-target pact as `tried` whenever `real_try`
  against the target holds for the whole turn, including pacts signed
  only later in that same turn. `start_turn` does the mirror image
  correctly for `reachable` (it only fills pacts already active at the
  turn's start), so the pre-signing attacker is credited in `tried`
  but was never put in `reachable`.
- **Example:** seat 0 attacks seat 1 from territory 1 with scripted
  rolls 6,6,6 vs 1,1 and captures it, *then* offers a joint-target
  pact to seat 2 against seat 1 and the offer is accepted. At
  `end_turn`, `pact.tried == [0]` although the only attack against
  the target predates the promise. A party can therefore attack first
  and sign afterwards to claim kept credit, while the partner must
  still attack. The same marking also credits an attack made in the
  signing turn *before* the offer, not just the one above.
- **Why it is wrong:** a pact's obligations start when it is signed
  (a ceasefire break is only counted for attacks after signing,
  `pacts.on_attack`); an attack before the promise is not a real try
  "against the target" under the pact. PLAN.md (Pacts): "both promise
  to attack the same player within a number of rounds".
- **Severity:** low. One party can escape a joint-target break (and
  gain a kept credit) by attacking before signing; no armies are
  created or lost, and the pact still settles on schedule.
- **Suggested fix:** only mark `tried` for attacks made while the
  pact is active — e.g. mark it in `_finish_attack` when the pact is
  already active at attack time, or snapshot
  `captured_from` / `fail_by_target` at signing and require a real
  try beyond that snapshot at `end_turn`. Keep `reachable` as is.
- **Test:** `test_finding_joint_target_pre_signing_attack_not_credited`
  (strict xfail; fails with `pact.tried == [0]` on current code).

## What was tried, and what came out

- **engine.py** — 270 referee games (above); hand tests for failed
  acts changing nothing including dice position, empty-land capture
  with no dice and advance clamping, same-turn ceasefire break
  (stake taken before the first roll, victim's reserve, attack
  proceeds), move through own territories and enemy-blocked moves,
  placement / reinforcement dues, fallback silence and idle counting,
  `Game.new` dealing and `dice_revealed` last. All passed.
- **pacts.py** — three pacts of different kinds between one pair
  co-exist and only the same kind replaces (public → secret
  successor ends as `agreed`); pact ending in the knockout turn
  (ceasefire in its `last_round` breaks on the eliminating attack,
  not by time; joint-target target eliminated *after* signing
  credits the attacker, nobody breaks); joint-target settlement
  (collected, one tried / one reachable breaker, target eliminated),
  shared-border violation before collection, `ceasefire_yield`
  (public / earlier round only, distinct partners), replacement
  re-staking the same uncollected armies (19A regression, passing),
  secret pact ids unique, odd and per-pair, conflict warning only to
  the conflicted party, `end_pact` by agreement returning collected
  stakes. All passed apart from Finding 1.
- **plague.py** — PLAN.md idle example (0, 2, 4, real try, 0, 0, 8)
  reproduced exactly; `take_armies` last-army rule including a
  hypothesis property test; final plague with one land each (all
  fall, best-before wins, ranks 1–3); referee checked idle counts,
  levels, `next_loss`, best chances and attack chances in all 270
  games. All passed.
- **victory.py** — `eliminate_if_empty` ranks, `eliminate_many`
  batch ranks by territories/armies before the hit (all die: best by
  armies wins), domination and round-limit only at round end,
  score = territories + `ceil(region/2)` bonuses (referee). All
  passed.
- **combat (in engine.py) / odds.py** — roll losses follow sorted
  dice, defender wins ties, `stop_when_armies_left`, advance clamped
  into range, empty land without dice, ceasefire break before the
  first roll. Referee recomputed every roll's losses and every
  attack's chance; PLAN.md tables (3v2 etc.), roll-distribution
  sums and grid agreement with the independent enumeration, and
  `capture_chance` from four threads at once. All passed.
- **talk.py** — stale offer (acceptor's land worn down after the
  offer: accept refused, offer stays open, refuse then works);
  open talk blocks attacks; message and public-message limits;
  counter budgets (third counter refused at `offers_per_pact=2`,
  non-active counter costs no message); private/public visibility of
  `talked`/`message`/`reply`/`offer`/`answer`. All passed.
- **views.py** — secret pact hidden from a third seat in `pacts`
  and `events`, visible with stakes to the parties and the
  spectator; fog hides non-adjacent, non-partner lands and other
  seats' reserves, `facts` of a third seat mentions no pact, dice
  key never in the spectator view; knocked-out seats see the
  conquered / black-death / final-plague numbers of their own loss
  (19A regressions, passing); outsider seat 99 sees no counts,
  bool/float seats rejected. All passed.
- **dice.py** — same key/position gives the same stream, fingerprint
  is SHA-256 of the key, `below(1)` consumes nothing, scripted-dice
  exhaustion in an attack leaves state, events and the scripted
  rolls exactly as before (atomic rollback). All passed.

## Unproven suspicions (not findings)

- **Domination tie-break.** With two players tied on share and
  armies, `victory._domination_winner` picks the lowest seat in
  both turn orders. PLAN.md pins a last-in-turn-order tie-break only
  for the round limit; domination's tie-break is not stated, so
  this was not asserted.
- **`_break_pact` does not rewrite a broken pact's recorded
  stakes/sweeteners** to the amounts actually taken when a
  territory has been worn down (the victim's reserve is the correct
  amount). As in round 19A: no later rule uses a broken pact's
  stakes and CONTRACTS.md does not require the rewrite. Display
  only.
- **One-sided `shared_border` borders** are accepted (each named
  territory must be adjacent to the other party, but at least one
  per side is not required). Whether "at least one" is per side or
  total is ambiguous in CONTRACTS.md.
- **A knocked-out seat does not see other players' secret pacts**
  (`views._pact_shown`). The fog paragraph speaks of seeing every
  *count*; whether "see everything" also covers secret pacts after
  elimination is not stated.
- **An `accept`/`refuse` carrying spurious `terms`/`sources`
  fields is silently ignored** by `talk.answer` (the offer's terms
  are used). Harmless in effect.
- **`Game.attacks` in REINFORCE** returns attacks with the
  pre-placement free armies and chance, not `free + armies_due`
  (unlike `plague.best_chance`). Whether `facts` should show the
  post-placement odds is not stated in CONTRACTS.md.
- **Voided uncollected pacts keep sweeteners on the board**
  (reservation lifted, not paid) when a party is eliminated in the
  signing turn. The contract pins only stake handling for
  elimination, so this was not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `plague.end_turn` / `final_plague` with `dice=None` raise
  `RuleError` only after computing losses; `Game` always passes a
  dice object.
- `engine._act_attack` on a land whose owner is not `None` but whose
  army count is 0 (a hand-built state; the engine never creates
  one) rolls nothing and ends the attack un-captured.
- `Game.new` with `Settings.start_armies=0`, `territory_divisor=0`
  or fewer than 3 territories per player is accepted directly;
  `settings.make`/`check` refuse them.
- `SecretDice` position is not locked; `Runner` holds a lock around
  every game touch, so concurrent `act` calls on one game do not
  occur in production. `odds` was probed from four threads and is
  consistent.
- `ScriptedDice` exhaustion raises `ValueError`, not `RuleError`;
  that is a test-harness error, not a refused request, and the
  atomic wrapper restores state and dice.

## Contract reading

- `docs/CONTRACTS.md`'s fog paragraph ("knocked-out seats … see
  everything") was read as *every count*, including the numbers of
  events that caused their elimination — as in round 19A. Those
  cases now pass.
- A joint-target promise was read as binding only from signing,
  by analogy with ceasefire breaks, hence Finding 1. If the
  intended reading is that any real try in the signing round
  counts, Finding 1 should be downgraded, not dismissed: the
  `reachable`/`tried` asymmetry at signing is observable either
  way.
- Presets were exercised on the small map with player count and
  territory/region counts overridden to match it (`settings.make`
  itself is not a subject of this round); generated worlds were
  not used in the sweeps.

## What became of the finding

Not changed: whether an attack in the signing turn, made before the signature, counts for a joint target is a question
of the pact rules that docs/PLAN.md does not settle. It waits for the owner's decision about the pact rules (gate A4).
The test states what the game does today.
