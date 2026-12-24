# Front end attack, round 6 (page attack 4): getting into a game

Scope: the three steps on the start page (`src/pactbreaker/web/js/quickstart.js`),
the new-game page, joining by link and by code, saved games and the replay
(`src/pactbreaker/web/js/start.js`, `after.js`). The rules engine and server
were not changed, and no file under `src/` was changed. The findings of rounds
3 and 4 (`docs/ATTACK-PAGE-3.md`, `docs/ATTACK-PAGE-4.md`) were not reported
again; their fixes were re-tried and, where a fix only covers one path, that
is reported as a new finding (F9).

Every test is in `tests/web/test_attack_page_7.py` (25 tests: 12 passing,
13 `@pytest.mark.xfail(strict=True)`). The `web` fixture binds port 0; each
test carries `pytest.mark.timeout(40)`. Every test was run five times in a row
(12 passed, 13 xfailed each time). Every xfail was read once with `--runxfail`
and fails for the reason named in its `reason=`; each was first proved through
the real server and browser, never by reading the code alone. Boards were set
exactly with `web.new_game(...)` / `web.httpd.games()` and a reload, never
left to luck. The previous round's file still passes as a baseline:
`tests/web/test_attack_page_5.py` — 33 passed. The slowest tests are the
deliberately delayed ones (2.5–2.8 s).

## Findings

### F1 — The "New game with every setting" link stays live while "Setting up…"

**Where.** `quickstart.js:167` — the link is never disabled; `draw()`
(`quickstart.js:132`) disables only the choice buttons, the number buttons
and the Play button (the F4 fix).

**What happened.** Fill in a name, press Play now, and while "Setting up…"
is showing click "New game with every setting". The page goes to `#/new`;
when the held-back creation finishes, `playNow`/`enterGame` navigates away
again to `#/game/<id>`. The person who asked for every setting ends in a
game they did not start from that page.

**What should have happened.** The link is disabled while `busy`, as the
choice buttons are, or the in-flight `onPlay` must not navigate once the
person has left.

**How bad.** Low-medium: same family as F4, but the one control the F4 fix
missed still lets a click made in an apparently interactive page vanish
into a navigation the person did not choose.

**Suggested fix.** Set `q-all` disabled in `draw()` while `busy` (a link
needs `aria-disabled` handling, or swap it for a disabled button while
busy), and/or guard `playNow`'s navigation with a destroyed flag.

### F2 — Starting is not locked in: seats stay editable and leaving is hijacked

**Where.** `startGame` (`start.js:1846`) sets `creating` and disables only
the Start button (`renderStart`, `start.js:1818`); the seat and setting
controls stay live, the body is built from live `state` after
`lookAtModels()`/`settled()` (`start.js:1850-1851`), tokens are saved from
live `state.seats` after the create (`start.js:1890-1900`), and the screen
has no destroyed guard.

**What happened.** Hold `POST /api/games` back, press Start ("Starting…"),
then change Seat 1 from Me to a bot. The game is created for a person seat,
but `tokens.save` stores `seat: null, token: null` — the browser holds no
seat token for the game it just made. Reopening the join link cannot help:
`mineAlready` finds no token, and the seat is already taken.

**What happened, second proof.** Hold the same request, press Start, then
go to `#/`. When the creation finishes the page is hijacked back to
`#/game/<id>`.

**What should have happened.** Snapshot `state.seats`/`sentSettings()` before
the first `await`, use the snapshot for tokens and `enterGame`, and/or
ignore the result once the screen is destroyed.

**How bad.** Medium: a game the person wanted to play as themselves is
created with their seat token lost (until the host frees the seat). The
second proof is low on its own.

**Suggested fix.** Snapshot the seats and body before `await lookAtModels()`,
save tokens from the snapshot, and add a `destroyed` flag checked before
`tokens.save` and before navigating.

### F3 — A saved bot with an unknown bot name renders blank and Start stays on

**Where.** `savedSeats` (`start.js:409-415`) checks only `kind` and `name`;
`seatRow` (`start.js:1171-1182`) sets a bot select whose options come from
`BOT_WAYS`, and `missingThings()` (`start.js:1772-1785`) never checks `bot`.

**What happened.** Store `pactbreaker.new-seats` with a bot seat
`{kind: "bot", bot: "not-a-bot", name: "Ben"}` and open `#/new`. Seat 2's
bot select shows no choice at all, Start is enabled, and clicking Start
fails server-side with "bot must be one of …". The F1 fix dropped seats
with a bad `kind` or a non-string `name`; a bad `bot` slips through the
same hole.

