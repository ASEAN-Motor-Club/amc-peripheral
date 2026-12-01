"""Road distance on Motor Town's own road network.

The game's road splines are extracted from the client PAK (see the racecam
work) into ``data/roads.json``: 497 ``MotorTownRoad`` actors, each a list of
control points with arrive/leave tangents in UE centimetres.

This module resamples every spline (Hermite, 5 m), stitches road ends to the
nearest point on another road, and answers "how far is A from B **by road**"
with Dijkstra. Straight-line distance is reported alongside, because the two
differ by 1.5x-3x on Jeju's mountain loops.

Sanity anchors (from the public wiki's distance list):
    Biyang -> Gapa            ~5 km   (computed 5.45)
    Gangjung -> Oji Drilling  ~20 km  (computed 19.29)
"""

from __future__ import annotations

import difflib
import heapq
import json
import math
import os
import re

DATA_DIR = os.path.join(os.path.dirname(__file__), "road_network")
ROADS_PATH = os.path.join(DATA_DIR, "roads.json")
PLACES_PATH = os.path.join(DATA_DIR, "places.json")

SAMPLE_CM = 500.0  # resample step along a spline (5 m)
STITCH_CM = 30000.0  # max gap bridged between two road ends (300 m)

_graph: dict | None = None
_places: list[dict] | None = None


# --------------------------------------------------------------------- graph
def _hermite(p0: dict, p1: dict, step: float) -> list[tuple[float, float]]:
    """Sample one UE spline segment through its control points + tangents."""
    x0, y0, x1, y1 = p0["x"], p0["y"], p1["x"], p1["y"]
    a = p0.get("leave") or (0, 0, 0)
    b = p1.get("arrive") or (0, 0, 0)
    n = max(1, int(math.dist((x0, y0), (x1, y1)) / step))
    out = []
    for i in range(n):
        t = i / n
        h00 = 2 * t**3 - 3 * t**2 + 1
        h10 = t**3 - 2 * t**2 + t
        h01 = -2 * t**3 + 3 * t**2
        h11 = t**3 - t**2
        out.append(
            (
                h00 * x0 + h10 * a[0] + h01 * x1 + h11 * b[0],
                h00 * y0 + h10 * a[1] + h01 * y1 + h11 * b[1],
            )
        )
    return out


