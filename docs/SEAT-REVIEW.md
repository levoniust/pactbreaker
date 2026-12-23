# Seat review: `llm/protocol.py`, `llm/seat.py`, `llm/connect.py`

Second reader, line by line, against `docs/PLAN.md` §§2–3 and
`docs/CONTRACTS.md`. Every item in "Proven mistakes" was proved with a
test in `tests/test_seat_review.py` playing through the real code (a
real `Game`, or a real HTTP server on port 0), then fixed in
`src/pactbreaker/llm/protocol.py` or `connect.py` (`seat.py` needed no
change) and the test un-marked. Passing tests in the same file pin
behaviour that was checked and found correct. Nothing else is claimed
as a mistake: the rest is under "Not proven / checked, no mistake".

Signatures in `CONTRACTS.md` (§§ `llm/protocol.py`, `llm/seat.py`,
`llm/connect.py`) all exist as written, apart from one backward-compatible
extra keyword: `ChatModel.__init__` also takes `budget=None` (already
used by `models.py`).

Result after fixes: all tests in `tests/test_seat_review.py` pass
(9 findings below, each fixed and its xfail removed). Prompt growth
from the fixes, measured against the pre-fix prompt on the same real
game: attack +143 characters, move +62, turn +43, the other kinds
unchanged.

## Proven mistakes

### 1. Offer examples include stakes/sweeteners that the game has switched off — Medium — fixed

`src/pactbreaker/llm/protocol.py:786-797` (`_offer_examples.terms`) pops
`"stakes"` / `"sweeteners"` from `extra` only when that feature is on,
then `out.update(extra)` re-adds them when the caller passed them
explicitly. The first and joint-target examples always pass them.

Example (real game, `stakes=False`): the prompt shows

```
{"to":1,"terms":{"kind":"ceasefire",...,"sweeteners":{"0":1,"1":0},"stakes":{"0":1,"1":1}},"sources":[...]}
```

and `Game.act` refuses it: `stakes_disabled`. With `sweeteners=False`
the first example is refused with `sweeteners_disabled` (and its
`sources` also no longer matches the terms). This hits the `snake_pit`
preset (`stakes=False, sweeteners=False` in `settings.py:237-242`),
where the first example even shows `sources: []` against
`stakes {"0":1,"1":1}`.

Fix: discard, don't just skip, the disabled keys in `terms()` (or build
the amounts only from enabled features), and only mention a stake /
sweetener in the example caption when that feature is on.

### 2. `end_turn` is refused for kind `attack`, although the engine allows it — Medium — fixed

`src/pactbreaker/llm/protocol.py:432-448` (attack form allows only
`diary`, `attacks`, `message`, `offer`, `end_attacks`), `:318-331`
and `:358-361` (actions form), `:387-391` (direct form). All three
reject `{"diary": ..., "end_turn": true}` and
`{"attacks": [...], "end_turn": true}`.

`src/pactbreaker/engine.py:350-353` accepts `end_turn` in ATTACK or
MOVE, and `engine.py:644-647` lists it in `allowed()` for ATTACK. The
pretend model in `tests/pretend_llm.py:424-425` ends quiet attack
phases this way. A model that does so is refused, retries, and on a
second refusal falls back — for a decision that is a plain end of turn.

Fix: allow `end_turn` in the attack form (direct, actions list and
`attacks` + flag), as a final action after any attacks/talk, and say
so in the attack prompt.

### 3. A lone message/offer is refused for `attack` and `move` — Medium — fixed

`src/pactbreaker/llm/protocol.py:436-440` (attack form: missing
`attacks`), `:449-467` (move form: missing `move`), `:358-364`
(actions shape rules). `{"diary": ..., "message": {"to": 1, ...}}`
for kind `attack` or `move` is a `BadAnswer`.

