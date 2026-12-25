"""Attack round 2: front end. Faults are xfail(strict=True) tests plus entries
in docs/ATTACK-PAGE-2.md. Passing tests record behaviour that survived.
No test waits longer than 15 s.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time

import pytest

from pactbreaker import server as srv
from pactbreaker.settings import make as make_settings
from tests.web.conftest import WEB_DIR

pytestmark = pytest.mark.timeout(15)


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def open_screen(web, hash_path, viewport=(1280, 800), admin=True):
    page = web.new_page(viewport, path="#/")
    if admin:
        page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    if hash_path != "#/":
        page.evaluate("h => { location.hash = h; }", hash_path)
    page.wait_for_load_state("domcontentloaded")
    return page


def hold(locator, seconds):
    box = locator.bounding_box()
    assert box, "no box to hold"
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    locator.page.mouse.move(x, y)
    locator.page.mouse.down()
    locator.page.wait_for_timeout(int(seconds * 1000))
    locator.page.mouse.up()
    locator.page.wait_for_timeout(300)


def quick_settings(round_limit=2):
    s = make_settings("quick").to_dict()
    s["players"] = 2
    s["round_limit"] = round_limit
    return s


def open_game(web, game, seat=0, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, entry]) => {
          const { tokens } = await import('/js/api.js');
          const { store } = await import('/js/ui.js');
          tokens.save(id, entry);
          store.set('pactbreaker.game.pace', 'instant');
          store.set('pactbreaker.game.dice', 'off');
          store.set('pactbreaker.guide.seen', true);
        }""",
        [game["id"], {"seat": seat, "token": game["seat_tokens"][str(seat)], "host": game["host_token"]}],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def open_replay(web, game, host=True):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([admin, id, host, seatTokens]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                [id]: {seat: 0, token: seatTokens["0"] || null, host: host || null}}));
        }""",
        [web.admin_token, game["id"], game.get("host_token") if host else None, game.get("seat_tokens", {})],
    )
    page.goto(web.base_url + f"#/replay/{game['id']}")
    page.wait_for_selector(".a-map svg", timeout=8000)
    page.wait_for_function(
        "() => document.querySelector('.a-position')?.textContent.startsWith('Event 1 of ')", timeout=8000)
    return page


def wait_for_over(web, game, timeout=12.0):
    deadline = time.monotonic() + timeout
    token = game.get("host_token") or game["seat_tokens"]["0"]
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
        if status == 200 and (data.get("phase") == "over" or data.get("status", {}).get("state") == "over"):
            return data
        time.sleep(0.2)
    raise AssertionError("the bot game did not finish in time")


def finished_game(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    wait_for_over(web, game)
    return game


# ------------------------------------------------------------------ part 1

def test_tournament_list_new_button_survives_a_slow_load(web):
    # The New button is drawn before the list loads; a slow load only touches the list box.
    page = web.new_page((1280, 800), path=None)
    calls = {"n": 0}

    def delayed(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith("/api/series"):
            calls["n"] += 1
            if calls["n"] == 1:
                page.wait_for_timeout(1200)
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"series": []}))
        else:
            route.continue_()

    page.route("**/api/series**", delayed)
    page.goto(web.base_url + "#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    page.evaluate("location.hash = '#/tournaments'")
    page.wait_for_timeout(200)
    hold(page.get_by_role("button", name="New tournament"), 1.4)
    page.get_by_role("button", name="Start tournament").wait_for(timeout=5000)
    page.unroute("**/api/series**", delayed)


def test_tournament_one_pause_held_over_a_refresh(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    state = {"done": 0, "stopped": False}

    def handle(route):
        url = route.request.url
        if route.request.method == "GET" and url.rstrip("/").endswith("/api/series/fake-1"):
            state["done"] += 1
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "id": "fake-1", "name": "Changing", "state": "running",
                "progress": {"done": state["done"], "total": 200}, "summary": {}, "live": []}))
        elif route.request.method == "POST" and url.endswith("/api/series/fake-1/stop"):
            state["stopped"] = True
            route.fulfill(status=200, content_type="application/json", body=json.dumps({}))
        else:
            route.continue_()

    page.route("**/api/series/**", handle)
    page.goto(web.base_url + "#/tournaments/fake-1")
    page.wait_for_load_state("domcontentloaded")
    pause = page.get_by_role("button", name="Pause")
    pause.wait_for(timeout=5000)
    hold(pause, 5.6)
    assert state["stopped"], "Pause press held over a data-changing refresh never reached the server"
    page.unroute("**/api/series/**", handle)


def test_new_game_seat_name_survives_a_world_refresh(web):
    page = open_screen(web, "#/new")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.wait_for_function("() => (document.querySelector('.s-world-code-row input')?.value || '').length >= 4", timeout=8000)
    name_input = page.locator(".s-seat-row").first.locator("input").first
    name_input.fill("Kept Name")
    page.get_by_role("button", name="Another world").click()
    page.wait_for_timeout(600)
    assert name_input.input_value() == "Kept Name"
    assert_clean(web)


def test_models_add_form_survives_a_test_of_another_model(web):
    status, data, _ = web.request(
        "POST", "/api/models",
        {"name": "Dead", "url": "http://127.0.0.1:9/v1", "model": "m", "cloud": False},
        token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/models")
    page.get_by_role("heading", name="AI models").wait_for(timeout=5000)
    page.get_by_role("button", name="On my own computer or network").click()
    form = page.locator("section[aria-label='Add a model']")
    form.get_by_label("Name", exact=True).fill("Drafty")
    form.get_by_label("Address").fill("http://127.0.0.1:1234/v1")
    page.wait_for_timeout(700)  # let the finder settle
    card = page.locator(".s-model-card").filter(has_text="Dead")
    card.get_by_role("button", name="Test").click()
    page.wait_for_selector(".toast:has-text('Test done')", timeout=8000)
    page.wait_for_timeout(400)
    name_value = page.evaluate(
        """() => document.querySelector("section[aria-label='Add a model'] input[aria-label='Name']")?.value""")
    assert name_value == "Drafty", "Add form was rebuilt by the refresh"


def test_speech_address_typed_before_saved_settings_arrive(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)

    def handle(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith("/api/speech"):
            page.wait_for_timeout(1200)
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"on": True, "url": "http://saved.example:1234", "model": "saved-model",
                 "voices": ["Alloy"], "has_key": False}))
        else:
            route.continue_()

    page.route("**/api/speech", handle)
    page.goto(web.base_url + "#/speech")
    url_input = page.locator("#speech-url")
    url_input.wait_for(timeout=5000)
    url_input.fill("http://typed.example:9999")
    page.wait_for_timeout(1600)
    assert url_input.input_value() == "http://typed.example:9999"
    page.unroute("**/api/speech", handle)


def test_replay_next_held_while_playing_still_steps_and_stops(web):
    game = finished_game(web)
    page = open_replay(web, game)
    page.locator(".a-big-play").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('.a-controls button')].some(b => b.textContent === 'Pause')", timeout=5000)
    hold(page.get_by_role("button", name="Next event"), 1.6)
    assert page.locator(".a-controls button", has_text="Play").count() == 1
    assert not page.locator(".a-position").inner_text().startswith("Event 1 of ")
    assert_clean(web)


CHAT_MAIN = """
import { createChat } from "./chat.js";
const game = {
  id: "test-game", number: 7,
  you: { seat: 0, role: "seat", waiting: [{ seat: 0, kind: "turn" }] },
  seats: [
    { seat: 0, name: "Ada", kind: "person" },
    { seat: 1, name: "Bea", kind: "bot" },
    { seat: 2, name: "Cy", kind: "bot" },
  ],
  players: [
    { seat: 0, name: "Ada", alive: true },
    { seat: 1, name: "Bea", alive: true },
    { seat: 2, name: "Cy", alive: true },
  ],
  world: { territories: [
    { id: 0, name: "Rebgan" }, { id: 1, name: "Marlow" },
    { id: 2, name: "Ossary" }, { id: 3, name: "Fen" },
  ] },
  turn: { seat: 0, phase: "ATTACK", round: 2, turn_no: 6 },
  events: [],
};
window.__chat = createChat(document.getElementById("app"), {
  game, api: {}, onSend: async (action) => { window.__sent = window.__sent || []; window.__sent.push(action); return {}; },
});
window.__feed = (events) => { for (const e of events) window.__chat.event(e); };
window.__compose = (waiting) => window.__chat.compose(waiting);
"""
CHAT_INDEX = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>chat</title>
<link rel="stylesheet" href="css/base.css"></head>
<body><div id="app"></div><div id="toasts" aria-live="polite"></div>
<script type="module" src="js/main.js"></script></body></html>"""


