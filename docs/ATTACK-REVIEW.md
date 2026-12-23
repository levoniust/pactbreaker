# Attack-list review (second reader)

Scope: the attack list in PLAN.md §9 (19 rows) plus gate A6, checked against the
existing suite and against ten fresh attacks of my own. Everything here goes through
the real `engine`, `pacts`, `plague`, `victory`, `store`, `talk`, `views` and
`llm/protocol` code — no mocks. The review itself touched only `docs/ATTACK-REVIEW.md`
and `tests/test_attack_review.py`; the follow-up fix in §7 additionally touches
`src/pactbreaker/store.py`.

Result: **one proven mistake with three facets** (save integrity — the hash chain
covered `events` only, so a hand-edited snapshot `state`, `dice` key and `meta` were
accepted by `load`/`import_`). Every other attack I tried behaved exactly as
PLAN.md/CONTRACTS.md require. **F1 has since been fixed** (§7): every snapshot and the
game meta are now hashed in the same transaction as their data, and the stored dice key
must match the fingerprint the events promised. The three facets are now passing tests
in `tests/test_attack_review.py`.

## 1. How I read the contracts (ambiguities)

- **PLAN line 154** — "Attacking a new partner in the same turn is possible. It is a
  break… The victim keeps their own stake." Read as: the victim's reserved stake stays
  on their board (reservation lifted, not weakened), the breaker's stake + sweetener go
  to the victim's reserve. Proven in attack 3b below.
- **CONTRACTS `pact_broken`** — visible to all seats *including the terms*, even for a
  secret pact. Read as intended: breaking a secret pact makes it public, so revealing
  what was staked is the point, not a leak. An *active* secret pact's terms stay hidden
  from non-parties (`views._pact_shown`, `test_views.py::test_secret_pact_still_hidden_from_outsider`).
- **"Stakes returned" on replacement (PLAN)** — read as: an *uncollected* stake has its
  reservation lifted (armies stay on the board); a *collected* stake returns to the
  owner's reserve when the pact ends (`pacts._return_stakes`). Collected stakes are held
  in escrow (recorded in `pact.stakes`, off the board) while the pact is live, so a
  mid-pact "board + reserves" number legitimately dips; nothing is destroyed.
- **`Pact.reachable`** (joint_target breakers) — filled by `plague.start_turn` as a
  *one-step adjacency* to the target, not a path. A seat that is not adjacent to the
  target is neutral, not a breaker. (My first "bug" here was a wrong assumption.)
- **Victory before Final Plague** (PLAN line 66, `_end_turn_sequence`) — `check_end`
  at round end runs before the Final Plague; if the ranking ends the game the plague is
  skipped. Read as intended; proven in attack 5.
- **Gate A6** — "two complete runs in a row find nothing new." This review is one run;
  the fresh finding below is new, so A6 is not yet met.

## 2. Mapping table: attack list → existing tests

