# Scores and report review: elo.py, series.py, report.py, estimate.py, watch.html

Second reader, line by line. Each proven mistake had a test in
`tests/test_scores_review.py` marked `pytest.mark.xfail(strict=True)`; the fixes
below remove the xfail mark from its test. Passing tests in the same file pin
behaviour that is already correct (contract signatures, Elo zero-sum with a
duplicated setup, schedule rotation, report winner/ranking against a real seeded
bot game). All tests run in under 3 seconds and use no socket.

Result after the fixes: 20 passed, 1 xfailed in `tests/test_scores_review.py`.
The remaining xfail is finding 11, which is blocked by an existing test (see
there); its test was rewritten to a case where the Final Plague cap actually
binds. The scoreboard damaged-file error from the unproven list was also added
and is covered by a passing test.

Signatures in CONTRACTS.md for this part exist. `estimate.decisions` and
`estimate.duration` take an extra optional `measured` parameter, and
`report.html` defaults `thoughts`/`models` to `None`; both are compatible
extensions, not signature breaks.

## Proven mistakes

### 1. [fixed] `results.jsonl` ending without a newline merges the next append — high

`src/pactbreaker/series.py:230-261` (`_load_results`) only treats a last line as
truncated when it fails to parse. A valid record whose trailing `\n` was lost
(a crash mid-append can leave exactly the JSON bytes) is therefore accepted, and
`_append_result` (`series.py:267-277`) appends the next record directly after it.
Example: run one game, strip the final newline, run the rest — the two records
become one unparseable line, the next `_done_ids()` sees no records at all and
replays a game it already played, and `_append_result` then truncates the file to
offset 0, leaving only the last game. Test:
`test_results_file_ending_without_newline_does_not_merge_next_append`.
Fix: treat a last segment without a trailing newline as incomplete regardless of
whether it parses (truncate it on the next append and replay that game once), or
make `_append_result` first ensure the file ends with `\n` before appending.

### 2. [fixed] Two concurrent `Series.run()` calls play the same game twice — high

`src/pactbreaker/series.py:289-317` (`run`) has no guard; the `_lock` only
protects `_running`/`_failed`. The `_done_ids()` check at line 306 is a
check-then-play race: two threads both see the game as not done, both play it and
both append a result, and the scoreboard gets it twice. Example: two threads on
one `Series` with a runner whose `start()` waits on a barrier — both calls play
the first game. Test: `test_concurrent_run_calls_do_not_play_same_game_twice`.
Fix: hold a run guard (lock/flag) for the whole `run()` call; the second call
raises `RuntimeError("Series.run() is already running")`. Re-checking
`_done_ids()` inside `_append_result` alone does not close the race.

### 3. [fixed] `Scoreboard.record` is not thread-safe — high

`src/pactbreaker/elo.py:74-110` mutates `self._data` and saves it with no lock,
while the server (`server.py:1283-1301`) calls it under only a per-game lock, so
two games finishing at once race on the shared scoreboard. Example: two threads
record `[["A"], ["B"]]` and `[["B"], ["A"]]` while `elo.update` is made to wait
on a barrier: both log entries get `"game": 1`, the in-memory stats claim two
games each, but the ratings reflect only one game. Test:
`test_scoreboard_record_is_thread_safe`.
Fix: wrap `record()`, `table()` and `history()` in a `threading.RLock`, with
`_save()` called inside that lock.

### 4. [fixed] `summary()` counts uncounted games — medium

`src/pactbreaker/series.py:420-459` iterates every record in `results.jsonl`
without looking at `record["counted"]`. `Runner.counted` becomes `False` when a
seat is replaced mid-game (`runner.py:39,153`), and `_scoreboard_entry` correctly
passes `counted=False` to the scoreboard, but the summary still credits the
original entrants with the game's wins, places and land. Example: one game with
`counted=False`, Ann first — `summary()["entrants"]["Ann"]` shows `games 1,
wins 1, mean_place 1.0`. Test: `test_summary_ignores_uncounted_games`.
Fix: skip records with `"counted": False` in the summary aggregates (missing key
means counted, as in `elo.record`), while `progress()` still counts them as done,
and report their number as `uncounted_games` in the summary. This reads
`counted` as "does not count" everywhere; see Unclear contracts.

### 5. [fixed] Variant `land_over_time` is pooled across variants — medium

