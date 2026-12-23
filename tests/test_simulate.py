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


def test_referee_agrees_with_the_real_pacts_code():
    from pactbreaker import pacts

    for collected in (False, True):
        state = make_state(owner=(0, 0, 1), armies=(4, 3, 3), n=3)
        terms = {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {0: 2, 1: 1}, "sweeteners": {0: 1}}
        pacts.sign(state, 0, 1, terms, [{"territory": 0, "armies": 2}, {"territory": 1, "armies": 1}],
                   [{"territory": 2, "armies": 1}], lambda *a: None)
        events = []

        def emit(type_, data, visible_to=None):
            events.append(event(type_, data))

        if collected:
            before = copy.deepcopy(state)
            pacts.on_turn_end(state, 0, emit)
            assert_check(before, state, events)
            events.clear()
        before = copy.deepcopy(state)
        pacts.on_attack(state, 0, 1, emit)
        assert "pact_broken" in [e["type"] for e in events]
        assert_check(before, state, events)
        if not collected:  # leaving out the reason for missing armies must be noticed
            with pytest.raises(AssertionError):
                assert_check(before, state, [e for e in events if e["type"] != "armies_left"])


def test_check_invariants_handles_game_started_and_unknown_events():
    game = types.SimpleNamespace(state=make_state(armies=(2, 3)))
    simulate.check_invariants({}, [event("game_started", {"armies": [2, 3]})], game)
    with pytest.raises(AssertionError):
        assert_check(make_state(armies=(3, 3)), make_state(armies=(4, 3)), [event("mystery", {"armies": 1})])


def test_cli_with_stubbed_engine(monkeypatch, tmp_path):
    import pactbreaker

    settings_mod = types.ModuleType("pactbreaker.settings")
    settings_mod.make = lambda preset="standard", **changes: Settings(**changes)
    worldmap_mod = types.ModuleType("pactbreaker.worldmap")
    worldmap_mod.small_map = lambda: make_world(2)

    engine_mod = types.ModuleType("pactbreaker.engine")
    engine_mod.Game = types.SimpleNamespace(new=lambda *a, **k: FakeGame())
    for name, module in [("pactbreaker.settings", settings_mod), ("pactbreaker.worldmap", worldmap_mod),
                         ("pactbreaker.engine", engine_mod)]:
        monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(pactbreaker, name.split(".")[1], module, raising=False)
    out = tmp_path / "out.json"
    argv = ["--games", "2", "--bots", "greedy,pacifist", "--players", "2", "--json", str(out), "--seed", "1"]
    assert simulate.main(argv) == 0
    payload = json.loads(out.read_text())
    assert len(payload["results"]) == 2 and sum(payload["wins"].values()) == 2


def test_games_on_random_maps_and_changed_settings(capsys):
    from pactbreaker.simulate import main

    assert main(["--games", "4", "--shape", "mixed", "--set", "territories=18", "--set", "regions=4"]) == 0
    assert "4 games" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--games", "1", "--set", "territories=5"])