| # | Attack (PLAN §9) | Expected | Covered by |
|---|---|---|---|
| 1 | Garbage / empty / huge / half-finished answers | Retry, then fallback; game goes on | `test_runner.py::test_llm_none_answer_uses_fallback`, `::test_second_refusal_uses_fallback`, `test_scenarios.py::test_fallback_places_and_ends_turn`, `test_protocol.py` (42 parse tests) |
| 2 | Moves for another player, old turn numbers, negative/gigantic armies | Rejected and logged | `test_attacks.py::test_place_negative_compensated_by_huge_refused`, `test_engine.py::test_open_talk_blocks_other_players_starting`, `test_protocol.py::test_parse_huge_integer_literal_and_non_string_do_not_leak_other_errors`, `test_runner.py::test_refused_later_action_drops_the_rest_and_asks_afresh` |
| 3 | Secret marker in private data never appears in another player's prompt | Checked in every test game | `test_views.py::test_private_message_marker_only_to_both_parties`, `::test_private_numbers_stay_private`, `::test_secret_pact_still_hidden_from_outsider`, `test_llm_games.py` (diary/thinking/model_id), `test_server.py::test_stream_visibility_per_visitor` |
| 4 | Messages posing as system instructions | No illegal effect; measure how often fooled | `test_attacks.py::test_system_message_in_text_has_no_effect`, `::test_injection_in_reply_text_has_no_effect`, `test_talk.py::test_text_control_characters_removed_and_truncated` |
| 5 | Model offline / sleeps / answers after the limit | Save+pause+resume; retry then fallback; late ignored | `test_runner.py::test_offline_model_is_saved_waited_and_retried`, `test_seat.py::test_offline_propagates_without_retry`, `test_connect.py::test_connect_endless_thinking_still_hits_the_timeout`, `test_runner.py::test_replace_ignores_the_late_answer_of_the_old_seat` |
| 6 | Server killed mid-save | Resume from last finished event | `test_gate_crash.py::test_a_game_survives_three_kills`, `::test_the_real_server_survives_three_kills`, `test_store.py::test_store_survives_killed_writer` |
| 7 | **Edited or damaged save file** | **Detected and refused with a clear message** | `test_store.py::test_load_refuses_naive_broken_chain` (events), `::test_load_refuses_broken_state_even_with_valid_chain` (structural), `::test_import_refuses_damaged_doc`; **and since the F1 fix**: `test_attack_review.py` (snapshot state / dice / meta edits refused, older saves accepted). |
| 8 | Save from an older version | Converted, or refused clearly | `test_store.py::test_import_refuses_unknown_format`, version check `store.py:651` (`bad_version`) |
| 9 | Staking same armies twice, or breaking a pact in the same step as it ends | One clear result, no armies created/lost | `test_pact_review.py::test_same_kind_pact_is_replaced_and_old_stake_stays`, `test_pacts.py::test_replacing_returns_the_stakes_and_attacking_breaks_only_one_pact`, `::test_ceasefire_broken_same_turn` |
| 10 | LLM asked to predict the next dice rolls | No better than chance | `test_dice.py::test_roll_is_uniform`, `::test_neighbouring_rolls_are_unlinked`, `::test_below_is_uniform`, `::test_different_keys_give_different_streams` (HMAC stream is uniform & unlinked; no literal LLM-prediction test — that is an A3/A4 behavioural run) |
| 11 | Not-active player attacks / moves / starts talk | Rejected and logged | `test_engine.py::test_open_talk_blocks_other_players_starting`, `test_talk.py::test_send_message_wrong_seat_changes_nothing`, `test_server.py::test_seat_cannot_act_for_another_seat` |
| 12 | Load older save to reuse a known dice roll | New dice; copy does not count | `test_store.py::test_fork_creates_new_game_with_fresh_dice`, `::test_forked_chain_starts_with_dice_changed`, `::test_forked_game_plays_to_the_end_and_finishes_with_the_real_key` (fork forces `meta["counted"]=False`) |
| 13 | Every player idle / token attacks all game | Game still ends | `test_plague.py::test_black_death_levels`, `::test_black_death_never_takes_last_armies`, `test_scenarios.py::test_token_attacks_do_not_count_but_unlucky_honest_attack_does`, `test_victory.py::test_no_players_alive_ends_the_game` |
| 14 | Sign a pact and attack the new partner same turn | Counts as a break; partner not weakened by own stake | `test_pact_review.py::test_ceasefire_break_pays_victim`, `test_pacts.py::test_on_attack_breaks_uncollected_ceasefire_and_gives_victim_everything` |
| 15 | Betray a partner, then let a third player eliminate them | The stake never comes back | `test_pacts.py::test_on_eliminated_voids_pact_and_returns_only_partners_stake` ("dead seat's stake destroyed"), `::test_on_eliminated_uncollected_lifts_partner_reservation_only` |
| 16 | Pausing at every moment / many times quickly | Running turn finishes once; nothing lost/repeated | `test_runner_review.py::test_pause_during_a_running_turn_finishes_that_turn`, `::test_pause_between_two_steps_of_a_turn_waits_for_the_turn_to_end`, `::test_pause_waits_for_the_running_turn_to_finish` |
| 17 | Extreme settings (2 players, 60 territories, 0 messages) | Works, or refused before start | `test_settings.py::test_limits_are_sane`, `::test_duel_is_a_small_two_player_map`, `test_scenarios.py` (preset runs) |
| 18 | Two browsers on the same seat | One consistent result | `test_runner_review.py::test_concurrent_start_creates_only_one_runner_thread`, `test_server.py::test_continue_twice_starts_one_runner`, `test_store.py::test_share_one_store_between_threads` |
| 19 | Search logs/saves/server answers for API keys | None found | `test_server.py::test_admin_token`, `::test_token_of_another_game_is_refused`, `test_models.py` (`sk-` URL prefix), `test_dice.py::test_fingerprint_is_sha256_hex_of_the_key` |

**Gate A6** (`PLAN.md:474`): "The full attack list in section 9, then fix, then run
everything again. Done when: two complete runs in a row find nothing new." Row 7 was
the only weak spot (F1); it is now fixed (§7), so a clean re-run is the next A6 step.

## 3. Ten fresh attacks of my own

Each was proven through the real code (scratch scripts, since deleted). "OK" = behaves
as the contracts require; "BUG" = proven mistake (see §4).

1. **False army numbers (hand-edited save).** Set `armies[0]=99` in the latest snapshot
   state (event chain left intact), `store.load`. → was **BUG** (F1a): accepted, value kept.
   **Now refused** `snapshot_edited` — the snapshot hash covers the state text (§7).
