"""Hand-made map, map validation and region helpers.

The hand-made small map is fixed (12 territories, 3 regions) and used as the
baseline example for the engine and for tests. Everything here works on the
shared data model in ``pactbreaker.model``; nothing here mutates a game.
"""

from __future__ import annotations

import math

from pactbreaker.model import GameState, Region, Territory, WorldMap

#: The centre of the map lies on the 0..1000 grid in both directions (PLAN.md, model.py).
COORD_MIN = 0.0
COORD_MAX = 1000.0


def validate(world: WorldMap) -> None:
    """Check a world map, raising ``ValueError`` with a clear reason.

    Structural rules only (ids, regions, edges, coordinates, polygons):
    emptiness, connectivity and fairness are the worldgen's job, not this
    function's.

    ``ValueError`` is raised for: missing territories, territory ids that do
    not match their position, missing names, coordinates or polygon vertices
    outside 0..1000, polygons with fewer than 3 vertices, territories naming
    an unknown region, regions with ids that do not match their position or
    no territories, a region bonus that does not equal ``region_bonus`` of its
    size, edges that are self-loops, out of range, backwards, out of order or
    duplicated, and sea edges that are not a duplicate-free, ordered subset of
    ``edges``.
    """
    if not isinstance(world, WorldMap):
        raise ValueError(f"world must be a WorldMap, got {type(world).__name__}")
    territories = world.territories
    regions = world.regions
    if len(territories) == 0:
        raise ValueError("world has no territories")
    if len(regions) == 0:
        raise ValueError("world has no regions")

    for i, territory in enumerate(territories):
        if territory.id != i:
            raise ValueError(f"territory {i} has id {territory.id}; ids must match list position")
        if not isinstance(territory.name, str) or not territory.name.strip():
            raise ValueError(f"territory {i} has no name")
        for label, value in (("x", territory.x), ("y", territory.y)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"territory {i} has invalid coordinate {label}={value!r}")
        if not (COORD_MIN <= territory.x <= COORD_MAX and COORD_MIN <= territory.y <= COORD_MAX):
            raise ValueError(
                f"territory {i} centre ({territory.x}, {territory.y}) is outside {COORD_MIN}..{COORD_MAX}"
            )
        if not isinstance(territory.polygon, tuple) or len(territory.polygon) < 3:
            raise ValueError(f"territory {i} needs a polygon with at least 3 vertices")
        for vertex in territory.polygon:
            if not isinstance(vertex, (tuple, list)) or len(vertex) != 2:
                raise ValueError(f"territory {i} polygon vertex {vertex!r} is not (x, y)")
            vx, vy = vertex
            if isinstance(vx, bool) or isinstance(vy, bool) or not isinstance(vx, (int, float)) or not isinstance(vy, (int, float)):
                raise ValueError(f"territory {i} polygon vertex ({vx!r}, {vy!r}) is not a pair of numbers")
            if not (COORD_MIN <= vx <= COORD_MAX and COORD_MIN <= vy <= COORD_MAX):
                raise ValueError(f"territory {i} polygon vertex ({vx}, {vy}) is outside {COORD_MIN}..{COORD_MAX}")
        if not isinstance(territory.region, int) or not 0 <= territory.region < len(regions):
            raise ValueError(f"territory {i} names unknown region {territory.region}")

    for i, region in enumerate(regions):
        if region.id != i:
            raise ValueError(f"region {i} has id {region.id}; ids must match list position")
        if not isinstance(region.name, str) or not region.name.strip():
            raise ValueError(f"region {i} has no name")
        if not isinstance(region.bonus, int) or isinstance(region.bonus, bool) or region.bonus < 0:
            raise ValueError(f"region {i} has invalid bonus {region.bonus!r}")
        member_count = sum(1 for t in territories if t.region == i)
        if member_count == 0:
            raise ValueError(f"region {i} has no territories")
        expected = region_bonus(member_count)
        if region.bonus != expected:
            raise ValueError(
                f"region {i} bonus {region.bonus} does not match the rule ({expected} for {member_count} territories)"
            )

    _check_edges(world.edges, len(territories), "edge")
    _check_edges(world.sea_edges, len(territories), "sea edge", require_subset_of=world.edges)


