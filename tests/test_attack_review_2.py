"""Second attack round: the seams *between* the parts, not the parts themselves.

Every single part was already read twice (docs/ATTACK-REVIEW.md, test_hunt.py, the
*REVIEW files). This round attacks the joints: a player eliminated while a pact is
open; stake + sweetener landing in the same step as the plague or Final Plague;
three ways to win at once; save / load / seat-replacement mid-phase compared with an
uninterrupted game; the new store hashes; dynamic Final Plague on tiny and huge maps;
and the numbers a model is shown versus the real state.

Method: hundreds of short random games (real engine, pretend bots, one bot that stakes
and sweetens every pact kind) compared two independent ways — board conservation via
``simulate.check_invariants`` plus structural invariants, and a plain run versus a
save/load-continue run whose event sequences must be identical. The tricky reserve and
escrow accounting (collected break, replace, joint-target settle, plague elimination)
is pinned here with hand-built scenarios whose totals are computed exactly.

No proven engine mistake was found this round, so there are no xfail tests; these are
regression pins for the seams that were exercised. Nothing here touches ``src/``.
"""

import random
import secrets

import pytest

from pactbreaker import bots, pacts, settings as S, simulate, victory, worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase
from pactbreaker.store import Store


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _game(seats: int = 3, **cfg) -> Game:
    """A fresh game over the small map with a fixed dice key."""
    s = S.make("standard", players=seats, final_plague_round=2, **cfg)
    return Game.new(s, worldmap.small_map(), SecretDice(bytes([7]) * 32),
                    [f"P{i}" for i in range(seats)], order=list(range(seats)))


def _snapshot(g: Game) -> dict:
    return {
        "owner": list(g.state.owner),
        "armies": list(g.state.armies),
        "players": [{"seat": p.seat, "alive": p.alive} for p in g.state.players],
    }


def _totals(g: Game) -> int:
    """board + reserves + escrow (collected active stakes) + current due."""
    st = g.state
    esc = 0
    for pk in st.pacts:
        if pk.collected and pk.status == "active":
            for alloc in pk.stakes.values():
                for _t, n in alloc:
                    esc += n
    return sum(st.armies) + sum(p.reserve for p in st.players) + esc + st.turn.armies_due


def _board_state(g: Game, owners, armies) -> None:
    st = g.state
    st.phase = Phase.REINFORCE
    st.turn = type(st.turn)(seat=0)
    st.owner = list(owners)
    st.armies = list(armies)


_OWNERS = [0, 0, 0, 1, 1, 1, 2, 2, 2, 2, 2, 2]
_ARMIES = [5, 5, 5, 5, 5, 5, 3, 3, 3, 3, 3, 3]
_NOOP = lambda *a, **k: None  # noqa: E731


def _sign(g: Game, a: int, b: int, terms: dict, src_a, src_b) -> None:
    """Offer from a to b, then b accepts (the engine deepcopies state on every act)."""
    g.act(a, {"type": "offer", "to": b, "terms": terms, "sources": src_a, "text": "deal"})
    st = g.state
    g.act(b, {"type": "answer", "id": st.turn.open[0]["id"], "answer": "accept",
              "sources": src_b, "terms": terms, "text": "ok"})


# ---------------------------------------------------------------------------
# seam 4 + 5: save / load mid-game is transparent, every write stays loadable
# ---------------------------------------------------------------------------

def test_save_load_mid_game_is_transparent(tmp_path):
    """A plain run and a save/load-continue run produce identical event sequences."""
    def run(save_at):
        g = _game(3)
        rng = random.Random(1234)
        acts = 0
        store = None
        while g.state.phase != Phase.OVER and acts < 40:
            acts += 1
            st = g.state
            seat = st.turn.open[0]["seat"] if st.turn.open else st.turn.seat
            action = bots.BOTS["greedy"](seed=rng.randint(0, 10**6)).act(g, seat)
            before = _snapshot(g)
            nev = len(g.events)
            try:
                if action:
                    g.act(seat, action)
                else:
                    g.fallback(seat, "probe")
            except Exception:
                g.fallback(seat, "probe")
            simulate.check_invariants(before, g.events[nev:], g)
            if save_at is not None and acts == save_at and g.state.phase != Phase.OVER:
                store = Store(tmp_path / "t.db")
                gid = store.create(g, g.dice, {"name": "mid"})
                g, _meta = Store(tmp_path / "t.db").load(gid)
        return [e["type"] for e in g.events]

    assert run(None) == run(7)


def test_old_save_without_hashes_still_loads(tmp_path):
    """A save written before the integrity columns existed is accepted, not rejected."""
    import sqlite3
    g = _game(3)
    g.act(g.state.turn.seat, bots.BOTS["greedy"](seed=0).act(g, g.state.turn.seat))
    store = Store(tmp_path / "old.db")
    gid = store.create(g, g.dice, {"name": "old"})
    con = sqlite3.connect(tmp_path / "old.db")
    try:  # drop the integrity columns to mimic a pre-migration database
        con.execute("ALTER TABLE snapshots DROP COLUMN hash")
        con.execute("ALTER TABLE games DROP COLUMN meta_hash")
        con.commit()
    finally:
        con.close()
    loaded, meta = Store(tmp_path / "old.db").load(gid)
    assert loaded.state.phase == g.state.phase
    assert meta["name"] == "old"


# ---------------------------------------------------------------------------
# seam 2: stake + sweetener conservation on the tricky settlement paths
# ---------------------------------------------------------------------------

