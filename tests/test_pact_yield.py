"""Pact yield: extra reinforcement armies for active public ceasefires.

Hand-computed from the rule in docs/PLAN.md ("Pact yield"): at reinforcement
a player gets `pact_yield` per distinct partner with an active public
ceasefire signed in an earlier round, still in force, partner alive, and
only while more than two players live. Secret ceasefires give nothing.
"""
import copy

import pytest
from hypothesis import given, settings as hypo_settings
from hypothesis import strategies as st

from pactbreaker import bots, pacts, plague, settings as settings_mod, views
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game, reinforcement
from pactbreaker.llm import protocol
from pactbreaker.model import GameState, Pact, Phase, Player, Region, Settings, Territory, Turn, WorldMap
from pactbreaker.worldmap import small_map


def make_state(*, yield_=2, round=2, players=4, alive=None):
    world = WorldMap(
        name="test",
        territories=tuple(Territory(i, str(i), 0, float(i * 10), 0.0) for i in range(6)),
        regions=(Region(0, "r", 2),),
        edges=((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (0, 5)),
    )
    state = GameState(
        settings=Settings(players=players, pact_yield=yield_),
        world=world,
        players=[Player(i, f"P{i}") for i in range(players)],
        order=list(range(players)),
        owner=[0, 0, 1, 1, 2, 3],
        armies=[5, 3, 4, 4, 4, 4],
        turn=Turn(seat=0),
        round=round,
    )
    for seat, is_alive in (alive or {}).items():
        state.players[seat].alive = is_alive
    return state


def pact(*, pid=1, a=0, b=1, kind="ceasefire", secret=False, signed=1, last=4, status="active"):
    return Pact(id=pid, a=a, b=b,
                terms={"kind": kind, "rounds": 3, "secret": secret, "stakes": {}, "sweeteners": {}},
                signed_round=signed, last_round=last, status=status)


def emit(type_, data, visible_to=None):  # noqa: A002 - contract name
    pass


# --- settings -----------------------------------------------------------

def test_default_and_spec():
    assert Settings().pact_yield == 0
    spec = settings_mod.SPECS["pact_yield"]
    assert (spec.group, spec.kind, spec.default, spec.minimum, spec.maximum) == ("Politics", "int", 0, 0, 3)
    assert "Secret ceasefires give no extra armies" in spec.help
    assert settings_mod.make("standard", pact_yield=3).pact_yield == 3
    for name in settings_mod.PRESETS:
        assert settings_mod.make(name).pact_yield == 0


@pytest.mark.parametrize("bad", [-1, 4, 100, True, 1.5, "2", None])
def test_check_rejects_bad_pact_yield(bad):
    assert any("pact_yield" in p for p in settings_mod.check(Settings(pact_yield=bad)))


@pytest.mark.parametrize("good", [0, 1, 2, 3])
def test_check_accepts_pact_yield_range(good):
    assert settings_mod.check(Settings(pact_yield=good)) == []


# --- ceasefire_yield: the qualifying rules ------------------------------

def test_no_pacts_no_yield():
    assert pacts.ceasefire_yield(make_state(), 0) == 0
    assert pacts.ceasefire_yield(make_state(yield_=0), 0) == 0


def test_public_earlier_round_pays_per_partner():
    state = make_state(yield_=2, round=2)
    state.pacts.append(pact(b=1))
    state.pacts.append(pact(pid=2, b=2, signed=1))
    assert pacts.ceasefire_yield(state, 0) == 4  # 2 partners x 2
    assert pacts.ceasefire_yield(state, 1) == 2
    assert pacts.ceasefire_yield(state, 3) == 0


def test_same_round_signing_pays_nothing_yet():
    state = make_state(yield_=2, round=1)
    state.pacts.append(pact(signed=1, last=4))
    assert pacts.ceasefire_yield(state, 0) == 0  # sign just before own turn: no trick
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 2


def test_duplicate_pacts_with_same_partner_count_once():
    state = make_state(yield_=3, round=2)
    state.pacts.extend([pact(pid=1, b=1), pact(pid=2, b=1), pact(pid=3, b=1)])
    assert pacts.ceasefire_yield(state, 0) == 3


def test_secret_broken_ended_void_and_expired_pay_nothing():
    for kw in ({"secret": True}, {"status": "broken"}, {"status": "ended"}, {"status": "void"},
               {"signed": 1, "last": 1}):
        state = make_state(yield_=2, round=2)
        state.pacts.append(pact(**kw))
        assert pacts.ceasefire_yield(state, 0) == 0, kw
    state = make_state(yield_=2, round=4)  # round == last_round still pays
    state.pacts.append(pact(signed=1, last=4))
    assert pacts.ceasefire_yield(state, 0) == 2


@pytest.mark.parametrize("kind", ["shared_border", "joint_target", "end_pact"])
def test_only_ceasefires_pay(kind):
    state = make_state(yield_=2, round=2)
    state.pacts.append(pact(kind=kind))
    assert pacts.ceasefire_yield(state, 0) == 0


def test_dead_partner_and_last_two_pay_nothing():
    state = make_state(yield_=2, round=2, alive={1: False})
    state.pacts.append(pact(b=1))
    assert pacts.ceasefire_yield(state, 0) == 0
    state = make_state(yield_=2, round=2, alive={2: False, 3: False})  # only 0 and 1 live
    state.pacts.append(pact(b=1))
    assert pacts.ceasefire_yield(state, 0) == 0


@pytest.mark.parametrize("seat", ["0", None, True, 99, -1, 1.0])
def test_odd_seats_pay_nothing_without_raising(seat):
    state = make_state(yield_=2, round=2)
    state.pacts.append(pact())
    assert pacts.ceasefire_yield(state, seat) == 0


@pytest.mark.parametrize("bad", [True, -1, 4, 1.5, "2", None])
def test_invalid_pact_yield_setting_pays_nothing(bad):
    state = make_state(round=2)
    state.settings = Settings(players=4, pact_yield=bad)
    state.pacts.append(pact())
    assert pacts.ceasefire_yield(state, 0) == 0
    assert reinforcement(state, 0) == 3  # hand-computed base: 2 territories -> min 3, no region bonus


def test_reinforcement_adds_yield_only():
    state = make_state(yield_=2, round=2)
    state.pacts.append(pact())
    assert reinforcement(state, 0) == 5  # base 3 + 2
    state.players[0].reserve = 10
    assert reinforcement(state, 0) == 5  # reserve is added by the turn start, not here


# --- tricks through the real pact functions ------------------------------

def _sign_handshake(state, a, b, rounds=2, secret=False):
    return pacts.sign(state, a, b, {"kind": "ceasefire", "rounds": rounds, "secret": secret,
                                    "stakes": {}, "sweeteners": {}}, [], [], emit)


def test_sign_end_and_resign_cannot_double_collect():
    state = make_state(yield_=2, round=1)
    _sign_handshake(state, 0, 1)
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 2
    pacts.end_early(state, state.pacts[0].id, emit)
    assert pacts.ceasefire_yield(state, 0) == 0  # ended: nothing from that moment on
    _sign_handshake(state, 0, 1)  # re-signed in round 2
    assert pacts.ceasefire_yield(state, 0) == 0  # same round: no instant yield
    state.round = 3
    assert pacts.ceasefire_yield(state, 0) == 2  # the new pact, once, in a later round


def test_break_and_replace_pay_only_the_current_pact():
    state = make_state(yield_=2, round=1)
    _sign_handshake(state, 0, 1)
    state.round = 2
    pacts.on_attack(state, 0, 1, emit)  # break by attacking the partner
    assert pacts.ceasefire_yield(state, 0) == 0
    _sign_handshake(state, 0, 1)  # replacement in round 2
    assert pacts.ceasefire_yield(state, 0) == 0
    assert len([p for p in state.pacts if p.status == "active"]) == 1
    state.round = 3
    assert pacts.ceasefire_yield(state, 0) == 2


def test_secret_signed_pact_never_pays():
    state = make_state(yield_=3, round=1)
    _sign_handshake(state, 0, 1, secret=True)
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 0


def test_many_partners_and_other_kinds():
    state = make_state(yield_=1, round=1)
    _sign_handshake(state, 0, 1)
    _sign_handshake(state, 0, 2)
    pacts.sign(state, 0, 3, {"kind": "shared_border", "rounds": 2, "secret": False,
                             "stakes": {}, "sweeteners": {}, "max_armies": 9, "borders": [0]},
               [], [], emit)
    state.round = 2
    assert pacts.ceasefire_yield(state, 0) == 2  # two ceasefire partners; shared_border adds nothing


@hypo_settings(max_examples=40, deadline=None)
@given(per=st.integers(0, 3), round_now=st.integers(1, 6), signed=st.integers(0, 6),
       last=st.integers(0, 6), secret=st.booleans(), status=st.sampled_from(["active", "ended", "broken", "void"]),
       partner_alive=st.booleans())
def test_yield_never_exceeds_one_per_partner(per, round_now, signed, last, secret, status, partner_alive):
    state = make_state(yield_=per, round=round_now, alive={1: partner_alive})
    state.pacts.append(pact(signed=signed, last=last, secret=secret, status=status))
    got = pacts.ceasefire_yield(state, 0)
    assert 0 <= got <= per
    if secret or status != "active" or signed >= round_now or last < round_now or not partner_alive:
        assert got == 0


# --- a whole game: turn_started, facts, view, threats, prompt -----------

def _play_offer_game(yield_, secret=False):
    """3 players, order 0,1,2. Seat 0 signs a public/secret ceasefire with 1 in round 1."""
    game = Game.new(Settings(players=3, territories=12, regions=3, pact_yield=yield_), small_map(),
                    SecretDice(b"K" * 32), ["A", "B", "C"], order=[0, 1, 2],
                    owner=[0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2])
    for seat in (0, 1, 2):  # placement: due 4 each (1 per territory, hand-computed)
        assert game.state.turn.armies_due == 4
        game.act(seat, {"type": "place", "placements": [{"territory": seat * 4, "armies": 4}]})
    game.act(0, {"type": "offer", "to": 1,
                 "terms": {"kind": "ceasefire", "rounds": 3, "secret": secret, "stakes": {}, "sweeteners": {}},
                 "sources": []})
    talk_id = game.state.turn.open[0]["id"]
    game.act(1, {"type": "answer", "id": talk_id, "answer": "accept", "sources": []})
    game.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 5}]})  # base 5, no yield yet
    game.act(0, {"type": "end_turn"})
    for seat in (1, 2):
        game.act(seat, {"type": "place", "placements": [{"territory": seat * 4, "armies": 5}]})
        game.act(seat, {"type": "end_turn"})
    return game


