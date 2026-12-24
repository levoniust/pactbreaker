"""Attack review, round 23A (rules, back end only).

Independent referee written from docs/PLAN.md section 2 and
docs/CONTRACTS.md. It rebuilds the board from the event stream, recomputes
reinforcements, chances, idle counts, pact settlement reserves and winners
by its own code, and compares after every act. No src rule function is
used to check another src rule function (allocations stored on a pact are
read as data for reserved-army / reserve checks).
"""
from __future__ import annotations

import hashlib
import inspect
import itertools
import math
import random
from functools import lru_cache

import pytest

from pactbreaker import dice as dice_mod
from pactbreaker import engine, odds, pacts, plague, settings as settings_mod
from pactbreaker import talk, victory, views, worldgen, worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice, ScriptedDice
from pactbreaker.model import Phase, RuleError


# --------------------------------------------------------------------------
# Independent odds: enumerate every dice result, DP over (armies, defenders)
# --------------------------------------------------------------------------

def _dist(na: int, nd: int):
    counts = {}
    for a_roll in itertools.product(range(1, 7), repeat=na):
        a_sorted = sorted(a_roll, reverse=True)
        for d_roll in itertools.product(range(1, 7), repeat=nd):
            d_sorted = sorted(d_roll, reverse=True)
            wins = sum(1 for x, y in zip(a_sorted, d_sorted) if x > y)
            key = (min(na, nd) - wins, wins)
            counts[key] = counts.get(key, 0) + 1
    total = 6 ** (na + nd)
    return {k: v / total for k, v in counts.items()}


_DISTS = {}


def _dist_cached(na, nd):
    if (na, nd) not in _DISTS:
        _DISTS[(na, nd)] = _dist(na, nd)
    return _DISTS[(na, nd)]


@lru_cache(maxsize=None)
def _cap(a: int, d: int, loss: int, max_loss, ad: int, dd: int) -> float:
    if d <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if max_loss is not None and loss >= max_loss:
        return 0.0
    out = 0.0
    for (al, dl), p in _dist_cached(min(ad, a), min(dd, d)).items():
        if d - dl <= 0:
            out += p
        else:
            out += p * _cap(a - al, d - dl, loss + al, max_loss, ad, dd)
    return out


def ref_capture(attackers: int, defenders: int, max_loss=None, ad: int = 3, dd: int = 2) -> float:
    if defenders <= 0:
        return 1.0
    if attackers <= 0 or (max_loss is not None and max_loss <= 0):
        return 0.0
    return _cap(attackers, defenders, 0, max_loss, ad, dd)


def _approx(a, b, tol=1e-9):
    return abs(a - b) <= tol


def _key(seed: int) -> bytes:
    return hashlib.sha256(f"23a-{seed}".encode()).digest()


def _make_game(settings, world, seed: int):
    return engine.Game.new(settings, world, SecretDice(_key(seed)), [f"P{i}" for i in range(settings.players)])


# --------------------------------------------------------------------------
# Referee
# --------------------------------------------------------------------------

