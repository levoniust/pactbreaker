# Front end attack, round 6 (page attack 6 talk)

Scope: talking, pacts and tournaments — `src/pactbreaker/web/js/chat.js`
(tabs, private and open messages, unread/"To the bottom", long and strange
texts, offering a pact with every kind of term, answering, changing and
refusing an offer, an offer whose turn runs out, signing at the same moment
as somebody else, the pacts list, what a watcher and the host may see, talk
that is only allowed on certain turns, a slow or failing server answer) and
`src/pactbreaker/web/js/tournaments.js` (making, starting, pausing and
removing a tournament, the tables and their numbers against what the server
says, an empty one, one with a failed game, going back and forth between
pages). The rules engine and the server passed their last gate and were not
changed; no file under `src/` was changed. The start page and the turn
itself were attacked five times and were left alone. The findings of
`docs/ATTACK-PAGE-7.md` and `docs/ATTACK-PAGE-8.md` are not reported again.

Chat was driven through the real `chat.js` in the small stand-in page of
`tests/web/test_chat.py`, fed with made-up events and a made-up board, so
every board is exact and nothing depends on luck. Tournaments were driven
through the real server (port 0, `web.new_game`'s fixture) and the real
pages; route interception was used only where a race or a fixed summary
must be exact, and one real bot tournament was created through the API and
walked back and forth. Every test is in
`tests/web/test_attack_page_10.py` (38 tests: 28 passing, 10
`@pytest.mark.xfail(strict=True)`), run five times in a row — `28 passed,
10 xfailed` every time (about 17 s a run). The slowest single test is
2.24 s; every test carries `pytest.mark.timeout(40)`. Each xfail was read
once with `--runxfail` and fails for the reason named in its `reason=`.
The previous chat file still passes: `tests/web/test_chat.py` — 32 passed.

## Findings

### Fault 1 — changing a tab with the keyboard (or a click) loses the focus

- Where: `selectTab` (`chat.js:373-387`) calls `buildTabs()`
  (`chat.js:341-372`), which clears `tabsNav` and rebuilds every tab; the
  key handler (`chat.js:388-397`) then calls `next.focus()` on the button
  it captured *before* the rebuild, and a click handler does the same
  rebuild with no focus restore at all.
- What I did: focused "All talk", pressed `ArrowRight`; separately,
  clicked the "Bea" tab.
- What happened: the new tab is selected, but `document.activeElement`
  is `null` — the old button is detached, so `focus()` is a no-op.
- What should have happened: focus lands on the newly selected tab,
  as the arrow-key handler plainly tries to do.
- How bad: medium — every tab change by keyboard drops the reader
  back to the start of the page; a screen-reader user loses their place
  on every tab change, and a mouse user who clicked a tab with the
  keyboard (Enter/Space) loses it too.
- Suggested fix: after `buildTabs()` in `selectTab`, focus the new tab
  with the same `data-tab` (and, for clicks, keep focus on the clicked
  tab the same way).

### Fault 2 — a void pact is shown as "Active"

- Where: `renderPactsList` (`chat.js:630-631`) maps only `broken` and
  `ended` specially; anything else, including `"void"`, becomes
  `"Active"`. `setBoard` (`chat.js:1508-1524`) faithfully keeps the
  board's `status: "void"` (set in `board.js:382-386` when a party was
  knocked out), overwriting the `"ended"` the `pact_ended` handler set.
- What I did: fed a `pact_signed`, then set the board with that pact
  `status: "void"` (the order `game.js` uses: event, then `setBoard`),
  and opened the Pacts tab.
- What happened: the pact reads "Until round 5 / Active · Public".
- What should have happened: it reads as void (a party was eliminated),
  not as a live pact.
- How bad: low-medium — a wrong status for a finished pact, in the one
  place a player checks what their pacts are.
- Suggested fix: give `void` its own line in `renderPactsList`
  (e.g. `Void`), before the fallback to `"Active"`.

