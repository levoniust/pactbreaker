"""Own maps: a world built from data somebody drew, the checks for it, and the map book.

A map is plain data::

    {"name": str,
     "lands": [{"name": str, "region": int, "x": num, "y": num,
                "polygon": [[x, y], ...]}, ...],
     "regions": [{"name": str}, ...],
     "sea": [[land, land], ...]}

Neighbours are lands whose polygons share a piece of border at least 2 units
long (points may be off by up to 0.5), plus the sea routes. ``check_map`` lists
every problem in plain words; ``world_from_map`` turns checked data into a
``WorldMap``. ``MapBook`` keeps maps as one JSON file each, with safe random
ids and atomic writes.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import threading
from collections import defaultdict

from .model import Region, Territory, WorldMap
from .worldmap import region_bonus, validate

MIN_LANDS = 6
MAX_LANDS = 60
MIN_POINTS = 3
MAX_POINTS = 200
MAX_OVERLAPS = 20   # more are not listed: the first ones say enough
MAX_NAME = 30
TOL = 0.5          # how far two border points may be apart and still count as the same
MIN_BORDER = 2.0   # the shortest shared border that makes two lands neighbours
MIN_AREA = 2.0     # the smallest polygon area that is still a land
MAX_NUM = 1e9      # numbers larger than this are "huge"
COORD_MIN = 0.0
COORD_MAX = 1000.0
MAX_MAPS = 200
MAX_BYTES = 300 * 1024

_ID_RE = re.compile(r"[0-9a-f]{16}")  # a map id: safe as a file name, nowhere else


# -- small geometry helpers -------------------------------------------------------------------

def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite(value) -> bool:
    return _is_num(value) and math.isfinite(value)


def _signed_area(poly: list[tuple[float, float]]) -> float:
    total = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def _crosses(a, b, c, d) -> bool:
    """True when segments a-b and c-d cross properly (never at a shared endpoint)."""

    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    return (cross(c, d, a) > 0) != (cross(c, d, b) > 0) and (cross(a, b, c) > 0) != (cross(a, b, d) > 0)


def _point_in(p, poly) -> bool:
    """Ray casting; a point exactly on the border counts as outside."""
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _on_border(p, poly) -> bool:
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-12:
            if math.hypot(p[0] - a[0], p[1] - a[1]) <= 1e-9:
                return True
            continue
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (length * length)
        if not 0.0 <= t <= 1.0:
            continue
        if abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / length <= 1e-9:
            return True
    return False


def _shared_length(a, b, c, d) -> float:
    """Length of the overlap of segments a-b and c-d when they lie on one line
    (within TOL); 0.0 when they are not parallel or do not overlap."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return 0.0
    ux, uy = dx / length, dy / length
    ex, ey = d[0] - c[0], d[1] - c[1]
    if abs(ex * uy - ey * ux) > TOL:  # not parallel
        return 0.0
    for p in (c, d):
        if abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux) > TOL:  # endpoint off the line
            return 0.0
    tc = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
    td = (d[0] - a[0]) * ux + (d[1] - a[1]) * uy
    lo, hi = min(tc, td), max(tc, td)
    return max(0.0, min(length, hi) - max(0.0, lo))