def test_turn_started_facts_view_and_prompt_in_round_two():
    game = _play_offer_game(yield_=2)
    assert game.state.round == 2 and game.state.turn.seat == 0
    started = [e for e in game.events if e["type"] == "turn_started"]
    assert [e["data"]["armies_due"] for e in started[:4]] == [4, 4, 4, 5]
    assert started[-1]["data"]["armies_due"] == 7  # base 5 + 2 yield
    assert started[-1]["data"]["best_chance"] == plague.best_chance(game.state, 0, 7)
    assert views.view(game, 0)["turn"]["armies_due"] == 7
    f = views.facts(game, 0)
    assert f["armies_due"] == 7 and f["ceasefire_yield"] == 2
    assert "Of these 7 armies, 2 from ceasefires." in protocol.request(views.view(game, 0), f, "turn", [])
    text = protocol.instructions(Settings(players=3, pact_yield=2))
    assert "2 extra armies at the start of their turn" in text and "a secret ceasefire gives no extra armies" in text
    base = _play_offer_game(yield_=0)
    assert base.events[-1]["data"]["armies_due"] == 5  # same game, no yield: pre-change behaviour


def test_secret_pact_does_not_move_the_public_number():
    game = _play_offer_game(yield_=2, secret=True)
    assert game.events[-1]["data"]["armies_due"] == 5  # others cannot tell from the reinforcement size
    f = views.facts(game, 0)
    assert f["armies_due"] == 5 and f["ceasefire_yield"] == 0
    assert "Of these 5 armies, 0 from ceasefires." in protocol.request(views.view(game, 0), f, "turn", [])


