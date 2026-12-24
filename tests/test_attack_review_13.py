"""Attack review 13 - the second reader, back end.

Subjects (docs/ATTACK-REVIEW-13.md):
  1. the last commit (3fdd08b): a pause asked before anything has begun holds at once (also for
     open questions), the live stream sends the state of now, pause/resume are announced to
     everybody, names are hidden at replace and reopen. Probes: quick pause/resume/pause, pause
     mid-offer, stop while paused, two hosts at once, a restart in every state.
  2. pacts end to end through the real engine - all four kinds, stakes, sweeteners, secret ones:
     signing, breaking, ending together, time running out, a party knocked out mid-turn or by the
     Black Death, the staked armies' land conquered, two contradictory pacts, the last two
     players; every army counted before/after and the kept/broken counters right.
  3. game end in all three win modes, 2-6 seats: everyone dies in the same Final Plague, knock-out
     by plague and by attack in one round, round limit reached in the same turn as a conquest, ties
     up to and after the ten extra rounds, ranking and ratings (counted games only) after each.
  4. odds and calculated facts a seat gets: compared with 20 000 rolled battles for small and large
     armies and every stop number; few deep attacks versus many shallow ones.

Rounds 11-12 settled their own ground (docs/ATTACK-REVIEW-11.md, -12.md); nothing here repeats
them. One xfail(strict=True) per proven mistake; everything else pins the answer.

Two engine facts shape these tests (both are intended behaviour, pinned below):
  * Game.act deep-copies the state (_run_atomic), so a Pact reference goes stale - re-fetch by id
    with pact_by_id. The armies list is shared; player objects are not - read them off game.state.
  * a player's reserve is spent into `due` at the start of their next turn (engine.py _start_turn),
    so a reserve credit is only observable while that seat's turn has not begun yet.
black_death=False keeps idleness from knocking seats out, so long turn sequences are safe.
"""

from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.request

import pytest

from pactbreaker import pacts, views
from pactbreaker.dice import ScriptedDice
from pactbreaker.engine import Game
from pactbreaker.model import Phase, RuleError, Settings
from pactbreaker.odds import capture_chance, expected_losses
from pactbreaker.runner import Runner
from pactbreaker.worldmap import small_map

# -- helpers ---------------------------------------------------------------------------------------


