"""Tests for the Pactbreaker save store.

Every round-trip goes through the real `pactbreaker.engine.Game`, driven by the
real bots, so the store never has to invent a fake game. A game is built with
`_game()`, driven by a greedy bot, saved and loaded, and compared event by
event and state by state.
"""

import hashlib
import json
import secrets
import subprocess
import sys
import sqlite3
import threading
import time
import unittest
from pathlib import Path

import pytest

from pactbreaker import settings as S
from pactbreaker import worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.store import SaveError, Store


def _game(players=4):
    return Game.new(
        S.make("standard", players=players),
        worldmap.small_map(),
        SecretDice(secrets.token_bytes(32)),
        list("ABCD"),
    )


def _act(game, seed=0):
    """Run one act of the game; returns the events added."""
    before = len(game.events)
    seat = game.awaiting()[0]["seat"]
    game.act(seat, BOTS["greedy"](seed=seed).act(game, seat))
    return game.events[before:]


def _play(store, gid, game, n, seed=0):
    for _ in range(n):
        new_events = _act(game, seed)
        store.append(gid, game, new_events)


def _finish(game, seed=0, max_steps=2000):
    steps = 0
    while game.awaiting() and steps < max_steps:
        _act(game, seed)
        steps += 1


def _corrupt(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# create + load + append
# ---------------------------------------------------------------------------

def test_create_and_load_round_trip(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    loaded, meta = store.load(gid)
    assert isinstance(loaded, Game)
    assert meta["counted"] is True
    assert loaded.events == game.events
    assert loaded.state.round == game.state.round
    assert loaded.dice.fingerprint() == game.dice.fingerprint()


def test_append_and_load_new_events(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    _play(store, gid, game, 2)
    loaded, _ = store.load(gid)
    assert loaded.events == game.events


def test_append_mismatch_writes_nothing(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    n_before = len(game.events)
    with pytest.raises(ValueError):
        store.append(gid, game, [{"bogus": True}])
    loaded, _ = store.load(gid)
    assert len(loaded.events) == n_before


def test_append_refresh_is_allowed(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    store.append(gid, game, [])
    loaded, _ = store.load(gid)
    assert loaded.events == game.events


def test_loading_unknown_id_raises_save_error(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(SaveError):
        store.load("nope")


def test_create_with_no_events(tmp_path):
    game = _game()
    game.events = []
    store = Store(tmp_path / "s.db")
    gid = store.create(game, game.dice, {})
    loaded, _ = store.load(gid)
    assert loaded.events == []


def test_meta_must_be_json_not_python(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    with pytest.raises(TypeError):
        store.create(game, game.dice, {"fun": object()})
    with pytest.raises(ValueError):
        store.create(game, game.dice, {"fun": float("nan")})
    circ = {}
    circ["self"] = circ
    with pytest.raises((TypeError, ValueError)):
        store.create(game, game.dice, {"circular": circ})


def test_create_rejects_non_dict_events(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    game.events = ["not-a-dict"]
    with pytest.raises(TypeError):
        store.create(game, game.dice, {})


def test_delete_is_gone_everywhere(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    store.delete(gid)
    with pytest.raises(SaveError):
        store.load(gid)
    with pytest.raises(SaveError):
        store.delete(gid)
    assert store.list() == []


# ---------------------------------------------------------------------------
# list and thoughts
# ---------------------------------------------------------------------------

def test_list_shape(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    listed = store.list()
    assert len(listed) == 1
    assert listed[0]["id"] == gid
    assert listed[0]["meta"] == {"counted": True}
    assert listed[0]["events"] == len(game.events)
    assert listed[0]["thoughts"] == 0


def test_thoughts_round_trip(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    thoughts = [
        {"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": "felt lucky"},
        {"no": 1, "seat": 0, "turn_no": 1, "kind": "thinking", "text": "plan b"},
    ]
    store.add_thoughts(gid, thoughts)
    assert store.thoughts(gid) == thoughts


def test_two_thoughts_at_one_event_are_kept_in_order(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    thoughts = [
        {"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": "first"},
        {"no": 1, "seat": 1, "turn_no": 1, "kind": "thinking", "text": "second"},
    ]
    store.add_thoughts(gid, thoughts)
    assert [t["text"] for t in store.thoughts(gid)] == ["first", "second"]


def test_thoughts_after_append(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    new_events = _act(game)
    store.append(gid, game, new_events)
    store.add_thoughts(gid, [{"no": len(game.events), "seat": 0, "turn_no": 2, "kind": "diary", "text": "after"}])
    assert store.thoughts(gid)[0]["no"] == len(game.events)


def test_thoughts_are_validated(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    with pytest.raises(TypeError):
        store.add_thoughts(gid, ["not-a-dict"])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": 1, "seat": 0, "turn_no": 1, "kind": "", "text": "x"}])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": 1, "seat": 0, "turn_no": 1, "kind": "diary"}])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": 3}])
    with pytest.raises(ValueError):
        store.add_thoughts(gid, [{"no": 999, "seat": 0, "turn_no": 1, "kind": "diary", "text": "x"}])
    with pytest.raises(SaveError):
        store.add_thoughts("nope", [{"no": 0, "seat": 0, "turn_no": 0, "kind": "diary", "text": "x"}])


# ---------------------------------------------------------------------------
# export / import
# ---------------------------------------------------------------------------

def test_export_import_round_trip(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    _play(store, gid, game, 2)
    store.add_thoughts(gid, [{"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": "one"}])
    new_id = store.import_(store.export(gid))
    loaded, meta = store.load(new_id)
    assert meta["counted"] is False
    assert loaded.events == game.events
    assert store.thoughts(new_id) == [{"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": "one"}]
    assert loaded.dice.fingerprint() == game.dice.fingerprint()


def test_import_resets_counted_flag(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {"counted": True})
    new_id = store.import_(store.export(gid))
    assert store.load(new_id)[1]["counted"] is False
    assert store.load(gid)[1]["counted"] is True


def test_import_refuses_damaged_doc(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    doc = json.loads(store.export(gid))
    doc["events"][0]["data"]["tampered"] = True
    doc["events"][0]["hash"] = "00"
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


def test_import_refuses_unknown_format(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(SaveError):
        store.import_(json.dumps({"format": "lore", "version": 2}).encode())


def test_import_never_writes_on_refusal(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    n_before = len(store.list())
    doc = json.loads(store.export(gid))
    doc["events"][0]["hash"] = "deadbeef"
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    assert len(store.list()) == n_before


def test_export_import_never_loses_events_across_many_appends(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    _play(store, gid, game, 3)
    new_id = store.import_(store.export(gid))
    loaded, meta = store.load(new_id)
    assert loaded.events == game.events


# ---------------------------------------------------------------------------
# import: never runs the foreign save
# ---------------------------------------------------------------------------

def test_foreign_save_is_refused_at_import(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    doc = json.loads(store.export(gid))
    marker = tmp_path / "MARK"
    doc["snapshots"][-1]["dice"] = {"class": "subprocess:Popen", "args": ["touch", str(marker)]}
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())
    assert not marker.exists()


def test_foreign_save_is_refused_at_load(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    marker = tmp_path / "MARK"
    _corrupt(tmp_path / "s.db",
             "UPDATE snapshots SET dice = ? WHERE game_id = ?",
             (json.dumps({"class": "subprocess:Popen", "args": ["touch", str(marker)]}), gid))
    with pytest.raises(SaveError):
        store.load(gid)
    assert not marker.exists()


def test_export_never_names_a_class(tmp_path):
    """The export must name no class or module — only a kind word."""
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    doc = json.loads(store.export(gid))
    assert "game_class" not in doc
    assert "class" not in doc
    for snapshot in doc["snapshots"]:
        assert set(snapshot["dice"]) <= {"kind", "key", "position", "rolls", "picks"}


# ---------------------------------------------------------------------------
# meta: set_meta
# ---------------------------------------------------------------------------

def test_set_meta_merges_and_returns_new_meta(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {"counted": True, "seed": 1})
    meta = store.set_meta(gid, counted=False, cheat=True)
    assert meta == {"counted": False, "seed": 1, "cheat": True}
    _, meta2 = store.load(gid)
    assert meta2 == meta


def test_set_meta_unknown_game_raises(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(SaveError):
        store.set_meta("nope", counted=False)


def test_set_meta_rejects_non_json_values(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    with pytest.raises((TypeError, ValueError)):
        store.set_meta(gid, thing=object())
    with pytest.raises((TypeError, ValueError)):
        store.set_meta(gid, thing=float("nan"))


def test_set_meta_overwrites_unchanged_keys_keep(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {"a": 1})
    meta = store.set_meta(gid, b=2, c=3)
    assert meta == {"a": 1, "b": 2, "c": 3}


# ---------------------------------------------------------------------------
# fork
# ---------------------------------------------------------------------------

def test_fork_creates_new_game_with_fresh_dice(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    _play(store, gid, game, 1)
    forked_id = store.fork(gid, len(game.events))
    forked, meta = store.load(forked_id)
    assert meta["counted"] is False
    assert forked.dice.fingerprint() != game.dice.fingerprint()
    assert forked.events[0]["type"] == "dice_changed"
    assert forked.events[0]["data"]["fingerprint"] == forked.dice.fingerprint()


def test_forked_game_plays_to_the_end_and_finishes_with_the_real_key(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    mid = None
    for i in range(2):
        new_events = _act(game)
        store.append(gid, game, new_events)
        if i == 1:
            mid = len(game.events)
    forked_id = store.fork(gid, mid)
    forked, _ = store.load(forked_id)
    _finish(forked)
    last = forked.events[-1]
    assert last["type"] == "dice_revealed"
    assert last["data"]["fingerprint"] == hashlib.sha256(
        bytes.fromhex(last["data"]["key"])
    ).hexdigest()


def test_fork_leaves_source_untouched(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {"counted": True})
    _play(store, gid, game, 1)
    n_before = len(game.events)
    store.fork(gid, n_before)
    loaded, meta = store.load(gid)
    assert len(loaded.events) == n_before
    assert meta["counted"] is True


def test_fork_copies_thoughts_up_to_event_no(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    store.add_thoughts(gid, [
        {"no": 1, "seat": 0, "turn_no": 1, "kind": "diary", "text": "kept"},
        {"no": 1, "seat": 1, "turn_no": 1, "kind": "diary", "text": "also kept"},
    ])
    first_snapshot = len(game.events)
    new_events = _act(game)
    store.append(gid, game, new_events)
    store.add_thoughts(gid, [
        {"no": len(game.events), "seat": 0, "turn_no": 2, "kind": "thinking", "text": "dropped"},
    ])
    forked_id = store.fork(gid, first_snapshot)
    texts = sorted(t["text"] for t in store.thoughts(forked_id))
    assert texts == ["also kept", "kept"]


def test_fork_unknown_game_raises(tmp_path):
    store = Store(tmp_path / "s.db")
    with pytest.raises(SaveError):
        store.fork("nope", 0)


def test_fork_at_bad_event_no_raises(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    with pytest.raises(SaveError):
        store.fork(gid, 999)
    with pytest.raises(ValueError):
        store.fork(gid, -1)


def test_forked_chain_starts_with_dice_changed(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    _play(store, gid, game, 1)
    forked_id = store.fork(gid, len(game.events))
    loaded, _ = store.load(forked_id)
    assert len(loaded.events) == 1
    assert loaded.events[0]["type"] == "dice_changed"


# ---------------------------------------------------------------------------
# threads
# ---------------------------------------------------------------------------

def test_share_one_store_between_threads(tmp_path):
    store = Store(tmp_path / "t.db")
    errors = []

    def worker(i):
        try:
            game = _game()
            gid = store.create(game, game.dice, {"counted": True, "test": i})
            for _ in range(2):
                new_events = _act(game, seed=i)
                store.append(gid, game, new_events)
            loaded, meta = store.load(gid)
            assert meta["counted"] is True
            assert len(loaded.events) >= 3
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    stop = threading.Event()

    def list_worker():
        try:
            while not stop.is_set():
                store.list()
        except Exception as exc:
            errors.append(exc)

    list_thread = threading.Thread(target=list_worker)
    list_thread.start()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    stop.set()
    list_thread.join(timeout=10)
    assert not errors


# ---------------------------------------------------------------------------
# killed writer
# ---------------------------------------------------------------------------

CHILD_SOURCE = """
import sys
sys.path.insert(0, sys.argv[1])
from pactbreaker import settings as S, worldmap
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.bots import BOTS
from pactbreaker.store import Store
store = Store(sys.argv[2])
game = Game.new(S.make('standard', players=4), worldmap.small_map(), SecretDice(bytes(32)), list('ABCD'))
gid = store.create(game, game.dice, {'counted': True})
print('id %s' % gid, flush=True)
bots = {i: BOTS['greedy'](seed=i) for i in range(4)}
n = 0
while game.awaiting() and n < 40:
    seat = game.awaiting()[0]['seat']
    before = len(game.events)
    game.act(seat, bots[seat].act(game, seat))
    store.append(gid, game, game.events[before:])
    n += 1
    print('done %s %s' % (n, len(game.events)), flush=True)
"""


def test_store_survives_killed_writer(tmp_path):
    import random
    db_path = tmp_path / "kill.db"
    child = tmp_path / "child.py"
    child.write_text(CHILD_SOURCE)
    src = str(Path(__file__).resolve().parent.parent / "src")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(child), src, str(db_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    lines = []
    gid = None
    deadline = time.time() + 30
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        line = line.strip()
        lines.append(line)
        if line.startswith("id "):
            gid = line[3:].strip()
            break
    assert gid is not None
    time.sleep(random.uniform(0.0, 0.4))
    proc.kill()
    proc.wait(timeout=10)
    lines += proc.stdout.read().splitlines()
    done = [int(l.split()[2]) for l in lines if l.startswith("done ")]
    store = Store(db_path)
    loaded, meta = store.load(gid)
    assert len(loaded.events) >= 1
    assert done == [] or len(loaded.events) >= done[-1]


# ---------------------------------------------------------------------------
# hardening
# ---------------------------------------------------------------------------

def test_load_rejects_nan_in_state(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db",
             "UPDATE snapshots SET state = '{\"x\": NaN}' WHERE game_id = ?", (gid,))
    with pytest.raises(SaveError):
        store.load(gid)


def test_load_rejects_huge_number_in_state(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db",
             "UPDATE snapshots SET state = ? WHERE game_id = ?",
             (json.dumps({"armies": 10 ** 60}), gid))
    with pytest.raises(SaveError):
        store.load(gid)


def test_load_rejects_deep_nesting(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db",
             "UPDATE snapshots SET state = ? WHERE game_id = ?",
             ("[" * 600 + "]" * 600, gid))
    with pytest.raises(SaveError):
        store.load(gid)


def test_import_rejects_oversized_doc(tmp_path):
    store = Store(tmp_path / "s.db")
    big = b'{"format": "' + b"x" * (17 * 1024 * 1024) + b'"}'
    with pytest.raises(SaveError):
        store.import_(big)


def test_import_rejects_unknown_top_level_key(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    doc = json.loads(store.export(gid))
    doc["game_class"] = "subprocess:Popen"
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


def test_load_refuses_naive_broken_chain(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db",
             "UPDATE events SET hash = 'deadbeef' WHERE game_id = ?", (gid,))
    with pytest.raises(SaveError):
        store.load(gid)


def test_load_refuses_broken_state_even_with_valid_chain(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db",
             "UPDATE snapshots SET state = '{\"totally\": \"wrong\"}' WHERE game_id = ?", (gid,))
    with pytest.raises(SaveError):
        store.load(gid)


def test_load_refuses_missing_snapshot(tmp_path):
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    _corrupt(tmp_path / "s.db", "DELETE FROM snapshots WHERE game_id = ?", (gid,))
    with pytest.raises(SaveError):
        store.load(gid)


def test_import_strips_foreign_keys_even_when_doc_is_fine(tmp_path):
    """A valid doc carrying extra junk must be refused, not imported."""
    store = Store(tmp_path / "s.db")
    gid = store.create(_game(), _game().dice, {})
    doc = json.loads(store.export(gid))
    doc["snapshots"][0]["evil"] = "nope"
    with pytest.raises(SaveError):
        store.import_(json.dumps(doc).encode())


def test_file_stays_small_after_many_appends(tmp_path):
    store = Store(tmp_path / "s.db")
    game = _game()
    gid = store.create(game, game.dice, {})
    _play(store, gid, game, 5)
    size = (tmp_path / "s.db").stat().st_size
    assert size < 3 * 1024 * 1024


if __name__ == "__main__":
    unittest.main()
