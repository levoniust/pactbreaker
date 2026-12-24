# Contracts between the parts

`docs/PLAN.md` says what the game does. This file says how the parts fit together. If the two disagree about a rule,
PLAN.md wins and you report it. Signatures here are fixed: other people build against them at the same time.

## Rules for everyone who works on this
- Python 3.12+, **standard library only** in `src/`. Tests use pytest and hypothesis.
- Only touch the files your task names. Never change `model.py`, `docs/`, or another module. If a contract is wrong or
  incomplete, choose the closest reading, and say so in your last message.
- Modules you depend on may not exist yet. Import them as described here, and in your tests use small fakes
  (`monkeypatch`/stub modules via `sys.modules` only when the real one is missing).
- The rules engine has no clock, no network, no `random`, no global state. All chance comes from the `dice` object.
- A refused request raises `RuleError(code, message)` and **changes nothing** (check everything first, then change).
- Type hints, short docstrings, no dead code, lines up to 120 characters.
- Tests are real: hand-computed examples, edge cases, and property tests for "never" rules. A test that repeats the
  implementation proves nothing. Never weaken a test to make it pass.
- Territory ids and seats are ints. In JSON, dict keys become strings; use the `from_dict` helpers of model.py.

## Words
*seat*: player number. *free armies*: `state.free_armies(t)`. *active player*: `state.turn.seat`.

## Actions (plain dicts, from people, LLMs and bots alike)
| type | fields | when |
|---|---|---|
| `place` | `placements: [{"territory": t, "armies": n}, ...]`, sum must equal what is due | PLACEMENT, REINFORCE |
| `attack` | `from`, `to`, `stop_when_armies_left` (default 1), `advance` (optional) | ATTACK |
| `end_attacks` | | ATTACK, goes to MOVE |
| `move` | `from`, `to`, `armies` | MOVE, path through own territories; ends the turn |
| `end_turn` | | ATTACK or MOVE |
| `message` | `to`: seat or `"all"`, `text` | own turn, REINFORCE/ATTACK/MOVE |
| `offer` | `to`: seat, `terms`, `sources`, `text` (optional) | as `message` |
| `reply` | `id`, `text` (string or null = silence) | only the addressed seat |
| `answer` | `id`, `answer`: `accept`/`refuse`/`counter`, `sources` (accept, counter), `terms` (counter), `text` (optional) | only the addressed seat |

While `state.turn.open` is not empty, only `reply` and `answer` are allowed.

**Attack.** The engine rolls until the target is taken, or `armies[from] <= stop_when_armies_left`, or no free army is
left. Attack dice = min(attack_dice, free armies), defence dice = min(defend_dice, defenders). After a conquest `advance`
armies move in: at least the dice of the last roll (or all free armies if fewer), at most all free armies; default all free
armies. An `advance` outside that range is moved into it, never refused: a refusal after the rolls would reveal the dice.
Empty land (owner None) is taken without dice, with at least 1 army. A player who loses the last territory is out at once.

## Pact terms
```json
{"kind": "ceasefire", "rounds": 3, "secret": true, "stakes": {"0": 4, "2": 0}, "sweeteners": {"0": 0, "2": 1}}
```
- `kind`: `ceasefire`, `shared_border` (+ `max_armies` >= 1, `borders`: territory ids of both sides, at least one, each
  owned by one party and adjacent to a territory of the other), `joint_target` (+ `target`: a third, living seat),
  `end_pact` (+ `pact_id`; no rounds, no armies: ends that pact early, stakes return).
- `rounds` >= 1. The pact holds from the signing until the end of round `signed_round + rounds`: `last_round = signed_round + rounds`.
- `stakes`, `sweeteners`: armies per seat, missing = 0. Keys may arrive as strings; normalise to int.
- `sources`: `[{"territory": t, "armies": n}, ...]`, the sender's own armies for its stake plus sweetener together. The sum
  must match. Each player names only their own: the proposer in the offer, the other one in the answer. Fill the stake
  first, in the given order, then the sweetener. Every source keeps at least 1 army besides everything reserved there.

## Events
`{"no": 17, "round": 2, "turn_no": 6, "seat": 1, "type": "roll", "visible_to": null, "data": {...}}`. `seat` = active player.