The engine accepts `message`/`offer` in REINFORCE, ATTACK and MOVE
(`src/pactbreaker/engine.py:562-590`), and the `turn` kind explicitly
allows talk alone ("You may send a message or offer without
`placements`", `protocol.py:834-836`). The attack/move prompts say
"Optionally add talk before the attacks/the move, as in turn".
Talk alone is safe: a message opens talk and the runner drops the
rest of the answer anyway. A model that wants to negotiate before
attacking/moving, and sends only the talk twice, falls back and loses
the rest of the phase.

Fix: accept a talk-only answer for `attack` and `move` (direct and
actions forms), like `turn`.

### 4. `null` for optional fields the engine treats as absent is refused — Low — fixed

`src/pactbreaker/llm/protocol.py:178-181` (`_terms` calls `_mapping`
on a present `stakes`/`sweeteners`, so `null` is "must be an object"),
`:140-142` (end_pact form allows only `kind`/`pact_id`/`secret`),
`:241-242` (`advance` must be an int). The engine treats `null` as
absent: `pacts._amounts` returns `{}` for `None`
(`src/pactbreaker/pacts.py:49-52`), `check_terms` ignores a `null`
`rounds`/other-kind field (`pacts.py:149-154, 163-164`), and
`_act_attack` ignores a `null` `advance`
(`src/pactbreaker/engine.py:408-410`). `parse` itself already treats
some `null`s as absent (accept `terms`, move `end_turn`, reply
`text`).

Example: `{"offer": {"to": 1, "terms": {"kind": "ceasefire",
"rounds": 2, "stakes": null, "sweeteners": null}, "sources": []}}`
is refused by `parse` and accepted by `Game.act`.

Fix: in `_terms`, `_attack_from` and the end_pact branch, treat a
`null` optional field exactly like a missing one.

### 5. The prompt never says how many messages this turn has used — Low — fixed

`src/pactbreaker/llm/protocol.py:1201-1257` (`request`) renders the
board, regions, players, pacts, facts, recent events and messages,
but never `view["turn"]["messages"]` / `["public_messages"]`, although
`views._turn_dict` supplies both for the active seat
(`src/pactbreaker/views.py:82-87`). Two views differing only in
`messages: 0` vs `6` produce byte-identical prompts. `instructions`
states the total limit; nothing states what is left. At the limit the
model's first attempt is refused by the engine and only the single
retry (with the engine error) can fix it.

Fix: render the used/remaining message and public-message counts in
`request` (from `view["turn"]`, gated on the active seat). Note the
offer count cannot be shown the same way: `views._turn_dict` does
not include `turn.offers_made` — see "Not proven".

### 6. A pending message appears twice in the MESSAGES section — Low — fixed

`src/pactbreaker/llm/protocol.py:1077-1097` (`_message_lines`):
events are deduplicated by event number, then every entry in
`turn.open` is added again under a different key
`("open", kind, id)`. Only the reply/answer case excludes the open
entry (`:1092-1096`), so for other kinds the event and its open entry
both appear. Example (real game, seat 0 sends a message in ATTACK):
`request(..., "attack", [])` contains `json.dumps("second secret")`
twice. A public message duplicates once per open entry.

Fix: deduplicate open entries against events by `(kind, id)` (and
recipient for public messages), not by event number alone.

### 7. An empty `supported_efforts` list makes every `ask()` crash — Medium — fixed

`src/pactbreaker/llm/connect.py:203-217` (`efforts`) caches any list,
including `[]`. `ask()` then calls `nearest_effort(self.effort, [])`
(`connect.py:249-255`), which raises `ValueError` — not
`Offline`/`TooSlow`/`Refused`. The empty list is cached, so this is
permanent for that `ChatModel`: the seat falls back with "program
error" on every decision, instead of using the fallback levels the
docstring promises ("else the default levels").

Example: a `/models` entry with `"supported_efforts": []` makes
`ChatModel(...).ask(MSG, timeout=5)` raise `ValueError: no effort
levels supported`.

Fix: treat an empty (or all-non-string) `supported_efforts` list like
a missing one and cache `_FALLBACK_EFFORTS`; or catch `ValueError`
around `nearest_effort` in `ask` and use the fallback levels.

### 8. Plain-JSON `choices` that is not a list crashes instead of `Offline` — Low — fixed

`src/pactbreaker/llm/connect.py:420-432` (`_read_plain_json`) does
`choices[0]` guarded only by `isinstance(choices[0], dict)`. With
`"choices": {"message": ...}` this raises `KeyError`, with
`"choices": 123` a `TypeError`. The streaming path handles the same
shape gracefully (`connect.py:347-350`). `ask` is documented to raise
only `Offline`/`Refused`/`TooSlow` for a bad server.

Fix: require `isinstance(choices, list)` before indexing, else raise
`Offline`, as for a non-dict top-level value.

### 9. `ask()` ignores its timeout while fetching `/models` — Medium — fixed

`src/pactbreaker/llm/connect.py:462-469` (`_get_json`) uses a fixed
`timeout=30`. `ask()` calls `self.efforts()` before sending the
request (`connect.py:249-253`), so the first ask on a `ChatModel`
can wait up to 30 s for `/models` regardless of the caller's
`timeout` (and holds a slot meanwhile).

Example: `/models` delayed by 1.2 s, `ask(MSG, timeout=0.3)` returns
successfully after 2.0 s instead of raising `TooSlow`. (The chat
stream itself, including endless thinking, does hit the deadline —
pinned by a passing test.)

Fix: one deadline for the whole `ask` (after taking a slot): the
efforts fetch gets the remaining time and a timeout there raises
`TooSlow`, and the chat request gets only the remaining time too.

## Checked, no mistake

- `seat.py` itself: no proven mistake. Accept-with-repeated-terms
  comparison (subset, zero-omission, border order) is correct against
  real open entries; wrong-id retry, `Offline` propagation,
  `TooSlow`/`Refused` retry-once, and single-attempt-on-`error`
  behave as `CONTRACTS.md` specifies.
- Refusal-reason feedback: `parse` reasons use `repr()` for string
  values and numbers only (e.g. `unknown action type ...`), and the
  engine's reasons are numbers / repr'd values. A newline in a bad
  action type stays escaped in the retry prompt (passing test), so a
  refused answer cannot smuggle a new prompt line back to the model.
- Numbers that agree with the engine: dice counts, reinforcement
  divisor/minimum, region bonus (half, rounded up), escalation,
  message/public/offer limits, Black Death share ("50% of the best
  chance"), idle turns, plague first/growth, Final Plague round and
  growth, domination share, `armies_due`, and "last round =
  current round + `rounds`" in the offer prompt.
- Secrets: rival text is JSON-quoted in prompts (checked once-only
  for reply/answer), dice rolls are dropped from `_recent_lines`,
  and `request` renders only what `views.view`/`facts` already
  filtered. No secret leak was proved in the three files.
- A model that thinks forever in the stream: `_read_chunk` re-checks
  the deadline, so an endless reasoning stream raises `TooSlow`
  (passing test); an empty answer (thinking ate `max_tokens`) becomes
  a `BadAnswer` and falls back, as `PLAN.md` §5 requires.

## Not proven — do not treat as findings

- `connect.py` stream/plain error objects embed `obj["error"]`
  unrepr'd in the `Offline` message, unlike the repr'd JSON errors
  nearby. A server returning an error string with a newline would
  put that newline in a retry prompt. Proved only that the exception
  string can contain a newline; the source would be the model
  server itself, not a rival, so no player-vs-player leak was shown.
- `_server_limit` replaces the shared semaphore under lock, but
  `sem.acquire()` happens after the lock is released, so a model
  created concurrently with an in-flight ask could briefly exceed
  the smaller limit. Not reproduced deterministically.
- A shared `LlmSeat` called from two threads would race
  `last_*`/`diary`; the `Runner` calls `decide` serially per seat
  from its game thread, so no real path was shown.
- The unconditional `end_pact` example uses `pact_id: 0`, which a
  fresh game refuses. The examples are labelled "invented numbers,
  not advice" and an existing test excludes it; whether examples
  must always be copyable is a contract reading, not proved.
- `efforts()` can return non-string entries (e.g. `[123]`);
  `nearest_effort` then sends a non-string effort. No real server
  was shown refusing it.
- `views._turn_dict` omits `turn.offers_made`, so no protocol fix
  alone can show the offer budget (see finding 5). Outside the
  three files in scope.
- `_table`'s shared-border fallback `[mine, mine + 1]` when the two
  seats share no border edge could name an invalid border. No real
  game with two non-adjacent living seats was built to prove it.
