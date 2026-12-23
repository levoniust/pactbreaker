"""Scenario tests for Pactbreaker: complete little stories played through the public Game API.

Every number below was worked out by hand from docs/PLAN.md section 2 BEFORE looking at any
result; the calculation sits in the comment above the assertion. Nothing here invents API
beyond docs/CONTRACTS.md.

Readings chosen where the docs leave something open (reported at the end of the work):
- Game.new with an explicit `owner` list deals exactly those territories; no random dealing.
- The PLACEMENT phase runs once before round 1: every player in turn order places
  `start_pool` armies per owned territory (+ `late_bonus` per order position, 0 by default);
  a player with nothing to place is skipped.
- Dice are called once per roll: attack dice first, then defence dice.
- The Black Death picks one territory per lost army with dice.below(len(candidates)),
  candidate 0 = the lowest territory id in the pool; territories with > 1 army go first,
  and only when every territory is at 1 do the last armies go (PLAN: "only when every
  territory is down to a single army does it take those too").
- `end_pact` ends a pact by offer + accept ("both sides agree"); leaving on your own is a break.
- A move ends the turn (CONTRACTS: the one move is the last thing in a turn).
- A player who loses the last land is out at once, and the game can end at that moment.
"""

from __future__ import annotations

import pytest

from pactbreaker.dice import ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, Region, RuleError, Settings, Territory, WorldMap
from pactbreaker.plague import take_armies
from pactbreaker.views import view

ANN, BOB, CLEO, DAN = 0, 1, 2, 3
NAMES = ["Ann", "Bob", "Cleo", "Dan"]


class ScenarioDice(ScriptedDice):
    """ScriptedDice with a fingerprint, so views can show the dice commitment."""

    def fingerprint(self) -> str:
        return "scenario-dice"


def ring_world(n: int, regions: tuple[tuple[int, ...], ...]) -> WorldMap:
    """A ring of n territories (each borders its two ring neighbours) split into regions."""
    region_of: dict[int, int] = {}
    for j, members in enumerate(regions):
        for t in members:
            region_of[t] = j
    territories = tuple(Territory(i, f"T{i}", region_of[i], 0.0, 0.0) for i in range(n))
    region_ids = tuple(
        Region(i, f"R{i}", (len(m) + 1) // 2) for i, m in enumerate(regions)
    )
    edges = tuple(sorted((min(i, (i + 1) % n), max(i, (i + 1) % n)) for i in range(n)))
    return WorldMap(f"ring{n}", territories, region_ids, edges)


WORLD_A = ring_world(8, ((0, 1, 2, 3), (4, 5, 6, 7)))
OWNER_A = [0, 0, 1, 1, 2, 2, 3, 3]  # every region split 2/2: nobody starts with a region bonus

WORLD_B = ring_world(8, ((0, 1, 2), (3, 4, 5, 6, 7)))
OWNER_B = [0, 0, 0, 1, 1, 2, 2, 2]  # R0 (size 3) wholly Ann's: bonus ceil(3/2) = 2

WORLD_C = ring_world(8, ((0, 1, 2, 3), (4, 5, 6, 7)))
OWNER_C = [3, 0, 0, 2, 2, 1, 1, 3]  # Ann t1,t2; Bob t5,t6; Cleo t3,t4; Dan t0,t7


def new_game(world, owner, names=NAMES, settings=None, rolls=(), picks=()):
    """Game.new with a scripted dice, a fixed order (seats act 0, 1, 2, 3) and fixed owners."""
    st = settings or Settings(players=len(names))
    return Game.new(
        st, world, ScenarioDice(rolls, picks), list(names), list(range(len(names))), list(owner)
    )


def game_a(rolls=(), picks=(), **kw):
    return new_game(WORLD_A, OWNER_A, rolls=rolls, picks=picks, **kw)


def game_b(rolls=(), picks=(), **kw):
    return new_game(WORLD_B, OWNER_B, names=["Ann", "Bob", "Cleo"], rolls=rolls, picks=picks, **kw)


def evs(game, type_: str) -> list[dict]:
    """The data of every event of `type_` (event fields live in event['data'])."""
    return [e["data"] for e in game.events if e["type"] == type_]


def last_evs(game, type_: str) -> list[dict]:
    return evs(game, type_)


def place_starting(game) -> None:
    """PLACEMENT before round 1: each player places their due, split over owned territories."""
    guard = 0
    while game.state.phase is Phase.PLACEMENT:
        seat = game.state.turn.seat
        owned = game.state.owned(seat)
        base, rem = divmod(game.state.turn.armies_due, len(owned))
        placements = [
            {"territory": t, "armies": base + (1 if i < rem else 0)} for i, t in enumerate(owned)
        ]
        placements = [p for p in placements if p["armies"] > 0]
        game.act(seat, {"type": "place", "placements": placements})
        guard += 1
        assert guard < 20


def place_all(game, seat, territory):
    """The active player puts their whole reinforcement on one territory."""
    due = game.state.turn.armies_due
    game.act(seat, {"type": "place", "placements": [{"territory": territory, "armies": due}]})


def idle(game, seat):
    """Place the reinforcement on the first owned territory and end the turn without acting."""
    place_all(game, seat, game.state.owned(seat)[0])
    game.act(seat, {"type": "end_turn"})


def idle_until(game, target_round):
    """Play out turns until `target_round` is reached (or the game ends)."""
    while game.state.round < target_round and game.state.phase is not Phase.OVER:
        idle(game, game.state.turn.seat)


def offer(game, seat, to, terms, sources):
    game.act(seat, {"type": "offer", "to": to, "terms": terms, "sources": sources})


def src(t, n):
    """A source entry: n armies from territory t (the sender's own armies only)."""
    return {"territory": t, "armies": n}


def ceasefire(rounds, stakes=None, sweeteners=None, secret=False):
    return {
        "kind": "ceasefire",
        "rounds": rounds,
        "secret": secret,
        "stakes": stakes or {},
        "sweeteners": sweeteners or {},
    }


def joint(rounds, target, stakes=None):
    return {"kind": "joint_target", "rounds": rounds, "target": target, "stakes": stakes or {}}


def sign(game, a, b, terms, sources_a, sources_b):
    """Offer a pact from a to b and accept it; returns the new pact id."""
    offer(game, a, b, terms, sources_a)
    game.act(
        b,
        {"type": "answer", "id": game.state.turn.open[-1]["id"], "answer": "accept", "sources": sources_b},
    )
    return game.state.pacts[-1].id


def test_full_normal_turn():
    """One complete normal turn: place, conquer, move (the move ends the turn). Hand:

    - PLACEMENT: start_pool 1 per owned territory -> Ann has 3 on t0, 3 on t1.
    - Round 1 reinforcement: 2 territories // 3 = 0 -> minimum 3; no complete region -> due 3.
      Ann puts all 3 on t1 (t1 borders Bob's t2) -> t1 = 6, free = 5, attack dice 3.
    - Bob's t2 holds 3, defence dice 2. Roll 1: attack [6,6,6] v defend [1,1]: both pairs
      won -> defence loses 2 -> 1 left. Roll 2: [6,6,6] v [1]: won -> t2 taken.
    - Conquest: default advance = all free armies = 5 -> t2 = 5, t1 = 1.
    - Move: 1 army from t0 to t1 -> t1 = 2, t0 = 2. The move ends the turn: Bob is next.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1])
    place_starting(g)
    assert g.state.phase is not Phase.PLACEMENT
    assert g.state.round == 1
    assert g.state.turn.seat == ANN
    # due = max(3, 2 // 3) + 0 region bonus = 3
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 3
    place_all(g, ANN, 1)
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    assert g.state.owner[2] == ANN
    assert g.state.armies[2] == 5 and g.state.armies[1] == 1
    cap = last_evs(g, "conquered")[-1]
    assert cap["previous_owner"] == BOB
    ended = last_evs(g, "attack_ended")[-1]
    assert ended["captured"] is True and ended["lost"] == 0
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "move", "from": 0, "to": 1, "armies": 1})
    assert g.state.armies[1] == 2 and g.state.armies[0] == 2
    assert g.state.turn.seat == BOB  # the move ended the turn


def test_region_bonus():
    """Ann starts holding all of R0 = {0,1,2} (size 3): bonus = ceil(3/2) = 2.
    Due = max(3, 3 // 3 = 1) + 2 = 5. Bob and Cleo hold 2/3 territories -> 3.
    Round 2 must give Ann the same 5.
    """
    g = game_b()
    place_starting(g)
    # Ann's round 1 reinforcement is due 5; the PLACEMENT turns before it were smaller.
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 5
    idle_until(g, 2)
    assert g.state.turn.seat == ANN
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 5


def test_capture_moves_all_free_by_default():
    """Attack from t1 with 6 armies (free 5, dice 3) v 3 defenders: after the conquest the
    default advance is all free armies = 5, one stays behind. Hand: rolls win every pair,
    defence loses 3, no attacker loss -> t1 = 1, t2 = 5.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1])
    place_starting(g)
    place_all(g, ANN, 1)  # t1 = 3 + 3 = 6
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    assert g.state.armies[2] == 5 and g.state.armies[1] == 1
    assert g.state.total_armies(ANN) == 3 + 1 + 5  # t0 + t1 + t2