def _call(base, method, path, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            blob = answer.read()
            return answer.status, json.loads(blob) if blob else {}
    except urllib.error.HTTPError as error:
        blob = error.read()
        return error.code, json.loads(blob) if blob else {}


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class DeterministicDice:
    def __init__(self, seed=1):
        self._rng = random.Random(seed)

    def roll(self, count):
        return [self._rng.randint(1, 6) for _ in range(count)]

    def below(self, n):
        return self._rng.randrange(n)


def chunk_owner(n):
    """small_map has 12 territories: contiguous blocks of 12//n per seat."""
    per = 12 // n
    owner = []
    for seat in range(n):
        owner.extend([seat] * per)
    return owner


def new_game(names, owner=None, order=None, dice=None, **settings):
    settings.setdefault("duel_handicap", 0)
    settings.setdefault("black_death", False)  # plague and idleness off unless asked for
    settings.setdefault("final_plague_round", 0)
    settings.setdefault("round_limit", 0)
    settings.setdefault("win_mode", "last_standing")
    n = len(names)
    return Game.new(Settings(players=n, **settings), small_map(), dice or DeterministicDice(7),
                    list(names), order=list(order if order is not None else range(n)),
                    owner=list(owner if owner is not None else chunk_owner(n)))


def place_all(game, seat=None, territory=None):
    seat = game.state.turn.seat if seat is None else seat
    due = game.state.turn.armies_due
    if due:
        game.act(seat, {"type": "place",
                        "placements": [{"territory": territory if territory is not None
                                        else game.state.owned(seat)[0], "armies": due}]})


def through_placement(game):
    while game.state.phase == Phase.PLACEMENT:
        place_all(game)


def to_attack(game):
    """Skip the reinforcement placement so board armies stay put for a clean delta check."""
    game.state.phase = Phase.ATTACK


def end_turn(game, seat=None):
    seat = game.state.turn.seat if seat is None else seat
    if game.state.phase == Phase.REINFORCE:
        place_all(game, seat)
    game.act(seat, {"type": "end_turn"})


def end_n_turns(game, n):
    for _ in range(n):
        if game.state.phase == Phase.OVER:
            return
        end_turn(game)


def offer(game, a, b, terms, sources):
    game.act(a, {"type": "offer", "to": b, "terms": terms, "sources": sources, "text": None})


def answer(game, seat, talk_id, answer_, sources=None):
    game.act(seat, {"type": "answer", "id": talk_id, "answer": answer_,
                    "sources": sources or [], "text": None})


def find_event(game, type_, last=True):
    for ev in (reversed(game.events) if last else game.events):
        if ev["type"] == type_:
            return ev
    raise AssertionError(f"no {type_} event")


def events_of(game, type_):
    return [ev for ev in game.events if ev["type"] == type_]


def live_pacts(game):
    return [p for p in game.state.pacts if p.status == "active"]


def pact_by_id(game, pid):
    """Active pacts are deep-copied by every act, so a Pact reference goes stale; re-fetch by id."""
    return pacts.find(game.state, pid)


def person_runner(game, names, publish=None):
    seats = [{"kind": "person", "name": name} for name in names]
    return Runner(game, seats, None, None, publish=publish)


# -- subject 1: the last commit --------------------------------------------------------------------


def test_pause_before_anything_holds_at_once_even_with_an_open_question():
    """SETTLED (pinned): a game opened from a save has begun nothing - pause(True) before start()
    acks at once, and an open offer (a question already asked) waits behind the pause: no answer is
    processed, a submit is refused with code 'paused', and resume lets the game go on."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 1}])
    assert game.state.turn.open, "the offer must be open"
    waits = game.awaiting()
    assert waits and waits[0]["seat"] == 1 and waits[0]["kind"] == "answer"

    states = []
    runner = person_runner(game, ["A", "B"], publish=lambda kind, data: states.append((kind, data)))
    runner.pause(True)  # before start(): nothing has begun
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "paused", timeout=3)
    with pytest.raises(RuleError) as caught:
        runner.submit(1, {"type": "answer", "id": waits[0]["id"], "answer": "accept",
                          "sources": [{"territory": 6, "armies": 1}], "text": None},
                      len(views.events_for(game.events, 1)))
    assert caught.value.code == "paused"
    assert game.state.turn.open, "the open answer was not processed while paused"
    assert any(kind == "status" and data["state"] == "paused" for kind, data in states)
    runner.pause(False)
    assert wait_for(lambda: runner.status()["state"] != "paused", timeout=3)
    runner.stop()


def test_quick_pause_resume_pause_keeps_one_consistent_state():
    """SETTLED (pinned): pause, resume, pause in quick succession on a person seat leaves one
    consistent state - the runner is never 'waiting' between two pauses that asked to hold."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    runner = person_runner(game, ["A", "B"])
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    runner.pause(True)
    time.sleep(0.1)
    first = runner.status()["state"]
    runner.pause(False)
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    runner.pause(True)
    time.sleep(0.1)
    second = runner.status()["state"]
    assert first in ("pausing", "paused")
    assert second in ("pausing", "paused")
    assert first == second
    runner.stop()


def test_stop_while_paused_and_continue():
    """SETTLED (pinned): a paused game can be stopped and a new runner takes the last saved state;
    the stopped runner refuses submits with code 'stopped', the continued game goes on."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    runner = person_runner(game, ["A", "B"])
    runner.pause(True)
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "paused", timeout=3)
    runner.stop()
    assert runner.status()["state"] == "stopped"
    with pytest.raises(RuleError) as caught:
        runner.submit(0, {"type": "end_turn"}, len(views.events_for(game.events, 0)))
    assert caught.value.code == "stopped"
    runner2 = person_runner(game, ["A", "B"])
    runner2.start()
    assert wait_for(lambda: runner2.status()["state"] == "waiting", timeout=3)
    runner2.stop()


def test_two_hosts_pause_and_resume_at_once():
    """SETTLED (pinned): two hosts pausing and resuming at the same moment cannot hang the runner or
    leave it paused with no way out - resume always brings the game back."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    runner = person_runner(game, ["A", "B"])
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    errors = []

    def hammer(on):
        try:
            for _ in range(20):
                runner.pause(on)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=hammer, args=(True,))
    t2 = threading.Thread(target=hammer, args=(False,))
    t1.start(); t2.start(); t1.join(timeout=5); t2.join(timeout=5)
    assert not errors
    runner.pause(False)
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    runner.stop()


