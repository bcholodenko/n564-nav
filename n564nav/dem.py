# SPDX-License-Identifier: GPL-3.0-or-later
"""Terrain from Terrarium elevation tiles (AWS Terrain Tiles / Mapzen):
seamless sampling across tiles, point elevation, hillshade and contours.

Terrarium PNG: elevation_m = R * 256 + G + B / 256 - 32768.
"""
import io
import math
import os
import sqlite3
from collections import OrderedDict

import numpy as np

try:
    import cairo
except ImportError:          # point lookups can still use pygame (see load_png)
    cairo = None

TILE = 256


def decode_terrarium_png(data):
    if cairo is not None:
        s = cairo.ImageSurface.create_from_png(io.BytesIO(data))
        w, h = s.get_width(), s.get_height()
        a = np.frombuffer(s.get_data(), np.uint8).reshape(h, s.get_stride())[:, :w * 4]
        a = a.reshape(h, w, 4)
        r, g, b = a[:, :, 2].astype(np.float32), a[:, :, 1].astype(np.float32), a[:, :, 0].astype(np.float32)
    else:
        import pygame
        surf = pygame.image.load(io.BytesIO(data), "t.png")
        arr = pygame.surfarray.pixels3d(surf)
        r, g, b = (arr[:, :, i].T.astype(np.float32) for i in range(3))
    return r * 256.0 + g + b / 256.0 - 32768.0


class Terrain:
    """Reads MBTiles files of Terrarium PNG tiles. `path` may name several
    files separated by os.pathsep (one per downloaded area); a tile comes
    from the first file that has it."""

    def __init__(self, path, cache=48):
        self.path = path
        self.dbs = [sqlite3.connect("file:%s?mode=ro" % p, uri=True, check_same_thread=False)
                    for p in path.split(os.pathsep) if p]
        self.db = self.dbs[0]
        meta = dict(self.db.execute("SELECT name, value FROM metadata").fetchall())
        self.meta = meta
        lo, hi = [], []
        for db in self.dbs:
            m = dict(db.execute("SELECT name, value FROM metadata").fetchall())
            r = db.execute("SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
            lo.append(int(m.get("minzoom", r[0] or 0)))
            hi.append(int(m.get("maxzoom", r[1] or 0)))
        self.minzoom, self.maxzoom = min(lo), max(hi)
        self.cache = OrderedDict()
        self.cache_n = cache

    @staticmethod
    def is_terrain(path):
        try:
            db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
            meta = dict(db.execute("SELECT name, value FROM metadata").fetchall())
            db.close()
        except sqlite3.Error:
            return False
        return meta.get("encoding") == "terrarium" or meta.get("type") == "terrain"

    def tile(self, z, x, y):
        key = (z, x, y)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        n = 1 << z
        arr = None
        if 0 <= y < n:
            row = None
            for db in self.dbs:
                row = db.execute(
                    "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                    (z, x % n, n - 1 - y)).fetchone()
                if row:
                    break
            if row:
                try:
                    arr = decode_terrarium_png(row[0])
                except Exception:
                    arr = None
        self.cache[key] = arr
        if len(self.cache) > self.cache_n:
            self.cache.popitem(last=False)
        return arr

    def sample(self, dz, gx, gy):
        """Bilinear elevation at global pixel coords (arrays) of zoom dz.
        Returns an array (NaN where no data)."""
        gx = np.asarray(gx, np.float64)
        gy = np.asarray(gy, np.float64)
        x0 = np.floor(gx - 0.5).astype(np.int64)
        y0 = np.floor(gy - 0.5).astype(np.int64)
        fx = (gx - 0.5) - x0
        fy = (gy - 0.5) - y0
        tx0, ty0 = int(x0.min()) // TILE, int(y0.min()) // TILE
        tx1, ty1 = int(x0.max() + 1) // TILE, int(y0.max() + 1) // TILE
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 16:
            return np.full(gx.shape, np.nan)
        mosaic = np.full(((ty1 - ty0 + 1) * TILE, (tx1 - tx0 + 1) * TILE), np.nan, np.float32)
        have = False
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                a = self.tile(dz, tx, ty)
                if a is not None and a.shape == (TILE, TILE):
                    mosaic[(ty - ty0) * TILE:(ty - ty0 + 1) * TILE,
                           (tx - tx0) * TILE:(tx - tx0 + 1) * TILE] = a
                    have = True
        if not have:
            return np.full(gx.shape, np.nan)
        ix = x0 - tx0 * TILE
        iy = y0 - ty0 * TILE
        H, W = mosaic.shape
        ix0 = np.clip(ix, 0, W - 1)
        ix1 = np.clip(ix + 1, 0, W - 1)
        iy0 = np.clip(iy, 0, H - 1)
        iy1 = np.clip(iy + 1, 0, H - 1)
        a = mosaic[iy0, ix0] * (1 - fx) + mosaic[iy0, ix1] * fx
        b = mosaic[iy1, ix0] * (1 - fx) + mosaic[iy1, ix1] * fx
        return a * (1 - fy) + b * fy

    def elevation(self, lat, lon):
        """Elevation in metres at a point, or None."""
        dz = self.maxzoom
        n = TILE * (1 << dz)
        s = math.sin(math.radians(max(-85.05, min(85.05, lat))))
        gx = (lon + 180.0) / 360.0 * n
        gy = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
        v = float(self.sample(dz, np.array([gx]), np.array([gy]))[0])
        return None if math.isnan(v) else v

    def grid(self, z, x, y, n, margin=1):
        """(n + 2*margin)^2 elevation grid covering display tile z/x/y, plus
        metres per grid cell. Uses the DEM's own zoom when z is deeper."""
        dz = min(z, self.maxzoom)
        if dz < self.minzoom:
            return None, None
        scale = 2.0 ** (dz - z)                  # display px -> DEM px
        step = TILE / (n - 1)
        idx = (np.arange(-margin, n + margin) * step)
        gx = (x * TILE + idx) * scale
        gy = (y * TILE + idx) * scale
        GX, GY = np.meshgrid(gx, gy)
        E = self.sample(dz, GX, GY)
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / (1 << z)))))
        m_per_disp_px = math.cos(math.radians(lat)) * 2 * math.pi * 6378137 / (TILE * (1 << z))
        return E, m_per_disp_px * step


