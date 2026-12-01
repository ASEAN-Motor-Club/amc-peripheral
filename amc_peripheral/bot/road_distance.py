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


def parse_plan_query(query: str) -> tuple[list[str], bool]:
    """Split "A, B, C [loop]" into stops plus a round-trip flag.

    Accepts comma lists, "A then B", "A and B", and the suffix keywords
    ``loop`` / ``round trip`` / ``and back``.
    """
    text = (query or "").strip()
    loop = False
    low = text.lower()
    for suffix in (" round trip", " loop", " and back"):
        if low.endswith(suffix):
            loop = True
            text = text[: -len(suffix)].strip()
            low = text.lower()
            break
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) == 1:
        for sep in (" then ", " and "):
            if sep in low:
                parts = [p.strip() for p in text.split(sep) if p.strip()]
                break
    return parts, loop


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


# ------------------------------------------------------------------- routing
_EXACT_TSP_LIMIT = 11  # Held-Karp is 2^n*n^2; 11 stops ~ 250k states, still <1 s


def _pair_km(a: dict, b: dict) -> float:
    """Road distance between two resolved places, memoised per process."""
    key = (round(a["x"], 1), round(a["y"], 1), round(b["x"], 1), round(b["y"], 1))
    cached = _PAIR_CACHE.get(key)
    if cached is not None:
        return cached
    g = graph()
    na, _ = snap(g, a["x"], a["y"])
    nb, _ = snap(g, b["x"], b["y"])
    cm, _path = dijkstra(g, na, nb)
    km = cm / 100000 if cm is not None else float("inf")
    _PAIR_CACHE[key] = km
    return km


_PAIR_CACHE: dict[tuple, float] = {}


def _held_karp(mat: list[list[float]], loop: bool) -> tuple[float, list[int]]:
    """Exact shortest Hamiltonian path (start = 0) or tour, n <= 11."""
    n = len(mat)
    INF = float("inf")
    # dp[mask][j] = shortest path 0 -> ... -> j visiting exactly `mask`
    dp = [[INF] * n for _ in range(1 << n)]
    parent = [[-1] * n for _ in range(1 << n)]
    dp[1][0] = 0.0
    for mask in range(1 << n):
        if not mask & 1:
            continue
        for j in range(n):
            if not mask & (1 << j) or dp[mask][j] == INF:
                continue
            for k in range(1, n):
                if mask & (1 << k):
                    continue
                nm = mask | (1 << k)
                cand = dp[mask][j] + mat[j][k]
                if cand < dp[nm][k]:
                    dp[nm][k] = cand
                    parent[nm][k] = j
    full = (1 << n) - 1
    if loop:
        best, last = INF, -1
        for j in range(1, n):
            if dp[full][j] == INF:
                continue
            cand = dp[full][j] + mat[j][0]
            if cand < best:
                best, last = cand, j
    else:
        best, last = INF, -1
        for j in range(1, n):
            if dp[full][j] < best:
                best, last = dp[full][j], j

    order = []
    mask, j = full, last
    while j != -1:
        order.append(j)
        pj = parent[mask][j]
        mask ^= 1 << j
        j = pj
    order.reverse()
    return best, order


def _nearest_neighbour(mat: list[list[float]], loop: bool) -> list[int]:
    n = len(mat)
    unvisited = set(range(1, n))
    order = [0]
    cur = 0
    while unvisited:
        nxt = min(unvisited, key=lambda k: mat[cur][k])
        order.append(nxt)
        unvisited.discard(nxt)
        cur = nxt
    return order


def _tour_len(mat: list[list[float]], order: list[int], loop: bool) -> float:
    total = sum(mat[order[i]][order[i + 1]] for i in range(len(order) - 1))
    if loop and len(order) > 1:
        total += mat[order[-1]][order[0]]
    return total


def _two_opt(mat: list[list[float]], order: list[int], loop: bool) -> list[int]:
    """2-opt on a path (loop=False) or a tour (loop=True)."""
    best = order[:]
    best_len = _tour_len(mat, best, loop)
    improved = True
    while improved:
        improved = False
        n = len(best)
        for i in range(0, n - 1):
            for j in range(i + 2, n + 1):
                if loop and j == n and i == 0:
                    continue
                cand = best[:i] + best[i:j][::-1] + best[j:]
                cand_len = _tour_len(mat, cand, loop)
                if cand_len < best_len - 1e-9:
                    best, best_len = cand, cand_len
                    improved = True
    return best


def plan(stops: list[str], loop: bool = False, start: str | None = None) -> dict:
    """Best visiting order for several places (traveling salesman on the road graph).

    Exact Held-Karp up to 11 stops; nearest-neighbour + 2-opt above that (metric
    TSP, so within a few percent). ``loop`` returns a round trip to the start.
    """
    if not stops:
        raise ValueError("need at least one stop")
    if start:
        stops = [start] + [s for s in stops if s.lower() != start.lower()]
    if len(stops) < 2:
        raise ValueError("need at least two places to plan a route")

    resolved = []
    for spec in stops:
        p = resolve(spec)
        if p is None:
            raise UnknownPlace(spec, search_names(spec, 5))
        resolved.append(p)
    # de-duplicate identical points (a stop listed twice is not a detour)
    seen: set[tuple[float, float]] = set()
    uniq = []
    for p in resolved:
        k = (round(p["x"], 1), round(p["y"], 1))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
    resolved = uniq
    if len(resolved) < 2:
        raise ValueError("all stops resolve to the same place")

    n = len(resolved)
    mat = [
        [0.0 if i == j else _pair_km(resolved[i], resolved[j]) for j in range(n)]
        for i in range(n)
    ]

    if n <= _EXACT_TSP_LIMIT:
        total, order = _held_karp(mat, loop)
        method = "exact"
    else:
        order = _two_opt(mat, _nearest_neighbour(mat, loop), loop)
        total = _tour_len(mat, order, loop)
        method = "2-opt"

    legs = []
    for i in range(len(order) - 1):
        a, b = resolved[order[i]], resolved[order[i + 1]]
        legs.append(
            {"from": a["n"], "to": b["n"], "km": round(mat[order[i]][order[i + 1]], 2)}
        )
    if loop:
        a, b = resolved[order[-1]], resolved[order[0]]
        legs.append(
            {"from": a["n"], "to": b["n"], "km": round(mat[order[-1]][order[0]], 2)}
        )

    return {
        "order": [resolved[i]["n"] for i in order],
        "legs": legs,
        "total_km": round(total, 2),
        "loop": loop,
        "method": method,
    }


def format_plan(result: dict) -> str:
    """One-paragraph summary of :func:`plan` output."""
    legs = "; ".join(
        f"{leg['from']} -> {leg['to']} {leg['km']:.1f} km" for leg in result["legs"]
    )
    kind = "round trip" if result["loop"] else "one-way run"
    return (
        f"Best {kind}: {' -> '.join(result['order'])}"
        f"{' -> ' + result['order'][0] if result['loop'] else ''} "
        f"= {result['total_km']:.1f} km total ({result['method']} order). Legs: {legs}."
    )
