# Attack review, round 15, part A (rules)

Second reader, back end only, never `src/pactbreaker/web`. Subjects, from
`docs/PLAN.md` §2 and all of `docs/CONTRACTS.md` (read first, then
`src/pactbreaker/model.py`): an independent referee over finished bot
games; pacts with stakes and sweeteners, breaches and who gets the stake;
Black Death doubling and the real-try rule; Final Plague; tie rounds;
every way to win; the ranking; and illegal/odd actions through
`Game.act` at every stage.

Method: the referee in `tests/test_attack_review_15a.py` was written
from PLAN.md §2 (event shapes from CONTRACTS.md) and does **not** import
`odds`, `plague`, `pacts`, `victory` or `engine.reinforcement`. It
recomputes capture chances with its own DP (defender wins ties, sorted
pairs), replays the event list from `game_started` on, and checks
armies due (territories/divisor, region bonus half rounded up,
escalation, ceasefire yield), placement, attack dice counts and losses,
conquests and advance limits, moves and their paths, pact terms,
breaks/ends/visibility, `armies_left`, Black Death amounts/levels/
streaks, Final Plague amounts and emptyings, round and turn order,
`game_over` winner/ranking and the revealed dice fingerprint. It runs
over 66 bot games in the committed suite (2–6 players, fog on and off,
all three win modes, `pact_yield` 0–3, `plague_first`/`plague_growth`/
`idle_turns`/`effort_share` variations, round limits, dice 1–3 v 1–2,
`start_pool`/`start_armies`/`late_bonus` variations, pacts on/off,
secret pacts on/off, stakes/sweeteners on/off, all seven bots, the
12-territory small map plus generated continent/islands/ring/
two_fronts maps of 12–18 territories), and over 132 further games with
different seeds as a throwaway sweep. Every discrepancy found during
development was a bug in the referee (captured attacks count as chance
1.0; iterating owner values as territory ids), not in the engine — after
fixing the referee, all 198 games are clean. The two tamper tests prove
the referee catches a changed roll loss and a changed `armies_due`.

Referee limits (checked, not hidden): pact *sources* are not emitted
in events, so the referee cannot split an `armies_left` between stake
and sweetener per territory, nor know `stop_when`; it therefore checks
reserves only as an upper bound and roll counts only up to the caps,
and the exact stake/sweetener behaviour is checked by hand in the
scripted pact tests below. `real_try` is not checked when
`needed == 0` and nothing was captured. Domination tie-breaking beyond
"most territories, then most armies" is not checked (PLAN.md does not
state one).

A suspicion became a finding only when a test in the new file proved
it through the real code; each proven mistake is a
`pytest.mark.xfail(strict=True)` test. Nothing in `src/` was changed.

## Findings

### 1. A move from a territory to itself is accepted

`src/pactbreaker/engine.py:581` `_act_move`, path search at
`engine.py:594-607`. The search starts at `src`, and when it later
reaches a neighbour that equals `dst` — which, for `dst == src`, happens
by going out and coming back through own territories — it reports a
path. Example (proved, `test_move_to_the_same_territory_is_rejected`):
seat 0 owns territories 0, 3, 4, …; in MOVE phase
`{"type": "move", "from": 0, "to": 0, "armies": 1}` is accepted, emits
`moved` and ends the turn with no army having changed territory.
**Severity: low** — nothing is created or lost and `end_turn` exists,
but a move is defined as a movement *between* territories, and the
acceptance also lets the MOVE phase be consumed by a no-op. Fix: reject
`src == dst` in `_act_move` before the path search (or seed the search
so the start territory is not a valid destination).

### 2. Extra fields nested in a placement or in pact terms are silently dropped

`src/pactbreaker/engine.py:427` (`_act_place` rebuilds each placement
as `{"territory", "armies"}`), `src/pactbreaker/talk.py:87`
(`_normalise_sources` rebuilds each source the same way) and
`src/pactbreaker/pacts.py:185` (`check_terms` only rejects fields
belonging to *other* kinds, ignoring unknown ones). Top-level extra
fields are already rejected (`engine.py:371-373`, "say so instead of
ignoring a mistyped field"). Example (proved,
`test_nested_extra_fields_are_rejected`): a placement
`{"territory": 0, "armies": 3, "note": "x"}` and an offer whose terms
carry `"foo": 1` are both accepted and the extra field vanishes from
the resulting state/events. **Severity: low** — no army, stake or
round is affected; a mistyped field that happens to be harmless is
swallowed instead of reported, which is exactly what the top-level
check exists to prevent. Fix: reject unknown keys in placement entries,
source entries and pact terms, as is already done for actions.

