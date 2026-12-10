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
        _msg("output", name, "transform", transform)


# The digitizer reports in the landscape frame (correct for "transform 90"),
# and wlroots does not rotate absolute touch input with the output, so each
# orientation needs its own libinput calibration matrix.
TOUCH = {"landscape": "1 0 0 0 1 0",
         "portrait": "0 1 0 -1 0 1",
         "portrait-flipped": "0 -1 1 1 0 0",
         "landscape-flipped": "-1 0 1 0 -1 1"}


def set_touch(orientation):
    _msg("input", "type:touch", "calibration_matrix", *TOUCH[orientation].split())


def fullscreen_self():
    """Put our own window back to fullscreen and focus it (sway can drop
    fullscreen when the output is reconfigured)."""
    _msg("[pid=%d] fullscreen enable, focus" % os.getpid())


def apply(name, orientation):
    # Touch stays un-rotated in libinput; the app corrects it itself with a
    # per-orientation calibration (see App.calibrate), which works whatever
    # wlroots does with absolute input on a rotated output.
    set_transform(name, TRANSFORMS[orientation])
    set_touch("landscape")


def restore(name, transform):
    set_transform(name, transform)
    set_touch("landscape")
