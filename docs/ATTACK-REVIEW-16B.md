# Attack review, round 16, part B

Second reader, back end only, never `src/pactbreaker/web`. Subjects:
everything `git log -12 -p -- src/pactbreaker` changed outside web and what it
touches — names kept when a game is loaded again; the series-id file
(broken, empty, read-only folder, two programs at once); the request limit
of one server that can get smaller while requests run (threads that wait
forever, a release too many, an error between taking and giving back); the
size limit of streamed answers; refused extra fields in placements, sources
and pact terms (do any bot, any adapter in `llm/`, or any saved game still
send one); the time estimate that learns from finished games
(`estimate.py` `PaceBook`, `pace.json`: broken file, two games ending at
once, odd numbers, very old entries, names of models that look alike); then
saving and loading (full disk, read-only folder, database locked for a
while).

Method: read `docs/PLAN.md` sections 2–3, all of `docs/CONTRACTS.md` and
`src/pactbreaker/model.py` first, then the touched files line by line,
asking at each step: what if two threads do this at once, what if it stops
here, what if the input is odd, does a secret get out? A suspicion became a
finding only when a test in the new file proved it through the real code.
Each proven mistake is a `pytest.mark.xfail(strict=True)` test; sound
behaviour is asserted as passing tests. Nothing in `src/` was changed.
Every test is `@pytest.mark.timeout(30)`, under 3 s (slowest 1.03 s), uses
only port 0, and never reads a live stream to its end. Probe scripts ran
under a 30 s hard limit; a probe that did not work after two tries (see
full-disk `append` under an `RLIMIT_FSIZE` cap — the snapshot update stayed
in place and never grew the file) was noted and dropped, not padded.

## Suite result

`tests/test_attack_review_16b.py`: **12 passed, 8 xfailed (strict)** in
about 3 s. With `--runxfail` all 8 fail on their assertions, not on errors.
Together with `test_pace.py`, `test_series.py`, `test_connect.py`,
`test_store.py` and `test_protocol.py`: **246 passed**.

## Findings

### 1. A streamed answer's final, unterminated line escapes the size limit

`src/pactbreaker/llm/connect.py:504-505` (`ChatModel._read_stream`).

The total-size check runs only inside the `while b"\n" in buffer` loop.
After the loop, a remaining buffer with no trailing newline is handled with
no check. Example (proved, `test_stream_final_line_without_newline_is_checked_against_the_limit`):
250 lines of 60,000 letters (15,000,000 letters, under the 16 MiB limit),
then one unterminated line of 15,000,000 letters with
`finish_reason: "stop"` and no `[DONE]`: `ask` returns a `Reply` of
30,000,000 letters instead of raising `Offline`. **Severity: low** — memory
pressure and a huge downstream parse from a hostile or buggy server, the
same class as the 15B finding at the one entry point the fix missed. Fix:
apply the same `len(text) + len(thinking) > _MAX_JSON_BYTES` check after
the final `handle(buffer)`, or restructure so every `handle` call is checked.

### 2. `_Slots.release()` can drive the count negative and open extra places

`src/pactbreaker/llm/connect.py:226-229` (`_Slots.release`).

`release` decrements `_running` unconditionally. Example (proved,
`test_slots_release_more_than_acquired_does_not_open_extra_places`):
`_Slots(1)`, one stray `release()`, then two `acquire()` calls both return
at once, although the limit is one. **Severity: low** — no current caller
releases twice (`ask` releases once, in its `finally`), so this is a latent
invariant break, but the class is the only guard of the shared per-server
request limit. Fix: clamp at zero (`if self._running > 0: self._running -= 1`)
and notify only when a place actually freed.

### 3. `PaceBook.add` overwrites another instance's entries

`src/pactbreaker/estimate.py:53-67` (`PaceBook.add`).

`add` merges into the in-memory snapshot taken at `__init__` and rewrites
the whole file; it never re-reads it under the lock. Example (proved,
`test_pacebook_two_instances_do_not_lose_each_others_adds`): two `PaceBook`
objects on one path; `first.add("m1", ...)` then `second.add("m2", ...)`
leaves only `m2` in the file, and a fresh `PaceBook` reports `m1` as never
measured. **Severity: low** — only an estimate, but the point of
`pace.json` is that finished games accumulate. Fix: re-read the file under
the lock in `add` (and serve `seconds` from a fresh read, or re-read there
too).

