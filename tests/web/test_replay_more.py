"""Tests for the two replay additions: 'play on from here' (fork) and the highlights.

The highlights function is pure JavaScript: it is tested with hand-made event lists and 200
random bot games in a browser page, and the replay page through Playwright against the real server.
No test waits longer than 15 s.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pactbreaker.odds import capture_chance

from tests.web.conftest import WEB_DIR

HIGHLIGHTS_JS = WEB_DIR / "js" / "highlights.js"

_RUNNER = """
import json, sys
from playwright.sync_api import sync_playwright
source = open(sys.argv[1], encoding="utf-8").read()
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    out = page.evaluate('''async ([source, games]) => {
      const mod = await import(URL.createObjectURL(new Blob([source], { type: "text/javascript" })));
      return games.map(({ events, names, world }) => {
        try { return { ok: true, result: mod.highlights(events, names, world) }; }
        catch (error) { return { ok: false, error: String(error) }; }
      });
    }''', [source, json.load(sys.stdin)])
    browser.close()
print(json.dumps(out))
"""

PRONOUNS = re.compile(r"\b(he|she|him|her)\b", re.IGNORECASE)


def run_highlights(games):
    """games: list of {"events": [...], "names": [...]}; returns the list of results."""
    proc = subprocess.run([sys.executable, "-c", _RUNNER, str(HIGHLIGHTS_JS)],
                          input=json.dumps(games), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    assert len(results) == len(games)
    for result in results:
        assert result["ok"], result["error"]
    return [result["result"] for result in results]


def ev(no, rnd, who, typ, **data):
    return {"no": no, "round": rnd, "turn_no": 1, "seat": who, "type": typ, "visible_to": None, "data": data}


def check_list(entries, events):
    """The rules every list must follow."""
    assert isinstance(entries, list)
    assert len(entries) <= 8
    nos = {e["no"] for e in events if isinstance(e, dict) and isinstance(e.get("no"), int)}
    last = -1
    for entry in entries:
        assert set(entry) == {"no", "title", "text"}
        assert entry["no"] in nos
        assert entry["no"] >= last  # in order
        last = entry["no"]
        assert isinstance(entry["title"], str) and entry["title"]
        assert len(entry["title"].split()) <= 6, entry["title"]
        assert isinstance(entry["text"], str) and entry["text"]
        assert not PRONOUNS.search(entry["text"]), entry["text"]


NAMES = ["Ana", "Ben", "Cy"]


# -- hand-made games -----------------------------------------------------------------------------

def test_highlights_nothing_special_is_short_and_honest():
    events = [ev(1, 1, 0, "game_started", names=NAMES),
              ev(2, 1, 0, "turn_ended", idle=False),
              ev(3, 9, None, "game_over", winner=0, ranking=[0, 1, 2], reason="last_one")]
    (entries,) = run_highlights([{"events": events, "names": NAMES}])
    assert len(entries) == 1
    assert entries[0]["no"] == 3
    assert entries[0]["title"] == "The game ends"
    assert "Ana" in entries[0]["text"]
    # no events at all, and junk: never an error
    empties = run_highlights([{"events": [], "names": NAMES},
                              {"events": None, "names": None},
                              {"events": [None, 5, "x", {"no": "x"}, {"no": 1, "type": "roll"}], "names": []}])
    assert empties == [[], [], []]


def test_highlights_unlikely_battle():
    # of a land that was taken the event always says 1: the chance comes from the armies before the first roll
    win = [ev(1, 1, 0, "game_started", names=NAMES),
           ev(2, 1, 0, "attack_started", **{"from": 3, "to": 7, "attacker": 0, "defender": 1, "armies": 4, "defenders": 5}),
           ev(3, 1, 0, "attack_ended", **{"from": 3, "to": 7, "lost": 0, "killed": 0, "captured": True,
                                          "chance": 1.0, "turn_chance": 0.2, "needed": 0.1, "real_try": True})]
    loss = [ev(1, 1, 1, "game_started", names=NAMES),
            ev(2, 1, 1, "attack_ended", **{"from": 8, "to": 9, "lost": 4, "killed": 0, "captured": False,
                                           "chance": 0.9, "turn_chance": 0.5, "needed": 0.5, "real_try": True})]
    win_entries, loss_entries = run_highlights(
        [{"events": win, "names": NAMES}, {"events": loss, "names": NAMES}])
    assert len(win_entries) == 1
    assert win_entries[0]["title"] == "The unlikely win" and "Ana" in win_entries[0]["text"] and f"{round(capture_chance(3, 5) * 100)} % at best" in win_entries[0]["text"]
    assert len(loss_entries) == 1
    assert loss_entries[0]["title"] == "The unlikely loss" and "Ben" in loss_entries[0]["text"] and "90 %" in loss_entries[0]["text"]
    # an even fight is not "unlikely"
    (plain,) = run_highlights([{"events": [ev(1, 1, 0, "game_started", names=NAMES),
                                          ev(2, 1, 0, "attack_started", **{"from": 3, "to": 7, "attacker": 0,
                                                                            "defender": 1, "armies": 5, "defenders": 4}),
                                          ev(3, 1, 0, "attack_ended", **{"from": 3, "to": 7, "lost": 1,
                                                                          "killed": 1, "captured": True,
                                                                          "chance": 1.0, "turn_chance": 0.5,
                                                                          "needed": 0.5, "real_try": True})],
                               "names": NAMES}])
    assert plain == []


def test_highlights_broken_pact_and_kept_pact():
    terms = {"kind": "ceasefire", "rounds": 3, "secret": False, "stakes": {"0": 4, "1": 2}, "sweeteners": {}}
    events = [ev(1, 1, 0, "game_started", names=NAMES),
              ev(2, 1, 0, "pact_signed", pact_id=0, a=0, b=1, terms=terms),
              ev(3, 2, 0, "pact_broken", pact_id=0, by=0, victim=1, terms=terms, why="attack"),
              ev(4, 3, 1, "pact_signed", pact_id=1, a=1, b=2, terms={"kind": "ceasefire", "rounds": 2,
                                                                      "stakes": {"1": 3, "2": 3}}),
              ev(5, 5, None, "pact_ended", pact_id=1, reason="time", kept=[1, 2])]
    (entries,) = run_highlights([{"events": events, "names": NAMES}])
    texts = {e["title"]: e["text"] for e in entries}
    assert any("Ana breaks Ben's pact" == t for t in texts)
    broken = texts["Ana breaks Ben's pact"]
    assert "4 armies went to Ben" in broken
    assert "A promise kept to the end" in texts
    assert "Ben and Cy" in texts["A promise kept to the end"] and "3 armies came back" in texts["A promise kept to the end"]


WORLD = {"territories": [{"id": 0, "name": "Oak", "region": 0}, {"id": 1, "name": "Elm", "region": 0},
                         {"id": 2, "name": "Fir", "region": 1}, {"id": 3, "name": "Ash", "region": 1},
                         {"id": 4, "name": "Yew", "region": 1}],
         "regions": [{"id": 0, "name": "West", "bonus": 2}, {"id": 1, "name": "East", "bonus": 1}]}


def test_highlights_region_knockout_plague_and_the_winners_round():
    events = [ev(1, 1, 0, "game_started", names=NAMES, owner=[0, 1, 2, 2, 2]),
              ev(2, 1, 0, "conquered", **{"from": 0, "to": 1, "armies": 2, "previous_owner": 1}),  # Ana has all of West
              ev(3, 4, 1, "conquered", **{"from": 1, "to": 0, "armies": 3, "previous_owner": 0}),  # ... until Ben
              ev(4, 5, 1, "conquered", **{"from": 0, "to": 2, "armies": 2, "previous_owner": 2}),
              ev(5, 5, 1, "conquered", **{"from": 2, "to": 3, "armies": 2, "previous_owner": 2}),
              ev(6, 5, None, "round_ended", round=5),
              # Cy loses most, but wins nothing: a big round of somebody who lost the game decides nothing
              ev(7, 6, 2, "black_death", **{"seat": 2, "loss": 8, "territories": [], "emptied": []}),
              ev(8, 6, 1, "attack_ended", **{"from": 3, "to": 4, "lost": 1, "killed": 5, "captured": True, "chance": 0.9}),
              ev(9, 6, 1, "eliminated", **{"seat": 2, "by": 1, "rank": 3}),
              ev(10, 7, 1, "eliminated", **{"seat": 0, "by": 1, "rank": 2}),
              ev(11, 7, None, "game_over", winner=1, ranking=[1, 0, 2], reason="last_standing")]
    entries, loser = run_highlights([{"events": events, "names": NAMES, "world": WORLD},
                                     {"events": [*events[:-1], {**events[-1], "data": {"winner": 0}}], "names": NAMES, "world": WORLD}])
    texts = {e["title"]: e["text"] for e in entries}
    assert texts["A whole region lost again"] == "Ana held all of West (+2) from round 1 until Ben broke in."
    assert texts["Cy is out"] == "Ben knocked out Cy in round 6."
    assert texts["Ana is out"] == "Ben knocked out Ana in round 7."
    assert "8 armies" in texts["The Black Death's worst round"]
    assert texts["The winner's biggest round"] == "Ben took 2 lands in round 5."
    assert texts["The biggest army beaten"].endswith("5 armies at Yew.")
    assert "The winner's biggest round" not in {e["title"] for e in loser}
    check_list(entries, events)


def test_highlights_at_most_eight_and_in_order():
    events = [ev(1, 1, 0, "game_started", names=NAMES)]
    no = 2
    for rnd in range(1, 5):  # plenty of everything
        events.append(ev(no, rnd, 0, "attack_ended", **{"from": 1, "to": 2, "lost": 0, "killed": 2,
                                                        "captured": True, "chance": 0.1, "turn_chance": 0.1,
                                                        "needed": 0.1, "real_try": True}))
        no += 1
        events.append(ev(no, rnd, 1, "conquered", **{"from": 3, "to": 10, "armies": 2, "previous_owner": 2 if rnd % 2 else 0}))
        no += 1
        events.append(ev(no, rnd, 0, "pact_signed", pact_id=rnd, a=0, b=1,
                         terms={"kind": "ceasefire", "rounds": 1, "stakes": {"0": rnd}}))
        no += 1
        events.append(ev(no, rnd, 0, "pact_broken", pact_id=rnd, by=0, victim=1,
                         terms={"kind": "ceasefire", "stakes": {"0": rnd}}))
        no += 1
    events.append(ev(no, 4, None, "game_over", winner=0, ranking=[0, 1], reason="last_one"))
    (entries,) = run_highlights([{"events": events, "names": NAMES}])
    assert len(entries) <= 8
    check_list(entries, events)


def test_highlights_names_come_from_the_list_given():
    events = [ev(1, 1, 0, "game_started", names=["Zed", "Qin"]),
              ev(2, 1, 0, "eliminated", **{"seat": 1, "by": 0, "rank": 2})]
    (entries,) = run_highlights([{"events": events, "names": ["Zed", "Qin"]}])
    assert entries and "Qin" in entries[0]["text"] and "Zed" in entries[0]["text"]
    # without names the fallback is plain and honest
    (fallback,) = run_highlights([{"events": events, "names": None}])
    assert fallback and ("Player 1" in fallback[0]["text"] or "Player 2" in fallback[0]["text"])


# -- 200 random bot games -------------------------------------------------------------------------

def test_highlights_200_random_bot_games():
    from pactbreaker import worldgen
    from pactbreaker.bots import BOTS
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game
    from pactbreaker.settings import make
    from pactbreaker.simulate import play

    rng = random.Random(20261223)
    bot_names = list(BOTS)
    games = []
    for i in range(200):
        players = rng.randint(2, 4)
        settings = make("quick", players=players)
        world = worldgen.generate(settings, worldgen.encode(settings, i))
        names = [f"Bot {j}" for j in range(players)]
        game = Game.new(settings, world, SecretDice(hashlib.sha256(f"hl:{i}".encode()).digest()), names)
        play(game, {j: BOTS[bot_names[(i + j) % len(bot_names)]](seed=i * 10 + j) for j in range(players)}, 200_000)
        games.append({"events": game.events, "names": names})
    results = run_highlights(games)
    produced = 0
    for game, entries in zip(games, results):
        nos = {e["no"] for e in game["events"]}
        assert len(entries) <= 8
        last = -1
        for entry in entries:
            assert entry["no"] in nos
            assert entry["no"] >= last
            last = entry["no"]
            assert len(entry["title"].split()) <= 6
            assert not PRONOUNS.search(entry["text"])
        if entries:
            produced += 1
    assert produced > 100, "the random games should often hold something special"


# -- the replay page ------------------------------------------------------------------------------

SIZES = [(1280, 800), (390, 844)]
FORK_SENTENCE = ("A new game starts from this moment, with new dice. The old game stays as it is, "
                 "and the new one does not count for the scores.")


def assert_clean_console(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def wait_for_over(web, game, timeout=12.0):
    deadline = time.monotonic() + timeout
    token = game.get("host_token") or game["seat_tokens"]["0"]
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
        if status == 200 and (data.get("phase") == "over" or data.get("status", {}).get("state") == "over"):
            return data
        time.sleep(0.2)
    raise AssertionError("the bot game did not finish in time")


def seed_tokens(page, web, game, host=True):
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


def finished_game(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    wait_for_over(web, game)
    return game


def open_replay(web, game, host=True):
    seed_tokens(web.page, web, game, host=host)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    web.page.wait_for_function(
        "() => document.querySelector('.a-position')?.textContent.startsWith('Event 1 of ')", timeout=8000)


def first_snapshot_no(web, game):
    """The lowest event number the server keeps a save snapshot at (forks need one)."""
    store = web.httpd.store
    with store._conn:
        row = store._conn.execute(
            "SELECT MIN(event_no) FROM snapshots WHERE game_id = ? AND event_no > 1", (game["id"],)).fetchone()
    return row[0]


def step_to_no(web, no):
    """Click 'Next event' until the position reads Event <no> of ..."""
    for _ in range(no + 2):
        text = web.page.locator(".a-position").inner_text()
        if text.startswith(f"Event {no} of "):
            return
        web.page.get_by_role("button", name="Next event").click()
    raise AssertionError(f"could not reach event {no}")


def test_fork_button_only_for_the_host(web):
    game = finished_game(web)
    open_replay(web, game, host=True)
    fork = web.page.get_by_role("button", name="Play on from here")
    assert fork.count() == 1 and fork.is_visible()
    # the dialog says the one sentence, and Cancel keeps the old game
    fork.click()
    dialog = web.page.locator("dialog[open]")
    assert dialog.count() == 1
    assert FORK_SENTENCE in dialog.inner_text()
    dialog.get_by_role("button", name="Cancel").click()
    web.page.wait_for_selector("dialog[open]", state="detached", timeout=5000)
    # a seat without the host token never sees the button: a person seat has its own token
    seat_game = web.new_game(seats=["person", "bot"], settings="quick")
    seed_tokens(web.page, web, seat_game, host=False)
    web.page.goto(web.base_url + f"#/replay/{seat_game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    assert web.page.get_by_role("button", name="Play on from here").count() == 0
    assert_clean_console(web)


def test_fork_starts_a_new_game_and_keeps_the_old(web):
    game = finished_game(web)
    open_replay(web, game, host=True)
    step_to_no(web, first_snapshot_no(web, game))  # a fork needs a save snapshot at that moment
    web.page.get_by_role("button", name="Play on from here").click()
    web.page.get_by_role("button", name="Play on", exact=True).click()
    web.page.wait_for_function(
        "() => location.hash.startsWith('#/game/')", timeout=8000)
    new_id = web.page.evaluate("() => location.hash.slice('#/game/'.length)")
    assert new_id and new_id != game["id"]
    stored = web.page.evaluate(
        """(id) => JSON.parse(localStorage.getItem("pactbreaker.tokens") || "{}")[id] || null""", new_id)
    assert stored and stored.get("host")
    status, data, _ = web.request("GET", f"/api/games/{new_id}", token=stored["host"])
    assert status == 200, data
    # the old game is untouched
    status, old, _ = web.request("GET", f"/api/games/{game['id']}", token=game.get("host_token"))
    assert status == 200 and old["events"]
    assert_clean_console(web)


def test_highlights_panel_jumps_and_plays(web):
    game = finished_game(web)
    open_replay(web, game, host=True)
    summary = web.page.locator(".a-highlights > summary")
    assert summary.count() == 1 and summary.inner_text() == "Highlights"
    assert web.page.locator(".a-highlights").get_attribute("open") is not None
    play_button = web.page.locator(".a-hl-play")
    items = web.page.locator(".a-hl-item")
    if items.count():
        # a click jumps to the moment
        items.first.click()
        web.page.wait_for_timeout(150)
        # the play button walks through every moment and stops again
        play_button.click()
        assert play_button.inner_text() == "Stop the highlights"
        play_button.click()
        assert play_button.inner_text() == "Play the highlights"
    else:
        assert web.page.locator(".a-hl-list").inner_text()  # an honest empty line
    assert_clean_console(web)


def test_replay_screenshots_two_themes(web):
    game = finished_game(web)
    made = []
    for theme in ("grid", "medieval"):
        for width, height in SIZES:
            page = web.new_page((width, height), "#/")
            page.wait_for_load_state("domcontentloaded")
            page.evaluate(
                """([admin, id, host, seatTokens, theme]) => {
                    localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
                    localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                        [id]: {seat: 0, token: seatTokens["0"] || null, host: host || null}}));
                    localStorage.setItem("pactbreaker-theme", theme);
                }""",
                [web.admin_token, game["id"], game.get("host_token"), game.get("seat_tokens", {}), theme],
            )
            page.goto(web.base_url + f"#/replay/{game['id']}")
            page.wait_for_selector(".a-map svg", timeout=8000)
            page.wait_for_timeout(200)
            made.append(web.screenshot_page(page, f"highlights-{theme}-{width}x{height}"))
    assert len(made) == 4
    assert_clean_console(web)

def test_the_sentence_says_who_attacks_while_the_dice_roll(web):
    """It still told the move before."""
    game = finished_game(web)
    view = web.request("GET", f"/api/games/{game['id']}", token=game["host_token"])[1]
    number = next(i for i, event in enumerate(view["events"]) if event["type"] == "roll")
    start = next(event for event in reversed(view["events"][:number]) if event["type"] == "attack_started")
    names = {land["id"]: land["name"] for land in view["world"]["territories"]}
    open_replay(web, game, host=True)
    step = web.page.get_by_role("button", name="Next event")
    for _ in range(number):
        step.click()
    who = view["players"][start["seat"]]["name"]
    wanted = f"{who} attacks {names[start['data']['to']]} from {names[start['data']['from']]}."
    assert web.page.get_by_text(wanted, exact=True).count() >= 1, web.page.locator("main").inner_text()[:600]
    assert_clean_console(web)
