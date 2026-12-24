"""Talking to an OpenAI-compatible chat server with urllib: streaming, thinking text, slots, time limits.

Errors are clear and few: `ask` raises `Offline` (server unreachable, broken or unusable), `Refused`
(HTTP 4xx other than 408 and 429: the request itself is wrong) and `TooSlow` (the time limit ran
out). Waiting for a free slot does not count as time used. The slot limit belongs to the server:
every `ChatModel` of one server shares it, and the smallest `slots` given for it wins.
A `Budget` is an optional shared request limit (e.g. one game's cloud budget): `ask` spends one
from it before anything is sent and raises `Refused` when it is used up.
"""

from __future__ import annotations

import http.client
import json
import math
import unicodedata
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# Thinking levels, weakest first; sent to the server as `reasoning_effort`.
EFFORT_LEVELS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# What counts as offered when the server does not tell us its own levels.
_FALLBACK_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh")

_UA = "pactbreaker/0.1"
_MAX_JSON_BYTES = 16 * 1024 * 1024  # a non-streaming answer should never be this big
_MAX_FIND_BYTES = 1024 * 1024  # a /models list for the finder should never be this big
_FIND_TIMEOUT = 8.0  # the finder waits at most this long for a /models list
_MAX_MODEL_NAMES = 200  # the finder returns at most this many names
_MAX_MODEL_NAME = 200  # and each name at most this many characters


class ConnectError(Exception):
    """Base of the failures below; catch this to catch them all."""


class Offline(ConnectError):
    """The server is unreachable, answers with an error, or sends something unusable."""


class Refused(ConnectError):
    """HTTP 4xx other than 408 and 429: the request itself is wrong; waiting will not help."""


class UsedUp(Offline, Refused):
    """The request limit of the game is spent. Nothing is sent; like an offline model the game waits, until
    the limit is raised: emergency moves would be a bad deal for somebody who pays."""


class NeedsKey(Refused):
    """HTTP 401 or 403: the server answers, but only with a key."""


class NoModelList(Offline):
    """The server answered, but its answer was not a usable list of models."""


class TooSlow(ConnectError):
    """The time limit for one request ran out. Queuing for a slot does not count against it."""


def _effort_rank(level: str) -> int:
    """Position on the ladder; an unknown level counts as stronger than every known one."""
    return EFFORT_LEVELS.index(level) if level in EFFORT_LEVELS else len(EFFORT_LEVELS)


def _is_refusal(code: int) -> bool:
    """A 4xx that is not a timeout or a rate limit means the request is wrong, not the server."""
    return 400 <= code < 500 and code not in (408, 429)


def _http_error(error: urllib.error.HTTPError) -> ConnectError:
    """A ConnectError for an HTTP status, carrying `.status` and no body or key."""
    if error.code in (401, 403):
        exc: ConnectError = NeedsKey("server wants a key")
    elif _is_refusal(error.code):
        exc = Refused("server refused the request")
    else:
        exc = Offline("server returned an error status")
    exc.status = error.code  # type: ignore[attr-defined]
    return exc


class Budget:
    """A shared limit on how many requests may be sent: `limit` in total, `used` so far.

    Thread-safe; several ChatModels of one game share one Budget (e.g. all its cloud seats).
    """

    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be an integer >= 1")
        self.limit = limit
        self.used = 0
        self._lock = threading.Lock()

    def take(self) -> None:
        """Spend one request. Raises UsedUp, before anything is sent, when the limit is reached."""
        with self._lock:
            if self.used >= self.limit:
                raise UsedUp("the request limit for this game is used up")
            self.used += 1

    def allow(self, more: int) -> None:
        """`more` requests from now on, whatever was left of the old limit."""
        if isinstance(more, bool) or not isinstance(more, int) or more < 1:
            raise ValueError("more must be an integer >= 1")
        with self._lock:
            self.limit = self.used + more


@dataclass
class Reply:
    """One complete answer. `seconds` starts when a slot was free, not when ask was called."""

    text: str = ""
    thinking: str = ""
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    finish: str = ""  # the server's finish_reason, "" if it never said


