"""Tests for worldgen: geometry, graph, regions, names, codes, fairness."""

import base64
import dataclasses
import json
import math
import zlib
import time

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from pactbreaker.model import Region, Settings, Territory, WorldMap
from pactbreaker.worldgen import decode, encode, fairness, generate

SHAPES = ["continent", "islands", "ring", "two_fronts"]


# ---------- independent helpers (not the implementation's) ----------

def area(poly):
    total = sum(
        poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
        for i in range(len(poly))
    )
    return abs(total / 2)


def point_in_polygon(p, poly):
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def segments_cross(a, b, c, d):
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])
    d1, d2 = cross(c, d, a), cross(c, d, b)
    d3, d4 = cross(a, b, c), cross(a, b, d)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def is_simple(poly):
    n = len(poly)
    for i in range(n):
        for j in range(i + 1, n):
            if len({i, (i + 1) % n, j, (j + 1) % n}) < 4:
                continue
            if segments_cross(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n]):
                return False
    return True


def shared_segment_pairs(polys):
    seg_owner = {}
    for tid, poly in enumerate(polys):
        for i in range(len(poly)):
            key = tuple(sorted((poly[i], poly[(i + 1) % len(poly)])))
            seg_owner.setdefault(key, set()).add(tid)
    pairs = set()
    for tids in seg_owner.values():
        tids = sorted(tids)
        for x in range(len(tids)):
            for y in range(x + 1, len(tids)):
                pairs.add((tids[x], tids[y]))
    return pairs


def adjacency(world):
    adj = [set() for _ in world.territories]
    for a, b in world.edges:
        adj[a].add(b)
        adj[b].add(a)
    return adj


def land_components(world):
    adj = [set() for _ in world.territories]
    sea = set(world.sea_edges)
    for a, b in world.edges:
        if (a, b) not in sea:
            adj[a].add(b)
            adj[b].add(a)
    seen, count = set(), 0
    for start in range(len(adj)):
        if start in seen:
            continue
        count += 1
        stack = [start]
        seen.add(start)
        while stack:
            for w in adj[stack.pop()]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
    return count


def is_connected(adj):
    seen, stack = {0}, [0]
    while stack:
        for w in adj[stack.pop()]:
            if w not in seen:
                seen.add(w)
                stack.append(w)
    return len(seen) == len(adj)


def bridges(world):
    adj = adjacency(world)
    out = []
    for a, b in world.edges:
        adj[a].discard(b)
        adj[b].discard(a)
        if not is_connected(adj):
            out.append((a, b))
        adj[a].add(b)
        adj[b].add(a)
    return out



def vowel_groups(name):
    groups = 0
    in_group = False
    for c in name.lower():
        if c in "aeiou":
            if not in_group:
                groups += 1
                in_group = True
        else:
            in_group = False
    return groups


def check_names_sayable(names):
    """2-3 syllables, at most 9 letters, no run of 3, clearly different."""
    assert len(names) == len(set(names)), "names must be unique"
    assert len({name[:2] for name in names}) == len(names), "names share an opening pair"
    for name in names:
        assert name.isalpha() and 4 <= len(name) <= 9, name
        assert 2 <= vowel_groups(name) <= 3, name
        run_vow = run_cons = 0
        for c in name.lower():
            if c in "aeiou":
                run_vow, run_cons = run_vow + 1, 0
            else:
                run_cons, run_vow = run_cons + 1, 0
            assert run_vow < 3 and run_cons < 3, f"letter heap in {name}"
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            assert _edit_distance(a, b) > 2, (a, b)
    return True


def _edit_distance(a, b):
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]

