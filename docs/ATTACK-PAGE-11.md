# Front end attack, round 7 (page attack 7: models, settings and options)

Scope: the model book and the new-game settings in
`src/pactbreaker/web/js/start.js` (`#/models`: adding, testing, changing and
removing a local or a cloud model, a wrong, slow or dead address, the key,
two models with the same name; `#/new`: every setting, what one setting does
to another, presets, search, back to the standard, the time estimate),
`src/pactbreaker/web/js/themes.js` in every theme (text on its background, a
choice that does not stay), and the in-game options in
`src/pactbreaker/web/js/game.js` (pause, going on, speed, replacing a player
by a bot or a model, freeing a seat, saving and export, handing over a watch
link, what a player who is not the host sees). The rules engine and the
server passed their last gate and were not changed; no file under `src/` was
changed. The start page and the turn itself were attacked five times and
were left alone, and the findings of `docs/ATTACK-PAGE-9.md` and
`docs/ATTACK-PAGE-10.md` are not reported again.

Every test is in `tests/web/test_attack_page_12.py` (23 tests: 12 passing,
11 `@pytest.mark.xfail(strict=True)`), run five times in a row — `12 passed,
11 xfailed` every time (about 26 s a run, slowest single test 1.97 s; every
test carries `pytest.mark.timeout(40)`). Each xfail was read once with
`--runxfail` and fails for the reason named in its `reason=`. Existing
suites still pass: `tests/web/test_start.py`, `test_watch_page.py` and two
`test_game.py` host tests — 47 passed. All probes used the real server on a
port handed out by the system (port 0) and the real pages; boards were not
left to luck.

## Findings

### Fault 1 — the Pure strategy preset can never be started

- **Where.** `sentSettings()` (`start.js:775-780`) and `checkChanges()`
  (`start.js:782-789`) replace every *hidden* setting with its spec
  default. `isVisible()` (`start.js:767`) hides
  `public_messages_per_turn` when `messages_per_turn` is 0.
- **What I did.** Opened `#/new`, pressed **Pure strategy**.
- **What happened.** The check returns
  "Messages everyone can see (1) cannot be more than Messages in a turn
  (0)" (and the hidden row is not even shown), and **Start** stays
  disabled. The same happens by hand: set Messages in a turn to 0 with
  Pacts off — the only problem left is the invented one. The preset
  itself is fine on the server (`settings.check(make("pure_strategy"))`
  is empty).
- **What should have happened.** The preset's own
  `public_messages_per_turn: 0` is what is sent and checked; only a
  value the person actually chose is kept, a hidden one is sent as the
  preset (or last effective) value, not as a default that contradicts
  another setting.
- **How bad.** High — a whole preset from the first screen is dead,
  with no way to fix it except turning talking back on, which undoes
  the preset. The Quick, Duel, Campaign and Snake pit presets start
  fine, so this looks like the one the page broke.
- **Suggested fix.** In `sentSettings()` / `checkChanges()`, when a
  setting is hidden, keep the effective (preset) value instead of
  `spec.default` — or, for `public_messages_per_turn`, clamp it to
  `messages_per_turn`. The other hidden resets happen to be harmless
  (their defaults match the preset), which is why only this one bites.

### Fault 2 — changing a model deletes it first: a refused add loses the model

- **Where.** `changeModel` (`start.js:2306-2322`): `api.removeModel`
  runs before `api.addModel`, and `refresh()` runs either way.
- **What I did.** Added a local model, opened **Change**, cleared the
  name, confirmed twice.
- **What happened.** The add is refused (empty name) and the old card
  is already gone: `GET /api/models` returns `[]`. The person loses a
  working model by trying to rename it.
- **How bad.** Medium-high — a destructive action with no way back;
  the dialog's own text warns that old games will stop, but not that
  the change itself can fail.
- **Suggested fix.** Validate the fields locally (as the Add form
  does) before removing, or add the new card first and remove the old
  one only after the add succeeds — and keep the old card on the page
  when the add fails.

### Fault 3 — changing a cloud model silently drops its key (no Key field)

- **Where.** The Change dialog is built from `modelFormBody`
  (`start.js:2135-2149`) with no key input, and the body sends
  `key: null` when `model.has_key` (`start.js:2315`).
- **What I did.** Added a cloud model with a key, opened **Change**,
  made the new card.
