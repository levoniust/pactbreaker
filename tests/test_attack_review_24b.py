"""Attack round 24, part B (newest changes, back end only). Second reader; no src/ changes.

Subjects: the last twelve commits touching src/pactbreaker outside web, with the
new joint-target signing-turn rule first: only attacks after the signing count
(plague.tried_target / _since_signing, Pact.signed_turn / fail_since / took_since).
Also _fog_clear_to, _freed, drawn-map overlap, elo, series/tournament/setup_of,
runner new_person / save-failure retry, estimate, ModelBook identity/_gone,
shared-border taken/border_lands/on_captured, saved games whose model was removed,
and saved games (export/import/fork, damaged/cut-off files, full-disk writes).
Every test is timeout(30) and kept well under 3 s; ports come from the system (0).
A strict xfail is used only for a mistake proved through the real code.
"""
from __future__ import annotations

import copy
import http.client
import json
import os
import threading
import time

import pytest

from pactbreaker import estimate, maps, pacts, plague, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.elo import Scoreboard, setup_key, update
from pactbreaker.engine import Game
from pactbreaker.model import RuleError, Settings
from pactbreaker.models import ModelBook
from pactbreaker.runner import Runner
from pactbreaker.series import Series, schedule
from pactbreaker.store import SaveError, Store, TokenVault
from pactbreaker.tournament import Tournaments
from pactbreaker.worldmap import small_map

T = pytest.mark.timeout(30)

SETTINGS = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
OWNER = [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2]


def _new(rolls, settings=SETTINGS, owner=OWNER):
    return Game.new(settings, small_map(), ScriptedDice(rolls=rolls, picks=[]),
                    ["P0", "P1", "P2"], order=[0, 1, 2], owner=list(owner))


def _place(game, seat, tid):
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place", "placements": [{"territory": tid, "armies": due}]})


def _attack(game, seat, src, owner_seat):
    dst = next(n for n in game.state.world.neighbours(src) if game.state.owner[n] == owner_seat)
    game.act(seat, {"type": "attack", "from": src, "to": dst, "stop_when_armies_left": 1})
    return dst


def _sign_joint(game, frm, to, target=1, rounds=2):
    game.act(frm, {"type": "offer", "to": to,
                   "terms": {"kind": "joint_target", "rounds": rounds, "secret": False,
                             "stakes": {}, "sweeteners": {}, "target": target}, "sources": []})
    game.act(to, {"type": "answer", "id": game.state.turn.open[0]["id"], "answer": "accept", "sources": []})
    return game.state.pacts[-1]


# ---------------------------------------------------------------- joint target, signing turn

@T
def test_pre_signing_capture_alone_does_not_count():
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)
    _attack(game, 0, 1, 1)
    assert game.state.owner[2] == 0  # setup really captured
    _sign_joint(game, 0, 2)
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_post_signing_risk_alone_counts_and_pre_signing_risk_is_ignored():
    # One risky failed attack before signing (free 4, lost 2) and one weak failed
    # attack after (free 1, lost 1): only the weak one may count, and it is below need.
    game = _new([6, 1, 1, 6, 6, 6, 1, 1, 6, 6] * 3)
    _place(game, 0, 1)
    _attack(game, 0, 1, 1)
    _sign_joint(game, 0, 2)
    assert game.state.pacts[-1].fail_since == 1.0 and game.state.pacts[-1].took_since is False
    _attack(game, 0, 0, 1)
    assert 0 < 1.0 - game.state.pacts[-1].fail_since < 0.5 * game.state.turn.best_by_target[1]
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_post_signing_risk_counts():
    game = _new([6, 1, 1, 6, 6] * 5)
    _place(game, 0, 1)
    _sign_joint(game, 0, 2)
    _attack(game, 0, 1, 1)
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_restart_mid_turn_keeps_only_post_signing_attacks():
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)
    _attack(game, 0, 1, 1)
    _sign_joint(game, 0, 2)
    restored = Game.from_dict(game.to_dict(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 5, picks=[]))
    assert restored.state.pacts[-1].signed_turn == restored.state.turn_no
    assert restored.state.pacts[-1].fail_since == 1.0
    restored.act(0, {"type": "end_turn"})
    assert restored.state.pacts[-1].tried == []


