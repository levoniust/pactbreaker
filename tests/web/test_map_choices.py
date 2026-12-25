import re
import time

import pytest
from playwright.sync_api import Error as PlaywrightError

from pactbreaker.settings import make as make_settings
from tests.web.test_game import gweb, open_game, assert_clean, quick_settings, _visible_enabled


def view_of(web, game, seat=0):
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, (status, view)
    return view


def neighbours(view, tid):
    out = []
    for a, b in view["world"]["edges"]:
        if a == tid:
            out.append(b)
        elif b == tid:
            out.append(a)
    return out


def free_of(view, tid):
    entry = view["territories"][tid]
    return max(0, entry["armies"] - max(1, (entry.get("reserved") or 0) + 1))


def pickable_ids(page):
    return [int(x) for x in page.locator(".pb-land.pb-pickable").evaluate_all("els => els.map(el => el.getAttribute('data-id'))")]


def wait_turn_text(page, needle, deadline=12.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        if page.locator(".g-turn").count() and needle in page.locator(".g-turn").inner_text():
            return True
        page.wait_for_timeout(150)
    return False


def _press(page, target, wait):
    """The panel may be drawn anew between the look and the press: then the caller looks again."""
    try:
        target.click(timeout=800)
    except PlaywrightError:
        pass
    page.wait_for_timeout(wait)


def to_attack(page):
    start = time.monotonic()
    while time.monotonic() - start < 12.0:
        text = page.locator(".g-turn").inner_text() if page.locator(".g-turn").count() else ""
        if "Attack?" in text or "attacks" in text or text.startswith("From "):
            return True
        button = _visible_enabled(page, "Place all on")
        if button:
            _press(page, button, 120); continue
        button = _visible_enabled(page, "Place armies")
        if button:
            _press(page, button, 150); continue
        pickable = page.locator(".pb-land.pb-pickable")
        if pickable.count() and "Place" in text:
            _press(page, pickable.first, 100); continue
        page.wait_for_timeout(120)
    return False


def test_placement_title_counts_down_and_preview_shows_plus(page_game):
    page, game = page_game
    page.locator(".g-turn").wait_for(timeout=5000)
    assert wait_turn_text(page, "Set up:"), page.locator(".g-turn").inner_text()
    title = page.locator(".g-turn-title").inner_text()
    match = re.match(r"Set up: (\d+) of (\d+) armies left", title)
    assert match, title
    remaining, total = int(match.group(1)), int(match.group(2))
    land = page.locator(".pb-land.pb-pickable").first
    land.click()
    page.wait_for_timeout(200)
    assert "+1" in land.locator(".pb-land-army").text_content()
    assert page.locator(".g-turn-title").inner_text() == f"Set up: {remaining - 1} of {total} armies left"
    assert_clean(page._web)


def test_setting_up_and_new_armies_look_different(page_game):
    page, _ = page_game
    assert wait_turn_text(page, "Your starting armies, only once.")
    page.locator(".pb-land.pb-pickable[data-owner='0']").first.click()
    page.get_by_role("button", name="Place all").click(timeout=5000)
    page.get_by_role("button", name="Place armies", exact=True).click(timeout=5000)
    page.locator(".g-turn-title", has_text="New armies:").wait_for(timeout=8000)
    assert "Every turn begins with new armies." in page.locator(".g-turn").inner_text()
    assert_clean(page._web)


def test_placement_suggest_chooses_without_placing(page_game):
    page, game = page_game
    page.locator(".g-turn").wait_for(timeout=5000)
    assert wait_turn_text(page, "Set up:")
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice").wait_for(timeout=5000)
    page.locator(".pb-land.pb-from").wait_for(timeout=5000)
    assert page.locator(".g-advice").first.inner_text().endswith(".")
    assert page.locator(".g-advice").first.inner_text().count(".") == 1
    # suggestion only chooses: nothing is drafted and Place armies stays off
    assert page.evaluate("document.querySelectorAll('[data-preview]').length") == 0
    assert not page.get_by_role("button", name=re.compile(r"\d+ still to place")).is_enabled()
    # the suggested land is marked with the hint edge
    assert page.locator(".pb-land.pb-from").count() == 1
    assert_clean(page._web)


@pytest.fixture
def page_game(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page._web = gweb
    return page, game


def test_attack_initial_choices_badges_and_arrow(page_game):
    page, game = page_game
    assert to_attack(page)
    view = view_of(page._web, game)
    seat = 0
    expected = sorted(tid for tid, entry in enumerate(view["territories"])
                      if entry["owner"] == seat and free_of(view, tid) >= 1
                      and any(view["territories"][n]["owner"] not in (None, seat) for n in neighbours(view, tid)))
    reached = {n for tid in expected for n in neighbours(view, tid) if view["territories"][n]["owner"] not in (None, seat)}
    assert set(pickable_ids(page)) == {*expected, *reached}, (pickable_ids(page), expected, reached)
    assert page.locator(".pb-land.pb-dimmed").count() == len(view["territories"]) - len({*expected, *reached})
    # click the first source
    source = expected[0]
    page.locator(f'.pb-land.pb-pickable[data-id="{source}"]').click()
    page.wait_for_timeout(300)
    assert page.locator(".g-turn-title").inner_text().startswith("From ")
    targets = neighbours(view, source)
    # badges arrive from the odds call, one per enemy neighbour
    for _ in range(40):
        if page.evaluate("() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none').length > 0"):
            break
        page.wait_for_timeout(150)
    else:
        raise AssertionError("no chance badge appeared")
    badges = page.evaluate(
        "() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none')"
        ".map(el => el.textContent)")
    assert badges and all(re.match(r"^[<>]?\d+%$", text) for text in badges), badges
    target = next(n for n in targets if view["territories"][n]["owner"] != seat)
    page.locator(f'.pb-land[data-id="{target}"]').click()
    page.wait_for_timeout(300)
    assert "attacks" in page.locator(".g-turn-title").inner_text()
    assert page.locator(".pb-attack-arrow").count() == 1
    chosen = page.locator(f'.pb-land[data-id="{source}"] .pb-land-chosen')
    assert chosen.evaluate("el => getComputedStyle(el).display !== 'none'")
    assert chosen.evaluate("el => getComputedStyle(el).stroke") == page.evaluate("() => getComputedStyle(document.body).color")  # the theme's text colour stands out on its page
    assert_clean(page._web)


def test_attack_click_on_non_neighbour_says_why(page_game):
    page, game = page_game
    assert to_attack(page)
    view = view_of(page._web, game)
    seat = 0
    sources = [tid for tid, entry in enumerate(view["territories"])
               if entry["owner"] == seat and free_of(view, tid) >= 1
               and any(view["territories"][n]["owner"] not in (None, seat) for n in neighbours(view, tid))]
    source = sources[0]
    page.locator(f'.pb-land.pb-pickable[data-id="{source}"]').click()
    page.wait_for_timeout(250)
    names = {t["id"]: t["name"] for t in view["world"]["territories"]}
    enemy = [tid for tid, entry in enumerate(view["territories"])
             if tid not in neighbours(view, source) and entry["owner"] not in (None, seat)]
    far = [tid for tid in enemy if not any(tid in neighbours(view, own) for own in sources)]
    near = [tid for tid in enemy if tid not in far]
    assert far or near
    if far:  # no land of mine reaches it: say why, keep the choice
        page.locator(f'.pb-land[data-id="{far[0]}"]').click()
        page.wait_for_timeout(300)
        reason = page.locator(".g-pick-reason").inner_text()
        assert reason in (f"{names[far[0]]} is not next to {names[source]}.",
                          f"Mountains stand between {names[source]} and {names[far[0]]}: no way through."), reason
        assert page.locator(".pb-land.pb-from").get_attribute("data-id") == str(source)
    if near:  # another land of mine does: the strongest of those starts
        page.locator(f'.pb-land[data-id="{near[0]}"]').click()
        page.wait_for_timeout(300)
        strongest = max((own for own in sources if near[0] in neighbours(view, own)), key=lambda own: (free_of(view, own), -own))
        assert page.locator(".pb-land.pb-from").get_attribute("data-id") == str(strongest)
        assert page.locator(".pb-land.pb-to").get_attribute("data-id") == str(near[0])
    assert_clean(page._web)


def test_attack_suggest_chooses_without_sending(page_game):
    page, game = page_game
    assert to_attack(page)
    before = view_of(page._web, game)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice, .g-region", has_text=re.compile("^(Suggested|No good attack|With it all of)")).first.wait_for(timeout=6000)
    # the map is random: now and then no attack has a chance of 60 %; then only the best land to attack from is chosen
    said = " ".join(page.locator(".g-advice, .g-region").all_inner_texts())
    good = "No good attack" not in said
    assert page.locator(".pb-land.pb-from").count() == (1 if good or "The best is" in said else 0), said
    assert page.locator(".pb-land.pb-to").count() == (1 if good else 0), said
    after = view_of(page._web, game)
    assert after["phase"] == before["phase"] and after["turn"]["seat"] == before["turn"]["seat"]
    assert_clean(page._web)


def test_move_choices_are_reachable_own_lands(page_game):
    page, game = page_game
    assert to_attack(page)
    page.get_by_role("button", name="No more attacks", exact=True).click()
    page.locator(".g-turn-title", has_text="Move armies").wait_for(timeout=10000)
    view = view_of(page._web, game)
    seat = 0
    expected = sorted(tid for tid, entry in enumerate(view["territories"])
                      if entry["owner"] == seat and free_of(view, tid) >= 1
                      and any(view["territories"][n]["owner"] == seat for n in neighbours(view, tid)))  # somewhere to go
    assert pickable_ids(page) == expected
    if not expected:
        return
    source = expected[0]
    page.locator(f'.pb-land.pb-pickable[data-id="{source}"]').click()
    page.wait_for_timeout(250)
    seen, stack = {source}, [source]
    while stack:
        for nxt in neighbours(view, stack.pop()):
            if view["territories"][nxt]["owner"] == seat and nxt not in seen:
                seen.add(nxt); stack.append(nxt)
    seen.discard(source)
    assert sorted(pickable_ids(page)) == sorted(seen)
    assert_clean(page._web)


def test_click_near_edge_counts_and_far_click_does_not(page_game):
    page, game = page_game
    assert to_attack(page)
    # any land on the coast, own or enemy: both start an attack, and some worlds leave me no coast of my own
    tops = page.evaluate("""() => [...document.querySelectorAll('.pb-land')].map(el => {
      const poly = el.querySelector('.pb-land-shape');
      const ys = poly.getAttribute('points').trim().split(/\\s+/).map(p => Number(p.split(',')[1]));
      return [Number(el.getAttribute('data-id')), Math.min(...ys)];
    })""")
    candidates = [pair[0] for pair in sorted(tops, key=lambda pair: pair[1])]

    def point_outside(id_, extra_world):
        return page.evaluate("""([id, extra]) => {
          const svg = document.querySelector('svg.pb-map-svg');
          const vb = svg.viewBox.baseVal;
          const r = svg.getBoundingClientRect();
          const all = [...document.querySelectorAll('.pb-land-shape')].map(el =>
            el.getAttribute('points').trim().split(/\\s+/).map(p => p.split(',').map(Number)));
          const pts = all.find((_, i) => document.querySelectorAll('.pb-land-shape')[i]
            .closest('g.pb-land').getAttribute('data-id') === String(id));
          if (!pts) return null;
          const counts = new Map();
          for (const poly of all) for (const p of poly) counts.set(p[0] + ',' + p[1], (counts.get(p[0] + ',' + p[1]) || 0) + 1);
          const cx = pts.reduce((s, p) => s + p[0], 0) / pts.length;
          const cy = pts.reduce((s, p) => s + p[1], 0) / pts.length;
          const vertex = pts.find(p => counts.get(p[0] + ',' + p[1]) === 1);
          if (!vertex) return null;
          const dx = vertex[0] - cx, dy = vertex[1] - cy;
          const len = Math.hypot(dx, dy) || 1;
          const scale = Math.min(r.width / vb.width, r.height / vb.height);
          const ox = r.left + (r.width - vb.width * scale) / 2;
          const oy = r.top + (r.height - vb.height * scale) / 2;
          return [ox + (vertex[0] + (dx / len) * extra - vb.x) * scale,
                  oy + (vertex[1] + (dy / len) * extra - vb.y) * scale];
        }""", [str(id_), extra_world])

    source = None
    for candidate in candidates:
        point = point_outside(candidate, 6)  # just outside an outer edge
        if not point:
            continue
        page.mouse.click(point[0], point[1])
        page.wait_for_timeout(200)
        if page.locator(".g-turn-title").inner_text() != "Attack?":
            source = candidate
            break
    assert source is not None, "no land was picked from just outside its edge"
    page.get_by_role("button", name="Cancel", exact=True).click()
    page.wait_for_timeout(200)
    box = page.locator("svg.pb-map-svg").bounding_box()  # a corner of the picture: open sea on every world
    page.mouse.click(box["x"] + 4, box["y"] + 4)
    page.wait_for_timeout(250)
    assert page.locator(".g-turn-title").inner_text() == "Attack?"
    assert_clean(page._web)


def test_fog_unknown_lands_show_question_mark_and_no_chance(gweb):
    settings = make_settings("quick").to_dict()
    settings.update({"fog": True, "players": 4, "round_limit": 2, "territories": 30, "regions": 6})
    game = gweb.new_game(["person", "bot", "bot", "bot"], settings=settings)
    page = open_game(gweb, game)
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.locator(".pb-land.pb-unknown").first.wait_for(timeout=10000)
    unknown = page.locator(".pb-land.pb-unknown").first
    assert unknown.locator(".pb-land-army").text_content().endswith("?")
    number = unknown.get_attribute("data-id")
    assert page.locator(f'.pb-badge[data-land="{number}"]').evaluate("el => el.style.display === 'none'")
    assert_clean(gweb)


def test_while_you_waited_shows_at_most_three_concerning_lines(gweb):
    found = False
    for _attempt in range(12):
        game = gweb.new_game(["person", "greedy"], settings=quick_settings())
        page = open_game(gweb, game)
        # play the first turn without attacking, then wait for the next own turn
        start = time.monotonic()
        while time.monotonic() - start < 12.0:
            if page.locator(".g-turn").count() and page.locator(".g-turn-title").count():
                title = page.locator(".g-turn-title").inner_text()
                if title.startswith(("Set up:", "New armies:")) or title.startswith("All "):
                    break
            page.wait_for_timeout(120)
        pickable = page.locator(".pb-land.pb-pickable")
        if pickable.count():
            pickable.first.click(); page.wait_for_timeout(150)
        button = _visible_enabled(page, "Place all on")
        if button:
            button.click(); page.wait_for_timeout(150)
        button = _visible_enabled(page, "Place armies")
        if button:
            button.click(); page.wait_for_timeout(150)
        button = _visible_enabled(page, "No more attacks")
        if button:
            button.click(); page.wait_for_timeout(150)
        button = _visible_enabled(page, "End turn")
        if button:
            button.click(); page.wait_for_timeout(200)
        # wait until it is the person's turn again (title counts down again)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if page.locator(".g-turn-title").count() and page.locator(".g-turn-title").inner_text().startswith(("Set up:", "New armies:")):
                break
            page.wait_for_timeout(150)
        if page.locator(".g-waited").count():
            lines = page.locator(".g-waited-list li").all()
            assert 1 <= len(lines) <= 3
            assert "took" in page.locator(".g-waited").inner_text() or "broke" in page.locator(".g-waited").inner_text()
            texts = [line.inner_text() for line in lines]
            takers = [text.split(" took ")[0] for text in texts if " took " in text]
            assert len(takers) == len(set(takers))  # one sentence for each attacker
            tags = page.locator(".pb-badge.is-lost:visible")
            assert (tags.count() > 0) == bool(takers)
            for tag in tags.all():  # every tagged land is named in the news
                name = page.locator(f'.pb-land[data-id="{tag.get_attribute("data-land")}"]').get_attribute("aria-label").split(",")[0]
                assert any(name in text for text in texts), (name, texts)
            found = True
            page.close()
            break
        page.close()
    assert found, "bot never took a land or broke a pact during twelve attempts"
    assert_clean(gweb)


@pytest.mark.parametrize("viewport,theme", [((1280, 800), "light"), ((1280, 800), "medieval"),
                                           ((390, 844), "light"), ((390, 844), "medieval")])
def test_screenshots_every_step_in_light_and_medieval(gweb, tmp_path, viewport, theme):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, viewport=viewport)
    page.locator(".g-turn").wait_for(timeout=5000)
    # theme through the real Options control
    page.get_by_role("button", name="Options", exact=True).click()
    page.get_by_label("Look").select_option(theme)
    page.wait_for_timeout(200)
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    page.screenshot(path=str(tmp_path / f"choices-{theme}-{viewport[0]}x{viewport[1]}-place.png"))
    assert to_attack(page)
    page.screenshot(path=str(tmp_path / f"choices-{theme}-{viewport[0]}x{viewport[1]}-attack.png"))
    ids = pickable_ids(page)
    if ids:
        page.locator(f'.pb-land.pb-pickable[data-id="{ids[0]}"]').click()
        page.wait_for_timeout(400)
        page.screenshot(path=str(tmp_path / f"choices-{theme}-{viewport[0]}x{viewport[1]}-attack-source.png"))
    button = _visible_enabled(page, "No more attacks")
    if button:
        button.click()
        page.wait_for_timeout(300)
        page.screenshot(path=str(tmp_path / f"choices-{theme}-{viewport[0]}x{viewport[1]}-move.png"))
    assert_clean(gweb)


def test_suggest_never_breaks_a_promise(page_game):
    """With a ceasefire with everybody there is nothing to suggest; the attack itself stays possible."""
    page, game = page_game

    def with_pacts(route):
        response = route.fetch()
        view = response.json()
        if isinstance(view, dict) and "territories" in view:
            view["pacts"] = [{"id": 90, "status": "active", "a": 0, "b": 1,
                              "terms": {"kind": "ceasefire", "rounds": 5, "secret": False, "stakes": {}, "sweeteners": {}}}]
        route.fulfill(response=response, json=view)

    page.route(re.compile(rf"/api/games/{game['id']}$"), with_pacts)
    page.reload()
    page.locator(".g-map svg").wait_for(timeout=10000)
    assert to_attack(page)
    _visible_enabled(page, "Suggest").click()
    page.locator(".g-advice", has_text="No good attack").wait_for(timeout=5000)
    assert page.locator(".pb-land.pb-to").count() == 0


def test_a_click_on_the_enemy_first_starts_from_my_strongest_neighbour(page_game):
    page, game = page_game
    assert to_attack(page)
    view = view_of(page._web, game)
    sources = [tid for tid, entry in enumerate(view["territories"]) if entry["owner"] == 0 and free_of(view, tid) >= 1]
    target = next(tid for tid, entry in enumerate(view["territories"])
                  if entry["owner"] not in (None, 0) and any(tid in neighbours(view, own) for own in sources))
    page.locator(f'.pb-land[data-id="{target}"]').click()
    page.locator(".pb-land.pb-to").wait_for(timeout=5000)
    strongest = max((own for own in sources if target in neighbours(view, own)), key=lambda own: (free_of(view, own), -own))
    assert page.locator(".pb-land.pb-from").get_attribute("data-id") == str(strongest)
    assert view_of(page._web, game)["phase"] == view["phase"]  # nothing was sent
    page.locator(".g-odds", has_text="Chance to take it").wait_for(timeout=5000)
    assert_clean(page._web)


def test_the_attack_step_names_the_targets_and_my_own_lands(page_game):
    """A newcomer clicked an own land of one army again and again: "needs 2 armies" did not say that it is theirs."""
    page, game = page_game
    assert to_attack(page)
    view = view_of(page._web, game)
    names = [land["name"] for land in view["world"]["territories"]]
    source = next(land for land in pickable_ids(page) if view["territories"][land]["owner"] == 0)
    page.locator(f'.pb-land[data-id="{source}"]').press("Enter")
    sentence = page.locator(".g-turn-sentence")
    sentence.filter(has_text="can attack").wait_for(timeout=3000)
    for land in neighbours(view, source):
        assert (names[land] in sentence.inner_text()) == (view["territories"][land]["owner"] != 0), names[land]
    assert_clean(page._web)


def test_a_click_on_my_own_weak_land_says_that_it_is_mine(page_game):
    page, game = page_game
    assert to_attack(page)
    state = next(record for record in page._web.httpd.games() if record.id == game["id"]).game.state
    first, second = [land for land, owner in enumerate(state.owner) if owner == 0][:2]
    beside = next(land for land in state.world.neighbours(first) if land != second)
    state.owner[beside] = 1  # the strong one has somebody to attack, the weak one has only the army that must stay
    state.armies[first], state.armies[second] = 6, 1
    page.reload()
    page.locator(".pb-land.pb-pickable").first.wait_for(timeout=8000)
    view = view_of(page._web, game)
    strong, weak = [first], [second]
    names = [land["name"] for land in view["world"]["territories"]]
    page.locator(f'.pb-land[data-id="{strong[0]}"]').press("Enter")
    page.locator(f'.pb-land[data-id="{weak[0]}"]').press("Enter")
    reason = page.locator(".g-pick-reason")
    reason.wait_for(timeout=3000)
    text = reason.inner_text()
    assert text.startswith(f"{names[weak[0]]} is already yours, and too weak to attack from. {names[strong[0]]} can attack "), text
    assert page.locator(".g-turn-title").inner_text() == f"From {names[strong[0]]}"
    assert_clean(page._web)


def test_the_button_names_the_land_the_armies_go_to(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    button = page.get_by_role("button", name="Place all")
    button.wait_for(timeout=8000)
    assert button.inner_text() == "Place all"
    lands = view_of(gweb, game)["territories"]
    number, land = next((i, t) for i, t in enumerate(lands) if t["owner"] == 0)
    page.locator(f'.pb-land[data-id="{number}"]').press("Enter")
    page.wait_for_timeout(200)
    assert button.is_enabled() and button.inner_text().startswith("Place all on "), button.inner_text()
    name = button.inner_text().removeprefix("Place all on ")
    assert name in page.locator(f'.pb-land[data-id="{number}"]').get_attribute("aria-label")


@pytest.mark.parametrize("size", [(844, 390), (740, 340), (667, 375)])
def test_a_phone_held_sideways_shows_map_and_buttons_together(gweb, size):
    game = gweb.new_game(["person", "bot", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.get_by_role("button", name="Suggest").wait_for(timeout=8000)
    page.wait_for_timeout(300)
    inside = """(names) => names.map((name) => { const box = document.querySelector(name).getBoundingClientRect();
      return box.width > 0 && box.top >= 0 && box.bottom <= innerHeight + 1 && box.left >= 0 && box.right <= innerWidth + 1; })"""
    assert page.evaluate(inside, [".g-map", ".g-turn", ".g-main-btn", ".g-tabs", ".g-players"]) == [True] * 5
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 1")
    page.get_by_role("button", name="Chat").first.click()
    page.wait_for_timeout(200)
    assert page.evaluate(inside, [".g-map", ".g-chatwrap", ".c-composer"]) == [True] * 3  # the talk beside the map
    assert_clean(gweb)


@pytest.mark.parametrize("size", [(820, 1180), (768, 1024), (800, 700), (1000, 640)])
def test_an_upright_tablet_has_room_to_talk(gweb, size):
    """The talk was an empty strip there, 20 px high."""
    game = gweb.new_game(["person", "bot", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.get_by_role("button", name="Suggest").wait_for(timeout=8000)
    page.wait_for_timeout(300)
    chat, body, composer = (page.locator(name).bounding_box() for name in (".g-chatwrap", ".c-body", ".c-composer"))
    assert chat["height"] >= 320 and body["height"] >= 100, (chat, body)
    assert composer["y"] + composer["height"] <= chat["y"] + chat["height"] + 1
    assert page.locator(".g-map").bounding_box()["height"] >= 300
    if size[1] > 1000:  # all of it on one screen
        assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 1")
    assert_clean(gweb)


@pytest.mark.parametrize("where", ["new", "models", "saves", "tournaments", "tournaments/abc", "speech"])
def test_a_guest_is_told_what_only_the_host_may_do(gweb, where):
    context = gweb._browser.new_context()
    page = context.new_page()
    page.goto(f"{gweb.base_url.rstrip("/")}/#/{where}")
    page.get_by_role("heading", name="Are you the host?").wait_for(timeout=5000)
    assert page.get_by_role("button").all_inner_texts() == ["Use this link"]  # nothing to press that could not work
    page.get_by_role("link", name="Back to the start menu").click()
    page.get_by_role("heading", name="Pactbreaker").first.wait_for(timeout=5000)
    context.close()


def test_the_panel_tells_how_far_a_region_is(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.get_by_role("button", name="Suggest").wait_for(timeout=8000)
    view = view_of(gweb, game)
    lands, regions = view["territories"], {r["id"]: r for r in view["world"]["regions"]}
    mine = [i for i, land in enumerate(lands) if land["owner"] == 0]
    for number in mine[:4]:
        page.locator(f'.pb-land[data-id="{number}"]').press("Enter")
        page.wait_for_timeout(150)
        region = regions[view["world"]["territories"][number]["region"]]
        members = [i for i, land in enumerate(view["world"]["territories"]) if land["region"] == region["id"]]
        held = sum(i in mine for i in members)
        line = page.locator(".g-region").inner_text()
        assert region["name"] in line and f"+{region['bonus']} " in line, line
        if held == len(members):
            assert "is yours" in line
        elif held == len(members) - 1:
            assert line.startswith("Only ") and "is missing" in line
        else:
            assert f"You hold {held} of {len(members)} lands" in line
        asked = page.locator(".pb-region-label.is-asked")
        assert asked.count() == 1 and asked.get_attribute("data-region") == str(region["id"])
        page.get_by_role("button", name="Undo").click()
    assert_clean(gweb)


def test_an_attack_says_what_it_does_to_a_region(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page._web = gweb
    assert to_attack(page)
    seen = set()
    view = view_of(gweb, game)
    world, owner = view["world"], [land["owner"] for land in view["territories"]]
    for pair in world["edges"]:
        for source, target in (pair, pair[::-1]):
            if owner[source] != 0 or owner[target] in (0, None) or view["territories"][source]["armies"] < 2:
                continue
            if page.get_by_role("button", name="Cancel").count():
                page.get_by_role("button", name="Cancel").click()
            for land in (source, target):
                page.locator(f'.pb-land[data-id="{land}"]').press("Enter")
                page.wait_for_timeout(80)
            if "attacks" not in page.locator(".g-turn-title").inner_text():
                continue
            region = world["territories"][target]["region"]
            others = [owner[i] for i, land in enumerate(world["territories"]) if land["region"] == region and i != target]
            line = page.locator(".g-region")
            if all(who == 0 for who in others):
                assert "is yours" in line.inner_text()
                seen.add("mine")
            elif all(who == owner[target] for who in others):
                assert line.inner_text().startswith("It takes ")
                seen.add("theirs")
            else:
                assert line.count() == 0
                seen.add("nothing")
    assert seen
    assert_clean(gweb)


def test_typing_into_a_name_field_replaces_the_name(gweb):
    page = gweb.new_page((1280, 800))
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", gweb.admin_token)
    page.goto(f"{gweb.base_url.rstrip('/')}/#/new")
    page.reload()
    field = page.get_by_label("Seat 1: name at the table")
    field.wait_for(timeout=8000)
    assert field.input_value()
    field.click(delay=120)  # as slow as a hand
    page.wait_for_timeout(100)
    page.keyboard.type("Robin")
    assert field.input_value() == "Robin"
    field.click()  # a second click sets the cursor as usual
    page.keyboard.press("End")
    page.keyboard.type("a")
    assert field.input_value() == "Robina"
    assert_clean(gweb)


def test_a_round_limit_starts_with_a_number_that_works(gweb):
    page = gweb.new_page((1280, 800))
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", gweb.admin_token)
    page.goto(f"{gweb.base_url.rstrip('/')}/#/new")
    page.reload()
    win = page.get_by_label("How the game ends")
    win.wait_for(timeout=8000)
    win.select_option("round_limit")
    rounds = page.locator(".s-top input[type=number]")
    assert rounds.input_value() == "12"
    page.wait_for_timeout(900)
    assert page.locator(".s-problem:visible").count() == 0
    rounds.click()
    rounds.fill("")
    page.keyboard.type("10", delay=60)  # and nothing else: the field keeps the cursor
    page.wait_for_timeout(1300)
    assert rounds.input_value() == "10" and page.evaluate("document.activeElement.value") == "10"
    page.get_by_role("button", name="Start", exact=True).click()
    page.wait_for_url("**/#/game/*", timeout=8000)
    game = page.url.rsplit("/", 1)[1].split("?")[0]
    seen = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id]", game)
    status, view, *_ = gweb.request("GET", f"/api/games/{game}", token=seen["host"] or seen["token"])
    assert view["settings"]["round_limit"] == 10 and view["settings"]["win_mode"] == "round_limit"
    assert_clean(gweb)


def test_the_bar_says_what_game_it_is(gweb):
    page = gweb.new_page((1280, 800))
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", gweb.admin_token)
    page.goto(f"{gweb.base_url.rstrip('/')}/#/new")
    page.reload()
    now = page.locator(".s-now")
    now.filter(has_text="4 players · 24 lands · last one standing wins · Black Death on · pacts on").wait_for(timeout=8000)
    page.get_by_label("How the game ends").select_option("round_limit")
    page.get_by_role("button", name="Small,").click()
    page.get_by_role("button", name="Add a seat").click()
    page.wait_for_timeout(300)
    assert now.inner_text().startswith("5 players · ") and "ends after 12 rounds" in now.inner_text()
    page.get_by_text("Pure strategy").click()
    page.wait_for_timeout(300)
    assert now.inner_text().endswith("pacts off")
    assert_clean(gweb)


def test_islands_fill_the_space_and_never_touch(gweb):
    from pactbreaker import settings, worldgen

    page = gweb.new_page((1280, 800))
    for lands, aspect in ((24, 1.8), (42, 1.8), (60, 1.8), (60, 0.8), (36, 5.0)):
        for _ in range(3):
            world = worldgen.generate(settings.make("standard", players=4, shape="islands", territories=lands)).to_dict()
            got = page.evaluate("""async ([lands, aspect]) => {
                const m = await import("/js/islands.js");
                const out = m.spreadIslands(lands, aspect);
                const circles = m.islandsOf(out).map((ids) => {
                    const p = ids.flatMap((i) => out[i].polygon), xs = p.map((q) => q[0]), ys = p.map((q) => q[1]);
                    const x = (Math.min(...xs) + Math.max(...xs)) / 2, y = (Math.min(...ys) + Math.max(...ys)) / 2;
                    return [x, y, Math.max(...p.map((q) => Math.hypot(q[0] - x, q[1] - y)))];
                });
                const wide = (list) => { const p = list.flatMap((t) => t.polygon), xs = p.map((q) => q[0]), ys = p.map((q) => q[1]);
                    return [Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)]; };
                const side = (t) => Math.hypot(t.polygon[1][0] - t.polygon[0][0], t.polygon[1][1] - t.polygon[0][1]);
                return { before: m.islandsOf(lands).length, circles, was: wide(lands), now: wide(out),
                    scales: out.map((t, i) => side(t) / side(lands[i])), same: out.every((t, i) => t.name === lands[i].name) };
            }""", [world["territories"], aspect])
            assert got["same"] and len(got["circles"]) == got["before"] >= 3
            assert max(got["scales"]) - min(got["scales"]) < 1e-6  # every island grows alike
            for i, (x, y, r) in enumerate(got["circles"]):
                for x2, y2, r2 in got["circles"][i + 1:]:
                    assert ((x - x2) ** 2 + (y - y2) ** 2) ** 0.5 > r + r2  # water between any two
            fit = lambda size: min(aspect / size[0], 1 / size[1])  # how large the whole is drawn
            assert got["scales"][0] * fit(got["now"]) >= fit(got["was"]) * 0.98, (lands, aspect)  # never smaller than before
    whole = worldgen.generate(settings.make("standard", players=4)).to_dict()["territories"]
    same = page.evaluate("""async (lands) => (await import("/js/islands.js")).spreadIslands(lands, 2) === lands""", whole)
    assert same  # one big land stays as it is


def test_place_all_without_a_land_places_them_and_can_be_undone(gweb):
    game = gweb.new_game([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "defender", "name": "Ben"}])
    page = open_game(gweb, game)
    place_all = page.get_by_role("button", name="Place all", exact=True)
    place_all.wait_for(timeout=15000)
    before = page.locator(".g-turn-title").inner_text()  # how many there are depends on who begins
    assert "armies left" in before
    place_all.click()
    page.get_by_role("button", name="Place armies", exact=True).wait_for(timeout=3000)
    assert "All went to " in page.locator(".g-advice").inner_text()
    page.get_by_role("button", name="Undo", exact=True).click()
    page.locator(".g-turn-title", has_text=before).wait_for(timeout=3000)
    assert_clean(gweb)


def test_your_own_lands_stand_out(gweb):
    game = gweb.new_game([{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "defender", "name": "Ben"}])
    page = open_game(gweb, game, viewport=(390, 844))
    page.locator(".pb-land.pb-pickable").first.wait_for(timeout=15000)
    fills = page.evaluate("""() => [...document.querySelectorAll('.pb-land')].map((n) =>
        [n.dataset.owner, Number(n.querySelector('.pb-land-shape').getAttribute('fill-opacity'))])""")
    mine = [f for owner, f in fills if owner == "0"]
    others = [f for owner, f in fills if owner != "0"]
    assert mine and others and min(mine) > 3 * max(others)
    assert page.locator(".g-player-short").first.inner_text() == "You"
    assert_clean(gweb)


def test_a_press_on_a_chance_chooses_the_land_it_belongs_to(gweb):
    """In a small land the label hangs over the border: a press on it used to choose the neighbour."""
    settings = quick_settings()
    settings.update(territories=36, regions=6)
    game = gweb.new_game(["person", "bot"], settings=settings)
    page = open_game(gweb, game, viewport=(390, 844))
    assert to_attack(page)
    state = next(record for record in gweb.httpd.games() if record.id == game["id"]).game.state
    for tid in range(len(state.owner)):  # every third land is mine and strong
        state.owner[tid], state.armies[tid] = (0, 9) if tid % 3 == 0 else (1, 2)
    page.reload()
    page.locator(".pb-badge:visible", has_text="%").nth(5).wait_for(timeout=8000)
    boxes = {}
    for badge in page.locator(".pb-badge:visible", has_text="%").all():
        boxes[int(badge.get_attribute("data-land"))] = badge.locator(".pb-badge-bg").bounding_box()
    pressed, wrong = 0, []
    for tid, box in boxes.items():
        for across, down in ((0.1, 0.85), (0.9, 0.85), (0.5, 0.9)):
            x, y = box["x"] + box["width"] * across, box["y"] + box["height"] * down
            if any(o["x"] <= x <= o["x"] + o["width"] and o["y"] <= y <= o["y"] + o["height"] for t, o in boxes.items() if t != tid):
                continue  # two labels lie over each other here
            page.evaluate("""([x, y]) => { const svg = document.querySelector('.pb-land').ownerSVGElement;
                for (const type of ['pointerdown', 'pointerup']) svg.dispatchEvent(new PointerEvent(type,
                    {clientX: x, clientY: y, pointerId: 7, pointerType: 'mouse', bubbles: true})); }""", [x, y])
            chosen = page.locator(".pb-land.pb-to").evaluate_all("els => els.map(el => Number(el.dataset.id))")
            pressed += 1
            if chosen != [tid]:
                wrong.append((tid, chosen))
            page.keyboard.press("Escape")
            break_out = page.get_by_role("button", name="Cancel", exact=True)
            if break_out.count():
                break_out.click()
    print("pressed", pressed, "wrong", len(wrong))
    assert pressed >= 10 and not wrong, (pressed, wrong)
    assert_clean(gweb)


def test_good_and_poor_chances_look_different(gweb):
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    assert to_attack(page)
    page.wait_for_timeout(500)
    labels = page.evaluate("""() => [...document.querySelectorAll('.pb-badge')].filter(el => el.style.display !== 'none'
        && el.textContent.includes('%')).map(el => [el.textContent, el.classList.contains('is-good'), el.classList.contains('is-poor')])""")
    assert labels
    for text, good, poor in labels:
        percent = float(text.strip("<>%"))
        assert (good, poor) == (percent >= 70, percent < 40), text
