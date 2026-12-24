"""The battle view: big dice under the map, the result only after the last roll, and a map that stands still."""
from __future__ import annotations

import re

import pytest

from tests.web.test_game import gweb, open_game, assert_clean, quick_settings  # noqa: F401
from tests.web.test_map_choices import to_attack, view_of

WATCH = """() => {
  window.seen = [];
  const look = () => {
    const fight = document.querySelector('.b-fight');
    if (fight) window.seen.push({
      dice: fight.querySelectorAll('.b-die').length,
      owner: document.querySelector(`.pb-land[data-id="${window.target}"]`)?.getAttribute('aria-label'),
      line: fight.querySelector('.b-line:not(.b-line--running)')?.textContent ?? '', // the result, not the hint
      counts: [...fight.querySelectorAll('.b-count')].map((node) => node.textContent),
    });
    window.watching = requestAnimationFrame(look);
  };
  look();
}"""


def set_dice(page, how):
    """The helper that opens a game switches the dice off; here they are the point."""
    page.evaluate("""(how) => { const pick = [...document.querySelectorAll('select')].find((s) => s.getAttribute('aria-label') === 'Dice display');
      pick.value = how; pick.dispatchEvent(new Event('change')); }""", how)


def ready_to_attack(gweb, viewport=None):
    """A page with the best attack chosen: many armies against few."""
    for _ in range(12):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game)
        if viewport:
            page.set_viewport_size(viewport)
        page._web = gweb
        set_dice(page, "show")
        if to_attack(page):
            view = view_of(gweb, game)
            lands = view["territories"]
            pairs = [(lands[a]["armies"] - lands[b]["armies"], a, b) for edge in view["world"]["edges"]
                     for a, b in (edge, edge[::-1])
                     if lands[a]["owner"] == 0 and lands[b]["owner"] == 1 and lands[a]["armies"] > 3 and lands[b]["armies"] > 0]
            if pairs:
                _, source, target = max(pairs)
                for land in (source, target):
                    page.locator(f'.pb-land[data-id="{land}"]').focus()
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(150)
                button = page.get_by_role("button", name="Attack", exact=True)
                if button.count() and button.is_enabled():
                    page.evaluate("target => { window.target = target; }", target)
                    return page, game, source, target
        page.close()
    raise AssertionError("no game with an attack to try")


def test_the_result_comes_after_the_dice(gweb):
    page, game, _, target = ready_to_attack(gweb)
    before = page.locator(f'.pb-land[data-id="{target}"]').get_attribute("aria-label")
    page.evaluate(WATCH)
    page.get_by_role("button", name="Attack", exact=True).click()
    page.locator(".b-fight").wait_for(timeout=4000)
    page.locator(".b-fight").wait_for(state="detached", timeout=12000)
    seen = page.evaluate("() => { cancelAnimationFrame(window.watching); return window.seen; }")
    assert seen[0]["owner"] == before and not seen[0]["line"]
    assert max(look["dice"] for look in seen) >= 2
    assert "holds." in seen[-1]["line"] or "You took" in seen[-1]["line"]
    # as long as there is no result, the land on the map is still the enemy's, with what is left of the armies
    owner = [land["owner"] for land in view_of(gweb, game)["territories"]][target]
    if owner == 0:
        assert all("Person 1" not in (look["owner"] or "") for look in seen if not look["line"] and look["counts"][1] != "0")
    # the same sentence stays in the panel, and the panel can be used again
    assert seen[-1]["line"] in page.locator(".g-turn").inner_text()
    assert page.get_by_role("button", name="End turn").is_enabled()
    assert_clean(gweb)


def test_skip_ends_the_show_at_once_and_loses_nothing(gweb):
    page, game, source, target = ready_to_attack(gweb)
    page.get_by_role("button", name="Attack", exact=True).click()
    page.get_by_role("button", name="Skip").click(timeout=4000)
    page.locator(".b-fight").wait_for(state="detached", timeout=1500)
    page.wait_for_timeout(300)
    lands = view_of(gweb, game)["territories"]
    for land in (source, target):
        shown = page.locator(f'.pb-land[data-id="{land}"]').get_attribute("data-armies")
        assert shown == str(lands[land]["armies"])
    assert_clean(gweb)