@T
def test_old_save_without_signing_turn_fields_keeps_the_rule_it_was_signed_under():
    """Intended: both signed when an earlier attack in the turn still counted; it holds for that one turn."""
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)
    _attack(game, 0, 1, 1)
    _sign_joint(game, 0, 2)
    doc = game.to_dict()
    for pact in doc["state"]["pacts"]:
        for key in ("signed_turn", "fail_since", "took_since"):
            pact.pop(key, None)
    restored = Game.from_dict(doc, ScriptedDice(rolls=[6, 6, 6, 1, 1] * 5, picks=[]))
    assert restored.state.pacts[-1].signed_turn == -1  # setup: really an old save
    restored.act(0, {"type": "end_turn"})
    assert restored.state.pacts[-1].tried == [0]


@T
def test_replacement_in_same_turn_resets_since_signing():
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)
    first_id = _sign_joint(game, 0, 2).id
    _attack(game, 0, 1, 1)
    assert next(p for p in game.state.pacts if p.id == first_id).took_since is True
    second = _sign_joint(game, 0, 2)
    assert second.id != first_id and game.state.pacts[-1].fail_since == 1.0 and game.state.pacts[-1].took_since is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_recipient_turn_after_signing_counts_whole_turn():
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)
    _sign_joint(game, 0, 2)
    game.act(0, {"type": "end_turn"})
    _place(game, 1, 2)
    game.act(1, {"type": "end_turn"})
    _place(game, 2, 7)
    _attack(game, 2, 7, 1)
    game.act(2, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [2]


@T
def test_joint_pact_signed_with_stakes_and_freed_reuse_resets_try():
    game = _new([6, 6, 6, 1, 1] * 5)
    _place(game, 0, 1)  # territory 1 has 5 armies
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                           "stakes": {0: 1, 2: 0}, "sweeteners": {}, "target": 1},
                 "sources": [{"territory": 0, "armies": 1}]})
    game.act(2, {"type": "answer", "id": game.state.turn.open[0]["id"], "answer": "accept", "sources": []})
    first_id = game.state.pacts[-1].id
    _attack(game, 0, 1, 1)
    assert next(p for p in game.state.pacts if p.id == first_id).took_since is True
    # Replace, reusing the same stake on the same land.
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                           "stakes": {0: 1, 2: 0}, "sweeteners": {}, "target": 1},
                 "sources": [{"territory": 0, "armies": 1}]})
    game.act(2, {"type": "answer", "id": game.state.turn.open[0]["id"], "answer": "accept", "sources": []})
    assert next(p for p in game.state.pacts if p.id == first_id).status == "ended" and game.state.pacts[-1].took_since is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_tried_target_directly_uses_since_signing_in_signing_turn():
    game = _new([6, 6, 6, 1, 1] * 3)
    _place(game, 0, 1)
    _attack(game, 0, 1, 1)
    pact = _sign_joint(game, 0, 2)
    assert plague.tried_target(game.state, pact) is False
    _attack(game, 0, 0, 1)  # weak post-signing attack, still below need, but recorded
    assert game.state.pacts[-1].fail_since < 1.0


# ---------------------------------------------------------------- fog

@T
def test_fog_loser_sees_rolls_but_not_advance_after_losing_an_isolated_land():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99, fog=True)
    game = _new([6, 6, 6, 1, 1] * 3, settings=settings, owner=[0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 1, 2])
    _place(game, 0, 1)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    seen = {e["type"]: e["data"] for e in views.events_for(game.events, 1)
            if e["type"] in ("roll", "conquered", "attack_ended")}
    assert "roll" in seen and seen["roll"]["attack_loss"] == 0
    assert seen["conquered"]["armies"] is None
    assert seen["attack_ended"]["lost"] is None and seen["attack_ended"]["killed"] is None
    assert seen["attack_ended"]["captured"] is True
    assert [t["armies"] for t in views.view(game, 1)["territories"] if t["id"] == 2] == [None]


