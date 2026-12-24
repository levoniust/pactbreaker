"""Black Death, Final Plague and the real-try rule."""

from __future__ import annotations

from .model import RuleError
from .odds import capture_chance


def _player(state, seat):
    if isinstance(seat, int) and not isinstance(seat, bool) and 0 <= seat < len(state.players):
        return state.players[seat]
    return None


def _nonneg_int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _capture(state, attackers: int, defenders: int, max_loss: int | None = None) -> float:
    return capture_chance(
        attackers,
        defenders,
        max_loss=max_loss,
        attack_dice=getattr(state.settings, "attack_dice", 3),
        defend_dice=getattr(state.settings, "defend_dice", 2),
    )


def _is_final_round(state) -> bool:
    first = getattr(state.settings, "final_plague_round", 0) or 0
    return first > 0 and state.round >= first


def _final_loss(state) -> int:
    first = getattr(state.settings, "final_plague_round", 0) or 0
    if first <= 0:
        return 0
    base = getattr(state.settings, "plague_first", 0) or 0
    if base <= 0:
        return 0
    growth = getattr(state.settings, "plague_growth", 1)
    try:
        return int(base * (growth ** (state.round - first)))
    except OverflowError:  # a growth like 1.5 over very many rounds: more than anyone can have
        return 10**9


def _owned_armies(state, seat) -> dict[int, int]:
    return {t: state.armies[t] for t in state.owned(seat) if t < len(state.armies) and state.armies[t] > 0}


def _apply_losses(state, lost: dict[int, int]) -> tuple[int, list[int]]:
    total = 0
    emptied: list[int] = []
    for tid in sorted(lost):
        n = lost[tid]
        if n <= 0 or tid < 0 or tid >= len(state.armies):
            continue
        total += n
        state.armies[tid] = max(0, state.armies[tid] - n)
        if state.armies[tid] == 0:
            state.owner[tid] = None
            emptied.append(tid)
    return total, emptied


def best_chance(state, seat, armies_due: int, target: int | None = None) -> float:
    """Best capture chance this turn, fought to the end, from one border territory."""
    if _player(state, seat) is None:
        return 0.0
    due = _nonneg_int(armies_due)
    best = 0.0
    for tid in state.owned(seat):
        if tid < 0 or tid >= len(state.armies) or tid >= len(state.world.territories):
            continue
        for neighbour in state.world.neighbours(tid):
            if neighbour < 0 or neighbour >= len(state.owner):
                continue
            owner = state.owner[neighbour]
            if owner == seat or (target is not None and owner != target):
                continue  # with a target, empty land does not count either
            if owner is None:
                defenders = 0
            else:
                defenders = _nonneg_int(state.armies[neighbour]) if neighbour < len(state.armies) else 0
            chance = max(0.0, min(1.0, _capture(state, state.free_armies(tid) + due, defenders)))
            if chance > best:
                best = chance
    return best


def in_reach(state, seat: int, target: int, due: int) -> bool:
    """Whether the seat has a land beside the target with an army that is free, or will be with `due` new ones."""
    return any(
        state.owner[neighbour] == target
        for tid in state.owned(seat) if state.free_armies(tid) + due > 0
        for neighbour in state.world.neighbours(tid)
    )


def start_turn(state, seat) -> None:
    """Fill best_chance, best_by_target and pacts' reachable for the new turn."""
    state.turn.seat = seat
    due = _nonneg_int(state.turn.armies_due)
    state.turn.best_chance = best_chance(state, seat, due)
    state.turn.best_by_target = {}
    for other in state.players:
        if other.seat != seat and other.alive:
            state.turn.best_by_target[other.seat] = best_chance(state, seat, due, target=other.seat)
    state.turn.fail_chance = 1.0
    state.turn.captured = False
    state.turn.captured_from = []
    state.turn.fail_by_target = {}
    record_reach(state, seat, due)


def record_reach(state, seat: int, due: int = 0) -> None:
    """Remember in the joint-target pacts of this seat that it can attack their target now."""
    for pact in state.pacts:
        if pact.status != "active" or seat not in (pact.a, pact.b):
            continue
        if not isinstance(pact.terms, dict) or pact.terms.get("kind") != "joint_target":
            continue
        target = pact.terms.get("target")
        if not isinstance(target, int) or isinstance(target, bool) or target == seat:
            continue
        if _player(state, target) is None or not _player(state, target).alive:
            continue
        if in_reach(state, seat, target, due) and seat not in pact.reachable:
            pact.reachable.append(seat)