def test_stop_when_armies_left_and_defender_wins_ties():
    """Defender wins ties: attack [6,6,6] v defend [6,6] -> both pairs lost by the attacker.
    Ann starts t1 = 6 (free 5). stop_when_armies_left = 2: the engine stops as soon as
    armies[t1] <= 2. Roll 1: lost 2 -> t1 = 4 (keep going). Roll 2: lost 2 -> t1 = 2 -> stop.
    No capture: t2 keeps its 3. attack_ended reports lost 4, captured False.
    """
    g = game_a(rolls=[6] * 12)
    place_starting(g)
    place_all(g, ANN, 1)
    g.act(ANN, {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 2})
    assert g.state.owner[2] == BOB
    assert g.state.armies[1] == 2 and g.state.armies[2] == 3
    ended = last_evs(g, "attack_ended")[-1]
    assert ended["captured"] is False
    assert ended["lost"] == 4


def test_elimination_of_a_player():
    """Cleo wipes out Dan (t6, t7). Hand:

    - Cleo t5 = 3 + 3 due = 6, free 5; attack t5->t6 (3 defenders): taken (lose 2 + 1);
      advance all free = 5 -> t6 = 5, t5 = 1. From t6 (free 4) attack t7 (3 defenders):
      taken again (lose 2 + 1); advance 4 -> t7 = 4, t6 = 1.
    - Dan owns nothing -> out at once. Rank = players still alive after + 1 = 3 + 1 = 4.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1])
    place_starting(g)
    idle(g, ANN)
    idle(g, BOB)
    place_all(g, CLEO, 5)
    g.act(CLEO, {"type": "attack", "from": 5, "to": 6})
    g.act(CLEO, {"type": "attack", "from": 6, "to": 7})
    assert g.state.players[DAN].alive is False
    assert g.state.players[DAN].rank == 4
    elim = last_evs(g, "eliminated")[-1]
    assert elim["seat"] == DAN and elim["by"] == CLEO
    g.act(CLEO, {"type": "end_attacks"})
    g.act(CLEO, {"type": "end_turn"})


def test_empty_land_taken_without_dice():
    """t3 is empty (owner None) between Bob (t2) and Cleo (t4). Bob attacks t2->t3:
    empty land is taken without dice, with at least 1 army moving in (default: all free).
    Bob t2 = 3 + 3 due = 6, free 5 -> t3 gets 5. Taking empty land counts as a new
    territory, so the turn is not idle.
    """
    g = new_game(WORLD_A, [0, 0, 1, None, 2, 2, 3, 3])
    place_starting(g)
    idle(g, ANN)
    place_all(g, BOB, 2)
    g.act(BOB, {"type": "attack", "from": 2, "to": 3})
    assert g.state.owner[3] == BOB
    assert g.state.armies[3] == 5 and g.state.armies[2] == 1
    cap = last_evs(g, "conquered")[-1]
    assert cap["previous_owner"] is None
    g.act(BOB, {"type": "end_attacks"})
    g.act(BOB, {"type": "end_turn"})
    assert last_evs(g, "turn_ended")[-1]["idle"] is False


def test_fallback_places_and_ends_turn():
    """Ann is stuck in REINFORCE: the fallback places her due (3) on the most threatened
    territory. Ann owns t0, t1 (3 each); both have one threatened neighbour gap (0), so
    candidate 0 (lowest id) wins -> t0 = 6. The fallback ends the turn: Bob is active next.
    """
    g = game_a()
    place_starting(g)
    assert g.state.phase is Phase.REINFORCE and g.state.turn.seat == ANN
    before = g.state.total_armies(ANN)
    g.fallback(ANN, "time_limit")
    assert g.state.total_armies(ANN) == before + 3
    assert g.state.turn.seat == BOB
    fb = last_evs(g, "fallback")[-1]
    assert fb["seat"] == ANN

@pytest.mark.parametrize(
    ("idle_rounds", "expected_losses", "expected_total"),
    [
        (2, [2], 17),
        (3, [2, 4], 18),
        (4, [2, 4, 8], 15),
        (5, [2, 4, 8, 16], 4),
    ],
)
def test_black_death_levels(idle_rounds, expected_losses, expected_total):
    """Everyone idles; only Ann's losses are checked. Hand (WORLD_B, 3 players): Ann keeps her
    complete region (3 lands), so she gets max(3, 3 // 3) + 2 = 5 new armies in every round.

    - Placement: 3 lands with 3 armies = 9. Round 1: 9 + 5 = 14, first idle turn, no loss.
    - Round 2: 14 + 5 = 19, second idle turn, loss 2 -> 17.
    - Round 3: 17 + 5 = 22, loss 4 -> 18.
    - Round 4: 18 + 5 = 23, loss 8 -> 15.
    - Round 5: 15 + 5 = 20, loss 16 -> 4: every land still has an army, so none is emptied.
    """
    g = game_b(picks=[0] * 200)
    place_starting(g)
    idle_until(g, idle_rounds + 1)
    ann_bd = evs(g, "black_death")
    ann_losses = [d["loss"] for d in ann_bd if d["seat"] == ANN]
    assert ann_losses == expected_losses
    assert g.state.players[ANN].plague_level == len(expected_losses)
    assert g.state.total_armies(ANN) == expected_total


def test_black_death_stops_and_level_remembered():
    """Ann is hit by BD in round 2 (level 1), then makes a real try in round 3 (captures
    Bob's t2), so round 3 is not idle and the level stays 1. In round 5 the next BD takes
    next_loss(level 1) = 4, not 2. Hand:

    - Ann t0 = 3 + 3 = 6 (r1), 9 (r2) -> BD 2 -> 7. Bob t2 = 6 + 3 = 9 -> BD 2 -> 7.
    - Round 3: Ann t1 = 3 + 3 = 6, free 5; attack t1->t2 (7 defenders): take it (lose
      2+2+2+1); advance 5 -> t2 = 5, t1 = 1. Real try: streak 0, no BD.
    - Round 4: Ann t0 = 7 + 3 = 10, streak 1: no BD. Round 5: t0 = 13, streak 2 -> BD 4.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1], picks=[0] * 200)
    place_starting(g)
    for _ in range(2):  # rounds 1 and 2: everyone idles; round 2 brings BD 2
        for seat in (ANN, BOB, CLEO, DAN):
            idle(g, seat)
    place_all(g, ANN, 1)  # round 3: t1 = 6
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    assert g.state.owner[2] == ANN  # real try: streak reset, level stays 1
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    for seat in (BOB, CLEO, DAN):  # round 3 rest
        idle(g, seat)
    for seat in (ANN, BOB, CLEO, DAN):  # round 4
        idle(g, seat)
    idle(g, ANN)  # round 5: streak 2 -> BD 4
    ann_bd = evs(g, "black_death")
    ann_losses = [d["loss"] for d in ann_bd if d["seat"] == ANN]
    assert ann_losses == [2, 4]
    assert g.state.players[ANN].plague_level == 2
    assert g.state.players[ANN].alive is True


