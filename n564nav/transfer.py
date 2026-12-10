# SPDX-License-Identifier: GPL-3.0-or-later
"""Wi-Fi transfer: a small web page, served only while the TRANSFER screen is
open, for downloading tracks, waypoints and photos and uploading routes and
maps. The address holds a random key shown on the tablet, so only someone who
can see the screen can use it.
"""
import html
import io
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import store

PORT = 8564
AREAS = {
    "tracks": (".gpx",),
    "photos": (".jpg", ".jpeg"),
    "routes": (".gpx",),
    "maps": (".pmtiles", ".mbtiles", ".sqlite"),
    "waypoints": (".gpx",),
}
UPLOAD = {"routes": 50 << 20, "maps": 16 << 30}


def local_addresses():
    out = []
    try:
        r = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                           capture_output=True, text=True, timeout=3).stdout
        for line in r.splitlines():
            parts = line.split()
            if "inet" in parts:
                out.append(parts[parts.index("inet") + 1].split("/")[0])
    except (OSError, subprocess.SubprocessError):
        pass
    if not out:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            out.append(s.getsockname()[0])
            s.close()
        except OSError:
            pass
    return out


def _human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%d %s" if u == "B" else "%.1f %s") % (n, u)
        n /= 1024.0


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Navigator transfer</title><style>
body{font:15px/1.45 system-ui,sans-serif;background:#0b0e10;color:#dfe6e3;margin:0;padding:18px;max-width:860px}
h1{font:600 18px ui-monospace,monospace;letter-spacing:.12em;color:#5be7a9;margin:0 0 4px}
h2{font:600 13px ui-monospace,monospace;letter-spacing:.14em;color:#8a9893;margin:26px 0 8px;
border-bottom:1px solid #263033;padding-bottom:6px;display:flex;justify-content:space-between}
a{color:#5be7a9;text-decoration:none}.row{display:flex;justify-content:space-between;gap:12px;
padding:7px 0;border-bottom:1px solid #161d20}.dim{color:#8a9893;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:8px}
.grid img{width:100%;aspect-ratio:4/3;object-fit:cover;background:#161d20;display:block}
.up{border:1px dashed #3a4649;padding:14px;margin-top:8px}button{background:#1b2427;color:#dfe6e3;
border:1px solid #3a4649;padding:3px 10px;font:12px ui-monospace,monospace;cursor:pointer}
progress{width:100%}</style></head><body>
<h1>NAVIGATOR · @@HOST@@</h1><div class="dim">Keep the TRANSFER screen open on the tablet while you use this page.</div>
@@BODY@@
<script>
async function up(area,input){
  const st=document.getElementById('st-'+area);
  for(const f of input.files){
    await new Promise((ok)=>{const x=new XMLHttpRequest();
      x.open('PUT','upload/'+area+'/'+encodeURIComponent(f.name));
      x.upload.onprogress=e=>{st.textContent=f.name+' '+Math.round(100*e.loaded/e.total)+'%'};
      x.onload=()=>{st.textContent=f.name+': '+x.responseText;ok()};
      x.onerror=()=>{st.textContent=f.name+': failed';ok()};x.send(f);});
  }
  setTimeout(()=>location.reload(),800);
}
async function del(area,name){ if(!confirm('Delete '+name+'?'))return;
  await fetch('delete/'+area+'/'+encodeURIComponent(name),{method:'POST'}); location.reload(); }
</script></body></html>"""


class TransferServer:
    def __init__(self, maps_dir, port=PORT):
        self.maps_dir = os.path.expanduser(maps_dir)
        self.key = secrets.token_urlsafe(5).replace("-", "x").replace("_", "y")
        self.log = []
        self.maps_changed = False
        self.routes_changed = False
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                srv.handle(self, "GET")

            def do_PUT(self):
                srv.handle(self, "PUT")

            def do_POST(self):
                srv.handle(self, "POST")

        self.httpd = None
        for p in (port, port + 1, port + 2):
            try:
                self.httpd = ThreadingHTTPServer(("0.0.0.0", p), H)
                self.port = p
                break
            except OSError as e:
                self.error = str(e)
        if self.httpd:
            self.httpd.daemon_threads = True
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def urls(self):
        return ["http://%s:%d/%s/" % (a, self.port, self.key) for a in local_addresses()]

    def close(self):
        if self.httpd:
            threading.Thread(target=self.httpd.shutdown, daemon=True).start()
            self.httpd.server_close()

    def note(self, s):
        self.log.append((time.time(), s))
        del self.log[:-6]

    # -- files
    def area_dir(self, area):
        if area == "maps":
            return self.maps_dir
        if area == "waypoints":
            return store.ROOT
        return os.path.join(store.ROOT, area)

    def files(self, area):
        d = self.area_dir(area)
        try:
            names = os.listdir(d)
        except OSError:
            return []
        if area == "waypoints":
            names = [n for n in names if n == "waypoints.gpx"]
        out = []
        for n in names:
            p = os.path.join(d, n)
            if n.lower().endswith(AREAS[area]) and os.path.isfile(p):
                st = os.stat(p)
                out.append((n, st.st_size, st.st_mtime))
        out.sort(key=lambda t: t[2], reverse=True)
        return out

    def path_for(self, area, name):
        name = os.path.basename(urllib.parse.unquote(name))
        if area not in AREAS or not name or name.startswith(".") \
                or not name.lower().endswith(AREAS[area]):
            return None
        return os.path.join(self.area_dir(area), name)

    # -- HTTP
    def handle(self, h, method):
        parts = urllib.parse.urlsplit(h.path).path.strip("/").split("/")
        if not parts or parts[0] != self.key:
            return self.reply(h, 404, b"not found")
        rest = parts[1:]
        try:
            if method == "GET" and (not rest or rest == [""]):
                return self.reply(h, 200, self.page(h).encode(), "text/html; charset=utf-8")
            if method == "GET" and len(rest) == 3 and rest[0] == "file":
                return self.send_file(h, rest[1], rest[2])
            if method == "GET" and len(rest) == 2 and rest[0] == "zip":
                return self.send_zip(h, rest[1])
            if method == "PUT" and len(rest) == 3 and rest[0] == "upload":
                return self.receive(h, rest[1], rest[2])
            if method == "POST" and len(rest) == 3 and rest[0] == "delete" and rest[1] == "routes":
                p = self.path_for("routes", rest[2])
                if p and os.path.exists(p):
                    os.makedirs(os.path.join(os.path.dirname(p), "deleted"), exist_ok=True)
                    shutil.move(p, os.path.join(os.path.dirname(p), "deleted", os.path.basename(p)))
                    self.routes_changed = True
                    self.note("deleted route " + os.path.basename(p))
                return self.reply(h, 200, b"ok")
        except (OSError, ValueError) as e:
            return self.reply(h, 500, str(e).encode())
        return self.reply(h, 404, b"not found")

    def reply(self, h, code, body, ctype="text/plain; charset=utf-8"):
        h.send_response(code)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        h.send_header("Cache-Control", "no-store")
        h.end_headers()
        h.wfile.write(body)

    def send_file(self, h, area, name):
        p = self.path_for(area, name)
        if not p or not os.path.isfile(p):
            return self.reply(h, 404, b"not found")
        inline = area == "photos"
        h.send_response(200)
        h.send_header("Content-Type", "image/jpeg" if inline else "application/octet-stream")
        h.send_header("Content-Length", str(os.path.getsize(p)))
        if not inline:
            h.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(p))
        h.end_headers()
        with open(p, "rb") as f:
            shutil.copyfileobj(f, h.wfile, 1 << 16)
        if not inline:
            self.note("sent " + os.path.basename(p))

    def send_zip(self, h, area):
        if area not in ("tracks", "photos", "routes"):
            return self.reply(h, 404, b"not found")
        with tempfile.TemporaryFile() as tmp:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED if area != "photos"
                                 else zipfile.ZIP_STORED) as z:
                for n, _, _ in self.files(area):
                    z.write(os.path.join(self.area_dir(area), n), n)
            size = tmp.tell()
            tmp.seek(0)
            h.send_response(200)
            h.send_header("Content-Type", "application/zip")
            h.send_header("Content-Length", str(size))
            h.send_header("Content-Disposition", 'attachment; filename="navigator-%s-%s.zip"'
                          % (area, time.strftime("%Y%m%d")))
            h.end_headers()
            shutil.copyfileobj(tmp, h.wfile, 1 << 16)
        self.note("sent all %s (zip)" % area)

    def receive(self, h, area, name):
        if area not in UPLOAD:
            return self.reply(h, 403, b"not allowed")
        p = self.path_for(area, name)
        if not p:
            return self.reply(h, 400, ("only %s files" % " ".join(AREAS[area])).encode())
        n = int(h.headers.get("Content-Length") or 0)
        if n <= 0 or n > UPLOAD[area]:
            return self.reply(h, 413, b"too large")
        d = os.path.dirname(p)
        os.makedirs(d, exist_ok=True)
        if shutil.disk_usage(d).free < n + (200 << 20):
            return self.reply(h, 507, b"not enough free space on the tablet")
        tmp = p + ".part"
        left = n
        with open(tmp, "wb") as f:
            while left:
                chunk = h.rfile.read(min(left, 1 << 16))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(tmp)
            return self.reply(h, 400, b"upload cut short")
        if area == "routes":
            from .routes import read_routes
            if not read_routes(tmp):
                os.remove(tmp)
                return self.reply(h, 400, b"no route or track found in this GPX")
            self.routes_changed = True
        else:
            self.maps_changed = True
        os.replace(tmp, p)
        self.note("received %s (%s)" % (os.path.basename(p), _human(n)))
        return self.reply(h, 200, b"saved")

    def page(self, h):
        q = lambda s: html.escape(str(s))
        u = lambda area, n: "file/%s/%s" % (area, urllib.parse.quote(n))
        body = []

        def section(title, area, zip_ok=False, delete=False, upload=None):
            fl = self.files(area)
            extra = ' <a href="zip/%s">download all (.zip)</a>' % area if zip_ok and fl else ""
            body.append("<h2><span>%s · %d</span><span>%s</span></h2>" % (title, len(fl), extra))
            for n, size, mt in fl:
                tools = ' <button onclick="del(\'%s\',\'%s\')">delete</button>' % (area, q(n)) if delete else ""
                body.append('<div class="row"><a href="%s">%s</a><span class="dim">%s · %s%s</span></div>'
                            % (u(area, n), q(n), _human(size),
                               time.strftime("%Y-%m-%d %H:%M", time.localtime(mt)), tools))
            if not fl:
                body.append('<div class="dim">none</div>')
            if upload:
                body.append('<div class="up">%s<br><input type="file" multiple accept="%s" '
                            'onchange="up(\'%s\',this)"><div class="dim" id="st-%s"></div></div>'
                            % (upload, ",".join(AREAS[area]), area, area))

        section("TRACKS", "tracks", zip_ok=True)
        section("WAYPOINTS", "waypoints")
        fl = self.files("photos")
        body.append('<h2><span>PHOTOS · %d</span><span>%s</span></h2>' % (
            len(fl), '<a href="zip/photos">download all (.zip)</a>' if fl else ""))
        body.append('<div class="grid">' + "".join(
            '<a href="%s" target="_blank"><img loading="lazy" src="%s"><span class="dim">%s</span></a>'
            % (u("photos", n), u("photos", n), q(n)) for n, _, _ in fl) + "</div>")
        if not fl:
            body.append('<div class="dim">none</div>')
        section("ROUTES", "routes", zip_ok=True, delete=True,
                upload="Add routes: GPX files with routes or tracks (CalTopo, Gaia, AllTrails…)")
        section("MAPS", "maps", upload="Add maps from n564-mapmaker (.pmtiles, -terrain.mbtiles, "
                                       ".names.sqlite). Large files take a while over Wi-Fi.")
        return PAGE.replace("@@HOST@@", q(socket.gethostname())).replace("@@BODY@@", "\n".join(body))


def removable_mounts():
    """Mounted USB sticks / SD cards the user can write to."""
    out = []
    user = os.environ.get("USER") or ""
    for base in ("/media/" + user, "/media", "/run/media/" + user):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for n in names:
            p = os.path.join(base, n)
            if os.path.ismount(p) and os.access(p, os.W_OK) and p not in out:
                out.append(p)
    return out


class TransferMixin:
    def open_transfer(self):
        import pygame
        self.xfer = TransferServer(self.args.maps[0])
        self.screen_name = "transfer"
        self.scroll = 0
        pygame.key.stop_text_input()

    def close_transfer(self):
        x = getattr(self, "xfer", None)
        if x is None:
            return
        x.close()
        self.xfer = None
        if x.maps_changed:
            from .vtiles import VectorSource
            self.tiles.close()
            self.tiles = VectorSource(self.args.maps)
            self.tiles.throttle = self.cfg.get("power") == "low"
            self.apply_theme()
            self.say("NEW MAPS LOADED")

    def draw_transfer(self):
        th, U = self.th, self.U
        y = self.sheet("WI-FI TRANSFER") + U(20)
        x = self.xfer
        if x is None or x.httpd is None:
            self.text("COULD NOT START", "monob", 16, th["alert"], (U(24), y), track=1.4)
            if x is not None:
                self.label(getattr(x, "error", "")[:60], (U(24), y + U(30)), th["dim"], size=11)
            return
        urls = x.urls()
        self.label("ON A PHONE OR COMPUTER ON THE SAME WI-FI, OPEN", (U(24), y))
        y += U(28)
        if not urls:
            self.text("NO NETWORK", "monob", 18, th["warn"], (U(24), y), track=1.4)
            self.label("CONNECT THE TABLET TO WI-FI FIRST", (U(24), y + U(30)), th["dim"])
            y += U(70)
        for u in urls:
            host, _, path = u[len("http://"):].partition("/")
            self.text(host, "num", 30, th["accent"], (U(24), y))
            self.text("/" + path, "monob", 22, th["text"], (U(24), y + U(40)), track=1)
            y += U(84)
        y += U(6)
        for line in ("Download tracks, waypoints and photos;",
                     "upload GPX routes and maps.",
                     "The page works only while this screen is open."):
            self.text(line, "sans", 16, th["dim"], (U(24), y))
            y += U(24)
        y += U(16)
        pygame_draw_line(self, y)
        y += U(16)
        self.label("ACTIVITY", (U(24), y))
        y += U(24)
        if not x.log:
            self.text("—", "mono", 13, th["dim"], (U(24), y))
        for t, s in reversed(x.log):
            self.text("%s  %s" % (time.strftime("%H:%M:%S", time.localtime(t)), s[:44]), "mono", 13,
                      th["text"], (U(24), y))
            y += U(22)

    def export_track(self, t):
        mounts = removable_mounts()
        if not mounts:
            self.say("NO USB / SD CARD · USE WI-FI TRANSFER")
            self.sel_track = None
            self.shown = None
            self.open_transfer()
            return
        dest = os.path.join(mounts[0], "Navigator", "tracks")
        try:
            os.makedirs(dest, exist_ok=True)
            shutil.copy2(t.path, dest)
            os.sync()
            self.say("COPIED TO %s" % os.path.basename(mounts[0]).upper())
        except OSError as e:
            self.say("EXPORT FAILED: %s" % e.strerror)


def pygame_draw_line(app, y):
    import pygame
    pygame.draw.line(app.screen, app.th["line"], (app.U(16), y), (app.W - app.U(16), y))
