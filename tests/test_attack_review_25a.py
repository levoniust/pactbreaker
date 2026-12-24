"""Attack round 25, part A: rules subjects (engine, pacts, plague, victory,
talk, views, dice, odds -- combat lives in engine.py; there is no combat.py).

Independent referee written from docs/PLAN.md section 2 and docs/CONTRACTS.md,
without importing pactbreaker.simulate. 24A/24B were not present in this bundle
(no docs/ATTACK-REVIEW-24*.md), so only round 23 findings were consulted as
already-fixed history. No src/ file was changed: proven mistakes are strict
xfail tests; everything else is a regression / contract check.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import math
import random

import pytest

from pactbreaker import bots, dice, engine, odds, pacts, plague, settings as settings_mod, talk, victory, views, worldmap
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


def _new(settings, owner, order, dice_obj):
    return Game.new(settings, small_map(), dice_obj, [f"P{i}" for i in range(len(order))],
                    order=order, owner=owner)


def _place_all(game, seat):
    due = game.state.turn.armies_due
    assert due > 0
    owned = game.state.owned(seat)
    return {"type": "place", "placements": [{"territory": owned[0], "armies": due}]}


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
        n
        for p in state.pacts
        if p.status == "active" and not p.collected and seat in (p.a, p.b)
        for part in (p.stakes, p.sweeteners)
        for t, n in part.get(seat, ())
        if t == tid
    )


def _referee_check(state, label):
    assert len(state.owner) == len(state.armies) == len(state.world.territories), label
    for t, (o, n) in enumerate(zip(state.owner, state.armies)):
        assert isinstance(n, int) and not isinstance(n, bool) and n >= 0, (label, t, n)
        assert (o is None) == (n == 0), (label, t, o, n)
        assert o is None or 0 <= o < len(state.players), (label, t, o)
    for p in state.players:
        held = sum(1 for o in state.owner if o == p.seat)
        if p.alive and state.phase != Phase.OVER:
            assert held >= 1, (label, "alive with no land", p.seat)
        if not p.alive:
            assert held == 0, (label, "dead still holds land", p.seat)
        assert victory.score(state, p.seat) == _score_ref(state, p.seat), (label, "score", p.seat)
    for t in range(len(state.owner)):
        assert state.reserved(t) == _reserved_ref(state, t), (label, "reserved", t)
    for p in state.pacts:
        if not isinstance(p.terms, dict):
            continue
        for seat in (p.a, p.b):
            promised = p.terms.get("stakes", {}).get(seat, p.terms.get("stakes", {}).get(str(seat), 0))
            promised += p.terms.get("sweeteners", {}).get(seat, p.terms.get("sweeteners", {}).get(str(seat), 0))
            got = sum(n for _t, n in p.stakes.get(seat, ())) + sum(n for _t, n in p.sweeteners.get(seat, ()))
            assert got <= promised, (label, "pact armies exceed promised", p.id, seat, got, promised)
            if not p.collected:
                assert got == promised, (label, "uncollected pact armies", p.id, seat, got, promised)


def _referee_events(before_owner, before_armies, events, game, label):
    delta = {}

    def add(tid, n):
        delta[tid] = delta.get(tid, 0) + n

    if any(e["type"] == "game_started" for e in events):
        return
    for e in events:
        d, kind = e["data"], e["type"]
        if kind == "placed":
            for pl in d["placements"]:
                add(pl["territory"], pl["armies"])
        elif kind == "roll":
            assert d["attack"] == sorted(d["attack"], reverse=True)
            assert d["defend"] == sorted(d["defend"], reverse=True)
            assert all(1 <= x <= 6 for x in d["attack"] + d["defend"])
            assert d["attack_loss"] + d["defend_loss"] == min(len(d["attack"]), len(d["defend"])), (label, d)
            add(d["from"], -d["attack_loss"])
            add(d["to"], -d["defend_loss"])
        elif kind == "conquered":
            add(d["from"], -d["armies"])
            add(d["to"], d["armies"])
        elif kind == "moved":
            add(d["from"], -d["armies"])
            add(d["to"], d["armies"])
        elif kind == "armies_left":
            for t, n in d["territories"]:
                add(t, -n)
        elif kind == "black_death":
            assert d["loss"] == sum(n for _t, n in d["territories"]), (label, d)
            for t, n in d["territories"]:
                add(t, -n)
        elif kind == "final_plague":
            assert sum(n for _t, n in d["territories"]) == sum(d["losses"].values()), (label, d)
            for t, n in d["territories"]:
                add(t, -n)
        elif kind == "pact_ended":
            assert d["reason"] in ("time", "agreed", "replaced", "last_two", "eliminated"), (label, d)
            assert all(s in (p.a, p.b) for p in game.state.pacts if p.id == d["pact_id"] for s in d["kept"])
    for tid in range(len(before_armies)):
        assert game.state.armies[tid] - before_armies[tid] == delta.get(tid, 0), (
            label, "army delta", tid, game.state.armies[tid] - before_armies[tid], delta.get(tid, 0))


class _RandomLegal:
    """Random legal actor built from game.allowed / game.attacks only."""

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def act(self, game, seat):
        state = game.state
        if state.turn.open:
            waiting = game.awaiting()[0]
            if waiting["kind"] == "reply":
                return {"type": "reply", "id": waiting["id"], "text": None}
            return {"type": "answer", "id": waiting["id"], "answer": self.rng.choice(["refuse", "refuse", "accept"]),
                    "sources": []}
        if state.phase == Phase.PLACEMENT:
            return _place_all(game, seat) if state.turn.armies_due else {"type": "place", "placements": []}
        if state.phase == Phase.REINFORCE:
            return _place_all(game, seat) if state.turn.armies_due else {"type": "place", "placements": []}
        if state.phase == Phase.ATTACK:
            cands = [c for c in game.attacks(seat) if c["free"] >= 1]
            if cands and self.rng.random() < 0.8:
                c = self.rng.choice(cands)
                stop = 1 if game.state.armies[c["from"]] <= 2 else self.rng.choice([1, 1, 2])
                return {"type": "attack", "from": c["from"], "to": c["to"], "stop_when_armies_left": stop}
            return {"type": "end_attacks"}
        if state.phase == Phase.MOVE:
            return {"type": "end_turn"}
        return {"type": "end_turn"}


def _play_referee(settings, bot_factories, max_actions=4000, seed=0, world=None):
    dice_obj = SecretDice(hashlib.sha256(f"attack25a:{seed}".encode()).digest())
    game = Game.new(settings, world or small_map(), dice_obj, [f"P{i}" for i in range(settings.players)])
    actors = {seat: (factory(seat) if callable(factory) else factory)
              for seat, factory in enumerate(bot_factories)}
    actions = 0
    while game.state.phase != Phase.OVER:
        assert actions < max_actions, f"game did not end: {settings} actions={actions} round={game.state.round}"
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        before_owner, before_armies = list(game.state.owner), list(game.state.armies)
        before_level = {p.seat: p.plague_level for p in game.state.players}
        action = actors[seat].act(game, seat)
        new_events = game.act(seat, action)
        actions += 1
        assert [e["no"] for e in game.events] == list(range(1, len(game.events) + 1)), "event numbering"
        _referee_events(before_owner, before_armies, new_events, game, f"seat={seat} action={action}")
        _referee_check(game.state, f"seat={seat} action={action}")
        for e in new_events:
            if e["type"] == "turn_ended":
                lvl = before_level[e["seat"]] + (1 if any(x["type"] == "black_death" for x in new_events) else 0)
                expected = int(settings.plague_first * (settings.plague_growth ** lvl)) if settings.black_death and settings.plague_first else 0
                assert e["data"]["next_loss"] == expected, (e, expected)
                assert e["data"]["idle_streak"] == game.state.players[e["seat"]].idle_streak
    ranks = {p.seat: p.rank for p in game.state.players}
    assert sorted(ranks.values()) == list(range(1, len(ranks) + 1)), ranks
    assert game.events[-1]["type"] == "dice_revealed"
    assert game.events[-1]["data"]["key"] == dice_obj.key.hex()
    game_over = [e for e in game.events if e["type"] == "game_over"]
    assert len(game_over) == 1
    assert game_over[0]["data"]["ranking"] == sorted(ranks, key=lambda s: (ranks[s], s))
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
        (worldmap.validate, ["world"]),
        (worldmap.small_map, []),
        (worldmap.region_bonus, ["size"]),
        (worldmap.owned_regions, ["state", "seat"]),
    ]
    for fn, params in checks:
        sig = inspect.signature(fn)
        names = [name for name in sig.parameters if name not in ("self", "cls")]
        assert names[: len(params)] == params, (fn.__qualname__, names, params)
    assert inspect.signature(SecretDice.__init__).parameters.keys() >= {"key", "position"}
    assert inspect.signature(ScriptedDice.__init__).parameters.keys() >= {"rolls", "picks"}
    assert "fresh" in vars(SecretDice) and "fingerprint" in vars(SecretDice)
    assert bots.BOTS.keys() >= {"random", "greedy", "defender", "opportunist", "pacifist", "faker", "traitor"}


# ---------------------------------------------------------------- fuzz

@T
def test_referee_bot_games_all_presets_last_standing():
    # campaign is run on a generated world (5 players need 15 territories);
    # the other presets run on the small map with territories/regions overridden.
    names = ["greedy", "defender", "opportunist", "random", "pacifist", "traitor"]
    total = 0
    for preset, players in [("quick", 2), ("duel", 2), ("standard", 3),
                            ("pure_strategy", 3), ("snake_pit", 3)]:
        settings = settings_mod.make(preset, territories=12, regions=3, players=players,
                                     final_plague_round=5, start_pool=1, fog=(preset == "snake_pit"))
        for seed in range(12):
            factories = [_bot(names[(seed + i) % len(names)]) for i in range(players)]
            total += _play_referee(settings, factories, seed=100 * seed + players)
    settings = settings_mod.make("campaign", players=5, territories=15, regions=4, final_plague_round=6)
    from pactbreaker import worldgen

    for seed in range(6):
        world = worldgen.generate(settings, worldgen.encode(settings, 1000 + seed))
        factories = [_bot(names[(seed + i) % len(names)]) for i in range(5)]
        total += _play_referee(settings, factories, seed=9000 + seed, world=world)
    assert total > 0


@T
def test_referee_bot_games_win_modes_and_fog():
    combos = []
    for win_mode, rl, fp in [("last_standing", 0, 4), ("domination", 0, 5),
                             ("round_limit", 5, 0), ("round_limit", 4, 0)]:
        for fog in (False, True):
            combos.append((win_mode, rl, fp, fog))
    for i, (win_mode, rl, fp, fog) in enumerate(combos):
        settings = settings_mod.make("standard", players=3, territories=12, regions=3,
                                     win_mode=win_mode, round_limit=rl, final_plague_round=fp,
                                     start_pool=1, fog=fog, pact_yield=1 if fog else 0)
        for seed in range(12):
            factories = [_bot(n) for n in (["greedy", "defender", "opportunist"],
                                            ["random", "greedy", "traitor"],
                                            ["pacifist", "faker", "greedy"])[(i + seed) % 3]]
            assert _play_referee(settings, factories, seed=500 + i * 10 + seed) > 0


@T
def test_referee_random_legal_games_with_pacts_and_stakes():
    for fog, secret in [(False, True), (True, False), (True, True)]:
        settings = settings_mod.make("standard", players=4, territories=12, regions=3,
                                     win_mode="last_standing", final_plague_round=4,
                                     start_pool=0, fog=fog, secret_pacts=secret, stakes=True,
                                     sweeteners=True, pact_yield=1)
        for seed in range(6):
            factories = [_RandomLegal(100 + seed * 10 + i) for i in range(4)]
            assert _play_referee(settings, factories, seed=3000 + seed) > 0
            factories = [_RandomLegal(200 + seed * 10 + i) if i % 2 == 0
                         else _bot(["greedy", "traitor", "defender"][(i + seed) % 3]) for i in range(4)]
            assert _play_referee(settings, factories, seed=3100 + seed) > 0


@T
def test_referee_many_short_bot_games():
    total = 0
    for players, win_mode, fp in [(2, "last_standing", 4), (3, "domination", 5), (4, "round_limit", 0)]:
        settings = settings_mod.make("standard", players=players, territories=12, regions=3,
                                     win_mode=win_mode, final_plague_round=fp,
                                     round_limit=5 if win_mode == "round_limit" else 0,
                                     start_pool=1, fog=(players == 4))
        names = ["greedy", "defender", "opportunist", "random", "faker", "pacifist", "traitor"]
        for k in range(30):
            factories = [_bot(names[(k + i) % len(names)]) for i in range(players)]
            total += _play_referee(settings, factories, seed=7000 + k * 10 + players)
    assert total > 1000


# ---------------------------------------------------------------- signed turn (new rule)

def _signed_game(rolls):
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=rolls, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


def _sign_joint(game, rounds=2):
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": rounds, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})


@T
def test_signed_turn_stored_and_pre_signing_attack_does_not_count():
    game = _signed_game([1, 1, 1, 6, 6] * 5)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    _sign_joint(game)
    pact = game.state.pacts[-1]
    assert pact.signed_turn == game.state.turn_no
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_post_signing_attack_counts():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.took_since is True
    assert plague.tried_target(game.state, pact) is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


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
def test_signed_turn_minus_one_keeps_old_rule():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, [], [], Recorder())
    pact.signed_turn = -1
    state.turn.best_by_target[2] = 0.8
    state.turn.fail_by_target[2] = 0.4  # chance taken 0.6 >= 0.5*0.8
    assert plague.tried_target(state, pact) is True
    assert plague.tried_target(state, pact) == plague.real_try(state, target=2)


@T
def test_joint_target_reachable_in_signing_turn_when_adjacency_then_lost():
    rolls = [1, 1, 1, 6, 6] + [6, 6, 6, 1, 1] * 20
    game = _signed_game(rolls)
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})  # token, after signing
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_turn"})
    game.act(2, {"type": "place", "placements": [{"territory": 4, "armies": game.state.turn.armies_due}]})
    game.act(2, {"type": "attack", "from": 4, "to": 1, "stop_when_armies_left": 1})  # seat 2 takes seat 0's only target-adjacent land
    game.act(2, {"type": "end_turn"})
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_turn"})
    game.act(1, {"type": "place", "placements": [{"territory": 2, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_turn"})
    game.act(2, {"type": "place", "placements": [{"territory": 4, "armies": game.state.turn.armies_due}]})
    game.act(2, {"type": "end_turn"})  # round 2 ends: last_round reached
    pact = game.state.pacts[-1]
    assert 0 in pact.reachable
    assert game.state.players[0].pacts_broken == 1
    assert pact.status == "broken"


# ---------------------------------------------------------------- pact edges

@T
def test_pact_broken_by_attack_in_knockout_turn_before_first_roll():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                           "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 1, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].collected is False
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[1].alive is False and game.state.players[1].rank == 3
    assert game.state.players[0].pacts_broken == 1
    kinds = [e["type"] for e in game.events]
    assert kinds.index("pact_broken") < kinds.index("eliminated")
    assert not any(e["type"] == "pact_ended" and e["data"]["pact_id"] == pact.id for e in game.events)


@T
def test_three_pacts_same_pair_replace_only_same_kind():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    a = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], emit)
    b = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                 "max_armies": 3, "borders": [1]}, [], [], emit)
    c = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, [], [], emit)
    assert [p.id for p in state.pacts] == [0, 2, 4]
    assert all(p.status == "active" for p in state.pacts)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 5, "secret": True}, [], [], emit)
    assert (a.status, b.status, c.status) == ("ended", "active", "active")
    assert state.pacts[-1].terms["secret"] is True and state.pacts[-1].terms["rounds"] == 5
    ended = [e for e in emit.events if e["type"] == "pact_ended"]
    assert ended and ended[-1]["data"] == {"pact_id": a.id, "reason": "agreed", "kept": []}
    assert all(p.pacts_kept == 0 for p in state.players)


@T
def test_stale_offer_id_after_counter_is_refused_then_counter_acceptable():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 3}, "sources": []})
    for seat in (0, 1):
        with pytest.raises(RuleError):
            game.act(seat, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.turn.open and game.state.turn.open[0]["id"] == 1
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 3


@T
def test_shared_border_taken_land_no_longer_counts():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 2, "borders": [1, 2]}, [], [], emit)
    pacts.on_captured(state, 1)
    assert pact.taken == [1] and pacts.border_lands(pact) == [2]
    state.armies[1] = 5
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "active"
    state.armies[2] = 5
    pacts.on_turn_end(state, 1, emit)
    assert pact.status == "broken"


@T
def test_ceasefire_yield_only_public_earlier_round_alive_partner():
    def build(round_, signed, secret=False, last=3):
        state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                           settings=Settings(players=3, pact_yield=2), round=round_)
        pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": secret}, [], [], Recorder())
        pact.signed_round, pact.last_round = signed, last
        return state

    assert pacts.ceasefire_yield(build(2, 1), 0) == 2
    assert pacts.ceasefire_yield(build(1, 1), 0) == 0
    assert pacts.ceasefire_yield(build(2, 1, secret=True), 0) == 0
    assert pacts.ceasefire_yield(build(2, 1, last=1), 0) == 0


@T
def test_joint_target_collected_one_tried_one_breaker_stakes():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3, settings=Settings(players=3))
    state.armies = [5] * 12
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                                    "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                      [{"territory": 0, "armies": 1}], [{"territory": 2, "armies": 1}], emit)
    pacts.on_turn_end(state, 0, emit)
    assert pact.collected is True
    pact.tried, pact.reachable, state.round = [0], [0, 1], 2
    pacts.on_round_end(state, emit)
    assert pact.status == "broken" and pact.broken_by == 1
    assert (state.players[0].pacts_kept, state.players[1].pacts_broken) == (1, 1)
    assert state.players[0].reserve == 2  # own stake back + breaker's stake


# ---------------------------------------------------------------- last army / combat

@T
def test_take_armies_never_last_while_another_above_one():
    assert plague.take_armies({0: 1, 1: 5}, 3, ScriptedDice(picks=[0] * 3)) == {1: 3}
    assert plague.take_armies({0: 1, 1: 1, 2: 1}, 5, ScriptedDice(picks=[0, 0, 0])) == {0: 1, 1: 1, 2: 1}
    assert plague.take_armies({0: 2, 1: 2}, 10, ScriptedDice(picks=[0] * 10)) == {0: 2, 1: 2}
    assert plague.take_armies({}, 3, ScriptedDice()) == {}
    assert plague.take_armies({0: 3}, 0, ScriptedDice()) == {}


@T
def test_hypothesis_take_armies_bounds():
    from hypothesis import given, settings as hp
    from hypothesis import strategies as st

    @hp(max_examples=30, deadline=None)
    @given(st.lists(st.integers(1, 4), min_size=1, max_size=4), st.integers(0, 8))
    def run(armies_list, count):
        armies = {i: n for i, n in enumerate(armies_list)}
        lost = plague.take_armies(dict(armies), count, ScriptedDice(picks=[0] * 30))
        assert sum(lost.values()) <= min(count, sum(armies.values()))
        assert all(lost.get(t, 0) <= n for t, n in armies.items())
        # while more than one army per territory remains in total, no last army goes
        if sum(armies.values()) - count > len(armies):
            assert all(armies[t] - lost.get(t, 0) >= 1 for t in armies)

    run()


@T
def test_attack_advance_clamped_to_last_dice_minimum_and_empty_land():
    def run(advance, owner, rolls):
        settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
        game = _new(settings, owner, [0, 1, 2], ScriptedDice(rolls=rolls, picks=[]))
        game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
        action = {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1}
        if advance is not None:
            action["advance"] = advance
        game.act(0, action)
        return game

    assert run(1, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [6, 6, 6, 1, 1] * 10).state.armies[2] == 3
    assert run(99, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [6, 6, 6, 1, 1] * 10).state.armies[2] == 8
    assert run(1, [0, 0, None, 1, 2, 2, 2, 2, 2, 2, 2, 2], []).state.armies[2] == 1
    assert run(None, [0, 0, None, 1, 2, 2, 2, 2, 2, 2, 2, 2], []).state.armies[2] == 8


@T
def test_plague_level_remembered_after_a_real_try():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                       settings=Settings(players=3, idle_turns=2, plague_first=2, plague_growth=2,
                                         final_plague_round=0))
    state.armies = [5] * 12
    emit = Recorder()

    def turn(captured):
        state.turn.captured = captured
        state.turn.fail_chance = 1.0
        plague.end_turn(state, 0, ScriptedDice(picks=[0] * 10), emit)

    turn(False)
    turn(False)
    assert (state.players[0].idle_streak, state.players[0].plague_level, sum(state.armies)) == (2, 1, 58)
    turn(True)
    turn(False)
    turn(False)
    assert (state.players[0].idle_streak, state.players[0].plague_level, sum(state.armies)) == (2, 2, 54)


# ---------------------------------------------------------------- final plague / victory

@T
def test_final_plague_one_land_each_all_die_best_before_wins():
    state = make_state([0, 1, 2] + [None] * 9, seats=3,
                       settings=Settings(players=3, final_plague_round=1), round=1)
    state.armies = [1, 1, 1] + [0] * 9
    emit = Recorder()
    plague.final_plague(state, ScriptedDice(picks=[0] * 3), emit)
    before = {s: (1, 1) for s in range(3)}
    victory.eliminate_many(state, before, emit)
    assert [(p.seat, p.alive, p.rank) for p in state.players] == [(0, True, 1), (1, False, 2), (2, False, 3)]


@T
def test_final_plague_two_survivors_end_pacts_last_two():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3, settings=Settings(players=3))
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    pacts.on_turn_end(state, 0, emit)
    for t in (4, 5, 8, 11):
        state.owner[t] = None
        state.armies[t] = 0
    victory.eliminate_many(state, {0: (4, 8), 1: (4, 8), 2: (4, 8)}, emit)
    assert [p.seat for p in state.players if p.alive] == [0, 1]
    assert state.players[2].rank == 3 and pact.status == "ended"
    assert [e["data"]["reason"] for e in emit.events if e["type"] == "pact_ended"] == ["last_two"]


@T
def test_domination_only_at_round_end_and_round_limit_extra_rounds():
    state = make_state([0] * 6 + [1] * 6, seats=2,
                       settings=Settings(players=2, win_mode="domination", domination_share=0.5))
    emit = Recorder()
    assert victory.check_end(state, emit, round_end=False) is False
    assert victory.check_end(state, emit, round_end=True) is True and state.winner == 0

    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                       settings=Settings(players=3, win_mode="round_limit", round_limit=2), round=2)
    state.armies = [2] * 12
    emit = Recorder()
    assert victory.check_end(state, emit, round_end=True) is False
    state.round = 12
    assert victory.check_end(state, emit, round_end=True) is True
    assert state.winner == 2  # tied on score and armies: last in turn order


@T
def test_reinforcement_escalation_and_region_bonus():
    for rnd, expected in [(1, 5), (10, 6), (12, 7), (14, 8)]:
        state = make_state([0] * 6 + [1] * 6, seats=2,
                           settings=Settings(players=2, escalation_start=10, escalation_every=2), round=rnd)
        assert reinforcement(state, 0) == expected


# ---------------------------------------------------------------- talk / visibility

@T
def test_talk_budgets_and_counter_limit():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, offers_per_pact=2, messages_per_turn=6)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "answer", "id": 1, "answer": "counter",
                     "terms": {"kind": "ceasefire", "rounds": 3}, "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 2


@T
def test_secret_pact_and_private_message_hidden_from_third_and_outsider():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, fog=True)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "message", "to": 2, "text": "SECRET_MARKER_25A"})
    game.act(2, {"type": "reply", "id": 0, "text": None})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {"0": 1}}, "sources": [{"territory": 1, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert "SECRET_MARKER_25A" in str(views.view(game, 0)) and "SECRET_MARKER_25A" in str(views.view(game, 2))
    assert "SECRET_MARKER_25A" not in str(views.view(game, 1))
    assert [p["id"] for p in views.view(game, 0)["pacts"]] == [1]
    assert views.view(game, 2)["pacts"] == [] and views.view(game, 99)["pacts"] == []
    assert "stakes" in views.view(game, 1)["pacts"][0]
    assert views.view(game, 99)["dice"] == {"fingerprint": game.dice.fingerprint()}
    assert "clear_to" not in str(views.own_events(game.events, 2))


@T
def test_fog_former_owner_sees_rolls_but_not_advance_count():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, fog=True)
    game = _new(settings, [0, 0, 1, 2, 1, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    evs = views.own_events(game.events, 1)
    assert any(e["type"] == "roll" and "position" not in e["data"] for e in evs)
    conquered = [e for e in evs if e["type"] == "conquered"]
    assert conquered and conquered[0]["data"]["armies"] is None
    assert [t["armies"] for t in views.view(game, 1)["territories"]][2] is None


# ---------------------------------------------------------------- atomicity / dice / odds

@T
def test_refused_actions_change_nothing_including_dice():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=20)
    bad = [
        {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 0},
        {"type": "attack", "from": 1, "to": 2, "advance": -1},
        {"type": "attack", "from": 9, "to": 2},
        {"type": "place", "placements": [{"territory": 1, "armies": 1}]},
        {"type": "offer", "to": 1, "terms": {"kind": "joint_target", "rounds": 1, "target": 1}, "sources": []},
        {"type": "message", "to": 1, "text": 42},
        {"type": "unknown_thing"},
    ]
    for action in bad:
        game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
        game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
        before = (list(game.state.armies), list(game.state.owner), len(game.events), game.dice.position, game.state.phase)
        with pytest.raises(RuleError):
            game.act(0, action)
        assert (list(game.state.armies), list(game.state.owner), len(game.events),
                game.dice.position, game.state.phase) == before, action


@T
def test_scripted_dice_exhaustion_mid_attack_rolls_back():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = _new(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(rolls=[6, 6], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    before = (list(game.state.armies), len(game.events), list(game.dice._rolls))
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert (list(game.state.armies), len(game.events), list(game.dice._rolls)) == before


@T
def test_secret_dice_matches_independent_hmac_stream():
    key = bytes(range(32))
    dice_obj = SecretDice(key)
    # below(6) uses one byte, shifted by 5, rejecting values >= 6
    raw = b""
    pos = 0
    expected = []
    while len(expected) < 6:
        block = hmac.new(key, (pos // 32).to_bytes(8, "big"), hashlib.sha256).digest()
        for byte in block[pos % 32:]:
            value = byte >> 5
            if value < 6:
                expected.append(value + 1)
                pos += 1
                if len(expected) == 6:
                    break
            else:
                pos += 1
    assert dice_obj.roll(6) == expected
    assert dice_obj.position == pos
    # resume from the consumed position reproduces the next rolls exactly
    a, b = SecretDice(key), SecretDice(key)
    a.roll(3)
    b = SecretDice(key, a.position)
    assert b.roll(5) == a.roll(5)
    assert SecretDice(key).fingerprint() == hashlib.sha256(key).hexdigest()
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key, -1)


@T
def test_odds_plan_table_and_edge_rules():
    dist = odds.roll_distribution(3, 2)
    assert abs(dist[(2, 0)] - 0.2926) < 0.001 and abs(dist[(1, 1)] - 0.3358) < 0.001
    assert abs(dist[(0, 2)] - 0.3717) < 0.001
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert abs(odds.capture_chance(3, 2) - 0.656) < 0.002
    assert abs(odds.capture_chance(15, 10) - 0.877) < 0.002
    assert odds.capture_chance(0, 5) == 0.0 and odds.capture_chance(5, 0) == 1.0
    assert odds.capture_chance(5, 5, max_loss=0) == 0.0
    assert odds.expected_losses(0, 5) == (0.0, 0.0)


@T
def test_odds_concurrent_endless_tables_consistent():
    results = {}

    def work(n):
        results[n] = (odds.capture_chance(40, 40), odds.expected_losses(40, 40))

    import threading
    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results.values())) == 1


@T
@pytest.mark.parametrize("phase,within", [("attack", True), ("move", False)])
def test_within_reach_in_the_signing_turn_only_while_attacks_are_possible(phase, within):
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    if phase == "move":
        game.act(0, {"type": "end_attacks"})
    assert game.state.phase.value == phase
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == ([0] if within else [])
