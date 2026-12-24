# Front end attack, round 5 (page attack 4 turn)

Scope: the pages in `src/pactbreaker/web/js/game.js`, above all what is new
since `77270af` (`git diff 77270af HEAD -- src/pactbreaker/web/js/game.js`):
the chance on every enemy land in reach before anything is chosen
(`refreshReach`, `attackChoices`, `strongestBeside`), Suggest when there is
no good attack, the move step that names the lands and takes the only one
(`moveNames`, `reachableOwn`), changing the target of a move, and the line
about a long wait (`renderLongWait`). The fixes from `docs/ATTACK-PAGE-3.md`
were re-tried and are not reported again. No file under `src/` was changed.

Every fault below has a test in `tests/web/test_attack_page_6.py` marked
`@pytest.mark.xfail(strict=True, reason="...")`; each xfail was read once with
`--runxfail` and fails for the reason named. The whole file was run five
times: `7 passed, 5 xfailed` every time. Boards were set exactly through
`gweb.httpd.games()` and a reload, never left to the random deal. Tests use
`pytest.mark.timeout(40)` and run in about 1–7 s each.

## 1 — refreshReach / attackChoices / strongestBeside

Checked and no fault found (re-run from `test_attack_page_4.py`, all pass):

- A slow (900 ms) `/api/odds` answer still produces the badge; a failing
  (500) answer produces no console error and the pair falls back to the
  facts chance.
- A secret ceasefire shows `pact`, never a chance, and enemy lands are not
  lit as pickable. A shared-border pact reserves 8 of a 12-army source
  (only 3 free): the badge is the 3-vs-2 chance, not the 11-vs-2 chance.
- Fog of war: a neighbour enemy land with a known count shows a chance; a
  far enemy land with a hidden count shows none. Suggest under fog gives
  advice without a crash (new passing test).
- Empty land next to a land with no enemy is in reach with a `100%` badge,
  and the attack is made.
- All five themes (grid, space, medieval, plain, light) show the reach
  badge; keyboard only (focus + Enter) attacks from the strongest
  neighbour; at 390×844 the page is no wider than the window.

## 2 — Suggest when there is no good attack

Checked and no fault found: with a good attack Suggest shows that pair;
with no good attack a *pair* or a *source* the player already chose is kept
(`test_attack_page_4.py`, 3 suggest tests re-run). With failing odds,
Suggest says "No good attack" without a console error (new passing test).

### Fault 1 — Suggest misses a certain attack on empty land with one free army

- Where: `advice.js:146` (`attackAdvice` drops every candidate with
  `free < 2`), and `game.js:1491-1502` (the no-good branch of
  `suggestAttack` then only sets the source).
- What I did: every land mine except one empty land next to a 2-army
  source (one free army, enough to take empty land without dice).
- What happened: the advice reads
  "No good attack at 60% or better right now. The best is Craitseam
  against Gimmit: 100%." and the heading is only "From Craitseam" — the
  target is never chosen, and the sentence contradicts itself. A free
  army of 1 can only reach 60% against empty land, which is exactly the
  case the `free < 2` filter removes.
- What should have happened: the pair is chosen, as for any other good
  attack (the reach badge already shows `100%` for this land).
- How bad: low-medium — a certain, free attack is hidden behind a wrong
  sentence, and a player who trusts Suggest presses "No more attacks".
- Suggested fix: in `attackAdvice`, allow `free >= 1` when the target is
  empty (`board.owner[to] === null` / defenders 0); also set `attackTo`
  in the no-good branch when the best chance is 1.0, or make the
  no-good sentence name the pact/unknown reason instead of claiming
  there is no good attack.

## 3 — moveNames / reachableOwn, the only way, changing the target

Checked and no fault found:

- With exactly one reachable own land, clicking the source takes it at
  once; with several ways, clicking a second destination changes the
  target (including by keyboard, Enter on the land); with more than 4
  reachable lands, `moveNames` says "any other land that is bright now"
  and the bright lands are exactly `reachableOwn`, also at 390×844.
