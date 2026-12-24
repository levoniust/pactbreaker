"""Fog of war: a seat only sees the army counts it may know, and no number leaks through any other path.

The rule: everybody always sees WHO owns each land. A seat knows army counts only for its own lands, lands
touching one of its own (borders and sea routes), and lands of a ceasefire / shared-border partner. Everywhere
else the count is hidden (``armies: null``). Knocked-out seats and spectators see everything, a host who watches a game with people nothing.
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pactbreaker import bots as bots_mod
from pactbreaker import views
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import GameState, Pact, Phase, Player, Region, Settings, Territory, Turn, WorldMap
from pactbreaker.settings import make
from pactbreaker.worldmap import small_map

# A ring of 6 lands, each with two neighbours. With owner [0,0,1,1,2,2] seat 0 owns {0,1} and sees {0,1,2,5},
# hiding {3,4}; seat 1 owns {2,3} and hides {0}; seat 2 owns {4,5} and hides {1,2}.
FOG_WORLD = WorldMap(
    name="fog ring",
    territories=tuple(Territory(i, f"T{i}", i // 2, 0.0, 0.0) for i in range(6)),
    regions=(Region(0, "a", 1), Region(1, "b", 1), Region(2, "c", 1)),
    edges=((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 0)),
)

BASE_OWNER = [0, 0, 1, 1, 2, 2]
BASE_ARMIES = [3, 2, 4, 1, 5, 2]


class _Dice:
    def fingerprint(self) -> str:
        return "f" * 64


class _Game:
    """Stands in for engine.Game when only the state, events and dice fingerprint are read."""

    def __init__(self, state: GameState, events: list | None = None):
        self.state = state
        self.dice = _Dice()
        self.events = events if events is not None else []

    def attacks(self, seat: int) -> list:
        return []


def fog_state(fog: bool = True, owner: list | None = None, armies: list | None = None,
              pacts: list | None = None, alive: list | None = None, **kw) -> GameState:
    owner = list(BASE_OWNER if owner is None else owner)
    armies = list(BASE_ARMIES if armies is None else armies)
    players = [Player(seat=i, name=f"P{i}", reserve=0) for i in range(3)]
    if alive is not None:
        for p, a in zip(players, alive):
            p.alive = a
    return GameState(
        settings=Settings(fog=fog),
        world=FOG_WORLD,
        players=players,
        order=[0, 1, 2],
        owner=owner,
        armies=armies,
        turn=Turn(seat=0, armies_due=5),
        phase=Phase.REINFORCE,
        pacts=pacts or [],
        **kw,
    )


def ceasefire(pid: int, a: int, b: int) -> Pact:
    return Pact(id=pid, a=a, b=b, terms={"kind": "ceasefire", "rounds": 2, "secret": False},
                signed_round=1, last_round=3)


def expected_visible(state: GameState, seat: int) -> set:
    """The rule, written out: own lands, lands touching them, and ceasefire / shared-border partners' lands."""
    n = len(state.world.territories)
    seen = {t for t in range(n) if state.owner[t] == seat}
    for t in list(seen):
        seen.update(state.world.neighbours(t))
    for p in state.pacts:
        if p.status == "active" and p.terms.get("kind") in ("ceasefire", "shared_border"):
            other = p.b if p.a == seat else (p.a if p.b == seat else None)
            if other is not None:
                seen.update(t for t in range(n) if state.owner[t] == other)
    return seen


def armies_of(view: dict) -> dict:
    return {t["id"]: t["armies"] for t in view["territories"]}


# --- fog off changes nothing -------------------------------------------------

def test_fog_off_shows_every_army_count():
    g = _Game(fog_state(fog=False))
    for seat in range(3):
        v = views.view(g, seat)
        assert all(isinstance(n, int) for n in armies_of(v).values())
        assert all("clear_to" not in e for e in v["events"])


def test_fog_off_events_have_no_clear_to():
    events = [{"no": 1, "round": 1, "turn_no": 0, "seat": 0, "type": "placed",
               "visible_to": None, "data": {"placements": [{"territory": 0, "armies": 2}]}}]
    g = _Game(fog_state(fog=False), events=events)
    v = views.view(g, 0)
    assert v["events"][0]["data"]["placements"][0]["armies"] == 2
    assert "clear_to" not in v["events"][0]


