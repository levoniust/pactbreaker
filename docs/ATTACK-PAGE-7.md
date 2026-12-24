# Front end attack, round 7 (page attack 5 turn)

Scope: the play screen in `src/pactbreaker/web/js/game.js` (and
`advice.js` for Suggest), above all what is new since `b517f23`
(`git diff b517f23 HEAD -- src/pactbreaker/web`): in fact only the five
fixes of the round-4 findings, in commit `a974f54` — the chance on every
enemy land in reach (`refreshReach`, `attackChoices`,
`strongestBeside`), Suggest when there is no good attack, the move step
that names the lands and takes the only one (`moveNames`,
`reachableOwn`), changing the target of a move, and the line about a
long wait (`renderLongWait`). The findings of `docs/ATTACK-PAGE-5.md`
and `docs/ATTACK-PAGE-6.md` are not reported again; their fixes were
re-tried. No file under `src/` was changed.

Every test is in `tests/web/test_attack_page_8.py` (16 tests: 13
passing, 3 `@pytest.mark.xfail(strict=True)`). The file was run five
times in a row: `13 passed, 3 xfailed` every time (about 51 s a run).
Each xfail was read once with `--runxfail` and fails for the reason
named in its `reason=`. The previous round's file still passes:
`tests/web/test_attack_page_6.py` — 12 passed. Boards were set exactly
through `gweb.httpd.games()` and a reload, never left to the random
deal. Tests use `pytest.mark.timeout(40)`; the slowest single test is
about 5 s.

## Findings

### Fault 1 — a move source with no reachable destination stays picked, with a broken sentence

- Where: `reloadView`'s `keepDraft` block, `game.js:1931-1936` — a
  kept `moveFrom` is only tested for phase and free armies, never for
  still having a destination; `renderMove`, `game.js:1599-1602`, then
  names the destinations with `moveNames`, and `moveNames`,
  `game.js:554-557`, returns `oneOf([])` = `""` when there are none.
- What I did: a chain of five own lands (source, middle, destination
  and two more), every other land an enemy. Picked source and
  destination, then made the next `GET /api/games/<id>` answer show the
  middle land as the enemy's (the same interception the round-4 tests
  use for a land changing owner while it is chosen) and reloaded
  through a chat message.
- What happened: the destination was cleared, as before, but the
  source stayed picked: the heading read `From <source>` and the
  sentence read `5 armies can move to . Click the one you want.` No
  land is bright to click; only Cancel and End turn work.
- What should have happened: a source with no reachable own land is
  cleared like a source with no free armies, and the panel returns to
  “Move armies once, or end your turn”.
- How bad: low-medium — a choice that is silently kept but can no
  longer be completed, with a sentence that names nothing. In a real
  game the owner of the middle land can only change on somebody else's
  turn, when the phase check already clears the pair, so this needs a
  stale or intercepted view to be seen; the code path is the same one
  the round-4 tests exercise.
- Suggested fix: in the `keepDraft` block, clear `moveFrom`/`moveTo`
  when the fresh board gives `moveFrom` no reachable own land (the
  `joinedIn` walk already exists); defensively, in `renderMove`, treat
  `moveFrom` with `reachableOwn(moveFrom).length === 0` as no source.

### Fault 2 — the move amount is reset when a new destination is picked after a reload cleared the old one

- Where: `onPick`, move phase, `game.js:2356-2358` — the
  `if (moveTo === null) moveArmies = freeOf(moveFrom)` guard, added
  for the round-4 fix, treats “no destination right now” as “first
  pick after choosing the source”, even when the destination was
  cleared by a reload (where `reloadView`, `game.js:1935-1936`, had
  deliberately kept and clamped `moveArmies`).
- What I did: a 6-army source, picked a destination, pressed `−`
  twice (“Move 3 armies”), then made the next view answer show that
  destination as the enemy's and reloaded through chat. Picked a
  second destination.
- What happened: the heading changed correctly, but the sentence went
  back to “Move 5 armies.” Pressing “Move armies” sends 5, not the 3
  the player set.
- How bad: low-medium — the same lost choice as the round-4 finding
  it was meant to fix, on the reload path instead of the direct click.
- Suggested fix: distinguish “destination cleared by a reload” from
  “source just picked” (e.g. only reset `moveArmies` in the
  `moveFrom === null` branch, or keep a flag set by the `keepDraft`
  clearing), and keep the clamped amount on the next destination
  pick, as the direct target change already does.

### Fault 3 — Suggest re-picking the same pair resets the stop number

