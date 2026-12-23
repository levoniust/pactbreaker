"""Tests for pactbreaker.pacts, hand-computed from docs/CONTRACTS.md and docs/PLAN.md."""

import copy

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pactbreaker import pacts
from pactbreaker.model import GameState, Player, Region, RuleError, Settings, Territory, Turn, WorldMap


def make_state(**overrides):
    world = WorldMap(
        name="test",
        territories=tuple(Territory(i, str(i), 0, float(i * 10), 0.0) for i in range(6)),
        regions=(Region(0, "r", 2),),
        edges=((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (0, 5)),
    )
    state = GameState(
        settings=overrides.pop("settings", Settings()),
        world=world,
        players=[Player(i, f"P{i}") for i in range(4)],
        order=[0, 1, 2, 3],
        owner=overrides.pop("owner", [0, 0, 1, 1, 2, 3]),
        armies=overrides.pop("armies", [5, 3, 4, 4, 4, 4]),
        turn=Turn(seat=overrides.pop("turn_seat", 0)),
        round=overrides.pop("round", 1),
    )
    for key, value in overrides.items():
        setattr(state, key, value)
    return state


def collector():
    events = []

    def emit(type_, data, visible_to=None):
        events.append((type_, copy.deepcopy(data), visible_to))

    return events, emit


def by_type(events, type_):
    return [data for t, data, _v in events if t == type_]


def visible(events, type_):
    return [(data, v) for t, data, v in events if t == type_]


def ceasefire(**kw):
    terms = {
        "kind": "ceasefire",
        "rounds": 2,
        "secret": False,
        "stakes": {"0": 2, "1": 1},
        "sweeteners": {"0": 0, "1": 1},
    }
    terms.update(kw)
    return terms


def sign_ceasefire(state, emit, terms=None):
    return pacts.sign(
        state,
        0,
        1,
        terms or ceasefire(),
        [{"territory": 0, "armies": 2}],
        [{"territory": 2, "armies": 2}],
        emit,
    )


# --- check_terms -----------------------------------------------------------


def test_check_terms_normalises_string_keys_and_missing_seats():
    terms = {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {"0": 4}, "sweeteners": {}}
    original = copy.deepcopy(terms)
    assert pacts.check_terms(make_state(), terms, 0, 2) == {
        "kind": "ceasefire",
        "rounds": 3,
        "secret": True,
        "stakes": {0: 4, 2: 0},
        "sweeteners": {0: 0, 2: 0},
    }
    assert terms == original


@pytest.mark.parametrize(
    "terms",
    [
        None,
        [],
        {},
        {"kind": "alliance", "rounds": 1},
        {"kind": "ceasefire"},
        {"kind": "ceasefire", "rounds": 0},
        {"kind": "ceasefire", "rounds": -1},
        {"kind": "ceasefire", "rounds": 1.5},
        {"kind": "ceasefire", "rounds": True},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"0": -1}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 1.0}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"x": 1}},
        {"kind": "ceasefire", "rounds": 1, "stakes": {"3": 1}},  # third seat
        {"kind": "ceasefire", "rounds": 1, "target": 2},  # field of another kind
        {"kind": "ceasefire", "rounds": 1, "secret": "yes"},
    ],
)
def test_check_terms_rejects_bad_terms(terms):
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(), terms, 0, 1)


def test_check_terms_rejects_same_or_dead_seats():
    state = make_state()
    state.players[1].alive = False
    with pytest.raises(RuleError):
        pacts.check_terms(state, ceasefire(), 0, 0)
    with pytest.raises(RuleError):
        pacts.check_terms(state, ceasefire(), 0, 1)
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(), ceasefire(), 0, 99)


def test_check_terms_setting_limits():
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(settings=Settings(secret_pacts=False)), ceasefire(secret=True), 0, 1)
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(settings=Settings(max_stake=1)), ceasefire(), 0, 1)  # seat 0 stakes 2
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(settings=Settings(stakes=False)), ceasefire(), 0, 1)
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(settings=Settings(sweeteners=False)), ceasefire(), 0, 1)
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(settings=Settings(pacts=False)), ceasefire(), 0, 1)


