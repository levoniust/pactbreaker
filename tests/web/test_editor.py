"""The map editor in a real browser against the real server.

Painting happens with real mouse drags (and one real touch), maps are saved
on the real server, a bot game starts on one, and random paintings must be
either accepted by the server or explained by the panel -- never refused by
surprise.
"""

from __future__ import annotations

import json
import random

PANEL = ".ed-panel"


def mark_errors(web):
    return len(web.console_errors) + len(web.page_errors)


def errors_since(web, mark):
    return web.console_errors[mark:] + web.page_errors


def open_editor(web, viewport=(1280, 800), touch=False):
    """A fresh page on #/editor with the admin key set before the first load.

    A plain '#/' load would probe for the not-yet-built start screen and log
    a 404 that has nothing to do with the editor, so the page starts here.
    """
    mark = mark_errors(web)
    if touch:
        context = web._browser.new_context(
            viewport={"width": int(viewport[0]), "height": int(viewport[1])}, has_touch=True)
        web._contexts.append(context)
        page = context.new_page()
        web._track(page)
    else:
        page = web.new_page(viewport, path=None)
    page.add_init_script(
        f"localStorage.setItem('pactbreaker.admin', {json.dumps(web.admin_token)});")
    page.goto(web.base_url + "#/editor")
    page.wait_for_selector(".ed-svg")
    # the editor stylesheet loads with the module; until it applies, the svg is
    # not square and pixel maths would be off
    page.wait_for_function(
        "() => { const r = document.querySelector('.ed-svg').getBoundingClientRect();"
        " return Math.abs(r.height - Math.min(r.width, window.innerHeight * 0.72)) < 1.5; }")
    page.wait_for_timeout(120)
    # let the fixture's own '#/' page finish logging its start.js probe, so the
    # mark below only counts what happens on the editor page
    page.wait_for_timeout(200)
    return page, mark_errors(web)


def cell_to_page(page, cx, cy):
    """Cell coordinates (0..100) to page pixels; the square svg is letterboxed
    inside its box, so the smaller side decides the scale."""
    box = page.locator(".ed-svg").bounding_box()
    side = min(box["width"], box["height"])
    ox = box["x"] + (box["width"] - side) / 2
    oy = box["y"] + (box["height"] - side) / 2
    return (
        ox + (cx * 10 + 5) / 1000 * side,
        oy + (cy * 10 + 5) / 1000 * side,
    )


