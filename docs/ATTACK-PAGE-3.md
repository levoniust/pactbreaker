# Front end attack, round 3 (page attack 3)

Scope: the pages in `src/pactbreaker/web/js/game.js`, above all what is new
since `a95c1c8` (`git diff a95c1c8 HEAD -- src/pactbreaker/web/js/game.js`):
the chance on every enemy land in reach before anything is chosen
(`refreshReach`, `attackChoices`, `strongestBeside`), Suggest when there is
no good attack, the move step that names the lands and takes the only one
(`moveNames`, `reachableOwn`), changing the target of a move, and the line
about a long wait (`renderLongWait`). The `after.js` replay position from
the same diff is already covered by `tests/web/test_after.py` and was not
re-opened. No file under `src/` was changed.

Every fault below has a test in `tests/web/test_attack_page_4.py` marked
`@pytest.mark.xfail(strict=True, reason="...")`; each xfail was read once
with `--runxfail` and fails for the reason named. Every test was run five
times. Boards were set exactly through `gweb.httpd.games()` and a reload,
never left to the random deal. Tests use `pytest.mark.timeout(40)` and run
in about 2-5 s each.

## 1 — refreshReach / attackChoices / strongestBeside

Checked and no fault found:

- The badge for a land in reach matches `POST /api/odds` for the strongest
  neighbouring source, including when a shared-border pact reserves 8 of a
  12-army source (only 3 free: the badge is the 3-vs-2 chance, not the
  11-vs-2 chance).
- A secret ceasefire shows `pact`, never a chance, and enemy lands are not
  lit as pickable (public ceasefire: already in `test_battle.py`).
- Fog of war: a neighbour enemy land with a known count shows a chance; a
  far enemy land with a hidden count shows none and is not in reach.
- A slow (900 ms) `/api/odds` answer still produces the badge; a failing
  (500) `/api/odds` answer produces no console error and, once a pair is
  chosen, the odds line falls back to the facts chance.
- Keyboard only: focusing an enemy land and pressing Enter attacks from
  its strongest neighbour. All five themes (grid, space, medieval, plain,
  light) show the reach badge. At 390x844 the page is no wider than the
  window and the badge and Suggest are visible.
- Two tabs on the same seat: the second tab attacking an empty land
  clears the first tab's pair (reloadView's owner check works for attacks).

### Fault 1 — an empty land in reach says "0 armies defend"

- Where: `game.js:1401-1402` (`renderAttack`). When the target's armies
  are known it always prints "`N` armies defend", with no case for an
  empty land (owner `null`, armies 0). The odds line right below it does
  handle empty land correctly.
- What I did: a 12-army source next to a weak enemy land and an empty
  land. Before anything is chosen the empty land shows a `100%` badge
  (correct: empty land counts as 100 %, `HOW-TO-PLAY.md`).
- What happened: clicking the empty land gave
  "0 armies defend Nakes. Press Attack, or click the land again."
- What should have happened: "Empty land" / taken without dice, as the
  odds line says.
- How bad: low — the sentence is wrong, the attack itself works and the
  odds line corrects it.
- Suggested fix: in `renderAttack`, branch on `ownerOf(attackTo) === null`
  before the armies sentence.

### Fault 2 — a land with no enemy next to it cannot take empty land

- Where: `hasEnemyNeighbour` (`game.js:532-535`) requires an enemy
  *owner*, and `attackSources` (`game.js:608-611`), the first click in
  `onPick` (`game.js:2278`) and `attackFromStrongest` all go through it.
  `attackTargets` does include empty land, so the two definitions disagree.
- What I did: every land mine except one empty land next to a 5-army
  source, no enemy land anywhere.
- What happened: the title was "No attack possible", the empty land had
  no `100%` badge, and clicking it said the neighbouring land had no army
  free (it has 4 free).
- What should have happened: the source is attackable (empty land is
  taken without dice), the empty land shows `100%`, clicking it attacks.
- How bad: medium — a whole kind of legal attack is unreachable from the
  page whenever a source's neighbours are only own or empty lands, which
  is common early in a game.
- Suggested fix: make source eligibility count empty neighbours too
  (e.g. `attackTargets(entry).length` instead of `hasEnemyNeighbour`), and
  fix the `pickReasonFor` / `outOfReach` wording for the empty-only case.
  Note: this definition predates `a95c1c8`; `refreshReach` now advertises
  empty lands in reach, which makes the gap visible.

## 2 — Suggest when there is no good attack

Checked and no fault found: with a good attack Suggest shows that pair;
with no good attack a *pair* the player already chose is kept
(`test_battle.py` also covers this on a phone).

### Fault 3 — Suggest overwrites a source the player already chose

- Where: `game.js:1491-1494` (`suggestAttack`, no-good branch). The guard
  is `if (best && attackTo === null)` — it checks the target only, not
  the source. The comment on the line says "what the player chose stays".
- What I did: two weak sources (4 and 5 armies against 9 defenders; both
  chances far under 60 %). Clicked the 4-army source, then pressed
  Suggest.
- What happened: the title changed from `From Shogmib` to `From Fogod`
  (the stronger source). The old `stopWhen` / `oddsShown` are not reset
  either, so a stop number set for the first source carries over.
