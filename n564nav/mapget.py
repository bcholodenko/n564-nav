# SPDX-License-Identifier: GPL-3.0-or-later
"""Download and update maps on the tablet (MENU › MAPS), over Wi-Fi.

Vector: an extract of the Protomaps daily OpenStreetMap build, done here in
pure Python with HTTP range requests (the same job as `pmtiles extract`):
read the remote archive's directories, pick the tiles inside the area,
fetch their bytes in large merged ranges and write a new PMTiles v3 file.
Terrain: AWS Terrain Tiles (Terrarium PNG) into MBTiles. Names: the FIND
index, built from the new vector file.

Each area is three files in ~/Maps: NAME.pmtiles, NAME-terrain.mbtiles and
NAME.names.sqlite. The vector file remembers the area and the build it came
from (metadata "n564"), so UPDATE fetches the same area from the newest build.
"""
import bisect
import gzip
import io
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pygame

from . import geo
from .pmtiles import COMP_GZIP, decode_directory, zxy_to_tileid, _decompress
from .ui import panel

BUILDS = "https://build-metadata.protomaps.dev/builds.json"
BUILD_URL = "https://build.protomaps.com/{key}"
TERRAIN_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
UA = "n564-nav/0.4 (offline handheld GPS maps)"
MAPS_DIR = os.path.expanduser("~/Maps")
HEADER_LEN = 127
ROOT_MAX = 16384 - HEADER_LEN
DATA_OFF = 16384                # tile data right after the reserved root area
MERGE_GAP = 256 * 1024          # fetch neighbouring tiles in one request if the gap is this small
MAX_RANGE = 8 * 1024 * 1024
RADII = [(10, "10 KM"), (25, "25 KM"), (50, "50 KM"), (100, "100 KM")]


class Cancelled(Exception):
    pass


# ---- HTTP ------------------------------------------------------------------

def http_get(url, rng=None, timeout=60, tries=5, cancel=None):
    headers = {"User-Agent": UA}
    if rng:
        headers["Range"] = "bytes=%d-%d" % (rng[0], rng[0] + rng[1] - 1)
    err = None
    for attempt in range(tries):
        if cancel and cancel():
            raise Cancelled()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                if rng and r.status == 200 and len(data) != rng[1]:
                    # server ignored Range and sent everything: cut our part out
                    data = data[rng[0]:rng[0] + rng[1]]
                return data
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 416):
                raise
            err = e
        except (urllib.error.URLError, OSError) as e:
            err = e
        time.sleep(min(20, 2 ** attempt))
    raise err


def latest_build():
    builds = json.loads(http_get(BUILDS, timeout=30))
    keys = sorted(b["key"] for b in builds if str(b.get("key", "")).endswith(".pmtiles"))
    if not keys:
        raise ValueError("no Protomaps build listed")
    return keys[-1]


# ---- PMTiles writing ---------------------------------------------------------

def _uvarint(n, out):
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return


def encode_directory(entries):
    """entries: [(tile_id, offset, length, run_length)] sorted by tile id."""
    out = bytearray()
    _uvarint(len(entries), out)
    last = 0
    for tid, _, _, _ in entries:
        _uvarint(tid - last, out)
        last = tid
    for e in entries:
        _uvarint(e[3], out)
    for e in entries:
        _uvarint(e[2], out)
    for i, e in enumerate(entries):
        if i > 0 and e[1] == entries[i - 1][1] + entries[i - 1][2]:
            _uvarint(0, out)
        else:
            _uvarint(e[1] + 1, out)
    return gzip.compress(bytes(out), compresslevel=6, mtime=0)


def build_directories(entries):
    """(root bytes, leaves bytes): everything in the root if it fits, else
    leaf directories of growing size until the root does."""
    root = encode_directory(entries)
    if len(root) <= ROOT_MAX:
        return root, b""
    leaf_size = 4096
    while True:
        roots, leaves = [], io.BytesIO()
        for i in range(0, len(entries), leaf_size):
            chunk = entries[i:i + leaf_size]
            data = encode_directory(chunk)
            roots.append((chunk[0][0], leaves.tell(), len(data), 0))
            leaves.write(data)
        root = encode_directory(roots)
        if len(root) <= ROOT_MAX:
            return root, leaves.getvalue()
        leaf_size *= 2


