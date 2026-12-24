# Attack review, round 18, part A (worlds, maps and settings)

Second reader, back end only, never `src/pactbreaker/web`. Subjects:
`worldgen.py`, `maps.py`, `worldmap.py`, `settings.py` (and `estimate.py`
where settings feed it), and the addresses of `server.py` that use them:
`GET /api/settings`, `POST /api/settings/check`, `POST /api/world`,
`GET/POST /api/maps`, `DELETE /api/maps/ID`, and `POST /api/games` with a
drawn map or a world code. Read first: `docs/PLAN.md` sections 2 and 3,
all of `docs/CONTRACTS.md`, then `src/pactbreaker/model.py`. Only the
findings of `docs/ATTACK-REVIEW-17A.md` and `docs/ATTACK-REVIEW-17B.md`
were read. No `src/` file was changed.

Method: throwaway probes under a 30 s hard limit (worldgen sweeps over all
four shapes and many sizes, regions and player numbers; random-value
fuzzing of `settings.check`/`make`, `worldgen.generate` and
`maps.check_map`; real `GameServer`s on port 0), then the committed suite
`tests/test_attack_review_18a.py`: 61 tests, every one
`@pytest.mark.timeout(30)`, slowest 0.19 s. A suspicion became a finding
only when a strict xfail test proves it through the real code.

## Suite result

`tests/test_attack_review_18a.py`: **51 passed, 10 xfailed (strict)**.
With `--runxfail` all ten fail on their assertions. Together with
`tests/test_worldmap.py`, `tests/test_settings.py` and
`tests/test_maps.py`: **188 passed, 10 xfailed**. The full
`tests/test_worldgen.py` runs longer than the 30 s probe limit, so a
subset was run (`-k "encode or decode or fairness or determin"`:
54 passed).

## Findings

### 1. `check_map` crashes on an empty `lands` list instead of reporting it

`src/pactbreaker/maps.py:390` (`check_map`, connectivity walk):

```python
if polygons is not None and all(polygons):
```

`all([])` is `True`, so with `lands == []` the walk starts at land `0`,
which does not exist, and `check_map` raises `KeyError: 0` instead of
returning `["the map needs at least 6 lands, got 0", ...]`.

Example (proved, `test_check_map_empty_lands_returns_problems_not_crash`
and `test_server_empty_lands_map_gets_400_not_500`):
`check_map({"name": "X", "lands": [], "regions": [{"name": "R"}],
"sea": []})` raises `KeyError`. Through the server, `POST /api/maps`
with that body answers **500** `internal`, not a 400 with a plain
reason, because `Handler._post_maps` (`server.py:1155`) calls
`check_map` before its `try`/`except ValueError`. `MapBook.save` and
`_own_map` share the crash. **Severity: low** — admin-only endpoint, no
data lost, the server stays up, but a trivially damaged map gets a
server error instead of a refusal in plain words. Fix: require a
non-empty list before the connectivity walk, e.g.
`if polygons and all(polygons):`.

### 2. `_overlaps` calls lands that only touch a neighbour "overlapping"

`src/pactbreaker/maps.py:70-76` (`_crosses`) and `:211-231` (`_overlaps`).
`_crosses` promises a *proper* crossing, "never at a shared endpoint",
but with `a == d` (a shared endpoint) it returns `True` whenever both
other endpoints lie on the positive side of the other segment's line.
`_overlaps` then reports an overlap for polygons whose interiors are
disjoint.

Example (proved, `test_check_map_adjacent_lands_sharing_a_border_are_not_overlap`):
take territories 0 and 5 of
`worldgen.generate(Settings(shape="continent", territories=30, regions=6, players=4),
encode(..., 1))` — Voronoi cells sharing one polygon segment (a closed
border, not a playable edge). A grid sample shows 970 points strictly
inside territory 0 and 0 of them strictly inside territory 5, yet
`check_map` on a drawn map using those two polygons as lands reports
`lands 0 and 1 overlap`. **Severity: low** — the error is a false
refusal: some valid hand-drawn maps (jagged borders whose shared
segment ends meet in the unlucky orientation) cannot be saved or played,
while truly overlapping lands are still caught. Fix: in `_crosses`,
return `False` when any cross product is exactly zero (endpoint or
collinear contact is not a proper crossing); `_is_simple` keeps
rejecting pinched polygons through the vertex/edge logic, and
`_overlaps` still catches real overlaps by vertex-inside.

### 3. Names that differ only by surrounding spaces pass `check_map`, then become identical

`src/pactbreaker/maps.py:311-314` and `:362-366` (`check_map` duplicate
detection compares the raw strings), while `world_from_map`
(`:435`, `:444`) strips every name before building the `WorldMap`.

