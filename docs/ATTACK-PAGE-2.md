# Front end attack, round 2

Faults are reported, not fixed. Every fault below has a test in
`tests/web/test_attack_page_2.py` marked
`@pytest.mark.xfail(strict=True, reason="...")`. Each suspected fault was
checked three times before it was written down here.

## Part 1 — lost clicks

### Tournament, one tournament: Pause press held over a refresh is lost

- What I did: faked `GET /api/series/<id>` to answer `running` with a
  progress number that increased on every poll, held the mouse down on
  Pause, waited 5.6 s (past the 5 s poll), then released.
- What happened: the poll returned different data, the page rebuilt its
  controls, and the release landed on a new button. No stop call reached
  the server.
- What should have happened: as with the host's Pause button on the play
  screen, a press held over a refresh that only changes numbers must
  still click (or the button must not be rebuilt when only its
  surroundings change).
- How bad: high for a running tournament — the person pauses nothing
  and may not notice the press was lost until games keep running.

### Models: testing one model wipes an unsaved Add-a-model form

- What I did: opened AI models, opened the Add form, typed a name and an
  address, then pressed Test on a different, dead model card.
- What happened: when the test finished the whole model book was
  rebuilt; the Add form came back empty and closed.
- What should have happened: refreshing one card must not discard work
  in a form it does not concern.
- How bad: medium — typed addresses and names are lost; the person has
  to retype them, and may not realise the test caused it.

### Speech: first-load saved settings overwrite a typed address

- What I did: delayed `GET /api/speech` by 1.2 s, answering that speech
  is on at a saved address, and typed a different address before the
  answer arrived.
- What happened: the late answer overwrote the typed address with the
  saved one.
- What should have happened: a load that started before the person
  typed must not replace what they typed.
- How bad: medium — the person looks up the wrong program, or thinks
  their address was never entered.

### Chat: a reply event takes the cursor out of a half-written reply

- What I did: with a reply card open, typed a half-written reply and
  placed the cursor in the middle of it, then delivered an unrelated
  reply event.
- What happened: the composer was rebuilt. The words survived (they
  are copied back), but focus and the cursor position were lost.
- What should have happened: a refresh that does not concern the
  field being written must leave focus and cursor where they are.
- How bad: medium — on a phone or with a screen reader this reads as
  "my writing jumped away"; the next keystrokes may go nowhere.

Checked and no fault found in part 1: the tournament list's New
tournament button over a slow list load, a seat name on the new-game
page over a world refresh, the host's Pause held over the clock
(round-1 fix still holds), the replay Next button held while playing
(it steps and stops), and a chat message form over an unrelated
`talked` event.

## Part 2 — attack by clicks

### Chosen target's owner changes on a refresh: pair and Attack kept

- What I did: chose a pair by clicking, then made the next game view
  (intercepted `GET /api/games/<id>`, triggered by sending a chat
  message) show the target as owned by me with 5 armies.
- What happened: the turn panel still said "X attacks Y", "5 armies
  defend Y", showed odds against my own land, and kept Attack enabled.
- What should have happened: as when the *source* land's owner changes
  (which does clear the pair), a target that is no longer the enemy's
  must clear the pair, the odds and the Attack button.
- How bad: high — the screen lies about who defends the land and
  offers an attack the server must refuse; a player can press Attack
  expecting a fight and get only an error.

### Re-clicking the chosen target resets the stop number

- What I did: chose a pair, raised the stop number to 2 (odds fell,
  e.g. 97%), then clicked the same target land again.
- What happened: the pair stayed, but the stop number silently went
  back to 1 and the odds rose (e.g. 98%).
- What should have happened: clicking the target that is already
  chosen should leave the pair, including the stop number, as it is
  (re-clicking the source land cancels, by design).
- How bad: low — one click makes the attack riskier than the player
  set, without any sign that the number changed back.

Checked and no fault found in part 2: enemy land first (it picks a
neighbouring source of mine), then another enemy land, then another
own land that can attack (it becomes the new start); the same source
land twice (cancels); Cancel; the stop number and the odds following
the pair and the numbers in `/api/odds`; Suggest keeping a valid pair
with odds for that pair; and fog of war, where a neighbour target
shows real odds.

## Part 3 — replay and Play on from here

### Play on from here at the first event fails cryptically

- What I did: opened a finished game's replay, stayed at Event 1,
  pressed Play on from here and confirmed.
- What happened: the page stayed on the replay and showed only the
  toast "the save is damaged or unknown".
- What should have happened: either a new game from the start, or a
  plain sentence that this moment cannot be forked (no snapshot
  exists there yet), with the button disabled at Event 1.
- How bad: medium — the first moment a person tries is the one that
  fails, and the message says nothing is wrong with their save.

### A watcher cannot open a replay at all

- What I did: issued a watch link, stored only its watch token, and
  opened `#/replay/<id>`.
- What happened: "This replay could not be loaded — a seat, host or
  watch token is needed", no map, no fork button.
- What should have happened: the replay page uses the stored watch
  token (as the game page does), shows the public replay, and shows
  no Play on from here button.
- How bad: medium-high — watchers, whose whole point is looking, are
  locked out of watching a finished game move by move.

### Fork button vanishes for a person game when the browser holds a seat token