# --- who sees what ------------------------------------------------------------

def test_fog_on_hides_unseen_counts():
    g = _Game(fog_state(fog=True))
    v0 = views.view(g, 0)
    seen = armies_of(v0)
    assert all(isinstance(seen[t], int) for t in (0, 1, 2, 5))   # own + neighbours
    assert seen[3] is None and seen[4] is None                   # hidden


def test_fog_partners_of_a_pact_are_visible():
    state = fog_state(fog=True, pacts=[ceasefire(1, 0, 1)])
    g = _Game(state)
    v0 = armies_of(views.view(g, 0))
    assert isinstance(v0[3], int)  # seat 1's land 3, partner of seat 0
    # once the pact ends, the partner's lands go dark again
    state.pacts[0].status = "ended"
    assert armies_of(views.view(g, 0))[3] is None


def test_knocked_out_seat_sees_everything():
    g = _Game(fog_state(fog=True, alive=[False, True, True]))
    assert all(isinstance(n, int) for n in armies_of(views.view(g, 0)).values())


def test_spectator_sees_everything():
    g = _Game(fog_state(fog=True))
    assert all(isinstance(n, int) for n in armies_of(views.spectator(g)).values())


def test_a_host_who_only_watches_sees_no_number():
    """Minds are closed: this host may be one of the players, with a second window open."""
    g = _Game(fog_state(fog=True))
    assert set(armies_of(views.view(g, 3)).values()) == {None}
    assert set(armies_of(views.view(g, 99)).values()) == {None}


def test_ownership_change_updates_the_next_view():
    state = fog_state(fog=True)
    g = _Game(state)
    assert armies_of(views.view(g, 0))[3] is None
    state.owner[3] = 0  # seat 0 takes land 3 mid-turn
    assert isinstance(armies_of(views.view(g, 0))[3], int)  # the very next view knows


def test_sea_route_counts_as_touching():
    # 0-2 is a sea route (still an edge, and sea_edges is the part of edges over water): seat 0 sees across it
    world = WorldMap(
        name="sea route",
        territories=tuple(Territory(i, f"T{i}", 0, 0.0, 0.0) for i in range(3)),
        regions=(Region(0, "a", 1),),
        edges=((0, 1), (1, 2), (0, 2)),
        sea_edges=((0, 2),),
    )
    state = GameState(
        settings=Settings(fog=True), world=world,
        players=[Player(seat=i, name=f"P{i}", reserve=0) for i in range(3)],
        order=[0, 1, 2], owner=[0, 1, 2], armies=[2, 3, 4],
        turn=Turn(seat=0, armies_due=0), phase=Phase.REINFORCE,
    )
    seen = armies_of(views.view(_Game(state), 0))
    assert seen[1] is not None  # land border
    assert seen[2] is not None  # sea route


# --- events: same shape for everyone, numbers only for those allowed ------------

def test_clear_to_is_never_exposed():
    g = _Game(fog_state(fog=True))
    for seat in range(3):
        for e in views.view(g, seat)["events"]:
            assert "clear_to" not in e
    for seat in (None, 99):
        v = views.spectator(g) if seat is None else views.view(g, seat)
        for e in v["events"]:
            assert "clear_to" not in e


def test_event_numbers_are_nulled_for_seats_not_allowed():
    events = [{
        "no": 1, "round": 1, "turn_no": 0, "seat": 1, "type": "attack_started", "visible_to": None,
        "data": {"from": 2, "to": 3, "attacker": 1, "defender": 2, "armies": 4, "defenders": 1},
        "clear_to": [1, 2],  # only the two fighters may see the counts
    }]
    g = _Game(fog_state(fog=True), events=events)
    v1 = views.view(g, 1)["events"][0]["data"]
    v0 = views.view(g, 0)["events"][0]["data"]
    assert v1["armies"] == 4 and v1["defenders"] == 1      # fighter sees its own numbers
    assert v0["armies"] is None and v0["defenders"] is None  # bystander gets nulls
    # the event itself stays: same actor, same lands, same count for everybody
    for seat in range(3):
        e = views.view(g, seat)["events"][0]
        assert e["seat"] == 1 and e["data"]["from"] == 2 and e["data"]["to"] == 3


