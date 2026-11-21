"""A place written as cells for streaming (scripts/world/cell_streamer.gd, docs/JAPAN.md).

The terrain rectangle is cut into square cells. Each cell is two files next to map.json:

  cells/<i>_<j>.far    what the cell shows from a distance: its terrain every 16 m and its
                       roads as plain ribbons
  cells/<i>_<j>.near   the cell in full: terrain chunks, road ribbons, mouths, rails, walls,
                       tunnels, planting (instances), colliders, its surface grid

Everything in a cell is stored relative to the cell's corner (x and z; heights stay absolute),
so a cell's numbers are small however far the cell is from the place's origin and float32 keeps
them exact enough anywhere. A file is a 16 byte header (magic, descriptor length, blob length,
compressed length; little-endian u32), the descriptor as JSON, and the blob (lib/meshpack.py
layout) compressed with zlib. The descriptor is a pack in small: meshes, raw, and for a near
file instances and collision_boxes.
"""
from __future__ import annotations

import glob
import json
import os
import struct
import zlib

import numpy as np

from .meshpack import MeshBuilder, MeshPack

NEAR_MAGIC = b"SRCN"
FAR_MAGIC = b"SRCF"


class Cells:
    """The cells of box `bounds`. What lies outside the box is not written (a sheet is compiled
    with a margin around it for context). `national`: cells are named by their place in the
    national grid (corner / size), so the files of neighbouring sheets fit together; otherwise
    from 0 at the box's corner."""

    def __init__(self, bounds, size: float, national: bool = False) -> None:
        self.x0, self.z0 = float(bounds[0]), float(bounds[1])
        self.size = float(size)
        self.nx = int(round((bounds[2] - bounds[0]) / size))
        self.nz = int(round((bounds[3] - bounds[1]) / size))
        self.base = (int(round(self.x0 / size)), int(round(self.z0 / size))) if national else (0, 0)
        self.national = national
        self.near: dict[tuple, MeshPack] = {}
        self.far: dict[tuple, MeshPack] = {}
        self.instances: dict[tuple, dict] = {}
        self.boxes: dict[tuple, list] = {}
        self._last = None

    def key_of(self, x: float, z: float) -> tuple[int, int] | None:
        """The cell (0-based within the box) of a point, or None outside the box."""
        i, j = int(np.floor((x - self.x0) / self.size)), int(np.floor((z - self.z0) / self.size))
        return (i, j) if 0 <= i < self.nx and 0 <= j < self.nz else None

    def name(self, key) -> str:
        return f"{key[0] + self.base[0]}_{key[1] + self.base[1]}"

    def corner(self, key) -> tuple[float, float]:
        return self.x0 + key[0] * self.size, self.z0 + key[1] * self.size

    def pack(self, key, far: bool = False) -> MeshPack:
        return (self.far if far else self.near).setdefault(key, MeshPack())

    def add(self, name: str, pos, idx, *, key=None, far: bool = False, **kw) -> dict:
        """MeshPack.add into the cell the mesh lies in (the middle of its box, or `key`)."""
        pos = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
        if len(pos) == 0 or len(np.asarray(idx).ravel()) == 0:
            return {}
        if key is None:
            c = (pos.min(axis=0) + pos.max(axis=0)) / 2.0
            key = self.key_of(c[0], c[2])
            if key is None:
                return {}
        ox, oz = self.corner(key)
        self._last = (key, far)
        return self.pack(key, far).add(name, pos - np.array([ox, 0.0, oz]), idx, **kw)

    def add_raw(self, name: str, data, dtype: str, key=None, **meta) -> dict:
        """A raw block beside the mesh added last (a ribbon's second uv set), or in `key`."""
        k, far = (key, False) if key is not None else self._last
        return self.pack(k, far).add_raw(name, data, dtype, **meta)

    def put_instances(self, placed: dict) -> None:
        for name, rows in placed.items():
            for x, y, z, yaw, sc in rows:
                key = self.key_of(x, z)
                if key is None:
                    continue
                ox, oz = self.corner(key)
                self.instances.setdefault(key, {}).setdefault(name, []).append(
                    [round(x - ox, 2), y, round(z - oz, 2), yaw, sc])

    def put_boxes(self, boxes: list) -> None:
        for b in boxes:
            key = self.key_of(b[0], b[2])
            if key is None:
                continue
            ox, oz = self.corner(key)
            self.boxes.setdefault(key, []).append([round(b[0] - ox, 3), b[1], round(b[2] - oz, 3), *b[3:]])

    def write(self, out_dir: str, res_dir: str) -> dict:
        """Write every cell under out_dir/cells and return map.json's "cells" index."""
        cdir = os.path.join(out_dir, "cells")
        os.makedirs(cdir, exist_ok=True)
        for old in glob.glob(os.path.join(cdir, "*.near")) + glob.glob(os.path.join(cdir, "*.far")):
            os.remove(old)
        index = {}
        totals = {"near": 0, "far": 0, "near_raw": 0, "far_raw": 0}
        for j in range(self.nz):
            for i in range(self.nx):
                key = (i, j)
                entry = {}
                for kind, magic, packs in (("far", FAR_MAGIC, self.far), ("near", NEAR_MAGIC, self.near)):
                    pack = packs.get(key)
                    if pack is None:
                        continue
                    meta = {"key": [i + self.base[0], j + self.base[1]], "meshes": pack.meshes, "raw": pack.raw}
                    if kind == "near":
                        meta["instances"] = self.instances.get(key, {})
                        meta["collision_boxes"] = self.boxes.get(key, [])
                    js = json.dumps(meta, separators=(",", ":")).encode()
                    blob = bytes(pack.buf)
                    comp = zlib.compress(blob, 6)
                    with open(os.path.join(cdir, f"{self.name(key)}.{kind}"), "wb") as f:
                        f.write(struct.pack("<4sIII", magic, len(js), len(blob), len(comp)))
                        f.write(js)
                        f.write(comp)
                    size = 16 + len(js) + len(comp)
                    entry[kind] = size
                    totals[kind] += size
                    totals[kind + "_raw"] += len(js) + len(blob)
                if entry:
                    entry["instances"] = sum(len(v) for v in self.instances.get(key, {}).values())
                    entry["tris"] = sum(d.get("icount", 0) for d in self.near[key].meshes) // 3 if key in self.near else 0
                    index[self.name(key)] = entry
        origin = [0.0, 0.0] if self.national else [self.x0, self.z0]
        return {"size": self.size, "origin": origin, "count": [self.nx, self.nz],
                "dir": f"{res_dir}/cells", "list": index, "bytes": totals}


