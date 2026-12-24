"""Attack review, round 24, part A: back end only, gate A6.

Subjects: engine, pacts, plague, victory, odds (combat), talk, views, dice.
The new rule under attack: in the turn in which a joint-target pact is
signed, only attacks after the signing count as a try
(``plague._since_signing`` / ``tried_target``, ``Pact.signed_turn`` /
``fail_since`` / ``took_since``).

Method: an independent referee written from docs/PLAN.md section 2 (army
accounting replayed from the event stream alone, structural invariants,
monotonic counters, event numbering, secret-leak scan) checking bot and
random-legal-move games after every event, over every preset, win mode,
fog on/off, secret and public pacts and stakes; plus hand-built edges.
Every test is ``@pytest.mark.timeout(30)`` and runs in well under 3 s.
No finding was proved this round, so there are no strict xfails: every
suspicion that could be proved through the real code is pinned as
passing behaviour, and the rest is listed in docs/ATTACK-REVIEW-24A.md.
"""

from __future__ import annotations

import copy
import hashlib
import json
import random
import threading

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from pactbreaker import odds, pacts, plague, settings as sm, talk, victory, views, worldgen, worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings

try:
    from helpers import Recorder, make_state
except ImportError:  # pragma: no cover
    from tests.helpers import Recorder, make_state  # type: ignore


def _phase(state):
    return getattr(state.phase, "value", state.phase)


def _new_game(settings, owners, order, dice):
    return Game.new(settings, worldmap.small_map(), dice,
                    [f"P{i}" for i in range(len(order))], order=order, owner=owners)


def _offer_accept(game, seat, to, terms, sources=None, answer_sources=None):
    game.act(seat, {"type": "offer", "to": to, "terms": terms, "sources": sources or []})
    game.act(to, {"type": "answer", "id": game.state.next_talk_id - 1,
                  "answer": "accept", "sources": answer_sources if answer_sources is not None else []})


# ---------------------------------------------------------------------------
# Independent referee: army accounting from the event stream alone.
# ---------------------------------------------------------------------------

_KNOWN = {
    "game_started", "turn_started", "placed", "attack_started", "roll", "conquered",
    "attack_ended", "moved", "talked", "message", "reply", "offer", "answer",
    "pact_signed", "pact_conflict", "armies_left", "pact_broken", "pact_ended",
    "black_death", "final_plague", "eliminated", "fallback", "turn_ended",
    "round_ended", "game_over", "dice_revealed", "dice_changed",
}


def _pact_key(p):
    def part(d):
        return tuple(sorted((seat, tuple(tuple(x) for x in entries)) for seat, entries in d.items()))
    return (p.id, p.status, p.collected, tuple(p.tried), tuple(p.reachable),
            part(p.stakes), part(p.sweeteners), p.signed_turn, p.fail_since, p.took_since)


def _snapshot(game):
    s = game.state
    return {
        "owner": list(s.owner), "armies": list(s.armies),
        "players": [(p.seat, p.alive, p.reserve, p.idle_streak, p.plague_level,
                     p.pacts_kept, p.pacts_broken, p.rank) for p in s.players],
        "pacts": [_pact_key(p) for p in s.pacts],
    }


