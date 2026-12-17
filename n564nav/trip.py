# SPDX-License-Identifier: GPL-3.0-or-later
"""Trip computer, waypoint averaging and area maths."""
import math
import time

from .geo import EARTH_R, distance

MOVING_MPS = 0.6        # slower than this counts as stopped
CLIMB_HYST_M = 3.0      # ignore elevation wiggles smaller than this


class Trip:
    FIELDS = ("odo", "moving_s", "stopped_s", "max_speed", "ascent", "descent",
              "start", "ele_ref", "ele_max", "ele_min")

    def __init__(self, saved=None):
        self.reset()
        if saved:
            for k in self.FIELDS:
                if k in saved:
                    setattr(self, k, saved[k])

    def reset(self):
        self.odo = 0.0
        self.moving_s = 0.0
        self.stopped_s = 0.0
        self.max_speed = 0.0
        self.ascent = 0.0
        self.descent = 0.0
        self.start = time.time()
        self.ele_ref = None
        self.ele_max = self.ele_min = None
        self._last = None

    def to_dict(self):
        return {k: getattr(self, k) for k in self.FIELDS}

    def update(self, fix, ele):
        """Feed every new fix; `ele` is the best elevation (terrain or GPS)."""
        if not fix.valid or (fix.eph is not None and fix.eph > 30):
            return
        now = fix.time or time.time()
        if self._last is not None:
            lat, lon, t = self._last
            dt = now - t
            if 0 < dt < 30:
                d = distance(lat, lon, fix.lat, fix.lon)
                speed = fix.speed if fix.speed is not None else d / dt
                if speed >= MOVING_MPS:
                    self.moving_s += dt
                    self.odo += d
                    self.max_speed = max(self.max_speed, speed)
                else:
                    self.stopped_s += dt
        self._last = (fix.lat, fix.lon, now)
        if ele is not None:
            self.ele_max = ele if self.ele_max is None else max(self.ele_max, ele)
            self.ele_min = ele if self.ele_min is None else min(self.ele_min, ele)
            if self.ele_ref is None:
                self.ele_ref = ele
            elif ele - self.ele_ref >= CLIMB_HYST_M:
                self.ascent += ele - self.ele_ref
                self.ele_ref = ele
            elif self.ele_ref - ele >= CLIMB_HYST_M:
                self.descent += self.ele_ref - ele
                self.ele_ref = ele

    @property
    def avg_moving(self):
        return self.odo / self.moving_s if self.moving_s > 1 else 0.0

    @property
    def avg_overall(self):
        t = self.moving_s + self.stopped_s
        return self.odo / t if t > 1 else 0.0


class Averager:
    """Average many fixes into one precise waypoint position."""

    def __init__(self, target):
        self.target = target
        self.samples = []
        self.started = time.time()
        self._last_t = None

    def add(self, fix):
        if not fix.valid or fix.time == self._last_t:
            return
        if fix.eph is not None and fix.eph > 25:
            return
        self._last_t = fix.time
        w = 1.0 / max(1.0, (fix.eph or 5.0)) ** 2
        self.samples.append((fix.lat, fix.lon, fix.alt, w))

    def result(self):
        if not self.samples:
            return None
        sw = sum(s[3] for s in self.samples)
        lat = sum(s[0] * s[3] for s in self.samples) / sw
        lon = sum(s[1] * s[3] for s in self.samples) / sw
        alts = [s[2] for s in self.samples if s[2] is not None]
        alt = sum(alts) / len(alts) if alts else None
        spread = math.sqrt(sum(distance(lat, lon, s[0], s[1]) ** 2 for s in self.samples)
                           / len(self.samples))
        # standard error of the mean, assuming independent samples
        return lat, lon, alt, spread / math.sqrt(len(self.samples)), len(self.samples)


def polygon_area(pts):
    """Area in m^2 of a (lat, lon) polygon on the sphere (Chamberlain & Duquette)."""
    if len(pts) < 3:
        return 0.0
    total = 0.0
    n = len(pts)
    for i in range(n):
        lat1, lon1 = pts[i]
        lat2, lon2 = pts[(i + 1) % n]
        total += math.radians(lon2 - lon1) * (2 + math.sin(math.radians(lat1)) +
                                              math.sin(math.radians(lat2)))
    return abs(total * EARTH_R * EARTH_R / 2.0)


def perimeter(pts, closed=True):
    if len(pts) < 2:
        return 0.0
    seq = list(pts) + ([pts[0]] if closed else [])
    return sum(distance(a[0], a[1], b[0], b[1]) for a, b in zip(seq, seq[1:]))


def fmt_area(m2, metric):
    if metric:
        return "%.2f HA" % (m2 / 1e4) if m2 < 1e7 else "%.2f KM²" % (m2 / 1e6)
    acres = m2 / 4046.8564224
    return "%.2f AC" % acres if acres < 640 * 10 else "%.2f MI²" % (m2 / 2589988.11)


def project(lat, lon, bearing_deg, dist_m):
    """Destination point from a start, true bearing and distance (great circle)."""
    p1, l1 = math.radians(lat), math.radians(lon)
    b = math.radians(bearing_deg)
    dr = dist_m / EARTH_R
    p2 = math.asin(math.sin(p1) * math.cos(dr) + math.cos(p1) * math.sin(dr) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(dr) * math.cos(p1),
                         math.cos(dr) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180
