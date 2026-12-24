# Attack review 13 — the second reader, back end

Round 13 of the *Pactbreaker* attack reviews. I am the second reader on the back end. This
document is the written half of `tests/test_attack_review_13.py`; every claim below is pinned by a
test in that file unless it is explicitly listed as unprovable.

**Method.** I read `docs/PLAN.md` §2–3, all of `docs/CONTRACTS.md` and `src/pactbreaker/model.py`
first, then the engine, pacts, victory, plague, elo, odds, talk, worldmap, settings, dice and the
test helpers. I read only the headings and findings of `docs/ATTACK-REVIEW-11.md` and
`docs/ATTACK-REVIEW-12.md` and repeat nothing they settled. I changed nothing in `src/`. I never
started an endless game: every test drives the real `Game`/`Runner` to a known end state, and the
whole file runs in under two seconds. `black_death=False` in every test so idleness cannot knock a
seat out mid-sequence; the Final Plague tests turn it on deliberately.

**Result.** 23 tests, all passing, slowest 1.18 s (the 20 000-battle odds check). No mistake in
`src/` was proven, so there is no `xfail` — see "Proven mistakes" below. The deep-versus-shallow
premise in the brief does not hold as stated; the numbers are in §4 and that is a finding against
the premise, not against the code.

---

## 1. The last commit (`3fdd08b`) — pause, the live stream, names

The commit touches `runner.py` (pause ack, submit guard, the pause condition in the loop) and
`server.py` (`_hide_who_plays` at open/replace, `hub.publish` on host pause/resume, the `_stream`
recompute). These were the round‑12 findings; they are fixed on main and I did not re-report them.
What follows is what the probes show about the behaviour they produce.

Two engine facts shape these tests (both intended, both pinned):

* `Game.act` deep-copies the state (`_run_atomic`), so a `Pact` reference goes stale — re-fetch by
  id with `pacts.find`. Player objects are not shared — read them off `game.state` after the act.
* a player's **reserve is spent into `due` at the start of their next turn** (`engine.py`
  `_start_turn`, `player.reserve = 0`), so a reserve credit is only observable while that seat's
  turn has not begun yet. Several tests read a reserve exactly in that window.

| probe | test | what it pins |
|---|---|---|
| pause before anything has begun, also with an open question | `test_pause_before_anything_holds_at_once_even_with_an_open_question` | `pause(True)` before `start()` acks at once; an open answer waits behind the pause; a submit is refused with `RuleError.code == "paused"`; resume lets the game go on. |
| quick pause / resume / pause | `test_quick_pause_resume_pause_keeps_one_consistent_state` | the runner is never "waiting" between two pauses that asked to hold; the two paused states agree. |
| stop while paused, then continue | `test_stop_while_paused_and_continue` | a paused runner refuses submits with `code == "stopped"`; a new runner takes the last state and reaches "waiting". |
| two hosts at once | `test_two_hosts_pause_and_resume_at_once` | 20+20 concurrent `pause` flips cannot hang the runner or leave it paused with no way out; resume always brings it back. |
| pause mid-offer | `test_pause_mid_offer_the_reply_finishes_then_the_game_pauses` | the open answer is still processed (the runner works the wait it is in), then the pause holds. |
| pause mid-turn | `test_pause_mid_turn_lets_the_running_turn_finish_then_holds` | the complement: a running turn's actions are **not** refused (`pause_ack` is only set between turns); the turn finishes, then the pause holds at the boundary. |
| restart in every state | `test_restart_in_each_state_keeps_the_game_consistent` | fresh, paused and mid-offer states all survive a stop + new runner with the board, turn number and open talk intact. |

No hang, no permanent pause, no "runs although it says paused", and no state leak was found at the
runner level. The live-stream recompute and the name hiding are server-level and are listed as
unprovable suspicions (§6) because exercising them end-to-end needs a second client and a hub.

---

## 2. Pacts end to end

All four kinds (ceasefire, shared_border, joint_target, end_pact), stakes, sweeteners and secret
ones, driven through the real engine. Every army is counted before and after; the kept/broken
counters are checked on the right seat.