def check_world(world, shape, players=4):
    assert world.name
    assert [t.id for t in world.territories] == list(range(len(world.territories)))
    assert 12 <= len(world.territories) <= 60
    assert world.edges == tuple(sorted(world.edges))
    assert len(set(world.edges)) == len(world.edges)
    assert all(a < b and 0 <= a < len(world.territories) and 0 <= b < len(world.territories) for a, b in world.edges)
    assert set(world.sea_edges) <= set(world.edges)
    assert all(len(r.name) >= 3 for r in world.regions)
    assert len({t.name for t in world.territories}) == len(world.territories)
    all_names = {t.name for t in world.territories} | {r.name for r in world.regions}
    assert len(all_names) == len(world.territories) + len(world.regions)
    adj = adjacency(world)
    assert is_connected(adj), "graph must be connected"
    assert all(len(a) >= 2 for a in adj), "every territory needs at least 2 neighbours"
    for t in world.territories:
        assert 0.0 <= t.x <= 1000.0 and 0.0 <= t.y <= 1000.0
        assert len(t.polygon) >= 3, f"territory {t.id} polygon too small"
        assert area(t.polygon) > 0, f"territory {t.id} polygon has no area"
        assert is_simple(t.polygon), f"territory {t.id} polygon self-intersects"
        assert point_in_polygon((t.x, t.y), t.polygon), f"territory {t.id} centre outside its polygon"
        assert all(0.0 <= vx <= 1000.0 and 0.0 <= vy <= 1000.0 for vx, vy in t.polygon)
        assert 0 <= t.region < len(world.regions)
    shared = shared_segment_pairs([t.polygon for t in world.territories])
    land = set(world.edges) - set(world.sea_edges)
    assert land <= shared, "every land edge must share a polygon edge"
    assert not (set(world.sea_edges) & shared), "sea routes must not share a polygon edge"
    for r in world.regions:
        members = [t.id for t in world.territories if t.region == r.id]
        assert members, f"region {r.id} empty"
        seen, stack = {members[0]}, [members[0]]
        while stack:
            for w in adj[stack.pop()]:
                if w in members and w not in seen:
                    seen.add(w)
                    stack.append(w)
        assert seen == set(members), f"region {r.id} is not connected"
    sizes = [sum(1 for t in world.territories if t.region == r.id) for r in world.regions]
    assert max(sizes) - min(sizes) <= 2, f"region sizes too uneven: {sizes}"
    all_names = [t.name for t in world.territories] + [r.name for r in world.regions]
    assert check_names_sayable(all_names)
    if shape in ("continent", "ring"):
        assert land_components(world) == 1 and not world.sea_edges
    elif shape == "two_fronts":
        assert land_components(world) == 2
        assert world.sea_edges
    elif shape == "islands":
        assert 2 <= land_components(world) <= 6
        assert world.sea_edges
    if shape == "ring":
        for t in world.territories:
            d = math.hypot(t.x - 500.0, t.y - 500.0)
            assert 130.0 < d < 470.0, f"ring centre not on the ring: {d}"
            assert all(100.0 < math.hypot(vx - 500.0, vy - 500.0) < 490.0 for vx, vy in t.polygon)
    report = fairness(world, players)
    assert report["ok"], report["reasons"]
    assert report["min_per_player"] >= 3


# ---------- encode / decode ----------

@pytest.mark.parametrize("seed", [0, 1, -1, 42, 2**40, -(2**31)])
def test_encode_decode_roundtrip(seed):
    settings = Settings(players=3, territories=30, regions=4, shape="ring", start_armies=3, effort_share=0.25)
    code = encode(settings, seed)
    assert code and " " not in code
    assert decode(code) == (settings, seed)
    assert encode(settings, seed) == code  # deterministic


def test_encode_defaults_roundtrip():
    assert decode(encode(Settings(), 7)) == (Settings(), 7)


def test_encode_rejects_bad_seed():
    with pytest.raises(ValueError):
        encode(Settings(), "42")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        encode(Settings(), True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad", ["", "hello", "PB1.!!!", "PB1.", "PB2.aaaa",
            "PB1.eNqrVipOTU1RsjLUATJKSjLz0ouVrKprdZTKgGK1AJg8Ca0extra"]
)
def test_decode_rejects_garbage(bad):
    with pytest.raises(ValueError):
        decode(bad)


def test_decode_rejects_non_string():
    with pytest.raises((ValueError, TypeError)):
        decode(None)  # type: ignore[arg-type]


@given(seed=st.integers(min_value=-10**6, max_value=10**6),
       players=st.integers(2, 6), territories=st.integers(12, 60),
       regions=st.integers(1, 12), shape=st.sampled_from(SHAPES))
@hyp_settings(max_examples=40, deadline=None)
def test_encode_decode_property(seed, players, territories, regions, shape):
    if regions > territories:
        return
    settings = Settings(players=players, territories=territories, regions=regions, shape=shape)
    assert decode(encode(settings, seed)) == (settings, seed)


# ---------- generate: determinism and validation ----------

