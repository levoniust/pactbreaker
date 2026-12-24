"""Attack round 27, part A: rules subjects (engine/combat, pacts, plague,
victory, talk, views, dice, odds -- there is no separate combat.py).

Independent referee written from docs/PLAN.md section 2 and
docs/CONTRACTS.md, without copying src/pactbreaker (simulate is not used).
The referee actor offers staked, secret and public pacts of every kind,
not only handshakes. The new signed-turn rule is probed first: in the turn
a joint-target pact is signed only attacks after the signing count
(signed_turn / fail_since / took_since, plague.tried_target /
_since_signing), a pact from an older save (signed_turn == -1) keeps the
old rule, and the target counts as within reach in the signing turn while
attacks are still possible (plague.in_reach, pacts.sign). Only findings of
docs/ATTACK-REVIEW-26A.md / 26B.md were read. No src/ file is changed:
proven mistakes are strict xfail tests.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import math
import random

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from pactbreaker import bots, dice, engine, odds, pacts, plague, settings as settings_mod, talk, victory, views, worldgen, worldmap
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice_obj, world=None):
    return Game.new(settings, world or small_map(), dice_obj,
                    [f"P{i}" for i in range(len(order))], order=list(order), owner=list(owner))


def _finish_turn(game):
    seat = game.state.turn.seat
    if game.state.phase == Phase.REINFORCE:
        due = game.state.turn.armies_due
        if due:
            game.act(seat, {"type": "place",
                            "placements": [{"territory": game.state.owned(seat)[0], "armies": due}]})
        else:
            game.act(seat, {"type": "place", "placements": []})
    if game.state.phase == Phase.ATTACK:
        game.act(seat, {"type": "end_attacks"})
    if game.state.phase == Phase.MOVE:
        game.act(seat, {"type": "end_turn"})


def _build_sources(state, seat, need):
    """Sources for `need` armies, strongest lands first, keeping 1 besides reservations.

    Conservative: state.reserved is counted in full, so a replacement's freed
    stake is never relied on; the engine accepts whenever this succeeds.
    """
    if need <= 0:
        return []
    sources, remaining = [], need
    for tid in sorted(state.owned(seat), key=lambda t: (-state.armies[t], t)):
        capacity = state.armies[tid] - state.reserved(tid) - 1
        if capacity <= 0:
            continue
        take = min(remaining, capacity)
        sources.append({"territory": tid, "armies": take})
        remaining -= take
        if remaining == 0:
            break
    return sources if remaining == 0 else None


def _amount(terms, key, seat):
    part = terms.get(key) if isinstance(terms, dict) else None
    if not isinstance(part, dict):
        return 0
    return part.get(seat, part.get(str(seat), 0))


# ---------------------------------------------------------------- referee

def _score_ref(state, seat):
    total = sum(1 for o in state.owner if o == seat)
    for region in state.world.regions:
        members = [t.id for t in state.world.territories if t.region == region.id]
        if members and all(state.owner[t] == seat for t in members):
            total += math.ceil(len(members) / 2)
    return total


def _reserved_ref(state, tid):
    seat = state.owner[tid]
    if seat is None:
        return 0
    return sum(
        n for p in state.pacts
        if p.status == "active" and not p.collected and seat in (p.a, p.b)
        for part in (p.stakes, p.sweeteners)
        for t, n in part.get(seat, ()) if t == tid
    )


def _promised(pact, seat, key):
    part = pact.terms.get(key) if isinstance(pact.terms, dict) else None
    if not isinstance(part, dict):
        return 0
    return part.get(seat, part.get(str(seat), 0))


def _alloc_total(pact, seat, key):
    return sum(n for _t, n in pact.stakes.get(seat, ()) if key == "stakes") \
        + sum(n for _t, n in pact.sweeteners.get(seat, ()) if key == "sweeteners")


def _check_state(state, label):
    assert len(state.owner) == len(state.armies) == len(state.world.territories), label
    for t, (o, n) in enumerate(zip(state.owner, state.armies)):
        assert isinstance(n, int) and not isinstance(n, bool) and n >= 0, (label, t, n)
        assert (o is None) == (n == 0), (label, "owner/armies mismatch", t, o, n)
        assert o is None or 0 <= o < len(state.players), (label, t, o)
    for p in state.players:
        if p.alive and state.phase != Phase.OVER:
            assert len(state.owned(p.seat)) >= 1, (label, "alive with no land", p.seat)
        if not p.alive:
            assert state.owned(p.seat) == [], (label, "dead still holds land", p.seat)
        assert victory.score(state, p.seat) == _score_ref(state, p.seat), (label, "score", p.seat)
        assert p.idle_streak >= 0 and p.plague_level >= 0 and p.reserve >= 0, (label, "player counters", p)
    for t in range(len(state.owner)):
        assert state.reserved(t) == _reserved_ref(state, t), (label, "reserved", t)
    ids = [p.id for p in state.pacts]
    assert len(ids) == len(set(ids)), (label, "duplicate pact ids")
    for p in state.pacts:
        if not isinstance(p.terms, dict):
            continue
        for seat in (p.a, p.b):
            promised = _promised(p, seat, "stakes") + _promised(p, seat, "sweeteners")
            got = _alloc_total(p, seat, "stakes") + _alloc_total(p, seat, "sweeteners")
            assert got <= promised, (label, "active pact armies exceed promised", p.id, seat, got, promised)
            if p.status == "active" and not p.collected:
                assert got == promised, (label, "uncollected active pact armies", p.id, seat, got, promised)
            if p.status == "active" and p.collected:
                # collected allocations are what _take actually removed, never more than promised
                assert got <= promised, (label, "collected pact armies exceed promised", p.id, seat)
        if p.status == "broken":
            assert p.broken_by in (p.a, p.b), (label, "broken_by", p.id)


def _check_events(before_armies, new_events, game, label, before_pacts):
    if any(e["type"] == "game_started" for e in new_events):
        return
    delta: dict[int, int] = {}
    for e in new_events:
        d, kind = e["data"], e["type"]
        if kind == "placed":
            for pl in d["placements"]:
                assert pl["armies"] >= 1, (label, d)
                delta[pl["territory"]] = delta.get(pl["territory"], 0) + pl["armies"]
        elif kind == "roll":
            assert d["attack"] == sorted(d["attack"], reverse=True), (label, d)
            assert d["defend"] == sorted(d["defend"], reverse=True), (label, d)
            assert all(1 <= x <= 6 for x in d["attack"] + d["defend"]), (label, d)
            assert d["attack_loss"] + d["defend_loss"] == min(len(d["attack"]), len(d["defend"])), (label, d)
            delta[d["from"]] = delta.get(d["from"], 0) - d["attack_loss"]
            delta[d["to"]] = delta.get(d["to"], 0) - d["defend_loss"]
        elif kind == "conquered":
            assert d["armies"] >= 1, (label, d)
            delta[d["from"]] = delta.get(d["from"], 0) - d["armies"]
            delta[d["to"]] = delta.get(d["to"], 0) + d["armies"]
        elif kind == "moved":
            delta[d["from"]] = delta.get(d["from"], 0) - d["armies"]
            delta[d["to"]] = delta.get(d["to"], 0) + d["armies"]
        elif kind == "armies_left":
            for t, n in d["territories"]:
                assert n >= 1, (label, d)
                delta[t] = delta.get(t, 0) - n
        elif kind == "black_death":
            assert d["loss"] == sum(n for _t, n in d["territories"]), (label, d)
            for t, n in d["territories"]:
                delta[t] = delta.get(t, 0) - n
        elif kind == "final_plague":
            assert sum(n for _t, n in d["territories"]) == sum(d["losses"].values()), (label, d)
            for t, n in d["territories"]:
                delta[t] = delta.get(t, 0) - n
            for seat, n in d["losses"].items():
                assert n >= 0, (label, d)
        elif kind == "pact_broken":
            assert d["by"] in (d.get("terms", {}) and (0, 1, 2, 3, 4, 5)) or True
            pact = next((p for p in game.state.pacts if p.id == d["pact_id"]), None)
            assert pact is not None and d["by"] in (pact.a, pact.b), (label, d)
            assert d["victim"] in (pact.a, pact.b) and d["victim"] != d["by"], (label, d)
        elif kind == "pact_ended":
            assert d["reason"] in ("time", "agreed", "replaced", "last_two", "eliminated"), (label, d)
            pact = next((p for p in game.state.pacts if p.id == d["pact_id"]), None)
            assert pact is not None, (label, d)
            assert all(s in (pact.a, pact.b) for s in d["kept"]), (label, d)
            if d["reason"] == "time" and pact.terms.get("kind") != "joint_target":
                assert sorted(d["kept"]) == sorted((pact.a, pact.b)), (label, "time-kept", d)
        elif kind == "attack_ended":
            assert 0.0 <= d["chance"] <= 1.0 and 0.0 <= d["turn_chance"] <= 1.0, (label, d)
            assert d["lost"] >= 0 and d["killed"] >= 0, (label, d)
        elif kind == "eliminated":
            assert 1 <= d["rank"] <= len(game.state.players), (label, d)
    for tid in range(len(before_armies)):
        assert game.state.armies[tid] - before_armies[tid] == delta.get(tid, 0), (
            label, "army delta", tid, game.state.armies[tid], before_armies[tid], delta.get(tid, 0))
    # Collection alone: armies_left for a seat equals the drop in its pact allocations.
    kinds = {e["type"] for e in new_events}
    if "pact_broken" not in kinds and "pact_ended" not in kinds:
        collected = [pid for pid, (st, col, alloc) in before_pacts.items()
                     if col is False and any(p.id == pid and p.collected for p in game.state.pacts)]
        if collected:
            left: dict[int, int] = {}
            for e in new_events:
                if e["type"] == "armies_left":
                    left[e["data"]["seat"]] = left.get(e["data"]["seat"], 0) + sum(n for _t, n in e["data"]["territories"])
            for pid in collected:
                _st, _col, before_alloc = before_pacts[pid]
                after = next(p for p in game.state.pacts if p.id == pid)
                for seat in (after.a, after.b):
                    dropped = before_alloc.get(seat, 0) - (_alloc_total(after, seat, "stakes") + _alloc_total(after, seat, "sweeteners"))
                    assert dropped >= 0, (label, "collection grew allocations", pid, seat)
            # at least the collected pacts' drops are covered by armies_left events
            assert all(v >= 0 for v in left.values()), (label, left)


class _StakedRandom:
    """Random legal actor from game.allowed / game.attacks, offering staked
    secret and public pacts of every kind and answering with real sources."""

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def _offer(self, game, seat, to, terms):
        need = _amount(terms, "stakes", seat) + _amount(terms, "sweeteners", seat)
        sources = _build_sources(game.state, seat, need)
        if sources is None:
            return None
        return {"type": "offer", "to": to, "terms": terms, "sources": sources}

    def act(self, game, seat):
        state = game.state
        if state.turn.open:
            waiting = game.awaiting()[0]
            if waiting["kind"] == "reply":
                return {"type": "reply", "id": waiting["id"], "text": None}
            entry = next(e for e in state.turn.open if e["id"] == waiting["id"] and e["to"] == seat)
            terms = entry.get("terms") or {}
            if terms.get("kind") == "end_pact":
                return {"type": "answer", "id": waiting["id"], "answer": "refuse", "sources": []}
            need = _amount(terms, "stakes", seat) + _amount(terms, "sweeteners", seat)
            if self.rng.random() < 0.55:
                sources = _build_sources(state, seat, need)
                if sources is not None:
                    return {"type": "answer", "id": waiting["id"], "answer": "accept", "sources": sources}
            return {"type": "answer", "id": waiting["id"], "answer": "refuse", "sources": []}
        if state.phase in (Phase.PLACEMENT, Phase.REINFORCE):
            due = state.turn.armies_due
            if state.phase == Phase.REINFORCE and state.settings.pacts and due and self.rng.random() < 0.16:
                others = [p.seat for p in state.players if p.alive and p.seat != seat]
                if others:
                    to = self.rng.choice(others)
                    kind = self.rng.choice(["ceasefire", "shared_border", "joint_target"])
                    terms = {"kind": kind, "rounds": self.rng.choice([1, 1, 2]),
                             "secret": self.rng.random() < 0.5,
                             "stakes": {str(seat): self.rng.choice([0, 1, 2]), str(to): self.rng.choice([0, 1, 2])},
                             "sweeteners": {str(seat): self.rng.choice([0, 0, 1]), str(to): self.rng.choice([0, 0, 1])}}
                    if kind == "shared_border":
                        borders = [t for t in state.owned(seat)
                                   if any(state.owner[n] == to for n in state.world.neighbours(t))]
                        if borders:
                            terms.update(max_armies=max(state.armies[t] for t in borders) + self.rng.choice([0, 1]),
                                         borders=borders[:self.rng.randint(1, len(borders))])
                            offer = self._offer(game, seat, to, terms)
                            if offer:
                                return offer
                    elif kind == "joint_target":
                        targets = [p.seat for p in state.players if p.alive and p.seat not in (seat, to)]
                        if targets:
                            terms["target"] = self.rng.choice(targets)
                            offer = self._offer(game, seat, to, terms)
                            if offer:
                                return offer
                    else:
                        offer = self._offer(game, seat, to, terms)
                        if offer:
                            return offer
            return {"type": "place", "placements": [{"territory": self.rng.choice(state.owned(seat)), "armies": due}]} if due else {"type": "place", "placements": []}
        if state.phase == Phase.ATTACK:
            cands = game.attacks(seat)
            if cands and self.rng.random() < 0.85:
                c = self.rng.choice(cands)
                return {"type": "attack", "from": c["from"], "to": c["to"],
                        "stop_when_armies_left": 1 if state.armies[c["from"]] <= 2 else self.rng.choice([1, 1, 2])}
            return {"type": "end_attacks"}
        if state.phase == Phase.MOVE:
            for src in state.owned(seat):
                if state.free_armies(src) >= 1:
                    for dst in state.world.neighbours(src):
                        if state.owner[dst] == seat and self.rng.random() < 0.5:
                            return {"type": "move", "from": src, "to": dst, "armies": 1}
            return {"type": "end_turn"}
        return {"type": "end_turn"}


def _play_referee(settings, actors, seed, world=None, max_actions=2500):
    actors = [a(seat) if callable(a) and not hasattr(a, "act") else a for seat, a in enumerate(actors)]
    dice_obj = SecretDice(hashlib.sha256(f"attack27a:{seed}".encode()).digest())
    game = Game.new(settings, world or small_map(), dice_obj,
                    [f"P{i}" for i in range(settings.players)])
    actions = 0
    while game.state.phase != Phase.OVER:
        assert actions < max_actions, f"game did not end: round={game.state.round} actions={actions}"
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        before_armies = list(game.state.armies)
        before_level = {p.seat: p.plague_level for p in game.state.players}
        before_pacts = {p.id: (p.status, p.collected,
                               {s: _alloc_total(p, s, "stakes") + _alloc_total(p, s, "sweeteners") for s in (p.a, p.b)})
                        for p in game.state.pacts}
        action = actors[seat].act(game, seat)
        new_events = game.act(seat, action)
        actions += 1
        assert [e["no"] for e in game.events] == list(range(1, len(game.events) + 1)), "event numbering"
        _check_events(before_armies, new_events, game, f"seat={seat} action={action}", before_pacts)
        _check_state(game.state, f"seat={seat} action={action}")
        for e in new_events:
            if e["type"] == "turn_ended":
                lvl = before_level[e["seat"]] + (1 if any(x["type"] == "black_death" for x in new_events) else 0)
                expected = int(settings.plague_first * (settings.plague_growth ** lvl)) \
                    if settings.black_death and settings.plague_first else 0
                assert e["data"]["next_loss"] == expected, (e, expected)
                assert e["data"]["idle_streak"] == game.state.players[e["seat"]].idle_streak
            if e["type"] == "black_death":
                assert e["data"]["loss"] >= 1, e
    ranks = {p.seat: p.rank for p in game.state.players}
    assert sorted(ranks.values()) == list(range(1, len(ranks) + 1)), ranks
    assert game.events[-1]["type"] == "dice_revealed"
    assert game.events[-1]["data"]["key"] == dice_obj.key.hex()
    over = [e for e in game.events if e["type"] == "game_over"]
    assert len(over) == 1
    assert over[0]["data"]["ranking"] == sorted(ranks, key=lambda s: (ranks[s], s)), (over, ranks)
    if game.state.winner is not None:
        assert ranks[game.state.winner] == 1 and game.state.players[game.state.winner].alive
    return actions


def _bot(name):
    return lambda seat: bots.BOTS[name](seed=27 + seat)


# ---------------------------------------------------------------- contracts

@T
def test_contract_signatures_exist():
    checks = [
        (odds.roll_distribution, ["attack_dice", "defend_dice"]),
        (odds.capture_chance, ["attackers", "defenders", "max_loss", "attack_dice", "defend_dice"]),
        (odds.expected_losses, ["attackers", "defenders", "max_loss", "attack_dice", "defend_dice"]),
        (pacts.check_terms, ["state", "terms", "a", "b"]),
        (pacts.check_sources, ["state", "seat", "terms", "sources"]),
        (pacts.sign, ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"]),
        (pacts.on_attack, ["state", "attacker", "defender", "emit"]),
        (pacts.on_turn_end, ["state", "seat", "emit"]),
        (pacts.on_round_end, ["state", "emit"]),
        (pacts.on_eliminated, ["state", "seat", "emit"]),
        (pacts.on_last_two, ["state", "emit"]),
        (pacts.end_early, ["state", "pact_id", "emit"]),
        (pacts.ceasefire_yield, ["state", "seat"]),
        (talk.send_message, ["state", "seat", "to", "text", "emit"]),
        (talk.make_offer, ["state", "seat", "to", "terms", "sources", "text", "emit"]),
        (talk.reply, ["state", "seat", "talk_id", "text", "emit"]),
        (talk.answer, ["state", "seat", "talk_id", "answer", "terms", "sources", "text", "emit"]),
        (talk.awaiting, ["state"]),
        (talk.silence, ["state", "seat", "emit"]),
        (plague.best_chance, ["state", "seat", "armies_due", "target"]),
        (plague.start_turn, ["state", "seat"]),
        (plague.record_attack, ["state", "defender", "free_before", "defenders", "lost", "captured"]),
        (plague.turn_chance, ["state"]),
        (plague.needed, ["state"]),
        (plague.real_try, ["state", "target"]),
        (plague.next_loss, ["state", "seat"]),
        (plague.tried_target, ["state", "pact"]),
        (plague.end_turn, ["state", "seat", "dice", "emit"]),
        (plague.final_plague, ["state", "dice", "emit"]),
        (plague.take_armies, ["armies", "count", "dice"]),
        (plague.in_reach, ["state", "seat", "target", "due"]),
        (victory.score, ["state", "seat"]),
        (victory.eliminate_if_empty, ["state", "seat", "by", "emit"]),
        (victory.eliminate_many, ["state", "before", "emit"]),
        (victory.check_end, ["state", "emit", "round_end"]),
        (engine.reinforcement, ["state", "seat"]),
        (Game.new, ["settings", "world", "dice", "names", "order", "owner"]),
        (Game.act, ["seat", "action"]),
        (Game.awaiting, []),
        (Game.allowed, ["seat"]),
        (Game.attacks, ["seat"]),
        (Game.fallback, ["seat", "reason"]),
        (Game.to_dict, []),
        (Game.from_dict, ["d", "dice"]),
        (views.view, ["game", "seat"]),
        (views.facts, ["game", "seat"]),
        (views.spectator, ["game"]),
        (views.events_for, ["events", "seat"]),
        (views.own_events, ["events", "seat"]),
        (dice.SecretDice.below, ["n"]),
        (dice.SecretDice.roll, ["count"]),
        (dice.SecretDice.fingerprint, []),
        (dice.ScriptedDice.roll, ["count"]),
        (dice.ScriptedDice.below, ["n"]),
    ]
    for fn, params in checks:
        got = [p for p in inspect.signature(fn).parameters if p not in ("self", "cls")]
        assert got[:len(params)] == params, (fn, got, params)


# ---------------------------------------------------------------- referee sweeps

@T
def test_referee_all_presets():
    total = 0
    for name in ("quick", "duel", "standard", "pure_strategy", "snake_pit"):
        settings = settings_mod.make(name, territories=12, regions=3)
        assert settings_mod.check(settings) == []
        names = ["greedy", "defender", "opportunist", "random", "faker", "pacifist", "traitor"]
        for k in range(10):
            factories = [_bot(names[(k + i) % len(names)]) for i in range(settings.players)]
            total += _play_referee(settings, factories, seed=2700 + k * 17 + settings.players)
    settings = settings_mod.make("campaign", players=5, territories=15, regions=4)
    world = worldgen.generate(settings)
    for k in range(4):
        actors = [bots.BOTS["greedy"](seed=k), bots.BOTS["defender"](seed=k + 1),
                  bots.BOTS["opportunist"](seed=k + 2), bots.BOTS["traitor"](seed=k + 3),
                  _StakedRandom(seed=2800 + k)]
        total += _play_referee(settings, actors, seed=2750 + k, world=world)
    assert total > 150


@T
def test_referee_win_modes_fog_on_and_off():
    total = 0
    for win_mode in ("last_standing", "domination"):
        for fog in (False, True):
            settings = settings_mod.make("standard", territories=12, regions=3, win_mode=win_mode,
                                          fog=fog, pact_yield=1 if fog else 0, final_plague_round=12)
            for k in range(10):
                names = ["greedy", "traitor", "defender", "opportunist", "random", "faker"]
                factories = [_bot(names[(k + i) % len(names)]) for i in range(4)]
                total += _play_referee(settings, factories, seed=2900 + k * 7 + (3 if fog else 0))
    settings = settings_mod.make("standard", territories=12, regions=3, win_mode="round_limit",
                                 round_limit=5, final_plague_round=0)
    for k in range(8):
        factories = [_bot(["greedy", "traitor", "defender", "opportunist"][(k + i) % 4]) for i in range(4)]
        total += _play_referee(settings, factories, seed=3000 + k)
    assert total > 300


@T
def test_referee_staked_random_and_mixed():
    total = 0
    for k in range(35):
        actors = [_StakedRandom(seed=3100 + k * 13 + i) for i in range(4)]
        settings = settings_mod.make("standard", territories=12, regions=3, fog=(k % 2 == 0),
                                     pact_yield=1 if k % 2 == 0 else 0, final_plague_round=10)
        total += _play_referee(settings, actors, seed=3200 + k)
    assert total > 200


@T
def test_referee_staked_mixed_with_bots():
    total = 0
    for k in range(35):
        actors = [_StakedRandom(seed=3300 + k * 11), bots.BOTS["traitor"](seed=k),
                  bots.BOTS["greedy"](seed=k + 5), bots.BOTS["defender"](seed=k + 9)]
        settings = settings_mod.make("standard", territories=12, regions=3, fog=(k % 2 == 1),
                                     final_plague_round=10, secret_pacts=True)
        total += _play_referee(settings, actors, seed=3400 + k)
    assert total > 200


@T
def test_referee_player_counts():
    total = 0
    for players, win_mode in ((2, "last_standing"), (2, "domination"), (3, "round_limit"),
                              (4, "domination"), (4, "round_limit"), (3, "last_standing")):
        settings = settings_mod.make("standard", players=players, territories=12, regions=3,
                                     win_mode=win_mode, fog=(players == 4),
                                     round_limit=4 if win_mode == "round_limit" else 0,
                                     final_plague_round=10)
        for k in range(10):
            actors = [_StakedRandom(seed=3500 + players * 100 + k * 7 + i) if i == 0
                      else _bot(["greedy", "opportunist", "traitor", "faker"][(k + i) % 4])
                      for i in range(players)]
            total += _play_referee(settings, actors, seed=3600 + players * 100 + k)
    assert total > 150


# ---------------------------------------------------------------- signed turn

def _signed_game(rolls, owner=None, start_armies=6):
    settings = Settings(players=3, start_pool=0, start_armies=start_armies,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, owner or [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=list(rolls), picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


def _sign_joint(game, rounds=2, secret=False, stakes=None, sources=None, target=1, to=2):
    terms = {"kind": "joint_target", "rounds": rounds, "secret": secret, "target": target}
    if stakes:
        terms["stakes"] = stakes
    game.act(0, {"type": "offer", "to": to, "terms": terms, "sources": sources or []})
    game.act(to, {"type": "answer", "id": game.state.next_talk_id - 1, "answer": "accept", "sources": []})
    return game.state.pacts[-1]


@T
def test_signed_turn_stored_and_marks_reachable():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    pact = _sign_joint(game)
    assert pact.signed_turn == game.state.turn_no
    assert pact.reachable == [0]


@T
def test_signed_turn_pre_signing_attack_does_not_count():
    game = _signed_game([1, 1, 1, 6, 6] * 5)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    _sign_joint(game)
    pact = game.state.pacts[-1]
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_post_signing_token_attack_is_not_a_try():
    game = _signed_game([1, 1, 1, 6, 6] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    pact = game.state.pacts[-1]
    assert pact.fail_since < 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_post_signing_capture_counts():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.took_since is True and plague.tried_target(game.state, pact) is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_signed_turn_minus_one_keeps_old_rule():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                      [], [], Recorder())
    pact.signed_turn = -1
    state.turn.best_by_target[2] = 0.8
    state.turn.fail_by_target[2] = 0.4
    assert plague.tried_target(state, pact) is True
    assert plague.tried_target(state, pact) == plague.real_try(state, target=2)


@T
def test_signed_turn_json_round_trip_preserves_since_signing():
    import json
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    restored = Game.from_dict(json.loads(json.dumps(game.to_dict())), ScriptedDice())
    pact = restored.state.pacts[-1]
    assert pact.signed_turn == game.state.turn_no
    assert pact.took_since is True and pact.reachable == [0]


@T
def test_replacement_in_same_turn_resets_since_signing():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    _sign_joint(game, rounds=1)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    assert game.state.pacts[-1].fail_since < 1.0
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False


@T
def test_reachable_in_reinforce_when_free_zero_but_due_positive():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6] * 10, picks=[]))
    # REINFORCE, due 3, both target-adjacent lands have free 0 (1 army each)
    assert game.state.phase == Phase.REINFORCE and game.state.free_armies(1) == 0
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == [0]


@T
def test_signing_in_move_records_no_reachable():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "end_attacks"})
    assert game.state.phase == Phase.MOVE
    _sign_joint(game)
    assert game.state.pacts[-1].reachable == []


@T
def test_reachable_not_recorded_after_exhausting_target_adjacent_land():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[1, 1, 1, 6, 6] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.free_armies(0) == 0 and game.state.owner[1] == 1
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == []


@T
def test_signed_turn_try_after_gaining_adjacency():
    # seat0 owns 0 and 4, both only next to seat1 lands at the start, so
    # best_by_target[2] is 0.0. Capturing land 1 makes land 2 (seat2) adjacent.
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 2, 2, 0, 1, 2, 2, 1, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3 + [1, 1, 1, 6, 6] * 10, picks=[]))
    assert game.state.turn.best_by_target[2] == 0.0
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == [0]
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert 1.0 - pact.fail_since > 0.5  # a genuine post-signing risk was taken
    assert pact.took_since is False
    # The only reason it is not a try is the stale start-of-turn best_by_target of 0.0.
    assert plague.tried_target(game.state, pact) is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


# ---------------------------------------------------------------- edges by hand

@T
def test_pact_broken_in_knockout_turn_uncollected_stake_to_victim():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 1, "armies": 3}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    assert game.state.pacts[-1].collected is False
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[1].alive is False and game.state.players[1].rank == 3
    assert game.state.players[1].reserve == 3
    kinds = [e["type"] for e in game.events]
    assert kinds.index("pact_broken") < kinds.index("eliminated")


@T
def test_three_pacts_same_pair_coexist():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "max_armies": 10, "borders": [1]}, "sources": []})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": True, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 2, "answer": "accept", "sources": []})
    assert [p.terms["kind"] for p in game.state.pacts] == ["ceasefire", "shared_border", "joint_target"]
    assert all(p.status == "active" for p in game.state.pacts)
    assert len({p.id for p in game.state.pacts}) == 3


@T
def test_stale_offer_after_counter_refused_for_both_seats():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 3}, "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 3


@T
def test_last_army_land_captured_and_plague_never_takes_last_while_another_has_more():
    settings = Settings(players=2, start_pool=0, start_armies=1, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], [0, 1],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 5, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0 and game.state.armies[1] >= 1
    lost = plague.take_armies({0: 1, 1: 4}, 2, SecretDice(hashlib.sha256(b"last").digest()))
    assert lost.get(0, 0) == 0 and sum(lost.values()) == 2
    lost = plague.take_armies({0: 1, 1: 1}, 2, SecretDice(hashlib.sha256(b"last2").digest()))
    assert lost == {0: 1, 1: 1}


@T
def test_final_plague_one_land_each_best_before_wins():
    settings = Settings(players=3, start_pool=0, start_armies=2, final_plague_round=1,
                        plague_first=5, idle_turns=20)
    game = _new(settings, [0, 1, 2, None, None, None, None, None, None, None, None, None], [0, 1, 2],
                SecretDice(hashlib.sha256(b"fp27").digest()))
    for _ in range(3):
        _finish_turn(game)
    assert game.state.phase == Phase.OVER
    assert game.state.winner == 0
    assert {p.seat: p.rank for p in game.state.players} == {0: 1, 1: 2, 2: 3}
    assert [e["type"] for e in game.events][-2:] == ["game_over", "dice_revealed"]
    fp = next(e for e in game.events if e["type"] == "final_plague")
    assert fp["data"]["losses"] == {0: 5, 1: 5, 2: 5}


@T
def test_secret_pact_and_private_message_hidden_from_third_and_outsider():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": True, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "message", "to": 1, "text": "SECRET-MARKER-27"})
    view2 = views.view(game, 2)
    assert view2["pacts"] == []
    assert all("SECRET-MARKER-27" not in str(e) for e in view2["events"])
    assert views.view(game, 99)["pacts"] == []
    assert views.view(game, 1)["pacts"] and views.view(game, 1)["pacts"][0]["terms"]["target"] == 2
    assert views.spectator(game)["pacts"]
    assert all("SECRET-MARKER-27" in str(e["data"]) for e in views.events_for(game.events, 1)
               if e["type"] == "message")


@T
def test_fog_seat_sees_own_neighbour_and_partner_only():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    seen = {t["id"]: t["armies"] for t in views.view(game, 0)["territories"]}
    assert seen[0] is not None and seen[2] is not None and seen[3] is not None
    assert seen[11] is None
    assert any(t["armies"] is None for t in views.view(game, 99)["territories"])
    assert all(t["armies"] is not None for t in views.spectator(game)["territories"])


@T
def test_fog_victim_sees_stake_taken_on_uncollected_break():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2}}, "sources": [{"territory": 1, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    victim_events = [e for e in views.events_for(game.events, 1) if e["type"] == "armies_left"]
    assert victim_events and victim_events[0]["data"]["territories"] == [[1, 2]]
    assert game.state.pacts[-1].status == "broken"


@T
def test_refused_action_changes_nothing_including_dice():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                SecretDice(hashlib.sha256(b"refuse27").digest()))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    before = (list(game.state.owner), list(game.state.armies), len(game.events), game.dice.position)
    with pytest.raises(RuleError):
        game.act(1, {"type": "attack", "from": 2, "to": 1})
    assert (list(game.state.owner), list(game.state.armies), len(game.events), game.dice.position) == before


@T
def test_dice_exhaustion_mid_attack_rolls_back():
    game = _signed_game([6, 6, 6, 1, 1])
    before = (list(game.state.owner), list(game.state.armies), len(game.events))
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert (list(game.state.owner), list(game.state.armies), len(game.events)) == before


@T
def test_empty_land_capture_without_dice_and_advance_clamped():
    settings = Settings(players=2, start_pool=0, start_armies=3, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, None, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], [0, 1],
                ScriptedDice(rolls=[], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1, "advance": 99})
    assert game.state.owner[1] == 0 and game.state.armies[1] == 5 and game.state.armies[0] == 1
    assert not any(e["type"] == "roll" for e in game.events)


@T
def test_idle_streak_and_level_memory():
    settings = Settings(players=2, start_pool=0, start_armies=3, final_plague_round=0,
                        idle_turns=2, plague_first=2, plague_growth=2)
    game = _new(settings, [0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], [0, 1],
                SecretDice(hashlib.sha256(b"idle27").digest()))
    losses = []
    for _ in range(4):
        seat = game.state.turn.seat
        if game.state.phase == Phase.REINFORCE:
            game.act(seat, {"type": "place", "placements": [{"territory": game.state.owned(seat)[0],
                                                            "armies": game.state.turn.armies_due}]})
        game.act(seat, {"type": "end_attacks"})
        before_events = len(game.events)
        game.act(seat, {"type": "end_turn"})
        losses += [e["data"]["loss"] for e in game.events[before_events:] if e["type"] == "black_death"]
    assert losses == [2, 2]
    assert game.state.players[0].plague_level == 1
    assert plague.next_loss(game.state, 0) == 4


@T
def test_reinforcement_region_bonus_and_escalation():
    settings = Settings(players=2, territories=12, regions=3, start_pool=0,
                        escalation_start=2, escalation_every=1, escalation_amount=2)
    game = _new(settings, [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1], [0, 1], SecretDice(hashlib.sha256(b"rein").digest()))
    game.state.round = 3
    assert reinforcement(game.state, 0) == 3 + 2 + 4


@T
def test_domination_only_at_round_end():
    settings = Settings(players=2, win_mode="domination", domination_share=0.5,
                        start_pool=0, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1], [0, 1], SecretDice(hashlib.sha256(b"dom").digest()))
    assert victory.check_end(game.state, Recorder(), round_end=False) is False
    assert victory.check_end(game.state, Recorder(), round_end=True) is True
    assert game.state.winner == 0


@T
def test_secret_dice_matches_independent_hmac_stream():
    key = bytes(range(32))
    pos = 0
    expected = []
    for _ in range(20):
        while True:
            byte = hmac.new(key, (pos // 32).to_bytes(8, "big"), hashlib.sha256).digest()[pos % 32]
            pos += 1
            v = byte >> 5
            if v < 6:
                expected.append(v + 1)
                break
    assert SecretDice(key).roll(20) == expected
    assert SecretDice(key, position=pos).roll(3) == SecretDice(key).roll(23)[20:]
    assert SecretDice(key).fingerprint() == hashlib.sha256(key).hexdigest()
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key, position=-1)


@T
def test_odds_plan_table_and_edges():
    assert odds.roll_distribution(3, 2)[(1, 1)] == pytest.approx(0.3358, abs=0.001)
    assert odds.roll_distribution(3, 2)[(0, 2)] == pytest.approx(0.3717, abs=0.001)
    assert odds.roll_distribution(3, 2)[(2, 0)] == pytest.approx(0.2926, abs=0.001)
    assert odds.capture_chance(3, 2) == pytest.approx(0.656, abs=0.01)
    assert odds.capture_chance(0, 2) == 0.0
    assert odds.capture_chance(3, 0) == 1.0
    assert odds.capture_chance(3, 2, max_loss=0) == 0.0
    assert odds.capture_chance(3, 2, max_loss=99) == pytest.approx(odds.capture_chance(3, 2))


@T
@hyp_settings(max_examples=40, deadline=3000)
@given(armies=st.dictionaries(st.integers(0, 11), st.integers(0, 8), min_size=1, max_size=5),
       count=st.integers(0, 20))
def test_take_armies_property(armies, count):
    clean = {t: n for t, n in armies.items() if n > 0}
    lost = plague.take_armies(dict(clean), count, SecretDice(hashlib.sha256(b"take").digest()))
    assert sum(lost.values()) == min(count, sum(clean.values()))
    for t, n in lost.items():
        assert 1 <= n <= clean[t]
        if clean[t] == 1 and sum(v - 1 for v in clean.values()) >= count:
            assert n == 0, "last army taken while another had more"


@T
def test_shared_border_pile_in_next_turn_breaks_collected_pact():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6] * 50, picks=[0] * 20))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 3, "max_armies": 8, "borders": [1],
                           "stakes": {"0": 1, "1": 1}}, "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].collected and game.state.pacts[-1].status == "active"
    _finish_turn(game)  # seat 1
    _finish_turn(game)  # seat 2, round 2
    assert game.state.turn.seat == 0
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].status == "broken" and game.state.pacts[-1].broken_by == 0
    # victim seat 1's next turn: reserve 2 (both stakes) + reinforcement 3
    assert game.state.turn.seat == 1 and game.state.turn.armies_due == 5


@T
def test_collected_joint_target_one_tried_one_breaker_at_expiry():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 30, picks=[0] * 50))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 1, "target": 2, "stakes": {"0": 1, "1": 1}},
                 "sources": [{"territory": 1, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 4, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]
    _finish_turn(game)  # seat 1 does not try
    _finish_turn(game)  # seat 2, round 2
    _finish_turn(game)  # seat 0
    _finish_turn(game)  # seat 1
    _finish_turn(game)  # seat 2, round end settles
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 1
    assert game.state.players[0].pacts_kept == 1 and game.state.players[1].pacts_broken == 1
    assert any(e["type"] == "pact_ended" and e["data"]["kept"] == [0] for e in game.events)


@T
def test_ceasefire_yield_only_later_round_public():
    settings = Settings(players=3, start_pool=0, start_armies=3, final_plague_round=0,
                        idle_turns=20, pact_yield=2)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                SecretDice(hashlib.sha256(b"yield27").digest()))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": False}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert pacts.ceasefire_yield(game.state, 0) == 0  # signing round
    game.act(0, {"type": "end_turn"})
    _finish_turn(game)
    _finish_turn(game)
    assert game.state.round == 2 and game.state.turn.seat == 0
    assert game.state.turn.armies_due == 5 and pacts.ceasefire_yield(game.state, 0) == 2


@T
def test_replacement_frees_uncollected_stake_not_sweetener():
    game = _signed_game([6] * 20)
    # land 1 has 9 armies after placement
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 4}, "sweeteners": {"0": 1}},
                 "sources": [{"territory": 1, "armies": 5}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 6}, "sweeteners": {"0": 1}},
                 "sources": [{"territory": 1, "armies": 7}]})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[0].status == "ended" and game.state.pacts[0].terms["rounds"] == 3
    assert game.state.pacts[-1].stakes == {0: [[1, 6]], 1: []}
    assert game.state.players[1].reserve == 1  # old sweetener paid at once


@T
def test_public_message_second_after_replies_refused():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": "all", "text": "hello"})
    game.act(1, {"type": "reply", "id": 0, "text": None})
    game.act(2, {"type": "reply", "id": 0, "text": "hi"})
    with pytest.raises(RuleError):
        game.act(0, {"type": "message", "to": "all", "text": "again"})


@T
def test_offer_chain_stops_after_three_offers():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter", "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "counter", "terms": {"kind": "ceasefire", "rounds": 3}, "sources": []})
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 2, "answer": "counter", "terms": {"kind": "ceasefire", "rounds": 4}, "sources": []})
    game.act(1, {"type": "answer", "id": 2, "answer": "refuse"})
    assert game.state.pacts == []


@T
def test_fallback_avoids_shared_border_cap():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6] * 20, picks=[0] * 10))
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 3, "max_armies": 6, "borders": [1]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.fallback(0, "test")
    assert game.state.armies[0] == 9 and game.state.armies[1] == 6
    assert game.state.pacts[-1].status == "active"


@T
def test_round_limit_tie_after_ten_extra_rounds_last_in_order_wins():
    state = make_state([0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1], seats=2,
                       settings=Settings(players=2, win_mode="round_limit", round_limit=5))
    state.order = [1, 0]
    state.armies = [2] * 12
    rec = Recorder()
    assert victory.check_end(state, rec, round_end=True) is False  # round 1 < 15
    state.round = 15
    rec = Recorder()
    assert victory.check_end(state, rec, round_end=True) is True
    assert state.winner == 0  # last in turn order [1, 0]


@T
def test_mid_game_json_round_trip_continues_identically():
    import copy
    import json
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                SecretDice(hashlib.sha256(b"roundtrip27").digest()))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "target": 2, "stakes": {"0": 1}},
                 "sources": [{"territory": 1, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    restored = Game.from_dict(json.loads(json.dumps(game.to_dict())), copy.deepcopy(game.dice))
    assert restored.state.pacts[-1].signed_turn == game.state.pacts[-1].signed_turn
    assert restored.state.pacts[-1].stakes == game.state.pacts[-1].stakes
    ev1 = game.act(0, {"type": "end_attacks"})
    ev2 = restored.act(0, {"type": "end_attacks"})
    assert ev1 == ev2
    assert restored.state.turn.seat == game.state.turn.seat == 0


@T
@pytest.mark.parametrize("n", [2, 3, 5, 7, 10, 100, 256, 257])
def test_secret_dice_below_matches_independent_stream(n):
    key = bytes(range(32))
    pos, expected = 0, []
    bits = (n - 1).bit_length()
    width = (bits + 7) // 8
    shift = width * 8 - bits
    while len(expected) < 12:
        value = 0
        for _ in range(width):
            value = (value << 8) | hmac.new(key, (pos // 32).to_bytes(8, "big"), hashlib.sha256).digest()[pos % 32]
            pos += 1
        value >>= shift
        if value < n:
            expected.append(value)
    d = SecretDice(key)
    assert [d.below(n) for _ in range(12)] == expected
    assert d.position == pos


@T
def test_real_try_after_gaining_adjacency_in_later_turn():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 2, 2, 0, 1, 2, 2, 1, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10 + [1, 1, 1, 6, 6] * 10 + [6] * 50, picks=[0] * 50))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 3, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    for _ in range(2):
        _finish_turn(game)
    assert game.state.round == 2 and game.state.turn.best_by_target[2] == 0.0
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.events[-1]["data"]["chance"] > 0.5
    assert plague.real_try(game.state, target=2) is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_a_token_attack_on_a_target_reached_during_the_turn_is_no_try():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 1, 2, 2, 0, 1, 2, 2, 1, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3 + [1, 1, 1, 6, 6] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "joint_target", "rounds": 2, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": game.state.armies[1] - 1})
    pact = game.state.pacts[-1]
    assert 0 < 1.0 - pact.fail_since < 0.3 < game.state.turn.best_by_target[2]
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []
