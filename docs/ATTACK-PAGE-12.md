# Front end attack, round 7 (after)

Scope: the end of the game and the pages that show it — `src/pactbreaker/web/js/after.js`
(replay, pacts tab, lands chart, header ranking, scores table), `curve.js`
(`landsOverTime` / `landsCurve`), `highlights.js` (the special moments, including the
`takeChance` fix), `habits.js` ("How they play") and `board.js` (the pure board state
from events, and replay stepping through it). The start page and the turn itself were
left alone, as were the findings of `docs/ATTACK-PAGE-9.md` and `docs/ATTACK-PAGE-10.md`
(they are all fixed; see "Tried, no fault found" for the fixes re-probed here).
No file under `src/` was changed.

Method: seven real games were played through the engine with stake bots (the
`_StakeMixin` bots of `test_board.py`: ceasefire, shared border and joint target with
stakes and sweeteners), for 2, 4 and 6 players, with fog of war, an early Final Plague,
a round limit and domination. Every expected number in the pure-JS tests is built in
Python from those events — `landsOverTime` against a turn-by-turn owner oracle,
highlights against `pactbreaker.odds.capture_chance` and the source events, `boardAt`
against the engine's final state — never from the page. The pure-JS parts run in a
headless page against a port-0 server that serves only the real `js/` files and the
pre-played games. The replay page runs through the real server with the view of a
played game served back by route interception (the pattern of `test_after.py`), so the
map, chart, pacts tab, narration and ranking are the real page's, while the expected
board, round counts and kept/broken counts are computed in Python from the events.

Every test is in `tests/web/test_attack_page_13.py` (15 tests: 8 passing, 7
`@pytest.mark.xfail(strict=True)`), run five times in a row — `8 passed, 7 xfailed`
every time, about 6.4 s a run, the slowest test about 2.5 s, every test carrying
`pytest.mark.timeout(40)`. Each xfail was read once with `--runxfail` and fails for the
reason named in its `reason=`. The previous suites still pass:
`tests/web/test_after.py` + `tests/web/test_habits_page.py` — 25 passed.

## Findings

### Fault 1 — the curve counts `game_over` as a turn

- **Where.** `landsOverTime` (`curve.js:24`): `turn_ended` **or** `game_over`
  increments `turns` and notes a new point.
- **What I did.** Ran `landsOverTime` over the seven played games and compared it with
  a Python oracle: one point after each `turn_ended`, plus one final point on
  `game_over` only when the owner array actually changed since the last note (a game
  that ends in the middle of a turn, or in the Final Plague, does change it).
- **What happened.** In the round-limit game (index 5) the JS returns `turns == 17`
  with 18 points per seat; there were 16 `turn_ended` events and the only event
  between the last one and `game_over` was `game_over` itself. The domination game
  (index 6) is the same. The curve therefore shows a final flat segment for a turn
  that never happened, and `turns` is one too many. The other five games agree with
  the oracle (including the Final Plague game, where the final point is needed).
- **What should have happened.** `game_over` adds a point only when the board changed
  after the last `turn_ended`.
- **How bad.** Low — one wrong number (`turns`) and one duplicate point at the end of
  the curve on the game-over screen; the start/end numbers in the aria-label are right.
- **Suggested fix.** Note on `game_over` only if the owner array differs from the one
  noted at the last `turn_ended` (or note on `final_plague` instead and drop
  `game_over` from the list — but then a mid-turn ending would lose its final turn).

### Fault 2 — the winner's biggest round ignores empty lands

- **Where.** `highlights` (`highlights.js:148`): a conquered land counts towards
  `roundGains` only when `previous_owner` is not null and is not the taker.
- **What I did.** Recomputed, in Python, every winner's conquered lands per round
  (all `conquered` events, empty lands included) for the seven played games and
  compared the "The winner's biggest round" entry.