@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("n", [12, 24, 36, 48, 60])
def test_generate_deterministic(shape, n):
    settings = Settings(players=4, territories=n, regions=5, shape=shape)
    code = encode(settings, 1234)
    first = generate(settings, code)
    assert generate(settings, code) == first
    assert first.code == code
    assert len(first.territories) == n and len(first.regions) == 5


@pytest.mark.parametrize("shape", SHAPES)
def test_generate_none_code_is_reproducible(shape):
    settings = Settings(players=2, territories=24, regions=3, shape=shape)
    world = generate(settings)
    assert world.code
    assert decode(world.code)[0] == settings
    assert generate(settings, world.code) == world


def test_generate_with_code_from_other_settings_uses_passed_settings():
    # Reading of the contract: the code carries the seed; the settings
    # argument is what is generated.
    settings = Settings(players=2, territories=12, regions=2, shape="continent")
    other = Settings(players=6, territories=60, regions=5, shape="ring")
    world = generate(settings, encode(other, 5))
    assert len(world.territories) == 12 and decode(world.code)[0] == settings


@pytest.mark.parametrize("settings", [
    Settings(territories=11), Settings(territories=61), Settings(territories=0),
    Settings(players=1), Settings(players=7), Settings(players=0),
    Settings(regions=0), Settings(regions=61),
    Settings(shape="archipelago"), Settings(shape=""), Settings(shape="CONTINENT"),
    Settings(territories=12.5),  # type: ignore[arg-type]
    Settings(players=True),  # type: ignore[arg-type]
])
def test_generate_rejects_bad_settings(settings):
    with pytest.raises(ValueError):
        generate(settings)


def test_generate_rejects_bad_code():
    with pytest.raises(ValueError):
        generate(Settings(), "not-a-code")
    with pytest.raises(ValueError):
        generate(Settings(), "")
    with pytest.raises(ValueError):
        generate(Settings(), 42)  # type: ignore[arg-type]


def test_generate_does_not_mutate_settings():
    settings = Settings(players=4, territories=24, regions=5, shape="islands")
    before = settings.to_dict()
    generate(settings, encode(settings, 3))
    assert settings.to_dict() == before


# ---------- generate: structure across settings ----------

@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize(
    "n,regions,players", [(12, 1, 2), (12, 5, 4), (24, 3, 2), (36, 8, 6), (48, 5, 4), (60, 12, 6), (60, 1, 2)]
)
def test_generate_structure(shape, n, regions, players):
    settings = Settings(players=players, territories=n, regions=regions, shape=shape)
    check_world(generate(settings, encode(settings, 11)), shape, players=players)


def test_generate_500_maps():
    """500 maps over many settings: structure, fairness, shape rules."""
    count = 0
    start = time.perf_counter()
    for i in range(500):
        shape = SHAPES[i % len(SHAPES)]
        n = [12, 18, 24, 30, 36, 42, 48, 54, 60][i % 9]
        regions = [1, 2, 3, 4, 5, 6, 8, 10][i % 8]
        players = [2, 3, 4, 5, 6][i % 5]
        if n < 3 * players:  # fairness requires at least 3 territories each
            players = 2
        settings = Settings(players=players, territories=n, regions=regions, shape=shape)
        world = generate(settings, encode(settings, i))
        check_world(world, shape, players=players)
        count += 1
    assert count == 500
    # Well under a second per map on average (typically ~0.02 s).
    assert (time.perf_counter() - start) / 500 < 0.25


def test_choke_points_show_up():
    """Removing redundant edges should leave at least one bridge often."""
    with_bridge = 0
    for seed in range(30):
        settings = Settings(players=4, territories=36, regions=4, shape="continent")
        if bridges(generate(settings, encode(settings, seed))):
            with_bridge += 1
    assert with_bridge >= 15, f"only {with_bridge}/30 maps have a choke point"


def test_region_bonuses_are_half_rounded_up():
    settings = Settings(players=4, territories=24, regions=4, shape="continent")
    world = generate(settings, encode(settings, 2))
    for region in world.regions:
        size = sum(1 for t in world.territories if t.region == region.id)
        assert region.bonus == (size + 1) // 2


def test_performance_large_map():
    settings = Settings(players=6, territories=60, regions=8, shape="islands")
    for seed in range(5):
        start = time.perf_counter()
        generate(settings, encode(settings, seed))
        assert time.perf_counter() - start < 1.0


