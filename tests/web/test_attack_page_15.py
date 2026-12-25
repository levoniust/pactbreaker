"""Page attack round 8 (friends): two or three browsers in one game.

Subjects: starting with seats for friends (open_seats / room code), joining,
whose turn it is on every page, talk and pacts between people, private talk
the third must not see, watching an attack, reload / leave-and-return,
pause while somebody else plays, the turn bell for an answer, the end of the
game on every page and playing again. The rules engine and the server are
not changed; the proven page faults are fixed now.

Every test uses the real server on a port handed out by the system (port 0)
and real pages, one browser context per person. Boards are driven to the
needed phase by playing, never by luck; where a board must be exact it is
set through gweb.httpd.games() and the page is reloaded.
"""
from __future__ import annotations

import re
import time

import pytest

from pactbreaker.settings import make as make_settings
from tests.web.test_game import gweb, assert_clean, quick_settings, _visible_enabled

pytestmark = pytest.mark.timeout(40)


def settings_multi(players, round_limit=2, **changes):
    settings = quick_settings(round_limit=round_limit)
    settings["players"] = players
    settings.update(changes)
    return settings


def person_seats(names):
    return [{"kind": "person", "name": name} for name in names]


def open_token(web, game_id, entry, viewport=(1280, 800), pace="instant", dice="off"):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry, pace, dice]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', pace);
          uiMod.store.set('pactbreaker.game.dice', dice);
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""",
        [game_id, entry, pace, dice],
    )
    page.goto(web.base_url + f"#/game/{game_id}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.locator(".g-turn").wait_for(timeout=8000)
    return page


def seat_page(web, game, seat, host=False, viewport=(1280, 800)):
    entry = {"seat": seat, "token": game["seat_tokens"][str(seat)]}
    if host:
        entry["host"] = game["host_token"]
    return open_token(web, game["id"], entry, viewport=viewport)


def view_of(web, game_id, token):
    status, data, _ = web.request("GET", f"/api/games/{game_id}", token=token)
    assert status == 200, (status, data)
    return data


def turn_seat(web, game, seat=0):
    return view_of(web, game["id"], game["seat_tokens"][str(seat)])["turn"]["seat"]


def state_of(web, game):
    return next(record for record in web.httpd.games() if record.id == game["id"]).game.state


def act_once(page):
    """One safe step for whoever is looking at this page; True if something was pressed."""
    try:
        title = page.locator(".g-turn-title").inner_text() if page.locator(".g-turn-title").count() else ""
    except Exception:
        title = ""
    if title in ("Not your turn", "Watching") and not page.locator(".c-waiting-card").count():
        return False
    try:
        if page.locator("dialog[open]").count() and page.get_by_role("heading", name="You were knocked out").count():
            button = _visible_enabled(page, "Keep watching")
            if button:
                button.click()
                page.wait_for_timeout(120)
                return True
    except Exception:
        pass
    for name in ("Place all", "Place armies", "Say nothing", "Refuse",
                 "No more attacks", "End turn"):
        button = _visible_enabled(page, name)
        if button:
            button.click()
            page.wait_for_timeout(150)
            return True
    try:
        text = page.locator(".g-turn").inner_text()
        if "Set up:" in text or "New armies:" in text:
            pickable = page.locator(".pb-land.pb-pickable")
            if pickable.count():
                pickable.first.click(timeout=800)
                page.wait_for_timeout(120)
                return True
    except Exception:
        pass
    return False


def drive_pages(pages, deadline=11.0):
    """Round-robin safe steps until every page says Game over; returns True then."""
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        if all(page.get_by_role("heading", name="Game over").count()
               and page.get_by_role("heading", name="Game over").first.is_visible() for page in pages):
            return True
        for page in pages:
            try:
                act_once(page)
            except Exception:
                pass
        for page in pages:
            page.wait_for_timeout(60)
    return False


def wait_for(pages, fn, deadline=8.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        try:
            if fn():
                return True
        except Exception:
            pass
        for page in pages:
            page.wait_for_timeout(80)
    return False


def drive_to_attack_phase(pages):
    """Place every starting pool, then the first player's reinforcement, to Attack?"""
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        for page in pages:
            try:
                if "Attack?" in page.locator(".g-turn-title").inner_text():
                    return page
            except Exception:
                pass
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(60)
    raise AssertionError("never reached Attack?")


def send_message(page, to, text):
    try:
        tab = page.get_by_role("button", name="Chat", exact=True)
        if tab.count() and tab.first.is_visible(timeout=300):
            tab.first.click()
            page.wait_for_timeout(200)
    except Exception:
        pass
    page.locator("#c-msg-text").wait_for(timeout=8000)
    page.locator("#c-msg-to").select_option(to)
    page.locator("#c-msg-text").fill(text)
    page.get_by_role("button", name="Send message").click()
    page.locator(".c-message .c-text", has_text=text).wait_for(timeout=5000)


# ------------------------------------------------------------------ joining