def test_black_death_never_takes_last_armies():
    """take_armies: territories with > 1 army go first; only when every territory is at 1
    do the last armies go. Hand:

    - {0: 3, 1: 1}, count 2, picks [0, 0]: it1 pool [0] (t1 has 1, not > 1) -> t0 = 2;
      it2 pool [0] -> t0 = 1. Lost {0: 2}; t1 untouched (last armies stay).
    - {0: 1, 1: 1}, count 2, picks [0, 0]: it1: no army > 1 -> pool [0, 1] -> t0 = 0;
      it2: pool [1] (t0 is 0, not 1) -> t1 = 0. Lost {0: 1, 1: 1}.
    """
    armies = {0: 3, 1: 1}
    lost = take_armies(armies, 2, ScenarioDice(picks=[0, 0]))
    assert lost == {0: 2}  # t0 goes first; t1's last army stays
    armies2 = {0: 1, 1: 1}
    lost2 = take_armies(armies2, 2, ScenarioDice(picks=[0, 0]))
    assert lost2 == {0: 1, 1: 1}  # all at 1: the last armies go too


def test_black_death_empties_a_territory():
    """Ann idles every round; BD takes t0 down to 1 in round 4, then in round 5 the last
    armies of t0 and t1 both go: t0 and t1 are emptied and Ann is out at once. Hand:

    - r1: t0 = 6. r2: 9 -> BD 2 -> 7. r3: 10 -> BD 4 -> 6. r4: 9 -> BD 8 -> t0 = 1.
    - r5: t0 = 4, t1 = 3, BD 16 -> only 7 exist: t0 loses 4 (4->1... picks 0: t0 4->3->2->1),
      then t1 loses 3 (3->2->1->0), then t0's last army (1->0). Both emptied.
    """
    g = game_a(picks=[0] * 200)
    place_starting(g)
    idle_until(g, 6)  # rounds 1-5; Ann is wiped out in round 5
    assert g.state.owner[0] is None and g.state.owner[1] is None
    assert g.state.players[ANN].alive is False
    ann_bd = [d for d in evs(g, "black_death") if d["seat"] == ANN]
    assert set(ann_bd[-1]["emptied"]) >= {0, 1}


