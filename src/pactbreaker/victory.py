"""Winning, ranking and elimination.

Rules follow docs/CONTRACTS.md (PLAN.md wins when the two disagree):

- ``score``: territories owned plus the region bonus of every region held
  completely.
- ``eliminate_if_empty``: a player who owns nothing is out. The rank is the
  number of players still alive after that elimination, plus 1. Pacts are
  voided through ``pacts.on_eliminated`` and, when exactly two players remain,
  all pacts are ended through ``pacts.on_last_two``.
- ``eliminate_many``: the Final Plague empties many players at once. Dead
  players keep their land before the plague as their ordering; if everyone
  dies, the best one (most territories before the hit, then most armies, then
  lowest seat) wins and stays on the board.
- ``check_end``: decides whether the game is over, sets the winner, the phase,
  every rank and the ``game_over`` event. ``round_end`` is only needed for the
  domination and round-limit ways to win; those count only at the end of a
  round, exactly as PLAN.md puts it.
"""

from __future__ import annotations

import importlib
from typing import Any

from pactbreaker.model import GameState, Phase
from pactbreaker.worldmap import owned_regions

#: a tie at the round limit is played on for at most this many rounds
EXTRA_ROUNDS = 10

#: float tolerance for comparing a share against the domination threshold
_SHARE_EPSILON = 1e-9


def _pacts():
    # Imported lazily: pacts.py is built by another part and may not exist yet.
    return importlib.import_module("pactbreaker.pacts")


def _player(state: GameState, seat: int):
    if not isinstance(state, GameState):
        raise ValueError(f"state must be a GameState, got {type(state).__name__}")
    if not isinstance(seat, int) or isinstance(seat, bool) or not 0 <= seat < len(state.players):
        raise ValueError(f"unknown seat {seat!r}")
    return state.players[seat]


def _check_by(state: GameState, by: Any, seat: int) -> None:
    if by is None:
        return
    if not isinstance(by, int) or isinstance(by, bool):
        raise ValueError(f"killer seat {by!r} is not an int or null")
    if not 0 <= by < len(state.players):
        raise ValueError(f"unknown killer seat {by!r}")
    if by == seat:
        raise ValueError(f"seat {seat} cannot have eliminated itself")


def score(state: GameState, seat: int) -> int:
    """Territories owned plus the bonus of every region held completely."""
    _player(state, seat)
    total = len(state.owned(seat))
    regions_by_id = {r.id: r for r in state.world.regions}
    for region_id in owned_regions(state, seat):
        total += regions_by_id[region_id].bonus
    return total


def eliminate_if_empty(state: GameState, seat: int, by: int | None, emit) -> bool:
    """Eliminate ``seat`` if it owns nothing. Returns True when something changed.

    Nothing is emitted and nothing changes unless the player is alive and owns
    no territory. The elimination event carries the rank; pacts are voided via
    ``pacts.on_eliminated`` and, at two living players, ``pacts.on_last_two``
    ends the remaining pacts.
    """
    player = _player(state, seat)
    _check_by(state, by, seat)
    if state.phase == Phase.OVER:
        return False
    if not player.alive:
        return False
    if state.owned(seat):
        return False

    player.alive = False
    remaining = len(state.alive())
    player.rank = remaining + 1
    emit("eliminated", {"seat": seat, "by": by, "rank": player.rank}, None)
    _pacts().on_eliminated(state, seat, emit)
    if len(state.alive()) == 2:
        _pacts().on_last_two(state, emit)
    return True


def eliminate_many(state: GameState, before: dict[int, tuple[int, int]], emit) -> None:
    """Eliminate every alive player whose territories were emptied by the plague.

    ``before`` maps seat -> (territories, armies) held just before the Final
    Plague. Dead players are ranked best-first by those values (most
    territories, then most armies, then lowest seat); survivors keep their
    rank. If all players die, the best one wins: they survive with rank 1 and
    the rest are eliminated below them.
    """
    if not isinstance(before, dict):
        raise ValueError(f"before must be a dict, got {type(before).__name__}")
    for seat, values in before.items():
        _player(state, seat)
        if not isinstance(values, (tuple, list)) or len(values) != 2:
            raise ValueError(f"before[{seat!r}] must be (territories, armies)")
        territories, armies = values
        if not isinstance(territories, int) or isinstance(territories, bool) or territories < 0:
            raise ValueError(f"before[{seat!r}] territories must be a non-negative int")
        if not isinstance(armies, int) or isinstance(armies, bool) or armies < 0:
            raise ValueError(f"before[{seat!r}] armies must be a non-negative int")
        if territories > len(state.world.territories):
            raise ValueError(f"before[{seat!r}] territories {territories} exceeds map size")
    if state.phase == Phase.OVER:
        return

    dead = [seat for seat in before if state.players[seat].alive and not state.owned(seat)]
    if not dead:
        return
    dead.sort(key=lambda seat: (-before[seat][0], -before[seat][1], seat))

    survivors = [seat for seat in state.alive() if seat not in set(dead)]
    if len(survivors) == 0:
        # Everyone died: the best one wins and stays on the board.
        survivor = dead[0]
        state.players[survivor].alive = True
        state.players[survivor].rank = 1
        dead_seats = dead[1:]
        survivors = [survivor]
    else:
        dead_seats = dead

    # First pass: mark who died and rank the dead best-first.
    for i, seat in enumerate(dead_seats):
        player = state.players[seat]
        if not player.alive:
            # already dead (cannot happen for survivors, kept for safety)
            continue
        player.alive = False
        player.rank = len(survivors) + 1 + i

    for seat in dead_seats:
        player = state.players[seat]
        emit("eliminated", {"seat": seat, "by": None, "rank": player.rank}, None)
        _pacts().on_eliminated(state, seat, emit)

    if len(survivors) == 2:
        _pacts().on_last_two(state, emit)


