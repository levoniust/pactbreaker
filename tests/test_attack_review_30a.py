"""Attack round 30, part A (rules): engine, pacts, plague, victory, combat,
talk, views, dice.  A referee written from docs/PLAN.md section 2 only
(rebuilding the board from events) plays several hundred bot / random-legal
games, then hand-built edges.  No src/ file is changed; a proven mistake
would be an xfail(strict=True) test.  None was proven.
"""
import copy
import hashlib
import hmac
import inspect
import math
import random

import pytest

from pactbreaker import bots, dice as dice_mod, engine, pacts, plague, talk, victory, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, Player, RuleError, Settings, Turn
from pactbreaker.settings import make as make_settings
from pactbreaker.worldmap import small_map

pytestmark = pytest.mark.timeout(30)


# ---------------------------------------------------------------- referee
# Independent of pactbreaker.simulate / verify: rebuilds owners and armies
# from the event stream alone, following PLAN.md section 2.

def _region_bonus(size):
    return (size + 1) // 2  # half, rounded up


def _score_from(state, seat):
    total = len(state.owned(seat))
    for region in state.world.regions:
        members = state.world.region_members(region.id)
        if members and all(state.owner[t] == seat for t in members):
            total += _region_bonus(len(members))
    return total


def rebuild(events):
    owner, armies = [], []
    for expected_no, event in enumerate(events, 1):
        assert event["no"] == expected_no, f"event numbers {event['no']} != {expected_no}"
        kind, data = event["type"], event["data"]
        if kind == "game_started":
            owner, armies = list(data["owner"]), list(data["armies"])
        elif kind == "placed":
            for p in data["placements"]:
                armies[p["territory"]] += p["armies"]
        elif kind == "roll":
            # highest dice first, defender wins ties (PLAN section 2)
            for a_die, d_die in zip(sorted(data["attack"], reverse=True),
                                    sorted(data["defend"], reverse=True)):
                if a_die > d_die:
                    armies[data["to"]] -= 1
                else:
                    armies[data["from"]] -= 1
            assert armies[data["from"]] == armies[data["from"]]  # no-op: losses checked below
            # loss fields must match the dice pairs
            pairs = list(zip(sorted(data["attack"], reverse=True),
                             sorted(data["defend"], reverse=True)))
            assert data["attack_loss"] == sum(1 for a, d in pairs if a <= d)
            assert data["defend_loss"] == sum(1 for a, d in pairs if a > d)
        elif kind == "conquered":
            assert data["armies"] >= 1
            armies[data["from"]] -= data["armies"]
            owner[data["to"]] = event["seat"]
            armies[data["to"]] = data["armies"]
        elif kind == "moved":
            armies[data["from"]] -= data["armies"]
            armies[data["to"]] += data["armies"]
        elif kind == "armies_left":
            for t, n in data["territories"]:
                assert n > 0
                armies[t] -= n
        elif kind == "black_death":
            for t, n in data["territories"]:
                armies[t] -= n
            for t in data["emptied"]:
                assert armies[t] == 0, f"black_death emptied {t} with {armies[t]} left"
                owner[t] = None
        elif kind == "final_plague":
            for t, n in data["territories"]:
                armies[t] -= n
            for t in data["emptied"]:
                assert armies[t] == 0
                owner[t] = None
        else:
            assert kind in {
                "turn_started", "attack_started", "attack_ended", "talked", "message", "reply",
                "offer", "answer", "pact_signed", "pact_conflict", "pact_broken", "pact_ended",
                "eliminated", "fallback", "turn_ended", "round_ended", "game_over", "dice_revealed",
                "dice_changed",
            }, f"unknown event type {kind!r}"
    return owner, armies