| type | data |
|---|---|
| `game_started` | `order`, `owner`, `armies`, `names`, `fingerprint` (of the dice key) |
| `turn_started` | `armies_due`, `best_chance` |
| `placed` | `placements` |
| `attack_started` | `from`, `to`, `attacker`, `defender`, `armies`, `defenders` |
| `roll` | `from`, `to`, `attack`: [6,4,1], `defend`: [5,3], `attack_loss`, `defend_loss`, `position` in the dice stream |
| `conquered` | `from`, `to`, `armies`, `previous_owner` |
| `attack_ended` | `from`, `to`, `lost`, `killed`, `captured`, `chance` (risk taken by this attack), `turn_chance`, `needed`, `real_try` |
| `moved` | `from`, `to`, `armies` |
| `talked` | `from`, `to` (seat; emitted for private talk, visible to all, without content) |
| `message` | `id`, `from`, `to`, `text` (private: visible to both only) |
| `reply` | `id`, `from`, `to`, `text` or null (same visibility as the message) |
| `offer` | `id`, `from`, `to`, `terms`, `text` (visible to both) |
| `answer` | `id`, `from`, `to`, `answer`, `text` (visible to both) |
| `pact_signed` | `pact_id`, `a`, `b`, `terms` (public: all; secret: both) |
| `pact_conflict` | `pact_ids` (only the player who has the conflict) |
| `armies_left` | `seat`, `territories`: [[t, n], ...] (all; reason not told) |
| `pact_broken` | `pact_id`, `by`, `victim`, `terms`, `why` (all, also for secret pacts) |
| `pact_ended` | `pact_id`, `reason`: `time`/`agreed`/`replaced`/`last_two`/`eliminated`, `kept`: seats credited (visibility as signed) |
| `black_death` | `seat`, `loss`, `territories`: [[t, n], ...], `emptied`: [t] |
| `final_plague` | `round`, `losses`: {seat: n really lost}, `territories`, `emptied` |
| `eliminated` | `seat`, `by` (seat or null), `rank` |
| `fallback` | `seat`, `reason` |
| `turn_ended` | `idle`, `idle_streak`, `next_loss` |
| `round_ended` | `round` |
| `game_over` | `winner`, `ranking`: seats, best first, `reason` |
| `dice_revealed` | `key`, `fingerprint`: last event of every game |
| `dice_changed` | `fingerprint`: only in a copy made by store.fork: from here on new dice, positions start at 0. Rolls before it cannot be checked in the copy |

With `fog` on the engine also stores with each event that has army numbers a `clear_to`: the seats that may see them (one
list for each land where an event names several). `views.events_for` / `own_events` remove it. A seat that may not see them
gets `null` for the numbers, the lists of lost armies only with the lands it sees, and no `roll` at all of a fight it does
not see (the number of rolls says how many fell); its own `roll`s have no `position`. Own event numbers stay without gaps.
A living player who has lost a land sees the rolls of that fight, but not how many armies moved in: the land is out of sight.

## Modules
All rule functions change `state` in place and report through `emit(type, data, visible_to)`.

### odds.py
```python
def roll_distribution(attack_dice: int, defend_dice: int) -> dict[tuple[int, int], float]  # (attacker loss, defender loss) -> chance
def capture_chance(attackers: int, defenders: int, max_loss: int | None = None, attack_dice: int = 3, defend_dice: int = 2) -> float
def expected_losses(attackers: int, defenders: int, max_loss: int | None = None, attack_dice: int = 3, defend_dice: int = 2) -> tuple[float, float]
```
`attackers` = free armies (the one that stays behind is not counted). `max_loss`: stop once at least this many were lost
(None = fight to the end). `defenders <= 0` -> 1.0. `attackers <= 0` or `max_loss <= 0` with defenders -> 0.0. The defender
wins ties. Exact, cached, no recursion limit problems. Up to 300 v 300 exact in under a second the first time; larger
battles may be scaled down in proportion.

### dice.py
```python
class SecretDice:
    def __init__(self, key: bytes, position: int = 0)   # key: exactly 32 bytes
    @classmethod
    def fresh(cls) -> SecretDice                         # key from the operating system
    key: bytes; position: int
    def fingerprint(self) -> str                         # SHA-256 of the key, hex; safe to publish
    def below(self, n: int) -> int                       # 0..n-1, exactly uniform (rejection sampling), advances position
    def roll(self, count: int) -> list[int]              # dice 1..6 in rolled order
class ScriptedDice:                                      # for tests: fixed results, error when used up
    def __init__(self, rolls: Iterable[int] = (), picks: Iterable[int] = ())   # roll() takes from rolls, below() from picks
```
Same key and position give the same results. Stream: HMAC-SHA256(key, counter).

### worldmap.py
```python
def validate(world: WorldMap) -> None          # ValueError with a clear reason
def small_map() -> WorldMap                    # hand-made: 12 territories, 3 regions, with coordinates and polygons
def region_bonus(size: int) -> int             # half, rounded up
def owned_regions(state, seat) -> list[int]
```