@T
def test_fog_clear_to_uses_previous_owner_for_black_death():
    # A seat that still owns other land, but whose land was emptied by plague, is
    # added for that land's per-land event by the pre-event owner.
    from pactbreaker.model import GameState, Phase, Player, Turn
    from pactbreaker.worldmap import small_map as sm

    state = GameState(settings=Settings(fog=True), world=sm(),
                      players=[Player(seat=i, name=f"P{i}") for i in range(3)],
                      order=[0, 1, 2], owner=[0, 1, 2] + [None] * 9,
                      armies=[3, 1, 1] + [0] * 9, turn=Turn(seat=0), phase=Phase.REINFORCE, turn_no=0)
    # _fog_clear_to is reached through a real emit; check the helper directly.
    from pactbreaker.engine import _fog_clear_to
    data = {"seat": 0, "loss": 1, "territories": [[0, 1]], "emptied": [0]}
    clear = _fog_clear_to("black_death", data, state, [0, 1, 2] + [None] * 9)
    assert clear and 0 in clear[0]


# ---------------------------------------------------------------- _freed / pacts

@T
def test_freed_reuse_same_kind_and_not_other_kind():
    game = _new([6, 6, 6, 1, 1] * 3)
    _place(game, 0, 1)
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                   "stakes": {0: 3}, "sweeteners": {}}, "sources": [{"territory": 1, "armies": 3}]})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    # Same kind: stake 4 on the same land is allowed (old stake freed, 5-4=1 left).
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                   "stakes": {0: 4}, "sweeteners": {}}, "sources": [{"territory": 1, "armies": 4}]})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].stakes[0] == [[1, 4]]
    game.act(0, {"type": "end_turn"})
    assert game.state.armies[1] == 1 and game.state.pacts[-1].collected is True


@T
def test_freed_does_not_free_sweetener():
    game = _new([6, 6, 6, 1, 1] * 3)
    _place(game, 0, 1)
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                   "stakes": {}, "sweeteners": {0: 2}}, "sources": [{"territory": 1, "armies": 2}]})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                       "stakes": {0: 3}, "sweeteners": {}}, "sources": [{"territory": 1, "armies": 3}]})
    assert game.state.armies[1] == 5  # refused offer changed nothing


@T
def test_taken_land_no_longer_breaks_shared_border():
    game = _new([6, 6, 6, 1, 1] * 5, owner=[0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    _place(game, 0, 0)
    # Border land 1 is owned by 1 and adjacent to 0; cap 1's land at 1.
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "shared_border", "rounds": 2, "secret": False,
                                                   "stakes": {}, "sweeteners": {}, "max_armies": 1, "borders": [1]},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].taken == []
    # Seat 0 attacks and takes land 1, moving many armies in: it is now taken.
    _attack(game, 0, 0, 1)
    assert game.state.owner[1] == 0
    assert game.state.pacts[-1].taken == [1]
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].status == "active"
    assert pacts.border_lands(game.state.pacts[-1]) == []


# ---------------------------------------------------------------- maps

def _square_land(name, x0, y0, size, region=0):
    return {"name": name, "region": region, "x": x0 + size / 2, "y": y0 + size / 2,
            "polygon": [[x0, y0], [x0 + size, y0], [x0 + size, y0 + size], [x0, y0 + size]]}


@T
def test_check_map_refuses_far_polygon_point_without_neighbour_search(monkeypatch):
    called = []
    orig = maps.border_neighbours
    monkeypatch.setattr(maps, "border_neighbours", lambda polys: called.append(polys) or orig(polys))
    lands = [_square_land(f"L{i}", i * 100, 0, 90) for i in range(6)]
    lands[0]["polygon"][0] = [20000, 0]
    problems = maps.check_map({"name": "far", "lands": lands, "regions": [{"name": "R"}], "sea": []})
    assert problems
    assert not called


@T
def test_check_map_overlap_and_touching():
    overlapping = [_square_land("A", 0, 0, 100), _square_land("B", 50, 0, 100)] + \
                  [_square_land(f"L{i}", 300 + i * 100, 0, 90) for i in range(4)]
    assert any("overlap" in p for p in maps.check_map({"name": "o", "lands": overlapping, "regions": [{"name": "R"}], "sea": []}))
    touching = [_square_land("A", 0, 0, 100), _square_land("B", 100, 0, 100)] + \
               [_square_land(f"L{i}", 300 + i * 100, 0, 90) for i in range(4)]
    problems = maps.check_map({"name": "t", "lands": touching, "regions": [{"name": "R"}], "sea": []})
    assert not any("overlap" in p for p in problems)


