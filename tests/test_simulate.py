import copy
import json
import sys
import types

import pytest

from pactbreaker import simulate
from pactbreaker.bots import GreedyBot, PacifistBot
from pactbreaker.model import (
    GameState,
    Pact,
    Phase,
    Player,
    Settings,
    Territory,
    Turn,
    WorldMap,
    RuleError,
)


def make_world(n=2):
    territories = tuple(Territory(i, f"T{i}", 0, float(i * 100), 0.0) for i in range(n))
    return WorldMap("line", territories, (), tuple((i, i + 1) for i in range(n - 1)))


def make_state(owner=(0, 1), armies=(3, 3), alive=(True, True), phase=Phase.REINFORCE, pacts=None, n=2):
    return GameState(
        settings=Settings(players=len(alive)),
        world=make_world(n),
        players=[Player(seat, f"P{seat}", alive=alive[seat]) for seat in range(len(alive))],
        order=list(range(len(alive))),
        owner=list(owner),
        armies=list(armies),
        turn=Turn(seat=0, armies_due=1),
        phase=phase,
        pacts=list(pacts or []),
    )


def event(kind, data=None, seat=0):
    return {"no": 0, "round": 1, "turn_no": 0, "seat": seat, "type": kind, "visible_to": None, "data": data or {}}


class FakeGame:
    """Two players, one territory each, no attacks possible: place, end_attacks, end_turn x 4 turns."""

    def __init__(self):
        self.state = make_state()
        self.events = []
        self._turns_done = 0

    def awaiting(self):
        if self.state.phase == Phase.OVER:
            return []
        return [{"seat": self.state.turn.seat, "kind": "turn"}]

    def attacks(self, seat):
        return []

    def to_dict(self):
        return self.state.to_dict()

    def act(self, seat, action):
        if seat != self.state.turn.seat:
            raise RuleError("not_your_turn", "wrong seat")
        if action["type"] == "place":
            total = sum(p["armies"] for p in action["placements"])
            if total != self.state.turn.armies_due:
                raise RuleError("bad_placement", "sum must equal armies_due")
            for p in action["placements"]:
                self.state.armies[p["territory"]] += p["armies"]
            self.state.phase = Phase.ATTACK
            new = [event("placed", {"placements": action["placements"]}, seat)]
        elif action["type"] == "end_attacks":
            self.state.phase = Phase.MOVE
            new = []
        elif action["type"] == "end_turn":
            self._turns_done += 1
            new = [event("turn_ended", {"idle": False, "idle_streak": 0, "next_loss": 0}, seat)]
            if self._turns_done >= 4:
                self.state.phase = Phase.OVER
                self.state.winner = 0
                new.append(event("game_over", {"winner": 0, "ranking": [0, 1], "reason": "fake"}, seat))
            else:
                self.state.turn = Turn(seat=1 - seat, armies_due=1)
                self.state.phase = Phase.REINFORCE
        else:
            raise RuleError("bad_action", f"unknown action {action.get('type')}")
        self.events.extend(new)
        return new


def assert_check(before_state, after_state, events):
    before = before_state.to_dict()
    game = types.SimpleNamespace(state=after_state)
    simulate.check_invariants(before, events, game)


def test_play_runs_a_fake_game_to_completion():
    summary = simulate.play(FakeGame(), {0: GreedyBot(seed=1), 1: PacifistBot()})
    assert summary["winner"] == 0 and summary["over"] is True
    assert summary["ranking"] == [0, 1] and summary["actions"] == 12


def test_play_raises_when_max_actions_is_too_small():
    with pytest.raises(RuntimeError):
        simulate.play(FakeGame(), {0: GreedyBot(), 1: PacifistBot()}, max_actions=1)


def test_play_propagates_rule_errors():
    class BadBot:
        def act(self, game, seat):
            return {"type": "nonsense"}

    with pytest.raises(RuleError):
        simulate.play(FakeGame(), {0: BadBot(), 1: PacifistBot()})


def test_play_rejects_non_dict_actions_and_missing_bots():
    class JunkBot:
        def act(self, game, seat):
            return None

    with pytest.raises(ValueError):
        simulate.play(FakeGame(), {0: JunkBot(), 1: PacifistBot()})
    with pytest.raises(KeyError):
        simulate.play(FakeGame(), {0: GreedyBot()})


def test_check_invariants_accepts_placed_and_roll():
    assert_check(make_state(armies=(3, 3)), make_state(armies=(4, 3)),
                 [event("placed", {"placements": [{"territory": 0, "armies": 1}]})])
    assert_check(
        make_state(armies=(5, 4)), make_state(armies=(4, 3)),
        [event("roll", {"from": 0, "to": 1, "attack": [6], "defend": [5], "attack_loss": 1, "defend_loss": 1})],
    )


def test_check_invariants_rejects_unexplained_armies():
    with pytest.raises(AssertionError):
        assert_check(make_state(armies=(3, 3)), make_state(armies=(4, 3)), [])
    with pytest.raises(AssertionError):
        assert_check(make_state(armies=(3, 3)), make_state(armies=(3, 4)),
                     [event("placed", {"placements": [{"territory": 0, "armies": 1}]})])  # wrong territory