### Fault 3 — changing the recipient drops a still-valid joint-target target

- Where: `refreshTargetOptions` (`chat.js:849-856`) rebuilds the target
  list from `terms0.target` only; the recipient-change handler
  (`chat.js:976-978`) calls it unconditionally. The other fields
  (rounds, deposits, gifts, kind, visibility) survive a recipient
  change, this one does not.
- What I did: offered to Bea with a joint target on Dee (still a valid
  target against Cy), then changed the recipient to Cy.
- What happened: the target select went back to Bea — a choice the
  player had made, for a target that is still allowed, was thrown
  away without warning.
- How bad: low-medium — a deliberate choice is silently undone by an
  unrelated change, and the summary then says "attack someone".
- Suggested fix: in `refreshTargetOptions`, keep the currently selected
  target if it is still in the new option list (fall back to
  `terms0.target` only when it is not).

### Fault 4 — changing the recipient drops a still-valid border land

- Where: `refreshBorders` (`chat.js:866-877`) rebuilds the border
  checkboxes from `terms0.borders` only; the same recipient-change
  handler calls it.
- What I did: with lands 0 (mine), 1 (Bea) and 2 (Cy) all next to each
  other, ticked land 0 as a border land against Bea, then changed the
  recipient to Cy — land 0 is a border land against Cy too.
- What happened: the tick vanished.
- How bad: low-medium — same lost choice as Fault 3, on the field the
  player most needs to see before sending.
- Suggested fix: as Fault 3 — keep checked border lands that are still
  border lands against the new recipient.

### Fault 5 — a second full thought in the same turn overwrites the first

- Where: `streamText` (`chat.js:1470-1488`) keys a draft by
  `` `${kind}|${seat}|${turn_no}` `` and, for a full thought
  (`parseStream`, `chat.js:1448-1454`), replaces `entry.text`. The
  server emits one full `thinking` thought per `decide()` (new `no`
  each time, same `turn_no`), and an LLM decides several times in one
  turn (place, attack, move, talk).
- What I did: sent two full thoughts for Bea, `turn_no: 6`, `no: 10`
  and `no: 11`, opened minds and Bea's tab.
- What happened: only "second decision thought" is shown; the first
  decision's thinking is gone from the reading window.
- How bad: low-medium — earlier thinking of a turn silently disappears
  (it is still in the server's thoughts, but the window that is meant
  to show it does not).
- Suggested fix: key a *full* thought by its `no` when present (or
  start a new entry when a full thought with a new `no` arrives for a
  seat/turn that already has one); keep streaming pieces joined by
  seat+turn as they are.

### Fault 6 — an answered offer reappears in the Pacts tab as a pending offer

- Where: `renderPactsList` (`chat.js:621`) hides offers only while
  their id is in `waitingAnswerIds()`; the `answer` handler
  (`chat.js:1390-1397`) and the `pact_signed` handler
  (`chat.js:1411-1419`) never record that an offer was answered.
- What I did: fed an offer, answered it with Accept, then opened the
  Pacts tab.
- What happened: an "Offers" section with the offer card is shown, as
  if it were still waiting for an answer (the signed pact itself is
  not fed here, so nothing else marks it done).
- What should have happened: once an offer has been answered (or
  signed), it is history, not a pending offer.
- How bad: low-medium — the Pacts tab, the place a player checks what
  is still open, lists dead offers as open ones.
- Suggested fix: keep the ids of answered offer ids (from `answer`
  events, and from `pact_signed`), and filter them out of `pending`
  in `renderPactsList`.

### Fault 7 — a message form (and "Offer a pact") is offered after the game is over

- Where: `canWrite` (`chat.js:1195-1199`) checks placement but not
  phase `over`; `renderComposer` (`chat.js:1226-1232`) tests
  `canWrite()` before the branch that prints "The game is over."
- What I did: set a board with `phase: "over"` and `turn: 0` (the
  last seat to move) and composed.
