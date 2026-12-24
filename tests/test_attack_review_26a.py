"""Attack round 26, part A: rules subjects (engine/combat, pacts, plague,
victory, talk, views, dice, odds -- there is no separate combat.py).

Independent referee written from docs/PLAN.md section 2 and
docs/CONTRACTS.md, without copying src/pactbreaker (simulate is not used).
The new rules are probed first: in the turn a joint-target pact is signed
only attacks after the signing count (signed_turn / fail_since /
took_since, plague.tried_target), a pact from an older save
(signed_turn == -1) keeps the old rule, and in the signing turn the target
counts as within reach while attacks are still possible (plague.in_reach,
pacts.sign). Only findings of docs/ATTACK-REVIEW-25A.md / 25B.md were read.
No src/ file was changed: proven mistakes are strict xfail tests.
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


def _signed_game(rolls, owner=None, start_armies=6):
    settings = Settings(players=3, start_pool=0, start_armies=start_armies,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, owner or [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=list(rolls), picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


def _sign_joint(game, rounds=2, secret=False, stakes=None, sources=None):
    terms = {"kind": "joint_target", "rounds": rounds, "secret": secret, "target": 1}
    if stakes:
        terms["stakes"] = stakes
    game.act(0, {"type": "offer", "to": 2, "terms": terms, "sources": sources or []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    return game.state.pacts[-1]


def _finish_turn(game):
    """Place on the first owned land, end attacks, end turn (no attacks)."""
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
    for t in range(len(state.owner)):
        assert state.reserved(t) == _reserved_ref(state, t), (label, "reserved", t)
    ids = [p.id for p in state.pacts]
    assert len(ids) == len(set(ids)), (label, "duplicate pact ids")
    for p in state.pacts:
        if p.status != "active" or not isinstance(p.terms, dict):
            continue
        for seat in (p.a, p.b):
            promised = sum(p.terms.get(k, {}).get(seat, p.terms.get(k, {}).get(str(seat), 0))
                           for k in ("stakes", "sweeteners"))
            got = sum(n for _t, n in p.stakes.get(seat, ())) + sum(n for _t, n in p.sweeteners.get(seat, ()))
            assert got <= promised, (label, "active pact armies exceed promised", p.id, seat, got, promised)
            if not p.collected:
                assert got == promised, (label, "uncollected active pact armies", p.id, seat, got, promised)


def _check_events(before_armies, new_events, game, label):
    if any(e["type"] == "game_started" for e in new_events):
        return
    delta: dict[int, int] = {}
    for e in new_events:
        d, kind = e["data"], e["type"]
        if kind == "placed":
            for pl in d["placements"]:
                delta[pl["territory"]] = delta.get(pl["territory"], 0) + pl["armies"]
        elif kind == "roll":
            assert d["attack"] == sorted(d["attack"], reverse=True), (label, d)
            assert d["defend"] == sorted(d["defend"], reverse=True), (label, d)
            assert all(1 <= x <= 6 for x in d["attack"] + d["defend"]), (label, d)
            assert d["attack_loss"] + d["defend_loss"] == min(len(d["attack"]), len(d["defend"])), (label, d)
            delta[d["from"]] = delta.get(d["from"], 0) - d["attack_loss"]
            delta[d["to"]] = delta.get(d["to"], 0) - d["defend_loss"]
        elif kind == "conquered":
            delta[d["from"]] = delta.get(d["from"], 0) - d["armies"]
            delta[d["to"]] = delta.get(d["to"], 0) + d["armies"]
        elif kind == "moved":
            delta[d["from"]] = delta.get(d["from"], 0) - d["armies"]
            delta[d["to"]] = delta.get(d["to"], 0) + d["armies"]
        elif kind == "armies_left":
            for t, n in d["territories"]:
                delta[t] = delta.get(t, 0) - n
        elif kind == "black_death":
            assert d["loss"] == sum(n for _t, n in d["territories"]), (label, d)
            for t, n in d["territories"]:
                delta[t] = delta.get(t, 0) - n
        elif kind == "final_plague":
            assert sum(n for _t, n in d["territories"]) == sum(d["losses"].values()), (label, d)
            for t, n in d["territories"]:
                delta[t] = delta.get(t, 0) - n
        elif kind == "pact_ended":
            assert d["reason"] in ("time", "agreed", "replaced", "last_two", "eliminated"), (label, d)
            for p in game.state.pacts:
                if p.id == d["pact_id"]:
                    assert all(s in (p.a, p.b) for s in d["kept"]), (label, d)
    for tid in range(len(before_armies)):
        assert game.state.armies[tid] - before_armies[tid] == delta.get(tid, 0), (
            label, "army delta", tid, game.state.armies[tid], before_armies[tid], delta.get(tid, 0))


class _RandomLegal:
    """Random legal actor from game.allowed / game.attacks only, plus
    occasional zero-stake pact offers (secret or public) and answers."""

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def act(self, game, seat):
        state = game.state
        if state.turn.open:
            waiting = game.awaiting()[0]
            if waiting["kind"] == "reply":
                return {"type": "reply", "id": waiting["id"], "text": None}
            entry = next(e for e in state.turn.open if e["id"] == waiting["id"] and e["to"] == seat)
            terms = entry.get("terms") or {}
            due_here = sum(terms.get(k, {}).get(seat, terms.get(k, {}).get(str(seat), 0))
                           for k in ("stakes", "sweeteners"))
            if due_here == 0 and self.rng.random() < 0.5:
                return {"type": "answer", "id": waiting["id"], "answer": "accept", "sources": []}
            return {"type": "answer", "id": waiting["id"], "answer": "refuse", "sources": []}
        if state.phase in (Phase.PLACEMENT, Phase.REINFORCE):
            due = state.turn.armies_due
            if not due:
                return {"type": "place", "placements": []}
            if state.phase == Phase.REINFORCE and state.settings.pacts and self.rng.random() < 0.12:
                others = [p.seat for p in state.players if p.alive and p.seat != seat]
                if others:
                    to = self.rng.choice(others)
                    kind = self.rng.choice(["ceasefire", "joint_target"])
                    terms = {"kind": kind, "rounds": 1, "secret": self.rng.random() < 0.5}
                    if kind == "joint_target":
                        targets = [p.seat for p in state.players if p.alive and p.seat not in (seat, to)]
                        if not targets:
                            pass
                        else:
                            terms["target"] = self.rng.choice(targets)
                            return {"type": "offer", "to": to, "terms": terms, "sources": []}
                    else:
                        return {"type": "offer", "to": to, "terms": terms, "sources": []}
            return {"type": "place",
                    "placements": [{"territory": self.rng.choice(state.owned(seat)), "armies": due}]}
        if state.phase == Phase.ATTACK:
            cands = game.attacks(seat)
            if cands and self.rng.random() < 0.85:
                c = self.rng.choice(cands)
                stop = 1 if state.armies[c["from"]] <= 2 else self.rng.choice([1, 1, 2])
                return {"type": "attack", "from": c["from"], "to": c["to"], "stop_when_armies_left": stop}
            return {"type": "end_attacks"}
        if state.phase == Phase.MOVE:
            for src in state.owned(seat):
                if state.free_armies(src) >= 1:
                    for dst in state.world.neighbours(src):
                        if state.owner[dst] == seat and self.rng.random() < 0.5:
                            return {"type": "move", "from": src, "to": dst, "armies": 1}
            return {"type": "end_turn"}
        return {"type": "end_turn"}


def _play_referee(settings, bot_factories, seed, world=None, max_actions=3000):
    dice_obj = SecretDice(hashlib.sha256(f"attack26a:{seed}".encode()).digest())
    game = Game.new(settings, world or small_map(), dice_obj,
                    [f"P{i}" for i in range(settings.players)])
    actors = {seat: (factory(seat) if callable(factory) else factory)
              for seat, factory in enumerate(bot_factories)}
    actions = 0
    while game.state.phase != Phase.OVER:
        assert actions < max_actions, f"game did not end: round={game.state.round} actions={actions}"
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        before_armies = list(game.state.armies)
        before_level = {p.seat: p.plague_level for p in game.state.players}
        action = actors[seat].act(game, seat)
        new_events = game.act(seat, action)
        actions += 1
        assert [e["no"] for e in game.events] == list(range(1, len(game.events) + 1)), "event numbering"
        _check_events(before_armies, new_events, game, f"seat={seat} action={action}")
        _check_state(game.state, f"seat={seat} action={action}")
        for e in new_events:
            if e["type"] == "turn_ended":
                lvl = before_level[e["seat"]] + (1 if any(x["type"] == "black_death" for x in new_events) else 0)
                expected = int(settings.plague_first * (settings.plague_growth ** lvl)) \
                    if settings.black_death and settings.plague_first else 0
                assert e["data"]["next_loss"] == expected, (e, expected)
                assert e["data"]["idle_streak"] == game.state.players[e["seat"]].idle_streak
    ranks = {p.seat: p.rank for p in game.state.players}
    assert sorted(ranks.values()) == list(range(1, len(ranks) + 1)), ranks
    assert game.events[-1]["type"] == "dice_revealed"
    assert game.events[-1]["data"]["key"] == dice_obj.key.hex()
    over = [e for e in game.events if e["type"] == "game_over"]
    assert len(over) == 1
    assert over[0]["data"]["ranking"] == sorted(ranks, key=lambda s: (ranks[s], s))
    if game.state.winner is not None:
        assert ranks[game.state.winner] == 1 and game.state.players[game.state.winner].alive
    return actions


def _bot(name):
    return lambda seat, seed=0: bots.BOTS[name](seed=seed + seat)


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
        (plague.in_reach, ["state", "seat", "target", "due"]),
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
        for k in range(8):
            factories = [_bot(names[(k + i) % len(names)]) for i in range(settings.players)]
            total += _play_referee(settings, factories, seed=2600 + k * 17 + settings.players)
    settings = settings_mod.make("campaign", players=5, territories=15, regions=4)
    world = worldgen.generate(settings)
    for k in range(4):
        factories = [bots.BOTS["greedy"](seed=k), bots.BOTS["defender"](seed=k + 1),
                     bots.BOTS["opportunist"](seed=k + 2), bots.BOTS["traitor"](seed=k + 3),
                     bots.BOTS["random"](seed=k + 4)]
        total += _play_referee(settings, factories, seed=2700 + k, world=world)
    assert total > 200


@T
def test_referee_win_modes_fog_on_and_off():
    total = 0
    for win_mode in ("last_standing", "domination", "round_limit"):
        for fog in (False, True):
            settings = settings_mod.make("standard", territories=12, regions=3, win_mode=win_mode,
                                         fog=fog, pact_yield=1 if fog else 0,
                                         round_limit=5 if win_mode == "round_limit" else 0,
                                         final_plague_round=12 if win_mode != "round_limit" else 0)
            for k in range(12):
                names = ["greedy", "traitor", "defender", "opportunist", "random", "faker"]
                factories = [_bot(names[(k + i) % len(names)]) for i in range(4)]
                total += _play_referee(settings, factories, seed=2800 + k * 7 + (3 if fog else 0) + (10 if win_mode != "last_standing" else 0))
    assert total > 600


@T
def test_referee_random_legal_and_mixed_bots():
    total = 0
    for k in range(25):
        factories = [_RandomLegal(seed=2900 + k * 13 + i) for i in range(4)]
        settings = settings_mod.make("standard", territories=12, regions=3, fog=(k % 2 == 0),
                                     pact_yield=1 if k % 2 == 0 else 0, final_plague_round=10)
        total += _play_referee(settings, factories, seed=3000 + k)
    for k in range(25):
        actors = [_RandomLegal(seed=3100 + k * 11), bots.BOTS["traitor"](seed=k),
                  bots.BOTS["greedy"](seed=k + 5), bots.BOTS["defender"](seed=k + 9)]
        settings = settings_mod.make("standard", territories=12, regions=3, fog=(k % 2 == 1),
                                     final_plague_round=10, secret_pacts=True)
        total += _play_referee(settings, actors, seed=3200 + k)
    assert total > 200


@T
def test_referee_player_counts_and_win_modes():
    total = 0
    for players, win_mode in ((2, "last_standing"), (2, "domination"), (3, "round_limit"),
                              (4, "domination"), (4, "round_limit"), (3, "last_standing")):
        settings = settings_mod.make("standard", players=players, territories=12, regions=3,
                                     win_mode=win_mode, fog=(players == 4),
                                     round_limit=4 if win_mode == "round_limit" else 0,
                                     final_plague_round=10)
        for k in range(8):
            factories = [_bot(["greedy", "opportunist", "traitor", "faker"][ (k + i) % 4])
                         for i in range(players)]
            total += _play_referee(settings, factories, seed=3300 + players * 100 + k)
    assert total > 200


# ---------------------------------------------------------------- signed turn (new rule)

@T
def test_signed_turn_stored_and_reinforce_sign_marks_reachable():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    pact = _sign_joint(game)
    assert pact.signed_turn == game.state.turn_no
    assert pact.reachable == [0]  # attacks still possible in ATTACK phase here


@T
def test_signed_turn_pre_signing_high_risk_attack_does_not_count():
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
def test_signed_turn_two_post_signing_attacks_accumulate():
    game = _signed_game([1, 1, 1, 6, 6] * 10)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    first = game.state.pacts[-1].fail_since
    assert plague.tried_target(game.state, game.state.pacts[-1]) is False
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].fail_since < first
    # second attack either captured or added enough risk; never a pre-signing credit
    assert game.state.pacts[-1].fail_since < 1.0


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
    # replacement: same kind, same pair, new pact id
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@pytest.mark.parametrize("phase,within", [("attack", True), ("move", False)])
@T
def test_reachable_in_signing_turn_only_while_attacks_possible(phase, within):
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    if phase == "move":
        game.act(0, {"type": "end_attacks"})
    assert game.state.phase.value == phase
    _sign_joint(game)
    assert game.state.pacts[-1].reachable == ([0] if within else [])


@T
def test_reachable_in_reinforce_when_free_zero_but_due_positive():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.armies = [1, 1, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4]
    state.turn.seat = 0
    state.phase = Phase.REINFORCE
    state.turn.armies_due = 3
    state.turn_no = 5
    pact = pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1},
                      [], [], Recorder())
    assert pact.reachable == [0]


@T
def test_reachable_not_recorded_after_exhausting_target_adjacent_land():
    game = _signed_game([1, 1, 1, 6, 6] * 20)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.free_armies(1) == 0 and game.state.armies[1] == 1
    _sign_joint(game)
    assert game.state.pacts[-1].reachable == []


@T
def test_joint_target_reachable_then_cut_off_breaks_at_expiry():
    rolls = [1, 1, 1, 6, 6] + [6, 6, 6, 1, 1] * 20
    game = _signed_game(rolls)
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_turn"})
    game.act(2, {"type": "place", "placements": [{"territory": 4, "armies": game.state.turn.armies_due}]})
    game.act(2, {"type": "attack", "from": 4, "to": 1, "stop_when_armies_left": 1})
    game.act(2, {"type": "end_turn"})
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_turn"})
    game.act(2, {"type": "place", "placements": [{"territory": 4, "armies": game.state.turn.armies_due}]})
    game.act(2, {"type": "end_turn"})
    pact = game.state.pacts[-1]
    assert 0 in pact.reachable
    assert game.state.players[0].pacts_broken == 1
    assert pact.status == "broken"


@T
def test_signing_turn_eliminating_target_credits_attacker_and_ends_pact():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert game.state.players[1].alive is False
    assert pact.status == "ended" and pact.tried == [0]
    assert game.state.players[0].pacts_kept == 1
    assert game.state.players[2].pacts_kept == 0 and game.state.players[2].pacts_broken == 0


@T
def test_party_eliminating_target_credits_only_that_party():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 30, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_turn"})
    game.act(2, {"type": "place", "placements": [{"territory": 5, "armies": game.state.turn.armies_due}]})
    game.act(2, {"type": "attack", "from": 5, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert game.state.players[1].alive is False
    assert pact.status == "ended" and pact.tried == [2]
    assert game.state.players[2].pacts_kept == 1
    assert game.state.players[0].pacts_kept == 0 and game.state.players[0].pacts_broken == 0


# ---------------------------------------------------------------- pact edges

@T
def test_pact_broken_by_attack_in_knockout_turn():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                           "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 1, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[1].alive is False and game.state.players[1].rank == 3
    assert game.state.players[0].pacts_broken == 1
    kinds = [e["type"] for e in game.events]
    assert kinds.index("pact_broken") < kinds.index("eliminated")
    assert not any(e["type"] == "pact_ended" and e["data"]["pact_id"] == pact.id for e in game.events)


@T
def test_three_pacts_same_pair_only_same_kind_replaced():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    a = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], emit)
    b = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                 "max_armies": 2, "borders": [1]}, [], [], emit)
    c = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                   [], [], emit)
    assert [p.status for p in state.pacts] == ["active"] * 3
    assert len({a.id, b.id, c.id}) == 3
    a2 = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": True}, [], [], emit)
    assert state.pacts[0].status == "ended" and state.pacts[0].id == a.id
    assert [p.status for p in state.pacts[1:]] == ["active"] * 3
    assert state.players[0].pacts_kept == 0  # replacement is neither kept nor broken
    ended = [e for e in emit.events if e["type"] == "pact_ended"]
    assert ended[-1]["data"]["pact_id"] == a.id and ended[-1]["data"]["reason"] == "agreed"


@T
def test_three_secret_pacts_same_pair_have_unique_ids():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    first = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": True}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 1, "secret": True,
                             "max_armies": 2, "borders": [1]}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": True, "target": 2}, [], [], emit)
    second = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": True}, [], [], emit)
    assert second.id != first.id
    assert len({p.id for p in state.pacts}) == len(state.pacts)


@T
def test_stale_offer_after_counter_is_refused_for_both_seats():
    game = _signed_game([6, 6, 6, 1, 1] * 10)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": False},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    for who in (0, 1):
        with pytest.raises(RuleError):
            game.act(who, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 2


@T
def test_shared_border_land_taken_since_signing_no_longer_counts():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies = [2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2]
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                                    "max_armies": 2, "borders": [1, 2]}, [], [], emit)
    pacts.on_captured(state, 1)  # land 1 changes hands after signing
    assert pact.taken == [1]
    state.owner[1] = 0
    state.armies[1] = 9  # above max, but no longer counts
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "active"
    state.armies[2] = 9  # land 2 still counts, owned by 1 -> check seat 1
    pacts.on_turn_end(state, 1, emit)
    assert pact.status == "broken" and pact.broken_by == 1


@T
def test_ceasefire_yield_only_later_round_public_and_alive():
    state = make_state([0, 0, 1, 1, 2, 2, 3, 3, 0, 1, 2, 3], seats=4,
                       settings=Settings(players=4, pact_yield=2))
    emit = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    assert reinforcement(state, 0) == 3  # signing round: no yield
    state.round = 2
    assert reinforcement(state, 0) == 5 and reinforcement(state, 1) == 5
    assert reinforcement(state, 2) == 3
    state.players[1].alive = False
    assert reinforcement(state, 0) == 3


@T
def test_collected_joint_target_one_tried_one_breaker():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies = [6, 6, 6, 6, 4, 4, 4, 4, 4, 4, 4, 4]
    state.round = 1
    emit = Recorder()
    pact = pacts.sign(state, 0, 2,
                      {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1,
                       "stakes": {"0": 2, "2": 2}, "sweeteners": {"0": 1, "2": 1}},
                      [{"territory": 0, "armies": 3}], [{"territory": 4, "armies": 3}], emit)
    pacts.on_turn_end(state, 0, emit)  # collect: sweeteners to partners
    assert pact.collected is True
    pact.tried = [0]
    pact.reachable = [0, 2]
    state.round = 2
    pacts.on_round_end(state, emit)
    assert pact.status == "broken" and pact.broken_by == 2
    assert state.players[0].pacts_kept == 1 and state.players[2].pacts_broken == 1
    assert state.players[0].reserve == 5  # sweetener 1 + own stake 2 + breaker stake 2
    assert state.players[2].reserve == 1  # sweetener 1 only; own stake went to seat 0


@T
def test_break_uncollected_writes_back_taken_allocations():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies = [6, 6, 6, 6, 4, 4, 4, 4, 4, 4, 4, 4]
    emit = Recorder()
    pact = pacts.sign(state, 0, 1,
                      {"kind": "ceasefire", "rounds": 2, "secret": False,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1, "1": 1}},
                      [{"territory": 0, "armies": 3}], [{"territory": 2, "armies": 2}], emit)
    state.armies[0] = 2  # battle losses dropped the stake land below the promised deposit
    pacts.on_attack(state, 0, 1, emit)
    assert state.armies[0] == 1 and state.players[1].reserve == 1  # only 1 army could be taken
    assert pact.stakes[0] == [[0, 1]] and pact.sweeteners[0] == []


# ---------------------------------------------------------------- engine / combat

@T
def test_refused_action_changes_nothing_including_dice_and_events():
    game = _signed_game([6, 6, 6, 1, 1] * 10)
    before = (list(game.state.armies), list(game.state.owner), len(game.events), len(game.dice._rolls))
    for action, seat in [({"type": "attack", "from": 2, "to": 1, "stop_when_armies_left": 1}, 1),
                         ({"type": "attack", "from": 2, "to": 1, "stop_when_armies_left": 1}, 0),
                         ({"type": "attack", "from": 1, "to": 0, "stop_when_armies_left": 1}, 0),
                         ({"type": "place", "placements": [{"territory": 1, "armies": 1}]}, 0)]:
        with pytest.raises(RuleError):
            game.act(seat, action)
    assert (list(game.state.armies), list(game.state.owner), len(game.events),
            len(game.dice._rolls)) == before


@T
def test_dice_exhaustion_mid_attack_rolls_back():
    game = _signed_game([6, 6, 6, 1, 1])
    before_armies, before_events = list(game.state.armies), len(game.events)
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.armies == before_armies and len(game.events) == before_events
    assert game.dice._rolls == [6, 6, 6, 1, 1]


@T
def test_empty_land_capture_without_dice_and_advance_clamped():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, None, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    events = game.act(0, {"type": "attack", "from": 1, "to": 4, "stop_when_armies_left": 1, "advance": 99})
    assert not any(e["type"] == "roll" for e in events)
    assert game.state.owner[4] == 0 and game.state.armies[4] == 8 and game.state.armies[1] == 1


@T
def test_move_through_own_lands_and_only_one_move():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    game.act(0, {"type": "end_attacks"})
    # land 0 neighbours 1 and 4 (seat 2), land 1 neighbours 0,2,5: 0->1 direct is own-to-own
    game.act(0, {"type": "move", "from": 0, "to": 1, "armies": 2})
    assert game.state.armies[0] == 4 and game.state.armies[1] == 11
    assert game.state.turn.seat == 1  # the move ended the turn


@T
def test_reinforcement_region_bonus_and_escalation():
    state = make_state([0, 0, 0, 0, 1, 1, 2, 2, 1, 2, 1, 2], seats=3)
    state.settings = Settings(players=3, escalation_start=10, escalation_every=2, escalation_amount=1)
    assert reinforcement(state, 0) == 3 + 2  # min 3 + whole region 0 bonus (ceil(4/2))
    state.round = 10
    assert reinforcement(state, 0) == 3 + 2 + 1
    state.round = 12
    assert reinforcement(state, 0) == 3 + 2 + 2


# ---------------------------------------------------------------- plague / victory

@T
def test_take_armies_never_takes_last_army_while_another_has_more():
    dice = ScriptedDice(picks=[0, 0, 0, 0, 0])
    assert plague.take_armies({0: 3, 1: 1, 2: 2}, 4, dice) == {0: 3, 2: 1}
    dice = ScriptedDice(picks=[1, 0])
    assert plague.take_armies({0: 1, 1: 1, 2: 1}, 2, dice) == {0: 1, 1: 1}
    assert plague.take_armies({0: 1}, 5, ScriptedDice(picks=[0] * 5)) == {0: 1}


@hyp_settings(max_examples=25, deadline=3000)
@given(st.dictionaries(st.integers(0, 9), st.integers(0, 6), min_size=1, max_size=6),
       st.integers(0, 12))
@T
def test_take_armies_property(armies, count):
    got = plague.take_armies(dict(armies), count, ScriptedDice(picks=[0] * 30))
    total_before = sum(n for n in armies.values() if n > 0)
    assert sum(got.values()) == min(count, total_before)
    final = {t: n - got.get(t, 0) for t, n in armies.items()}
    for tid, lost in got.items():
        assert 1 <= lost <= armies[tid]
        if final[tid] == 0:  # a last army was taken only when every other land was at 1
            assert all(n <= 1 for n in final.values())


@T
def test_idle_streak_and_level_memory_after_real_try():
    # Two idle turns lose 2, a real try stops it, two more idle lose 4 (level remembered).
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=2)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                SecretDice(hashlib.sha256(b"idle").digest()))
    losses = []
    while game.state.players[0].idle_streak < 2 or game.state.players[0].plague_level < 1:
        _finish_turn(game)
        losses += [e["data"]["loss"] for e in game.events if e["type"] == "black_death"
                   and e["data"]["seat"] == 0]
        if game.state.turn.seat == 0 and game.state.round > 3:
            break
    assert 2 in losses


@T
def test_final_plague_one_land_each_best_before_wins():
    state = make_state([0, 1, 2] + [None] * 9, seats=3)
    state.armies = [3, 2, 1] + [0] * 9
    state.settings = Settings(players=3, final_plague_round=1, plague_first=2,
                              black_death=True, idle_turns=2)
    state.round = 1
    state.players[0].idle_streak = 2
    emit = Recorder()
    plague.final_plague(state, ScriptedDice(picks=[0] * 20), emit)
    assert state.armies[0] == 1 and state.owner[1] is None and state.owner[2] is None
    victory.eliminate_many(state, {0: (1, 3), 1: (1, 2), 2: (1, 1)}, emit)
    assert state.players[0].alive and state.players[0].rank is None  # rank 1 set by check_end
    assert (state.players[1].alive, state.players[1].rank) == (False, 2)
    assert (state.players[2].alive, state.players[2].rank) == (False, 3)


@T
def test_round_limit_tie_after_ten_extra_rounds_last_in_order_wins():
    state = make_state([0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2], seats=3)
    state.settings = Settings(players=3, win_mode="round_limit", round_limit=5)
    state.round = 14
    assert victory.check_end(state, Recorder(), round_end=True) is False
    state.round = 15
    assert victory.check_end(state, Recorder(), round_end=True) is True
    assert state.winner == 2  # equal scores and armies: last in turn order


@T
def test_domination_only_at_round_end():
    state = make_state([0] * 8 + [1, 2, 1, 2], seats=3)
    state.settings = Settings(players=3, win_mode="domination", domination_share=0.6)
    assert victory.check_end(state, Recorder(), round_end=False) is False
    assert victory.check_end(state, Recorder(), round_end=True) is True
    assert state.winner == 0


# ---------------------------------------------------------------- views / talk

@T
def test_secret_pact_and_private_message_hidden_from_third_seat():
    game = _signed_game([6, 6, 6, 1, 1] * 10)
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": True, "target": 1,
                           "stakes": {"0": 1, "2": 1}}, "sources": [{"territory": 1, "armies": 1}]})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 4, "armies": 1}]})
    game.act(0, {"type": "message", "to": 2, "text": "SECRETWORD26"})
    for seat in (1, 99):
        v = views.view(game, seat)
        assert v["pacts"] == []
        assert all(e["data"].get("text") != "SECRETWORD26" for e in v["events"])
        assert not any(e["type"] == "message" for e in v["events"])
    for seat in (0, 2):
        v = views.view(game, seat)
        assert len(v["pacts"]) == 1 and v["pacts"][0]["stakes"] == {0: [[1, 1]], 2: [[4, 1]]}
        assert any(e["data"].get("text") == "SECRETWORD26" for e in v["events"])
    assert views.spectator(game)["pacts"][0]["stakes"] == {0: [[1, 1]], 2: [[4, 1]]}
    assert views.facts(game, 1)["pacts"] == []


@T
def test_fog_seat_sees_only_its_own_neighbour_and_partner_counts():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    v = views.view(game, 1)
    by_id = {t["id"]: t for t in v["territories"]}
    assert by_id[2]["armies"] == 6 and by_id[1]["armies"] == 9  # own and neighbour
    assert by_id[8]["armies"] is None  # far seat-2 land: hidden
    assert "clear_to" not in str(v["events"])
    assert views.spectator(game)["territories"][8]["armies"] == 6


@T
def test_fog_attack_roll_dropped_for_seat_seeing_only_one_land():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 4, "stop_when_armies_left": 1})
    seen1 = views.events_for(game.events, 1)
    assert not any(e["type"] == "roll" for e in seen1)
    ended1 = [e for e in seen1 if e["type"] == "attack_ended"][0]
    assert ended1["data"]["lost"] is None and ended1["data"]["killed"] is None
    assert any(e["type"] == "roll" for e in views.events_for(game.events, 2))
    assert any(e["type"] == "roll" for e in views.events_for(game.events, 0))


@T
def test_public_message_needs_one_reply_per_living_seat():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    game.act(0, {"type": "message", "to": "all", "text": "hello"})
    assert [w["seat"] for w in game.awaiting()] == [1, 2]
    game.act(1, {"type": "reply", "id": 0, "text": None})
    assert [w["seat"] for w in game.awaiting()] == [2]
    game.act(2, {"type": "reply", "id": 0, "text": "hi"})
    assert game.state.turn.open == []
    with pytest.raises(RuleError):
        game.act(0, {"type": "message", "to": "all", "text": "again"})


@T
def test_offer_chain_stops_after_three_offers():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": False},
                 "sources": []})
    for _ in range(2):
        who = game.awaiting()[0]["seat"]
        game.act(who, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "counter",
                       "terms": {"kind": "ceasefire", "rounds": 1, "secret": False}, "sources": []})
    who = game.awaiting()[0]["seat"]
    with pytest.raises(RuleError):
        game.act(who, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "counter",
                       "terms": {"kind": "ceasefire", "rounds": 1, "secret": False}, "sources": []})
    game.act(who, {"type": "answer", "id": game.awaiting()[0]["id"], "answer": "refuse", "sources": []})
    assert game.state.turn.open == []


@T
def test_text_cleaning_and_truncation():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    game.state.settings = Settings(players=3, start_pool=0, start_armies=6,
                                   final_plague_round=0, idle_turns=20, message_length=5)
    game.act(0, {"type": "message", "to": 1, "text": "ab\x01cd\u202eXYZ"})
    assert game.state.turn.open[0]["text"] == "abcdX"


# ---------------------------------------------------------------- dice / odds

@T
def test_secret_dice_matches_independent_hmac_stream():
    key = hashlib.sha256(b"attack26a-dice").digest()
    stream = b"".join(hmac.new(key, i.to_bytes(8, "big"), hashlib.sha256).digest() for i in range(4))
    # below(2) consumes exactly one byte each and uses the top bit
    d = SecretDice(key)
    assert [d.below(2) for _ in range(5)] == [b >> 7 for b in stream[:5]]
    assert d.position == 5
    resumed = SecretDice(key, d.position)
    assert resumed.below(2) == d.below(2)
    assert SecretDice(key).fingerprint() == hashlib.sha256(key).hexdigest()
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key, -1)


@T
def test_odds_plan_table_and_edges():
    dist = odds.roll_distribution(3, 2)
    assert abs(dist[(2, 0)] - 0.2926) < 0.001 and abs(dist[(1, 1)] - 0.3358) < 0.001
    assert abs(dist[(0, 2)] - 0.3717) < 0.001
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert abs(odds.capture_chance(3, 2) - 0.656) < 0.002
    assert abs(odds.capture_chance(15, 10) - 0.877) < 0.002
    assert odds.capture_chance(0, 5) == 0.0 and odds.capture_chance(5, 0) == 1.0
    assert odds.capture_chance(5, 5, max_loss=0) == 0.0
    assert odds.expected_losses(0, 5) == (0.0, 0.0)
    assert abs(odds.capture_chance(5, 3) - odds.capture_chance(5, 3, max_loss=99)) < 1e-12


@T
def test_replacement_frees_only_uncollected_stake_not_sweetener():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies = [10, 10, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4]
    emit = Recorder()
    old = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                   "stakes": {"0": 4}, "sweeteners": {"0": 2}},
                     [{"territory": 0, "armies": 6}], [], emit)
    new = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {"0": 6}},
                     [{"territory": 0, "armies": 6}], [], emit)
    assert old.status == "ended" and new.stakes[0] == [[0, 6]]
    assert state.players[1].reserve == 2  # old sweetener paid at replacement
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {"0": 9}},
                   [{"territory": 0, "armies": 9}], [], emit)


@T
def test_dead_seat_under_fog_sees_every_number():
    settings = Settings(players=3, start_pool=0, start_armies=6, fog=True,
                        final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.players[1].alive is False
    assert all(t["armies"] is not None for t in views.view(game, 1)["territories"])
    assert views.view(game, 0)["territories"][8]["armies"] is None


@T
def test_end_pact_sign_by_wrong_pair_is_refused():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], Recorder())
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 2, {"kind": "end_pact", "pact_id": pact.id, "secret": False}, [], [], Recorder())
    assert pact.status == "active"


@T
def test_same_key_deals_same_game():
    def deal():
        game = Game.new(Settings(players=4), small_map(), SecretDice(hashlib.sha256(b"same26").digest()),
                        ["A", "B", "C", "D"])
        return game.state.order, list(game.state.owner)
    assert deal() == deal()


@T
def test_odds_concurrent_endless_tables_consistent():
    results = {}

    def work(i):
        results[i] = (odds.capture_chance(40, 40), odds.expected_losses(40, 40))

    import threading
    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results.values())) == 1
