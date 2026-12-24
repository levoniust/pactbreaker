"""Attack review 16, part B (gate A6, back end only, never src/pactbreaker/web).

Subjects: everything `git log -12 -p -- src/pactbreaker` changed outside web
and what it touches -- names kept on reload, the series-id file, the shared
request limit (_Slots) and streamed-answer size limit in llm/connect.py,
extra fields in placements/sources/pact terms, estimate.PaceBook / pace.json,
and saving/loading in store.py (full disk, read-only folder, locked database).

Method: read docs/PLAN.md sections 2-3, all of docs/CONTRACTS.md and
src/pactbreaker/model.py first, then the touched files line by line, asking
"two threads at once? stops here? odd input? secret leaks?". A suspicion became
a finding only when a test below proves it through the real code; proven
mistakes are `pytest.mark.xfail(strict=True)`. Every test is
`@pytest.mark.timeout(30)`, runs well under 3 s, uses only port 0, and never
reads a live stream to its end. Nothing in src/ was changed.
"""

from __future__ import annotations

import http.client
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from pactbreaker import bots, pacts
from pactbreaker.dice import SecretDice
from pactbreaker.elo import Scoreboard
from pactbreaker.engine import Game
from pactbreaker.estimate import PaceBook
from pactbreaker.llm import protocol
from pactbreaker.llm.connect import ChatModel, Offline, _Slots
from pactbreaker.model import RuleError, Settings
from pactbreaker.series import Series
from pactbreaker.settings import make
from pactbreaker.store import Store
from pactbreaker.worldgen import generate as generate_world
from pactbreaker.worldmap import small_map

OWNER = [0, 0, 0, 1, 1, 1, 2, 2, 2, 0, 1, 2]


def real_game(**changes):
    """A 3-player game past PLACEMENT (1 army on each owned territory)."""
    game = Game.new(make("standard", players=3, **changes), small_map(), SecretDice(b"0" * 32),
                    ["Alpha", "Beta", "Gamma"], order=[0, 1, 2], owner=OWNER)
    for seat in range(3):
        game.act(seat, {"type": "place",
                        "placements": [{"territory": t, "armies": 1} for t in range(12) if OWNER[t] == seat]})
    return game


def fresh_game():
    return Game.new(Settings(players=2), small_map(), SecretDice.fresh(), ["A", "B"],
                    order=[0, 1], owner=[0, 0, 0, 1, 1, 1, None, None, None, None, None, None])


# ---------------------------------------------------------------- names on reload