def hillshade(E, cell_m, azimuth=315.0, altitude=45.0, exaggeration=1.0):
    """Shade in 0..1 for a grid (flat ground ~ sin(altitude))."""
    E = np.nan_to_num(E, nan=float(np.nanmean(E)) if np.isfinite(E).any() else 0.0)
    dy, dx = np.gradient(E * exaggeration, cell_m)
    slope = np.arctan(np.hypot(dx, dy))
    aspect = np.arctan2(-dx, dy)
    az = math.radians(360.0 - azimuth + 90.0)
    alt = math.radians(altitude)
    shade = (math.sin(alt) * np.cos(slope) +
             math.cos(alt) * np.sin(slope) * np.cos(az - aspect))
    return np.clip(shade, 0, 1)


# Marching squares: corner bits TL=8 TR=4 BR=2 BL=1; edges 0=top 1=right 2=bottom 3=left
_SEGS = {1: [(3, 2)], 2: [(2, 1)], 3: [(3, 1)], 4: [(0, 1)], 5: [(3, 0), (2, 1)],
         6: [(0, 2)], 7: [(3, 0)], 8: [(3, 0)], 9: [(0, 2)], 10: [(0, 1), (3, 2)],
         11: [(0, 1)], 12: [(3, 1)], 13: [(2, 1)], 14: [(3, 2)]}
_SEG_A = np.full((16, 2), -1, np.int8)
_SEG_B = np.full((16, 2), -1, np.int8)
for _c, _ss in _SEGS.items():
    for _i, (_a, _b) in enumerate(_ss):
        _SEG_A[_c, _i], _SEG_B[_c, _i] = _a, _b


def contour_segments(E, level):
    """Line segments (N, 4) [x0, y0, x1, y1] in grid units for one level."""
    if not np.isfinite(E).all():
        E = np.nan_to_num(E, nan=-1e9)
    tl, tr, br, bl = E[:-1, :-1], E[:-1, 1:], E[1:, 1:], E[1:, :-1]
    case = ((tl > level).astype(np.int8) * 8 + (tr > level) * 4 +
            (br > level) * 2 + (bl > level) * 1)
    mask = (case > 0) & (case < 15)
    if not mask.any():
        return np.zeros((0, 4))
    rows, cols = np.nonzero(mask)
    c = case[rows, cols]
    t, r_, b, l_ = tl[rows, cols], tr[rows, cols], br[rows, cols], bl[rows, cols]

    def frac(a, bb):
        d = bb - a
        with np.errstate(divide="ignore", invalid="ignore"):
            f = np.where(np.abs(d) > 1e-9, (level - a) / d, 0.5)
        return np.clip(f, 0, 1)
    # point on each edge (x, y) relative to the cell's top-left corner
    ex = np.stack([frac(t, r_), np.ones_like(t), frac(l_, b), np.zeros_like(t)], 1)
    ey = np.stack([np.zeros_like(t), frac(r_, b), np.ones_like(t), frac(t, l_)], 1)
    out = []
    for slot in (0, 1):
        ea = _SEG_A[c, slot]
        eb = _SEG_B[c, slot]
        ok = ea >= 0
        if not ok.any():
            continue
        k = np.nonzero(ok)[0]
        ia, ib = ea[k].astype(np.int64), eb[k].astype(np.int64)
        x0 = cols[k] + ex[k, ia]
        y0 = rows[k] + ey[k, ia]
        x1 = cols[k] + ex[k, ib]
        y1 = rows[k] + ey[k, ib]
        out.append(np.stack([x0, y0, x1, y1], 1))
    return np.concatenate(out) if out else np.zeros((0, 4))


def smooth(E):
    """3x3 box blur (keeps edges), to calm DEM noise before contouring."""
    P = np.pad(E, 1, mode="edge")
    return sum(P[dy:dy + E.shape[0], dx:dx + E.shape[1]] for dy in range(3) for dx in range(3)) / 9.0
