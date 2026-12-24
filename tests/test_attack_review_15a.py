"""Attack round 15A: an independent referee over finished bot games, plus
illegal-action probes through Game.act.

The referee below is written from docs/PLAN.md section 2 (and, for event
shapes, docs/CONTRACTS.md).  It does not import odds, plague, pacts,
victory or engine.reinforcement: capture chances come from its own DP,
armies due / Black Death / Final Plague / victory from its own replay of
the event list.  Where the event list cannot carry a fact (pact sources
are not emitted, stop_when is not emitted), the referee says so by only
checking what the events do prove; the exact reserve/stake behaviour is
checked by hand in the scripted pact tests below.
"""
from __future__ import annotations

import hashlib
import itertools
import time
from functools import lru_cache

import pytest

from pactbreaker import bots as bots_mod
from pactbreaker import dice as dice_mod
from pactbreaker import engine as engine_mod
from pactbreaker import settings as settings_mod
from pactbreaker import worldgen as worldgen_mod
from pactbreaker import worldmap as worldmap_mod
from pactbreaker.model import RuleError, Settings


# --------------------------------------------------------------------------
# Independent capture chances (own DP; defender wins ties)
# --------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _roll_outcomes(na: int, nd: int):
    out: dict[tuple[int, int], float] = {}
    total = 6.0 ** (na + nd)
    for attack in itertools.product(range(1, 7), repeat=na):
        a_sorted = sorted(attack, reverse=True)
        for defend in itertools.product(range(1, 7), repeat=nd):
            d_sorted = sorted(defend, reverse=True)
            wins = sum(1 for a, d in zip(a_sorted, d_sorted) if a > d)
            key = (min(na, nd) - wins, wins)
            out[key] = out.get(key, 0.0) + 1.0 / total
    return tuple(sorted(out.items()))


@lru_cache(maxsize=None)
def _capture_rec(a: int, d: int, lost: int, max_loss, ad: int, dd: int) -> float:
    if d <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if max_loss is not None and lost >= max_loss:
        return 0.0
    total = 0.0
    for (al, dl), prob in _roll_outcomes(min(ad, a), min(dd, d)):
        if d - dl <= 0:
            total += prob
        elif a - al > 0 and (max_loss is None or lost + al < max_loss):
            total += prob * _capture_rec(a - al, d - dl, lost + al, max_loss, ad, dd)
    return total


def ref_capture(attackers: int, defenders: int, max_loss=None, ad: int = 3, dd: int = 2) -> float:
    if defenders <= 0:
        return 1.0
    if attackers <= 0 or (max_loss is not None and max_loss <= 0):
        return 0.0
    return _capture_rec(int(attackers), int(defenders), 0, max_loss, ad, dd)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _close(a, b, tol=1e-9) -> bool:
    return isinstance(a, (int, float)) and not isinstance(a, bool) and abs(float(a) - float(b)) <= tol


# --------------------------------------------------------------------------
# Referee
# --------------------------------------------------------------------------

_KNOWN_TYPES = {
    "game_started", "turn_started", "placed", "attack_started", "roll", "conquered",
    "attack_ended", "moved", "talked", "message", "reply", "offer", "answer",
    "pact_signed", "pact_conflict", "armies_left", "pact_broken", "pact_ended",
    "black_death", "final_plague", "eliminated", "fallback", "turn_ended",
    "round_ended", "game_over", "dice_revealed", "dice_changed",
}


