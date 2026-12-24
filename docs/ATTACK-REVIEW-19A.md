# Attack review, round 19, part A (rules)

Second reader, back end only (never `src/pactbreaker/web`). Subjects:
`engine.py` (combat included — there is no separate `combat.py`),
`pacts.py`, `plague.py`, `victory.py`, `talk.py`, `views.py`, `dice.py`.
Read `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`, then
`src/pactbreaker/model.py`; only the findings of
`docs/ATTACK-REVIEW-18A.md` / `18B.md` were consulted (worlds/settings and
scores/tournaments — none of them overlap these subjects). A suspicion
became a finding only when a strict xfail test below proves it through the
real code.

## Suite result

`tests/test_attack_review_19a.py`: **15 passed, 4 xfailed (strict)**.
With `--runxfail` all four fail on their assertions. The sweeps play
**224 short games** (48 bot games over all three win modes × fog on/off,
80 random-legal-move games with fog/yield/stakes on and off, 6 preset
games, 60 pact-bot games with stakes, sweeteners and `pact_yield=2`, 30
duels), checking after every event with an independent referee (see
below). Total suite time ≈ 1.8 s; slowest test 0.77 s. Every test is
`@pytest.mark.timeout(30)` and under 3 s; no ports, no live streams.

The referee is written from PLAN.md section 2 without copying `src`:
its own shadow board driven only by the event stream; independent
reinforcement (territories/3, ceil(region size/2) bonuses, escalation,
ceasefire yield), starting-pool dues, best chances and attack chances by
brute-force dice enumeration for small battles, real-try/idle counts,
plague levels and `next_loss`, reserved armies and `free_armies`, pact
last-rounds and one-per-kind-per-pair, elimination ranks (single and
final-plague batches, by territories/armies before the hit), and
`game_over` winner/ranking. It caught four bugs in *itself* during
development (turn_started board timing, final-plague levels, void vs
ended pacts, batch ranks); the corrected referee then found no rule
violation in any of the 224 games.

## Findings

### 1. Fog: an eliminated defender loses the numbers of the conquest that eliminated them

- **Where:** `src/pactbreaker/engine.py:62-75` (`_fog_clear_to`, called
  from `_make_emit` at `engine.py:91-92` at emit time), with
  `src/pactbreaker/views.py:69-84` (`_visible_for` / `fog_clear_to`).
- **Example:** fog on, seat 1 owns only territory 1 (armies 1), seat 0
  attacks from 0 with scripted rolls 6 vs 1 and takes it. Raw events:
  `conquered` / `attack_ended` carry `clear_to [0, 2]` — seat 1 is
  missing. `views.events_for(events, 1)` therefore returns
  `conquered: {"armies": null}` and `attack_ended: {"lost": null,
  "killed": null, ...}` for the seat that just lost the land.
- **Why it is wrong:** `fog_clear_to` is computed *after* the owner
  transfer, when the defender owns nothing, so `_visible_for(defender)`
  is empty. CONTRACTS.md (Events, fog paragraph; `views.py` contract)
  says knocked-out seats see every count. The rolls before the conquest
  are visible (defender still owned the land); only `conquered` and
  `attack_ended`, emitted after the transfer, are redacted.
- **Severity:** low–medium. Display only — the board view for a dead
  seat shows all counts — but the event history (replay, `own_events`)
  hides from a player exactly the numbers of their own elimination.
- **Suggested fix:** compute `clear_to` for `conquered`/`attack_ended`
  before changing `state.owner[dst]` (capture it before the transfer and
  pass it to `emit`), or always add `previous_owner` / the defender to
  the clear list for those two event types.
- **Test:** `test_finding_fog_conquered_last_land_defender_sees_numbers` (strict xfail).

### 2. Fog: a Black Death victim whose last land empties loses their own loss

- **Where:** same root cause, `engine.py:62-75` — `black_death` is
  emitted in `plague.py` only after `_apply_losses` has set the emptied
  land's owner to `None`.
- **Example:** fog on, `idle_turns=1`, `plague_first=2`, seat 0 owns
  only territory 0 (2 armies after placing). An idle turn empties it.
  Raw `black_death` is `{"loss": 2, "territories": [[0, 2]]}` with
  `clear_to [[1]]`. `views.events_for(events, 0)` returns
  `{"loss": null, "territories": []}` for the victim (seat 1, a
  neighbour, correctly sees it; seat 2 is correctly redacted).