- The round-3 fixes hold: a move pair is cleared when the destination's
  owner changes, when an *intermediate* land on the only path changes
  owner (`joinedIn`, new passing test), when the source's armies are
  reserved, and when a second tab of the same seat moves the source
  (new passing test, real game — the bot is given a far land so the game
  does not end with its move).

### Fault 2 — changing the move target resets how many armies move

- Where: `game.js:2357-2360` (`onPick`, move phase) — the target-change
  branch sets `moveArmies = freeOf(moveFrom)`, the same as a fresh pick.
- What I did: a 6-army source, click it, click a destination ("Move 5
  armies"), press `−` twice ("Move 3 armies"), click a second destination.
- What happened: the heading changed correctly, but the sentence went
  back to "Move 5 armies." Pressing "Move armies" now sends 5, not the
  3 the player set.
- How bad: low-medium — a choice the player made is silently undone by
  the next click; the button sends more armies than the sentence the
  player last saw.
- Suggested fix: only reset `moveArmies` when the *source* is picked
  (and when the only way is taken); on a target change keep it, clamped
  to `freeOf(moveFrom)`.

### Fault 3 — changing the attack target resets the stop number

- Where: `game.js:2321-2329` (`onPick`, attack phase) — the target-change
  branch sets `stopWhen = 1` (and `oddsShown = null`).
- What I did: a 12-army source next to two enemy lands, click the source
  and the first target, press `+` three times ("Stop when 4 armies are
  left"), click the second target.
- What happened: the heading changed correctly, but the stop number went
  back to "Stop when 1 army is left". The stop number belongs to the
  source (how low it may fall), not to the target; only the odds line
  depends on the target.
- How bad: low — the player must set the stop number again, and if they
  press Attack first the fight runs further than they set.
- Suggested fix: on a target change keep `stopWhen`, reset only
  `oddsShown` (as the source-pick branch already does for both).

## 4 — renderLongWait and reloadView drafts

Checked and no fault found: hidden initially; after 15 s of no event it
says "has been deciding for 30 seconds. You have nothing to press: the
game goes on by itself after that." and advances to minutes; it resets
when an event arrives (existing test re-run). A host without a seat sees
"Watching" and no `.g-long-wait` line, also after 20 s of fake time
(new passing test). The round-3 draft checks hold: an attack pair is
cleared when the source's armies are reserved, a move pair is clamped
when the source is reserved, and a second tab attacking an empty land
clears the first tab's pair.

### Fault 4 — the stop number is not clamped when the source drops on reload

- Where: `game.js:1919-1930` (`reloadView`, `keepDraft`) — `freshFree`
  clears the attack pair only when the source has *no* free army, and
  nothing bounds `stopWhen`; `renderAttack` (`game.js:1415-1420`) only
  disables the `+` button at the bound, it does not bring a stale value
  back. `refreshOdds` (`game.js:1526`) then computes
  `max(0, armies - stopWhen)` = 0 and shows "Chance to take it: 0%".
- What I did: a 12-army source against a 2-army target, pair chosen,
  `stopWhen` raised to 6. Intercepted the next `GET /api/games/<id>` so
  the source showed 3 armies (2 free, as after a pact stake or a fight
  in another tab) and triggered a reload by sending a chat message.
- What happened: the heading stayed, "Stop when 6 armies are left"
  stayed, "Attack" stayed enabled, and the odds line read `0%`. The
  server would refuse `stop_when_armies_left: 6` on a 3-army source
  ("armies[from] is already at stop_when_armies_left"); the page keeps
  offering it, and on refusal it only toasts, leaving the same pair.
- What should have happened: `stopWhen` is cut to `max(1, armies - 1)`
  of the fresh source, as `moveArmies` already is cut to the fresh free
  count (`game.js:1936`).
- How bad: medium — the number on screen is impossible, the odds are
  wrong, and the button sends an attack the server must refuse.
- Suggested fix: in the same `keepDraft` block, after the pair check,
  `stopWhen = Math.min(stopWhen, Math.max(1, (fresh.armies of attackFrom) - 1))`
  when `attackFrom` is kept (and, defensively, clamp in `renderAttack`).

### Fault 5 — a failed odds answer is cached as if it were the real chance

- Where: `game.js:1535-1540` (`refreshOdds`, catch) — the fallback text
  is stored in `oddsCache` under the same key as a real result, so it is
  never re-fetched for that `from|to|stop|free|defenders`.
- What I did: made `/api/odds` answer 500, chose a 12-vs-2 pair (the
  odds line falls back to the facts chance, `>99%`), then let the server
  answer again and pressed `+` then `−`, returning to the same stop.
- What happened: the line still read only "Chance to take it: >99%." —
  no "On average you lose …" and, for a stop above 1, the facts chance
  (fight to the end) rather than the chance for the stop the player set.
- What should have happened: the fallback is shown for now, but the next
  render tries the real odds again, as `fetchOddsCached` already does
  for badge fetches (failures are not cached there).
- How bad: low — only after a transient odds failure, and only until the
  page is reloaded or the free/defender counts change; the number shown
  can be wrong for the chosen stop.
- Suggested fix: do not `oddsCache.set` in the catch branch; keep
  `oddsShown` for the current render only.

## Suspicion, not proved (not findings)

- **A stale reach badge after a live event.** `refreshReach`'s guard
  compares `currentNumber()`, which prefers the frozen `view.number`
  over `board.lastNo`, so a live event alone does not reset it. I could
  not make a stale badge survive: the 120 ms `refreshSoon` reload
  updates `view.number` before a delayed odds answer lands, and the
  guard then blocks the old `show()`. Listed, not claimed.
- **Suggest overwriting a pair picked while its odds are in flight.**
  The good-attack branch of `suggestAttack` sets the pair unconditionally
  after the await. I could not hold the fetch deterministically — the
  odds are usually already cached by `refreshReach` — so no test was
  written.
- **Suggest hiding a shared-border partner.** Proved that with a
  shared-border pact a 12-vs-2 attack gets "No good attack", because
  `promised()` (`game.js:1470-1471`) treats shared-border like a
  ceasefire. Not claimed: `promised()` is written as "would this attack
  break one of my own pacts?", and advancing into a conquered border
  land can break the army cap at turn end, so excluding it from advice
  (while still allowing it by hand, without a confirm) is defensible;
  the wording is the same as for a ceasefire, which
  `test_suggest_never_breaks_a_promise` already accepts.
- **"No attack possible" wording.** The sentence says "None of your
  lands next to an enemy has an army free", which is also said when the
  only neighbours are empty or own lands. Wording only; not proved to
  mislead in a test, not claimed.
- **`renderLongWait` counts from when this page saw the last event, not
  from the true start of the turn**, so a newcomer joins at 0. The code
  comment states that intent; not claimed.
- **Stale `fromIsMyPick`.** `cancelAttack` and `attackFromStrongest`
  leave the flag set. Traced and not claimed: both paths either clear
  the pair (`attackFrom === null`, so the no-good guard's
  `attackTo === null` check is what matters) or set a target, so the
  stale flag cannot make Suggest keep a page-chosen source.

## Afterwards

No `src/` was changed and nothing was repaired; the five faults are the
xfail tests above. The related tests in `tests/web/test_attack_page_4.py`
(refresh, Suggest, move, long wait, themes, keyboard, phone, two tabs)
still pass.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: `attackAdvice` counts empty land from one free army on.
- 2, 3: with another target the number to move and the stop number stay.
- 4: a reload cuts the stop number to what the land still has.
- 5: a failed answer about the chances is not kept.