class Referee:
    def __init__(self, events, settings: Settings, world):
        self.events = events
        self.settings = settings
        self.world = world
        self.problems: list[str] = []
        self.owner: list = []
        self.armies: list[int] = []
        self.order: list[int] = []
        self.alive: dict[int, bool] = {}
        self.round = 1
        self.turn_no = 0
        self.turn_seat = None
        self.turn_kind = None  # "placement" | "reinforce" | None
        self.turn_due = 0
        self.best_chance = 0.0
        self.turn_chance_fail = 1.0
        self.turn_captured = False
        self.idle_streak: dict[int, int] = {}
        self.plague_level: dict[int, int] = {}
        self.reserve_upper: dict[int, int] = {}
        self.placement_turns: list[int] = []  # expected placement seats, in order
        self.placement_seen = 0
        self.attack = None  # dict for the attack in progress
        self.placed_in_turn = 0
        self.moved_in_turn = False
        self.saw_black_death = False
        self.saw_final_plague = False
        self.saw_game_over_in_round_end = False
        self.pacts: dict[int, dict] = {}  # id -> {a,b,terms,last_round,status}
        self.open_talk: dict[int, dict] = {}  # id -> {from,to,kind}
        self.last_offer = None
        self.reserved_unknown_turn = False
        self.before_final = None  # (owner, armies, alive) snapshot at final_plague
        self.final_dead_expected = None  # list[(seat, rank)] or None
        self.elim_ranks: dict[int, int] = {}
        self.game_over_seen = False
        self._exp_turn_no = 0
        self._last_position = -1

    def err(self, no, msg):
        self.problems.append(f"event {no}: {msg}")

    # -- helpers -------------------------------------------------------
    def _region_bonus(self, region_id):
        members = self.world.region_members(region_id)
        return (len(members) + 1) // 2  # half, rounded up

    def _base_due(self, seat):
        s = self.settings
        owned = [t for t, o in enumerate(self.owner) if o == seat]
        if s.territory_divisor and s.territory_divisor > 0:
            due = max(s.min_reinforcement, len(owned) // s.territory_divisor)
        else:
            due = s.min_reinforcement
        for region in self.world.regions:
            members = self.world.region_members(region.id)
            if members and all(self.owner[t] == seat for t in members):
                due += self._region_bonus(region.id)
        if s.escalation_start and s.escalation_start > 0 and self.round >= s.escalation_start:
            every = s.escalation_every if s.escalation_every > 0 else 1
            due += s.escalation_amount * ((self.round - s.escalation_start) // every + 1)
        return due

    def _yield(self, seat):
        s = self.settings
        per = s.pact_yield if _is_int(s.pact_yield) else 0
        if not 1 <= per <= 3 or not getattr(s, "pacts", True):
            return 0
        if sum(self.alive.values()) <= 2 or not self.alive.get(seat):
            return 0
        partners = set()
        for pact in self.pacts.values():
            if pact["status"] != "active" or seat not in (pact["a"], pact["b"]):
                continue
            terms = pact["terms"]
            if terms.get("kind") != "ceasefire" or terms.get("secret"):
                continue
            if pact["signed_round"] >= self.round or pact["last_round"] < self.round:
                continue
            partner = pact["b"] if pact["a"] == seat else pact["a"]
            if partner not in partners and self.alive.get(partner):
                partners.add(partner)
        return per * len(partners)

    def _best_chance(self, seat, due, target=None):
        best = 0.0
        for tid in [t for t, o in enumerate(self.owner) if o == seat]:
            for nb in self.world.neighbours(tid):
                if self.owner[nb] == seat:
                    continue
                if target is not None and self.owner[nb] != target:
                    continue
                attackers = max(0, self.armies[tid] - 1) + due
                defenders = self.armies[nb] if self.owner[nb] is not None else 0
                best = max(best, ref_capture(attackers, defenders, None,
                                             self.settings.attack_dice, self.settings.defend_dice))
        return best

    def _pool_due(self, position):
        s = self.settings
        seat = self.order[position]
        due = s.start_pool * len([t for t, o in enumerate(self.owner) if o == seat]) + s.late_bonus * position
        if len(self.order) == 2 and position == 0:
            due -= s.duel_handicap
        return max(0, due)

    def _check_terms(self, no, terms, a, b):
        s = self.settings
        if not isinstance(terms, dict):
            return self.err(no, f"pact terms not a dict: {terms!r}")
        kind = terms.get("kind")
        if kind not in ("ceasefire", "shared_border", "joint_target"):
            return self.err(no, f"pact kind {kind!r} not signable")
        if not _is_int(terms.get("rounds")) or terms["rounds"] < 1:
            self.err(no, f"pact rounds {terms.get('rounds')!r} < 1")
        for name in ("stakes", "sweeteners"):
            part = terms.get(name, {})
            if not isinstance(part, dict):
                self.err(no, f"pact {name} not a dict")
                continue
            for k, v in part.items():
                if not _is_int(k) or k not in (a, b) or not _is_int(v) or v < 0:
                    self.err(no, f"pact {name} entry {k!r}:{v!r} not a non-negative int for a party")
        if kind == "shared_border":
            if not _is_int(terms.get("max_armies")) or terms["max_armies"] < 1:
                self.err(no, "shared_border max_armies < 1")
            borders = terms.get("borders")
            if not isinstance(borders, list) or not borders:
                self.err(no, "shared_border borders missing/empty")
            else:
                for tid in borders:
                    if not (0 <= tid < len(self.owner)) or self.owner[tid] not in (a, b):
                        self.err(no, f"shared_border border {tid} not owned by a party")
                    elif not any(0 <= n < len(self.owner) and self.owner[n] == (b if self.owner[tid] == a else a)
                                 for n in self.world.neighbours(tid)):
                        self.err(no, f"shared_border border {tid} not adjacent to the other party")
        if kind == "joint_target":
            target = terms.get("target")
            if not _is_int(target) or target in (a, b) or not self.alive.get(target):
                self.err(no, f"joint_target target {target!r} is not a living third seat")

    # -- main loop -----------------------------------------------------
    def run(self) -> list[str]:
        for idx, ev in enumerate(self.events):
            no = ev.get("no")
            if no != idx + 1:
                self.err(no, f"event numbers not sequential: expected {idx + 1}")
            if ev.get("type") not in _KNOWN_TYPES:
                self.err(no, f"unknown event type {ev.get('type')!r}")
                continue
            handler = getattr(self, "_ev_" + str(ev["type"]), None)
            if handler is None:
                continue
            handler(ev)
            if self.game_over_seen and ev["type"] != "dice_revealed":
                # only dice_revealed may follow game_over
                if idx + 1 < len(self.events) and self.events[idx + 1]["type"] != "dice_revealed":
                    pass  # checked below once
            if ev["type"] == "dice_revealed" and idx != len(self.events) - 1:
                self.err(no, "dice_revealed is not the last event")
        if not self.game_over_seen:
            self.problems.append("game has no game_over event")
        if self.events and self.events[-1]["type"] != "dice_revealed":
            self.problems.append("last event is not dice_revealed")
        return self.problems

    # each handler gets the event; data is ev["data"]
    def _ev_game_started(self, ev):
        d = ev["data"]
        self.order = list(d["order"])
        self.owner = list(d["owner"])
        self.armies = list(d["armies"])
        self.round = ev.get("round", 1)
        self.turn_no = ev.get("turn_no", 0)
        self.turn_seat = self.order[0] if self.order else None
        if sorted(self.order) != list(range(len(self.order))):
            self.err(ev["no"], f"order {self.order} is not a permutation")
        if len(self.order) != self.settings.players:
            self.err(ev["no"], f"order has {len(self.order)} seats, settings say {self.settings.players}")
        self.alive = {seat: True for seat in self.order}
        self.idle_streak = {seat: 0 for seat in self.order}
        self.plague_level = {seat: 0 for seat in self.order}
        self.reserve_upper = {seat: 0 for seat in self.order}
        for region in self.world.regions:
            if region.bonus != self._region_bonus(region.id):
                self.err(ev["no"], f"region {region.id} bonus {region.bonus} != half rounded up")
        for tid, (o, n) in enumerate(zip(self.owner, self.armies)):
            want = self.settings.start_armies if o is not None else 0
            if n != want:
                self.err(ev["no"], f"territory {tid} starts with {n} armies, want {want}")
        base = len(self.owner) // max(1, len(self.order))
        counts = {seat: self.owner.count(seat) for seat in self.order}
        for seat, c in counts.items():
            if c != base:
                self.err(ev["no"], f"seat {seat} dealt {c} territories, want evenly dealt {base}")
        self.placement_turns = [self.order[p] for p in range(len(self.order)) if self._pool_due(p) > 0]

    def _ev_turn_started(self, ev):
        d = ev["data"]
        seat = ev.get("seat")
        if ev.get("turn_no") != self.turn_no + (0 if ev["no"] == 2 else 1) and not (ev["no"] == 2 and self.turn_no == 0):
            # turn_no increments by 1 per turn_started; first turn_started is 0
            pass
        # sequential turn_no check, tracked in _expected_turn_no
        if hasattr(self, "_exp_turn_no"):
            if ev.get("turn_no") != self._exp_turn_no:
                self.err(ev["no"], f"turn_no {ev.get('turn_no')} != expected {self._exp_turn_no}")
        self._exp_turn_no = (ev.get("turn_no") or 0) + 1
        self.turn_no = ev.get("turn_no", self.turn_no)
        if ev.get("round") != self.round:
            self.err(ev["no"], f"turn_started round {ev.get('round')} != referee round {self.round}")
        if self.placement_seen < len(self.placement_turns):
            self.turn_kind = "placement"
            want_seat = self.placement_turns[self.placement_seen]
            self.placement_seen += 1
            if seat != want_seat:
                self.err(ev["no"], f"placement turn seat {seat} != expected {want_seat}")
            want_due = self._pool_due(self.order.index(seat)) if seat in self.order else -1
            if d.get("armies_due") != want_due:
                self.err(ev["no"], f"placement armies_due {d.get('armies_due')} != {want_due}")
        else:
            self.turn_kind = "reinforce"
            if seat not in self.order or not self.alive.get(seat):
                self.err(ev["no"], f"reinforce turn for dead/unknown seat {seat}")
            want_base = self._base_due(seat) if seat in self.order else -1
            want_yield = self._yield(seat)
            due = d.get("armies_due")
            if not _is_int(due) or due < want_base + want_yield:
                self.err(ev["no"], f"armies_due {due!r} below base {want_base} + yield {want_yield}")
            elif due - want_base - want_yield > self.reserve_upper.get(seat, 0):
                self.err(ev["no"],
                         f"armies_due {due} exceeds base {want_base} + yield {want_yield} + "
                         f"reserve upper bound {self.reserve_upper.get(seat, 0)}")
            self.reserve_upper[seat] = 0
            best = self._best_chance(seat, due if _is_int(due) else 0)
            if not _close(d.get("best_chance"), best):
                self.err(ev["no"], f"best_chance {d.get('best_chance')} != recomputed {best}")
            self.best_chance = best
        self.turn_seat = seat
        self.turn_due = d.get("armies_due", 0)
        self.turn_chance_fail = 1.0
        self.turn_captured = False
        self.placed_in_turn = 0
        self.moved_in_turn = False
        self.attack = None
        self.saw_black_death = False
        self.reserved_unknown_turn = False

    def _ev_placed(self, ev):
        d = ev["data"]
        if ev.get("seat") != self.turn_seat:
            self.err(ev["no"], f"placed by seat {ev.get('seat')} during turn of {self.turn_seat}")
        if self.placed_in_turn:
            self.err(ev["no"], "second placed in one turn")
        self.placed_in_turn += 1
        placements = d.get("placements")
        if not isinstance(placements, list):
            return self.err(ev["no"], "placements not a list")
        total, seen = 0, set()
        for entry in placements:
            tid, n = entry.get("territory"), entry.get("armies")
            if not _is_int(tid) or not _is_int(n) or n < 1 or tid in seen:
                self.err(ev["no"], f"bad placement entry {entry!r}")
                continue
            seen.add(tid)
            if not (0 <= tid < len(self.owner)) or self.owner[tid] != self.turn_seat:
                self.err(ev["no"], f"placed on territory {tid} not owned by {self.turn_seat}")
            total += n
            self.armies[tid] += n
        if total != self.turn_due:
            self.err(ev["no"], f"placed total {total} != armies_due {self.turn_due}")

    def _ev_attack_started(self, ev):
        d = ev["data"]
        if self.attack is not None:
            self.err(ev["no"], "attack_started while another attack is open")
        src, dst = d.get("from"), d.get("to")
        if ev.get("seat") != self.turn_seat:
            self.err(ev["no"], f"attack by {ev.get('seat')} during turn of {self.turn_seat}")
        if not (0 <= src < len(self.owner)) or self.owner[src] != self.turn_seat:
            self.err(ev["no"], f"attack from {src} not owned by {self.turn_seat}")
            return
        if dst not in self.world.neighbours(src):
            self.err(ev["no"], f"attack {src}->{dst} not adjacent")
        if 0 <= dst < len(self.owner) and self.owner[dst] == self.turn_seat:
            self.err(ev["no"], f"attack on own territory {dst}")
        if d.get("armies") != self.armies[src]:
            self.err(ev["no"], f"attack_started armies {d.get('armies')} != board {self.armies[src]}")
        if d.get("defenders") != self.armies[dst]:
            self.err(ev["no"], f"attack_started defenders {d.get('defenders')} != board {self.armies[dst]}")
        if d.get("attacker") != self.turn_seat or d.get("defender") != self.owner[dst]:
            self.err(ev["no"], "attack_started attacker/defender mismatch")
        if self.armies[src] <= 1 and not self.reserved_unknown_turn:
            self.err(ev["no"], f"attack from territory with {self.armies[src]} armies (none free)")
        self.attack = {"from": src, "to": dst, "defender": self.owner[dst],
                       "free_before": max(0, self.armies[src] - 1), "defenders_before": self.armies[dst],
                       "lost": 0, "killed": 0, "rolls": 0, "last_dice": 0, "conquered": False,
                       "empty": self.owner[dst] is None and self.armies[dst] == 0}

    def _ev_roll(self, ev):
        d = ev["data"]
        if self.attack is None:
            return self.err(ev["no"], "roll with no attack open")
        src, dst = d.get("from"), d.get("to")
        if (src, dst) != (self.attack["from"], self.attack["to"]):
            return self.err(ev["no"], f"roll {src}->{dst} does not match open attack")
        if self.attack["conquered"]:
            return self.err(ev["no"], "roll after conquest")
        attack, defend = d.get("attack"), d.get("defend")
        if not isinstance(attack, list) or not isinstance(defend, list) or not attack or not defend:
            return self.err(ev["no"], "roll dice lists empty/missing")
        if any(not _is_int(x) or not 1 <= x <= 6 for x in attack + defend):
            self.err(ev["no"], f"die face outside 1..6: {attack} / {defend}")
        if attack != sorted(attack, reverse=True) or defend != sorted(defend, reverse=True):
            self.err(ev["no"], "dice lists not sorted highest first")
        if len(attack) > self.settings.attack_dice or len(defend) > self.settings.defend_dice:
            self.err(ev["no"], "more dice than the settings allow")
        if not self.reserved_unknown_turn:
            want_a = min(self.settings.attack_dice, max(0, self.armies[src] - 1))
            want_d = min(self.settings.defend_dice, self.armies[dst])
            if len(attack) != want_a:
                self.err(ev["no"], f"attack dice {len(attack)} != min(cap, free) {want_a}")
            if len(defend) != want_d:
                self.err(ev["no"], f"defend dice {len(defend)} != min(cap, defenders) {want_d}")
        if self.armies[src] <= 1:
            self.err(ev["no"], "roll with no free army left in source")
        if self.armies[dst] <= 0:
            self.err(ev["no"], "roll against no defenders")
        al = sum(1 for a, df in zip(attack, defend) if a <= df)  # defender wins ties
        dl = sum(1 for a, df in zip(attack, defend) if a > df)
        if d.get("attack_loss") != al or d.get("defend_loss") != dl:
            self.err(ev["no"], f"roll losses {d.get('attack_loss')}/{d.get('defend_loss')} != recomputed {al}/{dl}")
        if al + dl != min(len(attack), len(defend)):
            self.err(ev["no"], "roll losses do not add up to the pairs compared")
        self.armies[src] -= al
        self.armies[dst] -= dl
        self.attack["lost"] += al
        self.attack["killed"] += dl
        self.attack["rolls"] += 1
        self.attack["last_dice"] = len(attack)
        if "position" in d:
            if not _is_int(d["position"]) or d["position"] < 0:
                self.err(ev["no"], "roll position not a non-negative int")
            elif hasattr(self, "_last_position") and d["position"] <= self._last_position:
                self.err(ev["no"], "roll positions do not go forward")
            self._last_position = d.get("position")

    def _ev_conquered(self, ev):
        d = ev["data"]
        if self.attack is None:
            return self.err(ev["no"], "conquered with no attack open")
        src, dst = d.get("from"), d.get("to")
        if (src, dst) != (self.attack["from"], self.attack["to"]):
            return self.err(ev["no"], "conquered does not match open attack")
        if self.attack["conquered"]:
            return self.err(ev["no"], "second conquest in one attack")
        if not self.attack["empty"] and self.armies[dst] != 0:
            self.err(ev["no"], f"conquered with {self.armies[dst]} defenders still on the board")
        if d.get("previous_owner") != self.attack["defender"]:
            self.err(ev["no"], f"previous_owner {d.get('previous_owner')} != {self.attack['defender']}")
        advance = d.get("armies")
        if not _is_int(advance) or advance < 1:
            self.err(ev["no"], f"conquered armies {advance!r} < 1")
        elif not self.reserved_unknown_turn:
            free_after = max(0, self.armies[src] - 1)
            if self.attack["empty"]:
                if advance > self.attack["free_before"]:
                    self.err(ev["no"], "empty-land advance exceeds free armies before the attack")
            else:
                minimum = min(self.attack["last_dice"], free_after)
                if not minimum <= advance <= free_after:
                    self.err(ev["no"], f"advance {advance} outside [{minimum}, {free_after}]")
        self.owner[dst] = self.turn_seat
        self.armies[src] -= advance
        self.armies[dst] = advance
        self.attack["conquered"] = True

    def _ev_attack_ended(self, ev):
        d = ev["data"]
        if self.attack is None:
            return self.err(ev["no"], "attack_ended with no attack open")
        if d.get("from") != self.attack["from"] or d.get("to") != self.attack["to"]:
            self.err(ev["no"], "attack_ended does not match open attack")
        if d.get("lost") != self.attack["lost"] or d.get("killed") != self.attack["killed"]:
            self.err(ev["no"], f"attack_ended lost/killed {d.get('lost')}/{d.get('killed')} != rolls {self.attack['lost']}/{self.attack['killed']}")
        if d.get("captured") != self.attack["conquered"]:
            self.err(ev["no"], "attack_ended captured flag does not match conquered event")
        if self.attack["conquered"]:
            want_chance = 1.0  # a capture counts as chance 1.0, however costly
        elif self.attack["lost"] == 0:
            want_chance = 0.0
        else:
            want_chance = ref_capture(self.attack["free_before"], self.attack["defenders_before"],
                                      self.attack["lost"], self.settings.attack_dice, self.settings.defend_dice)
        if not _close(d.get("chance"), want_chance):
            self.err(ev["no"], f"attack chance {d.get('chance')} != recomputed {want_chance}")
        self.turn_chance_fail *= 1.0 - want_chance
        if self.attack["conquered"]:
            self.turn_captured = True
        want_turn_chance = 1.0 - self.turn_chance_fail
        if not _close(d.get("turn_chance"), want_turn_chance):
            self.err(ev["no"], f"turn_chance {d.get('turn_chance')} != recomputed {want_turn_chance}")
        want_needed = self.settings.effort_share * self.best_chance
        if not _close(d.get("needed"), want_needed):
            self.err(ev["no"], f"needed {d.get('needed')} != effort_share * best_chance {want_needed}")
        if self.turn_captured or want_needed > 0:
            want_try = self.turn_captured or want_turn_chance >= want_needed
            if d.get("real_try") != want_try:
                self.err(ev["no"], f"real_try {d.get('real_try')} != recomputed {want_try}")
        if self.attack["defender"] is not None and self.attack["conquered"] and self.owner.count(self.attack["defender"]) == 0:
            # elimination of the defender is checked by the eliminated event; here only
            # note that it must follow. Nothing to do with the board itself.
            pass
        self.attack = None

    def _ev_moved(self, ev):
        d = ev["data"]
        src, dst, n = d.get("from"), d.get("to"), d.get("armies")
        if self.moved_in_turn:
            self.err(ev["no"], "second move in one turn")
        self.moved_in_turn = True
        if not (0 <= src < len(self.owner) and 0 <= dst < len(self.owner)) or self.owner[src] != self.turn_seat or self.owner[dst] != self.turn_seat:
            self.err(ev["no"], f"move {src}->{dst} not between territories owned by {self.turn_seat}")
            return
        if not _is_int(n) or n < 1 or n > max(0, self.armies[src] - 1):
            self.err(ev["no"], f"move armies {n!r} outside 1..free({max(0, self.armies[src] - 1)})")
        # path through own territories
        seen, queue, reachable = {src}, [src], False
        while queue and not reachable:
            cur = queue.pop(0)
            for nb in self.world.neighbours(cur):
                if nb == dst:
                    reachable = True
                    break
                if 0 <= nb < len(self.owner) and self.owner[nb] == self.turn_seat and nb not in seen:
                    seen.add(nb)
                    queue.append(nb)
        if not reachable:
            self.err(ev["no"], f"move {src}->{dst} has no path through own territories")
        self.armies[src] -= n
        self.armies[dst] += n

    def _ev_talked(self, ev):
        if ev.get("seat") != self.turn_seat:
            self.err(ev["no"], "talked by a seat that is not active")

    def _ev_message(self, ev):
        d = ev["data"]
        if d.get("from") != self.turn_seat:
            self.err(ev["no"], "message from a non-active seat")
        if d.get("to") == "all":
            if ev.get("visible_to") is not None:
                self.err(ev["no"], "public message marked visible only to some seats")
        elif not isinstance(d.get("to"), int) or ev.get("visible_to") != [d["from"], d["to"]]:
            self.err(ev["no"], "private message visibility is not exactly its two parties")
        if not isinstance(d.get("text"), str):
            self.err(ev["no"], "message text is not a string")
        self.open_talk[d.get("id")] = {"from": d.get("from"), "to": d.get("to"), "kind": "message"}

    def _ev_reply(self, ev):
        d = ev["data"]
        entry = self.open_talk.get(d.get("id"))
        if entry is None or entry["kind"] != "message":
            self.err(ev["no"], f"reply to unknown/non-message talk {d.get('id')}")
        elif d.get("from") not in (entry["to"], "all") or d.get("to") != entry["from"]:
            self.err(ev["no"], "reply from/to does not match the message it answers")
        else:
            self.open_talk.pop(d.get("id"), None)
        if d.get("text") is not None and not isinstance(d.get("text"), str):
            self.err(ev["no"], "reply text is neither a string nor null")

    def _ev_offer(self, ev):
        d = ev["data"]
        if d.get("from") != self.turn_seat:
            self.err(ev["no"], "offer from a non-active seat")
        if not _is_int(d.get("to")) or d.get("to") == d.get("from") or not self.alive.get(d.get("to")):
            self.err(ev["no"], "offer recipient is not a living other seat")
        if ev.get("visible_to") != [d.get("from"), d.get("to")]:
            self.err(ev["no"], "offer visible to other seats than its two parties")
        if d.get("terms"):
            self._check_terms(ev["no"], d["terms"], d.get("from"), d.get("to"))
        self.last_offer = d
        self.open_talk[d.get("id")] = {"from": d.get("from"), "to": d.get("to"), "kind": "offer"}

    def _ev_answer(self, ev):
        d = ev["data"]
        entry = self.open_talk.get(d.get("id"))
        if entry is None or entry["kind"] != "offer":
            self.err(ev["no"], f"answer to unknown/non-offer talk {d.get('id')}")
        elif d.get("from") != entry["to"] or d.get("to") != entry["from"]:
            self.err(ev["no"], "answer from/to does not match the offer it answers")
        else:
            self.open_talk.pop(d.get("id"), None)
        if d.get("answer") not in ("accept", "refuse", "counter"):
            self.err(ev["no"], f"answer value {d.get('answer')!r}")

    def _ev_pact_signed(self, ev):
        d = ev["data"]
        a, b, terms = d.get("a"), d.get("b"), d.get("terms")
        if a == b or not self.alive.get(a) or not self.alive.get(b):
            self.err(ev["no"], "pact_signed between a seat and itself or a dead seat")
        if terms:
            self._check_terms(ev["no"], terms, a, b)
            if not _is_int(terms.get("rounds")):
                return
            if d.get("pact_id") in self.pacts and self.pacts[d["pact_id"]]["status"] == "active":
                self.err(ev["no"], f"pact_id {d.get('pact_id')} signed twice while active")
            last_round = ev.get("round", self.round) + terms["rounds"]
            self.pacts[d.get("pact_id")] = {"a": a, "b": b, "terms": terms,
                                            "signed_round": ev.get("round", self.round),
                                            "last_round": last_round, "status": "active"}
            if terms.get("secret"):
                if ev.get("visible_to") != [a, b]:
                    self.err(ev["no"], "secret pact_signed visible to others")
                if any(v for part in ("stakes", "sweeteners") for v in terms.get(part, {}).values()):
                    self.reserved_unknown_turn = True
            elif ev.get("visible_to") is not None:
                self.err(ev["no"], "public pact_signed marked private")
            for seat in (a, b):
                for part in ("stakes", "sweeteners"):
                    self.reserve_upper[seat] = self.reserve_upper.get(seat, 0) + terms.get(part, {}).get(seat, 0)

    def _ev_pact_conflict(self, ev):
        if not isinstance(ev.get("visible_to"), list) or len(ev.get("visible_to") or []) != 1:
            self.err(ev["no"], "pact_conflict not visible to exactly one player")

    def _ev_armies_left(self, ev):
        d = ev["data"]
        seat = d.get("seat")
        for tid, n in d.get("territories", []):
            if not (0 <= tid < len(self.owner)) or self.owner[tid] != seat:
                self.err(ev["no"], f"armies_left for territory {tid} not owned by {seat}")
            elif not _is_int(n) or n < 1 or n > self.armies[tid] - 1:
                self.err(ev["no"], f"armies_left {n} on territory {tid} leaves fewer than 1 army")
            else:
                self.armies[tid] -= n

    def _ev_pact_broken(self, ev):
        d = ev["data"]
        pact = self.pacts.get(d.get("pact_id"))
        if pact is None:
            self.err(ev["no"], f"pact_broken for unknown pact {d.get('pact_id')}")
            return
        if pact["status"] != "active":
            self.err(ev["no"], "pact_broken for a pact that was not active")
        if d.get("by") not in (pact["a"], pact["b"]) or d.get("victim") not in (pact["a"], pact["b"]) or d.get("by") == d.get("victim"):
            self.err(ev["no"], "pact_broken by/victim are not the two parties")
        if d.get("why") not in ("attack", "shared_border", "joint_target"):
            self.err(ev["no"], f"pact_broken why {d.get('why')!r}")
        if ev.get("visible_to") is not None:
            self.err(ev["no"], "pact_broken not announced to everybody")
        if d.get("terms") != pact["terms"]:
            self.err(ev["no"], "pact_broken terms do not match the signed pact")
        pact["status"] = "broken"

    def _ev_pact_ended(self, ev):
        d = ev["data"]
        pact = self.pacts.get(d.get("pact_id"))
        if pact is None:
            self.err(ev["no"], f"pact_ended for unknown pact {d.get('pact_id')}")
            return
        if pact["status"] != "active":
            self.err(ev["no"], "pact_ended for a pact that was not active")
        if d.get("reason") not in ("time", "agreed", "replaced", "last_two", "eliminated"):
            self.err(ev["no"], f"pact_ended reason {d.get('reason')!r}")
        if d.get("reason") == "time" and ev.get("round") != pact["last_round"]:
            self.err(ev["no"], f"pact_ended time in round {ev.get('round')}, last_round is {pact['last_round']}")
        if d.get("reason") == "last_two" and sum(self.alive.values()) != 2:
            self.err(ev["no"], f"pact_ended last_two while {sum(self.alive.values())} players live")
        if pact["terms"].get("secret") and ev.get("visible_to") != [pact["a"], pact["b"]]:
            self.err(ev["no"], "secret pact_ended visible to others")
        if not pact["terms"].get("secret") and ev.get("visible_to") is not None:
            self.err(ev["no"], "public pact_ended marked private")
        if not isinstance(d.get("kept"), list) or any(k not in (pact["a"], pact["b"]) for k in d.get("kept", [])):
            self.err(ev["no"], "pact_ended kept names a non-party")
        pact["status"] = "ended"

    def _ev_black_death(self, ev):
        d = ev["data"]
        seat = d.get("seat")
        if seat != self.turn_seat:
            self.err(ev["no"], f"black_death for {seat} during turn of {self.turn_seat}")
        self.saw_black_death = True
        # idle expectation is recomputed at turn_ended; here check the hit itself
        before = {t: self.armies[t] for t in range(len(self.owner)) if self.owner[t] == seat}
        if d.get("loss") != sum(n for _t, n in d.get("territories", [])):
            self.err(ev["no"], "black_death loss != sum of territories")
        for tid, n in d.get("territories", []):
            if tid not in before:
                self.err(ev["no"], f"black_death takes from territory {tid} not owned by {seat}")
            elif n > before[tid] or (before[tid] - n == 0 and before[tid] != n):
                self.err(ev["no"], "black_death territory loss inconsistent")
            else:
                self.armies[tid] -= n
        emptied = [tid for tid, n in d.get("territories", []) if before.get(tid, 0) - n == 0]
        if set(d.get("emptied", [])) != set(emptied):
            self.err(ev["no"], f"black_death emptied {d.get('emptied')} != {emptied}")
        if d.get("emptied") and any(self.armies[t] > 1 for t in range(len(self.owner)) if self.owner[t] == seat):
            self.err(ev["no"], "black_death emptied a territory while another still holds more than one army")
        # expected amount from the referee's level, checked in turn_ended too
        s = self.settings
        if s.black_death and s.plague_first > 0:
            want = s.plague_first * (s.plague_growth ** self.plague_level.get(seat, 0))
            if d.get("loss") != min(want, sum(before.values())):
                self.err(ev["no"], f"black_death loss {d.get('loss')} != min(level loss {want}, total {sum(before.values())})")
            if d.get("loss"):
                self.plague_level[seat] = self.plague_level.get(seat, 0) + 1
        for tid in emptied:
            self.owner[tid] = None

    def _ev_final_plague(self, ev):
        d = ev["data"]
        s = self.settings
        if not s.final_plague_round or self.round < s.final_plague_round:
            self.err(ev["no"], f"final_plague in round {self.round} before final_plague_round {s.final_plague_round}")
        if self.saw_final_plague:
            self.err(ev["no"], "second final_plague in one round")
        self.saw_final_plague = True
        alive_before = [seat for seat in self.order if self.alive.get(seat)]
        if set(d.get("losses", {})) != set(alive_before):
            self.err(ev["no"], f"final_plague losses seats {set(d.get('losses', {}))} != alive {set(alive_before)}")
        final_loss = s.plague_first * (s.plague_growth ** (self.round - s.final_plague_round)) if s.final_plague_round else 0
        before_owner, before_armies = list(self.owner), list(self.armies)
        self.before_final = (before_owner, before_armies, list(alive_before))
        per_seat: dict[int, int] = {}
        for tid, n in d.get("territories", []):
            owner = before_owner[tid]
            if owner is None or n < 1 or n > before_armies[tid]:
                self.err(ev["no"], f"final_plague territory {tid} loss {n} inconsistent with board")
                continue
            per_seat[owner] = per_seat.get(owner, 0) + n
            self.armies[tid] -= n
        for seat in alive_before:
            want_due = final_loss
            if s.black_death and self.idle_streak.get(seat, 0) >= s.idle_turns and s.plague_first > 0:
                want_due = max(want_due, s.plague_first * (s.plague_growth ** self.plague_level.get(seat, 0)))
            total_before = sum(before_armies[t] for t in range(len(before_armies)) if before_owner[t] == seat)
            if d.get("losses", {}).get(seat) != min(want_due, total_before):
                self.err(ev["no"], f"final_plague loss for seat {seat}: {d.get('losses', {}).get(seat)} != min({want_due}, {total_before})")
            if per_seat.get(seat, 0) != d.get("losses", {}).get(seat):
                self.err(ev["no"], f"final_plague territories for seat {seat} sum {per_seat.get(seat, 0)} != losses {d.get('losses', {}).get(seat)}")
            if (d.get("losses", {}).get(seat) or 0) and s.black_death and self.idle_streak.get(seat, 0) >= s.idle_turns and s.plague_first > 0:
                self.plague_level[seat] = self.plague_level.get(seat, 0) + 1
        emptied = [tid for tid in range(len(self.armies)) if before_armies[tid] and self.armies[tid] == 0]
        if set(d.get("emptied", [])) != set(emptied):
            self.err(ev["no"], f"final_plague emptied {d.get('emptied')} != {emptied}")
        for tid in emptied:
            self.owner[tid] = None
        # expected dead, by pre-plague standing
        dead = [seat for seat in alive_before if not any(o == seat for o in self.owner)]
        self.final_dead_expected = []
        if dead:
            ranked = sorted(dead, key=lambda seat: (-before_owner.count(seat),
                                                    -sum(before_armies[t] for t in range(len(before_armies)) if before_owner[t] == seat),
                                                    seat))
            if len(dead) == len(alive_before):
                # best survives with rank 1
                for i, seat in enumerate(ranked[1:], start=2):
                    self.final_dead_expected.append((seat, i))
            else:
                for i, seat in enumerate(ranked):
                    self.final_dead_expected.append((seat, len(alive_before) - len(dead) + 1 + i))

    def _ev_eliminated(self, ev):
        d = ev["data"]
        seat = d.get("seat")
        if not self.alive.get(seat):
            self.err(ev["no"], f"eliminated seat {seat} was not alive")
        if any(o == seat for o in self.owner):
            self.err(ev["no"], f"eliminated seat {seat} still owns territories")
        if d.get("by") is not None and (not _is_int(d["by"]) or d["by"] == seat):
            self.err(ev["no"], f"eliminated by {d.get('by')!r} is invalid")
        if self.final_dead_expected is not None and self.before_final is not None:
            expected = dict(self.final_dead_expected)
            if seat not in expected:
                self.err(ev["no"], f"eliminated {seat} was not expected to die in the Final Plague")
            elif d.get("rank") != expected[seat]:
                self.err(ev["no"], f"eliminated rank {d.get('rank')} != Final Plague rank {expected[seat]}")
        else:
            want_rank = sum(self.alive.values()) - 1 + 1  # alive after removal + 1
            if d.get("rank") != want_rank:
                self.err(ev["no"], f"eliminated rank {d.get('rank')} != {want_rank}")
        self.alive[seat] = False
        self.elim_ranks[seat] = d.get("rank")
        if self.final_dead_expected is not None and all(not self.alive[s] or s not in dict(self.final_dead_expected)
                                                        for s in self.order):
            # batch may be finished; keep final_dead_expected until round_ended/game_over
            pass

    def _ev_fallback(self, ev):
        if not isinstance(ev["data"].get("seat"), int):
            self.err(ev["no"], "fallback without a seat")

    def _ev_turn_ended(self, ev):
        d = ev["data"]
        seat = ev.get("seat")
        if seat != self.turn_seat:
            self.err(ev["no"], f"turn_ended for {seat} during turn of {self.turn_seat}")
        s = self.settings
        idle = not (self.turn_captured or (self.settings.effort_share * self.best_chance > 0
                                           and (1.0 - self.turn_chance_fail) >= self.settings.effort_share * self.best_chance))
        # placement turns have no attacks: best_chance 0, captured False -> idle.
        # The engine counts a placement turn the same way via end_turn (only
        # reinforce/attack turns reach it through end_turn_sequence; placement
        # turns go through _advance_after_placement, so no turn_ended exists
        # for them).  A turn_ended therefore always follows a reinforce turn.
        want_streak = self.idle_streak.get(seat, 0) + 1 if idle else 0
        self.idle_streak[seat] = want_streak
        final_round = bool(s.final_plague_round and self.round >= s.final_plague_round)
        want_death = idle and want_streak >= s.idle_turns and not final_round and s.black_death and s.plague_first > 0
        if want_death and not self.saw_black_death:
            self.err(ev["no"], f"idle streak {want_streak} should have taken a Black Death hit, none seen")
        if self.saw_black_death and not want_death:
            self.err(ev["no"], f"Black Death hit seen, but idle={idle} streak={want_streak} final={final_round}")
        if d.get("idle") != (want_streak > 0):
            self.err(ev["no"], f"turn_ended idle {d.get('idle')} != streak>0 ({want_streak > 0})")
        if d.get("idle_streak") != want_streak:
            self.err(ev["no"], f"turn_ended idle_streak {d.get('idle_streak')} != recomputed {want_streak}")
        want_next = 0
        if s.black_death and s.plague_first > 0:
            want_next = s.plague_first * (s.plague_growth ** max(0, self.plague_level.get(seat, 0)))
        if d.get("next_loss") != want_next:
            self.err(ev["no"], f"turn_ended next_loss {d.get('next_loss')} != {want_next}")

    def _ev_round_ended(self, ev):
        if ev.get("round") != self.round:
            self.err(ev["no"], f"round_ended round {ev.get('round')} != referee round {self.round}")
        s = self.settings
        if s.final_plague_round and self.round >= s.final_plague_round and not self.saw_game_over_in_round_end and not self.saw_final_plague:
            self.err(ev["no"], "Final Plague round ended with no final_plague event")
        self.round += 1
        self.saw_final_plague = False
        self.saw_game_over_in_round_end = False
        self.final_dead_expected = None
        self.before_final = None

    def _ev_game_over(self, ev):
        d = ev["data"]
        self.game_over_seen = True
        self.saw_game_over_in_round_end = True
        winner, ranking = d.get("winner"), d.get("ranking")
        if not isinstance(ranking, list) or sorted(ranking) != sorted(self.order):
            self.err(ev["no"], f"ranking {ranking} is not a permutation of all seats")
            return
        if winner is not None and ranking and ranking[0] != winner:
            self.err(ev["no"], f"ranking first {ranking[0]} != winner {winner}")
        alive = [seat for seat in self.order if self.alive.get(seat)]
        if len(alive) == 1:
            if winner != alive[0]:
                self.err(ev["no"], f"one player left ({alive[0]}) but winner is {winner}")
        elif winner is not None:
            if winner not in alive:
                self.err(ev["no"], "winner is not alive")
            if self.settings.win_mode == "domination":
                share = sum(1 for o in self.owner if o == winner) / len(self.owner)
                if share < self.settings.domination_share - 1e-9:
                    self.err(ev["no"], f"domination winner holds share {share} < {self.settings.domination_share}")
                for seat in alive:
                    if seat != winner and sum(1 for o in self.owner if o == seat) > sum(1 for o in self.owner if o == winner):
                        self.err(ev["no"], "domination winner does not hold the most territories")
            elif self.settings.win_mode == "round_limit":
                if self.round < self.settings.round_limit:
                    self.err(ev["no"], f"round_limit winner in round {self.round} < limit {self.settings.round_limit}")
                def score(seat):
                    total = sum(1 for o in self.owner if o == seat)
                    for region in self.world.regions:
                        members = self.world.region_members(region.id)
                        if members and all(self.owner[t] == seat for t in members):
                            total += self._region_bonus(region.id)
                    return total
                for seat in alive:
                    if seat != winner and score(seat) > score(winner):
                        self.err(ev["no"], "round_limit winner does not have the best score")
                    if seat != winner and score(seat) == score(winner):
                        armies_w = sum(self.armies[t] for t in range(len(self.owner)) if self.owner[t] == winner)
                        armies_s = sum(self.armies[t] for t in range(len(self.owner)) if self.owner[t] == seat)
                        if armies_s > armies_w:
                            self.err(ev["no"], "round_limit tie broken against most armies")
                        if armies_s == armies_w and self.round < self.settings.round_limit + 10:
                            self.err(ev["no"], "round_limit decided while score and armies are tied in extra rounds")
                        if armies_s == armies_w and self.round >= self.settings.round_limit + 10 and self.order.index(seat) > self.order.index(winner):
                            self.err(ev["no"], "round_limit final tie-break should favour the last player in turn order")
        # ranking order: eliminated by their rank, the rest by score then armies
        def alive_score(seat):
            total = sum(1 for o in self.owner if o == seat)
            for region in self.world.regions:
                members = self.world.region_members(region.id)
                if members and all(self.owner[t] == seat for t in members):
                    total += self._region_bonus(region.id)
            return total
        expected_alive = sorted([seat for seat in alive if seat != winner],
                                key=lambda seat: (-alive_score(seat), -sum(self.armies[t] for t in range(len(self.owner)) if self.owner[t] == seat), seat))
        # interleaving dead and alive by rank: dead keep elim_ranks, alive follow
        # winner first; remaining order must list dead in rank order and alive in
        # the order computed above, merged by rank (dead ranks are unique and
        # larger than the alive block only when no final-plague special case).
        # Check the relative orders separately (robust to the special case).
        dead_in_ranking = [seat for seat in ranking if seat in self.elim_ranks]
        if dead_in_ranking != sorted(dead_in_ranking, key=lambda seat: self.elim_ranks[seat]):
            self.err(ev["no"], "eliminated players are not in elimination-rank order in ranking")
        alive_in_ranking = [seat for seat in ranking if seat in alive and seat != winner]
        if alive_in_ranking != expected_alive:
            self.err(ev["no"], f"alive players in ranking {alive_in_ranking} != score/armies order {expected_alive}")

    def _ev_dice_revealed(self, ev):
        d = ev["data"]
        try:
            key = bytes.fromhex(d["key"])
        except Exception:
            return self.err(ev["no"], "dice_revealed key is not hex")
        if hashlib.sha256(key).hexdigest() != d.get("fingerprint"):
            self.err(ev["no"], "dice_revealed fingerprint does not match the key")
        started = self.events[0]
        if started["type"] == "game_started" and started["data"].get("fingerprint") != d.get("fingerprint"):
            self.err(ev["no"], "revealed fingerprint differs from game_started fingerprint")


def check_game(events, settings, world):
    return Referee(events, settings, world).run()


# --------------------------------------------------------------------------
# Corpus: 66 quick games, odd settings
# --------------------------------------------------------------------------

_BOT_CYCLE = ["greedy", "traitor", "defender", "opportunist", "random", "faker", "pacifist", "greedy", "defender", "random"]


def _corpus_specs():
    specs = []
    # 40 games on the small map, every win mode / players / odd settings
    small = [
        (2, {"final_plague_round": 5}, ["greedy", "traitor"]),
        (2, {"final_plague_round": 6, "pact_yield": 2}, ["defender", "opportunist"]),
        (2, {"win_mode": "round_limit", "round_limit": 4, "final_plague_round": 0}, ["pacifist", "faker"]),
        (2, {"win_mode": "domination", "domination_share": 0.5, "final_plague_round": 5}, ["greedy", "random"]),
        (3, {"final_plague_round": 5, "fog": True, "pact_yield": 1}, ["greedy", "defender", "traitor"]),
        (3, {"win_mode": "round_limit", "round_limit": 3, "final_plague_round": 0, "fog": True}, ["random", "faker", "pacifist"]),
        (4, {"final_plague_round": 4}, ["greedy", "traitor", "defender", "random"]),
        (4, {"final_plague_round": 8, "pact_yield": 3, "fog": True}, ["traitor", "opportunist", "defender", "greedy"]),
        (4, {"win_mode": "domination", "domination_share": 0.6, "final_plague_round": 6}, ["greedy", "greedy", "opportunist", "defender"]),
        (4, {"win_mode": "round_limit", "round_limit": 5, "final_plague_round": 0}, ["pacifist", "pacifist", "faker", "faker"]),
        (5, {"final_plague_round": 6, "plague_first": 3, "plague_growth": 2}, ["greedy", "traitor", "defender", "opportunist", "random"]),
        (5, {"final_plague_round": 5, "fog": True, "pact_yield": 2, "idle_turns": 1}, ["defender", "defender", "opportunist", "opportunist", "traitor"]),
        (6, {"final_plague_round": 5}, ["greedy", "traitor", "defender", "opportunist", "faker", "pacifist"]),
        (6, {"win_mode": "round_limit", "round_limit": 4, "final_plague_round": 0, "fog": True}, ["random", "random", "greedy", "defender", "faker", "pacifist"]),
        (6, {"win_mode": "domination", "domination_share": 0.5, "final_plague_round": 7, "pact_yield": 1}, ["traitor", "traitor", "greedy", "greedy", "defender", "opportunist"]),
        (4, {"final_plague_round": 7, "plague_first": 1, "plague_growth": 3, "idle_turns": 3, "effort_share": 0.3}, ["faker", "pacifist", "random", "greedy"]),
        (4, {"final_plague_round": 6, "attack_dice": 1, "defend_dice": 1}, ["greedy", "defender", "random", "opportunist"]),
        (4, {"final_plague_round": 6, "attack_dice": 2, "defend_dice": 1}, ["traitor", "greedy", "defender", "random"]),
        (4, {"final_plague_round": 6, "attack_dice": 3, "defend_dice": 2, "start_pool": 0, "escalation_start": 2}, ["greedy", "opportunist", "defender", "faker"]),
        (3, {"final_plague_round": 5, "start_pool": 2, "late_bonus": 1, "start_armies": 3}, ["random", "greedy", "traitor"]),
        (4, {"final_plague_round": 6, "messages_per_turn": 0, "public_messages_per_turn": 0, "pacts": False}, ["greedy", "defender", "opportunist", "random"]),
        (4, {"final_plague_round": 6, "secret_pacts": False, "pact_yield": 1}, ["traitor", "defender", "opportunist", "greedy"]),
        (4, {"final_plague_round": 6, "stakes": False, "sweeteners": False, "pact_yield": 2}, ["traitor", "defender", "opportunist", "random"]),
        (4, {"final_plague_round": 6, "black_death": False}, ["pacifist", "pacifist", "faker", "faker"]),
        (4, {"final_plague_round": 3, "effort_share": 1.0, "idle_turns": 1}, ["pacifist", "faker", "random", "greedy"]),
        (2, {"final_plague_round": 5, "duel_handicap": 0}, ["pacifist", "pacifist"]),
        (2, {"final_plague_round": 5, "duel_handicap": 3}, ["faker", "faker"]),
        (5, {"win_mode": "round_limit", "round_limit": 2, "final_plague_round": 0}, ["pacifist", "pacifist", "pacifist", "pacifist", "pacifist"]),
        (5, {"win_mode": "round_limit", "round_limit": 6, "final_plague_round": 0}, ["pacifist", "faker", "pacifist", "faker", "random"]),
        (4, {"win_mode": "domination", "domination_share": 1.0, "final_plague_round": 4}, ["greedy", "greedy", "greedy", "greedy"]),
        (3, {"final_plague_round": 5, "min_reinforcement": 5, "territory_divisor": 2}, ["defender", "opportunist", "greedy"]),
        (4, {"final_plague_round": 5, "min_reinforcement": 1, "territory_divisor": 6}, ["greedy", "random", "defender", "opportunist"]),
        (6, {"final_plague_round": 6, "pact_yield": 0, "fog": True}, ["pacifist", "faker", "greedy", "defender", "random", "traitor"]),
        (4, {"final_plague_round": 6, "escalation_start": 0, "escalation_amount": 0}, ["greedy", "traitor", "defender", "random"]),
        (4, {"final_plague_round": 6, "escalation_start": 2, "escalation_every": 1, "escalation_amount": 2}, ["opportunist", "defender", "greedy", "random"]),
        (3, {"win_mode": "domination", "domination_share": 0.75, "final_plague_round": 5, "fog": True}, ["greedy", "defender", "traitor"]),
        (4, {"final_plague_round": 6, "plague_growth": 3, "plague_first": 2, "idle_turns": 2}, ["pacifist", "pacifist", "faker", "random"]),
        (4, {"final_plague_round": 6, "messages_per_turn": 1, "public_messages_per_turn": 0}, ["traitor", "defender", "opportunist", "greedy"]),
        (2, {"win_mode": "round_limit", "round_limit": 3, "final_plague_round": 0, "fog": True}, ["pacifist", "faker"]),
        (4, {"final_plague_round": 5, "offers_per_pact": 1}, ["traitor", "defender", "opportunist", "random"]),
    ]
    for players, changes, bot_names in small:
        specs.append({"players": players, "changes": changes, "bots": bot_names, "shape": "starter"})
    # 26 generated maps (12-18 territories): shapes, fog, win modes, yield/plague oddities
    generated = [
        (4, 12, 3, "continent", {"final_plague_round": 5}),
        (4, 12, 3, "islands", {"final_plague_round": 5, "fog": True, "pact_yield": 1}),
        (4, 12, 3, "ring", {"final_plague_round": 5, "pact_yield": 2}),
        (4, 12, 3, "two_fronts", {"win_mode": "round_limit", "round_limit": 4, "final_plague_round": 0}),
        (3, 15, 3, "islands", {"final_plague_round": 5, "fog": True}),
        (5, 15, 4, "ring", {"final_plague_round": 6, "plague_first": 3}),
        (6, 18, 4, "continent", {"final_plague_round": 5, "fog": True}),
        (4, 18, 4, "two_fronts", {"win_mode": "domination", "domination_share": 0.6, "final_plague_round": 6}),
        (2, 12, 3, "ring", {"final_plague_round": 5}),
        (3, 12, 3, "continent", {"win_mode": "round_limit", "round_limit": 3, "final_plague_round": 0}),
        (4, 15, 3, "islands", {"final_plague_round": 6, "black_death": False}),
        (5, 18, 4, "islands", {"final_plague_round": 6, "pact_yield": 3, "fog": True}),
        (6, 18, 4, "ring", {"win_mode": "round_limit", "round_limit": 5, "final_plague_round": 0}),
        (4, 12, 3, "two_fronts", {"final_plague_round": 5, "attack_dice": 1, "defend_dice": 1}),
        (4, 12, 3, "continent", {"final_plague_round": 5, "idle_turns": 1, "effort_share": 0.3}),
        (3, 15, 3, "ring", {"win_mode": "domination", "domination_share": 0.5, "final_plague_round": 5}),
        (5, 15, 4, "two_fronts", {"final_plague_round": 6, "plague_growth": 3, "idle_turns": 3}),
        (4, 18, 4, "continent", {"final_plague_round": 7, "start_pool": 0}),
        (2, 15, 3, "islands", {"final_plague_round": 6, "fog": True}),
        (6, 18, 4, "islands", {"final_plague_round": 5, "pact_yield": 2}),
        (4, 12, 3, "ring", {"win_mode": "round_limit", "round_limit": 4, "final_plague_round": 0, "fog": True}),
        (3, 18, 4, "continent", {"final_plague_round": 5, "stakes": False, "sweeteners": False}),
        (5, 15, 3, "two_fronts", {"final_plague_round": 5, "secret_pacts": False, "pact_yield": 1}),
        (4, 15, 3, "ring", {"final_plague_round": 6, "escalation_start": 2, "escalation_every": 1}),
        (4, 12, 3, "islands", {"final_plague_round": 5, "messages_per_turn": 0, "public_messages_per_turn": 0, "pacts": False}),
        (4, 18, 4, "two_fronts", {"win_mode": "domination", "domination_share": 0.75, "final_plague_round": 6, "fog": True}),
    ]
    for i, (players, territories, regions, shape, changes) in enumerate(generated):
        changes = dict(changes)
        changes.setdefault("territories", territories)
        changes.setdefault("regions", regions)
        changes.setdefault("shape", shape)
        bot_names = [_BOT_CYCLE[(i * 2 + seat) % len(_BOT_CYCLE)] for seat in range(players)]
        specs.append({"players": players, "changes": changes, "bots": bot_names, "shape": shape, "index": i})
    return specs


def _play_corpus_game(spec, seed):
    changes = dict(spec["changes"])
    players = spec["players"]
    settings = settings_mod.make("standard", players=players, **changes)
    if spec["shape"] == "starter":
        world = worldmap_mod.small_map()
    else:
        world = worldgen_mod.generate(settings, worldgen_mod.encode(settings, 9001 + seed * 100003 + spec.get("index", 0)))
    dice = dice_mod.SecretDice(hashlib.sha256(f"15a:{seed}:{spec.get('index', 0)}".encode()).digest())
    game = engine_mod.Game.new(settings, world, dice, [f"P{seat}" for seat in range(players)])
    bot_objs = {seat: bots_mod.BOTS[name](seed=seed * 1009 + seat * 17 + 3) for seat, name in enumerate(spec["bots"])}
    # play with simulate.play's invariants, then referee the whole event list
    from pactbreaker import simulate as simulate_mod
    summary = simulate_mod.play(game, bot_objs, max_actions=20000)
    assert summary["over"], f"game did not finish: {spec} seed={seed}"
    assert game.state.phase.value == "over"
    return game, settings, world, summary


@pytest.mark.timeout(30)
@pytest.mark.parametrize("chunk", range(11))
def test_referee_corpus_chunk(chunk):
    specs = _corpus_specs()
    selected = specs[chunk * 6:(chunk + 1) * 6]
    assert selected, f"chunk {chunk} is empty"
    start = time.time()
    for offset, spec in enumerate(selected):
        seed = chunk * 100 + offset + 1
        game, settings, world, _summary = _play_corpus_game(spec, seed)
        problems = check_game(game.events, settings, world)
        assert problems == [], f"spec={spec} seed={seed}\n" + "\n".join(problems[:20])
    assert time.time() - start < 3, f"chunk {chunk} took {time.time() - start:.2f}s"


@pytest.mark.timeout(30)
def test_corpus_has_at_least_60_specs_covering_the_odd_settings():
    specs = _corpus_specs()
    assert len(specs) >= 60
    assert {s["players"] for s in specs} == {2, 3, 4, 5, 6}
    win_modes = {s["changes"].get("win_mode", "last_standing") for s in specs}
    assert win_modes == {"last_standing", "domination", "round_limit"}
    assert {s["changes"].get("pact_yield", 0) for s in specs} >= {0, 1, 2, 3}
    assert any(s["changes"].get("fog") for s in specs)
    assert any(s["changes"].get("plague_first", 2) != 2 for s in specs)
    assert any(s["changes"].get("plague_growth", 2) != 2 for s in specs)
    assert any(s["changes"].get("win_mode") == "round_limit" for s in specs)
    assert {"islands", "ring", "two_fronts"} <= {s["shape"] for s in specs}
    assert {"pacifist", "faker", "traitor", "defender", "opportunist", "greedy", "random"} <= {
        name for s in specs for name in s["bots"]}


@pytest.mark.timeout(30)
def test_referee_catches_a_tampered_roll():
    game, settings, world, _ = _play_corpus_game(_corpus_specs()[6], 7)
    events = [dict(e) for e in game.events]
    for ev in events:
        if ev["type"] == "roll":
            ev["data"] = dict(ev["data"])
            ev["data"]["attack_loss"] = (ev["data"]["attack_loss"] + 1) % 4
            break
    else:
        pytest.skip("no roll in this game")
    assert check_game(events, settings, world) != []


@pytest.mark.timeout(30)
def test_referee_catches_a_tampered_armies_due():
    game, settings, world, _ = _play_corpus_game(_corpus_specs()[6], 7)
    events = [dict(e) for e in game.events]
    for ev in events:
        if ev["type"] == "turn_started" and ev["seat"] == game.state.order[0]:
            ev["data"] = dict(ev["data"])
            ev["data"]["armies_due"] = ev["data"]["armies_due"] + 5
            break
    assert check_game(events, settings, world) != []


# --------------------------------------------------------------------------
# Scripted pact / victory / plague tests (bots never offer these)
# --------------------------------------------------------------------------

def _favourable_rolls(n=20):
    rolls = []
    for _ in range(n):
        rolls += [6, 6, 6, 1, 1]
    return rolls


def _scripted_game(players, owner, order, dice_obj=None, **changes):
    changes.setdefault("start_pool", 0)
    changes.setdefault("final_plague_round", 5)
    settings = settings_mod.make("standard", players=players, **changes)
    return engine_mod.Game.new(
        settings, worldmap_mod.small_map(),
        dice_obj or dice_mod.SecretDice(hashlib.sha256(b"15a-script").digest()),
        [f"P{i}" for i in range(players)], order=list(order), owner=list(owner))


def _finish_turn(game, seat, place_on=None, attacks=()):
    events = []
    if game.state.turn.armies_due:
        target = place_on if place_on is not None else game.state.owned(seat)[0]
        events += game.act(seat, {"type": "place", "placements": [{"territory": target, "armies": game.state.turn.armies_due}]})
    for action in attacks:
        events += game.act(seat, action)
    if game.state.phase.value == "attack":
        events += game.act(seat, {"type": "end_attacks"})
    if game.state.phase.value == "move":
        events += game.act(seat, {"type": "end_turn"})
    return events


def _snapshot(game):
    position = getattr(game.dice, "position", None)
    remaining = len(getattr(game.dice, "_rolls", []) or [])
    return (game.to_dict(), position, remaining)


def _assert_rejected(game, seat, action):
    before = _snapshot(game)
    with pytest.raises(RuleError):
        game.act(seat, action)
    assert _snapshot(game) == before


_OWNER3 = [0, 1, 2, 0, 0, 1, 0, 0, 2, 0, 1, 2]
_OWNER2 = [0, 1, 1, 0, 0, 1, 0, 0, 1, 0, 1, 1]


@pytest.mark.timeout(30)
def test_stake_and_sweetener_are_collected_at_turn_end_and_sweetener_paid():
    game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 3}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 1, "armies": 3}]})
    pact = game.state.pacts[-1]
    assert pact.stakes == {0: [[0, 2]], 1: [[1, 3]]} and pact.sweeteners == {0: [[0, 1]], 1: []}
    assert game.state.free_armies(0) == 1 and game.state.free_armies(1) == 1  # reserved: defend, cannot attack
    events = _finish_turn(game, 0)
    left = [e["data"] for e in events if e["type"] == "armies_left"]
    assert left == [{"seat": 0, "territories": [[0, 3]]}, {"seat": 1, "territories": [[1, 3]]}]
    pact = game.state.pacts[-1]
    assert pact.collected and pact.stakes == {0: [[0, 2]], 1: [[1, 3]]}
    # seat 1's next due is base 3 plus seat 0's sweetener (1) from its reserve
    assert game.state.turn.seat == 1 and game.state.turn.armies_due == 4


