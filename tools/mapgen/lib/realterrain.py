"""The heightfield of a real place: GSI elevation, a lake bowl, and every road cut and filled
into it (the road is smooth and the ground follows it, lib/realroads.py).

Returns lib.terrain.Terrain, so scatter, roadside, paint and the mesh code work on it as on the
authored world. Differences from lib.terrain.build_terrain: relief comes from the elevation
grid; cut and fill banks are steep (a mountain road's retaining walls, not a meadow's slopes);
after all roads are carved, the ground beside each road is put back to the nearest road's
level, so a road stacked above another (hairpins) cannot leave it hanging; tunnels leave the
ground untouched and open a hole in it at each portal.
"""
from __future__ import annotations

import numpy as np

from . import geom, noise
from .realroads import runs_of
from .road import Road
from .terrain import BRIDGE_CLEARANCE, CARVE_DROP, Terrain, Water, cap_under_mesh, cell_diag

# Level ground beyond the verge. With the verge it must exceed the grid cell's diagonal, so that
# every grid triangle that reaches under a carriageway has all its corners on level ground.
FLAT_PAD = 4.5
BANK_MIN = 3.0       # m: the narrowest cut or fill bank
BANK_RUN = 0.8       # m of bank per metre of height difference (about 51 degrees)
BANK_MAX = 45.0
FIELD_RADIUS = 62.0  # m around a road its fields reach
FAR_REACH = 720.0    # m: beyond the fields, distance to the nearest road is known coarsely this far
FAR_CELLS = 4        # grid cells per cell of that coarse field
CAP_PIECE = 24       # m of road per piece of the last pass (see _cap_under_roads)
PORTAL_HALF = 2.2    # m beyond the carriageway edge the portal hole reaches
PORTAL_CROWN = 6.5   # m above the road: ground lower than this across a portal is in the bore's mouth
SHORE = 6.0          # m over which the ground rises out of the lake
SEA_BED = -3.0       # m: ground with no elevation beside low ground is sea bed
BORE_TOP = 6.6       # m over the road: a tunnel's bore reaches this high


def _blur(H: np.ndarray) -> np.ndarray:
    """One 1-2-1 pass each way: takes the speckle off the elevation grid."""
    P = np.pad(H, 1, mode="edge")
    P = (P[:, :-2] + 2.0 * P[:, 1:-1] + P[:, 2:]) * 0.25
    return (P[:-2] + 2.0 * P[1:-1] + P[2:]) * 0.25


