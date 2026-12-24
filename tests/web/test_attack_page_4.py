"""Page attack round 4: what is new since a95c1c8 in src/pactbreaker/web/js/game.js.

Subjects: refreshReach / attackChoices / strongestBeside (chance on every
enemy land in reach before anything is chosen), Suggest when there is no
good attack, moveNames / reachableOwn (move step naming and taking the only
one, changing the target of a move), renderLongWait.

Faults are @pytest.mark.xfail(strict=True) tests plus entries in
docs/ATTACK-PAGE-3.md. Passing tests record behaviour that survived.
Every test @pytest.mark.timeout(40) and is built to stay under 12 s.
Boards are set exactly through gweb.httpd.games(), never left to luck.
"""
from __future__ import annotations

import json
import re

import pytest

from pactbreaker import pacts
from tests.web.test_game import gweb, open_game, open_host, assert_clean, quick_settings
from tests.web.test_map_choices import to_attack, view_of, neighbours, free_of

pytestmark = pytest.mark.timeout(40)


# ------------------------------------------------------------------ helpers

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
    """New game, drive to Attack, let setup(state) set an exact board.

    setup returns an info dict (mutating state) or None when this map's
    geometry does not fit; then the page is reloaded onto the exact board.
    """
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


def _two_weak_sources(state):
    """Two own sources, each next to a strong enemy land, nothing else close."""
    near = state.world.neighbours
    for s1 in range(len(state.owner)):
        for t1 in near(s1):
            for s2 in range(len(state.owner)):
                if s2 == s1:
                    continue
                for t2 in near(s2):
                    if t2 in (t1, s1) or t2 == s2 or t1 in near(s2) or t2 in near(s1):
                        continue
                    if t1 == s2 or t2 == s1:
                        continue
                    state.owner[:] = [0] * len(state.owner)
                    state.armies[:] = [1] * len(state.armies)
                    state.owner[t1] = state.owner[t2] = 1
                    state.armies[t1] = state.armies[t2] = 9
                    state.armies[s1], state.armies[s2] = 4, 5  # free 3 and 4: both far under 60%
                    return {"s1": s1, "t1": t1, "s2": s2, "t2": t2}
    return None


def _one_source(state, source_armies=12, target_armies=2):
    """One strong source, one weak enemy target, one other enemy land."""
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


def _trigger_reload_via_chat(page, text="still here"):
    page.locator("#c-msg-text").fill(text)
    page.get_by_role("button", name="Send message").click()
    page.wait_for_timeout(1500)


def _intercept_get(gweb, page, game, mutate):
    """Next GET /api/games/<id> answers are mutated by mutate(data)."""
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


# ------------------------------------------------------------------ Suggest

def test_suggest_with_no_good_attack_keeps_a_chosen_source(gweb):
    page, game, info = _try_board(gweb, _two_weak_sources)
    names = _names(gweb, game)
    _press(page, info["s1"])
    assert _title(page) == f"From {names[info['s1']]}", _title(page)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice", has_text="No good attack").wait_for(timeout=5000)
    assert _title(page) == f"From {names[info['s1']]}", _title(page)
    assert_clean(gweb)


def test_suggest_with_no_good_attack_keeps_a_chosen_pair(gweb):
    page, game, info = _try_board(gweb, _two_weak_sources)
    names = _names(gweb, game)
    _press(page, info["s1"])
    _press(page, info["t1"])
    chosen = _title(page)
    assert chosen == f"{names[info['s1']]} attacks {names[info['t1']]}", chosen
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice", has_text="No good attack").wait_for(timeout=5000)
    assert _title(page) == chosen, _title(page)
    assert_clean(gweb)


def test_suggest_with_a_good_attack_shows_the_pair(gweb):
    def setup(state):
        info = _one_source(state, source_armies=12, target_armies=1)
        return info
    page, game, info = _try_board(gweb, setup)
    page.get_by_role("button", name="Suggest", exact=True).click()
    names = _names(gweb, game)
    page.locator(".g-turn-title", has_text=f"{names[info['source']]} attacks {names[info['target']]}").wait_for(timeout=5000)
    assert_clean(gweb)


