"""Attack round 20, part A: rules. Second-reader tests; no src/ changes.

Referee is written from docs/PLAN.md section 2 / docs/CONTRACTS.md, not
copied from src/: a shadow board driven only by the event stream, with its
own dice-outcome enumeration for capture chances, its own reinforcement /
region / idle / plague / ranking arithmetic.  Hand tests cover the named
edges.  Every test is timeout(30) and kept well under 3 s.
"""
from __future__ import annotations

import hashlib
import itertools
import math
import random
import threading
from functools import lru_cache

import pytest

from pactbreaker import bots, odds, pacts, plague, talk, victory, views
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.settings import make as make_settings
from pactbreaker.worldmap import small_map

from tests.helpers import Recorder, make_state

T = pytest.mark.timeout(30)


# ---------------------------------------------------------------- referee odds

@lru_cache(maxsize=None)
def _roll_dist(ad: int, dd: int) -> tuple:
    acc: dict[tuple[int, int], int] = {}
    total = 6 ** (ad + dd)
    for roll in itertools.product(range(1, 7), repeat=ad + dd):
        a = sorted(roll[:ad], reverse=True)
        d = sorted(roll[ad:], reverse=True)
        wins = sum(1 for x, y in zip(a, d) if x > y)
        k = min(ad, dd)
        acc[(k - wins, wins)] = acc.get((k - wins, wins), 0) + 1
    return tuple(sorted((key, count / total) for key, count in acc.items()))


@lru_cache(maxsize=None)
def _cap(a: int, d: int, rem: int, ad: int, dd: int) -> float:
    # rem < 0 = fight to the end; otherwise stop once `rem` more losses would be reached
    if d <= 0:
        return 1.0
    if a <= 0 or (rem >= 0 and rem <= 0):
        return 0.0
    total = 0.0
    for (al, dl), p in _roll_dist(min(ad, a), min(dd, d)):
        if d - dl <= 0:
            total += p
        elif rem >= 0 and al >= rem:
            continue
        else:
            total += p * _cap(a - al, d - dl, -1 if rem < 0 else rem - al, ad, dd)
    return total


def ref_capture(free: int, defenders: int, max_loss=None, ad: int = 3, dd: int = 2) -> float:
    if defenders <= 0:
        return 1.0
    if free <= 0 or (max_loss is not None and max_loss <= 0):
        return 0.0
    return _cap(free, defenders, -1 if max_loss is None else max_loss, ad, dd)


def ref_score(owner, world, seat) -> int:
    owned = [t for t, o in enumerate(owner) if o == seat]
    total = len(owned)
    for region in world.regions:
        members = [t.id for t in world.territories if t.region == region.id]
        if members and all(owner[t] == seat for t in members):
            total += math.ceil(len(members) / 2)
    return total


def _has_uncollected(state, seat) -> bool:
    return any(p.status == "active" and not p.collected and seat in (p.a, p.b)
               for p in state.pacts)


