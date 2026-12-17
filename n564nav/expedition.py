# SPDX-License-Identifier: GPL-3.0-or-later
"""MENU › EXPEDITION: one track point every few minutes, screen off, for trips
of several days on one charge.

Each point is the best fix (lowest error) from a short window, so the track
stays clean. Between points the screen stays off; with "sleep between points"
the tablet also suspends (n564-linux's settings helper sets an RTC alarm and
suspends; boot v24 or later) and wakes 45 s before the next point. If two
wakes in a row bring no fix, sleeping is turned off for this expedition and
the GPS simply stays on.
"""
import os
import subprocess
import threading
import time

import pygame

from . import geo
from .ui import panel

HELPER = "/usr/local/sbin/n564-settings-helper"
INTERVALS = [(300, "5 MIN"), (600, "10 MIN"), (900, "15 MIN"), (1800, "30 MIN"), (3600, "1 H")]
FIX_WAIT = 120          # seconds to look for a fix
BEST_OF = 20            # after the first fix, keep looking this long for a better one
GOOD_M = 10             # ... unless one is already this good
WAKE_EARLY = 45         # wake this long before the point is due (GPS settles)
SHOW_S = 15             # a tap shows the expedition page this long, then the screen goes off


def can_sleep():
    try:
        st = open("/sys/power/state").read()
    except OSError:
        return False
    return ("freeze" in st or "mem" in st) and os.path.exists(HELPER) and \
        os.path.exists("/sys/class/rtc/rtc0/wakealarm")


