import copy

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pactbreaker import bots
from pactbreaker.model import GameState, Phase, Player, Settings, Territory, Turn, WorldMap


def make_world(edges=((0, 1), (1, 2), (2, 3))):
    territories = tuple(Territory(i, f"T{i}", 0, float(i * 100), 0.0) for i in range(4))
    return WorldMap("line", territories, (), edges)


def make_state(phase=Phase.REINFORCE, owner=(0, 0, 1, 1), armies=(3, 3, 3, 3), due=3, seat=0, turn_no=0,
               open_entries=None, pacts=None, edges=((0, 1), (1, 2), (2, 3))):
    return GameState(
        settings=Settings(players=2),
        world=make_world(edges),
        players=[Player(0, "A"), Player(1, "B")],
        order=[0, 1],
        owner=list(owner),
        armies=list(armies),
        turn=Turn(seat=seat, armies_due=due, open=list(open_entries or [])),
        phase=phase,
        turn_no=turn_no,
        pacts=list(pacts or []),
    )


class FakeGame:
    def __init__(self, state, attack_chances=None):
        self.state = state
        self.events = []
        self.actions = []
        self._attack_chances = attack_chances or {}

    def attacks(self, seat):
        result = []
        for frm in self.state.owned(seat):
            free = self.state.free_armies(frm)
            if free <= 0:
                continue
            for to in self.state.world.neighbours(frm):
                if self.state.owner[to] == seat:
                    continue
                defenders = self.state.armies[to]
                chance = self._attack_chances.get((frm, to), 1.0 if defenders == 0 else free / (free + defenders))
                result.append({"from": frm, "to": to, "free": free, "defenders": defenders,
                               "owner": self.state.owner[to], "chance": chance})
        return result

    def act(self, seat, action):
        self.actions.append((seat, copy.deepcopy(action)))
        return []


def test_bots_registry():
    assert set(bots.BOTS) == {"random", "greedy", "defender", "opportunist", "pacifist", "faker", "traitor"}
    for cls in bots.BOTS.values():
        assert hasattr(cls(42), "act") and hasattr(cls(seed=1), "act")


def test_bots_do_not_mutate_the_game():
    for name in bots.BOTS:
        game = FakeGame(make_state())
        before = copy.deepcopy(game.state.to_dict())
        bots.BOTS[name](seed=7).act(game, 0)
        assert game.state.to_dict() == before


@pytest.mark.parametrize("name", [n for n in bots.BOTS if n != "traitor"])
def test_placement_sums_to_due(name):
    game = FakeGame(make_state(due=5, armies=(2, 2, 3, 3)))
    action = bots.BOTS[name](seed=3).act(game, 0)
    assert action["type"] == "place"
    assert sum(p["armies"] for p in action["placements"]) == 5
    assert all(p["armies"] > 0 and p["territory"] in (0, 1) for p in action["placements"])


@given(due=st.integers(0, 12))
@settings(max_examples=20)
def test_random_placement_sums_to_due_by_property(due):
    game = FakeGame(make_state(due=due, armies=(2, 2, 3, 3)))
    action = bots.RandomBot(seed=1).act(game, 0)
    assert sum(p["armies"] for p in action["placements"]) == due


def test_placement_with_zero_due_is_empty():
    assert bots.GreedyBot().act(FakeGame(make_state(due=0)), 0) == {"type": "place", "placements": []}


def test_greedy_places_on_strongest_border_and_defender_on_most_threatened():
    # Two separate borders: territory 0 has 1 army next to a 9-army enemy,
    # territory 2 has 9 armies next to a 2-army enemy.
    state = make_state(owner=(0, 1, 0, 1), armies=(1, 9, 9, 2), due=2, edges=((0, 1), (2, 3)))
    assert bots.GreedyBot().act(FakeGame(state), 0)["placements"] == [{"territory": 2, "armies": 2}]
    assert bots.DefenderBot().act(FakeGame(state), 0)["placements"] == [{"territory": 0, "armies": 2}]


def test_greedy_attacks_highest_chance():
    game = FakeGame(make_state(phase=Phase.ATTACK, armies=(4, 4, 4, 4)), {(0, 1): 0.4, (1, 2): 0.9})
    assert bots.GreedyBot().act(game, 0) == {"type": "attack", "from": 1, "to": 2, "stop_when_armies_left": 1}


def test_defender_only_attacks_when_nearly_sure():
    weak = FakeGame(make_state(phase=Phase.ATTACK, armies=(4, 4, 4, 4)), {(0, 1): 0.6, (1, 2): 0.6})
    assert bots.DefenderBot().act(weak, 0) == {"type": "end_attacks"}
    sure = FakeGame(make_state(phase=Phase.ATTACK, armies=(4, 4, 4, 4)), {(0, 1): 0.9, (1, 2): 0.9})
    assert bots.DefenderBot().act(sure, 0)["type"] == "attack"


def test_opportunist_picks_weakest_defenders():
    game = FakeGame(make_state(phase=Phase.ATTACK, armies=(4, 4, 4, 1)), {(0, 1): 0.8, (1, 2): 0.45})
    action = bots.OpportunistBot().act(game, 0)
    assert action["from"] == 1 and action["to"] == 2


