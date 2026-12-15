#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Install n564-nav (Navigator) on the tablet:  sudo sh install.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
cd "$(dirname "$0")"
U=$(getent passwd 1000 | cut -d: -f1)
H=$(getent passwd 1000 | cut -d: -f6)

echo "== packages"
apt-get install -y --no-install-recommends python3-pygame python3-cairo python3-numpy \
	fonts-ibm-plex gpsd-clients

echo "== app"
rm -rf /usr/local/lib/n564-nav
mkdir -p /usr/local/lib/n564-nav
cp -r n564nav /usr/local/lib/n564-nav/
cp n564-mapmaker.py /usr/local/lib/n564-nav/
cat > /usr/local/bin/n564-nav <<'EOS'
#!/bin/sh
# Navigator: offline topo map, tracks, waypoints, trackback
export SDL_VIDEODRIVER=wayland PYGAME_HIDE_SUPPORT_PROMPT=1
export PYTHONPATH=/usr/local/lib/n564-nav
# Started over SSH: find the tablet's own sway session and show it there
if [ -z "$WAYLAND_DISPLAY" ]; then
	export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
	for w in "$XDG_RUNTIME_DIR"/wayland-*; do
		case "$w" in *.lock) continue ;; esac
		[ -S "$w" ] && export WAYLAND_DISPLAY="${w##*/}" && break
	done
fi
if [ -z "$SWAYSOCK" ]; then
	for s in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"/sway-ipc.*.sock; do
		[ -S "$s" ] && export SWAYSOCK="$s" && break
	done
fi
[ -n "$WAYLAND_DISPLAY" ] || { echo "n564-nav: no Wayland session (is sway running on the tablet?)"; exit 1; }
exec python3 -m n564nav "$@"
EOS
chmod +x /usr/local/bin/n564-nav

install -D -m 644 data/n564-nav.png /usr/local/share/icons/hicolor/256x256/apps/n564-nav.png
mkdir -p /usr/local/share/applications
cat > /usr/local/share/applications/n564-nav.desktop <<'EOS'
[Desktop Entry]
Type=Application
Name=Navigator
Comment=Offline topo map, GPS tracks and waypoints
Exec=n564-nav
Icon=n564-nav
Terminal=false
Categories=Utility;Maps;
EOS

install -d -o "$U" -g "$U" "$H/Maps" "$H/Navigator" "$H/Navigator/tracks"
echo "== done. Put the maps from n564-mapmaker (*.pmtiles, *-terrain.mbtiles,"
echo "   *.names.sqlite) in $H/Maps, then start Navigator from Apps"
echo "   (or: n564-nav --sim  to try it with a simulated GPS)"
