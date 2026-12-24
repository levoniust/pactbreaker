"""Attack review, round 18, part A (worlds, maps and settings).

Second reader, back end only. Subjects: worldgen.py, maps.py, worldmap.py,
settings.py (and estimate.py where settings feed it) and the addresses of
server.py that use them (settings, world preview, maps, games with a drawn
map or a world code). Every test @pytest.mark.timeout(30) and kept under
3 seconds; servers bind port 0 only; no live stream is read. A suspicion
became a finding only when a strict xfail test below proves it through the
real code.
"""

from __future__ import annotations

import copy
import hashlib
import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from pactbreaker import settings as settings_mod
from pactbreaker import worldgen
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.estimate import decisions, duration
from pactbreaker.maps import MapBook, border_neighbours, check_map, world_from_map
from pactbreaker.model import Settings
from pactbreaker.server import GameServer
from pactbreaker.simulate import play
from pactbreaker.worldmap import region_bonus, small_map, validate


# -- helpers -------------------------------------------------------------------

def grid_map(cols=3, rows=2, cell=200.0):
    """Rectangles sharing full edges; land i is row-major."""
    lands = []
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cell, r * cell
            lands.append({
                "name": f"L{r}{c}", "region": r, "x": x0 + cell / 2, "y": y0 + cell / 2,
                "polygon": [[x0, y0], [x0 + cell, y0], [x0 + cell, y0 + cell], [x0, y0 + cell]],
            })
    return {"name": "Grid", "lands": lands,
            "regions": [{"name": f"R{r}"} for r in range(rows)], "sea": []}


def settings_dict(players, **over):
    base = {"players": players, "territories": 12 if players <= 3 else 24,
            "regions": 3 if players <= 3 else 5, "win_mode": "round_limit",
            "round_limit": 1, "final_plague_round": 0, "black_death": False,
            "messages_per_turn": 2, "public_messages_per_turn": 1}
    base.update(over)
    return base


@pytest.fixture()
def srv(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.stop_games()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class Client:
    def __init__(self, server):
        self.port = server.server_address[1]
        self.admin = server.admin_token

    def req(self, method, path, body=None, token=None, timeout=5):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload


def bots(n):
    kinds = ["greedy", "defender", "opportunist", "pacifist", "faker", "traitor"]
    return [{"kind": "bot", "name": f"P{i}", "bot": kinds[i % len(kinds)]} for i in range(n)]


# -- worldgen ------------------------------------------------------------------

@pytest.mark.timeout(30)
@pytest.mark.parametrize("shape", ["continent", "islands", "ring", "two_fronts"])
def test_generate_shape_sizes_are_fair_and_valid(shape):
    for n, regions, players in [(12, 3, 2), (24, 5, 4), (30, 6, 4)]:
        st = Settings(shape=shape, territories=n, regions=regions, players=players)
        world = worldgen.generate(st, worldgen.encode(st, 1000 + n))
        validate(world)
        assert worldgen.fairness(world, players)["ok"], worldgen.fairness(world, players)
        assert len(world.territories) == n and len(world.regions) == regions
        assert set(world.sea_edges) <= set(world.edges)
        # every land edge really shares a polygon segment
        shared = worldgen._shared_segments([list(t.polygon) for t in world.territories])
        assert set(world.edges) - set(world.sea_edges) <= shared


@pytest.mark.timeout(30)
def test_generate_deterministic_in_process_and_by_code():
    st = Settings(shape="islands", territories=30, regions=6, players=5)
    code = worldgen.encode(st, 424242)
    first = worldgen.generate(st, code)
    assert worldgen.generate(st, code) == first
    assert first.code == code
    # a fresh code reproduces from the world itself
    assert worldgen.generate(st, first.code) == first


@pytest.mark.timeout(30)
def test_generate_deterministic_in_a_new_process():
    snippet = (
        "import sys, json, hashlib; sys.path.insert(0, 'src')\n"
        "from pactbreaker.model import Settings\n"
        "from pactbreaker import worldgen\n"
        "s = Settings(shape='islands', territories=30, regions=6, players=5)\n"
        "w = worldgen.generate(s, worldgen.encode(s, 424242))\n"
        "print(hashlib.sha256(json.dumps(w.to_dict(), sort_keys=True).encode()).hexdigest())\n"
    )
    out = []
    for _ in range(2):
        proc = subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True,
                              timeout=25, cwd=str(__import__("pathlib").Path(__file__).parents[1]))
        assert proc.returncode == 0, proc.stderr
        out.append(proc.stdout.strip())
    assert out[0] and out[0] == out[1]