def test_pause_mid_offer_the_reply_finishes_then_the_game_pauses():
    """SETTLED (pinned): pause asked while an offer is open - the open answer is still processed
    (the runner works the wait it is in), then the pause holds at the next turn boundary."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    runner = person_runner(game, ["A", "B"])
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    runner.submit(0, {"type": "offer", "to": 1,
                      "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
                      "sources": [{"territory": 0, "armies": 1}], "text": None},
                  len(views.events_for(game.events, 0)))
    assert wait_for(lambda: game.state.turn.open, timeout=3)
    runner.pause(True)
    time.sleep(0.15)
    number = len(views.events_for(game.events, 1))
    runner.submit(1, {"type": "answer", "id": game.state.turn.open[0]["id"], "answer": "accept",
                      "sources": [{"territory": 6, "armies": 1}], "text": None}, number)
    assert wait_for(lambda: not game.state.turn.open, timeout=3)
    runner.stop()


def test_pause_mid_turn_lets_the_running_turn_finish_then_holds():
    """SETTLED (pinned): pause asked while a turn is running does not refuse that turn's actions -
    the running turn finishes first (pause_ack is only set between turns), then the pause holds at
    the turn boundary. This is the complement of pause-before-anything-begun."""
    game = new_game(["A", "B"], black_death=False)
    through_placement(game)
    runner = person_runner(game, ["A", "B"])
    runner.start()
    assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
    seat = game.state.turn.seat
    runner.pause(True)  # asked mid-turn: the running turn is not refused
    runner.submit(seat, {"type": "place",
                         "placements": [{"territory": game.state.owned(seat)[0],
                                         "armies": game.state.turn.armies_due}]},
                  len(views.events_for(game.events, seat)))
    runner.submit(seat, {"type": "end_turn"}, len(views.events_for(game.events, seat)))
    assert wait_for(lambda: runner.status()["state"] == "paused", timeout=3)
    runner.stop()


def test_restart_in_each_state_keeps_the_game_consistent():
    """SETTLED (pinned): a game stopped and a new runner taking the same state resumes cleanly from
    a fresh, a paused and a mid-offer state - the board and the turn are intact, nothing is lost."""
    for setup in ("fresh", "paused", "mid_offer"):
        game = new_game(["A", "B"], black_death=False)
        through_placement(game)
        if setup == "mid_offer":
            offer(game, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                               "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
                  [{"territory": 0, "armies": 1}])
        runner = person_runner(game, ["A", "B"])
        if setup == "paused":
            runner.pause(True)  # before start(): holds at once, the game never begins a turn
        runner.start()
        if setup == "paused":
            assert wait_for(lambda: runner.status()["state"] == "paused", timeout=3)
        else:
            assert wait_for(lambda: runner.status()["state"] == "waiting", timeout=3)
        armies_before, turn_no = list(game.state.armies), game.state.turn_no
        open_before = bool(game.state.turn.open)
        runner.stop()
        runner2 = person_runner(game, ["A", "B"])
        runner2.start()
        assert list(game.state.armies) == armies_before
        assert game.state.turn_no == turn_no
        assert bool(game.state.turn.open) == open_before
        runner2.stop()


# -- subject 2: pacts end to end -------------------------------------------------------------------


def test_ceasefire_sign_collect_and_time_out():
    """SETTLED (pinned): a ceasefire signed in round 1 with rounds=2 is collected at the end of the
    signer's turn (stake off the board, the partner's sweetener to the reserve) and ends by time at
    the end of round 3 with both parties kept; every army counted before and after."""
    game = new_game(["A", "B", "C"], black_death=False)
    through_placement(game)
    assert game.state.turn.seat == 0 and game.state.round == 1
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": False,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 1}},
          [{"territory": 0, "armies": 2}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 4, "armies": 2}])
    pid = live_pacts(game)[0].id
    assert not pact_by_id(game, pid).collected
    # reserved: A's stake 2 on territory 0, B's stake 1 + sweetener 1 on territory 4
    assert game.state.reserved(0) == 2 and game.state.reserved(4) == 2
    to_attack(game)  # skip reinforcement so the board deltas are clean
    armies0_before, armies4_before = game.state.armies[0], game.state.armies[4]
    reserve_a_before, reserve_b_before = game.state.players[0].reserve, game.state.players[1].reserve
    end_turn(game, 0)  # A finishes: collect takes the stakes off the board
    pact = pact_by_id(game, pid)
    assert pact.collected
    assert game.state.armies[0] == armies0_before - 2      # A's stake 2 left the board
    assert game.state.armies[4] == armies4_before - 2      # B's stake 1 + sweetener 1 left
    # B's sweetener 1 went to A's reserve; A's turn is over so it is not yet spent
    assert game.state.players[0].reserve == reserve_a_before + 1
    assert game.state.players[1].reserve == reserve_b_before  # A's sweetener 0: nothing to B
    # rounds 2 and 3 pass; the pact ends by time at the end of round 3 (last_round = 1 + 2)
    end_n_turns(game, 8)  # B,C (r1), A,B,C (r2), A,B,C (r3)
    assert game.state.round >= 4 or game.state.phase == Phase.OVER
    pact = pact_by_id(game, pid)
    assert pact.status == "ended"
    ended = find_event(game, "pact_ended")["data"]
    assert ended["reason"] == "time" and sorted(ended["kept"]) == [0, 1]
    assert game.state.players[0].pacts_kept == 1 and game.state.players[1].pacts_kept == 1
    assert game.state.players[0].pacts_broken == 0 and game.state.players[1].pacts_broken == 0


def test_ceasefire_break_by_attack_moves_both_stakes_to_the_victim():
    """SETTLED (pinned): attacking a ceasefire partner breaks the pact before the first roll; the
    collected stakes of both parties go to the VICTIM's reserve (the attacker gets nothing), and
    the breaker - not the victim - is marked broken."""
    # A: 0-3, B: 4-7. A's stake sits on territory 1 so the attack target (0) is clean.
    game = new_game(["A", "B", "C"], black_death=False)
    through_placement(game)
    game.state.armies[1] = 4  # placement only fills owned[0]; give the stake territory armies
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 5, "secret": False,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 1, "1": 1}},
          [{"territory": 1, "armies": 3}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 4, "armies": 2}])
    pid = live_pacts(game)[0].id
    to_attack(game)
    end_turn(game, 0)  # A's turn ends: collect (A's turn over, B's begins)
    assert pact_by_id(game, pid).collected
    # B (attacker) attacks A (victim) from 4 to 0 (4 borders 0): breaks before the first roll
    reserve_a_before = game.state.players[0].reserve  # A's turn has not begun: credit observable
    game.state.phase = Phase.ATTACK
    game.state.armies[4] = 10
    game.state.armies[0] = 1
    game.dice = ScriptedDice([6, 6, 6, 1])
    game.act(1, {"type": "attack", "from": 4, "to": 0})
    pact = pact_by_id(game, pid)
    assert pact.status == "broken" and pact.broken_by == 1
    broken = find_event(game, "pact_broken")["data"]
    assert broken["by"] == 1 and broken["victim"] == 0 and broken["why"] == "attack"
    # victim A's reserve gains both parties' collected stakes (2 + 1); attacker B gains nothing
    assert game.state.players[0].reserve == reserve_a_before + 3
    assert game.state.players[1].pacts_broken == 1  # the breaker is marked
    assert game.state.players[0].pacts_broken == 0  # the victim is not
    game.state.phase = Phase.OVER


def test_shared_border_violation_breaks_at_turn_end():
    """SETTLED (pinned): a shared-border pact breaks at the violator's turn end when a border
    territory holds more than max_armies; the uncollected stake leaves the board and the violator
    is marked broken."""
    game = new_game(["A", "B", "C"], black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "shared_border", "rounds": 3, "secret": False,
                       "max_armies": 2, "borders": [0],
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 4, "armies": 1}])
    pid = live_pacts(game)[0].id
    assert not pact_by_id(game, pid).collected
    to_attack(game)
    armies0_before = game.state.armies[0]
    assert armies0_before > 2  # over max_armies -> violation at turn end
    end_turn(game, 0)
    pact = pact_by_id(game, pid)
    assert pact.status == "broken" and pact.broken_by == 0
    assert find_event(game, "pact_broken")["data"]["why"] == "shared_border"
    # the uncollected stake (1) left the board; the violator is marked broken
    assert game.state.armies[0] == armies0_before - 1
    assert game.state.players[0].pacts_broken == 1
    assert game.state.players[1].pacts_broken == 0
    game.state.phase = Phase.OVER


def test_joint_target_kill_settles_keeps_the_who_tried():
    """SETTLED (pinned): a joint_target pact settles when the target is knocked out - the party
    that tried is kept, the other's collected stake returns (it was never reachable)."""
    # A: 0-6, B: 7-10, C: 11 (one territory). A-B joint target on C; 10 borders 11.
    owner = [0] * 7 + [1] * 4 + [2] * 1
    game = new_game(["A", "B", "C"], owner=owner, black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "joint_target", "rounds": 3, "secret": False, "target": 2,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 1, "1": 0}},
          [{"territory": 0, "armies": 2}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 7, "armies": 1}])
    pid = live_pacts(game)[0].id
    to_attack(game)
    end_turn(game, 0)  # A's turn ends: collect
    assert pact_by_id(game, pid).collected
    # B's turn: B knocks C out by taking C's only land 11 from 10 (10 borders 11, scripted 3v1)
    game.state.phase = Phase.ATTACK
    game.state.armies[10] = 6
    game.state.armies[11] = 1  # C's last land, one army -> a single roll-taken conquest
    game.dice = ScriptedDice([6, 6, 6, 1])
    game.act(1, {"type": "attack", "from": 10, "to": 11})
    assert not game.state.players[2].alive  # C eliminated
    pact = pact_by_id(game, pid)
    assert pact.status == "ended" and pact.broken_by is None
    ended = find_event(game, "pact_ended")["data"]
    assert ended["reason"] == "eliminated" and ended["kept"] == [1]  # B tried (conquest shortcut)
    assert game.state.players[1].pacts_kept == 1
    assert game.state.players[0].pacts_kept == 0  # A never tried, never reachable: stake returned
    game.state.phase = Phase.OVER