def _referee(before, events, game, label):
    s = game.state
    for i, e in enumerate(events):
        assert e["no"] == len(game.events) - len(events) + 1 + i, (label, e)
        assert e["type"] in _KNOWN, (label, e)
    expected = {}

    def add(tid, n):
        expected[tid] = expected.get(tid, 0) + n

    for e in events:
        d, kind = e.get("data", {}), e["type"]
        if kind == "placed":
            for p in d["placements"]:
                add(p["territory"], p["armies"])
        elif kind == "roll":
            add(d["from"], -d["attack_loss"])
            add(d["to"], -d["defend_loss"])
        elif kind in ("conquered", "moved"):
            add(d["from"], -d["armies"])
            add(d["to"], d["armies"])
        elif kind in ("armies_left", "black_death", "final_plague"):
            for tid, n in d["territories"]:
                add(tid, -n)
    for tid, base in enumerate(before["armies"]):
        assert s.armies[tid] - base == expected.get(tid, 0), (label, tid, base, s.armies[tid], expected, events)
    for tid, (owner, n) in enumerate(zip(s.owner, s.armies)):
        assert isinstance(n, int) and n >= 0, (label, tid, n)
        assert owner is None or (isinstance(owner, int) and 0 <= owner < len(s.players)), (label, tid, owner)
        if owner is None:
            assert n == 0, (label, tid, n)
        else:
            assert n >= 1, (label, tid, owner, n)
    for p, bp in zip(s.players, before["players"]):
        assert p.reserve >= 0 and p.idle_streak >= 0, (label, p)
        assert (p.plague_level, p.pacts_kept, p.pacts_broken) >= bp[4:7], (label, "counter went backwards", p, bp)
        if not p.alive:
            assert not any(o == p.seat for o in s.owner), (label, "dead seat owns land", p)
        elif _phase(s) != "over":
            assert any(o == p.seat for o in s.owner), (label, "alive seat owns nothing", p)
    for pact, bp in zip(s.pacts, before["pacts"]):
        assert set(pact.tried) <= {pact.a, pact.b} and set(pact.reachable) <= {pact.a, pact.b}, (label, pact)
        assert 0.0 <= pact.fail_since <= 1.0 and isinstance(pact.took_since, bool), (label, pact)
        if pact.terms.get("kind") == "shared_border":
            assert set(pact.taken) <= set(pact.terms.get("borders", [])), (label, pact)
        if bp and bp[0] == pact.id and bp[1] == pact.status == "active":
            shrank = set(bp[3]) <= set(pact.tried) and set(bp[4]) <= set(pact.reachable)
            assert shrank, (label, "pact record shrank", pact, bp)


def _sources_for(state, seat, terms):
    stake = sweet = 0
    for key, part in (("stakes", "stake"), ("sweeteners", "sweet")):
        for k, v in (terms.get(key) or {}).items():
            if int(k) == seat:
                if part == "stake":
                    stake = v
                else:
                    sweet = v
    need = stake + sweet
    out = []
    for tid in state.owned(seat):
        avail = state.armies[tid] - max(1, state.reserved(tid) + 1)
        if avail <= 0:
            continue
        take = min(avail, need)
        out.append({"territory": tid, "armies": take})
        need -= take
        if need <= 0:
            break
    return out if need <= 0 else None


def _random_action(game, rng, seat=None):
    s = game.state
    if seat is None:
        seat = s.turn.seat
    if s.turn.open:
        entries = [e for e in s.turn.open if e["to"] == seat]
        if not entries:
            return {"type": "end_turn"}
        entry = rng.choice(entries)
        if entry["kind"] == "message":
            return {"type": "reply", "id": entry["id"], "text": rng.choice([None, "ok"])}
        roll = rng.random()
        if roll < 0.45:
            src = _sources_for(s, seat, entry.get("terms") or {})
            if src is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": src}
        if roll < 0.7:
            return {"type": "answer", "id": entry["id"], "answer": "refuse"}
        terms = copy.deepcopy(entry.get("terms") or {})
        if terms.get("kind") in ("ceasefire", "shared_border", "joint_target"):
            terms["rounds"] = rng.choice([1, 2, 3])
            src = _sources_for(s, seat, terms)
            if src is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            return {"type": "answer", "id": entry["id"], "answer": "counter", "terms": terms, "sources": src}
        return {"type": "answer", "id": entry["id"], "answer": "refuse"}
    phase = _phase(s)
    if phase in ("reinforce", "attack", "move") and rng.random() < 0.12:
        others = [p.seat for p in s.players if p.alive and p.seat != seat]
        if others:
            to = rng.choice(others)
            if rng.random() < 0.5:
                return {"type": "message", "to": to, "text": "hello SECRETWORD"}
            kind = rng.choice(["ceasefire", "shared_border", "joint_target"])
            stakes = {str(seat): rng.choice([0, 1]), str(to): rng.choice([0, 1])} if rng.random() < 0.4 else {}
            sweets = {str(seat): rng.choice([0, 1])} if rng.random() < 0.3 else {}
            if kind == "ceasefire":
                terms = {"kind": "ceasefire", "rounds": rng.choice([1, 2, 3]),
                         "secret": rng.random() < 0.5, "stakes": stakes, "sweeteners": sweets}
            elif kind == "shared_border":
                borders = [t for t in s.owned(seat) + s.owned(to)
                           if any(s.owner[n] in (seat, to) and s.owner[n] != s.owner[t]
                                  for n in s.world.neighbours(t))]
                if not borders:
                    return {"type": "message", "to": to, "text": "x"}
                terms = {"kind": "shared_border", "rounds": 2, "secret": rng.random() < 0.5,
                         "max_armies": rng.choice([1, 2, 3, 9]), "borders": borders[:3],
                         "stakes": stakes, "sweeteners": sweets}
            else:
                targets = [p.seat for p in s.players if p.alive and p.seat not in (seat, to)]
                if not targets:
                    return {"type": "message", "to": to, "text": "x"}
                terms = {"kind": "joint_target", "rounds": rng.choice([1, 2, 3]),
                         "secret": rng.random() < 0.5, "target": rng.choice(targets),
                         "stakes": stakes, "sweeteners": sweets}
            src = _sources_for(s, seat, terms)
            if src is None:
                return {"type": "message", "to": to, "text": "x"}
            return {"type": "offer", "to": to, "terms": terms, "sources": src}
    if phase in ("placement", "reinforce"):
        if s.turn.armies_due > 0 and s.owned(seat):
            place = {"territory": rng.choice(s.owned(seat)), "armies": s.turn.armies_due}
            return {"type": "place", "placements": [place]}
        return {"type": "place", "placements": []}
    if phase == "attack":
        attacks = game.attacks(seat)
        if attacks and rng.random() < 0.75:
            a = rng.choice(attacks)
            return {"type": "attack", "from": a["from"], "to": a["to"], "stop_when_armies_left": 1}
        return {"type": "end_attacks"} if rng.random() < 0.5 else {"type": "end_turn"}
    if phase == "move":
        for tid in s.owned(seat):
            for n in s.world.neighbours(tid):
                if s.owner[n] == seat and s.free_armies(tid) >= 1:
                    return {"type": "move", "from": tid, "to": n, "armies": 1}
        return {"type": "end_turn"}
    return {"type": "end_turn"}


