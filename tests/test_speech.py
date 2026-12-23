"""Tests for pactbreaker.speech and the speech calls of the server.

A small fake speech server (http.server in a thread) answers the OpenAI-compatible
/v1/audio/speech call; the unit tests check voices, limits, the cache and clean failures,
the integration tests check the server routes over real HTTP with a hand-built record.
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import shutil
import tempfile
import socket
import threading
import time
import types
import urllib.parse

import pytest
from hypothesis import given, settings as hsettings
from hypothesis import strategies as st

from pactbreaker import speech
from pactbreaker.model import Phase
from pactbreaker.server import GameRecord, GameServer

WAV = b"RIFFxxxxWAVEfmt " + b"\x00" * 16


# --- the fake speech server ------------------------------------------------------------------

class _FakeSpeech:
    """An OpenAI-compatible speech server: one wav per request, with knobs for the bad cases."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.delay = 0.0
        self.status = 200
        self.body: bytes | None = None       # None: the default wav
        self.ctype = "audio/wav"
        self.big = 0                          # send this many bytes instead
        self.in_flight = 0
        self.max_in_flight = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                inside = [1]

                def leave():
                    with outer._cv:
                        outer.in_flight -= inside[0]
                        inside[0] = 0

                with outer._cv:
                    outer.in_flight += 1
                    outer.max_in_flight = max(outer.max_in_flight, outer.in_flight)
                try:
                    if outer.delay:
                        time.sleep(outer.delay)
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length)
                    try:
                        sent = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        sent = None
                    with outer._cv:
                        outer.requests.append({"path": self.path, "sent": sent,
                                               "auth": self.headers.get("Authorization")})
                    if outer.status != 200:
                        self.send_response(outer.status)
                        self.end_headers()
                        return
                    body = b"\x00" * outer.big if outer.big else (outer.body if outer.body is not None else WAV)
                    ctype = outer.ctype
                    if outer.body is not None and outer.big == 0 and body.startswith(b"{"):
                        ctype = "application/json"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    leave()  # before the last bytes: once the client has them it may rightly start the next request
                    self.wfile.write(body)
                finally:
                    leave()

        Handler.outer = outer
        self._cv = threading.Lock()
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02},
                                       daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def count(self) -> int:
        with self._cv:
            return len(self.requests)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def fake():
    srv = _FakeSpeech()
    try:
        yield srv
    finally:
        srv.close()


@pytest.fixture
def spk(tmp_path):
    return speech.Speaker(tmp_path / "data")


def _configure(spk, fake, voices=("v0", "v1", "v2"), key=None):
    spk.configure(fake.url, "tts-1", list(voices), key=key)


# --- unit: settings --------------------------------------------------------------------------

def test_off_until_configured(spk):
    assert spk.on() is False
    with pytest.raises(speech.SpeechError):
        spk.say("hello", 0)


def test_configure_roundtrip_and_off(spk, tmp_path):
    fake = _FakeSpeech()
    try:
        _configure(spk, fake, key="SECRETKEY")
        assert spk.on() is True
        assert os.path.exists(tmp_path / "data" / "speech.json")
        assert "SECRETKEY" not in repr(spk)
    finally:
        fake.close()
    again = speech.Speaker(tmp_path / "data")
    assert again.on() is True
    again.off()
    assert again.on() is False
    assert not (tmp_path / "data" / "speech.json").exists()


@pytest.mark.parametrize("url,model,voices,key", [
    ("ftp://x", "m", ["v"], None),
    ("http://", "m", ["v"], None),
    ("http://x/a?b=1", "m", ["v"], None),
    ("https://x", "", ["v"], None),
    ("https://x", "m", [], None),
    ("https://x", "m", "v", None),
    ("https://x", "m", [""], None),
    ("https://x", "m", ["v"], ""),
])
def test_configure_rejects_odd_input(spk, url, model, voices, key):
    with pytest.raises(ValueError):
        spk.configure(url, model, voices, key=key)
    assert spk.on() is False


def test_damaged_file_is_off(spk, tmp_path):
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "speech.json").write_text("{not json", encoding="utf-8")
    assert speech.Speaker(tmp_path / "data").on() is False


# --- unit: saying -----------------------------------------------------------------------------

