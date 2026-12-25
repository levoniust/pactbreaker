"""Page attack 5 (file 8): re-breaking the fixes of docs/ATTACK-PAGE-5.md.

Subjects: src/pactbreaker/web/js/game.js (refreshReach, attackChoices,
strongestBeside, Suggest, moveNames/reachableOwn, changing a target,
renderLongWait) and advice.js, as changed since b517f23. Boards are set
exactly through gweb.httpd.games(), then the page is reloaded. Proven
mistakes are @pytest.mark.xfail(strict=True); everything else is a guard.
"""
from __future__ import annotations

import json

import pytest

from pactbreaker import pacts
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


def _try_board(gweb, setup, settings=None, retries=6):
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


def _move_board(gweb, setup, retries=6):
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
    page.wait_for_timeout(1200)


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


# ------------------------------------------------------------------ probes

def test_move_source_cleared_when_no_destination_remains(gweb):
    # source -> middle -> dest, every other land an enemy: only way out is via middle
    def setup(state):
        near = state.world.neighbours
        for a in range(len(state.owner)):
            for mid in near(a):
                for dest in near(mid):
                    if dest == a or dest in near(a):
                        continue
                    state.owner[:] = [1] * len(state.owner)
                    state.armies[:] = [1] * len(state.armies)
                    state.owner[a] = state.owner[mid] = state.owner[dest] = 0
                    state.armies[a] = 6
                    return {"source": a, "middle": mid, "dest": dest}
        return None
    page, game, info = _move_board(gweb, setup)
    names = _names(gweb, game)
    _press(page, info["source"])
    _press(page, info["dest"])
    assert _title(page) == f"{names[info['source']]} to {names[info['dest']]}", _title(page)
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][info["middle"]].__setitem__("owner", 1))
    _trigger_reload_via_chat(page)
    assert _title(page) == "Move armies once, or end your turn", _title(page)
    assert "can move to ." not in _sentence(page), _sentence(page)
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_move_amount_kept_after_reload_clears_the_destination(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dests = [t for t in range(len(names)) if t != info["source"]][:2]
    _press(page, info["source"])
    _press(page, dests[0])
    for _ in range(2):
        page.get_by_role("button", name="−", exact=True).click()
        page.wait_for_timeout(120)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][dests[0]].__setitem__("owner", 1))
    _trigger_reload_via_chat(page)
    assert _title(page) == f"From {names[info['source']]}", _title(page)
    page.unroute("**/api/games/**", handle)
    _press(page, dests[1])
    assert _title(page).endswith(names[dests[1]]), _title(page)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    assert_clean(gweb)


def test_suggest_repicking_same_pair_keeps_stop_when(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))
    _press(page, info["source"])
    _press(page, info["target"])
    for _ in range(3):
        page.get_by_role("button", name="+", exact=True).click()
        page.wait_for_timeout(120)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text()
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-turn-title", has_text="attacks").wait_for(timeout=5000)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text(), page.locator(".g-turn").inner_text()
    assert_clean(gweb)


# ------------------------------------------------------------------ guards

def _percent(chance):
    rounded = round(chance * 100)
    if rounded == 100 and chance < 1:
        return ">99%"
    if rounded == 0 and chance > 0:
        return "<1%"
    return f"{rounded}%"


def test_stop_when_clamped_to_one_when_source_falls_to_two_armies(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))
    _press(page, info["source"])
    _press(page, info["target"])
    for _ in range(5):
        page.get_by_role("button", name="+", exact=True).click()
        page.wait_for_timeout(120)
    assert "Stop when 6 armies are left" in page.locator(".g-turn").inner_text()
    handle = _intercept_get(gweb, page, game,
                            lambda data: data["territories"][info["source"]].__setitem__("armies", 2))
    _trigger_reload_via_chat(page)
    assert "Stop when 1 army is left" in page.locator(".g-turn").inner_text(), page.locator(".g-turn").inner_text()
    page.locator(".g-odds", has_text="Chance to take it:").wait_for(timeout=5000)
    assert "Chance to take it: 0%" not in page.locator(".g-odds").inner_text()
    assert page.get_by_role("button", name="Attack", exact=True).is_enabled()
    page.unroute("**/api/games/**", handle)
    assert_clean(gweb)


