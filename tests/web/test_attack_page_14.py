"""Page attack round 8: the host's new buttons and the last fixes.

Subjects: everything that changed in ``git diff 10ea56f HEAD --
src/pactbreaker/web`` — the host who also plays (``runsGame``,
``askHostNews``, the pause button and its short form on a phone),
replacing a player by an AI model or a bot (also the host's own seat,
a knocked-out one, during a pause, after a restart, a model that costs
money), freeing a seat and joining it again with the code (also twice,
also while that person is at the page or has to answer an offer),
changing and adding a model with and without a key, the Look window,
hidden settings in every preset, and the replay's sentences and pacts.

The proven mistakes are fixed; the rest are guards that were tried and held. Real server on a
port handed out by the system (port 0), real pages; boards are set
exactly through ``web.httpd.games()`` or driven through the API, never
left to luck. Every test carries ``pytest.mark.timeout(40)`` and aims
to stay under a few seconds.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pactbreaker import worldmap
from pactbreaker.settings import make as make_settings

from tests.pretend_llm import PretendLLM
from tests.web.conftest import WEB_DIR, Web
from tests.web.test_attack_page_13 import _open_replay_with_view, _json
from tests.web.test_cloud_limit import add_cloud_model
from tests.web.test_game import open_game, open_host, quick_settings
from tests.web.test_start import open_screen

pytestmark = pytest.mark.timeout(40)


# -- helpers -------------------------------------------------------------------

def add_model(web, name="Local", url="http://127.0.0.1:9/v1", model="m", cloud=False, key=None):
    body = {"name": name, "url": url, "model": model, "cloud": cloud}
    if key is not None:
        body["key"] = key
    status, data, _ = web.request("POST", "/api/models", body, token=web.admin_token)
    assert status == 201, data
    return data["id"]


def model_list(web):
    status, data, _ = web.request("GET", "/api/models", token=web.admin_token)
    assert status == 200, data
    return data["models"]


def record_of(web, game):
    return next(r for r in web.httpd.games() if r.id == game["id"])


def open_options(page):
    if page.locator(".g-options").is_hidden():
        page.get_by_role("button", name="Options").click()
    page.locator(".g-options").wait_for(state="visible", timeout=5000)


def set_admin(page, web):
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)


def act_as(web, game, seat, action):
    """One API action for `seat`, reading a fresh view first (never a stale number)."""
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, view
    status, answer, _ = web.request(
        "POST", f"/api/games/{game['id']}/act", {"number": view["number"], "action": action},
        token=game["seat_tokens"][str(seat)])
    assert status == 200, answer
    return answer


def drive_person_turns(web, game, seats=(0, 1), deadline=8.0):
    """Place (only) for the person seats, stopping as soon as a round-1 reinforce turn is reached."""
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        for seat in seats:
            status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
            if status != 200 or view.get("turn", {}).get("seat") != seat:
                continue
            if view.get("round") == 1 and view.get("phase") == "reinforce":
                return
            if view.get("phase") == "placement" and view.get("you", {}).get("facts", {}).get("armies_due"):
                land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == seat)
                act_as(web, game, seat, {"type": "place",
                                         "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]})
        time.sleep(0.1)
    raise AssertionError("no round-1 reinforce turn reached")


def open_seat_page(web, game, seat):
    page = web.new_page()
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => { const {tokens} = await import('/js/api.js'); tokens.save(id, entry); }""",
        [game["id"], {"seat": seat, "token": game["seat_tokens"][str(seat)]}])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


# -- host who also plays: pause and its short form ------------------------------

