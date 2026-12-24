"""Page attack round 5 (file 6): re-breaking the round-3 fixes in game.js.

Subjects: refreshReach / attackChoices / strongestBeside, Suggest when there
is no good attack, moveNames / reachableOwn and changing a target,
renderLongWait. Boards are set exactly through gweb.httpd.games(), then the
page is reloaded. Faults are @pytest.mark.xfail(strict=True) plus entries in
docs/ATTACK-PAGE-5.md; each was read once with --runxfail.
"""
from __future__ import annotations

import json

import pytest

from tests.web.test_game import gweb, open_game, open_host, assert_clean, quick_settings
from tests.web.test_map_choices import to_attack, view_of, neighbours, free_of

pytestmark = pytest.mark.timeout(40)


def _state(gweb, game):
    return next(record for record in gweb.httpd.games() if record.id == game["id"]).game.state


def _names(gweb, game):
    return [land["name"] for land in view_of(gweb, game)["world"]["territories"]]


def _title(page):
    return page.locator(".g-turn-title").inner_text()


def _sentence(page):
    return page.locator(".g-turn-sentence").inner_text()


def _press(page, tid):
    page.locator(f'.pb-land[data-id="{tid}"]').click()
    page.wait_for_timeout(250)


def _badge(page, tid):
    return page.locator(f'.pb-badge[data-land="{tid}"]')


def _try_board(gweb, setup, settings=None, retries=8):
    for _ in range(retries):
        game = gweb.new_game(["person", "bot"], settings=settings or quick_settings())
        page = open_game(gweb, game)
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        info = setup(_state(gweb, game))
        if not info:
            page.close()
            continue
        page.reload()
        page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        return page, game, info
    raise AssertionError("no board with the needed geometry")


def _one_source(state, source_armies=12, target_armies=2):
    near = state.world.neighbours
    for s in range(len(state.owner)):
        for t in near(s):
            for x in near(s):
                if x != t and x not in near(t):
                    quiet = [land for land in range(len(state.owner))
                             if not {t, x} & {land, *near(land)}]
                    if quiet:
                        state.owner[:] = [0] * len(state.owner)
                        state.armies[:] = [1] * len(state.armies)
                        state.owner[t] = state.owner[x] = 1
                        state.armies[s] = source_armies
                        state.armies[t] = target_armies
                        state.armies[x] = 9
                        return {"source": s, "target": t, "other": x, "quiet": quiet[0]}
    return None


def _move_board(gweb, setup, retries=8):
    for _ in range(retries):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game)
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        info = setup(_state(gweb, game))
        if not info:
            page.close()
            continue
        page.reload()
        page.wait_for_function(
            "() => { const t = document.querySelector('.g-turn-title')?.textContent || ''; return t.includes('Attack?') || t.includes('No attack possible'); }",
            timeout=8000)
        page.get_by_role("button", name="No more attacks").click()
        page.locator(".g-turn-title", has_text="Move armies once").wait_for(timeout=5000)
        return page, game, info
    raise AssertionError("no move board with the needed geometry")


def _all_mine(state, source_armies=6):
    for s in range(len(state.owner)):
        if len(state.world.neighbours(s)) >= 2:
            state.owner[:] = [0] * len(state.owner)
            state.armies[:] = [1] * len(state.armies)
            state.armies[s] = source_armies
            return {"source": s}
    return None


def _trigger_reload_via_chat(page, text="still here"):
    page.locator("#c-msg-text").fill(text)
    page.get_by_role("button", name="Send message").click()
    page.wait_for_timeout(1500)


def _intercept_get(gweb, page, game, mutate):
    def handle(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith(f"/api/games/{game['id']}"):
            status, data, _ = gweb.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
            assert status == 200, data
            mutate(data)
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))
        else:
            route.continue_()
    page.route("**/api/games/**", handle)
    return handle