@pytest.mark.timeout(30)
def test_generated_names_are_clearly_different():
    for shape in ["continent", "ring"]:
        st = Settings(shape=shape, territories=60, regions=12, players=6)
        world = worldgen.generate(st, worldgen.encode(st, 77))
        names = [t.name for t in world.territories] + [r.name for r in world.regions]
        assert len(set(names)) == len(names)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                assert a[:2] != b[:2] and worldgen._edit_distance(a, b) > 2, (a, b)


@pytest.mark.timeout(30)
def test_regions_are_one_piece_in_generated_worlds():
    for shape in ["continent", "islands", "ring", "two_fronts"]:
        st = Settings(shape=shape, territories=24, regions=5, players=4)
        world = worldgen.generate(st, worldgen.encode(st, 314))
        info = worldgen.fairness(world, 4)
        assert info["region_connected"] and info["connected"] and info["min_degree"] >= 2, info


@pytest.mark.timeout(30)
@pytest.mark.parametrize("kw", [
    {"territories": 11}, {"territories": 61}, {"players": 1}, {"players": 7},
    {"regions": 0}, {"regions": 25}, {"shape": "planet"}, {"territories": 12.0},
])
def test_generate_rejects_bad_settings(kw):
    with pytest.raises(ValueError):
        worldgen.generate(Settings(**kw), worldgen.encode(Settings(), 1))


@pytest.mark.timeout(30)
def test_encode_decode_roundtrip_and_damaged_codes_refused():
    st = Settings(shape="ring", territories=48, regions=7, players=3, fog=True, pact_yield=2)
    back, seed = worldgen.decode(worldgen.encode(st, -5))
    assert back == st and seed == -5
    for garbage in ["", "PB1.", "PB1.!!!", "PB1.AAAA", "XX1.AAAA", None, 42, b"PB1.x"]:
        with pytest.raises(ValueError):
            worldgen.decode(garbage)
    good = worldgen.encode(Settings(), 42)
    for damaged in [good[:-3], good + "x", good[:4] + "!" + good[5:]]:
        with pytest.raises(ValueError):
            worldgen.decode(damaged)


@pytest.mark.timeout(30)
def test_fairness_never_raises_on_malformed_worlds():
    assert worldgen.fairness(None, 4)["ok"] is False
    assert worldgen.fairness(small_map(), 7)["ok"] is False
    # small_map is a hand-made engine baseline: its wobbled boxes do not
    # share polygon edges, so fairness reports that instead of crashing.
    info = worldgen.fairness(small_map(), 4)
    assert info["ok"] is False and info["reasons"]
    st = Settings(territories=12, regions=3, players=4)
    assert worldgen.fairness(worldgen.generate(st, worldgen.encode(st, 5)), 4)["ok"] is True


# -- worldmap ------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_small_map_is_valid_and_region_bonus_rounds_up():
    world = small_map()
    validate(world)
    assert len(world.territories) == 12 and len(world.regions) == 3
    assert [r.bonus for r in world.regions] == [2, 2, 2]
    assert [region_bonus(s) for s in (0, 1, 2, 3, 4, 5)] == [0, 1, 1, 2, 2, 3]
    for bad in (-1, 1.5, True, "3"):
        with pytest.raises(ValueError):
            region_bonus(bad)