- What I did: opened the replay of a person-vs-bot game with both the
  seat token and the host token stored (the normal state of the
  host's own browser).
- What happened: the view came back as the seat, so Play on from here
  was hidden, although the browser holds the host token.
- What should have happened: holding the host token is what grants
  Play on from here, whatever seat view the page is showing.
- How bad: medium — the host who is also a player cannot fork their
  own game from its replay.

### Forking a person game discards the seat tokens

- What I did: with only the host token, forked a person game from its
  first snapshot, and looked at what was stored for the new game.
- What happened: the new entry had `seat: null, token: null` and only
  the host token, although the fork answer carries seat tokens.
- What should have happened: the person seat's token for the new game
  is kept, so the person can actually play the forked game.
- How bad: high for person games — the forked game looks playable
  (host view) but its person seat can never move in this browser.

Checked and no fault found in part 3: fork at the last event, fork
twice quickly (one dialog), highlights of a battle-free pacifist
game (no invented battles), jumping to the next important moment
while playing (playing stops), and replay of a still-running game
(says "still playing", host fork button present).

## Part 4 — watch links

### Reloading a watch link in a browser that also holds a seat becomes the seat

- What I did: stored a seat token and the host token, opened a watch
  link (header: "You are watching", no turn panel), then reloaded.
- What happened: the page came back as the seat — "Your turn: place",
  turn panel and composer visible.
- What should have happened: the browser opened the link as a
  watcher, so a reload must keep it a watcher (the watch token is
  stored); having a seat in the same browser must not silently turn
  watching into playing.
- How bad: high for privacy — the watcher suddenly sees their own
  private talk and can act, and may not realise the page changed
  sides.

### Ending a watch link leaves a stale, apparently live board

- What I did: watched a game, ended the link from the host side, and
  waited past the one toast (9.5 s).
- What happened: one toast, "You no longer have access to this game."
  — then the page kept showing the last board and header as if the
  game were still being watched, with no ended state.
- What should have happened: once the link is ended the page should
  say so and stop presenting the frozen board as current.
- How bad: medium — a watcher reads a board that no longer moves and
  may think the game has stalled rather than that they were cut off.

Checked and no fault found in part 4: a game going over while
watching (header says so, still no turn panel), a private message
(server answer and page show only "talk in private"), a secret pact
offer (no terms, no marker, no pacts for the watcher), an open-minds
game with a person in it (watcher still minds-closed, thoughts 403,
no private text), fog of war (every army number null for the
watcher), and POSTs with a watch token (403).

## Part 5 — map editor and own maps

### Leaving by hash navigation discards the last paint

- What I did: painted one land, then changed only the hash to the
  start menu and back, within the draft delay.
- What happened: the land was gone (0 lands). The draft timer is
  cleared on destroy instead of being flushed, and hash navigation
  fires no pagehide.
- What should have happened: leaving the editor keeps the last
  stroke, as a real reload does.
- How bad: medium — a person painting and checking the menu loses
  work with no sign it happened.

### Typing a map name never reaches the draft

- What I did: painted a land, waited for the draft, typed a map
  name, left and came back.
- What happened: the land survived, the name came back as "My map".
  The name field only redraws; it never schedules a draft.
- What should have happened: the name is part of the draft, like
  the lands.
- How bad: low — a named map silently reverts to the default name.

### Two tabs clobber each other's draft

- What I did: in one browser context, tab A painted a land; tab B
  opened the editor (it loaded A's draft), painted a second land;
  then tab A reloaded.
- What happened: tab A came back with only its own first land — the
  second tab's land was gone. Reloading A flushed A's older
  in-memory state over the newer shared draft.
- What should have happened: the newer draft wins, or each tab keeps
  its own draft; a reload must not resurrect older work over newer
  work.
- How bad: medium — two people (or one person with two windows)
  drawing at once lose each other's lands silently.

### The 61st land is refused without a word

- What I did: painted 61 separate single-cell lands.
- What happened: 60 lands, and the status still showed the tool's
  help text. The cap is enforced, but the person is never told.
- What should have happened: the status says the map holds at most
  60 lands, as the paint routine already knows.
- How bad: low — the 61st land simply does not appear, and the
  person may keep trying.

Checked and no fault found in part 5: undo/redo after rename and
after a region change, the smallest ready map (6 lands, no problems,
saves) and 5 lands (not ready), a 100-letter name (limited to the
30-character maximum, no crash), a deleted map id (plain "not
found" notice, empty drawing), and a deleted map handed to the
new-game form (falls back to a random world, no crash).

## Part 6 — scores and tournaments

### Scores cannot be sorted on a phone

- What I did: showed two score rows at 390 px wide and looked for
  the "Sort by Wins" control.
- What happened: the header row with all sort and help buttons is
  hidden at that size, so the button is not visible or reachable;
  the table stays sorted by Elo only. (On a desktop the same
  control works, and 200 rows render and sort.)
- What should have happened: sorting must be reachable at 390 px
  too, e.g. a sort control outside the hidden header row.
- How bad: medium-low — a phone user cannot check who wins most or
  plays most, only who has the highest rating.

Checked and no fault found in part 6: scores empty, one real game
and 200 fake rows at desktop and phone width (no horizontal
overflow), a 100-letter player name and junk rows (missing fields,
wrong types, a non-object row) rendering without console errors,
a tournament with no results, a real one-game tournament, a fake
200-game tournament with a 100-letter name at 390 px, and a list
of 200 fake tournaments.

## Afterwards, first part

Nine faults are repaired: the watch link (reload, ended), the replay of a watcher, the three about "Play on from
here", the two about attacking by clicks and the cursor in a half-written reply. While checking the repair of "Play
on from here" a worse fault came up on the server: the copy gave the host the keys of everybody's seats, so the host
of a running game could read the friends' secret pacts in a copy. A game with people at the table can now only be
copied when its minds are open (after its end, for example), the host gets the key of the own seat only, and the
friends join with the new room code (`tests/test_fork_people.py`).

## Afterwards, second part

The other eight are repaired too. On the way: the last change to a map draft wins, in whichever tab it is made, and a
model card that was drawn anew during its test no longer stays on "Testing…".
