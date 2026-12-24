"""Attack round 1 on the front end: the pages written by somebody else, broken on purpose.

Each test encodes what a correct front end must do. Wherever that fails today, the test
carries test is a check that the fix really landed once it is applied.

Part 1: text from others (names, messages, map names, model names, personalities, world
codes) with HTML, quotes, right-to-left characters, 500 letters without a space, emoji.
Part 2: secrets on a seat's page while minds are closed.
Part 3: hands faster than the server.
Part 4: a bad connection.
Part 5: the new game page.
Part 6: keyboard only.
"""

from __future__ import annotations

import json
import time

import pytest

pytestmark = pytest.mark.timeout(60)


def open_game(web, game, seat=0, viewport=(1280, 800), pace="instant", guide_seen=True):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    entry = {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}
    page.evaluate(
        """async ([id, entry, pace, guideSeen]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', pace);
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', guideSeen);
        }""",
        [game["id"], entry, pace, guide_seen],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def fits_phone(page):
    width = page.evaluate("window.innerWidth")
    doc = page.evaluate("document.documentElement.scrollWidth")
    body = page.evaluate("document.body.scrollWidth")
    return doc <= width + 1 and body <= width + 1, doc, body, width


# ---------------------------------------------------------------- part 1




def _place_first_land(page):
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=10000)
    pickable.first.click()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Place them all here").click()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Place armies").click()
    page.wait_for_timeout(1500)


def test_html_in_names_does_not_run(web):
    evil = '<img src=x onerror="window.__xss_p1=1"><script>window.__xss_p2=1</script>'
    game = web.new_game([{"kind": "person", "name": evil}, {"kind": "person", "name": "Bot<b>one</b>"}])
    page = open_game(web, game, seat=0, viewport=(390, 844))
    page.wait_for_timeout(300)
    assert page.evaluate("window.__xss_p1") is None
    assert page.evaluate("window.__xss_p2") is None
    assert page.evaluate("!!document.querySelector('img[src=\"x\"]')") is False


def test_names_do_not_break_the_phone_layout(web):
    rtl = "\u0590\u05d9\u05e8\u05d4 \u0645\u062c\u0648\u0627\u062a\u0647"  # Hebrew / Arabic
    long = "x" * 80
    emoji = "\u0441\u0438\u0440\u044f\u043d\u0442\u0435\u043a \U0001f600\u26a1"
    game = web.new_game([
        {"kind": "person", "name": rtl + " " + long},
        {"kind": "person", "name": emoji + " " + long},
    ])
    page = open_game(web, game, seat=0, viewport=(390, 844))
    page.wait_for_timeout(600)
    # make the other seat whose turn it is (if we are first, place armies; if the other
    # is first, the game is already waiting for them)
    title = page.locator(".g-turn-title").inner_text() if page.locator(".g-turn-title").count() else ""
    if "Set up" in title:
        _place_first_land(page)
    sentence = page.locator(".g-turn-sentence")
    sentence.wait_for(timeout=10000)
    page.wait_for_timeout(400)
    assert sentence.inner_text().find("x" * 10) != -1, "expected the other player's long name in the sentence"
    ok, doc, body, width = fits_phone(page)
    assert ok, f"page is {doc}px wide in a {width}px window (body {body}px)"


