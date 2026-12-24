# Attack review, round 24, part A (back end only, gate A6)

Subjects: `engine.py`, `pacts.py`, `plague.py`, `victory.py`, `odds.py`
(combat), `talk.py`, `views.py`, `dice.py`. No `src/pactbreaker/web`.
The new rule under attack is the signing-turn rule for joint-target
pacts: in the turn in which a pact is signed, only attacks after the
signing count as a try (`plague._since_signing` / `tried_target`,
`Pact.signed_turn` / `fail_since` / `took_since`).

Read first: `docs/PLAN.md` sections 2 and 3, all of `docs/CONTRACTS.md`,
then `src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-23B.md` were available to read (23A is not in this
bundle); its two findings are fixed on the head commit. No `src/` file
was changed. The pre-existing signing-turn tests in
`tests/test_attack_review_20a.py` were used only to check my own setups,
not as the referee.

Method: throwaway probes under a 30 s hard limit (real `Game` /
`pacts.sign` / `plague` / `victory` / `views`, `SecretDice` and
`ScriptedDice`, exact `odds` numbers), then the committed suite
`tests/test_attack_review_24a.py`. The committed referee was written
from `docs/PLAN.md` section 2 without copying `src`: it replays army
accounting from the event stream alone (`placed` / `roll` / `conquered` /
`moved` / `armies_left` / `black_death` / `final_plague`), checks owners,
army bounds, counter monotonicity, pact `tried` / `reachable` / `taken`
shape and event numbering after every event, and samples a secret-leak
scan of `views.events_for`. Bots (`random`, `greedy`, `defender`,
`opportunist`, `pacifist`, `faker`, `traitor`) and a random legal-move
driver that also offers ceasefires, shared borders and joint targets
with stakes and sweeteners, secret and public, played 240 games in the
committed suite (all six presets, all three win modes, fog on and off,
`pact_yield` on) plus worldgen maps for 3–6 players. The same referee
was run in probing for 1,280 further games in total (all configs,
seeds 1–60 in two runs plus a 320-game run) with no failure. A suspicion became a finding only when a strict xfail
test proved it through the real code. **No suspicion was proved. This
round is clean: there are no findings and no xfails.**

## Suite result

`tests/test_attack_review_24a.py`: **37 passed** in about 4.8 s,
slowest test 1.34 s; every test is `@pytest.mark.timeout(30)`, under
3 s, no live stream read, port 0 only (no server was needed), at most
one test process was run at a time. Alongside, the untouched suites
`test_pacts`, `test_plague`, `test_victory`, `test_talk`, `test_views`,
`test_fog`, `test_dice`, `test_odds`, `test_engine`,
`test_attack_review_23b`, `test_attack_review_20a` still pass:
**476 passed** in 6.2 s.

## What was tried, and what came out

- **Signing turn (`plague.py`, `pacts.sign`).** High risk before the
  signing and low risk after it does not count (`fail_since` stays at
  the post-signing value only); high risk after the signing counts;
  a capture before the signing alone does not count; a capture after
  the signing counts. Replacing a joint-target pact in the same turn
  resets `fail_since` / `took_since`, so the first try does not carry
  over. The acceptor's try is judged at their own turn end, when all
  of their attacks are necessarily after the signing. A target knocked
  out after the signing credits the attacker and settles the pact with
  no breaker; a target knocked out before the signing cannot be
  signed against at all (dead target is refused). All sound.
- **`engine.py`.** Refused actions (bad phase, wrong total, unowned
  territory, bad sources, bad recipient, unknown type, …) change
  nothing, including dice position, events, open talk and pacts.
  `checkpoint` / `restore` replays an attack to identical events.
  Attack advance is clamped into range (advance 1 on a 3-dice conquest
  moves 3, never 0); empty-land attacks move at least one army;
  reserved armies cannot attack or move. `end_attacks` returns no
  events, as it only changes phase. All sound.
- **`pacts.py`.** Three pacts between the same pair of different kinds
  in one turn all stay active with distinct ids; signing the same kind
  again ends the old one as `replaced`, pays its sweetener once and
  keeps the new stake reserved (signing only reserves — nothing leaves
  the board until turn end or a break). A ceasefire signed and then
  attacked in the same turn breaks at once: the breaker's stake and
  sweetener go to the victim's reserve and the victim's own stake stays
  on its land. `ceasefire_yield` pays only for a public ceasefire
  signed in an earlier round, never for a secret one. A named land
  taken later no longer counts for a shared border. `check_terms` /
  `check_sources` reject bool, float, negative, duplicate and
  out-of-pair values with `RuleError` (3,000 randomised term shapes and
  2,000 source shapes, no other exception). All sound.
