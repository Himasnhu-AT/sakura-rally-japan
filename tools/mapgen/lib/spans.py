"""One height profile for every tunnel and every bridge, the same whoever compiles it.

A road's height comes from the ground, except in a tunnel and on a bridge, where it runs
straight from one end to the other. A sheet of the national grid sees only its window: a tunnel
that leaves the window would get its far end's height from wherever the window cuts it, and the
neighbouring sheet, cutting it elsewhere, another. So the ends are found for real: the ways of
a tunnel (or a bridge) are joined end to end, ways beyond the window are read (from the local
map data) until both ends are known, and the heights of the two ends are read from the 10 m elevation at those
points alone. Every vertex of every way of the span then has its height on the straight line
between them, by distance along the span.
"""
from __future__ import annotations

import numpy as np

from . import geo

REACH = 6000        # m around an open end that is asked for
ROUNDS = 3          # times a span is followed further (18 km: all but the very longest tunnels)
VIADUCT_LIFT = 7.0  # m a viaduct stands over the ground per layer
VIADUCT_RAMP = 90.0  # m of ramp at each of its ends


def _kind(tags: dict) -> str:
    if tags.get("tunnel", "no") not in ("no", ""):
        return "tunnel"
    if tags.get("bridge", "no") not in ("no", ""):
        return "bridge"
    return ""


