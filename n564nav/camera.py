# SPDX-License-Identifier: GPL-3.0-or-later
"""Camera for Navigator.

Run as a child process (python3 -m n564nav.camera) so GStreamer and libcamera
stay out of the UI process. It streams small preview frames to stdout and, on
request, saves the latest full-resolution frame as a JPEG with GPS EXIF.

Protocol, stdout: messages of 1 type byte + 4-byte little-endian length +
payload. "F": preview frame (2 x uint16 w, h + RGB bytes); "S": saved photo
(JSON {"path": ...}); "E": error text; "I": info text.
stdin, one command per line: "snap <json>" with path, rot and the EXIF fields;
"rot <degrees>"; "quit".

Uses the same pipeline as n564-photo (libcamera simple pipeline + software
ISP); `--test` makes a synthetic picture instead, for desktop testing.
"""
import json
import os
import struct
import sys
import threading
import time

WIDTH, HEIGHT = 1632, 1232
STEP = 4                     # preview = every 4th pixel: 408 x 308
PREVIEW_FPS = 8


def send(kind, payload):
    out = sys.stdout.buffer
    out.write(kind + struct.pack("<I", len(payload)) + payload)
    out.flush()


def enhance(np, img):
    """Per-channel auto levels (as n564-photo): removes the green cast and
    dark offsets left by libcamera's untuned software ISP."""
    f = img.astype(np.float32)
    s = f[::4, ::4].reshape(-1, 3)
    lo = np.percentile(s, 1.0, axis=0)
    hi = np.percentile(s, 99.5, axis=0)
    f = (f - lo) / np.maximum(hi - lo, 1)
    f = np.clip(f, 0, 1) ** 0.85
    return (f * 255 + 0.5).astype(np.uint8)


class GstCamera:
    ORDER = {"RGB": (0, 1, 2), "BGR": (2, 1, 0), "RGBx": (0, 1, 2), "RGBA": (0, 1, 2),
             "BGRx": (2, 1, 0), "BGRA": (2, 1, 0), "xRGB": (1, 2, 3), "ARGB": (1, 2, 3),
             "xBGR": (3, 2, 1), "ABGR": (3, 2, 1)}

    def __init__(self):
        import gi
        gi.require_version("Gst", "1.0")
        gi.require_version("GstVideo", "1.0")
        from gi.repository import Gst, GstVideo
        self.Gst, self.GstVideo = Gst, GstVideo
        Gst.init(None)
        self.pipe = Gst.parse_launch(
            "libcamerasrc ! video/x-raw,width=%d,height=%d,"
            "format={ BGR, RGB, BGRx, RGBx, xRGB, xBGR, BGRA, RGBA, ARGB, ABGR } ! "
            "appsink name=sink max-buffers=1 drop=true sync=false emit-signals=false"
            % (WIDTH, HEIGHT))
        self.sink = self.pipe.get_by_name("sink")
        if self.pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("could not start the camera (is another program using it?)")
        self.bus = self.pipe.get_bus()

    def pull(self):
        Gst = self.Gst
        msg = self.bus.pop_filtered(Gst.MessageType.ERROR)
        if msg:
            err, dbg = msg.parse_error()
            raise RuntimeError("camera error: %s" % err.message)
        return self.sink.emit("try-pull-sample", 300 * Gst.MSECOND)

    def pixels(self, np, sample, step=1):
        info = self.GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        fmt = info.finfo.name
        buf = sample.get_buffer()
        ok, m = buf.map(self.Gst.MapFlags.READ)
        if not ok:
            raise RuntimeError("could not map the frame")
        try:
            bpp = 3 if fmt in ("RGB", "BGR") else 4
            stride = info.stride[0]
            rows = np.frombuffer(m.data, dtype=np.uint8)[:stride * info.height]
            rows = rows.reshape(info.height, stride)
            px = rows[::step, :info.width * bpp].reshape(-1, info.width, bpp)[:, ::step]
            order = self.ORDER.get(fmt)
            if order is None:
                raise RuntimeError("unexpected pixel format " + fmt)
            return np.ascontiguousarray(px[:, :, order])
        finally:
            buf.unmap(m)

    def close(self):
        self.pipe.set_state(self.Gst.State.NULL)


class TestCamera:
    """Synthetic moving pattern (desktop testing)."""

    def __init__(self):
        self.t0 = time.monotonic()

    def pull(self):
        time.sleep(1 / 15)
        return time.monotonic() - self.t0

    def pixels(self, np, t, step=1):
        h, w = HEIGHT // step, WIDTH // step
        y, x = np.mgrid[0:h, 0:w]
        img = np.zeros((h, w, 3), np.uint8)
        img[..., 0] = (x * 255 // w + int(t * 40)) % 256
        img[..., 1] = y * 255 // h
        img[..., 2] = 120
        img[h // 3:h // 2, w // 4:w // 3] = (255, 255, 255)      # marks the top-left
        return img

    def close(self):
        pass


def main():
    send(b"I", b"starting camera")
    try:
        import numpy as np
        from PIL import Image
        cam = TestCamera() if "--test" in sys.argv else GstCamera()
    except Exception as e:          # missing packages, camera busy...
        send(b"E", ("%s: %s" % (type(e).__name__, e)).encode())
        return
    from . import exif

    cmds = []
    lock = threading.Lock()

    def reader():
        for line in sys.stdin:
            with lock:
                cmds.append(line.strip())
        with lock:
            cmds.append("quit")
    threading.Thread(target=reader, daemon=True).start()

    rot = 0
    last, frames, sent = None, 0, 0.0
    first = True
    try:
        while True:
            with lock:
                todo, cmds[:] = list(cmds), []
            for c in todo:
                if c == "quit":
                    return
                if c.startswith("rot "):
                    rot = int(c.split()[1]) % 360
                elif c.startswith("snap ") and last is not None:
                    req = json.loads(c[5:])
                    img = enhance(np, cam.pixels(np, last))
                    if req.get("rot"):
                        img = np.ascontiguousarray(np.rot90(img, -int(req["rot"]) // 90))
                    path = req["path"]
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".tmp"
                    data = exif.build(req.get("lat"), req.get("lon"), req.get("alt"),
                                      req.get("time"), req.get("track"), req.get("hacc"))
                    Image.fromarray(img, "RGB").save(tmp, "JPEG", quality=90, exif=data)
                    os.replace(tmp, path)
                    send(b"S", json.dumps({"path": path}).encode())
            s = cam.pull()
            if s is None:
                continue
            last = s
            frames += 1
            if first:
                send(b"I", b"ready")
                first = False
            now = time.monotonic()
            if now - sent >= 1.0 / PREVIEW_FPS:
                sent = now
                small = cam.pixels(np, s, STEP)
                if rot:
                    small = np.ascontiguousarray(np.rot90(small, -rot // 90))
                h, w = small.shape[:2]
                send(b"F", struct.pack("<HH", w, h) + small.tobytes())
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    except Exception as e:
        try:
            send(b"E", ("%s: %s" % (type(e).__name__, e)).encode())
        except BrokenPipeError:
            pass
    finally:
        cam.close()


if __name__ == "__main__":
    main()
