"""Fog of war on the play screen: a whole game with fog on the real server, one seat played by the test
and three bots, in a real page. Null is "not known", never 0: no text on the page ever contains null,
undefined or NaN; the numbers on the map are always those of the player's own view; a game without fog
looks as before. Screenshots at 1280x800 and 390x844.
"""

from __future__ import annotations

import time

import pytest

from pactbreaker.settings import make as make_settings

BAD_WORDS = ("null", "undefined", "NaN")


def _visible_enabled(page, name):
    locator = page.get_by_role("button", name=name)
    try:
        if locator.count() and locator.first.is_visible() and locator.first.is_enabled(timeout=400):  # it may be gone by now
            return locator.first
    except Exception:
        return None
    return None


def open_game(web, game, seat=0, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    entry = {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}
    page.evaluate(
        """async ([id, entry]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', 'instant');
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], entry],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def play_clicking(page, deadline=11.0):
    """Play the own seat by clicking only what the screen offers, until the game is over."""
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        try:
            if page.get_by_role("heading", name="Game over").count() and page.get_by_role("heading", name="Game over").first.is_visible():
                return True
        except Exception:
            pass
        for name in ("Place all on", "Place armies", "Attack", "Move armies", "No more attacks", "End turn"):
            button = _visible_enabled(page, name)
            if button:
                try:
                    button.click(timeout=1500)
                except Exception:
                    pass  # the screen re-renders between looking and clicking
                page.wait_for_timeout(120)
                break
        else:
            try:
                pickable = page.locator(".pb-land.pb-pickable")
                if pickable.count() and pickable.first.is_visible():
                    pickable.first.click(timeout=1000)
                    page.wait_for_timeout(100)
                    continue
            except Exception:
                pass
            page.wait_for_timeout(120)
    return False


def assert_clean_page(page):
    text = page.evaluate("document.body.innerText")
    for word in BAD_WORDS:
        assert word not in text, f"the page shows {word!r}: {text[:400]}"


def assert_clean(web, page):
    assert_clean_page(page)
    assert not web.console_errors, web.console_errors
    assert not web.page_errors, web.page_errors


def seat_view(web, game, seat=0):
    status, view, _headers = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, (status, view)
    return view


def assert_map_matches_view(web, game, page, seat=0):
    """Every number on the map is the one the seat's own view gives; null there is "unknown" here."""
    for _attempt in range(4):
        plan = page.get_by_role("button", name="Start over", exact=True)
        if plan.count() and plan.is_enabled():
            plan.click()  # armies planned but not placed yet are shown on the map as well
        view = seat_view(web, game, seat)
        expected = {entry["id"]: entry.get("armies") for entry in view.get("territories", [])}
        lands = page.locator(".pb-land").evaluate_all(
            "els => els.map(el => [Number(el.getAttribute('data-id')), el.getAttribute('data-armies'), el.classList.contains('pb-unknown')])")
        bad = []
        for land_id, shown, hidden in lands:
            want = expected.get(land_id)
            if want is None:
                if shown != "unknown" or not hidden:
                    bad.append((land_id, shown, hidden))
            elif shown != str(want) or hidden:
                bad.append((land_id, shown, want))
        if not bad:
            return
        # the page may lag a moment behind the server: wait, then look once more
        page.wait_for_timeout(400)
    assert not bad, f"map numbers differ from the seat's view: {bad[:8]}"


def assert_player_cards_match_view(web, game, page, seat=0):
    """A player card left out when any of its lands is not known: "at least N armies"."""
    view = seat_view(web, game, seat)
    for player in view.get("players", []):
        own = [entry for entry in view["territories"] if entry.get("owner") == player["seat"]]
        hidden = any(entry.get("armies") is None for entry in own)
        total = sum(entry["armies"] for entry in own if isinstance(entry.get("armies"), int))
        card = page.locator(f'.g-player.g-seat-{player["seat"]} .g-player-armies')
        if card.count() == 0:
            continue
        text = card.first.inner_text()
        if hidden:
            assert text.startswith("at least "), f"seat {player['seat']} has hidden lands but the card says {text!r}"
            assert str(total) in text, text
        else:
            assert text == f"{total} {'army' if total == 1 else 'armies'}", text


def fog_settings(**extra):
    settings = make_settings("quick").to_dict()
    settings.update({"fog": True, "players": 4, "round_limit": 2, **extra})
    return settings


def test_whole_fog_game_seat_and_bots(web):
    game = web.new_game(["person", "bot", "bot", "bot"], settings=fog_settings())
    page = open_game(web, game)
    # with fog the seat must really see unknown lands somewhere in this game
    saw_unknown = False
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        if page.locator(".pb-land.pb-unknown").count():
            saw_unknown = True
        assert_clean_page(page)
        assert_map_matches_view(web, game, page)
        if page.get_by_role("heading", name="Game over").count():
            break
        play_clicking(page, deadline=1.5)
    assert saw_unknown, "with fog of war no land was ever unknown"
    page.wait_for_timeout(400)
    assert_clean(web, page)
    assert_map_matches_view(web, game, page)
    assert_player_cards_match_view(web, game, page)


def test_fog_game_plays_to_the_end(web):
    game = web.new_game(["person", "bot", "bot", "bot"], settings=fog_settings())
    page = open_game(web, game)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if page.get_by_role("heading", name="Game over").count():
            break
        play_clicking(page, deadline=2.0)
        assert_clean(web, page)
    assert page.get_by_role("heading", name="Game over").count(), "the fog game did not finish"
    assert_clean_page(page)
    assert_map_matches_view(web, game, page)
    assert_player_cards_match_view(web, game, page)


@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)])
def test_fog_screenshots(web, viewport):
    settings = fog_settings(round_limit=6)
    game = web.new_game(["person", "bot", "bot", "bot"], settings=settings)
    page = open_game(web, game, viewport=viewport)
    page.evaluate(
        """async () => { const uiMod = await import('/js/ui.js'); uiMod.store.set('pactbreaker.game.pace', 'normal'); }""",
    )
    # let the game run until the map really shows a land whose numbers are not known
    start = time.monotonic()
    while time.monotonic() - start < 8.0:
        if page.locator(".pb-land.pb-unknown").count() and not page.get_by_role("heading", name="Game over").count():
            break
        play_clicking(page, deadline=1.0)
    page.wait_for_timeout(300)
    path = web.screenshot_page(page, f"fog-game-{viewport[0]}x{viewport[1]}")
    assert path.exists() and path.stat().st_size > 0
    assert_clean_page(page)