# ------------------------------------------------------------------ reach

def test_empty_land_in_reach_does_not_say_zero_armies_defend(gweb):
    def setup(state):
        info = _one_source(state, source_armies=12, target_armies=2)
        if not info:
            return None
        near = list(state.world.neighbours(info["source"]))
        empty = next((land for land in near if land not in (info["target"], info["other"])), None)
        if empty is None:
            return None
        state.owner[empty] = None
        state.armies[empty] = 0
        info["empty"] = empty
        return info
    page, game, info = _try_board(gweb, setup)
    # the empty land is in reach before anything is chosen, with a 100% badge
    _badge(page, info["empty"]).filter(has_text="100%").wait_for(timeout=6000)
    _press(page, info["empty"])
    names = _names(gweb, game)
    assert _title(page).endswith(f"attacks {names[info['empty']]}"), _title(page)
    assert "0 armies defend" not in _sentence(page), _sentence(page)
    page.locator(".g-odds", has_text="Empty land: taken without dice").wait_for(timeout=5000)
    assert_clean(gweb)


def test_reach_chance_uses_reserved_armies_of_a_shared_border_pact(gweb):
    def setup(state):
        info = _one_source(state, source_armies=12, target_armies=2)
        if not info:
            return None
        # 8 of the source's armies are reserved: only 12 - max(1, 8 + 1) = 3 are free
        pacts.sign(state, 0, 1,
                   {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 20,
                    "borders": [info["source"]], "stakes": {"0": 8, "1": 0}, "sweeteners": {}},
                   [{"territory": info["source"], "armies": 8}], [], lambda *a, **k: None)
        return info
    page, game, info = _try_board(gweb, setup)
    status, odds, _ = gweb.request("POST", "/api/odds", {"attackers": 3, "defenders": 2, "max_loss": 3})
    assert status == 200, odds
    expected = f"{round(odds['chance'] * 100)}%"
    _badge(page, info["target"]).filter(has_text=expected).wait_for(timeout=6000)
    assert_clean(gweb)


def test_secret_ceasefire_lands_show_pact_not_a_chance(gweb):
    def setup(state):
        info = _one_source(state, source_armies=12, target_armies=2)
        if not info:
            return None
        pacts.sign(state, 0, 1,
                   {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}},
                   [], [], lambda *a, **k: None)
        return info
    page, game, info = _try_board(gweb, setup)
    page.locator(".pb-badge.is-pact", has_text="pact").first.wait_for(timeout=6000)
    words = page.locator(".pb-badge.is-pact").all_text_contents()
    assert set(words) == {"pact"}, words
    assert page.locator('.pb-land.pb-pickable:not([data-owner="0"])').count() == 0
    assert_clean(gweb)


def test_empty_land_next_to_a_land_with_no_enemy_is_in_reach(gweb):
    def setup(state):
        for s in range(len(state.owner)):
            for e in state.world.neighbours(s):
                state.owner[:] = [0] * len(state.owner)
                state.armies[:] = [1] * len(state.armies)
                state.owner[e] = None
                state.armies[e] = 0
                state.armies[s] = 5
                return {"source": s, "empty": e}
        return None
    # _try_board waits for the "Attack?" title; with no enemy land the title is
    # "No attack possible", so drive this board by hand instead
    for _ in range(8):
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
        page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        break
    else:
        raise AssertionError("no empty-only board")
    _badge(page, info["empty"]).filter(has_text="100%").wait_for(timeout=6000)
    _press(page, info["empty"])
    names = _names(gweb, game)
    assert _title(page).endswith(f"attacks {names[info['empty']]}"), _title(page)
    page.get_by_role("button", name="Attack", exact=True).click()  # and the server agrees
    for _ in range(40):
        if view_of(gweb, game)["territories"][info["empty"]]["owner"] == 0:
            break
        page.wait_for_timeout(100)
    assert view_of(gweb, game)["territories"][info["empty"]]["owner"] == 0
    assert_clean(gweb)


