"""Page attack round 7 (after): replay, curve, highlights, habits, scoreboard, ranking.

Subjects: src/pactbreaker/web/js/after.js, curve.js, highlights.js, habits.js, board.js.
Real bot games are played through the engine first; every expected number below is built
in Python from the events (or from the /api/habits and /api/scoreboard answers), never
from the page. The pure-JS parts run in a headless page against a port-0 server that
only serves the real js/ files and the pre-played games. Replay, pacts, chart and
ranking run through the real server and real replay page, with the view of a played
game served back by route interception (the pattern of test_after.py).

Findings are @pytest.mark.xfail(strict=True) tests; everything else is a passing test
that was tried and held. No test waits longer than 40 s, most take about a second.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pactbreaker import views
from pactbreaker.bots import BOTS
from pactbreaker.odds import capture_chance
from pactbreaker.simulate import play

from tests.web.conftest import WEB_DIR
from tests.web.test_board import _StakeMixin, _build_game

pytestmark = pytest.mark.timeout(40)


class StakeGreedy(_StakeMixin, BOTS["greedy"]):
    pass


class StakeTraitor(_StakeMixin, BOTS["traitor"]):
    pass


def _stake_bot(name, seed):
    if name == "stake_greedy":
        return StakeGreedy(seed=seed)
    if name == "stake_traitor":
        return StakeTraitor(seed=seed)
    return BOTS[name](seed=seed)


CONFIGS = [
    (2, {}, "starter", ["stake_greedy", "stake_traitor"]),
    (4, {}, "starter", ["stake_greedy", "greedy", "opportunist", "defender"]),
    (6, {}, "starter", ["stake_greedy", "stake_traitor", "random", "greedy", "defender", "opportunist"]),
    (4, {"final_plague_round": 6}, "starter", ["stake_greedy", "stake_traitor", "pacifist", "faker"]),
    (6, {"fog": True, "final_plague_round": 8}, "starter", ["stake_greedy", "stake_traitor", "random", "greedy", "defender", "opportunist"]),
    (4, {"win_mode": "round_limit", "round_limit": 4}, "starter", ["stake_greedy", "stake_traitor", "random", "greedy"]),
    (6, {"win_mode": "domination", "domination_share": 0.5}, "starter", ["stake_greedy", "stake_traitor", "random", "greedy", "defender", "opportunist"]),
]


def _json(value):
    return json.loads(json.dumps(value))


def _build_games():
    games = []
    for index, (players, changes, shape, roster) in enumerate(CONFIGS):
        game = _build_game(index, players, changes, shape)
        play(game, {seat: _stake_bot(name, index * 100 + seat * 17) for seat, name in enumerate(roster)})
        fog_null_failed = 0
        if game.state.settings.fog:
            for seat in range(players):
                shown = views.view(game, seat)["events"]
                fog_null_failed += sum(
                    1 for e in shown if e["type"] == "attack_ended" and e["data"].get("captured") is False
                    and e["data"].get("lost") is None)
        games.append({
            "index": index, "players": players, "settings": game.state.settings.to_dict(),
            "world": _json(game.state.world.to_dict()),
            "names": [player.name for player in game.state.players],
            "events": _json(game.events),
            "final_owner": list(game.state.owner), "final_armies": list(game.state.armies),
            "fog_null_failed": fog_null_failed,
        })
    return games


DRIVER_HTML = """<!doctype html><html><body><script type="module">
const data = await (await fetch('/data.json')).json();
const curve = await import('/js/curve.js');
const hl = await import('/js/highlights.js');
const board = await import('/js/board.js');
const out = [];
for (const g of data) {
  const seats = g.names.map((_, i) => i);
  const c = curve.landsOverTime(g.events, seats);
  out.push({ index: g.index, turns: c.turns, counts: Object.fromEntries(c.counts), rounds: c.rounds,
    highlights: hl.highlights(g.events, g.names, g.world, g.settings),
    atOwner: board.boardAt(g.world, g.events, g.events.at(-1).no).owner,
    atArmies: board.boardAt(g.world, g.events, g.events.at(-1).no).armies,
    finalOwner: g.final_owner, finalArmies: g.final_armies, fogNullFailed: g.fog_null_failed });
}
// takeChance: default dice and non-standard dice, against odds.py values fed back in by Python
const take = [];
for (const [a, d, ad, dd] of [[1,1,3,2],[1,2,3,2],[2,2,3,2],[3,5,3,2],[3,2,2,1],[3,5,2,1],[10,8,3,2],[200,200,3,2]]) take.push([a, d, ad, dd, hl.takeChance(a, d, ad, dd)]);
// an unlikely win priced with non-standard dice (2 v 1): free 3 against 5 is 29%, not the default 21%
const ev = (no, rnd, who, typ, data) => ({ no, round: rnd, turn_no: 1, seat: who, type: typ, visible_to: null, data });
const unusual = hl.highlights([
  ev(1, 1, 0, "game_started", { names: ["Ana", "Ben"] }),
  ev(2, 1, 0, "attack_started", { from: 3, to: 7, attacker: 0, defender: 1, armies: 4, defenders: 5 }),
  ev(3, 1, 0, "attack_ended", { from: 3, to: 7, lost: 0, killed: 0, captured: true, chance: 1.0, turn_chance: 0.2, needed: 0.1, real_try: true }),
], ["Ana", "Ben"], null, { attack_dice: 2, defend_dice: 1 });
// final plague emptying a land ends the hold on its region (the fix of ATTACK-PAGE-10 fault 8)
const world = { territories: [{ id: 0, name: "Oak", region: 0 }, { id: 1, name: "Elm", region: 0 },
                               { id: 2, name: "Fir", region: 1 }, { id: 3, name: "Ash", region: 1 }],
  regions: [{ id: 0, name: "West", bonus: 2 }, { id: 1, name: "East", bonus: 1 }] };