@T
def test_mapbook_full_disk_write_leaves_no_temp_and_no_memory_entry(tmp_path, monkeypatch):
    book = maps.MapBook(str(tmp_path / "maps"))
    data = {"name": "ok", "lands": [_square_land(f"L{i}", i * 100, 0, 100) for i in range(6)],
            "regions": [{"name": "R"}], "sea": []}
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        book.save(data)
    assert len(book) == 0
    assert not list((tmp_path / "maps").glob("*.tmp*"))


# ---------------------------------------------------------------- elo

@T
def test_elo_update_is_zero_sum_and_skips_same_setup():
    before = {"a| |": 1500.0, "b| |": 1500.0}
    after = update(before, [["a| |"], ["b| |"]])
    assert after["a| |"] > 1500.0 and after["b| |"] < 1500.0
    assert after["a| |"] + after["b| |"] == pytest.approx(3000.0)
    assert update({"x| |": 1600.0}, [["x| |", "x| |"]])["x| |"] == 1600.0


@T
def test_elo_scoreboard_duplicate_id_and_failed_save_rollback(tmp_path, monkeypatch):
    board = Scoreboard(tmp_path / "elo.json")
    board.record({"ranking": [["a"], ["b"]], "id": "g1"})
    board.record({"ranking": [["b"], ["a"]], "id": "g1"})  # duplicate: ignored
    assert sum(r["games"] for r in board.table()) == 2
    assert len(board.history("a")) == 1
    real_save = board._save
    def fail(*a, **k):
        raise OSError("full")
    monkeypatch.setattr(board, "_save", fail)
    with pytest.raises(OSError):
        board.record({"ranking": [["a"], ["b"]], "id": "g2"})
    monkeypatch.setattr(board, "_save", real_save)
    board.record({"ranking": [["a"], ["b"]], "id": "g2"})  # can be recorded again
    assert len(board.history("a")) == 2


@T
def test_setup_key_escaping_keeps_pipe_and_backslash_distinct():
    assert setup_key("a|b", "", None) != setup_key("a", "|b", None)
    assert setup_key("a\\b", "", None) != setup_key("a", "b", None)


@T
def test_elo_concurrent_records_land_exactly_once_each(tmp_path):
    board = Scoreboard(tmp_path / "elo.json")
    errors = []
    def work(i):
        try:
            board.record({"ranking": [["a"], ["b"]], "id": f"g{i}"})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=work, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert not errors and len(board.history("a")) == 12


# ---------------------------------------------------------------- series / tournament

@T
def test_schedule_rotates_every_entrant_through_every_seat_once():
    entrants = [{"name": f"E{i}"} for i in range(3)]
    games = schedule([1], entrants, 3, [{}])
    assert len(games) == 3
    for seat in range(3):
        assert sorted(g["seats"][seat]["name"] for g in games) == ["E0", "E1", "E2"]


@T
def test_series_restart_skips_done_and_replays_truncated_last_line(tmp_path):
    calls = []
    class FakeRunner:
        def __init__(self, spec, settings):
            self.spec = spec
            player = type("P", (), {"seat": 0, "rank": 1, "pacts_kept": 0, "pacts_broken": 0})()
            self.game = type("G", (), {"state": type("S", (), {"players": [player], "owner": [0]})(),
                                       "events": [{"type": "game_over", "data": {"ranking": [[0]]}, "seat": 0}]})()
            self.counted = True
        def start(self):
            calls.append(self.spec["id"])
        def status(self):
            return {"state": "over"}
    def make(spec, settings):
        return FakeRunner(spec, settings)
    games = [{"id": "g1", "world_seed": 1, "seats": [{"name": "A"}], "variant": {}},
             {"id": "g2", "world_seed": 1, "seats": [{"name": "A"}], "variant": {}}]
    series = Series(tmp_path, games, Settings(), make)
    # A finished g1, then a crash truncated the g2 line.
    (tmp_path / "results.jsonl").write_text('{"id": "g1", "ranking": [[0]], "seats": [{"name": "A"}], "per_seat": [{"seat": 0, "entrant": {"name": "A"}, "place": 1}]}\n{"id": "g2", "rank')
    series.run()
    assert calls == ["g2"]  # g1 skipped, truncated g2 replayed once
    assert len([l for l in (tmp_path / "results.jsonl").read_text().splitlines() if '"id": "g2"' in l]) == 1


