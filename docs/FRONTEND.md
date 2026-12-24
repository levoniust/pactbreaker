# Front end: contract for everybody who builds a part

Part B of docs/PLAN.md. Read section 2 ("How a game works", "Watching the AIs talk and think") there and the server.py part of
docs/CONTRACTS.md. The engine and its rules are finished: the front end never decides a rule, it asks the server.

## Ground rules
- Plain HTML, CSS and JavaScript (ES modules) in `src/pactbreaker/web/`. No framework, no build step, no download from the internet: no CDN,
  no web fonts, no pictures. Everything drawn is inline SVG made of lines. Python side: standard library only.
- Every text from players or models goes in with `textContent`, never `innerHTML`. `innerHTML` is not used at all.
- Only the files of your part. Need something from another part: use it exactly as written here, and write a tiny stand-in for your test.
- Works at 1280x720 and larger, at 820x1180 (tablet) and 390x844 (phone). Everything reachable by keyboard; visible focus; buttons are
  `<button>`; text contrast at least 4.5:1; `prefers-reduced-motion` switches animations off. Colour is never the only sign for a player:
  each seat also has a letter/shape (`seat.mark`).
- Plain words. A person who has never seen the game must understand each label. No jargon, no debug texts, no JSON on screen.
- Errors are shown with `ui.toast(text, "error")` in words, and the screen stays usable. Every request can fail or be slow: show it.
- No global variables, no inline handlers (the server sends a strict Content-Security-Policy: `default-src 'self'`; `style` attributes set
  through JS `element.style` are fine, `<style>`/`<script>` blocks inside the page are not).
- Tests: Python + Playwright against the real server with bots (`tests/web/`, fixture `web` in `tests/web/conftest.py`). Look at your own
  screenshots at the three sizes before you say you are done.

## Files

