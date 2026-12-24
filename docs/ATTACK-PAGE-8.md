# Front end attack, round 5 (page attack 5 start): getting into a game

Scope: the three steps on the start page (`src/pactbreaker/web/js/quickstart.js`),
the new-game page, joining by link and by code, saved games and the replay
(`src/pactbreaker/web/js/start.js`, `after.js`). The rules engine and server
were not changed, and no file under `src/` was changed. The findings of
`docs/ATTACK-PAGE-5.md` and `docs/ATTACK-PAGE-6.md` were not reported again;
their fixes were re-tried, and where a fix only covers one path that is
reported as a new finding below.

Every test is in `tests/web/test_attack_page_9.py` (16 tests: 11 passing,
5 `@pytest.mark.xfail(strict=True)`). The `web` fixture binds port 0; each
test carries `pytest.mark.timeout(40)` and in practice runs in under 3 s
(the slowest call in a full run was 2.01 s). The whole file was run five
times in a row (11 passed, 5 xfailed every time). Every xfail was read once
with `--runxfail` and fails for the reason named in its `reason=`. Boards
were set exactly with `web.new_game(...)` and a reload, never left to luck.

## Findings

### F1 — A person's typed name is lost across a reload when the seat kind goes round a loop

- **Where.** `persistSeats` (`start.js:814-826`) stores `kind, open, name,
  bot, model_id, effort, personality, personalityText, more` — but not
  `personName`, which `changeKind` (`start.js:1270`) sets so the name is
  found again when the seat comes back to a person.
- **What happened.** Name Seat 1 "Zebra", change it to a bot, reload `#/new`,
  change it back to Me. The name is "Ada" (the first unused plain table
  name), not "Zebra". The same round trip without a reload keeps "Zebra"
  (new guard `test_person_name_survives_bot_then_llm_then_me`).
- **What should have happened.** The name survives a reload as it survives
  an in-page round trip: `personName` is part of the saved table.
- **How bad.** Low-medium: a typed name silently becomes a different name,
  the same loss the previous round fixed in the page but not in storage.
- **Suggested fix.** Include `personName` in the `persistSeats` map (and
  restore it in `savedSeats` if a seat needs it), or keep the person's name
  in a field that is always saved.

### F2 — "Add a seat" after shrinking the table loses the stashed seat

- **Where.** `fillSeats` (`start.js:1061-1068`) stashes seats a smaller
  number took away in `sentAway` and restores them when the number grows
  again, but the "Add a seat" button (`start.js:1101-1104`) pushes a fresh
  bot *before* calling `syncPlayers(state.seats.length)`, so the length
  never grows and `fillSeats` never restores.
