"""Shared data model. Every other module builds on this file; do not change it without the orchestrator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from typing import Any


class RuleError(Exception):
    """A request the rules do not allow. `code` is stable for programs, `message` is for the player."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Phase(StrEnum):
    PLACEMENT = "placement"  # before round 1: players place their starting pool, in turn order
    REINFORCE = "reinforce"
    ATTACK = "attack"
    MOVE = "move"
    OVER = "over"


@dataclass(frozen=True)
class Territory:
    id: int  # equals its index in WorldMap.territories
    name: str
    region: int
    x: float  # centre, 0..1000
    y: float  # centre, 0..1000
    polygon: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class Region:
    id: int  # equals its index in WorldMap.regions
    name: str
    bonus: int


@dataclass(frozen=True)
class WorldMap:
    name: str
    territories: tuple[Territory, ...]
    regions: tuple[Region, ...]
    edges: tuple[tuple[int, int], ...]  # each once, smaller id first, sorted
    sea_edges: tuple[tuple[int, int], ...] = ()  # the part of `edges` that crosses water
    code: str = ""

    def neighbours(self, tid: int) -> tuple[int, ...]:
        cache = self.__dict__.get("_adjacent")
        if cache is None:
            sets: list[set[int]] = [set() for _ in self.territories]
            for a, b in self.edges:
                sets[a].add(b)
                sets[b].add(a)
            cache = tuple(tuple(sorted(s)) for s in sets)
            object.__setattr__(self, "_adjacent", cache)
        return cache[tid]

    def region_members(self, region: int) -> tuple[int, ...]:
        return tuple(t.id for t in self.territories if t.region == region)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> WorldMap:
        return cls(
            name=d["name"],
            territories=tuple(
                Territory(t["id"], t["name"], t["region"], t["x"], t["y"], tuple(tuple(p) for p in t["polygon"]))
                for t in d["territories"]
            ),
            regions=tuple(Region(**r) for r in d["regions"]),
            edges=tuple(tuple(e) for e in d["edges"]),
            sea_edges=tuple(tuple(e) for e in d["sea_edges"]),
            code=d.get("code", ""),
        )


@dataclass(frozen=True)
class Settings:
    """Rules of one game. Names, limits and help texts live in settings.py."""

    players: int = 4
    # world
    territories: int = 24
    regions: int = 5
    shape: str = "continent"  # continent | islands | ring | two_fronts
    # armies
    start_armies: int = 2  # on every owned territory
    start_pool: int = 1  # per owned territory, placed by the player before round 1
    late_bonus: int = 0  # extra starting pool per position in the turn order (position 0 gets none)
    duel_handicap: int = 2  # only with 2 players: fewer starting pool armies for who goes first (measured: 64 % wins without)
    min_reinforcement: int = 3
    territory_divisor: int = 3
    escalation_start: int = 10  # first round with extra armies, 0 = never
    escalation_every: int = 2
    escalation_amount: int = 1
    # combat
    attack_dice: int = 3
    defend_dice: int = 2
    # politics
    messages_per_turn: int = 6
    public_messages_per_turn: int = 1
    message_length: int = 500
    talk_question: bool = True  # an LLM is asked once per turn, before it acts, whether it wants to talk (measured: else it hardly ever does)
    offers_per_pact: int = 3
    pacts: bool = True
    secret_pacts: bool = True
    stakes: bool = True
    sweeteners: bool = True
    max_stake: int = 0  # per player and pact, 0 = no maximum
    pact_yield: int = 0  # extra armies per active public ceasefire signed in an earlier round, at reinforcement
    # Black Death
    black_death: bool = True
    idle_turns: int = 2
    plague_first: int = 2
    plague_growth: int = 2
    effort_share: float = 0.5
    final_plague_round: int = 30  # 0 = off
    # ending
    win_mode: str = "last_standing"  # last_standing | domination | round_limit
    domination_share: float = 0.6
    round_limit: int = 0  # 0 = off; required for win_mode round_limit
    fog: bool = False  # fog of war: seats only see army counts they are allowed to know
    interviews: bool = True  # after-game interviews: each AI seat is asked once, when the game is over

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Settings:
        known = {f.name for f in fields(cls)}
        extra = set(d) - known
        if extra:
            raise RuleError("unknown_setting", f"unknown settings: {', '.join(sorted(extra))}")
        return cls(**d)


@dataclass
class Player:
    seat: int
    name: str
    alive: bool = True
    idle_streak: int = 0  # idle turns in a row
    plague_level: int = 0  # Black Death losses suffered so far; next loss = plague_first * plague_growth ** level
    reserve: int = 0  # armies returned, won or gifted; added to the next reinforcement
    pacts_kept: int = 0
    pacts_broken: int = 0
    rank: int | None = None  # 1 = winner, set on elimination or at the end


