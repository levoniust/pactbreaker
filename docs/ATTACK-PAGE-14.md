# Front end attack, round 8 (friends): two or three browsers in one game

Scope: the pages and how they talk to the server when two or three people
play together — starting with seats for friends (`open_seats` / the room
code, from the Quickstart Friends flow and from `#/new`), joining, whose
turn it is on every page, talk and pacts between people, private talk the
third must not see, attacks on somebody who watches the page, one who
reloads, loses the connection or leaves and comes back in the middle of a
turn, the turn bell, a pause while somebody else plays, the end of the game
on every page, playing again. The rules engine and the server passed their
last gate and were not changed; no file under `src/` was changed. The start
page and the turn itself were attacked five times and were left alone, and
the findings of `docs/ATTACK-PAGE-11.md` and `docs/ATTACK-PAGE-12.md` are
not reported again.

Every test is in `tests/web/test_attack_page_15.py` (30 tests: 29 passing,
1 `@pytest.mark.xfail(strict=True)`), every one carrying
`pytest.mark.timeout(40)` and staying under 12 s in practice (slowest about
9.5 s). The final file was run three times in a row — `29 passed, 1 xfailed`
each time (about 135 s a run) — and the xfail test alone five times, always
failing the same way. Each xfail was read once with `--runxfail` and fails
for the reason named in its `reason=`. Neighbouring suites still pass:
`tests/web/test_chat.py` + `tests/web/test_slow_games.py` — 55 passed.
All probes used the real server on a port handed out by the system (port 0)
and the real pages, one browser context (its own storage) per person.
Boards were driven to the needed phase by playing, or set exactly through
`gweb.httpd.games()` and then reloaded, never left to luck.

## Findings

### Fault 1 — a reply to a public message erases the other recipients' waiting cards

- **Where.** `chat.js:1384`, in the `reply` case of `event()`:
  `waiting = waiting.filter((w) => w.id !== seatInt(data.id))` — it drops
  every waiting entry with that talk id, whatever the reply was addressed
  to. A public message makes one open entry per other seat, all with the
  same id (`docs/CONTRACTS.md`, `talk.py`), so one reply clears the cards
  of all of them. The next `compose()` (`chat.js:1286-1289`) then refuses
  to redraw because its signature still matches the one cached before the
  event, so the card is not brought back by the view refresh that follows.
- **What I did.** Three people (Ana, Ben, Cy). The first player in turn
  order sends a public message. Both other pages show a waiting card. The
  first recipient writes a reply and sends it.
- **What happened.** The second recipient's waiting card disappears
  (`assert 0 == 1` on `.c-waiting-card` count) although the server still
  waits for its reply. The second person cannot answer from the page at
  all — only a reload brings the card back — and the sender's turn stays
  blocked on the missing answer in the meantime. With only two people at
  the table there is one recipient, so the bug needs three or more.
- **What should have happened.** A reply clears only the waiting entry
  addressed to the reply's own recipient; the other recipients keep their
  cards until they answer or say nothing.
- **How bad.** High — a public message to three or more people strands
  the active player's turn (and the game, if nobody reloads) on a card
  that no longer exists, in the most ordinary use of public talk.
- **Suggested fix.** In the `reply` case, drop only waiting entries whose
  stored recipient is this reply's `data.to` (for a public message, the
  entry for the replying seat), and clear `composerSignature` when
  `event()` mutates `waiting` directly, so the following `compose()` from
  the refreshed view redraws instead of trusting the stale signature.

## Tried, no fault found

- **Starting and joining.** Quickstart Friends (2 friends, 0 computers,
  Short) from the start page: room dialog, code, both guests join by link,
  host page shows all three names and the Pause button. API-created games
  with `open_seats=[1, 2]` joined by link in turn (the second guest, with
  one seat left, is shown no seat choice, as intended); a guest joining
  mid-game, after the host's first placement, gets the current round and
  turn; a freed seat loses access on the old browser (`You no longer have
  access`) and a new guest takes it under a new name, shown on the host
  page. Two browsers on the same seat follow each other without a reload.
- **Whose turn it is.** On three seat-only pages the header says `Your
  turn` on exactly the first player's page and names the other player on
  the rest; a host who also holds a seat token keeps Pause and can act;
  the other player gets no Pause.
- **Talk between people.** Private message: addressee sees the text and a
  waiting card, the third sees neither the text (page or server view) nor
  a card, only that talk happened. Public message: both other pages get
  the card. Silence on a private message is shown to the sender as
  `did not answer` and the sender is back in its reinforce panel; refusal
  of an offer likewise frees the sender, with no `pact_signed`.