- **Severity:** low. Same class as Finding 1; the victim's own loss and
  land are hidden from their own event history.
- **Suggested fix:** capture the affected seat's visibility before
  applying the losses (e.g. compute `clear_to` from the pre-loss board,
  or always include `data["seat"]` for `black_death`).
- **Test:** `test_finding_fog_black_death_last_land_victim_sees_loss` (strict xfail).

### 3. Fog: final-plague victims with one land each lose the territories breakdown

- **Where:** same root cause — `plague.final_plague` applies all losses
  before `engine.py`'s emit computes `clear_to` per land.
- **Example:** fog on, final plague round 1, each seat has exactly one
  land (3 armies after placing), `plague_first=3`: all three lands
  empty, all seats fall, best-before (lowest seat) wins. For seat 0,
  `views.events_for` gives `final_plague` with `losses {0: 2→3 …}`
  (the own-total special case in `views._covered` does preserve the
  total) but `territories: []` — the breakdown naming their own land
  is gone. Same for seats 1 and 2.
- **Severity:** low. The total survives via `losses`; the per-land
  breakdown does not, for exactly the players the event is about.
- **Suggested fix:** as Finding 2 — include each affected seat in the
  `clear_to` list for the lands they owned before the hit.
- **Test:** `test_finding_fog_final_plague_one_land_victims_see_territories` (strict xfail).

### 4. Replacing an uncollected pact cannot re-stake the same armies

- **Where:** `src/pactbreaker/pacts.py:402-406` (`sign` calls
  `check_sources` for both parties *before* `_replace` ends the old
  pact at `pacts.py:362-367`); the reservation check is
  `pacts.py:314-318`.