def profiles(osm: dict, proj, window: tuple, cache: str, offline: bool = False, log=print,
             wide: tuple | None = None, fetch=None) -> dict:
    """{way id: (xz (n, 2), y (n,))} for the tunnel and bridge ways of `osm` (the ways of a
    window), following spans that leave the window. `wide`: a box around the window whose
    tunnels and bridges are read first. `fetch(box)`: the tunnel and bridge ways of a box of the
    plane (x0, z0, x1, z1), as {"elements": [...]} (lib/osmlocal.py); without it no span is
    followed beyond the window."""
    ways = {}
    for el in osm["elements"]:
        if el.get("type") == "way" and "geometry" in el and "highway" in el.get("tags", {}) and _kind(el["tags"]):
            ways[el["id"]] = el
    if not ways:
        return {}
    wanted = set(ways)  # the window's own ways: only the spans they belong to matter
    known = [("box", window)]  # where every way of a span is known to us
    if wide is not None and fetch is not None:
        for el in fetch(wide)["elements"]:
            if el.get("type") == "way" and "geometry" in el and "highway" in el.get("tags", {}) and _kind(el["tags"]):
                ways.setdefault(el["id"], el)
        known.append(("box", wide))

    def inside(x: float, z: float) -> bool:
        for kind, r in known:
            if kind == "box" and r[0] <= x <= r[2] and r[1] <= z <= r[3]:
                return True
            if kind == "disc" and (x - r[0]) ** 2 + (z - r[1]) ** 2 <= (REACH - 60.0) ** 2:
                return True
        return False

    def groups() -> list:
        """Spans: [(kind, [way ids in order], [reversed?])] for chains of ways of one kind."""
        ends = {}
        for wid, el in ways.items():
            k = _kind(el["tags"])
            for nd in (el["nodes"][0], el["nodes"][-1]):
                ends.setdefault((k, nd), []).append(wid)
        seen, out = set(), []
        for wid, el in ways.items():
            if wid in seen:
                continue
            k = _kind(el["tags"])
            # walk back to an end of the span, then forward through it
            cur, node = wid, el["nodes"][0]
            guard = 0
            while guard < 400:
                guard += 1
                nxt = [w for w in ends[(k, node)] if w != cur]
                if len(nxt) != 1 or nxt[0] == wid:
                    break
                cur = nxt[0]
                n0, n1 = ways[cur]["nodes"][0], ways[cur]["nodes"][-1]
                node = n1 if n0 == node else n0
            order, flips = [], []
            start_node = node
            guard = 0
            while cur not in seen and guard < 400:
                guard += 1
                seen.add(cur)
                n0, n1 = ways[cur]["nodes"][0], ways[cur]["nodes"][-1]
                flip = n0 != node
                order.append(cur)
                flips.append(flip)
                node = n0 if flip else n1
                nxt = [w for w in ends[(k, node)] if w != cur]
                if len(nxt) != 1:
                    break
                cur = nxt[0]
            out.append((k, order, flips, start_node, node))
        return out

    def end_xz(wid: int, node: int):
        el = ways[wid]
        g = el["geometry"][0] if el["nodes"][0] == node else el["geometry"][-1]
        x, z = proj.xz(g["lat"], g["lon"])
        return float(x), float(z), g["lat"], g["lon"]

    spans = groups()
    for _ in range(ROUNDS):
        open_ends = []
        for k, order, flips, a, b in spans:
            if not wanted.intersection(order):
                continue
            for wid, node in ((order[0], a), (order[-1], b)):
                x, z, lat, lon = end_xz(wid, node)
                if not inside(x, z):
                    open_ends.append((k, x, z, lat, lon))
        if not open_ends or fetch is None:
            break
        added = 0
        for _k, x, z, _la, _lo in open_ends:
            for el in fetch((x - REACH, z - REACH, x + REACH, z + REACH))["elements"]:
                if (el.get("type") == "way" and "geometry" in el and el["id"] not in ways
                        and "highway" in el.get("tags", {}) and _kind(el["tags"])):
                    ways[el["id"]] = el
                    added += 1
            known.append(("box", (x - REACH + 60.0, z - REACH + 60.0, x + REACH - 60.0, z + REACH - 60.0)))
        log(f"[japan] spans: followed {len(open_ends)} open ends beyond the window, {added} more ways")
        spans = groups()
    out = {}
    lats, lons = [], []
    spans = [sp for sp in spans if wanted.intersection(sp[1])]
    for k, order, flips, a, b in spans:
        for wid, node in ((order[0], a), (order[-1], b)):
            _x, _z, lat, lon = end_xz(wid, node)
            lats.append(lat)
            lons.append(lon)
    heights = geo.point_heights(cache, np.array(lats), np.array(lons), offline=offline)
    for n, (k, order, flips, a, b) in enumerate(spans):
        ha, hb = float(heights[2 * n]), float(heights[2 * n + 1])
        if not (np.isfinite(ha) and np.isfinite(hb)):
            continue  # an end in the sea or off the map: the ground's own heights are used
        pieces, total = [], 0.0
        for wid, flip in zip(order, flips):
            g = ways[wid]["geometry"]
            x, z = proj.xz(np.array([p["lat"] for p in g]), np.array([p["lon"] for p in g]))
            P = np.stack([x, z], axis=1)
            if flip:
                P = P[::-1]
            s = total + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(P, axis=0).T))])
            total = float(s[-1])
            pieces.append((wid, P, s))
        # a viaduct (an elevated road: bridge=viaduct, or a long bridge on a layer above the
        # ground) does not run from ground to ground: it climbs its ramps and stays a storey or
        # more over the streets, VIADUCT_LIFT m per layer
        tags = [ways[w].get("tags", {}) for w in order]
        layer = max([_int(t.get("layer")) for t in tags] + [0])
        lift = 0.0
        if k == "bridge" and layer >= 1 and (any(t.get("bridge") == "viaduct" for t in tags) or total > 600.0):
            lift = VIADUCT_LIFT * layer
        ramp = min(VIADUCT_RAMP, total / 3.0)
        for wid, P, s in pieces:
            y = ha + (hb - ha) * s / max(total, 1e-6)
            if lift > 0.0:
                up = np.clip(s / ramp, 0.0, 1.0) * np.clip((total - s) / ramp, 0.0, 1.0)
                y = y + lift * up * up * (3.0 - 2.0 * up)
            out[wid] = (P, y)
    return out


def _int(text) -> int:
    try:
        return int(float(str(text).split(";")[0]))
    except (TypeError, ValueError):
        return 0


def height_on(profile: tuple, p: np.ndarray) -> np.ndarray:
    """Heights of points p (m, 2) on a span way's profile: that of the nearest point of its line."""
    P, y = profile
    a, b = P[:-1], P[1:]
    e = b - a
    L2 = np.maximum((e * e).sum(axis=1), 1e-12)
    out = np.empty(len(p))
    for k, q in enumerate(p):
        t = np.clip(((q - a) * e).sum(axis=1) / L2, 0.0, 1.0)
        d = ((a + e * t[:, None] - q) ** 2).sum(axis=1)
        j = int(np.argmin(d))
        out[k] = y[j] + (y[j + 1] - y[j]) * t[j]
    return out