**What should have happened.** Drop or coerce a seat whose `bot` is not in
`BOT_WAYS` (as the F1 fix does for kind/name), or flag it in
`missingThings()`.

**How bad.** Low-medium: damaged storage only, but exactly the storage case
F1 was fixed for, and the failure arrives only on clicking Start.

**Suggested fix.** In `savedSeats`, require `!seat.bot || BOT_WAYS[seat.bot]`
for bot seats (and the analogous string checks for `model_id`/`effort`).

### F4 — A person's typed name is lost when the seat kind goes round a loop

**Where.** `changeKind` (`start.js:1247-1264`): leaving a person seat
replaces the name with a plain table name (`tableName`), and coming back
only restores a name when `seat.name` is empty (`start.js:1253`), which it
never is after the replacement.

**What happened.** Name Seat 1 "Zebra", change it to a bot, change it back
to Me. The name is "Eve" (the first unused plain name), not "Zebra". The
same happens through AI.

**What should have happened.** Keep the person's name through a kind
round-trip, or restore `savedName()` when returning to Me. A plain word
like "Zebra" reveals nothing about who plays; the server already renames
bot/AI seats that would reveal a model or bot (`server.py:_hide_who_plays`).

**How bad.** Low-medium: a typed name silently becomes a different name.

**Suggested fix.** Remember the person name on the seat (e.g. keep it in a
separate field) and restore it on `me`/`friend`, or only replace the name
when it would reveal a bot/model/personality.

### F5 — A name of only control characters passes the join check

**Where.** `renderRoom` (`start.js:2721`) checks only
`nameInput.value.trim()`; the server (`server.py:2246-2247`) drops
non-printables and then rejects the empty result.

**What happened.** Set the join name to `"\u0001\u0002"` (paste, or a damaged
pre-fill). The page sends it; the server answers "please give a name" as a
toast, the inline name problem stays hidden, and the person is not told the
name itself is the problem. The quickstart and new-game name checks have
the same trim-only shape, but this one was proved on the join page.

**What should have happened.** A name with no printable character is a
missing name on the page, as a whitespace-only name already is.

**How bad.** Low: needs odd input, and the server does refuse it.

**Suggested fix.** Validate with a printable-character test (e.g. the name
after dropping non-printables and collapsing whitespace is non-empty) in
all three name fields, not just `trim()`.

### F6 — A whitespace-only stored name is prefilled as spaces

**Where.** `savedName()` (`ui.js:168-171`) returns a string as stored,
untrimmed; `saveName` (`ui.js:173-177`) would have removed it, so this
needs damaged storage.

**What happened.** Store `pactbreaker.name` as `"   "`. The quickstart name
field shows three invisible spaces and Play now then reports "Type the
name…". The F6 fix (round 4) made non-strings fall back to empty; a
whitespace-only string still goes through.

**How bad.** Very low: one extra prompt, and only with damaged storage.

**Suggested fix.** Return `name.trim().slice(0, 40)` in `savedName()`.

### F7 — A world code the preview refuses does not block Start

**Where.** `loadWorld` (`start.js:1357-1377`) sets `state.worldError` on a
refused code, but `missingThings()` (`start.js:1772-1785`) and
`renderStart` never look at it; `startGame` sends the previous
`state.code` or no `world_code` at all (`start.js:1885-1887`).

**What happened.** Type a bad world code, leave the field, and the preview
shows the error. Press Start anyway: the game starts — on the previous
code's world, or a fresh random world — with no sign that the code was
ignored.

**What should have happened.** Start stays disabled (with the preview's
error in the problems line) until a code the preview accepts is in the
field, or the typed code is cleared so the person sees a random world is
coming.

**How bad.** Medium-low: the person pays for a world they asked for and
gets another one, silently.

**Suggested fix.** Track whether the code input's text differs from the
last accepted `state.code`; include it in `missingThings()` while it is
unverified or rejected.

### F8 — A join lookup that is still running redirects after the person leaves

**Where.** `joinScreen` returns `{ destroy() {} }` (`start.js:2742`) and
`lookup()` (`start.js:2648-2668`) has no destroyed check before
`mineAlready` navigates (`start.js:2670-2682`).

**What happened.** Open a join link in a browser that already holds a seat
token for that game, leave for `#/` while the room lookup is in flight,
and the page is sent back to `#/game/<id>` when the lookup lands.

**What should have happened.** The lookup result is discarded once the
screen is gone (the pattern `after.js` already uses).

**How bad.** Low-medium: the person's explicit navigation is undone by a
request they started before leaving.

**Suggested fix.** Add a `destroyed` flag in `joinScreen`, set in
`destroy()`, and check it before `renderRoom`/`mineAlready` navigates.