def test_without_dice_there_is_no_show(gweb):
    page, *_ = ready_to_attack(gweb)
    set_dice(page, "off")
    page.evaluate(WATCH)
    page.get_by_role("button", name="Attack", exact=True).click()
    page.wait_for_timeout(900)
    assert page.evaluate("window.seen.length") == 0
    assert_clean(gweb)


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 800}, {"width": 1024, "height": 700}])
def test_the_map_stands_still(gweb, viewport):
    page, *_ = ready_to_attack(gweb, viewport)
    boxes = {str(page.locator(".g-map").bounding_box())}
    page.get_by_role("button", name="Attack", exact=True).click()
    page.locator(".b-fight").wait_for(timeout=4000)
    for _ in range(12):
        page.wait_for_timeout(250)
        boxes.add(str(page.locator(".g-map").bounding_box()))
    assert len(boxes) == 1, boxes
    assert_clean(gweb)


def test_an_attack_against_me_is_shown_too(gweb):
    for _ in range(8):
        page = open_game(gweb, gweb.new_game(["person", "greedy", "greedy"], settings=quick_settings()), pace="fast")
        page._web = gweb
        set_dice(page, "show")
        page.evaluate(WATCH)
        if to_attack(page):
            page.get_by_role("button", name="End turn").click()
            page.wait_for_timeout(5000)
        seen = [look["line"] for look in page.evaluate("window.seen")]
        lines = {line for line in seen if line}
        if lines:
            assert all("from you." in line or "holds against" in line for line in lines), lines
            page.locator(".b-fight").wait_for(state="detached", timeout=15000)
            assert_clean(gweb)
            return
        page.close()
    raise AssertionError("nobody attacked in eight games")


@pytest.mark.timeout(60)
def test_turns_of_fast_bots_are_told_and_can_be_skipped(gweb):
    for _ in range(3):  # three greedy bots can knock a person out before the first attack
        page = open_game(gweb, gweb.new_game(["person", "greedy", "greedy", "greedy"], settings=quick_settings()))
        page._web = gweb
        if to_attack(page):
            break
        text = page.locator(".g-turn").inner_text()
        page.close()
    else:
        raise AssertionError(f"never came to an attack: {text}")
    page.evaluate("""() => { const pick = [...document.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'instant'));
      pick.value = 'slow'; pick.dispatchEvent(new Event('change')); }""")
    page.get_by_role("button", name="End turn").click()
    page.locator(".g-turn-title", has_text="turn").wait_for(timeout=4000)  # not mine again at once: the others are shown
    page.get_by_role("button", name="Skip ahead to now").click(timeout=8000)
    try:  # mine again, unless the three have knocked me out
        page.locator(".g-turn-title", has_text=re.compile("New armies|You were knocked out|Game over")).wait_for(timeout=8000)
    except Exception:
        raise AssertionError(f"after the skip the page shows: {page.locator('.g-turn').inner_text()}") from None
    assert_clean(gweb)


def test_the_end_tells_how_i_did(gweb):
    page = open_game(gweb, gweb.new_game(["person", "greedy"], settings={**quick_settings(), "win_mode": "round_limit", "round_limit": 1}))
    page._web = gweb
    assert to_attack(page)
    page.get_by_role("button", name="End turn").click()
    page.locator(".g-verdict").wait_for(timeout=10000)
    text = page.locator(".g-turn").inner_text()
    assert "You win!" in text or "You came second of 2." in text, text
    assert "You took 0 lands and lost" in text
    assert page.get_by_role("link", name="Play again").is_visible()
    assert "You can write when" not in page.locator(".c-status").all_inner_texts().__str__()
    assert_clean(gweb)


def test_people_choose_how_many_move_in_and_attack_with_a_second_click(gweb):
    """The AIs could always do that."""
    for few in (True, False):
        for _ in range(6):  # until an attack succeeds
            page, game, source, target = ready_to_attack(gweb)
            set_dice(page, "off")
            page.get_by_label("After a win").select_option("few" if few else "all")
            page.wait_for_timeout(450)
            page.locator(f'.pb-land[data-id="{target}"]').focus()
            page.keyboard.press("Enter")  # the chosen target again
            page.wait_for_timeout(700)
            lands = view_of(gweb, game)["territories"]
            page.close()
            if lands[target]["owner"] == 0 and lands[source]["armies"] + lands[target]["armies"] > 4:
                break
        else:
            raise AssertionError("no attack succeeded")
        if few:
            assert lands[target]["armies"] <= 3 and lands[source]["armies"] > 1
        else:
            assert lands[source]["armies"] == 1
    assert_clean(gweb)


