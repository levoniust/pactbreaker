# Attack review, round 10

Subjects: `tournament.py` and the `/api/series` calls (never attacked before:
simultaneous stop/continue/delete/create, a server dying mid-operation, a damaged
`results.jsonl`/`series.json`, a model vanishing from the book, live games and their
tokens, names that could leak the models); what the last commit changed (seat tokens
replaced as a whole, the deadline in `speech.py`, own maps and the number of players);
and a fresh-eyes second look at the highest-cost areas: `views.py` (what a seat gets),
`engine.py` stakes and sweeteners when lands are lost or plague/knock-out intervenes,
and `store.py` after a crash. Round 8's and round 9's findings are not repeated.

Method as before: read the code line by line asking "two threads at once? stops here?
odd input? secret leaks?", prove every suspicion by playing through the real code in
`tests/test_attack_review_10.py` (real HTTP, real server threads, port 0), and list
what could not be proved separately. Every proven bug is a test marked
`pytest.mark.xfail(strict=True)`; nothing in `src/` was changed.

## Suite result

```
tests/test_attack_review_10.py: 2 passed, 6 xfailed in 6.2s   (slowest test: 0.76s)
whole suite (tests/web excluded -- playwright is not installed in the venv,
  a pre-existing condition): 2065 passed, 2 skipped, 6 xfailed in 379.9s
```

All six xfails were re-run with `--runxfail`: they fail (not error), for the reasons
below.

## Findings

### 1. `_series_stop` reads `state()` outside the try; a delete landing in stop's join window answers 500

`server.py:1979-1989`: `_series_stop` maps `KeyError`/`ValueError` from
`tournaments.stop()` to 404/409, then calls `_reap_series` and finally
`self.server.tournaments.state(series_id)` -- outside the try. `stop()` waits in
`thread.join(timeout=_JOIN_SECONDS)` (3 s per worker, `tournament.py:291-305`) while
holding no lock. A `DELETE` in that window pops the entry (`tournament.py:314-330`),
so the final `state()` raises `KeyError`, which nothing catches: `_route`'s generic
`except Exception` answers 500 "internal".

*Example* (`test_stop_during_delete_must_not_answer_500`): a series whose worker's
`stop()` blocks stays alive through the join; stop is sent, delete lands 0.1 s later
inside the join window; the stop request answers 500. Correct: 200/404/409, never 500.

*Severity*: medium. Admin-only, but a 3-second window on every stop, and the answer is
a bare 500 with no code.

*Suggested fix*: read the state inside the same try (map its `KeyError` to 404 too), or
take the state from the stop/delete result instead of reading it again.

### 2. `_series_continue` has the same defect

`server.py:1991-2000`: identical shape -- `continue_()` is guarded, the final
`state()` read is not. In practice the window is microseconds (no join between the two
calls), so it is hard to hit in real traffic, but it is the same uncaught `KeyError`
and the same one-line fix.

*Example* (`test_continue_during_delete_must_not_answer_500`): the window widened,
continue succeeds, delete pops the entry, the handler's `state()` raises, 500.

*Severity*: low (window), same fix as finding 1.

### 3. A damaged `results.jsonl` breaks the whole `/api/series` list and masquerades as a malformed request

`series.py:231-266` `_load_results` raises `ValueError("corrupt results.jsonl line N")`
for a bad non-last line. `Tournaments.progress`/`state`
(`tournament.py:227-245, 267-274`) let it through; `_get_series`
(`server.py:1876-1878`) and `_get_series_one` (`server.py:1947-1958`, which catches
only `KeyError`) do not; `_route` maps `ValueError` to 400 "the request has the wrong
shape" (`server.py:574`). So one damaged folder makes every series listing answer 400
and blames the request, and the damaged series itself cannot be read either.

*Example* (`test_damaged_results_file_breaks_the_whole_series_list`): a done series'
results file gets a garbage line in the middle; `GET /api/series` answers
400 `bad_request`; `GET /api/series/<id>` answers 400 too. Correct: the list answers
200 with the damaged series shown in an error state, and the single-series call
answers 200.

*Severity*: medium. One damaged file takes down the whole admin view of tournaments
with a misleading error.

*Suggested fix*: catch `ValueError` in `state()`/`progress()`/`summary()` and report
the series as damaged (state "error", failed list carrying the message), or catch it
per entry in the handlers; never let one folder's damage answer for the whole list.