@pytest.mark.timeout(30)
def test_worldmap_validate_catches_structural_damage():
    world = small_map()
    with pytest.raises(ValueError, match="bonus"):
        validate(type(world)(name=world.name, territories=world.territories,
                             regions=world.regions[:1] + (world.regions[1].__class__(1, "Mid", 99),) + world.regions[2:],
                             edges=world.edges))
    with pytest.raises(ValueError):
        validate(type(world)(name=world.name, territories=world.territories, regions=world.regions,
                             edges=tuple(reversed(world.edges))))
    with pytest.raises(ValueError):
        validate(type(world)(name=world.name, territories=world.territories, regions=world.regions,
                             edges=world.edges, sea_edges=((0, 11),)))


# -- drawn maps ----------------------------------------------------------------

@pytest.mark.timeout(30)
def test_grid_map_checks_out_and_builds():
    data = grid_map()
    assert check_map(data) == []
    world = world_from_map(data)
    assert world.edges == ((0, 1), (0, 3), (1, 2), (1, 4), (2, 5), (3, 4), (4, 5))
    assert world.sea_edges == ()
    validate(world)


@pytest.mark.timeout(30)
@pytest.mark.parametrize("shared,expected", [(1.9, set()), (2.0, {(0, 1)}), (1.0, set())])
def test_border_neighbours_need_two_units(shared, expected):
    left = [[0.0, 0.0], [200.0, 0.0], [200.0, 200.0], [0.0, 200.0]]
    right = [[200.0, 0.0], [400.0, 0.0], [400.0, shared], [200.0, shared]]
    assert border_neighbours([left, right]) == expected


@pytest.mark.timeout(30)
def test_border_neighbours_tolerance_and_point_touch():
    left = [[0.0, 0.0], [200.0, 0.0], [200.0, 200.0], [0.0, 200.0]]
    assert border_neighbours([left, [[200.4, 0.0], [400.4, 0.0], [400.4, 200.0], [200.4, 200.0]]]) == {(0, 1)}
    assert border_neighbours([left, [[200.6, 0.0], [400.6, 0.0], [400.6, 200.0], [200.6, 200.0]]]) == set()
    assert border_neighbours([left, [[200.0, 200.0], [400.0, 200.0], [400.0, 400.0], [200.0, 400.0]]]) == set()


@pytest.mark.timeout(30)
def test_check_map_flags_damage_in_plain_words():
    assert check_map({"name": "X", "lands": "no", "regions": [], "sea": []})  # plain problems, no crash
    dup = grid_map(); dup["lands"][1]["name"] = "L00"
    assert any("same name" in p for p in check_map(dup))
    disc = grid_map()
    disc["lands"][5].update(polygon=[[800, 800], [900, 800], [900, 900], [800, 900]], x=850, y=850)
    assert any("not all connected" in p for p in check_map(disc))
    ovl = grid_map(); ovl["lands"][1].update(polygon=ovl["lands"][0]["polygon"], x=100, y=100)
    assert any("overlap" in p for p in check_map(ovl))
    bad = grid_map(); bad["lands"][0].update(x=float("nan"))
    assert any("not a finite number" in p for p in check_map(bad))


@pytest.mark.timeout(30)
def test_check_map_empty_lands_returns_problems_not_crash():
    # maps.py:390 `all(polygons)` is True for an empty list, so the
    # connectivity walk starts at land 0 which does not exist (KeyError).
    problems = check_map({"name": "X", "lands": [], "regions": [{"name": "R"}], "sea": []})
    assert any("at least 6 lands" in p for p in problems)


@pytest.mark.timeout(30)
def test_check_map_duplicate_name_after_stripping_is_flagged():
    # check_map compares raw names, but world_from_map strips them, so
    # " L00 " and "L00" become identical territory names.
    data = grid_map(); data["lands"][1]["name"] = " L00 "
    assert check_map(data), "duplicate after stripping was accepted"
    with pytest.raises(ValueError):
        world_from_map(data)


