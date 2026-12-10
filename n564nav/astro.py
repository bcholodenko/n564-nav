# SPDX-License-Identifier: GPL-3.0-or-later
"""Sun and moon: rise/set, twilight, moon phase (low-precision, ~1-2 minutes).

Positions follow Paul Schlyter's "How to compute planetary positions"; events
are found by sampling altitude through the local day and bisecting crossings.
"""
import math

RAD = math.pi / 180


def _rev(x):
    return x % 360.0


def _d(t):
    """Days since 2000-01-00 0:00 UT (Schlyter's day number) for epoch t."""
    return t / 86400.0 + 2440587.5 - 2451543.5


def _obliquity(d):
    return 23.4393 - 3.563e-7 * d


def sun_ecliptic(d):
    w = 282.9404 + 4.70935e-5 * d
    e = 0.016709 - 1.151e-9 * d
    M = _rev(356.0470 + 0.9856002585 * d)
    E = M + e / RAD * math.sin(M * RAD) * (1 + e * math.cos(M * RAD))
    xv = math.cos(E * RAD) - e
    yv = math.sqrt(1 - e * e) * math.sin(E * RAD)
    v = math.atan2(yv, xv) / RAD
    r = math.hypot(xv, yv)
    return _rev(v + w), r, M, w


def _ecl_to_radec(lon, lat, d):
    eps = _obliquity(d) * RAD
    lon, lat = lon * RAD, lat * RAD
    x = math.cos(lon) * math.cos(lat)
    y = math.sin(lon) * math.cos(lat)
    z = math.sin(lat)
    ye = y * math.cos(eps) - z * math.sin(eps)
    ze = y * math.sin(eps) + z * math.cos(eps)
    return _rev(math.atan2(ye, x) / RAD), math.atan2(ze, math.hypot(x, ye)) / RAD


def sun_radec(d):
    lon, r, M, w = sun_ecliptic(d)
    return _ecl_to_radec(lon, 0.0, d)


def moon_ecliptic(d):
    N = _rev(125.1228 - 0.0529538083 * d)
    i = 5.1454
    w = _rev(318.0634 + 0.1643573223 * d)
    a = 60.2666
    e = 0.054900
    M = _rev(115.3654 + 13.0649929509 * d)
    E = M + e / RAD * math.sin(M * RAD) * (1 + e * math.cos(M * RAD))
    for _ in range(5):
        E = E - (E - e / RAD * math.sin(E * RAD) - M) / (1 - e * math.cos(E * RAD))
    xv = a * (math.cos(E * RAD) - e)
    yv = a * math.sqrt(1 - e * e) * math.sin(E * RAD)
    v = math.atan2(yv, xv) / RAD
    r = math.hypot(xv, yv)
    xh = r * (math.cos(N * RAD) * math.cos((v + w) * RAD) -
              math.sin(N * RAD) * math.sin((v + w) * RAD) * math.cos(i * RAD))
    yh = r * (math.sin(N * RAD) * math.cos((v + w) * RAD) +
              math.cos(N * RAD) * math.sin((v + w) * RAD) * math.cos(i * RAD))
    zh = r * math.sin((v + w) * RAD) * math.sin(i * RAD)
    lon = math.atan2(yh, xh) / RAD
    lat = math.atan2(zh, math.hypot(xh, yh)) / RAD
    # main perturbations
    Ms = _rev(356.0470 + 0.9856002585 * d)
    ws = 282.9404 + 4.70935e-5 * d
    Ls = Ms + ws
    Lm = M + w + N
    D = Lm - Ls
    F = Lm - N
    lon += (-1.274 * math.sin((M - 2 * D) * RAD) + 0.658 * math.sin(2 * D * RAD)
            - 0.186 * math.sin(Ms * RAD) - 0.059 * math.sin((2 * M - 2 * D) * RAD)
            - 0.057 * math.sin((M - 2 * D + Ms) * RAD) + 0.053 * math.sin((M + 2 * D) * RAD)
            + 0.046 * math.sin((2 * D - Ms) * RAD) + 0.041 * math.sin((M - Ms) * RAD)
            - 0.035 * math.sin(D * RAD) - 0.031 * math.sin((M + Ms) * RAD)
            - 0.015 * math.sin((2 * F - 2 * D) * RAD) + 0.011 * math.sin((M - 4 * D) * RAD))
    lat += (-0.173 * math.sin((F - 2 * D) * RAD) - 0.055 * math.sin((M - F - 2 * D) * RAD)
            - 0.046 * math.sin((M + F - 2 * D) * RAD) + 0.033 * math.sin((F + 2 * D) * RAD)
            + 0.017 * math.sin((2 * M + F) * RAD))
    r += -0.58 * math.cos((M - 2 * D) * RAD) - 0.46 * math.cos(2 * D * RAD)
    return _rev(lon), lat, r