def test_the_view_by_itself(gweb):
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    out = page.evaluate("""async () => {
      const { openBattle, rollMs } = await import('/js/battle.js');
      const host = document.createElement('div'); document.body.append(host);
      const side = (land, seat, armies) => ({ land, name: '<b>x</b>', mark: '', seat, armies });
      const fight = openBattle(host, { attacker: side('A', 0, 5), defender: side('B', 1, null) });
      await fight.roll({ attack: [2, 6, 3], defend: [6, 2], attack_loss: 1, defend_loss: 1 }, 10);
      const marks = [...host.querySelectorAll('.b-die')].map((die) => [die.dataset.value, die.className]);
      const counts = [...host.querySelectorAll('.b-count')].map((node) => node.textContent);
      await fight.roll({ attack: null, defend: [9, 'x'], attack_loss: null }, 10);
      const left = host.querySelectorAll('.b-die').length;
      const lost = fight.lost();
      const waiting = fight.roll({ attack: [1], defend: [1] }, 60000);
      fight.close(); await waiting;
      return { marks, counts, left, lost, html: host.innerHTML, bold: document.querySelectorAll('.b-fight b').length,
        ms: [rollMs(1), rollMs(8), rollMs(1000), rollMs(3, 'fast'), rollMs(0)] };
    }""")
    assert [m[0] for m in out["marks"]] == ["6", "3", "2", "6", "2"]
    # six against six goes to the defender, three beats two, the third die has nobody to meet
    assert ["is-lost" in m[1] for m in out["marks"]] == [True, False, False, False, True]
    assert out["counts"] == ["4", "?"] and out["left"] == 0 and out["lost"] == [1, 1]
    assert out["html"] == "" and out["bold"] == 0
    assert out["ms"] == [900, 450, 150, 130, 900]


def test_the_chosen_lands_stand_out_on_a_light_page(gweb):
    page, game, source, target = ready_to_attack(gweb)
    page.evaluate("async () => (await import('/js/themes.js')).applyTheme('light')")
    page.wait_for_timeout(400)
    colours = page.evaluate("""([a, b]) => [a, b].flatMap((id) => [...document.querySelectorAll(`.pb-land[data-id="${id}"] *`)]
      .map((node) => getComputedStyle(node).stroke))""", [source, target])
    assert colours and "rgb(255, 255, 255)" not in colours, colours
    assert_clean(gweb)


def test_arrow_and_mountains_follow_the_zoom(gweb):
    """They stayed where they were while the lands moved."""
    page, game, source, target = ready_to_attack(gweb)
    box = page.locator(".g-map svg").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.4)
    for _ in range(4):
        page.mouse.wheel(0, -240)
        page.wait_for_timeout(80)
    page.wait_for_timeout(400)
    layers = page.evaluate("""() => Object.fromEntries(['pb-lands', 'pb-arrows', 'pb-mountains', 'pb-region-labels']
      .map((name) => [name, document.querySelector(`.g-map svg g.${name}`)?.getAttribute('transform')]))""")
    assert layers["pb-lands"] and "scale(1)" not in layers["pb-lands"], layers
    assert layers["pb-arrows"] == layers["pb-mountains"] == layers["pb-lands"], layers
    assert_clean(gweb)


def test_the_number_grows_when_armies_come_in_on_a_phone(gweb):
    """It shrank: the movement had fixed sizes from when the numbers were smaller."""
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(500)
    sizes = page.evaluate("""() => {
      const group = document.querySelector('.pb-land');
      const text = group.querySelector('.pb-land-army');
      const before = parseFloat(getComputedStyle(text).fontSize);
      group.classList.add('pb-pulse');
      const running = text.getAnimations().find((one) => one.animationName === 'pb-pulse-text');
      if (running) { running.pause(); running.currentTime = 1; }
      return [before, running ? parseFloat(getComputedStyle(text).fontSize) : null];
    }""")
    assert sizes[1] and sizes[1] > sizes[0] * 1.2, sizes
    assert_clean(gweb)


def test_dice_on_the_map_are_readable_and_inside_on_a_phone(gweb):
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(500)
    found = page.evaluate("""async () => {
      const { createMap } = await import('/js/map.js');
      const view = await (await fetch(`/api/games/${location.hash.split('/')[2]}`, { headers: { Authorization: 'Bearer ' +
        JSON.parse(localStorage.getItem('pactbreaker.tokens'))[location.hash.split('/')[2]].token } })).json();
      const box = document.createElement('div'); box.style.cssText = 'width:370px;height:340px'; document.body.append(box);
      const map = createMap(box, view.world, {}); map.update(view); const out = [];
      for (const [a, b] of view.world.edges.slice(0, 12)) {
        void map.showAttack([{ from: a, to: b, attack: [6, 5, 4], defend: [3, 2] }]);
        const all = box.getBoundingClientRect(); const tray = box.querySelector('.pb-dice-tray').getBoundingClientRect();
        const die = box.querySelector('.pb-die').getBoundingClientRect();
        out.push([die.width, tray.left - all.left, all.right - tray.right, tray.top - all.top]);
      }
      return out;
    }""")
    assert found
    for width, left, right, top in found:
        assert width >= 20 and left >= -2 and right >= -2 and top >= -2, found


