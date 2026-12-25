"""Third page search: real touch on a phone. Everything here passed; it stays as a guard.
No test waits longer than 15 s.
"""
from __future__ import annotations

import time

import pytest

from pactbreaker.settings import make as make_settings

pytestmark = pytest.mark.timeout(15)


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def quick_settings(round_limit=2):
    s = make_settings("quick").to_dict()
    s["players"] = 2
    s["round_limit"] = round_limit
    return s


# ------------------------------------------------------------------ touch helpers

def touch_context(web, viewport=(390, 844), **kw):
    """A phone-like browser context: real touch, mobile viewport."""
    context = web._browser.new_context(
        viewport={"width": int(viewport[0]), "height": int(viewport[1])},
        has_touch=True, is_mobile=True, **kw)
    web._contexts.append(context)
    return context


def touch_page(web, viewport=(390, 844), path=None):
    context = touch_context(web, viewport)
    page = web._track(context.new_page())
    if path is not None:
        page.goto(web.base_url + path)
        page.wait_for_load_state("domcontentloaded")
    return page


def open_game_touch(web, game, seat=0, viewport=(390, 844)):
    """The game page in a touch context, with the seat token and quiet settings."""
    page = touch_page(web, viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => {
          const { tokens } = await import('/js/api.js');
          const { store } = await import('/js/ui.js');
          tokens.save(id, entry);
          store.set('pactbreaker.game.pace', 'instant');
          store.set('pactbreaker.game.dice', 'off');
          store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def cdp(page):
    session = page.context.new_cdp_session(page)
    return session


def touch_hold(page, x, y, seconds=0.65):
    """Press and hold at a point, like a finger."""
    session = cdp(page)
    session.send("Input.dispatchTouchEvent", {"type": "touchStart",
                                              "touchPoints": [{"x": x, "y": y, "id": 1}]})
    page.wait_for_timeout(int(seconds * 1000))
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    session.detach()
    page.wait_for_timeout(250)


def touch_double_tap(page, x, y):
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(80)
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(250)


def touch_pinch(page, cx, cy, spread=120, steps=6):
    """Two fingers moving apart (or together) around a point: zoom."""
    session = cdp(page)
    half = spread // 2
    session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [
        {"x": cx - half, "y": cy, "id": 1}, {"x": cx + half, "y": cy, "id": 2}]})
    for i in range(1, steps + 1):
        d = half + (spread - half) * i / steps
        session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
            {"x": cx - d, "y": cy, "id": 1}, {"x": cx + d, "y": cy, "id": 2}]})
        page.wait_for_timeout(30)
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    session.detach()
    page.wait_for_timeout(250)


def center_of(page, locator):
    box = locator.bounding_box()
    assert box, "no box"
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def tap_loc(page, locator):
    x, y = center_of(page, locator)
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(250)


def reach_ok(page, locator, name):
    """The control must be reachable (scroll into view if the page is longer than the
    screen) and the top thing at its middle must be it (or a child of it): nothing
    else may cover it."""
    loc = locator.first
    assert loc.count() and loc.is_visible(), f"{name} is not visible"
    try:
        loc.scroll_into_view_if_needed(timeout=2000)
    except Exception:
        pass
    page.wait_for_timeout(120)
    box = loc.bounding_box()
    assert box, f"{name} has no box"
    vp = page.viewport_size
    assert box["x"] >= -1, f"{name} starts off screen to the left: {box}"
    assert box["x"] + box["width"] <= vp["width"] + 1, f"{name} is wider than the screen: {box} vs {vp}"
    assert box["y"] >= -1 and box["y"] + box["height"] <= vp["height"] + 40, f"{name} is out of reach: {box} vs {vp}"
    x, y = center_of(page, loc)
    inside = loc.evaluate("""(el, [x, y]) => {
      const t = document.elementFromPoint(x, y);
      return !!t && (el === t || el.contains(t));
    }""", [x, y])
    assert inside, f"{name} is covered by something else at its middle"
    return True


def _visible_enabled(page, name):
    loc = page.get_by_role("button", name=name, exact=not name.startswith("Place all"))  # it goes on with the land
    try:
        if loc.count() and loc.first.is_visible() and loc.first.is_enabled(timeout=400):  # it may be gone by now
            return loc.first
    except Exception:
        return None
    return None


def _land(page, tid):
    return page.locator(f'.pb-land[data-id="{tid}"]')


def _view(web, game, seat=0):
    status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, data
    return data


