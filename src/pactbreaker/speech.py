"""Spoken messages: read words aloud through an OpenAI-compatible speech server.

The settings (address, model, voices and the key) live in one private JSON file, like the model
book; the key is never given out and never ends up in an error. One voice per seat: the seat
number modulo the list of voices. A down, slow or nonsense speech server raises SpeechError,
whose text carries no address, no key and no raw answer.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

from .llm.connect import NoModelList, _opener, find_models

MAX_TEXT = 600               # characters sent to the speech server, never more
MAX_BYTES = 10 * 1024 * 1024  # one answer may be at most 10 MB
TIMEOUT = 30.0               # seconds for the whole say(): queueing plus the request (a server that falls silent: up to twice)
MAX_SOUNDS = 100             # the last sounds kept in memory, by (text, voice)
MAX_PARALLEL = 2             # requests to the speech server at the same time
FIND_TIMEOUT = 8.0           # seconds, in all, for one find (models and voices)
MAX_FIND_BYTES = 1024 * 1024  # a discovery answer should never be this big
MAX_VOICES = 100             # the finder returns at most this many voice names
MAX_VOICE_NAME = 60          # and each voice name at most this many letters
TRY_TIMEOUT = 60.0           # a first voice after a pause may take 40 seconds
DEFAULT_TRY_TEXT = "I will keep my word. For now."
_SPEECH_PATH = "/v1/audio/speech"


class SpeechError(Exception):
    """The speech server did not give a sound. The text is safe to show: no address, no key."""


def normalize_speech_url(raw: str) -> str:
    """The base address of a speech program, without ``/v1`` or ``/v1/audio/speech``.

    A person may type only a host and port: ``http://`` is added. Anything that is
    not a plain http or https address with a host is refused."""
    if not isinstance(raw, str):
        raise ValueError("url must be a string")
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value) or any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ValueError("url must be a plain http address")
    if value.startswith("https://") or value.startswith("http://"):
        pass
    elif "://" in value:
        raise ValueError("url is not a plain http address")
    elif value.lower().startswith("https:") or value.lower().startswith("http:"):
        value = value.split(":", 1)[0] + "://" + value.split(":", 1)[1].lstrip("/")
    else:
        value = "http://" + value
    try:
        parts = urllib.parse.urlsplit(value)
        _ = parts.port  # a bad port raises here
    except ValueError:
        raise ValueError("url is not a plain http address") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or "\\" in value or "?" in value or "#" in value:
        raise ValueError("url is not a plain http address")
    base = value.rstrip("/")
    if base.endswith(_SPEECH_PATH):
        base = base[: -len(_SPEECH_PATH)].rstrip("/")
    elif base.endswith("/v1"):
        base = base[: -len("/v1")].rstrip("/")
    return base


def _same_normalized_url(first: str | None, second: str | None) -> bool:
    try:
        return bool(first) and bool(second) and normalize_speech_url(first) == normalize_speech_url(second)
    except ValueError:
        return False


def _voices_from_data(data: object) -> list[str]:
    """Voice names from ``{"voices": [{"id", "name"}]}`` or a list of plain names.

    Anything else, and any name that is empty, too long, or carries control
    characters or HTML, is skipped; at most MAX_VOICES names, in order, no repeats."""
    if isinstance(data, dict):
        entries = data.get("voices") if isinstance(data.get("voices"), list) else None
        if entries is None and isinstance(data.get("data"), list):
            entries = data["data"]
    elif isinstance(data, list):
        entries = data
    else:
        return []
    if not entries:
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in entries:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            candidate = item.get("name") if isinstance(item.get("name"), str) else item.get("id")
            name = candidate.strip() if isinstance(candidate, str) else ""
        else:
            continue
        if not name or len(name) > MAX_VOICE_NAME or name in seen:
            continue
        if "<" in name or ">" in name or any(unicodedata.category(ch) == "Cc" for ch in name):
            continue
        seen.add(name)
        names.append(name)
        if len(names) >= MAX_VOICES:
            break
    return names


def _fetch_json_bounded(url: str, key: str | None, deadline: float) -> object:
    """One GET as JSON, within the deadline and MAX_FIND_BYTES. Raises SpeechError."""
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _opener().open(request, timeout=max(0.05, deadline - time.monotonic())) as response:
            body = b""
            while True:
                if time.monotonic() > deadline:
                    raise SpeechError("the speech server is too slow")
                chunk = response.read1(65536)
                if not chunk:
                    break
                body += chunk
                if len(body) > MAX_FIND_BYTES:
                    raise SpeechError("the speech server sent too much")
    except SpeechError:
        raise
    except Exception:
        raise SpeechError("the speech server did not answer") from None
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        raise SpeechError("the speech server sent nonsense") from None


def find_speech(url: str, key: str | None = None, timeout: float = FIND_TIMEOUT) -> dict:
    """``{"url", "models", "voices"}`` for a speech program at ``url``.

    The models come from ``/v1/models`` (same rules as the model book: at most 8
    seconds in all and 200 names), the voices from ``/v1/audio/voices``. A program
    with no such list gives ``voices == []``, never an error: the person types the
    names by hand. Model failures raise NeedsKey, NoModelList or ConnectError,
    exactly as ``find_models`` does, so the server can answer in plain words."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (0 < timeout < math.inf):
        raise ValueError("timeout must be a finite positive number of seconds")
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError("key must be null or a non-empty string")
    base = normalize_speech_url(url)
    deadline = time.monotonic() + timeout
    try:
        models = find_models(base, key=key, timeout=max(0.05, deadline - time.monotonic()))
    except RecursionError:  # a deeply nested answer is no model list, never a crash
        raise NoModelList("server did not return a list of models") from None
    voices: list[str] = []
    if time.monotonic() < deadline:
        try:
            data = _fetch_json_bounded(base + "/v1/audio/voices", key, deadline)
        except Exception:
            voices = []
        else:
            try:
                voices = _voices_from_data(data)
            except Exception:
                voices = []
    return {"url": base, "models": models, "voices": voices}


