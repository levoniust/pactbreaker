# Attack review, round 7

Subjects: what HEAD (`36ea649`, "Numbers no longer give away secret pacts") changed --
`pacts.find` / `pacts._new_id`, `views.own_events`, the view's `number`,
`Runner.submit`, the numbering inside `server.py::_stream` with `after`, reconnecting,
minds opened in the middle by the cheat, a saved game loaded again, fork, replace --
every way a player could notice a secret pact or learn reserved armies, private words,
thoughts or the dice key before the end (error texts, refusals, `llm/protocol.py`
prompts, status messages, report, export; timing excluded), and pacts of every kind
when a partner or the target is knocked out mid-turn, with stakes and sweeteners,
adding up all armies after every action. Method as before: act as a second reader,
ask at each step "what if two threads do this at once, what if it stops here, what if
the input is odd, does a secret get out?", prove every suspicion by running real code
in `tests/test_attack_review_7.py`, and list what could not be proved separately.
No single test takes more than about 1.7 s (the whole new file runs in 1.66 s); only
port 0 is used; nothing in `src/` was changed, so a proven mistake is a
`pytest.mark.xfail(strict=True)` test.

## Suite result

```
tests/test_attack_review_7.py: 19 passed, 6 xfailed in 1.66s
tests/test_attack_review_7.py tests/test_hidden_pacts.py tests/test_views.py
  tests/test_pacts.py tests/test_engine_review.py tests/test_runner.py
  tests/test_protocol.py tests/test_server.py tests/test_attack_review_6.py:
  341 passed, 6 xfailed in 20.19s
```

All six xfails were re-run with `--runxfail`: they fail (not error), for the reasons
below. The full suite was not run: it took 5 minutes in round 5 and the changes under
review live in the modules above.

## Findings

### 1. Opening the minds in the middle switches the numbering, and a person is locked out as "stale"

**Lines.** `server.py:1001-1002` (the view: `shown` is `views.spectator` once minds
are open, but `"number"` stays `len(views.events_for(game.events, caller.seat))`),
`runner.py:150-152` (`submit` compares against that same own count),
`server.py:1078-1080` (`_act` renumbers only while minds are closed), and
`server.py:1250-1259, 1273, 1290-1292` (`_stream`'s `numbered()` returns real
numbers once minds are open, and the live loop does not even check `after`).

**What is wrong.** While minds are closed the two numberings agree for a seat that
has seen everything: own count, last event `no` and `len(events)` are all the same,
so HEAD's fix works. The moment minds open -- a cheat, or `open_minds` from the
start -- the view's `events` become the spectator's, numbered with the real global
numbers, while `number` stays the seat's own (smaller) count, and `submit` still
expects the own count. A client that does the natural thing, act with the last
event number it was shown, gets `409 stale` for every action, for ever: the
message even says "the game has moved on: N events now", where N is a number that
is not the last event number in the same view. The same switch breaks the stream:
`_stream` now compares real numbers against an `after` that was taken from the
view's own `number`, so events with a real number above the own count are sent
again (they were already seen, as own-numbered events, before the cheat).

**Examples.** `test_after_a_cheat_a_player_can_act_with_the_last_event_number`
(secret ceasefire 0-1, cheat by seat 2, then seat 2 acts with
`view["events"][-1]["no"]`: expected 200, got 409 `stale`); and
`test_stream_after_a_cheat_with_the_view_number_resends_nothing` (reconnect with
`after=<view number>` after one public action: expected no event, got the
already-seen ones again). The closed-minds reconnect is pinned sound by
`test_stream_reconnect_with_the_own_number_while_minds_are_closed_resends_nothing`.

**Severity.** Medium. Clients that always use the `number` field (the gate script
`tests/gate_people.py:100` does) still work, and the view does carry that field,
so this is not a lockout for every client -- but the contract's own words are
"`number` comes from the last view" and the stream's are "`after` counts the same
way", and the view's events are presented with real numbers that look like the
cursor. A front end built on the event numbers (the obvious reading) is locked
out after any cheat, and a stream client silently duplicates events.

