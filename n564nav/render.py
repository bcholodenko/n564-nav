# SPDX-License-Identifier: GPL-3.0-or-later
"""Vector map tile renderer (runs in worker processes; no pygame here).

Draws Protomaps (OpenStreetMap) vector tiles with Cairo, with hillshade and
contours from Terrarium elevation tiles, in the app's three themes.
render(job) -> (key, ARGB32 bytes, size)
"""
import math
import os
import time
import zlib

import cairo
import numpy as np

from . import dem as demmod
from . import mvt
from .pmtiles import PMTiles

FONT = "IBM Plex Sans Condensed"
FONT_FALLBACK = "DejaVu Sans Condensed"
# the drive map labels in Inter (Debian fonts-inter) when it is installed
DRIVE_FONT = "Inter" if os.path.exists("/usr/share/fonts/opentype/inter/Inter-Medium.otf") else FONT
_family = FONT


def _hex(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


_DAY = dict(
    bg="#f3f0e8", water="#a8cbe0", water_line="#6ea6d2", ocean="#a8cbe0",
    forest="#d3e3c1", scrub="#e2e7cc", grass="#dce9c6", park="#dbe8c8",
    protected="#e8f0dc", protected_line="#6f9a5a", sand="#efe3bd", glacier="#f4fbff",
    urban="#ebe7e1", farmland="#eef0d8", building="#d8d0c5", cemetery="#d6e2cc",
    industrial="#e4dfe6", school="#efe6d4", military="#efdcd8",
    hw="#f1a05a", hw_case="#a9692f", major="#fde09a", major_case="#b08a3c",
    minor="#ffffff", minor_case="#b5ada2", service="#ffffff",
    trail="#a2311d", track="#7a5a33", rail="#8a8a8a", ferry="#4f86b8",
    boundary="#8b5ea6", contour="#b17a4b", contour_idx="#8c5a30",
    text="#1d1f21", halo="#f7f5ef", text_water="#2b5d86", text_peak="#5a3a1e",
    poi="#3a6f9c", peak="#6b4626", shade_dark=0.42, shade_light=0.25)

_DARK = dict(
    bg="#101417", water="#0f2a3a", water_line="#21678f", ocean="#0d2433",
    forest="#13201a", scrub="#161d17", grass="#15211a", park="#142019",
    protected="#12201a", protected_line="#3f7a58", sand="#2a2619", glacier="#25303a",
    urban="#171a1d", farmland="#1a1e17", building="#22272c", cemetery="#18211b",
    industrial="#1c1a21", school="#1f1d19", military="#231a19",
    hw="#c58431", hw_case="#101417", major="#8f969c", major_case="#101417",
    minor="#5d656c", minor_case="#101417", service="#454c52",
    trail="#f0954a", track="#c4935e", rail="#5b6166", ferry="#2f6e98",
    boundary="#8b6aa6", contour="#6f8f78", contour_idx="#93b39b",
    text="#dfe5ea", halo="#101417", text_water="#6fb1db", text_peak="#e6c79c",
    poi="#56f0a0", peak="#e6c79c", shade_dark=0.55, shade_light=0.10)


def _night(pal):
    """Red-only version of the dark palette (keeps night vision)."""
    out = {}
    for k, v in pal.items():
        if isinstance(v, str):
            r, g, b = _hex(v)
            lum = 0.3 * r + 0.59 * g + 0.11 * b
            out[k] = (min(0.85, lum * 1.05 + 0.03), lum * 0.10, lum * 0.06)
        else:
            out[k] = v
    return out


THEMES = {
    "day": {k: (_hex(v) if isinstance(v, str) else v) for k, v in _DAY.items()},
    "dark": {k: (_hex(v) if isinstance(v, str) else v) for k, v in _DARK.items()},
}
THEMES["night"] = _night(_DARK)

# "drive": a quiet dark map for in-car dashboards: dark grey land, muted water
# and parks, roads in greys by importance. Used with the "drive" layer option,
# which also leaves out everything a driver doesn't need (faster to draw).
_DRIVE = dict(_DARK)
_DRIVE.update(
    bg="#1a1d21", water="#1f2d3b", water_line="#2a4258", ocean="#1b2836",
    forest="#1c2520", scrub="#1c2220", grass="#1d2621", park="#1d2621", protected="#1c2520",
    urban="#1a1d21", farmland="#1a1d21", building="#24282d", cemetery="#1c2520",
    industrial="#1b1e23", school="#1b1e22", military="#1b1e22",
    hw="#9aa3ad", hw_case="#1a1d21", major="#6c737b", major_case="#1a1d21",
    minor="#41474e", minor_case="#1a1d21", service="#33383e",
    text="#c9cfd5", halo="#1a1d21", text_water="#7f9bb3")
THEMES["drive"] = {k: (_hex(v) if isinstance(v, str) else v) for k, v in _DRIVE.items()}
DRIVE_LANDUSE = {"park", "forest", "grass", "protected"}

LANDUSE = {
    "forest": "forest", "wood": "forest", "nature_reserve": "protected",
    "national_park": "protected", "protected_area": "protected", "park": "park",
    "garden": "park", "golf_course": "grass", "grass": "grass", "grassland": "grass",
    "meadow": "grass", "village_green": "grass", "playground": "park", "scrub": "scrub",
    "heath": "scrub", "barren": "sand", "sand": "sand", "beach": "sand", "glacier": "glacier",
    "farmland": "farmland", "allotments": "farmland", "orchard": "farmland", "vineyard": "farmland",
    "cemetery": "cemetery", "industrial": "industrial", "railway": "industrial",
    "school": "school", "university": "school", "college": "school", "hospital": "school",
    "military": "military", "naval_base": "military", "airfield": "industrial",
    "aerodrome": "industrial", "urban_area": "urban", "residential": "urban",
    "commercial": "urban", "retail": "urban", "pedestrian": "urban", "zoo": "park",
}
TRAIL_DETAIL = {"path", "footway", "bridleway", "steps", "cycleway", "track"}
POI_ICONS = {
    "drinking_water": ("W", "water_line"), "water_point": ("W", "water_line"),
    "toilets": ("T", "poi"), "camp_site": ("C", "protected_line"),
    "shelter": ("S", "protected_line"), "picnic_site": ("P", "protected_line"),
    "parking": ("P", "poi"), "viewpoint": ("V", "peak"),
    "information": ("i", "poi"), "trailhead": ("TH", "trail"), "ranger_station": ("R", "poi"),
    "spring": ("~", "water_line"), "waterfall": ("~", "water_line"), "fuel": ("F", "poi"),
    "hospital": ("+", "trail"), "alpine_hut": ("H", "protected_line"),
}

# per-process state
_vec = {}
_ter = {}


def _vector(paths):
    out = []
    for p in paths:
        if p not in _vec:
            try:
                _vec[p] = PMTiles(p)
            except (OSError, ValueError):
                _vec[p] = None
        if _vec[p] is not None:
            out.append(_vec[p])
    return out


def _terrain(path):
    if not path:
        return None
    if path not in _ter:
        try:
            _ter[path] = demmod.Terrain(path)
        except Exception:
            _ter[path] = None
    return _ter[path]


def _font(ctx, size, bold=False):
    ctx.select_font_face(_family, cairo.FONT_SLANT_NORMAL,
                         cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    ctx.set_font_size(size)


class Labels:
    def __init__(self, size):
        self.boxes = []
        self.size = size

    def free(self, x0, y0, x1, y1, pad=2):
        if x0 < 1 or y0 < 1 or x1 > self.size - 1 or y1 > self.size - 1:
            return False
        for a, b, c, d in self.boxes:
            if x0 - pad < c and x1 + pad > a and y0 - pad < d and y1 + pad > b:
                return False
        return True

    def take(self, x0, y0, x1, y1):
        self.boxes.append((x0, y0, x1, y1))


def _text(ctx, txt, x, y, col, halo, size, bold=False, angle=0.0, center=True):
    ctx.new_path()
    _font(ctx, size, bold)
    ext = ctx.text_extents(txt)
    ctx.save()
    ctx.translate(x, y)
    if angle:
        ctx.rotate(angle)
    tx = -ext.x_bearing - ext.width / 2 if center else 0
    ty = -ext.y_bearing - ext.height / 2
    ctx.move_to(tx, ty)
    ctx.text_path(txt)
    ctx.set_source_rgb(*halo)
    ctx.set_line_width(max(2.5, size * 0.28))
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.stroke_preserve()
    ctx.set_source_rgb(*col)
    ctx.fill()
    ctx.restore()
    return ext.width, ext.height


def _path(ctx, parts, tr, close):
    k, ox, oy = tr
    for part in parts:
        if len(part) < 2:
            continue
        x, y = part[0]
        ctx.move_to(x * k - ox, y * k - oy)
        for x, y in part[1:]:
            ctx.line_to(x * k - ox, y * k - oy)
        if close:
            ctx.close_path()


def _road_class(p):
    kind = p.get("kind", "")
    det = p.get("kind_detail") or ""
    if det in ("pedestrian", "living_street"):
        return "minor"
    if kind == "path" or det in TRAIL_DETAIL:
        return "track" if det == "track" else "trail"
    if kind == "highway":
        return "hw"
    if kind in ("major_road", "medium_road"):         # medium: secondary/tertiary
        return "major"
    if kind == "minor_road":
        return "service" if det == "service" else "minor"
    if kind == "rail":
        return "rail"
    if kind == "ferry":
        return "ferry"
    return "service"


def _road_width(cls, z, s):
    base = {"hw": 2.2, "major": 1.6, "minor": 1.0, "service": 0.6, "trail": 0.75,
            "track": 0.9, "rail": 0.8, "ferry": 0.7}[cls]
    f = 2 ** max(-2.0, min(2.6, (z - 14) * 0.55))
    return max(0.6, base * f * s * 1.7)


def _contour_steps(z, metric):
    if metric:
        table = {11: (100, 500), 12: (50, 250), 13: (20, 100)}
        return table.get(z, (10, 50) if z >= 14 else None)
    table = {11: (400, 2000), 12: (200, 1000), 13: (80, 400)}
    return table.get(z, (40, 200) if z >= 14 else None)


STATS = {}
_DECODED = {}


def _t(stage, t0):
    t = time.perf_counter()
    STATS[stage] = STATS.get(stage, 0.0) + (t - t0)
    return t


def _decoded(arc, vz, sx, sy, want):
    """Decoded vector tile, kept for the few neighbours that share it (over-zoom)."""
    k = (arc.path, vz, sx, sy, want)
    hit = _DECODED.get(k)
    if hit is None:
        data = arc.get(vz, sx, sy)
        if data is None:
            return None
        hit = mvt.decode(data, want=set(want) if want else None)
        if len(_DECODED) >= 6:
            _DECODED.pop(next(iter(_DECODED)))
        _DECODED[k] = hit
    return hit


def render(job):
    """Render (or fetch from the disk cache) one tile.

    -> (key, zlib-compressed BGRA pixels, size). zlib level 1 is ~2.5x faster
    to write than PNG and loads just as fast."""
    cache = job.get("cache")
    path = None
    if cache:
        path = os.path.join(cache, str(job["z"]), str(job["x"]), "%d.z" % job["y"])
        try:
            with open(path, "rb") as f:
                return job["key"], f.read(), job["size"]
        except OSError:
            pass
    key, surf, size = _render(job)
    t0 = time.perf_counter()
    data = zlib.compress(surf.get_data(), 1)
    _t("save", t0)
    if path:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError:
            pass
    return key, data, size


def _render(job):
    z, x, y, size = job["z"], job["x"], job["y"], job["size"]
    pal = THEMES.get(job.get("theme", "dark"), THEMES["dark"])
    lay = job.get("layers", {})
    s = size / 256.0
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surf)
    ctx.set_source_rgb(*pal["bg"])
    ctx.paint()

    # ---- vector data (over-zoom beyond the archive's max zoom)
    layers = {}
    tr = None
    t0 = time.perf_counter()
    drive = bool(lay.get("drive"))
    global _family
    _family = DRIVE_FONT if drive else FONT
    if drive:
        want = ("earth", "landuse", "water", "roads", "places")
    else:
        want = tuple(n for n in ("earth", "landcover", "landuse", "natural", "water", "roads",
                                 "boundaries", "transit", "places", "pois", "buildings",
                                 "physical_point", "physical_line")
                     if not (n == "buildings" and (not lay.get("buildings", True) or z < 14))
                     and not (n == "pois" and not (lay.get("pois", True) and lay.get("labels", True))))
    for arc in _vector(job.get("vector", [])):
        vz = min(z, arc.maxzoom)
        d = z - vz
        sx, sy = x >> d, y >> d
        try:
            layers = _decoded(arc, vz, sx, sy, want)
        except Exception:
            layers = None
        if layers is None:
            layers = {}
            continue
        extent = 4096
        for v in layers.values():
            extent = v[0]
            break
        k = size * (1 << d) / extent
        tr = (k, (x - (sx << d)) * size, (y - (sy << d)) * size)
        break

    t0 = _t("decode", t0)
    ctx.rectangle(0, 0, size, size)
    ctx.clip()

    def feats(name):
        return layers.get(name, (4096, []))[1]

    if tr:
        # land/sea: earth polygons on a water background
        if feats("earth"):
            ctx.set_source_rgb(*pal["ocean"])
            ctx.paint()
            ctx.set_source_rgb(*pal["bg"])
            for gt, p, parts in feats("earth"):
                if gt == mvt.POLYGON:
                    _path(ctx, parts, tr, True)
            ctx.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            ctx.fill()
        for lname in ("landcover", "landuse", "natural"):
            for gt, p, parts in feats(lname):
                if gt != mvt.POLYGON:
                    continue
                cls = LANDUSE.get(p.get("kind"), None)
                if not cls or (drive and cls not in DRIVE_LANDUSE):
                    continue
                ctx.set_source_rgb(*pal[cls])
                _path(ctx, parts, tr, True)
                ctx.fill()
        for gt, p, parts in feats("water"):
            if gt == mvt.POLYGON:
                ctx.set_source_rgb(*pal["water"])
                _path(ctx, parts, tr, True)
                ctx.fill()
            elif gt == mvt.LINE and not drive:
                kind = p.get("kind", "")
                w = (1.6 if kind == "river" else 0.9) * s * (1.4 if z >= 14 else 1.0)
                ctx.set_source_rgb(*pal["water_line"])
                ctx.set_line_width(w)
                ctx.set_line_cap(cairo.LINE_CAP_ROUND)
                _path(ctx, parts, tr, False)
                ctx.stroke()

    # ---- terrain
    ter = None if drive else _terrain(job.get("terrain"))
    if ter is not None and (lay.get("hillshade", True) or lay.get("contours", True)
                            or lay.get("slope", False)):
        t0 = _t("draw", t0)
        _terrain_layers(ctx, ter, z, x, y, size, pal, lay, job.get("metric", False),
                        night=job.get("theme") == "night")
        t0 = _t("terrain", t0)

    if tr and drive:
        _roads(ctx, feats("roads"), tr, z, s, pal, drive=True)
    elif tr:
        # protected-area outlines
        for gt, p, parts in feats("landuse"):
            if gt == mvt.POLYGON and LANDUSE.get(p.get("kind")) == "protected":
                ctx.set_source_rgba(*pal["protected_line"], 0.8)
                ctx.set_line_width(1.6 * s)
                ctx.set_dash([5 * s, 3 * s])
                _path(ctx, parts, tr, True)
                ctx.stroke()
        ctx.set_dash([])
        if lay.get("buildings", True) and z >= 14:
            ctx.set_source_rgb(*pal["building"])
            for gt, p, parts in feats("buildings"):
                if gt == mvt.POLYGON:
                    _path(ctx, parts, tr, True)
            ctx.fill()
        for gt, p, parts in feats("boundaries"):
            ctx.set_source_rgba(*pal["boundary"], 0.7)
            ctx.set_line_width(1.2 * s)
            ctx.set_dash([6 * s, 3 * s, 1.5 * s, 3 * s])
            _path(ctx, parts, tr, False)
            ctx.stroke()
        ctx.set_dash([])
        rail = [f for f in feats("transit") if f[1].get("kind") in ("rail", "train", "railway")]
        _roads(ctx, feats("roads") + rail, tr, z, s, pal)

    t0 = _t("draw", t0)
    # ---- labels
    lab = Labels(size)
    if tr and lay.get("labels", True):
        _labels(ctx, layers, tr, z, s, pal, lab, lay, job.get("metric", False))
    surf.flush()
    _t("labels", t0)
    return job["key"], surf, size


# slope-angle bands (degrees) and colours, as on avalanche maps
SLOPE_BANDS = [(27, (0.96, 0.83, 0.23)), (30, (0.94, 0.55, 0.15)),
               (35, (0.88, 0.25, 0.17)), (45, (0.61, 0.29, 0.84))]
SLOPE_BANDS_NIGHT = [(27, (0.35, 0.0, 0.0)), (30, (0.55, 0.0, 0.0)),
                     (35, (0.75, 0.02, 0.02)), (45, (0.95, 0.05, 0.05))]


def _slope_layer(ctx, ter, z, x, y, size, night):
    n = max(33, size // 4 + 1)
    E, cell = ter.grid(z, x, y, n, margin=1)
    if E is None or not np.isfinite(E).any():
        return
    E = np.nan_to_num(E, nan=float(np.nanmean(E)))
    dy, dx = np.gradient(E, cell)
    deg = np.degrees(np.arctan(np.hypot(dx, dy)))[1:-1, 1:-1]
    h, w = deg.shape
    img = np.zeros((h, w, 4), np.float32)
    alpha = 0.42
    for lo, col in (SLOPE_BANDS_NIGHT if night else SLOPE_BANDS):
        m = deg >= lo
        img[m, 0], img[m, 1], img[m, 2] = col[2], col[1], col[0]     # BGRA in memory
        img[m, 3] = 1.0
    img[..., :3] *= alpha                                              # premultiplied
    img[..., 3] *= alpha
    if not img[..., 3].any():
        return
    buf = np.ascontiguousarray((img * 255 + 0.5).astype(np.uint8))
    src = cairo.ImageSurface.create_for_data(memoryview(buf), cairo.FORMAT_ARGB32, w, h)
    ctx.save()
    ctx.scale(size / (w - 1), size / (h - 1))
    ctx.translate(-0.5, -0.5)
    pat = cairo.SurfacePattern(src)
    pat.set_filter(cairo.FILTER_BILINEAR)
    ctx.set_source(pat)
    ctx.paint()
    ctx.restore()


def _terrain_layers(ctx, ter, z, x, y, size, pal, lay, metric, night=False):
    if lay.get("hillshade", True) and z >= 8:
        n = max(33, size // 4 + 1)
        E, cell = ter.grid(z, x, y, n, margin=1)
        if E is not None and np.isfinite(E).any():
            ex = 1.0 if z >= 13 else (1.6 if z >= 11 else 2.5)
            sh = demmod.hillshade(E, cell, exaggeration=ex)[1:-1, 1:-1]
            flat = math.sin(math.radians(45.0))
            dark = np.clip((flat - sh) / flat, 0, 1) * pal["shade_dark"]
            light = np.clip((sh - flat) / (1 - flat), 0, 1) * pal["shade_light"]
            h, w = dark.shape
            img = np.zeros((h, w, 4), np.uint8)
            # premultiplied ARGB: black with alpha=dark, then white with alpha=light
            a = np.clip(dark * 255, 0, 255).astype(np.uint8)
            img[:, :, 3] = a
            src = cairo.ImageSurface.create_for_data(memoryview(img), cairo.FORMAT_ARGB32, w, h)
            ctx.save()
            ctx.scale(size / (w - 1), size / (h - 1))
            ctx.translate(-0.5, -0.5)
            pat = cairo.SurfacePattern(src)
            pat.set_filter(cairo.FILTER_BILINEAR)
            ctx.set_source(pat)
            ctx.paint()
            if pal["shade_light"] > 0:
                imgw = np.zeros((h, w, 4), np.uint8)
                la = np.clip(light * 255, 0, 255).astype(np.uint8)
                imgw[:, :, 0] = imgw[:, :, 1] = imgw[:, :, 2] = imgw[:, :, 3] = la
                src2 = cairo.ImageSurface.create_for_data(memoryview(imgw), cairo.FORMAT_ARGB32, w, h)
                pat2 = cairo.SurfacePattern(src2)
                pat2.set_filter(cairo.FILTER_BILINEAR)
                ctx.set_source(pat2)
                ctx.paint()
            ctx.restore()

    if lay.get("slope", False) and z >= 11:
        _slope_layer(ctx, ter, z, x, y, size, night)

    steps = _contour_steps(z, metric)
    if lay.get("contours", True) and steps:
        n = 65
        E, cell = ter.grid(z, x, y, n, margin=1)
        if E is None or not np.isfinite(E).any():
            return
        E = demmod.smooth(E)
        unit = 1.0 if metric else 0.3048
        Eu = E / unit
        step, idx = steps
        lo = math.floor(np.nanmin(Eu) / step) * step
        hi = math.ceil(np.nanmax(Eu) / step) * step
        if (hi - lo) / step > 80:
            return
        k = size / (n - 1)
        s = size / 256.0
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        index_segs = []
        for level in np.arange(lo, hi + step, step):
            seg = demmod.contour_segments(Eu, level)
            if not len(seg):
                continue
            seg = (seg - 1) * k            # drop the 1-cell margin
            is_idx = int(round(level)) % idx == 0
            ctx.set_source_rgba(*(pal["contour_idx"] if is_idx else pal["contour"]),
                                0.85 if is_idx else 0.55)
            ctx.set_line_width((1.25 if is_idx else 0.7) * s)
            for x0, y0, x1, y1 in seg:
                ctx.move_to(x0, y0)
                ctx.line_to(x1, y1)
            ctx.stroke()
            if is_idx:
                index_segs.append((level, seg))
        # a couple of elevation labels on index contours
        if z >= 13 and index_segs:
            placed = []
            fs = 9.5 * s
            for level, seg in index_segs:
                mid = (seg[:, :2] + seg[:, 2:]) / 2
                d = np.hypot(mid[:, 0] - size / 2, mid[:, 1] - size / 2)
                for i in np.argsort(d)[::max(1, len(d) // 3)][:2]:
                    cx, cy = mid[i]
                    if cx < 30 * s or cy < 15 * s or cx > size - 30 * s or cy > size - 15 * s:
                        continue
                    if any(math.hypot(cx - a, cy - b) < 70 * s for a, b in placed):
                        continue
                    ang = math.atan2(seg[i, 3] - seg[i, 1], seg[i, 2] - seg[i, 0])
                    if ang > math.pi / 2:
                        ang -= math.pi
                    if ang < -math.pi / 2:
                        ang += math.pi
                    _text(ctx, "%d" % round(level), cx, cy, pal["contour_idx"], pal["bg"], fs,
                          angle=ang)
                    placed.append((cx, cy))
                    if len(placed) >= 3:
                        return


def _roads(ctx, roads, tr, z, s, pal, drive=False):
    order = ["ferry", "rail", "track", "trail", "service", "minor", "major", "hw"]
    groups = {c: [] for c in order}
    for gt, p, parts in roads:
        if gt != mvt.LINE:
            continue
        if drive:
            c = _road_class(p)
            if c in ("ferry", "rail", "track", "trail") or (c == "service" and z < 15):
                continue
        if p.get("kind_detail") in ("sidewalk", "crossing") and z < 17:
            continue
        mz = p.get("min_zoom")
        if isinstance(mz, (int, float)) and mz > z + 0.5:
            continue
        groups[_road_class(p)].append(parts)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    # casings first for solid roads (zoom >= 12); the drive map is flat
    if z >= 12 and not drive:
        for c in ("minor", "major", "hw"):
            if not groups[c]:
                continue
            ctx.set_source_rgb(*pal[c + "_case"])
            ctx.set_line_width(_road_width(c, z, s) + 1.6 * s)
            for parts in groups[c]:
                _path(ctx, parts, tr, False)
            ctx.stroke()
    for c in order:
        if not groups[c]:
            continue
        w = _road_width(c, z, s)
        if c == "trail":
            ctx.set_dash([4.5 * s, 2.5 * s])
        elif c == "track":
            ctx.set_dash([8 * s, 3 * s])
        elif c == "rail":
            ctx.set_dash([])
        elif c == "ferry":
            ctx.set_dash([3 * s, 3 * s])
        else:
            ctx.set_dash([])
        ctx.set_source_rgb(*pal[c])
        ctx.set_line_width(w)
        ctx.set_line_cap(cairo.LINE_CAP_BUTT if c in ("trail", "track", "ferry") else cairo.LINE_CAP_ROUND)
        for parts in groups[c]:
            _path(ctx, parts, tr, False)
        ctx.stroke()
    ctx.set_dash([])


def _line_label(ctx, parts, tr, name, size_pt, col, halo, lab):
    k, ox, oy = tr
    best = None
    for part in parts:
        pts = [(x * k - ox, y * k - oy) for x, y in part]
        if len(pts) < 2:
            continue
        segs = [(pts[i], pts[i + 1], math.dist(pts[i], pts[i + 1])) for i in range(len(pts) - 1)]
        total = sum(l for _, _, l in segs)
        if best is None or total > best[0]:
            best = (total, segs)
    if not best:
        return
    total, segs = best
    _font(ctx, size_pt)
    w = ctx.text_extents(name).width
    if w > total * 0.85:
        return
    half = total / 2
    acc = 0
    for a, b, l in segs:
        if acc + l >= half:
            t = (half - acc) / l if l else 0
            cx, cy = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
            ang = math.atan2(b[1] - a[1], b[0] - a[0])
            if ang > math.pi / 2:
                ang -= math.pi
            if ang < -math.pi / 2:
                ang += math.pi
            r = w / 2 + 2
            box = (cx - r, cy - r * abs(math.sin(ang)) - size_pt / 2,
                   cx + r, cy + r * abs(math.sin(ang)) + size_pt / 2)
            if lab.free(*box):
                lab.take(*box)
                _text(ctx, name, cx, cy, col, halo, size_pt, angle=ang)
            return
        acc += l


def _labels(ctx, layers, tr, z, s, pal, lab, lay, metric):
    k, ox, oy = tr

    def pt(parts):
        x, y = parts[0][0]
        return x * k - ox, y * k - oy

    def feats(name):
        return layers.get(name, (4096, []))[1]

    # places first (most important)
    places = []
    for gt, p, parts in feats("places"):
        name = p.get("name")
        if not name or gt != mvt.POINT or not parts:
            continue
        kind = p.get("kind", "")
        mz = p.get("min_zoom", 0) or 0
        if isinstance(mz, (int, float)) and mz > z + 0.5:
            continue
        rank = p.get("population_rank", 0) or 0
        if kind in ("country",):
            fsz, bold = 14, True
        elif kind in ("region",):
            fsz, bold = 12, False
        elif kind == "locality":
            fsz, bold = (13 if rank >= 9 else 11.5), True
        else:
            fsz, bold = 10, False
        places.append((-(rank or 0), name, pt(parts), fsz * s, bold))
    for _, name, (cx, cy), fsz, bold in sorted(places, key=lambda t: t[0]):
        _font(ctx, fsz, bold)
        e = ctx.text_extents(name)
        box = (cx - e.width / 2 - 2, cy - fsz / 2 - 2, cx + e.width / 2 + 2, cy + fsz / 2 + 2)
        if lab.free(*box):
            lab.take(*box)
            _text(ctx, name, cx, cy, pal["text"], pal["halo"], fsz, bold)

    # peaks and outdoor POIs
    show_pois = lay.get("pois", True)
    for gt, p, parts in feats("pois"):
        if gt != mvt.POINT or not parts:
            continue
        kind = p.get("kind", "")
        name = p.get("name")
        cx, cy = pt(parts)
        if kind in ("peak", "volcano", "saddle"):
            if z < 11:
                continue
            r = 4.2 * s
            box = (cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1)
            if not lab.free(*box):
                continue
            lab.take(*box)
            ctx.new_path()
            ctx.move_to(cx, cy - r)
            ctx.line_to(cx + r, cy + r * 0.8)
            ctx.line_to(cx - r, cy + r * 0.8)
            ctx.close_path()
            ctx.set_source_rgb(*pal["halo"])
            ctx.set_line_width(2.4)
            ctx.stroke_preserve()
            ctx.set_source_rgb(*pal["peak"])
            ctx.fill()
            ele = p.get("elevation")
            txt = name or ""
            if isinstance(ele, (int, float)):
                ev = ele if metric else ele / 0.3048
                txt = ("%s %d" % (txt, round(ev))).strip()
            if txt and z >= 12:
                fsz = 9.5 * s
                _font(ctx, fsz, True)
                e = ctx.text_extents(txt)
                b2 = (cx - e.width / 2 - 2, cy + r + 1, cx + e.width / 2 + 2, cy + r + fsz + 4)
                if lab.free(*b2):
                    lab.take(*b2)
                    _text(ctx, txt, cx, cy + r + fsz / 2 + 3, pal["text_peak"], pal["halo"], fsz, True)
            continue
        if not show_pois or z < 14:
            continue
        icon = POI_ICONS.get(kind)
        if icon is None and z < 17:
            continue
        letter, colk = icon or ("", "poi")
        r = 5.5 * s if icon else 2.5 * s
        box = (cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1)
        if not lab.free(*box):
            continue
        lab.take(*box)
        ctx.new_path()
        ctx.arc(cx, cy, r, 0, 2 * math.pi)
        ctx.set_source_rgb(*pal["halo"])
        ctx.set_line_width(2)
        ctx.stroke_preserve()
        ctx.set_source_rgb(*pal[colk])
        ctx.fill()
        if letter:
            _font(ctx, r * 1.25, True)
            e = ctx.text_extents(letter)
            ctx.move_to(cx - e.x_bearing - e.width / 2, cy - e.y_bearing - e.height / 2)
            ctx.set_source_rgb(*pal["halo"])
            ctx.show_text(letter)
            ctx.new_path()
        if name and z >= 15:
            fsz = 8.5 * s
            _font(ctx, fsz)
            e = ctx.text_extents(name)
            b2 = (cx + r + 2, cy - fsz / 2 - 1, cx + r + 4 + e.width, cy + fsz / 2 + 1)
            if lab.free(*b2):
                lab.take(*b2)
                _text(ctx, name, cx + r + 3, cy, pal["text"], pal["halo"], fsz, center=False)

    # water names (lakes) and line labels (roads, trails, rivers)
    if z >= 12:
        for gt, p, parts in feats("water"):
            name = p.get("name")
            if not name:
                continue
            if gt == mvt.POLYGON and parts:
                xs = [a for a, _ in parts[0]]
                ys = [b for _, b in parts[0]]
                cx, cy = (min(xs) + max(xs)) / 2 * k - ox, (min(ys) + max(ys)) / 2 * k - oy
                fsz = 9.5 * s
                _font(ctx, fsz)
                e = ctx.text_extents(name)
                box = (cx - e.width / 2 - 2, cy - fsz / 2 - 2, cx + e.width / 2 + 2, cy + fsz / 2 + 2)
                if lab.free(*box):
                    lab.take(*box)
                    _text(ctx, name, cx, cy, pal["text_water"], pal["halo"], fsz)
            elif gt == mvt.LINE and z >= 14:
                _line_label(ctx, parts, tr, name, 8.5 * s, pal["text_water"], pal["halo"], lab)
    for gt, p, parts in feats("roads"):
        name = p.get("name") or p.get("ref")
        if not name or gt != mvt.LINE:
            continue
        cls = _road_class(p)
        need = {"hw": 12, "major": 13, "minor": 15, "service": 16, "trail": 14, "track": 14}.get(cls, 99)
        if z < need:
            continue
        col = pal["trail"] if cls in ("trail", "track") else pal["text"]
        _line_label(ctx, parts, tr, name, 8.5 * s, col, pal["halo"], lab)
