"""Proof that the dice are honest.

The revealed key must fit the fingerprint promised at the start (or, in a
copy, the fingerprint of the last ``dice_changed`` event). Replaying
``SecretDice(key, position)`` must give exactly the dice of every ``roll``
event, positions may only move forward, and a gap between rolls is allowed
only after a plague event picked armies, or before the first roll of a game
(the start shuffles). In a copy, rolls before the last ``dice_changed`` were
rolled with the old key, so they cannot be checked against the revealed one:
that is reported as a note, not as fraud, when the game is marked as a copy.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

from .dice import SecretDice
from .model import Settings, WorldMap


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value,bool)


def _data(event: Any) -> dict:
    if isinstance(event, dict) and isinstance(event.get("data"), dict):
        return event["data"]
    return {}


def _is_hex64(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        return len(bytes.fromhex(value)) == 32
    except ValueError:
        return False


def _fingerprint_of(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()


def _expected_losses(attack: list[int], defend: list[int]) -> tuple[int, int]:
    attack_loss = defend_loss = 0
    for a_die, d_die in zip(attack, defend):
        if a_die > d_die:
            defend_loss += 1
        else:
            attack_loss += 1
    return attack_loss, defend_loss


def _shuffle_like(dice: SecretDice, values: list) -> list:
    """The engine's shuffle: below(i+1) for i descending, swapping in place."""
    values = list(values)
    for i in range(len(values) - 1, 0, -1):
        j = dice.below(i + 1)
        values[i], values[j] = values[j], values[i]
    return values


def _deal_owner(shuffled: list, order: list, base: int, n: int) -> list:
    owner: list = [None] * n
    for pos, seat in enumerate(order):
        for k in range(base):
            owner[shuffled[pos * base + k]] = seat
    return owner


def _expected_first_positions(key: bytes, started: list[int], events: list, territory_count: int | None) -> set[int]:
    """Positions the first roll may start at, given the start shuffles in game_started.

    Game.new shuffles the order and/or deals the territories with the dice
    when they are not supplied explicitly, and consumes nothing when they
    are. Accept a first-roll position if any of those four cases reproduces
    the recorded order and owner. Empty set: game_started is too damaged to
    pin the start, so no extra problem is reported for it.
    """
    if not started or territory_count is None:
        return set()
    data = _data(events[started[0]])
    names, order, owner = data.get("names"), data.get("order"), data.get("owner")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        return set()
    num_players = len(names)
    if not isinstance(order, list) or len(order) != num_players or not all(_is_int(s) for s in order) \
            or set(order) != set(range(num_players)):
        return set()
    if not isinstance(owner, list) or len(owner) != territory_count \
            or not all(v is None or (_is_int(v) and 0 <= v < num_players) for v in owner):
        return set()
    base = territory_count // num_players
    expected: set[int] = set()
    try:
        replay = SecretDice(key, 0)
        shuffled_order = _shuffle_like(replay, list(range(num_players)))
        if shuffled_order == order:
            expected.add(replay.position)  # order shuffled, owner explicit
            if base >= 1:
                dealt = _deal_owner(_shuffle_like(replay, list(range(territory_count))), order, base, territory_count)
                if dealt == owner:
                    expected.add(replay.position)  # both shuffled
        replay = SecretDice(key, 0)
        if base >= 1:
            dealt = _deal_owner(_shuffle_like(replay, list(range(territory_count))), order, base, territory_count)
            if dealt == owner:
                expected.add(replay.position)  # order explicit, owner shuffled
        # Both explicit consumes nothing. If a shuffle also reproduces the
        # recorded order/owner, an explicit setup handed exactly that result
        # is indistinguishable, so 0 stays a possible explanation.
        expected.add(0)
    except Exception:
        return set()
    return expected


def _armies_taken(data: dict) -> int:
    lost = data.get("territories")
    return sum(max(0, t[1]) for t in lost if isinstance(t, list) and len(t) == 2 and _is_int(t[1])) \
        if isinstance(lost, list) else 0


def _picks_limit(picks: int) -> int:
    """Most stream bytes `picks` random choices can need. A byte is refused with a chance below 1/2 and then drawn
    again, so more than this never happens by chance (below 1 in 2**64); a bigger gap means skipped dice."""
    return 64 + 8 * picks if picks > 0 else 0


def _marked_in_events(events: list) -> bool:
    """A copy marking carried in the events themselves (not in the store meta)."""
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "game_started":
            continue
        data = _data(event)
        if data.get("counted") is False:
            return True
        if any(data.get(k) for k in ("copy", "is_copy", "forked", "fork")):
            return True
    return False


def _meta_is_copy(meta: Any) -> bool:
    if not isinstance(meta, dict):
        return False
    if meta.get("counted") is False:
        return True
    return any(meta.get(k) for k in ("copy", "is_copy", "forked", "fork"))


