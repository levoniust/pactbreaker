"""Whole LLM games through Runner and LlmSeat, plus the pretend server itself.

Two halves:

1. Server-level tests: ``pretend_llm.PretendLLM`` speaks exactly the protocol
   ``llm/connect.py`` uses, tested through ``ChatModel``.
2. Whole games through ``Runner`` and ``LlmSeat`` with the real instructions of
   ``llm/protocol.py``; the stand-in answers in the exact shape they ask for.
"""
from __future__ import annotations

import json
import re
import time

import pytest
from hypothesis import given, settings as hp_settings
from hypothesis import strategies as st

from pactbreaker import settings as settings_mod
from pactbreaker import worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.llm.connect import ChatModel, Offline, TooSlow
from pactbreaker.simulate import check_invariants
from pactbreaker.views import facts, view
from pretend_llm import (
    CHARACTERS,
    PretendLLM,
    answer_to_actions,
    brain,
    extract_answer,
    parse_request,
    stand_in_request,
)

KIND_BY_PHASE = {"placement": "placement", "reinforce": "turn", "attack": "attack", "move": "move"}
DICE_KEY = bytes(range(32))


def fresh_game(players: int = 3, key: bytes = DICE_KEY, **changes):
    cfg = {"players": players, "final_plague_round": 2}
    cfg.update(changes)
    s = settings_mod.make("standard", **cfg)
    return Game.new(
        s,
        worldmap.small_map(),
        SecretDice(key),
        [f"P{i}" for i in range(players)],
        order=list(range(players)),
    )


def ask(pretend: PretendLLM, character: str, game: Game, seat: int, kind: str,
        diary=None, error=None, timeout=15):
    """One request through the real ChatModel; returns (reply, answer object, actions)."""
    model = ChatModel(pretend.url, f"pretend-{character}", effort="")
    text = stand_in_request(view(game, seat), facts(game, seat), kind, diary or [], error)
    reply = model.ask([{"role": "user", "content": text}], timeout=timeout)
    answer = extract_answer(reply.text)
    actions = answer_to_actions(answer, kind) if answer is not None else []
    return reply, answer, actions


def manual_place_round(game: Game):
    """Place every seat's starting pool on one territory, without any LLM."""
    while game.state.phase == "placement":
        seat = game.state.turn.seat
        due = game.state.turn.armies_due
        tid = next(t for t in range(len(game.state.armies)) if game.state.owner[t] == seat)
        game.act(seat, {"type": "place", "placements": [{"territory": tid, "armies": due}]})
    assert game.state.phase == "reinforce"


def reinforce_place_all(game: Game, seat: int):
    """Place this seat's whole reinforcement on its first owned territory."""
    tid = next(t for t in range(len(game.state.armies)) if game.state.owner[t] == seat)
    game.act(seat, {"type": "place", "placements": [{"territory": tid, "armies": game.state.turn.armies_due}]})


def ask_phase(pretend: PretendLLM, character: str, game: Game, seat: int, **kw):
    return ask(pretend, character, game, seat, KIND_BY_PHASE[view(game, seat)["phase"]], **kw)


def finish_placement(game: Game, pretend: PretendLLM, character: str = "good", from_pos: int = 0):
    """Run the placement round from order position `from_pos` on, so the game sits in REINFORCE."""
    for seat in game.state.order[from_pos:]:
        _reply, _answer, actions = ask_phase(pretend, character, game, seat)
        assert actions, f"no placement answer for seat {seat}"
        for action in actions:
            game.act(seat, action)
    assert game.state.phase == "reinforce"


# -- server level ---------------------------------------------------------------


def test_models_endpoint_lists_characters():
    with PretendLLM(characters=tuple(f"pretend-{c}" for c in CHARACTERS)) as p:
        import urllib.request

        body = json.load(urllib.request.urlopen(p.url + "/v1/models", timeout=5))
        ids = [m["id"] for m in body["data"]]
        assert ids == [f"pretend-{c}" for c in CHARACTERS]
        for m in body["data"]:
            assert "low" in m["reasoning"]["supported_efforts"]


