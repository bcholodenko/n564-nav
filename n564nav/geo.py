# SPDX-License-Identifier: GPL-3.0-or-later
"""Projection, distance and coordinate formatting helpers (WGS84)."""
import math

TILE = 256
EARTH_R = 6371008.8  # mean radius, metres

M_PER_FT = 0.3048
M_PER_MI = 1609.344


def lonlat_to_px(lon, lat, z):
    """Web-mercator global pixel coordinates at zoom z (256 px tiles)."""
    n = TILE * (1 << z)
    lat = max(-85.05112878, min(85.05112878, lat))
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def px_to_lonlat(x, y, z):
    n = TILE * (1 << z)
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


def m_per_px(lat, z):
    return math.cos(math.radians(lat)) * 2 * math.pi * 6378137 / (TILE * (1 << z))


def distance(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    """Initial true bearing in degrees 0..360."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def cross_track(lat, lon, alat, alon, blat, blon):
    """Signed distance (m) of a point from the great circle A->B."""
    d13 = distance(alat, alon, lat, lon) / EARTH_R
    t13 = math.radians(bearing(alat, alon, lat, lon))
    t12 = math.radians(bearing(alat, alon, blat, blon))
    return math.asin(max(-1, min(1, math.sin(d13) * math.sin(t13 - t12)))) * EARTH_R


def compass_point(deg):
    pts = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return pts[int((deg % 360) / 22.5 + 0.5) % 16]


# ---- units ----------------------------------------------------------------

def fmt_dist(m, metric):
    if m is None:
        return "---"
    if metric:
        return "%d M" % round(m) if m < 1000 else "%.2f KM" % (m / 1000)
    ft = m / M_PER_FT
    return "%d FT" % round(ft) if ft < 1000 else "%.2f MI" % (m / M_PER_MI)


def fmt_alt(m, metric):
    if m is None:
        return "---"
    return "%d M" % round(m) if metric else "%d FT" % round(m / M_PER_FT)


def fmt_speed(mps, metric):
    if mps is None:
        return "---"
    return "%.1f KM/H" % (mps * 3.6) if metric else "%.1f MPH" % (mps * 2.236936)


# ---- coordinate formats ---------------------------------------------------

def fmt_dd(lat, lon):
    return ("%s %.5f°" % ("N" if lat >= 0 else "S", abs(lat)),
            "%s %.5f°" % ("E" if lon >= 0 else "W", abs(lon)))


def fmt_ddm(lat, lon):
    def one(v, pos, neg, w):
        h = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        m = (v - d) * 60
        if m >= 59.9995:
            d, m = d + 1, 0.0
        return "%s %0*d° %06.3f'" % (h, w, d, m)
    return one(lat, "N", "S", 2), one(lon, "E", "W", 3)


def fmt_dms(lat, lon):
    def one(v, pos, neg, w):
        h = pos if v >= 0 else neg
        v = abs(v)
        d = int(v)
        m = int((v - d) * 60)
        s = ((v - d) * 60 - m) * 60
        if s >= 59.95:
            s, m = 0.0, m + 1
        if m == 60:
            m, d = 0, d + 1
        return "%s %0*d° %02d' %04.1f\"" % (h, w, d, m, s)
    return one(lat, "N", "S", 2), one(lon, "E", "W", 3)


def to_utm(lat, lon, force_zone=None):
    """WGS84 -> (zone, band, easting, northing); force_zone projects into a
    given zone (for grids that cross a zone boundary)."""
    a, f = 6378137.0, 1 / 298.257223563
    k0 = 0.9996
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    zone = int((lon + 180) / 6) + 1
    # Norway / Svalbard exceptions
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone = 32
    if 72 <= lat < 84:
        for z, lo, hi in ((31, 0, 9), (33, 9, 21), (35, 21, 33), (37, 33, 42)):
            if lo <= lon < hi:
                zone = z
    if force_zone:
        zone = force_zone
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    phi, lam = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    t = math.tan(phi) ** 2
    c = ep2 * math.cos(phi) ** 2
    A = math.cos(phi) * (lam - lon0)
    e4, e6 = e2 * e2, e2 * e2 * e2
    M = a * ((1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi
             - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * math.sin(2 * phi)
             + (15 * e4 / 256 + 45 * e6 / 1024) * math.sin(4 * phi)
             - (35 * e6 / 3072) * math.sin(6 * phi))
    east = k0 * n * (A + (1 - t + c) * A ** 3 / 6
                     + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * A ** 5 / 120) + 500000
    north = k0 * (M + n * math.tan(phi) * (A * A / 2
                  + (5 - t + 9 * c + 4 * c * c) * A ** 4 / 24
                  + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * A ** 6 / 720))
    if lat < 0:
        north += 10000000
    bands = "CDEFGHJKLMNPQRSTUVWXX"
    band = bands[max(0, min(20, int((lat + 80) / 8)))]
    return zone, band, east, north


def from_utm(zone, northern, east, north):
    """UTM -> (lat, lon), WGS84."""
    a, f = 6378137.0, 1 / 298.257223563
    k0 = 0.9996
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    x = east - 500000.0
    y = north if northern else north - 10000000.0
    M = y / k0
    mu = M / (a * (1 - e2 / 4 - 3 * e2 * e2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    p1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu)
          + (21 * e1 * e1 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
          + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    n1 = a / math.sqrt(1 - e2 * math.sin(p1) ** 2)
    t1 = math.tan(p1) ** 2
    c1 = ep2 * math.cos(p1) ** 2
    r1 = a * (1 - e2) / (1 - e2 * math.sin(p1) ** 2) ** 1.5
    d = x / (n1 * k0)
    lat = p1 - (n1 * math.tan(p1) / r1) * (d * d / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * ep2) * d ** 4 / 24
                                          + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * ep2 - 3 * c1 * c1) * d ** 6 / 720)
    lon = (d - (1 + 2 * t1 + c1) * d ** 3 / 6
           + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * ep2 + 24 * t1 * t1) * d ** 5 / 120) / math.cos(p1)
    lon0 = (zone - 1) * 6 - 180 + 3
    return math.degrees(lat), lon0 + math.degrees(lon)


def fmt_utm(lat, lon):
    z, b, e, n = to_utm(lat, lon)
    return "%d%s" % (z, b), "%07dE %07dN" % (round(e), round(n))


def fmt_mgrs(lat, lon):
    z, b, e, n = to_utm(lat, lon)
    sets = ("ABCDEFGH", "JKLMNPQR", "STUVWXYZ")
    col = sets[(z - 1) % 3][int(e // 100000) - 1]
    rows = "ABCDEFGHJKLMNPQRSTUV"
    row = rows[(int(n // 100000) + (5 if z % 2 == 0 else 0)) % 20]
    return "%d%s %s%s" % (z, b, col, row), "%05d %05d" % (int(e) % 100000, int(n) % 100000)


FORMATS = {
    "DDM": fmt_ddm,
    "DD": fmt_dd,
    "DMS": fmt_dms,
    "UTM": fmt_utm,
    "MGRS": fmt_mgrs,
}


def fmt_coords(lat, lon, kind):
    return FORMATS.get(kind, fmt_ddm)(lat, lon)