Example (proved, `test_check_map_duplicate_name_after_stripping_is_flagged`
and `test_server_refuses_strip_duplicate_map_for_a_game`): a land named
`" L00 "` next to one named `"L00"` passes `check_map`, and
`world_from_map` produces two territories both named `"L00"`
(`fairness` then reports "territory names are not unique"). The same
holds for regions. A game started on such a map is created with HTTP
201. **Severity: low** — players and LLMs see two lands with the same
name and can address the wrong one. Fix: compare stripped names in
`check_map` (the same normalisation `world_from_map` applies).

### 4. `check()` does not type-check three of the eight bool settings

`src/pactbreaker/settings.py:442-444` checks `secret_pacts`, `stakes`
and `sweeteners`, and `black_death` and `pacts` are checked elsewhere,
but `talk_question`, `fog` and `interviews` are never checked.

Example (proved, `test_settings_check_rejects_non_bool_flags` and
`test_server_rejects_non_bool_interviews_setting`):
`settings.check(Settings(interviews=1))`, `check(Settings(fog="yes"))`
and `make(interviews=1)` all return no problems, and
`POST /api/games` with `"interviews": 1` answers 201. Downstream the
values are not interchangeable with booleans: `server.py:2515` treats
`interviews=1` as *off* (`is not True`), while `fog="false"` is truthy
and turns fog *on* in `engine.py:79`/`views.py:198`. **Severity: low** —
the game still starts and plays, but a host can set a flag to a value
the check accepts and get the opposite of what the value reads as.
Fix: add the three names to the bool loop at `settings.py:442`.

### 5. `MapBook` loads semantically damaged files at start, then `list()` crashes

`src/pactbreaker/maps.py:467-490` (`MapBook.__init__` keeps any JSON
object whose file name is 16 hex digits; only unparseable JSON is
skipped), and `:528-536` (`list()` does `len(data.get("lands") or [])`).

Example (proved, `test_mapbook_skips_semantically_damaged_files_at_start`):
a hand-damaged file `0123456789abcdef.json` containing
`{"name": "Bad", "lands": 123, "regions": []}` is loaded, and
`book.list()` raises `TypeError: object of type 'int' has no len()`, so
`GET /api/maps` answers 500 until the file is removed by hand. This
contradicts the module docstring: "A damaged file on disk is skipped at
start, never fatal." **Severity: low** — the server stays up and other
endpoints work, but one damaged file takes the whole map list down.
Fix: skip files that fail `check_map` in `__init__` (and/or guard
`list()` against non-list `lands`/`regions`).

## What was tried, and what came out

1. **World generation.** Sweeps over all four shapes; sizes 12–60
   (step 4, plus 12/24/30/48/60, regions 1–60 including 60/60, players
   2–6) and many seeds. Every accepted combination (players needing at
   least 3 lands each, as `settings.check` requires) passed
   `worldmap.validate` and `worldgen.fairness`: connected, minimum
   degree at least 2, regions in one piece and balanced within 2,
   every land edge sharing a polygon segment, sea edges a subset of
   edges, territory centres inside their polygons. Names were pairwise
   clearly different (first two letters differ, edit distance > 2).
   Same settings + code gave the same world in-process and in a new
   process (SHA-256 of `world.to_dict()` identical); `generate` with a
   fresh seed stores a code that reproduces the world. Bad settings
   (territories 11/61, players 1/7, regions above territories, unknown
   shape) raise `ValueError`. `fairness` never raised on malformed
   worlds. The one unfair result seen was 6 players on 12 territories —
   a combination `settings.check` refuses before `generate` is ever
   called (see Remarks).
2. **World codes.** Round-trips (including a negative seed) are exact.
   Empty, truncated, extended, wrong-prefix, non-string and crafted
   payloads (wrong version, bad seed type, unknown setting) are refused
   with `ValueError`. `decode` does accept wrong-typed values for
   *unrelated* settings (e.g. `players: "x"`), but `generate` discards
   the decoded settings and uses the caller's, which the server has
   already checked — see Remarks.
3. **Drawn maps.** Border detection matched its spec: shared borders
   need at least 2 units (1.9 rejected, 2.0 accepted), a 0.4 gap counts
   (tolerance 0.5), 0.6 does not, a point touch is not a neighbour,
   subdivided shared edges still count. `check_map` flags duplicates
   (exact), overlaps, disconnection, NaN coordinates, self-crossing and
   too-small polygons in plain words; a bowtie is refused (reported as
   "too small", because its signed area is 0 — the refusal is right,
   the wording is not). Duplicate sea routes are deduplicated silently
   by both `check_map` and `world_from_map`. Disconnected *regions*
   are accepted, as an existing test expects. `MapBook` save/get/remove
   are copy-isolated, concurrent saves of 40 maps produced 40 unique
   ids, deleting a saved map while a game on it runs leaves the game
   playable to the end, and the 201st map is refused. A lone-surrogate
   name raises `UnicodeEncodeError` from `save`, which is a
   `ValueError` subclass, so the server still answers a clean 400.
