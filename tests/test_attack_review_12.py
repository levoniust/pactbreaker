"""Attack review 12 - the second reader.

Subjects: names across seat replacement / join / reopen; games returning after a
restart (old links, watchers, damaged or swapped token vaults); the paid-model
spending limit; fog of war together with pact yield. A proven mistake gets a
strict xfail with the line, example, severity and a fix in the report; a settled
question gets a plain test that pins the answer. Nothing here pads: rounds 2-11
already settled the rest (see docs/ATTACK-REVIEW-10.md and tests/test_hunt.py).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import types
import urllib.error
import urllib.request

import pytest

from pactbreaker import engine, pacts, runner as rmod, views
from pactbreaker.model import Pact, Turn
from pactbreaker.server import GameServer
from pactbreaker.settings import make

try:
    from pretend_llm import PretendLLM
except ImportError:  # pragma: no cover - tests run from the repo root
    from tests.pretend_llm import PretendLLM  # type: ignore


def _call(base, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            blob = answer.read()
            return answer.status, json.loads(blob) if blob else {}
    except urllib.error.HTTPError as error:
        blob = error.read()
        return error.code, json.loads(blob) if blob else {}


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return bool(predicate())


def quick(players, **changes):
    return make("quick", players=players, **changes).to_dict()


class Running:
    """One server on port 0 over a data dir, with the few calls these tests need."""

    def __init__(self, data_dir):
        self.data = str(data_dir)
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

    def request(self, method, path, body=None, token=None):
        return _call(self.base, method, path, token, body)

    def create(self, seats, extra=None, **settings_changes):
        body = {"settings": quick(len(seats), **settings_changes), "seats": seats}
        if extra:
            body.update(extra)
        status, obj = self.request("POST", "/api/games", body, token=self.httpd.admin_token)
        assert status == 201, obj
        return obj

    def record(self, game_id):
        return self.httpd.find(game_id)

    def view(self, game_id, token):
        status, obj = self.request("GET", f"/api/games/{game_id}", token=token)
        assert status == 200, obj
        return obj


def _read_stream(base, path, token, out, stop):
    """Read SSE lines into out until stop is set; a broken stream just ends the read."""
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=8) as answer:
            for raw in answer:
                line = raw.decode("utf-8").strip()
                if line.startswith("data: "):
                    out.append(json.loads(line[6:]))
                if stop.is_set():
                    break
    except Exception:
        pass


# -- subject 1: names across seat replacement / join / reopen ------------------------------------

def test_a_replaced_seat_name_stays_hidden_like_at_create(tmp_path):
    """PROVEN MISTAKE (server.py `_replace_locked`, line 1945; `_open_saved` revalidates meta
    seats without hiding either): create hides a seat name that contains the bot name, model id
    or model name (`_hide_who_plays`), but replace puts the name through `_seat_spec` only - so
    replacing a seat with `{"kind": "bot", "bot": "greedy", "name": "greedy bot"}` leaves that
    name in `record.seats`, which `_decorate` sends to EVERY caller, players included. The name
    inside the game (what models see) stays the old one; meta carries the unhidden name through
    a restart. Severity: medium - the table learns who plays what, which the contract forbids
    ("never at the table"). Fix: run `_hide_who_plays` on the new spec in `_replace_locked`
    (and on revalidated meta seats in `_open_saved`), like create does."""
    data = tmp_path / "d"
    seats = [{"kind": "person", "name": "Ada"},
             {"kind": "bot", "bot": "greedy", "name": "Robot"},
             {"kind": "person", "name": "Cleo"}]
    leaks: list[str] = []
    with Running(data) as one:
        made = one.create(seats)
        gid, host, seat0 = made["id"], made["host_token"], made["seat_tokens"]["0"]
        # the rule at create: a revealing name is replaced by a plain one (control, must hold)
        ctrl = one.create([{"kind": "person", "name": "Ada"},
                           {"kind": "bot", "bot": "greedy", "name": "greedy bot"},
                           {"kind": "person", "name": "Cleo"}])
        names = [s["name"] for s in one.view(ctrl["id"], ctrl["host_token"])["seats"]]
        assert not any("greedy" in n.lower() for n in names), names
        # the attack: replace seat 1 with a bot called after the bot
        status, obj = one.request("POST", f"/api/games/{gid}/replace",
                                  {"seat": 1, "spec": {"kind": "bot", "bot": "greedy", "name": "greedy bot"}},
                                  token=host)
        assert status == 200, obj
        view = one.view(gid, seat0)
        if "greedy" in view["seats"][1]["name"].lower():
            leaks.append("live seats list")
        # the name inside the game never changes (models keep the old name); only the list leaks
        assert view["players"][1]["name"] == "Robot", view["players"][1]["name"]
    with Running(data) as two:
        view = two.view(gid, seat0)
        if "greedy" in view["seats"][1]["name"].lower():
            leaks.append("after restart (meta carries it)")
    assert not leaks, f"the replaced seat's name leaks: {leaks}"


# -- subject 2: games returning after a restart ---------------------------------------------------

def test_a_person_cannot_act_on_a_restored_game_before_the_host_resumes(tmp_path, monkeypatch):
    """PROVEN MISTAKE (runner.py `submit` line 147: `if self._pause_ack: raise paused`;
    server.py `_register` calls pause(True) BEFORE start(), but the pause only binds once the
    runner thread's body reaches the pause branch and sets `_pause_ack`): a game restored after
    a restart opens paused, and the contract says it waits until the host resumes - yet an act
    with an old seat token can land in the window between `start()` returning and the thread
    noticing the pause. The window is a few milliseconds of thread scheduling; this test widens
    it deterministically (the same technique tests/test_runner_review.py uses for start races).
    Severity: low - it needs a client that acts without viewing first, and the host's resume
    still follows; but the pause must hold from the moment the game opens. Fix: have `pause(on)`
    set `_pause_ack = bool(on)` when no turn has begun (`_turn_begun is None`), or make submit
    refuse while `_pause_on and _turn_begun is None`."""
    data = tmp_path / "d"
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"},
             {"kind": "person", "name": "Cleo"}]
    from pactbreaker.bots import BOTS
    with Running(data) as one:
        made = one.create(seats)
        gid, host = made["id"], made["host_token"]
        status, obj = one.request("POST", f"/api/games/{gid}/pause", None, token=host)
        assert status == 200, obj
        assert wait_for(lambda: one.record(gid).status()["state"] in ("paused", "pausing"))
        # the turn order is random: act with the token of the seat whose turn it is
        active = one.record(gid).game.state.turn.seat
        seat_token = made["seat_tokens"][str(active)]
        number = one.view(gid, seat_token)["number"]
        action = BOTS["greedy"](seed=3).act(one.record(gid).game, active)
        assert action
        one.stop()

    # widen the real window: the runner thread's body must not run until released
    release = threading.Event()
    real_thread = threading.Thread

    class DelayedThread(real_thread):
        def __init__(self, *args, **kwargs):
            target, name = kwargs.get("target"), kwargs.get("name", "")
            if callable(target) and isinstance(name, str) and name.startswith("runner-"):
                kwargs["target"] = lambda *a: (release.wait(5), target(*a))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(rmod, "threading", types.SimpleNamespace(
        Thread=DelayedThread, Condition=threading.Condition, RLock=threading.RLock,
        Event=threading.Event))
    accepted = False
    with Running(data) as two:
        status, obj = two.request("POST", f"/api/games/{gid}/act",
                                  {"action": action, "number": number}, token=seat_token)
        # the game is paused: the act must be refused ...
        if status == 200:
            accepted = True  # ... but it landed in the window (the race)
        release.set()
        assert wait_for(lambda: two.record(gid).status()["state"] == "paused")
        # once the runner noticed the pause, the same act is refused - the window was the race
        number2 = two.view(gid, seat_token)["number"]
        status, obj = two.request("POST", f"/api/games/{gid}/act",
                                  {"action": action, "number": number2}, token=seat_token)
        assert status == 400 and obj["error"]["code"] == "paused", (status, obj)
    assert not accepted, "an act landed on a game that opened paused, before the host resumed"


def test_a_watcher_reads_only_the_public_game_while_it_runs(tmp_path):
    """SETTLED (pinned): while a game with people runs, a watcher (minds closed) gets the
    outsider view - no army count under fog, no private event - the public stream with every
    number nulled, and nothing else: thoughts, report and act are all 403."""
    with Running(tmp_path / "d") as one:
        seats = [{"kind": "bot", "bot": kind, "name": name}
                 for kind, name in (("greedy", "Ben"), ("defender", "Cleo"), ("defender", "Dan"))]
        seats.append({"kind": "person", "name": "Ada"})  # bots alone would be done before the last look
        made = one.create(seats, fog=True, pacts=False)
        gid, host = made["id"], made["host_token"]
        status, obj = one.request("POST", f"/api/games/{gid}/watch", {"minds": False}, token=host)
        assert status == 200 and obj["watch_token"]
        wtoken = obj["watch_token"]
        assert wait_for(lambda: len(one.record(gid).game.events) >= 2, timeout=8)
        view = one.view(gid, wtoken)
        assert view["you"]["role"] == "watch" and view["you"]["minds_open"] is False
        assert {t["armies"] for t in view["territories"]} == {None}  # the fog hides every count
        assert not any("clear_to" in e for e in view["events"])
        assert all(e["visible_to"] is None for e in view["events"])  # public only
        # the live stream: the public game, numbers nulled
        lines, stop = [], threading.Event()
        reader = threading.Thread(target=_read_stream,
                                  args=(one.base, f"/api/games/{gid}/live", wtoken, lines, stop),
                                  daemon=True)
        reader.start()
        time.sleep(0.8)
        stop.set()
        reader.join(timeout=5)
        events = [r["data"] for r in lines if r.get("kind") == "event"]
        assert events, "the watcher got no event on the stream"
        for data in events:
            assert data.get("visible_to") is None
            for key in ("armies", "defenders", "lost", "killed", "armies_due", "best_chance"):
                if key in data:
                    assert data[key] is None, data
        # nothing else: no thoughts, no report, no act
        for method, path, body in (("GET", f"/api/games/{gid}/thoughts", None),
                                   ("GET", f"/api/games/{gid}/export", None),
                                   ("POST", f"/api/games/{gid}/act", {"action": {"type": "end_turn"},
                                                                     "number": 0})):
            status, obj = one.request(method, path, body, token=wtoken)
            assert status == 403, (method, path, status, obj)


def test_swapped_or_damaged_token_files_grant_nothing(tmp_path):
    """SETTLED (pinned): a watch hash in game-tokens.json and a host hash in watch-tokens.json
    are both dropped by the vault cleaners, so no old token wakes the game; a damaged file
    leaves the vault empty and the server up."""
    data = tmp_path / "d"
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}]
    with Running(data) as one:
        made = one.create(seats)
        gid, host, seat0 = made["id"], made["host_token"], made["seat_tokens"]["0"]
        status, obj = one.request("POST", f"/api/games/{gid}/watch", {}, token=host)
        assert status == 200 and obj["watch_token"]
        wtoken = obj["watch_token"]
        one.stop()

    def sha(token):
        return hashlib.sha256(token.encode()).hexdigest()

    game_vault = data / "game-tokens.json"
    watch_vault = data / "watch-tokens.json"
    game_vault.write_text(json.dumps({"games": {gid: {"watch": sha(host)}}}), encoding="utf-8")
    watch_vault.write_text(json.dumps({"games": {gid: {"host": sha(seat0), "minds": False}}}),
                           encoding="utf-8")
    with Running(data) as two:
        for token in (host, seat0, wtoken):
            status, obj = two.request("GET", f"/api/games/{gid}", token=token)
            assert status == 404, (status, obj)  # the swap grants nothing
        game_vault.write_text("{broken", encoding="utf-8")
        watch_vault.write_text("{broken", encoding="utf-8")
    with Running(data) as three:
        status, obj = three.request("GET", "/api/games")
        assert status == 403, obj  # the server is up
        for token in (host, seat0, wtoken):
            status, obj = three.request("GET", f"/api/games/{gid}", token=token)
            assert status == 404, (status, obj)


def test_two_first_requests_at_the_same_moment_open_one_runner(tmp_path):
    """SETTLED (pinned): two requests with two different old tokens at the same moment restore
    the game once - the double check under the server lock - and both get the paused view."""
    data = tmp_path / "d"
    seats = [{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}]
    with Running(data) as one:
        made = one.create(seats)
        gid, host, seat0, seat1 = made["id"], made["host_token"], made["seat_tokens"]["0"], made["seat_tokens"]["1"]
        one.stop()
    with Running(data) as two:
        barrier = threading.Barrier(2)
        results: list[tuple] = []

        def first(token):
            barrier.wait(5)
            results.append(two.request("GET", f"/api/games/{gid}", token=token))

        threads = [threading.Thread(target=first, args=(token,), daemon=True)
                   for token in (seat0, seat1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=8)
        assert len(results) == 2 and all(status == 200 for status, _ in results), results
        assert len([r for r in two.httpd.games() if r.id == gid]) == 1  # one record, one runner
        assert wait_for(lambda: sum(1 for t in threading.enumerate()
                                    if t.name.startswith(f"runner-{gid}")) == 1, timeout=3)
        numbers = {obj["number"] for _, obj in results}
        assert len(numbers) == 1, numbers  # the same paused view for both


# -- subject 3: the paid-model spending limit -----------------------------------------------------

def test_every_ask_costs_exactly_one_and_the_limit_never_passes(tmp_path):
    """SETTLED (pinned): one Budget is shared by all cloud seats; `Budget.take` spends one
    before the request goes out, so requests seen == budget.used at every moment, the limit is
    never passed (UsedUp -> the game waits offline), the talk question costs one like any
    question, raising the limit lets the game run on to the new limit, and a fork gets a fresh
    Budget while the old one stands. All seats get a working character, so the order of turns
    cannot change the counts: every seat's first question is its talk question."""
    pretend = PretendLLM(characters=("alpha", "beta", "gamma"), delay=0.02).start()
    try:
        with Running(tmp_path / "d") as one:
            admin = one.httpd.admin_token
            model_ids = []
            for name in ("alpha", "beta", "gamma"):
                status, obj = one.request("POST", "/api/models",
                                          {"name": name, "url": pretend.url, "model": name, "cloud": True},
                                          token=admin)
                assert status == 201, obj
                model_ids.append(obj["id"])
            made = one.create([{"kind": "llm", "name": "A", "model_id": model_ids[0]},
                               {"kind": "llm", "name": "B", "model_id": model_ids[1]},
                               {"kind": "llm", "name": "C", "model_id": model_ids[2]}],
                              extra={"cloud_requests": 4},
                              talk_question=True, messages_per_turn=1, pacts=False)
            gid, host = made["id"], made["host_token"]
            record = one.record(gid)
            assert record.budget is not None and record.budget.limit == 4
            # round 1 places starting armies (3 asks); round 2 opens with the talk question;
            # the next seat's talk question hits the limit
            assert wait_for(lambda: record.status()["state"] == "offline", timeout=8)
            used, seen = record.budget.used, len(pretend.requests)
            assert used == seen == 4, (used, seen)  # one ask, one take, one request
            assert record.budget.used <= record.budget.limit
            # the talk question went (round 1 is the placement phase, no talk there)
            assert any('"message": null when you do not want to talk'
                       in json.loads(body)["messages"][1]["content"]
                       for _, body in pretend.requests)
            # raise the limit: resume brings three more from now on; the game runs on to the new limit
            status, obj = one.request("POST", f"/api/games/{gid}/resume", {"cloud_requests": 3}, token=host)
            assert status == 200, obj
            assert record.budget.limit == 7  # allow(more): limit = used + more
            assert wait_for(lambda: record.status()["state"] == "offline", timeout=8)
            used, seen = record.budget.used, len(pretend.requests)
            assert used == seen == 7, (used, seen)  # the take at the limit raised UsedUp, not passed it
            assert record.budget.used <= record.budget.limit
            # a fork gets a fresh Budget from its own body; the old one stands
            event_no = len(record.game.events)  # the last saved event has a snapshot to copy from
            status, obj = one.request("POST", f"/api/games/{gid}/fork",
                                      {"event_no": event_no, "cloud_requests": 2}, token=host)
            assert status == 201, obj
            forked = one.record(obj["id"])
            assert forked.budget is not None and forked.budget.limit == 2 and forked.budget.used == 0
            assert record.budget.used == 7 and record.budget.limit == 7  # unchanged by the fork
    finally:
        pretend.stop()


# -- subject 4: fog of war and pact_yield ----------------------------------------------------------

def test_yield_stops_the_round_the_pact_breaks_ends_or_the_partner_falls():
    """SETTLED (pinned): the same-round sequences - paid while the ceasefire is active and the
    partner alive, nothing the round it breaks, ends by time or the partner is knocked out."""
    def state(round=2):
        from pactbreaker.model import GameState, Player, Settings
        from pactbreaker.worldmap import small_map
        game_state = GameState(
            settings=Settings(players=4, pact_yield=2, pacts=True),
            world=small_map(),
            players=[Player(i, f"P{i}") for i in range(4)],
            order=[0, 1, 2, 3],
            owner=[0] * len(small_map().territories),
            armies=[3] * len(small_map().territories),
            turn=Turn(seat=0),
            round=round,
        )
        game_state.pacts.append(Pact(id=1, a=0, b=1,
                                     terms={"kind": "ceasefire", "rounds": 3, "secret": False},
                                     signed_round=1, last_round=4))
        return game_state

    def emit(type_, data, visible_to=None):  # noqa: A002 - contract name
        pass

    s = state()
    assert pacts.ceasefire_yield(s, 0) == 2 and pacts.ceasefire_yield(s, 1) == 2  # both parties paid
    assert pacts.ceasefire_yield(s, 2) == 0  # a stranger pays nothing
    broken = state()
    pacts.on_attack(broken, 0, 1, emit)  # broken in the same round
    assert broken.pacts[0].status == "broken" and pacts.ceasefire_yield(broken, 0) == 0
    knocked = state()
    pacts.on_eliminated(knocked, 1, emit)  # the partner knocked out in the same round
    knocked.players[1].alive = False
    assert knocked.pacts[0].status == "void" and pacts.ceasefire_yield(knocked, 0) == 0
    ending = state(round=4)
    pacts.on_round_end(ending, emit)  # ends by time, last_round reached
    assert ending.pacts[0].status != "active" and pacts.ceasefire_yield(ending, 0) == 0
    assert pacts.ceasefire_yield(state(round=3), 0) == 2  # the round before it ends still pays


def test_the_yield_number_stays_hidden_under_fog():
    """SETTLED (pinned): the yield moves the public reinforcement number, so under fog it is
    hidden like any other army number - only the active seat (and knocked-out seats) see it;
    the partner and a watching host get None."""
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.worldmap import small_map

    game = Game.new(make("quick", players=4, fog=True, pacts=True, pact_yield=2),
                    small_map(), SecretDice(key=b"review12".ljust(32, b"0")), ["A", "B", "C", "D"])
    state = game.state
    state.pacts.append(Pact(id=1, a=0, b=1,
                            terms={"kind": "ceasefire", "rounds": 3, "secret": False},
                            signed_round=1, last_round=4))
    state.round = 2
    state.turn = Turn(seat=1)
    data = {"seat": 1, "armies_due": 7, "best_chance": 0.5}  # base 5 + 2 yield
    clear = engine._fog_clear_to("turn_started", data, state, list(state.owner))
    event = {"type": "turn_started", "data": data, "visible_to": None, "clear_to": clear}
    assert views.events_for([event], 1)[0]["data"]["armies_due"] == 7  # the active seat
    assert views.events_for([event], 0)[0]["data"]["armies_due"] is None  # the partner, not active
    assert views.events_for([event], 4)[0]["data"]["armies_due"] is None  # a watching host

def test_an_old_state_on_its_way_never_undoes_a_pause(tmp_path):
    """A state queued before a pause but sent after it made the page show "Pause" on a paused game: what is
    sent is the state of now; and everybody at the table hears of a pause, not only the host."""
    with Running(tmp_path / "d") as one:
        made = one.create([{"kind": "person", "name": "Ada"}, {"kind": "person", "name": "Ben"}])
        gid, host, seat0 = made["id"], made["host_token"], made["seat_tokens"]["0"]
        lines, stop = [], threading.Event()
        reader = threading.Thread(target=_read_stream, args=(one.base, f"/api/games/{gid}/live", seat0, lines, stop), daemon=True)
        reader.start()
        states = lambda: [r["data"]["state"] for r in lines if r.get("kind") == "status"]
        assert wait_for(lambda: states())
        old = one.record(gid).status()
        assert old["state"] in ("waiting", "running")
        status, obj = one.request("POST", f"/api/games/{gid}/pause", None, token=host)
        assert status == 200 and obj["status"]["state"] in ("pausing", "paused")
        assert wait_for(lambda: states()[-1] in ("pausing", "paused")), states()  # a player hears it
        count = len(states())
        one.record(gid).hub.publish("status", old)  # the late one
        assert wait_for(lambda: len(states()) > count)
        assert states()[-1] in ("pausing", "paused"), states()
        status, _ = one.request("POST", f"/api/games/{gid}/resume", None, token=host)
        assert status == 200
        assert wait_for(lambda: states()[-1] in ("waiting", "running")), states()
        stop.set()
        reader.join(timeout=5)