def header_bytes(h):
    b = bytearray(HEADER_LEN)
    b[0:7] = b"PMTiles"
    b[7] = 3
    struct.pack_into("<11Q", b, 8, h["root_off"], h["root_len"], h["meta_off"], h["meta_len"],
                     h["leaf_off"], h["leaf_len"], h["data_off"], h["data_len"],
                     h["addressed"], h["entries"], h["contents"])
    b[96] = 0                      # not clustered (data in fetch order)
    b[97] = COMP_GZIP
    b[98] = h["tile_comp"]
    b[99] = h["tile_type"]
    b[100], b[101] = h["minzoom"], h["maxzoom"]
    w, s, e, n = h["bounds"]
    struct.pack_into("<4i", b, 102, *(int(round(v * 1e7)) for v in (w, s, e, n)))
    b[118] = h["center_zoom"]
    struct.pack_into("<2i", b, 119, int(round((w + e) / 2 * 1e7)), int(round((s + n) / 2 * 1e7)))
    return bytes(b)


# ---- remote archive ------------------------------------------------------------

class Remote:
    def __init__(self, url, cancel=None):
        self.url, self.cancel = url, cancel
        head = http_get(url, (0, 16384), cancel=cancel)
        if head[:7] != b"PMTiles" or head[7] != 3:
            raise ValueError("not a PMTiles v3 archive")
        (self.root_off, self.root_len, self.meta_off, self.meta_len, self.leaf_off, self.leaf_len,
         self.data_off, self.data_len) = struct.unpack_from("<8Q", head, 8)
        self.int_comp, self.tile_comp, self.tile_type = head[97], head[98], head[99]
        self.minzoom, self.maxzoom = head[100], head[101]
        root = head[self.root_off:self.root_off + self.root_len] if self.root_off + self.root_len <= len(head) \
            else http_get(url, (self.root_off, self.root_len), cancel=cancel)
        self.root = decode_directory(_decompress(root, self.int_comp))
        self.leaves = {}
        self.dir_bytes = 0
        try:
            self.metadata = json.loads(_decompress(http_get(url, (self.meta_off, self.meta_len), cancel=cancel),
                                                   self.int_comp) or b"{}")
        except (ValueError, urllib.error.URLError, OSError):
            self.metadata = {}

    def leaf(self, off, length):
        key = (off, length)
        if key not in self.leaves:
            data = http_get(self.url, (self.leaf_off + off, length), cancel=self.cancel)
            self.dir_bytes += len(data)
            self.leaves[key] = decode_directory(_decompress(data, self.int_comp))
        return self.leaves[key]

    def locate(self, wanted, progress=None):
        """wanted: sorted tile ids -> {tile_id: (offset, length)} for those present."""
        found = {}

        def walk(d, ids):
            tids, runs, lens, offs = d
            # group the wanted ids by directory entry
            i = 0
            n = len(ids)
            while i < n:
                k = bisect.bisect_right(tids, ids[i]) - 1
                if k < 0:
                    i += 1
                    continue
                end = tids[k + 1] if k + 1 < len(tids) else float("inf")
                j = bisect.bisect_left(ids, end, i)
                if runs[k] == 0:                  # leaf directory
                    walk(self.leaf(offs[k], lens[k]), ids[i:j])
                    if progress:
                        progress(self.dir_bytes)
                else:
                    for t in ids[i:j]:
                        if t - tids[k] < runs[k]:
                            found[t] = (offs[k], lens[k])
                i = j
        walk(self.root, wanted)
        return found


def area_tiles(bounds, minzoom, maxzoom):
    w, s, e, n = bounds
    ids = []
    for z in range(minzoom, maxzoom + 1):
        x0, y0, x1, y1 = tile_range(w, s, e, n, z)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                ids.append(zxy_to_tileid(z, x, y))
    ids.sort()
    return ids


def tile_range(w, s, e, n, z):
    lim = (1 << z) - 1

    def tx(lon):
        return max(0, min(lim, int((lon + 180) / 360 * (1 << z))))

    def ty(lat):
        lat = max(-85.05, min(85.05, lat))
        r = math.radians(lat)
        return max(0, min(lim, int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * (1 << z))))
    return tx(w), ty(n), tx(e), ty(s)


def plan_ranges(found):
    """Unique source blobs -> merged fetch ranges [(start, length, [blob offsets])]."""
    blobs = sorted(set(found.values()))
    ranges = []
    for off, ln in blobs:
        if ranges and off - (ranges[-1][0] + ranges[-1][1]) <= MERGE_GAP and \
                off + ln - ranges[-1][0] <= MAX_RANGE:
            start = ranges[-1][0]
            ranges[-1][1] = max(ranges[-1][1], off + ln - start)
            ranges[-1][2].append((off, ln))
        else:
            ranges.append([off, ln, [(off, ln)]])
    return ranges