@pytest.mark.timeout(30)
def test_check_map_adjacent_lands_sharing_a_border_are_not_overlap():
    # Two Voronoi cells from worldgen share a polygon segment (a closed
    # border) but have disjoint interiors; _crosses treats two segments
    # meeting at an endpoint as a crossing, so _overlaps false-positives.
    st = Settings(shape="continent", territories=30, regions=6, players=4)
    world = worldgen.generate(st, worldgen.encode(st, 1))
    a, b = world.territories[0], world.territories[5]
    assert worldgen._shared_segments([list(a.polygon), list(b.polygon)])  # they do touch
    def square(x0, y0):
        return [[float(x0), float(y0)], [float(x0 + 40), float(y0)],
                [float(x0 + 40), float(y0 + 40)], [float(x0), float(y0 + 40)]]
    lands = [
        {"name": "A", "region": 0, "x": a.x, "y": a.y, "polygon": [list(p) for p in a.polygon]},
        {"name": "B", "region": 0, "x": b.x, "y": b.y, "polygon": [list(p) for p in b.polygon]},
        {"name": "C", "region": 1, "x": 20.0, "y": 20.0, "polygon": square(0, 0)},
        {"name": "D", "region": 1, "x": 70.0, "y": 20.0, "polygon": square(50, 0)},
        {"name": "E", "region": 1, "x": 20.0, "y": 70.0, "polygon": square(0, 50)},
        {"name": "F", "region": 1, "x": 70.0, "y": 70.0, "polygon": square(50, 50)},
    ]
    data = {"name": "Touching", "lands": lands,
            "regions": [{"name": "R0"}, {"name": "R1"}],
            "sea": [[0, 2], [1, 2], [2, 3], [2, 4], [3, 5], [4, 5]]}
    assert check_map(data) == []


@pytest.mark.timeout(30)
def test_mapbook_save_get_remove_and_copy_isolation():
    with tempfile.TemporaryDirectory() as td:
        book = MapBook(td)
        src = grid_map(); mid = book.save(src)
        src["name"] = "MUTATED"
        assert book.get(mid)["name"] == "Grid"
        got = book.get(mid); got["name"] = "HACKED"
        assert book.get(mid)["name"] == "Grid"
        assert book.get("../etc") is None and book.get(42) is None
        book.remove(mid)
        assert book.get(mid) is None
        with pytest.raises(KeyError):
            book.remove(mid)
        with pytest.raises(ValueError):
            book.save({"name": "x"})


@pytest.mark.timeout(30)
def test_mapbook_skips_semantically_damaged_files_at_start():
    # MapBook.__init__ loads any JSON dict with a hex name, even
    # {"lands": 123}; list() then crashes with TypeError.
    with tempfile.TemporaryDirectory() as td:
        with open(f"{td}/0123456789abcdef.json", "w", encoding="utf-8") as fh:
            json.dump({"name": "Bad", "lands": 123, "regions": []}, fh)
        good = MapBook(td)  # must not keep the damaged entry
        assert good.list() == []


@pytest.mark.timeout(30)
def test_mapbook_enforces_max_maps():
    with tempfile.TemporaryDirectory() as td:
        book = MapBook(td)
        for _ in range(200):
            book.save(grid_map())
        with pytest.raises(ValueError, match="full"):
            book.save(grid_map())


# -- settings ------------------------------------------------------------------

@pytest.mark.timeout(30)
def test_specs_cover_settings_in_order_with_json_defaults():
    from dataclasses import fields
    assert list(settings_mod.SPECS) == [f.name for f in fields(Settings)]
    json.dumps(settings_mod.describe())
    for name, spec in settings_mod.SPECS.items():
        assert spec.default == getattr(Settings(), name)


@pytest.mark.timeout(30)
@pytest.mark.parametrize("preset", list(settings_mod.PRESETS))
def test_presets_accepted_or_refused_in_plain_words(preset):
    for players in range(2, 7):
        try:
            st = settings_mod.make(preset, players=players)
        except ValueError as exc:
            assert str(exc), "refusal without a reason"
        else:
            assert settings_mod.check(st) == []


