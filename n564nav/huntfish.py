# SPDX-License-Identifier: GPL-3.0-or-later
"""MENU › HUNT & FISH: solunar periods, the times fish and game tend to feed.

Major periods (2 h) are centred on the moon's upper and lower transits (moon
overhead and underfoot), minor periods (1 h) on moonrise and moonset. The day
rating follows the moon phase (best near new and full moon) and goes up when
a period falls within an hour of sunrise or sunset.
"""
import time

import pygame

from . import astro
from .ui import panel

MAJOR_S = 3600          # half length of a major period
MINOR_S = 1800
RATINGS = ["POOR", "FAIR", "GOOD", "EXCELLENT"]


def transits(lat, lon, t0, t1, step=900):
    """[(time, 'upper'|'lower')]: the moon's highest and lowest points."""
    out = []
    f = lambda t: astro.altitude("moon", t, lat, lon)
    ts = [t0 + i * step for i in range(int((t1 - t0) / step) + 2)]
    alts = [f(t) for t in ts]
    for i in range(1, len(ts) - 1):
        a, b, c = alts[i - 1], alts[i], alts[i + 1]
        kind = "upper" if b >= a and b > c else ("lower" if b <= a and b < c else None)
        if not kind:
            continue
        lo, hi = ts[i - 1], ts[i + 1]
        sign = 1 if kind == "upper" else -1
        for _ in range(30):                      # golden-section search for the extremum
            m1 = lo + (hi - lo) * 0.382
            m2 = lo + (hi - lo) * 0.618
            if sign * f(m1) > sign * f(m2):
                hi = m2
            else:
                lo = m1
        t = (lo + hi) / 2
        if t0 <= t < t1:
            out.append((t, kind))
    return out


def solunar(lat, lon, mid):
    """Periods and rating for the local day starting at `mid` (epoch)."""
    ev = astro.day_events(lat, lon, mid)
    periods = []
    for t, kind in transits(lat, lon, mid, mid + 86400):
        periods.append(("major", t - MAJOR_S, t + MAJOR_S, "MOON OVERHEAD" if kind == "upper" else "MOON UNDERFOOT"))
    for k, label in (("moonrise", "MOONRISE"), ("moonset", "MOONSET")):
        if ev.get(k):
            periods.append(("minor", ev[k] - MINOR_S, ev[k] + MINOR_S, label))
    periods.sort(key=lambda p: p[1])
    illum, age, phase = astro.moon_phase(mid + 43200)
    # days from the nearest new or full moon (synodic month 29.53 d)
    days = min(age, abs(age - 0.5), 1 - age) * 29.53
    score = 3 if days <= 1.5 else 2 if days <= 3.5 else 0 if abs(abs(age - 0.5) - 0.25) * 29.53 <= 1.5 else 1
    near = []
    for p in periods:
        for k in ("sunrise", "sunset"):
            s = ev.get(k)
            if s and p[1] - 3600 <= s <= p[2] + 3600:
                near.append((p, k))
    if near:
        score = min(3, score + 1)
    return {"events": ev, "periods": periods, "score": score, "phase": phase, "illum": illum,
            "near": near}


def _hm(t):
    return time.strftime("%H:%M", time.localtime(t)) if t else "--:--"


