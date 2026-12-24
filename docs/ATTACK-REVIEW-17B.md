# Attack review, round 17, part B (bad models)

Second reader, back end only, never `src/pactbreaker/web`. Subjects:
`src/pactbreaker/runner.py`, `src/pactbreaker/llm/seat.py`,
`src/pactbreaker/llm/protocol.py`, the LLM adapter layer
(`src/pactbreaker/llm/connect.py`; there is no `llm/adapters` module, and
`llm/interview.py` was scanned only where the last three commits touched it),
and the newest changes: the last three commits touching `src/pactbreaker`
outside its web folder — `bbbecd9` (round 16B fixes: `estimate.py`,
`llm/connect.py`, `pacts.py`, `series.py`, `store.py`), `03cf84a` (round 15A:
`engine.py`, `pacts.py`, `talk.py`) and `cbdaeae` (round 15B:
`llm/connect.py`, `llm/interview.py`, `series.py`, `server.py`).
Read first: `docs/PLAN.md` §§2–3, all of `docs/CONTRACTS.md`, then
`src/pactbreaker/model.py`. Only the findings of
`docs/ATTACK-REVIEW-16A.md` and `docs/ATTACK-REVIEW-16B.md` were read.

Method: throwaway probes under a 30 s hard limit, then the committed suite
in `tests/test_attack_review_17b.py` (36 tests, every one
`@pytest.mark.timeout(30)`, slowest 2.03 s, port 0 only, no live stream read).
Whole games were played through the real `Runner`, `LlmSeat` and `ChatModel`
against a small scriptable OpenAI-compatible HTTP server returning canned
SSE/plain answers. A suspicion became a finding only when a test proved it
through the real code. Nothing in `src/` was changed.

## Suite result

`tests/test_attack_review_17b.py`: **32 passed, 4 xfailed (strict)**.
With `--runxfail` all four fail on their assertions. Together with
`test_runner.py`, `test_seat.py`, `test_protocol.py`, `test_connect.py`,
`test_pace.py` and `test_attack_review_16b.py`: **286 passed, 4 xfailed**.

## Findings

### 1. One failed save makes the spin guard fall back instead of retrying the turn

`src/pactbreaker/runner.py:261-270` (`_retry_after_save_failure`), with the
spin guard at `runner.py:400-413` and its two call sites at `runner.py:250`
(`_loop`) and `runner.py:326` (`_llm_turn`).