def test_three_people_join_by_link_and_all_pages_agree(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3),
                         open_seats=[1, 2])
    host = seat_page(gweb, game, 0, host=True)
    guests = []
    for seat, name in ((1, "Ben"), (2, "Cy")):
        page = gweb.new_page(path=None)
        page.goto(gweb.base_url + f"#/join/{game['room']}")
        page.wait_for_load_state("domcontentloaded")
        page.get_by_role("button", name="Join the game").wait_for(timeout=8000)
        if page.get_by_label("Your seat").count():  # with one seat left there is no choice
            page.get_by_label("Your seat").select_option(str(seat), timeout=3000)
        page.get_by_label("Your name").fill(name)
        page.get_by_role("button", name="Join the game").click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=8000)
        page.locator(".g-map svg").wait_for(timeout=10000)
        guests.append(page)
    all_pages = [host, *guests]
    assert wait_for(all_pages, lambda: all("Ana" in p.locator(".g-strip").inner_text()
                                            and "Ben" in p.locator(".g-strip").inner_text()
                                            and "Cy" in p.locator(".g-strip").inner_text() for p in all_pages))
    first = turn_seat(gweb, game)
    for page in all_pages:
        status = page.locator(".g-status").inner_text()
        assert f"Round 1" in status
        assert ("Your turn" in status) == (page is host and first == 0 or page is guests[0] and first == 1
                                           or page is guests[1] and first == 2), (first, status)
    # each guest's stored token is only its own seat
    for page, seat in zip(guests, (1, 2)):
        assert page.evaluate(
            "id => JSON.parse(localStorage.getItem('pactbreaker.tokens'))[id].seat", game["id"]) == seat
    assert_clean(gweb)


def test_second_browser_of_same_seat_sees_the_same_turn(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    first = turn_seat(gweb, game)
    a = seat_page(gweb, game, first)
    b = seat_page(gweb, game, first)
    assert wait_for([a, b], lambda: all("Set up:" in p.locator(".g-turn-title").inner_text() for p in (a, b)))
    # one browser places; the other must follow to the next stage without a reload
    initial_turn_no = view_of(gweb, game["id"], game["seat_tokens"][str(first)])["turn"]["turn_no"]
    a.get_by_role("button", name="Place all").first.click(timeout=5000)
    a.get_by_role("button", name="Place armies", exact=True).click(timeout=5000)
    def followed():
        if view_of(gweb, game["id"], game["seat_tokens"][str(first)])["turn"]["turn_no"] == initial_turn_no:
            return False
        return a.locator(".g-status").inner_text() == b.locator(".g-status").inner_text()
    assert wait_for([a, b], followed, deadline=8.0), "second browser of the same seat did not follow"
    assert_clean(gweb)


def test_guest_joining_mid_game_gets_the_current_turn(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2), open_seats=[1])
    host = seat_page(gweb, game, 0)
    # If the host is first, place only the starting pool; the next pool waits for Ben.
    if turn_seat(gweb, game) == 0:
        host.get_by_role("button", name="Place all").first.click(timeout=5000)
        host.get_by_role("button", name="Place armies", exact=True).click(timeout=5000)
        host.wait_for_timeout(400)
    guest = gweb.new_page(path=None)
    guest.goto(gweb.base_url + f"#/join/{game['room']}")
    guest.wait_for_load_state("domcontentloaded")
    guest.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    guest.get_by_label("Your name").fill("Ben")
    guest.get_by_role("button", name="Join the game").click()
    guest.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    guest.locator(".g-map svg").wait_for(timeout=10000)
    assert guest.locator(".g-strip").inner_text().count("Ben") >= 1
    assert "Round 1" in guest.locator(".g-status").inner_text()
    assert_clean(gweb)


# ------------------------------------------------------------------ talk


