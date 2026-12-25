"""Page after a server restart: connection lost, then back, paused, host goes on.

The server is a real subprocess, killed and started again on the same port and
data folder, so every browser connection dies the way it would in production.
"""

from __future__ import annotations

import os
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
from tests.web.conftest import WEB_DIR, Web

SRC_DIR = Path(__file__).resolve().parents[2] / "src"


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


def _quick(players=2):
    settings = make_settings("quick").to_dict()
    settings["players"] = players
    settings["round_limit"] = 2
    return settings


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


def _create(web, seats):
    status, data, _headers = web.request(
        "POST", "/api/games", {"settings": _quick(len(seats)), "seats": seats}, token=web.admin_token)
    assert status == 201, data
    return data


def _open(web, game, entry):
    page = web.new_page(viewport=(1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => {
          const {tokens} = await import('/js/api.js');
          const {store} = await import('/js/ui.js');
          tokens.save(id, entry);
          store.set('pactbreaker.guide.seen', true);
        }""", [game["id"], entry])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def test_host_page_survives_a_restart(restartable):
    web = restartable["fixture"]
    game = _create(web, [{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    page = _open(web, game, {"host": game["host_token"]})
    restartable["restart"]()
    expect(page.locator("body")).to_contain_text("The connection is lost. Trying again...", timeout=10000)
    expect(page.locator("body")).to_contain_text("Paused.", timeout=10000)
    expect(page.get_by_role("button", name="Paused, go on")).to_be_visible(timeout=10000)
    page.wait_for_timeout(2000)  # let the live stream catch up and clear the lost text
    web.screenshot_page(page, "restart-host-paused")
    page.get_by_role("button", name="Paused, go on").click()
    expect(page.get_by_role("button", name="Pause")).to_be_visible(timeout=10000)
    assert web.page_errors == []


def test_a_host_who_plays_goes_on_alone_after_a_restart(restartable):
    web = restartable["fixture"]
    game = _create(web, [{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    page = _open(web, game, {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]})
    restartable["restart"]()
    page.get_by_role("button", name="Paused, go on").click(timeout=15000)
    expect(page.get_by_role("button", name="Pause", exact=True)).to_be_visible(timeout=10000)
    assert "The host has to press" not in page.locator("body").inner_text()
    assert web.page_errors == []


def test_seat_page_reads_that_the_host_goes_on(restartable):
    web = restartable["fixture"]
    game = _create(web, [{"kind": "person", "name": "Ada"}, {"kind": "bot", "bot": "greedy", "name": "Bot"}])
    page = _open(web, game, {"seat": 0, "token": game["seat_tokens"]["0"]})
    restartable["restart"]()
    expect(page.locator("body")).to_contain_text("The connection is lost. Trying again...", timeout=10000)
    expect(page.locator("body")).to_contain_text("Paused. The host has to press the button to go on.",
                                                  timeout=10000)
    expect(page.get_by_role("button", name="Paused, go on")).to_have_count(0)
    page.wait_for_timeout(2000)
    web.screenshot_page(page, "restart-seat-paused")
    assert web.page_errors == []
