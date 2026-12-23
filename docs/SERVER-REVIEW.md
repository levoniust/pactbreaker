# Server review: `server.py`, `views.py`, `models.py`

Second reader, line by line, against `docs/PLAN.md` §§2–3 and
`docs/CONTRACTS.md`. Every item under "Proven mistakes" was proved with a
test in `tests/test_server_review.py` playing through the real code (a
real `GameServer` on port 0, a real `ModelBook`, or `views` on a real
`GameState`), then fixed in `src/pactbreaker/server.py`, `views.py`,
`models.py` or (finding 11) `estimate.py`; the tests were written as
`xfail(strict=True)` first and the marks removed as each fix landed.
Passing tests in the same file pin behaviour that was checked and found
correct. Result after the fixes: **37 passed** in
`tests/test_server_review.py`. Nothing else is claimed as a mistake.

Signatures: `views.view/facts/spectator/events_for` and `GameServer` /
`main` match `CONTRACTS.md`. `ModelBook.add/remove/list` match;
`open()` and `test()` take one extra optional parameter each (`budget`,
`progress`) — treated as a compatible extension, as in the runner review.
`CONTRACTS.md` gives `server.py` no function signatures, only the CLI and
the endpoint table; those are exercised by integration tests instead.

## Proven mistakes

### 1. `view(True)` / `view(1.0)` leaks seat 1's secrets — Medium — **fixed**

`src/pactbreaker/views.py:119-121` (`view` never calls `_check_seat`),
`views.py:13-20` (`events_for` compares with `in` / `==`). In Python
`True == 1` and `1.0 == 1`, so `view(game, True)` returns seat 1's
reserve, `armies_due`, open talk, private events and pact stakes, and
`events_for(events, True)` returns events addressed to seat 1.
Example: a private message `visible_to=[0, 1]` and seat 1's reserve are
both in `json.dumps(view(g, True))`. Not reachable over HTTP (the seat
comes from an int token key), but any other caller of `view` is.
Test: `test_view_rejects_bool_and_float_seats`,
`test_events_for_treats_bool_and_float_seats_as_outsiders`.
Fix (done): `view` raises `ValueError` for bool/non-int seats (any `int`,
including out of range, stays the outsider view — see "Unclear contracts");
`events_for` treats a non-int seat as an outsider (public events only).

### 2. `view()` returns live event dicts — Medium — **fixed**

`src/pactbreaker/views.py:108` — `events_for` returns the same dict
objects from `game.events` (pacts, open talk and the order were deep-copied
in an earlier hunt; events were missed). Mutating
`shown["events"][0]["data"]["text"]` rewrites the game's history.
Test: `test_view_events_are_copies_not_live_history`.
Fix (done): `_copy_event` copies the event dict, its `visible_to` list and
deep-copies only its `data` payload — a copy, without deep-copying the
whole game state on every `view()` call.

### 3. Replacing a person seat leaves their token valid — High — **fixed**

`src/pactbreaker/server.py:1027-1041` (`_host_replace` never touches
`record.seat_tokens`). Example (real server): person seat 0, bot seat 1;
host replaces seat 0 with a bot, then the old seat token still gets
`GET /api/games/ID` — and because the game now has no person seats,
`GameRecord.minds_open()` flips to `True`, so the old token receives the
*spectator* view (all reserves, all events) and the live stream.
`act` is refused by the runner (no longer a person), but reading is not.
Test: `test_replace_revokes_old_person_token_view`,
`test_replace_revokes_old_person_token_live`.
Fix (done): `record.seat_tokens.pop(seat, None)` in `_host_replace` (the
new spec is never a person), and `Hub.close_seat` drops live streams
opened with that token. Tests:
`test_replace_revokes_old_person_token_view`,
`test_replace_revokes_old_person_token_live`,
`test_replace_closes_an_already_open_stream`.

### 4. A refused fork still stores a new save — Medium — **fixed**

`src/pactbreaker/server.py:1020-1024` calls `store.fork()` before
`_register` (line 824) calls `_budget_for`, which rejects a cloud seat
without `cloud_requests`. Example: cloud-model game created with
`cloud_requests: 5`; `POST .../fork {"event_no": 2}` without
`cloud_requests` answers 400, yet `GET /api/games` grows from 1 to 2 —
an unopened fork that can later be opened with a budget.
Test: `test_fork_without_cloud_budget_stores_nothing`.
Fix (done): `_host_fork` calls `_budget_for(record.seats, cloud_requests)`
before `store.fork`, like `_post_games` does before `store.create`.

### 5. A refused create can store a game — Medium — **fixed**

`src/pactbreaker/server.py:710, 720-722, 824-825` — `_post_games`
resolves the models, then `store.create`, then `_register` resolves the
models *again*. If the second resolve fails (model removed between the
two, or any other transient failure), the create answers 400 but the
game is already stored and listed. The hunt test pinned "refused create
stores nothing" only for a failure of the *first* resolve.
Test: `test_refused_create_stores_nothing_when_second_resolve_fails`
(second `book.open` call forced to fail).
Fix (done): `_post_games` resolves once and passes `runner_seats` (and
its `budget`) into `_register`, which only resolves when no pre-resolved
seats are given. The test now fails the single resolve and checks that
nothing is stored.