class Referee:
    def __init__(self, settings, world, nplayers):
        self.settings = settings
        self.world = world
        self.n = nplayers
        self.owner = None
        self.armies = None
        self.alive = set(range(nplayers))
        self.expected_no = 1
        self.idle_streak = {s: 0 for s in range(nplayers)}
        self.plague_level = {s: 0 for s in range(nplayers)}
        self.turn_seat = None
        self.due = 0
        self.best_chance = 0.0
        self.fail_prod = 1.0
        self.turn_captured = False
        self.attack = None
        self.conquered_seen = False
        self.roll_lost = 0
        self.roll_killed = 0
        self.last_attack_count = 0
        self.free_before_attack = None
        self.defenders_before_attack = None
        self.pact_terms = {}
        self.pact_parties = {}
        self.fingerprint = None
        self.pending_batch = None  # expected eliminated seats, in order
        self.pending_batch_ranks = {}
        self.last_final_before = None

    # -- helpers ---------------------------------------------------------
    def _real_try(self) -> bool:
        need = self.settings.effort_share * self.best_chance
        if self.turn_captured:
            return True
        return need > 0 and (1.0 - self.fail_prod) >= need

    def _next_loss(self, seat) -> int:
        if not self.settings.black_death:
            return 0
        return int(self.settings.plague_first * (self.settings.plague_growth ** self.plague_level[seat]))

    def _best_chance(self, seat, due) -> float:
        best = 0.0
        for tid in [t for t, o in enumerate(self.owner) if o == seat]:
            for nb in self.world.neighbours(tid):
                if self.owner[nb] == seat:
                    continue
                defenders = 0 if self.owner[nb] is None else self.armies[nb]
                free = max(0, self.armies[tid] - 1) + due
                best = max(best, ref_capture(free, defenders, None,
                                              self.settings.attack_dice, self.settings.defend_dice))
        return best

    def _apply_losses(self, territories):
        for t, n in territories:
            assert n >= 1, territories
            assert self.armies[t] >= n, (t, n, self.armies)
            self.armies[t] -= n

    # -- event stream ------------------------------------------------------
    def process(self, events, game):
        for e in events:
            assert e["no"] == self.expected_no, (e, self.expected_no)
            self.expected_no += 1
            kind, d = e["type"], e["data"]
            if kind == "game_started":
                self.owner = list(d["owner"])
                self.armies = list(d["armies"])
                self.fingerprint = d.get("fingerprint")
                for seat, army in enumerate(self.armies):
                    if self.owner[seat] is None:
                        assert army == 0
            elif kind == "turn_started":
                self.turn_seat = e["seat"]
                self.due = d["armies_due"]
                self.best_chance = d["best_chance"]
                self.fail_prod = 1.0
                self.turn_captured = False
                self.attack = None
                self.signed_this_turn = False
                if self.pending_batch is not None and not self.pending_batch:
                    self.pending_batch = None
            elif kind == "placed":
                assert e["seat"] == self.turn_seat
                assert sum(p["armies"] for p in d["placements"]) == self.due, (d, self.due)
                seen = set()
                for p in d["placements"]:
                    assert p["territory"] not in seen and p["armies"] >= 1
                    assert self.owner[p["territory"]] == e["seat"]
                    seen.add(p["territory"])
                    self.armies[p["territory"]] += p["armies"]
            elif kind == "attack_started":
                assert d["from"] in self.world.neighbours(d["to"]) or d["to"] in self.world.neighbours(d["from"])
                assert self.owner[d["from"]] == e["seat"]
                assert self.owner[d["to"]] == d["defender"]
                assert self.armies[d["from"]] == d["armies"] and self.armies[d["to"]] == d["defenders"]
                assert d["armies"] >= 2 or d["armies"] >= 1
                self.attack = dict(d)
                self.conquered_seen = False
                self.roll_lost = self.roll_killed = 0
                self.free_before_attack = max(0, self.armies[d["from"]] - 1)
                self.defenders_before_attack = d["defenders"]
            elif kind == "roll":
                assert self.attack and d["from"] == self.attack["from"] and d["to"] == self.attack["to"]
                assert d["attack"] == sorted(d["attack"], reverse=True)
                assert d["defend"] == sorted(d["defend"], reverse=True)
                assert all(1 <= x <= 6 for x in d["attack"] + d["defend"])
                assert len(d["attack"]) <= self.settings.attack_dice
                assert len(d["defend"]) <= self.settings.defend_dice
                assert len(d["defend"]) <= self.armies[d["to"]]
                if not self.signed_this_turn:
                    assert len(d["attack"]) <= max(0, self.armies[d["from"]] - 1)
                wins = sum(1 for x, y in zip(d["attack"], d["defend"]) if x > y)
                k = min(len(d["attack"]), len(d["defend"]))
                assert d["defend_loss"] == wins and d["attack_loss"] == k - wins, d
                self.last_attack_count = len(d["attack"])
                self.roll_lost += d["attack_loss"]
                self.roll_killed += d["defend_loss"]
                self.armies[d["from"]] -= d["attack_loss"]
                self.armies[d["to"]] -= d["defend_loss"]
            elif kind == "conquered":
                assert self.armies[d["to"]] == 0, (d, self.armies)
                assert d["previous_owner"] == (self.attack["defender"] if self.attack else None)
                if not self.signed_this_turn:
                    free_after = max(0, self.armies[d["from"]] - 1)
                    low = min(self.last_attack_count, free_after) if self.attack and self.attack["defender"] is not None else 1
                    assert low <= d["armies"] <= free_after, (d, low, free_after)
                self.armies[d["from"]] -= d["armies"]
                self.armies[d["to"]] = d["armies"]
                assert self.armies[d["from"]] >= 1
                self.owner[d["to"]] = e["seat"]
                self.conquered_seen = True
            elif kind == "attack_ended":
                assert d["lost"] == self.roll_lost and d["killed"] == self.roll_killed, (d, self.roll_lost, self.roll_killed)
                assert d["captured"] == self.conquered_seen
                if d["captured"]:
                    self.turn_captured = True
                if not self.signed_this_turn and self.free_before_attack is not None:
                    if d["captured"]:
                        expected_chance = 1.0
                    elif d["lost"] == 0:
                        expected_chance = 0.0
                    elif self.defenders_before_attack <= 0:
                        expected_chance = 1.0
                    else:
                        expected_chance = ref_capture(self.free_before_attack, self.defenders_before_attack, d["lost"],
                                                       self.settings.attack_dice, self.settings.defend_dice)
                    assert abs(d["chance"] - expected_chance) < 1e-9, (d, expected_chance)
                self.fail_prod *= 1.0 - d["chance"]
                assert abs(d["turn_chance"] - (1.0 - self.fail_prod)) < 1e-9, d
                assert abs(d["needed"] - self.settings.effort_share * self.best_chance) < 1e-9, d
                assert d["real_try"] == (d["captured"] or self._real_try()), d
                self.attack = None
            elif kind == "moved":
                assert self.owner[d["from"]] == e["seat"] and self.owner[d["to"]] == e["seat"]
                assert d["from"] != d["to"] and d["armies"] >= 1
                if not self.signed_this_turn:
                    assert d["armies"] <= max(0, self.armies[d["from"]] - 1)
                # path through own territories
                seen, queue, ok = {d["from"]}, [d["from"]], False
                while queue and not ok:
                    cur = queue.pop(0)
                    for nb in self.world.neighbours(cur):
                        if nb == d["to"]:
                            ok = True
                        elif self.owner[nb] == e["seat"] and nb not in seen:
                            seen.add(nb); queue.append(nb)
                assert ok, d
                self.armies[d["from"]] -= d["armies"]
                self.armies[d["to"]] += d["armies"]
            elif kind == "armies_left":
                for t, n in d["territories"]:
                    assert self.owner[t] == d["seat"] and n >= 1
                    self.armies[t] -= n
                    assert self.armies[t] >= 1, (d, self.armies)
            elif kind == "black_death":
                assert self.settings.black_death and (self.settings.final_plague_round == 0 or e["round"] < self.settings.final_plague_round)
                assert d["loss"] == sum(n for _t, n in d["territories"])
                expected_idle = self.idle_streak[d["seat"]] + (0 if self._real_try() else 1)
                assert expected_idle >= self.settings.idle_turns, (d, expected_idle)
                emptied = sorted(t for t, n in d["territories"] if self.armies[t] == n)
                assert d["emptied"] == emptied, (d, emptied)
                self._apply_losses(d["territories"])
                for t in d["emptied"]:
                    self.owner[t] = None
                if d["loss"] > 0:
                    self.plague_level[d["seat"]] += 1
            elif kind == "turn_ended":
                real = self._real_try()
                expected = 0 if real else self.idle_streak[e["seat"]] + 1
                assert d["idle"] == (not real) and d["idle_streak"] == expected, (d, real, expected)
                assert d["next_loss"] == self._next_loss(e["seat"]), (d, self.plague_level)
                self.idle_streak[e["seat"]] = expected
            elif kind == "final_plague":
                assert self.settings.final_plague_round and self.settings.final_plague_round <= d["round"]
                first = self.settings.final_plague_round
                base = int(self.settings.plague_first * (self.settings.plague_growth ** (d["round"] - first)))
                before_owner, before_armies = list(self.owner), list(self.armies)
                alive_before = sorted(self.alive)
                self.last_final_before = {s: (sum(1 for o in before_owner if o == s),
                                               sum(a for o, a in zip(before_owner, before_armies) if o == s))
                                           for s in alive_before}
                expected_losses = {}
                would_be = {}
                for s in alive_before:
                    wb = self._next_loss(s) if (self.settings.black_death and self.idle_streak[s] >= self.settings.idle_turns) else 0
                    would_be[s] = wb
                    total = self.last_final_before[s][1]
                    expected_losses[s] = min(max(base, wb), total)
                got = {int(k): v for k, v in d["losses"].items()}
                assert got == expected_losses, (got, expected_losses)
                per_seat = {}
                for t, n in d["territories"]:
                    per_seat[before_owner[t]] = per_seat.get(before_owner[t], 0) + n
                assert per_seat == {s: v for s, v in expected_losses.items() if v > 0}, (per_seat, expected_losses)
                emptied = sorted(t for t, n in d["territories"] if before_armies[t] == n)
                assert d["emptied"] == emptied
                assert d["territories"] == sorted(d["territories"])
                self._apply_losses(d["territories"])
                for t in d["emptied"]:
                    self.owner[t] = None
                for s in alive_before:
                    if would_be[s] > 0 and expected_losses[s] > 0:
                        self.plague_level[s] += 1
                dead = [s for s in alive_before if not any(o == s for o in self.owner)]
                if len(dead) == len(alive_before) and dead:
                    winner = sorted(dead, key=lambda s: (-self.last_final_before[s][0], -self.last_final_before[s][1], s))[0]
                    self.pending_batch = [s for s in sorted(dead, key=lambda s: (-self.last_final_before[s][0], -self.last_final_before[s][1], s)) if s != winner]
                    for i, s in enumerate(self.pending_batch):
                        self.pending_batch_ranks[s] = len(alive_before) - len(self.pending_batch) + 1 + i
                elif dead:
                    ordered = sorted(dead, key=lambda s: (-self.last_final_before[s][0], -self.last_final_before[s][1], s))
                    self.pending_batch = ordered
                    for i, s in enumerate(ordered):
                        self.pending_batch_ranks[s] = len(alive_before) - len(dead) + 1 + i
            elif kind == "eliminated":
                assert d["seat"] in self.alive and not any(o == d["seat"] for o in self.owner)
                self.alive.discard(d["seat"])
                if self.pending_batch:
                    assert self.pending_batch[0] == d["seat"], (d, self.pending_batch)
                    assert d["rank"] == self.pending_batch_ranks[d["seat"]], (d, self.pending_batch_ranks)
                    self.pending_batch.pop(0)
                else:
                    assert d["rank"] == len(self.alive) + 1, d
            elif kind == "pact_signed":
                self.signed_this_turn = True
                self.pact_terms[d["pact_id"]] = d["terms"]
                self.pact_parties[d["pact_id"]] = (d["a"], d["b"])
                if d["terms"].get("kind") != "end_pact":
                    assert d["terms"]["rounds"] >= 1
                if d["terms"].get("secret"):
                    assert set(e["visible_to"]) == {d["a"], d["b"]}, e
                else:
                    assert e["visible_to"] is None, e
            elif kind == "pact_ended":
                assert d["reason"] in ("time", "agreed", "replaced", "last_two", "eliminated")
                assert set(d["kept"]) <= set(self.pact_parties.get(d["pact_id"], ())), d
                if self.pact_terms.get(d["pact_id"], {}).get("secret"):
                    assert set(e["visible_to"]) == set(self.pact_parties[d["pact_id"]]), e
                else:
                    assert e["visible_to"] is None, e
            elif kind == "pact_conflict":
                assert isinstance(e["visible_to"], list) and len(e["visible_to"]) == 1
                assert d["pact_ids"] and all(isinstance(x, int) for x in d["pact_ids"])
            elif kind == "pact_broken":
                assert e["visible_to"] is None, e
                assert {d["by"], d["victim"]} == set(self.pact_parties.get(d["pact_id"], ())), d
                assert d["terms"] == self.pact_terms.get(d["pact_id"]), d
            elif kind in ("message", "offer", "answer", "reply"):
                if e["visible_to"] is None:
                    assert kind in ("message", "reply") or d.get("to") == "all"
                else:
                    assert set(e["visible_to"]) == {d["from"], d["to"]}, e
                if kind == "offer":
                    assert d["from"] != d["to"]
            elif kind == "talked":
                assert e["visible_to"] is None
            elif kind == "fallback":
                assert isinstance(d["reason"], str)
            elif kind == "round_ended":
                pass
            elif kind == "dice_revealed":
                assert self.fingerprint is None or d["fingerprint"] == self.fingerprint
                assert len(d.get("key", "")) == 64
            elif kind == "game_over":
                assert d["ranking"] and sorted(d["ranking"]) == list(range(self.n))
                assert (d["winner"] is None) or d["winner"] == d["ranking"][0]
                st = game.state
                assert st.phase == Phase.OVER and st.winner == d["winner"]
                assert [p.seat for p in sorted(st.players, key=lambda p: (p.rank, p.seat))] == d["ranking"]
                if len(st.alive()) == 1:
                    assert d["winner"] == st.alive()[0]
                elif d["winner"] is not None and st.settings.win_mode == "domination":
                    assert len(self.owner) and sum(1 for o in self.owner if o == d["winner"]) / len(self.owner) >= st.settings.domination_share - 1e-9
                    assert all(sum(1 for o in self.owner if o == d["winner"]) >= sum(1 for o in self.owner if o == s) for s in st.alive())
                elif d["winner"] is not None and st.settings.win_mode == "round_limit":
                    assert st.round >= st.settings.round_limit
                    scores = {s: ref_score(self.owner, self.world, s) for s in st.alive()}
                    assert scores[d["winner"]] == max(scores.values())
                else:
                    # a sole survivor from a final-plague batch, or no winner at all
                    assert d["winner"] is None or len(st.alive()) == 1
            else:
                raise AssertionError(f"unknown event {kind}")

    def after_batch(self, game):
        st = game.state
        assert self.owner == list(st.owner), (self.owner, st.owner)
        assert self.armies == list(st.armies), (self.armies, st.armies)
        for p in st.players:
            assert p.idle_streak == self.idle_streak[p.seat], (p, self.idle_streak)
            assert p.plague_level == self.plague_level[p.seat], (p, self.plague_level)
            if st.phase != Phase.OVER:
                assert p.alive == bool(st.owned(p.seat)), (p, st.owned(p.seat))
        for t in range(len(self.owner)):
            expected_reserved = 0
            if self.owner[t] is not None:
                for pact in st.pacts:
                    if pact.status == "active" and not pact.collected and pact.a in (pact.a, pact.b):
                        for part in (pact.stakes, pact.sweeteners):
                            expected_reserved += sum(n for tt, n in part.get(self.owner[t], ()) if tt == t)
            assert st.reserved(t) == expected_reserved, (t, st.reserved(t), expected_reserved)
        for pact in st.pacts:
            terms = pact.terms
            if terms.get("kind") != "end_pact" and "rounds" in terms:
                assert pact.last_round == pact.signed_round + terms["rounds"]
            assert pact.status in ("active", "ended", "broken", "void")
            assert (pact.broken_by is None) == (pact.status != "broken")
            for seat in (pact.a, pact.b):
                for part, key in ((pact.stakes, "stakes"), (pact.sweeteners, "sweeteners")):
                    promised = terms.get(key, {}).get(seat, 0)
                    total = sum(n for _t, n in part.get(seat, ()))
                    assert total <= promised, (pact, seat, key, total, promised)
                    assert all(isinstance(n, int) and n >= 1 for _t, n in part.get(seat, ()))
            # uncollected active pacts keep exactly the promised split
            if pact.status == "active" and not pact.collected:
                for seat in (pact.a, pact.b):
                    assert sum(n for _t, n in pact.stakes.get(seat, ())) == terms.get("stakes", {}).get(seat, 0)
                    assert sum(n for _t, n in pact.sweeteners.get(seat, ())) == terms.get("sweeteners", {}).get(seat, 0)
        for seat in range(self.n):
            assert victory.score(st, seat) == ref_score(self.owner, self.world, seat)
        if game.events and game.events[-1]["type"] == "turn_started":
            e = game.events[-1]
            assert st.turn.seat == e["seat"] and st.turn.armies_due == e["data"]["armies_due"]
            assert st.round == e["round"] and st.turn_no == e["turn_no"]
            if st.phase == Phase.PLACEMENT:
                pos = st.order.index(e["seat"])
                due = st.settings.start_pool * len([o for o in self.owner if o == e["seat"]]) + st.settings.late_bonus * pos
                if len(st.order) == 2 and pos == 0:
                    due -= st.settings.duel_handicap
                assert e["data"]["armies_due"] == max(0, due), (e, due)
            elif not _has_uncollected(st, e["seat"]):
                assert abs(e["data"]["best_chance"] - self._best_chance(e["seat"], e["data"]["armies_due"])) < 1e-9, e