class ExpeditionMixin:
    def open_expedition(self):
        self.open_screen("expedition")

    def exp_start(self):
        if not self.rec.recording:
            from .app import Poly                   # the live track line on the map
            self.rec.start()
            self.rec_poly = Poly(self.rec.points)
        now = time.time()
        self.exp = {"start": now, "phase": "fixing", "phase_t": now, "best": None, "points": 0,
                    "fails": 0, "next": now, "last": None, "sleep_ok": True, "note": None,
                    "batt0": self.battery(), "slept": 0.0}
        self.cfg["exp_active"] = True
        self.cfg.save()
        self.last_input = time.monotonic()
        self.say("EXPEDITION ON")
        self.dirty = True

    def exp_stop(self):
        self.exp = None
        self.cfg["exp_active"] = False
        self.cfg.save()
        self.say("EXPEDITION OFF · STILL RECORDING (STOP IN THE DOCK)")
        self.dirty = True

    def exp_interval(self):
        return int(self.cfg.get("exp_interval", 600))

    def exp_update(self):
        """Called every loop from update()."""
        e = getattr(self, "exp", None)
        if not e:
            return
        now = time.time()
        f = self.fix
        if e["phase"] == "fixing":
            if f.valid and f.time and f.time >= e["phase_t"] and (f.eph is None or f.eph < 60):
                if e["best"] is None:
                    e["first_t"] = now
                if e["best"] is None or (f.eph or 99) < (e["best"].eph or 99):
                    e["best"] = f
                if (f.eph is not None and f.eph <= GOOD_M) or now - e["first_t"] >= BEST_OF:
                    self.exp_record(e["best"])
                    return
            if now - e["phase_t"] > FIX_WAIT:
                if e["best"] is not None:
                    self.exp_record(e["best"])
                else:
                    e["fails"] += 1
                    e["note"] = "NO FIX AT %s" % time.strftime("%H:%M")
                    if e["fails"] >= 2 and e["slept"]:
                        e["sleep_ok"] = False
                        e["note"] = "NO FIX AFTER WAKING TWICE: SLEEP OFF, GPS STAYS ON"
                    self.exp_after()
        elif e["phase"] == "waiting":
            if now >= e["next"] - (WAKE_EARLY if e.get("will_sleep") else 0) - 1:
                e["phase"], e["phase_t"], e["best"] = "fixing", now, None
        elif e["phase"] == "woke":
            e["phase"], e["phase_t"], e["best"] = "fixing", now, None
            self.dirty = True

    def exp_record(self, fix):
        e = self.exp
        self.rec.add_point(fix)
        if self.rec_poly is not None:
            self.rec_poly.extend()
        e["points"] += 1
        e["fails"] = 0
        e["last"] = (time.time(), fix.eph, fix.lat, fix.lon)
        e["note"] = None
        self.exp_after()

    def exp_after(self):
        """Point done (or given up): wait, or sleep, until the next one."""
        e = self.exp
        iv = self.exp_interval()
        e["next"] = e["next"] + iv
        now = time.time()
        while e["next"] <= now:
            e["next"] += iv
        e["best"] = None
        sleep_s = int(e["next"] - now - WAKE_EARLY)
        want = self.cfg.get("exp_sleep", True) and e["sleep_ok"] and can_sleep() \
            and not self.args.windowed and not getattr(self.args, "sim", False)
        e["will_sleep"] = want
        e["phase"] = "waiting"
        if want and sleep_s >= 60 and self.blanked is not None:
            e["phase"] = "sleeping"
            threading.Thread(target=self.exp_sleep, args=(sleep_s,), daemon=True).start()
        self.dirty = True

    def exp_sleep(self, secs):
        e = self.exp
        t0 = time.time()
        try:
            r = subprocess.run(["sudo", "-n", HELPER, "sleepfor", str(secs)],
                               capture_output=True, text=True, timeout=secs + 120)
            ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if e is not getattr(self, "exp", None):
            return
        if not ok:
            e["sleep_ok"] = False
            e["note"] = "THE TABLET CANNOT SLEEP HERE: SCREEN OFF ONLY"
            e["phase"] = "waiting"
        else:
            e["slept"] += time.time() - t0
            e["phase"] = "woke"
        self.dirty = True

    def exp_power(self):
        """Screen policy while an expedition runs (from power_update)."""
        if self.blanked is None and time.monotonic() - self.last_input > SHOW_S \
                and not self.fingers and self.calib is None and not self.args.windowed:
            from . import backlight
            prev = backlight.blank()
            self.blanked = prev if prev else 0
            e = self.exp
            if e and e["phase"] == "waiting" and e.get("will_sleep") and \
                    e["next"] - time.time() - WAKE_EARLY >= 60:
                self.exp_after_blank()

    def exp_after_blank(self):
        e = self.exp
        secs = int(e["next"] - time.time() - WAKE_EARLY)
        e["phase"] = "sleeping"
        threading.Thread(target=self.exp_sleep, args=(secs,), daemon=True).start()

    def draw_expedition(self):
        th, U = self.th, self.U
        y = self.sheet("EXPEDITION") + U(16)
        e = getattr(self, "exp", None)
        m = self.metric
        if not e:
            for line in ("One track point every few minutes, the best fix of a short",
                         "window. The screen stays off: tap it to see this page.",
                         "With sleep on, the tablet sleeps between points too."):
                self.text(line, "sans", 16, th["dim"], (U(24), y))
                y += U(24)
            y += U(10)
        else:
            r = pygame.Rect(U(24), y, self.W - U(48), U(96))
            panel(self.screen, r, th, alpha=255, brackets=False)
            self.label("POINTS", (r.left + U(14), r.top + U(12)))
            self.text(str(e["points"]), "num", 44, th["accent"], (r.left + U(14), r.top + U(30)))
            nxt = max(0, e["next"] - time.time())
            phase = {"fixing": "GETTING A FIX", "waiting": "WAITING", "sleeping": "ASLEEP",
                     "woke": "WAKING"}[e["phase"]]
            self.label(phase, (r.right - U(14), r.top + U(12)), th["text"], "topright")
            self.text("%d:%02d" % (nxt // 60, nxt % 60) if e["phase"] != "fixing" else "…", "num", 34,
                      th["text"], (r.right - U(14), r.top + U(34)), "topright")
            self.label("NEXT POINT" if e["phase"] != "fixing" else "NOW", (r.right - U(14), r.bottom - U(22)),
                       anchor="topright")
            y = r.bottom + U(12)
            rows = [("STARTED", time.strftime("%a %H:%M", time.localtime(e["start"])).upper())]
            if e["last"]:
                t, eph, lat, lon = e["last"]
                rows.append(("LAST POINT", "%s · ±%s" % (time.strftime("%H:%M", time.localtime(t)),
                                                          geo.fmt_alt(eph, m) if eph is not None else "?")))
            b = self.battery()
            if b is not None:
                txt = "%d %%" % b
                hrs = (time.time() - e["start"]) / 3600
                if e["batt0"] and hrs >= 1 and e["batt0"] > b:
                    left_h = b / ((e["batt0"] - b) / hrs)
                    txt += " · ABOUT %s LEFT" % ("%.1f DAYS" % (left_h / 24) if left_h >= 36 else "%d H" % left_h)
                rows.append(("BATTERY", txt))
            if e["slept"]:
                rows.append(("ASLEEP", "%d %% OF THE TIME" % (100 * e["slept"] / max(1, time.time() - e["start"]))))
            for k, v in rows:
                self.label(k, (U(24), y + U(4)))
                self.text(v, "monob", 15, th["text"], (U(150), y), track=1)
                y += U(30)
            if e["note"]:
                self.label(e["note"], (U(24), y), th["warn"])
                y += U(26)
            y += U(6)
        y = self.seg(y, "Point every", INTERVALS, self.exp_interval(),
                     lambda v: self.set_cfg("exp_interval", v))
        cs = can_sleep()
        y = self.seg(y, "Sleep between points" + ("" if cs else " (this tablet/kernel cannot)"),
                     [(True, "ON"), (False, "OFF")], bool(self.cfg.get("exp_sleep", True)) and cs,
                     lambda v: self.set_cfg("exp_sleep", v) if cs else self.say("NEEDS BOOT V24 (SUSPEND)"))
        if e:
            self.button((U(24), y, self.W - U(48), U(60)), self.exp_stop, "STOP EXPEDITION", key="!exp",
                        alpha=255)
        else:
            self.button((U(24), y, self.W - U(48), U(60)), self.exp_start, "START EXPEDITION",
                        active=True)
            y += U(72)
            self.label("STARTS RECORDING A TRACK IF NONE IS RUNNING", (U(24), y))
