"""Borders the world generator closed are drawn as mountains, and the page says why there is no way through."""
from __future__ import annotations

import math
from collections import defaultdict

from tests.web.test_game import gweb, open_game, assert_clean, quick_settings  # noqa: F401
from tests.web.test_map_choices import to_attack, view_of


def closed_pairs(world):
    """Counted another way than the page does: by the pieces of outline two lands have in common."""
    lands_of = defaultdict(set)
    for land in world["territories"]:
        outline = [tuple(point) for point in land["polygon"]]
        for piece in zip(outline, outline[1:] + outline[:1]):
            if math.dist(*piece) > 0.1:
                lands_of[frozenset(piece)].add(land["id"])
    touching = {tuple(sorted(ids)) for ids in lands_of.values() if len(ids) == 2}
    return touching - {tuple(edge) for edge in world["edges"]}


def drawn_pairs(page):
    return {tuple(pair) for pair in page.evaluate(
        "[...document.querySelectorAll('.pb-mountain')].map(g => [Number(g.dataset.from), Number(g.dataset.to)])")}


def test_every_closed_border_is_drawn_and_no_other(gweb):
    seen = 0
    for _ in range(3):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game)
        page._web = gweb
        wanted = closed_pairs(view_of(gweb, game)["world"])
        assert drawn_pairs(page) == wanted
        assert page.locator(".pb-map-legend", has_text="Mountains: no way through").count() == (1 if wanted else 0)
        seen += len(wanted)
    assert seen, "three random worlds without a single mountain"
    assert_clean(gweb)


def test_lands_that_meet_in_a_corner_get_no_mountains(gweb):
    """3 of 1000 worlds have such a corner; these seeds are three of them."""
    from pactbreaker import worldgen
    from pactbreaker.settings import make
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    settings = make("quick", players=2)
    for seed in (593, 1534, 2811, *range(40)):
        world = worldgen.generate(settings, worldgen.encode(settings, seed))
        world = world.to_dict() if hasattr(world, "to_dict") else world
        drawn = page.evaluate("""async (world) => (await import("/js/mountains.js")).closedBorders(world).map((b) => [b.a, b.b])""", world)
        assert {tuple(pair) for pair in drawn} == closed_pairs(world), seed


def test_the_pure_functions(gweb):
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    found = page.evaluate("""async () => {
      const { closedBorders, pointsAlong } = await import("/js/mountains.js");
      const box = (id, x) => ({ id, polygon: [[x, 0], [x + 10, 0], [x + 10, 5], [x + 10, 10], [x, 10], [x, 5]] });
      const lands = [box(0, 0), box(1, 10), box(2, 20)];
      return {
        one: closedBorders({ territories: lands, edges: [[1, 0]] }),
        none: closedBorders({ territories: lands, edges: [[0, 1], [1, 2]] }),
        unfinished: closedBorders({ territories: lands, edges: [] }),
        odd: [closedBorders(null), closedBorders({ territories: [null, { id: 1 }], edges: [[0, 1], null] })],
        along: pointsAlong([[0, 0], [30, 0], [30, 30]], 20),
        short: pointsAlong([[0, 0], [4, 0]], 20),
      };
    }""")
    assert [(b["a"], b["b"]) for b in found["one"]] == [(1, 2)]
    assert found["one"][0]["runs"] == [[[20, 0], [20, 5], [20, 10]]]
    assert found["none"] == [] and found["unfinished"] == [] and found["odd"] == [[], []]
    assert found["along"] == [[10, 0], [30, 0], [30, 20]]
    assert found["short"] == [[2, 0]]


def pairs_behind_mountains(view):
    """(own land, enemy land) with mountains between them, where the own land has another target."""
    lands, edges = view["territories"], {tuple(edge) for edge in view["world"]["edges"]}

    def joined(a, b):
        return tuple(sorted((a, b))) in edges

    return [(a, b) for pair in closed_pairs(view["world"]) for a, b in (pair, pair[::-1])
            if lands[a]["owner"] == 0 and lands[a]["armies"] >= 2 and lands[b]["owner"] == 1
            and any(lands[n]["owner"] == 1 and joined(a, n) for n in range(len(lands)))
            and not any(lands[n]["owner"] == 0 and lands[n]["armies"] >= 2 and joined(b, n) for n in range(len(lands)))]


def test_the_page_says_that_mountains_are_in_the_way(gweb):
    opened = 0
    for _ in range(150):  # the map is random: look for a fitting one first, that is quick without a page
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        if not pairs_behind_mountains(view_of(gweb, game)):
            continue
        opened += 1
        page = open_game(gweb, game)
        page._web = gweb
        pairs = pairs_behind_mountains(view_of(gweb, game)) if to_attack(page) else []
        if not pairs:
            page.close()
            continue
        for land in pairs[0]:
            page.locator(f'.pb-land[data-id="{land}"]').focus()
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
        page.locator(".g-turn", has_text="Mountains stand between").wait_for(timeout=4000)
        assert_clean(gweb)
        return
    raise AssertionError(f"150 random games had no such pair, {opened} looked good at first")
