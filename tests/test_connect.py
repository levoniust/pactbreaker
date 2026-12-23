"""Tests for pactbreaker.llm.connect, against a small http.server that behaves badly on purpose."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from pactbreaker.llm.connect import EFFORT_LEVELS, Budget, ChatModel, Offline, Refused, Reply, TooSlow, nearest_effort

# ---------------------------------------------------------------- the badly behaved server


def sse(obj: Any) -> bytes:
    return b"data: " + json.dumps(obj).encode("utf-8") + b"\n\n"


def delta(content: str | None = None, reasoning: str | None = None, finish: str | None = None) -> dict:
    d: dict[str, Any] = {}
    if content is not None:
        d["content"] = content
    if reasoning is not None:
        d["reasoning"] = reasoning
    return {"choices": [{"delta": d, "finish_reason": finish}]}


USAGE_CHUNK = {"usage": {"prompt_tokens": 11, "completion_tokens": 7}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.server.route(self, "GET")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.route(self, "POST", body)


class FakeServer(ThreadingHTTPServer):
    """One knob per bad behaviour: `mode` plus `delay` and `stall` seconds."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)  # type: ignore[arg-type]
        self.mode = "ok"
        self.delay = 0.0  # sleep before answering
        self.stall = 0.0  # sleep in the middle of a stream
        self.pieces: list[str] = []
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.running = 0
        self.max_running = 0
        self.slow_once_used = False
        self.lock = threading.Lock()

    def route(self, handler: Handler, method: str, body: bytes = b"") -> None:
        headers = {k.lower(): v for k, v in handler.headers.items()}
        with self.lock:
            self.requests.append((method, handler.path, headers, body))
        if handler.path.endswith("/chat/completions"):
            self._chat(handler)
        elif handler.path.endswith("/models"):
            self._models(handler)
        else:
            handler.send_error(404)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that hangs up mid-answer is normal here, never a test failure."""

    def _busy(self, seconds: float) -> None:
        """Count overlapping work: the honest measure of how many requests run at once."""
        with self.lock:
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        try:
            time.sleep(seconds)
        finally:
            with self.lock:
                self.running -= 1

    def _chat(self, handler: Handler) -> None:
        mode = self.mode
        if mode == "delayed":
            self._busy(self.delay)
        elif mode == "slow_once":
            if not self.slow_once_used:
                self.slow_once_used = True
                self._busy(self.delay)
        codes = {"error": 500, "error400": 400, "error401": 401, "error408": 408, "error429": 429}
        if mode in codes:
            code = codes[mode]
            body = json.dumps({"error": {"message": "boom"}}).encode()
            handler.send_response(code)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
            return
        if mode == "plain_json":
            body = json.dumps(
                {
                    "choices": [
                        {
                            "message": {"content": "plain", "reasoning_content": "thought"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 4},
                }
            ).encode()
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)
            return
        if mode == "plain_json_garbage":
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", "11")
            handler.end_headers()
            handler.wfile.write(b"{not json!!")
            return
        # everything below streams
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        if mode == "cut":  # closes after a first chunk: no finish, no [DONE]
            handler.wfile.write(sse(delta(content="half")))
            handler.wfile.flush()
            return
        if mode == "invalid_json":
            handler.wfile.write(b"data: {oops\n\n")
            handler.wfile.flush()
            return
        if mode == "trailing_data":  # data after [DONE] must be ignored
            handler.wfile.write(sse(delta(content="x", finish="stop")))
            handler.wfile.write(b"data: [DONE]\n\n")
            handler.wfile.write(sse(delta(content="MORE")))
            handler.wfile.flush()
            return
        if mode == "odd_sse":  # comments, CRLF, no space after the colon, no blank lines
            handler.wfile.write(b": ping\r\nevent: message\r\n")
            handler.wfile.write(b'data:{"choices":[{"delta":{"content":"a"},"finish_reason":null}]}\r\n')
            handler.wfile.write(b'data:{"choices":[{"delta":{"content":"b"},"finish_reason":"stop"}]}\r\n')
            handler.wfile.write(b"data:[DONE]\r\n")
            handler.wfile.flush()
            return
        if mode == "huge_line":
            handler.wfile.write(b"data: " + b"x" * (17 * 1024 * 1024) + b"\n\n")
            handler.wfile.flush()
            return
        if mode == "stream_error":
            handler.wfile.write(sse({"error": {"message": "upstream said no"}}))
            handler.wfile.flush()
            return
        if mode == "stall":
            handler.wfile.write(sse(delta(content="first")))
            handler.wfile.flush()
            self._busy(self.stall)
            handler.wfile.write(sse(delta(content="rest")))
        if mode == "reasoning_content":
            chunks = [
                {"choices": [{"delta": {"content": "Hi", "reasoning_content": "hmm "}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": "!", "reasoning_content": "sure"}, "finish_reason": "stop"}]},
            ]
        elif mode == "empty":
            chunks = [delta(finish="stop")]
        else:
            pieces = self.pieces if mode == "pieces" else ["Hello ", "world", "!"]
            chunks = [delta(content=p, reasoning="think " if p == "world" else None) for p in pieces]
            chunks.append(delta(finish="stop"))
        for chunk in chunks:
            handler.wfile.write(sse(chunk))
        if mode not in ("empty", "no_usage"):
            handler.wfile.write(sse(USAGE_CHUNK))
        if mode != "cut_after_finish":
            handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    def _models(self, handler: Handler) -> None:
        if self.mode == "models_404":
            handler.send_error(404)
            return
        if self.mode == "models_list":
            data: Any = [{"id": "a"}, "b"]
        elif self.mode == "models_bad":
            data = {"data": "not a list"}
        elif self.mode == "models_efforts":
            data = {"data": [
                {"id": "other", "reasoning": {"supported_efforts": ["low"]}},
                {"id": "test-model", "reasoning": {"supported_efforts": ["high", "low", "medium"]}},
            ]}
        elif self.mode == "models_efforts_unordered":
            data = {"data": [{"id": "test-model", "reasoning": {"supported_efforts": ["xhigh", "none", "high"]}}]}
        elif self.mode == "models_efforts_junk":
            data = {"data": [{"id": "test-model", "reasoning": {"supported_efforts": "high"}}]}
        else:
            data = {"data": [{"id": "llama"}, {"id": "qwen"}]}
        body = json.dumps(data).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)


@pytest.fixture()
def server():
    srv = FakeServer()
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def url_of(server: FakeServer) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}"


def model_of(server: FakeServer, **kwargs: Any) -> ChatModel:
    return ChatModel(url_of(server), "test-model", **kwargs)


MSG = [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------- happy paths


def test_ask_ok(server: FakeServer) -> None:
    texts: list[str] = []
    thoughts: list[str] = []
    reply = model_of(server).ask(MSG, timeout=5, on_text=texts.append, on_thinking=thoughts.append)
    assert reply.text == "Hello world!"
    assert reply.thinking == "think "
    assert reply.finish == "stop"
    assert (reply.tokens_in, reply.tokens_out) == (11, 7)
    assert texts == ["Hello ", "world", "!"]
    assert thoughts == ["think "]
    assert reply.seconds >= 0.0


def test_ask_reasoning_content(server: FakeServer) -> None:
    """Servers that call the thinking field `reasoning_content`; `reasoning` is covered by the happy path."""
    server.mode = "reasoning_content"
    thoughts: list[str] = []
    reply = model_of(server).ask(MSG, timeout=5, on_thinking=thoughts.append)
    assert reply.text == "Hi!"
    assert reply.thinking == "hmm sure"
    assert thoughts == ["hmm ", "sure"]


def test_ask_plain_json_fallback(server: FakeServer) -> None:
    """A server that ignores stream=true and answers in one JSON object."""
    server.mode = "plain_json"
    texts: list[str] = []
    reply = model_of(server).ask(MSG, timeout=5, on_text=texts.append)
    assert reply.text == "plain"
    assert reply.thinking == "thought"
    assert reply.finish == "stop"
    assert (reply.tokens_in, reply.tokens_out) == (3, 4)
    assert texts == ["plain"]


def test_ask_seconds_measures_the_request(server: FakeServer) -> None:
    server.mode = "delayed"
    server.delay = 0.2
    reply = model_of(server).ask(MSG, timeout=5)
    assert reply.seconds >= 0.15


def test_url_without_v1_gets_v1(server: FakeServer) -> None:
    model_of(server).ask(MSG, timeout=5)
    assert server.requests[-1][1] == "/v1/chat/completions"
    ChatModel(url_of(server) + "/v1", "test-model").ask(MSG, timeout=5)
    assert server.requests[-1][1] == "/v1/chat/completions"


def test_payload_and_key(server: FakeServer) -> None:
    model = model_of(server, key="secret123", max_tokens=99, effort="low")
    model.ask(MSG, timeout=5)
    method, _, headers, body = server.requests[-1]
    payload = json.loads(body)
    assert method == "POST"
    assert payload["model"] == "test-model"
    assert payload["messages"] == MSG
    assert payload["stream"] is True
    assert payload["max_tokens"] == 99
    assert payload["reasoning_effort"] == "low"
    assert model.used_effort == "low"
    assert headers["authorization"] == "Bearer secret123"
    model_of(server).ask(MSG, timeout=5)
    assert "authorization" not in server.requests[-1][2]
    empty = model_of(server, effort="")
    empty.ask(MSG, timeout=5)
    assert "reasoning_effort" not in json.loads(server.requests[-1][3])
    assert empty.used_effort == ""


def test_models(server: FakeServer) -> None:
    assert model_of(server).models() == ["llama", "qwen"]
    assert server.requests[-1][1] == "/v1/models"
    server.mode = "models_list"
    assert model_of(server).models() == ["a", "b"]
    server.mode = "models_bad"
    with pytest.raises(Offline):
        model_of(server).models()


def test_efforts_from_server(server: FakeServer) -> None:
    """The model's own entry decides: its offered levels, weakest first, in whatever order listed."""
    server.mode = "models_efforts"
    assert model_of(server).efforts() == ["low", "medium", "high"]
    server.mode = "models_efforts_unordered"
    assert model_of(server).efforts() == ["none", "high", "xhigh"]