def _post_speech_request(base_url: str, model: str, text: str, voice: str, key: str | None,
                         budget: float) -> tuple[bytes, str]:
    """One POST to ``/v1/audio/speech``: a sound, or SpeechError. Never saves anything."""
    url = normalize_speech_url(base_url) + _SPEECH_PATH
    body = json.dumps({"model": model, "input": text, "voice": voice,
                       "response_format": "wav"}).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "audio/wav"}
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _opener().open(request, timeout=budget) as response:
            ctype = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            deadline = time.monotonic() + budget
            raw = b""
            while len(raw) <= MAX_BYTES and (piece := response.read1(65536)):
                raw += piece
                if time.monotonic() > deadline:
                    raise SpeechError("the speech server is too slow")
    except urllib.error.HTTPError as error:
        try:
            error.read(4096)  # let the connection settle; the answer itself is never shown
        except Exception:
            pass
        raise SpeechError("the speech server did not answer") from None
    except SpeechError:
        raise
    except Exception:  # never the raw answer, never the address
        raise SpeechError("the speech server did not answer") from None
    if len(raw) > MAX_BYTES:
        raise SpeechError("the speech server sent too much")
    if not raw:
        raise SpeechError("the speech server sent nothing")
    if raw.lstrip()[:1] == b"{" or ctype.startswith("text/"):
        raise SpeechError("the speech server sent nonsense")  # a JSON error is not a sound
    if not ctype.startswith("audio/") and not ctype.startswith("application/octet-stream"):
        ctype = "audio/wav"  # we asked for wav: trust that over an odd header
    return raw, ctype