## Checked and sound

1. **Referee corpus.** 66 committed games plus 132 sweep games: armies
   due, dice counts/losses (at most 3 v 2, defender wins ties), advance
   limits, conquests, moves, Black Death amounts and level memory,
   Final Plague amounts/emptyings, pact terms/visibility, round and
   turn order, winners and rankings all match the independent replay.
   The referee's own capture chances match the PLAN.md §2 tables
   (3 v 2 → 65.6 % capture, 5 v 2 → 89.0 %, …) and a brute-force
   enumeration for small battles (hypothesis).
2. **Pacts by hand** (bots only ever offer handshake ceasefires).
   Stake+sweetener collection at turn end (`armies_left` per party,
   sweetener paid into the partner's reserve, next `armies_due`
   includes it); attacking a new partner in the same turn breaks the
   ceasefire before the first roll, the breaker's stake+sweetener go
   to the victim's reserve and the attack proceeds; `shared_border`
   breaks only when the ending player still holds a named territory
   over `max_armies`; `joint_target` with both idle destroys both
   collected stakes, with one real try the breaker's stake goes to
   the partner (own stake back too); `end_pact` by agreement and
   replacement return stakes with no kept credit; `pact_yield` pays
   only for a public ceasefire signed in an earlier round (secret
   pays nothing). Reserved armies cannot attack or move beyond the
   free count.
3. **Black Death / Final Plague.** Level remembered after a real try
   (next hit 4, then 8); idle counting in final rounds without a
   double hit; Final Plague all-die case: the best before the hit
   (most territories, then armies, then lowest seat) wins with rank 1.
4. **Winning and ranking.** Domination is not decided mid-round, only
   at round end; round-limit ties play exactly ten extra rounds and
   then the player last in turn order wins; one-player-left games end
   immediately; ranking follows elimination ranks and, for survivors,
   score then armies. Empty land is taken without dice, advance
   clamped to the free armies, capture advance clamped up to the last
   dice count.
5. **Illegal and odd `Game.act` actions** (fresh game per probe,
   state + events + dice position compared before and after): wrong
   seat, bool/float/negative/huge ids and counts, duplicate or
   enemy placements, wrong totals, wrong phase for every action type,
   non-adjacent/own/enemy attacks, `stop_when`/`advance` abuse, moves
   with no own-territory path, answers by non-addressed seats,
   answers while talk is open, bad pact terms/sources, message and
   offer budgets, placement-stage actions, and any action after
   `game_over` — all rejected with `RuleError` and nothing changed.
   Advance beyond the free armies is clamped, never refused, as
   CONTRACTS.md requires.

## Unproven suspicions (not findings)

- **Elimination voiding an uncollected stake pact in the same turn it
  was signed** (e.g. a `shared_border` pact whose partner is attacked
  and eliminated before the turn ends): the pact is voided and the
  partner's reservation lifted, but sweeteners are neither taken nor
  paid. Whether the gift should be paid at signing or lost when the
  recipient is eliminated before the end of the turn is not settled
  by PLAN.md/CONTRACTS.md, so no test was written against it.
- **`Game.new` with a hand-built `Settings` bypassing
  `settings.make`**: with 6 players on the 12-territory small map it
  deals 2 territories each, below PLAN.md's "every player needs at
  least 3". The limit is enforced by `settings.check`; `Game.new`
  itself only requires at least one territory per player. Fix location
  is unclear, so left alone.
- **Concurrent `Game.act` calls on one `Game`**: the engine has no
  lock, but `runner.py:34` states the game is only ever touched while
  holding the runner's condition lock, so direct concurrent use is
  outside the contract. Not proved as a production mistake.
- **`pact_yield` outside 1..3, `plague_growth` below 2, and dice
  counts above 3** are rejected by `settings.make`; the modules
  degrade gracefully if a hand-built `Settings` carries them
  (`ceasefire_yield` pays 0). Not treated as engine bugs.

## Suite result

`tests/test_attack_review_15a.py`: **75 passed, 2 xfailed (strict)**
in about 1.4 s; slowest test 0.15 s (every test is
`@pytest.mark.timeout(30)` and under 3 s; no ports used, no live
stream read). The referee-corpus and illegal-action tests use only
`Game.act` / `simulate.play` on the small and generated maps.

## What became of the findings

Both were fixed on 12-24.