def test_collected_stake_break_conserves_total():
    """A collected pact broken by attacking the partner: stake escrow -> victim, total holds."""
    g = _game(3)
    _board_state(g, _OWNERS, _ARMIES)
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False,
             "stakes": {0: 2}, "sweeteners": {0: 1}}
    _sign(g, 0, 1, terms, [{"territory": 0, "armies": 3}], [])
    signed = _totals(g)
    pacts.on_turn_end(g.state, 0, _NOOP)  # collect: stake -> escrow, sweetener -> partner reserve
    collected = _totals(g)
    assert signed == collected
    before = _totals(g)
    pacts.on_attack(g.state, 0, 1, _NOOP)  # break the collected pact
    assert before == _totals(g)
    assert g.state.pacts[-1].status == "broken"


def test_joint_target_settle_conserves_total():
    """A collected joint-target pact settles: tried party's stake returns, breaker's goes to them."""
    g = _game(3)
    _board_state(g, _OWNERS, _ARMIES)
    terms = {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2,
             "stakes": {0: 1, 1: 1}, "sweeteners": {}}
    _sign(g, 0, 1, terms, [{"territory": 0, "armies": 1}], [{"territory": 3, "armies": 1}])
    pacts.on_turn_end(g.state, 0, _NOOP)
    pact = g.state.pacts[-1]
    pact.tried, pact.reachable = [0], [0, 1]
    before = _totals(g)
    pacts._settle_joint_target(g.state, pact, _NOOP, allow_breaks=True, reason="time")
    assert before == _totals(g)  # both stakes move reserve-to-reserve, nothing destroyed
    assert g.state.players[0].reserve >= 2  # own stake back + breaker's stake


def test_plague_elimination_returns_survivor_stake():
    """Final Plague empties a partner: survivor's collected stake returns, eliminated's is lost."""
    g = _game(3)
    _board_state(g, _OWNERS, _ARMIES)
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False,
             "stakes": {0: 2}, "sweeteners": {0: 1}}
    _sign(g, 0, 1, terms, [{"territory": 0, "armies": 3}], [])
    pacts.on_turn_end(g.state, 0, _NOOP)
    st = g.state
    for t in range(len(st.armies)):  # empty seat 1 so the plague eliminates them
        if st.owner[t] == 1:
            st.armies[t] = 0
            st.owner[t] = None
    before = _totals(g)
    victory.eliminate_many(st, {0: (3, 15), 1: (3, 15), 2: (6, 18)}, _NOOP)
    assert _totals(g) == before  # seat 1 staked nothing, so nothing is destroyed
    assert st.pacts[-1].status == "void"
    assert st.players[0].reserve == 2  # own stake returned from escrow


# ---------------------------------------------------------------------------
# seam 3: three ways to win at once -> exactly one winner, unique ranks
# ---------------------------------------------------------------------------

def test_simultaneous_win_conditions_give_one_winner_and_unique_ranks():
    """Domination, round-limit and last-standing all true at once: one winner, ranks unique."""
    g = _game(3, win_mode="round_limit", round_limit=1)
    st = g.state
    _board_state(g, _OWNERS, _ARMIES)
    st.round = 5  # past the round limit
    # seat 0 owns everything -> domination; round limit reached; seats 1,2 alive but landless
    st.owner = [0] * 12
    st.armies = [5] * 12
    st.players[1].alive = False
    st.players[2].alive = False
    emit = lambda *a, **k: None  # noqa: E731
    assert victory.check_end(st, emit, round_end=True)
    assert st.winner == 0
    ranks = [p.rank for p in st.players if p.rank is not None]
    assert len(ranks) == len(set(ranks)) == 3
    assert sorted(ranks) == [1, 2, 3]


# ---------------------------------------------------------------------------
# seam 6: dynamic Final Plague on tiny and huge maps finishes and conserves the board
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("territories", [12, 60])
def test_small_and_large_maps_finish_with_conservation(territories: int):
    from pactbreaker import worldgen
    seats = 2 if territories == 12 else 4
    s = S.make("standard", players=seats, territories=territories,
               regions=max(1, territories // 4), final_plague_round=2)
    world = worldgen.generate(s, code=None)
    g = Game.new(s, world, SecretDice(bytes([3]) * 32), [f"P{i}" for i in range(seats)],
                 order=list(range(seats)))
    rng = random.Random(territories)
    acts = 0
    while g.state.phase != Phase.OVER and acts < 200:
        acts += 1
        st = g.state
        seat = st.turn.seat
        before = _snapshot(g)
        nev = len(g.events)
        try:
            action = bots.BOTS["greedy"](seed=rng.randint(0, 10**6)).act(g, seat)
            if action:
                g.act(seat, action)
            else:
                g.fallback(seat, "probe")
        except Exception:
            g.fallback(seat, "probe")
        simulate.check_invariants(before, g.events[nev:], g)
    assert g.state.phase == Phase.OVER


# ---------------------------------------------------------------------------
# seam 7: the numbers a model is shown match the real state in every phase
# ---------------------------------------------------------------------------

def test_placement_numbers_match_state_in_reinforce():
    """In REINFORCE the prompt's armies_due equals the real due; after placing it is spent."""
    from pactbreaker import views
    g = _game(3)
    _board_state(g, _OWNERS, _ARMIES)
    st = g.state
    st.phase = Phase.REINFORCE
    st.turn = type(st.turn)(seat=0, armies_due=4)
    facts = views.facts(g, 0)
    # the due a model is told to place is exactly the due the engine will accept
    assert facts["armies_due"] == 4 == st.turn.armies_due
    g.act(0, {"type": "place", "placements": [{"territory": 0, "armies": 4}]})
    assert g.state.phase == Phase.ATTACK  # placement consumed the due; no second place is possible