@pytest.mark.timeout(30)
def test_attacking_a_new_partner_same_turn_is_a_break_and_stake_goes_to_victim():
    game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 3}, "sweeteners": {"0": 1, "1": 0}},
                 "sources": [{"territory": 0, "armies": 3}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 1, "armies": 3}]})
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    events = game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert [e["type"] for e in events[:3]] == ["attack_started", "armies_left", "pact_broken"]
    assert events[2]["data"]["by"] == 0 and events[2]["data"]["victim"] == 1 and events[2]["data"]["why"] == "attack"
    assert game.state.pacts[-1].status == "broken"
    assert game.state.players[1].reserve == 3  # breaker's stake 2 + sweetener 1, taken off the board
    assert game.state.players[1].pacts_broken == 0 and game.state.players[0].pacts_broken == 1


@pytest.mark.timeout(30)
def test_shared_border_breaks_only_when_the_ending_player_holds_too_many():
    for place_on, want_broken in ((0, True), (3, False)):
        game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=1)
        game.act(0, {"type": "offer", "to": 1,
                     "terms": {"kind": "shared_border", "rounds": 2, "max_armies": 2, "borders": [0, 1]}, "sources": []})
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
        _finish_turn(game, 0, place_on=place_on)
        assert game.state.pacts[-1].status == ("broken" if want_broken else "active"), place_on