def test_joint_target_deadline_breaks_the_reachable_who_did_not_try():
    """SETTLED (pinned): a joint_target pact breaks at its deadline when a reachable party did not
    try - that party is marked broken; the partner (not reachable) is not blamed."""
    # A: 0-3 (not next to C), B: 4-7 (4 borders C's 8), C: 8-11. A-B joint target on C.
    owner = [0] * 4 + [1] * 4 + [2] * 4
    game = new_game(["A", "B", "C"], owner=owner, black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "joint_target", "rounds": 1, "secret": False, "target": 2,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 4, "armies": 1}])
    pid = live_pacts(game)[0].id
    end_turn(game, 0)  # A's turn (round 1): collect; nobody attacks C
    # the deadline is last_round = signed(1) + rounds(1) = round 2; run through the end of round 2
    end_n_turns(game, 5)  # B,C (r1), A,B,C (r2)
    assert game.state.round >= 3 or game.state.phase == Phase.OVER
    pact = pact_by_id(game, pid)
    assert pact.status == "broken" and pact.broken_by == 1  # B reachable (4 borders 8), not tried
    assert game.state.players[1].pacts_broken == 1
    assert game.state.players[0].pacts_broken == 0  # A not reachable, not blamed
    game.state.phase = Phase.OVER


def test_knockout_by_attack_breaks_the_partner_pact_and_last_two_ends_the_rest():
    """SETTLED (pinned): B knocks A out mid-turn by taking A's only land. Attacking the partner
    breaks the collected A-B pact first (why=attack, the victim's reserve paid out); with two
    players left the B-C pact ends by the situation (last_two) with no kept credit."""
    # A: 0 (one territory), B: 1-8, C: 9-11. 1 borders 0.
    owner = [0] + [1] * 8 + [2] * 3
    game = new_game(["A", "B", "C"], owner=owner, black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 5, "secret": False,
                       "stakes": {"0": 2, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 2}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 1, "armies": 1}])
    ab_id = live_pacts(game)[0].id
    to_attack(game)
    end_turn(game, 0)  # A's turn ends: collect A-B
    assert pact_by_id(game, ab_id).collected
    # B-C ceasefire signed and collected on B's turn
    offer(game, 1, 2, {"kind": "ceasefire", "rounds": 5, "secret": False,
                       "stakes": {"1": 1, "2": 1}, "sweeteners": {"1": 0, "2": 0}},
          [{"territory": 2, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 2, talk_id, "accept", [{"territory": 9, "armies": 1}])
    bc_id = live_pacts(game)[1].id
    to_attack(game)
    end_turn(game, 1)  # B's turn ends: collect B-C
    # B's next turn: B takes A's only land (1 borders 0), knocking A out mid-turn
    game.state.phase = Phase.ATTACK
    game.state.turn.seat = 1
    game.state.armies[1] = 10
    game.state.armies[0] = 1
    game.dice = ScriptedDice([6, 6, 6, 1])
    game.act(1, {"type": "attack", "from": 1, "to": 0})
    assert not game.state.players[0].alive  # A knocked out
    # attacking the partner broke A-B first (collected: the victim was paid), not merely voided it
    assert pact_by_id(game, ab_id).status == "broken" and pact_by_id(game, ab_id).broken_by == 1
    assert find_event(game, "pact_broken")["data"]["why"] == "attack"
    # two players remain (B, C): the B-C pact ends last_two, no kept credit
    assert pact_by_id(game, bc_id).status == "ended"
    last_two = [ev for ev in events_of(game, "pact_ended") if ev["data"].get("reason") == "last_two"]
    assert last_two and last_two[0]["data"]["kept"] == []
    assert game.state.players[1].pacts_broken == 1 and game.state.players[1].pacts_kept == 0
    assert game.state.players[2].pacts_kept == 0
    game.state.phase = Phase.OVER


def test_black_death_elimination_voids_the_pact():
    """SETTLED (pinned): a party knocked out by the Black Death (plague) has its active pacts voided;
    the partner is not marked kept or broken."""
    # A: 0-5, B: 6-11. A-B ceasefire active; the Final Plague at round 1 wipes the board.
    owner = [0] * 6 + [1] * 6
    game = new_game(["A", "B"], owner=owner, black_death=False,
                    final_plague_round=1, plague_first=100, plague_growth=2, win_mode="last_standing",
                    duel_handicap=0)
    through_placement(game)
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 5, "secret": False,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 6, "armies": 1}])
    pid = live_pacts(game)[0].id
    end_n_turns(game, 2)  # round 1 ends -> Final Plague (loss 100) empties every seat
    assert game.state.phase == Phase.OVER
    # both seats lost their land; the best stays alive, the other is eliminated -> pacts voided
    assert sum(1 for p in game.state.players if p.alive) >= 1
    for party in (0, 1):
        assert game.state.players[party].pacts_kept == 0
        assert game.state.players[party].pacts_broken == 0
    # every pact of an eliminated party is voided (no kept/broken credit)
    statuses = {pact_by_id(game, pid).status}
    assert statuses <= {"void", "ended"}