- **Example:** seat 0 stakes 2 from territory 0 (armies 5) and seat 1
  stakes 1 + sweetener 1 from territory 2 (armies 4) in a ceasefire.
  Signing a replacement ceasefire in the same turn, staking the very
  same armies, raises `RuleError: territory 2 would keep fewer than 1
  army besides reservations` — even though the old pact's reservation
  would be lifted by the replacement. (Seat 0's land passes exactly;
  seat 1's fails because the old stake and sweetener are still counted.)
  The atomic `Game._run_atomic` rollback means the engine path leaves
  no half-signed state, but the replacement itself is refused.
- **Why it is wrong:** PLAN.md (Pacts): signing a new pact of the same
  kind "replaces the old one … the old one's stakes are returned" —
  an uncollected stake is returned by lifting the reservation, so the
  armies are free to be re-staked. After the first turn ends the old
  pact is collected and the problem disappears, so only same-turn
  replacements (offer → accept → offer again to the same partner,
  within `offers_per_pact`) hit it.
- **Severity:** low–medium. A legitimate negotiation move is refused
  with a misleading message; players must wait a turn or stake less.
- **Suggested fix:** validate the new sources ignoring the reservations
  of the old pact(s) that this signing will replace (e.g. check sources
  against a reserved-count that excludes same-pair/same-kind active
  pacts), then replace as now. Keep the check-before-replace order so a
  refused signing still changes nothing.
- **Test:** `test_finding_replacement_can_restake_same_uncollected_armies` (strict xfail).

## What was tried, and what came out

- **engine.py** — 224 referee games (above); hand tests for failed acts
  changing nothing including dice position, empty-land advance clamping,
  same-turn ceasefire break (stake taken before the first roll, victim's
  reserve, attack proceeds), move leaving one army, placement/
  reinforcement due. All passed. `Game.new` dealing, `_end_turn_sequence`
  order (plague → pacts → eliminations → round end → final plague),
  domination/round-limit only at round end, fallback placement, talk
  budgets and offer limits (third offer refused at `offers_per_pact=2`,
  counters by the non-active player cost no message) all checked by hand
  and by the referee.
- **pacts.py** — three pacts of different kinds between one pair co-exist
  and only the same kind replaces; pact ending in the knockout turn
  (void, dead stake destroyed, partner stake back, rank 4); joint-target
  settlement (tried/reachable/both-break, collected and uncollected),
  shared-border violation before collection, `ceasefire_yield` via
  referee reinforcement checks; secret-pact id numbering and public →
  secret successor visibility (existing tests + referee). All passed,
  apart from Finding 4.
- **plague.py** — PLAN.md idle example (0, 2, 4, real try, 0, 0, 8)
  reproduced exactly with a captured attack as the real try; last-army
  rule of `take_armies`; final plague with one land each (all fall,
  best-before wins, ranks 1–3); referee checked idle counts, levels,
  `next_loss`, best chances and attack chances in all 224 games. All
  passed.
- **victory.py** — `eliminate_if_empty` ranks, `eliminate_many` batch
  ranks by territories/armies before the hit, round-limit extra rounds
  (round 14 tied → no decision, round 15 → last in turn order wins),
  domination only at round end, score = territories + ceil(region/2)
  bonuses (referee). All passed.
- **combat (in engine.py)** — roll losses follow sorted dice, defender
  wins ties, `stop_when_armies_left`, advance clamped into range, empty
  land without dice, ceasefire break before the first roll. Referee
  recomputed every roll's losses and every attack's chance. All passed.
- **talk.py** — stale offer (acceptor's land worn down after the offer:
  accept refused, offer stays open, refuse then works); message and
  public-message limits; counter budgets; private/public visibility of
  `talked`/`message`/`reply`/`offer`/`answer`; atomicity of failed
  offers. All passed.
- **views.py** — secret pact hidden from the third seat in both
  `pacts` and `events`, visible with stakes to the parties and to the
  spectator; fog hides non-adjacent, non-partner lands; `facts` of a
  third seat mentions no pact; dice key never in the spectator view.
  All passed apart from Findings 1–3 (fog `clear_to` timing).
- **dice.py** — same key/position gives the same stream, fingerprint is
  SHA-256 of the key, `below(1)` consumes nothing, roll-distribution
  sums to 1 and matches the PLAN.md 3v2 table, `capture_chance(3, 2)`
  ≈ 65.6 %. All passed.

## Unproven suspicions (not findings)

- **`_break_pact` does not rewrite the pact's recorded stakes/sweeteners
  to the amounts actually taken** when a territory has been worn down
  (record keeps the promised 2, only 1 leaves the board, victim's
  reserve is the correct 1). `_collect` and `_settle_joint_target` do
  rewrite them. No later rule uses a broken pact's stakes, so this is
  display-only, and CONTRACTS.md does not say the record must be
  rewritten on a break — left unproven.
- **One-sided `shared_border` borders** (only one party's lands named)
  are accepted. CONTRACTS.md says "territory ids of both sides, at
  least one" — ambiguous whether "at least one" is per side or total;
  PLAN.md says "both keep at most N armies on each of the border
  territories named". Not proved either way.
- **`views` hides other players' secret pacts from a knocked-out seat**
  (only parties and spectators see them). The fog paragraph speaks of
  seeing every *count*; whether "see everything" also covers secret
  pacts after elimination is not stated in PLAN.md/CONTRACTS.md.
- **An `accept`/`refuse` carrying spurious `terms`/`sources` fields is
  silently ignored** by `talk.answer` (the offer's terms are used).
  Harmless in effect; the protocol layer does not send them.

## Remarks (inner functions, no production caller can pass these values)

- `plague.end_turn` / `final_plague` with `dice=None` raise `RuleError`
  only after computing losses; `Game` always passes a dice object.
- `engine._act_attack` on a land whose owner is not `None` but whose
  army count is 0 (a hand-built state; the engine never creates one)
  rolls nothing and ends the attack un-captured.
- `Game.new` with `Settings.start_armies=0` or fewer than 3 territories
  per player is accepted directly; `settings.make`/`check` refuse both,
  and the server goes through `make`.
- `views.facts` falls back to computing attacks itself (skipping empty
  land) when the game object has no `attacks` method; real `Game`
  always has one.
- `SecretDice` position is not locked; `Runner` holds a lock around
  every game touch, so concurrent `act` calls on one game do not occur
  in production.

## Contract reading

- `docs/CONTRACTS.md`'s fog paragraph ("knocked-out seats … see
  everything") was read as *every count*, including the numbers of
  events that caused their elimination — hence Findings 1–3. If the
  intended reading was only the board view, Findings 1–3 are
  presentation-only and should be downgraded, not dismissed: the raw
  events already tell every seat the facts, only the per-seat
  redaction differs.
- "One pact of each kind per pair" was read as allowing re-staking the
  same armies on a same-turn replacement (Finding 4).

## What became of the findings

All four were fixed on 12-24. Whoever has no land left sees every count, as the contract says for the knocked-out;
whoever held a land the plague emptied sees that loss. A new pact may use the deposit of the pact it replaces; the gift
of the old pact is still paid, so those armies stay counted.
