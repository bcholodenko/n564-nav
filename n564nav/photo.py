# SPDX-License-Identifier: GPL-3.0-or-later
"""Camera screen and photo waypoints.

Photos go to ~/Navigator/photos with GPS EXIF; each becomes a waypoint
(PHOTO001...) whose GPX entry links to the picture.
"""
import json
import os
import struct
import subprocess
import sys
import threading
import time

import pygame

from . import store

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CameraClient:
    def __init__(self, test=False):
        env = dict(os.environ)
        env["PYTHONPATH"] = PKG_PARENT + os.pathsep + env.get("PYTHONPATH", "")
        cmd = [sys.executable, "-m", "n564nav.camera"] + (["--test"] if test else [])
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env)
        self.frame = None          # (w, h, rgb bytes)
        self.frame_n = 0
        self.status = "STARTING CAMERA"
        self.ready = False
        self.error = None
        self.saved = []
        self.busy = False
        self.t0 = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        f = self.proc.stdout
        try:
            while True:
                head = f.read(5)
                if len(head) < 5:
                    break
                kind, n = head[:1], struct.unpack("<I", head[1:])[0]
                data = f.read(n)
                if kind == b"F":
                    w, h = struct.unpack("<HH", data[:4])
                    self.frame = (w, h, data[4:])
                    self.frame_n += 1
                elif kind == b"S":
                    self.saved.append(json.loads(data)["path"])
                    self.busy = False
                elif kind == b"E":
                    self.error = data.decode(errors="replace")
                    self.busy = False
                elif kind == b"I":
                    msg = data.decode(errors="replace")
                    if msg == "ready":
                        self.ready = True
                    self.status = msg.upper()
        except (OSError, ValueError):
            pass
        if not self.error and self.proc.poll() not in (None, 0):
            self.error = "camera helper stopped"

    def _send(self, line):
        try:
            self.proc.stdin.write((line + "\n").encode())
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def snap(self, req):
        if self._send("snap " + json.dumps(req)):
            self.busy = True

    def rotate(self, deg):
        self._send("rot %d" % deg)

    def close(self):
        self._send("quit")
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            self.proc.kill()