def test_efforts_fallback(server: FakeServer) -> None:
    """No entry for this model, no reasoning, or a junk list: the default four levels."""
    assert model_of(server).efforts() == ["low", "medium", "high", "xhigh"]  # default list has no test-model
    server.mode = "models_efforts_junk"
    assert model_of(server).efforts() == ["low", "medium", "high", "xhigh"]


def test_ask_sends_the_nearest_effort(server: FakeServer) -> None:
    server.mode = "models_efforts"  # test-model offers low, medium, high
    model = model_of(server, effort="xhigh")
    assert model.used_effort is None
    assert model.ask(MSG, timeout=5).text == "Hello world!"
    assert model.used_effort == "high"
    assert json.loads(server.requests[-1][3])["reasoning_effort"] == "high"
    model.ask(MSG, timeout=5)  # the model list is fetched once, then cached
    paths = [path for _, path, _, _ in server.requests]
    assert paths.count("/v1/models") == 1
    assert paths.count("/v1/chat/completions") == 2


def test_models_404_is_refused(server: FakeServer) -> None:
    server.mode = "models_404"
    with pytest.raises(Refused):
        model_of(server).models()


def test_ask_works_without_a_model_list(server: FakeServer) -> None:
    """GET /models is broken: chat anyway, with the default levels."""
    server.mode = "models_404"
    model = model_of(server)
    assert model.ask(MSG, timeout=5).text == "Hello world!"
    assert model.used_effort == "xhigh"
    assert json.loads(server.requests[-1][3])["reasoning_effort"] == "xhigh"


