"""Adversarial review of the attack list: save-integrity (finding F1) is now closed.

The original gap: ``store._verify`` hashed only the ``events`` chain. The snapshot
``state``, the ``dice`` record and the game ``meta`` were parsed and structurally
checked but never integrity-checked, so a hand-edited save that kept the event chain
intact was accepted by ``load`` and ``import_``. PLAN.md's attack list asks that an
"edited or corrupted save file" be "detected and refused with a clear message".

The fix (see docs/ATTACK-REVIEW.md): every snapshot and the game meta are hashed in the
same transaction they are written (``snapshots.hash``, ``games.meta_hash``); ``_verify``
re-checks each hash and raises ``snapshot_edited`` / ``meta_edited``; and, independent of
those hashes, the stored dice key must hash to the fingerprint the events promised
(``dice_edited``). These hashes stop an edit by hand, not someone who recomputes them.
Older saves written before the columns existed have no hash and are accepted, never
rejected; every new write stores one.

Everything here goes through the real ``Store`` and the real ``Game`` — no fakes, no mocks.
"""

import json
import secrets
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pactbreaker import settings as S
from pactbreaker import worldmap
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.store import SaveError, Store


def _game():
    return Game.new(
        S.make("standard", players=4),
        worldmap.small_map(),
        SecretDice(secrets.token_bytes(32)),
        list("ABCD"),
    )


def _played_game():
    """A game with a couple of real acts so the chain and snapshots are non-trivial."""
    g = _game()
    for _ in range(2):
        seat = g.awaiting()[0]["seat"]
        g.act(seat, BOTS["greedy"](seed=0).act(g, seat))
    return g


def _saved(tmp_path):
    """A store holding one game with real events, a snapshot and meta."""
    store = Store(tmp_path / "s.db")
    g = _played_game()
    gid = store.create(g, g.dice, {"name": "original"})
    return store, gid, tmp_path / "s.db"


def _corrupt(db, sql, params=()):
    con = sqlite3.connect(db)
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def _latest_snapshot(db, gid):
    con = sqlite3.connect(db)
    try:
        row = con.execute(
            "SELECT state, dice FROM snapshots WHERE game_id = ? ORDER BY event_no DESC LIMIT 1",
            (gid,),
        ).fetchone()
    finally:
        con.close()
    return json.loads(row[0]), json.loads(row[1])


def _drop_integrity_columns(db):
    """Simulate a pre-migration database: remove the hash columns entirely."""
    con = sqlite3.connect(db)
    try:
        con.execute("ALTER TABLE snapshots DROP COLUMN hash")
        con.execute("ALTER TABLE games DROP COLUMN meta_hash")
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# each kind of hand edit is refused
# ---------------------------------------------------------------------------

def test_hand_edited_armies_in_snapshot_is_refused(tmp_path):
    """A save whose snapshot armies were changed (chain intact) must be refused."""
    store, gid, db = _saved(tmp_path)
    state, dice = _latest_snapshot(db, gid)
    state["armies"][0] = 99  # a false army number, structurally a valid int
    _corrupt(db, "UPDATE snapshots SET state = ? WHERE game_id = ?", (json.dumps(state), gid))
    with pytest.raises(SaveError) as ei:
        store.load(gid)
    assert ei.value.code == "snapshot_edited"


def test_hand_edited_dice_key_in_snapshot_is_refused(tmp_path):
    """A save whose secret dice key was swapped for a known one must be refused."""
    store, gid, db = _saved(tmp_path)
    state, dice = _latest_snapshot(db, gid)
    assert dice["kind"] == "secret"
    dice["key"] = "00" * 32  # attacker-chosen key: every future roll becomes predictable
    _corrupt(db, "UPDATE snapshots SET dice = ? WHERE game_id = ?", (json.dumps(dice), gid))
    with pytest.raises(SaveError) as ei:
        store.load(gid)
    # the snapshot hash covers the dice text, so the edit is caught there ...
    assert ei.value.code == "snapshot_edited"


def test_hand_edited_meta_is_refused(tmp_path):
    """A save whose meta was edited must be refused; `counted` gates the Elo rating."""
    store, gid, db = _saved(tmp_path)
    # `counted` decides whether the result feeds the rating; meta is outside the event chain,
    # so it now carries its own hash.
    _corrupt(db, "UPDATE games SET meta = ? WHERE id = ?",
             (json.dumps({"name": "original", "counted": True}), gid))
    with pytest.raises(SaveError) as ei:
        store.load(gid)
    assert ei.value.code == "meta_edited"