@T
def test_tournament_parallel_pieces_are_disjoint_and_complete(tmp_path):
    made = []
    class FakeRunner:
        def __init__(self, spec, settings):
            self.spec = spec
            players = [type("P", (), {"seat": i, "rank": i + 1, "pacts_kept": 0, "pacts_broken": 0})() for i in range(2)]
            self.game = type("G", (), {"state": type("S", (), {"players": players, "owner": [0, 1]})(),
                                       "events": [{"type": "game_over", "data": {"ranking": [[0], [1]]}, "seat": 0}]})()
            self.counted = True
        def start(self):
            made.append(self.spec["id"])
        def status(self):
            return {"state": "over"}
    tourney = Tournaments(tmp_path, lambda spec, settings: FakeRunner(spec, settings))
    sid = tourney.create("t", {"players": 2}, [{"name": "A", "bot": "greedy"}, {"name": "B", "bot": "defender"}],
                         worlds=2, parallel=2)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and tourney.state(sid) != "done":
        time.sleep(0.05)
    assert tourney.state(sid) == "done"
    assert len(set(made)) == len(made)  # no game played twice


# ---------------------------------------------------------------- models / estimate

@T
def test_modelbook_identity_survives_remove_and_restart_and_add(tmp_path):
    path = tmp_path / "models.json"
    book = ModelBook(path)
    mid = book.add("M", "http://127.0.0.1:9/v1", "m1", key="SECRET", effort="low")
    assert book.identity(mid) == ("m1", "low")
    book.remove(mid)
    assert book.list() == [] and book.identity(mid) == ("m1", "low")
    other = book.add("N", "http://127.0.0.1:9/v1", "m2", effort="xhigh")
    assert book.identity(mid) == ("m1", "low") and book.identity(other) == ("m2", "xhigh")
    assert ModelBook(path).identity(mid) == ("m1", "low")
    assert "SECRET" not in path.read_text()
    assert book.identity(123) is None and book.identity(["x"]) is None
    with pytest.raises(RuleError):
        book.remove(mid)


@T
def test_estimate_orders_and_rejects_bad_seconds():
    settings = Settings(players=3, territories=24)
    low, exp, high = estimate.decisions(settings)
    assert 0 < low <= exp <= high
    assert estimate.duration(settings, [{"seconds": 2.0}, {}, {"seconds": 4.0}])["expected"] > 0
    with pytest.raises(ValueError):
        estimate.duration(settings, [{"seconds": True}])
    with pytest.raises(ValueError):
        estimate.duration(settings, [{"seconds": float("nan")}])


@T
def test_pacebook_keys_escape_and_share_between_instances(tmp_path):
    path = tmp_path / "pace.json"
    first = estimate.PaceBook(path)
    for _ in range(12):
        first.add("a|b", "low", 1, 2.0)
    second = estimate.PaceBook(path)
    assert second.seconds("a|b", "low") == pytest.approx(2.0)
    assert second.seconds("a", "|b") is None


# ---------------------------------------------------------------- runner: person + save failure

def _bot_game(tmp_path, store_fail_once=False):
    game = Game.new(Settings(players=2, start_pool=0, final_plague_round=0, idle_turns=99),
                    small_map(), SecretDice(key=bytes(range(32))), ["P0", "P1"],
                    order=[0, 1], owner=[0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1])
    store = Store(tmp_path / "s.db")
    gid = store.create(game, game.dice, {"seats": []})
    seats = [{"kind": "bot", "name": "A", "bot": "greedy"}, {"kind": "bot", "name": "B", "bot": "greedy"}]
    if store_fail_once:
        real_append = store.append
        state = {"failed": False}
        def flaky(*args, **kwargs):
            if not state["failed"] and any(e["type"] == "placed" for e in kwargs.get("new_events", args[-1] if args else [])):
                state["failed"] = True
                raise OSError("disk full")
            return real_append(*args, **kwargs)
        store.append = flaky
    return game, store, gid, seats