def test_check_invariants_accepts_conquest_move_and_armies_left():
    assert_check(make_state(owner=(0, 1, 1), armies=(5, 2, 3), alive=(True, True), n=3),
                 make_state(owner=(0, 0, 1), armies=(1, 2, 3), alive=(True, True), n=3),
                 [event("roll", {"from": 0, "to": 1, "attack_loss": 2, "defend_loss": 2}),
                  event("conquered", {"from": 0, "to": 1, "armies": 2, "previous_owner": 1})])
    assert_check(make_state(owner=(0, 0, 1), armies=(5, 3, 3), n=3),
                 make_state(owner=(0, 0, 1), armies=(3, 5, 3), n=3),
                 [event("moved", {"from": 0, "to": 1, "armies": 2})])
    assert_check(make_state(armies=(4, 3)), make_state(armies=(2, 3)),
                 [event("armies_left", {"seat": 0, "territories": [[0, 2]]})])


def test_check_invariants_accepts_black_death_and_final_plague():
    assert_check(make_state(armies=(3, 3)), make_state(armies=(2, 3)),
                 [event("black_death", {"seat": 0, "loss": 1, "territories": [[0, 1]], "emptied": []})])
    assert_check(make_state(owner=(0, 1), armies=(1, 3)),
                 make_state(owner=(None, 1), armies=(0, 3), alive=(False, True)),
                 [event("black_death", {"seat": 0, "loss": 1, "territories": [[0, 1]], "emptied": [0]})])
    assert_check(
        make_state(owner=(0, 0, 1), armies=(2, 2, 2), n=3),
        make_state(owner=(0, 0, 1), armies=(1, 2, 1), n=3),
        [event("final_plague", {"round": 1, "losses": {"0": 1, "1": 1},
                                "territories": [[0, 1], [2, 1]], "emptied": []})],
    )


def test_check_invariants_rejects_owner_and_structure_breaks():
    with pytest.raises(AssertionError):
        assert_check(make_state(armies=(3, 3)), make_state(owner=(1, 1), armies=(3, 3)), [])
    with pytest.raises(AssertionError):
        assert_check(make_state(), make_state(owner=(None, 1), armies=(1, 3)), [])
    with pytest.raises(AssertionError):
        assert_check(make_state(), make_state(owner=(0, 1), armies=(0, 3)), [])


def test_check_invariants_handles_pact_broken_collected_or_not():
    terms = {"kind": "ceasefire", "rounds": 3, "stakes": {}, "sweeteners": {}}
    uncollected = Pact(id=0, a=0, b=1, terms=terms, signed_round=1, last_round=4,
                       stakes={0: [[0, 2]], 1: [[2, 1]]}, sweeteners={0: [[1, 1]]})
    assert_check(make_state(owner=(0, 0, 1), armies=(4, 3, 2), n=3, pacts=[uncollected]),
                 make_state(owner=(0, 0, 1), armies=(2, 2, 2), n=3, pacts=[uncollected]),
                 [event("pact_broken", {"pact_id": 0, "by": 0, "victim": 1, "terms": terms, "why": "attack"})])
    collected = copy.deepcopy(uncollected)
    collected.collected = True
    assert_check(make_state(owner=(0, 0, 1), armies=(4, 3, 2), n=3, pacts=[collected]),
                 make_state(owner=(0, 0, 1), armies=(4, 3, 2), n=3, pacts=[collected]),
                 [event("pact_broken", {"pact_id": 0, "by": 0, "victim": 1, "terms": terms, "why": "attack"})])
    with pytest.raises(AssertionError):
        assert_check(make_state(owner=(0, 0, 1), armies=(4, 3, 2), n=3, pacts=[uncollected]),
                     make_state(owner=(0, 0, 1), armies=(4, 3, 2), n=3, pacts=[uncollected]),
                     [event("pact_broken", {"pact_id": 0, "by": 0, "victim": 1, "terms": terms, "why": "attack"})])


def test_check_invariants_handles_game_started_and_unknown_events():
    game = types.SimpleNamespace(state=make_state(armies=(2, 3)))
    simulate.check_invariants({}, [event("game_started", {"armies": [2, 3]})], game)
    with pytest.raises(AssertionError):
        assert_check(make_state(armies=(3, 3)), make_state(armies=(4, 3)), [event("mystery", {"armies": 1})])


def test_cli_with_stubbed_engine(monkeypatch, tmp_path):
    if sys.modules.get("pactbreaker.engine"):
        pytest.skip("real engine present")
    settings_mod = types.ModuleType("pactbreaker.settings")
    settings_mod.make = lambda preset="standard", **changes: Settings(**changes)
    worldmap_mod = types.ModuleType("pactbreaker.worldmap")
    worldmap_mod.small_map = lambda: make_world(2)

    class FakeDice:
        @classmethod
        def fresh(cls):
            return cls()

    dice_mod = types.ModuleType("pactbreaker.dice")
    dice_mod.SecretDice = FakeDice
    engine_mod = types.ModuleType("pactbreaker.engine")
    engine_mod.Game = types.SimpleNamespace(new=lambda *a, **k: FakeGame())
    for name, module in [("pactbreaker.settings", settings_mod), ("pactbreaker.worldmap", worldmap_mod),
                         ("pactbreaker.dice", dice_mod), ("pactbreaker.engine", engine_mod)]:
        monkeypatch.setitem(sys.modules, name, module)
    out = tmp_path / "out.json"
    argv = ["--games", "2", "--bots", "greedy,pacifist", "--players", "2", "--json", str(out), "--seed", "1"]
    assert simulate.main(argv) == 0
    payload = json.loads(out.read_text())
    assert len(payload["results"]) == 2 and sum(payload["wins"].values()) == 2
