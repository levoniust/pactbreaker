"""Gate A5: a game survives being killed at any moment.

    tests/gate_crash.py [--kills 100] [--bots greedy,defender,opportunist,...] [--folder DIR] [--parallel N]

Starts `python -m pactbreaker.server` on a free port of 127.0.0.1 with its own data folder, creates a
long bot game (6 players, 60 territories) over HTTP with the admin token, kills the process hard
(SIGKILL, on Windows TerminateProcess) after a short random delay from 0.02 s, starts it again,
reopens the game, checks it through the API and resumes it. A kill only counts when the game was
still running in the last view before the kill and after reopening, so most kills land mid-write.
When a game is over it is checked (the last event is dice_revealed, the revealed key fits the
fingerprint promised in game_started, and every roll is what SecretDice(key, position) gives),
counted as finished, and the next game is created in the same data folder, until the wanted number of
counted kills is reached. Checks after every restart, all through the API: events numbered 1,2,3...
without gap or repetition; the events seen before the kill are an exact prefix of those after it; no
army appeared or vanished (the events added up against the board, and simulate.check_invariants over
the window after the kill); the hash chain loads (the reopen succeeds and the events stay consistent);
the dice fingerprint never changes and the rolls never repeat the stream from the start. Several games
run at once (--parallel, default 4); at the end: counted kills, kills that hit a finished game, the
number of games, the smallest and largest number of events at a kill, and how often the reopened game
had more events than the last view. The verdict is FAIL when fewer than the wanted kills counted; exit
code 0 or 1. Only ever kills processes it started itself, by their process id.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pactbreaker.bots import BOTS  # noqa: E402
from pactbreaker.dice import SecretDice  # noqa: E402
from pactbreaker.simulate import check_invariants  # noqa: E402

DEFAULT_KILLS = 100
DEFAULT_BOTS = "greedy,defender,opportunist,random,pacifist,faker"
DEFAULT_PARALLEL = 4
DEFAULT_PLAYERS = 6
KILL_DELAY_MIN = 0.02
KILL_DELAY_MAX = 0.30


def game_settings(round_limit: int = 30) -> dict:
    """A long game: 6 players, 60 territories, 9 regions, so kills land mid-play. A valid combination.

    `settings.check` accepts it: round_limit >= 1 needs no Final Plague, players*3 <= territories, and
    regions <= territories. The server builds the settings from these fields and generates the world.
    """
    return {"players": DEFAULT_PLAYERS, "territories": 60, "regions": 9,
            "win_mode": "round_limit", "round_limit": round_limit}


class CheckError(Exception):
    """One check of the crash tester failed; the message says what broke."""


# -- the checkers, pure functions over event lists and boards ----------------------


def check_numbers(events: list[dict]) -> None:
    """Events are numbered 1,2,3... without gap or repetition."""
    if not isinstance(events, list):
        raise CheckError(f"events must be a list, got {type(events).__name__}")
    for index, event in enumerate(events, start=1):
        if not isinstance(event, dict):
            raise CheckError(f"event {index} is not an object: {event!r}")
        number = event.get("no")
        if not isinstance(number, int) or isinstance(number, bool):
            raise CheckError(f"event {index} has a non-integer number: {number!r}")
        if number != index:
            raise CheckError(f"event {index} is numbered {number}: gap or repetition (expected {index})")


def check_prefix(before: list[dict], after: list[dict]) -> None:
    """The events seen before the kill are an exact prefix of those seen after it."""
    if len(after) < len(before):
        raise CheckError(f"events after the restart are shorter ({len(after)}) than before ({len(before)})")
    for index, (old, new) in enumerate(zip(before, after), start=1):
        if old != new:
            raise CheckError(f"event {index} changed across the kill: {old!r} != {new!r}")


def roll_groups(events: list[dict]) -> list[tuple[tuple[int, ...], tuple[int, ...], Any, int]]:
    """The rolls in order: (attack dice, defend dice, position, segment); the segment climbs at each `dice_changed`."""
    groups: list[tuple[tuple[int, ...], tuple[int, ...], Any, int]] = []
    segment = 0
    for event in events:
        kind = event.get("type")
        if kind == "dice_changed":
            segment += 1
            continue
        if kind != "roll":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            raise CheckError(f"malformed roll event: {event!r}")
        pos = data.get("position")
        groups.append((tuple(data.get("attack") or ()), tuple(data.get("defend") or ()),
                       pos if isinstance(pos, int) else None, segment))
    return groups


def check_dice(fingerprint_before: Any, fingerprint_after: Any, stream: list, fresh: list) -> None:
    """The dice go on: the key never changes, the position climbs, the rolls never restart.

    `stream` is every roll group seen so far, `fresh` the ones since the last kill. A `dice_changed`
    (a store.fork copy) legitimately re-dices, so the fingerprint and the position are only checked
    inside one segment. The position in each roll (CONTRACTS.md) must climb within its segment; a
    dice that restarted jumps back. Without positions, a suffix of `fresh` equal to a same-length
    prefix of `stream` is the restart.
    """
    segments: dict[int, list] = {}
    for g in stream:
        segments.setdefault(g[3], []).append(g)
    if len(segments) <= 1 and fingerprint_before is not None and fingerprint_after is not None \
            and fingerprint_before != fingerprint_after:
        raise CheckError(f"dice fingerprint changed across the restart: {fingerprint_before} -> {fingerprint_after}")
    if any(g[2] is not None for g in stream):
        for seg in segments.values():
            positions = [g[2] for g in seg if g[2] is not None]
            for a, b in zip(positions, positions[1:]):
                if b <= a:
                    raise CheckError(f"the dice position went backwards ({a} -> {b}): the dice restarted")
        return
    if len(segments) != 1 or len(fresh) < 2 or len(fresh) >= len(stream):
        return
    for start in range(len(fresh) - 1):
        tail = fresh[start:]
        if len(tail) >= 2 and tail == stream[:len(tail)]:
            raise CheckError("the rolls after the restart repeat the stream from the start: the dice restarted")


def _pairs(raw: Any, what: str) -> list[tuple[int, int]]:
    """[[territory, armies], ...] as pairs; raises on anything else."""
    if not isinstance(raw, (list, tuple)):
        raise CheckError(f"{what} must be a list of [territory, armies], got {raw!r}")
    pairs: list[tuple[int, int]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            raise CheckError(f"{what} has a bad entry: {item!r}")
        pairs.append((int(item[0]), int(item[1])))
    return pairs


def replay_board(events: list[dict]) -> dict:
    """Add the events up: {"mode", "owner", "armies", "total", "alive", "seats"} after all of them.

    mode "territories": game_started named owner and armies per territory, so every territory can be
    checked. mode "total": game_started gave only per-seat totals, so only the total can be checked.
    mode "none": no game_started yet. Only the event types that move armies on the board change the
    board; everything else (turns, talk, pacts, bookkeeping) changes nothing by itself.
    """
    mode = "none"
    owner: list[int | None] = []
    armies: list[int] = []
    total = 0
    alive: dict[int, bool] = {}
    seats: list[int] = []
    for event in events:
        if not isinstance(event, dict):
            raise CheckError(f"malformed event: {event!r}")
        kind = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        seat = event.get("seat")

        def bump(delta: int) -> None:
            nonlocal total
            total += delta

        if kind == "game_started":
            raw_owner, raw_armies = data.get("owner"), data.get("armies")
            names = data.get("names") or []
            seats = [int(s) for s in (data.get("order") or range(len(names)))]
            alive = {s: True for s in seats}
            if isinstance(raw_owner, list) and isinstance(raw_armies, list) and len(raw_owner) == len(raw_armies):
                owner = [None if o is None else int(o) for o in raw_owner]
                armies = [int(n) for n in raw_armies]
                total = sum(armies)
                mode = "territories"
            else:
                raw = raw_armies
                if isinstance(raw, dict):
                    total = sum(int(v or 0) for v in raw.values())
                elif isinstance(raw, (list, tuple)):
                    total = sum(int(v or 0) for v in raw)
                mode = "total"
        elif mode == "none":
            continue  # nothing to add up against yet
        elif kind == "placed":
            for item in data.get("placements") or []:
                if mode == "total":
                    bump(int(item.get("armies", 0)))
                else:
                    tid = int(item.get("territory"))
                    armies[tid] += int(item.get("armies", 0))
                    bump(int(item.get("armies", 0)))
        elif kind == "roll":
            lost = int(data.get("attack_loss", 0)) + int(data.get("defend_loss", 0))
            if mode == "territories":
                if "from" not in data or "to" not in data:
                    raise CheckError(f"malformed roll event: {event!r}")
                armies[int(data["from"])] -= int(data.get("attack_loss", 0))
                armies[int(data["to"])] -= int(data.get("defend_loss", 0))
            bump(-lost)
        elif kind == "conquered":
            moved = int(data.get("armies", 0))
            if mode == "territories":
                src, dst = int(data["from"]), int(data["to"])
                armies[src] -= moved
                armies[dst] += moved
                owner[dst] = int(seat) if isinstance(seat, int) else owner[dst]
        elif kind == "moved":
            if mode == "territories":
                armies[int(data["from"])] -= int(data.get("armies", 0))
                armies[int(data["to"])] += int(data.get("armies", 0))
        elif kind == "armies_left":
            for tid, count in _pairs(data.get("territories"), "armies_left"):
                if mode == "territories":
                    armies[tid] -= count
                bump(-count)
        elif kind == "black_death":
            if "loss" in data:
                bump(-int(data.get("loss") or 0))
            else:
                for _, count in _pairs(data.get("territories") or [], "black_death"):
                    bump(-count)
            if mode == "territories":
                for tid, count in _pairs(data.get("territories") or [], "black_death"):
                    armies[tid] -= count
                for tid in data.get("emptied") or []:
                    owner[int(tid)] = None
        elif kind == "final_plague":
            losses = data.get("losses")
            if not isinstance(losses, dict):
                raise CheckError("final_plague names no losses")
            bump(-sum(int(v or 0) for v in losses.values()))
            if mode == "territories":
                for tid, count in _pairs(data.get("territories") or [], "final_plague"):
                    armies[tid] -= count
                for tid in data.get("emptied") or []:
                    owner[int(tid)] = None
        elif kind == "eliminated":
            dead_seat = data.get("seat")  # the event's own seat field is the acting seat
            if isinstance(dead_seat, int):
                alive[dead_seat] = False
        if mode == "territories":
            for tid, count in enumerate(armies):
                if count < 0:
                    raise CheckError(f"territory {tid} has {count} armies after the events: armies vanished")
    return {"mode": mode, "owner": owner, "armies": armies, "total": total, "alive": alive, "seats": seats}


def check_armies(events: list[dict], territories: list[dict]) -> None:
    """No army appeared or vanished: the events added up must match the board exactly."""
    board = replay_board(events)
    if board["mode"] == "none":
        return  # nothing happened yet; nothing to check
    if not territories:
        raise CheckError("there is no board to check the armies against")
    if board["mode"] == "total":
        view_total = sum(int(t.get("armies", 0)) for t in territories)
        if view_total != board["total"]:
            raise CheckError(f"the board holds {view_total} armies, the events add up to {board['total']}")
        return
    if len(territories) != len(board["armies"]):
        raise CheckError(f"the board has {len(territories)} territories, the events describe {len(board['armies'])}")
    for tid, view_t in enumerate(territories):
        view_armies = int(view_t.get("armies", -1))
        if view_armies != board["armies"][tid]:
            raise CheckError(
                f"territory {tid}: the board holds {view_armies} armies, the events add up to "
                f"{board['armies'][tid]} (armies appeared or vanished)"
            )
        if view_t.get("owner") != board["owner"][tid]:
            raise CheckError(
                f"territory {tid}: owner {view_t.get('owner')!r} on the board, the events say "
                f"{board['owner'][tid]!r} (owner changed without a conquest or emptying)"
            )
    for seat, is_alive in board["alive"].items():
        held = sum(1 for o in board["owner"] if o == seat)
        if is_alive and held == 0:
            raise CheckError(f"alive seat {seat} owns no territory")
        if not is_alive and held:
            raise CheckError(f"eliminated seat {seat} still owns {held} territories")


def check_armies_segment(events_before: list[dict], events_after: list[dict], territories: list[dict],
                         players: list[dict]) -> None:
    """simulate.check_invariants over the window after `events_before`, against the board from the API."""
    before = replay_board(events_before)
    if before["mode"] != "territories" or not before["owner"]:
        return
    tail = events_after[len(events_before):]
    if not tail:
        return
    stub = SimpleNamespace(state=SimpleNamespace(
        owner=[None if t.get("owner") is None else int(t["owner"]) for t in territories],
        armies=[int(t.get("armies", 0)) for t in territories],
        players=[{"seat": p.get("seat"), "alive": p.get("alive", True)} for p in players or []],
    ))
    snapshot = {
        "owner": before["owner"],
        "armies": before["armies"],
        "players": [{"seat": seat, "alive": flag} for seat, flag in before["alive"].items()],
    }
    try:
        check_invariants(snapshot, tail, stub)
    except AssertionError as exc:
        raise CheckError(f"invariants broken after the restart: {exc}") from exc


# -- the server child, HTTP, and the game campaign ---------------------------------


def server_argv(port: int, data_dir: str, host: str = "127.0.0.1", python: str | None = None) -> list[str]:
    """The command that starts one server child. Tests replace this to run a stand-in instead."""
    return [python or sys.executable, "-m", "pactbreaker.server",
            "--port", str(port), "--data", str(data_dir), "--host", host]


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def api_call(port: int, method: str, path: str, token: str | None = None, body: Any = None,
             timeout: float = 15.0) -> tuple[int, Any]:
    """One HTTP call: (status, parsed JSON or text). Status 0 means the server was not reachable."""
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, _maybe_json(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, _maybe_json(exc.read())
    except (urllib.error.URLError, OSError):
        return 0, None


def _maybe_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return raw.decode("utf-8", "replace")


def read_admin_token(data_dir: str) -> str:
    with open(os.path.join(data_dir, "admin-token"), "r", encoding="utf-8") as handle:
        token = handle.read().strip()
    if not token:
        raise CheckError("the admin token file is empty")
    return token


class ServerHandle:
    """One child server process. Only ever killed by this class, which started it, by its process id."""

    def __init__(self, index: int, data_dir: str):
        self.index = index
        self.data_dir = data_dir
        self.port: int | None = None
        self.proc: subprocess.Popen | None = None
        self._log: Any = None
        self._log_path: str | None = None

    def start(self, timeout: float) -> "ServerHandle":
        os.makedirs(self.data_dir, exist_ok=True)
        self.port = find_free_port()
        self._log_path = os.path.join(self.data_dir, f"server-{self.index}-{time.time_ns()}.log")
        self._log = open(self._log_path, "ab")
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(part for part in (str(SRC), env.get("PYTHONPATH", "")) if part)
        self.proc = subprocess.Popen(server_argv(self.port, self.data_dir), cwd=str(REPO_ROOT), env=env,
                                     stdout=self._log, stderr=subprocess.STDOUT)
        _wait_ready(self, timeout)
        return self

    def kill(self) -> None:
        """TerminateProcess on Windows, SIGKILL elsewhere: hard, no cleanup, exactly what a crash is."""
        if self.proc is None:
            return
        if self.proc.poll() is None:
            if os.name == "nt":
                self.proc.terminate()
            else:
                self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        if self._log is not None:
            self._log.close()
            self._log = None
        self.proc = None

    def log_tail(self) -> str:
        if not self._log_path or not os.path.exists(self._log_path):
            return ""
        with open(self._log_path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(self._log_path) - 1500))
            return handle.read().decode("utf-8", "replace").strip()


def _wait_ready(handle: ServerHandle, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if handle.proc is not None and handle.proc.poll() is not None:
            raise CheckError(f"the server exited at once (code {handle.proc.returncode}): {handle.log_tail()}")
        try:
            token = read_admin_token(handle.data_dir)
        except (FileNotFoundError, CheckError):
            token = None
        if token:
            status, _ = api_call(handle.port, "GET", "/api/games", token=token, timeout=3.0)
            if status == 200:
                return
        time.sleep(0.1)
    raise CheckError(f"the server did not come up within {timeout} s: {handle.log_tail()}")


def _fetch_view(port: int, game_id: str, token: str) -> dict:
    status, resp = api_call(port, "GET", f"/api/games/{game_id}", token=token)
    if status != 200 or not isinstance(resp, dict):
        raise CheckError(f"reading the game failed: {status} {str(resp)[:200]}")
    return resp


def _wait_for_events(port: int, game_id: str, token: str, timeout: float) -> dict:
    """The created game must start producing events; a game created paused is resumed once."""
    deadline = time.monotonic() + timeout
    tried_resume = False
    while time.monotonic() < deadline:
        view = _fetch_view(port, game_id, token)
        if view.get("events"):
            return view
        if not tried_resume and time.monotonic() > deadline - timeout / 2:
            tried_resume = True
            api_call(port, "POST", f"/api/games/{game_id}/resume", token=token)
        time.sleep(0.1)
    raise CheckError("the game produced no events within the timeout")


def _resume(port: int, game_id: str, token: str) -> None:
    status, resp = api_call(port, "POST", f"/api/games/{game_id}/resume", token=token)
    if status in (200, 201, 204):
        return
    status2, resp2 = api_call(port, "POST", f"/api/games/{game_id}/continue", token=token)
    if status2 not in (200, 201, 204):
        raise CheckError(f"resuming failed: {status} {str(resp)[:120]} / continue {status2} {str(resp2)[:120]}")


def _is_over(view: dict) -> bool:
    """The game is over: the phase says so, or the events end on the game-over / dice-revealed pair."""
    events = view.get("events") or []
    phase = str(view.get("phase", "")).lower()
    if phase == "over" or phase.endswith(".over"):
        return True
    return bool(events) and events[-1].get("type") in ("dice_revealed", "game_over")


def _check_restart(events_before: list[dict], events_after: list[dict], territories: list[dict],
                   players: list[dict], fp_before: Any, fp_after: Any, fp_first: Any, rolls_at: int) -> None:
    """Every check after one restart, over what the API returned."""
    check_numbers(events_before)
    check_numbers(events_after)
    check_prefix(events_before, events_after)
    check_armies(events_after, territories)
    check_armies_segment(events_before, events_after, territories, players)
    stream = roll_groups(events_after)
    check_dice(fp_before, fp_after, stream, stream[rolls_at:])
    if fp_first is not None and fp_after is not None and fp_first != fp_after:
        raise CheckError(f"the dice fingerprint changed across the restart: {fp_first} -> {fp_after}")


def check_game_over(events: list[dict]) -> None:
    """A finished game: the last event reveals the dice, the key fits the fingerprint promised in
    game_started, and every roll is what SecretDice(key, position) gives. Pure, over the event list."""
    if not events:
        raise CheckError("a finished game has no events")
    last = events[-1]
    if last.get("type") != "dice_revealed":
        raise CheckError(f"a finished game must end on dice_revealed, found {last.get('type')!r}")
    revealed = last.get("data") or {}
    key_hex = revealed.get("key")
    if not key_hex:
        raise CheckError("the dice_revealed event carries no key")
    try:
        key = bytes.fromhex(str(key_hex))
    except ValueError as exc:
        raise CheckError(f"the revealed key is not hex: {exc}") from exc
    started = next((e for e in events if e.get("type") == "game_started"), None)
    if started is None:
        raise CheckError("a finished game has no game_started event")
    fp_started = (started.get("data") or {}).get("fingerprint")
    if hashlib.sha256(key).hexdigest() != fp_started:
        raise CheckError("the revealed key does not fit the fingerprint promised in game_started")
    fp_revealed = revealed.get("fingerprint")
    if fp_revealed is not None and fp_revealed != fp_started:
        raise CheckError(f"the revealed fingerprint differs from game_started: {fp_started} -> {fp_revealed}")
    for event in events:
        if event.get("type") != "roll":
            continue
        data = event.get("data") or {}
        position = data.get("position")
        attack = list(data.get("attack") or [])
        defend = list(data.get("defend") or [])
        if position is None:
            continue  # a dice without a position cannot be recomputed; the restart checks cover those
        dice = SecretDice(key, int(position))
        want_attack = sorted(dice.roll(len(attack)), reverse=True)
        want_defend = sorted(dice.roll(len(defend)), reverse=True)
        if want_attack != attack or want_defend != defend:
            raise CheckError(
                f"roll {event.get('no')} is not what the dice give at position {position}: "
                f"attack {attack} != {want_attack} or defend {defend} != {want_defend}")


def _build_seats(bots: list[str], players: int) -> list[dict]:
    """One bot seat per player, cycling the bot list when it is shorter than the player count."""
    return [{"kind": "bot", "bot": bots[i % len(bots)], "name": f"{bots[i % len(bots)]}-{i}"}
            for i in range(players)]


def _run_worker(index: int, n_kills: int, bots: list[str], folder: str, seed: int | None,
                kill_delay: Callable[[], float] | None, ready_timeout: float, start_timeout: float,
                settings: dict) -> dict:
    """Keep creating long games in one data folder and killing them until n_kills kills count.

    A kill counts only when the game was still running in the last view before the kill and after
    reopening. When a game is over it is checked with check_game_over, counted as finished, and the
    next game is created in the same folder. Returns the per-worker statistics main prints.
    """
    data_dir = os.path.join(folder, f"game-{index}")
    rng = random.Random(None if seed is None else seed * 1000 + index)
    delay = kill_delay if kill_delay is not None else (lambda: rng.uniform(KILL_DELAY_MIN, KILL_DELAY_MAX))
    players = int(settings.get("players", DEFAULT_PLAYERS))
    seats = _build_seats(bots, players)
    records: list[dict] = []
    result: dict[str, Any] = {"game": index, "records": records, "counted": 0, "finished_hits": 0,
                              "games": 0, "events_min": None, "events_max": None, "reopened_more": 0,
                              "error": None}
    server: ServerHandle | None = None
    attempts = 0
    max_attempts = n_kills * 50 + 500
    try:
        server = ServerHandle(index, data_dir)
        server.start(ready_timeout)
        while result["counted"] < n_kills and attempts < max_attempts:
            # a fresh game in the same data folder; create answers 200 or 201
            admin = read_admin_token(data_dir)
            status, resp = api_call(server.port, "POST", "/api/games", token=admin,
                                    body={"settings": settings, "seats": seats})
            if (status not in (200, 201) or not isinstance(resp, dict)
                    or not resp.get("id") or not resp.get("host_token")):
                raise CheckError(f"creating the game failed: {status} {str(resp)[:200]}")
            game_id = str(resp["id"])
            host_token = str(resp["host_token"])
            result["games"] += 1
            game_no = result["games"]
            view = _wait_for_events(server.port, game_id, host_token, start_timeout)
            events = view.get("events") or []
            check_numbers(events)
            fingerprint = (view.get("dice") or {}).get("fingerprint")
            rolls_at = len(roll_groups(events))
            # kill this game until it is over, counting only the kills that land mid-play
            while result["counted"] < n_kills and attempts < max_attempts:
                time.sleep(delay())
                attempts += 1
                before = _fetch_view(server.port, game_id, host_token)
                events_before = before.get("events") or []
                fp_before = (before.get("dice") or {}).get("fingerprint")
                if _is_over(before):
                    # the kill would hit a finished game: check it, count it as finished, make the next
                    try:
                        check_game_over(events_before)
                    except CheckError as exc:
                        records.append({"game": game_no, "kill": attempts, "events_before": len(events_before),
                                        "events_after": None, "counted": False, "ok": False, "why": str(exc)})
                        raise
                    _record_game_over(records, game_no, attempts, len(events_before), None, "finished game")
                    result["finished_hits"] += 1
                    break
                server.kill()
                server = ServerHandle(index, data_dir)  # same data folder, a new process and port
                server.start(ready_timeout)
                admin = read_admin_token(data_dir)
                status, resp = api_call(server.port, "POST", f"/api/games/{game_id}/open", token=admin)
                if status not in (200, 201) or not isinstance(resp, dict) or not resp.get("host_token"):
                    raise CheckError(f"reopening the game failed, hash chain did not load: {status} {str(resp)[:200]}")
                host_token = str(resp["host_token"])
                after = _fetch_view(server.port, game_id, host_token)
                events_after = after.get("events") or []
                fp_after = (after.get("dice") or {}).get("fingerprint")
                try:
                    _check_restart(events_before, events_after, after.get("territories") or [],
                                   after.get("players") or [], fp_before, fp_after, fingerprint, rolls_at)
                except CheckError as exc:
                    records.append({"game": game_no, "kill": attempts, "events_before": len(events_before),
                                    "events_after": len(events_after), "counted": False, "ok": False,
                                    "why": str(exc)})
                    raise
                if len(events_after) > len(events_before):
                    result["reopened_more"] += 1
                if _is_over(after):
                    # the game ended in the restart window: check it, count it as finished, next game
                    try:
                        check_game_over(events_after)
                    except CheckError as exc:
                        records.append({"game": game_no, "kill": attempts, "events_before": len(events_before),
                                        "events_after": len(events_after), "counted": False, "ok": False,
                                        "why": str(exc)})
                        raise
                    _record_game_over(records, game_no, attempts, len(events_before), len(events_after),
                                      "finished game")
                    break
                # running before and after: this kill counts
                result["counted"] += 1
                n_events = len(events_before)
                result["events_min"] = n_events if result["events_min"] is None else min(result["events_min"], n_events)
                result["events_max"] = n_events if result["events_max"] is None else max(result["events_max"], n_events)
                records.append({"game": game_no, "kill": attempts, "events_before": len(events_before),
                                "events_after": len(events_after), "counted": True, "ok": True, "why": ""})
                fingerprint = fp_after
                rolls_at = len(roll_groups(events_after))
                _resume(server.port, game_id, host_token)
    except CheckError as exc:
        result["error"] = str(exc)
    except Exception as exc:  # never let one game take the whole run down
        result["error"] = f"unexpected error: {exc!r}"
    finally:
        if server is not None:
            server.kill()
    return result


def _record_game_over(records: list[dict], game_no: int, attempt: int, events_before: int,
                      events_after: int | None, why: str) -> None:
    """A finished game was checked (check_game_over already ran) and counted; note it in the records."""
    records.append({"game": game_no, "kill": attempt, "events_before": events_before,
                    "events_after": events_after, "counted": False, "ok": True, "why": why})


def run_campaign(kills: int, bots: list[str], folder: str | None = None, parallel: int = DEFAULT_PARALLEL,
                 seed: int | None = None, kill_delay: Callable[[], float] | None = None,
                 ready_timeout: float = 20.0, start_timeout: float = 15.0, settings: dict | None = None) -> dict:
    """Kill games `parallel` at a time until `kills` kills count; main prints the statistics and verdict."""
    if kills < 1:
        raise ValueError("kills must be at least 1")
    if parallel < 1:
        raise ValueError("parallel must be at least 1")
    if not bots:
        raise ValueError("bots must name at least one bot")
    if settings is None:
        settings = game_settings()
    temp_folder = folder is None
    if temp_folder:
        folder = tempfile.mkdtemp(prefix="pactbreaker-crash-")
    workers = min(parallel, kills)
    base, extra = divmod(kills, workers)
    chunks = [base + (1 if i < extra else 0) for i in range(workers)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_worker, i, n, bots, folder, seed, kill_delay,
                               ready_timeout, start_timeout, settings)
                   for i, n in enumerate(chunks)]
        games = [future.result() for future in futures]
    records = [record for game in games for record in game["records"]]
    errors = [game["error"] for game in games if game["error"]]
    counted = sum(game["counted"] for game in games)
    finished_hits = sum(game["finished_hits"] for game in games)
    n_games = sum(game["games"] for game in games)
    mins = [game["events_min"] for game in games if game["events_min"] is not None]
    maxs = [game["events_max"] for game in games if game["events_max"] is not None]
    reopened_more = sum(game["reopened_more"] for game in games)
    ok = not errors and counted >= kills and all(record["ok"] for record in records)
    if ok and temp_folder:
        shutil.rmtree(folder, ignore_errors=True)
        folder = None
    return {"ok": ok, "records": records, "games": games, "errors": errors, "folder": folder,
            "counted": counted, "finished_hits": finished_hits, "games_total": n_games,
            "events_min": min(mins) if mins else None, "events_max": max(maxs) if maxs else None,
            "reopened_more": reopened_more}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gate_crash", description="Gate A5: a game survives any kill.")
    parser.add_argument("--kills", type=int, default=DEFAULT_KILLS)
    parser.add_argument("--bots", default=DEFAULT_BOTS)
    parser.add_argument("--folder", default=None)
    parser.add_argument("--parallel", type=int, default=DEFAULT_PARALLEL)
    args = parser.parse_args(argv)
    if args.kills < 1:
        parser.error("--kills must be at least 1")
    if args.parallel < 1:
        parser.error("--parallel must be at least 1")
    bots = [name.strip() for name in args.bots.split(",") if name.strip()]
    if not bots:
        parser.error("--bots must name at least one bot")
    unknown = [name for name in bots if name not in BOTS]
    if unknown:
        parser.error(f"unknown bots: {', '.join(unknown)}")
    result = run_campaign(args.kills, bots, folder=args.folder, parallel=args.parallel)
    records = sorted(result["records"], key=lambda record: (record["game"], record["kill"]))
    for number, record in enumerate(records, start=1):
        state = "FAIL" if not record["ok"] else ("counted" if record["counted"] else record["why"])
        print(f"kill {number:>4}  game {record['game']}  events {record['events_before']:>5} -> "
              f"{str(record['events_after']):>5}  {state}")
    print(f"counted kills: {result['counted']} of {args.kills} wanted")
    print(f"kills that hit a finished game: {result['finished_hits']}")
    print(f"games: {result['games_total']}")
    print(f"events at a kill: smallest {result['events_min']}, largest {result['events_max']}")
    print(f"reopened game had more events than the last view: {result['reopened_more']} times")
    if result["ok"]:
        print(f"PASS: {result['counted']} counted kills over {result['games_total']} games; every check held")
        return 0
    bad = sum(1 for record in result["records"] if not record["ok"])
    print(f"FAIL: {result['counted']} counted of {args.kills} wanted, {bad} bad kills, "
          f"{len(result['errors'])} broken games; data kept in {result['folder']}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())