def _play_one(settings, world, seed, mode):
    game = Game.new(settings, world, SecretDice(hashlib.sha256(f"24a-{seed}".encode()).digest()),
                    [f"P{i}" for i in range(settings.players)])
    if mode == "bot":
        names = ["random", "greedy", "defender", "opportunist", "pacifist", "faker", "traitor"]
        bots = {seat: BOTS[name](seed=seed * 1000 + seat * 17) for seat, name in enumerate(names[:settings.players])}
    rng = random.Random(seed)
    actions = 0
    while _phase(game.state) != "over" and game.state.winner is None and actions < 4000:
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        before = _snapshot(game)
        candidates = []
        if mode == "bot":
            try:
                candidates.append(bots[seat].act(game, seat))
            except Exception:
                candidates.append({"type": "end_turn"})
        else:
            candidates = [_random_action(game, rng, seat), _random_action(game, rng, seat), {"type": "end_turn"}]
        acted = False
        for cand in candidates:
            try:
                events = game.act(seat, cand)
                acted = True
                break
            except RuleError:
                continue
        if not acted:
            events = game.fallback(seat, "driver")
        actions += 1
        _referee(before, events, game, f"seed={seed} {mode}")
        if actions % 7 == 0:  # sampled secret-leak scan: no private talk reaches a third seat
            for s in range(settings.players):
                for e in views.events_for(game.events, s):
                    if e["type"] in ("message", "reply", "offer", "answer") \
                            and e.get("visible_to") is not None and s not in e["visible_to"]:
                        raise AssertionError(f"private event {e} visible to seat {s}")
    assert _phase(game.state) == "over" and game.state.winner is not None
    assert sorted(p.rank for p in game.state.players) == list(range(1, settings.players + 1))
    assert game.state.players[game.state.winner].rank == 1
    assert game.events[-1]["type"] == "dice_revealed" and game.events[-2]["type"] == "game_over"
    return actions


CONFIGS = [
    ("duel", {"players": 2, "win_mode": "last_standing", "final_plague_round": 4}),
    ("standard", {"players": 3, "win_mode": "last_standing", "final_plague_round": 4}),
    ("standard", {"players": 4, "win_mode": "domination", "final_plague_round": 4}),
    ("quick", {"players": 2, "win_mode": "round_limit", "round_limit": 6, "final_plague_round": 0}),
    ("snake_pit", {"players": 4, "win_mode": "last_standing", "final_plague_round": 4}),
    ("pure_strategy", {"players": 3, "win_mode": "last_standing", "final_plague_round": 4}),
    ("standard", {"players": 4, "win_mode": "last_standing", "final_plague_round": 5, "fog": True, "pact_yield": 2}),
    ("standard", {"players": 3, "win_mode": "round_limit", "round_limit": 6, "final_plague_round": 0, "fog": True}),
]