def test_shared_border_valid_and_invalid():
    state = make_state()  # 0-1 adjacent; owner: 0,0,1,1,2,3
    good = {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [1, 2]}
    assert pacts.check_terms(state, good, 0, 1)["borders"] == [1, 2]
    for bad in [
        {**good, "max_armies": 0},
        {**good, "borders": []},
        {**good, "borders": [1, 1]},
        {**good, "borders": [4]},  # owned by seat 2
        {**good, "borders": [5]},  # owned by seat 3
        {**good, "borders": [99]},
        {**good, "borders": [1, 99]},
    ]:
        with pytest.raises(RuleError):
            pacts.check_terms(state, bad, 0, 1)


def test_shared_border_requires_adjacency_to_other():
    # Territory 0 is owned by 0 and adjacent to 1 (owned by 0) and 5 (seat 3): not adjacent to seat 1.
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(), {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [0]}, 0, 1)


def test_joint_target_must_be_third_living_seat():
    assert pacts.check_terms(make_state(), {"kind": "joint_target", "rounds": 1, "target": 2}, 0, 1)["target"] == 2
    for target in (0, 1, 99, "2", True):
        with pytest.raises(RuleError):
            pacts.check_terms(make_state(), {"kind": "joint_target", "rounds": 1, "target": target}, 0, 1)
    state = make_state()
    state.players[2].alive = False
    with pytest.raises(RuleError):
        pacts.check_terms(state, {"kind": "joint_target", "rounds": 1, "target": 2}, 0, 1)


def test_check_terms_end_pact():
    state = make_state()
    _ev, emit = collector()
    pact = sign_ceasefire(state, emit)
    assert pacts.check_terms(state, {"kind": "end_pact", "pact_id": pact.id}, 1, 0)["kind"] == "end_pact"
    for bad in (
        {"kind": "end_pact", "pact_id": 99},
        {"kind": "end_pact", "pact_id": pact.id, "rounds": 1},
        {"kind": "end_pact", "pact_id": pact.id, "stakes": {"0": 1}},
        {"kind": "end_pact", "pact_id": True},
    ):
        with pytest.raises(RuleError):
            pacts.check_terms(state, bad, 0, 1)
    with pytest.raises(RuleError):
        pacts.check_terms(state, {"kind": "end_pact", "pact_id": pact.id}, 0, 2)


# --- check_sources ---------------------------------------------------------


def test_check_sources_fills_stake_first_in_given_order():
    terms = {"kind": "ceasefire", "rounds": 1, "stakes": {0: 3}, "sweeteners": {0: 2}}
    assert pacts.check_sources(
        make_state(armies=[6, 6, 4, 4, 4, 4]), 0, terms, [{"territory": 0, "armies": 2}, {"territory": 1, "armies": 3}]
    ) == ([[0, 2], [1, 1]], [[1, 2]])


def test_check_sources_merges_duplicate_territories_and_accepts_string_keys():
    terms = {"kind": "ceasefire", "rounds": 1, "stakes": {"0": 2}, "sweeteners": {}}
    assert pacts.check_sources(
        make_state(), 0, terms, [{"territory": 0, "armies": 1}, {"territory": 0, "armies": 1}]
    ) == ([[0, 2]], [])


@pytest.mark.parametrize(
    "sources",
    [
        None,
        [{"territory": 2, "armies": 2}],  # not owned by seat 0
        [{"territory": 0, "armies": 1}],  # total != stake+sweetener
        [{"territory": 0, "armies": 3}],  # total != due (2) for ceasefire()
        [{"territory": 0, "armies": 0}],
        [{"territory": 0, "armies": -1}],
        [{"territory": 0, "armies": 1.0}],
        [{"territory": 0, "armies": True}],
        [{"territory": 99, "armies": 1}],
        [{"territory": 0}],
        ["0:2"],
    ],
)
def test_check_sources_rejects_bad_sources(sources):
    with pytest.raises(RuleError):
        pacts.check_sources(make_state(), 0, ceasefire(), sources)


def test_check_sources_keeps_one_army_besides_reservations():
    # Territory 0 has 3 armies; staking 2 leaves 1, staking 3 would leave 0.
    with pytest.raises(RuleError):
        pacts.check_sources(
            make_state(armies=[3, 3, 4, 4, 4, 4]),
            0,
            {"kind": "ceasefire", "rounds": 1, "stakes": {0: 3}},
            [{"territory": 0, "armies": 3}],
        )


