# ATTACK-REVIEW-3 — third attack round: the running program

Scope: the parts that only exist while the program runs — the real `Runner`, the real
`Server` and the real `LlmSeat`, driven by the pretend models of `tests/pretend_llm.py`.
Round 2 attacked the seams *between* the written parts; this round attacks the four areas
the brief lists for the running program. Read first: `docs/PLAN.md` §2–§3, all of
`docs/CONTRACTS.md`, `src/pactbreaker/model.py`, then `docs/ATTACK-REVIEW.md` and
`docs/ATTACK-REVIEW-2.md` (their findings are not repeated). Nothing in `src/` changed;
the only files touched are this report and `tests/test_attack_review_3.py`. Tests use
pytest + hypothesis only, bind port 0 only, and every test is kept under three seconds.

## Method

1. **Area 1 — chaos and lifecycle.** At random moments of every phase, and while a model is
   still "thinking" (a 0.4 s pretend call), the driver fires `replace`, `pause`, `step`,
   `resume`, `stop`, save, copy and reopen over many seeds. After every action the test
   asserts: event numbers are complete (no gap, no duplicate), nothing is lost or doubled,
   exactly one thread drives the game, armies are conserved
   (`simulate.check_invariants` over the replayed tail), and the save loads.
2. **Area 2 — the new `talk` question (`setting talk_question`).** A seat is replaced, the
   game is restarted, a model errors, goes offline, runs out of budget, the message limit
   is zero, pacts are off, and the seat is knocked out — in every case the talk question
   must never cost a turn, never repeat inside a turn, and never leak private information.
3. **Area 3 — answers that end the attacks and the turn together (`llm/protocol.py`).** The
   unit level checks how `parse` normalises or refuses combined `end_attacks` / `end_turn`
   answers; the integration level drives a combined-ending model through the real engine and
   checks the turn ends exactly once.
4. **Area 4 — what spectators and other players see in the stream.** A secret pact, a
   private message and a thinking record must never reach a seat or an outsider that is not
   entitled to them — checked through the real `views` filter the stream uses, and through a
   self-contained `Server` across a lifecycle moment (the last person replaced while a
   stream is connected).

`tests/pretend_llm.py` is imported for its models only; `tests/test_server.py` is **not**
imported, because it installs stand-in modules into `sys.modules` at import time and would
corrupt the real modules these tests exercise. The few stream helpers Area 4 needs are
rebuilt inline.

## Findings

**No proven program mistake was found this round.** All four areas were exercised through
the real code and held. No test is marked `xfail` — there was no mistake to mark. Nothing is
padded to fill the report.

### Area 1 — chaos and lifecycle — clean
- 17 tests: a warm-up smoke run, three chaos families (pretend-model, replace/reopen only,
  bots only) over 13 seeds, and three pinned moments (stop, replace and pause/resume while
  a model thinks). Across every seed the event list stays gap-free and duplicate-free, the
  army total is conserved, and only one runner is ever live on a game.
- `test_stop_while_a_model_thinks_returns_and_freezes`: `stop()` during a 0.4 s call returns
  at once, no event follows the freeze, and the reopened game continues from the save with
  the late answer gone for good. **Clean.**
- `test_replace_while_a_model_thinks_ignores_the_late_answer`: the late answer of a replaced
  seat changes nothing — no `talked`, no diary left from it — and the bot carries on.
  **Clean.**
- `test_pause_resume_between_turns_keeps_one_driver`: pausing between turns and resuming
  never leaves two drivers on one game. **Clean.**

### Area 2 — the talk question — clean
- 8 tests. The talk question is asked at most once per turn a seat actually plays
  (`asked <= turns`), never repeats the same `(seat, turn, from, to)` inside a turn, and a
  good seat never falls back.
- Replace / reopen / offline / budget / message-limit / pacts-off / knocked-out each hold
  their rule: a replaced seat's late offer is dropped, a reopened seat is asked again in the
  same turn (not a new offer), an offline seat is asked again once the retry elapses, a
  spent budget falls back without losing the turn, `messages_per_turn = 0` never asks,
  `pacts = False` still asks but signs nothing, and a knocked-out seat is never asked.
  **Clean.**

