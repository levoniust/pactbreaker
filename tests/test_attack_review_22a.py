"""Attack review round 22, part A: rules. Independent referee, sweeps, hand edges.

The referee is written from docs/PLAN.md section 2 and docs/CONTRACTS.md without
copying src/pactbreaker: it rebuilds owners and armies from the event stream,
recomputes reinforcement, odds, idle / Black Death, reserved armies, scores,
pact kept/broken counters, reserves and winner/ranking its own way, and compares
after every act.  Two proven mistakes get strict xfail tests; everything else
passes on the current code.
"""
from __future__ import annotations

import hashlib
import inspect
import itertools
import math
import random
import threading
from collections import Counter, deque
from functools import lru_cache

import pytest

from pactbreaker import bots, odds, pacts, plague, settings as settings_mod, talk, victory, views
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.worldmap import small_map
from tests.helpers import Recorder, make_state

pytestmark = pytest.mark.timeout(30)


# ------------------------------------------------------------- own odds -----
def _dist(na: int, nd: int) -> Counter:
    acc = Counter()
    for roll in itertools.product(range(1, 7), repeat=na + nd):
        a, d = sorted(roll[:na], reverse=True), sorted(roll[na:], reverse=True)
        wins = sum(1 for x, y in zip(a, d) if x > y)
        acc[(min(na, nd) - wins, wins)] += 1
    return acc


@lru_cache(maxsize=None)
def _my_dist(na: int, nd: int) -> Counter:
    return _dist(na, nd)


@lru_cache(maxsize=None)
def _my_capture(attackers: int, defenders: int, max_loss, ad: int, dd: int) -> float:
    if defenders <= 0:
        return 1.0
    if attackers <= 0 or (max_loss is not None and max_loss <= 0):
        return 0.0
    return _my_rec(attackers, defenders, 0, max_loss, ad, dd)


@lru_cache(maxsize=None)
def _my_rec(a: int, d: int, lost: int, max_loss, ad: int, dd: int) -> float:
    if d <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if max_loss is not None and lost >= max_loss:
        return 0.0
    na, nd = min(ad, a), min(dd, d)
    dist = _my_dist(na, nd)
    total = 6 ** (na + nd)
    return sum(cnt / total * _my_rec(a - al, d - dl, lost + al, max_loss, ad, dd)
               for (al, dl), cnt in dist.items())


# --------------------------------------------------------------- referee -----
def _pact_snap(p):
    return {"status": p.status, "collected": p.collected, "a": p.a, "b": p.b,
            "stakes": {k: [list(x) for x in v] for k, v in p.stakes.items()},
            "sweeteners": {k: [list(x) for x in v] for k, v in p.sweeteners.items()}}