### 4. PaceBook keys collide when a name contains `|`

`src/pactbreaker/estimate.py:57,72` (key `f"{model_id}|{effort}"`).

The storage key joins model and effort with a bare `|`, so distinct pairs
share one entry. Example (proved,
`test_pacebook_model_and_effort_names_cannot_collide`): after
`add("a|b", "c", 20, 200.0)`, `seconds("a", "b|c")` returns 10.0 — the other
pair's pace. **Severity: low** — server model ids are uuid hex and efforts
are fixed levels, so it needs a direct `PaceBook` caller or a hand-written
`pace.json`, but the key is ambiguous by construction. Fix: encode the pair
unambiguously (a JSON list key or a nested dict), ignoring or migrating the
old flat keys.

### 5. A corrupted series-id in a copied folder double-scores a game

`src/pactbreaker/series.py:419-424` (`Series._series_id`).

A file that is not 16 lower-hex digits is silently replaced by the
*current* folder's path hash. In a copied folder that hash differs from the
id the original scored under, so a game replayed after its result line was
lost is rated again. Example (proved,
`test_corrupted_series_id_in_a_copy_double_scores`): run `g1`/`g2` in `s`
(2 scoreboard entries), copy to `s2`, drop the `g1` result line, write
garbage into `s2/series-id`, rerun: 3 entries, `g1` twice. **Severity: low**
— needs a copied folder, a lost line and a broken id file, but it defeats
the promise that a game is never counted twice. Fix: do not overwrite a
present-but-invalid `series-id` with a new identity (skip scoring and note
it), and write the id atomically (temporary file + replace) so a crash
cannot leave it broken in the first place.

### 6. A read-only folder makes `_series_id` raise instead of falling back

`src/pactbreaker/series.py:423` (`path.write_text(fresh + "\n")`).

The fallback id is written with a bare `write_text`; its `OSError` is not
caught. Example (proved, `test_series_id_readonly_folder_still_returns_the_path_id`):
folder chmod 0555 with no `series-id` file yet -> `PermissionError` instead
of the deterministic path hash, which needs no write. In `_play_one` the
exception is caught as a scoreboard failure for a game whose result line was
already written, so it is never scored, and a rerun skips it as done.
**Severity: low.** Fix: catch `OSError` on the write and return `fresh`
anyway, as `PaceBook` does for a failed write.

### 7. `Store` relies on SQLite's 5-second default busy timeout

`src/pactbreaker/store.py:396` (`sqlite3.connect(...)`).

The connection is opened with the default 5 s busy timeout and no
`PRAGMA busy_timeout`. A database locked for longer — a second process in a
slow save, a backup — makes `Store()` itself raise
`OperationalError: database is locked`, and every write fail the same way,
even though the lock is released a moment later. Proved with a throwaway
probe holding `BEGIN EXCLUSIVE` for 6 s: construction failed at 5.01 s;
a 1 s lock is waited out and the append succeeds. **Severity:
low–medium** — the runner converts append failures to `SaveFailed` and
retries as offline, but a fresh `Store` (restart, open) has no such retry.
Fix: open with `timeout=30` (or `PRAGMA busy_timeout = 30000`) in
`Store.__init__`.

### 8. `pacts.check_sources` directly accepts extra fields in a source

`src/pactbreaker/pacts.py:291-294` (`check_sources`).

The public `CONTRACTS.md` entry point does not check source keys; the 15A
fix only added the check in `talk._normalise_sources`, which `Game.act`
happens to call first. Example (proved,
`test_check_sources_directly_rejects_extra_fields`):
`check_sources(state, 0, terms, [{"territory": 0, "armies": 1, "note": "x"}])`
returns `([[0, 1]], [])` instead of raising `RuleError`, and `pacts.sign`
inherits the gap since it calls `check_sources`. **Severity: low** — no
army or stake is affected and the server path is guarded; the function
itself promises the same check as its siblings. Fix: reject
`set(entry) - {"territory", "armies"}` in `check_sources`, as
`talk._normalise_sources` does.

