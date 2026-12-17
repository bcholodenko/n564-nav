#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""n564-mapmaker: build offline maps for n564-nav on a computer with internet.

  vector   OpenStreetMap vector tiles: an extract of the Protomaps daily build
           (uses the `pmtiles` tool if installed, else the built-in extractor)
  terrain  elevation tiles (AWS Terrain Tiles, Terrarium PNG) for hillshade,
           contours and map elevation
  names    search index (places, peaks, POIs, trails, water) for FIND
  all      all three

  python3 n564-mapmaker.py --list
  python3 n564-mapmaker.py all socal
  python3 n564-mapmaker.py vector socal --maxzoom 14 --dry-run
  python3 n564-mapmaker.py terrain --bbox -118.0,34.0,-117.5,34.4 --zoom 13 -o baldy

Then copy the results to the tablet:  scp socal* debian@<tablet>:Maps/
Data: (c) OpenStreetMap contributors (ODbL), Protomaps; terrain: Mapzen /
AWS Terrain Tiles (USGS 3DEP, SRTM and others, see their attribution).
"""
import argparse
import json
import math
import os
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

BUILDS = "https://build-metadata.protomaps.dev/builds.json"
BUILD_URL = "https://build.protomaps.com/{key}"
TERRAIN_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
UA = "n564-mapmaker/0.2 (offline handheld GPS maps)"

# name: (west, south, east, north, description)
REGIONS = {
    "socal": (-121.0, 32.5, -114.1, 35.8, "Southern California"),
    "la-mountains": (-119.0, 33.95, -116.5, 34.55, "Santa Monicas to San Bernardinos"),
    "san-gabriels": (-118.45, 34.15, -117.55, 34.50, "Angeles NF, Mt. Baldy, Mt. Wilson"),
    "san-bernardinos": (-117.35, 34.05, -116.55, 34.40, "Big Bear, Arrowhead, San Gorgonio"),
    "san-jacinto": (-116.85, 33.55, -116.50, 33.90, "Idyllwild, San Jacinto Peak"),
    "joshua-tree": (-116.45, 33.70, -115.35, 34.15, "Joshua Tree NP"),
    "anza-borrego": (-116.65, 32.80, -116.00, 33.45, "Anza-Borrego Desert SP"),
    "eastern-sierra": (-119.40, 36.20, -117.90, 38.10, "Mammoth, Whitney, Bishop"),
}


def bbox_args(a):
    if a.bbox:
        w, s, e, n = (float(v) for v in a.bbox.split(","))
        return (w, s, e, n), a.out or "area"
    if not a.region or a.region not in REGIONS:
        sys.exit("give a region (see --list) or --bbox west,south,east,north")
    return REGIONS[a.region][:4], a.out or a.region


def tile_range(w, s, e, n, z):
    def tx(lon):
        return int((lon + 180) / 360 * (1 << z))

    def ty(lat):
        r = math.radians(lat)
        return int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * (1 << z))
    return tx(w), ty(n), tx(e), ty(s)


def fetch(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=ssl.create_default_context()) as r:
            return r.read()
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), ssl.SSLError):
            # python.org builds on macOS may lack CA certificates: use curl
            r = subprocess.run(["curl", "-sfL", "-A", UA, url], capture_output=True, timeout=timeout)
            if r.returncode == 0:
                return r.stdout
            if r.returncode == 22:
                raise urllib.error.HTTPError(url, 404, "not found", None, None)
        raise


# ---- vector ---------------------------------------------------------------

def latest_build():
    builds = json.loads(fetch(BUILDS))
    keys = sorted(b["key"] for b in builds if str(b.get("key", "")).endswith(".pmtiles"))
    if not keys:
        sys.exit("could not find a Protomaps build in %s (use --build)" % BUILDS)
    return keys[-1]


def cmd_vector(a):
    (w, s, e, n), base = bbox_args(a)
    tool = shutil.which("pmtiles")
    key = a.build or latest_build()
    src = key if key.startswith("http") else BUILD_URL.format(key=key)
    out = base + ".pmtiles"
    print("Protomaps build %s -> %s (z0-%d)" % (key, out, a.maxzoom))
    if not tool:
        # no `pmtiles` tool: the same extract in Python (also what the tablet uses)
        from n564nav import mapget

        def prog(stage, done, total):
            if stage == "tiles":
                print("\r  %.0f / %.0f MB" % (done / 1e6, total / 1e6), end="", flush=True)
        r = mapget.extract(src, out, (w, s, e, n), a.maxzoom, progress=prog, dry_run=a.dry_run,
                           info={"build": key, "name": base})
        print("\n  %d tiles, %.0f MB" % (r["tiles"], r["bytes"] / 1e6))
        return out
    cmd = [tool, "extract", src, out, "--bbox=%.5f,%.5f,%.5f,%.5f" % (w, s, e, n),
           "--maxzoom=%d" % a.maxzoom, "--download-threads=4"]
    if a.dry_run:
        cmd.append("--dry-run")
    subprocess.run(cmd, check=True)
    return out


# ---- terrain --------------------------------------------------------------

def cmd_terrain(a):
    (w, s, e, n), base = bbox_args(a)
    out = base + "-terrain.mbtiles"
    todo = []
    for z in range(a.minzoom, a.zoom + 1):
        x0, y0, x1, y1 = tile_range(w, s, e, n, z)
        todo += [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    print("%d terrain tiles z%d-%d (~%d MB)" % (len(todo), a.minzoom, a.zoom, len(todo) * 90 // 1024))
    if a.dry_run:
        return out
    db = sqlite3.connect(out, check_same_thread=False)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS tiles (zoom_level INTEGER, tile_column INTEGER,
            tile_row INTEGER, tile_data BLOB);
        CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);""")
    have = set(db.execute("SELECT zoom_level, tile_column, tile_row FROM tiles").fetchall())
    todo = [t for t in todo if (t[0], t[1], (1 << t[0]) - 1 - t[2]) not in have]
    lock = threading.Lock()
    done = [0]
    t0 = time.monotonic()

    def get(t):
        z, x, y = t
        data = None
        for attempt in range(5):
            try:
                data = fetch(TERRAIN_URL.format(z=z, x=x, y=y))
                break
            except urllib.error.HTTPError as err:
                if err.code in (403, 404):      # no tile there (open ocean)
                    break
                time.sleep(2 ** attempt)
            except (urllib.error.URLError, OSError):
                time.sleep(2 ** attempt)
        with lock:
            if data:
                db.execute("INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)",
                           (z, x, (1 << z) - 1 - y, sqlite3.Binary(data)))
            done[0] += 1
            if done[0] % 100 == 0 or done[0] == len(todo):
                db.commit()
                rate = done[0] / max(0.1, time.monotonic() - t0)
                print("\r  %d/%d  %.0f tiles/s  %d min left   " % (
                    done[0], len(todo), rate, (len(todo) - done[0]) / max(rate, 0.1) / 60 + 1),
                    end="", flush=True)
    try:
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(get, todo))
    except KeyboardInterrupt:
        print("\nStopped; run again to resume.")
    with lock:
        db.commit()
    print()
    meta = {"name": base + " terrain", "format": "png", "encoding": "terrarium", "type": "terrain",
            "minzoom": str(a.minzoom), "maxzoom": str(a.zoom),
            "bounds": "%.5f,%.5f,%.5f,%.5f" % (w, s, e, n),
            "attribution": "Mapzen / AWS Terrain Tiles (USGS 3DEP, SRTM, GMTED, ETOPO1)"}
    db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", meta.items())
    db.commit()
    print("%s: %.0f MB" % (out, os.path.getsize(out) / 1e6))
    return out


