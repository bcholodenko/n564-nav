# SPDX-License-Identifier: GPL-3.0-or-later
"""Rotate the sway output while the navigator runs (touch input follows)."""
import json
import os
import subprocess

TRANSFORMS = {"portrait": "normal", "portrait-flipped": "180",
              "landscape": "90", "landscape-flipped": "270"}


def _msg(*args):
    if not os.environ.get("SWAYSOCK"):
        return None
    try:
        return subprocess.run(["swaymsg", *args], capture_output=True, text=True,
                              timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def current():
    out = _msg("-t", "get_outputs", "-r")
    try:
        o = json.loads(out)[0]
        return o["name"], str(o.get("transform", "normal"))
    except (TypeError, ValueError, IndexError, KeyError):
        return None, None


def set_transform(name, transform):
    if name:
        _msg("--", "output", name, "transform", transform)


# The digitizer reports in the landscape frame (correct for "transform 90"),
# and wlroots does not rotate absolute touch input with the output, so each
# orientation needs its own libinput calibration matrix.
# Portrait measured on the device (2026-12-11): x = 1 - raw y, y = raw x.
TOUCH = {"landscape": "1 0 0 0 1 0",
         "portrait": "0 -1 1 1 0 0",
         "portrait-flipped": "0 1 0 -1 0 1",
         "landscape-flipped": "-1 0 1 0 -1 1"}


def set_touch(orientation):
    _msg("--", "input", "type:touch", "calibration_matrix", *TOUCH[orientation].split())


RUN = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
SENSOR = os.path.join(RUN, "n564-orientation")     # written by n564-autorotate
OWNER = os.path.join(RUN, "n564-rotation.owner")


def sensor_orientation():
    """How the tablet is held, from n564-autorotate (None if it is not running)."""
    try:
        o = open(SENSOR).read().strip()
    except OSError:
        return None
    return o if o in TRANSFORMS else None


def claim():
    """Tell n564-autorotate that we rotate the screen ourselves."""
    try:
        with open(OWNER, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def release():
    try:
        if open(OWNER).read().strip() == str(os.getpid()):
            os.remove(OWNER)
    except OSError:
        pass


def _affine_mul(a, b):
    """a after b, 2x3 affine matrices as 6-lists."""
    return [a[0] * b[0] + a[1] * b[3], a[0] * b[1] + a[1] * b[4], a[0] * b[2] + a[1] * b[5] + a[2],
            a[3] * b[0] + a[4] * b[3], a[3] * b[1] + a[4] * b[4], a[3] * b[2] + a[4] * b[5] + a[5]]


def _affine_inv(m):
    a, b, c, d, e, f = m
    det = a * e - b * d
    return [e / det, -b / det, (b * f - c * e) / det, -d / det, a / det, (c * d - a * f) / det]


def derive_touch(cal, have, want):
    """Touch calibration for orientation `want` from one measured for `have`:
    same panel, only the frame turns (TOUCH maps digitizer -> orientation)."""
    t_have = [float(v) for v in TOUCH[have].split()]
    t_want = [float(v) for v in TOUCH[want].split()]
    return _affine_mul(t_want, _affine_mul(_affine_inv(t_have), cal))


def fullscreen_self():
    """Put our own window back to fullscreen and focus it (sway can drop
    fullscreen when the output is reconfigured)."""
    _msg("[pid=%d] fullscreen enable, focus" % os.getpid())


def fullscreen_self_when_mapped(timeout=3.0):
    """Make our new window fullscreen once sway knows it (it maps a moment
    after set_mode returns)."""
    import re
    import time
    pat = re.compile(r'"pid": %d\b' % os.getpid())
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pat.search(_msg("-t", "get_tree") or ""):
            fullscreen_self()
            return True
        time.sleep(0.1)
    fullscreen_self()
    return False


def apply(name, orientation):
    # Touch stays un-rotated in libinput; the app corrects it itself with a
    # per-orientation calibration (see App.calibrate), which works whatever
    # wlroots does with absolute input on a rotated output.
    set_transform(name, TRANSFORMS[orientation])
    set_touch("landscape")


def restore(name, transform):
    set_transform(name, transform)
    set_touch("landscape")