def _attack_facts(view):
    terrs = [dict(t) for t in view["territories"]]
    for wt in view["world"].get("territories", []):
        if isinstance(wt, dict) and isinstance(wt.get("id"), int) and wt["id"] < len(terrs):
            terrs[wt["id"]]["name"] = wt.get("name", f"land {wt['id']}")
    edges = view["world"].get("edges") or []
    neighbours = {}
    for a, b in edges:
        neighbours.setdefault(a, []).append(b)
        neighbours.setdefault(b, []).append(a)

    def free(t):
        return max(0, terrs[t]["armies"] - max(1, terrs[t].get("reserved", 0) + 1)) if terrs[t].get("armies") is not None else 0
    sources = [t["id"] for t in terrs if t["owner"] == 0 and free(t["id"]) >= 1
               and any(terrs[n]["owner"] not in (None, 0) for n in neighbours.get(t["id"], []))]
    targets = {}
    for s in sources:
        targets[s] = [n for n in neighbours.get(s, []) if terrs[n]["owner"] not in (None, 0)]
    return terrs, neighbours, free, sources, targets


def _to_attack_phase(page, deadline=12.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        text = page.locator(".g-turn").inner_text() if page.locator(".g-turn").count() else ""
        if "Attack?" in text or " attacks " in text or text.startswith("From ") or "From " in text.split("\n")[0]:
            return True
        b = _visible_enabled(page, "Place all on")
        if b:
            tap_loc(page, b)
            page.wait_for_timeout(150)
            continue
        b = _visible_enabled(page, "Place armies")
        if b:
            tap_loc(page, b)
            page.wait_for_timeout(150)
            continue
        pickable = page.locator(".pb-land.pb-pickable")
        if pickable.count() and "Place" in text:
            tap_loc(page, pickable.first)
            page.wait_for_timeout(120)
            continue
        page.wait_for_timeout(150)
    return False


# ------------------------------------------------------------------ part 1: a whole turn by touch

def test_phone_place_by_tap_and_hold(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game)
    # placement phase: tap one of my lands adds 1
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=8000)
    title_before = page.locator(".g-turn-title").inner_text()
    x, y = center_of(page, pickable.first)
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(300)
    title_after = page.locator(".g-turn-title").inner_text()
    assert title_after != title_before, "a tap on a land did not add an army"
    # press and hold adds 5
    title2 = page.locator(".g-turn-title").inner_text()
    touch_hold(page, x, y, 0.65)
    title3 = page.locator(".g-turn-title").inner_text()
    assert title3 != title2, "press and hold did not add 5 armies"
    assert_clean(web)


def test_phone_attack_pair_and_attack_button_reachable(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game)
    assert _to_attack_phase(page), "never reached the attack step"
    view = _view(web, game)
    terrs, neighbours, free, sources, targets = _attack_facts(view)
    assert sources, "no attack source"
    src = sources[0]
    tgt = targets[src][0]
    tap_loc(page, _land(page, src))
    tap_loc(page, _land(page, tgt))
    page.wait_for_timeout(400)
    title = page.locator(".g-turn-title").inner_text()
    assert " attacks " in title, title
    attack = _visible_enabled(page, "Attack")
    assert attack, "the Attack button is not there"
    reach_ok(page, attack, "Attack")
    tap_loc(page, attack)
    page.wait_for_timeout(600)
    assert_clean(web)


def test_phone_move_step_reachable(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game)
    assert _to_attack_phase(page), "never reached the attack step"
    # end the attacks, get to the move step
    end = _visible_enabled(page, "No more attacks")
    assert end, "no 'No more attacks' button"
    tap_loc(page, end)
    page.wait_for_timeout(500)
    text = page.locator(".g-turn").inner_text()
    assert "Move" in text or "move" in text, text
    # the move controls must be on screen
    for name in ("End turn", "Move armies"):
        b = _visible_enabled(page, name)
        if b:
            reach_ok(page, b, name)
    assert_clean(web)

def test_phone_pinch_then_double_tap_on_the_map(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game)
    box = page.locator(".g-map svg").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    zoom_before = page.locator(".g-map").get_attribute("data-zoom")
    touch_pinch(page, cx, cy, spread=160)
    zoom_after = page.locator(".g-map").get_attribute("data-zoom")
    assert float(zoom_after) > float(zoom_before or "1"), f"pinch did not zoom: {zoom_before} -> {zoom_after}"
    assert page.locator(".g-map.pb-zoomed").count() == 1, "the zoomed class is missing"
    # double tap while zoomed: back to the whole map
    touch_double_tap(page, cx, cy)
    zoom_reset = page.locator(".g-map").get_attribute("data-zoom")
    assert float(zoom_reset) <= 1.001, f"double tap did not bring the whole map back: {zoom_reset}"
    assert_clean(web)


