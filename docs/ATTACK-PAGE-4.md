# Front end attack, round 4: getting into a game

Scope: the three steps on the start page (`src/pactbreaker/web/js/quickstart.js`),
the new-game page, joining by link and by code, saved games and the replay
(`src/pactbreaker/web/js/start.js`, `after.js`). The rules engine and server were
not changed.

Every test is in `tests/web/test_attack_page_5.py` (22 passing, 9
`@pytest.mark.xfail(strict=True)`). Each xfail was run once with `--runxfail`
and fails for the reason named in its `reason=`; each failing suspicion below
was first proved with a throwaway probe through the real server and browser
before it was written down. No test uses a fixed port (the `web` fixture binds
port 0); most tests run in under 3 s, the two xfails that wait for a timeout
in the current code take 4–9 s.

## Findings

### F1 — A damaged saved seat table makes the new-game page unusable

**Where.** `start.js:626,632` — a saved `pactbreaker.new-seats` array is taken
as-is whenever it is non-empty; `seatRow` (`start.js:1091`) then reads
`seat.kind` on a null entry.

**What happened.** With `pactbreaker.new-seats` set to `[null]`, opening `#/new`
shows "The settings could not be loaded — Cannot read properties of null
(reading 'name')" and no form at all. The settings load fine; the message
points at the wrong thing, and the person has no way to recover except clearing
browser storage by hand.

**What should have happened.** Bad entries are dropped, and a table with no
usable seat falls back to the default four seats, as a damaged quickstart plan
already does (`quickstart.js:25-37`).

**How bad.** Medium: the whole new-game page is dead on that device until the
storage is cleared, with a misleading reason. Damaged storage is exactly the
case the quickstart plan already guards against.

### F2 — A "Me" seat with no name keeps Start enabled

**Where.** `start.js:1758` — `missingThings()` only requires a name for kinds
`"me"` and `"friend"`, but `changeKind` (`start.js:1230-1234`) turns both into
`kind: "person"` (with `open` set). A non-open person seat is never checked.

**What happened.** Make seat 2 a friend, clear its name, then change it to Me.
The name stays empty, Start stays enabled, and the problems line is empty.
Clicking Start sends an empty name and the server rejects it with
"seat 1: the name is empty" (0-based, while the page calls it Seat 2).

**What should have happened.** A non-open person seat needs a name, exactly
like a `"me"` seat: Start disabled and "Seat 2 needs a name" shown.

**How bad.** Medium-low: the game does not start, but the button lies about
being ready and the error uses the server's seat numbering.

### F3 — A model removed while the new-game page is open leaves Start enabled

**Where.** `start.js:1123-1125` (a re-render silently swaps a missing model for
the first one in the book) and `start.js:1815` — `startGame()` waits for the
settings check, but nothing re-reads the model book, and `missingThings()`
(`start.js:1761`) checks against the stale `state.models`.

**What happened.** Choose a model for seat 2, then remove that model from the
book in another window. After waiting, Start is still enabled and the select
still shows the removed model. Clicking Start sends the stale `model_id` and
only then fails, with the server's "model_id must name a model in the book".

**What should have happened.** Before starting, re-read the model book (or
disable Start and say "choose a model") when a seat's model is no longer in it,
as happens when the page is (re)loaded.

**How bad.** Medium-low: no wrong game is started, but a choice the person made
is silently kept after the model is gone, and the failure arrives only on
clicking Start.

### F4 — Choices clicked while "Setting up…" are silently lost

**Where.** `quickstart.js:83-84` — `change()` returns at once while `busy`;
`draw()` (`quickstart.js:130-131`) disables only the Play button and the name
field, leaving the who / count / length buttons enabled.

**What happened.** With the create request held back, click "Long" while Play
shows "Setting up…". The button stays enabled but `aria-pressed` stays false,
and the game starts with the old length. Nothing tells the person the click
did nothing.

**What should have happened.** Either disable the choice buttons while busy,
or accept the change for the next visit (as `change()` already stores it).