# ---------------------------------------------------------------- bad servers


@pytest.mark.parametrize(
    "mode,expected",
    [("error", Offline), ("error400", Refused), ("error401", Refused), ("error408", Offline), ("error429", Offline)],
)
def test_http_status_classes(server: FakeServer, mode: str, expected: type[Exception]) -> None:
    """4xx means the request is wrong (Refused); 408, 429 and 5xx mean the server's turn (Offline)."""
    server.mode = mode
    with pytest.raises(expected):
        model_of(server).ask(MSG, timeout=5)


def test_refused_message_names_the_status(server: FakeServer) -> None:
    server.mode = "error400"
    with pytest.raises(Refused, match="400"):
        model_of(server).ask(MSG, timeout=5)


def test_slot_freed_after_failure(server: FakeServer) -> None:
    server.mode = "error"
    model = model_of(server, slots=1)
    with pytest.raises(Offline):
        model.ask(MSG, timeout=5)
    server.mode = "ok"
    assert model.ask(MSG, timeout=5).text == "Hello world!"


def test_slot_freed_after_refused(server: FakeServer) -> None:
    server.mode = "error401"
    model = model_of(server, slots=1)
    with pytest.raises(Refused):
        model.ask(MSG, timeout=5)
    server.mode = "ok"
    assert model.ask(MSG, timeout=5).text == "Hello world!"


