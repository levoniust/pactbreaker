"""Pacts: terms, sources, signing, breaks, collection and settlement."""

from __future__ import annotations

import copy
from typing import Any

from . import plague
from .model import Pact, Phase, RuleError

_KINDS = ("ceasefire", "shared_border", "joint_target", "end_pact")
_KIND_FIELDS = {
    "ceasefire": (),
    "shared_border": ("max_armies", "borders"),
    "joint_target": ("target",),
    "end_pact": ("pact_id",),
}
_ALL_KIND_FIELDS = ("max_armies", "borders", "target", "pact_id")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _emit(emit: Any, type_: str, data: dict[str, Any], visible_to: list[int] | None) -> None:
    if emit is not None:
        emit(type_, data, visible_to)


def _player(state: Any, seat: Any) -> Any:
    if not _is_int(seat):
        raise RuleError("invalid_seat", f"seat must be an int, got {seat!r}")
    for player in getattr(state, "players", []):
        if getattr(player, "seat", None) == seat:
            return player
    raise RuleError("invalid_seat", f"no player with seat {seat}")


def _require_alive(state: Any, seat: Any) -> Any:
    player = _player(state, seat)
    if not getattr(player, "alive", False):
        raise RuleError("player_not_alive", f"seat {seat} is not alive")
    return player


def _settings(state: Any) -> Any:
    return getattr(state, "settings", None)


