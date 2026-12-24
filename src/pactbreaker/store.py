"""Save store: SQLite with a hash chain over the events.

A `Store` keeps one SQLite file on disk holding saved games. Every write
(`create`, `append`, `fork`, `delete`, `import_`, `add_thoughts`, `set_meta`) runs in a
single SQLite transaction, so the store is safe against being killed at any moment: a
process that dies midway leaves the previous or the next snapshot, never a half-written one.

The game is always `pactbreaker.engine.Game`, imported normally from the same package.
A save is foreign data: it never names classes or modules. The dice are stored as a kind
word — "secret" (the key as a 32-byte hex string plus its position) or "scripted" (the
remaining rolls and picks) — and rebuilt the same way. Anything else is `SaveError`.

Events carry a hash chain: `H_i = sha256(H_{i-1} | i | json(event_i))`, starting at
`H_0 = GENESIS`. `load`, `export` and `import_` re-verify the whole chain, the snapshots
and every stored value, and refuse to use a save that fails. Event numbering is 1-based by
position in the chain; the engine's own `"no"` field is stored as data, never interpreted.

Snapshots hold the game state WITHOUT the events (they come from the chain when loading,
exporting or forking) and, after the first snapshot, without the world and settings
(they never change during a game, and a later snapshot is filled in from the first one).

The store may be shared between threads: an RLock guards every public method, and the
connection is opened with `check_same_thread=False`.

Errors:

- `SaveError`: a damaged, unreadable, over-limit or foreign save, an unknown game id,
  or a dice record that cannot be rebuilt. Loading never raises anything else.
- `ValueError`: a caller mistake (bad meta, bad thoughts, new_events that do not match
  `game.events`).
- `TypeError`: an argument of the wrong type.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game

__all__ = ["Store", "SaveError", "TokenVault", "hash_token"]

FORMAT = "pactbreaker-save"
FORMAT_VERSION = 2
GENESIS = "pactbreaker-save-v2"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS games (
        id TEXT PRIMARY KEY,
        meta TEXT NOT NULL,
        meta_hash TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS events (
        game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        no INTEGER NOT NULL,
        data TEXT NOT NULL,
        hash TEXT NOT NULL,
        PRIMARY KEY (game_id, no)
    )""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        event_no INTEGER NOT NULL,
        state TEXT NOT NULL,
        dice TEXT NOT NULL,
        hash TEXT,
        PRIMARY KEY (game_id, event_no)
    )""",
    """CREATE TABLE IF NOT EXISTS thoughts (
        game_id TEXT NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        no INTEGER NOT NULL,
        data TEXT NOT NULL,
        id INTEGER PRIMARY KEY AUTOINCREMENT
    )""",
)

# limits for every JSON value a save may carry
_MAX_DEPTH = 100
_MAX_STRING = 1_000_000
_MAX_NUMBER = 10**18
_MAX_DOC_BYTES = 16 * 1024 * 1024
_KNOWN_TOP_KEYS = {"format", "version", "meta", "meta_hash", "events", "snapshots", "thoughts"}