def test_stop_when_is_clamped_when_source_armies_fall_on_reload(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))
    _press(page, info["source"])
    _press(page, info["target"])
    for _ in range(5):
        page.get_by_role("button", name="+", exact=True).click()
        page.wait_for_timeout(120)
    assert "Stop when 6 armies are left" in page.locator(".g-turn").inner_text()
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][info["source"]].__setitem__("armies", 3))
    _trigger_reload_via_chat(page)
    assert "Stop when 6 armies are left" not in page.locator(".g-turn").inner_text(), page.locator(".g-turn").inner_text()
    assert "Stop when 2 armies are left" in page.locator(".g-turn").inner_text(), page.locator(".g-turn").inner_text()
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_move_target_change_keeps_the_amount_set(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    dests = [t for t in range(len(_names(gweb, game))) if t != info["source"]][:2]
    _press(page, info["source"])
    _press(page, dests[0])
    assert "Move 5 armies" in _sentence(page), _sentence(page)
    for _ in range(2):
        page.get_by_role("button", name="−", exact=True).click()
        page.wait_for_timeout(120)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    _press(page, dests[1])
    assert _title(page).endswith(_names(gweb, game)[dests[1]]), _title(page)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    assert_clean(gweb)


def test_attack_target_change_keeps_stop_when(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))
    _press(page, info["source"])
    _press(page, info["target"])
    for _ in range(3):
        page.get_by_role("button", name="+", exact=True).click()
        page.wait_for_timeout(120)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text()
    _press(page, info["other"])
    assert _title(page).endswith(f"attacks {_names(gweb, game)[info['other']]}"), _title(page)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text(), page.locator(".g-turn").inner_text()
    assert_clean(gweb)


def _only_empty_with_one_free(state):
    for s in range(len(state.owner)):
        for e in state.world.neighbours(s):
            state.owner[:] = [0] * len(state.owner)
            state.armies[:] = [1] * len(state.armies)
            state.owner[e] = None
            state.armies[e] = 0
            state.armies[s] = 2  # one free army, enough to take empty land
            return {"source": s, "empty": e}
    return None


def test_suggest_takes_empty_land_with_one_free_army(gweb):
    page, game, info = _try_board(gweb, _only_empty_with_one_free)
    names = _names(gweb, game)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-turn-title", has_text=f"{names[info['source']]} attacks {names[info['empty']]}").wait_for(timeout=5000)
    assert_clean(gweb)


def _articulation_move(state):
    """All mine, source -> dest only through middle (removing middle disconnects them)."""
    near = state.world.neighbours

    def connected(a, b, banned):
        seen, queue = {a}, [a]
        while queue:
            for nxt in near(queue.pop()):
                if nxt != banned and nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        return b in seen

    for a in range(len(state.owner)):
        for mid in near(a):
            for dest in near(mid):
                if dest == a or dest in near(a) or not connected(a, dest, -1) or connected(a, dest, mid):
                    continue
                state.owner[:] = [0] * len(state.owner)
                state.armies[:] = [1] * len(state.armies)
                state.armies[a] = 6
                return {"source": a, "middle": mid, "dest": dest}
    return None


def test_move_destination_cleared_when_intermediate_land_changes_owner(gweb):
    page, game, info = _move_board(gweb, _articulation_move)
    names = _names(gweb, game)
    _press(page, info["source"])
    _press(page, info["dest"])
    assert _title(page) == f"{names[info['source']]} to {names[info['dest']]}", _title(page)
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][info["middle"]].__setitem__("owner", 1))
    _trigger_reload_via_chat(page)
    assert _title(page) != f"{names[info['source']]} to {names[info['dest']]}", _title(page)
    assert page.locator(".g-main-btn").is_disabled(), _title(page)
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_keyboard_can_change_move_target(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dests = [t for t in range(len(names)) if t != info["source"]][:2]
    _press(page, info["source"])
    page.locator(f'.pb-land[data-id="{dests[0]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    assert _title(page) == f"{names[info['source']]} to {names[dests[0]]}", _title(page)
    page.locator(f'.pb-land[data-id="{dests[1]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    assert _title(page) == f"{names[info['source']]} to {names[dests[1]]}", _title(page)
    assert_clean(gweb)


def test_phone_390_move_names_fit(gweb):
    for _ in range(8):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game, viewport=(390, 844))
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        info = _all_mine(_state(gweb, game))
        if not info:
            page.close()
            continue
        page.reload()
        page.wait_for_function(
            "() => { const t = document.querySelector('.g-turn-title')?.textContent || ''; return t.includes('Attack?') || t.includes('No attack possible'); }",
            timeout=8000)
        page.get_by_role("button", name="No more attacks").click()
        page.locator(".g-turn-title", has_text="Move armies once").wait_for(timeout=5000)
        break
    else:
        raise AssertionError("no phone move board")
    _press(page, info["source"])
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert "can move to any other land that is bright now" in _sentence(page), _sentence(page)
    assert_clean(gweb)


def test_suggest_with_failing_odds_says_no_good_without_crash(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=9))

    def fail(route):
        if route.request.method == "POST" and route.request.url.rstrip("/").endswith("/api/odds"):
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "boom"}))
        else:
            route.continue_()
    page.route("**/api/odds", fail)
    page.reload()
    page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice", has_text="No good attack").wait_for(timeout=5000)
    assert_clean(gweb)
    page.unroute("**/api/odds", fail)