### 4. `_append_result` truncates to a stale offset; a parallel worker's finished game is cut away

`series.py:268-297`: `_append_result` loads the results file (getting the byte offset
of a truncated last line), then truncates to that offset, then appends. Two workers of
one series (`parallel` up to 8, `tournament.py:187-207`) share the folder and each
appends after its own game. Worker A loads, pauses; worker B loads the same offset,
truncates, appends its finished game; A resumes, truncates to the stale offset --
cutting B's finished game out of the file -- and appends its own. B's game is played,
counted nowhere, and silently lost. This breaks the module's promise ("no game counted
twice, even after a crash") in the other direction: a game can vanish after a crash
plus parallel workers.

*Example* (`test_append_result_race_drops_a_finished_game`): a file with a valid line
and a truncated tail; two `_append_result` calls interleave as above; the second
record is gone from the file. Correct: both records present.

*Severity*: medium. Needs parallel > 1 plus a crash-truncated tail plus the exact
interleaving, but the loss is silent and the fix is simple.

*Suggested fix*: serialise load-truncate-append across all Series instances of one
folder (a folder-level lock owned by `Tournaments` and passed down, or a file lock),
so the offset is never stale when the truncate runs.

### 5. `_reap_series` iterates `tournament_records` without the lock; a worker inserting mid-iteration answers 500

`server.py:1972-1977` iterates `list(self.server.tournament_records)` with no lock,
while `_tournament_runner` inserts into the same dict with no lock (`server.py:2143`)
and `unregister` pops it (`server.py:2073-2078`). A worker starting a new game while
an admin stop/delete reaps raises `RuntimeError("dictionary changed size during
iteration")` from the real dict iterator -- uncaught in the handler, so 500.

*Example* (`test_reap_series_iterates_tournament_records_unsynchronized`): the real
`_reap_series` runs against a real dict whose iteration is widened; an insert (the
exact unlocked write `_tournament_runner` performs) during it raises `RuntimeError`.
Correct: no exception.

*Severity*: low-medium. The window is narrow (the insert must land inside the reap
loop), but it is the same unlocked-dict class as round 9's finding 1, in a second
place.

*Suggested fix*: insert and pop under `self.lock`, and iterate a snapshot taken under
the lock (or iterate a list copy made under the lock).

### 6. `_plan_ok` is too shallow: a plan missing `compare_talk`/`parallel`/`settings` loads, then every read of it raises `KeyError`

`tournament.py:89-96` `_plan_ok` checks only `id`, `players`, `entrants`,
`world_seeds`. A folder whose `series.json` has those but lacks `compare_talk` (or
`parallel`, `settings`, `name`) is loaded; the first read (`state` -> `progress` ->
`_games`, `tournament.py:178-184`) does `meta["compare_talk"]` and raises `KeyError`
-> `_route`'s generic handler -> 500 -- and through `list()` (`tournament.py:221-225`)
that takes down the whole `/api/series` listing, exactly like finding 3 but with a
different root cause.

*Example* (`test_half_damaged_series_json_breaks_the_list`): a folder with a plan
missing `compare_talk` is loaded by `Tournaments`; `list()` raises `KeyError` instead
of skipping the folder. Correct: a plan that cannot run is skipped at load.

*Severity*: low. Needs a hand-damaged or version-skewed plan file; the load gate's own
contract says "damaged or missing plan: nothing can be done with it" (skip).

*Suggested fix*: check the full plan shape in `_plan_ok` (all keys `create` writes,
with their types), or read the plan with `.get` defaults everywhere.

## Small things (safe behaviour, worth a line)

- A series where every game failed reports state "done" (`tournament.py:227-245`:
  `done + len(failed) >= total` -> "done"). `progress.failed` carries the reasons, but
  the listing shows only "done"; an admin glancing at the list sees a success. Consider
  "error" when `done == 0 and failed == total`.
- `stop()` and `delete()` join workers one after another, 3 s each
  (`tournament.py:291-330`): with `parallel=8` and stuck workers an admin request can
  hang for up to 24 s. Joining with one shared deadline would keep it at 3 s.
- `_get_series_one` reads `state`, `progress` and `summary` in three separate calls
  (`server.py:1947-1963`); a stop/delete between them yields an internally
  inconsistent answer (e.g. state "running" with empty `live`). Cosmetic.

