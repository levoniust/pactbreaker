"""Tests for pactbreaker.views: the visibility wall, hand-computed facts, and odd inputs."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pactbreaker.model import GameState, Pact, Phase, Player, Settings, Territory, Turn, WorldMap, Region
from pactbreaker.views import events_for, facts, spectator, view

# A ring of 4 territories: 0-1-2-3-0, two regions (0: 0,1 | 1: 2,3).
WORLD = WorldMap(
    name="test ring",
    territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(4)),
    regions=(Region(0, "north", 1), Region(1, "south", 1)),
    edges=((0, 1), (1, 2), (2, 3), (3, 0)),
)


class FakeDice:
    def fingerprint(self) -> str:
        return "f" * 64


class FakeGame:
    """The engine is built at the same time; this stands in for Game."""

    def __init__(self, state: GameState):
        self.state = state
        self.dice = FakeDice()
        self.events: list[dict] = []

    def attacks(self, seat: int) -> list[dict]:
        return []


def make_state(players: int = 3, **kw) -> GameState:
    owner = [0, 0, 1, 2][:players]
    if len(owner) < 4:
        owner = owner + [None] * (4 - len(owner))
    return GameState(
        settings=Settings(),
        world=WORLD,
        players=[Player(seat=i, name=f"P{i}", reserve=0) for i in range(players)],
        order=list(range(players)),
        owner=owner,
        armies=[3, 2, 4, 1],
        turn=Turn(seat=0, armies_due=5),
        phase=Phase.REINFORCE,
        **kw,
    )


def event(no: int, etype: str, data: dict, visible_to: list[int] | None = None) -> dict:
    return {"no": no, "round": 1, "turn_no": 0, "seat": 0, "type": etype, "visible_to": visible_to, "data": data}


def pact(pid: int, a: int, b: int, secret: bool, kind: str = "ceasefire") -> Pact:
    return Pact(
        id=pid, a=a, b=b,
        terms={"kind": kind, "rounds": 2, "secret": secret, "stakes": {"0": 1}, "sweeteners": {}},
        signed_round=1, last_round=3,
    )


# --- the visibility wall ---------------------------------------------------

def test_private_message_marker_only_to_both_parties():
    g = FakeGame(make_state(3))
    g.events.append(event(1, "message", {"id": 1, "from": 0, "to": 1, "text": "MKPRIV-wolf"}, [0, 1]))
    g.events.append(event(2, "talked", {"from": 0, "to": 1}))
    assert "MKPRIV-wolf" in json.dumps(view(g, 0))
    assert "MKPRIV-wolf" in json.dumps(view(g, 1))
    for seat in (2,):
        assert "MKPRIV-wolf" not in json.dumps(view(g, seat))
    # everyone knows talk happened, nobody else knows the content
    assert any(e["type"] == "talked" for e in view(g, 2)["events"])
    assert len(events_for(g.events, 2)) == 1


def test_public_message_marker_to_everyone():
    g = FakeGame(make_state(3))
    g.events.append(event(1, "message", {"id": 1, "from": 0, "to": "all", "text": "MKPUBLIC-hello"}, None))
    for seat in (0, 1, 2):
        assert "MKPUBLIC-hello" in json.dumps(view(g, seat))


def test_secret_pact_terms_only_to_parties():
    g = FakeGame(make_state(3))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    g.state.pacts[0].terms["marker"] = "MKPACT-secretterm"
    assert "MKPACT-secretterm" in json.dumps(view(g, 0))
    assert "MKPACT-secretterm" in json.dumps(view(g, 1))
    assert "MKPACT-secretterm" not in json.dumps(view(g, 2))
    assert len(view(g, 2)["pacts"]) == 0
    assert len(view(g, 0)["pacts"]) == 1
    assert "stakes" in view(g, 0)["pacts"][0]  # stakes are the parties' business only


def test_public_pact_visible_to_all_without_stakes_for_outsiders():
    g = FakeGame(make_state(3))
    g.state.pacts.append(pact(0, 0, 1, secret=False))
    g.state.pacts[0].terms["marker"] = "MKPACT-public"
    for seat in (0, 1, 2):
        assert "MKPACT-public" in json.dumps(view(g, seat))
    assert "stakes" not in view(g, 2)["pacts"][0]
    assert "stakes" in view(g, 0)["pacts"][0]


def test_open_offer_terms_only_to_the_two_seats():
    g = FakeGame(make_state(3))
    g.state.turn.open = [
        {"id": 1, "kind": "offer", "from": 0, "to": 1, "public": False, "text": None,
         "terms": {"marker": "MKOFFER-terms"}, "sources": []},
    ]
    assert "MKOFFER-terms" in json.dumps(view(g, 0))
    assert "MKOFFER-terms" in json.dumps(view(g, 1))
    assert "MKOFFER-terms" not in json.dumps(view(g, 2))
    assert "open" not in view(g, 2)["turn"]


def test_private_numbers_stay_private():
    g = FakeGame(make_state(3))
    g.state.players[0].reserve = 777777
    g.state.turn.armies_due = 434343
    v2 = view(g, 2)
    assert "reserve" not in v2["players"][0] and "reserve" not in v2["players"][1]
    assert v2["players"][2]["reserve"] == 0  # one's own reserve is visible
    assert "armies_due" not in v2["turn"]  # not this seat's turn
    assert view(g, 0)["players"][0]["reserve"] == 777777
    assert spectator(g)["players"][0]["reserve"] == 777777


def test_reserved_armies_only_for_owner_and_spectator():
    g = FakeGame(make_state(2))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    g.state.pacts[0].stakes = {0: [[0, 2]]}
    g.state.pacts[0].collected = False
    assert view(g, 0)["territories"][0]["reserved"] == 2
    assert "reserved" not in view(g, 1)["territories"][0]  # not seat 1's land
    assert spectator(g)["territories"][0]["reserved"] == 2


def test_spectator_sees_everything_but_the_dice_key():
    g = FakeGame(make_state(3))
    g.events.append(event(1, "message", {"id": 1, "from": 0, "to": 1, "text": "MKPRIV-wolf"}, [0, 1]))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    spec = spectator(g)
    blob = json.dumps(spec)
    assert "MKPRIV-wolf" in blob
    assert spec["dice"]["fingerprint"] == "f" * 64
    assert "key" not in spec["dice"]
    assert len(spec["events"]) == 1
    assert len(spec["pacts"]) == 1


def test_events_for_rules():
    evs = [
        event(1, "roll", {"x": 1}, None),
        event(2, "message", {"text": "p"}, [0, 2]),
        event(3, "pact_conflict", {"pact_ids": []}, [1]),
    ]
    assert [e["no"] for e in events_for(evs, 0)] == [1, 2]
    assert [e["no"] for e in events_for(evs, 1)] == [1, 3]
    assert [e["no"] for e in events_for(evs, None)] == [1, 2, 3]
    assert events_for([], 0) == []


def test_views_are_json_ready_and_round_trip():
    g = FakeGame(make_state(3))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    g.events.append(event(1, "message", {"id": 1, "from": 0, "to": 1, "text": "hi"}, [0, 1]))
    for seat in (0, 1, 2):
        again = json.loads(json.dumps(view(g, seat)))
        assert again == json.loads(json.dumps(view(g, seat)))
    assert json.loads(json.dumps(spectator(g)))["round"] == 1


# --- facts -------------------------------------------------------------------

def test_facts_hand_computed():
    g = FakeGame(make_state(3))
    f0 = facts(g, 0)
    # seat 0 owns 0 (3 armies) and 1 (2 armies); only 1 borders stronger foreign land (2, seat 1, 4 armies)
    assert f0["threats"] == [
        {"territory": 1, "enemy": 2, "enemy_seat": 1, "gap": 2, "enemy_armies": 4, "own_armies": 2}
    ]
    assert f0["regions"] == [{"region": 0, "owned": 2, "size": 2, "missing": 0}]
    assert f0["armies_due"] == 5  # seat 0 is active
    assert facts(g, 1)["armies_due"] == 0  # seat 1 is not
    assert f0["next_loss"] == 2 and f0["final_plague_round"] == 30
    assert f0["real_try"]["needed"] == pytest.approx(0.5 * f0["real_try"]["best_chance"])
    assert f0["pacts"] == []


def test_facts_own_pacts_and_no_leaks():
    g = FakeGame(make_state(3))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    p = g.state.pacts[0]
    p.stakes = {0: [[0, 1]], 1: [[2, 1]]}
    p.sweeteners = {1: [[3, 1]]}
    f0 = facts(g, 0)
    assert f0["pacts"] == [{
        "pact_id": 0, "partner": 1, "kind": "ceasefire", "secret": True, "last_round": 3,
        "stakes": [[0, 1]], "sweeteners": [],
    }]
    assert "MKPACT" not in json.dumps(facts(g, 2))
    assert facts(g, 2)["pacts"] == []
    f1 = facts(g, 1)
    assert f1["pacts"][0]["stakes"] == [[2, 1]] and f1["pacts"][0]["sweeteners"] == [[3, 1]]


def test_facts_work_without_engine_attacks():
    g = FakeGame(make_state(3))
    bare = SimpleNamespace(state=g.state, dice=g.dice, events=[])  # engine not written yet: fall back to the board
    f = facts(bare, 0)
    assert f["attacks"] == [{"from": 1, "to": 2, "free": 1, "defenders": 4, "owner": 1}]


def test_facts_black_death_off():
    g = FakeGame(make_state(2))
    g.state.settings = replace(g.state.settings, black_death=False)
    assert facts(g, 0)["next_loss"] is None
    assert view(g, 0)["players"][0]["next_loss"] is None


# --- odd inputs --------------------------------------------------------------

def test_game_over_and_eliminated_players():
    g = FakeGame(make_state(2))
    g.state.phase = Phase.OVER
    g.state.winner = 0
    g.state.players[1].alive = False
    g.state.players[1].rank = 2
    g.state.players[0].rank = 1
    v = view(g, 0)
    assert v["winner"] == 0 and v["phase"] == "over"
    assert v["players"][1]["alive"] is False and v["players"][1]["rank"] == 2


def test_empty_game_and_no_events():
    g = FakeGame(make_state(2))
    assert view(g, 0)["events"] == []
    assert spectator(g)["events"] == []
    assert facts(g, 0)["threats"] == []


def test_two_player_game_all_seats():
    g = FakeGame(make_state(2))
    for seat in (0, 1):
        blob = json.dumps(view(g, seat))
        json.loads(blob)
    assert view(g, 0)["players"][1]["name"] == "P1"


def test_event_without_visible_to_key_is_public():
    evs = [{"no": 1, "type": "roll", "data": {}}]
    assert events_for(evs, 0) == evs
    assert events_for(evs, None) == evs


def test_out_of_range_seat_gets_an_outsider_view():
    g = FakeGame(make_state(2))
    v = view(g, 99)
    assert v["seat"] == 99
    assert all("reserve" not in p for p in v["players"])
    assert v["pacts"] == []


def test_pact_broken_event_reaches_everyone_even_for_secret_pacts():
    g = FakeGame(make_state(3))
    g.state.pacts.append(pact(0, 0, 1, secret=True))
    g.state.pacts[0].status = "broken"
    g.state.pacts[0].broken_by = 0
    g.events.append(event(1, "pact_broken", {"pact_id": 0, "by": 0, "victim": 1, "why": "attack"}, None))
    for seat in (0, 1, 2):
        assert any(e["type"] == "pact_broken" for e in view(g, seat)["events"])


# --- property: the wall holds ------------------------------------------------

MARKERS = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=6, max_size=10)


@st.composite
def leaky_game(draw):
    n = draw(st.integers(2, 4))
    g = FakeGame(make_state(n))
    # private events with markers (unique per event so the check cannot collide)
    for i in range(draw(st.integers(0, 5))):
        marker = f"MKE{i}{draw(MARKERS)}"
        who = draw(st.lists(st.integers(0, n - 1), unique=True)) or None
        g.events.append(event(i, "message", {"id": i, "text": marker}, who))
    # secret pacts with markers in their terms
    for i in range(draw(st.integers(0, 3))):
        a, b = draw(st.tuples(st.integers(0, n - 1), st.integers(0, n - 1)).filter(lambda ab: ab[0] != ab[1]))
        marker = f"MKP{i}{draw(MARKERS)}"
        p = pact(i, a, b, secret=True)
        p.terms["marker"] = marker
        g.state.pacts.append(p)
    return g, n


@given(leaky_game())
@settings(max_examples=60)
def test_neverLeaks(g_and_n):
    g, n = g_and_n
    blob = json.dumps(spectator(g))
    for seat in range(n):
        v = json.dumps(view(g, seat))
        for e in g.events:
            marker = e["data"]["text"]
            allowed = e["visible_to"] is None or seat in e["visible_to"]
            assert (marker in v) == allowed, (marker, seat, e["visible_to"])
        for p in g.state.pacts:
            marker = p.terms["marker"]
            assert (marker in v) == (seat in (p.a, p.b))
    # and the spectator sees every marker
    for e in g.events:
        assert e["data"]["text"] in blob