@pytest.mark.timeout(30)
@pytest.mark.parametrize("preset,changes", CONFIGS)
def test_referee_bot_and_random_games_all_presets(preset, changes):
    settings = sm.make(preset, territories=12, regions=3, **changes)
    for seed in range(1, 16):
        _play_one(settings, worldmap.small_map(), seed * 100, "bot")
        _play_one(settings, worldmap.small_map(), seed * 100 + 1, "random")


@pytest.mark.timeout(30)
def test_referee_worldgen_maps_and_five_six_players():
    for players, territories, seed in [(5, 18, 1), (6, 24, 2), (4, 24, 3), (3, 12, 4)]:
        settings = sm.make("standard", players=players, territories=territories, regions=4,
                           final_plague_round=4)
        world = worldgen.generate(settings, worldgen.encode(settings, seed * 1000 + players))
        assert worldgen.fairness(world, players)["ok"]
        _play_one(settings, world, seed * 7 + players, "bot")
        _play_one(settings, world, seed * 7 + players + 1, "random")


# ---------------------------------------------------------------------------
# Signing turn: only attacks after the signing count (joint_target).
# ---------------------------------------------------------------------------

def _signing_game(rolls):
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=rolls, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


@pytest.mark.timeout(30)
def test_signing_turn_high_risk_before_low_after_does_not_count():
    # Best chance against seat 1 is ~0.785, so the need is ~0.393.
    # Before signing: 4 free v 2 defenders, lose 2 -> chance ~0.593 (a real try).
    # After signing: 2 free v 2 defenders, lose 1 -> chance ~0.228 (not a try).
    # Combined they would clear the need; the pre-signing attack must not count.
    game = _signing_game([])
    game.dice = ScriptedDice(rolls=[1, 1, 1, 6, 6])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 3})
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1})
    assert game.state.pacts[-1].fail_since == 1.0 and not game.state.pacts[-1].took_since
    game.dice = ScriptedDice(rolls=[6, 6, 1, 6])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 2})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@pytest.mark.timeout(30)
def test_signing_turn_high_risk_after_signing_counts():
    game = _signing_game([])
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1})
    game.dice = ScriptedDice(rolls=[1, 1, 1, 6, 6])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 3})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@pytest.mark.timeout(30)
def test_signing_turn_capture_before_only_does_not_count():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 2, 2, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.owner[2] == 0
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@pytest.mark.timeout(30)
def test_signing_turn_second_joint_target_replacement_ignores_first_try():
    # Sign, make a post-signing try, replace the pact with a new joint target
    # against the same target: the first try must not carry over.
    game = _signing_game([])
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1})
    game.dice = ScriptedDice(rolls=[1, 1, 1, 6, 6])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 3})
    assert game.state.pacts[-1].fail_since < 1.0
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 1})
    new = game.state.pacts[-1]
    assert new.fail_since == 1.0 and not new.took_since and new.last_round == 4
    assert game.state.pacts[-2].status == "ended"
    game.act(0, {"type": "end_turn"})
    assert new.tried == [] and game.state.pacts[-1].tried == []


# ---------------------------------------------------------------------------
# Pacts: three kinds per pair, replacement, stale offers, offer limit.
# ---------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_three_pacts_same_pair_different_kinds_same_turn():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0a" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _offer_accept(game, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False})
    _offer_accept(game, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                               "max_armies": 5, "borders": [1, 2]})
    _offer_accept(game, 0, 1, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 2})
    kinds = [p.terms["kind"] for p in game.state.pacts]
    assert kinds == ["ceasefire", "shared_border", "joint_target"]
    assert all(p.status == "active" for p in game.state.pacts)
    assert len({p.id for p in game.state.pacts}) == 3


