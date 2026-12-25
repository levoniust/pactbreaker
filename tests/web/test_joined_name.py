"""Who joins with a code is called by the chosen name everywhere, and a link that cannot work says so."""

import pytest

from tests.web.test_game import gweb, open_game, quick_settings  # noqa: F401  (gweb is a fixture)


@pytest.mark.timeout(40)
def test_the_chosen_name_is_on_the_map_in_the_news_and_in_the_replay(gweb):
    game = gweb.new_game([{"kind": "person", "name": "Robin"}, {"kind": "person", "name": "Friend"}],
                         settings=quick_settings())
    host = game["host_token"]
    gweb.request("POST", f"/api/games/{game['id']}/free", {"seat": 1}, token=host)
    room = gweb.request("GET", f"/api/games/{game['id']}", token=host)[1]["room"]
    status, joined, _ = gweb.request("POST", f"/api/rooms/{room}/join", {"seat": 1, "name": "Hana"})
    assert status == 200, joined
    page = open_game(gweb, game)
    names = page.evaluate("""async (id) => {
      const {api} = await import('/js/api.js'); const v = await api.view(id);
      return [v.players.map(p => p.name), v.events.find(e => e.type === 'game_started').data.names]; }""", game["id"])
    assert names == [["Robin", "Hana"], ["Robin", "Hana"]]
    lands = page.locator(".pb-land").evaluate_all("els => els.map(el => el.getAttribute('aria-label'))")
    assert any(", Hana," in label for label in lands) and not any("Friend" in label for label in lands)
    assert "Friend" not in page.locator("body").inner_text()


@pytest.mark.timeout(40)
def test_only_a_link_to_this_computer_is_warned_about(gweb):
    page = open_game(gweb, gweb.new_game(["person", "bot"], settings=quick_settings()))
    told = page.evaluate("""async (hosts) => {
      const {linkWarning} = await import('/js/words.js'); return hosts.map(h => Boolean(linkWarning(h))); }""",
                         ["localhost", "127.0.0.1", "[::1]", "10.0.0.7", "play.example.org", "localhost.example.org"])
    assert told == [True, True, True, False, False, False]