@given(seed=st.integers(0, 200), shape=st.sampled_from(SHAPES))
@hyp_settings(max_examples=25, deadline=None)
def test_generate_small_map_property(seed, shape):
    settings = Settings(players=4, territories=12, regions=3, shape=shape)
    world = generate(settings, encode(settings, seed))
    assert len(world.territories) == 12 and len(world.regions) == 3
    assert is_connected(adjacency(world))
    assert fairness(world, 4)["ok"]


# ---------- fairness ----------

def _small_world(**overrides):
    territories = tuple(
        Territory(id=i, name=f"Place{i}", region=i // 4, x=50.0 + 100.0 * (i % 4), y=50.0 + 100.0 * (i // 4),
                  polygon=((100.0 * (i % 4), 100.0 * (i // 4)),
                           (100.0 * (i % 4) + 100.0, 100.0 * (i // 4)),
                           (100.0 * (i % 4) + 100.0, 100.0 * (i // 4) + 100.0),
                           (100.0 * (i % 4), 100.0 * (i // 4) + 100.0)))
        for i in range(12)
    )
    world = WorldMap(
        name="Test", territories=territories,
        regions=tuple(Region(id=r, name=f"Region{r}", bonus=2) for r in range(3)),
        edges=tuple(sorted({(i, i + 1) for i in range(11)} | {(i, i + 4) for i in range(8)})),
    )
    return world


def test_fairness_generated_map_is_ok():
    settings = Settings(players=4, territories=24, regions=4, shape="continent")
    report = fairness(generate(settings, encode(settings, 1)), 4)
    assert report["ok"] and report["reasons"] == []
    assert report["min_per_player"] == 6 and report["max_per_player"] == 6
    assert report["connected"] and report["region_connected"]


def test_fairness_reports_numbers():
    report = fairness(_small_world(), 4)
    for key in ("ok", "reasons", "territories", "regions", "edges", "sea_edges",
                "min_degree", "max_degree", "region_sizes", "min_region_size",
                "max_region_size", "min_per_player", "max_per_player",
                "min_polygon_area", "max_polygon_area", "area_ratio", "bridges"):
        assert key in report, key


def test_fairness_too_few_per_player():
    # 12 territories among 6 players: only 2 each, below the minimum of 3.
    assert not fairness(_small_world(), 6)["ok"]


def test_fairness_bad_player_counts():
    for players in (0, 1, 7, 99, -2):
        report = fairness(_small_world(), players)
        assert not report["ok"] and report["reasons"]


def test_fairness_disconnected():
    world = _small_world()
    bad = WorldMap(**{**world.to_dict(), "edges": tuple(sorted({(i, i + 1) for i in range(5)}))})
    assert not fairness(bad, 4)["ok"]


def test_fairness_empty_polygon_and_duplicate_names():
    world = _small_world()
    territories = list(world.territories)
    territories[0] = dataclasses.replace(territories[0], polygon=(), name=territories[1].name)
    bad = WorldMap(**{**world.to_dict(), "territories": tuple(territories)})
    report = fairness(bad, 4)
    assert not report["ok"] and report["reasons"]


def test_fairness_does_not_crash_on_garbage():
    for world in (WorldMap(name="", territories=(), regions=(), edges=()),
                  WorldMap(name="x", territories=(_small_world().territories[0],), regions=(), edges=((0, 5),))):
        report = fairness(world, 4)
        assert report["ok"] is False and report["reasons"]


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("n,regions", [(12, 12), (12, 1), (60, 60), (60, 2)])
def test_generate_extreme_region_counts(shape, n, regions):
    settings = Settings(players=2, territories=n, regions=regions, shape=shape)
    world = generate(settings, encode(settings, 3))
    assert len(world.territories) == n and len(world.regions) == regions
    assert fairness(world, 2)["ok"]


def _code_for(payload: bytes) -> str:
    return "PB1." + base64.urlsafe_b64encode(zlib.compress(payload, 9)).decode().rstrip("=")


@pytest.mark.parametrize("payload", [
    b"not json",
    json.dumps({"v": 1, "settings": {}}).encode(),  # no seed
    json.dumps({"v": 1, "seed": True, "settings": {}}).encode(),
    json.dumps({"v": 2, "seed": 1, "settings": {}}).encode(),
    json.dumps({"v": 1, "seed": 1, "settings": {"bogus": 1}}).encode(),
    json.dumps({"v": 1, "seed": 1, "settings": []}).encode(),
    json.dumps(["not", "a", "dict"]).encode(),
])
def test_decode_rejects_tampered_payloads(payload):
    with pytest.raises(ValueError):
        decode(_code_for(payload))


def test_decode_rejects_non_zlib_payload():
    code = "PB1." + base64.urlsafe_b64encode(b"not zlib at all").decode()
    with pytest.raises(ValueError):
        decode(code)


def test_fairness_on_garbage_objects():
    for world in (object(), None, "map", 42):
        report = fairness(world, 4)  # type: ignore[arg-type]
        assert report["ok"] is False and report["reasons"]


def test_a_code_that_unpacks_to_something_huge_is_refused():
    import base64
    import zlib

    bomb = "PB1." + base64.urlsafe_b64encode(zlib.compress(b" " * 50_000_000, 9)).decode().rstrip("=")
    with pytest.raises(ValueError):
        decode(bomb)


@pytest.mark.parametrize("shape,territories,regions,players", [("islands", 60, 9, 6), ("two_fronts", 30, 6, 5)])
def test_every_generated_map_passes_its_own_fairness_check(shape, territories, regions, players):
    settings = Settings(players=players, territories=territories, regions=regions, shape=shape)
    for seed in range(40):
        world = generate(settings, encode(settings, seed))
        assert fairness(world, players)["ok"]


@pytest.mark.parametrize("shape", ["continent", "islands", "ring", "two_fronts"])
def test_generated_maps_pass_the_strict_map_check(shape):
    from pactbreaker.worldmap import validate

    for seed in range(15):
        settings = Settings(players=4, territories=24 + seed, regions=5, shape=shape)
        validate(generate(settings, encode(settings, seed)))


def test_polygons_never_self_crossing():
    for shape in SHAPES:
        for seed in range(12):
            settings = Settings(players=4, territories=36, regions=5, shape=shape)
            world = generate(settings, encode(settings, seed))
            for t in world.territories:
                assert 3 <= len(t.polygon) <= 60
                assert is_simple(t.polygon), f"{shape} seed {seed} territory {t.id} self-crosses"
                assert point_in_polygon((t.x, t.y), t.polygon)


def test_names_are_sayable_and_distinct():
    seen_world_names = set()
    for shape in SHAPES:
        for seed in range(8):
            settings = Settings(players=4, territories=48, regions=6, shape=shape)
            world = generate(settings, encode(settings, seed))
            check_names_sayable([t.name for t in world.territories] + [r.name for r in world.regions])
            seen_world_names.add(world.name)
    assert len(seen_world_names) >= 5, "world names should vary"
    assert not all(name.endswith(" Lands") for name in seen_world_names)


def test_coasts_are_jagged():
    for shape in SHAPES:
        counts = []
        for seed in range(6):
            settings = Settings(players=4, territories=36, regions=5, shape=shape)
            counts.append([len(t.polygon) for t in generate(settings, encode(settings, seed)).territories])
        assert sum(sum(c) for c in counts) / sum(len(c) for c in counts) >= 9.0
        assert max(max(c) for c in counts) >= 12


def test_island_regions_stay_on_one_island_when_numbers_allow():
    for seed in range(6):
        settings = Settings(players=4, territories=48, regions=12, shape="islands")
        world = generate(settings, encode(settings, seed))
        comps = land_component_sets(world)
        assert len(comps) >= 2
        assert settings.regions >= 2 * len(comps)
        for r in world.regions:
            members = {t.id for t in world.territories if t.region == r.id}
            assert any(members <= comp for comp in comps), f"region {r.id} spans islands"


def test_islands_differ_in_land_count():
    differing = 0
    for seed in range(20):
        settings = Settings(players=4, territories=48, regions=6, shape="islands")
        sizes = sorted(len(c) for c in land_component_sets(generate(settings, encode(settings, seed))))
        if max(sizes) - min(sizes) >= 1:
            differing += 1
    assert differing >= 10


def land_component_sets(world):
    adj = [set() for _ in world.territories]
    sea = set(world.sea_edges)
    for a, b in world.edges:
        if (a, b) not in sea:
            adj[a].add(b)
            adj[b].add(a)
    seen, comps = set(), []
    for start in range(len(adj)):
        if start in seen:
            continue
        stack, comp = [start], set()
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.add(v)
            for w in adj[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        comps.append(comp)
    return comps