class Referee:
    def __init__(self, game):
        self.game = game
        self.settings = game.state.settings
        self.world = game.state.world
        self.owner = None
        self.armies = None
        self.alive = set(range(len(game.state.players)))
        self.idle = {p.seat: 0 for p in game.state.players}
        self.level = {p.seat: 0 for p in game.state.players}
        self.reserve = {p.seat: 0 for p in game.state.players}
        self.kept = {p.seat: 0 for p in game.state.players}
        self.broken = {p.seat: 0 for p in game.state.players}
        self.due = None
        self.best = 0.0
        self.fail = 1.0
        self.captured = False
        self.attack_open = None
        self.pending_take = Counter()
        self.final_expected = None
        self.last_pos = -1
        self.seen_reinforce = False

    # -- independent formulas --
    def _yield(self, seat):
        s = self.settings
        if not (isinstance(s.pact_yield, int) and not isinstance(s.pact_yield, bool) and 1 <= s.pact_yield <= 3):
            return 0
        if len(self.alive) <= 2 or not self.game.state.players[seat].alive:
            return 0
        partners = set()
        for p in self.game.state.pacts:
            if (p.status == "active" and p.terms.get("kind") == "ceasefire" and not p.terms.get("secret")
                    and seat in (p.a, p.b) and p.signed_round < self.game.state.round
                    and p.last_round >= self.game.state.round
                    and (p.b if p.a == seat else p.a) in self.alive):
                partners.add(p.b if p.a == seat else p.a)
        return s.pact_yield * len(partners)

    def _reinforcement(self, seat):
        s = self.settings
        owned = [t for t, o in enumerate(self.owner) if o == seat]
        due = max(s.min_reinforcement, len(owned) // s.territory_divisor) if s.territory_divisor > 0 else s.min_reinforcement
        for r in self.world.regions:
            mem = self.world.region_members(r.id)
            if mem and all(self.owner[t] == seat for t in mem):
                due += math.ceil(len(mem) / 2)
        if s.escalation_start > 0 and self.game.state.round >= s.escalation_start:
            every = s.escalation_every if s.escalation_every > 0 else 1
            due += s.escalation_amount * ((self.game.state.round - s.escalation_start) // every + 1)
        return due + self._yield(seat)

    def _pool_due(self, seat):
        s = self.settings
        pos = self.game.state.order.index(seat)
        due = s.start_pool * len([t for t, o in enumerate(self.owner) if o == seat]) + s.late_bonus * pos
        if len(self.game.state.order) == 2 and pos == 0:
            due -= s.duel_handicap
        return max(0, due)

    def _reserved_ind(self, tid):
        seat = self.owner[tid]
        total = 0
        for p in self.game.state.pacts:
            if p.status == "active" and not p.collected and seat in (p.a, p.b):
                for part in (p.stakes, p.sweeteners):
                    total += sum(n for t, n in part.get(seat, ()) if t == tid)
        return total

    def _best_chance(self, seat, due):
        s = self.settings
        best = 0.0
        for tid in [t for t, o in enumerate(self.owner) if o == seat]:
            for nb in self.world.neighbours(tid):
                if self.owner[nb] == seat:
                    continue
                free = max(0, self.armies[tid] - 1 - self._reserved_ind(tid)) + due
                best = max(best, _my_capture(free, self.armies[nb] if self.owner[nb] is not None else 0,
                                             None, s.attack_dice, s.defend_dice))
        return best

    def _next_loss(self, seat):
        s = self.settings
        return 0 if not s.black_death else int(s.plague_first * s.plague_growth ** self.level[seat])

    def _score(self, seat):
        total = len([t for t, o in enumerate(self.owner) if o == seat])
        for r in self.world.regions:
            mem = self.world.region_members(r.id)
            if mem and all(self.owner[t] == seat for t in mem):
                total += math.ceil(len(mem) / 2)
        return total

    # -- main entry --
    def check_batch(self, pre_state, pre_pacts, events):
        initial = bool(events) and events[0]["type"] == "game_started"
        self.reserve = {p.seat: 0 for p in self.game.state.players} if initial \
            else {p.seat: p.reserve for p in pre_state.players}
        pre_map = {p.id: _pact_snap(p) for p in pre_pacts}
        post_map = {p.id: p for p in self.game.state.pacts}
        for e in events:  # pacts signed in this batch get a pseudo pre-state
            if e["type"] == "pact_signed" and e["data"]["pact_id"] not in pre_map:
                pre_map[e["data"]["pact_id"]] = {"status": "active", "collected": False,
                                                 "a": e["data"]["a"], "b": e["data"]["b"],
                                                 "stakes": {}, "sweeteners": {}}
        # collections that happened in this batch: partner's sweetener, credited once
        for pid, pre in pre_map.items():
            post = post_map.get(pid)
            if post and not pre["collected"] and post.collected:
                for party in (post.a, post.b):
                    self.reserve[post.b if party == post.a else post.a] += \
                        sum(n for _t, n in post.sweeteners.get(party, ()))
        self._pre_map = pre_map
        self._post_map = post_map
        self._pre_uncollected = any(pre["status"] == "active" and not pre["collected"]
                                    for pre in pre_map.values())
        self.pending_take = Counter()
        self.final_expected = None
        for e in events:
            self._event(e)
        # sync with the real state
        st = self.game.state
        assert self.owner == list(st.owner), f"owners differ: shadow {self.owner} state {list(st.owner)}"
        assert self.armies == list(st.armies), f"armies differ: shadow {self.armies} state {list(st.armies)}"
        assert self.alive == {p.seat for p in st.players if p.alive}, "alive set differs"
        for p in st.players:
            assert p.idle_streak == self.idle[p.seat], f"idle_streak seat {p.seat}"
            assert p.plague_level == self.level[p.seat], f"plague_level seat {p.seat}"
            assert p.pacts_kept == self.kept[p.seat], f"pacts_kept seat {p.seat}"
            assert p.pacts_broken == self.broken[p.seat], f"pacts_broken seat {p.seat}"
            assert p.reserve == self.reserve[p.seat], f"reserve seat {p.seat}: {p.reserve} != shadow {self.reserve[p.seat]}"
            assert victory.score(st, p.seat) == self._score(p.seat), f"score seat {p.seat}"
        for t in range(len(st.armies)):
            assert st.reserved(t) == self._reserved_ind(t), f"reserved({t})"
        for p in st.pacts:
            if "rounds" in p.terms:
                assert p.last_round == p.signed_round + p.terms["rounds"], "pact last_round"

    def _event(self, e):
        kind, d, seat = e["type"], e["data"], e["seat"]
        s = self.settings
        if kind == "game_started":
            self.owner, self.armies = list(d["owner"]), list(d["armies"])
            assert d["order"] == list(self.game.state.order)
            return
        if kind == "turn_started":
            self.due, self.best, self.fail, self.captured = d["armies_due"], d["best_chance"], 1.0, False
            if not self.seen_reinforce and self._pool_due(seat) == d["armies_due"] and d["best_chance"] == 0.0:
                return  # placement turn
            self.seen_reinforce = True
            expected = self.reserve.get(seat, 0) + self._reinforcement(seat)
            assert d["armies_due"] == expected, f"armies_due seat {seat}: {d['armies_due']} != {expected}"
            assert abs(d["best_chance"] - self._best_chance(seat, d["armies_due"])) < 1e-9, \
                f"best_chance seat {seat}: {d['best_chance']} != {self._best_chance(seat, d['armies_due'])}"
            self.reserve[seat] = 0
            return
        if kind == "placed":
            total = 0
            for pl in d["placements"]:
                assert self.owner[pl["territory"]] == seat and pl["armies"] >= 1
                self.armies[pl["territory"]] += pl["armies"]
                total += pl["armies"]
            assert total == self.due, f"placed total {total} != due {self.due}"
            return
        if kind == "attack_started":
            src, dst = d["from"], d["to"]
            assert self.owner[src] == seat and self.owner[dst] == d["defender"]
            assert self.armies[src] == d["armies"] and self.armies[dst] == d["defenders"]
            assert dst in self.world.neighbours(src) and d["armies"] >= 2
            self.attack_open = [src, dst, d["defender"], d["armies"], 0, 0, 0, d["defenders"]]
            return
        if kind == "roll":
            assert self.attack_open is not None
            src, dst = self.attack_open[0], self.attack_open[1]
            assert d["attack"] == sorted(d["attack"], reverse=True) and d["defend"] == sorted(d["defend"], reverse=True)
            assert all(1 <= v <= 6 for v in d["attack"] + d["defend"])
            assert len(d["defend"]) == min(s.defend_dice, self.armies[dst]), "defence dice count"
            assert 1 <= len(d["attack"]) <= min(s.attack_dice, self.armies[src] - 1), "attack dice count"
            if not self._pre_uncollected:
                assert len(d["attack"]) == min(s.attack_dice, self.armies[src] - 1), "attack dice count (no reserved)"
            al = dl = 0
            for x, y in zip(d["attack"], d["defend"]):
                if x > y:
                    dl += 1
                else:
                    al += 1
            assert (d["attack_loss"], d["defend_loss"]) == (al, dl), "roll losses"
            assert al + dl == min(len(d["attack"]), len(d["defend"]))
            if "position" in d:
                assert d["position"] > self.last_pos, "dice position not increasing"
                self.last_pos = d["position"]
            self.armies[src] -= al
            self.armies[dst] -= dl
            self.attack_open[4] = len(d["attack"])
            self.attack_open[5] += al
            self.attack_open[6] += dl
            return
        if kind == "conquered":
            src, dst = d["from"], d["to"]
            assert self.owner[dst] in (d["previous_owner"], None)
            assert d["armies"] >= 1 and d["armies"] <= self.armies[src], "conquest advance"
            if self.attack_open and self.attack_open[4] and not self._pre_uncollected:
                free_after = max(0, self.armies[src] - 1)
                assert min(self.attack_open[4], free_after) <= d["armies"] <= free_after, "conquest advance vs last roll"
            self.armies[src] -= d["armies"]
            self.armies[dst] = d["armies"]
            self.owner[dst] = seat
            self.captured = True
            return
        if kind == "attack_ended":
            if self.attack_open:
                assert (d["lost"], d["killed"]) == (self.attack_open[5], self.attack_open[6]), "attack_ended totals"
                assert d["captured"] == (self.owner[d["to"]] == seat), "attack_ended captured flag"
                if not self._pre_uncollected:
                    free_before = max(0, self.attack_open[3] - 1)
                    if d["captured"]:
                        assert d["chance"] == 1.0
                    elif d["lost"] == 0:
                        assert d["chance"] == 0.0, "lost==0 chance"
                    else:
                        expected = _my_capture(free_before, self.attack_open[7], d["lost"],
                                               s.attack_dice, s.defend_dice)
                        assert abs(d["chance"] - expected) < 1e-9, \
                            f"attack chance {d['chance']} != independent {expected}"
                self.fail *= 1.0 - d["chance"]
                self.attack_open = None
            assert abs(d["turn_chance"] - (1.0 - self.fail)) < 1e-9, "turn_chance"
            assert abs(d["needed"] - s.effort_share * self.best) < 1e-9, "needed"
            real = self.captured or (d["needed"] > 0 and d["turn_chance"] >= d["needed"])
            assert d["real_try"] == real, f"real_try {d['real_try']} != {real}"
            return
        if kind == "moved":
            src, dst = d["from"], d["to"]
            assert self.owner[src] == seat and self.owner[dst] == seat
            assert 1 <= d["armies"] <= self.armies[src] - 1, "move armies above free"
            seen, q, found = {src}, deque([src]), False
            while q and not found:
                cur = q.popleft()
                for nb in self.world.neighbours(cur):
                    if nb == dst:
                        found = True
                    elif self.owner[nb] == seat and nb not in seen:
                        seen.add(nb); q.append(nb)
            assert found, "move has no path through own territories"
            self.armies[src] -= d["armies"]
            self.armies[dst] += d["armies"]
            return
        if kind == "armies_left":
            for tid, n in d["territories"]:
                assert self.owner[tid] == d["seat"] and n >= 1 and self.armies[tid] >= 2
                assert n <= self.armies[tid] - 1, "armies_left takes last army"
                self.armies[tid] -= n
            self.pending_take[d["seat"]] += sum(n for _t, n in d["territories"])
            return
        if kind == "pact_signed":
            return
        if kind == "pact_broken":
            self.broken[d["by"]] += 1
            if d.get("why") == "joint_target":
                return  # settled with the following pact_ended
            pre = self._pre_map.get(d["pact_id"])
            post = self._post_map.get(d["pact_id"])
            victim = d["victim"]
            if pre and pre["collected"]:
                self.reserve[victim] += sum(n for _t, n in pre["stakes"].get(d["by"], ())) + \
                    sum(n for _t, n in pre["stakes"].get(victim, ()))
            elif post and post.collected:
                self.reserve[victim] += sum(n for _t, n in post.stakes.get(d["by"], ())) + \
                    sum(n for _t, n in post.stakes.get(victim, ()))
            else:
                self.reserve[victim] += self.pending_take.pop(d["by"], 0)
            return
        if kind == "pact_ended":
            post = self._post_map.get(d["pact_id"])
            for kept_seat in d.get("kept", []):
                self.kept[kept_seat] += 1
            if post is None:
                return
            if post.collected:
                if d["reason"] in ("agreed", "replaced", "last_two"):
                    for party in (post.a, post.b):
                        self.reserve[party] += sum(n for _t, n in post.stakes.get(party, ()))
                elif d["reason"] == "time" and post.terms.get("kind") == "joint_target":
                    for party in (post.a, post.b):
                        other = post.b if party == post.a else post.a
                        if party in post.tried or party not in post.reachable:
                            self.reserve[party] += sum(n for _t, n in post.stakes.get(party, ()))
                        elif other in post.tried:
                            self.reserve[other] += sum(n for _t, n in post.stakes.get(party, ()))
                        # else: breaker's stake destroyed
                elif d["reason"] == "time":
                    for party in (post.a, post.b):
                        self.reserve[party] += sum(n for _t, n in post.stakes.get(party, ()))
                elif d["reason"] == "eliminated":
                    for party in (post.a, post.b):
                        if party in self.alive:  # sequential: a later batch mate may still be un-emitted
                            self.reserve[party] += sum(n for _t, n in post.stakes.get(party, ()))
            elif d["reason"] in ("agreed", "replaced", "last_two"):
                for party in (post.a, post.b):
                    other = post.b if party == post.a else post.a
                    self.reserve[other] += self.pending_take.pop(party, 0)
            elif d["reason"] == "time" and post.terms.get("kind") == "joint_target":
                if post.status == "broken":
                    for party in (post.a, post.b):
                        other = post.b if party == post.a else post.a
                        taken = self.pending_take.pop(party, 0)
                        if party in post.reachable and party not in post.tried and other in post.tried:
                            self.reserve[other] += taken
                else:
                    for party in (post.a, post.b):
                        other = post.b if party == post.a else post.a
                        self.reserve[other] += self.pending_take.pop(party, 0)
            return
        if kind == "black_death":
            seat_ = d["seat"]
            assert d["loss"] == sum(n for _t, n in d["territories"])
            total_before = sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_)
            assert d["loss"] == min(self._next_loss(seat_), total_before), "black_death amount"
            emptied = []
            for tid, n in d["territories"]:
                assert self.owner[tid] == seat_ and 1 <= n <= self.armies[tid]
                self.armies[tid] -= n
                if self.armies[tid] == 0:
                    emptied.append(tid)
            if emptied:
                assert all(self.armies[t] == 1 for t, o in enumerate(self.owner) if o == seat_ and t not in emptied), \
                    "black_death emptied a land while a >1 land remained"
            assert sorted(emptied) == sorted(d["emptied"]), "black_death emptied list"
            for tid in emptied:
                self.owner[tid] = None
            if d["loss"] > 0:
                self.level[seat_] += 1
            return
        if kind == "final_plague":
            assert e["round"] >= s.final_plague_round > 0
            before = {seat_: (len([t for t, o in enumerate(self.owner) if o == seat_]),
                              sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_))
                      for seat_ in list(self.alive)}
            final_loss = int(s.plague_first * s.plague_growth ** (e["round"] - s.final_plague_round))
            for seat_ in self.alive:
                would = self._next_loss(seat_) if (s.black_death and self.idle[seat_] >= s.idle_turns) else 0
                assert d["losses"].get(seat_) == min(max(final_loss, would), before[seat_][1]), \
                    f"final_plague loss seat {seat_}"
            by_seat = {}
            for tid, n in d["territories"]:
                by_seat.setdefault(self.owner[tid], 0)
                by_seat[self.owner[tid]] += n
            assert all(d["losses"].get(seat_, 0) == by_seat.get(seat_, 0) for seat_ in self.alive)
            emptied = []
            for tid, n in d["territories"]:
                assert n >= 1 and self.armies[tid] >= 1
                self.armies[tid] -= n
                if self.armies[tid] == 0:
                    emptied.append(tid)
            owned_before = {seat_: [t for t, o in enumerate(self.owner) if o == seat_] for seat_ in self.alive}
            for tid in emptied:
                self.owner[tid] = None
            for seat_ in self.alive:
                if any(t in emptied for t in owned_before[seat_]):
                    assert all(self.armies[t] == 1 for t in owned_before[seat_] if t not in emptied), \
                        "final_plague emptied a land while a >1 land remained"
            assert sorted(emptied) == sorted(d["emptied"]), "final_plague emptied list"
            for seat_ in self.alive:
                would = self._next_loss(seat_) if (s.black_death and self.idle[seat_] >= s.idle_turns) else 0
                if would > 0 and d["losses"].get(seat_, 0) > 0:
                    self.level[seat_] += 1
            order = sorted(before, key=lambda seat_: (-before[seat_][0], -before[seat_][1], seat_))
            dead = [seat_ for seat_ in order if seat_ in self.alive and not any(o == seat_ for o in self.owner)]
            if len(dead) == len(before):
                self.final_expected = {seat_: i + 1 for i, seat_ in enumerate(order)}
            else:
                self.final_expected = {seat_: len(before) - len(dead) + 1 + i for i, seat_ in enumerate(dead)}
            return
        if kind == "eliminated":
            assert not any(o == d["seat"] for o in self.owner), "eliminated seat still owns land"
            if self.final_expected is not None and d["seat"] in self.final_expected:
                assert d["rank"] == self.final_expected[d["seat"]], "batch elimination rank"
            else:
                assert d["rank"] == len(self.alive), "elimination rank"
            self.alive.discard(d["seat"])
            return
        if kind == "turn_ended":
            idle = not (self.captured or (self.best * s.effort_share > 0 and 1.0 - self.fail >= self.best * s.effort_share))
            self.idle[seat] = self.idle[seat] + 1 if idle else 0
            assert d["idle"] == idle and d["idle_streak"] == self.idle[seat], "turn_ended idle"
            assert d["next_loss"] == self._next_loss(seat), "turn_ended next_loss"
            return
        if kind == "round_ended":
            assert e["round"] == d["round"]
            return
        if kind == "game_over":
            ranking = d["ranking"]
            assert sorted(ranking) == list(range(len(self.game.state.players))), "ranking not a permutation"
            assert d["winner"] == self.game.state.winner
            if len(self.alive) == 1:
                assert d["winner"] == next(iter(self.alive))
                assert d["reason"] == ("last_standing" if s.win_mode == "last_standing" else "elimination")
            elif s.win_mode == "domination":
                shares = {seat_: len([t for t, o in enumerate(self.owner) if o == seat_]) / len(self.owner)
                          for seat_ in self.alive}
                assert shares[d["winner"]] >= s.domination_share - 1e-9 and shares[d["winner"]] == max(shares.values())
            elif s.win_mode == "round_limit":
                assert e["round"] >= s.round_limit
                scores = {seat_: self._score(seat_) for seat_ in self.alive}
                assert scores[d["winner"]] == max(scores.values())
                top = [seat_ for seat_ in self.alive if scores[seat_] == max(scores.values())]
                if e["round"] < s.round_limit + 10 and len(top) > 1:
                    best_armies = max(sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_) for seat_ in top)
                    assert sum(self.armies[t] for t, o in enumerate(self.owner) if o == d["winner"]) == best_armies
                    assert len([seat_ for seat_ in top
                                if sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_) == best_armies]) == 1
                if e["round"] >= s.round_limit + 10:
                    tied = [seat_ for seat_ in top if sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_) ==
                            max(sum(self.armies[t] for t, o in enumerate(self.owner) if o == seat_) for seat_ in top)]
                    assert d["winner"] == max(tied, key=lambda seat_: self.game.state.order.index(seat_))
            for i, seat_ in enumerate(ranking):
                assert self.game.state.players[seat_].rank == i + 1, f"rank of seat {seat_}"
            return
        if kind in ("talked", "message", "reply", "offer", "answer", "pact_conflict", "fallback",
                    "dice_revealed", "dice_changed"):
            return
        raise AssertionError(f"unknown event type {kind!r}")


