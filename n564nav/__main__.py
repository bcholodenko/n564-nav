# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import os


def main():
    ap = argparse.ArgumentParser(prog="n564-nav", description="Offline topo navigator")
    ap.add_argument("--sim", action="store_true", help="simulated GPS walking a loop")
    ap.add_argument("--windowed", metavar="WxH", help="run in a window (desktop testing)")
    ap.add_argument("--calibrate", action="store_true", help="start with touch calibration")
    ap.add_argument("--bench", action="store_true",
                    help="time map tile rendering around the last map position and exit")
    ap.add_argument("--prepare", metavar="KM", type=float, nargs="?", const=8.0,
                    help="draw the map ahead of time for KM around the last map position "
                         "(default 8) in the current theme and layers, then exit")
    ap.add_argument("--at", metavar="LAT,LON", help="centre for --prepare / --bench")
    ap.add_argument("--maps", action="append",
                    help="map directory (default ~/Maps and /usr/local/share/n564-nav/maps)")
    a = ap.parse_args()
    if not a.maps:
        a.maps = ["~/Maps", "/usr/local/share/n564-nav/maps"]
    if a.bench:
        return bench(a)
    if a.prepare is not None:
        return prepare(a)
    from . import sway
    from .store import Settings
    name, old = sway.current()
    if name and not a.windowed:
        cfg = Settings()
        o = cfg["orientation"]
        if cfg.get("rotate", "auto") == "auto" and sway.sensor_orientation():
            o = sway.sensor_orientation()
            cfg["orientation"] = o
            cfg.save()
        sway.claim()
        sway.apply(name, o if o in sway.TRANSFORMS else "portrait")
    a.output = name
    app = None
    try:
        from .app import App
        app = App(a)
        app.run()
    finally:
        # put the screen back only if we still hold it: after a focus change
        # n564-autorotate already runs the desktop's rotation and touch
        if name and not a.windowed and (app is None or app.has_screen):
            sway.restore(name, old)
            sway.release()


def _centre(a, s):
    if a.at:
        lat, lon = (float(v) for v in a.at.split(","))
        return lat, lon
    return s["center"]


def prepare(a):
    """Render every tile around a point into the disk cache, using all cores."""
    import math
    import multiprocessing as mp
    import time
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from . import geo, render
    from .store import Settings
    from .vtiles import cache_dir, find_maps, _worker_init
    from .app import LAYER_DEFAULTS
    vec, ter = find_maps(a.maps)
    if not vec and not ter:
        print("no maps in", a.maps)
        return
    s = Settings()
    lat, lon = _centre(a, s)
    lay = dict(LAYER_DEFAULTS)
    lay.update(s.get("layers") or {})
    params = {"theme": s["theme"], "layers": lay, "metric": s["units"] == "metric"}
    vector = [p for p, _ in vec]
    terrain = ter[0] if ter else None
    size = int(256 * float(s["map_scale"]))
    cdir = os.path.join(cache_dir(params, vector, terrain), str(size))
    km = a.prepare
    jobs = []
    for z in range(11, 17):
        r = min(km, {11: 60, 12: 40, 13: 25, 14: 15}.get(z, km))
        dlat = r / 111.32
        dlon = r / (111.32 * max(0.2, math.cos(math.radians(lat))))
        x0, y0 = geo.lonlat_to_px(lon - dlon, lat + dlat, z)
        x1, y1 = geo.lonlat_to_px(lon + dlon, lat - dlat, z)
        for ty in range(int(y0 // 256), int(y1 // 256) + 1):
            for tx in range(int(x0 // 256), int(x1 // 256) + 1):
                jobs.append(dict(key=(z, tx, ty), z=z, x=tx, y=ty, size=size, cache=cdir,
                                 vector=vector, terrain=terrain, **params))
    todo = [j for j in jobs if not os.path.exists(
        os.path.join(cdir, str(j["z"]), str(j["x"]), "%d.z" % j["y"]))]
    print("%.0f km around %.4f, %.4f, zoom 11-16, %s theme: %d tiles, %d to draw"
          % (km, lat, lon, s["theme"], len(jobs), len(todo)))
    if not todo:
        return
    n = os.cpu_count() or 2
    t0 = time.time()
    done = 0
    with ProcessPoolExecutor(n, mp_context=mp.get_context("spawn"), initializer=_worker_init) as ex:
        futs = [ex.submit(render.render, j) for j in todo]
        try:
            for f in as_completed(futs):
                f.result()
                done += 1
                if done % 50 == 0 or done == len(todo):
                    el = time.time() - t0
                    print("  %d/%d  %.0f s elapsed, ~%.0f s left" % (
                        done, len(todo), el, el / done * (len(todo) - done)), flush=True)
        except KeyboardInterrupt:
            print("stopped; tiles drawn so far are kept")
            ex.shutdown(cancel_futures=True)
            return
    used = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(cdir) for f in fs)
    print("done: %.0f MB in the cache for this theme" % (used / 1e6))


def bench(a):
    import statistics
    import time
    from . import geo, render
    from .store import Settings
    from .vtiles import find_maps
    vec, ter = find_maps(a.maps)
    if not vec and not ter:
        print("no maps in", a.maps)
        return
    s = Settings()
    lat, lon = _centre(a, s)
    print("maps:", [p for p, _ in vec], ter)
    for z in (12, 14, 15, 16):
        x, y = geo.lonlat_to_px(lon, lat, z)
        x, y = int(x // 256), int(y // 256)
        times = []
        for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1), (-1, 0), (0, -1)):
            t0 = time.perf_counter()
            render.render(dict(key=0, z=z, x=x + dx, y=y + dy, size=int(256 * s["map_scale"]), cache=None,
                               theme=s["theme"], vector=[p for p, _ in vec],
                               terrain=ter[0] if ter else None, layers=s.get("layers") or {},
                               metric=s["units"] == "metric"))
            times.append((time.perf_counter() - t0) * 1000)
        print("z%-2d  first %4.0f ms   median %4.0f ms   max %4.0f ms   |  %s" % (
            z, times[0], statistics.median(times[1:]), max(times),
            "  ".join("%s %d" % (k, v * 1000 / len(times)) for k, v in sorted(render.STATS.items()))))
        render.STATS.clear()


if __name__ == "__main__":
    main()