def moon_radec(d):
    lon, lat, r = moon_ecliptic(d)
    return _ecl_to_radec(lon, lat, d)


def _altitude(radec, d, lat, lon):
    ra, dec = radec
    ls, _, Ms, ws = sun_ecliptic(d)
    gmst0 = _rev(Ms + ws + 180.0)
    ut = (d - math.floor(d)) * 24.0
    lst = gmst0 + ut * 15.04107 + lon
    ha = (lst - ra) * RAD
    s = (math.sin(lat * RAD) * math.sin(dec * RAD) +
         math.cos(lat * RAD) * math.cos(dec * RAD) * math.cos(ha))
    return math.asin(max(-1, min(1, s))) / RAD


def altitude(body, t, lat, lon):
    d = _d(t)
    radec = sun_radec(d) if body == "sun" else moon_radec(d)
    return _altitude(radec, d, lat, lon)


def crossings(body, t0, t1, lat, lon, h0, step=600):
    """[(time, 'rise'|'set')] where the body's altitude crosses h0 degrees."""
    out = []
    t = t0
    prev = altitude(body, t, lat, lon) - h0
    while t < t1:
        tn = min(t + step, t1)
        cur = altitude(body, tn, lat, lon) - h0
        if (prev < 0) != (cur < 0):
            a, b, fa = t, tn, prev
            for _ in range(20):
                m = (a + b) / 2
                fm = altitude(body, m, lat, lon) - h0
                if (fa < 0) == (fm < 0):
                    a, fa = m, fm
                else:
                    b = m
            out.append(((a + b) / 2, "rise" if prev < 0 else "set"))
        prev, t = cur, tn
    return out


def day_events(lat, lon, t_midnight):
    """Local-day events from local midnight (epoch). Missing events are None."""
    t1 = t_midnight + 86400

    def first(lst, kind):
        for t, k in lst:
            if k == kind:
                return t
        return None
    sun = crossings("sun", t_midnight, t1, lat, lon, -0.833)
    civ = crossings("sun", t_midnight, t1, lat, lon, -6.0)
    moon = crossings("moon", t_midnight, t1, lat, lon, 0.125)
    return {
        "sunrise": first(sun, "rise"), "sunset": first(sun, "set"),
        "dawn": first(civ, "rise"), "dusk": first(civ, "set"),
        "moonrise": first(moon, "rise"), "moonset": first(moon, "set"),
    }


def moon_phase(t):
    """(illuminated fraction 0..1, age fraction 0..1 where 0 = new, name)."""
    d = _d(t)
    ls = sun_ecliptic(d)[0]
    lm = moon_ecliptic(d)[0]
    elong = _rev(lm - ls)
    illum = (1 - math.cos(elong * RAD)) / 2
    age = elong / 360.0
    names = ["NEW MOON", "WAXING CRESCENT", "FIRST QUARTER", "WAXING GIBBOUS",
             "FULL MOON", "WANING GIBBOUS", "LAST QUARTER", "WANING CRESCENT"]
    return illum, age, names[int((age * 8) + 0.5) % 8]