def test_second_pact_cannot_promise_already_reserved_armies():
    state = make_state()
    _ev, emit = collector()
    sign_ceasefire(state, emit)  # reserves 2 on territory 0
    assert state.reserved(0) == 2
    # Only 5 - 2 reserved - 1 must stay = 2 more can be promised.
    pacts.check_sources(state, 0, {"kind": "ceasefire", "rounds": 1, "stakes": {0: 2}}, [{"territory": 0, "armies": 2}])
    with pytest.raises(RuleError):
        pacts.check_sources(
            state, 0, {"kind": "ceasefire", "rounds": 1, "stakes": {0: 3}}, [{"territory": 0, "armies": 3}]
        )


# --- sign ------------------------------------------------------------------


def test_sign_creates_pact_reserves_and_emits_publicly():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    assert (pact.id, pact.a, pact.b, pact.signed_round, pact.last_round, pact.collected) == (0, 0, 1, 1, 3, False)
    assert pact.stakes == {0: [[0, 2]], 1: [[2, 1]]}
    assert pact.sweeteners == {0: [], 1: [[2, 1]]}
    assert state.reserved(0) == 2 and state.free_armies(0) == 2  # 5 - max(1, 2+1)
    assert by_type(events, "pact_signed")[0]["pact_id"] == 0
    assert visible(events, "pact_signed")[0][1] is None
    assert not by_type(events, "pact_conflict")


def test_sign_secret_pact_visible_to_both_only():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit, ceasefire(secret=True))
    assert visible(events, "pact_signed")[0][1] == [0, 1]


def test_sign_is_atomic_when_second_sources_are_bad():
    state = make_state()
    events, emit = collector()
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], [{"territory": 0, "armies": 2}], emit)
    assert state.pacts == [] and events == [] and state.armies == [5, 3, 4, 4, 4, 4]


def test_sign_conflict_ceasefire_then_joint_target_against_partner():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit)  # 0-1 ceasefire
    events.clear()
    pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 1, "target": 1}, [], [], emit)
    # Only seat 0 promised to attack its ceasefire partner 1; seat 2 has no such pact.
    assert [(d["pact_ids"], v) for d, v in visible(events, "pact_conflict")] == [([p.id for p in state.pacts], [0])]


def test_sign_conflict_joint_target_then_ceasefire():
    state = make_state()
    events, emit = collector()
    pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 1, "target": 1}, [], [], emit)
    events.clear()
    sign_ceasefire(state, emit)  # 0-1 ceasefire, but 0 promised to attack 1
    assert [(d["pact_ids"], v) for d, v in visible(events, "pact_conflict")] == [([p.id for p in state.pacts], [0])]


def test_no_conflict_joint_target_against_a_third_player():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit)
    events.clear()
    pacts.sign(state, 0, 2, {"kind": "joint_target", "rounds": 1, "target": 3}, [], [], emit)
    assert not by_type(events, "pact_conflict")


def test_sign_end_pact_delegates_to_end_early():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)
    events.clear()
    ended = pacts.sign(state, 1, 0, {"kind": "end_pact", "pact_id": pact.id}, [], [], emit)
    assert ended.status == "ended" and by_type(events, "pact_ended")[0]["reason"] == "agreed"


# --- on_attack -------------------------------------------------------------


def test_on_attack_breaks_uncollected_ceasefire_and_gives_victim_everything():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)  # 0 stakes 2, 1 stakes 1 + sweetener 1 (reserved, on board)
    events.clear()
    pacts.on_attack(state, 0, 1, emit)
    assert pact.status == "broken" and pact.broken_by == 0
    assert state.players[0].pacts_broken == 1
    # Breaker's stake (2) + sweetener (0) leave territory 0 and go to victim 1's reserve.
    assert state.armies[0] == 3 and state.players[1].reserve == 2
    # Victim's reservation is lifted: its armies stay, free again.
    assert state.armies[2] == 4 and state.reserved(2) == 0
    broken = by_type(events, "pact_broken")
    assert broken[0]["why"] == "attack" and visible(events, "pact_broken")[0][1] is None