def test_private_message_is_seen_by_the_addressee_and_not_the_third(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = turn_seat(gweb, game)
    pages_by_seat = {seat: page for seat, page in enumerate(pages)}
    # place starting pools and reinforcements until the first player can write
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        if pages_by_seat[first].locator("#c-msg-text").count():
            break
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(60)
    else:
        raise AssertionError("first player never got a message box")
    others = [seat for seat in range(3) if seat != first]
    addressee, third = others
    secret = "PRIVATE-SECRET-ONLY-FOR-BEN"
    send_message(pages_by_seat[first], str(addressee), secret)
    assert wait_for([pages_by_seat[addressee]],
                    lambda: pages_by_seat[addressee].locator(".c-waiting-card").count() >= 1
                    and secret in pages_by_seat[addressee].locator("body").inner_text(), deadline=6.0)
    pages_by_seat[third].wait_for_timeout(400)
    assert secret not in pages_by_seat[third].locator("body").inner_text(), "third page shows private text"
    # the server view of the third has no message event with the text either
    assert secret not in str(view_of(gweb, game["id"], game["seat_tokens"][str(third)]))
    # the third does see that talk happened
    assert wait_for([pages_by_seat[third]], lambda: "talked" in pages_by_seat[third].locator("body").inner_text().lower()
                    or "wrote" in pages_by_seat[third].locator("body").inner_text().lower(), deadline=5.0)
    assert_clean(gweb)


def test_public_message_waits_for_every_other_person(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = turn_seat(gweb, game)
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        if pages[first].locator("#c-msg-text").count():
            break
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(60)
    else:
        raise AssertionError("first player never got a message box")
    send_message(pages[first], "all", "PUBLIC-HELLO-EVERYONE")
    others = [seat for seat in range(3) if seat != first]
    for seat in others:
        assert wait_for([pages[seat]], lambda s=seat: pages[s].locator(".c-waiting-card").count() >= 1
                        and "PUBLIC-HELLO-EVERYONE" in pages[s].locator("body").inner_text(), deadline=6.0), seat
    # sender's panel says the game waits for answers
    assert wait_for([pages[first]], lambda: "waits" in pages[first].locator(".g-turn").inner_text().lower()
                    or pages[first].locator(".c-status").count() == 0, deadline=5.0)
    assert_clean(gweb)


def test_pact_offer_handshake_accepted_and_third_sees_no_secret(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = turn_seat(gweb, game)
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        if pages[first].locator("#c-msg-text").count():
            break
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(60)
    else:
        raise AssertionError("first player never got a message box")
    others = [seat for seat in range(3) if seat != first]
    addressee, third = others
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(addressee))
    # handshake: deposits and gifts stay 0 (defaults); secret it
    pages[first].locator("input[name='c-offer-secret'][value='secret']").check()
    form.get_by_role("button", name="Send offer").click()
    pages[first].wait_for_timeout(1200)
    err = pages[first].locator(".c-offer-panel .c-form-error").inner_text() if pages[first].locator(".c-offer-panel .c-form-error").count() else ""
    toast = pages[first].locator("#toasts").inner_text()
    assert pages[first].locator(".c-offer-panel").count() == 0, f"offer panel stayed open; error={err!r} toast={toast!r} form={pages[first].locator('.c-offer-panel').inner_text()[:400]!r}"
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    # pact_signed must reach both parties' server views, not the third's
    def pact_seen(seat):
        return any(e["type"] == "pact_signed" for e in view_of(gweb, game["id"], game["seat_tokens"][str(seat)])["events"])
    assert wait_for([pages[addressee]], lambda: pact_seen(first) and pact_seen(addressee), deadline=6.0)
    assert not pact_seen(third), "secret pact is visible to the third player's view"
    assert_clean(gweb)


# ------------------------------------------------------------------ watching an attack


def test_other_pages_follow_an_attack_without_a_reload(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first_page = drive_to_attack_phase(pages)
    attacker = turn_seat(gweb, game)
    state = state_of(gweb, game)
    # exact board: one strong source next to a 1-army target; defender keeps one land
    pair = None
    for s in range(len(state.owner)):
        for t in state.world.neighbours(s):
            if t != s:
                pair = (s, t)
                break
        if pair:
            break
    s, t = pair
    defender = (attacker + 1) % 3
    keeper = next((x for x in range(len(state.owner)) if x not in (s, t)), t)
    state.owner[:] = [attacker] * len(state.owner)
    state.owner[t] = defender
    state.owner[keeper] = defender
    state.armies[:] = [1] * len(state.armies)
    state.armies[s] = 30
    state.armies[t] = 1
    first_page.reload()
    first_page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    first_page.locator(f'.pb-land[data-id="{s}"]').click()
    first_page.wait_for_timeout(200)
    first_page.locator(f'.pb-land[data-id="{t}"]').click()
    first_page.wait_for_timeout(200)
    first_page.get_by_role("button", name="Attack", exact=True).click()
    assert wait_for([first_page], lambda:
                    view_of(gweb, game["id"], game["seat_tokens"]["0"])["territories"][t]["owner"] == attacker,
                    deadline=8.0), "attack did not capture"
    others = [p for p in pages if p is not first_page]
    assert wait_for(others, lambda: all(
        p.locator(f'.pb-land[data-id="{t}"]').get_attribute("data-owner") == str(attacker) for p in others),
        deadline=8.0), "watching pages did not follow the capture"
    assert_clean(gweb)


def test_reload_mid_turn_keeps_the_server_board_and_turn(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    first = turn_seat(gweb, game)
    pages = [seat_page(gweb, game, seat) for seat in range(2)]
    before = view_of(gweb, game["id"], game["seat_tokens"][str(first)])["territories"]
    pages[first].locator('.pb-land.pb-pickable').first.click()
    pages[first].wait_for_timeout(200)
    pages[first].reload()
    pages[first].locator(".g-map svg").wait_for(timeout=10000)
    assert "Your turn" in pages[first].locator(".g-status").inner_text()
    assert pages[first].locator(".g-turn-title").inner_text().startswith("Set up:")
    after = view_of(gweb, game["id"], game["seat_tokens"][str(first)])["territories"]
    assert [(land["owner"], land["armies"]) for land in before] == [(land["owner"], land["armies"]) for land in after]
    assert_clean(gweb)


def test_leaving_and_coming_back_mid_turn(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    first = turn_seat(gweb, game)
    page = seat_page(gweb, game, first)
    page.locator(".g-turn-title", has_text="Set up:").wait_for(timeout=8000)
    page.close()
    again = seat_page(gweb, game, first)
    assert again.locator(".g-turn-title").inner_text().startswith("Set up:")
    assert "Your turn" in again.locator(".g-status").inner_text()
    # and it is still playable
    again.get_by_role("button", name="Place all").first.click(timeout=5000)
    again.get_by_role("button", name="Place armies", exact=True).click(timeout=5000)
    assert_clean(gweb)


# ------------------------------------------------------------------ pause


def test_pause_while_somebody_else_plays_then_go_on(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    host = seat_page(gweb, game, 0, host=True)
    other = seat_page(gweb, game, 1)
    pages = [host, other]
    first_page = drive_to_attack_phase(pages)
    first = turn_seat(gweb, game)
    host.get_by_role("button", name="Pause").wait_for(timeout=8000)
    host.get_by_role("button", name="Pause").click()
    # the current player finishes the turn
    assert wait_for([first_page], lambda: _visible_enabled(first_page, "No more attacks") is not None, deadline=6.0)
    _visible_enabled(first_page, "No more attacks").click()
    assert wait_for([first_page], lambda: _visible_enabled(first_page, "End turn") is not None, deadline=6.0)
    _visible_enabled(first_page, "End turn").click()
    def paused():
        try:
            return view_of(gweb, game["id"], game["host_token"])["status"]["state"] == "paused"
        except Exception:
            return False
    assert wait_for([host, other], paused, deadline=8.0), "game did not pause between turns"
    assert wait_for([host, other], lambda: all("Paused" in p.locator(".g-status").inner_text() for p in (host, other)), deadline=8.0)
    assert other.get_by_role("button", name="Place armies").count() == 0
    host.get_by_role("button", name="Paused, go on").click()
    # a person turn is "waiting", not "running": the point is that it is no
    # longer paused, and the next player can act again
    assert wait_for([host, other], lambda:
                    view_of(gweb, game["id"], game["host_token"])["status"]["state"] not in ("paused", "pausing"),
                    deadline=8.0)
    next_seat = turn_seat(gweb, game)
    next_page = host if next_seat == 0 else other
    assert wait_for([next_page], lambda:
                    "New armies:" in next_page.locator(".g-turn-title").inner_text()
                    or "Set up:" in next_page.locator(".g-turn-title").inner_text(), deadline=8.0)
    assert_clean(gweb)


# ------------------------------------------------------------------ turn bell for an answer


def test_bell_tells_a_player_on_another_page_that_an_answer_waits(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    first = turn_seat(gweb, game)
    addressee = (first + 1) % 3
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    # drive every placement until the first player can write
    start = time.monotonic()
    while time.monotonic() - start < 11.0:
        if pages[first].locator("#c-msg-text").count():
            break
        for p in pages:
            act_once(p)
        for p in pages:
            p.wait_for_timeout(60)
    else:
        raise AssertionError("first player never got a message box")
    first_page = pages[first]
    # the addressee leaves the game page for the scores page (its token stays)
    bell = pages[addressee]
    bell.evaluate("() => { location.hash = '#/scores'; }")
    bell.wait_for_timeout(800)
    send_message(first_page, str(addressee), "BELL-ANSWER-PLEASE")
    bell.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
    bell.locator(".tb-notice", has_text="Someone wants your answer").wait_for(timeout=8000)
    assert "Your turn" in bell.evaluate("document.title")
    assert_clean(gweb)


# ------------------------------------------------------------------ the end


def _drive_to_attack(pages, game, web, deadline=9.0):
    """Advance every page until somebody is in the Attack? phase; return (page, seat)."""
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        view = view_of(web, game["id"], game["seat_tokens"]["0"])
        if view["phase"] == "attack":
            seat = view["turn"]["seat"]
            return pages[seat], seat
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(50)
    raise AssertionError("nobody reached Attack?")


def test_game_over_shows_the_same_result_on_every_page(gweb):
    # A round limit would only end the game after 10 extra tied rounds, so end
    # it by elimination instead: set an exact board on each attack turn.
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    saw_knocked_out = False
    for _ in range(4):
        if view_of(gweb, game["id"], game["host_token"])["phase"] == "over":
            break
        page, attacker = _drive_to_attack(pages, game, gweb)
        view = view_of(gweb, game["id"], game["seat_tokens"][str(attacker)])
        alive = [p["seat"] for p in view["players"] if p["alive"]]
        victim = next(seat for seat in alive if seat != attacker)
        state = state_of(gweb, game)
        pair = None
        for s in range(len(state.owner)):
            for t in state.world.neighbours(s):
                pair = (s, t)
                break
            if pair:
                break
        s, t = pair
        state.owner[:] = [attacker] * len(state.owner)
        state.owner[t] = victim
        state.armies[:] = [1] * len(state.armies)
        state.armies[s] = 30
        state.armies[t] = 1
        page.reload()
        page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
        page.locator(f'.pb-land[data-id="{s}"]').click()
        page.wait_for_timeout(150)
        page.locator(f'.pb-land[data-id="{t}"]').click()
        page.wait_for_timeout(150)
        page.get_by_role("button", name="Attack", exact=True).click()
        assert wait_for([page], lambda: not view_of(gweb, game["id"], game["host_token"])
                        ["players"][victim]["alive"], deadline=8.0), "victim was not eliminated"
        if pages[victim].locator("dialog[open]").count():
            saw_knocked_out = True
        # finish the attacker's turn so the next elimination can start
        for _step in range(6):
            if _visible_enabled(page, "No more attacks"):
                _visible_enabled(page, "No more attacks").click()
                break
            page.wait_for_timeout(150)
        for _step in range(6):
            if _visible_enabled(page, "End turn"):
                _visible_enabled(page, "End turn").click()
                break
            page.wait_for_timeout(150)
    assert view_of(gweb, game["id"], game["host_token"])["phase"] == "over"
    assert drive_pages(pages, deadline=8.0), "game did not finish on every page"
    rankings = []
    for page in pages:
        assert page.get_by_role("heading", name="Game over").first.is_visible()
        assert "Play again" in page.locator("body").inner_text()
        rankings.append([li.inner_text() for li in page.locator(".g-ranking li").all()])
    assert rankings[0] and rankings[0] == rankings[1] == rankings[2], rankings
    winner = view_of(gweb, game["id"], game["host_token"])["winner"]
    assert winner in (0, 1, 2)
    # playing again lands on the new-game page for a browser that holds the
    # host link (a guest sees the host-key screen instead, by design)
    pages[0].evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", gweb.admin_token)
    pages[0].get_by_role("link", name="Play again").click()
    pages[0].locator("button.s-start").wait_for(timeout=8000)
    assert_clean(gweb)


# ------------------------------------------------------------------ pacts between people


def _drive_to_writer(pages, game, web, deadline=11.0):
    """Place pools and reinforcements until the first player can write; return its seat."""
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        for seat, page in enumerate(pages):
            if page.locator("#c-msg-text").count():
                return seat
        for page in pages:
            act_once(page)
        for page in pages:
            page.wait_for_timeout(50)
    raise AssertionError("nobody got a message box")


def _offer_handshake(page, to, secret=False):
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(to))
    if secret:
        page.locator("input[name='c-offer-secret'][value='secret']").check()
    form.get_by_role("button", name="Send offer").click()
    page.wait_for_timeout(1200)
    assert page.locator(".c-offer-panel").count() == 0, "offer panel stayed open"


def test_counter_offer_goes_back_and_can_be_accepted(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    _offer_handshake(pages[first], addressee)
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Change it").click()
    counter = pages[addressee].locator(".c-counter-box .c-offer-panel")
    counter.wait_for(timeout=5000)
    counter.locator("input[aria-label='Rounds']").fill("1")
    counter.get_by_role("button", name="Send counter-offer").click()
    pages[addressee].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda: pages[first].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[first].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    def signed(seat):
        return any(e["type"] == "pact_signed" and e["data"].get("terms", {}).get("rounds") == 1
                   for e in view_of(gweb, game["id"], game["seat_tokens"][str(seat)])["events"])
    assert wait_for([pages[first]], lambda: signed(first) and signed(addressee), deadline=6.0)
    assert_clean(gweb)


def test_staked_pact_collects_at_the_end_of_the_signing_turn(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(addressee))
    form.locator(".c-deposit-details summary").click()
    form.locator("input[aria-label='Your deposit']").fill("2")
    form.get_by_role("button", name="Send offer").click()
    pages[first].wait_for_timeout(1200)
    assert pages[first].locator(".c-offer-panel").count() == 0
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[addressee].wait_for_timeout(1200)
    def signed():
        state = state_of(gweb, game)
        return bool(state.pacts) and state.pacts[-1].stakes.get(first, []) and sum(n for _, n in state.pacts[-1].stakes[first]) == 2
    assert wait_for([pages[first]], signed, deadline=6.0)
    # the offer was made while placing new armies: finish placing, then end the turn
    for _ in range(8):
        if "Attack?" in pages[first].locator(".g-turn-title").inner_text():
            break
        act_once(pages[first])
        pages[first].wait_for_timeout(120)
    # the signing player ends the turn: the stake leaves the board
    for _ in range(6):
        if _visible_enabled(pages[first], "No more attacks"):
            _visible_enabled(pages[first], "No more attacks").click()
            break
        pages[first].wait_for_timeout(150)
    for _ in range(6):
        if _visible_enabled(pages[first], "End turn"):
            _visible_enabled(pages[first], "End turn").click()
            break
        pages[first].wait_for_timeout(150)
    assert wait_for([pages[first]], lambda: state_of(gweb, game).pacts[-1].collected, deadline=6.0)
    assert_clean(gweb)


def test_attack_under_a_public_ceasefire_asks_first_and_breaks_it(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    _offer_handshake(pages[first], addressee)
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[addressee].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda:
                    any(e["type"] == "pact_signed" for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"]),
                    deadline=6.0)
    # exact board for the signing player, once its placement is done
    page = pages[first]
    for _ in range(8):
        if "Attack?" in page.locator(".g-turn-title").inner_text():
            break
        act_once(page)
        page.wait_for_timeout(120)
    assert "Attack?" in page.locator(".g-turn-title").inner_text()
    state = state_of(gweb, game)
    pair = None
    for s in range(len(state.owner)):
        for t in state.world.neighbours(s):
            pair = (s, t)
            break
        if pair:
            break
    s, t = pair
    state.owner[:] = [first] * len(state.owner)
    state.owner[t] = addressee
    state.armies[:] = [1] * len(state.armies)
    state.armies[s] = 30
    state.armies[t] = 1
    page.reload()
    page.locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    page.locator(f'.pb-land[data-id="{s}"]').click()
    page.wait_for_timeout(150)
    page.locator(f'.pb-land[data-id="{t}"]').click()
    page.wait_for_timeout(150)
    page.get_by_role("button", name="Attack", exact=True).click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    assert "ceasefire" in dialog.inner_text().lower()
    dialog.get_by_role("button", name="Attack anyway").click()
    assert wait_for([page], lambda:
                    any(e["type"] == "pact_broken" for e in view_of(gweb, game["id"], game["host_token"])["events"]),
                    deadline=8.0), "attack did not break the pact"
    assert wait_for([pages[addressee]], lambda:
                    any(e["type"] == "pact_broken" for e in view_of(gweb, game["id"], game["seat_tokens"][str(addressee)])["events"]),
                    deadline=6.0)
    assert_clean(gweb)


# ------------------------------------------------------------------ seats freed and taken again


def test_freed_seat_loses_access_and_a_new_guest_takes_it(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2), open_seats=[1])
    host = seat_page(gweb, game, 0, host=True)
    guest = gweb.new_page(path=None)
    guest.goto(gweb.base_url + f"#/join/{game['room']}")
    guest.wait_for_load_state("domcontentloaded")
    guest.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    guest.get_by_label("Your name").fill("Ben")
    guest.get_by_role("button", name="Join the game").click()
    guest.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    guest.locator(".g-map svg").wait_for(timeout=10000)
    host.get_by_role("button", name="Options").click()
    host.get_by_role("button", name="Free a seat").click()
    dialog = host.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    dialog.get_by_role("button", name="Free the seat").click()
    host.locator("dialog[open]", has_text="The seat is free").wait_for(timeout=8000)
    assert wait_for([guest], lambda: "no longer have access" in guest.locator(".g-status").inner_text(), deadline=8.0)
    # a new guest takes the seat, under a new name, and the host page shows it
    newcomer = gweb.new_page(path=None)
    newcomer.goto(gweb.base_url + f"#/join/{game['room']}")
    newcomer.wait_for_load_state("domcontentloaded")
    newcomer.get_by_role("button", name="Join the game").wait_for(timeout=8000)
    newcomer.get_by_label("Your name").fill("NewBen")
    newcomer.get_by_role("button", name="Join the game").click()
    newcomer.wait_for_url(re.compile(r"#/game/"), timeout=8000)
    newcomer.locator(".g-map svg").wait_for(timeout=10000)
    host.reload()
    host.locator(".g-map svg").wait_for(timeout=10000)
    assert "NewBen" in host.locator(".g-strip").inner_text()
    assert_clean(gweb)


# ------------------------------------------------------------------ phone, three people


def test_phone_shows_a_waiting_card_for_the_addressee(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat, viewport=(390, 844)) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    send_message(pages[first], str(addressee), "PHONE-HELLO")
    page = pages[addressee]
    # on a phone the chat is the second tab; the turn panel points at it
    assert wait_for([page], lambda: page.get_by_role("button", name="Read and reply").count() >= 1, deadline=6.0)
    page.get_by_role("button", name="Read and reply").click()
    assert wait_for([page], lambda: page.locator(".c-waiting-card").count() >= 1, deadline=6.0)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert page.locator(".c-waiting-card").first.is_visible()
    assert "PHONE-HELLO" in page.locator("body").inner_text()
    assert_clean(gweb)


def test_quickstart_friends_from_the_start_page_end_to_end(gweb):
    page = gweb.new_page(path="#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", gweb.admin_token)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("button", name=re.compile("^Friends")).click()
    page.get_by_role("group", name="How many friends?").get_by_role("button", name="2 friends", exact=True).click()
    page.get_by_role("group", name="And computers?").get_by_role("button", name="0 computers", exact=True).click()
    page.get_by_role("group", name="How long?").get_by_role("button", name=re.compile("^Short")).click()
    page.get_by_label("Your name").fill("Robin")
    page.get_by_role("button", name="Play now").click()
    page.get_by_role("heading", name="Seats for your friends").wait_for(timeout=8000)
    code = page.locator(".s-room-code").inner_text().strip()
    assert len(code) == 8
    page.get_by_role("button", name="Go to the game").click()
    page.locator(".g-map svg").wait_for(timeout=10000)
    # the host browser holds both its seat and the host key
    assert page.get_by_role("button", name="Pause").count() == 1
    guests = []
    for name in ("Ben", "Cy"):
        guest = gweb.new_page(path=None)
        guest.goto(gweb.base_url + f"#/join/{code}")
        guest.wait_for_load_state("domcontentloaded")
        guest.get_by_role("button", name="Join the game").wait_for(timeout=8000)
        if guest.get_by_label("Your seat").count():
            guest.get_by_label("Your seat").select_option(str(len(guests) + 1), timeout=3000)
        guest.get_by_label("Your name").fill(name)
        guest.get_by_role("button", name="Join the game").click()
        guest.wait_for_url(re.compile(r"#/game/"), timeout=8000)
        guest.locator(".g-map svg").wait_for(timeout=10000)
        guests.append(guest)
    page.reload()
    page.locator(".g-map svg").wait_for(timeout=10000)
    strip = page.locator(".g-strip").inner_text()
    assert "Robin" in strip and "Ben" in strip and "Cy" in strip, strip
    assert_clean(gweb)


def test_connection_loss_is_shown_and_recovery_catches_up(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    first = turn_seat(gweb, game)
    # install the abort before the page opens its live stream
    page = gweb.new_page(viewport=(1280, 800), path=None)
    page.route("**/live*", lambda route: route.abort())
    page.goto(gweb.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => {
          const apiMod = await import('/js/api.js');
          const uiMod = await import('/js/ui.js');
          apiMod.tokens.save(id, entry);
          uiMod.store.set('pactbreaker.game.pace', 'instant');
          uiMod.store.set('pactbreaker.game.dice', 'off');
          uiMod.store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], {"seat": first, "token": game["seat_tokens"][str(first)]}],
    )
    page.goto(gweb.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    try:
        page.locator(".g-status", has_text="connection is lost").wait_for(timeout=8000)
    finally:
        page.unroute("**/live*")
    # once the stream is back the header stops saying the connection is lost
    assert wait_for([page], lambda: "connection is lost" not in page.locator(".g-status").inner_text(),
                    deadline=10.0), "page never recovered from the lost connection"
    assert "Your turn" in page.locator(".g-status").inner_text()
    assert_clean(gweb)


def test_host_who_also_plays_keeps_pause_and_can_act(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben"]), settings=settings_multi(2))
    host = seat_page(gweb, game, 0, host=True)
    other = seat_page(gweb, game, 1)
    assert host.get_by_role("button", name="Pause").count() == 1
    assert other.get_by_role("button", name="Pause").count() == 0
    # whoever is first places through its own page; the other page follows
    first = turn_seat(gweb, game)
    first_page = host if first == 0 else other
    first_page.get_by_role("button", name="Place all").first.click(timeout=5000)
    first_page.get_by_role("button", name="Place armies", exact=True).click(timeout=5000)
    other_page = other if first == 0 else host
    assert wait_for([other_page], lambda:
                    "Not your turn" in other_page.locator(".g-turn-title").inner_text()
                    or "Set up:" in other_page.locator(".g-turn-title").inner_text()
                    or "New armies:" in other_page.locator(".g-turn-title").inner_text(), deadline=6.0)
    assert host.get_by_role("button", name="Pause").count() == 1
    assert_clean(gweb)


def test_public_replies_from_both_others_free_the_sender(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    others = [seat for seat in range(3) if seat != first]
    send_message(pages[first], "all", "PUBLIC-REPLIES-CHECK")
    for seat in others:
        assert wait_for([pages[seat]], lambda s=seat: pages[s].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[others[0]].locator(".c-waiting-card textarea").fill("first reply here")
    pages[others[0]].locator(".c-waiting-card").get_by_role("button", name="Send reply").click()
    pages[others[0]].wait_for_timeout(1200)
    # the second recipient still has to answer: its card must survive the first reply
    assert pages[others[1]].locator(".c-waiting-card").count() == 1, \
        "second recipient lost its waiting card after the first reply"
    pages[others[1]].locator(".c-waiting-card").get_by_role("button", name="Say nothing").click(timeout=3000)
    # after both answers, the sender can go on: place, or confirm what was placed before the message
    assert wait_for([pages[first]], lambda: _visible_enabled(pages[first], "Place all")
                    or _visible_enabled(pages[first], "Place armies"), deadline=6.0)
    assert_clean(gweb)


def test_refusing_an_offer_frees_the_sender(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    _offer_handshake(pages[first], addressee)
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Refuse").click()
    pages[addressee].wait_for_timeout(1200)
    assert not any(e["type"] == "pact_signed" for e in view_of(gweb, game["id"], game["host_token"])["events"])
    def back_in_reinforce():
        title = pages[first].locator(".g-turn-title").inner_text()
        return title.startswith("New armies:") or title.startswith("All ") and "placed" in title
    assert wait_for([pages[first]], back_in_reinforce, deadline=6.0)
    assert_clean(gweb)


def test_third_player_pacts_tab_hides_secret_but_shows_public(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee, third = [seat for seat in range(3) if seat != first]
    _offer_handshake(pages[first], addressee, secret=True)
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[addressee].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda:
                    any(e["type"] == "pact_signed" for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"]),
                    deadline=6.0)
    pages[third].locator('.c-tab[data-tab="pacts"]').click()
    assert wait_for([pages[third]], lambda: "No pacts yet" in pages[third].locator(".c-list").inner_text(), deadline=5.0), \
        pages[third].locator(".c-list").inner_text()[:400]
    # a public pact between the same two is shown to the third
    def back_in_reinforce():
        title = pages[first].locator(".g-turn-title").inner_text()
        return title.startswith("New armies:") or title.startswith("All ") and "placed" in title
    assert wait_for([pages[first]], back_in_reinforce, deadline=6.0)
    _offer_handshake(pages[first], addressee, secret=False)
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[addressee].wait_for_timeout(1200)
    # the Pacts tab tells the promise in words, not the kind's name
    assert wait_for([pages[third]], lambda: "Neither side may attack the other" in pages[third].locator(".c-list").inner_text(), deadline=6.0), \
        pages[third].locator(".c-list").inner_text()[:400]
    assert_clean(gweb)


def test_defender_sees_the_fight_at_normal_pace(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    attacker = turn_seat(gweb, game)
    defender = (attacker + 1) % 3
    pages = []
    for seat in range(3):
        entry = {"seat": seat, "token": game["seat_tokens"][str(seat)]}
        pages.append(open_token(gweb, game["id"], entry,
                                pace="normal" if seat == defender else "instant",
                                dice="show" if seat == defender else "off"))
    drive_to_attack_phase(pages)
    assert turn_seat(gweb, game) == attacker
    state = state_of(gweb, game)
    pair = None
    for s in range(len(state.owner)):
        for t in state.world.neighbours(s):
            pair = (s, t)
            break
        if pair:
            break
    s, t = pair
    state.owner[:] = [attacker] * len(state.owner)
    state.owner[t] = defender
    state.armies[:] = [1] * len(state.armies)
    state.armies[s] = 30
    state.armies[t] = 1
    pages[attacker].reload()
    pages[attacker].locator(".g-turn-title", has_text="Attack?").wait_for(timeout=8000)
    pages[attacker].locator(f'.pb-land[data-id="{s}"]').click()
    pages[attacker].wait_for_timeout(150)
    pages[attacker].locator(f'.pb-land[data-id="{t}"]').click()
    pages[attacker].wait_for_timeout(150)
    pages[attacker].get_by_role("button", name="Attack", exact=True).click()
    # the defender's page shows the fight itself, not only the result
    assert wait_for([pages[defender]], lambda: pages[defender].locator(".b-fight").count() >= 1, deadline=6.0), \
        "defender never saw the fight panel"
    assert wait_for([pages[defender]], lambda:
                    pages[defender].locator(f'.pb-land[data-id="{t}"]').get_attribute("data-owner") == str(attacker),
                    deadline=10.0)
    assert_clean(gweb)


def test_private_silence_is_shown_to_the_sender(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    addressee = (first + 1) % 3
    send_message(pages[first], str(addressee), "SILENCE-CHECK")
    assert wait_for([pages[addressee]], lambda: pages[addressee].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[addressee].locator(".c-waiting-card").get_by_role("button", name="Say nothing").click()
    assert wait_for([pages[first]], lambda: "did not answer" in pages[first].locator("body").inner_text(), deadline=6.0)
    # and the sender is back in its reinforce panel (draft may already be complete)
    def back_in_reinforce():
        title = pages[first].locator(".g-turn-title").inner_text()
        return title.startswith("New armies:") or title.startswith("All ") and "placed" in title
    assert wait_for([pages[first]], back_in_reinforce, deadline=6.0)
    assert_clean(gweb)


def test_bell_notice_for_own_turn_in_a_three_person_game(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    seat = turn_seat(gweb, game)
    page = gweb.new_page(path="#/")
    page.evaluate("([id, entry]) => localStorage.setItem('pactbreaker.tokens', JSON.stringify({[id]: entry}))",
                  [game["id"], {"seat": seat, "token": game["seat_tokens"][str(seat)]}])
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("() => { location.hash = '#/scores'; }")
    page.wait_for_timeout(900)
    page.locator(".tb-notice", has_text="It is your turn in round 1").wait_for(timeout=8000)
    assert_clean(gweb)


def test_joint_target_offer_names_the_third_person(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    partner, target = [seat for seat in range(3) if seat != first]
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(partner))
    form.locator("input[name='c-offer-kind'][value='joint_target']").check()
    form.locator("#c-offer-target").select_option(str(target))
    form.get_by_role("button", name="Send offer").click()
    pages[first].wait_for_timeout(1200)
    assert pages[first].locator(".c-offer-panel").count() == 0
    assert wait_for([pages[partner]], lambda: pages[partner].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[partner].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[partner].wait_for_timeout(1200)
    def signed():
        return any(e["type"] == "pact_signed" and e["data"].get("terms", {}).get("kind") == "joint_target"
                   and e["data"]["terms"].get("target") == target
                   for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"])
    assert wait_for([pages[first]], signed, deadline=6.0)
    assert_clean(gweb)


def test_shared_border_offer_between_people(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    view = view_of(gweb, game["id"], game["seat_tokens"][str(first)])
    owner = [entry["owner"] for entry in view["territories"]]
    partner = next(seat for seat in range(3) if seat != first  # on a random world not everybody touches everybody
                   and any({owner[a], owner[b]} == {first, seat} for a, b in view["world"]["edges"]))
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(partner))
    form.locator("input[name='c-offer-kind'][value='shared_border']").check()
    pages[first].wait_for_timeout(300)
    boxes = form.locator(".c-borders input[type='checkbox']")
    assert boxes.count() >= 1, "no border land offered for a shared-border pact"
    boxes.first.check()
    form.get_by_role("button", name="Send offer").click()
    assert wait_for([pages[first]], lambda: pages[first].locator(".c-offer-panel").count() == 0, deadline=6.0)
    assert wait_for([pages[partner]], lambda: pages[partner].locator(".c-waiting-card").count() >= 1, deadline=8.0)
    pages[partner].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[partner].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda:
                    any(e["type"] == "pact_signed" and e["data"].get("terms", {}).get("kind") == "shared_border"
                        for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"]), deadline=6.0)
    assert_clean(gweb)


def test_ending_a_pact_by_agreement_between_people(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    partner = (first + 1) % 3
    _offer_handshake(pages[first], partner)
    assert wait_for([pages[partner]], lambda: pages[partner].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[partner].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[partner].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda:
                    any(e["type"] == "pact_signed" for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"]),
                    deadline=6.0)
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("select[aria-label='Offer to']").select_option(str(partner))
    form.locator("input[name='c-offer-kind'][value='end_pact']").check()
    pages[first].wait_for_timeout(300)
    options = form.locator("#c-offer-pact option")
    assert options.count() >= 1, "no pact to end is offered in the form"
    form.locator("#c-offer-pact").select_option(index=0)
    form.get_by_role("button", name="Send offer").click()
    pages[first].wait_for_timeout(1200)
    assert pages[first].locator(".c-offer-panel").count() == 0
    assert wait_for([pages[partner]], lambda: pages[partner].locator(".c-waiting-card").count() >= 1, deadline=6.0)
    pages[partner].locator(".c-waiting-card").get_by_role("button", name="Accept").click()
    pages[partner].wait_for_timeout(1200)
    assert wait_for([pages[first]], lambda:
                    any(e["type"] == "pact_ended" and e["data"].get("reason") == "agreed"
                        for e in view_of(gweb, game["id"], game["seat_tokens"][str(first)])["events"]), deadline=6.0)
    assert_clean(gweb)


def test_fog_map_agrees_with_each_seats_view(gweb):
    settings = settings_multi(3, fog=True)
    settings.update({"territories": 24, "regions": 5})
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings)
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    any_unknown = False
    for seat, page in enumerate(pages):
        view = view_of(gweb, game["id"], game["seat_tokens"][str(seat)])
        unknown_ids = {land["id"] for land in view["territories"] if land["armies"] is None}
        any_unknown = any_unknown or bool(unknown_ids)
        for land_id in sorted(unknown_ids):
            assert page.locator(f'.pb-land[data-id="{land_id}"]').get_attribute("data-armies") == "unknown", \
                f"seat {seat} map shows a number for hidden land {land_id}"
    assert any_unknown, "with fog on a 24-land map somebody should have hidden counts"
    assert_clean(gweb)


# -- found while the shared-border test above was read again: a refused offer ------

def test_the_border_list_holds_only_lands_where_the_two_touch(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    first = _drive_to_writer(pages, game, gweb)
    view = view_of(gweb, game["id"], game["seat_tokens"][str(first)])
    owner = [entry["owner"] for entry in view["territories"]]
    pages[first].get_by_role("button", name="Offer a pact").click()
    form = pages[first].locator(".c-offer-panel")
    form.wait_for(timeout=5000)
    form.locator("input[name='c-offer-kind'][value='shared_border']").check()
    for partner in [seat for seat in range(3) if seat != first]:
        form.locator("select[aria-label='Offer to']").select_option(str(partner))
        touching = {land for a, b in view["world"]["edges"] if {owner[a], owner[b]} == {first, partner} for land in (a, b)}
        shown = form.locator(".c-borders input").evaluate_all("els => els.map(el => Number(el.value))")
        assert set(shown) == touching
        if not touching:
            assert "no common border" in form.locator(".c-borders").inner_text()
    assert_clean(gweb)


def test_what_the_server_refuses_stays_written(gweb):
    game = gweb.new_game(person_seats(["Ana", "Ben", "Cy"]), settings=settings_multi(3))
    pages = [seat_page(gweb, game, seat) for seat in range(3)]
    page = pages[_drive_to_writer(pages, game, gweb)]
    page.route("**/act", lambda route: route.fulfill(
        status=400, content_type="application/json", body='{"error": {"code": "invalid", "message": "not like this"}}'))
    page.locator("#c-msg-text").fill("Shall we stand together?")
    page.get_by_role("button", name="Send message").click()
    page.locator(".toast", has_text="not like this").first.wait_for(timeout=5000)
    page.wait_for_timeout(300)
    assert page.locator("#c-msg-text").input_value() == "Shall we stand together?"
    page.get_by_role("button", name="Offer a pact").click()
    form = page.locator(".c-offer-panel")
    form.locator("input[aria-label='Rounds']").fill("5")
    form.get_by_role("button", name="Send offer").click()
    page.wait_for_timeout(500)
    assert form.count() == 1
    assert form.locator("input[aria-label='Rounds']").input_value() == "5"
