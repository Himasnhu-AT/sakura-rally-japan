#!/usr/bin/env python3
"""Japan from real data: one place -> one world pack the game can drive (docs/JAPAN.md).

    memgate -- uv run --with numpy --with pillow python tools/mapgen/japan.py --place irohazaka

Reads a latitude/longitude box (PLACES), fetches and caches its elevation (GSI tiles) and its
roads and water (OpenStreetMap), and writes a version 2 pack like tools/mapgen/mapgen.py's:
  assets/maps/<place>/map.json, map.bin   read by scripts/world/map_world.gd
  docs/renders/map_<place>.png            top-down preview
Everything between the two is generated: roads are smoothed and levelled (lib/realroads.py),
the ground is cut and filled to them (lib/realterrain.py), and the roadside (rails, corner
signs, marker posts, bridges, tunnels) and the planting (trees, rocks, undergrowth by slope,
height and distance from the road) come from the same rule code as the authored world.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
import time
import zlib
from dataclasses import dataclass

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)

import mapgen as mg  # noqa: E402
from lib import drawn, geo, geom, junction, osmlocal, osmroads, realroads, realterrain, roadside, spans  # noqa: E402
from lib.cells import CellBuilder, Cells  # noqa: E402
from lib.corridor import SMASHABLE, WALLS, Corridor, enforce, format_survey, survey  # noqa: E402
from lib.meshpack import MeshBuilder, MeshPack  # noqa: E402
from lib.road import (SURFACES, _yaw_of, build_bridge, build_delineators, build_guardrails,  # noqa: E402
                      road_height_at, road_vertices)
from lib.scatter import Placer  # noqa: E402
from lib.terrain import chunk_mesh, chunk_mesh_far, grid_normals  # noqa: E402
from maps import momiji, world as authored  # noqa: E402

# The map data the compiler reads, in the game's own folder (it ships with the game): osm/ holds
# OpenStreetMap as one indexed file per region (lib/osmlocal.py), gsi/ the elevation tiles used
# so far. A .gdignore keeps the engine from importing any of it.
CACHE = os.path.join(REPO, "assets", "maps", "japan", "data")
CELL = 4.0
CELL_SIZE = 1000.0     # m: the streaming cell (lib/cells.py); a whole number of terrain chunks
SHEET_CELLS = 4        # a sheet, the unit baked on demand for anywhere in Japan, is 4 x 4 cells
SHEET_SIZE = SHEET_CELLS * CELL_SIZE
SHEET_MARGIN = 600.0   # m around a sheet compiled with it for context (a whole number of chunks)
SHEET_VERSION = 9      # written into sheet.json; a sheet of another version is baked again
WATER_MIN = 3000.0     # m2: smaller ponds are left out
WATER_FLAT = 2.5       # m: a body whose ground heights spread more than this is a river, not built
ROADS_MAX = 110.0      # km of road a sheet's window may hold: classes are taken from the top down while
                       # they fit (a mountain sheet gets its village streets, a city its main roads)
ROAD_ORDER = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential")
BUILDINGS_MAX = 7000   # per sheet: beyond it the ones nearest a road and the largest are kept
WALL_COLOURS = ("efe9dc", "e3dccb", "d8cfc0", "cfc8c8", "e9e4e0", "c9b9a3", "dfd5c5", "b9c2c4")
ROOF_COLOURS = ("4a4e5c", "5b4a45", "3f5560", "6b6f78", "7a4b3f", "39424e")
SHEET_AUTUMN = (800.0, 1150.0)
SEASON_STEP = 4        # a sheet's season grid keeps every 4th terrain vertex (16 m)
HORIZON_SHEETS = 4     # a horizon tile covers 4 x 4 sheets (16 km)
HORIZON_CELL = 100.0   # m between its vertices
HORIZON_SKIRT = 60.0
JAPAN = geo.Lambert()  # the national plane: its 1 km squares are the national cell grid
JAPAN_CLASSES = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified")
# named places to start at (latitude, longitude; the game starts on the road nearest to it)
STARTS = {
    "irohazaka": {"title": "Irohazaka", "jp": "いろは坂", "at": (36.7398, 139.5262)},
    "chuzenji": {"title": "Lake Chuzenji", "jp": "中禅寺湖", "at": (36.7392, 139.4915)},
    "haruna": {"title": "Mount Haruna", "jp": "榛名山", "at": (36.4706, 138.8790)},
    "hakone": {"title": "Hakone", "jp": "箱根", "at": (35.2046, 139.0245)},
    "aso": {"title": "Mount Aso", "jp": "阿蘇", "at": (32.8842, 131.0540)},
    "bihoro": {"title": "Bihoro Pass, Hokkaido", "jp": "美幌峠", "at": (43.6480, 144.2510)},
    # "rough": the title's Japan page marks the place experimental (docs/JAPAN.md, Limits: a
    # dense city's stacked expressways come out wrong)
    "tokyo": {"title": "Tokyo, Shibuya", "jp": "渋谷", "at": (35.6595, 139.7005), "rough": True},
    "kyoto": {"title": "Kyoto, Higashiyama", "jp": "京都", "at": (34.9949, 135.7850), "rough": True},
}
CELL_FAR_STEP = 4      # a cell's distant terrain keeps every 4th grid vertex (16 m)
CELL_FAR_SKIRT = 8.0   # m, its skirt
FAR_ROAD_STEP = 8      # m between the rows of a road's distant ribbon
CHUNK_CELLS = 50       # 200 m terrain chunks
NEAR_ROAD = 320.0      # m: chunks nearer to a road than this are fine (4 m), with their collider
FAR_SKIRT = 6.0        # m, skirt of a coarse chunk
FAR_EXTENT = 12000.0   # m of distant ground around the terrain
FAR_CELL = 90.0
FAR_TUCK = 60.0        # m the distant ground lies under the terrain where the two overlap
LAKE_CELL = 24.0
ROUTE_MIN = 120.0      # m: shorter roads are not routes
ATTRIBUTION = ["Elevation: Geospatial Information Authority of Japan (GSI) elevation tiles",
               "Roads and water: (c) OpenStreetMap contributors, ODbL"]

PLACES = {
    # Nikko: the two one-way Irohazaka roads (48 hairpins between them), the Akechidaira bypass
    # tunnel, the east shore of Lake Chuzenji and the road up to Hangetsuyama
    "irohazaka": {
        "title": "Irohazaka", "jp": "いろは坂",
        "bbox": (36.722, 139.478, 36.756, 139.535),   # south, west, north, east
        "classes": ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified"),
        "margin": 1200.0,
        "autumn": (950.0, 1250.0),
        "start": "第二いろは坂",
        "seed": 41,
    },
}

_GREENS = ["3f7d46", "4f8f4c", "356b45", "5d9a52", "2f6140", "6aa457", "3a744a"]
_CANOPY = {"near": 40.0, "far": 100.0, "scale": 30.0, "mask_scale": 170.0, "threshold": -0.6, "amount": 0.88,
           "rock_cover": 0.8}
AUTUMN = {"seed": 23, "palette": momiji.SPEC["palette"], "terrain": {"canopy": _CANOPY},
          "backdrop": momiji.SPEC["backdrop"], "materials": momiji.SPEC["materials"]}
SUMMER = {"seed": 37, "palette": dict(authored.MIDDLE["palette"], canopy=_GREENS), "terrain": {"canopy": _CANOPY},
          "backdrop": authored.MIDDLE["backdrop"], "materials": authored.MIDDLE["materials"]}

# Planting rules (lib/scatter.py): everything is placed by distance from the road edge, slope
# and a noise mask; the season weights (height) pick between the two sets.
_ROCKS = ["rock_a", "rock_b", "rock_c", "rock_d", "rock_e"]
_COMMON = [
    {"name": "bushes", "props": ["bush_a", "bush_b"], "spacing": 8.0, "density": 0.3, "road_min": 2.9,
     "road_max": 26.5, "slope_max": 42.0, "scale": (0.8, 1.3)},
    {"name": "rocks_slope", "props": _ROCKS, "spacing": 13.0, "density": 0.4, "road_min": 3.5, "road_max": 51.5,
     "slope_min": 22.0, "slope_max": 62.0, "scale": (0.7, 1.6), "sink": 0.3},
    {"name": "cliffs", "props": ["cliff_a", "cliff_b"], "spacing": 24.0, "density": 0.4, "road_min": 6.5,
     "road_max": 86.5, "slope_min": 40.0, "slope_max": 75.0, "scale": (0.8, 1.4), "sink": 0.8},
    {"name": "ferns", "props": ["fern"], "spacing": 5.5, "density": 0.3, "road_min": 2.5, "road_max": 40.0,
     "slope_max": 45.0, "occupy": False, "sink": 0.05},
    {"name": "grass", "props": ["grass_tuft"], "spacing": 3.6, "density": 0.4, "road_min": 2.3, "road_max": 28.0,
     "slope_max": 45.0, "occupy": False, "scale": (0.7, 1.4), "sink": 0.05},
    {"name": "logs", "props": ["log", "stump"], "spacing": 34.0, "density": 0.3, "road_min": 4.5,
     "road_max": 60.0, "slope_max": 30.0, "sink": 0.05},
]
RULES = {
    "autumn": [
        {"name": "maple_road", "props": ["maple_red", "maple_orange", "maple_yellow"], "weights": {"maple_red": 1.3},
         "spacing": 9.0, "density": 0.85, "road_min": 5.5, "road_max": 56.5, "road_peak": (8.5, 56.5),
         "slope_max": 44.0, "scale": (0.85, 1.25), "sink": 0.3},
        {"name": "cedar_forest", "props": ["cedar_a", "cedar_b"], "spacing": 9.0, "density": 0.8, "road_min": 12.5,
         "road_max": 170.0, "mask": {"scale": 150.0, "threshold": 0.05, "seed": 1, "sign": -1.0},
         "slope_max": 50.0, "scale": (0.85, 1.3), "sink": 0.3},
        {"name": "maple_forest", "props": ["maple_red", "maple_orange", "maple_yellow", "maple_green"],
         "weights": {"maple_green": 0.35}, "spacing": 10.0, "density": 0.6, "road_min": 8.5, "road_max": 220.0,
         "mask": {"scale": 150.0, "threshold": 0.05, "seed": 1, "soft": 0.2},
         "slope_max": 48.0, "scale": (0.9, 1.3), "sink": 0.3},
        {"name": "far_forest", "props": ["cedar_a", "cedar_b", "maple_red", "maple_orange", "maple_yellow"],
         "weights": {"maple_red": 0.5, "maple_orange": 0.6, "maple_yellow": 0.4}, "spacing": 17.0, "density": 0.55,
         "road_min": 150.0, "road_max": 300.0, "slope_max": 52.0, "scale": (1.0, 1.5), "sink": 0.4},
        {"name": "ginkgo", "props": ["ginkgo"], "spacing": 42.0, "density": 0.3, "road_min": 6.5, "road_max": 90.0,
         "slope_max": 30.0, "scale": (0.9, 1.2), "sink": 0.3},
    ] + _COMMON,
    "summer": [
        {"name": "green_road", "props": ["maple_green", "pine_a", "pine_b"], "weights": {"maple_green": 1.6},
         "spacing": 10.0, "density": 0.75, "road_min": 5.5, "road_max": 51.5, "road_peak": (8.5, 51.5),
         "slope_max": 44.0, "scale": (0.85, 1.25), "sink": 0.3},
        {"name": "forest", "props": ["cedar_a", "cedar_b", "maple_green"], "weights": {"maple_green": 0.5},
         "spacing": 9.0, "density": 0.8, "road_min": 9.5, "road_max": 220.0,
         "mask": {"scale": 170.0, "threshold": 0.0, "seed": 1, "sign": -1.0},
         "slope_max": 50.0, "scale": (0.85, 1.3), "sink": 0.3},
        {"name": "far_forest", "props": ["cedar_a", "cedar_b", "pine_a", "maple_green"], "weights": {"maple_green": 0.4},
         "spacing": 17.0, "density": 0.55, "road_min": 150.0, "road_max": 300.0, "slope_max": 52.0,
         "scale": (1.0, 1.5), "sink": 0.4},
        {"name": "bamboo", "props": ["bamboo_clump"], "spacing": 14.0, "density": 0.35, "road_min": 5.5,
         "road_max": 70.0, "mask": {"scale": 120.0, "threshold": 0.25, "seed": 5}, "slope_max": 30.0,
         "scale": (0.9, 1.2), "sink": 0.2},
        {"name": "flowers", "props": ["flowers_patch"], "spacing": 6.0, "density": 0.25, "road_min": 2.3,
         "road_max": 24.0, "slope_max": 35.0, "occupy": False, "scale": (0.8, 1.3), "sink": 0.05},
    ] + _COMMON,
}

TUNNEL_WALL = "8d8f96"
TUNNEL_ROOF = "6f7079"
PORTAL = "a9aaae"


_LOG = None


# what the game's loading card says while a sheet is made: the stage that follows each lap
NEXT_STEP = {"roads": "Shaping the terrain", "terrain": "Building the roadside", "signs": "Placing buildings",
             "buildings": "Planting trees", "dressing": "Painting the ground", "paint": "Writing the map"}


def step(text: str) -> None:
    """A line for the player: the game shows the last "STEP ..." line of a sheet's log."""
    log(f"STEP {text}")