def test_say_sends_the_request(spk, fake):
    _configure(spk, fake)
    sound, ctype = spk.say("  hello there  ", 1)
    assert sound == WAV
    assert ctype == "audio/wav"
    req = fake.requests[0]
    assert req["path"] == "/v1/audio/speech"
    assert req["sent"] == {"model": "tts-1", "input": "hello there", "voice": "v1",
                           "response_format": "wav"}
    assert req["auth"] is None


def test_key_goes_as_bearer_and_nowhere_else(spk, fake):
    _configure(spk, fake, key="SECRETKEY")
    spk.say("hi", 0)
    assert fake.requests[0]["auth"] == "Bearer SECRETKEY"
    assert "SECRETKEY" not in json.dumps({"on": spk.on()})


def test_voice_is_seat_modulo_list(spk, fake):
    _configure(spk, fake, voices=("a", "b", "c"))
    for seat, voice in ((0, "a"), (1, "b"), (2, "c"), (3, "a"), (7, "b"), (-1, "c")):
        spk.say(f"t{seat}", seat)
    assert [r["sent"]["voice"] for r in fake.requests] == ["a", "b", "c", "a", "b", "c"]


def test_text_is_cut_at_600(spk, fake):
    _configure(spk, fake)
    spk.say("x" * 700, 0)
    assert len(fake.requests[0]["sent"]["input"]) == 600


def test_cache_answers_without_a_request(spk, fake):
    _configure(spk, fake)
    first = spk.say("same", 0)
    second = spk.say("same", 0)
    assert first == second
    assert fake.count() == 1
    spk.say("same", 1)  # another voice: another request
    assert fake.count() == 2


def test_cache_keeps_the_last_100(spk, fake):
    _configure(spk, fake)
    for i in range(105):
        spk.say(f"t{i}", 0)
    assert fake.count() == 105
    assert len(spk._cache) == 100
    spk.say("t104", 0)  # still there
    assert fake.count() == 105


@pytest.mark.parametrize("text,seat", [("", 0), ("   ", 0), (None, 0), (5, 0), ("hi", None), ("hi", True), ("hi", 1.5)])
def test_say_checks_its_arguments(spk, fake, text, seat):
    _configure(spk, fake)
    with pytest.raises(ValueError):
        spk.say(text, seat)


@pytest.mark.parametrize("status,body,ctype,needle", [
    (500, None, "audio/wav", "did not answer"),
    (404, None, "text/html", "did not answer"),
    (200, b"", "audio/wav", "sent nothing"),
    (200, b'{"error": "no"}', "application/json", "nonsense"),
])
def test_nonsense_answers_are_clean(spk, fake, status, body, ctype, needle):
    _configure(spk, fake)
    fake.status, fake.body, fake.ctype = status, body, ctype
    with pytest.raises(speech.SpeechError) as caught:
        spk.say("hi", 0)
    assert needle in str(caught.value)
    assert fake.url not in str(caught.value)  # never the address


def test_too_big_answers_are_refused(spk, fake):
    _configure(spk, fake)
    fake.big = speech.MAX_BYTES + 1
    with pytest.raises(speech.SpeechError, match="too much"):
        spk.say("hi", 0)


def test_a_down_server_is_clean(spk, fake):
    _configure(spk, fake)
    fake.close()
    with pytest.raises(speech.SpeechError) as caught:
        spk.say("hi", 0)
    assert "127.0.0.1" not in str(caught.value)
    assert str(fake.port) not in str(caught.value)


def test_a_slow_server_times_out(spk, fake, monkeypatch):
    _configure(spk, fake)
    fake.delay = 2.0
    monkeypatch.setattr(speech, "TIMEOUT", 0.4)
    started = time.monotonic()
    with pytest.raises(speech.SpeechError):
        spk.say("hi", 0)
    assert time.monotonic() - started < 10  # never the full 30 s in the test


def test_two_requests_at_a_time(spk, fake):
    _configure(spk, fake)
    fake.delay = 0.3
    errors = []

    def run(i):
        try:
            spk.say(f"t{i}", 0)
        except Exception as error:  # pragma: no cover - the fake always answers
            errors.append(error)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors
    assert fake.max_in_flight <= 2


# --- integration: the server routes ------------------------------------------------------------

def _ev(no, type_, data, visible_to=None):
    return {"no": no, "round": 1, "turn_no": 1, "seat": 0, "type": type_, "data": data,
            "visible_to": visible_to}