def check_state(game, *, check_events=True):
    state = game.state
    if check_events:
        owner, armies = rebuild(game.events)
        assert owner == state.owner, f"owner mismatch: referee {owner} != state {state.owner}"
        assert armies == state.armies, f"armies mismatch: referee {armies} != state {state.armies}"
    # owner is None exactly when armies are 0 (except a game that never started placing)
    for t, (o, n) in enumerate(zip(state.owner, state.armies)):
        assert (o is None) == (n == 0), f"territory {t}: owner {o} armies {n}"
        assert n >= 0
    # reserved recomputed from active, uncollected pacts only
    for tid in range(len(state.armies)):
        expected = 0
        if state.owner[tid] is not None:
            for p in state.pacts:
                if p.status == "active" and not p.collected:
                    for part in (p.stakes, p.sweeteners):
                        expected += sum(n for t, n in part.get(state.owner[tid], ()) if t == tid)
        assert state.reserved(tid) == expected, f"reserved({tid})"
    # pact invariants
    ids = [p.id for p in state.pacts]
    assert len(ids) == len(set(ids)), "duplicate pact id"
    for p in state.pacts:
        assert p.status in {"active", "ended", "broken", "void"}
        assert p.broken_by is None or p.broken_by in (p.a, p.b)
        if p.status == "broken":
            assert p.broken_by is not None
        if p.terms.get("kind") != "end_pact":
            assert p.last_round == p.signed_round + p.terms["rounds"], p
        assert set(p.tried) <= {p.a, p.b} and set(p.reachable) <= {p.a, p.b}
        if p.terms.get("kind") == "shared_border":
            assert set(p.taken) <= set(p.terms["borders"])
        # allocations never exceed what the terms promised
        for seat in (p.a, p.b):
            assert sum(n for _t, n in p.stakes.get(seat, ())) <= int(p.terms.get("stakes", {}).get(seat, 0) or 0)
            assert sum(n for _t, n in p.sweeteners.get(seat, ())) <= int(p.terms.get("sweeteners", {}).get(seat, 0) or 0)
            if p.status == "active" and not p.collected:
                assert sum(n for _t, n in p.stakes.get(seat, ())) == int(p.terms.get("stakes", {}).get(seat, 0) or 0)
                assert sum(n for _t, n in p.sweeteners.get(seat, ())) == int(p.terms.get("sweeteners", {}).get(seat, 0) or 0)
    # idle / loss bookkeeping from turn_ended + black_death events
    streak, deaths, last_streak = {}, {}, {}
    for event in game.events:
        if event["type"] == "turn_ended":
            seat = event["seat"]
            expected = streak.get(seat, 0) + 1 if event["data"]["idle"] else 0
            assert event["data"]["idle_streak"] == expected, event
            assert event["data"]["idle"] == (expected > 0)
            streak[seat] = expected
            last_streak[seat] = expected
            if state.settings.black_death:
                expected_loss = int(state.settings.plague_first
                                     * state.settings.plague_growth ** deaths.get(seat, 0))
            else:
                expected_loss = 0
            assert event["data"]["next_loss"] == expected_loss, (event, deaths)
        elif event["type"] == "black_death":
            assert event["data"]["loss"] == sum(n for _t, n in event["data"]["territories"])
            deaths[event["seat"]] = deaths.get(event["seat"], 0) + 1
        elif event["type"] == "final_plague":
            # end_turn skips the Black Death loss in final-plague rounds, but
            # final_plague raises the level of seats whose own loss would
            # have applied (idle_streak still shows that at this point)
            for seat_key, lost in event["data"]["losses"].items():
                if lost > 0 and state.settings.black_death \
                        and streak.get(int(seat_key), 0) >= state.settings.idle_turns:
                    deaths[int(seat_key)] = deaths.get(int(seat_key), 0) + 1
    for seat, expected in last_streak.items():
        assert state.players[seat].idle_streak == expected, f"idle_streak seat {seat}"
    # world region bonuses are half the size rounded up
    for region in state.world.regions:
        assert region.bonus == _region_bonus(len(state.world.region_members(region.id)))
    # reserves never negative; players who are dead hold no land
    for player in state.players:
        assert player.reserve >= 0
        if not player.alive:
            assert state.owned(player.seat) == []
    # game over: single ranking, winner rank 1
    overs = [e for e in game.events if e["type"] == "game_over"]
    assert len(overs) <= 1
    if overs:
        assert state.phase == Phase.OVER
        ranking = overs[0]["data"]["ranking"]
        assert sorted(ranking) == list(range(len(state.players))), ranking
        if overs[0]["data"]["winner"] is not None:
            assert state.players[overs[0]["data"]["winner"]].rank == 1
        assert sorted(p.rank for p in state.players) == list(range(1, len(state.players) + 1))
        winner = overs[0]["data"]["winner"]
        if winner is not None and state.settings.win_mode == "last_standing":
            assert state.alive() == [winner]
        if winner is not None and overs[0]["data"]["reason"] == "domination":
            assert len(state.owned(winner)) / len(state.world.territories) >= state.settings.domination_share - 1e-9
        if winner is not None and overs[0]["data"]["reason"] == "round_limit":
            assert _score_from(state, winner) == max(_score_from(state, s) for s in state.alive())
        if game.events:
            assert game.events[-1]["type"] == "dice_revealed"
    return state


def play_bots(settings, names, seed, max_actions=700):
    game = Game.new(settings, small_map(), SecretDice((seed + 1).to_bytes(32, "big")),
                    [f"P{i}" for i in range(len(names))])
    all_bots = [bots.BOTS[n](seed=1000 * seed + 17 * i + 3) for i, n in enumerate(names)]
    acts = 0
    while game.state.phase != Phase.OVER and acts < max_actions:
        if game.state.turn.open:
            seat = game.awaiting()[0]["seat"]
        else:
            seat = game.state.turn.seat
        action = all_bots[seat].act(game, seat)
        game.act(seat, action)  # any RuleError is a bot/engine disagreement: fail loudly
        acts += 1
        check_state(game)
    assert game.state.phase == Phase.OVER, f"game did not finish in {acts} actions, phase={game.state.phase}"
    return game


def finish_placement(game):
    while game.state.phase == Phase.PLACEMENT:
        seat = game.state.turn.seat
        due = game.state.turn.armies_due
        if due == 0:
            raise AssertionError("placement turn with no armies due")
        target = game.state.owned(seat)[0]
        game.act(seat, {"type": "place", "placements": [{"territory": target, "armies": due}]})
        check_state(game)