def _call(base, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.status, json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


class Running:
    """One GameServer on port 0 over a data folder."""

    def __init__(self, data_dir):
        self.data = str(data_dir)
        from pactbreaker.server import GameServer

        self.httpd = GameServer(("127.0.0.1", 0), self.data)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
        self.httpd.stop_games()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    @property
    def admin(self):
        return self.httpd.admin_token

    def request(self, method, path, body=None, token=None):
        return _call(self.base, method, path, token, body)

    def view(self, game_id, token):
        status, obj = self.request("GET", f"/api/games/{game_id}", token=token)
        assert status == 200, obj
        return obj


def _foreign_save(data_dir, seats, names):
    settings = make("quick", players=len(seats), black_death=False, round_limit=1000)
    world = generate_world(settings)
    dice = SecretDice.fresh()
    game = Game.new(settings, world, dice, names)
    store = Store(str(Path(data_dir) / "games.db"))
    gid = store.create(game, dice, {"settings": settings.to_dict(), "seats": seats,
                                    "open_minds": False, "counted": True, "recorded": False})
    return gid, len(game.events)


@pytest.mark.timeout(30)
def test_fork_then_restart_keeps_the_plain_names(tmp_path):
    """Sound: a fork of a renamed foreign save renames the in-memory copy; after a
    restart the restore re-hides from the save's (still revealing) meta seats,
    so players and seats stay plain in both generations."""
    data = tmp_path / "d"
    seats = [{"kind": "bot", "bot": "greedy", "name": "Greedy"},
             {"kind": "bot", "bot": "defender", "name": "Defender"}]
    gid, initial = _foreign_save(data, seats, ["Greedy", "Defender"])
    with Running(data) as one:
        assert one.request("POST", f"/api/games/{gid}/open", {}, token=one.admin)[0] == 201
        host = one.httpd.find(gid).host_token
        status, fork = one.request("POST", f"/api/games/{gid}/fork", {"event_no": initial}, token=host)
        assert status == 201, fork
        assert [(p["seat"], p["name"]) for p in one.view(fork["id"], fork["host_token"])["players"]] == \
            [(0, "Ada"), (1, "Ben")]
    with Running(data) as two:
        view = two.view(fork["id"], fork["host_token"])
    assert [(p["seat"], p["name"]) for p in view["players"]] == [(0, "Ada"), (1, "Ben")]
    assert [(s["seat"], s["name"]) for s in view["seats"]] == [(0, "Ada"), (1, "Ben")]


# ---------------------------------------------------------------- series-id file


def _series(folder, board=None):
    return Series(folder, [{"id": "g1", "seats": [{"name": "A"}, {"name": "B"}], "variant": {}},
                           {"id": "g2", "seats": [{"name": "A"}, {"name": "B"}], "variant": {}}],
                  make("quick", players=2),
                  make_runner=lambda spec, eff: _FakeRunner(spec, eff), scoreboard=board)


class _FakeRunner:
    def __init__(self, spec, settings):
        self.spec, self.settings = spec, settings

    def start(self):
        pass

    def stop(self):
        pass

    def status(self):
        return {"state": "over"}

    @property
    def game(self):
        return SimpleNamespace(
            state=SimpleNamespace(players=[SimpleNamespace(seat=0, rank=1),
                                           SimpleNamespace(seat=1, rank=2)]), events=[])


@pytest.mark.timeout(30)
def test_series_id_concurrent_calls_agree(tmp_path):
    """Sound: the fallback id is the folder's path hash, so racing first calls
    write the same id and every caller sees one value."""
    folder = tmp_path / "s"
    outs: list[str] = []

    def call():
        outs.append(_series(folder)._series_id())

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert len(set(outs)) == 1 and len(outs) == 8
    assert (folder / "series-id").read_text().strip() == outs[0]


@pytest.mark.timeout(30)
def test_series_id_copied_folder_keeps_its_id(tmp_path):
    """Sound: an intact series-id file travels with a copied folder."""
    folder = tmp_path / "s"
    first = _series(folder)._series_id()
    import shutil

    copied = tmp_path / "s2"
    shutil.copytree(folder, copied)
    assert _series(copied)._series_id() == first


@pytest.mark.timeout(30)
def test_series_id_readonly_folder_still_returns_the_path_id(tmp_path):
    """Was a mistake until round 16 (series.py:423 `_series_id`): the fallback id is written with a
    bare `path.write_text`, whose OSError is not caught. In a read-only
    folder with no series-id file yet, `_series_id` raises PermissionError
    instead of returning the deterministic path hash that needs no write --
    and `_play_one` then notes a scoreboard failure for a game whose result
    line was already written, so it is never scored (a rerun skips it as
    done). Example: folder chmod 0555, no series-id file -> PermissionError.
    Severity: low. Fix: catch OSError on the write and return `fresh`
    anyway, as PaceBook does for a failed write."""
    folder = tmp_path / "s"
    folder.mkdir()
    os.chmod(folder, 0o555)
    try:
        assert _series(folder)._series_id()
    finally:
        os.chmod(folder, 0o755)


@pytest.mark.timeout(30)
def test_corrupted_series_id_in_a_copy_double_scores(tmp_path):
    """Was a mistake until round 16 (series.py:419-424 `_series_id`): a file that is not 16 lower
    hex digits is silently replaced by the *current* folder's path hash. In
    a copied folder that hash differs from the id the original scored under,
    so a game replayed after its result line was lost is rated again.
    Example: run g1/g2 in `s` (2 scoreboard entries), copy to `s2`, drop the
    g1 result line, write garbage into `s2/series-id`, rerun: 3 entries,
    g1 twice. Severity: low -- needs a copied folder, a lost line and a
    broken id file, but it defeats "never counted twice". Fix: do not
    overwrite a present-but-invalid series-id with a new identity (skip
    scoring and note it), and write the id atomically (tmp + replace) so a
    crash cannot leave it broken in the first place."""
    import shutil

    folder, board = tmp_path / "s", Scoreboard(tmp_path / "score.json")
    _series(folder, board).run()
    assert len(board._data["log"]) == 2
    copied = tmp_path / "s2"
    shutil.copytree(folder, copied)
    lines = (copied / "results.jsonl").read_text().splitlines()
    (copied / "results.jsonl").write_text("\n".join(lines[1:]) + "\n")
    (copied / "series-id").write_text("garbage\n")
    _series(copied, board).run()
    assert len(board._data["log"]) == 2


# ---------------------------------------------------------------- request limit (_Slots)


@pytest.mark.timeout(30)
def test_slots_shrinking_while_running_blocks_until_room(tmp_path):
    """Sound: after a shrink below the number running, a new acquire waits
    until a release frees room under the new limit."""
    slots = _Slots(2)
    slots.acquire()
    slots.acquire()
    slots.shrink(1)
    got: list[int] = []
    waiter = threading.Thread(target=lambda: (slots.acquire(), got.append(1)))
    waiter.start()
    waiter.join(timeout=0.3)
    assert got == [] and waiter.is_alive()  # running (2) >= new slots (1)
    slots.release()  # running 1: still no room
    waiter.join(timeout=0.3)
    assert got == []
    slots.release()  # running 0: room
    waiter.join(timeout=2)
    assert got == [1] and not waiter.is_alive()


@pytest.mark.timeout(30)
def test_slots_release_more_than_acquired_does_not_open_extra_places():
    """Was a mistake until round 16 (llm/connect.py:226-229 `_Slots.release`): release decrements
    `_running` unconditionally, so a release with nothing running drives it
    negative and the limit then admits more concurrent requests than
    `slots`. Example: `_Slots(1)`, one stray `release()`, then two acquires
    both return at once. Severity: low -- no current caller releases twice
    (`ask` releases once in its `finally`), so this is a latent invariant
    break, but the class is the only guard of the shared server limit.
    Fix: clamp at zero (`if self._running > 0: self._running -= 1`) and
    notify only when a place actually freed."""
    slots = _Slots(1)
    slots.release()
    slots.acquire()
    got: list[int] = []
    waiter = threading.Thread(target=lambda: (slots.acquire(), got.append(1)))
    waiter.start()
    waiter.join(timeout=1)
    assert got == [] and waiter.is_alive()
    if waiter.is_alive():
        slots.release()
        waiter.join(timeout=1)


# ---------------------------------------------------------------- streamed size limit


class _StreamHandler(BaseHTTPRequestHandler):
    """Serves a scripted stream: `pieces` lines, then `final` without a newline."""

    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in self.server.pieces:
            line = b"data: " + json.dumps(
                {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}).encode() + b"\n"
            self.wfile.write(line)
        if self.server.final is not None:
            self.wfile.write(self.server.final)


class _StreamServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _StreamHandler)
        self.pieces: list[str] = []
        self.final: bytes | None = None

    def handle_error(self, request, client_address):  # client hangs up: normal here
        pass


