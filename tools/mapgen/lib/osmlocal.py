"""OpenStreetMap from files in the game folder, not from a query service.

The compiler used to ask a public Overpass server for the roads, water and buildings of every
window it built. Those servers are shared and often full: a sheet could wait minutes for an
answer, or get none. Now the data is local. Japan comes from Geofabrik in eight regional
extracts (https://download.geofabrik.de/asia/japan.html, OpenStreetMap contributors, ODbL); each
is downloaded once, reduced to what the compiler uses and kept as one SQLite file in
assets/maps/japan/data/osm/<region>.sqlite, which ships with the game. The download itself is
deleted after it is read.

What is kept, in tiles of TILE degrees (a window reads the tiles it touches):
  roads      every highway way of a class the compiler knows (osmroads.CLASS_RANK), with its
             node ids, its geometry and the tags that matter
  water      the outer rings of natural=water (closed ways and multipolygon relations)
  buildings  each building's bounding box, levels and height

query() answers in the shape the Overpass answers had ({"elements": [...]}), so the rest of
the compiler reads it as before. ensure() makes sure the regions a window lies in are there:
a region not yet in the folder is downloaded and indexed then (minutes, once).

    uv run --with numpy --with osmium python tools/mapgen/japan.py --data kanto kansai
"""
from __future__ import annotations

import json
import os
import sqlite3
import struct
import time
import urllib.error
import urllib.request
import zlib

import numpy as np

from . import osmroads

TILE = 0.04  # degrees: about 3.6 km east-west by 4.4 km north-south
FORMAT = 1   # of the index; another number and a region is indexed again
ROADS, WATER, BUILDINGS = 0, 1, 2
REGIONS = {"hokkaido": "Hokkaido", "tohoku": "Tohoku", "kanto": "Kanto", "chubu": "Chubu", "kansai": "Kansai",
           "chugoku": "Chugoku", "shikoku": "Shikoku", "kyushu": "Kyushu"}
URL = "https://download.geofabrik.de/asia/japan/{id}/{id}-latest.osm.pbf"
USER_AGENT = "mapgen-terrain/1.0"
# the tags of a road the compiler reads (osmroads.way_attrs, lib/spans.py)
ROAD_TAGS = ("highway", "name", "ref", "oneway", "junction", "lanes", "width", "surface", "layer", "bridge",
             "tunnel", "area", "covered")
_HEAD = struct.Struct("<qHH")
_WATER = struct.Struct("<qI")
_BUILDING = np.dtype([("box", "<i4", 4), ("levels", "<i2"), ("height", "<i2")])


def osm_dir(data: str) -> str:
    return os.path.join(data, "osm")


def db_path(data: str, region: str) -> str:
    return os.path.join(osm_dir(data), f"{region}.sqlite")


def have(data: str) -> list:
    """The regions indexed in this folder."""
    return [r for r in REGIONS if os.path.exists(db_path(data, r))]


# ---------------------------------------------------------------------- which region

def _outlines(data: str) -> dict:
    """{region: [ring (n, 2) of (lon, lat)]} from regions.json (written by --data from
    Geofabrik's index), or {} when it is not there."""
    path = os.path.join(osm_dir(data), "regions.json")
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return {k: [np.array(r) for r in v] for k, v in json.load(f).items()}


def _inside(ring: np.ndarray, lon: float, lat: float) -> bool:
    x, y = ring[:, 0], ring[:, 1]
    x2, y2 = np.roll(x, -1), np.roll(y, -1)
    cross = ((y > lat) != (y2 > lat)) & (lon < (x2 - x) * (lat - y) / np.where(y2 == y, 1e-12, y2 - y) + x)
    return bool(cross.sum() % 2)


def needed(data: str, box: tuple) -> list:
    """The regions the box (south, west, north, east) lies in."""
    s, w, n, e = box
    out = []
    for region, rings in _outlines(data).items():
        hit = False
        for lat in (s, (s + n) / 2.0, n):
            for lon in (w, (w + e) / 2.0, e):
                hit = hit or any(_inside(r, lon, lat) for r in rings)
        if hit:
            out.append(region)
    return out


