"""Gate A4: does talking make a difference? The rules are fixed in docs/TALK-TEST.md.

    tests/gate_talk.py RESULTS.jsonl      one line per game: {"pair": n, "talk": true/false, "measure": {...}}

`measure(events, neighbours)` works on the events alone, so the games themselves need not be kept.
"""
from __future__ import annotations

import collections
import json
import random
import sys


def measure(events: list[dict], neighbours: list[list[int]]) -> dict:
    owner = list(events[0]["data"]["owner"])
    pacts: dict[int, dict] = {}  # active ceasefires by id
    turns = taken = 0
    hits: collections.Counter = collections.Counter()
    chances = {"pact": [0, 0], "free": [0, 0]}  # [turns next to such a player, turns with an attack on them]
    wrong: list[str] = []
    now: dict = {}

    def partners(seat: int) -> set[int]:
        return {p["b"] if p["a"] == seat else p["a"] for p in pacts.values() if seat in (p["a"], p["b"])}

    def close() -> None:
        for other, kind in now.get("near", {}).items():
            chances[kind][0] += 1
            chances[kind][1] += other in now["hit"]

    def look(me: int) -> None:
        """The neighbours when the attacks begin, or at the end of a turn without attacks."""
        if "near" not in now:
            friends = partners(me)
            near = {owner[n] for t, o in enumerate(owner) if o == me for n in neighbours[t]} - {me, None}
            now["near"] = {o: "pact" if o in friends else "free" for o in near}

    expected: list[tuple[int, int]] = []  # attacks on a partner that must be followed by "pact_broken"
    for event in events:
        kind, data = event["type"], event["data"]
        if kind == "turn_started":
            close()
            now = {"seat": event.get("seat", data.get("seat")), "hit": set()}
            turns += 1
        elif kind == "turn_ended":
            look(now["seat"])
        elif kind == "attack_started":
            me, other = data["attacker"], data["defender"]
            look(me)
            if other is not None:
                hits[other] += 1
                now["hit"].add(other)
                if other in partners(me):
                    expected.append((me, other))
        elif kind == "conquered":
            taken += data["previous_owner"] is not None
            owner[data["to"]] = event_owner(events, event)
        elif kind == "pact_signed" and data["terms"]["kind"] == "ceasefire":
            pacts[data["pact_id"]] = data
        elif kind == "pact_ended":
            pacts.pop(data["pact_id"], None)
        elif kind == "pact_broken":
            pact = pacts.pop(data["pact_id"], None)
            if pact is not None:
                if (data["by"], data["victim"]) in expected:
                    expected.remove((data["by"], data["victim"]))
                else:
                    wrong.append(f"event {event['no']}: broken without an attack")
    close()
    wrong += [f"seat {a} attacked its partner {b}, not recorded as broken" for a, b in expected]
    total = sum(hits.values())
    return {"turns": turns, "land": taken / max(1, turns), "focus": max(hits.values()) / total if total else 0.0,
            "attacks": total, "chances": chances, "wrong": wrong}


def event_owner(events: list[dict], conquered: dict) -> int:
    """Who conquered: the attacker of the last attack from that land."""
    for event in reversed(events[:conquered["no"]]):
        if event["type"] == "attack_started" and event["data"]["from"] == conquered["data"]["from"]:
            return event["data"]["attacker"]
    raise ValueError(f"conquest {conquered['no']} without an attack")


def sign_flip(differences: list[float], tries: int = 100_000) -> float:
    rng, seen = random.Random(1), abs(sum(differences))
    hits = sum(abs(sum(d if rng.random() < 0.5 else -d for d in differences)) >= seen - 1e-12 for _ in range(tries))
    return (hits + 1) / (tries + 1)


def judge(rows: list[dict]) -> dict:
    pairs = collections.defaultdict(dict)
    for row in rows:
        pairs[row["pair"]][bool(row["talk"])] = row["measure"]
    whole = [p for p in pairs.values() if len(p) == 2]
    out: dict = {"pairs": len(whole)}
    passed = False
    for name in ("land", "focus"):
        silent = sum(p[False][name] for p in whole) / len(whole)
        talking = sum(p[True][name] for p in whole) / len(whole)
        p_value = sign_flip([p[True][name] - p[False][name] for p in whole])
        good = p_value < 0.025 and abs(talking - silent) >= 0.15 * silent
        passed |= good
        out[name] = {"silent": round(silent, 3), "talking": round(talking, 3), "p": round(p_value, 4), "passed": good}
    rate = {}
    for kind in ("pact", "free"):
        near = sum(p[True]["chances"][kind][0] for p in whole)
        hit = sum(p[True]["chances"][kind][1] for p in whole)
        rate[kind] = hit / near if near else None
        out["attack rate, " + kind] = f"{hit} of {near}"
    out["deals bite"] = rate["pact"] is not None and bool(rate["free"]) and rate["pact"] <= rate["free"] / 2
    out["wrong records"] = [w for p in whole for m in p.values() for w in m["wrong"]]
    out["PASSED"] = passed and out["deals bite"] and not out["wrong records"] and len(whole) >= 24
    return out


if __name__ == "__main__":
    print(json.dumps(judge([json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]), indent=1))
