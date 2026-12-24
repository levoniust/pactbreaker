"""How the models play: plain counts over all finished games (CONTRACTS.md, the Events table).

`habits(events, seats, world)` counts one finished game per seat from its full event list:
turns, attacks (started, won, low chance, against the leader, against the weakest), pacts
(offered, received, accepted, kept, broken), talk (public and private messages and their
letters), rounds lived, lands taken, regions completed and the one game won. Owners and
armies are rebuilt from the events exactly as the engine changes them (conquered,
armies_left, black_death, final_plague); nothing is guessed.

`HabitBook(path)` keeps those counts per setup — the same key as Scoreboard in elo.py —
in one JSON file, written safely (a new file, then os.replace), every game at most once,
and it survives a missing or broken file. `describe(counts)` turns the counts of one setup
into the numbers and the at most three style words the Scores page shows; no word without
at least five cases behind it. Standard library only; no names of people are ever used.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import odds

__all__ = ["habits", "HabitBook", "describe", "COUNT_KEYS"]

#: every counter habits() produces, so the book and the tests know the fixed set
COUNT_KEYS = (
    "turns", "turns_with_talk",
    "attacks_started", "attacks_with_choice", "attacks_won", "attacks_low_chance", "attacks_vs_leader", "attacks_vs_weakest",
    "pacts_offered", "offers_received", "offers_accepted",
    "pacts_kept", "pacts_broken", "pacts_broken_last_round",
    "messages_public", "messages_private", "letters_public", "letters_private",
    "rounds_lived", "lands_taken", "regions_completed", "games_won",
)

# The dice of the engine default (model.py); events do not carry them, so the odds use these.
_ATTACK_DICE = 3
_DEFEND_DICE = 2

# Style words, each by one fixed rule; a word needs at least five cases behind it.
_STYLE_RULES = (
    # (word, the habit it reads, rule on (value, its entry), minimum cases behind it)
    ("keeps its word", "keeps_its_word", lambda v, c: v >= 0.7, 5),
    ("breaks pacts", "keeps_its_word", lambda v, c: v <= 0.3, 5),
    ("bold", "boldness", lambda v, c: v >= 0.5, 5),
    ("careful", "boldness", lambda v, c: v <= 0.2, 5),
    ("hunts the leader", "hunts_the_leader", lambda v, c: v >= 0.5, 5),
    ("picks on the weak", "picks_on_the_weak", lambda v, c: v >= 0.5, 5),
    ("talkative", "talks", lambda v, c: v >= 100, 5),
    ("silent", "talks", lambda v, c: v < 10, 5),
)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _empty_counts(seats: int) -> list[dict[str, int]]:
    return [{key: 0 for key in COUNT_KEYS} for _ in range(seats)]


def habits(events: list[dict], seats: list[dict] | None, world: Any = None,
           attack_dice: int = _ATTACK_DICE, defend_dice: int = _DEFEND_DICE,
           can_talk: bool = True) -> list[dict]:
    """One dict of plain counts per seat, from the full event list of one finished game.

    `seats` is the list of seat specs (only its length is used); `world` is the WorldMap,
    needed for regions completed. The odds of every attack come from odds.py with the
    armies the attacker had before the first roll (the `armies` of the attack_started
    event minus the one army that must stay behind); a land with no defenders is taken
    without dice and counts as a sure chance. Attacks against the leader and the weakest
    compare the defender with the attacker's other living rivals at that moment, and only
    where there was a choice: at least two rivals, not all of the same size. `can_talk` is
    False for a game without messages: its turns say nothing about how much a model talks.
    """
    events = events if isinstance(events, list) else []
    n_seats = len(seats) if isinstance(seats, list) and seats else 0
    owner: list[int | None] = []
    armies: list[int] = []
    counts = _empty_counts(max(n_seats, 1))
    open_attacks: list[dict] = []  # attack_started waits for its attack_ended, one at a time
    pacts: dict[Any, dict] = {}  # pact_id -> {"last_round": int}
    done_regions: set[tuple[int, int]] = set()  # (seat, region id) already completed
    eliminated_round: dict[int, int] = {}
    final_round = 0
    winner: int | None = None
    started = False

    def lands_of(seat: int) -> int:
        return sum(1 for o in owner if o == seat)

    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        seat = event.get("seat")
        round_no = event.get("round") if _is_int(event.get("round")) else 0
        if _is_int(round_no) and round_no > final_round:
            final_round = round_no
        if kind == "game_started" and not started:
            started = True
            owner = [o if _is_int(o) else None for o in data.get("owner") or []]
            armies = [a if _is_int(a) else 0 for a in data.get("armies") or []]
            if not n_seats:
                n_seats = max(len(data.get("order") or []), len(data.get("names") or [])) or len(owner)
                counts = _empty_counts(n_seats)
            continue
        if not started:
            continue  # nothing to rebuild without the start
        if not _is_int(seat):
            seat = None

        if kind == "placed":
            for entry in data.get("placements") or []:
                if isinstance(entry, dict) and _is_int(entry.get("territory")) and _is_int(entry.get("armies")):
                    t = entry["territory"]
                    if 0 <= t < len(armies):
                        armies[t] += entry["armies"]
        elif kind == "moved":
            frm, dst, n = data.get("from"), data.get("to"), data.get("armies")
            if _is_int(frm) and _is_int(dst) and _is_int(n) and 0 <= frm < len(armies) and 0 <= dst < len(armies):
                armies[frm] = max(0, armies[frm] - n)
                armies[dst] += n
        elif kind == "conquered":
            frm, dst, n = data.get("from"), data.get("to"), data.get("armies")
            if _is_int(frm) and _is_int(dst) and _is_int(n) and 0 <= frm < len(armies) and 0 <= dst < len(armies):
                armies[frm] = max(0, armies[frm] - n)
                armies[dst] = n
                owner[dst] = seat
                if _is_int(seat):
                    counts[seat]["lands_taken"] += 1
                    if world is not None:
                        region = _region_of(world, dst)
                        if region is not None and _region_complete(world, region, owner):
                            if (seat, region) not in done_regions:
                                done_regions.add((seat, region))
                                counts[seat]["regions_completed"] += 1
        elif kind == "armies_left":
            for entry in data.get("territories") or []:
                if isinstance(entry, list) and len(entry) == 2 and _is_int(entry[0]) and _is_int(entry[1]):
                    t, n = entry
                    if 0 <= t < len(armies):
                        armies[t] = max(0, armies[t] - n)  # a pact leaves at least one army
        elif kind in ("black_death", "final_plague"):
            for entry in data.get("territories") or []:
                if isinstance(entry, list) and len(entry) == 2 and _is_int(entry[0]) and _is_int(entry[1]):
                    t, n = entry
                    if 0 <= t < len(armies):
                        armies[t] = max(0, armies[t] - n)
            for t in data.get("emptied") or []:
                if _is_int(t) and 0 <= t < len(owner):
                    armies[t] = 0
                    owner[t] = None
        elif kind == "turn_started" and _is_int(seat) and seat < len(counts):
            counts[seat]["turns"] += 1
            counts[seat]["turns_with_talk"] += 1 if can_talk else 0
        elif kind == "attack_started":
            attacker = data.get("attacker")
            defender = data.get("defender")
            src_armies = data.get("armies")
            defenders = data.get("defenders")
            if not (_is_int(attacker) and 0 <= attacker < len(counts)):
                continue
            open_attacks.append({"attacker": attacker, "defender": defender if _is_int(defender) else None})
            counts[attacker]["attacks_started"] += 1
            free = src_armies - 1 if _is_int(src_armies) else 0  # one army must always stay behind
            chance = odds.capture_chance(max(0, free), defenders if _is_int(defenders) else 0,
                                         attack_dice=attack_dice, defend_dice=defend_dice)
            if chance < 0.5:
                counts[attacker]["attacks_low_chance"] += 1
            if _is_int(defender) and defender < len(counts):
                rivals = [lands_of(s) for s in range(len(counts)) if s != attacker and lands_of(s) > 0]
                if len(set(rivals)) > 1:
                    counts[attacker]["attacks_with_choice"] += 1
                    most, least = max(rivals), min(rivals)
                    if lands_of(defender) == most:
                        counts[attacker]["attacks_vs_leader"] += 1
                    if lands_of(defender) == least:
                        counts[attacker]["attacks_vs_weakest"] += 1
        elif kind == "attack_ended":
            if open_attacks:
                attack = open_attacks.pop()  # attacks happen one after another
                if attack["attacker"] < len(counts) and data.get("captured") is True:
                    counts[attack["attacker"]]["attacks_won"] += 1
        elif kind == "message":
            frm, to, text = data.get("from"), data.get("to"), data.get("text")
            if _is_int(frm) and frm < len(counts):
                letters = len(text) if isinstance(text, str) else 0
                if to == "all":
                    counts[frm]["messages_public"] += 1
                    counts[frm]["letters_public"] += letters
                elif _is_int(to):
                    counts[frm]["messages_private"] += 1
                    counts[frm]["letters_private"] += letters
        elif kind == "offer":
            frm, to = data.get("from"), data.get("to")
            if _is_int(frm) and frm < len(counts):
                counts[frm]["pacts_offered"] += 1
            if _is_int(to) and to < len(counts):
                counts[to]["offers_received"] += 1
        elif kind == "answer":
            frm = data.get("from")
            if _is_int(frm) and frm < len(counts) and data.get("answer") == "accept":
                counts[frm]["offers_accepted"] += 1
        elif kind == "pact_signed":
            pact_id = data.get("pact_id")
            terms = data.get("terms") if isinstance(data.get("terms"), dict) else {}
            rounds = terms.get("rounds")
            if pact_id is not None and _is_int(rounds) and rounds >= 1:
                pacts[pact_id] = {"last_round": round_no + rounds}
        elif kind == "pact_broken":
            by = data.get("by")
            if _is_int(by) and by < len(counts):
                counts[by]["pacts_broken"] += 1
                pact = pacts.get(data.get("pact_id"))
                if pact and round_no == pact["last_round"]:
                    counts[by]["pacts_broken_last_round"] += 1
        elif kind == "pact_ended":
            for kept_seat in data.get("kept") or []:
                if _is_int(kept_seat) and 0 <= kept_seat < len(counts):
                    counts[kept_seat]["pacts_kept"] += 1
        elif kind == "eliminated":
            dead = data.get("seat")  # the envelope seat is the player who was active, not the one out
            if _is_int(dead):
                eliminated_round[dead] = round_no
        elif kind == "game_over":
            w = data.get("winner")
            winner = w if _is_int(w) else None

    for s in range(len(counts)):
        counts[s]["rounds_lived"] = eliminated_round.get(s, final_round) if started else 0
    if winner is not None and 0 <= winner < len(counts):
        counts[winner]["games_won"] += 1
    if not n_seats:
        return []
    return counts[:n_seats]


def _region_of(world: Any, territory: int) -> int | None:
    try:
        regions = world.territories[territory].region
    except (AttributeError, IndexError, TypeError):
        return None
    return regions if _is_int(regions) else None


def _region_complete(world: Any, region: int, owner: list[int | None]) -> bool:
    members = world.region_members(region)
    return bool(members) and all(owner[t] is not None and owner[t] == owner[members[0]] for t in members)


class HabitBook:
    """One JSON file with the habit counts of every counted game, per setup.

    `add(game_id, entries)` takes one finished game: `entries` is a list of
    {"setup": key, "counts": {...}} from habits(). A game id is kept, so the same game
    added twice counts once. Every write goes to a new file first and then replaces the
    old one, like Scoreboard; a missing or broken file starts an empty book instead of
    failing.
    """

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"games": [], "setups": {}}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return  # missing or broken: an empty book, the games can be recorded again
        if not isinstance(data, dict) or not isinstance(data.get("games"), list):
            return
        setups = data.get("setups")
        if not isinstance(setups, dict):
            return
        for value in setups.values():
            if not isinstance(value, dict) or not _is_int(value.get("games")) \
                    or not isinstance(value.get("counts"), dict):
                return
        self._data = data

    def add(self, game_id: str, entries: list[dict]) -> None:
        """Add one finished game; a game id already in the book changes nothing."""
        if not isinstance(game_id, str) or not game_id:
            raise ValueError("game_id must be a non-empty string")
        with self._lock:
            if game_id in self._data["games"]:
                return
            merged: dict[str, dict[str, int]] = {}
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                setup, counts = entry.get("setup"), entry.get("counts")
                if not isinstance(setup, str) or not isinstance(counts, dict):
                    continue
                slot = merged.setdefault(setup, {})
                for key, value in counts.items():
                    if isinstance(key, str) and _is_int(value):
                        slot[key] = slot.get(key, 0) + value
            new = copy.deepcopy(self._data)
            for setup, counts in merged.items():
                slot = new["setups"].setdefault(setup, {"games": 0, "counts": {}})
                slot["games"] += 1
                for key, value in counts.items():
                    slot["counts"][key] = slot["counts"].get(key, 0) + value
            new["games"].append(game_id)
            try:
                self._save(new)
            except Exception:
                return  # the file stays as it was; the game is not recorded, and nothing stops
            self._data = new

    def entries(self) -> list[dict]:
        """One row per setup seen so far: setup, games and its counts, by setup key."""
        with self._lock:
            return [{"setup": setup, "games": value["games"], "counts": dict(value["counts"])}
                    for setup, value in sorted(self._data["setups"].items())]

    def _save(self, data: dict[str, Any]) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=1, sort_keys=True)
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise


def _share(yes: int, of: int) -> dict[str, Any]:
    return {"value": round(yes / of, 2) if of else None, "yes": yes, "of": of}


def describe(counts: dict, games: int = 0) -> dict:
    """The shown numbers with their counts for one setup, and at most three style words.

    Every number carries the cases behind it ({"value": 0.8, "yes": 8, "of": 10}); a word
    only appears when its fixed rule holds and at least five cases stand behind it.
    `counts` is the summed counts of one setup from HabitBook.entries().
    """
    counts = counts if isinstance(counts, dict) else {}

    def get(key: str) -> int:
        value = counts.get(key)
        return value if _is_int(value) and value >= 0 else 0

    attacks = get("attacks_started")
    kept, broken = get("pacts_kept"), get("pacts_broken")
    letters = get("letters_public") + get("letters_private")
    turns = get("turns_with_talk")
    choices = get("attacks_with_choice")
    received = get("offers_received")
    numbers = {
        "keeps_its_word": _share(kept, kept + broken),
        "boldness": _share(get("attacks_low_chance"), attacks),
        "hunts_the_leader": _share(get("attacks_vs_leader"), choices),
        "picks_on_the_weak": _share(get("attacks_vs_weakest"), choices),
        "says_yes": _share(get("offers_accepted"), received),
        "talks": {"value": round(letters / turns, 1) if turns else None, "letters": letters, "of": turns},
    }
    style: list[str] = []
    for word, habit, rule, minimum in _STYLE_RULES:
        if len(style) >= 3:
            break
        entry = numbers[habit]
        if entry["of"] < minimum or entry["value"] is None:
            continue
        if rule(entry["value"], entry):
            style.append(word)
    return {"numbers": numbers, "style": style, "games": games}