### worldgen.py
```python
def generate(settings: Settings, code: str | None = None) -> WorldMap   # same settings + code -> same map; None = new code
def fairness(world: WorldMap, players: int) -> dict                      # numbers and "ok": bool with "reasons"
def encode(settings, seed: int) -> str;  def decode(code: str) -> tuple[Settings, int]
```
May use `random.Random(seed)`: maps have nothing to do with the dice.

### settings.py
```python
SPECS: dict[str, Spec]       # one per Settings field: name, group, label, help, kind, default, minimum, maximum, choices, advanced
PRESETS: dict[str, dict]     # quick, standard, campaign, pure_strategy, snake_pit, duel
def make(preset: str = "standard", **changes) -> Settings    # validated
def check(settings: Settings) -> list[str]                    # problems in plain words, empty = fine
def describe() -> list[dict]                                  # SPECS as JSON for a settings screen
```
`interviews` is a bool in the "Ending" group, default on: ask each AI seat once after the game is over
(see `llm/interview.py`).

### pacts.py
```python
def check_terms(state, terms, a: int, b: int) -> dict          # normalised copy, or RuleError
def check_sources(state, seat, terms, sources) -> tuple[list, list]   # (stake [[t, n]], sweetener [[t, n]])
def sign(state, a, b, terms, sources_a, sources_b, emit) -> Pact      # reserves armies, warns about conflicts
def on_attack(state, attacker, defender, emit) -> None          # before the first roll: breaks ceasefires between the two
def on_turn_end(state, seat, emit) -> None                      # checks shared_border of `seat`, then collects reserved armies
def on_round_end(state, emit) -> None                           # settles pacts whose last_round is over
def on_eliminated(state, seat, emit) -> None
def on_last_two(state, emit) -> None
def end_early(state, pact_id, emit) -> None
def ceasefire_yield(state, seat) -> int   # `pact_yield` per distinct partner with an active public ceasefire signed in an earlier round, still in force, partner alive, more than two players alive; secret ceasefires give nothing
```
Breaking: status `broken`; the breaker's `pacts_broken` goes up by one. If the armies were not collected yet: the breaker's
reserved stake and sweetener leave the board and go to the victim's `reserve`; the victim's reservation is lifted. If they were
collected: both stakes go to the victim's `reserve`. (A victim eliminated before the next reinforcement loses the reserve.)
Collecting: stakes and sweeteners leave the board, each sweetener goes to the partner's `reserve`.
Ending in time, agreed or last two: each stake returns to its owner's `reserve` (not collected yet: reservation lifted); both get
`pacts_kept` +1 only when it ran out in time. Per pair only one active pact of each kind: `sign` ends the old one first (`replaced`,
no credit, stakes back, a sweetener that was not collected yet is paid at once, as in every other end without a break; `agreed` when a public pact gets a secret successor). joint_target at its end: seats in `tried` are credited; seats not in `tried` but in
`reachable` broke it (both can break it; stakes of breakers go to the partner if the partner tried, else are destroyed);
seats in neither: neutral. Target eliminated earlier: same check at once, but nobody breaks it: seats in `tried` are credited.
A joint_target with at least one breaker ends as `broken` (`broken_by`: the first of them; one `pact_broken` event each).
shared_border: a named land that changes hands after the signing no longer counts, for nobody (`taken`; a view shows the list when
it is not empty).
Taking armies off the board always leaves one behind, also when fighting left fewer than were promised.
Eliminated party: pact `void`, their stake is destroyed, the partner's stake returns to the partner.

### talk.py
```python
def send_message(state, seat, to, text, emit) -> None
def make_offer(state, seat, to, terms, sources, text, emit) -> None
def reply(state, seat, talk_id, text, emit) -> None
def answer(state, seat, talk_id, answer, terms, sources, text, emit) -> None
def awaiting(state) -> list[dict]      # [{"seat": 2, "kind": "reply" | "answer", "id": 5}]
def silence(state, seat, emit) -> None # answers everything open for that seat with null / refuse
```
Entries in `turn.open`: `{"id", "kind": "message"|"offer", "from", "to", "public", "text", "terms", "sources"}`; a public message makes
one entry per living other seat, all with the same id. An offer uses one of `messages_per_turn`. A counter replaces the
offer (new id, addressed to the other side); when the active player answers a counter with another counter, it uses one more
message. After `offers_per_pact` offers in one talk only accept or refuse remain. Text is cut to
`message_length`; control characters are removed.