def _dedupe(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Drop repeated consecutive vertices (a hand-drawn corner typed twice).

    Repeats are judged with a small tolerance: the same corner written as
    ``(x0 + d) + 90`` and ``(x0 + 90) + d`` can differ by one ulp."""
    out: list[tuple[float, float]] = []
    for p in points:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    while len(out) > 1 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= 1e-9:
        out.pop()
    return out


def _bbox(poly) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _bbox_touch(p, q) -> bool:
    """True when the bounding boxes overlap in area (no TOL slack): lands whose
    boxes only touch along a line cannot have overlapping interiors, so this is
    a cheap pre-filter that keeps touching neighbours cheap."""
    return not (p[2] <= q[0] or q[2] <= p[0] or p[3] <= q[1] or q[3] <= p[1])


def border_neighbours(polys: list[list[tuple[float, float]]]) -> set[tuple[int, int]]:
    """Pairs of polygons that share a piece of border (TOL slack, MIN_BORDER long)."""
    segments: list[tuple[int, tuple[float, float], tuple[float, float]]] = []
    for i, poly in enumerate(polys):
        n = len(poly)
        for k in range(n):
            a, b = poly[k], poly[(k + 1) % n]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9:
                segments.append((i, a, b))
    cell = 4.0
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    boxes = []
    for idx, (_, a, b) in enumerate(segments):
        minx, maxx = min(a[0], b[0]) - TOL, max(a[0], b[0]) + TOL
        miny, maxy = min(a[1], b[1]) - TOL, max(a[1], b[1]) + TOL
        boxes.append((minx, miny, maxx, maxy))
        for cx in range(math.floor(minx / cell), math.floor(maxx / cell) + 1):
            for cy in range(math.floor(miny / cell), math.floor(maxy / cell) + 1):
                grid[(cx, cy)].append(idx)
    found: set[tuple[int, int]] = set()
    totals: dict[tuple[int, int], float] = defaultdict(float)
    checked: set[tuple[int, int]] = set()
    for idx, (i, a, b) in enumerate(segments):
        minx, miny, maxx, maxy = boxes[idx]
        # two segments can share several grid cells; compare each pair once
        candidates: set[int] = set()
        for cx in range(math.floor(minx / cell), math.floor(maxx / cell) + 1):
            for cy in range(math.floor(miny / cell), math.floor(maxy / cell) + 1):
                candidates.update(grid[(cx, cy)])
        for jdx in candidates:
            if jdx == idx:
                continue
            edge_pair = (idx, jdx) if idx < jdx else (jdx, idx)
            if edge_pair in checked:
                continue
            checked.add(edge_pair)
            j, c, d = segments[jdx]
            if j == i:
                continue
            pair = (i, j) if i < j else (j, i)
            if pair in found:
                continue
            # the shared border of two lands adds up over all their edge
            # pairs: a long border drawn as many short pieces still counts
            totals[pair] += _shared_length(a, b, c, d)
            if totals[pair] >= MIN_BORDER:
                found.add(pair)
    return found


def _oriented(poly):
    """The same polygon with its points always in the same turning direction."""
    return poly if _signed_area(poly) > 0 else poly[::-1]


def _overlaps(p, q) -> bool:
    """True when the interiors of two polygons share an area."""
    box_p, box_q = _bbox(p), _bbox(q)
    if not _bbox_touch(box_p, box_q):
        return False
    p, q = _oriented(p), _oriented(q)  # a land drawn exactly over another one, the other way round, is found too
    for one, other in ((p, q), (q, p)):  # quick, and finds most
        for vertex in one:
            if _point_in(vertex, other) and not _on_border(vertex, other):
                return True
    # only edges that reach the area both boxes share can cross
    x1, y1 = max(box_p[0], box_q[0]), max(box_p[1], box_q[1])
    x2, y2 = min(box_p[2], box_q[2]), min(box_p[3], box_q[3])

    def near(poly):
        pairs = ((poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly)))
        return [(a, b) for a, b in pairs
                if max(a[0], b[0]) >= x1 and min(a[0], b[0]) <= x2 and max(a[1], b[1]) >= y1 and min(a[1], b[1]) <= y2]

    edges_q = near(q)
    edges_p = near(p)
    if any(_cuts(a, b, c, d) for a, b in edges_p for c, d in edges_q):
        return True
    # What is left touches in points or along edges. They still share an area when a piece of an edge runs
    # through the other land, or when both have the very same border.
    inside = any(_point_in(middle, other) and not _on_border(middle, other)
                 for edges, other in ((edges_p, q), (edges_q, p)) for middle in _middles(edges, other))
    return inside or _same_border(p, q)


def _cuts(a, b, c, d) -> bool:
    """True when both segments run through each other; touching, also at an end or along a line, is not cutting."""

    def side(o, p, q) -> int:
        length = math.hypot(p[0] - o[0], p[1] - o[1])
        area = (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])
        return 0 if abs(area) <= 1e-9 * length else 1 if area > 0 else -1

    return side(c, d, a) * side(c, d, b) < 0 and side(a, b, c) * side(a, b, d) < 0


def _middles(edges, other):
    """The middle of every piece of the edges, after cutting them where a corner of the other land lies on them."""
    for a, b in edges:
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-12:
            continue
        cuts = [0.0, 1.0]
        for x, y in other:
            along = ((x - a[0]) * dx + (y - a[1]) * dy) / (length * length)
            if 0 < along < 1 and abs((x - a[0]) * dy - (y - a[1]) * dx) <= 1e-9 * length:
                cuts.append(along)
        cuts.sort()
        for start, end in zip(cuts, cuts[1:]):
            if end - start > 1e-9:
                yield a[0] + dx * (start + end) / 2, a[1] + dy * (start + end) / 2


def _same_border(p, q) -> bool:
    return all(_on_border(point, other) for one, other in ((p, q), (q, p))
               for point in [*one, *_middles([(one[i], one[(i + 1) % len(one)]) for i in range(len(one))], other)])


def _is_simple(poly: list[tuple[float, float]]) -> bool:
    """True when no two non-adjacent polygon edges cross."""
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 1, n):
            if len({i, (i + 1) % n, j, (j + 1) % n}) < 4:
                continue
            c, d = poly[j], poly[(j + 1) % n]
            if _crosses(a, b, c, d):
                return False
    return True


# -- the checks -------------------------------------------------------------------------------

def _check_number(problems: list[str], label: str, value, where: str) -> None:
    """One coordinate: type, huge, and the 0..1000 map area."""
    if not _is_num(value):
        problems.append(f"{label} {where} is not a number")
        return
    if not math.isfinite(value):
        problems.append(f"{label} {where} is not a finite number")
        return
    if abs(value) > MAX_NUM:
        problems.append(f"{label} {where} is a huge number")
        return
    if not COORD_MIN <= value <= COORD_MAX:
        problems.append(f"{label} {where} is outside the map ({COORD_MIN:.0f} to {COORD_MAX:.0f})")


def _check_name(problems: list[str], label: str, value) -> None:
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{label} needs a name")
    elif len(value) > MAX_NAME:
        problems.append(f"{label} has a name longer than {MAX_NAME} characters")


def check_map(data) -> list[str]:
    """Every problem with a drawn map, in plain words. An empty list means fine."""
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["the map must be an object"]

    _check_name(problems, "the map", data.get("name"))

    lands = data.get("lands")
    regions = data.get("regions")
    sea = data.get("sea")

    lands_ok = isinstance(lands, list)
    regions_ok = isinstance(regions, list)
    if not lands_ok:
        problems.append("lands must be a list")
    elif len(lands) < MIN_LANDS:
        problems.append(f"the map needs at least {MIN_LANDS} lands, got {len(lands)}")
    elif len(lands) > MAX_LANDS:
        problems.append(f"the map may not be more than {MAX_LANDS} lands, got {len(lands)}")
    if not regions_ok:
        problems.append("regions must be a list")
    elif len(regions) < 1:
        problems.append("the map needs at least one region")

    polygons: list[list[tuple[float, float]]] | None = None
    seen_names: dict[str, str] = {}
    region_members: dict[int, int] = defaultdict(int)
    if lands_ok:
        polygons = []
        for i, land in enumerate(lands):
            label = f"land {i}"
            if not isinstance(land, dict):
                problems.append(f"{label} must be an object")
                polygons.append([])
                continue
            name = land.get("name")
            _check_name(problems, label, name)
            if isinstance(name, str) and name.strip():
                name = name.strip()  # spaces around it are not kept
                if name in seen_names:
                    problems.append(f"{label} and land {seen_names[name]} have the same name")
                else:
                    seen_names[name] = str(i)
            region = land.get("region")
            if regions_ok and regions:
                if not isinstance(region, int) or isinstance(region, bool) or not 0 <= region < len(regions):
                    problems.append(f"{label} names unknown region {region!r}")
                else:
                    region_members[region] += 1
            _check_number(problems, label, land.get("x"), "x")
            _check_number(problems, label, land.get("y"), "y")
            polygon = land.get("polygon")
            points: list[tuple[float, float]] = []
            if not isinstance(polygon, list):
                problems.append(f"{label} needs a polygon with at least {MIN_POINTS} points")
            elif len(polygon) < MIN_POINTS:
                problems.append(f"{label} needs a polygon with at least {MIN_POINTS} points, got {len(polygon)}")
            elif len(polygon) > MAX_POINTS:
                problems.append(f"{label} may not be more than {MAX_POINTS} points, got {len(polygon)}")
            else:
                bad = False
                for k, point in enumerate(polygon):
                    if not isinstance(point, (list, tuple)) or len(point) != 2:
                        problems.append(f"{label} polygon point {k} is not a pair of numbers")
                        bad = True
                        break
                    _check_number(problems, label, point[0], f"polygon point {k} x")
                    _check_number(problems, label, point[1], f"polygon point {k} y")
                    if not (_is_finite(point[0]) and _is_finite(point[1])):
                        bad = True
                        break
                    if not all(COORD_MIN <= c <= COORD_MAX for c in point):
                        bad = True  # the search for neighbours below would take a very long time with a far point
                if not bad:
                    points = _dedupe([(float(p[0]), float(p[1])) for p in polygon])
                    if len(points) < MIN_POINTS:
                        problems.append(f"{label} has too few points after removing repeats")
                    elif abs(_signed_area(points)) < MIN_AREA:
                        problems.append(f"{label} is too small")
                    elif not _is_simple(points):
                        problems.append(f"{label}'s line crosses itself")
            polygons.append(points)

    if regions_ok:
        region_names: dict[str, str] = {}
        for j, region in enumerate(regions):
            label = f"region {j}"
            if not isinstance(region, dict):
                problems.append(f"{label} must be an object")
                continue
            name = region.get("name")
            _check_name(problems, label, name)
            if isinstance(name, str) and name.strip():
                name = name.strip()
                if name in region_names:
                    problems.append(f"{label} and region {region_names[name]} have the same name")
                else:
                    region_names[name] = str(j)
            if lands_ok and region_members.get(j, 0) == 0:
                problems.append(f"{label} has no lands")

    sea_pairs: set[tuple[int, int]] = set()
    if not isinstance(sea, list):
        problems.append("sea must be a list")
    elif lands_ok:
        for k, route in enumerate(sea):
            if not isinstance(route, (list, tuple)) or len(route) != 2:
                problems.append(f"sea route {k} is not a pair of land numbers")
                continue
            a, b = route
            if not isinstance(a, int) or isinstance(a, bool) or not isinstance(b, int) or isinstance(b, bool):
                problems.append(f"sea route {k} is not a pair of land numbers")
                continue
            if not (0 <= a < len(lands)) or not (0 <= b < len(lands)):
                problems.append(f"sea route ({a}, {b}) references an unknown land")
                continue
            if a == b:
                problems.append(f"sea route ({a}, {b}) is a self-loop")
                continue
            sea_pairs.add((min(a, b), max(a, b)))

    if polygons and all(polygons):
        overlaps = 0
        for i in range(len(polygons)):
            for j in range(i + 1, len(polygons)):
                if overlaps < MAX_OVERLAPS and _overlaps(polygons[i], polygons[j]):
                    problems.append(f"lands {i} and {j} overlap")
                    overlaps += 1
        neighbours = border_neighbours(polygons)
        adjacency: dict[int, set[int]] = {i: set() for i in range(len(polygons))}
        for a, b in neighbours | sea_pairs:
            adjacency[a].add(b)
            adjacency[b].add(a)
        seen = {0}
        stack = [0]
        while stack:
            for other in adjacency[stack.pop()]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        if len(seen) < len(polygons):
            problems.append("the lands are not all connected")

    return problems


# -- building ---------------------------------------------------------------------------------

def world_from_map(data) -> WorldMap:
    """The world a drawn map describes. Every problem of ``check_map`` raises a ValueError."""
    problems = check_map(data)
    if problems:
        raise ValueError("; ".join(problems))
    lands = data["lands"]
    regions = data["regions"]
    polygons = [[(float(p[0]), float(p[1])) for p in land["polygon"]] for land in lands]
    polygons = [_dedupe(poly) for poly in polygons]
    edges = set(border_neighbours(polygons))
    sea_pairs = {(min(a, b), max(a, b)) for a, b in data.get("sea") or []}
    edges |= sea_pairs
    members: dict[int, int] = defaultdict(int)
    for land in lands:
        members[land["region"]] += 1
    territories = tuple(
        Territory(
            id=i,
            name=land["name"].strip(),
            region=land["region"],
            x=float(land["x"]),
            y=float(land["y"]),
            polygon=tuple(polygons[i]),
        )
        for i, land in enumerate(lands)
    )
    world_regions = tuple(
        Region(id=j, name=region["name"].strip(), bonus=region_bonus(members.get(j, 0)))
        for j, region in enumerate(regions)
    )
    world = WorldMap(
        name=data["name"].strip(),
        territories=territories,
        regions=world_regions,
        edges=tuple(sorted(edges)),
        sea_edges=tuple(sorted(sea_pairs & edges)),
        code="",
    )
    validate(world)
    return world


# -- the book ----------------------------------------------------------------------------------

class MapBook:
    """The maps somebody drew: one JSON file per map, safe random ids, atomic writes.

    At most ``MAX_MAPS`` maps of ``MAX_BYTES`` bytes each. A damaged file on disk
    is skipped at start, never fatal."""

    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.folder = os.fspath(folder)
        if not self.folder:
            raise ValueError("folder must not be empty")
        os.makedirs(self.folder, exist_ok=True)
        self._lock = threading.RLock()
        self._maps: dict[str, dict] = {}
        try:
            names = sorted(os.listdir(self.folder))
        except OSError:
            names = []
        for name in names:
            if not name.endswith(".json"):
                continue
            map_id = name[:-5]
            if not _ID_RE.fullmatch(map_id):
                continue
            try:
                with open(os.path.join(self.folder, name), encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            try:
                if check_map(data):
                    continue
            except Exception:  # whatever is in that file, the other maps stay usable
                continue
            self._maps[map_id] = data

    def __repr__(self) -> str:
        with self._lock:
            return f"MapBook({self.folder!r}, {len(self._maps)} maps)"

    def __len__(self) -> int:
        with self._lock:
            return len(self._maps)

    def save(self, data) -> str:
        """Store one map and return its id. Problems raise ValueError."""
        problems = check_map(data)
        if problems:
            raise ValueError("the map has problems: " + "; ".join(problems))
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise ValueError(f"the map is too large (at most {MAX_BYTES // 1024} KB)")
        stored = copy.deepcopy(data)
        with self._lock:
            if len(self._maps) >= MAX_MAPS:
                raise ValueError(f"the map book is full (at most {MAX_MAPS} maps)")
            map_id = secrets.token_hex(8)
            while map_id in self._maps:
                map_id = secrets.token_hex(8)
            self._write_atomic(map_id, text)  # only then is memory changed
            self._maps[map_id] = stored
        return map_id

    def _write_atomic(self, map_id: str, text: str) -> None:
        final = os.path.join(self.folder, map_id + ".json")
        tmp = f"{final}.tmp{secrets.token_hex(4)}"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, final)
        except BaseException:  # a full disk must not fill up with halves
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def list(self) -> list[dict]:
        """One summary per map: id, name and the sizes, sorted by name."""
        with self._lock:
            entries = [
                {"id": map_id, "name": str(data.get("name") or ""),
                 "lands": len(data.get("lands") or []), "regions": len(data.get("regions") or [])}
                for map_id, data in self._maps.items()
            ]
        return sorted(entries, key=lambda entry: (entry["name"], entry["id"]))

    def get(self, map_id) -> dict | None:
        """The map data (a copy), or None for an unknown id."""
        if not isinstance(map_id, str) or not _ID_RE.fullmatch(map_id):
            return None
        with self._lock:
            data = self._maps.get(map_id)
            return None if data is None else copy.deepcopy(data)

    def remove(self, map_id) -> None:
        """Forget a map. An unknown id raises KeyError."""
        if not isinstance(map_id, str) or not _ID_RE.fullmatch(map_id):
            raise KeyError(map_id)
        with self._lock:
            if map_id not in self._maps:
                raise KeyError(map_id)
            path = os.path.join(self.folder, map_id + ".json")
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            del self._maps[map_id]