| File | Holds |
|---|---|
| `index.html` | `<div id="app">`, `<div id="toasts">`, loads `js/main.js` and the css |
| `css/base.css` | variables, layout, buttons, forms, dialogs, toasts |
| `css/game.css`, `css/start.css`, `css/after.css` | one per screen; class names start with `g-`, `s-`, `a-` |
| `js/main.js` | router on `location.hash`, starts the screens |
| `js/ui.js` | small helpers, dialogs, toasts |
| `js/api.js` | everything that talks to the server |
| `js/board.js` | the pure game state from events (no DOM), for live play and replay |
| `js/map.js` | draws the map and its animations |
| `js/themes.js` | themes: names, colours, line shapes |
| `js/start.js` | start menu, new game, seats, models, saved games, join |
| `js/game.js` | the play screen: turn controls, attack, move, header, pause |
| `js/chat.js` | reading window: talk, thoughts, pacts, and writing messages and offers |
| `js/after.js` | end of the game, replay, betrayal timeline, scoreboard |
| `js/guide.js` | first-game guide and the rules page |
| `js/editor.js` | draw your own map |
| `js/tournaments.js` | set up and follow tournaments between models |
| `js/speech.js` | speech settings (#/speech): look up models and voices, listen, save, switch off |

## Addresses (hash)
`#/` start menu, `#/new`, `#/models`, `#/saves`, `#/join` and `#/join/CODE`, `#/game/ID`, `#/watch/ID/TOKEN`, `#/replay/ID`, `#/scores`, `#/rules`, `#/editor` and `#/editor/MAPID`, `#/tournaments` and `#/tournaments/ID`, `#/speech`.
`#admin=TOKEN` (the address the server prints at its start) is taken into localStorage once and removed from the address bar. Without it, screens for the host show `hostkey.js`: a place to paste the link, checked with `GET /api/models` before it is kept. `#/watch/ID/TOKEN` opens the game page as a watcher: the token is stored like the other tokens and taken out of the address bar, the header says "You are watching", and there is no turn panel, no field to write in and no host buttons.

## Server additions
| Call | Meaning |
|---|---|
| `GET /`, `/css/..`, `/js/..` | the files of `web/`, nothing else (no `..`, no links, right content type, `Cache-Control: no-cache`, the CSP above) |
| `GET /api/games/ID` | as before, plus `"you": {"seat": n or null, "role": "seat"/"host"/"watch", "allowed": [...], "waiting": [entries of awaiting() for this seat], "minds_open": bool, "facts": views.facts or null}`, `"seats": [{"seat","name","kind","model","personality","effort"}]` (model, personality and effort only when minds are open for the caller; LLM players never get this), `"status"`, `"room"` (host only) |
| `POST /api/games/ID/watch` | host only: `{}` or `{"minds": bool}` -> `{"watch_token"}` (a new one ends the old); `{"off": true}` ends the link and closes its streams. The watch token works for `GET /api/games/ID` and the live stream (thoughts only when minds are open for a watcher); every POST with it gets 403. A watcher sees the public game only while it runs — no private talk, secret pacts, thoughts, model names, room code, or army numbers under fog — even in an open-minds game, unless `{"minds": true}` in a game with no person; after the game is over, the watcher sees what everybody at the table sees. |
| `GET /api/games/ID/thoughts` | `{"thoughts": [...]}`, only while minds are open, else 403; `?after=N` index |
| `POST /api/odds` | `{attackers, defenders, max_loss?}` -> `{"chance", "lose_attackers", "lose_defenders"}`; pure mathematics, no token |
| `POST /api/models/find` | (admin) `{url, key?}` -> `{models: [...]}` from the address's `/v1/models`, at most 8 s and 200 names, plain-word errors |
| `POST /api/world` | `{settings, world_code?}` -> `{"world": {...}, "code": "..."}` for the preview (admin) |
| `POST /api/games` | the answer also has `"room"`: 8 letters without look-alikes. The body may have `"open_seats": [2, 3]`: seats of people who join later with the code (no token for them in the answer; the others get theirs as before) |
| `GET /api/rooms/CODE` | `{"game", "title", "free": [{"seat","name"}]}`; `POST /api/rooms/CODE/join` `{"seat", "name"}` -> `{"game","seat","token"}`. A seat is given away once; the typed name is shown in `"seats"` from then on. At most 20 wrong codes a minute for the whole server, then 429 |
| `POST /api/games/ID/free` | host: `{seat}`; the seat's old token stops working and the seat is free in the room again (somebody lost their browser) |
| `GET /api/speech` | `{"on": bool}`; for the admin also `url`, `model`, `voices` and `has_key` (never the key). `POST /api/speech` (admin) `{url, model, voices?: [names], key?}` or `{"off": true}`; a save without a key keeps the old key while the address is the same, and forgets it for a new address. `POST /api/speech/find` (admin) `{url, key?}` -> `{url, models: [...], voices: [...]}` from the address's `/v1/models` and `/v1/audio/voices` (no voice list: `voices` is empty; at most 8 s and 1 MB in all, at most 100 voices of at most 60 letters, plain-word errors). `POST /api/speech/try` (admin) `{url, model, voice, key?, text?}` -> the sound of one short sentence (default: "I will keep my word. For now."), without saving anything. `POST /api/games/ID/speech` `{no}` -> the sound (audio/wav or mpeg) of that message, reply, offer or answer, only for somebody who may see it; `no` as in the caller's own numbering |
| own maps | `POST /api/world` and `POST /api/games` also take `"map"` instead of `world_code`: `{"name", "lands": [{"name","region","x","y","polygon"}], "regions": [{"name"}], "sea": [[a,b]]}`; `GET /api/maps`, `POST /api/maps`, `DELETE /api/maps/ID` (admin) keep them |
| `GET/POST /api/series`, `GET /api/series/ID`, `POST /api/series/ID/stop`, `POST /api/series/ID/continue`, `DELETE /api/series/ID` | tournaments (admin): `{name, settings, entrants: [{"name","model_id","effort"?,"personality"?} or {"name","bot"}], worlds: 1..50, compare_talk: bool, parallel: 1..8}` -> `{"id"}`; one series: `{"id","name","state": "running"/"stopped"/"done"/"error", "progress", "summary", "live": [game ids now running]}` |

## js/ui.js
```js
export function el(tag, props = {}, ...children)  // el("button", {class: "primary", onclick: fn, "aria-label": "Close"}, "Text", node)
export function svg(tag, attrs = {}, ...children)
export function clear(node)
export function pageHead(title, { back, label, titleClass })  // the same head on every page: the way back, then the h1
export function loadCss(name)                     // loadCss("game.css"): the style of a part, added once; map.js loads map.css itself
export function toast(text, kind = "info")        // info | good | error; read out by screen readers
export function dialog({title, body, buttons})    // buttons: [{label, value, primary?, danger?}] -> Promise<value or null>; Escape = null
export function confirmDialog(title, text, yes = "Yes", no = "Cancel")  // -> Promise<boolean>
export function field({label, help, input})       // label + (?) help + input, wired for screen readers
export const store = {get(key, fallback), set(key, value), remove(key)}  // localStorage, never throws
export function duration(seconds)                 // "about 2 hours", "40 seconds"
```

## js/api.js
```js
export class ApiError extends Error { code; status }     // message is ready to show
export const admin = {has(), take(token), forget()}
export const tokens = {forGame(id) -> {seat, token, host, watch} | null, save(id, {seat, token, host, watch}), all(), remove(id)}
export async function call(method, path, body, token, limitMs)    // JSON in and out, ApiError on failure, 20 s limit
export const api = {settings(), checkSettings(s, seats), models(), addModel(m), removeModel(id), testModel(id), games(), createGame(body), openGame(id),
  view(id, token?), act(id, action, number), pause(id), resume(id), stop(id), fork(id, no), replace(id, seat, spec), cheat(id), free(id, seat), thoughts(id, after, token?), watchLink(id, body),
  odds(attackers, defenders, maxLoss), world(settings, code), room(code), join(code, seat, name), scoreboard(), exportGame(id), importGame(file),
  goOn(id), speech(), setSpeech(s), findSpeech(url, key), trySpeech({url, model, voice, key?, text?}) -> ArrayBuffer, say(id, no) -> ArrayBuffer for decodeAudioData, maps(), saveMap(m), removeMap(id), previewMap(settings, map),
  series(id?), createSeries(b), stopSeries(id), continueSeries(id), removeSeries(id)}
export function live(id, {after, onEvent, onText, onThinking, onDiary, onStatus, onState}) // fetch-streaming SSE with the token in the header (EventSource cannot);
  // onState("connected" | "reconnecting" | "refused" = no access any more, it has stopped by itself); reconnects by itself with after = last number, waits 1, 2, 4, ... 15 s; returns {close()}
```

Event numbers are the reader's own while minds are closed and the real ones once they are open. So when minds open (a `status` whose message starts with "cheat used",
or the event `game_over`) a screen closes its live stream, loads the view again, and opens a new one with `after: view.number`.
Only a seat's view has `number`: an action is never built from a host's view.
The host's page may hold both tokens: `view()` and `live()` use the seat's.
A game's status can also be `stopped` (nobody works on it): `goOn(id)`. After a restart of the server a game is `paused` and the old links work;
`openGame(id)` is for the admin without a link: it makes new ones and ends the old.

