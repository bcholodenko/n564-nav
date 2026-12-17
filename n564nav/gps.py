# SPDX-License-Identifier: GPL-3.0-or-later
"""Position sources: gpsd (JSON protocol) and a simulator for testing."""
import json
import math
import random
import socket
import threading
import time


class Fix:
    """Latest position state. mode: 0/1 = no fix, 2 = 2D, 3 = 3D."""

    def __init__(self):
        self.mode = 0
        self.lat = self.lon = None
        self.alt = None          # metres above mean sea level
        self.speed = None        # m/s
        self.track = None        # course over ground, degrees true
        self.eph = None          # horizontal error estimate, metres (95 %)
        self.epv = None          # vertical error estimate, metres
        self.hdop = self.vdop = self.pdop = None
        self.time = None         # epoch seconds of the fix
        self.sats_used = 0
        self.sats_seen = 0
        self.sats = []           # [(prn, snr, used)]
        self.connected = False
        self.updated = 0.0       # monotonic time of last update

    @property
    def valid(self):
        return self.mode >= 2 and self.lat is not None


class GpsdSource(threading.Thread):
    # gpsd's systemd socket may listen on ::1, 127.0.0.1 or both; "localhost"
    # lets create_connection try every address, like gpspipe does.
    def __init__(self, host="localhost", port=2947):
        super().__init__(daemon=True)
        self.addr = (host, port)
        self.fix = Fix()
        self.lock = threading.Lock()
        self.stop_flag = False
        self.error = None

    def snapshot(self):
        with self.lock:
            f = Fix()
            f.__dict__.update(self.fix.__dict__)
            f.sats = list(self.fix.sats)
            return f

    def run(self):
        while not self.stop_flag:
            try:
                s = None
                for addr in (self.addr, ("::1", self.addr[1]), ("127.0.0.1", self.addr[1])):
                    try:
                        s = socket.create_connection(addr, timeout=5)
                        break
                    except OSError as e:
                        self.error = "%s:%d %s" % (addr[0], addr[1], e.strerror or e)
                if s is None:
                    raise OSError(self.error)
                self.error = None
                s.sendall(b'?WATCH={"enable":true,"json":true}\n')
                s.settimeout(10)
                with self.lock:
                    self.fix.connected = True
                buf = b""
                while not self.stop_flag:
                    try:
                        chunk = s.recv(8192)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self._parse(line)
            except OSError:
                pass
            with self.lock:
                self.fix.connected = False
                self.fix.mode = 0
            time.sleep(2)

    def _parse(self, line):
        try:
            m = json.loads(line)
        except ValueError:
            return
        cls = m.get("class")
        with self.lock:
            f = self.fix
            if cls == "TPV":
                f.mode = m.get("mode", 0)
                if f.mode >= 2 and "lat" in m and "lon" in m:
                    f.lat, f.lon = m["lat"], m["lon"]
                    f.alt = m.get("altMSL", m.get("alt"))
                    f.speed = m.get("speed")
                    f.track = m.get("track")
                    eph = m.get("eph")
                    if eph is None and "epx" in m and "epy" in m:
                        eph = math.hypot(m["epx"], m["epy"])
                    f.eph = eph
                    f.epv = m.get("epv")
                    f.time = time.time()
                f.updated = time.monotonic()
            elif cls == "SKY":
                for k in ("hdop", "vdop", "pdop"):
                    if m.get(k) is not None:
                        setattr(f, k, m[k])
                sats = m.get("satellites") or []
                if sats:
                    f.sats = [(s.get("PRN"), s.get("ss", 0) or 0, bool(s.get("used")))
                              for s in sats]
                    f.sats_seen = len(sats)
                    f.sats_used = sum(1 for s in sats if s.get("used"))
                elif "uSat" in m:
                    f.sats_used = m.get("uSat", 0)
                    f.sats_seen = m.get("nSat", f.sats_seen)
                f.updated = time.monotonic()


class SimSource(threading.Thread):
    """Walks a loop near Mt. Baldy so the UI can be tried indoors."""

    def __init__(self, lat=34.2364, lon=-117.6466, speed=1.4, radius=400):
        super().__init__(daemon=True)
        self.c = (lat, lon)
        self.v = speed
        self.r = radius
        self.fix = Fix()
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.stop_flag = False
        self.paused = False

    def snapshot(self):
        with self.lock:
            f = Fix()
            f.__dict__.update(self.fix.__dict__)
            f.sats = list(self.fix.sats)
            return f

    def position(self, t):
        ang = t * self.v / self.r
        wob = 1 + 0.15 * math.sin(3 * ang)
        dn = self.r * wob * math.cos(ang)
        de = self.r * wob * math.sin(ang)
        lat = self.c[0] + dn / 111320.0
        lon = self.c[1] + de / (111320.0 * math.cos(math.radians(self.c[0])))
        return lat, lon, 2400 + 60 * math.sin(ang * 2)

    def run(self):
        prev = None
        sats = [(p, random.randint(18, 44), i < 9) for i, p in
                enumerate([2, 5, 7, 9, 13, 16, 20, 26, 29, 66, 75, 82])]
        while not self.stop_flag:
            t = time.time() - self.t0
            lat, lon, alt = self.position(t)
            lat += random.gauss(0, 1.5e-5)
            lon += random.gauss(0, 1.5e-5)
            with self.lock:
                f = self.fix
                f.connected = True
                f.mode = 3
                if prev:
                    from .geo import bearing, distance
                    f.track = bearing(prev[0], prev[1], lat, lon)
                    f.speed = distance(prev[0], prev[1], lat, lon)
                f.lat, f.lon, f.alt = lat, lon, alt
                f.eph = 4.0 + random.random() * 3
                f.epv = f.eph * 1.6
                f.hdop, f.vdop, f.pdop = 0.9, 1.3, 1.6
                f.time = time.time()
                f.sats = sats
                f.sats_used, f.sats_seen = 9, len(sats)
                f.updated = time.monotonic()
            prev = (lat, lon)
            time.sleep(1)