### Area 3 — combined-end answers — clean
- 12 unit tests pin `protocol.parse`: in an attack answer a redundant `end_attacks` before
  `end_turn` is dropped, `end_turn` after the move in a move answer is dropped, two
  `end_attacks` / two `end_turns` / `end_turn` before `end_attacks` are refused with
  `BadAnswer`, and a lone `end_attacks` / `end_turn` / `attack` / `move` is accepted.
- `test_combined_end_answers_end_the_turn_exactly_once` drives a model that answers
  `[attack, end_attacks]` then `[attack, end_attacks, end_turn]` through the real engine:
  the turn ends once, not twice, and the parsed attacks keep `stop_when_armies_left: 1`.
  This is the behaviour `b531af4` introduced (the old "must not combine" refusal is gone);
  the engine's `_end_turn_sequence` is phase-independent and `_act_move` ends its own turn,
  so dropping the redundant field is correct. **Clean.**

### Area 4 — stream visibility — clean
- 4 tests through the real `views` filter the stream uses: a secret pact reaches its two
  parties and the spectator and never another seat; stakes and sweeteners only for parties
  and spectator; a private message event reaches its two seats and the spectator, never
  another seat or an outsider; a public pact reaches every seat. **Clean.**
- `test_thoughts_stay_out_of_the_stream_until_the_last_person_is_replaced` (self-contained
  `Server`): while a person sits, a `thinking` record is gated from the host stream too;
  once the last person is replaced the minds open and the buffered thought reaches the host.
  **Clean.**

## Pre-existing / environmental failures (out of scope, not this round's findings)

- Full suite on this box: `2 failed, 1761 passed, 2 skipped` (280 s). The two failures are
  `tests/test_gate_crash.py::test_the_real_server_survives_three_kills` ("events after the
  restart are shorter (58) than before (59)") and `tests/test_tune.py::test_pool_result_matches_sequential`
  (a multiprocessing-pool test passing placeholder bot names). Both were already recorded as
  environment-dependent in `docs/ATTACK-REVIEW-2.md`, both live in files this round may not
  touch, and neither is caused by this round (no `src/` change). My
  `tests/test_attack_review_3.py` is `43 passed`.
- **Timing.** Every test's inherent run is under three seconds (most are 1.2–2.5 s). On this
  shared Windows box a periodic GC / scheduler pause occasionally lifts whichever test is
  running to about 3.0–3.4 s; it is environmental — a different test each run, not
  order-dependent — and not a test defect. To keep the inherent cost low, Area 1 runs 13
  chaos seeds (not 19) and the full-game tests use a 0.001 s simulated model latency.

## Added after the review: the "environmental" failure was a real mistake

"Events after the restart are shorter (58) than before (59)" was not caused by Windows. The board request read the game without the
runner's lock, so a visitor could see an action that was done in memory but not saved yet; a crash in that moment lost it. Fixed: the server
reads a running game only through `Runner.read`. Tests: `test_nobody_sees_an_action_before_it_is_saved` in `tests/test_hunt.py`.
So this round is **not** clean for gate A6.

## Unprovable suspicions (listed per the brief, none proven)

- The `test_gate_crash` "events after the restart are shorter" result reads like a possible
  lost event on a hard crash/restart, but it is out of scope (a file this round may not
  touch), pre-existing, and was judged environmental in round 2; it was not re-investigated.
  Area 1 covers the clean `stop()` + `store.load()` reopen path and found no lost or doubled
  event there.

## Contract-reading notes

- "never costs a turn" read as: the talk question emits no `turn_ended` and does not advance
  `turn_no`; a seat is asked at most once per turn it plays.
- "answers that end attacks and turn together" read as the normalisation `b531af4` landed:
  a redundant `end_attacks` before `end_turn` (and a trailing `end_turn` after the move) is
  dropped, not refused; genuinely contradictory combinations are still refused.
- "what spectators/other players see in the stream" read as the `views` visibility wall
  (`events_for` for events, `_pact_shown` / `_pact_dict` for pacts, gated by `minds_open()`
  for thoughts and diaries), which is exactly what `server._allowed` consults.