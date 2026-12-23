import copy
import sys
import types
import unicodedata
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pactbreaker.model import GameState, Phase, Pact, Player, Region, RuleError, Settings, Territory, Turn, WorldMap


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _fake_check_terms(state, terms, a, b):
    if not isinstance(terms, dict):
        raise RuleError("bad_terms", "terms must be a dict")
    out = copy.deepcopy(terms)
    kind = out.get("kind")
    if kind == "end_pact":
        if not _is_int(out.get("pact_id")):
            raise RuleError("bad_terms", "end_pact needs a pact_id")
        return out
    if kind not in ("ceasefire", "shared_border", "joint_target"):
        raise RuleError("bad_terms", f"unknown kind {kind!r}")
    if not _is_int(out.get("rounds")) or out["rounds"] < 1:
        raise RuleError("bad_terms", "rounds must be at least 1")
    for field in ("stakes", "sweeteners"):
        raw = out.get(field, {})
        if not isinstance(raw, dict):
            raise RuleError("bad_terms", f"{field} must be a dict")
        normalised = {}
        for key, value in raw.items():
            try:
                key = int(key)
            except (TypeError, ValueError):
                raise RuleError("bad_terms", "army keys must be seats") from None
            if not _is_int(value) or value < 0:
                raise RuleError("bad_terms", "army amounts must be whole numbers >= 0")
            normalised[key] = value
        for seat in (a, b):
            normalised.setdefault(seat, 0)
        out[field] = normalised
    if kind == "shared_border":
        if not _is_int(out.get("max_armies")) or out["max_armies"] < 1:
            raise RuleError("bad_terms", "shared_border needs max_armies >= 1")
        borders = out.get("borders")
        if not isinstance(borders, list) or not borders or not all(_is_int(t) for t in borders):
            raise RuleError("bad_terms", "shared_border needs borders")
        for tid in borders:
            owner = state.owner[tid]
            if owner not in (a, b):
                raise RuleError("bad_terms", "border territory must be owned by a party")
            other = b if owner == a else a
            if not any(state.owner[n] == other for n in state.world.neighbours(tid)):
                raise RuleError("bad_terms", "border territory must touch the other party")
    if kind == "joint_target":
        target = out.get("target")
        if (not _is_int(target) or target in (a, b) or not 0 <= target < len(state.players)
                or not state.players[target].alive):
            raise RuleError("bad_terms", "joint_target needs a living third seat")
    return out


def _fake_check_sources(state, seat, terms, sources):
    if not isinstance(sources, list):
        raise RuleError("bad_sources", "sources must be a list")
    needed = int(terms.get("stakes", {}).get(seat, 0)) + int(terms.get("sweeteners", {}).get(seat, 0))
    stake, sweetener = [], []
    remaining_stake = int(terms.get("stakes", {}).get(seat, 0))
    for entry in sources:
        if (not isinstance(entry, dict) or not _is_int(entry.get("territory"))
                or not _is_int(entry.get("armies")) or entry["armies"] < 1):
            raise RuleError("bad_sources", "each source needs a territory and armies >= 1")
        tid, armies = entry["territory"], entry["armies"]
        if not 0 <= tid < len(state.owner) or state.owner[tid] != seat:
            raise RuleError("bad_sources", "sources must be the sender's own territories")
        if state.armies[tid] - armies < 1:
            raise RuleError("bad_sources", "at least one army must stay behind")
        take = min(armies, remaining_stake)
        if take:
            stake.append([tid, take])
            remaining_stake -= take
            armies -= take
        if armies:
            sweetener.append([tid, armies])
    if sum(n for _, n in stake) + sum(n for _, n in sweetener) != needed:
        raise RuleError("bad_sources", "sources must match stake plus sweetener")
    return stake, sweetener


def _install_fake_pacts():
    try:
        import pactbreaker.pacts  # noqa: F401
    except ImportError:
        pass
    else:
        return None
    module = types.ModuleType("pactbreaker.pacts")
    module.calls = []

    def check_terms(state, terms, a, b):
        return _fake_check_terms(state, terms, a, b)

    def check_sources(state, seat, terms, sources):
        return _fake_check_sources(state, seat, terms, sources)

    def sign(state, a, b, terms, sources_a, sources_b, emit):
        module.calls.append(("sign", a, b, copy.deepcopy(terms)))
        stake_a, sweet_a = _fake_check_sources(state, a, terms, sources_a)
        stake_b, sweet_b = _fake_check_sources(state, b, terms, sources_b)
        pact = Pact(
            id=len(state.pacts),
            a=a,
            b=b,
            terms=copy.deepcopy(terms),
            signed_round=state.round,
            last_round=state.round + int(terms.get("rounds", 0)),
            stakes={a: stake_a, b: stake_b},
            sweeteners={a: sweet_a, b: sweet_b},
        )
        state.pacts.append(pact)
        emit(
            "pact_signed",
            {"pact_id": pact.id, "a": a, "b": b, "terms": copy.deepcopy(terms)},
            [a, b] if terms.get("secret") else None,
        )
        return pact

    def end_early(state, pact_id, emit):
        module.calls.append(("end_early", pact_id))
        for pact in state.pacts:
            if pact.id == pact_id:
                if pact.status != "active":
                    raise RuleError("unknown_pact", "pact is not active")
                pact.status = "ended"
                emit(
                    "pact_ended",
                    {"pact_id": pact_id, "reason": "agreed", "kept": []},
                    [pact.a, pact.b] if pact.terms.get("secret") else None,
                )
                return
        raise RuleError("unknown_pact", "no such pact")

    module.check_terms = check_terms
    module.check_sources = check_sources
    module.sign = sign
    module.end_early = end_early
    sys.modules["pactbreaker.pacts"] = module
    return module


FAKE_PACTS = _install_fake_pacts()

from pactbreaker import talk  # noqa: E402


class Collector:
    def __init__(self):
        self.events = []

    def __call__(self, kind, data, visible_to):
        self.events.append((kind, copy.deepcopy(data), copy.deepcopy(visible_to)))

    def kinds(self):
        return [kind for kind, _, _ in self.events]

    def find(self, kind):
        return [(data, visible) for event_kind, data, visible in self.events if event_kind == kind]