- What happened: a full message form with Send and "Offer a pact",
  instead of "The game is over." Sending goes to the server and is
  refused.
- How bad: low — a dead form that only errors, shown exactly when the
  player most expects the game to be finished; the offer button
  opens a whole offer form on top of it.
- Suggested fix: return `false` from `canWrite` when the phase is
  `over` (as it already does for placement).

### Fault 8 — a shared-border offer with "at most 0 armies" is sent

- Where: `buildOfferForm`'s `submit` (`chat.js:926-939`) validates
  rounds, border lands, target, pact to end and the source total, but
  never `max_armies >= 1`, although `readTerms` (`chat.js:894-897`)
  takes it from an input with `min: "0"`. The rules require
  `max_armies >= 1`.
- What I did: chose a shared border, set "Most armies on a border
  land" to 0, ticked a border land, pressed Send offer.
- What happened: an offer with `max_armies: 0` is sent; only the
  server refuses it.
- How bad: low — one more server round trip for a mistake the form
  already catches for every other field.
- Suggested fix: fail locally with "At least 1 army." when the kind is
  `shared_border` and `max_armies < 1`, like the other checks.

### Fault 9 — a slow older settings check overwrites a newer one in the tournament form

- Where: `refreshChecks` (`tournaments.js:551-579`) stores
  `state.problems` / `state.estimate` from whichever
  `/api/settings/check` answer arrives last; `checkSoon`
  (`tournaments.js:546-549`) debounces the *start* of checks but
  nothing stops two checks from being in flight, and there is no
  sequence number or cancellation.
- What I did: held back the first check (24 lands, fine) for 700 ms,
  then changed the map to 5 lands, whose check answered at once with
  "at least 12 territories".
- What happened: the held-back first answer landed afterwards and
  cleared the problems; Start was enabled for a 5-land map, and the
  creation only failed on the server with a toast.
- How bad: low-medium — Start is the one control that must not be
  enabled on stale information; the form is left enabled and the
  player has to retry after a server error.
- Suggested fix: number each check (or abort the previous one) and
  ignore answers whose number is not the newest when they arrive.

## Tried, no fault found

- **Tabs and talk display.** Player tabs filter correctly, the
  "To the bottom" button counts each new entry (3 new, not just "new"),
  the scroll position survives a reply rebuilding the list, long and
  strange texts (`<script>`, newlines, 600 letters, accented words)
  are shown as text, and a 6-player board with long names fits
  390×844 with no horizontal overflow. `test_chat.py` still passes
  (32 tests), including silence joining, private-talk joining and
  summaries.
- **Talk limits and turns.** A second public message disables
  "Everyone" ("again next turn"), one message at the turn limit shows
  "You have said all you can in this turn", placement shows "Talking
  starts with your first turn", and a watcher/host (no seat) gets no
  composer at all.
- **Offers of every kind.** Ceasefire, shared border and joint
  target send the right terms (target included, summary names it);
  `end_pact` sends exactly `{kind, secret, pact_id}` with no sources;
  a counter-offer sends `answer: "counter"` with the new terms and
  removes the card; cancelling a counter keeps the note; an Accept
  with the wrong source total shows the local error and keeps the
  card; a shared-border offer with 0 max armies is the only kind
  that slips through (Fault 8).
- **Offers running out and board changes.** The offer panel closes
  with "Your turn is over" when my turn ends, and stays open with its
  inputs intact when the board changes under it.
