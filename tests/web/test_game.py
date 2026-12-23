"""Play screen tests: game.js and game.css against the real server with bots.

The board.js and chat.js stand-ins live in a temporary copy of the web folder
only, never in src. Whole games are played by clicking only what the screen
offers, at all three sizes.
"""

from __future__ import annotations

import shutil
import threading
import time

import pytest

from pactbreaker.server import GameServer
from pactbreaker.settings import make as make_settings
from tests.web.conftest import WEB_DIR, Web

BOARD_JS = """
const MARKS = ["●", "◆", "▲", "■", "★", "✦"];
function clone(board) {
  return {
    seats: board.seats.map((s) => ({ ...s })),
    owner: board.owner.slice(),
    armies: board.armies.slice(),
    reserved: board.reserved.slice(),
    round: board.round,
    turn: board.turn,
    phase: board.phase,
    pacts: new Map(board.pacts),
    world: board.world,
    winner: board.winner,
    lastNo: board.lastNo,
  };
}
export function boardFromView(view) {
  const territories = Array.isArray(view?.territories) ? view.territories : [];
  return {
    seats: (view?.players || []).map((p) => ({ seat: p.seat, name: p.name || "", alive: p.alive !== false, mark: MARKS[p.seat % MARKS.length] })),
    owner: territories.map((t) => t.owner ?? null),
    armies: territories.map((t) => Number.isInteger(t.armies) ? t.armies : 0),
    reserved: territories.map((t) => Number.isInteger(t.reserved) ? t.reserved : 0),
    round: view?.round ?? 0,
    turn: view?.turn?.seat ?? null,
    phase: view?.phase ?? "",
    pacts: new Map((view?.pacts || []).map((p) => [p.id, { ...p }])),
    world: view?.world || { territories: [] },
    winner: view?.winner ?? null,
    lastNo: Number.isInteger(view?.number) ? view.number : ((view?.events || []).at(-1)?.no ?? 0),
  };
}
export function apply(board, event) {
  if (!board || !event || typeof event !== "object") return board;
  const next = clone(board);
  const d = event.data && typeof event.data === "object" ? event.data : {};
  const setTerritories = (list) => {
    for (const pair of Array.isArray(list) ? list : []) {
      if (Array.isArray(pair) && Number.isInteger(pair[0]) && Number.isInteger(pair[1])) {
        next.armies[pair[0]] = pair[1];
        if (pair[1] === 0) next.owner[pair[0]] = null;
      }
    }
  };
  switch (event.type) {
    case "turn_started":
      if (Number.isInteger(event.round)) next.round = event.round;
      if (Number.isInteger(event.seat)) next.turn = event.seat;
      break;
    case "placed":
      for (const p of d.placements || []) {
        if (Number.isInteger(p.territory) && Number.isInteger(p.armies)) next.armies[p.territory] += p.armies;
      }
      break;
    case "roll":
      if (Number.isInteger(d.from) && Number.isInteger(d.attack_loss)) next.armies[d.from] = Math.max(0, next.armies[d.from] - d.attack_loss);
      if (Number.isInteger(d.to) && Number.isInteger(d.defend_loss)) next.armies[d.to] = Math.max(0, next.armies[d.to] - d.defend_loss);
      break;
    case "conquered":
      if (Number.isInteger(d.to)) {
        next.owner[d.to] = Number.isInteger(event.seat) ? event.seat : next.owner[d.to];
        if (Number.isInteger(d.armies)) next.armies[d.to] = d.armies;
      }
      break;
    case "moved":
      if (Number.isInteger(d.from) && Number.isInteger(d.to) && Number.isInteger(d.armies)) {
        next.armies[d.from] -= d.armies;
        next.armies[d.to] += d.armies;
      }
      break;
    case "black_death":
    case "final_plague":
      setTerritories(d.territories);
      break;
    case "armies_left":
      setTerritories(d.territories);
      break;
    case "eliminated": {
      const seat = d.seat;
      const entry = next.seats.find((s) => s.seat === seat);
      if (entry) entry.alive = false;
      next.owner = next.owner.map((owner, i) => owner === seat ? null : owner);
      next.armies = next.armies.map((value, i) => next.owner[i] === null && d.seat === seat ? value : value);
      break;
    }
    case "pact_signed":
      next.pacts.set(d.pact_id, { id: d.pact_id, a: d.a, b: d.b, terms: d.terms, status: "active" });
      break;
    case "pact_broken": {
      const pact = next.pacts.get(d.pact_id);
      if (pact) { pact.status = "broken"; pact.broken_by = d.by; }
      break;
    }
    case "pact_ended": {
      const pact = next.pacts.get(d.pact_id);
      if (pact) pact.status = "ended";
      break;
    }
    case "game_over":
      next.winner = Number.isInteger(d.winner) ? d.winner : null;
      next.phase = "over";
      break;
    case "round_ended":
      if (Number.isInteger(d.round)) next.round = d.round;
      break;
    default:
      break;
  }
  if (Number.isInteger(event.no)) next.lastNo = Math.max(next.lastNo || 0, event.no);
  return next;
}
export function boardAt(world, events, no) {
  const size = (world?.territories || []).length;
  let board = { seats: [], owner: new Array(size).fill(null), armies: new Array(size).fill(0),
    reserved: new Array(size).fill(0), round: 0, turn: null, phase: "", pacts: new Map(), world, winner: null, lastNo: 0 };
  for (const event of events || []) {
    if (!Number.isInteger(event.no) || event.no > no) continue;
    if (event.type === "game_started") {
      board.owner = (event.data?.owner || []).slice();
      board.armies = (event.data?.armies || []).slice();
      board.seats = Object.entries(event.data?.names || {}).map(([seat, name]) => ({ seat: Number(seat), name, alive: true, mark: MARKS[Number(seat) % MARKS.length] }));
    }
    board = apply(board, event);
  }
  return board;
}
export function describe(event, board, themeNames) {
  if (!event || typeof event !== "object") return "";
  const name = (seat) => board?.seats?.find((s) => s.seat === seat)?.name || (Array.isArray(themeNames) && Number.isInteger(seat) ? themeNames[seat % themeNames.length] : "Someone");
  const land = (territoryId) => (board?.world?.territories || []).find((t) => t.id === territoryId)?.name || `Land ${territoryId + 1}`;
  const d = event.data || {};
  switch (event.type) {
    case "conquered": return `${name(event.seat)} took ${land(d.to)} from ${name(d.previous_owner)}.`;
    case "placed": return `${name(event.seat)} placed ${d.placements?.length || 0} group${d.placements?.length === 1 ? "" : "s"} of armies.`;
    case "moved": return `${name(event.seat)} moved ${d.armies} armies from ${land(d.from)} to ${land(d.to)}.`;
    case "eliminated": return `${name(d.seat)} was knocked out.`;
    case "black_death": return `The Black Death took ${d.loss} armies from ${name(d.seat)}.`;
    case "final_plague": return `The Final Plague hit in round ${d.round}.`;
    case "game_over": return isIntWinner(d) ? `${name(d.winner)} wins.` : "The game is over.";
    case "pact_signed": return `${name(d.a)} and ${name(d.b)} signed a pact.`;
    case "pact_broken": return `${name(d.by)} broke a pact with ${name(d.victim)}.`;
    default: return "";
  }
  function isIntWinner(d) { return Number.isInteger(d.winner); }
}
export function important(event) {
  return ["conquered", "pact_signed", "pact_broken", "eliminated", "black_death", "final_plague",
    "game_over", "message", "reply", "offer", "answer", "talked"].includes(event?.type);
}
"""

