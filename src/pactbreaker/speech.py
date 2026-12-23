"""Spoken messages: read words aloud through an OpenAI-compatible speech server.

The settings (address, model, voices and the key) live in one private JSON file, like the model
book; the key is never given out and never ends up in an error. One voice per seat: the seat
number modulo the list of voices. A down, slow or nonsense speech server raises SpeechError,
whose text carries no address, no key and no raw answer.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

MAX_TEXT = 600               # characters sent to the speech server, never more
MAX_BYTES = 10 * 1024 * 1024  # one answer may be at most 10 MB
TIMEOUT = 30.0               # seconds for the whole say(): queueing plus the request (a server that falls silent: up to twice)
MAX_SOUNDS = 100             # the last sounds kept in memory, by (text, voice)
MAX_PARALLEL = 2             # requests to the speech server at the same time
_SPEECH_PATH = "/v1/audio/speech"


class SpeechError(Exception):
    """The speech server did not give a sound. The text is safe to show: no address, no key."""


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
        url = settings["url"] + _SPEECH_PATH
        body = json.dumps({"model": settings["model"], "input": text, "voice": voice,
                           "response_format": "wav"}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "audio/wav"}
        if settings.get("key"):
            headers["Authorization"] = "Bearer " + settings["key"]
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=budget) as response:
                ctype = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                deadline = time.monotonic() + budget
                raw = b""
                while len(raw) <= MAX_BYTES and (piece := response.read1(65536)):  # a slow drip must not hold the place for ever
                    raw += piece
                    if time.monotonic() > deadline:
                        raise SpeechError("the speech server is too slow")
        except urllib.error.HTTPError as error:
            error.read(4096)  # let the connection settle; the answer itself is never shown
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