def test_reach_badge_appears_after_a_slow_odds_answer(gweb):
    page, game, info = _try_board(gweb, _one_source)
    page.unroute_all()

    def slow(route):
        if route.request.method == "POST" and route.request.url.rstrip("/").endswith("/api/odds"):
            page.wait_for_timeout(900)
            route.continue_()
        else:
            route.continue_()
    page.route("**/api/odds", slow)
    page.reload()
    page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    _badge(page, info["target"]).filter(has_text="%").wait_for(timeout=6000)
    assert_clean(gweb)


def test_reach_with_failing_odds_does_not_crash_and_pair_falls_back(gweb):
    page, game, info = _try_board(gweb, _one_source)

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
    page.locator(".g-turn", has_text="Chance to take it:").wait_for(timeout=5000)
    assert page.get_by_role("button", name="Attack", exact=True).is_enabled()
    assert_clean(gweb)
    page.unroute("**/api/odds", fail)


# ------------------------------------------------------------------ move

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


def _only_one_way(state):
    near = state.world.neighbours
    for s in range(len(state.owner)):
        if len(near(s)) >= 2:
            dest = near(s)[0]
            state.owner[:] = [1] * len(state.owner)
            state.armies[:] = [1] * len(state.armies)
            state.owner[s] = state.owner[dest] = 0
            state.armies[s] = 6
            return {"source": s, "dest": dest}
    return None


def test_move_takes_the_only_way_on_its_own(gweb):
    page, game, info = _move_board(gweb, _only_one_way)
    names = _names(gweb, game)
    _press(page, info["source"])
    assert _title(page) == f"{names[info['source']]} to {names[info['dest']]}", _title(page)
    assert page.get_by_role("button", name="Move armies", exact=True).is_enabled()
    assert_clean(gweb)


