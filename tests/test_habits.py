"""Tests for habits.py: counts of one finished game, the HabitBook file and describe()."""

from __future__ import annotations

import hashlib
import json

import pytest

from pactbreaker import habits as H
from pactbreaker import simulate
from pactbreaker.bots import GreedyBot, TraitorBot
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.settings import make
from pactbreaker.worldmap import small_map


def bot_game(seed: int = 7):
    """One finished bot game over the small map; returns (events, seats)."""
    settings = make("quick", players=2)
    world = small_map()
    dice = SecretDice(hashlib.sha256(f"habits-{seed}".encode()).digest())
    game = Game.new(settings, world, dice, ["A", "B"])
    result = simulate.play(game, {0: GreedyBot(seed=seed), 1: TraitorBot(seed=seed + 1)}, max_actions=50_000)
    assert result["over"]
    return game.events, world


def independent_counts(events, world):
    """A second count, written another way: gather the events of each kind first, then count.

    Independent of habits() on purpose: no shared helper, no shared state rebuild beyond
    the owner list, and the attack odds are taken from the odds module the same way.
    """
    from pactbreaker import odds

    by_kind: dict[str, list[dict]] = {}
    for event in events:
        by_kind.setdefault(event["type"], []).append(event)

    owner = list(by_kind["game_started"][0]["data"]["owner"])
    seats = len(by_kind["game_started"][0]["data"]["order"])
    out = [{key: 0 for key in H.COUNT_KEYS} for _ in range(seats)]

    turns = [0] * seats
    for event in by_kind.get("turn_started", []):
        turns[event["seat"]] += 1

    # one pass in order: owners change through conquest and the plague emptying lands,
    # and every attack_started is followed by its attack_ended
    per = {s: {"attacks_started": 0, "attacks_won": 0, "attacks_low_chance": 0,
               "attacks_with_choice": 0, "attacks_vs_leader": 0, "attacks_vs_weakest": 0} for s in range(seats)}
    pending = []
    for event in events:
        kind, data = event["type"], event["data"]
        if kind == "conquered":
            owner[data["to"]] = event["seat"]
        elif kind in ("black_death", "final_plague"):
            for land in data.get("emptied", []):
                owner[land] = None
        if kind == "attack_started":
            attacker, defender = data["attacker"], data["defender"]
            pending.append((attacker, defender))
            per[attacker]["attacks_started"] += 1
            free = data["armies"] - 1
            chance = odds.capture_chance(free, data["defenders"]) if defender is not None else 1.0
            if chance < 0.5:
                per[attacker]["attacks_low_chance"] += 1
            if defender is not None:
                lands = {s: owner.count(s) for s in range(seats)}
                rivals = [n for s, n in lands.items() if n > 0 and s != attacker]
                if min(rivals) < max(rivals):  # somebody bigger and somebody smaller to choose from
                    per[attacker]["attacks_with_choice"] += 1
                    per[attacker]["attacks_vs_leader"] += lands[defender] == max(rivals)
                    per[attacker]["attacks_vs_weakest"] += lands[defender] == min(rivals)
        elif kind == "attack_ended" and pending:
            attacker, _defender = pending.pop()
            if data.get("captured"):
                per[attacker]["attacks_won"] += 1
    for seat in range(seats):
        out[seat].update(per[seat])
        out[seat]["turns"] = out[seat]["turns_with_talk"] = turns[seat]

    for event in by_kind.get("message", []):
        data = event["data"]
        if data["to"] == "all":
            out[data["from"]]["messages_public"] += 1
            out[data["from"]]["letters_public"] += len(data["text"])
        else:
            out[data["from"]]["messages_private"] += 1
            out[data["from"]]["letters_private"] += len(data["text"])
    for event in by_kind.get("offer", []):
        out[event["data"]["from"]]["pacts_offered"] += 1
        out[event["data"]["to"]]["offers_received"] += 1
    for event in by_kind.get("answer", []):
        if event["data"].get("answer") == "accept":
            out[event["data"]["from"]]["offers_accepted"] += 1
    for event in by_kind.get("pact_ended", []):
        for seat in event["data"].get("kept", []):
            out[seat]["pacts_kept"] += 1
    last_rounds = {}
    for event in by_kind.get("pact_signed", []):
        pid = event["data"]["pact_id"]
        last_rounds[pid] = event["round"] + event["data"]["terms"]["rounds"]
    for event in by_kind.get("pact_broken", []):
        data = event["data"]
        out[data["by"]]["pacts_broken"] += 1
        if last_rounds.get(data["pact_id"]) == event["round"]:
            out[data["by"]]["pacts_broken_last_round"] += 1
    for event in by_kind.get("conquered", []):
        out[event["seat"]]["lands_taken"] += 1
    eliminated = {event["data"]["seat"]: event["round"] for event in by_kind.get("eliminated", [])}
    last_round = max(event["round"] for event in events)
    for seat in range(seats):
        out[seat]["rounds_lived"] = eliminated.get(seat, last_round)
    over = by_kind.get("game_over", [])
    if over and isinstance(over[-1]["data"].get("winner"), int):
        out[over[-1]["data"]["winner"]]["games_won"] += 1
    # regions: every land of a region owned by one seat, counted once per seat
    counted = set()
    for event in by_kind.get("conquered", []):
        seat = event["seat"]
        for region in range(len(world.regions)):
            members = [t.id for t in world.territories if t.region == region]
            if members and all(owner[t] == seat for t in members) and (seat, region) not in counted:
                counted.add((seat, region))
                out[seat]["regions_completed"] += 1
    return out


