"""Hand-made map and validation tests."""

import dataclasses
import sys
from pathlib import Path

import pytest
from hypothesis import given, strategies as hs

sys.path.insert(0, str(Path(__file__).parent))
from helpers import make_state, make_world  # noqa: E402

from pactbreaker.model import Region, Territory, WorldMap  # noqa: E402
from pactbreaker.worldmap import owned_regions, region_bonus, small_map, validate  # noqa: E402


class TestSmallMap:
    def test_shape(self):
        world = small_map()
        assert len(world.territories) == 12
        assert len(world.regions) == 3
        assert [r.id for r in world.regions] == [0, 1, 2]
        assert [r.bonus for r in world.regions] == [2, 2, 2]

    def test_every_region_has_four_territories(self):
        world = small_map()
        for region in world.regions:
            assert len(world.region_members(region.id)) == 4

    def test_every_territory_reachable_from_the_first(self):
        world = small_map()
        seen = {0}
        queue = [0]
        while queue:
            current = queue.pop()
            for neighbour in world.neighbours(current):
                if neighbour not in seen:
                    seen.add(neighbour)
                    queue.append(neighbour)
        assert seen == set(range(12))

    def test_edges_each_once_and_smaller_id_first(self):
        world = small_map()
        for a, b in world.edges:
            assert a < b
        assert list(world.edges) == sorted(world.edges)
        assert len(set(world.edges)) == len(world.edges)

    def test_neighbours_are_symmetric(self):
        world = small_map()
        for territory in world.territories:
            for neighbour in world.neighbours(territory.id):
                assert territory.id in world.neighbours(neighbour)

    def test_polygons_and_coordinates_present(self):
        world = small_map()
        for territory in world.territories:
            assert 0 <= territory.x <= 1000 and 0 <= territory.y <= 1000
            assert len(territory.polygon) >= 3
            for vx, vy in territory.polygon:
                assert 0 <= vx <= 1000 and 0 <= vy <= 1000

    def test_sea_edges_are_a_subset_of_edges(self):
        world = small_map()
        assert set(world.sea_edges) <= set(world.edges)

    def test_small_map_validates(self):
        validate(small_map())

    def test_no_duplicate_territory_ids(self):
        world = small_map()
        assert len({t.id for t in world.territories}) == len(world.territories)


def _map_with(territories=None, regions=None, edges=None, sea_edges=None, name="Test"):
    world = small_map()
    return dataclasses.replace(
        world,
        name=name,
        territories=territories if territories is not None else world.territories,
        regions=regions if regions is not None else world.regions,
        edges=edges if edges is not None else world.edges,
        sea_edges=sea_edges if sea_edges is not None else world.sea_edges,
    )


def _territory(**changes):
    base = small_map().territories[1]
    return dataclasses.replace(base, **changes)


def _region(**changes):
    base = small_map().regions[0]
    return dataclasses.replace(base, **changes)