@pytest.mark.timeout(40)
def test_pause_button_uses_short_form_on_a_phone(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game, viewport=(390, 844))
    button = page.get_by_role("button", name="Pause", exact=True)
    button.wait_for(timeout=8000)
    assert button.bounding_box()["width"] <= 64
    assert page.evaluate("() => document.documentElement.scrollWidth") == 390
    button.click()
    page.get_by_role("button", name="Pausing...", exact=True).wait_for(timeout=8000)
    # finish the turn, so the pause takes effect
    view = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])[1]
    if view.get("turn", {}).get("seat") == 0 and view.get("phase") in ("placement", "reinforce"):
        land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == 0)
        act_as(web, game, 0, {"type": "place",
                             "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]})
    go_on = page.get_by_role("button", name="Paused, go on", exact=True)
    go_on.wait_for(timeout=8000)
    assert go_on.bounding_box()["width"] <= 110
    assert page.evaluate("() => document.documentElement.scrollWidth") == 390


@pytest.mark.timeout(40)
def test_stopped_go_on_button_uses_short_form_on_a_phone(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    web.request("POST", f"/api/games/{game['id']}/stop", token=game["host_token"])
    page = open_game(web, game, viewport=(390, 844))
    button = page.get_by_role("button", name="Go on", exact=True)
    button.wait_for(timeout=8000)
    assert button.bounding_box()["width"] <= 110
    assert page.evaluate("() => document.documentElement.scrollWidth") == 390


# -- replacing a player ----------------------------------------------------------

@pytest.mark.timeout(40)
def test_replace_during_pause_changes_the_seat_but_stays_pausing(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    web.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])
    page = open_host(web, game)
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_label("Seat to replace").select_option("1")
    dialog.get_by_label("Who takes over").select_option("bot:defender")
    dialog.get_by_role("button", name="Replace", exact=True).click()
    page.wait_for_timeout(700)
    assert record_of(web, game).seats[1].get("bot") == "defender"
    assert record_of(web, game).status()["state"] in ("pausing", "paused")  # paused at once when no person has the turn


@pytest.mark.timeout(40)
def test_replace_does_not_offer_a_knocked_out_seat(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    web.request("POST", f"/api/games/{game['id']}/pause", token=game["host_token"])
    record_of(web, game).game.state.players[1].alive = False
    page = open_host(web, game)
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    assert dialog.get_by_label("Seat to replace").locator("option").all_inner_texts() == ["Person 1 (seat 1)"]


@pytest.mark.timeout(40)
def test_replace_by_a_local_model(web):
    add_model(web, name="Helper")
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    set_admin(page, web)
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_label("Seat to replace").select_option("1")
    dialog.get_by_label("Who takes over").select_option(label="Helper")
    dialog.get_by_role("button", name="Replace", exact=True).click()
    page.wait_for_timeout(700)
    assert record_of(web, game).seats[1]["kind"] == "llm"


@pytest.mark.timeout(40)
def test_replace_by_a_cloud_model_when_the_game_has_a_limit(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend, name="Cloudy")
        game = web.new_game(seats=["person", {"kind": "llm", "name": "Model", "model_id": model_id}],
                            settings="quick", cloud_requests=50)
        page = open_game(web, game)
        set_admin(page, web)
        page.wait_for_function("() => document.querySelector('.g-paid')?.textContent.includes('of 50')", timeout=8000)
        open_options(page)
        page.get_by_role("button", name="Replace a player").click()
        dialog = page.locator("dialog[open]")
        dialog.wait_for(timeout=5000)
        assert "Cloudy (costs money)" in dialog.get_by_label("Who takes over").locator("option").all_inner_texts()
    finally:
        pretend.stop()


@pytest.mark.timeout(40)
def test_replace_does_not_offer_a_cloud_model_without_a_limit(web):
    add_model(web, name="Cloudy", cloud=True, key="secret123")
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    set_admin(page, web)
    page.wait_for_timeout(600)
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    options = dialog.get_by_label("Who takes over").locator("option").all_inner_texts()
    assert options and all("costs money" not in option for option in options), options


@pytest.mark.timeout(40)
def test_duplicate_model_names_are_tellable_apart_in_replace(web):
    add_model(web, name="Same", url="http://127.0.0.1:9/v1a", model="m-a")
    add_model(web, name="Same", url="http://127.0.0.1:9/v1b", model="m-b")
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    set_admin(page, web)
    page.wait_for_timeout(500)
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.wait_for(timeout=5000)
    options = dialog.get_by_label("Who takes over").locator("option").all_inner_texts()
    assert "Same, m-a" in options and "Same, m-b" in options, options


@pytest.mark.timeout(40)
def test_replace_own_seat_keeps_the_host_page(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    page = open_game(web, game)  # seat 0 + host, as startGame stores them
    open_options(page)
    page.get_by_role("button", name="Replace a player").click()
    dialog = page.locator("dialog[open]")
    dialog.get_by_label("Seat to replace").select_option("0")
    dialog.get_by_label("Who takes over").select_option("bot:defender")
    dialog.get_by_role("button", name="Replace", exact=True).click()
    page.wait_for_timeout(1500)
    assert "You no longer have access" not in page.locator(".g-status").inner_text()
    assert page.evaluate("""async ([id]) => {
      const {api} = await import('/js/api.js');
      try { const v = await api.view(id); return v.you?.role; } catch (e) { return e.code; } }""",
                         [game["id"]]) == "host"
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=8000)


@pytest.mark.timeout(40)
def test_paid_questions_line_goes_away_when_cloud_seat_becomes_bot(web):
    pretend = PretendLLM(characters=("pretend-good",), delay=0.01).start()
    try:
        model_id = add_cloud_model(web, pretend, name="Cloudy")
        game = web.new_game(seats=["person", {"kind": "llm", "name": "Model", "model_id": model_id}],
                            settings="quick", cloud_requests=50)
        page = open_game(web, game)
        set_admin(page, web)
        page.wait_for_function("() => document.querySelector('.g-paid')?.textContent.includes('of 50')", timeout=8000)
        open_options(page)
        page.get_by_role("button", name="Replace a player").click()
        dialog = page.locator("dialog[open]")
        dialog.get_by_label("Seat to replace").select_option("1")
        dialog.get_by_label("Who takes over").select_option("bot:defender")
        dialog.get_by_role("button", name="Replace", exact=True).click()
        page.wait_for_timeout(900)
        host_view = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]
        assert "cloud" not in host_view
        assert page.locator(".g-paid").count() == 0
    finally:
        pretend.stop()


# -- replace after a restart of the server --------------------------------------

def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _start_server(data_dir, port):
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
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


@pytest.mark.timeout(40)
def test_replace_after_a_server_restart(web, tmp_path):
    data_dir = tmp_path / "restart-data"
    port = _free_port()
    proc = _start_server(data_dir, port)
    try:
        admin = (data_dir / "admin-token").read_text(encoding="utf-8").strip()
        stub = type("Stub", (), {"admin_token": admin})()
        restart_web = Web(f"http://127.0.0.1:{port}", stub, web._browser, tmp_path)
        try:
            settings = make_settings("quick").to_dict()
            settings["players"] = 2
            status, game, _ = restart_web.request(
                "POST", "/api/games",
                {"settings": settings,
                 "seats": [{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}]},
                token=admin)
            assert status == 201, game
            _stop_server(proc)
            proc = _start_server(data_dir, port)
            page = restart_web.new_page(path=None)
            page.goto(restart_web.base_url + "#/")
            page.wait_for_load_state("domcontentloaded")
            page.evaluate(
                """async ([id, host]) => { const {tokens} = await import('/js/api.js'); tokens.save(id, {host}); }""",
                [game["id"], game["host_token"]])
            page.goto(restart_web.base_url + f"#/game/{game['id']}")
            page.locator(".g-map svg").wait_for(timeout=10000)
            page.get_by_role("button", name="Options").click()
            page.locator(".g-options").wait_for(state="visible", timeout=5000)
            page.get_by_role("button", name="Replace a player").click()
            dialog = page.locator("dialog[open]")
            dialog.get_by_label("Seat to replace").select_option("1")
            dialog.get_by_label("Who takes over").select_option("bot:defender")
            dialog.get_by_role("button", name="Replace", exact=True).click()
            page.wait_for_timeout(700)
            status, view, _ = restart_web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])
            assert status == 200 and view["status"]["state"] == "paused", view
            assert view["status"]["message"] == "a seat was replaced: the game no longer counts", view
        finally:
            restart_web.close()
    finally:
        _stop_server(proc)