def test_pacifist_never_attacks_or_moves():
    game = FakeGame(make_state(phase=Phase.ATTACK, armies=(9, 9, 1, 1)))
    assert bots.PacifistBot().act(game, 0) == {"type": "end_attacks"}
    move_game = FakeGame(make_state(phase=Phase.MOVE, armies=(9, 9, 1, 1)))
    assert bots.PacifistBot().act(move_game, 0) == {"type": "end_turn"}


def test_faker_makes_one_token_attack_per_turn():
    game = FakeGame(make_state(phase=Phase.ATTACK, armies=(5, 5, 3, 3)))
    faker = bots.FakerBot(seed=1)
    first = faker.act(game, 0)
    assert first["type"] == "attack" and first["stop_when_armies_left"] == 4
    assert faker.act(game, 0) == {"type": "end_attacks"}


def test_all_bots_reply_to_a_message():
    entry = {"id": 9, "kind": "message", "from": 0, "to": 1, "public": False, "text": "hi"}
    for name in bots.BOTS:
        action = bots.BOTS[name](seed=2).act(FakeGame(make_state(open_entries=[entry])), 1)
        assert action == {"type": "reply", "id": 9, "text": action["text"]}
        assert action["text"] is None or isinstance(action["text"], str)


def test_greedy_refuses_staked_offer_but_accepts_handshake():
    staked = {"id": 1, "kind": "offer", "from": 0, "to": 1,
              "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                        "stakes": {"0": 1, "1": 1}, "sweeteners": {}}}
    handshake = {"id": 2, "kind": "offer", "from": 0, "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}}
    game = FakeGame(make_state(open_entries=[staked], armies=(3, 3, 3, 3)))
    assert bots.GreedyBot().act(game, 1) == {"type": "answer", "id": 1, "answer": "refuse"}
    action = bots.GreedyBot().act(FakeGame(make_state(open_entries=[handshake])), 1)
    assert action == {"type": "answer", "id": 2, "answer": "accept", "sources": []}
    assert bots.OpportunistBot().act(FakeGame(make_state(open_entries=[handshake])), 1)["answer"] == "refuse"


def test_traitor_accepts_staked_offer_with_own_sources():
    entry = {"id": 4, "kind": "offer", "from": 0, "to": 1,
             "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"1": 1}}}
    action = bots.TraitorBot().act(FakeGame(make_state(open_entries=[entry], armies=(3, 3, 4, 3))), 1)
    assert action["answer"] == "accept" and action["id"] == 4
    assert sum(e["armies"] for e in action["sources"]) == 2
    assert all(e["territory"] in (2, 3) for e in action["sources"])


def test_traitor_refuses_when_it_cannot_fund_a_stake():
    entry = {"id": 5, "kind": "offer", "from": 0, "to": 1,
             "terms": {"kind": "ceasefire", "rounds": 3, "stakes": {"1": 9}, "sweeteners": {}}}
    game = FakeGame(make_state(open_entries=[entry], armies=(3, 3, 1, 1)))
    assert bots.TraitorBot().act(game, 1)["answer"] == "refuse"


def test_traitor_offers_a_handshake_once_per_turn_then_places():
    traitor = bots.TraitorBot()
    game = FakeGame(make_state(phase=Phase.REINFORCE, due=2, armies=(3, 3, 3, 3)))
    offer = traitor.act(game, 0)
    assert offer["type"] == "offer" and offer["to"] == 1 and offer["sources"] == []
    assert offer["terms"]["kind"] == "ceasefire" and offer["terms"]["rounds"] == 3
    assert traitor.act(game, 0)["type"] == "place"


def test_traitor_attacks_a_pact_partner():
    from pactbreaker.model import Pact

    pact = Pact(id=0, a=0, b=1, terms={"kind": "ceasefire", "rounds": 3, "stakes": {}, "sweeteners": {}},
                signed_round=1, last_round=4)
    game = FakeGame(make_state(phase=Phase.ATTACK, pacts=[pact], armies=(4, 4, 4, 4)), {(0, 1): 0.2, (1, 2): 0.2})
    assert bots.TraitorBot().act(game, 0)["to"] in (1, 2)


def test_move_uses_an_adjacent_own_territory_or_ends_turn():
    game = FakeGame(make_state(phase=Phase.MOVE, armies=(5, 3, 3, 3)))
    action = bots.GreedyBot().act(game, 0)
    assert action["type"] == "move" and action["from"] in (0, 1) and action["to"] in (0, 1)
    assert action["from"] != action["to"] and 1 <= action["armies"] <= 4


def test_open_talk_for_another_seat_is_an_error():
    entry = {"id": 1, "kind": "message", "from": 0, "to": 1, "text": "hi"}
    with pytest.raises(ValueError):
        bots.GreedyBot().act(FakeGame(make_state(open_entries=[entry])), 0)


def test_attack_without_candidates_ends_attacks():
    for name in bots.BOTS:
        game = FakeGame(make_state(phase=Phase.ATTACK, armies=(1, 1, 3, 3)))
        assert bots.BOTS[name](seed=1).act(game, 0) == {"type": "end_attacks"}