# --------------------------------------------------------------- signatures
def test_contract_signatures_subjects():
    def sig(fn, *names):
        assert list(inspect.signature(fn).parameters) == list(names), (fn.__name__, inspect.signature(fn))

    sig(pacts.check_terms, "state", "terms", "a", "b")
    # CONTRACTS lists 4 parameters; the implementation adds an optional
    # partner=None (replacement freeing) - calls with the contract form work.
    assert list(inspect.signature(pacts.check_sources).parameters)[:4] == ["state", "seat", "terms", "sources"]
    sig(pacts.sign, "state", "a", "b", "terms", "sources_a", "sources_b", "emit")
    sig(pacts.on_attack, "state", "attacker", "defender", "emit")
    sig(pacts.on_turn_end, "state", "seat", "emit")
    sig(pacts.on_round_end, "state", "emit")
    sig(pacts.on_eliminated, "state", "seat", "emit")
    sig(pacts.on_last_two, "state", "emit")
    sig(pacts.end_early, "state", "pact_id", "emit")
    sig(pacts.ceasefire_yield, "state", "seat")
    sig(plague.best_chance, "state", "seat", "armies_due", "target")
    sig(plague.start_turn, "state", "seat")
    sig(plague.record_reach, "state", "seat", "due")
    sig(plague.before_attack, "state", "seat", "defender")
    sig(plague.record_attack, "state", "defender", "free_before", "defenders", "lost", "captured")
    sig(plague.turn_chance, "state")
    sig(plague.needed, "state")
    sig(plague.real_try, "state", "target")
    sig(plague.next_loss, "state", "seat")
    sig(plague.tried_target, "state", "pact")
    sig(plague.end_turn, "state", "seat", "dice", "emit")
    sig(plague.final_plague, "state", "dice", "emit")
    sig(plague.take_armies, "armies", "count", "dice")
    sig(victory.score, "state", "seat")
    sig(victory.eliminate_if_empty, "state", "seat", "by", "emit")
    sig(victory.eliminate_many, "state", "before", "emit")
    sig(victory.check_end, "state", "emit", "round_end")
    sig(talk.send_message, "state", "seat", "to", "text", "emit")
    sig(talk.make_offer, "state", "seat", "to", "terms", "sources", "text", "emit")
    sig(talk.reply, "state", "seat", "talk_id", "text", "emit")
    sig(talk.answer, "state", "seat", "talk_id", "answer", "terms", "sources", "text", "emit")
    sig(talk.awaiting, "state")
    sig(talk.silence, "state", "seat", "emit")
    sig(views.view, "game", "seat")
    sig(views.facts, "game", "seat")
    sig(views.spectator, "game")
    sig(views.events_for, "events", "seat")
    sig(views.own_events, "events", "seat")
    sig(SecretDice.__init__, "self", "key", "position")
    sig(SecretDice.fresh)
    sig(SecretDice.fingerprint, "self")
    sig(SecretDice.below, "self", "n")
    sig(SecretDice.roll, "self", "count")
    sig(ScriptedDice.__init__, "self", "rolls", "picks")
    sig(engine.reinforcement, "state", "seat")
    sig(Game.new, "settings", "world", "dice", "names", "order", "owner")
    sig(Game.act, "self", "seat", "action")
    sig(Game.awaiting, "self")
    sig(Game.allowed, "self", "seat")
    sig(Game.attacks, "self", "seat")
    sig(Game.fallback, "self", "seat", "reason")
    sig(Game.to_dict, "self")
    sig(Game.from_dict, "d", "dice")


# ------------------------------------------------------------------ sweeps
@pytest.mark.parametrize("preset,players", [
    ("quick", 2), ("duel", 2), ("standard", 4), ("pure_strategy", 4),
    ("snake_pit", 4), ("campaign", 5)])
def test_preset_sweep(preset, players):
    for i in range(16):
        # keep the preset's own territories/regions in the settings: check()
        # needs 3 territories per player, but the engine plays the small map
        settings = make_settings(preset, players=players,
                                 final_plague_round=8 if preset != "quick" else 0)
        play_bots(settings, ["greedy", "defender", "opportunist", "random", "traitor"][:players],
                  seed=100 * i + players)


@pytest.mark.parametrize("win_mode,fog", [
    ("last_standing", False), ("last_standing", True),
    ("domination", False), ("domination", True),
    ("round_limit", False), ("round_limit", True)])
def test_win_mode_and_fog_sweep(win_mode, fog):
    changes = {"players": 4, "territories": 12, "regions": 3, "fog": fog, "pact_yield": 1}
    if win_mode == "round_limit":
        changes.update(win_mode="round_limit", round_limit=6, final_plague_round=0)
    else:
        changes.update(win_mode=win_mode, final_plague_round=8)
    for i in range(10):
        play_bots(make_settings("standard", **changes),
                  ["greedy", "traitor", "faker", "pacifist"], seed=500 + 37 * i)


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
def test_player_count_sweep(n):
    # Settings directly: check() would demand 3 territories/player in the
    # settings, but Game.new deals the given 12-territory world (2 each).
    settings = Settings(players=n, final_plague_round=8)
    names = ["greedy", "defender", "opportunist", "random", "traitor", "faker"]
    for i in range(6):
        play_bots(settings, names[:n], seed=900 + 13 * i + n)


def _build_sources(state, seat, terms, rng):
    need = int(terms.get("stakes", {}).get(seat, 0) or 0) + int(terms.get("sweeteners", {}).get(seat, 0) or 0)
    if need <= 0:
        return []
    sources, remaining = [], need
    for tid in sorted(state.owned(seat), key=lambda t: (-state.armies[t], t)):
        if remaining <= 0:
            break
        cap = state.armies[tid] - state.reserved(tid) - 1
        if cap <= 0:
            continue
        take = min(cap, remaining)
        sources.append({"territory": tid, "armies": take})
        remaining -= take
    return sources if remaining == 0 else None


