# Front end attack, round 6 (editor and helpers)

Scope: the map editor (`src/pactbreaker/web/js/editor.js`) and the helpers
around a game — `guide.js` (first-game guide, rules page), `turnbell.js`,
`speech.js`, `sound.js`, `habits.js`, `highlights.js`, `interview.js`. The
start page and the turn itself were attacked five times and were left alone.
The findings of `docs/ATTACK-PAGE-7.md` and `docs/ATTACK-PAGE-8.md` are not
reported again. No file under `src/` was changed.

Every test is in `tests/web/test_attack_page_11.py` (27 tests: 17 passing,
10 `@pytest.mark.xfail(strict=True)`). The file was run five times in a row:
`17 passed, 10 xfailed` every time (about 25 s a run, each test well under
12 s). Every xfail was read once with `--runxfail`: it fails on the assertion
named in its `reason=`. Boards were built by hand with real mouse drags,
taps and key presses, and set exactly with `web.new_game` plus a reload;
highlights were fed real bot games played through the engine. The previous
suites still pass: `tests/web/test_editor.py` + `tests/web/test_sound.py` —
20 passed.

## Findings

### Fault 1 — re-tapping a sea-route pair adds it again instead of removing it

- **Where.** `editor.js:1054-1066` (mouse) and `editor.js:1151-1158`
  (keyboard): the distinct-land branch pushes the pair unconditionally.
  Only the same-land branch toggles, and the tool help says "Tap the same
  pair again to remove the route."
- **What I did.** Painted two lands, used Sea route to join them (the map
  data shows `sea: [[0, 1]]`), then tapped the same two lands again, by
  mouse and separately by keyboard.
- **What happened.** The map data still shows `sea: [[0, 1]]` — the route
  stays, and the internal list grows a duplicate each time (buildMapData
  dedupes, so the duplicate itself is invisible). A third tap does not
  remove it either.
- **How bad.** Low-medium — a documented removal gesture does nothing; a
  user who wants a route gone must erase and repaint a land.
- **Suggested fix.** In both branches, look the pair up first: if it is
  present, splice it out and say so (the same-land branch already does
  this); only push when it is absent.

### Fault 2 — joining lands loses a sea route that ran through the removed land

- **Where.** `editor.js:989-993`, `joinLands`: the `st.sea` remap only
  decrements indices `> from`. A pair endpoint equal to `from` must become
  `to`, not stay at the old number.
- **What I did.** Painted A, B, C. Sea route B–C (`sea: [[1, 2]]`). Joined
  B into A.
- **What happened.** `sea` becomes `[]`. The route should have moved to the
  merged land: `[[0, 1]]` (merged A to C, which is now index 1). The pair
  was remapped to `[1, 1]` and filtered as a self-pair.
- **How bad.** Low-medium — a deliberate connection silently disappears
  when one of its lands is joined; the panel says nothing, because the
  map is still valid.
- **Suggested fix.** Map `from` to `to` in the sea remap (as the cell loop
  above it does), then decrement indices above `from` and drop self-pairs.

### Fault 3 — the editor names the wrong land in its sentences

- **Where.** `landLabel(st, value)` (`editor.js:351-354`) takes a 1-based
  cell value and reads `st.lands[value - 1]`. The UI handlers pass a
  0-based land index: `editor.js:1022, 1028, 1044, 1058, 1065` (mouse),
  `1132, 1140, 1150, 1157` (keyboard), `1176` and `1193` (rename dialog
  and its result sentence). Only the `cellPolygons` notes pass a real
  1-based value.
- **What I did.** Painted one land and tapped it in Join mode; painted two
  lands and renamed the second ("Tor").
- **What happened.** The status says "You chose Land 0." The rename dialog
  asks about the *first* land ("Name of Land 'Zael'") while editing the
  second, and the result says "Land 'Zael' is now called 'Testland'."
- **How bad.** Low-medium — a wrong sentence at exactly the moment the
  user is choosing a land; renaming by the spoken name picks the wrong
  one.
- **Suggested fix.** Make one helper take the 0-based index (or add `+ 1`
  at every handler call) and use it everywhere the UI names a land.

### Fault 4 — the turnbell notice is consumed on the start page and never shown elsewhere

- **Where.** `turnbell.js:209-212`: `ringBell` records the episode *before*
  the `saysItAlready` check, and the `hashchange` handler (`154-157`) only
  hides a notice or refreshes the title — it never re-rings.