### F9 — Reloading after a model is removed silently swaps in another model

**Where.** `seatRow` (`start.js:1140-1144`): when `seat.gone` is unset it
falls back to `state.models[0].id` and overwrites `seat.model_id`. The
F3 fix marks `seat.gone` only in `lookAtModels()`, which runs on the
Start press, not on load.

**What happened.** Add models Alpha and Beta, choose Alpha for Seat 2,
remove Alpha from the book in another window, reload `#/new`. Seat 2 now
sits with Beta, with no "Choose a model" state and Start enabled. The F3
test presses Start, where the fix does work; a plain reload does not.

**What should have happened.** A seat whose stored `model_id` is not in
the loaded book renders the "Choose a model" state (as `seat.gone` does)
and Start is blocked.

**How bad.** Medium-low: a game can start with a different AI than the one
chosen, with no sign of the swap. No wrong game is started only if the
person notices the select changed.

**Suggested fix.** In `seatRow`'s model branch, treat
`seat.model_id && !state.models.some(...)` the same as `seat.gone` (clear
the id, show "Choose a model"), not as a fallback to the first model.

### F10 — Exporting a running game as the admin always fails

**Where.** `api.exportGame` (`api.js:337-347`) sends only
`gameToken(id, "seat")` (seat, else host) and never the admin token;
`start.js:2576-2585` calls it from the admin-only saves page. The server
allows export while running only for the admin (`server.py:1725-1731`),
and for everyone once the game is over.