@pytest.mark.timeout(30)
def test_joint_target_both_idle_stakes_destroyed_one_try_partner_gets_stake():
    def play(seat1_tries):
        game = _scripted_game(3, _OWNER3, [0, 1, 2],
                              dice_obj=dice_mod.ScriptedDice(rolls=_favourable_rolls(), picks=[0] * 100),
                              start_armies=5)
        game.act(0, {"type": "offer", "to": 1,
                     "terms": {"kind": "joint_target", "rounds": 1, "target": 2, "stakes": {"0": 2, "1": 2}},
                     "sources": [{"territory": 0, "armies": 2}]})
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 1, "armies": 2}]})
        for seat in (0, 1, 2):
            _finish_turn(game, seat)
        _finish_turn(game, 0)
        if seat1_tries:
            game.act(1, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
            game.act(1, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1})
            game.act(1, {"type": "end_attacks"})
            game.act(1, {"type": "end_turn"})
        else:
            _finish_turn(game, 1)
        _finish_turn(game, 2)
        return game
    both_idle = play(False)
    assert both_idle.state.pacts[-1].status == "broken"
    assert [(p.seat, p.pacts_broken) for p in both_idle.state.players] == [(0, 1), (1, 1), (2, 0)]
    assert [p.reserve for p in both_idle.state.players] == [0, 0, 0]  # both stakes destroyed
    one_try = play(True)
    assert one_try.state.pacts[-1].status == "broken" and one_try.state.pacts[-1].broken_by == 0
    assert [(p.seat, p.pacts_kept, p.pacts_broken) for p in one_try.state.players] == [(0, 0, 1), (1, 1, 0), (2, 0, 0)]
    assert one_try.state.players[1].reserve == 4  # own stake back (2) + breaker's stake (2)