### plague.py
```python
def best_chance(state, seat, armies_due: int, target: int | None = None) -> float
def start_turn(state, seat) -> None              # fills best_chance, best_by_target and pacts' `reachable` (pacts.sign does it for the seat on turn, before MOVE); needs turn.armies_due
def record_reach(state, seat: int, due: int = 0) -> None   # pacts' `reachable`: at the start of the turn, before each attack and after each capture
def before_attack(state, seat: int, defender: int | None) -> None   # a target out of reach at the start of the turn gets its best_by_target now
def record_attack(state, defender: int | None, free_before: int, defenders: int, lost: int, captured: bool) -> float   # returns this attack's chance
def turn_chance(state) -> float                  # 1 - fail_chance
def needed(state) -> float                       # effort_share * best_chance
def real_try(state, target: int | None = None) -> bool   # captured, or turn_chance >= needed; with target: only attacks on that seat
def next_loss(state, seat) -> int
def tried_target(state, pact) -> bool            # real_try against its target; in the turn of the signing only attacks after it (signed_turn -1 = older save: the whole turn)
def end_turn(state, seat, dice, emit) -> None    # marks `tried` in joint pacts, idle count, Black Death
def final_plague(state, dice, emit) -> None      # at the end of round final_plague_round and every later one, all players at once
def take_armies(armies: dict[int, int], count: int, dice) -> dict[int, int]   # {territory: lost}, last armies only when all are at 1
```
best_chance: over all own territories next to foreign or empty land: attackers = free armies there + armies_due, fought to the end.
Risk taken by an attack = `capture_chance(free_before, defenders, max_loss=lost)`, captured = 1.0. An attack
with `lost == 0` and no capture has chance 0. Losses emptying a territory set its owner to None. In a Final Plague round the
own Black Death loss of that round is not taken twice: each player loses max(final loss, what the Black Death would take), and
`end_turn` skips the loss in such rounds but still counts. Final loss in round r = plague_first * plague_growth ** (r - final_plague_round).

### victory.py
```python
def score(state, seat) -> int                    # territories + bonuses of complete regions
def eliminate_if_empty(state, seat, by, emit) -> bool   # owner of nothing -> alive False, rank set, pacts.on_eliminated, last two -> pacts.on_last_two
def eliminate_many(state, before: dict[int, tuple[int, int]], emit) -> None   # Final Plague: before = seat -> (territories, armies); ranks by that; if all die, the best one wins
def check_end(state, emit, round_end: bool) -> bool     # sets winner, phase OVER, all ranks, emits game_over
```
Rank of an eliminated player = number of players still alive after that elimination + 1.

### engine.py
```python
class Game:
    state: GameState; dice; events: list[dict]
    @classmethod
    def new(cls, settings, world, dice, names: list[str], order: list[int] | None = None, owner: list[int | None] | None = None) -> Game
    def act(self, seat: int, action: dict) -> list[dict]      # the new events, or RuleError with nothing changed
    def awaiting(self) -> list[dict]                           # who must do something: open replies, else {"seat", "kind": "turn"}
    def allowed(self, seat: int) -> list[str]                  # action types possible now
    def attacks(self, seat: int) -> list[dict]                 # {"from","to","free","defenders","owner","chance"} for every possible attack
    def fallback(self, seat: int, reason: str) -> list[dict]   # open talk -> silence; own turn -> place on the most threatened border, end turn
    def to_dict(self) -> dict;  @classmethod from_dict(cls, d, dice) -> Game
def reinforcement(state, seat) -> int                          # without `reserve`; includes `pact_yield` ceasefire yield
```
Order of a turn: `reserve` + reinforcement -> armies_due; plague.start_turn; player acts; at the end: plague.end_turn,
pacts.on_turn_end, eliminations, check_end. After the last living player: pacts.on_round_end, check_end(round_end=True),
final_plague + eliminate_many, check_end, `round_ended`, next round. Territories are dealt at random with `dice` when `owner`
is None: evenly, leftovers empty.

### bots.py
```python
class Bot(Protocol):
    def act(self, view: Game, seat: int) -> dict               # one action for game.act; must also answer talk
BOTS: dict[str, type]   # random, greedy, defender, opportunist, pacifist (never attacks), faker (token attacks only), traitor (signs pacts and breaks them)
```
Bots take their own `random.Random(seed)`. They read the game but never change it.

### views.py
```python
def view(game: Game, seat: int) -> dict        # everything this seat may know, nothing else; JSON-ready
def facts(game: Game, seat: int) -> dict       # the fact block from PLAN.md section 4
def spectator(game: Game) -> dict              # everything except dice key
def events_for(events, seat: int | None) -> list[dict]
def own_events(events, seat: int) -> list[dict]
```
With the `fog` setting on, a seat sees `armies` only for its own lands, lands touching one of its own (borders and sea
routes) and lands of a ceasefire / shared-border partner; everywhere else `armies` is `null`. Knocked-out seats and
spectators (minds open) see every count; a host who watches a game with people sees none. `fog_clear_to(state, territories)` lists the seats allowed to see a set of
territories' counts; the engine marks each army-number event with `clear_to`, and `events_for` / `own_events` redact
the numbers for everyone else (see Events).