def test_bot_game_counts_match_independent_count():
    events, world = bot_game()
    got = H.habits(events, [{"kind": "bot"}, {"kind": "bot"}], world)
    want = independent_counts(events, world)
    assert len(got) == len(want) == 2
    for seat in range(2):
        for key in H.COUNT_KEYS:
            assert got[seat][key] == want[seat][key], (seat, key, got[seat][key], want[seat][key])
    # the game really has the things it counts
    assert sum(c["turns"] for c in got) > 0
    assert sum(c["attacks_started"] for c in got) > 0


def test_sum_over_seats_fits_the_game():
    events, world = bot_game(seed=11)
    seats = H.habits(events, [None, None], world)
    kinds: dict[str, int] = {}
    for event in events:
        kinds[event["type"]] = kinds.get(event["type"], 0) + 1
    assert sum(c["turns"] for c in seats) == kinds["turn_started"]
    assert sum(c["attacks_started"] for c in seats) == kinds["attack_started"]
    assert sum(c["lands_taken"] for c in seats) == kinds["conquered"]
    assert sum(c["messages_public"] + c["messages_private"] for c in seats) == kinds.get("message", 0)
    assert sum(c["pacts_offered"] for c in seats) == kinds.get("offer", 0)
    assert sum(c["offers_received"] for c in seats) == sum(c["pacts_offered"] for c in seats)
    assert sum(c["attacks_won"] for c in seats) <= sum(c["attacks_started"] for c in seats)
    assert sum(c["games_won"] for c in seats) <= 1


def event(no, round_no, seat, kind, **data):
    return {"no": no, "round": round_no, "turn_no": 1, "seat": seat, "type": kind, "visible_to": None, "data": data}


def test_pact_kept_and_broken():
    events = [
        event(1, 1, 0, "game_started", order=[0, 1], owner=[0, 0, 1, 1], armies=[2, 2, 2, 2], names=["A", "B"]),
        # seat 0 signs a two-round pact with seat 1 in round 2; it expires kept in round 4
        event(2, 2, 0, "pact_signed", pact_id="p1", a=0, b=1, terms={"kind": "ceasefire", "rounds": 2}),
        event(3, 4, 1, "pact_ended", pact_id="p1", reason="time", kept=[0, 1]),
        # seat 1 signs another two-round pact in round 3 and breaks it in its last round (5)
        event(4, 3, 1, "pact_signed", pact_id="p2", a=0, b=1, terms={"kind": "ceasefire", "rounds": 2}),
        event(5, 5, 0, "pact_broken", pact_id="p2", by=0, victim=1, terms={"kind": "ceasefire", "rounds": 2}, why="attack"),
        event(6, 5, 1, "game_over", winner=1, ranking=[1, 0], reason="round_limit"),
    ]
    seats = H.habits(events, [None, None])
    assert seats[0]["pacts_kept"] == 1 and seats[1]["pacts_kept"] == 1
    assert seats[0]["pacts_broken"] == 1 and seats[0]["pacts_broken_last_round"] == 1
    assert seats[1]["pacts_broken"] == 0
    assert seats[1]["games_won"] == 1 and seats[0]["games_won"] == 0
    assert seats[0]["rounds_lived"] == 5 and seats[1]["rounds_lived"] == 5


def test_habit_book_same_game_twice(tmp_path):
    book = H.HabitBook(tmp_path / "habits.json")
    entries = [{"setup": "m|xhigh|", "counts": {"turns": 3, "attacks_started": 2}}]
    book.add("g1", entries)
    book.add("g1", entries)  # the same game again: nothing changes
    rows = book.entries()
    assert len(rows) == 1
    assert rows[0]["games"] == 1
    assert rows[0]["counts"]["turns"] == 3
    book.add("g2", entries)
    assert book.entries()[0]["games"] == 2
    assert book.entries()[0]["counts"]["turns"] == 6
    # the file holds the game ids and reloads the same
    again = H.HabitBook(tmp_path / "habits.json")
    assert again.entries() == book.entries()