class Referee:
    def __init__(self, game):
        self.game = game
        self.s = game.state.settings
        self.world = game.state.world
        self.owner = None
        self.armies = None
        self.round = 1
        self.alive = set(range(len(game.state.players)))
        self.kept = {i: 0 for i in range(len(game.state.players))}
        self.broken = {i: 0 for i in range(len(game.state.players))}
        self.idle = {i: 0 for i in range(len(game.state.players))}
        self.level = {i: 0 for i in range(len(game.state.players))}
        self.reserve = {i: 0 for i in range(len(game.state.players))}
        self.pacts = {}  # id -> dict
        self.initial_total = 0
        self.placed_total = 0
        self.roll_losses = 0
        self.plague_losses = 0
        self.turn_fail = 1.0
        self.turn_captured = False
        self.turn_captured_from = []
        self.turn_best = 0.0
        self.current = None
        self.pending_turn = []
        self.armies_left_totals = {}
        self.batch_pact_ended = {}
        self.batch_pact_broken = set()
        self._batch_had_turn_ended = False
        self._batch_had_final_plague = False
        self._batch_eliminations = []
        self._batch_eliminated_seats = set()
        self._final_before = {}
        self._final_alive_before = set()
        self._reserved_snap = {}
        self._before_pacts = {}
        self._process(game.events)
        self._finish_batch()

    # -- snapshots ---------------------------------------------------------
    def _reserved_snapshot(self):
        snap = {}
        for pact in self.game.state.pacts:
            if pact.status == "active" and not pact.collected:
                for part in (pact.stakes, pact.sweeteners):
                    for seat_alloc in part.values():
                        for t, n in seat_alloc:
                            snap[t] = snap.get(t, 0) + n
        return snap

    def begin(self):
        self._reserved_snap = self._reserved_snapshot()
        self._before_pacts = {
            p.id: (p.status, p.collected, {k: [list(x) for x in v] for k, v in p.stakes.items()},
                   {k: [list(x) for x in v] for k, v in p.sweeteners.items()},
                   list(p.tried), list(p.reachable))
            for p in self.game.state.pacts
        }
        self.armies_left_totals = {}
        self.batch_pact_ended = {}
        self.batch_pact_broken = set()
        self._batch_had_turn_ended = False
        self._batch_had_final_plague = False
        self._batch_eliminations = []
        self._batch_eliminated_seats = set()
        self._pending_armies_left = {}
        self._pact_broken_left = {}
        self._pact_ended_left = {}
        self._pact_void_ids = set()
        self._final_before = {}
        self._final_alive_before = set()

    def commit(self, events):
        self._process(events)
        self._finish_batch()

    # -- helpers -----------------------------------------------------------
    def _fail(self, msg):
        raise AssertionError(f"referee: {msg}")

    def _free_ref(self, t):
        return max(0, self.armies[t] - 1)

    def _free_snap(self, t):
        return max(0, self.armies[t] - max(1, self._reserved_snap.get(t, 0) + 1))

    def _best(self, owner, armies, seat, due, target=None):
        best = 0.0
        for t in range(len(owner)):
            if owner[t] != seat:
                continue
            for nb in self.world.neighbours(t):
                if nb < 0 or nb >= len(owner) or owner[nb] == seat:
                    continue
                if target is not None and owner[nb] != target:
                    continue
                defenders = 0 if owner[nb] is None else max(0, armies[nb])
                chance = ref_capture(max(0, armies[t] - 1) + due, defenders,
                                     ad=self.s.attack_dice, dd=self.s.defend_dice)
                best = max(best, chance)
        return best

    def _reinforcement(self, owner, seat):
        owned = [t for t, o in enumerate(owner) if o == seat]
        due = max(self.s.min_reinforcement, len(owned) // self.s.territory_divisor) \
            if self.s.territory_divisor > 0 else self.s.min_reinforcement
        for r in self.world.regions:
            members = [t.id for t in self.world.territories if t.region == r.id]
            if members and all(owner[t] == seat for t in members):
                due += r.bonus
        if self.s.escalation_start and self.s.escalation_start > 0 and self.round >= self.s.escalation_start:
            every = self.s.escalation_every if self.s.escalation_every > 0 else 1
            due += self.s.escalation_amount * ((self.round - self.s.escalation_start) // every + 1)
        return due

    def _yield(self, seat):
        per = self.s.pact_yield
        if not isinstance(per, int) or isinstance(per, bool) or not 1 <= per <= 3:
            return 0
        if len(self.alive) <= 2:
            return 0
        partners = set()
        for rec in self.pacts.values():
            if rec["status"] != "active" or rec["terms"].get("kind") != "ceasefire" or rec["terms"].get("secret"):
                continue
            if seat not in rec["parties"] or seat not in self.alive:
                continue
            partner = rec["parties"][0] if rec["parties"][1] == seat else rec["parties"][1]
            if partner in partners or partner not in self.alive:
                continue
            if not (rec["signed_round"] < self.round <= rec["last_round"]):
                continue
            partners.add(partner)
        return per * len(partners)

    def _idle_for_current_turn(self):
        need = self.s.effort_share * self.turn_best
        return not (self.turn_captured or (need > 0 and (1.0 - self.turn_fail) >= need))

    def _check_last_army(self, pre, lost_map, owner_after):
        # If a territory above 1 survives, no last army may have been taken.
        if any(n > 1 for n in owner_after.values()):
            for t, n in lost_map.items():
                if n and pre.get(t, 0) == 1:
                    self._fail(f"plague took last army of {t} while another territory stayed above 1")

    # -- event processing ---------------------------------------------------
    def _process(self, events):
        for e in events:
            d = e["data"]
            typ = e["type"]
            if typ == "game_started":
                self.owner = list(d["owner"])
                self.armies = list(d["armies"])
                self.round = 1
                self.initial_total = sum(self.armies)
                if d["fingerprint"] != self.game.dice.fingerprint():
                    self._fail("game_started fingerprint mismatch")
                for t, o in enumerate(self.owner):
                    if (o is None) != (self.armies[t] == 0):
                        self._fail("starting armies/owner mismatch")
                    if o is not None and self.armies[t] != self.s.start_armies:
                        self._fail("starting armies mismatch")
                if sorted(d["order"]) != list(range(len(self.alive))):
                    self._fail("bad turn order in game_started")
            elif typ == "turn_started":
                self.pending_turn.append({
                    "event": e, "seat": e["seat"], "round": e["round"], "due": d["armies_due"],
                    "best": d["best_chance"], "owner": list(self.owner), "armies": list(self.armies)})
                self.turn_fail = 1.0
                self.turn_captured = False
                self.turn_captured_from = []
            elif typ == "placed":
                for p in d["placements"]:
                    if self.owner[p["territory"]] != e["seat"]:
                        self._fail("placed on a foreign territory")
                    if p["armies"] < 1:
                        self._fail("placed less than 1")
                    self.armies[p["territory"]] += p["armies"]
                    self.placed_total += p["armies"]
            elif typ == "attack_started":
                src, dst = d["from"], d["to"]
                if self.owner[src] != e["seat"] or self.owner[dst] != d["defender"]:
                    self._fail("attack_started owners mismatch")
                if dst not in self.world.neighbours(src) or self.owner[dst] == e["seat"]:
                    self._fail("attack_started adjacency/own target")
                if d["armies"] != self.armies[src] or d["defenders"] != self.armies[dst]:
                    self._fail("attack_started army numbers mismatch")
                if self._free_snap(src) < 1:
                    self._fail("attack_started with no free army")
                self.current = {"from": src, "to": dst, "defender": d["defender"],
                                "free_before": self._free_snap(src), "defenders_before": d["defenders"],
                                "last_dice": 0, "captured": False}
            elif typ == "roll":
                if self.current is None or d["from"] != self.current["from"] or d["to"] != self.current["to"]:
                    self._fail("roll without attack_started")
                if list(d["attack"]) != sorted(d["attack"], reverse=True) or list(d["defend"]) != sorted(d["defend"], reverse=True):
                    self._fail("rolls not sorted descending")
                if len(d["attack"]) > self.s.attack_dice or len(d["defend"]) > self.s.defend_dice:
                    self._fail("too many dice in roll")
                al = dl = 0
                for x, y in zip(d["attack"], d["defend"]):
                    if x > y:
                        dl += 1
                    else:
                        al += 1
                if al != d["attack_loss"] or dl != d["defend_loss"]:
                    self._fail("roll losses do not follow the dice")
                self.armies[d["from"]] -= al
                self.armies[d["to"]] -= dl
                self.roll_losses += al + dl
                self.current["last_dice"] = len(d["attack"])
            elif typ == "conquered":
                if self.current is None:
                    self._fail("conquered without attack")
                if d["previous_owner"] != self.owner[d["to"]] or d["previous_owner"] != self.current["defender"]:
                    self._fail("conquered previous_owner mismatch")
                if d["armies"] < 1:
                    self._fail("conquered with fewer than 1 army")
                self.armies[d["from"]] -= d["armies"]
                self.armies[d["to"]] = d["armies"]
                self.owner[d["to"]] = e["seat"]
                if self.current["defender"] is not None:
                    self.turn_captured = True
                    if self.current["defender"] not in self.turn_captured_from:
                        self.turn_captured_from.append(self.current["defender"])
                self.current["captured"] = True
            elif typ == "attack_ended":
                if self.current is None:
                    self._fail("attack_ended without attack")
                if d["captured"] != self.current["captured"]:
                    self._fail("attack_ended captured mismatch")
                if d["captured"] or self.current["defenders_before"] <= 0:
                    expect = 1.0
                elif d["lost"] <= 0:
                    expect = 0.0
                else:
                    expect = ref_capture(self.current["free_before"], self.current["defenders_before"],
                                         max_loss=d["lost"], ad=self.s.attack_dice, dd=self.s.defend_dice)
                if not _approx(d["chance"], expect):
                    self._fail(f"attack chance {d['chance']} != independent {expect}")
                self.turn_fail *= 1.0 - expect
                if not _approx(d["turn_chance"], 1.0 - self.turn_fail):
                    self._fail("turn_chance mismatch")
                if not _approx(d["needed"], self.s.effort_share * self.turn_best):
                    self._fail("needed mismatch (turn_best not yet set for placement turns)")
                if d["real_try"] != (self.turn_captured or (self.turn_best > 0 and (1.0 - self.turn_fail) >= self.s.effort_share * self.turn_best)):
                    self._fail("real_try mismatch")
                self.current = None
            elif typ == "moved":
                if self.owner[d["from"]] != e["seat"] or self.owner[d["to"]] != e["seat"]:
                    self._fail("moved endpoints not owned")
                if d["armies"] < 1 or d["armies"] > self._free_snap(d["from"]):
                    self._fail("moved too many armies")
                # path through own territories (BFS)
                seen, queue = {d["from"]}, [d["from"]]
                ok = d["to"] in self.world.neighbours(d["from"])
                while queue and not ok:
                    cur = queue.pop()
                    for nb in self.world.neighbours(cur):
                        if nb == d["to"]:
                            ok = True
                        elif self.owner[nb] == e["seat"] and nb not in seen:
                            seen.add(nb)
                            queue.append(nb)
                if not ok:
                    self._fail("moved without a path through own territories")
                self.armies[d["from"]] -= d["armies"]
                self.armies[d["to"]] += d["armies"]
            elif typ == "armies_left":
                self.armies_left_totals[d["seat"]] = self.armies_left_totals.get(d["seat"], 0) + sum(n for _t, n in d["territories"])
                self._pending_armies_left[d["seat"]] = self._pending_armies_left.get(d["seat"], 0) + sum(n for _t, n in d["territories"])
                for t, n in d["territories"]:
                    if self.owner[t] != d["seat"]:
                        self._fail("armies_left from a territory no longer owned")
                    self.armies[t] -= n
                    if self.armies[t] < 1:
                        self._fail("armies_left took the last army of a territory")
            elif typ == "black_death":
                pre = {t: self.armies[t] for t in range(len(self.owner)) if self.owner[t] == e["seat"]}
                total_pre = sum(pre.values())
                if not (self.s.black_death and e["round"] < (self.s.final_plague_round or 0) or
                        (self.s.final_plague_round == 0 and self.s.black_death)):
                    pass
                if self.s.final_plague_round and self.s.final_plague_round > 0 and e["round"] >= self.s.final_plague_round:
                    self._fail("black_death in a final-plague round")
                idle = self._idle_for_current_turn()
                streak = self.idle[e["seat"]] + 1 if idle else 0
                if not idle or streak < self.s.idle_turns:
                    self._fail("black_death without enough idle turns")
                expect = self.s.plague_first * self.s.plague_growth ** self.level[e["seat"]]
                if d["loss"] != min(expect, total_pre) or d["loss"] != sum(n for _t, n in d["territories"]):
                    self._fail(f"black_death loss {d['loss']} != expected {min(expect, total_pre)}")
                lost = dict(d["territories"])
                for t, n in d["territories"]:
                    self.armies[t] -= n
                    if self.armies[t] == 0:
                        self.owner[t] = None
                if sorted(t for t, n in d["territories"] if self.armies[t] == 0) != sorted(d["emptied"]):
                    self._fail("black_death emptied mismatch")
                self._check_last_army(pre, lost, {t: self.armies[t] for t in range(len(self.owner)) if self.owner[t] == e["seat"]})
                if d["loss"] > 0:
                    self.level[e["seat"]] += 1
                self.plague_losses += d["loss"]
            elif typ == "final_plague":
                self._batch_had_final_plague = True
                self._final_alive_before = set(self.alive)
                self._final_before = {seat: (sum(1 for o in self.owner if o == seat),
                                             sum(a for o, a in zip(self.owner, self.armies) if o == seat))
                                      for seat in self.alive}
                if not self.s.final_plague_round or e["round"] < self.s.final_plague_round:
                    self._fail("final_plague before its round")
                final_loss = self.s.plague_first * self.s.plague_growth ** (e["round"] - self.s.final_plague_round)
                pre_by_seat = {}
                for seat in list(self.alive):
                    pre_by_seat[seat] = {t: self.armies[t] for t in range(len(self.owner)) if self.owner[t] == seat}
                for seat in list(self.alive):
                    would = self.s.plague_first * self.s.plague_growth ** self.level[seat] \
                        if (self.s.black_death and self.idle[seat] >= self.s.idle_turns) else 0
                    expect = min(max(final_loss, would), sum(pre_by_seat[seat].values()))
                    if d["losses"].get(seat) != expect:
                        self._fail(f"final_plague loss for {seat}: {d['losses'].get(seat)} != {expect}")
                for t, n in d["territories"]:
                    self.armies[t] -= n
                    if self.armies[t] == 0:
                        self.owner[t] = None
                agg = {}
                for t, n in d["territories"]:
                    agg[t] = agg.get(t, 0) + n
                for seat, pre in pre_by_seat.items():
                    lost_here = {t: n for t, n in agg.items() if t in pre}
                    if sum(lost_here.values()) != d["losses"][seat]:
                        self._fail("final_plague territories do not sum to losses")
                    self._check_last_army(pre, lost_here,
                                          {t: self.armies[t] for t in range(len(self.owner)) if self.owner[t] == seat})
                    would = self.s.plague_first * self.s.plague_growth ** self.level[seat] \
                        if (self.s.black_death and self.idle[seat] >= self.s.idle_turns) else 0
                    if would > 0 and d["losses"][seat] > 0:
                        self.level[seat] += 1
                if sorted(t for t, n in d["territories"] if self.armies[t] == 0) != sorted(d["emptied"]):
                    self._fail("final_plague emptied mismatch")
                self.plague_losses += sum(d["losses"].values())
            elif typ == "eliminated":
                if self.owner and any(o == d["seat"] for o in self.owner):
                    self._fail("eliminated a player who still owns land")
                if d["seat"] not in self.alive:
                    self._fail("eliminated a player twice")
                self.alive.discard(d["seat"])
                self._batch_eliminated_seats.add(d["seat"])
                if self._batch_had_final_plague:
                    self._batch_eliminations.append((d["seat"], d["rank"]))
                elif d["rank"] != len(self.alive) + 1:
                    self._fail(f"elimination rank {d['rank']} != {len(self.alive) + 1}")
            elif typ == "pact_signed":
                terms = d["terms"]
                self.pacts[d["pact_id"]] = {"parties": (d["a"], d["b"]), "terms": terms,
                                            "signed_round": e["round"],
                                            "last_round": (e["round"] + terms["rounds"]) if terms.get("kind") != "end_pact" else None,
                                            "status": "active"}
                if terms.get("kind") != "end_pact" and d["pact_id"] in self.pacts and self.pacts[d["pact_id"]]["last_round"] != e["round"] + terms["rounds"]:
                    self._fail("pact last_round mismatch")
                expect_vis = [d["a"], d["b"]] if terms.get("secret") else None
                if e["visible_to"] != expect_vis:
                    self._fail("pact_signed visibility mismatch")
            elif typ == "pact_broken":
                if d["by"] not in self.pacts.get(d["pact_id"], {}).get("parties", ()):
                    self._fail("pact_broken by a non-party")
                self.broken[d["by"]] += 1
                self._pact_broken_left[d["pact_id"]] = dict(self._pending_armies_left)
                self.batch_pact_broken.add(d["pact_id"])
                if d["pact_id"] in self.pacts:
                    self.pacts[d["pact_id"]]["status"] = "broken"
                if e["visible_to"] is not None:
                    self._fail("pact_broken must be public")
            elif typ == "pact_ended":
                self._pact_ended_left[d["pact_id"]] = dict(self._pending_armies_left)
                self._pending_armies_left = {}
                self.batch_pact_ended[d["pact_id"]] = d
                for seat in d["kept"]:
                    self.kept[seat] += 1
                rec = self.pacts.get(d["pact_id"])
                if rec and d["reason"] == "eliminated" and any(p in self._batch_eliminated_seats for p in rec["parties"]):
                    self._pact_void_ids.add(d["pact_id"])
                if rec:
                    if d["reason"] == "eliminated" and any(p in self._batch_eliminated_seats for p in rec["parties"]):
                        rec["status"] = "void"
                    elif d["reason"] == "eliminated" and rec["terms"].get("kind") == "joint_target" \
                            and rec["terms"].get("target") not in rec["parties"]:
                        rec["status"] = "broken" if d["pact_id"] in self.batch_pact_broken else "ended"
                    elif d["reason"] == "eliminated":
                        rec["status"] = "void"
                    else:
                        rec["status"] = "broken" if d["pact_id"] in self.batch_pact_broken else "ended"
                    expect_vis = list(rec["parties"]) if rec["terms"].get("secret") else None
                    if e["visible_to"] != expect_vis:
                        self._fail("pact_ended visibility mismatch")
            elif typ == "turn_ended":
                self._batch_had_turn_ended = True
                idle = self._idle_for_current_turn()
                streak = self.idle[e["seat"]] + 1 if idle else 0
                expect_loss = self.s.plague_first * self.s.plague_growth ** self.level[e["seat"]] if self.s.black_death else None
                if d["idle"] != (streak > 0) or d["idle_streak"] != streak or d["next_loss"] != expect_loss:
                    self._fail(f"turn_ended idle/next_loss {d} != streak {streak} next {expect_loss}")
                self.idle[e["seat"]] = streak
            elif typ == "round_ended":
                if d["round"] != self.round:
                    self._fail("round_ended round mismatch")
                self.round += 1
            elif typ == "game_over":
                if sorted(d["ranking"]) != list(range(len(self.game.state.players))):
                    self._fail("game_over ranking is not a permutation")
                if self.alive == {d["winner"]} and d["winner"] is not None:
                    pass
                elif d["winner"] is not None and self.s.win_mode == "domination" and len(self.alive) > 1:
                    if len([o for o in self.owner if o == d["winner"]]) / len(self.owner) < self.s.domination_share - 1e-9:
                        self._fail("domination winner below the share")
                elif d["winner"] is not None and self.s.win_mode == "round_limit" and len(self.alive) > 1:
                    scores = {}
                    for seat in self.alive:
                        sc = sum(1 for o in self.owner if o == seat)
                        for r in self.world.regions:
                            mem = [t.id for t in self.world.territories if t.region == r.id]
                            if mem and all(self.owner[t] == seat for t in mem):
                                sc += r.bonus
                        scores[seat] = sc
                    if scores[d["winner"]] != max(scores.values()):
                        self._fail("round_limit winner does not have the best score")
                if d["winner"] is not None and self.game.state.players[d["winner"]].rank != 1:
                    self._fail("winner rank is not 1")
            elif typ == "dice_revealed":
                if hasattr(self.game.dice, "key") and d["key"] != self.game.dice.key.hex():
                    self._fail("dice_revealed key mismatch")
                if hasattr(self.game.dice, "fingerprint") and d["fingerprint"] != self.game.dice.fingerprint():
                    self._fail("dice_revealed fingerprint mismatch")
            elif typ == "message":
                if d["to"] == "all" and e["visible_to"] is not None:
                    self._fail("public message not public")
                if d["to"] != "all" and e["visible_to"] != [d["from"], d["to"]]:
                    self._fail("private message visibility mismatch")
            elif typ in ("reply", "offer", "answer"):
                if typ == "offer" and set(e["visible_to"] or []) != {d["from"], d["to"]}:
                    self._fail("offer visibility mismatch")
                if typ == "answer" and set(e["visible_to"] or []) != {d["from"], d["to"]}:
                    self._fail("answer visibility mismatch")
            elif typ in ("talked", "placed", "attack_started", "roll", "conquered", "attack_ended",
                         "moved", "armies_left", "fallback", "pact_conflict", "turn_started", "round_ended"):
                pass
            else:
                self._fail(f"unknown event type {typ}")

    # -- after a batch ------------------------------------------------------
    def _finish_batch(self):
        if self._batch_had_final_plague and self._batch_eliminations:
            dead = sorted((seat for seat, _r in self._batch_eliminations),
                          key=lambda seat: (-self._final_before[seat][0], -self._final_before[seat][1], seat))
            survivors = self._final_alive_before - set(dead)
            for i, seat in enumerate(dead):
                expect = len(survivors) + 1 + i
                got = dict(self._batch_eliminations)[seat]
                if got != expect:
                    self._fail(f"final-plague elimination rank for {seat}: {got} != {expect}")
        self._reserve_deltas()
        # verify deferred turn_started dues / best chances
        for pend in self.pending_turn:
            e, seat, owner, armies = pend["event"], pend["seat"], pend["owner"], pend["armies"]
            position = self.game.state.order.index(seat)
            pool = self.s.start_pool * sum(1 for o in owner if o == seat) + self.s.late_bonus * position
            if len(self.game.state.order) == 2 and position == 0:
                pool -= self.s.duel_handicap
            pool = max(0, pool)
            if self.game.state.phase == Phase.PLACEMENT:
                if pend["due"] != pool or pend["best"] != 0.0:
                    self._fail(f"placement turn_started due {pend['due']} != pool {pool} / best {pend['best']}")
            else:
                expect = self._reinforcement(owner, seat) + self.reserve[seat] + self._yield(seat)
                best = self._best(owner, armies, seat, pend["due"])
                if pend["due"] != expect or not _approx(pend["best"], best):
                    self._fail(f"reinforce turn_started due {pend['due']} != {expect} (yield {self._yield(seat)}), best {pend['best']} != {best}")
            self.turn_best = self._best(owner, armies, seat, pend["due"]) if self.game.state.phase != Phase.PLACEMENT else 0.0
            if self.game.state.phase != Phase.PLACEMENT:
                self.reserve[seat] = 0
        self.pending_turn = []
        state = self.game.state
        if self.owner is not None and (self.owner != list(state.owner) or self.armies != list(state.armies)):
            self._fail(f"board mismatch ref owner={self.owner} armies={self.armies} vs state {state.owner} {state.armies}")
        if {p.seat for p in state.players if p.alive} != self.alive:
            self._fail("alive set mismatch")
        for p in state.players:
            if p.idle_streak != self.idle[p.seat] or p.plague_level != self.level[p.seat] \
                    or p.reserve != self.reserve[p.seat] or p.pacts_kept != self.kept[p.seat] \
                    or p.pacts_broken != self.broken[p.seat]:
                self._fail(f"player {p.seat} counters mismatch: state idle={p.idle_streak} level={p.plague_level} "
                           f"reserve={p.reserve} kept={p.pacts_kept} broken={p.pacts_broken} vs ref "
                           f"{self.idle[p.seat]} {self.level[p.seat]} {self.reserve[p.seat]} {self.kept[p.seat]} {self.broken[p.seat]}")
        # reserved armies, from pact allocations (data, not model.reserved)
        for t in range(len(state.armies)):
            expect_res = sum(n for pact in state.pacts if pact.status == "active" and not pact.collected
                             for part in (pact.stakes, pact.sweeteners) for tt, n in part.get(state.owner[t], ()) if tt == t) \
                if state.owner[t] is not None else 0
            if state.reserved(t) != expect_res:
                self._fail(f"reserved({t}) = {state.reserved(t)} != {expect_res}")
        if self._batch_had_turn_ended and any(p.status == "active" and not p.collected for p in state.pacts):
            self._fail("an active pact was not collected by the end of a turn")
        for pact in state.pacts:
            rec = self.pacts.get(pact.id)
            if rec is None:
                self._fail(f"state pact {pact.id} never appeared in pact_signed")
            if rec["signed_round"] != pact.signed_round or (rec["last_round"] is not None and rec["last_round"] != pact.last_round):
                self._fail(f"pact {pact.id} round fields mismatch")
            if rec["status"] != pact.status:
                self._fail(f"pact {pact.id} status ref {rec['status']} != state {pact.status}")
            for seat, alloc in list(pact.stakes.items()) + list(pact.sweeteners.items()):
                if pact.collected and sum(n for _t, n in alloc) > pact.terms.get("stakes", {}).get(str(seat), pact.terms.get("stakes", {}).get(seat, 0)) \
                        + (sum(n for _t, n in pact.sweeteners.get(seat, ())) if alloc is pact.stakes.get(seat) else 0):
                    pass  # allocation-vs-terms checked more precisely below
            if sum(n for alloc in pact.stakes.values() for _t, n in alloc) > sum(
                    v for k, v in pact.terms.get("stakes", {}).items() if str(k) in (str(pact.a), str(pact.b))):
                self._fail(f"pact {pact.id} collected stakes exceed terms")
        # conservation upper bound: armies cannot be created
        board_plus = sum(state.armies) + sum(p.reserve for p in state.players) + sum(
            n for pact in state.pacts if pact.collected and pact.status == "active"
            for alloc in pact.stakes.values() for _t, n in alloc)
        ceiling = self.initial_total + self.placed_total - self.roll_losses - self.plague_losses
        if board_plus > ceiling + 1e-9:
            self._fail(f"army conservation violated: board+reserve+collected {board_plus} > {ceiling}")
        if state.phase == Phase.OVER and state.winner is not None and state.players[state.winner].rank != 1:
            self._fail("winner rank not 1 at end")

    def _reserve_deltas(self):
        after = {
            p.id: (p.status, p.collected, {k: [list(x) for x in v] for k, v in p.stakes.items()},
                   {k: [list(x) for x in v] for k, v in p.sweeteners.items()}, list(p.tried), list(p.reachable),
                   p.a, p.b, p.terms)
            for p in self.game.state.pacts
        }
        for pid, (a_status, a_coll, a_stakes, a_sweet, a_tried, a_reach, a_a, a_b, a_terms) in after.items():
            before = self._before_pacts.get(pid)
            if before is None:
                continue
            b_status, b_coll, b_stakes, b_sweet, _bt, _br = before
            if b_status == a_status and b_coll == a_coll:
                continue
            parties = (a_a, a_b)
            other = lambda seat: a_b if seat == a_a else a_a
            if not b_coll and a_coll:
                for party in parties:
                    self.reserve[other(party)] += sum(n for _t, n in a_sweet.get(party, ()))
            ended = self.batch_pact_ended.get(pid)
            if ended is not None and pid in self._pact_void_ids:
                if b_coll or (not b_coll and a_coll):
                    partner = next((seat for seat in parties if seat in self.alive), None)
                    if partner is not None:
                        self.reserve[partner] += sum(n for _t, n in a_stakes.get(partner, ()))
                continue
            if a_status == "broken" and b_status == "active" and ended is None:
                breaker = next((d for d in []), None)
                # find breaker from pact_broken events is not retained; use broken_by
                pact_obj = next(p for p in self.game.state.pacts if p.id == pid)
                breaker, victim = pact_obj.broken_by, other(pact_obj.broken_by)
                if b_coll:
                    self.reserve[victim] += sum(n for alloc in (b_stakes.get(breaker, ()), b_stakes.get(victim, ())) for _t, n in alloc)
                else:
                    self.reserve[victim] += self._pact_broken_left.get(pid, {}).get(breaker, 0)
            if ended is not None and a_terms.get("kind") == "joint_target":
                reason = ended["reason"]
                if a_coll:
                    for party in parties:
                        if party in a_tried or party not in a_reach or reason != "time":
                            self.reserve[party] += sum(n for _t, n in a_stakes.get(party, ()))
                        elif other(party) in a_tried:
                            self.reserve[other(party)] += sum(n for _t, n in a_stakes.get(party, ()))
                elif not b_coll and not a_coll:
                    if a_status == "ended":
                        for party in parties:
                            self.reserve[other(party)] += self._pact_ended_left.get(pid, {}).get(party, 0)
                    else:
                        for party in parties:
                            if reason == "time" and party in a_reach and party not in a_tried and other(party) in a_tried:
                                self.reserve[other(party)] += self._pact_ended_left.get(pid, {}).get(party, 0)
            elif ended is not None and ended["reason"] == "eliminated":
                if b_coll or (not b_coll and a_coll):
                    partner = next((seat for seat in parties if seat in self.alive), None)
                    if partner is not None:
                        self.reserve[partner] += sum(n for _t, n in a_stakes.get(partner, ()))
            elif ended is not None:
                if a_coll or b_coll:
                    for party in parties:
                        self.reserve[party] += sum(n for _t, n in a_stakes.get(party, ()))
                elif ended["reason"] in ("agreed", "last_two", "replaced"):
                    for party in parties:
                        self.reserve[other(party)] += self._pact_ended_left.get(pid, {}).get(party, 0)


# --------------------------------------------------------------------------
# Drivers
# --------------------------------------------------------------------------

def _play_with(game, choose, max_actions=800):
    ref = Referee(game)
    for _ in range(max_actions):
        if game.state.phase == Phase.OVER:
            return ref
        waiting = game.awaiting()
        if not waiting:
            break
        seat = waiting[0]["seat"]
        ref.begin()
        action = choose(game, seat)
        events = game.act(seat, action)
        ref.commit(events)
    raise AssertionError("game did not finish")


def _bot_choose(bots):
    return lambda game, seat: bots[seat].act(game, seat)


def _random_legal_choose(rng):
    def choose(game, seat):
        state = game.state
        if state.turn.open:
            entry = next(e for e in state.turn.open if e["to"] == seat)
            if entry["kind"] == "message":
                return {"type": "reply", "id": entry["id"], "text": rng.choice([None, "noted", "hello"])}
            if rng.random() < 0.35:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            terms = entry["terms"]
            if rng.random() < 0.25 and state.turn.seat != seat and state.turn.offers_made.get(seat, 0) < state.settings.offers_per_pact:
                return {"type": "answer", "id": entry["id"], "answer": "counter",
                        "terms": {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {}, "sweeteners": {}},
                        "sources": []}
            sources = _sources_for(rng, state, seat, terms)
            if sources is None:
                return {"type": "answer", "id": entry["id"], "answer": "refuse"}
            return {"type": "answer", "id": entry["id"], "answer": "accept", "sources": sources}
        phase = state.phase
        if phase == Phase.PLACEMENT or phase == Phase.REINFORCE:
            if state.settings.pacts and phase == Phase.REINFORCE and rng.random() < 0.25 and state.turn.messages < state.settings.messages_per_turn:
                offer = _make_offer(rng, state, seat)
                if offer is not None:
                    return offer
            if phase == Phase.REINFORCE and rng.random() < 0.1 and state.turn.messages < state.settings.messages_per_turn \
                    and state.turn.public_messages < state.settings.public_messages_per_turn:
                return {"type": "message", "to": "all", "text": "hello"}
            due = state.turn.armies_due
            owned = state.owned(seat)
            if due <= 0 or not owned:
                return {"type": "place", "placements": []}
            placed = {}
            for _ in range(due):
                t = rng.choice(owned)
                placed[t] = placed.get(t, 0) + 1
            return {"type": "place", "placements": [{"territory": t, "armies": n} for t, n in sorted(placed.items())]}
        if phase == Phase.ATTACK:
            if rng.random() < 0.08 and state.turn.messages < state.settings.messages_per_turn \
                    and state.turn.public_messages < state.settings.public_messages_per_turn:
                return {"type": "message", "to": "all", "text": "hi"}
            attacks = game.attacks(seat)
            if attacks and rng.random() < 0.7:
                c = rng.choice(attacks)
                action = {"type": "attack", "from": c["from"], "to": c["to"], "stop_when_armies_left": 1}
                if rng.random() < 0.3:
                    action["advance"] = rng.randint(1, max(1, state.armies[c["from"]]))
                return action
            return {"type": "end_attacks"}
        if phase == Phase.MOVE:
            pairs = [(f, t) for f in state.owned(seat) if state.free_armies(f) > 0
                     for t in state.world.neighbours(f) if state.owner[t] == seat]
            if pairs and rng.random() < 0.5:
                f, t = rng.choice(pairs)
                return {"type": "move", "from": f, "to": t, "armies": rng.randint(1, state.free_armies(f))}
            return {"type": "end_turn"}
        return {"type": "end_turn"}
    return choose


def _sources_for(rng, state, seat, terms):
    need = int(terms.get("stakes", {}).get(seat, terms.get("stakes", {}).get(str(seat), 0))) + \
        int(terms.get("sweeteners", {}).get(seat, terms.get("sweeteners", {}).get(str(seat), 0)))
    if need <= 0:
        return []
    out, remaining = [], need
    for t in sorted(state.owned(seat), key=lambda t: -state.armies[t]):
        if remaining <= 0:
            break
        capacity = state.armies[t] - state.reserved(t) - 1
        if capacity > 0:
            take = min(remaining, capacity)
            out.append({"territory": t, "armies": take})
            remaining -= take
    return out if remaining == 0 else None


def _make_offer(rng, state, seat):
    enemies = sorted({state.owner[t] for f in state.owned(seat) for t in state.world.neighbours(f)
                      if state.owner[t] is not None and state.owner[t] != seat})
    if not enemies:
        return None
    other = rng.choice(enemies)
    if state.turn.offers_made.get(other, 0) >= state.settings.offers_per_pact:
        return None
    kind = rng.choice(["ceasefire", "shared_border", "joint_target"])
    stakes = {str(seat): rng.choice([0, 0, 1]), str(other): rng.choice([0, 1])}
    sweet = {str(seat): rng.choice([0, 1]), str(other): rng.choice([0, 1])}
    terms = {"kind": kind, "rounds": rng.choice([1, 2, 3]), "secret": rng.random() < 0.5,
             "stakes": stakes, "sweeteners": sweet}
    if kind == "shared_border":
        borders = []
        for t in sorted(set(state.owned(seat)) | set(state.owned(other))):
            if any(state.owner[n] == other if state.owner[t] == seat else state.owner[n] == seat
                   for n in state.world.neighbours(t)):
                borders.append(t)
        if not borders:
            return None
        terms.update({"max_armies": rng.choice([2, 3]), "borders": borders})
    if kind == "joint_target":
        targets = [p.seat for p in state.players if p.alive and p.seat not in (seat, other)]
        if not targets:
            return None
        terms["target"] = rng.choice(targets)
    sources = _sources_for(rng, state, seat, terms)
    if sources is None:
        return None
    return {"type": "offer", "to": other, "terms": terms, "sources": sources}


# --------------------------------------------------------------------------
# Referee sweeps (each well under 3 s)
# --------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_referee_presets_bot_games():
    world = worldmap.small_map()
    count = 0
    for preset, players in [("quick", 2), ("quick", 4), ("standard", 2), ("standard", 4),
                            ("pure_strategy", 3), ("snake_pit", 4), ("duel", 2)]:
        settings = settings_mod.make(preset, territories=12, regions=3, players=players, final_plague_round=6)
        names = ["random", "greedy", "defender", "opportunist"]
        for seed in range(8):
            bots = {i: BOTS[names[(seed + i) % len(names)]](seed * 10 + i) for i in range(players)}
            _play_with(_make_game(settings, world, 100 + seed), _bot_choose(bots))
            count += 1
    assert count >= 50


@pytest.mark.timeout(30)
def test_referee_win_modes_and_fog_bot_games():
    world = worldmap.small_map()
    for win_mode, changes in [("last_standing", {"final_plague_round": 6}),
                              ("domination", {"final_plague_round": 6, "domination_share": 0.5}),
                              ("round_limit", {"round_limit": 6, "final_plague_round": 0})]:
        for fog in (False, True):
            settings = settings_mod.make("standard", territories=12, regions=3, players=3,
                                         win_mode=win_mode, fog=fog, **changes)
            for seed in range(5):
                bots = {i: BOTS[n](seed * 7 + i) for i, n in enumerate(["greedy", "defender", "random"])}
                _play_with(_make_game(settings, world, 200 + seed), _bot_choose(bots))


@pytest.mark.timeout(30)
def test_referee_random_legal_pact_games():
    world = worldmap.small_map()
    for yield_on in (False, True):
        settings = settings_mod.make("standard", territories=12, regions=3, players=4,
                                     final_plague_round=7, pact_yield=1 if yield_on else 0)
        for seed in range(10):
            _play_with(_make_game(settings, world, 300 + seed), _random_legal_choose(random.Random(seed)))


@pytest.mark.timeout(30)
def test_referee_pacifist_traitor_faker_games():
    world = worldmap.small_map()
    settings = settings_mod.make("standard", territories=12, regions=3, players=4, final_plague_round=7)
    for seed in range(6):
        bots = {i: BOTS[n](seed + i) for i, n in enumerate(["pacifist", "traitor", "faker", "defender"])}
        _play_with(_make_game(settings, world, 400 + seed), _bot_choose(bots))


@pytest.mark.timeout(30)
def test_referee_campaign_generated_world():
    settings = settings_mod.make("campaign", final_plague_round=6)
    world = worldgen.generate(settings)
    bots = {i: BOTS[n](i) for i, n in enumerate(["greedy", "defender", "random", "opportunist", "traitor"])}
    _play_with(_make_game(settings, world, 500), _bot_choose(bots))


@pytest.mark.timeout(30)
def test_referee_many_short_bot_games():
    world = worldmap.small_map()
    settings = settings_mod.make("standard", territories=12, regions=3, players=3, final_plague_round=4)
    names = ["random", "greedy", "defender", "opportunist", "pacifist", "faker", "traitor"]
    for seed in range(150):
        bots = {i: BOTS[names[(seed + i * 2) % len(names)]](seed * 3 + i) for i in range(3)}
        _play_with(_make_game(settings, world, 600 + seed), _bot_choose(bots))


@pytest.mark.timeout(30)
def test_referee_many_short_random_games():
    world = worldmap.small_map()
    settings = settings_mod.make("standard", territories=12, regions=3, players=3,
                                 final_plague_round=5, pact_yield=2)
    for seed in range(90):
        _play_with(_make_game(settings, world, 700 + seed), _random_legal_choose(random.Random(seed)))


# --------------------------------------------------------------------------
# Hand-written edges
# --------------------------------------------------------------------------

def _det_game(owners, armies, rolls=(), picks=(), **changes):
    players = max(o for o in owners if o is not None) + 1
    base = {"players": players, "territories": 12, "regions": 3, "start_pool": 0,
            "final_plague_round": 30}
    base.update(changes)
    settings = settings_mod.make("standard", **base)
    game = engine.Game.new(settings, worldmap.small_map(), ScriptedDice(rolls=rolls, picks=picks),
                           [f"P{i}" for i in range(players)], order=list(range(players)), owner=list(owners))
    game.state.armies = list(armies)
    return game


def _place_all(game, seat, territory):
    due = game.state.turn.armies_due
    if due:
        return game.act(seat, {"type": "place", "placements": [{"territory": territory, "armies": due}]})
    return game.act(seat, {"type": "place", "placements": []})


@pytest.mark.timeout(30)
def test_pact_ends_in_knockout_turn_breaks_not_void():
    owners = [0, 0, 1] + [2] * 9
    armies = [5, 3, 1] + [2] * 9
    game = _det_game(owners, armies, rolls=[6, 5, 4, 1])
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                           "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                 "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert len(game.state.pacts) == 1 and game.state.pacts[0].status == "active"
    events = game.act(0, {"type": "attack", "from": 1, "to": 2})
    types = [e["type"] for e in events]
    assert types.index("pact_broken") < types.index("roll") < types.index("conquered") < types.index("eliminated")
    assert not any(e["type"] == "pact_ended" for e in events)
    pact = game.state.pacts[0]
    assert pact.status == "broken" and pact.broken_by == 0
    assert game.state.players[0].pacts_broken == 1 and game.state.players[1].pacts_kept == 0
    # uncollected break: breaker stake taken off the board to the victim's reserve
    assert game.state.players[1].reserve == 1 and game.state.armies[0] == 7
    assert not game.state.players[1].alive and game.state.phase != Phase.OVER


@pytest.mark.timeout(30)
def test_three_pacts_between_same_two_players():
    owners = [0, 0, 1, 1] + [2] * 8
    armies = [4, 4, 4, 4] + [2] * 8
    game = _det_game(owners, armies)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                           "max_armies": 3, "borders": [1, 2]},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": True, "stakes": {}, "sweeteners": {},
                           "target": 2},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 2, "answer": "accept", "sources": []})
    assert len(game.state.pacts) == 3
    assert all(p.status == "active" for p in game.state.pacts)
    assert {p.terms["kind"] for p in game.state.pacts} == {"ceasefire", "shared_border", "joint_target"}
    assert len({p.id for p in game.state.pacts}) == 3