## Checked and sound

- **The last commit's seat tokens**: every mutation replaces `record.seat_tokens`
  as a whole under `record.lock` (`server.py:1507, 1529, 1635`), and every reader
  takes a whole-dict snapshot -- auth iterates `list(record.seat_tokens.items())`
  (`server.py:434`), `_get_room` uses `set(record.seat_tokens)` (`server.py:1596`),
  the SSE path rechecks membership under `hub.lock` (`server.py:1743`). No live
  iteration remains; round 9's finding 1 is properly fixed.
- **The last commit's speech deadline**: `speech.py` bounds the total read with a
  `time.monotonic()` deadline around a `read1` loop, enforces `MAX_BYTES`, and raises
  one clean `SpeechError`. Sound.
- **The last commit's own maps**: `lands >= 3 * seats` is checked before
  `check_map`/`world_from_map`, settings are then replaced with the map's real
  counts, and `validate(world)` re-checks the structure. Sound.
- **`views.py` fresh eyes**: pacts' terms, stakes and sweeteners go only to the
  parties and spectators (`_pact_shown`); public pacts are public by design;
  `reserve` only to the owner; `_turn_dict.open` carries only messages involving the
  seat; a bool/non-int seat is treated as an outsider everywhere; `own_events`
  renumbers from 1, hiding gaps; `next_loss` and plague level are public by contract;
  the dice fingerprint is `sha256(key)`, safe to publish by design. No secret
  conclusion found.
- **Engine stakes/sweeteners**: `_take` skips land the seat no longer owns
  (documented intent), and the break/collect/end-early accounting matches
  CONTRACTS.md (stake + sweetener to the victim's reserve when uncollected, both
  stakes when collected, `pacts_kept` only on time). Plague and knock-out
  intervention leave consistent accounting.
- **Tournament names**: games are played under `_PLAIN_NAMES` (`server.py:89`);
  entrant names appear only in admin-only files (`results.jsonl`, `series.json`) and
  admin-only status messages. No leak to the models.
- **A server dying mid-operation**: a truncated last results line is ignored and
  repaired on the next append (`series.py:246-266, 283-291`); a damaged `series.json`
  folder is skipped at load (but see finding 6 for the shallow check); tests
  `test_series.py` and `test_tournament.py` cover the rest.

## Unproven suspicions -- traced, no deterministic reproducer

- `Tournaments.list()` snapshots the entries under the lock, then calls `state()`
  outside it (`tournament.py:221-225`); a delete landing in that microsecond window
  raises `KeyError` -> 500. Same defect family as findings 1-2; the window is too
  small to stage reliably.
- The 24 s worst-case admin hang from sequential joins (small things, second bullet):
  needs eight stuck workers; not staged.
- `_caller` scans every live game's seat tokens per request (`server.py:431-437`):
  O(games x seats) per request. A performance note, not a mistake.

## What was done

Read `docs/PLAN.md` sections 2-3, all of `docs/CONTRACTS.md` and `src/pactbreaker/model.py`
first, then the headings and findings of reviews 8 and 9 (not repeated here). Read
`tournament.py`, `series.py`, the `/api/series` handlers, `_reap_series`,
`_tournament_runner`/`_tournament_seat`, `models.py` and `runner.py` stop paths
closely; ran a fresh-eyes pass over `views.py`, `engine.py` stakes and `store.py`
(crash paths are covered by the existing gate tests -- nothing new found there).
Eight tests in `tests/test_attack_review_10.py`: six proven bugs as
`pytest.mark.xfail(strict=True)`, two verification tests. All run in well under 3 s
each on port 0.

Unclear contracts and how they were read: (1) CONTRACTS.md does not say what a series
endpoint must answer when its own data file is damaged -- read as "server-side damage
must not masquerade as a malformed request, and must not take down the whole list"
(findings 3 and 6). (2) It does not define the state of a series whose games all
failed -- read as "done is acceptable only because `progress.failed` carries the
reasons" (small things). (3) "A victim eliminated before the next reinforcement loses
the reserve" and joint-target break attribution via `tried` vs `reachable` were re-read
against `pacts.py`; the implementation matches the text as written, nothing new.
## Afterwards

All six findings and the first two small things are fixed; the tests run as ordinary tests.
