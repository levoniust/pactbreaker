# Attack review, round 12

Subjects: the four the twelfth round asks for, read as a second reader looking for
mistakes. (1) Names across seat replacement / join / reopen -- can a model or bot
name reach other players when a seat is REPLACED, joined, or reopened from a save
(`_host_replace`, `_replace_locked`, `_open_saved`, `_restore_pending`,
`runner_seats`, `_hide_who_plays`)? (2) Games returning after a server restart --
old game / seat / host / watch links, `game-tokens.json` / `watch-tokens.json` /
`store.TokenVault`, forged, swapped, old, ended, damaged or missing files, two
first requests at the same moment, a deleted game, and exactly what a watcher may
read while the game runs (view, live stream, replay). (3) The paid-model spending
limit (`cloud_requests`, `connect.UsedUp`, `Budget.allow`) -- several seats at
once, retries, the talk question, pause, raising the limit, restart, fork: is one
question counted exactly once, and can the limit ever be passed? (4) Fog of war
and `pact_yield` -- does any number, error text, pact event or event number leak
more than the seat may know, and are yields right when a pact is broken, ended, or
a partner is knocked out in the same round? Round 10's findings are not repeated.

Method as before: read the code line by line asking "two threads at once? stops
here? odd input? secret leaks?", prove every suspicion by playing through the real
code in `tests/test_attack_review_12.py` (real HTTP, real server threads, port 0,
`PretendLLM` for the paid seats -- never a real paid model), and mark each proven
mistake `pytest.mark.xfail(strict=True)`. Nothing in `src/` was changed.

## Suite result

```
tests/test_attack_review_12.py: 6 passed, 2 xfailed in 3.4s   (slowest test: 1.02s)
whole suite (tests/web excluded -- playwright is not installed in the venv,
  a pre-existing condition): 2240 passed, 2 skipped, 2 xfailed, 3 failed in 489s
```

Both xfails were re-run with `--runxfail`: they fail (not error), for the reasons
below. The 3 whole-suite failures are pre-existing and unrelated to this round:
`test_restart.py`'s two tests assert a POSIX `0600` mode on the token vault
(`st_mode & 0o777 == 0o600`), which Windows does not carry, and
`test_speech_find.py`'s deep-nested-find test answers 502; all three fail when run
alone without this round's file.

## Findings

### 1. `_replace_locked` never hides the new seat's name: a bot/model-named seat tells every player whom they face

`server.py:1945-1955`: create runs `_hide_who_plays(seats)` (`server.py:1220`,
defined `1239-1254`) so a seat named after its bot, model id or model name gets a
plain name -- the contract is that which model sits where is shown to people only
when the minds are open, "never at the table". `_replace_locked` builds
`new_seats[seat] = dict(spec, name=...)` (`1947`), writes it to meta (`1948`, so it
survives a restart) and assigns `record.seats = new_seats` (`1955`) -- without
calling `_hide_who_plays`. `_decorate` sends `record.seats` to EVERY caller,
players included, and `_open_saved` / `_restore_pending` revalidate the meta seats
with `_seat_spec` but never hide either (`server.py:1257, 1296; 1553`). So
replacing a seat with `{"kind": "bot", "bot": "greedy", "name": "greedy bot"}`
leaves that name in the seats list every player reads, live and after a restart.
(The name inside the game -- `state.players[seat].name`, what the models see --
never changes; only the seats list leaks.)

*Example* (`test_a_replaced_seat_name_stays_hidden_like_at_create`): the create
control hides the name; replacing seat 1 with a bot called "greedy bot" leaves it
in seat 0's `seats` list (live) and in the reopened game's `seats` list (after a
restart), while `players[1].name` stays "Robot". Correct: the seats list carries a
plain name, as at create.

*Severity*: medium. It breaks a stated invariant and the fix is one line, but it
needs the host to name the replacement after a bot or model (deliberately or by
accident); the host already sees the placement, the leak is to the other players.

*Suggested fix*: run `_hide_who_plays(new_seats)` in `_replace_locked` before the
`set_meta` / `record.seats` assignment (as create does), and on the revalidated
meta seats in `_open_saved` / `_restore_pending`, so a saved or replaced seat can
never carry a revealing name into the table.

### 2. `submit` checks only `_pause_ack`, which the runner thread sets a moment after `start()`: a person acts on a game that just opened, paused

`runner.py:147`: `submit` refuses a paused game with `if self._pause_ack`. A
restored game opens paused -- `_register` calls `pause(True)` BEFORE `start()`
(`server.py:1489-1490`, "the first turn must not reach a model") -- but `pause`
only sets `_pause_ack` once the runner thread's body reaches the pause branch
(`runner.py:236`). Between `start()` returning and the thread noticing the pause,
`_pause_ack` is still False, so an act with an old seat token lands on a game that
is meant to wait until the host resumes. The window is a few milliseconds of thread
scheduling; the test widens it deterministically (the technique
`tests/test_runner_review.py` uses for start races), and it reproduces every run.

*Example* (`test_a_person_cannot_act_on_a_restored_game_before_the_host_resumes`):
a paused game is saved, the server restarts, and the seat's first request (an act,
before any view) is answered 200 with the move applied; once the runner noticed the
pause the same act is refused 400 `paused`. Correct: refused from the moment the
game opens.

*Severity*: low. It needs a client that acts without viewing first, the move is a
legal one, and the host's resume still follows -- but a pause must hold from the
moment the game opens.

*Suggested fix*: in `submit`, refuse while the pause has not bound yet:
`if self._pause_ack or (self._pause_on and self._turn_begun is None): raise
paused` (`_turn_begun` is None only before the first turn, so a between-turns
pause mid-game is unaffected); or have `pause(on)` set `_pause_ack = True` at once
when `_turn_begun is None`.