def extract(url, out, bounds, maxzoom=15, cancel=None, progress=None, info=None, dry_run=False):
    """Write the part of the remote archive `url` inside bounds to `out`.
    progress(stage, done, total) with stage "dirs" or "tiles" (bytes).
    Returns {"tiles": n, "bytes": size}."""
    rem = Remote(url, cancel)
    maxzoom = min(maxzoom, rem.maxzoom)
    wanted = area_tiles(bounds, rem.minzoom, maxzoom)
    found = rem.locate(wanted, (lambda b: progress("dirs", b, 0)) if progress else None)
    ranges = plan_ranges(found)
    total = sum(ln for _, ln in set(found.values()))
    fetch_total = sum(r[1] for r in ranges)
    if dry_run:
        return {"tiles": len(found), "bytes": total, "fetch": fetch_total}
    part = out + ".part"
    newoff = {}
    done = [0]
    lock = threading.Lock()
    with open(part, "wb") as f:
        f.write(b"\0" * DATA_OFF)                 # header + root, written at the end
        pos = [DATA_OFF]

        def get(r):
            if cancel and cancel():
                raise Cancelled()
            return r, http_get(url, (rem.data_off + r[0], r[1]), cancel=cancel)
        with ThreadPoolExecutor(4) as ex:
            # results come back in order, so the file is written in source order
            for r, data in ex.map(get, ranges):
                with lock:
                    for off, ln in r[2]:
                        if (off, ln) in newoff:
                            continue
                        blob = data[off - r[0]:off - r[0] + ln]
                        newoff[(off, ln)] = pos[0] - DATA_OFF
                        f.write(blob)
                        pos[0] += ln
                    done[0] += r[1]
                if progress:
                    progress("tiles", done[0], fetch_total)
        data_len = pos[0] - DATA_OFF
        # directory, with runs of identical consecutive tiles folded
        entries = []
        for t in sorted(found):
            o = newoff[found[t]]
            ln = found[t][1]
            if entries and entries[-1][1] == o and entries[-1][0] + entries[-1][3] == t:
                e = entries[-1]
                entries[-1] = (e[0], e[1], e[2], e[3] + 1)
            else:
                entries.append((t, o, ln, 1))
        root, leaves = build_directories(entries)
        meta = dict(rem.metadata)
        meta["n564"] = dict(info or {}, bounds=list(bounds), maxzoom=maxzoom,
                            source=url, fetched=time.strftime("%Y-%m-%d"))
        meta_b = gzip.compress(json.dumps(meta).encode(), mtime=0)
        meta_off = pos[0]
        f.write(meta_b)
        leaf_off = meta_off + len(meta_b)
        f.write(leaves)
        h = {"root_off": HEADER_LEN, "root_len": len(root), "meta_off": meta_off, "meta_len": len(meta_b),
             "leaf_off": leaf_off, "leaf_len": len(leaves), "data_off": DATA_OFF, "data_len": data_len,
             "addressed": len(found), "entries": len(entries), "contents": len(newoff),
             "tile_comp": rem.tile_comp, "tile_type": rem.tile_type, "minzoom": rem.minzoom,
             "maxzoom": maxzoom, "bounds": bounds, "center_zoom": min(12, maxzoom)}
        f.seek(0)
        f.write(header_bytes(h))
        f.write(root)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, out)
    return {"tiles": len(found), "bytes": os.path.getsize(out)}


def terrain(out, bounds, minzoom=6, maxzoom=12, cancel=None, progress=None):
    todo = []
    w, s, e, n = bounds
    for z in range(minzoom, maxzoom + 1):
        x0, y0, x1, y1 = tile_range(w, s, e, n, z)
        todo += [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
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

    def get(t):
        if cancel and cancel():
            raise Cancelled()
        z, x, y = t
        try:
            data = http_get(TERRAIN_URL.format(z=z, x=x, y=y), timeout=30, cancel=cancel)
        except urllib.error.HTTPError:
            data = None                        # no tile there (open ocean)
        with lock:
            if data:
                db.execute("INSERT OR REPLACE INTO tiles VALUES (?,?,?,?)",
                           (z, x, (1 << z) - 1 - y, sqlite3.Binary(data)))
            done[0] += 1
            if done[0] % 50 == 0:
                db.commit()
            if progress:
                progress("terrain", done[0], len(todo))
    try:
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(get, todo))
    finally:
        with lock:
            db.commit()
    meta = {"name": os.path.basename(out), "format": "png", "encoding": "terrarium", "type": "terrain",
            "minzoom": str(minzoom), "maxzoom": str(maxzoom), "bounds": "%.5f,%.5f,%.5f,%.5f" % bounds,
            "attribution": "Mapzen / AWS Terrain Tiles (USGS 3DEP, SRTM, GMTED, ETOPO1)"}
    db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", meta.items())
    db.commit()
    db.close()
    return len(todo)