def run_referee_game(game, driver, max_actions=800):
    ref = Referee(game)
    ref.check_batch(game.state, [], game.events[:])
    actions = 0
    while game.state.phase != Phase.OVER and actions < max_actions:
        awaiting = game.awaiting()
        seat = awaiting[0]["seat"] if awaiting else game.state.turn.seat
        pre_state = game.state
        pre_pacts = list(game.state.pacts)
        before_events = len(game.events)
        action = driver(game, seat)
        new_events = game.act(seat, action)
        assert new_events == game.events[before_events:], "act return != new events"
        ref.check_batch(pre_state, pre_pacts, new_events)
        actions += 1
    assert game.state.phase == Phase.OVER, f"game did not end in {max_actions} actions"
    return ref


def make_game(preset, seed, **overrides):
    players = overrides.pop("players", 4)
    settings = settings_mod.make(preset, territories=12, regions=3, players=players, **overrides)
    key = hashlib.sha256(f"22a-{preset}-{seed}-{sorted(overrides.items())}".encode()).digest()
    return Game.new(settings, small_map(), SecretDice(key), [f"P{i}" for i in range(players)])


def bot_driver(bot_names, seed):
    cache = {}
    def drive(game, seat):
        if seat not in cache:
            cache[seat] = bots.BOTS[bot_names[seat % len(bot_names)]](seed=seed * 10 + seat)
        return cache[seat].act(game, seat)
    return drive