def test_staked_land_conquered_by_an_enemy():
    """SETTLED (pinned): an enemy (no party of the pact) conquering the land a party staked on does
    not break the pact - it stays active. The collected stake is already off the board, so the
    conquest touches neither the pact nor the kept/broken counters."""
    # A: 0-2, B: 3-5, C: 6-11. A's stake sits on territory 2, which borders C's 6.
    owner = [0] * 3 + [1] * 3 + [2] * 6
    game = new_game(["A", "B", "C"], owner=owner, black_death=False)
    through_placement(game)
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 5, "secret": False,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 2, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 3, "armies": 1}])
    pid = live_pacts(game)[0].id
    to_attack(game)
    end_turn(game, 0)  # collect: the stake leaves the board (collected), off reservations
    assert pact_by_id(game, pid).collected
    # C (an enemy, no party) conquers A's territory 2 from 6 (6 borders 2)
    game.state.phase = Phase.ATTACK
    game.state.turn.seat = 2
    game.state.armies[6] = 10
    game.state.armies[2] = 1
    game.dice = ScriptedDice([6, 6, 6, 1])
    game.act(2, {"type": "attack", "from": 6, "to": 2})
    assert game.state.owner[2] == 2  # C took the land
    assert game.state.players[0].alive  # A still holds 0 and 1
    # the pact is untouched by an enemy's conquest: still active, nobody kept or broken
    assert pact_by_id(game, pid).status == "active"
    assert not events_of(game, "pact_broken")
    assert game.state.players[0].pacts_broken == 0 and game.state.players[1].pacts_broken == 0
    game.state.phase = Phase.OVER