def drag(page, cx1, cy1, cx2=None, cy2=None, steps=5):
    if cx2 is None:
        cx2, cy2 = cx1, cy1
    x0, y0 = cell_to_page(page, cx1, cy1)
    x1, y1 = cell_to_page(page, cx2, cy2)
    page.mouse.move(x0, y0)
    page.mouse.down()
    for i in range(1, steps + 1):
        page.mouse.move(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
    page.mouse.up()
    page.wait_for_timeout(60)


def tap(page, cx, cy):
    drag(page, cx, cy, steps=1)


def problems(page):
    return page.evaluate("import('/js/editor.js').then(m => m.currentProblems())")


def land_count(page):
    data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
    return len(data["lands"]) if data else 0


def panel_problems(page):
    return int(page.get_attribute(PANEL, "data-problems"))


def test_editor_opens_and_has_tools(web):
    page, mark = open_editor(web)
    for word in ("Paint land", "Erase", "Join two lands", "Sea route", "Name", "Region", "Undo", "Redo"):
        assert page.get_by_role("button", name=word, exact=True).count() >= 1, word
    assert page.get_by_role("button", name="Try it").count() == 1
    assert page.get_by_role("button", name="Save").count() == 1
    assert page.get_by_role("button", name="Play on this map").count() == 1
    assert "Before you can use this map" in page.locator(PANEL).inner_text()
    assert panel_problems(page) >= 1  # an empty sea is not a map yet
    assert errors_since(web, mark) == []
    web.screenshot_page(page, "editor-1280")


def test_editor_screenshots_three_sizes(web):
    open_editor(web)
    web.screenshots("editor", path="#/editor")


def test_paint_drag_saves_on_the_server(web):
    page, mark = open_editor(web)
    # six lands in a row, each touch next to the last: connected, with neighbours
    for i in range(6):
        tap(page, 10 + i * 3, 20)
    assert land_count(page) == 6
    assert panel_problems(page) == 0, problems(page)
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast:has-text('Map saved.')", timeout=5000)
    status, data, _ = web.request("GET", "/api/maps", token=web.admin_token)
    assert status == 200
    assert len(data["maps"]) == 1
    saved = data["maps"][0]
    assert len(saved["lands"]) == 6
    assert saved["name"] == "My map"
    assert errors_since(web, mark) == []


def test_undo_redo(web):
    page, _mark = open_editor(web)
    tap(page, 30, 30)
    assert land_count(page) == 1
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(80)
    assert land_count(page) == 0
    page.get_by_role("button", name="Redo").click()
    page.wait_for_timeout(80)
    assert land_count(page) == 1


def test_random_paintings_accepted_or_explained(web):
    page, mark = open_editor(web)
    for seed in range(5):
        rng = random.Random(seed)
        page.get_by_role("button", name="Empty sea").click()
        page.wait_for_timeout(60)
        strokes = rng.randint(2, 7)
        for _ in range(strokes):
            x = rng.randint(4, 96)
            y = rng.randint(4, 96)
            drag(page, x, y, x + rng.randint(-14, 14), y + rng.randint(-14, 14), steps=4)
        data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
        shown = problems(page)
        status, body, _ = web.request("POST", "/api/maps", data, token=web.admin_token)
        accepted = status == 201
        explained = len(shown) > 0
        # every painting is either accepted by the server or explained by the panel
        assert accepted or explained, (
            f"seed {seed}: refused by surprise: server={status} {body} panel={shown} lands={len(data['lands'])}")
        if accepted:
            web.request("DELETE", f"/api/maps/{body['id']}", token=web.admin_token)
    assert errors_since(web, mark) == []


def test_play_on_this_map_starts_a_bot_game(web):
    page, mark = open_editor(web)
    for i in range(6):
        tap(page, 10 + i * 3, 20)
    assert panel_problems(page) == 0
    data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
    assert errors_since(web, mark) == []
    page.get_by_role("button", name="Play on this map").click()
    page.wait_for_timeout(400)
    assert page.evaluate("location.hash") == "#/new"
    map_id = page.evaluate("JSON.parse(localStorage.getItem('pactbreaker.map'))")
    assert isinstance(map_id, str) and map_id
    game = web.new_game(seats=2, map=data)
    assert game["id"]
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
    assert status == 200
    world = view.get("world") or {}
    assert len(world.get("territories", [])) == 6


def test_change_copy_delete_saved_maps(web):
    page, mark = open_editor(web)
    for i in range(6):
        tap(page, 10 + i * 3, 20)
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast:has-text('Map saved.')", timeout=5000)
    page.wait_for_selector(".ed-savedrow", timeout=5000)
    # copy
    page.locator(".ed-savedrow").first.get_by_role("button", name="Copy").click()
    page.wait_for_selector(".toast:has-text('Map copied.')", timeout=5000)
    status, data, _ = web.request("GET", "/api/maps", token=web.admin_token)
    assert status == 200 and len(data["maps"]) == 2
    # change: load it back into the editor
    page.locator(".ed-savedrow").first.get_by_role("button", name="Change").click()
    page.wait_for_timeout(300)
    assert land_count(page) == 6
    # delete, with a question first
    page.locator(".ed-savedrow").first.get_by_role("button", name="Delete").click()
    dialog = page.locator("dialog[open]")
    assert dialog.count() == 1
    dialog.get_by_role("button", name="Delete").click()
    page.wait_for_timeout(300)
    status, data, _ = web.request("GET", "/api/maps", token=web.admin_token)
    assert status == 200 and len(data["maps"]) == 1
    assert errors_since(web, mark) == []


def test_join_and_sea_route_and_name(web):
    page, mark = open_editor(web)
    tap(page, 20, 20)
    tap(page, 40, 20)
    assert land_count(page) == 2
    page.get_by_role("button", name="Join two lands", exact=True).click()
    tap(page, 20, 20)
    tap(page, 40, 20)
    assert land_count(page) == 1
    # undo the join, then two lands with a sea route between them
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(80)
    assert land_count(page) == 2
    page.get_by_role("button", name="Sea route", exact=True).click()
    tap(page, 20, 20)
    tap(page, 40, 20)
    data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
    assert len(data["sea"]) == 1
    # renaming
    page.get_by_role("button", name="Name", exact=True).click()
    tap(page, 20, 20)
    dialog = page.locator("dialog[open]")
    assert dialog.count() == 1
    field = dialog.locator("input")
    field.fill("Testland")
    dialog.get_by_role("button", name="Name it").click()
    page.wait_for_timeout(150)
    data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
    assert any(land["name"] == "Testland" for land in data["lands"])
    assert errors_since(web, mark) == []


def test_touch_paint_at_phone_size(web):
    page, mark = open_editor(web, viewport=(390, 844), touch=True)
    box = page.locator(".ed-svg").bounding_box()
    x = box["x"] + 0.3 * box["width"]
    y = box["y"] + 0.3 * box["height"]
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(150)
    assert land_count(page) == 1
    web.screenshot_page(page, "editor-touch-390")
    assert errors_since(web, mark) == []


def test_draft_survives_reload(web):
    page, mark = open_editor(web)
    for i in range(3):
        tap(page, 20 + i * 4, 50)
    assert land_count(page) == 3
    page.wait_for_timeout(400)  # let the debounced draft reach localStorage
    page.reload()
    page.wait_for_selector(".ed-svg")
    page.wait_for_timeout(200)
    assert land_count(page) == 3
    assert errors_since(web, mark) == []


def test_open_saved_map_by_id(web):
    page, mark = open_editor(web)
    for i in range(6):
        tap(page, 10 + i * 3, 20)
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast:has-text('Map saved.')", timeout=5000)
    status, data, _ = web.request("GET", "/api/maps", token=web.admin_token)
    map_id = data["maps"][0]["id"]
    # a fresh page on #/editor/ID loads that map
    page2 = web.new_page((1280, 800), path=None)
    page2.add_init_script(
        f"localStorage.setItem('pactbreaker.admin', {json.dumps(web.admin_token)});")
    page2.goto(web.base_url + f"#/editor/{map_id}")
    page2.wait_for_selector(".ed-svg")
    page2.wait_for_timeout(300)
    assert page2.locator(".ed-title").inner_text() == "Change your map"
    assert land_count(page2) == 6
    assert panel_problems(page2) == 0
    assert errors_since(web, mark) == []