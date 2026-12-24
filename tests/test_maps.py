"""Tests for pactbreaker.maps: world_from_map, check_map, MapBook, and the server's own-map calls.

The geometry tests build small grid maps by hand; the server tests run the real server
over HTTP with bots and check that an own-map game saves, loads, forks, exports and
imports like any other, and plays through.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import threading
import time

import pytest
from hypothesis import HealthCheck, given, settings as hsettings
from hypothesis import strategies as st

from pactbreaker import maps as maps_mod
from pactbreaker.maps import MapBook, border_neighbours, check_map, world_from_map
from pactbreaker.model import WorldMap
from pactbreaker.server import GameServer
from pactbreaker.worldmap import validate

_ID_RE = re.compile(r"[0-9a-f]{16}")


# -- hand-made maps ----------------------------------------------------------------------------

def lattice_map(cols=3, rows=2, jitter=0.0, name="Test Map", sea=(), regions=None):
    """A rows x cols grid of touching squares; lattice points are shared, so borders match.

    ``jitter`` moves every lattice point by a fixed offset pattern of that size: shared
    corners move together, so neighbours stay neighbours within the tolerance.
    ``regions`` is a count or a list of region dicts."""
    xs = [i * (900.0 / cols) for i in range(cols + 1)]
    ys = [j * (600.0 / rows) for j in range(rows + 1)]
    offs = [(0.7, -0.4), (-0.6, 0.5), (0.5, 0.6), (-0.7, -0.5)]
    points = {}
    for r in range(rows + 1):
        for c in range(cols + 1):
            ox, oy = offs[(r + c) % 4]
            points[(r, c)] = (xs[c] + ox * jitter, ys[r] + oy * jitter)
    n_regions = len(regions) if isinstance(regions, list) else (regions or rows)
    lands = []
    for r in range(rows):
        for c in range(cols):
            i = r * cols + c
            lands.append({
                "name": f"L{i}",
                "region": r % n_regions,
                "x": (points[(r, c)][0] + points[(r + 1, c + 1)][0]) / 2,
                "y": (points[(r, c)][1] + points[(r + 1, c + 1)][1]) / 2,
                "polygon": [list(points[(r, c)]), list(points[(r, c + 1)]),
                            list(points[(r + 1, c + 1)]), list(points[(r + 1, c)])],
            })
    if regions is None:
        regions = [{"name": f"R{r}"} for r in range(rows)]
    elif isinstance(regions, int):
        regions = [{"name": f"R{r}"} for r in range(regions)]
    return {"name": name, "lands": lands, "regions": regions, "sea": [list(s) for s in sea]}


def grid_polys(cols=3, rows=2):
    data = lattice_map(cols, rows)
    return [[tuple(p) for p in land["polygon"]] for land in data["lands"]]


# -- world_from_map ------------------------------------------------------------------------------

def test_world_from_map_basics():
    data = lattice_map(sea=[(0, 5)])
    assert check_map(data) == []
    world = world_from_map(data)
    assert isinstance(world, WorldMap)
    assert world.name == "Test Map"
    assert world.code == ""
    assert len(world.territories) == 6
    assert [r.bonus for r in world.regions] == [2, 2]  # region_bonus of 3
    # horizontal and vertical borders, plus the sea route
    assert world.edges == ((0, 1), (0, 3), (0, 5), (1, 2), (1, 4), (2, 5), (3, 4), (4, 5))
    assert world.sea_edges == ((0, 5),)
    validate(world)  # the built world passes the world rules


def test_world_from_map_refuses_problems():
    data = lattice_map()
    data["lands"][0]["name"] = ""
    with pytest.raises(ValueError, match="needs a name"):
        world_from_map(data)


def test_border_tolerance():
    # land 1 nudged towards land 0: within TOL the shared border still counts
    for delta, expected in ((0.4, True), (0.6, False)):
        polys = grid_polys()
        polys[1] = [(x + delta, y) for x, y in polys[1]]
        assert ((0, 1) in border_neighbours(polys)) is expected


def test_border_min_length():
    # two squares whose shared border is only 1.5 long: not neighbours
    a = [[0, 0], [100, 0], [100, 100], [0, 100]]
    b = [[100, 10], [200, 10], [200, 11.5], [100, 11.5]]  # overlap 1.5 < 2
    assert (0, 1) not in border_neighbours([a, b])
    b = [[100, 10], [200, 10], [200, 12.5], [100, 12.5]]  # overlap 2.5 >= 2
    assert (0, 1) in border_neighbours([a, b])


def test_border_neighbours_ignores_far_apart():
    polys = grid_polys()
    polys[1] = [(x + 500, y) for x, y in polys[1]]  # push land 1 far away (bbox filter)
    assert (0, 1) not in border_neighbours(polys)


# -- check_map ------------------------------------------------------------------------------------

def test_check_map_ok():
    assert check_map(lattice_map(sea=[(0, 5)])) == []
    assert check_map(lattice_map(cols=6, rows=6, regions=3)) == []  # 36 lands, 3 regions


def _broken(mutate):
    data = lattice_map()
    mutate(data)
    return data


def test_check_map_too_few_lands():
    data = lattice_map(cols=2, rows=2)  # 4 lands
    assert any("at least 6" in p for p in check_map(data))


def test_check_map_too_many_lands():
    lands = []
    for i in range(61):  # a row of 61 touching squares
        x = i * 16.0
        lands.append({"name": f"L{i}", "region": 0, "x": x + 8, "y": 50,
                      "polygon": [[x, 0], [x + 16, 0], [x + 16, 100], [x, 100]]})
    data = {"name": "Row", "lands": lands, "regions": [{"name": "R"}], "sea": []}
    problems = check_map(data)
    assert any("more than 60" in p for p in problems)
    assert not any("connected" in p for p in problems)  # the rest of the map is fine


def test_check_map_region_without_lands():
    data = lattice_map(regions=[{"name": "A"}, {"name": "B"}, {"name": "C"}])  # only A, B used
    assert any("region 2 has no lands" in p for p in check_map(data))


def test_check_map_not_connected():
    data = lattice_map(cols=3, rows=2)
    lowest = max(point[1] for land in data["lands"] for point in land["polygon"])
    for land in data["lands"][3:]:  # move the second row to the far edge, still on the map
        for point in land["polygon"]:
            point[1] += 1000.0 - lowest
        land["y"] += 1000.0 - lowest
    assert not any("outside the map" in p for p in check_map(data))
    assert any("not all connected" in p for p in check_map(data))


def test_check_map_polygon_crosses_itself():
    data = lattice_map()
    data["lands"][0]["polygon"] = [[0, 0], [300, 100], [300, 0], [0, 300]]  # two sides cross
    assert any("crosses itself" in p for p in check_map(data))


def test_check_map_overlap():
    data = lattice_map()
    data["lands"][1]["polygon"] = [[p[0] - 50.0, p[1]] for p in data["lands"][1]["polygon"]]
    problems = check_map(data)
    assert any("lands 0 and 1 overlap" in p for p in problems)


def test_check_map_too_small():
    data = lattice_map()
    data["lands"][0]["polygon"] = [[0, 0], [1, 0], [1, 1], [0, 1]]  # area 1 < 2
    assert any("land 0 is too small" in p for p in check_map(data))


def test_check_map_names():
    data = _broken(lambda d: d["lands"][0].update(name=""))
    assert any("land 0 needs a name" in p for p in check_map(data))
    data = _broken(lambda d: d["lands"][1].update(name=d["lands"][0]["name"]))
    assert any("same name" in p for p in check_map(data))
    data = _broken(lambda d: d["lands"][0].update(name="x" * 31))
    assert any("longer than 30" in p for p in check_map(data))
    data = _broken(lambda d: d.update(name=""))
    assert any("the map needs a name" in p for p in check_map(data))
    data = _broken(lambda d: d["regions"][0].update(name="y" * 31))
    assert any("region 0" in p and "longer than 30" in p for p in check_map(data))
    data = _broken(lambda d: d["regions"][1].update(name=d["regions"][0]["name"]))
    assert any("region" in p and "same name" in p for p in check_map(data))


def test_check_map_wrong_types():
    for mutate in (
        lambda d: d.update(lands={}),
        lambda d: d.update(regions={}),
        lambda d: d.update(sea={}),
        lambda d: d["lands"][0].update(region="0"),
        lambda d: d["lands"][0].update(region=True),
        lambda d: d["lands"][0].update(region=9),
        lambda d: d["lands"][0].update(x="100"),
        lambda d: d["lands"][0].update(polygon="square"),
        lambda d: d["lands"][0].update(polygon=[[0, 0], [1, 1]]),
        lambda d: d["lands"][0]["polygon"].__setitem__(0, [1, 2, 3]),
        lambda d: d.update(sea=[[0]]),
        lambda d: d.update(sea=[[0, "1"]]),
        lambda d: d.update(sea=[[0, 0]]),
        lambda d: d.update(sea=[[0, 99]]),
        lambda d: d["lands"].__setitem__(0, "not a land"),
    ):
        data = _broken(mutate)
        problems = check_map(data)
        assert problems, mutate
        assert all(isinstance(p, str) for p in problems)


def test_check_map_nan_and_huge():
    data = _broken(lambda d: d["lands"][0].update(x=float("nan")))
    assert any("finite" in p for p in check_map(data))
    data = _broken(lambda d: d["lands"][0].update(y=float("inf")))
    assert any("finite" in p for p in check_map(data))
    data = _broken(lambda d: d["lands"][0].update(x=1e30))
    assert any("huge" in p for p in check_map(data))
    data = _broken(lambda d: d["lands"][0]["polygon"].__setitem__(0, [-5.0, 0.0]))
    assert any("outside the map" in p for p in check_map(data))


def test_check_map_too_many_points():
    data = lattice_map()
    poly = []
    for k in range(201):  # points along the first side, then the rest of the square
        poly.append([k * 1.5, 0.0])
    poly += [[300.0, 0.0], [300.0, 300.0], [0.0, 300.0]]
    data["lands"][0]["polygon"] = poly
    assert any("more than 200 points" in p for p in check_map(data))


def test_check_map_not_an_object():
    for value in (None, 5, "map", []):
        assert check_map(value) == ["the map must be an object"]


# -- MapBook -------------------------------------------------------------------------------------

def test_mapbook_roundtrip(tmp_path):
    folder = tmp_path / "maps"
    book = MapBook(folder)
    data = lattice_map(name="Keep")
    map_id = book.save(data)
    assert _ID_RE.fullmatch(map_id)
    assert book.get(map_id) == data
    assert book.list() == [{"id": map_id, "name": "Keep", "lands": 6, "regions": 2}]
    assert len(book) == 1
    # a new book on the same folder sees it: the file is the truth
    again = MapBook(folder)
    assert again.get(map_id) == data
    assert [name for name in os.listdir(str(folder))] == [map_id + ".json"]


def test_mapbook_copies(tmp_path):
    book = MapBook(tmp_path / "maps")
    data = lattice_map()
    map_id = book.save(data)
    data["lands"][0]["name"] = "Changed"
    assert book.get(map_id)["lands"][0]["name"] == "L0"
    got = book.get(map_id)
    got["lands"][0]["name"] = "Also"
    assert book.get(map_id)["lands"][0]["name"] == "L0"


def test_mapbook_remove(tmp_path):
    folder = tmp_path / "maps"
    book = MapBook(folder)
    map_id = book.save(lattice_map())
    book.remove(map_id)
    assert book.get(map_id) is None
    assert not (folder / (map_id + ".json")).exists()
    with pytest.raises(KeyError):
        book.remove(map_id)
    with pytest.raises(KeyError):
        book.remove("../outside")
    assert book.get("../outside") is None


def test_mapbook_rejects_problems(tmp_path):
    book = MapBook(tmp_path / "maps")
    data = lattice_map()
    data["lands"][0]["name"] = ""
    with pytest.raises(ValueError, match="problems"):
        book.save(data)
    with pytest.raises(ValueError):
        book.save("not a map")
    assert len(book) == 0


def test_mapbook_full(tmp_path):
    book = MapBook(tmp_path / "maps")
    tiny = lattice_map(cols=3, rows=2, name="T")
    for i in range(maps_mod.MAX_MAPS):
        tiny["name"] = f"T{i}"
        book.save(tiny)
    assert len(book) == maps_mod.MAX_MAPS
    with pytest.raises(ValueError, match="full"):
        book.save(tiny)


def test_mapbook_too_large(tmp_path):
    book = MapBook(tmp_path / "maps")
    # 60 lands of 200 points each with long decimals: valid, but over 300 KB.
    # Neighbouring cells interpolate between the very same corner points, so the
    # shared borders come out bit-identical (no rounding noise, no overlap).
    delta = 0.12345678901234567
    corners = [[(c * 95.0 + delta, r * 95.0 + delta) for c in range(11)] for r in range(7)]
    lands = []
    for i in range(60):
        r, c = divmod(i, 10)
        tl, tr, br, bl = corners[r][c], corners[r][c + 1], corners[r + 1][c + 1], corners[r + 1][c]
        poly = []
        for side, (a, b) in enumerate(((tl, tr), (tr, br), (br, bl), (bl, tl))):
            for k2 in range(50):
                t = k2 / 49.0
                poly.append([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t])
        lands.append({"name": f"L{i}", "region": 0, "x": c * 95.0 + 47.5, "y": r * 95.0 + 47.5,
                      "polygon": poly})
    big = {"name": "Big", "lands": lands, "regions": [{"name": "R"}], "sea": []}
    assert check_map(big) == []
    with pytest.raises(ValueError, match="too large"):
        book.save(big)


def test_mapbook_skips_damaged_files(tmp_path):
    folder = tmp_path / "maps"
    folder.mkdir()
    (folder / "0123456789abcdef.json").write_text("{not json", encoding="utf-8")
    (folder / "notes.txt").write_text("hi", encoding="utf-8")
    book = MapBook(folder)
    assert len(book) == 0


# -- hypothesis: odd inputs never crash ------------------------------------------------------------

odd_json = st.one_of(
    st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True, allow_infinity=True),
    st.text(), st.binary(),
    st.lists(st.integers()), st.dictionaries(st.text(), st.integers()),
    st.lists(st.lists(st.floats(allow_nan=True, allow_infinity=True))),
)


@hsettings(max_examples=60, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(value=odd_json)
def test_check_map_never_crashes(value):
    problems = check_map(value)
    assert isinstance(problems, list)
    assert all(isinstance(p, str) for p in problems)


@hsettings(max_examples=60, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(value=odd_json)
def test_world_from_map_never_crashes(value):
    try:
        world = world_from_map(value)
    except ValueError:
        return
    assert isinstance(world, WorldMap)
    validate(world)


@hsettings(max_examples=40, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(data=st.data())
def test_world_from_map_mutated_still_safe(data):
    base = lattice_map(sea=[(0, 5)])
    mutate = data.draw(st.sampled_from([
        lambda d: d["lands"][0].update(x=data.draw(st.floats(allow_nan=True))),
        lambda d: d["lands"][1].update(polygon=[[data.draw(st.floats(-10, 1100)), 0.0]] + d["lands"][1]["polygon"][1:]),
        lambda d: d.update(sea=data.draw(st.lists(st.lists(st.integers(-2, 8), max_size=2)))),
        lambda d: d["regions"][0].update(name=data.draw(st.text(max_size=40))),
    ]))
    mutate(base)
    problems = check_map(base)
    assert all(isinstance(p, str) for p in problems)
    try:
        world = world_from_map(base)
    except ValueError:
        return
    validate(world)


# -- the server ----------------------------------------------------------------------------------

def _serve(httpd) -> threading.Thread:
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return thread


class Env:
    def __init__(self, httpd, tmp_path):
        self.httpd = httpd
        self.port = httpd.server_address[1]
        self.tmp_path = tmp_path

    @property
    def admin(self) -> str:
        with open(os.path.join(str(self.tmp_path / "data"), "admin-token"), encoding="utf-8") as handle:
            return handle.read().strip()

    def request(self, method, path, body=None, token=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = raw
        if data is None and body is not None:
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        status = resp.status
        conn.close()
        try:
            parsed = json.loads(payload)
        except ValueError:
            parsed = None
        return status, parsed

    def request_bytes(self, method, path, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        payload = resp.read()
        status = resp.status
        conn.close()
        return status, payload


@pytest.fixture
def env(tmp_path):
    httpd = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = _serve(httpd)
    try:
        yield Env(httpd, tmp_path)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def bot_seats():
    return [{"kind": "bot", "name": "Bot A", "bot": "greedy"},
            {"kind": "bot", "name": "Bot B", "bot": "random"}]


def create_game(env, map_data, players=2):
    body = {"settings": {"players": players}, "seats": bot_seats(), "map": map_data}
    status, answer = env.request("POST", "/api/games", body, token=env.admin)
    assert status == 201, answer
    return answer


def test_maps_need_admin(env):
    assert env.request("GET", "/api/maps")[0] == 403
    assert env.request("POST", "/api/maps", lattice_map())[0] == 403
    assert env.request("DELETE", "/api/maps/0123456789abcdef")[0] == 403


def test_maps_book_over_http(env):
    status, answer = env.request("GET", "/api/maps", token=env.admin)
    assert status == 200 and answer == {"maps": []}
    data = lattice_map(name="Saved")
    status, saved = env.request("POST", "/api/maps", data, token=env.admin)
    assert status == 201 and _ID_RE.fullmatch(saved["id"])
    map_id = saved["id"]
    status, answer = env.request("GET", "/api/maps", token=env.admin)
    assert status == 200
    assert len(answer["maps"]) == 1
    listed = answer["maps"][0]
    assert listed["id"] == map_id
    assert listed["name"] == "Saved"
    assert listed["lands"] == data["lands"]
    status, answer = env.request("DELETE", f"/api/maps/{map_id}", token=env.admin)
    assert status == 200
    status, answer = env.request("DELETE", f"/api/maps/{map_id}", token=env.admin)
    assert status == 404


def test_post_map_problems(env):
    data = lattice_map()
    data["lands"][0]["name"] = ""
    status, answer = env.request("POST", "/api/maps", data, token=env.admin)
    assert status == 400
    assert "problems" in answer["error"]["message"]
    # NaN cannot even arrive as JSON: a clean 400
    data = lattice_map()
    data["lands"][0]["x"] = float("nan")
    raw = json.dumps(data).encode("utf-8")  # Python writes NaN, which is not JSON
    status, answer = env.request("POST", "/api/maps", raw=raw, token=env.admin)
    assert status == 400


def test_world_preview_with_map(env):
    data = lattice_map(sea=[(0, 5)])
    status, answer = env.request("POST", "/api/world", {"settings": {"players": 2}, "map": data}, token=env.admin)
    assert status == 200
    assert answer["code"] == ""
    assert len(answer["world"]["territories"]) == 6
    assert answer["world"]["edges"] == [[0, 1], [0, 3], [0, 5], [1, 2], [1, 4], [2, 5], [3, 4], [4, 5]]
    # and the old way still works
    status, answer = env.request("POST", "/api/world", {"settings": {"players": 2}}, token=env.admin)
    assert status == 200 and answer["code"]


def test_world_preview_map_problems(env):
    status, answer = env.request("POST", "/api/world", {"settings": {"players": 2}, "map": {"name": ""}}, token=env.admin)
    assert status == 400
    status, answer = env.request("POST", "/api/world", {"settings": {"players": 2}, "map": 5}, token=env.admin)
    assert status == 400


def test_game_with_map_takes_size_from_map(env):
    data = lattice_map(name="Own Map")
    answer = create_game(env, data)
    game_id = answer["id"]
    status, view = env.request("GET", f"/api/games/{game_id}", token=answer["host_token"])
    assert status == 200
    assert view["settings"]["territories"] == 6
    assert view["settings"]["regions"] == 2
    assert len(view["world"]["territories"]) == 6
    assert view["world"]["name"] == "Own Map"
    assert view["status"]  # the game runs
    # the save carries the map itself and the room title
    entries = env.httpd.store.list()
    meta = next(e["meta"] for e in entries if e["id"] == game_id)
    assert meta["map"] == data
    assert meta["title"] == "Own Map"
    assert meta["world_code"] == ""


def test_game_with_map_bad_map(env):
    data = lattice_map()
    data["lands"][0]["name"] = ""
    status, answer = env.request("POST", "/api/games",
                                 {"settings": {"players": 2}, "seats": bot_seats(), "map": data},
                                 token=env.admin)
    assert status == 400
    assert "problems" in answer["error"]["message"]


@pytest.mark.timeout(15)
def test_game_with_map_plays_through_with_bots(env):
    answer = create_game(env, lattice_map(name="Play"))
    game_id = answer["id"]
    host = answer["host_token"]
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        status, view = env.request("GET", f"/api/games/{game_id}", token=host)
        assert status == 200
        if view["phase"] == "over":
            break
        time.sleep(0.2)
    else:
        pytest.fail("the bot game did not finish")
    assert view["winner"] is not None
    assert any(e["type"] == "game_over" for e in view["events"])
    assert len(view["world"]["territories"]) == 6


def test_game_with_map_saves_loads_forks_exports_imports(env):
    answer = create_game(env, lattice_map(name="Round Trip"))
    game_id = answer["id"]
    host = answer["host_token"]
    status, view = env.request("GET", f"/api/games/{game_id}", token=host)
    original_world = view["world"]

    # fork: the copy has the same world (event 2 is the creation snapshot)
    status, forked = env.request("POST", f"/api/games/{game_id}/fork", {"event_no": 2}, token=host)
    assert status == 201, forked
    status, fork_view = env.request("GET", f"/api/games/{forked['id']}", token=forked["host_token"])
    assert status == 200
    assert fork_view["world"] == original_world

    # export (admin, running game) and import: the save keeps the world and the map
    status, export = env.request_bytes("GET", f"/api/games/{game_id}/export", token=env.admin)
    assert status == 200 and export[:4] != b"" and b"Round Trip" in export
    status, imported = env.request("POST", "/api/import", raw=export, token=env.admin)
    assert status == 201, imported
    status, opened = env.request("POST", f"/api/games/{imported['id']}/open", {}, token=env.admin)
    assert status == 201, opened
    status, loaded_view = env.request("GET", f"/api/games/{imported['id']}", token=opened["host_token"])
    assert status == 200
    assert loaded_view["world"] == original_world
    meta = next(e["meta"] for e in env.httpd.store.list() if e["id"] == imported["id"])
    assert meta["map"]["name"] == "Round Trip"


def test_maps_survive_a_restart(env, tmp_path):
    data = lattice_map(name="Persist")
    status, answer = env.request("POST", "/api/maps", data, token=env.admin)
    assert status == 201
    map_id = answer["id"]
    env.httpd.shutdown()  # the server stops; the folder keeps the map
    httpd2 = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    thread = _serve(httpd2)
    try:
        status, answer = Env(httpd2, tmp_path).request("GET", "/api/maps", token=httpd2.admin_token)
        assert status == 200
        assert answer["maps"][0]["id"] == map_id
        assert answer["maps"][0]["name"] == "Persist"
    finally:
        httpd2.shutdown()
        httpd2.server_close()
        thread.join(timeout=5)

def test_a_land_drawn_exactly_over_another_is_found_in_both_directions():
    for turn in (1, -1):
        data = lattice_map()
        data["lands"].append({**data["lands"][0], "name": "Twin", "polygon": data["lands"][0]["polygon"][::turn]})
        assert any("overlap" in problem for problem in check_map(data))


def test_the_biggest_bad_map_is_checked_quickly():
    def ring(radius):
        return [[500 + radius * math.cos(math.tau * k / 200), 500 + radius * math.sin(math.tau * k / 200)] for k in range(200)]

    data = {"name": "Rings", "regions": [{"name": "R"}], "sea": [],
            "lands": [{"name": f"L{i}", "region": 0, "x": 500, "y": 500, "polygon": ring(400 - i)} for i in range(60)]}
    started = time.monotonic()
    problems = check_map(data)
    assert sum("overlap" in p for p in problems) == maps_mod.MAX_OVERLAPS
    assert time.monotonic() - started < 10