- **Slow and failing sends.** A failing message send keeps the draft
  and shows the error; words typed while a send is in flight are not
  cleared when it lands; a failing Accept keeps the answer card
  (the stand-in for signing at the same moment as somebody else —
  the page's behaviour on a stale answer). Streaming thinking pieces
  still join into one entry.
- **Secrets.** Traced, not proved by a live secret game: chat has no
  visibility logic of its own — pacts, talk and events reach it only
  through the server's seat view and `events_for`, which filter
  secret pacts and private talk by party. No leak was made to show
  through `chat.js` alone.
- **Tournaments.** An empty tournament shows "No games are finished
  yet.", `0 of N games done` and no ranking rows; a finished one's
  sentence, ranking cells (place, wins, average rank to one decimal,
  rating change, pacts kept/broken, fallbacks) and head-to-head
  section match a fixed server summary; failed games are named with
  a "and N more." tail when there are more than three; the list's
  progress numbers come from the detail answer; Pause/Go on follow
  the server state both ways; the time estimate divides by the
  number of games at the same time; a finished tournament fits
  390×844; and a real bot tournament can be opened, left for the
  list and reopened without losing its table.

## Suspicion, not proved (separate list — not findings)

- **Source lands going stale while a form is open.** If a land named
  in an offer or answer form changes owner or loses armies while the
  form is open, the form keeps the old row and only the server
  refuses the send (the panel then stays open). Proved only in the
  stand-in that the draft survives a board change; whether the page
  should re-check sources at submit time against the fresh board,
  like it already checks the total, was not proved with a real game
  and may be acceptable server-side refusal.
- **Silence / talked joining only looks at the last entry**
  (`joinSilence`, `talked` handler). Traced: while replies are open
  the rules block every other action, so no intervening entry can
  arrive in a real game; only hand-fed streams show the split.
- **A ranking "Place 1" before any game.** The server's summary
  includes entrants with zero games, so the table lists them in
  alphabetical order with Place 1 on the first, while the sentence
  correctly says no games are finished. `test_tournaments.py`
  expects six rows for a six-player tournament before it finishes,
  so this may be intended as a preview; not claimed.
- **`summarySentence`'s third-party branch** (a perspective that is
  neither `from` nor `to`) names the wrong seats. No call site uses
  it — both callers pass `mySeat`, who is always one of the two.
- **`showOne`'s `refresh()` has no sequence guard either** (unlike
  the check race in Fault 9): an interval refresh and a button
  refresh in flight together could render the older answer last.
  Not probed; the 5 s interval makes the overlap narrow.
- **Leaving during a tournament creation.** If the player navigates
  away while `create()` is in flight, the tournament is still
  created but no toast or navigation happens. The player sees it on
  return to the list, so this is not claimed.
- **"Games at the same time" stops at 4** in the form, although
  `docs/CONTRACTS.md` and the server allow 1–8. No contract line
  requires the form to offer 5–8; not claimed.
- **A `pact_ended` fed before its `pact_signed`** shows the pact
  without parties. The server always emits signing first; only
  hand-fed streams show it.

## Unclear contracts and how they were read

- **The 3-second limit** was read as a target for the new tests, as
  in the previous rounds: every test is under 2.3 s in practice,
  with `pytest.mark.timeout(40)` as the hard limit.
- **"Void" as the label** for a void pact was read from the status
  value in `board.js`. If a fix prefers "Ended (eliminated)" instead,
  Fault 2's test needs that wording, but showing "Active" is wrong
  under either reading.
- **Preserving a target / border land across a recipient change**
  was read as a player choice, like the other fields that survive
  it. If resetting border lands on a recipient change is intended
  (the border set can change), Fault 3 still stands on its own:
  the target was still valid against the new recipient.
- **`max_armies` validation** was read as a local check, following
  the form's existing rounds / borders / target / pact checks
  (Fault 8), not as server-only validation like the source total.
- **The "Rating change" column** (a sum over pairwise differences,
  not an average) was not claimed: with the equal rotation schedule
  every entrant plays the same number of opponents, so sum and
  average rank players the same way.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: the focus goes along to the new tab, also when the tabs are drawn anew.
- 2: a void pact says that one of the two was knocked out.
- 3, 4: a target or border land that still fits stays when the recipient changes.
- 5: each time a player thinks is an entry of its own.
- 6: an answered offer leaves the list of offers.
- 7: after the end there is no message form.
- 8: a shared border needs at least 1 army; the form says so.
- 9: only the newest check of the settings counts.
