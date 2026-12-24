# Attack review, round 16, part A (access)

Second reader, back end only, never `src/pactbreaker/web`. Subjects, from
`docs/PLAN.md` §§2–3 and all of `docs/CONTRACTS.md` (read first, then
`src/pactbreaker/model.py`, then `src/pactbreaker/server.py` line by line):
who may see and do what on the server. Every address `server.py` answers
against every kind of caller — admin, host, each seat, a watcher with and
without minds, somebody without any link, a link of another game, and an
old link that was replaced, freed or ended — checked against a real
`GameServer` on port 0. Secrets hunted in every answer: model and bot
names, personalities, thoughts, notes, secret pacts, private talk, dice
keys, tokens, paths. Then rooms and seats (joining twice, two joins at
once for the last seat, a room code after the start, leaving and coming
back), then live connections (a seat replaced or whose link ends while
connected, an event arriving while the connection opens).

Method: throwaway probe scripts under a 30 s hard limit, then the
committed suite in `tests/test_attack_review_16a.py` (20 tests, every
one `@pytest.mark.timeout(30)`, slowest 2.49 s, port 0 only, live streams
read with socket timeouts and never to their end). A suspicion became a
finding only when a test proved it through the real code. Nothing in
`src/` was changed.

## Findings

**None.** No proven mistake was found, so there are no
`pytest.mark.xfail(strict=True)` tests. Nothing is padded: the round is
clean on the subjects above as far as this reader could prove.

## The address table (as probed)

Admin-gated calls (`_admin()` in `_dispatch`, before the handler runs)
answer 200 only to the admin token; host, seat, watch, none, other-game
and bad tokens all get 403. Public calls answer the same to everyone.
Game-scoped calls resolve the caller per game (`_caller_of`), so a token
of another game answers exactly like no token. The game-scoped matrix
was exercised with all nine caller kinds (host, seat 0, seat 1, watch,
none, admin, other-game host, other-game seat, bad token):

| Address | host | seat | watcher (no minds) | watcher `minds` | none / admin / other game / bad |
|---|---|---|---|---|---|
| `GET /api/games/ID` | 200, own view | 200, own view | 200, outsider view | 200, outsider (people play) / spectator (no people) | 403 |
| `GET …/live` | 200, own numbering | 200, own numbering | 200, public only | as above | 403 (404 on a closed game) |
| `GET …/thoughts` | 403 minds closed, 200 open/over | same | 403 until over | 200 only if no people | 403 |
| `GET …/interviews` | 409 until over, 200 after | same | same | same | 403 |
| `GET …/report` | 403 minds closed, 200 open/over | 403 always | 403 always | 403 always | 403 |
| `GET …/export` | 403 until over, 200 after | 403 until over, 200 after | 403 always | 403 always | 200 admin only (running or over) |
| `POST …/act` | 403 | 409 stale / 400 bad action / 200 | 403 | 403 | 403 |
| `POST …/pause, /resume, /stop, /continue` | 200 | 403 | 403 | 403 | 403 |
| `POST …/fork` | 409 `still_secret` with people, minds closed | 403 | 403 | 403 | 403 |
| `POST …/replace`, `/free`, `/watch` | 200 (bad bodies 400) | 403 | 403 | 403 | 403 |
| `POST …/cheat` | 200 | 200 | 403 | 403 | 403 |
| `POST …/speech` | 404 speech off, 200 own message | 404 for others' messages | 403 | 403 | 403 |

Public (no token needed): `GET /api/settings`, `GET /api/scoreboard`,
`GET /api/habits`, `GET /api/speech` (non-admin gets only `{"on"}`),
`POST /api/settings/check`, `POST /api/odds`, `GET /api/rooms/CODE`,
`POST /api/rooms/CODE/join`, static `GET /…` from `web/` only.
Admin only: `GET/POST /api/models`, `DELETE /api/models/ID`,
`POST /api/models/find`, `POST /api/models/ID/test`, `GET/POST/DELETE
/api/maps…`, `GET/POST /api/games`, `POST /api/games/ID/open`,
`POST /api/world`, `POST /api/import`, `GET/POST /api/speech…` (changes),
`GET/POST /api/series…`, `DELETE /api/series/ID`. Any other method is
405, any other path 404, a bad `Host` header 403.

## Checked and sound

1. **Secrets in views.** A private message and its reply, and a secret
   ceasefire offer/acceptance, reached only the two parties in every
   view, the act answers, and the live streams of host, third seat and
   watcher; outsiders saw only the public `talked` event, no pact, and
   gap-free event numbers 1…n for them alone. A secret pact got the
   pair-encoded odd id (5 for seats 1–2 in a 3-player game), not a
   global secret count.
