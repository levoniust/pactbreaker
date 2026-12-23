"""Mistakes found by the second reader of the pact rules, played through the real Game."""

import pytest

from pactbreaker.dice import ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, Region, Settings, Territory, WorldMap
from pactbreaker.odds import capture_chance
from pactbreaker.plague import best_chance, real_try

NAMES = ["Ann", "Bob", "Cleo", "Dan"]


def chain_world(n):
    territories = tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(n))
    edges = tuple((i, i + 1) for i in range(n - 1))
    return WorldMap("line", territories, (Region(0, "R", 1),), edges)


def branched_world():
    # Ann owns t0, t1; Cleo owns t2; empty land t3; Bob owns t4; Dan owns t5.
    territories = tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(6))
    edges = ((0, 1), (1, 2), (1, 3), (2, 4), (2, 5))
    return WorldMap("line", territories, (Region(0, "R", 1),), edges)


def make_game(owners, armies, world=None):
    world = world or chain_world(len(owners))
    settings = Settings(players=4, final_plague_round=0, escalation_start=0, start_pool=0, black_death=False)
    g = Game.new(
        settings,
        world,
        ScriptedDice(rolls=[6, 6, 6, 1, 1] * 24, picks=[0, 0] * 8),
        NAMES,
        (0, 1, 2, 3),
        owners,
    )
    for tid, count in enumerate(armies):
        g.state.armies[tid] = count
    return g


# ---------------------------------------------------------------------------
# Mistake 1: best_chance(state, seat, due, target=X) counts empty land as 100 %
# ---------------------------------------------------------------------------

def test_best_chance_with_target_ignores_empty_land():
    # Ann owns t0, t1; t1 borders empty land (t3) and Cleo's t2. Ann is weak.
    g = make_game(
        owners=[0, 0, 2, None, 1, 3],
        armies=[4, 4, 20, 0, 8, 8],
        world=branched_world(),
    )
    g.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})

    due = g.state.turn.armies_due
    # The true chance of attacking Cleo's t2 from t1.
    expected = capture_chance(
        g.state.free_armies(1) + due, g.state.armies[2], attack_dice=3, defend_dice=2
    )

    assert 0.0 < expected < 1.0, "expected a weak chance against the real target"
    # The target-specific chance must be the true chance against Cleo, not an
    # inflation from adjacent empty land.
    assert best_chance(g.state, 0, due, target=2) == pytest.approx(expected, abs=1e-9)


def test_best_chance_with_target_excludes_other_seats():
    g = make_game(
        owners=[0, 0, 2, None, 1, 3],
        armies=[4, 4, 20, 0, 8, 8],
        world=branched_world(),
    )
    g.act(0, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})

    due = g.state.turn.armies_due
    # Bob (seat 1) is not adjacent to Ann: the correct chance is 0 %.
    assert best_chance(g.state, 0, due, target=1) == pytest.approx(0.0)
    assert g.state.turn.best_by_target[1] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Mistake 2: an uncollected sweetener is never paid when the pact ends early
# ---------------------------------------------------------------------------

def test_uncollected_sweetener_paid_on_agreed_early_end():
    g = make_game(
        owners=[0, 0, 1, 2, 3, 3],
        armies=[4, 6, 4, 4, 4, 4],
    )
    terms = {
        "kind": "ceasefire",
        "rounds": 3,
        "secret": False,
        "stakes": {"0": 2, "1": 0},
        "sweeteners": {"0": 3, "1": 0},
    }
    g.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    g.act(0, {"type": "offer", "to": 1, "terms": terms,
              "sources": [{"territory": 1, "armies": 5}]})
    offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id, "answer": "accept", "sources": []})
    assert g.state.pacts[0].status == "active"

    # Both sides agree to end the pact in the SAME turn it was signed.
    g.act(0, {"type": "offer", "to": 1, "terms": {"kind": "end_pact", "pact_id": 0}, "sources": []})
    end_offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": end_offer_id, "answer": "accept", "sources": []})

    assert g.state.pacts[0].status == "ended"
    # The agreed sweetener (3 armies, already promised) must reach Bob.
    assert g.state.players[1].reserve == 3


# ---------------------------------------------------------------------------
# Regression checks: the behaviour the rules actually require (must pass)
# ---------------------------------------------------------------------------

def test_stake_is_reserved_then_collected():
    g = make_game(
        owners=[0, 0, 1, 2, 3, 3],
        armies=[4, 6, 4, 4, 4, 4],
    )
    terms = {
        "kind": "ceasefire",
        "rounds": 3,
        "secret": False,
        "stakes": {"0": 2, "1": 0},
        "sweeteners": {"0": 0, "1": 0},
    }
    g.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    g.act(0, {"type": "offer", "to": 1, "terms": terms,
              "sources": [{"territory": 1, "armies": 2}]})
    offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id, "answer": "accept", "sources": []})

    # Reserved, not moved yet.
    assert g.state.reserved(1) == 2
    assert g.state.armies[1] == 6

    g.act(0, {"type": "end_attacks"})
    g.act(0, {"type": "end_turn"})

    assert g.state.pacts[0].collected is True
    assert g.state.armies[1] == 4


