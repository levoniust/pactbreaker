"""Watch links on the page: the host offers them, a watcher only looks.

A watch link opens the game page as a watcher: the header says so, the
token leaves the address bar, and there is no turn panel, no field to
write in and no host button. Screenshots at desktop, tablet and phone size.
"""

from __future__ import annotations

from pactbreaker.settings import make as make_settings


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def quick_game(web):
    settings = make_settings("quick").to_dict()
    settings["players"] = 2
    return web.new_game(["person", "bot"], settings=settings)


def open_host(web, game, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, host]) => {
          const { tokens } = await import('/js/api.js');
          tokens.save(id, { host });
        }""",
        [game["id"], game["host_token"]],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def issue_watch_token(web, game):
    status, data, _headers = web.request(
        "POST", f"/api/games/{game['id']}/watch", body={}, token=game["host_token"])
    assert status == 200, data
    return data["watch_token"]


def test_host_options_offer_a_watch_link(web):
    game = quick_game(web)
    page = open_host(web, game)
    page.get_by_role("button", name="Options").click()
    page.get_by_role("button", name="Copy a link for watching").wait_for(timeout=5000)
    page.get_by_role("button", name="End the watch link").wait_for(timeout=5000)
    help_text = page.locator(".g-options").inner_text()
    assert "public talk" in help_text and "secret pacts" in help_text
    page.get_by_role("button", name="Copy a link for watching").click()
    page.wait_for_timeout(500)
    assert web.httpd.find(game["id"]).watch_hash, "copying did not make a watch link"
    page.get_by_role("button", name="End the watch link").click()
    page.wait_for_timeout(500)
    assert not web.httpd.find(game["id"]).watch_hash, "ending did not drop the watch link"
    assert_clean(web)


def test_watcher_page_at_three_sizes(web):
    game = quick_game(web)
    web.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])
    token = issue_watch_token(web, game)
    for viewport in ((1280, 800), (820, 1180), (390, 844)):
        page = web.new_page(viewport, path=None)
        page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
        page.wait_for_load_state("domcontentloaded")
        page.locator(".g-map svg").wait_for(timeout=10000)
        assert "You are watching" in page.locator(".g-header").inner_text()
        assert token not in page.url and "/watch/" not in page.url and page.url.endswith(game["id"]), \
            "the token stayed in the address bar"
        assert page.locator(".g-turn").is_hidden()
        for name in ("Place armies", "Attack", "Pause", "Stop", "Replace a player"):
            assert page.get_by_role("button", name=name).count() == 0, name
        assert page.locator("textarea").count() == 0
        page.locator(".c-composer").wait_for(state="attached", timeout=10000)
        assert "You are watching this game. You cannot write." in page.locator(".c-composer").text_content()
        stored = page.evaluate(
            """async (id) => (await import('/js/api.js')).tokens.forGame(id)?.watch""", game["id"])
        assert stored == token
        web.screenshot_page(page, f"watch-{viewport[0]}x{viewport[1]}")
    assert_clean(web)


def test_reload_keeps_watching(web):
    game = quick_game(web)
    token = issue_watch_token(web, game)
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    assert "You are watching" in page.locator(".g-header").inner_text()
    assert page.locator(".g-turn").is_hidden()
    assert_clean(web)


def test_a_bad_watch_link_opens_nothing(web):
    game = quick_game(web)
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{'0' * 64}")
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("heading", name="Could not open the game").wait_for(timeout=10000)
    assert page.locator(".g-map svg").count() == 0
    assert_clean(web)