@pytest.mark.timeout(30)
def test_replacement_of_same_kind_pays_sweetener_once_and_keeps_stake():
    state = make_state([0, 0, 1, 1] + [2] * 8, seats=3, armies_map=[6, 6, 6, 6] + [2] * 8)
    rec = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                             "stakes": {"0": 4}, "sweeteners": {"0": 1}},
               [{"territory": 0, "armies": 5}], [], rec)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False,
                             "stakes": {"0": 4}, "sweeteners": {"0": 0}},
               [{"territory": 0, "armies": 4}], [], rec)
    assert state.pacts[0].status == "ended" and state.pacts[1].status == "active"
    assert state.players[1].reserve == 1  # first sweetener paid once, second pact has none
    # Signing only reserves: the sweetener leaves the board at replacement,
    # the new stake of 4 stays reserved on the land.
    assert state.armies[0] == 5 and state.reserved(0) == 4


@pytest.mark.timeout(30)
def test_stale_offer_wrong_id_and_wrong_seat_leave_open_entry_untouched():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0b" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    open_before = copy.deepcopy(game.state.turn.open)
    for action in ({"type": "answer", "id": 99, "answer": "accept", "sources": []},
                   {"type": "answer", "id": 0, "answer": "accept", "sources": []},
                   {"type": "reply", "id": 0, "text": "hi"}):
        with pytest.raises(RuleError):
            game.act(2, action)
    assert game.state.turn.open == open_before and game.state.pacts == []
    # The real addressee can still answer the same offer after the save/restore round trip.
    restored = Game.from_dict(game.to_dict(), game.dice)
    restored.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert restored.state.pacts[-1].status == "active"


@pytest.mark.timeout(30)
def test_offer_limit_stops_counters_but_not_accept():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99, offers_per_pact=2)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0c" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    terms = {"kind": "ceasefire", "rounds": 2, "secret": False}
    game.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter", "terms": {**terms, "rounds": 3}, "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "answer", "id": 1, "answer": "counter", "terms": terms, "sources": []})
    assert game.state.turn.open[0]["id"] == 1
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].a == 1 and game.state.pacts[-1].terms["rounds"] == 3


@pytest.mark.timeout(30)
def test_ceasefire_signed_then_attack_same_turn_breaks_with_victim_kept():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0d" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _offer_accept(game, 0, 1,
                  {"kind": "ceasefire", "rounds": 3, "secret": False,
                   "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1}},
                  [{"territory": 0, "armies": 3}], [{"territory": 2, "armies": 1}])
    assert game.state.reserved(0) == 3 and game.state.reserved(2) == 1
    game.dice = ScriptedDice(rolls=[1, 6, 1])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[0].pacts_broken == 1
    # Breaker stake 2 + sweetener 1 go to the victim; the victim's own stake stays on its land.
    assert game.state.players[1].reserve == 3 and game.state.armies[2] == 2


@pytest.mark.timeout(30)
def test_joint_target_target_knocked_out_after_signing_credits_attacker():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    _offer_accept(game, 0, 2, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 1})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert not game.state.players[1].alive and pact.tried == [0]
    assert pact.status == "ended" and game.state.players[0].pacts_kept == 1


@pytest.mark.timeout(30)
def test_shared_border_named_land_taken_later_does_not_break():
    state = make_state([0, 0, 1, 1] + [2] * 8, seats=3, armies_map=[6, 6, 2, 2] + [2] * 8)
    pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 5, "secret": False,
                             "max_armies": 2, "borders": [1, 2]}, [], [], Recorder())
    state.owner[2] = 2  # land 2 changes hands to a third party
    state.armies[1] = 1  # seat 0's remaining named land is under the cap
    pacts.on_captured(state, 2)
    assert pacts.border_lands(state.pacts[0]) == [1]
    pacts.on_turn_end(state, 0, Recorder())
    assert state.pacts[0].status == "active"


# ---------------------------------------------------------------------------
# Last army, final plague, victory.
# ---------------------------------------------------------------------------

@pytest.mark.timeout(30)
@pytest.mark.parametrize("armies,count,picks,expected", [
    ({0: 1, 1: 1, 2: 1}, 2, [0, 0], {0: 1, 1: 1}),
    ({0: 2, 1: 1}, 3, [0, 0, 0], {0: 2, 1: 1}),
    ({0: 3, 1: 1}, 2, [0, 0], {0: 2}),
    ({0: 1, 1: 1}, 5, [0, 0], {0: 1, 1: 1}),
])
def test_take_armies_keeps_last_army_until_all_are_at_one(armies, count, picks, expected):
    assert plague.take_armies(dict(armies), count, ScriptedDice(picks=picks)) == expected