def check_end(state: GameState, emit, round_end: bool) -> bool:
    """Decide whether the game is over. Returns True if it is.

    Exactly one living player always ends the game (whatever the way to win):
    the winner is that player, which is how the Final Plague guarantees an
    end. Otherwise, the domination and round-limit ways to win only decide at
    the end of a round (``round_end``), exactly as PLAN.md puts it. On the win
    the phase is moved to OVER, the winner and every rank are set and the
    ``game_over`` event is emitted once (repeat calls are a no-op).
    """
    if state.phase == Phase.OVER:
        return True
    settings = state.settings
    alive = state.alive()
    winner = None
    reason = None
    if len(alive) == 0:
        # Everyone died (e.g. the raw elimination of the last player); the
        # game is over with no winner.
        winner = None
        reason = "elimination"
    elif len(alive) == 1:
        winner = alive[0]
        reason = "last_standing" if settings.win_mode == "last_standing" else "elimination"
    elif settings.win_mode == "domination" and round_end:
        winner, reason = _domination_winner(state, alive)
    elif settings.win_mode == "round_limit" and round_end and settings.round_limit > 0 and state.round >= settings.round_limit:
        winner, reason = _round_limit_winner(state, alive)

    if winner is None and reason is None:
        return False

    state.phase = Phase.OVER
    state.winner = winner

    # Ranks: winner first, other players by their own standing.
    if winner is not None:
        state.players[winner].rank = 1
    used_ranks: set[int] = {1} if winner is not None else set()
    for player in state.players:
        if player.rank is not None and player.rank != 1:
            used_ranks.add(player.rank)
    # Dead players without a rank (e.g. a degenerate state) take the next free slots.
    dead_unranked = [player.seat for player in state.players if not player.alive and player.rank is None]
    dead_unranked.sort(key=lambda seat: seat)
    for seat in dead_unranked:
        rank = 1 if winner is None else 2
        while rank in used_ranks:
            rank += 1
        used_ranks.add(rank)
        state.players[seat].rank = rank
    alive_non_winner = [seat for seat in alive if seat != winner]
    alive_non_winner.sort(key=lambda seat: (-score(state, seat), -state.total_armies(seat), seat))
    for seat in alive_non_winner:
        if state.players[seat].rank is not None:
            # Already ranked (e.g. the Final Plague survivor).
            continue
        rank = 2
        while rank in used_ranks:
            rank += 1
        used_ranks.add(rank)
        state.players[seat].rank = rank
    ranking = sorted(state.players, key=lambda player: (player.rank if player.rank is not None else len(state.players) + 1, player.seat))

    emit(
        "game_over",
        {"winner": winner, "ranking": [player.seat for player in ranking], "reason": reason},
        None,
    )
    return True


def _domination_winner(state: GameState, alive: list[int]):
    """The alive player with the most land who reaches the domination share.

    Ties break on most armies, then on the lowest seat.
    """
    settings = state.settings
    total = len(state.world.territories)
    candidates = []
    for seat in alive:
        share = len(state.owned(seat)) / total
        if share >= settings.domination_share - _SHARE_EPSILON:
            candidates.append((seat, share))
    if not candidates:
        return None, None
    best_share = max(share for _, share in candidates)
    top = [seat for seat, share in candidates if abs(share - best_share) < _SHARE_EPSILON]
    best_armies = max(state.total_armies(seat) for seat in top)
    top2 = [seat for seat in top if state.total_armies(seat) == best_armies]
    return min(top2), "domination"


def _round_limit_winner(state: GameState, alive: list[int]):
    """Highest score; ties broken by most armies, then by at most EXTRA_ROUNDS more rounds, then by turn order."""
    scores = {seat: score(state, seat) for seat in alive}
    best_score = max(scores.values())
    top = [seat for seat, s in scores.items() if s == best_score]
    if len(top) == 1:
        return top[0], "round_limit"
    armies = {seat: state.total_armies(seat) for seat in top}
    best_armies = max(armies.values())
    top2 = [seat for seat in top if armies[seat] == best_armies]
    if len(top2) == 1:
        return top2[0], "round_limit"
    if state.round < state.settings.round_limit + EXTRA_ROUNDS:
        return None, None  # still tied: the game continues (extra rounds)
    # Still tied after all of them: without this a peaceful table would play for ever. Who comes last in the
    # turn order wins, because moving late is the small disadvantage of the game.
    return max(top2, key=state.order.index), "round_limit"