class SaveError(Exception):
    """A save is damaged, unreadable or cannot be rebuilt. `code` is stable for programs."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# -- JSON helpers -----------------------------------------------------------------

def _check_number(number: Any, what: str) -> None:
    if isinstance(number, bool):
        return
    if isinstance(number, int):
        if abs(number) > _MAX_NUMBER:
            raise ValueError(f"{what}: huge number {number!r}")
        return
    if isinstance(number, float):
        if math.isnan(number) or math.isinf(number):
            raise ValueError(f"{what}: not a finite number")
        if abs(number) > _MAX_NUMBER:
            raise ValueError(f"{what}: huge number {number!r}")
        return
    raise ValueError(f"{what}: not a JSON number ({type(number).__name__})")


def _check_json(value: Any, what: str, depth: int = 0) -> None:
    """Reject anything that is not plain JSON with sane size, numbers and nesting.

    Recurses; callers catch RecursionError and turn it into a clean SaveError.
    """
    if depth > _MAX_DEPTH:
        raise ValueError(f"{what}: too deeply nested (>{_MAX_DEPTH})")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        _check_number(value, what)
        return
    if isinstance(value, float):
        _check_number(value, what)
        return
    if isinstance(value, str):
        if len(value) > _MAX_STRING:
            raise ValueError(f"{what}: string too long ({len(value)} chars)")
        return
    if isinstance(value, list):
        for item in value:
            _check_json(item, what, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{what}: dict keys must be strings ({type(key).__name__})")
            if len(key) > _MAX_STRING:
                raise ValueError(f"{what}: key too long")
            _check_json(item, what, depth + 1)
        return
    raise TypeError(f"{what}: not JSON-serializable ({type(value).__name__})")


def _jsonify(obj: Any) -> Any:
    """Convert anything the engine hands us into plain JSON types.

    The engine's dataclasses produce tuples (world polygons, edges) and non-string
    dict keys (best_by_target, offers_made, stakes); both must become lists and
    strings before the JSON check ever sees them.
    """
    if isinstance(obj, dict):
        return {_jsonify_key(k): _jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonify(v) for v in obj]
    return obj


def _jsonify_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, bool):
        return "true" if key else "false"
    if isinstance(key, int):
        return str(key)
    if isinstance(key, float):
        return str(key)
    raise TypeError(f"dict key must be a string, int or float (got {type(key).__name__})")


def _dumps(obj: Any, what: str = "value") -> str:
    obj = _jsonify(obj)
    try:
        _check_json(obj, what)
    except RecursionError as exc:
        raise TypeError(f"{what}: too deeply nested") from exc
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        # the walker did not see it but the dumper will: a circular reference,
        # a non-serialisable leaf the walker's depth budget allowed
        raise TypeError(f"{what}: not JSON-serializable ({exc})") from exc


def _reject_number(value: Any) -> Any:
    # constants like NaN/Infinity are not valid JSON; huge finite numbers pass the
    # parse and are caught by _check_json on the parsed value instead
    raise ValueError(f"invalid number {value}")


def _loads(text: str, what: str = "value") -> Any:
    if not isinstance(text, str):
        raise SaveError("bad_json", f"{what} is not a string")
    if len(text) > _MAX_DOC_BYTES:
        raise SaveError("bad_json", f"{what} is too large ({len(text)} bytes)")
    try:
        obj = json.loads(text, parse_constant=_reject_number)
    except (RecursionError, ValueError) as exc:
        raise SaveError("bad_json", f"{what} is not valid JSON ({exc})") from exc
    try:
        _check_json(obj, what)
    except RecursionError as exc:
        raise SaveError("bad_json", f"{what}: too deeply nested") from exc
    except (TypeError, ValueError) as exc:
        raise SaveError("bad_json", f"{what}: {exc}") from exc
    return obj


def _hash_event(prev: str, no: int, data: str) -> str:
    h = hashlib.sha256()
    h.update(prev.encode("utf-8"))
    h.update(b"\x00")
    h.update(str(no).encode("utf-8"))
    h.update(b"\x00")
    h.update(data.encode("utf-8"))
    return h.hexdigest()


def _snapshot_hash(event_hash: str, state_text: str, dice_text: str) -> str:
    """SHA-256 over the event hash this snapshot sits on, the exact state text, the exact
    dice text (NUL-separated). Stops a hand edit of a snapshot; not a keyed MAC, so it
    cannot stop someone who recomputes it (the dice fingerprint check is the backstop)."""
    h = hashlib.sha256()
    h.update(event_hash.encode("utf-8"))
    h.update(b"\x00")
    h.update(state_text.encode("utf-8"))
    h.update(b"\x00")
    h.update(dice_text.encode("utf-8"))
    return h.hexdigest()


def _meta_hash(meta_text: str) -> str:
    """SHA-256 over the exact meta text."""
    return hashlib.sha256(meta_text.encode("utf-8")).hexdigest()


def _check_dice_fingerprint(events: list[dict], dice: Any) -> None:
    """The stored dice key must hash to the fingerprint the events promised (the last
    `game_started` or `dice_changed`). Scripted dice (no key) and saves that promised no
    fingerprint are skipped. Independent of the snapshot hash: it also catches an edited
    key in an older save that has no snapshot hash."""
    if not hasattr(dice, "key"):
        return
    promised = None
    for ev in reversed(events):
        if ev.get("type") in ("game_started", "dice_changed"):
            promised = (ev.get("data") or {}).get("fingerprint")
            break
    if not promised or promised == "scripted":
        return
    if hashlib.sha256(dice.key).hexdigest() != promised:
        raise SaveError(
            "dice_edited", "the dice key does not match the fingerprint promised in the events"
        )


def _dice_record(dice: Any) -> dict[str, Any]:
    """Describe the dice so a later load can rebuild it."""
    if isinstance(dice, SecretDice):
        key = dice.key
        hex_key = key.hex() if isinstance(key, (bytes, bytearray)) else str(key)
        return {"kind": "secret", "key": hex_key, "position": int(dice.position)}
    if isinstance(dice, ScriptedDice):
        # ScriptedDice has no public accessor for what remains; they are the same
        # package, so read the attributes directly
        return {"kind": "scripted", "rolls": list(dice._rolls), "picks": list(dice._picks)}
    raise TypeError(f"cannot serialise dice of type {type(dice).__name__!r}: only SecretDice and ScriptedDice are saved")


def _dice_from_record(record: Any) -> Any:
    """Rebuild a dice object from a record. SaveError for anything else."""
    if not isinstance(record, dict):
        raise SaveError("bad_dice", "dice record is not an object")
    record = dict(record)
    kind = record.get("kind")
    allowed = {
        "secret": {"kind", "key", "position"},
        "scripted": {"kind", "rolls", "picks"},
    }.get(kind)
    if allowed is None:
        raise SaveError("bad_dice", f"unknown dice kind {kind!r}")
    unknown = set(record) - allowed
    if unknown:
        raise SaveError("bad_dice", f"unknown dice record keys: {sorted(unknown)}")
    try:
        if kind == "secret":
            key = record.get("key")
            position = record.get("position", 0)
            if not isinstance(key, str):
                raise ValueError("dice key must be a hex string")
            key_bytes = bytes.fromhex(key)
            if not isinstance(position, int) or isinstance(position, bool) or position < 0:
                raise ValueError("dice position must be a non-negative int")
            return SecretDice(key_bytes, position)
        rolls = record.get("rolls", [])
        picks = record.get("picks", [])
        if not isinstance(rolls, list) or not isinstance(picks, list):
            raise ValueError("dice rolls and picks must be lists")
        if any(not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= 6 for r in rolls):
            raise ValueError("scripted dice rolls must be ints 1..6")
        if any(not isinstance(p, int) or isinstance(p, bool) or p < 0 for p in picks):
            raise ValueError("scripted dice picks must be ints >= 0")
        return ScriptedDice(rolls=rolls, picks=picks)
    except SaveError:
        raise
    except Exception as exc:
        raise SaveError("bad_dice", f"cannot rebuild dice: {exc}") from exc


def _fresh_dice(record: dict[str, Any]) -> Any:
    """A brand new dice of the same kind: used by fork."""
    kind = record.get("kind") if isinstance(record, dict) else None
    if kind == "secret":
        try:
            return SecretDice.fresh()
        except Exception as exc:
            raise SaveError("bad_dice", f"cannot create fresh dice: {exc}") from exc
    raise SaveError("bad_dice", f"cannot create fresh dice of kind {kind!r}")


def _validate_state(state: Any, what: str) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise SaveError("bad_state", f"{what} is not a JSON object")
    return state


def _validate_thought(t: Any) -> dict[str, Any]:
    """Check a thought dict has the expected shape; returns it unchanged."""
    if not isinstance(t, dict):
        raise TypeError("each thought must be a dict")
    missing = {"no", "seat", "turn_no", "kind", "text"} - set(t)
    if missing:
        raise ValueError(f"thought missing keys: {sorted(missing)}")
    no, seat, turn_no, kind, text = t["no"], t["seat"], t["turn_no"], t["kind"], t["text"]
    if not isinstance(no, int) or isinstance(no, bool) or no < 0:
        raise ValueError("thought 'no' must be a non-negative int")
    if not isinstance(seat, int) or isinstance(seat, bool) or seat < 0:
        raise ValueError("thought 'seat' must be a non-negative int")
    if not isinstance(turn_no, int) or isinstance(turn_no, bool) or turn_no < 0:
        raise ValueError("thought 'turn_no' must be a non-negative int")
    if not isinstance(kind, str) or not kind:
        raise ValueError("thought 'kind' must be a non-empty string")
    if not isinstance(text, str):
        raise ValueError("thought 'text' must be a string")
    return t


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return wrapper


def _one_view(fn):
    """All reads of `fn` see the file at one moment, even while another program writes to it."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if self._conn.in_transaction:
            return fn(self, *args, **kwargs)
        self._conn.execute("BEGIN")
        try:
            return fn(self, *args, **kwargs)
        finally:
            self._conn.rollback()  # nothing was written

    return wrapper


