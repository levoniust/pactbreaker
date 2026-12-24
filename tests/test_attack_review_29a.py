"""Attack round 29, part A: rules subjects (engine/combat, pacts, plague,
victory, talk, views, dice; there is no separate combat.py).

Independent referee written from docs/PLAN.md section 2 and
docs/CONTRACTS.md, without importing pactbreaker.simulate. It rebuilds
owners and army counts from the event stream only and compares them with
the state after every action, over presets, win modes, fog on and off,
secret and public pacts and stakes. The new signing-turn rules are probed
by hand: only attacks after the signing count as a try, and the target
counts as within reach in the signing turn while attacks are possible.
Only the findings of docs/ATTACK-REVIEW-28A.md / 28B.md were read.
No src/ file is changed: proven mistakes would be strict xfail tests.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import random

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from pactbreaker import bots, dice, pacts, plague, settings as settings_mod, talk, victory, views
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


def _key(seed: int) -> bytes:
    return hashlib.sha256(f"attack-29-{seed}".encode()).digest()


def _new(settings, seed, world=None):
    return Game.new(settings, world or small_map(), SecretDice(_key(seed)),
                    [f"P{i}" for i in range(settings.players)],
                    order=None, owner=None)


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
        game.act(seat, {"type": "end_turn"})
    elif game.state.phase == Phase.MOVE:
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
    return sum(n for p in state.pacts
               if p.status == "active" and not p.collected and seat in (p.a, p.b)
               for part in (p.stakes, p.sweeteners)
               for t, n in part.get(seat, ()) if t == tid)


def _promised(terms, key, seat):
    part = terms.get(key) if isinstance(terms, dict) else None
    if not isinstance(part, dict):
        return 0
    return part.get(seat, part.get(str(seat), 0))


class Referee:
    """Rebuilds owners/armies from events only; checks state after every act."""

    def __init__(self, game):
        self.game = game
        self.seen = 0
        self.owner = None
        self.armies = None
        self.game_over_seen = False
        self.dice_revealed_seen = False
        self.process(game.events)

    def process(self, events, levels_before=None):
        self._levels_before = (levels_before if levels_before is not None
                               else {p.seat: p.plague_level for p in self.game.state.players})
        self._batch_black_death = set()
        for event in events[self.seen:]:
            self._event(event)
            self.seen += 1
        self._state()

    def _event(self, e):
        assert e["no"] == self.seen + 1, f"event numbers: {e['no']} after {self.seen}"
        assert not self.dice_revealed_seen, "event after dice_revealed"
        d, kind = e["data"], e["type"]
        if kind == "game_started":
            self.owner, self.armies = list(d["owner"]), list(d["armies"])
            if hasattr(self.game.dice, "key"):
                assert d["fingerprint"] == hashlib.sha256(self.game.dice.key).hexdigest()
            assert sorted(d["order"]) == list(range(len(self.game.state.players)))
        elif kind == "placed":
            for p in d["placements"]:
                assert self.owner[p["territory"]] == e["seat"], f"placed on foreign land {e}"
                assert p["armies"] >= 1
                self.armies[p["territory"]] += p["armies"]
        elif kind == "roll":
            a, df = d["attack"], d["defend"]
            assert a == sorted(a, reverse=True) and df == sorted(df, reverse=True), "dice not sorted"
            assert 1 <= len(a) <= 3 and 1 <= len(df) <= 2
            al = dl = 0
            for x, y in zip(a, df):
                if x > y:
                    dl += 1
                else:
                    al += 1
            assert (al, dl) == (d["attack_loss"], d["defend_loss"]), f"losses do not follow dice {e}"
            self.armies[d["from"]] -= al
            self.armies[d["to"]] -= dl
            assert self.armies[d["from"]] >= 0 and self.armies[d["to"]] >= 0
        elif kind == "conquered":
            assert self.armies[d["to"]] == 0, f"conquest with defenders left {e}"
            assert self.owner[d["to"]] == d["previous_owner"], f"previous_owner {e}"
            assert d["armies"] >= 1 and d["armies"] <= self.armies[d["from"]]
            self.owner[d["to"]] = e["seat"]
            self.armies[d["from"]] -= d["armies"]
            self.armies[d["to"]] = d["armies"]
        elif kind == "moved":
            assert self.owner[d["from"]] == e["seat"] and self.owner[d["to"]] == e["seat"]
            assert 1 <= d["armies"] <= self.armies[d["from"]]
            self.armies[d["from"]] -= d["armies"]
            self.armies[d["to"]] += d["armies"]
        elif kind == "armies_left":
            for t, n in d["territories"]:
                assert self.owner[t] == d["seat"], f"armies_left from foreign land {e}"
                assert n >= 1 and self.armies[t] >= n, f"armies_left more than held {e}"
                self.armies[t] -= n
        elif kind in ("black_death", "final_plague"):
            if kind == "black_death":
                self._batch_black_death.add(d["seat"])
                assert d["loss"] == sum(n for _t, n in d["territories"]), f"black_death loss {e}"
            owners_before = list(self.owner)
            for t, n in d["territories"]:
                assert n >= 1 and self.armies[t] >= n, f"plague loss more than held {e}"
                self.armies[t] -= n
            for t in d["emptied"]:
                assert self.armies[t] == 0, f"emptied land still holds armies {e}"
                self.owner[t] = None
            if kind == "final_plague":
                per = {}
                for t, n in d["territories"]:
                    per[owners_before[t]] = per.get(owners_before[t], 0) + n
                assert {int(k): v for k, v in d["losses"].items()} == {s: per.get(s, 0) for s in d["losses"]}, \
                    f"final_plague losses {e}"
        elif kind == "turn_ended":
            player = self.game.state.players[e["seat"]]
            assert d["idle_streak"] == player.idle_streak, f"turn_ended streak {e}"
            assert d["idle"] == (d["idle_streak"] > 0), f"turn_ended idle {e}"
            s = self.game.state.settings
            level = self._levels_before.get(e["seat"], 0) + (1 if e["seat"] in self._batch_black_death else 0)
            expected = (s.plague_first * s.plague_growth ** level
                        if s.black_death and s.plague_first > 0 else 0)
            assert d["next_loss"] == expected, f"turn_ended next_loss {e} expected {expected}"
        elif kind == "pact_broken":
            pact = next((p for p in self.game.state.pacts if p.id == d["pact_id"]), None)
            assert pact is not None, f"pact_broken unknown pact {e}"
            assert {d["by"], d["victim"]} == {pact.a, pact.b} and d["by"] != d["victim"]
            assert d["why"] in ("attack", "shared_border", "joint_target")
            assert d["terms"] == pact.terms
        elif kind == "pact_ended":
            pact = next((p for p in self.game.state.pacts if p.id == d["pact_id"]), None)
            assert pact is not None, f"pact_ended unknown pact {e}"
            assert d["reason"] in ("time", "agreed", "replaced", "last_two", "eliminated")
            assert set(d["kept"]) <= {pact.a, pact.b}
            if d["reason"] == "time" and pact.terms.get("kind") != "joint_target":
                assert set(d["kept"]) == {pact.a, pact.b}, f"time end kept {e}"
        elif kind == "eliminated":
            assert d["rank"] == self.game.state.players[d["seat"]].rank
            assert self.game.state.players[d["seat"]].alive is False
            if d["by"] is not None:
                assert d["by"] != d["seat"]
        elif kind == "game_over":
            assert not self.game_over_seen, "second game_over"
            self.game_over_seen = True
            assert sorted(d["ranking"]) == list(range(len(self.game.state.players)))
            assert [p.rank for p in self.game.state.players] == \
                [d["ranking"].index(p.seat) + 1 for p in self.game.state.players]
            if d["winner"] is not None:
                assert self.game.state.players[d["winner"]].rank == 1
                for other in self.game.state.players:
                    if other.alive and other.seat != d["winner"]:
                        assert _score_ref(self.game.state, d["winner"]) >= _score_ref(self.game.state, other.seat)
        elif kind == "dice_revealed":
            assert self.game_over_seen, "dice_revealed before game_over"
            self.dice_revealed_seen = True
            if hasattr(self.game.dice, "key"):
                assert d["key"] == self.game.dice.key.hex()
        elif kind in ("turn_started", "attack_started", "attack_ended", "talked", "message", "reply",
                      "offer", "answer", "pact_signed", "pact_conflict", "fallback", "round_ended"):
            pass
        else:
            raise AssertionError(f"unknown event type {kind!r}")

    def _state(self):
        st = self.game.state
        assert st.armies == self.armies, f"armies rebuilt {self.armies} != state {st.armies}"
        assert st.owner == self.owner, f"owners rebuilt {self.owner} != state {st.owner}"
        for t, (o, n) in enumerate(zip(st.owner, st.armies)):
            assert n >= 0
            assert (o is None) == (n == 0), f"land {t} owner {o} armies {n}"
            assert st.reserved(t) == _reserved_ref(st, t), f"reserved land {t}"
        for p in st.players:
            if not p.alive:
                assert not st.owned(p.seat), f"dead seat {p.seat} holds land"
            elif st.phase != Phase.OVER:
                assert st.owned(p.seat), f"alive seat {p.seat} holds no land"
        assert len({p.id for p in st.pacts}) == len(st.pacts), "duplicate pact id"
        for p in st.pacts:
            assert p.status in ("active", "ended", "broken", "void")
            if p.terms.get("kind") != "end_pact":
                assert p.last_round == p.signed_round + p.terms["rounds"], f"last_round {p}"
            assert set(p.tried) <= {p.a, p.b} and set(p.reachable) <= {p.a, p.b}, f"pact seats {p}"
            if p.terms.get("kind") == "shared_border":
                assert set(p.taken) <= set(p.terms.get("borders", [])), f"taken {p}"
            for seat in (p.a, p.b):
                stake_total = sum(n for _t, n in p.stakes.get(seat, ()))
                sweet_total = sum(n for _t, n in p.sweeteners.get(seat, ()))
                if not p.collected:
                    assert stake_total == _promised(p.terms, "stakes", seat), f"uncollected stake {p}"
                    assert sweet_total == _promised(p.terms, "sweeteners", seat), f"uncollected sweetener {p}"
                else:
                    assert stake_total <= _promised(p.terms, "stakes", seat), f"collected stake {p}"
                    assert sweet_total <= _promised(p.terms, "sweeteners", seat), f"collected sweetener {p}"
        if st.phase == Phase.OVER:
            assert self.game_over_seen
        else:
            assert not self.game_over_seen, "game_over but phase not OVER"


def _act_checked(game, ref, seat, action):
    before = json.dumps(game.to_dict(), sort_keys=True, default=str)
    position = getattr(game.dice, "position", None)
    levels_before = {p.seat: p.plague_level for p in game.state.players}
    try:
        game.act(seat, action)
    except RuleError:
        assert json.dumps(game.to_dict(), sort_keys=True, default=str) == before, f"refused act changed state {action}"
        assert getattr(game.dice, "position", None) == position, f"refused act moved dice {action}"
        return False
    ref.process(game.events, levels_before)
    return True


def _build_sources(state, seat, need):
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


def _random_offer(game, rng, seat):
    state = game.state
    alive_others = [s for s in state.alive() if s != seat]
    if not alive_others or not state.settings.pacts:
        return None
    to = rng.choice(alive_others)
    kind = rng.choice(["ceasefire", "shared_border", "joint_target"])
    terms = {"kind": kind, "rounds": rng.randint(1, 2), "secret": rng.random() < 0.5}
    if kind == "shared_border":
        borders = [t for t in range(len(state.owner))
                   if state.owner[t] in (seat, to)
                   and any(state.owner[n] == (to if state.owner[t] == seat else seat)
                           for n in state.world.neighbours(t))]
        if not borders:
            return None
        terms["max_armies"] = rng.randint(1, 4)
        terms["borders"] = rng.sample(borders, min(len(borders), rng.randint(1, 2)))
    elif kind == "joint_target":
        third = [s for s in state.alive() if s not in (seat, to)]
        if not third:
            return None
        terms["target"] = rng.choice(third)
    terms["stakes"] = {seat: rng.randint(0, 2), to: rng.randint(0, 2)}
    terms["sweeteners"] = {seat: rng.randint(0, 1), to: rng.randint(0, 1)}
    sources = _build_sources(state, seat, terms["stakes"][seat] + terms["sweeteners"][seat])
    if sources is None:
        terms["stakes"][seat] = terms["sweeteners"][seat] = 0
        sources = []
    return {"type": "offer", "to": to, "terms": terms, "sources": sources}


class _RandomActor:
    def __init__(self, rng):
        self.rng = rng

    def act(self, game, seat):
        state, rng = game.state, self.rng
        if state.turn.open:
            entries = [e for e in state.turn.open if e["to"] == seat]
            if not entries:
                return {"type": "end_turn"}
            entry = entries[0]
            if entry["kind"] == "message":
                return {"type": "reply", "id": entry["id"], "text": rng.choice([None, "noted", "hello"])}
            terms = entry["terms"] or {}
            if rng.random() < 0.45:
                need = _promised(terms, "stakes", seat) + _promised(terms, "sweeteners", seat)
                sources = _build_sources(state, seat, need)
                if sources is None:
                    return {"type": "answer", "id": entry["id"], "answer": "refuse"}
                return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": sources}
            if rng.random() < 0.5:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            counter_terms = dict(terms)
            counter_terms["stakes"] = {seat: 0, entry["from"]: 0}
            counter_terms["sweeteners"] = {seat: 0, entry["from"]: 0}
            return {"type": "answer", "id": entry["id"], "answer": "counter",
                    "terms": counter_terms, "sources": []}
        if state.phase == Phase.PLACEMENT:
            due = state.turn.armies_due
            return {"type": "place",
                    "placements": [{"territory": state.owned(seat)[0], "armies": due}] if due else []}
        if state.phase == Phase.REINFORCE:
            due = state.turn.armies_due
            if due:
                return {"type": "place",
                        "placements": [{"territory": rng.choice(state.owned(seat)), "armies": due}]}
            return {"type": "place", "placements": []}
        if state.phase == Phase.ATTACK:
            if rng.random() < 0.18:
                offer = _random_offer(game, rng, seat)
                if offer:
                    return offer
            attacks = game.attacks(seat)
            if attacks and rng.random() < 0.8:
                a = rng.choice(attacks)
                return {"type": "attack", "from": a["from"], "to": a["to"],
                        "stop_when_armies_left": rng.randint(1, max(1, a["free"]))}
            return {"type": "end_turn"}
        if state.phase == Phase.MOVE:
            for t in state.owned(seat):
                for n in state.world.neighbours(t):
                    if state.owner[n] == seat and state.free_armies(t) >= 1 and rng.random() < 0.5:
                        return {"type": "move", "from": t, "to": n, "armies": 1}
            return {"type": "end_turn"}
        return {"type": "end_turn"}


def _play_with_actors(game, actors, max_actions=300):
    ref = Referee(game)
    for _ in range(max_actions):
        if game.state.phase == Phase.OVER:
            break
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        if not _act_checked(game, ref, seat, actors[seat].act(game, seat)):
            levels_before = {p.seat: p.plague_level for p in game.state.players}
            if game.state.turn.open:
                entry = next(e for e in game.state.turn.open if e["to"] == seat)
                if entry["kind"] == "message":
                    game.act(seat, {"type": "reply", "id": entry["id"], "text": None})
                else:
                    game.act(seat, {"type": "answer", "id": entry["id"], "answer": "refuse"})
                ref.process(game.events, levels_before)
            elif seat == game.state.turn.seat and game.state.phase in (Phase.ATTACK, Phase.MOVE):
                game.act(seat, {"type": "end_turn"})
                ref.process(game.events, levels_before)
            else:
                _finish_turn(game)
                ref.process(game.events, levels_before)
    return ref


def _bot_actors(names, seed):
    return {i: bots.BOTS[name](random.Random(seed * 1000 + i).randint(0, 10**9))
            for i, name in enumerate(names)}


# ---------------------------------------------------------------- sweeps
# Together: 60 preset games + 72 win-mode/fog games + 30 random-legal
# pact games + 18 mixed games + 24 player-count games = 204 short games,
# each checked after every action by the referee above.

@T
@pytest.mark.parametrize("preset,changes", [
    ("quick", {}),
    ("duel", {}),
    ("standard", {"territories": 12, "regions": 3}),
    ("pure_strategy", {"territories": 12, "regions": 3}),
    ("snake_pit", {"territories": 12, "regions": 3}),
])
def test_sweep_preset(preset, changes):
    settings = settings_mod.make(preset, final_plague_round=6, **changes)
    for game_no in range(12):
        import zlib
        game = _new(settings, 29000 + zlib.crc32(f"{preset}:{game_no}".encode()))
        _play_with_actors(game, _bot_actors(["greedy", "defender", "opportunist", "random"][:settings.players],
                                             game_no))


@T
@pytest.mark.parametrize("mode,fog", [
    ("last_standing", False), ("last_standing", True),
    ("domination", False), ("domination", True),
    ("round_limit", False), ("round_limit", True),
])
def test_sweep_win_mode_and_fog(mode, fog):
    extra = {"domination_share": 0.6} if mode == "domination" else \
        {"round_limit": 6} if mode == "round_limit" else {}
    settings = Settings(players=3, start_pool=0, win_mode=mode, fog=fog,
                        pact_yield=1 if fog else 0,
                        final_plague_round=0 if mode == "round_limit" else 5, **extra)
    for game_no in range(12):
        game = _new(settings, 29500 + len(mode) * 100 + int(fog) * 20 + game_no)
        _play_with_actors(game, _bot_actors(["greedy", "traitor", "faker"], game_no))


@T
@pytest.mark.parametrize("chunk", range(6))
def test_sweep_random_legal_pacts(chunk):
    for offset in range(5):
        game_no = chunk * 5 + offset
        settings = Settings(players=4, start_pool=0, win_mode="last_standing",
                            final_plague_round=5, idle_turns=2, fog=game_no % 2 == 1,
                            pact_yield=1 if game_no % 2 else 0)
        game = _new(settings, 29700 + game_no)
        actors = {i: _RandomActor(random.Random(29700 + game_no * 10 + i)) for i in range(4)}
        _play_with_actors(game, actors)


@T
@pytest.mark.parametrize("chunk", range(3))
def test_sweep_mixed_bots_and_random_actor(chunk):
    for offset in range(6):
        game_no = chunk * 6 + offset
        settings = Settings(players=3, start_pool=1, final_plague_round=5, idle_turns=2,
                            fog=game_no % 2 == 0)
        game = _new(settings, 29800 + game_no)
        actors = _bot_actors(["traitor", "greedy", "pacifist"], game_no)
        actors[1] = _RandomActor(random.Random(29800 + game_no))
        _play_with_actors(game, actors)


@T
@pytest.mark.parametrize("players", [2, 3, 4, 5, 6])
def test_sweep_player_count(players):
    settings = Settings(players=players, start_pool=0, final_plague_round=5, idle_turns=2)
    for game_no in range(4):
        game = _new(settings, 29900 + players * 10 + game_no)
        names = ["greedy", "defender", "opportunist", "random", "traitor", "faker"][:players]
        _play_with_actors(game, _bot_actors(names, game_no))


# ---------------------------------------------------------------- contract shapes

def _params(func):
    return [p for p in inspect.signature(func).parameters if p not in ("self", "cls")]


@T
def test_contract_signatures_exist():
    cases = [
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
        (plague.best_chance, ["state", "seat", "armies_due"]),
        (plague.start_turn, ["state", "seat"]),
        (plague.record_reach, ["state", "seat", "due"]),
        (plague.before_attack, ["state", "seat", "defender"]),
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
        (talk.send_message, ["state", "seat", "to", "text", "emit"]),
        (talk.make_offer, ["state", "seat", "to", "terms", "sources", "text", "emit"]),
        (talk.reply, ["state", "seat", "talk_id", "text", "emit"]),
        (talk.answer, ["state", "seat", "talk_id", "answer", "terms", "sources", "text", "emit"]),
        (talk.awaiting, ["state"]),
        (talk.silence, ["state", "seat", "emit"]),
        (views.view, ["game", "seat"]),
        (views.facts, ["game", "seat"]),
        (views.spectator, ["game"]),
        (views.events_for, ["events", "seat"]),
        (views.own_events, ["events", "seat"]),
        (views.fog_clear_to, ["state", "territories"]),
        (dice.SecretDice.__init__, ["key", "position"]),
        (dice.SecretDice.fresh, []),
        (dice.SecretDice.fingerprint, []),
        (dice.SecretDice.below, ["n"]),
        (dice.SecretDice.roll, ["count"]),
        (dice.ScriptedDice.__init__, ["rolls", "picks"]),
        (dice.ScriptedDice.roll, ["count"]),
        (dice.ScriptedDice.below, ["n"]),
        (Game.new, ["settings", "world", "dice", "names", "order", "owner"]),
        (Game.act, ["seat", "action"]),
        (Game.awaiting, []),
        (Game.allowed, ["seat"]),
        (Game.attacks, ["seat"]),
        (Game.fallback, ["seat", "reason"]),
        (Game.to_dict, []),
        (Game.from_dict, ["d", "dice"]),
        (reinforcement, ["state", "seat"]),
    ]
    for func, expected in cases:
        actual = _params(func)
        assert actual[:len(expected)] == expected, f"{func.__qualname__}: {actual} != {expected}"


# ---------------------------------------------------------------- dice

@T
@pytest.mark.parametrize("n", [2, 3, 5, 7, 10, 100, 256, 257])
def test_dice_below_matches_hmac_recomputation(n):
    key = _key(77)
    dice_obj = SecretDice(key)
    # Independent stream: HMAC-SHA256(key, 8-byte big-endian block number).
    stream, block = b"", 0
    while len(stream) < 2000:
        import hmac as _hmac
        stream += _hmac.new(key, block.to_bytes(8, "big"), hashlib.sha256).digest()
        block += 1
    pos = 0

    def draw():
        nonlocal pos
        bits = (n - 1).bit_length()
        width = (bits + 7) // 8
        shift = width * 8 - bits
        while True:
            value = int.from_bytes(stream[pos:pos + width], "big")
            pos += width
            value >>= shift
            if value < n:
                return value

    assert [dice_obj.below(n) for _ in range(30)] == [draw() for _ in range(30)]
    assert dice_obj.position == pos


@T
def test_dice_roll_fingerprint_resume_and_bad_inputs():
    key = _key(78)
    first = SecretDice(key)
    rolls = first.roll(12)
    assert all(1 <= r <= 6 for r in rolls)
    resumed = SecretDice(key, position=first.position)
    assert resumed.roll(3) == SecretDice(key).roll(15)[12:]
    assert SecretDice(key).fingerprint() == hashlib.sha256(key).hexdigest()
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key, position=-1)
    with pytest.raises(ValueError):
        first.below(0)
    with pytest.raises(ValueError):
        first.roll(-1)
    assert SecretDice(key).below(1) == 0


@T
def test_scripted_dice_exhaustion_and_validation():
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[0])
    with pytest.raises(ValueError):
        ScriptedDice(picks=[-1])
    d = ScriptedDice(rolls=[6, 1], picks=[0])
    assert d.roll(2) == [6, 1]
    with pytest.raises(ValueError):
        d.roll(1)
    assert d.below(3) == 0
    with pytest.raises(ValueError):
        d.below(3)
    assert ScriptedDice().fingerprint() == "scripted"


# ---------------------------------------------------------------- plague

@T
def test_plague_take_armies_never_last_while_above_one():
    d = ScriptedDice(picks=[0] * 50)
    lost = plague.take_armies({0: 3, 1: 1, 2: 2}, 3, d)
    assert sum(lost.values()) == 3
    assert lost.get(1, 0) == 0  # the only land at 1 is untouched while others are above 1


@T
def test_plague_take_armies_all_at_one_then_takes_them():
    d = ScriptedDice(picks=[1, 0, 0])
    assert plague.take_armies({0: 1, 1: 1, 2: 1}, 2, d) == {0: 1, 1: 1}
    assert plague.take_armies({0: 1}, 5, ScriptedDice(picks=[0])) == {0: 1}
    assert plague.take_armies({}, 3, ScriptedDice()) == {}
    assert plague.take_armies({0: 4}, 0, ScriptedDice()) == {}


@hyp_settings(max_examples=25, deadline=None)
@given(armies=st.dictionaries(st.integers(0, 12), st.integers(0, 6), min_size=1, max_size=5),
       wanted=st.integers(0, 12))
def test_plague_take_armies_property(armies, wanted):
    pool = {t: n for t, n in armies.items() if n > 0}
    if not pool:
        assert plague.take_armies(armies, wanted, ScriptedDice()) == {}
        return
    d = SecretDice(_key(hash(frozenset(armies.items())) & 0xFFFF))
    lost = plague.take_armies(armies, wanted, d)
    assert sum(lost.values()) == min(wanted, sum(pool.values()))
    for t, n in lost.items():
        assert 1 <= n <= pool[t]
    # A land that started at 1 is taken only once every land above 1 has
    # been reduced to 1 (above-armies are always taken first, pick by pick).
    for t, n in lost.items():
        if pool[t] == 1:
            assert all(lost.get(u, 0) >= pool[u] - 1 for u in pool if pool[u] > 1), \
                f"last army of {t} taken before excess armies were spent"


@T
def test_plague_best_chance_target_excludes_empty_land():
    # seat 0 touches empty land 1 and seat 1 land 2; against target 1 only land 2 counts
    state = make_state([0, None, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0], seats=2, armies_map=[3, 0, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    assert plague.best_chance(state, 0, 0, target=1) < 1.0
    assert plague.best_chance(state, 0, 0) == 1.0  # empty land is 100 %


@T
def test_plague_needed_and_real_try_with_capture():
    state = make_state([0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1], seats=2, armies_map=[5, 5, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    state.turn.best_chance = 0.8
    assert plague.needed(state) == pytest.approx(0.4)
    assert plague.real_try(state) is False
    state.turn.captured = True
    assert plague.real_try(state) is True


@T
def test_final_plague_one_land_each_best_by_armies_wins():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=1,
                        idle_turns=20, plague_first=1, plague_growth=2, min_reinforcement=0)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[], picks=[0, 0, 0]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 2] + [None] * 9)
    game.state.armies[2] = 3
    for _ in range(3):
        seat = game.state.turn.seat
        if game.state.phase == Phase.REINFORCE:
            game.act(seat, {"type": "place", "placements": []})
        game.act(seat, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 2
    assert {p.seat: p.rank for p in game.state.players} == {2: 1, 0: 2, 1: 3}


@T
def test_final_plague_all_die_best_before_wins():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=1,
                        idle_turns=20, plague_first=1, plague_growth=2, min_reinforcement=0)
    game = Game.new(settings, small_map(), SecretDice(_key(42)),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 2] + [None] * 9)
    for _ in range(3):
        seat = game.state.turn.seat
        if game.state.phase == Phase.REINFORCE:
            game.act(seat, {"type": "place", "placements": []})
        game.act(seat, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 0
    assert {p.seat: p.rank for p in game.state.players} == {0: 1, 1: 2, 2: 3}
    assert game.events[-1]["type"] == "dice_revealed"


# ---------------------------------------------------------------- engine / combat

@T
def test_refused_action_changes_nothing_including_dice_position():
    settings = Settings(players=2, start_pool=0, start_armies=4, final_plague_round=0)
    game = Game.new(settings, small_map(), SecretDice(_key(9)), ["A", "B"],
                    order=[0, 1], owner=[0] * 6 + [1] * 6)
    before = json.dumps(game.to_dict(), sort_keys=True, default=str)
    position = game.dice.position
    with pytest.raises(RuleError):
        game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 999}]})
    assert json.dumps(game.to_dict(), sort_keys=True, default=str) == before
    assert game.dice.position == position


@T
def test_empty_land_taken_without_dice_and_advance_clamped():
    settings = Settings(players=2, start_pool=0, start_armies=4, final_plague_round=0)
    game = Game.new(settings, small_map(), SecretDice(_key(10)), ["A", "B"],
                    order=[0, 1], owner=[0, None, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    position = game.dice.position
    game.act(0, {"type": "attack", "from": 0, "to": 1, "advance": 999})
    assert game.state.owner[1] == 0 and game.state.armies[1] >= 1
    assert game.dice.position == position  # no roll for empty land


@T
def test_advance_is_clamped_into_range_on_capture():
    settings = Settings(players=2, start_pool=0, start_armies=4, final_plague_round=0)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B"], order=[0, 1], owner=[0] * 6 + [1] * 6)
    game.act(0, {"type": "place", "placements": [{"territory": 2, "armies": 5}]})
    game.act(0, {"type": "attack", "from": 2, "to": 6, "advance": 999})
    assert game.state.owner[6] == 0 and game.state.armies[6] == 8 and game.state.armies[2] == 1


@T
def test_move_path_through_own_territories_only():
    settings = Settings(players=2, start_pool=0, start_armies=4, final_plague_round=0)
    # Seat 0 owns 0, 1, 8, 9. Land 1 is cut off from 8 by seat 1 lands,
    # while 8 -> 9 is a direct own-land move.
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B"], order=[0, 1], owner=[0, 0, 1, 1, 1, 1, 1, 1, 0, 0, 1, 1])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_attacks"})
    with pytest.raises(RuleError):
        game.act(0, {"type": "move", "from": 1, "to": 8, "armies": 1})  # no own-land path
    game.act(0, {"type": "move", "from": 8, "to": 9, "armies": 1})
    assert game.state.armies[9] == 5


@T
def test_reinforcement_region_bonus_and_escalation():
    state = make_state([0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1], seats=2,
                       settings=Settings(players=2, escalation_start=2, escalation_every=2,
                                         escalation_amount=1, min_reinforcement=3))
    state.round = 2
    # 4 territories // 3 = 1 -> min 3, plus complete region 0 bonus 2, plus escalation 1
    assert reinforcement(state, 0) == 6
    state.round = 4
    assert reinforcement(state, 0) == 7  # escalation 2


@T
def test_same_key_deals_same_game_and_checkpoint_restore():
    settings = Settings(players=3, start_pool=0, final_plague_round=0)
    a = Game.new(settings, small_map(), SecretDice(_key(11)), ["A", "B", "C"])
    b = Game.new(settings, small_map(), SecretDice(_key(11)), ["A", "B", "C"])
    assert a.state.owner == b.state.owner and a.state.order == b.state.order
    mark = a.checkpoint()
    due = a.state.turn.armies_due
    a.act(a.state.turn.seat, {"type": "place", "placements": [{"territory": a.state.owned(0)[0], "armies": due}]})
    a.restore(mark)
    assert a.state.armies == b.state.armies and len(a.events) == len(b.events)


@T
def test_fallback_places_and_ends_turn():
    settings = Settings(players=2, start_pool=0, start_armies=4, final_plague_round=0)
    game = Game.new(settings, small_map(), SecretDice(_key(12)), ["A", "B"],
                    order=[0, 1], owner=[0] * 6 + [1] * 6)
    events = game.fallback(0, "test")
    assert any(e["type"] == "placed" for e in events)
    assert game.state.turn.seat == 1


# ---------------------------------------------------------------- pacts: signed turn

def _signed_game(rolls, owner=None, start_armies=6, players=3, settings_extra=None):
    settings = Settings(players=players, start_pool=0, start_armies=start_armies,
                        final_plague_round=0, idle_turns=20, **(settings_extra or {}))
    game = Game.new(settings, small_map(), ScriptedDice(rolls=list(rolls), picks=[]),
                    [f"P{i}" for i in range(players)], order=list(range(players)),
                    owner=list(owner or [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


def _sign(game, to=2, terms=None, sources=None, accept_sources=None):
    # _signed_game owners: seat 0 on lands 0,1; seat 1 on lands 2,3;
    # seat 2 on the rest. The natural joint target is seat 1, via land 1 -> 2.
    game.act(0, {"type": "offer", "to": to,
                 "terms": terms or {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1},
                 "sources": sources or []})
    game.act(to, {"type": "answer", "id": game.state.turn.open[-1]["id"],
                  "answer": "accept", "sources": accept_sources or []})
    return game.state.pacts[-1]


@T
def test_signed_turn_pre_signing_attack_does_not_count():
    game = _signed_game([1, 1, 1, 6, 6] * 5)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    pact = _sign(game)
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_post_signing_capture_counts_and_reachable():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    pact = _sign(game)
    assert pact.signed_turn == game.state.turn_no and pact.reachable == [0]
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].took_since is True
    assert plague.tried_target(game.state, game.state.pacts[-1]) is True
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == [0]


@T
def test_signed_turn_weak_post_signing_attack_does_not_count():
    game = _signed_game([6, 5, 1, 6, 1] * 5)
    _sign(game)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 7})
    assert plague.tried_target(game.state, game.state.pacts[-1]) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_minus_one_keeps_old_rule():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                      [], [], Recorder())
    pact.signed_turn = -1
    state.turn.best_by_target[2] = 0.8
    state.turn.fail_by_target[2] = 0.4
    assert plague.tried_target(state, pact) is True


@T
def test_replacement_resets_since_signing_counters():
    game = _signed_game([6, 6, 6, 1, 1] * 10, owner=[0, 0, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1])
    _sign(game)  # partner seat 2, target seat 1 (land 1 -> land 4)
    game.act(0, {"type": "attack", "from": 1, "to": 4, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].took_since is True
    _sign(game)  # same kind, same pair: replaces the first pact
    old, new = game.state.pacts
    assert old.status == "ended" and new.status == "active"
    assert new.took_since is False and new.fail_since == 1.0
    game.act(0, {"type": "end_turn"})
    assert new.tried == []


@T
def test_two_joint_pacts_same_target_both_count_post_signing_attack():
    game = _signed_game([6, 6, 6, 1, 1] * 10, players=4,
                        owner=[0, 0, 2, 2, 1, 1, 3, 3, 3, 3, 3, 3])
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2})
    _sign(game, to=3, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_turn"})
    assert [p.tried for p in game.state.pacts] == [[0], [0]]


@T
def test_signing_in_move_records_no_reachable_but_next_turn_does():
    game = _signed_game([6] * 20)
    game.act(0, {"type": "end_attacks"})
    pact = _sign(game)
    assert pact.reachable == []
    game.act(0, {"type": "end_turn"})
    for _ in range(2):
        _finish_turn(game)
    assert 0 in game.state.pacts[-1].reachable


@T
def test_signing_after_exhausting_free_armies_records_no_reachable():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[1, 1, 1, 6, 6] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 0, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.free_armies(1) == 0
    pact = _sign(game, to=1, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2})
    assert pact.reachable == []


@T
def test_capture_beside_target_without_attacking_it_breaks_at_expiry():
    settings = Settings(players=4, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 5 + [6] * 20, picks=[]),
                    [f"P{i}" for i in range(4)], order=[0, 1, 2, 3],
                    owner=[0, 3, 2, 2, 0, 3, 2, 2, 1, 3, 3, 3])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 1, "secret": False, "target": 2})
    assert game.state.pacts[-1].reachable == []
    game.act(0, {"type": "end_turn"})
    for _ in range(3):
        _finish_turn(game)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0
    assert 0 in game.state.pacts[-1].reachable
    game.act(0, {"type": "end_turn"})
    for _ in range(3):
        _finish_turn(game)
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[0].pacts_broken == 1


@T
def test_joint_target_reachable_after_gaining_adjacency_in_last_round():
    settings = Settings(players=4, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    rolls = [6, 6, 6, 1, 1] * 5 + [6, 5, 1, 6, 1] + [6] * 20
    game = Game.new(settings, small_map(), ScriptedDice(rolls=rolls, picks=[]),
                    [f"P{i}" for i in range(4)], order=[0, 1, 2, 3],
                    owner=[0, 3, 2, 2, 0, 3, 2, 2, 1, 3, 3, 3])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 1, "secret": False, "target": 2})
    assert game.state.pacts[-1].reachable == []
    game.act(0, {"type": "end_turn"})
    for _ in range(3):
        _finish_turn(game)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.owner[1] == 0
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 10})
    assert plague.real_try(game.state, target=2) is False
    game.act(0, {"type": "end_turn"})
    for _ in range(3):
        _finish_turn(game)
    pact = game.state.pacts[-1]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[0].pacts_broken == 1


@T
def test_signing_via_counter_by_non_active_marks_active_reachable():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2}, "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.reachable == [0] and pact.signed_turn == game.state.turn_no


# ---------------------------------------------------------------- pacts: other edges

@T
def test_three_pacts_same_pair_different_kinds_coexist():
    game = _signed_game([6] * 20)
    _sign(game, to=1, terms={"kind": "ceasefire", "rounds": 2, "secret": False})
    _sign(game, to=1, terms={"kind": "shared_border", "rounds": 2, "secret": True,
                             "max_armies": 5, "borders": [1]})
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2})
    kinds = sorted(p.terms["kind"] for p in game.state.pacts if p.status == "active")
    assert kinds == ["ceasefire", "joint_target", "shared_border"]


@T
def test_stale_offer_id_after_counter_is_refused():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 1, "secret": False}, "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    with pytest.raises(RuleError):
        game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 1


@T
def test_pact_ends_in_turn_somebody_is_knocked_out():
    # Joint target against seat 2; seat 0 knocks seat 2 out at once: no break,
    # seat 0 credited, stakes returned (collected case via end of signing turn
    # is not reached, so this is the uncollected settlement path).
    settings = Settings(players=3, start_pool=0, start_armies=4, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 0, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    game.state.armies[:] = [6, 6, 1, 6, 6, 6, 6, 6, 6, 6, 6, 6]
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    _sign(game, to=1,
          terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
                 "stakes": {"0": 1}, "sweeteners": {"0": 0, "1": 0}},
          sources=[{"territory": 0, "armies": 1}], accept_sources=[])
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert not game.state.players[2].alive
    assert game.state.pacts[-1].status == "ended"  # fresh lookup: act() deep-copies state
    assert game.state.players[0].pacts_kept == 1
    assert all(p.pacts_broken == 0 for p in game.state.players)


@T
def test_eliminating_a_party_voids_its_pacts():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                    "stakes": {"0": 2, "1": 1}}, [{"territory": 0, "armies": 2}],
                      [{"territory": 2, "armies": 1}], events)
    pacts.on_turn_end(state, 0, events)  # collect
    pacts.on_eliminated(state, 1, events)
    assert pact.status == "void"
    assert state.players[0].reserve == 2  # own collected stake back; dead seat's stake destroyed


@T
def test_ceasefire_break_collected_stake_goes_to_victim():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False,
                             "stakes": {"0": 2, "1": 1}}, [{"territory": 0, "armies": 2}],
               [{"territory": 2, "armies": 1}], events)
    pacts.on_turn_end(state, 0, events)
    events.events.clear()
    pacts.on_attack(state, 1, 0, events)
    assert state.pacts[0].status == "broken" and state.pacts[0].broken_by == 1
    assert state.players[0].reserve == 1 + 2  # both collected stakes
    assert state.players[1].pacts_broken == 1
    assert any(e["type"] == "pact_broken" for e in events.events)


@T
def test_shared_border_taken_land_no_longer_counts():
    state = make_state([0, 1, 2, 2, 0, 1, 2, 2, 2, 2, 2, 2], seats=3,
                       armies_map=[5, 5, 2, 2, 5, 5, 2, 2, 2, 2, 2, 2])
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                                    "max_armies": 3, "borders": [0, 1]}, [], [], events)
    state.owner[0] = 1
    pacts.on_captured(state, 0)
    assert pact.taken == [0] and pacts.border_lands(pact) == [1]
    # Only the taken land is over the limit for seat 1 now: no break.
    state.armies[1] = 3
    events.events.clear()
    pacts.on_turn_end(state, 1, events)
    assert pact.status == "active"
    # Piling on the still-counted land breaks it.
    state.armies[1] = 5
    pacts.on_turn_end(state, 1, events)
    assert pact.status == "broken" and pact.broken_by == 1


@T
def test_joint_target_settlement_one_breaker_stake_to_partner():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                                    "stakes": {"0": 2, "1": 2}},
                      [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], events)
    pacts.on_turn_end(state, 0, events)
    pact.tried, pact.reachable = [0], [0, 1]
    state.round = pact.last_round
    events.events.clear()
    pacts.on_round_end(state, events)
    assert pact.status == "broken" and pact.broken_by == 1
    assert state.players[0].reserve == 4 and state.players[1].reserve == 0
    assert state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 1


@T
def test_joint_target_settlement_both_breakers_stakes_destroyed():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                                    "stakes": {"0": 2, "1": 2}},
                      [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], events)
    pacts.on_turn_end(state, 0, events)
    pact.tried, pact.reachable = [], [0, 1]
    state.round = pact.last_round
    pacts.on_round_end(state, events)
    assert pact.status == "broken" and pact.broken_by == 0
    assert state.players[0].reserve == 0 and state.players[1].reserve == 0
    assert sum(1 for e in events.events if e["type"] == "pact_broken") == 2


@T
def test_last_two_ends_all_pacts_without_kept_credit():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False,
                                    "stakes": {"0": 2}}, [{"territory": 0, "armies": 2}], [], events)
    pacts.on_turn_end(state, 0, events)
    pacts.on_last_two(state, events)
    assert pact.status == "ended"
    assert state.players[0].reserve == 2
    assert all(p.pacts_kept == 0 for p in state.players)


@T
def test_end_early_agreed_returns_stakes():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False,
                                    "stakes": {"0": 2}}, [{"territory": 0, "armies": 2}], [], events)
    pacts.on_turn_end(state, 0, events)
    pacts.end_early(state, pact.id, events)
    assert pact.status == "ended" and state.players[0].reserve == 2
    with pytest.raises(RuleError):
        pacts.end_early(state, pact.id, events)


@T
def test_conflict_warning_only_for_conflicted_party():
    game = _signed_game([6] * 20)
    _sign(game, to=1, terms={"kind": "ceasefire", "rounds": 2, "secret": False})
    before = len(game.events)
    _sign(game, to=2, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 1})
    conflicts = [e for e in game.events[before:] if e["type"] == "pact_conflict"]
    # Ceasefire with 1, then a joint target against 1 signed with 2: only 0,
    # who is party to both, conflicts.
    assert conflicts and all(e["visible_to"] == [0] for e in conflicts)


@T
def test_secret_and_public_pact_ids_do_not_collide():
    game = _signed_game([6] * 30)
    _sign(game, to=1, terms={"kind": "ceasefire", "rounds": 2, "secret": True})
    _sign(game, to=1, terms={"kind": "shared_border", "rounds": 2, "secret": True,
                             "max_armies": 9, "borders": [1]})
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 2, "secret": False, "target": 2})
    ids = [p.id for p in game.state.pacts]
    assert len(set(ids)) == 3
    assert all(p.id % 2 == 1 for p in game.state.pacts if p.terms.get("secret"))
    assert all(p.id % 2 == 0 for p in game.state.pacts if not p.terms.get("secret"))


@T
def test_check_terms_rejects_bad_kinds_and_amounts():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    bad = [
        {"kind": "nope", "rounds": 1},
        {"kind": "ceasefire", "rounds": 0},
        {"kind": "ceasefire", "rounds": True},
        {"kind": "ceasefire", "rounds": 1, "secret": "yes"},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"9": 1}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"0": -1}},
        {"kind": "ceasefire", "rounds": 1, "extra": 1},
        {"kind": "joint_target", "rounds": 1, "target": 0},
        {"kind": "joint_target", "rounds": 1, "target": 9},
        {"kind": "shared_border", "rounds": 1, "max_armies": 0, "borders": [0]},
        {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [4]},  # third party's land
    ]
    for terms in bad:
        with pytest.raises(RuleError):
            pacts.check_terms(state, terms, 0, 1)
    normalised = pacts.check_terms(state, {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 2}}, 0, 1)
    assert normalised["stakes"] == {0: 2, 1: 0} and normalised["secret"] is False


@T
def test_check_sources_fills_stake_first_and_keeps_one_behind():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[5, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    terms = {"kind": "ceasefire", "rounds": 1, "stakes": {0: 2}, "sweeteners": {0: 1}}
    stake, sweet = pacts.check_sources(state, 0, terms, [{"territory": 0, "armies": 3}])
    assert stake == [[0, 2]] and sweet == [[0, 1]]
    with pytest.raises(RuleError):
        pacts.check_sources(state, 0, terms, [{"territory": 0, "armies": 5}])  # leaves 0
    with pytest.raises(RuleError):
        pacts.check_sources(state, 0, terms, [{"territory": 2, "armies": 3}])  # foreign land


@T
def test_ceasefire_yield_only_earlier_round_public_and_more_than_two():
    settings = Settings(players=3, pact_yield=1)
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, settings=settings, armies_map=[6] * 12)
    events = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], events)
    assert pacts.ceasefire_yield(state, 0) == 0  # signed this round
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 1
    pact.terms["secret"] = True
    assert pacts.ceasefire_yield(state, 0) == 0  # secret pays nothing


# ---------------------------------------------------------------- victory

@T
def test_domination_not_checked_mid_round():
    settings = Settings(players=2, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, win_mode="domination", domination_share=0.6)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B"], order=[0, 1], owner=[0] * 8 + [1] * 4)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_turn"})
    assert game.state.phase != Phase.OVER
    due = game.state.turn.armies_due
    game.act(1, {"type": "place", "placements": [{"territory": 8, "armies": due}]})
    game.act(1, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 0


@T
def test_round_limit_tie_continues_then_last_in_order_wins():
    for rnd, expected in [(3, False), (12, False), (13, True)]:
        state = make_state([0] * 6 + [1] * 6, seats=2,
                           settings=Settings(players=2, win_mode="round_limit", round_limit=3,
                                             final_plague_round=0),
                           armies_map=[3] * 12)
        state.round = rnd
        state.order = [1, 0]
        events = Recorder()
        assert victory.check_end(state, events, round_end=True) is expected
        if expected:
            assert state.winner == 0  # last in turn order


@T
def test_score_counts_regions():
    state = make_state([0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1], seats=2)
    assert victory.score(state, 0) == 4 + 2  # region 0 complete


@T
def test_eliminate_if_empty_rank_and_idempotence():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    events = Recorder()
    assert victory.eliminate_if_empty(state, 0, 1, events) is False  # still owns land
    state.owner[:] = [1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2]
    assert victory.eliminate_if_empty(state, 0, 1, events) is True
    assert state.players[0].rank == 3
    assert victory.eliminate_if_empty(state, 0, 1, events) is False


# ---------------------------------------------------------------- talk

@T
def test_public_message_needs_one_reply_per_living_seat():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": "all", "text": "hello all"})
    assert len(game.state.turn.open) == 2  # seats 1 and 2
    game.act(1, {"type": "reply", "id": 0, "text": "hi"})
    assert len(game.state.turn.open) == 1
    with pytest.raises(RuleError):
        game.act(1, {"type": "reply", "id": 0, "text": "again"})
    game.act(2, {"type": "reply", "id": 0, "text": None})
    assert game.state.turn.open == []


@T
def test_offer_chain_stops_after_three_offers():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 2, "answer": "counter",
                     "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(1, {"type": "answer", "id": 2, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 1


@T
def test_talk_text_cleaned_and_truncated():
    settings = Settings(players=2, start_pool=0, message_length=5, final_plague_round=0)
    game = Game.new(settings, small_map(), ScriptedDice(picks=[]), ["A", "B"],
                    order=[0, 1], owner=[0] * 6 + [1] * 6)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "message", "to": 1, "text": "ab\x01cd\u202eefgh"})
    message = [e for e in game.events if e["type"] == "message"][-1]
    assert message["data"]["text"] == "abcde"


@T
def test_message_budget_and_open_talk_blocks_other_actions():
    settings = Settings(players=2, start_pool=0, messages_per_turn=1, final_plague_round=0)
    game = Game.new(settings, small_map(), ScriptedDice(picks=[]), ["A", "B"],
                    order=[0, 1], owner=[0] * 6 + [1] * 6)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "message", "to": 1, "text": "one"})
    with pytest.raises(RuleError):
        game.act(0, {"type": "end_turn"})  # talk open
    with pytest.raises(RuleError):
        game.act(1, {"type": "end_turn"})  # not addressed correctly / not active
    game.act(1, {"type": "reply", "id": 0, "text": None})
    with pytest.raises(RuleError):
        game.act(0, {"type": "message", "to": 1, "text": "two"})  # budget spent


@T
def test_silence_answers_everything_for_seat():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": "all", "text": "all"})
    talk.silence(game.state, 1, Recorder())
    assert [e for e in game.state.turn.open if e["to"] == 1] == []
    assert any(e["to"] == 2 for e in game.state.turn.open)


# ---------------------------------------------------------------- views

@T
def test_secret_pact_and_private_message_hidden_from_third_and_outsider():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": 1, "text": "secret hello"})
    game.act(1, {"type": "reply", "id": 0, "text": "hi back"})
    _sign(game, to=1, terms={"kind": "ceasefire", "rounds": 2, "secret": True})
    for seat in (2, 99):
        view = views.view(game, seat)
        assert view["pacts"] == []
        assert not any(e["type"] in ("message", "offer", "pact_signed")
                       for e in views.own_events(game.events, seat))
        assert "secret hello" not in json.dumps(view)
    assert views.view(game, 0)["pacts"] and views.view(game, 1)["pacts"]
    assert views.spectator(game)["pacts"]
    assert "secret hello" in json.dumps(views.view(game, 1))


@T
def test_public_pact_shows_no_stake_allocations_to_third_party():
    game = _signed_game([6] * 10)
    pact = _sign(game, to=1,
                 terms={"kind": "ceasefire", "rounds": 2, "secret": False,
                        "stakes": {"0": 2, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                 sources=[{"territory": 1, "armies": 2}], accept_sources=[])
    assert pact.stakes[0] == [[1, 2]]
    third = views.view(game, 2)["pacts"][0]
    assert "stakes" not in third and "sweeteners" not in third
    party = views.view(game, 0)["pacts"][0]
    assert party["stakes"] == {0: [[1, 2]], 1: []}


@T
def test_fog_board_neighbours_visible_far_hidden_dead_and_spectator_all():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, fog=True)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_turn"})
    assert all(t["armies"] is not None for t in views.spectator(game)["territories"])
    seat2 = views.view(game, 2)
    assert seat2["territories"][0]["armies"] is None
    assert seat2["territories"][0]["owner"] == 0
    assert views.facts(game, 2)["attacks"] == []
    assert views.view(game, 99)["territories"][0]["armies"] is None


@T
def test_fog_events_rolls_only_to_fight_parties_and_loser():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, fog=True)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 0, 2, 0, 0, 0, 0, 0, 0, 0, 1])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_turn"})
    assert any(e["type"] == "roll" for e in views.own_events(game.events, 0))
    defender = views.own_events(game.events, 1)
    assert any(e["type"] == "roll" for e in defender)
    conquered = [e for e in defender if e["type"] == "conquered"]
    assert conquered and conquered[0]["data"]["armies"] is None
    assert not any(e["type"] == "roll" for e in views.own_events(game.events, 2))
    assert not any(e["type"] == "roll" for e in views.own_events(game.events, 99))
    assert all("clear_to" not in e for e in views.view(game, 0)["events"])


@T
def test_own_events_are_renumbered_without_gaps():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": 1, "text": "private"})
    events = views.own_events(game.events, 2)
    assert [e["no"] for e in events] == list(range(1, len(events) + 1))
    assert not any(e["type"] == "message" for e in events)


@T
def test_view_rejects_bool_and_non_int_seats():
    game = _signed_game([6] * 10)
    with pytest.raises(ValueError):
        views.view(game, True)
    with pytest.raises(ValueError):
        views.view(game, 1.0)
    with pytest.raises(RuleError):
        views.facts(game, 99)


@T
def test_fog_clear_to_partner_lands_visible():
    # Land 1's neighbours are 0, 2, 4, 5; seat 2 owns only land 11, so it
    # sees land 1 neither as its own, a neighbour, nor a partner's land.
    state = make_state([0, 1] + [None] * 10, seats=3,
                       settings=Settings(players=3, fog=True))
    state.owner[11] = 2
    state.armies[11] = 2
    events = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], events)
    clear = views.fog_clear_to(state, [1])
    assert 0 in clear  # ceasefire partner sees the land
    assert 2 not in clear


# ---------------------------------------------------------------- odd inputs

@T
@pytest.mark.parametrize("action", [
    {"type": "place", "placements": [{"territory": 0, "armies": True}]},
    {"type": "place", "placements": [{"territory": 0, "armies": 3.0}]},
    {"type": "place", "placements": [{"territory": 0, "armies": "3"}]},
    {"type": "place", "placements": [{"territory": 0, "armies": 3, "extra": 1}]},
    {"type": "place", "placements": [{"territory": 99, "armies": 3}]},
    {"type": "place", "placements": [{"territory": 2, "armies": 3}]},  # foreign land
    {"type": "place", "placements": "not-a-list"},
    {"type": "place", "placements": [{"territory": 0, "armies": 3}], "extra": 1},
    {"type": "message", "to": True, "text": "hi"},
    {"type": "message", "to": 99, "text": "hi"},
    {"type": "message", "to": 0, "text": "hi"},
    {"type": "message", "to": 1, "text": 42},
    {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": "nope"},
    {"type": "offer", "to": 1, "terms": "nope", "sources": []},
    {"type": "unknown_type"},
])
def test_odd_inputs_in_reinforce_are_refused_atomically(action):
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    before = json.dumps(game.to_dict(), sort_keys=True, default=str)
    with pytest.raises(RuleError):
        game.act(0, action)
    assert json.dumps(game.to_dict(), sort_keys=True, default=str) == before
    with pytest.raises(RuleError):
        game.act(1, {"type": "end_turn"})  # not active


@T
@pytest.mark.parametrize("action", [
    {"type": "attack", "from": 0, "to": 6, "stop_when_armies_left": 0},
    {"type": "attack", "from": 0, "to": 6, "stop_when_armies_left": True},
    {"type": "attack", "from": 0, "to": 6, "advance": 0},
    {"type": "attack", "from": 0, "to": 6, "advance": 2.5},
    {"type": "attack", "from": True, "to": 6},
    {"type": "attack", "from": 0, "to": 99},
    {"type": "attack", "from": 0, "to": 1},  # own land
    {"type": "move", "from": 0, "to": 1, "armies": 1},  # still ATTACK
])
def test_odd_inputs_in_attack_are_refused(action):
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2],
                    owner=[0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    before = json.dumps(game.to_dict(), sort_keys=True, default=str)
    with pytest.raises(RuleError):
        game.act(0, action)
    assert json.dumps(game.to_dict(), sort_keys=True, default=str) == before


@T
def test_bad_seat_bool_and_dead_seat():
    settings = Settings(players=2, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B"], order=[0, 1], owner=[0] * 6 + [1] * 6)
    with pytest.raises(RuleError):
        game.act(True, {"type": "end_turn"})
    with pytest.raises(RuleError):
        game.act(-1, {"type": "end_turn"})
    game.state.players[1].alive = False
    with pytest.raises(RuleError):
        game.act(1, {"type": "end_turn"})


@T
def test_json_round_trip_keeps_signed_pact_fields():
    settings = Settings(players=3, start_pool=0, start_armies=4, final_plague_round=0)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 20, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _sign(game, to=1, terms={"kind": "joint_target", "rounds": 2, "secret": True, "target": 2})
    restored = Game.from_dict(json.loads(json.dumps(game.to_dict())), ScriptedDice(rolls=[6] * 20, picks=[]))
    pact = restored.state.pacts[-1]
    assert pact.signed_turn == 0 and pact.fail_since == 1.0 and pact.took_since is False
    assert pact.terms["target"] == 2 and pact.stakes == {0: [], 1: []}
    assert pact.reachable == [0]


@T
def test_game_new_rejects_bad_inputs():
    settings = Settings(players=2, start_pool=0)
    with pytest.raises(RuleError):
        Game.new(settings, small_map(), ScriptedDice(), ["only-one"])
    with pytest.raises(RuleError):
        Game.new(settings, small_map(), ScriptedDice(), ["A", "B"], order=[0, 0])
    with pytest.raises(RuleError):
        Game.new(settings, small_map(), ScriptedDice(picks=[0]), ["A", "B"], owner=[0] * 12)  # B has no land
    with pytest.raises(RuleError):
        Game.new(settings, small_map(), None, ["A", "B"])