def test_on_attack_breaks_collected_ceasefire_with_both_stakes():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)  # sweetener of 1 (1) already went to 0
    assert state.players[0].reserve == 1 and state.armies == [3, 3, 2, 4, 4, 4]
    events.clear()
    pacts.on_attack(state, 1, 0, emit)
    assert pact.status == "broken" and state.armies == [3, 3, 2, 4, 4, 4]
    # Both stakes (1 + 2) go to victim 0; the sweetener is not credited twice.
    assert state.players[0].reserve == 1 + 3 and state.players[1].reserve == 0


def test_on_attack_is_idempotent_and_ignores_other_kinds():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit)
    pacts.on_attack(state, 0, 1, emit)
    snapshot = [(p.reserve, p.pacts_broken) for p in state.players]
    pacts.on_attack(state, 0, 1, emit)  # already broken: no double payment
    assert [(p.reserve, p.pacts_broken) for p in state.players] == snapshot
    events.clear()
    pacts.on_attack(state, 0, 3, emit)
    assert not events


def test_on_attack_breaks_shared_border_never():
    state = make_state()
    events, emit = collector()
    pact = pacts.sign(
        state, 0, 1, {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [1, 2]}, [], [], emit
    )
    pacts.on_attack(state, 0, 1, emit)
    assert pact.status == "active"


# --- on_turn_end: collection and shared_border -----------------------------


def test_on_turn_end_collects_both_parties_at_signers_turn_end():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    events.clear()
    pacts.on_turn_end(state, 0, emit)
    assert pact.collected and state.armies == [3, 3, 2, 4, 4, 4]
    assert state.players[0].reserve == 1  # only seat 1's sweetener; stakes are held
    assert state.players[1].reserve == 0
    assert [d["seat"] for d in by_type(events, "armies_left")] == [0, 1]
    pacts.on_turn_end(state, 0, emit)  # second call: no double collection
    assert state.armies == [3, 3, 2, 4, 4, 4] and state.players[0].reserve == 1


def test_on_turn_end_shared_border_violation_breaks_before_collection():
    state = make_state(armies=[5, 3, 3, 4, 4, 4])  # territory 1 (seat 0) at 3 > max 2
    events, emit = collector()
    pact = pacts.sign(
        state,
        0,
        1,
        {
            "kind": "shared_border",
            "rounds": 1,
            "max_armies": 2,
            "borders": [1, 2],
            "stakes": {"0": 1, "1": 1},
            "sweeteners": {},
        },
        [{"territory": 0, "armies": 1}],
        [{"territory": 2, "armies": 1}],
        emit,
    )
    events.clear()
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "broken" and pact.broken_by == 0 and state.players[0].pacts_broken == 1
    assert state.armies[0] == 4 and state.players[1].reserve == 1  # breaker's stake to victim
    assert state.armies[2] == 3 and state.reserved(2) == 0  # victim's stake lifted, kept on board


def test_on_turn_end_shared_border_only_checks_that_seat_and_not_lost_land():
    state = make_state(armies=[5, 3, 4, 4, 4, 4])  # territory 2 (seat 1) at 4 > max 2, territory 1 also over
    events, emit = collector()
    pact = pacts.sign(
        state, 0, 1, {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [1, 2]}, [], [], emit
    )
    pacts.on_turn_end(state, 1, emit)  # seat 1's turn: seat 1's own territory 2 is over
    assert pact.status == "broken" and pact.broken_by == 1


def test_on_turn_end_shared_border_lost_territory_does_not_count():
    state = make_state(armies=[5, 3, 4, 4, 4, 4])
    events, emit = collector()
    pact = pacts.sign(
        state, 0, 1, {"kind": "shared_border", "rounds": 1, "max_armies": 2, "borders": [1, 2]}, [], [], emit
    )
    state.owner[1] = 2  # seat 0 lost it before the end of its turn
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "active"


# --- on_round_end ----------------------------------------------------------


