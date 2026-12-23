"""Fixture `web`: the real server with the real web/ folder, and pages of a headless browser."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from pactbreaker.bots import BOTS
from pactbreaker.server import GameServer

WEB_DIR = Path(__file__).resolve().parents[2] / "src" / "pactbreaker" / "web"
_VIEWPORTS = ((1280, 800), (820, 1180), (390, 844))


class Web:
    """Page helpers over one server and one browser."""

    def __init__(self, base_url, httpd, playwright, browser, tmp_path):
        self.base_url = base_url
        self.httpd = httpd
        self.admin_token = httpd.admin_token
        self.screenshot_dir = Path(tmp_path) / "screenshots"
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.console_errors = []
        self.page_errors = []
        self.pages = []
        self._contexts = []
        self._playwright = playwright
        self._browser = browser
        self.last_game = None

    def _track(self, page):
        def on_console(message):
            if message.type == "error":
                self.console_errors.append(message.text)

        def on_page_error(error):
            self.page_errors.append(str(error))

        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        self.pages.append(page)
        return page

    def new_page(self, viewport=(1280, 800), path="#/"):
        context = self._browser.new_context(
            viewport={"width": int(viewport[0]), "height": int(viewport[1])})
        self._contexts.append(context)
        page = self._track(context.new_page())
        if path is not None:
            page.goto(self.base_url + path)
            page.wait_for_load_state("domcontentloaded")
        return page

    def goto(self, path, viewport=None):
        if viewport is None:
            self.page.goto(self.base_url + path)
            self.page.wait_for_load_state("domcontentloaded")
            return self.page
        return self.new_page(viewport, path)

    def screenshot_page(self, page, name):
        path = self.screenshot_dir / f"{name}.png"
        page.screenshot(path=str(path))
        return path

    def screenshots(self, name, path="#/", viewports=_VIEWPORTS):
        made = []
        for viewport in viewports:
            page = self.new_page(viewport, path)
            page.wait_for_timeout(150)
            made.append(self.screenshot_page(page, f"{name}-{viewport[0]}x{viewport[1]}"))
        return made

    def request(self, method, path, body=None, token=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        def decode(raw, headers):
            if raw and "application/json" in headers.get("Content-Type", ""):
                return json.loads(raw)
            return raw.decode("utf-8", "replace") if raw else {}

        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, decode(response.read(), dict(response.headers)), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, decode(error.read(), dict(error.headers)), dict(error.headers)

    def new_game(self, seats=None, settings=None, **extra):
        from pactbreaker.settings import make as make_settings

        if seats is None:
            seats = ["bot", "bot"]
        if isinstance(seats, int):
            cycle = ["greedy", "defender", "random", "opportunist", "pacifist", "traitor"]
            seats = [cycle[i % len(cycle)] for i in range(seats)]
        normalized = []
        for i, seat in enumerate(seats):
            if isinstance(seat, dict):
                item = dict(seat)
                item.setdefault("name", f"Person {i + 1}" if item.get("kind") == "person" else f"Bot {i + 1}")
            elif isinstance(seat, str) and seat == "person":
                item = {"kind": "person", "name": f"Person {i + 1}"}
            elif isinstance(seat, str) and seat in BOTS:
                item = {"kind": "bot", "bot": seat, "name": f"Bot {i + 1}"}
            elif isinstance(seat, str) and seat == "bot":
                item = {"kind": "bot", "bot": "greedy", "name": f"Bot {i + 1}"}
            else:
                raise ValueError(f"seat {i} must be a spec dict, 'person', 'bot' or a bot name")
            normalized.append(item)
        if settings is None:
            settings_dict = make_settings("quick").to_dict()
        elif isinstance(settings, str):
            settings_dict = make_settings(settings).to_dict()
        else:
            settings_dict = dict(settings)
        settings_dict["players"] = len(normalized)
        status, data, _headers = self.request(
            "POST", "/api/games", {"settings": settings_dict, "seats": normalized, **extra}, token=self.admin_token)
        assert status == 201, f"new_game failed: {status} {data}"
        result = {**data, "seats": normalized, "settings": settings_dict}
        self.last_game = result
        return result

    def close(self):
        for page in self.pages:
            try:
                page.close()
            except Exception:
                pass
        for context in self._contexts:
            try:
                context.close()
            except Exception:
                pass
        try:
            self._browser.close()
        except Exception:
            pass
        try:
            self._playwright.stop()
        except Exception:
            pass


@pytest.fixture
def web(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(WEB_DIR))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    fixture = Web(f"http://127.0.0.1:{httpd.server_address[1]}", httpd, playwright, browser, tmp_path)
    fixture.page = fixture.new_page()
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