CHAT_JS = """
export function createChat(container, opts) {
  const log = document.createElement("div");
  const composeBox = document.createElement("div");
  container.append(log, composeBox);
  let lastOffer = null;
  function line(text) {
    const node = document.createElement("p");
    node.textContent = String(text);
    log.appendChild(node);
  }
  return {
    event(e) {
      if (!e || typeof e !== "object") return;
      if (e.type === "offer") lastOffer = e.data;
      if (e.type === "message" || e.type === "reply") line(`${e.type} from seat ${e.data?.from} to ${e.data?.to}.`);
      if (e.type === "offer") line(`Offer from seat ${e.data?.from} to ${e.data?.to}.`);
      if (e.type === "answer") line(`Answer from seat ${e.data?.from}.`);
    },
    text(p) { if (p && typeof p.text === "string") line(p.text); },
    thinking() {},
    diary() {},
    setBoard() {},
    setOpen() {},
    compose(waiting) {
      while (composeBox.firstChild) composeBox.removeChild(composeBox.firstChild);
      for (const entry of waiting || []) {
        if (!entry || typeof entry !== "object") continue;
        if (entry.kind === "reply") {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = "Reply: thanks";
          button.addEventListener("click", () => opts.onSend({ type: "reply", id: entry.id, text: "Thanks." }));
          composeBox.appendChild(button);
        } else if (entry.kind === "answer") {
          const refuse = document.createElement("button");
          refuse.type = "button";
          refuse.textContent = "Refuse offer";
          refuse.addEventListener("click", () => opts.onSend({ type: "answer", id: entry.id, answer: "refuse", text: null }));
          const accept = document.createElement("button");
          accept.type = "button";
          accept.textContent = "Accept offer";
          accept.addEventListener("click", () => opts.onSend({
            type: "answer", id: entry.id, answer: "accept", sources: [],
            terms: lastOffer?.terms || { kind: "ceasefire", rounds: 1, secret: false, stakes: {}, sweeteners: {} },
          }));
          composeBox.append(refuse, accept);
        }
      }
    },
    destroy() { container.remove(); },
  };
}
"""