@dataclass
class Pact:
    id: int
    a: int  # the player who made the accepted offer
    b: int  # the player who accepted it
    terms: dict[str, Any]  # see CONTRACTS.md, "Pact terms"
    signed_round: int
    last_round: int  # still valid during this round
    stakes: dict[int, list[list[int]]] = field(default_factory=dict)  # seat -> [[territory, armies], ...]
    sweeteners: dict[int, list[list[int]]] = field(default_factory=dict)  # same shape
    collected: bool = False  # False: armies are reserved on the board; True: they have left it
    tried: list[int] = field(default_factory=list)  # joint_target: seats that made a real try or eliminated the target
    reachable: list[int] = field(default_factory=list)  # joint_target: seats that could have attacked the target
    status: str = "active"  # active | ended (time ran out, agreed, or two players left) | broken | void (a party was eliminated)
    broken_by: int | None = None
    taken: list[int] = field(default_factory=list)  # shared_border: named lands taken since the signing, they no longer count
    # joint_target: in the turn of the signing only attacks after it count (signed_turn: turn_no then; -1 in older saves)
    signed_turn: int = -1
    fail_since: float = 1.0  # chance that every attack on the target since the signing fails, in that turn
    took_since: bool = False  # a land of the target taken since the signing, in that turn


@dataclass
class Turn:
    """What happened in the running turn. Replaced by a new one when the next turn starts."""

    seat: int
    armies_due: int = 0
    best_chance: float = 0.0  # best chance this player could have had this turn (plague.py)
    fail_chance: float = 1.0  # chance that every attack so far fails, for the risk really taken
    captured: bool = False  # took at least one new territory
    best_by_target: dict[int, float] = field(default_factory=dict)  # same, only against one player
    fail_by_target: dict[int, float] = field(default_factory=dict)
    captured_from: list[int] = field(default_factory=list)
    messages: int = 0
    public_messages: int = 0
    open: list[dict[str, Any]] = field(default_factory=list)  # unanswered messages and offers, see talk.py
    offers_made: dict[int, int] = field(default_factory=dict)  # other seat -> number of offers in this talk
    fallback: bool = False


@dataclass
class GameState:
    settings: Settings
    world: WorldMap
    players: list[Player]  # index = seat
    order: list[int]  # seats in turn order, fixed for the whole game
    owner: list[int | None]  # index = territory
    armies: list[int]  # index = territory
    turn: Turn
    phase: Phase = Phase.PLACEMENT
    round: int = 1
    turn_no: int = 0  # counts every turn of the game, starting at 0
    pacts: list[Pact] = field(default_factory=list)  # all, also finished ones, in the order of signing; numbers: pacts._new_id
    next_talk_id: int = 0
    winner: int | None = None

    # helpers used everywhere
    def alive(self) -> list[int]:
        return [p.seat for p in self.players if p.alive]

    def owned(self, seat: int) -> list[int]:
        return [t for t, o in enumerate(self.owner) if o == seat]

    def total_armies(self, seat: int) -> int:
        """Armies on the board."""
        return sum(self.armies[t] for t in self.owned(seat))

    def active_pacts(self, seat: int | None = None) -> list[Pact]:
        return [p for p in self.pacts if p.status == "active" and (seat is None or seat in (p.a, p.b))]

    def reserved(self, tid: int) -> int:
        """Armies on `tid` promised in a pact signed this turn: they defend, but cannot attack or move."""
        seat = self.owner[tid]
        return sum(
            n
            for p in self.active_pacts(seat)
            if not p.collected
            for part in (p.stakes, p.sweeteners)
            for t, n in part.get(seat, ())
            if t == tid
        )

    def free_armies(self, tid: int) -> int:
        """Armies on `tid` that may attack or move: one always stays behind, and reserved ones stay too."""
        return max(0, self.armies[tid] - max(1, self.reserved(tid) + 1))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["world"] = self.world.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GameState:
        def seats(m: dict) -> dict[int, Any]:
            return {int(k): v for k, v in m.items()}

        turn = dict(d["turn"])
        for k in ("best_by_target", "fail_by_target", "offers_made"):
            turn[k] = seats(turn[k])
        pacts = []
        for p in d["pacts"]:
            p = dict(p)
            p["stakes"], p["sweeteners"] = seats(p["stakes"]), seats(p["sweeteners"])
            pacts.append(Pact(**p))
        rest = {k: d[k] for k in ("order", "owner", "armies", "round", "turn_no", "next_talk_id", "winner")}
        return cls(
            settings=Settings.from_dict(d["settings"]),
            world=WorldMap.from_dict(d["world"]),
            players=[Player(**p) for p in d["players"]],
            turn=Turn(**turn),
            phase=Phase(d["phase"]),
            pacts=pacts,
            **rest,
        )


# emit(type, data, visible_to): visible_to None = everybody, else the list of seats that may see it
Emit = Callable[[str, dict[str, Any], list[int] | None], None]
