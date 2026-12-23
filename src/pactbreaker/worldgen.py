"""Random world generation: Voronoi borders, regions, names and world codes.

Standard library only. Geometry is done by hand: each territory is the
Voronoi cell of its centre point, clipped by half-planes (one per
neighbour) and then clipped to the shape of its landmass. Playable
adjacency is read off the finished polygons, so a land edge always
means the two polygons share a whole edge segment. A few redundant
land edges are then removed to make coasts, mountains and choke
points; the removed pairs still touch geometrically but are not
playable neighbours.
"""

from __future__ import annotations

import base64
import json
import math
import random
import secrets
import zlib
from collections import deque
from typing import Any

from .model import Region, Settings, Territory, WorldMap

_SHAPES = ("continent", "islands", "ring", "two_fronts")
_EPS = 1e-9


# ---------------------------------------------------------------- geometry

def _signed_area(poly: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def _clean(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Drop duplicate and collinear vertices, make orientation CCW."""
    out: list[tuple[float, float]] = []
    for p in poly:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-9:
            out.append(p)
    while len(out) > 1 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= 1e-9:
        out.pop()
    changed = True
    while changed and len(out) > 3:
        changed = False
        for i in range(len(out)):
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
            if abs(cross) <= 1e-9 and dot > 0:
                del out[i]
                changed = True
                break
    if len(out) >= 3 and _signed_area(out) < 0:
        out.reverse()
    return out


def _snap(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
    snapped = [(round(x, 6), round(y, 6)) for x, y in poly]
    return _clean(snapped)


def _clip_halfplane(
    poly: list[tuple[float, float]], site: tuple[float, float], other: tuple[float, float]
) -> list[tuple[float, float]]:
    """Keep the side of the perpendicular bisector closer to ``site``."""
    if not poly:
        return []
    mx, my = (site[0] + other[0]) / 2.0, (site[1] + other[1]) / 2.0
    dx, dy = other[0] - site[0], other[1] - site[1]

    def value(p: tuple[float, float]) -> float:
        return (p[0] - mx) * dx + (p[1] - my) * dy

    out: list[tuple[float, float]] = []
    for i, cur in enumerate(poly):
        prev = poly[i - 1]
        vc, vp = value(cur), value(prev)
        if vc <= _EPS:
            if vp > _EPS:
                t = vp / (vp - vc)
                out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
            out.append(cur)
        elif vp <= _EPS:
            t = vp / (vp - vc)
            out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
    return out


def _clip_convex(poly: list[tuple[float, float]], clip: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Clip a polygon by a convex clip polygon (Sutherland-Hodgman)."""
    if not poly or not clip:
        return []
    ccw = _signed_area(clip) > 0
    for i, a in enumerate(clip):
        b = clip[(i + 1) % len(clip)]
        ex, ey = b[0] - a[0], b[1] - a[1]

        def inside(p: tuple[float, float], a: tuple[float, float] = a, ex: float = ex, ey: float = ey) -> float:
            cross = ex * (p[1] - a[1]) - ey * (p[0] - a[0])
            return cross if ccw else -cross

        out: list[tuple[float, float]] = []
        for j, cur in enumerate(poly):
            prev = poly[j - 1]
            ic, ip = inside(cur), inside(prev)
            if ic >= -_EPS:
                if ip < -_EPS:
                    t = ip / (ip - ic)
                    out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
                out.append(cur)
            elif ip >= -_EPS:
                t = ip / (ip - ic)
                out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
        poly = out
        if not poly:
            break
    return poly


def _point_in_convex(p: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    if not poly:
        return False
    ccw = _signed_area(poly) > 0
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        if ccw and cross < -1e-7:
            return False
        if not ccw and cross > 1e-7:
            return False
    return True


def _centroid(poly: list[tuple[float, float]]) -> tuple[float, float]:
    area = _signed_area(poly)
    if abs(area) < _EPS:
        return (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))
    cx = cy = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        cross = x1 * y2 - x2 * y1
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    return (cx / (6.0 * area), cy / (6.0 * area))


def _seg_intersection(
    p: tuple[float, float], q: tuple[float, float], r: tuple[float, float], s: tuple[float, float]
) -> tuple[float, float, float] | None:
    """Return (point, t along pq, u along rs) for a proper crossing, else None."""
    d1x, d1y = q[0] - p[0], q[1] - p[1]
    d2x, d2y = s[0] - r[0], s[1] - r[1]
    denom = d1x * d2y - d1y * d2x
    if abs(denom) < 1e-12:
        return None
    t = ((r[0] - p[0]) * d2y - (r[1] - p[1]) * d2x) / denom
    u = ((r[0] - p[0]) * d1y - (r[1] - p[1]) * d1x) / denom
    if -1e-9 <= t <= 1.0 + 1e-9 and -1e-9 <= u <= 1.0 + 1e-9:
        t = min(1.0, max(0.0, t))
        return ((p[0] + t * d1x, p[1] + t * d1y), t, u)
    return None



def _polyline_mid(pts):
    total=sum(math.hypot(pts[j+1][0]-pts[j][0], pts[j+1][1]-pts[j][1]) for j in range(len(pts)-1))
    if total <= _EPS:
        return pts[0]
    target=total/2.0; acc=0.0
    for j in range(len(pts)-1):
        seg=math.hypot(pts[j+1][0]-pts[j][0], pts[j+1][1]-pts[j][1])
        if acc+seg >= target:
            f=(target-acc)/seg if seg else 0.0
            return (pts[j][0]+f*(pts[j+1][0]-pts[j][0]), pts[j][1]+f*(pts[j+1][1]-pts[j][1]))
        acc+=seg
    return pts[-1]


def _cut_convex_obstacle(subject, obstacle):
    """Return convex ``subject`` minus convex ``obstacle``.

    Partial overlap gives a simple (possibly concave) polygon. A fully
    contained obstacle would leave a hole, which one territory polygon
    cannot represent; ring cells never contain the whole inner ring, so
    that case returns the subject unchanged and generation retries.
    """
    # Find all crossings, keyed by a hit id, in both perimeter orders.
    raw=[]
    for si in range(len(subject)):
        for oi in range(len(obstacle)):
            hit = _seg_intersection(
                subject[si], subject[(si + 1) % len(subject)],
                obstacle[oi], obstacle[(oi + 1) % len(obstacle)],
            )
            if hit is not None:
                raw.append((hit[0], si, hit[1], oi, hit[2]))
    if not raw:
        if _point_in_convex(_centroid(subject), obstacle):
            return []
        if _point_in_convex(_centroid(obstacle), subject):
            return list(subject)
        return list(subject)
    # De-duplicate hits at shared vertices.
    hits=[]  # (point, subject_edge, t, obstacle_edge, u)
    for h in raw:
        if any(math.hypot(h[0][0]-o[0][0], h[0][1]-o[0][1])<1e-7 for o in hits):
            continue
        hits.append(h)
    if len(hits) < 2 or len(hits) % 2 != 0:
        return list(subject)
    # Perimeter walks: ("v", vertex) or ("h", hit_index).
    def build_walk(poly, which):
        out=[]
        for ei in range(len(poly)):
            out.append(("v", poly[ei]))
            edge_hits=[]
            for hi,h in enumerate(hits):
                if (h[1] if which==0 else h[3]) == ei:
                    param = h[2] if which==0 else h[4]
                    if param < 1.0-1e-9:  # param==1 is the next vertex, already present
                        edge_hits.append((param, hi))
            for _param, hi in sorted(edge_hits):
                out.append(("h", hi))
        return out
    subj_walk=build_walk(subject,0)
    obs_walk=build_walk(obstacle,1)
    subj_idx={hi:i for i,(kind,hi) in enumerate(subj_walk) if kind=="h"}
    obs_idx={hi:i for i,(kind,hi) in enumerate(obs_walk) if kind=="h"}
    if len(subj_idx)!=len(hits) or len(obs_idx)!=len(hits):
        return list(subject)
    hit_order=sorted(subj_idx, key=lambda hi: subj_idx[hi])
    result=[]
    for k,hi in enumerate(hit_order):
        nxt=hit_order[(k+1)%len(hit_order)]
        # Subject interval hi -> nxt (exclusive of nxt).
        s0=subj_idx[hi]; s1=subj_idx[nxt]
        interval=[]
        j=(s0+1)%len(subj_walk)
        while j!=s1:
            interval.append(subj_walk[j][1])
            j=(j+1)%len(subj_walk)
        pts=[hits[hi][0]]+interval+[hits[nxt][0]]
        if not _point_in_convex(_polyline_mid(pts), obstacle):
            result.append(hits[hi][0])
            result.extend(interval)
            continue
        # Interval is inside the obstacle: take the obstacle arc between
        # the hits whose midpoint lies inside the subject.
        o0=obs_idx[hi]; o1=obs_idx[nxt]
        fwd=[]
        j=(o0+1)%len(obs_walk)
        while j!=o1:
            fwd.append(obs_walk[j][1]); j=(j+1)%len(obs_walk)
        rev=[]
        j=(o0-1)%len(obs_walk)
        while j!=o1:
            rev.append(obs_walk[j][1]); j=(j-1)%len(obs_walk)
        fwd_pts=[hits[hi][0]]+fwd+[hits[nxt][0]]
        rev_pts=[hits[hi][0]]+rev+[hits[nxt][0]]
        arc = fwd if _point_in_convex(_polyline_mid(fwd_pts), subject) else rev
        result.append(hits[hi][0])
        result.extend(arc)
    return _clean(result)


def _regular(radius: float, cx: float = 500.0, cy: float = 500.0, sides: int = 48) -> list[tuple[float, float]]:
    return [
        (cx + radius * math.cos(2.0 * math.pi * i / sides), cy + radius * math.sin(2.0 * math.pi * i / sides))
        for i in range(sides)
    ]


# ---------------------------------------------------------------- shapes

class _Blob:
    __slots__ = ("cx", "cy", "rx", "ry", "rot")

    def __init__(self, cx: float, cy: float, rx: float, ry: float, rot: float = 0.0):
        self.cx, self.cy, self.rx, self.ry, self.rot = cx, cy, rx, ry, rot

    @property
    def extent(self) -> float:
        """Largest reach from the centre in any direction."""
        return max(self.rx, self.ry)

    def inside(self, x: float, y: float, scale: float = 1.0) -> bool:
        dx, dy = x - self.cx, y - self.cy
        c, s = math.cos(-self.rot), math.sin(-self.rot)
        lx, ly = dx * c - dy * s, dx * s + dy * c
        return (lx / (self.rx * scale)) ** 2 + (ly / (self.ry * scale)) ** 2 <= 1.0

    def polygon(self) -> list[tuple[float, float]]:
        pts: list[tuple[float, float]] = []
        for i in range(28):
            a = 2.0 * math.pi * i / 28
            lx, ly = self.rx * math.cos(a), self.ry * math.sin(a)
            c, s = math.cos(self.rot), math.sin(self.rot)
            pts.append((self.cx + lx * c - ly * s, self.cy + lx * s + ly * c))
        return pts


def _grid_in_blob(blob: _Blob, count: int, rng: random.Random) -> list[tuple[float, float]]:
    step = math.sqrt(math.pi * blob.rx * blob.ry / max(1, count)) * 1.12
    while True:
        cand: list[tuple[float, float]] = []
        ix = int(math.floor((-blob.extent - 10) / step)) - 1
        while True:
            x = blob.cx + (ix + 0.5) * step
            if x > blob.cx + blob.extent + 10:
                break
            iy = int(math.floor((-blob.extent - 10) / step)) - 1
            while True:
                y = blob.cy + (iy + 0.5) * step
                if y > blob.cy + blob.extent + 10:
                    break
                if blob.inside(x, y, 0.90):
                    cand.append((x, y))
                iy += 1
            ix += 1
        if len(cand) >= count:
            # Greedy maximin: spread the picks over the blob instead of
            # taking a shuffled prefix, which can cluster at the edge.
            rng.shuffle(cand)
            chosen = [cand[0]]
            pool = cand[1:]
            while len(chosen) < count and pool:
                nxt = max(pool, key=lambda c: (min(math.hypot(c[0] - q[0], c[1] - q[1]) for q in chosen), rng.random()))
                chosen.append(nxt)
                pool.remove(nxt)
            break
        step *= 0.85
        if step < 8:
            chosen = cand
            break
    pts: list[tuple[float, float]] = []
    for x, y in chosen:
        placed = None
        for attempt in range(6):
            scale = 0.25 * step * (0.6 ** attempt)
            nx, ny = x + rng.uniform(-scale, scale), y + rng.uniform(-scale, scale)
            if not blob.inside(nx, ny, 0.985):
                continue
            if all(math.hypot(nx - px, ny - py) >= 0.48 * step for px, py in pts):
                placed = (nx, ny)
                break
        pts.append(placed if placed is not None else (x, y))
    return pts


def _make_blobs(
    shape: str, n: int, rng: random.Random,
) -> tuple[list[tuple[float, float]], list[_Blob], list[int], tuple[float, float] | None]:
    """Return (points, blobs, blob_index_per_point, ring (r_in, r_out) or None)."""
    if shape == "continent":
        blob = _Blob(500.0, 500.0, rng.uniform(370.0, 450.0), rng.uniform(280.0, 420.0),
                       rng.uniform(-0.6, 0.6))
        return _grid_in_blob(blob, n, rng), [blob], [0] * n, None
    if shape == "two_fronts":
        left = _Blob(
            rng.uniform(240.0, 255.0), rng.uniform(465.0, 535.0),
            rng.uniform(200.0, 235.0), rng.uniform(290.0, 360.0),
            rng.uniform(-0.25, 0.25),
        )
        right = _Blob(
            rng.uniform(745.0, 760.0), rng.uniform(465.0, 535.0),
            rng.uniform(200.0, 235.0), rng.uniform(290.0, 360.0),
            rng.uniform(-0.25, 0.25),
        )
        left_count = max(3, min(n - 3, int(round(n * rng.uniform(0.35, 0.65)))))
        pts = _grid_in_blob(left, left_count, rng) + _grid_in_blob(right, n - left_count, rng)
        return pts, [left, right], [0] * left_count + [1] * (n - left_count), None
    if shape == "islands":
        k = min(6, max(3, n // 6))
        blobs: list[_Blob] = []
        for _ in range(400):
            if len(blobs) >= k:
                break
            # Islands differ clearly: wide range of sizes and elongations.
            rx, ry = rng.uniform(115.0, 165.0), rng.uniform(100.0, 155.0)
            extent = max(rx, ry)
            cand = _Blob(
                rng.uniform(extent + 25.0, 975.0 - extent), rng.uniform(extent + 25.0, 975.0 - extent),
                rx, ry, rng.uniform(-0.7, 0.7),
            )
            if all(math.hypot(cand.cx - b.cx, cand.cy - b.cy) > cand.extent + b.extent + 60.0 for b in blobs):
                blobs.append(cand)
        while len(blobs) < k:  # shrink and retry; the box is generous
            cand = _Blob(
                rng.uniform(180.0, 820.0), rng.uniform(180.0, 820.0),
                rng.uniform(95.0, 125.0), rng.uniform(90.0, 115.0),
            )
            if all(math.hypot(cand.cx - b.cx, cand.cy - b.cy) > cand.extent + b.extent + 55.0 for b in blobs):
                blobs.append(cand)
            else:
                blobs = []
        if len(blobs) < k:
            blobs = [
                _Blob(240.0 + 280.0 * (i % 3), 230.0 + 270.0 * (i // 3), 120.0, 110.0) for i in range(k)
            ]
        # Land counts per island differ by at most 2, so a single-island
        # region layout can still be fair. Islands differ in form (size
        # range, elongation, orientation) instead.
        counts = [n // k] * k
        for i in rng.sample(range(k), n - (n // k) * k):
            counts[i] += 1
        if rng.random() < 0.7:
            donor = rng.choice([i for i, c in enumerate(counts) if c == max(counts)])
            counts[donor] -= 1
            counts[rng.randrange(k)] += 1
        pts: list[tuple[float, float]] = []
        assign: list[int] = []
        for bi, (blob, cnt) in enumerate(zip(blobs, counts)):
            pts.extend(_grid_in_blob(blob, cnt, rng))
            assign.extend([bi] * cnt)
        # _grid_in_blob may return fewer points if the box was too small;
        # pad by shrinking the blob search (should not happen in practice).
        if len(pts) != n:
            pts = _grid_in_blob(_Blob(500.0, 500.0, 430.0, 400.0), n, rng)
            return pts, [_Blob(500.0, 500.0, 430.0, 400.0)], [0] * n, None
        return pts, blobs, assign, None
    # ring
    r_out = rng.uniform(430.0, 458.0)
    width = min(300.0, max(140.0, 130.0 + 1.7 * (n - 12)))
    r_in = r_out - width
    pts = []
    for i in range(n):
        angle = 2.0 * math.pi * i / n + rng.uniform(-0.24, 0.24) * (2.0 * math.pi / n)
        radius = (r_in + r_out) / 2.0 + rng.uniform(-0.20, 0.20) * width
        pts.append((500.0 + radius * math.cos(angle), 500.0 + radius * math.sin(angle)))
    return pts, [], [], (r_in, r_out)


def _clip_cell(
    cell: list[tuple[float, float]],
    shape: str,
    blob: _Blob | None,
    ring: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    if shape == "ring":
        assert ring is not None
        r_in, r_out = ring
        cell = _clip_convex(cell, _regular(r_out))
        cell = _cut_convex_obstacle(cell, _regular(r_in))
        return cell
    assert blob is not None
    return _clip_convex(cell, blob.polygon())


def _make_polygons(
    points: list[tuple[float, float]], shape: str, blobs: list[_Blob], assign: list[int],
    ring: tuple[float, float] | None,
) -> list[list[tuple[float, float]]]:
    polys: list[list[tuple[float, float]]] = []
    for i, site in enumerate(points):
        if shape == "ring":
            cell = _regular(ring[1]) if ring else []
        else:
            cell = blobs[assign[i]].polygon()
        for j, other in enumerate(points):
            if i != j:
                cell = _clip_halfplane(cell, site, other)
                if not cell:
                    break
        cell = _clip_cell(cell, shape, blobs[assign[i]] if blobs else None, ring)
        polys.append(_snap(cell))
    return polys


def _lloyd(
    points: list[tuple[float, float]], shape: str, blobs: list[_Blob], assign: list[int],
    ring: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    polys = _make_polygons(points, shape, blobs, assign, ring)
    moved: list[tuple[float, float]] = []
    for i, (site, poly) in enumerate(zip(points, polys)):
        if len(poly) < 3 or abs(_signed_area(poly)) < 1e-6:
            moved.append(site)
            continue
        cx, cy = _centroid(poly)
        new = (site[0] + 0.6 * (cx - site[0]), site[1] + 0.6 * (cy - site[1]))
        if shape == "ring" and ring is not None:
            d = math.hypot(new[0] - 500.0, new[1] - 500.0)
            ok = ring[0] + 10.0 <= d <= ring[1] - 10.0
        elif blobs:
            ok = blobs[assign[i]].inside(new[0], new[1], 0.97)
        else:
            ok = False
        if ok and all(
            j == i or math.hypot(new[0] - points[j][0], new[1] - points[j][1]) >= 22.0
            for j in range(len(points))
        ):
            moved.append(new)
        else:
            moved.append(site)
    return moved


def _shared_segments(polys: list[list[tuple[float, float]]]) -> set[tuple[int, int]]:
    owners: dict[tuple[tuple[float, float], tuple[float, float]], list[int]] = {}
    for tid, poly in enumerate(polys):
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            if math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-4:
                continue
            key = (a, b) if a < b else (b, a)
            owners.setdefault(key, []).append(tid)
    edges: set[tuple[int, int]] = set()
    for tids in owners.values():
        uniq = sorted(set(tids))
        for x in range(len(uniq)):
            for y in range(x + 1, len(uniq)):
                edges.add((uniq[x], uniq[y]))
    return edges



def _point_in_polygon(p: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _is_simple(poly: list[tuple[float, float]]) -> bool:
    """True when no two non-adjacent polygon edges cross."""
    n = len(poly)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 1, n):
            if len({i, (i + 1) % n, j, (j + 1) % n}) < 4:
                continue
            c, d = poly[j], poly[(j + 1) % n]
            if (cross(c, d, a) > 0) != (cross(c, d, b) > 0) and (cross(a, b, c) > 0) != (cross(a, b, d) > 0):
                return False
    return True


def _jaggedify(
    polys: list[list[tuple[float, float]]], points: list[tuple[float, float]], rng: random.Random, shape: str
) -> list[list[tuple[float, float]]]:
    """Replace straight edges by jagged polylines, identically on both sides.

    Inner borders are replaced once per unique segment, so neighbouring
    territories share the exact same polyline. Coast edges are grouped
    into chains along each polygon and subdivided by arc length, with
    signed offsets (headlands outward, bays inward) tapered to zero at
    the chain ends. A coast offset is capped by the distance from the
    territory centre to the chain, so the centre stays inside and the
    new line stays on the centre's side of the old coast. The result
    stays a graph over the old line, hence simple; over-long results
    fall back to the original polygon.
    """
    owners: dict[tuple[tuple[float, float], tuple[float, float]], list[int]] = {}
    for tid, poly in enumerate(polys):
        for i in range(len(poly)):
            key = tuple(sorted((poly[i], poly[(i + 1) % len(poly)])))
            owners.setdefault(key, []).append(tid)
    insertions: dict[tuple[int, int], list[tuple[float, float]]] = {}

    # Inner borders: one shared jagged line per segment.
    for key in sorted(owners):
        tids = sorted(set(owners[key]))
        if len(tids) != 2:
            continue
        a, b = key
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 45.0:
            continue
        nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
        amp = min(7.0, 0.07 * length)
        if length < 110.0:
            off = rng.choice([-1.0, 1.0]) * amp * rng.uniform(0.6, 1.0)
            line = [(a[0] + 0.5 * (b[0] - a[0]) + nx * off, a[1] + 0.5 * (b[1] - a[1]) + ny * off)]
        else:
            s = amp * rng.uniform(0.5, 1.0)
            line = [
                (a[0] + 0.25 * (b[0] - a[0]) + nx * s, a[1] + 0.25 * (b[1] - a[1]) + ny * s),
                (a[0] + 0.75 * (b[0] - a[0]) - nx * s, a[1] + 0.75 * (b[1] - a[1]) - ny * s),
            ]
        for tid in tids:
            poly = polys[tid]
            for i in range(len(poly)):
                if {poly[i], poly[(i + 1) % len(poly)]} == {a, b}:
                    insertions[(tid, i)] = line if poly[i] == a else list(reversed(line))
                    break

    # Coasts: subdivide each chain of consecutive single-owner edges.
    coast_cap = 20.0 if shape == "ring" else 26.0
    for tid, poly in enumerate(polys):
        n = len(poly)
        is_coast = [
            len(set(owners[tuple(sorted((poly[i], poly[(i + 1) % n])))])) == 1 for i in range(n)
        ]
        if not any(is_coast) or all(is_coast):
            continue
        start = next(i for i, c in enumerate(is_coast) if not c)
        order = [(start + k) % n for k in range(n)]
        chains: list[list[int]] = []
        current: list[int] = []
        for i in order:
            if is_coast[i]:
                current.append(i)
            elif current:
                chains.append(current)
                current = []
        if current:
            chains.append(current)
        site = points[tid]
        for chain in chains:
            verts = [poly[chain[0]]] + [poly[(i + 1) % n] for i in chain]
            seg_lens = [math.hypot(verts[j + 1][0] - verts[j][0], verts[j + 1][1] - verts[j][1]) for j in range(len(chain))]
            total = sum(seg_lens)
            if total < 24.0:
                continue
            min_dist = min(
                abs((verts[j + 1][0] - verts[j][0]) * (site[1] - verts[j][1])
                     - (verts[j + 1][1] - verts[j][1]) * (site[0] - verts[j][0])) / seg_lens[j]
                for j in range(len(chain)) if seg_lens[j] > 0
            )
            amp = min(coast_cap, 0.42 * min_dist, 0.30 * total)
            if amp < 2.0:
                continue
            humps = max(1, round(total / 70.0))
            phase = rng.uniform(0.0, 2.0 * math.pi)
            # Walk the chain, inserting a point every ~24 units.
            target = 24.0
            acc = 0.0
            for j, seg in enumerate(seg_lens):
                while acc + seg >= target and target < total - 1.0:
                    f = (target - acc) / seg
                    base = (verts[j][0] + f * (verts[j + 1][0] - verts[j][0]),
                            verts[j][1] + f * (verts[j + 1][1] - verts[j][1]))
                    u = target / total
                    envelope = math.sin(math.pi * u) ** 0.5
                    off = amp * envelope * math.sin(2.0 * math.pi * humps * u + phase)
                    dx, dy = verts[j + 1][0] - verts[j][0], verts[j + 1][1] - verts[j][1]
                    nx, ny = -dy / seg, dx / seg
                    if nx * (base[0] - site[0]) + ny * (base[1] - site[1]) < 0:
                        nx, ny = -nx, -ny
                    insertions.setdefault((tid, chain[j]), []).append(
                        (base[0] + nx * off, base[1] + ny * off)
                    )
                    target += 24.0
                acc += seg

    out: list[list[tuple[float, float]]] = []
    for tid, poly in enumerate(polys):
        rebuilt: list[tuple[float, float]] = []
        for i in range(len(poly)):
            rebuilt.append(poly[i])
            rebuilt.extend(insertions.get((tid, i), []))
        rebuilt = _snap(rebuilt)
        out.append(rebuilt if 3 <= len(rebuilt) <= 60 else poly)
    return out

# ---------------------------------------------------------------- graph

def _adjacency(n: int, edges: set[tuple[int, int]] | list[tuple[int, int]]) -> list[set[int]]:
    adj: list[set[int]] = [set() for _ in range(n)]
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    return adj


def _connected(n: int, adj: list[set[int]]) -> bool:
    if n == 0:
        return False
    seen = {0}
    dq = deque([0])
    while dq:
        v = dq.popleft()
        for w in adj[v]:
            if w not in seen:
                seen.add(w)
                dq.append(w)
    return len(seen) == n


def _distances(n: int, adj: list[set[int]], src: int) -> list[int]:
    dist = [-1] * n
    dist[src] = 0
    dq = deque([src])
    while dq:
        v = dq.popleft()
        for w in sorted(adj[v]):
            if dist[w] < 0:
                dist[w] = dist[v] + 1
                dq.append(w)
    return dist


def _is_bridge(n: int, adj: list[set[int]], edge: tuple[int, int]) -> bool:
    a, b = edge
    adj[a].discard(b)
    adj[b].discard(a)
    ok = _connected(n, adj)
    adj[a].add(b)
    adj[b].add(a)
    return not ok


def _make_sea_edges(
    n: int, points: list[tuple[float, float]], land: set[tuple[int, int]]
) -> tuple[set[tuple[int, int]], list[int]]:
    """Sea routes between land components; returns (sea_edges, component ids)."""
    adj = _adjacency(n, land)
    comp = [-1] * n
    comps: list[list[int]] = []
    for start in range(n):
        if comp[start] >= 0:
            continue
        cid = len(comps)
        stack, members = [start], []
        comp[start] = cid
        while stack:
            v = stack.pop()
            members.append(v)
            for w in adj[v]:
                if comp[w] < 0:
                    comp[w] = cid
                    stack.append(w)
        comps.append(sorted(members))
    if len(comps) <= 1:
        return set(), comp
    cents = []
    for members in comps:
        cents.append(
            (
                sum(points[i][0] for i in members) / len(members),
                sum(points[i][1] for i in members) / len(members),
            )
        )
    gx = sum(c[0] for c in cents) / len(cents)
    gy = sum(c[1] for c in cents) / len(cents)
    order = sorted(range(len(comps)), key=lambda i: math.atan2(cents[i][1] - gy, cents[i][0] - gx))
    sea: set[tuple[int, int]] = set()

    def closest(c1: int, c2: int) -> tuple[int, int, float]:
        best: tuple[int, int, float] | None = None
        for a in comps[c1]:
            for b in comps[c2]:
                d = math.hypot(points[a][0] - points[b][0], points[a][1] - points[b][1])
                if best is None or d < best[2]:
                    best = (a, b, d)
        assert best is not None
        return best

    pairs = [(order[i], order[(i + 1) % len(order)]) for i in range(len(order))]
    if len(order) == 2:
        # One strait normally; add a second short route if one exists
        # that does not reuse the same pair of territories.
        c1, c2 = order[0], order[1]
        ranked = sorted(
            (
                math.hypot(points[a][0] - points[b][0], points[a][1] - points[b][1]),
                a,
                b,
            )
            for a in comps[c1]
            for b in comps[c2]
        )
        if ranked:
            a, b = ranked[0][1], ranked[0][2]
            sea.add((min(a, b), max(a, b)))
            for d, a, b in ranked[1:]:
                if d <= 1.35 * ranked[0][0] and {a, b} != {ranked[0][1], ranked[0][2]}:
                    sea.add((min(a, b), max(a, b)))
                    break
        return sea, comp
    for c1, c2 in pairs:
        a, b, _ = closest(c1, c2)
        sea.add((min(a, b), max(a, b)))
    return sea, comp


def _prune_edges(
    n: int, points: list[tuple[float, float]], land: set[tuple[int, int]], sea: set[tuple[int, int]], rng: random.Random
) -> set[tuple[int, int]]:
    """Remove redundant land edges; try to leave at least one bridge."""
    edges = set(land) | set(sea)

    def land_partition(candidate: set[tuple[int, int]]) -> tuple[tuple[int, ...], ...]:
        adj = _adjacency(n, candidate - set(sea))
        parts: list[tuple[int, ...]] = []
        seen: set[int] = set()
        for start in range(n):
            if start in seen:
                continue
            comp, stack = set(), [start]
            seen.add(start)
            while stack:
                v = stack.pop()
                comp.add(v)
                for w in adj[v]:
                    if w not in seen:
                        seen.add(w)
                        stack.append(w)
            parts.append(tuple(sorted(comp)))
        return tuple(sorted(parts))

    base_land_partition = land_partition(set(land))

    def usable(candidate: set[tuple[int, int]]) -> bool:
        adj = _adjacency(n, candidate)
        return (
            all(len(a) >= 2 for a in adj)
            and _connected(n, adj)
            and land_partition(candidate) == base_land_partition
        )

    def bridges(candidate: set[tuple[int, int]]) -> list[tuple[int, int]]:
        adj = _adjacency(n, candidate)
        return [e for e in sorted(candidate) if _is_bridge(n, adj, e)]

    def try_choke() -> bool:
        adj = _adjacency(n, edges)
        triangles: list[tuple[int, int, int]] = []
        for i in range(n):
            for j in sorted(adj[i]):
                if j <= i:
                    continue
                for k in sorted(adj[i] & adj[j]):
                    if k > j:
                        triangles.append((i, j, k))
        rng.shuffle(triangles)
        for tri in triangles:
            subset = set(tri)
            cut = sorted(e for e in edges if (e[0] in subset) != (e[1] in subset) and e in land)
            if not 2 <= len(cut) <= 6:
                continue
            keep = min(
                cut,
                key=lambda e: math.hypot(points[e[0]][0] - points[e[1]][0], points[e[0]][1] - points[e[1]][1]),
            )
            trial = set(edges)
            for e in cut:
                if e != keep:
                    trial.discard(e)
            if usable(trial) and keep in bridges(trial):
                edges.clear()
                edges.update(trial)
                return True
        return False

    try_choke()
    budget = max(1, n // 10)
    removed = 0
    order = sorted(
        land,
        key=lambda e: (-math.hypot(points[e[0]][0] - points[e[1]][0], points[e[0]][1] - points[e[1]][1]), rng.random()),
    )
    for e in order:
        if removed >= budget or e not in edges:
            continue
        trial = edges - {e}
        if usable(trial):
            edges = trial
            removed += 1
    if not bridges(edges):
        try_choke()
    return edges


def _assign_regions(
    n: int, n_regions: int, edges: set[tuple[int, int]], rng: random.Random, sea: set[tuple[int, int]] | None = None
) -> list[int]:
    """Connected regions, sizes as equal as possible.

    Seeds are spread by maximin graph distance, allocated per landmass
    in proportion to its size so a front or island does not end up with
    too few regions for its territories. Regions then grow one
    territory at a time, always the smallest region that has a frontier
    territory, so a region is never starved by a closer seed filling up.
    """
    sea = set(sea or ())
    adj = _adjacency(n, edges)
    all_dist = [_distances(n, adj, s) for s in range(n)]
    # Land components (sea routes excluded).
    land_adj = _adjacency(n, edges - sea)
    components: list[list[int]] = []
    seen_comp: set[int] = set()
    for start in range(n):
        if start in seen_comp:
            continue
        comp, stack = [], [start]
        seen_comp.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for w in land_adj[v]:
                if w not in seen_comp:
                    seen_comp.add(w)
                    stack.append(w)
        components.append(sorted(comp))
    seeds: list[int] = []
    if len(components) == 1:
        seeds = [rng.randrange(n)]
        while len(seeds) < n_regions:
            best_score, candidates = -1, []
            for v in range(n):
                if v in seeds:
                    continue
                score = min(all_dist[v][s] for s in seeds)
                if score > best_score:
                    best_score, candidates = score, [v]
                elif score == best_score:
                    candidates.append(v)
            seeds.append(rng.choice(candidates))
    else:
        # Largest-remainder quotas, at least one seed per landmass when
        # there are enough regions for it.
        raw = [n_regions * len(comp) / n for comp in components]
        quotas = [int(x) for x in raw]
        leftover = n_regions - sum(quotas)
        order = sorted(range(len(components)), key=lambda i: (-(raw[i] - quotas[i]), rng.random()))
        for i in order[:leftover]:
            quotas[i] += 1
        if n_regions >= len(components):
            for i in range(len(components)):
                if quotas[i] == 0:
                    donor = max(range(len(components)), key=lambda j: quotas[j])
                    quotas[donor] -= 1
                    quotas[i] = 1
        comp_order = list(range(len(components)))
        rng.shuffle(comp_order)
        for ci in comp_order:
            comp = components[ci]
            if quotas[ci] <= 0:
                continue
            local = [rng.choice(comp)]
            while len(local) < quotas[ci]:
                best_score, candidates = -1, []
                for v in comp:
                    if v in local:
                        continue
                    score = min(_distances(n, land_adj, v)[s] for s in local)
                    if score > best_score:
                        best_score, candidates = score, [v]
                    elif score == best_score:
                        candidates.append(v)
                local.append(rng.choice(candidates))
            seeds.extend(local)
    seeds = seeds[:n_regions]
    region_of = [-1] * n
    for si, s in enumerate(seeds):
        region_of[s] = si
    sizes = [1] * len(seeds)
    while any(v < 0 for v in region_of):
        best_si, best_frontier = -1, []
        for si in range(len(seeds)):
            frontier = sorted(
                w for w in range(n)
                if region_of[w] < 0 and any(region_of[u] == si for u in adj[w])
            )
            if frontier and (best_si < 0 or sizes[si] < sizes[best_si]):
                best_si, best_frontier = si, frontier
        if best_si < 0:  # unreachable on a connected graph; stay safe
            for v in range(n):
                if region_of[v] < 0:
                    region_of[v] = 0
                    sizes[0] += 1
            break
        # Prefer a frontier node opening into unassigned territory, so a
        # region is less likely to be enclosed by its neighbours early.
        pick = max(
            best_frontier,
            key=lambda w: (sum(1 for u in adj[w] if region_of[u] < 0), rng.random()),
        )
        region_of[pick] = best_si
        sizes[best_si] += 1
    # Regions without a seed (only when regions < landmasses) have no
    # entries above; remap by seed order is already consistent because
    # region_of holds indices into `seeds`, and len(seeds) == n_regions
    # whenever a component was seeded. If a component was unseeded the
    # growth above still assigns every node to a seeded region.
    return region_of


def _land_components(n: int, land_edges: set[tuple[int, int]]) -> list[list[int]]:
    adj = _adjacency(n, land_edges)
    components: list[list[int]] = []
    seen: set[int] = set()
    for start in range(n):
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            v = stack.pop()
            comp.append(v)
            for w in adj[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        components.append(sorted(comp))
    return components


def _assign_regions_by_component(
    n: int, n_regions: int, land_edges: set[tuple[int, int]], rng: random.Random
) -> list[int] | None:
    """Regions confined to one landmass, when the numbers allow it.

    Returns None when there are fewer regions than landmasses (some
    region would have to span the sea). Otherwise each landmass gets
    regions in proportion to its size (at least one each), assigned
    and balanced using land edges only.
    """
    components = _land_components(n, land_edges)
    if n_regions < len(components):
        return None
    # One region per landmass, then split the largest landmasses first
    # so average region sizes stay as equal as possible.
    quotas = [1] * len(components)
    while sum(quotas) < n_regions:
        quotas[max(range(len(components)), key=lambda i: len(components[i]) / quotas[i])] += 1
    region_of = [-1] * n
    offset = 0
    for comp, quota in zip(components, quotas):
        remap = {node: idx for idx, node in enumerate(comp)}
        local_edges = {
            (remap[a], remap[b]) for a, b in land_edges if a in remap and b in remap
        }
        local = _balance_regions(
            _assign_regions(len(comp), quota, local_edges, rng), quota, local_edges
        )
        for node, local_region in zip(comp, local):
            region_of[node] = offset + local_region
        offset += quota
    return region_of


def _balance_regions(region_of: list[int], n_regions: int, edges: set[tuple[int, int]]) -> list[int]:
    """Shift boundary territories toward smaller regions until balanced.

    Excess is pushed along a path of adjacent regions from the largest
    to the smallest, one boundary node at a time, never disconnecting
    the region it leaves. Sizes end within 1 of each other unless no
    boundary node can be moved without disconnecting its region.
    """
    n = len(region_of)
    adj = _adjacency(n, edges)

    def connected(members: set[int]) -> bool:
        if len(members) <= 1:
            return True
        seen = {next(iter(members))}
        dq = deque(seen)
        while dq:
            v = dq.popleft()
            for w in adj[v]:
                if w in members and w not in seen:
                    seen.add(w)
                    dq.append(w)
        return seen == members

    for _ in range(4 * n + 10):
        sizes = [region_of.count(r) for r in range(n_regions)]
        if max(sizes) - min(sizes) <= 1:
            break
        largest = max(range(n_regions), key=lambda r: sizes[r])
        smallest = min(range(n_regions), key=lambda r: sizes[r])
        radj: dict[int, set[int]] = {r: set() for r in range(n_regions)}
        for a, b in edges:
            radj[region_of[a]].add(region_of[b])
            radj[region_of[b]].add(region_of[a])
        prev: dict[int, int | None] = {largest: None}
        dq = deque([largest])
        while dq and smallest not in prev:
            v = dq.popleft()
            for w in sorted(radj[v]):
                if w not in prev:
                    prev[w] = v
                    dq.append(w)
        if smallest not in prev:
            break
        nxt = smallest
        while prev[nxt] != largest:
            nxt = prev[nxt]  # type: ignore[assignment]
        cands = [v for v in range(n) if region_of[v] == largest and any(region_of[u] == nxt for u in adj[v])]
        moved = False
        for v in sorted(cands, key=lambda v: -sum(1 for u in adj[v] if region_of[u] == nxt)):
            if connected({x for x in range(n) if region_of[x] == largest and x != v}):
                region_of[v] = nxt
                moved = True
                break
        if not moved:
            break
    return region_of


# ---------------------------------------------------------------- names

# Syllables are onset + vowel (+ coda), so a name built from 2 or 3 of
# them is sayable by construction: short, with vowel groups of one or
# two letters and consonant runs of at most two.
_ONSETS = (
    "", "b", "c", "d", "f", "g", "k", "l", "m", "n", "p", "r", "s", "t", "v", "z",
    "br", "cr", "dr", "gr", "pl", "tr", "ch", "sh", "th",
)
_VOWELS = ("a", "e", "i", "o", "u", "a", "e", "i", "o", "u", "ai", "au", "oi", "ea")
_CODAS = ("", "", "", "b", "d", "l", "m", "n", "r", "s", "t", "v", "k", "g", "th", "sh")


def _syllable(rng: random.Random) -> str:
    return rng.choice(_ONSETS) + rng.choice(_VOWELS) + rng.choice(_CODAS)


def _vowel_groups(name: str) -> int:
    groups = 0
    in_group = False
    for c in name.lower():
        if c in "aeiou":
            if not in_group:
                groups += 1
                in_group = True
        else:
            in_group = False
    return groups


def _pronounceable(name: str) -> bool:
    """2-3 syllables, at most 9 letters, no run of 3 consonants or vowels."""
    if not (4 <= len(name) <= 9) or not name.isalpha():
        return False
    if not 2 <= _vowel_groups(name) <= 3:
        return False
    run_cons = run_vow = 0
    for c in name.lower():
        if c in "aeiou":
            run_vow, run_cons = run_vow + 1, 0
        else:
            run_cons, run_vow = run_cons + 1, 0
        if run_cons >= 3 or run_vow >= 3:
            return False
    return True


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def _clearly_different(name: str, others) -> bool:
    """Distinct at a glance: different opening pair, edit distance > 2."""
    return all(name[:2] != other[:2] and _edit_distance(name, other) > 2 for other in others)


def _make_names(rng: random.Random, count: int, used: set[str]) -> list[str]:
    names: list[str] = []
    pool = list(used)
    for _ in range(4000):
        if len(names) >= count:
            break
        name = "".join(_syllable(rng) for _ in range(2 if rng.random() < 0.55 else 3)).capitalize()
        if _pronounceable(name) and _clearly_different(name, pool + names):
            names.append(name)
    if len(names) < count:  # extremely unlikely: try harder with new onsets
        for _ in range(20000):
            if len(names) >= count:
                break
            name = "".join(_syllable(rng) for _ in range(2 if rng.random() < 0.5 else 3)).capitalize()
            if _pronounceable(name) and _clearly_different(name, pool + names):
                names.append(name)
    if len(names) < count:
        raise RuntimeError("could not make enough pronounceable, distinct names")
    used.update(names)
    return names


_WORLD_TEMPLATES = (
    "{name} Lands", "The {name} Coast", "Kingdom of {name}", "The {name} Reach",
    "{name} Shores", "New {name}", "The Valley of {name}", "{name} Fields",
    "The {name} Haven", "Port {name}", "The {name} Isles", "{name} the Bold",
)


def _world_name(rng: random.Random, used: set[str]) -> str:
    base = _make_names(rng, 1, used)[0]
    return rng.choice(_WORLD_TEMPLATES).format(name=base)


# ---------------------------------------------------------------- codes

def encode(settings: Settings, seed: int) -> str:
    """Pack ``settings`` and ``seed`` into a shareable world code."""
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an int")
    defaults = Settings().to_dict()
    diff = {k: v for k, v in settings.to_dict().items() if defaults.get(k) != v}
    payload = json.dumps({"v": 1, "seed": seed, "settings": diff}, sort_keys=True, separators=(",", ":")).encode()
    return "PB1." + base64.urlsafe_b64encode(zlib.compress(payload, 9)).decode().rstrip("=")


def decode(code: str) -> tuple[Settings, int]:
    """Inverse of :func:`encode`; raises ValueError for any bad code."""
    if not isinstance(code, str) or not code.startswith("PB1."):
        raise ValueError("not a Pactbreaker world code")
    try:
        raw = base64.urlsafe_b64decode(code[4:].encode() + b"=" * (-len(code[4:]) % 4))
        decomp = zlib.decompressobj()
        inflated = decomp.decompress(raw, 20_000)  # a code comes from others: never unpack without a limit
        if not decomp.eof or decomp.unused_data:
            raise ValueError("trailing data after world code")
        payload = json.loads(inflated.decode())
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ValueError("unsupported world code")
        seed = payload["seed"]
        diff = payload["settings"]
        if isinstance(seed, bool) or not isinstance(seed, int) or not isinstance(diff, dict):
            raise ValueError("malformed world code")
        merged = Settings().to_dict()
        merged.update(diff)
        return Settings.from_dict(merged), seed
    except ValueError:
        raise
    except Exception as exc:  # bad base64 / zlib / JSON / unknown setting
        raise ValueError(f"bad world code: {exc}") from exc


# ---------------------------------------------------------------- generate

def _check_settings(settings: Settings) -> None:
    def is_int(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    if not is_int(settings.territories) or not 12 <= settings.territories <= 60:
        raise ValueError("territories must be an integer from 12 to 60")
    if not is_int(settings.players) or not 2 <= settings.players <= 6:
        raise ValueError("players must be an integer from 2 to 6")
    if not is_int(settings.regions) or not 1 <= settings.regions <= settings.territories:
        raise ValueError("regions must be an integer from 1 to territories")
    if settings.shape not in _SHAPES:
        raise ValueError(f"shape must be one of {', '.join(_SHAPES)}")


def _generate_once(settings: Settings, rng: random.Random) -> WorldMap:
    n = settings.territories
    points, blobs, assign, ring = _make_blobs(settings.shape, n, rng)
    points = _lloyd(points, settings.shape, blobs, assign, ring)
    polys = _make_polygons(points, settings.shape, blobs, assign, ring)
    polys = _jaggedify(polys, points, rng, settings.shape)
    land = _shared_segments(polys)
    sea, _comps = _make_sea_edges(n, points, land)
    edges = _prune_edges(n, points, land, sea, rng)
    def choose_regions() -> list[int]:
        # On islands, keep each region on one island whenever that can
        # also stay fair (region sizes within 2); otherwise regions may
        # span the sea, which the numbers then require.
        if settings.shape == "islands":
            single = _assign_regions_by_component(n, settings.regions, set(edges) - set(sea), rng)
            if single is not None:
                single_sizes = [single.count(r) for r in range(settings.regions)]
                if max(single_sizes) - min(single_sizes) <= 2:
                    return single
        return _balance_regions(
            _assign_regions(n, settings.regions, edges, rng, sea=sea), settings.regions, edges
        )

    region_of = choose_regions()
    for _ in range(6):
        sizes = [region_of.count(r) for r in range(settings.regions)]
        if max(sizes) - min(sizes) <= 1:
            break
        if settings.shape == "islands":
            candidate = choose_regions()
            if candidate == region_of:
                break
        else:
            candidate = _balance_regions(
                _assign_regions(n, settings.regions, edges, rng, sea=sea), settings.regions, edges
            )
        cand_sizes = [candidate.count(r) for r in range(settings.regions)]
        if max(cand_sizes) - min(cand_sizes) < max(sizes) - min(sizes):
            region_of, sizes = candidate, cand_sizes
    used: set[str] = set()
    territory_names = _make_names(rng, n, used)
    region_names = _make_names(rng, settings.regions, used)
    territories = tuple(
        Territory(
            id=i,
            name=territory_names[i],
            region=region_of[i],
            x=round(float(points[i][0]), 3),
            y=round(float(points[i][1]), 3),
            polygon=tuple(polys[i]),
        )
        for i in range(n)
    )
    regions = tuple(
        Region(id=i, name=region_names[i], bonus=(len([t for t in territories if t.region == i]) + 1) // 2)
        for i in range(settings.regions)
    )
    world = WorldMap(
        name=_world_name(rng, used),
        territories=territories,
        regions=regions,
        edges=tuple(sorted(edges)),
        sea_edges=tuple(sorted(sea)),
        code="",
    )
    return world


def _usable(world: WorldMap) -> bool:
    if len(world.territories) < 3:
        return False
    for t in world.territories:
        if len(t.polygon) < 3 or len(t.polygon) > 60 or abs(_signed_area(list(t.polygon))) <= 1e-6:
            return False
        if not _is_simple(list(t.polygon)) or not _point_in_polygon((t.x, t.y), list(t.polygon)):
            return False
        if not (-1.0 <= t.x <= 1001.0 and -1.0 <= t.y <= 1001.0):
            return False
        if any(not (0.0 <= vx <= 1000.0 and 0.0 <= vy <= 1000.0) for vx, vy in t.polygon):
            return False
    adj = _adjacency(len(world.territories), set(world.edges))
    if not _connected(len(world.territories), adj):
        return False
    if any(len(a) < 2 for a in adj):
        return False
    for region in range(len(world.regions)):
        members = [t.id for t in world.territories if t.region == region]
        if not members:
            return False
        seen = {members[0]}
        dq = deque([members[0]])
        while dq:
            v = dq.popleft()
            for w in adj[v]:
                if w in members and w not in seen:
                    seen.add(w)
                    dq.append(w)
        if seen != set(members):
            return False
    return True


def generate(settings: Settings, code: str | None = None) -> WorldMap:
    """Generate a deterministic map for ``settings``.

    With a ``code`` (from :func:`encode`) the seed is taken from the
    code and the passed settings are used, so the same settings and
    code always give the same map. With ``code=None`` a fresh seed is
    drawn and the resulting map carries its code in ``WorldMap.code``.
    """
    _check_settings(settings)
    if code is None:
        seed = secrets.randbits(63)
        world_code = encode(settings, seed)
    else:
        if not isinstance(code, str) or not code:
            raise ValueError("code must be a non-empty world code string")
        _decoded_settings, seed = decode(code)
        world_code = encode(settings, seed)
    last: WorldMap | None = None  # connected but less even: only used if no try is fair
    for attempt in range(12):
        rng = random.Random(seed + 7919 * attempt)
        world = _generate_once(settings, rng)
        usable = _usable(world)
        if last is None or usable:
            last = world
        if usable and fairness(world, settings.players)["ok"]:
            return WorldMap(
                name=world.name,
                territories=world.territories,
                regions=world.regions,
                edges=world.edges,
                sea_edges=world.sea_edges,
                code=world_code,
            )
    assert last is not None
    return WorldMap(
        name=last.name,
        territories=last.territories,
        regions=last.regions,
        edges=last.edges,
        sea_edges=last.sea_edges,
        code=world_code,
    )


# ---------------------------------------------------------------- fairness

def fairness(world: WorldMap, players: int) -> dict:
    """Structural fairness numbers for ``world`` with ``players`` seats.

    Returns a dict with numeric details, ``"ok"`` and ``"reasons"``.
    Malformed worlds give ``ok=False`` instead of raising.
    """
    reasons: list[str] = []
    info: dict[str, Any] = {"players": players, "reasons": reasons}
    try:
        territories = list(world.territories)
        n = len(territories)
        info.update({"territories": n, "regions": len(world.regions)})
        if not isinstance(players, int) or isinstance(players, bool) or not 2 <= players <= 6:
            reasons.append("players must be from 2 to 6")
        if not 12 <= n <= 60:
            reasons.append("territories must be from 12 to 60")
        if [t.id for t in territories] != list(range(n)):
            reasons.append("territory ids must be 0..n-1 in order")
        if len({t.name for t in territories}) != n:
            reasons.append("territory names are not unique")
        if len({r.name for r in world.regions}) != len(world.regions):
            reasons.append("region names are not unique")
        # edges
        edges = [tuple(e) for e in world.edges]
        sea = [tuple(e) for e in world.sea_edges]
        info.update({"edges": len(edges), "sea_edges": len(sea), "land_edges": len(edges) - len(sea)})
        if (
            edges != sorted(edges)
            or len(set(edges)) != len(edges)
            or any(a >= b or not (0 <= a < n and 0 <= b < n) for a, b in edges)
        ):
            reasons.append("edges must be sorted, unique, a<b, in range")
        if any(e not in set(edges) for e in sea):
            reasons.append("sea_edges must be part of edges")
        adj = _adjacency(n, set(edges)) if n else []
        degrees = [len(a) for a in adj] if n else []
        info.update(
            {
                "min_degree": min(degrees) if degrees else 0,
                "max_degree": max(degrees) if degrees else 0,
                "average_degree": (sum(degrees) / n) if n else 0.0,
                "connected": bool(n and _connected(n, adj)),
            }
        )
        if n and not _connected(n, adj):
            reasons.append("territory graph is not connected")
        if degrees and min(degrees) < 2:
            reasons.append("a territory has fewer than 2 neighbours")
        # regions
        region_sizes: list[int] = []
        region_connected = True
        for r in world.regions:
            members = [t.id for t in territories if t.region == r.id]
            region_sizes.append(len(members))
            if not members:
                region_connected = False
                reasons.append(f"region {r.id} is empty")
            else:
                seen = {members[0]}
                dq = deque([members[0]])
                while dq:
                    v = dq.popleft()
                    for w in adj[v]:
                        if w in members and w not in seen:
                            seen.add(w)
                            dq.append(w)
                if seen != set(members):
                    region_connected = False
                    reasons.append(f"region {r.id} is not connected")
        info.update(
            {
                "region_sizes": region_sizes,
                "min_region_size": min(region_sizes) if region_sizes else 0,
                "max_region_size": max(region_sizes) if region_sizes else 0,
                "region_connected": region_connected,
            }
        )
        if region_sizes and max(region_sizes) - min(region_sizes) > 2:
            reasons.append("region sizes differ by more than 2")
        if any(t.region < 0 or t.region >= len(world.regions) for t in territories):
            reasons.append("a territory names an unknown region")
        # polygons
        areas: list[float] = []
        polys_ok = True
        for t in territories:
            if len(t.polygon) < 3 or abs(_signed_area(list(t.polygon))) <= 1e-6:
                polys_ok = False
                reasons.append(f"territory {t.id} has an invalid polygon")
                continue
            if not (-1.0 <= t.x <= 1001.0 and -1.0 <= t.y <= 1001.0):
                polys_ok = False
                reasons.append(f"territory {t.id} centre is outside 0..1000")
            areas.append(abs(_signed_area(list(t.polygon))))
        if areas:
            info.update(
                {
                    "min_polygon_area": min(areas),
                    "max_polygon_area": max(areas),
                    "area_ratio": max(areas) / min(areas) if min(areas) else float("inf"),
                }
            )
            if max(areas) / min(areas) > 6.0 if min(areas) else True:
                reasons.append("polygon areas differ by more than a factor of 6")
        # land edges must be shared polygon edges
        try:
            shared = _shared_segments([list(t.polygon) for t in territories])
            land_set = set(edges) - set(sea)
            if land_set and not land_set <= shared:
                reasons.append("a land edge does not share a polygon edge")
        except Exception:
            polys_ok = False
        info["polygons_ok"] = polys_ok
        # bridges (choke points) are reported, not required
        if n and adj:
            info["bridges"] = sum(1 for e in sorted(set(edges)) if _is_bridge(n, adj, e))
            info["has_choke_point"] = info["bridges"] > 0
        else:
            info["bridges"] = 0
            info["has_choke_point"] = False
        # dealing territories evenly
        if isinstance(players, int) and not isinstance(players, bool) and players > 0 and n:
            info.update(
                {
                    "min_per_player": n // players,
                    "max_per_player": -(-n // players),
                }
            )
            if n // players < 3:
                reasons.append("fewer than 3 territories per player")
        else:
            info.update({"min_per_player": 0, "max_per_player": 0})
        info["ok"] = not reasons
        return info
    except Exception as exc:  # never crash on a malformed world
        reasons.append(f"unreadable world: {exc}")
        info["ok"] = False
        return info