# ---------------------------------------------------------------- drivers

def _key(seed: int) -> bytes:
    return hashlib.sha256(f"attack20-{seed}".encode()).digest()


def _place_all(game, seat, rng=None):
    due = game.state.turn.armies_due
    owned = game.state.owned(seat)
    if due <= 0 or not owned:
        return {"type": "place", "placements": []}
    if rng is not None and rng.random() < 0.5:
        choice = rng.choice(owned)
        return {"type": "place", "placements": [{"territory": choice, "armies": due}]}
    placed, left = {}, due
    for t in owned:
        if not left:
            break
        take = rng.randint(1, left) if rng else left
        placed[t] = take; left -= take
    if left:
        placed[owned[0]] += left
    return {"type": "place", "placements": [{"territory": t, "armies": n} for t, n in sorted(placed.items())]}


def _build_sources(game, seat, stake, sweet):
    need = stake + sweet
    if need <= 0:
        return []
    out, left = [], need
    for t in sorted(game.state.owned(seat), key=lambda t: (-game.state.armies[t], t)):
        cap = game.state.armies[t] - game.state.reserved(t) - 1
        if cap <= 0:
            continue
        take = min(cap, left)
        out.append({"territory": t, "armies": take}); left -= take
        if not left:
            break
    return out if not left else None