## js/board.js (pure, tested without a page)
```js
export function boardFromView(view)               // also exports MARKS; turn = the seat whose turn it is; {seats:[{seat,name,alive,mark}], owner:[], armies:[], reserved:[], round, turn, phase, pacts:Map, world, winner, lastNo}
export function apply(board, event)               // new board (the old one is unchanged) after one event of CONTRACTS.md; unknown events only move lastNo
export function boardAt(world, events, no)        // state right after event number no, from game_started on
export function describe(event, board, themeNames)// one plain sentence: "Red took Rebgan from Blue (lost 2, beat 3)."; "" when not worth a line
export function important(event)                  // conquered, pact_signed, pact_broken, eliminated, black_death, final_plague, game_over, offers and messages: true
```

## js/map.js
```js
export function createMap(container, world, theme) // -> {update(board, {animate}), select({from, to, choices: Set, hint}), onPick(fn(territoryId)), showAttack(rolls) -> Promise, zoomTo(ids), destroy(), setTheme(id), showPlague(ids), animatePlace(ids)}
// `showAttack` takes one or more `rolled` events (at most four are shown); `hint` is a sentence shown on the map; also exports MARKS (the six seat marks)
```
SVG, `viewBox` from the polygons with a margin; wheel and pinch zoom, drag, double click = whole map. A land is its polygon: thin outline in the
region's tint, a glowing edge in the owner's colour, the army number in the middle with the seat's mark. Lands that may be picked glow and are
`role="button"` with a label "Rebgan, Blue, 3 armies". Sea routes are dashed. Text never covers other text: the name shows on hover, focus or
when there is room.