def make_state(**setting_changes):
    world = WorldMap(
        name="line",
        territories=tuple(
            Territory(i, f"T{i}", i // 2, float(i * 100), 0.0) for i in range(6)
        ),
        regions=tuple(Region(i, f"R{i}", 2) for i in range(3)),
        edges=((0, 1), (1, 2), (2, 3), (3, 4), (4, 5)),
    )
    state = GameState(
        settings=replace(Settings(), **setting_changes) if setting_changes else Settings(),
        world=world,
        players=[Player(seat=i, name=f"P{i}") for i in range(4)],
        order=[0, 1, 2, 3],
        owner=[0, 0, 1, 1, 2, 3],
        armies=[5, 3, 4, 3, 4, 4],
        turn=Turn(seat=0),
        phase=Phase.REINFORCE,
    )
    return state


def ceasefire(stakes=None, sweeteners=None, rounds=3, secret=True):
    return {
        "kind": "ceasefire",
        "rounds": rounds,
        "secret": secret,
        "stakes": stakes if stakes is not None else {"0": 2, "1": 0},
        "sweeteners": sweeteners if sweeteners is not None else {"0": 0, "1": 1},
    }


def test_private_message_open_entry_events_and_reply():
    state, emit = make_state(), Collector()
    talk.send_message(state, 0, 1, "hello", emit)
    assert state.turn.open == [
        {"id": 0, "kind": "message", "from": 0, "to": 1, "public": False,
         "text": "hello", "terms": None, "sources": None}
    ]
    assert state.next_talk_id == 1 and state.turn.messages == 1 and state.turn.public_messages == 0
    assert talk.awaiting(state) == [{"seat": 1, "kind": "reply", "id": 0}]
    assert emit.events == [
        ("talked", {"from": 0, "to": 1}, None),
        ("message", {"id": 0, "from": 0, "to": 1, "text": "hello"}, [0, 1]),
    ]
    talk.reply(state, 1, 0, "hi back", emit)
    assert state.turn.open == [] and talk.awaiting(state) == []
    assert emit.events[-1] == ("reply", {"id": 0, "from": 1, "to": 0, "text": "hi back"}, [0, 1])


def test_public_message_one_entry_per_living_other_same_id_public_replies():
    state, emit = make_state(), Collector()
    state.players[3].alive = False
    talk.send_message(state, 0, "all", "all hands", emit)
    assert [e["to"] for e in state.turn.open] == [1, 2]
    assert {e["id"] for e in state.turn.open} == {0}
    assert all(e["public"] for e in state.turn.open)
    assert state.turn.messages == 1 and state.turn.public_messages == 1
    assert emit.events == [("message", {"id": 0, "from": 0, "to": "all", "text": "all hands"}, None)]
    talk.reply(state, 2, 0, "aye", emit)
    talk.reply(state, 1, 0, None, emit)
    assert state.turn.open == []
    assert emit.find("reply") == [
        ({"id": 0, "from": 2, "to": 0, "text": "aye"}, None),
        ({"id": 0, "from": 1, "to": 0, "text": None}, None),
    ]


@pytest.mark.parametrize("seat", [1, 2, 3])
def test_send_message_wrong_seat_changes_nothing(seat):
    state, emit = make_state(), Collector()
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        talk.send_message(state, seat, 1, "hi", emit)
    assert state == before and emit.events == []


def test_send_message_phase_and_open_blocked():
    state, emit = make_state(), Collector()
    state.phase = Phase.PLACEMENT
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 1, "too early", emit)
    state.phase = Phase.ATTACK
    talk.send_message(state, 0, 1, "hi", emit)
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 2, "while waiting", emit)
    assert len(state.turn.open) == 1


def test_message_and_public_limits():
    state, emit = make_state(messages_per_turn=2, public_messages_per_turn=1), Collector()
    talk.send_message(state, 0, "all", "public", emit)
    with pytest.raises(RuleError):
        talk.send_message(state, 1, "all", "not mine", emit)  # wrong seat too
    talk.reply(state, 1, 0, "ok", emit)
    talk.reply(state, 2, 0, "ok", emit)
    talk.reply(state, 3, 0, "ok", emit)
    talk.send_message(state, 0, 1, "private one", emit)
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 2, "third", emit)  # messages_per_turn = 2
    assert state.turn.messages == 2 and state.turn.public_messages == 1


def test_invalid_recipients_change_nothing():
    state, emit = make_state(), Collector()
    for bad in (0, 99, -1, "1", 1.0, True, None, "everyone"):
        before = copy.deepcopy(state)
        with pytest.raises(RuleError):
            talk.send_message(state, 0, bad, "hi", emit)
        assert state == before
    state.players[1].alive = False
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 1, "dead", emit)


def test_offer_full_to_and_fro_accept():
    if FAKE_PACTS is None:
        pytest.skip("real pacts module present; fake sign assertions do not apply")
    FAKE_PACTS.calls.clear()
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], "deal?", emit)
    assert state.turn.open[0]["kind"] == "offer" and state.turn.open[0]["terms"]["stakes"] == {0: 2, 1: 0}
    assert state.turn.messages == 1 and state.turn.offers_made == {1: 1}
    assert talk.awaiting(state) == [{"seat": 1, "kind": "answer", "id": 0}]
    offer_terms = state.turn.open[0]["terms"]
    assert emit.find("offer") == [({"id": 0, "from": 0, "to": 1, "terms": offer_terms, "text": "deal?"}, [0, 1])]
    talk.answer(state, 1, 0, "accept", None, [{"territory": 2, "armies": 1}], "done", emit)
    assert state.turn.open == [] and len(state.pacts) == 1
    assert state.pacts[0].a == 0 and state.pacts[0].b == 1 and state.pacts[0].last_round == 4
    assert emit.find("answer") == [({"id": 0, "from": 1, "to": 0, "answer": "accept", "text": "done"}, [0, 1])]
    assert emit.find("pact_signed")[0][0]["pact_id"] == 0