const plagueRegion = hl.highlights([
  ev(1, 1, 0, "game_started", { names: ["Ana", "Ben"], owner: [0, 0, 1, 1] }),
  ev(2, 1, 0, "final_plague", { round: 1, losses: { 0: 1 }, territories: [[0, 1]], emptied: [0] }),
  ev(3, 2, 1, "conquered", { from: 1, to: 0, armies: 2, previous_owner: null }),
], ["Ana", "Ben"], world);
// a joint-target break where neither tried: the stake is destroyed, not paid to the victim
const jointBroken = hl.highlights([
  ev(1, 1, 0, "game_started", { names: ["Ana", "Ben"] }),
  ev(2, 1, 0, "pact_signed", { pact_id: 0, a: 0, b: 1, terms: { kind: "joint_target", target: 2, rounds: 3, secret: false, stakes: { 0: 2, 1: 2 }, sweeteners: {} } }),
  ev(3, 4, 0, "pact_broken", { pact_id: 0, by: 0, victim: 1, terms: { kind: "joint_target", target: 2, rounds: 3, stakes: { 0: 2, 1: 2 }, sweeteners: {} }, why: "joint_target" }),
  ev(4, 4, null, "pact_ended", { pact_id: 0, reason: "time", kept: [] }),
], ["Ana", "Ben"]);
// fog: a failed attack whose numbers are redacted (rolls dropped) must leave both lands unknown
const fogWorld = { name: "W", territories: [{ id: 0, name: "A", region: 0, x: 0, y: 0, polygon: [] },
    { id: 1, name: "B", region: 0, x: 0, y: 0, polygon: [] }],
  regions: [{ id: 0, name: "R", bonus: 1 }], edges: [[0, 1]], sea_edges: [] };
const fogView = board.boardFromView({ world: fogWorld, players: [{ seat: 0, name: "P0", alive: true }, { seat: 1, name: "P1", alive: true }],
  territories: [{ id: 0, owner: 0, armies: 5, reserved: 0 }, { id: 1, owner: 1, armies: 4, reserved: 0 }],
  phase: "attack", round: 1, turn: { seat: 0, phase: "attack", round: 1 }, winner: null, pacts: [], events: [] });