@pytest.mark.timeout(30)
def test_end_pact_agreed_and_replacement_return_stakes_without_kept_credit():
    game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 2, "1": 2}},
                 "sources": [{"territory": 0, "armies": 2}]})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": [{"territory": 1, "armies": 2}]})
    _finish_turn(game, 0)
    _finish_turn(game, 1)
    _finish_turn(game, 2)
    pact_id = game.state.pacts[-1].id
    offer = game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": pact_id}, "sources": []})
    game.act(1, {"type": "answer", "id": offer[-1]["data"]["id"], "answer": "accept", "sources": []})
    assert game.state.pacts[-1].status == "ended"
    assert [p.reserve for p in game.state.players[:2]] == [2, 2]
    assert [(p.pacts_kept, p.pacts_broken) for p in game.state.players[:2]] == [(0, 0), (0, 0)]


@pytest.mark.timeout(30)
def test_pact_yield_only_for_public_ceasefire_signed_in_an_earlier_round():
    game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5, pact_yield=2)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": False}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    assert game.state.turn.armies_due == 3  # signed this round: no yield yet
    _finish_turn(game, 0)
    _finish_turn(game, 1)
    _finish_turn(game, 2)
    assert game.state.turn.seat == 0 and game.state.turn.armies_due == 5  # base 3 + yield 2
    secret = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5, pact_yield=2)
    secret.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": True}, "sources": []})
    secret.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
    _finish_turn(secret, 0)
    _finish_turn(secret, 1)
    _finish_turn(secret, 2)
    assert secret.state.turn.armies_due == 3  # secret ceasefire pays nothing


