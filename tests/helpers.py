"""Shared test helpers (not a test file)."""
from __future__ import annotations

import sys
import types

from pactbreaker.model import GameState, Phase, Player, Settings, Turn
from pactbreaker.worldmap import small_map


def make_world():
    return small_map()


class Recorder:
    """An emit() replacement that records every event."""

    def __init__(self):
        self.events = []

    def __call__(self, type_, data, visible_to=None):
        self.events.append({"type": type_, "data": dict(data), "visible_to": visible_to})

    def types(self):
        return [e["type"] for e in self.events]


def make_state(owners, *, seats=3, settings=None, round=1, phase=Phase.REINFORCE, armies_map=None, world=None):
    """Build a GameState over the small map.

    owners: list of seat ids or None, one per territory.
    armies_map: optional per-territory army counts (default: 2 per owned territory).
    """
    world = world or small_map()
    players = [Player(seat=s, name=f"P{s}") for s in range(seats)]
    for owner in owners:
        if owner is not None and not (0 <= owner < seats):
            raise ValueError(f"owner {owner!r} not a seat")
    armies = []
    for i, owner in enumerate(owners):
        armies.append(armies_map[i] if armies_map is not None else (2 if owner is not None else 0))
    return GameState(
        settings=settings if settings is not None else Settings(),
        world=world,
        players=players,
        order=list(range(seats)),
        owner=list(owners),
        armies=armies,
        turn=Turn(seat=0),
        phase=phase,
        round=round,
        turn_no=0,
    )


def stub_pacts(monkeypatch):
    """Install a fake compact pacts module; returns the calls recorder."""
    calls = []
    stub = types.ModuleType("pactbreaker.pacts")

    def on_eliminated(state, seat, emit):
        calls.append(("on_eliminated", seat))

    def on_last_two(state, emit):
        calls.append(("on_last_two",))

    stub.on_eliminated = on_eliminated
    stub.on_last_two = on_last_two
    monkeypatch.setitem(sys.modules, "pactbreaker.pacts", stub)
    return calls
