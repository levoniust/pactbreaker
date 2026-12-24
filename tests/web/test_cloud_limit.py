"""The paid-model limit: the new-game page sends cloud_requests, the game page asks for a
new limit when the server wants one (used up, or after a restart of the server).

A fake cloud model (tests/pretend_llm.py) answers; no real service is touched.
Headless Chromium against the real server, at 1280x800 and 390x844 in two themes.
Each test stays under 15 s.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

from pactbreaker.settings import make as make_settings
from tests.pretend_llm import PretendLLM
from tests.web.conftest import Web

pytestmark = pytest.mark.timeout(15)

SRC_DIR = Path(__file__).resolve().parents[2] / "src"
WORDS = ("One question is one ask to the model; a turn takes about 3 to 12 of them, "
         "and when the limit is reached the game pauses and nothing is lost.")


def add_cloud_model(web, pretend, name="Cloudy", key="test-key"):
    """A cloud entry in the book, pointed at the pretend model, with a key."""
    status, added, _headers = web.request(
        "POST", "/api/models",
        {"name": name, "url": pretend.url, "model": "pretend-good", "cloud": True, "key": key},
        token=web.admin_token)
    assert status == 201, added
    return added["id"]


def open_new_game(web, viewport=(1280, 800), theme=None):
    """A page on #/new, with the admin token and an optional theme in place before the app boots."""
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if theme:
        page.evaluate("t => localStorage.setItem('pactbreaker-theme', t)", theme)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("() => { location.hash = '#/new'; }")
    page.get_by_role("button", name="Start", exact=True).wait_for(timeout=8000)
    return page


def seat_as_llm(page, number, model_id):
    page.get_by_label(f"Seat {number}: who sits here").select_option("llm")
    page.get_by_label(f"Seat {number}: which model").select_option(model_id)


def set_limit(page, raw):
    """Type a raw value into the limit input and commit it, the way Enter or a click would."""
    page.locator("#cloud-limit").evaluate("(el, v) => { el.value = v; }", str(raw))
    page.locator("#cloud-limit").dispatch_event("change")


def post_body(page):
    """The body of the POST /api/games the page sends, once it arrives."""
    seen = []
    page.on("request", lambda req: seen.append(req)
            if req.method == "POST" and req.url.rstrip("/").endswith("/api/games") else None)
    return seen


def game_id_from(page):
    return page.url.split("#/game/")[1].split("?")[0].split("/")[0]