def test_event_structure_is_identical_for_all_seats():
    events = [{"no": 1, "round": 1, "turn_no": 0, "seat": 0, "type": "placed", "visible_to": None,
               "data": {"placements": [{"territory": 0, "armies": 2}]}, "clear_to": [[0]]}]
    g = _Game(fog_state(fog=True), events=events)
    shapes = []
    for seat in range(3):
        e = views.view(g, seat)["events"][0]
        shapes.append((e["type"], e["seat"], e["data"].get("placements") is not None))
    assert shapes == [("placed", 0, True)] * 3
    assert views.view(g, 1)["events"][0]["data"]["placements"][0]["armies"] is None  # not in clear_to
    assert views.view(g, 0)["events"][0]["data"]["placements"][0]["armies"] == 2     # in clear_to


# --- two games differing only in hidden armies must look the same --------------

@pytest.mark.parametrize("seat", [0, 1, 2])
def test_view_is_unchanged_when_only_hidden_armies_differ(seat):
    state = fog_state(fog=True, armies=list(BASE_ARMIES))
    hidden = [t for t in range(6) if t not in expected_visible(state, seat)]
    assert hidden, "the test needs lands hidden from this seat"
    alt = list(BASE_ARMIES)
    for t in hidden:
        alt[t] = BASE_ARMIES[t] + 7
    ga = _Game(fog_state(fog=True, armies=list(BASE_ARMIES)))
    gb = _Game(fog_state(fog=True, armies=alt))
    assert views.view(ga, seat) == views.view(gb, seat)


# --- whole bot games ------------------------------------------------------------

def _drive_to_end(game: Game, bots: dict, max_actions: int = 4000) -> int:
    actions = 0
    while actions < max_actions:
        state = game.state
        if state.phase == Phase.OVER or state.winner is not None:
            break
        waiting = game.awaiting()
        if not waiting:
            break
        seat = waiting[0]["seat"]
        game.act(seat, bots[seat].act(game, seat))
        actions += 1
    return actions


def test_whole_bot_game_leaks_no_hidden_numbers():
    game = Game.new(make("standard", fog=True, players=3), small_map(),
                    SecretDice(key=b"fog".ljust(32, b"\0")), ["A", "B", "C"])
    bots = {s: (bots_mod.BOTS["greedy"] if s == 0 else bots_mod.BOTS["random"])(seed=11 + s) for s in range(3)}
    actions = _drive_to_end(game, bots)
    state = game.state
    assert actions > 0 and (state.phase == Phase.OVER or state.winner is not None), "the bot game should finish"
    for seat in range(3):
        v = views.view(game, seat)
        for e in v["events"]:
            assert "clear_to" not in e
        # a player never sees another player's reserve
        for p in v["players"]:
            if p["seat"] != seat:
                assert "reserve" not in p
        if not state.players[seat].alive:
            assert all(isinstance(n, int) for n in armies_of(v).values())  # knocked out: sees everything
            continue
        vis = expected_visible(state, seat)
        for t in v["territories"]:
            if t["id"] in vis:
                assert isinstance(t["armies"], int)
            else:
                assert t["armies"] is None


def test_fog_off_bot_game_is_unfogged():
    game = Game.new(make("standard", fog=False, players=3), small_map(),
                    SecretDice(key=b"nofog".ljust(32, b"\0")), ["A", "B", "C"])
    bots = {s: bots_mod.BOTS["greedy"](seed=5 + s) for s in range(3)}
    _drive_to_end(game, bots)
    for seat in range(3):
        v = views.view(game, seat)
        assert all(isinstance(n, int) for n in armies_of(v).values())
        assert all("clear_to" not in e for e in v["events"])


# --- hypothesis: the rule holds for any ownership / army layout -----------------

@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.data())
def test_fog_invariants_for_random_layouts(data):
    fog = data.draw(st.booleans())
    owner = data.draw(st.lists(st.sampled_from([0, 1, 2, None]), min_size=6, max_size=6))
    armies = data.draw(st.lists(st.integers(0, 20), min_size=6, max_size=6))
    state = fog_state(fog=fog, owner=owner, armies=armies)
    g = _Game(state)
    for seat in range(3):
        v = views.view(g, seat)
        assert all("clear_to" not in e for e in v["events"])
        vis = expected_visible(state, seat)
        for t in v["territories"]:
            if fog:
                assert (t["armies"] is not None) == (t["id"] in vis)
            else:
                assert isinstance(t["armies"], int)