def _random_action(game, seat, rng):
    st = game.state
    if st.turn.open:
        entry = next((e for e in st.turn.open if e["to"] == seat), None)
        if entry is None:
            return {"type": "end_turn"}
        if entry["kind"] == "message":
            return {"type": "reply", "id": entry["id"], "text": rng.choice(["Understood.", None, "ok"])}
        terms = entry.get("terms") or {}
        if rng.random() < 0.35:
            return {"type": "answer", "id": entry["id"], "answer": "refuse"}
        sources = _build_sources(game, seat, terms.get("stakes", {}).get(seat, 0), terms.get("sweeteners", {}).get(seat, 0))
        if sources is None:
            return {"type": "answer", "id": entry["id"], "answer": "refuse"}
        return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": sources}
    if st.phase in (Phase.PLACEMENT, Phase.REINFORCE):
        if st.phase == Phase.REINFORCE and st.settings.pacts and rng.random() < 0.35:
            enemies = sorted({st.owner[nb] for t in st.owned(seat) for nb in st.world.neighbours(t)
                              if st.owner[nb] is not None and st.owner[nb] != seat and st.players[st.owner[nb]].alive})
            if enemies:
                other = rng.choice(enemies)
                kind = rng.choice(["ceasefire", "ceasefire", "ceasefire", "joint_target", "shared_border"])
                stake, sweet = rng.randint(0, 2), rng.randint(0, 1)
                if not (st.settings.stakes and st.settings.sweeteners):
                    stake, sweet = 0, 0
                if kind == "joint_target":
                    thirds = [s for s in st.alive() if s not in (seat, other)]
                    if thirds:
                        terms = {"kind": kind, "rounds": rng.randint(1, 3), "secret": bool(rng.random() < 0.5 and st.settings.secret_pacts),
                                 "stakes": {seat: stake, other: stake}, "sweeteners": {seat: sweet, other: sweet},
                                 "target": rng.choice(thirds)}
                        sources = _build_sources(game, seat, stake, sweet)
                        if sources is not None:
                            return {"type": "offer", "to": other, "terms": terms, "sources": sources, "text": ""}
                elif kind == "shared_border":
                    borders = [t for t in st.owned(seat) if any(st.owner[nb] == other for nb in st.world.neighbours(t))]
                    if borders:
                        terms = {"kind": kind, "rounds": 2, "secret": bool(rng.random() < 0.4 and st.settings.secret_pacts),
                                 "stakes": {seat: stake, other: stake}, "sweeteners": {seat: sweet, other: sweet},
                                 "max_armies": 3, "borders": borders[:2]}
                        sources = _build_sources(game, seat, stake, sweet)
                        if sources is not None:
                            return {"type": "offer", "to": other, "terms": terms, "sources": sources, "text": ""}
                else:
                    terms = {"kind": kind, "rounds": rng.randint(1, 3), "secret": bool(rng.random() < 0.5 and st.settings.secret_pacts),
                             "stakes": {seat: stake, other: stake}, "sweeteners": {seat: sweet, other: sweet}}
                    sources = _build_sources(game, seat, stake, sweet)
                    if sources is not None:
                        return {"type": "offer", "to": other, "terms": terms, "sources": sources, "text": ""}
        return _place_all(game, seat, rng)
    if st.phase == Phase.ATTACK:
        cands = game.attacks(seat)
        if cands and rng.random() < 0.75:
            c = rng.choice(cands)
            upper = max(1, game.state.armies[c["from"]] - 1)
            action = {"type": "attack", "from": c["from"], "to": c["to"], "stop_when_armies_left": rng.randint(1, upper)}
            if rng.random() < 0.3:
                action["advance"] = rng.randint(1, 4)
            return action
        return {"type": "end_attacks"}
    if st.phase == Phase.MOVE:
        pairs = [(f, t) for f in st.owned(seat) for t in st.world.neighbours(f)
                 if st.owner[t] == seat and st.free_armies(f) >= 1]
        if pairs and rng.random() < 0.6:
            f, t = rng.choice(pairs)
            return {"type": "move", "from": f, "to": t, "armies": rng.randint(1, st.free_armies(f))}
        return {"type": "end_turn"}
    return {"type": "end_turn"}


def play_refereed(settings, world, seed, *, bots_by_seat=None, random_driver=False, max_actions=400):
    rng = random.Random(1000 + seed)
    game = Game.new(settings, world, SecretDice(_key(seed)), [f"P{i}" for i in range(settings.players)])
    ref = Referee(settings, world, settings.players)
    ref.process(game.events, game)
    ref.after_batch(game)
    bot_instances = {seat: bots_by_seat[seat](seed + 17 * seat + 3) for seat in bots_by_seat} if bots_by_seat else {}
    for _ in range(max_actions):
        if game.state.phase == Phase.OVER:
            break
        waiting = game.awaiting()
        assert waiting, game.state
        seat = waiting[0]["seat"]
        before = len(game.events)
        action = _random_action(game, seat, rng) if random_driver else bot_instances[seat].act(game, seat)
        try:
            new_events = game.act(seat, action)
        except RuleError:
            # one rescue: bots/drivers can propose a stale action; the game must stay usable
            if game.state.turn.open and any(e["to"] == seat for e in game.state.turn.open):
                new_events = game.fallback(seat, "rescue")
            elif game.state.phase in (Phase.PLACEMENT, Phase.REINFORCE):
                new_events = game.act(seat, _place_all(game, seat, rng))
            elif game.state.phase == Phase.ATTACK:
                new_events = game.act(seat, {"type": "end_attacks"})
            else:
                new_events = game.act(seat, {"type": "end_turn"})
        ref.process(new_events, game)
        ref.after_batch(game)
    assert game.state.phase == Phase.OVER, f"game did not end in {max_actions} actions seed={seed}"
    assert game.events[-1]["type"] == "dice_revealed", game.events[-3:]
    return game


# ---------------------------------------------------------------- sweeps

@T
def test_sweep_bots_presets_and_win_modes():
    world = small_map()
    count = 0
    for preset, overrides in [
        ("quick", {"players": 2, "territories": 12, "regions": 3, "round_limit": 7, "final_plague_round": 0}),
        ("duel", {"players": 2, "territories": 12, "regions": 3, "final_plague_round": 5}),
        ("snake_pit", {"players": 3, "territories": 12, "regions": 3, "final_plague_round": 5}),
        ("pure_strategy", {"players": 3, "territories": 12, "regions": 3, "final_plague_round": 5}),
        ("standard", {"players": 4, "territories": 12, "regions": 3, "final_plague_round": 5}),
        ("campaign", {"players": 4, "territories": 12, "regions": 3, "final_plague_round": 5}),
    ]:
        settings = make_settings(preset, **overrides)
        for seed in range(8):
            bots_by_seat = {seat: bots.BOTS[name] for seat, name in enumerate(["greedy", "defender", "opportunist", "random"][:settings.players])}
            play_refereed(settings, world, seed * 11 + len(preset), bots_by_seat=bots_by_seat)
            count += 1
    assert count == 48