| scenario | test | what it pins |
|---|---|---|
| signing, collecting, time running out | `test_ceasefire_sign_collect_and_time_out` | collect takes each party's stake off the board at the signer's turn end and puts the partner's sweetener in the reserve; `last_round = signed + rounds`, so a 2-round pact signed in round 1 ends by time at the end of round 3 with both kept. |
| breaking by attack | `test_ceasefire_break_by_attack_moves_both_stakes_to_the_victim` | attacking a partner breaks the pact before the first roll; the **collected** stakes of both parties go to the **victim's** reserve; the breaker, not the victim, is marked broken. |
| breaking by shared-border violation | `test_shared_border_violation_breaks_at_turn_end` | a border territory over `max_armies` breaks the pact at the violator's turn end; the uncollected stake leaves the board; the violator is marked broken. |
| joint target, target killed | `test_joint_target_kill_settles_keeps_the_who_tried` | the party that tried is kept; the other's collected stake returns (it was never reachable). |
| joint target, deadline | `test_joint_target_deadline_breaks_the_reachable_who_did_not_try` | at the deadline a reachable party that did not try is marked broken; the partner (not reachable) is not blamed. |
| knocked out mid-turn + last two | `test_knockout_by_attack_breaks_the_partner_pact_and_last_two_ends_the_rest` | attacking the partner breaks the collected pact first (why=`attack`, victim paid); with two players left the other pact ends `last_two` with no kept credit. |
| knocked out by the Black Death | `test_black_death_elimination_voids_the_pact` | the Final Plague empties the board; no party is marked kept or broken. |
| staked land conquered by an enemy | `test_staked_land_conquered_by_an_enemy` | an enemy (no party) conquering the staked land does **not** break the pact; it stays active, nobody kept or broken. |
| secret visibility + contradiction | `test_secret_pact_visibility_and_contradiction_warning` | a secret `pact_signed` is visible only to the two parties; signing against a party you already have a pact with raises `pact_conflict` for that party. |

---

## 3. Game end in all three win modes, 2–6 seats

| scenario | test | what it pins |
|---|---|---|
| everyone dies in the same Final Plague | `test_final_plague_kills_everyone_the_best_wins` | with a loss above every seat's armies the best (most territories before the hit) wins and stays on the board at rank 1, the rest are eliminated below. |
| knock-out by attack and by plague in one round | `test_attack_and_plague_knockouts_in_one_round_ranking` | one seat is knocked out by attack mid-turn, the others by the end-of-round plague; the best survives and wins, every seat is ranked. |
| round limit in the same turn as a conquest | `test_round_limit_reached_in_the_same_turn_as_a_conquest` | the conquest alone does not end a round-limit game; the round end decides it and the conqueror (highest score) wins, reason `round_limit`. |
| ties, extra rounds, turn order | `test_tie_breaks_armies_then_extra_rounds_then_turn_order` | at the limit a score tie breaks on most armies; still tied, the game plays on for at most `EXTRA_ROUNDS` (10) more rounds; still tied after all of them, who comes last in the turn order wins. |
| ratings, counted games only | `test_only_counted_games_reach_the_scoreboard_and_ratings` | the scoreboard records a finished game exactly once and only when it counts; an uncounted (replaced) game is listed but moves no rating or counter. |

`victory.eliminate_many` ranks the dead best-first by pre-plague (territories, armies, seat); if all
die, the best stays alive at rank 1. `check_end` decides `last_standing` immediately on one survivor
and `domination`/`round_limit` only at `round_end=True`. These are the pins above.

---

## 4. Odds and calculated facts, checked against 20 000 rolled battles

`test_odds_match_twenty_thousand_battles_small_and_large` re-fights every case 20 000 times with the
engine's own battle rule (sort both dice descending, compare pairwise, defender wins ties, stop on
capture / attacker depleted / `max_loss`) and compares with `odds.capture_chance` and
`odds.expected_losses`. Tolerance 0.02 on the capture proportion (~5σ of a 20 000-sample proportion)
and 0.3 on expected losses. Every case agrees.

