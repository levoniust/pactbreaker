"""Dice-proof tests: honest bot games pass, every kind of fraud is caught."""

import copy
import hashlib
import json

import pytest
from hypothesis import given, settings as hypo_settings
from hypothesis import strategies as st

from pactbreaker import dice as dice_mod
from pactbreaker import engine, settings as settings_mod, verify as verify_mod
from pactbreaker import worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.model import Settings
from pactbreaker.simulate import play

NAMES = ["Ann", "Bob", "Cleo"]
ROTATIONS = [
    ("greedy", "opportunist", "defender"),
    ("opportunist", "greedy", "faker"),
    ("pacifist", "greedy", "defender"),
    ("traitor", "greedy", "opportunist"),
    ("random", "greedy", "opportunist"),
]


def play_game(seed, bots=None):
    """A real finished bot game; returns (events, settings, world)."""
    bots = bots or ROTATIONS[seed % len(ROTATIONS)]
    settings = settings_mod.make("standard", players=3)
    world = worldmap.small_map()
    key = hashlib.sha256(f"verify:{seed}".encode()).digest()
    game = engine.Game.new(settings, world, SecretDice(key), NAMES)
    play(game, {seat: BOTS[name](seed=seed * 10 + seat) for seat, name in enumerate(bots)})
    assert game.events and game.events[-1]["type"] == "dice_revealed"
    return copy.deepcopy(game.events), settings, world


@pytest.fixture()
def honest():
    return play_game(7)


def renumber(events):
    for i, event in enumerate(events):
        if isinstance(event, dict):
            event["no"] = i + 1
    return events


def first_roll_index(events):
    for i, event in enumerate(events):
        if event.get("type") == "roll":
            return i
    raise AssertionError("honest game has no rolls")


def check(events, settings, world, **kwargs):
    return verify_mod.verify(events, settings, world, **kwargs)


def any_match(problems, word):
    return any(word in p for p in problems)


# --- honest games ---------------------------------------------------------

def test_honest_game_passes(honest):
    events, settings, world = honest
    assert check(events, settings, world) == []


def test_honest_games_pass_for_100_seeds():
    seen_plague = False
    for seed in range(100):
        events, settings, world = play_game(seed)
        assert check(events, settings, world) == [], f"seed {seed}"
        seen_plague = seen_plague or any(e["type"] in ("black_death", "final_plague") for e in events)
    assert seen_plague, "100 seeds should exercise a plague gap at least once"


def test_plague_gap_is_allowed():
    for seed in range(30):
        events, settings, world = play_game(seed, ("pacifist", "pacifist", "greedy"))
        if any(e["type"] in ("black_death", "final_plague") for e in events):
            assert check(events, settings, world) == [], f"seed {seed}"
            return
    pytest.fail("no plague event in 30 pacifist games")


@hypo_settings(max_examples=20, deadline=None)
@given(st.integers(min_value=0, max_value=999))
def test_honest_games_pass_hypothesis(seed):
    events, settings, world = play_game(seed)
    assert check(events, settings, world) == []


# --- one die / one loss ---------------------------------------------------

def test_one_die_changed(honest):
    events, settings, world = honest
    roll = events[first_roll_index(events)]["data"]
    roll["attack"][0] = roll["attack"][0] % 6 + 1
    assert check(events, settings, world)


def test_one_die_changed_with_loss_recomputed(honest):
    events, settings, world = honest
    data = events[first_roll_index(events)]["data"]
    data["attack"][0] = data["attack"][0] % 6 + 1
    data["attack"] = sorted(data["attack"], reverse=True)
    data["attack_loss"] = sum(1 for a, d in zip(data["attack"], data["defend"]) if a <= d)
    data["defend_loss"] = sum(1 for a, d in zip(data["attack"], data["defend"]) if a > d)
    assert any_match(check(events, settings, world), "do not match")


def test_defence_die_changed(honest):
    events, settings, world = honest
    roll = events[first_roll_index(events)]["data"]
    roll["defend"][0] = roll["defend"][0] % 6 + 1
    assert check(events, settings, world)


def test_attack_loss_that_does_not_fit_the_dice(honest):
    events, settings, world = honest
    data = events[first_roll_index(events)]["data"]
    data["attack_loss"] += 1 if data["attack_loss"] == 0 else -1
    problems = check(events, settings, world)
    assert any_match(problems, "losses")