## Small things (safe behaviour, worth a line)

- A cut stream on the optional talk question takes the whole game offline even
  though the seat could have said nothing and moved on to the turn question
  (`connect.py:482` raises `Offline`, which `seat.py` propagates by its own contract
  -- "`Offline` propagates"). Seen while testing the budget: a "gone" seat's first
  request cut, game offline at `used=1`, far under the limit. This is the documented
  behaviour, not a mistake -- an unreachable model means the turn question would fail
  too -- but an optional question costing the game its run is worth a thought.
- `_host_replace` is serialised under `record.switch` (`server.py:1942-1943`) and
  gates every memory change on `set_meta` succeeding (`1938-1941`); two replaces at
  once cannot leave meta and memory apart. Sound, noted because it is the natural
  place to look for a race next to finding 1.

## Checked and sound

- **A watcher while the game runs** (`test_a_watcher_reads_only_the_public_game_while_it_runs`):
  minds closed, the watcher gets the outsider view -- no army count under fog, no
  private event, no `clear_to` -- the public live stream with every number nulled,
  and 403 on thoughts, export and act. The stream renumbers for the watcher from
  public events only, so no gap leaks a secret signing.
- **Swapped or damaged token files** (`test_swapped_or_damaged_token_files_grant_nothing`):
  a watch hash in `game-tokens.json` and a host hash in `watch-tokens.json` are both
  dropped by the vault cleaners, so no old token (host, seat or watch) wakes the
  game; a damaged file leaves the vault empty and the server up (404 on every old
  token, 403 admin-required on the listing).
- **Two first requests at the same moment** (`test_two_first_requests_at_the_same_moment_open_one_runner`):
  two different old tokens at once restore the game once (the double check under the
  server lock, `server.py:1524, 1534`), one record, one runner thread, and both get
  the same paused view.
- **The spending limit** (`test_every_ask_costs_exactly_one_and_the_limit_never_passes`):
  one `Budget` is shared by all cloud seats and the runner asks serially, so there is
  no true concurrency inside a game; `Budget.take` spends one before the request goes
  out (`connect.py:103-108`), so requests seen == `budget.used` at every moment. The
  limit is never passed (the take at the limit raises `UsedUp` -> the game waits
  offline); the talk question costs one like any question; raising the limit works
  (`allow(more)` sets `limit = used + more`, `connect.py:110-116`); a fork gets a
  fresh `Budget` from its own body while the old one stands
  (`server.py:1897-1918`). A restored cloud game carries no budget and its cloud
  seats carry no model until the host gives a new `cloud_requests`
  (`_needs_budget`, `server.py:1824-1827`; `_resolve_deferred`, `1396-1405`) -- the
  budget is per-session and host-set by design, never persisted, so a restart cannot
  silently reset a spend mid-game.
- **Pact yield sequences** (`test_yield_stops_the_round_the_pact_breaks_ends_or_the_partner_falls`):
  paid while the ceasefire is active and the partner alive (both parties), nothing
  the round it breaks, ends by time, or the partner is knocked out in the same round;
  a stranger pays nothing; the round before it ends still pays.
- **The yield number under fog** (`test_the_yield_number_stays_hidden_under_fog`):
  the yield moves the public reinforcement number, and `engine._fog_clear_to` marks
  the `turn_started` event for the active seat (and knocked-out seats) only, so the
  partner and a watching host get `armies_due` as null -- the number cannot tell the
  partner that a ceasefire pays.
- **Join**: a freed seat is a person seat (`_freed_seats` keeps only person seats),
  and `_post_room_join` refuses a non-person seat, so a join can never put a
  model-named seat at the table; person names are not hidden, by design.

## Unproven suspicions -- traced, no deterministic reproducer

None this round. Every suspicion the four subjects raised was either proved (the two
findings) or resolved as by-design and sound (the watcher, the vault cleaners, the
single-restore lock, the per-session budget, the yield sequences, join). The act
race of finding 2 is real-traffic-tiny (sub-millisecond) but was proved
deterministically, so it is a finding, not an unproven suspicion.

## What was done

Read `docs/PLAN.md` sections 2-3, all of `docs/CONTRACTS.md` and
`src/pactbreaker/model.py` first, then the headings and findings of rounds 10 and 11
(not repeated here). Read `server.py` (rooms, tokens, watch, fork, replace, restore,
decorate), `runner.py` (start/pause/submit/_loop), `store.py` (TokenVault, fork,
_verify), `pacts.py` (ceasefire_yield, on_attack/on_eliminated/on_round_end),
`engine.py` (`_fog_clear_to`) and `views.py` (`events_for`, `_covered`,
`_visible_for`) closely against the four subjects; ran the real server on port 0
with `PretendLLM` for the paid seats. Eight tests in
`tests/test_attack_review_12.py`: two proven bugs as `pytest.mark.xfail(strict=True)`,
six verification tests. All run in well under 5 s each (slowest 1.02 s).

Unclear contracts and how they were read: (1) CONTRACTS.md says a restored game
"waits until the host resumes" -- read as the pause must hold from the moment the
game opens, not only once the runner thread notices it (finding 2). (2) It does not
say whether the spending limit is per-session or lifetime -- read as per-session and
host-set, since the budget is never persisted and a restored cloud game needs a fresh
`cloud_requests` to run (Checked and sound). (3) The talk question is "never
repeated: a bad or late answer only means that nothing is said now" -- read as
covering `BadAnswer`/`TooSlow`/`Refused`, not `Offline`, which the seat module
propagates by its own contract (Small things).
## After the round

Both findings are fixed: `_replace_locked` and both ways of opening a save hide revealing names; a pause asked before
anything runs holds from that moment, for turns and for open questions.