def test_odds_fallback_is_not_cached_after_recovery(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))

    def fail(route):
        if route.request.method == "POST" and route.request.url.rstrip("/").endswith("/api/odds"):
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "boom"}))
        else:
            route.continue_()
    page.route("**/api/odds", fail)
    page.reload()
    page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    _press(page, info["source"])
    _press(page, info["target"])
    page.locator(".g-odds", has_text="Chance to take it:").wait_for(timeout=5000)
    page.unroute("**/api/odds", fail)
    page.get_by_role("button", name="+", exact=True).click()
    page.wait_for_timeout(200)
    page.get_by_role("button", name="−", exact=True).click()
    page.wait_for_timeout(400)
    assert "On average" in page.locator(".g-odds").inner_text(), page.locator(".g-odds").inner_text()
    assert_clean(gweb)


def test_host_without_a_seat_has_no_long_wait_line_after_fake_time(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    page.locator(".g-turn-title", has_text="Watching").wait_for(timeout=8000)
    page.clock.install()
    page.reload()
    page.locator(".g-turn-title", has_text="Watching").wait_for(timeout=8000)
    page.clock.run_for(20000)
    assert page.locator(".g-long-wait").count() == 0
    assert_clean(gweb)


def _all_mine_with_bot_land(state):
    for s in range(len(state.owner)):
        if len(state.world.neighbours(s)) >= 2:
            bot_land = next(t for t in range(len(state.owner)) if t != s)
            state.owner[:] = [0] * len(state.owner)
            state.armies[:] = [1] * len(state.armies)
            state.owner[bot_land] = 1
            state.armies[s] = 6
            return {"source": s, "bot_land": bot_land}
    return None


def test_second_tab_moving_the_source_clears_the_first_tabs_move_pair(gweb):
    for _ in range(6):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game)
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        other = open_game(gweb, game)
        other._web = gweb
        if not to_attack(other):
            page.close()
            other.close()
            continue
        info = _all_mine_with_bot_land(_state(gweb, game))
        if not info:
            page.close()
            other.close()
            continue
        for p in (page, other):
            p.reload()
            p.wait_for_function(
                "() => { const t = document.querySelector('.g-turn-title')?.textContent || ''; return t.includes('Attack?') || t.includes('No attack possible') || t.includes('Move armies once'); }",
                timeout=8000)
            if p.get_by_role("button", name="No more attacks").count():
                p.get_by_role("button", name="No more attacks").click()
            p.locator(".g-turn-title", has_text="Move armies once").wait_for(timeout=5000)
        break
    else:
        raise AssertionError("no two-tab move board")
    names = _names(gweb, game)
    dest = next(t for t in range(len(names)) if t not in (info["source"], info["bot_land"]))
    _press(page, info["source"])
    _press(page, dest)
    assert _title(page) == f"{names[info['source']]} to {names[dest]}", _title(page)
    _press(other, info["source"])
    _press(other, dest)
    other.locator(".g-turn-title", has_text=f"{names[info['source']]} to {names[dest]}").wait_for(timeout=5000)
    other.get_by_role("button", name="Move armies", exact=True).click()
    page.wait_for_function("() => !document.querySelector('.g-turn-title')?.textContent.includes(' to ')",
                           timeout=8000)
    assert " to " not in _title(page), _title(page)
    assert page.locator(".g-main-btn").count() == 0 or page.locator(".g-main-btn").is_disabled()
    assert_clean(gweb)


def test_suggest_under_fog_does_not_crash(gweb):
    settings = quick_settings()
    settings["fog"] = True
    for _ in range(6):
        game = gweb.new_game(["person", "bot"], settings=settings)
        page = open_game(gweb, game)
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        view = view_of(gweb, game)
        known = next((t for t, entry in enumerate(view["territories"])
                      if entry["owner"] not in (None, 0) and entry.get("armies") is not None
                      and any(t in neighbours(view, src) for src in range(len(view["territories"]))
                              if view["territories"][src]["owner"] == 0 and free_of(view, src) >= 1)), None)
        if known is None:
            page.close()
            continue
        page.get_by_role("button", name="Suggest", exact=True).click()
        page.locator(".g-advice, .g-region").first.wait_for(timeout=5000)
        assert_clean(gweb)
        return
    raise AssertionError("no fog board with a known neighbour")