def _stream_model(server):
    return ChatModel(f"http://127.0.0.1:{server.server_address[1]}", "m", effort="")


@pytest.mark.timeout(30)
def test_stream_of_many_small_lines_over_the_limit_is_refused():
    """Sound (15B fix): accumulated text over _MAX_JSON_BYTES raises Offline,
    even when every single line is small."""
    server = _StreamServer()
    server.pieces = ["x" * 60000] * 300  # 18 MB of text, 60 KB lines
    server.final = None
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        with pytest.raises(Offline):
            _stream_model(server).ask([{"role": "user", "content": "hi"}], timeout=20)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.timeout(30)
def test_stream_final_line_without_newline_is_checked_against_the_limit():
    """Was a mistake until round 16 (llm/connect.py:504-505 `_read_stream`): the total-size check
    runs only inside the `while b"\\n" in buffer` loop. A final chunk with
    no trailing newline is handled after the loop, with no check, so it can
    add up to another 16 MB. Example: 250 lines of 60,000 letters (15 MB,
    under the limit), then one unterminated line of 15,000,000 letters with
    `finish_reason: "stop"` and no [DONE]: `ask` returns a Reply of
    30,000,000 letters instead of raising Offline. Severity: low -- memory
    and downstream parse, same class as the fixed 15B finding, at the one
    entry point the fix missed. Fix: apply the same
    `len(text) + len(thinking) > _MAX_JSON_BYTES` check after the final
    `handle(buffer)` (or restructure so every handle is checked)."""
    server = _StreamServer()
    server.pieces = ["x" * 60000] * 250  # 15,000,000 letters
    server.final = b"data: " + json.dumps(
        {"choices": [{"delta": {"content": "y" * 15000000}, "finish_reason": "stop"}]}).encode()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        with pytest.raises(Offline):
            _stream_model(server).ask([{"role": "user", "content": "hi"}], timeout=20)
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- extra fields