def test_offer_refuse():
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    assert state.turn.open == [] and state.pacts == []
    assert emit.find("answer") == [({"id": 0, "from": 1, "to": 0, "answer": "refuse", "text": None}, [0, 1])]


def test_counter_replaces_offer_and_limit_then_accept():
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.answer(state, 1, 0, "counter", ceasefire(stakes={"0": 0, "1": 1}, sweeteners={"0": 0, "1": 0}),
                [{"territory": 2, "armies": 1}], None, emit)
    assert state.turn.messages == 1  # non-active counter costs no message budget
    assert state.turn.offers_made == {1: 2} and state.turn.open[0]["id"] == 1 and state.turn.open[0]["from"] == 1
    talk.answer(state, 0, 1, "counter", ceasefire(stakes={"0": 1, "1": 0}, sweeteners={"0": 0, "1": 0}),
                [{"territory": 1, "armies": 1}], None, emit)
    assert state.turn.messages == 2 and state.turn.offers_made == {1: 3} and state.turn.open[0]["id"] == 2
    # Third offer in this talk: only accept or refuse remain.
    with pytest.raises(RuleError):
        talk.answer(state, 1, 2, "counter", ceasefire(stakes={"0": 0, "1": 1}, sweeteners={"0": 0, "1": 0}),
                    [{"territory": 2, "armies": 1}], None, emit)
    assert state.turn.open[0]["id"] == 2
    # Accepting the third offer needs seat 1's sources: its stake is 0, so [] is right.
    talk.answer(state, 1, 2, "accept", None, [], None, emit)
    assert state.turn.open == [] and len(state.pacts) == 1


def test_counter_active_player_uses_message_budget():
    state, emit = make_state(messages_per_turn=1), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.answer(state, 1, 0, "counter", ceasefire(stakes={"0": 0, "1": 1}, sweeteners={"0": 0, "1": 0}),
                [{"territory": 2, "armies": 1}], None, emit)
    with pytest.raises(RuleError):
        talk.answer(state, 0, 1, "counter", ceasefire(), [{"territory": 1, "armies": 1}], None, emit)
    assert state.turn.open[0]["id"] == 1


def test_fresh_offer_blocked_after_offer_limit_in_turn():
    state, emit = make_state(offers_per_pact=1), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    with pytest.raises(RuleError):
        talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)


def test_double_answer_and_wrong_seat():
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    with pytest.raises(RuleError):
        talk.answer(state, 2, 0, "accept", None, [], None, emit)
    assert len(state.turn.open) == 1
    talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    with pytest.raises(RuleError):
        talk.reply(state, 1, 0, "late", emit)


def test_reply_and_answer_kinds_and_unknown_ids():
    state, emit = make_state(), Collector()
    talk.send_message(state, 0, 1, "hi", emit)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "accept", None, [], None, emit)
    with pytest.raises(RuleError):
        talk.reply(state, 2, 0, "not for me", emit)
    with pytest.raises(RuleError):
        talk.reply(state, 1, 99, "ghost", emit)
    with pytest.raises(RuleError):
        talk.reply(state, 1, "0", "string id", emit)
    talk.reply(state, 1, 0, "ok", emit)
    with pytest.raises(RuleError):
        talk.reply(state, 1, 0, "double", emit)


@pytest.mark.parametrize("bad", ["ACCEPT", "maybe", "", None, 1])
def test_invalid_answer_value_changes_nothing(bad):
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, bad, None, [], None, emit)
    assert state == before