def nearest_effort(wanted: str, supported: list[str]) -> str:
    """The nearest supported level that is not stronger than `wanted`; if none is weaker, the weakest.

    An unknown `wanted` counts as stronger than every known level, so the strongest supported wins.
    """
    if not supported:
        raise ValueError("no effort levels supported")

    weaker = [level for level in supported if _effort_rank(level) <= _effort_rank(wanted)]
    if weaker:
        return max(weaker, key=_effort_rank)
    return min(supported, key=_effort_rank)


def _set_socket_timeout(fp: Any, seconds: float) -> None:
    """Best effort: stop a read from blocking longer than `seconds` (CPython's private file layout)."""
    sock = getattr(getattr(fp, "raw", fp), "_sock", None)
    if sock is not None:
        try:
            sock.settimeout(seconds)
            return
        except (AttributeError, OSError, ValueError, OverflowError):
            pass
    if hasattr(fp, "settimeout"):
        try:
            fp.settimeout(seconds)
        except (AttributeError, OSError, ValueError, OverflowError):
            pass


def _usage_tokens(usage: dict[str, Any]) -> tuple[int, int]:
    """(tokens_in, tokens_out) from a usage object; missing or odd fields count as 0."""

    def num(*keys: str) -> int:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
        return 0

    return num("prompt_tokens", "input_tokens"), num("completion_tokens", "output_tokens")


