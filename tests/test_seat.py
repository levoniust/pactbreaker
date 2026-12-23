import pytest

from pactbreaker.llm.connect import Offline, Refused, Reply, TooSlow
from pactbreaker.llm.seat import LlmSeat
from pactbreaker.model import GameState, Phase, Player, Region, Settings, Territory, Turn, WorldMap


class FakeDice:
    def fingerprint(self):
        return "f" * 64


def make_game(phase="reinforce", seat=0, events=None):
    world = WorldMap(
        name="Test",
        territories=tuple(Territory(t, f"T{t}", 0, float(t), float(t)) for t in range(4)),
        regions=(Region(0, "Only", 1),),
        edges=((0, 1), (1, 2), (2, 3), (0, 2)),
    )
    state = GameState(
        settings=Settings(),
        world=world,
        players=[Player(0, "Alpha"), Player(1, "Beta")],
        order=[0, 1],
        owner=[0, 1, 0, 1],
        armies=[3, 2, 2, 2],
        turn=Turn(seat=seat, armies_due=3),
        phase=Phase(phase),
        round=2,
        turn_no=5,
    )
    game = type("Game", (), {"state": state, "events": events or [], "dice": FakeDice()})()
    return game


class FakeModel:
    """Scripted ChatModel stand-in: replies or exceptions, in order."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def ask(self, messages, timeout, on_text=None, on_thinking=None):
        self.calls.append({"messages": messages, "timeout": timeout, "on_text": on_text, "on_thinking": on_thinking})
        if not self.script:
            raise AssertionError("FakeModel called more often than scripted")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def seat_for(model, **kwargs):
    return LlmSeat(model, Settings(), **kwargs)


def user_content(call):
    return call["messages"][1]["content"]


# ---------------------------------------------------------------- basic decisions

def test_decide_turn_placement_and_records_diary_and_reply():
    model = FakeModel([Reply('{"diary": "place north", "placements": [{"territory": 0, "armies": 3}]}',
                             "thinking hard")])
    seat = seat_for(model)
    actions = seat.decide(make_game("reinforce"), 0, {"seat": 0, "kind": "turn"})
    assert actions == [{"type": "place", "placements": [{"territory": 0, "armies": 3}]}]
    assert seat.diary == ["place north"]
    assert seat.last_diary == "place north" and seat.last_thinking == "thinking hard"
    assert seat.last_reply.text.startswith('{"diary"')
    assert model.calls[0]["messages"][0]["role"] == "system"
    assert model.calls[0]["timeout"] == 600
    # Brief only: no coordinates, no settings dump, no event dump.
    assert '"x":' not in user_content(model.calls[0]) and '"settings"' not in user_content(model.calls[0])


def test_decide_uses_phase_when_waiting_is_turn():
    model = FakeModel([Reply('{"diary": "attack", "attacks": [{"from": 0, "to": 1}]}'),
                       Reply('{"diary": "move", "move": {"from": 0, "to": 1, "armies": 2}}')])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})[0]["type"] == "attack"
    assert seat.decide(make_game("move"), 0, {"seat": 0, "kind": "turn"})[0]["type"] == "move"


def test_decide_reply_and_answer_check_waiting_id():
    events = [{"no": 0, "round": 2, "turn_no": 5, "seat": 1, "type": "message", "visible_to": None,
               "data": {"id": 7, "from": 1, "to": 0, "text": "hello?"}}]
    model = FakeModel([Reply('{"diary": "reply", "id": 7, "text": null}'),
                       Reply('{"diary": "accept", "id": 9, "answer": "refuse"}')])
    seat = seat_for(model)
    assert seat.decide(make_game(events=events), 0, {"seat": 0, "kind": "reply", "id": 7})[0]["text"] is None
    assert seat.decide(make_game(events=events), 0, {"seat": 0, "kind": "answer", "id": 9})[0]["answer"] == "refuse"
    assert '"id":7' in user_content(model.calls[0])  # waiting id is in the brief


def test_decide_retries_once_on_bad_answer_and_reports_reason():
    model = FakeModel([Reply("total garbage"), Reply('{"diary": "ok", "attacks": []}')])
    seat = seat_for(model)
    actions = seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert actions == [{"type": "end_attacks"}]
    assert len(model.calls) == 2
    assert "no complete JSON" in user_content(model.calls[1])


def test_decide_returns_none_after_two_bad_answers():
    model = FakeModel([Reply("garbage", "first thoughts"), Reply("still garbage", "second thoughts")])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}) is None
    assert len(model.calls) == 2 and seat.diary == []
    assert seat.last_thinking == "second thoughts" and seat.last_reply.text == "still garbage"
    assert seat.last_diary == ""


def test_last_diary_comes_from_a_refused_answer_that_had_one():
    model = FakeModel([Reply('{"diary": "first plan", "attacks": "bad"}'),
                       Reply('{"diary": "second plan", "attacks": "also bad"}')])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}) is None
    assert seat.last_diary == "second plan" and seat.diary == []


def test_decide_wrong_reply_id_is_retried():
    model = FakeModel([Reply('{"diary": "wrong", "id": 1, "text": "hi"}'),
                       Reply('{"diary": "right", "id": 7, "text": "hi"}')])
    seat = seat_for(model)
    assert seat.decide(make_game(), 0, {"seat": 0, "kind": "reply", "id": 7})[0]["id"] == 7
    assert "id must be 7" in user_content(model.calls[1])


# ---------------------------------------------------------------- error / callbacks

def test_decide_with_engine_error_makes_exactly_one_attempt():
    model = FakeModel([Reply("garbage"), Reply('{"diary": "would succeed", "attacks": []}')])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"},
                       error="attack from 0 to 1 is not adjacent") is None
    assert len(model.calls) == 1
    assert "attack from 0 to 1 is not adjacent" in user_content(model.calls[0])


def test_decide_with_engine_error_succeeds_in_one_attempt():
    model = FakeModel([Reply('{"diary": "fixed", "attacks": []}')])
    seat = seat_for(model, personality="honourable")
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"},
                       error="bad stop value") == [{"type": "end_attacks"}]
    assert "honourable" in model.calls[0]["messages"][0]["content"]
    assert "bad stop value" in user_content(model.calls[0])


def test_callbacks_and_time_limit_are_passed_through_positionally():
    model = FakeModel([Reply('{"diary": "d", "attacks": []}')])
    seat = seat_for(model, time_limit=42)

    def on_text(chunk):
        pass

    def on_thinking(chunk):
        pass

    seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}, on_text=on_text, on_thinking=on_thinking)
    assert model.calls[0]["timeout"] == 42
    assert model.calls[0]["on_text"] is on_text
    assert model.calls[0]["on_thinking"] is on_thinking


# ---------------------------------------------------------------- model exceptions

def test_offline_propagates_without_retry():
    model = FakeModel([Offline("server down"), Reply('{"diary": "d", "attacks": []}')])
    seat = seat_for(model)
    with pytest.raises(Offline):
        seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert len(model.calls) == 1


def test_too_slow_counts_as_failed_attempt_then_succeeds():
    model = FakeModel([TooSlow("slow"), Reply('{"diary": "d", "attacks": []}')])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}) == [{"type": "end_attacks"}]
    assert len(model.calls) == 2


def test_too_slow_and_refused_always_fail_return_none():
    model = FakeModel([TooSlow("slow"), Refused("refused")])
    seat = seat_for(model)
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}) is None
    assert len(model.calls) == 2 and seat.last_reply is None


def test_generic_model_error_rises_and_last_attempts_is_set():
    model = FakeModel([RuntimeError("boom"), Reply('{"diary": "d", "attacks": []}')])
    seat = seat_for(model)
    with pytest.raises(RuntimeError):
        seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert seat.last_attempts == 1 and len(model.calls) == 1


def test_last_attempts_counts_asks_on_every_path():
    seat = seat_for(FakeModel([Reply('{"diary": "d", "attacks": []}')]))
    seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert seat.last_attempts == 1

    seat = seat_for(FakeModel([Reply("junk"), Reply('{"diary": "d", "attacks": []}')]))
    seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert seat.last_attempts == 2

    seat = seat_for(FakeModel([Reply("junk"), Reply("junk")]))
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"}) is None
    assert seat.last_attempts == 2

    seat = seat_for(FakeModel([Offline("down")]))
    with pytest.raises(Offline):
        seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert seat.last_attempts == 1


# ---------------------------------------------------------------- diary / edges

def test_diary_accumulates_and_is_sent_on_next_decision():
    model = FakeModel([Reply('{"diary": "first plan", "attacks": []}'),
                       Reply('{"diary": "second plan", "move": null}')])
    seat = seat_for(model)
    seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    seat.decide(make_game("move"), 0, {"seat": 0, "kind": "turn"})
    assert seat.diary == ["first plan", "second plan"]
    assert "first plan" in user_content(model.calls[1])


def test_initial_diary_is_one_plain_list_and_is_sent():
    model = FakeModel([Reply('{"diary": "new plan", "attacks": []}')])
    seat = LlmSeat(model, Settings(), diary=["restarted diary"])
    assert seat.diary == ["restarted diary"]
    seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "turn"})
    assert "restarted diary" in user_content(model.calls[0])
    assert seat.diary == ["restarted diary", "new plan"]


def test_views_errors_rise_instead_of_falling_back_to_secrets():
    model = FakeModel([Reply('{"diary": "d", "attacks": []}')])
    seat = seat_for(model)
    game = make_game("attack")
    game.dice = type("Broken", (), {"fingerprint": staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("boom")))})()
    with pytest.raises(RuntimeError):
        seat.decide(game, 0, {"seat": 0, "kind": "turn"})
    assert model.calls == []


def test_game_over_and_unknown_kind_return_none_without_calling_model():
    model = FakeModel([])
    seat = seat_for(model)
    assert seat.decide(make_game("over"), 0, {"seat": 0, "kind": "turn"}) is None
    assert seat.decide(make_game("attack"), 0, {"seat": 0, "kind": "bogus"}) is None
    assert model.calls == []
    assert seat.last_reply is None and seat.last_thinking == "" and seat.last_diary == ""


# -- an acceptance that repeats the offer (gpt-oss does this; the first time it cost it a ceasefire) ----------------

OFFERED = {"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {0: 0, 1: 1}, "sweeteners": {0: 0, 1: 0}}


def _accept(terms):
    import json
    return json.dumps({"diary": "Peace.", "id": 5, "answer": "accept", "sources": [], "terms": terms})


def _asked(*texts):
    game = make_game()
    game.state.turn.open = [{"id": 5, "kind": "offer", "from": 1, "to": 0, "public": False, "text": None,
                             "terms": OFFERED, "sources": []}]
    model = FakeModel([Reply(t, "", 1.0, 1, 1, "stop") for t in texts])
    return LlmSeat(model, game.state.settings).decide(game, 0, {"seat": 0, "kind": "answer", "id": 5}), model


@pytest.mark.parametrize("terms", [
    {"kind": "ceasefire", "rounds": 2, "secret": True, "stakes": {"0": 0, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
    {"kind": "ceasefire", "rounds": 2, "secret": True}, {"kind": "ceasefire", "rounds": 2, "stakes": {"1": 1}}, None])
def test_accept_may_repeat_the_offer(terms):
    actions, model = _asked(_accept(terms))
    assert actions == [{"type": "answer", "id": 5, "answer": "accept", "sources": []}] and len(model.calls) == 1


@pytest.mark.parametrize(("change", "name"), [({"rounds": 3}, "rounds"), ({"secret": False}, "secret"),
                                              ({"stakes": {"0": 0, "1": 2}}, "stakes"), ({"sweeteners": {"1": 1}}, "sweeteners")])
def test_accept_with_other_terms_is_asked_again_and_never_signed(change, name):
    actions, model = _asked(_accept({"kind": "ceasefire", "rounds": 2, **change}), _accept({"kind": "ceasefire", "rounds": 2, **change}))
    assert actions is None and len(model.calls) == 2
    assert f"another '{name}'" in model.calls[1]["messages"][1]["content"]