def test_invalid_json(server: FakeServer) -> None:
    server.mode = "invalid_json"
    with pytest.raises(Offline, match="invalid JSON"):
        model_of(server).ask(MSG, timeout=5)
    server.mode = "plain_json_garbage"
    with pytest.raises(Offline, match="invalid JSON"):
        model_of(server).ask(MSG, timeout=5)


def test_stream_error_object(server: FakeServer) -> None:
    server.mode = "stream_error"
    with pytest.raises(Offline, match="upstream"):
        model_of(server).ask(MSG, timeout=5)


def test_cut_off(server: FakeServer) -> None:
    server.mode = "cut"
    with pytest.raises(Offline, match="cut off"):
        model_of(server).ask(MSG, timeout=5)


def test_data_after_done_is_ignored(server: FakeServer) -> None:
    server.mode = "trailing_data"
    assert model_of(server).ask(MSG, timeout=5).text == "x"


def test_odd_sse_shapes(server: FakeServer) -> None:
    """Comments, CRLF endings, no space after `data:` and no blank lines between events."""
    server.mode = "odd_sse"
    assert model_of(server).ask(MSG, timeout=5).text == "ab"


def test_huge_stream_line_refused(server: FakeServer) -> None:
    server.mode = "huge_line"
    with pytest.raises(Offline, match="too large"):
        model_of(server).ask(MSG, timeout=10)


def test_cut_after_finish_is_accepted(server: FakeServer) -> None:
    """[DONE] never arrived, but the answer was complete: finish_reason says stop."""
    server.mode = "cut_after_finish"
    reply = model_of(server).ask(MSG, timeout=5)
    assert reply.text == "Hello world!"
    assert reply.finish == "stop"


def test_empty_answer(server: FakeServer) -> None:
    """An empty answer is a Reply, not an exception: the seat layer decides it is a failure."""
    server.mode = "empty"
    reply = model_of(server).ask(MSG, timeout=5)
    assert reply == Reply(text="", thinking="", seconds=reply.seconds, tokens_in=0, tokens_out=0, finish="stop")


def test_no_usage_counts_zero(server: FakeServer) -> None:
    server.mode = "no_usage"
    reply = model_of(server).ask(MSG, timeout=5)
    assert (reply.tokens_in, reply.tokens_out) == (0, 0)


def test_unreachable() -> None:
    """A closed port: Offline. (Refused on Linux, a short connect timeout on Windows; both are this path.)"""
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    port = dead.getsockname()[1]
    dead.close()
    with pytest.raises(Offline):
        ChatModel(f"http://127.0.0.1:{port}", "m", effort="").ask(MSG, timeout=0.3)


# ---------------------------------------------------------------- time limits and slots


def test_connect_timeout(server: FakeServer) -> None:
    server.mode = "delayed"
    server.delay = 2.0
    started = time.monotonic()
    with pytest.raises(TooSlow):
        model_of(server).ask(MSG, timeout=0.3)
    assert time.monotonic() - started < 1.5