@T
def test_sweep_all_win_modes_fog_on_and_off():
    world = small_map()
    for win_mode in ("last_standing", "domination", "round_limit"):
        for fog in (False, True):
            settings = make_settings("standard", players=4, territories=12, regions=3, fog=fog,
                                     win_mode=win_mode, final_plague_round=6,
                                     round_limit=6 if win_mode == "round_limit" else 0,
                                     domination_share=0.6)
            for seed in range(12):
                play_refereed(settings, world, 100 + seed * 7 + (10 if fog else 0) + (30 if win_mode == "domination" else 0),
                              bots_by_seat={0: bots.GreedyBot, 1: bots.PacifistBot, 2: bots.FakerBot, 3: bots.TraitorBot})
    # 72 games


@T
def test_sweep_random_legal_moves_pacts_stakes_yield():
    world = small_map()
    for fog, yield_ in ((False, 2), (True, 2), (True, 0)):
        settings = make_settings("standard", players=4, territories=12, regions=3, fog=fog, pact_yield=yield_,
                                 final_plague_round=5, messages_per_turn=4, offers_per_pact=3)
        for seed in range(30):
            play_refereed(settings, world, 400 + seed * 13 + (50 if fog else 0) + yield_, random_driver=True)
    # 72 games


@T
def test_sweep_random_duels_and_no_pacts_no_plague():
    world = small_map()
    settings = make_settings("duel", players=2, territories=12, regions=3, final_plague_round=4)
    for seed in range(20):
        play_refereed(settings, world, 700 + seed, random_driver=True)
    settings = make_settings("pure_strategy", players=3, territories=12, regions=3, final_plague_round=4,
                             black_death=False)
    for seed in range(20):
        play_refereed(settings, world, 800 + seed, random_driver=True)
    # 40 games


@T
def test_sweep_pacifist_traitor_games_end():
    world = small_map()
    settings = make_settings("standard", players=3, territories=12, regions=3, final_plague_round=4, pact_yield=1)
    for seed in range(20):
        play_refereed(settings, world, 900 + seed, bots_by_seat={0: bots.PacifistBot, 1: bots.TraitorBot, 2: bots.GreedyBot})
    # 20 games; sweep total: 48 + 72 + 90 + 40 + 20 = 270 games.


# ---------------------------------------------------------------- hand edges

def _place_due(game, seat):
    return game.act(seat, _place_all(game, seat))


def _new_game(settings, owner, order, dice):
    return Game.new(settings, small_map(), dice, [f"P{i}" for i in range(len(order))], order=order, owner=owner)


@T
def test_pact_ends_in_knockout_turn_breaks_not_time():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    dice = ScriptedDice(rolls=[6, 6, 6, 1, 1] * 20, picks=[])
    game = _new_game(settings, [0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], dice)
    _place_due(game, 0)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {}, "sweeteners": {}}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert (game.state.pacts[0].signed_round, game.state.pacts[0].last_round) == (1, 2)
    game.act(0, {"type": "end_turn"})
    _place_due(game, 1); game.act(1, {"type": "end_turn"})
    _place_due(game, 2); game.act(2, {"type": "end_turn"})
    assert game.state.pacts[0].status == "active" and game.state.round == 2
    _place_due(game, 0)
    events = game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert [e["type"] for e in events].index("pact_broken") < [e["type"] for e in events].index("roll")
    assert game.state.pacts[0].status == "broken" and game.state.pacts[0].broken_by == 0
    assert game.state.players[1].alive is False and game.state.players[1].rank == 3
    assert game.state.players[0].pacts_broken == 1 and game.state.players[0].pacts_kept == 0


@T
def test_three_pacts_same_pair_only_same_kind_replaces():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 2, "borders": [1, 2]}, [], [], emit)
    pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 2}, [], [], emit)
    assert [p.status for p in state.pacts] == ["active"] * 3
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": True}, [], [], emit)
    assert [(p.terms["kind"], p.status) for p in state.pacts] == [
        ("ceasefire", "ended"), ("shared_border", "active"), ("joint_target", "active"), ("ceasefire", "active")]
    ended = [e for e in emit.events if e["type"] == "pact_ended" and e["data"]["pact_id"] == state.pacts[0].id]
    assert ended and ended[0]["data"]["reason"] == "agreed"  # public -> secret successor
    assert ended[0]["visible_to"] is None  # old pact was public


@T
def test_replacement_can_restake_same_uncollected_armies():
    # regression of round 19A finding 4
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies[0] = 5; state.armies[2] = 4
    emit = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 2, "1": 1}, "sweeteners": {"1": 1}},
               [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    new = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {"0": 2, "1": 1}, "sweeteners": {"1": 1}},
                     [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert new.status == "active" and new.stakes == {0: [[0, 2]], 1: [[2, 1]]}
    assert state.pacts[0].status == "ended"
    # old sweetener was paid at once: seat 1 territory lost 1, seat 0 got the reserve
    assert state.armies[2] == 3 and state.players[0].reserve == 1


@T
def test_stale_offer_accept_refused_open_stays():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies[0] = 5; state.armies[2] = 4
    state.turn.seat = 0
    emit = Recorder()
    talk.make_offer(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                                 "stakes": {"0": 2, "1": 1}, "sweeteners": {}}, [{"territory": 0, "armies": 2}], "", emit)
    state.armies[2] = 1  # acceptor's land worn down after the offer
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "accept", None, [{"territory": 2, "armies": 1}], None, emit)
    assert len(state.turn.open) == 1 and not state.pacts
    talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    assert not state.turn.open


@T
def test_open_talk_blocks_attack_and_failed_offer_changes_nothing():
    settings = Settings(players=3, start_pool=0, final_plague_round=0)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], ScriptedDice(rolls=[6, 6, 6, 1, 1] * 4, picks=[]))
    _place_due(game, 0)
    with pytest.raises(RuleError):
        game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": [{"territory": 2, "armies": 1}]})
    assert not game.events[-1]["type"] == "offer" and not game.state.pacts
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {}, "sweeteners": {}}, "sources": []})
    before = (list(game.state.armies), len(game.events))
    with pytest.raises(RuleError):
        game.act(0, {"type": "attack", "from": 0, "to": 4})
    assert (list(game.state.armies), len(game.events)) == before
    game.act(1, {"type": "answer", "id": 0, "answer": "refuse"})
    game.act(0, {"type": "attack", "from": 0, "to": 4, "stop_when_armies_left": 1})