## Checked and sound

1. **Names on reload.** A fork of a renamed foreign save, then a server
   restart on the same data folder: the restore re-hides from the save's
   (still revealing) meta seats, so `players` and `seats` stay
   `Ada`/`Ben` in both generations (`test_fork_then_restart_keeps_the_plain_names`).
   The in-memory-only rename in `_open_saved`/`_host_fork`/`_rebuild_runner`
   is therefore safe on every load path found; `watch.py` loads only
   bot/LLM games, where names and labels are shown by design.
2. **Series-id.** Eight concurrent first calls on a missing file all get
   the one path-hash id; an intact `series-id` survives a copy; an empty
   file in the original folder regenerates the same path-hash id.
3. **Request limit.** Shrinking a `_Slots` below the number running
   blocks a new acquire until a release frees room under the new limit
   (`ask`'s acquire is outside the `try` and its release is in the
   `finally`, so an error between taking and giving back still releases
   exactly once).
4. **Streamed size limit.** 300 small lines totalling 18 MB raise
   `Offline`; a single unterminated line is capped by the buffer check.
   The only hole is the final unterminated line after the loop (finding 1).
5. **Extra fields.** Through `Game.act` a placement, an offer's terms and
   an offer's source with an extra key are all refused `unknown_field`;
   `llm/protocol.parse` refuses extra keys in placements, sources and
   terms; every bot's placement action carries exactly `territory` and
   `armies`. The only unguarded entry point is `pacts.check_sources`
   called directly (finding 8). A saved game's pact `terms` are loaded
   opaquely by `Game.from_dict` — see unproven suspicions.
6. **PaceBook.** Concurrent `add` calls on one instance are serialised
   and all survive a reload; broken/empty files and odd numbers
   (NaN, inf, bool, negative, string) are already ignored by
   `test_pace.py`. A single old entry is still used until new answers fade
   it — no age expiry exists or is specified.
7. **Saving/loading.** A 1 s exclusive lock is waited out and the append
   succeeds. An append on a read-only DB file (fresh connection) fails
   and leaves the save unchanged once writable again, and `load` still
   works read-only. `Store("/dev/full")` fails cleanly instead of
   hanging. Full-disk append rollback follows from the single-transaction
   writes plus `Runner._commit`'s checkpoint restore.

## Unproven suspicions (not findings)

- **`_Slots(0)` / `shrink(0)` waits forever.** Proved only for the bare
  class; `ChatModel` rejects `slots < 1` before `_server_limit` is called,
  so no production path reaches it. No test was written against a hang.
- **`PaceBook` accepts fractional or non-string keys** (`add("m", "low",
  2.5, 25.0)` stores 2.5 answers; `add(None, ...)` aliases `"None"`).
  The server passes integer stats and uuid model ids, and `CONTRACTS.md`
  gives no `PaceBook` signature to judge the types against.
- **`series-id` as a directory** raises `IsADirectoryError` uncaught.
  Whether the right answer is the path fallback or skipping scoring is
  unclear, so it was probed but not asserted.
- **Saved-game pact terms are not re-validated on load.**
  `Game.from_dict`/`Store.load` accept a pact whose `terms` carry an extra
  field, because `terms` is opaque there. Reaching it needs a save whose
  hashes were recomputed, which the store's own docstring says the
  unkeyed digests do not stop; legitimate saves are written via
  `check_terms`. Not called a mistake.
- **`WorldMap.from_dict` / `GameState.from_dict` drop unknown top-level
  fields** instead of refusing them (explicit field picking). This is load
  tolerance in `model.py`, outside the placement/source/terms subject.
- **Callbacks fire before the size check** in `_read_stream`: an oversized
  chunk is delivered to `on_text`/`on_thinking` before `Offline` is
  raised, so a partial answer may be published. Not asserted.
- **Short words in `_hide_who_plays`** (`len(part) >= 4`, noted in 15B):
  a seat named `Gre` is not renamed. Deliberate-looking threshold; no test
  asserts it is a mistake.
- **Budget is spent before the slot wait** in `ask` (noted in 15B):
  matches the module's documented "spends one before anything is sent".

## What became of the findings

All eight were fixed on 12-24.