def test_midstream_timeout(server: FakeServer) -> None:
    server.mode = "stall"
    server.stall = 2.0
    started = time.monotonic()
    with pytest.raises(TooSlow):
        model_of(server).ask(MSG, timeout=0.4)
    assert time.monotonic() - started < 1.5


def test_queueing_does_not_count_as_time(server: FakeServer) -> None:
    server.mode = "slow_once"
    server.delay = 0.4
    model = model_of(server, slots=1)
    results: dict[str, Reply] = {}

    def run(name: str) -> None:
        results[name] = model.ask(MSG, timeout=10)

    started = time.monotonic()
    first = threading.Thread(target=run, args=("first",))
    first.start()
    time.sleep(0.1)  # let the first thread take the only slot
    second = threading.Thread(target=run, args=("second",))
    second.start()
    first.join(10)
    second.join(10)
    wall = time.monotonic() - started
    assert results["first"].seconds >= 0.35  # paid for the slow server
    assert results["second"].seconds < 0.25  # waited in line for free
    assert wall >= 0.4


def test_slot_limit(server: FakeServer) -> None:
    server.mode = "delayed"
    server.delay = 0.15
    model = model_of(server, slots=2)
    replies: list[Reply] = []
    lock = threading.Lock()

    def run() -> None:
        reply = model.ask(MSG, timeout=10)
        with lock:
            replies.append(reply)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(replies) == 4
    assert all(r.text == "Hello world!" for r in replies)
    assert server.max_running <= 2  # never more than two at once on the server


def test_limit_shared_between_models(server: FakeServer) -> None:
    """Two ChatModels of one server share the limit; the smallest slots given wins."""
    server.mode = "delayed"
    server.delay = 0.15
    big = model_of(server, slots=8)
    small = model_of(server, slots=2)  # created after big: shrinks the shared limit to 2
    replies: list[Reply] = []
    lock = threading.Lock()

    def run(model: ChatModel) -> None:
        reply = model.ask(MSG, timeout=10)
        with lock:
            replies.append(reply)

    threads = [threading.Thread(target=run, args=(m,)) for m in (big, small, big, small)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(replies) == 4
    assert server.max_running <= 2  # shared, and the smaller number won


def test_limit_is_per_server() -> None:
    """The registry key is scheme+host+port: two servers never share a limit."""
    servers: list[FakeServer] = []
    for _ in range(2):
        srv = FakeServer()
        srv.mode = "delayed"
        srv.delay = 0.25
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        servers.append(srv)
    try:
        models = [ChatModel(url_of(srv), "m", slots=1) for srv in servers]
        replies: list[Reply] = []
        lock = threading.Lock()

        def run(model: ChatModel) -> None:
            reply = model.ask(MSG, timeout=10)
            with lock:
                replies.append(reply)

        started = time.monotonic()
        threads = [threading.Thread(target=run, args=(m,)) for m in models]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        wall = time.monotonic() - started
        assert len(replies) == 2
        assert wall < 0.45  # both ran at once; one shared limit would need >= 0.5
    finally:
        for srv in servers:
            srv.shutdown()
            srv.server_close()


# ---------------------------------------------------------------- budgets


def test_budget_counts_requests(server: FakeServer) -> None:
    budget = Budget(2)
    model = model_of(server, budget=budget)
    model.ask(MSG, timeout=5)
    model.ask(MSG, timeout=5)
    assert budget.used == 2
    with pytest.raises(Refused, match="request limit"):
        model.ask(MSG, timeout=5)
    assert budget.used == 2  # nothing more was spent
    assert len([m for m, *_ in server.requests if m == "POST"]) == 2


def test_budget_is_spent_before_sending() -> None:
    """The request counts even when the server never answers: the limit is about what was sent."""
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    port = dead.getsockname()[1]
    dead.close()
    budget = Budget(1)
    model = ChatModel(f"http://127.0.0.1:{port}", "m", effort="", budget=budget)
    with pytest.raises(Offline):
        model.ask(MSG, timeout=0.3)
    assert budget.used == 1
    with pytest.raises(Refused, match="request limit"):
        model.ask(MSG, timeout=0.3)


def test_budget_shared_between_models(server: FakeServer) -> None:
    """One Budget, several ChatModels: the game's cloud seats share one limit."""
    budget = Budget(1)
    first = model_of(server, budget=budget)
    second = model_of(server, budget=budget)
    first.ask(MSG, timeout=5)
    with pytest.raises(Refused):
        second.ask(MSG, timeout=5)


def test_budget_thread_safe() -> None:
    budget = Budget(10)
    taken: list[int] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            budget.take()
        except Refused:
            return
        with lock:
            taken.append(1)

    threads = [threading.Thread(target=worker) for _ in range(60)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert budget.used == 10
    assert len(taken) == 10


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, "2"])
def test_bad_budget_limit(limit: Any) -> None:
    with pytest.raises(ValueError):
        Budget(limit)  # type: ignore[arg-type]