def before_attack(state, seat: int, defender: int | None) -> None:
    """A target that came within reach only during this turn gets its best chance now, before the first attack on it.

    The start of the turn knew no chance against it, so without this no attack on it could count as a real try.
    """
    record_reach(state, seat)
    if defender is not None and state.turn.best_by_target.get(defender, 0.0) <= 0:
        state.turn.best_by_target[defender] = best_chance(state, seat, 0, target=defender)


def record_attack(state, defender: int | None, free_before: int, defenders: int, lost: int, captured: bool) -> float:
    """Record one attack's risk and return its chance."""
    try:
        lost_int = int(lost)
    except (TypeError, ValueError):
        lost_int = 0
    if captured:
        chance = 1.0
    elif _nonneg_int(defenders) <= 0:
        chance = 1.0
    elif lost_int <= 0:
        chance = 0.0
    else:
        chance = _capture(state, _nonneg_int(free_before), _nonneg_int(defenders), max_loss=lost_int)
        chance = max(0.0, min(1.0, chance))
    state.turn.fail_chance *= 1.0 - chance
    if isinstance(defender, int) and not isinstance(defender, bool):
        state.turn.fail_by_target[defender] = state.turn.fail_by_target.get(defender, 1.0) * (1.0 - chance)
        _since_signing(state, state.turn.seat, defender, chance, captured)
    if captured:
        state.turn.captured = True
        if isinstance(defender, int) and not isinstance(defender, bool) and defender not in state.turn.captured_from:
            state.turn.captured_from.append(defender)
    return chance


def _since_signing(state, seat: int, defender: int | None, chance: float, captured: bool) -> None:
    """Attacks on the target of a joint-target pact that was signed earlier in this turn."""
    for pact in state.pacts:
        if (pact.status == "active" and pact.signed_turn == state.turn_no and seat in (pact.a, pact.b)
                and pact.terms.get("kind") == "joint_target" and pact.terms.get("target") == defender):
            pact.fail_since *= 1.0 - chance
            pact.took_since = pact.took_since or captured


def tried_target(state, pact) -> bool:
    """A real try of the active seat against the pact's target; in the turn of the signing only what came after it."""
    target = pact.terms.get("target")
    if pact.signed_turn != state.turn_no:
        return real_try(state, target=target)
    need = getattr(state.settings, "effort_share", 0.5) * state.turn.best_by_target.get(target, 0.0)
    return pact.took_since or (need > 0 and 1.0 - pact.fail_since >= need)


def turn_chance(state) -> float:
    """Chance that at least one attack this turn succeeds."""
    return max(0.0, min(1.0, 1.0 - state.turn.fail_chance))


def needed(state) -> float:
    """Effort needed: effort_share of the best chance."""
    return getattr(state.settings, "effort_share", 0.5) * state.turn.best_chance


def real_try(state, target: int | None = None) -> bool:
    """Whether the player captured or took at least the needed risk."""
    if target is not None:
        if isinstance(target, int) and not isinstance(target, bool) and target in state.turn.captured_from:
            return True
        need = getattr(state.settings, "effort_share", 0.5) * state.turn.best_by_target.get(target, 0.0)
        if need <= 0:
            return False
        return 1.0 - state.turn.fail_by_target.get(target, 1.0) >= need
    if state.turn.captured:
        return True
    need = needed(state)
    if need <= 0:
        return False
    return turn_chance(state) >= need


def next_loss(state, seat) -> int:
    """Black Death loss that would be taken next, from the player's level."""
    if not getattr(state.settings, "black_death", True):
        return 0
    player = _player(state, seat)
    if player is None:
        return 0
    base = getattr(state.settings, "plague_first", 0) or 0
    if base <= 0:
        return 0
    growth = getattr(state.settings, "plague_growth", 1)
    try:
        return int(base * (growth ** max(0, player.plague_level)))
    except OverflowError:  # a growth like 1.5 over very many rounds: more than anyone can have
        return 10**9