def bounds_around(lat, lon, km):
    dlat = km / 111.32
    dlon = km / (111.32 * max(0.05, math.cos(math.radians(lat))))
    return (round(lon - dlon, 5), round(lat - dlat, 5), round(lon + dlon, 5), round(lat + dlat, 5))


def installed():
    """Map sets in ~/Maps: [{name, files, bytes, info}]"""
    from .pmtiles import PMTiles
    out = {}
    for p in sorted(os.listdir(MAPS_DIR)) if os.path.isdir(MAPS_DIR) else []:
        full = os.path.join(MAPS_DIR, p)
        if p.endswith(".part"):
            continue
        m = re.match(r"(.+?)(-terrain\.mbtiles|\.names\.sqlite|\.pmtiles)$", p)
        if not m:
            continue
        name = m.group(1)
        d = out.setdefault(name, {"name": name, "files": {}, "bytes": 0, "info": None, "bounds": None})
        kind = {"-terrain.mbtiles": "terrain", ".names.sqlite": "names", ".pmtiles": "vector"}[m.group(2)]
        d["files"][kind] = full
        try:
            d["bytes"] += os.path.getsize(full)
        except OSError:
            pass
        if kind == "vector":
            try:
                a = PMTiles(full)
                d["bounds"] = a.bounds
                d["info"] = a.metadata.get("n564")
                d["maxzoom"] = a.maxzoom
                a.close()
            except (OSError, ValueError):
                pass
    return list(out.values())


def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9 _-]+", "", s or "").strip().replace(" ", "-").lower()
    return s[:40] or "area"


# ---- the MAPS screen -------------------------------------------------------------