@T
def test_runner_bot_game_with_one_failed_save_matches_clean_run(tmp_path, monkeypatch):
    from pactbreaker import runner as rmod
    monkeypatch.setattr(rmod, "OFFLINE_RETRY_SECONDS", 0.05)
    clean_game, clean_store, clean_id, seats = _bot_game(tmp_path / "clean")
    clean = Runner(clean_game, seats, clean_store, clean_id)
    clean.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and clean.status()["state"] != "over":
        time.sleep(0.02)
    assert clean.status()["state"] == "over"
    clean.stop()

    game, store, gid, _ = _bot_game(tmp_path / "flaky", store_fail_once=True)
    runner = Runner(game, seats, store, gid)
    runner.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and runner.status()["state"] != "over":
        time.sleep(0.02)
    assert runner.status()["state"] == "over"
    runner.stop()
    assert [(e["type"], e["data"]) for e in clean_game.events] == [(e["type"], e["data"]) for e in game.events]


@T
def test_new_person_drops_only_that_seats_deadline(tmp_path):
    game, store, gid, _ = _bot_game(tmp_path)
    seats = [{"kind": "person", "name": "A", "time_limit": 60, "reply_limit": 60},
             {"kind": "bot", "name": "B", "bot": "greedy"}]
    runner = Runner(game, seats, store, gid)
    runner._deadlines[(0, "turn", 0)] = 1000.0
    runner._deadlines[(1, "turn", 0)] = 1000.0
    runner.new_person(0)
    assert (0, "turn", 0) not in runner._deadlines and (1, "turn", 0) in runner._deadlines


# ---------------------------------------------------------------- saved games

def _secret_game():
    return Game.new(Settings(players=2, start_pool=0, final_plague_round=0, idle_turns=99),
                    small_map(), SecretDice(key=bytes(range(32))), ["P0", "P1"],
                    order=[0, 1], owner=[0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1])