def end_turn(state, seat, dice, emit) -> None:
    """Mark joint-target tries, count idleness and take any Black Death loss."""
    player = _player(state, seat)
    if player is None:
        return
    idle = not real_try(state)
    streak = player.idle_streak + 1 if idle else 0
    final_round = _is_final_round(state)
    loss_amount = 0
    if idle and not final_round and getattr(state.settings, "black_death", True):
        if streak >= getattr(state.settings, "idle_turns", 2):
            loss_amount = next_loss(state, seat)
    if loss_amount > 0 and dice is None and _owned_armies(state, seat):
        raise RuleError("no_dice", "Black Death needs a dice object")
    for pact in state.pacts:
        if pact.status != "active" or seat not in (pact.a, pact.b):
            continue
        if not isinstance(pact.terms, dict) or pact.terms.get("kind") != "joint_target":
            continue
        target = pact.terms.get("target")
        if isinstance(target, int) and not isinstance(target, bool) and tried_target(state, pact):
            if seat not in pact.tried:
                pact.tried.append(seat)
    player.idle_streak = streak
    if loss_amount <= 0:
        return
    lost = take_armies(_owned_armies(state, seat), loss_amount, dice)
    total, emptied = _apply_losses(state, lost)
    if total > 0:
        player.plague_level += 1
        emit(
            "black_death",
            {
                "seat": seat,
                "loss": total,
                "territories": [[t, lost[t]] for t in sorted(lost) if lost[t] > 0],
                "emptied": emptied,
            },
            None,
        )


def final_plague(state, dice, emit) -> None:
    """Take the Final Plague loss from every living player at once."""
    if not _is_final_round(state):
        return
    alive = state.alive()
    if not alive:
        return
    base = _final_loss(state)
    losses: dict[int, int] = {}
    own_plague: set[int] = set()  # only a player's own Black Death raises their level
    for seat in alive:
        player = _player(state, seat)
        would_be = 0
        if (
            player is not None
            and getattr(state.settings, "black_death", True)
            and player.idle_streak >= getattr(state.settings, "idle_turns", 2)
        ):
            would_be = next_loss(state, seat)
        losses[seat] = max(base, would_be)
        if would_be > 0:
            own_plague.add(seat)
    if dice is None and any(losses[seat] > 0 and _owned_armies(state, seat) for seat in alive):
        raise RuleError("no_dice", "Final Plague needs a dice object")
    all_territories: list[list[int]] = []
    all_emptied: list[int] = []
    for seat in alive:
        lost = take_armies(_owned_armies(state, seat), losses[seat], dice) if losses[seat] > 0 else {}
        total, emptied = _apply_losses(state, lost)
        losses[seat] = total  # what was really lost, not what was due
        if total > 0:
            player = _player(state, seat)
            if player is not None and seat in own_plague:
                player.plague_level += 1
            all_territories.extend([t, lost[t]] for t in sorted(lost) if lost[t] > 0)
        all_emptied.extend(emptied)
    all_territories.sort()
    all_emptied.sort()
    emit(
        "final_plague",
        {"round": state.round, "losses": losses, "territories": all_territories, "emptied": all_emptied},
        None,
    )


def take_armies(armies: dict[int, int], count: int, dice) -> dict[int, int]:
    """Pick `count` armies to lose, taking last armies only when all are at 1."""
    if not armies or count is None:
        return {}
    try:
        wanted = int(count)
    except (TypeError, ValueError):
        return {}
    if wanted <= 0:
        return {}
    remaining: dict[int, int] = {}
    for tid, n in armies.items():
        try:
            value = int(n)
        except (TypeError, ValueError):
            continue
        if value > 0:
            remaining[tid] = value
    total = sum(remaining.values())
    if total <= 0:
        return {}
    lost: dict[int, int] = {}
    for _ in range(min(wanted, total)):
        above = sorted(t for t, n in remaining.items() if n > 1)
        pool = above if above else sorted(t for t, n in remaining.items() if n == 1)
        if not pool:
            break
        picked = pool[dice.below(len(pool))]
        remaining[picked] -= 1
        lost[picked] = lost.get(picked, 0) + 1
    return {t: lost[t] for t in sorted(lost) if lost[t] > 0}