def log(msg: str) -> None:
    print(f"[japan] {msg}", flush=True)
    if _LOG is not None:
        _LOG.write(msg + "\n")
        _LOG.flush()


# ---------------------------------------------------------------------- water

def _rings(osm: dict, frame) -> list[np.ndarray]:
    """Closed outlines (n, 2) of natural=water: closed ways, and relations' outer members joined
    end to end."""
    out = []
    for el in osm["elements"]:
        if el.get("tags", {}).get("natural") != "water":
            continue
        parts = []
        if el["type"] == "way" and "geometry" in el:
            parts = [el["geometry"]]
        elif el["type"] == "relation":
            parts = [m["geometry"] for m in el.get("members", [])
                     if m.get("type") == "way" and m.get("role", "outer") != "inner" and "geometry" in m]
        parts = [[(g["lat"], g["lon"]) for g in p] for p in parts if len(p) > 1]
        while parts:
            ring = list(parts.pop(0))
            grew = True
            while grew and ring[0] != ring[-1]:
                grew = False
                for k, p in enumerate(parts):
                    if p[0] == ring[-1]:
                        ring += p[1:]
                    elif p[-1] == ring[-1]:
                        ring += p[::-1][1:]
                    else:
                        continue
                    parts.pop(k)
                    grew = True
                    break
            if len(ring) > 3 and ring[0] == ring[-1]:
                x, z = frame.xz(np.array([q[0] for q in ring[:-1]]), np.array([q[1] for q in ring[:-1]]))
                out.append(np.stack([x, z], axis=1))
    return out


def _area(poly: np.ndarray) -> float:
    x, z = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(z, -1)) - np.dot(z, np.roll(x, -1))))


def _thin(poly: np.ndarray, step: float) -> np.ndarray:
    keep = [0]
    for k in range(1, len(poly)):
        if float(np.hypot(*(poly[k] - poly[keep[-1]]))) >= step:
            keep.append(k)
    return poly[keep]


def find_waters(osm: dict, frame, bounds, dem) -> list:
    """The still bodies of water reaching into the terrain, the largest first: [{"poly",
    "level", "area", "depth"}]. A body whose surface is not level (a river drawn as an area)
    is left out: a sheet of water can only be flat."""
    x0, z0, x1, z1 = bounds
    out = []
    for ring in _rings(osm, frame):
        if ring[:, 0].max() < x0 or ring[:, 0].min() > x1 or ring[:, 1].max() < z0 or ring[:, 1].min() > z1:
            continue
        a = _area(ring)
        if a < WATER_MIN:
            continue
        poly = _thin(ring, 10.0 if a > 40000.0 else 4.0)
        if len(poly) < 4:
            continue
        # the level: the 10 m grid carries the water surface; sample it inside the outline
        gx, gz = np.meshgrid(np.linspace(poly[:, 0].min(), poly[:, 0].max(), 40),
                             np.linspace(poly[:, 1].min(), poly[:, 1].max(), 40))
        ins = geom.point_in_polygon(gx, gz, poly) & (gx > x0) & (gx < x1) & (gz > z0) & (gz < z1)
        h = dem.heights(gx[ins], gz[ins], only=len(dem.mosaics) - 1) if ins.any() else np.array([])
        h = h[np.isfinite(h)]
        if len(h) < 3 or float(np.percentile(h, 90) - np.percentile(h, 10)) > WATER_FLAT:
            continue
        out.append({"poly": poly, "level": float(np.percentile(h, 20)), "area": a, "depth": 6.0 if a > 40000.0 else 2.0})
    return sorted(out, key=lambda w: -w["area"])


def emit_lake(pack: MeshPack, ter, lake: dict, bounds, far_bounds) -> dict:
    """The water sheet over the whole outline (it runs on beyond the terrain, over the distant
    ground), tinted by depth where the terrain is under it."""
    poly, lvl = lake["poly"], lake["level"]
    fx0, fz0, fx1, fz1 = far_bounds
    xs = np.arange(max(poly[:, 0].min() - LAKE_CELL, fx0), min(poly[:, 0].max() + LAKE_CELL, fx1) + LAKE_CELL, LAKE_CELL)
    zs = np.arange(max(poly[:, 1].min() - LAKE_CELL, fz0), min(poly[:, 1].max() + LAKE_CELL, fz1) + LAKE_CELL, LAKE_CELL)
    GX, GZ = np.meshgrid(xs, zs)
    ins = geom.point_in_polygon(GX, GZ, poly)
    cell_keep = ins[:-1, :-1] | ins[:-1, 1:] | ins[1:, :-1] | ins[1:, 1:]
    grow = cell_keep.copy()  # one more ring of cells: the sheet reaches under the shore
    grow[1:, :] |= cell_keep[:-1, :]
    grow[:-1, :] |= cell_keep[1:, :]
    grow[:, 1:] |= cell_keep[:, :-1]
    grow[:, :-1] |= cell_keep[:, 1:]
    x0, z0, x1, z1 = bounds
    on_ter = (GX >= x0) & (GX <= x1) & (GZ >= z0) & (GZ <= z1)
    depth = np.where(on_ter, np.clip((lvl - ter.height_at(GX, GZ)) / 4.0, 0.0, 1.0), 1.0).ravel()
    nzv, nxv = GX.shape
    pos = np.stack([GX.ravel(), np.full(GX.size, lvl), GZ.ravel()], axis=1)
    j, i = np.nonzero(grow)
    a = j * nxv + i
    b, c, d = a + 1, a + nxv + 1, a + nxv
    idx = np.stack([a, b, c, a, c, d], axis=1).ravel()
    pack.add("lake", pos, idx, col=np.stack([depth, depth, depth, np.ones_like(depth)], axis=1),
             uv=pos[:, [0, 2]] * 0.02, material="water", nrm=np.tile([0.0, 1.0, 0.0], (len(pos), 1)))
    shore = _thin(poly, 20.0)
    return {"lake": {"level": round(lvl, 2), "poly": [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in shore]},
            "rivers": []}


# ---------------------------------------------------------------------- terrain meshes

def emit_terrain(cells: Cells, ter, rgba: np.ndarray, hole: np.ndarray) -> dict:
    """Per cell of the core, near: chunks near a road fine with their collider and a coarse copy
    for the distance, the rest coarse only, its collider too (a car that gets that far still
    lands on ground). Far: the whole cell's terrain as one coarse mesh. The terrain grid may
    reach beyond the core (a sheet's margin); that part is not written."""
    normals = grid_normals(ter)
    cs = CHUNK_CELLS
    ncx, ncz = ter.nx - 1, ter.nz - 1
    stats = {"near": [0, 0], "far": [0, 0], "coarse": [0, 0], "cell_far": [0, 0]}

    def add(name, mesh, kind, key, **kw):
        pos, col, nrm, idx = mesh
        cells.add(name, pos, idx, key=key, col=col, nrm=nrm, material="terrain", **kw)
        stats[kind][0] += 1
        stats[kind][1] += len(idx) // 3

    n = int(round(cells.size / ter.cell))
    io = int(round((cells.x0 - ter.ox) / ter.cell))
    jo = int(round((cells.z0 - ter.oz) / ter.cell))
    for kj in range(cells.nz):
        for ki in range(cells.nx):
            i0, j0 = io + ki * n, jo + kj * n
            add(f"far_{ki}_{kj}", chunk_mesh_far(ter, i0, i0 + n, j0, j0 + n, rgba, normals,
                                               CELL_FAR_STEP, CELL_FAR_SKIRT), "cell_far", (ki, kj), far=True)
    for cj in range(0, ncz, cs):
        for ci in range(0, ncx, cs):
            i1, j1 = min(ncx, ci + cs), min(ncz, cj + cs)
            name = f"terrain_{ci // cs}_{cj // cs}"
            key = cells.key_of(ter.ox + (ci + cs / 2) * ter.cell, ter.oz + (cj + cs / 2) * ter.cell)
            if key is None:
                continue
            if float(ter.road_dist[cj:j1 + 1, ci:i1 + 1].min()) >= NEAR_ROAD:
                add(name, chunk_mesh_far(ter, ci, i1, cj, j1, rgba, normals, mg.FAR_STEP, FAR_SKIRT), "coarse", key,
                    collide="trimesh", surface="grass")
                continue
            pos, col, nrm, idx = chunk_mesh(ter, ci, i1, cj, j1, rgba, normals)
            keep = ~hole[cj:j1, ci:i1].ravel()
            if not keep.all():
                idx = idx.reshape(-1, 6)[keep].ravel()
            add(name, (pos, col, nrm, idx), "near", key, collide="trimesh", surface="grass",
                visibility=[0.0, mg.NEAR_END])
            add(name + "_far", chunk_mesh_far(ter, ci, i1, cj, j1, rgba, normals, mg.FAR_STEP, mg.FAR_SKIRT), "far",
                key, visibility=[mg.NEAR_END, 0.0])
    return stats


