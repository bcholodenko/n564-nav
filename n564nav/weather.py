# SPDX-License-Identifier: GPL-3.0-or-later
"""MENU › WEATHER: forecast for here, the map centre or the destination.

Fetched over Wi-Fi from Open-Meteo (no key; metric, converted for display)
and kept in ~/Navigator/weather.json, so the last forecast for each place
stays readable offline, with its age shown.
"""
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pygame

from . import geo, store
from .ui import panel

URL = "https://api.open-meteo.com/v1/forecast"
CACHE = os.path.join(store.ROOT, "weather.json")
UA = "n564-nav (offline handheld GPS)"
KEEP = 8                    # forecasts kept for different places
REUSE_KM = 3.0              # a cached forecast this close counts for "here"
STALE_S = 3 * 3600

WMO = {0: "CLEAR", 1: "MOSTLY CLEAR", 2: "PARTLY CLOUDY", 3: "OVERCAST", 45: "FOG", 48: "FREEZING FOG",
       51: "LIGHT DRIZZLE", 53: "DRIZZLE", 55: "HEAVY DRIZZLE", 56: "FREEZING DRIZZLE",
       57: "FREEZING DRIZZLE", 61: "LIGHT RAIN", 63: "RAIN", 65: "HEAVY RAIN", 66: "FREEZING RAIN",
       67: "FREEZING RAIN", 71: "LIGHT SNOW", 73: "SNOW", 75: "HEAVY SNOW", 77: "SNOW GRAINS",
       80: "SHOWERS", 81: "SHOWERS", 82: "HEAVY SHOWERS", 85: "SNOW SHOWERS", 86: "SNOW SHOWERS",
       95: "THUNDERSTORMS", 96: "STORMS, HAIL", 99: "STORMS, HAIL"}