- **What I did.** Opened a two-person game whose turn it was, started the
  bell on `#/` (title correctly becomes "(1) Your turn - Pactbreaker", no
  notice, as the cards say it), then went to `#/new` and forced a poll.
- **What happened.** Still no `.tb-notice`. The episode was already marked
  rung, so later polls skip it; only the title says anything on `#/new`.
- **How bad.** Low-medium — the "one small notice per turn" depends on
  which page the 20 s poll happens to land on.
- **Suggested fix.** Mark the episode rung only when a notice or a
  notification actually goes out (or re-run `ringBell` on `hashchange`
  when the new page does not say it already).

### Fault 5 — "Mute all sound" does not mute the spoken voice

- **Where.** `sound.js:344-358`: `voice.speak` never checks
  `audioSettings.muted` (or `voice <= 0`) before fetching and playing.
  `play()` checks both (`sound.js:234`); the game screen checks muted
  before `speakLine`, the replay does not.
- **What I did.** Set `audioSettings.muted = true`, intercepted
  `/api/games/<id>/speech` with a wav, called `voice.speak`.
- **What happened.** It fetched the sound and played it (`spoken: true`,
  `playing: true`). The panel's own label is "Mute all sound".
- **How bad.** Low — muting stops effects but speech carries on, in the
  replay unconditionally.
- **Suggested fix.** Return `false` from `voice.speak` when muted or
  `voice <= 0`, before the fetch.

### Fault 6 — stopping the voice while a line is still fetching plays it anyway

- **Where.** `sound.js:302-358` and `364-372`: `stop()` clears the queue
  and the current source, but there is no generation/token on an in-flight
  `api.say()`; when it resolves, `speak` pushes the buffer and pumps it.
- **What I did.** Delayed the speech answer by 0.6 s, called
  `voice.speak`, called `voice.stop()` 0.1 s in, then awaited the speak.
- **What happened.** `playing` was `false` during the stop and `true`
  immediately after the fetch resolved.
- **How bad.** Low — a Stop press during a slow fetch is undone by the
  fetch itself.
- **Suggested fix.** Stamp each `speak` with a generation counter that
  `stop()`/`skip()` advance; a resolving fetch whose stamp is stale
  returns `false` and drops the buffer.

### Fault 7 — "The unlikely win" can never appear in a real game

- **Where.** `highlights.js:69-82` uses `attack_ended.chance`. The engine
  sets that to `1.0` for every capture (`plague.py:152-153` — the field is
  the risk taken, `capture_chance(..., max_loss=lost)`, and a capture
  counts as 1.0). The hand-made test in `test_replay_more.py` uses
  `chance: 0.15` for a captured attack, a value the engine never emits.
- **What I did.** Played bot games through the engine, found a captured
  attack whose to-end chance (from `attack_started`: `armies - 1` free,
  an upper bound, against `defenders`) was at most 40%, and ran
  `highlights` on the real events.
- **What happened.** No "The unlikely win" entry — none can occur, since
  `1 - chance` is always 0 for captures. Only unlikely *losses* appear.
- **How bad.** Low-medium — one of the eight headline highlights is dead
  in every real game.
- **Suggested fix.** Derive the win chance from `attack_started`
  (armies/defenders, as above) for captured attacks, or drop the win
  branch and say so.

### Fault 8 — a region "lost again" that the Black Death already broke

- **Where.** `highlights.js:95-119` refreshes the held-region record only
  on `conquered`; `black_death` (`154-162`) deletes the emptied land from
  `owner` but never clears `held`. `final_plague` emptied lands are not
  reflected in `owner` at all.
- **What I did.** Events in engine shape: Ana takes all of West, the Black
  Death empties Elm, then Ben takes the empty Elm (`previous_owner: null`).
- **What happened.** "Ana held all of West (+2) from round 1 until Ben
  broke in." Ana had not held all of West since the plague emptied Elm;
  Ben took an empty land.
- **How bad.** Low — a wrong attribution in one highlight sentence.
- **Suggested fix.** Recompute/drop `held` for regions touching an
  emptied land on `black_death` and `final_plague`, as on `conquered`.

## Tried, no fault found

- **Editor drawing.** A drag across the sea makes one land; keyboard
  Enter at the square paints; Undo then Redo then a new paint clears Redo;
  Erase/Empty sea and a reload keep the empty draft; a one-land Save is
  refused with "the map needs at least 6 lands, got 1"; the region tool
  puts a land in a new region; "Try it" opens the preview for six
  connected lands; a Large random world (40 lands) arrives with no
  problems; 390×844 fits with and without the region chips.