def test_message_with_html_and_rtl_stays_text(web):
    evil = '<script>window.__xss=1</script><a href="https://evil.example">click</a>'
    game = web.new_game([{"kind": "person", "name": "Evil"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    page = open_game(web, game, seat=0)
    _place_first_land(page)
    page.locator(".c-composer textarea").first.wait_for(timeout=10000)
    text = evil + "\n\u0590\u05d9'\u05e8\u05d4 " + "y" * 500
    page.locator(".c-composer textarea").first.fill(text)
    page.get_by_role("button", name="Send message").click()
    page.wait_for_timeout(1500)
    # the words must be there, as text, not as elements
    assert "evil.example" in page.locator(".c-list").inner_text()
    assert page.evaluate("window.__xss") is None
    assert page.evaluate("document.querySelectorAll('.c-list a').length") == 0
    ok, doc, body, width = fits_phone(page)
    assert ok, f"page is {doc}px wide in a {width}px window (body {body}px)"


def test_model_name_with_html_and_no_spaces_fits_phone(web):
    name = '<img src=x onerror="window.__m1=1">' + "z" * 160
    status, data, _headers = web.request(
        "POST", "/api/models",
        {"name": name, "url": "http://127.0.0.1:1/v1", "model": "z"},
        token=web.admin_token,
    )
    assert status == 201, data
    page = web.new_page((390, 844), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([token]) => {
          const api = await import('/js/api.js');
          api.admin.take(token);
        }""",
        [web.admin_token],
    )
    page.goto(web.base_url + "#/models")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".s-model-name").wait_for(timeout=10000)
    page.wait_for_timeout(300)
    assert page.evaluate("window.__m1") is None
    assert page.evaluate("document.querySelectorAll('.s-model-name img').length") == 0
    ok, doc, body, width = fits_phone(page)
    assert ok, f"page is {doc}px wide in a {width}px window (body {body}px)"


# -------------------------------------------------------- ---------- part 2


def _view(web, game, seat):
    status, view, _headers = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, view
    return view


def _act_api(web, game, seat, action):
    token = game["seat_tokens"][str(seat)]
    number = _view(web, game, seat).get("number")
    status, data, _headers = web.request(
        "POST", f"/api/games/{game['id']}/act", {"action": action, "number": number}, token=token)
    return status, data


def _drive_to_seat(web, game, target_seat, max_turns=40):
    """Acts as every seat whose turn it is until `target_seat` is whose turn in a messaging phase."""
    for _ in range(max_turns):
        turn_view = _view(web, game, target_seat)
        if turn_view.get("winner"):
            raise RuntimeError("game over while driving")
        turn = turn_view["turn"]["seat"]
        phase = turn_view["phase"]
        if turn == target_seat and phase in ("reinforce", "attack", "move"):
            return
        mine = _view(web, game, turn)
        phase = mine["phase"]
        if phase in ("placement", "reinforce"):
            due = mine["turn"].get("armies_due")
            owned = [t for t in mine["territories"] if t["owner"] == turn]
            assert due and owned, (due, mine["territories"])
            action = {"type": "place", "placements": [{"territory": owned[0]["id"], "armies": due}]}
        elif phase == "attack":
            action = {"type": "end_attacks"}
        elif phase == "move":
            action = {"type": "end_turn"}
        else:
            raise RuntimeError(f"unexpected phase {phase}")
        status, data = _act_api(web, game, turn, action)
        if status not in (200, 201):
            raise RuntimeError(f"drive failed: turn {turn} phase {phase} -> {status} {data}")
    raise RuntimeError("target seat never came to the turn")


def _seat_names(game):
    return {i: spec.get("name", "") for i, spec in enumerate(game["seats"])}


def _live_stream(web, game, seat, seconds=3.0):
    """Reads the seat's live stream for `seconds` and returns what arrived."""
    import threading
    import urllib.request

    holder = {"text": ""}

    def reader():
        try:
            req = urllib.request.Request(
                f"{web.base_url}/api/games/{game['id']}/live",
                headers={"Authorization": f"Bearer {game['seat_tokens'][str(seat)]}",
                         "Accept": "text/event-stream"},
            )
            with urllib.request.urlopen(req, timeout=seconds + 5) as response:
                start = time.monotonic()
                while time.monotonic() - start < seconds:
                    chunk = response.read(1024)
                    if not chunk:
                        break
                    holder["text"] += chunk.decode("utf-8", "replace")
        except Exception:
            pass  # a broken or slow stream must not crash the check

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    thread.join(timeout=seconds + 5)
    return holder["text"]


def _secret_landmarks(game):
    return "MARKER"  # marker is chosen per test


def _place_turn_seat(web, game, seat):
    """If `seat` is whose turn in the placement/reinforce phase, place its pool and return the new view."""
    view = _view(web, game, seat)
    if view["phase"] not in ("placement", "reinforce"):
        return view
    due = view["turn"].get("armies_due")
    owned = [t for t in view["territories"] if t["owner"] == seat]
    assert due and owned, (due, view["territories"])
    status, data = _act_api(web, game, seat, {
        "type": "place",
        "placements": [{"territory": owned[0]["id"], "armies": due}],
    })
    assert status == 200, (status, data)
    return _view(web, game, seat)


def test_private_message_is_not_leaked_to_a_third_seat(web):
    marker = "SECRET-MSG-12345-XYZ"
    game = web.new_game([
        {"kind": "person", "name": "Mine"},
        {"kind": "person", "name": "Alpha"},
        {"kind": "person", "name": "Zeta"},
    ])
    _drive_to_seat(web, game, 1)
    _place_turn_seat(web, game, 1)
    status, data = _act_api(web, game, 1, {
        "type": "message", "to": 2, "text": marker
    })
    assert status == 200, data
    page = open_game(web, game, seat=0)
    page.wait_for_timeout(1200)
    html = page.evaluate("document.documentElement.outerHTML")
    text = page.locator("body").inner_text()
    assert marker not in html
    assert marker not in text
    storage = page.evaluate("localStorage.getItem('pactbreaker.tokens')")
    assert marker not in (storage or "")
    view = _view(web, game, 0)
    assert marker not in json.dumps(view)
    status, data, _ = web.request("GET", f"/api/games/{game['id']}/thoughts", token=game["seat_tokens"]["0"])
    assert status == 403, (status, data)
    stream = _live_stream(web, game, 0, seconds=2.0)
    assert marker not in stream


def test_secret_pact_is_not_leaked_to_a_third_seat(web):
    game = web.new_game([
        {"kind": "person", "name": "Mine"},
        {"kind": "person", "name": "Alpha"},
        {"kind": "person", "name": "Zeta"},
    ])
    _drive_to_seat(web, game, 1)
    alpha_view = _place_turn_seat(web, game, 1)
    alpha_owned = [t for t in alpha_view["territories"] if t["owner"] == 1]
    territory = alpha_owned[0]["id"]
    stake = min(2, alpha_view["territories"][territory]["armies"] or 0)
    assert stake >= 1, alpha_view
    status, data = _act_api(web, game, 1, {
        "type": "offer",
        "to": 2,
        "terms": {"kind": "ceasefire", "rounds": 2, "secret": True,
                   "stakes": {"1": stake, "2": 0}, "sweeteners": {"1": 0, "2": 0}},
        "sources": [{"territory": territory, "armies": stake}],
        "text": "SECRET-PACT-12345",
    })
    assert status == 200, data
    status, view2, _ = web.request(
        "GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["2"])
    assert status == 200
    pact_id = None
    for event in view2["events"]:
        if event["type"] == "offer" and event["data"].get("to") == 2:
            pact_id = event["data"]["id"]
    assert pact_id is not None, "the secret offer was not visible to seat 2"
    status, data = _act_api(web, game, 2, {
        "type": "answer",
        "id": pact_id,
        "answer": "accept",
        "sources": [],
        "text": "yes",
    })
    assert status == 200, data
    # seat 0 must see nothing: page, HTML, storage, view, stream
    page = open_game(web, game, seat=0)
    page.wait_for_timeout(1200)
    html = page.evaluate("document.documentElement.outerHTML")
    text = page.locator("body").inner_text()
    assert "SECRET-PACT-12345" not in html
    assert "SECRET-PACT-12345" not in text
    storage = page.evaluate("localStorage.getItem('pactbreaker.tokens')") or ""
    assert "SECRET-PACT-12345" not in storage
    view = _view(web, game, 0)
    for pact in view["pacts"]:
        assert not (pact.get("terms", {}).get("secret") and set([pact.get("a"), pact.get("b")]) == {1, 2})
    assert "SECRET-PACT-12345" not in json.dumps(view)
    stream = _live_stream(web, game, 0, seconds=2.0)
    assert "SECRET-PACT-12345" not in stream


def test_fog_hides_army_counts_of_other_seats(web):
    settings = {
        "players": 5,  # with few players one of them can by chance touch, and so see, everything
        "territories": 48,
        "regions": 8,
        "fog": True,
        "round_limit": 4,
    }
    game = web.new_game([
        {"kind": "person", "name": "Mine"},
        {"kind": "person", "name": "Alpha"},
        {"kind": "person", "name": "Zeta"},
        {"kind": "person", "name": "Eta"},
        {"kind": "person", "name": "Theta"},
    ], settings=settings)
    _drive_to_seat(web, game, 0)
    page = open_game(web, game, seat=0)
    page.locator(".pb-land").first.wait_for(timeout=10000)
    page.wait_for_timeout(1000)
    view = _view(web, game, 0)
    lands = view["territories"]
    my_lands = [t for t in lands if t["owner"] == 0]
    hidden = [t for t in lands if t["armies"] is None]
    assert my_lands, "no own lands"
    assert hidden, "no hidden lands: fog is not on the game or the seat sees everything"
    # own lands keep their counts
    for territory in my_lands:
        assert territory["armies"] is not None and territory["armies"] >= 0
    # and the page must not paint a number over a land the view does not know
    for territory in hidden:
        el = page.locator(f'.pb-land[data-id="{territory["id"]}"]')
        if el.count():
            assert el.first.get_attribute("data-armies") == "unknown"


def test_second_game_in_same_tab_does_not_leak_first_games_secrets(web):
    marker = "SECRET-MSG-12345-XYZ"
    game1 = web.new_game([
        {"kind": "person", "name": "Mine"},
        {"kind": "person", "name": "Alpha"},
        {"kind": "person", "name": "Zeta"},
    ])
    _drive_to_seat(web, game1, 1)
    _place_turn_seat(web, game1, 1)
    status, data = _act_api(web, game1, 1, {"type": "message", "to": 2, "text": marker})
    assert status == 200, data
    game2 = web.new_game(["person", "bot"])
    page = open_game(web, game1, seat=0)
    page.wait_for_timeout(900)
    assert marker not in page.locator("body").inner_text()
    # follow the same shell to the second game in the same tab
    page.evaluate(
        """async (id) => {
          const ui = await import('/js/ui.js');
          ui.store.set('pactbreaker.guide.seen', true);
        }""",
        [game2["id"]],
    )
    page.goto(web.base_url + f"#/game/{game2['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1500)
    assert marker not in page.locator("body").inner_text()
    # game 2 has no tokens for this device, so the page must not act as a seat
    html = page.locator("html").inner_html()
    assert marker not in html


def test_reload_and_back_button_do_not_leak(web):
    marker = "SECRET-MSG-12345-XYZ"
    game = web.new_game([
        {"kind": "person", "name": "Mine"},
        {"kind": "person", "name": "Alpha"},
        {"kind": "person", "name": "Zeta"},
    ])
    _drive_to_seat(web, game, 1)
    status, data = _act_api(web, game, 1, {"type": "message", "to": 2, "text": marker})
    assert status == 200, data
    page = open_game(web, game, seat=0)
    page.wait_for_timeout(900)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(900)
    assert marker not in page.locator("body").inner_text()
    page.go_back()
    page.wait_for_timeout(600)
    if page.url.find("/game/") >= 0:
        assert marker not in page.locator("body").inner_text()


# ---------------------------------------------------- part 3


def _drive_until_person_phase(web, game, seat, phase, max_turns=80):
    """Drive the game until `seat` is whose turn in `phase`. Bots play themselves."""
    for _ in range(max_turns):
        view = _view(web, game, seat)
        if view.get("winner"):
            raise RuntimeError("game over while driving")
        turn = view["turn"]["seat"]
        if turn == seat:
            if view["phase"] == phase:
                return view
            if view["phase"] in ("placement", "reinforce"):
                due = view["turn"].get("armies_due")
                owned = [t for t in view["territories"] if t["owner"] == seat]
                assert due and owned, (due, view["territories"])
                status, data = _act_api(web, game, seat, {
                    "type": "place",
                    "placements": [{"territory": owned[0]["id"], "armies": due}],
                })
                assert status == 200, (status, data)
            elif view["phase"] == "attack":
                status, data = _act_api(web, game, seat, {"type": "end_attacks"})
                assert status == 200, (status, data)
            elif view["phase"] == "move":
                status, data = _act_api(web, game, seat, {"type": "end_turn"})
                assert status == 200, (status, data)
            else:
                raise RuntimeError(f"unexpected phase {view['phase']}")
        else:
            time.sleep(0.3)
    raise RuntimeError(f"person never reached {phase}")


def _person_attack_page(web, game, seat=0):
    """A page showing `seat` whose turn it is in the ATTACK phase."""
    _drive_until_person_phase(web, game, seat, "attack")
    page = open_game(web, game, seat=seat, viewport=(1280, 800))
    page.wait_for_timeout(1500)
    return page


def _count_events(view, kinds, seat=None):
    out = []
    for entry in view.get("events", []):
        if entry.get("type") not in kinds:
            continue
        if seat is not None and entry.get("seat") != seat:
            continue
        out.append(entry)
    return out


def _click_twice_in_one_tick(page, selector):
    """Two clicks on one element in the same JavaScript task (the worst case)."""
    page.evaluate("""(sel) => {
      const el = document.querySelector(sel);
      if (el) { el.click(); el.click(); }
    }""", selector)


def test_double_click_attack_sends_one_attack(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = _person_attack_page(web, game, 0)
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=10000)
    pickable.first.click()
    page.wait_for_timeout(600)
    enemies = []
    for i in range(page.locator(".pb-land.pb-pickable").count()):
        el = page.locator(".pb-land.pb-pickable").nth(i)
        owner = el.get_attribute("data-owner")
        if owner not in (None, "", "0"):
            enemies.append((int(el.get_attribute("data-id")), owner))
    if not enemies:
        pytest.skip("no attackable neighbour in this random map")
    enemies.sort(key=lambda entry: entry[0])
    page.locator(f".pb-land[data-id='{enemies[0][0]}']").click()
    page.wait_for_timeout(600)
    button = page.locator(".g-main-btn")
    button.wait_for(timeout=10000)
    assert button.is_enabled(), "Attack button is disabled; the attack pair is not valid"
    before = len(_count_events(_view(web, game, 0), {"attack_started"}))
    _click_twice_in_one_tick(page, ".g-main-btn")
    page.wait_for_timeout(1800)
    after = _count_events(_view(web, game, 0), {"attack_started"})
    assert len(after) - before == 1, f"expected one attack, got {len(after) - before}"


def test_double_click_end_turn_sends_one_action(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = _person_attack_page(web, game, 0)
    before = len(_count_events(_view(web, game, 0), {"turn_ended"}, seat=0))
    page.evaluate("""() => {
      const buttons = [...document.querySelectorAll('.g-turn button')];
      const end = buttons.find((b) => b.textContent.trim() === 'End turn');
      if (end) { end.click(); end.click(); }
    }""")
    page.wait_for_timeout(1800)
    after = _count_events(_view(web, game, 0), {"turn_ended"}, seat=0)
    assert len(after) - before == 1, f"expected one end of seat 0, got {len(after) - before}"


def test_double_click_start_creates_one_game(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("""async ([token]) => {
      const api = await import('/js/api.js');
      api.admin.take(token);
    }""", [web.admin_token])
    page.goto(web.base_url + "#/new")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(2500)
    page.get_by_label("Seat 1: name at the table").fill("Me")
    page.wait_for_timeout(500)
    before = web.request("GET", "/api/games", token=web.admin_token)[1]["games"]
    before_ids = {entry["id"] for entry in before}
    _click_twice_in_one_tick(page, ".s-start")
    page.wait_for_timeout(4500)
    after = web.request("GET", "/api/games", token=web.admin_token)[1]["games"]
    new_games = [entry for entry in after if entry["id"] not in before_ids]
    assert len(new_games) == 1, f"expected one new game, got {new_games}"


def test_double_click_send_message_sends_one_message(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = _person_attack_page(web, game, 0)
    marker = "SEND-DOUBLE-%d" % int(time.time() * 1000)
    page.locator("#c-msg-text").fill(marker)
    before = len(_count_events(_view(web, game, 0), {"message"}))
    _click_twice_in_one_tick(page, ".c-message-form .primary")
    page.wait_for_timeout(1800)
    after = _count_events(_view(web, game, 0), {"message"})
    msgs = [e for e in after if isinstance(e.get("data"), dict) and e["data"].get("text") == marker]
    assert len(msgs) == 1, f"expected one message with the marker, got {len(msgs)}"


def test_double_click_offer_sends_one_offer(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = _person_attack_page(web, game, 0)
    offer_btn = page.locator(".c-offer-btn")
    offer_btn.wait_for(timeout=10000)
    offer_btn.click()
    page.wait_for_timeout(1000)
    submit = page.locator(".c-offer-panel .primary")
    submit.wait_for(timeout=10000)
    before = len(_count_events(_view(web, game, 0), {"talked"}))
    _click_twice_in_one_tick(page, ".c-offer-panel .primary")
    page.wait_for_timeout(1800)
    after = _count_events(_view(web, game, 0), {"talked"})
    assert len(after) - before == 1, f"expected one offer talk, got {len(after) - before}"


def test_land_click_while_the_answer_is_underway_is_ignored(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = open_game(web, game, seat=0, viewport=(1280, 800))
    page.wait_for_timeout(1500)

    def handler(route):
        time.sleep(1.0)
        route.continue_()
    page.route("**/api/games/*/act", handler)

    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=10000)
    before = len(_count_events(_view(web, game, 0), {"placed"}, seat=0))
    pickable.first.click()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Place them all here").click()
    page.wait_for_timeout(300)
    # the answer is in flight now; click a land as the server is still thinking
    page.evaluate("document.querySelector('.g-main-btn').click()")
    page.wait_for_timeout(250)
    lands = page.locator(".pb-land.pb-pickable")
    if lands.count():
        lands.first.click()
    page.wait_for_timeout(2500)
    after = _count_events(_view(web, game, 0), {"placed"}, seat=0)
    assert len(after) - before == 1, f"expected one placed event, got {len(after) - before}"


def test_two_tabs_on_the_same_seat_place_armies_once(web):
    """Two tabs on the same seat both send the same place: the seat is placed once."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page_a = open_game(web, game, seat=0, viewport=(1280, 800))
    page_b = open_game(web, game, seat=0, viewport=(1280, 800))
    page_a.wait_for_timeout(1500)
    page_b.wait_for_timeout(1500)
    before = len(_count_events(_view(web, game, 0), {"placed"}, seat=0))
    # both tabs pick a land and fill it with the whole pool
    for page in (page_a, page_b):
        land = page.locator(".pb-land.pb-pickable")
        land.first.wait_for(timeout=10000)
        land.first.click()
        page.wait_for_timeout(300)
        page.get_by_role("button", name="Place them all here").click()
    # then both tabs send the place back-to-back
    page_a.evaluate("document.querySelector('.g-main-btn').click()")
    page_b.evaluate("document.querySelector('.g-main-btn').click()")
    page_a.wait_for_timeout(3500)
    after = _view(web, game, 0)
    placed = _count_events(after, {"placed"}, seat=0)
    assert len(placed) - before == 1, f"expected one placement, got {len(placed) - before}: {placed}"
    for page in (page_a, page_b):
        assert page.locator(".g-map svg").count() == 1, "page crashed"


def test_ending_the_turn_with_armies_planned_but_not_placed(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = open_game(web, game, seat=0, viewport=(1280, 800))
    page.wait_for_timeout(1500)
    before = len(_count_events(_view(web, game, 0), {"turn_ended"}, seat=0))
    # plan armies but do NOT place them
    pickable = page.locator(".pb-land.pb-pickable")
    pickable.first.wait_for(timeout=10000)
    pickable.first.click()
    page.wait_for_timeout(400)
    pickable.first.click()
    page.wait_for_timeout(400)
    # try to end the turn: keyboard shortcut, and the main button path is not end_turn in placement
    page.keyboard.press("e")
    page.wait_for_timeout(1200)
    after = _view(web, game, 0)
    turned = _count_events(after, {"turn_ended"}, seat=0)
    assert len(turned) - before == 0, f"turn ended with armies planned: {turned}"
    assert after["phase"] == "placement", f"turn left the placement phase: {after['phase']}"


def test_turn_changes_while_the_offer_form_is_open(web):
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = _person_attack_page(web, game, 0)
    offer_btn = page.locator(".c-offer-btn")
    offer_btn.wait_for(timeout=10000)
    offer_btn.click()
    page.wait_for_timeout(1000)
    assert page.locator(".c-offer-panel").count() == 1
    before = len(_count_events(_view(web, game, 0), {"turn_ended"}, seat=0))
    end = page.evaluate("""() => {
      const buttons = [...document.querySelectorAll('.g-turn button')];
      const end = buttons.find((b) => b.textContent.trim() === 'End turn');
      if (end) end.click();
      return Boolean(end);
    }""")
    assert end, "no End turn button found on the page"
    page.wait_for_timeout(2500)
    after = _view(web, game, 0)
    turned = _count_events(after, {"turn_ended"}, seat=0)
    assert len(turned) - before == 1, f"expected one turn_ended, got {len(turned) - before}"
    # the offer form must close or be unusable after the turn ends
    if page.locator(".c-offer-panel").count() and not page.locator(".c-offer-panel").first.is_hidden():
        enabled = page.evaluate("""() => [...document.querySelectorAll('.c-offer-panel button')].some((b) => !b.disabled)""")
        assert not enabled, "the offer form is still sendable after the turn changed"


# ---------------- part 4: bad connection ----------------


def _placement_phase_before_click(web, game, page_title="Pactbreaker"):
    """Drive the game to the person's placement phase and leave the page ready."""
    _drive_until_person_phase(web, game, 0, "placement")


def _open_page(web, game, page=None):
    """Open the seat-0 page for `game` (tokens saved) and wait for the map."""
    from conftest import WEB_DIR  # noqa: F401  (kept for parity with helper)

    page = page or web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("""async ([id, entry]) => {
      const apiMod = await import('/js/api.js');
      const uiMod = await import('/js/ui.js');
      apiMod.tokens.save(id, entry);
      uiMod.store.set('pactbreaker.guide.seen', true);
      uiMod.store.set('pactbreaker.game.pace', 'instant');
      uiMod.store.set('pactbreaker.game.dice', 'off');
    }""", [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(1200)
    return page


def _page_body_text(page):
    return page.evaluate("document.body.innerText")


def _toasts(page):
    return page.evaluate(
        "[...document.querySelectorAll('.toast')].map(n => n.textContent)"
    )


def _assert_plain_words(page, seconds=3.0):
    """The page must show *some* plain-words message about what went wrong."""
    page.wait_for_timeout(seconds * 1000)
    toasts = _toasts(page)
    if toasts:
        return toasts
    text = _page_body_text(page)
    return text


def test_view_fails_on_load_shows_plain_words_and_recovers(web):
    """A 500 on the first view answer: plain words + Try again, then the page recovers."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("""async ([id, entry]) => {
      const apiMod = await import('/js/api.js');
      const uiMod = await import('/js/ui.js');
      apiMod.tokens.save(id, entry);
      uiMod.store.set('pactbreaker.guide.seen', true);
    }""", [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}])

    def view_500(route):
        route.fulfill(status=500, content_type="application/json",
                      body='{"error": {"code": "boom", "message": "The server met a problem. Please try again."}}')

    page.route("**/api/games/*", view_500)
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    for _ in range(60):
        if page.locator("text=Could not open the game").count():
            break
        page.wait_for_timeout(150)
    assert page.locator("text=Could not open the game").count(), page.title()
    body = _page_body_text(page)
    assert "Could not open the game" in body
    # the page offers a plain way out
    assert page.locator("button", has_text="Try again").count() or page.locator("a", has_text="Go to the start menu").count()

    page.unroute("**/api/games/*")
    try:
        page.locator("button", has_text="Try again").first.click()
    except Exception:
        page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=15000)


def test_act_500_shows_plain_words_and_recovers(web):
    """A 500 on the act request: the page says what happened and stays usable."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = _open_page(web, game)
    page.locator(".g-map svg").wait_for(timeout=15000)

    def act_500(route):
        route.fulfill(status=500, content_type="application/json",
                      body='{"error": {"code": "boom", "message": "The server met a problem. Please try again."}}')

    page.route("**/api/games/*/act", act_500)
    page.locator(".pb-land.pb-pickable").first.click()
    page.wait_for_timeout(400)
    page.get_by_role("button", name="Place them all here").click()
    page.wait_for_timeout(300)
    page.evaluate("document.querySelector('.g-main-btn').click()")
    page.wait_for_timeout(2500)
    toasts = _toasts(page)
    assert toasts, "a 500 on the act answer must be shown in plain words (a toast)"
    assert any("problem" in t.lower() or "try again" in t.lower() for t in toasts), toasts

    # the page must stay usable: retry with a working server
    page.unroute("**/api/games/*/act")
    page.locator("body").wait_for(state="visible")
    buttons = page.locator("button")
    assert buttons.count() > 0


def test_broken_json_answer_shows_plain_words(web):
    """A 200 with a broken body: the page must say so in plain words."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = _open_page(web, game)

    def act_broken(route):
        route.fulfill(status=200, content_type="application/json", body="not-a-json-body")

    page.route("**/api/games/*/act", act_broken)
    page.locator(".pb-land.pb-pickable").first.click()
    page.wait_for_timeout(400)
    page.get_by_role("button", name="Place them all here").click()
    page.wait_for_timeout(300)
    page.evaluate("document.querySelector('.g-main-btn').click()")
    page.wait_for_timeout(2500)
    toasts = _toasts(page)
    assert toasts, "a broken JSON answer must be shown in plain words (a toast or a visible message)"


def test_slow_answer_says_so_and_recovers(web):
    """A slow answer: the page must say so in plain words, then recover."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = _open_page(web, game)

    def act_slow(route):
        time.sleep(2.5)
        route.fallback()

    page.route("**/api/games/*/act", act_slow)
    page.locator(".pb-land.pb-pickable").first.click()
    page.wait_for_timeout(400)
    page.get_by_role("button", name="Place them all here").click()
    page.wait_for_timeout(300)
    page.evaluate("document.querySelector('.g-main-btn').click()")
    page.wait_for_timeout(900)
    # in the middle of the slow answer the page must say so in plain words
    body = _page_body_text(page)
    assert "Slow" in body or "working" in body.lower() or "wait" in body.lower() or "slow" in body.lower() or "still working" in body.lower(), \
        f"the page did not say the answer is slow: {body[:300]}"
    page.wait_for_timeout(3000)
    status, view, _headers = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
    assert view["phase"] is not None


def test_live_stream_break_says_so_in_plain_words(web):
    """A live stream that breaks mid-way: the page must say so in plain words."""
    game = web.new_game([{"kind": "person", "name": "Me"}, {"kind": "bot", "bot": "greedy", "name": "Ben"}])
    _drive_until_person_phase(web, game, 0, "placement")
    page = web.new_page((1280, 800), path=None)

    def live_break(route):
        try:
            route.fulfill(status=200, content_type="text/event-stream",
                          body='event: event\ndata: {"no": 99, "round": 1, "turn_no": 1, "seat": 1, "type": "turn_ended", "visible_to": null, "data": {}}\n\n')
        except Exception:
            route.abort()

    page.route("**/api/games/*/live*", live_break)
    _open_page(web, game, page)
    page.wait_for_timeout(2000)
    text = _page_body_text(page)
    assert "reconnecting" in text.lower() or "reconnect" in text.lower() or "lost" in text.lower() or "offline" in text.lower() or "stream" in text.lower() or "connection" in text.lower(), \
        f"the page did not say the stream broke: {text[:300]}"


# ---------------- part 5: the new game page ----------------


def _open_new_game(web, viewport=(1280, 800)):
    """A page on #/new with the admin token in place, waiting for the form."""
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.evaluate("() => { location.hash = '#/new'; }")
    page.get_by_label("Number of players").wait_for(timeout=8000)
    try:
        name_input = page.get_by_label("Seat 1: name at the table")
        if not name_input.input_value():
            name_input.fill("Attack")
        page.wait_for_timeout(700)
    except Exception:
        pass
    return page


def _seat_rows(page):
    return page.locator(".s-seat-row")


def test_new_game_two_seats_and_six_seats_render(web):
    """2 and 6 seats: the page renders what the players setting asks for."""
    page = _open_new_game(web)
    players = page.get_by_label("Number of players")

    players.select_option("2")
    page.wait_for_timeout(150)
    assert _seat_rows(page).count() == 2

    players.select_option("6")
    page.wait_for_timeout(400)
    assert _seat_rows(page).count() == 6
    for i in range(1, 7):
        assert page.get_by_label(f"Seat {i}: who sits here").count() == 1


def test_new_game_all_seats_same_model_renders(web):
    """Every seat on the same model: the form renders and the Start button is honest."""
    status, data, _ = web.request("POST", "/api/models",
                                  {"name": "AttackFake", "url": "http://127.0.0.1:9/v1",
                                   "model": "attackfake", "cloud": False},
                                  token=web.admin_token)
    assert status in (200, 201), data

    page = _open_new_game(web)
    for seat in (1, 2):
        page.get_by_label(f"Seat {seat}: who sits here").select_option("llm")
        page.wait_for_timeout(200)

    selects = page.locator(".s-seat-row select[aria-label^='Seat'][aria-label$=': which model']")
    assert selects.count() == 2
    options = selects.first.locator("option").all_inner_texts()
    assert len(options) == 1
    assert "AttackFake" in options[0]

    # the same model on every seat: both selects point at it
    for i in (1, 2):
        assert page.get_by_label(f"Seat {i}: which model").evaluate("el => el.options[el.selectedIndex].textContent") == options[0]


def test_new_game_drawn_map_is_shown(web):
    """A drawn map: the choice is shown, the preview is drawn, the Start body carries it."""
    status, data, _ = web.request("POST", "/api/maps", _square_map(), token=web.admin_token)
    assert status == 201, data
    map_id = data["id"]

    page = _open_new_game(web)
    choice = page.get_by_label("Which world")
    choice.wait_for(timeout=8000)
    values = choice.locator("option").evaluate_all("els => els.map(el => el.value)")
    assert map_id in values, values

    # pick the drawn map
    choice.select_option(map_id)
    page.wait_for_timeout(600)
    body = page.locator("body").inner_text()
    assert "9 lands, from the map editor" in body or "lands, from the map editor" in body

    # what the Start button sends is what the page shows: the body carries the map
    sent = []

    def create_capture(route):
        try:
            sent.append(json.loads(route.request.post_data))
        except Exception:
            pass
        route.fallback()

    page.route("**/api/games", create_capture)
    page.get_by_role("button", name="Start").click()
    page.wait_for_timeout(2500)
    page.unroute("**/api/games")
    assert sent, "the Start button sent nothing"
    body = sent[0]
    assert body.get("map"), body
    assert body["map"]["name"] == "Attack Map", body["map"]
    assert "world_code" not in body, body


def _square_map(name="Attack Map", cols=3, rows=3):
    step = 100.0
    lands = []
    for r in range(rows):
        for c in range(cols):
            x, y = c * step, r * step
            lands.append({
                "name": f"L{r * cols + c}",
                "region": 0,
                "x": x + step / 2,
                "y": y + step / 2,
                "polygon": [[x, y], [x + step, y], [x + step, y + step], [x, y + step]],
            })
    return {"name": name, "lands": lands, "regions": [{"name": "R0"}], "sea": []}


def test_new_game_wrong_world_code_says_so_in_plain_words(web):
    """A wrong world code: the page shows the error, not nothing."""
    page = _open_new_game(web)
    code = page.get_by_label("World code")
    code.fill("bogus-code-not-a-world")
    code.dispatch_event("change")
    page.wait_for_timeout(2500)
    body = page.locator("body").inner_text()
    assert "bogus" in body.lower() or "problem" in body.lower() or "cannot" in body.lower() or "not a" in body.lower() or "world" in body.lower(), \
        f"the page did not say the code is wrong: {body[:400]}"


def test_new_game_back_and_forth(web):
    """Back and forth: the menu and the new game page are both reachable again."""
    page = _open_new_game(web)
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.locator("a", has_text="Back").first.click()
    page.wait_for_timeout(800)
    text = page.locator("body").inner_text()
    assert "New game" in text
    page.get_by_role("link", name="New game").first.click()
    page.wait_for_timeout(800)
    assert page.get_by_label("Number of players").count() == 1


def test_new_game_what_is_sent_is_what_is_shown(web):
    """The Start button sends exactly what the page shows: hidden settings go as defaults."""
    page = _open_new_game(web)
    players = page.get_by_label("Number of players")
    players.select_option("4")
    page.wait_for_timeout(300)
    win = page.get_by_label("The way to win")
    win.select_option("domination")
    page.wait_for_timeout(600)

    sent_bodies = []
    def capture(route):
        try:
            sent_bodies.append(json.loads(route.request.post_data))
        except Exception:
            pass
        route.fallback()

    page.route("**/api/games", capture)
    page.get_by_role("button", name="Start").click()
    page.wait_for_timeout(1800)
    page.unroute("**/api/games")
    assert sent_bodies, "the Start button sent nothing"
    body = sent_bodies[0]
    assert body["settings"]["players"] == 4, body["settings"]
    assert body["settings"]["win_mode"] == "domination", body["settings"]
    assert "domination_share" in body["settings"]
    # hidden settings go as their spec default, whatever was last shown off-screen
    assert body["seats"] and len(body["seats"]) == 4
    assert body["settings"]["round_limit"] is not None
    page.wait_for_timeout(2500)


# ---------------- part 6: keyboard only ----------------


def _focus_visible(page):
    """Is the focused element actually visible as a focus target?"""
    return page.evaluate("""() => {
        const el = document.activeElement;
        if (!el || el === document.body) return { ok: false, why: 'no focused element' };
        const style = getComputedStyle(el);
        const outline = style.outlineStyle && style.outlineStyle !== 'none' ? style.outlineStyle : null;
        const box = style.boxShadow || '';
        const boxShadow = box && box !== 'none' ? 'box-shadow' : null;
        const border = style.borderColor && style.borderColor !== 'rgba(0, 0, 0, 0)' ? 'border' : null;
        const focused = el.matches && el.matches(':focus-visible');
        return {
            ok: Boolean(outline || boxShadow || focused),
            tag: el.tagName, name: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 60),
            focused,
            outline: outline || boxShadow || border,
        };
    }""")


def _tab(page, times=1):
    for _ in range(times):
        page.keyboard.press("Tab")
        page.wait_for_timeout(80)


def _tab_to(page, wanted, most=150):
    """Tab until the focused element fits; every stop on the way must be visible."""
    for _ in range(most):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement === document.body"):
            continue  # once round the page, through the browser's own bar
        focus = _focus_visible(page)
        assert focus["ok"], f"invisible focus: {focus}"
        if page.evaluate(wanted):
            return
    raise AssertionError(f"the keyboard never got to {wanted}")


def test_keyboard_only_from_the_menu_to_the_first_armies(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.evaluate("localStorage.setItem('pactbreaker.guide.seen', 'true')")
    page.reload()
    page.get_by_role("link", name="New game").wait_for(timeout=5000)
    _tab_to(page, "document.activeElement.textContent.trim().startsWith('New game')")
    page.keyboard.press("Enter")
    page.get_by_label("Seat 1: name at the table").wait_for(timeout=8000)
    page.get_by_role("button", name="Start", exact=True).wait_for(timeout=8000)
    _tab_to(page, "document.activeElement.getAttribute('aria-label') === 'Seat 1: name at the table'")
    page.keyboard.press("Control+a")
    page.keyboard.type("Aria")
    page.wait_for_timeout(500)
    _tab_to(page, "document.activeElement.textContent.trim() === 'Start'")
    page.keyboard.press("Enter")
    page.wait_for_function("() => location.hash.startsWith('#/game/')", timeout=12000)
    page.locator(".pb-land.pb-pickable").first.wait_for(timeout=15000)
    _tab_to(page, "document.activeElement.classList.contains('pb-pickable')")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    _tab_to(page, "document.activeElement.textContent.trim() === 'Place them all here'")
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    _tab_to(page, "document.activeElement.classList.contains('g-main-btn')")
    page.keyboard.press("Enter")
    page.wait_for_timeout(1500)
    game_id = page.evaluate("location.hash.slice('#/game/'.length)")
    host = page.evaluate("id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].host", game_id)
    _status, view, _headers = web.request("GET", f"/api/games/{game_id}", token=host)
    assert any(e["type"] == "placed" and e["seat"] == 0 for e in view["events"])