@pytest.mark.timeout(30)
def test_conquest_always_moves_at_least_one_army_in():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    # advance 1 is clamped up to the last roll's dice (3): at least one moves in.
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1, "advance": 1})
    assert game.state.owner[2] == 0 and game.state.armies[2] == 3 and game.state.armies[1] == 2


@pytest.mark.timeout(30)
def test_final_plague_one_land_each_one_army_each_best_wins():
    state = make_state([0, 1, 2] + [None] * 9, seats=3)
    state.owner = [0, 1, 2] + [None] * 9
    state.armies = [1, 1, 1] + [0] * 9
    state.settings = Settings(players=3, final_plague_round=1, black_death=True)
    state.round = 1
    plague.final_plague(state, ScriptedDice(picks=[0, 0, 0]), Recorder())
    assert state.armies[:3] == [0, 0, 0] and state.owner[:3] == [None] * 3
    victory.eliminate_many(state, {0: (1, 1), 1: (1, 1), 2: (1, 1)}, Recorder())
    assert state.alive() == [0]  # tie on lands and armies: lowest seat
    assert [(p.seat, p.rank) for p in state.players] == [(0, 1), (1, 2), (2, 3)]
    assert victory.check_end(state, Recorder(), round_end=False) and state.winner == 0


@pytest.mark.timeout(30)
def test_final_plague_one_land_each_loses_without_emptying():
    state = make_state([0, 1, 2] + [None] * 9, seats=3)
    state.armies = [5, 5, 5] + [0] * 9
    state.settings = Settings(players=3, final_plague_round=1)
    state.round = 1
    state.players[1].idle_streak = 2
    rec = Recorder()
    plague.final_plague(state, ScriptedDice(picks=[0] * 6), rec)  # two picks per seat
    assert rec.events[0]["data"]["losses"] == {0: 2, 1: 2, 2: 2}
    assert state.armies[:3] == [3, 3, 3] and state.alive() == [0, 1, 2]
    assert state.players[0].plague_level == 0 and state.players[1].plague_level == 1


@pytest.mark.timeout(30)
def test_domination_is_not_decided_mid_round():
    state = make_state([0] * 7 + [1] * 5, seats=2, settings=Settings(players=2, win_mode="domination",
                                                                     domination_share=0.5))
    assert victory.check_end(state, Recorder(), round_end=False) is False
    assert victory.check_end(state, Recorder(), round_end=True) is True and state.winner == 0


@pytest.mark.timeout(30)
def test_ceasefire_yield_only_public_signed_earlier_round():
    for secret, expected in [(False, 2), (True, 0)]:
        state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                           settings=Settings(pact_yield=2, final_plague_round=0))
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": secret}, [], [], Recorder())
        state.pacts[-1].signed_round = 1
        state.round = 2
        assert pacts.ceasefire_yield(state, 0) == expected
        assert reinforcement(state, 0) >= expected


# ---------------------------------------------------------------------------
# Visibility: each seat, outsider and spectator.
# ---------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_private_message_and_secret_pact_hidden_from_third_seat():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0e" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "message", "to": 1, "text": "SECRETWORD24A"})
    assert "SECRETWORD24A" in json.dumps(views.view(game, 0))
    assert "SECRETWORD24A" in json.dumps(views.view(game, 1))
    assert "SECRETWORD24A" not in json.dumps(views.view(game, 2))
    assert "SECRETWORD24A" in json.dumps(views.spectator(game))
    game.act(1, {"type": "reply", "id": 0, "text": None})
    _offer_accept(game, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True,
                               "stakes": {"0": 1}}, [{"territory": 0, "armies": 1}])
    assert views.view(game, 2)["pacts"] == []
    assert views.view(game, 0)["pacts"][-1]["stakes"] == {0: [[0, 1]], 1: []}
    assert views.view(game, 99)["pacts"] == []
    assert "clear_to" not in json.dumps(views.view(game, 2))