# -- Store ----------------------------------------------------------------------

class Store:
    """One SQLite file holding saved games.

    The game is always `pactbreaker.engine.Game`. All writes happen inside a single
    transaction, and every public method is guarded by an RLock: this store is shared
    between threads. See the module docstring for the serialisation protocol.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)  # a backup may hold it for a while
        self._conn.execute("PRAGMA foreign_keys = ON")
        with self._conn:
            self._ensure_schema()

    # -- schema and internals ---------------------------------------------------

    def _ensure_schema(self) -> None:
        rows = self._conn.execute("PRAGMA table_info(games)").fetchall()
        cols = [r[1] for r in rows]
        if cols and "game_class" in cols:
            # old schema: drop the class column, games are always the engine's Game
            self._conn.execute("ALTER TABLE games RENAME TO games_old")
            self._conn.execute("CREATE TABLE games (id TEXT PRIMARY KEY, meta TEXT NOT NULL)")
            self._conn.execute("INSERT INTO games (id, meta) SELECT id, meta FROM games_old")
            self._conn.execute("DROP TABLE games_old")
        for stmt in _SCHEMA:
            self._conn.execute(stmt)
        # older databases lack the integrity columns; add them so every new write can
        # store a hash. Rows left without one are older saves: accepted, never rejected.
        self._add_column_if_missing("games", "meta_hash", "TEXT")
        self._add_column_if_missing("snapshots", "hash", "TEXT")

    def _add_column_if_missing(self, table: str, column: str, decl: str) -> None:
        cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
        if column in cols:
            return
        try:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError as exc:
            # two processes opening at once: the loser sees the column appear first
            if "duplicate column" not in str(exc).lower():
                raise

    def _games_row(self, game_id: Any):
        if not isinstance(game_id, str):
            raise TypeError("game_id must be a string")
        row = self._conn.execute("SELECT id, meta, meta_hash FROM games WHERE id = ?", (game_id,)).fetchone()
        if row is None:
            raise SaveError("unknown_game", f"no save with id {game_id!r}")
        return row

    def _snapshot_row(self, game_id: str, event_no: int):
        return self._conn.execute(
            "SELECT event_no, state, dice FROM snapshots WHERE game_id = ? AND event_no = ?", (game_id, event_no)
        ).fetchone()

    @_one_view
    def _verify(self, game_id: str):
        """Re-verify the hash chain and the integrity hashes of one save.

        Returns (meta, meta_hash, events, snapshots): `events` is a list of
        (no, data_text, hash) in chain order, `snapshots` a list of
        (event_no, state_text, dice_text, hash) sorted by event_no. A snapshot or meta
        hash of None marks an older save: it is accepted, not rejected. Raises SaveError
        for a damaged, edited or unreadable save.
        """
        row = self._games_row(game_id)
        meta_text, meta_hash = row[1], row[2]
        try:
            meta = json.loads(meta_text)
        except json.JSONDecodeError as exc:
            raise SaveError("bad_meta", f"save {game_id!r} has unreadable meta") from exc
        if not isinstance(meta, dict):
            raise SaveError("bad_meta", f"save {game_id!r} has non-object meta")
        try:
            _check_json(meta, "meta")
        except (TypeError, ValueError) as exc:
            raise SaveError("bad_meta", f"save {game_id!r} has unreadable meta: {exc}") from exc
        if meta_hash is not None and _meta_hash(meta_text) != meta_hash:
            raise SaveError("meta_edited", f"save {game_id!r} meta does not match its stored hash")
        events = self._conn.execute(
            "SELECT no, data, hash FROM events WHERE game_id = ? ORDER BY no", (game_id,)
        ).fetchall()
        prev = GENESIS
        for i, (no, data, stored_hash) in enumerate(events, start=1):
            if no != i:
                raise SaveError("broken_chain", f"event numbering gap at row {i} (stored no={no})")
            recomputed = _hash_event(prev, i, data)
            if recomputed != stored_hash:
                raise SaveError("broken_chain", f"hash mismatch at event {i}")
            prev = recomputed
        hash_by_no = {no: hash_ for no, _data, hash_ in events}
        snapshots = self._conn.execute(
            "SELECT event_no, state, dice, hash FROM snapshots WHERE game_id = ? ORDER BY event_no", (game_id,)
        ).fetchall()
        if not snapshots:
            raise SaveError("snapshot_missing", f"save {game_id!r} has no snapshot")
        for event_no, _, _, _ in snapshots:
            if not isinstance(event_no, int) or event_no < 0 or event_no > len(events):
                raise SaveError("snapshot_mismatch", f"snapshot at {event_no} but only {len(events)} events")
        if snapshots[-1][0] != len(events):
            raise SaveError(
                "snapshot_mismatch",
                f"latest snapshot is at event {snapshots[-1][0]} but the chain has {len(events)} events",
            )
        for event_no, state_text, dice_text, snap_hash in snapshots:
            state = _loads(state_text, "snapshot state")
            _validate_state(state, "snapshot state")
            _loads(dice_text, "dice record")
            if snap_hash is not None:
                event_hash = hash_by_no.get(event_no, GENESIS)
                if _snapshot_hash(event_hash, state_text, dice_text) != snap_hash:
                    raise SaveError(
                        "snapshot_edited", f"snapshot at event {event_no} does not match its stored hash"
                    )
        thoughts_nos = self._conn.execute("SELECT no FROM thoughts WHERE game_id = ?", (game_id,)).fetchall()
        for (t_no,) in thoughts_nos:
            if t_no > len(events):
                raise SaveError("snapshot_mismatch", f"thought at event {t_no} but only {len(events)} events")
        return meta, meta_hash, events, snapshots

    def _fill_state(self, latest: dict[str, Any], earliest: dict[str, Any] | None) -> dict[str, Any]:
        """Fill the parts of a later snapshot that were left out of it (world/settings)."""
        state = dict(latest)
        for name in ("world", "settings"):
            if name not in state:
                if earliest is None or name not in earliest:
                    raise SaveError("snapshot_mismatch", f"snapshot state is missing {name!r}")
                state[name] = earliest[name]
        return state

    def _latest_state(self, snapshots) -> dict[str, Any]:
        """Parse the latest snapshot, filling world/settings from the earliest one."""
        if not snapshots:
            raise SaveError("snapshot_missing", "save has no snapshot")
        latest = _loads(snapshots[-1][1], "snapshot state")
        _validate_state(latest, "snapshot state")
        missing = {"world", "settings"} - set(latest)
        if not missing:
            return latest
        earliest = _loads(snapshots[0][1], "snapshot state")
        _validate_state(earliest, "snapshot state")
        return self._fill_state(latest, earliest)

    def _events_to_dicts(self, events) -> list[dict[str, Any]]:
        return [_loads(data, "event") for _, data, _ in events]

    def _latest_dice(self, snapshots) -> Any:
        record = _loads(snapshots[-1][2], "dice record")
        return _dice_from_record(record)

    def _static_state(self, state_dict: dict[str, Any]) -> dict[str, Any]:
        """The static part of a snapshot: the whole state with world/settings in it."""
        state = dict(state_dict)
        state.pop("events", None)
        return state

    def _partial_state(self, state_dict: dict[str, Any]) -> dict[str, Any]:
        """A later snapshot: the state without the world and settings (they never change)."""
        state = self._static_state(state_dict)
        state.pop("world", None)
        state.pop("settings", None)
        return state

    # -- writes -----------------------------------------------------------------

    @_locked
    def create(self, game: Game, dice: Any, meta: dict[str, Any]) -> str:
        """Save a new game and return its game id. `meta` is caller-owned JSON data."""
        if not isinstance(meta, dict):
            raise TypeError("meta must be a dict")
        _check_json(meta, "meta")
        meta = dict(meta)
        events = list(getattr(game, "events", None) or [])
        if any(not isinstance(ev, dict) for ev in events):
            raise TypeError("game.events must be a list of dicts")
        state_json = _dumps(self._static_state(game.state.to_dict()), "state")
        # Record the dice the game's events were generated with (``game.dice``), exactly as
        # ``append`` does, so the snapshot key always matches the fingerprint the events
        # promise; fall back to the passed ``dice`` only for a game without ``.dice``.
        game_dice = getattr(game, "dice", None)
        dice_rec = _dice_record(game_dice if game_dice is not None else dice)
        _check_json(dice_rec, "dice record")
        meta_text = _dumps(meta, "meta")
        dice_text = _dumps(dice_rec, "dice record")
        game_id = uuid.uuid4().hex
        with self._conn:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO games (id, meta, meta_hash) VALUES (?, ?, ?)",
                (game_id, meta_text, _meta_hash(meta_text)),
            )
            prev = GENESIS
            for i, ev in enumerate(events, start=1):
                data = _dumps(ev, "event")
                hash_ = _hash_event(prev, i, data)
                cur.execute("INSERT INTO events (game_id, no, data, hash) VALUES (?, ?, ?, ?)", (game_id, i, data, hash_))
                prev = hash_
            cur.execute(
                "INSERT INTO snapshots (game_id, event_no, state, dice, hash) VALUES (?, ?, ?, ?, ?)",
                (game_id, len(events), state_json, dice_text, _snapshot_hash(prev, state_json, dice_text)),
            )
        return game_id

    @_locked
    def append(self, game_id: str, game: Game, new_events: list[dict]) -> None:
        """Record new events and a fresh snapshot, atomically.

        `game.events` must hold the stored events followed by exactly `new_events`;
        that is what makes a crashed write checkable. Refreshing the current snapshot
        (`new_events` empty) is allowed.
        """
        if not isinstance(new_events, list):
            raise TypeError("new_events must be a list of events")
        if any(not isinstance(ev, dict) for ev in new_events):
            raise TypeError("new_events must be a list of dicts")
        self._games_row(game_id)
        stored = self._conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (game_id,)).fetchone()[0]
        events = getattr(game, "events", None)
        if isinstance(events, list):
            if len(events) != stored + len(new_events):
                raise ValueError(
                    f"game.events has {len(events)} events but the save holds {stored} "
                    f"and {len(new_events)} were passed"
                )
            tail = list(events[stored:])
            if tail != list(new_events):
                raise ValueError("new_events do not match the tail of game.events")
        state = game.state if hasattr(game, "state") else None
        if state is None:
            raise TypeError("game must have a .state (a pactbreaker.engine.Game)")
        full_state = self._static_state(state.to_dict())
        first_row = self._conn.execute(
            "SELECT event_no FROM snapshots WHERE game_id = ? ORDER BY event_no LIMIT 1", (game_id,)
        ).fetchone()
        is_first = first_row is not None and first_row[0] == stored
        new_event_no = stored + len(new_events)
        state_to_store = full_state if is_first else self._partial_state(full_state)
        state_json = _dumps(state_to_store, "state")
        game_dice = getattr(game, "dice", None)
        if game_dice is not None:
            dice_rec = _dice_record(game_dice)
        else:
            prev_row = self._snapshot_row(game_id, stored)
            if prev_row is None:
                raise SaveError("snapshot_missing", f"no snapshot of save {game_id!r} at event {stored}")
            dice_rec = _loads(prev_row[2], "dice record")
        _check_json(dice_rec, "dice record")
        with self._conn:
            cur = self._conn.cursor()
            prev = GENESIS
            row = self._conn.execute(
                "SELECT hash FROM events WHERE game_id = ? ORDER BY no DESC LIMIT 1", (game_id,)
            ).fetchone()
            prev = row[0] if row else GENESIS
            for i, ev in enumerate(new_events, start=stored + 1):
                data = _dumps(ev, "event")
                hash_ = _hash_event(prev, i, data)
                cur.execute(
                    "INSERT INTO events (game_id, no, data, hash) VALUES (?, ?, ?, ?)",
                    (game_id, i, data, hash_),
                )
                prev = hash_
            dice_text = _dumps(dice_rec, "dice record")
            cur.execute(
                """INSERT INTO snapshots (game_id, event_no, state, dice, hash) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(game_id, event_no) DO UPDATE
                   SET state = excluded.state, dice = excluded.dice, hash = excluded.hash""",
                (game_id, new_event_no, state_json, dice_text, _snapshot_hash(prev, state_json, dice_text)),
            )

    @_locked
    def add_thoughts(self, game_id: str, thoughts: list[dict]) -> None:
        """Store thoughts for a save, in one transaction.

        Each thought is a dict with keys no, seat, turn_no, kind, text (extra keys are
        kept); `no` must be a non-negative int at or below the current chain length.
        Thoughts may share an event number; they are kept in insertion order. The whole
        list is validated before anything is written.
        """
        if not isinstance(thoughts, list):
            raise TypeError("thoughts must be a list")
        self._games_row(game_id)
        count = self._conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (game_id,)).fetchone()[0]
        validated = []
        for raw in thoughts:
            thought = _validate_thought(raw)
            if thought["no"] > count:
                raise ValueError(f"thought at event {thought['no']} but only {count} events")
            _check_json(thought, "thought")
            validated.append(thought)
        with self._conn:
            cur = self._conn.cursor()
            for thought in validated:
                cur.execute(
                    "INSERT INTO thoughts (game_id, no, data) VALUES (?, ?, ?)",
                    (game_id, thought["no"], _dumps(thought, "thought")),
                )

    @_locked
    def thoughts(self, game_id: str) -> list[dict]:
        """All thoughts of a save, ordered by their event number, then by insertion."""
        self._games_row(game_id)
        rows = self._conn.execute(
            "SELECT no, data FROM thoughts WHERE game_id = ? ORDER BY no, id", (game_id,)
        ).fetchall()
        out = []
        for _, data in rows:
            thought = _loads(data, "thought")
            out.append(thought)
        return out

    @_locked
    def set_meta(self, game_id: str, **changes: Any) -> dict[str, Any]:
        """Merge `changes` into the save's meta and return the new meta, in one transaction.

        Values must be JSON-serializable; unknown game is SaveError.
        """
        self._games_row(game_id)
        for key, value in changes.items():
            if not isinstance(key, str) or not key:
                raise ValueError("meta keys must be non-empty strings")
            _check_json(value, f"meta[{key!r}]")
        with self._conn:
            row = self._conn.execute("SELECT meta FROM games WHERE id = ?", (game_id,)).fetchone()
            meta = _loads(row[0], "meta")
            if not isinstance(meta, dict):
                raise SaveError("bad_meta", f"save {game_id!r} has non-object meta")
            meta.update(changes)
            meta_text = _dumps(meta, "meta")
            self._conn.execute(
                "UPDATE games SET meta = ?, meta_hash = ? WHERE id = ?", (meta_text, _meta_hash(meta_text), game_id)
            )
        return meta

    @_locked
    def import_(self, data: bytes) -> str:
        """Restore a save from `export` bytes. Returns the new game id.

        The save is verified like a normal load; a damaged or foreign save is refused
        with SaveError and nothing is inserted. The imported save is never counted
        (`meta["counted"] = False`, regardless of what the export said).
        """
        if isinstance(data, (bytes, bytearray)):
            try:
                text = bytes(data).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SaveError("bad_save", f"save is not UTF-8 text ({exc})") from exc
        elif isinstance(data, str):
            text = data
        else:
            raise TypeError("data must be bytes")
        if len(text) > _MAX_DOC_BYTES:
            raise SaveError("bad_save", f"save is too large ({len(text)} bytes)")
        doc = _loads(text, "save")
        if not isinstance(doc, dict):
            raise SaveError("bad_save", "save is not a JSON object")
        if set(doc) - _KNOWN_TOP_KEYS:
            raise SaveError("bad_save", f"save has unknown top-level keys: {sorted(set(doc) - _KNOWN_TOP_KEYS)}")
        if doc.get("format") != FORMAT:
            raise SaveError("bad_format", f"unsupported save format {doc.get('format')!r}")
        if doc.get("version") != FORMAT_VERSION:
            raise SaveError("bad_version", f"unsupported save version {doc.get('version')!r}")
        meta = doc.get("meta")
        if not isinstance(meta, dict):
            raise SaveError("bad_save", "save meta is not an object")
        try:
            _check_json(meta, "meta")
        except (TypeError, ValueError) as exc:
            raise SaveError("bad_save", f"save meta: {exc}") from exc
        meta_hash = doc.get("meta_hash")
        if meta_hash is not None and meta_hash != _meta_hash(_dumps(meta, "meta")):
            raise SaveError("meta_edited", "the save's meta does not match its stored hash")
        meta = dict(meta)
        meta["counted"] = False
        events_in = doc.get("events")
        if not isinstance(events_in, list):
            raise SaveError("bad_save", "save has no events list")
        events = []
        prev = GENESIS
        for i, raw in enumerate(events_in, start=1):
            if not isinstance(raw, dict):
                raise SaveError("bad_save", f"event {i} is not an object")
            if set(raw) != {"no", "data", "hash"}:
                raise SaveError("bad_save", f"event {i} has unknown keys")
            no, data, hash_ = raw.get("no"), raw.get("data"), raw.get("hash")
            if no != i:
                raise SaveError("broken_chain", f"event numbering gap at event {i} (stored no={no})")
            if not isinstance(data, dict) or not isinstance(hash_, str):
                raise SaveError("bad_save", f"event {i} is malformed")
            _check_json(data, f"event {i}")
            if _hash_event(prev, i, _dumps(data, "event")) != hash_:
                raise SaveError("broken_chain", f"hash mismatch at event {i}")
            prev = hash_
            events.append((i, data, hash_))
        snapshots_in = doc.get("snapshots")
        if not isinstance(snapshots_in, list) or not snapshots_in:
            raise SaveError("bad_save", "save has no snapshots")
        hash_by_no = {no: hash_ for no, _data, hash_ in events}
        snapshots = []
        seen_event_nos = set()
        for raw in snapshots_in:
            if not isinstance(raw, dict):
                raise SaveError("bad_save", "a snapshot is not an object")
            if not {"event_no", "state", "dice"} <= set(raw) <= {"event_no", "state", "dice", "hash"}:
                raise SaveError("bad_save", "a snapshot has unknown keys or is missing one")
            event_no, state, dice = raw.get("event_no"), raw.get("state"), raw.get("dice")
            doc_hash = raw.get("hash")
            if not isinstance(event_no, int) or isinstance(event_no, bool) or event_no < 0:
                raise SaveError("bad_save", "a snapshot has a bad event_no")
            if event_no > len(events):
                raise SaveError("snapshot_mismatch", f"snapshot at {event_no} but only {len(events)} events")
            if event_no in seen_event_nos:
                raise SaveError("bad_save", f"duplicate snapshot at event_no {event_no}")
            seen_event_nos.add(event_no)
            state = _validate_state(state, "snapshot state")
            _check_json(state, "snapshot state")
            dice = _validate_state(dice, "dice record")
            if isinstance(dice, dict) and dice.get("kind") is None:
                raise SaveError("bad_dice", "a dice record names no kind")
            _dice_from_record(dice)  # raises SaveError — must be rebuildable
            state_text, dice_text = _dumps(state, "snapshot state"), _dumps(dice, "dice record")
            snap_hash = _snapshot_hash(hash_by_no.get(event_no, GENESIS), state_text, dice_text)
            if doc_hash is not None:
                if not isinstance(doc_hash, str) or doc_hash != snap_hash:
                    raise SaveError("snapshot_edited", f"snapshot at event {event_no} does not match its stored hash")
            snapshots.append((event_no, state, dice, snap_hash))
        snapshots.sort(key=lambda item: item[0])
        if snapshots[-1][0] != len(events):
            raise SaveError(
                "snapshot_mismatch",
                f"latest snapshot is at event {snapshots[-1][0]} but the events have {len(events)} entries",
            )
        try:  # what `load` would refuse is refused here, before anything is written
            state = self._fill_state(snapshots[-1][1], snapshots[0][1])
            chain_events = [data for _, data, _ in events]
            dice_obj = _dice_from_record(snapshots[-1][2])
            _check_dice_fingerprint(chain_events, dice_obj)
            Game.from_dict({"state": state, "events": chain_events}, dice_obj)
        except SaveError:
            raise
        except Exception as exc:
            raise SaveError("bad_state", f"cannot rebuild the game: {exc}") from exc
        thoughts = []
        if not isinstance(doc.get("thoughts"), (list, type(None))):
            raise SaveError("bad_save", "thoughts must be a list")
        for raw in doc.get("thoughts") or []:
            try:
                thought = _validate_thought(raw)
            except (TypeError, ValueError) as exc:
                raise SaveError("bad_save", f"a thought is malformed: {exc}") from exc
            _check_json(thought, "thought")
            if thought["no"] > len(events):
                raise SaveError("snapshot_mismatch", f"thought at event {thought['no']} but only {len(events)} events")
            thoughts.append(thought)
        thoughts.sort(key=lambda t: t["no"])
        new_id = uuid.uuid4().hex
        meta_text = _dumps(meta, "meta")
        with self._conn:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO games (id, meta, meta_hash) VALUES (?, ?, ?)",
                (new_id, meta_text, _meta_hash(meta_text)),
            )
            for i, (no, data, hash_) in enumerate(events, start=1):
                cur.execute(
                    "INSERT INTO events (game_id, no, data, hash) VALUES (?, ?, ?, ?)",
                    (new_id, no, _dumps(data, "event"), hash_),
                )
            for event_no, state, dice, snap_hash in snapshots:
                cur.execute(
                    "INSERT INTO snapshots (game_id, event_no, state, dice, hash) VALUES (?, ?, ?, ?, ?)",
                    (new_id, event_no, _dumps(state, "state"), _dumps(dice, "dice record"), snap_hash),
                )
            for thought in thoughts:
                cur.execute(
                    "INSERT INTO thoughts (game_id, no, data) VALUES (?, ?, ?)",
                    (new_id, thought["no"], _dumps(thought, "thought")),
                )
        return new_id

    @_locked
    def delete(self, game_id: str) -> None:
        """Delete a saved game. Unknown ids raise SaveError."""
        self._games_row(game_id)
        with self._conn:
            cur = self._conn.cursor()
            cur.execute("DELETE FROM events WHERE game_id = ?", (game_id,))
            cur.execute("DELETE FROM snapshots WHERE game_id = ?", (game_id,))
            cur.execute("DELETE FROM thoughts WHERE game_id = ?", (game_id,))
            cur.execute("DELETE FROM games WHERE id = ?", (game_id,))

    # -- reads ------------------------------------------------------------------

    @_locked
    def load(self, game_id: str):
        """Load a game and its meta.

        Verifies the hash chain, the snapshots, the dice and the state exactly the same
        way `export` does, then rebuilds the game through the engine. Raises SaveError
        for a damaged, foreign or out-of-limit save — never anything else.
        """
        try:
            meta, _src_meta_hash, events, snapshots = self._verify(game_id)
            state = self._latest_state(snapshots)
            dice = self._latest_dice(snapshots)
            chain_events = self._events_to_dicts(events)
            _check_dice_fingerprint(chain_events, dice)
            game = Game.from_dict({"state": state, "events": chain_events}, dice)
        except SaveError:
            raise
        except Exception as exc:
            raise SaveError("bad_state", f"cannot rebuild save {game_id!r}: {exc}") from exc
        return game, meta

    @_locked
    def fork(self, game_id: str, event_no: int) -> str:
        """Copy a save from an older snapshot into a new game with fresh dice.

        The copy gets meta["counted"] = False (it is a copy, not the counted game), one
        new event `dice_changed` for the new dice, and a new game id. Events rolled with
        the old dice are not copied: from here on the new dice applies, positions start
        at 0, and rolls before the boundary cannot be checked in the copy. Thoughts
        from the source at or before the boundary are carried along, re-stamped to the
        boundary event (the copy has exactly one event). The source is left untouched.
        """
        if not isinstance(event_no, int) or isinstance(event_no, bool) or event_no < 0:
            raise ValueError("event_no must be a non-negative int")
        meta, _src_meta_hash, events, snapshots = self._verify(game_id)
        src = self._snapshot_row(game_id, event_no)
        if src is None:
            raise SaveError("no_snapshot", f"no snapshot of save {game_id!r} at event_no {event_no}")
        src_state = _loads(src[1], "snapshot state")
        _validate_state(src_state, "snapshot state")
        missing = {"world", "settings"} - set(src_state)
        if missing:
            earliest = _loads(snapshots[0][1], "snapshot state")
            _validate_state(earliest, "snapshot state")
            for name in ("world", "settings"):
                if name not in src_state and name in earliest:
                    src_state[name] = earliest[name]
            if "world" not in src_state or "settings" not in src_state:
                raise SaveError("snapshot_mismatch", "the source snapshot is missing the world or settings")
        try:
            dice_rec = _loads(src[2], "dice record")
            _dice_from_record(dice_rec)
            fresh_dice = _fresh_dice(dice_rec)
        except SaveError:
            raise
        except Exception as exc:
            raise SaveError("bad_dice", f"cannot rebuild fork's dice: {exc}") from exc
        try:
            Game.from_dict({"state": src_state, "events": []}, fresh_dice)
        except SaveError:
            raise
        except Exception as exc:
            raise SaveError("bad_state", f"cannot rebuild fork source: {exc}") from exc
        new_meta = dict(meta)
        new_meta["counted"] = False
        if src_state.get("phase") != "over":  # the copy goes on: it has its own end, and its own interviews after it
            new_meta.pop("interviews", None)
        new_meta.pop("cheat", None)  # the copy starts with minds closed, also when it is opened again later
        round_ = src_state.get("round", 1)
        turn_no = src_state.get("turn_no", 0)
        seat = src_state.get("turn", {}).get("seat", 0)
        event = {
            "no": 1,
            "round": round_,
            "turn_no": turn_no,
            "seat": seat,
            "type": "dice_changed",
            "visible_to": None,
            "data": {"fingerprint": fresh_dice.fingerprint()},
        }
        game_id_new = uuid.uuid4().hex
        meta_text = _dumps(new_meta, "meta")
        state_text = _dumps(src_state, "state")
        dice_text = _dumps(_dice_record(fresh_dice), "dice record")
        with self._conn:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO games (id, meta, meta_hash) VALUES (?, ?, ?)",
                (game_id_new, meta_text, _meta_hash(meta_text)),
            )
            data = _dumps(event, "event")
            hash_ = _hash_event(GENESIS, 1, data)
            cur.execute("INSERT INTO events (game_id, no, data, hash) VALUES (?, ?, ?, ?)", (game_id_new, 1, data, hash_))
            cur.execute(
                "INSERT INTO snapshots (game_id, event_no, state, dice, hash) VALUES (?, ?, ?, ?, ?)",
                (game_id_new, 1, state_text, dice_text, _snapshot_hash(hash_, state_text, dice_text)),
            )
            thought_rows = self._conn.execute(
                "SELECT no, data FROM thoughts WHERE game_id = ? AND no <= ? ORDER BY no, id",
                (game_id, event_no),
            ).fetchall()
            for _, data in thought_rows:
                thought = _loads(data, "thought")
                thought["no"] = 1  # the copy has exactly one event: the boundary dice_changed
                _check_json(thought, "thought")
                cur.execute(
                    "INSERT INTO thoughts (game_id, no, data) VALUES (?, ?, ?)",
                    (game_id_new, 1, _dumps(thought, "thought")),
                )
        return game_id_new

    @_locked
    def meta(self, game_id: str) -> dict[str, Any]:
        """The metadata of one save, without reading its events."""
        return _loads(self._games_row(game_id)[1], "meta")

    @_locked
    def list(self) -> list[dict[str, Any]]:
        """Metadata for every save: [{"id", "meta", "events", "thoughts"}, ...]."""
        rows = self._conn.execute("SELECT id, meta FROM games").fetchall()
        out = []
        for id_, meta_json in rows:
            meta = _loads(meta_json, "meta")
            n = self._conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (id_,)).fetchone()[0]
            t_n = self._conn.execute("SELECT COUNT(*) FROM thoughts WHERE game_id = ?", (id_,)).fetchone()[0]
            out.append({"id": id_, "meta": meta, "events": n, "thoughts": t_n})
        return out

    @_locked
    @_one_view
    def export(self, game_id: str) -> bytes:
        """Export a save as bytes that `import_` can restore.

        Raises SaveError for a damaged save — nothing is exported on failure. A running
        game's export contains the dice key: only for the admin or host.
        """
        meta, meta_hash, events, snapshots = self._verify(game_id)
        try:
            state = self._latest_state(snapshots)
            dice = self._latest_dice(snapshots)
            chain_events = self._events_to_dicts(events)
            _check_dice_fingerprint(chain_events, dice)
            Game.from_dict({"state": state, "events": chain_events}, dice)
            for _event_no, _state_text, dice_text, _snap_hash in snapshots:
                _dice_from_record(_loads(dice_text, "dice record"))
        except SaveError:
            raise
        except Exception as exc:
            raise SaveError("bad_state", f"cannot rebuild save {game_id!r}: {exc}") from exc
        doc = {
            "format": FORMAT,
            "version": FORMAT_VERSION,
            "meta": meta,
            "meta_hash": meta_hash,
            "events": [{"no": no, "data": _loads(data, "event"), "hash": hash_} for no, data, hash_ in events],
            "snapshots": [
                {"event_no": event_no, "state": _loads(state, "snapshot state"), "dice": _loads(dice, "dice record"),
                 "hash": snap_hash}
                for event_no, state, dice, snap_hash in snapshots
            ],
            "thoughts": [
                _loads(r[1], "thought")
                for r in self._conn.execute(
                    "SELECT no, data FROM thoughts WHERE game_id = ? ORDER BY no, id", (game_id,)
                ).fetchall()
            ],
        }
        return _dumps(doc, "save").encode("utf-8")


def hash_token(token: str) -> str:
    """The SHA-256 hex digest of a token; the only form of a token ever written to disk."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