class CellBuilder(MeshBuilder):
    """A MeshBuilder whose pieces (a post, a rail beam, a wall panel) each go to the cell they
    stand in, and within it to a block of BLOCK m; `flush` writes one flat-shaded mesh per
    block, so no single mesh is large to upload or to cull."""

    BLOCK = 250.0

    def __init__(self, cells: Cells) -> None:
        super().__init__()
        self.cells = cells
        self.parts: dict[tuple, MeshBuilder] = {}

    def add(self, pos, idx, color) -> None:
        pos = np.asarray(pos, dtype=np.float64).reshape(-1, 3)
        c = pos.mean(axis=0)
        key = self.cells.key_of(c[0], c[2])
        if key is None:
            return
        ox, oz = self.cells.corner(key)
        block = (int((c[0] - ox) // self.BLOCK), int((c[2] - oz) // self.BLOCK))
        self.parts.setdefault((key, block), MeshBuilder()).add(pos, idx, color)

    def flush(self, name: str, far: bool = False, **kw) -> int:
        tris = 0
        for (key, block), mb in self.parts.items():
            p, nr, c, idx = mb.flat()
            if len(idx):
                self.cells.add(f"{name}_{block[0]}_{block[1]}", p, idx, key=key, far=far, col=c, nrm=nr, **kw)
                tris += len(idx) // 3
        return tris