EVENTS = [
    _ev(1, "turn_started", {"armies_due": 5}),
    _ev(2, "message", {"id": 1, "from": 0, "to": 1, "text": "MKPRIVATE"}, [0, 1]),
    _ev(3, "placed", {"placements": []}),
    _ev(4, "message", {"id": 2, "from": 2, "to": 0, "text": "MKPUBLIC"}),
    _ev(5, "reply", {"id": 1, "from": 1, "to": 0, "text": None}, [0, 1]),
    _ev(6, "offer", {"id": 3, "from": 0, "to": 2, "text": "MKOFFER"}, [0, 2]),
]


class _FakeRunner:
    def __init__(self, game):
        self.game = game

    def read(self, look):
        return look(self.game)


@pytest.fixture
def game_env(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    game = types.SimpleNamespace(events=[dict(e) for e in EVENTS],
                                 state=types.SimpleNamespace(players=[0, 1, 2], phase=Phase.PLACEMENT))
    record = GameRecord(id="g1", game=game, runner=_FakeRunner(game), host_token="HOSTTOK",
                        seat_tokens={0: "SEATTOK0", 1: "SEATTOK1", 2: "SEATTOK2"},
                        seats=[{"seat": s, "kind": "person"} for s in (0, 1, 2)], open_minds=False)
    with httpd.lock:
        httpd._games.append(record)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield httpd, record
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _call(env, method, path, body=None, token=None):
    httpd, _ = env
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    raw = json.dumps(body) if body is not None else None
    conn.request(method, path, body=raw, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, resp.getheader("Content-Type"), data


def _admin_configure(env, fake, key=None):
    httpd, _ = env
    body = {"url": fake.url, "model": "tts-1", "voices": ["v0", "v1", "v2"]}
    if key:
        body["key"] = key
    return _call(env, "POST", "/api/speech", body, token=httpd.admin_token)


def test_get_speech_reports_on(game_env):
    status, _, data = _call(game_env, "GET", "/api/speech")
    assert (status, json.loads(data)) == (200, {"on": False})


def test_post_speech_needs_admin(game_env, fake):
    status, _, data = _call(game_env, "POST", "/api/speech", {"url": fake.url, "model": "m"})
    assert status == 403
    status, _, _ = _admin_configure(game_env, fake)
    assert status == 200
    assert _call(game_env, "GET", "/api/speech")[2] == b'{"on": true}'
    status, _, data = _call(game_env, "POST", "/api/speech", {"off": True}, token=game_env[0].admin_token)
    assert (status, json.loads(data)) == (200, {"on": False})


def test_speech_needs_a_token(game_env, fake):
    _admin_configure(game_env, fake)
    status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2})
    assert status == 403


def test_off_server_gives_404(game_env, fake):
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2}, token="SEATTOK0")
    assert (status, json.loads(data)["error"]["code"]) == (404, "speech_off")


def test_seat_hears_its_own_numbering(game_env, fake):
    _admin_configure(game_env, fake)
    status, ctype, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2}, token="SEATTOK0")
    assert status == 200 and ctype == "audio/wav" and data == WAV
    assert fake.requests[0]["sent"]["input"] == "MKPRIVATE"
    assert fake.requests[0]["sent"]["voice"] == "v0"  # seat 0 spoke
    # seat 1's own numbering: the private message is 2 as well, the public message is 4
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 4}, token="SEATTOK1")
    assert status == 200 and data == WAV
    assert fake.requests[1]["sent"]["input"] == "MKPUBLIC"
    assert fake.requests[1]["sent"]["voice"] == "v2"  # seat 2 spoke


def test_a_seat_cannot_ask_for_what_it_cannot_see(game_env, fake):
    _admin_configure(game_env, fake)
    # seat 2: no 2 is "placed" for it, the private message is out of its view
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2}, token="SEATTOK2")
    assert (status, json.loads(data)["error"]["code"]) == (404, "no_such_message")
    # the host sees public events only, numbered for it: no 3 is the public message
    status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", {"no": 3}, token="HOSTTOK")
    assert status == 200
    assert fake.requests[-1]["sent"]["input"] == "MKPUBLIC"


