"""Tests for POST /api/speech/find, POST /api/speech/try and the admin view of
GET /api/speech: a fake speech program that answers badly on purpose.

The fake answers /v1/models and /v1/audio/voices and /v1/audio/speech. Modes
cover found, no voice list, two models, slow, wrong and evil answers; the key
must never appear in an answer or in the server log.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pactbreaker import speech
from pactbreaker.llm.connect import ConnectError, NoModelList
from pactbreaker.server import GameServer

pytestmark = pytest.mark.timeout(15)

KEY = "SPEECH-FIND-SECRET-42"
WAV = b"RIFFxxxxWAVEfmt " + b"\x00" * 16


class FakeSpeech:
    """An OpenAI-compatible speech program with knobs for the bad cases."""

    def __init__(self):
        self.mode = "ok"
        self.delay = 0.0            # every answer
        self.voices_delay = 0.0     # only /v1/audio/voices
        self.requests = []          # (path, {lower header: value}, parsed body)
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, status, obj=None, raw=None, ctype="application/json"):
                blob = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

            def _route(self):
                headers = {k.lower(): v for k, v in self.headers.items()}
                sent = None
                if self.command == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length:
                        try:
                            sent = json.loads(self.rfile.read(length).decode("utf-8"))
                        except ValueError:
                            sent = None
                with outer.lock:
                    outer.requests.append((self.path, headers, sent))
                if outer.voices_delay and self.path.startswith("/v1/audio/voices"):
                    time.sleep(outer.voices_delay)
                elif outer.delay:
                    time.sleep(outer.delay)
                if self.path == "/v1/models":
                    if outer.mode == "models_rubbish":
                        self._send(200, raw=b"<html>not json</html>", ctype="text/html")
                    elif outer.mode == "models_deep":
                        self._send(200, raw=b"[" * 5000 + b"]" * 5000)
                    elif outer.mode == "wants_key":
                        self._send(401, {"error": "key needed"})
                    else:
                        self._send(200, {"data": [{"id": "tts-1"}, {"id": "tts-2"}]})
                elif self.path == "/v1/audio/voices":
                    if outer.mode == "no_voices":
                        self._send(404, {"error": "no such list"})
                    elif outer.mode == "voices_plain":
                        self._send(200, ["alloy", "echo", "nova"])
                    elif outer.mode == "voices_rubbish":
                        self._send(200, raw=b"<html>not json</html>", ctype="text/html")
                    elif outer.mode == "voices_deep":
                        self._send(200, raw=b"[" * 5000 + b"]" * 5000)
                    elif outer.mode == "voices_evil":
                        self._send(200, {"voices": [
                            {"id": "a", "name": "Alloy"},
                            {"id": "b", "name": "<script>alert(1)</script>"},
                            {"id": "c", "name": "bad\x01name"},
                            {"id": "d", "name": "x" * 61},
                            {"id": "e"},                       # id only: used as the name
                            {"id": "a", "name": "Alloy"},     # duplicate
                            {"id": "f", "name": ""},
                            42,
                            {"no_name": True},
                        ]})
                    elif outer.mode == "voices_huge":
                        self._send(200, {"voices": [{"id": str(i), "name": f"voice-{i}"}
                                                     for i in range(10000)]})
                    else:
                        self._send(200, {"voices": [{"id": "a", "name": "Alloy"},
                                                     {"id": "b", "name": "Echo"},
                                                     {"id": "c", "name": "Nova"}]})
                elif self.path == "/v1/audio/speech":
                    if outer.mode == "try_rubbish":
                        self._send(200, {"error": "no"}, ctype="application/json")
                    elif outer.mode == "try_broken":
                        self._send(500, {"error": "boom"})
                    else:
                        self._send(200, raw=WAV, ctype="audio/wav")
                else:
                    self._send(404, {"error": "no"})

            def do_GET(self):
                self._route()

            def do_POST(self):
                self._route()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.httpd.server_address
        return f"http://{host}:{port}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def fake():
    server = FakeSpeech()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def env(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def call(env, path, body=None, token="__admin__", raw=False):
    if token == "__admin__":
        token = env.admin_token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{env.server_address[1]}{path}", data=data, method="POST",
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=14) as resp:
            payload = resp.read()
            return resp.status, (payload if raw else json.loads(payload)), resp.getheader("Content-Type")
    except urllib.error.HTTPError as error:
        payload = error.read()
        return error.code, (payload if raw else json.loads(payload)), error.getheader("Content-Type")


def call_get(env, path, token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{env.server_address[1]}{path}",
                                 headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


# --- direct find_speech ---------------------------------------------------------

def test_find_speech_reads_models_and_voices(fake):
    assert speech.find_speech(fake.url) == {
        "url": fake.url, "models": ["tts-1", "tts-2"], "voices": ["Alloy", "Echo", "Nova"]}
    assert [r[0] for r in fake.requests] == ["/v1/models", "/v1/audio/voices"]


def test_find_speech_cuts_suffixes_and_adds_scheme(fake):
    assert speech.find_speech(fake.url + "/v1")["url"] == fake.url
    assert speech.find_speech(fake.url + "/v1/audio/speech/")["url"] == fake.url
    host, port = fake.httpd.server_address
    assert speech.find_speech(f"{host}:{port}")["url"] == fake.url


def test_find_speech_sends_the_key_to_both_lists(fake):
    speech.find_speech(fake.url, key=KEY)
    assert [r[1].get("authorization") for r in fake.requests] == [f"Bearer {KEY}"] * 2


@pytest.mark.parametrize("bad", ["ftp://127.0.0.1", "127.0.0.1:abc", "", "http://", "http://x y"])
def test_find_speech_rejects_bad_addresses(bad):
    with pytest.raises(ValueError):
        speech.find_speech(bad)


def test_find_speech_slow_voices_give_no_voices_but_keep_models(fake):
    fake.voices_delay = 2.0
    started = time.monotonic()
    found = speech.find_speech(fake.url, timeout=0.4)
    assert found["models"] == ["tts-1", "tts-2"] and found["voices"] == []
    assert time.monotonic() - started < 1.5


def test_find_speech_slow_models_raise(fake):
    fake.delay = 2.0
    started = time.monotonic()
    with pytest.raises(ConnectError):
        speech.find_speech(fake.url, timeout=0.3)
    assert time.monotonic() - started < 1.5


# --- POST /api/speech/find ------------------------------------------------------

def test_find_endpoint_found(fake, env):
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200
    assert obj == {"url": fake.url, "models": ["tts-1", "tts-2"], "voices": ["Alloy", "Echo", "Nova"]}


def test_find_endpoint_host_and_port_only(fake, env):
    host, port = fake.httpd.server_address
    status, obj, _ = call(env, "/api/speech/find", {"url": f"{host}:{port}/v1/audio/speech"})
    assert status == 200 and obj["url"] == fake.url


def test_find_endpoint_needs_admin(fake, env):
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url}, token=None)
    assert status == 403 and obj["error"]["code"] == "admin_required"
    assert fake.requests == []


def test_find_endpoint_no_voice_list_is_empty_not_an_error(fake, env):
    fake.mode = "no_voices"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and obj["models"] == ["tts-1", "tts-2"] and obj["voices"] == []


def test_find_endpoint_plain_name_voice_list(fake, env):
    fake.mode = "voices_plain"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and obj["voices"] == ["alloy", "echo", "nova"]


def test_find_endpoint_evil_names_are_filtered(fake, env):
    fake.mode = "voices_evil"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and obj["voices"] == ["Alloy", "e"]
    assert "<script>" not in json.dumps(obj)


def test_find_endpoint_huge_voice_list_is_capped(fake, env):
    fake.mode = "voices_huge"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and len(obj["voices"]) == 100 and obj["voices"][-1] == "voice-99"


@pytest.mark.parametrize("mode", ["models_rubbish"])
def test_find_endpoint_bad_model_list_is_a_clean_502(fake, env, mode):
    fake.mode = mode
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 502 and obj["error"]["message"] == "This address answers, but it has no list of models"


def test_find_endpoint_deeply_nested_answer_never_harms(fake, env):
    fake.mode = "models_deep"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and obj["models"] == []  # no list of models in it, and no crash


@pytest.mark.parametrize("mode", ["voices_rubbish", "voices_deep"])
def test_find_endpoint_bad_voice_list_is_empty(fake, env, mode):
    fake.mode = mode
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 200 and obj["voices"] == []


def test_find_endpoint_wants_a_key(fake, env):
    fake.mode = "wants_key"
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url, "key": KEY})
    assert status == 502 and obj["error"]["message"] == "This address wants a key"
    assert KEY not in json.dumps(obj)
    assert KEY not in "\n".join(env.log_lines)


def test_find_endpoint_nothing_answers(env):
    status, obj, _ = call(env, "/api/speech/find", {"url": "http://127.0.0.1:9"})
    assert status == 502 and obj["error"]["message"] == "Nothing answers at this address"


@pytest.mark.parametrize("url", ["ftp://127.0.0.1", "http://", ""])
def test_find_endpoint_bad_address_is_a_clean_400(env, url):
    status, obj, _ = call(env, "/api/speech/find", {"url": url, "key": KEY})
    assert status == 400 and KEY not in json.dumps(obj)


def test_find_endpoint_slow_server_is_capped(fake, env):
    fake.delay = 10.0
    started = time.monotonic()
    status, obj, _ = call(env, "/api/speech/find", {"url": fake.url})
    assert status == 502 and obj["error"]["message"] == "Nothing answers at this address"
    assert 7.0 <= time.monotonic() - started < 12.0


# --- POST /api/speech/try -------------------------------------------------------

def test_try_endpoint_says_the_default_sentence(fake, env):
    status, payload, ctype = call(env, "/api/speech/try",
                                  {"url": fake.url, "model": "tts-1", "voice": "Alloy"}, raw=True)
    assert status == 200 and payload == WAV and ctype == "audio/wav"
    path, headers, sent = fake.requests[0]
    assert path == "/v1/audio/speech" and "authorization" not in headers
    assert sent == {"model": "tts-1", "input": speech.DEFAULT_TRY_TEXT, "voice": "Alloy",
                    "response_format": "wav"}
    assert env.speaker.on() is False  # nothing was saved


def test_try_endpoint_sends_key_and_custom_text(fake, env):
    status, _, _ = call(env, "/api/speech/try",
                        {"url": fake.url + "/v1", "model": "tts-2", "voice": "Echo",
                         "key": KEY, "text": "  A short line.  "}, raw=True)
    assert status == 200
    path, headers, sent = fake.requests[0]
    assert path == "/v1/audio/speech" and headers.get("authorization") == f"Bearer {KEY}"
    assert sent["input"] == "A short line." and sent["voice"] == "Echo"


def test_try_endpoint_needs_admin(fake, env):
    status, _, _ = call(env, "/api/speech/try", {"url": fake.url, "model": "m", "voice": "v"},
                        token=None, raw=True)
    assert status == 403 and fake.requests == []


@pytest.mark.parametrize("body", ["empty", "url_only", "no_voice", "bad_url", "bad_text"])
def test_try_endpoint_bad_shape_is_400(fake, env, body):
    bodies = {
        "empty": {},
        "url_only": {"url": fake.url},
        "no_voice": {"url": fake.url, "model": "m"},
        "bad_url": {"url": "ftp://x", "model": "m", "voice": "v"},
        "bad_text": {"url": fake.url, "model": "m", "voice": "v", "text": 5},
    }
    status, _, _ = call(env, "/api/speech/try", bodies[body], raw=True)
    assert status == 400


@pytest.mark.parametrize("mode", ["try_rubbish", "try_broken"])
def test_try_endpoint_bad_answers_are_plain_502(fake, env, mode):
    fake.mode = mode
    status, obj, _ = call(env, "/api/speech/try",
                          {"url": fake.url, "model": "m", "voice": "v", "key": KEY})
    assert status == 502 and obj["error"]["code"] == "speech_failed"
    assert KEY not in json.dumps(obj) and fake.url not in json.dumps(obj)


def test_try_endpoint_dead_server_is_a_clean_502(env):
    status, obj, _ = call(env, "/api/speech/try", {"url": "http://127.0.0.1:9", "model": "m", "voice": "v"})
    assert status == 502 and "127.0.0.1" not in json.dumps(obj)


def test_try_say_cuts_long_text_and_checks_its_arguments(fake):
    speech.try_say(fake.url, "m", "v", text="x" * 700)
    assert len(fake.requests[0][2]["input"]) == speech.MAX_TEXT
    with pytest.raises(ValueError):
        speech.try_say(fake.url, "", "v")
    fake.delay = 1.0
    with pytest.raises(speech.SpeechError):
        speech.try_say(fake.url, "m", "v", timeout=0.2)


# --- GET /api/speech and saving with a key --------------------------------------

def _save(env, body):
    return call(env, "/api/speech", body)


def test_get_speech_admin_sees_details_but_never_the_key(fake, env):
    assert _save(env, {"url": fake.url, "model": "tts-1", "voices": ["Alloy"], "key": KEY})[0] == 200
    status, obj = call_get(env, "/api/speech", token=env.admin_token)
    assert status == 200
    assert obj == {"on": True, "url": fake.url, "model": "tts-1", "voices": ["Alloy"], "has_key": True}
    assert KEY not in json.dumps(obj)
    status, obj = call_get(env, "/api/speech")
    assert (status, obj) == (200, {"on": True})


def test_get_speech_admin_sees_off_without_details(env):
    status, obj = call_get(env, "/api/speech", token=env.admin_token)
    assert (status, obj) == (200, {"on": False})


def _saved_key(env):
    with open(f"{env.data_dir}/speech.json", encoding="utf-8") as fh:
        return json.load(fh).get("key")


def test_save_without_key_keeps_it_for_the_same_address_only(fake, env):
    other = FakeSpeech()
    try:
        assert _save(env, {"url": fake.url, "model": "m", "voices": ["v"], "key": KEY})[0] == 200
        assert _saved_key(env) == KEY
        # same address, no key typed: the old key stays
        assert _save(env, {"url": fake.url + "/v1", "model": "m", "voices": ["v"]})[0] == 200
        assert _saved_key(env) == KEY
        # a new address, no key typed: the old key is forgotten
        assert _save(env, {"url": other.url, "model": "m", "voices": ["v"]})[0] == 200
        assert _saved_key(env) is None
        assert call_get(env, "/api/speech", token=env.admin_token)[1]["has_key"] is False
    finally:
        other.stop()
