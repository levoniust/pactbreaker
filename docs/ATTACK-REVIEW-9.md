# Attack review, round 9

Subjects: the code rounds 1-8 did not attack -- `server.py` rooms and seats
(`_get_room`, `_post_room_join`, `_host_free`, `open_seats`, freed seats, restart,
fork, import/replace, two-at-once joins, room-code leaks, the wrong-code limit),
`_decorate` (you/seats/facts/thoughts, model, personality and private words with
minds closed, open, cheat or over), `speech.py` plus the speech call, `maps.py`
and games on own maps, the static files, and the `stopped` status in `runner.py`.
Round 8's findings are not repeated.

Method as before: read the code line by line asking "two threads? stops here? odd
input? secret leaks?", prove every suspicion by playing through the real code in
`tests/test_attack_review_9.py` (real HTTP, real server threads, port 0), and list
what could not be proved separately. Every proven bug is a test marked
`pytest.mark.xfail(strict=True)`; nothing in `src/` was changed.

## Suite result

```
tests/test_attack_review_9.py: 36 passed, 3 xfailed in 41.6s
whole suite (tests/web excluded -- playwright is not installed in the venv,
  a pre-existing condition): 2044 passed, 2 skipped, 3 xfailed in 414.8s
```

All three xfails were re-run with `--runxfail`: they fail (not error), for the
reasons below.

## Findings

### 1. `seat_tokens` is iterated live without the lock; a join or free during it raises and answers 500

`src/pactbreaker/server.py:1573` (`_get_room`: `set(record.seat_tokens)`), with
the same unlocked live iteration at `server.py:430` (`_caller_of`:
`list(record.seat_tokens.items())` -- run for every request that carries a
token) and `server.py:1081` (`_tokens`, the answer of create, open and the host
actions). Joins insert under `record.lock` (`server.py:1603-1612`) and frees pop
under it (`server.py:1501-1506`), but the three readers iterate the dict with no
lock held. CPython raises `RuntimeError: dictionary changed size during
iteration` when a dict changes size mid-iteration; `_route` turns it into a
generic 500.

Example (proven, `test_get_room_race_with_concurrent_join`): a `SlowTokens`
subclass widens the iteration window (yield, sleep 0.1 s, yield again, live
iteration); a joiner thread alternates `POST .../join` and `POST .../free` on
seat 1 while a reader thread repeats `GET /api/rooms/<code>`. Actual: the reader
gets 500. The same pattern at `_caller_of` can 500 any request during a join;
it was not proven individually (same class, one instance proven).

Severity: medium. No state is corrupted (every mutation holds the lock), but a
room lookup, a token resolution or a host action can answer 500 while people
join and leave. The front end sees a crash, not a rule.

Suggested fix: snapshot under the lock everywhere the dict is read:
`with record.lock: taken = set(record.seat_tokens)` in `_get_room`, and the same
for `_caller_of` and `_tokens`.

### 2. `speech.TIMEOUT` is a per-socket-operation timeout, not the total `say()` the docstring promises

`src/pactbreaker/speech.py:22` says "seconds for the whole say(): queueing plus
the request", but the budget only reaches `urlopen(request, timeout=budget)`
(`speech.py:145`), where it applies per socket operation: every read that
completes inside the budget resets it. `say` (`speech.py:96-128`) also holds one
of the `MAX_PARALLEL = 2` slots for the whole call.

Example (proven, `test_speech_timeout_is_total`): `TIMEOUT = 1.0`, a server that
writes one byte every 0.7 s and never finishes. No single read exceeds 1.0 s, so
`say()` runs past 2.5 s -- forever, holding a slot. The other slot's worth of
calls keep working; a second such server pins the game's speech completely.

Severity: medium. A slow or malicious speech server can hold both slots
indefinitely; every other speech call then fails "busy" until the pin dies. The
documented total timeout does not exist.

Suggested fix: enforce the total: compute a deadline once and shrink the socket
timeout with the remaining time on every read, or run the request in a worker
and abandon (close) it when the deadline passes.

### 3. An own map overrides `settings.territories`/`regions` after `check_settings` ran