@pytest.mark.timeout(30)
def test_stale_offer_proposer_sources_rechecked():
    owners = [0, 0, 1, 1] + [2] * 8
    armies = [4, 4, 4, 4] + [2] * 8
    game = _det_game(owners, armies)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                           "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.state.armies[0] = 1  # proposer stake worn down while the offer is open
    before = len(game.events)
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    assert len(game.events) == before and len(game.state.turn.open) == 1 and not game.state.pacts
    game.state.armies[0] = 4
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 1}]})
    assert len(game.state.pacts) == 1


@pytest.mark.timeout(30)
def test_stale_offer_accepter_sources_rechecked():
    owners = [0, 0, 1, 1] + [2] * 8
    armies = [4, 4, 4, 4] + [2] * 8
    game = _det_game(owners, armies)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                           "stakes": {"0": 0, "1": 2}, "sweeteners": {"0": 0, "1": 0}},
                 "sources": []})
    game.state.armies[2] = 1  # acceptor can no longer stake 2 while keeping one
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 2, "armies": 2}]})
    assert len(game.state.turn.open) == 1 and not game.state.pacts


@pytest.mark.timeout(30)
def test_take_armies_never_takes_last_army_while_another_above_one():
    assert plague.take_armies({0: 3, 1: 1}, 2, SecretDice(b"\x07" * 32)) == {0: 2}
    assert plague.take_armies({0: 1, 1: 1}, 1, ScriptedDice(picks=[0])) == {0: 1}
    assert plague.take_armies({0: 2, 1: 1}, 99, SecretDice(b"\x07" * 32)) == {0: 2, 1: 1}
    assert plague.take_armies({}, 3, SecretDice(b"\x07" * 32)) == {}
    assert plague.take_armies({0: 3}, 0, SecretDice(b"\x07" * 32)) == {}


