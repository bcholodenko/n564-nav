# SPDX-License-Identifier: GPL-3.0-or-later
"""Tracks, waypoints and settings, stored as plain GPX / JSON files.

~/Navigator/
  waypoints.gpx
  settings.json
  tracks/YYYY-MM-DD_HHMMSS.gpx      finished tracks
  tracks/YYYY-MM-DD_HHMMSS.log      live journal while recording (crash-safe)
  routes/*.gpx                      routes to follow (<rte>, or <trk> used as a route)
  photos/IMG_*.jpg                  camera photos (GPS EXIF), linked from waypoints
"""
import calendar
import glob
import json
import os
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from . import symbols
from .geo import distance

ROOT = os.path.expanduser("~/Navigator")
GPX_NS = "{http://www.topografix.com/GPX/1/1}"
N564_NS = "urn:n564-nav"                   # our GPX extensions (proximity alarm radius)

DEFAULTS = {
    "theme": "dark",
    "units": "imperial",
    "coords": "DDM",
    "map_scale": 1.5,
    "zoom": 14,
    "center": [34.2364, -117.6466],
    "follow": True,
    "track_min_m": 4.0,
    "track_max_s": 30,
    "orientation": "portrait",
    "rotate": "auto",           # auto: follow the tablet (n564-autorotate); fixed
    "touch_cal_finger": {},
    "brightness": "auto",       # "auto" or a percentage
    "track_log": "auto",        # auto | 1s 5s 30s | 10m 50m
    "screen_off": 120,          # seconds without a touch; 0 = never
    "power": "normal",          # normal | low
    "cam_rot": 0,
    "exp_interval": 600,        # expedition: seconds between points
    "exp_sleep": True,          # expedition: suspend between points
}

# track logging choices: (setting, label, seconds, metres)
TRACK_LOG = [("auto", "AUTO", None, None), ("1s", "1 S", 1, None), ("5s", "5 S", 5, None),
             ("30s", "30 S", 30, None), ("10m", "10 M", None, 10), ("50m", "50 M", None, 50)]


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _parse_time(s):
    if not s:
        return None
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Settings(dict):
    def __init__(self):
        super().__init__(DEFAULTS)
        self.path = os.path.join(ROOT, "settings.json")
        try:
            with open(self.path) as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        os.makedirs(ROOT, exist_ok=True)
        _atomic_write(self.path, json.dumps(dict(self), indent=1))


# ---- GPX -----------------------------------------------------------------

def gpx_header():
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx version="1.1" creator="n564-nav" '
            'xmlns="http://www.topografix.com/GPX/1/1">\n')


def wpt_xml(w, tag="wpt"):
    s = '  <%s lat="%.7f" lon="%.7f">' % (tag, w["lat"], w["lon"])
    if w.get("ele") is not None:
        s += "<ele>%.1f</ele>" % w["ele"]
    if w.get("time"):
        s += "<time>%s</time>" % _iso(w["time"])
    if w.get("name"):
        s += "<name>%s</name>" % escape(w["name"])
    if w.get("photo"):
        s += '<link href="%s"><type>image/jpeg</type></link>' % escape(w["photo"])
    sym = w.get("sym_raw") or (symbols.GPX_NAME.get(w["sym"]) if w.get("sym") else None)
    if sym:
        s += "<sym>%s</sym>" % escape(sym)
    if w.get("alarm"):
        s += '<extensions><n564:alarm xmlns:n564="%s">%d</n564:alarm></extensions>' % (N564_NS, w["alarm"])
    return s + "</%s>\n" % tag


def read_gpx(path):
    """-> (waypoints, [track point lists])"""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return [], []

    def pt(e):
        ele = e.find(GPX_NS + "ele")
        tm = e.find(GPX_NS + "time")
        nm = e.find(GPX_NS + "name")
        p = {"lat": float(e.get("lat")), "lon": float(e.get("lon")),
             "ele": float(ele.text) if ele is not None and ele.text else None,
             "time": _parse_time(tm.text) if tm is not None else None,
             "name": nm.text if nm is not None else None}
        ln = e.find(GPX_NS + "link")
        if ln is not None and (ln.get("href") or "").lower().endswith((".jpg", ".jpeg")):
            p["photo"] = ln.get("href")
        sy = e.find(GPX_NS + "sym")
        if sy is not None and sy.text:
            k = symbols.from_gpx(sy.text)
            if k:
                p["sym"] = k
            else:
                p["sym_raw"] = sy.text.strip()      # someone else's symbol: keep it as it was
        al = e.find(".//{%s}alarm" % N564_NS)
        if al is not None and (al.text or "").strip().isdigit():
            p["alarm"] = int(al.text)
        return p

    wpts = [pt(e) for e in root.iter(GPX_NS + "wpt")]
    trks = []
    for trk in root.iter(GPX_NS + "trk"):
        pts = [pt(e) for e in trk.iter(GPX_NS + "trkpt")]
        if pts:
            trks.append(pts)
    for rte in root.iter(GPX_NS + "rte"):
        pts = [pt(e) for e in rte.iter(GPX_NS + "rtept")]
        if pts:
            trks.append(pts)
    return wpts, trks


def path_length(pts):
    return sum(distance(a["lat"], a["lon"], b["lat"], b["lon"])
               for a, b in zip(pts, pts[1:]))


# ---- waypoints ------------------------------------------------------------