**How bad.** Low-medium: one click, made while the page looks interactive,
vanishes without a sign. The same loss was already found and fixed for other
buttons in round 2.

### F5 — Going to every setting and back loses the plan and the typed name

**Where.** `quickstart.js:69` (typing a name only sets `changed`; the name is
stored only in `play()`, `quickstart.js:145`), `start.js:278` (the link hands
the plan over only when it changed during that visit), and `start.js:624-632`
(the new-game page consumes the hand-over once and does not persist the
handed-over seats on boot).

**What happened.** Choose 5 opponents, Short, name "Robin", go to "New game
with every setting" (summary: 6 players · 30 lands · ends after 10 rounds),
then Back. The name field is empty again. Going to every setting a second time
shows "4 players · 24 lands · last one standing wins" and seat 1 named "Ada".

**What should have happened.** The remembered plan (already stored by
`change()`) and the typed name survive a trip to the settings page and back,
as they do for the seat names edited on that page.

**How bad.** Medium: every choice made on the three steps is thrown away by a
round trip that should only add detail.

### F6 — A non-string stored name is shown literally as "[object Object]"

**Where.** `ui.js:172-175` — `store.get` returns the raw string when JSON
parsing fails; `quickstart.js:68` and `start.js:2648` then do
`String(store.get(NAME_KEY, "") || "")`, so a stored object becomes the text
`[object Object]` (a stored number becomes its digits, etc.).

**What happened.** With `pactbreaker.name` set to a JSON object, the name field
on the start page and on the join page is prefilled with "[object Object]".
Pressing Play now / Join without touching it would send that as the person's
name.

**What should have happened.** Only a string name is prefilled; anything else
falls back to empty, as damaged plans already do.

**How bad.** Low: the odd text is visible in the field, so a careful person
notices; a hurried one joins as "[object Object]".

### F7 — Reopening a join link in a browser that already joined says "Every seat is taken"

**Where.** `start.js:2627-2634` — `renderRoom()` looks only at the room's free
seats; it never checks `tokens.forGame(id)` for a seat this browser already
holds.

**What happened.** Join a game in one tab, then open the same `#/join/<code>`
link in a second tab of the same browser (same storage, token present). The
page says "Every seat is taken. Ask your friend to free one." — although this
browser holds a valid token for the seat and could simply go to the game.

**What should have happened.** If this browser already holds a seat token for
the game behind the code, go to the game (or say the seat is already theirs);
"free one" is wrong advice for them.

**How bad.** Medium: a friend who opens the link twice (new tab, accidental
second tap) is told their seat is gone and may ask the host to free it,
invalidating their own token.

### F8 — Clearing the join name does not forget it

**Where.** `start.js:2651-2652` — the name input stores on `input` only when
the trimmed value is non-empty, and never removes the stored name.

**What happened.** Type "Robin", clear the field, reload: the join page
prefills "Robin" again. The quickstart name has the opposite problem (F5):
it is stored only on Play now.

**What should have happened.** Clearing the field removes the stored name, so
what is remembered matches what is shown.

**How bad.** Low: a stale name reappears; if the person joins without looking,
they go under a name they just deleted.

### F9 — A finished game on the saves page without a token keeps "Go on"

**Where.** `start.js:2480,2498-2512` — `entry.finished` is only set by
`enrichSaveCards`, which only runs for games this browser holds a token for.
The saves list itself already carries `status` for live games
(`server.py:1186-1187`), which `saveLineText` already uses to say "Finished".

**What happened.** A finished bot game, viewed from a browser with no token
for it, shows "Finished · Players and round need a token…" with primary
button "Go on". Clicking it calls open, which answers 409, and the page toasts
"This game is open in another window…" — the game is finished, and the
"Watch" link next to it is the way to see it.

**What should have happened.** A card whose status says finished shows "See
how it went" and goes to the replay, with or without a token, as it already
does when a token is held.

**How bad.** Low-medium: the finished game is one extra, confusing click away
from its replay, with a wrong explanation.

## Tried, no fault found