def _amounts(raw: Any, name: str) -> dict[int, int]:
    """Normalise a stakes/sweeteners mapping to int keys and non-negative int values."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuleError("invalid_terms", f"{name} must be a dict")
    out: dict[int, int] = {}
    for key, value in raw.items():
        if _is_int(key):
            seat = key
        elif isinstance(key, str) and key.isascii() and key.isdigit() and len(key) < 10:
            seat = int(key)
        else:
            raise RuleError("invalid_terms", f"{name} key {key!r} is not a seat")
        if seat in out:
            raise RuleError("invalid_terms", f"{name} has duplicate seat {seat}")
        if not _is_int(value) or value < 0:
            raise RuleError("invalid_terms", f"{name} for seat {seat} must be a non-negative int")
        out[seat] = value
    return out


def _check_amounts_for_pair(amounts: dict[int, int], a: int, b: int, name: str) -> dict[int, int]:
    extra = set(amounts) - {a, b}
    if extra:
        raise RuleError("invalid_terms", f"{name} mentions seats outside the pact: {sorted(extra)}")
    return {a: amounts.get(a, 0), b: amounts.get(b, 0)}


def _visibility_for(terms: dict[str, Any], a: int, b: int) -> list[int] | None:
    return [a, b] if terms.get("secret") else None


def _visibility_of_pact(pact: Pact) -> list[int] | None:
    return [pact.a, pact.b] if pact.terms.get("secret") else None


def _other(pact: Pact, seat: int) -> int:
    return pact.b if seat == pact.a else pact.a


def ceasefire_yield(state, seat: int) -> int:
    """Armies `seat` gets at reinforcement for active public ceasefires.

    One `pact_yield` per distinct partner, only for a ceasefire that is
    still active, was signed in an earlier round and is still in force
    (round <= last_round), whose partner is alive, and only while more
    than two players live (pacts end in the last two). Secret ceasefires
    give nothing: a reinforcement size is public, so paying for a secret
    pact would reveal it. Anything that is not an int in 1..3 pays 0.
    """
    settings = _settings(state)
    if settings is None or not _is_int(seat):
        return 0
    per = getattr(settings, "pact_yield", 0)
    if not _is_int(per) or not 1 <= per <= 3:
        return 0
    if getattr(settings, "pacts", True) is False:
        return 0
    try:
        me = _player(state, seat)
    except RuleError:
        return 0
    if not getattr(me, "alive", False):
        return 0
    alive = [p for p in getattr(state, "players", []) if getattr(p, "alive", False)]
    if len(alive) <= 2:
        return 0
    round_now = getattr(state, "round", None)
    if not _is_int(round_now):
        return 0
    partners: set[int] = set()
    for pact in getattr(state, "pacts", []) or []:
        if getattr(pact, "status", None) != "active":
            continue
        terms = getattr(pact, "terms", None)
        if not isinstance(terms, dict) or terms.get("kind") != "ceasefire" or terms.get("secret"):
            continue
        if seat not in (pact.a, pact.b):
            continue
        partner = _other(pact, seat)
        if partner in partners or not _is_int(partner) or partner == seat:
            continue
        if not _is_int(getattr(pact, "signed_round", None)) or pact.signed_round >= round_now:
            continue
        if not _is_int(getattr(pact, "last_round", None)) or pact.last_round < round_now:
            continue
        try:
            if not _player(state, partner).alive:
                continue
        except RuleError:
            continue
        partners.add(partner)
    return per * len(partners)


def _stake_total(pact: Pact, seat: int) -> int:
    return sum(n for _t, n in pact.stakes.get(seat, ()))


def _take(state: Any, seat: int, allocations: Any) -> list[list[int]]:
    """Remove armies from the board for `seat`; only actual armies are taken.

    Returns merged [territory, taken] entries in first-appearance order.
    Territories no longer owned by `seat` give nothing. One army always stays, also when
    fighting left fewer than were promised: a pact never empties a territory.
    """
    taken: list[list[int]] = []
    index: dict[int, int] = {}
    for entry in allocations or ():
        try:
            tid, amount = entry[0], entry[1]
        except Exception:
            continue
        if not _is_int(tid) or not _is_int(amount) or amount <= 0:
            continue
        if tid < 0 or tid >= len(state.armies) or state.owner[tid] != seat or state.armies[tid] <= 1:
            continue
        n = min(amount, state.armies[tid] - 1)
        state.armies[tid] -= n
        if tid in index:
            taken[index[tid]][1] += n
        else:
            index[tid] = len(taken)
            taken.append([tid, n])
    return taken


def _emit_armies_left(emit: Any, seat: int, stake_taken: list[list[int]], sweet_taken: list[list[int]]) -> None:
    merged: dict[int, int] = {}
    for tid, n in stake_taken + sweet_taken:
        merged[tid] = merged.get(tid, 0) + n
    if merged:
        _emit(emit, "armies_left", {"seat": seat, "territories": [[t, merged[t]] for t in sorted(merged)]}, None)


def check_terms(state, terms, a: int, b: int) -> dict:
    """Validate and return a normalised copy of pact terms, or raise RuleError."""
    if not isinstance(terms, dict):
        raise RuleError("invalid_terms", "terms must be a dict")
    settings = _settings(state)
    if settings is not None and not getattr(settings, "pacts", True):
        raise RuleError("pacts_disabled", "pacts are disabled in this game")
    if a == b:
        raise RuleError("invalid_terms", "a pact needs two different seats")
    _require_alive(state, a)
    _require_alive(state, b)
    kind = terms.get("kind")
    if kind not in _KINDS:
        raise RuleError("invalid_terms", f"unknown pact kind {kind!r}")
    secret = terms.get("secret", False)
    if not isinstance(secret, bool):
        raise RuleError("invalid_terms", "secret must be a bool")
    if secret and settings is not None and not getattr(settings, "secret_pacts", True):
        raise RuleError("secret_pacts_disabled", "secret pacts are disabled in this game")
    known = {"kind", "secret", "rounds", "stakes", "sweeteners", *_ALL_KIND_FIELDS}
    extra = set(terms) - known
    if extra:  # say so instead of ignoring a mistyped field
        raise RuleError("unknown_field", f"a pact has no field {sorted(map(str, extra))[0][:40]!r}")
    # Fields belonging to other kinds are not allowed to carry a value.
    for field in _ALL_KIND_FIELDS:
        if field in _KIND_FIELDS[kind]:
            continue
        if field in terms and terms[field] is not None:
            raise RuleError("invalid_terms", f"{field} does not belong to a {kind} pact")

    if kind == "end_pact":
        pact_id = terms.get("pact_id")
        existing = find(state, pact_id)  # one answer for every wrong number: others' pacts are none of their business
        if existing is None or {existing.a, existing.b} != {a, b} or existing.status != "active":
            raise RuleError("invalid_terms", "pact_id does not name an active pact between these seats")
        if "rounds" in terms and terms["rounds"] is not None:
            raise RuleError("invalid_terms", "end_pact takes no rounds")
        for name in ("stakes", "sweeteners"):
            if name in terms and terms[name] is not None:
                amounts = _amounts(terms[name], name)
                if any(amounts.values()):
                    raise RuleError("invalid_terms", "end_pact takes no armies")
        return {"kind": "end_pact", "pact_id": pact_id, "secret": secret}

    rounds = terms.get("rounds")
    if not _is_int(rounds) or rounds < 1:
        raise RuleError("invalid_terms", "rounds must be an int >= 1")
    stakes = _check_amounts_for_pair(_amounts(terms.get("stakes"), "stakes"), a, b, "stakes")
    sweeteners = _check_amounts_for_pair(_amounts(terms.get("sweeteners"), "sweeteners"), a, b, "sweeteners")
    if settings is not None:
        if not getattr(settings, "stakes", True) and any(stakes.values()):
            raise RuleError("stakes_disabled", "stakes are disabled in this game")
        if not getattr(settings, "sweeteners", True) and any(sweeteners.values()):
            raise RuleError("sweeteners_disabled", "sweeteners are disabled in this game")
        max_stake = getattr(settings, "max_stake", 0) or 0
        if max_stake and any(total > max_stake for total in stakes.values()):
            raise RuleError("invalid_terms", f"stake exceeds max_stake {max_stake}")

    out: dict[str, Any] = {"kind": kind, "rounds": rounds, "secret": secret, "stakes": stakes, "sweeteners": sweeteners}
    if kind == "shared_border":
        max_armies = terms.get("max_armies")
        if not _is_int(max_armies) or max_armies < 1:
            raise RuleError("invalid_terms", "max_armies must be an int >= 1")
        borders = terms.get("borders")
        if not isinstance(borders, (list, tuple)) or not borders:
            raise RuleError("invalid_terms", "borders must be a non-empty list")
        seen: set[int] = set()
        for tid in borders:
            if not _is_int(tid) or tid < 0 or tid >= len(state.owner) or tid in seen:
                raise RuleError("invalid_terms", f"invalid border territory {tid!r}")
            seen.add(tid)
            owner = state.owner[tid]
            if owner not in (a, b):
                raise RuleError("invalid_terms", f"border territory {tid} is not owned by a party")
            other = b if owner == a else a
            neighbours = state.world.neighbours(tid)
            if not any(0 <= n < len(state.owner) and state.owner[n] == other for n in neighbours):
                raise RuleError("invalid_terms", f"border territory {tid} is not adjacent to the other party")
        out["max_armies"] = max_armies
        out["borders"] = list(borders)
    elif kind == "joint_target":
        target = terms.get("target")
        if not _is_int(target) or target in (a, b):
            raise RuleError("invalid_terms", "joint_target target must be a third seat")
        _require_alive(state, target)
        out["target"] = target
    return out


def check_sources(state, seat, terms, sources, partner=None) -> tuple[list, list]:
    """Split `sources` for `seat` into (stake, sweetener), filling stake first.

    Checks ownership, the total against the terms, and that every source
    territory keeps at least one army besides everything already reserved.
    """
    _require_alive(state, seat)
    if not isinstance(terms, dict):
        raise RuleError("invalid_terms", "terms must be a dict")
    stakes = _amounts(terms.get("stakes"), "stakes")
    sweeteners = _amounts(terms.get("sweeteners"), "sweeteners")
    stake_due = stakes.get(seat, 0)
    sweet_due = sweeteners.get(seat, 0)
    if not isinstance(sources, (list, tuple)):
        raise RuleError("invalid_sources", "sources must be a list")
    merged: list[list[int]] = []
    index: dict[int, int] = {}
    for entry in sources:
        if not isinstance(entry, dict) or "territory" not in entry or "armies" not in entry:
            raise RuleError("invalid_sources", "each source needs territory and armies")
        if set(entry) - {"territory", "armies"}:
            raise RuleError("unknown_field", "a source has only territory and armies")
        tid, amount = entry["territory"], entry["armies"]
        if not _is_int(tid) or tid < 0 or tid >= len(state.owner):
            raise RuleError("invalid_sources", f"invalid territory {tid!r}")
        if not _is_int(amount) or amount <= 0:
            raise RuleError("invalid_sources", "source armies must be a positive int")
        if state.owner[tid] != seat:
            raise RuleError("invalid_sources", f"territory {tid} is not owned by seat {seat}")
        if tid in index:
            merged[index[tid]][1] += amount
        else:
            index[tid] = len(merged)
            merged.append([tid, amount])
    if sum(n for _t, n in merged) != stake_due + sweet_due:
        raise RuleError(
            "invalid_sources",
            f"sources hold only your own armies: your stake {stake_due} plus your sweetener {sweet_due} is "
            f"{stake_due + sweet_due}, but the sources add up to {sum(n for _t, n in merged)}",
        )
    reserved_fn = getattr(state, "reserved", None)
    for tid, amount in merged:
        already = reserved_fn(tid) if callable(reserved_fn) else 0
        already -= _freed(state, seat, partner, terms, tid)
        if state.armies[tid] - already - amount < 1:
            raise RuleError("invalid_sources", f"territory {tid} would keep fewer than 1 army besides reservations")
    stake_out: list[list[int]] = []
    sweet_out: list[list[int]] = []
    remaining_stake, remaining_sweet = stake_due, sweet_due
    for tid, amount in merged:
        if remaining_stake:
            take = min(amount, remaining_stake)
            stake_out.append([tid, take])
            remaining_stake -= take
            amount -= take
        if amount and remaining_sweet:
            take = min(amount, remaining_sweet)
            sweet_out.append([tid, take])
            remaining_sweet -= take
    return stake_out, sweet_out


def _freed(state: Any, seat: int, partner: int | None, terms: dict, tid: int) -> int:
    """Armies on `tid` that come free when a pact with `terms` replaces the one of its kind: the deposit put up in this
    turn. A gift does not come free, it is still paid."""
    if partner is None or not hasattr(state, "active_pacts"):
        return 0
    return sum(n for p in state.active_pacts(seat)
               if not p.collected and partner in (p.a, p.b) and p.terms.get("kind") == terms.get("kind")
               for t, n in p.stakes.get(seat, ()) if t == tid)


def _conflicts(state: Any, new_pact: Pact) -> dict[int, list[int]]:
    """Per party, ids of existing active pacts contradicting the new one."""
    result: dict[int, list[int]] = {new_pact.a: [], new_pact.b: []}
    for existing in state.active_pacts() if hasattr(state, "active_pacts") else state.pacts:
        if existing.status != "active" or existing.id == new_pact.id:
            continue
        for party in (new_pact.a, new_pact.b):
            if new_pact.terms.get("kind") == "joint_target" and existing.terms.get("kind") == "ceasefire":
                if party in (existing.a, existing.b) and new_pact.terms.get("target") in (existing.a, existing.b):
                    result[party].append(existing.id)
            elif new_pact.terms.get("kind") == "ceasefire" and existing.terms.get("kind") == "joint_target":
                if party in (existing.a, existing.b) and existing.terms.get("target") in (new_pact.a, new_pact.b):
                    result[party].append(existing.id)
    return result


def _pay_gifts(state: Any, pact: Pact, emit: Any) -> None:
    """A gift is the price of signing: it is paid even when the pact ends without a break before it was collected."""
    if pact.collected:
        return
    for party in (pact.a, pact.b):
        taken = _take(state, party, pact.sweeteners.get(party, ()))
        pact.sweeteners[party] = taken
        _player(state, _other(pact, party)).reserve += sum(n for _t, n in taken)
        _emit_armies_left(emit, party, [], taken)


def _replace(state: Any, old: Pact, new_terms: dict, emit: Any) -> None:
    """One active pact of each kind per pair: the old one ends, neither kept nor broken, when a new one is signed."""
    _pay_gifts(state, old, emit)
    # everybody sees the end of a public pact: do not tell them that a secret one follows
    hidden = new_terms.get("secret", False) and not old.terms.get("secret", False)
    _end_pact_plain(state, old, "agreed" if hidden else "replaced", [], emit)


def find(state: Any, pact_id: Any) -> Pact | None:
    """The pact with this number, or None."""
    return next((p for p in state.pacts if p.id == pact_id), None) if _is_int(pact_id) else None


def _new_id(state: Any, a: int, b: int, secret: bool) -> int:
    """Public pacts count 0, 2, 4, ...; secret ones have odd numbers, counted for each pair on its own.
    With one count for all, the number of the next pact would tell how many secret ones others have signed."""
    taken = {p.id for p in state.pacts}  # games saved by an older version have other numbers
    if not secret:
        number = 2 * sum(not p.terms.get("secret", False) for p in state.pacts)
        while number in taken:
            number += 2
        return number
    low, high = sorted((a, b))
    pair = high * (high - 1) // 2 + low
    pairs = len(state.players) * (len(state.players) - 1) // 2
    earlier = sum(p.terms.get("secret", False) and {p.a, p.b} == {a, b} for p in state.pacts)
    number = 2 * (pair + pairs * earlier) + 1
    while number in taken:
        number += 2 * pairs
    return number


def sign(state, a, b, terms, sources_a, sources_b, emit) -> Pact:
    """Create a pact after checking everything; nothing changes on RuleError."""
    normalised = check_terms(state, terms, a, b)
    if normalised["kind"] == "end_pact":
        check_sources(state, a, normalised, sources_a, b)
        check_sources(state, b, normalised, sources_b, a)
        end_early(state, normalised["pact_id"], emit)
        return find(state, normalised["pact_id"])
    stake_a, sweet_a = check_sources(state, a, normalised, sources_a, b)
    stake_b, sweet_b = check_sources(state, b, normalised, sources_b, a)
    for old in list(state.active_pacts()):
        if {old.a, old.b} == {a, b} and old.terms.get("kind") == normalised["kind"]:
            _replace(state, old, normalised, emit)
    pact = Pact(
        id=_new_id(state, a, b, normalised["secret"]),
        a=a,
        b=b,
        terms=normalised,
        signed_round=state.round,
        last_round=state.round + normalised["rounds"],
        stakes={a: stake_a, b: stake_b},
        sweeteners={a: sweet_a, b: sweet_b},
        collected=False,
        signed_turn=state.turn_no,
    )
    state.pacts.append(pact)
    # start_turn has run already: whoever can still attack in this turn has the target within reach now
    active, target = state.turn.seat, normalised.get("target")
    if normalised["kind"] == "joint_target" and active in (a, b) and state.phase in (Phase.REINFORCE, Phase.ATTACK):
        due = state.turn.armies_due if state.phase == Phase.REINFORCE else 0
        if plague.in_reach(state, active, target, due):
            pact.reachable.append(active)
    _emit(
        emit,
        "pact_signed",
        {"pact_id": pact.id, "a": a, "b": b, "terms": copy.deepcopy(normalised)},
        _visibility_for(normalised, a, b),
    )
    for party in (a, b):
        conflicting = _conflicts(state, pact)[party]
        if conflicting:
            _emit(emit, "pact_conflict", {"pact_ids": sorted(set(conflicting) | {pact.id})}, [party])
    return pact


def _break_pact(state: Any, pact: Pact, breaker: int, why: str, emit: Any) -> bool:
    if pact.status != "active" or breaker not in (pact.a, pact.b):
        return False
    victim = _other(pact, breaker)
    if pact.collected:
        victim_player = _player(state, victim)
        victim_player.reserve += _stake_total(pact, breaker) + _stake_total(pact, victim)
    else:
        stake_taken = _take(state, breaker, pact.stakes.get(breaker, ()))
        sweet_taken = _take(state, breaker, pact.sweeteners.get(breaker, ()))
        _player(state, victim).reserve += sum(n for _t, n in stake_taken) + sum(n for _t, n in sweet_taken)
        pact.stakes[breaker], pact.sweeteners[breaker] = stake_taken, sweet_taken  # what was there, not what was promised
        _emit_armies_left(emit, breaker, stake_taken, sweet_taken)  # still partners: in the fog the victim sees it too
    pact.status = "broken"
    pact.broken_by = breaker
    _player(state, breaker).pacts_broken += 1
    _emit(
        emit,
        "pact_broken",
        {"pact_id": pact.id, "by": breaker, "victim": victim, "terms": copy.deepcopy(pact.terms), "why": why},
        None,
    )
    return True


def on_attack(state, attacker, defender, emit) -> None:
    """Break ceasefires between the two, before the first roll."""
    if attacker == defender:
        return
    for pact in list(state.pacts):
        if pact.status == "active" and pact.terms.get("kind") == "ceasefire":
            if {pact.a, pact.b} == {attacker, defender}:
                _break_pact(state, pact, attacker, "attack", emit)


def _collect(state: Any, pact: Pact, emit: Any) -> None:
    for party in (pact.a, pact.b):
        stake_taken = _take(state, party, pact.stakes.get(party, ()))
        sweet_taken = _take(state, party, pact.sweeteners.get(party, ()))
        partner = _other(pact, party)
        _player(state, partner).reserve += sum(n for _t, n in sweet_taken)
        pact.stakes[party] = stake_taken
        pact.sweeteners[party] = sweet_taken
        _emit_armies_left(emit, party, stake_taken, sweet_taken)
    pact.collected = True


def _return_stakes(state: Any, pact: Pact) -> None:
    """Collected stakes go back to their owners; uncollected are only lifted."""
    if pact.collected:
        for party in (pact.a, pact.b):
            _player(state, party).reserve += _stake_total(pact, party)


def _end_pact_plain(state: Any, pact: Pact, reason: str, kept: list[int], emit: Any) -> None:
    """End with stakes returned and no kept/broken credit unless caller adds it."""
    pact.status = "ended"
    _return_stakes(state, pact)
    _emit(
        emit,
        "pact_ended",
        {"pact_id": pact.id, "reason": reason, "kept": list(kept)},
        _visibility_of_pact(pact),
    )


def _settle_joint_target(state: Any, pact: Pact, emit: Any, *, allow_breaks: bool, reason: str) -> None:
    tried = {s for s in pact.tried if s in (pact.a, pact.b)}
    reachable = {s for s in pact.reachable if s in (pact.a, pact.b)}
    kept = [s for s in (pact.a, pact.b) if s in tried]
    breakers = [s for s in (pact.a, pact.b) if allow_breaks and s in reachable and s not in tried]
    for seat in kept:
        _player(state, seat).pacts_kept += 1
    for seat in breakers:
        _player(state, seat).pacts_broken += 1
    if pact.collected:
        for party in (pact.a, pact.b):
            if party in tried or party not in reachable or not allow_breaks:
                _player(state, party).reserve += _stake_total(pact, party)
            elif _other(pact, party) in tried:
                _player(state, _other(pact, party)).reserve += _stake_total(pact, party)
            # else: breaker's stake destroyed (partner did not try)
    elif breakers:
        for breaker in breakers:
            stake_taken = _take(state, breaker, pact.stakes.get(breaker, ()))
            sweet_taken = _take(state, breaker, pact.sweeteners.get(breaker, ()))
            if _other(pact, breaker) in tried:
                _player(state, _other(pact, breaker)).reserve += sum(n for _t, n in stake_taken) + sum(
                    n for _t, n in sweet_taken
                )
            _emit_armies_left(emit, breaker, stake_taken, sweet_taken)
            pact.stakes[breaker] = stake_taken
            pact.sweeteners[breaker] = sweet_taken
    else:
        _pay_gifts(state, pact, emit)
    pact.status = "broken" if breakers else "ended"
    pact.broken_by = breakers[0] if breakers else None
    for breaker in breakers:
        _emit(
            emit,
            "pact_broken",
            {
                "pact_id": pact.id,
                "by": breaker,
                "victim": _other(pact, breaker),
                "terms": copy.deepcopy(pact.terms),
                "why": "joint_target",
            },
            None,
        )
    _emit(
        emit,
        "pact_ended",
        {"pact_id": pact.id, "reason": reason, "kept": kept},
        _visibility_of_pact(pact),
    )


def border_lands(pact) -> list[int]:
    """The named lands of a shared border that still count: a land that changed hands after the signing does not."""
    return [t for t in pact.terms.get("borders", ()) if t not in pact.taken]


def on_captured(state, territory) -> None:
    """A land has a new owner: it counts no longer for the shared borders that name it."""
    for pact in state.pacts:
        if (pact.status == "active" and pact.terms.get("kind") == "shared_border"
                and territory in pact.terms.get("borders", ()) and territory not in pact.taken):
            pact.taken.append(territory)


def on_turn_end(state, seat, emit) -> None:
    """Check shared_border pacts of `seat`, then collect reserved armies."""
    violations: list[Pact] = []
    for pact in list(state.pacts):
        if pact.status != "active" or pact.terms.get("kind") != "shared_border" or seat not in (pact.a, pact.b):
            continue
        max_armies = pact.terms.get("max_armies", 0)
        if any(state.owner[tid] == seat and state.armies[tid] > max_armies for tid in border_lands(pact)):
            violations.append(pact)
    for pact in violations:
        _break_pact(state, pact, seat, "shared_border", emit)
    for pact in list(state.pacts):
        if pact.status == "active" and not pact.collected:
            _collect(state, pact, emit)


def on_round_end(state, emit) -> None:
    """Settle pacts whose last_round has been reached."""
    for pact in list(state.pacts):
        if pact.status != "active" or state.round < pact.last_round:
            continue
        if pact.terms.get("kind") == "joint_target":
            _settle_joint_target(state, pact, emit, allow_breaks=True, reason="time")
        else:
            for party in (pact.a, pact.b):
                _player(state, party).pacts_kept += 1
            _end_pact_plain(state, pact, "time", [pact.a, pact.b], emit)


def on_eliminated(state, seat, emit) -> None:
    """Void pacts of the eliminated party; settle joint targets against them."""
    for pact in list(state.pacts):
        if pact.status != "active" or seat not in (pact.a, pact.b):
            continue
        pact.status = "void"
        if pact.collected:
            _player(state, _other(pact, seat)).reserve += _stake_total(pact, _other(pact, seat))
        _emit(
            emit,
            "pact_ended",
            {"pact_id": pact.id, "reason": "eliminated", "kept": []},
            _visibility_of_pact(pact),
        )
    for pact in list(state.pacts):
        if (
            pact.status == "active"
            and pact.terms.get("kind") == "joint_target"
            and pact.terms.get("target") == seat
            and seat not in (pact.a, pact.b)
        ):
            _settle_joint_target(state, pact, emit, allow_breaks=False, reason="eliminated")


def on_last_two(state, emit) -> None:
    """End every active pact, returning stakes, with no kept credit."""
    for pact in list(state.pacts):
        if pact.status == "active":
            _pay_gifts(state, pact, emit)
            _end_pact_plain(state, pact, "last_two", [], emit)


def end_early(state, pact_id, emit) -> None:
    """End one active pact by agreement, returning its stakes."""
    pact = find(state, pact_id)
    if pact is None:
        raise RuleError("pact_not_found", f"unknown pact_id {pact_id!r}")
    if pact.status != "active":
        raise RuleError("pact_not_active", f"pact {pact_id} is not active")
    _pay_gifts(state, pact, emit)
    _end_pact_plain(state, pact, "agreed", [], emit)