const fogAfter = board.apply(fogView, { no: 2, round: 1, turn_no: 1, seat: 0, type: "attack_ended",
  data: { from: 0, to: 1, lost: null, killed: null, captured: false, chance: null, turn_chance: null, needed: null, real_try: false } }).armies;
window.__result = { games: out, take, unusual, plagueRegion, jointBroken, fogAfter };
window.__done = true;
</script></body></html>"""


@pytest.fixture(scope="module")
def pure_games(tmp_path_factory):
    games = _build_games()
    path = tmp_path_factory.mktemp("attack13") / "games.json"
    path.write_text(json.dumps(games), encoding="utf-8")
    return games, path


@pytest.fixture(scope="module")
def pure_server(pure_games, browser):
    _games, path = pure_games

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/data.json"):
                body = path.read_bytes()
                ctype = "application/json"
            elif self.path.startswith("/js/"):
                body = (WEB_DIR / self.path[1:]).read_bytes()
                ctype = "text/javascript"
            else:
                body = DRIVER_HTML.encode()
                ctype = "text/html"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def run_pure(browser, pure_server):
    page = browser.new_page()
    try:
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(pure_server + "/")
        page.wait_for_function("window.__done === true", timeout=20000)
        result = page.evaluate("window.__result")
        assert not errors, errors
        return result
    finally:
        page.close()


# -- curve ---------------------------------------------------------------------


def _expected_curve(events, seats):
    owner = []
    counts = {seat: [] for seat in seats}
    rounds = []
    round_no = None
    turns = 0
    last_owner = None

    def note():
        for seat in seats:
            counts[seat].append(sum(1 for who in owner if who == seat))

    for event in events:
        data = event.get("data") or {}
        if event.get("type") == "game_started" and isinstance(data.get("owner"), list):
            owner = list(data["owner"])
            note()
            last_owner = tuple(owner)
        if not owner:
            continue
        if event.get("type") == "turn_started" and isinstance(event.get("round"), int) and event["round"] != round_no:
            round_no = event["round"]
            if round_no > 0:
                rounds.append([turns, round_no])
        if event.get("type") == "conquered" and isinstance(data.get("to"), int):
            owner[data["to"]] = event.get("seat")
        if event.get("type") in ("black_death", "final_plague"):
            for land in data.get("emptied") or []:
                owner[land] = None
        if event.get("type") == "turn_ended":
            turns += 1
            note()
            last_owner = tuple(owner)
        elif event.get("type") == "game_over" and tuple(owner) != last_owner:
            # a game that ends in the middle of a turn, or in the Final Plague, still
            # changes the board after the last turn_ended; a plain game_over does not
            turns += 1
            note()
            last_owner = tuple(owner)
    return turns, counts, rounds


def test_curve_matches_turn_ended_oracle(pure_games, browser, pure_server):
    games, _path = pure_games
    result = run_pure(browser, pure_server)
    by_index = {entry["index"]: entry for entry in result["games"]}
    for game in games:
        seats = list(range(game["players"]))
        turns, counts, rounds = _expected_curve(game["events"], seats)
        got = by_index[game["index"]]
        assert got["turns"] == turns, (game["index"], got["turns"], turns)
        assert got["counts"] == {str(seat): counts[seat] for seat in seats}, game["index"]
        assert got["rounds"] == rounds, game["index"]


# -- highlights ----------------------------------------------------------------


def test_takechance_matches_odds_py(pure_games, browser, pure_server):
    result = run_pure(browser, pure_server)
    for attackers, defenders, attack_dice, defend_dice, value in result["take"]:
        want = capture_chance(attackers, defenders, attack_dice=attack_dice, defend_dice=defend_dice)
        assert abs(value - want) < 1e-9, (attackers, defenders, attack_dice, defend_dice, value, want)
    # the settings of the game, not the 3 v 2 default, price an unlikely win
    want_pct = round(capture_chance(3, 5, attack_dice=2, defend_dice=1) * 100)
    assert len(result["unusual"]) == 1 and result["unusual"][0]["title"] == "The unlikely win", result["unusual"]
    assert f"{want_pct} % at best" in result["unusual"][0]["text"], result["unusual"]
    assert want_pct != round(capture_chance(3, 5) * 100)  # the two pricings really differ here
    # a Final Plague emptying ends the hold on a region, as the Black Death fix did
    assert all("whole region" not in entry["title"] for entry in result["plagueRegion"]), result["plagueRegion"]


def test_highlights_deciding_round_counts_empty_lands(pure_games, browser, pure_server):
    games, _path = pure_games
    result = run_pure(browser, pure_server)
    by_index = {entry["index"]: entry for entry in result["games"]}
    for game in games:
        events = game["events"]
        winner = next(e["data"]["winner"] for e in events if e["type"] == "game_over")
        counts = {}
        for e in events:
            if e["type"] == "conquered" and e.get("seat") == winner:
                counts[e["round"]] = counts.get(e["round"], 0) + 1
        if not counts or max(counts.values()) < 2:
            continue
        want_round = max(counts, key=lambda r: counts[r])  # first round with the maximum
        want_no = next((e["no"] for e in events if e["type"] == "round_ended" and e["round"] == want_round), None)
        if want_no is None:
            want_no = [e["no"] for e in events if e["type"] == "conquered" and e.get("seat") == winner
                       and e["round"] == want_round][-1]
        entry = next((h for h in by_index[game["index"]]["highlights"] if h["title"] == "The winner's biggest round"), None)
        assert entry is not None, (game["index"], by_index[game["index"]]["highlights"])
        assert entry["no"] == want_no, (game["index"], entry, want_round)
        assert entry["text"] == f"{game['names'][winner]} took {counts[want_round]} lands in round {want_round}.", \
            (game["index"], entry, counts)


def test_highlights_broken_joint_target_stake_destroyed(pure_games, browser, pure_server):
    result = run_pure(browser, pure_server)
    broken = [entry for entry in result["jointBroken"] if "breaks" in entry["title"]]
    assert len(broken) == 1, result["jointBroken"]
    assert "went to" not in broken[0]["text"], broken
    assert broken[0]["text"] == "Ana broke the pact with Ben.", broken


def test_highlights_numbers_against_real_games(pure_games, browser, pure_server):
    games, _path = pure_games
    result = run_pure(browser, pure_server)
    by_index = {entry["index"]: entry for entry in result["games"]}
    for game in games:
        events = game["events"]
        settings = game["settings"]
        entries = by_index[game["index"]]["highlights"]
        assert len(entries) <= 8
        nos = [entry["no"] for entry in entries]
        assert nos == sorted(nos)
        by_no = {e["no"]: e for e in events}
        for entry in entries:
            assert entry["no"] in by_no, entry
            event = by_no[entry["no"]]
            if entry["title"] == "The unlikely win":
                assert event["type"] == "attack_ended" and event["data"]["captured"] is True
                start = next(e for e in reversed(events[:events.index(event)]) if e["type"] == "attack_started")
                pct = round(capture_chance(start["data"]["armies"] - 1, start["data"]["defenders"],
                                           attack_dice=settings.get("attack_dice", 3),
                                           defend_dice=settings.get("defend_dice", 2)) * 100)
                assert f"{pct} % at best" in entry["text"], (entry, pct)
                assert 1 - pct / 100 >= 0.6, entry
            elif entry["title"] == "The unlikely loss":
                assert event["type"] == "attack_ended" and event["data"]["captured"] is False
                assert f"{round(event['data']['chance'] * 100)} % chance" in entry["text"], entry
                assert event["data"]["chance"] >= 0.6, entry
            elif entry["title"] == "The biggest army beaten":
                assert event["type"] == "attack_ended" and event["data"]["killed"] >= 2
                best = max((e["data"]["killed"], e["no"]) for e in events
                           if e["type"] == "attack_ended" and isinstance(e["data"].get("killed"), int))
                assert entry["no"] == min(e["no"] for e in events if e["type"] == "attack_ended"
                                          and e["data"].get("killed") == best[0]), entry
            elif entry["title"] == "The Black Death's worst round":
                assert event["type"] == "black_death"
                assert entry["no"] == next(e["no"] for e in events if e["type"] == "black_death"
                                           and e["data"].get("loss") == max(
                                               x["data"]["loss"] for x in events if x["type"] == "black_death")), entry
            elif entry["title"].endswith("is out"):
                assert event["type"] == "eliminated" and game["names"][event["data"]["seat"]] in entry["text"], entry
    # the win and the loss are two moments now: at least one real game shows both
    assert any({"The unlikely win", "The unlikely loss"} <= {h["title"] for h in entry["highlights"]}
               for entry in result["games"]), "no real game showed both an unlikely win and an unlikely loss"


# -- board ---------------------------------------------------------------------


def test_board_at_final_matches_server_truth(pure_games, browser, pure_server):
    result = run_pure(browser, pure_server)
    for entry in result["games"]:
        assert entry["atOwner"] == entry["finalOwner"], entry["index"]
        assert entry["atArmies"] == entry["finalArmies"], entry["index"]


def test_fog_games_produce_redacted_failed_attacks(pure_games):
    # the scenario for the next test really happens: seat views of fog games
    # hold attack_ended events with captured False and lost/killed null
    fog = [game for game in pure_games[0] if game["index"] == 4]
    assert fog and fog[0]["fog_null_failed"] > 0, fog


def test_board_fog_attack_ended_null_is_unknown(pure_games, browser, pure_server):
    result = run_pure(browser, pure_server)
    assert result["fogAfter"] == [None, None], result["fogAfter"]


# -- replay page (real server, played game's view served back) -----------------


def _wait_for_over(web, game, timeout=12.0):
    deadline = time.monotonic() + timeout
    token = game.get("host_token") or game["seat_tokens"]["0"]
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", f"/api/games/{game['id']}", token=token)
        if status == 200 and (data.get("phase") == "over" or data.get("status", {}).get("state") == "over"):
            return data
        time.sleep(0.2)
    raise AssertionError("the bot game did not finish in time")


def _seed_tokens(page, web, game):
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """([admin, id, host, seatTokens]) => {
            localStorage.setItem("pactbreaker.admin", JSON.stringify(admin));
            localStorage.setItem("pactbreaker.tokens", JSON.stringify({
                [id]: {seat: 0, token: seatTokens["0"] || null, host: host || null}}));
        }""",
        [web.admin_token, game["id"], game.get("host_token"), game.get("seat_tokens", {})],
    )


def _serve_view(page, game, view):
    def handle(route):
        url = route.request.url
        if url.endswith(f"/api/games/{game['id']}") and route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(view))
        elif url.endswith(f"/api/games/{game['id']}/thoughts"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"thoughts": []}))
        else:
            route.continue_()

    page.route("**/api/games/**", handle)


def _played_game(index, players, changes, roster, seed_base):
    game = _build_game(index, players, changes, "starter")
    play(game, {seat: _stake_bot(name, seed_base + seat * 17) for seat, name in enumerate(roster)})
    return game


def _view_of(game, roster):
    return {
        "settings": game.state.settings.to_dict(),
        "world": _json(game.state.world.to_dict()),
        "seats": [{"seat": i, "name": player.name, "kind": "bot", "bot": roster[i]}
                  for i, player in enumerate(game.state.players)],
        "events": _json(game.events),
        "you": {"seat": 0, "role": "seat", "allowed": [], "waiting": [], "minds_open": True, "facts": None},
        "phase": "over", "winner": game.state.winner, "round": game.state.round,
    }


def _open_replay_with_view(web, game, view):
    _seed_tokens(web.page, web, game)
    _serve_view(web.page, game, view)
    web.page.goto(web.base_url + f"#/replay/{game['id']}")
    web.page.wait_for_selector(".a-map svg", timeout=8000)
    web.page.wait_for_function("() => document.querySelector('.a-position')?.textContent.startsWith('Event 1 of ')",
                               timeout=8000)


def test_replay_pacts_tab_counts_both_breakers(web):
    # probe: this deterministic game breaks one joint-target pact twice (by both parties)
    game = _played_game(9, 4, {}, ["stake_greedy", "stake_traitor", "random", "defender"], 9000)
    roster = ["stake_greedy", "stake_traitor", "random", "defender"]
    view = _view_of(game, roster)
    kept, broken = Counter(), Counter()
    for event in game.events:
        if event["type"] == "pact_ended":
            for seat in event["data"].get("kept") or []:
                kept[seat] += 1
        elif event["type"] == "pact_broken":
            broken[event["data"]["by"]] += 1
    assert sum(broken.values()) >= 2  # the double break is really in the game
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, view)
    web.page.locator(".a-tab", has_text="Pacts").click()
    web.page.locator(".a-pact-scores").wait_for(timeout=8000)
    text = web.page.locator(".a-pact-scores").inner_text()
    for player in game.state.players:
        assert f"{player.name}: kept {kept.get(player.seat, 0)}, broken {broken.get(player.seat, 0)}" in text, text


def test_replay_narration_names_future_pact_ended(web):
    from pactbreaker import worldmap

    world = worldmap.small_map()
    events = [
        {"no": 1, "round": 1, "turn_no": 0, "seat": 0, "type": "game_started", "visible_to": None,
         "data": {"order": [0, 1], "owner": [0, 0, 1, 1], "armies": [2, 2, 2, 2], "names": ["Ana", "Ben"]}},
        {"no": 2, "round": 1, "turn_no": 0, "seat": 0, "type": "turn_started", "visible_to": None,
         "data": {"armies_due": 1, "best_chance": 0.5}},
        {"no": 3, "round": 1, "turn_no": 0, "seat": 0, "type": "pact_signed", "visible_to": None,
         "data": {"pact_id": 0, "a": 0, "b": 1, "terms": {"kind": "ceasefire", "rounds": 3, "secret": False,
                                                         "stakes": {}, "sweeteners": {}}}},
        {"no": 4, "round": 2, "turn_no": 1, "seat": 1, "type": "pact_ended", "visible_to": None,
         "data": {"pact_id": 0, "reason": "time", "kept": [0, 1]}},
    ]
    view = {"settings": {}, "world": _json(world.to_dict()),
            "seats": [{"seat": 0, "name": "Ana", "kind": "bot", "bot": "greedy"},
                      {"seat": 1, "name": "Ben", "kind": "bot", "bot": "defender"}],
            "events": events,
            "you": {"seat": 0, "role": "seat", "allowed": [], "waiting": [], "minds_open": True, "facts": None},
            "phase": "over", "winner": None, "round": 2}
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, view)
    narration = web.page.locator(".a-narration").inner_text()
    assert "Ana and Ben's ceasefire pact ended: time ran out." in narration, narration


def _oracle_board_at(events, index):
    owner, armies = [], []
    for event in events[: index + 1]:
        data = event.get("data") or {}
        if event.get("type") == "game_started":
            owner, armies = list(data["owner"]), list(data["armies"])
        elif event.get("type") == "placed":
            for entry in data.get("placements") or []:
                armies[entry["territory"]] += entry["armies"]
        elif event.get("type") == "roll":
            armies[data["from"]] -= data["attack_loss"]
            armies[data["to"]] -= data["defend_loss"]
        elif event.get("type") == "conquered":
            armies[data["from"]] -= data["armies"]
            armies[data["to"]] = data["armies"]
            owner[data["to"]] = event.get("seat")
        elif event.get("type") == "moved":
            armies[data["from"]] -= data["armies"]
            armies[data["to"]] += data["armies"]
        elif event.get("type") == "armies_left":
            for tid, count in data.get("territories") or []:
                armies[tid] -= count
        elif event.get("type") in ("black_death", "final_plague"):
            for tid, count in data.get("territories") or []:
                armies[tid] -= count
            for tid in data.get("emptied") or []:
                owner[tid] = None
                armies[tid] = 0
    return owner, armies


def _map_state(page):
    return {int(row[0]): (row[1] or None, row[2]) for row in page.locator(".pb-land").evaluate_all(
        "els => els.map(el => [el.getAttribute('data-id'), el.getAttribute('data-owner'), el.getAttribute('data-armies')])")}


def _assert_map(page, events, index):
    owner, armies = _oracle_board_at(events, index)
    got = _map_state(page)
    assert page.locator(".a-position").inner_text().startswith(f"Event {index + 1} of "), page.locator(".a-position").inner_text()
    for tid in range(len(owner)):
        want = (None if owner[tid] is None else str(owner[tid]), str(armies[tid]))
        assert got[tid] == want, (index, tid, got.get(tid), want)


def test_replay_stepping_forward_and_back_matches_board(web):
    game = _played_game(42, 2, {"win_mode": "round_limit", "round_limit": 3},
                        ["stake_greedy", "stake_traitor"], 4200)
    assert len(game.events) > 101  # crosses the every-100 checkpoint
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _view_of(game, ["stake_greedy", "stake_traitor"]))
    events = game.events
    _assert_map(web.page, events, 0)
    for target in (50, 100, 101, len(events) - 1):
        web.page.evaluate(
            """(n) => { const b = document.querySelector('[aria-label="Next event"]');
                for (let i = 0; i < n; i += 1) b.click(); }""",
            target - int(web.page.locator(".a-position").inner_text().split(" of ")[0].split()[1]) + 1)
        _assert_map(web.page, events, target)
    # back by keyboard, then by the button, across the checkpoint both ways
    web.page.evaluate("document.body.focus()")
    for _ in range(3):
        web.page.keyboard.press("ArrowLeft")
    _assert_map(web.page, events, len(events) - 4)
    web.page.evaluate(
        """(n) => { const b = document.querySelector('[aria-label="Previous event"]');
            for (let i = 0; i < n; i += 1) b.click(); }""",
        len(events) - 4 - 100)
    _assert_map(web.page, events, 100)
    web.page.evaluate(
        """(n) => { const b = document.querySelector('[aria-label="Next event"]');
            for (let i = 0; i < n; i += 1) b.click(); }""", 1)
    _assert_map(web.page, events, 101)


def test_replay_chart_matches_round_counts(web):
    game = _played_game(42, 2, {"win_mode": "round_limit", "round_limit": 3},
                        ["stake_greedy", "stake_traitor"], 4200)
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _view_of(game, ["stake_greedy", "stake_traitor"]))
    events = game.events
    owner = []
    by_round, last_index = {}, {}
    for i, event in enumerate(events):
        data = event.get("data") or {}
        if event["type"] == "game_started":
            owner = list(data["owner"])
        elif event["type"] == "conquered":
            owner[data["to"]] = event.get("seat")
        elif event["type"] in ("black_death", "final_plague"):
            for land in data.get("emptied") or []:
                owner[land] = None
        if isinstance(event.get("round"), int):
            by_round[event["round"]] = [sum(1 for who in owner if who == seat)
                                        for seat in range(len(game.state.players))]
            last_index[event["round"]] = i
    rounds = sorted(by_round)
    max_y = max(1, max(count for counts in by_round.values() for count in counts))

    def x_for(round_no):
        return 28 + (last_index[round_no] / (len(events) - 1)) * (600 - 28 - 8)

    def y_for(value):
        return 8 + (1 - value / max_y) * (90 - 8 - 16)

    polylines = web.page.locator(".a-chart polyline").evaluate_all("els => els.map(el => el.getAttribute('points'))")
    assert len(polylines) == len(game.state.players), polylines
    for seat, points in enumerate(polylines):
        want = " ".join(f"{x_for(r)},{y_for(by_round[r][seat])}" for r in rounds)
        got_points = [(float(x), float(y)) for x, y in (p.split(",") for p in points.split())]
        want_points = [(float(x), float(y)) for x, y in (p.split(",") for p in want.split())]
        assert len(got_points) == len(want_points), (seat, points, want)
        for (gx, gy), (wx, wy) in zip(got_points, want_points):
            assert abs(gx - wx) < 0.01 and abs(gy - wy) < 0.01, (seat, points, want)


def test_replay_ranking_matches_game_over(web):
    game = _played_game(42, 2, {"win_mode": "round_limit", "round_limit": 3},
                        ["stake_greedy", "stake_traitor"], 4200)
    over = next(e for e in game.events if e["type"] == "game_over")
    dummy = web.new_game(seats=["greedy", "defender"], settings="quick")
    _open_replay_with_view(web, dummy, _view_of(game, ["stake_greedy", "stake_traitor"]))
    names = [game.state.players[seat].name for seat in over["data"]["ranking"]]
    ranking = web.page.locator(".a-ranking li").all_inner_texts()
    assert len(ranking) == len(names)
    for i, (text, name) in enumerate(zip(ranking, names)):
        assert text.startswith(f"{i + 1}.") and name in text, (ranking, names)
    assert game.state.players[over["data"]["winner"]].name in web.page.locator(".a-result-line").inner_text()


# -- scores and habits ----------------------------------------------------------


def test_scores_sort_by_rank_reverses(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    _wait_for_over(web, game)
    deadline = time.monotonic() + 12.0
    rows = []
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/scoreboard")
        rows = data.get("rows", []) if status == 200 else []
        if len(rows) >= 2:
            break
        time.sleep(0.2)
    assert len(rows) >= 2 and len({row["rating"] for row in rows}) == len(rows), rows  # the order is a real order
    web.page.goto(web.base_url + "#/scores")
    web.page.locator("tbody tr").nth(1).wait_for(timeout=8000)

    def order():
        return [td.inner_text() for td in web.page.locator('tbody td[data-label="Player"]').all()]

    first = order()
    rank_button = web.page.locator('th button.a-sort').first
    assert "Rank" in rank_button.inner_text()
    rank_button.click()
    rank_button.click()
    assert order() == list(reversed(first)), (first, order())


_BARS = [("keeps_its_word", "pacts", False), ("boldness", "attacks", False),
         ("hunts_the_leader", "attacks", False), ("says_yes", "offers", False),
         ("talks", "turns", True)]


def _parse_setup(setup):
    parts, current, escaped = [], "", False
    for ch in setup:
        if escaped:
            current += ch
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            parts.append(current)
            current = ""
        else:
            current += ch
    parts.append(current)
    model, thinking, personality = (parts + ["", "", ""])[:3]
    name = f"Bot {model[4:]}" if model.startswith("bot:") else model or "Player"
    if thinking and thinking != "person":
        name += f" · {thinking}"
    if personality:
        name += f" · {personality}"
    return name


def test_habits_page_numbers_match_api(web):
    game = web.new_game(seats=["greedy", "defender"], settings="quick")
    _wait_for_over(web, game)
    deadline = time.monotonic() + 12.0
    data = {}
    while time.monotonic() < deadline:
        status, data, _ = web.request("GET", "/api/habits")
        if status == 200 and data.get("entries"):
            break
        time.sleep(0.2)
    assert data.get("entries"), "no habits recorded"
    web.page.goto(web.base_url + "#/scores")
    web.page.locator(".h-card").first.wait_for(timeout=8000)
    assert web.page.locator(".h-card").count() == len(data["entries"])
    for card, entry in zip(web.page.locator(".h-card").all(), data["entries"]):
        assert card.locator("h3").inner_text() == _parse_setup(entry["setup"]), entry
        assert card.locator(".h-games").inner_text() == (
            f"{entry['games']} counted {'game' if entry['games'] == 1 else 'games'}")
        numbers, counts = card.locator(".h-num").all_inner_texts(), card.locator(".h-counts").all_inner_texts()
        assert len(numbers) == len(counts) == 5
        for (key, unit, letters), number, count in zip(_BARS, numbers, counts):
            found = entry["numbers"][key]
            of, yes = found.get("of", 0), found.get("yes", 0)
            if of < 5:
                want_number = "too few to tell"
            elif letters:
                # a JSON 0.0 is the JS number 0, and JS prints it as "0", not "0.0"
                value = found["value"]
                want_number = f"{int(value) if float(value).is_integer() else value} letters per turn"
            else:
                want_number = f"{round(found['value'] * 100)}%"
            want_count = (f"{found.get('letters', yes)} letters in {of} turns" if letters
                          else f"{yes} of {of} {unit}")
            assert number == want_number, (key, number, want_number, entry)
            assert count == want_count, (key, count, want_count, entry)