@T
def test_last_army_rules_plague_attack_and_pact_collection():
    assert plague.take_armies({0: 2, 1: 1}, 1, ScriptedDice(picks=[0])) == {0: 1}
    assert plague.take_armies({0: 1, 1: 1}, 5, ScriptedDice(picks=[0, 0])) == {0: 1, 1: 1}
    # attack leaves at least one behind in the source, and captures only via dice
    settings = Settings(players=3, start_pool=0, final_plague_round=0, start_armies=5)
    game = _new_game(settings, [0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3, picks=[]))
    _place_due(game, 0)
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1, "advance": 1})
    assert game.state.owner[1] == 0 and game.state.armies[0] >= 1 and game.state.armies[1] >= 3  # advance clamped up to last roll
    # pact collection never empties a territory
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies[0] = 2
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {"0": 1}}, [{"territory": 0, "armies": 1}], [], emit)
    pacts.on_turn_end(state, 0, emit)
    assert pact.collected and state.armies[0] == 1


@T
def test_empty_land_capture_no_dice_and_advance_clamps():
    # A land emptied by the plague is owned by nobody; taking it needs no dice.
    # Build that state directly (the sweep covers the plague-emptied path).
    state = make_state([0, None, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    state.armies = [5, 0, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2]
    state.phase = Phase.ATTACK
    state.turn.seat = 0
    dice = SecretDice(b"K" * 32)
    game = Game(state, dice)
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1, "advance": 99})
    assert dice.position == 0 and game.state.owner[1] == 0
    assert game.state.armies[1] == 4 and game.state.armies[0] == 1  # advance clamped to all free


@T
def test_final_plague_one_land_each_fog_victims_see_it():
    settings = Settings(players=3, start_pool=1, final_plague_round=1, plague_first=10, idle_turns=2, fog=True)
    dice = ScriptedDice(rolls=[], picks=[0] * 40)
    game = _new_game(settings, [0, 1, 2, None, None, None, None, None, None, None, None, None], [0, 1, 2], dice)
    for seat in (0, 1, 2):
        game.act(seat, {"type": "place", "placements": [{"territory": seat, "armies": 1}]})
    for seat in (0, 1, 2):
        _place_due(game, seat); game.act(seat, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 0  # tie before: lowest seat
    assert [p.rank for p in game.state.players] == [1, 2, 3]
    raw = next(e for e in game.events if e["type"] == "final_plague")
    assert raw["data"]["emptied"] == [0, 1, 2] and set(raw["data"]["losses"].values()) == {6}
    for seat in range(3):
        seen = next(e for e in views.events_for(game.events, seat) if e["type"] == "final_plague")
        assert seen["data"]["territories"] == raw["data"]["territories"], seat


@T
def test_same_turn_ceasefire_break_with_stakes():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], ScriptedDice(rolls=[6, 6, 6, 1, 1] * 4, picks=[]))
    _place_due(game, 0)
    # seat 0 stakes 1 from territory 0 (5 armies after placing), seat 1 stakes 1 from territory 2
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    assert game.state.reserved(0) == 1 and game.state.reserved(2) == 1
    victim_armies_before = game.state.armies[2]
    events = game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    assert game.state.pacts[-1].status == "broken" and game.state.pacts[-1].broken_by == 0
    assert [e["type"] for e in events].index("pact_broken") < [e["type"] for e in events].index("roll")
    assert game.state.armies[2] == victim_armies_before  # victim's own stake lifted, not taken
    assert game.state.players[1].reserve >= 1  # breaker's stake held for the victim


@T
def test_shared_border_break_before_collection():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    state.armies = [5, 5, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2]
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 2, "borders": [1, 2],
                                   "stakes": {"0": 1}, "sweeteners": {}}, [{"territory": 0, "armies": 1}], [], emit)
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "broken" and pact.broken_by == 0 and state.armies[0] == 4


@T
def test_joint_target_settlements():
    # collected, one tried, one reachable breaker: breaker's stake goes to the tried partner
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                                   "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                      [{"territory": 0, "armies": 1}], [{"territory": 2, "armies": 1}], emit)
    pact.collected = True
    pact.stakes = {0: [[0, 1]], 1: [[2, 1]]}
    pact.tried, pact.reachable = [0], [0, 1]
    state.round = pact.last_round
    pacts.on_round_end(state, emit)
    assert pact.status == "broken" and pact.broken_by == 1
    assert state.players[0].reserve == 2 and state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 1
    # target eliminated: nobody breaks, tried seats are credited
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    pact = pacts.sign(state, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                      [], [], emit)
    pact.tried, pact.reachable = [0], [0, 1]
    state.owner = [t if t != 2 else 0 for t in state.owner]  # target 2 still owns others; remove all 2s
    state.owner = [0 if o == 2 else o for o in state.owner]
    pacts.on_eliminated(state, 2, emit)
    assert pact.status == "ended" and pact.broken_by is None and state.players[0].pacts_kept == 1


@T
def test_ceasefire_yield_rules():
    def base(round_):
        state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3, settings=Settings(players=3, pact_yield=2))
        state.round = round_
        return state
    state = base(1)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], Recorder())
    state.round = 2
    assert reinforcement(state, 0) >= 2 and reinforcement(state, 0) - reinforcement(base(2), 0) == 2
    secret = base(1)
    pacts.sign(secret, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": True}, [], [], Recorder())
    secret.round = 2
    assert reinforcement(secret, 0) == reinforcement(base(2), 0)
    same_round = base(1)
    pacts.sign(same_round, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], Recorder())
    assert reinforcement(same_round, 0) == reinforcement(base(1), 0)


@T
def test_reinforcement_independent_formula():
    # 4 territories, one complete region (size 4 -> bonus 2), divisor 3, min 3
    state = make_state([0, 0, 0, 0, 1, 1, 2, 2, 2, 2, 2, 2], seats=3, settings=Settings(players=3))
    assert reinforcement(state, 0) == max(3, 4 // 3) + 2
    state.round = 10  # escalation: 1 * ((10-10)//2 + 1) = 1
    assert reinforcement(state, 0) == max(3, 4 // 3) + 2 + 1
    state.round = 12
    assert reinforcement(state, 0) == max(3, 4 // 3) + 2 + 2


@T
def test_visibility_secret_pact_fog_reserve_and_facts():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, fog=True, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], ScriptedDice(rolls=[], picks=[]))
    _place_due(game, 0)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                                                    "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    third = views.view(game, 2)
    assert all(p["terms"].get("secret") is not True for p in third["pacts"])
    assert all("reserved" not in t for t, terr in zip(third["territories"], game.state.owner) if terr != 2)
    assert all(("reserve" in p) == (p["seat"] == 2) for p in third["players"])
    assert views.facts(game, 2)["pacts"] == []
    party = views.view(game, 0)
    assert any(p["terms"].get("secret") and "stakes" in p for p in party["pacts"])
    assert views.facts(game, 0)["pacts"]
    spec = views.spectator(game)
    assert any(p["terms"].get("secret") and "stakes" in p for p in spec["pacts"])
    assert spec["dice"] == {"fingerprint": game.dice.fingerprint()}  # no key
    assert all(t["armies"] is not None for t in spec["territories"])
    # fog: territory 3 touches only territories 2 and 7, neither owned by seat 2
    assert third["territories"][3]["armies"] is None
    # events: third seat never sees the secret pact_signed
    assert not any(e["type"] == "pact_signed" for e in views.events_for(game.events, 2))
    assert any(e["type"] == "pact_signed" for e in views.events_for(game.events, 0))
    assert any(e["type"] == "pact_signed" for e in views.events_for(game.events, None))


@T
def test_views_outsider_and_bad_seats():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, fog=True)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], SecretDice(b"K" * 32))
    outsider = views.view(game, 99)
    assert all(t["armies"] is None for t in outsider["territories"])
    assert all("reserved" not in t for t in outsider["territories"])
    with pytest.raises(ValueError):
        views.view(game, True)
    with pytest.raises(ValueError):
        views.view(game, 1.0)
    public_only = views.events_for(game.events, 1.0)
    assert public_only and all(e["visible_to"] is None for e in public_only)
    with pytest.raises(RuleError):
        views.facts(game, 99)


