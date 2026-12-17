# SPDX-License-Identifier: GPL-3.0-or-later
"""Menu, layers, grid, find, trip computer, sun & moon, elevation profile,
measure/area tools, waypoint projection and averaging (mixed into App)."""
import glob
import math
import os
import sqlite3
import time

import pygame

from . import astro, geo
from .trip import Averager, fmt_area, perimeter, polygon_area, project
from .ui import corner_brackets, panel

MENU_CHILDREN = {"layers", "find", "trip", "sun", "project", "setup", "sats", "camera", "routes",
                 "transfer", "weather", "expedition", "maps", "hunt"}


def _hm(t):
    return time.strftime("%H:%M", time.localtime(t)) if t else "--:--"


def _dur(s):
    s = int(s)
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


class Features:
    # ---- main menu ---------------------------------------------------------

    def draw_menu(self):
        th, U = self.th, self.U
        y = self.sheet("MENU") + U(16)
        items = [
            ("LAYERS", "Map, terrain, overlays", lambda: self.open_screen("layers")),
            ("FIND", "Places, peaks, waypoints", self.open_find),
            ("TRIP", "Odometer, times, climb", lambda: self.open_screen("trip")),
            ("SUN & MOON", "Rise, set, phase", lambda: self.open_screen("sun")),
            ("HUNT & FISH", "Best times today", self.open_hunt),
            ("MEASURE", "Distance on the map", lambda: self.start_tool("measure")),
            ("AREA", "Walk or tap a boundary", lambda: self.start_tool("area")),
            ("PROJECT", "Waypoint by bearing", self.open_project),
            ("PHOTO", "Geotagged photo waypoint", self.open_camera),
            ("ROUTES", "Follow a GPX route", lambda: self.open_screen("routes")),
            ("TRANSFER", "Wi-Fi: GPX, photos, maps", self.open_transfer),
            ("WEATHER", "Forecast, saved offline", self.open_weather),
            ("EXPEDITION", "Days on one charge", self.open_expedition),
            ("MAPS", "Download and update", self.open_maps),
            ("SATELLITES", "GPS signal and fix", lambda: self.open_screen("sats")),
            ("SETUP", "Display, power, touch", lambda: self.open_screen("setup")),
        ]
        cols = 3 if self.W > self.H else 2
        gap = U(10)
        w = (self.W - U(24) * 2 - gap * (cols - 1)) / cols
        rows = (len(items) + cols - 1) // cols
        h = min(U(96), (self.H - y - U(16) - gap * (rows - 1)) / rows)
        for i, (title, sub, cb) in enumerate(items):
            r = pygame.Rect(U(24) + (i % cols) * (w + gap), y + (i // cols) * (h + gap), w, h)
            panel(self.screen, r, th, alpha=255, brackets=False)
            corner_brackets(self.screen, r, th["accent"], U(10), 2)
            self.text(title, "monob", 17, th["text"], (r.left + U(16), r.top + h * 0.23), track=1.6)
            self.text(sub, "sans", 15, th["dim"], (r.left + U(16), r.top + h * 0.56))
            self.hits.append((r, cb, None))

    # ---- layers -------------------------------------------------------------

    def draw_layers(self):
        th, U = self.th, self.U
        y = self.sheet("LAYERS") + U(10) - self.scroll
        lay = self.layers()
        rows = [
            ("hillshade", "HILLSHADE", "Shaded relief from terrain data"),
            ("contours", "CONTOURS", "40 ft / 10 m lines, labelled every 200 ft / 50 m"),
            ("labels", "LABELS", "Place, road, trail and water names"),
            ("pois", "POINTS OF INTEREST", "Water, toilets, camps, trailheads"),
            ("buildings", "BUILDINGS", "Footprints from zoom 14"),
            ("grid", "GRID", "UTM / MGRS lines (follows the coordinate format)"),
            ("waypoints", "WAYPOINTS", "Your marks"),
            ("tracks", "TRACKS", "Recorded and shown tracks"),
            ("slope", "SLOPE ANGLE", "27° yellow · 30° orange · 35° red · 45°+ purple"),
        ]
        for key, title, sub in rows:
            r = pygame.Rect(0, y, self.W, U(74))
            on = lay.get(key, True)
            self.text(title, "monob", 15, th["text"], (U(24), r.top + U(14)), track=1.4)
            self.text(sub, "sans", 14, th["dim"], (U(24), r.top + U(40)))
            sw = pygame.Rect(self.W - U(24) - U(72), r.centery - U(18), U(72), U(36))
            pygame.draw.rect(self.screen, th["accent"] if on else th["line"], sw, border_radius=U(18))
            kx = sw.right - U(18) if on else sw.left + U(18)
            pygame.draw.circle(self.screen, th["bg"], (kx, sw.centery), U(14))
            pygame.draw.line(self.screen, th["line"], (U(16), r.bottom - 1), (self.W - U(16), r.bottom - 1))
            self.hits.append((r, lambda k=key, v=not on: self.set_layer(k, v), None))
            y += U(74)
        y += U(14)
        y = self.seg(y, "Map text size", [(1.0, "1×"), (1.5, "1.5×"), (2.0, "2×")],
                     float(self.cfg["map_scale"]), lambda v: self.set_cfg("map_scale", v))
        self.label("Maps", (U(24), y))
        self.text(self.tiles.summary(), "mono", 12, th["text"], (U(24), y + U(20)))

    # ---- UTM / MGRS grid overlay -------------------------------------------

    def draw_grid(self):
        if self.zoom < 9:
            return
        th = self.th
        lat, lon = self.center
        zone, band, ce, cn = geo.to_utm(lat, lon)
        north = lat >= 0
        step = 1000 if self.zoom >= 13 else (10000 if self.zoom >= 9 else 100000)
        corners = [self.to_latlon(x, y) for x, y in ((0, 0), (self.W, 0), (0, self.H), (self.W, self.H))]
        es, ns = [], []
        for la, lo in corners:
            _, _, e2, n2 = geo.to_utm(la, lo, force_zone=zone)
            es.append(e2)
            ns.append(n2)
        e0, e1 = math.floor(min(es) / step) * step, math.ceil(max(es) / step) * step
        n0, n1 = math.floor(min(ns) / step) * step, math.ceil(max(ns) / step) * step
        if (e1 - e0) / step > 40 or (n1 - n0) / step > 60:
            return
        col = th["text"]
        mgrs = self.cfg["coords"] == "MGRS"

        def lab(v):
            km = int(round(v / 1000))
            return "%02d" % (km % 100) if mgrs else "%d" % km
        for e in range(int(e0), int(e1) + step, step):
            pts = [self.to_screen(*geo.from_utm(zone, north, e, n))
                   for n in range(int(n0), int(n1) + step, max(step, (int(n1) - int(n0)) // 12 or step))]
            if len(pts) > 1:
                pygame.draw.lines(self.screen, col, False, pts, 1)
                top = min(pts, key=lambda p: abs(p[1] - self.top_h - self.U(14)))
                if 0 < top[0] < self.W - self.U(30):
                    self.text(lab(e), "mono", 10, col, (top[0] + self.U(3), self.top_h + self.U(4)))
        for n in range(int(n0), int(n1) + step, step):
            pts = [self.to_screen(*geo.from_utm(zone, north, e, n))
                   for e in range(int(e0), int(e1) + step, max(step, (int(e1) - int(e0)) // 12 or step))]
            if len(pts) > 1:
                pygame.draw.lines(self.screen, col, False, pts, 1)
                left = min(pts, key=lambda p: abs(p[0] - self.U(4)))
                if self.top_h < left[1] < self.H - self.dock_h:
                    self.text(lab(n), "mono", 10, col, (self.U(4), left[1] - self.U(14)))

    # ---- map tools: measure and area --------------------------------------

    def start_tool(self, kind):
        self.tool = {"kind": kind, "pts": [], "mode": "tap"}
        self.screen_name = "map"
        self.sel_wpt = None
        self.say("TAP THE MAP TO ADD POINTS" if kind == "measure" else "TAP CORNERS, OR WALK IT")

    def tool_tap(self, pos):
        t = self.tool
        if t["kind"] == "area" and t["mode"] == "walk":
            return
        t["pts"].append(self.to_latlon(*pos))
        self.dirty = True

    def tool_fix(self, f):
        t = self.tool
        if t and t["kind"] == "area" and t["mode"] == "walk" and f.valid:
            if not t["pts"] or geo.distance(t["pts"][-1][0], t["pts"][-1][1], f.lat, f.lon) >= 5:
                t["pts"].append((f.lat, f.lon))

    def draw_tool_overlay(self):
        t = self.tool
        if not t or not t["pts"]:
            return
        th = self.th
        pts = [self.to_screen(*p) for p in t["pts"]]
        if t["kind"] == "area" and len(pts) >= 3:
            minx = min(p[0] for p in pts)
            miny = min(p[1] for p in pts)
            maxx = max(p[0] for p in pts)
            maxy = max(p[1] for p in pts)
            if maxx - minx < 20000 and maxy - miny < 20000:
                s = pygame.Surface((int(maxx - minx) + 2, int(maxy - miny) + 2), pygame.SRCALPHA)
                pygame.draw.polygon(s, th["route"] + (60,), [(x - minx, y - miny) for x, y in pts])
                self.screen.blit(s, (minx, miny))
            pygame.draw.lines(self.screen, th["route"], True, pts, 3)
        elif len(pts) >= 2:
            pygame.draw.lines(self.screen, th["bg"], False, pts, 6)
            pygame.draw.lines(self.screen, th["route"], False, pts, 3)
        for p in pts:
            pygame.draw.circle(self.screen, th["bg"], (int(p[0]), int(p[1])), self.U(7))
            pygame.draw.circle(self.screen, th["route"], (int(p[0]), int(p[1])), self.U(5))

    def draw_tool_card(self):
        th, U = self.th, self.U
        t = self.tool
        h = U(150)
        card = pygame.Rect(U(10), self.H - self.dock_h - U(10) - h, self.W - U(96), h)
        panel(self.screen, card, th, alpha=245)
        x0, y = card.left + U(16), card.top + U(12)
        pts = t["pts"]
        if t["kind"] == "measure":
            self.label("MEASURE", (x0, y), th["route"])
            total = perimeter(pts, closed=False)
            num, _, unit = geo.fmt_dist(total, self.metric).partition(" ")
            r = self.text(num if pts else "---", "num", 34, th["text"], (x0, y + U(16)))
            self.text(unit, "mono", 13, th["dim"], (r.right + U(6), r.bottom - U(9)), "bottomleft")
            if len(pts) >= 2:
                a, b = pts[-2], pts[-1]
                leg = "LEG %s · %03d° %s" % (geo.fmt_dist(geo.distance(a[0], a[1], b[0], b[1]), self.metric),
                                             round(geo.bearing(a[0], a[1], b[0], b[1])) % 360,
                                             geo.compass_point(geo.bearing(a[0], a[1], b[0], b[1])))
                self.label(leg, (card.right - U(16), y), th["text"], "topright", 12)
            elif not pts:
                self.label("TAP THE MAP", (card.right - U(16), y), th["dim"], "topright", 12)
            names = [("UNDO", self.tool_undo, None), ("CLEAR", self.tool_clear, None),
                     ("DONE", self.tool_done, None)]
        else:
            self.label("AREA · %s" % ("WALKING" if t["mode"] == "walk" else "TAP CORNERS"),
                       (x0, y), th["route"])
            a = polygon_area(pts)
            num, _, unit = fmt_area(a, self.metric).partition(" ")
            r = self.text(num if len(pts) >= 3 else "---", "num", 34, th["text"], (x0, y + U(16)))
            self.text(unit, "mono", 13, th["dim"], (r.right + U(6), r.bottom - U(9)), "bottomleft")
            self.label("PERIM %s · %d PTS" % (geo.fmt_dist(perimeter(pts), self.metric), len(pts)),
                       (card.right - U(16), y), th["text"], "topright", 12)
            names = [("TAP" if t["mode"] == "walk" else "WALK", self.tool_toggle_walk, None),
                     ("UNDO", self.tool_undo, None), ("SAVE", self.tool_save_area, None),
                     ("DONE", self.tool_done, None)]
        n = len(names)
        bw = (card.width - U(32) - (n - 1) * U(8)) / n
        by = card.bottom - U(12) - U(48)
        for i, (txt, cb, key) in enumerate(names):
            self.button((x0 + i * (bw + U(8)), by, bw, U(48)), cb, txt, key=key, alpha=255,
                        active=(txt == "TAP" and False))

    def tool_undo(self):
        if self.tool["pts"]:
            self.tool["pts"].pop()

    def tool_clear(self):
        self.tool["pts"] = []

    def tool_done(self):
        self.tool = None

    def tool_toggle_walk(self):
        t = self.tool
        t["mode"] = "tap" if t["mode"] == "walk" else "walk"
        if t["mode"] == "walk":
            self.act_follow()
            self.say("WALK THE BOUNDARY")

    def tool_save_area(self):
        pts = self.tool["pts"]
        if len(pts) < 3:
            self.say("NEED 3 OR MORE POINTS")
            return
        from .store import write_track_gpx
        name = time.strftime("AREA %Y-%m-%d %H%M")
        path = os.path.join(self.rec.dir, name.replace(" ", "_") + ".gpx")
        ring = [{"lat": a, "lon": b, "ele": None, "time": None} for a, b in pts + [pts[0]]]
        write_track_gpx(path, "%s %s" % (name, fmt_area(polygon_area(pts), self.metric)), ring)
        self.track_list = None
        self.say("SAVED %s" % fmt_area(polygon_area(pts), self.metric))

    # ---- trip computer ----------------------------------------------------

    # data fields: key -> (label, value function); the trip computer shows ten
    def trip_fields(self):
        t, m, f = self.trip, self.metric, self.fix

        def nav(i):
            if not (self.nav and f.valid):
                return "---"
            return self.nav_remaining()[i]

        def eta(i, clock):
            d = nav(i)
            if d == "---":
                return d
            v = f.speed if (f.speed or 0) > 0.5 else t.avg_moving
            if not v or v < 0.3:
                return "---"
            s = d / v
            if clock:
                return time.strftime("%H:%M", time.localtime(time.time() + s))
            return _dur(s)

        def sun(k):
            from . import astro
            lat, lon = (f.lat, f.lon) if f.valid else tuple(self.center)
            lt = time.localtime()
            mid = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
            key = (round(lat, 1), round(lon, 1), mid)
            if getattr(self, "_tf_sun_key", None) != key:
                self._tf_sun, self._tf_sun_key = astro.day_events(lat, lon, mid), key
            v = self._tf_sun.get(k)
            return time.strftime("%H:%M", time.localtime(v)) if v else "--:--"
        return {
            "odo": ("TRIP ODOMETER", lambda: geo.fmt_dist(t.odo, m)),
            "moving": ("MOVING TIME", lambda: _dur(t.moving_s)),
            "mavg": ("MOVING AVG", lambda: geo.fmt_speed(t.avg_moving, m)),
            "maxspd": ("MAX SPEED", lambda: geo.fmt_speed(t.max_speed, m)),
            "stopped": ("STOPPED", lambda: _dur(t.stopped_s)),
            "oavg": ("OVERALL AVG", lambda: geo.fmt_speed(t.avg_overall, m)),
            "ascent": ("TOTAL ASCENT", lambda: geo.fmt_alt(t.ascent, m)),
            "descent": ("TOTAL DESCENT", lambda: geo.fmt_alt(t.descent, m)),
            "elev": ("ELEVATION", lambda: geo.fmt_alt(self.best_ele(), m) if f.valid else "---"),
            "elmax": ("MAX ELEVATION", lambda: geo.fmt_alt(t.ele_max, m) if t.ele_max is not None else "---"),
            "elmin": ("MIN ELEVATION", lambda: geo.fmt_alt(t.ele_min, m) if t.ele_min is not None else "---"),
            "since": ("SINCE", lambda: time.strftime("%b %d %H:%M", time.localtime(t.start)).upper()),
            "speed": ("SPEED", lambda: geo.fmt_speed(f.speed, m) if f.valid else "---"),
            "heading": ("HEADING", lambda: ("%03d° %s" % (round(f.track) % 360, geo.compass_point(f.track)))
                        if f.valid and f.track is not None and (f.speed or 0) > 0.5 else "---"),
            "accuracy": ("GPS ACCURACY", lambda: ("±" + geo.fmt_alt(f.eph, m)) if f.valid and f.eph else "---"),
            "clock": ("TIME OF DAY", lambda: time.strftime("%H:%M")),
            "battery": ("BATTERY", lambda: ("%d %%" % self.battery()) if self.battery() is not None else "---"),
            "sunrise": ("SUNRISE", lambda: sun("sunrise")),
            "sunset": ("SUNSET", lambda: sun("sunset")),
            "todest": ("TO DESTINATION", lambda: geo.fmt_dist(nav(1), m) if nav(1) != "---" else "---"),
            "tonext": ("TO NEXT", lambda: geo.fmt_dist(nav(0), m) if nav(0) != "---" else "---"),
            "eta": ("ARRIVAL TIME", lambda: eta(1, True)),
            "ete": ("TIME TO DESTINATION", lambda: eta(1, False)),
            "track": ("TRACK LENGTH", lambda: geo.fmt_dist(self.rec.length, m) if self.rec.recording else "---"),
            "points": ("TRACK POINTS", lambda: str(len(self.rec.points)) if self.rec.recording else "---"),
        }

    TRIP_DEFAULT = ["odo", "moving", "mavg", "maxspd", "stopped", "oavg", "ascent", "descent", "elev", "since"]

    def trip_layout(self):
        keys = list(self.cfg.get("trip_fields") or self.TRIP_DEFAULT)
        keys = (keys + self.TRIP_DEFAULT)[:10]
        allf = self.trip_fields()
        return [k if k in allf else self.TRIP_DEFAULT[i] for i, k in enumerate(keys)]

    def draw_trip(self):
        th, U = self.th, self.U
        y = self.sheet("TRIP COMPUTER") + U(10)
        self.label("TAP A FIELD TO CHANGE IT", (U(24), y))
        y += U(22)
        allf = self.trip_fields()
        w = (self.W - U(24) * 2 - U(10)) / 2
        h = min(U(92), (self.H - y - U(90)) / 5 - U(10))
        for i, k in enumerate(self.trip_layout()):
            label, fn = allf[k]
            try:
                v = fn()
            except Exception:
                v = "---"
            r = pygame.Rect(U(24) + (i % 2) * (w + U(10)), y + (i // 2) * (h + U(10)), w, h)
            panel(self.screen, r, th, alpha=255, brackets=False)
            self.label(label, (r.left + U(14), r.top + U(12)))
            num, sp, unit = v.partition(" ")
            if k in ("since", "heading", "battery") or ":" in num:
                num, unit = v, ""
            size = 34 if len(num) <= 7 else 24
            rr = self.text(num, "num", size, th["text"], (r.left + U(14), r.top + U(32)))
            if unit:
                self.text(unit, "mono", 13, th["dim"], (rr.right + U(6), rr.bottom - U(9)), "bottomleft")
            self.hits.append((r, lambda i=i: self.pick_trip_field(i), None))
        y += 5 * (h + U(10)) + U(6)
        bw = (self.W - U(58)) / 2
        self.button((U(24), y, bw, U(56)), self.reset_trip, "RESET TRIP", key="!trip", alpha=255)
        self.button((U(34) + bw, y, bw, U(56)), self.reset_trip_layout, "DEFAULT FIELDS", key="!tripf",
                    alpha=255)

    def pick_trip_field(self, slot):
        self.tf_slot = slot
        self.screen_name = "tripfield"
        self.scroll = 0
        self.dirty = True

    def set_trip_field(self, key):
        keys = self.trip_layout()
        keys[self.tf_slot] = key
        self.cfg["trip_fields"] = keys
        self.cfg.save()
        self.screen_name = "trip"
        self.dirty = True

    def reset_trip_layout(self):
        self.cfg["trip_fields"] = list(self.TRIP_DEFAULT)
        self.cfg.save()
        self.dirty = True

    def draw_tripfield(self):
        th, U = self.th, self.U
        y0 = self.sheet("FIELD %d" % (self.tf_slot + 1))
        cur = self.trip_layout()[self.tf_slot]
        allf = self.trip_fields()
        items = list(allf.items())

        def row(it, r):
            k, (label, fn) = it
            on = k == cur
            if on:
                self.screen.fill(th["accent"], r.inflate(0, -2))
            self.text(label, "monob", 15, th["bg"] if on else th["text"], (r.left + U(24), r.centery), "midleft", 1.4)
            try:
                v = fn()
            except Exception:
                v = "---"
            self.text(v, "mono", 14, th["bg"] if on else th["dim"], (r.right - U(24), r.centery), "midright")
            self.hits.append((r.clip(pygame.Rect(0, y0, self.W, self.H)), lambda k=k: self.set_trip_field(k), None))
        self.list_rows(y0, items, U(60), row)

    def reset_trip(self):
        self.trip.reset()
        self.cfg["trip"] = self.trip.to_dict()
        self.cfg.save()

    def best_ele(self):
        f = self.fix
        return self.map_ele if self.map_ele is not None else f.alt

    # ---- sun & moon ---------------------------------------------------------

    def draw_sun(self):
        th, U = self.th, self.U
        y = self.sheet("SUN & MOON") + U(14)
        f = self.fix
        lat, lon = (f.lat, f.lon) if f.valid else tuple(self.center)
        day = getattr(self, "sun_day", 0)
        lt = time.localtime(time.time() + day * 86400)
        mid = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        key = (round(lat, 2), round(lon, 2), mid)
        if getattr(self, "_sun_key", None) != key:
            self._sun = astro.day_events(lat, lon, mid)
            self._sun_key = key
        e = self._sun
        # day selector
        bw = U(64)
        self.button((U(24), y, bw, U(48)), lambda: self._sun_shift(-1), ic="back", alpha=255)
        self.button((self.W - U(24) - bw, y, bw, U(48)), lambda: self._sun_shift(1), ic="fwd", alpha=255)
        title = "TODAY" if day == 0 else time.strftime("%a %b %d", lt).upper()
        self.text(title, "monob", 17, th["text"], (self.W / 2, y + U(24)), "center", 1.6)
        y += U(66)
        rows = [("SUNRISE", _hm(e["sunrise"]), "SUNSET", _hm(e["sunset"])),
                ("FIRST LIGHT", _hm(e["dawn"]), "LAST LIGHT", _hm(e["dusk"]))]
        dl = int(e["sunset"] - e["sunrise"]) % 86400 if e["sunrise"] and e["sunset"] else None
        rows.append(("DAYLIGHT", ("%d:%02d" % (dl // 3600, dl // 60 % 60)) if dl else "--",
                     "MOONRISE", _hm(e["moonrise"])))
        rows.append(("MOONSET", _hm(e["moonset"]), "", ""))
        w = (self.W - U(58)) / 2
        for a, av, b, bv in rows:
            for i, (k, v) in enumerate(((a, av), (b, bv))):
                if not k:
                    continue
                x = U(24) + i * (w + U(10))
                self.label(k, (x, y))
                self.text(v, "num", 34, th["text"], (x, y + U(16)))
            y += U(74)
        # moon phase picture
        illum, age, name = astro.moon_phase(mid + 12 * 3600)
        R = U(52)
        cx, cy = U(24) + R, y + R + U(8)
        pygame.draw.circle(self.screen, th["line"], (cx, cy), R)
        lit = th["text"]
        # draw the lit part: half disc + ellipse of width |cos| R
        k = math.cos(age * 2 * math.pi)        # 1 new, -1 full
        waxing = age < 0.5
        pts = []
        for i in range(0, 181, 6):
            a = math.radians(i - 90)
            pts.append((cx + (R if waxing else -R) * math.cos(a), cy + R * math.sin(a)))
        for i in range(180, -1, -6):
            a = math.radians(i - 90)
            pts.append((cx + (R if waxing else -R) * k * math.cos(a), cy + R * math.sin(a)))
        if illum > 0.01:
            pygame.draw.polygon(self.screen, lit, pts)
        pygame.draw.circle(self.screen, th["dim"], (cx, cy), R, 1)
        self.text(name, "monob", 16, th["text"], (cx + R + U(24), cy - U(18)), track=1.4)
        self.label("%d%% ILLUMINATED" % round(illum * 100), (cx + R + U(24), cy + U(10)), th["text"], size=13)
        self.label("%.4f %.4f" % (lat, lon), (U(24), self.H - U(30)))

    def _sun_shift(self, d):
        self.sun_day = getattr(self, "sun_day", 0) + d

    # ---- elevation profile -------------------------------------------------

    def open_profile(self, track):
        pts = track.points
        if len(pts) < 2:
            self.say("TRACK TOO SHORT")
            return
        dist, elev = [0.0], []
        for a, b in zip(pts, pts[1:]):
            dist.append(dist[-1] + geo.distance(a["lat"], a["lon"], b["lat"], b["lon"]))
        src = "GPS"
        for p in pts:
            e = self.tiles.elevation(p["lat"], p["lon"])
            if e is not None:
                src = "TERRAIN"
            elev.append(e if e is not None else p.get("ele"))
        if all(e is None for e in elev):
            self.say("NO ELEVATION DATA")
            return
        last = next(e for e in elev if e is not None)
        for i, e in enumerate(elev):
            if e is None:
                elev[i] = last
            last = elev[i]
        up = down = 0.0
        ref = elev[0]
        for e in elev:
            if e - ref >= 3:
                up += e - ref
                ref = e
            elif ref - e >= 3:
                down += ref - e
                ref = e
        self.profile = {"name": track.label(), "dist": dist, "elev": elev, "up": up,
                        "down": down, "src": src}
        self.screen_name = "profile"

    def draw_profile(self):
        th, U, m = self.th, self.U, self.metric
        pr = self.profile
        y0 = self.sheet("ELEVATION PROFILE")
        self.text(pr["name"], "sans", 22, th["text"], (U(24), y0 + U(14)))
        self.label("SOURCE: %s" % pr["src"], (self.W - U(24), y0 + U(22)), anchor="topright")
        stats = [("DISTANCE", geo.fmt_dist(pr["dist"][-1], m)), ("ASCENT", geo.fmt_alt(pr["up"], m)),
                 ("DESCENT", geo.fmt_alt(pr["down"], m)), ("HIGH", geo.fmt_alt(max(pr["elev"]), m)),
                 ("LOW", geo.fmt_alt(min(pr["elev"]), m))]
        w = (self.W - U(48)) / 3
        for i, (k, v) in enumerate(stats):
            x = U(24) + (i % 3) * w
            y = y0 + U(56) + (i // 3) * U(62)
            self.label(k, (x, y))
            num, _, unit = v.partition(" ")
            r = self.text(num, "num", 28, th["text"], (x, y + U(14)))
            self.text(unit, "mono", 12, th["dim"], (r.right + U(4), r.bottom - U(8)), "bottomleft")
        chart = pygame.Rect(U(64), y0 + U(200), self.W - U(88), self.H - y0 - U(260))
        pygame.draw.rect(self.screen, th["line"], chart, 1)
        d, e = pr["dist"], pr["elev"]
        unit = 1.0 if m else 0.3048
        lo, hi = min(e) / unit, max(e) / unit
        span = max(50.0, hi - lo)
        stepc = next((c for c in (10, 20, 50, 100, 200, 500, 1000, 2000) if span / c <= 6), 5000)
        lo = math.floor(lo / stepc) * stepc
        hi = lo + max(stepc * 2, math.ceil((hi - lo) / stepc) * stepc)
        for v in range(int(lo), int(hi) + 1, stepc):
            yy = chart.bottom - (v - lo) / (hi - lo) * chart.height
            pygame.draw.line(self.screen, th["line"], (chart.left, yy), (chart.right, yy))
            self.text("%d" % v, "mono", 11, th["dim"], (chart.left - U(6), yy), "midright")
        total = d[-1] or 1
        pts = [(chart.left + di / total * chart.width,
                chart.bottom - (ei / unit - lo) / (hi - lo) * chart.height) for di, ei in zip(d, e)]
        step = max(1, len(pts) // (chart.width or 1))
        pts = pts[::step] + [pts[-1]]
        fill = [(chart.left, chart.bottom)] + pts + [(chart.right, chart.bottom)]
        s = pygame.Surface(chart.size, pygame.SRCALPHA)
        pygame.draw.polygon(s, th["accent"] + (55,), [(x - chart.left, y - chart.top) for x, y in fill])
        self.screen.blit(s, chart.topleft)
        if len(pts) > 1:
            pygame.draw.lines(self.screen, th["accent"], False, pts, 2)
        self.label("FT" if not m else "M", (chart.left - U(6), chart.top - U(18)), anchor="topright")
        self.label("0", (chart.left, chart.bottom + U(6)))
        self.label(geo.fmt_dist(total, m), (chart.right, chart.bottom + U(6)), anchor="topright")

    # ---- find ----------------------------------------------------------------

    def open_find(self):
        self.find_q = getattr(self, "find_q", "")
        self.screen_name = "find"
        self.scroll = 0
        self._find_key = None
        self.kb_on = True
        self.kb_mode = "abc"
        pygame.key.start_text_input()

    def find_results(self):
        q = self.find_q.strip().lower()
        f = self.fix
        ref = (f.lat, f.lon) if f.valid else tuple(self.center)
        key = (q, round(ref[0], 3), round(ref[1], 3))
        if key == getattr(self, "_find_key", None):
            return self._find_res
        res = []
        for w in self.wpts.items:
            if not q or q in (w.get("name") or "").lower():
                res.append((w.get("name") or "", "WAYPOINT", w["lat"], w["lon"], w))
        if q and len(q) >= 2:
            for path in self.name_indexes():
                try:
                    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
                    for name, kind, lat, lon in db.execute(
                            "SELECT name, kind, lat, lon FROM names WHERE name LIKE ? LIMIT 400",
                            ("%" + q + "%",)):
                        res.append((name, (kind or "").upper().replace("_", " "), lat, lon, None))
                    db.close()
                except sqlite3.Error:
                    pass
        res.sort(key=lambda r: geo.distance(ref[0], ref[1], r[2], r[3]))
        self._find_key, self._find_res = key, res[:80]
        return self._find_res

    def name_indexes(self):
        out = []
        for d in self.args.maps:
            out += glob.glob(os.path.join(os.path.expanduser(d), "*.names.sqlite"))
        return out

    def draw_find(self):
        th, U = self.th, self.U
        y = self.sheet("FIND")
        field = pygame.Rect(U(24), y + U(14), self.W - U(48) - U(2 * 108) - U(16), U(56))
        pygame.draw.rect(self.screen, th["accent"], field, 2)
        q = self.find_q
        r = self.text(q.upper() if q else "TYPE A NAME", "sans", 24, th["text"] if q else th["dim"],
                      (field.left + U(12), field.centery), "midleft")
        if int(time.monotonic() * 2) % 2 and q:
            pygame.draw.line(self.screen, th["accent"], (r.right + U(3), field.top + U(12)),
                             (r.right + U(3), field.bottom - U(12)), 2)
        self.hits.append((field, self._kb_show, None))
        self.button((field.right + U(8), field.top, U(108), U(56)), self._kb_toggle,
                    "HIDE" if self.kb_on else "KEYS", alpha=255)
        self.button((field.right + U(124), field.top, U(108), U(56)), self._find_clear, "CLEAR", alpha=255)
        y0 = field.bottom + U(14)
        res = self.find_results()
        f = self.fix
        ref = (f.lat, f.lon) if f.valid else tuple(self.center)
        if not res:
            msg = "NO MATCHES" if q else "WAYPOINTS AND MAP NAMES"
            self.text(msg, "monob", 15, th["dim"], (self.W / 2, y0 + U(60)), "center", 1.5)
            if not self.name_indexes():
                self.text("NO NAME INDEX IN ~/Maps (n564-mapmaker names)", "mono", 11, th["dim"],
                          (self.W / 2, y0 + U(90)), "center", 1.1)
            return

        def row(it, rr):
            name, kind, lat, lon, w = it
            dd = geo.distance(ref[0], ref[1], lat, lon)
            b = geo.bearing(ref[0], ref[1], lat, lon)
            self.text(name, "sans", 21, th["text"], (rr.left + U(24), rr.top + U(10)))
            self.label(kind, (rr.left + U(24), rr.top + U(42)))
            self.text(geo.fmt_dist(dd, self.metric), "monob", 15, th["text"],
                      (rr.right - U(20), rr.top + U(12)), "topright")
            self.label("%03d° %s" % (round(b) % 360, geo.compass_point(b)),
                       (rr.right - U(20), rr.top + U(42)), anchor="topright")
            self.hits.append((rr.clip(pygame.Rect(0, y0, self.W, self.H)),
                              lambda it=it: self.pick_found(it), None))
        self.list_rows(y0, res, U(72), row, bottom=self.H - self.kb_height() if self.kb_on else None)

    def draw_find_keyboard(self):
        if self.kb_on:
            self.draw_keyboard()

    def _find_clear(self):
        self.find_q = ""

    def pick_found(self, it):
        name, kind, lat, lon, w = it
        pygame.key.stop_text_input()
        self.kb_on = False
        if w is not None:
            self.pick_wpt(w)
            return
        self.found = {"name": name, "kind": kind, "lat": lat, "lon": lon}
        self.screen_name = "map"
        self.center = [lat, lon]
        self.follow = False
        self.zoom = max(self.zoom, 14)

    def draw_found_card(self):
        th, U = self.th, self.U
        fd = self.found
        h = U(132)
        card = pygame.Rect(U(10), self.H - self.dock_h - U(10) - h, self.W - U(96), h)
        panel(self.screen, card, th, alpha=245)
        x0, y = card.left + U(16), card.top + U(12)
        self.label(fd["kind"] or "PLACE", (x0, y))
        self.text(fd["name"], "sans", 22, th["text"], (x0, y + U(14)))
        f = self.fix
        if f.valid:
            d = geo.distance(f.lat, f.lon, fd["lat"], fd["lon"])
            self.text(geo.fmt_dist(d, self.metric), "monob", 14, th["text"], (card.right - U(16), y), "topright")
        bw = (card.width - U(32) - 2 * U(8)) / 3
        by = card.bottom - U(12) - U(48)
        self.button((x0, by, bw, U(48)), lambda: self.goto_wpt(dict(fd)), "GO TO", alpha=255)
        self.button((x0 + bw + U(8), by, bw, U(48)), self._save_found, "SAVE", alpha=255)
        self.button((x0 + 2 * (bw + U(8)), by, bw, U(48)), self._close_found, "CLOSE", alpha=255)

    def _save_found(self):
        fd = self.found
        w = self.wpts.add(fd["lat"], fd["lon"], self.tiles.elevation(fd["lat"], fd["lon"]),
                          (fd["name"] or "")[:24].upper() or None)
        self.found = None
        self.sel_wpt = w
        self.say("SAVED %s" % w["name"])

    def _close_found(self):
        self.found = None

    # ---- project a waypoint -------------------------------------------------

    def open_project(self):
        self.proj = getattr(self, "proj", None) or {"from": "me", "brg": "", "dist": "",
                                                    "field": "brg", "unit": None}
        if self.proj["unit"] is None:
            self.proj["unit"] = "M" if self.metric else "FT"
        self.screen_name = "project"

    def draw_project(self):
        th, U = self.th, self.U
        p = self.proj
        y = self.sheet("PROJECT WAYPOINT") + U(14)
        self.label("FROM", (U(24), y))
        y += U(20)
        w = (self.W - U(54)) / 2
        self.button((U(24), y, w, U(50)), lambda: p.update({"from": "me"}), "MY POSITION",
                    active=p["from"] == "me", alpha=255)
        self.button((U(30) + w, y, w, U(50)), lambda: p.update({"from": "cross"}), "MAP CROSSHAIR",
                    active=p["from"] == "cross", alpha=255)
        y += U(66)
        units = ["M", "KM"] if self.metric else ["FT", "MI"]
        for key, title, suffix in (("brg", "BEARING (TRUE)", "°"), ("dist", "DISTANCE", p["unit"])):
            self.label(title, (U(24), y))
            r = pygame.Rect(U(24), y + U(20), self.W - U(48) - (U(150) if key == "dist" else 0), U(62))
            pygame.draw.rect(self.screen, th["accent"] if p["field"] == key else th["line"], r, 2)
            txt = (p[key] or "0") + " " + suffix
            self.text(txt, "num", 34, th["text"], (r.left + U(14), r.centery), "midleft")
            self.hits.append((r, lambda k=key: p.update({"field": k}), None))
            if key == "dist":
                for i, u in enumerate(units):
                    self.button((r.right + U(10) + i * U(72), r.top, U(66), U(62)),
                                lambda u=u: p.update({"unit": u}), u, active=p["unit"] == u, alpha=255)
            y += U(96)
        # keypad
        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", ".", "0", "DEL"]
        kw = (self.W - U(48) - 2 * U(10)) / 3
        kh = U(62)
        for i, k in enumerate(keys):
            r = (U(24) + (i % 3) * (kw + U(10)), y + (i // 3) * (kh + U(10)), kw, kh)
            self.button(r, lambda k=k: self._keypad(k), k, alpha=255)
        y += 4 * (kh + U(10)) + U(4)
        self.button((U(24), y, self.W - U(48), U(60)), self._do_project, "CREATE WAYPOINT", active=True)

    def _keypad(self, k):
        p = self.proj
        f = p["field"]
        if k == "DEL":
            p[f] = p[f][:-1]
        elif k == "." and ("." in p[f] or f == "brg"):
            return
        elif len(p[f]) < 9:
            p[f] += k

    def _do_project(self):
        p = self.proj
        try:
            brg = float(p["brg"] or 0) % 360
            dist = float(p["dist"] or 0)
        except ValueError:
            self.say("CHECK THE NUMBERS")
            return
        if dist <= 0:
            self.say("ENTER A DISTANCE")
            return
        mult = {"M": 1, "KM": 1000, "FT": geo.M_PER_FT, "MI": geo.M_PER_MI}[p["unit"]]
        if p["from"] == "me":
            if not self.fix.valid:
                self.say("NO GPS FIX · USE CROSSHAIR")
                return
            lat0, lon0 = self.fix.lat, self.fix.lon
        else:
            lat0, lon0 = self.center
        lat, lon = project(lat0, lon0, brg, dist * mult)
        w = self.wpts.add(lat, lon, self.tiles.elevation(lat, lon))
        self.pick_wpt(w)
        self.say("PROJECTED %s" % w["name"])

    # ---- waypoint averaging -------------------------------------------------

    def start_average(self, w):
        if not self.fix.valid:
            self.say("NEEDS A GPS FIX")
            return
        self.avg = Averager(w)
        self.act_follow()

    def finish_average(self, save):
        a, self.avg = self.avg, None
        if save and a:
            r = a.result()
            if r:
                lat, lon, alt, err, n = r
                w = a.target
                w["lat"], w["lon"] = lat, lon
                e = self.tiles.elevation(lat, lon)
                w["ele"] = e if e is not None else alt
                self.wpts.save()
                self.say("AVERAGED %d FIXES · ±%s" % (n, geo.fmt_dist(max(err, 0.3), self.metric)))


# ---- on-screen keyboard ------------------------------------------------------
# sway's own keyboard can't show over a fullscreen app, so Navigator draws one.

KB_ROWS = {"abc": ["QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM"],
           "123": ["1234567890", "-'./&#():", "@!?,+_*"]}


class _Keyboard:
    def kb_height(self):
        return self.U(4 * 60 + 5 * 8)

    def _kb_show(self):
        self.kb_on = True

    def _kb_toggle(self):
        self.kb_on = not getattr(self, "kb_on", False)

    def kb_type(self, ch):
        if self.edit is not None:
            if len(self.edit["text"]) < 24:
                self.edit["text"] += ch
        elif self.screen_name == "find":
            if len(self.find_q) < 32:
                self.find_q += ch
            self.scroll = 0

    def kb_del(self):
        if self.edit is not None:
            self.edit["text"] = self.edit["text"][:-1]
        elif self.screen_name == "find":
            self.find_q = self.find_q[:-1]
            self.scroll = 0

    def kb_done(self):
        if self.edit is not None:
            self.finish_rename(True)
        else:
            self.kb_on = False

    def _kb_mode(self):
        self.kb_mode = "123" if getattr(self, "kb_mode", "abc") == "abc" else "abc"

    def draw_keyboard(self):
        th, U = self.th, self.U
        mode = getattr(self, "kb_mode", "abc")
        h = self.kb_height()
        top = self.H - h
        self.screen.fill(th["bg"], (0, top, self.W, h))
        pygame.draw.line(self.screen, th["line"], (0, top), (self.W, top))
        pad, gap, kh = U(8), U(6), U(60)
        kw = (self.W - 2 * pad - 9 * gap) / 10.0
        y = top + U(8)
        for i, row in enumerate(KB_ROWS[mode]):
            extra = 1 if i == 2 else 0
            width = (len(row) + 1.5 * extra) * kw + (len(row) - 1 + extra) * gap
            x = (self.W - width) / 2
            for ch in row:
                self.button((x, y, kw, kh), lambda c=ch: self.kb_type(c), ch, alpha=255)
                x += kw + gap
            if extra:
                self.button((x, y, kw * 1.5, kh), self.kb_del, "DEL", alpha=255)
            y += kh + U(8)
        w1 = kw * 1.5 + gap
        wd = kw * 2.5 + gap
        ws = self.W - 2 * pad - w1 - wd - 2 * gap
        self.button((pad, y, w1, kh), self._kb_mode, "123" if mode == "abc" else "ABC", alpha=255)
        self.button((pad + w1 + gap, y, ws, kh), lambda: self.kb_type(" "), "SPACE", alpha=255)
        self.button((self.W - pad - wd, y, wd, kh), self.kb_done,
                    "SAVE" if self.edit is not None else "DONE", active=True)


for _k, _v in vars(_Keyboard).items():
    if callable(_v):
        setattr(Features, _k, _v)
