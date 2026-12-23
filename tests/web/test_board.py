"""Board-state tests: board.js against real bot games, in a headless page.

Numbers the events cannot tell, and how this file treats them:
- Per-territory reserved armies between pact_signed and collection: pact_signed
  gives promised stake/sweetener totals, not the source territories, and the
  events never say when a pact is collected. Only armies_left shows armies
  actually leaving. So apply/boardAt leave reserved as zeros; boardFromView
  reports the view's reserved (spectator views carry it). The comparison
  below therefore checks reserved only for boardFromView.
- Whether a pact is collected (as opposed to a gift or a break leaving the
  board) is not named by any event; armies_left is the only army change.
- end_attacks emits no event at all, so the phase is ATTACK in boardAt until
  the next event, while the engine is already in MOVE. Empty action groups
  are recorded but produce no snapshot to compare.
- turn_started carries no phase. Placement turns always report
  best_chance 0.0, a reinforce turn with a possible attack reports more;
  a reinforce turn with best_chance 0.0 in round 1 is told apart only by
  the previous phase.
- Player reserves (armies returned, won or gifted) are not a board field:
  they arrive invisibly with the next turn_started armies_due.
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from pactbreaker import bots as bots_mod
from pactbreaker import dice as dice_mod
from pactbreaker import engine, settings as settings_mod, views, worldgen, worldmap
from pactbreaker.bots import BOTS

WEB_DIR = Path(__file__).resolve().parents[2] / "src" / "pactbreaker" / "web"


class _StakeMixin:
    def _accepts_offer(self, terms, state, seat):
        need = bots_mod._amount(terms, "stakes", seat) + bots_mod._amount(terms, "sweeteners", seat)
        return need <= 3

    def _maybe_offer(self, state, seat):
        self._offer_no = getattr(self, "_offer_no", 0) + 1
        turn = getattr(state, "turn", None)
        if bots_mod._phase(state) != "reinforce":
            return None
        if not getattr(getattr(state, "settings", None), "pacts", True):
            return None
        if int(getattr(turn, "messages", 0) or 0) >= int(
            getattr(getattr(state, "settings", None), "messages_per_turn", 6) or 6
        ):
            return None
        if int(getattr(turn, "messages", 0) or 0) == 0 and self.rng.random() < 0.12:
            alive = [s for s in bots_mod._alive(state) if s != seat]
            if alive:
                to = "all" if self.rng.random() < 0.2 else self.rng.choice(alive)
                return {"type": "message", "to": to, "text": "Hello, neighbour."}
        owners = bots_mod._owners(state)
        armies = bots_mod._armies(state)
        enemies = {}
        for frm in bots_mod._owned(state, seat):
            for to in bots_mod._neighbours(state, frm):
                other = owners[to] if to < len(owners) else None
                if other is not None and other != seat and other in bots_mod._alive(state):
                    enemies[other] = enemies.get(other, 0) + 1
        candidates = sorted(enemies, key=lambda o: (-enemies[o], o))
        candidates = [o for o in candidates if o not in self._offered_seats]
        if not candidates:
            return None
        target = candidates[0]
        self._offered_seats.add(target)
        kind, extra = "ceasefire", {}
        if self._offer_no % 4 == 1:
            borders = [
                frm
                for frm in bots_mod._owned(state, seat)
                if any(owners[n] == target for n in bots_mod._neighbours(state, frm) if n < len(owners))
            ]
            if borders:
                kind, extra = "shared_border", {"max_armies": 99, "borders": [borders[0]]}
        elif self._offer_no % 4 == 3:
            thirds = [s for s in bots_mod._alive(state) if s not in (seat, target)]
            if thirds:
                kind, extra = "joint_target", {"target": thirds[0]}
        best = None
        for tid in bots_mod._owned(state, seat):
            cap = armies[tid] - bots_mod._reserved(state, tid) - 1
            if best is None or cap > best[1]:
                best = (tid, cap)
        if best is not None and best[1] >= 2:
            stakes = {str(seat): 1, str(target): 1}
            sweeteners = {str(seat): 1, str(target): 1}
            sources = [{"territory": best[0], "armies": 2}]
            secret = self.rng.random() < 0.4
        elif best is not None and best[1] >= 1:
            stakes = {str(seat): 1, str(target): 0}
            sweeteners = {str(seat): 0, str(target): 0}
            sources = [{"territory": best[0], "armies": 1}]
            secret = False
        else:
            stakes, sweeteners, sources, secret = {}, {}, [], False
        return {
            "type": "offer",
            "to": target,
            "terms": {"kind": kind, **extra, "rounds": 3, "secret": secret, "stakes": stakes, "sweeteners": sweeteners},
            "sources": sources,
        }


class StakeGreedy(_StakeMixin, BOTS["greedy"]):
    pass


class StakeTraitor(_StakeMixin, BOTS["traitor"]):
    pass


def _json(value):
    return json.loads(json.dumps(value))


def _build_game(index, players, changes, shape):
    settings = settings_mod.make("standard", players=players, **changes)
    if shape == "starter":
        world = worldmap.small_map()
    else:
        world = worldgen.generate(settings, worldgen.encode(settings, 12345 * 1_000_003 + index))
    dice = dice_mod.SecretDice(hashlib.sha256(f"board:{index}".encode()).digest())
    names = [f"Seat {seat}" for seat in range(players)]
    return engine.Game.new(settings, world, dice, names)


def _truth(game):
    state = game.state
    return {
        "owner": list(state.owner),
        "armies": list(state.armies),
        "reserved": [state.reserved(t) for t in range(len(state.owner))],
        "round": state.round,
        "phase": str(state.phase).lower(),
        "turn": state.turn.seat,
        "winner": state.winner,
        "alive": sorted(p.seat for p in state.players if p.alive),
        "pacts": [
            {
                "id": pact.id,
                "a": pact.a,
                "b": pact.b,
                "terms": _json(pact.terms),
                "signed_round": pact.signed_round,
                "last_round": pact.last_round,
                "status": pact.status,
                "broken_by": pact.broken_by,
            }
            for pact in state.pacts
        ],
    }


def _snapshot(game):
    state = game.state
    view = {
        "seat": None,
        "phase": state.phase,
        "round": state.round,
        "turn_no": state.turn_no,
        "winner": state.winner,
        "order": list(state.order),
        "players": [views._player_dict(player, state, None) for player in state.players],
        "territories": views._territory_dicts(state, None),
        "turn": views._turn_dict(state, None),
        "pacts": [views._pact_dict(pact, None) for pact in state.pacts],
        "events": [game.events[-1]] if game.events else [],
    }
    return {
        "view": view,
        "truth": _truth(game),
        "lastNo": game.events[-1]["no"] if game.events else 0,
    }


def _play(game, roster, seed_base):
    bots = {}
    for seat, name in enumerate(roster):
        if name == "stake_greedy":
            bots[seat] = StakeGreedy(seed=seed_base + seat * 17)
        elif name == "stake_traitor":
            bots[seat] = StakeTraitor(seed=seed_base + seat * 17)
        else:
            bots[seat] = BOTS[name](seed=seed_base + seat * 17)
    snapshots = [_snapshot(game)]
    empty_groups = 0
    actions = 0
    while actions < 20000:
        if str(game.state.phase).lower() == "over" or game.state.winner is not None:
            break
        waiting = game.awaiting()
        seat = waiting[0].get("seat") if waiting else game.state.turn.seat
        new_events = game.act(seat, bots[seat].act(game, seat))
        actions += 1
        if new_events:
            snapshots.append(_snapshot(game))
        else:
            empty_groups += 1
    assert str(game.state.phase).lower() == "over", "game did not finish"
    return snapshots, empty_groups, actions


_CONFIGS = [
    (2, {}, "starter", ["stake_greedy", "stake_traitor"]),
    (3, {"final_plague_round": 6}, "starter", ["stake_greedy", "stake_traitor", "pacifist"]),
    (4, {}, "starter", ["stake_greedy", "greedy", "opportunist", "defender"]),
    (4, {"final_plague_round": 10}, "continent", ["stake_greedy", "stake_traitor", "random", "defender"]),
    (5, {"win_mode": "domination", "domination_share": 0.5}, "islands", ["stake_greedy", "stake_traitor", "faker", "greedy", "pacifist"]),
    (6, {"win_mode": "round_limit", "round_limit": 5}, "ring", ["stake_greedy", "stake_traitor", "random", "greedy", "defender", "opportunist"]),
    (4, {"start_pool": 0}, "two_fronts", ["stake_greedy", "random", "greedy", "defender"]),
    (3, {"black_death": False, "final_plague_round": 8}, "starter", ["stake_greedy", "faker", "opportunist"]),
    (6, {"territories": 40, "final_plague_round": 9}, "continent", ["stake_greedy", "stake_traitor", "greedy", "random", "defender", "pacifist"]),
    (2, {"win_mode": "round_limit", "round_limit": 8}, "starter", ["stake_greedy", "random"]),
]

DRIVER_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>board test</title></head>
<body><script type="module">
import { boardFromView, apply, boardAt, describe, important } from "/js/board.js";
const params = new URLSearchParams(location.search);
const failures = [];
function check(label, actual, expected) {
  if (JSON.stringify(actual) !== JSON.stringify(expected)) failures.push(label + ": got " + JSON.stringify(actual) + ", want " + JSON.stringify(expected));
}
function deepEqual(a, b) {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => deepEqual(v, b[i]));
  if (a && b && typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a).sort(), kb = Object.keys(b).sort();
    return deepEqual(ka, kb) && ka.every((k) => deepEqual(a[k], b[k]));
  }
  return false;
}
function checkDeep(label, actual, expected) {
  if (!deepEqual(actual, expected)) failures.push(label + ": got " + JSON.stringify(actual) + ", want " + JSON.stringify(expected));
}
function pactList(board) {
  return [...board.pacts.values()].sort((x, y) => x.id - y.id).map((p) => ({
    id: p.id, a: p.a, b: p.b, terms: p.terms, signed_round: p.signed_round, last_round: p.last_round, status: p.status, broken_by: p.broken_by,
  }));
}
function compareBoard(label, board, truth, lastNo, source) {
  const prefix = label + " " + source;
  checkDeep(prefix + " owner", board.owner, truth.owner);
  checkDeep(prefix + " armies", board.armies, truth.armies);
  check(prefix + " round", board.round, truth.round);
  check(prefix + " phase", board.phase, truth.phase);
  check(prefix + " turn", board.turn, truth.turn);
  check(prefix + " winner", board.winner, truth.winner);
  check(prefix + " lastNo", board.lastNo, lastNo);
  checkDeep(prefix + " alive", board.seats.filter((s) => s.alive).map((s) => s.seat), truth.alive);
  for (const want of truth.pacts) {
    const got = board.pacts.get(want.id);
    if (!got) { failures.push(prefix + " pact " + want.id + " missing"); break; }
    for (const field of ["a", "b", "terms", "signed_round", "last_round", "status", "broken_by"]) {
      if (!deepEqual(got[field], want[field])) {
        failures.push(prefix + " pact " + want.id + " field " + field + ": got " + JSON.stringify(got[field]) + ", want " + JSON.stringify(want[field]));
        break;
      }
    }
    if (failures.some((f) => f.startsWith(prefix + " pact"))) break;
  }
  if (board.pacts.size !== truth.pacts.length) failures.push(prefix + " pact count: got " + board.pacts.size + ", want " + truth.pacts.length);
}
async function runCompare() {
  const wanted = params.get("games").split(",").map(Number);
  const every = Number(params.get("board_at_every") || 10);
  const data = await (await fetch("/data.json")).json();
  let groups = 0, viewReserved = 0, viewReservedBad = 0, applyReservedNonzero = 0;
  for (const index of wanted) {
    const game = data.games[index];
    let board = null;
    game.snapshots.forEach((snap, i) => {
      if (board === null) board = boardFromView(snap.view);
      else {
        for (const event of game.events) {
          if (event.no > snap.lastNo || event.no <= (i === 0 ? game.snapshots[0].lastNo : game.snapshots[i - 1].lastNo)) continue;
          board = apply(board, event);
        }
      }
      groups += 1;
      compareBoard("game " + index + " snapshot " + i, board, snap.truth, snap.lastNo, "apply");
      if (board.reserved.some((n) => n !== 0)) applyReservedNonzero += 1;
      const fromView = boardFromView(snap.view);
      compareBoard("game " + index + " snapshot " + i, fromView, snap.truth, snap.lastNo, "boardFromView");
      checkDeep("game " + index + " snapshot " + i + " boardFromView reserved", fromView.reserved, snap.truth.reserved);
      viewReserved += 1;
      if (!deepEqual(fromView.reserved, snap.truth.reserved)) viewReservedBad += 1;
      if (i % every === 0 || i === game.snapshots.length - 1) {
        const at = boardAt(game.world, game.events, snap.lastNo);
        compareBoard("game " + index + " snapshot " + i, at, snap.truth, snap.lastNo, "boardAt");
        checkDeep("game " + index + " snapshot " + i + " boardAt==boardFromView owner", at.owner, fromView.owner);
        checkDeep("game " + index + " snapshot " + i + " boardAt==boardFromView armies", at.armies, fromView.armies);
      }
    });
  }
  window.__result = { groups, viewReserved, viewReservedBad, applyReservedNonzero, failures: failures.slice(0, 30), failureCount: failures.length };
  window.__done = true;
}
function runUnit() {
  const world = { name: "Test", territories: [
    { id: 0, name: "Rebgan", region: 0, x: 0, y: 0, polygon: [] },
    { id: 1, name: "Kest", region: 0, x: 0, y: 0, polygon: [] },
    { id: 2, name: "Omar", region: 0, x: 0, y: 0, polygon: [] },
  ], regions: [{ id: 0, name: "Test region", bonus: 1 }], edges: [[0, 1], [1, 2]], sea_edges: [] };
  const themes = ["Red", "Blue", "Green", "Yellow"];
  const base = boardFromView({ world, players: [
      { seat: 0, name: "Seat 0", alive: true }, { seat: 1, name: "Seat 1", alive: true },
    ], territories: [
      { id: 0, owner: 1, armies: 3, reserved: 1 }, { id: 1, owner: 0, armies: 4, reserved: 0 },
      { id: 2, owner: null, armies: 0, reserved: 0 },
    ], phase: "attack", round: 2, turn: { seat: 0, phase: "attack", round: 2 }, winner: null,
    pacts: [{ id: 0, a: 0, b: 1, terms: { kind: "ceasefire", rounds: 3, secret: false, stakes: {}, sweeteners: {} },
      signed_round: 1, last_round: 4, status: "active", broken_by: null }],
    events: [{ no: 7, type: "turn_started", round: 2, seat: 0, data: {} }] });
  check("boardFromView seats", base.seats, [
    { seat: 0, name: "Seat 0", alive: true, mark: "A" }, { seat: 1, name: "Seat 1", alive: true, mark: "B" }]);
  check("boardFromView reserved", base.reserved, [1, 0, 0]);
  check("boardFromView lastNo", base.lastNo, 7);
  check("boardFromView phase", base.phase, "attack");
  check("boardFromView turn", base.turn, 0);
  check("boardFromView pact", base.pacts.get(0).last_round, 4);
  const ev = (type, data, extra) => ({ no: 8, round: 2, turn_no: 3, seat: 0, type, visible_to: null, data, ...extra });
  check("describe game_started", describe(ev("game_started", { names: ["a", "b", "c", "d"], owner: [], armies: [] }), base, themes), "The game begins with 4 players.");
  check("describe turn_started", describe(ev("turn_started", { armies_due: 3, best_chance: 0.5 }), base, themes), "Red starts a turn in round 2.");
  check("describe placed one", describe(ev("placed", { placements: [{ territory: 1, armies: 1 }] }), base, themes), "Red places 1 army on Kest.");
  check("describe placed two", describe(ev("placed", { placements: [{ territory: 1, armies: 2 }] }), base, themes), "Red places 2 armies on Kest.");
  check("describe placed many", describe(ev("placed", { placements: [{ territory: 0, armies: 1 }, { territory: 1, armies: 2 }] }), base, themes), "Red places 3 armies on 2 lands.");
  check("describe attack_started", describe(ev("attack_started", { from: 1, to: 0, attacker: 0, defender: 1, armies: 4, defenders: 3 }), base, themes), "Red attacks Rebgan from Kest against Blue.");
  check("describe roll", describe(ev("roll", { from: 1, to: 0, attack: [6], defend: [5], attack_loss: 0, defend_loss: 1, position: 0 }), base, themes), "");
  check("describe conquered", describe(ev("conquered", { from: 1, to: 0, armies: 1, previous_owner: 1 }), base, themes), "Red took Rebgan from Blue, moving 1 army in.");
  check("describe conquered two", describe(ev("conquered", { from: 1, to: 0, armies: 2, previous_owner: null }), base, themes), "Red took Rebgan from empty land, moving 2 armies in.");
  check("describe attack_ended captured", describe(ev("attack_ended", { from: 1, to: 0, lost: 2, killed: 3, captured: true }), base, themes), "Red took Rebgan from Blue (lost 2, beat 3).");
  check("describe attack_ended lost", describe(ev("attack_ended", { from: 1, to: 0, lost: 1, killed: 0, captured: false }), base, themes), "Red attacked Rebgan and did not take it (lost 1, beat 0).");
  check("describe moved one", describe(ev("moved", { from: 1, to: 2, armies: 1 }), base, themes), "Red moves 1 army from Kest to Omar.");
  check("describe moved two", describe(ev("moved", { from: 1, to: 2, armies: 2 }), base, themes), "Red moves 2 armies from Kest to Omar.");
  check("describe talked", describe(ev("talked", { from: 0, to: 1 }), base, themes), "Red talked privately with Blue.");
  check("describe message all", describe(ev("message", { id: 1, from: 0, to: "all", text: "Hello." }), base, themes), 'Red messaged everyone: "Hello.".');
  check("describe reply", describe(ev("reply", { id: 1, from: 1, to: 0, text: "Hi back." }), base, themes), 'Blue replied to Red: "Hi back.".');
  check("describe reply silence", describe(ev("reply", { id: 1, from: 1, to: 0, text: null }), base, themes), "Blue did not reply to Red.");
  check("describe offer", describe(ev("offer", { id: 2, from: 0, to: 1, terms: { kind: "shared_border" }, text: null }), base, themes), "Red offered a shared border pact to Blue.");
  check("describe answer accept", describe(ev("answer", { id: 2, from: 1, to: 0, answer: "accept", text: null }), base, themes), "Blue accepted Red's offer.");
  check("describe answer refuse", describe(ev("answer", { id: 2, from: 1, to: 0, answer: "refuse", text: null }), base, themes), "Blue refused Red's offer.");
  check("describe answer counter", describe(ev("answer", { id: 2, from: 1, to: 0, answer: "counter", text: null }), base, themes), "Blue made a counter-offer to Red.");
  check("describe pact_signed", describe(ev("pact_signed", { pact_id: 2, a: 0, b: 1, terms: { kind: "ceasefire", secret: true } }), base, themes), "Red and Blue signed a secret ceasefire pact.");
  check("describe pact_conflict", describe(ev("pact_conflict", { pact_ids: [0, 2] }), base, themes), "Red has a pact that conflicts with a new one.");
  check("describe armies_left one", describe(ev("armies_left", { seat: 0, territories: [[1, 1]] }), base, themes), "Red left 1 army off the board.");
  check("describe armies_left two", describe(ev("armies_left", { seat: 0, territories: [[1, 2]] }), base, themes), "Red left 2 armies off the board.");
  check("describe pact_broken", describe(ev("pact_broken", { pact_id: 0, by: 0, victim: 1, terms: { kind: "ceasefire" }, why: "attack" }), base, themes), "Red broke a ceasefire pact with Blue by attacking.");
  check("describe pact_ended", describe(ev("pact_ended", { pact_id: 0, reason: "time", kept: [0, 1] }), base, themes), "Red and Blue's ceasefire pact ended: time ran out.");
  check("describe black_death one", describe(ev("black_death", { seat: 1, loss: 1, territories: [[0, 1]], emptied: [] }), base, themes), "Blue loses 1 army to the Black Death.");
  check("describe final_plague", describe(ev("final_plague", { round: 9, losses: { 0: 2, 1: 1 }, territories: [[0, 1], [1, 2]], emptied: [] }), base, themes), "The Final Plague takes 3 armies in round 9.");
  check("describe eliminated", describe(ev("eliminated", { seat: 1, by: 0, rank: 2 }), base, themes), "Blue is eliminated by Red.");
  check("describe fallback", describe(ev("fallback", { seat: 0, reason: "quiet" }), base, themes), "Red falls back.");
  check("describe turn_ended", describe(ev("turn_ended", { idle: false, idle_streak: 0, next_loss: 2 }), base, themes), "");
  check("describe round_ended", describe(ev("round_ended", { round: 2 }), base, themes), "Round 2 ends.");
  check("describe game_over", describe(ev("game_over", { winner: 0, ranking: [0, 1], reason: "last_standing" }), base, themes), "Red wins the game.");
  check("describe dice_revealed", describe(ev("dice_revealed", { key: "x", fingerprint: "y" }), base, themes), "");
  check("describe dice_changed", describe(ev("dice_changed", { fingerprint: "z" }), base, themes), "The dice change in this copy.");
  check("describe unknown", describe(ev("mystery", {}), base, themes), "");
  check("describe null board", describe(ev("moved", { from: 1, to: 2, armies: 1 }), null, themes), "Red moves 1 army from Territory 1 to Territory 2.");
  for (const type of ["conquered", "pact_signed", "pact_broken", "eliminated", "black_death", "final_plague", "game_over", "message", "reply", "offer", "answer", "talked"]) {
    check("important true " + type, important({ type }), true);
  }
  for (const type of ["game_started", "turn_started", "placed", "attack_started", "roll", "attack_ended", "moved", "pact_ended", "pact_conflict", "armies_left", "fallback", "turn_ended", "round_ended", "dice_revealed", "dice_changed", "mystery"]) {
    check("important false " + type, important({ type }), false);
  }
  check("important null", important(null), false);
  check("important no type", important({}), false);
  const started = boardAt(world, [{ no: 1, round: 1, turn_no: 0, seat: 0, type: "game_started", data: { order: [0, 1], owner: [1, 0, null], armies: [2, 2, 0], names: ["Seat 0", "Seat 1"], fingerprint: null } }], 1);
  check("boardAt started owner", started.owner, [1, 0, null]);
  check("boardAt started phase", started.phase, "placement");
  const placed = apply(started, { no: 2, round: 1, turn_no: 0, seat: 0, type: "placed", data: { placements: [{ territory: 1, armies: 2 }] } });
  check("apply placed armies", placed.armies, [2, 4, 0]);
  check("apply immutability", started.armies, [2, 2, 0]);
  check("apply new object", placed !== started, true);
  const rolled = apply(placed, { no: 3, round: 1, turn_no: 0, seat: 0, type: "roll", data: { from: 1, to: 0, attack: [6], defend: [5], attack_loss: 0, defend_loss: 1 } });
  check("apply roll", rolled.armies, [1, 4, 0]);
  const conquered = apply(rolled, { no: 4, round: 1, turn_no: 0, seat: 0, type: "conquered", data: { from: 1, to: 0, armies: 1, previous_owner: 1 } });
  check("apply conquered owner", conquered.owner, [0, 0, null]);
  check("apply conquered armies", conquered.armies, [1, 3, 0]);
  const unknown = apply(conquered, { no: 99, type: "mystery", data: {} });
  check("apply unknown lastNo", unknown.lastNo, 99);
  check("apply unknown armies", unknown.armies, [1, 3, 0]);
  const signed = apply(conquered, { no: 5, round: 2, turn_no: 1, seat: 1, type: "pact_signed", data: { pact_id: 0, a: 0, b: 1, terms: { kind: "ceasefire", rounds: 3, secret: false, stakes: {}, sweeteners: {} } } });
  check("pact_signed last_round", signed.pacts.get(0).last_round, 5);
  const broken = apply(signed, { no: 6, round: 2, turn_no: 1, seat: 1, type: "pact_broken", data: { pact_id: 0, by: 1, victim: 0, terms: { kind: "ceasefire" }, why: "attack" } });
  const endedAfterBreak = apply(broken, { no: 7, round: 2, turn_no: 1, seat: 1, type: "pact_ended", data: { pact_id: 0, reason: "time", kept: [] } });
  check("pact_ended keeps broken", endedAfterBreak.pacts.get(0).status, "broken");
  const deadBoard = apply(signed, { no: 6, round: 2, turn_no: 1, seat: 0, type: "eliminated", data: { seat: 1, by: 0, rank: 2 } });
  const voided = apply(deadBoard, { no: 7, round: 2, turn_no: 1, seat: 0, type: "pact_ended", data: { pact_id: 0, reason: "eliminated", kept: [] } });
  check("pact_ended eliminated party is void", voided.pacts.get(0).status, "void");
  const settled = apply(signed, { no: 7, round: 2, turn_no: 1, seat: 0, type: "pact_ended", data: { pact_id: 0, reason: "eliminated", kept: [0] } });
  check("pact_ended eliminated target is ended", settled.pacts.get(0).status, "ended");
  const death = apply(conquered, { no: 8, round: 2, turn_no: 1, seat: 0, type: "black_death", data: { seat: 0, loss: 1, territories: [[0, 1]], emptied: [0] } });
  check("black_death emptied", death.owner[0], null);
  const plague = apply(conquered, { no: 9, round: 2, turn_no: 1, seat: 0, type: "final_plague", data: { round: 2, losses: { 1: 2 }, territories: [[1, 2]], emptied: [] } });
  check("final_plague armies", plague.armies, [1, 1, 0]);
  const left = apply(conquered, { no: 10, round: 2, turn_no: 1, seat: 1, type: "armies_left", data: { seat: 1, territories: [[1, 2]] } });
  check("armies_left", left.armies, [1, 1, 0]);
  const reinforce = apply(started, { no: 2, round: 1, turn_no: 1, seat: 1, type: "turn_started", data: { armies_due: 3, best_chance: 0.5 } });
  check("turn_started reinforce", reinforce.phase, "reinforce");
  const placedInReinforce = apply(reinforce, { no: 3, round: 1, turn_no: 1, seat: 1, type: "placed", data: { placements: [{ territory: 1, armies: 3 }] } });
  check("placed in reinforce", placedInReinforce.phase, "attack");
  check("boardAt zero", boardAt(world, [], 0).lastNo, 0);
  check("boardAt odd inputs", boardAt(null, null, 1).seats, []);
  check("boardFromView null", boardFromView(null).seats, []);
  check("boardFromView empty", boardFromView({}).owner, []);
  check("apply null event", apply(started, null).lastNo, 1);
  check("apply no event", apply(started, {}).lastNo, 1);
  check("apply string no", apply(started, { no: "5", type: "turn_ended", data: {} }).lastNo, 1);
  check("boardAt negative", boardAt(world, [{ no: 1, type: "game_started", data: { names: ["a"], owner: [0], armies: [1] } }], -1).seats, []);
  const reset = apply(signed, { no: 20, round: 1, turn_no: 0, seat: 0, type: "game_started", data: { order: [0], owner: [0, null], armies: [1, 0], names: ["Solo"] } });
  check("game_started resets pacts", reset.pacts.size, 0);
  check("game_started resets seats", reset.seats.length, 1);
  const messy = boardFromView({ players: [{ seat: 1, name: "Bee" }], territories: [
      { id: 2, owner: null, armies: 0 }, { id: 0, owner: 1, armies: 2 } ], turn: 1, phase: "move", round: 3, events: [], lastNo: 42,
    pacts: [{ pact_id: 9, a: 0, b: 1, terms: {}, status: "active" }] });
  check("boardFromView unsorted owner", messy.owner, [1, null]);
  check("boardFromView int turn", messy.turn, 1);
  check("boardFromView lastNo fallback", messy.lastNo, 42);
  check("boardFromView pact_id key", messy.pacts.get(9).a, 0);
  check("boardFromView missing reserved", messy.reserved, [0, 0]);
  check("describe object themeNames", describe({ type: "moved", seat: 0, data: { from: 0, to: 1, armies: 1 } }, null, { 0: "Red" }), "Red moves 1 army from Territory 0 to Territory 1.");
  check("describe null", describe(null), "");
  check("describe no data", describe({ type: "moved" }), "Someone moves 0 armies from a land to a land.");
  window.__result = { failures: failures.slice(0, 30), failureCount: failures.length };
  window.__done = true;
}
if (params.get("mode") === "unit") runUnit(); else runCompare();
</script></body></html>"""


