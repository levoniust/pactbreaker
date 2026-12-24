# Attack review, round 17, part A (evenings)

Second reader, back end only, never `src/pactbreaker/web`. Subjects: whole
games through a real `GameServer` on port 0 with scripted people and bots,
over HTTP only — 2 to 6 seats, every way to win, fog, open seats, leaving
and coming back, a seat handed to a bot mid-turn and while an offer waits,
pause and go on at every stage, the server stopped and started mid-turn /
mid-talk / in the last round, a copy from an older point played to the end,
export, import and going on there. After every step, the view of each seat
was checked for gap-free event numbers; live streams (read with socket
timeouts, never to their end) were compared event for event with the view.
A game that stalls fails the driver deadline instead of passing quietly.

Method: `tests/test_attack_review_17a.py` — 42 tests, every one
`@pytest.mark.timeout(30)`, slowest 0.88 s, port 0 only, no `src/` file
changed. Three probe scripts ran under a 30 s hard limit; two early
failures turned out to be flaws in my own driver (acting on a fixed seat
while another was active; passive play tying every seat, so round-limit
games correctly played their ten extra rounds), not faults in the code.

## Findings

**None.** No proven mistake was found, so there are no
`pytest.mark.xfail(strict=True)` tests. Nothing is padded: the round is
clean on the subjects above as far as this reader could prove.

## What was tried, and what came out

1. **Complete games, 2–6 seats.** Bot-only games with all six bot kinds
   (greedy, defender, opportunist, pacifist, faker, traitor) finish with
   `winner` set, last event `dice_revealed`, status `over`. Person-only
   and mixed person/bot games finish the same way, driven only by
   `GET /api/games/ID` views and `POST …/act`, attacking from the seat's
   `facts.attacks` when a neighbour can be fought.
2. **Every way to win.** `round_limit` reports reason `round_limit`;
   `domination` (share 0.34) reports `domination` at the end of round 1;
   `last_standing` (Black Death, Final Plague round 2) ends with exactly
   one player alive and reason `last_standing`.
3. **Fog.** A seat sees army counts only on its own lands and lands
   touching one of its own (checked territory by territory from the
   view's own edges); owners stay visible. A secret ceasefire does not
   reveal a partner's far lands to a third seat, and a fog seat's live
   stream matches its view exactly.
4. **Open seats / leaving and coming back.** `open_seats` start free;
   joining twice is 409, and the game finishes with late joiners. Freeing
   a seat kills its token (403), the room shows it free, rejoining works,
   and a freed seat stays free across a server restart.
5. **Handing a seat to a bot.** Mid-turn (first reinforce) and while an
   offer waits for its answer, and also while paused: the old token dies
   (403), the answer / turn is played by the bot, `counted` is false, and
   the game finishes.
6. **Talk.** Private message + reply, public message with replies from
   every other seat, offer → counter → accept (pact recorded with the
   counter's terms), and a person attack — all inside complete games.
   Concurrent duplicate acts on the same number: exactly one 200 and one
   409. A stale number is refused.
7. **Pause at every stage** (placement, reinforce, attack, move): the
   running turn finishes, the status becomes `paused`, acts are refused,
   `resume` goes on, and the game finishes. Pause+resume twice in a row
   is harmless. `live?after=N` returns only events after N.
8. **Stop / restart.** `stop` then `continue` mid-turn, with open talk,
   and mid-turn after a restart (old tokens wake the saved game paused);
   restart with open talk preserves the waiting reply; restart in the
   last round finishes that round; a paused bot game restarts and
   finishes.
9. **Fork / export / import.** Fork from the current point reproduces
   the board and turn, starts with `dice_changed` and paused, the
   original stays paused; fork from event 2 plays to the end. Export of
   a paused person game imports, opens paused with the same events and
   board, and continues to the end; export while a bot game runs imports
   as a prefix snapshot of the original.

## Unproven suspicions (not findings)

- **A new turn can be acted in while the status still says `pausing`.**
  `Runner.pause` defers to the end of the running turn and `submit` only
  blocks once the ack is set, so between the turn number changing and
  the runner loop re-checking the pause flag, an aggressive client can
  act in the next turn. The `pausing` state is published for exactly
  this, and my driver holds once `turn_no` moves; no test proved a
  client-visible fault, so this is noted, not asserted.
- **`host` view lacks a `number` field** (seat views carry it, the host
  branch in `_game_view` does not). Nothing in the contracts says the
  host needs one — the host never acts — so it is noted, not asserted.

## Suite result

`tests/test_attack_review_17a.py`: **42 passed** in about 16 s, slowest
single test 0.88 s (every test `@pytest.mark.timeout(30)`), run three
times in a row with the same result. No `src/` file was changed; the
only files added are this report and the test file.