def emit_far_roads(cells: Cells, roads: dict, built: dict, tunnels: dict, colour) -> int:
    """Every road as a plain ribbon for the far files: a row every FAR_ROAD_STEP m, edge to
    edge, a little over the ground, so the hairpins on the far side of a valley are there
    before their cells are."""
    mb = CellBuilder(cells)
    for rid, road in roads.items():
        on = built[rid] & ~tunnels[rid]  # built: what this region writes of the road
        for a, b in realroads.runs_of(on):
            ii = list(range(a, b - 1, FAR_ROAD_STEP)) + [b - 1]
            if len(ii) < 2:
                continue
            hw = road.half_width[ii] + 0.4
            left = road.pos[ii] - np.column_stack([road.right[ii, 0] * hw, np.full(len(ii), -0.5), road.right[ii, 1] * hw])
            right = road.pos[ii] + np.column_stack([road.right[ii, 0] * hw, np.full(len(ii), 0.5), road.right[ii, 1] * hw])
            for k in range(len(ii) - 1):
                mb.add(np.array([left[k], right[k], right[k + 1], left[k + 1]]),
                       np.array([0, 1, 2, 0, 2, 3, 0, 2, 1, 0, 3, 2]), colour)
    return mb.flush("far_roads", far=True, material="props_vc", collide="none")


def emit_far(pack: MeshPack, frame, ter, bounds, lake: dict | None, weights_cfg: dict, seed: int,
             offline: bool, ground=None) -> tuple:
    """The real mountains around the terrain, from the 10 m grid at a low zoom, as the backdrop:
    FAR_EXTENT m on every side, tucked under the terrain where they overlap. `ground`: the
    elevation to use instead (a drawn circuit's made-up ground)."""
    x0, z0, x1, z1 = bounds
    fb = (x0 - FAR_EXTENT, z0 - FAR_EXTENT, x1 + FAR_EXTENT, z1 + FAR_EXTENT)
    dem = ground if ground is not None else geo.Dem(frame, CACHE, layers=(("dem_png", 12),), offline=offline).load(*fb)
    xs = np.arange(fb[0], fb[2] + FAR_CELL, FAR_CELL)
    zs = np.arange(fb[1], fb[3] + FAR_CELL, FAR_CELL)
    X, Z = np.meshgrid(xs, zs)
    H = dem.heights(X, Z)
    inside = (X > x0 + FAR_CELL) & (X < x1 - FAR_CELL) & (Z > z0 + FAR_CELL) & (Z < z1 - FAR_CELL)
    Hm = np.where(inside, H - FAR_TUCK, H)
    if lake is not None:
        Hm = np.where(geom.point_in_polygon(X, Z, lake["poly"]), Hm - 5.0, Hm)
    deep = (X > x0 + 3 * FAR_CELL) & (X < x1 - 3 * FAR_CELL) & (Z > z0 + 3 * FAR_CELL) & (Z < z1 - 3 * FAR_CELL)
    W = realterrain.season_weights(H, X, Z, weights_cfg, seed)
    d = np.maximum(np.maximum(x0 - X, X - x1), np.maximum(z0 - Z, Z - z1))
    tfar = geom.smoothstep(0.0, 0.8 * FAR_EXTENT, d)
    col = np.zeros(X.shape + (3,))
    for k, spec in ((1, SUMMER), (2, AUTUMN)):
        bd = spec["backdrop"]
        col += W[..., k:k + 1] * mg.mix(mg.lin(bd["color"]), mg.lin(bd.get("color_far", bd["color"])), tfar)
    nzv, nxv = X.shape
    jj, ii = np.nonzero(~(deep[:-1, :-1] & deep[1:, :-1] & deep[:-1, 1:] & deep[1:, 1:]))
    v00 = jj * nxv + ii
    v10, v01, v11 = v00 + 1, v00 + nxv, v00 + nxv + 1
    idx = np.stack([v00, v10, v11, v00, v11, v01], axis=1).ravel()
    pos = np.stack([X.ravel(), Hm.ravel(), Z.ravel()], axis=1)
    pack.add("backdrop", pos, idx, col=np.concatenate([col.reshape(-1, 3), np.ones((len(pos), 1))], axis=1),
             material="backdrop")
    return fb, len(idx) // 3, float(H.max())


# ---------------------------------------------------------------------- retaining walls

WALL_DROP = 0.8     # m the ground lies below the verge before a wall is built
WALL_OUT = 0.9      # m beyond the verge the wall's face stands (under the ribbon's skirt)