def build_graph() -> dict:
    """Build the routable graph. ~1 s / ~55 MB; call once per process."""
    roads = json.load(open(ROADS_PATH))
    pts: list[tuple[float, float]] = []
    road_of: list[int] = []
    adj: dict[int, list[tuple[int, float]]] = {}

    def link(i: int, j: int, w: float) -> None:
        adj.setdefault(i, []).append((j, w))
        adj.setdefault(j, []).append((i, w))

    idx_by_road: list[list[int]] = []
    for rid, road in enumerate(roads):
        cp = road["points"]
        if len(cp) < 2:
            continue
        line: list[tuple[float, float]] = []
        for a, b in zip(cp, cp[1:]):
            line.extend(_hermite(a, b, SAMPLE_CM))
        line.append((cp[-1]["x"], cp[-1]["y"]))

        idx = []
        for x, y in line:
            idx.append(len(pts))
            pts.append((x, y))
            road_of.append(rid)
        for a, b in zip(idx, idx[1:]):
            link(a, b, math.dist(pts[a], pts[b]))
        idx_by_road.append(idx)

    cell = 5000.0
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (x, y) in enumerate(pts):
        grid.setdefault((int(x // cell), int(y // cell)), []).append(i)
    ring = int(STITCH_CM // cell) + 1

    for rid, idx in enumerate(idx_by_road):
        for i in (idx[0], idx[-1]):
            x, y = pts[i]
            cx, cy = int(x // cell), int(y // cell)
            best, best_d = None, STITCH_CM
            for dx in range(-ring, ring + 1):
                for dy in range(-ring, ring + 1):
                    for j in grid.get((cx + dx, cy + dy), ()):
                        if j == i or road_of[j] == rid:
                            continue
                        d = math.dist((x, y), pts[j])
                        if d < best_d:
                            best, best_d = j, d
            if best is not None:
                link(i, best, best_d)

    return {"pts": pts, "adj": adj, "grid": grid, "cell": cell}


def graph() -> dict:
    global _graph
    if _graph is None:
        _graph = build_graph()
    return _graph


# ------------------------------------------------------------------- places
def places() -> list[dict]:
    global _places
    if _places is None:
        _places = json.load(open(PLACES_PATH))
    return _places


def search_names(query: str, limit: int = 25) -> list[str]:
    """Name autocomplete: prefix > substring > fuzzy."""
    q = (query or "").strip().lower()
    names = sorted({p["n"] for p in places()})
    if not q:
        return names[:limit]
    starts = [n for n in names if n.lower().startswith(q)]
    subs = [n for n in names if q in n.lower() and n not in starts]
    fuzzy = [
        n
        for n in difflib.get_close_matches(query, names, n=limit, cutoff=0.6)
        if n not in starts and n not in subs
    ]
    if not (starts or subs or fuzzy):
        # nothing close: still offer *something* so the user can rephrase
        fuzzy = difflib.get_close_matches(query, names, n=limit, cutoff=0.25)
    return (starts + subs + fuzzy)[:limit]


def resolve(spec: str) -> dict | None:
    """Resolve a place name (fuzzy) or an ``x,y`` coordinate pair."""
    m = re.fullmatch(r"\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*", spec or "")
    if m:
        return {
            "n": f"coords({m.group(1)},{m.group(2)})",
            "k": "coords",
            "x": float(m.group(1)),
            "y": float(m.group(2)),
        }
    low = (spec or "").strip().lower()
    if not low:
        return None

    def _specificity(p: dict) -> tuple[float, int]:
        # area polygons carry "a" (size); points have none and win ties
        return (p.get("a", 0) or 0, len(p["n"]))

    for p in places():
        if p["n"].lower() == low:
            exact = [q for q in places() if q["n"].lower() == low]
            exact.sort(key=_specificity)
            return exact[0]
    part = [p for p in places() if low in p["n"].lower()]
    if part:
        part.sort(key=_specificity)
        return part[0]
    hit = difflib.get_close_matches(
        spec, sorted({p["n"] for p in places()}), n=1, cutoff=0.72
    )
    if hit:
        for p in places():
            if p["n"] == hit[0]:
                return p
    return None


# ------------------------------------------------------------------ routing
def snap(g: dict, x: float, y: float) -> tuple[int, float]:
    pts, grid, cell = g["pts"], g["grid"], g["cell"]
    cx, cy = int(x // cell), int(y // cell)
    best, best_d, ring = None, float("inf"), 3
    while best is None and ring < 512:
        for dx in range(-ring, ring + 1):
            for dy in range(-ring, ring + 1):
                for i in grid.get((cx + dx, cy + dy), ()):
                    d = math.dist((x, y), pts[i])
                    if d < best_d:
                        best, best_d = i, d
        ring *= 2
    assert best is not None
    return best, best_d


def dijkstra(g: dict, s: int, t: int) -> tuple[float | None, list]:
    adj, pts = g["adj"], g["pts"]
    dist = {s: 0.0}
    prev: dict[int, int] = {}
    pq = [(0.0, s)]
    seen = set()
    while pq:
        d, u = heapq.heappop(pq)
        if u in seen:
            continue
        seen.add(u)
        if u == t:
            break
        for v, w in adj.get(u, ()):
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))
    if t not in dist:
        return None, []
    path = [t]
    while path[-1] != s:
        path.append(prev[path[-1]])
    path.reverse()
    return dist[t], [pts[i] for i in path]


class UnknownPlace(LookupError):
    def __init__(self, spec: str, suggestions: list[str]):
        super().__init__(spec)
        self.spec = spec
        self.suggestions = suggestions


def distance(origin: str, destination: str) -> dict:
    """Road + straight-line distance between two place specs.

    Raises :class:`UnknownPlace` when a spec resolves to nothing.
    """
    a = resolve(origin)
    if a is None:
        raise UnknownPlace(origin, search_names(origin, 5))
    b = resolve(destination)
    if b is None:
        raise UnknownPlace(destination, search_names(destination, 5))

    g = graph()
    na, d_snap_a = snap(g, a["x"], a["y"])
    nb, d_snap_b = snap(g, b["x"], b["y"])
    road_cm, path = dijkstra(g, na, nb)
    straight_cm = math.dist((a["x"], a["y"]), (b["x"], b["y"]))

    return {
        "origin": {"name": a["n"], "kind": a["k"], "snap_m": round(d_snap_a / 100, 1)},
        "destination": {
            "name": b["n"],
            "kind": b["k"],
            "snap_m": round(d_snap_b / 100, 1),
        },
        "road_km": round(road_cm / 100000, 2) if road_cm is not None else None,
        "straight_km": round(straight_cm / 100000, 2),
        "detour": round(road_cm / straight_cm, 2) if road_cm and straight_cm else None,
        "path": path,
    }


# `distance <A> to <B>` style queries, shared by the `run` tool and the cog
_ROUTE_SEPARATORS = (" -> ", " to ", "|", " from ", " ==> ", " => ")


def parse_route_query(query: str) -> tuple[str, str] | None:
    """Split a natural 'A to B' distance query into two place specs.

    Returns None when no separator is present. Coordinates contain commas, so
    commas are deliberately not treated as separators.
    """
    text = (query or "").strip()
    if not text:
        return None
    low = text.lower()
    best = None
    for sep in _ROUTE_SEPARATORS:
        idx = low.find(sep)
        if idx > 0 and (best is None or idx < best[0]):
            best = (idx, sep)
    if best is None:
        return None
    idx, sep = best
    left = text[:idx].strip(" ,")
    right = text[idx + len(sep) :].strip(" ,")
    if not left or not right:
        return None
    return left, right


def format_result(result: dict) -> str:
    """One-paragraph human/LLM summary of :func:`distance` output."""
    if result["road_km"] is None:
        return (
            f"{result['origin']['name']} and {result['destination']['name']} are not "
            f"connected by road (straight line {result['straight_km']:.1f} km)."
        )
    text = (
        f"{result['origin']['name']} -> {result['destination']['name']}: "
        f"{result['road_km']:.1f} km by road "
        f"(straight line {result['straight_km']:.1f} km, "
        f"road is {result['detour']:.1f}x the crow flight)."
    )
    far = [
        f"{side['name']} is {side['snap_m']:.0f} m from the nearest road"
        for side in (result["origin"], result["destination"])
        if side["snap_m"] > 500
    ]
    if far:
        text += " Note: " + "; ".join(far) + "."
    return text