def _make_handler(data_path: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/data.json"):
                body = data_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/js/board.js"):
                body = (WEB_DIR / "js" / "board.js").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/"):
                body = DRIVER_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

    return Handler


@pytest.fixture(scope="module")
def game_data(tmp_path_factory):
    root = tmp_path_factory.mktemp("board-data")
    games = []
    for round_no in range(3):
        for config_index, (players, changes, shape, roster) in enumerate(_CONFIGS):
            index = round_no * len(_CONFIGS) + config_index
            game = _build_game(index, players, changes, shape)
            snapshots, empty_groups, actions = _play(game, roster, seed_base=round_no * 10000 + index * 100)
            games.append(
                {
                    "index": index,
                    "players": players,
                    "changes": changes,
                    "shape": shape,
                    "world": _json(game.state.world.to_dict()),
                    "events": _json(game.events),
                    "snapshots": snapshots,
                    "empty_groups": empty_groups,
                    "actions": actions,
                }
            )
    payload = {"games": games}
    path = root / "games.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return payload, path


@pytest.fixture(scope="module")
def server(game_data):
    _payload, path = game_data
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(path))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    thread.join(timeout=5)


def _run_driver(server, query):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(server + "/?" + query)
            page.wait_for_function("window.__done === true", timeout=14000)
            result = page.evaluate("window.__result")
            assert not errors, errors
            return result
        finally:
            browser.close()