class HuntMixin:
    def open_hunt(self):
        self.hunt_day = 0
        self.open_screen("hunt")

    def _hunt_shift(self, d):
        self.hunt_day = getattr(self, "hunt_day", 0) + d
        self.dirty = True

    def draw_hunt(self):
        th, U = self.th, self.U
        y = self.sheet("HUNT & FISH") + U(14)
        f = self.fix
        lat, lon = (f.lat, f.lon) if f.valid else tuple(self.center)
        day = getattr(self, "hunt_day", 0)
        lt = time.localtime(time.time() + day * 86400)
        mid = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        key = (round(lat, 2), round(lon, 2), mid)
        if getattr(self, "_hunt_key", None) != key:
            self._hunt = solunar(lat, lon, mid)
            self._hunt_key = key
        sd = self._hunt
        bw = U(64)
        self.button((U(24), y, bw, U(48)), lambda: self._hunt_shift(-1), ic="back", alpha=255)
        self.button((self.W - U(24) - bw, y, bw, U(48)), lambda: self._hunt_shift(1), ic="fwd", alpha=255)
        self.text("TODAY" if day == 0 else time.strftime("%a %b %d", lt).upper(), "monob", 17, th["text"],
                  (self.W / 2, y + U(24)), "center", 1.6)
        y += U(64)
        # rating
        r = pygame.Rect(U(24), y, self.W - U(48), U(76))
        panel(self.screen, r, th, alpha=255, brackets=False)
        self.label("DAY RATING", (r.left + U(14), r.top + U(12)))
        sc = sd["score"]
        col = th["accent"] if sc >= 2 else (th["text"] if sc == 1 else th["dim"])
        self.text(RATINGS[sc], "monob", 22, col, (r.left + U(14), r.top + U(34)), track=1.6)
        for i in range(4):
            br = pygame.Rect(r.right - U(14) - (4 - i) * U(26), r.bottom - U(16) - U(10 + i * 9), U(18), U(10 + i * 9))
            self.screen.fill(col if i <= sc else th["line"], br)
        self.label("%s · %d%%" % (sd["phase"], round(sd["illum"] * 100)), (r.left + U(150), r.top + U(12)))
        y = r.bottom + U(14)
        # 24 h timeline
        self.label("24 HOURS · MAJOR FILLED · MINOR OUTLINED · NIGHT SHADED", (U(24), y))
        y += U(20)
        tl = pygame.Rect(U(24), y, self.W - U(48), U(54))
        self.screen.fill(th["panel"], tl)
        ev = sd["events"]
        x_of = lambda t: tl.left + (t - mid) / 86400 * tl.width
        night = (40, 40, 60) if th["bg"][0] < 128 else (200, 200, 215)
        if "night" not in sd:                       # sun below the horizon, in 15 min steps
            sd["night"] = [astro.altitude("sun", mid + i * 900 + 450, lat, lon) < -0.833 for i in range(96)]
        for i, dark in enumerate(sd["night"]):
            if dark:
                pygame.draw.rect(self.screen, night, (tl.left + tl.width * i / 96, tl.top,
                                                      tl.width / 96 + 1, tl.height))
        for kind, a, b, _ in sd["periods"]:
            xa, xb = max(tl.left, x_of(a)), min(tl.right, x_of(b))
            if xb <= xa:
                continue
            rr = pygame.Rect(xa, tl.top + (U(8) if kind == "major" else U(18)), xb - xa,
                             tl.height - (U(16) if kind == "major" else U(36)))
            if kind == "major":
                self.screen.fill(th["accent"], rr)
            else:
                pygame.draw.rect(self.screen, th["accent"], rr, 2)
        if day == 0:
            xn = x_of(time.time())
            pygame.draw.line(self.screen, th["alert"], (xn, tl.top - U(4)), (xn, tl.bottom + U(4)), 2)
        for h in range(0, 25, 6):
            self.label("%02d" % (h % 24), (tl.left + tl.width * h / 24, tl.bottom + U(4)), anchor="midtop")
        y = tl.bottom + U(30)
        # periods
        near = {id(p) for p, _ in sd["near"]}
        for p in sd["periods"]:
            kind, a, b, why = p
            rr = pygame.Rect(U(24), y, self.W - U(48), U(54))
            panel(self.screen, rr, th, alpha=255, brackets=False)
            self.text("MAJOR" if kind == "major" else "MINOR", "monob", 14,
                      th["accent"] if kind == "major" else th["text"], (rr.left + U(14), rr.centery), "midleft", 1.4)
            self.text("%s – %s" % (_hm(a), _hm(b)), "num", 24, th["text"], (rr.left + U(110), rr.centery), "midleft")
            self.label(why + (" · NEAR SUN" if id(p) in near else ""), (rr.right - U(12), rr.centery - U(7)),
                       th["accent"] if id(p) in near else None, "topright")
            y += U(60)
        y += U(6)
        self.label("SUNRISE %s · SUNSET %s · MOONRISE %s · MOONSET %s" % (
            _hm(ev.get("sunrise")), _hm(ev.get("sunset")), _hm(ev.get("moonrise")), _hm(ev.get("moonset"))),
            (U(24), y))
        self.label("%.4f %.4f" % (lat, lon), (U(24), self.H - U(30)))
