"""Review tests: the same-moment cases and dead-state handling in engine.py / victory.py.

These play real games through the real engine and check the documented behavior.
No mistake was found in the two files, so these are verification tests, not xfail.
"""

import pytest

from pactbreaker.dice import ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, Region, Settings, Territory, WorldMap

NAMES = ["Ann", "Bob", "Cleo", "Dan"]


def line_world(n):
    territories = tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(n))
    edges = tuple((i, i + 1) for i in range(n - 1))
    return WorldMap("line", territories, (Region(0, "R", 1),), edges)


def game(owners, armies, *, world=None, final_plague_round=0, win_mode="last_standing",
         plague_first=2, idle_turns=2, plague_growth=1, black_death=True, names=NAMES[:2],
         order=None):
    world = world or line_world(len(owners))
    players = len(set(o for o in owners if o is not None))
    names = tuple(names[:players])
    settings = Settings(
        players=players,
        start_pool=0,
        min_reinforcement=0,
        territory_divisor=0,
        late_bonus=0,
        duel_handicap=0,
        escalation_start=0,
        black_death=black_death,
        idle_turns=idle_turns,
        plague_first=plague_first,
        plague_growth=plague_growth,
        final_plague_round=final_plague_round,
        win_mode=win_mode,
    )
    g = Game.new(settings, world, ScriptedDice(rolls=[6, 6, 6, 1, 1] * 32, picks=[0] * 64),
                 list(names), list(order or range(players)), list(owners))
    for tid, count in enumerate(armies):
        g.state.armies[tid] = count
    return g



def end_here(g):
    """Place nothing and end the active turn."""
    to_attack(g)
    g.act(g.state.turn.seat, {"type": "end_turn"})


def to_attack(g):
    """Skip the (empty) reinforce step: get the active turn into its ATTACK phase."""
    if g.state.phase == Phase.REINFORCE:
        g.act(g.state.turn.seat, {"type": "place", "placements": []})


def types(g):
    return [e["type"] for e in g.events]


def test_last_land_lost_to_plague_while_pact_runs_out():
    """Ann's last territory is emptied by the Black Death in the same round her
    pact would run out: the pact is void (eliminated), not ended by time."""
    g = game([0, 1], [2, 2])
    terms = {"kind": "ceasefire", "rounds": 1, "secret": False,
             "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 0, "1": 0}}
    to_attack(g)
    g.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": [{"territory": 0, "armies": 1}]})
    g.act(1, {"type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    g.act(0, {"type": "end_turn"})      # Ann idle 1; the pact is collected at the end of this turn
    end_here(g)                          # Bob idle 1
    end_here(g)                          # Ann idle 2: the Black Death takes her land

    assert g.state.players[0].alive is False
    assert g.state.players[0].rank == 2
    assert g.state.players[1].alive
    assert g.state.players[1].rank == 1
    assert g.state.pacts[0].status == "void"
    reasons = [e["data"]["reason"] for e in g.events if e["type"] == "pact_ended"]
    assert reasons == ["eliminated"]   # not "time"
    # the game ended right there: no round_ended after the game_over
    assert g.events[-1]["type"] == "game_over"

    eliminated = [e for e in g.events if e["type"] == "eliminated"]
    assert eliminated and eliminated[0]["data"]["seat"] == 0
    assert eliminated[0]["data"]["by"] is None
    assert eliminated[0]["data"]["rank"] == 2
    # Ann's stake was destroyed; Bob's (none) and no gifts moved.
    assert g.state.players[1].reserve == 0


def test_two_players_die_together_in_the_final_plague():
    """Both players lose every army at the same moment: the best one survives."""
    g = game([0, 1], [2, 2], final_plague_round=1, idle_turns=99, black_death=False)
    end_here(g)
    end_here(g)

    finals = [e for e in g.events if e["type"] == "final_plague"]
    assert finals and finals[0]["data"]["losses"] == {0: 2, 1: 2}
    assert g.state.phase == Phase.OVER
    # Equal standing: the lower seat survives with rank 1.
    assert g.state.winner == 0
    assert g.state.players[0].alive
    assert g.state.players[0].rank == 1
    assert g.state.players[1].alive is False
    assert g.state.players[1].rank == 2
    game_over = [e for e in g.events if e["type"] == "game_over"][0]["data"]
    assert game_over["ranking"] == [0, 1]


def test_joint_target_target_dies_in_the_round_the_pact_ends():
    """The target falls in the signing turn: the pact is settled by the void path,
    the attacker keeps the try, nobody breaks it."""
    world = line_world(6)
    owners = [0, 0, 2, None, 1, 3]
    names = NAMES[:4]
    g = game(owners, [4, 8, 1, 0, 4, 4], world=world, names=names,
             final_plague_round=0, idle_turns=99)
    terms = {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
             "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 0, "1": 0}}
    to_attack(g)
    g.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": [{"territory": 0, "armies": 1}]})
    g.act(1, {"type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    g.act(0, {"type": "attack", "from": 1, "to": 2})

    assert not g.state.players[2].alive
    assert g.state.pacts[0].status == "ended"          # not "broken": nobody breaks it here
    assert g.state.pacts[0].broken_by is None
    assert [e for e in g.events if e["type"] == "pact_broken"] == []
    ended = [e for e in g.events if e["type"] == "pact_ended"]
    assert ended and ended[0]["data"]["reason"] == "eliminated"
    assert ended[0]["data"]["kept"] == [0]             # the attacker tried and was credited
    assert g.state.players[0].pacts_kept == 1
    assert g.state.players[1].pacts_kept == 0


def test_last_player_of_a_round_eliminated_ends_the_game():
    """The player whose turn ends the round is emptied by the Black Death:
    the game ends, no round_ended is emitted."""
    g = game([0, 1], [2, 2], idle_turns=2)
    end_here(g)   # Ann idle 1
    end_here(g)   # Bob idle 1
    end_here(g)   # Ann idle 2: the Black Death takes her land

    assert g.state.phase == Phase.OVER
    assert g.state.winner == 1
    assert g.state.players[0].alive is False
    assert g.state.players[0].rank == 2
    assert g.state.players[1].rank == 1
    # no round_ended after the elimination: the game ended, not the round
    types_after = [e["type"] for e in g.events][g.events.index(
        next(e for e in g.events if e["type"] == "eliminated")):]
    assert "round_ended" not in types_after
    with pytest.raises(Exception) as err:
        g.act(1, {"type": "end_turn"})
    assert "game_over" in str(err.value)