- **Guide.** All six steps, Back, Skip on the early steps, "Play" on the
  last, and `onClose` exactly once (the rules page, TOC focus and phone
  sizes are covered in `test_guide.py`, re-run implicitly via the same
  module).
- **Turnbell.** The bell button toggles on/off with a stubbed
  `Notification`; the title counts only the caller's own turn; a host-only
  token rings nothing.
- **Speech page.** Looking with two models and saving the second saves
  `tts-b`; the first-six-voices, key-hiding and late-load guards in
  `test_speech_page.py` still pass.
- **Sound.** `voice.speak` without a speech service returns `false`
  quietly; the render/throttle/hidden-page and `forEvent` suites in
  `test_sound.py` pass.
- **Habits.** `parseSetup` handles `bot:greedy`, escaped pipes and the
  `person` thinking level; a rendered section shows the right percent,
  letters-per-turn and "too few to tell" with the counts behind them
  (the `of >= 5` threshold matches the server's style rules).
- **Interview.** Cards show "…is thinking about the game…", then the
  words, then "No interview: …" for a failed seat; bot seats get no card
  (full end-screen and replay polling in `test_interview_page.py`).

## Suspicion, not proved (separate list — not findings)

- **Same land twice in Sea route (mouse).** `editor.js:1035-1052` pushes a
  self-pair `[x, x]` internally; `buildMapData` filters it, so the map
  data is clean, but the draft keeps it. Not claimed as user-visible.
- **Guide seen before it opens.** `game.js:2008` sets
  `pactbreaker.guide.seen` before the dynamic import, so if the page is
  destroyed before `startGuide` runs the guide never resumes. In
  `game.js` (previous rounds' territory); traced, not proved through a
  real first turn.
- **Speech Look overwrites a typed address.** `speech.js:281` sets
  `urlInput.value = result.url` even if the person typed a new address
  during the look. The late-load guard covers `loadSaved`, not this.
- **`voice.speak` returns `true` for a line the queue then drops.**
  `test_sound.py` asserts all eight of eight speak calls return `true`
  with five waiting; read as intended ("five wait at most, older drop").
- **Highlights `final_plague` emptied lands** are not reflected in
  `owner` at all (`highlights.js:163-165` only records the round end).
  Only the `black_death` version was proved (Fault 8).
- **Two tabs, same seat.** Each tab polls and speaks independently; no
  duplicate notice or voice was proved (the hidden tab is the one that
  notifies, by design).
- **Interview 409 stops polling for good.** `interview.js:107-112` stops
  the timer on 409, but `mountInterviews` is only called once the game
  is over, so a 409 is not reachable in the real flow.
- **Editor Ctrl+Z listener leaks on destroy.** `editor.js:1161` is added
  per `show()` and never removed; old closures act only on detached
  sessions, and no visible double-undo was made.

## Unclear contracts and how they were read

- **The 3-second limit** was read as a target, as in the previous rounds:
  the same task fixes `@pytest.mark.timeout(40)` and "under 12 seconds".
  Every new test runs in about 1–2 s.
- **`landLabel`** was read as the 1-based helper its only correct caller
  (`cellPolygons`) uses; Fault 3 is the handlers passing 0-based indices.
- **"Mute all sound"** was read as including the voice, since the panel
  label says "all" and `play()` already honours it.
- **Highlights' chance** was read against `plague.record_attack` /
  `CONTRACTS.md` (`chance` = risk taken, captured = 1.0), not as a
  to-end chance — hence Fault 7.
- **The turnbell notice** was read as owing the user a notice on any page
  that does not already say it, not only on the page the poll first lands
  on — hence Fault 4.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: the same pair again removes the sea route, by mouse and by keyboard (one function for both).
- 2: joining lands takes the sea route along.
- 3: the sentences name the land that was tapped.
- 4: the notice comes on the first page that does not say it itself; on every change of page the bell looks afresh, so an old turn is not announced. The test failed before for another reason than named (the bell had not looked yet) and was corrected.
- 5, 6: a muted or stopped voice says nothing, also not a line that was still on its way.
- 7: the chance of a taken land is worked out from the armies before the first roll (the same sum as the rules, compared in a test). The unlikely win and the unlikely loss are two moments now: before, the bigger one hid the other.
- 8: a land emptied by the Black Death or the Final Plague ends the hold on its region.
- Also: the undo keys of a closed editor no longer listen.