def test_same_kind_pact_is_replaced_and_old_stake_stays():
    g = make_game(
        owners=[0, 0, 1, 2, 3, 3],
        armies=[4, 6, 4, 4, 4, 4],
    )
    terms = {
        "kind": "ceasefire",
        "rounds": 3,
        "secret": False,
        "stakes": {"0": 2, "1": 0},
        "sweeteners": {"0": 1, "1": 0},
    }
    g.act(0, {"type": "offer", "to": 1, "terms": terms,
              "sources": [{"territory": 1, "armies": 3}]})
    offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id, "answer": "accept", "sources": []})
    assert g.state.pacts[0].status == "active"
    old_id = g.state.pacts[0].id

    # Replacing the old pact with a new one of the same kind ends the old one.
    # The new pact draws from territory 0, which is still free of reservations.
    terms2 = {**terms, "rounds": 4}
    g.act(0, {"type": "offer", "to": 1, "terms": terms2,
              "sources": [{"territory": 0, "armies": 3}]})
    offer_id2 = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id2, "answer": "accept", "sources": []})

    old = next(p for p in g.state.pacts if p.id == old_id)
    new = g.state.pacts[1]
    assert old.status == "ended"
    assert new.status == "active"
    assert new.terms.get("rounds") == 4
    # The old sweetener was already promised: it is paid to Bob at once.
    assert g.state.players[1].reserve == 1
    # The old stake is returned to the board (reservation lifted), never destroyed.
    assert g.state.armies[1] >= 1


def test_real_try_requires_effort_against_the_target():
    g = make_game(
        owners=[0, 1, 1, 2, 2, 3],
        armies=[4, 4, 4, 4, 4, 4],
    )
    terms = {
        "kind": "joint_target",
        "rounds": 2,
        "secret": False,
        "target": 2,
        "stakes": {"0": 0, "1": 0},
        "sweeteners": {"0": 0, "1": 0},
    }
    g.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    g.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": []})
    offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id, "answer": "accept", "sources": []})

    # Ann made no attack against Cleo: no real try.
    assert real_try(g.state, target=2) is False


def test_ceasefire_break_pays_victim():
    g = make_game(
        owners=[0, 1, 2, 3, 3, 3],
        armies=[4, 4, 4, 4, 4, 4],
    )
    terms = {
        "kind": "ceasefire",
        "rounds": 3,
        "secret": False,
        "stakes": {"0": 2, "1": 0},
        "sweeteners": {"0": 0, "1": 0},
    }
    g.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 3}]})
    g.act(0, {"type": "offer", "to": 1, "terms": terms,
              "sources": [{"territory": 0, "armies": 2}]})
    offer_id = g.state.turn.open[-1]["id"]
    g.act(1, {"type": "answer", "id": offer_id, "answer": "accept", "sources": []})
    g.act(0, {"type": "end_attacks"})
    g.act(0, {"type": "end_turn"})

    # Bob attacks Ann (turn 3): the ceasefire breaks, Ann's stake goes to Bob.
    g.act(1, {"type": "place", "placements": [{"territory": 1, "armies": 3}]})
    g.act(1, {"type": "attack", "from": 1, "to": 0})

    assert g.state.pacts[0].status == "broken"
    break_events = [e for e in g.events if e["type"] == "pact_broken"]
    assert break_events and break_events[0]["data"]["by"] == 1
    # The breaker's stake goes to the betrayed victim (Ann).
    assert g.state.players[0].reserve == 2


@pytest.mark.parametrize("last_two", [False, True])
def test_gift_is_paid_when_the_target_falls_in_the_signing_turn(last_two):
    """Ann promises Bob 1 army for a joint attack on Cleo and knocks Cleo out at once."""
    owners = [0, 0, 2, 1, 1, 1 if last_two else 3]
    names = NAMES[: 3 if last_two else 4]
    g = Game.new(Settings(territories=6, regions=1, players=len(names), start_pool=0), chain_world(6),
                 ScriptedDice(rolls=[6, 6, 6, 1, 1] * 8, picks=[0] * 8), names, tuple(range(len(names))), owners)
    g.state.armies[:] = [4, 8, 1, 4, 4, 4]
    terms = {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
             "stakes": {"0": 1, "1": 0}, "sweeteners": {"0": 1, "1": 0}}
    due = g.state.turn.armies_due
    if due:
        g.act(0, {"type": "place", "placements": [{"territory": 1, "armies": due}]})
    g.act(0, {"type": "offer", "to": 1, "terms": terms, "sources": [{"territory": 0, "armies": 2}]})
    g.act(1, {"type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    g.act(0, {"type": "attack", "from": 1, "to": 2})
    assert not g.state.players[2].alive
    assert g.state.pacts[0].status == "ended"
    assert g.state.players[1].reserve == 1
    assert g.state.armies[0] == 3  # the gift left, the stake stayed
    assert g.state.reserved(0) == 0