2. **Minds.** With `open_minds`, a watcher stayed an outsider (seats
   without model/personality/bot, thoughts 403) both with and without
   `{"minds": true}` while a person plays; in a bot-only game
   `{"minds": true}` opened bot names and thoughts, without it they
   stayed hidden. A seat's cheat opened the spectator view for the
   people but not for a watcher created before it. Bot names that
   reveal who plays (`GreedyBot`/`traitor`) were renamed to plain
   names (`Ada`) at creation, in views and in forks.
3. **Fog.** Host armies were all `null`, a seat saw only its own and
   neighbouring counts, `clear_to` never appeared in views or streams,
   and a seat's live replay matched its view exactly (host: no rolls).
   `POST …/act` accepts only the caller's visible event count: the real
   count and visible+1 get 409, the visible count passes the stale
   check and is refused by the engine instead.
4. **Tokens and restart.** Other-game, bad, replaced, freed and
   ended-watch tokens all get 403. After a restart the old seat, host
   and watch tokens restore the game paused; a seat freed before the
   restart stays free; admin `open` rotates all tokens (old ones 403,
   a second `open` 409). Watch creation replaces the old token, and
   `{"off": true}` ends it.
5. **Rooms and seats.** `open_seats` start free; joining twice or
   joining a bot seat is 409/400; two joins at once for the same seat
   gave exactly one 200 and one 409; joining after the placements and
   freeing/rejoining mid-game worked, the old token died, and the
   in-game player names stayed the ones the other seats were told.
   Forking with another game's `seat_token` kept nobody; with a real
   one it kept exactly that seat, freed the others into the new room
   code, and kept the hidden player names.
6. **Live connections.** Replay matched the caller's view, `?after=5`
   started at event 6, a public `turn_ended`/`turn_started` arriving
   mid-stream was sent exactly once, a private reply was not sent to a
   third seat, and streams of a replaced seat and of an ended watch
   link closed by themselves.
7. **Finished and odd input.** After a round-limit finish: export for
   host/seat/admin, report host only, thoughts and interviews for the
   watcher too, act refused. Bool/float/string `number`, an extra
   `seat` field in an action, bad or negative `live?after`, negative or
   bool `event_no`, non-bool watch flags, and garbage import bodies all
   gave clean 4xx and changed nothing.
8. **Speech.** With a fake speech server, a party could speak its own
   private message (the fake server received exactly its text), a
   non-party seat and the host got 404, and a watcher 403; the admin
   view of speech settings showed `has_key` only, never the key.

## Unproven suspicions (not findings)

- **Three-letter prefixes in `_hide_who_plays`** (`server.py:1304`
  requires `len(part) >= 4`): a seat named `Gre` for the greedy bot or
  `Pac` for the pacifist is not renamed, and three letters uniquely
  hint at the bot. Deferred in round 15B as possibly deliberate; no
  contract states a length threshold, so it is noted, not asserted.
- **Two watch creations at once**: the hash is set under `record.lock`
  but `close_watch` and the vault save run after the lock is released.
  `_save_watch` re-reads the current hash, so the final vault matches
  the record, but the earlier caller can be handed a superseded token
  and a fresh stream can be closed by the other call's `close_watch`.
  Not proved end-to-end (needs a widened race window); availability,
  not a secret leak.
- **`_get_room` fallback** when a restore fails (damaged save or a
  model that is gone): the free-seat list is read from the stored meta
  seats, whose names a foreign save may not have hidden. Restore
  normally hides them first; the fallback was not triggered with a
  revealing save.
- **`_host_free` catches only `SaveError`** from `set_meta`; a
  different exception would leave the seat freed in memory but its
  token hash in the vault. No trigger found.
- **`continue`/`resume` with a new `cloud_requests` when the budget
  is not used up** is ignored (`_host_continue` only extends when
  `_needs_budget`); `docs/CONTRACTS.md` §server speaks of bringing a
  new limit when the budget is used up, so this reading is left as is.
- **Joining a room after the game is over** (and mid-game free/rejoin)
  is allowed — no prohibition in PLAN.md or CONTRACTS.md was found,
  and reconnect is the stated purpose, so it is treated as intended.

## Suite result

`tests/test_attack_review_16a.py`: **20 passed** in about 8.8 s,
slowest single test 2.49 s (every test `@pytest.mark.timeout(30)`).
Together with `test_server_web.py`, `test_server_review.py`,
`test_fog_server.py` and `test_hunt.py`: **123 passed**. No `src/`
file was changed; the only files added are this report and the test
file.
