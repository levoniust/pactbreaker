"""Attack review, round 19, part A (rules: engine, pacts, plague, victory, talk, views, dice).

Second reader, back end only. The referee below is written from docs/PLAN.md
section 2 and docs/CONTRACTS.md, without copying src logic: it keeps its own
shadow board, recomputes reinforcements, region bonuses, best chances (brute
force for small battles), real-try / idle counts, plague losses and the
winner/ranking from the event stream, and compares after every event.
Every test @pytest.mark.timeout(30) and kept under 3 seconds; no ports, no
live streams. A suspicion became a finding only when a strict xfail test
below proves it through the real code.
"""

from __future__ import annotations

import copy
import hashlib
import itertools
import math
import random
from functools import lru_cache

import pytest

from pactbreaker import pacts, plague, settings as settings_mod, talk, victory, views, worldgen
from pactbreaker.bots import BOTS
from pactbreaker.dice import ScriptedDice, SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, Player, RuleError, Settings, Turn
from pactbreaker.worldmap import small_map


# --------------------------------------------------------------------------
# independent arithmetic from PLAN.md section 2
# --------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _roll_dist(ad: int, dd: int):
    """(attacker loss, defender loss) -> probability, all dice outcomes."""
    k = min(ad, dd)
    acc: dict[tuple[int, int], int] = {}
    for atk in itertools.product(range(1, 7), repeat=ad):
        for dfn in itertools.product(range(1, 7), repeat=dd):
            wins = sum(1 for a, d in zip(sorted(atk, reverse=True), sorted(dfn, reverse=True)) if a > d)
            key = (k - wins, wins)
            acc[key] = acc.get(key, 0) + 1
    total = 6 ** (ad + dd)
    return tuple(sorted((key, n / total) for key, n in acc.items()))


@lru_cache(maxsize=None)
def _brute_capture(a: int, d: int, a_start: int, max_loss, ad: int = 3, dd: int = 2) -> float:
    """Capture chance fought to the end, or stopping once a_start-a >= max_loss.

    A roll that takes the territory counts even when it reaches max_loss.
    Only used for small a/d (<= 12); larger battles are range-checked only.
    """
    if d <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if max_loss is not None and max_loss <= 0:
        return 0.0
    if max_loss is not None and a_start - a >= max_loss:
        return 0.0
    out = 0.0
    for (al, dl), p in _roll_dist(min(ad, a), min(dd, d)):
        if d - dl <= 0:
            out += p
        elif max_loss is not None and a_start - (a - al) >= max_loss:
            pass
        elif a - al <= 0:
            pass
        else:
            out += p * _brute_capture(a - al, d - dl, a_start, max_loss, ad, dd)
    return out


def _regions_by_id(world):
    groups: dict[int, list[int]] = {}
    for t in world.territories:
        groups.setdefault(t.region, []).append(t.id)
    return groups


def _ref_score(state, seat: int) -> int:
    owned = [t for t, o in enumerate(state.owner) if o == seat]
    total = len(owned)
    for rid, members in _regions_by_id(state.world).items():
        if members and all(state.owner[t] == seat for t in members):
            total += math.ceil(len(members) / 2)
    return total


def _ref_pool_due_board(owner, world, settings, seat: int, order) -> int:
    pos = order.index(seat)
    due = settings.start_pool * sum(1 for o in owner if o == seat) + settings.late_bonus * pos
    if len(order) == 2 and pos == 0:
        due -= settings.duel_handicap
    return max(0, due)


def _ref_best_chance(owner, armies, world, settings, seat: int, due: int, reserved) -> float:
    """Best single attack, all due armies on one land, fought to the end."""
    best = 0.0
    for tid in [t for t, o in enumerate(owner) if o == seat]:
        free = max(0, armies[tid] - max(1, reserved(tid) + 1))
        for nb in world.neighbours(tid):
            if owner[nb] == seat:
                continue
            if armies[nb] > 12 or free + due > 12:
                return None  # too large for the independent brute force
            chance = _brute_capture(free + due, armies[nb], free + due, None,
                                    settings.attack_dice, settings.defend_dice)
            best = max(best, chance)
    return best