- **Pacts between people.** Handshake offer accepted; secret pact reaches
  both parties' views, not the third's, and the third's Pacts tab says
  `No pacts yet` while a public pact between the same two shows there
  (`Neither side may attack the other.`). Counter-offer (3 rounds → 1)
  goes back and is accepted with the new terms; a staked pact (deposit 2)
  is collected at the end of the signing turn; shared-border and
  joint-target (naming the third person) offers are accepted; an
  end-pact offer ends the pact `agreed`; an attack under a public
  ceasefire asks first (`Attack under a ceasefire?`, naming the partner
  and the stake cost) and the `pact_broken` event reaches the victim's
  view.
- **Watching an attack.** A second page follows a capture without a
  reload (map `data-owner` agrees with the server); a defender at normal
  pace with dice shown sees the `.b-fight` panel itself, then the new
  owner.
- **Reload, connection, leaving.** Reload mid-turn keeps the server board
  and the `Your turn` panel; closing the page and reopening the same seat
  mid-turn is playable. With the live stream aborted before navigation
  the header says `The connection is lost. Trying again...`, and after
  the stream returns it stops and the turn is still `Your turn`.
- **Pause.** Pausing while a player is in the attack phase lets that
  player finish (`No more attacks`, `End turn`); both pages then say
  `Paused`, the next player cannot place, and `Paused, go on` returns the
  game to a person turn (`waiting`, not paused) with the next player able
  to place again.
- **Turn bell.** On `#/scores`, a player whose turn it is gets
  `It is your turn in round 1.`; a player addressed by a private message
  from another page gets `Someone wants your answer in round 1.` and a
  `Your turn` title.
- **End and playing again.** A three-person game ended by elimination
  (exact boards, one capture per attack turn) shows `Game over` with the
  same ranking order on all three pages; `Play again` lands on `#/new`
  for a browser holding the host link.
- **Phone, fog.** At 390×844 the addressee's `Read and reply` button
  opens the waiting card with the message text, with no horizontal
  overflow. With fog on a 24-land map every land whose count is `null` in
  a seat's view is `data-armies="unknown"` on that seat's map.

## Suspicion, not proved (separate list — not findings)

- **A stale action from a second browser on the same seat.** If two
  browsers hold one seat and the first acts before the second's page has
  caught up, the second's action goes out with an old `number`. The
  server refuses it as `stale` and `game.js` reloads silently; whether
  the second browser's placement draft is then kept or quietly replaced
  was not forced deterministically (SSE arrival order is not
  controllable without intercepting the live stream mid-flight), so it
  was not claimed.
- **Pausing while a defender is watching a fight at normal pace.** Pause
  takes effect between turns on the server; whether the defender's
  `.b-fight` panel is interrupted by the pause status arriving first was
  not probed with dice shown and pace normal together.
- **The bell's hashchange poll.** Navigating to another page with tokens
  set after load does not poll until the next 20 s tick or a
  `visibilitychange`, because the hashchange handler only polls when a
  previous poll already knows a turn is mine. In normal use the tokens
  are stored before the game is entered and a reload or the initial poll
  covers it; not claimed as a fault.

## Unclear contracts and how they were read

- **The 3-second / 12-second limits.** Read as in the previous rounds:
  `pytest.mark.timeout(40)` is the hard limit and every test here stays
  under 12 s in practice (slowest about 9.5 s); several multi-page tests
  need several seconds to place and talk through the real UI.
- **A public message's waiting entries.** Read from `docs/CONTRACTS.md`
  (`talk.py`): one entry per living other seat, all with the same id, so
  each recipient answers independently (Fault 1's oracle). If a single
  shared entry were intended, the server would not keep waiting for the
  second recipient either — it does.
- **Round-limit games with equal scores.** A no-attack three-person game
  with `round_limit=1` does not end after round 1: tied scores and armies
  run up to 10 extra rounds (`victory.py`, `EXTRA_ROUNDS`). The
  end-of-game test therefore ends the game by elimination instead of
  relying on a round limit; the tie behaviour itself is the engine's and
  was not changed.


## What became of the findings

2026-12-24, fixed; the test is an ordinary test now.

- 1: only my own answer takes my card away.

Two more faults came out when the shared-border test failed now and then:

- The form for "Limit armies on our border" listed every border land, also those that touch only a
  third player. The server refused such an offer. Now it lists only lands where the two touch, and
  says so when there are none.
- A message, reply or offer that the server refused was treated as sent: the words and the filled-in
  offer were gone. Now they stay.
