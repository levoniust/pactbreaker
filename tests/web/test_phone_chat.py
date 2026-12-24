"""On a phone the talk has the whole screen, with the writing box in sight, and the map is one tap away."""

from __future__ import annotations

from test_map_choices import gweb, open_game, page_game, to_attack  # noqa: F401  (fixtures)


def _inside(page, selector):
    box = page.locator(selector).first.bounding_box()
    return box is not None and box["y"] >= 0 and box["y"] + box["height"] <= page.viewport_size["height"]


def test_chat_fills_the_phone_and_the_map_calls_back(page_game):
    page, _game = page_game
    assert to_attack(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(300)
    assert _inside(page, ".g-main-btn")
    page.locator(".g-tab", has_text="Chat").click()
    page.wait_for_timeout(200)
    assert not page.locator(".g-mapwrap").is_visible() and not page.locator(".g-turn").is_visible()
    for part in ("textarea", ".c-offer-btn", ".c-composer"):
        assert _inside(page, f".g-chatwrap {part}"), part
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 2")
    page.locator(".c-offer-btn").click()
    page.wait_for_timeout(200)
    assert _inside(page, ".c-offer-panel button.primary"), "the button that sends the offer is in sight at once"
    page.get_by_role("button", name="Map: your turn").click()
    page.wait_for_timeout(200)
    assert page.locator(".g-mapwrap").is_visible() and _inside(page, ".g-main-btn")
    assert page.evaluate("scrollY") == 0


def test_old_advice_does_not_reach_the_next_stage(page_game):
    page, _game = page_game
    assert to_attack(page)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.locator(".g-advice, .g-region").first.wait_for(timeout=8000)  # the second when it would complete a region
    page.get_by_role("button", name="No more attacks", exact=True).click()
    page.get_by_text("Move armies once").wait_for(timeout=8000)
    assert page.locator(".g-advice").count() == 0


def test_who_i_read_is_who_i_write_to(page_game):
    page, _game = page_game
    assert to_attack(page)
    page.locator('.c-tab[data-tab^="seat:"]').nth(1).click()
    chosen = page.locator('.c-tab[aria-selected="true"]').get_attribute("data-tab").removeprefix("seat:")
    assert page.locator("#c-msg-to").input_value() == chosen
    page.locator('.c-tab[data-tab="all"]').click()
    assert page.locator("#c-msg-to").input_value() == "all"
    page.locator(f'.c-tab[data-tab="seat:{chosen}"]').click()
    page.locator(".c-offer-btn").click()
    assert page.locator("#c-offer-to").input_value() == chosen