- Where: `suggestAttack`, `game.js:1503-1506` — the good-attack
  branch sets `attackFrom`, `attackTo` and unconditionally
  `stopWhen = 1`.
- What I did: a 12-army source against a 2-army target (and a 9-army
  other land), picked the pair, pressed `+` three times (“Stop when 4
  armies are left”), then pressed Suggest. Suggest re-picked the
  same pair — it is the best chance.
- What happened: the heading stayed, but the stop number went back to
  “Stop when 1 army is left”. The stop number belongs to the source,
  as the round-4 target-change fix established; when neither the
  source nor the target changed, there is nothing to reset.
- How bad: low — the player must set the stop number again, and if
  they press Attack first the fight runs further than they set. Only
  when Suggest picks a different pair is a reset defensible.
- Suggested fix: in the good-attack branch, keep `stopWhen` when
  `result.from === attackFrom` (and, per the target-change rule,
  regardless of target), resetting only when the source changes.

## Tried, no fault found

- **The five fixes, re-broken.** The stop number is cut to 1 when the
  source falls to 2 armies (not just to 3, as in round 4) and the
  odds line then shows a real chance, not 0%. A failed odds answer is
  not kept, the empty-land attack with one free army is suggested
  also when a weak enemy attack exists beside it and when the source
  has one free army only because 3 of 5 are reserved, the attack
  target change by keyboard keeps the stop number, and the move
  target change by keyboard keeps the amount. All in
  `test_attack_page_8.py`; the mouse versions, the second-tab move,
  the host long wait and the fog Suggest are in
  `test_attack_page_6.py`, re-run.
- **Reach badges.** The badge for a land next to two sources uses the
  strongest source (9 free, not 3); a fully reserved source (3
  armies, 2 reserved, 0 free) is not in reach and shows no badge;
  under fog a known neighbour shows a chance and a hidden far land
  shows none; a secret ceasefire between two *other* seats shows no
  “pact” badge to seat 0; picking a source while the reach odds are
  still in flight keeps the pick and the badges arrive for that
  source.
- **Move names.** Exactly four reachable lands are all named; more
  than four use “any other land that is bright now” (round 4).
- **Two tabs, same seat.** A second tab attacking an empty land
  clears the first tab's attack pair; a second tab moving the source
  clears the first tab's move pair (round 4).
- **Watcher and host without a seat.** A watcher has no turn panel
  and no `.g-long-wait` line after 20 s of fake time; the host
  without a seat likewise (round 4).

## Suspicion, not proved (not findings)

- **A shared-border partner in the reach.** `attackChoices` lights
  shared-border partner lands and shows a chance, and `doAttack`
  confirms only ceasefires, so an attack on a shared-border partner
  can be made by hand without the confirm that Suggest's
  `promised()` applies. Not claimed: as in round 4, only holding the
  named land over the cap at the end of the turn breaks a
  shared-border pact, so the attack itself is not the break, and
  allowing it by hand while warning in advice is defensible.
- **A stale `refreshReach` badge after a live event.** Traced again:
  the guard compares `currentNumber()`, and the 120 ms
  `refreshSoon` reload updates `view.number` before a delayed odds
  answer lands. The in-flight pick test passes; no stale badge was
  made to survive a reload.
- **The long-wait sentence.** “The game goes on by itself after
  that” is only true when the deciding seat has a time limit, which
  the start page sets but a raw API-created seat may not. Not
  claimed: the page cannot see the limit, and the wording was
  accepted in round 4.
- **`Suggest` overwriting a pair picked while its odds are in
  flight.** As in round 4: the no-good branch guards on
  `attackTo === null` and on a player pick, and the good branch is
  what Suggest is for. No test held the fetch long enough to catch
  a pick made between the press and the answer.

## Unclear contracts and how they were read

- **The 3-second limit** in the task was read as a target, not as
  the operative bound: the same task fixes `@pytest.mark.timeout(40)`
  and “under 12 seconds”, and the game tests of the previous rounds
  run 3–5 s each (placement driving, reloads, fake-time waits). All
  new tests are under 6 s.
- **A move amount after a reload clears the destination** was read
  as belonging to the source (as `stopWhen` and as the `keepDraft`
  clamp itself), not to the destination it was set for. If the
  amount is meant to be tied to the destination, Fault 2 is a
  wording/consistency point only; Fault 1 stands either way.
- **A source with no reachable destination** was read as “no
  source”, following the free-armies and phase checks in
  `keepDraft`, not as a picked source with an empty list.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: a source with nowhere to send its armies is dropped.
- 2: the number belongs to the land the armies leave: only another source sets it anew.
- 3: Suggest keeps the stop number when the attacking land stays the same.
