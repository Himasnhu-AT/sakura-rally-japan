"""OpenStreetMap ways -> road chains for the Japan compiler.

Ways are clipped to the build box, split at the nodes they share, and joined again into
chains: at a node where three or more ends meet, the two that carry on best (higher class,
same name, straightest) become the through road and the others end there as side roads. A
chain is one continuous road (lib.road.Road later) carrying width, surface, bridge and tunnel
per segment; its ends are a dead end, the edge of the box, or a side end on a through chain.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

CLASS_RANK = {"motorway": 7, "trunk": 6, "primary": 5, "secondary": 4, "tertiary": 3, "unclassified": 2,
              "residential": 1, "service": 0, "track": 0}
# carriageway width (m) of a two-way road without a lanes tag
CLASS_WIDTH = {"motorway": 10.5, "trunk": 7.0, "primary": 7.0, "secondary": 6.5, "tertiary": 6.0,
               "unclassified": 5.0, "residential": 5.0, "service": 4.0, "track": 3.6}
LANE_WIDTH = 3.25
PAVED = {"asphalt", "paved", "concrete", "concrete:plates", "concrete:lanes", "paving_stones", "sett", "chipseal"}
GRAVEL = {"gravel", "fine_gravel", "compacted", "unpaved", "pebblestone"}
DIRT = {"dirt", "ground", "earth", "mud", "grass", "sand"}
MIN_CHAIN = 25.0     # m: shorter chains are dropped
THROUGH_REACH = 12.0  # m along an edge its direction at a node is measured over


@dataclass
class Chain:
    nodes: list            # OSM node ids (negative: a point made where a way crosses the box)
    xz: np.ndarray         # (n, 2)
    seg: list              # n - 1 attribute dicts (the segment starting at each vertex)
    closed: bool = False
    ends: list = field(default_factory=lambda: [{"kind": "dead"}, {"kind": "dead"}])
    name: str = ""
    ref: str = ""
    cls: str = ""
    rank: float = 0.0
    oneway: bool = False

    @property
    def length(self) -> float:
        p = np.vstack([self.xz, self.xz[:1]]) if self.closed else self.xz
        return float(np.hypot(*np.diff(p, axis=0).T).sum())


def _num(text, default=None):
    try:
        return float(str(text).split(";")[0].replace("m", "").strip())
    except (TypeError, ValueError):
        return default


def way_attrs(tags: dict) -> dict | None:
    hw = tags.get("highway", "")
    base = hw[:-5] if hw.endswith("_link") else hw
    if base not in CLASS_RANK or tags.get("area") == "yes":
        return None
    ow = tags.get("oneway", "no")
    oneway = -1 if ow == "-1" else 1 if ow in ("yes", "1", "true") or tags.get("junction") == "roundabout" else 0
    lanes = _num(tags.get("lanes"))
    width = _num(tags.get("width"))
    if width is None:
        if lanes is not None:
            width = lanes * LANE_WIDTH + 0.5
        else:
            width = CLASS_WIDTH[base] * (0.75 if oneway else 1.0)
    width = float(np.clip(width, 3.6 if base == "track" else 5.0, 14.0))
    s = tags.get("surface", "")
    surface = "tarmac" if s in PAVED else "gravel" if s in GRAVEL else "dirt" if s in DIRT else \
        ("gravel" if base == "track" else "tarmac")
    layer = _num(tags.get("layer"), 0.0)
    return {
        "cls": base, "rank": CLASS_RANK[base] - (0.5 if hw.endswith("_link") else 0.0),
        "name": tags.get("name", ""), "ref": tags.get("ref", ""), "width": width, "surface": surface,
        "bridge": tags.get("bridge", "no") not in ("no", ""), "tunnel": tags.get("tunnel", "no") not in ("no", ""),
        "oneway": oneway, "layer": int(layer),
    }


def _clip(nodes: list, xz: np.ndarray, box, counter: list) -> list:
    """Runs of a polyline inside box (x0, z0, x1, z1); a crossing gets a new point on the edge."""
    x0, z0, x1, z1 = box
    inside = (xz[:, 0] >= x0) & (xz[:, 0] <= x1) & (xz[:, 1] >= z0) & (xz[:, 1] <= z1)
    if inside.all():
        return [(list(nodes), xz.copy())]

    def cross(a, b):
        """The point of segment a (inside) -> b (outside) on the box edge."""
        t = 1.0
        d = b - a
        for k, (lo, hi) in enumerate(((x0, x1), (z0, z1))):
            if d[k] > 0:
                t = min(t, (hi - a[k]) / d[k])
            elif d[k] < 0:
                t = min(t, (lo - a[k]) / d[k])
        counter[0] -= 1
        return counter[0], a + d * max(0.0, min(1.0, t))

    runs, cur_n, cur_p = [], [], []
    for k in range(len(nodes)):
        if inside[k]:
            if k > 0 and not inside[k - 1]:
                nid, p = cross(xz[k], xz[k - 1])
                cur_n, cur_p = [nid], [p]
            cur_n.append(nodes[k])
            cur_p.append(xz[k])
        elif k > 0 and inside[k - 1]:
            nid, p = cross(xz[k - 1], xz[k])
            cur_n.append(nid)
            cur_p.append(p)
            runs.append((cur_n, np.array(cur_p)))
            cur_n, cur_p = [], []
    if len(cur_n) > 1:
        runs.append((cur_n, np.array(cur_p)))
    return [r for r in runs if len(r[0]) > 1]


def _direction(xz: np.ndarray, end: int) -> np.ndarray:
    """Unit direction leaving the edge's end (0: its first vertex, 1: its last), measured over
    THROUGH_REACH m."""
    p = xz if end == 0 else xz[::-1]
    d = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    k = int(np.searchsorted(d, min(THROUGH_REACH, d[-1])))
    v = p[max(1, min(k, len(p) - 1))] - p[0]
    return v / max(float(np.hypot(*v)), 1e-9)


def class_length(osm: dict, frame, box, cls: str) -> float:
    """Metres of the ways of class `cls` with a point inside `box` (whole ways: a quick measure)."""
    total = 0.0
    for el in osm["elements"]:
        hw = el.get("tags", {}).get("highway", "")
        if el.get("type") != "way" or (hw != cls and hw != cls + "_link") or "geometry" not in el:
            continue
        x, z = frame.xz(np.array([g["lat"] for g in el["geometry"]]), np.array([g["lon"] for g in el["geometry"]]))
        if ((x >= box[0]) & (x <= box[2]) & (z >= box[1]) & (z <= box[3])).any():
            total += float(np.hypot(np.diff(x), np.diff(z)).sum())
    return total


def build_chains(osm: dict, frame, box, classes, spans: dict | None = None) -> list[Chain]:
    """Chains of the ways of `classes` inside `box` (local x0, z0, x1, z1). `spans`: the height
    profiles of tunnel and bridge ways by way id (lib/spans.py), carried on their segments."""
    counter = [0]
    runs = []
    for el in osm["elements"]:
        if el.get("type") != "way" or "geometry" not in el:
            continue
        a = way_attrs(el.get("tags", {}))
        if a is None or a["cls"] not in classes:
            continue
        a["span"] = (spans or {}).get(el["id"])
        lat = np.array([g["lat"] for g in el["geometry"]])
        lon = np.array([g["lon"] for g in el["geometry"]])
        x, z = frame.xz(lat, lon)
        nodes, xz = list(el["nodes"]), np.stack([x, z], axis=1)
        if a["oneway"] < 0:
            nodes, xz = nodes[::-1], xz[::-1]
            a = dict(a, oneway=1)
        for rn, rp in _clip(nodes, xz, box, counter):
            runs.append((rn, rp, a))

    deg = defaultdict(int)
    for rn, _rp, _a in runs:
        for k, nd in enumerate(rn):
            deg[nd] += 1 if k in (0, len(rn) - 1) else 2
    edges = []  # (nodes, xz, attrs)
    for rn, rp, a in runs:
        s = 0
        for k in range(1, len(rn)):
            if k == len(rn) - 1 or deg[rn[k]] != 2:
                if float(np.hypot(*np.diff(rp[s:k + 1], axis=0).T).sum()) > 1e-3:
                    edges.append((rn[s:k + 1], rp[s:k + 1], a))
                s = k

    at = defaultdict(list)  # node -> [(edge, end)]
    for ei, (en, _p, _a) in enumerate(edges):
        at[en[0]].append((ei, 0))
        at[en[-1]].append((ei, 1))
    link = {}
    side_at = {}
    for nd, ends in at.items():
        if len(ends) == 2:
            link[ends[0]], link[ends[1]] = ends[1], ends[0]
        elif len(ends) > 2:
            dirs = [_direction(edges[ei][1], end) for ei, end in ends]
            best, pair = None, None
            for i in range(len(ends)):
                for j in range(i + 1, len(ends)):
                    if ends[i][0] == ends[j][0]:
                        continue  # the two ends of one loop edge
                    ai, aj = edges[ends[i][0]][2], edges[ends[j][0]][2]
                    straight = -float(dirs[i] @ dirs[j])  # 1 = straight on
                    score = (straight > -0.2, min(ai["rank"], aj["rank"]),
                             bool(ai["name"]) and ai["name"] == aj["name"], straight)
                    if best is None or score > best:
                        best, pair = score, (i, j)
            if pair is not None:
                link[ends[pair[0]]], link[ends[pair[1]]] = ends[pair[1]], ends[pair[0]]
            for k, e in enumerate(ends):
                if pair is None or k not in pair:
                    side_at[e] = nd

    visited = set()
    chains = []

    def walk(start, closed: bool) -> None:
        seq = []
        cur = start
        while cur[0] not in visited:
            visited.add(cur[0])
            seq.append(cur)
            other = (cur[0], 1 - cur[1])
            if other not in link:
                break
            cur = link[other]
        nodes, pts, seg = [], [], []
        for ei, end in seq:
            en, ep, a = edges[ei]
            if end == 1:
                en, ep = en[::-1], ep[::-1]
            first = 1 if nodes else 0
            nodes += list(en[first:])
            pts += list(ep[first:])
            seg += [dict(a, fwd=(end == 0))] * (len(en) - 1)
        if closed and nodes[0] == nodes[-1]:
            nodes, pts = nodes[:-1], pts[:-1]
        c = Chain(nodes=nodes, xz=np.array(pts), seg=seg, closed=closed)
        if not closed:
            first, last = seq[0], (seq[-1][0], 1 - seq[-1][1])
            for k, e in enumerate((first, last)):
                nd = nodes[0] if k == 0 else nodes[-1]
                kind = "side" if e in side_at else "edge" if nd < 0 else "dead"
                c.ends[k] = {"kind": kind, "node": nd}
        chains.append(c)

    for ei in range(len(edges)):
        for end in (0, 1):
            if (ei, end) not in link and ei not in visited:
                walk((ei, end), False)
    for ei in range(len(edges)):
        if ei not in visited:
            walk((ei, 0), True)

    out = []
    for c in chains:
        L = np.hypot(*np.diff(c.xz, axis=0).T)
        if not c.closed and float(L.sum()) < MIN_CHAIN:
            continue
        # drive along the one-way direction where the chain has one
        seg_len = L if not c.closed else np.hypot(*np.diff(np.vstack([c.xz, c.xz[:1]]), axis=0).T)[:len(c.seg)]
        flow = sum(l * (1 if s["fwd"] else -1) for l, s in zip(seg_len, c.seg) if s["oneway"])
        if flow < 0:
            c.nodes, c.xz, c.seg, c.ends = c.nodes[::-1], c.xz[::-1].copy(), c.seg[::-1], c.ends[::-1]
        names = defaultdict(float)
        for l, s in zip(seg_len, c.seg):
            names[(s["name"], s["ref"], s["cls"], s["rank"])] += l
        (c.name, c.ref, c.cls, c.rank) = max(names.items(), key=lambda kv: kv[1])[0]
        c.oneway = sum(l for l, s in zip(seg_len, c.seg) if s["oneway"]) > 0.5 * float(seg_len.sum())
        out.append(c)
    # a side end sits on the chain that passes through its node
    through = {}
    for k, c in enumerate(out):
        inner = c.nodes if c.closed else c.nodes[1:-1]
        for nd in inner:
            through.setdefault(nd, k)
    for k, c in enumerate(out):
        for e in c.ends:
            if e["kind"] == "side":
                t = through.get(e["node"])
                if t is None or t == k:
                    e["kind"] = "dead"
                else:
                    e["through"] = t
    return out