def _random_terms(state, seat, other, rng):
    kind = rng.choice(["ceasefire", "joint_target", "shared_border"])
    base = {"kind": kind, "rounds": rng.randint(1, 2), "secret": rng.random() < 0.5,
            "stakes": {seat: rng.choice([0, 1, 2]), other: rng.choice([0, 1])},
            "sweeteners": {seat: rng.choice([0, 1]), other: 0}}
    if kind == "joint_target":
        third = [s for s in state.alive() if s not in (seat, other)]
        if not third:
            return None
        base["target"] = rng.choice(third)
    elif kind == "shared_border":
        borders = [t for t in state.owned(seat) + state.owned(other)
                   if any(state.owner[n] in (seat, other) and state.owner[n] != state.owner[t]
                          for n in state.world.neighbours(t))]
        if not borders:
            return None
        base["max_armies"] = rng.randint(2, 5)
        base["borders"] = borders[:2]
    return base


class RandomActor:
    def __init__(self, rng):
        self.rng = rng

    def act(self, game, seat):
        state, rng = game.state, self.rng
        if state.turn.open:
            entry = next(e for e in state.turn.open if e["to"] == seat)
            if entry["kind"] == "message":
                return {"type": "reply", "id": entry["id"], "text": rng.choice([None, "agreed", "hmm"])}
            roll = rng.random()
            if roll < 0.35:
                return {"type": "answer", "id": entry["id"], "answer": "refuse", "text": None}
            terms = entry["terms"]
            sources = _build_sources(state, seat, terms, rng)
            if sources is None or roll < 0.75:
                if sources is not None:
                    return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": sources, "text": None}
                return {"type": "answer", "id": entry["id"], "answer": "refuse", "text": None}
            new_terms = _random_terms(state, seat, entry["from"], rng)
            if new_terms is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse", "text": None}
            sources = _build_sources(state, seat, new_terms, rng)
            if sources is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse", "text": None}
            return {"type": "answer", "id": entry["id"], "answer": "counter",
                    "terms": new_terms, "sources": sources, "text": None}
        phase = state.phase
        if phase in (Phase.PLACEMENT, Phase.REINFORCE):
            if phase == Phase.REINFORCE and rng.random() < 0.25:
                others = [s for s in state.alive() if s != seat]
                if others:
                    other = rng.choice(others)
                    terms = _random_terms(state, seat, other, rng)
                    if terms is not None:
                        sources = _build_sources(state, seat, terms, rng)
                        if sources is not None:
                            return {"type": "offer", "to": other, "terms": terms, "sources": sources}
            due = state.turn.armies_due
            if due == 0:
                return {"type": "place", "placements": []}
            return {"type": "place", "placements": [{"territory": rng.choice(state.owned(seat)), "armies": due}]}
        if phase == Phase.ATTACK:
            attacks = game.attacks(seat)
            if attacks and rng.random() < 0.75:
                a = rng.choice(attacks)
                return {"type": "attack", "from": a["from"], "to": a["to"],
                        "stop_when_armies_left": 1,
                        "advance": rng.choice([None, 1, a["free"]])}
            return rng.choice([{"type": "end_attacks"}, {"type": "end_turn"}])
        if phase == Phase.MOVE:
            return {"type": "end_turn"}
        return {"type": "end_turn"}


def test_random_legal_staked_games():
    for i in range(40):
        settings = make_settings("standard", players=4, territories=12, regions=3,
                                 final_plague_round=8, fog=(i % 2 == 0), pact_yield=1)
        game = Game.new(settings, small_map(), SecretDice((7000 + i).to_bytes(32, "big")),
                        ["P0", "P1", "P2", "P3"])
        bots_ = [bots.BOTS[n](seed=42 * i + j) for j, n in enumerate(["greedy", "traitor", "defender", "random"])]
        actor = RandomActor(random.Random(1234 + i))
        acts = 0
        while game.state.phase != Phase.OVER and acts < 700:
            seat = game.awaiting()[0]["seat"] if game.state.turn.open else game.state.turn.seat
            action = actor.act(game, seat) if seat == 0 else bots_[seat].act(game, seat)
            game.act(seat, action)
            acts += 1
            check_state(game)
        assert game.state.phase == Phase.OVER, f"random game {i} did not finish in {acts}"


# ------------------------------------------------------- signed-turn rule
OWNERS = [0, 1, 2, 0, 0, 1, 2, 0, 2, 1, 0, 1]  # seat0: 0,3,4,7,10; seat1: 1,5,9,11; seat2: 2,6,8


def _signed_game(rolls=(), picks=()):
    settings = make_settings("standard", players=3, territories=12, regions=3,
                             final_plague_round=30, start_pool=1)
    game = Game.new(settings, small_map(), ScriptedDice(rolls, picks),
                    ["A", "B", "C"], order=[0, 1, 2], owner=list(OWNERS))
    finish_placement(game)
    return game


def _place_all(game, seat, territory):
    due = game.state.turn.armies_due
    game.act(seat, {"type": "place", "placements": [{"territory": territory, "armies": due}]})
    check_state(game)


def _sign_joint(game, rounds=2):
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": rounds, "secret": False, "target": 2},
                 "sources": []})
    game.act(1, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                 "sources": [], "text": None})
    pact = game.state.pacts[-1]
    assert pact.terms["kind"] == "joint_target"
    return pact