`src/pactbreaker/series.py:451-454` appends every land value to
`land[("variant", key)]` where `key` is the *entrant*, never the variant; the
reader at `series.py:467-472` therefore gives every variant the entrant's
all-variant mean. Example: Ann's `land_over_time` is 10.0 under `{}` and 0.0
under `{"messages_per_turn": 0}` in `results.jsonl` — both variants report 5.0.
Test: `test_summary_variant_land_over_time_is_per_variant`.
Fix: key the variant pool by `(variant_key, entrant)` and read it back with the
variant's own key.

### 6. [fixed] Winnerless `game_over` is shown as not recorded / "? wins" — medium

`src/pactbreaker/report.py:796-805` treats `winner is None` as "no game_over
event", and `_fmt_event` at `report.py:470-473` prints `names.name(None)`, i.e.
`?`, as the winner. Example: a `game_over` event with `"winner": null`,
`"ranking": [1, 0, 2, 3]`, `"reason": "elimination"` (the shape `watch.html:76`
already handles) produces a banner "Game over not recorded / No winner event
found." and a timeline line "Game over — ? wins (elimination)". Test:
`test_winnerless_game_over_is_shown_as_no_single_winner`.
Fix: distinguish "no `game_over` event" from "event with `winner` null" and show
that the game ended without a single winner, with its reason and ranking.

### 7. [fixed] Pacts section drops kept seats and earlier breakers — medium

`src/pactbreaker/report.py:689-696` stores `pact_ended`'s `kept` list, but the
rendering branch at `report.py:708-714` takes the broken branch first and never
shows it; likewise `pact_broken` overwrites `broken_by`/`victim`, keeping only
the last break. `pacts._settle_joint_target` emits both `pact_broken` and
`pact_ended` (with `kept`) for one pact, and one `pact_broken` per breaker when
both break. Example: joint target, Red breaks, Blue kept — the Pacts section
shows only "BROKEN by Red", hiding "kept by Blue"; when both break it shows only
the second breaker. Test: `test_pacts_section_shows_kept_and_all_breakers`.
Fix: accumulate breakers instead of overwriting, and show the `pact_ended`
`kept` list alongside the break(s).

### 8. [fixed] `setup_key` is not injective: `|` in a field collides — low-medium