# --- every event of whole games, checked against the rule written out above ------

FIGHT = {"attack_started": ("armies", "defenders"), "conquered": ("armies",), "moved": ("armies",),
         "attack_ended": ("lost", "killed", "chance", "needed")}


@pytest.mark.parametrize("seed", range(4))
def test_no_event_of_a_game_tells_a_hidden_number(seed, monkeypatch):
    from pactbreaker import engine

    allowed: list[list[set]] = []  # for each marked event: what each seat may see at that moment
    real = engine._fog_clear_to

    def watch(kind, data, state, owners):
        everything = set(range(len(state.armies)))
        # who has no land left is out and sees all; who held a land the plague emptied sees that loss
        plague = kind in ("black_death", "final_plague", "armies_left")
        allowed.append([everything if not p.alive or p.seat not in state.owner else expected_visible(state, p.seat)
                        | {t for t, owner in enumerate(owners) if plague and owner == p.seat} for p in state.players])
        return real(kind, data, state, owners)

    monkeypatch.setattr(engine, "_fog_clear_to", watch)
    game = Game.new(make("standard", fog=True, players=4, final_plague_round=6), small_map(), SecretDice(key=bytes([seed + 1]) * 32), ["A", "B", "C", "D"])
    kinds = ["traitor", "opportunist", "greedy", "defender"]
    bots = {s: bots_mod.BOTS[k](seed=seed + s) for s, k in enumerate(kinds)}
    _drive_to_end(game, bots)
    marked = [e for e in game.events if "clear_to" in e]
    assert len(marked) == len(allowed) > 50
    for seat in (0, 1, 2, 3, 4):  # 4 = the host who watches
        for event, seen in zip(marked, allowed):
            may = seen[seat] if seat < 4 else set()
            shown = views.events_for([event], seat)
            kind, where = event["type"], event["data"]
            if kind == "roll":
                fight_seen = {where["from"], where["to"]} <= may
                assert bool(shown) == fight_seen
                assert not shown or "position" not in shown[0]["data"]  # gaps in it would count the dice of others
                continue
            data = shown[0]["data"]
            if kind in FIGHT:
                if not {where["from"], where["to"]} <= may:
                    assert all(data.get(key) is None for key in FIGHT[kind])
                else:
                    assert data == where
            elif kind == "placed":
                for new, old in zip(data["placements"], where["placements"], strict=True):
                    assert new["armies"] == (old["armies"] if old["territory"] in may else None)
            elif kind == "game_started":
                assert data["armies"] == [n if t in may else None for t, n in enumerate(where["armies"])]
            elif kind == "turn_started":
                assert data["armies_due"] is None or seat == event["seat"] or may == set(range(len(game.state.armies)))
            else:
                assert {t for t, _ in data["territories"]} == {t for t, _ in where["territories"]} & may


def test_prompts_in_the_fog_have_no_none():
    from pactbreaker.llm import protocol

    game = Game.new(make("standard", fog=True, players=3), small_map(), SecretDice(key=b"p" * 32), ["A", "B", "C"])
    bots = {s: bots_mod.BOTS["greedy"](seed=s) for s in range(3)}
    asked = 0
    for _ in range(120):
        waiting = game.awaiting()
        if not waiting or game.state.phase == Phase.OVER:
            break
        seat = waiting[0]["seat"]
        view, facts = views.view(game, seat), views.facts(game, seat)
        kind = "placement" if game.state.round == 0 or game.state.phase == Phase.PLACEMENT else "turn"
        text = str(protocol.request(view, facts, kind, []))
        assert "None" not in text.replace("by None", ""), text[max(0, text.index("None") - 200):][:300]
        asked += 1
        game.act(seat, bots[seat].act(game, seat))
    assert asked > 20


def test_saved_games_never_give_away_the_marks():
    game = Game.new(make("standard", fog=True, players=2), small_map(), SecretDice(key=b"s" * 32), ["A", "B"])
    assert any("clear_to" in e for e in game.events)
    for seat in (None, 0, 1, 2):
        assert "clear_to" not in str(views.events_for(game.events, seat))