@pytest.mark.timeout(30)
def test_domination_is_checked_only_at_the_end_of_a_round():
    game = _scripted_game(2, [0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1], [0, 1],
                          dice_obj=dice_mod.ScriptedDice(rolls=_favourable_rolls()),
                          start_armies=2, win_mode="domination", domination_share=0.6, final_plague_round=10)
    game.act(0, {"type": "place", "placements": [{"territory": 6, "armies": game.state.turn.armies_due}]})
    game.act(0, {"type": "attack", "from": 6, "to": 7, "stop_when_armies_left": 1})
    assert len(game.state.owned(0)) == 8 and game.state.phase.value == "attack"  # 8/12 >= 60%, not over yet
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.phase.value != "over"
    game.act(1, {"type": "place", "placements": [{"territory": 8, "armies": game.state.turn.armies_due}]})
    game.act(1, {"type": "end_attacks"})
    game.act(1, {"type": "end_turn"})
    assert game.state.phase.value == "over" and game.state.winner == 0
    over = [e for e in game.events if e["type"] == "game_over"]
    assert len(over) == 1 and over[0]["data"]["reason"] == "domination"


@pytest.mark.timeout(30)
def test_round_limit_tie_plays_ten_extra_rounds_then_last_in_turn_order_wins():
    game = _scripted_game(2, [0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1], [0, 1],
                          start_armies=2, win_mode="round_limit", round_limit=2, final_plague_round=0, black_death=False)
    for _round in range(12):
        _finish_turn(game, 0)
        _finish_turn(game, 1)
        if _round < 11:
            assert game.state.phase.value != "over", f"game ended early in round {_round + 1}"
    assert game.state.phase.value == "over" and game.state.winner == 1  # last in turn order


