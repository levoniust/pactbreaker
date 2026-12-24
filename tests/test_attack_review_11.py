"""Attack round 11: a tie at the round limit with the Final Plague off was played on for ever."""

from __future__ import annotations

import pytest

from pactbreaker import victory
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, Settings
from pactbreaker.worldgen import generate


@pytest.mark.parametrize("players,limit", [(2, 1), (3, 5), (6, 12)])
def test_a_peaceful_table_ends_after_the_extra_rounds(players, limit):
    settings = Settings(players=players, territories=6 * players, regions=players, messages_per_turn=0,
                        public_messages_per_turn=0, pacts=False, win_mode="round_limit", round_limit=limit,
                        escalation_start=0, black_death=False, final_plague_round=0)
    game = Game.new(settings, generate(settings, None), SecretDice.fresh(), [f"P{i}" for i in range(players)])
    bots = {seat: BOTS["pacifist"]() for seat in range(players)}
    for _ in range(20_000):
        if game.state.phase == Phase.OVER:
            break
        seat = game.state.turn.seat
        game.act(seat, bots[seat].act(game, seat))
    assert game.state.phase == Phase.OVER, f"still running in round {game.state.round}"
    assert limit <= game.state.round <= limit + victory.EXTRA_ROUNDS + 1
    alive = game.state.alive()
    best = max(victory.score(game.state, seat) for seat in alive)
    tied = [seat for seat in alive if victory.score(game.state, seat) == best]
    armies = max(game.state.total_armies(seat) for seat in tied)
    tied = [seat for seat in tied if game.state.total_armies(seat) == armies]
    assert game.state.winner == max(tied, key=game.state.order.index)
    assert [e["data"]["reason"] for e in game.events if e["type"] == "game_over"] == ["round_limit"]