- **What happened.** In game 2 the entry says "Seat 3 took 4 lands in round 11."; the
  winner took 5 lands that round, one of them empty. In game 4 (fog, Final Plague
  round 8) it says "Seat 5 took 3 lands in round 1."; in round 10 the winner took
  4 lands, all emptied by the Final Plague — a bigger round than the one named, and
  the entry names the wrong round as well as the wrong number.
- **What should have happened.** Taking empty land is taking a land (PLAN.md §2:
  "Any neighbour can walk in"; `board.js`'s `describe` calls it a conquest of empty
  land). The deciding round is the winner's largest gain of lands, empty or not.
- **How bad.** Low-medium — a wrong round and a wrong number in one of the eight
  headline highlights, in exactly the Final Plague / empty-land games the curve and
  board handle correctly.
- **Suggested fix.** Drop the `previous !== null` condition in `roundGains` (keep
  `previous !== taker`, which cannot happen for a real attack).

### Fault 3 — a joint-target stake that is destroyed is said to have "gone to" the victim

- **Where.** `highlights` (`highlights.js:266-270`): a broken pact with a stake prints
  "`X armies went to <victim>`" for every break.
- **What I did.** Fed `highlights` an engine-shaped joint-target pact broken by seat 0
  with stake 2, followed by `pact_ended` with `kept: []` (neither party tried — the
  only way a joint target breaks with no one credited).
- **What happened.** "Ana broke the pact with Ben; 2 armies went to Ben."
- **What should have happened.** CONTRACTS.md (`pacts.py`): the stakes of breakers go
  to the partner "if the partner tried, else are destroyed". With `kept: []` neither
  tried, so the stake was destroyed, not paid. (For attack and shared-border breaks
  the stake does go to the victim; this text is wrong only for joint targets where
  the victim did not try.)
- **How bad.** Low-medium — a false sentence about armies in a highlight, in the one
  case a player would check.
