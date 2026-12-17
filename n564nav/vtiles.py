# SPDX-License-Identifier: GPL-3.0-or-later
"""Vector map source for the UI: renders tiles in worker processes, caches
them as pygame surfaces, and shows a scaled parent tile while one renders."""
import glob
import hashlib
import json
import multiprocessing as mp
import os
import shutil
import zlib
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor

import pygame

from .dem import Terrain
from .pmtiles import PMTiles, TYPE_MVT

TILE = 256
CACHE_ROOT = os.path.expanduser("~/.cache/n564-nav/tiles")
CACHE_MB = 1500


def cache_dir(params, vector, terrain):
    """Disk-cache folder for one look (theme, layers, units) of one map set."""
    ter = [t for t in (terrain or "").split(os.pathsep) if t]
    ident = {"p": params, "maps": [(p, os.path.getmtime(p)) for p in vector]
             + [(t, os.path.getmtime(t)) for t in ter], "v": 3}
    h = hashlib.sha1(json.dumps(ident, sort_keys=True).encode()).hexdigest()[:16]
    return os.path.join(CACHE_ROOT, h)


def _worker_init():
    try:
        os.nice(5)            # keep the UI responsive
    except OSError:
        pass


def find_maps(dirs):
    vec, ter = [], []
    for d in dirs:
        d = os.path.expanduser(d)
        for p in sorted(glob.glob(os.path.join(d, "*.pmtiles"))):
            try:
                a = PMTiles(p)
                if a.tile_type == TYPE_MVT:
                    vec.append((p, a))
                else:
                    a.close()
            except (OSError, ValueError):
                pass
        for p in sorted(glob.glob(os.path.join(d, "*.mbtiles"))):
            if Terrain.is_terrain(p):
                ter.append(p)
    return vec, ter


class VectorSource:
    MAXZOOM = 18

    def __init__(self, dirs, workers=None, cache_tiles=120):
        found, ter = find_maps(dirs)
        self.vector = [p for p, _ in found]
        self.archives = [a for _, a in found]
        self.terrain_path = os.pathsep.join(ter) if ter else None     # all terrain files
        self.terrain = Terrain(self.terrain_path) if self.terrain_path else None
        self.cache = OrderedDict()
        self.cache_tiles = cache_tiles
        self.pending = {}
        self.params = {}
        n = workers or max(1, min(3, (os.cpu_count() or 2) - 1))
        self.pool = ProcessPoolExecutor(n, mp_context=mp.get_context("spawn"),
                                        initializer=_worker_init) if (self.vector or self.terrain) else None
        self.workers = n
        self.throttle = False       # low power: one tile at a time
        self.version = 0
        self.cache_dir = None
        self._prune_cache()

    # -- settings that change how tiles look
    def configure(self, theme, layers, metric):
        params = {"theme": theme, "layers": dict(layers), "metric": metric}
        if params != self.params:
            self.params = params
            self.version += 1
            self.cache.clear()
            self.pending.clear()
            self.cache_dir = cache_dir(params, self.vector, self.terrain_path)

    @property
    def maxzoom(self):
        return self.MAXZOOM

    def covers(self, z, x, y):
        return bool(self.vector or self.terrain)

    def summary(self):
        parts = [os.path.basename(p).upper() for p in self.vector]
        if self.terrain_path:
            parts += ["TERRAIN " + os.path.basename(t).upper() for t in self.terrain_path.split(os.pathsep)]
        return " · ".join(parts) if parts else "NO MAPS IN ~/Maps"

    def _submit(self, z, x, y, size):
        key = (self.version, z, x, y, size)
        if key in self.pending or self.pool is None:
            return
        if len(self.pending) >= (1 if self.throttle else self.workers * 3):
            return
        job = dict(key=key, z=z, x=x, y=y, size=size, vector=self.vector,
                   terrain=self.terrain_path, cache=os.path.join(self.cache_dir, str(size))
                   if self.cache_dir else None, **self.params)
        from . import render
        self.pending[key] = self.pool.submit(render.render, job)

    def poll(self):
        """Collect finished tiles. Returns True if anything new arrived."""
        got = False
        for key, fut in list(self.pending.items()):
            if not fut.done():
                continue
            del self.pending[key]
            if key[0] != self.version:
                continue
            try:
                _, data, size = fut.result()
            except Exception as e:      # keep going if one tile fails
                print("n564-nav: tile", key[1:4], "failed:", e)
                continue
            surf = pygame.image.frombuffer(zlib.decompress(data), (size, size), "BGRA").convert()
            self._store(key[1:], surf)
            got = True
        return got

    def _store(self, key, surf):
        self.cache[key] = surf
        self.cache.move_to_end(key)
        while len(self.cache) > self.cache_tiles:
            self.cache.popitem(last=False)

    def drop_queue(self, keep):
        """Forget queued jobs for tiles no longer on screen."""
        for key, fut in list(self.pending.items()):
            if key[1:] not in keep and fut.cancel():
                del self.pending[key]

    def tile(self, z, x, y, size):
        n = 1 << z
        x %= n
        if y < 0 or y >= n:
            return None, True
        key = (z, x, y, size)
        s = self.cache.get(key)
        if s is not None:
            self.cache.move_to_end(key)
            return s, True
        self._submit(z, x, y, size)
        # placeholder: crop and enlarge a cached ancestor
        for dz in range(1, 5):
            if z - dz < 0:
                break
            anc = self.cache.get((z - dz, x >> dz, y >> dz, size))
            if anc is None:
                continue
            part = size >> dz
            if part < 4:
                break
            ox = (x & ((1 << dz) - 1)) * part
            oy = (y & ((1 << dz) - 1)) * part
            return pygame.transform.scale(anc.subsurface((ox, oy, part, part)), (size, size)), False
        return None, False

    @staticmethod
    def _prune_cache():
        """Keep the disk cache under CACHE_MB by removing the oldest sets."""
        try:
            sets = [os.path.join(CACHE_ROOT, d) for d in os.listdir(CACHE_ROOT)]
        except OSError:
            return
        def size(p):
            return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs)
        info = sorted(((os.path.getmtime(p), size(p), p) for p in sets), reverse=True)
        total = 0
        for i, (mtime, sz, p) in enumerate(info):
            total += sz
            if i and total > CACHE_MB * 1e6:      # never the newest set
                shutil.rmtree(p, ignore_errors=True)

    def elevation(self, lat, lon):
        if self.terrain is None:
            return None
        try:
            return self.terrain.elevation(lat, lon)
        except Exception:
            return None

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)