def _build_sources(game, seat, need):
    if need <= 0:
        return []
    out, remaining = [], need
    for tid in sorted([t for t, o in enumerate(game.state.owner) if o == seat],
                      key=lambda t: (-game.state.armies[t], t)):
        cap = game.state.armies[tid] - game.state.reserved(tid) - 1
        if cap <= 0:
            continue
        take = min(remaining, cap)
        out.append({"territory": tid, "armies": take})
        remaining -= take
        if remaining == 0:
            break
    return out if remaining == 0 else None


def _random_terms(rng, game, seat, other):
    s = game.state.settings
    alive = [p.seat for p in game.state.players if p.alive and p.seat not in (seat, other)]
    kind = rng.choice(["ceasefire", "shared_border", "joint_target", "end_pact"] if alive else ["ceasefire", "shared_border"])
    secret = bool(s.secret_pacts and rng.random() < 0.5)
    if kind == "end_pact":
        active = [p for p in game.state.pacts if p.status == "active" and {p.a, p.b} == {seat, other}]
        if not active:
            kind = "ceasefire"
        else:
            return {"kind": "end_pact", "pact_id": rng.choice(active).id, "secret": secret}
    stakes = {} if not s.stakes else {seat: rng.randint(0, 2), other: rng.randint(0, 2)}
    sweets = {} if not s.sweeteners else {seat: rng.randint(0, 1), other: rng.randint(0, 1)}
    terms = {"kind": kind, "rounds": rng.randint(1, 3), "secret": secret, "stakes": stakes, "sweeteners": sweets}
    if kind == "shared_border":
        cands = [t for t in range(len(game.state.owner)) if game.state.owner[t] in (seat, other)
                 and any(game.state.owner[n] == (other if game.state.owner[t] == seat else seat)
                         for n in game.state.world.neighbours(t))]
        if not cands:
            return None
        terms["max_armies"] = rng.randint(2, 4)
        terms["borders"] = rng.sample(cands, min(len(cands), rng.randint(1, 3)))
    if kind == "joint_target":
        if not alive:
            return None
        terms["target"] = rng.choice(alive)
    return terms


