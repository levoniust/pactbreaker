import copy
import json
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

from pactbreaker.settings import Settings
from pactbreaker.worldgen import encode, generate
from pactbreaker.worldmap import small_map

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "src" / "pactbreaker" / "web"

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Map test page</title>
<link rel="stylesheet" href="/css/map.css">
</head>
<body style="margin: 0">
<div id="map" style="height: 100dvh"></div>
<script type="module">
import { createMap } from "/js/map.js";
import { THEMES, applyTheme, current } from "/js/themes.js";
const container = document.getElementById("map");
const world = await fetch("/world.json").then((r) => r.json());
const board = await fetch("/board.json").then((r) => r.json());
window.__world = world;
window.__board = board;
window.__picks = [];
window.pb = { THEMES, applyTheme, current, createMap };
window.__make = (worldArg, themeArg, boardArg) => {
  if (window.__map) window.__map.destroy();
  if (boardArg) window.__board = boardArg;
  const map = createMap(container, worldArg || window.__world, themeArg || "grid");
  window.__map = map;
  window.__picks = [];
  map.onPick((id) => window.__picks.push(id));
  map.update(window.__board);
  return map;
};
window.__make(window.__world, "grid", window.__board);
</script>
</body>
</html>
"""


def make_world(territories, shape="continent", regions=5, seed=1):
    settings = Settings(players=4, territories=territories, regions=regions, shape=shape)
    return generate(settings, code=encode(settings, seed)).to_dict()


def board_for(world, owners=None, armies=None, reserved=None):
    seats = [
        {"seat": i, "name": "Seat " + str(i), "alive": True, "mark": mark}
        for i, mark in enumerate(["●", "◆", "▲", "■", "★", "✦"])
    ]
    count = len(world["territories"])
    if owners is None:
        owners = [i % 4 for i in range(count)]
    if armies is None:
        armies = [2 + (i % 3) for i in range(count)]
    if reserved is None:
        reserved = [0] * count
    return {
        "seats": seats,
        "owner": list(owners),
        "armies": list(armies),
        "reserved": list(reserved),
        "round": 1,
        "phase": "attack",
        "world": world,
    }


@pytest.fixture
def open_map(browser):
    cleanups = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            fixture = self.server.fixture
            if path == "/":
                self._send(200, "text/html", PAGE.encode())
            elif path == "/world.json":
                self._send(200, "application/json", json.dumps(fixture["world"]).encode())
            elif path == "/board.json":
                self._send(200, "application/json", json.dumps(fixture["board"]).encode())
            elif path in ("/js/map.js", "/js/themes.js", "/js/board.js", "/js/mountains.js", "/js/islands.js", "/js/hostkey.js", "/js/ui.js"):
                self._send(200, "text/javascript", (WEB / path.lstrip("/")).read_bytes())
            elif path == "/css/map.css":
                self._send(200, "text/css", (WEB / "css" / "map.css").read_bytes())
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def _open(world, board, viewport=(1280, 720), reduced_motion=False):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.fixture = {"world": world, "board": board}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        context = browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]},
            reduced_motion="reduce" if reduced_motion else "no-preference",
            has_touch=viewport[0] <= 480,
        )
        page = context.new_page()
        errors = []

        def on_console(message):
            if message.type == "error":
                errors.append(message.text)

        page.on("console", on_console)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
        page.wait_for_function("window.pb && window.__map")
        cleanups.append(
            lambda: (context.close(), server.shutdown(), server.server_close(), thread.join(timeout=2))
        )
        return page, errors

    yield _open
    for cleanup in cleanups:
        cleanup()


def small_world_board():
    world = small_map().to_dict()
    owners = [0, 0, 0, 0, 1, 1, 1, 1, None, None, None, None]
    armies = [2, 3, 4, 2, 4, 5, 2, 3, 0, 0, 0, 0]
    return world, board_for(world, owners=owners, armies=armies)


def test_themes_have_the_contract_shape_and_apply(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    result = page.evaluate("""() => {
      const keys = Object.keys(window.pb.THEMES).sort();
      const shape = keys.every((k) => {
        const t = window.pb.THEMES[k];
        return t.id === k && typeof t.title === 'string' && t.css && typeof t.css['--bg'] === 'string'
          && t.seatColours.length === 6 && t.seatNames.length === 6
          && typeof t.armiesWord === 'string' && typeof t.landWord === 'string' && typeof t.pactWord === 'string'
          && t.line && typeof t.line.width === 'number' && 'glow' in t.line && 'dash' in t.line && 'corner' in t.line;
      });
      window.pb.applyTheme('space');
      const spaceBg = document.documentElement.style.getPropertyValue('--bg');
      const stored = window.pb.current();
      const fallback = window.pb.applyTheme('no-such-theme');
      return { keys, shape, spaceBg, stored, fallback, defaultBg: window.pb.THEMES.grid.css['--bg'] };
    }""")
    assert result["keys"] == ["grid", "light", "medieval", "plain", "space"]
    assert result["shape"] is True
    assert result["spaceBg"] == result["defaultBg"] or result["spaceBg"]
    assert result["spaceBg"] == "#030711"
    assert result["stored"] == "space"
    assert result["fallback"] == "grid"
    assert errors == []


def test_renders_small_map_with_labels_and_viewbox(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    assert page.locator("g.pb-land").count() == 12
    assert page.locator("text.pb-region-label").count() == 3
    assert page.locator("path.pb-sea-route").count() == 0
    label = page.locator('g.pb-land[data-id="0"]').get_attribute("aria-label")
    assert label == "Northwatch, Seat 0, 2 armies"
    army = page.locator('g.pb-land[data-id="1"] .pb-land-army').text_content()
    assert army == "● 3"
    assert page.locator("svg.pb-map-svg").get_attribute("viewBox")
    assert errors == []


@pytest.mark.parametrize("territories,shape,seed", [(12, "continent", 11), (24, "islands", 22), (60, "ring", 33)])
def test_generated_worlds_and_sea_routes(open_map, territories, shape, seed):
    world = make_world(territories, shape=shape, seed=seed)
    page, errors = open_map(world, board_for(world))
    assert page.locator("g.pb-land").count() == territories
    assert page.locator("path.pb-sea-route").count() == len(world["sea_edges"])
    assert errors == []


def test_click_picks_land_and_nearest_allowed_on_tap(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    page.locator('g.pb-land[data-id="1"]').click()
    assert page.evaluate("window.__picks") == [1]
    assert errors == []


def test_tap_picks_nearest_allowed_land_on_dense_map(open_map):
    world = make_world(60, shape="ring", seed=33)
    page, errors = open_map(world, board_for(world))
    a, b = world["edges"][0]
    page.evaluate("(id) => window.__map.select({choices: new Set([id])})", a)
    centres = page.evaluate("""(ids) => {
      const centre = (id) => {
        const r = document.querySelector('g.pb-land[data-id="' + id + '"]').getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2];
      };
      return { a: centre(ids[0]), b: centre(ids[1]) };
    }""", [a, b])
    x = centres["a"][0] + (centres["b"][0] - centres["a"][0]) * 0.35
    y = centres["a"][1] + (centres["b"][1] - centres["a"][1]) * 0.35
    page.mouse.click(x, y)
    assert page.evaluate("window.__picks") == [a]
    assert errors == []


def test_select_highlights_from_to_and_hint(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    page.evaluate("window.__map.select({from: 1, to: 2, choices: new Set([1, 2, 3]), hint: 'Pick a land'})")
    assert page.locator("g.pb-land.pb-pickable").count() == 3
    assert page.locator("g.pb-land.pb-from").count() == 1
    assert page.locator("g.pb-land.pb-to").count() == 1
    assert page.locator(".pb-map-status").inner_text() == "Pick a land"
    assert errors == []


def test_update_with_animate_shows_then_clears_conquest(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    changed = copy.deepcopy(board)
    changed["owner"][8] = 0
    changed["armies"][8] = 3
    page.evaluate("(board) => window.__map.update(board, {animate: true})", changed)
    assert page.locator("g.pb-land.pb-conquest, .pb-sweep").count() >= 1
    page.wait_for_timeout(750)
    assert page.locator("g.pb-land.pb-conquest, .pb-sweep").count() == 0
    assert errors == []


def test_show_attack_draws_beam_and_dice_with_real_pips(open_map, tmp_path):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    page.evaluate(
        "() => { window.__attack = window.__map.showAttack({from: 0, to: 1, attack: [6, 4, 1], defend: [5, 3]}); return true; }"
    )
    assert page.locator(".pb-beam").count() == 1
    assert page.locator(".pb-pip").count() == 19
    page.screenshot(path=str(tmp_path / "attack-dice.png"))
    page.evaluate("() => window.__attack")
    assert page.locator(".pb-beam").count() == 0
    assert page.locator(".pb-pip").count() == 0
    assert errors == []


def test_reduced_motion_skips_attack_animation(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board, reduced_motion=True)
    page.evaluate(
        "() => window.__map.showAttack({from: 0, to: 1, attack: [6, 4, 1], defend: [5, 3]})"
    )
    assert page.locator(".pb-beam").count() == 0
    assert page.locator(".pb-pip").count() == 0
    assert errors == []


def test_wheel_zoom_dblclick_reset_and_zoom_to(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    assert page.locator(".pb-map").get_attribute("data-zoom") == "1"
    page.mouse.move(640, 360)
    page.mouse.wheel(0, -600)
    page.wait_for_function("document.querySelector('.pb-map').dataset.zoom !== '1'")
    assert float(page.locator(".pb-map").get_attribute("data-zoom")) > 1
    page.mouse.dblclick(640, 360)
    page.wait_for_function("document.querySelector('.pb-map').dataset.zoom === '1'")
    page.evaluate("window.__map.zoomTo([0])")
    assert float(page.locator(".pb-map").get_attribute("data-zoom")) > 1
    assert errors == []


def test_keyboard_enter_picks_and_arrow_moves_to_neighbour(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    page.evaluate("document.querySelector('g.pb-land[data-id=\"0\"]').focus()")
    page.keyboard.press("Enter")
    assert page.evaluate("window.__picks") == [0]
    page.keyboard.press("ArrowRight")
    focused = page.evaluate("document.activeElement?.dataset?.id")
    neighbours = {b for a, b in world["edges"] if a == 0} | {a for a, b in world["edges"] if b == 0}
    assert int(focused) in neighbours
    assert errors == []


def test_phone_sixty_lands_tap_and_hit_area(open_map):
    world = make_world(60, shape="ring", seed=33)
    page, errors = open_map(world, board_for(world), viewport=(390, 844))
    assert page.locator("g.pb-land").count() == 60
    assert page.evaluate("document.documentElement.scrollWidth") <= 391
    hit_px = page.evaluate("""() => {
      const svg = document.querySelector('svg.pb-map-svg');
      const hit = document.querySelector('g.pb-land[data-id="10"] .pb-hit');
      const viewBox = svg.viewBox.baseVal;
      const scale = Math.min(svg.getBoundingClientRect().width / viewBox.width, svg.getBoundingClientRect().height / viewBox.height);
      return Number(hit.getAttribute('r')) * scale;
    }""")
    assert hit_px >= 13.5
    page.locator('g.pb-land[data-id="10"]').tap()
    assert page.evaluate("window.__picks") == [10]
    assert errors == []


def test_screenshots_three_worlds_five_themes_and_sizes(open_map, tmp_path):
    worlds = [
        ("12-continent", make_world(12, shape="continent", seed=11)),
        ("24-islands", make_world(24, shape="islands", seed=22)),
        ("60-ring", make_world(60, shape="ring", seed=33)),
    ]
    page, errors = open_map(worlds[0][1], board_for(worlds[0][1]))
    for name, world in worlds:
        board = board_for(world)
        for theme in ("grid", "space", "medieval", "plain", "light"):
            page.evaluate("(args) => window.__make(args.world, args.theme, args.board)", {"world": world, "theme": theme, "board": board})
            page.wait_for_function("window.__map")
            assert page.locator("g.pb-land").count() == len(world["territories"])
            page.screenshot(path=str(tmp_path / f"{name}-{theme}.png"))
    page.set_viewport_size({"width": 820, "height": 1180})
    page.evaluate("(args) => window.__make(args.world, 'grid', args.board)", {"world": worlds[1][1], "board": board_for(worlds[1][1])})
    page.screenshot(path=str(tmp_path / "24-islands-grid-tablet.png"))
    assert errors == []

    phone_world = worlds[2][1]
    phone_page, phone_errors = open_map(phone_world, board_for(phone_world), viewport=(390, 844))
    phone_page.screenshot(path=str(tmp_path / "60-ring-grid-phone.png"))
    assert phone_errors == []


def test_odd_inputs_do_not_throw(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    result = page.evaluate("""() => {
      const div = document.createElement('div');
      div.style.height = '300px';
      document.body.appendChild(div);
      const weird = { territories: [{id: 0, name: 'No Poly', region: 0, x: 100, y: 100}], regions: [{id: 0, name: 'Only', bonus: 1}], edges: [], sea_edges: [] };
      const map = window.pb.createMap(div, weird, 'no-such-theme');
      map.update(undefined);
      map.update({});
      map.select({choices: [0, 99, -1], from: 999});
      const attack = map.showAttack(null);
      const attack2 = map.showAttack({from: 999, to: 1, attack: [99], defend: []});
      map.zoomTo([]);
      map.zoomTo([0]);
      map.showPlague([0, 99]);
      map.animatePlace([0]);
      map.destroy();
      map.update(window.__board);
      div.remove();
      return Promise.all([attack, attack2]).then(() => true);
    }""")
    assert result is True
    assert errors == []


OVERLAP_JS = """() => {
  const visible = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 ? r : null; };
  const regions = [...document.querySelectorAll('text.pb-region-label')].map((el) => ({el, r: visible(el)})).filter((x) => x.r);
  const lands = [...document.querySelectorAll('.pb-land text')].map((el) => ({el, r: visible(el)})).filter((x) => x.r);
  const overlaps = [];
  for (const a of regions) for (const b of lands) {
    if (a.r.left < b.r.right && a.r.right > b.r.left && a.r.top < b.r.bottom && a.r.bottom > b.r.top) {
      overlaps.push([a.el.textContent, b.el.textContent, b.el.getAttribute('class')]);
    }
  }
  return {regions: regions.length, lands: lands.length, overlaps};
}"""

def _font_sizes(page):
    return page.evaluate("""() => {
      const svg = document.querySelector('svg.pb-map-svg');
      const vb = svg.viewBox.baseVal;
      const sr = svg.getBoundingClientRect();
      const scale = Math.min(sr.width / vb.width, sr.height / vb.height) * Number(document.querySelector('.pb-map').dataset.zoom);
      const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const sizes = (sel) => [...document.querySelectorAll(sel)].filter(vis).map((el) => parseFloat(getComputedStyle(el).fontSize) * scale);
      const army = sizes('.pb-land-army');
      const names = sizes('.pb-land-name, .pb-land-owner, .pb-region-label');
      return {army_min: army.length ? Math.min(...army) : None, name_min: names.length ? Math.min(...names) : None, army_count: army.length, name_count: names.length};
    }""")


def test_region_labels_do_not_overlap_land_labels_on_40_worlds(open_map):
    import time

    started = time.monotonic()
    world, board = small_world_board()
    page, errors = open_map(world, board)
    worlds = []
    for i in range(40):
        n = [12, 18, 24, 36, 48, 60][i % 6]
        shape = ["continent", "islands", "ring", "two_fronts"][i % 4]
        w = make_world(n, shape=shape, seed=100 + i)
        worlds.append((w, board_for(w)))
    for viewport in ((1280, 800), (390, 844)):
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        for w, b in worlds:
            page.evaluate("(args) => window.__make(args.world, 'grid', args.board)", {"world": w, "board": b})
            result = page.evaluate(OVERLAP_JS)
            assert result["overlaps"] == [], (viewport, result)
            if viewport[0] == 1280:
                assert result["regions"] >= 1
    assert time.monotonic() - started < 15
    assert errors == []


def test_region_labels_stay_clear_after_hover_and_select(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    page.locator('g.pb-land[data-id="1"]').hover()
    assert page.evaluate(OVERLAP_JS)["overlaps"] == []
    page.evaluate("window.__map.select({from: 1, to: 2})")
    assert page.evaluate(OVERLAP_JS)["overlaps"] == []
    assert errors == []


@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_army_and_name_sizes_follow_the_screen(open_map, viewport):
    world = make_world(60, shape="ring", seed=33)
    page, errors = open_map(world, board_for(world), viewport=viewport)
    result = _font_sizes(page)
    assert result["army_count"] == 60
    assert result["army_min"] >= 12 - 0.01
    if result["name_count"]:
        assert result["name_min"] >= 10 - 0.01
    assert errors == []


def test_owner_hidden_until_hover_or_chosen_and_names_trimmed_on_phone(open_map):
    world = make_world(60, shape="ring", seed=33)
    page, errors = open_map(world, board_for(world), viewport=(390, 844))
    visible_owners = page.evaluate("() => [...document.querySelectorAll('.pb-land-owner')].filter((el) => getComputedStyle(el).display !== 'none').length")
    assert visible_owners == 0
    visible_names = page.evaluate("() => [...document.querySelectorAll('.pb-land-name')].filter((el) => getComputedStyle(el).display !== 'none').length")
    assert visible_names < len(world["territories"])
    a, b = world["edges"][0]
    neighbours = {b} | {x for edge in world["edges"] if a in edge for x in edge if x != a}
    page.evaluate("(id) => window.__map.select({from: id})", a)
    shown_names = page.evaluate("() => [...document.querySelectorAll('.pb-land-name')].filter((el) => getComputedStyle(el).display !== 'none').map((el) => Number(el.closest('g.pb-land').dataset.id))")
    shown_owners = page.evaluate("() => [...document.querySelectorAll('.pb-land-owner')].filter((el) => getComputedStyle(el).display !== 'none').map((el) => Number(el.closest('g.pb-land').dataset.id))")
    assert a in shown_names and neighbours <= set(shown_names)
    assert shown_owners == [a]
    assert errors == []


def test_wheel_zoom_capped_at_four_and_whole_map_button(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    assert page.locator(".pb-whole-map").is_hidden()
    assert page.evaluate("() => getComputedStyle(document.querySelector('.pb-map')).touchAction") == "pan-y"
    page.mouse.move(640, 360)
    for _ in range(8):
        page.mouse.wheel(0, -600)
    page.wait_for_function("Number(document.querySelector('.pb-map').dataset.zoom) >= 3.9")
    assert float(page.locator(".pb-map").get_attribute("data-zoom")) <= 4.001
    assert page.evaluate("() => getComputedStyle(document.querySelector('.pb-map')).touchAction") == "none"
    assert page.locator(".pb-whole-map").is_visible()
    page.locator(".pb-whole-map").click()
    page.wait_for_function("document.querySelector('.pb-map').dataset.zoom === '1'")
    assert page.locator(".pb-whole-map").is_hidden()
    assert errors == []


def test_drag_does_not_pick_a_land(open_map):
    world, board = small_world_board()
    page, errors = open_map(world, board)
    rect = page.locator('g.pb-land[data-id="1"]').bounding_box()
    x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 30, y + 20, steps=5)
    page.mouse.up()
    assert page.evaluate("window.__picks") == []
    assert errors == []


def test_screenshots_all_themes_at_three_sizes(open_map, tmp_path):
    world = make_world(24, shape="islands", seed=22)
    page, errors = open_map(world, board_for(world), viewport=(1280, 800))
    for viewport in ((1280, 800), (820, 1180), (390, 844)):
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        for theme in ("grid", "space", "medieval", "plain", "light"):
            page.evaluate("(args) => window.__make(args.world, args.theme, args.board)", {"world": world, "theme": theme, "board": board_for(world)})
            page.wait_for_timeout(50)
            assert page.locator("g.pb-land").count() == len(world["territories"])
            page.screenshot(path=str(tmp_path / f"24-islands-{theme}-{viewport[0]}x{viewport[1]}.png"))
    assert errors == []


def test_shipped_js_uses_no_innerhtml_or_cdn():
    for name in ("map.js", "themes.js", "islands.js"):
        text = (WEB / "js" / name).read_text()
        assert "innerHTML" not in text
        assert "https://" not in text
    assert "innerHTML" not in (WEB / "css" / "map.css").read_text()


def test_a_long_land_with_a_close_neighbour_shows_its_name(open_map):
    """A newcomer could not say which land it meant: its name was missing although there was room."""
    # land 0 is wide; the centre of land 1 lies close below it
    world, board = small_world_board()
    world = json.loads(json.dumps(world))
    lands = world["territories"]
    wide, below = lands[0], lands[1]
    x, y = wide["x"], wide["y"]
    wide["polygon"] = [[x - 90, y - 50], [x + 90, y - 50], [x + 90, y + 25], [x - 90, y + 25]]
    wide["name"] = "Nasamvov"
    below["x"], below["y"] = x, y + 52
    below["polygon"] = [[x - 30, y + 25], [x + 30, y + 25], [x + 30, y + 80], [x - 30, y + 80]]
    below["name"] = "Gimfofurland"
    page, errors = open_map(world, board)
    shown = "(id) => getComputedStyle(document.querySelector(`g.pb-land[data-id='${id}'] .pb-land-name`)).display !== 'none'"
    assert page.evaluate(shown, wide["id"]) is True
    assert page.evaluate(shown, below["id"]) is False  # this one really has no room
    assert errors == []


def test_a_name_slides_aside_to_stay_inside_its_land(open_map):
    world, board = small_world_board()
    world = json.loads(json.dumps(world))
    land, near = world["territories"][:2]
    x, y = land["x"], land["y"]
    land["polygon"] = [[x - 20, y - 60], [x + 120, y - 60], [x + 120, y + 25], [x - 20, y + 25]]
    land["name"] = "Nasamvov"
    near["x"], near["y"] = x, y + 52
    near["polygon"] = [[x - 30, y + 25], [x + 30, y + 25], [x + 30, y + 80], [x - 30, y + 80]]
    page, errors = open_map(world, board)
    box = page.evaluate("""(id) => {
      const text = document.querySelector(`g.pb-land[data-id='${id}'] .pb-land-name`);
      const b = text.getBBox(); return [getComputedStyle(text).display, b.x, b.x + b.width]; }""", land["id"])
    assert box[0] != "none" and x - 20 <= box[1] and box[2] <= x + 120
    assert errors == []
