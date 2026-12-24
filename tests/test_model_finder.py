"""Tests for POST /api/models/find and llm.connect.find_models.

A small stand-in OpenAI-compatible server that behaves badly on purpose:
slow, rubbish, huge lists, redirects, and keys that must not travel.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pactbreaker.llm.connect import Offline, find_models
from pactbreaker.server import GameServer

KEY = "MKFIND-SECRET-123"


class StandIn(ThreadingHTTPServer):
    """One mode per bad behaviour; `delay` sleeps before answering."""

    daemon_threads = True

    def __init__(self, mode="ok"):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.mode = mode
        self.delay = 0.0
        self.redirect_to = None  # full URL for the "redirect" mode
        self.requests = []  # (path, {lower header: value})
        self.lock = threading.Lock()

    @property
    def url(self):
        host, port = self.server_address
        return f"http://{host}:{port}/v1"

    def stop(self):
        self.shutdown()
        self.server_close()

    def route(self, handler):
        headers = {k.lower(): v for k, v in handler.headers.items()}
        with self.lock:
            self.requests.append((handler.path, headers))
        if self.delay:
            time.sleep(self.delay)
        if handler.path == "/other/models":
            self._send(handler, 200, {"data": [{"id": "after-redirect"}]})
            return
        if not handler.path.startswith("/v1/models"):
            self._send(handler, 404, {"error": "no"})
            return
        if self.mode == "ok":
            self._send(handler, 200, {"data": [{"id": "alpha"}, {"id": "beta/gamma"}, "plain"]})
        elif self.mode == "huge":
            entries = [{"id": f"m{i}"} for i in range(250)]
            entries.insert(3, {"id": "x" * 201})  # too long: skipped
            entries.insert(4, {"id": "bad\x01name"})  # control character: skipped
            entries.insert(5, {"id": "alpha"})  # duplicate of a later cut: first wins
            entries.append({"id": 42})
            entries.append({"no_id": True})
            self._send(handler, 200, {"data": entries})
        elif self.mode == "rubbish":
            blob = b"<html>not json</html>"
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html")
            handler.send_header("Content-Length", str(len(blob)))
            handler.end_headers()
            handler.wfile.write(blob)
        elif self.mode == "no_list":
            self._send(handler, 200, {"models": [{"id": "nope"}]})
        elif self.mode == "wants_key":
            self._send(handler, 401, {"error": "key needed"})
        elif self.mode == "forbidden":
            self._send(handler, 403, {"error": "key needed"})
        elif self.mode == "not_found":
            self._send(handler, 404, {"error": "no"})
        elif self.mode == "broken":
            self._send(handler, 500, {"error": "boom"})
        elif self.mode == "redirect":
            handler.send_response(302)
            handler.send_header("Location", self.redirect_to)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        elif self.mode == "redirect_here":
            handler.send_response(302)
            handler.send_header("Location", "/other/models")
            handler.send_header("Content-Length", "0")
            handler.end_headers()
        else:  # pragma: no cover
            self._send(handler, 500, {"error": "unknown mode"})

    @staticmethod
    def _send(handler, status, obj):
        blob = json.dumps(obj).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(blob)))
        handler.end_headers()
        handler.wfile.write(blob)

    def handle_error(self, request, client_address):
        pass  # a client that hangs up mid-answer is normal here


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.route(self)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.server.route(self)


@pytest.fixture
def standin():
    server = StandIn()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield server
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


def call_find(env, body, token="__admin__", timeout=12):
    if token == "__admin__":
        token = env.admin_token
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{env.server_address[1]}/api/models/find",
        data=data, method="POST",
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


# --- direct find_models --------------------------------------------------------


def test_find_models_reads_the_list(standin):
    assert find_models(standin.url) == ["alpha", "beta/gamma", "plain"]
    assert standin.requests[-1][0] == "/v1/models"


def test_find_models_adds_v1_and_sends_key(standin):
    base = standin.url[: -len("/v1")]
    assert find_models(base, key=KEY) == ["alpha", "beta/gamma", "plain"]
    assert standin.requests[-1][1].get("authorization") == f"Bearer {KEY}"


def test_find_models_filters_and_caps_huge_lists(standin):
    standin.mode = "huge"
    names = find_models(standin.url)
    assert len(names) == 200
    assert names[:3] == ["m0", "m1", "m2"]
    assert "x" * 201 not in names and "bad\x01name" not in names
    assert names.count("alpha") == 1 and names[3] == "alpha"


def test_find_models_slow_server_times_out(standin):
    standin.delay = 2.0
    started = time.monotonic()
    with pytest.raises(Offline):
        find_models(standin.url, timeout=0.3)
    assert time.monotonic() - started < 1.5


def test_find_models_rejects_bad_addresses():
    for bad in ("ftp://127.0.0.1/v1", "127.0.0.1", "http:///v1", ""):
        with pytest.raises(ValueError):
            find_models(bad)


# --- the endpoint ----------------------------------------------------------------


def test_find_endpoint_ok(env, standin):
    status, obj = call_find(env, {"url": standin.url})
    assert status == 200 and obj == {"models": ["alpha", "beta/gamma", "plain"]}


def test_find_endpoint_needs_admin(env, standin):
    status, obj = call_find(env, {"url": standin.url}, token=None)
    assert status == 403 and obj["error"]["code"] == "admin_required"
    assert standin.requests == []  # refused before any upstream call


def test_find_endpoint_nothing_answers(env):
    status, obj = call_find(env, {"url": "http://127.0.0.1:9/v1"})
    assert status == 502 and obj["error"]["message"] == "Nothing answers at this address"


@pytest.mark.parametrize("mode", ["rubbish", "no_list", "not_found", "broken"])
def test_find_endpoint_answers_but_no_list(env, standin, mode):
    standin.mode = mode
    status, obj = call_find(env, {"url": standin.url})
    assert status == 502
    assert obj["error"]["message"] == "This address answers, but it has no list of models"


@pytest.mark.parametrize("mode", ["wants_key", "forbidden"])
def test_find_endpoint_wants_a_key(env, standin, mode):
    standin.mode = mode
    status, obj = call_find(env, {"url": standin.url})
    assert status == 502 and obj["error"]["message"] == "This address wants a key"
    assert KEY not in json.dumps(obj)


def test_find_endpoint_huge_list_is_capped(env, standin):
    standin.mode = "huge"
    status, obj = call_find(env, {"url": standin.url})
    assert status == 200
    assert len(obj["models"]) == 200
    assert obj["models"][:3] == ["m0", "m1", "m2"]


def test_find_endpoint_slow_server_is_capped_at_eight_seconds(env, standin):
    standin.delay = 10.0
    started = time.monotonic()
    status, obj = call_find(env, {"url": standin.url}, timeout=14)
    elapsed = time.monotonic() - started
    assert status == 502 and obj["error"]["message"] == "Nothing answers at this address"
    assert 7.0 <= elapsed < 12.0


def test_find_endpoint_redirect_to_another_address_keeps_the_key(env, standin):
    target = StandIn()
    thread = threading.Thread(target=target.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        standin.mode = "redirect"
        standin.redirect_to = target.url + "/models"
        status, obj = call_find(env, {"url": standin.url, "key": KEY})
        assert status == 200 and obj == {"models": ["alpha", "beta/gamma", "plain"]}
        assert standin.requests[-1][1].get("authorization") == f"Bearer {KEY}"
        assert "authorization" not in target.requests[-1][1]  # the key must not go there
        assert KEY not in json.dumps(obj)
    finally:
        target.stop()


def test_find_endpoint_redirect_on_the_same_address_keeps_the_key(standin, env):
    standin.mode = "redirect_here"
    status, obj = call_find(env, {"url": standin.url, "key": KEY})
    assert status == 200 and obj == {"models": ["after-redirect"]}
    assert standin.requests[-1][1].get("authorization") == f"Bearer {KEY}"


@pytest.mark.parametrize("url", ["ftp://127.0.0.1/v1", "http:///v1", ""])
def test_find_endpoint_bad_address_is_a_clean_400(env, url):
    status, obj = call_find(env, {"url": url, "key": KEY})
    assert status == 400
    assert KEY not in json.dumps(obj)


def test_find_endpoint_key_never_in_answer_or_log(env, standin):
    standin.mode = "wants_key"
    status, obj = call_find(env, {"url": standin.url, "key": KEY})
    assert status == 502
    assert KEY not in json.dumps(obj)
    assert KEY not in "\n".join(env.log_lines)
