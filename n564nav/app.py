# SPDX-License-Identifier: GPL-3.0-or-later
"""n564-nav: offline topo map, GPS tracks, waypoints and trackback."""
import math
import os
import time

import pygame

from . import backlight, geo
from .gps import GpsdSource, SimSource
from .store import Recorder, Settings, Track, Waypoints
from .expedition import ExpeditionMixin
from .features import MENU_CHILDREN, Features
from .huntfish import HuntMixin
from .mapget import MapsMixin
from .symbols import SymbolsMixin, badge, key_of
from .weather import WeatherMixin
from .photo import PhotoMixin
from .routes import RouteMixin
from .transfer import TransferMixin
from .store import TRACK_LOG
from .trip import Trip
from .vtiles import VectorSource
from .ui import (THEME_ORDER, THEMES, Fonts, shade, arrow, chevron, corner_brackets,
                 icon, panel)

Z20 = 20
TAP_SLOP = 14
LONG_PRESS = 0.7
DOUBLE_TAP = 0.35
ARRIVE_M = 15
UNLOCK_HOLD = 1.2           # seconds to hold the bar to leave the pocket lock


def beep():
    """Three short tones through PipeWire (or ALSA), in the background."""
    import shutil
    import struct
    import subprocess
    import wave
    path = os.path.expanduser("~/.cache/n564-nav/alert.wav")
    if not os.path.exists(path):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            rate = 22050
            frames = bytearray()
            for k in range(3):
                for i in range(int(rate * 0.14)):
                    env = min(1.0, i / 200, (rate * 0.14 - i) / 200)
                    frames += struct.pack("<h", int(14000 * env * math.sin(2 * math.pi * 1760 * i / rate)))
                frames += b"\0\0" * int(rate * 0.08)
            with wave.open(path, "wb") as wv:
                wv.setnchannels(1)
                wv.setsampwidth(2)
                wv.setframerate(rate)
                wv.writeframes(bytes(frames))
        except OSError:
            return
    for cmd in (["pw-play", path], ["aplay", "-q", path]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
            return

LAYER_DEFAULTS = {"hillshade": True, "contours": True, "labels": True, "pois": True,
                  "buildings": True, "grid": False, "waypoints": True, "tracks": True,
                  "slope": False}


def g20(lat, lon):
    return geo.lonlat_to_px(lon, lat, Z20)


class Poly:
    """A polyline with points cached in zoom-20 world pixels."""

    def __init__(self, pts):
        self.pts = pts
        self.w = [g20(p["lat"], p["lon"]) for p in pts]

    def extend(self):
        for p in self.pts[len(self.w):]:
            self.w.append(g20(p["lat"], p["lon"]))


class App(Features, PhotoMixin, RouteMixin, TransferMixin, WeatherMixin, ExpeditionMixin, MapsMixin,
          SymbolsMixin, HuntMixin):
    def __init__(self, args):
        self.args = args
        os.environ.setdefault("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")
        pygame.display.init()
        pygame.font.init()
        pygame.display.set_caption("Navigator")
        self.open_display()

        self.cfg = Settings()
        self.wpts = Waypoints()
        self.rec = Recorder(self.cfg)
        self.tiles = VectorSource(args.maps)
        self.tiles.throttle = self.cfg.get("power") == "low"
        self.map_ele = None         # elevation from the terrain model at the fix
        self.trip = Trip(self.cfg.get("trip"))
        self.trip_saved = time.monotonic()
        self.tool = None            # measure / area tool on the map
        self.avg = None             # waypoint averaging in progress
        self.found = None           # a Find result shown on the map
        self.profile = None
        self.find_q = ""
        self.gps = SimSource() if args.sim else GpsdSource()
        self.gps.start()
        self.fix = self.gps.snapshot()
        self.last_fix_t = None

        self.zoom = int(self.cfg["zoom"])
        self.center = list(self.cfg["center"])
        self.follow = bool(self.cfg["follow"])
        self.screen_name = "map"
        self.scroll = 0
        self.sel_wpt = None
        self.sel_track = None       # Track shown on the map
        self.shown = None           # Poly of the selected saved track
        self.rec_poly = None
        self.nav = None             # {"kind": "wpt"|"back"|"route", ...}
        self.sel_route = None       # Route shown on the map
        self.route_poly = None
        self.cam = None             # camera helper while the PHOTO screen is open
        self.view_photo = None
        self.xfer = None            # Wi-Fi transfer server while TRANSFER is open
        self.exp = None             # expedition mode state while it runs
        self.pocket = False         # pocket lock: touches ignored until a long hold on the bar
        self.unlock_t = None        # when the unlock hold started
        self.prox_in = set()        # ids of waypoints whose proximity alarm has gone off
        self.sym_target = None
        self.blanked = None         # previous backlight level while the screen is off
        self.swallow = False        # the touch that woke the screen
        self.last_input = time.monotonic()
        self.confirm = None         # key of a button waiting for a 2nd tap
        self.confirm_t = 0
        self.toast = None
        self.toast_t = 0
        self.edit = None            # rename state
        self.track_list = None      # cached saved tracks
        self.calib = None           # touch calibration in progress
        self.hits = []
        self.press = None
        self.fingers = {}
        self.pinch = None
        self.last_tap = (0, (0, 0))
        self.has_screen = True      # __main__ claimed the rotation for us
        self.focused = True
        self.batt = (None, 0)
        self.dirty = True
        self.running = True
        self.apply_theme()
        pygame.display.set_allow_screensaver(False)     # Navigator turns the screen off itself
        self.apply_brightness()
        if args.calibrate or (not args.windowed and not self.cal_matrix()):
            self.start_calibration()
        if self.cfg.get("exp_active") and not args.windowed:
            self.exp_start()                # carry on after a restart or a flat battery
            self.say("EXPEDITION RESUMED")

    def open_display(self):
        if self.args.windowed:
            w, h = (int(v) for v in self.args.windowed.split("x"))
            self.screen = pygame.display.set_mode((w, h))
        else:
            # A plain RESIZABLE window that sway makes fullscreen: when the output
            # turns, sway resizes the window and the surface follows. (SDL's own
            # FULLSCREEN picks a display mode - the panel has only its portrait
            # 600x1024 - and scales the picture into it: stretched in landscape.)
            from . import sway
            self.screen = pygame.display.set_mode((0, 0), pygame.RESIZABLE)
            sway.fullscreen_self_when_mapped()
        pygame.mouse.set_visible(bool(self.args.windowed))
        self._layout()

    def _layout(self):
        self.W, self.H = self.screen.get_size()
        self.s = min(self.W, self.H) / 600.0
        self.fonts = Fonts(self.s)
        if hasattr(self, "tiles"):
            self.tiles.cache.clear()
        self.dirty = True

    def sync_display(self):
        """Make the drawing surface match the real window size (after a rotation)."""
        if self.args.windowed:
            return False
        try:
            ws = tuple(pygame.display.get_window_size())
        except pygame.error:
            return False
        surf = pygame.display.get_surface()
        if surf is not None and surf.get_size() == ws:
            if surf is self.screen and (self.W, self.H) == ws:
                return False
            self.screen = surf
            self._layout()
            return True
        if getattr(self, "_sync_tried", None) == ws:
            return False                     # already tried for this size
        self._sync_tried = ws
        # a plain window of the new size, made fullscreen by sway (see open_display)
        from . import sway
        surf = pygame.display.set_mode(ws, pygame.RESIZABLE)
        sway.fullscreen_self()
        self.screen = surf
        self._layout()
        return True

    def set_orientation(self, value, auto=False):
        from . import sway
        if value == "auto":
            self.cfg["rotate"] = "auto"
            self.cfg.save()
            value = sway.sensor_orientation() or self.cfg["orientation"]
            if value == self.cfg["orientation"]:
                return
        elif not auto:
            self.cfg["rotate"] = "fixed"
        self.cfg["orientation"] = value
        self.cfg.save()
        if getattr(self.args, "output", None) and not self.args.windowed:
            sway.apply(self.args.output, value)
            sway.fullscreen_self()
            deadline = time.monotonic() + 2.0
            portrait = value.startswith("portrait")
            while time.monotonic() < deadline:       # wait for the new window size
                for ev in pygame.event.get((pygame.VIDEORESIZE, pygame.WINDOWSIZECHANGED)):
                    self.handle(ev)
                self.sync_display()
                if (self.W < self.H) == portrait:
                    break
                pygame.time.wait(50)
            if (self.W < self.H) != portrait:
                sway.fullscreen_self()
                pygame.time.wait(300)
                pygame.event.pump()
                self.sync_display()
            self.tiles.cache.clear()
            if not self.cal_matrix() and not self.derive_calibration():
                self.start_calibration()

    def derive_calibration(self):
        """Work out this orientation's touch calibration from another one."""
        from . import sway
        cal = dict(self.cfg.get(self.CAL_KEY) or {})
        want = self.cfg["orientation"]
        for have in ("portrait", "landscape", "portrait-flipped", "landscape-flipped"):
            if have != want and cal.get(have) and want in sway.TOUCH:
                cal[want] = [round(v, 5) for v in sway.derive_touch(cal[have], have, want)]
                self.cfg[self.CAL_KEY] = cal
                self.cfg.save()
                return True
        return False

    def focus_changed(self, gained):
        """Own the screen's rotation only while we are the focused window.

        While Navigator rotates the output itself, libinput touch stays in the
        raw landscape frame (we correct touches ourselves). Other windows -- the
        home screen, a terminal -- need n564-autorotate's per-orientation
        calibration, so hand rotation back to it when focus moves away."""
        self.focused = gained
        if gained:
            self.last_input = time.monotonic()
        else:
            # the screen-off timer only counts our own touches: never leave
            # the backlight off for another app, which could not wake it
            self.wake()
        if self.args.windowed or not getattr(self.args, "output", None):
            return
        from . import sway
        if gained and not self.has_screen:
            self.has_screen = True
            sway.claim()
            if self.cfg.get("rotate", "auto") == "auto":
                o = sway.sensor_orientation()
                if o in sway.TRANSFORMS:
                    self.cfg["orientation"] = o
            sway.apply(self.args.output, self.cfg["orientation"])
            self.sync_display()
            self.dirty = True
        elif not gained and self.has_screen:
            self.has_screen = False
            self.fingers = {}
            self.press = None
            self.pinch = None
            sway.release()          # n564-autorotate puts the desktop right

    def follow_rotation(self):
        """ROTATION AUTO: turn with the tablet (n564-autorotate says how it is held)."""
        if not self.has_screen:
            return
        if self.cfg.get("rotate", "auto") != "auto" or self.args.windowed \
                or self.calib is not None or self.edit is not None or self.fingers:
            return
        now = time.monotonic()
        if now - getattr(self, "_rot_check", 0) < 0.5:
            return
        self._rot_check = now
        from . import sway
        o = sway.sensor_orientation()
        if o and o != self.cfg["orientation"]:
            self.set_orientation(o, auto=True)

    # ---- settings / theme ------------------------------------------------

    @property
    def th(self):
        return THEMES[self.cfg["theme"]]

    @property
    def metric(self):
        return self.cfg["units"] == "metric"

    @property
    def ms(self):
        return float(self.cfg["map_scale"])

    def apply_theme(self):
        self.tiles.configure(self.cfg["theme"], self.layers(), self.metric)
        self.dirty = True

    def layers(self):
        lay = dict(LAYER_DEFAULTS)
        lay.update(self.cfg.get("layers") or {})
        return lay

    def set_layer(self, name, on):
        lay = self.layers()
        lay[name] = on
        self.cfg["layers"] = lay
        self.cfg.save()
        self.apply_theme()

    def say(self, text, secs=2.5):
        self.toast, self.toast_t = text, time.monotonic() + secs
        self.dirty = True

    # ---- geometry ----------------------------------------------------------

    def U(self, v):
        return int(v * self.s)

    @property
    def top_h(self):
        return self.U(40) + (self.U(176) if self.nav else self.U(158))

    @property
    def dock_h(self):
        return self.U(96)

    def focus(self):
        """Screen point that the map centre is drawn at."""
        return self.W / 2, (self.top_h + self.H - self.dock_h) / 2

    def map_origin(self):
        k = self.ms / (1 << (Z20 - self.zoom))
        cx, cy = g20(*self.center)
        fx, fy = self.focus()
        return k, cx * k - fx, cy * k - fy

    def to_screen(self, lat, lon):
        k, ox, oy = self.map_origin()
        x, y = g20(lat, lon)
        return x * k - ox, y * k - oy

    def to_latlon(self, sx, sy):
        k, ox, oy = self.map_origin()
        lon, lat = geo.px_to_lonlat((sx + ox) / k, (sy + oy) / k, Z20)
        return lat, lon

    def set_zoom(self, z, anchor=None):
        z = max(3, min(self.tiles.maxzoom, z))
        if z == self.zoom:
            return
        if anchor and not self.follow:
            lat, lon = self.to_latlon(*anchor)
            self.zoom = z
            ax, ay = self.to_screen(lat, lon)
            fx, fy = self.focus()
            self.center = list(self.to_latlon(fx + ax - anchor[0], fy + ay - anchor[1]))
        else:
            self.zoom = z
        self.dirty = True

    # ---- main loop ---------------------------------------------------------

    def run(self):
        clock = pygame.time.Clock()
        last_draw = 0
        while self.running:
            for ev in pygame.event.get():
                self.handle(ev)
            self.update()
            self.power_update()
            now = time.monotonic()
            low = self.cfg.get("power") == "low"
            if self.blanked is not None:
                clock.tick(2)
                continue
            if now - last_draw > 0.5:
                self.sync_display()          # self-heal if a resize was missed
            if self.dirty or now - last_draw > (2.0 if low else 1.0):
                self.draw()
                pygame.display.flip()
                self.dirty = False
                last_draw = now
            busy = self.press or self.fingers or self.toast or self.tiles.pending \
                or self.screen_name == "camera"
            clock.tick((15 if low else 30) if busy else (4 if low else 8))
        self.shutdown()

    def shutdown(self):
        self.close_camera()
        self.close_transfer()
        if self.blanked is not None:
            self.wake()
        if self.rec.recording:
            self.rec.flush_gpx()
        self.cfg["zoom"], self.cfg["center"], self.cfg["follow"] = \
            self.zoom, self.center, self.follow
        self.cfg["trip"] = self.trip.to_dict()
        self.cfg.save()
        self.tiles.close()
        pygame.quit()

    def update(self):
        if self.tiles.poll():
            self.dirty = True
        self.camera_update()
        self.follow_rotation()
        if self.xfer is not None and len(self.xfer.log) != getattr(self, "_xfer_n", 0):
            self._xfer_n = len(self.xfer.log)
            self.dirty = True
        f = self.gps.snapshot()
        if f.updated != self.fix.updated:
            self.dirty = True
        self.fix = f
        if f.valid and f.time != self.last_fix_t:
            self.last_fix_t = f.time
            self.map_ele = self.tiles.elevation(f.lat, f.lon)
            self.trip.update(f, self.best_ele())
            if self.tool:
                self.tool_fix(f)
            if self.avg:
                self.avg.add(f)
                self.dirty = True
            if time.monotonic() - self.trip_saved > 60:
                self.cfg["trip"] = self.trip.to_dict()
                self.cfg.save()
                self.trip_saved = time.monotonic()
            if self.follow:
                self.center = [f.lat, f.lon]
            if self.rec.recording and not self.exp:
                n = len(self.rec.points)
                self.rec.add(f)
                if len(self.rec.points) != n:
                    self.rec_poly.extend()
            self.update_nav()
        self.exp_update()
        self.maps_update()
        self.proximity()
        if self.pocket and self.unlock_t and time.monotonic() - self.unlock_t >= UNLOCK_HOLD:
            self.pocket, self.unlock_t = False, None
            self.say("UNLOCKED")
        elif self.pocket and self.unlock_t:
            self.dirty = True
        if self.press and not self.press.get("drag") and not self.press.get("long"):
            if time.monotonic() - self.press["t"] > LONG_PRESS and self.press.get("map"):
                self.press["long"] = True
                self.long_press(self.press["pos"])
        if self.toast and time.monotonic() > self.toast_t:
            self.toast = None
            self.dirty = True
        if self.confirm and time.monotonic() > self.confirm_t:
            self.confirm = None
            self.dirty = True

    # ---- input -------------------------------------------------------------

    # ---- touch calibration --------------------------------------------------

    CAL_TARGETS = ((0.18, 0.15), (0.82, 0.15), (0.5, 0.85))

    # Calibration works on the touch panel's own normalised coordinates
    # (finger events), which are never clamped to the window the way the
    # emulated mouse positions are on a rotated output.
    CAL_KEY = "touch_cal_finger"

    def cal_matrix(self):
        return (self.cfg.get(self.CAL_KEY) or {}).get(self.cfg["orientation"])

    QUICK_TARGET = (0.25, 0.2)

    def start_calibration(self, full=False):
        """A new orientation needs one tap if any other orientation is calibrated:
        the panel is the same, only rotated, and the tap tells which way."""
        others = [m for o, m in (self.cfg.get(self.CAL_KEY) or {}).items()
                  if o != self.cfg["orientation"]]
        self.calib = {"raw": []}
        if others and not full:
            self.calib["quick"] = others[0]
        self.screen_name = "map"
        self.press = None
        self.fingers = {}
        self.pinch = None
        self.dirty = True

    def calib_tap(self, nx, ny):
        c = self.calib
        if c.get("quick"):
            m = c["quick"]
            u, v = m[0] * nx + m[1] * ny + m[2], m[3] * nx + m[4] * ny + m[5]
            # the four ways the screen can be turned relative to the stored one
            rots = [(1, 0, 0, 0, 1, 0), (0, -1, 1, 1, 0, 0), (-1, 0, 1, 0, -1, 1), (0, 1, 0, -1, 0, 1)]
            tx, ty = self.QUICK_TARGET

            def at(r):
                return r[0] * u + r[1] * v + r[2], r[3] * u + r[4] * v + r[5]
            best = min(rots, key=lambda r: math.dist(at(r), (tx, ty)))
            if math.dist(at(best), (tx, ty)) > 0.12:
                self.start_calibration(full=True)
                self.say("FULL CALIBRATION NEEDED")
                return
            a, b, c0, d, e, f = best
            new = [a * m[0] + b * m[3], a * m[1] + b * m[4], a * m[2] + b * m[5] + c0,
                   d * m[0] + e * m[3], d * m[1] + e * m[4], d * m[2] + e * m[5] + f]
            cal = dict(self.cfg.get(self.CAL_KEY) or {})
            cal[self.cfg["orientation"]] = [round(x, 5) for x in new]
            self.cfg[self.CAL_KEY] = cal
            self.cfg.save()
            self.calib = None
            self.say("TOUCH CALIBRATED")
            return
        c["raw"].append((nx, ny))
        if len(c["raw"]) < 3:
            self.dirty = True
            return
        # solve the affine map raw -> target for x and y (3 points, exact)
        (x1, y1), (x2, y2), (x3, y3) = c["raw"]
        det = x1 * (y2 - y3) - y1 * (x2 - x3) + (x2 * y3 - x3 * y2)
        if abs(det) < 1e-4:
            self.calib = {"raw": []}
            self.say("TAPS TOO CLOSE · TRY AGAIN")
            return

        def solve(t1, t2, t3):
            a = (t1 * (y2 - y3) - y1 * (t2 - t3) + (t2 * y3 - t3 * y2)) / det
            b = (x1 * (t2 - t3) - t1 * (x2 - x3) + (x2 * t3 - x3 * t2)) / det
            cc = (x1 * (y2 * t3 - y3 * t2) - y1 * (x2 * t3 - x3 * t2) + t1 * (x2 * y3 - x3 * y2)) / det
            return [a, b, cc]
        (tx1, ty1), (tx2, ty2), (tx3, ty3) = self.CAL_TARGETS
        m = solve(tx1, tx2, tx3) + solve(ty1, ty2, ty3)
        cal = dict(self.cfg.get(self.CAL_KEY) or {})
        cal[self.cfg["orientation"]] = [round(v, 5) for v in m]
        self.cfg[self.CAL_KEY] = cal
        self.cfg.save()
        self.calib = None
        self.say("TOUCH CALIBRATED")

    def finger_pos(self, nx, ny):
        m = self.cal_matrix()
        if m:
            nx, ny = m[0] * nx + m[1] * ny + m[2], m[3] * nx + m[4] * ny + m[5]
        return (nx * self.W, ny * self.H)

    def handle(self, ev):
        if ev.type == pygame.WINDOWFOCUSGAINED:
            self.focus_changed(True)
        elif ev.type == pygame.WINDOWFOCUSLOST:
            self.focus_changed(False)
        is_touch_mouse = getattr(ev, "touch", False) and ev.type in (
            pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION)
        if ev.type in (pygame.FINGERDOWN, pygame.MOUSEBUTTONDOWN, pygame.KEYDOWN):
            self.last_input = time.monotonic()
            if self.blanked is not None:
                self.wake()
                self.swallow = True         # this touch only wakes the screen
                self.fingers = {}
                self.press = None
                return
        if self.swallow:
            if ev.type in (pygame.FINGERUP, pygame.MOUSEBUTTONUP, pygame.KEYUP):
                self.swallow = False
            if ev.type != pygame.QUIT:
                return
        if self.calib is not None:
            if ev.type == pygame.FINGERUP:
                self.calib_tap(ev.x, ev.y)
            elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1 and not is_touch_mouse:
                self.calib_tap(ev.pos[0] / self.W, ev.pos[1] / self.H)   # desktop mouse
            elif ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE and self.cal_matrix():
                self.calib = None
                self.dirty = True
            elif ev.type == pygame.QUIT:
                self.running = False
            return
        if is_touch_mouse:
            return      # touch is handled from the finger events below
        if self.pocket and ev.type in (pygame.FINGERDOWN, pygame.FINGERUP, pygame.FINGERMOTION,
                                       pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION,
                                       pygame.KEYDOWN, pygame.TEXTINPUT):
            if ev.type == pygame.FINGERDOWN:
                pos = self.finger_pos(ev.x, ev.y)
                if self.unlock_rect().collidepoint(pos):
                    self.unlock_t = time.monotonic()
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and self.unlock_rect().collidepoint(ev.pos):
                self.unlock_t = time.monotonic()
            elif ev.type in (pygame.FINGERUP, pygame.MOUSEBUTTONUP):
                self.unlock_t = None
            self.dirty = True
            return
        if ev.type == pygame.QUIT:
            self.running = False
        elif ev.type in (pygame.VIDEORESIZE, pygame.WINDOWSIZECHANGED):
            self.sync_display()
        elif ev.type == pygame.KEYDOWN:
            if self.edit is not None:
                if ev.key == pygame.K_BACKSPACE:
                    self.edit["text"] = self.edit["text"][:-1]
                elif ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    self.finish_rename(True)
                self.dirty = True
            elif ev.key == pygame.K_ESCAPE:
                self.go_back()
            elif self.screen_name == "find" and ev.key == pygame.K_BACKSPACE:
                self.find_q = self.find_q[:-1]
                self.dirty = True
            elif ev.key in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS):
                self.set_zoom(self.zoom + 1)
            elif ev.key in (pygame.K_MINUS, pygame.K_KP_MINUS):
                self.set_zoom(self.zoom - 1)
        elif ev.type == pygame.TEXTINPUT and self.edit is not None:
            if len(self.edit["text"]) < 24:
                self.edit["text"] += ev.text
            self.dirty = True
        elif ev.type == pygame.TEXTINPUT and self.screen_name == "find":
            if len(self.find_q) < 32:
                self.find_q += ev.text
            self.scroll = 0
            self.dirty = True
        # -- touch
        elif ev.type == pygame.FINGERDOWN:
            pos = self.finger_pos(ev.x, ev.y)
            self.fingers[ev.finger_id] = pos
            if len(self.fingers) == 1:
                self.pointer_down(pos)
                self.press_finger = ev.finger_id
            elif len(self.fingers) == 2 and self.screen_name == "map":
                (a, b) = list(self.fingers.values())
                self.pinch = {"d0": math.dist(a, b), "ratio": 1.0,
                              "mid": ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)}
                self.press = None
        elif ev.type == pygame.FINGERMOTION:
            if ev.finger_id in self.fingers:
                pos = self.finger_pos(ev.x, ev.y)
                self.fingers[ev.finger_id] = pos
                if self.pinch and len(self.fingers) >= 2:
                    (a, b) = list(self.fingers.values())[:2]
                    self.pinch["ratio"] = math.dist(a, b) / max(1, self.pinch["d0"])
                    self.dirty = True
                elif ev.finger_id == getattr(self, "press_finger", None):
                    self.pointer_move(pos)
        elif ev.type == pygame.FINGERUP:
            pos = self.finger_pos(ev.x, ev.y)
            self.fingers.pop(ev.finger_id, None)
            if self.pinch:
                if not self.fingers:
                    dz = round(math.log2(max(0.1, self.pinch["ratio"])))
                    if dz:
                        self.set_zoom(self.zoom + dz, self.pinch["mid"])
                    self.pinch = None
                    self.dirty = True
            elif ev.finger_id == getattr(self, "press_finger", None):
                self.pointer_up(pos)
        # -- desktop mouse
        elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            self.pointer_down(ev.pos)
        elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button in (4, 5):
            if self.screen_name == "map":
                self.set_zoom(self.zoom + (1 if ev.button == 4 else -1), ev.pos)
            else:
                self.scroll = max(0, self.scroll + (-60 if ev.button == 4 else 60))
                self.dirty = True
        elif ev.type == pygame.MOUSEMOTION:
            self.pointer_move(ev.pos)
        elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
            self.pointer_up(ev.pos)

    def pointer_down(self, pos):
        if self.pinch:
            return
        h = self.hit_at(pos)
        self.press = {"pos": pos, "last": pos, "t": time.monotonic(),
                      "map": self.screen_name == "map" and h is None and self.in_map(pos)}
        if h and h[2] and h[2].startswith("~"):
            self.press["slider"] = h[1]
            self.press["drag"] = True       # no scrolling while on a slider
            h[1](pos)
            self.dirty = True

    def pointer_move(self, pos):
        p = self.press
        if not p or self.pinch:
            return
        if not p.get("drag") and math.dist(pos, p["pos"]) > TAP_SLOP * self.s:
            p["drag"] = True
        if p.get("slider"):
            p["slider"](pos)
            self.dirty = True
        elif p.get("drag"):
            dx, dy = pos[0] - p["last"][0], pos[1] - p["last"][1]
            if p.get("map"):
                fx, fy = self.focus()
                self.center = list(self.to_latlon(fx - dx, fy - dy))
                self.follow = False
            elif self.screen_name in ("points", "tracks", "sats", "setup", "weather", "maps", "expedition",
                                      "tripfield", "symbols"):
                self.scroll = max(0, self.scroll - dy)
            self.dirty = True
        p["last"] = pos

    def pointer_up(self, pos):
        p, self.press = self.press, None
        if p and p.get("slider"):
            backlight.flush()
            self.cfg.save()
            return
        if not p or p.get("drag") or p.get("long") or self.pinch:
            return
        self.tap(pos, p.get("map"))

    def in_map(self, pos):
        return self.top_h <= pos[1] < self.H - self.dock_h

    def hit_at(self, pos):
        for r, cb, key in reversed(self.hits):
            if r.collidepoint(pos):
                return (r, cb, key)
        return None

    def tap(self, pos, on_map):
        h = self.hit_at(pos)
        if h:
            r, cb, key = h
            if key and key.startswith("~"):     # slider: takes the position
                cb(pos)
                self.cfg.save()
                self.dirty = True
                return
            if key and key.startswith("!"):     # destructive: tap twice
                if self.confirm != key:
                    self.confirm, self.confirm_t = key, time.monotonic() + 3
                    self.dirty = True
                    return
                self.confirm = None
            cb()
            self.dirty = True
            return
        if on_map and self.tool:
            self.tool_tap(pos)
            return
        if on_map:
            now = time.monotonic()
            lt, lp = self.last_tap
            if now - lt < DOUBLE_TAP and math.dist(lp, pos) < 40 * self.s:
                self.set_zoom(self.zoom + 1, pos)
                self.last_tap = (0, (0, 0))
                return
            self.last_tap = (now, pos)
            w = self.wpt_near(pos)
            self.sel_wpt = w
            self.dirty = True

    def long_press(self, pos):
        if self.tool:
            return
        lat, lon = self.to_latlon(*pos)
        w = self.wpts.add(lat, lon, None)
        self.marked(w)

    def marked(self, w):
        """A new waypoint from MARK or a long press: default symbol, then the picker."""
        w["sym"] = self.cfg.get("last_sym") or "flag"
        self.wpts.save()
        self.sel_wpt = w
        self.say("MARKED %s" % w["name"])
        if self.cfg.get("ask_symbol", True):
            self.pick_symbol(w, after_mark=True)

    def wpt_near(self, pos):
        best, bd = None, 34 * self.s
        for w in self.wpts.items:
            x, y = self.to_screen(w["lat"], w["lon"])
            d = math.dist((x, y), pos)
            if d < bd:
                best, bd = w, d
        return best

    def go_back(self):
        if self.screen_name == "camera":
            self.close_camera()
        elif self.screen_name == "transfer":
            self.close_transfer()
        if self.edit is not None:
            self.finish_rename(False)
        elif self.screen_name == "photo":
            self.screen_name = "map"
            if self.view_photo is not None:
                self.sel_wpt = self.view_photo
        elif self.screen_name == "symbols":
            self.screen_name = "map"
            self.sel_wpt = self.sym_target
        elif self.screen_name == "tripfield":
            self.screen_name = "trip"
            self.scroll = 0
        elif self.screen_name in MENU_CHILDREN:
            if self.screen_name == "find":
                pygame.key.stop_text_input()
            self.screen_name = "menu"
            self.scroll = 0
        elif self.screen_name != "map":
            self.screen_name = "map"
            self.scroll = 0
        elif self.tool:
            self.tool = None
        elif self.found:
            self.found = None
        elif self.sel_wpt or self.sel_track:
            self.sel_wpt = None
            self.close_track()
        self.dirty = True

    # ---- actions -----------------------------------------------------------

    def act_rec(self):
        if self.rec.recording and self.exp:
            self.exp = None
            self.cfg["exp_active"] = False
        if self.rec.recording:
            t = self.rec.stop()
            self.rec_poly = None
            if t:
                self.say("SAVED %s · %s" % (t.label(), geo.fmt_dist(t.length, self.metric)))
            else:
                self.say("NOTHING RECORDED")
        else:
            self.rec.start()
            self.rec_poly = Poly(self.rec.points)
            if self.fix.valid:
                self.rec.add(self.fix)
                self.rec_poly.extend()
            self.say("RECORDING")

    def act_mark(self):
        if self.follow and self.fix.valid:
            w = self.wpts.add(self.fix.lat, self.fix.lon, self.fix.alt)
        elif not self.follow:
            w = self.wpts.add(self.center[0], self.center[1], None)
        else:
            self.say("NO GPS FIX · PAN MAP TO MARK")
            return
        self.marked(w)

    def open_screen(self, name):
        self.track_list = None
        self.screen_name = name
        self.scroll = 0
        self.sel_wpt = None

    def act_follow(self):
        self.follow = True
        if self.fix.valid:
            self.center = [self.fix.lat, self.fix.lon]
        else:
            self.say("WAITING FOR GPS FIX")

    def goto_wpt(self, w):
        self.nav = {"kind": "wpt", "w": w}
        self.sel_wpt = None
        self.screen_name = "map"
        self.act_follow()

    def delete_wpt(self, w):
        if self.nav and self.nav.get("w") is w:
            self.nav = None
        self.wpts.remove(w)
        self.sel_wpt = None
        self.say("DELETED %s" % w["name"])

    def show_track(self, t):
        self.sel_track = t
        self.shown = Poly(t.points)
        self.screen_name = "map"
        self.fit(t.points)

    def close_track(self):
        self.sel_track = None
        self.shown = None

    def delete_track(self, t):
        try:
            os.remove(t.path)
        except OSError:
            pass
        if self.sel_track is t:
            self.close_track()
        self.track_list = None
        self.say("DELETED %s" % t.label())

    def fit(self, pts):
        if not pts:
            return
        lats = [p["lat"] for p in pts]
        lons = [p["lon"] for p in pts]
        self.center = [(min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2]
        self.follow = False
        avail_w = self.W * 0.8
        avail_h = (self.H - self.top_h - self.dock_h) * 0.8
        for z in range(self.tiles.maxzoom, 2, -1):
            self.zoom = z
            x0, y0 = self.to_screen(max(lats), min(lons))
            x1, y1 = self.to_screen(min(lats), max(lons))
            if x1 - x0 <= avail_w and y1 - y0 <= avail_h:
                break

    def start_trackback(self, t):
        self.start_route(t.points, t.label(), kind="back", reverse=True, dense=True)

    def update_nav(self):
        n, f = self.nav, self.fix
        if not n or not f.valid:
            return
        if n["kind"] == "wpt":
            d = geo.distance(f.lat, f.lon, n["w"]["lat"], n["w"]["lon"])
            if d < ARRIVE_M and not n.get("arrived"):
                n["arrived"] = True
                self.say("ARRIVED · %s" % n["w"]["name"], 5)
                self.alert()
        else:
            fol = n["follow"]
            was_off = n.get("off_alert", False)
            if fol.update(f.lat, f.lon) == "arrived":
                self.say("TRACKBACK COMPLETE" if n["kind"] == "back" else "ROUTE COMPLETE", 5)
                self.alert()
            off = fol.off is not None and fol.off > 45
            if off and not was_off:
                self.say("OFF ROUTE", 4)
                self.alert()
            n["off_alert"] = off

    def nav_target(self):
        n = self.nav
        if n["kind"] == "wpt":
            return n["w"]["lat"], n["w"]["lon"], n["w"]["name"]
        p = n["follow"].target
        return p["lat"], p["lon"], n["name"]

    def nav_remaining(self):
        """(distance to target, total remaining) in metres."""
        f, n = self.fix, self.nav
        lat, lon, _ = self.nav_target()
        d = geo.distance(f.lat, f.lon, lat, lon)
        if n["kind"] == "wpt":
            return d, d
        return d, n["follow"].remaining(f.lat, f.lon)

    def start_rename(self, w):
        self.edit = {"w": w, "text": w.get("name") or ""}
        pygame.key.start_text_input()
        self.kb_mode = "abc"
        self.dirty = True

    def finish_rename(self, ok):
        if ok and self.edit["text"].strip():
            self.edit["w"]["name"] = self.edit["text"].strip().upper()
            self.wpts.save()
        self.edit = None
        pygame.key.stop_text_input()

    def set_cfg(self, key, value):
        self.cfg[key] = value
        self.cfg.save()
        if key == "theme":
            self.apply_theme()
        elif key == "map_scale":
            self.tiles.cache.clear()
        elif key == "units":
            self.apply_theme()
        elif key == "power":
            self.tiles.throttle = value == "low"
            self.apply_brightness()
        self.dirty = True

    def apply_brightness(self):
        b = self.cfg.get("brightness", "auto")
        if b == "auto":
            backlight.set_auto()
        else:
            pct = int(b)
            if self.cfg.get("power") == "low":
                pct = min(pct, 40)
            backlight.set_percent(pct)

    # ---- power: screen off after a while without touches ------------------

    def screen_off_after(self):
        t = int(self.cfg.get("screen_off", 120) or 0)
        if self.cfg.get("power") == "low":
            t = min(t, 30) if t else 30
        return t

    def power_update(self):
        if self.exp:
            self.exp_power()
            return
        if self.blanked is not None:
            return
        t = self.screen_off_after()
        if not t or self.args.windowed or not self.focused or self.calib is not None \
                or self.screen_name in ("camera", "transfer") or self.fingers:
            return
        if time.monotonic() - self.last_input > t:
            prev = backlight.blank()
            self.blanked = prev if prev else 0

    def wake(self):
        if self.blanked is None:
            return
        prev = self.blanked
        self.blanked = None
        backlight.unblank(prev)
        self.apply_brightness()
        self.last_input = time.monotonic()
        if self.exp and self.screen_name in ("map", "menu") and not self.pocket:
            self.screen_name = "expedition"     # what you want to see on an expedition
        self.dirty = True

    def alert(self, sound=True):
        """Something needs attention (arrival, off route, near a waypoint):
        turn the screen on, and beep unless sounds are off in Setup."""
        self.last_input = time.monotonic()
        self.wake()
        if sound and self.cfg.get("alert_sound", True):
            beep()

    def proximity(self):
        if not self.fix.valid or not self.cfg.get("prox_on", True):
            return
        f = self.fix
        for w in self.wpts.items:
            r = w.get("alarm")
            if not r:
                continue
            d = geo.distance(f.lat, f.lon, w["lat"], w["lon"])
            k = id(w)
            if d <= r and k not in self.prox_in:
                self.prox_in.add(k)
                self.say("NEAR %s · %s" % (w["name"], geo.fmt_dist(d, self.metric)), 8)
                self.alert()
            elif d > r * 1.2 + 10 and k in self.prox_in:
                self.prox_in.discard(k)

    ALARM_STEPS = [0, 50, 100, 250, 500, 1000]

    def cycle_alarm(self, w):
        cur = w.get("alarm") or 0
        steps = self.ALARM_STEPS
        nxt = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 0
        if nxt:
            w["alarm"] = nxt
        else:
            w.pop("alarm", None)
        self.prox_in.discard(id(w))
        self.wpts.save()
        self.dirty = True

    def set_pocket(self, on):
        self.pocket = on
        self.unlock_t = None
        if on:
            self.screen_name = "map"
            self.sel_wpt = None
            self.press, self.fingers, self.pinch = None, {}, None
            self.say("LOCKED · HOLD THE BAR TO UNLOCK")
        self.dirty = True

    def unlock_rect(self):
        return pygame.Rect(0, self.H - self.dock_h, self.W, self.dock_h)

    def draw_pocket(self):
        th, U = self.th, self.U
        r = self.unlock_rect()
        self.screen.fill(th["panel"], r)
        pygame.draw.line(self.screen, th["accent"], r.topleft, r.topright, 2)
        held = (time.monotonic() - self.unlock_t) / UNLOCK_HOLD if self.unlock_t else 0
        if held:
            self.screen.fill(th["accent"], (r.left, r.top + 2, int(r.width * min(1, held)), r.height - 2))
        col = th["bg"] if held > 0.5 else th["text"]
        icon(self.screen, "lock", r.left + U(46), r.centery, U(18), col)
        self.text("LOCKED", "monob", 18, col, (r.left + U(84), r.centery - U(12)), "midleft", 2)
        self.text("HOLD HERE TO UNLOCK", "mono", 12, col, (r.left + U(84), r.centery + U(14)), "midleft", 1.4)

    def set_brightness(self, value):
        self.cfg["brightness"] = value
        if value == "auto":
            self.apply_brightness()
        else:
            # from the slider: written once the finger settles (see backlight.py)
            pct = int(value)
            if self.cfg.get("power") == "low":
                pct = min(pct, 40)
            backlight.set_percent_soon(pct)
        self.dirty = True

    def quit(self):
        self.running = False

    # ---- widgets -----------------------------------------------------------

    def text(self, s, kind, size, color, pos, anchor="topleft", track=0):
        surf = self.fonts.render(s, kind, size, color, track)
        r = surf.get_rect(**{anchor: (int(pos[0]), int(pos[1]))})
        self.screen.blit(surf, r)
        return r

    def label(self, s, pos, color=None, anchor="topleft", size=11):
        return self.text(s.upper(), "mono", size, color or self.th["dim"], pos, anchor, track=1.6)

    def button(self, rect, cb, text=None, ic=None, key=None, active=False,
               color=None, sub=None, alpha=None):
        th = self.th
        r = pygame.Rect(rect)
        armed = key is not None and self.confirm == key
        if active:
            self.screen.fill(th["accent"], r)
        else:
            panel(self.screen, r, th, alpha=alpha, brackets=False)
        if armed:
            pygame.draw.rect(self.screen, th["alert"], r, 2)
        fg = color or (th["bg"] if active else th["text"])
        if armed:
            text, fg = "CONFIRM", th["alert"]
        if ic:
            cy = r.centery - (self.U(10) if text else 0)
            icon(self.screen, ic, r.centerx, cy, self.U(16), fg,
                 alt=th["rec"] if (ic == "rec" and self.rec.recording) else None)
        if text:
            y = r.bottom - self.U(22) if ic else r.centery
            self.text(text.upper(), "monob" if not ic else "mono", 13 if ic else 15, fg,
                      (r.centerx, y), "center", track=1.4)
        if sub:
            self.text(sub, "mono", 11, th["dim"] if not active else th["bg"],
                      (r.centerx, r.bottom - self.U(9)), "center")
        self.hits.append((r, cb, key))
        return r

    def seg(self, y, title, options, current, setter):
        """Segmented control row for the setup screen."""
        th, U = self.th, self.U
        self.label(title, (U(24), y))
        y += U(22)
        n = len(options)
        w = (self.W - U(48) - (n - 1) * U(6)) / n
        for i, (val, txt) in enumerate(options):
            r = pygame.Rect(U(24) + i * (w + U(6)), y, w, U(54))
            self.button(r, lambda v=val: setter(v), txt, active=(val == current), alpha=255)
        return y + U(54) + U(22)

    # ---- drawing -----------------------------------------------------------

    def draw(self):
        self.hits = []
        th = self.th
        self.screen.fill(th["bg"])
        if self.screen_name not in ("camera", "photo"):
            self.draw_map()
        if self.screen_name == "map":
            self.draw_map_chrome()
        else:
            {"points": self.draw_points, "tracks": self.draw_tracks,
             "setup": self.draw_setup, "sats": self.draw_sats, "menu": self.draw_menu,
             "layers": self.draw_layers, "find": self.draw_find, "trip": self.draw_trip,
             "sun": self.draw_sun, "profile": self.draw_profile,
             "project": self.draw_project, "camera": self.draw_camera,
             "photo": self.draw_photo, "routes": self.draw_routes,
             "transfer": self.draw_transfer, "weather": self.draw_weather,
             "expedition": self.draw_expedition, "maps": self.draw_maps,
             "symbols": self.draw_symbols, "hunt": self.draw_hunt,
             "tripfield": self.draw_tripfield}[self.screen_name]()
        self.draw_status()
        if self.pocket:
            self.hits = []
            self.draw_pocket()
        if self.screen_name == "find" and self.edit is None:
            self.draw_find_keyboard()
        if self.edit is not None:
            self.draw_rename()
            self.draw_keyboard()
        if self.calib is not None:
            self.draw_calibration()
        if self.toast:
            surf = self.fonts.render(self.toast, "monob", 15, th["bg"], 1.4)
            if self.screen_name == "map" and self.edit is None:
                r = surf.get_rect(center=(self.W / 2, self.top_h + self.U(64 if self.args.sim else 30)))
            else:
                r = surf.get_rect(center=(self.W / 2, self.H - self.U(60)))
            box = r.inflate(self.U(36), self.U(20))
            self.screen.fill(th["accent"], box)
            self.screen.blit(surf, r)

    def draw_map(self):
        th, scr = self.th, self.screen
        T = int(256 * self.ms)
        k, ox, oy = self.map_origin()
        # top-left world pixel (at zoom with T-sized tiles)
        tx0 = int(math.floor(ox / T))
        ty0 = int(math.floor(oy / T))
        tx1 = int(math.floor((ox + self.W) / T))
        ty1 = int(math.floor((oy + self.H) / T))
        fx, fy = self.focus()
        order = sorted(((tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)),
                       key=lambda t: (t[0] * T - ox + T / 2 - fx) ** 2 + (t[1] * T - oy + T / 2 - fy) ** 2)
        visible = set()
        for tx, ty in order:
            surf, final = self.tiles.tile(self.zoom, tx, ty, T)
            visible.add((self.zoom, tx % (1 << self.zoom), ty, T))
            x, y = tx * T - ox, ty * T - oy
            if surf:
                scr.blit(surf, (x, y))
            else:
                pygame.draw.rect(scr, th["line"], (x, y, T, T), 1)
        self.tiles.drop_queue(visible)
        if not (self.tiles.vector or self.tiles.terrain) and self.screen_name == "map":
            self.text("NO MAPS IN ~/Maps", "monob", 14, th["dim"],
                      (self.W / 2, self.H / 2 + self.U(80)), "center", 1.5)

        lay = self.layers()
        if lay.get("grid"):
            self.draw_grid()
        # tracks
        if self.shown and lay.get("tracks", True):
            self.draw_poly(self.shown, th["saved"], 5)
        if self.route_poly is not None and self.sel_route is not None:
            self.draw_poly(self.route_poly, th["route"], 5)
            self.draw_route_ends(self.sel_route.points)
        if self.nav and self.nav["kind"] in ("back", "route"):
            self.draw_poly(self.nav["poly"], th["route"], 5, dashed=self.nav["kind"] == "back")
            self.draw_route_ends(self.nav["route"])
        if self.rec_poly and lay.get("tracks", True):
            self.draw_poly(self.rec_poly, th["rec"], 4)
        self.draw_tool_overlay()
        if self.found:
            x, y = self.to_screen(self.found["lat"], self.found["lon"])
            pygame.draw.circle(scr, th["bg"], (int(x), int(y)), self.U(12))
            pygame.draw.circle(scr, th["route"], (int(x), int(y)), self.U(9), 3)
        # navigation line to the target
        if self.nav and self.fix.valid:
            lat, lon, _ = self.nav_target()
            a = self.to_screen(self.fix.lat, self.fix.lon)
            b = self.to_screen(lat, lon)
            self.dashed(a, b, th["route"], 3)
        # waypoints
        for w in (self.wpts.items if lay.get("waypoints", True) else []):
            x, y = self.to_screen(w["lat"], w["lon"])
            if -40 < x < self.W + 40 and -40 < y < self.H + 40:
                sel = w is self.sel_wpt or (self.nav and self.nav.get("w") is w)
                d = self.U(13 if sel else 11)
                if w.get("alarm") and self.cfg.get("prox_on", True):
                    rpx = w["alarm"] / geo.m_per_px(w["lat"], self.zoom) * self.ms
                    if 14 < rpx < 3000:
                        pygame.draw.circle(scr, th["warn"], (int(x), int(y)), int(rpx), max(1, self.U(2)))
                badge(scr, key_of(w), x, y, d, th["accent"] if sel else th["wpt"], th["wpt_edge"],
                      th["wpt_edge"], self.fonts.get("monob", 14 if sel else 12))
                if self.zoom >= 12 or sel:
                    t = self.fonts.render(w["name"], "monob", 12, th["wpt"], 1)
                    bg = pygame.Rect(x + d + self.U(4), y - t.get_height() / 2,
                                     t.get_width() + self.U(8), t.get_height())
                    shade(scr, bg, th["wpt_edge"], 170)
                    scr.blit(t, (bg.x + self.U(4), bg.y))
        # position
        f = self.fix
        if f.valid:
            x, y = self.to_screen(f.lat, f.lon)
            if f.eph:
                r = f.eph / geo.m_per_px(f.lat, self.zoom) * self.ms
                if 12 < r < 2000:
                    s = pygame.Surface((int(2 * r) + 2,) * 2, pygame.SRCALPHA)
                    pygame.draw.circle(s, th["pos"] + (40,), (int(r) + 1,) * 2, int(r))
                    pygame.draw.circle(s, th["pos"] + (120,), (int(r) + 1,) * 2, int(r), 1)
                    scr.blit(s, (x - r - 1, y - r - 1))
            if f.track is not None and (f.speed or 0) > 0.6:
                chevron(scr, x, y, self.U(16), f.track, th["pos"], th["bg"])
            else:
                pygame.draw.circle(scr, th["bg"], (int(x), int(y)), self.U(11))
                pygame.draw.circle(scr, th["pos"], (int(x), int(y)), self.U(8))
        # crosshair when the map is not following the GPS
        if not self.follow and self.screen_name == "map":
            fx, fy = self.focus()
            c, g, L = th["text"], self.U(8), self.U(22)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                pygame.draw.line(scr, th["bg"], (fx + dx * g, fy + dy * g),
                                 (fx + dx * L, fy + dy * L), 5)
                pygame.draw.line(scr, c, (fx + dx * g, fy + dy * g),
                                 (fx + dx * L, fy + dy * L), 2)
            pygame.draw.circle(scr, c, (int(fx), int(fy)), 2)

    def draw_poly(self, poly, color, width, dashed=False):
        k, ox, oy = self.map_origin()
        pts, last = [], None
        min_d = 3
        for gx, gy in poly.w:
            p = (gx * k - ox, gy * k - oy)
            if last is None or abs(p[0] - last[0]) + abs(p[1] - last[1]) >= min_d:
                pts.append(p)
                last = p
        if len(pts) >= 2:
            pygame.draw.lines(self.screen, self.th["bg"], False, pts, width + 4)
            pygame.draw.lines(self.screen, color, False, pts, width)
        if dashed and pts:
            for p in pts[::4]:
                pygame.draw.circle(self.screen, self.th["bg"], (int(p[0]), int(p[1])), max(2, width // 2))

    def dashed(self, a, b, color, width, dash=14):
        d = math.dist(a, b)
        if d < 1:
            return
        n = int(d / dash)
        for i in range(0, n, 2):
            t0, t1 = i / n, min(1, (i + 1) / n)
            pygame.draw.line(self.screen, color,
                             (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                             (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1), width)

    # -- status bar
    def draw_status(self):
        th, U, f = self.th, self.U, self.fix
        h = U(40)
        self.screen.fill(th["panel"], (0, 0, self.W, h))
        pygame.draw.line(self.screen, th["line"], (0, h - 1), (self.W, h - 1))
        if not f.connected:
            col, txt = th["alert"], "NO GPS"
        elif f.mode >= 3:
            col, txt = th["accent"], "3D · %d SV" % f.sats_used
        elif f.mode == 2:
            col, txt = th["warn"], "2D · %d SV" % f.sats_used
        else:
            col, txt = th["warn"], "SEARCHING · %d/%d" % (f.sats_used, f.sats_seen)
        if f.valid and f.eph:
            txt += " · ±%s" % geo.fmt_dist(f.eph, self.metric)
        if self.args.sim:
            txt = "SIM · " + txt
        pygame.draw.circle(self.screen, col, (U(18), h // 2), U(5))
        r = self.text(txt, "mono", 12, col, (U(30), h // 2), "midleft", 1.2)
        self.hits.append((pygame.Rect(0, 0, r.right + U(10), h),
                          lambda: self.open_screen("sats"), None))
        self.text(time.strftime("%H:%M"), "monob", 15, th["text"], (self.W / 2 + U(20), h // 2),
                  "center", 1)
        right = self.W - U(14)
        b = self.battery()
        if b is not None:
            bw, bh = U(30), U(14)
            br = pygame.Rect(right - bw, h // 2 - bh // 2, bw, bh)
            c = th["alert"] if b < 20 else th["text"]
            pygame.draw.rect(self.screen, c, br, 2)
            self.screen.fill(c, (br.right, br.centery - U(3), U(3), U(6)))
            fill = br.inflate(-U(6), -U(6))
            fill.width = int(fill.width * b / 100)
            self.screen.fill(c, fill)
            right = self.text("%d%%" % b, "mono", 12, c, (br.left - U(6), h // 2),
                              "midright").left - U(10)
        if self.rec.recording:
            blink = int(time.monotonic() * 2) % 2 == 0
            if blink:
                pygame.draw.circle(self.screen, th["rec"], (right - U(34), h // 2), U(5))
            self.text("REC", "monob", 12, th["rec"], (right, h // 2), "midright", 1.2)

    def battery(self):
        val, t = self.batt
        if time.monotonic() - t < 30:
            return val
        val = None
        base = "/sys/class/power_supply"
        try:
            for d in os.listdir(base):
                try:
                    if open(os.path.join(base, d, "type")).read().strip() == "Battery":
                        val = int(open(os.path.join(base, d, "capacity")).read())
                        break
                except (OSError, ValueError):
                    pass
        except OSError:
            pass
        self.batt = (val, time.monotonic())
        return val

    # -- map screen overlays
    def draw_map_chrome(self):
        th, U = self.th, self.U
        top = U(40)
        card = pygame.Rect(U(10), top + U(10), self.W - U(20), self.top_h - top - U(20))
        panel(self.screen, card, th)
        if self.nav:
            self.draw_nav_card(card)
        else:
            self.draw_data_card(card)

        # right-side zoom stack
        bs = U(64)
        x = self.W - U(10) - bs
        y0 = self.H - self.dock_h - U(16) - 3 * bs - 2 * U(8)
        self.button((x, y0, bs, bs), lambda: self.set_zoom(self.zoom + 1), ic="plus")
        self.button((x, y0 + bs + U(8), bs, bs), lambda: self.set_zoom(self.zoom - 1), ic="minus")
        self.button((x, y0 + 2 * (bs + U(8)), bs, bs), self.act_follow, ic="follow",
                    active=self.follow)
        self.label("Z%d" % self.zoom, (x + bs / 2, y0 - U(8)), th["text"], "midbottom", 12)
        if not self.pocket:
            self.button((x, y0 - U(30) - bs, bs, bs), lambda: self.set_pocket(True), ic="lock")

        self.draw_scale()

        if self.args.sim:
            t = self.fonts.render("SIMULATED GPS · NOT YOUR POSITION", "monob", 12, th["bg"], 1.4)
            r = t.get_rect(midtop=(self.W / 2, self.top_h + U(4)))
            self.screen.fill(th["warn"], r.inflate(U(20), U(8)))
            self.screen.blit(t, r)

        if self.tool:
            self.draw_tool_card()
        elif self.sel_wpt:
            self.draw_wpt_card(self.sel_wpt)
        elif self.found:
            self.draw_found_card()
        elif self.sel_route:
            self.draw_route_card(self.sel_route)
        elif self.sel_track:
            self.draw_track_card(self.sel_track)

        # dock
        dock = pygame.Rect(0, self.H - self.dock_h, self.W, self.dock_h)
        self.screen.fill(th["panel"], dock)
        pygame.draw.line(self.screen, th["line"], dock.topleft, dock.topright)
        items = [
            ("rec", "STOP" if self.rec.recording else "REC", self.act_rec, "!rec" if self.rec.recording else None),
            ("mark", "MARK", self.act_mark, None),
            ("points", "POINTS", lambda: self.open_screen("points"), None),
            ("tracks", "TRACKS", lambda: self.open_screen("tracks"), None),
            ("setup", "MENU", lambda: self.open_screen("menu"), None),
        ]
        w = self.W / len(items)
        for i, (ic, txt, cb, key) in enumerate(items):
            r = pygame.Rect(int(i * w), dock.top, int(w), dock.height)
            sub = None
            self.hits.append((r, cb, key))
            armed = key is not None and self.confirm == key
            col = th["alert"] if armed else (th["rec"] if ic == "rec" and self.rec.recording else th["text"])
            icon(self.screen, ic, r.centerx, r.centery - U(12), U(17), col,
                 alt=th["rec"] if (ic == "rec" and self.rec.recording) else None)
            if ic == "rec" and self.rec.recording and not armed:
                el = int(time.time() - self.rec.started)
                txt = "%d:%02d:%02d" % (el // 3600, el // 60 % 60, el % 60)
            self.text("CONFIRM" if armed else txt, "mono", 12, col, (r.centerx, r.bottom - U(20)),
                      "center", 1.4)
            if i:
                pygame.draw.line(self.screen, th["line"], (r.left, r.top + U(18)), (r.left, r.bottom - U(18)))

        if self.pinch:
            z = self.zoom + round(math.log2(max(0.1, self.pinch["ratio"])))
            self.text("Z%d" % max(3, min(self.tiles.maxzoom, z)), "num", 48, th["text"],
                      (self.W / 2, self.H / 2), "center")

    def draw_data_card(self, card):
        th, U, f = self.th, self.U, self.fix
        x0, y = card.left + U(16), card.top + U(12)
        if self.follow:
            src = (f.lat, f.lon) if f.valid else None
            tag = "POSITION · %s" % self.cfg["coords"]
        else:
            src = tuple(self.center)
            tag = "CROSSHAIR · %s" % self.cfg["coords"]
        self.label(tag, (x0, y))
        if not self.follow and f.valid:
            d = geo.distance(f.lat, f.lon, *self.center)
            b = geo.bearing(f.lat, f.lon, *self.center)
            self.label("%s · %03d°" % (geo.fmt_dist(d, self.metric), round(b) % 360),
                       (card.right - U(16), y), th["text"], "topright")
        y += U(20)
        if src:
            a, b = geo.fmt_coords(src[0], src[1], self.cfg["coords"])
            self.text(a, "monob", 20, th["text"], (x0, y))
            self.text(b, "monob", 20, th["text"], (card.centerx + U(10), y))
        else:
            self.text("WAITING FOR FIX", "monob", 20, th["warn"], (x0, y), track=1.5)
        y += U(36)
        pygame.draw.line(self.screen, th["line"], (x0, y), (card.right - U(16), y))
        y += U(8)
        ele = self.map_ele if self.map_ele is not None else f.alt
        cols = [("ELEV", geo.fmt_alt(ele, self.metric) if f.valid else "---"),
                ("SPEED", geo.fmt_speed(f.speed, self.metric) if f.valid else "---"),
                ("HEADING", ("%03d° %s" % (round(f.track) % 360, geo.compass_point(f.track)))
                 if f.valid and f.track is not None and (f.speed or 0) > 0.6 else "---")]
        cw = (card.width - U(32)) / 3
        for i, (k, v) in enumerate(cols):
            x = x0 + i * cw
            self.label(k, (x, y))
            num, _, unit = v.partition(" ")
            r = self.text(num, "num", 28, th["text"], (x, y + U(14)))
            if unit:
                self.text(unit, "mono", 13, th["dim"], (r.right + U(5), r.bottom - U(9)), "bottomleft", 1)

    def draw_nav_card(self, card):
        th, U, f = self.th, self.U, self.fix
        n = self.nav
        lat, lon, name = self.nav_target()
        # compass dial on the left, filling the card height
        R = (card.height - U(28)) // 2
        cx, cy = card.left + U(16) + R, card.centery
        pygame.draw.circle(self.screen, th["line"], (cx, cy), R, 2)
        for a in range(0, 360, 30):
            sa, ca = math.sin(math.radians(a)), math.cos(math.radians(a))
            pygame.draw.line(self.screen, th["dim"], (cx + sa * (R - U(7)), cy - ca * (R - U(7))),
                             (cx + sa * R, cy - ca * R), 2)
        x0 = cx + R + U(22)
        y = card.top + U(12)
        self.label({"wpt": "GO TO", "back": "TRACKBACK", "route": "ROUTE"}[n["kind"]], (x0, y), th["route"])
        self.button((card.right - U(92), card.top + U(10), U(80), U(40)),
                    self.end_nav, "END", key="!nav", alpha=255)
        self.text(name, "sans", 22, th["text"], (x0, y + U(14)))
        if not f.valid:
            self.text("WAITING FOR FIX", "monob", 16, th["warn"], (x0, y + U(62)), track=1.4)
            return
        brg = geo.bearing(f.lat, f.lon, lat, lon)
        moving = f.track is not None and (f.speed or 0) > 0.6
        arrow(self.screen, cx, cy, R - U(14), (brg - f.track) if moving else brg, th["route"])
        if not moving:
            self.text("N", "monob", 12, th["text"], (cx, cy - R + U(16)), "center")
        d, total = self.nav_remaining()
        y += U(46)
        num, _, unit = geo.fmt_dist(total, self.metric).partition(" ")
        r = self.text(num, "num", 40, th["text"], (x0, y))
        self.text(unit + (" LEFT" if n["kind"] == "back" else ""), "mono", 13, th["dim"],
                  (r.right + U(6), r.bottom - U(10)), "bottomleft", 1.2)
        y = r.bottom + U(2)
        line = "BRG %03d° %s" % (round(brg) % 360, geo.compass_point(brg))
        spd = self.trip.avg_moving if n["kind"] != "wpt" else 0
        if not spd or spd < 0.3:
            spd = f.speed if moving else 0
        if spd and spd > 0.3:
            eta = int(total / spd)
            line += " · %d:%02d LEFT" % (eta // 3600, eta // 60 % 60)
            arr = time.localtime(time.time() + eta)
            line += " · ARR %s" % time.strftime("%H:%M", arr)
        self.label(line, (x0, y), th["text"], size=13)
        y += U(20)
        if n["kind"] in ("back", "route"):
            fol = n["follow"]
            off = fol.off or 0
            if off > 25:
                side = "R" if fol.xt > 0 else "L"
                self.label("OFF ROUTE %s %s" % (geo.fmt_dist(off, self.metric), side), (x0, y),
                           th["alert"] if off > 45 else th["warn"], size=12)
            else:
                nn = fol.next_named(f.lat, f.lon)
                if nn:
                    self.label("NEXT %s · %s" % (nn[0].upper()[:18], geo.fmt_dist(nn[1], self.metric)),
                               (x0, y), th["dim"], size=12)
        elif not moving:
            self.label("NORTH-UP · WALK FOR HEADING", (x0, y), th["dim"], size=11)

    def end_nav(self):
        self.nav = None

    def draw_scale(self):
        th, U = self.th, self.U
        lat = self.center[0]
        mpp = geo.m_per_px(lat, self.zoom) / self.ms
        target = mpp * U(140)
        if self.metric:
            steps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000]
            val = max([s for s in steps if s <= target] or [steps[0]])
            txt = "%d M" % val if val < 1000 else "%d KM" % (val // 1000)
            m = val
        else:
            ft = [10, 20, 50, 100, 200, 500, 1000, 2000]
            mi = [0.5, 1, 2, 5, 10, 20, 50, 100]
            opts = [(v * geo.M_PER_FT, "%d FT" % v) for v in ft] + \
                   [(v * geo.M_PER_MI, ("%g MI" % v)) for v in mi]
            m, txt = max([o for o in opts if o[0] <= target] or [opts[0]])
        px = m / mpp
        x, y = U(16), self.H - self.dock_h - U(22)
        for c, w in ((th["bg"], 6), (th["text"], 2)):
            pygame.draw.lines(self.screen, c, False, [(x, y - U(8)), (x, y), (x + px, y), (x + px, y - U(8))], w)
        self.text(txt, "monob", 12, th["text"], (x, y - U(10)), "bottomleft", 1)

    def draw_wpt_card(self, w):
        th, U, f = self.th, self.U, self.fix
        h = U(206) + (U(56) if w.get("photo") else 0)
        card = pygame.Rect(U(10), self.H - self.dock_h - U(10) - h, self.W - U(96), h)
        panel(self.screen, card, th, alpha=245)
        x0, y = card.left + U(16), card.top + U(12)
        badge(self.screen, key_of(w), x0 + U(16), y + U(30), U(16), th["wpt"], th["wpt_edge"], th["wpt_edge"],
              self.fonts.get("monob", 16))
        self.label("WAYPOINT", (x0 + U(42), y))
        self.text(w["name"], "sans", 24, th["text"], (x0 + U(42), y + U(14)))
        a, b = geo.fmt_coords(w["lat"], w["lon"], self.cfg["coords"])
        averaging = self.avg is not None and self.avg.target is w
        if not averaging:
            self.text("%s  %s" % (a, b), "mono", 13, th["dim"], (x0, y + U(48)))
        if f.valid:
            d = geo.distance(f.lat, f.lon, w["lat"], w["lon"])
            br = geo.bearing(f.lat, f.lon, w["lat"], w["lon"])
            self.text("%s · %03d° %s" % (geo.fmt_dist(d, self.metric), round(br) % 360,
                                          geo.compass_point(br)),
                      "monob", 14, th["text"], (card.right - U(16), y), "topright")
        by = card.bottom - U(12) - U(48) - U(56)
        if w.get("photo"):
            th_h = by - U(8) - (card.top + U(36))
            img = self.photo_thumb(w, th_h * 4 // 3)
            if img is not None:
                r = img.get_rect(bottomright=(card.right - U(16), by - U(6)))
                self.screen.blit(img, r)
                pygame.draw.rect(self.screen, th["line"], r, 1)
                self.hits.append((r.inflate(U(10), U(10)), lambda: self.open_photo(w), None))
        if self.avg and self.avg.target is w:
            r = self.avg.result()
            n = r[4] if r else 0
            txt = "AVERAGING · %d FIXES" % n + (" · ±%s" % geo.fmt_dist(max(r[3], 0.3), self.metric) if r else "")
            self.label(txt, (x0, y + U(48)), th["accent"], size=12)
            bw = (card.width - U(32) - U(8)) / 2
            self.button((x0, by, bw, U(48)), lambda: self.finish_average(True), "SAVE", active=True)
            self.button((x0 + bw + U(8), by, bw, U(48)), lambda: self.finish_average(False), "CANCEL",
                        alpha=255)
            return
        bw2 = (card.width - U(32) - U(8)) / 2
        al = w.get("alarm")
        self.button((x0, by + U(56), bw2, U(48)), lambda: self.pick_symbol(w), "SYMBOL", alpha=255)
        self.button((x0 + bw2 + U(8), by + U(56), bw2, U(48)), lambda: self.cycle_alarm(w),
                    ("ALARM " + geo.fmt_dist(al, self.metric)) if al else "ALARM OFF",
                    color=th["warn"] if al else None, alpha=255)
        bw = (card.width - U(32) - 3 * U(8)) / 4
        self.button((x0, by, bw, U(48)), lambda: self.goto_wpt(w), "GO TO", alpha=255)
        self.button((x0 + bw + U(8), by, bw, U(48)), lambda: self.start_average(w), "AVG", alpha=255)
        self.button((x0 + 2 * (bw + U(8)), by, bw, U(48)), lambda: self.start_rename(w), "RENAME", alpha=255)
        self.button((x0 + 3 * (bw + U(8)), by, bw, U(48)), lambda: self.delete_wpt(w), "DELETE",
                    key="!del-wpt", alpha=255)

    def draw_track_card(self, t):
        th, U = self.th, self.U
        h = U(188)
        card = pygame.Rect(U(10), self.H - self.dock_h - U(10) - h, self.W - U(96), h)
        panel(self.screen, card, th, alpha=245)
        x0, y = card.left + U(16), card.top + U(12)
        self.label("TRACK", (x0, y))
        self.text(t.label(), "sans", 22, th["text"], (x0, y + U(14)))
        dur = int(t.duration)
        self.text("%s · %d:%02d" % (geo.fmt_dist(t.length, self.metric), dur // 3600, dur // 60 % 60),
                  "monob", 14, th["text"], (card.right - U(16), y), "topright")
        bw = (card.width - U(32) - 2 * U(8)) / 3
        by = card.bottom - U(12) - U(48)
        row1 = by - U(56)
        self.button((x0, row1, bw, U(48)), lambda: self.start_trackback(t), "BACK", alpha=255)
        self.button((x0 + bw + U(8), row1, bw, U(48)),
                    lambda: self.start_route(t.points, t.label(), dense=True), "FOLLOW", alpha=255)
        self.button((x0 + 2 * (bw + U(8)), row1, bw, U(48)), lambda: self.open_profile(t), "PROFILE",
                    alpha=255)
        self.button((x0, by, bw, U(48)), lambda: self.export_track(t), "EXPORT", alpha=255)
        self.button((x0 + bw + U(8), by, bw, U(48)), self.close_track, "HIDE", alpha=255)
        self.button((x0 + 2 * (bw + U(8)), by, bw, U(48)), lambda: self.delete_track(t), "DELETE",
                    key="!del-trk", alpha=255)

    # -- full screens
    def sheet(self, title, count=None):
        th, U = self.th, self.U
        top = U(40)
        self.screen.fill(th["bg"], (0, top, self.W, self.H - top))
        hdr = pygame.Rect(0, top, self.W, U(64))
        self.button((U(10), top + U(8), U(48), U(48)), self.go_back, ic="back", alpha=255)
        self.text(title, "monob", 18, th["text"], (U(72), hdr.centery), "midleft", 2)
        if count is not None:
            self.label("%d" % count, (self.W - U(20), hdr.centery), anchor="midright", size=13)
        pygame.draw.line(self.screen, th["line"], (0, hdr.bottom), (self.W, hdr.bottom))
        return hdr.bottom

    def list_rows(self, y0, rows, row_h, draw_row, bottom=None):
        """Scrollable list. rows: items; draw_row(item, rect)."""
        th = self.th
        area = pygame.Rect(0, y0, self.W, (bottom or self.H) - y0)
        total = len(rows) * row_h
        self.scroll = max(0, min(self.scroll, max(0, total - area.height)))
        clip = self.screen.get_clip()
        self.screen.set_clip(area)
        for i, it in enumerate(rows):
            r = pygame.Rect(0, y0 + i * row_h - self.scroll, self.W, row_h)
            if r.bottom < y0 or r.top > area.bottom:
                continue
            draw_row(it, r)
            pygame.draw.line(self.screen, th["line"], (self.U(16), r.bottom - 1),
                             (self.W - self.U(16), r.bottom - 1))
        self.screen.set_clip(clip)
        if total > area.height:
            bar_h = max(self.U(30), area.height * area.height / total)
            by = y0 + (area.height - bar_h) * self.scroll / (total - area.height)
            self.screen.fill(th["dim"], (self.W - self.U(4), by, self.U(3), bar_h))

    def draw_points(self):
        th, U, f = self.th, self.U, self.fix
        y0 = self.sheet("WAYPOINTS", len(self.wpts.items))
        ref = (f.lat, f.lon) if f.valid else tuple(self.center)
        items = sorted(self.wpts.items,
                       key=lambda w: geo.distance(ref[0], ref[1], w["lat"], w["lon"]))
        if not items:
            self.text("NO WAYPOINTS YET", "monob", 15, th["dim"], (self.W / 2, y0 + U(80)), "center", 1.5)
            self.text("TAP MARK, OR HOLD A FINGER ON THE MAP", "mono", 12, th["dim"],
                      (self.W / 2, y0 + U(110)), "center", 1.2)
            return

        def row(w, r):
            d = geo.distance(ref[0], ref[1], w["lat"], w["lon"])
            b = geo.bearing(ref[0], ref[1], w["lat"], w["lon"])
            badge(self.screen, key_of(w), r.left + U(30), r.centery, U(17), th["wpt"], th["wpt_edge"],
                  th["wpt_edge"], self.fonts.get("monob", 16))
            if w.get("alarm"):
                pygame.draw.circle(self.screen, th["warn"], (r.left + U(30), r.centery), U(21), 2)
            self.text(w["name"], "sans", 22, th["text"], (r.left + U(56), r.top + U(12)))
            sub = time.strftime("%b %d %H:%M", time.localtime(w["time"])).upper() if w.get("time") else ""
            if w.get("ele") is not None:
                sub += " · " + geo.fmt_alt(w["ele"], self.metric)
            self.label(sub, (r.left + U(56), r.top + U(46)))
            self.text(geo.fmt_dist(d, self.metric), "monob", 16, th["text"],
                      (r.right - U(20), r.top + U(14)), "topright")
            self.label("%03d° %s" % (round(b) % 360, geo.compass_point(b)),
                       (r.right - U(20), r.top + U(44)), anchor="topright")
            self.hits.append((r.clip(pygame.Rect(0, y0, self.W, self.H)),
                              lambda w=w: self.pick_wpt(w), None))
        self.list_rows(y0, items, U(80), row)

    def pick_wpt(self, w):
        self.screen_name = "map"
        self.sel_wpt = w
        self.center = [w["lat"], w["lon"]]
        self.follow = False
        self.zoom = max(self.zoom, 14)

    def draw_tracks(self):
        th, U = self.th, self.U
        if self.track_list is None:
            self.track_list = self.rec.tracks()
        tracks = self.track_list
        y0 = self.sheet("TRACKS", len(tracks))
        rows = []
        if self.rec.recording:
            rows.append(("live", None))
        rows += [("t", t) for t in tracks]
        if not rows:
            self.text("NO TRACKS YET", "monob", 15, th["dim"], (self.W / 2, y0 + U(80)), "center", 1.5)
            self.text("TAP REC TO START LOGGING", "mono", 12, th["dim"],
                      (self.W / 2, y0 + U(110)), "center", 1.2)
            return

        def row(it, r):
            kind, t = it
            if kind == "live":
                self.text("RECORDING NOW", "sans", 22, th["rec"], (r.left + U(24), r.top + U(12)))
                self.label("%d POINTS" % len(self.rec.points), (r.left + U(24), r.top + U(46)))
                self.text(geo.fmt_dist(self.rec.length, self.metric), "monob", 16, th["text"],
                          (r.right - U(20), r.top + U(14)), "topright")
                live = Track(self.rec.active + ".gpx", self.rec.points)
                cb = lambda: self.start_trackback(live)
                self.button((r.right - U(176), r.top + U(40), U(156), U(34)), cb, "TRACKBACK", alpha=255)
                return
            self.text(t.label(), "sans", 22, th["text"], (r.left + U(24), r.top + U(12)))
            dur = int(t.duration)
            self.label("%d POINTS · %d:%02d" % (len(t.points), dur // 3600, dur // 60 % 60),
                       (r.left + U(24), r.top + U(46)))
            self.text(geo.fmt_dist(t.length, self.metric), "monob", 16, th["text"],
                      (r.right - U(20), r.top + U(14)), "topright")
            self.hits.append((r.clip(pygame.Rect(0, y0, self.W, self.H)),
                              lambda t=t: self.show_track(t), None))
        self.list_rows(y0, rows, U(84), row)

    def draw_setup(self):
        th, U = self.th, self.U
        y = self.sheet("SETUP") + U(18) - self.scroll
        y = self.seg(y, "Theme", [(k, THEMES[k]["name"]) for k in THEME_ORDER],
                     self.cfg["theme"], lambda v: self.set_cfg("theme", v))
        y = self.brightness_row(y)
        y = self.seg(y, "Units", [("imperial", "FT / MI"), ("metric", "M / KM")],
                     self.cfg["units"], lambda v: self.set_cfg("units", v))
        y = self.seg(y, "Coordinates", [(k, k) for k in ("DDM", "DD", "DMS", "UTM", "MGRS")],
                     self.cfg["coords"], lambda v: self.set_cfg("coords", v))
        y = self.seg(y, "Map text size", [(1.0, "1×"), (1.5, "1.5×"), (2.0, "2×")],
                     float(self.cfg["map_scale"]), lambda v: self.set_cfg("map_scale", v))
        y = self.seg(y, "Orientation", [("auto", "AUTO"), ("portrait", "PORT"),
                                        ("portrait-flipped", "PORT 180"), ("landscape", "LAND"),
                                        ("landscape-flipped", "LAND 180")],
                     "auto" if self.cfg.get("rotate", "auto") == "auto" else self.cfg["orientation"],
                     self.set_orientation)
        y = self.seg(y, "Screen off after no touch", [(30, "30 S"), (60, "1 MIN"), (120, "2 MIN"),
                                                      (300, "5 MIN"), (0, "NEVER")],
                     int(self.cfg.get("screen_off", 120)), lambda v: self.set_cfg("screen_off", v))
        y = self.seg(y, "Power", [("normal", "NORMAL"), ("low", "LOW POWER")],
                     self.cfg.get("power", "normal"), lambda v: self.set_cfg("power", v))
        if self.cfg.get("power") == "low":
            self.label("SCREEN OFF AFTER 30 S AT MOST · BRIGHTNESS ≤ 40% · SLOWER REDRAW",
                       (U(24), y - U(16)), th["dim"], size=10)
            y += U(8)
        y = self.seg(y, "Choose a symbol when marking", [(True, "ON"), (False, "OFF")],
                     bool(self.cfg.get("ask_symbol", True)), lambda v: self.set_cfg("ask_symbol", v))
        y = self.seg(y, "Proximity alarms", [(True, "ON"), (False, "OFF")],
                     bool(self.cfg.get("prox_on", True)), lambda v: self.set_cfg("prox_on", v))
        y = self.seg(y, "Alert sound (arrival, off route, proximity)", [(True, "ON"), (False, "OFF")],
                     bool(self.cfg.get("alert_sound", True)), lambda v: self.set_cfg("alert_sound", v))
        y = self.seg(y, "Track points", [(k, lbl) for k, lbl, _, _ in TRACK_LOG],
                     self.cfg.get("track_log", "auto"), lambda v: self.set_cfg("track_log", v))
        self.label("Maps", (U(24), y))
        self.text(self.tiles.summary(), "mono", 12, th["text"], (U(24), y + U(20)))
        y += U(56)
        w = (self.W - U(54)) / 2
        self.button((U(24), y, w, U(54)), lambda: self.open_screen("sats"), "SATELLITES", alpha=255)
        self.button((U(30) + w, y, w, U(54)), lambda: self.start_calibration(full=True), "CALIBRATE TOUCH", alpha=255)
        y += U(66)
        self.button((U(24), y, self.W - U(48), U(54)), self.quit, "EXIT", key="!exit", alpha=255)

    def brightness_row(self, y):
        th, U = self.th, self.U
        b = self.cfg.get("brightness", "auto")
        auto = b == "auto"
        self.label("Brightness", (U(24), y))
        if not auto:
            self.label("%d%%" % int(b), (self.W - U(24), y), th["text"], "topright")
        y += U(22)
        bw = U(110)
        self.button((U(24), y, bw, U(54)), lambda: self.set_brightness("auto"), "AUTO",
                    active=auto, alpha=255)
        track = pygame.Rect(U(24) + bw + U(12), y, self.W - U(48) - bw - U(12), U(54))
        panel(self.screen, track, th, alpha=255, brackets=False)
        pct = int(b) if not auto else (backlight.get_percent() or 50)
        inner = track.inflate(-U(24), 0)
        fill = pygame.Rect(inner.left, track.centery - U(3), inner.width * pct / 100, U(6))
        pygame.draw.rect(self.screen, th["line"], (inner.left, track.centery - U(3), inner.width, U(6)))
        self.screen.fill(th["dim"] if auto else th["accent"], fill)
        kx = inner.left + inner.width * pct / 100
        pygame.draw.circle(self.screen, th["bg"], (int(kx), track.centery), U(15))
        pygame.draw.circle(self.screen, th["dim"] if auto else th["accent"], (int(kx), track.centery), U(12))
        # sun icons at the ends
        for x, r in ((track.left + U(10), U(4)), (track.right - U(10), U(6))):
            pygame.draw.circle(self.screen, th["dim"], (x, track.centery), r, 2)

        def slide(pos, inner=inner):
            v = (pos[0] - inner.left) / max(1, inner.width) * 100
            self.set_brightness(max(5, min(100, int(round(v)))))
        self.hits.append((track, slide, "~bright"))
        if not backlight.available():
            self.label("NO PERMISSION FOR /sys/class/backlight", (U(24), y + U(58)), th["alert"], size=10)
        return y + U(54) + U(22)

    def draw_sats(self):
        th, U, f = self.th, self.U, self.fix
        y0 = self.sheet("SATELLITES", f.sats_seen)
        y = y0 + U(16)
        mode = {0: "NO GPSD", 1: "NO FIX", 2: "2D FIX", 3: "3D FIX"}.get(f.mode, "?")
        if not f.connected:
            mode = "GPSD NOT REACHABLE"
            err = getattr(self.gps, "error", None)
            if err:
                self.label(err, (U(24), y + U(44)), th["alert"], size=11)
        self.text(mode, "num", 34, th["accent"] if f.mode >= 3 else th["warn"], (U(24), y))
        self.label("%d USED / %d SEEN" % (f.sats_used, f.sats_seen), (self.W - U(24), y + U(14)),
                   th["text"], "topright", 13)
        y += U(54)
        if f.valid:
            a, b = geo.fmt_coords(f.lat, f.lon, self.cfg["coords"])
            self.text("%s   %s" % (a, b), "monob", 15, th["text"], (U(24), y))
            y += U(26)
            # accuracy: the big number is what matters in the field
            eph = f.eph
            if eph is not None:
                q, qc = (("EXCELLENT", th["accent"]) if eph <= 5 else ("GOOD", th["accent"]) if eph <= 10
                         else ("FAIR", th["warn"]) if eph <= 25 else ("POOR", th["alert"]))
                self.label("ACCURACY", (U(24), y))
                rr = self.text("±" + geo.fmt_alt(eph, self.metric).replace(" ", ""), "num", 30, qc,
                               (U(24), y + U(16)))
                self.text(q, "monob", 14, qc, (rr.right + U(12), rr.bottom - U(8)), "bottomleft", 1.4)
                y += U(58)
            age = time.time() - f.time if f.time else None
            bits = []
            if f.epv is not None:
                bits.append("VERT ±%s" % geo.fmt_alt(f.epv, self.metric))
            if f.hdop is not None:
                bits.append("HDOP %.1f" % f.hdop)
            if f.pdop is not None:
                bits.append("PDOP %.1f" % f.pdop)
            if age is not None:
                bits.append("FIX %ds AGO" % age if age >= 2 else "FIX NOW")
            if bits:
                self.label(" · ".join(bits), (U(24), y))
                y += U(22)
            self.label("ELEV %s (GPS)%s" % (geo.fmt_alt(f.alt, self.metric),
                                            " · %s (MAP)" % geo.fmt_alt(self.map_ele, self.metric)
                                            if self.map_ele is not None else ""), (U(24), y))
            y += U(26)
        pygame.draw.line(self.screen, th["line"], (U(16), y), (self.W - U(16), y))
        y += U(12)
        sats = sorted(f.sats, key=lambda s: (-s[2], -(s[1] or 0)))
        bar_w = self.W - U(24) - U(110) - U(60)
        for prn, snr, used in sats:
            if y > self.H - U(30):
                break
            sysname = "GPS" if (prn or 0) <= 32 else ("SBAS" if prn <= 64 else "GLO")
            self.label("%s %3s" % (sysname, prn), (U(24), y + U(4)), th["text"] if used else th["dim"], size=13)
            r = pygame.Rect(U(110), y, bar_w, U(20))
            pygame.draw.rect(self.screen, th["line"], r, 1)
            fill = r.inflate(-U(4), -U(4))
            fill.width = int(fill.width * min(1, (snr or 0) / 50))
            self.screen.fill(th["accent"] if used else th["dim"], fill)
            self.label("%d" % (snr or 0), (self.W - U(24), y + U(4)), anchor="topright", size=13)
            y += U(30)
        if not sats:
            self.text("NO SATELLITE DATA", "monob", 15, th["dim"], (self.W / 2, y + U(60)), "center", 1.5)
            self.text("GO OUTSIDE WITH A CLEAR VIEW OF THE SKY", "mono", 12, th["dim"],
                      (self.W / 2, y + U(90)), "center", 1.2)

    def draw_calibration(self):
        th, U = self.th, self.U
        self.hits = []
        self.screen.fill(th["bg"])
        quick = bool(self.calib.get("quick"))
        n = len(self.calib["raw"])
        tx, ty = self.QUICK_TARGET if quick else self.CAL_TARGETS[n]
        x, y = tx * self.W, ty * self.H
        for i, (ax, ay) in enumerate([] if quick else self.CAL_TARGETS[:n]):
            pygame.draw.circle(self.screen, th["dim"], (int(ax * self.W), int(ay * self.H)), U(6))
        R = U(34)
        pygame.draw.circle(self.screen, th["accent"], (int(x), int(y)), R, 2)
        pygame.draw.circle(self.screen, th["accent"], (int(x), int(y)), U(4))
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            pygame.draw.line(self.screen, th["accent"], (x + dx * U(12), y + dy * U(12)),
                             (x + dx * (R + U(16)), y + dy * (R + U(16))), 2)
        corner_brackets(self.screen, pygame.Rect(x - R - U(24), y - R - U(24), 2 * R + U(48),
                                                 2 * R + U(48)), th["dim"], U(12))
        cy = self.H * 0.5
        self.text("TOUCH CALIBRATION", "monob", 18, th["text"], (self.W / 2, cy - U(30)), "center", 2)
        self.text("TAP THE CENTRE OF THE TARGET · %s" % ("1 / 1" if quick else "%d / 3" % (n + 1)),
                  "mono", 13, th["dim"],
                  (self.W / 2, cy + U(4)), "center", 1.3)
        self.text(self.cfg["orientation"].upper().replace("-", " "), "mono", 12, th["dim"],
                  (self.W / 2, cy + U(30)), "center", 1.3)

    def draw_rename(self):
        th, U = self.th, self.U
        self.hits = []          # modal: only its own buttons respond
        shade(self.screen, (0, 0, self.W, self.H), (0, 0, 0), 150)
        box = pygame.Rect(U(20), U(70), self.W - U(40), U(200))
        panel(self.screen, box, th, alpha=255)
        self.label("RENAME WAYPOINT", (box.left + U(18), box.top + U(16)))
        field = pygame.Rect(box.left + U(18), box.top + U(42), box.width - U(36), U(60))
        pygame.draw.rect(self.screen, th["accent"], field, 2)
        r = self.text(self.edit["text"].upper(), "sans", 28, th["text"], (field.left + U(12), field.centery),
                      "midleft")
        if int(time.monotonic() * 2) % 2:
            pygame.draw.line(self.screen, th["accent"], (r.right + U(3), field.top + U(12)),
                             (r.right + U(3), field.bottom - U(12)), 2)
        bw = (box.width - U(36) - U(8)) / 2
        by = box.bottom - U(16) - U(52)
        self.button((box.left + U(18), by, bw, U(52)), lambda: self.finish_rename(False),
                    "CANCEL", alpha=255)
        self.button((box.left + U(18) + bw + U(8), by, bw, U(52)),
                    lambda: self.finish_rename(True), "SAVE", active=True)
        self.dirty = True