class TokenVault:
    """Host and seat token hashes for games, in a file of their own, never in a save.

    Only SHA-256 hashes are stored. The file is mode 0600 and is written to a
    temporary file in the same folder and renamed over the old one, so a crash
    leaves the previous or the next file, never a half-written one. A damaged
    or missing file reads as empty: the server starts, and the next legitimate
    write replaces it. Persist failures are reported by a False return, never
    raised, so a full disk cannot take the server down.
    """

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._games: dict[str, dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        """(Re)read the file; any damage simply means no entries are known."""
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                self._games = self._clean(data)
            except Exception:
                self._games = {}

    @staticmethod
    def _clean(data: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(data, dict) or not isinstance(data.get("games"), dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for game_id, entry in data["games"].items():
            if not isinstance(game_id, str) or not game_id or not isinstance(entry, dict):
                continue
            host = entry.get("host")
            if not _is_hash(host):
                continue
            seats: dict[str, str] = {}
            raw_seats = entry.get("seats")
            if isinstance(raw_seats, dict):
                for key, value in raw_seats.items():
                    if isinstance(key, str) and key.isdigit() and _is_hash(value):
                        seats[key] = value
            out[game_id] = {"host": host, "seats": seats}
        return out

    def get(self, game_id: str) -> dict[str, Any] | None:
        """A copy of the entry for `game_id`, or None when there is none."""
        with self._lock:
            entry = self._games.get(game_id)
            if entry is None:
                return None
            return {"host": entry["host"], "seats": dict(entry["seats"])}

    def entries(self) -> dict[str, dict[str, Any]]:
        """A copy of every entry, by game id."""
        with self._lock:
            return {gid: {"host": e["host"], "seats": dict(e["seats"])} for gid, e in self._games.items()}

    def set_game(self, game_id: str, host_hash: str, seat_hashes: dict[int, str]) -> bool:
        """Replace the whole entry for a game (new tokens, or a restored set)."""
        if not isinstance(game_id, str) or not game_id or not _is_hash(host_hash):
            return False
        seats: dict[str, str] = {}
        for seat, value in seat_hashes.items():
            if isinstance(seat, int) and not isinstance(seat, bool) and seat >= 0 and _is_hash(value):
                seats[str(seat)] = value
        with self._lock:
            self._games[game_id] = {"host": host_hash, "seats": seats}
            return self._persist()

    def remove_game(self, game_id: str) -> bool:
        """Drop a game's entry (a deleted game); True when it was there and persisted."""
        with self._lock:
            if game_id not in self._games:
                return False
            del self._games[game_id]
            return self._persist()

    def prune(self, valid_ids: set[str] | frozenset[str]) -> bool:
        """Drop entries whose save is gone; True when nothing changed or the drop persisted."""
        with self._lock:
            stale = [gid for gid in self._games if gid not in valid_ids]
            if not stale:
                return True
            for gid in stale:
                del self._games[gid]
            return self._persist()

    def _persist(self) -> bool:
        """Write the in-memory entries atomically with mode 0600. Called with the lock held.

        After a failure memory keeps the new state on purpose: the next write that works puts it right. Going back
        would bring a link to life again that somebody has just ended."""
        tmp_path: str | None = None
        try:
            parent = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(parent, exist_ok=True)
            text = json.dumps({"version": 1, "games": self._games}, sort_keys=True) + "\n"
            tmp_path = os.path.join(
                parent, f".{os.path.basename(self.path)}.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}")
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                left = memoryview(text.encode("utf-8"))
                while left:  # a nearly full disk may take only a part, without an error
                    left = left[os.write(fd, left):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            tmp_path = None
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            return True
        except OSError:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return False