@pytest.mark.timeout(30)
def test_game_act_rejects_extra_fields_in_placement_source_and_terms():
    """Sound (15A fix, through Game.act): extra keys in a placement, an
    offer's source and an offer's terms are all refused with unknown_field."""
    game = fresh_game()
    due = game.state.turn.armies_due
    with pytest.raises(RuleError) as excinfo:
        game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": due, "note": "x"}]})
    assert excinfo.value.code == "unknown_field"
    game = real_game()
    with pytest.raises(RuleError) as excinfo:
        game.act(0, {"type": "offer", "to": 1,
                     "terms": {"kind": "ceasefire", "rounds": 1, "foo": 1},
                     "sources": []})
    assert excinfo.value.code == "unknown_field"
    with pytest.raises(RuleError) as excinfo:
        game.act(0, {"type": "offer", "to": 1,
                     "terms": {"kind": "ceasefire", "rounds": 1,
                               "stakes": {"0": 1, "1": 0}, "sweeteners": {}},
                     "sources": [{"territory": 0, "armies": 1, "note": "x"}]})
    assert excinfo.value.code == "unknown_field"


@pytest.mark.timeout(30)
def test_check_sources_directly_rejects_extra_fields():
    """Was a mistake until round 16 (pactbreaker/pacts.py:291-294 `check_sources`): the public
    CONTRACTS entry point does not check source keys -- the 15A fix only
    added the check in talk._normalise_sources, which Game.act happens to
    call first. Called directly (or via pacts.sign, which calls it),
    a source carrying an extra field is accepted and silently dropped.
    Example: `check_sources(state, 0, terms, [{"territory": 0, "armies": 1,
    "note": "x"}])` returns ([[0, 1]], []) instead of raising RuleError.
    Severity: low -- no army or stake is affected and the server path is
    guarded; the function itself promises the same check as its siblings.
    Fix: reject `set(entry) - {"territory", "armies"}` in check_sources,
    as talk._normalise_sources does."""
    game = fresh_game()
    terms = pacts.check_terms(game.state,
                              {"kind": "ceasefire", "rounds": 1, "secret": False,
                               "stakes": {"0": 1, "1": 0}, "sweeteners": {}}, 0, 1)
    with pytest.raises(RuleError) as excinfo:
        pacts.check_sources(game.state, 0, terms, [{"territory": 0, "armies": 1, "note": "x"}])
    assert excinfo.value.code == "unknown_field"


@pytest.mark.timeout(30)
def test_protocol_parse_rejects_extra_fields_in_placements_sources_and_terms():
    """Sound: llm/protocol.parse refuses unknown keys in placements, offer
    sources and terms, so an LLM adapter cannot smuggle one into Game.act."""
    with pytest.raises(protocol.BadAnswer):
        protocol.parse('{"diary": "x", "placements": [{"territory": 0, "armies": 1, "note": "x"}]}',
                       "placement")
    with pytest.raises(protocol.BadAnswer):
        protocol.parse('{"diary": "x", "offer": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, '
                       '"sources": [{"territory": 0, "armies": 1, "note": "x"}]}}', "turn")
    with pytest.raises(protocol.BadAnswer):
        protocol.parse('{"diary": "x", "offer": {"to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "foo": 1}, '
                       '"sources": []}}', "turn")


@pytest.mark.timeout(30)
def test_bots_send_only_the_known_placement_fields():
    """Sound: every bot's placement action (the only nested-field action
    bots emit in PLACEMENT) carries exactly territory and armies."""
    game = fresh_game()
    for name, cls in bots.BOTS.items():
        bot = cls(7)
        action = bot.act(game, 0)
        if action.get("type") == "place":
            assert action["placements"], name
            assert all(set(entry) == {"territory", "armies"} for entry in action["placements"]), name


# ---------------------------------------------------------------- PaceBook


@pytest.mark.timeout(30)
def test_pacebook_two_instances_do_not_lose_each_others_adds(tmp_path):
    """Was a mistake until round 16 (estimate.py:53-67 `PaceBook.add`): add merges into the
    in-memory snapshot taken at __init__ and rewrites the whole file, never
    re-reading it. Two PaceBook objects on one path (two server processes,
    or one constructed before another game finished) overwrite each other:
    the second add erases the first. Example: a and b both open an empty
    file; a.add("m1", ...) then b.add("m2", ...) leaves only m2 in the
    file, and a fresh PaceBook reports m1 as never measured.
    Severity: low -- only an estimate, but the whole point of pace.json is
    that finished games accumulate. Fix: re-read the file under the lock in
    add (and serve seconds from a fresh read, or re-read there too)."""
    path = tmp_path / "pace.json"
    first, second = PaceBook(path), PaceBook(path)
    first.add("m1", "low", 20, 200.0)
    second.add("m2", "low", 20, 400.0)
    assert PaceBook(path).seconds("m1", "low") == pytest.approx(10.0)
    assert PaceBook(path).seconds("m2", "low") == pytest.approx(20.0)


