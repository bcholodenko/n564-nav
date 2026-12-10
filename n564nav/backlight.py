# SPDX-License-Identifier: GPL-3.0-or-later
"""Screen brightness via sysfs, cooperating with n564-autobrightness.

Manual mode drops a flag file that n564-autobrightness respects, and writes
the level where n564-backlight restores it from after the screen blanks.
"""
import glob
import os

RUN = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
MANUAL_FLAG = os.path.join(RUN, "n564-backlight.manual")
SAVE = os.path.join(RUN, "n564-backlight.level")


def _dev():
    d = sorted(glob.glob("/sys/class/backlight/*"))
    return d[0] if d else None


def available():
    d = _dev()
    return bool(d) and os.access(os.path.join(d, "brightness"), os.W_OK)


def get_percent():
    d = _dev()
    try:
        mx = int(open(os.path.join(d, "max_brightness")).read())
        cur = int(open(os.path.join(d, "brightness")).read())
        return round(100 * cur / mx)
    except (TypeError, OSError, ValueError, ZeroDivisionError):
        return None


def set_percent(pct):
    d = _dev()
    if not d:
        return False
    try:
        mx = int(open(os.path.join(d, "max_brightness")).read())
        v = max(8, min(mx, round(mx * pct / 100)))
        with open(os.path.join(d, "brightness"), "w") as f:
            f.write(str(v))
        with open(SAVE, "w") as f:
            f.write(str(v))
        open(MANUAL_FLAG, "w").close()
        return True
    except (OSError, ValueError):
        return False


def blank():
    """Backlight off (keeps the panel and the app running). -> previous raw level"""
    d = _dev()
    if not d:
        return None
    try:
        prev = int(open(os.path.join(d, "brightness")).read())
        open(MANUAL_FLAG, "w").close()
        with open(os.path.join(d, "brightness"), "w") as f:
            f.write("0")
        return prev
    except (OSError, ValueError):
        return None


def unblank(prev):
    d = _dev()
    if not d or not prev:
        return
    try:
        with open(os.path.join(d, "brightness"), "w") as f:
            f.write(str(prev))
    except OSError:
        pass


def set_auto():
    try:
        os.remove(MANUAL_FLAG)
    except OSError:
        pass