def try_say(url: str, model: str, voice: str, key: str | None = None,
            text: str | None = None, timeout: float = TRY_TIMEOUT) -> tuple[bytes, str]:
    """The sound of one short sentence from a speech program, without saving anything.

    The default sentence is DEFAULT_TRY_TEXT; a given text is cut at MAX_TEXT
    characters, as ``say`` does. Bad arguments raise ValueError, a program that
    does not answer raises SpeechError."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not (0 < timeout < math.inf):
        raise ValueError("timeout must be a finite positive number of seconds")
    base = normalize_speech_url(url)
    if not isinstance(model, str) or not model.strip() or len(model.strip()) > 500:
        raise ValueError("model must be a short non-empty string")
    if not isinstance(voice, str) or not voice.strip() or len(voice.strip()) > 200:
        raise ValueError("voice must be a short non-empty string")
    if key is not None and (not isinstance(key, str) or not key or len(key) > 4096):
        raise ValueError("key must be null or a short non-empty string")
    if text is None:
        spoken = DEFAULT_TRY_TEXT
    elif isinstance(text, str) and text.strip():
        spoken = text.strip()[:MAX_TEXT]
    else:
        raise ValueError("text must be a non-empty string")
    return _post_speech_request(base, model.strip(), spoken, voice.strip(), key, timeout)


class Speaker:
    """One configured speech server for the whole process. Not configured: on() is False."""

    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.folder = os.fspath(folder)
        if not self.folder:
            raise ValueError("folder must not be empty")
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(MAX_PARALLEL)
        self._cache: OrderedDict[tuple[str, str], tuple[bytes, str]] = OrderedDict()
        self._settings: dict | None = self._load()

    def __repr__(self) -> str:
        """Never the settings: only whether it is on and how many voices."""
        with self._lock:
            voices = len(self._settings.get("voices", ())) if self._settings else 0
            return f"Speaker(on={self._settings is not None}, voices={voices})"

    # -- settings ---------------------------------------------------------------------------

    def configure(self, url: str, model: str, voices: list[str], key: str | None = None) -> None:
        """Store the settings and turn speech on. Every field is checked here; the key stays in
        the private file and no method ever hands it out."""
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        url = url.rstrip("/")
        if any(ch.isspace() for ch in url):
            raise ValueError("url is not a plain http address")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or "\\" in url or "?" in url or "#" in url:
            raise ValueError("url is not a plain http address")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        if isinstance(voices, str) or not isinstance(voices, (list, tuple)) or not voices:
            raise ValueError("voices must be a non-empty list of names")
        names = []
        for name in voices:
            if not isinstance(name, str) or not name.strip() or len(name) > 200:
                raise ValueError("voices must be a non-empty list of short names")
            names.append(name.strip())
        if key is not None and (not isinstance(key, str) or not key):
            raise ValueError("key must be null or a non-empty string")
        settings = {"url": url, "model": model.strip(), "voices": names, "key": key}
        self._save(settings)  # only then is memory changed: a failed save leaves the old settings
        with self._lock:
            self._settings = settings
            self._cache.clear()

    def off(self) -> None:
        """Forget the settings: speech is off until configure() runs again."""
        try:
            os.unlink(self._path)
        except OSError:
            pass
        with self._lock:
            self._settings = None
            self._cache.clear()

    def on(self) -> bool:
        with self._lock:
            return self._settings is not None

    def details(self) -> dict:
        """The settings for the admin page: url, model, voices and whether a key is
        stored. Never the key itself. Off: just ``{"on": False}``."""
        with self._lock:
            settings = self._settings
            if settings is None:
                return {"on": False}
            return {"on": True, "url": settings["url"], "model": settings["model"],
                    "voices": list(settings["voices"]), "has_key": bool(settings.get("key"))}

    def configure_save(self, url: str, model: str, voices: list[str], key: str | None = None,
                       *, key_given: bool = False) -> None:
        """``configure`` as a save from the settings page: a save without a key keeps
        the old key while the address stays the same, and forgets it for a new
        address, so a key is never sent to another program."""
        if not key_given:
            with self._lock:
                old = dict(self._settings) if self._settings else None
            if old and old.get("key") and _same_normalized_url(url, old.get("url")):
                key = old["key"]
            else:
                key = None
        self.configure(url, model, voices, key=key)

    # -- speaking ---------------------------------------------------------------------------

    def say(self, text: str, seat: int) -> tuple[bytes, str]:
        """The sound of `text` in the voice of `seat`: (bytes, content type).

        At most MAX_TEXT characters are sent. The last MAX_SOUNDS sounds are kept in memory by
        (text, voice). A down, slow or nonsense server raises SpeechError."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        if isinstance(seat, bool) or not isinstance(seat, int):
            raise ValueError("seat must be an integer")
        with self._lock:
            settings = self._settings
            if settings is None:
                raise SpeechError("speech is turned off")
            voice = settings["voices"][seat % len(settings["voices"])]
        text = text.strip()[:MAX_TEXT]
        key = (text, voice)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        started = time.monotonic()
        if not self._slots.acquire(timeout=max(0.0, TIMEOUT - (time.monotonic() - started))):
            raise SpeechError("the speech server is busy")
        try:
            budget = max(1.0, TIMEOUT - (time.monotonic() - started))
            sound, ctype = self._request(settings, text, voice, budget)
        except SpeechError:
            raise
        except Exception:  # never the raw answer, never the address
            raise SpeechError("the speech server did not answer") from None
        finally:
            self._slots.release()
        with self._lock:
            self._cache[key] = (sound, ctype)
            while len(self._cache) > MAX_SOUNDS:
                self._cache.popitem(last=False)
        return sound, ctype

    def _request(self, settings: dict, text: str, voice: str, budget: float) -> tuple[bytes, str]:
        """One POST to the speech server: a sound, or SpeechError."""
        return _post_speech_request(settings["url"], settings["model"], text, voice,
                                    settings.get("key"), budget)

    # -- the private file -------------------------------------------------------------------

    @property
    def _path(self) -> str:
        return os.path.join(self.folder, "speech.json")

    def _load(self) -> dict | None:
        """The settings, or None: a missing or damaged file simply means speech is off."""
        try:
            with open(self._path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return None
            url, model, voices, key = data.get("url"), data.get("model"), data.get("voices"), data.get("key")
            if (not isinstance(url, str) or not isinstance(model, str)
                    or not isinstance(voices, list) or not voices
                    or not all(isinstance(v, str) and v for v in voices)
                    or (key is not None and not isinstance(key, str))):
                return None
            return {"url": url, "model": model, "voices": voices, "key": key}
        except (OSError, ValueError):
            return None

    def _save(self, settings: dict) -> None:
        """Write a new file, then replace the old one: a crash never leaves half a setting."""
        os.makedirs(self.folder, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".speech-", suffix=".tmp", dir=self.folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, **settings}, fh, indent=1)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            if os.name == "posix":
                os.chmod(temp, 0o600)
            os.replace(temp, self._path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