class MapsMixin:
    def open_maps(self):
        self.mp_center = getattr(self, "mp_center", "here")
        self.mp_radius = getattr(self, "mp_radius", 25)
        self.mp_list = installed()
        self.mp_est = None
        self.open_screen("maps")

    def maps_update(self):
        j = getattr(self, "mp_job", None)
        if j is None:
            return
        if j.get("done"):
            self.mp_job = None
            self.mp_list = installed()
            if j.get("error"):
                self.say(j["error"])
            elif not j.get("cancelled"):
                self.say(j.get("result", "MAP READY"))
                self.reload_maps()
        self.dirty = True

    def reload_maps(self):
        """Pick up new or replaced map files without restarting."""
        from .vtiles import VectorSource
        old = self.tiles
        self.tiles = VectorSource(self.args.maps)
        self.tiles.throttle = self.cfg.get("power") == "low"
        self.apply_theme()
        old.close()
        self._find_key = None

    def mp_point(self):
        f = self.fix
        if self.mp_center == "here" and f.valid:
            return f.lat, f.lon
        return self.center[0], self.center[1]

    def mp_set(self, k, v):
        setattr(self, k, v)
        self.mp_est = None
        self.dirty = True

    def mp_cancel_flag(self):
        j = getattr(self, "mp_job", None)
        return bool(j and j.get("cancel"))

    def mp_start(self, kind, name=None, bounds=None, maxzoom=15, parts=("vector", "terrain", "names")):
        if getattr(self, "mp_job", None):
            return
        if bounds is None:
            lat, lon = self.mp_point()
            bounds = bounds_around(lat, lon, self.mp_radius)
            place = self.wx_place_name(lat, lon) if hasattr(self, "wx_place_name") else None
            base = safe_name(place) if place else "area-%.2f%s%.2f%s" % (
                abs(lat), "n" if lat >= 0 else "s", abs(lon), "e" if lon >= 0 else "w")
            name = base
            i = 2
            while any(m["name"] == name for m in (self.mp_list or [])):
                name = "%s-%d" % (base, i)
                i += 1
        job = {"kind": kind, "name": name, "stage": "starting", "done_b": 0, "total": 0,
               "cancel": False, "done": False, "error": None}
        self.mp_job = job
        os.makedirs(MAPS_DIR, exist_ok=True)

        def prog(stage, done, total):
            job["stage"], job["done_b"], job["total"] = stage, done, total
            self.dirty = True

        def work():
            try:
                job["stage"] = "build"
                key = latest_build()
                url = key if key.startswith("http") else BUILD_URL.format(key=key)
                if kind == "estimate":
                    r = extract(url, None, bounds, maxzoom, cancel=self.mp_cancel_flag, progress=prog,
                                dry_run=True)
                    self.mp_est = (bounds, r, key)
                    job["result"] = "ABOUT %d MB" % (r["bytes"] / 1e6 + 10)
                    return
                vec = os.path.join(MAPS_DIR, name + ".pmtiles")
                if "vector" in parts:
                    extract(url, vec, bounds, maxzoom, cancel=self.mp_cancel_flag, progress=prog,
                            info={"build": key, "name": name})
                ter = os.path.join(MAPS_DIR, name + "-terrain.mbtiles")
                if "terrain" in parts:
                    terrain(ter, bounds, cancel=self.mp_cancel_flag, progress=prog)
                if "names" in parts and os.path.exists(vec):
                    from . import names
                    names.build(vec, workers=2, cancel=self.mp_cancel_flag,
                                progress=lambda i, n, k: prog("names", i, n))
                job["result"] = ("UPDATED %s" if kind == "update" else "DOWNLOADED %s") % name.upper()
            except Cancelled:
                job["cancelled"] = True
            except KeyboardInterrupt:
                job["cancelled"] = True
            except urllib.error.HTTPError as e:
                job["error"] = "DOWNLOAD FAILED (HTTP %d)" % e.code
            except (urllib.error.URLError, OSError) as e:
                msg = str(getattr(e, "reason", e))
                job["error"] = "NO INTERNET" if ("resolution" in msg or "Name or service" in msg or
                                                 "unreachable" in msg or "timed out" in msg) else \
                    ("DISK FULL" if getattr(e, "errno", None) == 28 else "FAILED: " + msg[:40].upper())
            except ValueError as e:
                job["error"] = "FAILED: " + str(e)[:40].upper()
            except Exception as e:                  # never leave the screen stuck
                job["error"] = "FAILED: %s" % (str(e) or type(e).__name__)[:40].upper()
            finally:
                for p in (os.path.join(MAPS_DIR, (name or "") + ".pmtiles.part"),):
                    if job.get("cancelled") or job.get("error"):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                job["done"] = True
                self.dirty = True
        threading.Thread(target=work, daemon=True).start()
        self.dirty = True

    def mp_update(self, m):
        info = m.get("info") or {}
        b = info.get("bounds") or (list(m["bounds"]) if m.get("bounds") else None)
        if not b:
            self.say("UNKNOWN AREA: DOWNLOAD IT AGAIN")
            return
        parts = ["vector", "names"] + ([] if "terrain" in m["files"] else ["terrain"])
        self.mp_start("update", m["name"], tuple(b), int(info.get("maxzoom", m.get("maxzoom", 15))), parts)

    def mp_delete(self, m):
        for p in m["files"].values():
            try:
                os.remove(p)
            except OSError:
                pass
        self.mp_list = installed()
        self.reload_maps()
        self.say("DELETED %s" % m["name"].upper())

    def draw_maps(self):
        th, U = self.th, self.U
        y0 = self.sheet("MAPS")
        j = getattr(self, "mp_job", None)
        y = y0 + U(14)
        try:
            du = shutil.disk_usage(os.path.expanduser("~"))
            self.label("%.1f GB FREE ON THE TABLET" % (du.free / 1e9), (U(24), y))
        except OSError:
            pass
        y += U(24)
        if j:
            r = pygame.Rect(U(24), y, self.W - U(48), U(110))
            panel(self.screen, r, th, alpha=255, brackets=False)
            st = j["stage"]
            what = {"build": "FINDING THE NEWEST MAP BUILD", "dirs": "READING THE MAP INDEX",
                    "tiles": "MAP TILES", "terrain": "TERRAIN TILES", "names": "SEARCH INDEX",
                    "starting": "STARTING"}.get(st, st.upper())
            self.text(("CHECKING SIZE · " if j["kind"] == "estimate" else "") + what, "monob", 14, th["text"],
                      (r.left + U(14), r.top + U(14)), track=1.2)
            frac = (j["done_b"] / j["total"]) if j["total"] else 0
            if st == "tiles":
                txt = "%.0f / %.0f MB" % (j["done_b"] / 1e6, j["total"] / 1e6)
            elif st == "dirs":
                txt = "%d KB" % (j["done_b"] / 1000)
            elif j["total"]:
                txt = "%d / %d" % (j["done_b"], j["total"])
            else:
                txt = ""
            self.label(txt, (r.left + U(14), r.top + U(42)), th["text"])
            bar = pygame.Rect(r.left + U(14), r.top + U(66), r.width - U(28) - U(130), U(12))
            pygame.draw.rect(self.screen, th["line"], bar)
            if frac:
                self.screen.fill(th["accent"], (bar.left, bar.top, int(bar.width * min(1, frac)), bar.height))
            self.button((r.right - U(124), r.top + U(52), U(110), U(44)),
                        lambda: j.__setitem__("cancel", True), "STOP" if not j["cancel"] else "STOPPING", alpha=255)
            y = r.bottom + U(16)
        # new download
        self.label("DOWNLOAD AN AREA (WI-FI)", (U(24), y), th["text"])
        y += U(24)
        y = self.seg(y - U(2), "Around", [("here", "MY POSITION"), ("map", "MAP CENTRE")], self.mp_center,
                     lambda v: self.mp_set("mp_center", v)) - U(10)
        y = self.seg(y, "Radius", RADII, self.mp_radius, lambda v: self.mp_set("mp_radius", v)) - U(10)
        lat, lon = self.mp_point()
        est = self.mp_est
        bw = (self.W - U(54)) / 2
        if est and est[0] == bounds_around(lat, lon, self.mp_radius):
            sz = est[1]["bytes"] / 1e6 + self.mp_radius * 0.6 + 5
            self.label("ABOUT %d MB · %d TILES · BUILD %s" % (sz, est[1]["tiles"], est[2][:8]), (U(24), y))
        else:
            self.label("ROUGHLY %d MB (CHECK SIZE FOR THE REAL FIGURE)" % (self.mp_radius ** 2 * 0.05 + 8),
                       (U(24), y))
        y += U(22)
        self.button((U(24), y, bw, U(56)), lambda: self.mp_start("estimate"), "CHECK SIZE", alpha=255)
        self.button((U(30) + bw, y, bw, U(56)), lambda: self.mp_start("download"), "DOWNLOAD", active=not j)
        y += U(72)
        # installed
        self.label("ON THE TABLET", (U(24), y), th["text"])
        y += U(22)
        items = self.mp_list or []
        if not items:
            self.text("No maps yet in ~/Maps.", "sans", 16, th["dim"], (U(24), y))
            return
        top = y
        clip = self.screen.get_clip()
        self.screen.set_clip(pygame.Rect(0, top, self.W, self.H - top))
        y -= self.scroll
        for m in items:
            r = pygame.Rect(U(24), y, self.W - U(48), U(100))
            panel(self.screen, r, th, alpha=255, brackets=False)
            self.text(m["name"].upper(), "monob", 15, th["text"], (r.left + U(14), r.top + U(12)), track=1.2)
            info = m.get("info") or {}
            parts = " + ".join(k.upper() for k in ("vector", "terrain", "names") if k in m["files"])
            when = info.get("fetched") or ""
            self.label("%d MB · %s%s" % (m["bytes"] / 1e6, parts, (" · " + when) if when else ""),
                       (r.left + U(14), r.top + U(38)))
            if m.get("bounds"):
                w, s, e, n = m["bounds"]
                km = geo.distance(s, w, n, e) / 1000 / 1.414
                self.label("ABOUT %d × %d KM" % (geo.distance(s, w, s, e) / 1000, geo.distance(s, w, n, w) / 1000)
                           if km else "", (r.left + U(14), r.top + U(58)))
            bwid = U(110)
            if "vector" in m["files"]:
                self.button((r.right - 2 * bwid - U(20), r.top + U(48), bwid, U(42)),
                            (lambda m=m: self.mp_update(m)) if not j else (lambda: None), "UPDATE", alpha=255)
            self.button((r.right - bwid - U(10), r.top + U(48), bwid, U(42)),
                        lambda m=m: self.mp_delete(m), "DELETE", key="!del-" + m["name"], alpha=255)
            y += U(110)
        self.mp_content_h = y + self.scroll - top
        self.screen.set_clip(clip)
        self.scroll = max(0, min(self.scroll, max(0, self.mp_content_h - (self.H - top))))