def test_habit_book_broken_file(tmp_path):
    path = tmp_path / "habits.json"
    path.write_text("{not json at all", encoding="utf-8")
    book = H.HabitBook(path)  # a broken file starts empty instead of failing
    assert book.entries() == []
    book.add("g1", [{"setup": "m||", "counts": {"turns": 1}}])
    assert json.loads(path.read_text(encoding="utf-8"))["games"] == ["g1"]
    # a file of the wrong shape too
    path.write_text('{"games": 5}', encoding="utf-8")
    assert H.HabitBook(path).entries() == []
    # and a missing one
    assert H.HabitBook(tmp_path / "nope" / "habits.json").entries() == []


def test_describe_numbers_and_words():
    counts = {"pacts_kept": 8, "pacts_broken": 2, "attacks_started": 10, "attacks_low_chance": 6,
              "attacks_vs_leader": 5, "attacks_vs_weakest": 1, "offers_received": 4, "offers_accepted": 3,
              "letters_public": 100, "letters_private": 50, "turns": 14, "turns_with_talk": 10,
              "attacks_with_choice": 8}
    said = H.describe(counts, games=3)
    assert said["numbers"]["keeps_its_word"] == {"value": 0.8, "yes": 8, "of": 10}
    assert said["numbers"]["boldness"]["value"] == 0.6
    assert said["numbers"]["talks"]["value"] == 15.0
    assert said["numbers"]["hunts_the_leader"] == {"value": 0.62, "yes": 5, "of": 8}
    assert "keeps its word" in said["style"] and "bold" in said["style"]
    assert len(said["style"]) <= 3
    # fewer than five cases: no word at all
    few = H.describe({"pacts_kept": 3, "pacts_broken": 1, "attacks_started": 4, "turns": 4}, games=1)
    assert few["style"] == []
    # nothing at all
    empty = H.describe({}, games=0)
    assert empty["style"] == []
    assert empty["numbers"]["keeps_its_word"] == {"value": None, "yes": 0, "of": 0}


def test_habits_odd_inputs():
    assert H.habits([], None) == []
    # no game_started: nothing can be rebuilt, every seat stays at zero
    assert H.habits([event(1, 1, 0, "turn_started", armies_due=2)], [None]) == [{k: 0 for k in H.COUNT_KEYS}]
    broken = [None, "x", {"type": "conquered", "data": None}, {"no": 1, "type": "game_started", "data": {"owner": [0], "armies": [1], "order": [0], "names": ["A"]}},
              {"type": "attack_started", "data": {"attacker": 0, "defender": None, "armies": 2, "defenders": 0}},
              {"type": "attack_ended", "data": {"captured": True}}]
    seats = H.habits(broken, [None])
    assert seats[0]["attacks_started"] == 1 and seats[0]["lands_taken"] == 0
    assert H.habits([event(1, 1, 0, "turn_started", armies_due=1)], [None, None]) == [
        {k: 0 for k in H.COUNT_KEYS}, {k: 0 for k in H.COUNT_KEYS}]


def _attack_game(owner, defender, **more):
    seats = max(owner) + 1
    start = {"no": 1, "round": 1, "type": "game_started", "data": {"owner": owner, "armies": [3] * len(owner), "order": list(range(seats)),
                                                                   "names": ["x"] * seats}}
    turn = {"no": 2, "round": 1, "seat": 0, "type": "turn_started", "data": {}}
    fight = {"no": 3, "round": 1, "seat": 0, "type": "attack_started", "data": {"attacker": 0, "defender": defender, "armies": 3, "defenders": 3}}
    return H.habits([start, turn, fight], [None] * seats, **more)[0]


def test_leader_and_weakest_only_count_where_there_was_a_choice():
    alone = _attack_game([0, 0, 1, 1, 1], 1)  # one rival: nothing to choose
    assert (alone["attacks_with_choice"], alone["attacks_vs_leader"], alone["attacks_vs_weakest"]) == (0, 0, 0)
    same = _attack_game([0, 1, 1, 2, 2], 1)  # two rivals of one size: nothing to tell apart
    assert (same["attacks_with_choice"], same["attacks_vs_leader"]) == (0, 0)
    big = _attack_game([0, 0, 0, 0, 0, 1, 1, 2], 1)  # the attacker leads: the biggest rival is what counts
    assert (big["attacks_with_choice"], big["attacks_vs_leader"], big["attacks_vs_weakest"]) == (1, 1, 0)
    small = _attack_game([0, 1, 1, 2], 2)
    assert (small["attacks_vs_leader"], small["attacks_vs_weakest"]) == (0, 1)


def test_a_game_without_talk_says_nothing_about_talking():
    quiet = _attack_game([0, 1, 1, 2], 2, can_talk=False)
    assert quiet["turns"] == 1 and quiet["turns_with_talk"] == 0
    assert "silent" not in H.describe({"turns": 50, "turns_with_talk": 0})["style"]
    assert "silent" in H.describe({"turns": 50, "turns_with_talk": 50})["style"]