- **Suggested fix.** Record whether the victim is in the following `pact_ended`'s
  `kept` list (or the break's `why` plus the pact end) and only say the stake went to
  the victim when it did; otherwise say just that the pact was broken.

### Fault 4 — a redacted `attack_ended` leaves stale army counts on the board

- **Where.** `apply` (`board.js:298-305`): `attack_ended` only sets the phase. A
  redacted `roll` nulls both lands (`board.js:300-303`, `loseArmies`), but with fog
  on, the rolls of a fight a seat may not see are dropped entirely, so `attack_ended`
  with `lost: null, killed: null, captured: false` is the first sign that the two
  lands' counts may have changed.
- **What I did.** Applied such an `attack_ended` to a known board (5 and 4 armies).
  Separately, confirmed the scenario happens in real games: the fog game (index 4,
  played through the engine) has seat views holding `attack_ended` events with
  `captured: false` and `lost: null`.
- **What happened.** The board keeps `[5, 4]` — the last known counts, presented as
  known — instead of `[null, null]`. The map then shows real-looking numbers for a
  fight nobody was allowed to see.
- **What should have happened.** As a redacted `roll`, `moved` or `conquered` does:
  when the numbers are null, both lands are unknown.
- **How bad.** Medium — a wrong number on the board under fog of war, the exact thing
  the fog setting exists to hide. (Captured attacks already end unknown via
  `conquered` with a null advance; only failed unseen attacks are affected.)
- **Suggested fix.** In the `attack_ended` case, if `lost` or `killed` is null, set
  `armies[from]` and `armies[to]` to `null`.

### Fault 5 — the Pacts tab counts only the last breaker of a doubly-broken pact

- **Where.** `buildPacts` (`after.js:700-703`): a `pact_broken` overwrites
  `entry.broken_by`, and the scores and group header are computed from the single
  stored breaker.
- **What I did.** Played a deterministic 4-player stake-bot game (index 9) in which
  one joint-target pact is broken twice — by both parties, in two consecutive
  `pact_broken` events — served its view to the real replay page, opened the Pacts
  tab, and compared the scores with counts built in Python from the events.
- **What happened.** Seat 1 is credited `broken 9`; the events say 10 (seat 1 broke
  the doubly-broken pact first, then seat 3). The group header likewise says the
  pact was broken once, by the second breaker only. `board.js` keeps the *first*
  breaker, matching the engine's `pact.broken_by`; `after.js` keeps the last.
- **What should have happened.** Each `pact_broken` counts for its own breaker, as
  the engine's `pacts_broken` does.
- **How bad.** Low-medium — a wrong kept/broken record in the one place a player
  checks pact behaviour after the game.
- **Suggested fix.** Keep a list of breakers per pact entry (or count
  `pact_broken` events directly for the scores), instead of overwriting one
  `broken_by`.

### Fault 6 — the narration describes future events against the current board

- **Where.** `sentenceFor` (`after.js:262-265`) and `renderNarration`
  (`after.js:472-501`): sentences for events before *and after* the current index
  are all described with `currentBoard`, the board after the current event.
- **What I did.** Served a four-event view (start, turn, pact signed, pact ended by
  time) to the replay page and read the narration at Event 1.
- **What happened.** The future `pact_ended` reads "A pact ended: time ran out." —
  no parties, no kind — because at Event 1 the board does not yet hold the pact.
  (The `describe` function itself is correct; `test_board.py` shows it names the
  parties when given the right board.)
- **What should have happened.** "Ana and Ben's ceasefire pact ended: time ran out.",
  as it reads once the replay reaches the end.
- **How bad.** Low — the sentence is incomplete rather than false, but it is exactly
  the pact the narration is there to explain, and every future pact end shows the
  same generic line while stepping.
- **Suggested fix.** Describe event `j` against the board after `j` (the checkpoints
  in `boardAtIndex` make that cheap), or restrict the future list to events whose
  sentence does not depend on the board.

### Fault 7 — sorting the scoreboard by Rank flips the arrow, never the order

- **Where.** `renderTable` (`after.js:1110-1116`): the comparator falls through to
  `rb - ra` (higher Elo first) whenever the primary values compare equal.
  `cellValue` for `rank` is always `0`.
- **What I did.** Finished a two-bot game, opened Scores, clicked the Rank sort
  button twice.
- **What happened.** The order stayed "Bot greedy, Bot defender" both times, while
  the header flipped between ascending and descending. Every other column reverses
  when clicked twice.
- **What should have happened.** A descending Rank sort lists the worst rating
  first, or Rank should not be offered as a sort key at all (the phone sort bar
  already omits it).
- **How bad.** Low — one sort button that misleads about the direction, on a column
  whose help text says the rank "changes when the sort changes".
- **Suggested fix.** Make the Rank key the inverse of the rating order (so the
  direction flips the list), or drop the sort button from the Rank header.

## Tried, no fault found

- **The highlights fixes of ATTACK-PAGE-10.** `takeChance` matches
  `pactbreaker.odds.capture_chance` to 1e-9 for 1v1, 1v2, 2v2, 3v5, 3v2, 10v8 and
  200v200, and with non-standard dice (2v1, 1v2). An unlikely win is priced from the
  `attack_started` armies with the game's own dice settings (the `after.js` fix that
  passes `gameSettings`): 29 % at 2v1, not the 21 % default. The unlikely win and
  loss are separate moments — at least one real game shows both — and a Final Plague
  emptying ends a region hold, as the Black Death fix did.
- **Highlights numbers on real games.** Over all seven games every entry's number
  was recomputed in Python: unlikely-win percentages from the preceding
  `attack_started` and `odds.capture_chance`, unlikely-loss percentages from the
  `attack_ended.chance`, the biggest army beaten is the first maximum `killed`, the
  Black Death entry is the first maximum loss, and every knockout names the right
  player. All held.
- **`boardAt` at the end of a game** matches the engine's final owner and armies in
  all seven games (2, 4 and 6 players, fog, Final Plague, round limit, domination).
  Stepping the real replay forward and backward — by button and by arrow keys,
  across the every-100 checkpoint at events 100/101 — matches a Python board
  rebuilt from the events at every index checked (0, 50, 100, 101, last, and back).