def test_on_round_end_expiry_returns_collected_stakes_and_credits_both():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)
    events.clear()
    pacts.on_round_end(state, emit)  # round 1 < last_round 3
    assert pact.status == "active"
    state.round = 3
    pacts.on_round_end(state, emit)
    assert pact.status == "ended"
    assert state.players[0].reserve == 1 + 2 and state.players[1].reserve == 1
    assert all(p.pacts_kept == 1 for p in state.players[:2])
    assert by_type(events, "pact_ended")[0] == {"pact_id": 0, "reason": "time", "kept": [0, 1]}
    snapshot = [(p.reserve, p.pacts_kept) for p in state.players]
    pacts.on_round_end(state, emit)  # idempotent
    assert [(p.reserve, p.pacts_kept) for p in state.players] == snapshot


def test_on_round_end_uncollected_expiry_lifts_only():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    state.round = 3
    pacts.on_round_end(state, emit)
    assert pact.status == "ended" and state.armies == [5, 3, 4, 4, 4, 4]
    assert state.reserved(0) == 0 and state.players[0].reserve == 0 and state.players[0].pacts_kept == 1


def make_joint_target(state, emit, *, tried=(), reachable=(), collected=True, stakes=None):
    stakes = stakes or {0: 2, 1: 1}
    pact = pacts.sign(
        state,
        0,
        1,
        {"kind": "joint_target", "rounds": 2, "target": 2, "stakes": stakes, "sweeteners": {}},
        [{"territory": 0, "armies": 2}] if stakes.get(0) else [],
        [{"territory": 2, "armies": 1}] if stakes.get(1) else [],
        emit,
    )
    if collected:
        pacts.on_turn_end(state, 0, emit)
    pact.tried, pact.reachable = list(tried), list(reachable)
    return pact


def test_joint_target_one_tried_one_reachable_breaker():
    state = make_state()
    events, emit = collector()
    pact = make_joint_target(state, emit, tried=[0], reachable=[0, 1])
    events.clear()
    state.round = 3
    pacts.on_round_end(state, emit)
    assert pact.status == "broken"
    assert state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 1
    # Tried seat keeps its own stake (2) and gets the breaker's stake (1).
    assert state.players[0].reserve == 3 and state.players[1].reserve == 0
    assert by_type(events, "pact_ended")[0]["kept"] == [0]


def test_joint_target_both_tried_both_kept():
    state = make_state()
    _ev, emit = collector()
    make_joint_target(state, emit, tried=[0, 1], reachable=[0, 1])
    state.round = 3
    pacts.on_round_end(state, emit)
    assert [(p.reserve, p.pacts_kept) for p in state.players[:2]] == [(2, 1), (1, 1)]


def test_joint_target_both_break_both_stakes_destroyed():
    state = make_state()
    _ev, emit = collector()
    make_joint_target(state, emit, tried=[], reachable=[0, 1])
    state.round = 3
    pacts.on_round_end(state, emit)
    assert [(p.reserve, p.pacts_broken) for p in state.players[:2]] == [(0, 1), (0, 1)]


def test_joint_target_neither_reachable_is_neutral():
    state = make_state()
    _ev, emit = collector()
    make_joint_target(state, emit, tried=[], reachable=[])
    state.round = 3
    pacts.on_round_end(state, emit)
    assert [(p.reserve, p.pacts_kept, p.pacts_broken) for p in state.players[:2]] == [(2, 0, 0), (1, 0, 0)]


# --- on_eliminated / on_last_two / end_early -------------------------------


def test_on_eliminated_voids_pact_and_returns_only_partners_stake():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)
    events.clear()
    pacts.on_eliminated(state, 1, emit)
    assert pact.status == "void"
    assert state.players[0].reserve == 1 + 2  # sweetener (already) + own stake back; dead seat's stake destroyed
    assert state.players[1].reserve == 0
    assert by_type(events, "pact_ended")[0]["reason"] == "eliminated"
    pacts.on_eliminated(state, 1, emit)  # idempotent
    assert state.players[0].reserve == 3


def test_on_eliminated_uncollected_lifts_partner_reservation_only():
    state = make_state()
    _ev, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_eliminated(state, 1, emit)
    assert pact.status == "void" and state.armies == [5, 3, 4, 4, 4, 4]
    assert state.reserved(0) == 0 and state.players[0].reserve == 0