**Suggested fix.** Pick one numbering and make view, stream and `submit` agree on
it, and say which in the contract. The smallest change that keeps `submit`
working without `Runner` knowing about minds: in `_game_view`, when minds are
open, set `"number"` to `len(game.events)` (the last real number in the view),
and in `Runner.submit` accept either the current own count or the current total
count (both are "current"; any other number is still stale). Then `_stream`'s
`after` after minds open also means the real position. Alternatively give
`Runner` a minds-open flag set by the server on cheat/open and use the total
count everywhere once minds are open -- but do not leave `number` defined by
`visible_to` while the events it numbers are the spectator's.

### 2. Pact numbers collide after loading (or forking) a save signed before HEAD

**Lines.** `pacts.py:314-323` (`_new_id` counts the pacts already in
`state.pacts`), `store.py:878-897` (`load` rebuilds the state exactly as stored,
with no remapping of pact ids), `store.py:899-984` (`fork` copies the snapshot
state as stored).

**What is wrong.** `_new_id` is only unique if every existing pact already carries
a HEAD number (public 0,2,4..., secret per pair). A save written before HEAD
numbered pacts `0, 1, 2, ...` in signing order, whatever their secrecy, and
`load`/`fork` accept it unchanged (correctly -- round 2 pinned old saves loading).
Signing the next pact then counts *those* ids as if they were HEAD numbers and
can hand out an id that is already taken. `pacts.find` then returns the first
pact with that id, so `end_pact` checks, `_conflicts` (which skips a pact whose
id equals the new pact's) and every view that keys pacts by id become ambiguous.

**Example.** Two public ceasefires signed before HEAD, ids 0 (pair 0-1) and 1
(pair 2-3); load the save and sign a secret ceasefire for pair (0, 1) -- it gets
`2 * (0 + 6 * 0) + 1 = 1`, the (2, 3) pact's id. Proven by
`test_pact_id_after_loading_an_old_style_save_does_not_collide` and, through the
same copied state, `test_pact_id_in_a_fork_of_an_old_style_save_does_not_collide`.
`test_pact_numbers_stay_unique_under_the_current_scheme` (hypothesis, 25 runs)
pins that the scheme itself is unique when all pacts were signed under it, so
this is purely the load/fork seam.

**Severity.** Medium. It needs a pre-HEAD save, which round 2 deliberately keeps
loadable, and it only bites on the next signing -- but once two pacts share an
id, an `end_pact` offer can name the wrong pact and a conflict warning can be
silently dropped. The new pact is otherwise created normally, so the corruption
is quiet.

**Suggested fix.** Make `_new_id` take the existing ids into account (e.g. take
the smallest HEAD number of the required parity that is not already used, or
search upward from the counted value), or remap the loaded state once in
`Store.load`/`fork` when the ids do not fit the HEAD scheme (public even,
secret odd, secret ids unique per pair in the counted order). The former is one
function and covers hand-built states too.

### 3. A bot or LLM fallback broadcasts the engine's private error text to every player

**Lines.** `engine.py:545-550` (`_stays`: "... and N reserved for a pact"),
`runner.py:510-511` (`_apply`: `game.fallback(seat, f"illegal action: {exc.message}")`),
`runner.py:369-372` (`_llm_turn`: second refusal falls back with `outcome[1]`,
the engine's `RuleError.message`), and `engine.py:724,730` (the `fallback` event
is emitted with `visible_to=None`, i.e. to everybody).

**What is wrong.** The error text is written for the actor to correct itself:
how many armies a territory has, that N of them are reserved for a pact, and in
`pacts.check_sources` what the actor's own stake and sweetener are. While minds
are closed that text is safe when it goes back to the actor (server `_act`, or
the LLM retry in `llm/seat.py`). But when the same refusal becomes a fallback,
the whole message becomes a public event that every other player's view and
stream carry. A third player who never saw the secret pact learns, from the
fallback alone, that the seat has a pact and exactly how many armies are
reserved on a named territory; a refused offer answer leaks the stake and
sweetener amounts of a private offer the same way.

**Example.** `test_a_bot_fallback_does_not_broadcast_a_reserved_secret_pact`:
seat 0 signs a secret ceasefire reserving 4 armies on territory 0, then attacks
from it; `Runner._apply` falls back with
`"illegal action: territory 0 has 5 armies, 1 must always stay and 4 reserved
for a pact, so 0 can leave it"`, and that string is in seat 2's view.

**Severity.** Medium. It only fires when a bot/LLM seat makes the same mistake
twice (or a bot makes it once), so it is not a standing leak like an unfiltered
view -- but it is exactly the channel round 5/6 were closing: a secret pact
announced by a side effect, with the reserved amount attached.

**Suggested fix.** Never put a `RuleError.message` into a public event. Give the
`fallback` event a fixed, safe reason (the engine already has stable codes;
publish the code, e.g. `"no_free_armies"`), and keep the full message only in
the retry prompt for the actor and in `Runner._note_mistake` (thoughts, which
are already gated). The same applies to `_apply`'s `"illegal action: ..."`.

### 4. Small: `Runner.submit` accepts a float `number`

**Lines.** `runner.py:151-152` (`if number != current`). Python equality makes
`2.0 == 2`, so a float number passes the stale check; every other number check
in the codebase (`model.py:_is_int`, `views._check_seat`, `server._int`) rejects
non-ints, and `server._int` already rejects a float in the body, so this is only
reachable through the `Runner` API directly. Proven by
`test_submit_rejects_a_float_number_and_changes_nothing` (a `place` with
`number=float(len(game.events))` is played). Severity: low -- no secret and no
state corruption beyond accepting a type the contract says is an int. Fix:
`if not _is_int(number) or number != current` (and raise `RuleError("bad_number")`
for the former). Note a bool number is not reachable in practice: `True == 1`
and a real game always has at least two events, so it is always stale.

## Checked and sound

- **Hidden events neither count nor block.** After HEAD, `Runner.submit` and the
  view's `number` both count `views.events_for` for the seat, so a secret pact
  between two others no longer makes the third player's next action stale
  (`test_hidden_pacts.py` still passes; the duplicate-submit test here pins the
  converse: the same number twice gives one change and one `stale`).
- **`_stream` numbering while minds are closed.** The replay and live loops
  share one `counted` counter, events above the watermark are skipped in the
  replay and sent live exactly once, and a reconnect with `after` = the last own
  number resends nothing (new passing test). The live loop not checking `after`
  is correct: live records are published after the watermark was taken.
- **Load and fork while talk is open.** A fork taken while an offer waits keeps
  the open entry and the signed secret pact, and signing in the fork stays
  unique (new passing test). `store.load` of a game with a signed secret pact
  keeps it hidden from a third player, and the party's own-count submit still
  works.
- **Replace.** No event is emitted on replace, so other seats' numbers do not
  move; the old person's token and streams die first (round 6). Nothing new.
- **Accept vs refuse, secret pacts.** Before collection a third player's view
  is identical after an accept and after a refuse (events, pacts, kept/broken
  counts). After the turn ends the only difference is the public `armies_left`
  event -- the total stake+sweetener leaving one territory, with no kind, no
  secrecy flag, no split and no reserve -- which PLAN section 2 explicitly
  allows ("others may still notice staked armies leaving the board, but are
  not told why"). Public pacts, by contrast, are shown in full, as intended.
- **LLM prompts.** `protocol.request` for a third seat has no pact lines at
  all, no private message text, and no `reserved` count on another seat's
  territory (the generic pact examples in the instructions do name kinds and
  `secret`, but they are examples, not this game's pacts). A party's prompt
  does contain its own pact. `views.facts` shows only the seat's own pacts,
  stakes and reserve; `_pact_duties` only its own active pacts.
- **Error texts and refusals.** Probing `end_pact` with every number 0..7 gives
  one uniform refusal (`pacts.check_terms` via `find`), as HEAD intended.
  Status messages are fixed for non-hosts (`Handler._filter_status`), with
  only the cheat note kept. Report needs minds open and the host; export needs
  the admin or a finished game (new passing test).
- **Pacts when a partner or target falls mid-turn.** Counting board + reserves
  + collected stakes of active pacts + the current turn's `armies_due` (the
  due term matters: a reserve becomes due at a turn start, so without it every
  turn start looks like an army loss), every scripted case conserved the total
  except for explained roll losses, plague losses, and the destructions the
  contract itself prescribes: a joint target whose target is taken in the
  signing turn pays both sweeteners and lifts both stakes, crediting only the
  attacker; a collected ceasefire broken by eliminating the partner gives the
  victim both stakes plus the sweetener already collected; a shared-border
  pact whose partner is taken uncollected is `void` with no gift paid; a
  joint target expiring with one breaker returns both stakes to the tryer,
  with two breakers destroys both stakes; a target emptied by the Black Death
  on its own turn settles without breaks. A 4-player `traitor`/`faker`/
  `greedy`/`opportunist` game with plagues, stakes and sweeteners keeps
  `simulate.check_invariants` after every action and never leaves an active
  pact with a dead party.
- **Numbers in the current scheme.** The hypothesis test above: signing any
  sequence of ceasefires and joint targets, public or secret, keeps ids unique.

## Unproven suspicions -- traced, no deterministic reproducer

- **`pacts.end_early`'s distinct errors.** It raises `pact_not_found` vs
  `pact_not_active` (`pacts.py:545-549`), unlike the uniform refusal in
  `check_terms`. Reachable in principle only from `talk.answer` accepting an
  `end_pact` offer, and open talk blocks every other action, so the pact's
  status cannot change between offer and answer. No reproducer through real
  play; if the status could change (e.g. a fallback silencing), the distinction
  would tell the answering seat whether a number names an ended pact, which
  they signed themselves anyway. Left alone.
- **The dice key in `protocol._event_line`.** Its `else` branch copies the
  first four scalar fields of an event's data, which for `dice_revealed` would
  include the key. Traced, not proved as a leak: `dice_revealed` is only
  emitted when the game is over, `LlmSeat.decide` returns `None` before building
  a request in that phase, and the runner loop stops before `_take_turn`. A
  direct `request()` call with a post-game view would leak, but no real caller
  does that. Worth a one-line guard (skip `dice_revealed` / the `key` field)
  regardless.
- **Fork inherits `cheat` in meta.** `store.fork` copies the whole meta except
  `counted`, so a fork of a cheated game carries `cheat: True` in the save,
  while `_host_fork` registers it with `cheat=False` and `_open_saved` later
  restores `cheat=True`. CONTRACTS says only that a fork gets
  `meta["counted"] = False`; whether a fork should start with minds open is
  not stated. I read the running registration as authoritative and did not
  call it a mistake, but the two disagree on reopen.
- **`_act`'s renumbering reads `record.game` after `submit` returns.** If a
  continue/fork swapped `record.game` in between, the `before` slice could be
  computed on the wrong game. No forced interleaving was produced; the normal
  lock order makes it a race of a few instructions. Noted only.

## Unclear contracts, and how they were read

- **`number` after minds open.** CONTRACTS says only "`number` comes from the
  last view". I read the view's `number` field as authoritative (that is what
  `gate_people` uses), and on that reading HEAD is self-consistent for
  `submit` -- but the view's events, the `_act` answer and the stream all
  present real numbers once minds open, which is why finding 1 is reported
  rather than silently accepted. The fix in finding 1 makes all three agree.
- **`_new_id` for pre-HEAD saves.** CONTRACTS does not say saves signed under
  the old numbering are remapped; round 2's "old saves are accepted, never
  rejected" was read as "load them", and finding 2 is that the next signing
  then collides. If old saves are instead meant to be rejected, that should be
  stated -- rejecting is worse for players than remapping.
- **Uncollected elimination of a partner.** CONTRACTS says the eliminated
  party's stake "is destroyed" and the partner's "returns"; the existing test
  `test_on_eliminated_uncollected_lifts_partner_reservation_only` pins the
  current behaviour (reservation lifted, armies stay on the board, now under
  the capturer), and the mid-turn tests here follow that reading instead of
  calling the uncollected case a bug.