- What should have happened: as for a chosen pair, the chosen source
  stays; the advice text alone names the best pair.
- How bad: low-medium — the player's choice is silently changed and the
  attack becomes riskier or safer than they set, with no sign.
- Suggested fix: require `attackFrom === null` as well, and reset
  `stopWhen` / `oddsShown` if the source is ever replaced.

## 3 — moveNames / reachableOwn, the only way, changing the target

Checked and no fault found:

- With exactly one reachable own land, clicking the source takes it at
  once ("From X to Y", Move armies enabled).
- With several ways, clicking a second destination changes the target
  (the new code; previously the second click did nothing).
- With more than 4 reachable lands, `moveNames` says "any other land
  that is bright now" and the bright lands are exactly `reachableOwn`.

### Fault 4 — a move pair is kept when the destination's owner changes

- Where: `reloadView` (`game.js:1910-1913`, keepDraft). The move pair is
  only checked by the *source's* owner. The attack pair got the same
  check for the target in round 2; the move pair did not.
- What I did: all lands mine, source 6 armies, chose source then a
  destination. Intercepted the next `GET /api/games/<id>` so the
  destination was owned by seat 1, and triggered a reload by sending a
  chat message.
- What happened: the heading stayed "Kusrel to Paguth" and "Move armies"
  stayed enabled, although the destination is no longer mine.
- What should have happened: the pair is cleared, as for an attack
  target whose owner changes.
- How bad: medium — the button offers a move the server must refuse.
- Suggested fix: also require the destination to still be mine (and,
  ideally, still reachable from the source) in `reloadView`.

### Fault 5 — moveArmies is never clamped when the source is reserved

- Where: same `reloadView` block, and `renderMove` (`game.js:1592-1599`),
  which only bounds the +/- buttons, not `moveArmies` itself.
- What I did: as above, but the next view showed the source with
  `reserved: 4` (6 armies, 1 free — as after signing a pact with a stake
  from that land).
- What happened: the panel still said "Move 5 armies." and "Move armies"
  stayed enabled, although only 1 army is free.
- What should have happened: `moveArmies` is clamped to the free armies
  (or the pair is cleared when the source has none free).
- How bad: medium — the number on screen is wrong and the button sends
  an illegal move.
- Suggested fix: after a reload, clamp `moveArmies` to the fresh free
  count of `moveFrom`, clearing the pair if that count is 0.

### Fault 6 — an attack pair is kept when the source's armies are reserved

- Where: `reloadView` (`game.js:1902-1909`, keepDraft). The attack pair
  is checked by owners only, not by free armies.
- What I did: source 6 against a 2-army target, pair chosen. Intercepted
  the next view so the source showed `reserved: 5` (0 free), triggered a
  reload by sending a chat message.
- What happened: the heading stayed "X attacks Y" and the main button
  stayed enabled, although no army is free to fight.
- What should have happened: the pair is cleared (or the button disabled)
  when the source has no free army — the same situation as fault 5.
- How bad: medium — the button offers an attack the server must refuse,
  e.g. after a pact stake is reserved on the chosen source in the same
  turn.
- Suggested fix: in `reloadView`, also require the fresh free count of
  `attackFrom` (armies minus `max(1, reserved + 1)`) to be at least 1,
  computed from the fresh territories, not the old view.

## 4 — renderLongWait

Checked and no fault found: hidden initially; after 15 s of no event it
says "has been deciding for 30 seconds. You have nothing to press: the
game goes on by itself after that." and advances to "1 minute" / "2
minutes" (already in `test_battle.py`). It resets when an event arrives:
after seat 1 attacks an empty land the count restarts from that event
(it comes back at under 30 seconds, not at the old total). A host with
no seat sees "Watching" and no long-wait line; the header already shows
"thinking for N seconds" for the host.

## Suspicion, not proved (not findings)

- A `refreshReach` odds fetch that returns after the board has changed
  but while `currentNumber()` is unchanged (e.g. a live event updated
  `board` but not yet `view.number`) could briefly show a stale chance.
  The guard checks `attackFrom`, phase, turn, waiting and number, but I
  could not make a stale badge survive a reload; listed, not claimed.
- `renderLongWait` counts from when the page last saw an event, not
  from the true start of the turn, so a newcomer joining a long wait
  sees the count start at 0. The code comment says that is the intent
  ("when this page saw it"); I did not call it a fault.
- The host/watcher has no `.g-long-wait` line. The header shows the
  deciding time, so I did not call the absence a fault.
- `end_attacks` emits no event and does not change `view.number`, so
  the long-wait count correctly keeps running through a phase change
  that the page cannot see until the next event. Not a fault.

## Afterwards

No src/ was changed and nothing was repaired; the six faults are the
xfail tests above. The related tests in `tests/web/test_battle.py`
(Suggest, reach, ceasefire, move names, long wait) still pass.

## What became of the findings

2026-12-24, all six fixed; the tests are ordinary tests now.

- 1: the sentence says that the land belongs to nobody and is taken without dice.
- 2: `hasTarget` counts empty land; the test also makes the attack, and the server agrees.
- 3: a land the player clicked stays; only a land the page itself went on from after a win is replaced (`fromIsMyPick`).
- 4 to 6: a reload checks the free armies of the source and whether my lands still join the two; the number to move is cut to what is free.