def _make_fixture(tmp_path, browser, with_chat=True):
    web_dir = tmp_path / "web"
    shutil.copytree(WEB_DIR, web_dir)
    (web_dir / "js" / "board.js").write_text(BOARD_JS)
    if with_chat:
        (web_dir / "js" / "chat.js").write_text(CHAT_JS)
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(web_dir))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    fixture = Web(f"http://127.0.0.1:{httpd.server_address[1]}", httpd, browser, tmp_path)
    fixture.page = fixture.new_page()
    return fixture, httpd, thread


@pytest.fixture
def gweb(tmp_path, browser):
    fixture, httpd, thread = _make_fixture(tmp_path, browser, with_chat=True)
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@pytest.fixture
def gweb_nochat(tmp_path, browser):
    fixture, httpd, thread = _make_fixture(tmp_path, browser, with_chat=False)
    try:
        yield fixture
    finally:
        fixture.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def assert_clean(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


def quick_settings(round_limit=2):
    settings = make_settings("quick").to_dict()
    settings["players"] = 2
    settings["round_limit"] = round_limit
    return settings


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


def open_host(web, game, viewport=(1280, 800)):
    page = web.new_page(viewport, path=None)
    page.goto(web.base_url + "#/")
    page.wait_for_load_state("domcontentloaded")
    page.evaluate(
        """async ([id, host]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(id, {host});
        }""",
        [game["id"], game["host_token"]],
    )
    page.goto(web.base_url + f"#/game/{game['id']}")
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    return page


def _visible_enabled(page, name):
    locator = page.get_by_role("button", name=name)
    try:
        if locator.count() and locator.first.is_visible() and locator.first.is_enabled():
            return locator.first
    except Exception:
        return None
    return None


def play_to_end(page, deadline=14.0):
    start = time.monotonic()
    while time.monotonic() - start < deadline:
        try:
            if page.get_by_role("heading", name="Game over").count() and page.get_by_role("heading", name="Game over").first.is_visible():
                return True
        except Exception:
            pass
        if page.locator("dialog").count() and page.get_by_role("heading", name="You were knocked out").count():
            button = _visible_enabled(page, "Keep watching") or _visible_enabled(page, "Fast-forward")
            if button:
                button.click()
                page.wait_for_timeout(100)
                continue
        button = _visible_enabled(page, "Place them all here")
        if button:
            button.click()
            page.wait_for_timeout(100)
            continue
        button = _visible_enabled(page, "Place armies")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Reply: thanks") or _visible_enabled(page, "Refuse offer") or _visible_enabled(page, "Accept offer")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Attack")
        if button:
            button.click()
            page.wait_for_timeout(200)
            continue
        button = _visible_enabled(page, "Move armies")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "No more attacks")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "End turn")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        button = _visible_enabled(page, "Write a reply")
        if button:
            button.click()
            page.wait_for_timeout(150)
            continue
        try:
            pickable = page.locator(".pb-land.pb-pickable")
            if pickable.count() and pickable.first.is_visible():
                pickable.first.click(timeout=1000)
                page.wait_for_timeout(120)
                continue
        except Exception:
            pass
        page.wait_for_timeout(150)
    return False


@pytest.mark.parametrize("viewport", [(1280, 800), (820, 1180), (390, 844)])
def test_whole_game_person_against_bot_by_clicking_only(gweb, viewport):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, viewport=viewport)
    assert play_to_end(page, deadline=14.0), "game did not finish"
    page.get_by_role("link", name="Watch again").wait_for(timeout=5000)
    assert page.get_by_role("link", name="Watch again").first.get_attribute("href") == f"#/replay/{game['id']}"
    page.get_by_role("link", name="Scores").wait_for(timeout=5000)
    page.get_by_role("link", name="Play again").wait_for(timeout=5000)
    assert_clean(gweb)