def test_thirty_games_cover_required_kinds(game_data):
    payload, _path = game_data
    assert len(payload["games"]) == 30
    types = {event["type"] for game in payload["games"] for event in game["events"]}
    assert {
        "pact_signed", "armies_left", "pact_broken", "pact_ended", "black_death",
        "final_plague", "eliminated", "message", "reply", "offer", "answer", "moved",
    } <= types
    signed = [event for game in payload["games"] for event in game["events"] if event["type"] == "pact_signed"]
    assert signed
    assert any(sum((event["data"]["terms"].get("stakes") or {}).values()) > 0 for event in signed)
    assert any(event["data"]["terms"].get("secret") for event in signed)
    assert {event["data"]["terms"]["kind"] for event in signed} >= {"ceasefire", "shared_border", "joint_target"}
    assert any(game["empty_groups"] > 0 for game in payload["games"])
    assert all(game["snapshots"] for game in payload["games"])


def test_describe_important_and_edge_cases(server):
    result = _run_driver(server, "mode=unit")
    assert result["failureCount"] == 0, result["failures"]


@pytest.mark.parametrize("start", range(0, 30, 5))
def test_real_games_every_group(server, start):
    result = _run_driver(server, f"games={','.join(str(i) for i in range(start, start + 5))}&board_at_every=10")
    assert result["failureCount"] == 0, result["failures"]
    assert result["groups"] > 0
    assert result["viewReservedBad"] == 0


def test_board_at_every_group_for_small_games(server):
    result = _run_driver(server, "games=0,1&board_at_every=1")
    assert result["failureCount"] == 0, result["failures"]
    assert result["groups"] > 0
