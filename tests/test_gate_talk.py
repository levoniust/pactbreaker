"""The measuring of gate A4 (docs/TALK-TEST.md), checked with bot games."""
from pactbreaker import simulate
from pactbreaker.bots import BOTS

from tests import gate_talk


def _play(seed, names=("greedy", "traitor", "opportunist")):
    game = simulate._build_game(3, seed, seed, "mixed", {})
    bots = [BOTS[n](seed=seed) for n in names]
    for _ in range(3000):
        if game.state.phase == "over":
            break
        seat = game.awaiting()[0]["seat"]
        game.act(seat, bots[seat].act(game, seat))
    return game


def test_measure_agrees_with_the_engine_about_broken_pacts():
    broken = signed = near = 0
    for seed in range(40):
        game = _play(seed)
        near_by = [game.state.world.neighbours(t) for t in range(len(game.state.owner))]
        m = gate_talk.measure(game.events, near_by)
        assert m["wrong"] == []
        broken += sum(e["type"] == "pact_broken" for e in game.events)
        signed += sum(e["type"] == "pact_signed" for e in game.events)
        near += m["chances"]["pact"][0]
        lands = sum(e["type"] == "conquered" and e["data"]["previous_owner"] is not None for e in game.events)
        assert round(m["land"] * m["turns"]) == lands
        assert m["chances"]["free"][1] <= m["chances"]["free"][0]
    assert signed and broken and near


def test_a_missing_or_invented_break_is_found():
    for seed in range(60):
        game = _play(seed)
        kinds = {e["data"]["pact_id"]: e["data"]["terms"]["kind"] for e in game.events if e["type"] == "pact_signed"}
        breaks = [e for e in game.events if e["type"] == "pact_broken" and kinds[e["data"]["pact_id"]] == "ceasefire"]
        if breaks:
            near_by = [game.state.world.neighbours(t) for t in range(len(game.state.owner))]
            without = [e if e is not breaks[0] else {**e, "type": "nothing"} for e in game.events]
            assert gate_talk.measure(without, near_by)["wrong"]
            return
    raise AssertionError("no broken ceasefire in 60 games")


def test_judge_needs_a_real_difference():
    def row(pair, talk, land):
        return {"pair": pair, "talk": talk, "measure": {"land": land, "focus": 0.5, "chances": {"pact": [10, 1], "free": [10, 6]}, "wrong": []}}
    clear = [row(p, t, 0.5 + p % 3 / 50 + (0.0 if t else 0.4)) for p in range(24) for t in (True, False)]
    assert gate_talk.judge(clear)["PASSED"]
    same = [row(p, t, 0.5 + ((p + t) % 2) / 5) for p in range(24) for t in (True, False)]
    assert not gate_talk.judge(same)["PASSED"]