def test_seat_screen_shows_header_players_and_map(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.get_by_role("heading", name="Pactbreaker").wait_for(timeout=5000)
    page.locator(".g-strip").wait_for(timeout=5000)
    text = page.locator(".g-strip").inner_text()
    assert "Person 1" in text and "Bot 2" in text
    assert "Round" in page.locator(".g-status").inner_text()
    page.locator(".g-turn").wait_for(timeout=5000)
    assert_clean(gweb)


def test_host_watches_without_turn_panel_and_can_pause(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_host(gweb, game)
    page.get_by_role("button", name="Pause").wait_for(timeout=10000)
    page.get_by_role("button", name="Stop").wait_for(timeout=5000)
    page.get_by_role("button", name="Replace a player").wait_for(timeout=5000)
    assert page.get_by_role("button", name="Place armies").count() == 0
    assert page.get_by_role("button", name="Attack").count() == 0
    page.get_by_role("button", name="Pause").click()
    page.get_by_role("button", name="Pausing...").or_(page.get_by_role("button", name="Paused, go on")).first.wait_for(timeout=12000)
    assert_clean(gweb)


def test_screenshots_at_three_sizes(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.wait_for_timeout(400)
    made = []
    for index, viewport in enumerate([(1280, 800), (820, 1180), (390, 844)]):
        current = page if index == 0 else open_game(gweb, game, viewport=viewport)
        current.wait_for_timeout(300)
        made.append(gweb.screenshot_page(current, f"game-{viewport[0]}x{viewport[1]}"))
    assert all(path.exists() and path.stat().st_size > 0 for path in made)
    assert_clean(gweb)


def test_first_game_offers_guide(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game, guide_seen=False, pace="normal")
    page.get_by_text("Welcome").wait_for(timeout=10000)
    for _ in range(5):
        page.get_by_role("button", name="Next").wait_for(timeout=5000)
        page.get_by_role("button", name="Next").click()
    page.get_by_role("button", name="Play").wait_for(timeout=5000)
    page.get_by_role("button", name="Play").click()
    page.wait_for_timeout(300)
    assert page.evaluate("JSON.parse(localStorage.getItem('pactbreaker.guide.seen'))") is True
    assert_clean(gweb)


def test_game_works_without_chat(gweb_nochat):
    game = gweb_nochat.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb_nochat, game)
    page.locator(".g-turn").wait_for(timeout=5000)
    assert "Talk is not available" in page.locator(".g-chat").inner_text()
    assert play_to_end(page, deadline=14.0)
    assert_clean(gweb_nochat)


def test_odd_addresses_do_not_crash(gweb):
    page = gweb.goto("#/game/")
    page.get_by_role("heading", name="No game given").wait_for(timeout=5000)
    page = gweb.new_page(path=None)
    page.goto(gweb.base_url + "#/game/unknown123")
    page.get_by_role("heading", name="Could not open the game").wait_for(timeout=10000)
    assert_clean(gweb)


def test_six_players_load(gweb):
    settings = quick_settings(round_limit=1)
    settings.update({"players": 6, "territories": 24, "regions": 5})
    game = gweb.new_game(["person", "bot", "bot", "bot", "bot", "bot"], settings=settings)
    page = open_game(gweb, game)
    page.locator(".g-strip .g-player").first.wait_for(timeout=5000)
    assert page.locator(".g-strip .g-player").count() == 6
    assert_clean(gweb)


def test_reload_in_the_middle(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-turn").wait_for(timeout=5000)
    page.reload()
    page.wait_for_load_state("domcontentloaded")
    page.locator(".g-map svg").wait_for(timeout=10000)
    page.locator(".g-turn").wait_for(timeout=5000)
    assert_clean(gweb)


def test_cheat_keys_open_a_dialog(gweb):
    game = gweb.new_game(["person", "bot"], settings=quick_settings())
    page = open_game(gweb, game)
    page.locator(".g-map svg").wait_for(timeout=5000)
    page.keyboard.press("i")
    page.keyboard.press("l")
    page.keyboard.press("m")
    page.get_by_role("heading", name="Open all thoughts?").wait_for(timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert_clean(gweb)