@pytest.mark.timeout(30)
def test_final_plague_one_land_each_all_die_best_before_wins():
    owners = [0, 1, 2] + [None] * 9
    armies = [1, 1, 1] + [0] * 9
    game = _det_game(owners, armies, start_armies=1, final_plague_round=1, picks=[0, 0, 0])
    for seat in (0, 1, 2):
        assert game.state.turn.seat == seat
        _place_all(game, seat, seat)
        game.state.armies[seat] = 1  # one land, one army, as the edge case requires
        game.act(seat, {"type": "end_attacks"})
        game.act(seat, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER and game.state.winner == 0
    assert [p.rank for p in game.state.players] == [1, 2, 3]
    final = [e for e in game.events if e["type"] == "final_plague"]
    assert len(final) == 1 and final[0]["data"]["losses"] == {0: 1, 1: 1, 2: 1}
    assert final[0]["data"]["emptied"] == [0, 1, 2]


# --------------------------------------------------------------------------
# Signatures, odds, dice, atomicity, regressions
# --------------------------------------------------------------------------

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).parent))
from helpers import Recorder, make_state  # noqa: E402


@pytest.mark.timeout(30)
def test_contract_signatures_exist():
    expected = {
        engine: {"reinforcement": ["state", "seat"]},
        pacts: {"check_terms": ["state", "terms", "a", "b"],
                "check_sources": ["state", "seat", "terms", "sources"],
                "sign": ["state", "a", "b", "terms", "sources_a", "sources_b", "emit"],
                "on_attack": ["state", "attacker", "defender", "emit"],
                "on_turn_end": ["state", "seat", "emit"],
                "on_round_end": ["state", "emit"],
                "on_eliminated": ["state", "seat", "emit"],
                "on_last_two": ["state", "emit"],
                "end_early": ["state", "pact_id", "emit"],
                "ceasefire_yield": ["state", "seat"]},
        talk: {"send_message": ["state", "seat", "to", "text", "emit"],
               "make_offer": ["state", "seat", "to", "terms", "sources", "text", "emit"],
               "reply": ["state", "seat", "talk_id", "text", "emit"],
               "answer": ["state", "seat", "talk_id", "answer", "terms", "sources", "text", "emit"],
               "awaiting": ["state"], "silence": ["state", "seat", "emit"]},
        plague: {"best_chance": ["state", "seat", "armies_due"],
                 "start_turn": ["state", "seat"],
                 "record_attack": ["state", "defender", "free_before", "defenders", "lost", "captured"],
                 "turn_chance": ["state"], "needed": ["state"], "real_try": ["state"],
                 "next_loss": ["state", "seat"], "end_turn": ["state", "seat", "dice", "emit"],
                 "final_plague": ["state", "dice", "emit"],
                 "take_armies": ["armies", "count", "dice"]},
        victory: {"score": ["state", "seat"], "eliminate_if_empty": ["state", "seat", "by", "emit"],
                  "eliminate_many": ["state", "before", "emit"], "check_end": ["state", "emit", "round_end"]},
        views: {"view": ["game", "seat"], "facts": ["game", "seat"], "spectator": ["game"],
                "events_for": ["events", "seat"], "own_events": ["events", "seat"],
                "fog_clear_to": ["state", "territories"]},
        odds: {"roll_distribution": ["attack_dice", "defend_dice"],
               "capture_chance": ["attackers", "defenders"], "expected_losses": ["attackers", "defenders"]},
    }
    for module, functions in expected.items():
        for name, params in functions.items():
            fn = getattr(module, name)
            got = list(inspect.signature(fn).parameters)
            assert got[:len(params)] == params, f"{module.__name__}.{name}: {got} != {params}..."
    game_methods = {"new": ["settings", "world", "dice", "names"], "act": ["seat", "action"],
                    "awaiting": [], "allowed": ["seat"], "attacks": ["seat"],
                    "fallback": ["seat", "reason"], "to_dict": [], "from_dict": ["d", "dice"]}
    for name, params in game_methods.items():
        got = list(inspect.signature(getattr(engine.Game, name)).parameters)
        if got and got[0] in ("self", "cls"):
            got = got[1:]
        assert got[:len(params)] == params, f"Game.{name}: {got}"


