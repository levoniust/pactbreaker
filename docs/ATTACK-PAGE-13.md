# Front end attack, round 8 (page attack 8: the host's buttons)

Scope: everything that changed in `git diff 10ea56f HEAD --
src/pactbreaker/web` — the host who also plays (`runsGame`,
`askHostNews`, the pause button and its short form on a phone in
`js/game.js`), replacing a player by an AI model or a bot (also the
host's own seat, a knocked-out one, during a pause, after a restart,
a model that costs money), freeing a seat and joining it again with
the code (also twice, also while that person is at the page or has to
answer an offer), changing and adding a model with and without a key
(`js/start.js`), the Look window, hidden settings in every preset,
and the replay's sentences and pacts (`js/after.js`, `js/curve.js`,
`js/board.js`, `js/highlights.js`). The rules engine and the server
passed their last gate and were not changed; no file under `src/` was
changed. The start page and the turn itself were left alone, and the
findings of `docs/ATTACK-PAGE-11.md` and `docs/ATTACK-PAGE-12.md`
are not reported again.

Every test is in `tests/web/test_attack_page_14.py` (28 tests: 23
passing, 5 `@pytest.mark.xfail(strict=True)`), run five times in a
row — `23 passed, 5 xfailed` every time (about 45 s a run, slowest
single test about 3 s; every test carries `pytest.mark.timeout(40)`).
Each xfail was read once with `--runxfail` and fails for the reason
named in its `reason=`. The previous suites still pass:
`tests/web/test_attack_page_12.py` + `tests/web/test_attack_page_13.py`
— 44 passed. All probes used the real server on a port handed out by
the system (port 0) and the real pages; boards were driven through
the API or set exactly through `web.httpd.games()`, never left to
luck.

## Findings

### Fault 1 — replacing your own seat locks the host out of the game

- **Where.** `replaceSeat()` (`game.js:1037`) and `hostCall()` /
  `reloadView()` (`game.js:1021`, `1964`): `api.view()` and `live()`
  prefer the stored seat token (`gameToken(id, "seat")` in
  `api.js:120-127`), and nothing drops the seat token after the
  server has removed it.
- **What I did.** Opened a person-vs-person game with both tokens,
  as `startGame` stores them, and replaced my own seat (seat 0) by a
  bot from Options → Replace a player.
- **What happened.** The replacement works on the server (the seat
  becomes the bot), but the page then says "You no longer have
  access to this game.", the turn panel disappears and a reload
  shows "Could not open the game: a seat, host or watch token is
  needed". A direct `api.view()` with the still-valid host token
  works fine, so the host token was never lost — the dead seat token
  stored in localStorage shadows it everywhere.
- **What should have happened.** The host stays in the game as host:
  the dead seat token is dropped from storage (or the view/stream
  falls back to the host token when the seat token is refused), so
  the page reloads as a watching host.
- **How bad.** High — the most common way to reach a game (start it
  yourself, then hand your own seat to a bot or a model) ends with
  the host locked out until they clear the browser's storage by
  hand, with no hint that the host token is still good.
- **Suggested fix.** In `replaceSeat()`, after a successful replace
  of `mySeat()`, clear that seat from the stored entry
  (`tokens.save(id, {seat: null, token: null})` keeps the host
  token), then reload. More generally, a 403 on a seat-token view
  while a host token is stored should retry with the host token and
  drop the dead seat token.

### Fault 2 — a freed player keeps a live reply form in the chat

- **Where.** `onState: "refused"` (`game.js:2253`) sets
  `accessEnded` and calls `renderHeader()` / `renderTurn()` only;
  the chat is never told. `chat.js:1231-1234` renders
  "Answer these first." from the stale `view.you.waiting`.
- **What I did.** Drove two person seats through placement into a
  round-1 turn, had seat 0 write to seat 1, opened seat 1's page
  (showing "Read and reply"), then freed seat 1 from the host's
  Options.
- **What happened.** The header says "You no longer have access to
  this game." and the turn panel hides, but the chat still shows
  "Message from Person 1 / Your reply / Send reply". Sending is
  refused by the server, as it should be — the form invites a reply
  that can never go through.
- **What should have happened.** On `accessEnded` the composer is
  cleared (or the chat panel hidden), like the turn panel; the
  header's "no longer have access" is the only word about the seat.
- **How bad.** Medium-low — a dead end a person at the page can
  really hit, exactly when the host frees them while they are
  answering. The server correctly refuses; only the page lies
  about being able to write.
- **Suggested fix.** In the `refused` handler, call
  `chat?.compose([])` (or hide the chat panel), the same way
  `renderTurn()` hides the turn panel.

### Fault 3 — the second browser joining the same seat is stuck