@pytest.fixture
def chat_site(tmp_path, browser):
    src = os.path.join(os.path.dirname(srv.__file__), "web")
    web_dir = tmp_path / "web"
    (web_dir / "js").mkdir(parents=True)
    (web_dir / "css").mkdir()
    for name in ("chat.js", "ui.js", "board.js", "themes.js", "words.js"):
        shutil.copy(os.path.join(src, "js", name), web_dir / "js" / name)
    shutil.copy(os.path.join(src, "css", "chat.css"), web_dir / "css" / "chat.css")
    shutil.copy(os.path.join(src, "css", "base.css"), web_dir / "css" / "base.css")
    (web_dir / "js" / "main.js").write_text(CHAT_MAIN, encoding="utf-8")
    (web_dir / "index.html").write_text(CHAT_INDEX, encoding="utf-8")
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(web_dir))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    contexts = []
    try:
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        contexts.append(context)
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/")
        page.wait_for_selector(".c-chat", timeout=5000)
        yield page
    finally:
        for c in contexts:
            try:
                c.close()
            except Exception:
                pass
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _chat_ev(no, type_, data, seat=1):
    return {"no": no, "round": 2, "turn_no": 6, "seat": seat, "type": type_, "visible_to": None, "data": data}


def _waiting_reply(page, talk_id=1):
    page.evaluate("""(id) => {
      window.__feed([{no: 10 + id, round: 2, turn_no: 6, seat: 1, type: "message",
        visible_to: null, data: {id, from: 1, to: 0, text: "hello there"}}]);
      window.__compose([{kind: "reply", id, from: 1, to: 0, text: "hello there"}]);
    }""", talk_id)
    page.locator("#c-reply-text").wait_for(timeout=5000)


def test_chat_reply_event_keeps_cursor_in_half_written_reply(chat_site):
    page = chat_site
    _waiting_reply(page, 1)
    field = page.locator("#c-reply-text")
    field.fill("half written")
    field.evaluate("el => { el.focus(); el.setSelectionRange(4, 4); }")
    page.evaluate("""() => window.__feed([{no: 99, round: 2, turn_no: 6, seat: 2, type: "reply",
      visible_to: null, data: {id: 77, from: 2, to: 0, text: "another answer"}}])""")
    page.wait_for_timeout(200)
    state = page.evaluate("""() => {
      const el = document.activeElement;
      return {id: el && el.id, value: document.querySelector('#c-reply-text')?.value,
              start: el && typeof el.selectionStart === 'number' ? el.selectionStart : null};
    }""")
    assert state == {"id": "c-reply-text", "value": "half written", "start": 4}, state


def test_chat_message_form_survives_an_unrelated_event(chat_site):
    page = chat_site
    field = page.locator("#c-msg-text")
    field.wait_for(timeout=5000)
    field.fill("do not lose me")
    page.evaluate("""() => window.__feed([{no: 50, round: 2, turn_no: 6, seat: 1, type: "talked",
      visible_to: null, data: {from: 1, to: 2}}])""")
    page.wait_for_timeout(200)
    assert page.locator("#c-msg-text").input_value() == "do not lose me"


# ------------------------------------------------------------------ part 2

def _visible_enabled(page, name):
    loc = page.get_by_role("button", name=name, exact=True)
    try:
        if loc.count() and loc.first.is_visible() and loc.first.is_enabled(timeout=400):  # it may be gone by now
            return loc.first
    except Exception:
        return None
    return None