def test_on_eliminated_target_settles_joint_target_without_breaks():
    state = make_state()
    events, emit = collector()
    pact = make_joint_target(state, emit, tried=[0], reachable=[0, 1])
    events.clear()
    pacts.on_eliminated(state, 2, emit)
    assert pact.status == "ended" and state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 0
    assert [(p.reserve) for p in state.players[:2]] == [2, 1]  # every stake returns to its owner
    assert by_type(events, "pact_ended")[0] == {"pact_id": 0, "reason": "eliminated", "kept": [0]}


def test_on_last_two_ends_all_and_returns_stakes_without_kept_credit():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)
    events.clear()
    pacts.on_last_two(state, emit)
    assert pact.status == "ended" and state.players[0].reserve == 1 + 2 and state.players[1].reserve == 1
    assert all(p.pacts_kept == 0 for p in state.players)
    assert by_type(events, "pact_ended")[0]["reason"] == "last_two"


def test_end_early_returns_stakes_and_rejects_repeats():
    state = make_state()
    events, emit = collector()
    pact = sign_ceasefire(state, emit)
    pacts.on_turn_end(state, 0, emit)
    pacts.end_early(state, pact.id, emit)
    assert pact.status == "ended" and state.players[0].reserve == 3 and state.players[1].reserve == 1
    assert all(p.pacts_kept == 0 for p in state.players)
    with pytest.raises(RuleError):
        pacts.end_early(state, pact.id, emit)
    with pytest.raises(RuleError):
        pacts.end_early(state, 99, emit)
    assert state.players[0].reserve == 3  # failed calls changed nothing


def test_pact_ended_visibility_follows_secret():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit, ceasefire(secret=True))
    pacts.on_turn_end(state, 0, emit)
    events.clear()
    state.round = 3
    pacts.on_round_end(state, emit)
    assert visible(events, "pact_ended")[0][1] == [0, 1]


def test_same_armies_cannot_be_promised_twice_in_one_turn():
    state = make_state()
    events, emit = collector()
    sign_ceasefire(state, emit)  # reserves 2 on territory 0, 1+1 on territory 2
    before = (len(state.pacts), len(events), state.armies.copy())
    with pytest.raises(RuleError):
        pacts.sign(
            state,
            0,
            2,
            {"kind": "ceasefire", "rounds": 1, "stakes": {0: 3}, "sweeteners": {}},
            [{"territory": 0, "armies": 3}],
            [],
            emit,
        )
    assert (len(state.pacts), len(events), state.armies) == before


def test_sign_does_not_alias_the_callers_terms():
    state = make_state()
    _ev, emit = collector()
    terms = ceasefire()
    pact = sign_ceasefire(state, emit, terms)
    terms["stakes"]["0"] = 99
    assert pact.terms["stakes"] == {0: 2, 1: 1}


def test_on_turn_end_never_takes_more_than_is_on_the_board():
    state = make_state()
    _ev, emit = collector()
    pact = sign_ceasefire(state, emit)
    state.armies[0] = 1  # battle losses dropped it below the 2 reserved
    pacts.on_turn_end(state, 0, emit)
    assert pact.collected and all(n >= 0 for n in state.armies)


def test_shared_border_violation_at_first_turn_end_breaks_before_collection():
    state = make_state(armies=[5, 3, 4, 4, 4, 4])
    events, emit = collector()
    pact = pacts.sign(
        state,
        0,
        1,
        {
            "kind": "shared_border",
            "rounds": 1,
            "max_armies": 2,
            "borders": [1, 2],
            "stakes": {"0": 1, "1": 1},
            "sweeteners": {},
        },
        [{"territory": 0, "armies": 1}],
        [{"territory": 2, "armies": 1}],
        emit,
    )
    pacts.on_turn_end(state, 0, emit)  # territory 1 is at 3 > 2, so the check breaks it before collection
    assert pact.status == "broken" and pact.broken_by == 0
    # Uncollected break: only the breaker's stake (1) goes to the victim.
    assert state.players[1].reserve == 1 and state.armies[0] == 4 and state.armies[2] == 4