- **Where.** `renderRoom()`'s join handler (`start.js:2751-2772`):
  on a failed join it only re-enables the Join button. With a code
  in the address, `showCode(!presetCode)` hides the code row and
  the "Look it up" button.
- **What I did.** Freed seat 1, opened the join link in two
  browsers, joined with the first, then joined with the second.
- **What happened.** The second browser gets the toast "this seat
  is taken", but its form still shows only the name field and the
  Join button for the (now taken) seat. Clicking Join again fails
  again; there is no in-page way to look the room up again — only a
  manual reload refreshes the list of free seats.
- **What should have happened.** A failed join re-runs the lookup
  (or shows the code row again), so the second person sees "Every
  seat is taken" — or, when other seats are free, the new list.
- **How bad.** Low — two friends opening the same link at once is
  the normal way to join; one of them ends on a form that can never
  succeed.
- **Suggested fix.** In the join catch, call `lookup()` again (or
  re-render the room from a fresh `api.room(code)`), instead of
  only re-enabling the button.

### Fault 4 — the Pacts tab says "No pacts were signed" when a break is visible

- **Where.** `buildPacts()` (`after.js:697`): an entry is only
  created by a `pact_signed`, and if none was seen the function
  returns "No pacts were signed in this game." before building any
  scores. A `pact_broken` for an unknown id is skipped.
- **What I did.** Served the replay page a view with a
  `pact_broken` (visible to all, as `CONTRACTS.md` defines it) and
  no `pact_signed` — the view a third seat gets of a secret pact,
  whose signing is visible to the two parties only.
- **What happened.** The Pacts tab says "No pacts were signed in
  this game." and there are no pact scores at all, although the
  view itself contains a broken pact.
- **What should have happened.** A break (and its kept/broken
  counts) is public even when the signing was secret: create the
  entry from the `pact_broken` event (parties from `by`/`victim`,
  terms from the event) and count it.
- **How bad.** Medium-low — a wrong sentence in the one place a
  player checks pact behaviour, in exactly the secret-pact case
  where the signing is legitimately hidden.
- **Suggested fix.** Create a pact entry on `pact_broken` /
  `pact_ended` when the id is unknown, and only say "No pacts were
  signed" when there is no pact event of any kind in the view.

### Fault 5 — the "Paid questions" line stays stale after a cloud seat becomes a bot

- **Where.** `askHostNews()` (`game.js:874`) caches by
  `status?.state` only, and `reloadView()` / `hostCall()` never
  invalidate `hostNews`. `renderOptionsHost()` (`game.js:977`)
  shows `view?.cloud || hostNews?.cloud`.
- **What I did.** Opened a person + cloud-model game with a limit
  of 50 as host+seat, confirmed the Options line "Paid questions:
  1 of 50", replaced the cloud seat by a bot, and looked again.
- **What happened.** The host view no longer carries a `cloud`
  budget at all (no cloud seat remains), but Options still shows
  "Paid questions: 0 of 50" — a number the server no longer
  reports. The Replace dialog likewise still offers cloud models
  from the stale budget (which in this case still works server-side,
  because the budget object survives, but the line is a stale
  snapshot either way).
- **What should have happened.** After a view reload — and in
  particular after a replace — `askHostNews()` asks again (or the
  cache is keyed on the seats as well as the status), so the paid
  line disappears when no cloud seat remains.
- **How bad.** Low-medium — a wrong number in the host's Options,
  and the mechanism that also decides whether cloud models are
  offered at all can be one fetch behind the real game.
- **Suggested fix.** Invalidate `hostNews` / `hostNewsFor` in
  `reloadView()` (or after `hostCall()`), so the next
  `renderHeader()` asks the host view again.

## Tried, no fault found

- **Host who also plays: pause / go on.** A host with both tokens
  pauses and goes on, still playing (existing
  `test_attack_page_12.py` tests, still passing). On a phone the
  Pause, Pausing..., Paused, go on and stopped Go on buttons use
  the short form, stay under 110 px wide, and the document does
  not overflow at 390×844; the full words stay the accessible
  name. A host-only page and a seat-only page behave as before.
- **Replace: bots, models, pause, knocked-out, restart.** Replacing
  by a bot during a pause changes the seat and the game stays
  `pausing` until the turn ends; a knocked-out seat is not offered
  (only the living seats are); replacing by a local model works;
  replacing by a cloud model works when the game has a cloud limit
  (host+seat, with the admin token set) and cloud models are not
  offered when the game has no limit; duplicate model names show
  `Same, m-a` / `Same, m-b` in the dialog; replacing after a real
  server restart (paused game, old host token) works and the game
  stays paused.
- **Free and join.** Freeing twice shows the code both times (the
  second free is handled as `already_free`); a freed victim's turn
  panel hides and the header says access has ended. Joining twice
  in the same browser goes straight back into the game
  (`mineAlready`), and a new joiner keeps a stored host token
  without losing it.