# -- freeing a seat and joining again --------------------------------------------

@pytest.mark.timeout(40)
def test_free_a_seat_twice_shows_the_code_both_times(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    page = open_game(web, game)
    for _ in range(2):
        open_options(page)
        page.get_by_role("button", name="Free a seat").click()
        dialog = page.locator("dialog[open]")
        dialog.wait_for(timeout=5000)
        assert dialog.get_by_label("Seat to free").locator("option").count() == 1  # never my own
        dialog.get_by_role("button", name="Free the seat").click()
        freed = page.locator("dialog[open]", has_text="The seat is free")
        freed.wait_for(timeout=8000)
        room = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["room"]
        assert room in freed.inner_text()
        freed.get_by_role("button", name="Close").click()
        page.wait_for_timeout(300)


@pytest.mark.timeout(40)
def test_freed_victim_loses_the_turn_panel(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    victim = open_seat_page(web, game, 1)
    victim.wait_for_timeout(600)
    host = open_host(web, game)
    open_options(host)
    host.get_by_role("button", name="Free a seat").click()
    dialog = host.locator("dialog[open]")
    dialog.get_by_label("Seat to free").select_option("1")
    dialog.get_by_role("button", name="Free the seat").click()
    host.locator("dialog[open]", has_text="The seat is free").wait_for(timeout=8000)
    victim.wait_for_function("() => document.querySelector('.g-status')?.textContent.includes('no longer have access')",
                             timeout=8000)
    assert victim.locator(".g-turn").is_hidden()


@pytest.mark.timeout(40)
def test_freed_victim_chat_compose_goes_away_while_waiting(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    drive_person_turns(web, game, deadline=8.0)
    # the first player to act in round 1 places, then writes to the other
    for seat in (0, 1):
        status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
        if view.get("turn", {}).get("seat") == seat and view.get("round") == 1 and view.get("phase") == "reinforce":
            land = next(i for i, entry in enumerate(view["territories"]) if entry["owner"] == seat)
            act_as(web, game, seat, {"type": "place",
                                     "placements": [{"territory": land, "armies": view["you"]["facts"]["armies_due"]}]})
            act_as(web, game, seat, {"type": "message", "to": 1 - seat, "text": "Hello?"})
            victim_seat = 1 - seat
            break
    else:
        raise AssertionError("no round-1 reinforce turn found")
    victim = open_seat_page(web, game, victim_seat)
    victim.get_by_role("button", name="Read and reply").wait_for(timeout=8000)
    host = open_host(web, game)
    open_options(host)
    host.get_by_role("button", name="Free a seat").click()
    dialog = host.locator("dialog[open]")
    dialog.get_by_label("Seat to free").select_option(str(victim_seat))
    dialog.get_by_role("button", name="Free the seat").click()
    host.locator("dialog[open]", has_text="The seat is free").wait_for(timeout=8000)
    victim.wait_for_function("() => document.querySelector('.g-status')?.textContent.includes('no longer have access')",
                             timeout=8000)
    assert victim.get_by_role("button", name="Send reply").count() == 0
    assert "Answer these first" not in victim.locator(".g-chatwrap").inner_text()


def _join_page(web, room):
    page = web.new_page()
    page.goto(web.base_url + f"#/join/{room}")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(800)
    return page


@pytest.mark.timeout(40)
def test_joining_twice_in_the_same_browser_goes_straight_to_the_game(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    web.request("POST", f"/api/games/{game['id']}/free", {"seat": 1}, token=game["host_token"])
    room = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["room"]
    page = _join_page(web, room)
    page.get_by_label("Your name").fill("Guest")
    page.get_by_role("button", name="Join the game").click()
    page.wait_for_url(lambda url: "#/game/" in url, timeout=10000)
    page.goto(web.base_url + f"#/join/{room}")
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1000)
    assert "#/game/" in page.url


@pytest.mark.timeout(40)
def test_second_browser_joining_same_seat_is_told_to_look_up_again(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    web.request("POST", f"/api/games/{game['id']}/free", {"seat": 1}, token=game["host_token"])
    room = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]["room"]
    first = _join_page(web, room)
    second = _join_page(web, room)
    first.get_by_label("Your name").fill("Alice")
    first.get_by_role("button", name="Join the game").click()
    first.wait_for_url(lambda url: "#/game/" in url, timeout=10000)
    second.get_by_label("Your name").fill("Bob")
    second.get_by_role("button", name="Join the game").click()
    second.locator(".toast", has_text="this seat is taken").wait_for(timeout=8000)
    assert "Every seat is taken" in second.locator("body").inner_text() or \
        second.get_by_role("button", name="Look it up").is_visible()


# -- changing and adding models ---------------------------------------------------

@pytest.mark.timeout(40)
def test_change_cloud_model_without_a_key_reopens_with_the_form(web):
    add_model(web, name="Cloudy", cloud=True, key="secret123")
    page = open_screen(web, "#/models")
    card = page.locator(".s-model-card").filter(has_text="Cloudy")
    card.wait_for(timeout=5000)
    card.get_by_role("button", name="Change").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    assert dialog.get_by_label("Key").count() == 1
    dialog.get_by_role("button", name="Make the new card").click()
    page.locator(".toast", has_text="cloud service needs a key").wait_for(timeout=5000)
    assert page.locator("dialog[open]").count() == 1
    assert [m["name"] for m in model_list(web)] == ["Cloudy"]


@pytest.mark.timeout(40)
def test_change_cloud_model_with_a_new_key_keeps_it(web):
    add_model(web, name="Cloudy", cloud=True, key="secret123")
    page = open_screen(web, "#/models")
    card = page.locator(".s-model-card").filter(has_text="Cloudy")
    card.wait_for(timeout=5000)
    card.get_by_role("button", name="Change").click()
    dialog = page.locator("dialog")
    dialog.get_by_label("Key").fill("new-secret")
    dialog.get_by_role("button", name="Make the new card").click()
    dialog.get_by_role("button", name="Change it").click()
    page.wait_for_timeout(800)
    models = model_list(web)
    assert len(models) == 1 and models[0]["has_key"] is True
    assert "new-secret" in open(os.path.join(web.httpd.data_dir, "models.json")).read()


@pytest.mark.timeout(40)
def test_add_via_seat_dialog_cloud_without_a_key_is_blocked(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    row = page.locator(".s-seats .s-seat-row").nth(1)
    row.get_by_label("Seat 2: who sits here").select_option("llm")
    row.get_by_role("button", name="Add a model").click()
    dialog = page.locator("dialog")
    dialog.wait_for(timeout=5000)
    dialog.get_by_label("Where does it live").select_option("cloud")
    assert dialog.get_by_label("Key").count() == 1
    dialog.get_by_label("Name", exact=True).fill("SeatCloud")
    dialog.get_by_label("Address").fill("http://127.0.0.1:9/v1")
    dialog.get_by_label("Model name").fill("m")
    dialog.get_by_role("button", name="Add the model").click()
    page.locator(".toast", has_text="cloud service needs a key").wait_for(timeout=5000)
    assert model_list(web) == []
    dialog.get_by_label("Key").fill("k1")
    dialog.get_by_role("button", name="Add the model").click()
    page.wait_for_timeout(800)
    models = model_list(web)
    assert len(models) == 1 and models[0]["cloud"] and models[0]["has_key"]


# -- Look window -------------------------------------------------------------------

@pytest.mark.timeout(40)
def test_look_dialog_marks_the_choice_and_it_stays_after_a_reload(web):
    page = open_screen(web, "#/")
    page.get_by_role("button", name="Look").click()
    page.wait_for_timeout(600)
    dialog = page.locator("dialog[open]")
    assert dialog.locator(".s-look").count() == 5
    dialog.locator(".s-look", has_text="Light").click()
    assert dialog.locator(".s-look", has_text="Light").get_attribute("aria-pressed") == "true"
    assert dialog.locator(".s-look", has_text="Grid").get_attribute("aria-pressed") == "false"
    dialog.get_by_role("button", name="Close").click()
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("button", name="Look").click()
    page.wait_for_timeout(600)
    assert page.locator("dialog[open]").locator(".s-look", has_text="Light").get_attribute("aria-pressed") == "true"


@pytest.mark.timeout(40)
def test_look_dialog_fits_a_phone(web):
    page = open_screen(web, "#/", viewport=(390, 844))
    page.get_by_role("button", name="Look").click()
    page.wait_for_timeout(600)
    assert page.locator("dialog[open]").locator(".s-look").count() == 5
    assert page.evaluate("() => document.documentElement.scrollWidth") == 390


# -- hidden settings in every preset -----------------------------------------------

def _start_preset_sent_settings(page, name):
    seen = []
    page.on("request", lambda req: seen.append(req)
            if req.method == "POST" and req.url.rstrip("/").endswith("/api/games") else None)
    page.get_by_role("button", name=name, exact=True).click()
    page.wait_for_timeout(900)
    assert not page.get_by_role("button", name="Start", exact=True).is_disabled(), name
    page.get_by_role("button", name="Start", exact=True).click()
    page.wait_for_url(lambda url: "#/game/" in url, timeout=12000)
    assert len(seen) == 1
    return json.loads(seen[0].post_data)["settings"]


@pytest.mark.timeout(40)
def test_pure_strategy_sends_its_own_hidden_values(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    sent = _start_preset_sent_settings(page, "Pure strategy")
    assert sent["messages_per_turn"] == 0 and sent["public_messages_per_turn"] == 0
    assert sent["pacts"] is False and sent["secret_pacts"] is False
    assert sent["stakes"] is False and sent["sweeteners"] is False and sent["max_stake"] == 0


@pytest.mark.timeout(40)
def test_snake_pit_sends_stakes_off(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    sent = _start_preset_sent_settings(page, "Snake pit")
    assert sent["secret_pacts"] is True and sent["stakes"] is False
    assert sent["sweeteners"] is False and sent["max_stake"] == 0


@pytest.mark.timeout(40)
def test_quick_and_duel_sends_their_hidden_values(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    quick = _start_preset_sent_settings(page, "Quick")
    assert quick["win_mode"] == "round_limit" and quick["round_limit"] == 12 and quick["final_plague_round"] == 0
    page.goto(web.base_url + "#/new")
    page.wait_for_load_state("domcontentloaded")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    duel = _start_preset_sent_settings(page, "Duel")
    assert duel["players"] == 2 and duel["round_limit"] == 0


# -- replay: sentences and pacts ---------------------------------------------------

def _replay_view(events, seats=None):
    return {"settings": {}, "world": _json(worldmap.small_map().to_dict()),
            "seats": seats or [{"seat": 0, "name": "Ana", "kind": "bot", "bot": "greedy"},
                               {"seat": 1, "name": "Ben", "kind": "bot", "bot": "defender"}],
            "events": events,
            "you": {"seat": 0, "role": "seat", "allowed": [], "waiting": [], "minds_open": True, "facts": None},
            "phase": "over", "winner": None, "round": 2}


def _started(names):
    return {"no": 1, "round": 1, "turn_no": 0, "seat": 0, "type": "game_started", "visible_to": None,
            "data": {"order": list(range(len(names))), "owner": [0, 0, 1, 1][:len(names) * 2],
                     "armies": [2] * len(names) * 2, "names": names}}


@pytest.mark.timeout(40)
def test_replay_narration_stays_correct_when_stepping_back_and_forth(web):
    events = [
        _started(["Ana", "Ben"]),
        {"no": 2, "round": 1, "turn_no": 0, "seat": 0, "type": "turn_started", "visible_to": None,
         "data": {"armies_due": 1, "best_chance": 0.5}},
        {"no": 3, "round": 1, "turn_no": 0, "seat": 0, "type": "pact_signed", "visible_to": None,
         "data": {"pact_id": 0, "a": 0, "b": 1,
                  "terms": {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {}, "sweeteners": {}}}},
        {"no": 4, "round": 2, "turn_no": 1, "seat": 1, "type": "pact_ended", "visible_to": None,
         "data": {"pact_id": 0, "reason": "time", "kept": [0, 1]}},
    ]
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _replay_view(events))
    want = "Ana and Ben's ceasefire pact ended: time ran out."
    assert want in web.page.locator(".a-narration").inner_text()
    for _ in range(3):
        web.page.get_by_role("button", name="Next event").click()
    assert want in web.page.locator(".a-narration").inner_text()
    for _ in range(3):
        web.page.get_by_role("button", name="Previous event").click()
    assert want in web.page.locator(".a-narration").inner_text()


@pytest.mark.timeout(40)
def test_replay_pacts_scores_count_the_keeper_of_a_broken_pact(web):
    events = [
        _started(["Ana", "Ben", "Cleo"]),
        {"no": 2, "round": 1, "turn_no": 0, "seat": 0, "type": "pact_signed", "visible_to": None,
         "data": {"pact_id": 0, "a": 0, "b": 1,
                  "terms": {"kind": "joint_target", "target": 2, "rounds": 3, "secret": False,
                            "stakes": {"0": 2, "1": 2}, "sweeteners": {}}}},
        {"no": 3, "round": 4, "turn_no": 0, "seat": 0, "type": "pact_broken", "visible_to": None,
         "data": {"pact_id": 0, "by": 0, "victim": 1,
                  "terms": {"kind": "joint_target", "target": 2, "rounds": 3,
                            "stakes": {"0": 2, "1": 2}, "sweeteners": {}}, "why": "joint_target"}},
        {"no": 4, "round": 4, "turn_no": 0, "seat": 1, "type": "pact_ended", "visible_to": None,
         "data": {"pact_id": 0, "reason": "time", "kept": [1]}},
    ]
    seats = [{"seat": i, "name": name, "kind": "bot", "bot": "greedy"} for i, name in enumerate(["Ana", "Ben", "Cleo"])]
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _replay_view(events, seats))
    web.page.locator(".a-tab", has_text="Pacts").click()
    web.page.locator(".a-pact-scores").wait_for(timeout=8000)
    text = web.page.locator(".a-pact-scores").inner_text()
    assert "Ana: kept 0, broken 1" in text and "Ben: kept 1, broken 0" in text, text


@pytest.mark.timeout(40)
def test_replay_pacts_tab_counts_a_break_without_a_seen_signing(web):
    events = [
        _started(["Ana", "Ben", "Cleo"]),
        {"no": 2, "round": 2, "turn_no": 0, "seat": 0, "type": "pact_broken", "visible_to": None,
         "data": {"pact_id": 0, "by": 0, "victim": 1,
                  "terms": {"kind": "ceasefire", "rounds": 3, "secret": True,
                            "stakes": {"0": 2, "1": 2}, "sweeteners": {}}, "why": "attack"}},
    ]
    seats = [{"seat": i, "name": name, "kind": "bot", "bot": "greedy"} for i, name in enumerate(["Ana", "Ben", "Cleo"])]
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _replay_view(events, seats))
    web.page.locator(".a-tab", has_text="Pacts").click()
    web.page.wait_for_function(
        "() => document.querySelector('.a-pact-scores')?.textContent.includes('broken 1')", timeout=2500)
    assert "No pacts were signed" not in web.page.locator('section[aria-label="Pacts"]').inner_text()


_HIGHLIGHTS_HTML = """<!doctype html><html><body><script type="module">
const hl = await import('/js/highlights.js');
const ev = (no, rnd, who, typ, data) => ({no, round: rnd, turn_no: 1, seat: who, type: typ, visible_to: null, data});
window.__both = hl.highlights([
  ev(1, 1, 0, "game_started", {names: ["Ana", "Ben", "Cleo"]}),
  ev(2, 1, 0, "pact_signed", {pact_id: 0, a: 0, b: 1, terms: {kind: "joint_target", target: 2, rounds: 3, secret: false, stakes: {0: 3, 1: 2}, sweeteners: {}}}),
  ev(3, 4, 0, "pact_broken", {pact_id: 0, by: 0, victim: 1, terms: {kind: "joint_target", target: 2, rounds: 3, stakes: {0: 3, 1: 2}, sweeteners: {}}, why: "joint_target"}),
  ev(4, 4, 1, "pact_broken", {pact_id: 0, by: 1, victim: 0, terms: {kind: "joint_target", target: 2, rounds: 3, stakes: {0: 3, 1: 2}, sweeteners: {}}, why: "joint_target"}),
  ev(5, 4, 1, "pact_ended", {pact_id: 0, reason: "time", kept: []}),
], ["Ana", "Ben", "Cleo"]);
window.__done = true;
</script></body></html>"""


class _PureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/js/"):
            body, ctype = (WEB_DIR / self.path[1:]).read_bytes(), "text/javascript"
        else:
            body, ctype = _HIGHLIGHTS_HTML.encode(), "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.timeout(40)
def test_highlights_joint_target_broken_by_both_says_no_payment(browser):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _PureHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/")
        page.wait_for_function("window.__done === true", timeout=10000)
        broken = [entry for entry in page.evaluate("window.__both") if "breaks" in entry["title"]]
        assert len(broken) == 1 and "went to" not in broken[0]["text"], broken
    finally:
        httpd.shutdown()
        thread.join(timeout=5)