def _check_edges(edges, territory_count: int, label: str, require_subset_of=None) -> None:
    previous = None
    seen = set()
    for edge in edges:
        if not isinstance(edge, (tuple, list)) or len(edge) != 2:
            raise ValueError(f"{label} {edge!r} is not (a, b)")
        a, b = edge
        if not isinstance(a, int) or not isinstance(b, int) or isinstance(a, bool) or isinstance(b, bool):
            raise ValueError(f"{label} {edge!r} is not (a, b) with integer ids")
        if not (0 <= a < territory_count) or not (0 <= b < territory_count):
            raise ValueError(f"{label} ({a}, {b}) references unknown territory")
        if a == b:
            raise ValueError(f"{label} ({a}, {b}) is a self-loop")
        if a > b:
            raise ValueError(f"{label} ({a}, {b}) is stored backwards; store ({b}, {a})")
        if previous is not None and (a, b) <= previous:
            raise ValueError(f"{label} ({a}, {b}) is out of order or repeated")
        seen.add((a, b))
        previous = (a, b)
    if require_subset_of is not None:
        allowed = set(tuple(e) for e in require_subset_of)
        for edge in edges:
            if tuple(edge) not in allowed:
                raise ValueError(f"{label} {edge!r} is not in edges")


def region_bonus(size: int) -> int:
    """Region bonus for the given size: half, rounded up (PLAN.md, section 2)."""
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise ValueError(f"region size must be a non-negative int, got {size!r}")
    return math.ceil(size / 2)


def owned_regions(state: GameState, seat: int) -> list[int]:
    """Region ids that ``seat`` owns completely (every territory of the region)."""
    if not isinstance(state, GameState):
        raise ValueError(f"state must be a GameState, got {type(state).__name__}")
    if not isinstance(seat, int) or isinstance(seat, bool) or not 0 <= seat < len(state.players):
        raise ValueError(f"unknown seat {seat!r}")
    world = state.world
    members: dict[int, list[int]] = {}
    for territory in world.territories:
        members.setdefault(territory.region, []).append(territory.id)
    owned: list[int] = []
    for region in world.regions:
        territory_ids = members.get(region.id, [])
        if territory_ids and all(state.owner[t] == seat for t in territory_ids):
            owned.append(region.id)
    return owned


def small_map() -> WorldMap:
    """Hand-made baseline map: 12 territories in 3 regions (4 each), with coordinates and polygons.

    A land map: all edges cross land, so ``sea_edges`` is empty. Shape is a
    4 (columns) x 3 (rows) grid, one region per row, fully connected.
    """
    cols = [180.0, 400.0, 620.0, 840.0]
    rows = [170.0, 500.0, 830.0]
    names = (
        "Northwatch", "Coldgate", "Highmere", "Eastmoor",
        "Westfall", "Emberhold", "Stormhold", "Duskgate",
        "Southmark", "Deepwater", "Thornfield", "Lakeshore",
    )
    territories: list[Territory] = []
    for row, (region, row_y) in enumerate(zip(range(3), rows)):
        for col in range(4):
            x = cols[col]
            y = row_y
            territory_id = row * 4 + col
            territories.append(
                Territory(
                    id=territory_id,
                    name=names[territory_id],
                    region=region,
                    x=x,
                    y=y,
                    polygon=_wobble_box(x, y, 105.0, 95.0),
                )
            )
    regions = (
        Region(id=0, name="Northlands", bonus=region_bonus(4)),
        Region(id=1, name="Midlands", bonus=region_bonus(4)),
        Region(id=2, name="Southlands", bonus=region_bonus(4)),
    )
    edges = [
        # horizontal neighbours
        (0, 1), (1, 2), (2, 3),
        (4, 5), (5, 6), (6, 7),
        (8, 9), (9, 10), (10, 11),
        # vertical neighbours (same column, adjacent rows)
        (0, 4), (1, 5), (2, 6), (3, 7),
        (4, 8), (5, 9), (6, 10), (7, 11),
        # a few diagonals
        (1, 4), (2, 5), (3, 6), (6, 9),
    ]
    world = WorldMap(
        name="Small Map",
        territories=tuple(territories),
        regions=regions,
        edges=_normalize_edges(edges),
        sea_edges=(),
        code="",
    )
    validate(world)
    return world


def _wobble_box(cx: float, cy: float, hx: float, hy: float) -> tuple[tuple[float, float], ...]:
    """Hand-made hexagon-ish polygon around (cx, cy); no randomness."""
    return (
        (cx - hx, cy - hy),
        (cx + hx * 0.92, cy - hy * 1.02),
        (cx + hx, cy + hy * 0.45),
        (cx + hx * 0.72, cy + hy),
        (cx - hx * 0.76, cy + hy * 0.9),
        (cx - hx, cy + hy * 0.12),
    )


def _normalize_edges(edges) -> tuple[tuple[int, int], ...]:
    """Store each edge once as (smaller, larger), sorted."""
    pairs = {(min(a, b), max(a, b)) for a, b in edges}
    return tuple(sorted(pairs))