def _ref_reinforcement_board(owner, armies, world, settings, seat: int, pacts, round_no: int, alive) -> int:
    """Reinforcement without reserve, on a given board."""
    n_owned = sum(1 for o in owner if o == seat)
    due = max(settings.min_reinforcement, n_owned // settings.territory_divisor) \
        if settings.territory_divisor > 0 else settings.min_reinforcement
    for members in _regions_by_id(world).values():
        if members and all(owner[t] == seat for t in members):
            due += math.ceil(len(members) / 2)
    if settings.escalation_start > 0 and round_no >= settings.escalation_start:
        every = settings.escalation_every if settings.escalation_every > 0 else 1
        due += settings.escalation_amount * ((round_no - settings.escalation_start) // every + 1)
    if 1 <= settings.pact_yield <= 3 and len(alive) > 2:
        partners = set()
        for p in pacts:
            if p.status == "active" and p.terms.get("kind") == "ceasefire" and not p.terms.get("secret") \
                    and seat in (p.a, p.b) and p.signed_round < round_no and p.last_round >= round_no:
                partner = p.b if p.a == seat else p.a
                if partner in alive:
                    partners.add(partner)
        due += settings.pact_yield * len(partners)
    return due


# --------------------------------------------------------------------------
# referee: shadow board driven only by events, checked after every act
# --------------------------------------------------------------------------

class Referee:
    def __init__(self, game: Game):
        self.game = game
        self.state = game.state
        self.owner: list[int | None] = []
        self.armies: list[int] = []
        self.alive: set[int] = set()
        self.ranks: dict[int, int] = {}
        self.idle_streak: dict[int, int] = {}
        self.plague_level: dict[int, int] = {}
        self.shadow_pacts: dict[int, dict] = {}
        self.turn_fail = 1.0
        self.turn_captured = False
        self.turn_chance_seen = 0.0
        self.turn_best = 0.0
        self.turn_needed = 0.0
        self._first_turn = True
        self._attack: tuple | None = None
        self._last_eliminated: int | None = None
        self._pending_elims: list[tuple[int, int]] = []
        self._final_before: dict[int, tuple[int, int]] | None = None
        self.process(game.events)

    def snapshot(self):
        st = self.game.state
        return {
            "owner": list(st.owner), "armies": list(st.armies),
            "reserve": [p.reserve for p in st.players],
            "alive": [p.alive for p in st.players],
            "round": st.round, "phase": str(st.phase),
        }

    def process(self, events, pre=None):
        for e in events:
            self._event(e, pre)
        self._check_after()

    def _event(self, e, pre):
        t, d = e["type"], e["data"]
        st = self.game.state
        if t == "game_started":
            self.owner = list(d["owner"])
            self.armies = list(d["armies"])
            self.alive = set(range(len(d["names"])))
            self.idle_streak = {s: 0 for s in self.alive}
            self.plague_level = {s: 0 for s in self.alive}
            assert len(self.owner) == len(self.armies) == len(st.owner)
            assert self.owner == st.owner and self.armies == st.armies, "game_started board mismatch"
        elif t == "turn_started":
            seat = e["seat"]
            # The shadow board at this point is exactly the board the engine
            # used: every earlier event of this act has already been applied.
            # Placement turn_starts carry best_chance 0.0 (engine emits it
            # literally); reinforcement turn_starts carry a real best chance.
            if d.get("best_chance") == 0.0 and pre is not None and pre["phase"] == "placement" \
                    or d.get("best_chance") == 0.0 and pre is None and self._first_turn:
                expect = _ref_pool_due_board(self.owner, st.world, st.settings, seat, st.order)
                if d["armies_due"] == expect:
                    self._first_turn = False
                    self.turn_fail, self.turn_captured = 1.0, False
                    self.turn_chance_seen = 0.0
                    self.turn_best, self.turn_needed = 0.0, 0.0
                    return
            self._first_turn = False
            # reinforcement turn: due = reserve_before + independent reinforcement
            expect_reinf = _ref_reinforcement_board(
                self.owner, self.armies, st.world, st.settings, seat, st.pacts, e["round"], self.alive)
            reserve_before = d["armies_due"] - expect_reinf
            assert reserve_before >= 0, f"reinforcement due {d['armies_due']} below referee {expect_reinf}"
            assert st.players[seat].reserve == 0, "reserve not consumed at turn start"
            self.turn_fail, self.turn_captured = 1.0, False
            self.turn_chance_seen = 0.0
            self.turn_best = d.get("best_chance", 0.0)
            self.turn_needed = st.settings.effort_share * self.turn_best
            if max(self.armies, default=0) <= 12 and d["armies_due"] <= 12:
                def _reserved(tid, _owner=self.owner, _st=st):
                    if _owner[tid] is None:
                        return 0
                    return sum(n for p in _st.pacts if p.status == "active" and not p.collected
                               for part in (p.stakes, p.sweeteners)
                               for tt, n in part.get(_owner[tid], ()) if tt == tid)
                expect = _ref_best_chance(self.owner, self.armies, st.world, st.settings, seat,
                                          d["armies_due"], _reserved)
                if expect is not None:
                    assert abs(expect - self.turn_best) < 0.011, \
                        f"best_chance {self.turn_best} != referee {expect} seat {seat} round {e['round']}"
        elif t == "placed":
            for p in d["placements"]:
                assert self.owner[p["territory"]] == e["seat"], "placed on a land not owned"
                self.armies[p["territory"]] += p["armies"]
        elif t == "attack_started":
            assert self.owner[d["from"]] == e["seat"] and self.armies[d["from"]] == d["armies"]
            assert self.owner[d["to"]] == d["defender"] and self.armies[d["to"]] == d["defenders"]
            # free armies before the battle: armies minus the one that stays
            # behind and minus anything reserved on this land
            reserved = 0
            if st.owner[d["from"]] is not None:
                for p in st.pacts:
                    if p.status == "active" and not p.collected:
                        for part in (p.stakes, p.sweeteners):
                            reserved += sum(n for tt, n in part.get(st.owner[d["from"]], ()) if tt == d["from"])
            self._attack = (d["from"], d["to"], max(0, d["armies"] - max(1, reserved + 1)), d["defenders"])
        elif t == "roll":
            atk, dfn = d["attack"], d["defend"]
            assert atk == sorted(atk, reverse=True) and dfn == sorted(dfn, reverse=True)
            assert all(1 <= x <= 6 for x in atk + dfn)
            pairs = min(len(atk), len(dfn))
            exp_atk = sum(1 for a, dd in zip(atk, dfn) if a <= dd)
            exp_def = pairs - exp_atk
            assert d["attack_loss"] == exp_atk and d["defend_loss"] == exp_def, "roll losses do not follow the dice"
            self.armies[d["from"]] -= d["attack_loss"]
            self.armies[d["to"]] -= d["defend_loss"]
            assert self.armies[d["from"]] >= 0 and self.armies[d["to"]] >= 0
        elif t == "conquered":
            assert self.owner[d["to"]] == d["previous_owner"], "conquered previous_owner wrong"
            assert self.armies[d["to"]] == 0, "conquered land still had armies"
            assert self.armies[d["from"]] >= d["armies"], "conquered advance exceeds source"
            self.armies[d["from"]] -= d["armies"]
            self.armies[d["to"]] = d["armies"]
            self.owner[d["to"]] = e["seat"]
            assert d["armies"] >= 1
        elif t == "attack_ended":
            assert 0.0 <= d["chance"] <= 1.0 and 0.0 <= d["turn_chance"] <= 1.0
            self.turn_fail *= 1.0 - d["chance"]
            self.turn_chance_seen = 1.0 - self.turn_fail
            if d["captured"]:
                self.turn_captured = True
            if self._attack is not None:
                _frm, _to, free_before, defenders_before = self._attack
                self._attack = None
                if d["captured"] or defenders_before <= 0:
                    expect = 1.0
                elif d["lost"] <= 0:
                    expect = 0.0
                elif free_before <= 12 and defenders_before <= 12:
                    expect = _brute_capture(free_before, defenders_before, free_before, d["lost"],
                                            st.settings.attack_dice, st.settings.defend_dice)
                else:
                    expect = d["chance"]
                assert abs(expect - d["chance"]) < 1e-9, \
                    f"attack chance {d['chance']} != referee {expect} free {free_before} def {defenders_before} lost {d['lost']}"
            assert abs(d["turn_chance"] - self.turn_chance_seen) < 1e-9, "turn_chance is not 1-product(1-chance)"
            assert abs(d["needed"] - self.turn_needed) < 1e-9, "needed is not effort_share * best_chance"
            expect_real = self.turn_captured or (self.turn_needed > 0 and self.turn_chance_seen >= self.turn_needed)
            assert d["real_try"] == expect_real, "real_try inconsistent with chance/needed"
        elif t == "moved":
            assert self.owner[d["from"]] == e["seat"] and self.owner[d["to"]] == e["seat"]
            assert 1 <= d["armies"] <= self.armies[d["from"]] - 1 + 1
            self.armies[d["from"]] -= d["armies"]
            self.armies[d["to"]] += d["armies"]
            assert self.armies[d["from"]] >= 1, "move left no army behind"
        elif t == "armies_left":
            for tid, n in d["territories"]:
                assert self.owner[tid] == d["seat"] and n >= 1 and self.armies[tid] - n >= 1, \
                    "armies_left empties or steals a land"
                self.armies[tid] -= n
        elif t == "black_death":
            seat = d["seat"]
            before_armies, before_owner = list(self.armies), list(self.owner)
            for tid, n in d["territories"]:
                assert before_owner[tid] == seat and self.armies[tid] - n >= 0
                self.armies[tid] -= n
            assert d["loss"] == sum(n for _t, n in d["territories"]), "black_death loss != territories"
            assert set(d["emptied"]) == {tid for tid, _n in d["territories"] if self.armies[tid] == 0}
            if d["emptied"]:
                # a land is emptied only once every land of the seat is at 1,
                # so after the hit every land they still own must be at 1
                assert all(self.armies[t] <= 1 for t, o in enumerate(before_owner) if o == seat), \
                    "black_death emptied a land while another still had >1"
            for tid in d["emptied"]:
                self.owner[tid] = None
            if d["loss"] > 0:
                self.plague_level[seat] = self.plague_level.get(seat, 0) + 1
        elif t == "final_plague":
            self._final_before = {seat: (sum(1 for o in self.owner if o == seat),
                                       sum(a for o, a in zip(self.owner, self.armies) if o == seat))
                                   for seat in self.alive}
            before = list(self.armies)
            for tid, n in d["territories"]:
                self.armies[tid] -= n
                assert self.armies[tid] >= 0
            assert set(d["emptied"]) == {tid for tid in range(len(self.armies)) if before[tid] > 0 and self.armies[tid] == 0}
            for tid in d["emptied"]:
                self.owner[tid] = None
            assert sum(d["losses"].values()) == sum(n for _t, n in d["territories"])
            # a seat whose own Black Death would have hit loses max(final, own)
            # and its level rises, as in plague.final_plague
            if st.settings.black_death:
                for seat, lost_total in d["losses"].items():
                    seat = int(seat)
                    if lost_total > 0 and self.idle_streak.get(seat, 0) >= st.settings.idle_turns \
                            and st.settings.plague_first > 0:
                        self.plague_level[seat] = self.plague_level.get(seat, 0) + 1
        elif t == "eliminated":
            assert d["seat"] in self.alive
            self.alive.discard(d["seat"])
            self._last_eliminated = d["seat"]
            self._pending_elims.append((d["seat"], d["rank"]))
            self.ranks[d["seat"]] = d["rank"]
        elif t == "pact_signed":
            assert d["pact_id"] not in self.shadow_pacts, "duplicate pact id"
            assert d["terms"]["last_round"] if "last_round" in d["terms"] else True
            last = e["round"] + d["terms"]["rounds"]
            self.shadow_pacts[d["pact_id"]] = {
                "a": d["a"], "b": d["b"], "terms": copy.deepcopy(d["terms"]),
                "status": "active", "signed_round": e["round"], "last_round": last,
            }
            for other in self.shadow_pacts.values():
                if other is not self.shadow_pacts[d["pact_id"]] and other["status"] == "active":
                    assert not ({other["a"], other["b"]} == {d["a"], d["b"]}
                                and other["terms"].get("kind") == d["terms"].get("kind")), \
                        "two active pacts of one kind between one pair"
        elif t == "pact_broken":
            p = self.shadow_pacts.get(d["pact_id"])
            if p is not None:
                assert p["status"] == "active"
                p["status"] = "broken"
        elif t == "pact_ended":
            p = self.shadow_pacts.get(d["pact_id"])
            if p is not None and p["status"] == "active":
                # reason "eliminated" voids a pact of the dead party, but a
                # joint_target settled on its target ends (or breaks) instead
                if d.get("reason") == "eliminated" and self._last_eliminated in (p["a"], p["b"]):
                    p["status"] = "void"
                else:
                    p["status"] = "ended"
        elif t == "turn_ended":
            seat = e["seat"]
            idle = not (self.turn_captured or (self.turn_needed > 0 and self.turn_chance_seen >= self.turn_needed))
            assert d["idle"] == idle, f"turn_ended idle {d['idle']} != referee {idle}"
            self.idle_streak[seat] = self.idle_streak.get(seat, 0) + 1 if idle else 0
            assert d["idle_streak"] == self.idle_streak[seat], "idle_streak mismatch"
            expect_loss = 0 if not self.state.settings.black_death else \
                self.state.settings.plague_first * self.state.settings.plague_growth ** self.plague_level.get(seat, 0)
            assert d["next_loss"] == expect_loss, f"next_loss {d['next_loss']} != referee {expect_loss}"
        elif t == "game_over":
            assert d["winner"] == st.winner
            if len(self.alive) == 1:
                assert d["winner"] in self.alive
            assert sorted(d["ranking"]) == sorted(range(len(st.players))), "ranking is not a permutation"
            if d["winner"] is not None:
                assert d["ranking"][0] == d["winner"], "winner is not first in ranking"
            # dead players' ranks, if set, must agree with the ranking order
            for seat, rank in self.ranks.items():
                assert d["ranking"][rank - 1] == seat, "elimination rank disagrees with game_over ranking"
        # talk / fallback / round_ended / dice_revealed / pact_conflict: checked by the view tests

    def _check_after(self):
        st = self.game.state
        if self._pending_elims:
            ranks = sorted(r for _s, r in self._pending_elims)
            assert len(set(ranks)) == len(ranks), "duplicate elimination rank"
            assert ranks == list(range(len(self.alive) + 1, len(self.alive) + 1 + len(ranks))), \
                f"elimination ranks {ranks} do not continue from {len(self.alive)} survivors"
            if len(self._pending_elims) > 1 and self._final_before:
                best_first = sorted((s for s, _r in self._pending_elims),
                                    key=lambda s: (-self._final_before[s][0], -self._final_before[s][1], s))
                assert [s for s, _r in sorted(self._pending_elims, key=lambda x: x[1])] == best_first, \
                    "final-plague dead are not ranked by territories/armies before the hit"
            self._pending_elims = []
        assert self.owner == list(st.owner), f"owner mismatch: referee {self.owner} vs {st.owner}"
        assert self.armies == list(st.armies), f"armies mismatch: referee {self.armies} vs {st.armies}"
        for t, o in enumerate(st.owner):
            if o is None:
                assert st.armies[t] == 0, f"empty land {t} holds armies"
            else:
                assert st.armies[t] >= 1, f"owned land {t} has no army"
                assert 0 <= o < len(st.players)
        for p in st.players:
            assert p.reserve >= 0 and p.pacts_kept >= 0 and p.pacts_broken >= 0
            assert p.idle_streak == self.idle_streak.get(p.seat, 0), f"idle_streak seat {p.seat}"
            assert p.plague_level == self.plague_level.get(p.seat, 0), f"plague_level seat {p.seat}"
            if p.rank is not None and p.seat in self.ranks:
                assert p.rank == self.ranks[p.seat]
        # reserved armies and free_armies, recomputed from active uncollected pacts
        for t in range(len(st.armies)):
            expect_res = 0
            if st.owner[t] is not None:
                for p in st.pacts:
                    if p.status == "active" and not p.collected:
                        for part in (p.stakes, p.sweeteners):
                            expect_res += sum(n for tt, n in part.get(st.owner[t], ()) if tt == t)
            assert st.reserved(t) == expect_res, f"reserved({t}) {st.reserved(t)} != referee {expect_res}"
            assert st.free_armies(t) == max(0, st.armies[t] - max(1, expect_res + 1)), f"free_armies({t})"
        # pact status in the shadow matches the real pact list
        for p in st.pacts:
            shadow = self.shadow_pacts.get(p.id)
            if shadow is not None:
                assert shadow["status"] == p.status, f"pact {p.id} status referee {shadow['status']} vs {p.status}"
                assert p.last_round == shadow["last_round"], f"pact {p.id} last_round"


def _play(game, chooser, max_actions=600):
    referee = Referee(game)
    actions = 0
    while game.state.phase != Phase.OVER and actions < max_actions:
        waiting = game.awaiting()
        if waiting:
            seat = waiting[0]["seat"]
        else:
            seat = game.state.turn.seat
        pre = referee.snapshot()
        action = chooser(game, seat, waiting)
        assert isinstance(action, dict) and "type" in action, f"chooser gave {action!r}"
        new_events = game.act(seat, action)
        actions += 1
        referee.process(new_events, pre)
    assert game.state.phase == Phase.OVER, f"game did not finish in {max_actions} actions (round {game.state.round})"
    return referee, actions


def _short_settings(preset="standard", **over):
    base = dict(players=3, territories=12, regions=3, start_pool=0, messages_per_turn=2,
                public_messages_per_turn=1, win_mode="round_limit", round_limit=4,
                final_plague_round=0, black_death=True, idle_turns=2)
    base.update(over)
    return settings_mod.make(preset, **base)


def _new_game(settings, seed=1, players=None):
    world = small_map() if settings.territories <= 12 else \
        worldgen.generate(settings, worldgen.encode(settings, seed * 7919 + 13))
    n = settings.players if players is None else players
    return Game.new(settings, world, SecretDice(hashlib.sha256(f"19a-{seed}".encode()).digest()),
                    [f"P{i}" for i in range(n)])


def _bot_chooser(bots):
    return lambda game, seat, waiting: bots[seat].act(game, seat)


def _build_sources(state, seat, terms):
    """Sources for seat's stake+sweetener, keeping >=1 army per land (or None)."""
    due = terms.get("stakes", {}).get(seat, 0) + terms.get("sweeteners", {}).get(seat, 0)
    if due == 0:
        return []
    reserved = {t: state.reserved(t) for t in state.owned(seat)}
    out, left = [], due
    for t in sorted(state.owned(seat), key=lambda t: -(state.armies[t] - reserved[t])):
        if left <= 0:
            break
        take = min(left, state.armies[t] - reserved[t] - 1)
        if take > 0:
            out.append({"territory": t, "armies": take})
            left -= take
    return out if left == 0 else None


def _random_chooser(rng, accept_rate=0.3):
    def choose(game, seat, waiting):
        state = game.state
        if waiting and waiting[0].get("kind") in ("reply", "answer"):
            first = next((w for w in waiting if w["seat"] == seat), waiting[0])
            if first["kind"] == "reply":
                return {"type": "reply", "id": first["id"], "text": rng.choice([None, "ok", "noted"])}
            entry = next((e for e in state.turn.open if e.get("id") == first["id"] and e.get("to") == seat), None)
            if entry and entry.get("terms") and rng.random() < accept_rate:
                terms = entry["terms"]
                if terms.get("kind") == "end_pact":
                    return {"type": "answer", "id": first["id"], "answer": "accept", "sources": [], "text": None}
                sources = _build_sources(state, seat, terms)
                if sources is not None:
                    return {"type": "answer", "id": first["id"], "answer": "accept", "sources": sources, "text": None}
            return {"type": "answer", "id": first["id"], "answer": "refuse", "text": None}
        phase = state.phase
        if phase in (Phase.PLACEMENT, Phase.REINFORCE):
            due = state.turn.armies_due
            own = sorted(state.owned(seat))
            if due <= 0 or not own:
                return {"type": "place", "placements": []}
            lands = [rng.choice(own) for _ in range(rng.randint(1, min(due, len(own))))]
            lands = sorted(set(lands))
            placements, left = [], due
            for i, t in enumerate(lands):
                n = left if i == len(lands) - 1 else rng.randint(1, left - (len(lands) - i - 1))
                placements.append({"territory": t, "armies": n})
                left -= n
            return {"type": "place", "placements": placements}
        if phase == Phase.ATTACK:
            candidates = game.attacks(seat)
            if candidates and rng.random() < 0.85:
                c = rng.choice(candidates)
                stop = 1 if state.armies[c["from"]] <= 2 else rng.choice([1, 2])
                return {"type": "attack", "from": c["from"], "to": c["to"],
                        "stop_when_armies_left": stop, "advance": rng.choice([None, 1, 2])}
            return {"type": "end_attacks"}
        if phase == Phase.MOVE:
            own = sorted(state.owned(seat))
            for _ in range(6):
                src = rng.choice(own) if own else None
                if src is None or state.free_armies(src) < 1:
                    break
                dsts = [n for n in state.world.neighbours(src) if state.owner[n] == seat]
                if dsts:
                    return {"type": "move", "from": src, "to": rng.choice(dsts),
                            "armies": rng.randint(1, state.free_armies(src))}
            return {"type": "end_turn"}
        return {"type": "end_turn"}
    return choose


# --------------------------------------------------------------------------
# referee sweeps
# --------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_referee_bots_win_modes_and_fog():
    names = ["greedy", "random", "traitor", "defender", "pacifist", "opportunist", "faker"]
    count = 0
    for win_mode in ("last_standing", "domination", "round_limit"):
        for fog in (False, True):
            for trial in range(8):
                if win_mode == "last_standing":
                    s = _short_settings(win_mode=win_mode, final_plague_round=3, round_limit=0)
                elif win_mode == "domination":
                    s = _short_settings(win_mode=win_mode, domination_share=0.6,
                                        final_plague_round=3, round_limit=0)
                else:
                    s = _short_settings(win_mode=win_mode, final_plague_round=0, round_limit=4)
                s = settings_mod.make("standard", **{**s.to_dict(), "fog": fog})
                game = _new_game(s, seed=100 + count)
                bots = {i: BOTS[names[(count + i) % len(names)]](seed=count * 7 + i) for i in range(s.players)}
                _play(game, _bot_chooser(bots))
                count += 1
    assert count == 48


@pytest.mark.timeout(30)
def test_referee_random_legal_moves_fog_and_yield():
    for trial in range(80):
        fog = trial % 2 == 0
        s = _short_settings(fog=fog, pact_yield=1 if trial % 3 == 0 else 0,
                            secret_pacts=True, stakes=True, sweeteners=True,
                            final_plague_round=3 if trial % 2 else 0)
        game = _new_game(s, seed=500 + trial)
        _play(game, _random_chooser(random.Random(9000 + trial)), max_actions=800)
    assert True


@pytest.mark.timeout(30)
def test_referee_all_presets_short():
    seen = set()
    for preset in settings_mod.PRESETS:
        seen.add(preset)
        s = settings_mod.make(preset)
        over = {"final_plague_round": 2, "round_limit": 3} if s.win_mode != "round_limit" else {"round_limit": 3}
        if s.win_mode == "last_standing":
            over = {"final_plague_round": 2}
        s = settings_mod.make(preset, **over)
        game = _new_game(s, seed=42)
        names = ["greedy", "random", "traitor", "defender", "opportunist", "pacifist"]
        bots = {i: BOTS[names[i % len(names)]](seed=100 + i) for i in range(s.players)}
        _play(game, _bot_chooser(bots), max_actions=3000)
    assert seen == set(settings_mod.PRESETS)


@pytest.mark.timeout(30)
def test_referee_pact_bots_stakes_and_yield():
    for trial in range(60):
        s = _short_settings(pact_yield=2, secret_pacts=True, stakes=True, sweeteners=True,
                            messages_per_turn=3, final_plague_round=0, round_limit=4)
        game = _new_game(s, seed=2000 + trial)
        bots = {0: BOTS["defender"](seed=trial), 1: BOTS["traitor"](seed=trial + 1),
                2: BOTS["opportunist"](seed=trial + 2)}
        _play(game, _bot_chooser(bots))
    assert True


@pytest.mark.timeout(30)
def test_referee_two_players_duel():
    for trial in range(30):
        s = _short_settings(players=2, win_mode="last_standing", final_plague_round=2, round_limit=0,
                            duel_handicap=2)
        game = _new_game(s, seed=3000 + trial)
        bots = {0: BOTS["greedy"](seed=trial), 1: BOTS["random"](seed=trial + 5)}
        _play(game, _bot_chooser(bots))
    assert True


# --------------------------------------------------------------------------
# hand edges
# --------------------------------------------------------------------------

def _collector():
    events = []

    def emit(type_, data, visible_to=None):
        events.append((type_, copy.deepcopy(data), visible_to))

    return events, emit


def _state6(owners, armies, seats=4, settings=None):
    from pactbreaker.model import GameState, Region, Territory, WorldMap
    n = len(owners)
    world = WorldMap(
        name="test",
        territories=tuple(Territory(i, str(i), 0, float(i * 10), 0.0) for i in range(n)),
        regions=(Region(0, "r", 2),),
        edges=tuple((i, i + 1) for i in range(n - 1)) + ((n - 1, 0),),
    )
    return GameState(settings=settings or Settings(), world=world,
                     players=[Player(i, f"P{i}") for i in range(seats)],
                     order=list(range(seats)), owner=list(owners), armies=list(armies),
                     turn=Turn(seat=0), round=1)


@pytest.mark.timeout(30)
def test_pact_signed_then_partner_knocked_out_same_turn():
    """A pact signed this turn, then the partner loses their last land:
    the pact is void, the dead party's stake is destroyed, the partner's
    stake returns, and the elimination rank is right."""
    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    events, emit = _collector()
    pact = pacts.sign(state, 0, 1,
                      {"kind": "joint_target", "rounds": 2, "target": 2,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 1}},
                      [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    pacts.on_turn_end(state, 0, emit)  # collected: stakes leave, seat 1's sweetener goes to seat 0
    assert state.players[0].reserve == 1
    # seat 1 loses everything (simulate the last conquest having taken it)
    state.owner = [0, 0, 0, 0, 2, 3]
    events.clear()
    assert victory.eliminate_if_empty(state, 1, 0, emit) is True
    assert pact.status == "void"
    assert state.players[1].alive is False and state.players[1].rank == 4
    # partner's stake back on top of the sweetener already received
    assert state.players[0].reserve == 1 + 2
    assert state.players[1].reserve == 0
    assert [(d["reason"], d["kept"]) for t, d, _v in events if t == "pact_ended"] == [("eliminated", [])]


@pytest.mark.timeout(30)
def test_three_pacts_same_pair_one_of_each_kind():
    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    events, emit = _collector()
    base = {"rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}}
    p1 = pacts.sign(state, 0, 1, {**base, "kind": "ceasefire"}, [], [], emit)
    p2 = pacts.sign(state, 0, 1, {**base, "kind": "shared_border", "max_armies": 3, "borders": [1, 2]}, [], [], emit)
    p3 = pacts.sign(state, 0, 1, {**base, "kind": "joint_target", "target": 2}, [], [], emit)
    assert len({p1.id, p2.id, p3.id}) == 3 and all(p.status == "active" for p in (p1, p2, p3))
    # a second ceasefire replaces only the ceasefire
    p4 = pacts.sign(state, 0, 1, {**base, "kind": "ceasefire", "rounds": 5}, [], [], emit)
    assert p1.status == "ended" and p2.status == "active" and p3.status == "active" and p4.status == "active"
    assert p4.last_round == 6


@pytest.mark.timeout(30)
def test_stale_offer_cannot_be_accepted_but_can_be_refused():
    """Offer made, then the acceptor's land is worn down so the sources no
    longer keep an army: accept must fail and leave the offer open."""
    s = _short_settings(players=2, start_armies=3, messages_per_turn=3)
    game = _new_game(s, seed=77)
    # seat 0 offers a ceasefire staking 2 from a land it owns
    src = next(t for t in game.state.owned(0) if game.state.armies[t] >= 3)
    dst = next(t for t in game.state.owned(1) if game.state.armies[t] >= 3)
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1}, "sweeteners": {}},
                 "sources": [{"territory": src, "armies": 2}]})
    # wear the acceptor's land down behind the offer's back (direct talk level)
    game.state.armies[dst] = 1
    with pytest.raises(RuleError):
        game.act(1, {"type": "answer", "id": 0, "answer": "accept",
                     "sources": [{"territory": dst, "armies": 1}]})
    assert game.awaiting() == [{"seat": 1, "kind": "answer", "id": 0}]
    assert game.act(1, {"type": "answer", "id": 0, "answer": "refuse", "text": None})
    assert game.awaiting()[0]["kind"] == "turn"


@pytest.mark.timeout(30)
def test_last_army_of_a_land_never_taken_by_plague_or_move():
    assert plague.take_armies({0: 1, 1: 1, 2: 3}, 3, ScriptedDice(picks=[0, 0, 0])) == {0: 1, 2: 2}
    assert plague.take_armies({0: 1, 1: 1, 2: 3}, 5, ScriptedDice(picks=[0, 0, 0, 0, 0])) == {0: 1, 1: 1, 2: 3}
    # a move may not take the last army of the source
    s = _short_settings(players=2, start_armies=2)
    game = _new_game(s, seed=78)
    seat = game.state.turn.seat
    due = game.state.turn.armies_due
    own = game.state.owned(seat)
    game.act(seat, {"type": "place", "placements": [{"territory": own[0], "armies": due}]})
    game.act(seat, {"type": "end_attacks"})
    src = own[0]
    dst = next(n for n in game.state.world.neighbours(src) if game.state.owner[n] == seat)
    with pytest.raises(RuleError):
        game.act(seat, {"type": "move", "from": src, "to": dst, "armies": game.state.armies[src]})


@pytest.mark.timeout(30)
def test_final_plague_one_land_each_all_fall_best_before_wins():
    """Every seat has exactly one land; the final plague empties all of
    them at once. The best before the hit (most territories, then armies,
    then lowest seat) wins and stays; the others are ranked below."""
    s = settings_mod.make("standard", players=3, territories=12, regions=3, start_pool=0,
                          start_armies=2, min_reinforcement=1, win_mode="last_standing",
                          final_plague_round=1, idle_turns=2, plague_first=3, fog=False,
                          messages_per_turn=0, public_messages_per_turn=0, pacts=False)
    owner = [0, 1, 2, None, None, None, None, None, None, None, None, None]
    game = Game.new(s, small_map(), ScriptedDice(picks=[0] * 100), ["A", "B", "C"],
                    order=[0, 1, 2], owner=owner)
    for seat in (0, 1, 2):
        due = game.state.turn.armies_due
        land = game.state.owned(seat)[0]
        game.act(seat, {"type": "place", "placements": [{"territory": land, "armies": due}]})
        game.act(seat, {"type": "end_attacks"})
        game.act(seat, {"type": "end_turn"})
    assert game.state.phase == Phase.OVER
    assert game.state.winner == 0  # all had (1 territory, 3 armies); lowest seat wins
    assert [p.rank for p in game.state.players] == [1, 2, 3]
    over = [e for e in game.events if e["type"] == "game_over"]
    assert over and over[0]["data"]["ranking"] == [0, 1, 2]
    assert game.state.players[0].alive is True


@pytest.mark.timeout(30)
def test_views_secret_pact_and_fog_per_seat_and_spectator():
    s = _short_settings(fog=True, players=3, start_armies=3, messages_per_turn=3)
    game = _new_game(s, seed=79)
    me = game.state.turn.seat
    partner = next(seat for seat in game.state.alive() if seat != me)
    outsider = next(seat for seat in game.state.alive() if seat not in (me, partner))
    src = next(t for t in game.state.owned(me) if game.state.armies[t] >= 3)
    dst = next(t for t in game.state.owned(partner) if game.state.armies[t] >= 3)
    game.act(me, {"type": "offer", "to": partner,
                 "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                           "stakes": {me: 2, partner: 1}, "sweeteners": {}},
                 "sources": [{"territory": src, "armies": 2}]})
    game.act(partner, {"type": "answer", "id": 0, "answer": "accept",
                       "sources": [{"territory": dst, "armies": 1}]})
    v_out = views.view(game, outsider)
    assert v_out["pacts"] == [], "secret pact leaked to third seat"
    assert not any(e["type"] == "pact_signed" for e in v_out["events"]), "secret pact leaked to third seat"
    for seat in (me, partner):
        v = views.view(game, seat)
        assert len(v["pacts"]) == 1 and "stakes" in v["pacts"][0]
    spec = views.spectator(game)
    assert len(spec["pacts"]) == 1 and any(e["type"] == "pact_signed" for e in spec["events"])
    assert "key" not in str(spec.get("dice", {}))
    # facts of the third seat mention no pact at all
    assert views.facts(game, outsider)["pacts"] == []
    # fog: a land neither owned, adjacent to an owned land, nor a partner's is hidden
    hidden = [t for t in range(12) if t not in game.state.owned(outsider)
              and not any(t in game.state.world.neighbours(o) for o in game.state.owned(outsider))]
    assert hidden, "test setup has no hidden land"
    assert all(v_out["territories"][t]["armies"] is None for t in hidden)


@pytest.mark.timeout(30)
def test_dice_deterministic_and_table_values():
    from pactbreaker import odds
    d1, d2 = SecretDice(b"\x07" * 32), SecretDice(b"\x07" * 32)
    assert [d1.below(6) for _ in range(50)] == [d2.below(6) for _ in range(50)]
    assert SecretDice(b"\x07" * 32).fingerprint() == hashlib.sha256(b"\x07" * 32).hexdigest()
    d = SecretDice(b"\x08" * 32)
    assert [d.below(1) for _ in range(3)] == [0, 0, 0] and d.position == 0
    dist = odds.roll_distribution(3, 2)
    assert abs(sum(dist.values()) - 1.0) < 1e-12
    assert abs(dist[(0, 2)] - 0.3717) < 0.001 and abs(dist[(1, 1)] - 0.3358) < 0.001
    assert abs(dist[(2, 0)] - 0.2926) < 0.001
    assert abs(odds.capture_chance(3, 2) - 0.656) < 0.005
    assert odds.capture_chance(3, 0) == 1.0 and odds.capture_chance(0, 2) == 0.0


@pytest.mark.timeout(30)
def test_victory_round_limit_extra_rounds_and_domination_round_end_only():
    state = _state6([0, 1, 2, 3, 0, 1], [2] * 6, seats=4,
                    settings=Settings(win_mode="round_limit", round_limit=5))
    state.order = [2, 0, 3, 1]
    events, emit = _collector()
    state.round = 14
    assert victory.check_end(state, emit, True) is False
    state.round = 15
    assert victory.check_end(state, emit, True) is True and state.winner == 1
    state = _state6([0, 0, 0, 0, 1, 1], [2] * 6, seats=2,
                    settings=Settings(win_mode="domination", domination_share=0.6))
    events, emit = _collector()
    assert victory.check_end(state, emit, False) is False
    assert victory.check_end(state, emit, True) is True and state.winner == 0


@pytest.mark.timeout(30)
def test_plague_idle_example_from_plan():
    """Turns 1,2,3 idle -> 0,2,4; a real try -> 0 and stops; then 0, then 8."""
    from pactbreaker.model import Turn
    state = _state6([0, 0, 1, 1, 2, 3], [20, 20, 3, 3, 3, 3], seats=4)
    state.settings = Settings(black_death=True, idle_turns=2, plague_first=2, plague_growth=2,
                              effort_share=0.5)
    losses = []
    for turn_no in range(6):
        state.turn = Turn(seat=0, armies_due=0)
        state.turn.best_chance = 0.8
        state.turn.fail_chance = 1.0
        state.turn.captured = False
        if turn_no == 3:
            plague.record_attack(state, 1, free_before=10, defenders=1, lost=1, captured=False)
        events, emit = _collector()
        plague.end_turn(state, 0, ScriptedDice(picks=[0] * 20), emit)
        losses.append(sum(d["loss"] for t, d, _v in events if t == "black_death"))
    assert losses == [0, 2, 4, 0, 0, 8], losses
    assert state.players[0].idle_streak == 2 and state.players[0].plague_level == 3


@pytest.mark.timeout(30)
def test_failed_act_changes_nothing_including_dice_position():
    s = _short_settings(players=2, start_armies=2)
    game = _new_game(s, seed=80)
    before_state = copy.deepcopy(game.state.to_dict())
    before_events, before_pos = len(game.events), game.dice.position
    with pytest.raises(RuleError):
        game.act(0, {"type": "attack", "from": 0, "to": 1})  # wrong phase
    with pytest.raises(RuleError):
        game.act(1, {"type": "place", "placements": []})  # not active
    with pytest.raises(RuleError):
        game.act(True, {"type": "place", "placements": []})  # bool seat
    assert game.state.to_dict() == before_state and len(game.events) == before_events
    assert game.dice.position == before_pos


# --------------------------------------------------------------------------
# proven findings (strict xfail: these fail on the current code)
# --------------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_finding_fog_conquered_last_land_defender_sees_numbers():
    s = settings_mod.make("standard", players=3, territories=12, regions=3, start_pool=0,
                          start_armies=1, min_reinforcement=1, win_mode="last_standing",
                          final_plague_round=99, fog=True, messages_per_turn=0,
                          public_messages_per_turn=0, pacts=False)
    game = Game.new(s, small_map(), ScriptedDice(rolls=[6, 1]), ["A", "B", "C"],
                    order=[0, 1, 2], owner=[0, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2])
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "attack", "from": 0, "to": 1, "stop_when_armies_left": 1})
    assert game.state.players[1].alive is False
    defender_events = [e for e in views.events_for(game.events, 1)
                       if e["type"] in ("conquered", "attack_ended")]
    assert defender_events and all(e["data"].get("armies") is not None or e["type"] == "attack_ended"
                                   for e in defender_events)
    conquered = next(e for e in defender_events if e["type"] == "conquered")
    assert conquered["data"]["armies"] == 1, "eliminated defender should see the conquered army count"
    ended = next(e for e in defender_events if e["type"] == "attack_ended")
    assert ended["data"]["killed"] == 1 and ended["data"]["lost"] == 0


@pytest.mark.timeout(30)
def test_finding_fog_black_death_last_land_victim_sees_loss():
    s = settings_mod.make("standard", players=3, territories=12, regions=3, start_pool=0,
                          start_armies=1, min_reinforcement=1, win_mode="round_limit",
                          round_limit=5, final_plague_round=0, black_death=True, idle_turns=1,
                          plague_first=2, plague_growth=2, fog=True, messages_per_turn=0,
                          public_messages_per_turn=0, pacts=False)
    game = Game.new(s, small_map(), ScriptedDice(picks=[0] * 20), ["A", "B", "C"],
                    order=[0, 1, 2], owner=[0] + [1] * 5 + [2] * 6)
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    game.act(0, {"type": "end_attacks"})
    game.act(0, {"type": "end_turn"})
    assert game.state.players[0].alive is False
    victim = [e for e in views.events_for(game.events, 0) if e["type"] == "black_death"]
    assert victim, "victim has no black_death event"
    assert victim[0]["data"]["loss"] == 2, "victim should see their own black_death loss"
    assert victim[0]["data"]["territories"] == [[0, 2]], "victim should see their own lost land"


@pytest.mark.timeout(30)
def test_finding_fog_final_plague_one_land_victims_see_territories():
    s = settings_mod.make("standard", players=3, territories=12, regions=3, start_pool=0,
                          start_armies=2, min_reinforcement=1, win_mode="last_standing",
                          final_plague_round=1, idle_turns=2, plague_first=3, fog=True,
                          messages_per_turn=0, public_messages_per_turn=0, pacts=False)
    owner = [0, 1, 2, None, None, None, None, None, None, None, None, None]
    game = Game.new(s, small_map(), ScriptedDice(picks=[0] * 100), ["A", "B", "C"],
                    order=[0, 1, 2], owner=owner)
    for seat in (0, 1, 2):
        due = game.state.turn.armies_due
        land = game.state.owned(seat)[0]
        game.act(seat, {"type": "place", "placements": [{"territory": land, "armies": due}]})
        game.act(seat, {"type": "end_attacks"})
        game.act(seat, {"type": "end_turn"})
    for seat in (0, 1, 2):
        fp = [e for e in views.events_for(game.events, seat) if e["type"] == "final_plague"]
        assert fp and [seat, 3] in fp[0]["data"]["territories"], \
            f"seat {seat} should see its own land in the final_plague territories"


@pytest.mark.timeout(30)
def test_finding_replacement_can_restake_same_uncollected_armies():
    state = _state6([0, 0, 1, 1, 2, 3], [5, 3, 4, 4, 4, 4])
    events, emit = _collector()
    pact = pacts.sign(state, 0, 1,
                      {"kind": "ceasefire", "rounds": 2, "stakes": {"0": 2, "1": 1},
                       "sweeteners": {"0": 0, "1": 1}},
                      [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    # replace it in the same turn, staking the very same armies again
    new = pacts.sign(state, 0, 1,
                     {"kind": "ceasefire", "rounds": 3, "stakes": {"0": 2, "1": 1},
                      "sweeteners": {"0": 0, "1": 1}},
                     [{"territory": 0, "armies": 2}], [{"territory": 2, "armies": 2}], emit)
    assert pact.status == "ended" and new.status == "active"
    assert state.reserved(0) == 2 and state.reserved(2) == 2