def test_edited_dice_key_in_old_save_is_refused_by_fingerprint(tmp_path):
    """An older save (no snapshot hash) with an edited dice key is caught by the
    fingerprint the events promised — the hash-independent backstop."""
    store, gid, db = _saved(tmp_path)
    _drop_integrity_columns(db)  # older save: no hashes at all
    _state, dice = _latest_snapshot(db, gid)
    dice["key"] = "11" * 32
    _corrupt(db, "UPDATE snapshots SET dice = ? WHERE game_id = ?", (json.dumps(dice), gid))
    reopened = Store(db)  # migration re-adds the columns; existing rows have none
    with pytest.raises(SaveError) as ei:
        reopened.load(gid)
    assert ei.value.code == "dice_edited"


# ---------------------------------------------------------------------------
# an older database without the columns loads, plays on, and is then protected
# ---------------------------------------------------------------------------

def test_old_database_without_columns_loads_plays_and_is_then_protected(tmp_path):
    db = tmp_path / "old.db"
    store = Store(db)
    g = _played_game()
    gid = store.create(g, g.dice, {"name": "old"})
    _drop_integrity_columns(db)  # pretend this save predates the integrity columns

    reopened = Store(db)  # _ensure_schema ALTERs the columns back in; rows have no hash
    loaded, meta = reopened.load(gid)  # accepted: an older save is never rejected
    assert meta["name"] == "old"
    assert loaded is not None

    # play on: the fresh snapshot is written with a hash
    before = len(loaded.events)
    seat = loaded.awaiting()[0]["seat"]
    loaded.act(seat, BOTS["greedy"](seed=1).act(loaded, seat))
    reopened.append(gid, loaded, loaded.events[before:])

    # now the save is protected: editing the new snapshot is refused
    state, _dice = _latest_snapshot(db, gid)
    state["armies"][0] = 99
    _corrupt(db, "UPDATE snapshots SET state = ? WHERE game_id = ?", (json.dumps(state), gid))
    with pytest.raises(SaveError) as ei:
        reopened.load(gid)
    assert ei.value.code == "snapshot_edited"


# ---------------------------------------------------------------------------
# a kill mid-write leaves a loadable save (the hashes share the data's transaction)
# ---------------------------------------------------------------------------

_CHILD = """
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
    print('done %s' % n, flush=True)
"""


@pytest.mark.skipif(sys.platform == "win32",
                    reason="killing a writer mid-transaction is timing-sensitive and flaky on Windows")
def test_kill_mid_write_leaves_a_loadable_save(tmp_path):
    db_path = tmp_path / "kill.db"
    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    src = str(Path(__file__).resolve().parent.parent / "src")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(child), src, str(db_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    gid = None
    deadline = time.time() + 30
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        if line.strip().startswith("id "):
            gid = line.strip()[3:].strip()
            break
    assert gid is not None
    time.sleep(0.05)  # let a write be in flight, then kill it
    proc.kill()
    proc.wait(timeout=10)

    store = Store(db_path)  # a torn transaction rolled back; the save is whole
    loaded, meta = store.load(gid)
    assert len(loaded.events) >= 1


def test_edits_in_an_exported_file_are_refused_on_import(tmp_path):
    store = Store(tmp_path / "a.db")
    game = _played_game()
    gid = store.create(game, game.dice, {"name": "original"})
    raw = store.export(gid)
    assert store.load(store.import_(raw)) is not None  # untouched: fine

    doc = json.loads(raw)
    doc["meta"]["name"] = "edited"
    with pytest.raises(SaveError) as err:
        store.import_(json.dumps(doc).encode())
    assert err.value.code == "meta_edited"

    doc = json.loads(raw)
    doc["snapshots"][-1]["state"]["armies"][0] += 50
    with pytest.raises(SaveError) as err:
        store.import_(json.dumps(doc).encode())
    assert err.value.code == "snapshot_edited"

    doc = json.loads(raw)  # a file from before the hashes existed
    del doc["meta_hash"]
    for snapshot in doc["snapshots"]:
        del snapshot["hash"]
    assert store.load(store.import_(json.dumps(doc).encode())) is not None
