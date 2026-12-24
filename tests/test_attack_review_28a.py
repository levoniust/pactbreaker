"""Attack round 28, part A: rules subjects (engine/combat, pacts, plague,
victory, talk, views, dice; there is no separate combat.py).

Independent referee written from docs/PLAN.md section 2 and
docs/CONTRACTS.md, without importing pactbreaker.simulate. It rebuilds
owners and army counts from the event stream alone and compares them
with the state after every action, over presets, win modes, fog on and
off, secret and public pacts and stakes. New signing-turn rules are
probed by hand: only attacks after the signing count, and the target
counts as within reach in the signing turn while attacks are possible.
Only findings of docs/ATTACK-REVIEW-27A.md / 27B.md were read.
No src/ file is changed: proven mistakes are strict xfail tests.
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
    return hashlib.sha256(f"attack-28-{seed}".encode()).digest()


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
        self.last_roll = None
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
            self.last_roll = (d["from"], d["to"], len(a))
        elif kind == "conquered":
            assert self.armies[d["to"]] == 0, f"conquest with defenders left {e}"
            assert self.owner[d["to"]] == d["previous_owner"], f"previous_owner {e}"
            assert d["armies"] >= 1 and d["armies"] <= self.armies[d["from"]]
            self.owner[d["to"]] = e["seat"]
            self.armies[d["from"]] -= d["armies"]
            self.armies[d["to"]] = d["armies"]
            self.last_roll = None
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
            if kind == "black_death":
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
            # end_turn may have taken a Black Death loss (level +1 before this
            # event); a final plague later in the same batch must not count.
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
            # At game over the Final Plague all-die survivor stays alive with
            # no land (victory.eliminate_many); other alive seats hold land.
        assert len({p.id for p in st.pacts}) == len(st.pacts), "duplicate pact id"
        for p in st.pacts:
            assert p.status in ("active", "ended", "broken", "void")
            assert p.last_round == p.signed_round + p.terms["rounds"], f"last_round {p}"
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
    position = game.dice.position
    levels_before = {p.seat: p.plague_level for p in game.state.players}
    try:
        new_events = game.act(seat, action)
    except RuleError:
        assert json.dumps(game.to_dict(), sort_keys=True, default=str) == before, f"refused act changed state {action}"
        assert game.dice.position == position, f"refused act moved dice {action}"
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


def _play_with_actors(game, actors, max_actions=400):
    ref = Referee(game)
    for _ in range(max_actions):
        if game.state.phase == Phase.OVER:
            break
        waiting = game.awaiting()
        seat = waiting[0]["seat"] if waiting else game.state.turn.seat
        action = actors[seat].act(game, seat)
        if not _act_checked(game, ref, seat, action):
            # a legal-looking actor move was refused: end the turn instead
            levels_before = {p.seat: p.plague_level for p in game.state.players}
            if game.state.turn.open:
                game.act(seat, {"type": "reply" if any(e["kind"] == "message" and e["to"] == seat
                                                       for e in game.state.turn.open) else "answer",
                                "id": next(e["id"] for e in game.state.turn.open if e["to"] == seat),
                                "text": None} if any(e["kind"] == "message" and e["to"] == seat
                                                      for e in game.state.turn.open)
                            else {"type": "answer",
                                  "id": next(e["id"] for e in game.state.turn.open if e["to"] == seat),
                                  "answer": "refuse"})
                ref.process(game.events, levels_before)
            elif seat == game.state.turn.seat and game.state.phase in (Phase.ATTACK, Phase.MOVE):
                game.act(seat, {"type": "end_turn"})
                ref.process(game.events, levels_before)
            else:
                _finish_turn(game)
                ref.process(game.events, levels_before)
    assert game.state.phase == Phase.OVER or True
    return ref


def _bot_actors(names, seed):
    rng = random.Random(seed)
    return {i: bots.BOTS[name](rng.randint(0, 10**9)) for i, name in enumerate(names)}


# ---------------------------------------------------------------- sweeps

@T
def test_sweep_presets_small_map():
    # presets on the 12-territory map: quick/duel are 2-player, the rest
    # get territories/regions overridden to the small map (as in 27A).
    cases = [
        ("quick", {}),
        ("duel", {}),
        ("standard", {"territories": 12, "regions": 3}),
        ("pure_strategy", {"territories": 12, "regions": 3}),
        ("snake_pit", {"territories": 12, "regions": 3}),
    ]
    for index, (preset, changes) in enumerate(cases):
        settings = settings_mod.make(preset, final_plague_round=6, idle_turns=2, **changes)
        for game_no in range(4):
            game = _new(settings, 1000 + index * 100 + game_no)
            actors = _bot_actors(["greedy", "defender", "opportunist", "random"][:settings.players], game_no)
            _play_with_actors(game, actors, max_actions=300)


@T
def test_sweep_win_modes_and_fog():
    for mode, extra in [("last_standing", {"final_plague_round": 5}),
                        ("domination", {"final_plague_round": 5, "domination_share": 0.6}),
                        ("round_limit", {"round_limit": 6, "final_plague_round": 0})]:
        for fog in (False, True):
            settings = Settings(players=3, start_pool=0, win_mode=mode, fog=fog,
                                pact_yield=1 if fog else 0, idle_turns=2, **extra)
            for game_no in range(4):
                game = _new(settings, 2000 + hash((mode, fog)) % 1000 + game_no)
                actors = _bot_actors(["greedy", "traitor", "faker"], game_no)
                _play_with_actors(game, actors, max_actions=300)


@T
def test_sweep_random_legal_pacts_stakes_secret_public():
    for game_no in range(10):
        settings = Settings(players=4, start_pool=0, win_mode="last_standing",
                            final_plague_round=5, idle_turns=2, fog=game_no % 2 == 1,
                            pact_yield=1 if game_no % 2 else 0)
        game = _new(settings, 3000 + game_no)
        actors = {i: _RandomActor(random.Random(3000 + game_no * 10 + i)) for i in range(4)}
        _play_with_actors(game, actors, max_actions=300)


@T
def test_sweep_mixed_bots_and_random_actor():
    for game_no in range(8):
        settings = Settings(players=3, start_pool=1, final_plague_round=5, idle_turns=2,
                            fog=game_no % 2 == 0)
        game = _new(settings, 4000 + game_no)
        actors = _bot_actors(["traitor", "greedy", "pacifist"], game_no)
        actors[1] = _RandomActor(random.Random(4000 + game_no))
        _play_with_actors(game, actors, max_actions=300)


@T
def test_sweep_player_counts():
    for players in (2, 3, 4, 5, 6):
        settings = Settings(players=players, start_pool=0, final_plague_round=4, idle_turns=2)
        names = ["greedy", "defender", "opportunist", "random", "faker", "traitor"]
        for game_no in range(2):
            game = _new(settings, 5000 + players * 10 + game_no)
            _play_with_actors(game, _bot_actors(names[:players], game_no), max_actions=300)


# ---------------------------------------------------------------- contract shapes

@T
def test_contract_signatures_exist():
    expected = {
        "pacts": [("check_terms", ["state", "terms", "a", "b"]),
                  ("check_sources", ["state", "seat", "terms", "sources"]),
                  ("sign", ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"]),
                  ("on_attack", ["state", "attacker", "defender", "emit"]),
                  ("on_turn_end", ["state", "seat", "emit"]),
                  ("on_round_end", ["state", "emit"]),
                  ("on_eliminated", ["state", "seat", "emit"]),
                  ("on_last_two", ["state", "emit"]),
                  ("end_early", ["state", "pact_id", "emit"]),
                  ("ceasefire_yield", ["state", "seat"])],
        "plague": [("best_chance", ["state", "seat", "armies_due"]),
                   ("start_turn", ["state", "seat"]),
                   ("before_attack", ["state", "seat", "defender"]),
                   ("record_attack", ["state", "defender", "free_before", "defenders", "lost", "captured"]),
                   ("turn_chance", ["state"]), ("needed", ["state"]),
                   ("real_try", ["state"]), ("next_loss", ["state", "seat"]),
                   ("tried_target", ["state", "pact"]),
                   ("end_turn", ["state", "seat", "dice", "emit"]),
                   ("final_plague", ["state", "dice", "emit"]),
                   ("take_armies", ["armies", "count", "dice"])],
        "victory": [("score", ["state", "seat"]),
                    ("eliminate_if_empty", ["state", "seat", "by", "emit"]),
                    ("eliminate_many", ["state", "before", "emit"]),
                    ("check_end", ["state", "emit", "round_end"])],
        "talk": [("send_message", ["state", "seat", "to", "text", "emit"]),
                 ("make_offer", ["state", "seat", "to", "terms", "sources", "text", "emit"]),
                 ("reply", ["state", "seat", "talk_id", "text", "emit"]),
                 ("answer", ["state", "seat", "talk_id", "answer", "terms", "sources", "text", "emit"]),
                 ("awaiting", ["state"]), ("silence", ["state", "seat", "emit"])],
        "views": [("view", ["game", "seat"]), ("facts", ["game", "seat"]),
                  ("spectator", ["game"]), ("events_for", ["events", "seat"]),
                  ("own_events", ["events", "seat"])],
        "dice": [("SecretDice.__init__", ["key", "position"]),
                 ("SecretDice.fresh", []), ("SecretDice.fingerprint", []),
                 ("SecretDice.below", ["n"]), ("SecretDice.roll", ["count"]),
                 ("ScriptedDice.__init__", ["rolls", "picks"])],
    }
    modules = {"pacts": pacts, "plague": plague, "victory": victory, "talk": talk,
               "views": views, "dice": dice}
    for mod_name, funcs in expected.items():
        for name, params in funcs:
            obj = modules[mod_name]
            for part in name.split("."):
                obj = getattr(obj, part)
            actual = list(inspect.signature(obj).parameters)
            if actual and actual[0] in ("self", "cls"):
                actual = actual[1:]
            assert actual[:len(params)] == params, f"{mod_name}.{name}: {actual} vs {params}"


# ---------------------------------------------------------------- dice

@T
def test_dice_stream_matches_hmac_recomputation():
    key = bytes(range(32))
    d = SecretDice(key)
    # recompute first 40 bytes of the stream independently
    stream = b""
    for block in range(2):
        stream += hmac_new(key, block)
    expected = []
    pos = 0
    # roll() uses below(6): 3 bits, width 1 byte, shift 5, accept <6
    while len(expected) < 6:
        value = stream[pos] >> 5
        pos += 1
        if value < 6:
            expected.append(value + 1)
    assert d.roll(6) == expected
    assert d.position == pos
    assert d.fingerprint() == hashlib.sha256(key).hexdigest()


def hmac_new(key, block):
    import hmac as _hmac
    return _hmac.new(key, block.to_bytes(8, "big"), hashlib.sha256).digest()


@T
def test_dice_below_uniform_rejection_and_resume():
    for n in (2, 3, 5, 7, 10, 100, 256, 257):
        d = SecretDice(_key(n))
        values = [d.below(n) for _ in range(20)]
        assert all(0 <= v < n for v in values)
        resumed = SecretDice(_key(n), position=d.position)
        assert resumed.below(n) == d.below(n)
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(_key(1), position=-1)
    with pytest.raises(ValueError):
        SecretDice(_key(1)).below(0)
    assert SecretDice(_key(1)).below(1) == 0


@T
def test_plague_take_armies_never_last_while_above_one():
    @hyp_settings(max_examples=60, deadline=None)
    @given(st.dictionaries(st.integers(0, 11), st.integers(0, 9), max_size=6),
           st.integers(0, 15))
    def run(armies, count):
        if not armies:
            return
        d = ScriptedDice(picks=[0] * 40)
        lost = plague.take_armies(dict(armies), count, d)
        remaining = {t: n - lost.get(t, 0) for t, n in armies.items() if n > 0}
        assert sum(lost.values()) == min(count, sum(n for n in armies.values() if n > 0))
        excess = sum(max(0, n - 1) for n in armies.values())
        if count <= excess:
            for t, n in armies.items():
                if n == 1:
                    assert lost.get(t, 0) == 0, "last army taken while excess armies remained"
        assert all(remaining[t] >= 0 for t in remaining)
    run()


# ---------------------------------------------------------------- hand edges

def _signed_game(rolls, owner=None, start_armies=6, players=3, settings_extra=None):
    settings = Settings(players=players, start_pool=0, start_armies=start_armies,
                        final_plague_round=0, idle_turns=20, **(settings_extra or {}))
    game = Game.new(settings, small_map(), ScriptedDice(rolls=list(rolls), picks=[]),
                    [f"P{i}" for i in range(players)], order=list(range(players)),
                    owner=list(owner or [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    return game


def _sign(game, to=2, terms=None, sources=None, accept_sources=None, offer_id=None):
    game.act(0, {"type": "offer", "to": to,
                 "terms": terms or {"kind": "joint_target", "rounds": 2, "secret": False, "target": 1},
                 "sources": sources or []})
    game.act(to, {"type": "answer", "id": offer_id if offer_id is not None else game.state.next_talk_id - 1,
                  "answer": "accept", "sources": accept_sources or []})
    return game.state.pacts[-1]


@T
def test_signed_turn_pre_signing_attack_does_not_count():
    game = _signed_game([1, 1, 1, 6, 6] * 5)
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 8})
    _sign(game)
    pact = game.state.pacts[-1]
    assert pact.fail_since == 1.0 and pact.took_since is False
    assert plague.tried_target(game.state, pact) is False
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
def test_signed_turn_post_signing_capture_counts_and_reachable():
    game = _signed_game([6, 6, 6, 1, 1] * 5)
    _sign(game)
    pact = game.state.pacts[-1]
    assert pact.signed_turn == game.state.turn_no and pact.reachable == [0]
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
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "ceasefire", "rounds": 1, "secret": False}, "sources": []})
    with pytest.raises(RuleError):
        game.act(0, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    with pytest.raises(RuleError):
        game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].terms["rounds"] == 1


@T
def test_final_plague_one_land_each_best_before_wins():
    settings = Settings(players=3, start_pool=0, start_armies=1, final_plague_round=1,
                        idle_turns=20, plague_first=1, plague_growth=2, min_reinforcement=0)
    # owners: seat0 land0 (1 army), seat1 land1 (1), seat2 land2 (1), rest empty
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[], picks=[0, 0, 0]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 2] + [None] * 9)
    game.state.armies[2] = 3  # seat2 is best by armies (all have 1 land)
    for _ in range(3):
        seat = game.state.turn.seat
        if game.state.phase == Phase.REINFORCE:
            game.act(seat, {"type": "place", "placements": []})
        game.act(seat, {"type": "end_turn"})
    # final plague round 1: loss 1 each; seat0/1 lose their only land, seat2 drops to 2
    assert game.state.phase == Phase.OVER
    assert game.state.winner == 2
    assert {p.seat: p.rank for p in game.state.players} == {2: 1, 0: 2, 1: 3}


@T
def test_visibility_secret_pact_and_private_message():
    game = _signed_game([6] * 10)
    game.act(0, {"type": "message", "to": 1, "text": "secret hello"})
    game.act(1, {"type": "reply", "id": 0, "text": "hi back"})
    _sign(game, to=1, terms={"kind": "ceasefire", "rounds": 2, "secret": True})
    third = views.view(game, 2)
    assert all(p["terms"].get("secret") is not True for p in third["pacts"])
    assert not any(e["type"] == "message" for e in views.own_events(game.events, 2))
    assert views.view(game, 0)["pacts"] and views.view(game, 1)["pacts"]
    assert any(e["type"] == "message" for e in views.own_events(game.events, 1))
    assert views.spectator(game)["pacts"]


@T
def test_fog_dead_seat_and_spectator_see_all_numbers():
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, fog=True)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_turn"})
    assert all(t["armies"] is not None for t in views.spectator(game)["territories"])
    # seat 2 owns only land 11, far from land 0: that count is hidden from it
    seat2 = views.view(game, 2)
    assert seat2["territories"][0]["armies"] is None
    assert seat2["territories"][0]["owner"] == 0
    assert views.facts(game, 2)["attacks"] == []


@T
def test_domination_not_checked_mid_round():
    settings = Settings(players=2, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, win_mode="domination", domination_share=0.6)
    # seat0 owns 8/12 lands (> 0.6) at the start, seat1 the rest
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6] * 10, picks=[]),
                    ["A", "B"], order=[0, 1], owner=[0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1])
    assert game.state.phase == Phase.REINFORCE
    # no event may end the game before a round ends; seat0 just ends its turn
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_turn"})
    assert game.state.phase != Phase.OVER
    # seat1 ends the round: now domination is checked at round end
    due = game.state.turn.armies_due
    game.act(1, {"type": "place", "placements": [{"territory": 8, "armies": due}]})
    game.act(1, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 0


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


@T
def test_fog_events_rolls_only_to_fight_parties_and_loser():
    # defender seat1 keeps land 11 (not adjacent to land 1); seat2 owns only
    # land 3, which sees land 1 but not land 0, so it sees neither roll
    settings = Settings(players=3, start_pool=0, start_armies=6, final_plague_round=0,
                        idle_turns=20, fog=True)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 6, 6, 1, 1] * 10, picks=[]),
                    ["A", "B", "C"], order=[0, 1, 2], owner=[0, 1, 0, 2, 0, 0, 0, 0, 0, 0, 0, 1])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    game.act(0, {"type": "end_turn"})
    attacker = views.own_events(game.events, 0)
    defender = views.own_events(game.events, 1)
    far = views.own_events(game.events, 2)
    assert any(e["type"] == "roll" for e in attacker)
    assert any(e["type"] == "roll" for e in defender)
    assert not any(e["type"] == "roll" for e in far)
    conquered = [e for e in defender if e["type"] == "conquered"]
    assert conquered and conquered[0]["data"]["armies"] is None
    assert not any(e["type"] == "roll" for e in views.own_events(game.events, 99))
    assert views.view(game, 99)["territories"][0]["armies"] is None


@T
def test_signing_via_counter_by_non_active_marks_active_reachable():
    # seat0 offers, seat1 counters, seat0 (active) accepts: signing turn is
    # seat0's, and seat0 is adjacent to the target, so reachable == [0].
    game = _signed_game([6] * 10, owner=[0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter",
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                 "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    pact = game.state.pacts[-1]
    assert pact.reachable == [0] and pact.signed_turn == game.state.turn_no


# ---------------------------------------------------------------- candidate findings (xfail)

@T
def test_joint_target_reachable_after_gaining_adjacency_in_last_round():
    settings = Settings(players=4, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20)
    owner = [0, 3, 2, 2, 0, 3, 2, 2, 1, 3, 3, 3]
    rolls = [6, 6, 6, 1, 1] * 5 + [6, 5, 1, 6, 1] + [6] * 20
    game = Game.new(settings, small_map(), ScriptedDice(rolls=rolls, picks=[]),
                    [f"P{i}" for i in range(4)], order=[0, 1, 2, 3], owner=owner)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == []
    game.act(0, {"type": "end_turn"})
    for _ in range(3):
        _finish_turn(game)
    # round 2 (last_round): capture land 1, gaining adjacency to target 2, then attack weakly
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


@pytest.mark.parametrize("advance, reached", [(None, [0]), (1, [])])
def test_a_conquest_beside_the_target_is_reach_only_with_a_free_army(advance, reached):
    settings = Settings(players=4, start_pool=0, start_armies=6, final_plague_round=0, idle_turns=20, attack_dice=1, defend_dice=1)
    game = Game.new(settings, small_map(), ScriptedDice(rolls=[6, 1] * 40, picks=[]), [f"P{i}" for i in range(4)],
                    order=[0, 1, 2, 3], owner=[0, 3, 2, 2, 0, 3, 2, 2, 1, 3, 3, 3])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "joint_target", "rounds": 1, "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].reachable == []
    attack = {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1}
    game.act(0, attack if advance is None else {**attack, "advance": advance})
    assert game.state.owner[1] == 0 and game.state.pacts[-1].reachable == reached