def test_box_appears_only_for_a_cloud_seat(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        box = page.locator(".s-cloud-box")
        expect(box).to_be_hidden()
        # the summary next to Start names nothing while no seat is paid
        expect(page.locator(".s-estimate")).to_contain_text("As fast as you play.")

        seat_as_llm(page, 2, model_id)
        expect(box).to_be_visible()
        expect(box).to_contain_text("Paid model: at most")
        expect(box).to_contain_text("questions in this game")
        expect(box).to_contain_text(WORDS)
        # the number is shown, not hidden away: 200 to begin with
        expect(page.locator("#cloud-limit")).to_have_value("200")
        expect(page.locator(".s-estimate")).to_contain_text("Paid models: Cloudy (seat 2).")

        # back to a bot: the box goes away and nothing is sent for it
        page.get_by_label("Seat 2: who sits here").select_option("bot")
        expect(box).to_be_hidden()
        expect(page.locator(".s-estimate")).not_to_contain_text("Paid models")
        assert web.page_errors == []
    finally:
        pretend.stop()


def test_the_body_carries_the_shown_number(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        seat_as_llm(page, 2, model_id)
        # one step of the stepper: 50 more than the shown 200
        page.get_by_label("Increase questions in this game").click()
        expect(page.locator("#cloud-limit")).to_have_value("250")
        seen = post_body(page)
        page.get_by_role("button", name="Start", exact=True).click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=12000)
        assert len(seen) == 1
        body = json.loads(seen[0].post_data)
        assert body["cloud_requests"] == 250
        # the game really carries the limit
        record = web.httpd.find(game_id_from(page))
        assert record.budget is not None and record.budget.limit == 250
        assert web.page_errors == []
    finally:
        pretend.stop()


def test_no_cloud_seat_sends_nothing(web):
    page = open_new_game(web)
    seen = post_body(page)
    page.get_by_role("button", name="Start", exact=True).click()
    page.wait_for_url(re.compile(r"#/game/"), timeout=12000)
    assert len(seen) == 1
    body = json.loads(seen[0].post_data)
    assert "cloud_requests" not in body
    record = web.httpd.find(game_id_from(page))
    assert record.budget is None
    assert web.page_errors == []


def test_wrong_numbers_are_fixed_before_they_reach_the_server(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        seat_as_llm(page, 2, model_id)
        # letters never land in the box: the shown number comes back
        set_limit(page, "abc")
        expect(page.locator("#cloud-limit")).to_have_value("200")
        # too small becomes 1, the smallest limit the server takes
        set_limit(page, "0")
        expect(page.locator("#cloud-limit")).to_have_value("1")
        set_limit(page, "-5")
        expect(page.locator("#cloud-limit")).to_have_value("1")
        # a fraction becomes a whole number
        set_limit(page, "7.6")
        expect(page.locator("#cloud-limit")).to_have_value("8")
        # the arrows move by one step of 50
        page.locator("#cloud-limit").press("ArrowUp")
        expect(page.locator("#cloud-limit")).to_have_value("58")
        page.locator("#cloud-limit").press("ArrowDown")
        expect(page.locator("#cloud-limit")).to_have_value("8")
        assert web.page_errors == []
    finally:
        pretend.stop()


def test_keyboard_only_sets_the_limit_and_starts(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        seat_as_llm(page, 2, model_id)
        seen = post_body(page)
        # focus the limit input, one step up with the arrow, commit with Enter,
        # then Tab to the + button and on to Start
        page.locator("#cloud-limit").focus()
        page.keyboard.press("ArrowUp")
        expect(page.locator("#cloud-limit")).to_have_value("250")
        page.keyboard.press("Enter")
        expect(page.get_by_role("button", name="Start", exact=True)).to_be_enabled()  # the settings are checked first; Tab passes a locked button
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        page.wait_for_url(re.compile(r"#/game/"), timeout=12000)
        assert len(seen) == 1
        body = json.loads(seen[0].post_data)
        assert body["cloud_requests"] == 250
        assert web.page_errors == []
    finally:
        pretend.stop()


def test_the_estimate_line_comes_from_rounds_and_paid_seats(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        seat_as_llm(page, 2, model_id)
        # the settings only give a round count when the way to win is a round limit
        expect(page.locator(".s-cloud-estimate")).to_be_hidden()
        page.get_by_label("How the game ends").select_option("round_limit")
        set_rounds(page, 10)
        line = page.locator(".s-cloud-estimate")
        expect(line).to_contain_text(
            "About 30 to 120 questions for this game: 10 rounds, 1 paid seat, "
            "about 3 to 12 questions per turn.", timeout=8000)
        # a second paid seat doubles the estimate
        seat_as_llm(page, 3, model_id)
        expect(line).to_contain_text(
            "About 60 to 240 questions for this game: 10 rounds, 2 paid seats, "
            "about 3 to 12 questions per turn.", timeout=8000)
        assert web.page_errors == []
    finally:
        pretend.stop()


def set_rounds(page, value):
    page.get_by_role("spinbutton", name="Rounds before the best score wins").evaluate(
        "(el, v) => { el.value = v; el.dispatchEvent(new Event('change')); }", str(value))


def test_the_limit_is_really_kept(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        # a game of a paid model against a bot, with the limit 2: no person seat to block the turns
        game = web.new_game(
            seats=[{"kind": "llm", "name": "Model", "model_id": model_id},
                   {"kind": "bot", "bot": "greedy", "name": "Bot"}],
            settings="quick", cloud_requests=2)
        record = web.httpd.find(game["id"])
        assert record.budget.limit == 2
        # the two paid questions arrive, and no third one ever does
        deadline = time.monotonic() + 8
        while len(pretend.requests) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(pretend.requests) >= 2
        time.sleep(0.7)
        assert len(pretend.requests) == 2, "the limit was passed"
        assert record.budget.used == 2
        # the game went on with the seat falling back, not with an error
        status, view, _headers = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
        assert status == 200 and view["status"]["state"] != "error"
    finally:
        pretend.stop()


def test_used_up_the_game_waits_and_goes_on_with_a_new_limit(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        page = open_new_game(web)
        seat_as_llm(page, 2, model_id)
        page.locator(".s-seat-row").first.locator("select").first.select_option("bot")
        set_limit(page, "2")
        page.get_by_role("button", name="Start", exact=True).click()
        page.wait_for_url(re.compile(r"#/game/"), timeout=12000)
        more = page.get_by_role("button", name="Allow more questions")
        more.wait_for(timeout=12000)
        record = web.httpd.games()[0]
        assert len(pretend.requests) == 2 and record.budget.used == 2
        assert not [e for e in record.game.events if e["type"] == "fallback"]
        more.click()
        page.get_by_role("button", name="Give the limit").click()
        page.wait_for_function("() => !document.body.innerText.includes('Allow more questions')", timeout=8000)
        deadline = time.monotonic() + 8
        while len(pretend.requests) <= 3 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(pretend.requests) > 3, "the model was not asked again"
        assert record.budget.limit == 202
        assert web.page_errors == []
    finally:
        pretend.stop()


# -- after a restart of the server: the host is asked for a new limit ------------------

def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start_server(data_dir, port):
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "pactbreaker.server", "--port", str(port),
         "--data", str(data_dir), "--host", "127.0.0.1"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("the server subprocess exited early")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/scoreboard", timeout=2):
                return proc
        except urllib.error.HTTPError:
            return proc
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("the server did not come up")


def _stop_server(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


@pytest.fixture
def restartable(tmp_path, browser):
    data_dir = tmp_path / "data"
    port = _free_port()
    proc = _start_server(data_dir, port)

    class _Stub:
        admin_token = (data_dir / "admin-token").read_text(encoding="utf-8").strip()

    fixture = Web(f"http://127.0.0.1:{port}", _Stub(), browser, tmp_path)
    fixture.page = fixture.new_page()
    state = {"proc": proc, "fixture": fixture}

    def restart():
        _stop_server(state["proc"])
        state["proc"] = _start_server(data_dir, port)
        return state["proc"]

    state["restart"] = restart
    try:
        yield state
    finally:
        fixture.close()
        _stop_server(state["proc"])


def _open_host(web, game):
    page = web.new_page(viewport=(1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, host]) => {
          const {tokens} = await import('/js/api.js');
          const {store} = await import('/js/ui.js');
          tokens.save(id, {host});
          store.set('pactbreaker.guide.seen', true);
        }""", [game["id"], game["host_token"]])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def test_restart_asks_for_a_new_limit(restartable):
    web = restartable["fixture"]
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        status, added, _headers = web.request(
            "POST", "/api/models",
            {"name": "Cloudy", "url": pretend.url, "model": "pretend-good", "cloud": True, "key": "test-key"},
            token=web.admin_token)
        assert status == 201, added
        settings = make_settings("quick").to_dict()
        settings["players"] = 2
        settings["round_limit"] = 2
        status, game, _headers = web.request(
            "POST", "/api/games",
            {"settings": settings,
             "seats": [{"kind": "llm", "name": "Model", "model_id": added["id"]},
                       {"kind": "person", "name": "Ada"}],
             "cloud_requests": 5},
            token=web.admin_token)
        assert status == 201, game
        page = _open_host(web, game)
        restartable["restart"]()
        expect(page.locator("body")).to_contain_text("Paused.", timeout=10000)
        go_on = page.get_by_role("button", name="Paused, go on")
        expect(go_on).to_be_visible(timeout=10000)

        # the server's refusal never reaches the host as an error: a dialog asks instead
        go_on.click()
        dialog = page.locator("dialog[open]")
        expect(dialog).to_be_visible(timeout=8000)
        expect(dialog).to_contain_text("Paid model limit")
        expect(dialog).to_contain_text("Paid model: at most")
        expect(dialog).to_contain_text("questions in this game")
        expect(dialog).to_contain_text(WORDS)
        expect(page.get_by_text("cloud_requests")).to_have_count(0)
        web.screenshot_page(page, "cloud-limit-restart-dialog")

        # letting it go leaves the game as it is: still paused, no error
        dialog.get_by_role("button", name="Cancel").click()
        expect(dialog).to_have_count(0)
        expect(go_on).to_be_visible()

        # a new limit: the game goes on
        go_on.click()
        expect(dialog).to_be_visible(timeout=8000)
        dialog.get_by_label("questions in this game").fill("7")
        dialog.get_by_role("button", name="Give the limit").click()
        expect(page.get_by_role("button", name="Pause")).to_be_visible(timeout=10000)
        assert web.page_errors == []
    finally:
        pretend.stop()


def test_screenshots_two_themes_two_sizes(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend)
        for theme in ("grid", "light"):
            for viewport in ((1280, 800), (390, 844)):
                page = open_new_game(web, viewport=viewport, theme=theme)
                seat_as_llm(page, 2, model_id)
                box = page.locator(".s-cloud-box")
                expect(box).to_be_visible()
                expect(page.locator("#cloud-limit")).to_be_visible()
                web.screenshot_page(page, f"cloud-limit-{theme}-{viewport[0]}x{viewport[1]}")
                page.close()
        assert web.page_errors == []
    finally:
        pretend.stop()