def test_the_chat_fills_its_column_on_a_large_screen(gweb):
    page = ready_to_attack(gweb)[0]
    for width, height in ((1920, 1080), (1280, 800)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(300)
        left = page.evaluate("""() => document.querySelector('.g-chatwrap').getBoundingClientRect().bottom
          - document.querySelector('.c-chat').getBoundingClientRect().bottom""")
        assert 0 <= left <= 16, (width, left)
    page.get_by_role("button", name="Offer a pact").click()
    offer = page.locator(".c-offer-panel")
    offer.first.wait_for(timeout=3000)
    assert "goes to the other side" not in offer.first.inner_text()  # nothing is put up, so no deposit can be lost
    assert_clean(gweb)


def test_a_newcomer_on_a_phone_sees_the_chance_first_and_knows_the_dice_roll_alone(gweb):
    page, game, source, target = ready_to_attack(gweb, {"width": 390, "height": 844})
    odds = page.locator(".g-odds")
    odds.filter(has_text="Chance to take it").wait_for(timeout=5000)
    button = page.get_by_role("button", name="Attack", exact=True)
    assert odds.bounding_box()["y"] < button.bounding_box()["y"]
    button.click()
    page.get_by_text("The dice roll by themselves.").wait_for(timeout=3000)
    page.get_by_role("button", name="Skip the dice").click(timeout=4000)
    page.locator(".b-fight").wait_for(state="detached", timeout=8000)
    assert_clean(gweb)


def test_the_hint_to_write_something_goes_away_while_writing(gweb):
    page = ready_to_attack(gweb)[0]  # there is no talk before the set-up is over
    page.get_by_role("button", name="Send message").click()
    hint = page.locator(".c-form-error")
    assert hint.first.is_visible() and "Write something first" in hint.first.inner_text()
    page.keyboard.type("Hello")  # the field is ready to write in
    assert page.locator("#c-msg-text").input_value() == "Hello" and not hint.first.is_visible()
    assert_clean(gweb)


def test_the_result_of_a_fight_has_a_button_to_go_on(gweb):
    page = ready_to_attack(gweb)[0]
    seen = page.evaluate("""async () => {
      const { openBattle } = await import('/js/battle.js');
      const host = document.body.appendChild(document.createElement('div'));
      const side = (land) => ({ land, name: land, mark: '', seat: 0, armies: 5 });
      const fight = openBattle(host, { attacker: side('A'), defender: side('B'), onSkip: () => {} });
      const started = performance.now();
      const done = fight.finish('You took B.', true, 60000);
      const text = host.querySelector('.b-foot').textContent;
      host.querySelector('.b-skip').click();
      await done;
      fight.close(); host.remove();
      return [text, performance.now() - started];
    }""")
    assert "You took B." in seen[0] and "Go on" in seen[0] and seen[1] < 5000
    assert_clean(gweb)


def test_a_click_on_the_dice_skips_them_but_not_a_double_click_on_attack(gweb):
    page, _, _, _ = ready_to_attack(gweb)
    assert "Press Attack, or click the land again." in page.locator(".g-turn-sentence").inner_text()
    seen = page.evaluate("""async () => {
      const { openBattle } = await import('/js/battle.js');
      const host = document.body.appendChild(document.createElement('div'));
      const side = (land) => ({ land, name: land, mark: '', seat: 0, armies: 5 });
      const fight = openBattle(host, { attacker: side('A'), defender: side('B'), onSkip: () => {} });
      const dice = host.querySelector('.b-dice');
      dice.click();
      const early = fight.skipped;
      await new Promise((go) => setTimeout(go, 450));
      dice.click();
      const late = fight.skipped;
      fight.close(); host.remove();
      return [early, late];
    }""")
    assert seen == [False, True]
    assert_clean(gweb)


def test_the_end_shows_how_the_lands_went(gweb):
    page = open_game(gweb, gweb.new_game(["person", "greedy", "greedy"], settings={**quick_settings(), "win_mode": "round_limit", "round_limit": 2}))
    for _ in range(4):
        if page.locator(".g-verdict").count() or not to_attack(page):
            break
        page.get_by_role("button", name="End turn").click()
        page.wait_for_timeout(600)
    page.locator(".g-verdict").wait_for(timeout=15000)
    assert page.locator(".g-curve-line").count() == 3 and page.locator(".g-curve-mark").count() == 3
    told = page.locator(".g-curve").get_attribute("aria-label")
    lands = [int(n) for n in re.findall(r"to (\d+)", told)]
    cards = [int(re.search(r"(\d+) lands?", text).group(1)) for text in page.locator(".g-player").all_inner_texts()]
    assert lands == cards, (told, cards)  # the lines end where the board ends
    assert_clean(gweb)


def test_the_curve_counts_every_turn(gweb):
    page = gweb.new_page((800, 600))
    seen = page.evaluate("""async () => {
      const { landsOverTime, landsCurve } = await import('/js/curve.js');
      const e = (type, seat, data = {}, round = 1) => ({ type, seat, round, data });
      const events = [e('game_started', null, { owner: [0, 0, 1, null] }, 0), e('turn_started', 0), e('conquered', 0, { to: 2 }),
        e('turn_ended', 0), e('turn_started', 1, {}, 2), e('black_death', 1, { emptied: [0] }, 2), e('turn_ended', 1, {}, 2)];
      const got = landsOverTime(events, [0, 1]);
      return [got.turns, [...got.counts.values()], got.rounds, got.most,
        landsCurve(events.slice(0, 3), [0, 1], () => ({ name: 'A', mark: 'x' })) === null, landsOverTime(undefined, [0]).turns];
    }""")
    assert seen == [2, [[2, 3, 2], [1, 0, 0]], [[0, 1], [1, 2]], 3, True, 0]


def set_board(gweb, strong):
    """All lands are mine with one army, except two next to `source`: the target leads nowhere, `other` stays an enemy."""
    for _ in range(12):
        game = gweb.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(gweb, game, pace="fast")
        page._web = gweb
        if to_attack(page):
            state = next(record for record in gweb.httpd.games() if record.id == game["id"]).game.state
            near = state.world.neighbours
            found = [(s, t, x) for s in range(len(state.owner)) for t in near(s) for x in near(s) if x != t and x not in near(t)]
            quiet = [land for land in range(len(state.owner)) if found and not {found[0][1], found[0][2]} & {land, *near(land)}]
            if quiet:
                source, target, other = found[0]
                state.owner[:] = [0] * len(state.owner)
                state.armies[:] = [1] * len(state.armies)
                state.owner[target] = state.owner[other] = 1
                state.armies[source], state.armies[quiet[0]] = strong, 5
                page.reload()
                page.locator(".g-turn-title", has_text="ttack").wait_for(timeout=8000)
                return page, game, source, target, quiet[0]
        page.close()
    raise AssertionError("no board with such lands")


def press_land(page, land):
    page.locator(f'.pb-land[data-id="{land}"]').focus()
    page.keyboard.press("Enter")


def test_armies_do_not_all_walk_into_a_dead_end(gweb):
    page, game, source, target, _ = set_board(gweb, 12)
    set_dice(page, "show")
    press_land(page, source)
    press_land(page, target)
    page.get_by_text("After a win most of your armies stay").wait_for(timeout=4000)
    assert page.get_by_label("After a win").input_value() == "few"
    page.get_by_role("button", name="Attack", exact=True).click()
    page.locator(".g-turn", has_text="moved in,").wait_for(timeout=15000)
    lands = view_of(gweb, game)["territories"]
    assert lands[target]["owner"] == 0 and lands[target]["armies"] <= 3 < lands[source]["armies"]
    # the sentence about the result tells where the armies are now
    moved = "1 army" if lands[target]["armies"] == 1 else f"{lands[target]['armies']} armies"
    assert f"{moved} moved in, {lands[source]['armies']} stayed in " in page.locator(".g-turn").inner_text()
    assert_clean(gweb)


def test_the_page_says_why_a_land_cannot_be_attacked(gweb):
    page, game, source, target, quiet = set_board(gweb, 1)
    text = page.locator(".g-turn").inner_text()
    assert "No attack possible" in text, text
    press_land(page, target)
    page.get_by_text(re.compile("^You cannot attack .* no army free")).wait_for(timeout=4000)
    press_land(page, quiet)
    # on some maps mountains stand between that land and an enemy: then this is the reason given
    page.get_by_text(re.compile("has no enemy next to it. You can move its armies after your attacks|^Mountains stand between")).wait_for(timeout=4000)
    assert_clean(gweb)


@pytest.mark.parametrize("pacts", [True, False])
def test_a_first_pact_is_one_click_away(gweb, pacts):
    settings = {**quick_settings(6), "players": 3, "pacts": pacts}
    for _ in range(8):  # until nobody is knocked out before my next turn: with two players left there are no pacts
        game = gweb.new_game(["person", "defender", "defender"], settings=settings)
        page = open_game(gweb, game)
        page._web = gweb
        assert to_attack(page)
        state = next(record for record in gweb.httpd.games() if record.id == game["id"]).game.state
        near = state.world.neighbours
        mine = next(land for land in range(len(state.owner)) if len(near(land)) >= 2)
        # seat 2 has every land beside my only one; it defends
        state.owner[:] = [1] * len(state.owner)
        state.armies[:] = [1] * len(state.armies)
        state.owner[mine], state.armies[mine] = 0, 40
        for land in near(mine):
            state.owner[land], state.armies[land] = 2, 9
        page.reload()
        page.get_by_role("button", name="End turn").click()
        page.locator(".g-turn-title", has_text="New armies").wait_for(timeout=12000)
        if all(player["alive"] for player in view_of(gweb, game)["players"]):
            break
        page.close()
    else:
        raise AssertionError("somebody was knocked out every time")
    hint = page.locator(".g-pact-hint")
    if not pacts:
        assert hint.count() == 0
        return assert_clean(gweb)
    name = hint.get_by_role("button").inner_text(timeout=4000).removeprefix("Offer ").removesuffix(" a pact")
    assert name == next(seat["name"] for seat in view_of(gweb, game)["seats"] if seat["seat"] == 2)
    hint.get_by_role("button").click()
    assert page.get_by_label("Offer to").input_value() == "2"
    page.get_by_role("button", name="Send offer").click()
    page.locator(".g-pact-hint").wait_for(state="detached", timeout=6000)  # it is known now
    assert_clean(gweb)


def test_a_tap_meant_for_the_dice_does_not_end_the_attacks(gweb):
    page, game, _, _ = ready_to_attack(gweb, {"width": 390, "height": 800})
    page.evaluate("""() => {
      window.moments = [];
      const turn = document.querySelector('.g-turn');
      let fought = false;
      const look = () => {
        const fight = Boolean(turn.querySelector('.b-fight'));
        fought = fought || fight;
        if (fought && !fight && turn.querySelector('.g-turn-actions')) window.moments.push([performance.now(), turn.inert]);
        requestAnimationFrame(look);
      };
      look();
    }""")
    page.get_by_role("button", name="Attack", exact=True).click()
    page.wait_for_function("() => window.moments.some(([, inert]) => !inert)", timeout=15000)
    moments = page.evaluate("window.moments")
    free = next(at for at, inert in moments if not inert)
    assert moments[0][1] and 300 < free - moments[0][0] < 3000, (moments[0], free)
    assert view_of(gweb, game)["phase"] in ("attack", "over")
    assert_clean(gweb)


def test_a_suggestion_is_above_the_buttons_on_a_phone(gweb):
    page, _game, *_ = set_board(gweb, 2)  # one army is free against one: 42 %, so there is no good attack
    page.set_viewport_size({"width": 390, "height": 800})
    page.get_by_role("button", name="Suggest", exact=True).click()
    advice = page.locator(".g-advice", has_text="No good attack")
    advice.wait_for(timeout=5000)
    assert page.locator(".g-turn-title").inner_text().startswith("From ")  # the best one is chosen, its chances stand on the map
    page.locator(".pb-badge:visible", has_text="%").first.wait_for(timeout=5000)
    box, button = advice.bounding_box(), page.locator(".g-main-btn").bounding_box()
    assert box["y"] + box["height"] <= button["y"] and button["y"] + button["height"] < 800, (box, button)
    # a target the player chose stays chosen
    source, target = _[0], _[1]
    if page.locator(".g-turn-title").inner_text() != f"From {view_of(gweb, _game)['world']['territories'][source]['name']}":
        press_land(page, source)
    press_land(page, target)
    title = page.locator(".g-turn-title", has_text=" attacks ")
    title.wait_for(timeout=4000)
    chosen = title.inner_text()
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice", has_text="No good attack").wait_for(timeout=5000)
    assert page.locator(".g-turn-title").inner_text() == chosen
    assert_clean(gweb)


def test_lands_under_a_ceasefire_are_marked_while_i_attack(gweb):
    from pactbreaker import pacts
    page, game, source, target, _ = set_board(gweb, 12)
    set_dice(page, "off")
    lit = page.locator(".pb-land.pb-pickable:not([data-owner='0'])")
    lit.nth(1).wait_for(timeout=4000)  # both enemy lands in reach are lit before anything is chosen
    state = next(record for record in gweb.httpd.games() if record.id == game["id"]).game.state
    pacts.sign(state, 0, 1, {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}, [], [], lambda *a, **k: None)
    page.reload()
    badge = page.locator(f'.pb-badge[data-id="{target}"], .pb-land[data-id="{target}"] .pb-badge')
    page.locator(".pb-badge.is-pact").first.wait_for(timeout=8000)
    words = [text for text in page.locator(".pb-badge.is-pact").all_text_contents()]
    assert set(words) == {"pact"} and badge.count() <= 1
    assert lit.count() == 0 and page.locator(".pb-land.pb-pickable").count() >= 1  # nothing invites to break a promise
    press_land(page, source)
    page.locator(".g-turn-sentence", has_text="can attack").wait_for(timeout=4000)
    page.wait_for_timeout(400)
    assert page.locator(".pb-badge.is-pact").count() == 2  # both lands beside it, and no chance that invites to an attack
    press_land(page, target)
    page.locator(".g-turn-sentence", has_text="This attack breaks your ceasefire with Bot 2.").wait_for(timeout=4000)
    page.get_by_role("button", name="Attack", exact=True).click()
    page.get_by_role("button", name="Not this attack").click()
    assert view_of(gweb, game)["territories"][target]["owner"] == 1
    assert_clean(gweb)


def test_while_an_answer_is_awaited_the_turn_is_still_mine(gweb):
    game = gweb.new_game(["person", "person", "bot"], settings={**quick_settings(6), "players": 3})
    page = open_game(gweb, game)
    page._web = gweb
    record = next(record for record in gweb.httpd.games() if record.id == game["id"])
    for _ in range(60):  # both people place and pass until it is the turn of seat 0
        state = record.game.state
        if state.phase.value == "reinforce" and state.turn.seat == 0:
            break
        for seat in (0, 1):
            view = view_of(gweb, game, seat)
            allowed = view["you"]["allowed"]
            action = None
            if "place" in allowed:
                land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == seat)
                action = {"type": "place", "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]}
            elif "end_turn" in allowed:
                action = {"type": "end_turn"}
            if action and not (state.phase.value == "reinforce" and state.turn.seat == 0):
                gweb.request("POST", f"/api/games/{game['id']}/act", {"action": action, "number": view["number"]}, token=game["seat_tokens"][str(seat)])
        page.wait_for_timeout(100)
    page.locator(".g-turn-title", has_text="New armies").wait_for(timeout=8000)
    page.get_by_role("button", name="Offer a pact", exact=True).click()
    page.get_by_label("Offer to").select_option("1")
    page.get_by_role("button", name="Send offer").click()
    page.get_by_text("the game waits for the answer").wait_for(timeout=6000)
    assert page.locator(".g-turn-title").inner_text() == "Your turn"
    assert_clean(gweb)


def test_placing_on_a_foreign_land_says_which_ones_are_mine(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".pb-land.pb-pickable").first.wait_for(timeout=10000)
    foreign = next(i for i, land in enumerate(view_of(gweb, game)["territories"]) if land["owner"] == 1)
    press_land(page, foreign)
    page.get_by_text("belongs to Bot 2. Yours are the bright ones with ●.").wait_for(timeout=4000)
    assert_clean(gweb)


def test_a_move_names_the_lands_it_can_reach_and_takes_the_only_one(gweb):
    """A newcomer on a phone clicked fourteen times and never found the one land that was possible."""
    page, game, source, target, _ = set_board(gweb, 6)
    record = next(record for record in gweb.httpd.games() if record.id == game["id"])
    state = record.game.state
    near = list(state.world.neighbours(source))
    names = [land["name"] for land in view_of(gweb, game)["world"]["territories"]]
    foreign = near[1:]
    state.owner[:] = [1] * len(state.owner)
    state.owner[source] = state.owner[near[0]] = 0
    page.reload()
    page.get_by_role("button", name="No more attacks").click(timeout=8000)
    page.get_by_role("button", name="No land chosen yet").wait_for(timeout=5000)
    press_land(page, source)
    page.locator(".g-turn-title", has_text=f"{names[source]} to {names[near[0]]}").wait_for(timeout=4000)
    assert page.get_by_role("button", name="Move armies", exact=True).is_enabled()
    # with two ways the page asks, and names both
    state = record.game.state  # an action makes a new one
    state.owner[near[1]] = 0
    page.reload()
    page.get_by_role("button", name="No land chosen yet").wait_for(timeout=8000)
    press_land(page, source)
    sentence = page.locator(".g-turn-sentence")
    page.get_by_role("button", name="Where to?").wait_for(timeout=4000)
    assert "5 armies can move to " in sentence.inner_text()
    assert names[near[0]] in sentence.inner_text() and names[near[1]] in sentence.inner_text()
    if foreign[1:]:
        press_land(page, foreign[1])
        page.locator(".g-pick-reason", has_text=f"From {names[source]} you can move to ").wait_for(timeout=4000)
    press_land(page, near[0])
    press_land(page, near[1])  # changed my mind
    page.locator(".g-turn-title", has_text=f"{names[source]} to {names[near[1]]}").wait_for(timeout=4000)
    page.get_by_role("button", name="Move armies", exact=True).click()
    page.locator(".g-turn-title", has_text=f"{names[source]} to").wait_for(state="hidden", timeout=5000)
    # the bot may attack at once, so the move itself is looked at and not the armies that are left
    moves = [e["data"] for e in view_of(gweb, game)["events"] if e["type"] == "moved" and e["seat"] == 0]
    assert [(m["from"], m["to"], m["armies"]) for m in moves] == [(source, near[1], 5)]
    assert_clean(gweb)


def test_every_enemy_land_in_reach_shows_the_chance_a_click_gives(gweb):
    """Newcomers: "the odds aren't shown until I pick"."""
    page, game, source, target, _ = set_board(gweb, 4)
    badge = page.locator(f'.pb-badge[data-land="{target}"]')
    badge.filter(has_text="%").wait_for(timeout=6000)
    shown = badge.locator(".pb-badge-text").text_content()
    lit = page.locator(".pb-land.pb-pickable:not([data-owner='0'])").evaluate_all("els => els.map(el => el.getAttribute('data-id'))")
    marked = page.locator(".pb-badge:visible", has_text="%").evaluate_all("els => els.map(el => el.getAttribute('data-land'))")
    assert sorted(lit) == sorted(marked) and len(lit) == 2, (lit, marked)
    view = view_of(gweb, game)
    chance = gweb.request("POST", "/api/odds", {"attackers": 3, "defenders": view["territories"][target]["armies"], "max_loss": 3})[1]["chance"]
    assert shown == f"{round(chance * 100)}%", (shown, chance)
    press_land(page, target)
    page.locator(".g-turn-title", has_text=" attacks ").wait_for(timeout=4000)
    page.locator(".g-turn", has_text=f"Chance to take it: {shown}").wait_for(timeout=4000)
    assert_clean(gweb)


def test_a_long_wait_says_that_the_game_goes_on(gweb):
    """A friend who had joined by link waited for the other person, thought the game was stuck and went looking for another way in."""
    for _ in range(60):  # one in which the other person begins
        game = gweb.new_game(["person", "person"], settings=quick_settings())
        record = next(record for record in gweb.httpd.games() if record.id == game["id"])
        if record.game.state.turn.seat == 1:
            break
    page = open_game(gweb, game)
    page.clock.install()
    page.reload()
    page.locator(".g-turn-title", has_text="Not your turn").wait_for(timeout=8000)
    line = page.locator(".g-long-wait")
    assert line.count() == 1 and not line.is_visible()
    page.clock.run_for(32000)
    line.filter(has_text="has been deciding for 30 seconds. You have nothing to press").wait_for(timeout=4000)
    page.clock.run_for(100000)
    line.filter(has_text="has been deciding for 2 minutes").wait_for(timeout=4000)
    view = view_of(gweb, game, 1)  # something happens: the count begins anew
    land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == 1)
    status, answer, _ = gweb.request("POST", f"/api/games/{game['id']}/act", {"number": view["number"], "action": {
        "type": "place", "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]}}, token=game["seat_tokens"]["1"])
    assert status == 200, answer
    for _ in range(40):
        page.clock.run_for(500)
        if not page.locator(".g-long-wait:visible").count():
            break
        page.wait_for_timeout(50)
    assert not page.locator(".g-long-wait:visible").count()
    assert_clean(gweb)