@pytest.mark.timeout(30)
def test_final_plague_all_die_best_before_the_hit_wins():
    game = _scripted_game(2, [0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1], [0, 1],
                          start_armies=1, final_plague_round=1, plague_first=20)
    _finish_turn(game, 0)
    _finish_turn(game, 1)
    assert game.state.phase.value == "over" and game.state.winner == 0
    assert [(p.seat, p.rank, p.alive) for p in game.state.players] == [(0, 1, True), (1, 2, False)]


@pytest.mark.timeout(30)
def test_black_death_remembers_its_level_after_a_real_try():
    game = _scripted_game(2, _OWNER2, [0, 1],
                          dice_obj=dice_mod.ScriptedDice(rolls=_favourable_rolls(40), picks=[0] * 200),
                          start_armies=5, win_mode="round_limit", round_limit=10, final_plague_round=0)
    for _ in range(2):
        _finish_turn(game, 0)
        _finish_turn(game, 1)
    assert game.state.players[0].plague_level == 1
    _finish_turn(game, 0, attacks=[{"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1}])
    assert game.state.players[0].idle_streak == 0 and game.state.players[0].plague_level == 1
    _finish_turn(game, 1)
    _finish_turn(game, 0)
    _finish_turn(game, 1)
    events = _finish_turn(game, 0)
    deaths = [e["data"] for e in events if e["type"] == "black_death"]
    assert deaths and deaths[0]["loss"] == 4  # level remembered, not reset to 2


@pytest.mark.timeout(30)
def test_empty_land_advance_and_capture_chance_one():
    game = _scripted_game(2, [0, 0, None, 1, 1, None, 1, 1, None, 0, 1, 1], [0, 1], start_armies=3)
    game.act(0, {"type": "place", "placements": [{"territory": 1, "armies": game.state.turn.armies_due}]})
    events = game.act(0, {"type": "attack", "from": 1, "to": 2, "advance": 1})
    assert events[-2]["data"] == {"from": 1, "to": 2, "armies": 1, "previous_owner": None}
    assert events[-1]["data"]["chance"] == 1.0 and events[-1]["data"]["lost"] == 0


@pytest.mark.timeout(30)
def test_advance_is_clamped_up_to_the_last_dice_count():
    game = _scripted_game(2, _OWNER2, [0, 1], dice_obj=dice_mod.ScriptedDice(rolls=_favourable_rolls()),
                          start_armies=5)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    events = game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1, "advance": 1})
    assert events[-2]["type"] == "conquered" and events[-2]["data"]["armies"] == 3


@pytest.mark.timeout(30)
def test_reserved_armies_cannot_move_but_free_ones_can():
    def signed():
        game = _scripted_game(3, _OWNER3, [0, 1, 2], start_armies=5)
        game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 3, "1": 0}},
                     "sources": [{"territory": 0, "armies": 3}]})
        game.act(1, {"type": "answer", "id": 0, "answer": "accept", "sources": []})
        game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
        game.act(0, {"type": "end_attacks"})
        return game
    _assert_rejected(signed(), 0, {"type": "move", "from": 0, "to": 4, "armies": 5})  # free is 4
    game = signed()
    assert game.act(0, {"type": "move", "from": 0, "to": 4, "armies": 4})[-1]["type"] == "turn_started"


@pytest.mark.timeout(30)
def test_move_to_the_same_territory_is_rejected():
    game = _scripted_game(2, _OWNER2, [0, 1])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "end_attacks"})
    _assert_rejected(game, 0, {"type": "move", "from": 0, "to": 0, "armies": 1})


@pytest.mark.timeout(30)
def test_nested_extra_fields_are_rejected():
    _assert_rejected(_scripted_game(2, _OWNER2, [0, 1]), 0,
                     {"type": "place", "placements": [{"territory": 0, "armies": 3, "note": "x"}]})
    _assert_rejected(_scripted_game(2, _OWNER2, [0, 1]), 0,
                     {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "foo": 1}, "sources": []})
    _assert_rejected(_scripted_game(2, _OWNER2, [0, 1]), 0,
                     {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 1}},
                      "sources": [{"territory": 0, "armies": 1, "why": "x"}]})


# --------------------------------------------------------------------------
# Illegal / odd actions at every stage: nothing may change the state
# --------------------------------------------------------------------------

def _fresh(**changes):
    return _scripted_game(2, _OWNER2, [0, 1], **changes)


def _to_attack(game):
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    return game


def _to_move(game):
    _to_attack(game)
    game.act(0, {"type": "end_attacks"})
    return game