@T
def test_fog_conquered_and_black_death_victims_see_numbers():
    # conquered last land: regression of round 19A finding 1
    settings = Settings(players=3, start_pool=0, final_plague_round=0, fog=True)
    game = _new_game(settings, [0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    _place_due(game, 0)
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    seen = {e["type"]: e["data"] for e in views.events_for(game.events, 1)}
    assert seen["conquered"]["armies"] is not None and seen["attack_ended"]["lost"] is not None
    # black death empties the victim's only land: regression of round 19A finding 2
    settings = Settings(players=3, start_pool=1, final_plague_round=0, idle_turns=1, plague_first=6, fog=True)
    game = _new_game(settings, [0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(rolls=[], picks=[0] * 20))
    for seat in (0, 1, 2):
        _place_due(game, seat)
    _place_due(game, 0); game.act(0, {"type": "end_turn"})  # idle streak 1 -> loss 6 empties territory 0
    assert game.state.owner[0] is None
    seen = next(e for e in views.events_for(game.events, 0) if e["type"] == "black_death")
    assert seen["data"]["loss"] == 6 and seen["data"]["territories"] == [[0, 6]]


@T
def test_dice_replay_and_exhaustion_atomicity():
    a, b = SecretDice(b"K" * 32), SecretDice(b"K" * 32)
    assert a.roll(5) == b.roll(5) and a.position == b.position
    assert a.fingerprint() == hashlib.sha256(b"K" * 32).hexdigest()
    pos = a.position
    assert a.below(1) == 0 and a.position == pos  # no information, no stream consumed
    assert all(0 <= a.below(6) < 6 for _ in range(10))
    settings = Settings(players=3, start_pool=0, final_plague_round=0)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], ScriptedDice(rolls=[6], picks=[]))
    _place_due(game, 0)
    snap = (list(game.state.armies), len(game.events), list(game.dice._rolls))
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert (list(game.state.armies), len(game.events), list(game.dice._rolls)) == snap


@T
def test_odds_plan_table_and_edges():
    assert abs(odds.capture_chance(3, 2) - 0.656) < 0.001
    assert abs(odds.capture_chance(5, 2) - 0.890) < 0.001
    dist = odds.roll_distribution(3, 2)
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert abs(dist[(1, 1)] - 0.3358) < 0.001 and abs(dist[(0, 2)] - 0.3717) < 0.001
    assert odds.capture_chance(3, 0) == 1.0 and odds.capture_chance(0, 3) == 0.0
    assert odds.capture_chance(3, 3, max_loss=0) == 0.0
    assert odds.expected_losses(0, 3) == (0.0, 0.0)
    for free in range(9):
        for defenders in range(9):
            assert abs(odds.capture_chance(free, defenders) - ref_capture(free, defenders)) < 1e-9
            assert abs(odds.capture_chance(free, defenders, max_loss=2) - ref_capture(free, defenders, 2)) < 1e-9


@T
def test_odds_thread_safe():
    results = []
    def work():
        results.append(odds.capture_chance(20, 15))
    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads: t.start()
    for t in threads: t.join(timeout=10)
    assert len(results) == 4 and len(set(results)) == 1


@T
def test_talk_budgets_and_counter_costs():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                       settings=Settings(players=3, messages_per_turn=2, public_messages_per_turn=1, offers_per_pact=2))
    state.turn.seat = 0
    emit = Recorder()
    talk.send_message(state, 0, "all", "hello", emit)
    talk.reply(state, 1, 0, None, emit)
    talk.reply(state, 2, 0, None, emit)
    with pytest.raises(RuleError):
        talk.send_message(state, 0, "all", "again", emit)  # public limit
    talk.send_message(state, 0, 1, "private", emit)
    talk.reply(state, 1, 1, None, emit)
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 2, "third", emit)  # message limit
    # counters: offer (1), non-active counter (2, no message cost), active counter refused by offer limit
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3,
                       settings=Settings(players=3, messages_per_turn=10, public_messages_per_turn=5, offers_per_pact=2))
    state.turn.seat = 0
    talk.make_offer(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], "", Recorder())
    talk.answer(state, 1, 0, "counter", {"kind": "ceasefire", "rounds": 2, "secret": False}, [], "", Recorder())
    assert state.turn.messages == 1  # non-active counter costs no message
    with pytest.raises(RuleError):
        talk.answer(state, 0, 1, "counter", {"kind": "ceasefire", "rounds": 3, "secret": False}, [], "", Recorder())
    assert len(state.turn.open) == 1


@T
def test_plan_idle_example_losses():
    state = make_state([0, 0, 0, 0, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    state.armies = [10] * 12
    state.turn.seat = 0
    state.turn.best_chance = 1.0
    dice = SecretDice(b"K" * 32)
    def end_turn(captured=False):
        state.turn.fail_chance = 1.0
        state.turn.captured = captured
        state.turn.fail_by_target = {}
        before = sum(state.armies[t] for t in state.owned(0))
        emit = Recorder()
        plague.end_turn(state, 0, dice, emit)
        return before - sum(state.armies[t] for t in state.owned(0))
    assert end_turn() == 0 and state.players[0].idle_streak == 1
    assert end_turn() == 2 and state.players[0].idle_streak == 2
    assert end_turn() == 4
    assert end_turn(captured=True) == 0 and state.players[0].idle_streak == 0
    assert end_turn() == 0
    assert end_turn() == 8  # level remembered: 2 * 2**2


@T
def test_move_path_through_own_territories():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 1, 2, 2, 0, 1, 2, 2, 0, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    _place_due(game, 0)  # all 3 due on territory 0
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "move", "from": 0, "to": 8, "armies": 2})  # via own territory 4
    assert game.state.armies[0] >= 1 and game.state.armies[8] == 4
    # a move whose only path goes through enemy land is refused
    game2 = _new_game(settings, [0, 1, 2, 2, 1, 1, 2, 2, 0, 2, 2, 2], [0, 1, 2], SecretDice(b"K" * 32))
    _place_due(game2, 0)
    game2.act(0, {"type": "end_attacks"})
    with pytest.raises(RuleError):
        game2.act(0, {"type": "move", "from": 0, "to": 8, "armies": 1})


@T
def test_fallback_silence_and_idle_turn():
    settings = Settings(players=3, start_pool=0, final_plague_round=0)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], SecretDice(b"K" * 32))
    _place_due(game, 0)
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    game.fallback(1, "test")
    assert not game.state.turn.open
    game.fallback(0, "test")
    assert game.state.turn.seat != 0 and game.state.players[0].idle_streak == 1