`src/pactbreaker/server.py:975-976` runs `check_settings` on the preset settings;
`server.py:998-999` then does
`settings = replace(settings, territories=len(map_data["lands"]), regions=len(map_data["regions"]))`
and never checks the result. `settings.py:316` ("a map needs at least 12
territories") and the PLAN's "every player needs at least 3 lands" are enforced
only against the preset size, not the map's.

Example (proven, `test_map_bypasses_settings_check`): a 6-land map with 4
players. Expected: 400 -- `check_settings` refuses 6 territories, and 6 lands
over 4 players is under 3 per player, a setup the game cannot play fairly.
Actual: 201, the game is created and starts.

Severity: medium. The settings gate is bypassed by any uploaded map: small maps
with many players, or few regions, reach the engine unchecked.

Suggested fix: re-run the checks after the override -- `check_settings(replace(settings, territories=..., regions=...))`
before anything is saved, refusing with the same fixed messages.

## Small things (safe behaviour, worth a line)

- **The `//` guard never sees a real request line.** `server.py::_route` refuses
  `path.startswith("//")` with a 400, but Python 3.12's `BaseHTTPRequestHandler`
  collapses `//` to `/` before the handler reads `self.path` (verified:
  `GET //outside/x.css` arrives as `/outside/x.css`). The outcome is still safe
  (404 from the segment/static checks; nothing outside `web/` is ever served),
  but the guard is dead code and the comment overstates what it does.
- **The speech cache stores any successful answer, including a broken one.**
  The cache keys on `(text, voice)`; an HTML error page whose content type was
  forced to `audio/wav` is cached as audio and replayed for the same text
  (seen in `test_speech_odd_answers`: the oversized case after the HTML case
  got the cached HTML bytes). Consider refusing to cache answers whose content
  type was not audio.
- **`fork` on a never-saved game says "the save is damaged or unknown".**
  `store.fork` verifies first; a game that simply has no save yet (created, not
  acted on) gets the same 400 as a corrupted one. A distinct message would save
  debugging time.
- **The host view carries no `number`.** Only seat views get the `numbered`
  wrapper (`server.py:1256-1259`); a front end must not build an action from a
  host view. Worth a line in FRONTEND.md.

## Checked and sound

- **Rooms and seats.** Two joins at once on one seat leave exactly one person
  (`test_concurrent_join_same_seat_exactly_one_wins`); a freed seat shows free
  in the room, its token dies, its stream closes, and it survives a restart
  (`test_free_seat_token_dies_and_room_shows_it_free`,
  `test_stream_closes_when_seat_freed`, `test_freed_seat_survives_restart`);
  import-then-open keeps the freed seats and gives no token on open
  (`test_import_then_open_keeps_freed_seats`); replacing a person seat with a
  bot kills the seat (`test_replace_person_with_bot_kills_seat`); a seat freed
  while a person waits is taken over (`test_seat_freed_while_waiting_new_person_takes_over`);
  the room code never appears in a seat response
  (`test_room_code_never_in_seat_responses`); 20 wrong codes a minute give 429
  and recovery works (`test_wrong_code_limit_and_recovery`); fork gives a new
  room code (`test_fork_gets_new_room_code`).
- **`_decorate`.** With minds closed the host sees the public game only --
  private words, models and personalities stay out
  (`test_decorate_closed_minds_hides_models_and_private_text`,
  `test_decorate_host_sees_public_only_when_closed`); cheat opens minds for
  everyone with the fixed note (`test_decorate_cheat_opens_minds_for_everyone`);
  a game with no person shows models (`test_decorate_no_person_shows_models`).
- **Speech.** Off is a clean 404 and the settings gate refuses bad urls, models
  and voices; the key never comes back out
  (`test_speech_off_and_validation`, `test_speech_errors_carry_no_key_or_address`);
  only sender, recipient and open-minds host may hear private words
  (`test_speech_only_may_hear_own_visible_words`); nonsense, empty and
  oversized answers are clean 502s (`test_speech_odd_answers`); at most
  `MAX_PARALLEL` requests at once, the rest fail "busy", nothing hangs
  (`test_speech_parallel_limit_and_busy`, measured with an in-flight counter);
  the same text in the same voice is asked once, another voice asks again
  (`test_speech_cache_one_request`).
- **Maps.** A 6-land map with 4 players starts (the setup the checker refuses
  is accepted -- see finding 3 -- but the game itself runs); NaN and huge
  numbers are refused in plain words; unicode map, land and region names work
  end to end through save, restart, view and report; an instruction-like name
  is quoted data, never instruction (`test_map_instruction_like_names_are_quoted_data`);
  sea routes connect lands no land border reaches
  (`test_map_sea_route_connects_islands`); the map book round-trips and
  `check_map` stays fast (`test_map_book_roundtrip`, `test_map_check_map_speed`).
- **Static files.** Only the page's own file types are served, directories,
  dot-dot and encoded dot-dot are refused, nothing outside `web/` is reachable,
  every answer carries `no-cache`, only `text/html` carries the CSP
  (`test_static_serves_only_the_page_files`, `test_static_headers`).
- **`stopped` in the runner.** Stop over a paused game reports `stopped`
  (`test_stop_while_paused_reports_stopped`); a submit after stop is refused
  (`test_submit_after_stop_refused`); stop is prompt while a person waits
  (`test_stop_is_prompt_while_waiting`); continue after stop resumes
  (`test_continue_after_stop_resumes`); two stops at once are safe
  (`test_two_stops_at_once`); a continue whose load fails stays stopped
  (`test_continue_load_failure_stays_stopped`).

## Unproven suspicions -- traced, no deterministic reproducer

- **Room-code reuse after a game is stopped.** `_unused_room_code` hands out
  codes not in use; a stopped game keeps its meta (and its code in `_load_rooms`),
  so reuse looks impossible -- but I did not prove the path for a game whose
  save is deleted while stopped. If a code is ever reused, an old room link
  would see the new game's title and free seats (never tokens).
- **SSE reader exhaustion.** `_stream` holds a thread per reader with no
  per-IP cap; many idle streams could exhaust the server's threads. Proving it
  needs a large connection count; the hub closing a freed seat's stream (proven)
  limits the worst case.
- **`_caller_of` scans every game's seat tokens on every request**
  (`server.py:426-431`): linear in games x seats. A performance note, not a
  security issue; not proven to matter at home-network scale.

## Answer

Three bugs proven, each a strict xfail: the unlocked `seat_tokens` iteration
that answers 500 under a concurrent join (finding 1), the speech timeout that
is per-operation rather than the promised total, letting a slow server pin both
slots (finding 2), and the map override that bypasses the settings check
(finding 3). Four small observations are listed without tests; three
suspicions were traced but not proven. The whole suite is green with the three
strict xfails as the only failures.

## What was done

All three fixed: the tokens of a game are replaced as a whole and never changed in place; reading the sound has a deadline; an own map needs
3 lands per player (12 lands is a rule of the world generator, not of the game). Answers of type text are no sound.