@pytest.mark.timeout(30)
def test_odds_plan_table_and_edges():
    dist = odds.roll_distribution(3, 2)
    assert abs(dist[(0, 2)] - 0.3717) < 1e-4
    assert abs(dist[(1, 1)] - 0.3358) < 1e-4
    assert abs(dist[(2, 0)] - 0.2926) < 1e-4
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert odds.capture_chance(5, 0) == 1.0
    assert odds.capture_chance(0, 3) == 0.0
    assert odds.capture_chance(5, 3, max_loss=0) == 0.0
    assert odds.expected_losses(0, 3) == (0.0, 0.0)
    with pytest.raises(ValueError):
        odds.roll_distribution(0, 2)


@pytest.mark.timeout(30)
def test_secret_dice_matches_independent_hmac_stream():
    import hashlib as _h
    import hmac as _hmac

    key = bytes(range(32))
    stream = b""
    block = 0
    while len(stream) < 2000:
        stream += _hmac.new(key, block.to_bytes(8, "big"), _h.sha256).digest()
        block += 1
    pos = 0

    def my_below(n):
        nonlocal pos
        if n == 1:
            return 0
        bits = (n - 1).bit_length()
        width = (bits + 7) // 8
        shift = width * 8 - bits
        while True:
            v = 0
            for _ in range(width):
                v = (v << 8) | stream[pos]
                pos += 1
            v >>= shift
            if v < n:
                return v

    dice = SecretDice(key)
    for n in (6, 6, 100, 3, 12, 1, 6, 1000, 2, 60):
        assert dice.below(n) == my_below(n) and dice.position == pos
    assert SecretDice(key, position=pos).below(6) == my_below(6)
    assert dice.fingerprint() == _h.sha256(key).hexdigest()
    with pytest.raises(ValueError):
        SecretDice(b"short")
    with pytest.raises(ValueError):
        SecretDice(key).below(0)