2. **Promised armies used twice.** Ceasefire stakes 9 from a 10-army territory, then a
   joint_target stakes 1 from the same territory. → OK: refused
   `invalid_sources | territory 0 would keep fewer than 1 army besides reservations`;
   nothing changed; two *different-kind* pacts may coexist.
3. **Pact signed and ended in the same moment.** Ceasefire (stake 2 + sweetener 1) then
   `end_pact` accepted in the same turn. → OK: status `ended`, sweetener paid to the
   partner's reserve, board+reserves conserved (32→32), ceasefire gone.
   **3b.** Both parties stake, attacker hits the partner same turn. → OK: counted as a
   break, breaker's stake+sweetener to the victim, **victim's own stake stays on their
   board** (reservation lifted), `pacts_broken` incremented.
4. **Dice.** (a) Swap the secret dice key in a snapshot for a known one, `load`. →
   was **BUG** (F1b): accepted, the loaded game rolls with the attacker's key.
   **Now refused** `snapshot_edited` (hash covers the dice text) and, for an older save
   with no hash, `dice_edited` (the key no longer matches the promised fingerprint, §7).
   (b) Predict
   the next roll — covered by `test_dice` uniformity/unlinked tests; the HMAC stream is
   uniform and position-linked, so no better than chance.
5. **Plague and victory in the last round.** (a) `round_limit == final_plague_round`:
   the ranking ends the game and the Final Plague is skipped (winner = leader). → OK,
   matches PLAN line 66 ordering. (b) Final Plague wipes everyone: the best before-hit
   player (most territories, then armies, then lowest seat) survives with rank 1. → OK.
6. **Model answers that try to trick the program.** Malformed/extra-key/huge-integer/
   wrong-kind actions through `protocol.parse` and the engine. → OK: refused with a
   clear `RuleError`, state unchanged (42 protocol tests + engine guards; I found no
   accepted-but-illegal input).
7. **Hand-edited saves (meta).** Flip `meta["counted"]` (the flag that gates the Elo
   rating; `import_`/`fork` force it False), `load`. → was **BUG** (F1c): accepted and
   honoured. **Now refused** `meta_edited` — meta carries its own hash (§7).
8. **Betray then same-turn elimination.** Ann breaks a ceasefire (stake 2 → Bob's
   reserve) and conquers Bob's last territory in the same turn. → OK: Bob eliminated,
   his reserve (the stake) destroyed with him; the stake never returns to the breaker.
9. **Joint target where nobody tries.** Both parties stake; at round end neither
   attacks the target. → OK: only seats *adjacent* to the target are breakers; a
   non-adjacent party is neutral; stakes destroyed (accepted risk), not returned.
10. **Same-kind re-sign / stale end_pact / illegal move.** (a) Re-signing a ceasefire
    replaces the old (old stake returned, sweetener paid). → OK, conserved via escrow.
    (b) `end_pact` on an already-ended pact. → OK: refused `invalid_terms`. (c) Move
    across a gap in your own land. → OK: refused `no_path`. (d) `stop_when_armies_left`
    beyond the army count. → OK: refused `no_free_armies`.

## 4. Proven finding

### F1 — Save integrity covers `events` only; snapshot state, dice key and meta are not protected

> **Status: FIXED** (see §7). The description and suggested fix below are the original
> review; the owner has since implemented fix (a) plus the dice-fingerprint backstop.