### store.py
```python
class Store:                                   # SQLite, one file, safe against being killed at any moment
    def __init__(self, path)
    def create(self, game: Game, dice, meta: dict) -> str           # game id
    def append(self, game_id, game: Game, new_events: list[dict]) -> None   # one transaction: events + snapshot
    def load(self, game_id) -> tuple[Game, dict]                     # verifies the hash chain, else SaveError
    def fork(self, game_id, event_no: int) -> str                    # copy from an older snapshot, new dice, meta["counted"] = False
    def add_thoughts(self, game_id, thoughts: list[dict]) -> None    # diary and thinking, so that report and diaries survive a restart
    def thoughts(self, game_id) -> list[dict]                       # several per event number are normal
    def set_meta(self, game_id, **changes) -> dict                   # merge into meta in one transaction, returns the new meta
    def list(self) -> list[dict];  def delete(self, game_id) -> None  # list: {id, meta, events, thoughts}
    def export(self, game_id) -> bytes;  def import_(self, data: bytes) -> str
```

A save file is foreign data: it never names classes or modules, only `Game` and `SecretDice` (tests: `ScriptedDice`) are built.
The store is used by several threads at once. Snapshots hold the state without `events` (the chain has them), so a save grows
in line with the length of the game. A running game's export contains the dice key: only for the admin or host.