@pytest.mark.timeout(30)
def test_failed_act_changes_nothing():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [4, 4, 3, 3] + [2] * 8, rolls=[6, 6, 6, 6, 6])
    _place_all(game, 0, 0)
    before = game.to_dict()
    for bad in ({"type": "attack", "from": 2, "to": 1}, {"type": "attack", "from": 0, "to": 9},
                {"type": "attack", "from": 0, "to": 1}, {"type": "move", "from": 0, "to": 1, "armies": 1},
                {"type": "place", "placements": [{"territory": 0, "armies": 1}]},
                {"type": "nope"}, {"type": "attack", "from": True, "to": 1},
                {"type": "attack", "from": 0, "to": 1, "extra": 1}):
        with pytest.raises(RuleError):
            game.act(0, bad)
        assert game.to_dict() == before


@pytest.mark.timeout(30)
def test_scripted_dice_exhaustion_rolls_back():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [5, 3, 2, 3] + [2] * 8, rolls=[6, 6, 6])
    _place_all(game, 0, 0)
    before = game.to_dict()
    with pytest.raises(ValueError):
        game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert game.to_dict() == before and len(game.dice._rolls) == 3


@pytest.mark.timeout(30)
def test_empty_land_advance_clamped():
    game = _det_game([0, 0, None, 1] + [1] * 8, [3, 4, 0, 2] + [2] * 8)
    _place_all(game, 0, 0)
    events = game.act(0, {"type": "attack", "from": 1, "to": 2, "advance": 99})
    assert not any(e["type"] == "roll" for e in events)
    assert game.state.owner[2] == 0 and game.state.armies[2] == 3 and game.state.armies[1] == 1