@pytest.mark.timeout(30)
def test_fog_hides_far_counts_and_partners_are_seen():
    settings = Settings(players=3, start_pool=0, fog=True, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x0f" * 32))
    seen = {t["id"]: t["armies"] for t in views.view(game, 0)["territories"]}
    assert seen[11] is None  # far from every seat-0 land
    assert isinstance(seen[4], int)  # neighbour of seat-0 land 0
    outsider = {t["id"]: t["armies"] for t in views.view(game, 99)["territories"]}
    assert set(outsider.values()) == {None}
    pacts.sign(game.state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], Recorder())
    seen = {t["id"]: t["armies"] for t in views.view(game, 0)["territories"]}
    assert isinstance(seen[3], int)  # partner seat 1's land now visible
    # A knocked-out seat sees every count again.
    game.state.players[0].alive = False
    assert all(isinstance(t["armies"], int) for t in views.view(game, 0)["territories"])


# ---------------------------------------------------------------------------
# Dice, odds, atomicity.
# ---------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_secret_dice_deterministic_and_faces_bounded():
    a = SecretDice(bytes(range(32)))
    b = SecretDice(bytes(range(32)), position=0)
    assert [a.roll(5) for _ in range(4)] == [b.roll(5) for _ in range(4)]
    assert a.position == b.position
    d = SecretDice(b"\x11" * 32)
    assert all(1 <= face <= 6 for face in d.roll(600))
    assert all(0 <= d.below(3) < 3 for _ in range(300))
    assert d.below(1) == 0
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(b"\x00" * 32, position=-1)
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[7])


@pytest.mark.timeout(30)
def test_secret_dice_same_position_replays_after_checkpoint_restore():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x12" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    mark = game.checkpoint()
    first = game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    game.restore(mark)
    second = game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert [e["data"] for e in first] == [e["data"] for e in second]


@pytest.mark.timeout(30)
def test_odds_match_plan_table_and_edges():
    dist = odds.roll_distribution(3, 2)
    assert abs(dist[(0, 2)] - 0.3717) < 0.001
    assert abs(dist[(1, 1)] - 0.3358) < 0.001
    assert abs(dist[(2, 0)] - 0.2926) < 0.001
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert odds.capture_chance(5, 0) == 1.0
    assert odds.capture_chance(0, 3) == 0.0
    assert odds.capture_chance(3, 3, max_loss=0) == 0.0
    assert odds.expected_losses(0, 3) == (0.0, 0.0)
    with pytest.raises(ValueError):
        odds.roll_distribution(0, 2)


@hyp_settings(max_examples=15, deadline=None)
@given(a=st.integers(1, 6), d=st.integers(1, 5), due=st.integers(0, 3))
@pytest.mark.timeout(30)
def test_capture_chance_monotonic_in_attackers(a, d, due):
    assert 0.0 <= odds.capture_chance(a, d) <= 1.0
    assert odds.capture_chance(a, d) <= odds.capture_chance(a + 1, d) + 1e-12
    assert odds.capture_chance(a, d) >= odds.capture_chance(a, d + 1) - 1e-12 if d < 5 else True


@pytest.mark.timeout(30)
def test_odds_safe_under_concurrent_calls():
    results, errors = {}, []

    def work(tag):
        try:
            for a in range(1, 20):
                results[(tag, a)] = odds.capture_chance(a, 3)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(results) == 76
    assert odds.capture_chance(10, 3) == odds.capture_chance(10, 3)


@pytest.mark.timeout(30)
def test_refused_actions_change_nothing_including_dice_position():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2],
                     SecretDice(b"\x13" * 32))
    before = (list(game.state.armies), list(game.state.owner), len(game.events), game.dice.position,
              game.state.phase, game.state.turn.armies_due)
    bad = [
        {"type": "place", "placements": [{"territory": 2, "armies": 3}]},  # not owned
        {"type": "place", "placements": [{"territory": 0, "armies": 2}]},  # wrong total
        {"type": "attack", "from": 0, "to": 1},  # wrong phase
        {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1},
         "sources": [{"territory": 0, "armies": 99}]},  # sources over what a land can spare
        {"type": "message", "to": 0, "text": "self"},
        {"type": "end_turn"},  # wrong phase
        {"type": "nope"},
    ]
    for action in bad:
        with pytest.raises(RuleError):
            game.act(0, action)
    after = (list(game.state.armies), list(game.state.owner), len(game.events), game.dice.position,
             game.state.phase, game.state.turn.armies_due)
    assert before == after and game.state.turn.open == [] and game.state.pacts == []