@T
def test_end_pact_offer_agreed_returns_collected_stakes():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], SecretDice(b"K" * 32))
    _place_due(game, 0)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 1, "1": 1}, "sweeteners": {}},
                "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    game.act(0, {"type": "end_turn"})  # collects stakes
    assert game.state.pacts[-1].collected
    _place_due(game, 1); game.act(1, {"type": "end_turn"})
    _place_due(game, 2); game.act(2, {"type": "end_turn"})
    _place_due(game, 0)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": game.state.pacts[-1].id, "secret": False}, "sources": []})
    game.act(1, {"type": "answer", "id": game.state.next_talk_id - 1, "answer": "accept", "sources": []})
    assert game.state.pacts[-1].status == "ended"
    assert game.state.players[0].reserve == 1 and game.state.players[1].reserve == 1


@T
def test_pact_conflict_warns_only_the_conflicted_party():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False}, [], [], emit)
    pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 1}, [], [], emit)
    conflicts = [e for e in emit.events if e["type"] == "pact_conflict"]
    assert conflicts and all(e["visible_to"] == [0] for e in conflicts)


@T
def test_domination_and_round_limit_only_at_round_end():
    state = make_state([0] * 6 + [1] * 6, seats=2, settings=Settings(players=2, win_mode="domination", domination_share=0.5, final_plague_round=0))
    assert victory.check_end(state, Recorder(), round_end=False) is False
    assert victory.check_end(state, Recorder(), round_end=True) is True
    state = make_state([0] * 8 + [1] * 4, seats=2, settings=Settings(players=2, win_mode="round_limit", round_limit=1, final_plague_round=0))
    state.round = 1
    assert victory.check_end(state, Recorder(), round_end=False) is False
    assert victory.check_end(state, Recorder(), round_end=True) is True


@T
def test_odd_inputs_only_ruleerror_and_unchanged():
    settings = Settings(players=3, start_pool=0, final_plague_round=0)
    bad_reinforce = [
        None, [], {"type": 42}, {"type": "place"}, {"type": "place", "placements": [{"territory": True, "armies": 1}]},
        {"type": "place", "placements": [{"territory": 0, "armies": 1.5}]}, {"type": "place", "placements": [{"territory": 99, "armies": 1}]},
        {"type": "place", "placements": [{"territory": 2, "armies": 3}]}, {"type": "attack", "from": True, "to": 2},
        {"type": "attack", "from": 0, "to": 2, "advance": 0}, {"type": "message", "to": True, "text": "hi"},
        {"type": "message", "to": "all", "text": 42}, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": True}, "sources": []},
        {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": 1}, "sources": []},
        {"type": "offer", "to": 1, "terms": {"kind": "shared_border", "rounds": 1, "max_armies": 0, "borders": [1]}, "sources": []},
        {"type": "offer", "to": 1, "terms": {"kind": "joint_target", "rounds": 1, "target": True}, "sources": []},
        {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"99": 1}}, "sources": []},
        {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": 99}, "sources": []},
        {"type": "unknown_thing"}, {"type": "end_turn", "extra": 1},
    ]
    for action in bad_reinforce:
        game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], SecretDice(b"K" * 32))
        snap = (list(game.state.owner), list(game.state.armies), len(game.events), game.dice.position, game.state.phase)
        with pytest.raises(RuleError):
            game.act(0, action)
        assert (list(game.state.owner), list(game.state.armies), len(game.events), game.dice.position, game.state.phase) == snap, action
    for seat in (True, 1.0, 99, -1, "0"):
        game = _new_game(settings, [0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], [0, 1, 2], SecretDice(b"K" * 32))
        with pytest.raises(RuleError):
            game.act(seat, {"type": "end_turn"})


@T
def test_an_attack_earlier_in_the_signing_turn_does_not_count_for_a_joint_target():
    """Decided by the owner on 12-24: only attacks after the signing count."""
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 2, 2, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})  # against seat 1, before any pact
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                                                    "stakes": {}, "sweeteners": {}, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == []


@T
@pytest.mark.parametrize("before,rolls,tried", [
    (False, [6, 6, 6, 1, 1], [0]),  # signed first, then taken
    (True, [6, 6, 6, 1, 1, 6, 6, 6, 1, 1], [0]),  # one land before, another one after the signing
])
def test_attacks_after_the_signing_count_in_the_same_turn(before, rolls, tried):
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2], [0, 1, 2], ScriptedDice(rolls=rolls, picks=[]))
    due = game.state.turn.armies_due
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": due}]})
    at = 1

    def take(src):
        dst = next(n for n in game.state.world.neighbours(src) if game.state.owner[n] == 1)
        game.act(0, {"type": "attack", "from": src, "to": dst, "stop_when_armies_left": 1})
        assert game.state.owner[dst] == 0
        return dst

    if before:
        at = take(at)
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                                                    "stakes": {}, "sweeteners": {}, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    take(at)
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[-1].tried == tried


@T
def test_joint_target_target_eliminated_same_turn_after_signing_credits_attacker():
    settings = Settings(players=3, start_pool=0, final_plague_round=0, idle_turns=99)
    game = _new_game(settings, [0, 0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2], [0, 1, 2],
                     ScriptedDice(rolls=[6, 6, 6, 1, 1], picks=[]))
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "joint_target", "rounds": 3, "secret": False, "target": 1}, "sources": []})
    game.act(2, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
    pact = game.state.pacts[-1]
    assert pact.tried == [0] and pact.status == "ended" and pact.broken_by is None
    assert game.state.players[0].pacts_kept == 1 and game.state.players[1].alive is False


@T
def test_secret_pact_ids_unique_odd_and_per_pair():
    state = make_state([0, 0, 1, 1, 2, 2, 0, 1, 2, 0, 1, 2], seats=3)
    emit = Recorder()
    for a, b in [(0, 1), (0, 2), (1, 2), (0, 1), (1, 2), (0, 2)]:
        pact = pacts.sign(state, a, b, {"kind": "ceasefire", "rounds": 1, "secret": True}, [], [], emit)
        assert pact.id % 2 == 1
    ids = [p.id for p in state.pacts]
    assert len(ids) == len(set(ids)) == 6
    public = pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 1, "secret": False}, [], [], emit)
    assert public.id % 2 == 0 and public.id not in ids


@T
def test_eliminate_many_all_die_best_by_armies_wins():
    state = make_state([None] * 12, seats=3, settings=Settings(players=3))
    emit = Recorder()
    victory.eliminate_many(state, {0: (1, 3), 1: (1, 5), 2: (1, 4)}, emit)
    assert [(p.seat, p.alive, p.rank) for p in state.players] == [(0, False, 3), (1, True, 1), (2, False, 2)]
    assert [e["data"]["seat"] for e in emit.events] == [2, 0]


def test_hypothesis_take_armies_last_army_property():
    from hypothesis import given, settings as hp_settings
    from hypothesis import strategies as st
    @hp_settings(max_examples=40, deadline=None)
    @given(st.lists(st.integers(1, 4), min_size=1, max_size=4), st.integers(0, 8))
    def run(armies_list, count):
        armies = {i: n for i, n in enumerate(armies_list)}
        lost = plague.take_armies(dict(armies), count, ScriptedDice(picks=[0] * 30))
        assert sum(lost.values()) <= min(count, sum(armies.values()))
        assert all(lost.get(t, 0) <= n for t, n in armies.items())
        if any(lost.get(t, 0) > 0 for t, n in armies.items() if n == 1):
            # last armies are taken only once every territory is down to one
            assert all(n - lost.get(t, 0) <= 1 for t, n in armies.items())
    run()