# ---------------------------------------------------------------- input checks


@pytest.mark.parametrize(
    "kwargs",
    [
        {"url": "ftp://x", "model": "m"},
        {"url": "http://x", "model": ""},
        {"url": "http://x", "model": "m", "effort": "banana"},
        {"url": "http://x", "model": "m", "max_tokens": 0},
        {"url": "http://x", "model": "m", "slots": 0},
    ],
)
def test_bad_constructor(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        ChatModel(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "messages,timeout",
    [
        ([], 1),
        ("hi", 1),  # type: ignore[arg-type]
        ([{"role": "user"}], 1),
        ([{"content": "x"}], 1),  # type: ignore[dict-item]
        ([{"role": "", "content": "x"}], 1),
        (MSG, 0),
        (MSG, -1),
        (MSG, "x"),  # type: ignore[arg-type]
    ],
)
def test_bad_ask_input(messages: Any, timeout: Any) -> None:
    with pytest.raises(ValueError):
        ChatModel("http://x", "m").ask(messages, timeout=timeout)


def test_nearest_effort_examples() -> None:
    assert nearest_effort("xhigh", ["low", "medium", "high"]) == "high"
    assert nearest_effort("xhigh", ["max", "high", "medium", "low", "minimal", "none"]) == "high"
    assert nearest_effort("xhigh", ["low", "xhigh"]) == "xhigh"
    assert nearest_effort("medium", ["low", "xhigh"]) == "low"
    assert nearest_effort("low", ["medium", "high"]) == "medium"  # nothing weaker: the weakest
    assert nearest_effort("none", ["minimal", "none"]) == "none"
    assert nearest_effort("max", [*EFFORT_LEVELS]) == "max"
    assert nearest_effort("xhigh", ["xhigh"]) == "xhigh"
    assert nearest_effort("banana", ["low", "high"]) == "high"  # unknown: the strongest
    with pytest.raises(ValueError):
        nearest_effort("low", [])


RANK = {level: i for i, level in enumerate(EFFORT_LEVELS)}


def rank_of(level: str) -> int:
    return RANK.get(level, len(EFFORT_LEVELS))


@given(st.sampled_from([*EFFORT_LEVELS, "weird", ""]), st.lists(st.sampled_from(list(EFFORT_LEVELS)), min_size=1))
def test_nearest_effort_property(wanted: str, supported: list[str]) -> None:
    result = nearest_effort(wanted, supported)
    assert result in supported
    weaker = [level for level in supported if rank_of(level) <= rank_of(wanted)]
    if weaker:
        assert rank_of(result) == max(rank_of(level) for level in weaker)
    else:
        assert rank_of(result) == min(rank_of(level) for level in supported)


@settings(deadline=None, max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.text(min_size=1, max_size=40), min_size=1, max_size=5))
def test_unicode_text_survives_the_stream(server: FakeServer, pieces: list[str]) -> None:
    # the server is shared between examples on purpose: mode and pieces are reset per example
    server.mode = "pieces"
    server.pieces = pieces
    seen: list[str] = []
    reply = model_of(server).ask(MSG, timeout=5, on_text=seen.append)
    assert reply.text == "".join(pieces)
    assert seen == pieces