- **The after.js chart and ranking.** The lands chart's polyline points match, point
  for point, the per-round owner counts built in Python (last event of each round),
  and the header ranking follows `game_over`'s `ranking` in order.
- **Habits.** On a counted game, every bar's number and counts text on the Scores
  page match the `/api/habits` answer recomputed in Python (including the
  "too few to tell" threshold at `of < 5`, the letters-per-turn format and the
  `0` vs `0.0` formatting). The compare panel and parseSetup behaviour of the last
  round's `test_habits_page.py` still pass.
- **Pact scoreboard apart from Fault 5.** Kept counts (from `pact_ended.kept`) and
  single-breaker broken counts match the page in the same games; the only
  divergence is a pact broken by both parties.
- **Fog board apart from Fault 4.** A redacted `roll`, `moved`, `conquered` and
  `placed` already null the affected lands (covered by `test_fog_page.py` and
  re-checked here for `attack_ended`'s captured case via `conquered`).

## Suspicion, not proved (separate list — not findings)

- **`black_death` / `final_plague` / `armies_left` under fog.** `views._covered`
  filters those events' `territories` to the lands a seat may see, so `board.js`
  keeps the last known count for a land that lost armies unseen. Unlike
  `attack_ended`, there is no event field that says *which* lands were filtered
  out (only `black_death`/`final_plague` get a null `loss` when not everything is
  seen), so no board-side fix can name them. Traced, not claimed as a board bug.
- **Highlights `takeChance` ignores reserved armies.** It prices a capture from
  `attack_started.armies - 1`, but a pact stake reserved on the source land makes
  the true free count lower. The same approximation is documented in
  `habits.py`, and `attack_started` carries no reserved count, so the events alone
  cannot do better. Not claimed.
- **Highlights deciding-round ties.** When two rounds tie for the winner's biggest
  gain, the JS keeps the first round it meets; the Python oracle in this file reads
  the same way. Nothing in the docs fixes the tie-break, so no claim.
- **A knockout dropped when eight highlights are already full.** Knockouts are
  added last-first until the list reaches eight, so an early knockout can disappear
  while later ones stay. The cap itself is intended (`slice(0, 8)`); the
  preference order was not proved to be wrong.
- **`renderThoughts` with no `game_started`.** `gameNames.map` would throw if a
  view had events and diary thoughts but no `game_started`. Real server views always
  start with `game_started`; not reachable in a real game.

## Unclear contracts and how they were read

- **"Lands after each turn"** (`curve.js` header) was read as one point per
  `turn_ended`, plus a final point only when `game_over` itself changed the board
  (mid-turn endings and the Final Plague do). That is Fault 1's oracle; if the
  intent was "one point per `turn_ended` *and* always one for `game_over`", the
  duplicate final point is intended and Fault 1 falls away.
- **"Lands gained"** for the deciding round was read as every `conquered` by the
  winner, empty lands included — as `curve.js` counts owner changes and
  `HOW-TO-PLAY.md` describes walking into empty land. If deciding rounds were
  meant to count only lands taken *from* someone, Fault 2 falls away, but then the
  Final Plague round in game 4 should still be the winner's biggest round by the
  non-empty count (it is not: 0 vs 3), so the entry would still name the wrong
  round.
- **The 3-second limit** was read as a target, as in the previous rounds: every
  test here runs in about 1–2.5 s, with `pytest.mark.timeout(40)` as the hard
  limit and the whole file at about 6.4 s.
- **A joint-target stake's fate** was read from CONTRACTS.md's `pacts.py` section
  ("stakes of breakers go to the partner if the partner tried, else are destroyed")
  and from `_settle_joint_target`, not from the highlight's wording.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: the end counts as a turn only when lands changed after the last one.
- 2: empty lands count.
- 3: the deposit "went to" the other only when it did.
- 4: after a fight in the fog both lands are unknown.
- 5: every breaker of a pact counts, and so does who kept a pact that the other broke.
- 6: every sentence is told from the board of its own moment.
- 7: sorting by rank turns the list around.
