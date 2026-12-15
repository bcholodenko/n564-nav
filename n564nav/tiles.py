# SPDX-License-Identifier: GPL-2.0-only
"""Offline raster tiles from MBTiles files, with over-zoom and a surface cache."""
import glob
import io
import os
import sqlite3
from collections import OrderedDict

import pygame

TILE = 256


class MBTiles:
    def __init__(self, path):
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.db = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                                  check_same_thread=False)
        meta = dict(self.db.execute("SELECT name, value FROM metadata").fetchall())
        self.meta = meta
        r = self.db.execute(
            "SELECT MIN(zoom_level), MAX(zoom_level) FROM tiles").fetchone()
        self.minzoom = int(meta.get("minzoom", r[0] if r[0] is not None else 0))
        self.maxzoom = int(meta.get("maxzoom", r[1] if r[1] is not None else 0))
        b = meta.get("bounds")
        self.bounds = tuple(float(v) for v in b.split(",")) if b else None

    def get(self, z, x, y):
        row = self.db.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? "
            "AND tile_row=?", (z, x, (1 << z) - 1 - y)).fetchone()
        return row[0] if row else None

    def covers(self, lon, lat):
        if not self.bounds:
            return True
        w, s, e, n = self.bounds
        return w <= lon <= e and s <= lat <= n


def _decode(data):
    hint = "t.png" if data[:4] == b"\x89PNG" else "t.jpg"
    return pygame.image.load(io.BytesIO(data), hint)


class TileSource:
    """All *.mbtiles in the map directories; most detailed file wins."""

    MAX_OVERZOOM = 4

    def __init__(self, dirs, cache_tiles=160):
        self.files = []
        for d in dirs:
            for p in sorted(glob.glob(os.path.join(os.path.expanduser(d), "*.mbtiles"))):
                try:
                    self.files.append(MBTiles(p))
                except sqlite3.Error as e:
                    print("n564-nav: skipping %s: %s" % (p, e))
        self.files.sort(key=lambda f: -f.maxzoom)
        self.cache = OrderedDict()
        self.cache_tiles = cache_tiles
        self.raw_cache = OrderedDict()
        self.style = None  # callable(surface) -> surface, for themes

    @property
    def maxzoom(self):
        return max([f.maxzoom for f in self.files] or [16]) + 2

    def set_style(self, style):
        self.style = style
        self.cache.clear()

    def _raw(self, z, x, y):
        key = (z, x, y)
        if key in self.raw_cache:
            self.raw_cache.move_to_end(key)
            return self.raw_cache[key]
        surf = None
        for f in self.files:
            if f.minzoom <= z <= f.maxzoom:
                data = f.get(z, x, y)
                if data:
                    try:
                        surf = _decode(data).convert()
                    except pygame.error:
                        surf = None
                    if surf:
                        break
        self.raw_cache[key] = surf
        if len(self.raw_cache) > 96:
            self.raw_cache.popitem(last=False)
        return surf

    def tile(self, z, x, y, size):
        """Surface of size x size px for tile (z,x,y), or None."""
        n = 1 << z
        x %= n
        if y < 0 or y >= n:
            return None
        key = (z, x, y, size)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        surf = self._raw(z, x, y)
        if surf is not None:
            if size != TILE:
                surf = pygame.transform.smoothscale(surf, (size, size))
        else:
            # over-zoom: crop the nearest ancestor and scale it up
            for dz in range(1, self.MAX_OVERZOOM + 1):
                if z - dz < 0:
                    break
                anc = self._raw(z - dz, x >> dz, y >> dz)
                if anc is None:
                    continue
                part = TILE >> dz
                if part < 8:
                    break
                ox = (x & ((1 << dz) - 1)) * part
                oy = (y & ((1 << dz) - 1)) * part
                sub = anc.subsurface((ox, oy, part, part))
                surf = pygame.transform.smoothscale(sub, (size, size))
                break
        if surf is not None and self.style:
            surf = self.style(surf)
        self.cache[key] = surf
        if len(self.cache) > self.cache_tiles:
            self.cache.popitem(last=False)
        return surf

    def summary(self):
        if not self.files:
            return "NO MAPS IN ~/Maps"
        return " · ".join("%s z%d-%d" % (f.name.upper(), f.minzoom, f.maxzoom)
                          for f in self.files)