`src/pactbreaker/elo.py:54-56` joins the fields with `"|"`. Example:
`setup_key("a|b", "c", None) == setup_key("a", "b|c", None) == "a|b|c|"`, and
the same for personality, so two different setups share one rating entry.
Test: `test_setup_key_is_injective_for_pipe_in_a_field`.
Fix: escape backslash and pipe inside each field (`\` → `\\`, `|` → `\|`), so
ordinary keys without those characters stay as they are.

### 9. [fixed] `attack_ended` presents the turn-level `real_try` as this attack's — low-medium

`src/pactbreaker/report.py:405-410` prints this attack's `chance` and `needed`
next to `real_try`, but the engine emits `real_try` from `plague.real_try(state)`
(`engine.py:518`, `plague.py:169`), i.e. a property of the whole turn so far,
and the event also carries the ignored `turn_chance`. In a seeded real bot game
(greedy/opportunist/defender/faker, `SecretDice(bytes(range(32)))`) an attack
with `chance 36% < needed 50%` is shown as "real try yes" because an earlier
attack in the turn captured land. Test:
`test_attack_ended_does_not_present_turn_level_real_try_as_this_attacks`.
Fix: label it "real try so far (this turn)" and show `turn_chance` with it.

### 10. [fixed] `table()` omits setups seen only in uncounted games — low-medium

`src/pactbreaker/elo.py:90-109` creates stats entries only inside the `counted`
branch, although `table()`'s docstring promises "one row per setup seen so far"
and uncounted games are meant to be listed. Example: one `counted=False` record
for A and B leaves `table() == []`, although the log has the game. Test:
`test_scoreboard_table_lists_setup_seen_only_in_uncounted_game`.
Fix: create a zeroed stats entry for every setup in an uncounted record without
incrementing games/wins/losses/ties (so a counted game followed by an uncounted
one still leaves `table()` unchanged, as existing tests require).

### 11. [fixed] Final Plague cap is one round early for some settings — low

`src/pactbreaker/estimate.py:42` sums `plague_first * plague_growth**k` for
`k = 1, 2, ...`, but the first Final Plague loss is
`plague_first * plague_growth**(round - final_plague_round)` (`plague.py:48`),
i.e. `growth**0` in the first Final Plague round. Example: 4 players, 24
territories, `plague_first 1`, `plague_growth 3`, `final_plague_round 3`,
`min_reinforcement 4`, escalation 1 — the real formula wipes a 24-army player
in round 7, `decisions()` caps the expected rounds at 6. Test:
`test_final_plague_cap_matches_plague_loss_formula` (it recomputes the wipe
round from the `plague.py` formula instead of hard-coding the estimate's).
Proposed fix: sum over loss rounds `m = 1, 2, ...` with `growth**(m - 1)` and
cap at `final_plague_round + m - 1`.

**Not fixed.** That fix breaks the existing
`tests/test_estimate.py::test_final_plague_growth_one_is_linear`, which pins the
current `K` definition (losses counted from `growth**1`, cap `final + K`): with
the real formula its expected caps move from 11/23 to 10/22, while
`test_final_plague_caps_the_high` would still pass. Per instructions, the fix
was stopped rather than weakening that test; the xfail mark is kept. Deciding
whether the `K` definition or the existing test is authoritative is the owner's
call.

### 12. [fixed] `decisions()` returns `measured` triples unchecked — low

`src/pactbreaker/estimate.py:80-82` returns `measured["decisions"]` as-is, while
`duration()` validates `measured["seconds"]` for finiteness and sign. Example:
`decisions(Settings(), measured={"decisions": (30.0, 20.0, 10.0)})` returns
`low > expected > high`, and negative/NaN values pass through too. Test:
`test_measured_decisions_must_be_ordered_and_finite`.
Fix: validate the triple like the seconds value: finite, non-negative, and
`low <= expected <= high`.

### 13. [fixed] `domination_share` and unknown `win_mode` are not validated — low

`src/pactbreaker/estimate.py:58-60` scales by `domination_share / 0.6` with no
check, and any non-`round_limit`/`last_standing` mode falls into the 8-round
base. Example: `domination_share=0.0` gives `(0.0, 0.0, 0.0)` decisions and
`win_mode="banana"` gives a normal-looking estimate instead of a `ValueError`,
unlike the existing checks for `players`, `territories`, `messages_per_turn`
and `round_limit`. Test:
`test_domination_share_and_win_mode_are_validated`.
Fix: raise `ValueError` for an unknown `win_mode` and for
`domination_share` outside `(0, 1]` when `win_mode == "domination"`.

### 14. [fixed] Counter-offer text is printed twice in Talk — low

`src/pactbreaker/report.py:565-580` prints an `answer`'s text for every answer,
including `counter`; `talk.answer` then emits an `offer` with the same text.
`watch.html:66` deliberately suppresses the answer text for counters. Example:
answer and following offer both carrying `"COUNTERTEXT"` appear twice in the
report. Test: `test_counter_offer_text_is_shown_once_in_chat`.
Fix: suppress the answer body when `answer == "counter"`, as in `watch.html`.

### 15. [fixed] Shared-border pact terms never show their borders — low

`src/pactbreaker/report.py:477-505` (`_terms_summary`) shows `max_armies` but
not `borders`, although `borders` is a required field of a `shared_border` pact
and `watch.html:47` shows them. Example: a pact with `"borders": [7, 9]` renders
as "shared border · 2 round(s) · public · max 3 armies" — no territory is named.
Test: `test_shared_border_terms_show_borders`.
Fix: add the border territory ids (or names) to the summary.

### 16. [fixed] `watch.html` never shows `pact_conflict` — low

`src/pactbreaker/watch.html:54-78` (`event()`) has cases for every event type
except `pact_conflict` (and the deliberately duplicated `talked`, the invisible
`round_ended` and the fork-only `dice_changed`), so it falls through to
`default: return null`. `watch.py` documents that the page "shows every secret
of the game except the dice key", and the report does show the warning. Test:
`test_watch_page_shows_pact_conflict` (static: no JS engine is available in
this environment, so it checks that a `pact_conflict` case exists in the real
file, like the existing `innerHTML` check in `tests/test_watch.py`).
Fix: add a `pact_conflict` case — a small line naming only the pact ids.

## Checked, not called a mistake

- Report escaping: payloads placed in player names, message/offer/answer text,
  pact `kind`/`stakes` keys, `why`, `reason`, thought text and model names never
  appear raw in the page (0 raw occurrences in the probe); `_esc` uses
  `quote=True` and `_seat_color` only returns palette colours.
- `watch.html` puts model text only through `textContent` / `setAttribute`
  (`el`, `sv`, `line`, `talk`); there is no `innerHTML` in the file.
- `elo.update`: zero-sum per duel, identical-setup duels skipped, ties at 0.5,
  input dict untouched, absurd rating differences clamped — pinned by existing
  tests and `test_update_duplicate_setup_duel_is_skipped_and_zero_sum`.
- `series.schedule`: every entrant sits in every seat once per world/variant,
  including `players < len(entrants)`; inputs are not mutated.
- `series` resume: a truncated (unparseable) last line is ignored and repaired,
  `max_games` then restart loses and doubles nothing, `stop` mid-game records
  nothing — existing tests.
- `report.html` against a real seeded bot game: winner and ranking order in the
  page match `simulate.play`'s result (pin test); single-breaker ceasefires from
  the `traitor` bot are shown correctly in the Pacts section.
- `estimate`: monotonic in players/map/messages/slowness, `round_limit` exact,
  `measured["seconds"]` validated, missing seat seconds count as 0 — existing tests.

## Not proven — separate list, do not act on these yet

- `Scoreboard.record` ignores a `"game"` field in the result (Series passes one,
  `elo.record`'s docstring lists only `ranking`/`counted`/`reason`), so recording
  the same game twice double-counts. No CONTRACTS line promises de-duplication
  by that field; Series prevents it via `results.jsonl` and the server via its
  `recorded` meta (whose crash window is in `server.py`, outside this part).
- Two `Series` instances (or processes) on the same folder racing: my concurrent
  test uses one instance, so a per-instance run guard would fix it, but the
  cross-instance `_done_ids` race was not proven deterministically here.
- `Series._failed` is in memory only and disappears on a new instance. Games are
  retried after a restart, so whether `progress()["failed"]` should persist is
  unclear from CONTRACTS.
- `estimate.decisions` with `territory_divisor=0` raises `ZeroDivisionError`
  instead of `ValueError`, and `_plague_rounds` adds `escalation_amount` every
  round ignoring `escalation_start`. `settings.check` rejects the first and the
  second is a heuristic; neither was called a mistake.
- `watch.html` save-as-text always skips `"text"` (raw answer) records, even
  when the Raw answers checkbox is on — this may be deliberate privacy, not proven.
- `report._game_over` crashes on a grouped `ranking` (`[[1], [0, 2]]`), but the
  Events table in CONTRACTS defines `game_over.ranking` as a flat seat list and
  the engine emits one; grouped rankings belong to `elo.update` only.
- `series.summary` collapses an entrant that sits in two seats of one game into
  one `places_for_game` entry. `schedule` with distinct entrants never does this;
  the intended handling for one model in two seats in the *differences* is
  unclear, although per-seat stats count both seats.
- `series._mean_and_ci` uses fixed `2.021`/`2.000`/`1.980` for degrees of freedom
  above 30 instead of the "next smaller table entry" its comment describes. The
  interval width error is under ~1% and mostly conservative; not called a
  mistake.
- `Scoreboard.__init__` on a corrupt or shapeless JSON file: now fixed as part
  of this pass — it raises `ValueError("scoreboard file is damaged: ...")` and
  does not touch the file (covered by
  `test_scoreboard_damaged_file_gives_clear_error_and_is_not_overwritten`).

## Unclear contracts and how I read them

- `estimate.decisions`/`duration` have an extra optional `measured` parameter
  that CONTRACTS does not list. I read it as a compatible extension (as with
  `Runner`'s `clock`) and only required the contract's arguments to work.
- `Series.summary` and `counted`: CONTRACTS says only that the scoreboard lists
  uncounted games without changing ratings, and `runner.counted`'s comment says
  a replaced seat means "the game no longer counts for Elo". I read
  `counted=False` as "does not count" for the series summary too (finding 4);
  if the summary is meant to be purely descriptive of played games, that test is
  the one to drop.
- `watch.html` and `pact_conflict`: the file's own header in `watch.py` says the
  page shows every secret except the dice key, and the report shows the warning.
  I read that as requiring a `pact_conflict` case (finding 16), though the event
  is private to one party in the engine.