- **Models: add and change, with and without a key.** Changing a
  cloud model without a key reopens the form unchanged and keeps
  the old card; with a new key the card is replaced and the new key
  is in the book (`has_key: true`). Adding a cloud model from the
  `#/new` seat dialog without a key is blocked and the dialog
  stays open; with a key it is added and the seat picks it. The
  `#/models` add form blocks a cloud model without a key, and a
  local add still tests itself. No key was found in any list
  answer, toast or card (existing `test_attack_page_12.py` tests).
- **Look window.** Opens with all five themes, the current theme
  is marked with `aria-pressed` and the mark moves when a theme
  is clicked, the choice survives a reload, and at 390×844 the
  dialog fits with no document overflow and no console errors.
- **Hidden settings in every preset.** Clicking each of Pure
  strategy, Snake pit, Quick, Duel and Campaign (and Standard)
  leaves Start enabled, and the body sent to the server carries
  the preset's own hidden values: Pure strategy sends
  `messages_per_turn 0`, `public_messages_per_turn 0`, pacts off
  and `secret_pacts`/`stakes`/`sweeteners` off; Snake pit sends
  `stakes`/`sweeteners` off with `max_stake 0`; Quick sends
  `round_limit 12` with `final_plague_round 0`; Duel sends no
  round limit. Turning messages off by hand with pacts on
  disables Start with a visible problem, not a hidden one.
- **Replay sentences and pacts.** The narration names a future
  `pact_ended` with its parties, and still does after stepping to
  the end and back to the first event. The Pacts tab scores count
  both breakers and count the keeper of a pact the other party
  broke (a joint target broken by one side, `kept: [victim]`).
  `highlights` says nothing about a stake "going to" the victim
  when a joint target is broken by both sides (`kept: []`), and
  the curve / board / highlights oracles of
  `tests/web/test_attack_page_13.py` still pass (44 passed with
  `test_attack_page_12.py`).

## Suspicion, not proved (separate list — not findings)

- **A failed `askHostNews()` fetch is never retried** until the
  status changes: `hostNewsFor` is set before the await, and the
  catch leaves it set. A one-off server hiccup while a person
  turn is `waiting` would hide the paid line and cloud models
  until the next status change. Read in the code; not asserted
  with a failing first host-view request.
- **The race between two `askHostNews()` fetches.** A fetch
  started for one status can finish after a fetch started for a
  newer status and overwrite `hostNews` with the older snapshot
  (no generation guard, unlike `reloadView`'s `viewAsked`). The
  status transitions that matter (offline for a used-up budget)
  were not made to interleave deterministically in two tries.
- **A highlight's "went to" amount ignores sweeteners.** A
  `pact_broken` before collection also moves the breaker's
  sweetener to the victim, but the event carries no `collected`
  flag, so the page cannot tell; the same approximation as the
  reserved-armies note in `docs/ATTACK-PAGE-12.md`.
- **Freeing a knocked-out person seat is offered.** `freeSeat()`
  does not filter `alive`, unlike `replaceSeat()`. Freeing such a
  seat is harmless (a joiner gets a dead seat and the knocked-out
  screen), so it was not claimed.
- **The phone "Allow more questions" short form.** The short
  "▶ Allow more" fits by the same mechanism as the probed Pause /
  Go on forms, but reaching a used-up cloud limit on a
  host+seat phone page needed driving a person turn through
  attack and move and did not settle in two tries; not claimed.

## Unclear contracts and how they were read

- **File numbering.** The task names `docs/ATTACK-PAGE-13.md` and
  `tests/web/test_attack_page_14.py`, so those were used,
  following the layout of the previous reports.
- **"Paid questions" when no cloud seat remains.** The server
  only sends `cloud` while a cloud seat exists
  (`server.py:1819`), so the stale line in Fault 5 was read as a
  page-side cache bug, not a server rule.
- **A pact line that omits the keeper.** In the joint-target case
  the Pacts tab scores do count the keeper, but the per-pact line
  shows only "broken by …, deposit … lost". That was read as
  incomplete, not false, and was not claimed.
- **The 3-second limit** was read as a target, as in the previous
  rounds: every test here runs in under 3 s in the final run,
  with `pytest.mark.timeout(40)` as the hard limit.


## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: whoever hands over the own seat stays in the game as its host. The same happens when a page
  opens or runs with a seat that is gone while the host key is still good.
- 2: the chat says that there is no access any more, and offers nothing to write.
- 3: who comes second for a seat sees at once which seats are still free.
- 4: a broken secret pact of two others is listed ("Round 4: secret ceasefire, broken by ...") and counted.
- 5: the host's news are asked for again when a player is replaced.
- From the suspicions: a failed request for the host's news is repeated after five seconds, and an
  older answer cannot replace a newer one.
