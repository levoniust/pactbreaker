# Attack review, round 5

A second reader over what round 4 changed, the LLM protocol, the lenient places in
`parse()`, and the player-facing rules text. Method as before: act as a second
reader, ask at each step "what if two threads do this at once, what if it stops
here, what if the input is odd, does a secret get out?", prove every suspicion by
running real code in `tests/test_attack_review_5.py`, and list what could not be
proved separately. Forced orderings use a `threading.Event` or a controlled
sleep, never luck. No single test runs for more than about three seconds (the
slowest is 2.2 s); only port 0; nothing in `src/` was changed, so a proven bug is
a `pytest.mark.xfail(strict=True)` test.

## Suite result

`python -m pytest tests/ -q` on Windows, Python 3.12:

```
1798 passed, 2 skipped, 1 xfailed in 314.96s (0:05:14)
```

The baseline before this round was `1790 passed, 2 skipped`; this round adds
eight passing tests and one strict-xfail (finding 1). The two skips are the
Linux-only tests, skipped on Windows with a note, as before.

## Findings

### 1. A stuck save stalls every host request: `_host_stop` answers through the runner lock

**Lines.** `server.py:1085` (`_host_stop`), `server.py:176` (`GameRecord.status`),
`runner.py:177` (`Runner.status` takes `self._cv`), `runner.py:500`/`532`/`549`
(`_apply`/`_commit`/`_save` hold `_cv` across the save). Contrast
`server.py:165` (`minds_open`) and round 4's fix at `runner.py:101` (`stop`).

**What is wrong.** Round 4 made `Runner.stop()` return within about
`STOP_JOIN_SECONDS` even while a save is stuck: the stop flag is set without the
lock and the lock is taken only to wake waiters, with a timeout
(`runner.py:101`). But the host handler then answers
`{"status": record.status()}`, and `GameRecord.status` calls `Runner.status`,
which does `with self._cv` (`runner.py:177`). A save runs under `_cv`
(`_apply` → `_commit` → `_save`, `runner.py:500`-`549`), so a stuck save holds
`_cv` and `status()` blocks on it. The stop press therefore does not answer
promptly after all: the HTTP thread sits in `status()` for the whole stuck save,
and it holds `record.switch` the whole time, so continue and replace cannot get
in either until the save completes.

This is exactly what `minds_open()` avoids by reading the phase off the game
object without the runner lock, with the reason in its own docstring: "taking it
here would let one stuck save stall every request" (`server.py:165`). `status()`
does the opposite. `_host_pause`, `_host_resume` and the first `status()` read in
`_host_continue` stall the same way; only `_host_stop` also holds `switch`.

**Example.** `tests/test_attack_review_5.py::test_host_stop_response_returns_promptly_while_a_save_is_stuck`
(a `StuckStore` blocks `append`): the runner reaches a save and holds `_cv`; the
stop press claims `record.stopped`, `runner.stop()` returns within 1.5 s, then
the handler blocks in `status()`. After 2 s the answer has not come back and
`record.switch.locked()` is True; releasing the save lets it unwind. The test
asserts the desired prompt answer, so it xfails while the bug stands.

**Severity.** Low. The stop itself happens (the flag is set and the runner exits
after the save), there is no deadlock — the lock order `switch → runner lock →
record/hub/store` is respected and no handler holds the last three while waiting
for the runner, so there is no cycle — and the delay lasts exactly as long as the
stuck save, which continue would wait for anyway via the store lock. The damage
is a delayed answer and a held `switch`, against round 4's prompt-stop intent and
`minds_open()`'s own principle.

**Suggested fix.** Read the status fields (`_state`, `_seat`, `_message`,
`_since`) without the runner lock, as single atomic reference reads the way
`minds_open()` reads the phase, so no host handler can be stalled by a stuck
save; or give `status()` a bounded acquire. At minimum, `_host_stop` should not
hold `record.switch` across the `status()` call.

## Checked and sound

- **Lock order / deadlock.** `switch → runner lock → record.lock / hub.lock /
  store lock` (`server.py:157`). The runner publishes while holding `_cv` and
  publishing takes the last three; `_host_replace` releases the store lock
  (`set_meta`) before `runner.replace` takes `_cv`; `stop()` takes `_cv` with a
  timeout and releases before `store.load`. No handler holds the last three while
  waiting for the runner, so there is no cycle.
- **Duplicated / missing events.** `Hub.publish` drops an event whose number is
  not past `last_event_no`, so a stopped runner reporting a late save after a
  reload cannot double it; `catch_up` replays `events[last_event_no:]`, which is
  correct because event numbers are one-based (`test_hub_dedups_a_late_save_and_catch_up_replays_only_the_gap`).
- **Budget not double-counted.** `Budget.take()` (`llm/connect.py:72`) spends one
  request per send; `_resolve_models` and continue/replace reuse the game's one
  `Budget` without spending it, so re-resolving models on continue does not
  double-count.