def test_board_js_takes_null_and_odd_numbers(web):
    """Odd inputs on the fog paths: null in and out, and no null/NaN/undefined in a sentence."""
    page = web.goto("/", viewport=(1280, 800))
    out = page.evaluate(
        """async () => {
      const { apply, describe, boardFromView } = await import('/js/board.js');
      const world = { name: "W", territories: [
        { id: 0, name: "A", region: 0, x: 0, y: 0, polygon: [] },
        { id: 1, name: "B", region: 0, x: 0, y: 0, polygon: [] } ],
        regions: [{ id: 0, name: "R", bonus: 1 }], edges: [[0, 1]], sea_edges: [] };
      const view = boardFromView({ world, players: [
          { seat: 0, name: "P0", alive: true }, { seat: 1, name: "P1", alive: true } ],
        territories: [
          { id: 0, owner: 0, armies: 2, reserved: 0 }, { id: 1, owner: 1, armies: null, reserved: 0 } ],
        phase: "attack", round: 1, turn: { seat: 0, phase: "attack", round: 1 }, winner: null, pacts: [], events: [] });
      const ev = (type, data) => ({ no: 2, round: 1, turn_no: 1, seat: 0, type, data });
      const out = { armies: view.armies };
      out.roll = apply(view, ev("roll", { from: 0, to: 1, attack: [5], defend: [4], attack_loss: null, defend_loss: null })).armies;
      out.moved = apply(view, ev("moved", { from: 0, to: 1, armies: null })).armies;
      const conquered = apply(view, ev("conquered", { from: 0, to: 1, armies: null, previous_owner: 1 }));
      out.conquered = [conquered.owner, conquered.armies];
      out.placed = apply(view, ev("placed", { placements: [{ territory: 0, armies: null }] })).armies;
      out.missing = apply(view, ev("placed", { placements: [{ territory: 0 }] })).armies;
      out.sentences = [
        describe(ev("moved", { from: 0, to: 1, armies: null }), view, {}),
        describe(ev("attack_ended", { from: 0, to: 1, lost: null, killed: 1, captured: false }), view, {}),
        describe(ev("black_death", { seat: 1, loss: null, territories: [] }), view, {}),
        describe(ev("final_plague", { round: 3, losses: { 0: 1, 1: null } }), view, {}),
        describe(ev("placed", { placements: [{ territory: 0, armies: null }] }), view, {}),
        describe(ev("armies_left", { seat: 0, territories: [] }), view, {}),
      ];
      return out;
    }""",
    )
    assert out["armies"] == [2, None], out
    assert out["roll"] == [None, None], out  # a redacted roll leaves both lands unknown
    assert out["moved"] == [None, None], out
    assert out["conquered"] == [[0, 0], [None, None]], out
    assert out["placed"] == [None, None], out
    assert out["missing"] == [2, None], out  # a missing number stays as it was
    for sentence in out["sentences"]:
        for word in BAD_WORDS:
            assert word not in sentence, sentence
        assert sentence, "a sentence vanished"


def test_fog_six_players_sixty_lands(web):
    settings = make_settings("standard").to_dict()
    settings.update({"fog": True, "players": 6, "territories": 60, "round_limit": 2})
    game = web.new_game(["person"] + ["bot"] * 5, settings=settings)
    page = open_game(web, game)
    play_clicking(page, deadline=3.0)
    page.wait_for_timeout(300)
    assert page.locator(".pb-land.pb-unknown").count() > 0, "60 lands with fog: some numbers stay unknown"
    assert_map_matches_view(web, game, page)
    assert_clean(web, page)


def test_game_without_fog_looks_as_before(web):
    settings = make_settings("quick").to_dict()
    settings.update({"players": 4, "round_limit": 1})
    game = web.new_game(["person", "bot", "bot", "bot"], settings=settings)
    page = open_game(web, game)
    play_clicking(page, deadline=3.0)
    page.wait_for_timeout(400)
    assert page.locator(".pb-land.pb-unknown").count() == 0, "without fog no land is unknown"
    assert_map_matches_view(web, game, page)
    assert_clean_page(page)
    # every land shows a number, never a question mark
    texts = page.evaluate("Array.from(document.querySelectorAll('.pb-land-army'), el => el.textContent)")
    assert texts and all("?" not in text for text in texts)