def test_yield_zero_leaves_facts_and_prompt_untouched():
    game = _play_offer_game(yield_=0)
    f = views.facts(game, 0)
    assert "ceasefire_yield" not in f
    assert "from ceasefires" not in protocol.request(views.view(game, 0), f, "turn", [])
    assert "from ceasefires" not in protocol.instructions(Settings(players=3))
    assert protocol.instructions({"pact_yield": 4}) == protocol.instructions({})
    assert protocol.instructions({"pact_yield": True}) == protocol.instructions({})


def test_save_roundtrip_keeps_pact_yield():
    game = _play_offer_game(yield_=2)
    restored = Game.from_dict(game.to_dict(), game.dice)
    assert restored.state.settings.pact_yield == 2
    assert restored.state.turn.armies_due == 7


# --- bots: only defender and opportunist value the yield ----------------

class _FakeGame:
    def __init__(self, state):
        self.state = state
        self.events = []


def _bot_state(yield_, open_entries=None):
    return GameState(settings=Settings(players=2, pact_yield=yield_), world=small_map(),
                     players=[Player(0, "A"), Player(1, "B")], order=[0, 1],
                     owner=[0, 0, 1, 1],
                     armies=[3, 3, 3, 3],
                     turn=Turn(seat=1, armies_due=2, open=list(open_entries or [])), phase=Phase.REINFORCE)