def test_suggest_picks_empty_land_with_one_free_over_a_weak_enemy(gweb):
    def setup(state):
        near = state.world.neighbours
        for a in range(len(state.owner)):
            for e in near(a):
                for b in range(len(state.owner)):
                    if b == a:
                        continue
                    for t in near(b):
                        if t in (a, e) or t == b:
                            continue
                        state.owner[:] = [0] * len(state.owner)
                        state.armies[:] = [1] * len(state.armies)
                        state.owner[e] = None
                        state.armies[e] = 0
                        state.armies[a] = 2  # one free army
                        state.armies[b] = 4  # three free, against nine: far under 60%
                        state.owner[t] = 1
                        state.armies[t] = 9
                        return {"source": a, "empty": e}
        return None
    page, game, info = _try_board(gweb, setup)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-turn-title", has_text=f"{_names(gweb, game)[info['source']]} attacks "
                         f"{_names(gweb, game)[info['empty']]}").wait_for(timeout=5000)
    assert_clean(gweb)


def test_suggest_picks_empty_land_from_reserved_source_with_one_free(gweb):
    def setup(state):
        for s in range(len(state.owner)):
            for e in state.world.neighbours(s):
                enemy = next((n for n in state.world.neighbours(s) if n != e), None)
                if enemy is None:
                    continue
                state.owner[:] = [0] * len(state.owner)
                state.armies[:] = [1] * len(state.armies)
                state.owner[e] = None
                state.armies[e] = 0
                state.owner[enemy] = 1  # a border for the shared-border pact; 1 army: under 60%
                state.armies[s] = 5
                # 3 reserved: 5 - max(1, 3 + 1) = 1 free army
                pacts.sign(state, 0, 1,
                           {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 20,
                            "borders": [s], "stakes": {"0": 3, "1": 0}, "sweeteners": {}},
                           [{"territory": s, "armies": 3}], [], lambda *a, **k: None)
                return {"source": s, "empty": e}
        return None
    page, game, info = _try_board(gweb, setup)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-turn-title", has_text=f"{_names(gweb, game)[info['source']]} attacks "
                         f"{_names(gweb, game)[info['empty']]}").wait_for(timeout=5000)
    assert_clean(gweb)


def test_reach_badge_uses_the_strongest_source_beside_it(gweb):
    def setup(state):
        near = state.world.neighbours
        for t in range(len(state.owner)):
            weak = next((s for s in near(t) if s != t), None)
            strong = next((s for s in near(t) if s != weak), None)
            if weak is None or strong is None:
                continue
            state.owner[:] = [0] * len(state.owner)
            state.armies[:] = [1] * len(state.armies)
            state.owner[t] = 1
            state.armies[t] = 2
            state.armies[weak] = 4   # free 3
            state.armies[strong] = 10  # free 9, the one the badge must use
            return {"target": t}
        return None
    page, game, info = _try_board(gweb, setup)
    status, odds, _ = gweb.request("POST", "/api/odds", {"attackers": 9, "defenders": 2, "max_loss": 9})
    assert status == 200, odds
    _badge(page, info["target"]).filter(has_text=_percent(odds["chance"])).wait_for(timeout=6000)
    assert_clean(gweb)