def _far_distance(best: np.ndarray, cell: float) -> np.ndarray:
    """Distance to the nearest road everywhere within FAR_REACH (1e6 beyond): the fine field
    min-pooled to FAR_CELLS cells and grown outwards (chamfer steps), then interpolated back."""
    f = FAR_CELLS
    nz, nx = best.shape
    pz, px = (-nz) % f, (-nx) % f
    B = np.pad(np.where(np.isfinite(best), best, 1e6), ((0, pz), (0, px)), constant_values=1e6)
    D = B.reshape(B.shape[0] // f, f, B.shape[1] // f, f).min(axis=(1, 3))
    c = cell * f
    for _ in range(int(FAR_REACH / c) + 2):
        P = np.pad(D, 1, constant_values=1e6)
        D = np.minimum(D, np.minimum(np.minimum(P[1:-1, :-2], P[1:-1, 2:]), np.minimum(P[:-2, 1:-1], P[2:, 1:-1])) + c)
        D = np.minimum(D, np.minimum(np.minimum(P[:-2, :-2], P[:-2, 2:]), np.minimum(P[2:, :-2], P[2:, 2:])) + c * 1.41421)
    jj, ii = np.meshgrid(np.arange(nz), np.arange(nx), indexing="ij")
    fj = np.clip((jj - (f - 1) / 2.0) / f, 0, D.shape[0] - 1.0001)
    fi = np.clip((ii - (f - 1) / 2.0) / f, 0, D.shape[1] - 1.0001)
    j0, i0 = np.floor(fj).astype(np.int64), np.floor(fi).astype(np.int64)
    u, v = fi - i0, fj - j0
    up = (D[j0, i0] * (1 - u) + D[j0, i0 + 1] * u) * (1 - v) + (D[j0 + 1, i0] * (1 - u) + D[j0 + 1, i0 + 1] * u) * v
    return np.where(up > FAR_REACH, 1e6, up)


def _cap_under_roads(H: np.ndarray, x0: float, z0: float, cell: float, roads: dict[str, Road],
                     tunnels: dict[str, np.ndarray]) -> None:
    """Lower the ground to each open road's level on its level strip, in place. Roads are taken
    in pieces of CAP_PIECE m, each against the grid around it, so two stretches of one road that
    lie side by side at different heights (hairpin legs) each get their strip: a road's single
    nearest-point field knows only the nearer of the two."""
    nz, nx = H.shape
    for rid, road in roads.items():
        n = len(road.pos)
        reach = float(road.half_width.max()) + road.verge + FLAT_PAD
        # the road lies on the ground wherever it is neither deck nor bore (road.carve eases
        # towards a deck over a few samples that are still on the ground)
        ground = (road.bridge == "") & ~tunnels[rid]
        # where the road goes into or comes out of the ground or onto a deck: (sample, +1 if
        # the road is on the ground after it, -1 if before it)
        ends = [(i, 1 if ground[i] else -1) for i in range(1, n) if ground[i] != ground[i - 1]]
        for a in range(0, n - 1, CAP_PIECE):
            b = min(n - 1, a + CAP_PIECE)
            if not ground[a:b + 1].any():
                continue
            # one more segment each way: on the outside of a bend the wedge between two pieces
            # projects onto their shared point from both
            a2, b2 = max(0, a - 1), min(n - 1, b + 1)
            P = road.pos[a2:b2 + 1]
            i0 = max(0, int(np.floor((P[:, 0].min() - reach - x0) / cell)))
            i1 = min(nx - 1, int(np.ceil((P[:, 0].max() + reach - x0) / cell)))
            j0 = max(0, int(np.floor((P[:, 2].min() - reach - z0) / cell)))
            j1 = min(nz - 1, int(np.ceil((P[:, 2].max() + reach - z0) / cell)))
            if i0 > i1 or j0 > j1:
                continue
            GX, GZ = np.meshgrid(x0 + np.arange(i0, i1 + 1) * cell, z0 + np.arange(j0, j1 + 1) * cell)
            A = P[:-1]
            e = (P[1:] - A)[:, [0, 2]]
            L2 = np.maximum((e * e).sum(axis=1), 1e-12)
            dx = GX[..., None] - A[:, 0]
            dz = GZ[..., None] - A[:, 2]
            t_raw = (dx * e[:, 0] + dz * e[:, 1]) / L2
            t = np.clip(t_raw, 0.0, 1.0)
            d = np.hypot(dx - t * e[:, 0], dz - t * e[:, 1])
            ks = a2 + np.arange(len(A))
            hw = road.half_width[ks]
            # every segment within reach counts, each as its own plane carried on past its ends:
            # inside a hairpin a grid vertex is as near to road 40 m further down as to the road
            # beside it, and the ground must clear both (the nearest alone leaves it standing
            # over the lower one); on a straight grade all the planes agree
            y = P[:-1, 1] + (P[1:, 1] - P[:-1, 1]) * t_raw
            side = np.sign(e[:, 0] * dz - e[:, 1] * dx)
            on = (d <= hw + road.verge + FLAT_PAD) & ground[ks]
            # not past the piece's ends (the next piece has that ground, and if it is a tunnel or
            # a bridge the ground there is not this road's to lower), except at the road's own ends
            if a2 > 0:
                on[..., 0] &= t_raw[..., 0] > 0.0
            if b2 < n - 1:
                on[..., -1] &= t_raw[..., -1] < 1.0
            # nor behind the plane across the road where it leaves the ground: past it lies the
            # hill over a bore, or the valley under a deck
            for m, sgn in ends:
                if a2 - 12 <= m <= b2 + 12:
                    along = ((GX - road.pos[m, 0]) * road.fwd[m, 0] + (GZ - road.pos[m, 2]) * road.fwd[m, 1]) * sgn
                    near_end = np.hypot(GX - road.pos[m, 0], GZ - road.pos[m, 2]) < 40.0
                    on &= ~((along < 0.0) & near_end)[..., None]
            cap = np.where(on, y - np.clip(side * d, -hw, hw) * road.bank[ks] - CARVE_DROP, np.inf).min(axis=-1)
            sub = H[j0:j1 + 1, i0:i1 + 1]
            np.minimum(sub, cap, out=sub)


def _clear_carriageways(ter: Terrain, roads: dict[str, Road], tunnels: dict[str, np.ndarray]) -> int:
    """The last word on "no ground on the road": the terrain's own surface is measured under
    every metre of every carriageway on the ground, across its width, and where it comes within
    6 cm of the road surface the four grid vertices of that cell go down to 15 cm under it. The
    passes before leave nothing in ordinary places; this catches the rest (a portal beside a
    bridge end, three roads within a cell). Returns the points corrected, in place."""
    total = 0
    # first nothing of it inside a bore: ground that other passes brought down into a tunnel's
    # section goes under the road where it is low, over the roof where it is high. Then the
    # roads on the ground, which have the last word (a road right over a bore keeps its ground)
    for rid, road in roads.items():
        ii = np.nonzero(tunnels[rid])[0]
        if len(ii) == 0:
            continue
        for f in np.linspace(-1.0, 1.0, 7):
            lat = f * (road.half_width[ii] + road.verge + 0.2)
            x = road.pos[ii, 0] + road.right[ii, 0] * lat
            z = road.pos[ii, 2] + road.right[ii, 1] * lat
            y = road.pos[ii, 1]
            h = ter.height_at(x, z)
            bad = (h > y - 0.06) & (h < y + BORE_TOP)
            if not bad.any():
                continue
            ci = np.clip(np.floor((x[bad] - ter.ox) / ter.cell).astype(np.int64), 0, ter.nx - 2)
            cj = np.clip(np.floor((z[bad] - ter.oz) / ter.cell).astype(np.int64), 0, ter.nz - 2)
            low = h[bad] < y[bad] + 3.0
            for dj, di in ((0, 0), (0, 1), (1, 0), (1, 1)):
                np.minimum.at(ter.H, (cj[low] + dj, ci[low] + di), y[bad][low] - 0.3)
                np.maximum.at(ter.H, (cj[~low] + dj, ci[~low] + di), y[bad][~low] + BORE_TOP + 0.2)
            total += int(bad.sum())
    for _ in range(3):
        fixed = 0
        for rid, road in roads.items():
            ii = np.nonzero(~tunnels[rid])[0]  # on the ground or on a deck (the ground stays under a deck too)
            if len(ii) == 0:
                continue
            deck = np.where(road.bridge[ii] != "", 0.45, 0.0)
            for f in np.linspace(-1.0, 1.0, 9):
                lat = f * road.half_width[ii]
                x = road.pos[ii, 0] + road.right[ii, 0] * lat
                z = road.pos[ii, 2] + road.right[ii, 1] * lat
                y = road.pos[ii, 1] - lat * road.bank[ii] - deck
                bad = ter.height_at(x, z) > y - 0.06
                if not bad.any():
                    continue
                ci = np.clip(np.floor((x[bad] - ter.ox) / ter.cell).astype(np.int64), 0, ter.nx - 2)
                cj = np.clip(np.floor((z[bad] - ter.oz) / ter.cell).astype(np.int64), 0, ter.nz - 2)
                for dj, di in ((0, 0), (0, 1), (1, 0), (1, 1)):
                    np.minimum.at(ter.H, (cj + dj, ci + di), y[bad] - 0.15)
                fixed += int(bad.sum())
        total += fixed
        if fixed == 0:
            break
    return total


def season_weights(H: np.ndarray, X: np.ndarray, Z: np.ndarray, cfg: dict, seed: int) -> np.ndarray:
    """(nz, nx, 3) spring, summer, autumn: autumn comes down the mountain, so it holds above
    cfg["autumn"] = (from, to) metres and summer below, the line wobbled by noise."""
    lo, hi = cfg["autumn"]
    t = H + noise.fbm(X, Z, cfg.get("wobble_scale", 420.0), 3, 2.0, 0.5, seed + 301) * cfg.get("wobble", 70.0)
    autumn = geom.smoothstep(lo, hi, t)
    return np.stack([np.zeros_like(autumn), 1.0 - autumn, autumn], axis=-1)


def build_terrain(world: dict, roads: dict[str, Road], tunnels: dict[str, np.ndarray],
                  built: dict[str, np.ndarray], caps: list, dem, lakes: list, log=print):
    """world: seed, cell, bounds (x0, z0, x1, z1), seasons. tunnels[id]: per-sample bool (the
    road runs under the ground there; road.carve is 0 on them). lakes: [{"poly": (n, 2), "level"}],
    the largest first.
    Returns (Terrain, hole, portals): hole (nz - 1, nx - 1) marks the grid cells left out at
    portals; portals[(road id, sample)] is the height of the cut face there above the road."""
    seed, cell = world["seed"], world["cell"]
    x0, z0, x1, z1 = world["bounds"]
    nx = int(round((x1 - x0) / cell)) + 1
    nz = int(round((z1 - z0) / cell)) + 1
    X, Z = np.meshgrid(x0 + np.arange(nx) * cell, z0 + np.arange(nz) * cell)
    raw = dem.heights(X, Z, fill=np.nan)
    missing = int(np.isnan(raw).sum())
    if missing:
        low = float(np.nanmin(raw)) if missing < raw.size else 0.0
        if low < 30.0:
            # no elevation next to low ground: the sea (its bed a little under the water at 0)
            raw = np.where(np.isnan(raw), SEA_BED, raw)
        else:
            log(f"[japan] WARN no elevation for {missing} of {raw.size} grid vertices (tiles not in the cache? "
                f"build without --offline); they are set to the lowest height known")
            raw = np.where(np.isnan(raw), low, raw)
    H = _blur(raw)
    Wt = season_weights(H, X, Z, world["seasons"], seed)

    # --- lake: a bed under the water, the shore just above it
    lake_sd = np.full(X.shape, 1e9)
    water = Water()
    for lake in lakes:
        lp = lake["poly"]
        lvl = float(lake["level"])
        box = (X >= lp[:, 0].min() - 160) & (X <= lp[:, 0].max() + 160) & \
              (Z >= lp[:, 1].min() - 160) & (Z <= lp[:, 1].max() + 160)
        if box.any():
            # only the shoreline near the grid matters for distances
            a = lp
            b = np.roll(lp, -1, axis=0)
            near = (np.maximum(a[:, 0], b[:, 0]) > x0 - 200) & (np.minimum(a[:, 0], b[:, 0]) < x1 + 200) & \
                   (np.maximum(a[:, 1], b[:, 1]) > z0 - 200) & (np.minimum(a[:, 1], b[:, 1]) < z1 + 200)
            inside = geom.point_in_polygon(X[box], Z[box], lp)
            dl = np.full(inside.shape, 1e9)
            if near.any():
                bx, bz = X[box], Z[box]
                for k in np.nonzero(near)[0]:
                    e = b[k] - a[k]
                    L2 = max(float(e @ e), 1e-12)
                    t = np.clip(((bx - a[k, 0]) * e[0] + (bz - a[k, 1]) * e[1]) / L2, 0.0, 1.0)
                    dl = np.minimum(dl, np.hypot(bx - a[k, 0] - t * e[0], bz - a[k, 1] - t * e[1]))
            sd = np.where(inside, -dl, dl)
            lake_sd[box] = np.minimum(lake_sd[box], sd)
            hb = H[box]
            bed = lvl - lake.get("depth", 6.0) * geom.smoothstep(0.0, 60.0, -sd) - 0.4
            land = np.maximum(hb, lvl + 0.35 * geom.smoothstep(0.0, SHORE, sd))
            H[box] = np.where(sd < 0, np.minimum(hb, bed), land)
        if water.lake_poly is None:
            water = Water(lake_poly=lp, lake_level=lvl, lake=lake)

    # --- road cut and fill, every road in turn; the nearest road's fields
    best = np.full(X.shape, np.inf)
    best_edge = np.full(X.shape, np.inf)
    best_y = np.zeros(X.shape)
    best_flat = np.zeros(X.shape)
    best_open = np.zeros(X.shape, dtype=bool)
    road_seg = np.full(X.shape, -1, dtype=np.int64)
    road_id = np.full(X.shape, -1, dtype=np.int16)
    road_lat = np.zeros(X.shape)
    portal_v = []  # (road id, portal sample, vertex flags, road height there)
    step = 2
    for k, (rid, road) in enumerate(roads.items()):
        rf = geom.RoadField(X, Z, (x0, z0), cell)
        rf.add_polyline(road.pos[::step], road.dist[::step], radius=FIELD_RADIUS, closed=road.closed)
        near = np.isfinite(rf.dist)
        si = np.minimum(rf.seg[near] * step, len(road.pos) - 1)
        lat = rf.lat[near]
        hw = road.half_width[si]
        y_road = rf.y[near] - np.clip(lat, -hw, hw) * road.bank[si] - CARVE_DROP
        flat = hw + road.verge + FLAT_PAD
        hn = H[near]
        E = np.clip(BANK_MIN + BANK_RUN * np.abs(hn - y_road), BANK_MIN, BANK_MAX)
        tt = geom.smoothstep(flat, flat + E, rf.dist[near])
        cw = road.carve[si]
        tun = tunnels[rid][si]
        tt = 1.0 - (1.0 - tt) * cw
        hn = y_road + (hn - y_road) * tt
        # under a deck the ground stays clear of it, ramping up from the deck edge
        edge_d = np.maximum(rf.dist[near] - hw - road.verge, 0.0)
        cap = y_road - BRIDGE_CLEARANCE * (1.0 - cw) + edge_d * 0.85
        H[near] = np.where((cw < 1.0) & ~tun, np.minimum(hn, cap), hn)
        full_open = np.zeros(X.shape, dtype=bool)
        full_open[near] = cw >= 1.0
        full_y = np.zeros(X.shape)
        full_y[near] = y_road
        full_flat = np.zeros(X.shape)
        full_flat[near] = hw + road.verge
        ed = np.full(X.shape, np.inf)
        ed[near] = rf.dist[near] - hw
        best_edge = np.minimum(best_edge, ed)
        upd = rf.dist < best
        best[upd] = rf.dist[upd]
        best_y[upd] = full_y[upd]
        best_flat[upd] = full_flat[upd]
        best_open[upd] = full_open[upd]
        road_id[upd] = k
        road_lat[upd] = rf.lat[upd]
        segs = np.full(X.shape, -1, dtype=np.int64)
        segs[near] = si
        road_seg[upd] = segs[upd]
        # portals: the grid vertices around the plane where the cutting meets the hillside
        if tunnels[rid].any():
            for a, b in runs_of(tunnels[rid]):
                for p, lo, hi in ((a, a - 2, a + 3), (b - 1, b - 4, b + 1)):
                    flag = near & (segs >= lo) & (segs <= hi) & (np.abs(rf.lat) <= road.half_width[p] + PORTAL_HALF)
                    portal_v.append((rid, p, flag, float(road.pos[p, 1])))

    # --- beside every open road the ground is the nearest road's again (a later road's bank
    # must not lift or drop it), easing out over the flat strip
    m = np.isfinite(best) & best_open & (best <= best_flat + FLAT_PAD)
    t = geom.smoothstep(best_flat[m] + FLAT_PAD - 1.5, best_flat[m] + FLAT_PAD, best[m])
    H[m] = best_y[m] * (1.0 - t) + H[m] * t

    # --- and it never stands above a road on that road's level strip, whichever road is
    # nearest: where two stretches lie closer than the grid can put a slope between (stacked
    # hairpin legs, a side road climbing away beside its main road) the lower one keeps the
    # ground and the upper one stands on a retaining wall (japan.build_walls)
    _cap_under_roads(H, x0, z0, cell, roads, tunnels)

    # --- the ground stays under the mouths
    for pos, idx in caps:
        cap_under_mesh(H, x0, z0, cell, pos, idx, CARVE_DROP)

    far = np.maximum(_far_distance(best, cell), FIELD_RADIUS)
    road_dist = np.where(np.isfinite(best), best, far)
    road_edge = np.where(np.isfinite(best_edge), best_edge, far - 3.0)
    ter = Terrain(cell=cell, ox=x0, oz=z0, X=X, Z=Z, H=H, diag=cell_diag(nx - 1, nz - 1, seed),
                  road_dist=road_dist, road_edge=road_edge, road_lat=road_lat, road_seg=road_seg, road_id=road_id,
                  lake_sd=lake_sd, river_dist=np.full(X.shape, 1e9), river_y=np.zeros(X.shape), water=water,
                  lot_sd=np.full(X.shape, 1e9), edge=np.zeros(X.shape), weights=Wt)
    cleared = _clear_carriageways(ter, roads, tunnels)
    if cleared:
        log(f"[japan] ground lowered under {cleared} points of carriageway the passes above had left it over")
    # --- portal holes: of the cells around a portal, those that would stand in the bore's mouth
    # (part of them above the road, part below its crown) are left out; the headwall built over
    # the portal (japan.build_tunnel) replaces that face, up to `portals[(road, sample)]` m
    # above the road
    c00, c10, c01, c11 = H[:-1, :-1], H[:-1, 1:], H[1:, :-1], H[1:, 1:]
    cmin = np.minimum(np.minimum(c00, c10), np.minimum(c01, c11))
    cmax = np.maximum(np.maximum(c00, c10), np.maximum(c01, c11))
    hole = np.zeros(cmin.shape, dtype=bool)
    portals = {}
    for rid, p, flag, y in portal_v:
        touch = flag[:-1, :-1] | flag[1:, :-1] | flag[:-1, 1:] | flag[1:, 1:]
        cut = touch & (cmax > y + 0.4) & (cmin < y + PORTAL_CROWN)
        hole |= cut
        portals[(rid, p)] = float(cmax[cut].max() - y + 0.8) if cut.any() else 8.0
    return ter, hole, portals