def test_final_plague_numbers():
    """Ring of 6: Ann t0,t1,t2 (due 5: max(3, 3//3=1) + region R0 bonus 2), Bob t3 (due 3).
    Final Plague from round 2: loss = plague_first * plague_growth ** (round - 2) = 2, 4,
    8, 16 in rounds 2..5. Hand (start_pool 2 -> placement 2 per territory):

    - r1: Ann t0 = 4 + 5 = 9; Bob t3 = 4 + 3 = 7. No plague yet (round 1 < 2).
    - r2: t0 = 14, t3 = 10 -> loss 2 each -> t0 = 12, t3 = 8.
    - r3: t0 = 17, t3 = 11 -> loss 4 -> 13, 7.
    - r4: t0 = 18, t3 = 10 -> loss 8 -> 10, 2.
    - r5: t0 = 15 (plus t1 = t2 = 4): the plague due is 16 and 23 exist -> it takes 16
      (t0 loses 14, t1 loses 2); Ann keeps 7 and lives. Bob's t3 = 5 -> all 5 go: he is
      out at once. Ann wins as the last player standing.
    - The plague is not taken twice with the Black Death: in a final round the end-of-turn
      BD does not fire (the final plague covers it).
    """
    st = Settings(players=2, start_pool=2, final_plague_round=2, duel_handicap=0)
    g = new_game(ring_world(6, ((0, 1, 2), (3, 4, 5))), [0, 0, 0, 1, None, None],
                 names=["Ann", "Bob"], settings=st, picks=[0] * 100)
    place_starting(g)
    idle_until(g, 6)
    fp = {e["round"]: e["losses"] for e in evs(g, "final_plague")}
    assert fp[2][ANN] == 2 and fp[3][ANN] == 4 and fp[4][ANN] == 8
    assert fp[5][ANN] == 16  # 23 existed; the plague took 16, Ann keeps 7
    assert g.state.phase is Phase.OVER
    assert g.state.winner == ANN
    assert last_evs(g, "game_over")[-1]["ranking"] == [ANN, BOB]
    assert g.state.total_armies(ANN) == 7  # t0 = 1, t1 = 2, t2 = 4


def test_final_plague_tie():
    """Ann t0,t1 (due 3), Bob t2 (due 3), the rest empty. Final Plague from round 2:
    2, 4, 8, 16 in rounds 2..5. Round 5: Ann holds 7 (t0 = 4, t1 = 3), Bob 4 -> both
    wiped out at once (due 16). Tie-break: most territories before the hit -> Ann (2)
    beats Bob (1); Ann wins and stays alive.
    """
    st = Settings(players=2, final_plague_round=2, duel_handicap=0)
    g = new_game(WORLD_A, [0, 0, 1, None, None, None, None, None], names=["Ann", "Bob"],
                 settings=st, picks=[0] * 100)
    place_starting(g)
    idle_until(g, 6)
    fp = {e["round"]: e["losses"] for e in evs(g, "final_plague")}
    assert fp[5][ANN] == 7 and fp[5][BOB] == 4  # what existed, not the due 16
    assert g.state.phase is Phase.OVER
    assert g.state.winner == ANN
    assert last_evs(g, "game_over")[-1]["ranking"] == [ANN, BOB]
    assert g.state.players[ANN].alive is True


def test_two_players_left_ends_all_pacts():
    """3 players. Ann-Cleo ceasefire rounds=3 (Ann stakes 2 from t0). Round 1: Ann signs
    (stake collected at the end of her turn: t0 = 6 -> 4). Cleo then wipes out Bob
    (t3 from t4, then t2 = 6 from t3: take in 3 rounds lose 2+2+2, advance 4) -> two
    players left -> every pact ends: reason "last_two", no kept credit, Ann's stake
    returns to her reserve (her turn has not started yet, so the reserve is still there).
    """
    g = new_game(WORLD_A, [0, 0, 1, 1, 2, 2, None, None], names=["Ann", "Bob", "Cleo"],
                 rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1])
    place_starting(g)
    place_all(g, ANN, 0)  # t0 = 6
    sign(g, ANN, CLEO, ceasefire(3, {ANN: 2}, {CLEO: 0}), [src(0, 2)], [])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[0] == 4  # stake collected
    idle(g, BOB)
    place_all(g, CLEO, 4)  # t4 = 6, free 5
    g.act(CLEO, {"type": "attack", "from": 4, "to": 3})
    g.act(CLEO, {"type": "attack", "from": 3, "to": 2})
    assert g.state.players[BOB].alive is False
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "last_two"
    assert ANN not in ended["kept"] and CLEO not in ended["kept"]
    assert g.state.players[ANN].pacts_kept == 0
    assert g.state.players[ANN].reserve == 2  # stake back, no kept credit
    assert g.state.pacts[0].status == "ended"


def test_domination():
    """Win by domination: Ann takes t2 and t3 in round 1 -> 4 of 8 territories = share 0.5.
    Hand: t1 = 6 (free 5): attack t1->t2 (3 defenders): take (lose 2+1), advance 5 -> t2 = 5;
    from t2 (free 4) attack t3: take (lose 2+1), advance 4 -> t3 = 4. Bob loses both lands
    and is out at once; at the end of round 1 Ann holds 4/8 >= 0.5 -> she wins.
    """
    st = Settings(players=4, win_mode="domination", domination_share=0.5)
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1], settings=st)
    place_starting(g)
    place_all(g, ANN, 1)
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    g.act(ANN, {"type": "attack", "from": 2, "to": 3})
    assert len(g.state.owned(ANN)) == 4
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.players[BOB].alive is False  # out at once, game can end at that moment
    idle(g, CLEO)
    idle(g, DAN)
    assert g.state.phase is Phase.OVER
    assert g.state.winner == ANN
    assert last_evs(g, "game_over")[-1]["winner"] == ANN


