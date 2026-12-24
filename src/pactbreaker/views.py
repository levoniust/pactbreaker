"""Player views: what each seat may know, and nothing else. Built from allowed parts, never filtered after copying."""

from __future__ import annotations

import copy
from typing import Any

from . import pacts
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

    A non-int seat (bool included, since True == 1) is an outsider: public events only.

    Only under fog of war does the engine mark an army-number event with `clear_to` (the seats allowed to see its
    numbers). Everybody else gets the numbers as null, and no single rolls of a fight they cannot see. With fog off no event carries `clear_to`, so nothing is redacted. `clear_to` is
    engine-internal and never exposed."""
    out = []
    outsider = seat is not None and (isinstance(seat, bool) or not isinstance(seat, int))
    for e in events:
        who = e.get("visible_to")
        if who is None or (not outsider and (seat is None or seat in who)):
            copied = _copy_event(e)
            clear_to = copied.pop("clear_to", None)
            if clear_to is not None and seat is not None:
                copied = _covered(copied, clear_to, -1 if outsider else seat)
                if copied is None:
                    continue
            out.append(copied)
    return out


def own_events(events: list[dict[str, Any]], seat: int) -> list[dict[str, Any]]:
    """Events this seat may see, numbered 1, 2, 3, ... for this seat alone. The real numbers would have gaps, and the
    size of a gap tells whether two others signed something in secret."""
    return [{**e, "no": number} if "no" in e else e for number, e in enumerate(events_for(events, seat), 1)]


# -- fog of war: who may know an army count, and what an event hands over when they may not --


def _partners(state: GameState, seat: int) -> set[int]:
    """Seats with an active ceasefire or shared-border pact with `seat`: their lands are visible."""
    out: set[int] = set()
    for p in state.pacts:
        if p.status == "active" and p.terms.get("kind") in ("ceasefire", "shared_border"):
            if p.a == seat:
                out.add(p.b)
            elif p.b == seat:
                out.add(p.a)
    return out


def _visible_for(state: GameState, seat: int) -> set[int]:
    """Territory ids whose army count `seat` may see: its own, its neighbours' (borders and sea routes), and its
    ceasefire / shared-border partners'."""
    n = len(state.world.territories)
    seen = {t for t in range(n) if state.owner[t] == seat}
    for t in list(seen):
        seen.update(state.world.neighbours(t))
    for partner in _partners(state, seat):
        seen.update(t for t in range(n) if state.owner[t] == partner)
    return seen


def fog_clear_to(state: GameState, territories) -> list[int]:
    """Seats that may know the army count of every one of `territories`; the engine marks its events with it."""
    terr = set(territories)
    return [p.seat for p in state.players if not p.alive or terr <= _visible_for(state, p.seat)]


_FIGHT_NUMBERS = ("armies", "defenders", "lost", "killed", "chance", "turn_chance", "needed", "armies_due", "best_chance", "loss")


def _covered(event: dict[str, Any], clear_to: list, seat: int) -> dict[str, Any] | None:
    """The event as `seat` may know it, None when even its existence tells a number: every roll of a fight elsewhere
    says that armies fell. `clear_to` is one list of seats, or one list for each land the event names."""
    kind, d = event.get("type"), event["data"]
    whole = not (clear_to and isinstance(clear_to[0], list)) and kind not in ("placed", "game_started", "armies_left",
                                                                             "black_death", "final_plague")
    if whole:
        if kind == "roll":
            if seat not in clear_to:
                return None
            for key in ("position", "roll_no", "first", "count"):
                d.pop(key, None)
        elif seat not in clear_to:
            for key in _FIGHT_NUMBERS:
                if key in d:
                    d[key] = None
        return event
    seen = [seat in seats for seats in clear_to]
    if kind == "game_started":
        d["armies"] = [n if ok else None for n, ok in zip(d["armies"], seen)]
    elif kind == "placed":
        d["placements"] = [p if ok else {**p, "armies": None} for p, ok in zip(d["placements"], seen)]
    else:
        d["territories"] = [pair for pair, ok in zip(d["territories"], seen) if ok]  # where armies fell is news as well
        if not all(seen):
            if "loss" in d:
                d["loss"] = None
            if "losses" in d:
                d["losses"] = {who: n if str(who) == str(seat) else None for who, n in d["losses"].items()}
    return event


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
    if p.taken:  # named lands that changed hands since the signing: everybody saw that
        d["taken"] = list(p.taken)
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


def _territory_dicts(state: GameState, seat: int | None, visible: set[int] | None = None) -> list[dict[str, Any]]:
    """Ownership is public; with fog of war `visible` (None = no fog) holds the territory ids whose army count this
    seat may know, everywhere else the count is null. Reserved armies only for their owner and spectators."""
    out = []
    for t in range(len(state.world.territories)):
        armies = state.armies[t] if visible is None or t in visible else None
        d: dict[str, Any] = {"id": t, "owner": state.owner[t], "armies": armies}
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
    # Only a spectator (minds open) and a player who is out see every number. An outsider is a host who watches a game
    # with people, and may well be one of them: no number at all.
    fogged = bool(getattr(state.settings, "fog", False)) and seat is not None and not (
        0 <= seat < len(state.players) and not state.players[seat].alive)
    visible = _visible_for(state, seat) if fogged else None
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
        "territories": _territory_dicts(state, seat, visible),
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
    facts: dict[str, Any] = {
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
    # Only when yield is on and this is the active seat: with pact_yield 0
    # facts stays byte-for-byte what it was before this setting existed.
    per = getattr(settings, "pact_yield", 0)
    if active and type(per) is int and 1 <= per <= 3:
        facts["ceasefire_yield"] = pacts.ceasefire_yield(state, seat)
    return facts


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