Integrity: every snapshot carries a `sha256` over (its event's hash, the state text, the dice text) and the game `meta` its own
`sha256`, both written in the same transaction as their data; `load`/`import_`/`export` re-check every present hash
(`snapshot_edited`/`meta_edited`), and the stored dice key must hash to the fingerprint the last `game_started`/`dice_changed`
promised (`dice_edited`). Saves from before these columns existed have no hash and are accepted, never rejected. The digests are
unkeyed: they stop an edit by hand, not somebody who recomputes them.

Server and saves:
- `counted`, `recorded`, `cheat`, `open_minds`, `seats` in meta are written with `set_meta` the moment they change, so a restart never
  makes a cheated game count or puts a game on the scoreboard twice. An imported game is never counted.
- `POST /api/import` only stores the save and answers `{"id"}`. `open` starts it, always paused. Seats of a save are checked like at creation.
- A cloud budget is only made from `cloud_requests` in the body of the call that starts the game (create, open, fork), never from a
  save. `continue` and `replace` go on with the same budget.
  When it is used up the game waits (`offline`, no emergency moves) until `resume` or `continue` brings a new `cloud_requests`: that many more
  from then on. The host's view has `cloud: {limit, used}`.
- Export of a running game: admin token only (it holds the dice key, and the host may be a player). When over: every seat too.

### elo.py
```python
def update(ratings: dict[str, float], ranking: list[list[str]], k: float = 24) -> dict[str, float]   # best first, inner list = tie; same setup twice: no change between them
class Scoreboard:  # SQLite or JSON file: record(result), table(), history(setup)
def setup_key(model: str, thinking: str, personality: str | None) -> str
```

### llm/connect.py
```python
@dataclass class Reply: text: str; thinking: str; seconds: float; tokens_in: int; tokens_out: int; finish: str
class ChatModel:   # OpenAI-compatible, streaming, urllib only
    def __init__(self, url, model, key=None, effort="xhigh", max_tokens=32000, slots=1)
    def ask(self, messages, timeout: float, on_text=None, on_thinking=None) -> Reply   # raises Offline or TooSlow
    def models(self) -> list[str];  def efforts(self) -> list[str]
def nearest_effort(wanted: str, supported: list[str]) -> str
```

### llm/protocol.py
```python
def instructions(settings, personality: str | None = None) -> str       # neutral rules text for the system message
def request(view: dict, facts: dict, kind: str, diary: list[str], error: str | None = None) -> str
def parse(text: str, kind: str) -> tuple[list[dict], str]               # (actions for Game.act in order, diary line) or BadAnswer with an exact reason
```

With the setting `talk_question` the LLM seat asks a question of kind `talk` once per turn, before the first `turn` question and only while
nothing was said yet. Answer: `{"diary", "message" | "offer"}` or `"message": null`. A bad or late answer means "nothing to say", never a
fallback, and it is not repeated. Measured with 3 local models on 10 positions each: 12 of 30 started talk, without the question 0 of 30.
Kinds: `placement`, `turn` (place and optional message), `attack`, `move`, `reply`, `answer`. Rival text is always quoted as
data, never placed where instructions stand.

### llm/seat.py
```python
class LlmSeat:  # keeps the diary; one retry, then None so the caller uses Game.fallback
    def __init__(self, model: ChatModel, settings, personality=None, time_limit=600, diary: list[str] | None = None)
    def decide(self, game: Game, seat: int, waiting: dict, error: str | None = None, on_text=None, on_thinking=None) -> list[dict] | None
    last_thinking: str; last_diary: str; last_reply: Reply | None    # of the latest decide(), for the replay
```
`error`: the engine refused the previous answer with this reason; decide() then makes exactly one attempt and tells the model.

### llm/interview.py
```python
def questions(view: dict, seat: int, notes: list[str] | None = None) -> list[dict]  # system + user messages, at most 6000 letters, three questions
def clean(text) -> str                          # plain text only, at most 700 letters, cut at a sentence
def run(seats, ask, save, stop=None) -> list[dict]  # each AI seat once, in order, 120 s, low effort
```
After the game is over and saved, each LLM seat is asked once (setting `interviews`, default on; never in
tournament games, which have no save to keep the answers in). The prompt holds only plain facts of that
seat by table name: final places, rounds, how it was knocked out and by whom, pacts kept and broken by
either side, and its own last notes quoted as data. No model, personality, effort or person/LLM marker is
told to the model, and no other player's text is included. A seat that fails gets `{"seat", "text": "",
"reason"}` with one plain reason and never stops the others; answers are kept in the save's meta under
`interviews` (`{"state": "running"|"done", "items": [{"seat", "text", "reason"}]}`). Interviews never
change an event, the scoreboard or a rating. A cloud seat spends the game's `Budget` and is skipped when
it is used up.

### watch.py, watch.html
Read-only page for games without people, until the real front end exists: `python -m pactbreaker.watch game.json --folder DIR`,
later `--replay DIR/game.json`. Every action is in `DIR/games.db` at once; `--resume` with the same config goes on after a stop or a kill. Shows every secret except the dice key. `GET /data?after=REVISION` = new or grown records,
status, `spectator` view with labels. Labels (which model plays) are never told to the models. Model text only via `textContent`.

### simulate.py
```python
def play(game: Game, bots: dict[int, Bot], max_actions: int = 200_000) -> dict   # result summary, raises on any rule violation
def check_invariants(before: dict, events: list[dict], game: Game) -> None         # armies never appear or vanish unexplained, owners consistent
python -m pactbreaker.simulate --games 1000 --bots greedy,greedy,opportunist,defender --players 4 [--json out]
```

### report.py
```python
def html(game: Game, thoughts: list[dict], models: dict[int, str]) -> str   # one self-contained page: map, turns, talk, thoughts, pacts; all text escaped
```

### estimate.py
```python
def decisions(settings) -> tuple[float, float, float]                       # low, expected, high number of LLM decisions
def duration(settings, seats: list[dict]) -> dict                            # {"low","expected","high" seconds, "slowest"}; seats: seconds per decision, server
```

## Second wave: running and serving games

### runner.py
```python
class Runner:   # plays one game in its own thread: asks bots and LlmSeats, waits for people, saves after every action
    def __init__(self, game: Game, seats: list[dict], store: Store | None, game_id: str | None, publish=None, sleep=time.sleep)
    def start(self) -> None;  def stop(self) -> None            # stop: after the current action, saved
    def pause(self, on: bool) -> None                           # takes effect between turns; status "pausing" then "paused"
    def submit(self, seat: int, action: dict, number: int) -> list[dict]   # a person's action; `number` = events so far, else RuleError("stale")
    def replace(self, seat: int, spec: dict) -> None            # another LLM or bot takes a seat; the game no longer counts
    def status(self) -> dict                                    # state: running|pausing|paused|offline|waiting|stopped|error|over, seat, since, message (the server adds seconds: how long this has been so)
    thoughts: list[dict]                                        # {"no", "seat", "turn_no", "kind": "diary"|"thinking", "text"}