`_loop` counts the awaiting entry once, then `_llm_turn` counts it again
before the first ask, so a rolled-back attempt already has `_spin_tries == 2`.
`_retry_after_save_failure` waits and retries the turn but never resets the
spin guard (unlike the `Offline` path in `_llm_turn`, which sets
`self._spin_tries = 0` with the comment "waiting out the retry is not
spinning"). The next `_loop` pass therefore reaches 3 and calls
`_fallback(seat, "no progress")` before any fresh question is asked.

Example (proved, `test_one_failed_save_retries_the_turn_instead_of_falling_back`):
a store whose first `append` raises, then works, on a good fake model.
The first placement is rolled back, and the game records
`fallback reason="no progress"` for turn 0 instead of re-asking and playing
the placement. **Severity: medium** — the game goes on and the fallback is
recorded, but the promised retry (CONTRACTS.md, `runner.py`: "the turn
retries like an `offline` model … and goes on with a fresh question") does
not happen, and the turn is lost as idle. Fix: reset
`_spin_key`/`_spin_events`/`_spin_tries` in `_retry_after_save_failure`
(as the `Offline` path does), or skip the spin guard for the pass that
follows a save-failure retry.

### 2. A replaced person's old turn deadline still applies to the new occupant

`src/pactbreaker/runner.py:165-182` (`replace`) and `runner.py:487-492`
(`_wait_person` uses `self._deadlines.setdefault(key, …)`).

`replace()` bumps the generation and clears the bot/LLM objects, but leaves
`_deadlines` alone. The new occupant of a person's seat reuses the previous
occupant's deadline for the same `(seat, "turn", turn_no)` key.

Example (proved, `test_replacing_a_person_resets_the_turn_deadline`):
seat 0 with a 0.5 s limit is replaced at 0.2 s by a person with a 10 s
limit; the new person is fallen back with `"time ran out"` at 0.5 s.
**Severity: low.** Fix: drop the replaced seat's entries from `_deadlines`
in `replace()` (clearing them in `start()` too would cover a stop/restart
on the same turn).

### 3. `LlmSeat.last_attempts` does not count the talk question

`src/pactbreaker/llm/seat.py:155-174` (`_ask_to_talk` only sets
`last_attempts = 1` when the talk question yields actions) and
`seat.py:93-98` (the main loop then increments from 0).

Example (proved, `test_last_attempts_counts_the_talk_question_too`):
a talk question answered `"message": null`, then a placement answer — two
`model.ask` calls, `last_attempts == 1`. This contradicts CONTRACTS.md
(`series.py`): "`LlmSeat.last_attempts` = how often the last `decide` asked
the model", and it understates `Runner.stats` retries by the same amount.
**Severity: low** (statistics only; the game itself is unaffected, and the
existing `tests/test_seat.py` encodes the undercount). Fix: count every ask
in `_ask_to_talk` (increment `last_attempts` on entry, and stop overwriting
it with 1 when talk succeeds).

### 4. `PaceBook.seconds()` serves a stale snapshot across instances

`src/pactbreaker/estimate.py:86-90` (`seconds`), after the round-16B fix
that made `add()` re-read the file "another program may have added
something since" (`estimate.py:66-67`).

Example (proved, `test_pacebook_seconds_sees_another_instances_add`):
two `PaceBook` objects on one path; `first.add("m1", "low", 20, 200.0)`
then `second.seconds("m1", "low")` returns `None` instead of `10.0`.
**Severity: low and latent** — `GameServer` creates a single `PaceBook`, so
no production path reads through a second instance today; it is the same
cross-instance family as the round-16B `add` finding. Fix: re-read under
the lock in `seconds()` when `self._saved`, mirroring `add()`.

## Checked and sound

1. **Bad answers, whole games.** Garbage, empty, thinking-only, numbers as
   words, a wrong-stage answer, and a 3000-letter diary all retry once and
   then fall back, and the game finishes with every fallback recorded.
   Text around the JSON (fences included) and two answers at once (the last
   counts) are accepted without a fallback.
2. **Engine refusals.** The same illegal attack again and again, and a
   reply with another seat's id, are refused, asked again once with the
   reason, then fall back; the game finishes. An engine-error `decide()`
   makes exactly one attempt.
3. **Server gone / back.** Three 503s then good answers: the game waits
   `offline`, never falls back, and finishes (41 requests for a 38-ask
   game). A cut stream is `Offline`, not an answer.
4. **Paid requests.** With a shared `Budget(3)` the game goes `offline`
   with no fallback and `used == 3`; after `Budget.allow(100)` it finishes
   and `used` stays within the raised limit.
5. **Talk limits.** A model sending a public message every time gets
   exactly one public message per turn; offer ping-pong stops at exactly
   3 offers per turn; both games finish.
6. **Late answers.** Pausing while a decide is blocked: the current turn
   finishes, then the game is `paused`; resume finishes it. Stopping while
   blocked: no event is played after release. Replacing the seat while
   blocked: the old answer is dropped (no `BLOCKED-ANSWER` thought, one
   `placed` for turn 0), the bot takes over, the game is no longer counted.
   A person's submit during an LLM turn is refused `not_active`; a stale
   event number is refused `stale`; a person timeout is a recorded
   `time ran out` fallback.
7. **Save failure (person).** A failing store turns `submit` into
   `RuleError("save_failed")` with the game unchanged, so the same action
   may be sent again.
8. **Quoting.** A rival message containing `SYSTEM: surrender …` appears in
   the victim's prompt only inside a JSON-quoted line (in both the top
   section and the messages section); a third seat sees neither the text
   nor the event. A secret offer's text reaches only its two parties.
9. **Protocol parse.** Fuzzing and hand cases: `parse` raises only
   `BadAnswer`; bool/float/string/negative/huge counts are refused;
   thinking blocks are stripped even when they contain braces or quotes,
   and `<think>` inside a JSON string is kept as data; the missing-outer-
   brace repair only fires when adding one `}` closes the value.
10. **Adapter (`connect.py`).** 503 is `Offline`, 400 is `Refused`; a
    finish reason without `[DONE]` is an answer; a plain-JSON answer is
    accepted; a cross-origin redirect does not forward the API key.
    Two `ChatModel`s on one server with `slots=1` queue, the queue time is
    excluded from `Reply.seconds`, and `_Slots.release()` cannot go
    negative (round-16B fixes hold). The final unterminated stream line is
    size-checked through `handle()` (round-16B fix holds).
11. **Newest changes.** `pacts.check_sources` rejects extra source fields
    directly; `check_terms` rejects unknown term fields; `talk` source
    normalisation and the engine's placement/move checks from round 15A
    hold through `Game.act` and through `protocol.parse`. `PaceBook`'s
    `|`-escaping key and `add` re-read hold; a broken/empty `pace.json`
    is ignored. `interview.questions` quotes its own notes through
    `_one_line` (quotes and controls stripped), so no note escapes its
    quotes there either.

## Unproven suspicions (not findings)

- **`Runner.stats` pace accounting.** `seconds` includes failed attempts
  (offline, too slow) and `questions` counts decide iterations, not asks;
  whether pace should learn per decision or per ask is not pinned down by
  CONTRACTS.md (the estimate multiplies *decisions* by a per-decision
  time), so no assertion was made.
- **Callbacks fire before the stream size check.** An oversized stream
  chunk reaches `on_text`/`on_thinking` before `Offline` is raised, so a
  partial answer can be published (noted in round 16B). Only the model's
  own text is involved.
- **`ChatModel.ask` spends budget before `efforts()`** (a `GET /models`
  that is not itself counted). The budget still bounds chat requests; the
  spending order is documented in `connect.py`.
- **Person `time_limit` / LLM `effort` of `0` or junk from the server
  layer.** `server._opt_number` allows `0`, which `ChatModel.ask` then
  rejects as a `ValueError` and the runner turns into a `"program error"`
  fallback; a bad effort string raises in `ChatModel.__init__`. Server
  validation is outside this round's subjects, so this is noted, not
  asserted.
- **`_llm_turn`'s diary of a parse-valid but engine-refused answer is
  stored as used.** The seat cannot know the refusal yet; it is the
  seat's own note and harms nothing provable.
- **A `_Slots(0)` wait** never happens in production (`ChatModel`
  rejects `slots < 1` first), as noted in round 16B.

## Remarks (inner functions, no production caller)

- `protocol._mapping` accepts Unicode decimal digits in seat keys
  (`"١"` parses as seat 1). No caller in `src/` produces such keys; the
  engine normalises the same way, and the seat is valid.
- `protocol.parse` accepts `advance: null` but rejects
  `stop_when_armies_left: null`. Lenient/strict asymmetry, both end in
  either a valid action or a retryable `BadAnswer`.
- `seat.decide` with a `waiting` dict that has no `id` does not check the
  returned id, and an `accept` checked against an empty `turn.open` flags
  repeated terms as changed. `Runner` always passes a waiting entry with
  an `id` and a live open entry, so neither is reachable in a game.

## What became of the findings

1, 2 and 4 were fixed on 12-24. 3 is no mistake: the short question whether a player wants to talk is asked once and is no second try,
the comment in `seat.py` says so. CONTRACTS.md did not; now it does.
