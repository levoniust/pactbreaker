"""Player views: what each seat may know, and nothing else. Built from allowed parts, never filtered after copying."""

from __future__ import annotations

import copy
from typing import Any

from .model import GameState, Pact, Phase, Player, RuleError

__all__ = ["view", "facts", "spectator", "events_for", "own_events"]


def _copy_event(e: dict[str, Any]) -> dict[str, Any]:
    """A copy a caller cannot use to rewrite history: the event dict, its visible_to
    list and (the only nested payload) its data. Cheaper than deepcopying whole events."""
    copied = dict(e)
    if isinstance(copied.get("visible_to"), list):
        copied["visible_to"] = list(copied["visible_to"])
    if isinstance(copied.get("data"), dict):
        copied["data"] = copy.deepcopy(copied["data"])
    return copied


def events_for(events: list[dict[str, Any]], seat: int | None) -> list[dict[str, Any]]:
    """Events this seat may see: `visible_to` None = everybody, else the listed seats. seat None = spectator.

    A non-int seat (bool included, since True == 1) is an outsider: public events only."""
    out = []
    outsider = seat is not None and (isinstance(seat, bool) or not isinstance(seat, int))
    for e in events:
        who = e.get("visible_to")
        if who is None or (not outsider and (seat is None or seat in who)):
            out.append(_copy_event(e))
    return out


def own_events(events: list[dict[str, Any]], seat: int) -> list[dict[str, Any]]:
    """Events this seat may see, numbered 1, 2, 3, ... for this seat alone. The real numbers would have gaps, and the
    size of a gap tells whether two others signed something in secret."""
    return [{**e, "no": number} if "no" in e else e for number, e in enumerate(events_for(events, seat), 1)]


def _pact_shown(p: Pact, seat: int | None) -> bool:
    """A pact is shown to its two parties, to spectators, and public pacts to everyone."""
    if seat is None or seat in (p.a, p.b):
        return True
    return not p.terms.get("secret", False)


def _pact_dict(p: Pact, seat: int | None) -> dict[str, Any]:
    """One pact as far as `seat` may see it. Stakes and sweeteners only for the parties and spectators."""
    d: dict[str, Any] = {
        "id": p.id,
        "a": p.a,
        "b": p.b,
        "terms": copy.deepcopy(p.terms),
        "signed_round": p.signed_round,
        "last_round": p.last_round,
        "status": p.status,
        "broken_by": p.broken_by,
    }
    if seat is None or seat in (p.a, p.b):
        d["stakes"] = copy.deepcopy(p.stakes)
        d["sweeteners"] = copy.deepcopy(p.sweeteners)
    return d


def _player_dict(p: Player, state: GameState, seat: int | None) -> dict[str, Any]:
    """One player. Idle count and next plague loss are public; the reserve only for the player and spectators."""
    s = state.settings
    d: dict[str, Any] = {
        "seat": p.seat,
        "name": p.name,
        "alive": p.alive,
        "rank": p.rank,
        "idle_streak": p.idle_streak,
        "plague_level": p.plague_level,
        "next_loss": s.plague_first * s.plague_growth ** p.plague_level if s.black_death else None,
        "pacts_kept": p.pacts_kept,
        "pacts_broken": p.pacts_broken,
    }
    if seat is None or seat == p.seat:
        d["reserve"] = p.reserve
    return d


def _territory_dicts(state: GameState, seat: int | None) -> list[dict[str, Any]]:
    """The board is public (no fog of war). Reserved armies only for their owner and spectators."""
    out = []
    for t in range(len(state.world.territories)):
        d: dict[str, Any] = {"id": t, "owner": state.owner[t], "armies": state.armies[t]}
        if seat is None or state.owner[t] == seat:
            d["reserved"] = state.reserved(t)
        out.append(d)
    return out


def _turn_dict(state: GameState, seat: int | None) -> dict[str, Any]:
    """Whose turn it is and the phase are public; the rest of the running turn only for that player and spectators."""
    t = state.turn
    d: dict[str, Any] = {"seat": t.seat, "phase": state.phase, "round": state.round, "turn_no": state.turn_no}
    if seat is None or seat == t.seat:
        d["armies_due"] = t.armies_due
        d["messages"] = t.messages
        d["public_messages"] = t.public_messages
        d["open"] = [copy.deepcopy(e) for e in t.open if seat is None or seat == t.seat or seat in (e["from"], e["to"])]
    elif any(seat in (e["from"], e["to"]) for e in t.open):
        d["open"] = [copy.deepcopy(e) for e in t.open if seat in (e["from"], e["to"])]
    return d