def test_round_limit():
    """Round limit 2: at the end of round 2 the highest score wins. Ann holds t0, t1, t2
    (3 territories, no complete region: R0 also needs t3) -> score 3; Bob kept t3 only
    (1), Cleo 2, Dan 2. Round 1: Ann places on t1 and takes t2 (take: lose 2+1, advance 5
    -> t2 = 5, t1 = 1). Round 2 everyone idles; at its end Ann wins.
    """
    st = Settings(players=4, win_mode="round_limit", round_limit=2)
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1], settings=st, picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 1)
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    assert len(g.state.owned(ANN)) == 3
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    idle_until(g, 3)
    assert g.state.phase is Phase.OVER
    assert g.state.winner == ANN


def test_ceasefire_kept_and_expires():
    """Ann-Bob ceasefire for 1 round, Ann stakes 2 armies. Hand:

    - Ann t0 = 6 (3 + 3 placed); stake 2 from t0 (keeps 4). Signed in round 1,
      rounds = 1 -> last_round = 1 + 1 = 2.
    - The stake leaves the board at the end of the signing turn: t0 = 4, and a
      pact_signed event is emitted (visible to the parties).
    - Round 2: nobody breaks it. At the end of round 2 the pact expires: reason "time",
      both parties credited (kept), Ann's stake returns to her reserve - and her round 3
      turn starts right away, consuming it: due = base 3 + reserve 2 = 5, reserve back to 0.
    """
    g = game_a(picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 0)  # reinforcement 3 on t0 -> t0 = 6
    sign(g, ANN, BOB, ceasefire(1, {ANN: 2}, {BOB: 0}), [src(0, 2)], [])
    assert last_evs(g, "pact_signed")[-1]["terms"]["kind"] == "ceasefire"
    assert g.state.armies[0] == 6  # reserved until the turn ends
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[0] == 4  # collected
    assert last_evs(g, "armies_left")[-1]["seat"] == ANN
    idle(g, BOB)
    idle(g, CLEO)
    idle(g, DAN)
    idle(g, ANN)  # round 2: streak 2 -> BD 2, t0 = 4 + 3 - 2 = 5
    idle(g, BOB)
    idle(g, CLEO)
    idle(g, DAN)
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "time"
    assert ANN in ended["kept"] and BOB in ended["kept"]
    assert g.state.players[ANN].pacts_kept == 1 and g.state.players[BOB].pacts_kept == 1
    assert g.state.players[ANN].reserve == 0  # returned, then consumed by her round 3 turn
    idle_until(g, 3)
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 5  # base 3 + reserve 2


def test_ceasefire_broken_same_turn():
    """Ann-Bob ceasefire, no stakes. Ann signs and attacks Bob's t2 in the same turn.
    t1 = 3 (free 2, dice 2) v t2 = 3 (defence 2): the rolls are all 6s, ties go to the
    defender, so the attacker loses 2 -> t1 = 1 -> stop. No capture, but attacking the
    other party breaks the pact: Ann pacts_broken = 1, Bob neither kept nor broken.
    """
    g = game_a(rolls=[6, 6, 6, 6])
    place_starting(g)
    place_all(g, ANN, 0)  # reinforcement 3 on t0; t1 stays 3 (free 2)
    sign(g, ANN, BOB, ceasefire(3), [], [])
    g.act(ANN, {"type": "attack", "from": 1, "to": 2})
    assert g.state.armies[1] == 1 and g.state.owner[2] == BOB
    assert g.state.players[ANN].pacts_broken == 1
    assert g.state.players[BOB].pacts_kept == 0 and g.state.players[BOB].pacts_broken == 0
    brk = last_evs(g, "pact_broken")[-1]
    assert brk["by"] == ANN and brk["victim"] == BOB


