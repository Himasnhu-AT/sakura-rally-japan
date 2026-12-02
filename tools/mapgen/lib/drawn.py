"""A circuit drawn by hand as the compiler's input (docs/JAPAN.md, "A circuit of your own").

The game's drawing board writes a closed line in metres; the road is that line and the ground
under it is made up. This module stands in for the two real inputs of tools/mapgen/japan.py:
the road comes back in the shape of lib/osmlocal.py's answer (one closed way), the elevation
with lib/geo.py's Dem interface (noise instead of tiles). Everything after the inputs is the
compiler's own code, the same as for a real place, which is the point: a drawing is a quick
way to see what the rules make of a road they have never met.

A drawing (JSON):
  {"id": "...", "title": "...", "points": [[x, z], ...],   metres, +X east, +Z south, the loop
                                                           closes from the last point to the first
   "width": 7.0,                                           carriageway, metres
   "surface": "tarmac" | "gravel" | "dirt",
   "relief": "plain" | "hills" | "mountain",
   "seed": 1}
"""
from __future__ import annotations

import math

import numpy as np

from . import noise

BASE = 420.0  # m: the height the made-up ground lies around
# What the ground is made of. "height": metres the broad shapes rise and fall either side of
# BASE, "size": their width in metres; "ridge": metres of sharp crests on top, "ridge_size":
# their spacing; "autumn": the heights between which summer turns to autumn (None: summer only).
RELIEF = {
    "plain": {"height": 5.0, "size": 800.0, "ridge": 0.0, "ridge_size": 1.0, "autumn": None},
    "hills": {"height": 34.0, "size": 1100.0, "ridge": 0.0, "ridge_size": 1.0, "autumn": (BASE + 14.0, BASE + 30.0)},
    "mountain": {"height": 95.0, "size": 1900.0, "ridge": 70.0, "ridge_size": 1500.0,
                 "autumn": (BASE + 55.0, BASE + 105.0)},
}
SURFACES = {"tarmac": "asphalt", "gravel": "gravel", "dirt": "dirt"}  # the game's word: the map's tag
STEP = 8.0         # m between the points of the way
LENGTH_MIN = 300.0
EXTENT_MAX = 6000.0


def read(d: dict) -> dict:
    """The drawing with every field present and checked; raises ValueError with what is wrong."""
    pts = np.asarray(d.get("points", []), dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 4:
        raise ValueError("a circuit needs at least four points")
    if not np.isfinite(pts).all():
        raise ValueError("a point of the circuit is not a number")
    if np.hypot(*(pts[0] - pts[-1])) < 1e-6:
        pts = pts[:-1]
    if float((pts.max(axis=0) - pts.min(axis=0)).max()) > EXTENT_MAX:
        raise ValueError(f"the circuit is more than {EXTENT_MAX / 1000:.0f} km across")
    relief = str(d.get("relief", "hills"))
    surface = str(d.get("surface", "tarmac"))
    if relief not in RELIEF:
        raise ValueError(f"no relief '{relief}' (known: {', '.join(RELIEF)})")
    if surface not in SURFACES:
        raise ValueError(f"no surface '{surface}' (known: {', '.join(SURFACES)})")
    pts = _resample(pts - (pts.max(axis=0) + pts.min(axis=0)) / 2.0, STEP)
    length = float(np.hypot(*np.diff(np.vstack([pts, pts[:1]]), axis=0).T).sum())
    if length < LENGTH_MIN:
        raise ValueError(f"the circuit is {length:.0f} m long: {LENGTH_MIN:.0f} m is the least")
    return {"id": str(d.get("id", "circuit")), "title": str(d.get("title", "") or "Circuit"), "points": pts,
            "width": float(np.clip(float(d.get("width", 7.0)), 5.0, 14.0)), "surface": surface, "relief": relief,
            "seed": int(d.get("seed", 1)) % 65521, "length": length}


def _resample(pts: np.ndarray, step: float) -> np.ndarray:
    """The closed line through pts with a point every `step` metres (about), centred as given."""
    ring = np.vstack([pts, pts[:1]])
    d = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(ring, axis=0).T))])
    n = max(8, int(round(d[-1] / step)))
    s = np.arange(n) * (d[-1] / n)
    return np.stack([np.interp(s, d, ring[:, 0]), np.interp(s, d, ring[:, 1])], axis=1)


def box(drawing: dict, pad: float = 60.0) -> tuple:
    p = drawing["points"]
    return (float(p[:, 0].min() - pad), float(p[:, 1].min() - pad), float(p[:, 0].max() + pad), float(p[:, 1].max() + pad))


class Ground:
    """Made-up elevation with lib.geo.Dem's interface: broad fractal hills, and for a mountain
    sharp crests on top. The same seed gives the same ground, at any distance (the backdrop
    beyond the terrain is the same function)."""

    mosaics = (None,)  # one layer, as far as anything that counts Dem's layers is concerned

    def __init__(self, relief: str, seed: int) -> None:
        self.relief, self.seed, self.spec = relief, seed, RELIEF[relief]

    def load(self, *_box, **_kw) -> "Ground":
        return self

    def report(self) -> str:
        s = self.spec
        return (f"made up ({self.relief}, seed {self.seed}): {s['height']:.0f} m of relief over {s['size']:.0f} m"
                + (f", crests of {s['ridge']:.0f} m" if s["ridge"] > 0.0 else ""))

    def heights(self, x, z, fill: float = 0.0, only: int | None = None) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64)
        z = np.asarray(z, dtype=np.float64)
        s = self.spec
        h = BASE + s["height"] * 1.6 * noise.fbm(x, z, s["size"], octaves=5, seed=self.seed)
        if s["ridge"] > 0.0:
            # crests where the broad ground is already high: valleys stay open
            high = np.clip(0.5 + 0.9 * noise.fbm(x, z, s["size"] * 1.7, octaves=2, seed=self.seed + 31), 0.0, 1.0)
            h = h + s["ridge"] * high * (noise.ridged(x, z, s["ridge_size"], octaves=4, seed=self.seed + 57) - 0.35)
        return h


def answer(drawing: dict, frame) -> dict:
    """The drawing as the map would give it: {"elements": [one closed way]}."""
    p = drawing["points"]
    lat, lon = frame.latlon(p[:, 0], p[:, 1])
    geometry = [{"lat": float(a), "lon": float(b)} for a, b in zip(lat, lon)]
    nodes = list(range(1, len(p) + 1))
    tags = {"highway": "secondary", "name": drawing["title"], "surface": SURFACES[drawing["surface"]],
            "width": f"{drawing['width']:.2f}", "oneway": "yes"}
    return {"elements": [{"type": "way", "id": 1, "nodes": nodes + nodes[:1], "geometry": geometry + geometry[:1],
                          "tags": tags}]}


def autumn(drawing: dict) -> tuple:
    a = RELIEF[drawing["relief"]]["autumn"]
    return a if a is not None else (1e6, 2e6)


def extent(drawing: dict) -> float:
    p = drawing["points"]
    return float(math.hypot(*(p.max(axis=0) - p.min(axis=0))))