@pytest.mark.timeout(30)
def test_shared_border_captured_land_does_not_break():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [3, 3, 1, 2] + [2] * 8, rolls=[6, 5, 4, 1])
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                           "max_armies": 2, "borders": [1, 2]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert game.state.pacts[0].taken == [2] and game.state.armies[2] == 2
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[0].status == "active"


@pytest.mark.timeout(30)
def test_fallback_two_shared_border_caps_chooses_safe_land():
    game = _det_game([0, 0, 1, 2, 2] + [2] * 7, [3, 2, 10, 2, 3] + [2] * 7)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                           "max_armies": 2, "borders": [1, 2]}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 2,
                 "terms": {"kind": "shared_border", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                           "max_armies": 5, "borders": [1, 4]}, "sources": []})
    game.act(2, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    events = game.fallback(0, "timeout")
    placed = [e["data"]["placements"] for e in events if e["type"] == "placed"]
    assert placed == [[{"territory": 0, "armies": 3}]]
    assert all(p.status == "active" for p in game.state.pacts)


@pytest.mark.timeout(30)
def test_replacement_reuses_uncollected_stake():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [5, 3, 4, 3] + [2] * 8)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {"0": 2, "1": 0}, "sweeteners": {}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": False, "stakes": {"0": 2, "1": 0}, "sweeteners": {}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert [p.status for p in game.state.pacts] == ["ended", "active"]
    assert game.state.reserved(0) == 2 and game.state.armies[0] == 8


@pytest.mark.timeout(30)
def test_counter_chain_blocks_fourth_offer():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [4, 4, 4, 4] + [2] * 8)
    _place_all(game, 0, 0)
    offer = {"kind": "ceasefire", "rounds": 1, "secret": False, "stakes": {}, "sweeteners": {}}
    game.act(0, {"type": "offer", "to": 1, "terms": offer, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "counter", "terms": offer, "sources": []})
    game.act(0, {"type": "answer", "id": 1, "answer": "counter", "terms": offer, "sources": []})
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 2, "answer": "counter", "terms": offer, "sources": []})
    assert len(game.state.turn.open) == 1


@pytest.mark.timeout(30)
def test_ceasefire_yield_only_from_next_round():
    game = _det_game([0, 0, 1, 1, 2, 2] + [None] * 6, [4, 4, 3, 3, 3, 3] + [0] * 6, pact_yield=1)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert pacts.ceasefire_yield(game.state, 0) == 0
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert pacts.ceasefire_yield(game.state, 1) == 0
    _place_all(game, 1, 2)
    game.act(1, {"type": "end_attacks"})
    game.act(1, {"type": "end_turn"})
    _place_all(game, 2, 4)
    game.act(2, {"type": "end_attacks"})
    game.act(2, {"type": "end_turn"})
    assert game.state.round == 2 and pacts.ceasefire_yield(game.state, 0) == 1
    assert game.state.turn.armies_due == engine.reinforcement(game.state, 0)