def test_opportunist_accepts_yield_ceasefire_only_when_yield_on():
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}
    entry = {"id": 1, "kind": "offer", "from": 0, "to": 1, "terms": terms}
    assert bots.OpportunistBot().act(_FakeGame(_bot_state(2, [entry])), 1)["answer"] == "accept"
    assert bots.OpportunistBot().act(_FakeGame(_bot_state(0, [entry])), 1)["answer"] == "refuse"
    secret = {**terms, "secret": True}
    assert bots.OpportunistBot().act(_FakeGame(_bot_state(2, [{**entry, "terms": secret}])), 1)["answer"] == "refuse"
    pricey = {**terms, "stakes": {"0": 0, "1": 7}}  # 7 > 2 x 3 rounds of yield
    assert bots.OpportunistBot().act(_FakeGame(_bot_state(2, [{**entry, "terms": pricey}])), 1)["answer"] == "refuse"


def test_defender_accepts_staked_yield_ceasefire_only_when_yield_on():
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 0, "1": 4}, "sweeteners": {}}
    entry = {"id": 2, "kind": "offer", "from": 0, "to": 1, "terms": terms}
    assert bots.DefenderBot().act(_FakeGame(_bot_state(2, [entry])), 1)["answer"] == "accept"
    assert bots.DefenderBot().act(_FakeGame(_bot_state(0, [entry])), 1)["answer"] == "refuse"


def test_defender_and_opportunist_offer_only_with_yield():
    for cls in (bots.DefenderBot, bots.OpportunistBot):
        state = _bot_state(2)
        state.turn.seat = 0
        assert cls().act(_FakeGame(state), 0)["type"] == "offer"
        state = _bot_state(0)
        state.turn.seat = 0
        assert cls().act(_FakeGame(state), 0)["type"] == "place"  # unchanged behaviour at yield 0
    assert bots.GreedyBot().act(_FakeGame(_bot_state(2)), 0)["type"] == "place"  # others unchanged


def test_other_bots_do_not_change_at_yield_two():
    # Greedy still takes the handshake it always took; pacifist still never offers.
    entry = {"id": 3, "kind": "offer", "from": 0, "to": 1,
             "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}}
    assert bots.GreedyBot().act(_FakeGame(_bot_state(2, [entry])), 1)["answer"] == "accept"
    assert bots.PacifistBot().act(_FakeGame(_bot_state(2, [entry])), 1)["answer"] == "accept"