def test_offer_bad_terms_or_sources_changes_nothing():
    state, emit = make_state(), Collector()
    bad_cases = [
        (ceasefire(rounds=0), [{"territory": 0, "armies": 2}]),
        ({"kind": "bogus", "rounds": 1}, []),
        (ceasefire(), [{"territory": 0, "armies": 1}]),  # sum mismatch
        (ceasefire(), [{"territory": 2, "armies": 2}]),  # not owned by 0
        (ceasefire(), [{"territory": 1, "armies": 3}]),  # leaves nothing
        (ceasefire(), None),
        ("not a dict", []),
    ]
    for terms, sources in bad_cases:
        before = copy.deepcopy(state)
        with pytest.raises(RuleError):
            talk.make_offer(state, 0, 1, terms, sources, None, emit)
        assert state == before and emit.events == []


def test_shared_border_and_joint_target_terms():
    state, emit = make_state(), Collector()
    terms = {"kind": "shared_border", "rounds": 2, "secret": False, "max_armies": 3,
             "borders": [1], "stakes": {}, "sweeteners": {}}
    talk.make_offer(state, 0, 1, terms, [], None, emit)
    talk.answer(state, 1, 0, "refuse", None, None, None, emit)
    joint = {"kind": "joint_target", "rounds": 2, "secret": True, "target": 2, "stakes": {}, "sweeteners": {}}
    talk.make_offer(state, 0, 1, joint, [], None, emit)
    talk.answer(state, 1, 1, "refuse", None, None, None, emit)
    with pytest.raises(RuleError):  # target must be a third seat
        talk.make_offer(state, 0, 1, {**joint, "target": 1}, [], None, emit)


def test_end_pact_offer_accept_ends_pact():
    if FAKE_PACTS is None:
        pytest.skip("real pacts module present; fake end_early assertions do not apply")
    FAKE_PACTS.calls.clear()
    state, emit = make_state(), Collector()
    state.pacts.append(Pact(id=0, a=0, b=1, terms={"kind": "ceasefire", "rounds": 3, "secret": True},
                            signed_round=1, last_round=4))
    talk.make_offer(state, 0, 1, {"kind": "end_pact", "pact_id": 0}, [], None, emit)
    talk.answer(state, 1, 0, "accept", None, [], None, emit)
    assert state.pacts[0].status == "ended" and state.turn.open == []
    assert ("end_early", 0) in FAKE_PACTS.calls


def test_silence_answers_everything_for_one_seat_only():
    state, emit = make_state(), Collector()
    talk.send_message(state, 0, "all", "roll call", emit)
    talk.silence(state, 2, emit)
    assert [e["to"] for e in state.turn.open] == [1, 3]
    assert emit.find("reply") == [({"id": 0, "from": 2, "to": 0, "text": None}, None)]
    talk.silence(state, 1, emit)
    talk.silence(state, 3, emit)
    assert state.turn.open == []


def test_silence_refuses_offers_and_is_noop_without_open():
    state, emit = make_state(), Collector()
    talk.silence(state, 1, emit)
    assert emit.events == []
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.silence(state, 1, emit)
    assert state.turn.open == []
    assert emit.find("answer") == [({"id": 0, "from": 1, "to": 0, "answer": "refuse", "text": None}, [0, 1])]
    assert state.pacts == []


def test_text_control_characters_removed_and_truncated():
    state, emit = make_state(message_length=5), Collector()
    talk.send_message(state, 0, 1, "ab\x00\x1f\x7fcdefghé\x80", emit)
    assert state.turn.open[0]["text"] == "abcdef"[:5]
    assert emit.find("message")[0][0]["text"] == "abcde"
    talk.reply(state, 1, 0, "x\x02y", emit)
    assert emit.find("reply")[0][0]["text"] == "xy"