# ---- names ----------------------------------------------------------------

def cmd_names(a, pm_path=None):
    from n564nav import names
    path = pm_path or a.input
    if not path:
        _, base = bbox_args(a)
        path = base + ".pmtiles"
    t0 = time.monotonic()
    print("indexing names in %s" % path)

    def progress(i, n, k):
        print("\r  %d/%d tiles, %d names" % (i, n, k), end="", flush=True)
    out = names.build(path, progress=progress)
    print("\n  %s in %.0f s" % (out, time.monotonic() - t0))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", nargs="?", choices=["vector", "terrain", "names", "all"])
    ap.add_argument("region", nargs="?", help="preset region (see --list)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--bbox", help="west,south,east,north instead of a region")
    ap.add_argument("-o", "--out", help="output base name (default: region name)")
    ap.add_argument("--maxzoom", type=int, default=15, help="vector max zoom (15 = full detail)")
    ap.add_argument("--zoom", type=int, default=12, help="terrain max zoom (12 = ~30 m)")
    ap.add_argument("--minzoom", type=int, default=6, help="terrain min zoom")
    ap.add_argument("--build", help="Protomaps build key or URL (default: latest)")
    ap.add_argument("--input", help="names: the .pmtiles file to index")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.list or not a.command:
        print(__doc__.split("\n\n")[1])
        print("\nRegions:")
        for k, v in REGIONS.items():
            print("  %-16s %s" % (k, v[4]))
        return
    pm = None
    if a.command in ("vector", "all"):
        pm = cmd_vector(a)
    if a.command in ("terrain", "all"):
        cmd_terrain(a)
    if a.command == "names" or (a.command == "all" and not a.dry_run):
        cmd_names(a, pm)
    if not a.dry_run:
        base = a.out or a.region or os.path.splitext(os.path.basename(a.input or "area"))[0]
        print("\nCopy to the tablet:  scp %s* debian@<tablet-ip>:Maps/" % base)


if __name__ == "__main__":
    main()