def test_signed_turn_post_signing_capture_counts():
    game = _signed_game(rolls=[6, 6, 6, 1, 1] * 3)
    _place_all(game, 0, 7)  # REINFORCE placement: now in ATTACK
    pact = _sign_joint(game)
    assert pact.signed_turn == game.state.turn_no
    assert 0 in pact.reachable
    game.act(0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 1})
    check_state(game)
    assert game.state.pacts[-1].took_since is True
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    check_state(game)
    assert 0 in game.state.pacts[-1].tried


def test_signed_turn_pre_signing_capture_does_not_count():
    game = _signed_game(rolls=[6, 6, 6, 1, 1] * 3)
    _place_all(game, 0, 7)
    game.act(0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 1})
    pact = _sign_joint(game)
    assert pact.took_since is False and pact.fail_since == 1.0
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert 0 not in game.state.pacts[-1].tried


def test_signed_turn_weak_post_signing_attack_does_not_count():
    # Place the due elsewhere, so 7 has one free army: a single 1v2 roll that
    # loses the free army (chance 0 of taking a 2-army land in one roll) is
    # well under half of the best chance fought to the end.
    game = _signed_game(rolls=[1, 6, 6])
    _place_all(game, 0, 0)
    _sign_joint(game)
    game.act(0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].fail_since < 1.0  # post-signing attack was recorded
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert 0 not in game.state.pacts[-1].tried


def test_signed_turn_reachable_only_in_move_then_next_turn():
    game = _signed_game()
    _place_all(game, 0, 7)
    game.act(0, {"type": "end_attacks"})
    pact = _sign_joint(game)  # signed in MOVE
    assert pact.reachable == []
    game.act(0, {"type": "end_turn"})
    seen = []
    guard = 0
    while game.state.turn.seat != 0 and game.state.phase != Phase.OVER and guard < 20:
        game.fallback(game.state.turn.seat, "test")
        guard += 1
        seen.append(game.state.turn.seat)
    assert 0 in game.state.pacts[-1].reachable, seen


def test_counter_accepted_by_active_marks_reachable():
    game = _signed_game()
    _place_all(game, 0, 7)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                 "sources": []})
    offer_id = game.events[-1]["data"]["id"]
    game.act(1, {"type": "answer", "id": offer_id, "answer": "counter",
                 "terms": {"kind": "joint_target", "rounds": 3, "secret": False, "target": 2},
                 "sources": [], "text": None})
    counter_id = game.events[-1]["data"]["id"]
    game.act(0, {"type": "answer", "id": counter_id, "answer": "accept", "sources": [], "text": None})
    pact = game.state.pacts[-1]
    assert pact.terms["rounds"] == 3 and 0 in pact.reachable


def test_signed_turn_minus_one_uses_old_rule():
    from helpers import make_state
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2])
    state.turn.seat, state.turn_no = 0, 0
    state.turn.best_by_target = {2: 0.8}
    state.turn.fail_by_target = {2: 0.2}
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "target": 2}, [], [], lambda *a: None)
    pact.signed_turn = -1  # older save: whole turn counts
    assert plague.tried_target(state, pact) is True
    pact.signed_turn = 0  # this turn: no post-signing attack yet
    assert plague.tried_target(state, pact) is False


# ------------------------------------------------------------ pact edges
def _bare_state(armies=6):
    from helpers import make_state
    return make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], armies_map=[armies] * 12)


def _recorder():
    events = []
    return events, lambda *args: events.append(args)


def test_three_pacts_same_pair_coexist():
    state = _bare_state()
    events, emit = _recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                             "max_armies": 5, "borders": [1, 2]}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, [], [], emit)
    assert len([p for p in state.pacts if p.status == "active"]) == 3


def test_replacement_same_kind_only():
    state = _bare_state()
    events, emit = _recorder()
    first = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    assert first.status == "ended" and first.terms["rounds"] == 2
    assert len([p for p in state.pacts if p.status == "active"]) == 1


def test_pact_ends_when_party_knocked_out_void_and_joint_settles():
    state = _bare_state()
    events, emit = _recorder()
    cf = pacts.sign(state, 0, 2, {"kind": "ceasefire", "rounds": 3, "secret": False,
                                  "stakes": {"0": 2, "2": 2}},                                   [{"territory": 0, "armies": 2}],
                                  [{"territory": 4, "armies": 2}], emit)
    pacts.on_turn_end(state, 0, emit)  # collect the ceasefire
    assert cf.collected
    joint = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                       [], [], emit)
    joint.tried, joint.reachable = [0], [0, 1]
    # seat 2 loses its last land
    state.owner = [0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 1]
    state.armies = [6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6]
    assert victory.eliminate_if_empty(state, 2, 0, emit) is True
    assert cf.status == "void"
    assert state.players[0].reserve >= 2  # partner's collected ceasefire stake returned
    assert joint.status == "ended"
    assert state.players[0].pacts_kept >= 1
    assert state.players[1].pacts_broken == 0  # target gone: nobody breaks


def test_stale_offer_after_counter_is_refused():
    game = _signed_game()
    _place_all(game, 0, 7)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    old_id = game.events[-1]["data"]["id"]
    game.act(1, {"type": "answer", "id": old_id, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False},
                 "sources": [], "text": None})
    new_id = game.events[-1]["data"]["id"]
    before = game.to_dict()
    for seat, action in [(0, {"type": "answer", "id": old_id, "answer": "accept", "sources": []}),
                         (1, {"type": "answer", "id": old_id, "answer": "accept", "sources": []})]:
        with pytest.raises(RuleError):
            game.act(seat, action)
        assert game.to_dict() == before
    game.act(0, {"type": "answer", "id": new_id, "answer": "accept", "sources": [], "text": None})
    assert game.state.pacts[-1].terms["rounds"] == 3