def random_driver(seed):
    rng = random.Random(seed)
    def drive(game, seat):
        st = game.state
        if st.turn.open:
            entry = next((e for e in st.turn.open if e.get("to") == seat), None)
            if entry is None:
                raise AssertionError("awaiting seat has no open entry")
            if entry["kind"] == "message":
                return {"type": "reply", "id": entry["id"], "text": rng.choice([None, "noted", "careful"])}
            if rng.random() < 0.35:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            if rng.random() < 0.6:
                if entry["terms"].get("kind") == "end_pact":
                    return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": []}
                need = int(entry["terms"].get("stakes", {}).get(str(seat), entry["terms"].get("stakes", {}).get(seat, 0))) + \
                    int(entry["terms"].get("sweeteners", {}).get(str(seat), entry["terms"].get("sweeteners", {}).get(seat, 0)))
                src = _build_sources(game, seat, need)
                if src is None:
                    return {"type": "answer", "id": entry["id"], "answer": "refuse"}
                return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": src}
            pair_key = entry["from"] if seat == st.turn.seat else seat
            if st.turn.offers_made.get(pair_key, 0) >= max(1, st.settings.offers_per_pact):
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            terms = _random_terms(rng, game, seat, entry["from"])
            if terms is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            need = 0 if terms["kind"] == "end_pact" else terms.get("stakes", {}).get(seat, 0) + terms.get("sweeteners", {}).get(seat, 0)
            src = _build_sources(game, seat, need)
            if src is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            return {"type": "answer", "id": entry["id"], "answer": "counter", "terms": terms, "sources": src}
        phase = st.phase
        if phase in (Phase.PLACEMENT, Phase.REINFORCE):
            if phase == Phase.REINFORCE and st.settings.pacts and rng.random() < 0.25 \
                    and st.turn.messages < st.settings.messages_per_turn:
                others = [p.seat for p in st.players if p.alive and p.seat != seat
                          and st.turn.offers_made.get(p.seat, 0) < max(1, st.settings.offers_per_pact)]
                if others:
                    other = rng.choice(others)
                    terms = _random_terms(rng, game, seat, other)
                    if terms is not None:
                        need = 0 if terms["kind"] == "end_pact" else terms.get("stakes", {}).get(seat, 0) + terms.get("sweeteners", {}).get(seat, 0)
                        src = _build_sources(game, seat, need)
                        if src is not None:
                            return {"type": "offer", "to": other, "terms": terms, "sources": src}
            due = st.turn.armies_due
            if due <= 0:
                return {"type": "place", "placements": []}
            placed, remaining = {}, due
            while remaining:
                tid = rng.choice([t for t, o in enumerate(st.owner) if o == seat])
                placed[tid] = placed.get(tid, 0) + 1
                remaining -= 1
            return {"type": "place", "placements": [{"territory": t, "armies": n} for t, n in sorted(placed.items())]}
        if phase == Phase.ATTACK:
            if rng.random() < 0.25:
                return {"type": "end_attacks"}
            cands = game.attacks(seat)
            if not cands or rng.random() < 0.2:
                return {"type": "end_attacks"}
            c = rng.choice(cands)
            action = {"type": "attack", "from": c["from"], "to": c["to"],
                      "stop_when_armies_left": rng.randint(1, max(1, st.armies[c["from"]] - 1))}
            if rng.random() < 0.4:
                action["advance"] = rng.randint(1, max(1, st.armies[c["from"]]))
            return action
        if phase == Phase.MOVE:
            pairs = [(f, t) for f in [x for x, o in enumerate(st.owner) if o == seat] if st.free_armies(f) > 0
                     for t in st.world.neighbours(f) if st.owner[t] == seat]
            if pairs and rng.random() < 0.6:
                f, t = rng.choice(pairs)
                return {"type": "move", "from": f, "to": t, "armies": rng.randint(1, st.free_armies(f))}
            return {"type": "end_turn"}
        return {"type": "end_turn"}
    return drive


# ------------------------------------------------------------------- sweeps --
@pytest.mark.parametrize("preset,players", [("quick", 2), ("standard", 4), ("duel", 2)])
def test_referee_bot_presets_a(preset, players):
    for i in range(20):
        game = make_game(preset, 100 + i, players=players, final_plague_round=6 if preset != "quick" else 0)
        run_referee_game(game, bot_driver(["greedy", "defender", "opportunist", "random"], 100 + i), max_actions=500)


@pytest.mark.parametrize("preset,players", [("campaign", 4), ("pure_strategy", 4), ("snake_pit", 4)])
def test_referee_bot_presets_b(preset, players):
    for i in range(20):
        game = make_game(preset, 200 + i, players=players, final_plague_round=6)
        run_referee_game(game, bot_driver(["random", "traitor", "faker", "greedy", "pacifist"], 200 + i), max_actions=500)


@pytest.mark.parametrize("win_mode,fog", [("last_standing", False), ("last_standing", True), ("domination", False)])
def test_referee_win_modes_a(win_mode, fog):
    kwargs = {"fog": fog, "final_plague_round": 6}
    if win_mode == "domination":
        kwargs.update({"win_mode": "domination", "domination_share": 0.5})
    for i in range(12):
        game = make_game("standard", 300 + i, players=3, **kwargs)
        run_referee_game(game, bot_driver(["greedy", "opportunist", "random"], 300 + i), max_actions=500)


@pytest.mark.parametrize("win_mode,fog", [("domination", True), ("round_limit", False), ("round_limit", True)])
def test_referee_win_modes_b(win_mode, fog):
    kwargs = {"fog": fog, "win_mode": win_mode, "final_plague_round": 0, "round_limit": 6}
    if win_mode == "domination":
        kwargs.update({"win_mode": "domination", "domination_share": 0.5, "final_plague_round": 6})
    for i in range(12):
        game = make_game("standard", 400 + i, players=3, **kwargs)
        run_referee_game(game, bot_driver(["pacifist", "faker", "greedy"], 400 + i), max_actions=500)


def test_referee_random_pacts_a():
    for i in range(25):
        game = make_game("standard", 500 + i, players=4, fog=(i % 2 == 0), pact_yield=1 if i % 3 == 0 else 0,
                         final_plague_round=5, stakes=True, sweeteners=True, secret_pacts=True)
        run_referee_game(game, random_driver(500 + i), max_actions=600)


def test_referee_random_pacts_b():
    for i in range(25):
        game = make_game("standard", 600 + i, players=3, fog=(i % 2 == 1), pact_yield=2 if i % 4 == 0 else 0,
                         final_plague_round=5, stakes=True, sweeteners=True, secret_pacts=True)
        run_referee_game(game, random_driver(600 + i), max_actions=600)


def test_referee_pacifist_traitor():
    for i in range(20):
        game = make_game("standard", 700 + i, players=4, final_plague_round=5)
        run_referee_game(game, bot_driver(["pacifist", "traitor", "faker", "defender"], 700 + i), max_actions=500)


# ---------------------------------------------------------------- hand edges --
def _engine_game(seed, owners, players=3, **overrides):
    overrides.setdefault("start_pool", 0)
    overrides.setdefault("start_armies", 3)
    settings = settings_mod.make("standard", territories=12, regions=3, players=players, **overrides)
    return Game.new(settings, small_map(), SecretDice(hashlib.sha256(seed.encode()).digest()),
                    [f"P{i}" for i in range(players)], order=list(range(players)), owner=owners)


def _end_simple_turn(game, seat, place_on):
    due = game.state.turn.armies_due
    game.act(seat, {"type": "place", "placements": [{"territory": place_on, "armies": due}] if due else []})
    game.act(seat, {"type": "end_attacks"})
    game.act(seat, {"type": "end_turn"})


def test_pact_ending_in_knockout_turn_is_broken_not_time():
    owners = [0, 0, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2]
    game = _engine_game("knockout", owners)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "secret": False,
                                                    "stakes": {}, "sweeteners": {}}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert len(game.state.pacts) == 1 and game.state.pacts[0].last_round == 2
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    _end_simple_turn(game, 1, 4)
    _end_simple_turn(game, 2, 2)
    assert game.state.round == 2 and game.state.pacts[0].status == "active"
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.dice = ScriptedDice(rolls=[6, 6, 6, 1, 1] * 3)
    game.act(0, {"type": "attack", "from": 0, "to": 4})
    assert game.state.players[1].alive is False and game.state.players[1].rank == 3
    pact = game.state.pacts[0]
    assert pact.status == "broken" and pact.broken_by == 0 and game.state.players[0].pacts_broken == 1
    assert any(e["type"] == "pact_broken" and e["data"]["why"] == "attack" for e in game.events)
    assert not any(e["type"] == "pact_ended" and e["data"]["pact_id"] == pact.id for e in game.events)