- **What happened.** The new card has `has_key: false`. The dialog
  even says "a key must be typed again" — there is nowhere to type
  one.
- **How bad.** Medium — the model is unusable afterwards and cannot
  be repaired from the UI except by removing and re-adding it from
  `#/models`.
- **Suggested fix.** Add a Key field to the Change dialog (like the
  Add form's), send it when filled, and do not send `key: null` as a
  substitute for "keep the old one".

### Fault 4 — adding a cloud model from a new-game seat can never get a key

- **Where.** `addModelDialog` (`start.js:2404-2444`) has a
  "Where does it live" choice but no Key field for the cloud choice,
  and never sends `key`.
- **What I did.** Made a seat an AI, pressed **Add a model**, chose
  "A cloud service" and added it.
- **What happened.** The model is added with `has_key: false`, with
  no warning. (The `#/models` Add form does have a Key field.)
- **How bad.** Medium-low — the shortcut that exists precisely to
  avoid leaving the new-game page produces a dead cloud model.
- **Suggested fix.** Show a Key field when the cloud choice is
  selected, as the main Add form does.

### Fault 5 — a cloud model can be added with no key and no word about it

- **Where.** `addModelForm`'s Add handler (`start.js:2367-2395`)
  checks name, address and model name only; the key is sent only
  "if filled" (`start.js:2382`).
- **What I did.** On `#/models`, chose "A cloud service", filled name,
  address and model name, left Key empty, pressed **Add the model**.
- **What happened.** The model is added with `has_key: false`, with
  no toast or note that a key is still needed. Combined with Faults
  3–4 there is no later UI way to give it one.
- **How bad.** Low-medium — a model that looks ready but cannot
  answer, found only later at Test time.
- **Suggested fix.** Require a key for a cloud model in the Add
  form, or say plainly in a toast that it was added without a key
  and cannot be used yet.

### Fault 6 — the Remove confirmation says the key stays; it does not

- **Where.** `modelCard`'s Remove confirm (`start.js:2097-2102`).
- **What I did.** Added a cloud model with a distinctive key,
  removed it from the card, then read the server's `models.json`.
- **What happened.** The dialog says "The key stays in the server's
  file until it is overwritten." The file afterwards contains only
  `"gone": {id: {model, effort}}` — the key is gone with the entry.
- **How bad.** Low — a wrong sentence about a secret, in the one
  place a person decides whether removing is safe. (The opposite
  worry, a key leaking, was not found: `list()` never returns keys,
  and the file after removal has none.)
- **Suggested fix.** Correct the sentence: removing deletes the
  card and its key from the book.

### Fault 7 — two models with the same name are indistinguishable in a seat

- **Where.** `seatRow` builds model options as
  `` `${model.name} (${seat.effort || model.effort || state.thinking})` ``
  (`start.js:1152-1154`), with no address or model name.
- **What I did.** Added two models both named "Same" (different
  addresses and model names), made a seat an AI.
- **What happened.** The seat list shows `Same (xhigh)` twice.
  Picking the second one is a guess; the cards on `#/models` do
  show the addresses, the seat list does not.
- **How bad.** Low — the wrong model can be seated by mistake.
- **Suggested fix.** When a name (plus effort) occurs more than
  once, disambiguate the option with the model name or address.

### Fault 8 — the "Look" dialog never opens

- **Where.** `lineArt` / `svgLike` (`start.js:581-612`): the art is
  made with `el("line", …)` (an HTML element, so `spec.attributes`
  is a `NamedNodeMap`), then `svgLike` iterates it with
  `Object.entries(spec.attributes)` and calls
  `node.setAttribute("0", …)`.
- **What I did.** On `#/`, pressed **Look**.
- **What happened.** A page error — `Failed to execute
  'setAttribute' on 'Element': '0' is not a valid attribute name` —
  and no dialog at all. The theme choice from the start menu is
  unreachable (the game page's Look select still works, and a theme
  set there does stay).
- **How bad.** Medium — a whole part of the menu is dead, with a
  console error.
- **Suggested fix.** Build the art with the `svg()` helper from
  `ui.js`, or iterate `spec.attributes` as a `NamedNodeMap`
  (`attr.name` / `attr.value`).

### Fault 9 — a host who also holds a seat token gets no host controls

- **Where.** `isHost()` (`game.js:433-435`) is only
  `view?.you?.role === "host"`. `api.view()` prefers the seat token
  (`api.js:216-219`), so a creator who also plays sees role
  `"seat"` — exactly what `startGame` stores (`start.js:1917-1922`).
- **What I did.** Opened a game with both tokens saved, as
  `startGame` does (the `open_game` helper of `test_game.py`).
- **What happened.** No **Pause** (and, in Options, no Stop /
  Replace / watch-link buttons), although the host token is in the
  same browser and the host-only calls would work.
  `test_game.py`'s host test saves the host token alone, so it does
  not see this.
- **How bad.** Medium-high — the most common way to reach a game
  (start it yourself) leaves you unable to pause, stop or hand a
  seat over; you need a second window with only the host token.
- **Suggested fix.** Treat a stored host token as host powers for
  `renderPause` / `renderOptionsHost` (keeping the seat view for
  play), or say in the header that host controls live in the host
  window.

### Fault 10 — "Replace a player" offers only bots, never a model

- **Where.** `replaceSeat` (`game.js:1008-1031`) builds only a
  "Bot that takes over" select. The server and `Runner.replace`
  accept an LLM spec (`{"kind": "llm", "model_id": …}`), and
  `docs/PLAN.md` §5 says a person may give a seat "to another LLM
  or a bot".
- **What I did.** As host, opened Options → **Replace a player**.
- **What happened.** The dialog says "A bot takes over the seat"
  and lists only the seven bots. Replacing a dead LLM seat with
  another model is not possible from the page.
- **How bad.** Medium — a documented recovery for a model going
  offline is half missing; the bot path itself works (verified).
- **Suggested fix.** Add a bot/model choice to the dialog; when a
  model is chosen, offer the models from `GET /api/models` and
  send an `llm` spec.

### Fault 11 — there is no way from the game page to free a seat

- **Where.** `api.free()` exists (`api.js:245-247`) and the server
  implements `POST /api/games/ID/free`, but no screen calls it:
  `renderOptionsHost` (`game.js:953-990`) has Stop, Replace, watch
  links and nothing else.
- **What I did.** Searched all of `src/pactbreaker/web/js/` for a
  caller of `api.free` (none), and opened the host's Options.
- **What happened.** No "Free a seat" control. The join page tells
  a guest "Every seat is taken. Ask your friend to free one." —
  the friend cannot do it from any page.
- **How bad.** Medium-low — a lost browser locks a seat for the
  whole game unless the host edits the API by hand.
- **Suggested fix.** Add a host-only "Free a seat" control (seat
  select + confirm) in Options that calls `api.free`, like
  Replace.

## Tried, no fault found

- **Models: add / test / finder.** Adding a local model on a dead
  address tests itself to `unsuitable` and keeps the card; a dead
  address in the finder shows "Nothing answers at this address."
  and keeps the typed input; a cloud add through the main form
  with a key stores it (`has_key: true`, key never in a list
  answer); the one-model and two-model finder flows and the
  `test_start.py` model-book tests all still pass (47 passed in
  the rerun). A test that is already running disables its button.
  No key was found in any list answer, toast or card.
- **Settings.** Quick, Duel, Campaign and Snake pit presets start
  enabled; **Reset everything** returns to 4 players; a typed
  change survives leaving `#/new` and coming back (draft);
  search finds "lands on the map"; the top map-size and player
  numbers agree with the boxes under More settings; a bot-only
  game says "As fast as you play."; the time estimate changes
  with the number of players (existing test, still passing).
  Stepper values outside the limits are shown as a problem next
  to the setting instead of being silently accepted (existing
  test). Out-of-range `regions`, `public_messages_per_turn`
  over `messages_per_turn` and similar combinations are flagged
  by the server check and disable Start.
- **Themes.** In the browser, for all five themes
  (`grid`, `space`, `medieval`, `plain`, `light`) the computed
  `--text`/`--dim`/`--accent`/`--good`/`--warn`/`--danger` on
  `--bg`/`--panel`, `--bg` on `--accent` (primary buttons) and
  every `--seat0..5` on `--panel` are all at least 4.5:1
  (worst: Light `--accent` on `--panel` 5.36:1, seat 3 4.99:1).
  A theme applied through `themes.js` survives a reload
  (`dataset.theme` and `current()`), and the game page's speed
  choice survives a reload too. The phone size 390×844 fits
  `#/models`, `#/new` and the game Options panel (no document
  overflow; the only out-of-bounds element found was an internal
  SVG map group, which is a map concern, not page overflow).
- **Game options.** Host-token-only: Pause appears and works
  (existing `test_game.py` tests, still passing). Seat-token-only:
  no Pause. Replacing a seat by a bot really changes the server
  record. Watcher pages and watch-link creation/ending are
  covered by `test_watch_page.py` (still passing) — a watcher
  sees no turn panel, no Pause/Stop/Replace and no writable
  field, and the token leaves the address bar. Saving is
  server-side (autosave after every action); export is on the
  admin-only `#/saves` screen, where `api.exportGame` sends the
  admin token first, as the running-game rule requires.

## Suspicion, not proved (separate list — not findings)

- **Search cannot find a dependency-hidden setting.** Searching
  "duel handicap" with 4 players hides the row (and every group),
  although the search text includes it. This may be intended —
  the setting does not apply to a 4-player game — so it was not
  claimed.
- **Focus after a preset / size / seat change.** `renderAll()` /
  `renderSeats()` rebuild the sections the click was in, so the
  focus presumably drops to the body. Read in the code, not
  asserted with a focus probe; previous rounds fixed this one
  place by place (chat tabs), and a general fix may be wanted.
- **Replacing a knocked-out seat, or after the game is over.**
  `renderOptionsHost` hides Replace only for
  pausing/paused/stopped/error, not for `over`, and lists every
  player. A game set up for the probe was still waiting for the
  person, so no completed-game replace was exercised; the
  server's refusal, if any, would only show as a toast.
- **A slow model finder.** The sequence guard in
  `attachModelFinder` was read, and the existing finder tests
  pass; no delayed fake `/v1/models` server was run against a
  mid-typing address change.
- **The cloud question estimate shows only for round-limit
  endings.** `cloudEstimateText` returns "" for other endings,
  which is defensible (the number of rounds is unknown) and was
  not claimed.
- **The Look dialog's `--on` marking.** Moot while Fault 8
  prevents the dialog from opening at all; whether the chosen
  button is marked after a click was not probed.

## Unclear contracts and how they were read

- **The 3-second limit** was read as a target for the new tests,
  as in the previous rounds: every test is under 2.0 s in
  practice, with `pytest.mark.timeout(40)` as the hard limit.
- **Hidden settings and presets.** `sentSettings()` /
  `checkChanges()` replacing hidden values with the spec default
  was read as a bug when the preset itself sets them (Fault 1);
  a fix that preserves the preset value for hidden settings is
  as acceptable as clamping `public_messages_per_turn`.
- **Change with a key.** The Change dialog's own text says
  "a key must be typed again", so a Key field was expected
  (Fault 3). Keeping the old key server-side on change would
  also meet the user's need, but Fault 3's test expects the
  field.
- **Free-seat and model-replace UI.** `docs/CONTRACTS.md` and
  `docs/FRONTEND.md` define the server calls and `api.free()` /
  `Runner.replace` specs, but no exact button label. The xfail
  tests use "Free a seat" and any mention of a model in the
  Replace dialog; if the fix chooses different wording, those
  tests need the wording, not the finding.
- **File numbering.** The task names `docs/ATTACK-PAGE-11.md`
  and `tests/web/test_attack_page_12.py` (the report of round 7
  with the next test number), so those were used, following the
  layout of the previous reports.

## What became of the findings

2026-12-24, all fixed; the tests are ordinary tests now.

- 1: a hidden setting is sent as the preset has it, and the messages to everyone are never more than all messages.
- 2: the new card is added first; the old one goes only when that worked. When something is missing the form comes back as it was.
- 3, 4, 5: a cloud model has a field for its key everywhere and is not added without one.
- 6: the sentence now says that the key is deleted too.
- 7: two models with the same name also show the model, or else the address.
- 8: the Look window opens, and marks the look that is on.
- 9: whoever holds the host key of a game has the host's buttons, also while playing in it. A watcher and another player do not.
- 10: an AI model can take over a seat; one that costs money only in a game that has a limit for paid questions.
- 11: Options has "Free a seat"; it shows the code and the link for whoever takes the seat.
