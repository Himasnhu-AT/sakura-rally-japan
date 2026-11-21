"""Road chains (lib.osmroads) -> lib.road.Road, smooth in plan and in profile, with junctions.

Plan: a chain's polyline is resampled every STEP m and smoothed (Gaussian, a few metres), ends
pinned, so the digitising noise of the map goes and hairpins keep their radius; control points
every CTRL m feed build_road's centripetal Catmull-Rom.

Profile: ground height along the centreline, bridged linearly over bridges and tunnels,
smoothed over tens of metres and limited to a maximum grade: a road is far smoother than a 5 m
elevation grid under it. The terrain is cut and filled to the road afterwards
(lib.realterrain), not the other way round.

Junctions: a side road ends on the centreline of its through road. Its end is moved onto the
through road's smoothed line and height, the stretch inside the through road's carriageway is
levelled to that road's surface (lib.junction.level) and left unbuilt, and a mouth mesh paves
from the side road's first built row to the through road's carriageway edge.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import geom, junction, spans
from .road import PROFILE, Road, build_road

STEP = 4.0           # m between plan samples
CTRL = 1             # control point every CTRL samples (the curve then hardly depends on where
                     # along the road the samples fall: two sheets shape a shared road alike)
PLAN_SIGMA = 1.5     # samples (6 m): smoothing of the plan
PROFILE_SIGMA = 5.0  # samples (20 m): smoothing of the height profile
MAX_GRADE = 0.13
END_BLEND = 40.0     # m over which a side end is moved onto its through road
HEIGHT_BLEND = 120.0  # m over which a side end takes the through road's height
SPAN_PAD = 2         # samples either side of a bridge or tunnel also bridged over
DECK_CLEAR = 5.5     # m a bridge deck keeps above a road passing under it
TUNNEL_COVER = 7.5   # m of ground above the road that makes a tunnel a tunnel
TUNNEL_MIN = 24      # m: shorter covered stretches stay open cuttings
MOUTH_REACH = 90     # m: the farthest a side road is searched for its clear point


@dataclass
class Mouth:
    side: str          # side road id
    through: str       # through road id
    J: junction.Junction
    pos: np.ndarray    # (m, 3) mouth mesh
    idx: np.ndarray
    uv: np.ndarray     # (m, 2) lateral / half width, distance along the side road
    skip: tuple        # (side of the through road, rows) of its verge left out along the mouth


def _resample(xz: np.ndarray, closed: bool):
    p = np.vstack([xz, xz[:1]]) if closed else xz
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    n = max(3 if closed else 2, int(round(cum[-1] / STEP)))
    d = np.linspace(0.0, cum[-1], n, endpoint=not closed)
    pts = np.stack([np.interp(d, cum, p[:, 0]), np.interp(d, cum, p[:, 1])], axis=1)
    seg = np.clip(np.searchsorted(cum, d, side="right") - 1, 0, len(p) - 2)
    return pts, d, seg


def _limit_grade(y: np.ndarray, ds: np.ndarray, g: float) -> np.ndarray:
    f = y.copy()
    for i in range(1, len(y)):
        lim = g * ds[i - 1]
        f[i] = min(max(f[i], f[i - 1] - lim), f[i - 1] + lim)
    b = y.copy()
    for i in range(len(y) - 2, -1, -1):
        lim = g * ds[i]
        b[i] = min(max(b[i], b[i + 1] - lim), b[i + 1] + lim)
    return 0.5 * (f + b)


def _nearest_on(P: np.ndarray, y: np.ndarray, q: np.ndarray):
    """(point (2,), height, distance along) of polyline P (n, 2) nearest to q."""
    a, b = P[:-1], P[1:]
    e = b - a
    L2 = np.maximum((e * e).sum(axis=1), 1e-12)
    t = np.clip(((q - a) * e).sum(axis=1) / L2, 0.0, 1.0)
    c = a + e * t[:, None]
    k = int(np.argmin(((c - q) ** 2).sum(axis=1)))
    cum = np.concatenate([[0.0], np.cumsum(np.sqrt(L2))])
    return c[k], float(y[k] + (y[k + 1] - y[k]) * t[k]), float(cum[k] + t[k] * np.sqrt(L2[k]))


class Line:
    """One chain while it is being shaped: plan samples, heights and per-sample attributes."""

    def __init__(self, chain, dem) -> None:
        self.chain = chain
        self.closed = chain.closed
        P, d, seg = _resample(chain.xz, chain.closed)
        raw = P.copy()
        for k in range(2):
            P[:, k] = geom.smooth(P[:, k], PLAN_SIGMA, chain.closed)
        if not chain.closed:
            # the ends stay where the map has them
            w0 = 1.0 - geom.smoothstep(0.0, 20.0, d)
            w1 = 1.0 - geom.smoothstep(0.0, 20.0, d[-1] - d)
            P += (raw[0] - P[0]) * w0[:, None] + (raw[-1] - P[-1]) * w1[:, None]
        self.P, self.d = P, d
        self.attr = [chain.seg[min(int(s), len(chain.seg) - 1)] for s in seg]
        self.bridge = np.array([a["bridge"] for a in self.attr])
        self.tunnel = np.array([a["tunnel"] for a in self.attr])
        self.y = self._profile(dem)

    def _profile(self, dem) -> np.ndarray:
        y = dem.heights(self.P[:, 0], self.P[:, 1])
        # in a tunnel and on a bridge: the span's own line between its true ends (lib/spans.py),
        # the same in every sheet the span passes through
        lined = np.zeros(len(y), dtype=bool)
        by_span = {}
        for k, a in enumerate(self.attr):
            if a.get("span") is not None:
                by_span.setdefault(id(a["span"]), (a["span"], []))[1].append(k)
        for prof, ks in by_span.values():
            y[ks] = spans.height_on(prof, self.P[ks])
            lined[ks] = True
        span = (self.bridge | self.tunnel) & ~lined
        if span.any() and not span.all():
            wide = span.copy()
            for k in range(1, SPAN_PAD + 1):
                wide[k:] |= span[:-k]
                wide[:-k] |= span[k:]
            if not wide.all():
                span = wide
            y = np.interp(self.d, self.d[~span], y[~span])
        y = geom.smooth(y, PROFILE_SIGMA, self.closed)
        ds = np.diff(self.d)
        return geom.smooth(_limit_grade(y, ds, MAX_GRADE), 1.5, self.closed)

    def dist_from(self, end: int) -> np.ndarray:
        return self.d if end == 0 else self.d[-1] - self.d

    def spec(self) -> tuple[dict, np.ndarray]:
        """(build_road spec, tunnel flag per control segment)."""
        n = len(self.P)
        ks = list(range(0, n, CTRL))
        if not self.closed and ks[-1] != n - 1:
            if n - 1 - ks[-1] < CTRL / 2 and len(ks) > 2:
                ks[-1] = n - 1
            else:
                ks.append(n - 1)
        pts, tun = [], []
        prev = {}
        for q, k in enumerate(ks):
            k2 = ks[q + 1] if q + 1 < len(ks) else (n if self.closed else k + 1)
            a = self.attr[k]
            cur = {"bridge": "stone" if bool(self.bridge[k:max(k2, k + 1)].any()) else None,
                   "surface": a["surface"], "width": a["width"]}
            pts.append((float(self.P[k, 0]), float(self.P[k, 1]), float(self.y[k]),
                        {key: v for key, v in cur.items() if prev.get(key, "?") != v}))
            prev = cur
            tun.append(bool(self.tunnel[k:max(k2, k + 1)].any()))
        c = self.chain
        spec = {"closed": self.closed, "points": pts, "width": c.seg[0]["width"], "verge": 1.2,
                "surface": c.seg[0]["surface"], "bank_gain": 12.0, "bank_max": 0.045, "height_smooth": 6.0}
        return spec, np.array(tun)


def _ordered(lines: list, pending: list) -> list:
    """Side ends [(chain, end)] ordered so that a through road is settled near a junction before
    a side road is put on it there."""
    out = []
    pending = list(pending)
    while pending:
        ready = []
        for (k, end) in pending:
            t = lines[k].chain.ends[end]["through"]
            q = lines[k].P[0 if end == 0 else -1]
            blocked = False
            for (k2, end2) in pending:
                if k2 == t and float(np.hypot(*(lines[t].P[0 if end2 == 0 else -1] - q))) < 150.0:
                    blocked = True
            if not blocked:
                ready.append((k, end))
        if not ready:
            ready = pending[:1]
        out += ready
        pending = [p for p in pending if p not in ready]
    return out


def build_roads(chains: list, dem, log=print):
    """Roads from chains: ({id: Road}, {id: info}, [(side id, end, through id)], deck fixes)."""
    lines = [Line(c, dem) for c in chains]
    sides = [(k, e) for k, ln in enumerate(lines) for e in (0, 1)
             if not ln.closed and ln.chain.ends[e]["kind"] == "side"]
    order = _ordered(lines, sides)
    for k, end in order:
        ln, t = lines[k], lines[lines[k].chain.ends[end]["through"]]
        TP = np.vstack([t.P, t.P[:1]]) if t.closed else t.P
        Ty = np.append(t.y, t.y[0]) if t.closed else t.y
        pt, yt, _s = _nearest_on(TP, Ty, ln.P[0 if end == 0 else -1])
        dd = ln.dist_from(end)
        shift = pt - ln.P[0 if end == 0 else -1]
        ln.P += shift[None, :] * (1.0 - geom.smoothstep(0.0, min(END_BLEND, 0.5 * ln.d[-1]), dd))[:, None]
        dy = yt - ln.y[0 if end == 0 else -1]
        ln.y += dy * (1.0 - geom.smoothstep(0.0, min(HEIGHT_BLEND, 0.6 * ln.d[-1]), dd))

    # roads that cross without meeting (a bridge over a road, an underpass, a flyover) keep
    # DECK_CLEAR apart: where they are closer the upper one rises and the lower one dips by
    # half the shortfall each, over some tens of metres, and the upper one is a deck there
    fixes = 0
    allP = np.concatenate([ln.P for ln in lines]) if lines else np.zeros((0, 2))
    owner = np.concatenate([np.full(len(ln.P), k) for k, ln in enumerate(lines)]) if lines else np.zeros(0, dtype=np.int64)
    local = np.concatenate([np.arange(len(ln.P)) for ln in lines]) if lines else np.zeros(0, dtype=np.int64)

    def near_junction(ln: Line, i: int) -> bool:
        """Sample i is within 30 m of an end of its chain where it meets another road."""
        if ln.closed:
            return False
        return (ln.chain.ends[0]["kind"] == "side" and ln.d[i] < 30.0) or \
               (ln.chain.ends[1]["kind"] == "side" and ln.d[-1] - ln.d[i] < 30.0)

    grid = {}  # 4 m squares -> indices into allP
    for g, (bx, bz) in enumerate(np.floor(allP / 4.0).astype(np.int64)):
        grid.setdefault((int(bx), int(bz)), []).append(g)
    for k, ln in enumerate(lines):
        pairs = []  # (distance, sample of ours, index of the other's sample)
        for i, (bx, bz) in enumerate(np.floor(ln.P / 4.0).astype(np.int64)):
            for ox in (-1, 0, 1):
                for oz in (-1, 0, 1):
                    for g in grid.get((int(bx) + ox, int(bz) + oz), ()):
                        if owner[g] > k:
                            d = float(np.hypot(allP[g, 0] - ln.P[i, 0], allP[g, 1] - ln.P[i, 1]))
                            if d < 3.0:
                                pairs.append((d, i, g))
        if not pairs:
            continue
        pairs.sort()
        ii = np.array([p[1] for p in pairs])
        cand = np.array([p[2] for p in pairs])
        done = []  # (other chain, sample of ours) of the crossings taken
        for q in range(len(pairs)):
            i, g = int(ii[q]), int(cand[q])
            m, j = int(owner[g]), int(local[g])
            other = lines[m]
            if any(dm == m and abs(ln.d[i] - di) < 40.0 for dm, di in done):
                continue
            if near_junction(ln, i) or near_junction(other, j):
                continue
            done.append((m, float(ln.d[i])))
            up, iu, low, il = (ln, i, other, j) if ln.y[i] >= other.y[j] else (other, j, ln, i)
            sep = float(up.y[iu] - low.y[il])
            if sep < 12.0 and not up.bridge[iu]:
                up.bridge[max(0, iu - 3):iu + 4] = True  # a deck over the road below
            if sep < DECK_CLEAR:
                need = DECK_CLEAR - sep
                up.y += 0.5 * need * np.exp(-0.5 * ((up.d - up.d[iu]) / 35.0) ** 2)
                low.y -= 0.5 * need * np.exp(-0.5 * ((low.d - low.d[il]) / 35.0) ** 2)
                fixes += 1

    roads, info = {}, {}
    ids = [f"r{k:03d}" for k in range(len(lines))]
    for k, ln in enumerate(lines):
        spec, tun = ln.spec()
        road = build_road(spec)
        sid = np.clip(np.searchsorted(road.control_s, road.dist, side="right") - 1, 0, len(tun) - 1)
        c = ln.chain
        roads[ids[k]] = road
        info[ids[k]] = {"name": c.name, "ref": c.ref, "class": c.cls, "rank": c.rank, "oneway": c.oneway,
                        "osm_tunnel": tun[sid], "ends": [e["kind"] for e in c.ends], "spec": spec}
    joins = [(ids[k], "start" if end == 0 else "end", ids[lines[k].chain.ends[end]["through"]]) for k, end in order]
    return roads, info, joins, fixes


def find_tunnels(road: Road, osm_tunnel: np.ndarray, dem) -> np.ndarray:
    """Per sample: True where the road runs in a tunnel that is one in this terrain too (at
    least TUNNEL_COVER m of ground above the whole carriageway, for TUNNEL_MIN m or more)."""
    deep = np.zeros(len(road.pos), dtype=bool)
    if not osm_tunnel.any():
        return deep
    ii = np.nonzero(osm_tunnel)[0]
    cover = np.full(len(ii), np.inf)
    for lat in (-1.0, 0.0, 1.0):
        off = lat * (road.half_width[ii] + 2.0)
        x = road.pos[ii, 0] + road.right[ii, 0] * off
        z = road.pos[ii, 2] + road.right[ii, 1] * off
        cover = np.minimum(cover, dem.heights(x, z) - road.pos[ii, 1])
    deep[ii] = cover >= TUNNEL_COVER
    # drop short runs
    i, n = 0, len(deep)
    while i < n:
        if not deep[i]:
            i += 1
            continue
        j = i
        while j < n and deep[j]:
            j += 1
        if j - i < TUNNEL_MIN:
            deep[i:j] = False
        i = j
    return deep


def runs_of(mask: np.ndarray) -> list[tuple[int, int]]:
    """[a, b) index runs of True."""
    out = []
    i, n = 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


# ---------------------------------------------------------------------------- junctions

def level_side(S: Road, T: Road, J: junction.Junction) -> None:
    """lib.junction.level for any angle of meeting: through the mouth the side road lies on the
    through road's surface; past the clear point it carries on at the slope it has there and
    eases into its own profile (a road that merges at a shallow angle onto a climbing road would
    otherwise meet it with a kink). In place."""
    n = len(S.pos)
    lo, hi = (0, J.clear_i) if J.end == "start" else (J.clear_i, n - 1)
    for i in range(lo, hi + 1):
        S.pos[i, 1], S.bank[i] = junction._loop_surface(T, S.pos[i, 0], S.pos[i, 2])
    c = J.clear_i
    back = int(np.clip(c - J.step * 4, lo, hi))
    y_c, bank_c = S.pos[c, 1], S.bank[c]
    slope = (y_c - S.pos[back, 1]) / max(abs(c - back), 1) if back != c else 0.0   # per sample, into the road
    slope = float(np.clip(slope, -MAX_GRADE, MAX_GRADE))
    probe = int(np.clip(c + J.step * 50, 0, n - 1))
    blend = float(np.clip(30.0 * abs(y_c + slope * abs(probe - c) - S.pos[probe, 1]), 50.0, 140.0))
    for k in range(1, int(blend) + 1):
        i = c + J.step * k
        if not 0 <= i < n:
            break
        w = 1.0 - float(geom.smoothstep(0.0, blend, float(k)))
        S.pos[i, 1] += (y_c + slope * k * w - S.pos[i, 1]) * w
        S.bank[i] += (bank_c - S.bank[i]) * w


def pin_mouth(S: Road, T: Road, J: junction.Junction) -> None:
    """After every side road is levelled: a short road with a junction at each end has had its
    first mouth disturbed by the easing from its second. The mouth rows go back onto the through
    road's surface, the correction easing out over 12 m past the clear point. In place."""
    n = len(S.pos)
    lo, hi = (0, J.clear_i) if J.end == "start" else (J.clear_i, n - 1)
    before = float(S.pos[J.clear_i, 1])
    for i in range(lo, hi + 1):
        S.pos[i, 1], S.bank[i] = junction._loop_surface(T, S.pos[i, 0], S.pos[i, 2])
    d = float(S.pos[J.clear_i, 1]) - before
    for k in range(1, 13):
        i = J.clear_i + J.step * k
        if 0 <= i < n:
            S.pos[i, 1] += d * (1.0 - float(geom.smoothstep(0.0, 12.0, float(k))))