def verify(events: list[dict], settings: Settings, world: WorldMap, *, is_copy: bool = False) -> list[str]:
    """Problems with the dice proof, empty when the game is honest.

    In a marked copy the entry ``note: ...`` reports the rolls before the
    last ``dice_changed`` that cannot be checked; notes are not fraud.
    ``is_copy`` carries the marking a store export has in its meta, which
    ``verify`` alone cannot see; a marking in ``game_started`` also counts.
    """
    problems: list[str] = []
    if not isinstance(events, list) or not events:
        return ["no events to verify"]
    if settings is None or world is None:
        problems.append("settings and world are required to verify a game")

    for index, event in enumerate(events):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            problems.append(f"event {index + 1} is not a dict with a string type")

    if any(isinstance(e, dict) and "no" in e for e in events):
        for index, event in enumerate(events):
            if not isinstance(event, dict) or not _is_int(event.get("no")) or event["no"] != index + 1:
                problems.append(f"event at index {index} should have no={index + 1}")
                break

    def indices(kind: str) -> list[int]:
        return [i for i, e in enumerate(events) if isinstance(e, dict) and e.get("type") == kind]

    started = indices("game_started")
    if not started:
        problems.append("no game_started event")
    elif started[0] != 0:
        problems.append("game_started is not the first event")
    if len(started) > 1:
        problems.append("more than one game_started event")

    revealed = indices("dice_revealed")
    if not revealed:
        problems.append("no dice_revealed event: the dice key was never revealed")
    elif revealed[-1] != len(events) - 1:
        problems.append("dice_revealed is not the last event")
    if len(revealed) > 1:
        problems.append("more than one dice_revealed event")

    changed = indices("dice_changed")
    marked = bool(is_copy) or _marked_in_events(events)
    if changed and not marked:
        problems.append("dice_changed event in a game that is not marked as a copy")

    # The key and the fingerprint it must fit.
    key: bytes | None = None
    revealed_fp: str | None = None
    if revealed:
        data = _data(events[revealed[-1]])
        raw_key = data.get("key")
        if not _is_hex64(raw_key):
            problems.append("dice_revealed has no 32-byte hex key")
        else:
            key = bytes.fromhex(raw_key)  # type: ignore[arg-type]
        raw_fp = data.get("fingerprint")
        if not _is_hex64(raw_fp):
            problems.append("dice_revealed has no valid fingerprint")
        else:
            revealed_fp = raw_fp  # type: ignore[assignment]
        if key is not None and revealed_fp is not None and _fingerprint_of(key) != revealed_fp:
            problems.append("revealed key does not fit the fingerprint in dice_revealed")

    # The fingerprint the revealed key must fit: the last one promised.
    last_fp: str | None = None
    if changed:
        last_data = _data(events[changed[-1]])
        if not _is_hex64(last_data.get("fingerprint")):
            problems.append("dice_changed has no valid fingerprint")
        else:
            last_fp = last_data["fingerprint"]  # type: ignore[assignment]
    elif started:
        first_fp = _data(events[started[0]]).get("fingerprint")
        if not _is_hex64(first_fp):
            problems.append("game_started has no valid fingerprint")
        else:
            last_fp = first_fp  # type: ignore[assignment]
    if key is not None and last_fp is not None and _fingerprint_of(key) != last_fp:
        problems.append("revealed key does not fit the fingerprint promised at the start"
                        if not changed else "revealed key does not fit the last dice_changed fingerprint")
    if revealed_fp is not None and last_fp is not None and revealed_fp != last_fp:
        problems.append("dice_revealed fingerprint does not match the last promised fingerprint")

    # Only the segment after the last dice_changed can be checked against the
    # revealed key; earlier rolls used the old key, whose rolls we cannot replay.
    cut = changed[-1] if changed else -1
    if changed and marked and cut > 0:
        unchecked = sum(1 for e in events[:cut] if isinstance(e, dict) and e.get("type") == "roll")
        if unchecked:
            problems.append(f"note: {unchecked} roll(s) before the last dice_changed "
                            "cannot be checked against the revealed key")

    attack_limit = getattr(settings, "attack_dice", None) if settings is not None else None
    defend_limit = getattr(settings, "defend_dice", None) if settings is not None else None
    territory_count = len(world.territories) if world is not None and hasattr(world, "territories") else None

    prev_end: int | None = None
    plague_picks = 0  # armies the plague took since the last roll; each was picked with the same dice
    for index in range(cut + 1, len(events)):
        event = events[index]
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in ("black_death", "final_plague") and isinstance(event.get("data"), dict):
            plague_picks += _armies_taken(event["data"])
            continue
        if kind != "roll":
            continue
        data = _data(event)
        if not data and isinstance(event.get("data"), dict) is False:
            problems.append(f"roll event {index + 1} has no data")
            plague_picks = 0
            continue
        position = data.get("position")
        attack = data.get("attack")
        defend = data.get("defend")
        label = f"roll event {index + 1}"
        dice_ok = (
            isinstance(attack, list) and isinstance(defend, list)
            and 1 <= len(attack) and 1 <= len(defend)
            and all(_is_int(d) and 1 <= d <= 6 for d in attack + defend)
        )
        if not dice_ok:
            problems.append(f"{label} has invalid attack or defend dice")
        else:
            if attack != sorted(attack, reverse=True) or defend != sorted(defend, reverse=True):
                problems.append(f"{label} dice are not in descending order")
            if _is_int(attack_limit) and len(attack) > attack_limit:
                problems.append(f"{label} rolls {len(attack)} attack dice, more than the {attack_limit} allowed")
            if _is_int(defend_limit) and len(defend) > defend_limit:
                problems.append(f"{label} rolls {len(defend)} defence dice, more than the {defend_limit} allowed")
            if _is_int(data.get("attack_loss")) or _is_int(data.get("defend_loss")):
                if not (_is_int(data.get("attack_loss")) and _is_int(data.get("defend_loss"))):
                    problems.append(f"{label} has a non-integer loss")
                elif (data["attack_loss"], data["defend_loss"]) != _expected_losses(attack, defend):
                    problems.append(f"{label} losses {data['attack_loss']}/{data['defend_loss']} "
                                    f"do not follow from dice {attack} v {defend}")
            else:
                problems.append(f"{label} has no integer attack_loss/defend_loss")
        if territory_count is not None:
            for field in ("from", "to"):
                if not _is_int(data.get(field)) or not 0 <= data[field] < territory_count:  # type: ignore[index]
                    problems.append(f"{label} has an unknown {field} territory {data.get(field)!r}")
        if not _is_int(position) or position < 0:
            problems.append(f"{label} has no valid position {position!r}")
            plague_picks = 0
            continue
        if prev_end is None:
            if cut >= 0 and position != 0:
                problems.append(f"first roll after dice_changed starts at position {position}, not 0")
            elif cut < 0 and key is not None:
                expected = _expected_first_positions(key, started, events, territory_count)
                if expected and not any(0 <= position - e <= _picks_limit(plague_picks) for e in expected):
                    problems.append(f"first roll starts at position {position}, but the start shuffles "
                                    f"in game_started end at one of {sorted(expected)}")
        elif position < prev_end:
            problems.append(f"{label} position {position} goes back or reuses dice already used "
                            f"(previous roll ended at {prev_end})")
        elif position - prev_end > _picks_limit(plague_picks):
            problems.append(f"{label} position {position} leaves a gap of {position - prev_end} "
                            + ("that is too big for the plague before it" if plague_picks
                               else "with no plague event to explain it"))
        if key is not None and dice_ok:
            replay = SecretDice(key, position)  # type: ignore[arg-type]
            if sorted(replay.roll(len(attack)), reverse=True) != attack:
                problems.append(f"{label} attack dice {attack} do not match the revealed key at position {position}")
            if sorted(replay.roll(len(defend)), reverse=True) != defend:
                problems.append(f"{label} defence dice {defend} do not match the revealed key at position {position}")
            prev_end = replay.position
        plague_picks = 0
    return problems