- **`plague.py`.** `take_armies` takes last armies only when every
  territory is at 1, and then empties them. `final_plague` with one
  land of one army each empties all three and `eliminate_many` leaves
  the lowest seat on the board (tie on lands and armies), ranks
  1, 2, 3, winner decided; with five armies each nobody empties and
  only the idle player's level rises. `best_chance` / `record_attack`
  / `real_try` agree with the exact `odds` numbers used to set up the
  signing-turn tests. All sound.
- **`victory.py`.** Domination is not decided mid-round
  (`round_end=False` returns `False`); the fuzz referee checked ranks
  1..N as a permutation and the winner at rank 1 in every finished
  game. All sound.
- **`odds.py` (combat).** The 3 v 2 distribution matches the PLAN
  table (37.17 % / 33.58 % / 29.26 %); edge rules hold
  (`defenders <= 0` → 1.0, `attackers <= 0` or `max_loss <= 0` → 0.0);
  capture chance is monotone in attackers and defenders; 300 v 300
  takes 0.06 s the first time. Concurrent calls from four threads give
  identical results and no error. All sound.
- **`talk.py`.** A stale offer answered by the wrong seat or with a
  wrong id leaves the open entry untouched, and the same offer still
  answers correctly after a `to_dict` / `from_dict` round trip.
  `offers_per_pact = 2` refuses a third counter but still allows
  accept. All sound.
- **`views.py`.** A private message and a secret pact are visible to
  the parties and the spectator, hidden from third seats and from the
  outsider view (99); `clear_to` never leaks. Under fog, a far land
  is `null`, a neighbour and a ceasefire partner's land are visible,
  the outsider sees no numbers, and a knocked-out seat sees every
  territory count. All sound.
- **`dice.py`.** Same key and position replay identically; faces stay
  in 1..6, `below` stays in range, a short key or negative position is
  refused. All sound.

## Unproven suspicions (not findings)

- **A seat that dies later does not regain fog numbers on earlier
  events.** `views.events_for` redacts purely from the `clear_to`
  stored at event time, and it takes no game state, so it cannot know
  the seat is now knocked out (while `views.view` does un-fog the
  territory list for dead seats). This hides numbers from a dead
  seat rather than leaking them, and the contract sentence
  ("knocked-out seats … see every count") may mean territory counts
  only. Not asserted; fixing it would need an API change in
  `events_for`.
- **`SecretDice(key, True)`** is accepted as position 1
  (`operator.index` accepts bool). No production caller passes a bool
  position; only a hand-edited save could. Not asserted.
- **Two threads calling `Game.act` directly** on one `Game` would race
  (both deep-copy, the last write wins). The production path goes
  through `Runner`, which touches the game only under its lock, and
  `odds` is locked. Not asserted.
- **`Game.attacks` in REINFORCE** reports pre-placement free armies,
  so a planner using it before placing sees understated chances.
  `CONTRACTS.md` does not pin the phase behaviour. Not asserted.

## Remarks (inner functions, no production caller can pass these values)

- `plague._since_signing` and `pacts._freed` call `.get` on pact
  `terms` without a dict check; a pact built by hand with non-dict
  terms would raise inside `record_attack` (atomically refused by
  `Game.act`). Production pacts only come from `check_terms`.
- `SecretDice.below(1)` advances no position while
  `ScriptedDice.below(1)` consumes a pick; the scripted class is for
  tests only, where the pick count is part of the fixture.
- `views.own_events` returns the event object itself when an event
  has no `no` field (hand-made events only); real events always have
  one, and the object is already a copy from `events_for`.

## Contract reading

- The signing-turn threshold uses `best_by_target` from the start of
  the turn, as the Black Death's best chance does; only the risk
  itself (`fail_since`, `took_since`) is restricted to after the
  signing.
- Sweeteners of a pact whose *party* is eliminated before collection
  are lost, not paid: that behaviour is pinned by
  `tests/test_attack_review_7.py::test_shared_border_partner_eliminated_uncollected_by_the_attacker`
  (reserves all zero), and differs from target elimination, where the
  settlement pays both sweeteners.
- `fail_since == 0.0` is legitimate: a post-signing capture has
  chance 1.0 and drives the product to zero (with `took_since` set).

## What became of the findings

None: there are no findings this round, so nothing turns red when the
code is fixed. The 240 committed fuzz games and the hand-built edges
above are regression tests for the signing-turn rule and the other
subjects.