def test_fully_reserved_source_is_not_in_reach(gweb):
    def setup(state):
        info = _one_source(state, source_armies=3, target_armies=2)
        if not info:
            return None
        # 2 reserved: 3 - max(1, 2 + 1) = 0 free
        pacts.sign(state, 0, 1,
                   {"kind": "shared_border", "rounds": 3, "secret": False, "max_armies": 20,
                    "borders": [info["source"]], "stakes": {"0": 2, "1": 0}, "sweeteners": {}},
                   [{"territory": info["source"], "armies": 2}], [], lambda *a, **k: None)
        return info
    # no free source at all: the title is "No attack possible", not "Attack?"
    for _ in range(6):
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
        page.locator(".g-turn-title", has_text="No attack possible").wait_for(timeout=8000)
        break
    else:
        raise AssertionError("no fully-reserved board")
    page.wait_for_timeout(600)
    assert page.locator(f'.pb-land.pb-pickable[data-id="{info["target"]}"]').count() == 0
    visible = page.evaluate(
        "() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none')"
        ".map(el => [el.getAttribute('data-land'), el.textContent])")
    assert not [text for _, text in visible if "%" in text], visible  # a land the bot took before may say "lost"
    assert_clean(gweb)


def test_fog_reach_shows_chance_for_known_neighbour_only(gweb):
    settings = quick_settings()
    settings["fog"] = True

    def setup(state):
        near = state.world.neighbours
        for s in range(len(state.owner)):
            for t in near(s):
                far = next((land for land in range(len(state.owner))
                            if land != s and land not in near(s) and land != t), None)
                if far is None:
                    continue
                state.owner[:] = [1] * len(state.owner)
                state.armies[:] = [9] * len(state.armies)
                state.owner[s] = 0
                state.armies[s] = 12
                state.armies[t] = 2
                return {"source": s, "known": t, "far": far}
        return None
    page, game, info = _try_board(gweb, setup, settings=settings)
    _badge(page, info["known"]).filter(has_text="%").wait_for(timeout=6000)
    page.wait_for_timeout(600)  # let the reach pass settle before judging the hidden land
    visible = page.evaluate(
        "() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none' && el.textContent.includes('%'))"  # it may say "lost" from before
        ".map(el => el.getAttribute('data-land'))")
    assert str(info["far"]) not in visible, visible
    assert_clean(gweb)


def test_secret_pact_between_other_seats_shows_no_pact_badge(gweb):
    settings = quick_settings()
    settings["players"] = 3
    for _ in range(6):
        game = gweb.new_game(["person", "bot", "bot"], settings=settings)
        page = open_game(gweb, game)
        page._web = gweb
        if not to_attack(page):
            page.close()
            continue
        pacts.sign(_state(gweb, game), 1, 2,
                   {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}},
                   [], [], lambda *a, **k: None)
        page.reload()
        page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        break
    else:
        raise AssertionError("no three-player board")
    page.wait_for_timeout(600)
    assert page.locator(".pb-badge.is-pact").count() == 0
    visible = page.evaluate(
        "() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none' && el.textContent.includes('%'))")
    assert visible, "expected a chance badge for some enemy land"
    assert_clean(gweb)