def test_three_pacts_same_pair_default_limit():
    rec = Recorder()
    st = make_state([0, 0, 2, 2, 1, 1, 2, 2, 2, 2, 2, 2], seats=3)
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    talk.make_offer(st, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}}, [], None, rec)
    talk.answer(st, 1, 0, "accept", None, [], None, rec)
    talk.make_offer(st, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                               "max_armies": 3, "borders": [0, 4]}, [], None, rec)
    talk.answer(st, 1, 1, "accept", None, [], None, rec)
    talk.make_offer(st, 0, 1, {"kind": "joint_target", "rounds": 2, "secret": True, "stakes": {}, "sweeteners": {},
                               "target": 2}, [], None, rec)
    talk.answer(st, 1, 2, "accept", None, [], None, rec)
    assert len(st.pacts) == 3 and len({p.id for p in st.pacts}) == 3
    assert {p.terms["kind"] for p in st.pacts} == {"ceasefire", "shared_border", "joint_target"}
    assert all(p.status == "active" for p in st.pacts)
    assert all(p.pacts_kept == 0 and p.pacts_broken == 0 for p in st.players)


def test_stale_offer_proposer_worn_down_stays_open():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                    armies_map=[5, 2, 2, 2, 5, 2, 2, 2, 2, 2, 2, 2])
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    rec = Recorder()
    talk.make_offer(st, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {0: 2, 1: 0},
                               "sweeteners": {}}, [{"territory": 0, "armies": 2}], None, rec)
    st.armies[0] = 2  # stake worn down after the offer: it would keep fewer than 1 army
    with pytest.raises(RuleError):
        talk.answer(st, 1, 0, "accept", None, [], None, rec)
    assert len(st.turn.open) == 1 and not st.pacts
    talk.answer(st, 1, 0, "refuse", None, None, None, rec)
    assert not st.turn.open


def test_stale_offer_accepter_worn_down_stays_open():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                    armies_map=[5, 2, 5, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    rec = Recorder()
    talk.make_offer(st, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {0: 0, 1: 2},
                               "sweeteners": {}}, [], None, rec)
    st.armies[2] = 2  # accepter's stake source worn down
    with pytest.raises(RuleError):
        talk.answer(st, 1, 0, "accept", None, [{"territory": 2, "armies": 2}], None, rec)
    assert len(st.turn.open) == 1 and not st.pacts


def test_shared_border_captured_land_does_not_break():
    game = _engine_game("sb-capture", [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "shared_border", "rounds": 2, "secret": False,
                                                    "stakes": {}, "sweeteners": {}, "max_armies": 2,
                                                    "borders": [1, 2]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.dice = ScriptedDice(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1])
    game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert game.state.owner[2] == 0 and game.state.armies[2] > 2  # taken later, over the cap
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[0].status == "active"
    assert game.state.players[0].pacts_broken == 0
    assert not any(e["type"] == "pact_broken" for e in game.events)


def test_shared_border_a_land_lost_and_won_back_no_longer_counts_and_old_saves_load():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[5, 9, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    pact = pacts.sign(st, 0, 1, {"kind": "shared_border", "rounds": 1, "max_armies": 2,
                                 "borders": [1, 2], "secret": False, "stakes": {}, "sweeteners": {}}, [], [], Recorder())
    pacts.on_captured(st, 1)  # somebody took it ...
    pacts.on_captured(st, 1)  # ... and seat 0 took it back
    assert pact.taken == [1] and pacts.border_lands(pact) == [2]
    old = st.to_dict()
    assert type(st).from_dict(old).pacts[0].taken == [1]
    for saved in old["pacts"]:
        del saved["taken"]  # a save from before
    assert type(st).from_dict(old).pacts[0].taken == []
    pacts.on_turn_end(st, 0, Recorder())
    assert pact.status == "active"


def test_shared_border_lost_to_third_player_does_not_break():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[5, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])
    rec = Recorder()
    pact = pacts.sign(st, 0, 1, {"kind": "shared_border", "rounds": 1, "max_armies": 2,
                                 "borders": [1, 2], "secret": False, "stakes": {}, "sweeteners": {}}, [], [], rec)
    st.owner[1] = 2  # seat 0 lost it before the end of its turn
    pacts.on_turn_end(st, 0, rec)
    assert pact.status == "active"


def test_final_plague_one_land_each():
    st = make_state([0, 1, 2, None, None, None, None, None, None, None, None, None], seats=3,
                    settings=Settings(final_plague_round=1, plague_first=2, plague_growth=2, idle_turns=2),
                    armies_map=[3, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    for player in st.players:
        player.idle_streak = 2
    rec = Recorder()
    before = {0: (1, 3), 1: (1, 2), 2: (1, 1)}
    plague.final_plague(st, ScriptedDice(picks=[0] * 20), rec)
    assert st.armies[:3] == [1, 0, 0] and st.owner[:3] == [0, None, None]
    victory.eliminate_many(st, before, rec)
    assert st.players[1].rank == 2 and st.players[2].rank == 3
    assert victory.check_end(st, rec, round_end=False) is True
    assert st.winner == 0 and [e["data"] for e in rec.events if e["type"] == "game_over"][0]["ranking"] == [0, 1, 2]


def test_final_plague_all_die_best_before_wins():
    st = make_state([0, 1, 2, None, None, None, None, None, None, None, None, None], seats=3,
                    settings=Settings(final_plague_round=1, plague_first=2, plague_growth=2, idle_turns=2),
                    armies_map=[2, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    rec = Recorder()
    before = {0: (1, 2), 1: (1, 2), 2: (1, 2)}
    plague.final_plague(st, ScriptedDice(picks=[0] * 20), rec)
    assert all(st.owner[t] is None for t in range(3))
    victory.eliminate_many(st, before, rec)
    assert st.players[0].alive and st.players[0].rank == 1
    assert [st.players[1].rank, st.players[2].rank] == [2, 3]


def test_take_armies_last_army_property():
    from hypothesis import given, settings as hyp_settings
    from hypothesis import strategies as st_
    @hyp_settings(max_examples=40, deadline=None)
    @given(st_.dictionaries(st_.integers(0, 11), st_.integers(1, 5), min_size=1, max_size=5),
           st_.integers(0, 12))
    def prop(armies, count):
        lost = plague.take_armies(dict(armies), count, ScriptedDice(picks=[0] * 40))
        assert sum(lost.values()) == min(count, sum(armies.values()))
        assert all(lost.get(t, 0) <= n for t, n in armies.items())
        if any(lost.get(t, 0) == n for t, n in armies.items()):  # something emptied
            assert all(armies[t] - lost.get(t, 0) == 1 for t, n in armies.items() if lost.get(t, 0) < n)
    prop()


def test_visibility_each_seat_and_spectator():
    owners = [0, 0, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2]
    game = _engine_game("visibility", owners, fog=True)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "message", "to": 1, "text": "SECRET-ONE"})
    game.act(1, {"type": "reply", "id": 0, "text": "ok"})
    game.act(0, {"type": "message", "to": "all", "text": "PUBLIC-NOTE"})
    game.act(1, {"type": "reply", "id": 1, "text": None})
    game.act(2, {"type": "reply", "id": 1, "text": None})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                                                    "stakes": {}, "sweeteners": {}}, "sources": []})
    game.act(1, {"type": "answer", "id": 2, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 2, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                    "stakes": {}, "sweeteners": {}}, "sources": []})
    game.act(2, {"type": "answer", "id": 3, "answer": "accept", "sources": []})
    view2 = views.view(game, 2)
    assert [p["terms"]["secret"] for p in view2["pacts"]] == [False]
    ev2 = views.events_for(game.events, 2)
    assert not any(e["data"].get("text") == "SECRET-ONE" for e in ev2)
    assert any(e["data"].get("text") == "PUBLIC-NOTE" for e in ev2)
    assert any(e["type"] == "talked" for e in ev2)
    assert not any(e["type"] == "offer" and e["data"].get("to") == 1 for e in ev2)
    assert "stakes" in view2["pacts"][0]  # seat 2 is a party to the public pact
    view1 = views.view(game, 1)
    assert any("stakes" in p and p["terms"]["secret"] for p in view1["pacts"])
    assert not any("stakes" in p and not p["terms"]["secret"] for p in view1["pacts"])
    assert views.facts(game, 2)["pacts"][0]["partner"] == 0
    terr1 = {t["id"]: t["armies"] for t in views.view(game, 1)["territories"]}
    assert terr1[4] is not None and terr1[10] is None and terr1[11] is None
    spec = views.spectator(game)
    assert len(spec["pacts"]) == 2 and set(spec["dice"]) == {"fingerprint"}
    assert any(e["data"].get("text") == "SECRET-ONE" for e in spec["events"])
    outs = views.view(game, 99)
    assert all(t["armies"] is None for t in outs["territories"])
    assert len(outs["pacts"]) == 1