def _settings_and_world(payload: Any) -> tuple[Settings | None, WorldMap | None]:
    """Settings/world from an export: Game.to_dict, or separate settings/world keys."""
    candidates = [payload]
    if isinstance(payload, dict):
        for key in ("game", "state"):
            if isinstance(payload.get(key), dict):
                candidates.append(payload[key])
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        settings = world = None
        if isinstance(candidate.get("settings"), dict):
            try:
                settings = Settings.from_dict(candidate["settings"])
            except Exception:
                settings = None
        if isinstance(candidate.get("world"), dict):
            try:
                world = WorldMap.from_dict(candidate["world"])
            except Exception:
                world = None
        if settings is not None and world is not None:
            return settings, world
        if settings is not None or world is not None:
            # Keep looking for the missing half in a nested candidate.
            if candidate is not candidates[-1]:
                continue
    return settings, world  # type: ignore[possibly-undefined]


def _load_export(path: str) -> tuple[list, Settings, WorldMap, bool]:
    with open(path, "rb") as handle:
        payload = json.loads(handle.read().decode("utf-8"))
    if isinstance(payload, list):
        from .worldmap import small_map

        return payload, Settings(), small_map(), False
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("export does not contain an events list")
    settings, world = _settings_and_world(payload)
    if settings is None:
        settings = Settings()
    if world is None:
        from .worldmap import small_map

        world = small_map()
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else None
    if meta is None and isinstance(payload.get("game"), dict) and isinstance(payload["game"].get("meta"), dict):
        meta = payload["game"]["meta"]
    return payload["events"], settings, world, _meta_is_copy(meta)


def main(argv: list[str] | None = None) -> int:
    """Verify an export file; 0 = honest (notes allowed), 1 = fraud, 2 = unreadable."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m pactbreaker.verify EXPORT_FILE", file=sys.stderr)
        return 2
    try:
        events, settings, world, is_copy = _load_export(args[0])
    except Exception as exc:  # unreadable file, bad JSON, bad shape: never a traceback for foreign data
        print(f"cannot read export: {exc}", file=sys.stderr)
        return 2
    problems = verify(events, settings, world, is_copy=is_copy)
    for problem in problems:
        print(problem)
    if not problems or all(p.startswith("note:") for p in problems):
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