@pytest.mark.parametrize("bad_text", [None, 42, b"bytes", ["x"]])
def test_send_message_bad_text_changes_nothing(bad_text):
    state, emit = make_state(), Collector()
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        talk.send_message(state, 0, 1, bad_text, emit)
    assert state == before


def test_offer_text_may_be_none_but_not_bad_type():
    state, emit = make_state(), Collector()
    with pytest.raises(RuleError):
        talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], 42, emit)
    assert state.turn.open == []
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    assert state.turn.open[0]["text"] is None


def test_failed_accept_changes_nothing():
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "accept", None, [{"territory": 2, "armies": 2}], None, emit)  # sweetener is 1
    assert state == before and len(state.pacts) == 0


def test_accept_and_counter_missing_fields_change_nothing():
    state, emit = make_state(), Collector()
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    before = copy.deepcopy(state)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "accept", None, None, None, emit)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "counter", None, [], None, emit)
    with pytest.raises(RuleError):
        talk.answer(state, 1, 0, "counter", ceasefire(), None, None, emit)
    assert state == before


def test_caller_mutating_terms_or_sources_after_offer_does_not_leak():
    state, emit = make_state(), Collector()
    terms = ceasefire()
    sources = [{"territory": 0, "armies": 2}]
    talk.make_offer(state, 0, 1, terms, sources, None, emit)
    terms["stakes"]["0"] = 99
    sources[0]["armies"] = 99
    assert state.turn.open[0]["terms"]["stakes"][0] == 2
    assert state.turn.open[0]["sources"] == [{"territory": 0, "armies": 2}]


def test_public_message_with_no_other_living_player_and_silence_wrong_seat():
    state, emit = make_state(), Collector()
    for player in state.players[1:]:
        player.alive = False
    with pytest.raises(RuleError):
        talk.send_message(state, 0, "all", "anyone?", emit)
    assert state.turn.open == [] and state.turn.messages == 0
    state.players[1].alive = True
    talk.make_offer(state, 0, 1, ceasefire(), [{"territory": 0, "armies": 2}], None, emit)
    talk.silence(state, 2, emit)
    assert len(state.turn.open) == 1 and emit.find("answer") == []


def test_move_phase_talk_allowed_and_bool_talk_id_rejected():
    state, emit = make_state(), Collector()
    state.phase = Phase.MOVE
    talk.send_message(state, 0, 1, "moving", emit)
    with pytest.raises(RuleError):
        talk.reply(state, 1, True, "bool id", emit)
    talk.reply(state, 1, 0, "ok", emit)
    assert state.turn.open == []


@settings(max_examples=40, deadline=None)
@given(text=st.text(max_size=60))
def test_property_cleaned_text_never_has_controls_or_exceeds_limit(text):
    state = make_state(message_length=10)
    talk.send_message(state, 0, 1, text, Collector())
    cleaned = state.turn.open[0]["text"]
    assert len(cleaned) <= 10
    assert all(unicodedata.category(ch) != "Cc" for ch in cleaned)


@settings(max_examples=40, deadline=None)
@given(
    to=st.one_of(st.integers(), st.text(max_size=4), st.none(), st.booleans(),
                 st.floats(allow_nan=False, allow_infinity=False)),
    text=st.one_of(st.text(max_size=20), st.integers(), st.none(), st.booleans()),
)
def test_property_send_message_success_or_atomic_rule_error(to, text):
    state = make_state(message_length=8)
    before = copy.deepcopy(state)
    try:
        talk.send_message(state, 0, to, text, Collector())
    except RuleError:
        assert state == before
    else:
        assert state.turn.messages == 1
        assert all(len(e["text"]) <= 8 for e in state.turn.open)


def test_text_drops_half_surrogates_and_direction_marks():
    from pactbreaker.model import Settings
    from pactbreaker.talk import _clean_text

    class Holder:
        settings = Settings()

    assert _clean_text(Holder(), "a\ud800b\u202ec\nd", required=True) == "abcd"