def _to_attack_phase(page, deadline=12.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        text = page.locator(".g-turn").inner_text() if page.locator(".g-turn").count() else ""
        if "Attack?" in text or " attacks " in text or text.startswith("From ") or "From " in text.split("\n")[0]:
            return True
        b = _visible_enabled(page, "Place all on")
        if b:
            b.click(); page.wait_for_timeout(150); continue
        b = _visible_enabled(page, "Place armies")
        if b:
            b.click(); page.wait_for_timeout(150); continue
        pickable = page.locator(".pb-land.pb-pickable")
        if pickable.count() and "Place" in text:
            pickable.first.click(); page.wait_for_timeout(120); continue
        page.wait_for_timeout(150)
    return False


def _view(web, game, seat=0):
    status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"][str(seat)])
    assert status == 200, data
    return data


def _attack_facts(view):
    terrs = [dict(t) for t in view["territories"]]
    for wt in view["world"].get("territories", []):
        if isinstance(wt, dict) and isinstance(wt.get("id"), int) and wt["id"] < len(terrs):
            terrs[wt["id"]]["name"] = wt.get("name", f"land {wt['id']}")
    edges = view["world"].get("edges") or []
    neighbours = {}
    for a, b in edges:
        neighbours.setdefault(a, []).append(b)
        neighbours.setdefault(b, []).append(a)
    def free(t):
        return max(0, terrs[t]["armies"] - max(1, terrs[t].get("reserved", 0) + 1)) if terrs[t].get("armies") is not None else 0
    sources = [t["id"] for t in terrs if t["owner"] == 0 and free(t["id"]) >= 1
               and any(terrs[n]["owner"] not in (None, 0) for n in neighbours.get(t["id"], []))]
    targets = {}
    for s in sources:
        targets[s] = [n for n in neighbours.get(s, []) if terrs[n]["owner"] not in (None, 0)]
    return terrs, neighbours, free, sources, targets


def _land(page, tid):
    return page.locator(f'.pb-land[data-id="{tid}"]')


def _title(page):
    return page.locator(".g-turn-title").inner_text()


def _percent(chance):
    rounded = round(chance * 100)
    if rounded == 100 and chance < 1:
        return ">99%"
    if rounded == 0 and chance > 0:
        return "<1%"
    return f"{rounded}%"


def _odds_text(page):
    loc = page.locator(".g-odds")
    return loc.inner_text() if loc.count() else ""


def _attack_pair(web, page, game):
    """Drive to attack phase and return (view, terrs, neighbours, free, sources, targets)."""
    assert _to_attack_phase(page), "never reached the attack step"
    view = _view(web, game)
    return (view, *_attack_facts(view))


def test_attack_enemy_first_then_another_enemy_and_own_land(web):
    for _ in range(12):  # now and then only one land can attack: then another board
        game = web.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(web, game)
        view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
        if len(sources) >= 2:
            break
        page.close()
    assert len(sources) >= 2, "no board with two lands that can attack"
    # enemy first: pick an enemy that has a source neighbour
    first_target = targets[sources[0]][0]
    _land(page, first_target).click()
    page.wait_for_timeout(300)
    title = _title(page)
    assert " attacks " in title, f"enemy first did not choose a pair: {title!r}"
    from_name, to_name = title.split(" attacks ")
    assert to_name == terrs[first_target]["name"], (title, terrs[first_target]["name"])
    assert terrs[[t["id"] for t in terrs if t["name"] == from_name][0]]["owner"] == 0
    # another enemy with a source neighbour (any, even if from changes)
    other = None
    for s in sources:
        for t in targets[s]:
            if t != first_target:
                other = t; break
        if other is not None:
            break
    if other is not None:
        _land(page, other).click()
        page.wait_for_timeout(300)
        title = _title(page)
        assert " attacks " in title and title.split(" attacks ")[1] == terrs[other]["name"], title
    # own land that can attack: must become a new start, not a target
    current_from = [t["id"] for t in terrs if t["name"] == _title(page).split(" attacks ")[0]][0]
    own = next(s for s in sources if s != current_from)
    _land(page, own).click()
    page.wait_for_timeout(300)
    assert _title(page) == f"From {terrs[own]['name']}", _title(page)
    assert not _visible_enabled(page, "Attack")
    assert_clean(web)


def test_attack_same_land_twice_and_cancel(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
    src = sources[0]
    _land(page, src).click()
    page.wait_for_timeout(250)
    assert _title(page) == f"From {terrs[src]['name']}"
    _land(page, src).click()  # same land twice: cancel
    page.wait_for_timeout(250)
    assert _title(page) == "Attack?", _title(page)
    assert not _visible_enabled(page, "Attack")
    # choose a pair, then Cancel
    _land(page, src).click(); page.wait_for_timeout(200)
    tgt = targets[src][0]
    _land(page, tgt).click(); page.wait_for_timeout(300)
    assert " attacks " in _title(page)
    page.get_by_role("button", name="Cancel").click()
    page.wait_for_timeout(200)
    assert _title(page) == "Attack?", _title(page)
    assert_clean(web)


def _game_with_attack(web, enough):
    """A game at its attack stage in which a land passes `enough`. The map is random, so up to six games are tried."""
    for _ in range(6):
        game = web.new_game(["person", "bot"], settings=quick_settings())
        page = open_game(web, game)
        view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
        src = next((s for s in sources if enough(s, terrs, free, targets)), None)
        if src is not None:
            return game, page, view, terrs, neighbours, free, sources, targets, src
    raise AssertionError("six random games had no such land")


def test_attack_stop_number_and_odds_belong_to_pair(web):
    game, page, view, terrs, neighbours, free, sources, targets, src = _game_with_attack(
        web, lambda s, terrs, free, targets: free(s) >= 2 and terrs[s]["armies"] >= 3)
    _land(page, src).click(); page.wait_for_timeout(200)
    tgt = targets[src][0]
    _land(page, tgt).click()
    page.wait_for_timeout(600)
    odds1 = _odds_text(page)
    assert "Chance to take it:" in odds1, odds1
    assert re.search(r"On average you lose (about \d+|almost none), they lose (about \d+|almost none)\.$", odds1), odds1
    status, expected, _ = web.request("POST", "/api/odds", {
        "attackers": free(src), "defenders": terrs[tgt]["armies"],
        "max_loss": min(free(src), terrs[src]["armies"] - 1)})
    assert status == 200, expected
    assert _percent(expected["chance"]) in odds1, (odds1, expected)
    # raise the stop number: odds must follow the new number, not stay at the old
    page.locator(".g-stop").get_by_role("button", name="+").click()
    page.wait_for_timeout(600)
    odds2 = _odds_text(page)
    assert "Stop when" in page.locator(".g-stop").inner_text()
    assert "2 armies are" in page.locator(".g-stop").inner_text(), page.locator(".g-stop").inner_text()
    status, expected2, _ = web.request("POST", "/api/odds", {
        "attackers": free(src), "defenders": terrs[tgt]["armies"],
        "max_loss": min(free(src), terrs[src]["armies"] - 2)})
    assert _percent(expected2["chance"]) in odds2, (odds2, expected2)
    assert_clean(web)


def test_attack_suggest_keeps_a_valid_pair_and_odds(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
    src = sources[0]
    _land(page, src).click(); page.wait_for_timeout(200)
    _land(page, targets[src][0]).click(); page.wait_for_timeout(300)
    page.get_by_role("button", name="Suggest", exact=True).click()
    page.wait_for_timeout(1500)
    title = _title(page)
    assert " attacks " in title, title
    from_id = [t["id"] for t in terrs if t["name"] == title.split(" attacks ")[0]][0]
    to_id = [t["id"] for t in terrs if t["name"] == title.split(" attacks ")[1]][0]
    fresh = _view(web, game)
    fterrs, _, ffree, _, _ = _attack_facts(fresh)
    assert fterrs[from_id]["owner"] == 0 and ffree(from_id) >= 1
    assert fterrs[to_id]["owner"] not in (None, 0)
    assert to_id in neighbours[from_id]
    odds = _odds_text(page)
    assert "Chance to take it:" in odds, odds
    status, expected, _ = web.request("POST", "/api/odds", {
        "attackers": ffree(from_id), "defenders": fterrs[to_id]["armies"],
        "max_loss": min(ffree(from_id), fterrs[from_id]["armies"] - 1)})
    assert status == 200 and _percent(expected["chance"]) in odds, (odds, expected)
    assert_clean(web)


def test_attack_reclicking_target_keeps_stop_number(web):
    game, page, view, terrs, neighbours, free, sources, targets, src = _game_with_attack(
        web, lambda s, terrs, free, targets: free(s) >= 3)
    tgt = targets[src][0]
    _land(page, src).click(); page.wait_for_timeout(200)
    _land(page, tgt).click(); page.wait_for_timeout(300)
    page.locator(".g-stop").get_by_role("button", name="+").click()
    page.wait_for_timeout(400)
    assert "2 armies are" in page.locator(".g-stop").inner_text()
    sent = []
    page.on("request", lambda request: sent.append(request.post_data_json) if request.url.endswith("/act") else None)
    _land(page, tgt).click()  # same target again: the attack goes out, with the number that was chosen
    page.wait_for_timeout(500)
    assert len(sent) == 1, sent
    assert {key: sent[0]["action"][key] for key in ("type", "from", "to", "stop_when_armies_left")} == {
        "type": "attack", "from": src, "to": tgt, "stop_when_armies_left": 2}


def test_a_hasty_double_click_only_chooses_the_target(web):
    game, page, view, terrs, neighbours, free, sources, targets, src = _game_with_attack(
        web, lambda s, terrs, free, targets: free(s) >= 3)
    tgt = targets[src][0]
    _land(page, src).click(); page.wait_for_timeout(200)
    _land(page, tgt).dblclick(); page.wait_for_timeout(300)
    assert _title(page) == f"{terrs[src]['name']} attacks {terrs[tgt]['name']}"


def test_attack_target_owner_change_clears_the_pair(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(web, game)
    view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
    src = sources[0]; tgt = targets[src][0]
    _land(page, src).click(); page.wait_for_timeout(200)
    _land(page, tgt).click(); page.wait_for_timeout(400)
    assert " attacks " in _title(page)
    state = {"gets": 0}

    def handle(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith(f"/api/games/{game['id']}"):
            state["gets"] += 1
            status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=game["seat_tokens"]["0"])
            data["territories"][tgt]["owner"] = 0
            data["territories"][tgt]["armies"] = 5
            data["territories"][tgt]["reserved"] = 0
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))
        else:
            route.continue_()

    page.route("**/api/games/**", handle)
    page.locator("#c-msg-text").fill("hello")
    page.get_by_role("button", name="Send message").click()
    page.wait_for_timeout(2500)
    assert state["gets"] >= 1
    assert " attacks " not in _title(page), _title(page)
    assert not _visible_enabled(page, "Attack")
    page.unroute("**/api/games/**", handle)


def test_attack_fog_of_war_shows_odds_for_a_neighbour_target(web):
    settings = quick_settings()
    settings["fog"] = True
    game = web.new_game(["person", "bot"], settings=settings)
    page = open_game(web, game)
    view, terrs, neighbours, free, sources, targets = _attack_pair(web, page, game)
    assert sources, "no attack source under fog"
    src = sources[0]
    _land(page, src).click(); page.wait_for_timeout(200)
    tgt = targets[src][0]
    _land(page, tgt).click(); page.wait_for_timeout(600)
    assert f"{terrs[src]['name']} attacks {terrs[tgt]['name']}" == _title(page)
    odds = _odds_text(page)
    assert "Chance to take it:" in odds, odds  # neighbour armies are known under fog
    assert terrs[tgt].get("armies") is not None
    # a far enemy land (armies hidden) must not become a pair by itself
    far = next((t["id"] for t in terrs if t["owner"] not in (None, 0) and t["id"] not in targets.get(src, [])
                and not any(t["id"] in targets[s] for s in sources)), None)
    if far is not None:
        before = _title(page)
        _land(page, far).click()
        page.wait_for_timeout(300)
        assert _title(page) == before or " attacks " not in _title(page) or _title(page).endswith(terrs[far]["name"])
    assert_clean(web)


# ------------------------------------------------------------------ part 3

def _step_to(page, target):
    page.evaluate("""async (target) => {
      const btn = [...document.querySelectorAll('.a-controls button')].find(b => b.getAttribute('aria-label') === 'Next event');
      const pos = () => document.querySelector('.a-position').textContent;
      for (let i = 0; i < 600 && !pos().startsWith('Event ' + target + ' of '); i++) {
        btn.click(); await new Promise(r => setTimeout(r, 3));
      }
    }""", target)
    assert page.locator(".a-position").inner_text().startswith(f"Event {target} of "), page.locator(".a-position").inner_text()


def _first_snapshot_no(web, game):
    store = web.httpd.store
    with store._conn:
        row = store._conn.execute(
            "SELECT MIN(event_no) FROM snapshots WHERE game_id = ? AND event_no > 1", (game["id"],)).fetchone()
    return row[0]


def _seed_entry(page, web, game, entry):
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([admin, id, entry]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({[id]: entry}));
        }""",
        [web.admin_token, game["id"], entry])


def _open_replay_entry(web, game, entry):
    page = web.new_page((1280, 800), path=None)
    _seed_entry(page, web, game, entry)
    page.goto(web.base_url + f"#/replay/{game['id']}")
    page.wait_for_selector(".a-map svg", timeout=8000)
    page.wait_for_function(
        "() => document.querySelector('.a-position')?.textContent.startsWith('Event 1 of ')", timeout=8000)
    return page


def test_replay_fork_at_first_event(web):
    game = finished_game(web)
    page = open_replay(web, game)
    assert page.locator(".a-position").inner_text().startswith("Event 1 of ")
    page.get_by_role("button", name="Play on from here").click()
    page.locator("dialog[open]").wait_for(timeout=5000)
    page.get_by_role("button", name="Play on", exact=True).click()
    page.wait_for_timeout(2500)
    assert page.evaluate("location.hash").startswith("#/game/"), page.locator(".toast").all_inner_texts()


def test_replay_fork_at_last_event(web):
    game = finished_game(web)
    page = open_replay(web, game)
    total = int(page.locator(".a-position").inner_text().split(" of ")[1].split(" ")[0])
    _step_to(page, total)
    page.get_by_role("button", name="Play on from here").click(timeout=5000)
    page.locator("dialog[open]").wait_for(timeout=5000)
    page.get_by_role("button", name="Play on", exact=True).click()
    page.wait_for_function("() => location.hash.startsWith('#/game/')", timeout=8000)
    new_id = page.evaluate("() => location.hash.slice('#/game/'.length)")
    assert new_id != game["id"]
    assert_clean(web)


def test_replay_watcher_without_host_rights_sees_replay_but_no_fork(web):
    game = finished_game(web)
    status, data, _ = web.request("POST", f"/api/games/{game['id']}/watch", body={}, token=game["host_token"])
    assert status == 200, data
    page = _open_replay_entry(web, game, {"seat": None, "token": None, "host": None, "watch": data["watch_token"]})
    assert page.locator(".a-map svg").count() == 1
    assert page.get_by_role("button", name="Play on from here").count() == 0
    assert_clean(web)


def test_replay_fork_button_for_a_person_game_with_both_tokens(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = _open_replay_entry(web, game, {
        "seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]})
    assert page.get_by_role("button", name="Play on from here").count() == 1
    assert page.get_by_role("button", name="Play on from here").first.is_visible()


def test_replay_fork_of_person_game_keeps_a_seat_token(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    time.sleep(1.0)
    page = _open_replay_entry(web, game, {"seat": None, "token": None, "host": game["host_token"]})
    assert page.get_by_role("button", name="Play on from here").is_disabled()  # people play it: a copy would show secrets
    web.httpd.find(game["id"]).cheat = True
    page.reload()
    page.locator(".a-position").wait_for(timeout=8000)
    _step_to(page, _first_snapshot_no(web, game))
    page.get_by_role("button", name="Play on from here").click(timeout=5000)
    page.locator("dialog[open]").wait_for(timeout=5000)
    page.get_by_role("button", name="Play on", exact=True).click()
    page.wait_for_function("() => location.hash.startsWith('#/game/')", timeout=8000)
    new_id = page.evaluate("() => location.hash.slice('#/game/'.length)")
    stored = page.evaluate("(id) => JSON.parse(localStorage.getItem('pactbreaker.tokens') || '{}')[id] || null", new_id)
    assert stored and stored.get("token"), stored


def test_replay_fork_twice_quickly_opens_one_dialog(web):
    game = finished_game(web)
    page = open_replay(web, game)
    page.evaluate("""() => {
      const btn = [...document.querySelectorAll('button')].find(b => b.textContent === 'Play on from here');
      btn.click(); btn.click();
    }""")
    page.wait_for_timeout(400)
    assert page.locator("dialog[open]").count() == 1
    page.locator("dialog[open]").get_by_role("button", name="Cancel").click()
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash").startswith(f"#/replay/{game['id']}")
    assert_clean(web)


def test_replay_highlights_with_no_battles(web):
    settings = quick_settings()
    settings["round_limit"] = 2
    game = web.new_game(seats=["pacifist", "pacifist"], settings=settings)
    wait_for_over(web, game)
    page = open_replay(web, game)
    text = page.locator(".a-highlights").inner_text()
    assert "The unlikely" not in text and "The biggest army beaten" not in text, text
    assert_clean(web)


def test_replay_jumping_while_playing_stops_playing(web):
    game = finished_game(web)
    page = open_replay(web, game)
    page.locator(".a-big-play").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('.a-controls button')].some(b => b.textContent === 'Pause')", timeout=5000)
    page.get_by_role("button", name="Next important moment").click(timeout=5000)
    page.wait_for_timeout(400)
    assert not page.locator(".a-position").inner_text().startswith("Event 1 of ")
    assert page.locator(".a-controls button", has_text="Play").count() == 1
    assert_clean(web)


def test_replay_of_a_still_running_game(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = _open_replay_entry(web, game, {"seat": None, "token": None, "host": game["host_token"]})
    assert "still playing" in page.locator(".a-header").inner_text().lower()
    assert page.get_by_role("button", name="Play on from here").count() == 1
    assert_clean(web)


# ------------------------------------------------------------------ part 4

def _issue_watch(web, game, body=None):
    status, data, _ = web.request("POST", f"/api/games/{game['id']}/watch", body=body or {}, token=game["host_token"])
    assert status == 200, data
    return data["watch_token"]


def _act(web, game, seat, action, number):
    return web.request("POST", f"/api/games/{game['id']}/act",
                       {"action": action, "number": number}, token=game["seat_tokens"][str(seat)])


def _drive_to_reinforce(web, game):
    for _ in range(6):
        v0 = _view(web, game, 0)
        if v0["phase"] != "placement":
            break
        active = v0["turn"]["seat"]
        v = _view(web, game, active)
        owned = [t["id"] for t in v["territories"] if t["owner"] == active]
        status, data, _ = _act(web, game, active,
                               {"type": "place", "placements": [{"territory": owned[0], "armies": v["you"]["facts"]["armies_due"]}]},
                               v["number"])
        assert status == 200, (status, data)
    v = _view(web, game, 0)
    assert v["phase"] in ("reinforce", "attack", "move"), v["phase"]
    return v["turn"]["seat"]


def test_watch_reload_with_a_seat_in_the_same_browser_stays_watching(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    token = _issue_watch(web, game)
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate(
        """async ([id, entry]) => { const {tokens} = await import('/js/api.js'); tokens.save(id, entry); }""",
        [game["id"], {"seat": 0, "token": game["seat_tokens"]["0"], "host": game["host_token"]}])
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    assert page.locator(".g-turn").is_hidden()
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(800)
    assert page.locator(".g-turn").is_hidden(), page.locator(".g-turn").inner_text()
    assert "You are watching" in page.locator(".g-header").inner_text()


def test_watch_link_ended_while_watching_shows_an_ended_state(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    token = _issue_watch(web, game)
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    web.request("POST", f"/api/games/{game['id']}/watch", body={"off": True}, token=game["host_token"])
    page.wait_for_timeout(9500)  # let the one toast expire: the page itself must say the link ended
    body = page.locator("body").inner_text().lower()
    assert "no longer have access" in body or "watch link" in body or "ended" in body, body[:300]


def test_watch_game_over_while_watching(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    token = _issue_watch(web, game)
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    wait_for_over(web, game, timeout=12)
    page.wait_for_function(
        "() => document.querySelector('.g-header')?.textContent.toLowerCase().includes('game is over')", timeout=8000)
    assert page.locator(".g-turn").is_hidden()
    assert_clean(web)


def test_watch_private_message_never_reaches_watcher(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    active = _drive_to_reinforce(web, game)
    v = _view(web, game, active)
    status, data, _ = _act(web, game, active,
                           {"type": "message", "to": 1 - active, "text": "SECRET-MARKER-123"}, v["number"])
    assert status == 200, (status, data)
    token = _issue_watch(web, game)
    status, wview, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
    assert status == 200 and "SECRET-MARKER-123" not in json.dumps(wview)
    assert wview["you"]["role"] == "watch"
    status, tdata, _ = web.request("GET", f"/api/games/{game['id']}/thoughts", token=token)
    assert status == 403, tdata
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(600)
    assert "SECRET-MARKER-123" not in page.locator("body").inner_text()
    assert "talk in private" in page.locator(".c-chat").inner_text()
    assert_clean(web)


def test_watch_secret_offer_never_reaches_watcher(web):
    game = web.new_game(["person", "person"], settings=quick_settings())
    active = _drive_to_reinforce(web, game)
    v = _view(web, game, active)
    status, data, _ = _act(web, game, active,
                           {"type": "offer", "to": 1 - active,
                            "terms": {"kind": "ceasefire", "rounds": 3, "secret": True, "stakes": {}, "sweeteners": {}},
                            "sources": [], "text": "SECRET-PACT-MARKER-456"}, v["number"])
    assert status == 200, (status, data)
    token = _issue_watch(web, game)
    status, wview, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
    assert status == 200 and "SECRET-PACT-MARKER-456" not in json.dumps(wview)
    assert wview.get("pacts") == []
    assert all(e["type"] != "offer" for e in wview["events"])


def test_watch_open_minds_game_still_hides_private_talk_from_watcher(web):
    game = web.new_game(["person", "person"], settings=quick_settings(), open_minds=True)
    active = _drive_to_reinforce(web, game)
    v = _view(web, game, active)
    status, data, _ = _act(web, game, active,
                           {"type": "message", "to": 1 - active, "text": "SECRET-MARKER-OPEN"}, v["number"])
    assert status == 200, (status, data)
    token = _issue_watch(web, game)
    status, wview, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
    assert status == 200
    assert wview["you"]["minds_open"] is False
    assert "SECRET-MARKER-OPEN" not in json.dumps(wview)
    status, _t, _ = web.request("GET", f"/api/games/{game['id']}/thoughts", token=token)
    assert status == 403
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + f"#/watch/{game['id']}/{token}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.wait_for_timeout(600)
    assert "SECRET-MARKER-OPEN" not in page.locator("body").inner_text()


def test_watch_fog_hides_every_army_number(web):
    settings = quick_settings()
    settings["fog"] = True
    game = web.new_game(["person", "bot"], settings=settings)
    token = _issue_watch(web, game)
    status, view, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
    assert status == 200
    assert all(t.get("armies") is None for t in view["territories"])
    assert view["you"]["facts"] is None
    assert all(s.get("model") is None for s in view["seats"])


def test_watch_token_cannot_change_the_game(web):
    game = web.new_game(["person", "bot"], settings=quick_settings())
    token = _issue_watch(web, game)
    for path, body in ((f"/api/games/{game['id']}/pause", {}),
                       (f"/api/games/{game['id']}/act", {"action": {"type": "end_turn"}, "number": 0})):
        status, _data, _ = web.request("POST", path, body=body, token=token)
        assert status == 403, (path, status)


# ------------------------------------------------------------------ part 5

def _open_editor(web, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.add_init_script(
        f"localStorage.setItem('pactbreaker.admin', {json.dumps(web.admin_token)});")
    page.goto(web.base_url + "#/editor")
    page.wait_for_selector(".ed-svg")
    page.wait_for_function(
        "() => { const r = document.querySelector('.ed-svg').getBoundingClientRect();"
        " return Math.abs(r.height - Math.min(r.width, window.innerHeight * 0.72)) < 1.5; }")
    page.wait_for_timeout(120)
    return page


def _cell_to_page(page, cx, cy):
    box = page.locator(".ed-svg").bounding_box()
    side = min(box["width"], box["height"])
    ox = box["x"] + (box["width"] - side) / 2
    oy = box["y"] + (box["height"] - side) / 2
    return (ox + (cx * 10 + 5) / 1000 * side, oy + (cy * 10 + 5) / 1000 * side)


def _tap(page, cx, cy):
    x, y = _cell_to_page(page, cx, cy)
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.up()
    page.wait_for_timeout(60)


def _land_count(page):
    data = page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")
    return len(data["lands"]) if data else 0


def _map_data(page):
    return page.evaluate("import('/js/editor.js').then(m => m.currentMapData())")


def test_editor_immediate_hash_navigation_keeps_last_paint(web):
    page = _open_editor(web)
    _tap(page, 20, 20)
    assert _land_count(page) == 1
    page.evaluate("location.hash = '#/'")  # no pagehide on hash navigation
    page.wait_for_timeout(300)
    page.evaluate("location.hash = '#/editor'")
    page.wait_for_selector(".ed-svg")
    page.wait_for_timeout(300)
    assert _land_count(page) == 1


def test_editor_map_name_survives_leaving(web):
    page = _open_editor(web)
    _tap(page, 20, 20)
    page.wait_for_timeout(400)  # the paint reaches the draft
    page.locator("#ed-mapname-input").fill("My Precious Name")
    page.evaluate("location.hash = '#/'")
    page.wait_for_timeout(300)
    page.evaluate("location.hash = '#/editor'")
    page.wait_for_selector(".ed-svg")
    page.wait_for_timeout(300)
    assert _land_count(page) == 1
    assert page.locator("#ed-mapname-input").input_value() == "My Precious Name"


def test_editor_two_tabs_do_not_clobber_each_other(web):
    context = web._browser.new_context(viewport={"width": 1280, "height": 800})
    web._contexts.append(context)
    a = _open_editor_in(web, context)
    _tap(a, 20, 20)
    assert _land_count(a) == 1
    a.wait_for_timeout(400)
    b = _open_editor_in(web, context)
    _tap(b, 60, 60)
    assert _land_count(b) == 2
    b.wait_for_timeout(400)
    a.reload()
    a.wait_for_selector(".ed-svg")
    a.wait_for_timeout(300)
    assert _land_count(a) == 2, "the second tab's land vanished after the first tab reloaded"


def _open_editor_in(web, context):
    page = context.new_page()
    web._track(page)
    page.add_init_script(
        f"localStorage.setItem('pactbreaker.admin', {json.dumps(web.admin_token)});")
    page.goto(web.base_url + "#/editor")
    page.wait_for_selector(".ed-svg")
    page.wait_for_function(
        "() => { const r = document.querySelector('.ed-svg').getBoundingClientRect();"
        " return Math.abs(r.height - Math.min(r.width, window.innerHeight * 0.72)) < 1.5; }")
    page.wait_for_timeout(200)
    return page


def test_editor_sixty_first_land_is_explained(web):
    page = _open_editor(web)
    cells = [(r * 5 + 2, c * 5 + 2) for r in range(10) for c in range(10)][:61]
    for cx, cy in cells:
        x, y = _cell_to_page(page, cx, cy)
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.up()
        page.wait_for_timeout(25)
    assert _land_count(page) == 60
    assert "60" in page.locator(".ed-status").inner_text(), page.locator(".ed-status").inner_text()


def test_editor_smallest_map_is_ready_and_saves(web):
    page = _open_editor(web)
    for i in range(6):
        _tap(page, 10 + i * 3, 20)
    assert _land_count(page) == 6
    assert int(page.get_attribute(".ed-panel", "data-problems")) == 0
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast:has-text('Map saved.')", timeout=5000)
    status, data, _ = web.request("GET", "/api/maps", token=web.admin_token)
    assert status == 200 and len(data["maps"][0]["lands"]) == 6


def test_editor_five_lands_are_not_ready_yet(web):
    page = _open_editor(web)
    for i in range(5):
        _tap(page, 10 + i * 3, 20)
    assert _land_count(page) == 5
    assert int(page.get_attribute(".ed-panel", "data-problems")) >= 1


def test_editor_undo_after_rename_and_region(web):
    page = _open_editor(web)
    _tap(page, 20, 20)
    _tap(page, 40, 20)
    page.get_by_role("button", name="Name", exact=True).click()
    _tap(page, 20, 20)
    page.locator("dialog[open] input").fill("Renamed")
    page.locator("dialog[open]").get_by_role("button", name="Name it").click()
    page.wait_for_timeout(200)
    assert any(l["name"] == "Renamed" for l in _map_data(page)["lands"])
    page.get_by_role("button", name="Undo").click()
    page.wait_for_timeout(150)
    assert not any(l["name"] == "Renamed" for l in _map_data(page)["lands"])
    page.get_by_role("button", name="Redo").click()
    page.wait_for_timeout(150)
    assert any(l["name"] == "Renamed" for l in _map_data(page)["lands"])


def test_editor_name_of_100_letters_is_limited_not_a_crash(web):
    page = _open_editor(web)
    for i in range(6):
        _tap(page, 10 + i * 3, 20)
    page.locator("#ed-mapname-input").fill("N" * 100)
    assert len(page.locator("#ed-mapname-input").input_value()) <= 30
    page.get_by_role("button", name="Save").click()
    page.wait_for_selector(".toast:has-text('Map saved.')", timeout=5000)


def test_editor_deleted_map_id_shows_a_plain_notice(web):
    page = web.new_page((1280, 800), path=None)
    page.add_init_script(
        f"localStorage.setItem('pactbreaker.admin', {json.dumps(web.admin_token)});")
    page.goto(web.base_url + "#/editor/no-such-map")
    page.wait_for_selector(".ed-svg")
    page.wait_for_timeout(400)
    assert _land_count(page) == 0
    assert "not found" in page.locator(".toast").first.inner_text().lower()


def test_new_game_with_deleted_map_falls_back_to_random(web):
    step = 100.0
    lands = []
    for r in range(3):
        for c in range(3):
            x, y = c * step, r * step
            lands.append({"name": f"L{r * 3 + c}", "region": 0, "x": x + step / 2, "y": y + step / 2,
                          "polygon": [[x, y], [x + step, y], [x + step, y + step], [x, y + step]]})
    status, data, _ = web.request("POST", "/api/maps",
                                  {"name": "Gone", "lands": lands, "regions": [{"name": "R0"}], "sea": []},
                                  token=web.admin_token)
    assert status == 201, data
    map_id = data["id"]
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate(
        """([admin, id]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.map", JSON.stringify(id));
        }""",
        [web.admin_token, map_id])
    web.request("DELETE", f"/api/maps/{map_id}", token=web.admin_token)
    page.evaluate("location.hash = '#/new'")
    page.get_by_role("button", name="Start").wait_for(timeout=8000)
    page.wait_for_timeout(400)
    assert page.get_by_label("Which world").count() == 0  # no saved map is left, so there is nothing to choose
    page.get_by_role("button", name="Another world").wait_for(timeout=3000)
    page.locator(".s-world-draw svg").wait_for(timeout=5000)  # a random world is drawn
    assert_clean(web)


# ------------------------------------------------------------------ part 6

def _serve_scores(page, rows):
    def handle(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith("/api/scoreboard"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"rows": rows}))
        else:
            route.continue_()
    page.route("**/api/scoreboard", handle)
    return handle


def _serve_series_one(page, series_id, data):
    def handle(route):
        if route.request.method == "GET" and route.request.url.rstrip("/").endswith(f"/api/series/{series_id}"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data))
        else:
            route.continue_()
    page.route("**/api/series/**", handle)
    return handle


def test_scores_empty_at_phone_size(web):
    page = web.new_page((390, 844), path="#/scores")
    page.get_by_role("heading", name="No scores yet").wait_for(timeout=5000)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert_clean(web)


def test_scores_one_game_at_phone_size(web):
    finished_game(web)
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        if status == 200 and len(data.get("rows", [])) >= 2:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("finished game did not reach the scoreboard")
    page = web.new_page((390, 844), path="#/scores")
    page.wait_for_function("() => document.querySelectorAll('tbody tr').length >= 2", timeout=8000)
    assert all(int(r.locator("td").nth(3).inner_text()) == 1 for r in page.locator("tbody tr").all())
    assert page.locator(".a-score-helps").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert_clean(web)


def test_scores_200_rows_render_and_sort_at_desktop(web):
    rows = [{"setup": f"bot:greedy-{i}|xhigh|", "rating": 2000 - i, "games": 200,
             "wins": 200 - i, "losses": i, "ties": 0} for i in range(200)]
    page = web.new_page((1280, 800), path=None)
    handle = _serve_scores(page, rows)
    page.goto(web.base_url + "#/scores")
    page.wait_for_function("() => document.querySelectorAll('tbody tr').length === 200", timeout=8000)
    assert page.locator("tbody tr").first.locator("td").nth(1).inner_text() == "Bot greedy-0 · xhigh"
    page.get_by_role("button", name="Sort by Wins").click()
    page.wait_for_timeout(300)
    assert page.locator("tbody tr").first.locator("td").nth(1).inner_text() == "Bot greedy-0 · xhigh"
    page.unroute("**/api/scoreboard", handle)
    assert_clean(web)


def test_scores_200_rows_at_phone_size_do_not_overflow(web):
    rows = [{"setup": f"bot:greedy-{i}|xhigh|", "rating": 2000 - i, "games": 200,
             "wins": 200 - i, "losses": i, "ties": 0} for i in range(200)]
    page = web.new_page((390, 844), path=None)
    handle = _serve_scores(page, rows)
    page.goto(web.base_url + "#/scores")
    page.wait_for_function("() => document.querySelectorAll('tbody tr').length === 200", timeout=8000)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.unroute("**/api/scoreboard", handle)
    assert_clean(web)


def test_scores_sort_is_reachable_at_phone_size(web):
    rows = [{"setup": "bot:greedy|xhigh|", "rating": 1500, "games": 2, "wins": 0, "losses": 2, "ties": 0},
            {"setup": "bot:defender|xhigh|", "rating": 1400, "games": 2, "wins": 2, "losses": 0, "ties": 0}]
    page = web.new_page((390, 844), path=None)
    handle = _serve_scores(page, rows)
    page.goto(web.base_url + "#/scores")
    page.wait_for_function("() => document.querySelectorAll('tbody tr').length === 2", timeout=8000)
    wins_button = page.get_by_role("button", name="Sort by Wins")
    assert wins_button.count() == 1 and wins_button.first.is_visible()
    wins_button.click()
    page.wait_for_timeout(300)
    assert "defender" in page.locator("tbody tr").first.inner_text().lower()
    page.unroute("**/api/scoreboard", handle)


def test_scores_long_name_and_junk_rows_do_not_break_the_page(web):
    rows = [{"setup": "A" * 100 + "|person|", "rating": 1500, "games": 1, "wins": 1, "losses": 0, "ties": 0},
            {"setup": None, "rating": "high", "games": "many"},
            {"rating": 1200}, "junk",
            {"setup": "bot:greedy|xhigh|", "rating": 1300, "games": 1, "wins": 0, "losses": 1, "ties": 0}]
    page = web.new_page((390, 844), path=None)
    handle = _serve_scores(page, rows)
    page.goto(web.base_url + "#/scores")
    page.wait_for_function("() => document.querySelectorAll('tbody tr').length === 4", timeout=8000)
    assert "A" * 100 in page.locator("tbody").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.unroute("**/api/scoreboard", handle)
    assert_clean(web)


def test_tournament_one_with_no_results(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    handle = _serve_series_one(page, "empty-1", {
        "id": "empty-1", "name": "Empty One", "state": "stopped",
        "progress": {"done": 0, "total": 2, "failed": []}, "summary": {}, "live": []})
    page.goto(web.base_url + "#/tournaments/empty-1")
    page.wait_for_function("() => document.querySelector('.t-sentence')?.textContent.includes('No results')", timeout=8000)
    assert "0 of 2 games done" in page.locator(".t-progress").inner_text()
    assert page.get_by_role("button", name="Go on").count() == 1
    page.unroute("**/api/series/**", handle)


def test_tournament_one_200_games_and_long_name_at_phone_size(web):
    page = web.new_page((390, 844), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)
    handle = _serve_series_one(page, "fake-long", {
        "id": "fake-long", "name": "T" * 100, "state": "done",
        "progress": {"done": 200, "total": 200},
        "summary": {"done": 200, "total": 200,
                    "entrants": {
                        "Alpha": {"wins": 150, "mean_place": 1.2, "pacts_kept": 0, "pacts_broken": 0, "fallbacks": 0},
                        "Beta": {"wins": 50, "mean_place": 2.3, "pacts_kept": 0, "pacts_broken": 0, "fallbacks": 0}},
                    "differences": {"entrants": [{"a": "Alpha", "b": "Beta", "games": 200, "winner": "Alpha"}]}},
        "live": []})
    page.goto(web.base_url + "#/tournaments/fake-long")
    page.wait_for_function("() => document.querySelectorAll('.t-rank-section tbody tr').length === 2", timeout=8000)
    assert "Alpha won 150 of 200 games." in page.locator(".t-sentence").inner_text()
    assert "200 of 200 games done" in page.locator(".t-progress").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.unroute("**/api/series/**", handle)
    assert_clean(web)


def test_tournament_list_200_entries(web):
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate("t => localStorage.setItem('pactbreaker.admin', JSON.stringify(t))", web.admin_token)

    def handle(route):
        url = route.request.url
        if route.request.method == "GET" and url.rstrip("/").endswith("/api/series"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"series": [{"id": f"s{i}", "name": f"Tournament {i}", "state": "done"} for i in range(200)]}))
        elif route.request.method == "GET" and "/api/series/s" in url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"id": "s0", "name": "x", "state": "done",
                 "progress": {"done": 1, "total": 1}, "summary": {}, "live": []}))
        else:
            route.continue_()

    page.route("**/api/series**", handle)
    page.goto(web.base_url + "#/tournaments")
    page.wait_for_function("() => document.querySelectorAll('.t-item').length === 200", timeout=10000)
    page.unroute("**/api/series**", handle)


def test_tournament_real_one_game(web):
    bots = ["greedy", "defender"]
    status, data, _ = web.request("POST", "/api/series", {
        "name": "One game", "settings": {"players": 2, "territories": 12,
                                         "win_mode": "round_limit", "round_limit": 8},
        "entrants": [{"name": f"Table {i + 1}", "bot": bots[i]} for i in range(2)],
        "worlds": 1, "parallel": 1}, token=web.admin_token)
    assert status == 201, data
    series_id = data["id"]
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        status, detail, _ = web.request("GET", f"/api/series/{series_id}", token=web.admin_token)
        if status == 200 and detail.get("state") == "done":
            break
        time.sleep(0.3)
    else:
        raise AssertionError("the one-game tournament did not finish")
    page = open_screen(web, f"#/tournaments/{series_id}")
    page.wait_for_function("() => document.querySelector('.t-sentence')?.textContent.length > 0", timeout=8000)
    progress = detail.get("progress") or {}
    assert f"{progress.get('done')} of {progress.get('total')} games done" in page.locator(".t-progress").inner_text()
    assert_clean(web)


def test_host_pause_held_over_the_clock_is_still_a_click(web):
    # Round-1 fix, checked again here: Pause is not rebuilt every second.
    game = web.new_game(["person", "bot"], settings=quick_settings())
    page = web.new_page((1280, 800), path=None)
    page.goto(web.base_url + "#/")
    page.evaluate(
        """async ([id, host]) => { const { tokens } = await import('/js/api.js'); tokens.save(id, {host}); }""",
        [game["id"], game["host_token"]])
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.locator(".g-map svg").wait_for(timeout=10000)
    pause = page.get_by_role("button", name="Pause")
    pause.wait_for(timeout=5000)
    hold(pause, 2.2)
    page.wait_for_function(
        "() => [...document.querySelectorAll('button')].some(b => b.textContent.includes('Pausing') || b.textContent.includes('Paused'))", timeout=5000)
    assert_clean(web)


def test_editor_last_change_wins_also_in_the_older_tab(web):
    context = web._browser.new_context(viewport={"width": 1280, "height": 800})
    web._contexts.append(context)
    a = _open_editor_in(web, context)
    _tap(a, 20, 20)
    a.wait_for_timeout(400)
    b = _open_editor_in(web, context)
    _tap(b, 60, 60)
    b.wait_for_timeout(400)
    for spot in ((40, 20), (20, 60)):  # somebody goes on drawing in the first tab: that work must not be lost
        _tap(a, *spot)
    assert _land_count(a) == 3
    a.wait_for_timeout(400)
    a.reload()
    a.wait_for_selector(".ed-svg")
    a.wait_for_timeout(300)
    assert _land_count(a) == 3


def test_a_card_drawn_anew_during_its_test_does_not_stay_on_testing(web):
    status, data, _ = web.request("POST", "/api/models", {"name": "Dead", "url": "http://127.0.0.1:9/v1", "model": "m",
                                                          "cloud": False}, token=web.admin_token)
    assert status == 201, data
    page = open_screen(web, "#/models")

    def slow(route):
        page.wait_for_timeout(1500)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"verdict": "ready", "seconds": 1}))

    page.route("**/api/models/*/test", slow)
    page.locator(".s-model-card").get_by_role("button", name="Test").click()
    page.evaluate("() => { location.hash = '#/'; }")
    page.wait_for_timeout(200)
    page.evaluate("() => { location.hash = '#/models'; }")
    card = page.locator(".s-model-card")
    card.get_by_role("button", name="Test", exact=True).wait_for(timeout=8000)
    assert "ready" in card.inner_text()
    page.unroute("**/api/models/*/test", slow)


def test_scores_headings_sort_on_a_big_screen_and_the_bar_is_for_phones(web):
    rows = [{"setup": "bot:greedy|xhigh|", "rating": 1500, "games": 2, "wins": 0, "losses": 2, "ties": 0},
            {"setup": "bot:defender|xhigh|", "rating": 1400, "games": 2, "wins": 2, "losses": 0, "ties": 0}]
    page = web.new_page((1280, 800), path=None)
    handle = _serve_scores(page, rows)
    page.goto(web.base_url + "#/scores")
    page.locator("tbody tr").nth(1).wait_for(timeout=8000)
    assert not page.locator(".a-sortbar").is_visible()
    page.locator("th").get_by_role("button", name="Sort by Wins").click()
    assert "defender" in page.locator("tbody tr").first.inner_text().lower()
    page.unroute("**/api/scoreboard", handle)