class TestValidate:
    def test_seed_valid(self):
        validate(small_map())

    def test_empty_world_rejected(self):
        with pytest.raises(ValueError, match="no territories"):
            validate(_map_with(territories=()))

    def test_empty_regions_rejected(self):
        with pytest.raises(ValueError, match="no regions"):
            validate(_map_with(regions=()))

    def test_territory_id_mismatch_rejected(self):
        territories = [dataclasses.replace(t, id=t.id + 100) for t in small_map().territories]
        with pytest.raises(ValueError, match="ids must match list position"):
            validate(_map_with(territories=tuple(territories)))

    def test_missing_territory_name_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(territories[1], name="  ")
        with pytest.raises(ValueError, match="no name"):
            validate(_map_with(territories=tuple(territories)))

    def test_coordinates_out_of_range_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(territories[1], x=1200.0)
        with pytest.raises(ValueError, match="outside"):
            validate(_map_with(territories=tuple(territories)))

    def test_non_numeric_coordinates_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(territories[1], x="far")
        with pytest.raises(ValueError, match="invalid coordinate"):
            validate(_map_with(territories=tuple(territories)))

    def test_too_few_polygon_vertices_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(territories[1], polygon=((400.0, 170.0), (401.0, 171.0)))
        with pytest.raises(ValueError, match="polygon"):
            validate(_map_with(territories=tuple(territories)))

    def test_malformed_polygon_vertex_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(
            territories[1], polygon=((400.0, 170.0), (401.0, 171.0), ("not a number", 1.0))
        )
        with pytest.raises(ValueError, match="polygon"):
            validate(_map_with(territories=tuple(territories)))

    def test_polygon_vertex_out_of_range_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(
            territories[1],
            polygon=((400.0, 170.0), (401.0, 171.0), (1300.0, 171.0)),
        )
        with pytest.raises(ValueError, match="polygon"):
            validate(_map_with(territories=tuple(territories)))

    def test_unknown_region_rejected(self):
        territories = list(small_map().territories)
        territories[1] = dataclasses.replace(territories[1], region=99)
        with pytest.raises(ValueError, match="unknown region"):
            validate(_map_with(territories=tuple(territories)))

    def test_region_id_mismatch_rejected(self):
        regions = tuple(dataclasses.replace(r, id=r.id + 100) for r in small_map().regions)
        with pytest.raises(ValueError, match="ids must match list position"):
            validate(_map_with(regions=regions))

    def test_missing_region_name_rejected(self):
        regions = list(small_map().regions)
        regions[1] = dataclasses.replace(regions[1], name="")
        with pytest.raises(ValueError, match="no name"):
            validate(_map_with(regions=tuple(regions)))

    def test_region_with_no_territories_rejected(self):
        territories = tuple(dataclasses.replace(t, region=0) for t in small_map().territories)
        regions = (
            _region(id=0, name="All", bonus=6),
            _region(id=1, name="Empty", bonus=2),
        )
        with pytest.raises(ValueError, match="region 1 has no territories"):
            validate(_map_with(territories=territories, regions=regions))

    def test_wrong_region_bonus_rejected(self):
        regions = list(small_map().regions)
        regions[0] = dataclasses.replace(regions[0], bonus=5)
        with pytest.raises(ValueError, match="does not match the rule"):
            validate(_map_with(regions=tuple(regions)))

    def test_negative_region_bonus_rejected(self):
        regions = list(small_map().regions)
        regions[0] = dataclasses.replace(regions[0], bonus=-1)
        with pytest.raises(ValueError, match="invalid bonus"):
            validate(_map_with(regions=tuple(regions)))

    def test_self_loop_edge_rejected(self):
        with pytest.raises(ValueError, match="self-loop"):
            validate(_map_with(edges=((0, 0),)))

    def test_backwards_edge_rejected(self):
        with pytest.raises(ValueError, match="backwards"):
            validate(_map_with(edges=((1, 0),)))

    def test_duplicated_edge_rejected(self):
        with pytest.raises(ValueError, match="out of order or repeated"):
            validate(_map_with(edges=((0, 1), (0, 1))))

    def test_unsorted_edges_rejected(self):
        with pytest.raises(ValueError, match="out of order"):
            validate(_map_with(edges=((1, 2), (0, 1))))

    def test_unknown_territory_in_edge_rejected(self):
        with pytest.raises(ValueError, match="unknown territory"):
            validate(_map_with(edges=((0, 99),)))

    def test_sea_edge_not_in_edges_rejected(self):
        with pytest.raises(ValueError, match="not in edges"):
            validate(_map_with(sea_edges=((5, 10),)))

    def test_sea_edge_out_of_order_rejected(self):
        with pytest.raises(ValueError, match="out of order or repeated"):
            validate(_map_with(sea_edges=((1, 2), (0, 1))))

    def test_non_worldmap_rejected(self):
        with pytest.raises(ValueError, match="WorldMap"):
            validate("not a world")


class TestRegionBonus:
    def test_hand_computed_values(self):
        assert region_bonus(0) == 0
        assert region_bonus(1) == 1
        assert region_bonus(2) == 1
        assert region_bonus(3) == 2
        assert region_bonus(4) == 2
        assert region_bonus(5) == 3

    def test_negative_size_rejected(self):
        with pytest.raises(ValueError, match="non-negative"):
            region_bonus(-1)

    def test_non_integer_rejected(self):
        with pytest.raises(ValueError):
            region_bonus("4")

    @given(hs.integers(min_value=0, max_value=10_000))
    def test_property_half_round_up(self, size):
        bonus = region_bonus(size)
        assert 2 * bonus >= size
        assert 2 * (bonus - 1) < size


class TestOwnedRegions:
    def test_full_region_owned(self):
        state = make_state([0] * 4 + [1] * 4 + [2] * 4)
        assert owned_regions(state, 0) == [0]

    def test_partial_region_not_owned(self):
        state = make_state([0, 0, 0, None, 1, 1, 1, 1, 2, 2, 2, 2])
        assert owned_regions(state, 0) == []
        assert owned_regions(state, 1) == [1]
        assert owned_regions(state, 2) == [2]

    def test_empty_land_owns_nothing(self):
        state = make_state([None] * 12)
        assert owned_regions(state, 0) == []

    def test_unknown_seat_rejected(self):
        state = make_state([0] * 4 + [1] * 4 + [2] * 4)
        with pytest.raises(ValueError, match="unknown seat"):
            owned_regions(state, 99)

    def test_non_state_rejected(self):
        with pytest.raises(ValueError, match="GameState"):
            owned_regions("not a game", 0)