def test_collected_shared_border_violation_gives_both_stakes_to_victim():
    state = make_state(armies=[5, 2, 2, 4, 4, 4])
    _ev, emit = collector()
    pact = pacts.sign(
        state,
        0,
        1,
        {
            "kind": "shared_border",
            "rounds": 3,
            "max_armies": 2,
            "borders": [1, 2],
            "stakes": {"0": 1, "1": 1},
            "sweeteners": {},
        },
        [{"territory": 0, "armies": 1}],
        [{"territory": 2, "armies": 1}],
        emit,
    )
    pacts.on_turn_end(state, 0, emit)
    assert pact.collected
    state.armies[1] = 5  # reinforced over the limit after collection
    pacts.on_turn_end(state, 0, emit)
    assert pact.status == "broken" and state.players[1].reserve == 2 and state.armies[1] == 5


def test_on_round_end_settles_even_when_called_late():
    state = make_state()
    _ev, emit = collector()
    pact = sign_ceasefire(state, emit)
    state.round = 99
    pacts.on_round_end(state, emit)
    assert pact.status == "ended"


def test_emit_may_be_none():
    state = make_state()
    pact = sign_ceasefire(state, None)
    pacts.on_turn_end(state, 0, None)
    assert pact.collected
    pacts.on_attack(state, 0, 1, None)
    assert pact.status == "broken"


def test_joint_target_uncollected_expiry_takes_breakers_armies():
    state = make_state()
    _ev, emit = collector()
    pact = make_joint_target(state, emit, tried=[0], reachable=[0, 1], collected=False)
    assert not pact.collected
    state.round = 3
    pacts.on_round_end(state, emit)
    assert pact.status == "broken"
    assert state.players[0].pacts_kept == 1 and state.players[1].pacts_broken == 1
    # Breaker's stake leaves territory 2 and goes to the tried partner; tried seat's stake is lifted.
    assert state.armies[2] == 3 and state.players[0].reserve == 1 and state.players[1].reserve == 0


# --- properties ------------------------------------------------------------


@settings(max_examples=80, deadline=None)
@given(
    stake=st.integers(0, 5),
    sweet=st.integers(0, 5),
    first=st.integers(1, 6),
    second=st.integers(1, 6),
)
def test_check_sources_split_always_matches_dues(stake, sweet, first, second):
    terms = {"kind": "ceasefire", "rounds": 1, "stakes": {0: stake}, "sweeteners": {0: sweet}}
    sources = [{"territory": 0, "armies": first}, {"territory": 1, "armies": second}]
    state = make_state(armies=[10, 10, 4, 4, 4, 4])
    if first + second != stake + sweet:
        with pytest.raises(RuleError):
            pacts.check_sources(state, 0, terms, sources)
        return
    stake_out, sweet_out = pacts.check_sources(state, 0, terms, sources)
    assert sum(n for _t, n in stake_out) == stake
    assert sum(n for _t, n in sweet_out) == sweet


@settings(max_examples=50, deadline=None)
@given(amounts=st.dictionaries(st.sampled_from(["0", "1", 0, 1]), st.integers(0, 4), max_size=2))
def test_check_terms_normalisation_is_idempotent(amounts):
    # Duplicate-after-normalisation keys (e.g. both "0" and 0) are rejected, not silently summed.
    normalised_keys = [int(k) if isinstance(k, str) else k for k in amounts]
    if len(set(normalised_keys)) != len(normalised_keys):
        with pytest.raises(RuleError):
            pacts.check_terms(make_state(), {"kind": "ceasefire", "rounds": 1, "stakes": amounts}, 0, 1)
        return
    normalised = pacts.check_terms(make_state(), {"kind": "ceasefire", "rounds": 1, "stakes": amounts}, 0, 1)
    again = pacts.check_terms(make_state(), normalised, 0, 1)
    assert again == normalised


def test_collecting_never_empties_a_territory_worn_down_by_fighting():
    state, (events, emit) = make_state(), collector()
    pact = sign_ceasefire(state, emit)
    state.armies[2] = 2  # seat 1 promised two armies from here, then lost most of the others in battle
    pacts.on_turn_end(state, 0, emit)
    assert (state.owner[2], state.armies[2]) == (1, 1)
    assert pact.stakes[1] == [[2, 1]] and pact.sweeteners[1] == []  # the stake is filled first
    assert state.players[0].reserve == 0