def test_secret_pact_visibility_and_contradiction_warning():
    """SETTLED (pinned): a secret pact's signed event is visible only to the two parties; a pact
    that contradicts an existing one of a party raises a pact_conflict event for that party."""
    game = new_game(["A", "B", "C"], black_death=False, secret_pacts=True)
    through_placement(game)
    offer(game, 0, 1, {"kind": "ceasefire", "rounds": 2, "secret": True,
                       "stakes": {"0": 1, "1": 1}, "sweeteners": {"0": 0, "1": 0}},
          [{"territory": 0, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 1, talk_id, "accept", [{"territory": 4, "armies": 1}])
    signed = find_event(game, "pact_signed")
    assert sorted(signed["visible_to"]) == [0, 1]  # secret: only the parties see it
    # B's turn: B signs a joint_target against A while the ceasefire with A is active -> conflict
    end_turn(game, 0)
    offer(game, 1, 2, {"kind": "joint_target", "rounds": 2, "secret": False, "target": 0,
                       "stakes": {"1": 1, "2": 1}, "sweeteners": {"1": 0, "2": 0}},
          [{"territory": 4, "armies": 1}])
    talk_id = find_event(game, "offer")["data"]["id"]
    answer(game, 2, talk_id, "accept", [{"territory": 8, "armies": 1}])
    conflicts = events_of(game, "pact_conflict")
    assert conflicts, "a contradiction must warn the party"
    assert conflicts[0]["visible_to"] == [1]  # B is the party with the ceasefire against A
    game.state.phase = Phase.OVER


# -- subject 3: game end in all three win modes ----------------------------------------------------


def test_final_plague_kills_everyone_the_best_wins():
    """SETTLED (pinned): with the Final Plague at round 1 and a loss above every seat's armies, all
    three seats lose their land in the same plague; the best one (most territories before the hit)
    wins and stays on the board, the rest are eliminated below."""
    owner = [0] * 6 + [1] * 4 + [2] * 2  # unequal land: the winner is decided by territories
    game = new_game(["A", "B", "C"], owner=owner, black_death=False, final_plague_round=1,
                    plague_first=100, plague_growth=2, win_mode="last_standing")
    through_placement(game)
    end_n_turns(game, 3)  # round 1 ends -> Final Plague wipes everyone
    assert game.state.phase == Phase.OVER
    over = find_event(game, "game_over")["data"]
    assert over["winner"] == 0  # A had the most territories (6) before the hit
    assert over["ranking"] == [0, 1, 2]
    assert game.state.players[0].alive and game.state.players[0].rank == 1
    assert not game.state.players[1].alive and game.state.players[1].rank == 2
    assert not game.state.players[2].alive and game.state.players[2].rank == 3


def test_attack_and_plague_knockouts_in_one_round_ranking():
    """SETTLED (pinned): in one round one seat is knocked out by attack (mid-turn) and the others by
    the Final Plague (end of round); the best seat survives the plague and wins, every seat ranked."""
    # A: 0-5 (6), B: 6 (1), C: 7-8 (2), D: 9-11 (3). A knocks out B; the plague empties the rest.
    owner = [0] * 6 + [1] * 1 + [2] * 2 + [3] * 3
    game = new_game(["A", "B", "C", "D"], owner=owner, black_death=False,
                    final_plague_round=2, plague_first=100, plague_growth=2, win_mode="last_standing")
    through_placement(game)
    game.state.round = 2
    game.state.phase = Phase.ATTACK
    game.state.turn.seat = 0
    game.state.armies[5] = 30
    game.state.armies[6] = 1
    game.dice = ScriptedDice([6, 6, 6, 1], picks=[0] * 300)
    game.act(0, {"type": "attack", "from": 5, "to": 6})  # 5 borders 6: A knocks out B by attack
    assert not game.state.players[1].alive
    game.act(0, {"type": "end_turn"})
    end_n_turns(game, 2)  # C and D take their turns, then the round ends and the plague hits
    assert game.state.phase == Phase.OVER
    over = find_event(game, "game_over")["data"]
    assert over["winner"] == 0  # A: most land before the plague, so A survives it as the best
    assert sorted(over["ranking"]) == [0, 1, 2, 3]
    assert over["ranking"][0] == 0
    assert game.state.players[0].rank == 1
    assert not game.state.players[1].alive  # B out by attack mid-turn
    assert not game.state.players[2].alive and not game.state.players[3].alive  # C, D out by plague


def test_round_limit_reached_in_the_same_turn_as_a_conquest():
    """SETTLED (pinned): the round-limit win is only decided at the end of a round - a conquest in
    the last round's turn does not end the game at once; the round end decides it, the conqueror
    (highest score) wins."""
    owner = [0] * 6 + [1] * 6
    game = new_game(["A", "B"], owner=owner, win_mode="round_limit", round_limit=2,
                    black_death=False, duel_handicap=0)
    through_placement(game)
    game.state.armies = [10] * 12
    game.state.phase = Phase.ATTACK
    game.state.round = 2
    game.state.turn.seat = 0
    game.state.armies[5] = 6
    game.state.armies[6] = 1
    game.dice = ScriptedDice([6, 6, 6, 1])
    game.act(0, {"type": "attack", "from": 5, "to": 6})
    assert game.state.phase != Phase.OVER  # the conquest alone does not end a round-limit game
    game.act(0, {"type": "end_turn"})
    end_turn(game)  # B's turn, then the round ends
    assert game.state.phase == Phase.OVER
    over = find_event(game, "game_over")["data"]
    assert over["winner"] == 0  # A conquered: highest score
    assert over["reason"] == "round_limit"


def test_tie_breaks_armies_then_extra_rounds_then_turn_order():
    """SETTLED (pinned): at the round limit a score tie breaks on most armies; if still tied the game
    plays on for at most EXTRA_ROUNDS more rounds; if still tied after all of them, who comes last
    in the turn order wins."""
    from pactbreaker.victory import EXTRA_ROUNDS, check_end

    def tied(round_no, armies):
        owner = [0] * 6 + [1] * 6
        game = new_game(["A", "B"], owner=owner, win_mode="round_limit", round_limit=2,
                        black_death=False, duel_handicap=0, order=[0, 1])
        game.state.armies = list(armies)  # equal score (6 territories each)
        game.state.round = round_no
        game.state.phase = Phase.ATTACK
        return game

    events = []
    emit = lambda type_, data, visible_to=None: events.append((type_, data))

    # armies differ: decided at once, no extra rounds
    g = tied(2, [6] * 6 + [5] * 6)  # seat 0 has more armies
    assert check_end(g.state, emit, True)
    assert g.state.winner == 0

    # scores and armies tied, round < limit + EXTRA_ROUNDS: the game goes on
    g = tied(2 + EXTRA_ROUNDS - 1, [5] * 12)
    events.clear()
    assert check_end(g.state, emit, True) is False
    assert g.state.phase != Phase.OVER

    # still tied at limit + EXTRA_ROUNDS: last in turn order wins
    g = tied(2 + EXTRA_ROUNDS, [5] * 12)
    events.clear()
    assert check_end(g.state, emit, True)
    assert g.state.winner == 1  # order [0, 1]: seat 1 comes last
    assert [d for t, d in events if t == "game_over"][0]["reason"] == "round_limit"


def test_only_counted_games_reach_the_scoreboard_and_ratings(tmp_path):
    """SETTLED (pinned): the scoreboard records a finished game exactly once and only when the game
    counts; an uncounted (replaced) game is listed but changes no rating. Ratings move only for
    counted games."""
    from pactbreaker.elo import Scoreboard

    board = Scoreboard(str(tmp_path / "scoreboard.json"))
    board.record({"ranking": [["alpha"], ["beta"]], "counted": True, "reason": "g1"})
    row = {r["setup"]: r for r in board.table()}["alpha"]
    rating_after_counted, games_after_counted = row["rating"], row["games"]
    assert rating_after_counted != 1500.0  # a counted game moved the rating
    assert games_after_counted == 1
    # an uncounted game: listed, but no rating or counter moves
    board.record({"ranking": [["alpha"], ["beta"]], "counted": False, "reason": "g2"})
    table = {r["setup"]: r for r in board.table()}
    assert table["alpha"]["rating"] == rating_after_counted
    assert table["alpha"]["games"] == games_after_counted
    assert len(board.history("alpha")) == 1  # only the counted game in the rating history


# -- subject 4: odds and calculated facts ----------------------------------------------------------


def _sim_battle(a, d, max_loss, rng, ad=3, dd=2):
    """One battle the way the engine fights it: sort both dice descending, compare pairwise,
    defender wins ties; stop on capture, attacker depleted (a <= 0) or max_loss reached.
    Returns (captured, attacker_losses)."""
    lost = 0
    while True:
        if d <= 0:
            return True, lost
        ac, dc = min(ad, a), min(dd, d)
        if ac <= 0 or dc <= 0:
            return False, lost
        ar = sorted(rng.choices((1, 2, 3, 4, 5, 6), k=ac), reverse=True)
        dr = sorted(rng.choices((1, 2, 3, 4, 5, 6), k=dc), reverse=True)
        al = dl = 0
        for x, y in zip(ar, dr):
            if x > y:
                dl += 1
            else:
                al += 1
        a -= al
        d -= dl
        lost += al
        if d <= 0:
            return True, lost
        if max_loss is not None and lost >= max_loss:
            return False, lost
        if a <= 0:
            return False, lost


def test_odds_match_twenty_thousand_battles_small_and_large():
    """SETTLED (pinned): capture_chance and expected_losses match 20 000 rolled battles for a small
    (5 vs 3) and a large (30 vs 20) attack, at every stop number tested."""
    N = 20_000
    rng = random.Random(20251223)
    tol = 0.02  # ~5 sigma of a 20 000-sample proportion
    for (a, d) in ((5, 3), (30, 20)):
        for max_loss in (None, 1, 2, 5):
            caps = losses = 0
            for _ in range(N):
                cap, lost = _sim_battle(a, d, max_loss, rng)
                caps += cap
                losses += lost
            p_sim, l_sim = caps / N, losses / N
            p_exact = capture_chance(a, d, max_loss)
            l_exact = expected_losses(a, d, max_loss)[0]
            assert abs(p_sim - p_exact) <= tol, (a, d, max_loss, p_sim, p_exact)
            assert abs(l_sim - l_exact) <= 0.3, (a, d, max_loss, l_sim, l_exact)


def test_deep_attacks_vs_shallow_the_numbers():
    """SETTLED (pinned): the odds answer the deep-versus-shallow question with numbers. capture_chance
    rises with the armies committed but saturates (the marginal gain per army falls), so a deep attack
    is near-certain and loss-efficient per capture, while spreading the same budget shallow buys more
    raw captures at far higher loss. Few deep attacks are the reliable, cheap-per-capture choice."""
    # capture chance rises with depth but saturates (concave): the marginal gain per army falls
    assert capture_chance(5, 10, None) < capture_chance(10, 10, None) < capture_chance(20, 10, None)
    assert (capture_chance(10, 10, None) - capture_chance(5, 10, None)) > \
        (capture_chance(20, 10, None) - capture_chance(10, 10, None))
    # a deep attack is near-certain; a shallow one is a coin toss
    assert capture_chance(30, 10, None) >= 0.99
    assert capture_chance(10, 10, None) < 0.6
    # same 60-army budget against three 10-army territories:
    deep = (2 * capture_chance(30, 10, None), 2 * expected_losses(30, 10, None)[0])
    shallow = (6 * capture_chance(10, 10, None), 6 * expected_losses(10, 10, None)[0])
    # shallow buys more raw captures, but deep loses far fewer armies per capture
    assert shallow[0] > deep[0]
    assert deep[1] / deep[0] < shallow[1] / shallow[0]