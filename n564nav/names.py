# SPDX-License-Identifier: GPL-3.0-or-later
"""The FIND search index (*.names.sqlite) built from a vector map: places,
peaks and other POIs, named trails, water. Used by n564-mapmaker on a
computer and by MENU › MAPS on the tablet."""
import math
import os
import sqlite3

NAME_KINDS = {
    "places": None,                                  # every named place
    "pois": {"peak", "volcano", "saddle", "spring", "waterfall", "camp_site", "shelter",
             "alpine_hut", "trailhead", "viewpoint", "picnic_site", "drinking_water",
             "ranger_station", "information", "parking", "national_park", "park",
             "nature_reserve", "protected_area", "toilets", "fuel", "hospital",
             "attraction", "museum", "campground"},
    "water": None,
    "roads": None,                                   # only named trails, see below
    "landuse": {"national_park", "protected_area", "nature_reserve", "park", "forest"},
}
_ARC = {}


def tile_range(w, s, e, n, z):
    def tx(lon):
        return int((lon + 180) / 360 * (1 << z))

    def ty(lat):
        r = math.radians(lat)
        return int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * (1 << z))
    return tx(w), ty(n), tx(e), ty(s)


def names_for_tile(args):
    from . import mvt
    from .pmtiles import PMTiles
    path, z, x, y = args
    arc = _ARC.get(path) or _ARC.setdefault(path, PMTiles(path))
    data = arc.get(z, x, y)
    if not data:
        return []
    out = []
    n = 1 << z
    for lname, (extent, feats) in mvt.decode(data, want=set(NAME_KINDS)).items():
        allowed = NAME_KINDS[lname]
        for gt, p, parts in feats:
            name = p.get("name")
            if not name or not parts or not parts[0]:
                continue
            kind = p.get("kind", lname)
            if lname == "roads":
                if kind != "path" or p.get("kind_detail") in ("pedestrian", "sidewalk", "crossing"):
                    continue
                kind = "trail"
            elif allowed is not None and kind not in allowed:
                continue
            px, py = parts[0][len(parts[0]) // 2]
            gx, gy = (x + px / extent) / n, (y + py / extent) / n
            lon = gx * 360 - 180
            lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * gy))))
            out.append((name, kind, lat, lon))
    return out


def build(path, out=None, workers=None, progress=None, cancel=None):
    """Index the names in the vector map `path`; returns the .names.sqlite path.
    progress(done, total, names) is called now and then; cancel() -> True stops."""
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing as mp
    from .pmtiles import PMTiles
    arc = PMTiles(path)
    z = min(14, arc.maxzoom)
    w, s, e, n = arc.bounds
    arc.close()
    x0, y0, x1, y1 = tile_range(w, s, e, n, z)
    jobs = [(os.path.abspath(path), z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    out = out or os.path.splitext(path)[0] + ".names.sqlite"
    seen = {}
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn")) as ex:
        for i, rows in enumerate(ex.map(names_for_tile, jobs, chunksize=64)):
            for name, kind, lat, lon in rows:
                seen.setdefault((name, kind, round(lat, 2), round(lon, 2)), (name, kind, lat, lon))
            if progress and i % 200 == 0:
                progress(i, len(jobs), len(seen))
            if cancel and cancel():
                ex.shutdown(wait=False, cancel_futures=True)
                raise KeyboardInterrupt
    tmp = out + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.execute("CREATE TABLE names (name TEXT, kind TEXT, lat REAL, lon REAL)")
    db.executemany("INSERT INTO names VALUES (?,?,?,?)", seen.values())
    db.execute("CREATE INDEX names_name ON names (name COLLATE NOCASE)")
    db.commit()
    db.close()
    os.replace(tmp, out)
    if progress:
        progress(len(jobs), len(jobs), len(seen))
    return out