- **What happened.** Make Seat 3 an AI, change Players 4 → 2, then press
  "Add a seat". There are three seats, but Seat 3 is a fresh simple bot,
  not the AI. Growing the table by the Players number instead restores it
  (previous round's guard).
- **What should have happened.** Both ways of growing the table restore
  the stashed seat, as the Players number does.
- **How bad.** Low-medium: a deliberate choice (kind, model, name) is
  thrown away by an unrelated click, with no warning.
- **Suggested fix.** Make "Add a seat" call `syncPlayers(state.seats.length
  + 1)` and let `fillSeats` restore or pad, instead of pushing a bot first.

### F3 — Choosing an opponent count overwrites the watched-player count

- **Where.** `quickstart.js:118` — the Computers number button calls
  `change({ computers: n, watched: Math.max(2, n) })`, writing the
  opponents' count into the Watch count.
- **What happened.** Choose "I only watch" with 6 players, switch to
  "Computers" and choose 1 opponent, switch back to "I only watch". The
  pressed count is 2, not 6.
- **What should have happened.** The three who-choices keep their own
  counts: changing opponents does not rewrite the watched count, just as
  changing the watched count does not rewrite the opponents' count.
- **How bad.** Low: a choice is silently undone by a later, unrelated one.
- **Suggested fix.** Drop `watched: Math.max(2, n)` from the computers
  button; the counts are independent and `between()` already keeps each
  in range.

### F4 — Leaving and coming back during "Play now" is hijacked to the new game

- **Where.** `goneFrom` (`start.js:471-476`) only compares the current
  `location.hash` with the hash captured when `playNow` started. There is
  no destroyed flag on the quickstart box.
- **What happened.** Fill in a name, press Play now, click "New game with
  every setting", then go straight back to `#/`. When the held-back
  creation finishes the page is sent to `#/game/<id>` — even though the
  person has just come back to the start menu on purpose. Staying on
  `#/new` is not hijacked (previous round's fix).
- **What should have happened.** Once the person has left the start page,
  the in-flight `playNow` must not navigate, even if they return to the
  same address meanwhile.
- **How bad.** Low-medium: an explicit navigation is undone by a request
  started before it; the new game does wait on the start menu in the
  staying-away case, so only the return case loses.
- **Suggested fix.** Give the quickstart box a destroyed flag (set when
  the menu screen is destroyed) and check it in `playNow`/`enterGame`
  instead of, or in addition to, the hash comparison.

### F5 — Leaving and coming back to `#/new` during "Starting…" is hijacked

- **Where.** Same hash-only check: `startGame` captures `page` at
  `start.js:1875` and `enterGame` (`start.js:471-488`) navigates whenever
  the current hash equals it; `newGameScreen`'s `destroy()` keeps no
  "in-flight start" flag.
- **What happened.** Press Start, go to `#/` while "Starting…" shows, then
  go back to `#/new` (a fresh page, Start enabled again). When the
  creation finishes the fresh `#/new` is replaced by `#/game/<id>`. The
  token is saved from the snapshot, so the game itself is sound; only the
  navigation is wrong.
- **What should have happened.** The first screen's start belongs to the
  first screen: a new `#/new` visit stays put, as a visit to `#/` does.
- **How bad.** Low: the person ends in a game they may have wanted to
  leave behind; the seats and token are not lost.
- **Suggested fix.** Add a destroyed flag in `newGameScreen`, set in
  `destroy()`, and check it before `roomDialog`/`enterGame` navigate
  (the pattern `after.js` and the join screen already use).

## Tried, no fault found

- **Quickstart counts and lengths.** The previous round's guards still
  pass (all who/count combinations, watch with 2 players + Short making a
  12-land game, damaged quickstart plans, full storage). New guards:
  the name survives a Computers → Watch → Computers trip (previous file),
  friends 1 with 0 computers opens the friends dialog, and the dialog's
  "Copy the link" puts exactly the join address on the clipboard.
- **No model / model disappearing.** With an empty book Play now falls
  back to bots (previous file). New guard: a model removed from the book
  *after* it was chosen for a seat, but before Start is pressed, is
  caught by `lookAtModels` — Start re-reads, the seat goes back to
  "Choose a model", and no game is created. A reload after removal was
  already guarded in the previous file.
- **Every setting, and back.** New guard: handing a changed plan to
  `#/new` (2 seats) and coming back and forth between the two pages
  keeps the 2-seat table, not the default 4.
- **Joining by link and by code.** Lower-case and hyphenated codes work
  (previous file). New guards: a wrong code says "No game with that
  code.", a game whose open seats are all taken says "Every seat is
  taken", a 40-letter name is accepted for a single free seat (no seat
  choice shown), and two people joining the same seat at the same moment
  leave exactly one with it. The loser-can-take-the-other-seat guard
  from the previous file still passes.
- **The friends dialog.** Code and address shown, "Copy the code" (previous
  file) and "Copy the link" (new guard) put the right text on the
  clipboard.
- **Leaving and coming back.** A go-on card appears after reload
  (previous file). The two new xfails are the return-to-the-same-hash
  cases above, not the leave-and-stay cases.
- **Replay.** New guard: round and time left at Event 1 at all three
  speeds on a served view of at least 240 events (Slow 3 min, Normal
  2 min, Fast under 1 min), stepping keeps the round. New guard:
  changing speed while playing takes effect at once (Slow to Fast
  reaches Event 3 within 1.2 s). The last-event, phone-fit, unknown-id
  and fast-play guards from the previous file still pass.
- **Phone.** The start page fits 390×844 with no horizontal overflow
  (new guard; new-game and join pages in the previous file).

## Suspicion, not proved (separate list — not findings)

- **Joining a finished game with a genuinely free seat.** As in the
  previous round: the room lookup returns only `game`, `title` and
  `free`, no phase, and the server's join has no phase check, so a host
  freeing a seat after the game is over would let a joiner land on the
  game page. Whether this is a page, server or contract fault is
  unclear, and a finished game with a free seat is not reachable in
  ordinary play; not claimed.
- **A seat removed with the × button is not stashed.** Removing Seat 2
  with × and then growing the table pads a fresh bot, while shrinking
  with the Players number stashes. I read the × button as an explicit
  removal (the Players number is the shrink that stashes), so this is
  not claimed on its own; the "Add a seat" case in F2 is the same
  stashing that does not happen, through a control that looks like the
  Players number growing.
- **`saveTest` with a non-object `pactbreaker.model-tests`.** As in the
  previous round, traced only: a stored string would make
  `all[modelId] = …` throw and `quickTest` fall back to a bot. Not
  proved through the UI, and damaged storage was left out of this round.
- **The menu go-on card for a finished game** goes to `#/game/<id>`,
  not the replay (the saves page was fixed for this). The game page
  shows the over screen, so this is at most wording, not claimed.

## Unclear contracts and how they were read

- **Seat names that reveal a bot/model.** The page keeps the typed name
  in the draft; the server renames revealing bot/AI names at creation
  (`server.py:_hide_who_plays`). Read as server authority, so F1 claims
  only the round-trip loss, not the renaming.
- **Whether the watched count follows the opponents' count.** There is
  no contract line; F3 reads `change({ computers: n, watched: … })` as
  a bug because the two counts are otherwise independent choices that
  each survive a trip through the other who-choice (the opponents'
  count survives a trip through Watch).
- **The 3-second limit** was read as a target for the new tests (the
  slowest call is 2.01 s, `pytest.mark.timeout(40)` as the hard limit),
  as in the previous round.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- F1: the name is kept in the saved table.
- F2: Add a seat brings back a seat that a smaller number took away.
- F3: each of the three ways to play keeps its own count.
- F4, F5: what counts is whether the same page is still open, not whether the address is the same.