def build_walls(road, ter, built: np.ndarray, tunnel: np.ndarray, mb: MeshBuilder, boxes: list, stone, dark) -> float:
    """Retaining walls under the road's edges wherever the ground beside it lies well below the
    verge (stacked hairpin legs, fills on a steep slope): the face from the verge down into the
    ground, in courses of two shades, with a collider where it is tall enough to drive into.
    Returns the metres of wall built."""
    n = len(road.pos)
    ii = np.arange(n)
    total = 0.0
    for side in (-1.0, 1.0):
        lat = side * (road.half_width + road.verge + WALL_OUT)
        px = road.pos[:, 0] + road.right[:, 0] * lat
        pz = road.pos[:, 2] + road.right[:, 1] * lat
        top = road_height_at(road, ii, lat) - 0.25
        g = np.minimum.reduce([ter.height_at(px + road.right[:, 0] * side * d, pz + road.right[:, 1] * side * d)
                               for d in (0.6, 2.2, 4.0)])
        need = built & ~tunnel & (road.bridge == "") & (top - g > WALL_DROP)
        for a, b in realroads.runs_of(need):
            if b - a < 3:
                continue
            idx = list(range(a, b - 1, 2)) + [b - 1]
            for k in range(len(idx) - 1):
                i0, i1 = idx[k], idx[k + 1]
                p0 = np.array([px[i0], top[i0], pz[i0]])
                p1 = np.array([px[i1], top[i1], pz[i1]])
                q0 = np.array([px[i0], g[i0] - 0.7, pz[i0]])
                q1 = np.array([px[i1], g[i1] - 0.7, pz[i1]])
                mb.add(np.array([p0, p1, q1, q0]), np.array([0, 1, 2, 0, 2, 3, 0, 2, 1, 0, 3, 2]),
                       stone if (i0 // 4) % 2 == 0 else dark)
                L = float(np.hypot(p1[0] - p0[0], p1[2] - p0[2]))
                total += L
                h = float(max(top[i0] - g[i0], top[i1] - g[i1]))
                if h > 1.2 and L > 1e-3:
                    mid = (p0 + p1) / 2
                    yaw = float(np.arctan2(-(p1[0] - p0[0]), -(p1[2] - p0[2])))
                    boxes.append([round(float(mid[0]), 3), round(float(mid[1] - (h + 0.7) / 2), 3), round(float(mid[2]), 3),
                                  0.5, round(h + 0.7, 3), round(L + 0.2, 3), round(yaw, 4)])
    return total


# ---------------------------------------------------------------------- tunnels

def _bore(w: float) -> list:
    """The bore's cross-section (lateral, height above the road) for inner half width w."""
    return [(-w, -1.0), (-w, 4.2), (-0.55 * w, 5.7), (0.0, 6.2), (0.55 * w, 5.7), (w, 4.2), (w, -1.0)]


def build_tunnel(road, a: int, b: int, mb: MeshBuilder, boxes: list, tops: tuple) -> None:
    """A tunnel over samples [a, b): the bore (walls and an arched roof, seen from inside), a
    walkway each side over the road's verge, wall colliders, and at each portal a headwall cut
    to the bore's arch, as high as the cut face behind it (`tops`, m above the road at the two
    ends), with a sill in front and a ledge behind that close the ground around the hole."""
    n = len(road.pos)
    a0, b0 = max(a - 1, 0), min(b, n - 1)
    idxs = list(range(a0, b0, 2)) + [b0]
    wall, roof, portal = mg.lin(TUNNEL_WALL), mg.lin(TUNNEL_ROOF), mg.lin(PORTAL)
    rings = []
    for i in idxs:
        w = road.half_width[i] + road.verge + 0.2
        p, r = road.pos[i], road.right[i]
        rings.append(np.array([(p[0] + r[0] * l, p[1] + h, p[2] + r[1] * l) for l, h in _bore(w)]))
    for k in range(len(rings) - 1):
        axis = (road.pos[idxs[k]] + road.pos[idxs[k + 1]]) / 2 + np.array([0.0, 2.6, 0.0])
        for m in range(6):
            quad = [rings[k][m], rings[k][m + 1], rings[k + 1][m + 1], rings[k + 1][m]]
            tris = []
            for t in ((0, 1, 2), (0, 2, 3)):
                A, B, C = quad[t[0]], quad[t[1]], quad[t[2]]
                # front faces look at the bore's axis
                if float(np.cross(C - A, B - A) @ (axis - (A + B + C) / 3)) < 0:
                    t = (t[0], t[2], t[1])
                tris += list(t)
            mb.add(np.array(quad), np.array(tris), wall if m in (0, 5) else roof)
        i0, i1 = idxs[k], idxs[k + 1]
        d = road.pos[i1] - road.pos[i0]
        L = float(np.hypot(d[0], d[2]))
        if L < 1e-3:
            continue
        yaw = float(np.arctan2(-d[0], -d[2]))
        pitch = float(np.arctan2(d[1], L))
        mid = (road.pos[i0] + road.pos[i1]) / 2
        for side in (-1.0, 1.0):
            # the walkway: a kerb from the carriageway edge to the wall
            wk = road.verge + 0.2
            latk = side * (road.half_width[i0] + wk / 2 + 0.05)
            mb.box((mid[0] + road.right[i0, 0] * latk, mid[1] - 0.02, mid[2] + road.right[i0, 1] * latk),
                   (wk - 0.1, 0.36, L + 0.06), yaw, portal, pitch=pitch)
            lat = side * (road.half_width[i0] + road.verge + 0.5)
            boxes.append([round(float(mid[0] + road.right[i0, 0] * lat), 3), round(float(mid[1] + 2.0), 3),
                          round(float(mid[2] + road.right[i0, 1] * lat), 3), 0.6, 6.0, round(L + 0.3, 3),
                          round(yaw, 4)])
    for (i, out), top in zip(((a0, -1.0), (b0, 1.0)), tops):
        p, r, f = road.pos[i], road.right[i], road.fwd[i]
        w = road.half_width[i] + road.verge + 0.2
        W, T = w + 6.6, float(np.clip(top, 7.6, 60.0))
        yaw = _yaw_of(f)
        c = np.array([p[0] + f[0] * out * 0.4, p[1], p[2] + f[1] * out * 0.4])

        def at(lat: float, h: float, along: float = 0.0) -> np.ndarray:
            return np.array([c[0] + r[0] * lat + f[0] * out * along, c[1] + h, c[2] + r[1] * lat + f[1] * out * along])

        inner = _bore(w)
        outer = [(-W, -1.5), (-W, T), (-0.55 * w, T), (0.0, T), (0.55 * w, T), (W, T), (W, -1.5)]
        for k in range(6):
            quad = np.array([at(*inner[k]), at(*inner[k + 1]), at(*outer[k + 1]), at(*outer[k])])
            # a single face seen from both sides
            mb.add(quad, np.array([0, 1, 2, 0, 2, 3, 0, 2, 1, 0, 3, 2]), portal)
        mb.box(at(0.0, T + 0.2), (2.0 * W + 0.8, 0.5, 1.0), yaw, wall)                    # coping
        mb.box(at(0.0, -0.62, 3.0), (2.0 * W, 0.6, 6.4), yaw, wall)                       # sill in front
        mb.box(at(0.0, T - 0.3, -4.2), (2.0 * W, 0.6, 8.4), yaw, wall)                    # ledge behind
        for side in (-1.0, 1.0):
            q = at(side * (w + W) / 2.0, (T - 1.5) / 2.0)
            boxes.append([round(float(q[0]), 3), round(float(q[1]), 3), round(float(q[2]), 3), round(W - w, 3),
                          round(T + 1.5, 3), 0.8, round(float(yaw), 4)])


# ---------------------------------------------------------------------- preview

def preview(place: str, ter, rgba, roads: dict, info: dict, tunnels: dict, built: dict, mouths: list,
            lake: dict | None, routes: dict, out: str = "") -> None:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        log("pillow missing: no preview")
        return
    st = 2
    H = ter.H[::st, ::st]
    gz, gx = np.gradient(H, ter.cell * st)
    shade = np.clip(0.78 + 0.9 * (-gx * 0.6 - gz * 0.6), 0.45, 1.15)
    img = np.clip(mg.to_srgb(rgba[::st, ::st, :3]) * shade[..., None], 0, 1)
    if lake is not None:
        wet = ter.lake_sd[::st, ::st] < 0
        img[wet] = np.array([0.33, 0.62, 0.74])
    im = Image.fromarray((img * 255).astype(np.uint8))
    dr = ImageDraw.Draw(im)
    s = 1.0 / (ter.cell * st)

    def px(p):
        return ((p[0] - ter.ox) * s, (p[2] - ter.oz) * s)

    colours = {"trunk": (40, 36, 60), "primary": (40, 36, 60), "secondary": (70, 62, 86), "tertiary": (96, 88, 108)}
    for rid, road in roads.items():
        c = colours.get(info[rid]["class"], (120, 112, 128))
        wpx = max(2, int(round(2 * float(road.half_width.mean()) * s * 1.6)))
        for a, b in realroads.runs_of(built[rid]):
            seg = np.arange(a, b)
            for kind, m, colr in (("open", ~tunnels[rid][seg] & (road.bridge[seg] == ""), c),
                                  ("bridge", road.bridge[seg] != "", (214, 80, 52)),
                                  ("tunnel", tunnels[rid][seg], (235, 235, 240))):
                for a2, b2 in realroads.runs_of(m):
                    pts = [px(road.pos[i]) for i in seg[a2:b2:3]] + [px(road.pos[seg[b2 - 1]])]
                    if len(pts) > 1:
                        dr.line(pts, fill=colr, width=wpx if kind != "tunnel" else 1)
    for m in mouths:
        x, y = px(roads[m.side].pos[m.J.clear_i])
        dr.ellipse((x - 3, y - 3, x + 3, y + 3), outline=(255, 214, 80))
    for rid, r in routes.items():
        x, y = px(r["spawn"]["pos"])
        dr.rectangle((x - 2, y - 2, x + 2, y + 2), fill=(60, 220, 120))
    out = out or os.path.join(REPO, "docs", "renders", f"map_{place}.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    im.save(out)
    log(f"preview {out} ({im.size[0]}x{im.size[1]})")


# ---------------------------------------------------------------------- build

@dataclass
class Region:
    """What one run of the compiler covers. `roads_box`: ways are taken inside it. `bounds`: the
    terrain is computed over it. `core`: what is written. For a place the three nest with a
    margin of bare terrain around the roads and everything is written; for a sheet of the
    national grid the core is the sheet and the rest is context only."""
    id: str
    proj: object
    roads_box: tuple
    bounds: tuple
    core: tuple
    classes: tuple
    autumn: tuple
    seed: int
    title: str = ""
    jp: str = ""
    start: str = ""
    sheet: tuple | None = None
    drawing: dict | None = None  # a circuit drawn by hand (lib/drawn.py): its road and a made-up ground


def place_region(place: str) -> Region:
    P = PLACES[place]
    s, w, n, e = P["bbox"]
    frame = geo.Frame((s + n) / 2.0, (w + e) / 2.0)
    bx, bz = frame.xz(np.array([s, n]), np.array([w, e]))
    box = (float(bx[0]), float(bz[1]), float(bx[1]), float(bz[0]))
    c = CELL_SIZE  # the terrain is a whole number of cells
    margin = P.get("margin", 1200.0)
    bounds = (math.floor((box[0] - margin) / c) * c, math.floor((box[1] - margin) / c) * c,
              math.ceil((box[2] + margin) / c) * c, math.ceil((box[3] + margin) / c) * c)
    return Region(id=place, proj=frame, roads_box=box, bounds=bounds, core=bounds, classes=P["classes"],
                  autumn=P["autumn"], seed=P.get("seed", 1), title=P["title"], jp=P.get("jp", ""),
                  start=P.get("start", ""))


def circuit_region(drawing: dict) -> Region:
    """A drawn circuit (lib.drawn.read) as a place: its line is the one road, with a margin of
    made-up ground around it, on a whole number of cells."""
    box = drawn.box(drawing)
    c, margin = CELL_SIZE, 700.0
    bounds = (math.floor((box[0] - margin) / c) * c, math.floor((box[1] - margin) / c) * c,
              math.ceil((box[2] + margin) / c) * c, math.ceil((box[3] + margin) / c) * c)
    return Region(id=drawing["id"], proj=geo.Frame(36.0, 138.0), roads_box=box, bounds=bounds, core=bounds,
                  classes=("secondary",), autumn=drawn.autumn(drawing), seed=drawing["seed"], title=drawing["title"],
                  start=drawing["title"], drawing=drawing)


def sheet_region(si: int, sj: int) -> Region:
    core = (si * SHEET_SIZE, sj * SHEET_SIZE, (si + 1) * SHEET_SIZE, (sj + 1) * SHEET_SIZE)
    m = SHEET_MARGIN
    bounds = (core[0] - m, core[1] - m, core[2] + m, core[3] + m)
    return Region(id=f"{si}_{sj}", proj=JAPAN, roads_box=bounds, bounds=bounds, core=core, classes=JAPAN_CLASSES,
                  autumn=SHEET_AUTUMN, seed=(si * 7919 + sj * 104729) % 65521, sheet=(si, sj))


def compile_region(R: Region, out_dir: str, res_dir: str, offline: bool = False) -> dict:
    """Compiles region R and writes it under out_dir: a place as map.json + map.bin + cells, a
    sheet as sheet.json + sheet.bin + cells. Returns what was written, in numbers."""
    t0 = time.time()
    timings = {}

    def lap(key: str) -> None:
        timings[key] = round(time.time() - t0 - sum(timings.values()), 1)
        if key in NEXT_STEP:
            step(NEXT_STEP[key])

    seed = R.seed
    manifest = mg.load_manifest()
    box, bounds, core = R.roads_box, R.bounds, R.core
    log(f"{R.id}: written {core[2] - core[0]:.0f} x {core[3] - core[1]:.0f} m, terrain "
        f"{bounds[2] - bounds[0]:.0f} x {bounds[3] - bounds[1]:.0f} m at {CELL} m")

    def in_core(x, z, pad: float = 0.0):
        return (x >= core[0] - pad) & (x <= core[2] + pad) & (z >= core[1] - pad) & (z <= core[3] + pad)

    # ------------------------------------------------------------------ inputs
    if R.drawing is not None:
        # a drawn circuit: the road is the drawing and the ground is made up; nothing is read
        step("Reading the drawing")
        osm = drawn.answer(R.drawing, R.proj)
        lap("osm")
        dem = drawn.Ground(R.drawing["relief"], seed)
        log(f"drawing: {R.drawing['length']:.0f} m, {R.drawing['width']:.1f} m of {R.drawing['surface']}")
    else:
        os.makedirs(CACHE, exist_ok=True)
        open(os.path.join(CACHE, ".gdignore"), "a").close()  # the engine must not import the cached tiles
        step("Reading roads and buildings")
        ll = geo.box_latlon(R.proj, *box)
        osmlocal.ensure(CACHE, ll, log, step, offline)  # a region not in the folder yet is fetched now, once
        osm = osmlocal.query(CACHE, ll)
        lap("osm")
        step("Reading the elevation")
        dem = geo.Dem(R.proj, CACHE, offline=offline).load(*bounds)
    log(f"elevation: {dem.report()}")
    lap("elevation")
    step("Building the roads")

    # ------------------------------------------------------------------ roads and junctions
    classes = R.classes
    if R.sheet is not None:
        # classes from the top down while they fit in ROADS_MAX: a mountain sheet gets its village
        # streets, a city (hundreds of kilometres of street in a sheet) its main roads
        km = {c: osmroads.class_length(osm, R.proj, box, c) / 1000.0 for c in ROAD_ORDER}
        classes, total_km = [], 0.0
        for c in ROAD_ORDER:
            if km[c] <= 0.0:
                continue
            if classes and total_km + km[c] > ROADS_MAX:
                break
            classes.append(c)
            total_km += km[c]
        classes = tuple(classes)
        log("roads in the window by class (km): " + ", ".join(f"{c} {v:.0f}" for c, v in km.items() if v > 0)
            + f"; taken: {', '.join(classes) or 'none'}")
    # tunnels and bridges for a wide box round the window (a sheet: its horizon tile and 4 km,
    # so the sixteen sheets of a tile share one cached answer)
    if R.sheet is not None:
        hs = HORIZON_SHEETS * SHEET_SIZE
        hx, hz = math.floor(core[0] / hs) * hs, math.floor(core[1] / hs) * hs
        wide = (hx - 4000.0, hz - 4000.0, hx + hs + 4000.0, hz + hs + 4000.0)
    else:
        wide = (box[0] - 4000.0, box[1] - 4000.0, box[2] + 4000.0, box[3] + 4000.0)
    span_y = spans.profiles(osm, R.proj, box, CACHE, offline, wide=wide, fetch=lambda b: osmlocal.query(
        CACHE, geo.box_latlon(R.proj, *b), (osmlocal.ROADS,), spans_only=True))
    chains = osmroads.build_chains(osm, R.proj, box, classes, span_y)
    roads, info, joins, fixes = realroads.build_roads(chains, dem)
    tunnels = {rid: realroads.find_tunnels(r, info[rid]["osm_tunnel"], dem) for rid, r in roads.items()}
    for rid, r in roads.items():
        r.carve[tunnels[rid]] = 0.0
    Js = []
    for sid, end, tid in joins:
        J = realroads.find_mouth(roads[sid], roads[tid], end, tid)
        if J is None:
            continue
        realroads.level_side(roads[sid], roads[tid], J)
        Js.append((sid, J))
    for sid, J in Js:
        realroads.pin_mouth(roads[sid], roads[J.loop_id], J)
    verts = {rid: road_vertices(r) for rid, r in roads.items()}
    built = {rid: np.ones(len(r.pos), dtype=bool) for rid, r in roads.items()}
    keep = {rid: np.zeros((len(r.pos), 2), dtype=bool) for rid, r in roads.items()}
    skips = {rid: [] for rid in roads}
    mouths = []
    for sid, J in Js:
        S, T = roads[sid], roads[J.loop_id]
        m = realroads.mouth_mesh(S, T, J, verts[sid][0], verts[sid][1], verts[J.loop_id][0], sid)
        if J.end == "start":
            built[sid][:J.clear_i] = False
        else:
            built[sid][J.clear_i + 1:] = False
        realroads.keep_clear(S, T, J, keep[sid], keep[J.loop_id], m)
        if m is not None:
            mouths.append(m)
            skips[J.loop_id].append(m.skip)
    for rid in roads:
        keep[rid][tunnels[rid]] = True
    # what this region writes of each road: its built part inside the core (a metre over the
    # edge, so the ribbons of neighbouring sheets meet with no gap)
    wrote = {rid: built[rid] & in_core(r.pos[:, 0], r.pos[:, 2], 1.0) for rid, r in roads.items()}
    total = sum(r.length for r in roads.values())
    log(f"roads: {len(roads)} chains, {total / 1000:.1f} km ({sum(int(w.sum()) for w in wrote.values()) / 1000:.1f} km "
        f"written), {len(Js)} junctions ({len(mouths)} mouths), {fixes} deck clearances raised")
    for rid, r in sorted(roads.items(), key=lambda kv: -kv[1].length)[:6]:
        g = np.abs(np.diff(r.pos[:, 1])) / np.maximum(np.diff(r.dist), 1e-6)
        log(f"  {rid} {info[rid]['name'] or info[rid]['class']}: {r.length:.0f} m, y {r.pos[:, 1].min():.0f}.."
            f"{r.pos[:, 1].max():.0f}, max grade {g.max() * 100:.1f}%, min radius "
            f"{1.0 / max(np.abs(r.curv).max(), 1e-6):.1f} m, bridges {int((r.bridge != '').sum())} m, "
            f"tunnel {int(tunnels[rid].sum())} m")
    lap("roads")

    # ------------------------------------------------------------------ terrain
    waters = find_waters(osm, R.proj, bounds, dem)
    lake = waters[0] if waters else None
    if waters:
        log(f"water: {len(waters)} bodies, the largest {lake['area'] / 1e6:.2f} km2 at {lake['level']:.1f} m")
    world = {"seed": seed, "cell": CELL, "bounds": bounds, "seasons": {"autumn": R.autumn}}
    ter, hole, portals = realterrain.build_terrain(world, roads, tunnels, built, [(m.pos, m.idx) for m in mouths],
                                                   dem, waters)
    log(f"terrain {ter.nx}x{ter.nz} ({ter.nx * ter.nz} vertices), h {ter.H.min():.0f}..{ter.H.max():.0f}, "
        f"{int(hole.sum())} portal cells left out")
    lap("terrain")

    # ------------------------------------------------------------------ roadside
    ground = roadside.Ground.from_terrain(ter, [], 0.0)

    def in_play(x, z):
        return (x > bounds[0] + 80) & (x < bounds[2] - 80) & (z > bounds[1] + 80) & (z < bounds[3] - 80)

    corners, runs = {}, {}
    for rid, road in roads.items():
        if road.length < 60.0:
            corners[rid], runs[rid] = [], []
            continue
        corners[rid] = roadside.find_corners(road, None)
        runs[rid] = roadside.rail_runs(road, ground, corners[rid], in_play, None, keep[rid])
    kinds = {k: sum(1 for cs in corners.values() for c in cs if c.severity == k) for k in (1, 2, 3)}
    rail_m = sum(roadside._ahead(roads[rid], r.a, r.b) for rid, rr in runs.items() for r in rr)
    log(f"roadside: corners fast {kinds[1]}, sharp {kinds[2]}, hairpin {kinds[3]}; {rail_m} m of guardrail")
    lap("roadside")

    # ------------------------------------------------------------------ placement
    main = max(roads.values(), key=lambda r: r.length) if roads else None
    placer = Placer(ter, main, manifest, "autumn", seed + 7, 1e9)
    sign_res = {}
    for rid, road in roads.items():
        sign_res[rid] = roadside.place_corner_signs(road, ground, corners[rid], runs[rid],
                                                    placer.for_road(road, "autumn"), None, keep[rid])
    authored_n = {k: len(v) for k, v in placer.out.items()}
    lap("signs")
    cells = Cells(core, CELL_SIZE, national=R.sheet is not None)
    boxes: list = []
    n_buildings = build_buildings(footprints(osm, R.proj, bounds, ter, roads), ter, cells, boxes, placer, seed)
    log(f"buildings: {n_buildings}")
    lap("buildings")
    counts = {}
    if roads:
        for season in ("summer", "autumn"):
            p = placer.for_road(main, season, ter.weights[..., ("spring", "summer", "autumn").index(season)])
            if p.box is None:
                continue
            for rule in RULES[season]:
                counts[f"{season}.{rule['name']}"] = p.rule(rule)
    log(f"scatter {counts}")
    if placer.missing:
        log(f"WARN missing props (skipped): {sorted(placer.missing)}")
    sight = roadside.clear_sightlines(placer, manifest, [s_ for r in sign_res.values() for s_ in r.sightlines],
                                      SMASHABLE, WALLS, authored_n) if roads else {"removed": {}}
    lap("scatter")

    # ------------------------------------------------------------------ dressing
    dress = CellBuilder(cells)
    bore = CellBuilder(cells)
    walls = CellBuilder(cells)
    wall_m = 0.0
    pal = AUTUMN["palette"]
    bpal = {k: mg.lin(v) for k, v in pal.items() if k in ("bridge_rail", "bridge_cap", "stone", "wood", "wood_dark")}
    n_bridges = n_tunnels = 0
    for rid, road in roads.items():
        build_guardrails(road, runs[rid], dress, boxes, mg.lin(pal["rail_post"]), mg.lin(pal["rail"]))
        build_delineators(road, dress, mg.lin("f4f1ea"), mg.lin("e0452f"), skip=sign_res[rid].marker_skip | keep[rid])
        # a deck's parapets stop where another road joins it (keep): no wall across a mouth
        on = (road.bridge != "") & built[rid] & ~keep[rid].any(axis=1)
        for a, b in realroads.runs_of(on):
            if b - a >= 4:
                build_bridge(road, a, min(b, len(road.pos) - 1), "stone", ter.height_at, dress, boxes, bpal)
                n_bridges += 1
        wall_m += build_walls(road, ter, built[rid], tunnels[rid], walls, boxes, mg.lin(pal["stone"]),
                              mg.lin(pal["stone"]) * 0.86)
        for a, b in realroads.runs_of(tunnels[rid]):
            build_tunnel(road, a, b, bore, boxes, (portals.get((rid, a), 8.0), portals.get((rid, b - 1), 8.0)))
            n_tunnels += 1
    # no rigid box on a carriageway, whatever put it there (a parapet of a road that runs beside
    # another closer than both are wide, a wall under a road that crosses): the collider goes
    if roads and boxes:
        road_list = list(roads.values())
        B = np.array([[b[0], b[1], b[2], b[4]] for b in boxes])
        gi = np.clip(np.round((B[:, 0] - ter.ox) / ter.cell).astype(np.int64), 0, ter.nx - 1)
        gj = np.clip(np.round((B[:, 2] - ter.oz) / ter.cell).astype(np.int64), 0, ter.nz - 1)
        edge = ter.sample(ter.road_edge, B[:, 0], B[:, 2])
        rid_at, seg_at = ter.road_id[gj, gi], ter.road_seg[gj, gi]
        kept = []
        for k, b in enumerate(boxes):
            if edge[k] < 0.25 and 0 <= rid_at[k] < len(road_list) and seg_at[k] >= 0:
                y = float(road_list[rid_at[k]].pos[seg_at[k], 1])
                if B[k, 1] - B[k, 3] / 2.0 < y + 3.0 and B[k, 1] + B[k, 3] / 2.0 > y - 0.5:
                    continue
            kept.append(b)
        if len(kept) < len(boxes):
            log(f"colliders standing on a carriageway dropped: {len(boxes) - len(kept)}")
        boxes[:] = kept
    if roads:
        cor = Corridor.union([Corridor(r, []) for r in roads.values()])
        before = survey(cor, placer.out, manifest)
        res = enforce(cor, placer, manifest, boxes)
        after = survey(cor, placer.out, manifest)
        log(f"corridor before: {format_survey(before)}")
        log(f"corridor moved {res['moved']}, dropped {res['dropped']}; after: {format_survey(after)}")
    log(f"sign sightlines cleared {sum(sight['removed'].values())}; {n_bridges} bridges, {n_tunnels} tunnels, "
        f"{wall_m:.0f} m of retaining wall, {len(boxes)} collision boxes")
    lap("dressing")

    # ------------------------------------------------------------------ meshes
    pworld = {"seed": seed, "rim": {"start": 1e8, "end": 2e8},
              "regions": [{"season": "summer", "spec": SUMMER}, {"season": "autumn", "spec": AUTUMN}]}
    rgba, surf = mg.paint_terrain(pworld, ter, roads, placer.out, manifest)
    lap("paint")
    pack = MeshPack()  # what stays whole: routes, the season grid, a place's distant ground and lake
    tstats = emit_terrain(cells, ter, rgba, hole)
    for rid, road in roads.items():
        # one call per stretch written, so no ribbon chunk spans a gap
        for a, b in realroads.runs_of(wrote[rid]):
            part = np.zeros(len(road.pos), dtype=bool)
            part[a:b] = True
            mg.emit_road(cells, rid, road, verts[rid][0], verts[rid][1], ter, rgba, part, skips[rid], None)
    for k, m in enumerate(mouths):
        S = roads[m.side]
        col = np.stack([ter.sample(rgba[..., c], m.pos[:, 0], m.pos[:, 2]) for c in range(4)], axis=1)
        grav = 1.0 if S.surface[m.J.clear_i] != SURFACES.index("tarmac") else 0.0
        d = cells.add(f"mouth_{k}", m.pos, m.idx, col=col, uv=m.uv, material="road", collide="trimesh",
                      surface="gravel" if grav else "tarmac", half_width=round(float(S.half_width[m.J.clear_i]), 3))
        if d:
            raw = cells.add_raw(f"mouth_{k}_uv2", np.stack([np.full(len(m.pos), grav), np.full(len(m.pos), -1.0)], axis=1), "<f4")
            d["uv2_raw"] = raw["name"]
    for name, mb in (("dressing", dress), ("tunnels", bore), ("walls", walls)):
        mb.flush(name, material="props_vc", collide="none")
    emit_far_roads(cells, roads, wrote, tunnels, mg.lin(AUTUMN["materials"]["road"]["tarmac_color"]))
    cells.put_instances(placer.out)
    cells.put_boxes(boxes)
    n2 = int(round(CELL_SIZE / ter.cell))
    io = int(round((core[0] - ter.ox) / ter.cell))
    jo = int(round((core[1] - ter.oz) / ter.cell))
    for kj in range(cells.nz):
        for ki in range(cells.nx):
            cells.add_raw("surface_grid", surf[jo + kj * n2:jo + (kj + 1) * n2 + 1:2, io + ki * n2:io + (ki + 1) * n2 + 1:2],
                          "u1", key=(ki, kj), cell=ter.cell * 2, codes=list(mg.TERRAIN_SURFACES))
    road_info = {rid: {"length": round(float(r.length), 2), "closed": r.closed, "verge": r.verge,
                       "half_width": round(float(r.half_width.max()), 2), "name": info[rid]["name"],
                       "ref": info[rid]["ref"], "class": info[rid]["class"], "oneway": bool(info[rid]["oneway"]),
                       "tunnels": [[round(float(r.dist[a]), 1), round(float(r.dist[b - 1]), 1)]
                                   for a, b in realroads.runs_of(tunnels[rid])]}
                 for rid, r in roads.items()}
    os.makedirs(out_dir, exist_ok=True)
    columns = ["x", "y", "z", "fx", "fz", "half_width", "surface", "flags", "dist", "bank"]

    def season_of(road, i: int) -> tuple[str, str]:
        wa = float(ter.sample(ter.weights[..., 2], road.pos[i, 0], road.pos[i, 2]))
        return ("autumn", "autumn_golden") if wa >= 0.5 else ("summer", "summer_afternoon")

    if R.sheet is None:
        far_bounds, far_tris, far_top = emit_far(pack, R.proj, ter, bounds, lake, world["seasons"], seed, offline,
                                                 dem if R.drawing is not None else None)
        water_info = emit_lake(pack, ter, lake, bounds, far_bounds) if lake is not None else {"rivers": []}
        for w in waters[1:]:
            emit_water_cells(cells, ter, w)
        lap("meshes")
        order = sorted(roads, key=lambda rid: (info[rid]["name"] != R.start, -roads[rid].length))
        routes = {}
        for rid in order:
            road = roads[rid]
            if road.length < ROUTE_MIN or int(built[rid].sum()) < ROUTE_MIN:
                continue
            rows, style, dist = mg._track([(road, np.arange(len(road.pos)))], road.dist if road.closed else None)
            pack.add_raw(f"track_{rid}", rows, "<f4", columns=columns)
            si = min(len(road.pos) - 2, 60 if info[rid]["ends"][0] == "edge" else 30)
            while si < len(road.pos) - 2 and (not built[rid][si] or road.bridge[si] != "" or tunnels[rid][si]):
                si += 1
            season, atmosphere = season_of(road, si)
            routes[rid] = mg._route_json(f"track_{rid}", road.closed, road.length if road.closed else float(dist[-1]),
                                         0.0, road.verge, mg._bridges(style, rows[:, 8]), mg._pose(road, si),
                                         road.half_width[si] + road.verge + 1.0, mg._pose(road, si, 0.6),
                                         season, atmosphere, checkpoints=[],
                                         corners=roadside.corners_json(road, corners[rid], 0.0, sign_res[rid]))
            routes[rid]["name"] = info[rid]["name"] or info[rid]["ref"] or info[rid]["class"]
        wq = ter.weights[::2, ::2]
    else:
        for w in waters:
            emit_water_cells(cells, ter, w)
        emit_sea_cells(cells, ter)
        lap("meshes")
        # routes: each stretch of road inside the sheet (a few metres over its edge, so the
        # routes of neighbouring sheets overlap), relative to the sheet's corner
        routes = {}
        for rid, road in roads.items():
            near = in_core(road.pos[:, 0], road.pos[:, 2], 4.0)
            for k, (a, b) in enumerate(realroads.runs_of(near)):
                if b - a < 40:
                    continue
                rows, style, dist = mg._track([(road, np.arange(a, b))], None)
                rows[:, 0] -= core[0]
                rows[:, 2] -= core[1]
                name = f"{rid}_{k}"
                pack.add_raw(f"track_{name}", rows, "<f4", columns=columns)
                si = a + min(30, (b - a) // 2)
                pose = mg._pose(road, si)
                pose["pos"] = [round(pose["pos"][0] - core[0], 3), pose["pos"][1], round(pose["pos"][2] - core[1], 3)]
                spawn = dict(pose, pos=[pose["pos"][0], round(pose["pos"][1] + 0.6, 3), pose["pos"][2]])
                season, atmosphere = season_of(road, si)
                routes[name] = mg._route_json(f"track_{name}", False, float(dist[-1]), 0.0, road.verge,
                                              mg._bridges(style, rows[:, 8]), pose,
                                              road.half_width[si] + road.verge + 1.0, spawn, season, atmosphere,
                                              checkpoints=[], corners=[])
                routes[name]["name"] = info[rid]["name"] or info[rid]["ref"] or info[rid]["class"]
        wq = ter.weights[jo:jo + SHEET_CELLS * n2:SEASON_STEP, io:io + SHEET_CELLS * n2:SEASON_STEP]
    sq = np.floor(wq * 255.0).astype(np.int64)
    top = np.argmax(wq, axis=-1)
    np.put_along_axis(sq, top[..., None], np.take_along_axis(sq, top[..., None], axis=-1) + (255 - sq.sum(axis=-1))[..., None], axis=-1)
    sq = sq.astype(np.uint8)
    season_cell = ter.cell * (2 if R.sheet is None else SEASON_STEP)
    season_origin = [ter.ox, ter.oz] if R.sheet is None else [0.0, 0.0]
    pack.add_raw("season_grid", sq, "u1", origin=season_origin, cell=season_cell,
                 dims=[int(sq.shape[1]), int(sq.shape[0])], order=["spring", "summer", "autumn"])
    season_info = {"raw": "season_grid", "origin": season_origin, "cell": season_cell,
                   "dims": [int(sq.shape[1]), int(sq.shape[0])], "order": ["spring", "summer", "autumn"]}
    cell_index = cells.write(out_dir, res_dir)
    total_i = sum(len(v) for v in placer.out.values())
    tris = sum(d.get("icount", 0) for d in pack.meshes) // 3 + sum(c["tris"] for c in cell_index["list"].values())
    if R.sheet is None:
        junction_info = [{"side": m.side, "through": m.through, "pos": mg.r3(roads[m.side].pos[m.J.clear_i]),
                          "yaw": round(mg.yaw_of(roads[m.side].fwd[m.J.clear_i] * -m.J.step), 4)} for m in mouths]
        out = {
            "id": R.id, "version": 2,
            "bin": f"{res_dir}/map.bin",
            "bounds": [float(v) for v in bounds], "cell": ter.cell,
            "place": {"title": R.title, "jp": R.jp, "origin": [R.proj.lat0, R.proj.lon0],
                      "attribution": ATTRIBUTION if R.drawing is None else [], "drawn": R.drawing is not None},
            "default_route": next(iter(routes)),
            "roads": road_info,
            "junctions": junction_info,
            "routes": routes,
            "gates": [],
            "season_grid": season_info,
            "water": water_info,
            "collision_boxes": [],
            "signs": [],
            "parked": [],
            "materials": AUTUMN["materials"],
            "meshes": pack.meshes,
            "raw": pack.raw,
            "instances": {},
            "props": sorted(placer.out),
            "cells": cell_index,
        }
        pack.save(os.path.join(out_dir, "map.bin"))
        name = "map.json"
    else:
        out = {
            "version": SHEET_VERSION, "key": list(R.sheet), "corner": [core[0], core[1]], "size": SHEET_SIZE,
            "roads": road_info, "routes": routes, "season_grid": season_info,
            "water": [{"level": round(w["level"], 2),
                       "poly": [[round(float(p[0] - core[0]), 1), round(float(p[1] - core[1]), 1)]
                                for p in _thin(w["poly"], 20.0 if w["area"] > 40000.0 else 6.0)]} for w in waters],
            "raw": pack.raw, "props": sorted(placer.out), "cells": cell_index, "attribution": ATTRIBUTION,
        }
        pack.save(os.path.join(out_dir, "sheet.bin"))
        name = "sheet.json"
    with open(os.path.join(out_dir, name + ".tmp"), "w") as f:
        json.dump(out, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(os.path.join(out_dir, name + ".tmp"), os.path.join(out_dir, name))  # the descriptor last: it marks the region as complete
    lap("write")
    cb = cell_index["bytes"]
    near_sizes = sorted(c.get("near", 0) for c in cell_index["list"].values())
    log(f"cells: {cells.nx} x {cells.nz} of {CELL_SIZE:.0f} m; near files {cb['near'] / 1e6:.1f} MB "
        f"({cb['near_raw'] / 1e6:.1f} MB unpacked; largest {near_sizes[-1] / 1e6:.2f}, median "
        f"{near_sizes[len(near_sizes) // 2] / 1e6:.2f}), far files {cb['far'] / 1e6:.1f} MB "
        f"({cb['far_raw'] / 1e6:.1f} MB unpacked)")
    log(f"terrain chunks: fine {tstats['near'][0]} ({tstats['near'][1]} tris), their far copies "
        f"{tstats['far'][1]} tris, coarse only {tstats['coarse'][0]} ({tstats['coarse'][1]} tris)")
    log(f"wrote {tris} tris in all, {name[:-5]}.bin {len(pack.buf) / 1e6:.1f} MB, {name} "
        f"{os.path.getsize(os.path.join(out_dir, name)) / 1e6:.2f} MB, {total_i} instances "
        f"({len(placer.out)} props), {len(routes)} routes")
    if R.sheet is None:
        preview(R.id, ter, rgba, roads, info, tunnels, built, mouths, lake, routes,
                os.path.join(out_dir, "preview.png") if R.drawing is not None else "")
        lap("preview")
    log(f"timings (s): {timings}, total {time.time() - t0:.1f}")
    return {"roads_km": total / 1000.0, "routes": len(routes), "instances": total_i, "tris": tris,
            "seconds": time.time() - t0}


def emit_sea_cells(cells: Cells, ter) -> int:
    """The sea at height 0 wherever the core's ground is under it."""
    xs = np.arange(cells.x0, cells.x0 + cells.nx * cells.size + 0.1, LAKE_CELL * 2)
    zs = np.arange(cells.z0, cells.z0 + cells.nz * cells.size + 0.1, LAKE_CELL * 2)
    GX, GZ = np.meshgrid(xs, zs)
    h = ter.height_at(GX, GZ)
    low = h < 0.1
    if not low.any():
        return 0
    keep = low[:-1, :-1] | low[:-1, 1:] | low[1:, :-1] | low[1:, 1:]
    depth = np.clip(-h / 4.0, 0.0, 1.0)
    mb = CellBuilder(cells)
    for j, i in zip(*np.nonzero(keep)):
        quad = np.array([[GX[j, i], 0.0, GZ[j, i]], [GX[j, i + 1], 0.0, GZ[j, i + 1]],
                         [GX[j + 1, i + 1], 0.0, GZ[j + 1, i + 1]], [GX[j + 1, i], 0.0, GZ[j + 1, i]]])
        d = np.array([depth[j, i], depth[j, i + 1], depth[j + 1, i + 1], depth[j + 1, i]])
        mb.add(quad, np.array([0, 1, 2, 0, 2, 3]), np.stack([d, d, d, np.ones(4)], axis=1))
    return mb.flush("sea", material="water", collide="none")


# ---------------------------------------------------------------------- buildings

def footprints(osm: dict, proj, box: tuple, ter, roads: dict) -> list:
    """Buildings of the map as boxes: [{"c": centre (2,), "axis": unit (2,) along the long
    side, "half": (across, along), "area", "height"}], for buildings centred in `box`. The map
    is asked for each building's bounding box only; the box is turned to the road the building
    stands by (within reach of the terrain's road fields), and sized so that its area is what a
    rectangle turned that way has inside such a bounding box."""
    els = [el for el in osm["elements"] if el.get("type") == "way" and el.get("bounds") is not None
           and el.get("tags", {}).get("building", "no") != "no"]
    if not els:
        return []
    B = np.array([[e["bounds"]["minlat"], e["bounds"]["maxlat"], e["bounds"]["minlon"], e["bounds"]["maxlon"]] for e in els])
    x0, z0 = proj.xz(B[:, 1], B[:, 2])  # north-west corner
    x1, z1 = proj.xz(B[:, 0], B[:, 3])  # south-east corner
    cx, cz = (x0 + x1) / 2.0, (z0 + z1) / 2.0
    dx, dz = np.abs(x1 - x0), np.abs(z1 - z0)
    ok = (cx >= box[0]) & (cx <= box[2]) & (cz >= box[1]) & (cz <= box[3]) & (dx * dz >= 20.0)
    road_list = list(roads.values())
    # the nearest road at each centre (grid fields, read at the nearest vertex)
    gi = np.clip(np.round((cx - ter.ox) / ter.cell).astype(np.int64), 0, ter.nx - 1)
    gj = np.clip(np.round((cz - ter.oz) / ter.cell).astype(np.int64), 0, ter.nz - 1)
    rid, seg, rdist = ter.road_id[gj, gi], ter.road_seg[gj, gi], ter.road_dist[gj, gi]
    out = []
    for k in np.nonzero(ok)[0]:
        tags = els[k]["tags"]
        w, l = float(dx[k]), float(dz[k])
        axis = np.array([0.0, 1.0]) if l >= w else np.array([1.0, 0.0])
        turn = 0.0
        if 0 <= rid[k] < len(road_list) and 0 <= seg[k] < len(road_list[rid[k]].pos) and rdist[k] < 60.0:
            f = road_list[rid[k]].fwd[seg[k]]
            turn = abs(2.0 * f[0] * f[1])  # |sin 2a|: 0 along the axes, 1 at 45 degrees
            axis = f if (abs(f[1]) >= abs(f[0])) == (l >= w) else np.array([-f[1], f[0]])
        area = w * l / (1.0 + turn) * 0.85
        ratio = max(w, l) / max(min(w, l), 1.0)
        ratio = 1.0 + (min(ratio, 4.0) - 1.0) * (1.0 - turn)
        short = math.sqrt(area / ratio)
        height = _num(tags.get("height"))
        if height is None:
            levels = _num(tags.get("building:levels"))
            if levels is not None:
                height = levels * 3.1 + 0.8
        out.append({"c": np.array([float(cx[k]), float(cz[k])]), "axis": axis / max(float(np.hypot(*axis)), 1e-6),
                    "half": (short / 2.0, short * ratio / 2.0), "area": area, "height": height})
    return out


def _num(text):
    try:
        return float(str(text).split(";")[0].replace("m", "").strip())
    except (TypeError, ValueError):
        return None


def build_buildings(fps: list, ter, cells: Cells, boxes: list, placer, seed: int) -> int:
    """A house for every outline: walls on the ground under it (as deep as the slope needs), a
    gabled roof on a small one, a flat one on a large one, a collider, and no planting inside.
    Outlines on a road are left out; beyond BUILDINGS_MAX the ones by the roads and the largest
    are kept."""
    if not fps:
        return 0
    C = np.array([f["c"] for f in fps])
    edge = ter.sample(ter.road_edge, C[:, 0], C[:, 1])
    reach = np.array([math.hypot(*f["half"]) for f in fps])
    ok = edge > np.minimum(reach, 6.0) * 0.6 + 1.2
    order = [k for k in np.argsort(edge - np.array([f["area"] for f in fps]) * 0.02) if ok[k]][:BUILDINGS_MAX]
    rng = np.random.default_rng(seed + 4242)
    walls_c = [mg.lin(h) for h in WALL_COLOURS]
    roofs_c = [mg.lin(h) for h in ROOF_COLOURS]
    mb = CellBuilder(cells)
    n = 0
    for k in order:
        f = fps[k]
        c, axis = f["c"], f["axis"]
        right = np.array([-axis[1], axis[0]])
        hw, hl = max(f["half"][0], 1.5), max(f["half"][1], 1.5)
        corners = [c + right * a * hw + axis * b * hl for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1), (0, 0))]
        g = ter.height_at(np.array([p[0] for p in corners]), np.array([p[1] for p in corners]))
        if float(g.max() - g.min()) > 9.0 or float(g.min()) < 0.3:
            continue  # a cliff or the water
        # its walls keep off every road: the outline's corners and the middles of its sides
        rim = corners[:4] + [c + right * a * hw + axis * b * hl for a, b in ((0, -1), (1, 0), (0, 1), (-1, 0))]
        if float(ter.sample(ter.road_edge, np.array([p[0] for p in rim]), np.array([p[1] for p in rim])).min()) < 2.2:
            continue
        area = f["area"]
        height = f["height"]
        if height is None:
            height = (5.6 if area < 140.0 else 7.5 if area < 500.0 else 11.0) * float(rng.uniform(0.85, 1.25))
        height = float(np.clip(height, 3.0, 120.0))
        base, top = float(g.min()) - 0.5, float(g.max()) + height
        yaw = _yaw_of(axis)
        wall = walls_c[int(rng.integers(len(walls_c)))]
        roof = roofs_c[int(rng.integers(len(roofs_c)))]
        mb.box((c[0], (base + top) / 2.0, c[1]), (2 * hw, top - base, 2 * hl), yaw, wall)
        if area <= 380.0 and height < 10.0:
            # gable: the ridge along the long side, eaves a little over the walls
            rise = min(0.55 * min(hw, hl), 2.6)
            long_axis, short, hlong, hshort = (axis, right, hl, hw) if hl >= hw else (right, axis, hw, hl)
            ex, ey = hlong + 0.35, hshort + 0.45

            def at(a: float, b: float, y: float) -> np.ndarray:
                p = c + long_axis * a + short * b
                return np.array([p[0], y, p[1]])

            e0, e1, e2, e3 = at(-ex, -ey, top), at(ex, -ey, top), at(ex, ey, top), at(-ex, ey, top)
            r0, r1 = at(-ex, 0.0, top + rise), at(ex, 0.0, top + rise)
            for quad in ((e0, e1, r1, r0), (e2, e3, r0, r1)):
                mb.add(np.array(quad), np.array([0, 1, 2, 0, 2, 3, 0, 2, 1, 0, 3, 2]), roof)
            for tri in ((e0, r0, e3), (e1, e2, r1)):
                mb.add(np.array(tri), np.array([0, 1, 2, 0, 2, 1]), wall * 0.92)
        else:
            mb.box((c[0], top + 0.2, c[1]), (2 * hw + 0.3, 0.4, 2 * hl + 0.3), yaw, roof)
        boxes.append([round(float(c[0]), 3), round((base + top) / 2.0, 3), round(float(c[1]), 3), round(2 * hw, 3),
                      round(top - base, 3), round(2 * hl, 3), round(float(yaw), 4)])
        # no planting inside: small circles over the outline (one big circle would make every
        # later placement search a wide neighbourhood)
        for a in np.arange(-hw, hw + 0.1, 4.0):
            for b in np.arange(-hl, hl + 0.1, 4.0):
                p = c + right * a + axis * b
                placer.occ.add(float(p[0]), float(p[1]), 3.2)
        n += 1
    mb.flush("buildings", material="props_vc", collide="none")
    return n


def emit_water_cells(cells: Cells, ter, lake: dict) -> None:
    """A sheet's share of a body of water: the sheet of water over the outline inside the core,
    tinted by the depth of the ground under it, in the cells it covers."""
    poly, lvl = lake["poly"], lake["level"]
    xs = np.arange(max(poly[:, 0].min() - LAKE_CELL, cells.x0), min(poly[:, 0].max() + LAKE_CELL, cells.x0 + cells.nx * cells.size) + 0.1, LAKE_CELL)
    zs = np.arange(max(poly[:, 1].min() - LAKE_CELL, cells.z0), min(poly[:, 1].max() + LAKE_CELL, cells.z0 + cells.nz * cells.size) + 0.1, LAKE_CELL)
    if len(xs) < 2 or len(zs) < 2:
        return
    GX, GZ = np.meshgrid(xs, zs)
    ins = geom.point_in_polygon(GX, GZ, poly)
    keep = ins[:-1, :-1] | ins[:-1, 1:] | ins[1:, :-1] | ins[1:, 1:]
    grow = keep.copy()
    grow[1:, :] |= keep[:-1, :]
    grow[:-1, :] |= keep[1:, :]
    grow[:, 1:] |= keep[:, :-1]
    grow[:, :-1] |= keep[:, 1:]
    depth = np.clip((lvl - ter.height_at(GX, GZ)) / 4.0, 0.0, 1.0)
    mb = CellBuilder(cells)
    for j, i in zip(*np.nonzero(grow)):
        quad = np.array([[GX[j, i], lvl, GZ[j, i]], [GX[j, i + 1], lvl, GZ[j, i + 1]],
                         [GX[j + 1, i + 1], lvl, GZ[j + 1, i + 1]], [GX[j + 1, i], lvl, GZ[j + 1, i]]])
        d = np.array([depth[j, i], depth[j, i + 1], depth[j + 1, i + 1], depth[j + 1, i]])
        mb.add(quad, np.array([0, 1, 2, 0, 2, 3]), np.stack([d, d, d, np.ones(4)], axis=1))
    mb.flush("water", material="water", collide="none")


# ---------------------------------------------------------------------- Japan: sheets and horizon

def sheet_dir(root: str, si: int, sj: int) -> str:
    return os.path.join(root, "sheets", f"{si}_{sj}")


def bake_sheet(si: int, sj: int, root: str, offline: bool = False, force: bool = False) -> None:
    """One sheet of the national grid, written under root/sheets/<si>_<sj>/ unless it is there."""
    d = sheet_dir(root, si, sj)
    meta = os.path.join(d, "sheet.json")
    if not force and os.path.exists(meta):
        try:
            with open(meta) as f:
                if json.load(f).get("version") == SHEET_VERSION:
                    log(f"sheet {si}_{sj} is there")
                    return
        except (OSError, ValueError):
            pass
    if os.path.exists(meta):
        os.remove(meta)
    compile_region(sheet_region(si, sj), d, "cells", offline)


def bake_horizon(hi: int, hj: int, root: str, offline: bool = False, force: bool = False) -> None:
    """The distant ground of one horizon tile (HORIZON_SHEETS x HORIZON_SHEETS sheets) from the
    10 m elevation at a low zoom: a mesh per sheet's footprint (the runtime hides the one under
    a sheet it has built) with a skirt, the sea as its own meshes at height 0. Positions are
    relative to the tile's corner."""
    path = os.path.join(root, "horizon", f"{hi}_{hj}.hrz")
    if not force and os.path.exists(path):
        return
    t0 = time.time()
    size = HORIZON_SHEETS * SHEET_SIZE
    x0, z0 = hi * size, hj * size
    dem = geo.Dem(JAPAN, CACHE, layers=(("dem_png", 12),), offline=offline).load(x0, z0, x0 + size, z0 + size, 200.0)
    n = int(round(size / HORIZON_CELL))
    X, Z = np.meshgrid(x0 + np.arange(n + 1) * HORIZON_CELL, z0 + np.arange(n + 1) * HORIZON_CELL)
    H = dem.heights(X, Z, fill=np.nan)
    sea = np.isnan(H) | (H <= 0.2)
    H = np.where(sea, -4.0, H)
    W = realterrain.season_weights(H, X, Z, {"autumn": SHEET_AUTUMN}, 77)
    col = np.zeros(X.shape + (3,))
    for k, spec in ((1, SUMMER), (2, AUTUMN)):
        col += W[..., k:k + 1] * mg.lin(spec["backdrop"]["color"])
    pack = MeshPack()
    m = int(round(SHEET_SIZE / HORIZON_CELL))
    for bj in range(HORIZON_SHEETS):
        for bi in range(HORIZON_SHEETS):
            name = f"{hi * HORIZON_SHEETS + bi}_{hj * HORIZON_SHEETS + bj}"
            jj, ii = np.mgrid[bj * m:bj * m + m + 1, bi * m:bi * m + m + 1]
            pos = np.stack([X[jj, ii] - x0, H[jj, ii], Z[jj, ii] - z0], axis=-1).reshape(-1, 3)
            c = col[jj, ii].reshape(-1, 3)
            w = m + 1
            a, b = np.meshgrid(np.arange(m), np.arange(m), indexing="ij")
            v00 = (a * w + b).ravel()
            tri = np.stack([v00, v00 + 1, v00 + w + 1, v00, v00 + w + 1, v00 + w], axis=1)
            land = ~(sea[jj, ii][:-1, :-1] & sea[jj, ii][:-1, 1:] & sea[jj, ii][1:, :-1] & sea[jj, ii][1:, 1:]).ravel()
            # a skirt round the footprint: no crack against a neighbour of another detail
            ring = np.array(list(range(0, w)) + [k * w + w - 1 for k in range(1, w)]
                            + [(w - 1) * w + k for k in range(w - 2, -1, -1)] + [k * w for k in range(w - 2, 0, -1)])
            low = pos[ring].copy()
            low[:, 1] -= HORIZON_SKIRT
            base = len(pos)
            k = np.arange(len(ring))
            k2 = (k + 1) % len(ring)
            q = np.concatenate([np.stack([ring[k], ring[k2], base + k2], 1), np.stack([ring[k], base + k2, base + k], 1)])
            idx = np.concatenate([tri[land].ravel(), q.ravel(), q[:, ::-1].ravel()])
            if land.any():
                pack.add(f"land_{name}", np.vstack([pos, low]), idx,
                         col=np.concatenate([np.vstack([c, c[ring]]), np.ones((len(pos) + len(low), 1))], axis=1),
                         material="backdrop")
            wet = (sea[jj, ii][:-1, :-1] | sea[jj, ii][:-1, 1:] | sea[jj, ii][1:, :-1] | sea[jj, ii][1:, 1:]).ravel()
            if wet.any():
                flat = pos.copy()
                flat[:, 1] = 0.0
                pack.add(f"sea_{name}", flat, tri[wet].ravel(), col=np.ones((len(flat), 4)), material="water",
                         nrm=np.tile([0.0, 1.0, 0.0], (len(flat), 1)))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    js = json.dumps({"key": [hi, hj], "corner": [x0, z0], "size": size, "meshes": pack.meshes, "raw": pack.raw},
                    separators=(",", ":")).encode()
    blob = bytes(pack.buf)
    comp = zlib.compress(blob, 6)
    with open(path + ".tmp", "wb") as f:
        f.write(struct.pack("<4sIII", b"SRCF", len(js), len(blob), len(comp)))
        f.write(js)
        f.write(comp)
    os.replace(path + ".tmp", path)
    log(f"horizon {hi}_{hj}: {len(pack.meshes)} meshes, {os.path.getsize(path) / 1e6:.2f} MB, highest "
        f"{float(np.nanmax(H)):.0f} m, sea {100 * sea.mean():.0f}%, {time.time() - t0:.1f} s")


def write_descriptor() -> None:
    """assets/maps/japan/map.json: what the game needs before any sheet exists (the grid, the
    projection, the materials, the props to have ready, the named places to start at)."""
    props = sorted({p for rules in RULES.values() for r in rules for p in r["props"]}
                   | set(roadside.SIGN_PROPS) | set(roadside.MOUNTED_PROPS))
    out = {
        "id": "japan", "version": 2, "bin": "",
        "japan": {"cell": CELL_SIZE, "sheet_cells": SHEET_CELLS, "sheet_version": SHEET_VERSION,
                  "horizon_sheets": HORIZON_SHEETS, "season_cell": CELL * SEASON_STEP,
                  "projection": JAPAN.params(),
                  "starts": {k: {"title": v["title"], "jp": v["jp"], "at": list(v["at"]), "rough": bool(v.get("rough", False))}
                             for k, v in STARTS.items()}},
        "place": {"title": "Japan", "jp": "日本", "attribution": ATTRIBUTION},
        "bounds": [-2.0e6, -2.0e6, 2.0e6, 2.0e6], "cell": CELL,
        "roads": {}, "routes": {}, "gates": [], "water": {"rivers": []}, "collision_boxes": [], "signs": [],
        "parked": [], "materials": AUTUMN["materials"], "meshes": [], "raw": [], "instances": {}, "props": props,
        "cells": {"size": CELL_SIZE, "origin": [0.0, 0.0], "count": [0, 0], "dir": "", "list": {}},
    }
    d = os.path.join(REPO, "assets", "maps", "japan")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "map.json"), "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    log(f"wrote {os.path.relpath(os.path.join(d, 'map.json'), REPO)} ({len(props)} props, {len(STARTS)} starts)")


def main() -> None:
    global _LOG
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--place", choices=sorted(PLACES), help="compile a place as one pack (assets/maps/<place>/)")
    ap.add_argument("--sheet", nargs=2, type=int, metavar=("I", "J"), help="bake one sheet of the national grid")
    ap.add_argument("--horizon", nargs=2, type=int, metavar=("I", "J"), help="bake one horizon tile")
    ap.add_argument("--at", nargs=2, type=float, metavar=("LAT", "LON"), help="with --sheet-at: the sheet of a point")
    ap.add_argument("--sheet-at", action="store_true", help="bake the sheet that holds --at, and its horizon tile")
    ap.add_argument("--init", action="store_true", help="write assets/maps/japan/map.json")
    ap.add_argument("--circuit", metavar="FILE", help="compile a circuit drawn by hand (a drawing: lib/drawn.py) as a "
                    "pack in --out (default: the drawing's folder)")
    ap.add_argument("--res", help="with --circuit: the pack's folder as the game names it (default: --out)")
    ap.add_argument("--out", help="where sheets and horizon tiles go (default: assets/maps/japan, where the game looks)")
    ap.add_argument("--data", nargs="*", metavar="REGION", help="fetch and index the OpenStreetMap data of regions ("
                    + " ".join(osmlocal.REGIONS) + "; none named: all of Japan)")
    ap.add_argument("--fetch", nargs="*", metavar="REGION", help="download the regions' data only (--data indexes it)")
    ap.add_argument("--starts", nargs="*", metavar="NAME", help="bake what the game needs to start at these named "
                    "places (none named: all of them): the sheets within 3 km, and the horizon")
    ap.add_argument("--log", help="also write the log to this file")
    ap.add_argument("--force", action="store_true", help="bake again what is already there")
    ap.add_argument("--offline", action="store_true", help="use the cache only; fail on anything missing")
    a = ap.parse_args()
    if a.log:
        os.makedirs(os.path.dirname(a.log), exist_ok=True)
        _LOG = open(a.log, "a")
    root = a.out or os.path.join(REPO, "assets", "maps", "japan")
    did = False
    try:
        did = _run(a, root)
    except Exception as e:  # the game shows the last FAILED line of a sheet's log
        log(f"FAILED {e}")
        raise
    if a.place or not did:
        place = a.place or "irohazaka"
        compile_region(place_region(place), os.path.join(REPO, "assets", "maps", place), f"res://assets/maps/{place}", a.offline)


def _run(a, root: str) -> bool:
    did = False
    if a.circuit:
        with open(a.circuit, encoding="utf-8") as f:
            drawing = drawn.read(json.load(f))
        out = a.out or os.path.dirname(os.path.abspath(a.circuit))
        compile_region(circuit_region(drawing), out, a.res or out)
        return True
    if a.fetch is not None:
        os.makedirs(CACHE, exist_ok=True)
        open(os.path.join(CACHE, ".gdignore"), "a").close()
        for region in (a.fetch or list(osmlocal.REGIONS)):
            osmlocal.build(CACHE, region, log, step, fetch_only=True)
        did = True
    if a.data is not None:
        os.makedirs(CACHE, exist_ok=True)
        open(os.path.join(CACHE, ".gdignore"), "a").close()
        for region in (a.data or list(osmlocal.REGIONS)):
            osmlocal.build(CACHE, region, log, step)
        log("map data here: " + ", ".join(osmlocal.have(CACHE)))
        did = True
    if a.starts is not None:
        for name in (a.starts or list(STARTS)):
            x, z = (float(v) for v in JAPAN.xz(*STARTS[name]["at"]))
            reach = 3000.0  # SheetManager.BAKE_RADIUS
            done = set()
            for sj in range(int(math.floor((z - reach) / SHEET_SIZE)), int(math.floor((z + reach) / SHEET_SIZE)) + 1):
                for si in range(int(math.floor((x - reach) / SHEET_SIZE)), int(math.floor((x + reach) / SHEET_SIZE)) + 1):
                    dx = max(si * SHEET_SIZE - x, 0.0, x - (si + 1) * SHEET_SIZE)
                    dz = max(sj * SHEET_SIZE - z, 0.0, z - (sj + 1) * SHEET_SIZE)
                    if math.hypot(dx, dz) > reach:
                        continue
                    log(f"start {name}: sheet {si}_{sj}")
                    bake_sheet(si, sj, root, a.offline, a.force)
                    done.add((si // HORIZON_SHEETS, sj // HORIZON_SHEETS))
            hs = HORIZON_SHEETS * SHEET_SIZE
            for hj in range(int(math.floor((z - 18000.0) / hs)), int(math.floor((z + 18000.0) / hs)) + 1):
                for hi in range(int(math.floor((x - 18000.0) / hs)), int(math.floor((x + 18000.0) / hs)) + 1):
                    bake_horizon(hi, hj, root, a.offline, a.force)
        did = True
    if a.init:
        write_descriptor()
        did = True
    if a.sheet_at and a.at:
        x, z = JAPAN.xz(a.at[0], a.at[1])
        si, sj = int(math.floor(float(x) / SHEET_SIZE)), int(math.floor(float(z) / SHEET_SIZE))
        log(f"({a.at[0]}, {a.at[1]}) is at plane ({float(x):.0f}, {float(z):.0f}), sheet {si}_{sj}")
        bake_horizon(si // HORIZON_SHEETS, sj // HORIZON_SHEETS, root, a.offline, a.force)
        bake_sheet(si, sj, root, a.offline, a.force)
        did = True
    if a.horizon:
        bake_horizon(a.horizon[0], a.horizon[1], root, a.offline, a.force)
        did = True
    if a.sheet:
        bake_sheet(a.sheet[0], a.sheet[1], root, a.offline, a.force)
        did = True
    return did


if __name__ == "__main__":
    main()