@pytest.mark.timeout(30)
def test_victory_score_and_domination_only_at_round_end():
    from pactbreaker.model import Settings as _Settings

    state = make_state([0] * 4 + [1] * 4 + [2] * 4)
    assert victory.score(state, 0) == 4 + 2  # region of 4: bonus 2
    state.settings = _Settings(win_mode="domination", domination_share=0.5)
    rec = Recorder()
    assert victory.check_end(state, rec, round_end=False) is False
    assert victory.check_end(state, rec, round_end=True) is False  # 4/12 < 0.5
    state.owner = [0] * 6 + [1] * 3 + [2] * 3
    rec = Recorder()
    assert victory.check_end(state, rec, round_end=True) is True
    assert state.winner == 0 and rec.events[-1]["data"]["reason"] == "domination"


@pytest.mark.timeout(30)
def test_plague_best_chance_empty_land_is_one():
    state = make_state([0, None, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    assert plague.best_chance(state, 0, 0) == 1.0
    assert plague.best_chance(state, 0, 0, target=1) < 1.0


@pytest.mark.timeout(30)
def test_fog_attacker_roll_has_no_position():
    game = _det_game([0, 0, 1, 2] + [None] * 8, [4, 4, 2, 3] + [0] * 8, rolls=[6, 5, 4, 1, 1], fog=True)
    _place_all(game, 0, 0)
    game.act(0, {"type": "attack", "from": 1, "to": 2})
    own = [e for e in views.events_for(game.events, 0) if e["type"] == "roll"]
    assert own and all("position" not in e["data"] for e in own)
    outsider = views.events_for(game.events, 99)
    assert not any(e["type"] == "roll" for e in outsider)
    assert all(e["data"].get("armies") is None for e in outsider if e["type"] == "attack_started")


@pytest.mark.timeout(30)
def test_secret_pact_ids_unique_and_odd():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], armies_map=[3] * 12)
    rec = Recorder()
    for a, b in ((0, 1), (0, 2), (1, 2)):
        pacts.sign(state, a, b, {"kind": "ceasefire", "rounds": 2, "secret": True}, [], [], rec)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True}, [], [], rec)
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False}, [], [], rec)
    ids = [p.id for p in state.pacts]
    assert len(set(ids)) == len(ids) and all(p.id % 2 == 1 for p in state.pacts[:4])
    assert state.pacts[-1].id % 2 == 0


@pytest.mark.timeout(30)
def test_round_limit_tie_goes_to_last_in_order_after_extra_rounds():
    from pactbreaker.model import Settings as _Settings

    settings = _Settings(win_mode="round_limit", round_limit=3)
    state = make_state([0] * 4 + [1] * 4 + [2] * 4, settings=settings)
    state.order = [2, 0, 1]
    state.round = 3
    assert victory.check_end(state, Recorder(), round_end=True) is False
    state.round = 13
    rec = Recorder()
    assert victory.check_end(state, rec, round_end=True) is True
    assert state.winner == 1 and rec.events[-1]["data"]["reason"] == "round_limit"


@pytest.mark.timeout(30)
def test_end_pact_offer_accepts_and_ends():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [4, 4, 4, 4] + [2] * 8)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
                 "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": 0, "secret": False}, "sources": []})
    game.act(1, {"type": "answer", "id": 1, "answer": "accept", "sources": []})
    assert game.state.pacts[0].status == "ended"


@pytest.mark.timeout(30)
def test_message_text_cleaned_and_truncated():
    game = _det_game([0, 0, 1, 1] + [2] * 8, [4, 4, 4, 4] + [2] * 8, message_length=5)
    _place_all(game, 0, 0)
    events = game.act(0, {"type": "message", "to": 1, "text": "a\x00b\u202ecdefgh"})
    assert [e["data"]["text"] for e in events if e["type"] == "message"] == ["abcde"]


@pytest.mark.timeout(30)
def test_joint_target_knockout_credits_attacker():
    game = _det_game([0, 0, 2, 1] + [1] * 8, [3, 3, 1, 3] + [2] * 8, rolls=[6, 5, 4, 1])
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {},
                           "target": 2}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    game.act(0, {"type": "attack", "from": 1, "to": 2})
    assert game.state.pacts[0].tried == [0]
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.pacts[0].status == "ended" and game.state.players[0].pacts_kept == 1


@pytest.mark.timeout(30)
def test_game_new_dealing_and_round_trip():
    settings = settings_mod.make("standard", territories=12, regions=3, players=4, start_armies=2, start_pool=0)
    game = _make_game(settings, worldmap.small_map(), 42)
    counts = sorted(sum(1 for o in game.state.owner if o == seat) for seat in range(4))
    assert counts[0] >= 2 and sum(1 for o in game.state.owner if o is None) == 0  # 12 = 4 * 3
    restored = engine.Game.from_dict(game.to_dict(), game.dice)
    assert restored.state.owner == game.state.owner and restored.state.armies == game.state.armies
    assert restored.events == game.events


@pytest.mark.timeout(30)
def test_check_terms_odd_inputs():
    state = make_state([0, 0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2], armies_map=[3] * 12)
    for bad in (
        {"kind": "ceasefire", "rounds": 1, "secret": "yes"},
        {"kind": "ceasefire", "rounds": 0},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 1.5}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"9": 1}},
        {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [1, 1]},
        {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [4]},
        {"kind": "joint_target", "rounds": 1, "target": 0},
        {"kind": "ceasefire", "rounds": 1, "target": 2},
    ):
        with pytest.raises(RuleError):
            pacts.check_terms(state, bad, 0, 1)


@pytest.mark.timeout(30)
def test_odds_threads_consistent():
    import threading

    results = {}
    def work(name, a, d):
        results[name] = [odds.capture_chance(a, d) for _ in range(3)]

    threads = [threading.Thread(target=work, args=("big", 300, 300)),
               threading.Thread(target=work, args=("small", 1, 1))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results["big"])) == 1 and len(set(results["small"])) == 1
    assert results["small"][0] == pytest.approx(15 / 36)


@pytest.mark.timeout(30)
def test_take_armies_last_army_property():
    from hypothesis import given, settings as _hsettings
    from hypothesis import strategies as _st

    @_hsettings(max_examples=40, deadline=None)
    @given(counts=_st.lists(_st.integers(1, 4), min_size=1, max_size=4),
           count=_st.integers(0, 10))
    def _prop(counts, count):
        armies = {i: n for i, n in enumerate(counts)}
        lost = plague.take_armies(dict(armies), count, SecretDice(b"\x09" * 32))
        assert sum(lost.values()) == min(count, sum(counts))
        remaining = {t: armies[t] - lost.get(t, 0) for t in armies}
        if any(n > 1 for n in remaining.values()):
            assert all(armies[t] > 1 for t in lost)

    _prop()



@pytest.mark.timeout(30)
def test_views_secret_pact_and_fog():
    owners = [0, 0, 0, 1, 1, 1, 2, 2, 2, None, None, None]
    armies = [5, 5, 5, 5, 5, 5, 5, 5, 5, 0, 0, 0]
    game = _det_game(owners, armies, fog=True)
    _place_all(game, 0, 0)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                           "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 0, "1": 0}},
                 "sources": [{"territory": 0, "armies": 1}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    third = views.view(game, 2)
    assert all(p["a"] != 0 or p["b"] != 1 for p in third["pacts"]) or \
        not any(p["terms"].get("secret") for p in third["pacts"])
    assert any(p["terms"].get("secret") for p in views.view(game, 0)["pacts"])
    assert any(p["terms"].get("secret") for p in views.spectator(game)["pacts"])
    # fog: seat 0 sees its own and neighbouring lands; partner lands once the pact exists
    v0 = {t["id"]: t["armies"] for t in views.view(game, 0)["territories"]}
    assert v0[0] is not None and v0[3] is not None  # neighbour / partner
    # secret pact_signed event is not in seat 2's events; own_events renumber without gaps
    seen = views.events_for(game.events, 2)
    assert not any(e["type"] == "pact_signed" for e in seen)
    own = views.own_events(game.events, 2)
    assert [e["no"] for e in own] == list(range(1, len(own) + 1))
    # outsider seat 99 sees no army counts at all
    outsider = views.view(game, 99)
    assert all(t["armies"] is None for t in outsider["territories"])
    assert not any(p["terms"].get("secret") for p in outsider["pacts"])