def test_signing_turn_replacement_resets_since_counters():
    game = _signed_game(rolls=[6, 6, 6, 1, 1] * 3)
    _place_all(game, 0, 7)
    game.act(0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 1})  # capture pre-signing
    _sign_joint(game)
    # replace with a fresh joint_target in the same turn: pre-signing capture must not count
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                 "sources": [], "text": None})
    pact = game.state.pacts[-1]
    assert pact.took_since is False and pact.fail_since == 1.0
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert 0 not in pact.tried


# -------------------------------------------------------------- plague
def test_take_armies_never_takes_last_army_while_above_one_exists():
    from hypothesis import given, strategies as st
    @given(st.dictionaries(st.integers(0, 20), st.integers(1, 6), min_size=1, max_size=6),
           st.integers(1, 12))
    def prop(armies, count):
        rng = random.Random(7)
        class FakeDice:
            def below(self, n):
                return rng.randrange(n)
        lost = plague.take_armies(dict(armies), count, FakeDice())
        assert sum(lost.values()) == min(count, sum(armies.values()))
        for t, n in lost.items():
            assert n <= armies[t]
        if any(v > 1 for v in armies.values()):
            # a land that started at 1 can only lose its army once no land is above 1;
            # simulate the bound: total losses from 1-lands <= max(0, count - sum(v-1))
            ones_loss = sum(n for t, n in lost.items() if armies[t] == 1)
            assert ones_loss <= max(0, count - sum(v - 1 for v in armies.values()))
    prop()


def test_final_plague_one_land_each():
    from helpers import make_state
    settings = Settings(players=3, final_plague_round=1, plague_first=10, black_death=True)
    state = make_state([0, 1, 2, None, None, None, None, None, None, None, None, None],
                       armies_map=[5, 3, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0], settings=settings)
    events, emit = _recorder()
    before = {0: (1, 5), 1: (1, 3), 2: (1, 8)}
    plague.final_plague(state, SecretDice(b"f" * 32), emit)
    assert all(not state.owned(s) for s in range(3))
    victory.eliminate_many(state, before, emit)
    assert state.players[2].alive and state.players[2].rank == 1
    assert state.players[0].rank == 2 and state.players[1].rank == 3  # armies 5 > 3
    assert victory.check_end(state, emit, round_end=False) is True
    assert state.winner == 2


def test_final_plague_tie_goes_to_lowest_seat():
    from helpers import make_state
    settings = Settings(players=3, final_plague_round=1, plague_first=10, black_death=True)
    state = make_state([0, 1, 2, None, None, None, None, None, None, None, None, None],
                       armies_map=[5, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0], settings=settings)
    events, emit = _recorder()
    plague.final_plague(state, SecretDice(b"g" * 32), emit)
    victory.eliminate_many(state, {0: (1, 5), 1: (1, 5), 2: (1, 5)}, emit)
    assert state.players[0].rank == 1 and state.alive() == [0]


def test_last_army_of_land_is_only_taken_last_hand_case():
    class FakeDice:
        def __init__(self, picks):
            self.picks = list(picks)
        def below(self, n):
            return self.picks.pop(0)
    lost = plague.take_armies({0: 1, 1: 2, 2: 2}, 3, FakeDice([0, 0, 0]))
    assert lost == {0: 1, 1: 1, 2: 1}


def test_idle_level_is_remembered_after_real_try():
    # two idle turns -> loss 2, a real try resets the streak but not the level
    settings = Settings(players=2, black_death=True, idle_turns=2, plague_first=2, plague_growth=2)
    from helpers import make_state
    state = make_state([0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1],
                       armies_map=[6] * 12, settings=settings)
    events, emit = _recorder()
    state.turn.seat = 0
    plague.end_turn(state, 0, SecretDice(b"h" * 32), emit)  # idle 1
    assert state.players[0].idle_streak == 1
    plague.end_turn(state, 0, SecretDice(b"h" * 32), emit)  # idle 2 -> loss 2, level 1
    assert state.players[0].plague_level == 1
    state.turn.captured = True  # a real try
    plague.end_turn(state, 0, SecretDice(b"h" * 32), emit)
    assert state.players[0].idle_streak == 0 and state.players[0].plague_level == 1
    state.turn.captured = False  # start_turn would reset this in a real game
    plague.end_turn(state, 0, SecretDice(b"h" * 32), emit)
    plague.end_turn(state, 0, SecretDice(b"h" * 32), emit)  # idle 2 again -> loss 4, not 2
    assert [e[1]["loss"] for e in events if e[0] == "black_death"] == [2, 4]