## js/themes.js
```js
export const THEMES = {grid: {...}, space, medieval, plain, light}  // {id, title, css: {"--bg": ...}, seatColours: [6], seatNames: [6], armiesWord, landWord, pactWord, line: {width, glow, dash, corner}}
export function applyTheme(id)                     // sets the css variables on <html>, remembers it
export function current()                           // the id
```
The variables a theme sets: --bg --panel --panel-2 --text --dim --line --accent --accent-2 --good --warn --danger --seat0..5 --region-0..5 --font --glow. No other colours in any css.
Grid (inside a computer, glowing cyan and orange lines on black) is the default. Names and films of others are not used anywhere.

## js/chat.js
```js
export function createChat(container, {game, api, onSend}) // -> {event(e, board), text(p), thinking(p), diary(p), setBoard(board), setOpen(minds), compose(waiting), destroy()}
```
Tabs: *All talk* (with a one-line summary per turn), one per player (their talk, and thoughts when minds are open), *Pacts*. Newest at the bottom; it follows
unless the reader scrolled up, then **To the bottom** appears with the number of new entries. Text arrives in pieces and is joined.
Writing: a message to one player or to everyone; an offer made with simple controls (what kind, how many rounds, secret or public, deposit and gift
of each side, from which lands) that says in one sentence what it means before it is sent; answers with **Accept**, **Refuse**, **Counter-offer**.

## js/game.js
Header: round, whose turn ("Blue is thinking..." with the seconds), phase, **Pause** (*Pause*, *Pausing...*, *Paused, go on*), theme, help, leave.
Your turn is one clear sentence at a time with one main button: 1. "Place 5 armies: click your lands" (plus/minus, *undo*, *place them all here*),
2. "Attack? Click one of your lands, then a neighbour" (shows the chance to win and the expected losses, asks how many armies must stay; **Attack**;
**No more attacks**), 3. "Move armies once, or end your turn". Talking is possible at any point of the own turn. An attack that would break a pact
asks first and names the pact and what it costs. When a message or offer waits for you, it comes to the front.
Hold **I + L + M** (also typed quickly one after the other), not while writing: a dialog explains it, then the thoughts open for all people.
Rolls are shown as dice for a moment and can be switched to fast or off.

## js/sound.js
```js
export function play(kind, opts?)     // true when it played; kinds below
export function forEvent(event, mySeat) // the kind that fits the event, or null
export const voice // speak(gameId, no, {seat, name}) -> Promise<bool>, skip(), stop(), playing, onChange(cb), available()
export const audioSettings            // {sound: 0.5, voice: 0.8, autoSpeak: false, muted: false}, saved with store
export function audioPanel()          // two sliders, two switches and "Try it", plain existing classes
```
Every sound is made with the Web Audio API, no sound files; short and soft, at most 0.8 s (victory and plague 2.5 s),
one common limiter so many at once stay calm, the same kind at most every 60 ms. Kinds: 'place', 'dice', 'hit',
'conquer', 'pact', 'betrayal', 'offer' (somebody wants an answer), 'yourturn', 'plague', 'knockout', 'victory',
'click'. A hidden page plays only 'yourturn' and 'offer'; before the first click or key nothing is thrown and the
sound starts by itself afterwards. `voice` queues api.say() wavs and decodes them, five wait at most and older ones
drop; without a speech service it returns false quietly. `voice.available()` asks api.speech() once and remembers
the answer for a minute.

## Definition of done for each part
The functions exist as written, the tests of your part pass, screenshots at the three sizes were looked at, no error in the browser console, and a
second look for: long names, 6 players, 60 lands, empty lists, a slow or failing server, reload in the middle.