**What happened.** Open `#/saves` as the admin, take Export on a running
game: the server answers 403 ("export needs the admin, or a game that is
over") and the page toasts the error; no file downloads. A finished game
exports fine, because the seat/host token is then enough.

**What should have happened.** The export request carries the admin token
when one is held, as `api.games()`/`api.openGame()` already do.

**How bad.** Medium-low: an admin-only page has a button that can never
work for the games most in need of a backup.

**Suggested fix.** In `api.exportGame`, prefer `adminToken()` when held,
else the seat/host token.

### F11 — Changing the player count down and up discards seat choices

**Where.** `syncPlayers` (`start.js:1045-1061`) pops seats when the count
goes down and pads fresh bots when it goes up (also via `adjustSeats`,
`start.js:1910-1918`, e.g. after a preset change).

**What happened.** Make Seat 3 an AI, change Players 4 → 2 → 4. Seat 3 is
a fresh bot again: kind, model and name are gone.

**What should have happened.** Shrinking the table remembers the removed
seats and restores them when the count grows back, as typed names survive
a trip to the settings page and back.

**How bad.** Low-medium: a deliberate change of one number throws away
other, unrelated choices with no warning.

**Suggested fix.** Keep a `removedSeats` stash in `syncPlayers`/`adjustSeats`
and re-insert it on growth before padding with bots.

### F12 — A slow first join lookup renders over a faster second one

**Where.** `lookup()` (`start.js:2648-2668`) captures `code` but never
checks that it is still the code in the field when the response lands;
unlike `loadWorld`, it has no generation counter (`worldGen`,
`start.js:1352-1377`).

**What happened.** Look up room A (held back 900 ms), then immediately
look up room B. B renders, then A's late response renders over it.
Filling in a name and joining takes the seat in game A, not game B.

**What should have happened.** Only the newest lookup renders, as a
stale world preview already does.

**How bad.** Medium: the person joins the wrong game, under a name they
meant for another one, and takes that game's free seat.

**Suggested fix.** Add a lookup generation counter, or re-check
`normalizeCode(codeInput.value) === code` before `renderRoom`.

## Tried, no fault found

- **Counts and lengths.** Watch with 2 players + Short makes a 2-player,
  12-land, `round_limit` 10 game; the name survives a Computers → Watch →
  Computers round trip; the baseline file covers every who/count
  combination, damaged quickstart plans (nine values), and full storage
  (Play now still starts, no console error).
- **No model / dead model / disappearing model.** Empty book and dead
  model fall back to bots in Play now (baseline). Start re-reads the book
  (baseline F3 test); removal *inside* the `api.models()` → `quickTest`
  window is handled by the same non-ready verdict path and was not raced
  deterministically (see suspicions).
- **Every setting, and back.** First handover, second handover after
  editing, and after a started game the next `#/new` begins with the
  usual settings (baseline). A numeric-named saved seat is dropped and
  the page renders (new guard).
- **Joining by link and by code.** Lower-case, hyphenated and spaced
  codes work; one free seat asks only for a name; a full game says every
  seat is taken; wrong and short codes say so (baseline + new hyphen
  guard). Two people may use the same name (baseline; see unclear
  contracts). A 40-character strange name is kept as text (baseline). Two
  people joining at once: exactly one gets the seat, and the loser can
  then take the *other* free seat (new guard). The same link opened
  twice uses the held token and takes no second seat (baseline).
- **Friends dialog.** Code and address shown, "Copy the link" and
  "Copy the code" put exactly the right text on the clipboard, Escape
  still reaches the game (baseline + new copy-code guard).
- **Leaving and coming back.** A go-on card appears after reload (baseline).
  A finished game with a token, and one without a token, goes to the
  replay (baseline, F9 fix re-checked).
- **Replay.** Round and time left at Event 1 at all three speeds
  (Slow 800 ms, Normal 400 ms, Fast 200 ms, baseline); stepping keeps
  the round; the last event shows no "left" and disables Next event /
  Next important / Next betrayal (new guard); Fast play advances (new
  guard); the replay fits 390×844 with no horizontal overflow (new
  guard). Scores with no counted games shows "No scores yet"; an unknown
  replay id shows the plain "could not be loaded" panel with Try again
  (new guards).
- **Phone.** Start, new-game and join pages fit 390 px and Tab reaches
  the who-choices (baseline).

## Suspicions not proved (separate list — not findings)

- **Joining a finished game with a genuinely free seat.** Still not
  reachable in normal play, but now reachable in one step: join a game,
  finish it, then the host frees the seat. The page cannot tell — the
  room lookup returns only `game`, `title` and `free`, no phase — and
  the server's join accepts it, landing on the over screen. Whether
  this is a page, server or contract fault is unclear.
- **Deleting a saved game.** The saves page confirms, then always toasts
  "not available on this server yet": there is no `DELETE /api/games/ID`
  route and none is listed in `docs/FRONTEND.md`, though
  `store.delete` exists. The page handles the absence gracefully, so
  this is a contract question, not a proved page fault.
- **Menu go-on card for a finished game** goes to `#/game/<id>`, not the
  replay (the F9 fix covered the saves page only). The game page shows
  the over screen, so this is at most wording, not claimed.
- **`saveTest` with damaged `pactbreaker.model-tests`.** Traced in code:
  if the stored value is a JSON string, `all[modelId] = …` on a
  primitive throws in module strict mode; `quickTest` catches it and
  falls back to a bot even for a ready model. Not proved through the
  UI, which needs a working fake model server; not claimed.
- **`renderThoughts` with a `game_started` event lacking `names`** would
  call `gameNames.map` on null when a diary thought is present. The real
  server always sends `names`; only a mocked view could produce it.
- **"end pact pact" in the replay Pacts tab.** `buildPacts` appends
  `" pact"` when a signed pact has no `rounds`; `end_pact` is the only
  kind without rounds, and `pacts.sign` never emits `pact_signed` for it
  (it ends the old pact). Unreachable in a real game.
- **Friends 5 → 4 loses the extra-computers count** (clamped to 0 at 5
  friends, in `change()`). Arguably intended — the count cannot exist
  at 5 friends — so not claimed.
- **Duplicate join names.** Proved the page and server allow two seats
  named "Robin", but the room lookup returns only free seats, never
  taken names, so the join page cannot check duplicates from what it is
  given. Whether names must be unique is a server/contract question.

## Unclear contracts and how they were read

- **Seat names that reveal a bot/model.** The page keeps the typed name
  in the draft; the server renames revealing bot/AI names at creation
  (`server.py:_hide_who_plays`). Read as server authority, so F4 claims
  only the round-trip loss, not the renaming.
- **A bot seat with no valid bot, an AI seat with a removed model, and a
  world code the preview refused** are all read as "the page must not
  start with a setting it cannot show", following the F2/F3 precedents,
  even though the server's check only covers settings, not seats.
- **The 3-second limit** was read as a target for the new tests (the
  slowest is 2.8 s, the `pytest.mark.timeout(40)` as the hard limit).

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- F1, F2: who leaves while a game is set up stays where they are and is told that the game waits on the start menu. The seats are taken as they were when Start was pressed, so the own seat is never lost.
- F3, F9: an unknown bot becomes the usual one; a model that is gone has to be chosen anew, also after a reload.
- F4, F11: a person's name and the seats taken away by a smaller number come back.
- F5, F6: `cleanName` in ui.js: signs nobody can see are no name.
- F7: a world code that does not work blocks Start and stays in its field.
- F8, F12: only the newest look at a room counts, and none after leaving. The tests for F8 and for leaving during a start compared the address in a way that could never be true; corrected, both fail on the old code and pass now.
- F10: the owner's key is used for the export.