def _origin(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of a URL, or None when it does not parse."""
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        return parts.scheme, parts.hostname.lower(), parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirects only to http/https, and never carry a key to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None or _origin(new.full_url) is None:
            raise urllib.error.HTTPError(newurl if new is None else new.full_url, code, msg, headers, fp)
        if _origin(req.full_url) != _origin(new.full_url):
            for store in (new.headers, new.unredirected_hdrs):
                for name in [name for name in store if name.lower() == "authorization"]:
                    del store[name]
        return new


def _opener() -> urllib.request.OpenerDirector:
    """An opener with the usual environment proxies and the safe redirect handler."""
    return urllib.request.build_opener(_SafeRedirectHandler(), urllib.request.ProxyHandler())


_SERVER_LOCK = threading.Lock()
_SERVER_LIMITS: dict[tuple[str, str, int], "_Slots"] = {}


class _Slots:
    """How many requests run at once on one server. Can get smaller while requests run: they count against the
    new number too, and the next one waits until there is room."""

    def __init__(self, slots: int) -> None:
        self.slots = slots
        self._running = 0
        self._changed = threading.Condition()

    def shrink(self, slots: int) -> None:
        with self._changed:
            self.slots = min(self.slots, slots)

    def acquire(self) -> None:
        with self._changed:
            while self._running >= self.slots:
                self._changed.wait()
            self._running += 1

    def release(self) -> None:
        with self._changed:
            if self._running > 0:  # a release too many must not open a place that does not exist
                self._running -= 1
                self._changed.notify()


def _server_limit(key: tuple[str, str, int], slots: int) -> _Slots:
    """The shared request limit of one server; the smallest slots given for it wins."""
    with _SERVER_LOCK:
        limit = _SERVER_LIMITS.get(key)
        if limit is None:
            limit = _SERVER_LIMITS[key] = _Slots(slots)
        else:
            limit.shrink(slots)
        return limit


class ChatModel:
    """One OpenAI-compatible server. All its ChatModels share one limit of `slots` requests at
    once; the rest wait in line."""

    def __init__(
        self,
        url: str,
        model: str,
        key: str | None = None,
        effort: str = "xhigh",
        max_tokens: int = 32000,
        slots: int = 1,
        budget: Budget | None = None,
    ) -> None:
        if not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        if not model:
            raise ValueError("model must not be empty")
        if effort not in (*EFFORT_LEVELS, ""):
            raise ValueError(f"effort must be one of {list(EFFORT_LEVELS)} or '', got {effort!r}")
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        if slots < 1:
            raise ValueError("slots must be at least 1")
        self.url = url.rstrip("/")
        if not self.url.endswith("/v1"):
            self.url += "/v1"
        self.model = model
        self.key = key
        self.effort = effort
        self.max_tokens = max_tokens
        self.slots = slots
        self.budget = budget  # a shared request limit, spent by ask before anything is sent
        self.used_effort: str | None = None  # the level really sent, set by ask
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be http://host[:port]")
        self._server_key = (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
        _server_limit(self._server_key, self.slots)  # register now: the smallest slots given wins
        self._efforts_cache: list[str] | None = None

    def models(self) -> list[str]:
        """The model ids the server reports (GET /models), in the order it lists them."""
        ids: list[str] = []
        for item in self._model_entries():
            mid = item.get("id") if isinstance(item, dict) else item
            if isinstance(mid, str):
                ids.append(mid)
        return ids

    def efforts(self, timeout: float = 30) -> list[str]:
        """The thinking levels this model offers, weakest first: from its entry in GET /models
        when that has `reasoning.supported_efforts`, else the default levels. Cached per object."""
        if self._efforts_cache is None:
            entry = next(
                (item for item in self._model_entries(timeout)
                 if isinstance(item, dict) and item.get("id") == self.model),
                None,
            )
            reasoning = entry.get("reasoning") if entry else None
            levels = reasoning.get("supported_efforts") if isinstance(reasoning, dict) else None
            valid = [level for level in levels if isinstance(level, str)] if isinstance(levels, list) else []
            if valid:
                self._efforts_cache = sorted(valid, key=_effort_rank)  # weakest first
            else:
                self._efforts_cache = list(_FALLBACK_EFFORTS)
        return list(self._efforts_cache)

    def find_models(self, timeout: float = _FIND_TIMEOUT) -> list[str]:
        """The model names for a person who does not know one yet, capped and cleaned.

        At most `_MAX_MODEL_NAMES` names, each at most `_MAX_MODEL_NAME` characters and
        without control characters; junk entries are skipped, order and first spelling
        are kept. Raises NeedsKey, NoModelList, Refused or Offline as `_get_json` does.
        """
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (0 < timeout < math.inf):
            raise ValueError("timeout must be a finite positive number of seconds")
        entries = self._model_entries(timeout, max_bytes=_MAX_FIND_BYTES)
        names: list[str] = []
        seen: set[str] = set()
        for item in entries:
            mid = item.get("id") if isinstance(item, dict) else item
            if (not isinstance(mid, str) or not 0 < len(mid) <= _MAX_MODEL_NAME or mid in seen
                    or any(unicodedata.category(ch) == "Cc" for ch in mid)):
                continue
            seen.add(mid)
            names.append(mid)
            if len(names) >= _MAX_MODEL_NAMES:
                break
        return names

    def _model_entries(self, timeout: float = 30, max_bytes: int = _MAX_JSON_BYTES) -> list[Any]:
        if max_bytes == _MAX_JSON_BYTES:
            data = self._get_json(self.url + "/models", timeout)
        else:
            data = self._get_json(self.url + "/models", timeout, max_bytes=max_bytes)
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise NoModelList("server did not return a list of models")
        return items

    def ask(
        self,
        messages: list[dict[str, Any]],
        timeout: float,
        on_text: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Reply:
        """One streamed completion. Raises Offline, Refused or TooSlow; a bad server never passes as an answer."""
        _check_messages(messages)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (0 < timeout < math.inf):
            raise ValueError("timeout must be a finite positive number of seconds")
        if self.budget is not None:
            self.budget.take()  # the limit is spent before anything is sent
        sem = _server_limit(self._server_key, self.slots)
        sem.acquire()  # waiting here does not count as time used
        deadline = time.monotonic() + timeout
        try:
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": True,
                "stream_options": {"include_usage": True},
                "max_tokens": self.max_tokens,
            }
            if self.effort:
                try:
                    supported = self.efforts(max(0.01, min(30, timeout)))
                except (Offline, Refused):  # no usable model list: chat anyway with the default levels
                    supported = list(_FALLBACK_EFFORTS)
                self.used_effort = nearest_effort(self.effort, supported)
                payload["reasoning_effort"] = self.used_effort
            else:
                self.used_effort = ""
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": _UA,
            }
            if self.key:
                headers["Authorization"] = f"Bearer {self.key}"
            request = urllib.request.Request(
                self.url + "/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TooSlow(f"server did not answer within {timeout}s")
            return self._request(request, remaining, on_text, on_thinking)
        finally:
            sem.release()

    # -- one request ----------------------------------------------------------------------

    def _request(
        self,
        request: urllib.request.Request,
        timeout: float,
        on_text: Callable[[str], None] | None,
        on_thinking: Callable[[str], None] | None,
    ) -> Reply:
        started = time.monotonic()
        deadline = started + timeout
        try:
            response = _opener().open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            body = b""
            try:
                body = error.read(512)
            except Exception:  # a broken error body must not hide the status
                pass
            detail = f"HTTP {error.code}: {body[:200]!r}"
            if _is_refusal(error.code):
                raise Refused(f"server refused the request, {detail}; retrying will not help") from error
            raise Offline(f"server returned {detail}") from error
        except TimeoutError as error:
            raise TooSlow(f"server did not answer within {timeout}s") from error
        except urllib.error.URLError as error:
            raise Offline(f"cannot reach server: {error.reason}") from error
        except OSError as error:
            raise Offline(f"cannot reach server: {error}") from error
        try:
            if time.monotonic() >= deadline:
                raise TooSlow(f"server did not answer within {timeout}s")
            ctype = response.headers.get_content_type()
            if ctype == "text/event-stream":
                return self._read_stream(response, deadline, started, on_text, on_thinking)
            return self._read_plain_json(response, deadline, started, on_text, on_thinking)
        finally:
            response.close()

    def _read_stream(
        self,
        response: Any,
        deadline: float,
        started: float,
        on_text: Callable[[str], None] | None,
        on_thinking: Callable[[str], None] | None,
    ) -> Reply:
        fp = getattr(response, "fp", None) or response
        text = ""
        thinking = ""
        finish = ""
        usage: dict[str, Any] = {}
        done = False
        buffer = b""

        def handle(line: bytes) -> None:
            nonlocal text, thinking, finish, usage, done
            line = line.rstrip(b"\r")
            if not line or line.startswith(b":") or not line.startswith(b"data:"):
                return
            data = line[len(b"data:"):].lstrip(b" ")
            if data == b"[DONE]":
                done = True
                return
            try:
                obj = json.loads(data)
            except ValueError:
                raise Offline(f"server sent invalid JSON in the stream: {data[:120]!r}") from None
            if not isinstance(obj, dict):
                raise Offline("server sent a JSON value that is not an object")
            if obj.get("error"):
                raise Offline(f"server reported an error in the stream: {obj['error']}")
            for choice in obj.get("choices") or ():
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    continue
                part = delta.get("content")
                if isinstance(part, str) and part:
                    text += part
                    if on_text is not None:
                        on_text(part)
                thought = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(thought, str) and thought:
                    thinking += thought
                    if on_thinking is not None:
                        on_thinking(thought)
                reason = choice.get("finish_reason")
                if isinstance(reason, str) and reason:
                    finish = reason
            obj_usage = obj.get("usage")
            if isinstance(obj_usage, dict):
                usage = obj_usage
            if len(text) + len(thinking) > _MAX_JSON_BYTES:  # the letters, not the packaging around each word
                raise Offline("server stream is too large")

        while not done:
            chunk = self._read_chunk(fp, deadline)
            if not chunk:  # the server closed the connection
                break
            buffer += chunk
            if len(buffer) > _MAX_JSON_BYTES:
                raise Offline("server stream line is too large")
            while b"\n" in buffer and not done:
                line, buffer = buffer.split(b"\n", 1)
                handle(line)
        if buffer.strip() and not done:
            handle(buffer)
        if not done and not finish:
            raise Offline("server closed the stream before [DONE], the answer is cut off")
        tokens_in, tokens_out = _usage_tokens(usage)
        return Reply(
            text=text,
            thinking=thinking,
            seconds=time.monotonic() - started,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finish=finish,
        )

    def _read_plain_json(
        self,
        response: Any,
        deadline: float,
        started: float,
        on_text: Callable[[str], None] | None,
        on_thinking: Callable[[str], None] | None,
    ) -> Reply:
        """A server that ignores `stream` and answers in one JSON object."""
        fp = getattr(response, "fp", None) or response
        body = b""
        while True:
            chunk = self._read_chunk(fp, deadline)
            if not chunk:
                break
            body += chunk
            if len(body) > _MAX_JSON_BYTES:
                raise Offline("server answer is too large")
        try:
            obj = json.loads(body)
        except ValueError:
            raise Offline(f"server sent invalid JSON: {body[:120]!r}") from None
        if not isinstance(obj, dict):
            raise Offline("server sent a JSON value that is not an object")
        if obj.get("error"):
            raise Offline(f"server reported an error: {obj['error']}")
        choices = obj.get("choices") or []
        if not isinstance(choices, list):
            raise Offline("server sent a JSON value that is not a list of choices")
        message = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
        if not isinstance(message, dict):
            message = {}
        content = message.get("content")
        text = content if isinstance(content, str) else ""
        thought = message.get("reasoning_content") or message.get("reasoning")
        thinking = thought if isinstance(thought, str) else ""
        finish = ""
        if choices and isinstance(choices[0], dict):
            reason = choices[0].get("finish_reason")
            if isinstance(reason, str):
                finish = reason
        usage = obj.get("usage")
        tokens_in, tokens_out = _usage_tokens(usage if isinstance(usage, dict) else {})
        if text and on_text is not None:
            on_text(text)
        if thinking and on_thinking is not None:
            on_thinking(thinking)
        return Reply(
            text=text,
            thinking=thinking,
            seconds=time.monotonic() - started,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finish=finish,
        )

    @staticmethod
    def _read_chunk(fp: Any, deadline: float) -> bytes:
        """Read with the rest of the time budget left; a stalled read becomes TooSlow."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TooSlow("time limit used up")
        _set_socket_timeout(fp, remaining)
        try:
            return fp.read1(65536)
        except TimeoutError as error:
            raise TooSlow("time limit used up") from error
        except (http.client.IncompleteRead, OSError) as error:
            raise Offline(f"the connection broke while reading: {error}") from error

    def _get_json(self, url: str, timeout: float = 30, max_bytes: int = _MAX_JSON_BYTES) -> Any:
        """One GET as JSON, within `timeout` in total and `max_bytes` of body.

        The raised error carries `.status` when the server answered with an HTTP
        status. HTTP 401/403 raise NeedsKey, other 4xx (but 408/429) Refused, and
        invalid JSON or an oversized body NoModelList; a server that cannot be
        reached, is slow, or answers 5xx raises Offline.
        """
        headers = {"Accept": "application/json", "User-Agent": _UA}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        request = urllib.request.Request(url, headers=headers, method="GET")
        deadline = time.monotonic() + timeout
        try:
            with _opener().open(request, timeout=timeout) as response:
                fp = getattr(response, "fp", None) or response
                body = b""
                while True:
                    chunk = self._read_chunk(fp, deadline)
                    if not chunk:
                        break
                    body += chunk
                    if len(body) > max_bytes:
                        raise NoModelList("server answer is too large")
        except urllib.error.HTTPError as error:
            raise _http_error(error) from error
        except TooSlow as error:
            raise Offline("server did not answer within the time limit") from error
        except TimeoutError as error:
            raise Offline("server did not answer within the time limit") from error
        except (urllib.error.URLError, OSError) as error:
            raise Offline("cannot reach server") from error
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise NoModelList("server sent invalid JSON") from None


def find_models(url: str, key: str | None = None, timeout: float = _FIND_TIMEOUT) -> list[str]:
    """Model names at `url` (OpenAI style `/v1/models`), for a person who does not know one.

    Same address rules as ChatModel: `http://` or `https://` with a host, and the
    address is normalised to end in `/v1`. The key, when given, is sent only to
    that address (see `_SafeRedirectHandler`). At most `_FIND_TIMEOUT` seconds
    unless `timeout` says otherwise.
    """
    return ChatModel(url, "__find__", key=key, effort="").find_models(timeout)


def _check_messages(messages: list[dict[str, Any]]) -> None:
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list")
    for i, message in enumerate(messages):
        if not isinstance(message, dict) or not isinstance(message.get("role"), str) or not message["role"]:
            raise ValueError(f"messages[{i}] must have a non-empty string role")
        if not isinstance(message.get("content"), (str, list)):
            raise ValueError(f"messages[{i}] must have string or list content")