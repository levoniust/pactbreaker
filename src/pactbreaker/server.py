"""The web server of Pactbreaker (CONTRACTS.md, "Second wave", server.py).

`python -m pactbreaker.server --port 8140 --data DIR [--host 127.0.0.1] [--allow-host NAME]`

ThreadingHTTPServer, JSON bodies, live updates as Server-Sent Events. Rules kept here:
- seat tokens (people seats only) and the host token are 32 random bytes, compared in constant
  time; an admin token in admin-token (0600, printed at startup) guards the model book, creating,
  importing, reopening and listing games;
- everything a seat or spectator may see goes through views.py, nothing else is sent; people
  seats see everything once minds are open (after a cheat, open minds, or the game is over),
  LLM and bot seats never do; thoughts, diary and live text only when minds are open;
- report and export carry every secret and the dice key: while minds are closed they are refused
  for everyone, the host included;
- bodies over 1 MB, bad JSON, NaN/Infinity, unknown paths and wrong types get a clean 4xx;
  errors never show paths, keys or stack traces, and a refused request closes its connection so
  an unread body cannot bleed into the next request;
- slow or disconnected stream readers never block the game: publishers only put into a bounded
  queue and drop a reader that falls behind; replay comes from the game's own events, bounded by
  the newest published event number, so no event is missed or duplicated.
- static files come from the `web_dir` folder and nothing else: a path that leaves the folder
  (dot-dot, backslash, link, absolute path, NUL) is refused; room codes come from `secrets` and
  are compared in constant time, and the wrong-code limit never locks out the holder of the
  right code; a seat given away (freed) keeps its freedom across a restart.
"""

from __future__ import annotations

import argparse
import hmac
import http.server
import json
import math
import os
import queue
import re
import secrets
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any

from . import views
from .bots import BOTS
from .dice import SecretDice
from .elo import Scoreboard, setup_key
from .engine import Game
from .estimate import PaceBook, duration
from .habits import HabitBook, describe as describe_habits, habits as count_habits
from .llm import interview as _interview
from .llm.connect import Budget, ConnectError, NeedsKey, NoModelList, UsedUp, find_models
from .maps import MapBook, check_map, world_from_map
from .model import Phase, RuleError, Settings
from .models import ModelBook
from .odds import capture_chance, expected_losses
from .report import html as report_html
from .runner import Runner
from .settings import PRESETS, check as check_settings, describe, make
from .speech import SpeechError, Speaker, find_speech, try_say
from .store import SaveError, Store, TokenVault, hash_token
from .tournament import Tournaments
from .worldgen import encode as encode_world, generate as generate_world

__all__ = ["GameServer", "main"]

MAX_BODY = 1 * 1024 * 1024  # bodies over this get a clean 413
TOKEN_BYTES = 32  # 32 random bytes per token, hex in the header
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")  # game and model ids
_SEAT_KINDS = ("person", "llm", "bot")
_HEARTBEAT = 5.0  # seconds a stream waits before a keep-alive comment
_QUEUE = 2000  # records a stream reader may fall behind before it is dropped
_BUFFER = 1000  # text pieces kept for readers that connect late (events replay from the game)
_READ_TIMEOUT = 30.0  # seconds to wait for a request line or body
_DRAIN_MAX = 16 * 1024 * 1024  # most of an unread body drained before closing
_DRAIN_SECONDS = 10.0  # most time spent draining an unread body, in total
_LOG_MAX = 1000  # log lines kept: method and status only, never a path, header or body
# The only status texts a seat or spectator may see: the runner's message can
# carry exception text (model URLs, server addresses), so it is host-only.
_FIXED_STATUS_MESSAGES = {
    "running": "running", "pausing": "pausing", "paused": "paused", "waiting": "waiting",
    "offline": "model offline", "error": "runner stopped with an error", "stopped": "stopped", "over": "game over",
}

_CHEAT_NOTE = "cheat used: thoughts opened, not counted"  # everybody is told
_ROOM_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ"  # 8 letters without look-alikes: no I, L or O
_ROOM_LEN = 8
_ROOM_FAILS = 20  # wrong room codes per minute for the whole server, then 429
_ROOM_FAIL_WINDOW = 60.0  # seconds the wrong-code limit looks back
# players of a tournament game: the names there are the models', and no model may learn who it plays against
_PLAIN_NAMES = ("Ada", "Ben", "Cleo", "Dan", "Eve", "Finn")
_CONTENT_TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
_CSP = "default-src 'self'"  # the strict policy every page is sent with


class BadRequest(Exception):
    """A refused request with a message written here: safe to send to the caller."""


def _new_token() -> str:
    """A fresh token: 32 random bytes as hex."""
    return secrets.token_hex(TOKEN_BYTES)


def _new_room_code() -> str:
    """A fresh room code: 8 random letters without look-alikes."""
    return "".join(secrets.choice(_ROOM_ALPHABET) for _ in range(_ROOM_LEN))


def _same_token(given: str, wanted: str) -> bool:
    """Constant-time comparison of two tokens."""
    return hmac.compare_digest(given.encode("utf-8"), wanted.encode("utf-8"))


def _is_ip(host: str) -> bool:
    """True for an IPv4 or IPv6 literal, false for names."""
    try:
        import ipaddress

        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _no_constant(name: str) -> Any:
    """Reject NaN, Infinity and -Infinity in every number of a body."""
    raise ValueError("numbers must be finite")


def _admin_token(data_dir: str) -> str:
    """The admin token: 32 random bytes in admin-token (mode 0600), created once, printed at startup."""
    path = os.path.join(data_dir, "admin-token")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
        if len(token) == 2 * TOKEN_BYTES:
            return token
    except OSError:
        pass
    token = _new_token()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass  # no file writable: the token lives in this process only
    return token


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