def _build(game: Any, seat: int | None) -> dict[str, Any]:
    """Everything `seat` may know (None = spectator): the public game plus the private parts allowed to this seat."""
    state = game.state
    return {
        "seat": seat,
        "settings": state.settings.to_dict(),
        "world": state.world.to_dict(),
        "order": list(state.order),
        "phase": state.phase,
        "round": state.round,
        "turn_no": state.turn_no,
        "winner": state.winner,
        "players": [_player_dict(p, state, seat) for p in state.players],
        "territories": _territory_dicts(state, seat),
        "turn": _turn_dict(state, seat),
        "pacts": [_pact_dict(p, seat) for p in state.pacts if _pact_shown(p, seat)],
        "events": events_for(game.events, None) if seat is None else own_events(game.events, seat),
        "dice": {"fingerprint": game.dice.fingerprint()},
    }


def _check_seat(game: Any, seat: Any) -> None:
    """Without this, -1 would be the last player: their private numbers for whoever asks."""
    if not isinstance(seat, int) or isinstance(seat, bool) or not 0 <= seat < len(game.state.players):
        raise RuleError("unknown_seat", f"there is no seat {seat!r}")


def view(game: Any, seat: int) -> dict[str, Any]:
    """Everything this seat may know, nothing else; JSON-ready.

    Bool and non-int seats raise ValueError (True == 1 and 1.0 == 1 would alias a
    real seat); any int, including one out of range, is the outsider view."""
    if isinstance(seat, bool) or not isinstance(seat, int):
        raise ValueError(f"seat must be an int, got {seat!r}")
    return _build(game, seat)


def spectator(game: Any) -> dict[str, Any]:
    """Everything except the dice key."""
    return _build(game, None)


def facts(game: Any, seat: int) -> dict[str, Any]:
    """The fact block from PLAN.md section 4, built only from what this seat may see."""
    _check_seat(game, seat)
    state = game.state
    player = state.players[seat]
    settings = state.settings
    active = state.turn.seat == seat
    return {
        "seat": seat,
        "armies_due": state.turn.armies_due if active else 0,
        "regions": _near_complete(state, seat),
        "threats": _threats(state, seat),
        "attacks": _marked(state, seat, _attacks(game, seat)),
        "pacts": _own_pacts(state, seat),
        "reserve": player.reserve,
        "idle_streak": player.idle_streak,
        "next_loss": settings.plague_first * settings.plague_growth ** player.plague_level
        if settings.black_death
        else None,
        "final_plague_round": settings.final_plague_round,
        "real_try": {
            "share": settings.effort_share,
            "best_chance": state.turn.best_chance if active else None,
            "needed": settings.effort_share * state.turn.best_chance if active else None,
        },
    }


def _near_complete(state: GameState, seat: int) -> list[dict[str, Any]]:
    """Regions this seat holds at least one territory of, with what is still missing."""
    out = []
    for r in state.world.regions:
        members = state.world.region_members(r.id)
        owned = sum(1 for t in members if state.owner[t] == seat)
        if owned == 0:
            continue
        out.append({"region": r.id, "owned": owned, "size": len(members), "missing": len(members) - owned})
    return out


def _threats(state: GameState, seat: int) -> list[dict[str, Any]]:
    """Biggest threats: owned territories next to a stronger foreign one, worst gap first."""
    out = []
    for t in state.owned(seat):
        for e in state.world.neighbours(t):
            owner = state.owner[e]
            if owner is None or owner == seat:
                continue  # empty land and own land are no threat
            gap = state.armies[e] - state.armies[t]
            if gap > 0:
                out.append({"territory": t, "enemy": e, "enemy_seat": owner, "gap": gap,
                            "enemy_armies": state.armies[e], "own_armies": state.armies[t]})
    out.sort(key=lambda d: (-d["gap"], d["territory"], d["enemy"]))
    return out


def _attacks(game: Any, seat: int) -> list[dict[str, Any]]:
    """Possible attacks with their odds; from the engine when it offers them, computed from the board otherwise."""
    attacks = getattr(game, "attacks", None)
    if callable(attacks):
        return attacks(seat)
    state = game.state
    out = []
    for t in state.owned(seat):
        free = state.free_armies(t)
        if free <= 0:
            continue
        for e in state.world.neighbours(t):
            owner = state.owner[e]
            if owner is None or owner == seat:
                continue
            out.append({"from": t, "to": e, "free": free, "defenders": state.armies[e], "owner": owner})
    return out


def _marked(state: GameState, seat: int, attacks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attacks on a ceasefire partner say so: a betrayal is a decision, not an oversight."""
    partners = {p.b if p.a == seat else p.a for p in state.active_pacts(seat) if p.terms.get("kind") == "ceasefire"}
    return [{**a, "under_your_ceasefire": True} if a.get("owner") in partners else a for a in attacks]


def _own_pacts(state: GameState, seat: int) -> list[dict[str, Any]]:
    """This seat's active pacts: partner, kind, deadline and what it itself put up."""
    out = []
    for p in state.active_pacts(seat):
        out.append({
            "pact_id": p.id,
            "partner": p.b if p.a == seat else p.a,
            "kind": p.terms.get("kind"),
            "secret": p.terms.get("secret", False),
            "last_round": p.last_round,
            "stakes": copy.deepcopy(p.stakes.get(seat, [])),
            "sweeteners": copy.deepcopy(p.sweeteners.get(seat, [])),
        })
    return out