- **Counts and lengths.** `seatsOf` gives 2–6 players for every who/count
  combination; in the UI, 5 friends shows no computers row, 2 friends allow
  0–3 computers, watching 6 needs no name, Short says "over after 10 rounds".
- **Damaged quickstart plan.** Nine damaged `pactbreaker.quick-plan` values
  (string, array, floats, 99, negative, wrong types) all render 2–6 seats
  with Play enabled.
- **Full storage.** With `localStorage.setItem` throwing on every call, Play
  now still starts a game and no console/page error appears.
- **No model / dead model.** Play now with an empty book and with a dead
  model in the book both fall back to bots; no cloud model is seated by
  itself (existing test).
- **Every setting, first handover.** 5 opponents + Short + "Robin" arrives as
  "6 players · 30 lands · ends after 10 rounds" with seat 1 named Robin.
  An AI seat with no models in the book disables Start and offers
  "Add a model".
- **Joining by link and by code.** Lower-case code works, one free seat asks
  only for a name, a full game says every seat is taken, a wrong 8-letter
  code says "No game with that code" and shows the code row, a short code
  says "A room code is eight letters." Two people joining the same moment:
  exactly one gets the seat, the other gets "this seat is taken" and the
  button back. Two people may use the same name (distinct seats and tokens;
  see suspicions). A 40-character / strange name (`Róbin & <Co> 123456`) is
  kept as text.
- **Friends dialog.** Code and address shown, "Copy the link" puts exactly
  `…/#/join/<CODE>` on the clipboard, Escape closes the dialog and still
  reaches the game.
- **Leaving and coming back.** A menu go-on card appears after reload and
  opens the game; a finished game with a token shows "See how it went" and
  opens the replay.
- **Replay.** With a 200+ event view, at Event 1 the position reads
  "Round 1 of 1" and the time left matches the speed (Slow 800 ms, Normal
  400 ms, Fast 200 ms); stepping on keeps the round. Phone 390×844:
  start, new-game and join pages stay within 390 px, and Tab reaches the
  who-choices.

## Suspicions not proved (separate list — not findings)

- **Joining a finished game with a genuinely free seat.** Not reachable in
  normal play: an open person seat blocks placement, so a game cannot
  finish with a seat still free (only the host freeing a seat after the
  end could produce one). No test was written for it.
- **Duplicate join names.** Proved the page and server *allow* two seats
  named "Robin", but the room lookup returns only free seats, never taken
  names, so the join page cannot check duplicates from what it is given.
  Whether names must be unique is a server/contract question, not claimed
  as a page fault.
- **"Go on" for a running game in a tokenless browser.** The 409 toast is
  the page's gloss on the server's "this game is open already"
  (`server.py:1340-1341`, reissue only when `host_token == ""` after a
  restart). The wording could be clearer, but the refusal is server
  semantics, so this was not marked as an xfail.
- **A model disappearing between `api.models()` and its test in Play now.**
  Only the dead-model fallback was proved; a removal inside that sub-second
  window is handled by the same non-ready verdict path but was not raced
  deterministically.
- **Replay time rounding.** `Math.round(left / 60)` shows "2 min left" for
  91 s remaining. Treated as intended: the existing replay test asserts
  the same rounding formula.

## What became of the findings

2026-12-24, all nine fixed; the tests are ordinary tests now.

- F1: only usable seats are read from the storage; fewer than two: the usual table.
- F2: a person seat that is not open needs a name.
- F3: Start looks at the model book again first; a model that is gone has to be chosen anew, the page does not pick one. The test presses Start now: a page cannot know at once what another window did.
- F4: the buttons are switched off while a game is being set up, since that game is on its way with the old choice. The test was changed to this.
- F5: the plan, the name and the settings of the page with every setting stay until a game starts.
- F6, F8: one place reads and keeps the name (`savedName`, `saveName` in ui.js).
- F7: who holds a seat goes straight to the game, also while other seats are free: before, a second visit could take a second seat.
- F9: the card uses the state the list already has.