- **Endless retry is contract and visible.** A failed save rolls the move back and
  retries like an offline model (`state "offline"`, "the game can't be saved,
  retrying"); `_retry_after_save_failure` checks `_stopped`, so a stop breaks the
  loop. Round 4's tests already cover the rollback and the retry.
- **Protocol numbers match the engine.** `_own_numbers` armies due is
  `turn.armies_due` (reserve and bonuses included); the pact spare and
  `_possible_moves` free count is `armies - reserved - 1`, which is the engine's
  `free_armies` (`model.py:234`, one army always stays, reserved stay too);
  `_pact_duties` quotes a ceasefire's `last_round`, a shared border's
  `max_armies` and a joint target's `target`, the fields the engine breaks on.
  Pinned by `test_own_numbers_quotes_the_armies_due_the_engine_sets`,
  `test_pact_duties_quote_the_pact_fields_the_engine_enforces` and
  `test_possible_moves_matches_the_engine_free_armies`.
- **No leaks.** `_pact_shown`/`_pact_dict` give a secret pact and its stakes /
  sweeteners only to the parties and spectators; `_player_dict` gives the reserve
  only to the player and spectators; `_territory_dicts` gives a reserved army only
  to the owner and spectators; `_turn_dict` filters open talk to the seat involved;
  `talk.py` emits a private message / offer / answer to the two parties only and a
  contentless `talked` to all. Checked over many random games across every
  settings combination (`test_view_filters_and_own_numbers_hold_across_random_games`)
  and directly (`test_secret_pact_and_reserved_armies_stay_with_the_parties`).
- **`parse()` lenient places are documented and safe.** The trailing-bracket
  repair closes exactly one level, so it can only rebuild the object the model
  meant (`test_parse_repairs_only_a_forgotten_last_bracket`); the bare
  message-plus-terms merge for kind `talk` and the `_from_actions`
  `end_attacks`/`end_turn` folding are the documented shapes.

## Unproven suspicions — traced, no deterministic reproducer

- **Continue on an `offline` (save-failure) game.** `_host_continue` takes the
  paused path unless `record.stopped` or the state is `error`
  (`server.py:1093`); a game stuck retrying a failed save is `offline`, so a bare
  continue does nothing and the host must stop first. That is arguably right (a
  broken store cannot be fixed by continuing) and the state is visible, so it is
  not called a bug; noted because it can confuse a host.
- **`_record_if_over` under the runner lock** (round 4's list): a slow disk stalls
  the game. Trace only; not changed.
- **`minds_open()` stale phase read** (`server.py:165`): documented as harmless;
  agreed, not a finding.

## Rules compliance

`docs/HOW-TO-PLAY.md` checked number-by-number against the engine and found
correct: setup (2-6 players, default 24 territories in 5 regions, at least 3
territories per player, 2 armies per owned territory, random fixed turn order);
the starting pool `start_pool * owned + late_bonus * position` with
`duel_handicap` only for the first player of a two-player game
(`engine.py:197`); reinforcement `max(min_reinforcement, owned // divisor)` plus a
full-region bonus of half the region rounded up `(size + 1) // 2`
(`worldgen.py:1315`) plus escalation `amount * ((round - start) // every + 1)`
(`engine.py:34`); the per-roll combat table reproduces `odds.roll_distribution`
exactly (3 v 2: 37.17 / 33.58 / 29.26 %, 1 v 2: 25.46 / — / 74.54 %, etc.) and
the take-the-territory table reproduces `odds.capture_chance` (2 defenders:
65.6 / 89.0 / 98.0 / 99.4 / 100.0 %, etc.); victory scoring, elimination and the
plague losses match PLAN. The protocol's promises were checked promise-by-promise
as above.

## Unclear contracts, and how they were read

- **`parse()` draft fallback vs PLAN.** PLAN line 513 says "Garbage, empty, huge
  or half-finished answers | Retry, then fallback." But `parse`
  (`protocol.py:622`, "models draft first: take the LAST valid one") returns the
  last *complete* draft when the final answer is half-finished, instead of raising
  `BadAnswer` (which would trigger a retry); the half-finished tail is simply not
  a candidate. This is proved by
  `test_parse_plays_the_last_complete_draft_and_ignores_a_half_finished_tail`.
  Read as intended: a complete earlier draft is a valid answer and playing it is
  reasonable recovery, while PLAN's "retry, then fallback" is for answers that
  cannot be parsed at all. Not called a bug; flagged because a model cut off
  mid-correction has its draft played. If the intent is "half-finished ⇒ retry",
  the fix is to reject when the trailing text forms an invalid candidate rather
  than fall back to the draft.
- **Stop / continue answer while a save is stuck.** CONTRACTS binds
  `Runner.stop()` (prompt), not the HTTP handler's answer. Finding 1 is read as a
  minor deviation from round 4's intent and `minds_open()`'s principle, not a
  contract violation.

## Added when merging

- Finding 1 is fixed: `Runner.status()` reads one value that is always replaced as a whole and needs no lock.
- Going on after a pause no longer waits for a stuck save. A person's refused save now wakes the game thread: a stop
  pressed during that save could be missed before, and the thread slept on for ever.
- The unclear contract is decided the other way: when the last answer is broken or cut off, the model is asked again. An older
  draft, which it had given up, is never played. A forgotten very last bracket is still repaired.
- This round found a mistake, so it does not count as clean.