class Waypoints:
    def __init__(self):
        self.path = os.path.join(ROOT, "waypoints.gpx")
        self.items, _ = read_gpx(self.path)

    def save(self):
        os.makedirs(ROOT, exist_ok=True)
        _atomic_write(self.path, gpx_header()
                      + "".join(wpt_xml(w) for w in self.items) + "</gpx>\n")

    def next_name(self, prefix="WPT"):
        used = {w.get("name") for w in self.items}
        i = 1
        while "%s%03d" % (prefix, i) in used:
            i += 1
        return "%s%03d" % (prefix, i)

    def add(self, lat, lon, ele=None, name=None):
        w = {"lat": lat, "lon": lon, "ele": ele, "time": time.time(),
             "name": name or self.next_name()}
        self.items.append(w)
        self.save()
        return w

    def remove(self, w):
        self.items.remove(w)
        self.save()


# ---- tracks ---------------------------------------------------------------

class Track:
    def __init__(self, path, points=None):
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        self._pts = points

    @property
    def points(self):
        if self._pts is None:
            _, trks = read_gpx(self.path)
            self._pts = [p for t in trks for p in t]
        return self._pts

    @property
    def length(self):
        return path_length(self.points)

    @property
    def duration(self):
        ts = [p["time"] for p in self.points if p.get("time")]
        return ts[-1] - ts[0] if len(ts) > 1 else 0

    def label(self):
        n = self.name
        if len(n) >= 17 and n[4] == "-" and n[10] == "_":
            return "%s %s:%s" % (n[:10], n[11:13], n[13:15])
        return n.upper()


def write_track_gpx(path, name, pts):
    body = ["  <trk><name>%s</name><trkseg>\n" % escape(name)]
    body += [wpt_xml(p, "trkpt") for p in pts]
    body.append("  </trkseg></trk>\n")
    _atomic_write(path, gpx_header() + "".join(body) + "</gpx>\n")


class Recorder:
    """Records points to a journal (append + fsync) and a GPX file."""

    def __init__(self, settings):
        self.s = settings
        self.dir = os.path.join(ROOT, "tracks")
        os.makedirs(self.dir, exist_ok=True)
        self.active = None
        self.points = []
        self.last_gpx = 0
        self.recover()

    def recover(self):
        """Turn journals left by a crash or power loss into GPX tracks."""
        for log in glob.glob(os.path.join(self.dir, "*.log")):
            pts = self._read_log(log)
            gpx = log[:-4] + ".gpx"
            if pts:
                write_track_gpx(gpx, os.path.basename(log[:-4]), pts)
            os.remove(log)

    @staticmethod
    def _read_log(path):
        pts = []
        try:
            with open(path) as f:
                for line in f:
                    p = line.strip().split(",")
                    if len(p) == 4:
                        try:
                            pts.append({"lat": float(p[0]), "lon": float(p[1]),
                                        "ele": float(p[2]) if p[2] else None,
                                        "time": float(p[3])})
                        except ValueError:
                            pass
        except OSError:
            pass
        return pts

    @property
    def recording(self):
        return self.active is not None

    def start(self):
        name = time.strftime("%Y-%m-%d_%H%M%S")
        self.active = os.path.join(self.dir, name)
        self.started = time.time()
        self.points = []
        self.journal = open(self.active + ".log", "a")
        self.last_gpx = time.monotonic()

    def add(self, fix):
        if not self.recording or not fix.valid:
            return
        if fix.eph is not None and fix.eph > 60:
            return
        now = fix.time or time.time()
        if self.points:
            last = self.points[-1]
            d = distance(last["lat"], last["lon"], fix.lat, fix.lon)
            mode = {k: (s, m) for k, _, s, m in TRACK_LOG}.get(self.s.get("track_log"), (None, None))
            if mode[0]:
                if now - last["time"] < mode[0] - 0.05:
                    return
            elif mode[1]:
                if d < mode[1]:
                    return
            elif d < self.s["track_min_m"] and now - last["time"] < self.s["track_max_s"]:
                return
        p = {"lat": fix.lat, "lon": fix.lon, "ele": fix.alt, "time": now}
        self.points.append(p)
        self.journal.write("%.7f,%.7f,%s,%.1f\n" % (
            p["lat"], p["lon"], "" if p["ele"] is None else "%.1f" % p["ele"], now))
        self.journal.flush()
        os.fsync(self.journal.fileno())
        if time.monotonic() - self.last_gpx > 60:
            self.flush_gpx()

    def add_point(self, fix):
        """Record this fix as it is (expedition mode picks its own points)."""
        if not self.recording or not fix.valid:
            return
        p = {"lat": fix.lat, "lon": fix.lon, "ele": fix.alt, "time": fix.time or time.time()}
        self.points.append(p)
        self.journal.write("%.7f,%.7f,%s,%.1f\n" % (
            p["lat"], p["lon"], "" if p["ele"] is None else "%.1f" % p["ele"], p["time"]))
        self.journal.flush()
        os.fsync(self.journal.fileno())
        self.flush_gpx()

    def flush_gpx(self):
        if self.recording and self.points:
            write_track_gpx(self.active + ".gpx", os.path.basename(self.active),
                            self.points)
            self.last_gpx = time.monotonic()

    def stop(self):
        if not self.recording:
            return None
        self.flush_gpx()
        self.journal.close()
        os.remove(self.active + ".log")
        path = self.active + ".gpx"
        pts = self.points
        self.active = None
        self.points = []
        return Track(path, pts) if pts else None

    @property
    def length(self):
        return path_length(self.points)

    def tracks(self):
        out = []
        for p in sorted(glob.glob(os.path.join(self.dir, "*.gpx")), reverse=True):
            if self.active and p == self.active + ".gpx":
                continue
            out.append(Track(p))
        return out
