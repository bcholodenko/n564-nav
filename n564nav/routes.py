# SPDX-License-Identifier: GPL-3.0-or-later
"""GPX routes: list, show, follow (forward or reverse), and the following
logic shared with trackback.

A route file can hold <rte> routes (turn points) and <trk> tracks (a recorded
or drawn line, as most sites export); each becomes one route.
"""
import glob
import math
import os
import shutil
import time
import xml.etree.ElementTree as ET

import pygame

from . import geo, store

ROUTE_STEP_M = 25        # tracks used as routes are thinned to this spacing
REACH_M = 18             # advance when this close to the next point
OFF_ROUTE_M = 45         # warn beyond this distance from the line
ARRIVE_M = 15


class Route:
    def __init__(self, name, points, path, kind):
        self.name = name
        self.points = points
        self.path = path
        self.kind = kind            # "rte" or "trk"
        self._len = None

    def label(self):
        return (self.name or os.path.splitext(os.path.basename(self.path))[0]).upper()

    @property
    def length(self):
        if self._len is None:
            self._len = store.path_length(self.points)
        return self._len


def read_routes(path):
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    ns = store.GPX_NS
    out = []

    def pts(parent, tag):
        res = []
        for e in parent.iter(ns + tag):
            try:
                p = {"lat": float(e.get("lat")), "lon": float(e.get("lon"))}
            except (TypeError, ValueError):
                continue
            ele, nm = e.find(ns + "ele"), e.find(ns + "name")
            p["ele"] = float(ele.text) if ele is not None and ele.text else None
            p["name"] = nm.text if nm is not None else None
            res.append(p)
        return res

    for kind, tag, ptag in (("rte", "rte", "rtept"), ("trk", "trk", "trkpt")):
        for e in root.iter(ns + tag):
            p = pts(e, ptag)
            if len(p) >= 2:
                nm = e.find(ns + "name")
                out.append(Route(nm.text if nm is not None else None, p, path, kind))
    return out


def thin(points, step=ROUTE_STEP_M):
    out = [points[0]]
    for p in points[1:-1]:
        if p.get("name") or geo.distance(out[-1]["lat"], out[-1]["lon"], p["lat"], p["lon"]) >= step:
            out.append(p)
    out.append(points[-1])
    return out


def _seg_dist(lat, lon, a, b):
    """Distance (m) from a point to segment a-b, and the fraction along it."""
    k = math.cos(math.radians(lat))
    ax, ay = (a["lon"] - lon) * k, a["lat"] - lat
    bx, by = (b["lon"] - lon) * k, b["lat"] - lat
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
    px, py = ax + t * dx, ay + t * dy
    return math.hypot(px, py) * 111195.0, t


class Follower:
    """Keeps track of where we are along a route (also used by trackback)."""

    def __init__(self, points, start_at=None):
        self.pts = points
        self.cum = [0.0]
        for a, b in zip(points, points[1:]):
            self.cum.append(self.cum[-1] + geo.distance(a["lat"], a["lon"], b["lat"], b["lon"]))
        self.i = 1                  # target = pts[i]; we are on segment i-1 -> i
        self.off = None             # metres off the line
        self.xt = 0.0
        self.arrived = False
        if start_at is not None:
            self.locate(*start_at, window=len(points))

    def locate(self, lat, lon, window=15):
        lo = max(1, self.i - 2)
        hi = min(len(self.pts), self.i + window)
        best, bd = self.i, None
        cur, _ = _seg_dist(lat, lon, self.pts[self.i - 1], self.pts[self.i])
        for k in range(lo, hi):
            d, t = _seg_dist(lat, lon, self.pts[k - 1], self.pts[k])
            if bd is None or d < bd - 0.5:
                best, bd = k, d
        if bd is not None and (best == self.i or bd < cur - 5):
            self.i = best
        d, t = _seg_dist(lat, lon, self.pts[self.i - 1], self.pts[self.i])
        self.off = d
        return d

    def update(self, lat, lon):
        self.locate(lat, lon)
        p = self.pts[self.i]
        if self.i < len(self.pts) - 1 and geo.distance(lat, lon, p["lat"], p["lon"]) < REACH_M:
            self.i += 1
        a, b = self.pts[self.i - 1], self.pts[self.i]
        self.xt = geo.cross_track(lat, lon, a["lat"], a["lon"], b["lat"], b["lon"])
        end = self.pts[-1]
        if not self.arrived and self.i == len(self.pts) - 1 and \
                geo.distance(lat, lon, end["lat"], end["lon"]) < ARRIVE_M:
            self.arrived = True
            return "arrived"
        return None

    @property
    def target(self):
        return self.pts[self.i]

    def remaining(self, lat, lon):
        p = self.target
        return geo.distance(lat, lon, p["lat"], p["lon"]) + self.cum[-1] - self.cum[self.i]

    def next_named(self, lat, lon):
        for j in range(self.i, len(self.pts)):
            if self.pts[j].get("name"):
                p = self.pts[j]
                return p["name"], geo.distance(lat, lon, p["lat"], p["lon"]) + self.cum[j] - self.cum[self.i]
        return None