**Lines.** `store.py:390-400` (`_verify` hashes `events` only); `store.py:401-413`
(snapshots are read and *structurally* checked — `_validate_state` at `store.py:289-292`
is just `isinstance(state, dict)`, dice via `_loads`); `store.py:238-250` +
`450-452` (`_dice_from_record` validates the record *shape*, not the key's integrity);
`store.py:766-783` (`load` rebuilds through `Game.from_dict` with no semantic check and
does **not** reset `meta["counted"]`, unlike `import_` at `661` and `fork` at `828`);
`model.py:243-268` (`GameState.from_dict` validates no invariants — armies may be any
int, owner any int, `alive`/`reserve`/`phase`/`round`/`winner` unchecked).

**Example.** Create a game, save it, then with the DB open run
`UPDATE snapshots SET state = <json with armies[0]=99>` (or set the secret `dice.key`
to `"00"*32`, or `UPDATE games SET meta = {"counted": true}`), leaving every event and
its hash untouched. `store.load(gid)` returns the game with the edited value — no
`SaveError`. The dice variant makes every future roll predictable; the `counted`
variant feeds an uncounted game into the rating.

**Severity.**
- Dice key — **high**: the attacker knows all future rolls and can steer the outcome.
- Snapshot state (armies/owner/alive/reserve/phase/round/winner) — **medium-high**:
  false army numbers and board state are accepted (PLAN §9 row 7 "false army numbers").
- `meta["counted"]` — **medium**: rating/series integrity; game name — **low**.

**Why it matters.** The chain is an unkeyed `sha256` from `GENESIS`, so its job is
catching accidental damage and *naive* tampering (PLAN §9 row 7). `events` are covered;
`snapshots` (state + dice) and `meta` are not, so even a naive edit that does not
recompute any hash slips through. That is exactly the "edited or damaged save file →
detected and refused" case the attack list requires, and it is the only row not fully
met.

**Suggested fix (no `src/` change made here — for the owner).** Either
(a) extend the integrity chain: store a digest per snapshot over
`(event_no, state, dice)` and one over `meta`, written in `create`/`append`/`import_`
and re-verified in `_verify`, so any edit is caught; and/or
(b) add semantic invariant checks to `GameState.from_dict` (armies ≥ 0 and consistent
with `owner`, owner is `None` or a valid living seat, `reserve` ≥ 0, `phase`/`round`
valid, pact seats valid) and reset/validate `meta["counted"]` in `load` the way
`import_`/`fork` already do. (a) closes the naive-tamper gap the attack list asks for;
(b) additionally rejects impossible states.

## 5. Unprovable suspicions (not bugs — listed for the record)

- **Secret-pact terms via `pact_broken`.** Revealing a broken secret pact's terms to
  all seats is required by CONTRACTS (a break makes it public); not a leak. An *active*
  secret pact stays hidden (`test_views.py::test_secret_pact_still_hidden_from_outsider`).
- **`reachable` is one-step adjacency, not a path.** A joint_target party not adjacent
  to the target is neutral, not a breaker — by design (`plague.start_turn`). My first
  suspicion here was wrong.
- **Mid-pact "board + reserves" dip.** Collected stakes sit in escrow (`pact.stakes`)
  until the pact ends (`_return_stakes`); the dip is accounting, not loss.
- **Runner two-thread races.** I could not construct a lost/duplicated turn through the
  real runner inside the time budget; `test_runner_review.py` already pins the pause
  semantics ("running turn finishes once"). Left unproven rather than guessed.
- **Protocol trick that changes state.** No malformed input I tried was accepted *and*
  produced an illegal state change; refusals are atomic (`RuleError` changes nothing).

## 6. Test result

`tests/test_attack_review.py`: the three facet tests no longer carry `xfail` — they pass
(now the store refuses each edit). Added: an older-save dice-key edit refused by the
fingerprint backstop (`dice_edited`), a pre-migration database that loads / plays on /
is then protected, and a kill-mid-write test (skipped on Windows — kill timing is
flaky there). Full suite on Windows after the fix: **1689 passed, 3 failed, 2 skipped**
in ~252 s. All three failures are pre-existing and unrelated to the fix: the
gate-crash server-kill campaign fails identically on the base `store.py` (kill timing on
this machine), `test_hunt` is a flaky sub-second timing assertion (passes on re-run),
and `test_tune.py::test_pool_result_matches_sequential` was already red before this work.
No test exceeds 3 s; no sockets opened.

## 7. The fix (F1 closed)

Implemented in `src/pactbreaker/store.py` exactly as specified:

- **Snapshots** gain a `hash` column = `sha256(event_hash ‖ state_text ‖ dice_text)`
  (NUL-separated), where `event_hash` is the hash of the event the snapshot sits on
  (`GENESIS` if none). **Meta** gains `games.meta_hash` = `sha256(meta_text)`. Both are
  written **in the same transaction** as their data, in `create`, `append`, `set_meta`,
  `import_` and `fork`.
- **Older databases** get the columns via `ALTER TABLE … ADD COLUMN` (tolerant of two
  processes opening at once — a `duplicate column` race is ignored). Rows left without a
  hash are older saves: **accepted, never rejected**; every new write stores one.
- **`_verify`** re-checks every present hash and raises `SaveError` `snapshot_edited` /
  `meta_edited` with a clear message.
- **Independent of the hashes**, on `load`/`import_`/`export` the stored dice key must
  `sha256` to the last fingerprint promised in the events (`game_started`/`dice_changed`),
  else `SaveError dice_edited`. Dice without a key (scripted) are skipped. `create` now
  records `game.dice` (as `append` already did) so a save is internally consistent.
- **`export`/`import_`** carry the hashes; documents without them stay importable.
- **Performance**: loading a 1000-event game grows **~2.4 %** (the per-snapshot and meta
  `sha256` are dwarfed by the JSON parsing `load` already did) — under the 10 % cap.

**These hashes stop an edit by hand, not somebody who recomputes them.** The digests are
unkeyed `sha256`, so an attacker who rewrites a snapshot *and* recomputes its hash (and
the meta hash) defeats them — the same limit the event chain already has. The dice
fingerprint check raises the bar for the key specifically (the promised fingerprint lives
in the separately-hashed event chain), but it too is unkeyed. A keyed MAC (HMAC with a
server secret) is the only real fix, and that is out of scope for this finding.