def test_move_target_can_be_changed(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dests = [t for t in range(len(names)) if t != info["source"]][:2]
    _press(page, info["source"])
    _press(page, dests[0])
    assert _title(page) == f"{names[info['source']]} to {names[dests[0]]}", _title(page)
    _press(page, dests[1])
    assert _title(page) == f"{names[info['source']]} to {names[dests[1]]}", _title(page)
    assert page.get_by_role("button", name="Move armies", exact=True).is_enabled()
    assert_clean(gweb)


def test_move_names_many_ways_without_listing_them_all(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    _press(page, info["source"])
    sentence = _sentence(page)
    assert "can move to any other land that is bright now" in sentence, sentence
    assert _title(page) == f"From {_names(gweb, game)[info['source']]}"
    assert_clean(gweb)


def test_move_pair_is_cleared_when_destination_owner_changes(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dest = next(t for t in range(len(names)) if t != info["source"])
    _press(page, info["source"])
    _press(page, dest)
    assert _title(page) == f"{names[info['source']]} to {names[dest]}", _title(page)
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][dest].__setitem__("owner", 1))
    _trigger_reload_via_chat(page)
    assert page.locator(".g-main-btn").is_disabled(), _title(page)
    assert _title(page) != f"{names[info['source']]} to {names[dest]}", _title(page)
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_move_pair_is_clamped_when_source_armies_are_reserved(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dest = next(t for t in range(len(names)) if t != info["source"])
    _press(page, info["source"])
    _press(page, dest)
    assert f"Move 5 armies" in _sentence(page), _sentence(page)
    def mutate(data):
        data["territories"][info["source"]]["reserved"] = 4  # 6 - max(1, 4 + 1) = 1 free
    handle = _intercept_get(gweb, page, game, mutate)
    _trigger_reload_via_chat(page)
    assert "Move 5 armies" not in _sentence(page), _sentence(page)
    assert page.locator(".g-main-btn").is_disabled() or "Move 1 army" in _sentence(page), _sentence(page)
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_attack_pair_is_cleared_when_source_armies_are_reserved(gweb):
    def setup(state):
        return _one_source(state, source_armies=6, target_armies=2)
    page, game, info = _try_board(gweb, setup)
    _press(page, info["source"])
    _press(page, info["target"])
    assert " attacks " in _title(page), _title(page)
    def mutate(data):
        data["territories"][info["source"]]["reserved"] = 5  # 6 - max(1, 5 + 1) = 0 free
    handle = _intercept_get(gweb, page, game, mutate)
    _trigger_reload_via_chat(page)
    assert page.locator(".g-main-btn").is_disabled(), _title(page)
    assert " attacks " not in _title(page), _title(page)
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


# ------------------------------------------------------------------ fog / tabs / host / themes / keyboard / phone

def test_reach_under_fog_only_known_neighbours_show_a_chance(gweb):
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
        terrs = view["territories"]
        known = None
        reached = set()
        for src in range(len(terrs)):
            if terrs[src]["owner"] == 0 and free_of(view, src) >= 1:
                for nxt in neighbours(view, src):
                    if terrs[nxt]["owner"] not in (None, 0):
                        reached.add(nxt)
                        if terrs[nxt].get("armies") is not None and known is None:
                            known = nxt
        # a far enemy land: armies hidden, and not next to any of my sources
        unknown = next((t for t, entry in enumerate(terrs)
                        if entry["owner"] not in (None, 0) and entry.get("armies") is None and t not in reached), None)
        if known is None or unknown is None:
            page.close()
            continue
        _badge(page, known).filter(has_text="%").wait_for(timeout=6000)
        assert _badge(page, unknown).filter(has_text="%").count() == 0, "a hidden army count got a chance"
        assert_clean(gweb)
        return
    raise AssertionError("no fog board with both a known and a hidden neighbour")


def test_second_tab_attacking_the_empty_land_clears_the_first_tab_pair(gweb):
    def setup(state):
        info = _one_source(state, source_armies=5, target_armies=2)
        if not info:
            return None
        empty = next((land for land in state.world.neighbours(info["source"])
                      if land not in (info["target"], info["other"])), None)
        if empty is None:
            return None
        state.owner[empty] = None
        state.armies[empty] = 0
        info["empty"] = empty
        return info
    page, game, info = _try_board(gweb, setup)
    other = open_game(gweb, game)
    other._web = gweb
    for p in (page, other):
        _press(p, info["source"])
        _press(p, info["empty"])
        assert " attacks " in _title(p), _title(p)
    other.get_by_role("button", name="Attack", exact=True).click()
    page.wait_for_function("() => !document.querySelector('.g-turn-title')?.textContent.includes(' attacks ')",
                           timeout=8000)
    assert page.locator(".g-main-btn").is_disabled()
    assert_clean(gweb)


def test_host_without_a_seat_sees_no_turn_panel(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    page.locator(".g-turn-title", has_text="Watching").wait_for(timeout=8000)
    assert page.get_by_role("button", name="Attack", exact=True).count() == 0
    assert page.locator(".g-long-wait").count() == 0
    assert_clean(gweb)


@pytest.mark.parametrize("theme", ["grid", "space", "medieval", "plain", "light"])
def test_reach_badge_in_every_theme(gweb, theme):
    page, game, info = _try_board(gweb, _one_source)
    page.get_by_role("button", name="Options", exact=True).click()
    page.get_by_label("Look").select_option(theme)
    page.wait_for_timeout(250)
    page.keyboard.press("Escape")
    _badge(page, info["target"]).filter(has_text="%").wait_for(timeout=6000)
    assert_clean(gweb)


def test_keyboard_only_can_attack_from_reach(gweb):
    page, game, info = _try_board(gweb, _one_source)
    page.locator(f'.pb-land[data-id="{info["target"]}"]').focus()
    page.keyboard.press("Enter")
    names = _names(gweb, game)
    page.locator(".g-turn-title", has_text=f"attacks {names[info['target']]}").wait_for(timeout=4000)
    assert_clean(gweb)


def test_phone_390_reach_and_attack_panel_fit(gweb):
    for _ in range(8):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game, viewport=(390, 844))
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        info = _one_source(_state(gweb, game))
        if not info:
            page.close()
            continue
        page.reload()
        page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        break
    else:
        raise AssertionError("no phone board")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    _badge(page, info["target"]).filter(has_text="%").wait_for(timeout=6000)
    assert page.get_by_role("button", name="Suggest", exact=True).is_visible()
    assert "percentage is your chance" in page.locator(".g-turn").inner_text()
    assert_clean(gweb)


def test_long_wait_resets_when_an_event_arrives(gweb):
    import time as _time
    game = gweb.new_game(["person", "person"], settings=quick_settings())
    # drive both people through placement until seat 1 is in the attack phase
    deadline = _time.monotonic() + 10.0
    while _time.monotonic() < deadline:
        view = view_of(gweb, game, seat=1)
        if view["turn"]["seat"] == 1 and view["phase"] == "attack":
            break
        active = view["turn"]["seat"]
        aview = view_of(gweb, game, seat=active)
        if aview["phase"] in ("placement", "reinforce") and "place" in aview["you"]["allowed"]:
            land = next(i for i, entry in enumerate(aview["territories"]) if entry["owner"] == active)
            gweb.request("POST", f"/api/games/{game['id']}/act",
                         {"number": aview["number"], "action": {"type": "place", "placements": [
                             {"territory": land, "armies": aview["you"]["facts"]["armies_due"]}]}},
                         token=game["seat_tokens"][str(active)])
        elif aview["phase"] in ("attack", "move") and active != 1 and "end_turn" in aview["you"]["allowed"]:
            gweb.request("POST", f"/api/games/{game['id']}/act",
                         {"number": aview["number"], "action": {"type": "end_turn"}},
                         token=game["seat_tokens"][str(active)])
        _time.sleep(0.15)
    else:
        raise AssertionError("never reached seat 1's attack phase")
    page = open_game(gweb, game)
    page._web = gweb
    page.clock.install()
    page.reload()
    page.locator(".g-turn-title", has_text="Not your turn").wait_for(timeout=8000)
    line = page.locator(".g-long-wait")
    assert line.count() == 1 and not line.is_visible()
    page.clock.run_for(32000)
    line.filter(has_text="has been deciding for 30 seconds. You have nothing to press").wait_for(timeout=4000)
    # seat 1 attacks an empty land (an event, still seat 1's turn): the count begins anew
    state = _state(gweb, game)
    source, empty = next((t, near) for t, owner in enumerate(state.owner) if owner == 1
                         for near in state.world.neighbours(t) if state.owner[near] != 1)
    state.owner[empty] = None
    state.armies[empty] = 0
    state.armies[source] = 5
    page.reload()
    page.locator(".g-turn-title", has_text="Not your turn").wait_for(timeout=8000)
    view = view_of(gweb, game, seat=1)
    status, answer, _ = gweb.request(
        "POST", f"/api/games/{game['id']}/act",
        {"number": view["number"], "action": {"type": "attack", "from": source, "to": empty,
         "stop_when_armies_left": 1}},
        token=game["seat_tokens"]["1"])
    assert status == 200, answer
    for _ in range(40):  # advance fake timers (drain/reload) and let fetches land in real time
        page.clock.run_for(1000)
        page.wait_for_timeout(150)
        if not page.locator(".g-long-wait:visible").count():
            break
    assert not page.locator(".g-long-wait:visible").count()
    page.clock.run_for(20000)
    text = page.locator(".g-long-wait:visible").inner_text()
    seconds = int(re.search(r"has been deciding for (\d+) seconds", text).group(1))
    assert 15 <= seconds < 30, text  # counted from the attack, not from the first wait
    assert_clean(gweb)


def test_new_subject_functions_exist_with_their_names():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / "src" / "pactbreaker" / "web" / "js" / "game.js").read_text()
    for name in ("refreshReach", "attackChoices", "strongestBeside", "moveNames",
                 "reachableOwn", "renderLongWait", "oneOf", "targetNames"):
        assert f"function {name}(" in text, name

