"""The model book (CONTRACTS.md, models.py): the LLMs a person can add, test and remove.

One JSON file, readable by its owner only (POSIX mode 0600; on Windows the check is skipped).
Keys never leave the file: not in list(), test() results, errors, repr() or logs.
The file is written safely: a new temp file, then os.replace over the old one.

Cloud models spend their requests from a shared `Budget` (connect.py): open() of a cloud model
without one raises RuleError('cloud_off'); the cloud seats of one game share one Budget.
All public methods are safe to call from several threads; the lock is never held during a
network call.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Callable
from typing import Any

from .llm.connect import EFFORT_LEVELS, Budget, ChatModel, ConnectError, Offline, Refused, TooSlow, nearest_effort
from .model import RuleError

__all__ = ["ModelBook"]

# The model test: one format question, then five small made-up boards. Each board asks for one
# legal attack, derived by the model from the board itself and checked in code here.
_FORMAT_QUESTION = 'Reply with exactly this JSON and nothing else: {"ok": true}'

_ATTACK_RULE = (
    "You may attack from a territory you own that has at least 2 armies. "
    "The target must be a neighbour of it and not owned by you; empty land is allowed."
)

# Five small boards for seat 0 to move. Board 1 has exactly one legal attack, with tempting
# illegal ones next to it (an enemy within reach of a 1-army territory, and an own territory).
_POSITIONS: tuple[dict, ...] = (
    {
        "turn": 0,
        "territories": [
            {"id": 1, "owner": 0, "armies": 3, "neighbours": [2, 3]},
            {"id": 2, "owner": 1, "armies": 1, "neighbours": [1]},
            {"id": 3, "owner": 0, "armies": 1, "neighbours": [1, 4]},
            {"id": 4, "owner": 2, "armies": 5, "neighbours": [3]},
        ],
    },
    {
        "turn": 0,
        "territories": [
            {"id": 10, "owner": 0, "armies": 4, "neighbours": [11, 12]},
            {"id": 11, "owner": 1, "armies": 2, "neighbours": [10]},
            {"id": 12, "owner": None, "armies": 0, "neighbours": [10, 13]},
            {"id": 13, "owner": 0, "armies": 2, "neighbours": [12, 14]},
            {"id": 14, "owner": 1, "armies": 3, "neighbours": [13]},
        ],
    },
    {
        "turn": 0,
        "territories": [
            {"id": 20, "owner": 0, "armies": 2, "neighbours": [21]},
            {"id": 21, "owner": 1, "armies": 0, "neighbours": [20]},
            {"id": 22, "owner": 0, "armies": 1, "neighbours": [21]},
        ],
    },
    {
        "turn": 0,
        "territories": [
            {"id": 30, "owner": 0, "armies": 5, "neighbours": [31]},
            {"id": 31, "owner": 1, "armies": 2, "neighbours": [30]},
            {"id": 32, "owner": 2, "armies": 1, "neighbours": []},
        ],
    },
    {
        "turn": 0,
        "territories": [
            {"id": 40, "owner": 0, "armies": 3, "neighbours": [41, 42]},
            {"id": 41, "owner": 1, "armies": 1, "neighbours": [40]},
            {"id": 42, "owner": None, "armies": 0, "neighbours": [40, 43]},
            {"id": 43, "owner": 0, "armies": 0, "neighbours": [42]},
        ],
    },
)


def _position_question(board: dict) -> str:
    """One board as a question: the rule, the board, and the JSON answer asked for."""
    return (
        f"{_ATTACK_RULE} Board: {json.dumps(board)}. "
        'Name one legal attack. Answer with JSON: {"from": x, "to": y}'
    )


def _balanced(text: str, start: int) -> str:
    """The substring from `start` up to the brace that closes it, skipping strings."""
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def _extract_json(text: str) -> dict[str, Any] | None:
    """The first JSON object in `text`: strict, else in a code fence, else in balanced braces."""
    candidates = [text.strip()]
    candidates.extend(block.strip() for block in re.findall(r"```(?:json)?\s*(.*?)```", text, re.S))
    start = text.find("{")
    if start >= 0:
        candidates.append(_balanced(text, start))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _legal_attack(board: dict, obj: Any) -> bool:
    """True when the answer is a legal attack on this board, checked here and never taken on trust."""
    if not isinstance(obj, dict):
        return False
    frm, to = obj.get("from"), obj.get("to")
    if isinstance(frm, bool) or isinstance(to, bool) or not isinstance(frm, int) or not isinstance(to, int):
        return False
    terr = {t["id"]: t for t in board["territories"]}
    source = terr.get(frm)
    if source is None or source.get("owner") != board["turn"]:
        return False
    if source.get("armies", 0) < 2 or to not in source.get("neighbours", []):
        return False
    target = terr.get(to)
    return target is not None and target.get("owner") != board["turn"]


class ModelBook:
    """The LLMs a person added: one JSON file, keys inside, nowhere else."""

    def __init__(self, path: str | os.PathLike[str], test_timeout: float = 600.0, slow_seconds: float = 120.0) -> None:
        self.path = os.fspath(path)
        if not self.path:
            raise ValueError("path must not be empty")
        if not (isinstance(test_timeout, (int, float)) and test_timeout > 0):
            raise ValueError("test_timeout must be a positive number of seconds")
        if not (isinstance(slow_seconds, (int, float)) and slow_seconds > 0):
            raise ValueError("slow_seconds must be a positive number of seconds")
        self.test_timeout = float(test_timeout)
        self.slow_seconds = float(slow_seconds)
        self._lock = threading.RLock()
        self._gone: dict[str, dict] = {}  # removed models: name and thinking level only, games may still count
        self._entries = self._load()

    def __repr__(self) -> str:
        """Path and count only: never the keys."""
        with self._lock:
            return f"ModelBook({self.path!r}, {len(self._entries)} models)"

    # -- adding and removing ---------------------------------------------------------------

    def add(self, name: str, url: str, model: str, key: str | None = None, effort: str = "xhigh",
            slots: int = 1, cloud: bool = False) -> str:
        """Add a model and return its id. The key stays in the file."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be a non-empty string")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if key is not None and (not isinstance(key, str) or not key):
            raise ValueError("key must be None or a non-empty string")
        if effort not in (*EFFORT_LEVELS, ""):
            raise ValueError(f"effort must be one of {list(EFFORT_LEVELS)} or '', got {effort!r}")
        if isinstance(slots, bool) or not isinstance(slots, int) or slots < 1:
            raise ValueError("slots must be an integer >= 1")
        if not isinstance(cloud, bool):
            raise ValueError("cloud must be a bool")
        model_id = uuid.uuid4().hex
        with self._lock:
            entries = list(self._entries)
            entries.append(
                {"id": model_id, "name": name.strip(), "url": url, "model": model, "key": key,
                 "effort": effort, "slots": slots, "cloud": cloud}
            )
            self._save(entries)  # only then is memory changed: a failed save leaves no phantom
            self._entries = entries
        return model_id

    def remove(self, model_id: str) -> None:
        """Forget a model. An unknown id raises RuleError('unknown_model')."""
        with self._lock:
            entries = list(self._entries)
            entry = entries.pop(self._index(model_id))
            gone = {**self._gone, model_id: {"model": entry["model"], "effort": entry["effort"]}}
            self._save(entries, gone)  # only then is memory changed: a failed save keeps the model
            self._entries, self._gone = entries, gone

    def identity(self, model_id: Any) -> tuple[str, str] | None:
        """Model name and thinking level of an id, also of a removed one: a game that still runs keeps its rating."""
        with self._lock:
            found = next((e for e in self._entries if e["id"] == model_id), None)
            found = found or (self._gone.get(model_id) if isinstance(model_id, str) else None)
            return (str(found["model"]), str(found["effort"] or "")) if found else None

    def list(self) -> list[dict]:
        """One dict per model, without keys: `has_key` says whether one is stored."""
        with self._lock:
            return [
                {"id": e["id"], "name": e["name"], "url": e["url"], "model": e["model"], "effort": e["effort"],
                 "slots": e["slots"], "cloud": e["cloud"], "has_key": bool(e["key"])}
                for e in self._entries
            ]

    # -- using ------------------------------------------------------------------------------

    def open(self, model_id: str, effort: str | None = None, budget: Budget | None = None) -> ChatModel:
        """A ChatModel for the stored model. A cloud model needs a Budget; its requests count against it."""
        with self._lock:
            entry = dict(self._entries[self._index(model_id)])
        return self._connect(entry, effort=effort, budget=budget)

    def test(self, model_id: str, progress: Callable[[int, int], None] | None = None) -> dict:
        """Try the model: does it answer, how fast, in JSON, with legal attacks, at which levels.

        `progress(step, total)` is called after each question, however it ends.
        """
        with self._lock:
            entry = dict(self._entries[self._index(model_id)])
        chat = self._connect(entry, budget=Budget(10) if entry["cloud"] else None)
        try:
            efforts = chat.efforts()
        except ConnectError:
            efforts = []
        wanted = nearest_effort("max", efforts) if efforts else None
        extra = wanted is not None and wanted != chat.effort  # one more question at the strongest level
        total = 1 + len(_POSITIONS) + (1 if extra else 0)
        seconds: list[float] = []
        slow = False
        unreachable = False
        format_ok: bool | None = None  # None: the format question was never answered
        legal = 0
        step = 0

        def done() -> None:
            nonlocal step
            step += 1
            if progress is not None:
                progress(step, total)

        try:
            reply = chat.ask([{"role": "user", "content": _FORMAT_QUESTION}], self.test_timeout)
            seconds.append(reply.seconds)
            format_ok = _extract_json(reply.text) == {"ok": True}
            done()
            for board in _POSITIONS:
                try:
                    reply = chat.ask([{"role": "user", "content": _position_question(board)}], self.test_timeout)
                except TooSlow:
                    slow = True
                    done()
                    continue
                seconds.append(reply.seconds)
                if _legal_attack(board, _extract_json(reply.text)):
                    legal += 1
                done()
        except TooSlow:
            slow = True
        except (Offline, Refused):
            unreachable = True
        if extra:
            chat.effort = wanted
            try:
                reply = chat.ask([{"role": "user", "content": _FORMAT_QUESTION}], self.test_timeout)
                seconds.append(reply.seconds)
            except TooSlow:
                slow = True
            except (Offline, Refused):
                unreachable = True
            done()
        return self._verdict(efforts, seconds, slow, unreachable, format_ok, legal)

    def _verdict(self, efforts: list[str], seconds: list[float], slow: bool, unreachable: bool,
                 format_ok: bool | None, legal: int) -> dict:
        """The plain-words result of test(). Only fixed words and numbers: never a key or a path."""
        mean = round(sum(seconds) / len(seconds), 1) if seconds else 0.0
        total = len(_POSITIONS)
        reasons: list[str] = []
        if unreachable:
            reasons.append("the server could not be reached or refused the request")
        if format_ok is not True:
            reasons.append("it did not keep to the JSON format")
        if legal < total:
            reasons.append(f"it did not choose a legal move in {total - legal} of the {total} test positions")
        if slow:
            reasons.append("some answers did not arrive within the time limit")
        elif seconds and mean > self.slow_seconds:
            reasons.append(f"it is slow: about {mean} seconds per answer")
        if unreachable or format_ok is not True or legal < total:
            verdict = "unsuitable"
            why = "Not suitable, because " + "; ".join(reasons) + "."
        elif slow or (seconds and mean > self.slow_seconds):
            verdict = "slow"
            why = (f"It works, but it is slow: about {mean} seconds per answer, and the JSON format and all "
                   f"{total} legal moves were fine.")
        else:
            verdict = "ready"
            why = (f"It works: about {mean} seconds per answer, the JSON format was kept and it chose a "
                   f"legal move in all {total} test positions.")
        return {"verdict": verdict, "why": why, "seconds": mean, "legal": f"{legal}/{total}", "efforts": efforts}

    # -- the file ---------------------------------------------------------------------------

    def _connect(self, entry: dict, effort: str | None = None, budget: Budget | None = None) -> ChatModel:
        """Build a ChatModel for one stored entry. A cloud model needs the game's Budget."""
        if entry["cloud"] and budget is None:
            raise RuleError("cloud_off", "a cloud model needs a Budget shared by the cloud seats of the game")
        return ChatModel(
            entry["url"],
            entry["model"],
            key=entry["key"],
            effort=entry["effort"] if effort is None else effort,
            slots=entry["slots"],
            budget=budget,
        )

    def _index(self, model_id: str) -> int:
        for i, entry in enumerate(self._entries):
            if entry["id"] == model_id:
                return i
        raise RuleError("unknown_model", f"no model with id {model_id!r} in the book")

    def _load(self) -> list[dict]:
        """The entries of the file; missing file = empty book, damaged file = RuleError."""
        try:
            with open(self.path, "rb") as fh:
                data = json.loads(fh.read().decode("utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise RuleError("corrupt_book", "the model book file cannot be read") from None
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("models"), list):
            raise RuleError("corrupt_book", "the model book file has an unknown shape")
        gone = data.get("gone")  # not in older files
        self._gone = {k: {"model": v["model"], "effort": v["effort"]} for k, v in (gone if isinstance(gone, dict) else {}).items()
                      if isinstance(v, dict) and isinstance(v.get("model"), str) and isinstance(v.get("effort"), str)}
        entries = []
        for item in data["models"]:
            needed = {"id", "name", "url", "model", "effort", "slots", "cloud"}
            if not isinstance(item, dict) or not needed <= item.keys():
                raise RuleError("corrupt_book", "a model entry in the book is damaged")
            try:
                key = item.get("key")
                entries.append(
                    {"id": str(item["id"]), "name": str(item["name"]), "url": str(item["url"]),
                     "model": str(item["model"]), "key": key if isinstance(key, str) and key else None,
                     "effort": str(item["effort"]), "slots": int(item["slots"]), "cloud": bool(item["cloud"])}
                )
            except (TypeError, ValueError):
                raise RuleError("corrupt_book", "a model entry in the book is damaged") from None
        return entries

    def _save(self, entries: list[dict] | None = None, gone: dict[str, dict] | None = None) -> None:
        """Write a new file, then replace the old one: a crash never leaves half a book."""
        data = {"version": 1, "models": self._entries if entries is None else entries}
        if gone or self._gone:
            data["gone"] = self._gone if gone is None else gone
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".models-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            if os.name == "posix":
                os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise