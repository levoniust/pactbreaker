"""Simple bots. Each reads the game, never changes it, and answers one action at a time."""

from __future__ import annotations

import copy
import random
from typing import Any, Protocol

from .views import _visible_for


class Bot(Protocol):
    """One action for ``game.act``; must also answer talk addressed to its seat."""

    def act(self, view: Any, seat: int) -> dict: ...


def _state(view: Any) -> Any:
    return getattr(view, "state", view)


def _fog_state(state: Any, seat: int) -> Any:
    """With fog of war a copy in which every army count the seat may not see is the average of those it sees."""
    if not _field(_field(state, "settings", None), "fog", False):
        return state
    visible = _visible_for(state, seat)
    armies = _armies(state)
    seen = [armies[t] for t in visible]
    average = round(sum(seen) / len(seen)) if seen else 1
    masked = copy.copy(state)
    masked.armies = [n if t in visible else average for t, n in enumerate(armies)]
    return masked


def _phase(state: Any) -> str:
    phase = getattr(state, "phase", "")
    value = getattr(phase, "value", phase)
    return str(value).lower()


def _turn_no(state: Any) -> int:
    return int(getattr(state, "turn_no", 0) or 0)


def _owners(state: Any) -> list:
    return list(getattr(state, "owner", ()) or ())


def _armies(state: Any) -> list:
    return list(getattr(state, "armies", ()) or ())


def _players(state: Any) -> list:
    return list(getattr(state, "players", ()) or ())


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _neighbours(state: Any, tid: int) -> tuple[int, ...]:
    world = getattr(state, "world", None)
    if world is not None and hasattr(world, "neighbours"):
        try:
            return tuple(world.neighbours(tid))
        except Exception:
            pass
    edges = getattr(world, "edges", ()) if world is not None else ()
    result = {b for a, b in edges if a == tid} | {a for a, b in edges if b == tid}
    return tuple(sorted(result))


def _reserved(state: Any, tid: int) -> int:
    try:
        return int(state.reserved(tid))
    except Exception:
        return 0


def _free(state: Any, tid: int) -> int:
    try:
        return int(state.free_armies(tid))
    except Exception:
        armies = _armies(state)
        if 0 <= tid < len(armies):
            return max(0, armies[tid] - max(1, _reserved(state, tid) + 1))
        return 0


def _owned(state: Any, seat: int) -> list[int]:
    return [t for t, owner in enumerate(_owners(state)) if owner == seat]


def _alive(state: Any) -> list[int]:
    players = _players(state)
    if not players:
        return []
    return [int(_field(p, "seat")) for p in players if _field(p, "alive", True)]


def _heuristic_chance(free: int, defenders: int) -> float:
    if defenders <= 0:
        return 1.0
    if free <= 0:
        return 0.0
    return free / (free + 1.5 * defenders)


def _amount(terms: dict, key: str, seat: int) -> int:
    part = terms.get(key) if isinstance(terms, dict) else None
    if not isinstance(part, dict):
        return 0
    for k in (seat, str(seat)):
        if k in part:
            try:
                return int(part[k] or 0)
            except Exception:
                return 0
    return 0


class _BaseBot:
    """Shared talk, placement, attack-candidate and move helpers."""

    def __init__(self, seed: int = 0):
        self.seed = seed
        self.rng = random.Random(seed)
        self._rng = self.rng
        self._last_turn: int | None = None
        self._attacked_turn: int | None = None
        self._offered_seats: set[int] = set()

    # -- talk ---------------------------------------------------------
    def _open_for(self, state: Any, seat: int) -> list[dict]:
        turn = getattr(state, "turn", None)
        open_entries = _field(turn, "open", []) or []
        return [e for e in open_entries if isinstance(e, dict) and e.get("to") == seat]

    def _reply_text(self, entry: dict) -> str | None:
        return None

    def _accepts_offer(self, terms: dict, state: Any, seat: int) -> bool:
        # Handshake only (no stakes or sweeteners for anyone), by default.
        return all(_amount(terms, key, s) == 0 for key in ("stakes", "sweeteners") for s in self._seats(state))

    def _seats(self, state: Any) -> list[int]:
        players = _players(state)
        if players:
            return [int(_field(p, "seat")) for p in players]
        return sorted({o for o in _owners(state) if o is not None})

    def _build_sources(self, state: Any, seat: int, terms: dict) -> list | None:
        """Sources for this seat's stake plus sweetener, keeping one army per source."""
        need = _amount(terms, "stakes", seat) + _amount(terms, "sweeteners", seat)
        if need <= 0:
            return []
        armies = _armies(state)
        candidates = sorted(
            _owned(state, seat),
            key=lambda t: (-(armies[t] if t < len(armies) else 0), t),
        )
        sources: list = []
        remaining = need
        for tid in candidates:
            if remaining <= 0:
                break
            capacity = armies[tid] - _reserved(state, tid) - 1 if tid < len(armies) else 0
            if capacity <= 0:
                continue
            take = min(remaining, capacity)
            sources.append({"territory": tid, "armies": take})
            remaining -= take
        return sources if remaining == 0 else None

    def _answer_offer(self, entry: dict, state: Any, seat: int) -> dict:
        terms = entry.get("terms") if isinstance(entry.get("terms"), dict) else {}
        if self._accepts_offer(terms, state, seat):
            sources = self._build_sources(state, seat, terms)
            if sources is not None:
                return {"type": "answer", "id": entry.get("id"), "answer": "accept", "sources": sources}
        return {"type": "answer", "id": entry.get("id"), "answer": "refuse"}

    def _handle_open(self, entry: dict, state: Any, seat: int) -> dict:
        kind = entry.get("kind")
        if kind == "offer":
            return self._answer_offer(entry, state, seat)
        if kind == "message":
            return {"type": "reply", "id": entry.get("id"), "text": self._reply_text(entry)}
        # Unknown open entry: stay silent rather than guess a form.
        return {"type": "reply", "id": entry.get("id"), "text": None}

    # -- placement ----------------------------------------------------
    def _placement_strategy(self) -> str:
        return "strongest_border"

    def _place(self, state: Any, seat: int) -> dict:
        turn = getattr(state, "turn", None)
        due = int(_field(turn, "armies_due", 0) or 0)
        owned = _owned(state, seat)
        if due <= 0 or not owned:
            return {"type": "place", "placements": []}
        armies = _armies(state)
        owners = _owners(state)
        placed: dict[int, int] = {}

        def current(tid: int) -> int:
            return armies[tid] + placed.get(tid, 0) if tid < len(armies) else placed.get(tid, 0)

        def border(tid: int) -> bool:
            return any(owners[n] != seat for n in _neighbours(state, tid) if n < len(owners))

        def enemy_armies(tid: int) -> list[int]:
            return [
                armies[n]
                for n in _neighbours(state, tid)
                if n < len(owners) and owners[n] is not None and owners[n] != seat and n < len(armies)
            ]

        def score(tid: int) -> tuple:
            strategy = self._placement_strategy()
            if strategy == "random":
                return (self.rng.random(),)
            if strategy == "threatened":
                enemies = enemy_armies(tid)
                return (max(enemies) if enemies else 0, sum(enemies), -current(tid), -tid)
            if strategy == "weakest_border":
                enemies = enemy_armies(tid)
                weakest = min(enemies) if enemies else 99
                return (border(tid), -weakest, -current(tid), -tid)
            # strongest_border: pile onto the strongest border territory.
            return (border(tid), current(tid), -tid)

        for _ in range(due):
            if strategy_is_random(self._placement_strategy()):
                choice = self.rng.choice(owned)
            else:
                choice = max(owned, key=score)
            placed[choice] = placed.get(choice, 0) + 1
        return {
            "type": "place",
            "placements": [{"territory": t, "armies": n} for t, n in sorted(placed.items())],
        }

    # -- attacks ------------------------------------------------------
    def _candidates(self, view: Any, state: Any, seat: int) -> list[dict]:
        attacks = getattr(view, "attacks", None)
        if callable(attacks):
            try:
                raw = list(attacks(seat) or [])
            except Exception:
                raw = None  # fall back to computing from state
            if raw is not None:
                # attacks() is authoritative, including when it says there are none.
                owners = _owners(state)
                candidates: list[dict] = []
                for item in raw:
                    if not isinstance(item, dict) or "from" not in item or "to" not in item:
                        continue
                    frm, to = int(item["from"]), int(item["to"])
                    if frm not in _owned(state, seat) or to not in _neighbours(state, frm):
                        continue
                    free = int(item.get("free", _free(state, frm)))
                    if free <= 0 or (owners and to < len(owners) and owners[to] == seat):
                        continue
                    defenders = int(item.get("defenders", _armies(state)[to] if to < len(_armies(state)) else 0))
                    chance = item.get("chance")
                    candidates.append(
                        {
                            "from": frm,
                            "to": to,
                            "free": free,
                            "defenders": defenders,
                            "owner": item.get("owner", owners[to] if to < len(owners) else None),
                            "chance": float(chance) if isinstance(chance, (int, float)) else None,
                        }
                    )
                return candidates
        # Fall back to computing from state alone.
        owners = _owners(state)
        armies = _armies(state)
        candidates: list[dict] = []
        for frm in _owned(state, seat):
            free = _free(state, frm)
            if free <= 0:
                continue
            for to in _neighbours(state, frm):
                if to < len(owners) and owners[to] == seat:
                    continue
                defenders = armies[to] if to < len(armies) else 0
                candidates.append(
                    {
                        "from": frm,
                        "to": to,
                        "free": free,
                        "defenders": defenders,
                        "owner": owners[to] if to < len(owners) else None,
                        "chance": None,
                    }
                )
        return candidates

    def _chance(self, candidate: dict) -> float:
        if candidate.get("chance") is not None:
            return candidate["chance"]
        return _heuristic_chance(candidate["free"], candidate["defenders"])

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        return None

    def _attack_action(self, candidate: dict, state: Any) -> dict:
        return {
            "type": "attack",
            "from": candidate["from"],
            "to": candidate["to"],
            "stop_when_armies_left": 1,
        }

    # -- move ---------------------------------------------------------
    def _move(self, state: Any, seat: int, random_move: bool = False) -> dict:
        owners = _owners(state)
        pairs = [
            (frm, to)
            for frm in _owned(state, seat)
            if _free(state, frm) > 0
            for to in _neighbours(state, frm)
            if to < len(owners) and owners[to] == seat
        ]
        if not pairs:
            return {"type": "end_turn"}
        if random_move:
            frm, to = self.rng.choice(pairs)
            return {"type": "move", "from": frm, "to": to, "armies": self.rng.randint(1, _free(state, frm))}
        armies = _armies(state)

        def score(pair: tuple[int, int]) -> tuple:
            frm, to = pair
            threat = max(
                (armies[n] for n in _neighbours(state, to) if n < len(owners) and owners[n] not in (None, seat)),
                default=0,
            )
            return (threat, _free(state, frm), -frm, -to)

        frm, to = max(pairs, key=score)
        return {"type": "move", "from": frm, "to": to, "armies": _free(state, frm)}

    def _pact_partners(self, state: Any, seat: int) -> set[int]:
        partners: set[int] = set()
        for pact in getattr(state, "pacts", []) or []:
            if _field(pact, "status", "") != "active":
                continue
            if _field(pact, "a") == seat and isinstance(_field(pact, "b"), int):
                partners.add(_field(pact, "b"))
            elif _field(pact, "b") == seat and isinstance(_field(pact, "a"), int):
                partners.add(_field(pact, "a"))
        return partners

    # -- main entry ---------------------------------------------------
    def act(self, view: Any, seat: int) -> dict:
        state = _fog_state(_state(view), seat)
        if _turn_no(state) != self._last_turn:
            self._last_turn = _turn_no(state)
            self._attacked_turn = None
            self._offered_seats = set()
        open_entries = self._open_for(state, seat)
        if open_entries:
            return self._handle_open(open_entries[0], state, seat)
        if getattr(state, "turn", None) is not None and _field(getattr(state, "turn"), "open", []):
            raise ValueError("open talk is addressed to another seat")
        phase = _phase(state)
        if phase in ("placement", "reinforce"):
            offer = self._maybe_offer(state, seat)
            if offer is not None:
                return offer
            return self._place(state, seat)
        if phase == "attack":
            chosen = self._choose_attack(self._candidates(view, state, seat), state, seat)
            if chosen is not None:
                return self._attack_action(chosen, state)
            return {"type": "end_attacks"}
        if phase == "move":
            return self._move(state, seat, random_move=isinstance(self, RandomBot))
        if phase == "over":
            return {"type": "end_turn"}
        return {"type": "end_turn"}

    def _maybe_offer(self, state: Any, seat: int) -> dict | None:
        return None

    def _yield_ceasefire_worth(self, terms: dict, state: Any, seat: int) -> bool:
        """A public ceasefire is worth paying for only while pact_yield repays it by its end."""
        if not isinstance(terms, dict) or terms.get("kind") != "ceasefire" or terms.get("secret"):
            return False
        per = _field(getattr(state, "settings", None), "pact_yield", 0)
        rounds = terms.get("rounds")
        if type(per) is not int or not 1 <= per <= 3 or type(rounds) is not int or rounds < 1:
            return False
        own = _amount(terms, "stakes", seat) + _amount(terms, "sweeteners", seat)
        return own <= per * rounds

    def _offer_yield_ceasefire(self, state: Any, seat: int) -> dict | None:
        """Offer a public handshake ceasefire, only when pact_yield makes one worth having."""
        if _phase(state) != "reinforce" or not _field(getattr(state, "settings", None), "pacts", True):
            return None
        per = _field(getattr(state, "settings", None), "pact_yield", 0)
        if type(per) is not int or not 1 <= per <= 3:
            return None
        turn = getattr(state, "turn", None)
        limit = _field(getattr(state, "settings", None), "messages_per_turn", None)
        if limit is not None and int(_field(turn, "messages", 0) or 0) >= int(limit):
            return None
        already = {p.b if _field(p, "a") == seat else p.a for p in getattr(state, "pacts", []) or []
                   if _field(p, "status", "") == "active" and _field(_field(p, "terms", {}), "kind", None) == "ceasefire"
                   and seat in (_field(p, "a"), _field(p, "b"))}
        owners = _owners(state)
        enemies = sorted({owners[to] for frm in _owned(state, seat) for to in _neighbours(state, frm)
                          if to < len(owners) and owners[to] is not None and owners[to] != seat},
                         key=lambda o: (o in self._offered_seats or o in already, o))
        for target in enemies:
            if target in self._offered_seats or target in already or target not in _alive(state):
                continue
            self._offered_seats.add(target)
            return {"type": "offer", "to": target,
                    "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
                    "sources": []}
        return None


def strategy_is_random(strategy: str) -> bool:
    return strategy == "random"


class RandomBot(_BaseBot):
    """Uniform random legal-ish action from what the state offers."""

    def _placement_strategy(self) -> str:
        return "random"

    def _reply_text(self, entry: dict) -> str | None:
        return "Noted. That is not a promise." if self.rng.random() < 0.5 else None

    def _accepts_offer(self, terms: dict, state: Any, seat: int) -> bool:
        return self.rng.random() < 0.5

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        if candidates and self.rng.random() < 0.7:
            return self.rng.choice(candidates)
        return None

    def _attack_action(self, candidate: dict, state: Any) -> dict:
        armies = _armies(state)
        frm = candidate["from"]
        upper = max(1, armies[frm] - 1) if frm < len(armies) else 1
        return {
            "type": "attack",
            "from": frm,
            "to": candidate["to"],
            "stop_when_armies_left": self.rng.randint(1, upper),
        }


class GreedyBot(_BaseBot):
    """Places on the strongest border and takes the best-chance attack."""

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        if not candidates:
            return None
        best = max(candidates, key=lambda c: (self._chance(c), c["free"], -c["defenders"], -c["from"], -c["to"]))
        return best if self._chance(best) >= 0.3 else None


class DefenderBot(_BaseBot):
    """Reinforces threatened borders, attacks only when it is nearly sure."""

    def _placement_strategy(self) -> str:
        return "threatened"

    def _accepts_offer(self, terms: dict, state: Any, seat: int) -> bool:
        return super()._accepts_offer(terms, state, seat) or self._yield_ceasefire_worth(terms, state, seat)

    def _maybe_offer(self, state: Any, seat: int) -> dict | None:
        return self._offer_yield_ceasefire(state, seat)

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        if not candidates:
            return None
        best = max(candidates, key=lambda c: (self._chance(c), c["free"], -c["from"], -c["to"]))
        return best if self._chance(best) >= 0.85 else None


class OpportunistBot(_BaseBot):
    """Reinforces next to the weakest neighbour and picks off weak targets."""

    def _placement_strategy(self) -> str:
        return "weakest_border"

    def _accepts_offer(self, terms: dict, state: Any, seat: int) -> bool:
        return self._yield_ceasefire_worth(terms, state, seat)

    def _maybe_offer(self, state: Any, seat: int) -> dict | None:
        return self._offer_yield_ceasefire(state, seat)

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        if not candidates:
            return None
        weakest = min(candidates, key=lambda c: (c["defenders"], -c["free"], -self._chance(c), c["from"], c["to"]))
        return weakest if self._chance(weakest) >= 0.35 else None


class PacifistBot(_BaseBot):
    """Never attacks; reinforces threatened borders and then ends the turn."""

    def _placement_strategy(self) -> str:
        return "threatened"

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        return None

    def _move(self, state: Any, seat: int, random_move: bool = False) -> dict:
        return {"type": "end_turn"}


class FakerBot(_BaseBot):
    """Makes at most one token attack per turn, leaving almost everything behind."""

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        if not candidates or self._attacked_turn == _turn_no(state):
            return None
        weakest = min(candidates, key=lambda c: (c["defenders"], -c["free"], c["from"], c["to"]))
        self._attacked_turn = _turn_no(state)
        return weakest

    def _attack_action(self, candidate: dict, state: Any) -> dict:
        armies = _armies(state)
        frm = candidate["from"]
        stop = max(1, armies[frm] - 1) if frm < len(armies) and armies[frm] > 1 else 1
        return {"type": "attack", "from": frm, "to": candidate["to"], "stop_when_armies_left": stop}


class TraitorBot(_BaseBot):
    """Offers handshake ceasefires, accepts offers, then attacks its pact partners."""

    def _accepts_offer(self, terms: dict, state: Any, seat: int) -> bool:
        return True

    def _maybe_offer(self, state: Any, seat: int) -> dict | None:
        if _phase(state) != "reinforce":
            return None
        turn = getattr(state, "turn", None)
        settings = getattr(state, "settings", None)
        if not _field(settings, "pacts", True):
            return None
        limit = _field(settings, "messages_per_turn", None)
        if limit is not None and int(_field(turn, "messages", 0) or 0) >= int(limit):
            return None
        owners = _owners(state)
        enemies: dict[int, int] = {}
        for frm in _owned(state, seat):
            for to in _neighbours(state, frm):
                owner = owners[to] if to < len(owners) else None
                if owner is not None and owner != seat:
                    enemies[owner] = enemies.get(owner, 0) + 1
        candidates = sorted(
            (o for o in enemies if o not in self._offered_seats and o in _alive(state)),
            key=lambda o: (-enemies[o], o),
        )
        if not candidates:
            return None
        target = candidates[0]
        self._offered_seats.add(target)
        return {
            "type": "offer",
            "to": target,
            "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}},
            "sources": [],
        }

    def _choose_attack(self, candidates: list[dict], state: Any, seat: int) -> dict | None:
        partners = self._pact_partners(state, seat)
        partner_targets = [c for c in candidates if c.get("owner") in partners]
        if partner_targets:
            return max(partner_targets, key=lambda c: (self._chance(c), c["free"], -c["from"], -c["to"]))
        if not candidates:
            return None
        best = max(candidates, key=lambda c: (self._chance(c), c["free"], -c["from"], -c["to"]))
        return best if self._chance(best) >= 0.5 else None


BOTS: dict[str, type] = {
    "random": RandomBot,
    "greedy": GreedyBot,
    "defender": DefenderBot,
    "opportunist": OpportunistBot,
    "pacifist": PacifistBot,
    "faker": FakerBot,
    "traitor": TraitorBot,
}