def test_fallback_single_shared_border_cap_avoids_breaking():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[2, 2, 10, 2, 3, 2, 2, 2, 2, 2, 2, 2])
    st.turn.armies_due = 1
    pacts.sign(st, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                          "max_armies": 2, "borders": [1]}, [], [], Recorder())
    game = Game(st, ScriptedDice(picks=[0] * 10))
    ev = game.fallback(0, "timeout")
    placed = [e for e in ev if e["type"] == "placed"]
    assert placed and placed[0]["data"]["placements"] == [{"territory": 0, "armies": 1}]
    assert game.state.pacts[0].status == "active"


def test_fallback_two_shared_border_caps_chooses_safe_land():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[2, 2, 10, 2, 3, 2, 2, 2, 2, 2, 2, 2])
    st.turn.armies_due = 1
    pacts.sign(st, 0, 1, {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                          "max_armies": 2, "borders": [1]}, [], [], Recorder())
    pacts.sign(st, 0, 2, {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                          "max_armies": 5, "borders": [1]}, [], [], Recorder())
    game = Game(st, ScriptedDice(picks=[0] * 10))
    ev = game.fallback(0, "timeout")
    placed = [e for e in ev if e["type"] == "placed"]
    assert placed and placed[0]["data"]["placements"] == [{"territory": 0, "armies": 1}]
    assert all(p.status == "active" for p in game.state.pacts)


def test_refused_act_changes_nothing_including_dice():
    game = _engine_game("atomic", [0, 0, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    before_state, before_events, before_pos = game.to_dict(), len(game.events), game.dice.position
    for action in [None, {}, {"type": 123}, {"type": "bogus"}, {"type": "attack", "from": 0, "to": 1},
                   {"type": "attack", "from": 4, "to": 0}, {"type": "attack", "from": True, "to": 4},
                   {"type": "attack", "from": 0, "to": 4, "stop_when_armies_left": 0},
                   {"type": "attack", "from": 0, "to": 4, "surprise": 1},
                   {"type": "place", "placements": [{"territory": 0, "armies": 1}]}]:
        with pytest.raises(RuleError):
            game.act(0, action)
        assert game.to_dict() == before_state and len(game.events) == before_events and game.dice.position == before_pos


def test_scripted_dice_exhaustion_after_ceasefire_break_is_atomic():
    game = _engine_game("exhaust-break", [0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                                    "stakes": {}, "sweeteners": {}}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    before = game.to_dict()
    game.dice = ScriptedDice(rolls=[6])
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2})  # breaks the ceasefire, then the dice run out
    assert game.to_dict() == before
    assert game.state.pacts[0].status == "active"
    assert game.dice.roll(1) == [6]


def test_sign_with_bad_second_source_changes_nothing():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, armies_map=[5, 2, 2, 2, 5, 2, 2, 2, 2, 2, 2, 2])
    rec = Recorder()
    with pytest.raises(RuleError):
        pacts.sign(st, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {0: 1, 1: 1}, "sweeteners": {}},
                   [{"territory": 0, "armies": 1}], [{"territory": 0, "armies": 1}], rec)
    assert not st.pacts and rec.events == [] and st.armies == [5, 2, 2, 2, 5, 2, 2, 2, 2, 2, 2, 2]


def test_joint_target_target_eliminated_credits_tried_nobody_breaks():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    rec = Recorder()
    pact = pacts.sign(st, 0, 1, {"kind": "joint_target", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {},
                                 "target": 2}, [], [], rec)
    pact.tried = [0]
    st.owner = [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1]
    victory.eliminate_if_empty(st, 2, 0, rec)
    assert pact.status == "ended" and st.players[0].pacts_kept == 1 and st.players[1].pacts_broken == 0
    assert not [e for e in rec.events if e["type"] == "pact_broken"]


def test_ceasefire_yield_rules():
    rec = Recorder()
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, settings=Settings(pact_yield=2))
    pacts.sign(st, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}}, [], [], rec)
    assert pacts.ceasefire_yield(st, 0) == 0  # same round
    st.round = 2
    assert pacts.ceasefire_yield(st, 0) == 2
    st.players[1].alive = False
    assert pacts.ceasefire_yield(st, 0) == 0
    st.players[1].alive = True
    st2 = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, settings=Settings(pact_yield=2))
    pacts.sign(st2, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {}, "sweeteners": {}}, [], [], rec)
    st2.round = 2
    assert pacts.ceasefire_yield(st2, 0) == 0  # secret


def test_engine_empty_land_capture_no_dice_and_advance_clamped():
    game = _engine_game("empty", [0, 0, 2, 1, None, 2, 2, 2, 2, 2, 2, 2], start_armies=4)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.dice = ScriptedDice(rolls=[])  # no dice may be used for empty land
    ev = game.act(0, {"type": "attack", "from": 0, "to": 4, "advance": 99})
    assert game.state.owner[4] == 0 and game.state.armies[4] == 6 and game.state.armies[0] == 1
    assert not any(e["type"] == "roll" for e in ev)


def test_engine_move_path_through_own_and_blocked():
    # seat 0 owns 0, 1, 4 and the isolated 11; seat 1 owns 2, 3; seat 2 owns the rest
    game = _engine_game("move", [0, 0, 1, 1, 0, 2, 2, 2, 2, 2, 2, 0], start_armies=4)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "end_attacks"})
    with pytest.raises(RuleError):  # 11 is owned but unreachable through own land
        game.act(0, {"type": "move", "from": 0, "to": 11, "armies": 1})
    game.act(0, {"type": "move", "from": 0, "to": 4, "armies": 1})
    assert game.state.armies[4] >= 5  # one army moved in on top of the starting 4
    assert game.state.turn.seat == 1


def test_final_round_end_turn_counts_without_loss():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3,
                    settings=Settings(final_plague_round=1, plague_first=2, plague_growth=2, idle_turns=2))
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    rec = Recorder()
    plague.end_turn(st, 0, ScriptedDice(picks=[0] * 5), rec)
    plague.end_turn(st, 0, ScriptedDice(picks=[0] * 5), rec)
    assert st.players[0].idle_streak == 2 and st.players[0].plague_level == 0
    assert not rec.events