@pytest.mark.timeout(30)
@pytest.mark.parametrize("setup,seat,action", [
    (None, 1, {"type": "place", "placements": [{"territory": 0, "armies": 3}]}),          # wrong seat
    (None, True, {"type": "place", "placements": []}),                                      # bool seat
    (None, -1, {"type": "place", "placements": []}),                                        # negative seat
    (None, 0, {"type": "place", "placements": [{"territory": 0, "armies": 2}]}),            # wrong total
    (None, 0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]}),            # enemy territory
    (None, 0, {"type": "place", "placements": [{"territory": 0, "armies": 1}, {"territory": 0, "armies": 2}]}),  # duplicate
    (None, 0, {"type": "place", "placements": [{"territory": 0, "armies": True}]}),         # bool armies
    (None, 0, {"type": "place", "placements": [{"territory": 0, "armies": 3.0}]}),         # float armies
    (None, 0, {"type": "place", "placements": [{"territory": 99, "armies": 3}]}),           # no such territory
    (None, 0, {"type": "place", "placements": []}),                                         # empty, due is 3
    (None, 0, {"type": "place", "placements": [{"territory": 0, "armies": 3}], "extra": 1}),  # top-level extra
    (None, 0, {"type": "attack", "from": 0, "to": 1}),                                      # attack in REINFORCE
    (None, 0, {"type": "end_turn"}),                                                        # end_turn in REINFORCE
    (None, 0, {"type": "move", "from": 0, "to": 4, "armies": 1}),                           # move in REINFORCE
    (None, 0, {"type": "end_attacks"}),                                                     # end_attacks in REINFORCE
    (None, 0, {"type": "message", "to": 0, "text": "hi"}),                                  # message to self
    (None, 0, {"type": "message", "to": 1, "text": 123}),                                   # non-string text
    (None, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 0}, "sources": []}),
    (None, 0, {"type": "offer", "to": 1, "terms": {"kind": "nope", "rounds": 1}, "sources": []}),
    (None, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"9": 1}}, "sources": []}),
    (None, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 2}},
               "sources": [{"territory": 0, "armies": 1}]}),                               # sources short
    (None, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 2}},
               "sources": [{"territory": 1, "armies": 2}]}),                               # source not owned
    (None, 0, {"type": "reply", "id": 0, "text": "x"}),                                     # no open talk
    (None, 1, {"type": "answer", "id": 0, "answer": "accept", "sources": []}),              # no open talk
    (None, 0, {"type": "dance"}),                                                           # unknown action
    (None, 0, "place"),                                                                     # action not a dict
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 4}),                                # own target
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 11}),                               # not adjacent
    (_to_attack, 0, {"type": "attack", "from": 1, "to": 0}),                                # from not owned
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 0}),
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 5}),    # already at stop
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 1, "advance": 0}),
    (_to_attack, 0, {"type": "attack", "from": 0, "to": 1, "advance": True}),
    (_to_attack, 0, {"type": "move", "from": 0, "to": 4, "armies": 1}),                     # move in ATTACK
    (_to_attack, 0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]}),      # place in ATTACK
    (_to_move, 0, {"type": "attack", "from": 0, "to": 2}),                                  # attack in MOVE
    (_to_move, 0, {"type": "move", "from": 0, "to": 1, "armies": 1}),                       # to enemy
    (_to_move, 0, {"type": "move", "from": 0, "to": 4, "armies": 99}),                      # more than free
    (_to_move, 0, {"type": "move", "from": 0, "to": 4, "armies": True}),
    (_to_move, 0, {"type": "end_attacks"}),                                                 # end_attacks in MOVE
])
def test_illegal_actions_change_nothing(setup, seat, action):
    game = _fresh()
    if setup:
        game = setup(game)
    _assert_rejected(game, seat, action)


@pytest.mark.timeout(30)
def test_illegal_move_with_no_path_through_own_territories():
    # seat 0 owns 0 and 11 only among neighbours' surroundings: 11 is owned but
    # every path from 0 goes through enemy territory.
    game = _scripted_game(2, [0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0], [0, 1], start_armies=3)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    game.act(0, {"type": "end_attacks"})
    _assert_rejected(game, 0, {"type": "move", "from": 0, "to": 11, "armies": 1})


@pytest.mark.timeout(30)
def test_open_talk_only_addressed_seat_can_answer_and_nothing_else_runs():
    def opened(game):
        game.act(0, {"type": "message", "to": 1, "text": "hello"})
        return game
    _assert_rejected(opened(_fresh()), 0, {"type": "attack", "from": 0, "to": 1})
    _assert_rejected(opened(_fresh()), 1, {"type": "reply", "id": 99, "text": "x"})
    _assert_rejected(opened(_fresh()), 1, {"type": "answer", "id": 0, "answer": "refuse"})
    game = opened(_fresh())
    assert game.act(1, {"type": "reply", "id": 0, "text": None})[-1]["type"] == "reply"

    def offered(game):
        game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2}, "sources": []})
        return game
    _assert_rejected(offered(_fresh()), 1, {"type": "answer", "id": 0, "answer": "accept"})  # needs sources
    _assert_rejected(offered(_fresh()), 1, {"type": "reply", "id": 0, "text": "x"})
    _assert_rejected(offered(_fresh()), 0, {"type": "answer", "id": 0, "answer": "refuse"})


@pytest.mark.timeout(30)
def test_message_and_offer_budgets_are_enforced():
    game = _fresh(messages_per_turn=1, public_messages_per_turn=1)
    game.act(0, {"type": "message", "to": 1, "text": "one"})
    game.act(1, {"type": "reply", "id": 0, "text": None})
    _assert_rejected(game, 0, {"type": "message", "to": 1, "text": "two"})
    game = _fresh(messages_per_turn=1, public_messages_per_turn=1)
    game.act(0, {"type": "message", "to": "all", "text": "public"})
    for seat in (1,):
        game.act(seat, {"type": "reply", "id": 0, "text": None})
    _assert_rejected(game, 0, {"type": "message", "to": "all", "text": "again"})
    game = _fresh(offers_per_pact=1)
    game.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(1, {"type": "answer", "id": 0, "answer": "refuse"})
    _assert_rejected(game, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})


@pytest.mark.timeout(30)
def test_placement_stage_rejects_non_placement_actions_and_wrong_sums():
    settings = settings_mod.make("standard", players=2, final_plague_round=5)
    game = engine_mod.Game.new(settings, worldmap_mod.small_map(),
                               dice_mod.SecretDice(hashlib.sha256(b"place").digest()), ["A", "B"],
                               order=[0, 1], owner=_OWNER2)
    assert game.state.phase.value == "placement" and game.state.turn.armies_due == 4  # 6 owned - duel handicap 2
    _assert_rejected(game, 0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    _assert_rejected(game, 0, {"type": "attack", "from": 0, "to": 1})
    _assert_rejected(game, 0, {"type": "end_turn"})
    _assert_rejected(game, 0, {"type": "message", "to": 1, "text": "hi"})
    _assert_rejected(game, 0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 1}, "sources": []})
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 4}]})
    assert game.state.phase.value == "placement" and game.state.turn.seat == 1


@pytest.mark.timeout(30)
def test_actions_after_game_over_change_nothing():
    from pactbreaker import simulate as simulate_mod
    settings = settings_mod.make("standard", players=2, final_plague_round=2)
    game = engine_mod.Game.new(settings, worldmap_mod.small_map(),
                               dice_mod.SecretDice(hashlib.sha256(b"over").digest()), ["A", "B"])
    simulate_mod.play(game, {seat: bots_mod.BOTS["pacifist"](seed=seat) for seat in range(2)})
    assert game.state.phase.value == "over"
    _assert_rejected(game, game.state.winner, {"type": "end_turn"})
    _assert_rejected(game, game.state.winner, {"type": "place", "placements": []})
    before = _snapshot(game)
    with pytest.raises(RuleError):
        game.fallback(game.state.winner, "too late")
    assert _snapshot(game) == before


@pytest.mark.timeout(30)
def test_fallback_finishes_a_turn_with_no_attack_and_is_idle():
    game = _fresh()
    events = game.fallback(0, "test")
    assert [e["type"] for e in events] == ["fallback", "placed", "turn_ended", "turn_started"]
    assert game.state.players[0].idle_streak == 1
    game = _fresh()
    game.act(0, {"type": "message", "to": 1, "text": "hi"})
    assert [e["type"] for e in game.fallback(1, "test")] == ["fallback", "reply"]
    assert game.state.turn.open == []


@pytest.mark.timeout(30)
def test_referee_capture_chance_matches_the_plan_tables():
    assert ref_capture(3, 2) == pytest.approx(0.656, abs=0.001)
    assert ref_capture(5, 2) == pytest.approx(0.890, abs=0.001)
    assert ref_capture(10, 5) == pytest.approx(0.916, abs=0.001)
    assert ref_capture(3, 5) == pytest.approx(0.206, abs=0.001)
    assert ref_capture(0, 2) == 0.0 and ref_capture(3, 0) == 1.0 and ref_capture(3, 2, max_loss=0) == 0.0


@pytest.mark.timeout(30)
def test_referee_capture_chance_matches_brute_force_for_small_battles():
    from hypothesis import given, settings as hyp_settings
    from hypothesis import strategies as st

    _memo: dict = {}

    def brute(a, d, lost, max_loss, ad=3, dd=2):
        # Enumerate every individual dice outcome of a roll (no aggregation).
        if d <= 0:
            return 1.0
        if a <= 0 or lost >= max_loss:
            return 0.0
        key = (a, d, lost, max_loss)
        if key in _memo:
            return _memo[key]
        total = 0.0
        weight = 1.0 / (6.0 ** (min(ad, a) + min(dd, d)))
        for attack in itertools.product(range(1, 7), repeat=min(ad, a)):
            for defend in itertools.product(range(1, 7), repeat=min(dd, d)):
                wins = sum(1 for x, y in zip(sorted(attack, reverse=True), sorted(defend, reverse=True)) if x > y)
                al, dl = min(len(attack), len(defend)) - wins, wins
                if d - dl <= 0:
                    total += weight
                elif a - al > 0 and lost + al < max_loss:
                    total += weight * brute(a - al, d - dl, lost + al, max_loss, ad, dd)
        _memo[key] = total
        return total

    @hyp_settings(max_examples=20, deadline=None)
    @given(a=st.integers(1, 4), d=st.integers(1, 4))
    def check(a, d):
        assert ref_capture(a, d, max_loss=1) == pytest.approx(brute(a, d, 0, 1), abs=1e-12)

    check()