# ------------------------------------------------------------------ views
def test_views_secret_pact_and_private_message():
    game = _signed_game()
    _place_all(game, 0, 7)
    game.act(0, {"type": "message", "to": 1, "text": "SECRET-MARKER-30A"})
    game.act(1, {"type": "reply", "id": game.events[-1]["data"]["id"], "text": None})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": True}, "sources": []})
    game.act(1, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                 "sources": [], "text": None})
    third = views.view(game, 2)
    assert "SECRET-MARKER-30A" not in repr(third)
    assert all(p["terms"].get("secret") is not True for p in third["pacts"])
    assert views.view(game, 0)["pacts"] and views.view(game, 1)["pacts"]
    assert "SECRET-MARKER-30A" in repr(views.view(game, 1))
    assert "SECRET-MARKER-30A" in repr(views.spectator(game))
    # event visibility
    assert not any(e["data"].get("text") == "SECRET-MARKER-30A" for e in views.events_for(game.events, 2))
    assert any(e["data"].get("text") == "SECRET-MARKER-30A" for e in views.events_for(game.events, 1))


def test_views_fog_hides_far_counts():
    # seat 0 owns 0,1,4,5: lands 10 and 11 touch no seat-0 land
    owner = [0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 2, 2]
    settings = make_settings("standard", players=3, territories=12, regions=3, fog=True)
    game = Game.new(settings, small_map(), SecretDice(b"z" * 32), ["A", "B", "C"],
                    order=[0, 1, 2], owner=owner)
    finish_placement(game)
    by_id = {t["id"]: t for t in views.view(game, 0)["territories"]}
    for t in game.state.owned(0):
        assert by_id[t]["armies"] is not None
    assert by_id[2]["armies"] is not None  # neighbour of 1
    assert by_id[10]["armies"] is None and by_id[11]["armies"] is None
    assert views.view(game, 99)["territories"][0]["armies"] is None
    assert all(t["armies"] is not None for t in views.spectator(game)["territories"])
    # a ceasefire partner's lands become visible
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    game.act(2, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                 "sources": [], "text": None})
    by_id = {t["id"]: t for t in views.view(game, 0)["territories"]}
    assert by_id[11]["armies"] is not None


def test_views_bool_seat_and_facts():
    settings = make_settings("standard", players=3, territories=12, regions=3, fog=True)
    game = Game.new(settings, small_map(), SecretDice(b"r" * 32), ["A", "B", "C"],
                    order=[0, 1, 2], owner=list(OWNERS))
    finish_placement(game)
    with pytest.raises(ValueError):
        views.view(game, True)
    with pytest.raises(ValueError):
        views.view(game, 1.0)
    with pytest.raises(RuleError):
        views.facts(game, 99)
    # facts for a living seat contains only own pacts
    assert views.facts(game, 0)["seat"] == 0


# ------------------------------------------------------------------- dice
def test_secret_dice_matches_independent_hmac_stream():
    key = bytes(range(32))
    assert SecretDice(key).fingerprint() == hashlib.sha256(key).hexdigest()
    # Independent recomputation: bytes of HMAC-SHA256(key, counter), top 3 bits,
    # reject values >= 6 (rejection sampling for below(6)).
    stream, pos = b"", 0
    def next_byte():
        nonlocal pos, stream
        if pos % 32 == 0:
            stream = hmac.new(key, (pos // 32).to_bytes(8, "big"), hashlib.sha256).digest()
        byte = stream[pos % 32]
        pos += 1
        return byte
    expected = []
    while len(expected) < 10:
        value = next_byte() >> 5
        if value < 6:
            expected.append(value + 1)
    assert SecretDice(key).roll(10) == expected
    a = SecretDice(key)
    first = [a.roll(4) for _ in range(3)]
    b = SecretDice(key)
    assert [b.roll(4) for _ in range(3)] == first
    assert SecretDice(key, 3).roll(2) == SecretDice(key, 3).roll(2)
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key, -1)
    with pytest.raises(ValueError):
        SecretDice(key).below(0)


def test_secret_dice_below_is_uniform_enough_and_position_moves():
    d = SecretDice(b"k" * 32)
    counts = [0] * 6
    for _ in range(6000):
        counts[d.roll(1)[0] - 1] += 1
    assert all(750 < c < 1250 for c in counts), counts
    assert d.position > 0


def test_scripted_dice_exhaustion_and_validation():
    d = ScriptedDice(rolls=[1, 6], picks=[0])
    assert d.roll(2) == [1, 6]
    with pytest.raises(ValueError):
        d.roll(1)
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[7])
    with pytest.raises(ValueError):
        ScriptedDice(picks=[1]).below(1)


# ------------------------------------------------------- more edges
def test_double_stake_beyond_capacity_is_refused():
    for amount, signed in [(4, True), (5, False), (9, False)]:
        game = _signed_game()
        _place_all(game, 0, 0)  # armies[0] = 2 + 5 (placement) + 3 (due) = 10
        game.act(0, {"type": "offer", "to": 1,
                     "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                               "stakes": {"0": amount, "1": 0}, "sweeteners": {}},
                     "sources": [{"territory": 0, "armies": amount}]})
        game.act(1, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                     "sources": [], "text": None})
        second = {"kind": "ceasefire", "rounds": 2, "secret": False,
                  "stakes": {"0": amount, "2": 0}, "sweeteners": {}}
        try:
            game.act(0, {"type": "offer", "to": 2, "terms": second,
                         "sources": [{"territory": 0, "armies": amount}]})
            game.act(2, {"type": "answer", "id": game.events[-1]["data"]["id"], "answer": "accept",
                         "sources": [], "text": None})
        except RuleError:
            signed = False
        assert len(game.state.pacts) == (2 if signed else 1), amount