@pytest.mark.timeout(30)
@pytest.mark.parametrize("field,values", [
    ("players", [1, 7]), ("territories", [11, 61]), ("start_armies", [0, 51]),
    ("attack_dice", [0, 4]), ("defend_dice", [0, 3]), ("messages_per_turn", [-1]),
    ("pact_yield", [-1, 4]), ("plague_growth", [1]), ("final_plague_round", [-1]),
])
def test_settings_bounds_are_refused(field, values):
    for value in values:
        problems = settings_mod.check(Settings(**{field: value}))
        assert problems, (field, value)


@pytest.mark.timeout(30)
def test_settings_pairs_that_contradict_are_refused():
    assert settings_mod.check(Settings(pacts=True, messages_per_turn=0, public_messages_per_turn=0))
    assert settings_mod.check(Settings(public_messages_per_turn=2, messages_per_turn=1))
    assert settings_mod.check(Settings(win_mode="round_limit", round_limit=0))
    assert settings_mod.check(Settings(black_death=False, final_plague_round=0))
    assert settings_mod.check(Settings(win_mode="domination", domination_share=0.0))
    assert settings_mod.check(Settings(escalation_start=5, escalation_every=0))
    assert settings_mod.check(Settings(escalation_start=5, escalation_amount=0))
    # unused numbers are not flagged
    assert settings_mod.check(Settings(escalation_start=0, escalation_every=0, escalation_amount=0)) == []
    assert settings_mod.check(Settings(players=2, start_pool=0, duel_handicap=20)) == []


@pytest.mark.timeout(30)
@pytest.mark.parametrize("field", ["talk_question", "fog", "interviews"])
def test_settings_check_rejects_non_bool_flags(field):
    # pacts/black_death/secret_pacts/stakes/sweeteners are type-checked;
    # talk_question, fog and interviews are not (e.g. interviews=1 is
    # accepted, then treated as off by server.py `is not True`).
    for bad in (1, 0, "yes", None):
        assert settings_mod.check(Settings(**{field: bad})), (field, bad)


@pytest.mark.timeout(30)
def test_accepted_settings_play_to_the_end_by_bots():
    cases = [
        {"preset": "quick"}, {"preset": "standard"}, {"preset": "pure_strategy"},
        {"preset": "standard", "players": 2, "territories": 12, "regions": 3,
         "start_pool": 0, "duel_handicap": 20},
        {"preset": "standard", "players": 4, "territories": 12, "regions": 3,
         "win_mode": "round_limit", "round_limit": 1, "final_plague_round": 0, "black_death": False},
        {"preset": "standard", "players": 4, "territories": 12, "regions": 3,
         "win_mode": "domination", "domination_share": 0.01},
        {"preset": "standard", "players": 4, "territories": 12, "regions": 3,
         "final_plague_round": 1, "plague_first": 1000, "plague_growth": 10},
    ]
    for kw in cases:
        preset = kw.pop("preset")
        st = settings_mod.make(preset, **kw)
        world = small_map() if (st.territories, st.regions) == (12, 3) else worldgen.generate(
            st, worldgen.encode(st, 99))
        game = Game.new(st, world, SecretDice(hashlib.sha256(b"18a-play").digest()),
                        [f"P{i}" for i in range(st.players)])
        bots_ = {i: BOTS[["greedy", "opportunist", "defender", "pacifist"][i % 4]](seed=100 + i)
                 for i in range(st.players)}
        result = play(game, bots_, max_actions=20000)
        assert game.state.winner is not None, (kw, result)


@pytest.mark.timeout(30)
def test_estimate_grows_with_map_players_and_messages_and_refuses_bad():
    base = Settings()
    assert decisions(Settings(territories=60)) > decisions(Settings(territories=12))
    assert decisions(Settings(players=6)) > decisions(Settings(players=2))
    assert decisions(Settings(messages_per_turn=50)) > decisions(Settings(messages_per_turn=0))
    assert duration(Settings(), [{"seconds": 10.0, "name": "A"}])["slowest"] == "A"
    for bad in ({"players": 7}, {"win_mode": "round_limit", "round_limit": 0},
                {"win_mode": "domination", "domination_share": 0.0}):
        with pytest.raises(ValueError):
            decisions(Settings(**bad))
    with pytest.raises(ValueError):
        duration(Settings(), [])
    with pytest.raises(ValueError):
        duration(Settings(), [{"seconds": -1}])


