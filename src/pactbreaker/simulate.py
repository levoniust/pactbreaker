"""Play whole bot games and check, after every action, that no rule was broken."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter
from typing import Any

from .bots import BOTS

KNOWN_EVENT_TYPES = {
    "game_started",
    "turn_started",
    "placed",
    "attack_started",
    "roll",
    "conquered",
    "attack_ended",
    "moved",
    "talked",
    "message",
    "reply",
    "offer",
    "answer",
    "pact_signed",
    "pact_conflict",
    "armies_left",
    "pact_broken",
    "pact_ended",
    "black_death",
    "final_plague",
    "eliminated",
    "fallback",
    "turn_ended",
    "round_ended",
    "game_over",
}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _state_of(game: Any) -> Any:
    return getattr(game, "state", game)


def _phase_of(state: Any) -> str:
    value = getattr(_get(state, "phase", ""), "value", _get(state, "phase", ""))
    return str(value).lower()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _event_data(event: dict) -> dict:
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def _parse_placements(data: dict) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for item in data.get("placements") or []:
        if isinstance(item, dict):
            result.append((int(item.get("territory", item.get("t"))), int(item.get("armies", item.get("n", 0)))))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            result.append((int(item[0]), int(item[1])))
    return result


def _parse_territories(data: dict, key: str = "territories") -> list[tuple[int, int]] | None:
    raw = data.get(key)
    if raw is None:
        return None
    if isinstance(raw, dict):
        parsed: list[tuple[int, int]] = []
        for value in raw.values():
            if isinstance(value, (list, tuple)) and value and isinstance(value[0], (list, tuple)):
                for item in value:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        parsed.append((int(item[0]), int(item[1])))
            elif _is_int(value):
                return None  # counts per seat, not per territory
        return parsed
    if not isinstance(raw, (list, tuple)):
        return None
    parsed = []
    for item in raw:
        if isinstance(item, dict):
            tid = item.get("territory", item.get("t"))
            n = item.get("armies", item.get("n", item.get("count")))
            if tid is not None and n is not None:
                parsed.append((int(tid), int(n)))
        elif isinstance(item, (list, tuple)) and len(item) >= 2 and _is_int(item[0]):
            parsed.append((int(item[0]), int(item[1])))
        else:
            return None
    return parsed


def _pact_amounts(pact: Any, seat: int) -> tuple[int, int]:
    """(stake total, sweetener total) for ``seat`` from a pact (object or dict)."""

    def total(key: str) -> int:
        part = _get(pact, key, {}) or {}
        if isinstance(part, dict):
            entries = part.get(seat, part.get(str(seat), []))
        else:
            entries = []
        if isinstance(entries, dict):
            return int(entries.get("armies", 0) or 0)
        return sum(int(item[1]) for item in entries if isinstance(item, (list, tuple)) and len(item) >= 2)

    return total("stakes"), total("sweeteners")


def _find_pact(pacts: Any, pact_id: Any) -> Any | None:
    for pact in pacts or []:
        if _get(pact, "id") == pact_id:
            return pact
    return None


def _pact_broken_delta(before_pacts: Any, data: dict) -> tuple[int, list[tuple[int, int]] | None]:
    """Board-armies delta of a break, and per-territory removals if known exactly."""
    pact_id = data.get("pact_id")
    by = data.get("by")
    pact = _find_pact(before_pacts, pact_id)
    if pact is not None:
        if _get(pact, "collected", False):
            return 0, []
        stake, sweetener = _pact_amounts(pact, by) if _is_int(by) else (0, 0)
        per_territory: list[tuple[int, int]] = []
        for key in ("stakes", "sweeteners"):
            part = _get(pact, key, {}) or {}
            entries = part.get(by, part.get(str(by), [])) if isinstance(part, dict) else []
            for item in entries if isinstance(entries, list) else []:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    per_territory.append((int(item[0]), -int(item[1])))
        return -(stake + sweetener), per_territory
    terms = data.get("terms") if isinstance(data.get("terms"), dict) else {}
    if _is_int(by):
        delta = -(_amount(terms, "stakes", by) + _amount(terms, "sweeteners", by))
    else:
        delta = 0
    return delta, None  # amounts only, no territory breakdown


def _amount(terms: dict, key: str, seat: int) -> int:
    part = terms.get(key) if isinstance(terms, dict) else None
    if not isinstance(part, dict):
        return 0
    value = part.get(seat, part.get(str(seat), 0))
    return int(value or 0)


def _check_structure(state: Any, label: str) -> tuple[list, list]:
    owner = _get(state, "owner", None)
    armies = _get(state, "armies", None)
    if owner is None or armies is None:
        return [], []
    owner, armies = list(owner), list(armies)
    if len(owner) != len(armies):
        raise AssertionError(f"{label}: owner and armies have different lengths")
    world = _get(state, "world", None)
    territories = _get(world, "territories", None)
    if territories is not None and len(territories) and len(owner) != len(territories):
        raise AssertionError(f"{label}: {len(owner)} owners for {len(territories)} territories")
    players = _get(state, "players", None) or []
    seats = {_get(p, "seat") for p in players} if players else set()
    for tid, (o, n) in enumerate(zip(owner, armies)):
        if not _is_int(n) or n < 0:
            raise AssertionError(f"{label}: territory {tid} has invalid armies {n!r}")
        if o is not None and not _is_int(o):
            raise AssertionError(f"{label}: territory {tid} has invalid owner {o!r}")
        if seats and o is not None and o not in seats:
            raise AssertionError(f"{label}: territory {tid} owned by unknown seat {o}")
        if o is None and n != 0:
            raise AssertionError(f"{label}: unowned territory {tid} holds {n} armies")
        if o is not None and n < 1:
            raise AssertionError(f"{label}: territory {tid} owned by {o} has no armies")
    if players:
        for player in players:
            seat = _get(player, "seat")
            held = sum(1 for o in owner if o == seat)
            if _get(player, "alive", True) and held == 0:
                raise AssertionError(f"{label}: alive seat {seat} owns no territory")
            if not _get(player, "alive", True) and held:
                raise AssertionError(f"{label}: eliminated seat {seat} still owns {held} territories")
    return owner, armies


def check_invariants(before: dict, events: list[dict], game: Any) -> None:
    """Raise AssertionError if ``events`` broke a rule between ``before`` and ``game``."""
    if not isinstance(events, (list, tuple)):
        raise AssertionError("events must be a list")
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise AssertionError(f"malformed event: {event!r}")
    state = _state_of(game)
    _check_structure(state, "after")
    before_state = before
    if isinstance(before_state, dict) and isinstance(before_state.get("state"), dict):
        before_state = before_state["state"]
    if before_state is None or (isinstance(before_state, dict) and not before_state):
        return
    before_owner, before_armies = _check_structure(before_state, "before")
    after_owner, after_armies = _check_structure(state, "after")
    if not before_owner or not after_owner or len(before_owner) != len(after_owner):
        return

    types = [e["type"] for e in events]
    expected_delta = 0
    per_territory: dict[int, int] = {}
    per_territory_reliable = all(t in KNOWN_EVENT_TYPES for t in types)
    before_pacts = _get(before_state, "pacts", []) or []
    for event in events:
        data = _event_data(event)
        kind = event["type"]
        if kind == "placed":
            for tid, n in _parse_placements(data):
                expected_delta += n
                per_territory[tid] = per_territory.get(tid, 0) + n
        elif kind == "roll":
            loss = int(data.get("attack_loss", 0) or 0) + int(data.get("defend_loss", 0) or 0)
            expected_delta -= loss
            if "from" in data and "attack_loss" in data:
                per_territory[data["from"]] = per_territory.get(data["from"], 0) - int(data.get("attack_loss", 0) or 0)
            if "to" in data and "defend_loss" in data:
                per_territory[data["to"]] = per_territory.get(data["to"], 0) - int(data.get("defend_loss", 0) or 0)
        elif kind == "conquered":
            n = int(data.get("armies", 0) or 0)
            if "from" in data and "to" in data:
                per_territory[data["from"]] = per_territory.get(data["from"], 0) - n
                per_territory[data["to"]] = per_territory.get(data["to"], 0) + n
        elif kind == "moved":
            n = int(data.get("armies", 0) or 0)
            if "from" in data and "to" in data:
                per_territory[data["from"]] = per_territory.get(data["from"], 0) - n
                per_territory[data["to"]] = per_territory.get(data["to"], 0) + n
        elif kind == "armies_left":
            parsed = _parse_territories(data)
            if parsed is not None:
                for tid, n in parsed:
                    expected_delta -= n
                    per_territory[tid] = per_territory.get(tid, 0) - n
            else:
                expected_delta -= int(data.get("loss", data.get("armies", data.get("total", 0))) or 0)
                per_territory_reliable = False
        elif kind == "black_death":
            parsed = _parse_territories(data)
            if "loss" in data:
                expected_delta -= int(data.get("loss") or 0)
            elif parsed is not None:
                expected_delta -= sum(n for _, n in parsed)
            if parsed is not None:
                for tid, n in parsed:
                    per_territory[tid] = per_territory.get(tid, 0) - n
            else:
                per_territory_reliable = False
        elif kind == "final_plague":
            losses = data.get("losses")
            if isinstance(losses, dict):
                expected_delta -= sum(int(v or 0) for v in losses.values())
            else:
                parsed = _parse_territories(data)
                expected_delta -= sum(n for _, n in parsed) if parsed else 0
            parsed = _parse_territories(data)
            if parsed is not None:
                for tid, n in parsed:
                    per_territory[tid] = per_territory.get(tid, 0) - n
            else:
                per_territory_reliable = False
        elif kind == "pact_broken":
            delta, removals = _pact_broken_delta(before_pacts, data)
            expected_delta += delta
            if removals is None:
                per_territory_reliable = False
            else:
                for tid, delta_n in removals:
                    per_territory[tid] = per_territory.get(tid, 0) + delta_n
        elif kind == "game_started":
            pass  # handled below as a reset
        # Every other known event moves no armies on the board: signing and
        # ending a pact only reserve or return reserves, and turn/round
        # bookkeeping changes nothing by itself.

    if "game_started" in types:
        started = next(_event_data(e) for e in events if e["type"] == "game_started")
        raw = started.get("armies")
        if isinstance(raw, dict):
            expected_after = sum(int(v or 0) for v in raw.values())
        elif isinstance(raw, (list, tuple)):
            expected_after = sum(int(v or 0) for v in raw)
        else:
            return
        if sum(after_armies) != expected_after:
            raise AssertionError(f"game_started: total armies {sum(after_armies)} != {expected_after}")
        return

    actual_delta = sum(after_armies) - sum(before_armies)
    if actual_delta != expected_delta:
        raise AssertionError(
            f"total armies changed by {actual_delta}, explained only by {expected_delta} from {types}"
        )
    if per_territory_reliable:
        for tid in range(len(before_armies)):
            if after_armies[tid] - before_armies[tid] != per_territory.get(tid, 0):
                raise AssertionError(
                    f"territory {tid} armies changed by {after_armies[tid] - before_armies[tid]}, "
                    f"explained only by {per_territory.get(tid, 0)} from {types}"
                )
    emptied: set[int] = set()
    conquered: dict[int, Any] = {}
    for event in events:
        data = _event_data(event)
        if event["type"] in ("black_death", "final_plague"):
            emptied.update(t for t in data.get("emptied") or [] if _is_int(t))
        if event["type"] == "conquered" and "to" in data:
            conquered[data["to"]] = event.get("seat")
    for tid, (old, new) in enumerate(zip(before_owner, after_owner)):
        if old == new:
            continue
        if tid in conquered and (conquered[tid] is None or conquered[tid] == new):
            continue
        if new is None and tid in emptied:
            continue
        raise AssertionError(f"territory {tid} owner changed {old} -> {new} without a conquest or emptying event")


def _snapshot(game: Any) -> Any:
    to_dict = getattr(game, "to_dict", None)
    if callable(to_dict):
        try:
            return copy.deepcopy(to_dict())
        except Exception:
            pass
    state = _state_of(game)
    return {
        "owner": list(_get(state, "owner", []) or []),
        "armies": list(_get(state, "armies", []) or []),
        "players": copy.deepcopy(_get(state, "players", []) or []),
        "pacts": copy.deepcopy(_get(state, "pacts", []) or []),
        "phase": _phase_of(state),
        "round": _get(state, "round"),
        "turn_no": _get(state, "turn_no"),
        "winner": _get(state, "winner"),
    }


def _is_over(game: Any) -> bool:
    state = _state_of(game)
    return _phase_of(state) == "over" or _get(state, "winner") is not None


def _ranking(game: Any) -> list[int]:
    state = _state_of(game)
    players = _get(state, "players", []) or []
    owner = list(_get(state, "owner", []) or [])

    def key(player: Any) -> tuple:
        rank = _get(player, "rank")
        held = sum(1 for o in owner if o == _get(player, "seat"))
        return (0, rank, -held, _get(player, "seat")) if rank is not None else (1, 0, -held, _get(player, "seat"))

    return [_get(p, "seat") for p in sorted(players, key=key)]


def play(game: Any, bots: dict[int, Any], max_actions: int = 200_000) -> dict:
    """Play ``game`` with ``bots`` until it ends, checking invariants after every action."""
    if max_actions <= 0:
        raise ValueError("max_actions must be positive")
    if not bots:
        raise ValueError("play needs at least one bot")
    actions = 0
    seen_events = 0
    while actions < max_actions:
        if _is_over(game):
            break
        waiting: list = []
        awaiting = getattr(game, "awaiting", None)
        if callable(awaiting):
            try:
                waiting = list(awaiting() or [])
            except Exception:
                waiting = []
        if waiting:
            first = waiting[0]
            seat = first.get("seat") if isinstance(first, dict) else first
        else:
            turn = _get(_state_of(game), "turn", None)
            seat = _get(turn, "seat")
            if seat is None:
                raise RuntimeError("game is not over but no player is awaiting")
        if seat not in bots:
            raise KeyError(f"no bot for seat {seat}")
        before = _snapshot(game)
        action = bots[seat].act(game, seat)
        if not isinstance(action, dict) or "type" not in action:
            raise ValueError(f"bot for seat {seat} returned invalid action {action!r}")
        new_events = game.act(seat, action)  # RuleError from the engine propagates: nothing changed
        actions += 1
        new_events = list(new_events or [])
        seen_events += len(new_events)
        check_invariants(before, new_events, game)
    if not _is_over(game):
        raise RuntimeError(f"game did not finish within {max_actions} actions")
    state = _state_of(game)
    game_events = getattr(game, "events", None)
    total_events = len(game_events) if isinstance(game_events, (list, tuple)) else seen_events
    return {
        "winner": _get(state, "winner"),
        "ranking": _ranking(game),
        "actions": actions,
        "events": total_events,
        "event_count": total_events,
        "rounds": _get(state, "round"),
        "turn_no": _get(state, "turn_no"),
        "phase": _phase_of(state),
        "alive": [_get(p, "seat") for p in _get(state, "players", []) or [] if _get(p, "alive", True)],
        "over": True,
    }


def _build_game(players: int, seed: int, game_index: int):
    from pactbreaker import dice as dice_mod
    from pactbreaker import engine, settings as settings_mod, worldmap

    try:
        settings = settings_mod.make("standard", players=players)
    except Exception:
        from pactbreaker.model import Settings

        settings = Settings(players=players)
    world = worldmap.small_map()
    dice = dice_mod.SecretDice.fresh()
    names = [f"Seat {seat}" for seat in range(players)]
    return engine.Game.new(settings, world, dice, names)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pactbreaker.simulate")
    parser.add_argument("--games", type=int, default=1000)
    parser.add_argument("--bots", default="greedy,greedy,opportunist,defender")
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--json", dest="json_out", default=None)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-actions", type=int, default=200_000)
    args = parser.parse_args(argv)
    if args.games <= 0:
        parser.error("--games must be positive")
    if not 2 <= args.players <= 6:
        parser.error("--players must be between 2 and 6")
    bot_names = [name.strip() for name in args.bots.split(",") if name.strip()]
    if not bot_names:
        parser.error("--bots must name at least one bot")
    unknown = [name for name in bot_names if name not in BOTS]
    if unknown:
        parser.error(f"unknown bots: {', '.join(unknown)}")
    per_game = [bot_names[i % len(bot_names)] for i in range(args.players)]
    try:
        _build_game(args.players, args.seed, 0)  # fail fast if the engine is not there yet
    except ImportError as exc:
        print(f"pactbreaker engine is not available yet: {exc}", file=sys.stderr)
        return 2
    results: list[dict] = []
    wins: Counter = Counter()
    for index in range(args.games):
        game = _build_game(args.players, args.seed, index)
        bots = {
            seat: BOTS[name](seed=args.seed + index * 1000 + seat * 17) for seat, name in enumerate(per_game)
        }
        summary = play(game, bots, max_actions=args.max_actions)
        summary = {"game": index, "bots": per_game, **summary}
        if summary.get("winner") is not None:
            wins[per_game[summary["winner"]]] += 1
        results.append(summary)
        print(
            f"game {index}: winner {summary.get('winner')} "
            f"actions {summary['actions']} rounds {summary.get('rounds')}"
        )
    print(f"{args.games} games, wins: {dict(wins)}")
    if args.json_out:
        payload = {
            "games": args.games, "players": args.players, "bots": per_game,
            "wins": dict(wins), "results": results,
        }
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