4. **Settings.** `SPECS` covers every `Settings` field exactly once, in
   order, with the dataclass defaults; `describe()` is JSON-ready.
   Every preset with every player count (2–6) is either accepted with
   `check() == []` or refused with a reason in plain words (quick/duel
   refuse 5–6 players on their 12-land map). Every int/float/choice
   field was probed at minimum−1, minimum, maximum, maximum+1, and with
   wrong types, NaN and infinity: all refused except the three bool
   flags of Finding 4 and unused numbers (e.g. `effort_share` with the
   Black Death off, `escalation_every=0` with escalation off), which
   the engine guards. Contradictory pairs (pacts on with messages off,
   public above total, `round_limit` ending with limit 0, no Final
   Plague and no round limit, escalation on with `every`/`amount` 0,
   `domination_share` 0 or 1.1 under domination) are refused; harmless
   pairs (`duel_handicap` above the starting pool, `start_armies` 50
   with `late_bonus` 20) are accepted and play to the end by bots.
   Presets and seven extreme accepted settings finished whole bot
   games with a winner. `estimate.decisions`/`duration` grow with map
   size, players and messages, and raise `ValueError` on bad inputs
   and on every settings combination `check` accepts.
5. **Server addresses.** `POST /api/settings/check` returns plain
   problems and an empty list when fine; `POST /api/world` answers 200
   for a valid request and 400 for a garbage world code (the generic
   "wrong shape" wording — see Unproven suspicions);
   `POST /api/maps` answers 400 with the map problems for a bad map,
   201 for a good one, and `DELETE` of an unknown id answers 404.
   A game on a drawn map plays to the end; a game with `players` on a
   too-small map is refused with the land count in words. `check()`
   fuzzed with 3000 random field values and `make` with 1000 random
   changes never raised anything but `ValueError`; `check_map` fuzzed
   with 2000 random structures crashed only on the empty-`lands` case
   of Finding 1.

## Unproven suspicions (not findings)

- **Land centre outside its polygon is accepted** by `check_map` and
  `worldmap.validate` (both are documented as structural checks;
  `worldgen._usable` requires the centre inside, but nothing in the
  contracts requires it for drawn maps). The game plays fine; only the
  label position is odd. Not asserted.
- **Case-only duplicate names** (`"L00"` vs `"l00"`) pass `check_map`.
  The strings are distinct and `fairness` uniqueness passes, so this
  is only a guess that they should count as the same name.
- **`POST /api/world` previews a world for a settings combination that
  cannot start a game** (e.g. 6 lands, 4 players); `POST /api/games`
  refuses it correctly. A preview is not a game, so not asserted.
- **Bad world codes and bad seat timings through the server get the
  generic 400 "the request has the wrong shape"** instead of the
  plain reason `decode`/`duration` produce. A clean 4xx with no
  leaked detail is what `CONTRACTS.md` asks of the server, so not
  asserted.
- **A `world_code` whose decoded settings differ from the request's
  settings** is silently re-encoded with the request's settings and
  the code's seed. This is what `worldgen.generate` documents, so not
  asserted.

## Remarks (inner functions, no production caller can pass these values)

- `worldgen.generate` accepts `players * 3 > territories` and returns
  a world whose `fairness` says `ok: False` ("fewer than 3 territories
  per player"). Every `server.py` caller runs `check_settings` first,
  which refuses that combination, so it is unreachable through the
  API.
- `worldgen.decode` returns a `Settings` with unchecked field types
  (e.g. `players: "x"`); `generate` discards the decoded settings, so
  no caller acts on them.
- `worldmap.validate` accepts duplicate names, an empty world name,
  collinear polygons and disconnected edges. Its docstring scopes it
  to structural checks and leaves connectivity and fairness to
  `worldgen`; `world_from_map` adds the `check_map` checks on top.
- `settings.check` reports `pact_yield` above 3 twice (explicit check
  plus the generic maximum loop). Cosmetic only.

## What became of the findings

All were fixed on 12-24; the tests of the findings now pass without a mark. The overlap check of 18A was rewritten rather than
made stricter: with the fix proposed there, a land drawn exactly over another one would have got through.