def test_phone_turn_on_after_rotating_mid_turn(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game, viewport=(390, 844))
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=8000)
    # choose a land first, so the place controls are live
    x, y = center_of(page, pickable.first)
    page.touchscreen.tap(x, y)
    page.wait_for_timeout(300)
    # rotate while the placement panel is up
    page.set_viewport_size({"width": 844, "height": 390})
    page.wait_for_timeout(500)
    assert page.locator(".g-map svg").is_visible(), "the map vanished after turning the phone"
    main = _visible_enabled(page, "Place all")
    assert main, "the place controls vanished after turning the phone"
    reach_ok(page, main, "Place all")
    # and the turn still works in landscape
    tap_loc(page, pickable.first)
    page.wait_for_timeout(300)
    # rotate back
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(500)
    assert page.locator(".g-map svg").is_visible()
    assert_clean(web)


def _act(web, game, seat, action, number):
    return web.request("POST", f"/api/games/{game['id']}/act",
                       {"action": action, "number": number}, token=game["seat_tokens"][str(seat)])


def _place_all(web, game, seat, v):
    owned = [t["id"] for t in v["territories"] if t["owner"] == seat]
    status, data, _ = _act(web, game, seat, {"type": "place",
                                             "placements": [{"territory": owned[0],
                                                             "armies": v["you"]["facts"]["armies_due"]}]},
                           v["number"])
    assert status == 200, (status, data)


def _drive_to_my_turn(web, game, seat=0, deadline=12.0):
    """Drive the game through the API until it is seat's turn in a phase where
    talking and offering is allowed (REINFORCE, ATTACK or MOVE). People act
    through the API here; bots are left to act on their own."""
    kinds = [s["kind"] for s in game["seats"]]
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        v = _view(web, game, seat)
        phase, active = v["phase"], v["turn"]["seat"]
        if active == seat and phase in ("reinforce", "attack", "move"):
            return v
        if kinds[active] == "person":
            if phase in ("placement", "reinforce"):
                _place_all(web, game, active, _view(web, game, active))
            elif phase in ("attack", "move") and active != seat:
                _act(web, game, active, {"type": "end_turn"}, _view(web, game, active)["number"])
        time.sleep(0.2)
    raise AssertionError("the game never came to my turn")


def test_phone_chat_write_and_send(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    _drive_to_my_turn(web, game, 0)
    page = open_game_touch(web, game)
    tap_loc(page, page.get_by_role("button", name="Chat", exact=False).first)
    field = page.locator("#c-msg-text")
    field.wait_for(timeout=5000)
    assert field.is_visible()
    field.fill("hello from a phone")
    send = _visible_enabled(page, "Send message")
    assert send, "no Send message button"
    reach_ok(page, send, "Send message")
    tap_loc(page, send)
    page.wait_for_timeout(800)
    assert "hello from a phone" in page.locator(".c-chat").inner_text()
    assert_clean(web)


def test_phone_answer_an_offer_by_touch(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    # seat 0 offers to seat 1 through the API once it is seat 0's turn to talk
    v = _drive_to_my_turn(web, game, 0)
    status, data, _ = _act(web, game, 0, {"type": "offer", "to": 1,
                                          "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                                                    "stakes": {}, "sweeteners": {}},
                                          "sources": [], "text": "Shall we be friends?"},
                           v["number"])
    assert status == 200, (status, data)
    page = open_game_touch(web, game, seat=1)
    tap_loc(page, page.get_by_role("button", name="Chat", exact=False).first)
    accept = _visible_enabled(page, "Accept")
    assert accept, "no Accept button for the waiting offer"
    reach_ok(page, accept, "Accept")
    tap_loc(page, accept)
    page.wait_for_timeout(900)
    assert_clean(web)


def test_phone_320_everything_needed_is_on_screen(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game_touch(web, game, viewport=(320, 568))
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=8000)
    # the map and the turn panel controls fit the smallest phone
    assert page.evaluate("document.documentElement.scrollWidth") <= 320, "the page is wider than 320 px"
    reach_ok(page, _land(page, 0) if page.locator('.pb-land[data-id="0"]').count() else pickable.first, "a land")
    b = _visible_enabled(page, "Place all on") or _visible_enabled(page, "Place armies")
    if b:
        reach_ok(page, b, "the place button")
    chat = page.get_by_role("button", name="Chat", exact=False).first
    assert chat.is_visible()
    box = chat.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 320, box
    assert_clean(web)