@pytest.mark.parametrize("key", ["\u00b2", "--1", "-", "", " 1", "1" * 50, None, 1.0, True])
def test_odd_seat_keys_are_refused(key):
    with pytest.raises(RuleError):
        pacts.check_terms(make_state(), ceasefire(stakes={key: 1}), 0, 1)


# -- one active pact of each kind per pair ------------------------------------------


def free(kind="ceasefire", **kw):
    return {"kind": kind, "rounds": 2, "secret": False, "stakes": {}, "sweeteners": {}, **kw}


def test_a_new_ceasefire_replaces_the_old_one_and_counts_once():
    state = make_state()
    events, emit = collector()
    for rounds in (2, 3, 4, 5):  # seen in the first real game: four ceasefires side by side, four times credit
        pacts.sign(state, 0, 1, free(rounds=rounds), [], [], emit)
    assert [p.status for p in state.pacts] == ["ended"] * 3 + ["active"]
    assert [(d["reason"], d["kept"]) for d in by_type(events, "pact_ended")] == [("replaced", [])] * 3
    assert state.pacts[-1].last_round == 6
    for state.round in range(1, 7):
        pacts.on_round_end(state, emit)
    assert [p.pacts_kept for p in state.players] == [1, 1, 0, 0]


def test_the_order_of_the_partners_does_not_matter_and_others_are_untouched():
    state = make_state()
    _events, emit = collector()
    pacts.sign(state, 0, 1, free(), [], [], emit)
    pacts.sign(state, 0, 2, free(), [], [], emit)
    pacts.sign(state, 0, 1, free("joint_target", target=3), [], [], emit)
    pacts.sign(state, 1, 0, free(), [], [], emit)
    assert [p.status for p in state.pacts] == ["ended", "active", "active", "active"]


def test_replacing_returns_the_stakes_and_attacking_breaks_only_one_pact():
    state = make_state()
    events, emit = collector()
    pacts.sign(state, 0, 1, free(stakes={"0": 2, "1": 1}), [{"territory": 0, "armies": 2}],
               [{"territory": 2, "armies": 1}], emit)
    pacts.on_turn_end(state, 0, emit)
    assert (state.armies[0], state.armies[2]) == (3, 3)
    pacts.sign(state, 0, 1, free(), [], [], emit)
    assert [p.reserve for p in state.players[:2]] == [2, 1]
    pacts.on_attack(state, 0, 1, emit)
    assert len(by_type(events, "pact_broken")) == 1 and state.players[0].pacts_broken == 1


def test_an_agreed_gift_cannot_be_extended_away():
    state = make_state()
    _events, emit = collector()
    pacts.sign(state, 0, 1, free(sweeteners={"0": 2, "1": 0}, stakes={"0": 1, "1": 0}),
               [{"territory": 0, "armies": 3}], [], emit)
    pacts.sign(state, 0, 1, free(rounds=4), [], [], emit)  # in the same turn, before the armies were collected
    assert state.armies[0] == 3 and state.players[1].reserve == 2  # gift paid, stake only lifted
    assert state.reserved(0) == 0
    pacts.on_turn_end(state, 0, emit)
    assert state.armies[0] == 3 and [p.reserve for p in state.players[:2]] == [0, 2]


def test_a_refused_new_pact_leaves_the_old_one_alone():
    state = make_state()
    events, emit = collector()
    pacts.sign(state, 0, 1, free(), [], [], emit)
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        pacts.sign(state, 0, 1, free(stakes={"0": 99, "1": 0}), [{"territory": 0, "armies": 99}], [], emit)
    assert state == before and len(events) == 1


@pytest.mark.parametrize(("old_secret", "new_secret", "reason", "seen_by"),
                         [(False, True, "agreed", None), (False, False, "replaced", None), (True, True, "replaced", {0, 1})])
def test_a_secret_successor_of_a_public_pact_is_not_given_away(old_secret, new_secret, reason, seen_by):
    state = make_state()
    events, emit = collector()
    pacts.sign(state, 0, 1, free(secret=old_secret), [], [], emit)
    pacts.sign(state, 0, 1, free(secret=new_secret), [], [], emit)
    data, visible_to = visible(events, "pact_ended")[0]
    assert data["reason"] == reason and (visible_to if visible_to is None else set(visible_to)) == seen_by