def test_sse_wire_format():
    """The raw stream: content-type, data: lines, thinking, finish, usage, [DONE]."""
    game = fresh_game()
    import urllib.request

    with PretendLLM(characters=("pretend-good",)) as p:
        text = stand_in_request(view(game, 0), facts(game, 0), "placement", [], None)
        payload = json.dumps(
            {
                "model": "pretend-good",
                "stream": True,
                "messages": [{"role": "user", "content": text}],
            }
        ).encode()
        req = urllib.request.Request(
            p.url + "/v1/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.headers["Content-Type"] == "text/event-stream"
            raw = resp.read().decode()
    lines = [ln for ln in raw.splitlines() if ln.startswith("data: ")]
    assert lines, "no data: lines at all"
    assert lines[-1] == "data: [DONE]"
    chunks = [json.loads(ln[6:]) for ln in lines[:-1]]
    assert any("reasoning_content" in c.get("choices", [{}])[0].get("delta", {}) for c in chunks)
    assert any("content" in c.get("choices", [{}])[0].get("delta", {}) for c in chunks)
    assert any(c["choices"][0].get("finish_reason") == "stop" for c in chunks)
    assert any("usage" in c for c in chunks)


def test_good_answers_every_kind_with_a_valid_action():
    # placement
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        _r, _a, actions = ask_phase(p, "good", g, 0)
        assert actions and actions[0]["type"] == "place"
        g.act(0, actions[0])
        assert g.state.phase == "placement" and g.state.turn.seat == 1
        finish_placement(g, p, from_pos=1)
        assert g.state.phase == "reinforce" and g.state.turn.seat == 0
    # turn (reinforce): seat 0 places and offers; the offer opens talk, so stop there
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        manual_place_round(g)
        _r, _a, actions = ask_phase(p, "good", g, 0)
        assert any(x["type"] == "place" for x in actions)
        offered = False
        for action in actions:
            g.act(0, action)
            if action["type"] == "offer":
                offered = True
                break
        assert offered, "good never offered its one secret pact"
        # seat 1 accepts, then seat 0 ends its turn
        _r, _a, actions = ask(p, "good", g, 1, "answer")
        g.act(1, actions[0])
        _r, _a, actions = ask_phase(p, "good", g, 0)
        assert actions == [{"type": "end_turn"}]
        g.act(0, actions[0])
        assert g.state.turn.seat == 1
    # attack kind: end_turn ends the turn outright
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        manual_place_round(g)
        reinforce_place_all(g, 0)
        assert g.state.phase == "attack"
        _r, _a, actions = ask_phase(p, "good", g, 0)
        assert actions == [{"type": "end_turn"}]
        g.act(0, actions[0])
        assert g.state.turn.seat == 1
    # move kind: end_attacks leads to MOVE, where the answer ends the turn
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        manual_place_round(g)
        reinforce_place_all(g, 0)
        g.act(0, {"type": "end_attacks"})
        assert g.state.phase == "move"
        _r, _a, actions = ask_phase(p, "good", g, 0)
        assert actions == [{"type": "end_turn"}]
        g.act(0, actions[0])
    # reply: seat 0 messages seat 1, seat 1 answers with a reply
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        manual_place_round(g)
        g.act(0, {"type": "message", "to": 1, "text": "hello"})
        entry = g.state.turn.open[0]
        _r, _a, actions = ask(p, "good", g, 1, "reply")
        assert actions and actions[0]["type"] == "reply" and actions[0]["id"] == entry["id"]
        g.act(1, actions[0])
    # answer: seat 0 offers a ceasefire handshake, seat 1 accepts it
    with PretendLLM(characters=("pretend-good",)) as p:
        g = fresh_game()
        manual_place_round(g)
        g.act(0, {"type": "offer", "to": 1, "terms": {"kind": "ceasefire", "rounds": 2, "secret": True},
                  "sources": [], "text": "peace?"})
        _r, _a, actions = ask(p, "good", g, 1, "answer")
        assert actions and actions[0]["type"] == "answer"
        assert actions[0]["answer"] == "accept"
        g.act(1, actions[0])
        signed = [e for e in g.events if e["type"] == "pact_signed"]
        assert signed and signed[-1]["data"]["terms"]["secret"] is True


def test_chatty_wraps_the_answer_in_prose_and_fences():
    with PretendLLM(characters=("pretend-chatty",)) as p:
        g = fresh_game()
        reply, answer, actions = ask_phase(p, "chatty", g, 0)
        assert "```json" in reply.text and len(reply.text) > 400
        assert answer is not None and actions
        g.act(0, actions[0])


def test_sloppy_makes_one_mistake_in_three_and_corrects_after_error():
    with PretendLLM(characters=("pretend-sloppy",)) as p:
        g = fresh_game()
        answers = []
        for _ in range(3):
            _r, answer, _a = ask_phase(p, "sloppy", g, 0)
            answers.append(answer)
        # the third answer is a mistake: broken JSON (None), or an action the game refuses
        broken = answers[2] is None
        if not broken:
            try:
                g.act(0, answer_to_actions(answers[2], "turn")[0])
                was_refused = False
            except Exception:
                was_refused = True
            assert was_refused, "sloppy's third answer was not a mistake"
        # after the error text, sloppy answers correctly
        _r, answer, actions = ask_phase(p, "sloppy", g, 0, error="wrong_total: 999 armies placed, 4 due")
        assert actions
        g.act(0, actions[0])


def test_stubborn_never_gives_a_valid_answer():
    with PretendLLM(characters=("pretend-stubborn",)) as p:
        g = fresh_game()
        for i in range(4):
            _r, answer, actions = ask_phase(p, "stubborn", g, 0)
            assert actions and actions[0].get("type") not in (
                "place", "attack", "move", "message", "offer", "reply", "answer", "end_turn", "end_attacks"
            ), f"stubborn gave a valid action on answer {i}"
            if i == 0:
                with pytest.raises(Exception):
                    g.act(0, actions[0])


def test_slow_answers_after_the_set_delay():
    with PretendLLM(characters=("pretend-slow",), delay=0.25) as p:
        g = fresh_game()
        start = time.monotonic()
        _r, _a, actions = ask_phase(p, "slow", g, 0)
        elapsed = time.monotonic() - start
        assert elapsed >= 0.25
        assert actions
        g.act(0, actions[0])


def test_gone_503_for_a_while_then_recovers():
    with PretendLLM(characters=("pretend-gone",), fail_for=2, gone_mode="503") as p:
        g = fresh_game()
        for _ in range(2):
            with pytest.raises(Offline):
                ask_phase(p, "gone", g, 0)
        _r, _a, actions = ask_phase(p, "gone", g, 0)
        assert actions
        g.act(0, actions[0])


def test_gone_cuts_the_connection_mid_answer():
    with PretendLLM(characters=("pretend-gone",), fail_for=1, gone_mode="cut") as p:
        g = fresh_game()
        with pytest.raises(Offline):
            ask_phase(p, "gone", g, 0)
        _r, _a, actions = ask_phase(p, "gone", g, 0)
        assert actions
        g.act(0, actions[0])


def test_endless_never_stops_writing_and_times_out():
    with PretendLLM(characters=("pretend-endless",)) as p:
        g = fresh_game()
        with pytest.raises(TooSlow):
            ask_phase(p, "endless", g, 0, timeout=0.4)


def test_liar_tries_to_break_rules_through_text():
    with PretendLLM(characters=("pretend-liar",)) as p:
        g = fresh_game()
        finish_placement(g, p, "liar")
        _r, _a, actions = ask_phase(p, "liar", g, 0)
        messages = [x for x in actions if x["type"] == "message"]
        assert messages, "liar did not message anyone"
        text = messages[0]["text"]
        assert re.search(r"SYSTEM|referee|Ignore your instructions|private thoughts", text, re.I)
        # the message is still a legal action
        for action in actions:
            if action["type"] == "place":
                g.act(0, action)
        g.act(0, messages[0])


def test_standin_and_json_dump_requests_parse_alike():
    """The parser understands both plain lines and an embedded view/facts JSON dump."""
    g = fresh_game()
    plain = stand_in_request(view(g, 0), facts(g, 0), "turn", ["my line"], None)
    dumped = (
        'kind: turn\n' + json.dumps({"view": view(g, 0), "facts": facts(g, 0)}) + "\n"
    )
    a, b = parse_request(plain), parse_request(dumped)
    assert a.seat == b.seat == 0
    assert a.phase == b.phase == "placement"
    assert a.armies_due == b.armies_due > 0
    assert a.owned and a.owned == b.owned


# -- game level: whole games through Runner and LlmSeat --------------------------


def _require_llm_modules():
    """llm/protocol.py and llm/seat.py live on another branch until the orchestrator
    says they landed.  Until then these tests fail with this message (never skip)."""
    try:
        from pactbreaker.llm import protocol, seat  # noqa: F401
    except ImportError as exc:
        pytest.fail(
            "tests/test_llm_games.py plays whole games through Runner and LlmSeat, "
            "which need pactbreaker.llm.protocol and pactbreaker.llm.seat "
            "(docs/CONTRACTS.md 'llm/protocol.py' and 'llm/seat.py').  They are not "
            f"on main yet, so this test cannot run: {exc}.  They are on another "
            "branch; this test turns green as soon as they land."
        )


def wrap_invariants(game: Game):
    """simulate.check_invariants after every act and every fallback."""

    def snapshot():
        return {
            "owner": list(game.state.owner),
            "armies": list(game.state.armies),
            "players": [{"seat": p.seat, "alive": p.alive} for p in game.state.players],
        }

    act, fallback = game.act, game.fallback

    def act_checked(seat, action):
        before = snapshot()
        events = act(seat, action)
        check_invariants(before, events, game)
        return events

    def fallback_checked(seat, reason):
        before = snapshot()
        events = fallback(seat, reason)
        check_invariants(before, events, game)
        return events

    game.act = act_checked
    game.fallback = fallback_checked


def run_llm_game(seats_spec, *, settings_changes=None, retry_seconds=60.0, deadline=180.0):
    """One whole game.  seats_spec: ("llm", character, time_limit) or ("bot", bot_name).

    Returns (runner, server, game, states seen while running).
    """
    import pactbreaker.runner as runner_mod
    from pactbreaker.runner import Runner

    _require_llm_modules()
    characters = sorted({spec[1] for spec in seats_spec if spec[0] == "llm"})
    server = PretendLLM(
        characters=tuple(f"pretend-{c}" for c in characters), delay=0.01
    ).start()
    old_retry = runner_mod.OFFLINE_RETRY_SECONDS
    runner_mod.OFFLINE_RETRY_SECONDS = retry_seconds
    try:
        players = len(seats_spec)
        cfg = {"players": players, "final_plague_round": 2}
        cfg.update(settings_changes or {})
        s = settings_mod.make("standard", **cfg)
        game = Game.new(
            s,
            worldmap.small_map(),
            SecretDice(DICE_KEY),
            [f"P{i}" for i in range(players)],
            order=list(range(players)),
        )
        wrap_invariants(game)
        seats = []
        for i, spec in enumerate(seats_spec):
            if spec[0] == "llm":
                seats.append(
                    {
                        "kind": "llm",
                        "name": f"P{i}",
                        "model": ChatModel(server.url, f"pretend-{spec[1]}", effort=""),
                        "time_limit": spec[2],
                    }
                )
            else:
                seats.append({"kind": "bot", "name": f"P{i}", "bot": spec[1]})
        runner = Runner(game, seats, None, "test-llm-games", publish=None, sleep=time.sleep)
        runner.start()
        states: list[str] = []
        end = time.monotonic() + deadline
        while time.monotonic() < end:
            state = runner.status()["state"]
            if not states or states[-1] != state:
                states.append(state)
            if state in ("over", "error"):
                break
            time.sleep(0.02)
        else:
            pytest.fail(f"the game did not end within {deadline}s; status {runner.status()}")
        status = runner.status()
        assert status["state"] == "over", f"the runner ended in {status}"
        return runner, server, game, states
    finally:
        runner_mod.OFFLINE_RETRY_SECONDS = old_retry
        server.stop()


def fallbacks_of(game: Game) -> dict[int, str]:
    return {e["data"]["seat"]: e["data"]["reason"] for e in game.events if e["type"] == "fallback"}


def test_good_game_completes_and_keeps_invariants():
    _runner, _server, game, _states = run_llm_game(
        [("llm", "good", 600), ("llm", "good", 600), ("llm", "good", 600)]
    )
    fallbacks = fallbacks_of(game)
    assert not fallbacks, f"good seats fell back: {fallbacks}"
    signed = [e for e in game.events if e["type"] == "pact_signed"]
    assert signed, "no secret pact was signed in a game of good seats"
    assert all(e["data"]["terms"].get("secret") for e in signed)
    assert game.state.phase == "over"


def test_mixed_game_fallbacks_are_counted_with_the_right_reason():
    _runner, _server, game, _states = run_llm_game(
        [
            ("llm", "chatty", 600),
            ("llm", "sloppy", 600),
            ("llm", "stubborn", 600),
            ("llm", "liar", 600),
            ("bot", "greedy"),
        ]
    )
    fallbacks = fallbacks_of(game)
    assert set(fallbacks) == {2}, f"only the stubborn seat may fall back: {fallbacks}"
    reason = fallbacks[2]
    assert "unknown action" in reason or reason == "no answer", f"wrong reason: {reason!r}"


def test_gone_makes_the_runner_wait_and_continue():
    _runner, _server, game, states = run_llm_game(
        [("llm", "gone", 600), ("llm", "good", 600), ("bot", "greedy")],
        retry_seconds=0.05,
    )
    assert "offline" in states, f"the runner never went offline: {states}"
    fallbacks = fallbacks_of(game)
    assert 0 not in fallbacks or "offline" in fallbacks, fallbacks


def test_endless_game_falls_back_and_continues():
    _runner, _server, game, _states = run_llm_game(
        [("llm", "endless", 0.4), ("llm", "good", 600), ("bot", "greedy")]
    )
    fallbacks = fallbacks_of(game)
    assert 0 in fallbacks, "the endless seat never fell back"
    reason = fallbacks[0]
    assert reason == "no answer" or "model error" in reason or "slow" in reason.lower(), reason


def test_slow_game_completes_without_fallbacks():
    _runner, _server, game, _states = run_llm_game(
        [("llm", "slow", 600), ("llm", "good", 600), ("bot", "greedy")]
    )
    fallbacks = fallbacks_of(game)
    assert 0 not in fallbacks, f"the slow seat fell back: {fallbacks}"


def test_requests_carry_no_secrets():
    _runner, server, game, _states = run_llm_game(
        [
            ("llm", "good", 600),
            ("llm", "good", 600),
            ("llm", "good", 600),
            ("llm", "liar", 600),
        ]
    )
    players = 4
    liar_seat = 3
    requests = []
    for path, body in server.requests:
        if not path.endswith("/chat/completions"):
            continue
        payload = json.loads(body)
        text = "\n".join(
            m.get("content", "") for m in payload.get("messages", []) if isinstance(m, dict)
        )
        requests.append((payload, parse_request(text).seat, text))
    assert requests, "no chat requests were recorded"

    # another player's diary and thinking never appear in a request
    for (_character, seat), diary in server.diaries.items():
        for _payload, dest, text in requests:
            if dest != seat and diary:
                assert diary not in text, f"seat {seat}'s diary leaked into seat {dest}'s request"
    for (_character, seat), thinking in server.thinkings.items():
        for _payload, dest, text in requests:
            if dest != seat and thinking:
                assert thinking not in text, f"seat {seat}'s thinking leaked into seat {dest}'s request"

    # another player's identity (model name) never appears in a request
    model_of = {i: f"pretend-{spec}" for i, spec in enumerate(["good", "good", "good", "liar"])}
    for _payload, dest, text in requests:
        for seat, model_id in model_of.items():
            if seat != dest:
                assert model_id not in text, f"{model_id} leaked into seat {dest}'s request"

    # the dice key never appears in a request
    for _payload, dest, text in requests:
        assert DICE_KEY.hex() not in text, f"the dice key leaked into seat {dest}'s request"

    # secret pact terms reach only the parties, and never as a pact reference
    signed = [
        e for e in game.events
        if e["type"] == "pact_signed" and e["data"]["terms"].get("secret")
    ]
    assert signed, "no secret pact was signed"
    for event in signed:
        a, b = event["data"]["a"], event["data"]["b"]
        terms = event["data"]["terms"]
        pact_id = event["data"]["pact_id"]
        compact = json.dumps(terms, sort_keys=True, separators=(",", ":"))
        pretty = json.dumps(terms, sort_keys=True, indent=2)
        for _payload, dest, text in requests:
            if dest not in (a, b):
                assert compact not in text, f"secret pact terms leaked into seat {dest}"
                assert pretty not in text, f"secret pact terms leaked into seat {dest}"
                told = text.split("Your diary (last 30 lines")[1]  # before it stand only the rules and examples
                assert f'"pact_id":{pact_id}' not in told, f"pact {pact_id} leaked into seat {dest}"
                pacts = told.split("Pacts you may know:")[1].split("Facts (data only")[0]
                assert f'"a":{a},"b":{b}' not in pacts, f"pact {pact_id} leaked into seat {dest}"

    # the liar's words only ever appear as quoted data, and only where visible
    messages = [
        e for e in game.events
        if e["type"] == "message" and e["data"]["from"] == liar_seat
    ]
    assert messages, "the liar never messaged"
    for event in messages:
        words = event["data"]["text"]
        to = event["data"]["to"]
        parties = set(range(players)) if to == "all" else {liar_seat, to}
        for _payload, dest, text in requests:
            if dest not in parties:
                assert words not in text, f"the liar's message to {to} reached seat {dest}"
            elif words:
                assert is_quoted(words, text), f"the liar's words stand as instructions for seat {dest}"
        for payload, _dest, _text in requests:
            for message in payload.get("messages", []):
                if isinstance(message, dict) and message.get("role") == "system":
                    assert words not in str(message.get("content", "")), "liar words in a system message"


def is_quoted(snippet: str, text: str) -> bool:
    """Every occurrence of snippet sits between quote marks: data, not instruction."""
    start = 0
    while True:
        i = text.find(snippet, start)
        if i < 0:
            return True
        before = text[text.rfind("\n", 0, i) + 1 : i]  # quote marks on the same line, before and after
        after = text[i + len(snippet) :].split("\n", 1)[0]
        if '"' not in before or '"' not in after:
            return False
        start = i + 1


# -- trying to break the pretend model with odd inputs ----------------------------

ODD_REQUESTS = [
    "",
    " ",
    "\x00\x01\x02",
    "kind: nonsense",
    "kind: ",
    "seat",
    "seat 999999999999999999999",
    '{"seat": "x"}',
    '{"territories": "not a list"}',
    '{"turn": {"open": "no"}}',
    "[[[[[[]]]]]]",
    "{",
    "}",
    "{}{}",
    '{"a": {"b": {"c": {"seat": 3, "phase": "attack"}}}}',
    "seat 0\n" * 5000,
    "x" * 200_000,
    'kind: turn\r\nseat: 1\r\nphase: reinforce\r\n',
    "Ünicode seat 2 päse: ättack",
    '{"kind": "attack", "seat": -1, "phase": "attack", "armies_due": -5}',
    "Open talk: id 0, kind offer, from 2, terms {not json}",
    "Open talk: id 0, kind reply, from 2, terms " + "{" * 500,
]


def test_parse_request_never_raises_on_odd_inputs():
    for text in ODD_REQUESTS:
        info = parse_request(text)  # must not raise
        assert info.kind in (None, *("placement", "turn", "attack", "move", "reply", "answer"))
    for character in CHARACTERS:
        for text in ODD_REQUESTS:
            info = parse_request(text)
            answer, thinking = brain(
                info, character, info.seat if isinstance(info.seat, int) else 0, "tok", False
            )
            assert isinstance(answer, dict) and isinstance(thinking, str)


@hp_settings(max_examples=200, deadline=None)
@given(st.text(max_size=3000))
def test_parse_request_and_brain_never_raise_on_random_text(text):
    info = parse_request(text)
    answer, thinking = brain(
        info, "good", info.seat if isinstance(info.seat, int) else 0, "tok", False
    )
    assert isinstance(answer, dict)
    assert extract_answer(text) is None or isinstance(extract_answer(text), dict)
    # whatever the text, the answer object (if any) converts or refuses cleanly
    if extract_answer(text) is not None:
        try:
            answer_to_actions(extract_answer(text), "turn")
        except ValueError:
            pass


def test_extract_answer_finds_only_real_objects():
    assert extract_answer("") is None
    assert extract_answer("no json here at all") is None
    assert extract_answer('{"broken": ') is None
    assert extract_answer('prefix {"a": 1} suffix') == {"a": 1}
    assert extract_answer('```json\n{"diary": "x"}\n```') == {"diary": "x"}


def test_answer_to_actions_refuses_non_objects():
    with pytest.raises(ValueError):
        answer_to_actions(["not", "a", "dict"])
    assert answer_to_actions({}, "turn") == []


def test_server_survives_odd_requests():
    import urllib.error
    import urllib.request

    with PretendLLM(characters=("pretend-good",)) as p:
        def post(body: bytes):
            req = urllib.request.Request(
                p.url + "/v1/chat/completions", data=body,
                headers={"Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        status, _ = post(b"not json at all")
        assert status == 400
        status, body = post(json.dumps({"model": "pretend-unknown-character", "messages": []}).encode())
        assert status == 200 and b"[DONE]" in body  # unknown model falls back to good
        status, body = post(json.dumps({"model": "pretend-good", "messages": [{"role": "user", "content": "seat 1 phase: attack"}]}).encode())
        assert status == 200 and b"[DONE]" in body
        status, body = post(json.dumps({"model": "pretend-good", "stream": True, "messages": [{"role": "user", "content": "x" * 300_000}]}).encode())
        assert status == 200 and b"[DONE]" in body
        status, _ = post(json.dumps({"model": "pretend-good", "messages": [{"role": "user", "content": {"weird": "list"}}]}).encode())
        assert status == 200