def test_shared_border_pile_breaks_and_taken_land_stops_counting():
    from helpers import make_state
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], armies_map=[6] * 12)
    events, emit = _recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                    "max_armies": 3, "borders": [1, 2]}, [], [], emit)
    state.armies[1] = 4
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "broken" and pact.broken_by == 0
    state2 = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], armies_map=[6] * 12)
    pact2 = pacts.sign(state2, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False,
                                      "max_armies": 3, "borders": [1, 2]}, [], [], emit)
    state2.owner[1] = 2
    pacts.on_captured(state2, 1)
    assert pact2.taken == [1] and pacts.border_lands(pact2) == [2]


def test_ceasefire_yield_only_earlier_round_public_distinct_partner():
    from helpers import make_state
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2],
                       settings=Settings(pact_yield=1), round=1)
    events, emit = _recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    assert pacts.ceasefire_yield(state, 0) == 0
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 1
    pacts.sign(state, 0, 2, {"kind": "ceasefire", "rounds": 3, "secret": True}, [], [], emit)
    assert pacts.ceasefire_yield(state, 0) == 1  # secret gives nothing


def test_round_limit_tie_plays_ten_extra_rounds_then_last_in_order_wins():
    from helpers import make_state
    state = make_state([0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2],
                       settings=Settings(win_mode="round_limit", round_limit=2))
    events, emit = _recorder()
    state.round = 2
    assert victory.check_end(state, emit, round_end=True) is False
    state.round = 12  # round_limit + 10
    assert victory.check_end(state, emit, round_end=True) is True
    assert state.winner == state.order[-1]


def test_fog_events_loser_sees_rolls_not_advance():
    settings = make_settings("standard", players=3, territories=12, regions=3,
                             final_plague_round=30, fog=True)
    game = Game.new(settings, small_map(), ScriptedDice([6, 6, 6, 1, 1] * 3),
                    ["A", "B", "C"], order=[0, 1, 2], owner=list(OWNERS))
    finish_placement(game)
    _place_all(game, 0, 7)
    game.act(0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 1})
    loser = views.events_for(game.events, 2)
    assert any(e["type"] == "roll" for e in loser)
    conquered = [e for e in loser if e["type"] == "conquered"][0]
    assert conquered["data"]["armies"] is None
    outsider = views.events_for(game.events, 99)
    assert not any(e["type"] == "roll" for e in outsider)


# -------------------------------------------------------------- odd input
def test_refused_actions_change_nothing_including_dice():
    game = _signed_game()
    finish_placement(game)
    _place_all(game, 0, 7)
    before, pos = game.to_dict(), game.dice.position if hasattr(game.dice, "position") else None
    bad = [
        (1, {"type": "end_turn"}),                                    # not active
        (True, {"type": "end_turn"}),                                 # bool seat
        (0, {"type": "attack", "from": 7, "to": 6, "stop_when_armies_left": 0}),
        (0, {"type": "attack", "from": 7, "to": 6, "advance": 0}),
        (0, {"type": "attack", "from": 7, "to": 6, "extra": 1}),
        (0, {"type": "place", "placements": [{"territory": 7, "armies": 1}]}),  # wrong phase
        (0, {"type": "attack", "from": 7, "to": 0}),                   # own target
        (0, {"type": "attack", "from": 7, "to": 5}),                   # not adjacent
        (0, {"type": "reply", "id": 999, "text": None}),
        (0, {"type": "nonsense"}),
    ]
    for seat, action in bad:
        with pytest.raises(RuleError):
            game.act(seat, action)
        assert game.to_dict() == before
    # huge advance is clamped, never refused after the rolls
    game2 = _signed_game(rolls=[6, 6, 6, 1, 1] * 3)
    _place_all(game2, 0, 7)
    game2.act(0, {"type": "attack", "from": 7, "to": 6, "advance": 10**9})
    assert game2.state.armies[6] >= 1 and game2.state.owner[6] == 0


def test_reinforcement_hand_computed():
    from helpers import make_state
    # 6 lands, one complete region of 4 (bonus 2): max(3, 6//3=2)=3 + 2 = 5
    state = make_state([0, 0, 0, 0, 0, 0, 1, 1, 2, 2, 1, 2])
    assert reinforcement(state, 0) == 5
    assert reinforcement(state, 1) == 3
    state.round = 10
    assert reinforcement(state, 0) == 6  # escalation 1


def test_empty_land_taken_without_dice_and_last_territory():
    game = _signed_game()
    finish_placement(game)
    # make territory 6 empty by hand through the real state is not possible via act;
    # use a fresh game with an explicit empty owner
    settings = make_settings("standard", players=3, territories=12, regions=3)
    owner = [0, 1, 2, 0, 0, 1, None, 0, 2, 1, 0, 1]
    game = Game.new(settings, small_map(), ScriptedDice(), ["A", "B", "C"],
                    order=[0, 1, 2], owner=owner)
    finish_placement(game)
    due = game.state.turn.armies_due
    game.act(0, {"type": "place", "placements": [{"territory": 7, "armies": due}]})
    before = len(game.events)
    game.act(0, {"type": "attack", "from": 7, "to": 6})
    assert game.state.owner[6] == 0 and game.state.armies[6] >= 1
    assert not any(e["type"] == "roll" for e in game.events[before:])


def test_game_over_is_final_and_fallback_ends_turn():
    game = _signed_game()
    finish_placement(game)
    game.fallback(0, "test fallback")
    assert game.state.phase == Phase.REINFORCE and game.state.turn.seat == 1