# -- server addresses that use these modules -----------------------------------

@pytest.mark.timeout(30)
def test_server_settings_check_reports_plain_problems(srv):
    c = Client(srv)
    status, body = c.req("POST", "/api/settings/check", {"preset": "standard"}, c.admin)
    assert status == 200 and body["problems"] == []
    status, body = c.req("POST", "/api/settings/check",
                         {"preset": "standard", "changes": {"players": 99}}, c.admin)
    assert status == 200 and body["problems"] and "players" in body["problems"][0]
    status, body = c.req("POST", "/api/settings/check", {"preset": "nope"}, c.admin)
    assert status == 200 and "unknown preset" in body["problems"][0]


@pytest.mark.timeout(30)
def test_server_world_preview_and_bad_code(srv):
    c = Client(srv)
    status, body = c.req("POST", "/api/world", {"settings": settings_dict(2)}, c.admin)
    assert status == 200 and body["world"]["territories"]
    status, body = c.req("POST", "/api/world",
                         {"settings": settings_dict(2), "world_code": "garbage"}, c.admin)
    assert status == 400


@pytest.mark.timeout(30)
def test_server_maps_save_delete_and_game_on_map(srv):
    c = Client(srv)
    status, saved = c.req("POST", "/api/maps", grid_map(), c.admin)
    assert status == 201 and "id" in saved
    status, body = c.req("POST", "/api/games",
                         {"settings": settings_dict(2), "seats": bots(2), "map": grid_map()}, c.admin)
    assert status == 201, body
    assert c.req("DELETE", "/api/maps/0123456789abcdef", token=c.admin)[0] == 404
    assert c.req("DELETE", f"/api/maps/{saved['id']}", token=c.admin)[0] == 200


@pytest.mark.timeout(30)
def test_server_delete_saved_map_while_game_runs_is_harmless(srv):
    c = Client(srv)
    _, saved = c.req("POST", "/api/maps", grid_map(), c.admin)
    _, game = c.req("POST", "/api/games",
                    {"settings": settings_dict(2), "seats": bots(2), "map": grid_map()}, c.admin)
    assert c.req("DELETE", f"/api/maps/{saved['id']}", token=c.admin)[0] == 200
    deadline = time.time() + 4
    while time.time() < deadline:
        status, view = c.req("GET", f"/api/games/{game['id']}", token=game["host_token"])
        if status == 200 and view.get("phase") == "over":
            assert view["winner"] is not None
            break
        time.sleep(0.1)
    else:
        pytest.fail("game did not finish after deleting the saved map")


@pytest.mark.timeout(30)
def test_server_empty_lands_map_gets_400_not_500(srv):
    c = Client(srv)
    status, body = c.req("POST", "/api/maps",
                         {"name": "X", "lands": [], "regions": [{"name": "R"}], "sea": []}, c.admin)
    assert status == 400, body


@pytest.mark.timeout(30)
def test_server_refuses_strip_duplicate_map_for_a_game(srv):
    c = Client(srv)
    data = grid_map(); data["lands"][1]["name"] = " L00 "
    status, body = c.req("POST", "/api/games",
                         {"settings": settings_dict(2), "seats": bots(2), "map": data}, c.admin)
    assert status == 400, body


@pytest.mark.timeout(30)
def test_server_rejects_non_bool_interviews_setting(srv):
    c = Client(srv)
    st = settings_dict(2); st["interviews"] = 1
    status, body = c.req("POST", "/api/games",
                         {"settings": st, "seats": bots(2)}, c.admin)
    assert status == 400, body