def test_game_roundtrip_dice_revealed_and_own_events():
    game = make_game("standard", 42, players=3)
    run_referee_game(game, bot_driver(["greedy", "defender", "random"], 42), max_actions=500)
    assert game.events[-1]["type"] == "dice_revealed"
    assert game.events[-1]["data"]["fingerprint"] == \
        hashlib.sha256(bytes.fromhex(game.events[-1]["data"]["key"])).hexdigest()
    for seat in range(3):
        own = views.own_events(game.events, seat)
        assert [e["no"] for e in own] == list(range(1, len(own) + 1))
    clone = Game.from_dict(game.to_dict(), game.dice)
    assert clone.to_dict() == game.to_dict()


# ---------------------------------------------------------------- signatures --
def _params(fn):
    return list(inspect.signature(fn).parameters)


@pytest.mark.parametrize("fn,expected", [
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
    (plague.best_chance, ["state", "seat", "armies_due", "target"]),
    (plague.start_turn, ["state", "seat"]),
    (plague.record_attack, ["state", "defender", "free_before", "defenders", "lost", "captured"]),
    (plague.turn_chance, ["state"]),
    (plague.needed, ["state"]),
    (plague.real_try, ["state", "target"]),
    (plague.next_loss, ["state", "seat"]),
    (plague.end_turn, ["state", "seat", "dice", "emit"]),
    (plague.final_plague, ["state", "dice", "emit"]),
    (plague.take_armies, ["armies", "count", "dice"]),
    (victory.score, ["state", "seat"]),
    (victory.eliminate_if_empty, ["state", "seat", "by", "emit"]),
    (victory.eliminate_many, ["state", "before", "emit"]),
    (victory.check_end, ["state", "emit", "round_end"]),
    (reinforcement, ["state", "seat"]),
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
    (odds.roll_distribution, ["attack_dice", "defend_dice"]),
    (odds.capture_chance, ["attackers", "defenders", "max_loss", "attack_dice", "defend_dice"]),
    (odds.expected_losses, ["attackers", "defenders", "max_loss", "attack_dice", "defend_dice"]),
])
def test_contract_signatures(fn, expected):
    assert _params(fn)[:len(expected)] == expected


def test_game_signatures():
    assert _params(Game.act)[:2] == ["self", "seat"]
    assert _params(Game.__dict__["new"].__func__)[:5] == ["cls", "settings", "world", "dice", "names"]
    assert _params(Game.__dict__["from_dict"].__func__)[:2] == ["cls", "d"]


# ---------------------------------------------------------------- odd inputs --
def test_odds_edges_grid_and_concurrent():
    assert odds.capture_chance(0, 3) == 0.0 and odds.capture_chance(3, 0) == 1.0
    assert odds.capture_chance(3, 3, max_loss=0) == 0.0 and odds.expected_losses(0, 3) == (0.0, 0.0)
    assert abs(sum(odds.roll_distribution(3, 2).values()) - 1.0) < 1e-12
    assert abs(odds.capture_chance(3, 2) - 0.6559539998031296) < 1e-12  # PLAN table, 65.60 %
    for a in (1, 2, 3, 5, 8):
        for d in (1, 2, 3, 5):
            assert abs(odds.capture_chance(a, d) - _my_capture(a, d, None, 3, 2)) < 1e-9, (a, d)
    assert 0 <= odds.capture_chance(10000, 10000) <= 1  # scaled-down path, no hang
    with pytest.raises(TypeError):
        odds.capture_chance(1.5, 2)
    with pytest.raises(ValueError):
        odds.roll_distribution(0, 2)
    with pytest.raises(ValueError):
        odds.capture_chance(3, 2, attack_dice=0)
    expected = {(5, 3): odds.capture_chance(5, 3), (8, 5): odds.capture_chance(8, 5)}
    results = {}
    threads = [threading.Thread(target=lambda k=k: results.__setitem__(k, odds.capture_chance(*k))) for k in expected]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == expected


def test_dice_edges_and_reproducibility():
    with pytest.raises(ValueError):
        SecretDice(b"x" * 31)
    with pytest.raises(TypeError):
        SecretDice("x" * 32)
    with pytest.raises(ValueError):
        SecretDice(b"x" * 32, position=-1)
    d = SecretDice(b"k" * 32)
    assert d.below(1) == 0 and d.position == 0
    assert d.roll(0) == []
    with pytest.raises(ValueError):
        d.below(0)
    with pytest.raises(ValueError):
        d.roll(-1)
    assert SecretDice(b"k" * 32).fingerprint() == hashlib.sha256(b"k" * 32).hexdigest()
    a, b = SecretDice(b"k" * 32), SecretDice(b"k" * 32)
    assert [a.roll(5) for _ in range(3)] == [b.roll(5) for _ in range(3)]
    first = SecretDice(b"k" * 32)
    first.roll(3)
    resumed = SecretDice(b"k" * 32, position=first.position)
    assert resumed.roll(1) == SecretDice(b"k" * 32).roll(4)[-1:]
    with pytest.raises(ValueError):
        ScriptedDice(rolls=[7])
    with pytest.raises(ValueError):
        ScriptedDice(picks=[2]).below(2)


def test_pact_terms_odd_inputs():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, settings=Settings(max_stake=1))
    bad = [
        {"kind": "bogus", "rounds": 1}, {"kind": "ceasefire", "rounds": 0}, {"kind": "ceasefire", "rounds": True},
        {"kind": "ceasefire", "rounds": 1, "secret": "yes"}, {"kind": "ceasefire", "rounds": 1, "stakes": {0: 1.5}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {2: 1}}, {"kind": "ceasefire", "rounds": 1, "stakes": {0: 2}},
        {"kind": "shared_border", "rounds": 1, "max_armies": 0, "borders": [0]},
        {"kind": "joint_target", "rounds": 1, "target": 0}, {"kind": "end_pact", "pact_id": 99},
        {"kind": "ceasefire", "rounds": 1, "target": 2},
    ]
    for terms in bad:
        with pytest.raises(RuleError):
            pacts.check_terms(st, terms, 0, 1)


def test_talk_text_cleaning_and_seat_types():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3, settings=Settings(message_length=5))
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    rec = Recorder()
    talk.send_message(st, 0, 1, "ab\x00c\u202ede fg", rec)
    text = [e for e in rec.events if e["type"] == "message"][0]["data"]["text"]
    assert text == "abcde" and all(ord(ch) >= 32 for ch in text)
    game = _engine_game("seats", [0, 0, 2, 2, 1, 2, 2, 2, 2, 2, 2, 2])
    with pytest.raises(ValueError):
        views.view(game, True)
    with pytest.raises(ValueError):
        views.view(game, 1.0)
    with pytest.raises(RuleError):
        views.facts(game, True)


def test_end_turn_without_dice_raises_before_changing_the_turn():
    st = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], seats=3)
    st.turn.seat = 0
    st.phase = Phase.ATTACK
    st.players[0].idle_streak = 1
    rec = Recorder()
    with pytest.raises(RuleError):
        plague.end_turn(st, 0, None, rec)
    assert st.players[0].idle_streak == 1