class _WatchVault(TokenVault):
    """Watch-link token hashes, in a TokenVault of their own (never in a save).

    Like the other token vault this keeps SHA-256 hashes only, mode 0600, written
    atomically. The one live watch link of a game is one entry: its hash and
    whether the host asked for minds (only ever set when no person plays).
    """

    @staticmethod
    def _clean(data: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(data, dict) or not isinstance(data.get("games"), dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for game_id, entry in data["games"].items():
            if not isinstance(game_id, str) or not game_id or not isinstance(entry, dict):
                continue
            watch = entry.get("watch")
            if not _is_hash(watch):
                continue
            out[game_id] = {"watch": watch, "minds": entry.get("minds") is True}
        return out

    def get(self, game_id: str) -> dict[str, Any] | None:  # type: ignore[override]
        with self._lock:
            entry = self._games.get(game_id)
            return None if entry is None else {"watch": entry["watch"], "minds": entry["minds"] is True}

    def get_watch(self, game_id: str) -> dict[str, Any] | None:
        return self.get(game_id)

    def set_watch(self, game_id: str, watch_hash: str, minds: bool = False) -> bool:
        if not isinstance(game_id, str) or not game_id or not _is_hash(watch_hash):
            return False
        with self._lock:
            self._games[game_id] = {"watch": watch_hash, "minds": minds is True}
            return self._persist()

    def remove_watch(self, game_id: str) -> bool:
        with self._lock:
            if game_id not in self._games:
                return False
            del self._games[game_id]
            return self._persist()


@dataclass
class _Caller:
    """Who a request comes from: a seat, the host, a watcher, or nobody."""

    record: GameRecord | None = None
    role: str = "none"  # "seat" | "host" | "watch" | "none"
    seat: int = -1


def _rename_players(game: Game, given: dict[int, str]) -> None:
    """A save from elsewhere carries the old names in its state and its first event too. Only the loaded copy
    changes; the saved events stay as they are, their chain of hashes would break."""
    for number, name in given.items():
        game.state.players[number].name = name
        for event in game.events:
            names = event["data"].get("names") if event.get("type") == "game_started" else None
            if isinstance(names, list) and number < len(names):
                names[number] = name


def _keep_shown_names(record: "GameRecord", game: Game) -> None:
    """`game` was loaded again from the store, which keeps the names of the save it came from:
    it gets the names that this game shows."""
    _rename_players(game, {number: shown.name for number, (shown, saved)
                                in enumerate(zip(record.game.state.players, game.state.players))
                                if shown.name != saved.name})


@dataclass
class GameRecord:
    """One running game and everything the server keeps about it."""

    id: str
    game: Game
    runner: Runner
    host_token: str  # plain, only while this process made it; "" for a game restored from hashes
    seat_tokens: dict[int, str]  # people seats only: LLM and bot seats are played by the runner; never changed in
    # place but replaced as a whole (under the lock), so everybody may read it without the lock
    seats: list[dict]  # JSON-safe specs; the resolved ChatModel never enters here
    open_minds: bool
    host_hash: str | None = None  # SHA-256 of the host token, kept for restored games too
    seat_hashes: dict[int, str] = field(default_factory=dict)  # SHA-256 of each seat token, kept for restored games
    watch_hash: str | None = None  # SHA-256 of the one live watch token, if any
    watch_minds: bool = False  # host asked a no-person game's watch link to show minds
    cheat: bool = False
    counted: bool = True
    stopped: bool = False
    recorded: bool = False  # the finished game is on the scoreboard, exactly once
    cloud_requests: int | None = None  # the shared request limit of the cloud seats, if any
    budget: Budget | None = None  # the one Budget of this game: continue and replace go on with it
    hub: Hub = field(default_factory=lambda: Hub())
    lock: threading.RLock = field(default_factory=threading.RLock)  # guards the record, short
    room: str | None = None  # the room code of this game, if it has one
    title: str = ""  # the world's name, shown with the room
    freed: set[int] = field(default_factory=set)  # seats given away by the host; saved, so they survive a restart
    pace_noted: bool = False  # its answer times are in the pace book
    interview_stop: threading.Event = field(default_factory=threading.Event)  # set when the server stops
    interview_lock: threading.RLock = field(default_factory=threading.RLock)  # one interview run per game
    interview_checked: bool = False  # _maybe_interviews has decided for this record
    interview_busy: bool = False  # the interview thread is at work
    ended_before: bool = field(init=False, default=False)  # it was over already when it was opened here
    # Order of the locks: switch, then the runner's lock, then lock / hub.lock / the store's lock. The runner publishes
    # while holding its own lock and publishing takes the last three, so nobody may hold those and wait for the runner.
    switch: threading.Lock = field(default_factory=threading.Lock)  # stop, continue and replace: one after another

    def __post_init__(self) -> None:
        self.ended_before = self.game.state.phase == Phase.OVER

    def has_person(self) -> bool:
        """True when at least one seat is a person."""
        return any(s.get("kind") == "person" for s in self.seats)

    def seat_ids(self) -> set[int]:
        """Seats with a token right now, plain or hash only (a restored game has hashes only)."""
        return set(self.seat_tokens) | set(self.seat_hashes)

    def has_seat_token(self, seat: int) -> bool:
        return seat in self.seat_tokens or seat in self.seat_hashes

    def seat_shown(self, token: str) -> int | None:
        """The seat this key belongs to, or None. Every seat is compared, so the time taken tells nothing."""
        given, found = hash_token(token), None
        with self.lock:
            wanted = {**self.seat_hashes, **{seat: hash_token(known) for seat, known in self.seat_tokens.items()}}
        for seat, value in wanted.items():
            if hmac.compare_digest(given, value):
                found = seat
        return found

    def over(self) -> bool:
        """The game is over and its end is saved and shown. Between working out the last move and saving it the phase
        already says OVER, but a failed save takes that move back: secrets shown by then could not be taken back.

        Read without the runner's lock: the runner holds it across act and save, so one stuck save would stall
        every request."""
        game = self.game
        return game.state.phase == Phase.OVER and self.hub.last_event_no >= len(game.events)

    def minds_open(self) -> bool:
        """Thoughts and the secrets of others may be shown: no people, open minds, cheat, or over."""
        return not self.has_person() or self.open_minds or self.cheat or self.over()

    def status(self) -> dict:
        try:
            status = dict(self.runner.status())
            # "since" is the server's own clock; a page needs to know how long it has been
            status["seconds"] = max(0, int(time.monotonic() - status["since"]))
            return status
        except Exception:  # a broken runner must not take the server down
            return {"state": "offline", "seat": self.game.state.turn.seat, "since": time.time(), "message": ""}


class _Conn:
    """One stream reader: a bounded queue; a reader that falls behind is dropped, never waited for."""

    def __init__(self) -> None:
        self.queue: queue.Queue[dict | None] = queue.Queue(maxsize=_QUEUE)
        self.dead = False
        self.seat: int | None = None  # seat token this stream was opened with, if any
        self.watch = False  # opened with the watch token

    def offer(self, rec: dict) -> None:
        if self.dead:
            return
        try:
            self.queue.put_nowait(rec)
        except queue.Full:
            self.dead = True  # the reader is too slow: it will be closed at its next check


class Hub:
    """The stream of one game: text pieces for late readers, a queue per connected reader.

    Events are not buffered: a reader replays them from the game's own events, bounded by
    `last_event_no`, the newest event number published so far. Taking the watermark and adding
    the reader happen in one lock step, so no event is missed or sent twice."""

    def __init__(self) -> None:
        self.lock = threading.RLock()  # reentrant: _stream holds it while calling add()
        self.buffer: deque[dict] = deque(maxlen=_BUFFER)  # text pieces only
        self.conns: list[_Conn] = []
        self.last_event_no = 0

    def publish(self, kind: str, data: Any) -> None:
        """Called by the runner; never blocks: a slow reader is dropped, the game goes on."""
        rec = {"kind": kind, "data": data}
        with self.lock:
            if kind == "event":
                no = data.get("no") if isinstance(data, dict) else None
                if isinstance(no, int) and not isinstance(no, bool):
                    if no <= self.last_event_no:
                        return  # shown already: a stopped runner reports a late save after the game was reloaded
                    self.last_event_no = no
            elif kind in ("text", "thinking", "diary"):
                self.buffer.append(rec)  # status needs no buffer: a new reader gets a fresh one
            for conn in self.conns:
                conn.offer(rec)

    def catch_up(self, events: list[dict]) -> None:
        """Show what was saved but never published, when the game is loaded again."""
        with self.lock:
            for event in events[self.last_event_no:]:
                self.publish("event", event)

    def add(self) -> _Conn:
        conn = _Conn()
        with self.lock:
            self.conns.append(conn)
        return conn

    def remove(self, conn: _Conn) -> None:
        with self.lock:
            if conn in self.conns:
                self.conns.remove(conn)

    def close_seat(self, seat: int) -> None:
        """Drop every live stream opened with `seat`'s token (e.g. the seat was replaced)."""
        with self.lock:
            for conn in list(self.conns):
                if conn.seat == seat:
                    conn.dead = True
                    try:
                        conn.queue.put_nowait(None)  # wake the reader loop at once
                    except queue.Full:
                        pass

    def close_watch(self) -> None:
        """Drop every live stream opened with the watch token (link ended or replaced)."""
        with self.lock:
            for conn in list(self.conns):
                if conn.watch:
                    conn.dead = True
                    try:
                        conn.queue.put_nowait(None)
                    except queue.Full:
                        pass

    def snapshot(self) -> list[dict]:
        with self.lock:
            return list(self.buffer)


class Handler(http.server.BaseHTTPRequestHandler):
    """One HTTP connection. Every answer is JSON or SSE; no CORS headers, no stack traces."""

    protocol_version = "HTTP/1.1"
    timeout = _READ_TIMEOUT  # seconds for the request line and the body; then the connection goes
    server_version = "Pactbreaker"
    sys_version = ""  # never leak the Python version in the Server header
    server: GameServer  # set by the ThreadingHTTPServer

    # -- plumbing ------------------------------------------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:
        """Log method and status only: never a path, a header or a body."""
        text = fmt % args if args else fmt
        if text.startswith("code "):  # send_error passes the whole request line along
            text = text.split(",")[0]
        self.server.log_lines.append(text)

    def log_request(self, code: int = "-", size: int = "-") -> None:
        """Override: the default would log the whole request line, path and query included."""
        self.server.log_lines.append(f"{self.command} {code}")

    @staticmethod
    def _filter_status(data: Any, detailed: bool) -> Any:
        """Host (and admin) callers see the runner's message as-is; others get the state
        and a short fixed text, never exception text with a server address."""
        if detailed or not isinstance(data, dict):
            return data
        out = dict(data)
        if out.get("message") != _CHEAT_NOTE:
            out["message"] = _FIXED_STATUS_MESSAGES.get(out.get("state"), "")
        return out

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Clean JSON for framework errors (unknown method, bad request line): never HTML, never
        the request line, and an unlisted method is a 405 like every other wrong method."""
        if code == 501:
            code, error_code, text = 405, "bad_method", "this call needs another method"
        elif code == 400:
            error_code, text = "bad_request", "the request is malformed"
        elif code == 404:
            error_code, text = "not_found", "no such call"
        elif code >= 500:
            error_code, text = "internal", "the server met an unexpected problem"
        else:
            error_code, text = "bad_request", "the request is malformed"
        self.close_connection = True
        body = json.dumps({"error": {"code": error_code, "message": text}}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _fail(self, status: int, code: str, message: str) -> None:
        """One clean error: a fixed code and a safe message, never a path, key or traceback.

        The connection closes: a body that was refused before it was read would otherwise
        bleed into the next request on this connection."""
        self._drain_if_unread()
        self.close_connection = True
        body = json.dumps({"error": {"code": code, "message": message}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _json(self, status: int, obj: Any, headers: dict[str, str] | None = None) -> None:
        self._drain_if_unread()  # a body nobody read must not bleed into the next request
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _bytes(self, status: int, data: bytes, ctype: str, headers: dict[str, str] | None = None) -> None:
        self._drain_if_unread()  # a body nobody read must not bleed into the next request
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def _host_ok(self) -> bool:
        """Host must be an IP address, localhost, or an --allow-host name; anything else is refused."""
        raw = self.headers.get("Host")
        if raw is None:
            return False
        host = raw.strip()
        if host.startswith("["):  # IPv6 literal with port
            host = host[1 : host.find("]")] if "]" in host else ""
        elif ":" in host:
            host = host.rsplit(":", 1)[0]
        host = host.strip("[]").lower()
        if not host or host == "localhost":
            return bool(host)  # empty is bad, localhost is good
        return _is_ip(host) or host in self.server.allow_hosts

    def _token(self) -> str | None:
        """The bearer token of this request, or None. Never echoed anywhere."""
        header = self.headers.get("Authorization")
        if not header:
            return None
        parts = header.split(" ", 1)
        if len(parts) != 2 or parts[0] != "Bearer" or not parts[1]:
            return None
        return parts[1]

    def _admin_ok(self) -> bool:
        """True when this request carries the admin token of the data folder."""
        token = self._token()
        return token is not None and _same_token(token, self.server.admin_token)

    def _admin(self) -> bool:
        """The admin gate: answers 403 and returns False when the caller is no admin."""
        if self._admin_ok():
            return True
        self._fail(403, "admin_required", "an admin token is needed for this call")
        return False

    def _caller(self) -> _Caller:
        """Who this request is, by constant-time token comparison over all live games.

        Plain tokens are checked when this process made them; restored games
        keep only SHA-256 hashes, so the presented token's hash is compared too."""
        token = self._token()
        if token is None:
            return _Caller()
        given_hash = hash_token(token)
        for record in self.server.games():
            if record.host_hash and hmac.compare_digest(given_hash, record.host_hash):
                return _Caller(record=record, role="host")
            if record.host_token and _same_token(token, record.host_token):
                return _Caller(record=record, role="host")
            for seat, seat_token in list(record.seat_tokens.items()):
                if _same_token(token, seat_token):
                    return _Caller(record=record, role="seat", seat=seat)
            for seat, wanted in list(record.seat_hashes.items()):
                if hmac.compare_digest(given_hash, wanted):
                    return _Caller(record=record, role="seat", seat=seat)
            if record.watch_hash and hmac.compare_digest(given_hash, record.watch_hash):
                return _Caller(record=record, role="watch")
        return _Caller()

    def _drain_declared(self, size: int, max_bytes: int = _DRAIN_MAX, seconds: float = _DRAIN_SECONDS) -> None:
        """Read and drop at most `max_bytes` of a declared body, for at most `seconds` in total.

        Closing over unread body data resets the connection and destroys the answer, so an
        oversized or ignored body is drained first — but only this far, so a hostile
        Content-Length cannot hold the thread hostage."""
        remaining = min(size, max_bytes)
        deadline = time.monotonic() + seconds
        try:
            old_timeout = self.connection.gettimeout()
        except Exception:
            old_timeout = None
        try:
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    self.connection.settimeout(left)
                except Exception:
                    pass
                try:
                    chunk = self.rfile.read1(min(remaining, 65536))  # what is there, so the limit holds
                except OSError:
                    break
                if not chunk:
                    break
                remaining -= len(chunk)
                size -= len(chunk)
        finally:
            if size > 0:  # the rest would be read as the next request
                self.close_connection = True
            if old_timeout is not None:
                try:
                    self.connection.settimeout(old_timeout)
                except Exception:
                    pass

    def _drain_if_unread(self) -> None:
        """Read and drop a request body nobody touched, so the close / next request is clean."""
        if getattr(self, "_body_read", False):
            return
        length = self.headers.get("Content-Length")
        if not length:
            return
        try:
            size = int(length)
        except ValueError:
            return
        if size > 0:
            self._drain_declared(size)

    def _read_body(self) -> bytes | None:
        """The request body up to MAX_BODY; None and a 4xx when it is missing, wrong or too big."""
        length = self.headers.get("Content-Length")
        if length is None:
            self._fail(411, "no_body", "this call needs a body with Content-Length")
            return None
        try:
            size = int(length)
        except ValueError:
            self._fail(400, "bad_body", "Content-Length is not a number")
            return None
        if size < 0:
            self._fail(400, "bad_body", "Content-Length is not a number")
            return None
        self._body_read = True  # this call owns the body now: _fail must not drain it again
        if size > MAX_BODY:
            # Drain (capped) so the connection closes cleanly: closing over unread body
            # data would reset the connection and destroy the 413 answer.
            self._drain_declared(size)
            self._fail(413, "body_too_large", f"the body must be at most {MAX_BODY} bytes")
            return None
        if size == 0:
            return b""
        try:
            return self.rfile.read(size)
        except OSError:
            self._fail(400, "bad_body", "the body could not be read")
            return None

    def _read_json(self) -> dict | None:
        """A JSON object body; clean 4xx for empty, broken, too big, non-finite or not-an-object."""
        raw = self._read_body()
        if raw is None:
            return None
        if not raw.strip():
            self._fail(400, "bad_json", "the body is empty")
            return None
        try:
            obj = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
        except (ValueError, UnicodeDecodeError, RecursionError):
            self._fail(400, "bad_json", "the body is not valid JSON")
            return None
        if not isinstance(obj, dict):
            self._fail(400, "bad_json", "the body must be a JSON object")
            return None
        return obj

    # -- dispatch ------------------------------------------------------------------------

    def _route(self, method: str) -> None:
        if not self._host_ok():
            self._fail(403, "bad_host", "this server only answers IP addresses, localhost and allowed names")
            return
        path, _, query = self.path.partition("?")  # no urlsplit: it would read //host as a netloc
        if "\\" in path or "\x00" in path or path.startswith("//"):
            self._fail(400, "bad_path", "the path is not allowed")
            return
        try:
            path = urllib.parse.unquote(path, errors="strict")
        except UnicodeDecodeError:
            self._fail(400, "bad_path", "the path is not valid UTF-8")
            return
        if "\\" in path or "\x00" in path or path.startswith("//"):
            self._fail(400, "bad_path", "the path is not allowed")
            return
        segments = path.split("/")
        if path == "/" and method == "GET":
            self._serve_static(())  # the page itself; every other method stays a 404 below
            return
        # strict segments: empty, "." and ".." anywhere (also from %2e tricks) are refused
        if any(seg in ("", ".", "..") for seg in segments[1:]):
            self._fail(404, "not_found", "no such call")
            return
        try:
            self._dispatch(method, segments[1:], query)
        except BadRequest as error:
            self._fail(400, "bad_request", str(error))  # a message written here: safe to send
        except RuleError as error:
            status = 409 if error.code == "stale" else 400
            self._fail(status, error.code, str(error.message))
        except SaveError:
            self._fail(400, "bad_save", "the save is damaged or unknown")
        except ValueError:
            self._fail(400, "bad_request", "the request has the wrong shape")  # never the raw text
        except BrokenPipeError:
            pass
        except Exception:  # never a stack trace, never a path, never a key
            self.server.log_lines.append(f"internal error in {type(self).__name__}")
            self._fail(500, "internal", "the server met an unexpected problem")

    def _dispatch(self, method: str, segments: list[str], query: str) -> None:
        """Strict routing: only the calls in the contract exist, ids are matched literally."""
        head = segments[0] if segments else ""
        if head != "api":
            if method == "GET":
                self._serve_static(tuple(segments))  # files of web/ only, never outside it
            else:
                self._fail(404, "not_found", "no such call")
            return
        rest = segments[1:]
        if not rest:
            self._fail(404, "not_found", "no such call")
            return
        target, tail = rest[0], rest[1:]
        if method == "GET":
            if target == "settings" and not tail:
                self._get_settings(tail, query)
            elif target == "models" and not tail:
                if self._admin():
                    self._get_models(tail, query)
            elif target == "games" and not tail:
                if self._admin():
                    self._get_games(tail, query)
            elif target == "maps" and not tail:
                if self._admin():
                    self._get_maps(tail, query)
            elif target == "games" and _ID_RE.fullmatch(tail[0]):
                self._get_game(tail, query)
            elif target == "rooms" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                self._get_room(tail, query)
            elif target == "scoreboard" and not tail:
                self._get_scoreboard(tail, query)
            elif target == "habits" and not tail:
                self._get_habits(tail, query)
            elif target == "speech" and not tail:
                self._get_speech(tail, query)
            elif target == "series" and not tail:
                if self._admin():
                    self._get_series(tail, query)
            elif target == "series" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                if self._admin():
                    self._get_series_one(tail, query)
            else:
                self._fail(404, "not_found", "no such call")
        elif method == "POST":
            if target == "settings" and tail == ["check"]:
                self._post_settings_check(tail, query)
            elif target == "models" and not tail:
                if self._admin():
                    self._post_models(tail, query)
            elif target == "models" and tail == ["find"]:
                if self._admin():
                    self._post_find_models(tail, query)
            elif target == "maps" and not tail:
                if self._admin():
                    self._post_maps(tail, query)
            elif target == "models" and len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "test":
                if self._admin():
                    self._post_model_test(tail, query)
            elif target == "games" and not tail:
                if self._admin():
                    self._post_games(tail, query)
            elif target == "games" and len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "open":
                if self._admin():
                    self._open_saved(tail[0])
            elif target == "games" and _ID_RE.fullmatch(tail[0]):
                self._post_game(tail, query)
            elif target == "rooms" and len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "join":
                self._post_room_join(tail, query)
            elif target == "odds" and not tail:
                self._post_odds(tail, query)
            elif target == "world" and not tail:
                if self._admin():
                    self._post_world(tail, query)
            elif target == "import" and not tail:
                if self._admin():
                    self._post_import(tail, query)
            elif target == "speech" and tail == ["find"]:
                if self._admin():
                    self._post_speech_find(tail, query)
            elif target == "speech" and tail == ["try"]:
                if self._admin():
                    self._post_speech_try(tail, query)
            elif target == "speech" and not tail:
                if self._admin():
                    self._post_speech(tail, query)
            elif target == "series" and not tail:
                if self._admin():
                    self._post_series(tail, query)
            elif (target == "series" and len(tail) == 2 and _ID_RE.fullmatch(tail[0])
                  and tail[1] in ("stop", "continue")):
                if self._admin():
                    getattr(self, "_series_" + tail[1])(tail[0])
            else:
                self._fail(404, "not_found", "no such call")
        elif method == "DELETE":
            if target == "models" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                if self._admin():
                    self._delete_model(tail, query)
            elif target == "maps" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                if self._admin():
                    self._delete_map(tail, query)
            elif target == "series" and len(tail) == 1 and _ID_RE.fullmatch(tail[0]):
                if self._admin():
                    self._series_delete(tail[0])
            else:
                self._fail(404, "not_found", "no such call")
        else:
            self._fail(405, "bad_method", "this call needs another method")

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_DELETE(self) -> None:
        self._route("DELETE")

    def do_PUT(self) -> None:
        self._fail(405, "bad_method", "this call needs another method")

    def do_HEAD(self) -> None:
        self._fail(405, "bad_method", "this call needs another method")

    def do_PATCH(self) -> None:
        self._fail(405, "bad_method", "this call needs another method")

    def do_OPTIONS(self) -> None:
        # no CORS headers are ever sent, not even for a preflight
        self._fail(405, "bad_method", "this call needs another method")

    # -- the static files of web/ ----------------------------------------------------------

    def _serve_static(self, parts: tuple[str, ...]) -> None:
        """One file of web/ and nothing else: never outside the folder, never a link, never a
        directory, only the types the page needs. `parts` already passed the strict segment
        checks (no empty, dot, dotdot, backslash or NUL), so the realpath check is the last wall."""
        root = self.server.web_dir
        if not root:
            self._fail(404, "not_found", "no such call")
            return
        if not parts:
            parts = ("index.html",)
        target = os.path.realpath(os.path.join(root, *parts))
        real_root = os.path.realpath(root)
        if target != real_root and not target.startswith(real_root + os.sep):
            self._fail(404, "not_found", "no such call")  # a link out of web/ is refused
            return
        ctype = _CONTENT_TYPES.get(os.path.splitext(target)[1].lower())
        if ctype is None or not os.path.isfile(target):
            self._fail(404, "not_found", "no such call")
            return
        try:
            with open(target, "rb") as handle:
                data = handle.read()
        except OSError:
            self._fail(404, "not_found", "no such call")
            return
        headers = {"Cache-Control": "no-cache"}
        if ctype == "text/html":
            headers["Content-Security-Policy"] = _CSP
        self._bytes(200, data, ctype + "; charset=utf-8", headers)

    # -- helpers for bodies ----------------------------------------------------------------

    @staticmethod
    def _need(cond: bool, message: str) -> None:
        if not cond:
            raise BadRequest(message)

    @staticmethod
    def _int(obj: dict, key: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
        value = obj.get(key)
        Handler._need(isinstance(value, int) and not isinstance(value, bool), f"{key} must be an integer")
        if minimum is not None:
            Handler._need(value >= minimum, f"{key} must be at least {minimum}")
        if maximum is not None:
            Handler._need(value <= maximum, f"{key} must be at most {maximum}")
        return value

    @staticmethod
    def _str(obj: dict, key: str, *, maximum: int = 4096) -> str:
        value = obj.get(key)
        Handler._need(isinstance(value, str) and 0 < len(value) <= maximum, f"{key} must be a short non-empty string")
        return value

    @staticmethod
    def _opt_str(obj: dict, key: str, *, maximum: int = 4096) -> str | None:
        value = obj.get(key)
        Handler._need(value is None or (isinstance(value, str) and len(value) <= maximum),
                      f"{key} must be a string or null")
        return value

    @staticmethod
    def _opt_bool(obj: dict, key: str) -> bool:
        value = obj.get(key, False)
        Handler._need(isinstance(value, bool), f"{key} must be a bool")
        return value

    @staticmethod
    def _opt_number(obj: dict, key: str, *, minimum: float = 0.0) -> float | None:
        value = obj.get(key)
        Handler._need(value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)
                                        and math.isfinite(value) and value >= minimum),
                      f"{key} must be a finite number >= {minimum} or null")
        return None if value is None else float(value)

    # -- /api/settings ---------------------------------------------------------------------

    def _get_settings(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        self._json(200, {"specs": describe(), "presets": PRESETS})

    def _post_settings_check(self, tail: list[str], query: str) -> None:
        body = self._read_json()
        if body is None:
            return
        preset = body.get("preset", "standard")
        self._need(isinstance(preset, str), "preset must be a string")
        changes = body.get("changes", {})
        self._need(isinstance(changes, dict), "changes must be an object")
        try:
            settings = make(preset, **changes)
            problems = check_settings(settings)
        except ValueError as exc:
            # what settings.py says is wrong is the point of this call: its own words, safe to say
            settings, problems = None, [str(exc)]
        seats = body.get("seats")
        estimate: dict | None = None
        if seats is not None:
            self._need(isinstance(seats, list), "seats must be a list")
            for seat in seats:
                self._need(isinstance(seat, dict), "each seat must be an object")
            if settings is not None:
                # only the owner of the models learns how fast they are
                timed, measured = self.server.with_pace(seats) if self._admin_ok() else (seats, [])
                estimate = {**duration(settings, timed), "measured": measured}
        self._json(200, {"problems": problems, "estimate": estimate})

    # -- /api/models (admin only) -------------------------------------------------------------

    def _get_models(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        self._json(200, {"models": self.server.book.list()})  # never with keys

    def _post_models(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        body = self._read_json()
        if body is None:
            return
        name = self._str(body, "name", maximum=200)
        url = self._str(body, "url")
        model = self._str(body, "model", maximum=500)
        key = self._opt_str(body, "key", maximum=4096)
        effort = body.get("effort", "xhigh")
        self._need(isinstance(effort, str), "effort must be a string")
        slots = body.get("slots", 1)
        self._need(isinstance(slots, int) and not isinstance(slots, bool) and slots >= 1,
                   "slots must be an integer >= 1")
        cloud = self._opt_bool(body, "cloud")
        model_id = self.server.book.add(name, url, model, key=key, effort=effort, slots=slots, cloud=cloud)
        self._json(201, {"id": model_id})

    def _post_find_models(self, tail: list[str], query: str) -> None:
        """POST /api/models/find (admin): {url, key?} -> {models: [...]}.

        The address rules are ChatModel's (http/https with a host, via
        find_models). Failures are fixed plain words, 502: the key, the
        address and any upstream detail never reach the answer or the log.
        """
        self._need(tail == ["find"], "no such call")
        body = self._read_json()
        if body is None:
            return
        url = self._str(body, "url")
        self._need(all(32 <= ord(ch) != 127 for ch in url), "url must be a short non-empty string")
        key = self._opt_str(body, "key", maximum=4096) or None
        try:
            models = find_models(url, key=key)
        except NeedsKey:
            self._fail(502, "model_find_needs_key", "This address wants a key")
        except NoModelList:
            self._fail(502, "model_find_no_list", "This address answers, but it has no list of models")
        except ConnectError as error:
            if getattr(error, "status", None) is not None:
                self._fail(502, "model_find_no_list", "This address answers, but it has no list of models")
            else:
                self._fail(502, "model_find_unreachable", "Nothing answers at this address")
        else:
            self._json(200, {"models": models})
            return
        return

    def _delete_model(self, tail: list[str], query: str) -> None:
        self._need(len(tail) == 1 and _ID_RE.fullmatch(tail[0]), "no such call")
        self.server.book.remove(tail[0])
        self._json(200, {"ok": True})

    def _post_model_test(self, tail: list[str], query: str) -> None:
        self._need(len(tail) == 2 and _ID_RE.fullmatch(tail[0]) and tail[1] == "test", "no such call")
        result = self.server.book.test(tail[0])
        self._json(200, result)

    # -- /api/speech ---------------------------------------------------------------------

    def _get_speech(self, tail: list[str], query: str) -> None:
        """GET /api/speech: the admin also gets url, model, voices and has_key —
        never the key; everybody else gets only {"on"}."""
        self._need(not tail, "no such call")
        if self._admin_ok():
            self._json(200, self.server.speaker.details())
        else:
            self._json(200, {"on": self.server.speaker.on()})

    def _post_speech_find(self, tail: list[str], query: str) -> None:
        """POST /api/speech/find (admin): {url, key?} -> {url, models, voices}.

        Same address, time and size rules as POST /api/models/find (8 seconds and
        1 MB in all, via find_speech). Failures are fixed plain words, 502: the key,
        the address and any upstream detail never reach the answer or the log. A
        program with no voice list still answers 200, with voices empty."""
        self._need(tail == ["find"], "no such call")
        body = self._read_json()
        if body is None:
            return
        url = self._str(body, "url")
        self._need(all(32 <= ord(ch) != 127 for ch in url), "url must be a short non-empty string")
        key = self._opt_str(body, "key", maximum=4096) or None
        try:
            found = find_speech(url, key=key)
        except NeedsKey:
            self._fail(502, "speech_find_needs_key", "This address wants a key")
        except NoModelList:
            self._fail(502, "speech_find_no_list", "This address answers, but it has no list of models")
        except ConnectError as error:
            if getattr(error, "status", None) is not None:
                self._fail(502, "speech_find_no_list", "This address answers, but it has no list of models")
            else:
                self._fail(502, "speech_find_unreachable", "Nothing answers at this address")
        except ValueError:
            self._fail(400, "bad_request", "the address is not a plain http address")
        else:
            self._json(200, found)
            return
        return

    def _post_speech_try(self, tail: list[str], query: str) -> None:
        """POST /api/speech/try (admin): {url, model, voice, key?, text?} -> the sound
        of one short sentence, without saving anything. A bad shape is a 400, a
        program that does not answer is a 502 in plain words, as SpeechError says."""
        self._need(tail == ["try"], "no such call")
        body = self._read_json()
        if body is None:
            return
        url = self._str(body, "url")
        model = self._str(body, "model", maximum=500)
        voice = self._str(body, "voice", maximum=200)
        key = self._opt_str(body, "key", maximum=4096)
        text = body.get("text")
        self._need(text is None or isinstance(text, str), "text must be a string or null")
        try:
            sound, ctype = try_say(url, model, voice, key=key, text=text)
        except SpeechError as error:
            self._fail(502, "speech_failed", str(error) or "the speech server did not answer")
            return
        except ValueError:
            self._fail(400, "bad_request", "the request has the wrong shape")
            return
        self._bytes(200, sound, ctype, {"Cache-Control": "no-store"})

    def _post_speech(self, tail: list[str], query: str) -> None:
        """POST /api/speech (admin): {url, model, voices?, key?} turns speech on, {"off": true} off."""
        body = self._read_json()
        if body is None:
            return
        if body.get("off") is True:
            self.server.speaker.off()
            self._json(200, {"on": False})
            return
        url = self._str(body, "url")
        model = self._str(body, "model", maximum=500)
        voices = body.get("voices", ["alloy"])
        self._need(isinstance(voices, list) and voices
                   and all(isinstance(v, str) and 0 < len(v.strip()) <= 200 for v in voices),
                   "voices must be a non-empty list of short names")
        key = self._opt_str(body, "key", maximum=4096)
        try:
            # a save without a key keeps the old key for the same address only
            self.server.speaker.configure_save(url, model, voices, key=key,
                                               key_given="key" in body and key is not None)
        except ValueError as error:
            self._fail(400, "bad_request", str(error))  # a message written here: safe to send
            return
        self._json(200, {"on": True})

    def _game_speech(self, record: GameRecord, caller: _Caller) -> None:
        """POST /api/games/ID/speech {no}: the sound of one message, reply, offer or answer, in the
        caller's own numbering and only of what the caller may see. The words of the event only:
        never a thought."""
        if caller.role == "none":
            self._fail(403, "no_access", "a seat or host token is needed")
            return
        body = self._read_json()
        if body is None:
            return
        number = self._int(body, "no", minimum=1)
        speaker = self.server.speaker
        if not speaker.on():
            self._fail(404, "speech_off", "speech is turned off")
            return
        viewer = caller.seat if caller.role == "seat" else len(record.game.state.players)  # a seat nobody has: public only

        def pick(game: Any) -> dict | None:
            shown = views.own_events(game.events, viewer) if not record.minds_open() \
                else views.events_for(game.events, None)  # minds open: everybody sees everything
            return next((e for e in shown if e.get("no") == number), None)

        event = record.runner.read(pick)
        data = event.get("data") if event and event.get("type") in ("message", "reply", "offer", "answer") else None
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            self._fail(404, "no_such_message", "no such message")
            return
        seat = data.get("from")
        voice_seat = seat if isinstance(seat, int) and not isinstance(seat, bool) else 0
        try:
            sound, ctype = speaker.say(text, voice_seat)
        except SpeechError:
            self._fail(502, "speech_failed", "the speech server did not answer")
            return
        self._bytes(200, sound, ctype, {"Cache-Control": "no-store"})
    # -- /api/maps (admin only) --------------------------------------------------------------

    def _get_maps(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        maps = []
        for entry in self.server.map_book.list():
            data = self.server.map_book.get(entry["id"])
            if data is not None:
                maps.append({"id": entry["id"], **data})
        self._json(200, {"maps": maps})

    def _post_maps(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        body = self._read_json()
        if body is None:
            return
        problems = check_map(body)
        self._need(not problems, "the map has problems: " + "; ".join(problems))
        try:
            map_id = self.server.map_book.save(body)
        except ValueError as exc:
            self._fail(400, "bad_map", str(exc))  # the book's own words: safe to say
            return
        self._json(201, {"id": map_id})

    def _delete_map(self, tail: list[str], query: str) -> None:
        self._need(len(tail) == 1 and _ID_RE.fullmatch(tail[0]), "no such call")
        try:
            self.server.map_book.remove(tail[0])
        except KeyError:
            self._fail(404, "no_map", "no such map")
            return
        self._json(200, {"ok": True})

    # -- /api/games: list, create, open (admin) ----------------------------------------------

    def _get_games(self, tail: list[str], query: str) -> None:
        """GET /api/games (admin): the saved games and which are open; never a token."""
        self._need(not tail, "no such call")
        live = {record.id: record for record in self.server.games()}
        games = []
        for entry in self.server.store.list():
            meta = entry.get("meta") or {}
            game_id = entry.get("id")
            record = live.get(game_id)
            item: dict[str, Any] = {"id": game_id, "counted": bool(meta.get("counted", True)),
                                    "recorded": bool(meta.get("recorded", False)), "open": record is not None}
            if record is not None:
                item["status"] = record.status()
            games.append(item)
        self._json(200, {"games": games})

    def _seat_name(self, raw: dict, index: int) -> str:
        """The name of a seat on one line: it is shown to people and told to models."""
        name = " ".join("".join(ch if ch.isprintable() else " " for ch in self._str(raw, "name", maximum=100)).split())
        self._need(name != "", f"seat {index}: the name is empty")
        return name

    def _seat_spec(self, raw: Any, known_models: set[str], index: int) -> dict:
        """One seat spec, validated exactly as at creation; used for create and replace alike."""
        self._need(isinstance(raw, dict), f"seat {index} must be an object")
        kind = raw.get("kind")
        self._need(kind in _SEAT_KINDS, f"seat {index}: kind must be person, llm or bot")
        spec: dict[str, Any] = {"kind": kind, "name": self._seat_name(raw, index)}
        if kind == "llm":
            model_id = raw.get("model_id")
            self._need(isinstance(model_id, str) and model_id in known_models,
                       f"seat {index}: model_id must name a model in the book")
            spec["model_id"] = model_id
            effort = raw.get("effort")
            self._need(effort is None or isinstance(effort, str), f"seat {index}: effort must be a string or null")
            if effort:
                spec["effort"] = effort
        bot = raw.get("bot")
        self._need(bot is None or isinstance(bot, str), f"seat {index}: bot must be a string or null")
        self._need(kind != "bot" or bot in BOTS, f"seat {index}: bot must be one of {', '.join(sorted(BOTS))}")
        if bot:
            spec["bot"] = bot
        personality = self._opt_str(raw, "personality", maximum=100)
        if personality:
            spec["personality"] = personality
        time_limit = self._opt_number(raw, "time_limit")
        if time_limit is not None:
            spec["time_limit"] = time_limit
        reply_limit = self._opt_number(raw, "reply_limit")
        if reply_limit is not None:
            spec["reply_limit"] = reply_limit
        return spec

    def _post_games(self, tail: list[str], query: str) -> None:
        """POST /api/games (admin): create {settings, seats, world_code? or map, open_minds?, cloud_requests?, open_seats?}."""
        self._need(not tail, "no such call")
        body = self._read_json()
        if body is None:
            return
        raw_settings = body.get("settings")
        self._need(isinstance(raw_settings, dict), "settings must be an object")
        settings = Settings.from_dict(raw_settings)  # unknown keys raise RuleError -> 400
        problems = check_settings(settings)
        self._need(not problems, "the settings have problems: " + "; ".join(str(p) for p in problems))
        raw_seats = body.get("seats")
        self._need(isinstance(raw_seats, list), "seats must be a list")
        self._need(len(raw_seats) == settings.players, "the number of seats must equal settings.players")
        known_models = {m["id"] for m in self.server.book.list()}
        seats = [self._seat_spec(raw, known_models, i) for i, raw in enumerate(raw_seats)]
        open_seats = body.get("open_seats", [])  # people who come later with the room code
        self._need(isinstance(open_seats, list)
                   and all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(seats)
                           and seats[i]["kind"] == "person" for i in open_seats),
                   "open_seats must be a list of seats for people")
        open_seats = set(open_seats)
        cloud_requests = body.get("cloud_requests")
        if cloud_requests is not None:
            self._need(isinstance(cloud_requests, int) and not isinstance(cloud_requests, bool)
                       and cloud_requests >= 1, "cloud_requests must be an integer >= 1")
        # a cloud seat without a limit, a model or effort that does not exist: a clean 400 before anything is saved
        budget = self._budget_for(seats, cloud_requests)
        runner_seats = self._resolve_models(seats, budget)  # resolved once, passed to _register
        world_code = None
        map_data = self._own_map(body)
        if map_data is not None:
            # an own map decides the world size: the settings take territories and regions from it
            self._need(len(map_data["lands"]) >= 3 * len(seats), f"this map has {len(map_data['lands'])} lands: enough for "
                       f"{len(map_data['lands']) // 3} players, because everybody needs at least 3")
            settings = replace(settings, territories=len(map_data["lands"]), regions=len(map_data["regions"]))
            world = world_from_map(map_data)
        else:
            world_code = self._opt_str(body, "world_code", maximum=2000)  # all settings changed: about 600
            world = generate_world(settings, world_code)
        open_minds = self._opt_bool(body, "open_minds")
        dice = SecretDice.fresh()
        self._hide_who_plays(seats)
        for spec, seat in zip(runner_seats, seats):
            spec["name"] = seat["name"]
        names = [str(seat["name"]) for seat in seats]
        game = Game.new(settings, world, dice, names)
        room = self._unused_room_code()
        meta = {"settings": settings.to_dict(), "seats": seats, "names": names, "world_code": world.code,
                "open_minds": open_minds, "counted": not open_minds, "created": time.time(),
                "cloud_requests": cloud_requests, "recorded": False,
                "room": room, "title": str(world.name), "free_seats": sorted(open_seats)}
        if map_data is not None:
            meta["map"] = map_data  # the drawn map itself, so the game shows where it came from
        game_id = self.server.store.create(game, dice, meta)
        record = self._register(game_id, game, seats, open_minds, counted=meta["counted"],
                                cloud_requests=cloud_requests, runner_seats=runner_seats, budget=budget,
                                freed=open_seats)
        self._room_info(record, meta)
        self._json(201, self._tokens(record))

    def _hide_who_plays(self, seats: list[dict]) -> dict[int, str]:
        """A seat named after its model or its bot would tell every player whom they face: it gets a plain name.

        Which model sits where is shown to people when the minds are open, never at the table. The start of such a
        word tells it as well ("Greed" for the greedy bot). Returns the names given, by seat."""
        given: dict[int, str] = {}
        taken = {str(seat["name"]).casefold() for seat in seats}
        for number, seat in enumerate(seats):
            if seat["kind"] == "person":
                continue
            told = {str(seat.get(key) or "").casefold() for key in ("bot", "model_id", "personality")}
            for entry in self.server.book.list() if seat["kind"] == "llm" else []:
                if entry["id"] == seat.get("model_id"):
                    told |= {str(entry.get("name") or "").casefold(), str(entry.get("model") or "").casefold()}
            name = str(seat["name"]).casefold()
            parts = [part for part in re.split(r"[\W_]+", name) if len(part) >= 4]
            starts = [piece for word in told for piece in re.split(r"[\W_]+", word) if piece]
            if any(word and word in name for word in told) \
                    or any(piece.startswith(part) for part in parts for piece in starts):
                seat["name"] = next(plain for plain in (*_PLAIN_NAMES, *(f"Player {n}" for n in range(1, 20)))
                                    if plain.casefold() not in taken)
                taken.add(seat["name"].casefold())
                given[number] = seat["name"]
        return given

    def _open_saved(self, game_id: str) -> None:
        """POST /api/games/ID/open (admin): load a saved game, paused, with new tokens.

        One lock over find, load and register: two opens at the same moment make one runner.
        The cloud budget comes only from the body, never from the save."""
        cloud_requests = self._opt_cloud_requests()
        if cloud_requests is self._BAD_BODY:
            return
        with self.server.lock:
            open_already = self.server.find(game_id)
            if open_already is not None and open_already.host_token == "":
                # an old link woke this game after a restart; nobody here knows a link in plain text:
                # the admin gets new ones, the old ones end
                with open_already.lock:
                    old = sorted(open_already.seat_ids())
                    open_already.host_hash, open_already.seat_hashes = None, {}
                    open_already.host_token = _new_token()
                    open_already.seat_tokens = {seat: _new_token() for seat in old}
                    open_already.watch_hash, open_already.watch_minds = None, False
                for seat in (None, *old):
                    open_already.hub.close_seat(seat)
                open_already.hub.close_watch()
                self._save_tokens(open_already)
                self._save_watch(open_already)
                self._json(201, self._tokens(open_already))
                return
            if open_already is not None:
                self._fail(409, "already_open", "this game is open already")
                return
            try:
                game, meta = self.server.store.load(game_id)
            except SaveError:
                self._fail(404, "no_game", "no such saved game")
                return
            seats = meta.get("seats", [])
            # a save is foreign data: its seats are checked like at creation, so it cannot name
            # a cloud model that is not in the book
            self._need(len(seats) == len(game.state.players), "the save's seats do not fit the game")
            known_models = self._models_of(seats)
            seats = [self._seat_spec(raw, known_models, i) for i, raw in enumerate(seats)]
            _rename_players(game, self._hide_who_plays(seats))  # also in a save from before names were hidden
            # seats given away before a restart stay free: they are not tokened again here
            record = self._register(game_id, game, seats, bool(meta.get("open_minds", False)),
                                    counted=bool(meta.get("counted", True)), paused=True,
                                    cloud_requests=cloud_requests,
                                    recorded=bool(meta.get("recorded", False)),
                                    cheat=bool(meta.get("cheat", False)),
                                    freed=self._freed_seats(meta, len(seats)))
            self._room_info(record, meta)
        self._record_if_over(record)
        self._json(201, self._tokens(record))

    _BAD_BODY = object()  # _opt_cloud_requests found a body it could not use

    def _opt_cloud_requests(self) -> Any:
        """cloud_requests from an optional body; None when there is no body, _BAD_BODY on a wrong one."""
        length = self.headers.get("Content-Length")
        if not length:
            return None
        try:
            if int(length) == 0:
                return None  # an empty body is no body: clients may send Content-Length: 0
        except ValueError:
            pass  # a broken length is left to _read_json for a clean error
        body = self._read_json()
        if body is None:
            return self._BAD_BODY
        value = body.get("cloud_requests")
        if value is not None:
            self._need(isinstance(value, int) and not isinstance(value, bool) and value >= 1,
                       "cloud_requests must be an integer >= 1")
        return value

    @staticmethod
    def _tokens(record: GameRecord) -> dict:
        """The answer of create and open: id and the tokens, seat keys as strings."""
        return {"id": record.id, "host_token": record.host_token,
                "seat_tokens": {str(seat): token for seat, token in list(record.seat_tokens.items())},
                "room": record.room}

    @staticmethod
    def _freed_seats(meta: dict, seat_count: int) -> set[int]:
        """Seats given away, as stored: only whole numbers in range of the seats."""
        raw = meta.get("free_seats") if isinstance(meta, dict) else None
        if not isinstance(raw, list):
            return set()
        return {i for i in raw if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < seat_count}

    def _unused_room_code(self) -> str:
        """8 letters without look-alikes, never a code already in use."""
        with self.server.rooms_lock:
            room = _new_room_code()
            while room in self.server.rooms:
                room = _new_room_code()
        return room

    def _room_info(self, record: GameRecord, meta: dict) -> None:
        """Attach the save's room code and title to a record and put the room in the registry."""
        code = meta.get("room") if isinstance(meta, dict) else None
        if isinstance(code, str) and code:
            record.room = code
            record.title = str(meta.get("title") or "")
            with self.server.rooms_lock:
                self.server.rooms.setdefault(code, {"game": record.id, "title": record.title})

    def _budget_for(self, seats: list[dict], cloud_requests: int | None) -> Budget | None:
        """One Budget shared by all cloud seats of the game; a cloud seat without a limit is a 400."""
        cloud = any(s.get("kind") == "llm" and self._is_cloud(s.get("model_id")) for s in seats)
        if not cloud:
            return None
        self._need(cloud_requests is not None, "a cloud model needs cloud_requests in the body")
        return Budget(cloud_requests)

    def _is_cloud(self, model_id: Any) -> bool:
        if not isinstance(model_id, str):
            return False
        for entry in self.server.book.list():
            if entry.get("id") == model_id:
                return bool(entry.get("cloud"))
        return False

    def _models_of(self, seats: Any) -> set[str]:
        """Ids a saved game may name: the models in the book, and removed ones the book still knows by name."""
        known = {m["id"] for m in self.server.book.list()}
        named = {s.get("model_id") for s in seats if isinstance(s, dict) and isinstance(s.get("model_id"), str)}
        return known | {m for m in named if self.server.book.identity(m)}

    def _model_gone(self, spec: dict) -> bool:
        """An LLM seat whose model was removed from the book."""
        return spec.get("kind") == "llm" and spec.get("model_id") not in {m["id"] for m in self.server.book.list()}

    def _refuse_without_model(self, record: GameRecord, rebuild: bool) -> bool:
        """True (and answered) when a seat has nobody to think for it. A running game keeps the model it has."""
        for seat, spec in enumerate(record.seats):
            if self._model_gone(spec) and (rebuild or record.runner._spec(seat).get("model") is None):
                self._fail(409, "model_gone", f"the model of {spec.get('name') or 'one seat'} was removed: "
                                              "give the seat to another model or a bot, then go on")
                return True
        return False

    def _resolve_models(self, seats: list[dict], budget: Budget | None, saved: bool = False) -> list[dict]:
        """Seat specs for the runner: every llm seat carries its ChatModel. The ChatModel never leaves.
        In a `saved` game a seat whose model was removed stays without one: the host gives it to another."""
        out: list[dict] = []
        for spec in seats:
            spec = dict(spec)
            if spec.get("kind") == "llm" and not (saved and self._model_gone(spec)):
                use_budget = budget if self._is_cloud(spec.get("model_id")) else None
                spec["model"] = self.server.book.open(spec["model_id"], effort=spec.get("effort") or None,
                                                      budget=use_budget)
            out.append(spec)
        return out

    def _publish_hook(self, record: GameRecord):
        """The runner's publish: into the hub, and a check whether a finished game must be recorded."""
        def publish(kind: str, data: Any) -> None:
            record.hub.publish(kind, data)
            self._record_if_over(record)
        return publish

    def _resolve_deferred(self, seats: list[dict]) -> list[dict]:
        """Seat specs for a restored cloud game: local models resolved, cloud seats left
        without a model until the host gives a new cloud budget (resume / continue)."""
        out: list[dict] = []
        for spec in seats:
            spec = dict(spec)
            if spec.get("kind") == "llm" and not self._is_cloud(spec.get("model_id")) and not self._model_gone(spec):
                spec["model"] = self.server.book.open(spec["model_id"], effort=spec.get("effort") or None)
            out.append(spec)
        return out

    def _save_tokens(self, record: GameRecord) -> None:
        """Persist only the hashes of a record's tokens (never plain text, never in a save).

        A failed write is logged and swallowed: the game still works in this process."""
        try:
            host_hash = record.host_hash or (hash_token(record.host_token) if record.host_token else None)
            if host_hash is None:
                return
            seat_hashes = dict(record.seat_hashes)
            for seat, token in record.seat_tokens.items():
                if token:
                    seat_hashes[seat] = hash_token(token)
            self.server.token_vault.set_game(record.id, host_hash, seat_hashes)
        except Exception:
            self.server.log_lines.append("token vault save failed")

    def _save_watch(self, record: GameRecord) -> None:
        """Persist only the hash of the live watch token (or its ending), never the token."""
        try:
            if record.watch_hash:
                self.server.watch_vault.set_watch(record.id, record.watch_hash, record.watch_minds)
            else:
                self.server.watch_vault.remove_watch(record.id)
        except Exception:
            self.server.log_lines.append("watch vault save failed")

    def _register(self, game_id: str, game: Game, seats: list[dict], open_minds: bool, counted: bool = True,
                  paused: bool = False, cloud_requests: int | None = None,
                  recorded: bool = False, cheat: bool = False,
                  runner_seats: list[dict] | None = None, budget: Budget | None = None,
                  freed: set[int] | None = None, restored_hashes: dict | None = None,
                  defer_cloud: bool = False, restored_watch: dict | None = None) -> GameRecord:
        """Build the record and the runner; seat tokens only for people, and none for the seats
        given away (`freed`): those stay free in the room, also after a restart.

        A game that starts paused gets pause(True) BEFORE start(), so no model is asked in between;
        the hub watermark covers the events the game already has, so a reader gets the whole replay.
        Callers that already resolved the models pass `runner_seats` (and its `budget`) so a
        refused create is refused before anything is stored, not re-resolved after.
        With `restored_hashes` the tokens are the old ones, known only as hashes: no new
        tokens are made and the vault is left as it was."""
        freed_set = {i for i in (freed or set())
                     if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(seats)
                     and seats[i].get("kind") == "person"}
        if restored_hashes is not None:
            if runner_seats is None:
                runner_seats = self._resolve_deferred(seats) if defer_cloud else self._resolve_models(seats, None, saved=True)
            host_hash = restored_hashes.get("host") if isinstance(restored_hashes, dict) else None
            seat_hashes: dict[int, str] = {}
            raw_seats = restored_hashes.get("seats") if isinstance(restored_hashes, dict) else None
            if isinstance(raw_seats, dict):
                for key, value in raw_seats.items():
                    try:
                        seat = int(key)
                    except (TypeError, ValueError):
                        continue
                    if (isinstance(value, str) and len(value) == 64 and seat in range(len(seats))
                            and seats[seat].get("kind") == "person" and seat not in freed_set):
                        seat_hashes[seat] = value
            record = GameRecord(id=game_id, game=game, runner=None, host_token="",
                                host_hash=host_hash if isinstance(host_hash, str) else None,
                                seat_hashes=seat_hashes, seat_tokens={},
                                seats=seats, open_minds=open_minds, counted=counted, budget=None,
                                cloud_requests=None, recorded=recorded, cheat=cheat)
        else:
            if runner_seats is None:
                budget = self._budget_for(seats, cloud_requests)
                runner_seats = self._resolve_models(seats, budget, saved=True)
            record = GameRecord(id=game_id, game=game, runner=None, host_token=_new_token(),
                                seat_tokens={i: _new_token() for i, seat in enumerate(seats)
                                             if seat.get("kind") == "person" and i not in freed_set},
                                seats=seats, open_minds=open_minds, counted=counted, budget=budget,
                                cloud_requests=cloud_requests, recorded=recorded, cheat=cheat)
        if isinstance(restored_watch, dict) and _is_hash(restored_watch.get("watch")):
            record.watch_hash = restored_watch["watch"]
            record.watch_minds = restored_watch.get("minds") is True and not any(
                s.get("kind") == "person" for s in seats)
        record.freed = freed_set
        record.hub.last_event_no = len(game.events)  # the events the game has are published
        record.runner = Runner(game, runner_seats, self.server.store, game_id,
                               publish=self._publish_hook(record), sleep=time.sleep)
        if paused:
            record.runner.pause(True)  # before start: the first turn must not reach a model
        record.runner.start()
        with self.server.lock:
            self.server.games_list().append(record)
        if restored_hashes is None:
            self._save_tokens(record)
            self.server.watch_vault.remove_watch(game_id)  # new links: an old watch link must not come back
        return record

    def _token_matches_entry(self, token: str, entry: dict, game_id: str = "") -> bool:
        """Constant-time check of a presented token against a vault entry's hashes."""
        given = hash_token(token)
        host = entry.get("host") if isinstance(entry, dict) else None
        if isinstance(host, str) and hmac.compare_digest(given, host):
            return True
        seats = entry.get("seats") if isinstance(entry, dict) else None
        if isinstance(seats, dict):
            for wanted in seats.values():
                if isinstance(wanted, str) and hmac.compare_digest(given, wanted):
                    return True
        vault = getattr(self.server, "watch_vault", None)
        watch_entry = vault.get(game_id) if vault is not None and hasattr(vault, "get") else None
        return self._watch_token_matches(token, watch_entry)

    def _watch_token_matches(self, token: str, watch_entry: dict | None) -> bool:
        return bool(watch_entry and _is_hash(watch_entry.get("watch"))
                    and hmac.compare_digest(hash_token(token), watch_entry["watch"]))

    def _restore_pending(self, game_id: str, *, require_token: bool = False) -> GameRecord | None:
        """Open a saved game again from its vault hashes, paused, keeping the old tokens.

        Lazy: only called when the game is not open. With `require_token` the request's
        token must match a hash first, so a wrong token gets the same 404 as today.
        Any damage (save, seat naming a model that is gone, bad entry) leaves the game
        closed and the entry in place, and never takes the server down."""
        if self.server.find(game_id) is not None:
            return self.server.find(game_id)
        entry = self.server.token_vault.get(game_id)
        if not entry or not isinstance(entry.get("host"), str):
            return None
        if require_token:
            token = self._token()
            if token is None or not self._token_matches_entry(token, entry, game_id):
                return None
        with self.server.lock:
            if self.server.find(game_id) is not None:
                return self.server.find(game_id)
            try:
                game, meta = self.server.store.load(game_id)
            except SaveError as exc:
                if getattr(exc, "code", None) == "unknown_game":
                    try:
                        self.server.token_vault.remove_game(game_id)
                    except Exception:
                        pass
                self.server.log_lines.append("restore failed")
                return None
            except Exception:
                self.server.log_lines.append("restore failed")
                return None
            try:
                seats = meta.get("seats", [])
                self._need(len(seats) == len(game.state.players), "the save's seats do not fit the game")
                known_models = self._models_of(seats)
                seats = [self._seat_spec(raw, known_models, i) for i, raw in enumerate(seats)]
                _rename_players(game, self._hide_who_plays(seats))
                defer_cloud = any(s.get("kind") == "llm" and self._is_cloud(s.get("model_id")) for s in seats)
                watch_entry = self.server.watch_vault.get(game_id) if getattr(self.server, "watch_vault", None) else None
                record = self._register(game_id, game, seats, bool(meta.get("open_minds", False)),
                                        counted=bool(meta.get("counted", True)), paused=True,
                                        recorded=bool(meta.get("recorded", False)),
                                        cheat=bool(meta.get("cheat", False)),
                                        freed=self._freed_seats(meta, len(seats)),
                                        restored_hashes=entry, defer_cloud=defer_cloud,
                                        restored_watch=watch_entry)
                self._room_info(record, meta)
            except Exception:
                self.server.log_lines.append("restore failed")
                return None
        self._record_if_over(record)
        return record

    # -- /api/games/ID: view, live, report, export ------------------------------------------

    def _get_game(self, tail: list[str], query: str) -> None:
        self._need(len(tail) >= 1 and _ID_RE.fullmatch(tail[0]), "no such call")
        record = self.server.find(tail[0])
        if record is None:
            record = self._restore_pending(tail[0], require_token=True)
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        what = tail[1] if len(tail) > 1 else ""
        if len(tail) == 1:
            self._game_view(record)
        elif len(tail) == 2 and what == "live":
            caller = self._caller_of(record)
            if caller.role == "none":
                self._fail(403, "no_access", "the stream needs a seat, host or watch token of this game")
                return
            self._stream(record, caller, query)
        elif len(tail) == 2 and what == "thoughts":
            caller = self._caller_of(record)
            if caller.role == "none":
                self._fail(403, "no_access", "a seat, host or watch token is needed")
                return
            if not self._minds_open_for(record, caller):
                self._fail(403, "no_access", "thoughts need open minds")
                return
            after: int | None = None
            if query:
                params = urllib.parse.parse_qs(query, keep_blank_values=True)
                if "after" in params:
                    try:
                        after = int(params["after"][0])
                    except ValueError:
                        self._fail(400, "bad_query", "after must be a whole number")
                        return
                    if after < 0:
                        self._fail(400, "bad_query", "after must be a whole number")
                        return
            thoughts = list(record.runner.thoughts)  # a copy: the runner goes on while it is sent
            self._json(200, {"thoughts": thoughts[after or 0:]})  # by place: several may belong to one event
        elif len(tail) == 2 and what == "interviews":
            caller = self._caller_of(record)
            if caller.role == "none":
                self._fail(403, "no_access", "a seat, host or watch token is needed")
                return
            if not record.over():
                self._fail(409, "not_over", "the game is not over yet")
                return
            saved = self._interviews_meta(record)
            items = []
            if saved is not None:
                for item in saved.get("items", []):
                    if isinstance(item, dict) and isinstance(item.get("seat"), int) \
                            and not isinstance(item.get("seat"), bool):
                        items.append({"seat": item["seat"],
                                      "text": item.get("text") if isinstance(item.get("text"), str) else "",
                                      "reason": item.get("reason") if isinstance(item.get("reason"), str) else None})
            items.sort(key=lambda item: item["seat"])
            finished = saved is not None and saved.get("state") == "done"
            # "running" only while somebody is asking or about to: a page waits for as long as it reads that
            coming = record.interview_busy or not (record.interview_checked or record.ended_before)
            state = "running" if coming and not finished else "done"
            self._json(200, {"state": state, "items": items})
        elif len(tail) == 2 and what in ("report", "export"):
            caller = self._caller_of(record)
            if what == "report":
                # the report carries every secret: while minds are closed, nobody, not even
                # the host (who may be a player), may take it out
                if not record.minds_open():
                    self._fail(403, "no_access", "report needs open minds")
                    return
                if caller.role != "host":
                    self._fail(403, "no_access", "only the host may do this")
                    return
                self._report(record)
            elif self._admin_ok() or (record.over()
                                      and caller.role in ("host", "seat")):
                # the export contains the dice key: the admin only while the game runs (the host
                # may be a player); once it is over, every seat too
                self._export(record)
            else:
                self._fail(403, "no_access", "export needs the admin, or a game that is over")
        else:
            self._fail(404, "not_found", "no such call")

    def _caller_of(self, record: GameRecord) -> _Caller:
        """The caller, checked to belong to this game."""
        caller = self._caller()
        if caller.record is not None and caller.record.id != record.id:
            return _Caller()
        return caller

    def _minds_open_for(self, record: GameRecord, caller: _Caller) -> bool:
        """Minds open for this caller: a watcher stays closed while the game runs, even
        in an open-minds game, unless the host asked for minds on a no-person game;
        once the game is over, everybody at the table sees everything."""
        if caller.role == "watch":
            return record.over() or (record.watch_minds and not record.has_person())
        return record.minds_open()

    def _game_view(self, record: GameRecord) -> None:
        """The view for the caller's token; always through views.py, and only of what is saved already."""
        caller = self._caller_of(record)
        read = record.runner.read
        if caller.role == "seat":
            if record.minds_open():
                shown = views.spectator  # people see everything once minds are open
            else:
                def shown(game: Any) -> dict:
                    return views.view(game, caller.seat)
            def numbered(game: Any) -> dict:
                view = shown(game)
                return {**view, "number": len(view["events"])}  # goes back with the next action, and as `after`

            self._json(200, read(lambda game: self._decorate(record, caller, numbered(game), game)))
        elif caller.role == "host":
            if record.minds_open():
                base = views.spectator
            else:
                # a watching host sees the public game only while minds are closed
                base = lambda game: views.view(game, len(game.state.players))
            self._json(200, read(lambda game: self._decorate(record, caller, base(game), game)))
        elif caller.role == "watch":
            if self._minds_open_for(record, caller):
                base = views.spectator
            else:
                # a watcher sees the public game only: the outsider sentinel of views.py,
                # which also hides every army number under fog of war
                base = lambda game: views.view(game, len(game.state.players))
            self._json(200, read(lambda game: self._decorate(record, caller, base(game), game)))
        else:
            self._fail(403, "no_access", "a seat, host or watch token is needed")

    def _decorate(self, record: GameRecord, caller: _Caller, view: dict, game: Any) -> dict:
        """The view plus what the front end needs about the caller: you, seats, status, room."""
        if caller.role == "seat":
            seat = caller.seat
            you: dict[str, Any] = {
                "seat": seat,
                "role": "seat",
                "allowed": list(game.allowed(seat)) if callable(getattr(game, "allowed", None)) else [],
                "waiting": [entry for entry in (game.awaiting() if callable(getattr(game, "awaiting", None)) else [])
                            if isinstance(entry, dict) and entry.get("seat") == seat],
                "minds_open": record.minds_open(),
                "facts": views.facts(game, seat),
            }
        elif caller.role == "watch":
            you = {"seat": None, "role": "watch", "allowed": [], "waiting": [],
                   "minds_open": self._minds_open_for(record, caller), "facts": None}
        else:
            you = {"seat": None, "role": "host", "allowed": [], "waiting": [],
                   "minds_open": record.minds_open(), "facts": None}
        show_models = self._minds_open_for(record, caller)  # model names only when minds are open for this caller
        seats_info: list[dict[str, Any]] = []
        for index, spec in enumerate(record.seats):
            info: dict[str, Any] = {"seat": index, "name": str(spec.get("name", "")),
                                    "kind": spec.get("kind"), "model": None,
                                    "personality": None, "effort": None}
            if show_models:  # a personality is a secret too: it tells how a player will act
                info.update(personality=spec.get("personality"), effort=spec.get("effort"))
                if spec.get("kind") == "llm":
                    info["model"] = self._model_name(spec.get("model_id"))
                elif spec.get("kind") == "bot":
                    info["bot"] = spec.get("bot")
            seats_info.append(info)
        out = {**view, "you": you, "seats": seats_info,
               "status": self._filter_status(record.status(), caller.role == "host")}
        if caller.role == "host":
            out["room"] = record.room  # the host shares the code; seat views never carry it
            if any(s.get("kind") == "llm" and self._is_cloud(s.get("model_id")) for s in record.seats):
                budget = record.budget
                out["cloud"] = {"limit": budget.limit if budget else None, "used": budget.used if budget else 0}
        return out

    def _model_name(self, model_id: Any) -> str | None:
        """The display name of a model in the book, for the seats list; None when unknown."""
        if not isinstance(model_id, str):
            return None
        for entry in self.server.book.list():
            if entry.get("id") == model_id:
                return str(entry.get("name") or entry.get("model") or "") or None
        return None

    def _report(self, record: GameRecord) -> None:
        thoughts = record.runner.thoughts
        models = {i: str(seat.get("model_id") or seat.get("bot") or seat.get("name") or "")
                  for i, seat in enumerate(record.seats)}
        page = record.runner.read(lambda game: report_html(game, thoughts, models))
        self._bytes(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def _export(self, record: GameRecord) -> None:
        data = self.server.store.export(record.id)
        self._bytes(200, data, "application/octet-stream",
                    {"Content-Disposition": f'attachment; filename="pactbreaker-{record.id}.export"'})

    def _post_import(self, tail: list[str], query: str) -> None:
        """POST /api/import (admin): store the save and answer its id; never counted, never run."""
        raw = self._read_body()
        if raw is None:
            return
        try:
            game_id = self.server.store.import_(raw)
        except SaveError as exc:
            self._fail(400, "bad_save", str(exc))  # the store's own words: safe to say
            return
        except Exception:
            self._fail(400, "bad_save", "the save could not be read")  # never a crash, never a traceback
            return
        self._json(201, {"id": game_id})

    # -- /api/games/ID/act and the host calls ------------------------------------------------

    def _post_game(self, tail: list[str], query: str) -> None:
        if len(tail) != 2 or not _ID_RE.fullmatch(tail[0]):
            self._fail(404, "not_found", "no such call")
            return
        record = self.server.find(tail[0])
        if record is None:
            record = self._restore_pending(tail[0], require_token=True)
        if record is None:
            self._fail(404, "no_game", "no such game")
            return
        what = tail[1]
        caller = self._caller_of(record)
        if caller.role == "watch":
            self._fail(403, "no_access", "a watcher can only look, not change the game")
            return
        if what == "watch":
            if caller.role != "host":
                self._fail(403, "no_access", "only the host may do this")
                return
            self._host_watch(record)
        elif what == "act":
            if caller.role != "seat":
                self._fail(403, "no_access", "a seat token is needed")
                return
            self._act(record, caller)
        elif what in ("pause", "resume", "stop", "continue", "fork", "replace"):
            if caller.role != "host":
                self._fail(403, "no_access", "only the host may do this")
                return
            getattr(self, f"_host_{what}")(record)
        elif what == "free":
            if caller.role != "host":
                self._fail(403, "no_access", "only the host may do this")
                return
            self._host_free(record)
        elif what == "cheat":
            if caller.role not in ("seat", "host"):
                self._fail(403, "no_access", "a seat or host token is needed")
                return
            self._cheat(record)
        elif what == "speech":
            self._game_speech(record, caller)
        else:
            self._fail(404, "not_found", "no such call")

    def _act(self, record: GameRecord, caller: _Caller) -> None:
        """A person's action: the seat comes from the token, never from the body."""
        body = self._read_json()
        if body is None:
            return
        action = body.get("action")
        self._need(isinstance(action, dict), "action must be an object")
        number = self._int(body, "number", minimum=0)
        if record.minds_open():  # the view had every event; the runner counts what this seat may see
            seen = record.game.events
            number = len(views.events_for(seen[:number], caller.seat)) if number <= len(seen) else -1
        events = record.runner.submit(caller.seat, action, number)  # stale number -> RuleError -> 409
        if not record.minds_open():
            before = len(views.events_for(record.game.events[:events[0]["no"] - 1], caller.seat)) if events else 0
            events = [{**e, "no": before + n} for n, e in enumerate(views.events_for(events, caller.seat), 1)]
        self._json(200, {"events": list(events or [])})

    def _host_pause(self, record: GameRecord) -> None:
        record.runner.pause(True)
        record.hub.publish("status", record.status())  # everybody at the table hears it, not only the host
        self._json(200, {"status": record.status()})

    def _needs_budget(self, record: GameRecord) -> bool:
        """A cloud seat with no Budget (restored games carry none) or a used up one: the host must give a new limit."""
        return (record.budget is None or record.budget.used >= record.budget.limit) and any(
            s.get("kind") == "llm" and self._is_cloud(s.get("model_id")) for s in record.seats)

    @staticmethod
    def _new_limit(record: GameRecord, more: int) -> None:
        """`more` paid requests from now on; what was used stays counted."""
        if record.budget is None:
            record.budget = Budget(more)
        else:
            record.budget.allow(more)

    def _rebuild_runner(self, record: GameRecord) -> None:
        """A new runner on the last saved state, with the record's current Budget. Call with `switch` held."""
        record.stopped = True
        record.runner.stop()  # the old one may still sit in a save; loading waits for that save
        game, _meta = self.server.store.load(record.id)
        _keep_shown_names(record, game)
        runner_seats = self._resolve_models(record.seats, record.budget)
        new_runner = Runner(game, runner_seats, self.server.store, record.id,
                            publish=self._publish_hook(record), sleep=time.sleep)
        record.game, record.runner = game, new_runner
        record.hub.catch_up(game.events)
        new_runner.start()
        record.stopped = False
        self._record_if_over(record)

    def _host_resume(self, record: GameRecord) -> None:
        if self._refuse_without_model(record, rebuild=self._needs_budget(record)):
            return
        if not self._needs_budget(record):
            record.runner.pause(False)
            record.hub.publish("status", record.status())
            self._json(200, {"status": record.status()})
            return
        cloud_requests = self._opt_cloud_requests()
        if cloud_requests is self._BAD_BODY:
            return
        if cloud_requests is None:
            self._fail(400, "bad_request", "a cloud model needs cloud_requests in the body")
            return
        with record.switch:
            self._new_limit(record, cloud_requests)
            record.cloud_requests = cloud_requests
            self._rebuild_runner(record)
        self._json(200, {"status": record.status()})

    def _host_stop(self, record: GameRecord) -> None:
        with record.switch:
            record.stopped = True
            record.runner.stop()
            self._json(200, {"status": record.status()})

    def _host_continue(self, record: GameRecord) -> None:
        """Go on: after a pause at once, after a stop or an error with a new runner on the last saved state.

        Two presses at once start one runner, because `switch` lets one of them in at a time. If loading fails
        the game stays stopped and can be continued later. The game keeps its one Budget, unless a new
        `cloud_requests` in the body gives it a fresh one (a restored cloud game has none)."""
        cloud_requests = self._opt_cloud_requests()
        if cloud_requests is self._BAD_BODY:
            return
        with record.switch:
            rebuild = record.stopped or record.status()["state"] == "error" or self._needs_budget(record)
            if self._refuse_without_model(record, rebuild):
                return
            if not rebuild:
                record.runner.pause(False)
                self._json(200, {"status": record.status()})
                return
            if self._needs_budget(record) and cloud_requests is None:
                self._fail(400, "bad_request", "a cloud model needs cloud_requests in the body")
                return
            if cloud_requests is not None and self._needs_budget(record):
                self._new_limit(record, cloud_requests)
                record.cloud_requests = cloud_requests
            self._rebuild_runner(record)
            self._json(200, {"status": record.status()})

    def _host_fork(self, record: GameRecord) -> None:
        """A copy from an older point with new dice: a separate game, not counted, starts paused.

        The cloud budget comes only from this body, never from the save. The copy holds every secret of
        the game, so with people at the table it has to wait until those are open anyway. And the host gets
        the key of one person's seat only, the one shown with "seat_token" (or the only one there is):
        the other people take their seats with the new room code."""
        body = self._read_json()
        if body is None:
            return
        event_no = self._int(body, "event_no", minimum=0)
        own_token = self._opt_str(body, "seat_token", maximum=200)
        people = [i for i, seat in enumerate(record.seats) if seat.get("kind") == "person"]
        if people and not record.minds_open():
            self._fail(409, "still_secret", "people are playing this game: a copy would show their secrets. "
                                            "It is possible when the game is over")
            return
        keep = record.seat_shown(own_token) if own_token else None
        if keep is None and len(people) == 1:
            keep = people[0]
        free = sorted(set(people) - {keep})
        cloud_requests = body.get("cloud_requests")
        if cloud_requests is not None:
            self._need(isinstance(cloud_requests, int) and not isinstance(cloud_requests, bool)
                       and cloud_requests >= 1, "cloud_requests must be an integer >= 1")
        # Budget and models first: a refused fork must store nothing.
        seats = [dict(seat) for seat in record.seats]
        budget = self._budget_for(seats, cloud_requests)
        runner_seats = self._resolve_models(seats, budget, saved=True)  # a removed model: the copy waits for /replace
        new_id = self.server.store.fork(record.id, event_no)
        game, meta = self.server.store.load(new_id)
        _keep_shown_names(record, game)
        new_record = self._register(new_id, game, seats, bool(meta.get("open_minds", False)), counted=False,
                                    paused=True, cloud_requests=cloud_requests,
                                    runner_seats=runner_seats, budget=budget,
                                    freed=set(free))
        # the old code belongs to the game this was copied from
        meta = {**meta, "room": self._unused_room_code()}
        try:
            self.server.store.set_meta(new_id, room=meta["room"], free_seats=free)
        except SaveError:
            self.server.log_lines.append("fork room failed")
        self._room_info(new_record, meta)
        self._json(201, self._tokens(new_record))

    def _host_replace(self, record: GameRecord) -> None:
        """Another LLM or bot takes a seat; the spec is validated like a seat at creation; not counted."""
        body = self._read_json()
        if body is None:
            return
        seat = self._int(body, "seat", minimum=0, maximum=len(record.seats) - 1)
        known_models = {m["id"] for m in self.server.book.list()}
        spec = self._seat_spec(body.get("spec"), known_models, seat)
        self._need(spec["kind"] != "person", "only an LLM or a bot can take over a seat")
        resolved = self._resolve_models([spec], record.budget)[0]  # the game's one Budget
        # Check and resolve everything first, persist second, change memory last. set_meta is the only
        # persist here and it gates every memory change below: if it fails (SaveError) the request ends
        # and the runner, record.seats and the store all still hold the old seat, in agreement. Only
        # once it is saved do the runner's seat and record.seats change, and they change together.
        with record.switch:
            self._replace_locked(record, seat, spec, resolved)

    def _replace_locked(self, record: GameRecord, seat: int, spec: dict, resolved: dict) -> None:
        new_seats = list(record.seats)
        new_seats[seat] = dict(spec, name=str(spec.get("name") or record.seats[seat].get("name", "")))
        self._hide_who_plays(new_seats)  # like at creation: the name must not tell who plays
        self.server.store.set_meta(record.id, seats=new_seats, counted=False)  # survives a restart
        # The old person's token and streams end first: without people left the seats' secrets become open.
        with record.lock:
            record.seat_tokens = {s: t for s, t in record.seat_tokens.items() if s != seat}
            record.seat_hashes = {s: h for s, h in record.seat_hashes.items() if s != seat}
        record.hub.close_seat(seat)
        record.runner.replace(seat, resolved)  # the runner's seat ...
        record.seats = new_seats               # ... and record.seats change together, after the save
        record.counted = False
        self._save_tokens(record)
        self._json(200, {"status": record.status(), "counted": False})

    def _host_free(self, record: GameRecord) -> None:
        """Give a seat away: its old token stops working, its streams end, and the seat is free
        in the room again. The freed list is saved, so the seat stays free after a restart."""
        body = self._read_json()
        if body is None:
            return
        seat = self._int(body, "seat", minimum=0, maximum=len(record.seats) - 1)
        with record.lock:  # check and give in one step: two joins at once leave the seat with one person
            if record.seats[seat].get("kind") != "person":
                problem = (400, "bad_seat", "only a person seat can be freed")
            elif not record.has_seat_token(seat):
                problem = (409, "already_free", "this seat is already free")
            else:
                problem = None
            if problem is None:
                record.seat_tokens = {s: t for s, t in record.seat_tokens.items() if s != seat}
                record.seat_hashes = {s: h for s, h in record.seat_hashes.items() if s != seat}
                record.freed.add(seat)
                freed_left = sorted(record.freed)
        if problem is not None:
            self._fail(*problem)
            return
        record.hub.close_seat(seat)
        try:
            self.server.store.set_meta(record.id, free_seats=freed_left)
        except SaveError:
            self.server.log_lines.append("free seat meta failed")  # the seat is free in memory anyway
        self._save_tokens(record)
        self._json(200, {"ok": True, "seat": seat})

    def _watch_body(self) -> dict | None:
        """The optional body of a watch call: {} when there is no body at all."""
        length = self.headers.get("Content-Length")
        if not length:
            return {}
        try:
            if int(length) == 0:
                return {}
        except ValueError:
            pass  # a broken length is left to _read_json for a clean error
        return self._read_json()

    def _host_watch(self, record: GameRecord) -> None:
        """POST /api/games/ID/watch (host): make the one live watch link, or end it.

        `{"off": true}` ends the link and closes its streams. Otherwise a new token
        replaces the old one (and closes its streams); `{"minds": true}` only takes
        effect when no person plays, and then the watcher sees minds as the table does.
        Only the SHA-256 hash is kept, in the watch token vault."""
        body = self._watch_body()
        if body is None:
            return
        off = body.get("off", False)
        minds = body.get("minds", False)
        self._need(isinstance(off, bool) and isinstance(minds, bool),
                   "off and minds must be bools")
        if off:
            with record.lock:
                record.watch_hash = None
                record.watch_minds = False
            record.hub.close_watch()
            self._save_watch(record)
            self._json(200, {"off": True})
            return
        token = _new_token()
        with record.lock:
            record.watch_hash = hash_token(token)
            record.watch_minds = minds and not record.has_person()
        record.hub.close_watch()
        self._save_watch(record)
        self._json(200, {"watch_token": token})

    def _cheat(self, record: GameRecord) -> None:
        """Open all thoughts for all people, mark the game not counted, tell everyone."""
        self.server.store.set_meta(record.id, cheat=True, counted=False)  # written the moment it changes
        record.cheat = True
        record.counted = False
        record.hub.publish("status", dict(record.status(), message=_CHEAT_NOTE))
        self._json(200, {"ok": True, "counted": False})

    # -- rooms: the join page -----------------------------------------------------------------

    def _room_lookup(self, code: str) -> dict | None:
        """The room with this code, compared in constant time over all codes; None when wrong."""
        with self.server.rooms_lock:
            items = list(self.server.rooms.items())
        found = None
        for known, entry in items:
            if hmac.compare_digest(code, known):
                found = entry  # keep looking: the time depends on the number of rooms, not on position
        return found

    def _room_wrong(self) -> None:
        """A wrong code: counted for the whole server; at most 20 a minute, then 429. The right
        code never touches this limit, so its holder is never locked out."""
        now = time.monotonic()
        with self.server.rooms_lock:
            fails = self.server._room_fails
            while fails and now - fails[0] > _ROOM_FAIL_WINDOW:
                fails.popleft()
            if len(fails) >= _ROOM_FAILS:
                too_many = True
            else:
                fails.append(now)
                too_many = False
        if too_many:
            self._fail(429, "too_many_rooms", "too many wrong room codes: wait a minute")
        else:
            self._fail(404, "not_found", "no such room")

    def _meta_of(self, game_id: Any) -> dict | None:
        """The meta of a save that is not open, or None."""
        for entry in self.server.store.list():
            if entry.get("id") == game_id:
                return entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        return None

    def _get_room(self, tail: list[str], query: str) -> None:
        """GET /api/rooms/CODE: the game behind the code, its title and the seats still free."""
        entry = self._room_lookup(tail[0])
        if entry is None:
            self._room_wrong()
            return
        game_id = entry.get("game")
        record = self.server.find(game_id) if isinstance(game_id, str) else None
        if record is None and isinstance(game_id, str):
            record = self._restore_pending(game_id)  # the room code is the credential here
        if record is not None:
            seats, taken, title = record.seats, record.seat_ids(), record.title or entry.get("title", "")
        else:
            meta = self._meta_of(game_id)
            if meta is None or not isinstance(meta.get("seats"), list):
                self._fail(404, "not_found", "no such room")  # registered, but the save is gone
                return
            seats = meta["seats"]
            vault_entry = self.server.token_vault.get(game_id) if isinstance(game_id, str) else None
            taken = {int(k) for k in (vault_entry or {}).get("seats", {}) if str(k).isdigit()}
            title = str(meta.get("title") or entry.get("title", ""))
        free = [{"seat": i, "name": str(s.get("name", ""))} for i, s in enumerate(seats)
                if isinstance(s, dict) and s.get("kind") == "person" and i not in taken]
        self._json(200, {"game": game_id, "title": title, "free": free})

    def _post_room_join(self, tail: list[str], query: str) -> None:
        """POST /api/rooms/CODE/join {seat, name}: the seat is given away once, to one person."""
        entry = self._room_lookup(tail[0])
        if entry is None:
            self._room_wrong()
            return
        game_id = entry.get("game")
        record = self.server.find(game_id) if isinstance(game_id, str) else None
        if record is None and isinstance(game_id, str):
            record = self._restore_pending(game_id)
        if record is None:
            self._fail(409, "game_closed", "the game is not open: the host has to open it first")
            return
        body = self._read_json()
        if body is None:
            return
        seat = self._int(body, "seat", minimum=0, maximum=len(record.seats) - 1)
        name = " ".join(self._str(body, "name", maximum=40).split())
        self._need(name != "", "please give a name")
        with record.lock:  # check and give in one step: two joins at once leave the seat with one person
            if record.seats[seat].get("kind") != "person":
                problem = (400, "bad_seat", "only a person seat can be joined")
            elif record.has_seat_token(seat):
                problem = (409, "seat_taken", "this seat is taken")
            else:
                problem = None
            if problem is None:
                token = _new_token()
                record.seat_tokens = {**record.seat_tokens, seat: token}
                record.seat_hashes = {**record.seat_hashes, seat: hash_token(token)}
                record.freed.discard(seat)
                # shown in "seats"; the name inside the game stays the one from the start, LLMs were told that one
                record.seats = [{**s, "name": name} if i == seat else s for i, s in enumerate(record.seats)]
                seats = record.seats
                freed_left = sorted(record.freed)
        if problem is not None:
            self._fail(*problem)
            return
        record.runner.new_person(seat)
        try:
            self.server.store.set_meta(game_id, free_seats=freed_left, seats=seats)
        except SaveError:
            self.server.log_lines.append("join free meta failed")  # the seat is joined in memory anyway
        self._save_tokens(record)
        self._json(200, {"game": game_id, "seat": seat, "token": token})

    # -- odds and world preview --------------------------------------------------------------

    def _post_odds(self, tail: list[str], query: str) -> None:
        """POST /api/odds {attackers, defenders, max_loss?}: pure mathematics, no token."""
        body = self._read_json()
        if body is None:
            return
        attackers = self._int(body, "attackers", minimum=0)
        defenders = self._int(body, "defenders", minimum=0)
        max_loss = body.get("max_loss")
        self._need(max_loss is None or (isinstance(max_loss, int) and not isinstance(max_loss, bool)
                                        and max_loss >= 0), "max_loss must be a whole number >= 0 or null")
        self._json(200, {"chance": capture_chance(attackers, defenders, max_loss),
                         **dict(zip(("lose_attackers", "lose_defenders"),
                                    expected_losses(attackers, defenders, max_loss)))})

    def _own_map(self, body: dict) -> dict | None:
        """The drawn map in a create or preview body, checked, or None for a world code."""
        map_data = body.get("map")
        if map_data is None:
            return None
        self._need(isinstance(map_data, dict), "map must be an object")
        problems = check_map(map_data)
        self._need(not problems, "the map has problems: " + "; ".join(problems))
        return map_data

    def _post_world(self, tail: list[str], query: str) -> None:
        """POST /api/world (admin): {settings, world_code? or map} -> the world for the preview."""
        body = self._read_json()
        if body is None:
            return
        raw_settings = body.get("settings")
        self._need(isinstance(raw_settings, dict), "settings must be an object")
        settings = Settings.from_dict(raw_settings)  # unknown keys raise RuleError -> 400
        problems = check_settings(settings)
        self._need(not problems, "the settings have problems: " + "; ".join(str(p) for p in problems))
        map_data = self._own_map(body)
        if map_data is not None:
            world = world_from_map(map_data)
        else:
            world_code = self._opt_str(body, "world_code", maximum=2000)
            world = generate_world(settings, world_code)
        self._json(200, {"world": world.to_dict(), "code": world.code})

    # -- the event stream --------------------------------------------------------------------

    def _allowed(self, rec: dict, record: GameRecord, caller: _Caller) -> bool:
        """May this caller see this record? Status is public; everything else is gated."""
        kind = rec["kind"]
        data = rec["data"]
        if kind == "status":
            return True
        if kind == "event":
            if caller.role == "none":
                return False  # the stream needs a seat, host or watch token of this game
            if self._minds_open_for(record, caller):
                return True  # people seats, the host and (open) watchers see everything once minds are open
            if caller.role == "seat":
                return bool(views.events_for([data], caller.seat))
            return data.get("visible_to") is None  # host or watcher with minds closed: the public game
        if kind in ("text", "thinking", "diary"):
            if caller.role == "none" or not self._minds_open_for(record, caller):
                return False
            if caller.role == "seat":
                spec = record.seats[caller.seat] if 0 <= caller.seat < len(record.seats) else {}
                return spec.get("kind") != "llm"  # LLM seats never see thoughts, whatever the setting
            return True
        return False

    def _stream(self, record: GameRecord, caller: _Caller, query: str) -> None:
        """Server-Sent Events: events, text and status this caller may see; never blocks the game.

        Replay comes from the game's own events, bounded by the newest published event number:
        an event appended but not published yet arrives live, nothing is missed or sent twice.

        While minds are closed the events are numbered for this caller alone (views.own_events), and `after` counts the
        same way. Once minds open the real numbers come; they are never smaller. Load the view again then."""
        after: int | None = None
        if query:
            params = urllib.parse.parse_qs(query, keep_blank_values=True)
            if "after" in params:
                try:
                    after = int(params["after"][0])
                except ValueError:
                    self._fail(400, "bad_query", "after must be a whole number")
                    return
                if after < 0:
                    self._fail(400, "bad_query", "after must be a whole number")
                    return
        hub = record.hub
        with hub.lock:  # connect, take the watermark and the buffer in one step
            conn = hub.add()
            conn.seat = caller.seat if caller.role == "seat" else None
            conn.watch = caller.role == "watch"
            if caller.role == "seat" and not record.has_seat_token(caller.seat):
                conn.dead = True  # replaced between the token check and here
            if caller.role == "watch" and not record.watch_hash:
                conn.dead = True  # the link ended between the token check and here
            watermark = hub.last_event_no
            backlog = list(hub.buffer)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            def send(rec: dict) -> None:
                payload = json.dumps(rec).encode("utf-8")
                self.wfile.write(b"data: " + payload + b"\n\n")
                self.wfile.flush()

            outsider = len(record.game.state.players)
            viewer = caller.seat if caller.role == "seat" else outsider
            counted = 0  # events this caller was allowed to see with minds closed

            def numbered(ev: dict) -> dict | None:
                """The event as this caller may see it, or None."""
                nonlocal counted
                own = views.events_for([ev], viewer)  # never the engine's own event: in the fog it holds hidden numbers
                counted += len(own)
                if not self._allowed({"kind": "event", "data": ev}, record, caller):
                    return None
                if self._minds_open_for(record, caller):
                    return views.events_for([ev], None)[0]
                return {**own[0], "no": counted} if own else None

            send({"kind": "status", "data": self._filter_status(record.status(), caller.role == "host")})
            for ev in record.game.events:  # the replay source: the game's own events
                if conn.dead:
                    return
                if not isinstance(ev, dict):
                    continue
                no = ev.get("no")
                if isinstance(no, bool) or not isinstance(no, int):
                    continue
                if no > watermark:
                    continue  # not published yet: it arrives live, never twice
                shown = numbered(ev)
                if shown is not None and (after is None or shown["no"] > after):
                    send({"kind": "event", "data": shown})
            for rec in backlog:  # text pieces only: events never enter the buffer
                if after is not None and rec["kind"] == "text" and rec["data"].get("no", after + 1) <= after:
                    continue  # the words of an event this reader has already
                if after is not None and rec["kind"] in ("thinking", "diary") and rec["data"].get("no", after) < after:
                    continue  # an old thought; one of the newest event may be unseen: better twice than never
                if not conn.dead and self._allowed(rec, record, caller):
                    send(rec)
            while not conn.dead:
                try:
                    rec = conn.queue.get(timeout=_HEARTBEAT)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")  # keep-alive: a dead reader is noticed here
                    self.wfile.flush()
                    continue
                if rec is None or conn.dead:
                    break
                if rec.get("kind") == "status":
                    # The state of now, not of when it was queued: an old "waiting" sent after a pause would undo it on the page
                    now = record.status()
                    if rec["data"].get("message") == _CHEAT_NOTE:
                        now = dict(now, message=_CHEAT_NOTE)
                    rec = {"kind": "status", "data": self._filter_status(now, caller.role == "host")}
                if rec.get("kind") == "event":
                    shown = numbered(rec["data"])
                    if shown is not None:
                        send({"kind": "event", "data": shown})
                elif self._allowed(rec, record, caller):
                    send(rec)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # the reader went away: drop it, the game does not notice
        finally:
            hub.remove(conn)

    # -- the scoreboard ------------------------------------------------------------------------

    def _setup_key(self, record: GameRecord, seat: int) -> str:
        return self.server.setup_of(record.seats[seat] if 0 <= seat < len(record.seats) else {})

    def _ranking(self, record: GameRecord) -> list[list[str]]:
        """The final ranking of a finished game as setup keys, best first (the game_over event)."""
        seats_rank = None
        for ev in reversed(record.game.events):
            data = ev.get("data") if isinstance(ev, dict) else None
            if (isinstance(ev, dict) and ev.get("type") == "game_over" and isinstance(data, dict)
                    and isinstance(data.get("ranking"), list)):
                seats_rank = data["ranking"]
                break
        if not seats_rank:
            return []
        return [[self._setup_key(record, seat)] for seat in seats_rank
                if isinstance(seat, int) and not isinstance(seat, bool)
                and 0 <= seat < len(record.seats)]

    def _record_if_over(self, record: GameRecord) -> None:
        """A counted game that is over goes on the scoreboard exactly once, also across a restart.

        The check and the mark happen under the record lock; a failure is logged, never silent.
        Interviews start here too, after the game is over and saved; they never touch the scoreboard."""
        if record.over():
            self.server.note_pace(record)
        try:
            with record.lock:
                if not record.recorded and record.counted and record.game.state.phase == Phase.OVER:
                    ranking = self._ranking(record)
                    if ranking:
                        # habits first: both books take the game at most once (the book keeps game ids,
                        # the scoreboard the recorded flag), so a retry after a fault cannot double-count
                        kept = self._record_habits(record)
                        self.server.scoreboard.record({"ranking": ranking, "counted": True,
                                                       "reason": f"game {record.id}", "id": record.id})
                        if kept:  # otherwise both are tried again later; neither counts a game twice
                            self.server.store.set_meta(record.id, recorded=True)
                            record.recorded = True
        except Exception as exc:
            self.server.log_lines.append(f"scoreboard record failed: {type(exc).__name__}")
        self._maybe_interviews(record)

    def _interviews_meta(self, record: GameRecord) -> dict | None:
        """The saved interviews of one game, or None when there are none yet."""
        try:
            value = self.server.store.meta(record.id).get("interviews")
        except Exception:
            return None
        return value if isinstance(value, dict) and isinstance(value.get("items"), list) else None

    def _set_interviews(self, record: GameRecord, value: dict) -> bool:
        try:
            self.server.store.set_meta(record.id, interviews=value)
            return True
        except Exception:
            self.server.log_lines.append("interview save failed")
            return False

    def _maybe_interviews(self, record: GameRecord) -> None:
        """Start the after-game interviews once, in a daemon thread, after the game is over.

        Only saved games with the setting on, and only the seats not asked yet: a game that
        is only opened again keeps the interviews it already has, and one interrupted before
        all were asked is finished on the next opening. Nothing waits for the thread."""
        try:
            with record.interview_lock:
                if record.interview_checked:
                    return
                if record.id in getattr(self.server, "tournament_records", {}):
                    record.interview_checked = True  # tournament games have no save to keep them in
                    return
                if not record.over():
                    return
                saved = self._interviews_meta(record)
                if saved is None and record.ended_before:
                    record.interview_checked = True  # an old game that is only looked at: no model is woken for it
                    return
                if getattr(record.game.state.settings, "interviews", True) is not True:
                    record.interview_checked = True
                    self._set_interviews(record, {"state": "done", "items": []})
                    return
                llm_seats = [i for i, spec in enumerate(record.seats) if spec.get("kind") == "llm"]
                if not llm_seats:
                    record.interview_checked = True
                    self._set_interviews(record, {"state": "done", "items": []})
                    return
                if any(self._is_cloud(record.seats[i].get("model_id")) for i in llm_seats) \
                        and record.budget is None:
                    return  # a cloud game restored without a budget: wait for resume/continue
                if saved is not None and saved.get("state") == "done":
                    record.interview_checked = True
                    return
                done = {item.get("seat") for item in (saved or {}).get("items", []) if isinstance(item, dict)
                        and isinstance(item.get("seat"), int) and not isinstance(item.get("seat"), bool)}
                missing = [i for i in llm_seats if i not in done]
                if not missing:
                    record.interview_checked = True
                    self._set_interviews(record, {"state": "done", "items": saved["items"]})
                    return
                record.interview_checked = True
                if saved is None:
                    self._set_interviews(record, {"state": "running", "items": []})
                record.interview_busy = True
                thread = threading.Thread(target=self._run_interviews, args=(record, missing),
                                          name=f"interviews-{record.id}", daemon=True)
                thread.start()
        except Exception as exc:
            self.server.log_lines.append(f"interviews start failed: {type(exc).__name__}")

    def _run_interviews(self, record: GameRecord, missing: list[int]) -> None:
        """Ask the missing AI seats once each and keep every answer in the save's meta."""
        try:
            try:
                snapshot = record.runner.read(lambda game: views.spectator(game))
            except Exception:
                snapshot = views.spectator(record.game)
            thoughts = list(record.runner.thoughts) if record.runner is not None else []
            diary: dict[int, list[str]] = {}
            for thought in thoughts:
                if not isinstance(thought, dict):
                    continue
                if thought.get("kind") == "replaced":
                    diary[thought["seat"]] = []
                elif thought.get("kind") == "diary" and not thought.get("unused") \
                        and isinstance(thought.get("seat"), int):
                    diary.setdefault(thought["seat"], []).append(str(thought.get("text") or ""))
            seats = [{"seat": i, "kind": "llm", "name": str(record.seats[i].get("name") or ""),
                      "view": snapshot, "notes": diary.get(i, []),
                      "model_id": record.seats[i].get("model_id")}
                     for i in missing]
            models: dict[Any, Any] = {}

            def ask(seat: dict, messages: list[dict], timeout: float = 120.0, effort: str = "low") -> Any:
                cloud = self._is_cloud(seat.get("model_id"))
                if cloud and (record.budget is None or record.budget.used >= record.budget.limit):
                    raise UsedUp("the request limit for this game is used up")
                key = (seat.get("model_id"), effort)
                if key not in models:
                    models[key] = self.server.book.open(seat["model_id"], effort=effort or None,
                                                         budget=record.budget if cloud else None)
                return models[key].ask(messages, timeout)

            def save(item: dict) -> None:
                current = self._interviews_meta(record)
                items = [entry for entry in (current or {}).get("items", []) if isinstance(entry, dict)]
                for index, entry in enumerate(items):
                    if entry.get("seat") == item.get("seat"):
                        items[index] = item
                        break
                else:
                    items.append(item)
                items.sort(key=lambda entry: entry.get("seat") if isinstance(entry.get("seat"), int) else 0)
                self._set_interviews(record, {"state": "running", "items": items})

            answers = _interview.run(seats, ask, save, record.interview_stop)
            if not record.interview_stop.is_set():
                # what was answered now comes from memory: a write that failed on the way loses nothing
                items = {item["seat"]: item for item in (self._interviews_meta(record) or {}).get("items", [])
                         if isinstance(item, dict) and isinstance(item.get("seat"), int)}
                items.update({item["seat"]: item for item in answers})
                self._set_interviews(record, {"state": "done", "items": [items[seat] for seat in sorted(items)]})
        except Exception as exc:
            self.server.log_lines.append(f"interviews failed: {type(exc).__name__}")
        finally:
            record.interview_busy = False

    def _get_scoreboard(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        self._json(200, {"rows": self.server.scoreboard.table()})

    def _get_habits(self, tail: list[str], query: str) -> None:
        """GET /api/habits: how each model and bot setup plays, with the counts behind every number.

        The same rights as the scoreboard; people never appear here, only model and bot setups.
        """
        self._need(not tail, "no such call")
        entries = []
        for row in self.server.habits_book.entries():
            said = describe_habits(row["counts"], games=row["games"])
            entries.append({"setup": row["setup"], "games": row["games"], **said})
        self._json(200, {"entries": entries})

    def _record_habits(self, record: GameRecord) -> bool:
        """Add one finished counted game to the HabitBook; a fault here never stops a game. False: not written."""
        try:
            state = record.game.state
            settings = state.settings
            seats = count_habits(record.game.events, record.seats,
                                world=getattr(state, "world", None),
                                attack_dice=getattr(settings, "attack_dice", 3),
                                defend_dice=getattr(settings, "defend_dice", 2),
                                 can_talk=settings.messages_per_turn > 0)
            entries = []
            for seat, spec in enumerate(record.seats):
                if not isinstance(spec, dict) or spec.get("kind") not in ("llm", "bot"):
                    continue  # never a name of a person
                if seat < len(seats):
                    entries.append({"setup": self._setup_key(record, seat), "counts": seats[seat]})
            return self.server.habits_book.add(record.id, entries)
        except Exception as exc:
            self.server.log_lines.append(f"habits record failed: {type(exc).__name__}")
            return False

    # -- /api/series (admin): tournaments ------------------------------------------------------

    def _get_series(self, tail: list[str], query: str) -> None:
        self._need(not tail, "no such call")
        self._json(200, {"series": self.server.tournaments.list()})

    def _post_series(self, tail: list[str], query: str) -> None:
        """POST /api/series (admin): {name, settings, entrants, worlds, compare_talk?, parallel?}."""
        self._need(not tail, "no such call")
        body = self._read_json()
        if body is None:
            return
        name = self._str(body, "name", maximum=100)
        raw_settings = body.get("settings")
        self._need(isinstance(raw_settings, dict), "settings must be an object")
        try:
            settings = Settings.from_dict(raw_settings)
        except RuleError as exc:
            self._fail(400, "bad_request", str(exc.message))
            return
        problems = check_settings(settings)
        self._need(not problems, "the settings have problems: " + "; ".join(str(p) for p in problems))
        raw_entrants = body.get("entrants")
        self._need(isinstance(raw_entrants, list) and raw_entrants, "entrants must be a non-empty list")
        entrants = [self._entrant_spec(raw, index) for index, raw in enumerate(raw_entrants)]
        self._need(len(entrants) >= settings.players,
                   f"there must be at least {settings.players} entrants, one for each seat")
        worlds = self._int(body, "worlds", minimum=1, maximum=50)
        compare_talk = self._opt_bool(body, "compare_talk")
        parallel = body.get("parallel", 1)
        self._need(isinstance(parallel, int) and not isinstance(parallel, bool) and 1 <= parallel <= 8,
                   "parallel must be a whole number between 1 and 8")
        try:
            series_id = self.server.tournaments.create(name, settings.to_dict(), entrants, worlds,
                                                       compare_talk=compare_talk, parallel=parallel)
        except ValueError as exc:
            self._fail(400, "bad_request", str(exc))  # a message written in words: safe to say
            return
        self._json(201, {"id": series_id})

    def _entrant_spec(self, raw: Any, index: int) -> dict:
        """One entrant, checked in words: a name plus a model or a bot, never both, never a cloud model."""
        self._need(isinstance(raw, dict), f"entrant {index} must be an object")
        name = self._str(raw, "name", maximum=100)
        model_id = raw.get("model_id")
        bot = raw.get("bot")
        self._need(model_id is None or bot is None, f"entrant {index}: an entrant is a model or a bot, not both")
        out: dict[str, Any] = {"name": name}
        if model_id is not None:
            self._need(isinstance(model_id, str) and model_id,
                       f"entrant {index}: model_id must be a non-empty string")
            known = {m["id"]: m for m in self.server.book.list()}
            self._need(model_id in known, f"entrant {index}: model_id must name a model in the book")
            self._need(not known[model_id].get("cloud"),
                       f"entrant {index}: cloud models cannot play in a tournament")
            out["model_id"] = model_id
            effort = raw.get("effort")
            self._need(effort is None or (isinstance(effort, str) and effort),
                       f"entrant {index}: effort must be a non-empty string or absent")
            if effort:
                out["effort"] = effort
        else:
            self._need(bot is not None, f"entrant {index}: an entrant needs a model_id or a bot")
            self._need(isinstance(bot, str) and bot in BOTS,
                       f"entrant {index}: bot must be one of {', '.join(sorted(BOTS))}")
            out["bot"] = bot
        personality = raw.get("personality")
        self._need(personality is None or (isinstance(personality, str) and personality),
                   f"entrant {index}: personality must be a non-empty string or absent")
        if personality:
            out["personality"] = personality
        return out

    def _get_series_one(self, tail: list[str], query: str) -> None:
        self._need(len(tail) == 1 and _ID_RE.fullmatch(tail[0]), "no such call")
        series_id = tail[0]
        try:
            entry = self.server.tournaments.get(series_id)
            state = self.server.tournaments.state(series_id)
            answer = {"id": series_id, "name": entry.meta.get("name", ""), "state": state,
                      "progress": self.server.tournaments.progress(series_id),
                      "summary": self.server.tournaments.summary(series_id),
                      "live": self._series_live(series_id, state == "running")}
        except KeyError:  # never there, or deleted in this moment
            self._fail(404, "no_series", "no such series")
            return
        self._json(200, answer)

    def _series_live(self, series_id: str, running: bool) -> list[dict]:
        """The games a running series is playing now: game id and host token, for watching."""
        if not running:
            return []
        out: list[dict] = []
        for game_id in self.server.tournaments.live(series_id):
            record = self.server.tournament_records.get(game_id)
            if record is not None:
                out.append({"game": game_id, "host_token": record.host_token})
        return out

    def _reap_series(self, series_id: str) -> None:
        """A series that is no longer running has no watchable games left."""
        with self.server.lock:
            mine = [g for g in self.server.tournament_records if g.startswith(series_id + "-")]
        for game_id in mine:
            record = self.server.tournament_records.get(game_id)
            if record is not None:
                self.server.unregister(record)

    def _series_stop(self, series_id: str) -> None:
        try:
            self.server.tournaments.stop(series_id)
            self._reap_series(series_id)
            state = self.server.tournaments.state(series_id)
        except KeyError:
            self._fail(404, "no_series", "no such series")
            return
        except ValueError as exc:
            self._fail(409, "bad_state", str(exc))
            return
        self._json(200, {"id": series_id, "state": state})

    def _series_continue(self, series_id: str) -> None:
        try:
            self.server.tournaments.continue_(series_id)
            state = self.server.tournaments.state(series_id)
        except KeyError:
            self._fail(404, "no_series", "no such series")
            return
        except ValueError as exc:
            self._fail(409, "bad_state", str(exc))
            return
        self._json(200, {"id": series_id, "state": state})

    def _series_delete(self, series_id: str) -> None:
        try:
            self.server.tournaments.delete(series_id)
        except KeyError:
            self._fail(404, "no_series", "no such series")
            return
        self._reap_series(series_id)
        self._json(200, {"ok": True})


class GameServer(http.server.ThreadingHTTPServer):
    """One server for all games: the store, the model book, the scoreboard and the live registry."""

    daemon_threads = True  # a stuck stream reader must never hold the server back
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], data_dir: str | os.PathLike[str],
                 allow_hosts: tuple[str, ...] | list[str] = (), store: Store | None = None,
                 web_dir: str | os.PathLike[str] | None = None):
        super().__init__(addr, Handler)
        self.data_dir = os.fspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.allow_hosts = {str(name).lower() for name in allow_hosts}
        self.admin_token = _admin_token(self.data_dir)  # created once, kept in admin-token (0600)
        self.store = store if store is not None else Store(os.path.join(self.data_dir, "games.db"))
        self.book = ModelBook(os.path.join(self.data_dir, "models.json"))
        self.speaker = Speaker(self.data_dir)
        self.map_book = MapBook(os.path.join(self.data_dir, "maps"))
        self.scoreboard = Scoreboard(os.path.join(self.data_dir, "scoreboard.json"))
        self.habits_book = HabitBook(os.path.join(self.data_dir, "habits.json"))
        self.tournaments = Tournaments(os.path.join(self.data_dir, "series"), self._tournament_runner,
                                       scoreboard=self.scoreboard, setup_of=self.setup_of)
        self.pace_book = PaceBook(os.path.join(self.data_dir, "pace.json"))
        self.tournament_records: dict[str, GameRecord] = {}  # the running games of the series, by id
        self.web_dir = os.fspath(web_dir) if web_dir is not None else None  # None: no static files
        self.lock = threading.RLock()
        self._games: list[GameRecord] = []
        self.log_lines: deque[str] = deque(maxlen=_LOG_MAX)  # method and status only
        # Rooms live in the saves' meta ("room", "title", "free_seats"): they are rebuilt here at
        # start, the way saved games are reopened, so a freed seat stays usable after a restart.
        self.rooms_lock = threading.Lock()
        self.rooms: dict[str, dict] = {}  # code -> {"game": id, "title": str}
        self._room_fails: deque[float] = deque()  # times of wrong room codes, for the limit
        # Token hashes only (0600, its own file, never a save): a restart restores
        # games lazily, at the first request with a valid token, from these hashes.
        self.token_vault = TokenVault(os.path.join(self.data_dir, "game-tokens.json"))
        self.watch_vault = _WatchVault(os.path.join(self.data_dir, "watch-tokens.json"))
        self._prune_token_vault()
        self._prune_watch_vault()
        self._load_rooms()

    def _prune_token_vault(self) -> None:
        """Drop token hashes whose save is gone; a damaged store leaves the vault alone."""
        try:
            ids = {entry.get("id") for entry in self.store.list() if isinstance(entry, dict)}
        except Exception:
            return
        try:
            self.token_vault.prune({i for i in ids if isinstance(i, str)})
        except Exception:
            pass

    def _prune_watch_vault(self) -> None:
        """Drop watch hashes whose save is gone, like the other token vault."""
        try:
            ids = {entry.get("id") for entry in self.store.list() if isinstance(entry, dict)}
        except Exception:
            return
        try:
            self.watch_vault.prune({i for i in ids if isinstance(i, str)})
        except Exception:
            pass

    def _load_rooms(self) -> None:
        """Every save with a room code is in the registry; a damaged store simply has no rooms."""
        try:
            entries = self.store.list()
        except Exception:
            entries = []
        with self.rooms_lock:
            for entry in entries:
                meta = entry.get("meta") if isinstance(entry, dict) else None
                code = meta.get("room") if isinstance(meta, dict) else None
                if isinstance(code, str) and code and code not in self.rooms:
                    self.rooms[code] = {"game": entry.get("id"),
                                        "title": str(meta.get("title") or "")}

    def games(self) -> list[GameRecord]:
        with self.lock:
            return list(self._games)

    def games_list(self) -> list[GameRecord]:
        """The live list; only call it while holding the lock."""
        return self._games

    def find(self, game_id: str) -> GameRecord | None:
        with self.lock:
            for record in self._games:
                if record.id == game_id:
                    return record
        return None

    def _effort(self, spec: dict) -> str:
        """The thinking level a seat plays with: its own, or the one its model is set to."""
        if spec.get("effort"):
            return str(spec["effort"])
        known = self.book.identity(spec.get("model_id"))
        return known[1] if known else ""

    def note_pace(self, record: GameRecord) -> None:
        """Keep how long the models of a finished game took per answer. A fault here never stops a game."""
        try:
            with self.lock:
                if record.pace_noted:
                    return
                record.pace_noted = True
            for spec, stats in zip(record.seats, list(getattr(record.runner, "stats", []))):
                if spec.get("kind") == "llm" and spec.get("model_id"):
                    self.pace_book.add(spec["model_id"], self._effort(spec), stats.get("questions"), stats.get("seconds"))
        except Exception as exc:
            self.log_lines.append(f"answer times not kept: {type(exc).__name__}")

    def with_pace(self, seats: list[dict]) -> tuple[list[dict], list[int]]:
        """The seats with the times measured in games in place of guesses, and which seats those are."""
        out, measured = [], []
        for number, seat in enumerate(seats):
            seconds = None
            if isinstance(seat.get("model_id"), str):
                seconds = self.pace_book.seconds(seat["model_id"], self._effort(seat))
            out.append(seat if seconds is None else {**seat, "seconds": seconds})
            if seconds is not None:
                measured.append(number)
        return out, measured

    def unregister(self, record: GameRecord) -> None:
        """Take a finished tournament game out of the live list; it is no longer watchable."""
        with self.lock:
            if record in self._games:
                self._games.remove(record)
        with self.lock:
            self.tournament_records.pop(record.id, None)

    # -- tournament games: watchable records, made by the series' make_runner -------------------

    def _tournament_seat(self, entrant: Any, index: int) -> dict:
        """One entrant as a seat spec, checked like a seat at creation; cloud models are refused."""
        if not isinstance(entrant, dict):
            raise ValueError(f"entrant {index} must be an object")
        name = entrant.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"entrant {index}: name must be a non-empty string")
        bot = entrant.get("bot")
        model_id = entrant.get("model_id")
        if bot is not None:
            if not isinstance(bot, str) or bot not in BOTS:
                raise ValueError(f"entrant {index}: bot must be one of {', '.join(sorted(BOTS))}")
            spec: dict[str, Any] = {"kind": "bot", "name": name.strip(), "bot": bot}
        elif isinstance(model_id, str) and model_id:
            entry = next((m for m in self.book.list() if m.get("id") == model_id), None)
            if entry is None:
                raise ValueError(f"entrant {index}: model_id must name a model in the book")
            if entry.get("cloud"):
                raise ValueError(f"entrant {index}: cloud models cannot play in a tournament")
            spec = {"kind": "llm", "name": name.strip(), "model_id": model_id}
            effort = entrant.get("effort")
            if isinstance(effort, str) and effort:
                spec["effort"] = effort
        else:
            raise ValueError(f"entrant {index}: an entrant needs a model_id or a bot")
        personality = entrant.get("personality")
        if isinstance(personality, str) and personality:
            spec["personality"] = personality
        return spec

    def setup_of(self, spec: dict) -> str:
        """One rating entry per setup, in games and in tournaments: the same model at another level or
        personality is a new key. A tournament entrant has no "kind"."""
        kind = spec.get("kind") or ("llm" if spec.get("model_id") else "bot" if spec.get("bot") else "person")
        if kind == "llm":
            known = self.book.identity(spec.get("model_id"))  # also of a model that was removed during the game
            model = known[0] if known else str(spec.get("model_id") or "")
            return setup_key(model, str(self._effort(spec) or ""), spec.get("personality"))
        if kind == "bot":
            return setup_key(f"bot:{spec.get('bot') or spec.get('name') or ''}", "", spec.get("personality"))
        return setup_key(str(spec.get("name") or ""), "person", spec.get("personality"))

    def _tournament_runner(self, spec: Any, settings: Any) -> Runner:
        """make_runner for the series: a watchable game record with minds open, or ValueError in words."""
        if not isinstance(spec, dict):
            raise ValueError("game spec must be an object")
        seed = spec.get("world_seed")
        if not isinstance(seed, int) or isinstance(seed, bool):
            raise ValueError("world_seed must be an integer")
        seats_raw = spec.get("seats")
        if not isinstance(seats_raw, list) or not seats_raw:
            raise ValueError("seats must be a non-empty list")
        seats = [self._tournament_seat(e, i) for i, e in enumerate(seats_raw)]
        if len(seats) != settings.players:
            raise ValueError(f"{settings.players} seats are needed, the schedule has {len(seats)}")
        game_id = spec.get("id")
        if not isinstance(game_id, str) or not _ID_RE.fullmatch(game_id) or game_id in self.tournament_records:
            raise ValueError("the game id is not usable")
        world = generate_world(settings, encode_world(settings, seed))
        game = Game.new(settings, world, SecretDice.fresh(), list(_PLAIN_NAMES[:len(seats)]))
        runner_seats: list[dict] = []
        for seat in seats:
            seat = dict(seat)
            if seat.get("kind") == "llm":  # resolved like a game's seats; the model never enters the record
                seat["model"] = self.book.open(seat["model_id"], effort=seat.get("effort") or None)
            runner_seats.append(seat)
        record = GameRecord(id=game_id, game=game, runner=None, host_token=_new_token(),
                            seat_tokens={}, seats=seats, open_minds=True)
        record.hub.last_event_no = len(game.events)  # the events the game has are published
        runner = Runner(game, runner_seats, None, None, publish=self._tournament_publish(record), sleep=time.sleep)
        record.runner = runner
        with self.lock:
            self.games_list().append(record)
        with self.lock:
            self.tournament_records[game_id] = record
        return runner

    def _tournament_publish(self, record: GameRecord):
        """The runner's publish: into the hub; a game that is over or errored leaves the live list."""
        def publish(kind: str, data: Any) -> None:
            record.hub.publish(kind, data)
            if kind == "status" and isinstance(data, dict) and data.get("state") in ("over", "error"):
                self.note_pace(record)
                self.unregister(record)
        return publish

    def handle_error(self, request: bytes, client_address: tuple) -> None:
        """A reader that vanished mid-stream is normal here: no traceback on the console."""

    def shutdown(self) -> None:
        """Stop interview threads cleanly, then shut the server down as usual."""
        for record in self.games():
            try:
                record.interview_stop.set()
            except Exception:
                pass
        super().shutdown()

    def stop_games(self) -> None:
        """Stop every runner and every interview thread: used when the server shuts down."""
        for record in self.games():
            try:
                record.interview_stop.set()
            except Exception:
                pass
            try:
                record.runner.stop()
            except Exception:
                pass
        try:
            self.tournaments.shutdown()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    """Command line: python -m pactbreaker.server --port 8140 --data DIR [--host 127.0.0.1]."""
    parser = argparse.ArgumentParser(prog="python -m pactbreaker.server",
                                     description="The Pactbreaker game server")
    parser.add_argument("--port", type=int, default=8140, help="port to listen on (default 8140)")
    parser.add_argument("--data", default="pactbreaker-data", help="directory for saves, models and scores")
    parser.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    parser.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                        help="extra Host name to accept (repeatable)")
    args = parser.parse_args(argv)
    if not (0 <= args.port <= 65535):
        parser.error("--port must be between 0 and 65535")
    server = GameServer((args.host, args.port), args.data, allow_hosts=args.allow_host,
                        web_dir=os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
    bound = server.server_address[1]
    host = args.host
    if host in ("0.0.0.0", "::", "*"):
        host = "127.0.0.1"  # a wildcard is not clickable: the page is on localhost
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    print(f"admin token: http://{host}:{bound}/#admin={server.admin_token}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop_games()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