class PhotoMixin:
    # ---- camera screen
    def open_camera(self):
        self.screen_name = "camera"
        self.cam_surf = None
        self.cam_flash = 0
        test = bool(self.args.windowed) or os.environ.get("N564_CAMERA_TEST") == "1"
        self.cam = CameraClient(test=test)
        self.cam.rotate(int(self.cfg.get("cam_rot", 0)))

    def close_camera(self):
        cam = getattr(self, "cam", None)
        if cam:
            cam.close()
        self.cam = None

    def camera_rotate(self):
        r = (int(self.cfg.get("cam_rot", 0)) + 90) % 360
        self.cfg["cam_rot"] = r
        self.cfg.save()
        if self.cam:
            self.cam.rotate(r)

    def camera_snap(self):
        cam = self.cam
        if not cam or not cam.ready or cam.busy:
            return
        f = self.fix
        t = f.time or time.time()
        name = time.strftime("IMG_%Y%m%d_%H%M%S.jpg", time.localtime(t))
        req = {"path": os.path.join(store.ROOT, "photos", name), "time": t,
               "rot": int(self.cfg.get("cam_rot", 0))}
        if f.valid:
            req.update(lat=f.lat, lon=f.lon, alt=self.best_ele(), hacc=f.eph,
                       track=f.track if (f.speed or 0) > 0.6 else None)
        self.cam_pending = req
        cam.snap(req)
        self.cam_flash = time.monotonic()

    def camera_update(self):
        cam = getattr(self, "cam", None)
        if not cam:
            return
        if cam.frame is not None and cam.frame_n != getattr(self, "_cam_n", -1):
            self._cam_n = cam.frame_n
            w, h, data = cam.frame
            self.cam_surf = pygame.image.frombuffer(data, (w, h), "RGB")
            self.dirty = True
        while cam.saved:
            path = cam.saved.pop(0)
            req = getattr(self, "cam_pending", {}) or {}
            rel = os.path.relpath(path, store.ROOT)
            if req.get("lat") is not None:
                w = self.wpts.add(req["lat"], req["lon"], req.get("alt"),
                                  self.wpts.next_name("PHOTO"))
                w["photo"] = rel
                w["time"] = req["time"]
                self.wpts.save()
                self.say("PHOTO SAVED · %s" % w["name"])
            else:
                self.say("PHOTO SAVED · NO GPS FIX, NO POSITION")
            self.dirty = True
        if cam.error and not getattr(self, "_cam_err_shown", False):
            self._cam_err_shown = True
            self.dirty = True

    def draw_camera(self):
        th, U = self.th, self.U
        scr = self.screen
        scr.fill((0, 0, 0))
        cam = self.cam
        top, bottom = U(40), self.H - U(150)
        area = pygame.Rect(0, top, self.W, bottom - top)
        if self.cam_surf is not None:
            sw, sh = self.cam_surf.get_size()
            k = min(area.width / sw, area.height / sh)
            img = pygame.transform.smoothscale(self.cam_surf, (int(sw * k), int(sh * k)))
            scr.blit(img, img.get_rect(center=area.center))
            if self.cam_flash and time.monotonic() - self.cam_flash < 0.15:
                scr.fill((255, 255, 255), img.get_rect(center=area.center))
                self.dirty = True
        msg = None
        if cam is None:
            msg = "CAMERA OFF"
        elif cam.error:
            msg = "CAMERA ERROR"
            err = cam.error
            if "gi" in err or "No module" in err or "Namespace" in err:
                err = "camera packages missing: sudo n564-camera-setup"
            self.text(err[:60], "mono", 12, th["alert"], (self.W / 2, area.centery + U(30)), "center")
        elif not cam.ready:
            msg = "STARTING CAMERA"
            if time.monotonic() - cam.t0 > 8:
                self.text("THE FIRST START CAN TAKE A MINUTE OR TWO", "mono", 12, th["dim"],
                          (self.W / 2, area.centery + U(30)), "center", 1.2)
            self.dirty = True
        if msg:
            self.text(msg, "monob", 16, th["text"], (self.W / 2, area.centery), "center", 1.6)
        # position strip
        f = self.fix
        from . import geo
        if f.valid:
            a, b = geo.fmt_coords(f.lat, f.lon, self.cfg["coords"])
            s = "%s  %s  ±%s" % (a, b, geo.fmt_dist(f.eph or 0, self.metric))
            col = th["text"]
        else:
            s, col = "NO GPS FIX · PHOTO WILL HAVE NO POSITION", th["warn"]
        self.text(s, "mono", 12, col, (self.W / 2, bottom + U(14)), "center", 1)
        # controls
        cy = self.H - U(70)
        self.button((U(20), cy - U(32), U(96), U(64)), self.go_back, ic="back", alpha=255)
        self.button((self.W - U(116), cy - U(32), U(96), U(64)), self.camera_rotate,
                    "ROT %d°" % int(self.cfg.get("cam_rot", 0)), alpha=255)
        R = U(42)
        busy = cam is not None and cam.busy
        ok = cam is not None and cam.ready and not busy
        pygame.draw.circle(scr, th["text"] if ok else th["dim"], (self.W // 2, int(cy)), R, 4)
        pygame.draw.circle(scr, th["accent"] if ok else th["line"], (self.W // 2, int(cy)), R - U(9))
        if busy:
            self.text("SAVING", "monob", 12, th["bg"], (self.W / 2, cy), "center", 1.2)
            self.dirty = True
        self.hits.append((pygame.Rect(self.W // 2 - R, cy - R, 2 * R, 2 * R), self.camera_snap, None))

    # ---- photos on waypoints
    def photo_path(self, w):
        p = w.get("photo")
        return os.path.join(store.ROOT, p) if p else None

    def photo_thumb(self, w, size):
        path = self.photo_path(w)
        if not path:
            return None
        cache = self.__dict__.setdefault("_thumbs", {})
        key = (path, size)
        if key not in cache:
            try:
                img = pygame.image.load(path)
                iw, ih = img.get_size()
                k = size / max(iw, ih)
                cache[key] = pygame.transform.smoothscale(img, (max(1, int(iw * k)), max(1, int(ih * k))))
            except (pygame.error, OSError, FileNotFoundError):
                cache[key] = None
        return cache[key]

    def open_photo(self, w):
        self.view_photo = w
        self.screen_name = "photo"

    def draw_photo(self):
        th, U = self.th, self.U
        self.screen.fill((0, 0, 0))
        w = self.view_photo
        img = self.photo_thumb(w, max(self.W, self.H))
        area = pygame.Rect(0, U(40), self.W, self.H - U(40) - U(90))
        if img is not None:
            iw, ih = img.get_size()
            k = min(area.width / iw, area.height / ih)
            s = pygame.transform.smoothscale(img, (int(iw * k), int(ih * k)))
            self.screen.blit(s, s.get_rect(center=area.center))
        else:
            self.text("PHOTO MISSING", "monob", 16, th["dim"], area.center, "center", 1.5)
        self.text(w.get("name", ""), "monob", 16, th["text"], (U(24), self.H - U(62)), "midleft", 1.4)
        self.text(os.path.basename(w.get("photo", "")), "mono", 11, th["dim"],
                  (U(24), self.H - U(36)), "midleft")
        self.button((self.W - U(140), self.H - U(80), U(120), U(60)), self.go_back, "CLOSE", alpha=255)