def test_reply_without_words_and_odd_numbers(game_env, fake):
    _admin_configure(game_env, fake)
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 5}, token="SEATTOK0")
    assert (status, json.loads(data)["error"]["code"]) == (404, "no_such_message")  # reply, text null
    for no in (7, 99):
        status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": no}, token="SEATTOK0")
        assert status == 404
    for bad in ({"no": 0}, {"no": "x"}, {}):
        status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", bad, token="SEATTOK0")
        assert status == 400


def test_a_dead_speech_server_gives_502_without_the_address(game_env):
    dead = _FakeSpeech()
    port = dead.port
    dead.close()
    status, _, data = _admin_configure(game_env, types.SimpleNamespace(url=f"http://127.0.0.1:{port}"))
    assert status == 200
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2}, token="SEATTOK0")
    assert status == 502
    assert str(port) not in data.decode("utf-8")
    assert b"127.0.0.1" not in data


def test_minds_open_uses_the_real_numbers(game_env, fake):
    _admin_configure(game_env, fake)
    record = game_env[1]
    record.open_minds = True
    status, _, data = _call(game_env, "POST", "/api/games/g1/speech", {"no": 6}, token="SEATTOK2")
    assert status == 200
    assert fake.requests[-1]["sent"]["input"] == "MKOFFER"
    # with minds open the view shows the private message to everybody, so it can be heard too
    status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2}, token="SEATTOK2")
    assert status == 200


def test_a_wrong_address_gets_exactly_one_answer_and_the_file_lies_beside_the_others(game_env, fake):
    httpd, _ = game_env
    body = json.dumps({"url": "ftp://somewhere", "model": "m"}).encode()
    with socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5) as conn:
        conn.sendall(b"POST /api/speech HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + httpd.admin_token.encode()
                     + b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        answer = b""
        while piece := conn.recv(4096):
            answer += piece
    assert answer.count(b"HTTP/1.1") == 1 and b" 400 " in answer
    _admin_configure(game_env, fake)
    assert os.path.isfile(os.path.join(httpd.data_dir, "speech.json"))


# --- odd inputs -------------------------------------------------------------------------------

def test_url_with_spaces_is_refused(spk):
    with pytest.raises(ValueError):
        spk.configure("http://x y", "m", ["v"])
    with pytest.raises(ValueError):
        spk.configure("http://x\ny", "m", ["v"])


@pytest.mark.parametrize("text", ["x" * 599, "x" * 600, "x" * 601, "zeile\nzeile", "emoji \U0001F600 \u4f60\u597d", "  lead and trail  "])
def test_texts_of_odd_shapes(spk, fake, text):
    _configure(spk, fake)
    spk.say(text, 0)
    sent = fake.requests[-1]["sent"]["input"]
    assert sent == text.strip()[:600]


def test_from_that_is_not_a_number_uses_voice_zero(game_env, fake):
    _admin_configure(game_env, fake)
    record = game_env[1]
    record.game.events.append({"no": 7, "round": 1, "turn_no": 1, "seat": 0, "type": "message",
                               "data": {"id": 9, "from": "2", "to": 0, "text": "ODDFROM"},
                               "visible_to": None})
    record.open_minds = True
    status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", {"no": 7}, token="SEATTOK0")
    assert status == 200
    assert fake.requests[-1]["sent"]["voice"] == "v0"


def test_number_as_a_float_is_refused(game_env, fake):
    _admin_configure(game_env, fake)
    status, _, _ = _call(game_env, "POST", "/api/games/g1/speech", {"no": 2.0}, token="SEATTOK0")
    assert status == 400


@given(st.text(min_size=1, max_size=900), st.integers(min_value=-60, max_value=60))
@hsettings(max_examples=30, deadline=None)
def test_say_is_bounded_for_any_text_and_seat(text, seat):
    fake = _FakeSpeech()
    folder = tempfile.mkdtemp()
    try:
        speaker = speech.Speaker(folder)
        speaker.configure(fake.url, "m", ["a", "b", "c"])
        if not text.strip():
            with pytest.raises(ValueError):
                speaker.say(text, seat)
            return
        sound, ctype = speaker.say(text, seat)
        assert sound == WAV and ctype == "audio/wav"
        sent = fake.requests[-1]["sent"]
        assert sent["input"] == text.strip()[:600]
        assert sent["voice"] == ["a", "b", "c"][seat % 3]
    finally:
        fake.close()
        shutil.rmtree(folder, ignore_errors=True)
