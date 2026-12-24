# Front end, attack round 1

Scope: the web pages written by somebody else (`src/pactbreaker/web/`), broken with the
attack list of the front end brief: text from others, secrets, hands faster than the
server, a bad connection, the new game page, keyboard only.

Every test is in `tests/web/test_attack_page_1.py`. A test that fails today carries
`@pytest.mark.xfail(strict=True, ...)` and one entry below. Tests that pass today are
plain regressions — they are documentation that the attack did not find anything.
No src/ was changed and nothing was repaired.

## Part 1: text from others

What I did: gave the page names, a model name and a message with HTML, quotes,
right-to-left characters, 500 letters without a space and emoji; checked that nothing
runs and that the page stays within the 390 px window.

### F1 — Long names are not wrapped: the page gets wider than the 390 px window

**Where.** `game.css`: `.g-turn-sentence` has no `overflow-wrap`, and at
`max-width: 640px` `.g-turn` is `position: static; overflow: visible`. A 100-character
seat name (the server's limit) sits in the sentence "<mark> <name> is <phase>" —
when the *other* player is whose turn.

**What happened.** With two people whose names are a 100-character word with no
space, the page is 569 px wide in a 390 px window (`documentElement.scrollWidth`).
The page shows a horizontal scrollbar and the map is pushed off to the side.

**What should have happened.** The name wraps (or is clipped with an ellipsis); the
page stays at 390 px.

**How bad.** Whole phone screen pushed sideways — the map and the turn panel are not
visible without scrolling. Every player whose name is long (or any long word in the
sentence) hits this. Bots with long names are rare but people can type 100 characters.

### F2 — Long model name in the model book: page wider than the 390 px window

**Where.** `start.css`: `.s-model-list` is `auto-fit, minmax(280px, 1fr)` and
`.s-model-name` (h2) has no wrapping. The model book route is `#/models`.

**What happened.** A model named with a 200-character word without a space: the page
is 1756 px wide in a 390 px window — the model card and the whole page overflow.

**What should have happened.** The name wraps; the page stays at 390 px.

**How bad.** Every model in the book with a long display name (or a 500-letter model
name in the add-a-model dialog) makes the page unreadable on a phone. The model book
is the admin screen for connecting models, so a phone user checking a name hits it.

### Passed (no fault found)

- HTML in names (`<img onerror>`, `<script>`) does not run and no foreign element is
  created; the text is shown as words.
- A message with HTML, RTL and 500 letters without a space renders as text, creates no
  elements and stays within 390 px.
- Names with emoji and RTL do not break the layout while it is the person's turn
  (strip 352 px, page 390 px).

## Part 2: secrets while minds are closed

What I did: seeded a private message and a secret pact between seat 1 and seat 2 of a
three-person game, and (with fog on) let seat 0 watch an army count. Checked, on the
page of seat 0, in the page's HTML, in browser storage, in every server answer and in
the live stream: no other seat's private message, secret pact, thoughts, model name
or, with fog, army number may be there. Also reloaded, went back, opened a second
game in the same tab, and re-checked.

### Passed (no fault found)

- A private message from seat 1 to seat 2 arrives on the wire, but seat 0 never sees
  it: not in the page text, not in the HTML, not in localStorage, not in the view, not
  in the live stream, and the thoughts endpoint answers 403.
- A secret ceasefire (both parties, stakes, hidden terms) is invisible to seat 0: not in
  the view, not in the page HTML, not in the stream. Seat 2's view does carry the offer
  (its own), as it should.
- With fog on, seat 0's view shows `armies: null` for lands it must not scout, own lands
  keep their counts, and the page paints `data-armies="unknown"` on hidden lands.
- After a reload and after the back button, the marker is still absent.
- A second game opened in the same tab does not show the first game's secrets; with no
  token for the second game on this device the page stays inert.

The same-browser "open another seat's link" case is structural: tokens live in one
localStorage per browser profile and are per game, not per page, so a second tab may
hold the same seat's token (by design) and the same page must not leak one game into
the other — covered above. No foreign secret was seen; no page showed a thought,
model name or army number it should not have.

## Part 3: hands faster than the server

What I did: played through a real two-person game on the attack phase page and drove
the front end faster than the server can answer: double clicks on Attack, on End
turn, on Send, on the Send-offer button, on Start; a land click while the answer is
under way; two tabs on the same seat both placing armies; ending the turn with armies
planned but not placed; and the turn changing while the offer form is open.

### F3 — The offer form stays open and sendable after the turn changes

**Where.** `chat.js`: `compose()` closes the offer panel only when the waiting list
has reply/answer entries, the seat is gone or `canWrite()` is false. After the
person ends their turn (attack → next turn), the chat re-renders the composer but
leaves `.c-offer-panel` open — with `Send offer`, `Cancel` and `Add another land` all
still enabled — and never tells the user the turn moved on.

**What happened.** Opened the offer form in the attack phase, ended the turn, then
clicked `Send offer`: the form did not close and did not disable itself. The page did
not tell the user the turn moved on (the last view is silently reloaded). The offer
sent was accepted by the game because it was legal in the new phase — but it went out
with stale values (empty terms, the summary of the pre-turn-change data) and no
confirmation that the turn had changed. A user who does not watch the chat pane can
send a stale offer and never notice.

**What should have happened.** The offer form closes or disables its buttons when the
turn changes, and the user sees that the turn moved on.

**How bad.** A user who cannot keep an eye on the chat pane (phones, tabs in the
background) can send a stale offer or an offer built on stale data; the page at least
tells the truth on every other channel, so this one gap is inconsistent. Not a
secret leak — the worst case is a badly-worded or wrong-turn offer, which is refused
by the game rules when the phase changed to one where offers are not allowed.

### Passed (no fault found)

- Double-clicking Attack, End turn, Send and the offer-Send button, and double-clicking
  Start on the new-game page, all send exactly one action to the game. The server
  keeps a strict busy/stale guard, and the buttons go inert while in flight, so a
  second click is swallowed.
- A land click while the place answer is under way (verified with a deliberately slow
  server route) is ignored; exactly one `placed` event is recorded for the seat.
- Two tabs on the same seat both placing armies: exactly one placement is recorded.
  The loser tab's send is refused (stale number) and its page refreshes silently to
  the current state; neither page crashes.
- Ending the turn with armies planned but not placed: the placement phase stays put —
  the keyboard `e` does nothing in placement, no turn is ended, and no armies are
  lost. The planned armies stay in the draft until the user places them or starts
  over.

## Part 4: a bad connection

What I did: played the placement phase with the server routed to answer slowly, with a
500, with a broken body and with a broken live stream. The page must say what went
wrong in plain words and recover without a reload.

### F4 — A broken JSON answer is silent

**Where.** `api.js`: `readJson()` catches a JSON parse error and returns `{}`. Then
`call()` returns `{}` and `game.js` silently refreshes the view from the server.

**What happened.** Answered a `POST /act` with `200` and a broken body. The page
showed no toast and no message: the user kept seeing the placement panel with
"Place armies" and the stale draft, exactly as if nothing had gone wrong.

**What should have happened.** A plain-words error — "the server gave a bad answer"
or similar — telling the user to try again.

**How bad.** A user cannot distinguish "the server is broken" from "the server is
slow"; the page looks alive while nothing went through. Worst for people who do not
watch the status line and trust the button click.

### F5 — A slow answer stays silent

**Where.** `game.js`: the action path sets `busy = true` and inerts the turn panel
synchronously, but no text is rendered anywhere that says "working…".

**What happened.** Held the `POST /act` answer for 2.5 s and clicked Place armies.
Nine hundred milliseconds into the wait the page showed nothing about what was
happening — just the placement panel. (It did recover, correctly, when the answer
arrived.)

**What should have happened.** A plain-words message while the answer is under way
("The server is slow to answer — this can take a while…").

**How bad.** A phone user (or anyone who cannot keep an eye on the screen) cannot tell
a slow server from a frozen one and may click again or leave.

### F6 — A broken live stream is silent

**Where.** `game.js` `startLive()` / `api.js` `live()`: on a stream failure the
loop reconnects and waits with a backoff, but `onState("reconnecting")` renders no
message anywhere — the page sits on its last view and silently retries.

**What happened.** Answered the live stream with a truncated/broken SSE body. After
two seconds the page showed no message: the last view ("Your turn: placing armies")
stayed, with no sign the stream had broken or that the page was reconnecting.

**What should have happened.** A plain-words note that the connection was lost and
that the page is reconnecting, plus a plain way for the user to know the page is
current again once it is.

**How bad.** A player watching a stream go dead sees a frozen game and cannot tell
whether the bots are still playing. Worst on a slow connection, where this is common.

### Passed (no fault found)

- A 500 on the first view answer renders a plain panel — "Could not open the game",
  the reason, a "Try again" button and a link back to the start menu — and the
  page recovers from a retry without intervention.
- A 500 on the `POST /act` answer is shown as a toast with a plain-words message,
  and the game stays usable afterwards (the placement draft stays, the buttons
  re-enable).

## Part 5: the new game page

What I did: opened the new game page (`#/new`) several times — 2 and 6 seats, all
seats on the same model, a drawn map selected from the world choice, a wrong world
code, the Back button and the New-game link again — and checked what the Start button
sends against what the page shows.

### Passed (no fault found)

- 2 and 6 players render honestly: the players select's options, the seat rows and
  the "at most N players" caption all follow the setting. Six seats render six rows
  with a who/name/kind select each.
- All seats the same model: the form renders two model selects pointing at the same
  model; the Start button is honest about what is waiting (it stays disabled until
  the seats have names and a model).
- A drawn map is honoured: the world choice lists it, the size choice is replaced by
  the number of lands ("9 lands, from the map editor"), the player cap follows the
  map, and the `Start` body carries the map (`body.map`) instead of a world code.
- A wrong world code is shown in plain words next to the world choice — no crash,
  no silent empty preview.
- Back and forth: Back returns to the start menu, New game returns to the form, and
  the form still shows the right number of seats and the players setting.
- What is sent is what is shown: the Start button's body carries exactly the
  settings the page shows (players 4, way to win = domination, the share visible
  under domination) and the hidden settings go as their defaults — not a stale
  user value. The 4 seats are 4 seat specs, not a stale number.

## Part 6: keyboard only

From the start menu through the new game page to the first armies on the map, with Tab and Enter only: every stop
is visible, everything needed can be reached.

## Afterwards

F1 to F5 are fixed and their tests are plain tests now. F6 was no fault: the page says "connection lost" and comes
back by itself. The test had broken the line only after the page had opened it, so nothing was broken; it now breaks
the line first and passes.