### 6. `replace` mutates before persisting — Medium — **fixed**

`src/pactbreaker/server.py:1036-1040` applies `runner.replace`,
`record.seats` and `record.counted`, *then* `store.set_meta`. If
`set_meta` fails the call answers 400, but in memory the seat is already
replaced and `counted` is `False`, while the stored meta still holds the
old seat and `counted: True` — a restart resurrects the old seat as a
counted game. (`_cheat` at 1043-1049 does it the right way round.)
Test: `test_replace_persists_before_mutating_or_rolls_back`
(`Store.set_meta` forced to raise `SaveError`).
Fix (done): `_host_replace` checks and resolves everything first, writes
`set_meta` second, and only then calls `runner.replace` and changes
`record.seats`/`record.counted` (and revokes the token).

### 7. `open` does not restore `cheat` from meta — Low — **fixed**

`src/pactbreaker/server.py:748-751` restores `counted`, `recorded`,
`open_minds` and `seats`, but `_register` (817-830) has no `cheat`
parameter, so a reopened game has `record.cheat == False`. Example:
cheat a person game (seat view becomes the spectator view, `meta.cheat`
is `True`), restart the server, `open` it — the seat view is private
again (`seat: 0`, other player's reserve hidden). `CONTRACTS.md`
(`store.py`) lists `cheat` among the meta written "the moment it
changes", next to `counted`; restoring all but one looks like an
omission, not a decision. Fail-closed, hence Low.
Test: `test_open_restores_cheat_from_meta`.
Fix: add a `cheat` parameter to `_register` and pass
`bool(meta.get("cheat", False))` from `_open_saved`.

### 8. A 5 MB body loses the 413 to a reset — Medium-Low — **fixed**

`src/pactbreaker/server.py:373-386` drains at most `MAX_BODY + 65536`
bytes of an oversized body before answering. A 1 MB + 10 body gets a
clean 413, but a 5 MB body deterministically raises `BrokenPipeError`
on the client (3/3 probes): the socket is closed over unread body data
and the 413 never arrives. Test: `test_huge_body_gets_clean_413`.
Fix (done): drain the declared body first, capped at 16 MB and 10 s
in total (`_DRAIN_MAX`/`_DRAIN_SECONDS`), then answer 413.

### 9. Success answers do not drain an unread body — Low-Medium — **fixed**

`src/pactbreaker/server.py:260-283` (`_json`/`_bytes`) send the answer
without draining, unlike `_fail` (243-249). Handlers that ignore the
body (`pause`, `resume`, `stop`, `cheat`, model test, `DELETE`) leave
it in the socket: the next request on the keep-alive connection is
parsed starting with the body, e.g. `400 Bad request syntax
('{"ignored": true}GET /api/settings ...')` from `BaseHTTPRequestHandler`.
Test: `test_pause_with_body_does_not_bleed_into_next_request`.
Fix: call `_drain_if_unread()` in `_json`/`_bytes` before sending, or
set `close_connection = True` on body-ignoring POSTs.

### 10. Deeply nested JSON gives 500, not a clean 4xx — Low — **fixed**

`src/pactbreaker/server.py:395-411` (`_read_json`) catches `ValueError`
and `UnicodeDecodeError` only. A body nested 10 000 deep raises
`RecursionError` from `json.loads`, which `_route` turns into
`500 internal`. Test: `test_deeply_nested_json_is_a_clean_4xx`.
Fix: catch `RecursionError` alongside the other parse errors.

### 11. `settings/check` leaks `Infinity` into its JSON answer — Low — **fixed**

`src/pactbreaker/server.py:582-604` passes `seats` to
`estimate.duration` without checking finiteness. `1e999` parses to
`inf` (only the literal tokens `NaN`/`Infinity` are rejected), and the
answer is `{"low": inf, ...}` — Python's `json.dumps` writes the bare
token `Infinity`, which strict JSON parsers reject. Test:
`test_settings_check_rejects_non_finite_seat_seconds`.
Fix (done): `estimate.duration` rejects non-finite (and negative) seat
and measured seconds with `ValueError`, which the server answers 400.

### 12. Extra path segments still act — Low — **fixed**

`src/pactbreaker/server.py:933-957` (`_post_game`) dispatches on
`tail[1]` without requiring `len(tail) == 2`, unlike `_get_game`.
`POST /api/games/ID/pause/extra` pauses (200); `/act/extra` reaches
`_act`. Test: `test_host_call_with_extra_segment_is_not_found`.
Fix: require `len(tail) == 2` in `_post_game`.

### 13. Unknown methods bypass the JSON 405 — Low — **fixed**

`src/pactbreaker/server.py:510-530` defines `do_PUT`/`do_HEAD`/… but
`BaseHTTPRequestHandler.handle_one_request` answers an unlisted method
(`FOO`) itself with a 501 HTML page, before `_route` runs. Test:
`test_unknown_method_is_clean_json_405`.
Fix: override `send_error` (or `handle_one_request`) to emit the same
clean JSON error shape as `_fail`.

### 14. Every answer leaks the Python version — Very Low — **fixed**

`Handler` inherits `server_version`/`sys_version`, so every response
carries `Server: BaseHTTP/0.6 Python/3.13.5`. Test:
`test_responses_do_not_leak_python_version`.
Fix: set `server_version = ""` and `sys_version = ""` on `Handler`.

### 15. `ModelBook` mutates memory before `_save` — Medium-Low — **fixed**

`src/pactbreaker/models.py:198-211` (`add` appends, `remove` deletes,
then `_save`). If `_save` fails (disk full), `add` raises but the
model is still in `list()` (a phantom), and `remove` raises but the
model is gone from memory while the file still holds it — a "removed"
model, key included, resurrects on the next load. Test:
`test_modelbook_save_failure_leaves_memory_matching_file`
(`os.replace` forced to fail).
Fix: build the new entry list, `_save` it, and only then assign
`self._entries` (or roll back on failure).

## Checked, not called a mistake

- Tokens: 32 random bytes, `hmac.compare_digest`, seat taken from the
  token never from the body, tokens checked per-game in `_caller_of`
  (a token for another game is `none` here). Act: stale number → 409,
  host token → 403, extra action fields rejected by the engine.
- Visibility: `minds_open` gating in `_game_view` and `_allowed`
  (seat → `events_for`, host → public only, text/thinking/diary →
  people seats only when minds are open); export is admin-only while
  running and seat/host only once over; report is host-only and only
  with minds open; `Host` check rejects non-IP/non-localhost names;
  no CORS headers; unknown paths answer JSON 404.
- `views`: `facts` rejects bad seats (pinned); out-of-range *int*
  seats in `view` are a safe outsider view (the host sentinel relies
  on it); private message/pact/reserve markers stay hidden in the
  passing pins; `ModelBook.list()`/`repr()` never show keys.
- `ModelBook`: `add` validation, unknown-id `RuleError`, `_load`
  coercion of a damaged file → `corrupt_book`; `test()` verdicts
  contain only fixed words and numbers.
- `_seat_spec` is used for create, open and replace alike; cloud
  seats are rejected without `cloud_requests` before any save in
  `_post_games`; `_open_saved` holds the server lock over
  find/load/register.

## Not proven — separate list, do not act on these yet

- Runner status `message` can carry `repr(exc)`
  (`runner.py:180, 297`) — **fixed** server-side: `Handler._filter_status`
  leaves the message intact for host (and admin) callers, while seats
  and spectators get only the state and a short fixed text, in the
  stream as well as in direct status answers. `Runner.status()` itself
  is unchanged. Test: `test_status_message_is_fixed_for_seats_but_full_for_host`.
- `_host_stop` sets `record.stopped` outside `record.lock`, unlike
  the claim in `_host_continue` — a stop/continue race was not
  reproduced deterministically.
- `_admin_token`: two `GameServer`s created concurrently on the same
  data dir could generate different tokens and overwrite each other;
  not reproduced (sequential creation reuses the file correctly).
- `_stream` replays buffered text pieces without applying the
  `after=` filter (text records have no event number); whether
  `after` should apply to text is unclear.
- `_host_fork` copies `meta["cheat"]` via `store.fork` but, like
  `_open_saved`, does not restore it; whether a fork should inherit
  a cheat is a contract reading, so only `open` is claimed above.
- `_post_import` forwards `str(SaveError)` (`server.py:924`); the
  caller is admin-only and supplies the save itself, so no
  third-party secret was shown to leak.
- `_record_if_over` marks `recorded` in memory before `set_meta`;
  a `set_meta` failure there could re-record after a restart.
  Not probed (requires a failing store during a game-over publish).
- `ThreadingHTTPServer` has no connection-rate cap; a slow reader is
  dropped by the bounded hub queue and the game thread is separate,
  but "many at once" at the socket level was not load-tested.
- `ModelBook._load` accepts duplicate ids and coerces odd types
  (`slots: "2"`, `cloud: 1`); no security effect was shown.

## Unclear contracts and how I read them

- `views.view` with an out-of-range *int* seat: read as an outsider
  view, because the existing test pins `view(g, 99)` and the server
  uses `len(players)` as the watching-host sentinel. `facts` stays
  strict. Finding 1 therefore claims only bool/float (which alias a
  real seat), not large ints.
- `ModelBook.open`/`test` extra optional parameters (`budget`,
  `progress`): read as compatible extensions of the contract
  signatures, matching the runner review's treatment.
- Cheat persistence on `open`: inferred from `CONTRACTS.md` listing
  `cheat` in the meta written "the moment it changes" alongside
  `counted`/`recorded`/`open_minds`, all of which `open` restores.