```
Seat spec: `{"kind": "person"|"llm"|"bot", "name", "bot", "model_id", "effort", "personality", "time_limit"}`. A model that raises
`Offline`: save, state `offline`, try again every 60 s, go on when it is back. Time ran out or two bad answers: `game.fallback`.
`publish(kind, data)` is called for `event`, `text`, `thinking`, `diary`, `status`.

How an LLM answer is played: actions run in order while it is still this seat's move and nothing is open. An action refused before
anything of the answer was played: ask once more with `error`, then `game.fallback`. Refused later: drop the rest and ask
afresh. A message leaves something open: drop the rest, collect the answers, ask afresh. People: `time_limit` seconds per turn and
`reply_limit` per reply in their seat spec (None = no limit), then `game.fallback`. Pausing only when `state.turn_no` has changed.

A failed save is never a lost move. Every action and its save are one step: the game checkpoints state, events and dice first, and a
refused save puts the game back exactly and raises `SaveFailed`. A person's `submit` then answers `RuleError("save_failed", ...)` (400)
and the same action may be sent again; in the runner thread the turn retries like an `offline` model (state `offline`, "the game cannot
be saved, trying again") and goes on with a fresh question, so a model answer is never played twice. `stop()` returns within
`STOP_JOIN_SECONDS` even with a stuck save, and an errored runner is brought back by the host's continue.

### models.py
```python
class ModelBook:   # JSON file, readable by its owner only; keys never leave it
    def add(self, name, url, model, key=None, effort="xhigh", slots=1, cloud=False) -> str;  def remove(self, model_id) -> None
    def list(self) -> list[dict]      # without keys, "has_key": bool
    def identity(self, model_id) -> (model, effort) | None  # also of a removed model: its running games keep their rating
    def open(self, model_id, effort=None) -> ChatModel
    def test(self, model_id) -> dict  # {"verdict": "ready"|"slow"|"unsuitable", "why", "seconds", "legal": "5/5", "efforts": [...]}
```
Cloud models refuse to open unless `allow_cloud=True` was set for that game together with a request limit.

### server.py
`python -m pactbreaker.server --port 8140 --data DIR [--host 127.0.0.1]`. `http.server.ThreadingHTTPServer`, JSON, live updates as Server-Sent Events.

| Call | Meaning |
|---|---|
| `GET /api/settings` | `describe()` and presets |
| `POST /api/settings/check` | problems and time estimate. A seat with `model_id` (and `effort`) is timed with what that model took per answer in games finished here, once there are 10 answers (`pace.json`); `estimate.measured` lists those seats (admin only) |
| `GET/POST /api/models`, `DELETE /api/models/ID`, `POST /api/models/ID/test` | model book |
| `GET /api/games`, `POST /api/games` | list; create `{settings, seats, world_code?, open_minds?}` -> `{id, host_token, seat_tokens}` |
| `GET /api/games/ID` | view for the caller's token: seat, host (watching) or none |
| `GET /api/games/ID/live?after=NO` | SSE: events, text, status this caller may see |
| `POST /api/games/ID/act` | `{action, number}` with a seat token; `number` comes from the last view |
| `POST /api/games/ID/pause`, `/resume`, `/stop`, `/continue`, `/fork`, `/replace` | host token. A saved game whose model was removed from the book opens paused, and so does a copy made with `/fork`; `/resume` and `/continue` answer 409 `model_gone` until `/replace` has given that seat to another. `/fork` with people at the table only when the minds are open (409 `still_secret`); its body may show `seat_token`: that seat keeps a key in the copy, the other people join with the new room code |
| `POST /api/games/ID/watch` | host only: `{}` or `{"minds": bool}` -> `{"watch_token"}` (a new one ends the old); `{"off": true}` ends the link and closes its streams. The watch token works only for `GET /api/games/ID`, `.../live` and `.../thoughts` (thoughts only when minds are open for a watcher); every POST with it gets 403. Only its SHA-256 hash is kept, in a token vault like the others, so it survives a restart and ends with the game. A watcher sees the outsider view (`views.view` with a seat nobody has) while the game runs — public board, public talk and public pacts only, no army numbers under fog — even in an open-minds game, unless `{"minds": true}` was asked for and no person plays; after the game is over, the watcher sees what everybody at the table sees (`views.spectator`). |
| `GET /api/games/ID/report`, `/export`; `POST /api/import` | |
| `POST /api/games/ID/cheat` | opens all thoughts for all people, marks the game as not counted, tells everyone |
| `GET /api/games/ID/interviews` | same rights as `GET /api/games/ID` (seat, host or watch token); `409` while the game runs, else `{"state": "running"\|"done", "items": [{"seat", "text", "reason"}]}` from the save's meta |
| `GET /api/scoreboard` | |
| `GET /api/habits` | how each model and bot setup plays: `{entries: [{setup, games, style, numbers}]}`, the same rights as the scoreboard; people never appear here |
| `GET /api/speech`, `POST /api/speech`, `POST /api/speech/find`, `POST /api/speech/try` | speech settings (admin to change; the admin view also gets url, model, voices and `has_key`, never the key), discovery of models and voices, and one try sound, without saving |

Three kinds of token: **admin** (file `admin-token` in the data folder, printed at start: models, creating, importing, reopening and
listing saved games), **host** (one game) and **seat** (one person in one game). The server keeps only SHA-256 hashes of game tokens, in `game-tokens.json` in the data folder; after a restart a game opens by itself,
paused, at the first request with one of its old tokens (a cloud model then needs a new `cloud_requests` with `resume` or `continue`). `POST /api/games/ID/open` loads a saved game, paused, with
new tokens. Report and export hold every secret, so they are closed until thoughts may be seen. `cloud_requests` in the body of a new
game is the request limit all its cloud models share.

Numbers never give away hidden things: while minds are closed every caller gets the events numbered 1, 2, 3, ... for them alone, in
the view, the stream (`after` counts the same way) and the answer to an action. Public pacts are numbered 0, 2, 4, ..., secret ones get
odd numbers counted per pair, and a wrong pact number always gets the same refusal. When minds open, load the view again:
from then on events, `number` and `after` are the real ones. The reason in a `fallback` event is public, so it is a fixed text; what was
wrong is a note among the thoughts.

Tokens: 32 random bytes, header `Authorization: Bearer`, compared in constant time. Thoughts and secrets of others: only in games
without people, with open minds, after a cheat, or when the game is over. Bodies over 1 MB, bad JSON, unknown paths and wrong
types get a clean 4xx answer; errors never show paths, keys or stack traces. `Host` headers other than IP addresses, `localhost` or
`--allow-host` names are refused, and no CORS headers are sent.

### series.py
Plays a test series: many games by themselves, for comparing LLMs fairly.
```python
def schedule(world_seeds: list[int], entrants: list[dict], players: int, variants: list[dict]) -> list[dict]
    # one dict per game: {"id", "world_seed", "seats": [entrant, ...], "variant": {setting: value}}
    # every world is played once per rotation of the seats and once per variant (e.g. {"messages_per_turn": 0} against {}),
    # so luck of the map and of the seat falls on everybody alike