def write_outlines(data: str, index_json: str) -> None:
    """regions.json from Geofabrik's index-v1.json (the one with geometry): the outer rings of
    the eight regions."""
    with open(index_json) as f:
        feats = json.load(f)["features"]
    out = {}
    for ft in feats:
        rid = ft["properties"].get("id")
        if rid not in REGIONS or ft["properties"].get("parent") != "japan":
            continue
        g = ft["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        out[rid] = [[[round(p[0], 4), round(p[1], 4)] for p in poly[0]] for poly in polys]
    os.makedirs(osm_dir(data), exist_ok=True)
    with open(os.path.join(osm_dir(data), "regions.json"), "w") as f:
        json.dump(out, f, separators=(",", ":"))


# ---------------------------------------------------------------------- making a region

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _download(url: str, path: str, title: str, step) -> None:
    """The file at url to path, resumed if a part of it is there, saying how far it is."""
    part = path + ".download"
    for attempt in range(6):
        done = os.path.getsize(part) if os.path.exists(part) else 0
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={done}-"})
        try:
            with urllib.request.urlopen(req, timeout=60.0) as r:
                if r.status != 206:
                    done = 0  # the server sends the whole file
                total = done + int(r.headers.get("Content-Length", "0"))
                said = time.time()
                with open(part, "ab" if done else "wb") as f:
                    while True:
                        buf = r.read(1 << 20)
                        if not buf:
                            break
                        f.write(buf)
                        done += len(buf)
                        if time.time() - said > 2.0:
                            said = time.time()
                            step(f"Downloading map data: {title}, {done / 1e6:.0f} of {total / 1e6:.0f} MB")
            if total and done >= total:
                os.replace(part, path)
                return
        except urllib.error.HTTPError as e:
            if e.code == 416 and done:  # all of it is there already
                os.replace(part, path)
                return
            step(f"Downloading map data: {title}, the server said {e.code}, trying again")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            step(f"Downloading map data: {title}, no connection ({type(e).__name__}), trying again")
        time.sleep(3.0 * (attempt + 1))
    raise RuntimeError(f"the map data of {title} could not be downloaded ({url})")


def _tiles_of(lat: list, lon: list) -> set:
    """Tiles a line through points (in 1e-7 degrees) touches: those of its points, and those a
    long segment crosses between two of them."""
    k = TILE * 1e7
    tx = [int(v // k) for v in lon]
    ty = [int(v // k) for v in lat]
    out = set(zip(tx, ty))
    if len(out) > 1:
        for i in range(len(tx) - 1):
            if abs(tx[i + 1] - tx[i]) > 1 or abs(ty[i + 1] - ty[i]) > 1 or (tx[i + 1] != tx[i] and ty[i + 1] != ty[i]):
                for a in range(min(tx[i], tx[i + 1]), max(tx[i], tx[i + 1]) + 1):
                    for b in range(min(ty[i], ty[i + 1]), max(ty[i], ty[i + 1]) + 1):
                        out.add((a, b))
    return out


def _num10(text) -> int:
    try:
        return int(min(max(float(str(text).split(";")[0].replace("m", "").strip()) * 10.0, 0.0), 32000.0))
    except (TypeError, ValueError):
        return -1


def index(pbf: str, out: str, title: str, step) -> dict:
    """Reads an .osm.pbf and writes the SQLite index. Returns what went in, in numbers."""
    import osmium

    tiles: dict = {}
    count = {"roads": 0, "water": 0, "buildings": 0}
    keep = set(osmroads.CLASS_RANK)
    k = TILE * 1e7

    def put(kind: int, tx: int, ty: int, rec: bytes) -> None:
        b = tiles.get((kind, tx, ty))
        if b is None:
            b = tiles[(kind, tx, ty)] = bytearray()
        b += rec

    fp = (osmium.FileProcessor(pbf)
          .with_areas(osmium.filter.TagFilter(("natural", "water")))
          .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY | osmium.osm.AREA))
          .with_filter(osmium.filter.KeyFilter("highway", "building", "natural")))
    seen = 0
    said = time.time()
    for obj in fp:
        seen += 1
        if time.time() - said > 2.0:
            said = time.time()
            step(f"Reading map data: {title}, {count['roads'] / 1e6:.2f} M roads, {count['buildings'] / 1e6:.2f} M buildings")
        tags = obj.tags
        if obj.is_way():
            hw = tags.get("highway")
            if hw is not None:
                base = hw[:-5] if hw.endswith("_link") else hw
                if base not in keep or tags.get("area") == "yes":
                    continue
                ids, lat, lon = [], [], []
                for nd in obj.nodes:
                    loc = nd.location
                    if loc.valid():
                        ids.append(nd.ref)
                        lat.append(loc.y)
                        lon.append(loc.x)
                if len(ids) < 2:
                    continue
                t = json.dumps({key: tags[key] for key in ROAD_TAGS if key in tags}, ensure_ascii=False,
                               separators=(",", ":")).encode()
                n = len(ids)
                rec = (_HEAD.pack(obj.id, n, len(t)) + t + struct.pack(f"<{n}q", *ids)
                       + struct.pack(f"<{n}i", *lat) + struct.pack(f"<{n}i", *lon))
                for tx, ty in _tiles_of(lat, lon):
                    put(ROADS, tx, ty, rec)
                count["roads"] += 1
            elif tags.get("building", "no") != "no":
                lat, lon = [], []
                for nd in obj.nodes:
                    loc = nd.location
                    if loc.valid():
                        lat.append(loc.y)
                        lon.append(loc.x)
                if len(lat) < 3:
                    continue
                a, b, c, d = min(lat), min(lon), max(lat), max(lon)
                rec = struct.pack("<4i2h", a, b, c, d, _num10(tags.get("building:levels")), _num10(tags.get("height")))
                put(BUILDINGS, int(((b + d) // 2) // k), int(((a + c) // 2) // k), rec)
                count["buildings"] += 1
        elif obj.is_area() and tags.get("natural") == "water":
            for ring in obj.outer_rings():
                lat, lon = [], []
                for nd in ring:
                    loc = nd.location
                    if loc.valid():
                        lat.append(loc.y)
                        lon.append(loc.x)
                n = len(lat)
                if n < 4:
                    continue
                if lat[0] != lat[-1] or lon[0] != lon[-1]:
                    lat.append(lat[0])
                    lon.append(lon[0])
                    n += 1
                rec = _WATER.pack(obj.orig_id(), n) + struct.pack(f"<{n}i", *lat) + struct.pack(f"<{n}i", *lon)
                for tx in range(int(min(lon) // k), int(max(lon) // k) + 1):
                    for ty in range(int(min(lat) // k), int(max(lat) // k) + 1):
                        put(WATER, tx, ty, rec)
                count["water"] += 1
    step(f"Writing map data: {title}")
    if os.path.exists(out):
        os.remove(out)
    db = sqlite3.connect(out)
    db.execute("CREATE TABLE tiles (kind INTEGER, tx INTEGER, ty INTEGER, data BLOB, PRIMARY KEY (kind, tx, ty)) WITHOUT ROWID")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.executemany("INSERT INTO tiles VALUES (?, ?, ?, ?)",
                   ((kind, tx, ty, zlib.compress(bytes(b), 6)) for (kind, tx, ty), b in tiles.items()))
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("format", str(FORMAT)), ("tile", str(TILE)), ("source", os.path.basename(pbf)),
                                                     ("made", time.strftime("%Y-%m-%d")), ("counts", json.dumps(count))])
    db.commit()
    db.close()
    return count


def build(data: str, region: str, log=print, step=print, fetch_only: bool = False) -> None:
    """Region's index, unless it is there: downloaded, read, written. One process does it;
    another that needs the same region waits for that one. `fetch_only`: the download alone
    (the index is made by whoever needs the region next, or by a second call)."""
    path = db_path(data, region)
    if os.path.exists(path):
        return
    title = REGIONS[region]
    os.makedirs(osm_dir(data), exist_ok=True)
    if fetch_only and os.path.exists(os.path.join(osm_dir(data), f"{region}-latest.osm.pbf")):
        return
    lock = os.path.join(osm_dir(data), f"{region}.lock")
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                with open(lock) as f:
                    owner = int(f.read().strip() or "0")
            except (OSError, ValueError):
                owner = 0
            if not _alive(owner):
                try:
                    os.remove(lock)
                except OSError:
                    pass
                continue
            step(f"Waiting for the map data of {title}, which is being fetched")
            time.sleep(2.0)
            if os.path.exists(path):
                return
    try:
        if os.path.exists(path):
            return
        t0 = time.time()
        pbf = os.path.join(osm_dir(data), f"{region}-latest.osm.pbf")
        if not os.path.exists(pbf):
            free = _free(osm_dir(data))
            if free < 1.5e9:
                raise RuntimeError(f"the map data of {title} needs about 1.5 GB of free disk for a while; {free / 1e9:.1f} GB is free")
            _download(URL.format(id=region), pbf, title, step)
        if fetch_only:
            log(f"map data: {title} downloaded, {os.path.getsize(pbf) / 1e6:.0f} MB in {time.time() - t0:.0f} s")
            return
        t1 = time.time()
        count = index(pbf, path + ".tmp", title, step)
        os.replace(path + ".tmp", path)
        os.remove(pbf)
        log(f"map data: {title} indexed, {count['roads']} roads, {count['water']} waters, {count['buildings']} buildings, "
            f"{os.path.getsize(path) / 1e6:.0f} MB (download {t1 - t0:.0f} s, index {time.time() - t1:.0f} s)")
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def _free(path: str) -> float:
    st = os.statvfs(path)
    return float(st.f_bavail) * st.f_frsize


def ensure(data: str, box: tuple, log=print, step=print, offline: bool = False) -> None:
    """The regions the box lies in are indexed, or are made now (not when offline)."""
    for region in needed(data, box):
        if os.path.exists(db_path(data, region)):
            continue
        if offline:
            raise RuntimeError(f"offline, and the map data of {REGIONS[region]} is not in {osm_dir(data)}")
        build(data, region, log, step)
    if not have(data):
        raise RuntimeError(f"no map data in {osm_dir(data)} (tools/mapgen/japan.py --data <region>)")


# ---------------------------------------------------------------------- reading

def query(data: str, box: tuple, kinds: tuple = (ROADS, WATER, BUILDINGS), spans_only: bool = False) -> dict:
    """What lies in the box (south, west, north, east): {"elements": [...]}, in the shape of an
    Overpass answer. A road: {"type": "way", "id", "nodes", "geometry": [{"lat", "lon"}],
    "tags"}; a water outline: the same, closed, tagged natural=water; a building: {"type":
    "way", "id", "bounds": {"minlat", ...}, "tags"}. `spans_only`: of the roads, only tunnels and
    bridges (lib/spans.py reads a wide box of them)."""
    s, w, n, e = box
    si, wi, ni, ei = (int(round(v * 1e7)) for v in (s, w, n, e))
    tx0, tx1 = int(w // TILE), int(e // TILE)
    ty0, ty1 = int(s // TILE), int(n // TILE)
    out = []
    seen = (set(), set())
    for region in have(data):
        db = sqlite3.connect(f"file:{db_path(data, region)}?mode=ro&immutable=1", uri=True)
        rows = db.execute("SELECT kind, data FROM tiles WHERE tx BETWEEN ? AND ? AND ty BETWEEN ? AND ? AND kind IN (%s)"
                          % ",".join(str(int(k)) for k in kinds), (tx0, tx1, ty0, ty1)).fetchall()
        db.close()
        for kind, blob in rows:
            raw = zlib.decompress(blob)
            if kind == ROADS:
                off, end = 0, len(raw)
                while off < end:
                    wid, cnt, tl = _HEAD.unpack_from(raw, off)
                    off += _HEAD.size
                    tags = raw[off:off + tl]
                    off += tl
                    start = off
                    off += cnt * 16
                    if wid in seen[0] or (spans_only and b'"tunnel"' not in tags and b'"bridge"' not in tags):
                        continue
                    lat = np.frombuffer(raw, "<i4", cnt, start + cnt * 8)
                    lon = np.frombuffer(raw, "<i4", cnt, start + cnt * 12)
                    if lat.max() < si or lat.min() > ni or lon.max() < wi or lon.min() > ei:
                        continue
                    seen[0].add(wid)
                    out.append({"type": "way", "id": wid, "nodes": np.frombuffer(raw, "<i8", cnt, start).tolist(),
                                "geometry": [{"lat": a, "lon": b} for a, b in zip((lat * 1e-7).tolist(), (lon * 1e-7).tolist())],
                                "tags": json.loads(tags)})
            elif kind == WATER:
                off, end = 0, len(raw)
                while off < end:
                    wid, cnt = _WATER.unpack_from(raw, off)
                    off += _WATER.size
                    start = off
                    off += cnt * 8
                    lat = np.frombuffer(raw, "<i4", cnt, start)
                    lon = np.frombuffer(raw, "<i4", cnt, start + cnt * 4)
                    key = (wid, cnt, int(lat[0]))
                    if key in seen[1] or lat.max() < si or lat.min() > ni or lon.max() < wi or lon.min() > ei:
                        continue
                    seen[1].add(key)
                    out.append({"type": "way", "id": wid, "tags": {"natural": "water"},
                                "geometry": [{"lat": a, "lon": b} for a, b in zip((lat * 1e-7).tolist(), (lon * 1e-7).tolist())]})
            else:
                B = np.frombuffer(raw, _BUILDING)
                box4 = B["box"]
                ok = (box4[:, 2] >= si) & (box4[:, 0] <= ni) & (box4[:, 3] >= wi) & (box4[:, 1] <= ei)
                for b, lv, ht in zip((box4[ok] * 1e-7).tolist(), B["levels"][ok].tolist(), B["height"][ok].tolist()):
                    tags = {"building": "yes"}
                    if lv >= 0:
                        tags["building:levels"] = str(lv / 10.0)
                    if ht >= 0:
                        tags["height"] = str(ht / 10.0)
                    out.append({"type": "way", "id": 0, "bounds": {"minlat": b[0], "minlon": b[1], "maxlat": b[2], "maxlon": b[3]},
                                "tags": tags})
    return {"elements": out}