@pytest.mark.timeout(30)
def test_pacebook_model_and_effort_names_cannot_collide(tmp_path):
    """Was a mistake until round 16 (estimate.py:57,72 `f"{model_id}|{effort}"`): the storage key
    joins model and effort with a bare `|`, so distinct pairs share one
    entry. Example: add("a|b", "c", 20, 200) then seconds("a", "b|c")
    returns 10.0 -- the other model's pace. Severity: low (server model
    ids are uuid hex and efforts are fixed levels, so it needs a direct
    PaceBook caller or a hand-written pace.json), but the key is ambiguous
    by construction. Fix: encode the pair unambiguously, e.g. a JSON list
    key or a nested dict, and migrate/ignore the old flat keys."""
    book = PaceBook(tmp_path / "pace.json")
    book.add("a|b", "c", 20, 200.0)
    assert book.seconds("a", "b|c") is None
    assert book.seconds("a|b", "c") == pytest.approx(10.0)


@pytest.mark.timeout(30)
def test_pacebook_concurrent_adds_on_one_instance_survive(tmp_path):
    """Sound: threads sharing one PaceBook are serialised by its lock, and
    both models are present after a reload."""
    path = tmp_path / "pace.json"
    book = PaceBook(path)

    def add(model):
        book.add(model, "low", 20, 200.0)

    threads = [threading.Thread(target=add, args=(f"m{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    reloaded = PaceBook(path)
    assert all(reloaded.seconds(f"m{i}", "low") == pytest.approx(10.0) for i in range(4))


# ---------------------------------------------------------------- store: lock / read-only / full disk


def _store_game(tmp_path, name="g.db"):
    store = Store(str(tmp_path / name))
    game = fresh_game()
    game_id = store.create(game, game.dice, {})
    return store, game, game_id


@pytest.mark.timeout(30)
def test_store_waits_out_a_short_lock(tmp_path):
    """Sound: a write lock held by another connection for about a second
    is waited out (SQLite busy timeout) and the append then succeeds."""
    store, game, game_id = _store_game(tmp_path)
    blocker = sqlite3.connect(str(tmp_path / "g.db"), timeout=5)
    blocker.execute("BEGIN EXCLUSIVE")
    outcome: list = []

    def append():
        try:
            store.append(game_id, game, [])
            outcome.append("ok")
        except Exception as exc:  # noqa: BLE001 - reported by the assertion
            outcome.append(repr(exc))

    thread = threading.Thread(target=append)
    thread.start()
    time.sleep(1.0)
    blocker.rollback()
    blocker.close()
    thread.join(timeout=5)
    assert outcome == ["ok"]


@pytest.mark.timeout(30)
def test_store_busy_timeout_is_longer_than_the_5_second_default(tmp_path):
    """Was a mistake until round 16 (store.py:396 `sqlite3.connect(...)`): the connection is
    opened with the default 5 s busy timeout and no PRAGMA busy_timeout.
    A database locked for longer than that -- a second process in a slow
    save, a backup -- makes Store() itself raise OperationalError
    ("database is locked") and every write fail the same way, even though
    the lock is released a moment later. Proved with a throwaway probe
    holding BEGIN EXCLUSIVE for 6 s: Store construction failed at 5.01 s.
    Severity: low-medium -- the runner converts append failures to
    SaveFailed and retries as offline, but a fresh Store (restart, open)
    has no such retry. Fix: open with timeout=30 (or
    PRAGMA busy_timeout = 30000) in Store.__init__."""
    store, _game, _game_id = _store_game(tmp_path)
    assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000


@pytest.mark.timeout(30)
def test_store_append_on_a_readonly_db_file_fails_and_leaves_the_save_intact(tmp_path):
    """Sound: with the DB file made read-only for a fresh connection,
    append raises, load still works, and once writable again the save is
    unchanged (the failed write was rolled back)."""
    store, game, game_id = _store_game(tmp_path)
    path = tmp_path / "g.db"
    os.chmod(path, 0o444)
    try:
        second = Store(str(path))
        with pytest.raises(Exception):
            second.append(game_id, game, [])
        assert second.load(game_id)[1] == {}
    finally:
        os.chmod(path, 0o644)
    assert store.load(game_id)[1] == {}
    assert store.list()[0]["events"] == len(game.events)


@pytest.mark.timeout(30)
def test_store_on_dev_full_fails_instead_of_hanging_or_succeeding():
    """Sound: an unwritable destination (/dev/full, the full-disk stand-in)
    makes Store construction fail cleanly rather than hang or pretend a
    game was saved."""
    with pytest.raises(Exception):
        Store("/dev/full")