class Series:
    def __init__(self, folder, games: list[dict], settings: Settings, make_runner, scoreboard=None, setup_of=None)
    def run(self, max_games: int | None = None, stop: threading.Event | None = None) -> None   # one after another; goes on after a restart
    def progress(self) -> dict     # {"done", "total", "running", "failed": [{"id", "why"}]}
    def summary(self) -> dict      # per entrant: games, wins, mean place, land over time, pacts offered/kept/broken, retries, fallbacks, seconds; per variant
```
`make_runner(game_spec, settings) -> Runner` is given by the caller. Results are appended to `results.jsonl` in the folder, one line
per finished game, written before the next game starts. A game is never counted twice, also not after a crash between two writes.
Differences between two entrants or variants come with the number of games and a 95 % interval; with too few games the summary
says so in words instead of naming a winner.
Variants are compared per entrant: same entrant, same seat, same world, once with each variant. An average over all seats would
always be (players + 1) / 2. Below 10 pairs no winner is named; the interval uses Student's t.

`Runner.stats[seat]` = `{"questions", "retries", "seconds"}` of the LLM seats; `LlmSeat.last_attempts` = how often the last
`decide` asked the model for the action itself (the short question
whether it wants to talk is no attempt). A program mistake during `decide` becomes the fallback reason "program error"; details only in `Runner.last_error`.

### tune.py
Measures whether the rules are fair and how long games last, with bots, in parallel processes (`processes`, default: half the cores).
```python
def measure(settings: Settings, bots: list[str], games: int, first_seed: int = 1, processes: int | None = None) -> dict
    # {"games", "win_by_turn_position": [share], "win_by_start_area": [share], "win_by_bot": {name: share}, each with a 95 % interval,
    #  "rounds": {"p25", "p50", "p75", "p90", "max"}, "plague_ended": share, "first_elimination_round": median, "failed": [{"seed", "why"}]}
def fair(result: dict, tolerance: float = 0.02) -> tuple[bool, str]    # shares within 1/players +- tolerance, and enough games to tell
def final_plague_table(player_counts, territory_counts, games) -> dict # dynamic default round: later than 3 of 4 games needed without it
python -m pactbreaker.tune --players 4 --territories 42 --bots greedy,greedy,greedy,greedy --games 20000 [--json out]
```
Bots change places from game to game, so a strong bot does not look like a strong seat. The same seeds give the same result with any
number of processes.

Events are numbered from 1. Who has no starting armies to place is skipped in PLACEMENT.

### verify.py
```python
def verify(events: list[dict], settings: Settings, world: WorldMap) -> list[str]   # problems, empty = honest
python -m pactbreaker.verify EXPORT_FILE
```
Proof that nobody touched the dice: the revealed key fits the fingerprint in the first event; `SecretDice(key, position)` gives exactly
the dice of every `roll` event; the positions only go forward, no part of the stream is used twice, and a gap appears only where
the plague picked armies (or at the start: turn order and dealing); losses follow from the dice.