class RouteMixin:
    def routes_dir(self):
        return os.path.join(store.ROOT, "routes")

    def route_list(self):
        d = self.routes_dir()
        files = sorted(glob.glob(os.path.join(d, "*.gpx")) + glob.glob(os.path.join(d, "*.GPX")))
        key = tuple((f, os.path.getmtime(f)) for f in files)
        if getattr(self, "_routes_key", None) != key:
            self._routes_key = key
            self._routes = [r for f in files for r in read_routes(f)]
        return self._routes

    def draw_routes(self):
        th, U = self.th, self.U
        routes = self.route_list()
        y0 = self.sheet("ROUTES", len(routes))
        f = self.fix
        ref = (f.lat, f.lon) if f.valid else tuple(self.center)
        if not routes:
            self.text("NO ROUTES YET", "monob", 15, th["dim"], (self.W / 2, y0 + U(80)), "center", 1.5)
            for i, s in enumerate(("PUT GPX FILES IN ~/Navigator/routes,",
                                   "OR UPLOAD THEM FROM MENU › TRANSFER")):
                self.text(s, "mono", 12, th["dim"], (self.W / 2, y0 + U(112) + i * U(22)), "center", 1.2)
            return

        def row(r, rr):
            s = r.points[0]
            d = geo.distance(ref[0], ref[1], s["lat"], s["lon"])
            self.text(r.label(), "sans", 21, th["text"], (rr.left + U(24), rr.top + U(10)))
            self.label("%s · %s · %d PTS" % (geo.fmt_dist(r.length, self.metric),
                                             "ROUTE" if r.kind == "rte" else "TRACK", len(r.points)),
                       (rr.left + U(24), rr.top + U(42)))
            self.text(geo.fmt_dist(d, self.metric), "monob", 15, th["text"],
                      (rr.right - U(20), rr.top + U(12)), "topright")
            self.label("TO START", (rr.right - U(20), rr.top + U(42)), anchor="topright")
            self.hits.append((rr.clip(pygame.Rect(0, y0, self.W, self.H)),
                              lambda r=r: self.show_route(r), None))
        self.list_rows(y0, routes, U(72), row)

    def show_route(self, r):
        from .app import Poly
        self.sel_route = r
        self.route_poly = Poly(r.points)
        self.sel_track = None
        self.shown = None
        self.screen_name = "map"
        self.fit(r.points)

    def close_route(self):
        self.sel_route = None
        self.route_poly = None

    def delete_route_file(self, r):
        try:
            os.makedirs(os.path.join(self.routes_dir(), "deleted"), exist_ok=True)
            shutil.move(r.path, os.path.join(self.routes_dir(), "deleted", os.path.basename(r.path)))
        except OSError:
            pass
        self.close_route()
        self.say("ROUTE FILE MOVED TO routes/deleted")

    def start_route(self, points, name, kind="route", reverse=False, dense=False):
        """Follow a line. dense: a recorded/drawn track, thinned to ROUTE_STEP_M."""
        from .app import Poly
        pts = list(reversed(points)) if reverse else list(points)
        if dense and len(pts) > 2:
            pts = thin(pts)
        f = self.fix
        fol = Follower(pts, start_at=(f.lat, f.lon) if f.valid else None)
        self.nav = {"kind": kind, "follow": fol, "route": pts, "poly": Poly(pts), "name": name}
        self.screen_name = "map"
        self.sel_track = None
        self.shown = None
        self.sel_route = None
        self.route_poly = None
        self.act_follow()
        self.say("%s · %s" % ("TRACKBACK" if kind == "back" else "ROUTE", name))

    def draw_route_card(self, r):
        th, U = self.th, self.U
        h = U(132)
        card = pygame.Rect(U(10), self.H - self.dock_h - U(10) - h, self.W - U(96), h)
        from .ui import panel
        panel(self.screen, card, th, alpha=245)
        x0, y = card.left + U(16), card.top + U(12)
        self.label("ROUTE" if r.kind == "rte" else "TRACK AS ROUTE", (x0, y), th["route"])
        self.text(r.label(), "sans", 22, th["text"], (x0, y + U(14)))
        self.text(geo.fmt_dist(r.length, self.metric), "monob", 14, th["text"],
                  (card.right - U(16), y), "topright")
        bw = (card.width - U(32) - 3 * U(8)) / 4
        by = card.bottom - U(12) - U(48)
        self.button((x0, by, bw, U(48)), lambda: self.start_route(r.points, r.label(), dense=r.kind == "trk"), "GO",
                    active=True)
        self.button((x0 + bw + U(8), by, bw, U(48)),
                    lambda: self.start_route(r.points, r.label(), reverse=True, dense=r.kind == "trk"),
                    "REVERSE", alpha=255)
        self.button((x0 + 2 * (bw + U(8)), by, bw, U(48)), lambda: self.open_profile(r), "PROFILE",
                    alpha=255)
        self.button((x0 + 3 * (bw + U(8)), by, bw, U(48)), self.close_route, "HIDE", alpha=255)

    def draw_route_ends(self, pts):
        th, U = self.th, self.U
        a = self.to_screen(pts[0]["lat"], pts[0]["lon"])
        b = self.to_screen(pts[-1]["lat"], pts[-1]["lon"])
        pygame.draw.circle(self.screen, th["bg"], (int(a[0]), int(a[1])), U(10))
        pygame.draw.circle(self.screen, th["accent"], (int(a[0]), int(a[1])), U(7))
        r = pygame.Rect(0, 0, U(16), U(16))
        r.center = (int(b[0]), int(b[1]))
        self.screen.fill(th["bg"], r.inflate(U(6), U(6)))
        self.screen.fill(th["route"], r)