def test_end_pact_agreed():
    """Ann-Bob ceasefire rounds=3, no stakes. Round 2 Ann offers end_pact, Bob accepts:
    the pact ends with reason "agreed". Ending by agreement is not a break and earns no
    pacts_kept credit (only running out in time does).
    """
    g = game_a()
    place_starting(g)
    place_all(g, ANN, 0)
    pid = sign(g, ANN, BOB, ceasefire(3), [], [])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    idle(g, BOB)
    idle(g, CLEO)
    idle(g, DAN)
    # round 2, Ann's turn: offer to end, Bob accepts
    offer(g, ANN, BOB, {"kind": "end_pact", "pact_id": pid}, [])
    g.act(BOB, {"type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "agreed"
    assert g.state.players[ANN].pacts_kept == 0 and g.state.players[ANN].pacts_broken == 0


def test_unequal_stakes_breaker_stakes_nothing():
    """Ann-Bob ceasefire, Ann stakes 2 from t1, Bob stakes 0. Hand:

    - Ann t1 = 3 + 3 = 6; stake 2 (keeps 4); collected at end of Ann's turn -> t1 = 4.
    - Round 2 Bob attacks Ann's t1 (4 defenders, Bob free 8, all-win rolls): the pact
      breaks. Bob is the breaker, Ann the victim. Ann receives her own stake (2) plus
      Bob's stake (0) at her next reinforcement: round 3 due = base 3 + 2 = 5.
      Ann is neither kept nor broken: the pact died early.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 1], picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 1)  # reinforcement 3 on t1 -> t1 = 6
    sign(g, ANN, BOB, ceasefire(3, {ANN: 2}, {BOB: 0}), [src(1, 2)], [])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[1] == 4  # 6 - 2 collected
    idle(g, BOB)  # t2 = 6
    idle(g, CLEO)
    idle(g, DAN)
    # round 2: Ann idles (streak 2 -> BD 2), then Bob places on t2 (6 + 3 = 9) and
    # attacks t1 (4 defenders, free 8): the rolls win -> t1 taken.
    idle(g, ANN)
    place_all(g, BOB, 2)
    g.act(BOB, {"type": "attack", "from": 2, "to": 1})
    assert g.state.owner[1] == BOB
    g.act(BOB, {"type": "end_attacks"})
    g.act(BOB, {"type": "end_turn"})
    assert g.state.players[BOB].pacts_broken == 1
    assert g.state.players[ANN].pacts_kept == 0 and g.state.players[ANN].pacts_broken == 0
    idle_until(g, 3)
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 5  # base 3 + her stake 2


def test_unequal_stakes_breaker_stakes_something():
    """Ann stakes 2 from t1, Bob stakes 1 from t2 (t2 = 3, keeps 2). Hand:

    - Round 1: Ann signs, both stakes collected at the end of her turn: t1 = 4 (Ann
      reserve 2), t2 = 2 (Bob reserve 1).
    - Round 2 Bob attacks Ann's t1 (4 defenders) and takes it -> break. Bob is the
      breaker: his stake (1) goes to Ann. Ann receives her own stake (2) + Bob's (1)
      at her next reinforcement: round 3 due = base 3 + 3 = 6. Bob's reserve is 0.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 1], picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 1)  # reinforcement 3 on t1 -> t1 = 6
    sign(g, ANN, BOB, ceasefire(3, {ANN: 2, BOB: 1}), [src(1, 2)], [src(2, 1)])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[1] == 4 and g.state.armies[2] == 2
    idle(g, BOB)  # t2 = 2 + 3 = 5
    idle(g, CLEO)
    idle(g, DAN)
    idle(g, ANN)  # round 2: Ann idles (streak 2 -> BD 2)
    place_all(g, BOB, 2)  # t2 = 8
    g.act(BOB, {"type": "attack", "from": 2, "to": 1})
    assert g.state.owner[1] == BOB
    g.act(BOB, {"type": "end_attacks"})
    g.act(BOB, {"type": "end_turn"})
    assert g.state.players[BOB].reserve == 0  # his stake went to Ann, not back to him
    assert g.state.players[BOB].pacts_broken == 1  # Bob attacked his partner: he is the breaker
    assert g.state.players[BOB].pacts_kept == 0
    idle(g, CLEO)
    idle(g, DAN)  # round 2 ends; round 3 starts with Ann
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 6  # base 3 + own 2 + Bob's 1


def test_stake_lost_when_party_eliminated():
    """Ann-Bob ceasefire rounds=3, Bob stakes 1 from t2 (t2 = 3, keeps 2), Ann stakes 0.
    Round 2 Cleo (a third player) wipes out Bob (t3 from t4, then t2 from t3): the pact
    was intact, so Bob's stake is lost and Ann's partner stake (0) is returned; the pact
    ends with reason "eliminated", nobody gets kept credit. Hand: Bob round 2: t2 = 8 ->
    BD 2 -> 6, t3 = 3. Cleo t4 = 6 free 5: attack t4->t3 (3 defenders) take (lose 2+1),
    advance 5 -> t3 = 5; from t3 (free 4) attack t2 (6 defenders): take in 3 rounds
    (lose 2+2+2), advance 4 -> Bob owns nothing -> out at once.
    """
    g = game_a(rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1, 1],
               picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 0)
    sign(g, ANN, BOB, ceasefire(3, {BOB: 1}, {ANN: 0}), [], [src(2, 1)])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[2] == 2  # Bob's stake collected
    idle(g, BOB)  # round 1: t2 = 2 + 3 = 5
    idle(g, CLEO)
    idle(g, DAN)
    # round 2: Ann idles; Bob idles (streak 2 -> BD 2); Cleo places on t4 and wipes out Bob.
    idle(g, ANN)
    idle(g, BOB)  # t2 = 5 + 3 = 8 -> BD 2 -> 6
    place_all(g, CLEO, 4)
    g.act(CLEO, {"type": "attack", "from": 4, "to": 3})
    g.act(CLEO, {"type": "attack", "from": 3, "to": 2})
    assert g.state.players[BOB].alive is False
    assert g.state.players[BOB].reserve == 0  # his stake was lost
    assert g.state.players[ANN].reserve == 0  # her stake was 0
    assert g.state.players[ANN].pacts_kept == 0
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "eliminated"


def test_stake_destroyed_when_joint_partner_does_not_try():
    """WORLD_C. Ann-Bob joint target rounds=1 against Cleo: Ann stakes 2 from t1, Bob
    stakes 2 from t5. Neither tries (both only idle). End of round 2: both are breakers
    (both reachable: t2-t3 and t5-t4 border Cleo) and neither tried, so both stakes are
    destroyed, both get pacts_broken 1, no kept credit. Ann's round 3 due = base 3 only.
    """
    g = new_game(WORLD_C, OWNER_C, picks=[0] * 40)
    place_starting(g)
    place_all(g, ANN, 1)  # t1 = 6
    sign(g, ANN, BOB, joint(1, CLEO, {ANN: 2, BOB: 2}), [src(1, 2)], [src(5, 2)])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[1] == 4 and g.state.armies[5] == 1  # collected at end of Ann's turn
    idle(g, BOB)  # t5 = 1 + 3 = 4
    idle(g, CLEO)
    idle(g, DAN)
    idle(g, ANN)  # round 2: everyone idles (streak 2 -> BD 2)
    idle(g, BOB)
    idle(g, CLEO)
    idle(g, DAN)  # end of round 2 settles the pact
    assert g.state.players[ANN].pacts_broken == 1 and g.state.players[BOB].pacts_broken == 1
    assert g.state.players[ANN].pacts_kept == 0 and g.state.players[BOB].pacts_kept == 0
    assert g.state.players[ANN].reserve == 0 and g.state.players[BOB].reserve == 0
    broken = evs(g, "pact_broken")
    assert len(broken) == 2 and {e["by"] for e in broken} == {ANN, BOB}
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "time" and ended["kept"] == []
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 3  # round 3 Ann: stake destroyed


def test_joint_target_target_eliminated_early():
    """WORLD_C. Ann-Bob joint target rounds=2 against Cleo, Ann stakes 2 from t1.
    Round 1: Bob wipes out Cleo (t4 from t5, then t3 from t4): the target is gone before
    Ann tried -> the pact ends as neither kept nor broken (PLAN: target eliminated before
    you tried). Bob took out the target, so he counts as tried (kept +1). Ann's stake 2
    returns to her reserve; her round 2 due = base 3 + 2 = 5.
    """
    g = new_game(WORLD_C, OWNER_C,
                 rolls=[6, 6, 6, 1, 1, 6, 6, 6, 1, 6, 6, 6, 1, 1, 6, 6, 6, 1])
    place_starting(g)
    place_all(g, ANN, 1)  # t1 = 6
    sign(g, ANN, BOB, joint(2, CLEO, {ANN: 2}), [src(1, 2)], [])
    g.act(ANN, {"type": "end_attacks"})
    g.act(ANN, {"type": "end_turn"})
    assert g.state.armies[1] == 4  # stake collected at end of Ann's turn
    place_all(g, BOB, 5)  # t5 = 6, free 5
    g.act(BOB, {"type": "attack", "from": 5, "to": 4})
    g.act(BOB, {"type": "attack", "from": 4, "to": 3})
    assert g.state.players[CLEO].alive is False
    assert g.state.players[ANN].pacts_broken == 0
    assert g.state.players[ANN].pacts_kept == 0  # neither kept nor broken
    assert g.state.players[ANN].reserve == 2  # stake back (target eliminated, pact intact)
    assert g.state.players[BOB].pacts_kept == 1  # took out the target: tried
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "eliminated"
    g.act(BOB, {"type": "end_attacks"})
    g.act(BOB, {"type": "end_turn"})
    idle(g, DAN)  # round 1 ends; round 2 starts with Ann
    assert last_evs(g, "turn_started")[-1]["armies_due"] == 5  # base 3 + stake 2


def test_contradicting_pacts_private_warning():
    """Ann signs a ceasefire with Bob, then a joint target against Bob with Cleo: both
    pacts are allowed, but Ann gets a private warning listing the conflicting pact ids.
    """
    g = game_a()
    place_starting(g)
    sign(g, ANN, BOB, ceasefire(2), [], [])
    sign(g, ANN, CLEO, joint(2, BOB), [], [])
    conf = [e for e in g.events if e["type"] == "pact_conflict"]
    assert len(conf) == 1
    assert conf[0]["visible_to"] == [ANN]
    assert set(conf[0]["data"]["pact_ids"]) == {p.id for p in g.state.pacts}
    assert len(g.state.pacts) == 2


def test_shared_border_kept():
    """Ann-Bob shared border on t1, t2 (max 3 armies each). Ann t1 = 3, Bob t2 = 3: both
    at the cap, checked at the end of each party's own turn (no violation). Rounds = 1 ->
    last_round = 2: at the end of round 2 both kept, reason "time".
    """
    g = game_a(picks=[0] * 40)
    place_starting(g)
    sign(g, ANN, BOB, {"kind": "shared_border", "rounds": 1, "borders": [1, 2], "max_armies": 3}, [], [])
    # rounds 1 and 2: everyone places on a non-border territory (Ann t0, Bob t3)
    for _ in range(2):
        place_all(g, ANN, 0)
        g.act(ANN, {"type": "end_turn"})
        place_all(g, BOB, 3)
        g.act(BOB, {"type": "end_turn"})
        idle(g, CLEO)
        idle(g, DAN)
    ended = last_evs(g, "pact_ended")[-1]
    assert ended["reason"] == "time"
    assert ANN in ended["kept"] and BOB in ended["kept"]


def test_shared_border_broken():
    """Ann-Bob shared border on t1, t2 (max 2). Ann's t1 holds 3 > 2: the check at the end
    of Ann's own turn breaks the pact. Ann pacts_broken = 1, Bob neither kept nor broken;
    no stakes, so no armies move.
    """
    g = game_a()
    place_starting(g)
    sign(g, ANN, BOB, {"kind": "shared_border", "rounds": 3, "borders": [1, 2], "max_armies": 2}, [], [])
    idle(g, ANN)  # end of Ann's turn: t1 = 3 > 2 -> break
    assert g.state.players[ANN].pacts_broken == 1
    assert g.state.players[BOB].pacts_kept == 0 and g.state.players[BOB].pacts_broken == 0
    brk = last_evs(g, "pact_broken")[-1]
    assert brk["by"] == ANN and brk["victim"] == BOB


def test_secret_vs_public_pacts():
    """A secret pact is visible to its parties only; a public one is visible to all.
    Hand: Ann signs a secret ceasefire with Bob (pact 0) and a public one with Cleo
    (pact 1). Cleo's view shows 1 pact (the public one), Bob's view shows 1 (the secret
    one, as a party), Ann's view shows 2.
    """
    g = game_a()
    place_starting(g)
    sign(g, ANN, BOB, ceasefire(2, secret=True), [], [])
    sign(g, ANN, CLEO, ceasefire(2, secret=False), [], [])
    raw = [e for e in g.events if e["type"] == "pact_signed"]
    secret_ev = [e for e in raw if e["data"]["terms"].get("secret")][0]
    public_ev = [e for e in raw if not e["data"]["terms"].get("secret")][0]
    assert sorted(secret_ev["visible_to"]) == [ANN, BOB]
    assert public_ev["visible_to"] is None
    assert len(view(g, CLEO)["pacts"]) == 1  # only the public one
    assert len(view(g, BOB)["pacts"]) == 2  # the secret one as a party + the public one
    assert len(view(g, ANN)["pacts"]) == 2


# --------------------------------------------------------------------------- talk and offers


def test_fallback_with_open_talk_silences():
    """Ann messaged Bob; Bob is addressed and must reply. Bob times out: the fallback
    silences him (a reply with text None) and the game continues on Ann's turn.
    """
    g = game_a()
    place_starting(g)
    g.act(ANN, {"type": "message", "to": BOB, "text": "shall we talk?"})
    assert g.awaiting() == [{"seat": BOB, "kind": "reply", "id": g.state.turn.open[-1]["id"]}]
    g.fallback(BOB, "stuck")
    assert last_evs(g, "reply")[-1]["text"] is None
    assert g.state.turn.seat == ANN
    assert g.state.turn.open == []


def test_awaiting_reports_open_talk_and_turn():
    """awaiting() lists open talk first; with nothing open it reports whose turn it is."""
    g = game_a()
    place_starting(g)
    assert g.awaiting() == [{"seat": ANN, "kind": "turn"}]
    offer(g, ANN, BOB, ceasefire(2), [])
    assert g.awaiting() == [{"seat": BOB, "kind": "answer", "id": g.state.next_talk_id - 1}]


def test_message_budget():
    """messages_per_turn = 6: Ann may send six messages in her turn (each answered by
    Bob, one reply per addressed player); the seventh is refused and changes nothing.
    """
    g = game_a(settings=Settings(players=4, messages_per_turn=6))
    place_starting(g)
    for i in range(6):
        g.act(ANN, {"type": "message", "to": BOB, "text": f"hello {i}"})
        g.act(BOB, {"type": "reply", "id": g.state.turn.open[-1]["id"], "text": "hi"})
    with pytest.raises(RuleError):
        g.act(ANN, {"type": "message", "to": BOB, "text": "one too many"})


def test_public_message_limit():
    """public_messages_per_turn = 1: one public message per turn (everyone may reply);
    a second public message is refused.
    """
    g = game_a(settings=Settings(players=4, public_messages_per_turn=1))
    place_starting(g)
    g.act(ANN, {"type": "message", "to": "all", "text": "good morning"})
    for seat in (BOB, CLEO, DAN):
        g.act(seat, {"type": "reply", "id": g.state.turn.open[-1]["id"], "text": None})
    assert g.state.turn.open == []  # so the refusal below is about the limit, not about open talk
    with pytest.raises(RuleError):
        g.act(ANN, {"type": "message", "to": "all", "text": "again"})
    g.act(ANN, {"type": "message", "to": BOB, "text": "a private one is still allowed"})


def test_offer_counter_flow():
    """Ann offers a 5-round ceasefire; Bob counters with 4 rounds; Ann accepts the
    counter. The pact is signed on Bob's terms: rounds = 4, signed in round 1 ->
    last_round = 5. The accepted offer was Bob's, so a = Bob, b = Ann.
    """
    g = game_a()
    place_starting(g)
    offer(g, ANN, BOB, ceasefire(5), [])
    g.act(BOB, {
        "type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "counter",
        "terms": ceasefire(4), "sources": [],
    })
    g.act(ANN, {"type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "accept", "sources": []})
    p = g.state.pacts[0]
    assert p.terms["rounds"] == 4
    assert p.last_round == 5
    assert p.a == BOB and p.b == ANN


def test_offers_per_pact_limit():
    """offers_per_pact = 3: after three offers in one talk only accept or refuse remain.
    Ann offers (1), Bob counters (2), Ann counters (3); Bob's next counter is refused.
    """
    g = game_a(settings=Settings(players=4, offers_per_pact=3))
    place_starting(g)
    offer(g, ANN, BOB, ceasefire(2), [])
    g.act(BOB, {
        "type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "counter",
        "terms": ceasefire(3), "sources": [],
    })
    g.act(ANN, {
        "type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "counter",
        "terms": ceasefire(4), "sources": [],
    })
    with pytest.raises(RuleError):
        g.act(BOB, {
            "type": "answer", "id": g.state.turn.open[-1]["id"], "answer": "counter",
            "terms": ceasefire(5), "sources": [],
        })


def test_bad_sources():
    """A stake whose sources do not match the terms is refused and changes nothing; so is
    a stake that would leave zero armies behind in its source territory.
    """
    g = game_a()
    place_starting(g)
    place_all(g, ANN, 1)  # t1 = 3 + 3 = 6
    before = list(g.state.armies)
    with pytest.raises(RuleError):
        offer(g, ANN, BOB, ceasefire(2, {ANN: 3}), [src(1, 2)])  # sources sum 2, stake 3
    with pytest.raises(RuleError):
        offer(g, ANN, BOB, ceasefire(2, {ANN: 6}), [src(1, 6)])  # t1 = 6, keeps 0
    assert g.state.armies == before
    assert g.state.pacts == []
    assert g.state.turn.open == []


# --------------------------------------------------------------------------- odd inputs


def test_out_of_turn_rejected():
    """Only the active player may act: Bob cannot place or attack on Ann's turn."""
    g = game_a()
    place_starting(g)
    with pytest.raises(RuleError):
        g.act(BOB, {"type": "attack", "from": 2, "to": 1})
    with pytest.raises(RuleError):
        g.act(BOB, {"type": "place", "placements": [{"territory": 2, "armies": 3}]})


def test_game_new_rejects_mismatched_names():
    """Four seats in the order but only two names: Game.new must refuse."""
    with pytest.raises((RuleError, ValueError)):
        Game.new(
            Settings(players=4), WORLD_A, ScenarioDice(), ["Ann", "Bob"],
            [0, 1, 2, 3], OWNER_A,
        )


def test_string_stake_keys():
    """JSON turns dict keys into strings; stakes {"0": 2} and sources [{"territory": 0}]
    must end up keyed by int seat and int territory in the pact.
    """
    g = game_a()
    place_starting(g)
    place_all(g, ANN, 0)  # t0 = 3 + 3 = 6, so the stake of 2 keeps 4
    sign(g, ANN, BOB, ceasefire(2, {"0": 2}, {}), [{"territory": 0, "armies": 2}], [])
    p = g.state.pacts[0]
    assert p.stakes[ANN] == [[0, 2]]
    assert g.state.armies[0] == 6  # reserved until the end of the turn


def test_place_sum_must_equal_due():
    """During PLACEMENT Ann must place exactly start_pool * owned = 1 * 2 = 2 armies;
    placing 1 is refused and changes nothing.
    """
    g = game_a()
    assert g.state.phase is Phase.PLACEMENT
    with pytest.raises(RuleError):
        g.act(ANN, {"type": "place", "placements": [{"territory": 0, "armies": 1}]})
    assert g.state.armies[0] == 2 and g.state.armies[1] == 2