def find_mouth(S: Road, T: Road, end: str, tid: str) -> junction.Junction | None:
    """Where side road S, ending on through road T, clears T's carriageway."""
    n = len(S.pos)
    if n < 12:
        return None
    e = 0 if end == "start" else n - 1
    step = 1 if end == "start" else -1
    it = e + step * min(25, n // 2)
    j = junction._nearest(T, S.pos[it, 0], S.pos[it, 2])
    side_l = 1 if junction._lateral(T, j, S.pos[it, 0], S.pos[it, 2]) > 0 else -1
    near = 1 if junction._lateral(S, it, T.pos[j, 0], T.pos[j, 2]) > 0 else -1
    i = e
    limit = min(MOUTH_REACH, n - 6)
    for _ in range(limit):
        clear = True
        for sgn in (-1.0, 1.0):
            q = S.pos[i, [0, 2]] + S.right[i] * sgn * S.half_width[i]
            jq = junction._nearest(T, q[0], q[1])
            if junction._lateral(T, jq, q[0], q[1]) * side_l < T.half_width[jq] + 0.05:
                clear = False
        if clear:
            break
        i += step
    return junction.Junction(loop_id=tid, end=end, fork_i=e, clear_i=i, near=near, side_l=side_l,
                             loop_fork=junction._nearest(T, S.pos[e, 0], S.pos[e, 2]),
                             loop_clear=junction._nearest(T, S.pos[i, 0], S.pos[i, 2]))


def mouth_mesh(S: Road, T: Road, J: junction.Junction, sverts: np.ndarray, slat: np.ndarray,
               tverts: np.ndarray, sid: str) -> Mouth | None:
    """The paved mouth: the side road's cross-section rows from its clear point back towards the
    through road, every vertex that falls inside the through road's carriageway moved onto that
    road's carriageway edge line. Shares its first row with the side ribbon's first built row."""
    col_e = 7 if J.side_l > 0 else 3
    rows, tj = [], []
    i = J.clear_i
    while True:
        P = sverts[i].copy()
        moved = np.zeros(PROFILE, dtype=bool)
        for c in range(PROFILE):
            j = junction._nearest(T, P[c, 0], P[c, 2])
            if junction._lateral(T, j, P[c, 0], P[c, 2]) * J.side_l < T.half_width[j]:
                P[c] = junction._edge_point(T, tverts, col_e, P[c, 0], P[c, 2])
                moved[c] = True
            else:
                tj.append(j)
        rows.append((i, P))
        if moved.all() or i == J.fork_i:
            break
        i -= J.step
    if len(rows) < 2:
        return None
    pos = np.array([p for _i, p in rows]).reshape(-1, 3)
    uv = np.stack([np.array([slat[i] / S.half_width[i] for i, _p in rows]).ravel(),
                   np.repeat([S.dist[i] for i, _p in rows], PROFILE)], axis=1)
    tris = []
    for r in range(len(rows) - 1):
        for c in range(PROFILE - 1):
            a, b = r * PROFILE + c, r * PROFILE + c + 1
            d, e = (r + 1) * PROFILE + c, (r + 1) * PROFILE + c + 1
            for t in ((a, b, e), (a, e, d)):
                A, B, C = pos[t[0]], pos[t[1]], pos[t[2]]
                nrm = np.cross(B - A, C - A)
                if float(np.linalg.norm(nrm)) < 1e-6:
                    continue
                if c in (0, PROFILE - 2):  # the skirts hang under the ground: both windings
                    tris += [t, t[::-1]]
                else:
                    tris.append(t if nrm[1] < 0 else t[::-1])
    if not tris:
        return None
    n = len(T.pos)
    tj = np.array(tj if tj else [J.loop_clear])
    lo, hi = int(tj.min()) - 1, int(tj.max()) + 1
    skip = {k % n if T.closed else k for k in range(lo, hi + 1) if T.closed or 0 <= k < n - 1}
    return Mouth(side=sid, through=J.loop_id, J=J, pos=pos, idx=np.array(tris, dtype=np.int64).ravel(), uv=uv,
                 skip=(J.side_l, skip))


def keep_clear(S: Road, T: Road, J: junction.Junction, skeep: np.ndarray, tkeep: np.ndarray, m: Mouth | None) -> None:
    """No rail, sign or marker post across a mouth: the through road's side around it and both
    sides of the side road's first 30 m (in place, [left, right] per sample)."""
    n = len(T.pos)
    rows = sorted(m.skip[1]) if m is not None and m.skip[1] else [J.loop_fork]
    col = 1 if J.side_l > 0 else 0
    for k in range(min(rows[0], J.loop_fork) - 14, max(rows[-1], J.loop_fork) + 15):
        if T.closed or 0 <= k < n:
            tkeep[k % n, col] = True
    ns = len(S.pos)
    lo, hi = sorted((J.fork_i, J.clear_i + J.step * 30))
    skeep[max(0, lo):min(ns, hi + 1), :] = True
