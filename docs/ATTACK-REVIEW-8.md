# Attack review, round 8

Subjects: what the last two commits changed (`HEAD` `b925446`, "Seventh attack round
and its fixes", and `HEAD~1` `31d85c2`, "Status goes back to running after an outage
and after a person's turn") -- `Runner._running` and every status text and seat,
the public reason of a fallback, `pacts._new_id` with old saves, `server.py::_act`
and `_game_view` when minds are open or open between the view and the action,
`_stream` with `after`, `GameRecord.over()` -- plus `estimate.py` (every way to win,
extreme settings, `low <= expected <= high`, never negative, more players or land
never shorter) and `victory.py` / `plague.py` (ties, everybody knocked out at the
same moment, round limit and Final Plague in the same round, a player knocked out
during their own turn by the plague). Round 7's findings are not repeated.

Method as before: act as a second reader, ask at each step "what if two threads do
this at once, what if it stops here, what if the input is odd, does a secret get
out?", prove every suspicion by playing through the real code in
`tests/test_attack_review_8.py`, and list what could not be proved separately. No
single test takes more than about 1.5 s (the whole new file runs in 1.77 s); only
port 0 is used; nothing in `src/` was changed, so a proven mistake is a
`pytest.mark.xfail(strict=True)` test.

## Suite result

```
tests/test_attack_review_8.py: 12 passed, 8 xfailed in 1.77s
tests/test_attack_review_8.py tests/test_runner.py tests/test_estimate.py
  tests/test_victory.py tests/test_plague.py tests/test_pacts.py:
  268 passed, 8 xfailed in 4.59s
tests/test_server.py tests/test_engine.py: 102 passed in 10.15s
```

All eight xfails were re-run with `--runxfail`: they fail (not error), for the
reasons below.

## Findings

### 1. An offline model with a failing save becomes a dead `error`, not an offline retry

`src/pactbreaker/runner.py:338-352` (`_llm_turn`, `except Offline`). The handler
calls `self._save([])` under the lock *before* setting the `offline` state. If that
save raises, the exception is not `SaveFailed`, so `_loop` does not catch it and
`_run` turns it into state `error` with the exception text, and the thread dies.
CONTRACTS says a failed save in the runner thread retries like an offline model
(state `offline`, "the game cannot be saved, trying again").

Example (proven, `test_offline_with_failing_save_retries_instead_of_error`): an
LLM seat raises `Offline` once and then answers `end_turn`; a store whose first
`append` raises `OSError`. Expected: `offline`, retry, game over with two asks.
Actual: status `error`, "runner stopped with an error: OSError('disk gone')",
one ask, dead thread.

Severity: medium. The game is not lost (the last saved state is intact and
`continue` can bring it back), but the promised automatic retry does not happen,
and the error message exposes internal exception text where the contract wants
an offline retry.

Suggested fix: do not let the no-op save kill the retry -- wrap `self._save([])`
in `suppress(Exception)` and then set `offline`, or route through
`_retry_after_save_failure` (which sets `offline` before waiting). Set the state
before the save, as `_retry_after_save_failure` already does.

### 2. `status()` says `running` before `start()` and still says `waiting` after `stop()`

`src/pactbreaker/runner.py:71` (`_shown` is initialised to
`("running", None, ..., "not started")`), `runner.py:100-112` (`stop()` sets flags
and wakes waiters but never updates `_shown`), `runner.py:183-188` (`status()`
returns `_shown` as-is).

Examples (proven): a fresh `Runner` reports
`{"state": "running", "seat": None, "message": "not started"}`. After a person
seat is waiting and `stop()` returns with the thread dead, `status()` still
reports `{"state": "waiting", "seat": 0, "message": "waiting for Ann"}` -- the
person's submits are then refused with `stopped`, while the status still claims
someone is being waited for.

Severity: small. Nothing is lost and `stop()` itself is prompt, but any reader
of the status (including the `_host_stop` response) is told something untrue
about whether anything is happening.

Suggested fix: give `status()` a truthful state when no thread is working --
either record a `stopped` state in `stop()` / in `_run`'s `finally` when
`_stopped`, or derive it in `status()` from `_thread_active` / `_stopped` when
the phase is not `over` and there is no `error`. Add `stopped` to
`server.py:_FIXED_STATUS_MESSAGES`. See "Unclear contracts": the contract's
state list has no `stopped` or `idle` entry.

### 3. `_stream` resends buffered thinking/diary whose `no` is already `<= after`

`src/pactbreaker/server.py:1283-1287` (the backlog loop). The `HEAD` fix filters
already-seen backlog records only for `rec["kind"] == "text"`:

```python
if after is not None and rec["kind"] == "text" and rec["data"].get("no", after + 1) <= after:
    continue
```

`thinking` and `diary` records published by `Runner._collect_thoughts`
(`runner.py:459-464`) carry the same `"no"` (the event count when collected),
but are never filtered.

Example (proven, `test_stream_after_suppresses_thinking_and_diary_already_seen`):
an `open_minds` game, a buffered `thinking` with `"no": 1` and a `diary` with
`"no": 2`, then `GET /live?after=2` (the view's last event number). Expected:
only the initial `status`. Actual: the old `thinking` (and then the `diary`)
arrive again.

Severity: low. Duplicate display only: the backlog is gated by `_allowed`, so
this is not a secret leak, and a late reader still gets the thoughts. But a
reconnecting reader who already saw them gets them twice, which is exactly what
the `text` filter was added to stop.

Suggested fix: apply the same `no <= after` filter to `thinking` and `diary`
when the record carries a `"no"`. Streaming pieces from `_llm_turn`'s
`on_text`/`on_thinking` carry no `"no"` and cannot be filtered this way (see
"Unproven suspicions").

### 4. `estimate.decisions` gets shorter when a 7th player joins an early Final Plague game

`src/pactbreaker/estimate.py:68-76` (the Final Plague cap) with
`estimate.py:29-47` (`_plague_rounds`). The cap uses `per_player =
territories / players` armies, so more players means fewer armies per player,
fewer rounds until the plague wipes them out, and the capped total can fall
faster than the base rounds grow. The module docstring promises: "More players,
a bigger map, more messages and slower models never make the estimate shorter."

Example (proven, `test_more_players_never_shorter_with_early_final_plague`):
`Settings(final_plague_round=1)`, players 6 -> `(118.125, 168.75, 253.125)`,
players 7 -> `(110.25, 157.5, 236.25)`: every bound drops. The same dip occurs
with `final_plague_round=2`.

Severity: low. `settings.check` rejects more than 6 players, so this is not
reachable through the server's settings path; `decisions()` itself only guards
`players < 2`.

Suggested fix: reject `players > 6` in `decisions()` with `ValueError`, matching
`settings.check`, or make the cap monotone in players by construction (e.g. cap
rounds from the armies of a fixed reference player count, not the game's own).
See "Unclear contracts".

### 5. `estimate` crashes or raises the wrong error type on odd inputs

`src/pactbreaker/estimate.py:38-41` (`_plague_rounds` divides by
`settings.territory_divisor` unchecked), `estimate.py:133-137` (measured
`seconds` is passed to `float()` without catching `TypeError`), and
`estimate.py:121-122` (seat dicts are used via `.get()` unchecked).

Examples (proven): `decisions(Settings(final_plague_round=5,
territory_divisor=0))` raises `ZeroDivisionError`, not `ValueError`;
`duration(Settings(), [{"seconds": 1}], measured={"seconds": None})` raises
`TypeError`; `duration(Settings(), [None])` raises `AttributeError`. The
neighbouring validations all raise `ValueError` (bad per-seat seconds, bad
measured decisions, `players < 2`, ...).

Severity: small. `settings.check` rejects `territory_divisor < 1` and the server
validates seats before calling `duration`, so the server path is safe; direct
callers get a crash or an inconsistent error type instead of a clean refusal.

Suggested fix: validate `territory_divisor >= 1` in `decisions()` /
`_plague_rounds` and raise `ValueError`; catch `TypeError` alongside `ValueError`
for measured `seconds`; require each seat to be a `dict` and raise `ValueError`
otherwise.

## Checked and sound

- **`_running` after the last two commits.** Offline retry re-asks as
  `running` (not stuck `offline`), a person's turn goes back to `running` for
  the next seat, and a pause requested during a person's wait reports
  `pausing` while the turn may still be submitted, then `paused` between turns
  (guarded by `test_pause_during_person_wait_still_allows_the_turn_to_finish`).
  A failed save in a bot/LLM commit retries with state `offline` and the fixed
  message "the game cannot be saved, trying again".
- **Public fallback reasons.** Every `Runner._fallback` / `game.fallback` call
  now passes a fixed text (`no progress`, `bot error`, `no model`,
  `program error`, `no answer`, `illegal action`, `time ran out`); a bot
  exception's text goes only to `last_error` and a private `mistake` thought
  (guarded by `test_bot_error_fallback_reason_is_fixed_and_public`).
- **`pacts._new_id` with old-style saves.** With pre-existing pacts numbered
  `0, 1, 2, 5, 6` (mixed secret/public, `ended`), new ids stay unique and keep
  the even=public / odd=secret parity for every pair; replacing a public
  ceasefire with a secret one and then a public one again yields ids `0, 1, 2`
  with the old pact ended `agreed` / `replaced` and no credit.
- **`server._act` / `_game_view` when minds open between view and action.**
  Probed over HTTP with a secret pact: a seat's closed view number (renumbered
  visible count) submitted after a cheat is converted through
  `events_for(seen[:number], seat)` and still passes through the stale and
  not-active checks; a view taken after the cheat carries the real number and
  the conversion maps it to the runner's visible count. No double action and
  no secret was exposed.
- **`GameRecord.over()`** (`server.py:165-172`). It is `False` while the hub
  watermark lags the event list (phase already `OVER`, save not yet published)
  and `True` once published; it never opens minds for an unsaved end.
- **`_stream` numbering while minds are closed.** Replay and live events keep
  the per-seat renumbering, and `after` with the view's number resends nothing
  (round 7's tests still pass).
- **`victory.check_end` and `eliminate_many`.** Brute-forced over alive masks,
  owners and all three win modes with realistic pre-ranks: ranks are always a
  permutation of `1..n`, the winner is rank 1, and the `ranking` list matches.
  An exact `round_limit` tie returns `False` (extra rounds); if the Final
  Plague then empties everybody, `eliminate_many` keeps the best-held player
  before the hit, ranks the rest by (territories, armies, lowest seat), and
  `check_end` makes that player the winner. A `domination` tie on share breaks
  by armies, then lowest seat, as the existing tests assert.
- **`plague` in final rounds and on a player's own turn.** `end_turn` in a
  final-plague round counts the idle streak but takes no loss; `final_plague`
  takes `max(final loss, own Black Death would-be loss)` per player and
  increments `plague_level` only for players whose own loss applied; losses
  never exceed the armies held and `emptied` territories are ownerless with
  zero armies. A player whose own Black Death empties their last territory is
  left ownerless by `end_turn`, for the engine to eliminate next.

## Unproven suspicions -- traced, no deterministic reproducer

- **`pacts._new_id` can loop forever when `len(state.players) < 2`.** With
  `pairs == 0` the secret branch adds `2 * pairs == 0`, so if the computed id
  is already taken it never terminates (traced with a 1-player state holding a
  pact of id 1). `sign()` requires two different alive seats via
  `check_terms`, so it is unreachable through `sign`; `_new_id` is private.
  Not tested, because the test would hang.
- **Streaming `on_text` / `on_thinking` pieces have no `"no"`.**
  `Runner._llm_turn` publishes them with only `seat`, `turn_no` and `text`, so
  `_stream`'s `after` filter cannot suppress them and a reconnecting reader
  gets them again from the backlog. Traced by reading the code; the collected
  `thinking`/`diary` case is proven in finding 3, but no live LLM seat was
  wired up to prove the streaming case.
- **`eliminate_many` with a `before` that omits a living player who lost all
  land** leaves that player alive with no territories. The engine always
  builds `before` for every alive player (`engine.py:245`); only a direct
  caller can omit one.
- **`check_end` with a hand-crafted dead player already carrying rank 1** (not
  the winner) keeps the duplicate rank. The real flow only assigns rank 1 to
  the winner or the last player eliminated, when `alive` is empty.
- **`final_plague` emits a zero-loss event when `plague_first <= 0`.**
  `settings.check` rejects `plague_first < 1` whenever the plague is on, so
  this needs a hand-built `Settings`.
- **`Runner._llm_turn` if `decide()` returns something other than a list or
  `None`** (e.g. a dict or string): it would iterate its keys/characters into
  `_play_one`. The real `LlmSeat` returns `list[dict] | None`.
- **`replace()` while a seat is offline** changes only `_shown`'s message;
  the state and seat still describe the offline seat until the next
  `_set_state`. Transient, and the next loop iteration overwrites it.

## Unclear contracts, and how they were read

- **Runner status list.** `CONTRACTS.md` (`runner.py`) lists
  `running|pausing|paused|offline|waiting|over` -- no `stopped` or `idle`.
  Finding 2 was read as: a status must not claim `running`/`waiting` when no
  thread is working. The suggested fix adds `stopped`; if the intended design
  is instead to keep the last state after `stop()`, the contract should say
  so explicitly.
- **`estimate`'s own validation.** `settings.check` caps players at 2-6,
  territories at 12-60, `territory_divisor >= 1`, `plague_growth >= 2`.
  `estimate.decisions`/`duration` guard only some of these. Findings 4 and 5
  were read as: estimate should raise `ValueError` for the same invalid ranges
  rather than return a number or crash. If estimate is only meant to be called
  with checked settings, those findings are defensive only.
- **`_stream` `after` and thoughts.** `CONTRACTS.md` says `after` counts the
  same way as the view's `number`, and the `HEAD` filter treats buffered
  `text` as belonging to an event. Finding 3 was read as: `thinking`/`diary`
  records carrying a `"no"` belong to the same rule. If thoughts are meant to
  be replayed whole on every reconnect, the `text` filter is the odd one out.
- **Domination tie-break.** Neither `PLAN.md` nor `CONTRACTS.md` states a
  tie-break for domination (only for round limit and for simultaneous
  elimination). The code's most-armies-then-lowest-seat rule and its existing
  tests were left as they are.

## Answer

All five fixed. A status `stopped` exists now (before `start()` and after `stop()`). Thoughts are left out of the backlog only when they are
older than the newest event the reader has: one that belongs to it may not have been seen. More than 6 players are refused by the estimate too.