def test_defend_loss_that_does_not_fit_the_dice(honest):
    events, settings, world = honest
    data = events[first_roll_index(events)]["data"]
    data["defend_loss"] += 1 if data["defend_loss"] == 0 else -1
    assert any_match(check(events, settings, world), "losses")


def test_unsorted_dice_are_caught(honest):
    events, settings, world = honest
    for event in events:
        if event["type"] == "roll" and len(set(event["data"]["attack"])) > 1:
            event["data"]["attack"] = list(reversed(event["data"]["attack"]))
            break
    else:
        pytest.skip("no roll with distinct attack dice")
    assert check(events, settings, world)


# --- rolls removed, repeated, moved ----------------------------------------

def test_one_roll_left_out(honest):
    events, settings, world = honest
    del events[first_roll_index(events)]
    renumber(events)
    assert check(events, settings, world)


def test_middle_roll_left_out(honest):
    events, settings, world = honest
    rolls = [i for i, e in enumerate(events) if e["type"] == "roll"]
    del events[rolls[len(rolls) // 2]]
    renumber(events)
    assert check(events, settings, world)


def test_roll_repeated(honest):
    events, settings, world = honest
    i = first_roll_index(events)
    events.insert(i + 1, copy.deepcopy(events[i]))
    renumber(events)
    problems = check(events, settings, world)
    assert any_match(problems, "reuses") or any_match(problems, "goes back")


def test_position_moved_back(honest):
    events, settings, world = honest
    rolls = [e for e in events if e["type"] == "roll"]
    assert len(rolls) >= 2
    rolls[1]["data"]["position"] = rolls[0]["data"]["position"]
    assert check(events, settings, world)


def test_first_roll_position_altered(honest):
    events, settings, world = honest
    events[first_roll_index(events)]["data"]["position"] += 1
    assert check(events, settings, world)


# --- key and fingerprint ----------------------------------------------------

def test_wrong_key(honest):
    events, settings, world = honest
    events[-1]["data"]["key"] = bytes(range(32, 64)).hex()
    problems = check(events, settings, world)
    assert any_match(problems, "fingerprint") or any_match(problems, "do not match")


def test_wrong_fingerprint_at_start(honest):
    events, settings, world = honest
    events[0]["data"]["fingerprint"] = hashlib.sha256(b"not the key").hexdigest()
    assert any_match(check(events, settings, world), "fingerprint")


def test_wrong_fingerprint_at_reveal(honest):
    events, settings, world = honest
    events[-1]["data"]["fingerprint"] = "0" * 64
    assert any_match(check(events, settings, world), "fingerprint")


def test_missing_dice_revealed(honest):
    events, settings, world = honest
    events = events[:-1]
    assert any_match(check(events, settings, world), "dice_revealed")


def test_dice_revealed_not_last(honest):
    events, settings, world = honest
    events.append({"no": len(events) + 1, "round": 1, "turn_no": 0, "seat": 0,
                   "type": "turn_started", "visible_to": None, "data": {}})
    assert check(events, settings, world)


def test_bad_key_shapes(honest):
    events, settings, world = honest
    for bad in ("zz", "abcd", 123, None, "a" * 63):
        tampered = copy.deepcopy(events)
        tampered[-1]["data"]["key"] = bad
        assert check(tampered, settings, world), bad


# --- dice_changed -----------------------------------------------------------

def _copy_events(base_events, new_key):
    """Prefix of an honest game, then a dice_changed and one fresh roll at position 0."""
    prefix = copy.deepcopy(base_events[: first_roll_index(base_events) + 1])
    new_dice = SecretDice(new_key)
    changed = {"round": 1, "turn_no": 0, "seat": 0, "type": "dice_changed",
               "visible_to": None, "data": {"fingerprint": new_dice.fingerprint()}}
    replay = SecretDice(new_key, 0)
    start = replay.position
    attack = sorted(replay.roll(3), reverse=True)
    defend = sorted(replay.roll(2), reverse=True)
    roll = {"round": 1, "turn_no": 0, "seat": 0, "type": "roll", "visible_to": None,
            "data": {"from": 0, "to": 1, "attack": attack, "defend": defend,
                     "attack_loss": sum(1 for a, d in zip(attack, defend) if a <= d),
                     "defend_loss": sum(1 for a, d in zip(attack, defend) if a > d),
                     "position": start}}
    revealed = {"round": 1, "turn_no": 0, "seat": 0, "type": "dice_revealed",
                "visible_to": None, "data": {"key": new_key.hex(), "fingerprint": new_dice.fingerprint()}}
    return renumber(prefix + [changed, roll, revealed])


def test_dice_changed_unmarked_is_fraud(honest):
    events, settings, world = honest
    copy_events = _copy_events(events, bytes(range(32, 64)))
    assert any_match(check(copy_events, settings, world), "dice_changed")


def test_dice_changed_marked_copy_checks_only_new_dice(honest):
    events, settings, world = honest
    problems = check(_copy_events(events, bytes(range(32, 64))), settings, world, is_copy=True)
    assert problems and all(p.startswith("note:") for p in problems)


def test_dice_changed_marked_copy_marks_pre_change_rolls_unchecked(honest):
    events, settings, world = honest
    copy_events = _copy_events(events, bytes(range(32, 64)))
    copy_events[first_roll_index(copy_events)]["data"]["attack"][0] = 6  # old key: cannot be checked
    problems = check(copy_events, settings, world, is_copy=True)
    assert all(p.startswith("note:") for p in problems)


def test_dice_changed_marked_copy_catches_new_die(honest):
    events, settings, world = honest
    copy_events = _copy_events(events, bytes(range(32, 64)))
    copy_events[-2]["data"]["attack"][0] = copy_events[-2]["data"]["attack"][0] % 6 + 1
    assert any(not p.startswith("note:") for p in check(copy_events, settings, world, is_copy=True))


def test_dice_changed_first_roll_must_start_at_zero(honest):
    events, settings, world = honest
    copy_events = _copy_events(events, bytes(range(32, 64)))
    copy_events[-2]["data"]["position"] = 5
    assert check(copy_events, settings, world, is_copy=True)


def test_dice_changed_wrong_fingerprint(honest):
    events, settings, world = honest
    copy_events = _copy_events(events, bytes(range(32, 64)))
    copy_events[-3]["data"]["fingerprint"] = "0" * 64
    assert any_match(check(copy_events, settings, world, is_copy=True), "fingerprint")


# --- odd inputs: never crash, always problems ------------------------------

@pytest.mark.parametrize("bad", [None, [], "events", 42, [{}], [{"type": "roll"}],
                                 [{"type": "game_started", "data": {}}], [{"type": "dice_revealed", "data": {}}]])
def test_odd_events_do_not_crash(bad):
    problems = verify_mod.verify(bad, Settings(), worldmap.small_map())
    assert isinstance(problems, list) and problems and all(isinstance(p, str) for p in problems)


def test_odd_roll_data_do_not_crash(honest):
    events, settings, world = honest
    for bad_data in ({"attack": "abc", "defend": [], "position": -1},
                     {"attack": [7], "defend": [True], "position": "0", "attack_loss": 0, "defend_loss": 0},
                     {"attack": [3], "defend": [2], "position": 0, "attack_loss": "x", "defend_loss": 0},
                     {"attack": [3], "defend": [2], "position": 0}):
        tampered = copy.deepcopy(events)
        tampered[first_roll_index(tampered)]["data"] = bad_data
        problems = check(tampered, settings, world)
        assert isinstance(problems, list) and problems


def test_missing_settings_or_world_do_not_crash(honest):
    events, _, _ = honest
    assert verify_mod.verify(events, None, None)


@hypo_settings(max_examples=15, deadline=None)
@given(st.lists(st.integers(min_value=-2, max_value=8), min_size=0, max_size=5),
       st.lists(st.integers(min_value=-1, max_value=7), min_size=0, max_size=4))
def test_mutated_roll_never_crashes(attack, defend):
    events, settings, world = play_game(7)
    tampered = copy.deepcopy(events)
    tampered[first_roll_index(tampered)]["data"] = {
        "from": 0, "to": 1, "attack": attack, "defend": defend,
        "attack_loss": 0, "defend_loss": 0, "position": 0}
    assert isinstance(check(tampered, settings, world), list)


# --- CLI: EXPORT_FILE -------------------------------------------------------

def _write_export(tmp_path, payload, name="export.json"):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def test_cli_accepts_game_to_dict_export(honest, tmp_path):
    events, settings, world = honest
    # Rebuild a Game.to_dict()-shaped export from a fresh game with the same key.
    key = hashlib.sha256(b"verify:7").digest()
    game = engine.Game.new(settings, world, SecretDice(key), NAMES)
    play(game, {seat: BOTS[name](seed=7 * 10 + seat)
                for seat, name in enumerate(ROTATIONS[7 % len(ROTATIONS)])})
    assert verify_mod.main([_write_export(tmp_path, game.to_dict())]) == 0


def test_cli_accepts_separate_settings_and_world_export(honest, tmp_path):
    events, settings, world = honest
    payload = {"events": events, "settings": settings.to_dict(), "world": world.to_dict()}
    assert verify_mod.main([_write_export(tmp_path, payload)]) == 0


def test_cli_accepts_events_only_export(honest, tmp_path):
    events, _, _ = honest
    assert verify_mod.main([_write_export(tmp_path, events)]) == 0


def test_cli_rejects_tampered_export(honest, tmp_path):
    events, settings, world = honest
    events[first_roll_index(events)]["data"]["defend"][0] = 1
    payload = {"events": events, "settings": settings.to_dict(), "world": world.to_dict()}
    assert verify_mod.main([_write_export(tmp_path, payload)]) == 1


def test_cli_accepts_marked_copy_export(honest, tmp_path):
    events, settings, world = honest
    payload = {"events": _copy_events(events, bytes(range(32, 64))),
               "settings": settings.to_dict(), "world": world.to_dict(),
               "meta": {"counted": False}}
    assert verify_mod.main([_write_export(tmp_path, payload)]) == 0


def test_cli_rejects_unmarked_copy_export(honest, tmp_path):
    events, settings, world = honest
    payload = {"events": _copy_events(events, bytes(range(32, 64))),
               "settings": settings.to_dict(), "world": world.to_dict()}
    assert verify_mod.main([_write_export(tmp_path, payload)]) == 1


def test_cli_unreadable_files():
    assert verify_mod.main([]) == 2
    assert verify_mod.main(["/no/such/export.json"]) == 2


def _plague_before_first_roll():
    from pactbreaker import simulate
    from pactbreaker.bots import BOTS

    for seed in range(200):
        game = simulate._build_game(3, 5, seed, "mixed", {"idle_turns": 1, "final_plague_round": 6})
        bots = {s: BOTS[("pacifist", "pacifist", "greedy")[(s + seed) % 3]](seed=seed) for s in range(3)}
        while game.awaiting():
            seat = game.awaiting()[0]["seat"]
            game.act(seat, bots[seat].act(game, seat))
        kinds = [e["type"] for e in game.events]
        if "roll" in kinds and "black_death" in kinds[: kinds.index("roll")]:
            yield game


def test_plague_before_the_first_roll_is_honest():
    """Found by random games: the check called these games cheated."""
    found = 0
    for game in _plague_before_first_roll():
        assert verify_mod.verify(game.events, game.state.settings, game.state.world) == []
        found += 1
        if found == 10:
            return
    pytest.fail("no game with an early plague")


@pytest.mark.parametrize("which", ["first", "later"])
def test_dice_skipped_behind_a_plague_are_found(which):
    """A host could draw on until the dice please it and blame the plague for the gap."""
    from pactbreaker.dice import SecretDice

    for game in _plague_before_first_roll():
        events = game.events
        rolls = [i for i, e in enumerate(events) if e["type"] == "roll"]
        if which == "later":
            rolls = [i for a, i in zip(rolls, rolls[1:]) if any(e["type"] == "black_death" for e in events[a:i])]
        if rolls:
            break
    key = bytes.fromhex(events[-1]["data"]["key"])
    data = events[rolls[0]]["data"]
    dice = SecretDice(key, data["position"] + 400)
    data["position"] += 400
    data["attack"] = sorted(dice.roll(len(data["attack"])), reverse=True)
    data["defend"] = sorted(dice.roll(len(data["defend"])), reverse=True)
    wins = [a > d for a, d in zip(data["attack"], data["defend"])]
    data["attack_loss"], data["defend_loss"] = wins.count(False), wins.count(True)
    problems = verify_mod.verify(events, game.state.settings, game.state.world)
    assert any("too big for the plague" in p or "first roll starts" in p for p in problems), problems