@T
def test_store_export_import_fork_and_damaged_files(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _secret_game()
    gid = store.create(game, game.dice, {"seats": [], "counted": True})
    data = store.export(gid)
    imported = store.import_(data)
    assert store.load(imported)[1]["counted"] is False
    # Cut off and tampered exports are refused, nothing inserted.
    with pytest.raises(SaveError):
        store.import_(data[:-10])
    doc = json.loads(data)
    doc["meta"]["tampered"] = True
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    forked = store.fork(gid, len(game.events))
    fgame, fmeta = store.load(forked)
    assert fmeta["counted"] is False and fgame.events[0]["type"] == "dice_changed"
    assert fgame.dice.fingerprint() != game.dice.fingerprint()
    with pytest.raises(SaveError):
        store.fork(gid, 999)


@T
def test_store_append_wrong_tail_is_refused_and_load_still_works(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _secret_game()
    gid = store.create(game, game.dice, {})
    with pytest.raises(ValueError):
        store.append(gid, game, [{"no": 99, "type": "bogus", "data": {}}])
    loaded, _ = store.load(gid)
    assert len(loaded.events) == len(game.events)


@T
def test_store_two_instances_load_same_events(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _secret_game()
    gid = store.create(game, game.dice, {"a": 1})
    assert Store(tmp_path / "s.db").load(gid)[0].events == game.events


@T
def test_tokenvault_short_write_then_error_keeps_good_file(tmp_path, monkeypatch):
    path = tmp_path / "tokens.json"
    vault = TokenVault(path)
    assert vault.set_game("g1", "a" * 64, {0: "b" * 64})
    calls = {"n": 0}
    real_write = os.write
    def flaky(fd, data):
        calls["n"] += 1
        if calls["n"] == 1:
            return 3  # short write, then the next attempt fails (full disk)
        raise OSError("full")
    monkeypatch.setattr(os, "write", flaky)
    assert vault.set_game("g2", "c" * 64, {}) is False
    monkeypatch.setattr(os, "write", real_write)
    assert TokenVault(path).get("g1") is not None
    assert not list(tmp_path.glob(".*.tmp.*"))


@T
def test_store_full_disk_append_rolls_back_runner_commit(tmp_path):
    # A Store whose append raises once: Runner._commit must restore the game exactly.
    from pactbreaker.runner import SaveFailed
    game, store, gid, seats = _bot_game(tmp_path)
    real_append = store.append
    def flaky(*args, **kwargs):
        raise OSError("full")
    store.append = flaky
    runner = Runner(game, seats, store, gid)
    before_events, before_armies = len(game.events), list(game.state.armies)
    due = game.state.turn.armies_due
    assert due == 5 and game.state.phase.value == "reinforce"  # setup
    place = lambda: game.act(0, {"type": "place", "placements": [{"territory": game.state.owned(0)[0], "armies": due}]})
    with pytest.raises(SaveFailed):
        runner._commit(place)
    assert len(game.events) == before_events and list(game.state.armies) == before_armies
    store.append = real_append
    runner._commit(place)
    assert len(game.events) > before_events


# ---------------------------------------------------------------- server: model gone

def _start_server(data_dir):
    from pactbreaker.server import GameServer
    httpd = GameServer(("127.0.0.1", 0), data_dir)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    admin = open(os.path.join(data_dir, "admin-token"), encoding="utf-8").read().strip()
    return httpd, thread, httpd.server_address[1], admin


class _Client:
    def __init__(self, port):
        self.port = port
    def req(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload


@pytest.fixture()
def server(tmp_path):
    httpd, thread, port, admin = _start_server(str(tmp_path / "data"))
    try:
        yield _Client(port), httpd, admin
    finally:
        httpd.stop_games()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)


@T
def test_server_stop_then_continue_with_removed_model_is_409_then_replace_allows_it(server):
    client, _httpd, admin = server
    _, model = client.req("POST", "/api/models", {"name": "M", "url": "http://127.0.0.1:9/v1", "model": "m1"}, token=admin)
    status, game = client.req("POST", "/api/games", {"settings": {"players": 2, "territories": 12, "regions": 3},
                                                     "seats": [{"kind": "llm", "name": "Ann", "model_id": model["id"]},
                                                               {"kind": "bot", "name": "Bob", "bot": "greedy"}]}, token=admin)
    assert status == 201, game
    client.req("DELETE", f"/api/models/{model['id']}", token=admin)
    assert client.req("POST", f"/api/games/{game['id']}/stop", {}, token=game["host_token"])[0] == 200
    status, body = client.req("POST", f"/api/games/{game['id']}/continue", {}, token=game["host_token"])
    assert status == 409 and body["error"]["code"] == "model_gone", body
    status, _ = client.req("POST", f"/api/games/{game['id']}/replace",
                           {"seat": 0, "spec": {"kind": "bot", "name": "Ann", "bot": "greedy"}}, token=game["host_token"])
    assert status == 200
    status, _ = client.req("POST", f"/api/games/{game['id']}/continue", {}, token=game["host_token"])
    assert status == 200


@T
def test_server_fork_with_removed_model_waits_for_a_player(server):
    client, _httpd, admin = server
    _, model = client.req("POST", "/api/models", {"name": "M", "url": "http://127.0.0.1:9/v1", "model": "m1"}, token=admin)
    _, game = client.req("POST", "/api/games", {"settings": {"players": 2, "territories": 12, "regions": 3},
                                                "seats": [{"kind": "llm", "name": "Ann", "model_id": model["id"]},
                                                          {"kind": "bot", "name": "Bob", "bot": "greedy"}]}, token=admin)
    client.req("DELETE", f"/api/models/{model['id']}", token=admin)
    status, copy = client.req("POST", f"/api/games/{game['id']}/fork", {"event_no": 2}, token=game["host_token"])
    assert status == 201, copy  # since round 25: like a saved game, it waits for another player on that seat
    status, body = client.req("POST", f"/api/games/{copy['id']}/resume", {}, token=copy["host_token"])
    assert status == 409 and body["error"]["code"] == "model_gone", body