def fetch(lat, lon, timeout=20):
    q = {"latitude": "%.4f" % lat, "longitude": "%.4f" % lon, "timezone": "auto", "forecast_days": 7,
         "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,"
                    "weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m,pressure_msl",
         "hourly": "temperature_2m,precipitation_probability,precipitation,weather_code,"
                   "wind_speed_10m,wind_gusts_10m",
         "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                  "precipitation_probability_max,wind_speed_10m_max,wind_gusts_10m_max,sunrise,sunset"}
    req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(q), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    if "current" not in d:
        raise ValueError(d.get("reason") or "unexpected answer")
    d["fetched"] = time.time()
    d["lat"], d["lon"] = lat, lon
    return d


def load_cache():
    try:
        with open(CACHE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_cache(items):
    try:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        store._atomic_write(CACHE, json.dumps(items[:KEEP]))
    except OSError:
        pass


def nearest_cached(items, lat, lon):
    best = None
    for d in items:
        km = geo.distance(lat, lon, d["lat"], d["lon"]) / 1000
        if km <= REUSE_KM and (best is None or d["fetched"] > best["fetched"]):
            best = d
    return best


# ---- units -----------------------------------------------------------------

def temp(c, metric):
    if c is None:
        return "--"
    return "%d°" % round(c if metric else c * 9 / 5 + 32)


def wind(kmh, metric):
    if kmh is None:
        return "--"
    return "%d KM/H" % round(kmh) if metric else "%d MPH" % round(kmh / 1.609344)


def rain(mm, metric):
    if mm is None:
        return "--"
    return ("%.1f MM" % mm) if metric else ("%.2f IN" % (mm / 25.4))


def ago(t):
    s = max(0, time.time() - t)
    if s < 90:
        return "JUST NOW"
    if s < 5400:
        return "%d MIN AGO" % (s / 60)
    if s < 172800:
        return "%d H AGO" % (s / 3600)
    return "%d DAYS AGO" % (s / 86400)


# ---- icons -----------------------------------------------------------------

def wx_icon(dst, code, cx, cy, s, color, accent):
    """Small weather pictures; s = half size."""
    w = max(2, int(s / 7))
    code = code or 0

    def cloud(x, y, k, col):
        for dx, dy, r in ((-0.45, 0.1, 0.38), (0.05, -0.18, 0.5), (0.5, 0.12, 0.34)):
            pygame.draw.circle(dst, col, (int(x + dx * k), int(y + dy * k)), int(r * k), w)
        pygame.draw.line(dst, col, (int(x - 0.8 * k), int(y + 0.46 * k)), (int(x + 0.82 * k), int(y + 0.46 * k)), w)

    if code <= 1:
        pygame.draw.circle(dst, accent, (cx, cy), int(s * 0.42), w)
        for i in range(8):
            a = i * math.pi / 4
            pygame.draw.line(dst, accent, (cx + math.cos(a) * s * 0.62, cy + math.sin(a) * s * 0.62),
                             (cx + math.cos(a) * s * 0.9, cy + math.sin(a) * s * 0.9), w)
        return
    if code == 2:
        pygame.draw.circle(dst, accent, (int(cx + s * 0.3), int(cy - s * 0.35)), int(s * 0.35), w)
    if code in (45, 48):
        for i, dy in enumerate((-0.4, 0, 0.4)):
            pygame.draw.line(dst, color, (int(cx - s * (0.8 - i * 0.1)), int(cy + dy * s)),
                             (int(cx + s * (0.8 - i * 0.15)), int(cy + dy * s)), w)
        return
    cloud(cx, cy - s * 0.15, s * 0.95, color)
    if code >= 95:
        pygame.draw.lines(dst, accent, False, [(cx + s * 0.1, cy + s * 0.35), (cx - s * 0.15, cy + s * 0.7),
                                               (cx + s * 0.12, cy + s * 0.7), (cx - s * 0.1, cy + s)], w)
    elif code in (71, 73, 75, 77, 85, 86):
        for dx in (-0.45, 0, 0.45):
            pygame.draw.circle(dst, color, (int(cx + dx * s), int(cy + s * 0.72)), max(2, int(s * 0.09)))
    elif code >= 51:
        for dx in (-0.45, 0, 0.45):
            pygame.draw.line(dst, accent, (int(cx + dx * s), int(cy + s * 0.5)),
                             (int(cx + (dx - 0.15) * s), int(cy + s * 0.9)), w)


# ---- screen ----------------------------------------------------------------

class WeatherMixin:
    def open_weather(self):
        self.wx_place = getattr(self, "wx_place", "here")
        self.wx_err = None
        self.wx_items = load_cache()
        self.open_screen("weather")
        self.wx_refresh(force=False)

    def wx_point(self):
        """(lat, lon, label) for the chosen place."""
        f = self.fix
        if self.wx_place == "dest" and self.nav:
            lat, lon, name = self.nav_target()
            return lat, lon, (name or "DESTINATION").upper()
        if self.wx_place == "map" or not f.valid:
            return self.center[0], self.center[1], "MAP CENTRE" if self.wx_place == "map" else "LAST MAP POSITION"
        return f.lat, f.lon, "HERE"

    def wx_current(self):
        lat, lon, _ = self.wx_point()
        return nearest_cached(getattr(self, "wx_items", []), lat, lon)

    def wx_set_place(self, v):
        self.wx_place = v
        self.wx_err = None
        self.wx_refresh(force=False)
        self.dirty = True

    def wx_refresh(self, force=True):
        if getattr(self, "wx_busy", False):
            return
        lat, lon, _ = self.wx_point()
        have = self.wx_current()
        if have and not force and time.time() - have["fetched"] < STALE_S:
            return
        self.wx_busy = True
        self.wx_err = None

        def work():
            try:
                d = fetch(lat, lon)
                d["place"] = self.wx_place_name(lat, lon)
                items = [x for x in load_cache()
                         if geo.distance(lat, lon, x["lat"], x["lon"]) / 1000 > REUSE_KM]
                items.insert(0, d)
                save_cache(items)
                self.wx_items = items[:KEEP]
            except (urllib.error.URLError, OSError, ValueError) as e:
                reason = getattr(e, "reason", None) or e
                self.wx_err = "NO INTERNET" if isinstance(reason, (OSError, TimeoutError)) or \
                    "Name or service" in str(reason) or "timed out" in str(reason) else str(reason)[:60].upper()
            finally:
                self.wx_busy = False
                self.dirty = True
        if getattr(self.args, "screenshot", None):
            work()
        else:
            threading.Thread(target=work, daemon=True).start()
        self.dirty = True

    def wx_place_name(self, lat, lon):
        """Nearest town or village from the map's name index (offline)."""
        import sqlite3
        best = None
        d = 0.25
        for path in self.name_indexes():
            try:
                db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
                rows = db.execute("SELECT name, kind, lat, lon FROM names WHERE lat BETWEEN ? AND ? "
                                  "AND lon BETWEEN ? AND ? AND kind IN ('locality','city','town','village',"
                                  "'hamlet','neighbourhood','suburb')", (lat - d, lat + d, lon - d, lon + d)).fetchall()
                db.close()
            except sqlite3.Error:
                continue
            for name, kind, a, b in rows:
                km = geo.distance(lat, lon, a, b)
                if best is None or km < best[0]:
                    best = (km, name)
        return best[1] if best else None

    def draw_weather(self):
        th, U, m = self.th, self.U, self.metric
        y0 = self.sheet("WEATHER")
        # where
        opts = [("here", "HERE"), ("map", "MAP CENTRE")] + ([("dest", "DESTINATION")] if self.nav else [])
        if self.wx_place == "dest" and not self.nav:
            self.wx_place = "here"
        y = y0 + U(12)
        n = len(opts)
        bw = (self.W - U(48) - (n - 1) * U(6)) / n
        for i, (v, t) in enumerate(opts):
            self.button((U(24) + i * (bw + U(6)), y, bw, U(48)), lambda v=v: self.wx_set_place(v), t,
                        active=v == self.wx_place, alpha=255)
        y += U(60)
        d = self.wx_current()
        lat, lon, label = self.wx_point()
        busy = getattr(self, "wx_busy", False)
        # status line
        if d:
            stale = time.time() - d["fetched"] > STALE_S
            st = "%s%s · UPDATED %s%s" % (label, (" · " + d["place"].upper()) if d.get("place") else "",
                                          ago(d["fetched"]), " · OLD" if stale else "")
        else:
            st = label + " · " + ("FETCHING…" if busy else "NO FORECAST SAVED FOR THIS PLACE")
        self.label(st, (U(24), y), th["warn"] if d and time.time() - d["fetched"] > STALE_S else th["dim"])
        rb = pygame.Rect(self.W - U(24) - U(120), y - U(10), U(120), U(40))
        self.button(rb, self.wx_refresh, "UPDATING" if busy else "UPDATE", alpha=255)
        y += U(36)
        if getattr(self, "wx_err", None):
            self.label(self.wx_err + (" · SHOWING THE SAVED FORECAST" if d else
                                      " · CONNECT TO WI-FI AND TAP UPDATE"), (U(24), y), th["alert"])
            y += U(24)
        if not d:
            return
        area_top = y
        y -= self.scroll
        clip = self.screen.get_clip()
        self.screen.set_clip(pygame.Rect(0, area_top, self.W, self.H - area_top))
        c = d["current"]
        # now
        r = pygame.Rect(U(24), y, self.W - U(48), U(130))
        panel(self.screen, r, th, alpha=255, brackets=False)
        wx_icon(self.screen, c.get("weather_code"), r.left + U(60), r.centery, U(40), th["text"], th["accent"])
        tr = self.text(temp(c.get("temperature_2m"), m), "num", 56, th["text"], (r.left + U(120), r.top + U(14)))
        self.text(WMO.get(c.get("weather_code"), "?"), "monob", 15, th["text"], (tr.right + U(14), r.top + U(22)), track=1.4)
        self.label("FEELS %s · HUMIDITY %s%%" % (temp(c.get("apparent_temperature"), m),
                                                 c.get("relative_humidity_2m", "--")),
                   (tr.right + U(14), r.top + U(48)))
        gust = c.get("wind_gusts_10m")
        self.label("WIND %s %s%s" % (geo.compass_point(c.get("wind_direction_10m") or 0),
                                      wind(c.get("wind_speed_10m"), m),
                                      (" · GUSTS " + wind(gust, m)) if gust else ""),
                   (r.left + U(120), r.top + U(84)), th["warn"] if (gust or 0) >= 50 else None)
        if c.get("pressure_msl"):
            self.label("PRESSURE %d HPA" % round(c["pressure_msl"]), (r.left + U(120), r.top + U(104)))
        y = r.bottom + U(14)
        # warnings for the next 48 h
        h = d.get("hourly", {})
        times = h.get("time", [])
        now_i = 0
        nowiso = time.strftime("%Y-%m-%dT%H:00", time.gmtime(time.time() + (d.get("utc_offset_seconds") or 0)))
        for i, t in enumerate(times):
            if t >= nowiso:
                now_i = i
                break
        warn = []
        for i in range(now_i, min(len(times), now_i + 48)):
            code = (h.get("weather_code") or [0])[i] or 0
            g = (h.get("wind_gusts_10m") or [0])[i] or 0
            if code >= 95:
                warn.append("THUNDERSTORMS " + _when(times[i], times[now_i]))
                break
        gmax = max(((h.get("wind_gusts_10m") or [0])[now_i:now_i + 48] or [0]), key=lambda v: v or 0) or 0
        if gmax >= 60:
            warn.append("GUSTS TO %s" % wind(gmax, m))
        if warn:
            wr = pygame.Rect(U(24), y, self.W - U(48), U(40))
            pygame.draw.rect(self.screen, th["warn"], wr, 2)
            self.text(" · ".join(warn), "monob", 13, th["warn"], wr.center, "center", 1.2)
            y = wr.bottom + U(14)
        # next 24 h chart
        self.label("NEXT 24 HOURS · TEMPERATURE AND CHANCE OF RAIN", (U(24), y))
        y += U(20)
        cr = pygame.Rect(U(24), y, self.W - U(48), U(130))
        panel(self.screen, cr, th, alpha=255, brackets=False)
        idx = list(range(now_i, min(len(times), now_i + 24)))
        if idx:
            temps = [(h.get("temperature_2m") or [None])[i] for i in idx]
            pops = [(h.get("precipitation_probability") or [0])[i] or 0 for i in idx]
            vals = [t for t in temps if t is not None] or [0]
            lo, hi = min(vals), max(vals)
            span = max(1.0, hi - lo)
            inner = cr.inflate(-U(24), -U(44))
            inner.top = cr.top + U(14)
            step = inner.width / max(1, len(idx) - 1)
            bw2 = max(2, int(step * 0.6))
            for k, p in enumerate(pops):
                if p:
                    bh = int(inner.height * p / 100)
                    pygame.draw.rect(self.screen, th["line"], (int(inner.left + k * step - bw2 / 2), inner.bottom - bh, bw2, bh))
            pts = [(inner.left + k * step, inner.bottom - (t - lo) / span * inner.height)
                   for k, t in enumerate(temps) if t is not None]
            if len(pts) > 1:
                pygame.draw.lines(self.screen, th["accent"], False, pts, max(2, U(3)))
            self.label(temp(hi, m), (cr.left + U(8), cr.top + U(4)), th["text"])
            self.label(temp(lo, m), (cr.left + U(8), inner.bottom - U(14)), th["text"])
            for k in range(0, len(idx), 6):
                self.label(times[idx[k]][11:13] + "H", (inner.left + k * step, cr.bottom - U(20)), anchor="midtop")
        y = cr.bottom + U(16)
        # 7 days
        dd = d.get("daily", {})
        self.label("7 DAYS", (U(24), y))
        y += U(20)
        for i, day in enumerate(dd.get("time", [])[:7]):
            rr = pygame.Rect(U(24), y, self.W - U(48), U(58))
            panel(self.screen, rr, th, alpha=255, brackets=False)
            name = "TODAY" if i == 0 else time.strftime("%a %d", time.strptime(day, "%Y-%m-%d")).upper()
            self.text(name, "monob", 14, th["text"], (rr.left + U(12), rr.centery), "midleft", 1.2)
            code = (dd.get("weather_code") or [0])[i]
            wx_icon(self.screen, code, rr.left + U(112), rr.centery, U(17), th["text"], th["accent"])
            self.text("%s / %s" % (temp((dd.get("temperature_2m_max") or [None])[i], m),
                                   temp((dd.get("temperature_2m_min") or [None])[i], m)),
                      "num", 22, th["text"], (rr.left + U(146), rr.centery), "midleft")
            pop = (dd.get("precipitation_probability_max") or [None])[i]
            pr = (dd.get("precipitation_sum") or [None])[i]
            g = (dd.get("wind_gusts_10m_max") or [None])[i]
            self.label("%s%%  %s" % (pop if pop is not None else "--", rain(pr, m) if pr else ""),
                       (rr.right - U(12), rr.top + U(10)), th["text"] if (pop or 0) >= 50 else None, "topright")
            self.label("GUSTS " + wind(g, m), (rr.right - U(12), rr.bottom - U(24)),
                       th["warn"] if (g or 0) >= 60 else None, "topright")
            y += U(64)
        self.label("FORECAST: OPEN-METEO.COM (CC BY 4.0)", (U(24), y + U(6)))
        self.wx_content_h = y + U(40) + self.scroll - area_top
        self.screen.set_clip(clip)
        self.scroll = max(0, min(self.scroll, max(0, self.wx_content_h - (self.H - area_top))))


def _when(t, now):
    day = "TODAY" if t[:10] == now[:10] else time.strftime("%a", time.strptime(t[:10], "%Y-%m-%d")).upper()
    return "%s %sH" % (day, t[11:13])
