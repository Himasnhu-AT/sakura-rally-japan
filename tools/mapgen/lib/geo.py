"""Real-world inputs for the Japan compiler (tools/mapgen/japan.py): a local metric frame around
a latitude/longitude origin, elevation from the GSI tile service and ways from OpenStreetMap,
all cached on disk (tools/mapgen/cache/, not committed).

Elevation: Geospatial Information Authority of Japan (GSI) elevation PNG tiles,
https://maps.gsi.go.jp/development/ichiran.html : dem5a / dem5b (5 m, zoom 15, lidar and
photogrammetry, with gaps over water and unsurveyed ground) and dem (10 m, zoom 1-14, the
whole country). A height is 0.01 m x (R * 65536 + G * 256 + B), two's complement in 24 bits;
(128, 0, 0) is "no data".
Roads, water and buildings: OpenStreetMap, (c) OpenStreetMap contributors, ODbL, read from
regional extracts kept in the game folder (lib/osmlocal.py).
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

GRS80_A = 6378137.0
GRS80_F = 1.0 / 298.257222101
GRS80_E2 = GRS80_F * (2.0 - GRS80_F)
GSI_URL = "https://cyberjapandata.gsi.go.jp/xyz/{layer}/{z}/{x}/{y}.png"
# finest first; a later layer fills what the earlier ones lack
DEM_LAYERS = (("dem5a_png", 15), ("dem5b_png", 15), ("dem_png", 14))
USER_AGENT = "mapgen-terrain/1.0"
TILE = 256


class Frame:
    """Local metres around (lat0, lon0) in Godot axes: +X east, -Z north. The two scales are the
    ellipsoid's radii of curvature at the origin, so distances are true there and within a few
    parts in ten thousand over some tens of kilometres."""

    def __init__(self, lat0: float, lon0: float) -> None:
        self.lat0, self.lon0 = float(lat0), float(lon0)
        phi = math.radians(lat0)
        w2 = 1.0 - GRS80_E2 * math.sin(phi) ** 2
        self.m_lat = GRS80_A * (1.0 - GRS80_E2) / w2 ** 1.5        # metres per radian of latitude
        self.m_lon = GRS80_A / math.sqrt(w2) * math.cos(phi)       # metres per radian of longitude

    def xz(self, lat, lon):
        lat = np.asarray(lat, dtype=np.float64)
        lon = np.asarray(lon, dtype=np.float64)
        return np.radians(lon - self.lon0) * self.m_lon, -np.radians(lat - self.lat0) * self.m_lat

    def latlon(self, x, z):
        x = np.asarray(x, dtype=np.float64)
        z = np.asarray(z, dtype=np.float64)
        return self.lat0 - np.degrees(z / self.m_lat), self.lon0 + np.degrees(x / self.m_lon)


class Lambert:
    """One metric plane for all of Japan: Lambert conformal conic on GRS80, standard parallels
    33 and 43 N, origin 36 N 138 E, in Godot axes (+X east, -Z north at the central meridian).
    Conformal, so shapes and angles are true everywhere; lengths are within about 1 % from
    Kyushu to Hokkaido (1.4 % in Okinawa). The national cell grid (docs/JAPAN.md) is squares of
    this plane. Same interface as Frame."""

    def __init__(self, lat0: float = 36.0, lon0: float = 138.0, lat1: float = 33.0, lat2: float = 43.0) -> None:
        self.lat0, self.lon0, self.lat1, self.lat2 = lat0, lon0, lat1, lat2
        self.e = math.sqrt(GRS80_E2)
        p0, p1, p2 = math.radians(lat0), math.radians(lat1), math.radians(lat2)
        self.n = (math.log(self._m(p1)) - math.log(self._m(p2))) / (math.log(self._t(p1)) - math.log(self._t(p2)))
        self.af = GRS80_A * self._m(p1) / (self.n * self._t(p1) ** self.n)
        self.rho0 = self.af * self._t(p0) ** self.n

    @staticmethod
    def _m(phi):
        return np.cos(phi) / np.sqrt(1.0 - GRS80_E2 * np.sin(phi) ** 2)

    def _t(self, phi):
        es = self.e * np.sin(phi)
        return np.tan(math.pi / 4.0 - phi / 2.0) / ((1.0 - es) / (1.0 + es)) ** (self.e / 2.0)

    def xz(self, lat, lon):
        phi = np.radians(np.asarray(lat, dtype=np.float64))
        th = self.n * np.radians(np.asarray(lon, dtype=np.float64) - self.lon0)
        rho = self.af * self._t(phi) ** self.n
        return rho * np.sin(th), -(self.rho0 - rho * np.cos(th))

    def latlon(self, x, z):
        x = np.asarray(x, dtype=np.float64)
        north = -np.asarray(z, dtype=np.float64)
        rho = np.hypot(x, self.rho0 - north)
        th = np.arctan2(x, self.rho0 - north)
        t = (rho / self.af) ** (1.0 / self.n)
        phi = math.pi / 2.0 - 2.0 * np.arctan(t)
        for _ in range(8):
            es = self.e * np.sin(phi)
            phi = math.pi / 2.0 - 2.0 * np.arctan(t * ((1.0 - es) / (1.0 + es)) ** (self.e / 2.0))
        return np.degrees(phi), self.lon0 + np.degrees(th / self.n)

    def params(self) -> dict:
        """What the runtime needs to turn a latitude and longitude into plane coordinates."""
        return {"lat0": self.lat0, "lon0": self.lon0, "lat1": self.lat1, "lat2": self.lat2, "n": self.n,
                "af": self.af, "rho0": self.rho0, "e": self.e}


def box_latlon(proj, x0: float, z0: float, x1: float, z1: float, pad: float = 0.0) -> tuple:
    """(south, west, north, east) containing plane box x0..x1, z0..z1 grown by `pad` metres."""
    t = np.linspace(0.0, 1.0, 9)
    xs = np.concatenate([x0 - pad + (x1 - x0 + 2 * pad) * t] * 2 + [np.full(9, x0 - pad), np.full(9, x1 + pad)])
    zs = np.concatenate([np.full(9, z0 - pad), np.full(9, z1 + pad)] + [z0 - pad + (z1 - z0 + 2 * pad) * t] * 2)
    lat, lon = proj.latlon(xs, zs)
    return float(lat.min()), float(lon.min()), float(lat.max()), float(lon.max())


def tile_pixels(lat, lon, zoom: int):
    """Fractional global Web Mercator pixel coordinates at `zoom` (tile = px // 256)."""
    n = TILE * 2.0 ** zoom
    lat = np.asarray(lat, dtype=np.float64)
    lon = np.asarray(lon, dtype=np.float64)
    px = (lon + 180.0) / 360.0 * n
    py = (1.0 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2.0 * n
    return px, py


def _get(url: str, data: bytes | None = None, timeout: float = 60.0) -> bytes | None:
    """The body, or None for 404 (a tile the layer does not have)."""
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"cannot fetch {url}: {last}")


def _tile(cache: str, layer: str, z: int, x: int, y: int, offline: bool) -> np.ndarray | None:
    """One elevation tile as float32 metres (NaN = no data), from the cache or the service."""
    from PIL import Image
    path = os.path.join(cache, "gsi", layer, str(z), str(x), f"{y}.png")
    if os.path.exists(path + ".none"):
        return None
    if not os.path.exists(path):
        if offline:
            return None
        body = _get(GSI_URL.format(layer=layer, z=z, x=x, y=y))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if body is None:
            open(path + ".none", "w").close()
            return None
        tmp = f"{path}.{os.getpid()}.tmp"  # several compilers may fetch the same tile at once
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
    with open(path, "rb") as f:
        rgb = np.asarray(Image.open(io.BytesIO(f.read())).convert("RGB")).astype(np.int64)
    v = rgb[..., 0] * 65536 + rgb[..., 1] * 256 + rgb[..., 2]
    h = np.where(v < 2 ** 23, v, v - 2 ** 24).astype(np.float32) * 0.01
    h[v == 2 ** 23] = np.nan
    return h


class Mosaic:
    """The tiles of one layer over a latitude/longitude box, joined."""

    def __init__(self, cache: str, layer: str, zoom: int, lat_s: float, lat_n: float, lon_w: float,
                 lon_e: float, offline: bool = False) -> None:
        self.layer, self.zoom = layer, zoom
        px, py = tile_pixels(np.array([lat_n, lat_s]), np.array([lon_w, lon_e]), zoom)
        self.tx0, self.ty0 = int(px[0] // TILE), int(py[0] // TILE)
        tx1, ty1 = int(px[1] // TILE), int(py[1] // TILE)
        nx, ny = tx1 - self.tx0 + 1, ty1 - self.ty0 + 1
        self.h = np.full((ny * TILE, nx * TILE), np.nan, dtype=np.float32)
        jobs = [(tx, ty) for ty in range(self.ty0, ty1 + 1) for tx in range(self.tx0, tx1 + 1)]
        with ThreadPoolExecutor(max_workers=6) as ex:
            tiles = list(ex.map(lambda t: _tile(cache, layer, zoom, t[0], t[1], offline), jobs))
        self.tiles = 0
        for (tx, ty), t in zip(jobs, tiles):
            if t is None:
                continue
            self.tiles += 1
            self.h[(ty - self.ty0) * TILE:(ty - self.ty0 + 1) * TILE,
                   (tx - self.tx0) * TILE:(tx - self.tx0 + 1) * TILE] = t
        self.wanted = len(jobs)

    def sample(self, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
        """Bilinear between pixel centres; NaN where any of the four is missing or outside."""
        px, py = tile_pixels(lat, lon, self.zoom)
        fx = px - self.tx0 * TILE - 0.5
        fy = py - self.ty0 * TILE - 0.5
        ny, nx = self.h.shape
        ok = (fx >= 0) & (fy >= 0) & (fx <= nx - 1) & (fy <= ny - 1)
        fx = np.clip(fx, 0, nx - 1.0001)
        fy = np.clip(fy, 0, ny - 1.0001)
        i = np.floor(fx).astype(np.int64)
        j = np.floor(fy).astype(np.int64)
        u = (fx - i).astype(np.float32)
        v = (fy - j).astype(np.float32)
        h = self.h
        out = (h[j, i] * (1 - u) + h[j, i + 1] * u) * (1 - v) + (h[j + 1, i] * (1 - u) + h[j + 1, i + 1] * u) * v
        out = out.astype(np.float64)
        out[~ok] = np.nan
        return out


class Dem:
    """Ground height at local (x, z): the finest layer that has data there."""

    def __init__(self, frame: Frame, cache: str, layers=DEM_LAYERS, offline: bool = False) -> None:
        self.frame, self.cache, self.layers, self.offline = frame, cache, layers, offline
        self.mosaics: list[Mosaic] = []

    def load(self, x0: float, z0: float, x1: float, z1: float, pad: float = 60.0) -> "Dem":
        s, w, n, e = box_latlon(self.frame, x0, z0, x1, z1, pad)
        self.mosaics = [Mosaic(self.cache, layer, zoom, s, n, w, e, self.offline) for layer, zoom in self.layers]
        return self

    def report(self) -> str:
        return ", ".join(f"{m.layer} z{m.zoom} {m.tiles}/{m.wanted} tiles" for m in self.mosaics)

    def heights(self, x, z, fill: float = 0.0, only: int | None = None) -> np.ndarray:
        """Heights at x, z (any shape). `only`: use just that layer index (NaN where it has none)."""
        x = np.asarray(x, dtype=np.float64)
        z = np.asarray(z, dtype=np.float64)
        shape = x.shape
        xf, zf = x.ravel(), z.ravel()
        out = np.full(xf.shape, np.nan)
        for a in range(0, len(xf), 1 << 20):
            b = min(len(xf), a + (1 << 20))
            lat, lon = self.frame.latlon(xf[a:b], zf[a:b])
            part = out[a:b]
            for k, m in enumerate(self.mosaics):
                if only is not None and k != only:
                    continue
                need = np.isnan(part)
                if not need.any():
                    break
                part[need] = m.sample(lat[need], lon[need])
        if only is None and not (isinstance(fill, float) and math.isnan(fill)):
            out[np.isnan(out)] = fill
        return out.reshape(shape)


def point_heights(cache: str, lat, lon, layer: str = "dem_png", zoom: int = 14, offline: bool = False) -> np.ndarray:
    """Heights at single points from one layer, reading only the tiles the points are in (NaN
    where the layer has none). The same answer whoever asks: what a tunnel's or a bridge's ends
    are measured with, so two sheets agree on it."""
    lat = np.atleast_1d(np.asarray(lat, dtype=np.float64))
    lon = np.atleast_1d(np.asarray(lon, dtype=np.float64))
    px, py = tile_pixels(lat, lon, zoom)
    out = np.full(lat.shape, np.nan)
    tiles = {}
    for k in range(len(lat)):
        tx, ty = int(px[k] // TILE), int(py[k] // TILE)
        if (tx, ty) not in tiles:
            tiles[(tx, ty)] = _tile(cache, layer, zoom, tx, ty, offline)
        t = tiles[(tx, ty)]
        if t is None:
            continue
        fx = min(max(px[k] - tx * TILE - 0.5, 0.0), TILE - 1.0001)
        fy = min(max(py[k] - ty * TILE - 0.5, 0.0), TILE - 1.0001)
        i, j = int(fx), int(fy)
        u, v = fx - i, fy - j
        out[k] = (t[j, i] * (1 - u) + t[j, i + 1] * u) * (1 - v) + (t[j + 1, i] * (1 - u) + t[j + 1, i + 1] * u) * v
    return out


