"""Tests for pactbreaker.models: the model book, against a small scripted http.server."""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings as hsettings, strategies as st

from pactbreaker.llm.connect import Budget, ChatModel, Refused
from pactbreaker.model import RuleError
from pactbreaker.models import ModelBook

MARKER = "sk-TEST-MARKER-DO-NOT-LEAK-9f3a"


# ---------------------------------------------------------------- the scripted server


def sse(obj: Any) -> bytes:
    return b"data: " + json.dumps(obj).encode("utf-8") + b"\n\n"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        srv: FakeServer = self.server  # type: ignore[attr-defined]
        with srv.lock:
            srv.requests.append(("GET", self.path, dict(self.headers), b""))
        if not self.path.endswith("/models"):
            self.send_error(404)
            return
        entry: dict[str, Any] = {"id": "test-model"}
        if srv.efforts:
            entry["reasoning"] = {"supported_efforts": srv.efforts}
        body = json.dumps({"data": [entry]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        srv: FakeServer = self.server  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with srv.lock:
            srv.requests.append(("POST", self.path, dict(self.headers), body))
        if not self.path.endswith("/chat/completions"):
            self.send_error(404)
            return
        if srv.status != 200:
            payload = json.dumps({"error": {"message": "boom"}}).encode("utf-8")
            self.send_response(srv.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        with srv.lock:
            answer = srv.answers.pop(0) if srv.answers else srv.default_answer
        if srv.delay:
            time.sleep(srv.delay)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in (
            {"choices": [{"delta": {"reasoning": "thinking"}}]},
            {"choices": [{"delta": {"content": answer}}]},
            {"choices": [], "finish_reason": "stop", "usage": {"prompt_tokens": 5, "completion_tokens": 3}},
        ):
            self.wfile.write(sse(chunk))
        self.wfile.write(b"data: [DONE]\n\n")


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.answers: list[str] = []
        self.default_answer = '{"ok": true}'
        self.delay = 0.0
        self.status = 200
        self.efforts: list[str] | None = ["low", "medium", "high", "xhigh"]
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []


@pytest.fixture
def srv():
    server = FakeServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def url_of(srv: FakeServer) -> str:
    return f"http://127.0.0.1:{srv.server_address[1]}"


def make_book(srv: FakeServer, tmp_path, **kw: Any) -> ModelBook:
    return ModelBook(tmp_path / "models.json", **kw)


def add_model(book: ModelBook, srv: FakeServer, **kw: Any) -> str:
    return book.add("Test model", url_of(srv), "test-model", key=MARKER, **kw)


# the seven answers a full test run needs: format, five boards, one more format question
GOOD_ANSWERS = [
    '{"ok": true}',
    '{"from": 1, "to": 2}',    # board 1: the only legal attack
    '{"from": 10, "to": 11}',  # board 2
    '{"from": 20, "to": 21}',  # board 3
    '{"from": 30, "to": 31}',  # board 4
    '{"from": 40, "to": 42}',  # board 5: empty land is allowed
    '{"ok": true}',
]


# ---------------------------------------------------------------- adding, listing, removing


def test_add_and_list(srv, tmp_path):
    book = make_book(srv, tmp_path)
    model_id = add_model(book, srv)
    assert len(model_id) == 32 and int(model_id, 16) >= 0
    listed = book.list()
    assert len(listed) == 1
    assert listed[0] == {
        "id": model_id,
        "name": "Test model",
        "url": url_of(srv),
        "model": "test-model",
        "effort": "xhigh",
        "slots": 1,
        "cloud": False,
        "has_key": True,
    }
    assert MARKER not in json.dumps(listed)


def test_list_without_key(srv, tmp_path):
    book = make_book(srv, tmp_path)
    book.add("No key", url_of(srv), "test-model")
    assert book.list()[0]["has_key"] is False


@pytest.mark.parametrize(
    "kw",
    [
        {"name": ""},
        {"name": "   "},
        {"url": "ftp://x.test"},
        {"url": ""},
        {"model": ""},
        {"key": ""},
        {"effort": "bogus"},
        {"slots": 0},
        {"slots": True},
        {"cloud": "yes"},
    ],
)
def test_add_validation(srv, tmp_path, kw):
    book = make_book(srv, tmp_path)
    args = {"name": "x", "url": url_of(srv), "model": "test-model"}
    args.update(kw)
    with pytest.raises(ValueError):
        book.add(**args)


def test_remove(srv, tmp_path):
    book = make_book(srv, tmp_path)
    model_id = add_model(book, srv)
    book.remove(model_id)
    assert book.list() == []
    with pytest.raises(RuleError) as excinfo:
        book.remove(model_id)
    assert excinfo.value.code == "unknown_model"
    assert MARKER not in str(excinfo.value)


def test_unknown_ids_raise(srv, tmp_path):
    book = make_book(srv, tmp_path)
    for call in (lambda: book.open("nope"), lambda: book.remove("nope"), lambda: book.test("nope")):
        with pytest.raises(RuleError) as excinfo:
            call()
        assert excinfo.value.code == "unknown_model"


def test_persistence(srv, tmp_path):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    model_id = add_model(book, srv)
    again = ModelBook(path)
    assert again.list() == book.list()
    chat = again.open(model_id)
    assert isinstance(chat, ChatModel)
    assert chat.key == MARKER
    assert chat.model == "test-model"
    assert chat.effort == "xhigh"
    assert chat.slots == 1
    assert chat.url == url_of(srv) + "/v1"


def test_open_effort_override(srv, tmp_path):
    book = make_book(srv, tmp_path)
    model_id = book.add("x", url_of(srv), "test-model", effort="low")
    assert book.open(model_id, effort="medium").effort == "medium"
    assert book.open(model_id).effort == "low"


def test_repr_hides_key(srv, tmp_path):
    book = make_book(srv, tmp_path)
    add_model(book, srv)
    assert MARKER not in repr(book)
    assert "models.json" in repr(book)


# ---------------------------------------------------------------- the file itself


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX rights only")
def test_file_is_owner_only(srv, tmp_path):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    add_model(book, srv)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["models.json"]  # no temp files left


def test_corrupt_file(tmp_path):
    path = tmp_path / "models.json"
    path.write_text("not json at all", encoding="utf-8")
    with pytest.raises(RuleError) as excinfo:
        ModelBook(path)
    assert excinfo.value.code == "corrupt_book"
    path.write_text(json.dumps({"version": 2, "models": []}), encoding="utf-8")
    with pytest.raises(RuleError):
        ModelBook(path)
    path.write_text(json.dumps({"version": 1, "models": [{"id": "x"}]}), encoding="utf-8")
    with pytest.raises(RuleError):
        ModelBook(path)
    path.write_text(
        json.dumps({"version": 1, "models": [{"id": "a", "name": "n", "url": "u", "model": "m",
                                            "effort": "low", "slots": "abc", "cloud": False}]}),
        encoding="utf-8",
    )
    with pytest.raises(RuleError):
        ModelBook(path)


def test_bad_limits(tmp_path):
    with pytest.raises(ValueError):
        ModelBook("")
    with pytest.raises(ValueError):
        ModelBook(tmp_path / "m.json", test_timeout=0)
    with pytest.raises(ValueError):
        ModelBook(tmp_path / "m.json", slow_seconds=-1)


def test_timeout_defaults(tmp_path):
    book = ModelBook(tmp_path / "m.json")
    assert book.test_timeout == 600.0  # thinking models are slow by nature
    assert book.slow_seconds == 120.0


def test_name_is_trimmed(srv, tmp_path):
    book = make_book(srv, tmp_path)
    book.add("  my model  ", url_of(srv), "test-model")
    assert book.list()[0]["name"] == "my model"


def test_safe_write_leaves_one_file(srv, tmp_path):
    book = make_book(srv, tmp_path)
    for _ in range(3):
        add_model(book, srv)
    assert [p.name for p in tmp_path.iterdir()] == ["models.json"]
    assert len(book.list()) == 3


# ---------------------------------------------------------------- cloud models and budgets


def test_cloud_without_budget(srv, tmp_path):
    book = make_book(srv, tmp_path)
    mid = book.add("cloud", url_of(srv), "test-model", cloud=True)
    with pytest.raises(RuleError) as excinfo:
        book.open(mid)
    assert excinfo.value.code == "cloud_off"
    # test() brings its own Budget(10), so it works
    srv.answers = list(GOOD_ANSWERS)
    result = book.test(mid)
    assert result["verdict"] == "ready"
    assert len([p for _, p, _, _ in srv.requests if p.endswith("/chat/completions")]) == 6


def test_budget_counts_requests(srv, tmp_path):
    book = make_book(srv, tmp_path)
    mid = add_model(book, srv)
    budget = Budget(2)
    chat = book.open(mid, budget=budget)
    msg = [{"role": "user", "content": "hi"}]
    chat.ask(msg, timeout=5)
    chat.ask(msg, timeout=5)
    with pytest.raises(Refused, match="request limit"):
        chat.ask(msg, timeout=5)
    assert budget.used == 2


# ---------------------------------------------------------------- the boards and the model test


def test_legal_attack_checker():
    """Every offered pair is checked against the board; the expected legal sets are hand-made."""
    from pactbreaker.models import _POSITIONS, _legal_attack

    expected = [
        {(1, 2)},  # board 1: exactly one legal attack; 3->4 (1 army) and 1->3 (own) are tempting
        {(10, 11), (10, 12), (13, 12), (13, 14)},  # board 2: empty land counts as not yours
        {(20, 21)},  # board 3: a 2-army territory is enough, a 1-army one is not
        {(30, 31)},  # board 4: 30->32 is not a neighbour
        {(40, 41), (40, 42)},  # board 5
    ]
    assert len(_POSITIONS) == len(expected)
    for board, want in zip(_POSITIONS, expected):
        ids = [t["id"] for t in board["territories"]]
        got = {(f, t) for f in ids for t in ids if _legal_attack(board, {"from": f, "to": t})}
        assert got == want
    # junk answers are never legal
    board = _POSITIONS[0]
    for junk in (None, [], "x", {"from": True, "to": 2}, {"from": "1", "to": 2}, {"from": 999, "to": 2},
                 {"from": 1, "to": 999}, {"from": 1}, 1, True):
        assert _legal_attack(board, junk) is False


def test_extract_json_odd_inputs():
    from pactbreaker.models import _extract_json

    assert _extract_json('prefix {"choice": 2} suffix') == {"choice": 2}
    assert _extract_json('{"a": "b {c} d"}') == {"a": "b {c} d"}
    assert _extract_json('```json\n{"ok": true}\n```') == {"ok": True}
    assert _extract_json("no json here") is None
    assert _extract_json('{"unbalanced": 1') is None
    assert _extract_json("") is None
    assert _extract_json('[1, 2, 3]') is None  # only objects count


def test_ready(srv, tmp_path):
    srv.answers = list(GOOD_ANSWERS)
    book = make_book(srv, tmp_path)
    model_id = add_model(book, srv, effort="low")  # below the strongest level: one extra question
    result = book.test(model_id)
    assert result["verdict"] == "ready"
    assert result["legal"] == "5/5"
    assert result["efforts"] == ["low", "medium", "high", "xhigh"]
    assert result["seconds"] >= 0  # the measured speed is reported
    assert MARKER not in json.dumps(result)
    # the key really went to the server, and nowhere else
    assert any(h.get("Authorization") == f"Bearer {MARKER}" for _, _, h, _ in srv.requests)
    assert len([p for _, p, _, _ in srv.requests if p.endswith("/chat/completions")]) == 7


def test_progress(srv, tmp_path):
    srv.answers = list(GOOD_ANSWERS)
    book = make_book(srv, tmp_path)
    low = add_model(book, srv, effort="low")  # 1 format + 5 boards + 1 at the strongest level
    steps: list[tuple[int, int]] = []
    book.test(low, progress=lambda s, t: steps.append((s, t)))
    assert steps == [(i, 7) for i in range(1, 8)]
    high = add_model(book, srv)  # xhigh is the strongest level: no extra question
    steps.clear()
    book.test(high, progress=lambda s, t: steps.append((s, t)))
    assert steps == [(i, 6) for i in range(1, 7)]


def test_illegal_attack_is_unsuitable(srv, tmp_path):
    srv.answers = list(GOOD_ANSWERS)
    srv.answers[1] = '{"from": 3, "to": 4}'  # tempting: an enemy, but only 1 army at home
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "unsuitable"
    assert result["legal"] == "4/5"
    assert "legal move in 1 of the 5" in result["why"]


def test_every_tempting_answer_refused(srv, tmp_path):
    """One illegal answer per board: all five must fail the code check."""
    srv.answers = [
        '{"ok": true}',
        '{"from": 3, "to": 4}',   # board 1: only 1 army at home
        '{"from": 11, "to": 10}',  # board 2: attacking from an enemy territory
        '{"from": 22, "to": 21}',  # board 3: only 1 army at home
        '{"from": 30, "to": 32}',  # board 4: not a neighbour
        '{"from": 43, "to": 42}',  # board 5: 0 armies at home
        '{"ok": true}',
    ]
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "unsuitable"
    assert result["legal"] == "0/5"


def test_bad_format_is_unsuitable(srv, tmp_path):
    srv.answers = ["Sure! I will attack you.", *GOOD_ANSWERS[1:]]
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "unsuitable"
    assert "JSON format" in result["why"]
    assert result["legal"] == "5/5"


def test_json_in_code_fence_counts(srv, tmp_path):
    srv.answers = ['```json\n{"ok": true}\n```', *GOOD_ANSWERS[1:5], 'Here: {"from": 40, "to": 42}', GOOD_ANSWERS[6]]
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "ready"
    assert result["legal"] == "5/5"


def test_slow_is_flagged(srv, tmp_path):
    srv.answers = list(GOOD_ANSWERS)
    srv.delay = 0.05  # every answer takes a moment
    book = make_book(srv, tmp_path, slow_seconds=0.01)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "slow"
    assert "slow" in result["why"]
    assert result["seconds"] > 0  # the measured speed is reported


def test_timeouts_are_unsuitable(srv, tmp_path):
    srv.delay = 1.0  # every answer arrives after the limit
    book = make_book(srv, tmp_path, test_timeout=0.2)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "unsuitable"
    assert result["seconds"] == 0.0
    assert "time limit" in result["why"]


def test_offline_is_unsuitable(tmp_path):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()  # nothing listens here
    book = ModelBook(tmp_path / "models.json")
    model_id = book.add("dead", f"http://127.0.0.1:{port}", "test-model", key=MARKER)
    result = book.test(model_id)
    assert result["verdict"] == "unsuitable"
    assert "could not be reached" in result["why"]
    assert MARKER not in json.dumps(result)


def test_refused_request_is_unsuitable(srv, tmp_path):
    srv.status = 400
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv))
    assert result["verdict"] == "unsuitable"
    assert "could not be reached" in result["why"]


def test_efforts_fallback(srv, tmp_path):
    srv.efforts = None  # the server does not report its levels
    srv.answers = list(GOOD_ANSWERS)
    book = make_book(srv, tmp_path)
    result = book.test(add_model(book, srv, effort="low"))
    assert result["verdict"] == "ready"
    assert result["efforts"] == ["low", "medium", "high", "xhigh"]


def test_no_key_in_logs_or_errors(srv, tmp_path, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    book = make_book(srv, tmp_path)
    model_id = add_model(book, srv, effort="low")
    srv.answers = list(GOOD_ANSWERS)
    book.test(model_id)
    with pytest.raises(RuleError):
        book.remove("nope")
    book.remove(model_id)
    out = capsys.readouterr()
    assert MARKER not in caplog.text + out.out + out.err


# ---------------------------------------------------------------- threads


def test_concurrent_add_remove(srv, tmp_path):
    book = make_book(srv, tmp_path)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            ids = [book.add(f"m{n}-{i}", url_of(srv), "test-model") for i in range(20)]
            for mid in ids:
                book.remove(mid)
        except BaseException as exc:  # noqa: BLE001 - the test is about not raising at all
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert book.list() == []


def test_lock_not_held_during_network(srv, tmp_path):
    srv.answers = list(GOOD_ANSWERS)
    srv.delay = 0.4  # every question is slow
    book = make_book(srv, tmp_path)
    mid = add_model(book, srv)
    finished = threading.Event()

    def run() -> None:
        book.test(mid)
        finished.set()

    t = threading.Thread(target=run)
    t.start()
    time.sleep(0.2)  # the test is now inside its first slow question
    started = time.monotonic()
    book.list()
    assert time.monotonic() - started < 0.3  # the lock was not held during the network call
    assert not finished.is_set()
    t.join(15)
    assert finished.is_set()


def test_two_tests_at_once(tmp_path):
    servers: list[FakeServer] = []
    for _ in range(2):
        s = FakeServer()
        s.answers = list(GOOD_ANSWERS)
        s.delay = 0.05
        threading.Thread(target=s.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(s)
    try:
        book = ModelBook(tmp_path / "m.json")
        ids = [book.add(f"m{i}", url_of(s), "test-model") for i, s in enumerate(servers)]
        results: dict[int, dict] = {}

        def run(i: int) -> None:
            results[i] = book.test(ids[i])

        threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        assert results[0]["verdict"] == "ready"
        assert results[1]["verdict"] == "ready"
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()


# ---------------------------------------------------------------- properties


@hsettings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=30)
@given(
    name=st.text(alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")), min_size=1, max_size=20),
    host=st.text(alphabet="abc012", min_size=1, max_size=10),
    model=st.text(alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")), min_size=1, max_size=10),
    key=st.text(alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")), min_size=1, max_size=20),
)
def test_key_never_leaves_the_book(tmp_path, name, host, model, key):
    key = "sk-" + key  # a prefix the url can never contain, so a hit is a real leak
    book = ModelBook(tmp_path / "models.json")
    model_id = book.add(name, f"http://{host}.test", model, key=key)
    listed = json.dumps(book.list())
    assert key not in listed
    assert key not in repr(book)
    chat = book.open(model_id)
    assert chat.key == key  # the key leaves only through open()
    book.remove(model_id)
    assert key not in json.dumps(book.list())