def test_keyboard_attack_target_change_keeps_stop_when(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state, source_armies=12, target_armies=2))
    page.locator(f'.pb-land[data-id="{info["source"]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    page.locator(f'.pb-land[data-id="{info["target"]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    for _ in range(3):
        page.get_by_role("button", name="+", exact=True).click()
        page.wait_for_timeout(120)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text()
    page.locator(f'.pb-land[data-id="{info["other"]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    assert _title(page).endswith(f"attacks {_names(gweb, game)[info['other']]}"), _title(page)
    assert "Stop when 4 armies are left" in page.locator(".g-turn").inner_text()
    assert_clean(gweb)


def test_keyboard_move_target_change_keeps_the_amount(gweb):
    page, game, info = _move_board(gweb, _all_mine)
    names = _names(gweb, game)
    dests = [t for t in range(len(names)) if t != info["source"]][:2]
    page.locator(f'.pb-land[data-id="{info["source"]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    page.locator(f'.pb-land[data-id="{dests[0]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    for _ in range(2):
        page.get_by_role("button", name="−", exact=True).click()
        page.wait_for_timeout(120)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    page.locator(f'.pb-land[data-id="{dests[1]}"]').focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(250)
    assert _title(page) == f"{names[info['source']]} to {names[dests[1]]}", _title(page)
    assert "Move 3 armies" in _sentence(page), _sentence(page)
    assert_clean(gweb)


def test_second_tab_attacking_empty_clears_first_tabs_attack_pair(gweb):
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
    for _ in range(6):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game)
        page._web = gweb
        other = open_game(gweb, game)
        other._web = gweb
        if not to_attack(page) or not to_attack(other):
            page.close()
            other.close()
            continue
        info = setup(_state(gweb, game))
        if not info:
            page.close()
            other.close()
            continue
        for p in (page, other):
            p.reload()
            p.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        break
    else:
        raise AssertionError("no two-tab empty board")
    _press(page, info["source"])
    _press(page, info["empty"])
    assert " attacks " in _title(page), _title(page)
    _press(other, info["source"])
    _press(other, info["empty"])
    other.get_by_role("button", name="Attack", exact=True).click()
    page.wait_for_function("() => !document.querySelector('.g-turn-title')?.textContent.includes(' attacks ')",
                           timeout=8000)
    assert page.locator(".g-main-btn").count() == 0 or page.locator(".g-main-btn").is_disabled()
    assert_clean(gweb)


def test_watcher_has_no_long_wait_line_after_fake_time(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    status, data, _ = gweb.request("POST", f"/api/games/{game['id']}/watch", body={}, token=game["host_token"])
    assert status == 200, data
    page = gweb.new_page((1280, 800), path=None)
    page.goto(gweb.base_url + f"#/watch/{game['id']}/{data['watch_token']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.clock.install()
    page.reload()
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.clock.run_for(20000)
    assert page.locator(".g-long-wait").count() == 0
    assert page.locator(".g-turn").is_hidden()
    assert_clean(gweb)


def test_picking_a_source_while_reach_odds_are_in_flight_keeps_the_pick(gweb):
    page, game, info = _try_board(gweb, lambda state: _one_source(state))

    def slow(route):
        if route.request.method == "POST" and route.request.url.rstrip("/").endswith("/api/odds"):
            page.wait_for_timeout(900)
            route.continue_()
        else:
            route.continue_()
    page.route("**/api/odds", slow)
    page.reload()
    page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    _press(page, info["source"])
    assert _title(page) == f"From {_names(gweb, game)[info['source']]}", _title(page)
    _badge(page, info["target"]).filter(has_text="%").wait_for(timeout=6000)
    assert _title(page) == f"From {_names(gweb, game)[info['source']]}", _title(page)
    assert_clean(gweb)
    page.unroute("**/api/odds", slow)


def test_move_names_lists_exactly_four_reachable_lands(gweb):
    def setup(state):
        near = state.world.neighbours
        # a chain of five own lands: source reaches exactly the other four
        for a in range(len(state.owner)):
            for b in near(a):
                for c in near(b):
                    if c == a:
                        continue
                    for d in near(c):
                        if d in (a, b):
                            continue
                        for e in near(d):
                            if e in (a, b, c):
                                continue
                            chain = [a, b, c, d, e]
                            state.owner[:] = [1] * len(state.owner)
                            state.armies[:] = [1] * len(state.armies)
                            for land in chain:
                                state.owner[land] = 0
                            state.armies[a] = 6
                            return {"source": a, "chain": chain[1:]}
        return None
    page, game, info = _move_board(gweb, setup)
    names = _names(gweb, game)
    _press(page, info["source"])
    sentence = _sentence(page)
    assert "any other land that is bright now" not in sentence, sentence
    for land in info["chain"]:
        assert names[land] in sentence, sentence
    assert_clean(gweb)