| attack (a vs d) | `capture_chance` | `expected_losses` (att / def) |
|---|---|---|
| 5 vs 3 | 0.7694 | 2.179 / 2.537 |
| 5 vs 10 | 0.1183 | 4.678 / 4.576 |
| 10 vs 10 | 0.5676 | 7.308 / 8.237 |
| 20 vs 10 | 0.9747 | 8.283 / 9.930 |
| 30 vs 10 | 0.9995 | 8.313 / 9.999 |
| 30 vs 20 | 0.9529 | 16.748 / 19.820 |

Stop numbers (`max_loss`) behave monotonically and match: for 5 vs 3 the capture chance is 0.2452 /
0.4534 / 0.7694 at `max_loss` 1 / 2 / 5; for 30 vs 20 it is 0.0001 / 0.0003 / 0.0085. `expected_losses`
returns a **tuple** `(attacker, defender)` — a test that unpacks it as a scalar is wrong, not the code.

### The deep-versus-shallow premise does not hold as stated

`test_deep_attacks_vs_shallow_the_numbers` pins the arithmetic. With the same 60-army budget against
three 10-army territories:

* **few deep** — two 30-vs-10 attacks: expected captures `2 × 0.9995 = 1.999`, expected losses
  `2 × 8.313 = 16.625`, i.e. **8.32 armies lost per capture**.
* **many shallow** — six 10-vs-10 attacks: expected captures `6 × 0.5676 = 3.406`, expected losses
  `6 × 7.308 = 43.847`, i.e. **12.88 armies lost per capture**.

So shallow buys **more raw captures** (3.41 vs 2.00) but loses **far more per capture** (12.88 vs
8.32). `capture_chance` is **concave** in depth — the marginal gain per army falls (5→10 adds 0.4493,
10→20 adds only 0.4071) — so a deep attack is near-certain and loss-efficient, while spreading the
same budget shallow is a coin toss that wastes armies. "Few deep attacks" is the right choice for
**reliable, cheap-per-capture** conquest; it is the wrong choice if the only goal is raw territory
count. The brief's phrasing ("prefer few deep attacks over many shallow ones") is true for the
loss-efficiency metric and false for the raw-capture metric; the odds module itself is correct.

---

## 5. Proven mistakes

**None.** Every probe in §1–§4 confirmed the behaviour the code and contracts specify, so there is
no `pytest.mark.xfail(strict=True)` in this file. The one discrepancy found is the deep-versus-shallow
**premise** in §4, which is a framing issue in the brief, not a defect in `src/` — `odds.py` matches
20 000 rolled battles at every stop number.

---

## 6. Unprovable suspicions (not exercised end-to-end here)

These are present in the `3fdd08b` diff and look correct on reading, but exercising them needs a
second client, a hub and a store that a single-process runner test cannot reach. They are **not**
re-reported as round‑12 findings (those are fixed on main); they are simply not re-proven here.

* `_stream` recompute (server.py ~2308): a queued `status` is replaced by `record.status()` "of now"
  so an old "waiting" cannot undo a pause on the page. Needs two subscribers and a hub to observe.
* `_hide_who_plays` at `_open_saved` / reopen / `_replace_locked`: a replaced or reopened seat's name
  is plained so it cannot tell who plays. Needs the model book and a real replace/reopen round-trip.
* `hub.publish("status", ...)` on host pause/resume: "everybody at the table hears it". Needs a hub.
* Server-level restart persistence (save to store, reopen paused): the runner-level restart in §1
  shows the state survives a new runner, but a full process restart + reopen is a store round-trip.

---

## 7. Test result

`tests/test_attack_review_13.py`: **23 passed**, 1.69 s total, slowest single test 1.18 s (the odds
simulation). No test exceeds 3 s. The pre-existing suite has three failures unrelated to this work
(`test_restart` ×2 and `test_speech_find` ×1 — a 502 model-book error and token/restart plumbing);
`git status` shows the only change in the tree is this new test file.